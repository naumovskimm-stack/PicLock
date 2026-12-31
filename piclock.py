"""
PicLock
External video player for Pro Tools (12.5+) on Windows.
VLC (libvlc) plays the picture; Pro Tools drives it with MIDI Time Code.

Needs: VLC 3.x 64-bit installed, and a MIDI port Pro Tools sends MTC to:
PicLock creates its own ("PicLock MTC") with Windows MIDI Services, or use
loopMIDI.
"""

import sys
import piclock_splash
# --ports-only (Windows start-up): set up the MIDI ports and quit, nothing on screen
PORTS_ONLY = "--ports-only" in sys.argv[1:]
if not PORTS_ONLY:
    piclock_splash.show()  # glass splash first, before the heavy imports

import json
import os
import threading
import time
import traceback

import tkinter as tk
from tkinter import ttk, filedialog, messagebox

import piclock_glass as glass
import piclock_pt
import piclock_hui
import piclock_rx
import piclock_vport
import piclock_update
import piclock_convert
try:
    from tkinterdnd2 import TkinterDnD, DND_FILES
except ImportError:
    TkinterDnD = None       # no drag and drop; Add video… still works

from piclock_core import (MTCReceiver, SyncEngine, PlayerBase, TCRate, RATE_NAMES,
                          parse_tc, normalize_fps, pick_video)

def splash_close(wait=False, urgent=False):
    piclock_splash.close(wait, urgent)


def error_box(title, msg, parent=None):
    """Error dialog that is never hidden behind the (always-on-top) splash."""
    splash_close(wait=True, urgent=True)
    messagebox.showerror(title, msg, **({"parent": parent} if parent else {}))


APP = "PicLock"
VERSION = "1.8.0"
IS_WIN = sys.platform.startswith("win")

_APPDATA = os.environ.get("APPDATA", os.path.expanduser("~"))
CFG_DIR = os.path.join(_APPDATA, "PicLock")
OLD_CFG_DIR = os.path.join(_APPDATA, "PTVideoSync")   # name before v1.1
CFG_FILE = os.path.join(CFG_DIR, "settings.json")
LOG_FILE = os.path.join(CFG_DIR, "log.txt")


def log(msg):
    try:
        os.makedirs(CFG_DIR, exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
    except OSError:
        pass


# --------------------------------------------------------------------------
# Windows helpers
# --------------------------------------------------------------------------

def win_setup_process():
    if not IS_WIN:
        return
    import ctypes
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)   # per-monitor DPI aware
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass
    try:
        ctypes.windll.winmm.timeBeginPeriod(1)           # 1 ms timer resolution
    except Exception:
        pass
    try:  # ABOVE_NORMAL_PRIORITY_CLASS
        ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x8000)
    except Exception:
        pass


def list_monitors(root):
    """[(label, x, y, w, h, primary)]"""
    if not IS_WIN:
        return [("Screen 1", 0, 0, root.winfo_screenwidth(), root.winfo_screenheight(), True)]
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32

    class MONITORINFOEXW(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                    ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD),
                    ("szDevice", wintypes.WCHAR * 32)]

    mons = []
    PROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC,
                              ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)

    def cb(hmon, hdc, lprc, data):
        info = MONITORINFOEXW()
        info.cbSize = ctypes.sizeof(MONITORINFOEXW)
        if user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            r = info.rcMonitor
            mons.append((r.left, r.top, r.right - r.left, r.bottom - r.top, bool(info.dwFlags & 1)))
        return True

    user32.EnumDisplayMonitors(None, None, PROC(cb), 0)
    mons.sort(key=lambda m: (not m[4], m[0], m[1]))  # primary first, then left to right
    out = []
    for i, (x, y, w, h, prim) in enumerate(mons):
        out.append(("Monitor %d - %dx%d%s" % (i + 1, w, h, " (main)" if prim else ""), x, y, w, h, prim))
    return out or [("Screen 1", 0, 0, root.winfo_screenwidth(), root.winfo_screenheight(), True)]


def win_set_noactivate(tk_window, on):
    """Clicking the video window won't steal keyboard focus from Pro Tools.

    The style is changed from a short helper thread: changing it directly made
    Windows call back into Tk in the middle of our call, which could close
    PicLock. Don't wait for the thread: Windows hands the change to the main loop."""
    if not IS_WIN:
        return
    import ctypes
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.GetParent(tk_window.winfo_id()) or tk_window.winfo_id()
    except Exception as e:
        log("noactivate: %r" % e)
        return

    def work():
        try:
            GWL_EXSTYLE = -20
            style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            flags = 0x08000000 | 0x00000080   # WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
            new = (style | flags) if on else (style & ~flags)
            if new != style:
                user32.SetWindowLongW(hwnd, GWL_EXSTYLE, new)
        except Exception as e:
            log("noactivate: %r" % e)
    threading.Thread(target=work, daemon=True, name="piclock-noactivate").start()


def win_bring_to_front(tk_window):
    """Keep a window above the other apps' windows without giving it the keyboard."""
    try:
        tk_window.attributes("-topmost", True)
        tk_window.lift()
    except Exception as e:
        log("bring to front: %r" % e)


# --------------------------------------------------------------------------
# VLC player
# --------------------------------------------------------------------------

def find_vlc_dir():
    cands = []
    if IS_WIN:
        try:
            import winreg
            for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
                try:
                    with winreg.OpenKey(root, r"Software\VideoLAN\VLC") as k:
                        cands.append(winreg.QueryValueEx(k, "InstallDir")[0])
                except OSError:
                    pass
        except ImportError:
            pass
        for env in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)"):
            if os.environ.get(env):
                cands.append(os.path.join(os.environ[env], "VideoLAN", "VLC"))
    for d in cands:
        if d and os.path.isfile(os.path.join(d, "libvlc.dll")):
            return d
    return None


class VLCPlayer(PlayerBase):
    def __init__(self):
        if IS_WIN:
            d = find_vlc_dir()
            if not d:
                raise RuntimeError("VLC (64-bit) was not found.\n\nInstall VLC 3.x 64-bit from videolan.org and start again.")
            os.environ["PYTHON_VLC_LIB_PATH"] = os.path.join(d, "libvlc.dll")
            os.environ["PYTHON_VLC_MODULE_PATH"] = os.path.join(d, "plugins")
            os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")
            try:
                os.add_dll_directory(d)
            except Exception:
                pass
        try:
            import vlc
        except BaseException as e:  # python-vlc may call sys.exit on failure
            raise RuntimeError("Could not load VLC: %r\nMake sure VLC 64-bit is installed." % e)
        self.vlc = vlc
        args = ["--no-audio", "--no-video-title-show", "--no-osd", "--quiet",
                "--no-snapshot-preview", "--no-mouse-events", "--no-keyboard-events",
                "--no-sub-autodetect-file", "--no-spu", "--file-caching=150",
                "--no-media-library", "--no-interact"]
        args.append("--avcodec-hw=none")        # decode on the processor, not the graphics card
        self.inst = vlc.Instance(args)
        if self.inst is None:
            raise RuntimeError("VLC failed to start (libvlc Instance is None).")
        self.mp = self.inst.media_player_new()
        self.mp.video_set_mouse_input(False)
        self.mp.video_set_key_input(False)
        self._loaded = False
        self._len = 0.0
        self._fps = 0.0
        self.path = None

    def set_window(self, wid):
        if IS_WIN:
            self.mp.set_hwnd(wid)
        elif sys.platform == "darwin":
            self.mp.set_nsobject(wid)
        else:
            self.mp.set_xwindow(wid)

    def _wait_state(self, states, timeout):
        end = time.time() + timeout
        while time.time() < end:
            if self.mp.get_state() in states:
                return True
            time.sleep(0.01)
        return False

    def load(self, path):
        vlc = self.vlc
        self._loaded = False
        self.mp.stop()
        media = self.inst.media_new_path(path)
        media.parse_with_options(vlc.MediaParseFlag.local, 5000)
        end = time.time() + 6
        while time.time() < end and media.get_parsed_status() == 0:
            time.sleep(0.02)
        # frame rate: from VLC once it plays (python-vlc's tracks_get doesn't match
        # VLC 3's track structure and reads invalid memory, so it's not used)
        fps, length = 0.0, max(0, media.get_duration()) / 1000.0
        self.mp.set_media(media)
        self.mp.play()
        if not self._wait_state((vlc.State.Playing,), 8):
            raise RuntimeError("VLC could not play this file:\n%s" % path)
        # wait for the first picture, then park on frame 0
        end = time.time() + 3
        while time.time() < end and self.mp.get_time() <= 0:
            time.sleep(0.01)
        self.mp.set_pause(1)
        self._wait_state((vlc.State.Paused,), 2)
        if not fps:
            fps = self.mp.get_fps() or 0.0
        if not length:
            length = max(0, self.mp.get_length()) / 1000.0
        if not fps and not length:      # VLC "plays" a damaged file: no picture, no error
            self.mp.stop()
            raise RuntimeError("Can't read this video: it's damaged or not finished.\n%s" % path)
        self._fps, self._len = fps, length
        self.mp.set_time(0)
        self._media = media
        self.path = path
        self._loaded = True

    def unload(self):
        self._loaded = False
        self.mp.stop()

    # ---- PlayerBase ----
    def is_loaded(self): return self._loaded
    def length(self): return self._len
    def fps(self): return self._fps

    def get_time(self):
        t = self.mp.get_time()
        return None if t < 0 else t / 1000.0

    def pictures(self):
        try:
            stats = self.vlc.MediaStats()
            if self._loaded and self._media.get_stats(stats):
                return stats.displayed_pictures
        except Exception:
            pass
        return None

    def state(self): return str(self.mp.get_state())

    def play(self): self.mp.set_pause(0)
    def pause(self): self.mp.set_pause(1)
    def seek(self, sec): self.mp.set_time(max(0, int(round(sec * 1000.0))))
    def set_rate(self, rate): self.mp.set_rate(rate)

    def ended(self):
        S = self.vlc.State
        return self._loaded and self.mp.get_state() in (S.Ended, S.Error, S.Stopped)

    def recover(self):
        S = self.vlc.State
        self.mp.stop()
        self.mp.play()
        self._wait_state((S.Playing,), 3)
        self.mp.set_pause(1)
        self._wait_state((S.Paused,), 1)


# --------------------------------------------------------------------------
# MIDI input
# --------------------------------------------------------------------------

class MidiInput:
    def __init__(self, mtc):
        import rtmidi
        self.rtmidi = rtmidi
        self.mtc = mtc
        self.port = None
        self.name = None

    def ports(self):
        m = self.rtmidi.MidiIn()
        try:
            return m.get_ports()
        finally:
            m.delete()

    def open(self, name):
        self.close()
        if not name:
            return
        m = self.rtmidi.MidiIn()
        names = m.get_ports()
        if name not in names:
            m.delete()
            raise RuntimeError("MIDI port not found: %s" % name)
        m.ignore_types(sysex=False, timing=False, active_sense=True)
        m.set_callback(self._cb)
        m.open_port(names.index(name))
        self.port, self.name = m, name

    def _cb(self, event, data=None):
        self.mtc.on_message(event[0], time.perf_counter())

    def close(self):
        if self.port is not None:
            try:
                self.port.close_port()
                self.port.delete()
            except Exception:
                pass
        self.port, self.name = None, None


# --------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------

DEFAULTS = {
    "midi_port": "",
    "rate": "Auto",
    "offset_ms": 0.0,
    "follow_rx": True,          # show the picture for a clip played in iZotope RX
    "rx_offset_ms": 0.0,        # used instead of offset_ms while following RX
    "monitor": -1,
    "fullscreen": True,
    "status_bar": True,
    "last_video": "",
    "video_folder": "",
    "start_tc_default": "01:00:00:00",
    "start_tc_by_file": {},
    "video_lists": {},       # session folder -> videos added by hand
    "window_geom": "",
}


def migrate_old_settings():
    """First start of PicLock: bring over the settings saved by PT Video Sync."""
    old = os.path.join(OLD_CFG_DIR, "settings.json")
    if os.path.exists(CFG_FILE) or not os.path.isfile(old):
        return
    try:
        import shutil
        os.makedirs(CFG_DIR, exist_ok=True)
        shutil.copy2(old, CFG_FILE)
        log("settings copied from %s" % old)
    except OSError as e:
        log("settings migration: %r" % e)


def load_settings():
    migrate_old_settings()
    s = dict(DEFAULTS)
    try:
        with open(CFG_FILE, "r", encoding="utf-8") as f:
            s.update(json.load(f))
    except (OSError, ValueError):
        pass
    return s


def save_settings(s):
    try:
        os.makedirs(CFG_DIR, exist_ok=True)
        tmp = CFG_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(s, f, indent=2)
        os.replace(tmp, CFG_FILE)
    except OSError as e:
        log("save settings: %r" % e)


# --------------------------------------------------------------------------
# GUI  (dark theme)
# --------------------------------------------------------------------------

C = {
    "bg": "#0D0F12", "card": "#141C2A", "border": "#262A31", "bar": "#0D0F12",
    "field": "#0F1115", "fieldbd": "#343943", "btn": "#262A31", "btnhov": "#2E333B",
    "btnpress": "#1F2329", "text": "#E6E8EB", "text2": "#C9CED6", "muted": "#8B93A1",
    "bright": "#F4F6F8", "accent": "#2563EB", "accenthov": "#1D4ED8", "focus": "#4C9AFF",
    "green": "#3DDC84", "greenbg": "#16301F", "amber": "#FFB300", "amberbg": "#33290F",
    "blue": "#64B5F6", "bluebg": "#14283A", "grey": "#C9CED6", "greybg": "#262A31",
    "red": "#FF6B6B", "redbg": "#3A1A1C", "disabled": "#5A616B",
}
UI = "Segoe UI"
MONO = "Consolas"

# state / lock -> (text colour, pill background)
PILL = {
    "LOCKED": ("green", "greenbg"), "SYNCING": ("amber", "amberbg"),
    "BEFORE START": ("blue", "bluebg"), "PAST END": ("blue", "bluebg"),
    "ERROR": ("red", "redbg"),
}


def win_dark_titlebar(win):
    """Dark Windows title bar (Windows 10 2004+ / 11)."""
    if not IS_WIN:
        return
    import ctypes
    try:
        win.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(win.winfo_id()) or win.winfo_id()
        dwm = ctypes.windll.dwmapi
        on = ctypes.c_int(1)
        for attr in (20, 19):  # DWMWA_USE_IMMERSIVE_DARK_MODE (new / pre-20H1)
            if dwm.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(on), 4) == 0:
                break

        def colorref(h):
            r, g, b = int(h[1:3], 16), int(h[3:5], 16), int(h[5:7], 16)
            return ctypes.c_uint(r | (g << 8) | (b << 16))
        # Windows 11 only (ignored on 10): rounded corners, title bar in the
        # glass background colour, subtle border
        dwm.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(ctypes.c_int(2)), 4)        # corners: round
        dwm.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(colorref(C["bg"])), 4)      # caption colour
        dwm.DwmSetWindowAttribute(hwnd, 34, ctypes.byref(colorref("#2A303A")), 4)    # border colour
        dwm.DwmSetWindowAttribute(hwnd, 36, ctypes.byref(colorref(C["text2"])), 4)   # title text
    except Exception as e:
        log("dark titlebar: %r" % e)


def setup_theme(root):
    root.configure(bg=C["bg"])
    s = ttk.Style(root)
    s.theme_use("clam")
    base = (UI, 10)
    s.configure(".", background=C["bg"], foreground=C["text"], fieldbackground=C["field"],
                bordercolor=C["fieldbd"], lightcolor=C["field"], darkcolor=C["field"],
                troughcolor=C["bg"], focuscolor=C["focus"], selectbackground=C["accent"],
                selectforeground="white", insertcolor=C["bright"], font=base, relief="flat")
    s.configure("TFrame", background=C["bg"])
    s.configure("Card.TFrame", background=C["card"])
    s.configure("TLabel", background=C["bg"], foreground=C["text2"])
    s.configure("Card.TLabel", background=C["card"], foreground=C["text2"])
    s.configure("Bright.Card.TLabel", background=C["card"], foreground=C["bright"])
    s.configure("Muted.Card.TLabel", background=C["card"], foreground=C["muted"], font=(UI, 9))
    s.configure("Error.Card.TLabel", background=C["card"], foreground=C["red"], font=(UI, 9))
    s.configure("Muted.TLabel", background=C["bg"], foreground=C["muted"], font=(UI, 9))
    s.configure("Section.Card.TLabel", background=C["card"], foreground=C["muted"], font=(UI, 8, "bold"))

    for name, bg, hov, press, fg, bd in (
            ("TButton", C["btn"], C["btnhov"], C["btnpress"], C["text"], C["fieldbd"]),
            ("Accent.TButton", C["accent"], C["accenthov"], C["accenthov"], "white", C["accent"])):
        s.configure(name, background=bg, foreground=fg, bordercolor=bd, lightcolor=bg,
                    darkcolor=bg, padding=(12, 5), focusthickness=1, focuscolor=C["focus"])
        s.map(name,
              background=[("disabled", C["card"]), ("pressed", press), ("active", hov)],
              lightcolor=[("disabled", C["card"]), ("pressed", press), ("active", hov)],
              darkcolor=[("disabled", C["card"]), ("pressed", press), ("active", hov)],
              foreground=[("disabled", C["disabled"])],
              bordercolor=[("disabled", C["border"]), ("focus", C["focus"])])
    s.configure("Accent.TButton", font=(UI, 10, "bold"))

    field = dict(fieldbackground=C["field"], foreground=C["bright"], bordercolor=C["fieldbd"],
                 lightcolor=C["field"], darkcolor=C["field"], insertcolor=C["bright"],
                 arrowcolor=C["text2"], background=C["btn"], padding=(8, 5))
    fmap = dict(bordercolor=[("focus", C["focus"])], lightcolor=[("focus", C["field"])],
                fieldbackground=[("readonly", C["field"]), ("disabled", C["card"])],
                foreground=[("disabled", C["disabled"]), ("readonly", C["text"])],
                selectbackground=[("readonly", C["field"])],
                selectforeground=[("readonly", C["text"])],
                background=[("active", C["btnhov"]), ("pressed", C["btnpress"])],
                arrowcolor=[("disabled", C["disabled"])])
    for name in ("TEntry", "TCombobox", "TSpinbox"):
        s.configure(name, **field)
        s.map(name, **fmap)
    root.option_add("*TCombobox*Listbox.background", C["field"])
    root.option_add("*TCombobox*Listbox.foreground", C["text"])
    root.option_add("*TCombobox*Listbox.selectBackground", C["accent"])
    root.option_add("*TCombobox*Listbox.selectForeground", "white")
    root.option_add("*TCombobox*Listbox.font", base)
    root.option_add("*TCombobox*Listbox.borderWidth", 0)

    glass.init(root, dict(C, _ui=UI))
    glass.setup_theme(s)

    s.configure("Card.TCheckbutton", background=C["card"], foreground=C["text2"],
                indicatorbackground=C["field"], indicatorforeground="white",
                upperbordercolor=C["fieldbd"], lowerbordercolor=C["fieldbd"],
                indicatormargin=(0, 0, 8, 0), focuscolor=C["card"], padding=(0, 2))
    s.map("Card.TCheckbutton",
          background=[("active", C["card"])],
          foreground=[("active", C["bright"])],
          indicatorbackground=[("selected", C["accent"]), ("active", C["btnhov"])],
          upperbordercolor=[("selected", C["accent"])],
          lowerbordercolor=[("selected", C["accent"])])
    _radio_style(s)


def _radio_style(s):
    s.configure("Card.TRadiobutton", background=C["card"], foreground=C["text2"],
                indicatorbackground=C["field"], indicatorforeground="white",
                upperbordercolor=C["fieldbd"], lowerbordercolor=C["fieldbd"],
                indicatormargin=(0, 0, 8, 0), focuscolor=C["card"], padding=(0, 2))
    s.map("Card.TRadiobutton",
          background=[("active", C["card"])],
          foreground=[("disabled", C["disabled"]), ("selected", C["bright"]), ("active", C["bright"])],
          indicatorbackground=[("selected", C["accent"]), ("active", C["btnhov"])],
          upperbordercolor=[("selected", C["accent"])],
          lowerbordercolor=[("selected", C["accent"])])


def card(parent):
    """A glass card: its rounded panel is drawn by the window's glass.Backdrop."""
    return tk.Frame(parent, bg=C["card"], highlightthickness=0, bd=0)


def pill(parent, parent_bg):
    return glass.pill_label(parent, parent_bg)


def set_pill(lbl, text, key):
    fg, bg = PILL.get(key, ("grey", "greybg"))
    glass.set_pill(lbl, text, C[fg], C[bg])


class App:
    def __init__(self, root):
        self.root = root
        self._pickers = 0     # Windows pickers / error boxes open over the video
        # an error inside a button or menu must reach log.txt, not vanish
        root.report_callback_exception = lambda exc, val, tb: log("error: %s: %s (line %s)" % (
            exc.__name__, val, tb.tb_lineno if tb else "?"))
        self.cfg = load_settings()
        # Pro Tools, or a clip playing in iZotope RX while Pro Tools is stopped
        self.pt = MTCReceiver()
        self.rx = piclock_rx.RXFollower(enabled=bool(self.cfg["follow_rx"]), log=log,
                                        wake=self.pt.activity.set)
        self.rx.offset_ms = float(self.cfg["rx_offset_ms"])
        self.mtc = piclock_rx.SourceSwitch(self.pt, self.rx, log=log)
        self.player = None
        self.midi = None
        self.hui = None               # HUI connection, to follow Pro Tools loops
        self._loop_note = None        # its problem, last written to the log
        self._loop_logged = 0.0       # loop offset last written to the log
        self._mtc_seen = False        # Pro Tools has sent timecode this run
        self.loading = False
        self._lock_shown = False
        self._update_status = ""      # shown in the footer while an update downloads
        self._restart_path = None     # set when an update is installed
        self._pt_last = None          # last Pro Tools session found (for "Save to")
        self._conv_cancel = None      # threading.Event while a conversion runs
        self._dl_added = None         # the ffmpeg download started for an added video
        self._conv_state = {}         # remembered choices of the convert pop-up
        self._offering = False        # the "get ffmpeg" question is open
        self._session = None          # folder of the Pro Tools session last found
        self._last_by_session = {}    # session -> video last loaded in it, this run
        self._add_queue = []          # (session, file) dropped or added, not yet in the list
        self._add_waiting = False
        self._add_total = 0           # videos in the batch being added, 0 = none
        self._add_failed = []         # "name (why)" of those in it that didn't make it
        self._add_now = None          # the added video being converted or read
        self._conv_now = None         # the video ffmpeg is converting by itself
        self._pending = []            # (file or None, text) rows above the list
        self._picking = False         # the Convert video window is open
        self._want = None             # (video, since) the timecode asks for
        self._held = None             # (timecode's video,) when one was opened by hand
        self._bad = set()             # videos that didn't load
        self._gone = set()            # listed videos whose file is missing just now
        self._chose = False           # a video was chosen by hand: nothing replaces it
        self._postponed = None        # (session, video) held back for the startup check
        self._postponed_t = 0.0
        self._removed = set()         # removed from a list: never added back by itself
        self._auto_wait = {}          # folder -> the MP4 still being copied at startup
        self._auto_done = set()       # Video Files folders already checked for a new MP4 this run
        self._auto_busy = False       # that check, or the MP4 it queued, is still waiting
        self._auto_msg = ""           # its outcome, shown in the footer
        self._auto_msg_n = 0
        self._auto_logged = None

        root.title("%s %s" % (APP, VERSION))
        root.protocol("WM_DELETE_WINDOW", self.quit)

        self._build_video_window()
        self._build_controls()
        win_dark_titlebar(root)

        # VLC, and PicLock's own player beside it
        self.vlc = None
        self._vlc_error = ""
        self._player_note = ""       # which player shows the loaded video, and why
        self._tried = None           # the video last asked for, loaded or not
        self.video_win.update_idletasks()
        self._build_own_player()
        try:
            self.vlc = VLCPlayer()
            self.vlc.set_window(self.vlc_frame.winfo_id())
        except Exception as e:
            log(traceback.format_exc())
            self._vlc_error = str(e)
            self.vlc = None
            if not self.own:
                self._error(str(e))
        self.player = self.vlc or PlayerBase()

        self.engine = SyncEngine(self.mtc, self.player)
        self.engine.log = log
        self._build_still()
        self.engine.rate_setting = self.cfg["rate"]
        self.engine.offset_ms = float(self.cfg["offset_ms"])
        self.engine.start_tc_text = self.cfg.get("start_tc_default", "00:00:00:00")
        self.engine.start()
        self.rx.start()

        # MIDI
        try:
            self.midi = MidiInput(self.pt)
        except Exception as e:
            log(traceback.format_exc())
            self._error("MIDI could not be initialised:\n%r" % e)
        self.refresh_ports(auto_open=True)

        # PicLock's own MIDI port (Windows MIDI Services), made in the background
        self.vport = piclock_vport.VirtualPort(resource_path("Windows.Devices.Midi2.dll"), log=log)
        # (the worker only stores its result; Tk is touched from this thread only)
        self._vport_result = None
        self.vport.start(lambda st, msg: setattr(self, "_vport_result", (st, msg)))
        self.root.after(100, self._vport_poll)
        # reads Pro Tools' counter, so the picture loops when its playback does
        self.hui = piclock_hui.HuiLink(self.pt, resource_path("Windows.Devices.Midi2.dll"), log=log)
        self.hui.open()

        # Video: taken once from the session open in Pro Tools; if there is none,
        # reopen the last video. Pro Tools is checked again every few seconds
        # (only while it is stopped): opening another session loads that one's
        # video, but nothing new in the same session is loaded by itself.
        self._current_video = None
        self._pt_scanning = False
        self._pt_first = True
        self._load_from_pt = None      # first scan: started by main() once the window is up

        self._tick()

    # ---------------- video window ----------------
    def _build_video_window(self):
        w = self.video_win = tk.Toplevel(self.root, bg="black")
        w.withdraw()    # shown by apply_video_placement once placed (no default-size flash)
        self._video_fs = False   # is the window fullscreen right now
        w.title("%s - Video" % APP)
        w.protocol("WM_DELETE_WINDOW", self.toggle_video_window)
        self.video_frame = tk.Frame(w, bg="black")
        self.video_frame.pack(side="top", fill="both", expand=True)

        bar = self.status_bar = tk.Frame(w, bg=C["bar"], height=36)
        bar.pack_propagate(False)
        tk.Frame(bar, bg="#2A303A", height=1).pack(side="top", fill="x")
        self.sb_state = pill(bar, C["bar"])
        self.sb_state.pack(side="left", padx=(14, 12))
        self.sb_tc = tk.Label(bar, text="--:--:--:--", fg=C["bright"], bg=C["bar"],
                              font=(MONO, 14, "bold"))
        self.sb_tc.pack(side="left")
        self.sb_info = tk.Label(bar, text="", fg=C["muted"], bg=C["bar"], anchor="e", font=(UI, 9))
        self.sb_info.pack(side="right", padx=14)
        if self.cfg.get("status_bar", True):
            bar.pack(side="bottom", fill="x", before=self.video_frame)
        w.geometry("960x580")
        # right-click menu on the picture (VLC ignores the mouse, so the
        # click reaches these Tk widgets)
        # VLC gets a window of its own, so the own stopped picture can lie over it
        self.vlc_frame = tk.Frame(self.video_frame, bg="black")
        self.vlc_frame.place(x=0, y=0, relwidth=1, relheight=1)
        for wid in (w, self.video_frame, self.vlc_frame, bar, self.sb_state, self.sb_tc, self.sb_info):
            wid.bind("<Button-3>", self._video_menu)
        self._first_click = None
        w.bind("<Button-1>", self._video_click)    # its children's clicks arrive here too

    def _video_click(self, event):
        """Double-click on the picture: fullscreen and half size, back and forth.
        Paired here: Tk's own double-click also fires for every further click of a quick run."""
        if self._pickers or event.widget not in (self.video_win, self.video_frame, self.vlc_frame):
            return
        first, self._first_click = self._first_click, (event.time, event.x_root, event.y_root)
        limit = 500
        if IS_WIN:
            import ctypes
            limit = ctypes.windll.user32.GetDoubleClickTime()
        if first and 0 <= event.time - first[0] <= limit and \
                abs(event.x_root - first[1]) <= 5 and abs(event.y_root - first[2]) <= 5:
            self._first_click = None             # the pair is used up: the next click starts fresh
            self.set_video_size("half" if self._video_fs else "full")

    def _refresh_monitors(self):
        """Screens can be added, removed or resized while PicLock runs: read them
        again, keeping the selected one (found by its position)."""
        mons = list_monitors(self.root)
        if mons == self.monitors:
            return
        i = self.mon_combo.current()
        at = self.monitors[i][1:3] if 0 <= i < len(self.monitors) else None
        self.monitors = mons
        self.mon_combo.config(values=[m[0] for m in mons])
        self.mon_combo.current(next((n for n, m in enumerate(mons) if m[1:3] == at), 0))
        log("screens changed: %s" % ", ".join("%s at %d,%d" % m[:3] for m in mons))

    def _build_own_player(self):
        """The player that does without VLC. Its window is made here, on Tk's thread."""
        self.own = None
        if not IS_WIN:
            return
        try:
            import piclock_play
            f = self.video_frame
            f.update_idletasks()
            own = piclock_play.OwnPlayer(f.winfo_id(), f.winfo_width(), f.winfo_height(), log)
        except Exception:
            log("PicLock's own player not available:\n" + traceback.format_exc())
            return
        f.bind("<Configure>", lambda e: own.resize(e.width, e.height), add="+")
        self.own = own

    def _build_still(self):
        """PicLock's own picture while stopped. Without it VLC shows it, as before."""
        self.still = None
        if not (IS_WIN and self.vlc):
            return
        try:
            import piclock_frames
            f = self.video_frame
            f.update_idletasks()
            still = piclock_frames.StillPicture(f.winfo_id(), f.winfo_width(), f.winfo_height(), log)
        except Exception:
            log("own stopped picture not available:\n" + traceback.format_exc())
            return
        f.bind("<Configure>", lambda e: still.resize(e.width, e.height), add="+")
        self.still = self.engine.still = still

    def _video_menu(self, event):
        if self._pickers:     # a size change now would cover the open picker
            return
        self._refresh_monitors()
        m = tk.Menu(self.root, tearoff=0, bg=C["card"], fg=C["text"], activebackground=C["accent"],
                    activeforeground="white", selectcolor=C["green"], bd=0, relief="flat",
                    font=(UI, 10))
        size = tk.StringVar(value="full" if self.fullscreen_var.get() else "half")
        m.add_radiobutton(label="Fullscreen", variable=size, value="full",
                          command=lambda: self.set_video_size("full"))
        m.add_radiobutton(label="Half size", variable=size, value="half",
                          command=lambda: self.set_video_size("half"))
        m.add_separator()
        m.add_checkbutton(label="Status bar", variable=self.statusbar_var, command=self.toggle_status_bar)
        if len(self.monitors) > 1:
            mons = tk.Menu(m, tearoff=0, bg=C["card"], fg=C["text"], activebackground=C["accent"],
                           activeforeground="white", selectcolor=C["green"], font=(UI, 10))
            cur = tk.IntVar(value=self.mon_combo.current())
            for i, mon in enumerate(self.monitors):
                mons.add_radiobutton(label=mon[0], variable=cur, value=i,
                                     command=lambda i=i: (self.mon_combo.current(i), self.apply_video_placement()))
            m.add_cascade(label="Screen", menu=mons)
        m.add_separator()
        m.add_command(label="Hide video window", command=self.toggle_video_window)
        self._menu_vars = (size,)   # keep the variable alive while the menu is open
        try:
            m.tk_popup(event.x_root, event.y_root)
        finally:
            m.grab_release()

    def set_video_size(self, mode):
        self.fullscreen_var.set(mode == "full")
        self.apply_video_placement()

    def _remember_video_geom(self):
        """Keep the windowed video window's position/size (and maximised
        state), so hiding and showing it brings it back exactly as it was."""
        w = self.video_win
        try:
            st = w.state()
            if st not in ("normal", "zoomed") or self._video_fs:
                return
            zoomed = st == "zoomed"
            if zoomed:
                w.state("normal")              # remember the un-maximised size
                w.update_idletasks()
            self.cfg["video_geom"] = {"geom": w.geometry(), "zoomed": zoomed}
        except tk.TclError:
            pass

    def _saved_video_geom(self):
        """The remembered geometry if it's still on one of the screens."""
        g = self.cfg.get("video_geom") or {}
        try:
            size, x, y = g["geom"].replace("+-", "+~").split("+")
            ww, hh = (int(v) for v in size.split("x"))
            x, y = int(x.replace("~", "-")), int(y.replace("~", "-"))
        except (KeyError, ValueError, AttributeError):
            return None
        cx, cy = x + ww // 2, y + min(hh // 2, 40)     # centre / title-bar area
        for _, mx, my, mw, mh, _ in self.monitors:
            if mx <= cx < mx + mw and my <= cy < my + mh:
                return g
        return None

    def _video_monitor(self):
        """Index of the screen the (visible) video window is mostly on."""
        w = self.video_win
        try:
            cx = w.winfo_rootx() + w.winfo_width() // 2
            cy = w.winfo_rooty() + w.winfo_height() // 2
        except tk.TclError:
            return None
        for i, (_, mx, my, mw, mh, _) in enumerate(self.monitors):
            if mx <= cx < mx + mw and my <= cy < my + mh:
                return i
        return None

    def apply_video_placement(self, restore=False):
        self._refresh_monitors()
        mons = self.monitors
        w = self.video_win
        fs = self.fullscreen_var.get()
        if fs and not self._video_fs and w.state() in ("normal", "zoomed"):
            # going fullscreen: on the screen the window is on now, and
            # remember the window so leaving fullscreen puts it back
            i = self._video_monitor()
            self._remember_video_geom()
            if i is not None:
                self.mon_combo.current(i)
        elif not fs and self._video_fs:
            restore = True      # leaving fullscreen: back to where it was
        idx = self.mon_combo.current()
        if idx < 0 or idx >= len(mons):
            return
        _, x, y, mw, mh, _ = mons[idx]
        saved = self._saved_video_geom() if (restore and not fs) else None
        if saved and self._video_fs:
            # leaving fullscreen after picking another screen: stay on that one
            size, sx, sy = saved["geom"].replace("+-", "+~").split("+")
            sw, sh = (int(v) for v in size.split("x"))
            cx = int(sx.replace("~", "-")) + sw // 2
            cy = int(sy.replace("~", "-")) + min(sh // 2, 40)
            if not (x <= cx < x + mw and y <= cy < y + mh):
                saved = None
        if w.state() == "zoomed":
            w.state("normal")       # un-maximise first, or the new size/position won't stick
        w.withdraw()
        self.root.tk.call("wm", "overrideredirect", w._w, int(fs))
        if saved:
            w.geometry(saved["geom"])
        elif fs:
            w.geometry("%dx%d+%d+%d" % (mw, mh, x, y))
        else:
            ww, hh = mw // 2, mh // 2   # "Half size": half the screen, centred
            w.geometry("%dx%d+%d+%d" % (ww, hh, x + (mw - ww) // 2, y + (mh - hh) // 2))
        # Pro Tools must never cover the picture (but an open message must show)
        w.attributes("-topmost", not self._pickers)
        w.deiconify()
        if saved and saved.get("zoomed"):
            w.state("zoomed")
        w.update_idletasks()
        if not fs:
            win_dark_titlebar(w)
        win_set_noactivate(w, fs)
        self._video_fs = fs
        self.cfg["monitor"] = idx
        self.cfg["fullscreen"] = fs
        if not self._pickers:
            win_bring_to_front(w)
        self.root.after(50, self._after_video_placement)

    def _after_video_placement(self):
        """The control window takes the keyboard back, which can put it (or
        another app) over the video: make sure the video is still showing."""
        self.root.focus_force()
        w = self.video_win
        if w.state() == "withdrawn":      # hidden on purpose in the meantime
            return
        if not self._pickers:
            win_bring_to_front(w)
        i = self._video_monitor()
        log("video window: %s on %s" % ("fullscreen" if self._video_fs else "windowed",
                                        self.monitors[i][0] if i is not None else "no screen"))

    def toggle_video_window(self):
        if self.video_win.state() == "withdrawn":
            self.apply_video_placement(restore=True)
        else:
            self._remember_video_geom()
            self.video_win.withdraw()
            log("video window: hidden")

    def toggle_status_bar(self):
        on = self.statusbar_var.get()
        if on:
            self.status_bar.pack(side="bottom", fill="x", before=self.video_frame)
        else:
            self.status_bar.pack_forget()
        self.cfg["status_bar"] = on

    # ---------------- control window ----------------
    def _row(self, grid, row, label, for_widget=None):
        ttk.Label(grid, text=label, style="Card.TLabel").grid(row=row, column=0, sticky="w",
                                                             padx=(0, 12), pady=5)
        f = ttk.Frame(grid, style="Card.TFrame")
        f.grid(row=row, column=1, sticky="ew", pady=5)
        return f

    def _card(self, parent, title):
        c = card(parent)
        c.pack(fill="x", padx=self._mx, pady=(self._gap, 0))
        self.glass.add(c)
        self._last_card = c
        p = glass.px
        inner = ttk.Frame(c, style="Card.TFrame", padding=(p(8), p(4), p(8), p(4)))
        inner.pack(fill="x")
        ttk.Label(inner, text=title, style="Section.Card.TLabel").pack(anchor="w", pady=(0, 4))
        grid = ttk.Frame(inner, style="Card.TFrame")
        grid.pack(fill="x")
        grid.columnconfigure(0, minsize=150)
        grid.columnconfigure(1, weight=1)
        return grid

    def _build_controls(self):
        r = self.root
        p = glass.px
        self.glass = glass.Backdrop(r, on_layout=self._place_footer)
        P = self.glass.pad
        self._mx = p(20) + P                 # side margin to the card frames
        self._gap = p(14) + 2 * P            # space between card frames
        outer = r

        # ---- header: big timecode + status ----
        head = card(outer)
        head.pack(fill="x", padx=self._mx, pady=(p(16) + P, 0))
        self.glass.add(head)
        hin = tk.Frame(head, bg=C["card"], padx=p(8), pady=p(6))
        hin.pack(fill="x")
        left = tk.Frame(hin, bg=C["card"])
        left.pack(side="left")
        self.big_tc = tk.Label(left, text="--:--:--:--", font=(MONO, 30, "bold"),
                               fg=C["bright"], bg=C["card"])
        self.big_tc.pack(anchor="w")
        pills = tk.Frame(left, bg=C["card"])
        pills.pack(anchor="w", pady=(8, 0))
        self.state_pill = pill(pills, C["card"])
        self.state_pill.pack(side="left")
        self.lock_pill = pill(pills, C["card"])
        right = tk.Frame(hin, bg=C["card"])
        right.pack(side="right", anchor="n")
        self.mtc_led = tk.Label(right, text="● no MTC", fg=C["muted"], bg=C["card"],
                                font=(UI, 10, "bold"))
        self.mtc_led.pack(anchor="e")
        self.stats = tk.Label(right, text="", fg=C["muted"], bg=C["card"], font=(UI, 9))
        self.stats.pack(anchor="e", pady=(4, 0))

        # ---- timecode card ----
        g = self._card(outer, "TIMECODE")
        f = self._row(g, 0, "MTC input (MIDI)")
        self.port_var = tk.StringVar()
        self.port_combo = ttk.Combobox(f, textvariable=self.port_var, state="readonly", width=30)
        self.port_combo.pack(side="left", fill="x", expand=True)
        self.port_combo.bind("<<ComboboxSelected>>", lambda e: self.open_port(self.port_var.get()))
        ttk.Button(f, text="Refresh", command=self.refresh_ports).pack(side="left", padx=(8, 0))

        f = self._row(g, 1, "Video starts at TC")
        self.start_var = tk.StringVar(value=self.cfg.get("start_tc_default", "01:00:00:00"))
        e = ttk.Entry(f, textvariable=self.start_var, width=12, font=(MONO, 10))
        e.pack(side="left")
        e.bind("<Return>", lambda ev: self.apply_start_tc())
        e.bind("<KP_Enter>", lambda ev: self.apply_start_tc())
        e.bind("<Escape>", lambda ev: self.revert_start_tc())
        # Leaving the field does NOT apply a half-typed value: only Enter does.
        e.bind("<FocusOut>", lambda ev: self.revert_start_tc())
        ttk.Button(f, text="Use current PT position",
                   command=self.start_from_mtc).pack(side="left", padx=(8, 0))
        self.start_err = ttk.Label(f, text="Enter to apply", style="Muted.Card.TLabel")
        self.start_err.pack(side="left", padx=(10, 0))

        f = self._row(g, 2, "Timecode rate")
        self.rate_var = tk.StringVar(value=self.cfg.get("rate", "Auto"))
        rc = ttk.Combobox(f, textvariable=self.rate_var, state="readonly", width=10,
                          values=["Auto"] + RATE_NAMES)
        rc.pack(side="left")
        rc.bind("<<ComboboxSelected>>", lambda ev: self.apply_rate())
        self.rate_info = ttk.Label(f, text="", style="Muted.Card.TLabel")
        self.rate_info.pack(side="left", padx=(10, 0))

        f = self._row(g, 3, "Picture offset (ms)")
        self.offset_var = tk.StringVar(value="%g" % float(self.cfg.get("offset_ms", 0)))
        sp = ttk.Spinbox(f, from_=-2000, to=2000, increment=5, width=7, font=(MONO, 10),
                         textvariable=self.offset_var, command=self.apply_offset)
        sp.pack(side="left")
        sp.bind("<Return>", lambda ev: self.apply_offset())
        sp.bind("<FocusOut>", lambda ev: self.apply_offset())
        ttk.Button(f, text="−1 frame", command=lambda: self.nudge(-1)).pack(side="left", padx=(8, 0))
        ttk.Button(f, text="+1 frame", command=lambda: self.nudge(1)).pack(side="left", padx=(6, 0))
        ttk.Button(f, text="Reset", command=lambda: self.set_offset(0)).pack(side="left", padx=(6, 0))
        ttk.Label(f, text="+ = picture earlier", style="Muted.Card.TLabel").pack(side="left", padx=(10, 0))

        f = self._row(g, 4, "iZotope RX")
        self.follow_rx_var = tk.BooleanVar(value=bool(self.cfg["follow_rx"]))
        ttk.Checkbutton(f, text="Follow iZotope RX", variable=self.follow_rx_var,
                        style="Card.TCheckbutton", command=self.apply_follow_rx).pack(side="left")
        ttk.Label(f, text="RX picture offset (ms)", style="Card.TLabel").pack(side="left", padx=(18, 8))
        self.rx_offset_var = tk.StringVar(value="%g" % float(self.cfg["rx_offset_ms"]))
        sp = ttk.Spinbox(f, from_=-2000, to=2000, increment=5, width=7, font=(MONO, 10),
                         textvariable=self.rx_offset_var, command=self.apply_rx_offset)
        sp.pack(side="left")
        sp.bind("<Return>", lambda ev: self.apply_rx_offset())
        sp.bind("<FocusOut>", lambda ev: self.apply_rx_offset())

        # ---- video card ----
        g = self._card(outer, "VIDEO")
        f = self._row(g, 0, "Video file")
        names = ttk.Frame(f, style="Card.TFrame")
        names.pack(side="left", fill="x", expand=True)
        self.file_label = ttk.Label(names, text="(none)", style="Bright.Card.TLabel")
        self.file_label.pack(anchor="w")
        self.vinfo = ttk.Label(names, text="", style="Muted.Card.TLabel")
        self.vinfo.pack(anchor="w")
        self.open_btn = ttk.Button(f, text="Open video…", style="Accent.TButton",
                                   command=self.choose_video)
        self.open_btn.pack(side="right")
        self.conv_btn = ttk.Button(f, text="Convert video…", width=16, command=self.convert_video)
        self.conv_btn.pack(side="right", padx=(0, 6))

        f = self._row(g, 1, "Video screen")
        self.monitors = list_monitors(self.root)
        self.mon_combo = ttk.Combobox(f, state="readonly", width=30,
                                      values=[m[0] for m in self.monitors])
        mi = self.cfg.get("monitor", -1)
        if not (0 <= mi < len(self.monitors)):
            mi = next((i for i, m in enumerate(self.monitors) if not m[5]), 0)
        self.mon_combo.current(mi)
        self.mon_combo.config(postcommand=self._refresh_monitors)
        self.mon_combo.pack(side="left", fill="x", expand=True)
        self.mon_combo.bind("<<ComboboxSelected>>", lambda e: self.apply_video_placement())
        ttk.Button(f, text="Show / hide video", command=self.toggle_video_window).pack(side="left", padx=(8, 0))

        f = ttk.Frame(g, style="Card.TFrame")
        f.grid(row=2, column=1, sticky="w", pady=(4, 2))
        self.fullscreen_var = tk.BooleanVar(value=self.cfg.get("fullscreen", True))
        ttk.Checkbutton(f, text="Fullscreen (off = half size)", variable=self.fullscreen_var, style="Card.TCheckbutton",
                        command=self.apply_video_placement).pack(side="left")
        self.statusbar_var = tk.BooleanVar(value=self.cfg.get("status_bar", True))
        ttk.Checkbutton(f, text="Status bar under picture", variable=self.statusbar_var,
                        style="Card.TCheckbutton",
                        command=self.toggle_status_bar).pack(side="left", padx=(18, 0))

        ttk.Label(g, text="Videos", style="Card.TLabel").grid(row=3, column=0, sticky="nw",
                                                              padx=(0, 12), pady=5)
        f = ttk.Frame(g, style="Card.TFrame")
        f.grid(row=3, column=1, sticky="ew", pady=5)
        self.video_list = tk.Listbox(f, height=4, activestyle="none", exportselection=False, font=(MONO, 9),
                                     bg=C["field"], fg=C["text"], selectbackground=C["accent"],
                                     selectforeground="white", bd=0, highlightthickness=1,
                                     highlightbackground=C["fieldbd"], highlightcolor=C["focus"])
        self.video_list.pack(fill="x")
        self.video_list.bind("<ButtonRelease-1>", self._pick_entry)
        self.video_list.bind("<Delete>", lambda e: self.remove_video())
        b = ttk.Frame(f, style="Card.TFrame")
        b.pack(fill="x", pady=(6, 0))
        ttk.Button(b, text="Add video…", command=self.add_videos_dialog).pack(side="left")
        ttk.Button(b, text="Remove", command=self.remove_video).pack(side="left", padx=(6, 0))
        self.cancel_all_btn = ttk.Button(b, text="Cancel all", command=self.cancel_all)   # shown while adding
        ttk.Label(b, text="Drag videos here", style="Muted.Card.TLabel").pack(side="right")

        # ---- footer: text straight on the glass background ----
        self._last_card.pack_configure(pady=(self._gap, p(40) + P))  # room for the footer
        self.detail = glass.CanvasLabel(self.glass, text="", anchor="w", font=(UI, 9))
        self.detail.on_click(self.choose_video_folder, C["text"])
        # bottom right: version + "Check for updates" link
        self.upd_link = glass.CanvasLabel(self.glass, text=self._upd_link_text(), anchor="e", font=(UI, 9))
        self.upd_link.on_click(lambda: self._update_check(manual=True), C["text"])

        r.minsize(700, 0)
        r.bind("<F11>", lambda e: (self.fullscreen_var.set(not self.fullscreen_var.get()),
                                   self.apply_video_placement()))
        # the video window stays hidden at startup: it appears when a video is
        # opened, or with "Show / hide video"

    def _place_footer(self, W, H):
        if not hasattr(self, "detail"):
            return
        edge = self._mx - self.glass.pad + glass.px(6)
        y = H - glass.px(24)
        self.detail.place_at(edge, y)
        if hasattr(self, "upd_link"):
            self.upd_link.place_at(W - edge, y)
            self._wrap_footer()

    def _wrap_footer(self):
        """The bottom line wraps before it reaches "Check for updates"."""
        edge = self._mx - self.glass.pad + glass.px(6)
        self.detail.wrap(self.glass.cv.winfo_width() - 2 * edge - self.upd_link.width() - glass.px(16))

    # ---------------- dark dialog ----------------
    def _pick(self, picker, **options):
        """Show a Windows file picker or message box above the video. The video
        stops being always-on-top while it is open, or it would cover it, and
        ignores clicks, or one click would bring it back in front."""
        w = self.video_win
        parent = options.pop("parent", self.root)
        above = parent.winfo_toplevel()      # a PicLock dialog is on top itself
        above = above if above is not self.root and above.attributes("-topmost") else None
        self._pickers += 1
        if above:
            above.attributes("-topmost", False)
        w.attributes("-topmost", False)
        w.attributes("-disabled", True)
        try:
            return picker(parent=parent, **options)
        finally:
            self._pickers -= 1
            if not self._pickers:
                w.attributes("-disabled", False)
                w.attributes("-topmost", True)
            if above:               # after the video, so it ends up in front of it
                above.attributes("-topmost", True)
                above.lift()

    def _error(self, msg):
        self._pick(lambda parent: error_box(APP, msg, parent))

    def _dialog(self, heading, body=None, note="", buttons=(("OK", True, True),), warn=False, front=False):
        """Small dark modal dialog. buttons: (text, value, is_default). Returns value."""
        d = tk.Toplevel(self.root, bg=C["bg"])
        d.withdraw()
        d.title(APP)
        d.transient(self.root)
        d.resizable(False, False)
        result = {"v": next((v for _, v, dflt in buttons if dflt), None)}

        p = glass.px
        d._glass = glass.Backdrop(d)
        P = d._glass.pad
        panel = card(d)
        panel.pack(fill="both", expand=True, padx=p(16) + P, pady=p(16) + P)
        d._glass.add(panel)
        top = tk.Frame(panel, bg=C["card"], padx=p(10), pady=p(8))
        top.pack(fill="both")
        if warn:
            cv = tk.Canvas(top, width=30, height=28, bg=C["card"], highlightthickness=0)
            cv.create_polygon(15, 3, 28, 26, 2, 26, outline=C["amber"], fill="", width=2, joinstyle="round")
            cv.create_line(15, 11, 15, 18, fill=C["amber"], width=2)
            cv.create_line(15, 21, 15, 23, fill=C["amber"], width=2)
            cv.pack(side="left", anchor="n", padx=(0, 14))
        col = tk.Frame(top, bg=C["card"])
        col.pack(side="left", fill="both")
        tk.Label(col, text=heading, bg=C["card"], fg=C["bright"], font=(UI, 11, "bold"),
                 justify="left").pack(anchor="w")
        if body:
            body(col)
        if note:
            tk.Label(col, text=note, bg=C["card"], fg=C["text2"], font=(UI, 10), justify="left",
                     wraplength=360).pack(anchor="w", pady=(10, 0))

        bf = tk.Frame(panel, bg=C["card"], padx=p(10))
        bf.pack(fill="x", pady=(p(4), p(8)))
        default_btn = None

        def close(v):
            result["v"] = v
            d.grab_release()
            d.destroy()

        for text, value, dflt in reversed(buttons):
            b = ttk.Button(bf, text=text, style="Accent.TButton" if dflt else "TButton",
                           command=lambda v=value: close(v))
            b.pack(side="right", padx=(8, 0))
            if dflt:
                default_btn = b
        # Esc / the window's X = the "no" button (Cancel, Later, Not now, Keep going ...)
        cancel_v = next((v for _, v, _d in buttons if not v), result["v"])
        result["v"] = cancel_v
        d.bind("<Return>", lambda e: (d.focus_get().invoke() if isinstance(d.focus_get(), ttk.Button)
                                      else close(cancel_v)))
        d.bind("<Escape>", lambda e: close(cancel_v))
        d.protocol("WM_DELETE_WINDOW", lambda: close(cancel_v))

        d.update_idletasks()
        x = self.root.winfo_rootx() + (self.root.winfo_width() - d.winfo_reqwidth()) // 2
        y = self.root.winfo_rooty() + (self.root.winfo_height() - d.winfo_reqheight()) // 3
        d.geometry("+%d+%d" % (max(0, x), max(0, y)))
        d.deiconify()
        win_dark_titlebar(d)
        if front or self.video_win.state() != "withdrawn":
            d.attributes("-topmost", True)    # never behind the always-on-top video
            d.lift()
        if front:          # pops up over Pro Tools
            d.focus_force()
        d.grab_set()
        if default_btn:
            default_btn.focus_set()
        self.root.wait_window(d)
        return result["v"]

    # ---------------- actions ----------------
    def refresh_ports(self, auto_open=False):
        if not self.midi:
            return
        try:
            ports = self.midi.ports()
        except Exception as e:
            ports = []
            log("ports: %r" % e)
        # the HUI ports carry no timecode: never offered, never picked
        ports = [p for p in ports if not p.startswith(piclock_hui.PORT_PREFIX)]
        self.port_combo["values"] = ports
        want = self.cfg.get("midi_port", "")
        pick = None
        fallback = False     # the saved port isn't there (yet): don't save this choice
        if want in ports:
            pick = want
        else:
            base = want.rsplit(" ", 1)[0] if want else ""
            pick = next((p for p in ports if base and p.startswith(base)), None)
            fallback = pick is None and bool(want)
            if pick is None:
                pick = next((p for p in ports if p.startswith(piclock_vport.PORT_NAME)), None)
            if pick is None:
                pick = next((p for p in ports if "loopmidi" in p.lower()), None)
        if pick:
            self.port_var.set(pick)
            if auto_open or (self.midi.name != pick):
                self.open_port(pick, save=not fallback)
        elif not ports:
            self.port_var.set("")
            self.detail.config(text="No MIDI inputs found. Install Windows MIDI Services Transports or loopMIDI.")

    def open_port(self, name, save=True):
        try:
            self.midi.open(name)
            if save:
                self.cfg["midi_port"] = name
                save_settings(self.cfg)
        except Exception as e:
            log(traceback.format_exc())
            self._error("Could not open MIDI port '%s':\n%s" % (name, e))

    def _vport_poll(self):
        if self._vport_result is None:
            self.root.after(100, self._vport_poll)
        else:
            self._vport_ready(*self._vport_result)

    def _vport_ready(self, status, msg):
        log("MIDI port: %s - %s" % (status, msg))
        if status == "unavailable":
            return
        # The first time PicLock has its own port, switch to it; after that the
        # user's choice in the dropdown is kept.
        if not self.cfg.get("vport_adopted"):
            self.cfg["vport_adopted"] = True
            self.cfg["midi_port"] = piclock_vport.PORT_NAME
            save_settings(self.cfg)
        self.refresh_ports()

    # ---------------- follow Pro Tools loops ----------------
    def _loop_text(self):
        """What the bottom line says about loops; also keeps log.txt up to date.
        The window only says it once Pro Tools is sending timecode."""
        if not self.hui:
            return ""
        problem = self.hui.problem()
        loop = self.mtc.loop_status()[0]
        if problem != self._loop_note and not problem.endswith("…"):
            log("Loops: %s" % (problem or "ready"))
            self._loop_note = problem
        if abs(loop - self._loop_logged) > 0.2:
            if loop:
                log("Loops: Pro Tools looped, MTC is %.2f s ahead" % loop)
            self._loop_logged = loop
        return "Loops: " + problem if problem and self._mtc_seen else ""

    # ---------------- updates (GitHub Releases) ----------------
    def _upd_link_text(self, msg="Check for updates"):
        return "v%s  ·  %s" % (VERSION, msg)

    def _upd_link_say(self, msg, revert_ms=6000):
        """Show a short result in the link, then go back to "Check for updates"."""
        self.upd_link.config(text=self._upd_link_text(msg))
        if getattr(self, "_upd_link_after", None):
            self.root.after_cancel(self._upd_link_after)
        self._upd_link_after = self.root.after(revert_ms, lambda: self.upd_link.config(
            text=self._upd_link_text())) if revert_ms else None

    def _update_check(self, manual=False):
        """manual: from the "Check for updates" link (always answers);
        otherwise the quiet check at start (only speaks up for a new version)."""
        if getattr(self, "_upd_busy", False):     # a check, prompt or download is already going
            if manual and getattr(self, "_upd_waiting", False):
                self._upd_manual = True               # was waiting for playback to stop: ask now
                self._upd_waiting = False
            return
        if not manual and not piclock_update.can_update():
            return
        self._upd_busy = True
        self._upd_manual = manual
        self._upd_result = None
        if manual:
            self._upd_link_say("Checking…", revert_ms=0)

        def work():
            try:
                r = piclock_update.check(VERSION) or "current"   # None = no newer version
            except Exception as e:
                log("update check: %r" % e)
                r = "error"
            self._upd_result = r
        threading.Thread(target=work, daemon=True, name="piclock-update").start()
        self.root.after(500, self._update_poll)

    def _update_poll(self):
        r = self._upd_result
        if r is None:
            self.root.after(500, self._update_poll)
            return
        manual = self._upd_manual
        if r in ("current", "error"):
            self._upd_busy = False
            if manual:
                self._upd_link_say("Couldn't reach GitHub" if r == "error" else "You're up to date")
            return
        if not self._upd_manual and (self.loading or self.mtc.snapshot().playing):
            self._upd_waiting = True
            self.root.after(30000, self._update_poll)     # never interrupt playback
            return
        self._upd_waiting = False
        if manual:
            self._upd_link_say("PicLock %s is available" % r["version"])
        log("update available: %s" % r["version"])
        if not piclock_update.can_update():               # running from source
            self._dialog("PicLock %s is available" % r["version"],
                         note="Download it from:\n%s" % r["page"])
            self._upd_busy = False
            return
        notes = "\n".join(l.strip().lstrip("#*- ").rstrip() for l in r["notes"].splitlines() if l.strip())
        if len(notes) > 700:
            notes = notes[:700].rsplit("\n", 1)[0] + "\n…"
        ok = self._dialog("PicLock %s is available" % r["version"],
                          note=("You have %s. Update now? PicLock restarts when it's done.\n\n%s"
                                % (VERSION, notes)).strip(),
                          buttons=(("Later", False, False), ("Update", True, True)))
        if ok:
            self._update_download(r)                      # _upd_busy stays on until it's done
        else:
            self._upd_busy = False

    def _update_download(self, info):
        self._upd_done = None
        self._update_status = "Downloading PicLock %s…" % info["version"]

        def progress(f):
            self._update_status = "Downloading PicLock %s…  %d %%" % (info["version"], f * 100)

        def work():
            try:
                self._upd_done = ("ok", piclock_update.download(info, progress))
            except Exception as e:
                log("update download: %r" % e)
                self._upd_done = ("error", str(e))
        threading.Thread(target=work, daemon=True, name="piclock-update-dl").start()
        self.root.after(200, self._update_wait, info)

    def _update_wait(self, info):
        if self._upd_done is None:
            self.root.after(200, self._update_wait, info)
            return
        kind, val = self._upd_done
        self._update_status = ""
        if kind == "ok":
            try:
                self._restart_path = piclock_update.install(val)
                log("updated to %s, restarting" % info["version"])
                self.quit()
                return
            except Exception as e:
                log(traceback.format_exc())
                val = str(e)
        self._upd_busy = False
        self._dialog("Update didn't work", warn=True,
                     note="%s\n\nYou can download it from:\n%s" % (val, info["page"]))

    # ---------------- Pro Tools session video ----------------
    PT_SCAN_EVERY_MS = 8000

    def _pt_scan(self):
        if self._pt_scanning:
            return
        if not self._pt_first and (self.loading or self.mtc.snapshot().playing):
            self.root.after(self.PT_SCAN_EVERY_MS, self._pt_scan)   # never scan while rolling
            return
        self._pt_scanning = True

        def work():
            try:
                r = piclock_pt.find_session_video()
            except Exception:
                log(traceback.format_exc())
                r = None
            self.root.after(0, lambda: self._pt_result(r))

        threading.Thread(target=work, daemon=True).start()

    def _pt_result(self, r):
        self._pt_scanning = False
        first, self._pt_first = self._pt_first, False
        can_load = bool(self.vlc or self.own) and not self.loading
        if r:
            self._pt_last = r
        session = piclock_pt.last_scan["session"]
        if not session and r and not self._session:     # only guess from the video when none is known
            session = r["session"]
        back = {p for p in self._gone if os.path.isfile(p)}
        if back:
            self._gone -= back
            self._refresh_list()
        if session and session != self._session and can_load:
            self._open_session(session, r)
        elif first and not session and can_load:
            last = self.cfg.get("last_video")
            if last and os.path.isfile(last):
                self.load_video(last)
        self.root.after(self.PT_SCAN_EVERY_MS, self._pt_scan)
        self._auto_check()

    # Every time PicLock opens: if the newest video in Video Files is an MP4, convert it.
    def _auto_folder(self):
        """Video Files of the open Pro Tools session, else the one the last video
        came from, else the folder chosen by hand."""
        session = piclock_pt.last_scan["session"]
        if session:
            d = os.path.join(session, "Video Files")
            return d if os.path.isdir(d) else None
        d = os.path.dirname(self.cfg.get("last_video") or "")
        while d and os.path.basename(d).lower() != "video files":      # the video may be in a subfolder
            up = os.path.dirname(d)
            d = "" if up == d else up
        for d in (d, self.cfg.get("video_folder")):
            if d and os.path.isdir(d):
                return d
        return None

    def _auto_say(self, msg, seconds=None):
        """Show (and log) what the check did; seconds=None: until something else happens."""
        self._auto_msg = msg
        self._auto_msg_n += 1
        if msg and msg != self._auto_logged:
            self._auto_logged = msg
            log("startup check: %s" % msg)
        if seconds:
            n = self._auto_msg_n
            self.root.after(seconds * 1000, lambda: n == self._auto_msg_n and setattr(self, "_auto_msg", ""))

    def _auto_no_folder(self):
        scan = piclock_pt.last_scan
        if scan["session"]:
            msg = "This session has no Video Files folder. Click here to choose the video folder"
        elif scan["denied"]:
            msg = "Pro Tools runs as administrator, so its session can't be seen. Click here to choose the video folder"
        elif scan["pt"]:
            msg = "Can't see which session is open in Pro Tools. Click here to choose the video folder"
        else:
            msg = "Open a Pro Tools session, or click here to choose the video folder"
        if msg != self._auto_logged and scan["pt"]:
            log("Pro Tools has %d files open: %s" % (len(scan["files"]), "; ".join(scan["files"][:12])))
        if scan["session"]:        # counts as checked: nothing added later is picked up
            self._auto_done.add(os.path.normcase(os.path.join(scan["session"], "Video Files")))
        if msg != self._auto_msg:
            self._auto_say(msg)

    def choose_video_folder(self):
        """Click on the footer while it shows the outcome of the check."""
        if not self._auto_msg or self._auto_busy or self._conv_cancel or self._offering:
            return
        d = self._pick(filedialog.askdirectory, title="Choose the video folder")
        if not d:
            return
        d = os.path.normpath(d)
        if os.path.isdir(os.path.join(d, "Video Files")):              # the session folder was picked
            d = os.path.join(d, "Video Files")
        self.cfg["video_folder"] = d
        save_settings(self.cfg)
        self._auto_done.discard(os.path.normcase(d))
        self._auto_check(d)

    @staticmethod
    def _file_key(path, st):
        return "%s|%d|%d" % (os.path.normcase(path), st.st_size, int(st.st_mtime))

    def _auto_check(self, folder=None):
        """Look at a Video Files folder once per run, in the background."""
        if self._auto_busy or self._conv_cancel:
            return
        if not folder and not piclock_pt.last_scan["session"] and (self._session or self._auto_done or self._chose):
            return          # Pro Tools closed or no session: the one check has been made
        folder = folder or self._auto_folder()
        if not folder:
            self._auto_no_folder()
            return
        if os.path.normcase(folder) in self._auto_done:
            return
        self._auto_busy = True
        skip = set(self.cfg.get("convert_declined", []))

        listed = list(self._entries())
        wait = self._auto_wait.pop(os.path.normcase(folder), None)

        def work():
            try:
                res = self._auto_find(folder, skip, listed, wait)
            except Exception as e:
                log(traceback.format_exc())
                res = "Couldn't check the newest video: %s" % e
            self.root.after(0, lambda: self._auto_found(folder, res))
        threading.Thread(target=work, daemon=True).start()

    def _auto_find(self, folder, skip, listed=(), wait=None):
        """(src,) to convert, None while it's still being copied, or a text: why there's nothing to do."""
        src = wait if wait and os.path.isfile(wait) else piclock_pt.newest_video(folder)
        log("startup check: folder %s, newest video %s" % (folder, src))
        if not src:
            return "No video in %s" % folder
        name = os.path.basename(src)
        if listed:                  # this session has its own list: never pick by date
            out = os.path.join(os.path.dirname(src), piclock_convert.output_name(src))
            if src in listed or out in listed:
                return ""
            return "New in Video Files: %s. Drag it into PicLock to add it" % name
        if not src.lower().endswith(".mp4"):
            return "Newest video is %s: not an MP4, left as it is" % name
        out = piclock_convert.output_name(src)
        if os.path.exists(os.path.join(os.path.dirname(src), out)):
            return "Newest video %s is already converted (%s)" % (name, out)
        st = os.stat(src)
        if self._file_key(src, st) in skip:
            return "%s was cancelled or failed before: use Convert video…" % name
        time.sleep(2)
        now = os.stat(src)
        if not now.st_size or (now.st_size, now.st_mtime) != (st.st_size, st.st_mtime) \
                or piclock_pt.being_written(src):
            self._auto_wait[os.path.normcase(folder)] = src
            return None
        return (src,)

    def _auto_found(self, folder, res):
        if isinstance(res, tuple):
            log("newest video is an MP4, queued for converting: %s" % res[0])
            self._auto_say("")
            self._auto_start(folder, res[0])
            return
        self._auto_busy = False
        if res is None:
            self._auto_say("The newest MP4 is still being copied. It converts when that's done")
        else:
            self._auto_done.add(os.path.normcase(folder))
            self._auto_say(res, 60)

    def _auto_start(self, folder, src, add_to=None):
        """Start the queued MP4 as soon as nothing else is going on.
        add_to: the file to make for a video dropped or added to the list."""
        if add_to and self._add_now != src:         # Cancel all
            self._auto_busy = False
            return
        if self._conv_cancel or self._offering or self._picking or self.loading or self.mtc.snapshot().playing:
            self._update_status = "Waiting to convert %s" % os.path.basename(src)
            self.root.after(1000, self._auto_start, folder, src, add_to)
            return
        self._update_status = ""
        name = os.path.basename(src)

        def done():
            self._auto_busy = False
            if folder:
                self._auto_done.add(os.path.normcase(folder))

        def give_up(why, short):
            done()
            if add_to:
                if self._add_now == src:            # else: Cancel all
                    self._add_fail(src, short)
            else:
                self._auto_say(why)
        ff = piclock_convert.find_ffmpeg()
        if not ff:
            log("startup check: ffmpeg not found, offering to download it")
            self._auto_say("%s needs ffmpeg to convert" % name)
            self._offering = True
            try:
                self._ffmpeg_offer(then=lambda: self._auto_start(folder, src, add_to), lead="%s needs converting. " % name,
                                   fail=lambda: give_up("%s wasn't converted: ffmpeg is missing" % name,
                                                        "ffmpeg is missing"))
            finally:
                self._offering = False
            self._dl_added = self._conv_cancel if add_to else None
            return
        dst = add_to or os.path.join(os.path.dirname(src), piclock_convert.output_name(src))
        session = self._session

        def work():                          # reading a slow or cloud file must not freeze the window
            try:
                info = piclock_convert.probe(ff[1], src)
            except Exception as e:
                log("probe %s: %r" % (src, e))
                self.root.after(0, lambda: give_up("Can't read %s, so it wasn't converted" % name, "can't be read"))
                return
            self.root.after(0, lambda: self._auto_convert(ff[0], src, dst, info, session, bool(add_to), done))
        threading.Thread(target=work, daemon=True).start()

    def _auto_convert(self, ffmpeg, src, dst, info, session, added, done):
        if added and self._add_now != src:          # Cancel all
            done()
            return
        if self._conv_cancel or self._picking:
            self.root.after(1000, self._auto_convert, ffmpeg, src, dst, info, session, added, done)
            return
        done()
        if not added:               # for added videos the failures so far must stay
            self._auto_say("")
        if os.path.exists(dst):
            if added:
                self._add_fail(src, "%s already exists" % os.path.basename(dst))
            return
        # the file's own frame rate (else the nearest standard one) decides the DNxHD format
        rate = info["rate"] or piclock_convert.nearest_rate(info["fps"])
        nominal = piclock_convert.RATE[info["rate"]][3] if info["rate"] and info["timecode"] else None
        # never give a video for the list another video's start
        guess = None if added or self._entries() else self._session_start(session)
        base = info["timecode"] or guess
        try:
            tc = piclock_convert.tc_for_rate(base, rate, nominal) if base else None
        except ValueError:
            tc = None
        self._convert_start(ffmpeg, src, info, {"rate": rate, "tc": tc, "burn": False, "dst": dst, "auto": src,
                                                "added": added, "session": session})

    def _auto_decline(self, src):
        """Cancelled or failed: don't start this file by itself again."""
        try:
            key = self._file_key(src, os.stat(src))
        except OSError:
            return
        declined = self.cfg.setdefault("convert_declined", [])
        declined.append(key)
        del declined[:-200]
        save_settings(self.cfg)

    # ---------------- several videos in one session ----------------
    # A list exists for a session only after videos were added by hand
    # (drag and drop or Add video...). It is kept in PicLock's settings.
    SWITCH_AFTER = 0.4      # s the position must stay in another video (scrubbing)

    def _list_key(self):
        return os.path.normcase(self._session or "")

    def _entries(self):
        return self.cfg.get("video_lists", {}).get(self._list_key(), [])

    def _set_entries(self, entries):
        lists = self.cfg.setdefault("video_lists", {})
        if entries:
            lists[self._list_key()] = entries
        else:
            lists.pop(self._list_key(), None)
        save_settings(self.cfg)
        self._refresh_list()

    def _refresh_list(self):
        entries = self._entries()
        starts = [self.cfg["start_tc_by_file"].get(p) for p in entries]
        sel = self.video_list.curselection()
        chosen = self._pending[sel[0]][0] if sel and sel[0] < len(self._pending) else None
        self.video_list.delete(0, "end")
        self._pending = self._pending_rows()
        for i, (_, text) in enumerate(self._pending):
            self.video_list.insert("end", text)
            if text.startswith("▶"):
                self.video_list.itemconfig(i, bg=C["greenbg"], fg=C["green"])
            else:
                self.video_list.itemconfig(i, fg=C["muted"])
        for i, path in enumerate(entries):
            tc = self.cfg["start_tc_by_file"].get(path) or "no timecode"
            mark = "   (file is missing)" if not os.path.isfile(path) else \
                   "   (same start: click to choose)" if starts[i] and starts.count(starts[i]) > 1 else ""
            self.video_list.insert("end", "%-13s %s%s" % (tc, os.path.basename(path), mark))
            if path == self._current_video and not chosen:
                self.video_list.selection_set(len(self._pending) + i)
        for i, (path, _) in enumerate(self._pending):
            if path == chosen:
                self.video_list.selection_set(i)
                break

    def _pending_rows(self):
        now = self._conv_now or self._add_now
        rows = []
        if now:
            if self._conv_now:
                text = "▶ converting %3d %%  %s" % (self._conv_prog * 100, os.path.basename(now))
            elif self.mtc.snapshot().playing and not now.lower().endswith(".mov"):
                text = "▶ on hold while Pro Tools plays  %s" % os.path.basename(now)
            elif self._conv_cancel and self._conv_cancel is not self._dl_added:
                text = "▶ after the other conversion  %s" % os.path.basename(now)
            else:
                text = "▶ starting…        %s" % os.path.basename(now)
            rows.append((now, text))
        rows += [(p, "  waiting          %s" % os.path.basename(p)) for _, p in self._add_queue]
        return rows

    def _show_pending(self):
        """Keep the rows and the Cancel all button in step with the conversions."""
        rows = self._pending_rows()
        if rows != self._pending:
            look_of = lambda r: [(p, t.startswith("▶")) for p, t in r]
            if look_of(rows) == look_of(self._pending):     # only the current one's text moved
                for i, (old, new) in enumerate(zip(self._pending, rows)):
                    if old != new:
                        selected = self.video_list.selection_includes(i)
                        look = {k: self.video_list.itemcget(i, k) for k in ("bg", "fg")}
                        self.video_list.delete(i)
                        self.video_list.insert(i, new[1])
                        self.video_list.itemconfig(i, **look)
                        if selected:
                            self.video_list.selection_set(i)
                self._pending = rows
            else:
                self._refresh_list()
                self.video_list.yview_moveto(0)
        show = bool(self._add_total)
        if show != bool(self.cancel_all_btn.winfo_manager()):
            if show:
                self.cancel_all_btn.pack(side="left", padx=(6, 0))
            else:
                self.cancel_all_btn.pack_forget()

    def cancel_all(self):
        """Stop the conversion that runs and drop every video still waiting."""
        dropped = [p for _, p in self._add_queue]
        self._add_queue = []
        now = self._conv_now or self._add_now
        if now and not now.lower().endswith(".mov"):
            dropped.append(now)
        self._add_now = None          # a conversion about to start sees this and gives up
        for path in dropped:
            if not path.lower().endswith(".mov"):
                self._auto_decline(path)        # nor at the next start, like a single Cancel
        # never a conversion the user started by hand with Convert video…
        if self._conv_cancel and (self._conv_now or self._conv_cancel is self._dl_added):
            self._conv_cancel.set()
        for path in dropped:
            log("not added: %s (cancel all)" % path)
        self._add_failed, self._add_total = [], 0
        self._update_status = ""
        self._auto_say("Cancelled: %d video%s not added" % (len(dropped), "" if len(dropped) == 1 else "s"))

    def add_video(self, path, file_tc=None):
        """Put a video in this session's list (the loaded one stays in it too).
        file_tc: the start timecode stored in the file, if it has one."""
        entries = list(self._entries())
        if not entries:
            self._held = None                 # a new list follows Pro Tools
        cur = self._current_video
        # the video loaded for this session belongs to the list, wherever it is stored
        if not entries and cur and cur not in self._removed and (
                not self._session or self._last_by_session.get(os.path.normcase(self._session)) == cur):
            entries.append(cur)
            if cur not in self.cfg["start_tc_by_file"]:
                self._start_msg("No timecode: type this video's start, then Enter", error=True)
        path = os.path.normpath(path)
        self._removed.discard(path)
        if path not in entries:
            entries.append(path)
        if file_tc and path not in self.cfg.get("typed_tc", []):
            self.cfg["start_tc_by_file"][path] = file_tc     # over a start saved by an older version
        entries.sort(key=lambda p: (self.cfg["start_tc_by_file"].get(p) or "~", os.path.basename(p).lower()))
        self._set_entries(entries)
        log("added to the video list: %s (start %s)" % (path, self.cfg["start_tc_by_file"].get(path)))
        if path not in self.cfg["start_tc_by_file"]:
            self._auto_say("%s has no timecode: click it, then type its start under Video starts at TC"
                           % os.path.basename(path))

    def add_videos_dialog(self):
        for path in self._pick(filedialog.askopenfilenames, title="Add videos", filetypes=self.VIDEO_TYPES):
            self._add_count()
            self._add_queue.append((self._session, os.path.normpath(path)))
        self._add_next()

    def _on_drop(self, event):
        for path in self.root.tk.splitlist(event.data):
            path = os.path.normpath(path)
            self._add_count()
            if os.path.isfile(path) and path.lower().endswith(piclock_pt.VIDEO_EXT):
                self._add_queue.append((self._session, path))
            else:
                self._add_fail(path, "isn't a video")
        self.root.after(50, self._add_next)    # let Explorer finish the drop first
        return event.action

    def _converted_path(self, src):
        """(where to convert src to, True if that file is already there and up to date)."""
        folder = os.path.dirname(src)
        made = self.cfg.get("converted_from", {})
        key = self._file_key(src, os.stat(src))
        videos = os.path.join(self._session, "Video Files") if self._session else ""
        if os.path.isdir(videos) and not os.path.normcase(src).startswith(os.path.normcase(videos) + os.sep):
            folder = videos
        stem = os.path.splitext(piclock_convert.output_name(src))[0]
        dst, n = os.path.join(folder, stem + ".mov"), 1
        while os.path.exists(dst):
            # ours for this very file; a name match only counts next to the MP4 itself
            if made.get(dst) == key or (dst not in made and os.path.dirname(src) == folder
                                        and os.path.getmtime(dst) >= os.path.getmtime(src)):
                return dst, True
            n += 1                                   # another episode or export: keep it
            dst = os.path.join(folder, "%s %d.mov" % (stem, n))
        return dst, False

    def _add_count(self):
        if not self._add_total:         # a new batch: the last one's report is old news
            self._add_failed = []
            self._auto_say("")
        self._add_total += 1

    def _add_fail(self, path, why):
        log("not added: %s (%s)" % (path, why))
        self._add_failed.append("%s (%s)" % (os.path.basename(path), why))

    def _add_report(self):
        """The batch is done: say what didn't make it, and leave that on screen."""
        failed, total = self._add_failed, self._add_total
        self._add_failed, self._add_total = [], 0
        if failed:
            more = " and %d more, see log.txt" % (len(failed) - 3) if len(failed) > 3 else ""
            self._auto_say("%d of %d not added: %s%s" % (len(failed), total, ", ".join(failed[:3]), more))

    def _add_later(self):
        if not self._add_waiting:
            self._add_waiting = True
            self.root.after(1000, self._add_retry)

    def _add_next(self):
        """Add the waiting videos one by one; all but .mov files are converted first."""
        while self._add_queue or self._add_total:
            if self._auto_busy or self._conv_cancel or self._offering or self._picking:
                self._add_later()
                return
            self._add_now = None
            if not self._add_queue:
                self._add_report()
                return
            # a file still being copied or exported would come out cut short: the others go first
            ready = next((i for i, (_, p) in enumerate(self._add_queue) if not piclock_pt.being_written(p)), None)
            if ready is None:
                self._auto_say("Waiting: %s is still being copied" % os.path.basename(self._add_queue[0][1]))
                self._add_later()
                return
            if self._auto_msg.startswith("Waiting:"):
                self._auto_say("")
            session, src = self._add_queue.pop(ready)
            self._add_now = src
            if session != self._session:
                self._add_fail(src, "another session was opened")
                continue
            if not os.path.isfile(src):
                self._add_fail(src, "is missing")
                continue
            self._chose = True
            self._auto_busy = True
            if not src.lower().endswith(".mov"):     # a .mov is added as it is
                try:
                    dst, done = self._converted_path(src)
                except OSError as e:
                    log("add %s: %r" % (src, e))
                    self._add_fail(src, "can't be read")
                    self._auto_busy = False
                    continue
                if not done:
                    self._auto_start(None, src, dst)
                    continue
                src = dst
            self._read_and_add(session, src)
            return

    def _read_and_add(self, session, path):
        """Add to the list; the file is read in the background (cloud and network folders are slow)."""
        self._auto_busy = True

        def work():
            tc = piclock_convert.read_mov_timecode(path)

            def done():
                self._auto_busy = False
                if session == self._session:
                    self.add_video(path, tc)
                self._add_next()
            self.root.after(0, done)
        threading.Thread(target=work, daemon=True).start()

    def _add_retry(self):
        self._add_waiting = False
        self._add_next()

    def remove_video(self):
        sel = self.video_list.curselection()
        if sel and sel[0] < len(self._pending):     # not in the list yet: stop it from waiting
            path, text = self._pending[sel[0]]
            # by row: the same file dropped twice has a waiting twin of the current one
            waiting = self._add_queue if text.startswith("▶") else [q for q in self._add_queue if q[1] != path]
            if len(waiting) < len(self._add_queue):
                self._add_total -= len(self._add_queue) - len(waiting)
                self._add_queue = waiting
                if self._auto_msg.startswith("Waiting:"):   # _add_next says it again if still true
                    self._auto_say("")
                log("not added: %s (removed while waiting)" % path)
            elif path == self._conv_now:            # the one being converted: same as Cancel
                self._conv_cancel.set()
            elif path == self._add_now:             # not started yet
                self._add_now = None
                self._add_total -= 1
                if self._update_status.startswith("Waiting to convert"):
                    self._update_status = ""
                log("not added: %s (removed before it started)" % path)
        elif sel:
            entries = list(self._entries())
            path = entries.pop(sel[0] - len(self._pending))
            self._removed.add(path)          # the file itself is not touched
            if path == self._current_video:
                self._held = None
            self._set_entries(entries)

    def _pick_entry(self, event=None):
        """Show the clicked video until the timecode moves to another one."""
        sel = self.video_list.curselection()
        if not sel or self.loading or sel[0] < len(self._pending):
            return
        path = self._entries()[sel[0] - len(self._pending)]
        if not os.path.isfile(path):
            self._auto_say("%s is missing" % os.path.basename(path), 30)
            return
        self._hold()
        if self._held[0] not in (None, path):
            self._auto_say("Showing %s until the timecode moves to another video" % os.path.basename(path), 8)
        if self.video_win.state() == "withdrawn":
            self.apply_video_placement(restore=True)
        if path != self._current_video:
            self.load_video(path)

    def _hold(self):
        """A video was opened by hand: it stays while the timecode stays where it is."""
        entries = self._entries()
        self._held = (self._tc_video(entries, self._starts(entries)),)
        self._want = None
        self._chose = True

    def _starts(self, entries):
        """Start of each listed video in seconds, None = unknown or unusable."""
        starts = []
        for path in entries:
            try:
                tc = self.cfg["start_tc_by_file"].get(path)
                skip = path in self._bad or path in self._gone
                starts.append(parse_tc(tc, self.engine.rate) if tc and not skip else None)
            except ValueError:
                starts.append(None)
        return starts

    def _tc_video(self, entries, starts, current=None):
        """The listed video that covers Pro Tools' position, or None."""
        i = pick_video(self.engine.session_position(), starts, current)
        return entries[i] if i is not None else None

    def _follow(self):
        """Load the video that covers Pro Tools' position."""
        entries = self._entries()
        if not entries or self.loading or self._offering:
            return
        starts = self._starts(entries)
        current = entries.index(self._current_video) if self._current_video in entries else None
        if current is not None and not self.cfg["start_tc_by_file"].get(self._current_video):
            self._want = None       # where this one starts isn't known, so nothing can take its place yet
            return
        if self._held:
            if self._tc_video(entries, starts) == self._held[0]:
                self._want = None
                return
            self._held = None
        want = self._tc_video(entries, starts, current)
        if want is None or want == self._current_video:
            self._want = None
        elif not self._want or self._want[0] != want:
            self._want = (want, time.time())
        # the wait is for scrubbing: while playing, switch at once
        elif self.mtc.snapshot().playing or time.time() - self._want[1] >= self.SWITCH_AFTER:
            self._want = None
            if os.path.isfile(want):
                log("timecode is in %s: switching" % os.path.basename(want))
                self.load_video(want)
            else:
                self._gone.add(want)
                self._auto_say("%s is missing" % os.path.basename(want), 30)
                self._refresh_list()

    def _open_session(self, session, r):
        """A Pro Tools session PicLock just found: open its video, this once."""
        self._session, self._want = session, None
        self._chose = False
        self._held = None
        self._refresh_list()
        entries = [p for p in self._entries() if os.path.isfile(p)]
        key = os.path.normcase(session)
        last = self._last_by_session.get(key)
        if entries:
            path = self.cfg.get("last_video") if self.cfg.get("last_video") in entries else entries[0]
        else:
            path = last if last and os.path.isfile(last) else r and r["video"]
        if not path:
            return
        # an MP4 still being copied, or about to be converted, is loaded once that's done
        if not entries and piclock_pt.being_written(path):
            self._postponed = (session, path)
            return
        if not entries and path.lower().endswith(".mp4") and not os.path.exists(
                os.path.join(os.path.dirname(path), piclock_convert.output_name(path))):
            try:
                if self._file_key(path, os.stat(path)) not in self.cfg.get("convert_declined", []):
                    self._postponed = (session, path)
                    return
            except OSError:
                return
        log("Pro Tools session %s -> %s" % (session, path))
        if not (self._current_video and os.path.normcase(self._current_video) == os.path.normcase(path)):
            self.load_video(path, from_pt=os.path.basename(session.rstrip("\\/")))

    def _load_postponed(self):
        """The session's video was held back for the startup check or a copy. If that
        ended without loading a video, load it now, once."""
        if not self._postponed:
            return
        session, path = self._postponed
        if session != self._session or self._chose or self._entries():
            self._postponed = None
            return
        if (self._auto_busy or self._conv_cancel or self._offering or self.loading
                or self.mtc.snapshot().playing or time.time() - self._postponed_t < 1.0):
            return
        self._postponed_t = time.time()
        videos = os.path.join(session, "Video Files")
        if os.path.isdir(videos) and os.path.normcase(videos) not in self._auto_done:
            return
        if not os.path.isfile(path):
            self._postponed = None
        elif not piclock_pt.being_written(path):
            self._postponed = None
            log("no converted video: loading %s" % path)
            self.load_video(path, from_pt=os.path.basename(session.rstrip("\\/")))

    # ---------------- convert ----------------
    VIDEO_TYPES = [("Video", "*.mov *.mp4 *.mxf *.avi *.mkv *.m4v *.mpg *.mts *.webm *.wmv"), ("All files", "*.*")]

    def convert_video(self):
        self._picking = not self._conv_cancel
        try:
            self._convert_video()
        finally:
            self._picking = False

    def _convert_video(self):
        if self._conv_cancel:                      # button reads "Cancel" while converting
            running = self._conv_cancel      # it may finish while the question is open
            if self._dialog("Stop converting?", buttons=(("Keep going", False, True), ("Stop", True, False))):
                running.set()
            return
        ff = piclock_convert.find_ffmpeg()
        if not ff:
            self._ffmpeg_offer()
            return
        src = self._pick(filedialog.askopenfilename, title="Convert video for Pro Tools",
                             filetypes=self.VIDEO_TYPES)
        if not src:
            return
        src = os.path.normpath(src)
        self.root.config(cursor="watch")
        self.root.update()
        try:
            info = piclock_convert.probe(ff[1], src)
        except Exception as e:
            log("probe: %r" % e)
            self._dialog("Can't read this video", note=str(e), warn=True)
            return
        finally:
            self.root.config(cursor="")
        opts = self._convert_dialog(src, info)
        if opts:
            self._convert_start(ff[0], src, info, opts)

    def _convert_folder(self, src):
        if os.environ.get("PICLOCK_CONVERT_DIR"):          # for testing
            return os.environ["PICLOCK_CONVERT_DIR"]
        r = self._pt_last
        if r and r.get("session") and os.path.isdir(r["session"]):
            return os.path.join(r["session"], "Video Files")
        return os.path.dirname(src)

    def _convert_dialog(self, src, info):
        """The pop-up: frame rate, timecode stamp, where to save. Returns options or None."""
        pc = piclock_convert
        st = self._conv_state
        orig = info["rate"]
        src_nom = pc.RATE[orig][3] if orig else None
        rate_var = tk.StringVar(value=orig or pc.nearest_rate(info["fps"]))
        has_tc = bool(info["timecode"])

        def tc_at(rate):
            base = info["timecode"] or self.start_var.get().strip() or "01:00:00:00"
            try:
                return pc.tc_for_rate(base, rate, src_nom if has_tc else None)
            except ValueError:
                return base
        stamp_var = tk.BooleanVar(value=st.get("stamp", True))
        burn_var = tk.BooleanVar(value=st.get("burn", False))
        tc_var = tk.StringVar(value=tc_at(rate_var.get()))
        folder = {"v": self._convert_folder(src)}
        edited = {"v": False}
        widgets = {}

        def body(col):
            dim = "%s×%s" % (info["width"], info["height"])
            fps = ("%.3f" % info["fps"]).rstrip("0").rstrip(".") if info["fps"] else "?"
            L = int(info["duration"])
            line = "%s  ·  %s fps  ·  %d:%02d:%02d  ·  %s" % (
                dim, fps, L // 3600, L // 60 % 60, L % 60,
                "timecode %s" % info["timecode"] if has_tc else "no timecode")
            tk.Label(col, text=os.path.basename(src), bg=C["card"], fg=C["text"], font=(UI, 10)).pack(anchor="w", pady=(6, 0))
            tk.Label(col, text=line, bg=C["card"], fg=C["text2"], font=(UI, 9)).pack(anchor="w")

            def section(text):
                tk.Label(col, text=text, bg=C["card"], fg=C["muted"], font=(UI, 8, "bold")).pack(anchor="w", pady=(14, 2))

            section("FRAME RATE")
            g = tk.Frame(col, bg=C["card"])
            g.pack(anchor="w", fill="x")
            keep = "Keep original (%s fps)" % orig if orig else "Keep original (%s fps isn't standard)" % fps
            rb = ttk.Radiobutton(g, text=keep, value=orig or "-", variable=rate_var, style="Card.TRadiobutton")
            rb.grid(row=0, column=0, columnspan=4, sticky="w")
            if not orig:
                rb.state(["disabled"])
            others = [r[0] for r in pc.RATES if r[0] != orig]
            for i, name in enumerate(others):
                ttk.Radiobutton(g, text="%s fps" % name, value=name, variable=rate_var,
                                style="Card.TRadiobutton").grid(row=1 + i // 4, column=i % 4, sticky="w", padx=(0, 18))
            widgets["fmt"] = tk.Label(col, text="", bg=C["card"], fg=C["text2"], font=(UI, 9))
            widgets["fmt"].pack(anchor="w", pady=(4, 0))

            section("TIMECODE")
            row = tk.Frame(col, bg=C["card"])
            row.pack(anchor="w", fill="x")
            ttk.Checkbutton(row, text="Stamp timecode", variable=stamp_var, style="Card.TCheckbutton",
                            command=refresh).pack(side="left")
            e = ttk.Entry(row, textvariable=tc_var, width=13, font=(MONO, 11))
            e.pack(side="left", padx=(10, 0))
            e.bind("<Key>", lambda ev: edited.__setitem__("v", True))
            widgets["tc"] = e
            widgets["burn"] = ttk.Checkbutton(row, text="Burn into picture", variable=burn_var,
                                              style="Card.TCheckbutton")
            widgets["burn"].pack(side="left", padx=(16, 0))
            widgets["tcnote"] = tk.Label(col, text="", bg=C["card"], fg=C["text2"], font=(UI, 9), justify="left")
            widgets["tcnote"].pack(anchor="w", pady=(4, 0))

            section("SAVE TO")
            row = tk.Frame(col, bg=C["card"])
            row.pack(anchor="w", fill="x")
            widgets["dst"] = tk.Label(row, text="", bg=C["card"], fg=C["text"], font=(UI, 9),
                                      justify="left", wraplength=400)
            widgets["dst"].pack(side="left")

            def change():
                d = self._pick(filedialog.askdirectory, parent=col, initialdir=folder["v"] if os.path.isdir(folder["v"])
                                            else os.path.dirname(src), title="Save converted video to")
                if d:
                    folder["v"] = os.path.normpath(d)
                    refresh()
            ttk.Button(row, text="Change…", command=change).pack(side="right", padx=(12, 0))
            widgets["err"] = tk.Label(col, text="", bg=C["card"], fg=C["red"], font=(UI, 9))
            widgets["err"].pack(anchor="w", pady=(8, 0))
            rate_var.trace_add("write", lambda *_: (None if edited["v"] else tc_var.set(tc_at(rate_var.get())),
                                                    refresh()))
            if st.get("error"):
                widgets["err"].config(text=st.pop("error"))
            refresh()

        def refresh():
            r = pc.RATE.get(rate_var.get())
            if r:
                widgets["fmt"].config(text="→ 1920×1080  ·  DNxHD %d  ·  PCM 48 kHz%s" % (
                    r[4], "" if r[4] == 36 else "   (DNxHD 36 only exists at 23.976 / 24 / 25)"))
            on = stamp_var.get()
            widgets["tc"].state(["!disabled"] if on else ["disabled"])
            widgets["burn"].state(["!disabled"] if on else ["disabled"])
            widgets["tcnote"].config(text=("From the video file" if has_tc else
                                           "The video has no timecode: this is PicLock's current start TC")
                                     if on else "The new file will have no timecode")
            widgets["dst"].config(text=os.path.join(folder["v"], pc.output_name(src)))

        while True:
            v = self._dialog("Convert for Pro Tools", body=body,
                             buttons=(("Cancel", None, False), ("Convert", True, True)))
            if not v:
                return None
            rate = rate_var.get()
            st["stamp"], st["burn"] = stamp_var.get(), burn_var.get()
            tc = None
            if stamp_var.get():
                try:
                    tc = pc.tc_for_rate(tc_var.get(), rate)
                except ValueError as e:
                    st["error"] = "Timecode: %s" % e
                    continue
            dst = os.path.join(folder["v"], pc.output_name(src))
            if os.path.normcase(dst) == os.path.normcase(src):
                st["error"] = "That would overwrite the original: choose another folder."
                continue
            if self._current_video and os.path.normcase(dst) == os.path.normcase(self._current_video):
                st["error"] = "That file is open in PicLock right now: choose another folder."
                continue
            if os.path.exists(dst) and not self._dialog(
                    "Replace %s?" % os.path.basename(dst), note="A file with this name is already there.",
                    buttons=(("Cancel", False, False), ("Replace", True, True)), warn=True):
                continue
            return {"rate": rate, "tc": tc, "burn": bool(tc) and burn_var.get(), "dst": dst}

    def _convert_start(self, ffmpeg, src, info, o):
        try:
            os.makedirs(os.path.dirname(o["dst"]), exist_ok=True)
        except OSError as e:
            if o.get("added"):
                self._add_fail(o["auto"], "can't save the converted copy")
            self._dialog("Can't save there", note=str(e), warn=True)
            return
        self._conv_cancel = threading.Event()
        self._conv_prog = 0.0
        self._conv_result = None
        self._conv_t0 = time.time()
        self.conv_btn.config(text="Cancel  0 %")
        self._conv_now = o.get("auto")
        log("convert %s -> %s (%s fps, tc %s, burn %s)" % (src, o["dst"], o["rate"], o["tc"], o["burn"]))

        def work():
            try:
                err = piclock_convert.convert(ffmpeg, src, o["dst"], info, o["rate"], o["tc"], o["burn"],
                                              progress=lambda f: setattr(self, "_conv_prog", f),
                                              cancel=self._conv_cancel, log=log)
            except Exception as e:
                log(traceback.format_exc())
                err = str(e)
            self._conv_result = ("done", err)
        threading.Thread(target=work, daemon=True).start()
        self._convert_poll(o)

    def _convert_poll(self, o):
        if self._conv_result is None:
            self.conv_btn.config(text="Cancel  %d %%" % (self._conv_prog * 100))
            if o.get("auto"):
                n = self._add_total - len(self._add_queue)
                self._update_status = "Converting %s%s to DNxHD %d, %s fps…  %d %%" % (
                    "%d of %d: " % (n, self._add_total) if o["added"] and self._add_total > 1 else "",
                    os.path.basename(o["auto"]), piclock_convert.RATE[o["rate"]][4], o["rate"],
                    self._conv_prog * 100)
            self.root.after(250, lambda: self._convert_poll(o))
            return
        err = self._conv_result[1]
        self._conv_cancel = None
        self._conv_now = None
        stopped_all = bool(o.get("added")) and self._add_now != o["auto"]
        if o.get("auto"):
            self._update_status = ""
            if err:
                self._auto_decline(o["auto"])
                if stopped_all:
                    pass                    # cancel_all already said so
                elif o["added"]:
                    self._add_fail(o["auto"], "cancelled" if err == "cancelled" else "conversion failed: %s" % err)
                else:
                    self._auto_say("%s wasn't converted: %s" % (os.path.basename(o["auto"]), err))
        self.conv_btn.config(text="Convert video…")
        if o.get("auto"):
            self.root.after(100, self._add_next)
        if err == "cancelled":
            log("convert cancelled")
            return
        if err:
            if not o.get("auto"):              # automatic: the bottom line says why, no pop-up
                self._dialog("The conversion didn't work", note=err, warn=True)
            return
        took = int(time.time() - self._conv_t0)
        log("converted in %ds" % took)
        dst = os.path.normpath(o["dst"])
        if o["tc"]:
            self.cfg["start_tc_by_file"][dst] = o["tc"]
        if o.get("auto"):
            try:
                made = self.cfg.setdefault("converted_from", {})
                made[dst] = self._file_key(o["auto"], os.stat(o["auto"]))
            except OSError:
                pass
            save_settings(self.cfg)
            if o["added"]:
                if o["session"] == self._session:
                    self._read_and_add(o["session"], dst)
            else:
                self._auto_load(dst, took)
            return
        if o["tc"]:
            self.start_var.set(o["tc"])
        if self.video_win.state() == "withdrawn":
            self.apply_video_placement(restore=True)
        self._hold()
        self.load_video(dst)
        self._update_status = "Converted in %d:%02d" % (took // 60, took % 60)
        self.root.after(8000, lambda: setattr(self, "_update_status", ""))

    def _auto_load(self, dst, took):
        """Open an automatically converted video, but never while Pro Tools is playing."""
        if self.loading or self._offering or self.mtc.snapshot().playing:
            self._update_status = "Converted. It opens when Pro Tools stops"
            self.root.after(1000, self._auto_load, dst, took)
            return
        tc = self.cfg["start_tc_by_file"].get(dst)
        self._update_status = "Converted in %d:%02d%s" % (took // 60, took % 60,
                                                          ", starts at %s" % tc if tc else "")
        self.root.after(15000, lambda: setattr(self, "_update_status", ""))
        r = self._pt_last
        if r and not os.path.normcase(dst).startswith(os.path.normcase(os.path.join(r["session"], "Video Files")) + os.sep):
            return                            # another session was opened meanwhile: keep its video
        if self._entries():
            self._read_and_add(self._session, dst)    # videos were added meanwhile: the timecode decides
            return
        if self._chose:
            self._update_status = "Converted %s. Your chosen video stays open" % os.path.basename(dst)
            return
        self.load_video(dst)

    def _ffmpeg_offer(self, then=None, fail=None, lead=""):
        fail = fail or (lambda: None)
        self.root.config(cursor="watch")
        self.root.update()
        try:
            info = piclock_convert.ffmpeg_download_info()
        except Exception as e:
            log("ffmpeg info: %r" % e)
            info = None
        finally:
            self.root.config(cursor="")
        if not info:
            self._dialog("Converting needs ffmpeg", warn=True,
                         note="PicLock couldn't reach GitHub to download it. Check the internet "
                              "connection, or install Shutter Encoder (PicLock uses its ffmpeg).")
            fail()
            return
        if not self._dialog("Converting needs ffmpeg",
                            front=bool(lead),
                            note=lead + "ffmpeg is the free video engine Shutter Encoder also uses. PicLock can "
                                 "download it now (%d MB, from github.com/FFmpeg-Builds/FFmpeg-Builds) and keeps it "
                                 "for next time." % (info["size"] // 1048576),
                            buttons=(("Cancel", False, False), ("Download", True, True))):
            fail()
            return
        self._conv_cancel = threading.Event()
        self._conv_prog = 0.0
        self._conv_result = None

        def work():
            try:
                ok = piclock_convert.download_ffmpeg(info, lambda f: setattr(self, "_conv_prog", f),
                                                     self._conv_cancel)
                err = None if ok else "ffmpeg didn't unpack"
            except Exception as e:
                log("ffmpeg download: %r" % e)
                err = str(e)
            self._conv_result = ("dl", err)
        threading.Thread(target=work, daemon=True).start()

        def poll():
            if self._conv_result is None:
                self.conv_btn.config(text="Cancel  %d %%" % (self._conv_prog * 100))
                self._update_status = "Downloading ffmpeg…  %d %%" % (self._conv_prog * 100)
                self.root.after(250, poll)
                return
            err = self._conv_result[1]
            self._conv_cancel = None
            self._update_status = ""
            self.conv_btn.config(text="Convert video…")
            if err and err != "cancelled":
                self._dialog("ffmpeg didn't download", note=err, warn=True)
            if err:
                fail()
            else:
                log("ffmpeg downloaded")
                (then or self.convert_video)()
        poll()

    def choose_video(self):
        path = self._pick(
            filedialog.askopenfilename, title="Open video",
            filetypes=[("Video", "*.mov *.mp4 *.mxf *.avi *.mkv *.m4v *.mpg *.mts *.webm"), ("All files", "*.*")])
        if path:
            if self.video_win.state() == "withdrawn":
                self.apply_video_placement(restore=True)
            self._hold()
            self.load_video(path)

    def load_video(self, path, from_pt=None):
        if self.loading or not (self.vlc or self.own):
            return
        self._load_from_pt = from_pt
        self.loading = True
        self.open_btn.state(["disabled"])
        use_own = bool(self.own)         # it takes DNxHD; anything else goes to VLC
        self.file_label.config(text="Loading %s …" % os.path.basename(path))
        self.vinfo.config(text="")
        path = os.path.normpath(path)
        self._tried = path
        tc = self.cfg["start_tc_by_file"].get(path)
        if tc:
            self.start_var.set(tc)
        self._embedded_tc = None

        def work():
            err = None
            if not tc:      # no start TC chosen for this file yet: use the file's own
                self._embedded_tc = piclock_convert.read_mov_timecode(path)
            try:
                with self.engine.lock:
                    start = tc or self._embedded_tc
                    if not self.engine.wait_recover():
                        raise RuntimeError("Video player hangs: restart PicLock")
                    if start:       # the new video never runs on the old one's start
                        self.engine.start_tc_text = start
                    self._open_in_player(path, use_own)
                self.engine.wake()
            except Exception as e:
                log(traceback.format_exc())
                err = str(e)
            self.root.after(0, lambda: self._loaded(path, err))

        threading.Thread(target=work, daemon=True).start()

    def _open_in_player(self, path, use_own):
        """Load it into the own player if wanted and possible, else into VLC. Only
        one of them holds the file. Called with the engine's lock held."""
        if self.still:
            self.still.open(None)
        why = "own player not available" if IS_WIN and not self.own else ""
        player = None
        if use_own:
            if self.vlc and self.vlc.is_loaded():
                self.vlc.unload()
            try:
                sys.setswitchinterval(0.0005)   # or other work in PicLock makes it stutter
                self.own.load(path)
                player = self.own
            except Exception as e:
                log("own player cannot open it:\n" + traceback.format_exc())
                why = "not DNxHD" if "not DNxHD" in str(e) else "own player can't read it"
        if player is None:
            sys.setswitchinterval(0.005)
            if self.own:
                self.own.unload()
            if not self.vlc:
                raise RuntimeError(self._vlc_error or "VLC is not available")
            self.vlc.load(path)
            player = self.vlc
        self.player = self.engine.player = player
        self.engine.still = self.still if player is self.vlc else None
        self.engine.reset()
        if self.engine.still:       # it says in the log why, if it can't
            self.engine.still.open(path)
        self._player_note = "own player" if player is self.own else \
            "VLC plays this file: %s" % why if why else "VLC"
        log("player: %s for %s" % (self._player_note, os.path.basename(path)))

    def _loaded(self, path, err):
        self.loading = False
        self.open_btn.state(["!disabled"])
        if err:
            self.file_label.config(text="(none)")
            self.vinfo.config(text=err.split("\n")[0].rstrip(":"))    # stays after the box is closed
            self._bad.add(path)
            self._current_video = None
            self._error(err)
            return
        self._current_video = path
        self._postponed = None
        self.file_label.config(text=os.path.basename(path))
        fps = normalize_fps(self.player.fps())
        L = self.player.length()
        info = "%s fps  ·  %d:%02d" % (("%.3f" % fps).rstrip("0").rstrip("."), L // 60, L % 60)
        if self._load_from_pt:
            info += "  ·  from Pro Tools session %s" % self._load_from_pt
        self.vinfo.config(text=info + "  ·  " + self._player_note)
        self.cfg["last_video"] = path
        if self._session:
            self._last_by_session[os.path.normcase(self._session)] = path
        emb = self._embedded_tc
        if emb and path not in self.cfg["start_tc_by_file"]:
            log("start TC from the video file: %s" % emb)
            self.start_var.set(emb)
        known = path in self.cfg["start_tc_by_file"] or emb
        unknown = path in self._entries() and not known
        if unknown:
            self._start_msg("No timecode: type this video's start, then Enter", error=True)
        else:
            if not known and self._session:       # not the start left over from another session
                self.start_var.set(self._session_start(self._session))
            self.apply_start_tc(typed=False, remember=bool(known))
        if emb and self.start_var.get() == emb:
            self._start_msg("Read from the video file")
        save_settings(self.cfg)
        self._refresh_list()

    def _start_msg(self, text, error=False):
        self.start_err.config(text=text, style="Error.Card.TLabel" if error else "Muted.Card.TLabel")

    def _session_start(self, session):
        """The start last used in this session."""
        return self.cfg.get("start_by_session", {}).get(os.path.normcase(session or ""), "01:00:00:00")

    def apply_start_tc(self, typed=True, remember=True):
        txt = self.start_var.get().strip()
        try:
            parse_tc(txt, self.engine.rate)
        except ValueError as e:
            try:   # rate may not be detected yet - accept anything valid at 30
                parse_tc(txt, TCRate("30"))
            except ValueError:
                self._start_msg(str(e), error=True)
                return
        self._start_msg("Enter to apply")
        if txt != self.engine.start_tc_text:
            log("start TC: %s -> %s" % (self.engine.start_tc_text, txt))
        self.engine.start_tc_text = txt
        self.engine.wake()
        self.cfg["start_tc_default"] = txt
        if remember and self.player and self.player.is_loaded() and getattr(self.player, "path", None):
            self.cfg["start_tc_by_file"][self.player.path] = txt
            if typed and self.player.path not in self.cfg.setdefault("typed_tc", []):
                self.cfg["typed_tc"].append(self.player.path)
            if self._session:
                self.cfg.setdefault("start_by_session", {})[os.path.normcase(self._session)] = txt
            if hasattr(self, "video_list"):
                self._refresh_list()
        save_settings(self.cfg)

    def apply_follow_rx(self):
        on = self.follow_rx_var.get()
        log("follow iZotope RX: %s" % ("on" if on else "off"))
        self.rx.set_enabled(on)
        self.engine.wake()
        self.cfg["follow_rx"] = on
        save_settings(self.cfg)

    def apply_rx_offset(self):
        try:
            ms = float(self.rx_offset_var.get().replace(",", "."))
        except ValueError:
            return
        self.rx.offset_ms = ms
        self.engine.wake()
        self.cfg["rx_offset_ms"] = ms
        save_settings(self.cfg)

    def start_from_mtc(self):
        # Pro Tools' own position, also while the picture follows RX
        pos = self.pt.snapshot().position(self.engine.rate)
        if pos is None:
            self._dialog("No timecode received yet",
                         note="Park Pro Tools on the first frame of the video (press play and stop "
                              "once so timecode is sent), then click this again.")
            return
        new = self.engine.rate.seconds_to_tc_string(pos)
        cur = self.engine.start_tc_text
        if new == cur:
            return

        def body(col):
            g = tk.Frame(col, bg=C["card"])
            g.pack(anchor="w", pady=(10, 0))
            for r, (k, v, fg) in enumerate((("Current", cur, C["text"]), ("New", new, C["amber"]))):
                tk.Label(g, text=k, bg=C["card"], fg=C["muted"], font=(MONO, 10)).grid(
                    row=r, column=0, sticky="w", padx=(0, 16))
                tk.Label(g, text=v, bg=C["card"], fg=fg, font=(MONO, 10)).grid(row=r, column=1, sticky="w")
            tk.Label(g, text="(Pro Tools now)", bg=C["card"], fg=C["muted"], font=(UI, 9)).grid(
                row=1, column=2, sticky="w", padx=(8, 0))

        ok = self._dialog("Change where the video starts?", body=body, warn=True,
                          note="Only do this if Pro Tools is parked on the first frame of the video.",
                          buttons=(("Change start TC", True, False), ("Keep current", False, True)))
        if not ok:
            return
        self.start_var.set(new)
        self.apply_start_tc()

    def revert_start_tc(self):
        """Throw away an edit that wasn't confirmed with Enter."""
        cur = self.engine.start_tc_text
        if self.start_var.get().strip() != cur:
            self.start_var.set(cur)
            self._start_msg("Not applied – type it and press Enter", error=True)

    def apply_rate(self):
        self.engine.rate_setting = self.rate_var.get()
        self.engine.wake()
        self.cfg["rate"] = self.rate_var.get()
        save_settings(self.cfg)

    def set_offset(self, ms):
        self.offset_var.set("%g" % round(ms, 2))
        self.apply_offset()

    def apply_offset(self):
        try:
            ms = float(self.offset_var.get().replace(",", "."))
        except ValueError:
            return
        self.engine.offset_ms = ms
        self.engine.wake()
        self.cfg["offset_ms"] = ms
        save_settings(self.cfg)

    def nudge(self, frames):
        fps = normalize_fps(self.player.fps()) if self.player.is_loaded() else self.engine.rate.fps
        try:
            cur = float(self.offset_var.get().replace(",", "."))
        except ValueError:
            cur = 0.0
        self.set_offset(cur + frames * 1000.0 / (fps or 25.0))

    # ---------------- periodic UI update ----------------
    def _show(self, widget, **kw):
        """widget.config(**kw), but only when something changed: redrawing a
        label 20 times a second with the same text costs CPU for nothing."""
        key = id(widget)
        if self._shown.get(key) != kw:
            self._shown[key] = kw
            widget.config(**kw)

    def _show_pill(self, lbl, text, key):
        k = ("pill", id(lbl))
        if self._shown.get(k) != (text, key):
            self._shown[k] = (text, key)
            set_pill(lbl, text, key)

    def _tick(self):
        if not hasattr(self, "_shown"):
            self._shown = {}
        self.root.after(50, self._tick)
        self._follow()
        self._load_postponed()
        self._show_pending()
        st = self.engine.status
        receiving = st.get("receiving")
        self._mtc_seen = self._mtc_seen or bool(receiving)
        led = "● MTC %s" % st.get("mtc_type", "") if receiving else "● no MTC"
        self._show(self.mtc_led, text=led, fg=C["green"] if receiving else C["muted"])
        tc = st.get("session_tc", "--:--:--:--")
        state = st.get("state", "")
        lock = st.get("lock", "")
        show_lock = bool(lock) and state in ("PLAY", "STOP")

        self._show(self.big_tc, text=tc)
        self._show_pill(self.state_pill, state or "—", state)
        if show_lock:
            self._show_pill(self.lock_pill, "● " + lock, lock)
            if not self._lock_shown:
                self.lock_pill.pack(side="left", padx=(8, 0))
                self._lock_shown = True
        elif self._lock_shown:
            self.lock_pill.pack_forget()
            self._lock_shown = False
        self._show(self.rate_info, text="using %s fps" % st.get("rate", "-"))

        err = st.get("err_frames")
        err_txt = "%+.1f fr" % err if err is not None else "–"
        try:
            off = float(self.offset_var.get())
        except ValueError:
            off = 0.0
        self._show(self.stats, text="Sync %s  ·  Speed %.3f×" % (err_txt, st.get("speed", 1.0)))
        name = os.path.basename(getattr(self.player, "path", "") or "")
        rx_note = self.mtc.status()
        if self.mtc.from_rx:
            name = "%s   |   %s" % (rx_note, name)
            off = self.rx.offset_ms
        self._show(self.sb_tc, text=tc)
        sb_key = lock if show_lock else state
        self._show_pill(self.sb_state, "● " + (sb_key or "—"), sb_key)
        self._show(self.sb_info, text="%s   |   %s   |   %s fps   |   offset %+g ms   |   sync %s" %
                                 (name, self._player_note or "VLC", st.get("rate", "-"), off, err_txt))
        loops = self._loop_text()
        stuck = ""
        if st.get("stuck"):
            stuck = loops = "Video player hangs: restart PicLock" if st.get("hang") else \
                "Picture stuck: press Play in Pro Tools"
        if st.get("problem"):
            stuck = loops = st["problem"]
        self._wrap_footer()     # the link's own text changes its width
        self._show(self.detail, text=stuck or self._update_status or
                   "   ·   ".join(t for t in (rx_note, loops, self._auto_msg) if t) or
                   "Seek lead %.0f ms   %s" % (st.get("seek_lead_ms", 0), st.get("detail", "")))

    def quit(self):
        if self._conv_cancel:
            self._conv_cancel.set()      # stops ffmpeg and removes the unfinished file
        try:
            self.cfg["window_geom"] = self.root.geometry()
            self._remember_video_geom()
            save_settings(self.cfg)
            for w in [self.root] + [c for c in self.root.winfo_children() if isinstance(c, tk.Toplevel)]:
                w.withdraw()
            self.engine.stop()
            idle = self.engine.wait_recover(1.0)
            if self.still:
                self.still.close()
            # MIDI inputs are not closed: closing one while a message arrives can
            # freeze PicLock. main() ends the process, and Windows closes them.
            # The "PicLock MTC" port is left in place on purpose: Pro Tools only looks
            # for MIDI ports when it starts, so removing it would cut Pro Tools off
            # until it restarts. The next PicLock takes the same port over; Windows
            # removes it on restart.
            if self.own:
                self.own.close()
            if self.vlc and idle:
                self.vlc.unload()
        except Exception:
            log(traceback.format_exc())
        self.root.destroy()


def center_on_screen(win):
    """Centre a (not yet shown) window in the primary screen's work area."""
    win.update_idletasks()
    w, h = win.winfo_reqwidth(), win.winfo_reqheight()
    left, top, right, bottom = 0, 0, win.winfo_screenwidth(), win.winfo_screenheight()
    if IS_WIN:
        import ctypes
        from ctypes import wintypes
        r = wintypes.RECT()
        if ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(r), 0):   # SPI_GETWORKAREA
            left, top, right, bottom = r.left, r.top, r.right, r.bottom
    title_bar = 31 if IS_WIN else 0
    x = left + (right - left - w) // 2
    y = top + (bottom - top - h - title_bar) // 2
    win.geometry("+%d+%d" % (max(left, x), max(top, y)))


def resource_path(name):
    """A file bundled into the .exe (or next to the script)."""
    return os.path.join(getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__))), name)


def create_ports(tries=6, wait=5.0):
    """Make the MIDI ports Pro Tools looks for, without a window, then return.
    They stay until Windows restarts, and the next PicLock takes them over."""
    log("PicLock %s: setting up the MIDI ports only (--ports-only)" % VERSION)
    dll = resource_path("Windows.Devices.Midi2.dll")
    todo = [piclock_vport.VirtualPort(dll, log=log)]
    todo += [piclock_vport.VirtualPort(dll, log, *p) for p in piclock_hui.PORTS]
    for attempt in range(tries):
        if attempt:
            time.sleep(wait)        # right after login the MIDI service may not be up yet
        failed = []
        for port in todo:
            status, msg = port.create()
            log("port at start-up: %s - %s" % (status, msg))
            if status == "unavailable":
                failed.append(port)
        todo = failed
        if not todo:
            return True
    log("ports at start-up: gave up. Open PicLock before Pro Tools to see why.")
    return False


def main():
    piclock_update.cleanup()      # remove the previous exe left by an update
    win_setup_process()
    class Root(tk.Tk, *([TkinterDnD.DnDWrapper] if TkinterDnD else [])):
        pass                            # one Tk window, with the drop methods when available
    root = Root()
    root.withdraw()
    dnd = False
    if TkinterDnD:
        try:
            TkinterDnD.require(root)    # makes the window and its widgets accept dropped files
            dnd = True
        except Exception as e:          # its library is missing or blocked
            log("drag and drop not available: %r" % e)
    try:
        # app icon for the title bar / taskbar (bundled into the .exe)
        base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
        ico = os.path.join(base, "PicLock.ico")
        if IS_WIN and os.path.exists(ico):
            root.iconbitmap(default=ico)   # default= applies to every window
    except tk.TclError as e:
        log("icon: %r" % e)
    try:
        setup_theme(root)
    except tk.TclError as e:
        log("theme: %r" % e)
    try:
        app = App(root)
        widgets = [root] if dnd else []
        while widgets:
            w = widgets.pop()
            widgets += w.winfo_children()
            w.drop_target_register(DND_FILES)
            w.dnd_bind("<<Drop>>", app._on_drop)
    except Exception:
        log(traceback.format_exc())
        error_box(APP, traceback.format_exc())
        raise
    # Draw the main window completely while it is still invisible (behind the
    # splash), so it appears in one go with no blank frame.
    center_on_screen(root)
    try:
        root.attributes("-alpha", 0.0)
    except tk.TclError:
        pass
    root.deiconify()
    win_dark_titlebar(root)
    root.update()
    app.glass.render()
    root.update()
    splash_close(wait=True)  # splash closes, then the finished main window shows
    try:
        root.attributes("-alpha", 1.0)
    except tk.TclError:
        pass
    log("PicLock %s started from %s" % (VERSION, sys.executable))
    # look for the Pro Tools session once the window is up
    root.after(500, app._pt_scan)
    root.after(4000, app._update_check)     # then look for a newer PicLock on GitHub
    root.mainloop()
    if app._restart_path:
        piclock_update.restart(app._restart_path)
    if app._conv_cancel:
        time.sleep(0.5)      # a conversion was running: let it stop ffmpeg
    # not a normal exit: Python's clean-up would close the MIDI inputs (see quit)
    os._exit(0)


if __name__ == "__main__":
    if PORTS_ONLY:
        create_ports()
        os._exit(0)
    main()
