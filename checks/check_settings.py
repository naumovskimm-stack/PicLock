"""Settings of an installed (older) PicLock are kept by this code. Copies the real
settings.json to a temporary folder, starts the app on it without any window, MIDI,
video, Pro Tools scan or update check, saves, and compares. The original is only read.

python check_settings.py [app folder]     (needs PicLock's packages + comtypes)"""
import json, os, shutil, sys, tempfile
HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, ".."))
real = os.path.join(os.environ["APPDATA"], "PicLock", "settings.json")
before_bytes = open(real, "rb").read()
os.environ["APPDATA"] = tempfile.mkdtemp(prefix="piclock-check-")
os.makedirs(os.path.join(os.environ["APPDATA"], "PicLock"))
copy = os.path.join(os.environ["APPDATA"], "PicLock", "settings.json")
open(copy, "wb").write(before_bytes)
sys.path.insert(0, APP)
os.chdir(APP)
sys.argv = [sys.argv[0]]
import piclock, piclock_vport, piclock_hui, piclock_update

class Off:
    def __init__(self, *a, **k): pass
    def ports(self): return []
    def open(self, *a): pass
    def close(self): pass
    def start(self, done=None): pass
    def problem(self): return ""
piclock.MidiInput = piclock_vport.VirtualPort = piclock_hui.HuiLink = Off
piclock_update.check = lambda v: None
for name in ("load_video", "apply_video_placement", "_pt_scan"):
    setattr(piclock.App, name, lambda self, *a, **k: None)

fails = []
def check(name, ok, extra=""):
    print(("PASS " if ok else "FAIL ") + name + ("   " + extra if extra else ""))
    if not ok: fails.append(name)

piclock.splash_close()
root = piclock.tk.Tk(); root.withdraw()
piclock.setup_theme(root)
app = piclock.App(root)
root.withdraw(); root.update()
old = json.loads(before_bytes.decode("utf-8-sig"))
piclock.save_settings(app.cfg)
new = json.load(open(copy, encoding="utf-8-sig"))
lost = [k for k in old if new.get(k) != old[k]]
check("every old setting is kept (%d)" % len(old), not lost, "changed: %s" % lost if lost else "")
check("RX is followed without any setting", app.rx.offset_ms == 0.0 and not hasattr(app, "follow_rx_var"))
check("window title has the version", root.title().endswith(piclock.VERSION), root.title())
check("the real settings file is untouched", open(real, "rb").read() == before_bytes)
print("%d failed" % len(fails))
sys.stdout.flush()
os._exit(1 if fails else 0)
