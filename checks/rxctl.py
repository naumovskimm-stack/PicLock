"""Test side only: plays / stops RX through UI Automation and logs its clock.
python rxctl.py <seconds> <out.json> [--play]   (RX must show a clip)"""
import json, os, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import piclock_rx as rx
w = rx.RXWindow(); hwnd = rx.find_rx_window()[0]; U = w.U
def button(name):
    root = w.uia.ElementFromHandle(hwnd)
    e = w._find(w._find(root, "TransportPanel"), name)
    e.GetCurrentPattern(U.UIA_InvokePatternId).QueryInterface(U.IUIAutomationInvokePattern).Invoke()
secs = float(sys.argv[1]); rows = []; play = "--play" in sys.argv
_, _, was = w.read(hwnd)
if play and not was:
    button("Play")
t0 = time.perf_counter(); last = None
while time.perf_counter() - t0 < secs:
    a = time.perf_counter(); text, unit, playing = w.read(hwnd); t = (a + time.perf_counter()) / 2
    if (text, playing) != last:
        rows.append((t, rx.parse_clock(text), playing)); last = (text, playing)
    time.sleep(.004)
if play and w.read(hwnd)[2]:
    button("Stop")
time.sleep(.2); text, unit, playing = w.read(hwnd); rows.append((time.perf_counter(), rx.parse_clock(text), playing))
json.dump(rows, open(sys.argv[2], "w"))
