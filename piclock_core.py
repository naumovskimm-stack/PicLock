"""
PicLock - core logic (no GUI, no VLC, no MIDI imports here).

  * Timecode math (23.976 / 24 / 25 / 29.97 NDF / 29.97 DF / 30)
  * MIDI Time Code (MTC) receiver: quarter-frame + full-frame messages
  * SyncEngine: keeps a video player locked to the incoming MTC

The player is anything with the interface of `PlayerBase`, so the engine can
be tested with a simulated player.
"""

import collections
import math
import statistics
import threading
import time

# --------------------------------------------------------------------------
# Timecode
# --------------------------------------------------------------------------

# name -> (nominal frames per second, pulled down 1000/1001?, drop-frame?)
RATES = {
    "23.976": (24, True, False),
    "24": (24, False, False),
    "25": (25, False, False),
    "29.97 NDF": (30, True, False),
    "29.97 DF": (30, True, True),
    "30": (30, False, False),
}
RATE_NAMES = list(RATES.keys())

# MTC "rate" bits in the hours byte
MTC_TYPE_NAMES = {0: "24", 1: "25", 2: "29.97 DF", 3: "30"}


class TCRate:
    _cache = {}

    def __new__(cls, name):
        # rates never change: one shared object per rate (the sync loop asks 250 times a second)
        r = cls._cache.get(name)
        if r is None:
            r = cls._cache[name] = super().__new__(cls)
            r._init(name)
        return r

    def _init(self, name):
        nominal, pulled, drop = RATES[name]
        self.name = name
        self.nominal = nominal
        self.fps = nominal * 1000.0 / 1001.0 if pulled else float(nominal)
        self.drop = drop
        self.frame_dur = 1.0 / self.fps

    def tc_to_frames(self, h, m, s, f):
        n = ((h * 60 + m) * 60 + s) * self.nominal + f
        if self.drop:
            total_min = 60 * h + m
            n -= 2 * (total_min - total_min // 10)
        return n

    def frames_to_tc(self, n):
        neg = n < 0
        n = abs(int(n))
        if self.drop:
            per10, per1 = 17982, 1798
            d, r = divmod(n, per10)
            n += 18 * d + (2 * ((r - 2) // per1) if r > 1 else 0)
        nom = self.nominal
        return (neg, (n // (nom * 3600)) % 24, (n // (nom * 60)) % 60,
                (n // nom) % 60, n % nom)

    def tc_to_seconds(self, h, m, s, f, frac=0.0):
        return (self.tc_to_frames(h, m, s, f) + frac) / self.fps

    def seconds_to_frames(self, sec):
        return math.floor(sec * self.fps + 1e-6)

    def seconds_to_tc_string(self, sec):
        neg, h, m, s, f = self.frames_to_tc(self.seconds_to_frames(sec))
        sep = ";" if self.drop else ":"
        return "%s%02d:%02d:%02d%s%02d" % ("-" if neg else "", h, m, s, sep, f)


def pick_video(pos, starts, current=None):
    """Which of several videos covers pos: the one with the latest start at or
    before it (so between videos the earlier one stays), else the first one.
    starts: start in seconds per video, None = unknown. Returns an index or None.
    current wins when it starts at the same time as the best one."""
    known = [(s, i) for i, s in enumerate(starts) if s is not None]
    if pos is None or not known:
        return None
    before = [s for s, _ in known if s <= pos + 1e-6]
    best = max(before) if before else min(s for s, _ in known)
    same = [i for s, i in known if s == best]
    return current if current in same else same[0]


def parse_tc(text, rate):
    """'01:00:00:00', '1:00:00;00', '01000000', '1.00.00.00' -> seconds."""
    t = text.strip().replace(";", ":").replace(".", ":").replace(",", ":")
    if ":" in t:
        parts = t.split(":")
    else:
        digits = "".join(ch for ch in t if ch.isdigit())
        if not digits:
            raise ValueError("empty timecode")
        digits = digits.zfill(8)[-8:]
        parts = [digits[0:2], digits[2:4], digits[4:6], digits[6:8]]
    if len(parts) != 4:
        raise ValueError("timecode needs 4 parts: HH:MM:SS:FF")
    h, m, s, f = (int(p) for p in parts)
    if not (0 <= h < 24 and 0 <= m < 60 and 0 <= s < 60 and 0 <= f < rate.nominal):
        raise ValueError("timecode out of range for %s fps" % rate.name)
    return rate.tc_to_seconds(h, m, s, f)


def normalize_fps(fps):
    """Snap a container frame rate (e.g. 23.976, 29.97) to the exact value."""
    if not fps or fps <= 0:
        return 0.0
    for exact in (24000 / 1001, 24.0, 25.0, 30000 / 1001, 30.0, 48000 / 1001,
                  48.0, 50.0, 60000 / 1001, 60.0):
        if abs(fps - exact) < 0.01:
            return exact
    return float(fps)


def resolve_rate(setting, mtc_type, video_fps):
    """Pick the timecode rate. 'Auto' uses the MTC type plus the video's fps
    to tell 23.976 from 24 and 29.97 NDF from 30 (MTC can't express those)."""
    if setting and setting != "Auto":
        return TCRate(setting)

    def near(a, b):
        return a is not None and a > 0 and abs(a - b) < 0.02

    if mtc_type is None:
        for name in ("23.976", "24", "25", "29.97 NDF", "30"):
            if near(video_fps, TCRate(name).fps):
                return TCRate(name)
        return TCRate("25")
    if mtc_type == 0:
        return TCRate("23.976" if near(video_fps, 23.976) else "24")
    if mtc_type == 1:
        return TCRate("25")
    if mtc_type == 2:
        return TCRate("29.97 DF")
    return TCRate("29.97 NDF" if near(video_fps, 29.97) else "30")


# --------------------------------------------------------------------------
# MTC receiver
# --------------------------------------------------------------------------

class MTCSnapshot:
    __slots__ = ("playing", "tc", "frac", "extra", "mtc_type", "version",
                 "receiving", "loop", "speed")

    def position(self, rate):
        """Session position in seconds, or None if no timecode seen yet."""
        if self.tc is None:
            return None
        return rate.tc_to_seconds(*self.tc, frac=self.frac) + self.extra - self.loop


class MTCReceiver:
    """Feed raw MIDI messages into on_message(); read state with snapshot()."""

    STOP_TIMEOUT = 0.09   # no quarter frames for this long = transport stopped
    MAX_EXTRAPOLATE = 0.25
    TRAILING_MAX = 0.5    # longest burst of quarter frames ignored after MMC STOP
    BREAK_MAX = 0.5       # s: a shorter silence without STOP/LOCATE is the same run
    # Half speed (Shift+Play): quarter frames come half as often
    SPEED_GAPS = 8        # gaps between quarter frames looked at
    SPEED_MIN = 5         # gaps needed before the speed may change
    # Following Pro Tools' loops (see on_counter)
    COUNTER_SILENT = 0.5  # s without a counter message while playing = silent
    COUNTER_DELAY = 0.05  # s the counter trails MTC, until measured
    DELAY_RANGE = (-0.1, 0.3)   # s: a believable delay; more means loops went by unseen
    COUNTER_AGREE = 5     # readings in a row that overrule the offset
    COUNTER_REFINE = 11   # measurements after a wrap (the first and 10 more)

    def __init__(self):
        self._lock = threading.Lock()
        self._pieces = [0] * 8
        self._have = 0
        self._last_piece = -1
        self._type = None
        self._tc = None          # (h, m, s, f) of the anchor
        self._frac = 0.0         # extra frames on top of the anchor
        self._anchor_time = 0.0  # perf_counter time the anchor is valid for
        self._last_qf = -1.0
        self._last_msg = -1.0
        self._version = 0
        self._run_qf = 0         # quarter frames since the transport started
        # MMC STOP seen: the transport has stopped even though Pro Tools still
        # sends a few trailing quarter frames; those are ignored until a real
        # new run starts (a gap of STOP_TIMEOUT), and the MMC LOCATE that
        # follows the stop is taken as the exact stop position.
        self._mmc_stopped = False
        self._last_ignored = -1.0
        self._stop_time = -1.0
        # loop following: Pro Tools loops its counter, but the MTC counts on
        self.tc_rate = TCRate("25")         # set by the sync engine
        self._counter_delay = self.COUNTER_DELAY    # learned in an earlier run
        self._delays = []
        self._counter_t = -1.0
        self._counter_ok = True             # the last counter message was readable
        self._resume = None                 # (s, time) before a short break
        self.speed = 1.0                    # timecode seconds per second: 1.0 or 0.5
        self._gaps = collections.deque(maxlen=self.SPEED_GAPS)
        self._since = 0                     # quarter frames since the anchor
        self._new_run()
        # set on every MIDI message: wakes the sync loop at once when it rests
        self.activity = threading.Event()

    def on_message(self, data, t=None):
        if not data:
            return
        if t is None:
            t = time.perf_counter()
        self.activity.set()
        b0 = data[0]
        if b0 == 0xF1 and len(data) >= 2:
            self._quarter_frame(data[1], t)
        elif (b0 == 0xF0 and len(data) >= 10 and data[1] == 0x7F
              and data[3] == 0x01 and data[4] == 0x01):
            # MTC full frame: F0 7F dev 01 01 hr mn sc fr F7
            self._locate(data[5], data[6], data[7], data[8], t)
        elif (b0 == 0xF0 and len(data) >= 12 and data[1] == 0x7F
              and data[3] == 0x06 and data[4] == 0x44 and data[6] == 0x01):
            # MMC LOCATE target: F0 7F dev 06 44 06 01 hr mn sc fr sf F7
            # Pro Tools sends this when it locates / scrubs with MMC enabled
            # (Peripherals > Machine Control, "Machine Follows Scrub").
            self._locate(data[7], data[8], data[9], data[10], t)
        elif (b0 == 0xF0 and len(data) >= 6 and data[1] == 0x7F
              and data[3] == 0x06 and data[4] in (0x01, 0x09)):
            # MMC STOP / PAUSE: F0 7F dev 06 01 F7
            with self._lock:
                self._last_msg = t
                # Only a STOP that ends a running transport counts. Pro Tools
                # also sends STOP/PAUSE while parked (e.g. right before it
                # starts playing); treating that as a stop made every
                # following quarter frame look like a "trailing" one, so the
                # video never started.
                if (t - self._last_qf) < self.STOP_TIMEOUT:
                    self._mmc_stopped = True
                    self._stop_time = t
                    self._run_qf = 0
                    self._last_ignored = t

    def _locate(self, hr, mn, sc, fr, t):
        """A position message while stopped: jump there (no running clock)."""
        with self._lock:
            if not self._mmc_stopped and (t - self._last_qf) < self.STOP_TIMEOUT:
                return  # transport is rolling: quarter frames are in charge
            self._type = (hr >> 5) & 3
            self._tc = (hr & 0x1F, mn & 0x3F, sc & 0x3F, fr & 0x1F)
            self._frac = 0.0
            self._anchor_time = t
            self._have = 0
            self._last_piece = -1
            self._version += 1
            self._last_msg = t
            self._new_run()

    def _quarter_frame(self, b, t):
        piece = (b >> 4) & 7
        val = b & 0x0F
        with self._lock:
            stopped = self._mmc_stopped
            if self._mmc_stopped:
                # ignore trailing quarter frames after STOP, but never for more
                # than TRAILING_MAX: a continuous stream past that is a new run
                if (t - self._stop_time) < self.TRAILING_MAX and \
                        t - max(self._last_qf, self._last_ignored) < self.STOP_TIMEOUT:
                    self._last_ignored = t   # trailing quarter frame after STOP
                    return
                self._mmc_stopped = False    # a new run after a real gap
            if (t - self._last_qf) >= self.STOP_TIMEOUT:
                # transport just started: run on from the last located position
                self._run_qf = 0
                # Timecode can break off for a moment while Pro Tools plays on.
                # That must not forget how far it has looped. A STOP or a
                # LOCATE (it moves the anchor past the last quarter frame)
                # means a real new run.
                if (not stopped and self._run_tc is not None
                        and t - self._last_qf < self.BREAK_MAX
                        and self._anchor_time <= self._last_qf):
                    # carry the position over the break, so it doesn't lag
                    # until the next full timecode
                    self._frac += (t - self._anchor_time) * self.speed * self.tc_rate.fps
                    self._resume = (self.tc_rate.tc_to_seconds(*self._tc, frac=self._frac), t)
                else:
                    self._new_run()
                    self.speed = 1.0
                self._anchor_time = t
                self._gaps.clear()
                self._since = 0
            else:
                self._since += 1
                self._gaps.append(t - self._last_qf)
                self._measure_speed(t)
            self._run_qf += 1
            self._last_qf = t
            self._last_msg = t

            if piece == 0:
                self._have = 1
            elif piece == self._last_piece + 1:
                self._have |= 1 << piece
            else:
                self._have = 0  # out of order (reverse play / dropped byte)
            self._pieces[piece] = val
            self._last_piece = piece

            if piece == 7 and self._have == 0xFF:
                p = self._pieces
                f = p[0] | (p[1] << 4)
                s = p[2] | (p[3] << 4)
                m = p[4] | (p[5] << 4)
                h = p[6] | ((p[7] & 1) << 4)
                self._type = (p[7] >> 1) & 3
                # The 8 pieces describe the frame at which piece 0 was sent;
                # piece 7 arrives 7 quarter frames (1.75 frames) later.
                self._tc = (h, m & 0x3F, s & 0x3F, f & 0x1F)
                self._frac = 1.75
                self._anchor_time = t
                self._since = 0
                self._version += 1
                self._have = 0
                if self._resume is not None:
                    before, when = self._resume
                    self._resume = None
                    now_s = self.tc_rate.tc_to_seconds(*self._tc, frac=self._frac)
                    if abs(now_s - before - (t - when) * self.speed) > self.BREAK_MAX:
                        self._new_run()     # it went somewhere else after all
                if self._run_tc is None:
                    self._run_tc = self._tc

    def _measure_speed(self, t):
        """1.0 or 0.5, from the gaps between quarter frames. The median ignores
        one long gap, the mean ignores bunched messages: both must agree."""
        if len(self._gaps) < self.SPEED_MIN:
            return
        limit = 1.5 * 0.25 / self.tc_rate.fps
        half = statistics.median(self._gaps) > limit
        if half != (sum(self._gaps) / len(self._gaps) > limit):
            return
        speed = 0.5 if half else 1.0
        if speed == self.speed:
            return
        # count the position up to here, not by a clock at the old speed
        self._frac += 0.25 * self._since
        self._anchor_time = t
        self._since = 0
        self.speed = speed

    def snapshot(self, now=None):
        if now is None:
            now = time.perf_counter()
        s = MTCSnapshot()
        with self._lock:
            s.playing = (now - self._last_qf) < self.STOP_TIMEOUT and self._run_qf >= 2
            s.tc = self._tc
            s.frac = self._frac
            s.mtc_type = self._type
            s.version = self._version
            s.receiving = self._last_msg > 0 and (now - self._last_msg) < 2.0
            s.loop = self._loop
            s.speed = self.speed
            if s.playing:
                s.extra = (now - self._anchor_time) * self.speed
            elif self._last_qf > self._anchor_time:
                # stopped after playing: we stopped just after the last quarter frame
                s.extra = (self._last_qf - self._anchor_time) * self.speed + 0.125 / 25.0
            else:
                s.extra = 0.0
            s.extra = min(max(0.0, s.extra), self.MAX_EXTRAPOLATE)
        return s

    # ---- Pro Tools' loop playback ------------------------------------------
    # In loop playback Pro Tools' counter goes back at every wrap while the MTC
    # it sends counts straight on. The MTC stays the clock; the counter (read
    # over HUI, piclock_hui) only says how far back to take it:
    # loop = MTC - counter - the counter's normal delay, measured afresh at
    # every wrap, so nothing adds up.

    def _new_run(self):
        """A new transport run or a located position: nothing is looped."""
        self._resume = None
        delays = self._delays
        if len(delays) >= 5:
            self._counter_delay = statistics.median(delays)
        self._loop = 0.0            # s taken off the MTC position
        self._delays = []           # MTC - counter before the first wrap
        self._wrapped = False
        self._refine = None         # measurements since the last wrap
        self._prev_counter = None   # s, last readable counter of this run
        self._missed = False        # the counter was silent or unreadable
        self._run_tc = None         # first timecode of this run
        self._start_seen = self._last_msg > 0   # MIDI arrived before this run
        self._odd = []              # readings that disagree with the offset
        self._late = False          # joined mid-run: no offset until the next one

    def _counter_seconds(self, digits, rate):
        """digits: the counter, rightmost first (FF SS MM HH), None = not sent.
        Pro Tools only sends digits that change, so leading ones it never sent
        are still the ones the run started with."""
        d = list(digits)
        if None in d:
            if not self._start_seen:
                return None
            k = d.index(None)
            if k < 2 or any(x is not None for x in d[k:]):
                return None
            h, m, s, f = self._run_tc
            d[k:] = [f % 10, f // 10, s % 10, s // 10, m % 10, m // 10, h % 10, h // 10][k:]
        f, s, m, h = (d[i + 1] * 10 + d[i] for i in (0, 2, 4, 6))
        if h >= 24 or m >= 60 or s >= 60 or f >= rate.nominal:
            return None
        return rate.tc_to_seconds(h, m, s, f)

    def on_counter(self, digits, t=None):
        """A new reading of Pro Tools' main counter: 8 digits, rightmost first,
        or None when it isn't showing timecode."""
        if t is None:
            t = time.perf_counter()
        self.activity.set()
        with self._lock:
            silent = self._counter_t >= 0 and t - self._counter_t > self.COUNTER_SILENT
            self._counter_t = t
            self._counter_ok = digits is not None
            # stopped: the counter's return to the selection start isn't a wrap
            if self._mmc_stopped or (t - self._last_qf) >= self.STOP_TIMEOUT \
                    or self._run_tc is None or self._late:
                return
            rate = self.tc_rate
            value = None if digits is None else self._counter_seconds(digits, rate)
            if value is None:
                # opened mid-run with digits never sent: nothing to compare with
                if digits is not None and not self._start_seen and None in digits:
                    self._late = True
                self._counter_ok = False
                self._missed = True
                return
            prev, self._prev_counter = self._prev_counter, value
            missed = self._missed or (silent and prev is not None)
            self._missed = False
            mtc = rate.tc_to_seconds(*self._tc, frac=self._frac) \
                + min(max(0.0, t - self._anchor_time) * self.speed, self.MAX_EXTRAPOLATE)
            diff = mtc - value
            # the counter's delay is kept in real time, whatever the speed
            delay = (statistics.median(self._delays) if len(self._delays) >= 5
                     else self._counter_delay) * self.speed
            frame = 1.0 / rate.fps
            back = prev is not None and prev - value > 2.01 * frame
            seen = self._wrapped or bool(self._delays)     # a normal reading came first
            low, high = self.DELAY_RANGE
            if back or (missed and seen and diff - delay - self._loop > 2.01 * frame):
                self._wrapped = True
                self._refine = [diff - delay]
                self._odd = []
            elif not self._wrapped:
                if low <= diff / self.speed <= high:
                    self._delays.append(diff / self.speed)
                    del self._delays[:-50]
                elif not seen:
                    self._late = True       # the first reading is already looped
                return
            elif len(self._refine) < self.COUNTER_REFINE:
                self._refine.append(diff - delay)
            elif abs(diff - delay - self._loop) > 2.01 * frame:
                # jumped without going back: measure again
                self._odd.append(diff - delay)
                if len(self._odd) < self.COUNTER_AGREE:
                    return
                self._refine, self._odd = self._odd, []
            else:
                self._odd = []
                return
            loop = statistics.median(self._refine)
            self._loop = loop if loop > 2 * frame else 0.0

    def loop_status(self, now=None):
        """(seconds taken off the MTC, counter problem or "")."""
        if now is None:
            now = time.perf_counter()
        with self._lock:
            playing = (now - self._last_qf) < self.STOP_TIMEOUT and not self._mmc_stopped
            if self._late and playing:
                problem = "late"
            elif not self._counter_ok:
                problem = "unreadable"
            elif playing and self._run_qf > 48 \
                    and now - self._counter_t > self.COUNTER_SILENT:
                problem = "silent"
            else:
                problem = ""
            return self._loop, problem


# --------------------------------------------------------------------------
# Player interface
# --------------------------------------------------------------------------

class PlayerBase:
    exact = False       # True: a clock of PicLock's own, so seeks and speed take effect at once
    problem = ""        # why the player is not showing the right picture, if it knows
    drawn = None        # an exact player's frame number really on screen
    def is_loaded(self): return False
    def length(self): return 0.0          # seconds (0 = unknown)
    def fps(self): return 0.0             # video frame rate (0 = unknown)
    def get_time(self): return None       # seconds as reported by the player
    def play(self): pass                  # un-pause
    def pause(self): pass
    def seek(self, sec): pass
    def set_rate(self, rate): pass
    def ended(self): return False         # reached end of file / unusable
    def recover(self): pass               # make it seekable again (paused)
    def pictures(self): return None       # pictures drawn so far; None = unknown
    def state(self): return None          # the player's own state, for the log


# --------------------------------------------------------------------------
# Sync engine
# --------------------------------------------------------------------------

class SyncEngine:
    HARD_SEEK = 0.30        # s of error while playing -> jump instead of speed up
    EXACT_SEEK = 0.10       # the same for an exact player, where a jump costs nothing
    CORRECT_TIME = 0.5      # s over which a small error is removed by speed change
    MAX_RATE_DEV = 0.12     # max speed change for small errors (12 %)
    MAX_RATE_DEV_BIG = 0.25 # max speed change when more than 2 frames off
    SCRUB_SEEK_GAP = 0.035  # min s between seeks while scrubbing / locating
    # VLC sometimes ignores the picture of a seek made while paused (it reports the
    # new time but keeps showing the old frame). A second seek to a slightly
    # different time in the same frame redraws it; right after a video was loaded
    # that one can be ignored too, so there are two.
    NUDGE_AFTER = (0.15, 0.6)   # s after the last seek while stopped
    NUDGE = 0.005           # s; stays inside the frame up to 100 fps
    # A paused VLC can stop drawing while it still takes seeks. Its count of
    # drawn pictures not rising is the sign: unpause it briefly, and if that
    # doesn't help, restart it.
    CHECK_AFTER = 0.7       # s after the last nudge before the count must have risen
    SETTLE_STILL = 0.12     # s without a new picture after a kick, so none is under way
    SETTLE_MAX = 0.5
    HANG_AFTER = 6.0        # s before a restart that hasn't returned counts as hung
    BURST_SEEKS = 8         # while scrubbing: this many seeks ...
    BURST_TIME = 0.5        # ... over at least this long without a picture
    KICK_MAX = 0.5          # s to wait for a picture while unpaused
    # With PicLock's own picture, the player is only sent to a stopped position
    # once it rests, and stays covered at play until it shows pictures again.
    STILL_REST = 0.15       # s
    HANDOVER_MAX = 0.5      # s
    STILL_LATE = 0.5        # s without the wanted or any new own picture: use the player's

    def __init__(self, mtc, player):
        self.mtc = mtc
        self.player = player
        self.lock = threading.RLock()
        self.start_tc_text = "00:00:00:00"
        self.offset_ms = 0.0
        self.rate_setting = "Auto"
        self.rate = TCRate("25")
        self.status = {}
        self._thread = None
        self._running = False
        self._idle = False
        self._recovering = None      # thread restarting a stuck player
        self._recover_t = 0.0
        self._hang_logged = False
        self.log = lambda msg: None
        self.still = None           # PicLock's own stopped picture (piclock_frames)
        self._start_key = None      # (start TC text, rate) -> parsed seconds, parsed once
        self._start_val = None
        self.reset()

    # ---- control ---------------------------------------------------------
    def wait_recover(self, timeout=6.0):
        """Before the video changes or PicLock closes: let a restart of the player
        finish. False if the player is still busy, so it must not be touched."""
        end = time.monotonic() + timeout
        if not self.lock.acquire(timeout=timeout):
            return False
        try:
            t = self._recovering
            if t:
                t.join(max(0.0, end - time.monotonic()))
                if t.is_alive():
                    return False
                self._recovering = None
            return True
        finally:
            self.lock.release()

    def reset(self):
        with self.lock:
            self.wait_recover()
            self._reset_watch()
            self._still_n = None        # frame asked of the own picture, and since when
            self._still_t = 0.0
            self._handover = None       # (give up at, pictures, player time) at play
            self._still_seen = (-1, 0.0)    # last own picture seen, and since when
            self._still_late = False
            if self.still:
                self.still.hide()
            self.v_playing = False
            self.v_rate = 1.0
            self.speed = 1.0            # Pro Tools' speed as last followed
            self.shown = None           # video time shown while paused
            self.last_seek = -1.0
            self.nudges = []             # when to repeat the last stopped seek
            self.settling = False
            self.settle_start = 0.0
            self.settle_marker = None
            self.settle_learn = False
            self.rep_val = None
            self.rep_changed = 0.0
            self.err_f = 0.0
            self.seek_lead = 0.10       # learned: how far ahead to aim a seek while playing
            self.last_rate_change = -1.0

    def start(self):
        if self._thread:
            return
        self._running = True
        self._thread = threading.Thread(target=self._loop, name="sync", daemon=True)
        self._thread.start()

    def wake(self):
        """Run the next step now (after a setting changed)."""
        self.mtc.activity.set()

    def stop(self):
        self._running = False
        self.wake()
        if self._thread:
            self._thread.join(timeout=1.0)
            self._thread = None

    def _loop(self):
        while self._running:
            try:
                with self.lock:
                    self.step()
            except Exception as e:  # keep running whatever happens
                self.status = dict(self.status, state="ERROR", detail=str(e))
            if self._idle:
                # Nothing to do (no video, no MTC, or parked on the right frame):
                # rest until a MIDI message or a setting change wakes it, and
                # look again at least 20 times a second.
                self.mtc.activity.wait(0.05)
                self.mtc.activity.clear()
            else:
                time.sleep(0.004)

    def session_position(self):
        snap = self.mtc.snapshot()
        return snap.position(self.rate)

    # ---- one iteration -----------------------------------------------------
    def step(self, now=None):
        if now is None:
            now = time.perf_counter()
        p = self.player
        exact = p.exact
        loaded = p.is_loaded()
        vfps = normalize_fps(p.fps()) if loaded else 0.0
        # the RX switch needs both to know whether the timecode rate is a guess
        self.mtc.video_fps, self.mtc.rate_setting = vfps, self.rate_setting
        snap = self.mtc.snapshot(now)
        self.rate = rate = resolve_rate(self.rate_setting, snap.mtc_type, vfps)
        self.mtc.tc_rate = rate
        pos = snap.position(rate)

        st = {
            "receiving": snap.receiving,
            "mtc_type": MTC_TYPE_NAMES.get(snap.mtc_type, "-"),
            "rate": rate.name,
            "session_tc": rate.seconds_to_tc_string(pos) if pos is not None else "--:--:--:--",
            "playing": snap.playing,
            "err_frames": None,
            "speed": self.v_rate,
            "state": "",
            "lock": "",
            "problem": p.problem,
        }

        self._idle = True
        if not loaded:
            st["state"] = "NO VIDEO"
            self.status = st
            return
        if pos is None:
            st["state"] = "WAITING FOR MTC"
            self.status = st
            return
        self._idle = False

        key = (self.start_tc_text, rate.name)
        if key != self._start_key:
            try:
                self._start_val = (parse_tc(self.start_tc_text, rate), None)
            except ValueError:
                self._start_val = (0.0, "Start TC '%s' invalid at %s fps - using 00:00:00:00"
                                   % (self.start_tc_text, rate.name))
            self._start_key = key
        start, bad = self._start_val
        if bad:
            st["detail"] = bad
        vfd = 1.0 / vfps if vfps > 1 else rate.frame_dur
        # a source with its own picture offset (RX) brings it along
        offset_ms = getattr(snap, "offset_ms", None)
        target = pos - start + (self.offset_ms if offset_ms is None else offset_ms) / 1000.0
        length = p.length()
        last_frame = max(0.0, length - vfd) if length > 0 else float("inf")
        in_range = 0.0 <= target <= last_frame
        st["video_time"] = target

        if self._recovering:
            if self._recovering.is_alive():
                # VLC is being restarted; the own picture does not wait for it
                st["state"] = "PLAY" if snap.playing else "STOP"
                st["lock"] = "SYNCING"
                if not snap.playing and self.still is not None:
                    want = min(max(target, 0.0), last_frame)
                    want = math.floor(want / vfd + 1e-6) * vfd
                    if self._own_picture(now, want, vfd, vfps) and self._own_right():
                        st["lock"] = "LOCKED"
                elif self.still is not None:
                    self.still.hide()
                if now - self._recover_t >= self.HANG_AFTER:
                    st["stuck"] = st["hang"] = True
                    if not self._hang_logged:
                        self._hang_logged = True
                        self.log("the player's restart hangs: PicLock must be restarted")
                self.status = st
                return
            self._recovering = None
            self.v_playing = False
            self.v_rate = 1.0
            self.shown = None
            self.settling = False

        if p.ended():
            p.recover()
            self.v_playing = False
            self.v_rate = 1.0
            self.shown = None
            self.settling = False

        if snap.playing and in_range:
            if self.kick_until is not None:     # Play came during a kick
                self.kick_until = None
                self.shown = None
            if self.still and self.still.visible() and self._handover is None:
                if (self.shown is not None and self._still_n is not None and self.kick_until is None
                        and abs(self.shown - self._still_n * vfd) < 0.5 * vfd and self._drawn()):
                    self.still.hide()       # the player already rests on this frame
                else:
                    self._handover = (now + self.HANDOVER_MAX, p.pictures(), p.get_time())
            self._reset_watch()
            self._still_seen = (-1, 0.0)    # the wait for it starts again at the stop
            self._playing_step(now, target, vfd, st, snap.speed)
            if self._handover:
                end, count, t = self._handover
                drawn = p.pictures()
                # the count alone says a new picture is up; the time only without one
                new = drawn > count if count is not None and drawn is not None else p.get_time() != t
                if now >= end or new:
                    self.still.hide()
                    self._handover = None
            st["state"] = "PLAY"
        else:
            if self.v_playing:
                p.pause()
                self.v_playing = False
                self.settling = False
                if self.v_rate != 1.0:
                    p.set_rate(1.0)
                    self.v_rate = 1.0
                self.shown = None   # force an exact re-locate to the stop frame
            want = min(max(target, 0.0), last_frame)
            # align to the start of a video frame (players show first frame >= time)
            want = math.floor(want / vfd + 1e-6) * vfd
            self._handover = None
            own = self._own_picture(now, want, vfd, vfps)
            resting = True
            if own:
                resting = now - self._still_t >= self.STILL_REST
                if not resting and self.shown is not None and abs(want - self.shown) > 0.5 * vfd:
                    self.nudges = []            # they were for the position left behind
                    self.check_at = None
            if self.kick_until is not None:
                self._kicking(now, want, vfd)
            elif self.shown is None or abs(want - self.shown) > 0.5 * vfd:
                if resting and (exact or now - self.last_seek >= self.SCRUB_SEEK_GAP):
                    # aim at the middle of the frame: a frame start like
                    # 47.041666 s must not round down into the previous frame
                    p.seek(want + 0.5 * vfd)
                    self.shown = want
                    self.last_seek = now
                    self.nudges = [] if exact else [now + t for t in self.NUDGE_AFTER]
                    self._watch_seek(now, want)
            elif self.nudges and now >= self.nudges[0]:
                self.nudges.pop(0)
                # alternate, so each seek asks for a time other than the one before
                p.seek(want + 0.5 * vfd + (self.NUDGE if self.nudges else 0.0))
                if not self.nudges:
                    self.check_at = now + self.CHECK_AFTER
            elif self.check_at is not None and now >= self.check_at:
                self.check_at = None
                if not self._drawn():
                    self._stuck(now, want)
            if target < 0:
                st["state"] = "BEFORE START"
            elif target > last_frame:
                st["state"] = "PAST END"
            else:
                st["state"] = "PLAY" if snap.playing else "STOP"
            st["lock"] = "LOCKED" if self.shown is not None and abs(want - self.shown) <= 0.5 * vfd \
                and self.kick_until is None and self._drawn() else "SYNCING"
            st["stuck"] = self.stuck_stage >= 3
            if exact and (p.problem or p.drawn != int(want / vfd + 0.5)):
                st["lock"] = "SYNCING"
            if own:     # what is on screen is the own picture, whatever VLC does
                right = self._own_right()
                st["lock"] = "LOCKED" if right else "SYNCING"
                st["stuck"] = st["stuck"] and not right
            st["err_frames"] = 0.0 if st["lock"] == "LOCKED" else None
        st["speed"] = self.v_rate
        st["seek_lead_ms"] = self.seek_lead * 1000
        # parked on the right frame with the transport stopped: rest until something changes
        self._idle = (not snap.playing and not self.v_playing and st.get("lock") == "LOCKED"
                      and not self.nudges)
        self.status = st

    # ---- PicLock's own stopped picture ------------------------------------
    def _own_picture(self, now, want, vfd, vfps):
        """Ask it for this position. True while it is the one to show."""
        still = self.still
        # its frame numbers are the file's, so both must count alike
        if still is None or not still.ready() or abs(normalize_fps(still.fps) - vfps) > 0.01:
            if still is not None:
                still.hide()
            return False
        n = int(want / vfd + 0.5)
        if n != self._still_n:
            self._still_n, self._still_t = n, now
        still.want(n)
        drawn = still.drawn
        if drawn == n or drawn != self._still_seen[0]:
            self._still_seen = (drawn, now)
        if drawn == n:
            self._still_late = False
            still.show()                    # never uncover an old picture
        elif self._still_late or now - self._still_seen[1] >= self.STILL_LATE:
            if not self._still_late:
                self._still_late = True
                self.log("own picture is late (frame %d wanted, %s drawn): showing VLC's" % (n, drawn))
            still.hide()
            return False
        return True

    def _own_right(self):
        return self.still.visible() and self.still.drawn == self._still_n

    # ---- a player that stopped drawing ------------------------------------
    def _reset_watch(self):
        self.seek_base = None       # pictures drawn before the last seek
        self.burst_base = None
        self.burst_seeks = 0
        self.burst_t = 0.0
        self.check_at = None
        self.kick_until = None
        self.kick_base = None
        self.kicked_want = None
        self.kick_settle = None     # [give up at, last count, when it changed]
        self.proving = None         # when the first step was taken; None = no steps
        self.stuck_stage = 0        # 0 fine, 1 kicked, 2 restarted, 3 gave up

    def _drawn(self):
        """Has a picture been drawn since the last seek? True if unknown."""
        count = self.player.pictures()
        if count is None or self.seek_base is None:
            return True
        if count > self.seek_base:
            if self.proving is not None and self.kick_until is None:
                self.log("picture is back, after %s" % ("unpausing" if self.stuck_stage == 1 else
                                                        "restarting the player" if self.stuck_stage == 2 else
                                                        "unpausing at a new position"))
                self.proving = None
            self.stuck_stage = 0
            return True
        return False

    def _watch_seek(self, now, want):
        count = self.player.pictures()
        self.seek_base = count
        self.check_at = None
        if count is None:
            return
        if self.burst_base is None or count > self.burst_base:
            if self.burst_base is not None:
                self.stuck_stage = 0
            self.burst_base, self.burst_seeks, self.burst_t = count, 0, now
            return
        self.burst_seeks += 1
        # while scrubbing only the unpause; restarting waits until the position rests
        if self.burst_seeks >= self.BURST_SEEKS and now - self.burst_t >= self.BURST_TIME \
                and self.stuck_stage == 0:
            self._stuck(now, want)

    def _stuck(self, now, want):
        p = self.player
        self.burst_base = None
        self.check_at = None
        self.nudges = []
        if self.stuck_stage >= 3:
            if want == self.kicked_want:
                return              # one more unpause per new position, no restart
            step = "unpausing at a new position"
        else:
            self.stuck_stage += 1
            step = ("unpausing", "restarting the player", "giving up: press Play in Pro Tools")[self.stuck_stage - 1]
        if self.proving is None:
            self.proving = now
        self.log("picture stuck at video %.3f s (player at %s, %s, %s pictures before, %s now): %s"
                 % (want, p.get_time(), p.state(), self.seek_base, p.pictures(), step))
        if self.stuck_stage == 1 or step == "unpausing at a new position":
            self.kicked_want = want
            self.kick_settle = None
            self.kick_base = p.pictures()
            self.kick_until = now + self.KICK_MAX
            p.play()
        elif self.stuck_stage == 2:
            def restart():
                t0 = time.monotonic()
                try:
                    p.recover()
                    self.log("restart of the player ended after %.1f s" % (time.monotonic() - t0))
                except Exception as e:
                    self.log("restart of the player failed after %.1f s: %r" % (time.monotonic() - t0, e))
            self._recover_t = now
            self._hang_logged = False
            self._recovering = threading.Thread(target=restart, name="recover", daemon=True)
            self._recovering.start()
        else:
            self.kicked_want = want

    def _kicking(self, now, want, vfd):
        p = self.player
        count = p.pictures()
        if self.kick_settle is None:
            rose = count is not None and self.kick_base is not None and count > self.kick_base
            if not rose and now < self.kick_until:
                return
            self.log("unpaused: %s" % ("pictures are coming" if rose else "still no picture"))
            p.pause()
            self.kick_settle = [now + self.SETTLE_MAX, count, now]
            return
        # a late picture of the unpause must not pass for the one of the next seek
        end, last, since = self.kick_settle
        if count != last:
            self.kick_settle = [end, count, now]
            since = now
        if now - since < self.SETTLE_STILL and now < end:
            return
        self.kick_settle = None
        self.kick_until = None
        self.seek_base = count
        p.seek(want + 0.5 * vfd)
        self.shown = want
        self.last_seek = now
        self.nudges = [now + t for t in self.NUDGE_AFTER]

    def _estimate(self, now):
        v = self.player.get_time()
        if v is None:
            return None
        if v != self.rep_val:
            self.rep_val = v
            self.rep_changed = now
        return self.rep_val + (now - self.rep_changed) * self.v_rate

    def _begin_settle(self, now, learn):
        self.settling = True
        self.settle_start = now
        self.settle_marker = self.player.get_time()
        self.settle_learn = learn
        self.err_f = 0.0

    def _playing_step(self, now, target, vfd, st, speed):
        p = self.player
        self.nudges = []
        changed = speed != self.speed
        if changed:
            self.speed = speed
            self.log("Pro Tools plays at %s speed" % ("half" if speed < 1.0 else "normal"))
        if (changed or not self.v_playing) and self.v_rate != speed:
            p.set_rate(speed)
            self.v_rate = speed
            self.last_rate_change = now
        lead = 0.0 if p.exact else self.seek_lead * speed
        hard = self.EXACT_SEEK if p.exact else self.HARD_SEEK
        if not self.v_playing:
            # transport started: we are normally already parked on the right frame
            if p.exact or self.shown is None or abs(self.shown - target) > 2 * vfd:
                p.seek(target + lead)
            p.play()
            self.v_playing = True
            self.shown = None
            self.rep_val = None
            self._estimate(now)
            self.rep_changed = now
            self._begin_settle(now, learn=False)
            self.settling = not p.exact
            st["lock"] = "SYNCING"
            return

        est = self._estimate(now)
        if est is None:
            st["lock"] = "SYNCING"
            return

        if self.settling:
            moved = self.player.get_time() != self.settle_marker
            age = now - self.settle_start
            if not ((moved and age > 0.08) or age > 0.6):
                st["lock"] = "SYNCING"
                return
            self.settling = False
            err0 = est - target
            if self.settle_learn and abs(err0) < self.HARD_SEEK:
                self.seek_lead = min(0.5, max(0.0, self.seek_lead - 0.7 * err0 / speed))
            self.err_f = err0

        err = est - target
        self.err_f += 0.12 * (err - self.err_f)
        st["err_frames"] = self.err_f / vfd

        if abs(err) > hard and abs(self.err_f) > hard * 0.5:
            if self.v_rate != speed:
                p.set_rate(speed)
                self.v_rate = speed
            p.seek(target + lead)
            self.last_seek = now
            if p.exact:
                self.err_f = 0.0
            else:
                self._begin_settle(now, learn=True)
            st["lock"] = "SYNCING"
            return

        want_rate = self.v_rate
        if abs(self.err_f) > 0.35 * vfd:
            lim = self.MAX_RATE_DEV_BIG if abs(self.err_f) > 2 * vfd else self.MAX_RATE_DEV
            dev = max(-lim, min(lim, self.err_f / self.CORRECT_TIME))
            want_rate = speed * (1.0 - dev)
        elif abs(self.err_f) < 0.1 * vfd:
            want_rate = speed
        if want_rate != self.v_rate and (abs(want_rate - self.v_rate) > 0.01 or want_rate == speed):
            if now - self.last_rate_change > 0.1:
                p.set_rate(want_rate)
                self.v_rate = want_rate
                self.last_rate_change = now
        st["lock"] = "LOCKED" if abs(self.err_f) < 1.0 * vfd else "SYNCING"
        # an exact player says which frame is up: a frozen picture is never LOCKED
        if p.exact and (p.problem or p.drawn is None or abs(p.drawn - target / vfd) > 2.0):
            st["lock"] = "SYNCING"
