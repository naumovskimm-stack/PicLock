"""
The Handle length of the RX Connect send, read from Pro Tools' AudioSuite window.

A sent file holds that much extra before and after the selection, while its time
stamp is still the selection's start, and the number is nowhere in the file.
Pro Tools draws the field itself, so there is no text to ask Windows for: PicLock
takes a picture of that one window and has Windows read it. It is taken once for
each send, kept in memory only, and nothing is clicked or typed. No GUI imports.
"""

import re
import sys

NO_WINDOW = ("can't read Pro Tools' Handle length: open the AudioSuite window "
             "with RX Connect (not minimised)")
NO_NUMBER = ("can't read Pro Tools' Handle length in the AudioSuite window "
             "(finish typing in the field, or send again)")
NO_READER = "can't read Pro Tools' Handle length: Windows' text reading isn't available (%s)"
PLUGIN = re.compile(r"iZ_RX\d+CONNECT", re.IGNORECASE)    # RX Connect's own windows
NUMBER = re.compile(r"^(\d{1,2})[.,](\d{2})$")
STRIP = 30              # pixels at 100 % scaling: the row with SEND, Handle and RENDER
SCALES = (4, 5)         # both readings have to agree


def parse_footer(words):
    """Seconds from the words read in the bottom row, or None. Only a number
    written like Pro Tools writes it (2.00) counts."""
    found = []
    for word in words:
        m = NUMBER.match(word.strip().replace("O", "0").replace("o", "0"))
        if m:
            found.append(float("%s.%s" % m.groups()))
    return found[0] if len(found) == 1 else None


def agree(readings):
    """The one value every reading gave, or None."""
    values = {parse_footer(words) for words in readings}
    return values.pop() if len(values) == 1 else None


def find_window():
    """(window handle, "") of the AudioSuite window that holds RX Connect, or
    (None, why not)."""
    import ctypes
    from ctypes import wintypes as wt
    u = ctypes.WinDLL("user32")      # its own: nothing set here reaches others
    name = ctypes.create_unicode_buffer(256)
    proc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    has, found = [False], []

    def child(hwnd, _):
        u.GetClassNameW(hwnd, name, 256)
        if PLUGIN.search(name.value):
            has[0] = True
        return not has[0]

    def top(hwnd, _):
        if u.IsWindowVisible(hwnd) and not u.IsIconic(hwnd):
            u.GetClassNameW(hwnd, name, 256)
            if not name.value.startswith("iZ_RX"):     # not the RX editor itself
                has[0] = False
                u.EnumChildWindows(wt.HWND(hwnd), each_child, 0)
                if has[0]:
                    found.append(hwnd)
        return True

    each_child = proc(child)
    u.EnumWindows(proc(top), 0)
    if not found:
        return None, NO_WINDOW
    if u.IsHungAppWindow(wt.HWND(found[0])):
        return None, "can't read Pro Tools' Handle length yet: Pro Tools is busy"
    return found[0], ""


def picture(hwnd):
    """(PIL image of the window's bottom row, scaling) - also when other windows
    cover it. Reads only."""
    import ctypes
    from ctypes import wintypes as wt
    from PIL import Image
    u, g = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
    u.GetWindowDC.restype, u.GetWindowDC.argtypes = wt.HDC, [wt.HWND]
    u.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
    u.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
    u.PrintWindow.argtypes = [wt.HWND, wt.HDC, wt.UINT]
    u.GetDpiForWindow.argtypes = [wt.HWND]
    g.CreateCompatibleDC.restype, g.CreateCompatibleDC.argtypes = wt.HDC, [wt.HDC]
    g.CreateCompatibleBitmap.restype = wt.HBITMAP
    g.CreateCompatibleBitmap.argtypes = [wt.HDC, ctypes.c_int, ctypes.c_int]
    g.SelectObject.restype, g.SelectObject.argtypes = wt.HGDIOBJ, [wt.HDC, wt.HGDIOBJ]
    g.DeleteObject.argtypes = [wt.HGDIOBJ]
    g.DeleteDC.argtypes = [wt.HDC]
    g.GetDIBits.argtypes = [wt.HDC, wt.HBITMAP, wt.UINT, wt.UINT, ctypes.c_void_p,
                            ctypes.c_void_p, wt.UINT]

    class Header(ctypes.Structure):
        _fields_ = [("size", wt.DWORD), ("w", wt.LONG), ("h", wt.LONG), ("planes", wt.WORD),
                    ("bits", wt.WORD), ("rest", wt.DWORD * 6)]

    # real pixels for this thread, whatever the rest of PicLock uses
    u.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
    u.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    before = u.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    try:
        rc = wt.RECT()
        u.GetWindowRect(hwnd, ctypes.byref(rc))
        w, h = rc.right - rc.left, rc.bottom - rc.top
        scale = (u.GetDpiForWindow(hwnd) or 96) / 96.0
        if w < 50 or h < 50:
            raise OSError("the window has no size")
        dc = u.GetWindowDC(hwnd)
        mem = g.CreateCompatibleDC(dc)
        bitmap = g.CreateCompatibleBitmap(dc, w, h)
        old = g.SelectObject(mem, bitmap)
        try:
            ok = u.PrintWindow(hwnd, mem, 2)        # PW_RENDERFULLCONTENT
            pixels = ctypes.create_string_buffer(w * h * 4)
            head = Header(ctypes.sizeof(Header), w, -h, 1, 32)
            g.GetDIBits(mem, bitmap, 0, h, pixels, ctypes.byref(head), 0)
        finally:
            g.SelectObject(mem, old)
            g.DeleteObject(bitmap)
            g.DeleteDC(mem)
            u.ReleaseDC(hwnd, dc)
    finally:
        if before:
            u.SetThreadDpiAwarenessContext(before)
    if not ok:
        raise OSError("Windows gave no picture of the window")
    whole = Image.frombytes("RGB", (w, h), pixels.raw, "raw", "BGRX")
    return whole.crop((0, max(0, h - int(round(STRIP * scale))), w, h)), scale


def read_words(image):
    """The words Windows reads in a grey picture."""
    from winrt.windows.foundation import collections  # noqa: F401  (result lists)
    from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
    from winrt.windows.media.ocr import OcrEngine
    engine = OcrEngine.try_create_from_user_profile_languages()
    if engine is None:
        raise RuntimeError("no language with text recognition is installed")
    bitmap = SoftwareBitmap.create_copy_from_buffer(
        image.tobytes(), BitmapPixelFormat.GRAY8, image.width, image.height)
    result = engine.recognize_async(bitmap).get()
    return [w.text for line in result.lines for w in line.words]


def read_strip(strip, scale):
    """Seconds from the picture of the bottom row, or None."""
    from PIL import Image, ImageOps
    grey = ImageOps.invert(strip.convert("L"))      # dark text on light reads best
    readings = []
    for k in SCALES:
        f = k / scale
        readings.append(read_words(grey.resize(
            (int(grey.width * f), int(grey.height * f)), Image.BICUBIC)))
    return agree(readings)


def read_handle():
    """(Handle length in seconds, "") or (None, why not)."""
    if not sys.platform.startswith("win"):
        return 0.0, ""
    try:
        hwnd, why = find_window()
        if hwnd is None:
            return None, why
        value = read_strip(*picture(hwnd))
    except ImportError as e:
        return None, "can't read Pro Tools' Handle length: a part of PicLock is missing (%s)" % e
    except Exception as e:
        return None, NO_READER % e
    return (value, "") if value is not None else (None, NO_NUMBER)
