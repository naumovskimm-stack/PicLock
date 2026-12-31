"""PicLock's real window against the real RX, with temporary settings and no MIDI,
no Pro Tools scan and no update check, so a running Pro Tools session and an
installed PicLock are left alone. It plays and stops the clip open in RX.

python check_rx_live.py <video.mov> <out folder>     (needs PicLock's packages + comtypes)"""
import json, os, statistics, subprocess, sys, tempfile, threading, time
HERE = os.path.dirname(os.path.abspath(__file__))
VIDEO, OUT = os.path.abspath(sys.argv[1]), os.path.abspath(sys.argv[2])
os.makedirs(OUT, exist_ok=True)
os.environ["APPDATA"] = tempfile.mkdtemp(prefix="piclock-check-")
os.makedirs(os.path.join(os.environ["APPDATA"], "PicLock"))
json.dump({"fullscreen": False, "start_tc_default": "10:00:30:00", "start_tc_by_file": {VIDEO: "10:00:30:00"}},
          open(os.path.join(os.environ["APPDATA"], "PicLock", "settings.json"), "w"))
sys.path.insert(0, os.path.join(HERE, ".."))
os.chdir(os.path.join(HERE, ".."))
sys.argv = [sys.argv[0]]
import piclock, piclock_vport, piclock_hui, piclock_rx

class NoMidi:
    def __init__(self, *a): pass
    def ports(self): return []
    def open(self, name): pass
    def close(self): pass
class NoPort:
    def __init__(self, *a, **k): pass
    def start(self, done): done("unavailable", "switched off for the check")
class NoHui:
    def __init__(self, *a, **k): pass
    def open(self): pass
    def problem(self): return ""
piclock.MidiInput, piclock_vport.VirtualPort, piclock_hui.HuiLink = NoMidi, NoPort, NoHui

piclock.win_setup_process()
piclock.splash_close()
root = piclock.tk.Tk()
piclock.setup_theme(root)
app = piclock.App(root)
fails, samples, gaps = [], [], []

def check(name, ok, extra=""):
    print(("PASS " if ok else "FAIL ") + name + ("   " + extra if extra else ""), flush=True)
    if not ok: fails.append(name)

last_tick = [time.perf_counter()]
def beat():                                   # how long the window's thread ever stalls
    t = time.perf_counter(); gaps.append(t - last_tick[0]); last_tick[0] = t
    root.after(20, beat)

def sample():
    st = app.engine.status
    now = time.perf_counter()
    samples.append(dict(t=now, pos=app.engine.session_position(), now=time.perf_counter(),
                        state=st.get("state"), lock=st.get("lock"), err=st.get("err_frames"),
                        video=st.get("video_time"), rx=app.mtc.from_rx, playing=app.mtc.snapshot().playing,
                        line=app.mtc.status(), drawn=getattr(app.engine.player, "drawn", None)))
    root.after(30, sample)

def wait(cond, secs=8.0):
    end = time.time() + secs
    while time.time() < end:
        root.update(); time.sleep(.005)
        if cond(): return True
    return False

def ctl(secs, name, play=True):
    a = [sys.executable, os.path.join(HERE, "rxctl.py"), str(secs), os.path.join(OUT, name)]
    p = subprocess.Popen(a + (["--play"] if play else []))
    return p

def script():
  global p
  root.update()
  app.apply_video_placement(restore=True)
  app.load_video(VIDEO)
  check("video loads", wait(lambda: not app.loading and app.engine.player.is_loaded(), 30))
  beat(); sample()
  check("RX ready, Pro Tools side stays in charge", wait(lambda: app.rx.state().usable) and not app.mtc.from_rx and app.mtc.status() == "",
        app.mtc.status())
  del gaps[:]

  # 1: play in RX
  del samples[:]
  p = ctl(5, "play.json")
  wait(lambda: p.poll() is not None, 20); wait(lambda: False, 0.8)
  rows = json.load(open(os.path.join(OUT, "play.json")))
  start = app.rx.track.state(time.perf_counter()).start
  playing = [r for r in rows if r[2]]
  offs = [v - t for t, v, pl in playing[1:]]
  during = [s for s in samples if playing and playing[0][0] + 1.0 < s["t"] < playing[-1][0] - 0.1]
  diff = [(s["pos"] - start - ((s["t"] + s["now"]) / 2 + statistics.median(offs))) * 1000 for s in during]
  check("RX playing is followed", during and all(s["rx"] and s["playing"] and s["state"] == "PLAY" for s in during))
  check("position against RX's clock", diff and max(map(abs, diff)) < 25,
        "median %.1f ms, worst %.1f ms, %d samples" % (statistics.median(diff), max(diff, key=abs), len(diff)))
  locked = sum(s["lock"] == "LOCKED" for s in during) / max(1, len(during))
  errs = [abs(s["err"]) for s in during if s["err"] is not None]
  check("picture locked while RX plays", locked > 0.95, "%.0f %% locked, sync error worst %.2f fr" % (100 * locked, max(errs or [99])))
  pic = [s["drawn"] - s["video"] * 25 for s in during if s["drawn"] is not None and s["drawn"] >= 0]
  if pic:
      check("frame on screen matches", max(map(abs, pic)) <= 2.0, "drawn minus wanted: %.2f to %.2f frames" % (min(pic), max(pic)))
  stopped = samples[-1]
  check("after Stop: still on RX's position", stopped["rx"] and not stopped["playing"] and stopped["lock"] == "LOCKED"
        and abs(stopped["pos"] - start - rows[-1][1]) < 0.002,
        "clock %.3f, picture %.3f s into the clip" % (rows[-1][1], stopped["pos"] - start))
  print("     status line:", app.detail_text if hasattr(app, "detail_text") else app.mtc.status(), "| clip starts", start)

  # 2: Pro Tools takes over while RX plays (MIDI made up here, nothing sent to Pro Tools)
  def pt_play(secs, h=10, mn=0, sc=33):
      v = [0, 0, sc & 15, sc >> 4, mn & 15, mn >> 4, h & 15, (h >> 4) | 2]
      def run():
          t0 = time.perf_counter(); i = 0
          while time.perf_counter() - t0 < secs:
              app.pt.on_message([0xF1, ((i % 8) << 4) | v[i % 8]]); i += 1
              if i % 8 == 0:
                  f = v[0] + 16 * v[1] + 2
                  s = v[2] + 16 * v[3]
                  if f >= 25: f -= 25; s += 1
                  v[0], v[1], v[2], v[3] = f & 15, f >> 4, s & 15, s >> 4
              time.sleep(max(0, t0 + i * 0.01 - time.perf_counter()))
      threading.Thread(target=run, daemon=True).start()
  p = ctl(5, "both.json")
  wait(lambda: app.mtc.from_rx and app.mtc.snapshot().playing, 10)
  del samples[:]; t_pt = time.perf_counter(); pt_play(1.5)
  wait(lambda: False, 1.4)
  in_pt = [s for s in samples if s["t"] > t_pt + 0.1]
  check("Pro Tools plays: it wins over RX", in_pt and all(not s["rx"] and 36033 - .1 < s["pos"] < 36035 for s in in_pt))
  wait(lambda: p.poll() is not None, 20); wait(lambda: False, 1.0)
  p = ctl(2.5, "again.json")
  check("after Pro Tools: a new RX run takes over again", wait(lambda: app.mtc.from_rx and app.mtc.snapshot().playing, 10))
  wait(lambda: p.poll() is not None, 20); wait(lambda: False, 0.5)

  # 3: relocate
  app.pt.on_message([0xF0, 0x7F, 0x7F, 0x01, 0x01, 0x20 | 10, 0, 40, 0, 0xF7])
  check("Pro Tools relocates: back to it", wait(lambda: not app.mtc.from_rx and app.engine.status.get("session_tc") == "10:00:40:00", 3),
        "%s %s" % (app.engine.status.get("session_tc"), app.mtc.status()))
  check("window thread never stalled", max(gaps) < 0.5, "longest gap %.0f ms" % (max(gaps) * 1000))
  root.attributes("-topmost", True); root.lift(); wait(lambda: False, 0.5)
  from PIL import ImageGrab
  x, y = root.winfo_rootx(), root.winfo_rooty()
  ImageGrab.grab((x, y, x + root.winfo_width(), y + root.winfo_height()), all_screens=True).save(os.path.join(OUT, "window.png"))
  print("\n--- log ---"); print(open(os.path.join(os.environ["APPDATA"], "PicLock", "log.txt")).read())
  root.update_idletasks()
  print("window", root.winfo_width(), "x", root.winfo_height(), "needs", root.winfo_reqheight())
  print("%d failed" % len(fails))
  sys.stdout.flush()
  os._exit(1 if fails else 0)

root.after(0, script)
root.mainloop()
