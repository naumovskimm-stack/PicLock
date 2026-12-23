"""PicLock video converter.

Any video -> 1920x1080 DNxHD .mov with 16-bit 48 kHz PCM audio, the format
Pro Tools' video engine plays smoothly (same as Shutter Encoder's DNxHD 36).
The frame rate can be kept or converted, and a start timecode can be stamped
into the file (and optionally burned into the picture).

Also reads the start timecode of a .mov file without ffmpeg (read_mov_timecode),
so PicLock can set "Video starts at TC" by itself.

ffmpeg / ffprobe come from (first found): PICLOCK_FFMPEG_DIR, PicLock's own
download folder, a Shutter Encoder install, or PATH. If none is found PicLock
can download the free LGPL build from github.com/FFmpeg-Builds/FFmpeg-Builds.
"""
import collections, hashlib, json, os, re, shutil, struct, subprocess, threading, urllib.request, zipfile

NO_WINDOW = 0x08000000
LOCAL = os.environ.get("LOCALAPPDATA", os.path.expanduser("~"))
FF_DIR = os.path.join(LOCAL, "PicLock", "ffmpeg")
FF_API = os.environ.get("PICLOCK_FFMPEG_API",
                        "https://api.github.com/repos/FFmpeg-Builds/FFmpeg-Builds/releases/latest")
# "ffmpeg-n9.1-latest-win64-lgpl-9.1.zip" or "ffmpeg-n9.1-56-ge31618adba-win64-lgpl-9.1.zip"
FF_ASSET = re.compile(r"^ffmpeg-n(\d+(?:\.\d+)*)(?:-latest|-\d+-g[0-9a-f]+)?-win64-lgpl-[\d.]+\.zip$")

# name, exact fps, ffmpeg rate, nominal (timecode) fps, DNxHD 1080p bitrate (Mb/s)
RATES = [
    ("23.976", 24000 / 1001, "24000/1001", 24, 36),
    ("24", 24.0, "24", 24, 36),
    ("25", 25.0, "25", 25, 36),
    ("29.97", 30000 / 1001, "30000/1001", 30, 45),
    ("30", 30.0, "30", 30, 45),
    ("50", 50.0, "50", 50, 75),
    ("59.94", 60000 / 1001, "60000/1001", 60, 90),
    ("60", 60.0, "60", 60, 90),
]
RATE = {r[0]: r for r in RATES}


# ------------------------------------------------------------------ ffmpeg
def find_ffmpeg():
    """(ffmpeg.exe, ffprobe.exe) or None."""
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    dirs = [os.environ.get("PICLOCK_FFMPEG_DIR"), FF_DIR,
            os.path.join(pf, "Shutter Encoder", "app", "Library"),
            os.path.join(pf, "Shutter Encoder", "Library")]
    for d in dirs:
        if d:
            a, b = os.path.join(d, "ffmpeg.exe"), os.path.join(d, "ffprobe.exe")
            if os.path.isfile(a) and os.path.isfile(b):
                return a, b
    a, b = shutil.which("ffmpeg"), shutil.which("ffprobe")
    return (a, b) if a and b else None


def ffmpeg_download_info():
    """Newest release build of ffmpeg (LGPL, Windows 64-bit) on FFmpeg-Builds/FFmpeg-Builds."""
    req = urllib.request.Request(FF_API, headers={"User-Agent": "PicLock", "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        rel = json.load(r)
    best = None
    for a in rel.get("assets", []):
        m = FF_ASSET.match(a.get("name", ""))
        if m and (a.get("digest") or "").startswith("sha256:"):
            v = tuple(int(x) for x in m.group(1).split("."))
            if best is None or v > best[0]:
                best = (v, a)
    if not best:
        raise RuntimeError("no ffmpeg build found to download")
    a = best[1]
    return {"url": a["browser_download_url"], "size": a["size"], "sha256": a["digest"][7:].lower(),
            "name": a["name"]}


def download_ffmpeg(info, progress=None, cancel=None):
    """Download, verify and unpack ffmpeg.exe + ffprobe.exe into FF_DIR."""
    os.makedirs(FF_DIR, exist_ok=True)
    tmp = os.path.join(FF_DIR, "download.zip.part")
    h = hashlib.sha256()
    got = 0
    req = urllib.request.Request(info["url"], headers={"User-Agent": "PicLock"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r, open(tmp, "wb") as f:
            while True:
                if cancel and cancel.is_set():
                    raise RuntimeError("cancelled")
                chunk = r.read(1 << 20)
                if not chunk:
                    break
                f.write(chunk)
                h.update(chunk)
                got += len(chunk)
                if progress:
                    progress(got / max(1, info["size"]))
        if got != info["size"] or h.hexdigest() != info["sha256"]:
            raise RuntimeError("the download was damaged (checksum mismatch)")
        with zipfile.ZipFile(tmp) as z:
            for want in ("ffmpeg.exe", "ffprobe.exe"):
                member = next((n for n in z.namelist() if n.endswith("/bin/" + want)), None)
                if not member:
                    raise RuntimeError("%s missing from the download" % want)
                with z.open(member) as src, open(os.path.join(FF_DIR, want + ".part"), "wb") as dst:
                    shutil.copyfileobj(src, dst, 1 << 20)
        for want in ("ffmpeg.exe", "ffprobe.exe"):
            os.replace(os.path.join(FF_DIR, want + ".part"), os.path.join(FF_DIR, want))
    finally:
        for p in [tmp] + [os.path.join(FF_DIR, w + ".part") for w in ("ffmpeg.exe", "ffprobe.exe")]:
            try:
                os.remove(p)
            except OSError:
                pass
    return find_ffmpeg()


# ------------------------------------------------------------------ timecode
def match_rate(fps):
    """Standard rate name for an fps value, or None."""
    for name, exact, *_ in RATES:
        if fps and abs(fps - exact) < 0.01:
            return name
    return None


def nearest_rate(fps):
    return min(RATES, key=lambda r: abs(r[1] - (fps or 25)))[0]


def _drop(nominal):
    return 2 if nominal == 30 else 4 if nominal == 60 else 0


def frames_to_tc(n, nominal, drop):
    d = _drop(nominal) if drop else 0
    if d:
        per10 = nominal * 600 - d * 9
        per1 = nominal * 60 - d
        q, r = divmod(n, per10)
        n += d * 9 * q + (d * ((r - d) // per1) if r > d else 0)
    f = n % nominal
    s = (n // nominal) % 60
    m = (n // (nominal * 60)) % 60
    h = (n // (nominal * 3600)) % 24
    return "%02d:%02d:%02d%s%02d" % (h, m, s, ";" if d else ":", f)


def parse_tc(text):
    """'01:00:00:00' / '01:00:00;00' / '01000000' -> (h, m, s, f, drop) or ValueError."""
    t = text.strip()
    drop = ";" in t
    parts = re.split(r"[:;.,]", t) if re.search(r"[:;.,]", t) else None
    if parts is None:
        digits = "".join(c for c in t if c.isdigit()).zfill(8)[-8:]
        parts = [digits[0:2], digits[2:4], digits[4:6], digits[6:8]]
    if len(parts) != 4 or not all(p.strip().isdigit() for p in parts):
        raise ValueError("timecode needs 4 parts: HH:MM:SS:FF")
    h, m, s, f = (int(p) for p in parts)
    if h > 23 or m > 59 or s > 59:
        raise ValueError("timecode out of range")
    return h, m, s, f, drop


def tc_for_rate(text, rate_name, src_nominal=None):
    """Re-express a timecode at another frame rate, keeping its clock value
    (01:00:00:00 stays 01:00:00:00). Raises ValueError for bad input."""
    h, m, s, f, drop = parse_tc(text)
    nominal = RATE[rate_name][3]
    if src_nominal and src_nominal != nominal:
        f = int(round(f * nominal / float(src_nominal)))
        if f >= nominal:
            f = nominal - 1
    if f >= nominal:
        raise ValueError("frame %d is too high for %s fps" % (f, rate_name))
    drop = drop and _drop(nominal) > 0
    if drop and s == 0 and m % 10 and f < _drop(nominal):
        f = _drop(nominal)          # labels that don't exist in drop-frame
    return "%02d:%02d:%02d%s%02d" % (h, m, s, ";" if drop else ":", f)


def _read_moov(f):
    """The 'moov' atom of a QuickTime / MP4 file (bytes) or None."""
    size = os.fstat(f.fileno()).st_size
    pos = 0
    while pos + 8 <= size:
        f.seek(pos)
        n, typ = struct.unpack(">I4s", f.read(8))
        hdr = 8
        if n == 1:
            n = struct.unpack(">Q", f.read(8))[0]
            hdr = 16
        elif n == 0:
            n = size - pos
        if n < hdr:
            return None
        if typ == b"moov":
            return f.read(n - hdr) if n <= 256 << 20 else None
        pos += n
    return None


def _atoms(buf):
    i = 0
    while i + 8 <= len(buf):
        n, typ = struct.unpack(">I4s", buf[i:i + 8])
        hdr = 8
        if n == 1:
            n = struct.unpack(">Q", buf[i + 8:i + 16])[0]
            hdr = 16
        elif n == 0:
            n = len(buf) - i
        if n < hdr:
            return
        yield typ, buf[i + hdr:i + n]
        i += n


def _child(buf, *path_):
    for name in path_:
        buf = next((b for t, b in _atoms(buf) if t == name), None)
        if buf is None:
            return None
    return buf


def read_mov_codec(path):
    """Video codec fourcc of a QuickTime / MP4 file ('AVdn' = DNxHD, 'avc1' = H.264 ...) or None."""
    try:
        with open(path, "rb") as f:
            moov = _read_moov(f)
        if not moov:
            return None
        for typ, trak in _atoms(moov):
            if typ != b"trak":
                continue
            mdia = _child(trak, b"mdia")
            hdlr = _child(mdia, b"hdlr") if mdia else None
            if hdlr and hdlr[8:12] == b"vide":
                stsd = _child(mdia, b"minf", b"stbl", b"stsd")
                if stsd and len(stsd) >= 16:
                    return stsd[12:16].decode("latin-1")
    except (OSError, struct.error):
        return None
    return None


def is_pro_tools_ready(path):
    """True for a DNxHD .mov (what Convert video makes)."""
    return path.lower().endswith(".mov") and read_mov_codec(path) == "AVdn"


def read_mov_timecode(path):
    """Start timecode of a QuickTime/MP4 file's timecode track, or None."""
    atoms, child = _atoms, _child
    try:
        with open(path, "rb") as f:
            moov = _read_moov(f)
            if moov is None:
                return None
            for typ, trak in atoms(moov):
                if typ != b"trak":
                    continue
                mdia = child(trak, b"mdia")
                hdlr = child(mdia, b"hdlr") if mdia else None
                if not hdlr or hdlr[8:12] != b"tmcd":
                    continue
                stbl = child(mdia, b"minf", b"stbl")
                stsd = child(stbl, b"stsd") if stbl else None
                if not stsd or len(stsd) < 8 + 34 or stsd[12:16] != b"tmcd":
                    continue
                e = stsd[8:]
                flags, timescale, fdur, nframes = struct.unpack(">IIIB", e[20:33])
                if not nframes:
                    continue
                co = child(stbl, b"stco")
                if co and len(co) >= 12:
                    off = struct.unpack(">I", co[8:12])[0]
                else:
                    co = child(stbl, b"co64")
                    if not co or len(co) < 16:
                        continue
                    off = struct.unpack(">Q", co[8:16])[0]
                f.seek(off)
                frame = struct.unpack(">I", f.read(4))[0]
                return frames_to_tc(frame, nframes, bool(flags & 1))
    except (OSError, struct.error, ValueError):
        return None
    return None


# ------------------------------------------------------------------ probe / convert
def _frac(s):
    try:
        a, _, b = str(s).partition("/")
        return float(a) / float(b or 1)
    except (ValueError, ZeroDivisionError):
        return 0.0


def probe(ffprobe, path):
    out = subprocess.run([ffprobe, "-v", "error", "-print_format", "json", "-show_streams", "-show_format", path],
                         capture_output=True, creationflags=NO_WINDOW, timeout=60)
    if out.returncode:
        raise RuntimeError(out.stderr.decode("utf-8", "replace").strip().splitlines()[-1:] or "can't read file")
    d = json.loads(out.stdout.decode("utf-8", "replace"))
    streams = d.get("streams", [])
    v = next((s for s in streams if s.get("codec_type") == "video"
              and not s.get("disposition", {}).get("attached_pic")), None)
    if not v:
        raise RuntimeError("no video in this file")
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    fps = _frac(v.get("avg_frame_rate"))
    rname = match_rate(fps) or match_rate(_frac(v.get("r_frame_rate")))
    tc = (d.get("format", {}).get("tags", {}).get("timecode") or v.get("tags", {}).get("timecode")
          or next((s.get("tags", {}).get("timecode") for s in streams if s.get("tags", {}).get("timecode")), None))
    return {
        "width": v.get("width"), "height": v.get("height"), "codec": v.get("codec_name"),
        "fps": fps or _frac(v.get("r_frame_rate")), "rate": rname,
        "interlaced": v.get("field_order") in ("tt", "bb", "tb", "bt"),
        "duration": float(d.get("format", {}).get("duration") or 0),
        "audio": a is not None, "channels": int(a.get("channels") or 2) if a else 0,
        "timecode": tc,
    }


def ff_escape(text):
    return text.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")


def build_command(ffmpeg, src, dst, info, rate, tc=None, burn=False):
    name, exact, ffrate, nominal, mbps = RATE[rate]
    vf = []
    if info.get("interlaced"):
        vf.append("bwdif=mode=send_frame")
    vf += ["fps=%s" % ffrate,
           "scale=1920:1080:force_original_aspect_ratio=decrease:flags=lanczos:out_color_matrix=bt709:out_range=tv",
           "pad=1920:1080:(ow-iw)/2:(oh-ih)/2", "setsar=1"]
    if burn and tc:
        font = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts", "consola.ttf").replace("\\", "/")
        vf.append("drawtext=fontfile='%s':timecode='%s':rate=%s:fontsize=46:fontcolor=white:"
                  "box=1:boxcolor=black@0.65:boxborderw=10:x=(w-tw)/2:y=h-th-36"
                  % (ff_escape(font), ff_escape(tc), ffrate))
    vf.append("format=yuv422p")
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-y", "-i", src, "-map", "0:v:0"]
    if info.get("audio"):
        cmd += ["-map", "0:a:0"]
    cmd += ["-vf", ",".join(vf), "-c:v", "dnxhd", "-b:v", "%dM" % mbps,
            "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv"]
    if info.get("audio"):
        cmd += ["-c:a", "pcm_s16le", "-ar", "48000"]
        if info.get("channels", 2) > 2:
            cmd += ["-ac", "2"]
    if tc:
        cmd += ["-timecode", tc]
    cmd += ["-map_metadata", "-1", "-f", "mov", "-progress", "pipe:1", "-nostats", dst]
    return cmd


def convert(ffmpeg, src, dst, info, rate, tc=None, burn=False, progress=None, cancel=None, log=None):
    """Encode src -> dst. Returns None on success, else an error message ('cancelled' if cancelled)."""
    part = dst + ".part"
    cmd = build_command(ffmpeg, src, part, info, rate, tc, burn)
    if log:
        log("convert: %s" % subprocess.list2cmdline(cmd))
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=NO_WINDOW)
    err = collections.deque(maxlen=20)
    t = threading.Thread(target=lambda: [err.append(l.decode("utf-8", "replace").rstrip()) for l in p.stderr],
                         daemon=True)
    t.start()
    dur = info.get("duration") or 0
    watcher = None
    if cancel:
        def watch():
            cancel.wait()
            if p.poll() is None:
                p.kill()
        watcher = threading.Thread(target=watch, daemon=True)
        watcher.start()
    for line in p.stdout:
        k, _, v = line.decode("ascii", "replace").strip().partition("=")
        if k == "out_time_us" and progress and dur:
            try:
                progress(min(1.0, int(v) / 1e6 / dur))
            except ValueError:
                pass
    rc = p.wait()
    t.join(2)
    if cancel and cancel.is_set():
        _rm(part)
        return "cancelled"
    if rc:
        _rm(part)
        msg = [l for l in err if l.strip()]
        if log:
            log("ffmpeg failed (%d):\n%s" % (rc, "\n".join(msg)))
        return msg[-1] if msg else "ffmpeg failed (%d)" % rc
    os.replace(part, dst)
    if progress:
        progress(1.0)
    return None


def _rm(p):
    try:
        os.remove(p)
    except OSError:
        pass


def output_name(src):
    stem = os.path.splitext(os.path.basename(src))[0]
    return (stem if stem.upper().endswith("_PICLOCK") else stem + "_PICLOCK") + ".mov"
