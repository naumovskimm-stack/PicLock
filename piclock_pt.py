"""Find the video of the session open in Pro Tools (works with Pro Tools 12,
which has no scripting API): looks at the files Pro Tools has open.

  1. AvidVideoEngine.exe holds the session's video open (Video Engine on)
  2. ProTools.exe holds the session's WaveCache.wfm and audio files open
     -> session folder -> its "Video Files" folder
     (or any other open file whose folder, or one above it, has a .ptx in it)

Read-only: nothing in Pro Tools or the session is changed.

Uses the Windows API directly through ctypes (no psutil): ctypes lets go of
Python's interpreter lock during every system call, so a scan running in a
background thread never freezes the window or the sync engine.
"""
import collections
import ctypes
import os
import struct
import sys
from ctypes import wintypes as wt

import piclock_convert

VIDEO_EXT = (".mov", ".mp4", ".mxf", ".avi", ".mkv", ".m4v", ".mpg", ".mts", ".webm")
IS_WIN = sys.platform.startswith("win")

if IS_WIN:
    _ntdll = ctypes.WinDLL("ntdll")
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _ntdll.NtQuerySystemInformation.argtypes = [wt.ULONG, ctypes.c_void_p, wt.ULONG, ctypes.POINTER(wt.ULONG)]
    _ntdll.NtQuerySystemInformation.restype = ctypes.c_long
    _ntdll.NtQueryInformationProcess.argtypes = [wt.HANDLE, wt.ULONG, ctypes.c_void_p, wt.ULONG,
                                                 ctypes.POINTER(wt.ULONG)]
    _ntdll.NtQueryInformationProcess.restype = ctypes.c_long
    _k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    _k32.OpenProcess.restype = wt.HANDLE
    _k32.GetCurrentProcess.restype = wt.HANDLE
    _k32.DuplicateHandle.argtypes = [wt.HANDLE, wt.HANDLE, wt.HANDLE, ctypes.POINTER(wt.HANDLE),
                                     wt.DWORD, wt.BOOL, wt.DWORD]
    _k32.GetFileType.argtypes = [wt.HANDLE]
    _k32.GetFinalPathNameByHandleW.argtypes = [wt.HANDLE, wt.LPWSTR, wt.DWORD, wt.DWORD]
    _k32.QueryDosDeviceW.argtypes = [wt.LPCWSTR, wt.LPWSTR, wt.DWORD]
    _k32.CloseHandle.argtypes = [wt.HANDLE]
    _k32.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
    _k32.CreateToolhelp32Snapshot.restype = wt.HANDLE

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [("dwSize", wt.DWORD), ("cntUsage", wt.DWORD), ("th32ProcessID", wt.DWORD),
                    ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wt.DWORD),
                    ("cntThreads", wt.DWORD), ("th32ParentProcessID", wt.DWORD),
                    ("pcPriClassBase", ctypes.c_long), ("dwFlags", wt.DWORD), ("szExeFile", wt.WCHAR * 260)]
    _k32.Process32FirstW.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    _k32.Process32NextW.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]


# What the last scan saw, for the log and the status line.
last_scan = {"pt": False, "denied": False, "session": None, "files": []}


def _dos_path(handle):
    """Path of an open file on drives that have no regular mount point (some
    virtual, cloud and RAM drives), or None."""
    buf = ctypes.create_unicode_buffer(1024)
    if not _k32.GetFinalPathNameByHandleW(handle, buf, 1024, 2):      # VOLUME_NAME_NT: \\Device\\X\\...
        return None
    nt = buf.value
    dev = ctypes.create_unicode_buffer(1024)
    for c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        if _k32.QueryDosDeviceW(c + ":", dev, 1024) and nt.lower().startswith(dev.value.lower() + "\\"):
            return c + ":" + nt[len(dev.value):]
    return None


def _pids_by_name(names):
    """{lowercase exe name: pid} for the wanted names."""
    out = {}
    snap = _k32.CreateToolhelp32Snapshot(0x2, 0)              # TH32CS_SNAPPROCESS
    if not snap or snap == wt.HANDLE(-1).value:
        return out
    try:
        e = PROCESSENTRY32W(); e.dwSize = ctypes.sizeof(e)
        ok = _k32.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            n = e.szExeFile.lower()
            if n in names:
                out[n] = e.th32ProcessID
            ok = _k32.Process32NextW(snap, ctypes.byref(e))
    finally:
        _k32.CloseHandle(snap)
    return out


def _system_handles():
    """Raw system handle table (SystemExtendedHandleInformation)."""
    size = 4 << 20
    for _ in range(8):
        buf = ctypes.create_string_buffer(size)
        need = wt.ULONG()
        st = _ntdll.NtQuerySystemInformation(64, buf, size, ctypes.byref(need)) & 0xFFFFFFFF
        if st == 0:
            return buf
        if st != 0xC0000004:                                  # STATUS_INFO_LENGTH_MISMATCH
            return None
        size = max(size * 2, need.value + (1 << 20))
    return None


_ENTRY = struct.Struct("<QQQIHHII")                            # SYSTEM_HANDLE_TABLE_ENTRY_INFO_EX (x64)
_PENTRY = struct.Struct("<QQQIIII")                            # PROCESS_HANDLE_TABLE_ENTRY_INFO (x64)


def _process_handles(hp):
    """[(handle value, object type index)] of one process, asked of that
    process alone (Windows 8+): far cheaper than reading the handle table of
    the whole system. None if Windows won't tell."""
    size = 256 << 10
    for _ in range(8):
        buf = ctypes.create_string_buffer(size)
        need = wt.ULONG()
        st = _ntdll.NtQueryInformationProcess(hp, 51, buf, size, ctypes.byref(need)) & 0xFFFFFFFF
        if st == 0:
            n = struct.unpack_from("<Q", buf, 0)[0]
            return [(e[0], e[4]) for e in _PENTRY.iter_unpack(memoryview(buf)[16:16 + _PENTRY.size * n])]
        if st != 0xC0000004:                                  # STATUS_INFO_LENGTH_MISMATCH
            return None
        size = max(size * 2, need.value + (64 << 10))
    return None


_file_type = None


def _file_type_index():
    """The object type number Windows gives file handles (it differs between
    Windows versions): found once, by looking at a file PicLock opens itself."""
    global _file_type
    if _file_type is None:
        me = _k32.GetCurrentProcess()
        with open(sys.executable, "rb") as f:
            import msvcrt
            mine = msvcrt.get_osfhandle(f.fileno())
            for hv, typ in _process_handles(me) or ():
                if hv == mine:
                    _file_type = typ
                    break
        if _file_type is None:
            _file_type = -1                                   # unknown: check every handle
    return _file_type


def _open_files(pids):
    """{pid: [paths of files on disk it has open]}"""
    result = {p: [] for p in pids}
    if not pids:
        return result
    ftype = _file_type_index()
    mine = {}
    rest = []
    for pid in pids:
        hp = _k32.OpenProcess(0x0440, False, pid)              # PROCESS_DUP_HANDLE | QUERY_INFORMATION
        hs = None
        if hp:
            try:
                hs = _process_handles(hp)
            finally:
                _k32.CloseHandle(hp)
        if hs is None:
            rest.append(pid)
        else:
            mine[pid] = [hv for hv, typ in hs if ftype < 0 or typ == ftype]
    if rest:                                                  # old way: the whole system's table
        buf = _system_handles()
        if buf is not None:
            n = struct.unpack_from("<Q", buf, 0)[0]
            for pid in rest:
                mine[pid] = []
            view = memoryview(buf)[16:16 + _ENTRY.size * n]
            for _obj, pid, hval, _acc, _bt, _typ, _attr, _res in _ENTRY.iter_unpack(view):
                if pid in mine and pid in rest and (ftype < 0 or _typ == ftype):
                    mine[pid].append(hval)
            del view, buf
    me = _k32.GetCurrentProcess()
    path = ctypes.create_unicode_buffer(1024)
    for pid, handles in mine.items():
        hp = _k32.OpenProcess(0x0040, False, pid)              # PROCESS_DUP_HANDLE
        if not hp:
            last_scan["denied"] = True                         # e.g. it runs as administrator
            continue
        try:
            for hv in handles:
                dup = wt.HANDLE()
                if not _k32.DuplicateHandle(hp, wt.HANDLE(hv), me, ctypes.byref(dup), 0, False, 2):
                    continue
                try:
                    if _k32.GetFileType(dup) != 1:             # FILE_TYPE_DISK only (never pipes)
                        continue
                    if _k32.GetFinalPathNameByHandleW(dup, path, 1024, 0):
                        p = path.value
                        if p.startswith("\\\\?\\UNC\\"):
                            p = "\\\\" + p[8:]
                        elif p.startswith("\\\\?\\"):
                            p = p[4:]
                        result[pid].append(p)
                    else:
                        p = _dos_path(dup)
                        if p:
                            result[pid].append(p)
                finally:
                    _k32.CloseHandle(dup)
        finally:
            _k32.CloseHandle(hp)
    return result


def _session_dir(pt_files):
    """Session folder from the files Pro Tools.exe has open."""
    for f in pt_files:                                   # WaveCache.wfm sits in the session folder
        if os.path.basename(f).lower() == "wavecache.wfm":
            return os.path.dirname(f)
    counts = collections.Counter()
    for f in pt_files:                                   # ...\<session>\Audio Files\x.wav
        parts = os.path.normpath(f).split(os.sep)
        low = [p.lower() for p in parts]
        if "audio files" in low:
            i = len(low) - 1 - low[::-1].index("audio files")
            counts[os.sep.join(parts[:i])] += 1
    for d, _ in counts.most_common():
        try:
            if any(n.lower().endswith((".ptx", ".ptf")) for n in os.listdir(d)):
                return d
        except OSError:
            continue
    # a session without audio yet, or with its audio elsewhere: any open file
    # that sits in (or up to 3 folders below) a folder with a session file
    seen = {}

    def has_session(d):
        if d not in seen:
            try:
                seen[d] = any(n.lower().endswith((".ptx", ".ptf")) for n in os.listdir(d))
            except OSError:
                seen[d] = False
        return seen[d]
    system = tuple(os.path.normcase(os.environ[v]) + os.sep for v in
                   ("ProgramFiles", "ProgramFiles(x86)", "ProgramData", "SystemRoot", "APPDATA", "LOCALAPPDATA")
                   if os.environ.get(v))
    counts.clear()
    for f in pt_files:
        if os.path.normcase(f).startswith(system):
            continue
        d = os.path.dirname(os.path.normpath(f))
        for _ in range(4):
            if os.path.dirname(d) == d:                  # the drive itself
                break
            if os.path.basename(d).lower() != "session file backups" and has_session(d):
                counts[d] += 1
                break
            d = os.path.dirname(d)
    return counts.most_common(1)[0][0] if counts else None


def _videos_in(folder):
    try:
        return [os.path.join(folder, n) for n in os.listdir(folder) if n.lower().endswith(VIDEO_EXT)]
    except OSError:
        return []


def newest_video(folder):
    """The most recently modified video in this folder and its subfolders, or None."""
    best = None
    for d, _dirs, _files in os.walk(folder):
        for v in _videos_in(d):
            try:
                t = os.path.getmtime(v)
            except OSError:
                continue
            if best is None or t > best[0]:
                best = (t, v)
    return os.path.normpath(best[1]) if best else None


def being_written(path):
    """True while another program still has the file open for writing (copy, download, export)."""
    if not IS_WIN:
        return False
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.restype = ctypes.c_void_p
    k.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
                              ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
    k.CloseHandle.argtypes = [ctypes.c_void_p]
    # read access, letting others read but not write: refused if someone is writing
    h = k.CreateFileW(path, 0x80000000, 1, None, 3, 0, None)
    if h is None or h == ctypes.c_void_p(-1).value:
        return ctypes.get_last_error() == 32         # ERROR_SHARING_VIOLATION
    k.CloseHandle(h)
    return False


_ready_cache = {}


def _ready(path):
    """Pro Tools-ready (DNxHD .mov)? Cached per file size + date."""
    try:
        st = os.stat(path)
    except OSError:
        return False
    key = (os.path.normcase(path), st.st_size, st.st_mtime)
    if key not in _ready_cache:
        if len(_ready_cache) > 500:
            _ready_cache.clear()
        _ready_cache[key] = piclock_convert.is_pro_tools_ready(path)
    return _ready_cache[key]


def find_session_video():
    """-> dict(video=..., session=..., session_name=..., unconverted=[...]) or None.
    unconverted: videos in the session's Video Files that aren't DNxHD .mov and
    have no converted copy (<name>_PICLOCK.mov) next to them."""
    last_scan.update(pt=False, denied=False, session=None, files=[])
    if not IS_WIN:
        return None
    if os.environ.get("PICLOCK_TEST_SESSION"):          # for testing: pretend this session is open
        session, engine_videos = os.environ["PICLOCK_TEST_SESSION"], []
    else:
        pids = _pids_by_name({"protools.exe", "avidvideoengine.exe"})
        pt, engine = pids.get("protools.exe"), pids.get("avidvideoengine.exe")
        if pt is None:
            return None
        last_scan["pt"] = True
        files = _open_files([p for p in (pt, engine) if p is not None])
        last_scan["files"] = files.get(pt, [])
        session = _session_dir(files.get(pt, []) + files.get(engine, []))
        engine_videos = [f for f in files.get(engine, []) if f.lower().endswith(VIDEO_EXT)] if engine else []

    video = None
    unconverted = []
    last_scan["session"] = session
    if session:
        vids = _videos_in(os.path.join(session, "Video Files"))
        ready = [v for v in vids if _ready(v)]
        names = {os.path.basename(v).lower() for v in vids}
        unconverted = [v for v in vids if v not in ready
                       and piclock_convert.output_name(v).lower() not in names]
        inside = [v for v in engine_videos if os.path.normcase(v).startswith(os.path.normcase(session) + os.sep)]
        if inside:
            video = inside[0]
        elif vids:
            # several: the newest Pro Tools-ready one, else the newest of any kind
            video = max(ready or vids, key=lambda v: os.path.getmtime(v))
    elif engine_videos:
        video = engine_videos[0]
    if not video or not os.path.isfile(video):
        return None
    if not session:
        session = os.path.dirname(os.path.dirname(video))
    return {"video": os.path.normpath(video), "session": session,
            "session_name": os.path.basename(session.rstrip("\\/")),
            "unconverted": [os.path.normpath(v) for v in unconverted]}
