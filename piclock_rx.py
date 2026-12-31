"""
Following iZotope RX: a clip sent from Pro Tools with RX Connect plays in the RX
Audio Editor and the picture goes with it.

position = where the sent file starts (its time stamp, less the Handle length set
in Pro Tools) + RX's clock.

PicLock only reads: RX's window title (the active tab), its clock and transport
button through Windows UI Automation, the header of the sent clip, and a picture
of Pro Tools' AudioSuite window for the Handle length (piclock_handle). It never
clicks, moves or changes anything. RX is read on a thread of its own, never the
window's thread: a busy RX can block a read. No GUI imports here.
"""

import collections
import os
import re
import statistics
import struct
import sys
import threading
import time

import piclock_handle

TITLE = re.compile(r"^iZotope RX (\d+)\b.*Audio Editor - (.+?)\s*\*?$")
TITLE_NO_FILE = re.compile(r"^iZotope RX (\d+)\b.*Audio Editor\s*$")
TIME_FORMAT = "h:m:s.ms"        # the only clock format measured
TRANSPORT = ("Play", "Stop")
NEED_TC = "press Play in Pro Tools once (29.97 drop or non-drop isn't known yet)"

# --------------------------------------------------------------------------
# The clip RX Connect left on disk
# --------------------------------------------------------------------------


def parse_clip(f):
    """(start in seconds since 00:00:00:00, length in seconds) of a sent clip,
    read from its header. ValueError if it has no time stamp or isn't complete."""
    if f.read(12)[8:12] != b"WAVE":
        raise ValueError("not a wave file")
    big = rate = align = ref = data = None
    while True:
        head = f.read(8)
        if len(head) < 8:
            break
        kind, size = head[:4], struct.unpack("<I", head[4:])[0]
        used = 0
        if kind == b"ds64":
            d = f.read(min(size, 64))
            used = len(d)
            big = struct.unpack("<Q", d[8:16])[0]
        elif kind == b"fmt ":
            d = f.read(min(size, 64))
            used = len(d)
            rate = struct.unpack("<I", d[4:8])[0]
            align = struct.unpack("<H", d[12:14])[0]
        elif kind == b"bext":
            d = f.read(min(size, 346))
            used = len(d)
            ref = struct.unpack("<Q", d[338:346])[0]
        elif kind == b"data":
            if size == 0xFFFFFFFF:
                size = big or 0         # the true size is in ds64
            data = size
        f.seek(size - used + size % 2, 1)
    if not rate or not align or not data:
        raise ValueError("the file isn't complete")
    if ref is None:
        raise ValueError("the file has no time stamp")
    return ref / float(rate), data / float(align) / rate


def open_shared(path):
    """Read a file without getting in the way of the program that replaces it."""
    if not sys.platform.startswith("win"):
        return open(path, "rb")
    import ctypes
    import msvcrt
    from ctypes import wintypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.restype = wintypes.HANDLE
    k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                              wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    # GENERIC_READ; others may read, write and delete; OPEN_EXISTING
    h = k.CreateFileW(path, 0x80000000, 7, None, 3, 0x80, None)
    if h == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    return os.fdopen(msvcrt.open_osfhandle(h, os.O_RDONLY), "rb")


def roaming_appdata():
    """RX's own folder is under the real AppData, whatever APPDATA says."""
    if sys.platform.startswith("win"):
        import ctypes
        buf = ctypes.create_unicode_buffer(520)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 0x1A, None, 0, buf) == 0:
            return buf.value
    return os.environ.get("APPDATA", os.path.expanduser("~"))


def connect_folder(version):
    return os.path.join(roaming_appdata(), "iZotope", "RX %s Audio Editor Session Data" % version,
                        "Connect")


def sent_files(folder, tab):
    """{path: (clip number, mtime in ns, size)} of the files RX Connect left for this tab."""
    want = re.compile(re.escape(tab) + r" \[rx-connect\] (\d+) ready\.wav$", re.IGNORECASE)
    found = {}
    try:
        with os.scandir(folder) as it:
            for e in it:
                m = want.match(e.name)
                if m:
                    st = os.stat(e.path)
                    found[e.path] = (int(m.group(1)), st.st_mtime_ns, st.st_size)
    except OSError:
        pass
    return found


class LastSend:
    """Which of a tab's files the last send wrote. Ages alone can't say: after two
    clips, one clip sent soon after leaves the old second file looking just as new.
    So note which files change from one look to the next. Every send writes clip 1."""

    APART = 30.0        # s: files further apart than this come from different sends
    REWRITE = 2.0       # s: clip 1 written again after this long quiet is a new send

    def __init__(self):
        self._files = None      # as they were at the last look
        self._batch = set()
        self._changed = {}      # path: when a change was last seen
        self._last = -1e9       # when any change was last seen

    def look(self, files, now):
        """The paths of the last send."""
        if self._files is None:             # nothing to compare with: ages only
            self._batch = set(files)
            self._changed = dict.fromkeys(files, -1e9)
        else:
            changed = [p for p in files if files[p] != self._files.get(p)]
            if changed:
                again = any(files[p][0] == 1 and p in self._changed
                            and now - self._changed[p] >= self.REWRITE for p in changed)
                for p in changed:
                    self._changed[p] = now
                if now - self._last > self.APART:
                    self._batch = set(changed)
                elif again:
                    self._batch = {p for p in self._batch.union(changed)
                                   if now - self._changed[p] < self.REWRITE}
                else:
                    self._batch.update(changed)
                self._last = now
        self._files = files
        self._batch &= set(files)
        if not self._batch:
            self._batch = set(files)
        if self._batch:
            newest = max(files[p][1] for p in self._batch)
            self._batch = {p for p in self._batch if newest - files[p][1] < self.APART * 1e9}
        return self._batch


class ClipWatch:
    """The sent clip behind the active tab. Every send overwrites the same file,
    so it is read again whenever its time or size changes."""

    SETTLE = 0.2        # s a file must stay the same before it is read
    HANDLE_AGAIN = 1.0  # s before another try when the Handle length can't be read

    def __init__(self, folder_of=connect_folder, handle_of=piclock_handle.read_handle, log=None):
        self.folder_of = folder_of
        self.handle_of = handle_of
        self.log = log or (lambda text: None)
        self._handles = {}      # signature of a sent file: its Handle length
        self._no_handle = None  # (signature, when, why)
        self._sends = {}        # (folder, tab): LastSend
        self._seen = None       # (path, mtime, size)
        self._since = 0.0
        self._read = None       # the signature that was read
        self._result = (None, "reading the sent clip")

    def look(self, version, tab, now):
        """((where the file starts, its length), "") or (None, why not)."""
        folder = self.folder_of(version)
        files = sent_files(folder, tab)
        send = self._sends.setdefault((folder, tab), LastSend()).look(files, now)
        if len(send) != 1:
            self._seen = self._read = None
            return None, ("several clips were sent at once: send one clip" if send
                          else "this file has no position in the session")
        path, = send
        try:
            st = os.stat(path)
        except OSError:
            self._seen = self._read = None
            return None, "can't read the sent clip"
        sig = (path, st.st_mtime_ns, st.st_size)
        if sig != self._seen:
            # never keep the start of the clip that was there before
            self._seen, self._since, self._read = sig, now, None
        if self._read != sig:
            if now - self._since < self.SETTLE:
                return None, "reading the sent clip"
            try:
                with open_shared(path) as f:
                    self._result = (parse_clip(f), "")
                self._read = sig
            except (OSError, ValueError, struct.error) as e:
                self._since = now       # try again shortly
                return None, "can't read the sent clip (%s)" % e
        return self._with_handle(sig, now)

    def _with_handle(self, sig, now):
        """The time stamp is the selection's start; the file begins the Handle
        length earlier. Read once per send, and never guessed."""
        start, length = self._result[0]
        handle = self._handles.get(sig)
        if handle is None:
            last = self._no_handle
            if last and last[0] == sig and now - last[1] < self.HANDLE_AGAIN:
                return None, last[2]
            handle, why = self.handle_of()
            if handle is not None and handle > 0 and length <= 2 * handle:
                handle, why = None, ("Pro Tools' Handle length is %.2f s, too long for this "
                                     "%.2f s clip: send it again" % (handle, length))
            if handle is None:
                self._no_handle = (sig, now, why)
                return None, why
            self._handles[sig] = handle
            self.log("RX: Handle length %.2f s read from Pro Tools" % handle)
        return (start - handle, length), ""


# --------------------------------------------------------------------------
# What was read, turned into a position
# --------------------------------------------------------------------------


def parse_clock(text):
    """RX's clock in h:m:s.ms, as seconds. ValueError if it is something else."""
    m = re.match(r"^\s*(\d+):([0-5]\d):([0-5]\d)\.(\d{3})\s*$", text)
    if not m:
        raise ValueError(text)
    h, mn, s, ms = (int(x) for x in m.groups())
    return h * 3600 + mn * 60 + s + ms / 1000.0


class RXState:
    __slots__ = ("usable", "playing", "pos", "moves", "tab", "start", "problem")


class RXTrack:
    """Fed by the reader thread, read by anyone. Between RX's updates (16 a
    second) the position runs on from a smoothed anchor, not the last value."""

    STALE = 1.0         # s without a good read: RX is busy
    AHEAD = 0.2         # s the position may run past the last clock value
    BEHIND = 0.05
    JUMP = 0.12         # s off the anchor = a loop or a click, not jitter
    OUTSIDE = 0.5       # s past the clip's end that is still believed

    def __init__(self):
        self._lock = threading.Lock()
        self._anchors = collections.deque(maxlen=16)
        self._moves = 0             # times RX started, or its clock or clip moved
        self.clear("")

    def clear(self, problem):
        """Nothing to follow, and why ("" = RX isn't there, or following is off)."""
        with self._lock:
            self._anchors.clear()
            self._value = None
            self._playing = False
            self._clip = None
            self._last_clip = None
            self._tab = ""
            self._read_t = -10.0
            self.problem = problem

    def fail(self, problem, tab=""):
        """RX is there but can't be followed just now."""
        with self._lock:
            self.problem = problem
            self._tab = tab or self._tab
            self._clip = None
            self._anchors.clear()

    def update(self, t, value, playing, tab, clip):
        """One good read at time t: RX's clock in seconds, playing or stopped,
        and the sent clip's (start, length)."""
        with self._lock:
            start, length = clip
            if value > length + self.OUTSIDE:
                self.problem = ("RX's clock is outside the sent clip (send it again; RX's time "
                                "format must count from the start of the file)")
                self._clip = None
                self._tab = tab
                self._value = value
                return
            first = self._value is None
            if playing != self._playing:
                self._anchors.clear()
                if playing and not first:
                    self._moves += 1
            if not first and (value != self._value or
                              (self._last_clip is not None and self._last_clip != (tab, clip))):
                self._moves += 1
            if playing and (first or value != self._value):
                if self._anchors and abs(t + statistics.median(self._anchors) - value) > self.JUMP:
                    self._anchors.clear()
                if not first:       # the first value seen may be an old one
                    self._anchors.append(value - t)
            self._value, self._playing, self._tab = value, playing, tab
            self._clip, self._last_clip = clip, (tab, clip)
            self._read_t = t
            self.problem = ""

    def state(self, now):
        s = RXState()
        with self._lock:
            s.moves = self._moves
            s.tab = self._tab
            s.problem = self.problem
            s.usable = self._clip is not None and not self.problem
            if s.usable and now - self._read_t > self.STALE:
                s.usable = False
                s.problem = "RX is busy"
            s.playing, s.pos, s.start = False, None, None
            if s.usable:
                at = self._value
                s.playing = self._playing
                if self._playing and self._anchors:
                    at = now + statistics.median(self._anchors)
                    at = min(max(at, self._value - self.BEHIND), self._value + self.AHEAD)
                s.start = self._clip[0]
                s.pos = s.start + at
        return s


# --------------------------------------------------------------------------
# Reading RX (Windows)
# --------------------------------------------------------------------------


def find_rx_window():
    """(window handle, version, tab or "") of the RX Audio Editor, or None."""
    import ctypes
    from ctypes import wintypes
    u = ctypes.windll.user32
    found = []
    title = ctypes.create_unicode_buffer(512)
    cls = ctypes.create_unicode_buffer(128)

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        if u.IsWindowVisible(hwnd):
            u.GetClassNameW(hwnd, cls, 128)
            if cls.value.startswith("iZ_RX"):
                # for another program's window this never waits for that program
                u.GetWindowTextW(hwnd, title, 512)
                m = TITLE.match(title.value)
                n = m or TITLE_NO_FILE.match(title.value)
                if n:
                    found.append((int(n.group(1)), hwnd, m.group(2) if m else ""))
        return True

    u.EnumWindows(each, 0)
    if not found:
        return None
    version, hwnd, tab = max(found, key=lambda x: (bool(x[2]), x[0]))
    return hwnd, version, tab


class RXWindow:
    """RX's clock and transport button through UI Automation (the COM client:
    the older .NET one sees none of it)."""

    def __init__(self):
        sys.coinit_flags = 0        # this thread only: the window thread stays as it is
        import comtypes.client
        comtypes.client.GetModule("UIAutomationCore.dll")
        from comtypes.gen import UIAutomationClient as U
        self.U = U
        self.uia = comtypes.client.CreateObject("{ff48dba4-60ef-4201-aa87-54103eef594e}",
                                                interface=U.IUIAutomation)
        self.cache = self.uia.CreateCacheRequest()
        self.cache.AddProperty(U.UIA_NamePropertyId)
        self.cache.AddProperty(U.UIA_ValueValuePropertyId)
        self.cache.TreeScope = U.TreeScope_Subtree
        self.hwnd = None
        self._parts = None

    def _find(self, root, name):
        e = root.FindFirst(self.U.TreeScope_Descendants,
                           self.uia.CreatePropertyCondition(self.U.UIA_NamePropertyId, name))
        if not e:
            raise LookupError("no '%s' in RX" % name)
        return e

    def _children(self, element):
        """Fresh children on every call: a renamed button is a new element."""
        c = element.BuildUpdatedCache(self.cache).GetCachedChildren()
        return [c.GetElement(i) for i in range(c.Length)] if c else []

    def read(self, hwnd):
        """(clock text, time format, playing)."""
        U = self.U
        if hwnd != self.hwnd or self._parts is None:
            root = self.uia.ElementFromHandle(hwnd)
            panel = self._find(root, "TransportPanel")
            self._parts = (self._find(panel, "Clock"), self._find(panel, "Button View"),
                           self._find(panel, "Time Unit"))
            self.hwnd = hwnd
        clock, buttons, unit = self._parts
        text = "".join(e.GetCachedPropertyValue(U.UIA_ValueValuePropertyId) or ""
                       for e in self._children(clock))
        names = [e.CachedName for e in self._children(buttons)]
        if not any(n in TRANSPORT for n in names):
            raise LookupError("no Play or Stop button in RX")
        unit = unit.GetCurrentPropertyValue(U.UIA_ValueValuePropertyId)
        return text, unit, "Stop" in names

    def forget(self):
        self._parts = None


class RXFollower:
    """The reader thread. state() is safe to call from any thread and never waits
    for RX."""

    POLL_PLAY = 0.008       # s
    POLL_STOP = 0.04
    POLL_AWAY = 1.0         # no RX, or following off
    CLIP_EVERY = 0.1

    def __init__(self, enabled=True, log=print, wake=None):
        self.enabled = enabled
        self.log = log
        self.wake = wake or (lambda: None)
        self.track = RXTrack()
        self.offset_ms = 0.0
        self._thread = None
        self._kick = threading.Event()
        self._logged = None

    def start(self):
        if self._thread or not sys.platform.startswith("win"):
            return
        self._thread = threading.Thread(target=self._run, daemon=True, name="piclock-rx")
        self._thread.start()

    def set_enabled(self, on):
        self.enabled = on
        if not on:
            self.track.clear("")
        self._kick.set()

    def state(self, now=None):
        s = self.track.state(time.perf_counter() if now is None else now)
        if not self.enabled:
            s.usable, s.playing, s.pos, s.problem = False, False, None, ""
        return s

    def _note(self, text):
        if text != self._logged:
            if text or self._logged:
                self.log("RX: %s" % (text or "closed"))
            self._logged = text

    def _run(self):
        window = None
        clips = ClipWatch(log=self.log)
        clip = why = key = None
        looked = 0.0
        moves = 0
        while True:
            wait = self.POLL_AWAY
            try:
                if not self.enabled:
                    self._note("")
                    self._kick.wait(wait)
                    self._kick.clear()
                    continue
                found = find_rx_window()
                if found is None:
                    self.track.clear("")
                    self._note("")
                    if window is not None:
                        window.forget()
                    key = None
                else:
                    hwnd, version, tab = found
                    import ctypes
                    if not tab:
                        self.track.fail("no file is open")
                        key = None
                    elif ctypes.windll.user32.IsHungAppWindow(hwnd):
                        self.track.fail("RX is busy", tab)
                        wait = 0.5
                    else:
                        if window is None:
                            window = RXWindow()
                        now = time.perf_counter()
                        if (version, tab) != key or now - looked >= self.CLIP_EVERY:
                            key, looked = (version, tab), now
                            clip, why = clips.look(version, tab, now)
                        if clip is None:
                            self.track.fail(why, tab)
                            wait = 0.1
                        else:
                            t0 = time.perf_counter()
                            text, unit, playing = window.read(hwnd)
                            t = (t0 + time.perf_counter()) / 2
                            if unit != TIME_FORMAT:
                                self.track.fail("set RX's time format to %s (it shows %s)"
                                                % (TIME_FORMAT, unit), tab)
                                wait = 0.5
                            elif find_rx_window() != found:
                                wait = 0.0      # the tab changed while reading
                            else:
                                self.track.update(t, parse_clock(text), playing, tab, clip)
                                wait = self.POLL_PLAY if playing else self.POLL_STOP
                    self._note(self.track.problem or "ready, tab %s, clip starts %.3f s after 00:00"
                               % (tab, clip[0]))
            except ImportError as e:
                self.track.fail("can't read RX: a part of PicLock is missing (%s)" % e)
                self._note(self.track.problem)
                wait = 30.0
            except Exception as e:      # RX closing, run as administrator, or renamed parts
                if window is not None:
                    window.forget()
                self.track.fail("can't read RX's clock (if RX runs as administrator, "
                                "run it normally)")
                self._note("%s - %r" % (self.track.problem, e))
                wait = 1.0
            if self.track.state(time.perf_counter()).moves != moves:
                moves = self.track.state(time.perf_counter()).moves
                self.wake()
            self._kick.wait(wait)
            self._kick.clear()


# --------------------------------------------------------------------------
# One source for the sync engine
# --------------------------------------------------------------------------


class RXSnapshot:
    """The fields of MTCSnapshot, with RX's position in place of Pro Tools'."""

    def __init__(self, pt, rx, offset_ms):
        self.playing = rx.playing
        self.seconds = rx.pos
        self.tc, self.frac, self.extra, self.loop = None, 0.0, 0.0, 0.0
        self.speed = 1.0
        self.mtc_type, self.version, self.receiving = pt.mtc_type, pt.version, pt.receiving
        self.offset_ms = offset_ms

    def position(self, rate):
        return self.seconds


class SourceSwitch:
    """Pro Tools or RX. Pro Tools playing always wins. RX takes over when it
    starts or its clock moves while Pro Tools is stopped, and gives way as soon
    as Pro Tools plays or relocates."""

    HOLD = 0.5      # s Pro Tools keeps the picture after it relocates

    def __init__(self, pt, rx, log=print):
        self.pt = pt
        self.rx = rx
        self.log = log
        self.from_rx = False
        self.tab = ""
        self._lock = threading.Lock()
        self._pt_tc = None
        self._pt_until = -10.0
        self._seen = 0          # RX moves already answered
        self.video_fps = 0.0    # both set by the sync engine
        self.rate_setting = "Auto"
        self._asked = False     # NEED_TC is in the log

    def rate_unknown(self, pt):
        """At 29.97 without timecode from Pro Tools the rate would be a guess, and
        at 10 hours drop and non-drop are 36 s apart."""
        return (self.rate_setting in ("", "Auto") and pt.mtc_type is None
                and abs(self.video_fps - 30000 / 1001) < 0.02)

    # what the sync engine uses besides snapshot()
    @property
    def activity(self):
        return self.pt.activity

    @property
    def tc_rate(self):
        return self.pt.tc_rate

    @tc_rate.setter
    def tc_rate(self, rate):
        self.pt.tc_rate = rate

    def on_counter(self, digits, t=None):
        self.pt.on_counter(digits, t)

    def loop_status(self, now=None):
        return self.pt.loop_status(now)

    def snapshot(self, now=None):
        if now is None:
            now = time.perf_counter()
        pt = self.pt.snapshot(now)
        with self._lock:
            rx = self.rx.state(now)
            relocated = pt.tc is not None and pt.tc != self._pt_tc
            self._pt_tc = pt.tc
            was = self.from_rx
            if pt.playing or relocated:
                self.from_rx = False
                self._seen = rx.moves
                self._pt_until = now + self.HOLD
                reason = "Pro Tools plays" if pt.playing else "Pro Tools relocated"
            elif not rx.usable:
                self.from_rx = False
                self._seen = rx.moves
                reason = rx.problem or "RX is closed or following is off"
            elif self.rate_unknown(pt):
                self.from_rx = False
                self._seen = rx.moves
                reason = NEED_TC
                if not self._asked:
                    self._asked = True
                    self.log("RX: %s" % NEED_TC)
            elif rx.moves != self._seen and now >= self._pt_until:
                self.from_rx = True
                self._seen = rx.moves
            if self.from_rx:
                self.tab = rx.tab
            if was != self.from_rx:
                self.log("following RX: %s (clip starts %.3f s after 00:00)" % (rx.tab, rx.start)
                         if self.from_rx else "back to Pro Tools: %s" % reason)
            if not self.from_rx:
                return pt
        return RXSnapshot(pt, rx, self.rx.offset_ms)

    def status(self, now=None):
        """What the window says about RX, "" when there is nothing to say."""
        rx = self.rx.state(now)
        if self.from_rx:
            return "Following RX: %s" % rx.tab
        if rx.problem:
            return "RX: %s - following Pro Tools" % rx.problem
        if rx.usable and self.rate_unknown(self.pt.snapshot(now)):
            return "RX: %s" % NEED_TC
        if rx.usable:
            return "RX ready: %s" % rx.tab
        return ""
