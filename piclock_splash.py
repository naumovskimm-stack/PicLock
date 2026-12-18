"""PicLock splash screen: a per-pixel-alpha (layered) window, so the glass panel
gets smooth rounded corners and a soft shadow over whatever is on the desktop.

Runs in its own thread with its own message loop, so it stays responsive while
the main thread loads VLC/MIDI. Pure ctypes + zlib: no extra packages.

    import piclock_splash
    piclock_splash.show()        # as early as possible
    ...
    piclock_splash.close()       # closes it
"""
import os
import struct
import sys
import threading
import time
import zlib

_thread = None
_closing = threading.Event()
_done = threading.Event()
_urgent = threading.Event()

MIN_SHOW = 1.2                      # never just flash, even on a fast start


def _asset_dir():
    return getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))


def show():
    """Start the splash (no-op if not on Windows or assets are missing)."""
    global _thread
    if not sys.platform.startswith("win") or _thread is not None:
        return
    import ctypes
    try:   # same awareness the app sets later, so the splash isn't bitmap-stretched
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass
    _thread = threading.Thread(target=_run, name="splash", daemon=True)
    _thread.start()


def close(wait=False, urgent=False):
    """Fade the splash out. wait=True blocks until it is gone.
    urgent=True skips the minimum display time (e.g. before an error dialog)."""
    if _thread is None:
        return
    if urgent:
        _urgent.set()
    _closing.set()
    if wait:
        _done.wait(2.0)


def _run():
    try:
        _splash_window()
    except Exception:
        pass
    finally:
        _done.set()


def _splash_window():
    import ctypes
    from ctypes import wintypes as wt

    u32, g32, k32 = ctypes.windll.user32, ctypes.windll.gdi32, ctypes.windll.kernel32
    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
    u32.DefWindowProcW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
    u32.DefWindowProcW.restype = LRESULT
    u32.CreateWindowExW.restype = wt.HWND
    u32.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID]
    u32.GetDC.restype = wt.HDC
    g32.CreateCompatibleDC.restype = wt.HDC
    g32.CreateCompatibleDC.argtypes = [wt.HDC]
    g32.CreateDIBSection.restype = wt.HBITMAP
    g32.CreateDIBSection.argtypes = [wt.HDC, ctypes.c_void_p, wt.UINT, ctypes.POINTER(ctypes.c_void_p),
                                     wt.HANDLE, wt.DWORD]
    g32.SelectObject.restype = wt.HGDIOBJ
    g32.SelectObject.argtypes = [wt.HDC, wt.HGDIOBJ]
    g32.DeleteObject.argtypes = [wt.HGDIOBJ]
    g32.DeleteDC.argtypes = [wt.HDC]
    u32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
    u32.MonitorFromPoint.restype = wt.HMONITOR
    u32.MonitorFromPoint.argtypes = [wt.POINT, wt.DWORD]
    u32.GetMonitorInfoW.argtypes = [wt.HMONITOR, ctypes.c_void_p]
    k32.GetModuleHandleW.restype = wt.HMODULE
    k32.GetModuleHandleW.argtypes = [wt.LPCWSTR]
    u32.GetDC.argtypes = [wt.HWND]
    u32.LoadCursorW.restype = wt.HANDLE
    u32.LoadCursorW.argtypes = [wt.HINSTANCE, ctypes.c_void_p]
    u32.RegisterClassW.argtypes = [ctypes.c_void_p]
    u32.UnregisterClassW.argtypes = [wt.LPCWSTR, wt.HINSTANCE]
    u32.ShowWindow.argtypes = [wt.HWND, ctypes.c_int]
    u32.DestroyWindow.argtypes = [wt.HWND]
    u32.UpdateLayeredWindow.argtypes = [wt.HWND, wt.HDC, ctypes.c_void_p, ctypes.c_void_p, wt.HDC,
                                        ctypes.c_void_p, wt.DWORD, ctypes.c_void_p, wt.DWORD]
    u32.PeekMessageW.argtypes = [ctypes.c_void_p, wt.HWND, wt.UINT, wt.UINT, wt.UINT]
    u32.TranslateMessage.argtypes = [ctypes.c_void_p]
    u32.DispatchMessageW.argtypes = [ctypes.c_void_p]
    u32.DispatchMessageW.restype = LRESULT

    class MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT), ("dwFlags", wt.DWORD)]

    class BLENDFUNCTION(ctypes.Structure):
        _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                    ("SourceConstantAlpha", ctypes.c_ubyte), ("AlphaFormat", ctypes.c_ubyte)]

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG), ("biPlanes", wt.WORD),
                    ("biBitCount", wt.WORD), ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD),
                    ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD),
                    ("biClrImportant", wt.DWORD)]

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [("style", wt.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                    ("cbWndExtra", ctypes.c_int), ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON),
                    ("hCursor", wt.HANDLE), ("hbrBackground", wt.HBRUSH), ("lpszMenuName", wt.LPCWSTR),
                    ("lpszClassName", wt.LPCWSTR)]

    # primary monitor: work area + DPI -> pick the matching artwork
    mon = u32.MonitorFromPoint(wt.POINT(0, 0), 1)           # MONITOR_DEFAULTTOPRIMARY
    mi = MONITORINFO(); mi.cbSize = ctypes.sizeof(MONITORINFO)
    u32.GetMonitorInfoW(mon, ctypes.byref(mi))
    dpi = 96
    try:
        dx, dy = wt.UINT(), wt.UINT()
        if ctypes.windll.shcore.GetDpiForMonitor(mon, 0, ctypes.byref(dx), ctypes.byref(dy)) == 0:
            dpi = dx.value
    except Exception:
        pass
    pct = min((100, 150, 200), key=lambda p: abs(p - dpi * 100 / 96))
    path = os.path.join(_asset_dir(), "splash_%d.bin" % pct)
    if not os.path.exists(path):
        return
    data = zlib.decompress(open(path, "rb").read())
    w, h = struct.unpack_from("<II", data)
    pixels = data[8:]

    hinst = k32.GetModuleHandleW(None)
    proc = WNDPROC(lambda hw, msg, wp, lp: u32.DefWindowProcW(hw, msg, wp, lp))
    wc = WNDCLASSW(); wc.lpfnWndProc = proc; wc.hInstance = hinst
    wc.lpszClassName = "PicLockSplash"; wc.hCursor = u32.LoadCursorW(None, ctypes.c_void_p(32514))   # IDC_APPSTARTING
    u32.RegisterClassW(ctypes.byref(wc))

    wa = mi.rcWork
    x = wa.left + (wa.right - wa.left - w) // 2
    y = wa.top + (wa.bottom - wa.top - h) // 2
    # WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_TOPMOST | WS_EX_NOACTIVATE, WS_POPUP
    hwnd = u32.CreateWindowExW(0x80000 | 0x80 | 0x8 | 0x08000000, "PicLockSplash", "PicLock",
                               0x80000000, x, y, w, h, None, None, hinst, None)
    if not hwnd:
        return

    screen = u32.GetDC(None)
    mem = g32.CreateCompatibleDC(screen)
    bih = BITMAPINFOHEADER(); bih.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bih.biWidth, bih.biHeight, bih.biPlanes, bih.biBitCount = w, -h, 1, 32
    bits = ctypes.c_void_p()
    hbmp = g32.CreateDIBSection(screen, ctypes.byref(bih), 0, ctypes.byref(bits), None, 0)
    ctypes.memmove(bits, pixels, len(pixels))
    old = g32.SelectObject(mem, hbmp)

    pt_dst, pt_src, size = wt.POINT(x, y), wt.POINT(0, 0), wt.SIZE(w, h)

    def paint(alpha):
        bf = BLENDFUNCTION(0, 0, max(0, min(255, int(alpha))), 1)       # AC_SRC_OVER, AC_SRC_ALPHA
        u32.UpdateLayeredWindow(hwnd, screen, ctypes.byref(pt_dst), ctypes.byref(size), mem,
                                ctypes.byref(pt_src), 0, ctypes.byref(bf), 2)   # ULW_ALPHA

    msg = wt.MSG()

    def pump():
        while u32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):       # PM_REMOVE
            u32.TranslateMessage(ctypes.byref(msg))
            u32.DispatchMessageW(ctypes.byref(msg))

    try:
        paint(255)                                                        # full image at once
        u32.ShowWindow(hwnd, 4)                                           # SW_SHOWNOACTIVATE
        pump()
        shown = time.perf_counter()
        while not _closing.wait(0.015) or (time.perf_counter() - shown < MIN_SHOW and not _urgent.is_set()):
            pump()
            if _closing.is_set():
                time.sleep(0.015)
    finally:
        u32.DestroyWindow(hwnd)
        pump()
        g32.SelectObject(mem, old)
        g32.DeleteObject(hbmp)
        g32.DeleteDC(mem)
        u32.ReleaseDC(None, screen)
        u32.UnregisterClassW("PicLockSplash", hinst)
