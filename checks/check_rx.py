"""Checks for piclock_rx without RX or Pro Tools. Run: python check_rx.py [app folder]"""
import io, os, struct, sys, tempfile, time
sys.path.insert(0, os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(__file__), "..")))
import piclock_rx as rx
from piclock_core import MTCReceiver, SyncEngine, PlayerBase, TCRate

bad = []
def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name)
    if not ok: bad.append(name)

def wav(ref=1801056000, frames=405120, bext=True, rf64=True, complete=True):
    fmt = struct.pack("<HHIIHH", 3, 1, 48000, 192000, 4, 32)
    data = b"\0" * (frames * 4)
    out = b""
    if rf64:
        out += b"ds64" + struct.pack("<IQQQI", 28, 0, len(data), frames, 0)
    out += b"fmt " + struct.pack("<I", len(fmt)) + fmt
    out += b"data" + struct.pack("<I", 0xFFFFFFFF if rf64 else len(data)) + data
    if bext:
        d = bytearray(602); d[338:346] = struct.pack("<Q", ref)
        out += b"bext" + struct.pack("<I", len(d)) + bytes(d)
    if not complete:
        out = out[:len(out) // 2]
    return (b"RF64" if rf64 else b"RIFF") + struct.pack("<I", 0xFFFFFFFF) + b"WAVE" + out

def raises(f):
    try: f(); return False
    except (ValueError, struct.error): return True

for big in (True, False):
    s, n = rx.parse_clip(io.BytesIO(wav(rf64=big)))
    check("clip start and length, %s" % ("RF64" if big else "plain"), abs(s - 37522.0) < 1e-6 and abs(n - 8.44) < 1e-6)
check("no time stamp is refused", raises(lambda: rx.parse_clip(io.BytesIO(wav(bext=False)))))
check("half-written file is refused", raises(lambda: rx.parse_clip(io.BytesIO(wav(complete=False)))))
check("clock text", rx.parse_clock("00:01:02.345") == 62.345)
check("other clock text is refused", raises(lambda: rx.parse_clock("00:01:02:12")) and raises(lambda: rx.parse_clock("48000")))
m = rx.TITLE.match("iZotope RX 12 Advanced Audio Editor - Pro Tools 1")
check("tab from the title", m and m.group(1) == "12" and m.group(2) == "Pro Tools 1")
check("title without a file", rx.TITLE_NO_FILE.match("iZotope RX 12 Advanced Audio Editor") is not None)
check("module window is not RX", not rx.TITLE.match("Spectral Repair"))

with tempfile.TemporaryDirectory() as d:
    def put(name, data, age=0.0):
        p = os.path.join(d, name)
        open(p, "wb").write(data)
        t = time.time() - age; os.utime(p, (t, t)); return p
    none = lambda: (0.0, "")
    w = rx.ClipWatch(lambda v: d, none)
    check("tab without a sent clip", w.look(12, "song.wav", 0) == (None, "this file has no position in the session"))
    put("Pro Tools 1 [rx-connect] 1 ready.wav", wav())
    check("waits until the file settles", w.look(12, "Pro Tools 1", 1.0)[0] is None)
    got = w.look(12, "Pro Tools 1", 1.3)
    check("reads the sent clip", got[1] == "" and abs(got[0][0] - 37522.0) < 1e-6)
    put("Pro Tools 1 [rx-connect] 1 ready.wav", wav(ref=48000 * 36000, frames=4800))
    check("a new send never keeps the old start", w.look(12, "Pro Tools 1", 2.0)[0] is None)
    check("new start read", abs(w.look(12, "Pro Tools 1", 2.3)[0][0] - 36000.0) < 1e-6)
    one, two = "Pro Tools 1 [rx-connect] 1 ready.wav", "Pro Tools 1 [rx-connect] 2 ready.wav"
    def look(t, watch=w):                     # two looks: the file has to settle
        watch.look(12, "Pro Tools 1", t)
        return watch.look(12, "Pro Tools 1", t + 0.3)
    put(two, wav(), age=3600)
    check("an old second clip is ignored", look(3.0)[1] == "")
    os.remove(os.path.join(d, two))
    look(4.0)
    put(one, wav(frames=4801)); look(10.0); put(two, wav(frames=4802))
    check("two clips sent at once are refused", "several" in look(10.5)[1])
    check("...and stay refused", "several" in look(14.0)[1])
    put(one, wav(ref=48000 * 100, frames=4803))
    got = look(15.0)
    check("one clip 5 s after two is accepted", got[1] == "" and got[0][0] == 100.0)
    check("...and stays accepted", look(16.0) == got)
    put(one, wav(frames=4804)); look(20.0); put(two, wav(frames=4805))
    check("two clips after one are refused", "several" in look(20.6)[1])
    put(two, wav(frames=4806)); look(25.0); put(one, wav(frames=4807))
    check("two clips again, written second first: refused", "several" in look(25.6)[1])
    put(one, wav(frames=4808)); look(29.0); put(one, wav(frames=4809))
    check("one clip still being written is one clip", look(29.5)[1] == "")
    put(one, wav(frames=4810)); put(two, wav(frames=4811))
    check("fresh start next to two new files: refused", "several" in look(100.0, rx.ClipWatch(lambda v: d, none))[1])
    os.remove(os.path.join(d, one)); os.remove(os.path.join(d, two))
    check("RX removed the files: no position", "no position" in look(101.0)[1])
    put(one, wav(frames=4812))
    check("the next single send is read", look(102.0)[1] == "")

# ---- the Handle length
with tempfile.TemporaryDirectory() as d:
    p = os.path.join(d, "Pro Tools 1 [rx-connect] 1 ready.wav")
    def send(frames):
        open(p, "wb").write(wav(ref=48000 * 36000, frames=frames))
    pro, asked, log = [(2.0, "")], [], []
    def handle():
        asked.append(1); return pro[0]
    w = rx.ClipWatch(lambda v: d, handle, log.append)
    def look(t):
        return w.look(12, "Pro Tools 1", t)
    send(387840)                                    # 8.08 s: 4.08 s and two handles
    look(1.0); got = look(1.3)
    check("Handle: the file starts that much before the time stamp",
          got[1] == "" and abs(got[0][0] - 35998.0) < 1e-6 and abs(got[0][1] - 8.08) < 1e-6)
    pro[0] = (0.0, "")
    check("...read once for a send, and logged", look(2.0) == got and len(asked) == 1 and len(log) == 1)
    send(195840); look(3.0)
    check("...read again for the next send", abs(look(3.3)[0][0] - 36000.0) < 1e-6 and len(asked) == 2)
    pro[0] = (None, "can't read it")
    send(195841); look(4.0)
    check("unreadable: not followed, with the reason", look(4.3) == (None, "can't read it"))
    look(4.5)
    check("...not asked again at once", len(asked) == 3)
    pro[0] = (1.0, "")
    check("...and followed once it can be read", abs(look(5.4)[0][0] - 35999.0) < 1e-6)
    pro[0] = (5.0, "")
    send(195842); look(6.0)                         # 4.08 s can't hold two 5 s handles
    check("a Handle too long for the clip is refused", "too long" in look(6.3)[1])

import piclock_handle as h
check("footer words", h.parse_footer(["SEND", "WHOLE", "FILE", "2.00", "RENDER"]) == 2.0
      and h.parse_footer(["FILE", "O.5O"]) == 0.5 and h.parse_footer(["10,00"]) == 10.0)
check("anything else is refused", h.parse_footer(["200"]) is None and h.parse_footer(["2.0"]) is None
      and h.parse_footer([]) is None and h.parse_footer(["2.00", "3.00"]) is None)
check("two readings must agree", h.agree([["2.00"], ["2.00"]]) == 2.0
      and h.agree([["2.00"], ["7.00"]]) is None and h.agree([["2.00"], ["RENDER"]]) is None)

# ---- position between RX's updates
T = rx.RXTrack()
CLIP = (37522.0, 8.44)
T.update(100.0, 0.0, False, "Pro Tools 1", CLIP)
s = T.state(100.0)
check("stopped: position is start + clock", s.usable and s.pos == 37522.0 and not s.playing and s.moves == 0)
t = 100.0
for i in range(32):
    t = 101.0 + i * 0.0625
    T.update(t + 0.004, i * 0.0625, True, "Pro Tools 1", CLIP)
s = T.state(t + 0.03)
check("playing: runs on between updates", s.playing and abs(s.pos - (37522.0 + t + 0.03 - 101.0 - 0.004)) < 0.002)
check("stalled clock does not run away", T.state(t + 0.9).pos <= 37522.0 + 31 * 0.0625 + rx.RXTrack.AHEAD + 1e-9)
check("no reads: busy, not usable", not T.state(t + 2.0).usable and T.state(t + 2.0).problem == "RX is busy")
m0 = T.state(t).moves
T.update(t + 0.07, 0.011, True, "Pro Tools 1", CLIP)
s = T.state(t + 0.08)
check("loop wrap jumps back at once", abs(s.pos - 37522.021) < 0.005 and s.moves > m0)
T.update(t + 0.1, 100.0, False, "Pro Tools 1", CLIP)
check("clock past the clip is refused", not T.state(t + 0.1).usable and "outside" in T.state(t + 0.1).problem)

# ---- Pro Tools or RX
class Feed:
    """A real MTCReceiver fed with MIDI, and an RXFollower's state by hand."""
    offset_ms = 40.0
    def __init__(self): self.track = rx.RXTrack()
    def state(self, now=None): return self.track.state(now)

def qf(pt, now, h=10, mn=0, sc=5, fr=0, n=16):
    v = [fr & 15, fr >> 4, sc & 15, sc >> 4, mn & 15, mn >> 4, h & 15, (h >> 4) | 2]
    for i in range(n):
        pt.on_message([0xF1, ((i % 8) << 4) | v[i % 8]], now + i * 0.01)
    return now + (n - 1) * 0.01

def locate(pt, now, sc):
    pt.on_message([0xF0, 0x7F, 0x7F, 0x01, 0x01, 0x20 | 10, 0, sc, 0, 0xF7], now)

pt, feed = MTCReceiver(), Feed()
log = []
sw = rx.SourceSwitch(pt, feed, log.append)
R = TCRate("25")
def rxread(now, v, playing=False): feed.track.update(now, v, playing, "Pro Tools 1", CLIP)
def pos(now): return sw.snapshot(now).position(R)

locate(pt, 1.0, 5)
check("Pro Tools alone: its own snapshot", pos(1.0) == pt.snapshot(1.0).position(R) == 36005.0)
rxread(2.0, 0.0)
check("RX just open and still: stays Pro Tools", pos(2.0) == 36005.0 and not sw.from_rx)
rxread(3.0, 1.5)
s = sw.snapshot(3.0)
check("click in RX: follows RX", sw.from_rx and s.position(R) == 37523.5 and s.offset_ms == 40.0 and not s.playing)
rxread(3.5, 1.5, True); rxread(3.56, 1.56, True)
check("RX plays: playing is seen by the rest of PicLock", sw.snapshot(3.57).playing)
end = qf(pt, 4.0)
rxread(end, 2.0, True)
s = sw.snapshot(end)
check("Pro Tools plays: it wins", not sw.from_rx and s.playing and getattr(s, "offset_ms", None) is None)
rxread(end + 0.01, 2.06, True)
sw.snapshot(end + 0.01)
check("...also while RX keeps moving", not sw.from_rx)
rxread(5.0, 2.06, True)
sw.snapshot(5.0)
check("after Pro Tools stops, still Pro Tools until RX moves", not sw.from_rx)
rxread(7.0, 3.0); sw.snapshot(7.0)
check("new click in RX: follows RX again", sw.from_rx and pos(7.0) == 37525.0)
locate(pt, 8.0, 9)
rxread(8.0, 3.0)
check("Pro Tools relocates: back at once", pos(8.0) == 36009.0 and not sw.from_rx)
rxread(8.2, 3.2)
check("Pro Tools keeps it for a moment", pos(8.2) == 36009.0)
rxread(9.0, 4.0)
check("then RX can take over", pos(9.0) == 37526.0)
feed.track.fail("RX is busy")
check("RX unreadable: Pro Tools, with the reason", pos(9.1) == 36009.0 and "RX is busy" in sw.status(9.1))
feed.track.clear("")
check("RX closed: Pro Tools, nothing said", pos(9.2) == 36009.0 and sw.status(9.2) == "")
check("switches are logged", any("following RX" in x for x in log) and any("back to Pro Tools" in x for x in log))
feed.track.update(9.3, 1.0, False, "Pro Tools 1", CLIP)
check("RX ready or followed: the window says nothing", sw.status(9.3) == "")
feed.track.fail(rx.NO_FILE)
check("RX open with no file: nothing said", sw.status(9.3) == "")
sw.tc_rate = TCRate("24")
check("rate, loops and wake-up pass through", pt.tc_rate.name == "24" and sw.activity is pt.activity
      and sw.loop_status(9.0) == pt.loop_status(9.0))

# ---- the engine uses RX's own offset
class P(PlayerBase):
    def is_loaded(self): return True
    def length(self): return 100000.0
    def fps(self): return 25.0
feed.track = rx.RXTrack()
pt, = (MTCReceiver(),)
sw = rx.SourceSwitch(pt, feed, lambda m: None)
locate(pt, 1.0, 5)
e = SyncEngine(sw, P()); e.start_tc_text = "10:00:00:00"; e.offset_ms = 200.0
e.step(1.0)
check("engine: Pro Tools uses the picture offset", abs(e.status["video_time"] - 5.2) < 1e-6)
rxread(2.0, 0.0); e.step(2.0); rxread(3.0, 1.0); e.step(3.0)
check("engine: RX uses the RX offset", abs(e.status["video_time"] - (1522.0 + 1.0 + 0.04)) < 1e-6)

# ---- 29.97: no guessed drop / non-drop
class P2997(P):
    def fps(self): return 30000 / 1001
def run(setting, mtc):
    pt, feed.track = MTCReceiver(), rx.RXTrack()
    log = []
    sw = rx.SourceSwitch(pt, feed, log.append)
    e = SyncEngine(sw, P2997()); e.start_tc_text = "10:00:00:00"; e.rate_setting = setting
    if mtc:
        locate(pt, 0.2, 5)
    for now, v in ((2.0, 0.0), (3.0, 1.0), (4.0, 2.0)):
        rxread(now, v); e.step(now)
    return sw, pt, e, log
sw, pt, e, log = run("Auto", False)
check("29.97, no timecode: RX is not followed", not sw.from_rx and e.status["state"] == "WAITING FOR MTC")
check("...the window and the log say why", "press Play in Pro Tools once" in sw.status(4.0)
      and sum("press Play in Pro Tools once" in x for x in log) == 1)
locate(pt, 5.0, 5); rxread(5.0, 2.0); e.step(5.0); rxread(6.0, 3.0); e.step(6.0)
check("...after timecode from Pro Tools, RX is followed", sw.from_rx and "press Play" not in sw.status(6.0))
check("29.97 rate chosen by hand: followed", run("29.97 DF", False)[0].from_rx)
check("29.97 with timecode: followed", run("Auto", True)[0].from_rx)

print("\n%d failed" % len(bad))
sys.exit(1 if bad else 0)
