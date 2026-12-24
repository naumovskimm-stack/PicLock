"""PicLock's own picture while Pro Tools is stopped.

VLC plays; while the transport is stopped or scrubbing, this draws the frame
itself, in a child window laid over VLC's. It is for DNxHD .mov, where every
frame stands alone. No Tk or VLC imports.

StillPicture is created on the window's thread (its window procedure runs
there). want(), show() and hide() only store or post, so any thread may call
them. A worker thread reads, decodes, scales and draws; a new position replaces
the one still waiting, so nothing queues.
"""
import ctypes
import threading
import time
from ctypes import wintypes as w

import av

WM_PAINT, WM_ERASEBKGND, WM_NCHITTEST = 0x0F, 0x14, 0x84
SWP_KEEP = 0x0001 | 0x0002 | 0x0010          # no size, no move, no activate
CLASS_NAME = "PicLockStill"


class FrameReader:
    """Opens the video read-only and returns single frames by number."""

    def __init__(self, path):
        self.c = av.open(path)
        try:
            self.v = self.c.streams.video[0]
            # our small ffmpeg only knows DNxHD: for anything else there is no codec_context
            name = getattr(self.v.codec_context, "name", "")
            if name != "dnxhd":
                raise ValueError("not DNxHD (%s)" % (name or "another format"))
            self.v.thread_type = "SLICE"
            self.fps = float(self.v.average_rate)
            self.tb = float(self.v.time_base)
            self.first = self.v.start_time or 0
            self.count = self.v.frames or 0     # 0 = not stated
        except Exception:
            self.c.close()
            raise
        self.frames, self.at = None, None

    def get(self, n):
        """The picture with frame number n, or None."""
        if self.count:
            n = min(n, self.count - 1)      # the player's length can be a bit long
        if self.at is None or not self.at < n <= self.at + 3:
            self.c.seek(self.first + int(round(n / self.fps / self.tb)), stream=self.v)
            self.frames = self.c.decode(self.v)
        for fr in self.frames:
            self.at = int(round((fr.pts - self.first) * self.tb * self.fps))
            if self.at >= n:
                return fr
        self.at = None
        return None

    def close(self):
        self.c.close()


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("size", w.DWORD), ("width", w.LONG), ("height", w.LONG), ("planes", w.WORD),
                ("bits", w.WORD), ("compression", w.DWORD), ("image", w.DWORD), ("xppm", w.LONG),
                ("yppm", w.LONG), ("used", w.DWORD), ("important", w.DWORD)]


class _PAINTSTRUCT(ctypes.Structure):
    _fields_ = [("hdc", w.HDC), ("erase", w.BOOL), ("rect", w.RECT), ("restore", w.BOOL),
                ("update", w.BOOL), ("reserved", ctypes.c_byte * 32)]


_WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM)


class _WNDCLASS(ctypes.Structure):
    _fields_ = [("style", w.UINT), ("proc", _WNDPROC), ("cls_extra", ctypes.c_int),
                ("wnd_extra", ctypes.c_int), ("instance", w.HINSTANCE), ("icon", w.HICON),
                ("cursor", w.HANDLE), ("background", w.HBRUSH), ("menu", w.LPCWSTR), ("name", w.LPCWSTR)]


def _api():
    u, g = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
    u.DefWindowProcW.restype = ctypes.c_ssize_t
    u.DefWindowProcW.argtypes = [w.HWND, w.UINT, w.WPARAM, w.LPARAM]
    u.RegisterClassW.argtypes = [ctypes.POINTER(_WNDCLASS)]
    u.CreateWindowExW.restype = w.HWND
    u.CreateWindowExW.argtypes = [w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD] + [ctypes.c_int] * 4 + \
        [w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID]
    u.SetWindowPos.argtypes = [w.HWND, w.HWND] + [ctypes.c_int] * 4 + [w.UINT]
    u.ShowWindowAsync.argtypes = [w.HWND, ctypes.c_int]
    u.DestroyWindow.argtypes = [w.HWND]
    u.BeginPaint.restype = w.HDC
    u.BeginPaint.argtypes = [w.HWND, ctypes.POINTER(_PAINTSTRUCT)]
    u.EndPaint.argtypes = [w.HWND, ctypes.POINTER(_PAINTSTRUCT)]
    u.GetDC.restype = w.HDC
    u.GetDC.argtypes = [w.HWND]
    u.ReleaseDC.argtypes = [w.HWND, w.HDC]
    g.SetDIBitsToDevice.argtypes = [w.HDC, ctypes.c_int, ctypes.c_int, w.DWORD, w.DWORD, ctypes.c_int,
                                    ctypes.c_int, w.UINT, w.UINT, ctypes.c_void_p, ctypes.c_void_p, w.UINT]
    g.PatBlt.argtypes = [w.HDC] + [ctypes.c_int] * 4 + [w.DWORD]
    return u, g


class PictureWindow:
    """A child window that shows one picture with black bars around it. The mouse
    goes through it. Create it, resize it and destroy it on the window's thread."""
    _proc = None            # one window procedure for every instance, kept alive
    _windows = {}

    def __init__(self, parent, width, height, log=lambda msg: None):
        self.u, self.g = _api()
        self.log = log
        self._register()
        # WS_CHILD | WS_CLIPSIBLINGS, hidden until there is a picture. WS_DISABLED:
        # clicks on the picture go to the window under it (menu, double-click)
        self.hwnd = self.u.CreateWindowExW(0, CLASS_NAME, "", 0x4C000000, 0, 0, max(1, width), max(1, height),
                                           parent, None, None, None)
        if not self.hwnd:
            raise OSError("could not create the picture window")
        PictureWindow._windows[self.hwnd] = self
        self.size = (max(1, width), max(1, height))
        self._lock = threading.Lock()   # guards the picture bytes
        self._bits = None               # (bytes, header, x, y, w, h)
        self._shown = False

    def show(self):
        if not self._shown:
            self._shown = True
            self.u.SetWindowPos(self.hwnd, None, 0, 0, 0, 0, SWP_KEEP | 0x4000 | 0x0040)  # async, show, on top

    def hide(self):
        if self._shown:
            self._shown = False
            self.u.ShowWindowAsync(self.hwnd, 0)

    def visible(self):
        return self._shown

    def resize(self, width, height):
        self.size = (max(1, width), max(1, height))
        self.u.SetWindowPos(self.hwnd, None, 0, 0, self.size[0], self.size[1], 0x0002 | 0x0010 | 0x0004)
        self._resized()

    def _resized(self):
        pass

    def destroy(self):
        PictureWindow._windows.pop(self.hwnd, None)
        self.u.DestroyWindow(self.hwnd)

    def _register(self):
        if PictureWindow._proc:
            return
        u = self.u

        def proc(hwnd, msg, wp, lp):
            if msg == WM_ERASEBKGND:
                return 1
            if msg == WM_NCHITTEST:
                return -1               # the mouse goes to what is underneath
            if msg == WM_PAINT:
                ps = _PAINTSTRUCT()
                dc = u.BeginPaint(hwnd, ctypes.byref(ps))
                me = PictureWindow._windows.get(hwnd)
                if me:
                    me._paint(dc)
                u.EndPaint(hwnd, ctypes.byref(ps))
                return 0
            return u.DefWindowProcW(hwnd, msg, wp, lp)

        PictureWindow._proc = _WNDPROC(proc)
        cls = _WNDCLASS(0, PictureWindow._proc, 0, 0, None, None, None, None, None, CLASS_NAME)
        u.RegisterClassW(ctypes.byref(cls))

    def _paint(self, dc):
        with self._lock:
            bits = self._bits
            W, H = self.size
        if not bits:
            self.g.PatBlt(dc, 0, 0, W, H, 0x42)                 # black
            return
        data, head, x, y, pw, ph = bits
        for r in ((0, 0, W, y), (0, y + ph, W, H - y - ph), (0, y, x, ph), (x + pw, y, W - x - pw, ph)):
            if r[2] > 0 and r[3] > 0:
                self.g.PatBlt(dc, *r, 0x42)
        return self.g.SetDIBitsToDevice(dc, x, y, pw, ph, 0, 0, 0, ph, data, ctypes.byref(head), 0)


def scale(frame, conv, size):
    """The frame fitted into size: (bytes, header, x, y, width, height)."""
    W, H = size
    k = min(W / frame.width, H / frame.height)
    pw, ph = max(2, int(frame.width * k) & ~1), max(2, int(frame.height * k) & ~1)
    out = conv.reformat(frame, pw, ph, "bgra", src_colorspace="ITU709", interpolation="FAST_BILINEAR")
    plane = out.planes[0]
    head = _BITMAPINFOHEADER(40, plane.line_size // 4, -ph, 1, 32)
    return bytes(plane), head, (W - pw) // 2, (H - ph) // 2, pw, ph


class StillPicture(PictureWindow):
    def __init__(self, parent, width, height, log=lambda msg: None):
        super().__init__(parent, width, height, log)
        self.drawn = None               # number of the frame really on screen
        self.failed = None              # why the reader gave up, if it did
        self.fps = 0.0
        self._wake = threading.Event()
        self._reader = None
        self._open = None               # path to open next; "" = close
        self._want = None
        self._dirty = False
        self._on = True
        self._stats = []
        self._thread = threading.Thread(target=self._run, name="still", daemon=True)
        self._thread.start()

    # ---- called from any thread -------------------------------------------
    def open(self, path):
        """Use this video; None for none."""
        with self._lock:
            self._open = path or ""
            self._want = self.drawn = None
            self.failed = None
            self.fps = 0.0
        self.hide()
        self._wake.set()

    def ready(self):
        return self.fps > 0 and not self.failed

    def want(self, n):
        with self._lock:
            if n == self._want:
                return
            self._want = n
        self._wake.set()

    # ---- called from the window's thread ----------------------------------
    def _resized(self):
        self._dirty = True
        self._wake.set()

    def close(self, timeout=1.0):
        self._on = False
        self._wake.set()
        self._thread.join(timeout)
        self.destroy()

    # ---- worker thread ----------------------------------------------------
    def _run(self):
        conv = av.video.reformatter.VideoReformatter()
        frame, have = None, None
        while self._on:
            self._wake.wait(0.2)
            self._wake.clear()
            with self._lock:
                path, self._open = self._open, None
                n = self._want
            try:
                if path is not None:
                    if self._reader:
                        self._reader.close()
                    self._reader, frame, have, self._bits = None, None, None, None
                    if path:
                        self._reader = FrameReader(path)
                        self.fps = self._reader.fps
                        self.failed = None      # an error of the video before is over
                if not self._reader or n is None or (n == have and not self._dirty):
                    self._report()
                    continue
                t0 = time.perf_counter()
                if n != have:
                    frame = self._reader.get(n)
                    if frame is None:
                        raise ValueError("no frame %d" % n)
                self._dirty = False
                self._draw(frame, conv)
                if n != have:
                    self._stats.append((time.time(), (time.perf_counter() - t0) * 1000))
                have = n
                # the frame really drawn; past the last one, the last one counts
                end = self._reader.count
                self.drawn = n if end and n >= end and self._reader.at == end - 1 else self._reader.at
            except Exception as e:
                self.failed = "%r" % e
                self.log("own picture off for this video: %s" % self.failed)
                self.hide()
                if self._reader:
                    try:
                        self._reader.close()
                    except Exception:
                        pass
                self._reader = None

    def _report(self):
        """After a scrub, one line: how many pictures, and how long they took."""
        s = self._stats
        if s and time.time() - s[-1][0] > 1.0:
            if len(s) >= 10:
                x = sorted(ms for _, ms in s)
                self.log("own picture: %d drawn, read+draw median %.0f ms, 95%% %.0f ms, worst %.0f ms"
                         % (len(x), x[len(x) // 2], x[int(len(x) * 0.95)], x[-1]))
            self._stats = []

    def _draw(self, frame, conv):
        bits = scale(frame, conv, self.size)
        with self._lock:
            self._bits = bits
        dc = self.u.GetDC(self.hwnd)
        try:
            self._paint(dc)
        finally:
            self.u.ReleaseDC(self.hwnd, dc)
