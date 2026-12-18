"""Find the video of the session open in Pro Tools (works with Pro Tools 12,
which has no scripting API): looks at the files Pro Tools has open.

  1. AvidVideoEngine.exe holds the session's video open (Video Engine on)
  2. ProTools.exe holds the session's WaveCache.wfm and audio files open
     -> session folder -> its "Video Files" folder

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

VIDEO_EXT = (".mov", ".mp4", ".mxf", ".avi", ".mkv", ".m4v", ".mpg", ".mts", ".webm")
IS_WIN = sys.platform.startswith("win")

if IS_WIN:
    _ntdll = ctypes.WinDLL("ntdll")
    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _ntdll.NtQuerySystemInformation.argtypes = [wt.ULONG, ctypes.c_void_p, wt.ULONG, ctypes.POINTER(wt.ULONG)]
    _ntdll.NtQuerySystemInformation.restype = ctypes.c_long
    _k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    _k32.OpenProcess.restype = wt.HANDLE
    _k32.GetCurrentProcess.restype = wt.HANDLE
    _k32.DuplicateHandle.argtypes = [wt.HANDLE, wt.HANDLE, wt.HANDLE, ctypes.POINTER(wt.HANDLE),
                                     wt.DWORD, wt.BOOL, wt.DWORD]
    _k32.GetFileType.argtypes = [wt.HANDLE]
    _k32.GetFinalPathNameByHandleW.argtypes = [wt.HANDLE, wt.LPWSTR, wt.DWORD, wt.DWORD]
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


def _open_files(pids):
    """{pid: [paths of files on disk it has open]}"""
    result = {p: [] for p in pids}
    if not pids:
        return result
    buf = _system_handles()
    if buf is None:
        return result
    n = struct.unpack_from("<Q", buf, 0)[0]
    mine = {}
    for pid in pids:
        mine[pid] = []
    view = memoryview(buf)[16:16 + _ENTRY.size * n]
    for _obj, pid, hval, _acc, _bt, _typ, _attr, _res in _ENTRY.iter_unpack(view):
        if pid in mine:
            mine[pid].append(hval)
    del view, buf
    me = _k32.GetCurrentProcess()
    path = ctypes.create_unicode_buffer(1024)
    for pid, handles in mine.items():
        hp = _k32.OpenProcess(0x0040, False, pid)              # PROCESS_DUP_HANDLE
        if not hp:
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
    return None


def _videos_in(folder):
    try:
        return [os.path.join(folder, n) for n in os.listdir(folder) if n.lower().endswith(VIDEO_EXT)]
    except OSError:
        return []


def find_session_video():
    """-> dict(video=..., session=..., session_name=...) or None."""
    if not IS_WIN:
        return None
    pids = _pids_by_name({"protools.exe", "avidvideoengine.exe"})
    pt, engine = pids.get("protools.exe"), pids.get("avidvideoengine.exe")
    if pt is None:
        return None
    files = _open_files([p for p in (pt, engine) if p is not None])

    session = _session_dir(files.get(pt, []))
    engine_videos = [f for f in files.get(engine, []) if f.lower().endswith(VIDEO_EXT)] if engine else []

    video = None
    if session:
        inside = [v for v in engine_videos if os.path.normcase(v).startswith(os.path.normcase(session) + os.sep)]
        if inside:
            video = inside[0]
        else:
            vids = _videos_in(os.path.join(session, "Video Files"))
            if vids:
                video = max(vids, key=lambda v: os.path.getmtime(v))   # several: the newest
    elif engine_videos:
        video = engine_videos[0]
    if not video or not os.path.isfile(video):
        return None
    if not session:
        session = os.path.dirname(os.path.dirname(video))
    return {"video": os.path.normpath(video), "session": session,
            "session_name": os.path.basename(session.rstrip("\\/"))}
