"""Frozen-build check: PicLock's RX reader alone (no window, no MIDI). Writes <out>.
python rx_probe.py <out.txt> [seconds]"""
import sys, time, traceback
try:
  import piclock_rx as rx
  out, secs = open(sys.argv[1], "w"), float(sys.argv[2]) if len(sys.argv) > 2 else 5
  f = rx.RXFollower(log=lambda s: out.write("log: %s\n" % s))
  f.start(); time.sleep(2)
  w0, c0 = time.perf_counter(), time.process_time(); time.sleep(secs)
  cpu = 100 * (time.process_time() - c0) / (time.perf_counter() - w0)
  s = f.track.state(time.perf_counter())
  out.write("frozen=%s problem=%r tab=%r start=%r pos=%r playing=%r cpu=%.1f%% of one core\n" % (
      getattr(sys, "frozen", False), s.problem, s.tab, s.start, s.pos, s.playing, cpu))
except BaseException:
  open(sys.argv[1], "a").write(traceback.format_exc())
else:
  out.close()
