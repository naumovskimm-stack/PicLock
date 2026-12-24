"""
"Follow loops": PicLock poses as a HUI (a mixing controller Pro Tools supports)
to read Pro Tools' main counter. In loop playback the counter goes back at every
wrap while the MTC counts straight on; MTCReceiver takes the difference off.

Two MIDI ports, because a loopback returns whatever is sent into it:
  PicLock HUI Out: Pro Tools sends, PicLock reads
  PicLock HUI In:  PicLock sends, Pro Tools reads
The only bytes PicLock ever sends are the answer to Pro Tools' ping. No buttons,
faders or transport. No GUI imports here.
"""

import threading
import time

import piclock_vport

OUT_PORT = "PicLock HUI Out"
IN_PORT = "PicLock HUI In"
PORT_PREFIX = "PicLock HUI"
PORTS = ((OUT_PORT, "piclock-hui-out", "Pro Tools sends its HUI display here; PicLock reads it"),
         (IN_PORT, "piclock-hui-in", "PicLock answers Pro Tools' HUI ping here"))

PING = [0x90, 0x00, 0x00]
PING_REPLY = [0x90, 0x00, 0x7F]
COUNTER = [0xF0, 0x00, 0x00, 0x66, 0x05, 0x00, 0x11]
COUNTER_LEDS = 0x16       # light zone: 0 = timecode, 1 = feet, 2 = beats


class HuiDecoder:
    """Feed what Pro Tools sends into on_message(). `send` gets the ping reply,
    `on_counter` the counter: 8 digits, rightmost first (None = not sent yet),
    or None while it isn't showing timecode."""

    def __init__(self, send, on_counter):
        self.send = send
        self.on_counter = on_counter
        self.digits = [None] * 8     # (value, has a dot after it)
        self.lights = {}             # counter light -> on
        self.zone = None
        self.last_ping = None

    def on_message(self, m, t):
        m = list(m)
        if m == PING:
            self.last_ping = t
            self.send(PING_REPLY)
        elif len(m) >= 9 and m[:7] == COUNTER:
            for i, b in enumerate(m[7:-1][:8]):
                self.digits[i] = None if b >= 0x20 else (b & 0x0F, bool(b & 0x10))
            self.on_counter(self.counter(), t)
        elif len(m) == 3 and m[0] == 0xB0 and m[1] == 0x0C:
            self.zone = m[2]
        elif len(m) == 3 and m[0] == 0xB0 and m[1] == 0x2C and self.zone == COUNTER_LEDS:
            if (m[2] & 0x0F) < 3:
                self.lights[m[2] & 0x0F] = bool(m[2] & 0x40)

    def in_timecode(self):
        """False when the counter shows Bars|Beats, Feet, Min:Secs or Samples."""
        if self.lights.get(0) is False or self.lights.get(1) or self.lights.get(2):
            return False
        # timecode is written HH.MM.SS.FF
        return all(d is None or (d[0] <= 9 and (d[1] or i not in (2, 4, 6)))
                   for i, d in enumerate(self.digits))

    def counter(self):
        if not self.in_timecode():
            return None
        return [None if d is None else d[0] for d in self.digits]


class HuiLink:
    """The two ports and the decoder. open() and close() work in the background."""

    PING_TIMEOUT = 3.0      # Pro Tools pings about every 0.8 s

    def __init__(self, receiver, dll_path, log=print):
        self.receiver = receiver
        self.dll_path = dll_path
        self.log = log
        self.state = "starting"      # starting / open / failed / closed
        self.error = ""
        self.decoder = None
        self._midi = []
        self._lock = threading.Lock()
        self._thread = None
        self._opened_at = 0.0

    def open(self):
        self._thread = threading.Thread(target=self._open, daemon=True, name="piclock-hui")
        self._thread.start()

    def _open(self):
        try:
            import rtmidi
            why = ""
            for name, uid, description in PORTS:
                port = piclock_vport.VirtualPort(self.dll_path, self.log, name, uid, description)
                status, msg = port.create()
                self.log("HUI port: %s - %s" % (status, msg))
                why = msg if status == "unavailable" else why
            reader, writer = rtmidi.MidiIn(), rtmidi.MidiOut()
            names = None
            end = time.time() + 5
            while names is None:
                i = self._index(reader.get_ports(), OUT_PORT)
                o = self._index(writer.get_ports(), IN_PORT)
                if i is not None and o is not None:
                    names = (i, o)
                elif time.time() > end:
                    raise RuntimeError(why or "the ports %s and %s didn't appear" % (OUT_PORT, IN_PORT))
                else:
                    time.sleep(0.2)
            with self._lock:
                if self.state == "closed":
                    return
                writer.open_port(names[1])
                self.decoder = HuiDecoder(writer.send_message, self.receiver.on_counter)
                reader.ignore_types(sysex=False, timing=True, active_sense=True)
                reader.set_callback(self._cb)
                reader.open_port(names[0])
                self._midi = [reader, writer]
                self._opened_at = time.perf_counter()
                self.state = "open"
        except Exception as e:
            self.error = str(e)
            with self._lock:
                if self.state != "closed":
                    self.state = "failed"
            self.log("Follow loops: %s" % e)

    @staticmethod
    def _index(ports, name):
        return next((i for i, p in enumerate(ports) if p.lower().startswith(name.lower())), None)

    def _cb(self, event, data=None):
        try:
            self.decoder.on_message(event[0], time.perf_counter())
        except Exception as e:
            self.log("HUI: %r" % e)

    def close(self, wait=1.0):
        """Close PicLock's ends. The ports stay (like "PicLock MTC"): Pro Tools
        only looks for MIDI ports when it starts."""
        def run():
            with self._lock:
                self.state = "closed"
                midi, self._midi = self._midi, []
                for m in midi:
                    try:
                        m.close_port()
                        m.delete()
                    except Exception:
                        pass

        t = threading.Thread(target=run, daemon=True)
        t.start()
        t.join(wait)

    def problem(self, now=None):
        """Why loops aren't being followed, or "" when they are."""
        if now is None:
            now = time.perf_counter()
        if self.state == "starting":
            return "making the HUI ports…"
        if self.state != "open":
            return "not working: %s" % (self.error or "closed")
        ping = self.decoder.last_ping
        if ping is None or now - ping > self.PING_TIMEOUT:
            if ping is None and now - self._opened_at < self.PING_TIMEOUT:
                return "waiting for Pro Tools…"
            return "Pro Tools isn't connected (Setup > Peripherals > MIDI Controllers: HUI)"
        if not self.decoder.in_timecode():
            return "set Pro Tools' main counter to Timecode"
        problem = self.receiver.loop_status(now)[1]
        if problem == "unreadable":
            return "waiting for Pro Tools' full counter"
        if problem == "silent":
            return "no counter from Pro Tools, holding"
        return ""
