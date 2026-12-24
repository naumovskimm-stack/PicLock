"""PicLock's own player: plays DNxHD .mov without VLC.

It is a clock with VLC's interface (PlayerBase), so SyncEngine drives it as it
drives VLC. One thread reads and scales the frames ahead of the clock, another
draws the right one just after each screen refresh. No Tk or VLC imports.

OwnPlayer is created, resized and closed on the window's thread; everything else
may be called from any thread.
"""
import ctypes
import math
import threading
import time

import av

import piclock_frames as frames
from piclock_core import PlayerBase, normalize_fps

AHEAD = 8                       # frames kept ready after the current one
MAX_BYTES = 120 * 1024 * 1024   # of scaled pictures; fewer frames if larger
REOPEN = 1.0                    # s between tries after a read error


class _TIMING(ctypes.Structure):    # DWM_TIMING_INFO, packed to 1 byte
    _pack_ = 1
    _fields_ = [("size", ctypes.c_uint32), ("rate", ctypes.c_uint32 * 2), ("period", ctypes.c_uint64),
                ("compose", ctypes.c_uint32 * 2), ("vblank", ctypes.c_uint64),
                ("rest", ctypes.c_byte * 264)]


class _Screen:
    """When the screen refreshes. Every call may fail (no screen, remote desktop)."""

    def __init__(self):
        self.dwm = ctypes.windll.dwmapi
        f = ctypes.c_int64()
        ctypes.windll.kernel32.QueryPerformanceFrequency(ctypes.byref(f))
        self.freq = f.value
        self.period = 1.0 / 60
        self.fast = 0

    def wait(self):
        t = time.perf_counter()
        ok = self.dwm.DwmFlush() == 0
        self.fast = self.fast + 1 if time.perf_counter() - t < 0.001 else 0
        if not ok or self.fast > 3:     # nothing to wait for: never spin
            time.sleep(0.005)

    def next_refresh(self, now):
        """The perf_counter time of the refresh after now."""
        i = _TIMING()
        i.size = ctypes.sizeof(i)
        if self.dwm.DwmGetCompositionTimingInfo(None, ctypes.byref(i)) or not i.period:
            return now + self.period
        self.period = i.period / self.freq
        last = i.vblank / self.freq     # perf_counter is this same counter
        return last + (math.floor((now - last) / self.period) + 1) * self.period


class _Video:
    """One loaded file and its two threads. A thread that hangs on a slow disk
    keeps its own _Video, so it cannot touch the next file."""

    def __init__(self, path):
        self.path = path
        self.reader = frames.FrameReader(path)      # raises for anything but DNxHD
        self.fps = normalize_fps(self.reader.fps)    # as the engine counts: 23.98 means 23.976
        self.count = self.reader.count
        if not self.count:
            self.count = int((self.reader.c.duration or 0) / 1e6 * self.fps)
        if not self.fps or not self.count:
            self.reader.close()
            raise ValueError("frame rate or length unknown")
        self.on = True
        self.ring = {}          # frame number -> (window size, picture)
        self.wake = threading.Event()
        self.threads = []


class _Stats:
    """One stretch of play, for the log."""

    def __init__(self, now):
        self.start = now
        self.drawn = self.skipped = self.late = 0
        self.longest = 0.0
        self.last = None        # (time, frame, jumps) of the last picture
        self.late_n = None


class OwnPlayer(frames.PictureWindow, PlayerBase):
    exact = True            # seeks and speed changes take effect at once

    def __init__(self, parent, width, height, log=lambda msg: None):
        super().__init__(parent, width, height, log)
        self.screen = _Screen()
        self.path = None
        self._read_problem = self._draw_problem = ""     # one for each thread
        self.drawn = None       # number of the frame really on screen
        self._video = None
        self._clock = threading.Lock()
        self._pos, self._at, self._rate, self._running = 0.0, time.perf_counter(), 1.0, False
        self._jumps = 0         # seeks so far

    @property
    def problem(self):
        """Why the picture is not following, if it is not."""
        return self._read_problem or self._draw_problem

    # ---- loading ----------------------------------------------------------
    def load(self, path):
        self.unload()
        v = _Video(path)
        with self._clock:
            self._pos, self._rate, self._running = 0.0, 1.0, False
        self._read_problem = self._draw_problem = ""
        self.path = path
        self._video = v
        v.threads = [threading.Thread(target=self._read, args=(v,), name="own-read", daemon=True),
                     threading.Thread(target=self._present, args=(v,), name="own-draw", daemon=True)]
        for t in v.threads:
            t.start()

    def unload(self):
        v, self._video = self._video, None
        if v:
            v.on = False
            v.wake.set()
            end = time.monotonic() + 1.0
            for t in v.threads:
                t.join(max(0.0, end - time.monotonic()))
            v.ring.clear()
        self.hide()
        self.drawn = None
        self._read_problem = self._draw_problem = ""
        with self._lock:
            self._bits = None

    def close(self):
        self.unload()
        self.destroy()

    # ---- PlayerBase: the clock --------------------------------------------
    def is_loaded(self): return self._video is not None
    def length(self): return self._video.count / self._video.fps if self._video else 0.0
    def fps(self): return self._video.fps if self._video else 0.0
    def state(self): return "own player, %s" % ("playing" if self._running else "paused")

    def position(self, when=None):
        with self._clock:
            if not self._running:
                return self._pos
            return self._pos + ((when or time.perf_counter()) - self._at) * self._rate

    def get_time(self): return self.position()

    def _set(self, pos=None, rate=None, running=None):
        with self._clock:
            now = time.perf_counter()
            if self._running:
                self._pos += (now - self._at) * self._rate
            self._at = now
            if pos is not None:
                self._pos = max(0.0, pos)
                self._jumps += 1
            if rate is not None:
                self._rate = rate
            if running is not None:
                self._running = running
        v = self._video
        if v:
            v.wake.set()

    def play(self): self._set(running=True)
    def pause(self): self._set(running=False)
    def seek(self, sec): self._set(pos=sec)
    def set_rate(self, rate): self._set(rate=rate)

    def _number(self, v, when=None):
        return min(v.count - 1, max(0, int(self.position(when) * v.fps + 1e-6)))

    # ---- reader thread ----------------------------------------------------
    def _read(self, v):
        conv = av.video.reformatter.VideoReformatter()
        failed = 0.0
        while v.on:
            try:
                if v.reader is None:
                    if time.monotonic() - failed < REOPEN:
                        v.wake.wait(0.1)
                        v.wake.clear()
                        continue
                    v.reader = frames.FrameReader(v.path)
                n, size = self._number(v), self.size
                room = max(2, MAX_BYTES // max(1, size[0] * size[1] * 4))
                last = min(v.count - 1, n + min(AHEAD, room - 2))
                for k in list(v.ring):
                    if not n - 1 <= k <= last:
                        v.ring.pop(k, None)
                # the nearest missing one first
                k = next((k for k in range(n, last + 1) if v.ring.get(k, (None,))[0] != size), None)
                if k is None:
                    v.wake.wait(0.008)
                    v.wake.clear()
                    continue
                frame = v.reader.get(k)
                if frame is None:
                    raise ValueError("no frame %d" % k)
                v.ring[k] = (size, frames.scale(frame, conv, size))
                if self._read_problem:
                    self.log("own player: reading the video again")
                    self._read_problem = ""
            except Exception as e:
                failed = time.monotonic()
                if not self._read_problem:
                    self.log("own player: cannot read the video: %r" % e)
                    if v.on:
                        self._read_problem = "The video can't be read: check its disk or file"
                if v.reader:
                    try:
                        v.reader.close()
                    except Exception:
                        pass
                    v.reader = None
        if v.reader:
            v.reader.close()
            v.reader = None

    # ---- drawing thread ---------------------------------------------------
    def _present(self, v):
        shown = None        # (frame, window size) on screen
        stats = None
        failed = False
        while v.on:
            try:
                self.screen.wait()
                if not v.on:
                    break
                now = time.perf_counter()
                running = self._running
                if running and stats is None:
                    stats = _Stats(now)
                elif not running and stats is not None:
                    self._report(stats, now)
                    stats = None
                # the frame for the next refresh, not for now: that keeps the rhythm even
                n = self._number(v, self.screen.next_refresh(now) if running else None)
                size, jumps = self.size, self._jumps
                if shown == (n, size):
                    continue
                entry = v.ring.get(n)
                if entry is None or entry[0] != size:
                    if stats and stats.late_n != n:
                        stats.late_n = n
                        stats.late += 1
                    continue
                with self._lock:
                    self._bits = entry[1]
                self.show()
                dc = self.u.GetDC(self.hwnd)
                if not dc:
                    raise OSError("Windows gave no drawing surface")
                try:
                    if not self._paint(dc):
                        raise OSError("Windows did not draw the picture")
                    self.g.GdiFlush()
                finally:
                    self.u.ReleaseDC(self.hwnd, dc)
                shown = (n, size)
                self.drawn = n
                if failed:
                    failed = False
                    self._draw_problem = ""
                    self.log("own player: drawing again")
                if stats:
                    t = time.perf_counter()
                    if stats.last and stats.last[2] == jumps:
                        stats.longest = max(stats.longest, t - stats.last[0])
                        stats.skipped += max(0, n - stats.last[1] - 1)
                    stats.last = (t, n, jumps)
                    stats.drawn += 1
            except Exception as e:
                if not failed:
                    failed = True
                    self.log("own player: drawing failed: %r" % e)
                    self._draw_problem = "The picture can't be drawn: see log.txt"
                time.sleep(0.5)

    def _report(self, s, now):
        if now - s.start >= 2.0:
            self.log("own player: played %.0f s, %d pictures, %d skipped, %d late, longest hold %.0f ms, screen %.0f Hz"
                     % (now - s.start, s.drawn, s.skipped, s.late, s.longest * 1000, 1.0 / self.screen.period))
