"""
PicLock's own MIDI ports ("PicLock MTC", and two to follow loop playback, see
piclock_hui), so loopMIDI isn't needed.

Uses Windows MIDI Services (Windows 11 25H2+ with the Microsoft "Windows MIDI
Services Transports" package): a *basic MIDI 1.0 loopback* is created at run
time. Pro Tools sends MTC to it and PicLock reads it back; older (WinMM) apps
such as Pro Tools 12.5 see it as an ordinary MIDI port.

The API comes from Microsoft's Windows.Devices.Midi2.dll (MIT licence, from the
Windows.Devices.Midi2 NuGet package), bundled with PicLock and called through
ctypes, so there's no .NET or driver.

The port is "transient": it exists while the MIDI service runs. PicLock removes
it when it quits; if PicLock is killed instead, the port stays until the
service restarts and the next PicLock start simply reuses it.
"""

import ctypes
import ctypes.wintypes as wt
import threading
import time
import uuid
from ctypes import c_void_p, c_int32, c_uint8, POINTER, byref, HRESULT, WINFUNCTYPE

PORT_NAME = "PicLock MTC"
UNIQUE_ID = "piclock-mtc"
NS = "Windows.Devices.Midi2."


class GUID(ctypes.Structure):
    _fields_ = [("d1", ctypes.c_uint32), ("d2", ctypes.c_uint16),
                ("d3", ctypes.c_uint16), ("d4", c_uint8 * 8)]

    @classmethod
    def of(cls, s):
        g = cls()
        ctypes.memmove(byref(g), uuid.UUID(s).bytes_le, 16)
        return g

    def __str__(self):
        return str(uuid.UUID(bytes_le=bytes(self)))


def _iid(tail):
    return GUID.of("8087b303-0519-c0de-31d1-" + tail)


IID_API_STATICS = _iid("ee0010000000")   # IMidiApiStatics
IID_MGR_STATICS = _iid("ee00f0101000")   # IMidiBasicLoopbackManagerStatics
IID_DEFINITION = _iid("dd00f0108000")    # IMidiBasicLoopbackEndpointDefinition
IID_CFG_FACTORY = _iid("ff00f0102000")   # IMidiBasicLoopbackCreationConfigFactory
IID_CREATE_RESP = _iid("dd00f0104000")   # IMidiBasicLoopbackCreationResponse
IID_ENTRY = _iid("dd00f0107000")         # IMidiBasicLoopbackEntry
IID_REM_FACTORY = _iid("ff00f0103000")   # IMidiBasicLoopbackRemovalConfigFactory
IID_REM_RESP = _iid("dd00f0105000")      # IMidiBasicLoopbackRemovalResponse

_combase = None


def _rt():
    global _combase
    if _combase is None:
        c = ctypes.WinDLL("combase")
        c.RoInitialize.argtypes = [ctypes.c_int]
        c.RoInitialize.restype = ctypes.c_long
        c.WindowsCreateString.argtypes = [wt.LPCWSTR, ctypes.c_uint32, POINTER(c_void_p)]
        c.WindowsDeleteString.argtypes = [c_void_p]
        c.WindowsGetStringRawBuffer.argtypes = [c_void_p, POINTER(ctypes.c_uint32)]
        c.WindowsGetStringRawBuffer.restype = ctypes.c_wchar_p
        _combase = c
    return _combase


def _ro_init():
    _rt().RoInitialize(1)      # MTA; "already initialised" results are fine


class _HString:
    def __init__(self, s):
        self.h = c_void_p()
        _rt().WindowsCreateString(s, len(s), byref(self.h))

    def __enter__(self):
        return self.h

    def __exit__(self, *a):
        _rt().WindowsDeleteString(self.h)


def _take_str(h):
    if not h:
        return ""
    s = _rt().WindowsGetStringRawBuffer(h, None)
    _rt().WindowsDeleteString(h)
    return s


def _call(obj, slot, *args, argtypes=()):
    vt = ctypes.cast(obj, POINTER(POINTER(c_void_p)))[0]
    return WINFUNCTYPE(HRESULT, c_void_p, *argtypes)(vt[slot])(obj, *args)


def _release(obj):
    if obj:
        vt = ctypes.cast(obj, POINTER(POINTER(c_void_p)))[0]
        WINFUNCTYPE(ctypes.c_ulong, c_void_p)(vt[2])(obj)


def _qi(obj, iid):
    out = c_void_p()
    _call(obj, 0, byref(iid), byref(out), argtypes=(POINTER(GUID), POINTER(c_void_p)))
    return out


def _get_bool(obj, slot):
    b = c_uint8()
    _call(obj, slot, byref(b), argtypes=(POINTER(c_uint8),))
    return bool(b.value)


def _get_str(obj, slot):
    h = c_void_p()
    _call(obj, slot, byref(h), argtypes=(POINTER(c_void_p),))
    return _take_str(h)


class _Midi2:
    """The few Windows.Devices.Midi2 calls PicLock needs (vtable slots from the
    preview-15 winmd; IInspectable methods take slots 0-5)."""

    def __init__(self, dll_path):
        self.dll = ctypes.WinDLL(dll_path)
        self.dll.DllGetActivationFactory.argtypes = [c_void_p, POINTER(c_void_p)]
        self.dll.DllGetActivationFactory.restype = HRESULT

    def factory(self, cls, iid=None):
        f = c_void_p()
        with _HString(NS + cls) as h:
            self.dll.DllGetActivationFactory(h, byref(f))
        if iid is None:
            return f
        try:
            return _qi(f, iid)
        finally:
            _release(f)

    def _manager(self):
        return self.factory("Transports.BasicLoopback.MidiBasicLoopbackManager", IID_MGR_STATICS)

    def ensure_service(self):
        s = self.factory("MidiApi", IID_API_STATICS)
        try:
            return _get_bool(s, 6)                    # EnsureServiceAvailable
        finally:
            _release(s)

    def transport_available(self):
        m = self._manager()
        try:
            return _get_bool(m, 6)                    # IsTransportAvailable
        finally:
            _release(m)

    def create(self, name, unique_id, description):
        inst = c_void_p()
        f = self.factory("Transports.BasicLoopback.MidiBasicLoopbackEndpointDefinition")
        try:
            _call(f, 6, byref(inst), argtypes=(POINTER(c_void_p),))     # ActivateInstance
        finally:
            _release(f)
        d = _qi(inst, IID_DEFINITION)
        _release(inst)
        cfg = c_void_p()
        try:
            for slot, val in ((7, name), (9, unique_id), (11, description)):   # put_Name/UniqueId/Description
                with _HString(val) as h:
                    _call(d, slot, h, argtypes=(c_void_p,))
            cf = self.factory("Transports.BasicLoopback.MidiBasicLoopbackCreationConfig", IID_CFG_FACTORY)
            try:
                _call(cf, 6, d, byref(cfg), argtypes=(c_void_p, POINTER(c_void_p)))
            finally:
                _release(cf)
        finally:
            _release(d)
        r = c_void_p()
        m = self._manager()
        try:
            _call(m, 8, cfg, byref(r), argtypes=(c_void_p, POINTER(c_void_p)))   # CreateTransientLoopback
        finally:
            _release(m)
            _release(cfg)
        resp = _qi(r, IID_CREATE_RESP)
        _release(r)
        try:
            out = {"success": _get_bool(resp, 6), "error": _get_str(resp, 8)}
            code = c_int32()
            _call(resp, 7, byref(code), argtypes=(POINTER(c_int32),))
            out["error_code"] = code.value
            if out["success"]:
                e = c_void_p()
                _call(resp, 9, byref(e), argtypes=(POINTER(c_void_p),))
                ent = _qi(e, IID_ENTRY)
                _release(e)
                try:
                    g = GUID()
                    _call(ent, 6, byref(g), argtypes=(POINTER(GUID),))
                    out["association_id"] = str(g)
                    out["endpoint"] = _get_str(ent, 7)
                finally:
                    _release(ent)
            return out
        finally:
            _release(resp)

    def find(self, name):
        """Association id of an active basic loopback called `name`, or None."""
        v = c_void_p()
        m = self._manager()
        try:
            _call(m, 14, byref(v), argtypes=(POINTER(c_void_p),))      # GetActiveLoopbackEntries
        finally:
            _release(m)
        try:
            n = ctypes.c_uint32()
            _call(v, 7, byref(n), argtypes=(POINTER(ctypes.c_uint32),))  # IVectorView.Size
            for i in range(n.value):
                e = c_void_p()
                _call(v, 6, ctypes.c_uint32(i), byref(e), argtypes=(ctypes.c_uint32, POINTER(c_void_p)))  # GetAt
                ent = _qi(e, IID_ENTRY)
                _release(e)
                try:
                    if _get_str(ent, 8) == name:                          # get_Name
                        g = GUID()
                        _call(ent, 6, byref(g), argtypes=(POINTER(GUID),))
                        return str(g)
                finally:
                    _release(ent)
        finally:
            _release(v)
        return None

    def remove(self, association_id):
        cfg = c_void_p()
        f = self.factory("Transports.BasicLoopback.MidiBasicLoopbackRemovalConfig", IID_REM_FACTORY)
        try:
            _call(f, 6, GUID.of(association_id), byref(cfg), argtypes=(GUID, POINTER(c_void_p)))
        finally:
            _release(f)
        r = c_void_p()
        m = self._manager()
        try:
            _call(m, 9, cfg, byref(r), argtypes=(c_void_p, POINTER(c_void_p)))   # RemoveTransientLoopback
        finally:
            _release(m)
            _release(cfg)
        resp = _qi(r, IID_REM_RESP)
        _release(r)
        try:
            return _get_bool(resp, 6), _get_str(resp, 8)
        finally:
            _release(resp)


def _winmm_has_port(name):
    try:
        import rtmidi
        m = rtmidi.MidiIn()
        try:
            return any(p.startswith(name) for p in m.get_ports())
        finally:
            m.delete()
    except Exception:
        return False


class VirtualPort:
    """Creates one of PicLock's MIDI ports ("PicLock MTC" unless named).

    start(on_done) calls on_done(status, message) from a worker thread, with
    status "created", "existing" (left from an earlier run; reused) or
    "unavailable" (no Windows MIDI Services loopback on this PC: use loopMIDI).
    """

    def __init__(self, dll_path, log=print, name=PORT_NAME, unique_id=UNIQUE_ID,
                 description="Pro Tools sends MTC here; PicLock reads it"):
        self.dll_path = dll_path
        self.log = log
        self.name, self.unique_id, self.description = name, unique_id, description
        self.status = None
        self._api = None
        self._assoc = None
        self._thread = None

    def start(self, on_done):
        self._thread = threading.Thread(target=self._run, args=(on_done,), daemon=True,
                                        name="piclock-vport")
        self._thread.start()

    def create(self):
        """(status, message), in the calling thread (never the window's)."""
        status, msg = "unavailable", ""
        try:
            status, msg = self._create()
        except Exception as e:
            msg = "Windows MIDI Services: %r" % e
        self.status = status
        return status, msg

    def _run(self, on_done):
        status, msg = self.create()
        try:
            on_done(status, msg)
        except Exception:
            pass

    def _create(self):
        _ro_init()
        api = _Midi2(self.dll_path)
        if _winmm_has_port(self.name):
            # left from a run that was killed: take it over, so it's removed on quit
            try:
                self._assoc = api.find(self.name)
                self._api = api if self._assoc else None
            except Exception as e:
                self.log("%s find: %r" % (self.name, e))
            return "existing", "%s already there (left from an earlier run)%s" % (
                self.name, ", taken over" if self._assoc else "")
        if not api.ensure_service():
            return "unavailable", "Windows MIDI Services isn't running"
        if not api.transport_available():
            return "unavailable", ("the Windows MIDI Services basic loopback isn't installed "
                                   "(Windows MIDI Services Transports package)")
        r = api.create(self.name, self.unique_id, self.description)
        if not r["success"]:
            if _winmm_has_port(self.name):
                return "existing", "%s already there" % self.name
            return "unavailable", "could not create %s: %s (%s)" % (self.name, r["error"], r["error_code"])
        self._api, self._assoc = api, r["association_id"]
        # the service publishes it to WinMM apps shortly after
        t0 = time.time()
        while time.time() - t0 < 4 and not _winmm_has_port(self.name):
            time.sleep(0.1)
        return "created", "%s created (%.1f s)" % (self.name, time.time() - t0)

    def stop(self, timeout=2.0):
        """Remove the port if this run created it. Close PicLock's own MIDI
        input on it first."""
        if not self._assoc:
            return

        def rm():
            try:
                _ro_init()
                ok, err = self._api.remove(self._assoc)
                self.log("%s removed" % self.name if ok else "%s not removed: %s" % (self.name, err))
            except Exception as e:
                self.log("%s remove: %r" % (self.name, e))

        t = threading.Thread(target=rm, daemon=True)
        t.start()
        t.join(timeout)
        self._assoc = None
