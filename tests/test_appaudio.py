"""Tests de ``appaudio`` avec de faux modules ``proctap``, ``pycaw``, ``psutil`` et ``comtypes``.

Les faux modules reprennent l'API réelle lue dans proc-tap 1.1.1 (core.py, backends/windows.py,
_native.cpp), pycaw 20260927 (utils.py, api/audiopolicy), psutil 7.2.2 et comtypes 1.5.0 :
mêmes signatures, mêmes exceptions, mêmes pièges (repli silencieux sur « tout le son du PC »,
capture d'un processus ET de ses enfants, COM à préparer dans chaque fil, rien ne sort quand
l'application ne joue pas, ouverture d'une capture qui garde le verrou de Python). Ils sont
volontairement stricts.

Ces tests tournent aussi sur la machine Windows qui fabrique l'exe, où les vraies bibliothèques
sont installées : aucun ne doit dépendre de ce que répond le vrai système.
"""

from __future__ import annotations

import collections
import ctypes
import enum
import queue
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

import numpy as np
import pytest

from wt_soundboard import appaudio
from wt_soundboard.appaudio import AppAudioSource, AppInfo

OWN_PID = 5000
WORKER_NAME = "faux-proctap-worker"


# ====================================================================== outils communs
def wait_until(cond, timeout: float = 5.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.003)
    return bool(cond())


def stereo_bytes(mono: np.ndarray, right: np.ndarray | None = None) -> bytes:
    """Ce que rend proc-tap : float32 entrelacé gauche/droite."""
    left = np.asarray(mono, dtype=np.float32)
    inter = np.empty(len(left) * 2, dtype="<f4")
    inter[0::2] = left
    inter[1::2] = left if right is None else np.asarray(right, dtype=np.float32)
    return inter.tobytes()


def sine(n: int, sr: int, freq: float = 440.0, amp: float = 0.5, start: int = 0) -> np.ndarray:
    t = (np.arange(n) + start) / sr
    return (amp * np.sin(2 * np.pi * freq * t)).astype(np.float32)


def max_jump(x: np.ndarray, after_silence: bool = False) -> float:
    """Plus grand saut entre deux échantillons (``after_silence`` : en partant d'un silence)."""
    if after_silence:
        x = np.concatenate([np.zeros(1, dtype=np.float32), x])
    return float(np.max(np.abs(np.diff(x)))) if len(x) > 1 else 0.0


# ---------------------------------------------------------------- garder le verrou de Python
def _raw_hold():
    """Une attente en C qui NE lâche PAS le verrou de Python (GIL), comme l'extension de proc-tap."""
    try:
        if sys.platform == "win32":
            sleep_ms = ctypes.PyDLL("kernel32").Sleep
            sleep_ms.argtypes, sleep_ms.restype = [ctypes.c_uint], None
            return lambda seconds: sleep_ms(max(1, int(seconds * 1000)))
        usleep = ctypes.PyDLL(None).usleep
        usleep.argtypes, usleep.restype = [ctypes.c_uint], ctypes.c_int
        return lambda seconds: usleep(max(1, int(seconds * 1e6)))
    except Exception:
        return None


_HOLD = _raw_hold()
_HOLD_WORKS: list[bool] = []


def hold_gil(seconds: float) -> None:
    """Attend en gardant le verrou de Python : aucun autre fil Python ne tourne pendant ce temps."""
    if _HOLD is not None:
        _HOLD(seconds)
    else:
        time.sleep(seconds)


def gil_hold_works() -> bool:
    """Vérifie une fois que ``hold_gil`` fige bien les autres fils (sinon les tests liés sont sautés)."""
    if not _HOLD_WORKS:
        ticks = [0]
        stop = threading.Event()

        def tick() -> None:
            while not stop.is_set():
                ticks[0] += 1
                time.sleep(0.001)

        thread = threading.Thread(target=tick)
        thread.start()
        time.sleep(0.03)
        before = ticks[0]
        hold_gil(0.08)
        frozen = ticks[0] - before
        stop.set()
        thread.join()
        _HOLD_WORKS.append(_HOLD is not None and before > 0 and frozen <= 3)
    return _HOLD_WORKS[0]


# ====================================================================== le faux Windows
class World:
    """Un faux PC : processus, sessions audio, version de Windows, captures en cours."""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.build = 22631                      # Windows 11 23H2
        self.procs: dict[int, dict] = {}        # pid -> name, ppid, create_time
        self.devices: list[list[dict]] = [[]]   # sorties audio -> sessions (la 1re = par défaut)
        self.com_threads: set[int] = set()
        self.natives: list = []                 # tous les ProcessLoopback créés
        self.captures: list = []                # tous les ProcessAudioCapture créés
        self.clock = 1_000_000.0
        self.next_pid = 6000
        self.init_error = False                 # ProcessLoopback(pid) lève RuntimeError
        self.start_error = False                # start() lève RuntimeError
        self.force_system_wide = False          # Windows refuse la capture d'un seul programme
        self.sessions_error = False             # pycaw lève une erreur COM
        self.init_gate: threading.Event | None = None   # bloque le constructeur (verrou lâché)
        self.init_hold = 0.002                  # secondes d'activation, verrou de Python GARDÉ
        self.access_denied: set[int] = set()
        self.process_iter_calls = 0
        self.get_all_devices_calls: list[tuple] = []
        # Windows a toujours ces deux-là ; le pid 0 est son propre parent.
        self.spawn("System Idle Process", pid=0, ppid=0)
        self.spawn("System", pid=4, ppid=0)

    # -- processus
    def spawn(self, name: str, ppid: int = 4, pid: int | None = None) -> int:
        with self.lock:
            if pid is None:
                self.next_pid += 4      # jamais deux fois le même numéro (sauf si le test le veut)
                pid = self.next_pid
            self.clock += 10.0
            self.procs[pid] = {"name": name, "ppid": ppid, "create_time": self.clock}
            return pid

    def kill(self, pid: int, tree: bool = True) -> None:
        with self.lock:
            doomed = self.tree(pid) if tree else {pid}
            for one in doomed:
                self.procs.pop(one, None)
            for sessions in self.devices:
                sessions[:] = [s for s in sessions if s["pid"] not in doomed]

    def tree(self, pid: int) -> set[int]:
        """Le processus et ses descendants (ce que capte PROCESS_LOOPBACK_MODE_INCLUDE_TARGET_PROCESS_TREE)."""
        with self.lock:
            found = {pid}
            grew = True
            while grew:
                grew = False
                for other, info in self.procs.items():
                    if other not in found and info["ppid"] in found and other != info["ppid"]:
                        found.add(other)
                        grew = True
            return found

    # -- sessions audio
    def session(self, pid: int, state: int = 1, name: str = "", device: int = 0) -> dict:
        with self.lock:
            while len(self.devices) <= device:
                self.devices.append([])
            entry = {"pid": pid, "state": state, "name": name}
            self.devices[device].append(entry)
            return entry

    # -- son
    def play(self, pid: int, data: bytes) -> int:
        """Le processus ``pid`` joue ``data`` ; rend le nombre de captures qui l'ont reçu."""
        with self.lock:
            hit = 0
            for native in self.natives:
                if not native._capturing:
                    continue
                if native._specific:
                    if native._pid not in self.procs or pid not in self.tree(native._pid):
                        continue
                native._push(data)
                hit += 1
            return hit

    def drained(self) -> bool:
        """Tout ce qui a été joué a été remis aux rappels."""
        with self.lock:
            natives = list(self.natives)
            captures = list(self.captures)
        # (une capture arrêtée ne remettra jamais ce qui restait dans son tampon)
        return (all(not n._capturing or not (n._buffer or n._handing) for n in natives)
                and all(not c._busy for c in captures))

    def pump(self, pid: int, data: bytes) -> None:
        self.play(pid, data)
        assert wait_until(self.drained), "le faux proc-tap n'a pas remis le son"

    def started(self) -> list:
        return [n for n in self.natives if n._capturing]


def spotify(world: World) -> dict[str, int]:
    """Spotify comme en vrai : un processus de départ, des enfants, le son sort d'un enfant."""
    root = world.spawn("Spotify.exe", ppid=world.explorer)
    gpu = world.spawn("Spotify.exe", ppid=root)
    audio = world.spawn("Spotify.exe", ppid=root)
    render = world.spawn("Spotify.exe", ppid=root)
    crash = world.spawn("Spotify.exe", ppid=root)
    extra = world.spawn("Spotify.exe", ppid=render)
    world.session(audio, state=1)
    return {"root": root, "gpu": gpu, "audio": audio, "render": render, "crash": crash,
            "extra": extra}


# ---------------------------------------------------------------- faux psutil
def make_psutil(world: World) -> types.ModuleType:
    mod = types.ModuleType("psutil")

    class Error(Exception):
        pass

    class NoSuchProcess(Error):
        def __init__(self, pid, name=None, msg=None):
            Error.__init__(self)
            self.pid, self.name, self.msg = pid, name, msg or "process no longer exists"

    class ZombieProcess(NoSuchProcess):
        pass

    class AccessDenied(Error):
        def __init__(self, pid=None, name=None, msg=None):
            Error.__init__(self)
            self.pid, self.name, self.msg = pid, name, msg or ""

    valid = {"pid", "name", "ppid", "create_time", "exe", "status", "cmdline", "username"}

    class Process:
        def __init__(self, pid=None):
            if pid is None:
                pid = OWN_PID
            if not isinstance(pid, int):
                raise TypeError(f"pid must be an integer (got {pid!r})")
            if pid < 0:
                raise ValueError(f"pid must be a positive integer (got {pid})")
            with world.lock:
                if pid not in world.procs:
                    raise NoSuchProcess(pid, msg="process PID not found")
                self._pid = pid
                self._create_time = world.procs[pid]["create_time"]

        @property
        def pid(self):
            return self._pid

        def _info(self):
            with world.lock:
                info = world.procs.get(self._pid)
                if info is None or info["create_time"] != self._create_time:
                    raise NoSuchProcess(self._pid)
                return info

        def name(self):
            if self._pid in world.access_denied:
                raise AccessDenied(self._pid)
            return self._info()["name"]

        def ppid(self):
            return self._info()["ppid"]

        def create_time(self):
            return self._create_time

        def as_dict(self, attrs=None, ad_value=None):
            if attrs is not None:
                if not isinstance(attrs, (list, tuple, set, frozenset)):
                    raise TypeError(f"invalid attrs type {type(attrs)}")
                invalid = set(attrs) - valid
                if invalid:
                    raise ValueError(f"invalid attr name {', '.join(map(repr, invalid))}")
            result = {}
            for attr in attrs or valid:
                if attr == "pid":
                    result[attr] = self._pid
                    continue
                try:
                    result[attr] = getattr(self, attr)() if hasattr(self, attr) else None
                except AccessDenied:
                    result[attr] = ad_value
            return result

        def children(self, recursive=False):
            # même algorithme que psutil : table des parents + contrôle de l'heure de création
            with world.lock:
                ppid_map = {pid: info["ppid"] for pid, info in world.procs.items()}
            own_time = Process(self._pid).create_time()
            reverse = collections.defaultdict(list)
            for pid, ppid in ppid_map.items():
                reverse[ppid].append(pid)
            found = []
            if not recursive:
                for pid in reverse[self._pid]:
                    try:
                        child = Process(pid)
                        if own_time <= child.create_time():
                            found.append(child)
                    except NoSuchProcess:
                        pass
                return found
            seen = set()
            stack = [self._pid]
            while stack:
                pid = stack.pop()
                if pid in seen:
                    continue
                seen.add(pid)
                for child_pid in reverse[pid]:
                    try:
                        child = Process(child_pid)
                        if own_time <= child.create_time():
                            found.append(child)
                            stack.append(child_pid)
                    except NoSuchProcess:
                        pass
            return found

    def process_iter(attrs=None, ad_value=None):
        world.process_iter_calls += 1
        with world.lock:
            pids = sorted(world.procs)
        for pid in pids:
            try:
                proc = Process(pid)
                if attrs is not None:
                    proc.info = proc.as_dict(attrs=attrs, ad_value=ad_value)
                yield proc
            except NoSuchProcess:
                pass

    def pid_exists(pid):
        with world.lock:
            return pid in world.procs

    mod.Error, mod.NoSuchProcess, mod.ZombieProcess, mod.AccessDenied = (
        Error, NoSuchProcess, ZombieProcess, AccessDenied)
    mod.Process, mod.process_iter, mod.pid_exists = Process, process_iter, pid_exists
    mod.__version__ = "7.2.2"
    return mod


# ---------------------------------------------------------------- faux proctap
def make_proctap(world: World) -> dict[str, types.ModuleType]:
    package = types.ModuleType("proctap")
    package.__path__ = []  # un paquet
    native_mod = types.ModuleType("proctap._native")

    class ProcessLoopback:
        """Comme _native.cpp : repli SILENCIEUX sur tout le PC si la capture ciblée échoue."""

        def __init__(self, process_id):
            if not isinstance(process_id, int) or process_id < 0:
                raise TypeError("an integer is required")
            # Le vrai constructeur garde le verrou de Python pendant toute l'activation (jusqu'à
            # 10 s) : _native.cpp ne contient aucun Py_BEGIN_ALLOW_THREADS.
            if world.init_hold > 0:
                hold_gil(world.init_hold)
            gate = world.init_gate
            if gate is not None:
                gate.wait(10.0)  # attente qui lâche le verrou : ne sert qu'à tester NOS verrous
            if world.init_error:
                raise RuntimeError("Failed to initialize process loopback (HRESULT=0x88890004). "
                                   "This feature requires Windows 10 20H1 or later.")
            self._pid = process_id
            self._last_error = ""
            with world.lock:
                alive = process_id in world.procs
            self._specific = world.build >= 20438 and alive and not world.force_system_wide
            if world.build < 20438:
                self._last_error = ("Windows 10 Build 20438 or later is required for "
                                    "process-specific capture")
            self._capturing = False
            self._buffer: list[bytes] = []
            self._lock = threading.Lock()
            self._handing = False   # a rendu du son, pas encore relu (le lecteur s'en occupe)
            self.reads = 0
            with world.lock:
                world.natives.append(self)

        def _push(self, data: bytes) -> None:
            with self._lock:
                self._buffer.append(data)

        def start(self):
            if world.start_error:
                raise RuntimeError("Failed to start capture: HRESULT=0x88890004")
            self._capturing = True

        def stop(self):
            self._capturing = False

        def read(self):
            if not self._capturing:
                raise RuntimeError("Failed to read data: HRESULT=0x80004005")
            self.reads += 1
            with self._lock:
                if not self._buffer:
                    self._handing = False
                    return None
                data = b"".join(self._buffer)
                self._buffer.clear()
                self._handing = True
            return data

        def get_format(self):
            return {"channels": 2, "sample_rate": 48000, "bits_per_sample": 32, "block_align": 8}

        def is_process_specific(self):
            return self._specific

        def get_last_error(self):
            return self._last_error or None

    class WindowsBackend:
        def __init__(self, pid, resample_quality="best"):
            self._pid = pid
            self._native = ProcessLoopback(pid)
            fmt = self._native.get_format()
            assert fmt["bits_per_sample"] == 32 and fmt["sample_rate"] == 48000
            self._converter = None

        def start(self):
            self._native.start()

        def stop(self):
            self._native.stop()

        def read(self):
            return self._native.read()

        def get_format(self):
            return {"sample_rate": 48000, "channels": 2, "bits_per_sample": 32,
                    "sample_format": "float32"}

    class ProcessAudioCapture:
        """Comme core.py : un fil lit le backend, appelle on_data(data, -1), avale les erreurs."""

        def __init__(self, pid, on_data=None, resample_quality="best"):
            if resample_quality not in ("best", "medium", "fast"):
                raise ValueError(resample_quality)
            self._pid = pid
            self._on_data = on_data
            self._backend = WindowsBackend(pid=pid, resample_quality=resample_quality)
            self._thread = None
            self._stop_event = threading.Event()
            self._async_queue = queue.Queue(maxsize=100)
            self._busy = False
            self.callback_errors = 0
            self.stop_calls = 0
            self.created = time.perf_counter()   # (pour les tests : heure d'ouverture)
            with world.lock:
                world.captures.append(self)

        def start(self):
            if self._thread is not None:
                return
            self._backend.start()
            self._stop_event.clear()
            self._thread = threading.Thread(target=self._worker, name=WORKER_NAME, daemon=True)
            self._thread.start()

        def stop(self):
            self.stop_calls += 1
            self._stop_event.set()
            if self._thread is not None:
                self._thread.join(timeout=1.0)
                self._thread = None
            self._backend.stop()

        def close(self):
            self.stop()

        @property
        def is_running(self):
            return self._thread is not None and self._thread.is_alive()

        @property
        def pid(self):
            return self._pid

        @property
        def format(self):
            return self._backend.get_format()

        def get_format(self):
            return self._backend.get_format()

        def set_callback(self, callback):
            self._on_data = callback

        def read(self, timeout=1.0):
            if not self.is_running:
                raise RuntimeError("Capture is not running. Call start() first.")
            try:
                return self._async_queue.get(timeout=timeout)
            except queue.Empty:
                return None

        def _worker(self):
            while not self._stop_event.is_set():
                self._busy = True
                try:
                    data = self._backend.read()
                except Exception:
                    self._busy = False
                    time.sleep(0.001)
                    continue
                if not data:
                    self._busy = False
                    time.sleep(0.001)
                    continue
                if self._on_data is not None:
                    try:
                        self._on_data(data, -1)
                    except Exception:
                        self.callback_errors += 1
                try:
                    self._async_queue.put_nowait(data)
                except queue.Full:
                    pass
                self._busy = False
            try:
                self._async_queue.put_nowait(None)
            except queue.Full:
                pass

    native_mod.ProcessLoopback = ProcessLoopback
    package.ProcessAudioCapture = ProcessAudioCapture
    package.STANDARD_SAMPLE_RATE = 48000
    package.STANDARD_CHANNELS = 2
    package.STANDARD_FORMAT = "float32"
    package.STANDARD_SAMPLE_WIDTH = 4
    package.__version__ = "1.1.1"
    package._native = native_mod
    return {"proctap": package, "proctap._native": native_mod}


# ---------------------------------------------------------------- faux pycaw + comtypes
def make_pycaw(world: World) -> dict[str, types.ModuleType]:
    comtypes = types.ModuleType("comtypes")
    comtypes.CLSCTX_ALL = 23

    class COMError(Exception):
        pass

    def CoInitialize():
        world.com_threads.add(threading.get_ident())

    def CoInitializeEx(flags=None):
        world.com_threads.add(threading.get_ident())

    def CoUninitialize():
        world.com_threads.discard(threading.get_ident())

    comtypes.COMError, comtypes.CoInitialize = COMError, CoInitialize
    comtypes.CoInitializeEx, comtypes.CoUninitialize = CoInitializeEx, CoUninitialize

    def need_com():
        if threading.get_ident() not in world.com_threads:
            raise OSError(-2147221008, "CoInitialize n'a pas été appelé")
        if world.sessions_error:
            raise COMError(-2147023174, "Le serveur RPC n'est pas disponible")

    constants = types.ModuleType("pycaw.constants")

    class EDataFlow(enum.Enum):
        eRender = 0
        eCapture = 1
        eAll = 2
        EDataFlow_enum_count = 3

    class DEVICE_STATE(enum.Enum):
        ACTIVE = 0x00000001
        DISABLED = 0x00000002
        NOTPRESENT = 0x00000004
        UNPLUGGED = 0x00000008
        MASK_ALL = 0x0000000F

    class AudioSessionState(enum.IntEnum):
        Inactive = 0
        Active = 1
        Expired = 2

    constants.EDataFlow, constants.DEVICE_STATE = EDataFlow, DEVICE_STATE
    constants.AudioSessionState = AudioSessionState

    audiopolicy = types.ModuleType("pycaw.api.audiopolicy")

    class IAudioSessionControl2:
        pass

    class IAudioSessionManager2:
        pass

    audiopolicy.IAudioSessionControl2 = IAudioSessionControl2
    audiopolicy.IAudioSessionManager2 = IAudioSessionManager2

    class Control2:
        def __init__(self, entry):
            self._entry = entry

        def GetProcessId(self):
            need_com()
            return self._entry["pid"]

        def GetState(self):
            need_com()
            return self._entry["state"]

        def GetDisplayName(self):
            need_com()
            return self._entry["name"]

    class Control:
        def __init__(self, entry):
            self._entry = entry

        def QueryInterface(self, interface):
            assert interface is IAudioSessionControl2
            return Control2(self._entry)

    class Enumerator:
        def __init__(self, entries):
            self._entries = list(entries)

        def GetCount(self):
            need_com()
            return len(self._entries)

        def GetSession(self, index):
            need_com()
            if not 0 <= index < len(self._entries):
                raise COMError(-2147024809, "paramètre incorrect")
            return Control(self._entries[index])

    class Manager:
        def __init__(self, index):
            self._index = index

        def GetSessionEnumerator(self):
            need_com()
            with world.lock:
                return Enumerator(world.devices[self._index])

    utils = types.ModuleType("pycaw.utils")
    psutil = make_psutil(world)  # pycaw se sert de psutil pour .Process

    class AudioSession:
        def __init__(self, audio_session_control2):
            self._ctl = audio_session_control2
            self._process = None

        @property
        def Process(self):
            if self._process is None and self.ProcessId != 0:
                try:
                    self._process = psutil.Process(self.ProcessId)
                except psutil.NoSuchProcess:
                    return None
            return self._process

        @property
        def ProcessId(self):
            return self._ctl.GetProcessId()

        @property
        def State(self):
            return self._ctl.GetState()

        @property
        def DisplayName(self):
            return self._ctl.GetDisplayName()

    class AudioDevice:
        def __init__(self, id, state, properties, dev):
            self.id, self.state, self.properties, self._dev = id, state, properties, dev

        @property
        def AudioSessionManager(self):
            need_com()
            return Manager(self._dev)

    class AudioUtilities:
        @staticmethod
        def GetAudioSessionManager():
            need_com()
            return Manager(0)

        @staticmethod
        def GetAllSessions():
            sessions = []
            mgr = AudioUtilities.GetAudioSessionManager()
            enumerator = mgr.GetSessionEnumerator()
            for i in range(enumerator.GetCount()):
                ctl = enumerator.GetSession(i)
                ctl2 = ctl.QueryInterface(IAudioSessionControl2)
                sessions.append(AudioSession(ctl2))
            return sessions

        @staticmethod
        def GetAllDevices(data_flow=EDataFlow.eAll.value, device_state=DEVICE_STATE.MASK_ALL.value):
            need_com()
            assert isinstance(data_flow, int) and isinstance(device_state, int)
            world.get_all_devices_calls.append((data_flow, device_state))
            with world.lock:
                count = len(world.devices)
            return [AudioDevice(f"{{0.0.0.00000000}}.{{{i}}}", "Active", {}, i) for i in range(count)]

    utils.AudioSession, utils.AudioDevice, utils.AudioUtilities = (
        AudioSession, AudioDevice, AudioUtilities)
    package = types.ModuleType("pycaw")
    package.__path__ = []
    api = types.ModuleType("pycaw.api")
    api.__path__ = []
    api.audiopolicy = audiopolicy
    package.utils, package.constants, package.api = utils, constants, api
    return {"pycaw": package, "pycaw.utils": utils, "pycaw.constants": constants,
            "pycaw.api": api, "pycaw.api.audiopolicy": audiopolicy, "comtypes": comtypes}


# ---------------------------------------------------------------- installation
_SOURCES: list[AppAudioSource] = []


def new_source(exe: str = "Spotify.exe", rate: int = 44100, **kw) -> AppAudioSource:
    kw.setdefault("scan_interval", 0.03)
    source = AppAudioSource(exe, rate, **kw)
    _SOURCES.append(source)
    return source


@pytest.fixture(autouse=True)
def _cleanup():
    appaudio._list_jobs.clear()
    appaudio._list_last.clear()
    yield
    for source in _SOURCES:
        source.close()
    _SOURCES.clear()

    def leftovers():
        return [t.name for t in threading.enumerate()
                if t.is_alive() and (t.name.startswith("appaudio") or t.name == WORKER_NAME)]

    assert wait_until(lambda: not leftovers(), 5.0), f"fils encore vivants : {leftovers()}"


@pytest.fixture
def world(monkeypatch) -> World:
    w = World()
    w.explorer = w.spawn("explorer.exe")
    w.spawn("WTSoundboard.exe", ppid=w.explorer, pid=OWN_PID)
    modules = {"psutil": make_psutil(w)}
    modules.update(make_proctap(w))
    modules.update(make_pycaw(w))
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.setattr(appaudio, "_is_windows", lambda: True)
    monkeypatch.setattr(appaudio, "_windows_build", lambda: w.build)
    monkeypatch.setattr(appaudio, "_own_pid", lambda: OWN_PID)
    monkeypatch.setattr(appaudio, "_window_titles", lambda: {})
    return w


def attached(source: AppAudioSource, pid: int | None = None) -> bool:
    return source.attached and (pid is None or source.pids == (pid,))


def feed_and_read(world: World, source: AppAudioSource, pid: int, signal: np.ndarray,
                  rate: int, chunk: int = 480) -> np.ndarray:
    """Joue ``signal`` (48 kHz) par paquets de 10 ms et lit en face, comme un vrai mixeur."""
    block = int(round(chunk * rate / 48000))
    out = []
    for start in range(0, len(signal) - chunk + 1, chunk):
        world.pump(pid, stereo_bytes(signal[start:start + chunk]))
        out.append(source.read(block))
    return np.concatenate(out)


# ====================================================================== module et disponibilité
def test_import_is_light():
    """Importer le module ne charge ni scipy ni les bibliothèques Windows."""
    code = ("import sys; import wt_soundboard.appaudio as a; "
            "bad=[m for m in ('scipy','proctap','pycaw','psutil','comtypes','sounddevice') "
            "if m in sys.modules]; print(bad); "
            # (sur la machine Windows de fabrication, available() est vrai : on fait comme ailleurs)
            "a._is_windows = lambda: False; print(a.available())")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                          cwd=Path(__file__).resolve().parents[1], timeout=60)
    assert done.returncode == 0, done.stderr
    lines = done.stdout.strip().splitlines()
    assert lines[0] == "[]"
    assert lines[1].startswith("(False, ")


def test_available_never_raises_on_this_machine():
    """Sans faux module, sur la vraie machine (Linux ici, Windows à la fabrication) : (bool, str)."""
    ok, reason = appaudio.available()
    assert isinstance(ok, bool) and isinstance(reason, str)
    assert ok == (reason == "")


def test_tests_do_not_depend_on_the_real_system(world, monkeypatch):
    """Garde-fou : les tests « hors Windows » passent aussi là où available() est vrai."""
    assert appaudio.available() == (True, "")              # comme sur la machine de fabrication
    monkeypatch.setattr(appaudio, "_is_windows", lambda: False)
    assert appaudio.available() == (False, appaudio._MSG_NOT_WINDOWS)


def test_not_windows_fails_cleanly(monkeypatch):
    monkeypatch.setattr(appaudio, "_is_windows", lambda: False)
    ok, reason = appaudio.available()
    assert ok is False and "Windows" in reason
    assert appaudio.list_audio_apps() == []
    source = new_source("Spotify.exe")
    source.start()
    assert source.error == reason and not source.attached and not source.running
    block = source.read(256)
    assert block.dtype == np.float32 and block.shape == (256,) and not block.any()
    assert source.level == 0.0
    source.close()
    source.close()  # deux fois : sans effet


def test_available_ok(world):
    assert appaudio.available() == (True, "")


def test_available_old_windows(world):
    world.build = 19045  # Windows 10 22H2 : proc-tap y capterait TOUT le PC
    ok, reason = appaudio.available()
    assert not ok and "Windows 11" in reason
    assert appaudio.list_audio_apps() == []
    source = new_source()
    source.start()
    assert source.error == reason and not source.running
    assert world.natives == []


@pytest.mark.parametrize("missing, label", [("proctap", "proc-tap"), ("proctap._native", "proc-tap"),
                                            ("pycaw.utils", "pycaw"), ("psutil", "psutil")])
def test_available_missing_library(world, monkeypatch, missing, label):
    monkeypatch.setitem(sys.modules, missing, None)  # « import » lève alors ImportError
    ok, reason = appaudio.available()
    assert not ok and label in reason and "Retélécharge" in reason


def test_names_and_games():
    for exe in ("aces.exe", "ACES.EXE", r"C:\Jeux\WarThunder\win64\aces.exe", "aces_BE.exe",
                "launcher.exe", "GeForceNOW.exe", "GeForceNOWStreamer.exe", "gaijin_downloader.exe",
                "WarThunder.exe"):
        assert appaudio.is_game(exe), exe
    for exe in ("Spotify.exe", "chrome.exe", "vlc.exe", "Discord.exe", "", "spaces.exe"):
        assert not appaudio.is_game(exe), exe
    assert appaudio.pretty_name("Spotify.exe") == "Spotify"
    assert appaudio.pretty_name("chrome.exe") == "Google Chrome"
    assert appaudio.pretty_name("monlecteur.exe") == "Monlecteur"
    assert appaudio.pretty_name("MonLecteur.EXE") == "MonLecteur"
    assert appaudio.advice("Spotify.exe") is None
    assert "coéquipiers" in appaudio.advice("Discord.exe")
    assert "navigateur" in appaudio.advice("chrome.exe")
    assert "jeux lancés depuis" in appaudio.advice("steam.exe") and "Steam" in appaudio.advice("Steam.exe")


# ====================================================================== liste des applications
def test_list_dedup_sort_and_filters(world, monkeypatch):
    ids = spotify(world)
    world.session(ids["root"], state=0)             # deuxième session du même programme
    world.session(ids["audio"], state=1, device=1)  # et une autre sur une autre sortie
    vlc = world.spawn("vlc.exe", ppid=world.explorer)
    world.session(vlc, state=0, name="VLC media player")
    chrome = world.spawn("chrome.exe", ppid=world.explorer)
    chrome_audio = world.spawn("chrome.exe", ppid=chrome)
    world.session(chrome_audio, state=1)
    deezer = world.spawn("Deezer.exe", ppid=world.explorer)
    world.session(deezer, state=1, device=1)        # seulement sur la 2e sortie (pas celle par défaut)
    # tout ce qui ne doit PAS être proposé
    game = world.spawn("aces.exe", ppid=world.explorer)
    world.session(game, state=1)
    gfn = world.spawn("GeForceNOW.exe", ppid=world.explorer)
    world.session(gfn, state=1)
    world.session(OWN_PID, state=1)                 # cette appli
    world.session(0, state=1, name="@%SystemRoot%\\System32\\AudioSrv.Dll,-202")  # sons système
    svchost = world.spawn("svchost.exe")
    world.session(svchost, state=0)
    dead = world.spawn("foobar2000.exe", ppid=world.explorer)
    world.session(dead, state=2)                    # session terminée
    world.session(99999, state=1)                   # processus disparu
    world.session(world.explorer, state=0)          # l'explorateur (parent de cette appli)
    monkeypatch.setattr(appaudio, "_window_titles",
                        lambda: {ids["root"]: "Daft Punk - Around the World", chrome: "YouTube"})

    apps = appaudio.list_audio_apps()
    assert all(isinstance(app, AppInfo) for app in apps)
    assert [app.exe for app in apps] == ["Deezer.exe", "chrome.exe", "Spotify.exe", "vlc.exe"]
    assert [app.playing for app in apps] == [True, True, True, False]
    by_exe = {app.exe: app for app in apps}
    assert by_exe["Spotify.exe"].pid == ids["root"]
    assert by_exe["Spotify.exe"].name == "Spotify"
    assert by_exe["Spotify.exe"].title == "Daft Punk - Around the World"
    assert by_exe["chrome.exe"].pid == chrome and by_exe["chrome.exe"].title == "YouTube"
    assert by_exe["vlc.exe"].title == "VLC media player"   # à défaut de fenêtre : nom de session
    assert by_exe["Deezer.exe"].title == ""
    # pycaw a été interrogé sur les sorties actives (rendu), dans un fil où COM était prêt
    assert world.get_all_devices_calls == [(0, 1)]
    assert threading.get_ident() not in world.com_threads

    with_games = [app.exe for app in appaudio.list_audio_apps(include_games=True)]
    assert "aces.exe" in with_games and "GeForceNOW.exe" in with_games
    assert "WTSoundboard.exe" not in with_games and "svchost.exe" not in with_games


def test_list_never_raises(world, monkeypatch):
    spotify(world)
    world.sessions_error = True
    assert appaudio.list_audio_apps() == []
    world.sessions_error = False
    assert [a.exe for a in appaudio.list_audio_apps()] == ["Spotify.exe"]
    monkeypatch.setattr(appaudio, "_process_table", lambda psutil: 1 / 0)
    assert appaudio.list_audio_apps() == []


def test_list_gives_up_when_windows_hangs(world, monkeypatch):
    spotify(world)
    gate = threading.Event()
    monkeypatch.setattr(appaudio, "_LIST_TIMEOUT", 0.2)
    monkeypatch.setattr(appaudio, "_session_table", lambda *a: gate.wait(5.0) and {})
    began = time.monotonic()
    assert appaudio.list_audio_apps() == []
    assert time.monotonic() - began < 2.0
    gate.set()


def list_threads() -> int:
    return sum(t.name == "appaudio-liste" and t.is_alive() for t in threading.enumerate())


def test_list_hang_does_not_block_again_nor_pile_up_threads(world, monkeypatch):
    """Windows ne répond plus : seul le premier appel attend, un seul fil reste, puis ça repart."""
    spotify(world)
    assert [a.exe for a in appaudio.list_audio_apps()] == ["Spotify.exe"]
    assert wait_until(lambda: list_threads() == 0)
    gate = threading.Event()
    real = appaudio._session_table
    monkeypatch.setattr(appaudio, "_LIST_TIMEOUT", 0.3)
    monkeypatch.setattr(appaudio, "_session_table", lambda *a: gate.wait(20.0) and real(*a))
    began = time.perf_counter()
    first = appaudio.list_audio_apps()
    waited = time.perf_counter() - began
    assert 0.2 < waited < 2.0                             # le premier appel attend le délai…
    assert [a.exe for a in first] == ["Spotify.exe"]      # …et rend la dernière liste connue
    for _ in range(5):                                    # les suivants : tout de suite, sans nouveau fil
        began = time.perf_counter()
        assert [a.exe for a in appaudio.list_audio_apps()] == ["Spotify.exe"]
        assert time.perf_counter() - began < 0.15
        assert list_threads() == 1
    assert appaudio.list_audio_apps(include_games=True) == []   # autre liste : son propre travail
    assert list_threads() == 2
    world.spawn("vlc.exe", ppid=world.explorer)
    world.session(world.next_pid, state=1)
    gate.set()                                            # Windows répond de nouveau
    assert wait_until(lambda: list_threads() == 0)
    assert [a.exe for a in appaudio.list_audio_apps()] == ["Spotify.exe", "vlc.exe"]


def test_list_concurrent_callers_share_one_worker(world, monkeypatch):
    spotify(world)
    gate = threading.Event()
    real = appaudio._session_table
    calls = []

    def slow(*a):
        calls.append(1)
        gate.wait(5.0)
        return real(*a)

    monkeypatch.setattr(appaudio, "_session_table", slow)
    results: list[list] = []
    threads = [threading.Thread(target=lambda: results.append(appaudio.list_audio_apps()))
               for _ in range(4)]
    for t in threads:
        t.start()
    assert wait_until(lambda: len(calls) >= 1)
    time.sleep(0.05)
    assert list_threads() == 1 and len(calls) == 1
    gate.set()
    for t in threads:
        t.join(5.0)
    assert [[a.exe for a in r] for r in results] == [["Spotify.exe"]] * 4


def test_list_falls_back_to_default_output(world, monkeypatch):
    """Si la liste par sortie échoue, on prend au moins la sortie par défaut."""
    spotify(world)
    utilities = sys.modules["pycaw.utils"].AudioUtilities
    monkeypatch.setattr(utilities, "GetAllDevices", staticmethod(lambda **kw: 1 / 0))
    assert [a.exe for a in appaudio.list_audio_apps()] == ["Spotify.exe"]


def test_list_app_started_from_browser(world):
    """Cette appli ouverte depuis Chrome : Chrome reste proposé (on visera son processus de son)."""
    w = world
    chrome = w.spawn("chrome.exe", ppid=w.explorer)
    audio = w.spawn("chrome.exe", ppid=chrome)
    w.procs[OWN_PID]["ppid"] = chrome
    w.procs[OWN_PID]["create_time"] = w.clock + 5
    assert appaudio.list_audio_apps() == []       # pas encore de son ouvert
    w.session(audio, state=1)
    apps = appaudio.list_audio_apps()
    assert [a.exe for a in apps] == ["chrome.exe"] and apps[0].pid == chrome
    # mais si c'est le processus de départ lui-même qui a le son, on ne peut pas le séparer
    w.devices[0].clear()
    w.session(chrome, state=1)
    assert appaudio.list_audio_apps() == []


# ====================================================================== rééchantillonnage
@pytest.mark.parametrize("dst", [44100, 48000, 16000, 96000, 22050])
def test_resampler_is_block_invariant(dst):
    rng = np.random.default_rng(1)
    x = rng.uniform(-1, 1, 48000).astype(np.float32)
    whole = appaudio._LinearResampler(48000, dst).process(x)
    assert abs(len(whole) - 48000 * dst / 48000) <= 1
    for sizes in ([480], [1], [7, 13, 1, 480, 3], [4800, 1, 1, 1]):
        r = appaudio._LinearResampler(48000, dst)
        parts, pos, i = [], 0, 0
        while pos < len(x):
            size = sizes[i % len(sizes)]
            parts.append(r.process(x[pos:pos + size]))
            pos += size
            i += 1
        split = np.concatenate(parts)
        assert len(split) == len(whole)
        assert np.max(np.abs(split - whole)) < 1e-5


def test_resampler_identity_and_empty():
    x = sine(1000, 48000)
    r = appaudio._LinearResampler(48000, 48000)
    assert np.array_equal(np.concatenate([r.process(x[:333]), r.process(x[333:])]), x)
    assert len(r.process(np.zeros(0, dtype=np.float32))) == 0


def test_resampler_sine_48k_to_44k_has_no_seam():
    """Un sinus 48 k -> 44,1 k reste un sinus, y compris aux frontières de blocs."""
    freq, amp = 440.0, 0.5
    x = sine(48000, 48000, freq, amp)
    r = appaudio._LinearResampler(48000, 44100)
    parts, bounds, total = [], [], 0
    for start in range(0, len(x), 480):
        part = r.process(x[start:start + 480])
        parts.append(part)
        total += len(part)
        bounds.append(total)
    y = np.concatenate(parts)
    assert y.dtype == np.float32
    assert len(y) == 44100
    expected = sine(len(y), 44100, freq, amp)
    assert np.max(np.abs(y - expected)) < 1e-3            # erreur de l'interpolation linéaire
    natural = amp * 2 * np.pi * freq / 44100              # plus grand saut d'un sinus pur
    jumps = np.abs(np.diff(y))
    assert jumps.max() < natural * 1.02
    at_bounds = jumps[[b - 1 for b in bounds[:-1]]]
    assert at_bounds.max() < natural * 1.02               # rien de spécial aux frontières
    assert {len(p) for p in parts} == {441}


def test_resampler_speed_changes_are_smooth():
    x = sine(48000, 48000, 440.0, 0.5)
    r = appaudio._LinearResampler(48000, 44100)
    parts = [r.process(x[s:s + 480], 1.0 + 0.005 * np.sin(s)) for s in range(0, len(x), 480)]
    y = np.concatenate(parts)
    assert max_jump(y) < 0.5 * 2 * np.pi * 440 / 44100 * 1.05
    assert abs(len(y) - 44100) < 250


# ====================================================================== tampon tournant
def make_stream(rate: int = 44100, latency: float = 0.2, drift: float = 0.0) -> appaudio._Stream:
    stream = appaudio._Stream(rate, latency)
    stream.drift_gain = drift
    return stream


def test_stream_silence_then_fade_in_then_exact_audio():
    stream = make_stream()
    x = sine(48000, 48000)
    assert not stream.read(441).any()                     # rien reçu : silence
    stream.on_data(stereo_bytes(x[:480]), -1)
    assert not stream.read(441).any()                     # pas encore de réserve : silence
    fed = 480
    while stream.fill < stream.target:
        stream.on_data(stereo_bytes(x[fed:fed + 480]), -1)
        fed += 480
    out = []
    for _ in range(40):
        stream.on_data(stereo_bytes(x[fed:fed + 480]), -1)
        fed += 480
        out.append(stream.read(441))
    y = np.concatenate(out)
    expected = sine(len(y), 44100)
    assert abs(y[0]) < 0.01                               # entrée en fondu
    assert np.max(np.abs(y[64:] - expected[64:])) < 1e-3  # puis le son exact, sans trou
    assert max_jump(y) < 0.04
    assert stream.underruns == 0 and stream.overruns == 0


def test_stream_mono_mix_and_bad_values():
    stream = make_stream(48000)
    left = np.full(4800, 0.8, dtype=np.float32)
    right = np.full(4800, -0.2, dtype=np.float32)
    stream.on_data(stereo_bytes(left, right), -1)
    stream.on_data(b"", -1)                               # paquet vide
    stream.on_data(b"\x00" * 7, -1)                       # moins d'une image
    y = stream.read(2000)
    assert np.allclose(y[64:], 0.3, atol=1e-6)            # moyenne gauche/droite
    bad = np.array([np.nan, np.inf, -np.inf, 5.0, -5.0] * 960, dtype=np.float32)
    stream.on_data(stereo_bytes(bad) + b"\x01\x02\x03", -1)   # + octets en trop
    y = np.concatenate([stream.read(2000) for _ in range(4)])
    assert np.isfinite(y).all() and np.max(np.abs(y)) <= 1.0


def test_stream_underrun_fades_out_then_recovers():
    """Paquets en retard : fin en fondu, silence, reprise en fondu. Jamais de clic."""
    stream = make_stream(48000)
    x = np.full(48000, 0.5, dtype=np.float32)             # pire cas pour un clic : du continu
    stream.on_data(stereo_bytes(x[:4800]), -1)
    out = [stream.read(480) for _ in range(20)]           # on lit plus que ce qui est arrivé
    assert stream.underruns == 1
    y = np.concatenate(out)
    assert y[-480:].max() == 0.0                          # silence une fois vide
    assert y[0] == pytest.approx(0.5 / 64)                # entrée en fondu
    assert max_jump(y, after_silence=True) <= 0.5 / 64 + 1e-6   # montée et descente douces
    assert np.count_nonzero(y) > 4000                     # presque tout a été joué
    # les paquets en retard arrivent d'un coup
    stream.on_data(stereo_bytes(x[:4800]), -1)
    y2 = np.concatenate([stream.read(480) for _ in range(20)])
    assert y2.max() == pytest.approx(0.5) and max_jump(y2, after_silence=True) <= 0.5 / 64 + 1e-6
    assert stream.underruns == 2
    assert np.isfinite(y2).all()


@pytest.mark.parametrize("block", [1, 16, 100])
def test_stream_fade_out_spans_small_blocks(block):
    stream = make_stream(48000)
    stream.on_data(stereo_bytes(np.full(4800, 0.5, dtype=np.float32)), -1)
    y = np.concatenate([stream.read(block) for _ in range(6000 // block)])
    assert max_jump(y, after_silence=True) <= 0.5 / 64 + 1e-6 and y[-1] == 0.0


def test_stream_overflow_drops_oldest_without_click():
    """Débordement (le mixeur ne lit plus) : on garde le plus récent, sans clic à la reprise."""
    stream = make_stream(48000, 0.2)
    assert stream.capacity == 9600
    total = 51 * 480
    x = np.linspace(0.2, 0.8, total).astype(np.float32)   # une pente douce : on sait ce qui est joué
    packets = [stereo_bytes(x[i * 480:(i + 1) * 480]) for i in range(51)]
    for packet in packets[:8]:                            # on amorce la lecture
        stream.on_data(packet, -1)
    first = stream.read(480)
    assert first.max() == pytest.approx(float(x[479]))
    for packet in packets[8:]:                            # le lecteur s'arrête : 430 ms arrivent
        stream.on_data(packet, -1)
        assert stream.fill <= stream.capacity
    assert stream.overruns >= 1 and stream.underruns == 0
    y = np.concatenate([first] + [stream.read(480) for _ in range(30)])
    assert np.isfinite(y).all()
    assert max_jump(y, after_silence=True) <= 0.8 / 64 + 1e-4   # pas de clic malgré la coupe
    assert y.max() == pytest.approx(0.8, abs=5e-3)        # le plus récent est bien joué…
    after = y[480:]
    assert np.count_nonzero(after) <= stream.capacity     # …sans retard : au plus un tampon
    skipped = (after > 0.35) & (after < 0.5)              # le milieu, trop vieux, a été jeté
    assert not skipped.any() or np.count_nonzero(skipped) < 200


@pytest.mark.parametrize("stall", [14, 15, 20, 37, 80])
def test_stream_overflow_keeps_a_full_reserve(stall):
    """Après un débordement il reste une vraie réserve : un paquet en retard ne fait pas de trou."""
    stream = make_stream(44100, 0.2)
    x = sine(48000 * 4, 48000, 440.0, 0.5)
    packets = [stereo_bytes(x[i * 480:(i + 1) * 480]) for i in range(len(x) // 480)]
    i = 0
    for _ in range(100):                                  # lecture normale
        stream.on_data(packets[i], -1)
        i += 1
        stream.read(441)
    for _ in range(stall):                                # le mixeur ne lit plus : ça déborde
        stream.on_data(packets[i], -1)
        i += 1
        assert stream.fill <= stream.capacity
    assert stream.overruns >= 1
    assert stream.target <= stream.fill <= stream.capacity   # une réserve entière (80 ms visés)
    out = [stream.read(441), stream.read(441)]            # reprise : un paquet arrive 10 ms en retard…
    stream.on_data(packets[i], -1)
    stream.on_data(packets[i + 1], -1)                    # …puis rattrape
    i += 2
    for _ in range(60):
        stream.on_data(packets[i], -1)
        i += 1
        out.append(stream.read(441))
    y = np.concatenate(out)
    assert stream.underruns == 0                          # pas de second trou
    assert np.count_nonzero(y == 0.0) < 20                # (les passages par zéro du sinus)
    assert max_jump(y) < 0.5 * 2 * np.pi * 440 / 44100 * 1.05   # coupe en fondu, sans clic
    # ce qui est joué après la coupe est bien le son le plus récent, dans l'ordre
    tail = y[-4410:]
    expected = appaudio._LinearResampler(48000, 44100).process(x[:i * 480])
    assert np.max(np.abs(tail - expected[-(stream.fill + 4410):][:4410])) < 2e-3


def test_stream_overflow_reports_real_fill_to_drift_correction():
    stream = make_stream(44100, 0.2, appaudio._DRIFT_GAIN)
    packet = stereo_bytes(sine(480, 48000))
    for _ in range(10):
        stream.on_data(packet, -1)
    stream.read(441)
    for _ in range(40):
        stream.on_data(packet, -1)
        if stream.overruns:
            break
    assert stream.overruns == 1
    assert stream._fill_avg == pytest.approx(stream.fill, abs=1.0)   # le remplissage réel


def test_stream_one_huge_packet():
    stream = make_stream(44100, 0.2)
    stream.on_data(stereo_bytes(sine(48000 * 3, 48000)), -1)   # 3 s d'un coup
    assert stream.fill <= stream.capacity
    y = np.concatenate([stream.read(441) for _ in range(40)])
    assert np.isfinite(y).all() and np.max(np.abs(y)) <= 0.5 + 1e-6
    assert max_jump(y) < 0.04


def test_stream_huge_packet_while_playing_has_no_click():
    """Un énorme paquet arrive en pleine lecture : l'ancien son sort en fondu, le nouveau entre en fondu."""
    stream = make_stream(48000, 0.2)
    low = stereo_bytes(np.full(480, 0.2, dtype=np.float32))
    for _ in range(10):
        stream.on_data(low, -1)
    out = [stream.read(480) for _ in range(3)]
    assert out[-1][-1] == pytest.approx(0.2)
    stream.on_data(stereo_bytes(np.full(48000, 0.8, dtype=np.float32)), -1)   # 1 s d'un coup
    assert stream.overruns == 1 and stream.fill <= stream.capacity
    out += [stream.read(480) for _ in range(6)]
    y = np.concatenate(out)
    assert y[-1] == pytest.approx(0.8)
    assert max_jump(y, after_silence=True) <= 0.8 / 64 + 1e-6


@pytest.mark.parametrize("frames", [0, 1, 8192, 20000])
def test_stream_any_block_size_is_safe(frames):
    """Blocs vides, minuscules ou plus grands que le tampon : toujours la bonne taille, jamais d'erreur."""
    stream = make_stream(48000, 0.2)
    packet = stereo_bytes(sine(480, 48000))
    for _ in range(60):
        stream.on_data(packet, -1)
        block = stream.read(frames)
        assert block.shape == (frames,) and block.dtype == np.float32
        assert np.isfinite(block).all() and (frames == 0 or np.max(np.abs(block)) <= 0.5 + 1e-6)
    source = AppAudioSource("Spotify.exe", 48000)
    assert source.read(-5).shape == (0,) and source.read(0).shape == (0,)


def simulate(drift: float, gain: float, seconds: float = 180.0, block: int = 441,
             rate: int = 44100) -> appaudio._Stream:
    """L'application tourne ``drift`` fois plus vite (ou moins vite) que le faux micro."""
    stream = make_stream(rate, 0.2, gain)
    period = block / rate
    owed = 0.0
    chunk = np.zeros(600, dtype=np.float32)
    for _ in range(int(seconds / period)):
        owed += 48000 * period * (1.0 + drift)
        n = int(owed)
        owed -= n
        stream.on_data(stereo_bytes(chunk[:n]), -1)
        stream.read(block)
    return stream


@pytest.mark.parametrize("drift", [0.002, -0.002, 0.0001, -0.0001])
def test_stream_clock_drift_is_absorbed(drift):
    stream = simulate(drift, appaudio._DRIFT_GAIN)
    assert stream.overruns == 0 and stream.underruns == 0
    assert stream.capacity * 0.1 < stream.fill < stream.capacity * 0.9


def test_stream_without_correction_drift_glitches():
    """Témoin : sans correction, la même dérive finit par déborder ou par manquer de son."""
    assert simulate(0.002, 0.0).overruns > 0
    assert simulate(-0.002, 0.0).underruns > 0


@pytest.mark.parametrize("block, rate", [(64, 48000), (480, 48000), (441, 44100), (1024, 44100),
                                         (4096, 48000)])
def test_stream_block_sizes_play_without_gaps(block, rate):
    """Le lecteur et la capture ne vont pas au même rythme : pas de trou une fois lancé."""
    stream = make_stream(rate, 0.2, appaudio._DRIFT_GAIN)
    x = sine(48000 * 6, 48000, 440.0, 0.5)
    events = sorted([(i * 0.010, 0, i) for i in range(len(x) // 480)]
                    + [(0.0005 + i * block / rate, 1, i) for i in range(int(6.0 * rate / block))])
    out = []
    for _when, kind, i in events:
        if kind == 0:
            stream.on_data(stereo_bytes(x[i * 480:(i + 1) * 480]), -1)
        else:
            out.append(stream.read(block))
    y = np.concatenate(out)
    assert stream.underruns == 0 and stream.overruns == 0
    started = int(np.flatnonzero(y)[0])
    body = y[started + 64:]
    assert len(body) > rate * 4
    assert max_jump(body) < 0.5 * 2 * np.pi * 440 / rate * 1.05   # un sinus propre, sans saut
    rms = float(np.sqrt(np.mean(body[:rate * 4] ** 2)))
    assert rms == pytest.approx(0.5 / np.sqrt(2), rel=0.02)


def test_stream_concurrent_read_and_write():
    """Un fil écrit pendant qu'un autre lit : pas d'erreur, pas de valeur folle."""
    stream = make_stream(44100, 0.2, appaudio._DRIFT_GAIN)
    x = sine(480 * 50, 48000, 440.0, 0.5)
    packets = [stereo_bytes(x[i * 480:(i + 1) * 480]) for i in range(50)]
    stop = threading.Event()
    errors: list[BaseException] = []
    counts = {"w": 0, "r": 0}

    def writer():
        try:
            while not stop.is_set():
                stream.on_data(packets[counts["w"] % 50], -1)
                counts["w"] += 1
                time.sleep(0.0002)  # comme en vrai : la capture ne tourne pas en boucle serrée
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    def reader():
        try:
            while not stop.is_set():
                for size in (441, 1, 64, 1024):
                    block = stream.read(size)
                    assert block.shape == (size,) and block.dtype == np.float32
                    assert np.isfinite(block).all() and np.max(np.abs(block)) <= 0.5 + 1e-5
                    counts["r"] += 1
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=writer), threading.Thread(target=reader)]
    for t in threads:
        t.start()
    wait_until(lambda: errors or (counts["w"] > 500 and counts["r"] > 500), 20.0)
    stop.set()
    for t in threads:
        t.join(5.0)
    assert not errors, errors
    assert counts["w"] > 500 and counts["r"] > 500
    assert 0 <= stream.fill <= stream.capacity


# ====================================================================== la source complète
def test_source_waits_for_absent_app(world):
    source = new_source("Spotify.exe")
    source.start()
    assert wait_until(lambda: world.process_iter_calls >= 3)
    assert source.running and not source.attached and source.error is None
    assert "attente" in source.status and "Spotify" in source.status
    assert not source.read(441).any()
    assert world.natives == []                            # aucune capture ouverte pour rien
    source.close()
    assert not source.running and source.status == "Musique arrêtée."


def test_source_empty_name(world):
    source = new_source("")
    source.start()
    assert not source.running and "Aucune application" in source.error


def test_source_name_forms(world):
    """Chemin complet, casse différente ou nom sans « .exe » : c'est le même programme."""
    ids = spotify(world)
    for text in (r"C:\Users\moi\AppData\Roaming\Spotify\Spotify.exe", "SPOTIFY.EXE", "Spotify"):
        source = new_source(text)
        assert source.exe.lower() == "spotify.exe" and source.name == "Spotify"
        source.start()
        assert wait_until(lambda: attached(source, ids["root"])), text
        source.close()


def test_plan_when_the_app_closes_meanwhile(world):
    """Le programme se ferme entre deux regards : pas d'erreur, juste rien à capter."""
    ids = spotify(world)
    psutil = sys.modules["psutil"]
    table = appaudio._process_table(psutil)
    assert table[0].name == "System Idle Process" and table[ids["root"]].born > 0
    world.kill(ids["root"])
    plan = appaudio._plan(psutil, table, "Spotify.exe", own_pid=OWN_PID, allow_game=False,
                          audio=lambda: None)
    assert plan.targets == {} and plan.error is None


def test_plan_survives_unknown_creation_times(world):
    """Heures de création illisibles : on retrouve quand même un seul arbre par lancement."""
    ids = spotify(world)
    psutil = sys.modules["psutil"]
    table = appaudio._process_table(psutil)
    table[ids["root"]] = appaudio._Proc(ids["root"], "Spotify.exe", 0.0)   # inconnue : triée en dernier
    plan = appaudio._plan(psutil, table, "spotify.exe", own_pid=OWN_PID, allow_game=False,
                          audio=lambda: None)
    assert list(plan.targets) == [ids["root"]] and plan.roots == [ids["root"]]


def test_source_captures_only_the_app(world):
    """Le son de Spotify (sorti par un processus enfant) passe ; celui du jeu ne passe JAMAIS."""
    ids = spotify(world)
    game = world.spawn("aces.exe", ppid=world.explorer)
    source = new_source("spotify.EXE", 48000)             # la casse du nom ne compte pas
    source.start()
    assert wait_until(lambda: attached(source, ids["root"]))   # on vise le processus de départ
    assert source.error is None and source.status == "Spotify : branché, tes coéquipiers entendent la musique."
    native = world.started()[0]
    assert native._pid == ids["root"] and native.is_process_specific()

    loud = stereo_bytes(np.full(480, 0.9, dtype=np.float32))
    for _ in range(30):
        assert world.play(game, loud) == 0                # aucune capture ne prend le jeu
    assert wait_until(world.drained)
    assert not np.concatenate([source.read(480) for _ in range(30)]).any()
    assert source.level == 0.0

    x = sine(48000, 48000, 440.0, 0.4)
    y = feed_and_read(world, source, ids["audio"], x, 48000)
    assert source.level == pytest.approx(0.4, abs=0.05)
    body = y[np.flatnonzero(y)[0] + 64:]
    assert len(body) > 30000
    assert float(np.sqrt(np.mean(body ** 2))) == pytest.approx(0.4 / np.sqrt(2), rel=0.03)
    assert np.max(np.abs(body)) <= 0.4 + 1e-4             # et rien du jeu (0,9) dedans
    assert wait_until(lambda: source.level == 0.0, 3.0)   # le vumètre retombe tout seul


def test_source_sine_48k_to_44k_through_the_whole_chain(world, monkeypatch):
    monkeypatch.setattr(appaudio, "_DRIFT_GAIN", 0.0)     # pour comparer au sinus exact
    ids = spotify(world)
    source = new_source("Spotify.exe", 44100)
    source.start()
    assert wait_until(lambda: attached(source))
    x = sine(48000 * 2, 48000, 440.0, 0.5)
    y = feed_and_read(world, source, ids["audio"], x, 44100)
    first = int(np.flatnonzero(y)[0]) // 441 * 441        # la lecture commence à un début de bloc
    assert not y[:first].any()
    body = y[first:]
    expected = sine(len(body), 44100, 440.0, 0.5)
    assert np.max(np.abs(body[64:] - expected[64:])) < 1e-3
    assert max_jump(y) < 0.5 * 2 * np.pi * 440 / 44100 * 1.02
    stream = source._streams[0]
    assert stream.underruns == 0 and stream.overruns == 0


def test_source_follows_restart_with_new_pid(world):
    ids = spotify(world)
    source = new_source("Spotify.exe", 48000)
    source.start()
    assert wait_until(lambda: attached(source, ids["root"]))
    first_capture = world.captures[0]
    world.kill(ids["root"])                               # Spotify fermé
    assert wait_until(lambda: not source.attached)
    assert first_capture.stop_calls >= 1 and not first_capture.is_running
    assert source.error is None and "attente" in source.status
    assert not source.read(480).any()

    again = spotify(world)                                # relancé : autres numéros
    assert again["root"] != ids["root"]
    assert wait_until(lambda: attached(source, again["root"]))
    y = feed_and_read(world, source, again["audio"], sine(24000, 48000, 440.0, 0.3), 48000)
    assert np.max(np.abs(y)) == pytest.approx(0.3, abs=0.01)
    assert len(world.started()) == 1                      # une seule capture ouverte à la fois


def test_source_detects_reused_pid(world):
    ids = spotify(world)
    source = new_source("Spotify.exe")
    source.start()
    assert wait_until(lambda: attached(source, ids["root"]))
    with world.lock:                                      # fermé puis relancé avec le MÊME numéro
        world.procs[ids["root"]]["create_time"] += 500.0
        for key in ("gpu", "audio", "render", "crash", "extra"):
            world.procs[ids[key]]["create_time"] += 500.0
    assert wait_until(lambda: len(world.captures) == 2 and attached(source, ids["root"]))
    assert world.captures[0].stop_calls >= 1


def test_source_two_launches_are_mixed(world):
    a = world.spawn("vlc.exe", ppid=world.explorer)
    b = world.spawn("vlc.exe", ppid=world.explorer)
    source = new_source("vlc.exe", 48000)
    source.start()
    assert wait_until(lambda: sorted(source.pids) == [a, b])
    for _ in range(20):
        world.play(a, stereo_bytes(np.full(480, 0.3, dtype=np.float32)))
        world.play(b, stereo_bytes(np.full(480, 0.9, dtype=np.float32)))
        assert wait_until(world.drained)
    y = np.concatenate([source.read(480) for _ in range(10)])
    assert y.max() == pytest.approx(1.0)                  # 0,3 + 0,9 écrêté à 1
    assert np.max(np.abs(y)) <= 1.0


def test_source_refuses_system_wide_fallback(world):
    """Si Windows ne donne que « tout le PC », on ne démarre RIEN (le jeu partirait au micro)."""
    ids = spotify(world)
    game = world.spawn("aces.exe", ppid=world.explorer)
    world.force_system_wide = True
    source = new_source("Spotify.exe", 48000)
    source.start()
    # machine lente (Windows de la CI) : on attend le message final, pas le premier venu
    assert wait_until(lambda: "tout le son du PC" in (source.error or "")
                      and len(world.natives) >= 3, 10.0), source.error
    assert not source.attached
    assert world.started() == []                          # jamais démarrée
    assert world.play(game, stereo_bytes(np.ones(480, dtype=np.float32))) == 0
    assert not source.read(480).any()
    count = len(world.natives)
    time.sleep(0.3)
    assert len(world.natives) == count == 3               # trois essais, puis on n'insiste plus
    assert source.running and "Windows 11" in source.error
    assert ids["root"] in {n._pid for n in world.natives}


def test_source_unknown_library_internals_are_refused(world, monkeypatch):
    """Si on ne peut pas vérifier que la capture est ciblée, on refuse aussi."""
    spotify(world)
    capture_class = sys.modules["proctap"].ProcessAudioCapture
    original = capture_class.__init__

    def init(self, pid, on_data=None, resample_quality="best"):
        original(self, pid, on_data, resample_quality)
        self._backend = object()                          # autre version de la bibliothèque

    monkeypatch.setattr(capture_class, "__init__", init)
    source = new_source("Spotify.exe")
    source.start()
    assert wait_until(lambda: source.error is not None)
    assert not source.attached and world.started() == []


def test_source_retries_after_errors(world):
    ids = spotify(world)
    world.init_error = True
    source = new_source("Spotify.exe")
    source.start()
    assert wait_until(lambda: source.error is not None)
    assert "Je réessaie" in source.error and "Spotify" in source.error and not source.attached
    world.init_error = False
    world.start_error = True
    assert wait_until(lambda: len(world.natives) >= 1)
    assert not source.attached
    world.start_error = False
    assert wait_until(lambda: attached(source, ids["root"]), 8.0)
    assert source.error is None


def test_source_search_error_is_said_simply(world, monkeypatch):
    """Une panne imprévue pendant la recherche du programme : une phrase simple, sans nom
    d'erreur technique, et la recherche reprend toute seule."""
    psutil = sys.modules["psutil"]
    real_iter = psutil.process_iter
    broken = {"on": True}

    def flaky(*args, **kwargs):
        if broken["on"]:
            raise OSError("accès refusé")
        return real_iter(*args, **kwargs)

    monkeypatch.setattr(psutil, "process_iter", flaky)
    source = new_source("Spotify.exe")
    source.start()
    assert wait_until(lambda: source.error is not None)
    assert source.error == "Je n'arrive pas à trouver Spotify pour l'instant. Je réessaie tout seul."
    assert "OSError" not in source.status
    broken["on"] = False
    ids = spotify(world)
    assert wait_until(lambda: attached(source, ids["root"]), 8.0)
    assert source.error is None
    source.close()


def test_source_retry_waits_longer_each_time(world):
    spotify(world)
    world.init_error = True
    calls: list[float] = []
    capture_class = sys.modules["proctap"].ProcessAudioCapture
    original = capture_class.__init__

    def init(self, pid, on_data=None, resample_quality="best"):
        calls.append(time.monotonic())
        original(self, pid, on_data, resample_quality)

    capture_class.__init__ = init
    try:
        source = new_source("Spotify.exe", scan_interval=0.05)
        source.start()
        assert wait_until(lambda: len(calls) >= 4, 8.0)
        source.close()
    finally:
        capture_class.__init__ = original
    gaps = np.diff(calls[:4])
    assert gaps[2] > gaps[0] * 1.5                        # de plus en plus espacé


@pytest.mark.parametrize("exe", ["aces.exe", "GeForceNOW.exe", "launcher.exe"])
def test_source_refuses_the_game(world, exe):
    game = world.spawn(exe, ppid=world.explorer)
    world.session(game, state=1)
    source = new_source(exe)
    source.start()
    assert wait_until(lambda: source.error is not None)
    assert "jeu" in source.error and not source.attached and world.natives == []
    source.close()
    allowed = new_source(exe, allow_game=True)            # sauf si on le demande exprès
    allowed.start()
    assert wait_until(lambda: attached(allowed, game))


def test_source_refuses_itself(world):
    source = new_source("WTSoundboard.exe")
    source.start()
    assert wait_until(lambda: source.error is not None)
    assert "elle-même" in source.error and world.natives == []


def test_source_game_started_from_the_app(world):
    """Le jeu lancé depuis le programme choisi : on ne vise que le processus qui a le son."""
    w = world
    steam = w.spawn("steam.exe", ppid=w.explorer)
    helper = w.spawn("steam.exe", ppid=steam)             # celui qui sort le son de Steam
    game = w.spawn("aces.exe", ppid=steam)
    source = new_source("steam.exe", 48000)
    source.start()
    assert wait_until(lambda: w.process_iter_calls >= 3)
    assert not source.attached and source.error is None and w.natives == []   # pas de son ouvert
    w.session(helper, state=1)
    assert wait_until(lambda: attached(source, helper))
    assert threading.get_ident() not in w.com_threads     # COM préparé dans le fil de surveillance
    loud = stereo_bytes(np.full(480, 0.9, dtype=np.float32))
    assert w.play(game, loud) == 0                        # le jeu n'est pas capté
    y = feed_and_read(w, source, helper, sine(24000, 48000, 440.0, 0.3), 48000)
    assert 0.25 < np.max(np.abs(y)) <= 0.3 + 1e-4
    # si c'est le processus de départ qui a le son, impossible de séparer : refus clair
    w.devices[0].clear()
    w.session(steam, state=1)
    assert wait_until(lambda: source.error is not None and not source.attached)
    assert "jeu a été lancé depuis" in source.error
    # le jeu fermé : tout redevient simple, on vise le processus de départ
    w.kill(game)
    assert wait_until(lambda: attached(source, steam))
    assert source.error is None


def test_source_app_started_from_the_browser(world):
    """Cette appli ouverte depuis Chrome : sans liste des sons ouverts, on refuse avec un conseil."""
    w = world
    chrome = w.spawn("chrome.exe", ppid=w.explorer)
    audio = w.spawn("chrome.exe", ppid=chrome)
    w.procs[OWN_PID]["ppid"] = chrome
    w.procs[OWN_PID]["create_time"] = w.clock + 5
    w.session(audio, state=1)
    w.sessions_error = True                               # pycaw en panne
    source = new_source("chrome.exe")
    source.start()
    assert wait_until(lambda: source.error is not None)
    assert "ouverte depuis Google Chrome" in source.error and "rouvre-la" in source.error
    assert w.natives == []
    w.sessions_error = False                              # pycaw répond : on vise le bon processus
    assert wait_until(lambda: attached(source, audio))
    assert source.error is None


def test_source_reopens_a_silent_capture(world, monkeypatch):
    """Rien reçu depuis longtemps : on rouvre la capture (au cas où elle serait morte)."""
    ids = spotify(world)
    monkeypatch.setattr(appaudio, "_IDLE_REOPEN", 0.15)
    source = new_source("Spotify.exe", 48000)
    source.start()
    assert wait_until(lambda: len(world.captures) >= 3)   # rouverte plusieurs fois, faute de son
    assert len(world.started()) <= 1
    assert all(c.stop_calls >= 1 for c in world.captures[:2])
    monkeypatch.setattr(appaudio, "_IDLE_REOPEN", 30.0)
    assert wait_until(lambda: attached(source, ids["root"]))
    time.sleep(0.1)
    count = len(world.captures)
    began = time.monotonic()
    while time.monotonic() - began < 0.5:                 # du son arrive : on ne touche à rien
        world.play(ids["audio"], stereo_bytes(np.zeros(480, dtype=np.float32)))
        time.sleep(0.005)
    assert len(world.captures) == count


# ---------------------------------------------------------------- ouvrir une capture fige Python
def test_fake_constructor_keeps_python_frozen(world):
    """Le faux proc-tap fait comme le vrai : pendant l'ouverture, aucun autre fil Python ne tourne."""
    if not gil_hold_works():
        pytest.skip("impossible de garder le verrou de Python sur cette machine")
    pid = world.spawn("vlc.exe", ppid=world.explorer)
    world.init_hold = 0.15
    ticks: list[float] = []
    stop = threading.Event()

    def tick() -> None:
        while not stop.is_set():
            ticks.append(time.perf_counter())
            time.sleep(0.002)

    thread = threading.Thread(target=tick)
    thread.start()
    time.sleep(0.1)
    began = time.perf_counter()
    sys.modules["proctap"].ProcessAudioCapture(pid, on_data=None)
    took = time.perf_counter() - began
    time.sleep(0.1)
    stop.set()
    thread.join()
    during = [t for t in ticks if began + 0.02 < t < began + took - 0.02]
    assert took >= 0.12 and len(during) <= 2
    assert len([t for t in ticks if t < began]) >= 3      # avant et après, le fil tournait bien
    assert len([t for t in ticks if t > began + took]) >= 3


@pytest.mark.parametrize("case", ["en pause", "pycaw en panne", "aucun son ouvert"])
def test_paused_app_is_opened_only_once(world, monkeypatch, case):
    """Appli ouverte mais muette : UNE ouverture de capture, jamais de réouverture « pour voir ».

    Chaque ouverture fige Python (donc le rappel audio du faux micro) : on mesure ce trou avec
    un fil qui imite le rappel audio, et on vérifie qu'il n'arrive qu'une fois.
    """
    ids = spotify(world)
    if case == "en pause":
        world.devices[0][0]["state"] = 0
    elif case == "pycaw en panne":
        world.sessions_error = True                       # on ne peut pas savoir si ça joue
    else:
        world.devices[0].clear()
    world.init_hold = 0.2                                 # Windows met 200 ms à préparer la capture
    monkeypatch.setattr(appaudio, "_IDLE_REOPEN", 0.1)
    source = new_source("Spotify.exe")
    stamps: list[float] = []
    stop = threading.Event()

    def audio_callback() -> None:                         # comme le mixeur : un read() toutes les 5 ms
        while not stop.is_set():
            source.read(221)
            stamps.append(time.perf_counter())
            time.sleep(0.005)

    reader = threading.Thread(target=audio_callback)
    reader.start()
    try:
        time.sleep(0.05)
        source.start()
        assert wait_until(lambda: attached(source, ids["root"]))
        time.sleep(1.0)                                   # dix fois le délai de silence
    finally:
        stop.set()
        reader.join(5.0)
    assert len(world.captures) == 1 and source.open_count == 1
    assert source.attached and source.error is None
    assert source.last_open_seconds >= 0.15
    if gil_hold_works():
        gaps = np.diff(stamps)
        assert gaps.max() >= 0.15                         # le trou existe bien pendant l'ouverture…
        assert np.count_nonzero(gaps > 0.12) <= 1         # …mais une seule fois


def test_dead_capture_is_reopened_less_and_less_often(world, monkeypatch):
    """Windows dit que l'appli joue mais rien n'arrive : on rouvre, en espaçant les essais."""
    ids = spotify(world)                                  # la session est à l'état « joue »
    monkeypatch.setattr(appaudio, "_IDLE_REOPEN", 0.1)
    source = new_source("Spotify.exe", 48000)
    source.start()
    assert wait_until(lambda: len(world.captures) >= 4, 10.0)
    gaps = np.diff([c.created for c in world.captures[:4]])
    # 0,1 s puis 0,2 puis 0,4… (marge : sous Windows l'horloge de Python avance par pas de 16 ms)
    assert gaps[0] >= 0.08 and gaps[1] >= 0.17 and gaps[2] >= 0.36
    assert len(world.started()) <= 1 and all(c.stop_calls >= 1 for c in world.captures[:3])
    # du son arrive enfin : la capture est bonne, on repart du délai normal
    count = len(world.captures)
    packet = stereo_bytes(np.zeros(480, dtype=np.float32))
    began = time.monotonic()
    while time.monotonic() - began < 0.25:
        world.play(ids["audio"], packet)
        time.sleep(0.005)
    assert len(world.captures) == count                   # tant que du son arrive : on ne touche à rien
    assert wait_until(lambda: len(world.captures) == count + 1, 0.6)   # (sinon : 0,8 s au moins)


def test_dead_capture_reopen_delay_is_capped(world, monkeypatch):
    spotify(world)
    monkeypatch.setattr(appaudio, "_IDLE_REOPEN", 0.05)
    monkeypatch.setattr(appaudio, "_IDLE_REOPEN_MAX", 0.1)
    source = new_source("Spotify.exe")
    source.start()
    began = time.monotonic()
    assert wait_until(lambda: len(world.captures) >= 7, 2.5)   # sans plafond : plus de 3 s
    gaps = np.diff([c.created for c in world.captures[:7]])
    assert gaps[1:].min() >= 0.08 and time.monotonic() - began >= 0.45


def test_silent_second_launch_is_not_reopened(world, monkeypatch):
    """Deux lancements dont un seul joue : le muet n'est pas rouvert parce que « le programme joue »."""
    a = world.spawn("vlc.exe", ppid=world.explorer)
    b = world.spawn("vlc.exe", ppid=world.explorer)
    world.session(a, state=1)
    world.session(b, state=0)
    monkeypatch.setattr(appaudio, "_IDLE_REOPEN", 0.1)
    source = new_source("vlc.exe", 48000)
    source.start()
    assert wait_until(lambda: sorted(source.pids) == [a, b])
    packet = stereo_bytes(sine(480, 48000))
    began = time.monotonic()
    while time.monotonic() - began < 0.8:
        world.play(a, packet)
        source.read(480)
        time.sleep(0.005)
    assert len(world.captures) == 2 and sorted(source.pids) == [a, b]


def test_slow_failed_open_is_not_retried(world, monkeypatch):
    """Une ouverture ratée qui a duré longtemps (Python figé tout ce temps) : un seul essai."""
    spotify(world)
    world.force_system_wide = True
    world.init_hold = 0.12
    monkeypatch.setattr(appaudio, "_SLOW_OPEN", 0.1)
    source = new_source("Spotify.exe")
    source.start()
    assert wait_until(lambda: source.error is not None)
    time.sleep(0.4)
    assert len(world.natives) == 1 and world.started() == []
    assert "tout le son du PC" in source.error and source.open_count == 1


# ---------------------------------------------------------------- même programme lancé plein de fois
def webviews(world: World, count: int) -> list[int]:
    """``count`` programmes ayant chacun leur msedgewebview2.exe (Teams, Widgets, Outlook…)."""
    pids = []
    for index in range(count):
        host = world.spawn(f"hote{index}.exe", ppid=world.explorer)
        pids.append(world.spawn("msedgewebview2.exe", ppid=host))
    return pids


@pytest.mark.parametrize("count", [6, 12])
def test_many_launches_the_playing_one_is_captured(world, count):
    """Plus de lancements qu'on ne peut en suivre : celui qui joue passe d'abord."""
    pids = webviews(world, count)
    world.session(pids[-1], state=1)                      # seul le plus récent joue
    world.session(pids[1], state=0)                       # un autre a du son ouvert, en pause
    source = new_source("msedgewebview2.exe", 48000)
    source.start()
    assert wait_until(lambda: pids[-1] in source.pids)
    assert len(source.pids) == appaudio._MAX_CAPTURES and pids[1] in source.pids
    assert source.error is None
    y = feed_and_read(world, source, pids[-1], sine(24000, 48000, 440.0, 0.3), 48000)
    assert np.max(np.abs(y)) == pytest.approx(0.3, abs=0.01)


def test_many_launches_keep_current_captures(world):
    """On ne rouvre pas de capture pour rien quand l'ordre de préférence change."""
    pids = webviews(world, 6)
    source = new_source("msedgewebview2.exe", 48000)
    source.start()
    assert wait_until(lambda: len(source.pids) == 4)
    assert sorted(source.pids) == pids[:4]                # personne n'a de son : les plus anciens
    time.sleep(0.15)
    assert len(world.captures) == 4
    entry = world.session(pids[5], state=1)               # le sixième se met à jouer
    assert wait_until(lambda: pids[5] in source.pids)
    assert len(world.captures) == 5 and len(source.pids) == 4   # une seule ouverture de plus
    assert len(set(source.pids) & set(pids[:4])) == 3
    entry["state"] = 0                                    # il se tait : on ne revient pas en arrière
    time.sleep(0.15)
    assert len(world.captures) == 5 and pids[5] in source.pids
    world.devices[0].remove(entry)                        # même quand son son est refermé
    time.sleep(0.2)
    assert len(world.captures) == 5 and pids[5] in source.pids


def test_many_launches_without_pycaw_keep_the_oldest(world):
    pids = webviews(world, 6)
    world.session(pids[-1], state=1)
    world.sessions_error = True
    source = new_source("msedgewebview2.exe")
    source.start()
    assert wait_until(lambda: len(source.pids) == 4)
    time.sleep(0.15)
    assert sorted(source.pids) == pids[:4] and len(world.captures) == 4 and source.error is None


def test_plan_does_not_capture_a_child_twice(world):
    """Deux processus avec du son dont l'un est l'enfant de l'autre : on ne vise que le parent."""
    w = world
    steam = w.spawn("steam.exe", ppid=w.explorer)
    helper = w.spawn("steam.exe", ppid=steam, pid=9000)
    sub = w.spawn("steam.exe", ppid=helper, pid=8000)     # numéro plus petit que celui de son parent
    w.spawn("aces.exe", ppid=steam)
    psutil = sys.modules["psutil"]
    table = appaudio._process_table(psutil)
    state = appaudio._Audio(frozenset({helper, sub}), frozenset({sub}))
    plan = appaudio._plan(psutil, table, "steam.exe", own_pid=OWN_PID, allow_game=False,
                          audio=lambda: state)
    assert plan.error is None and list(plan.targets) == [helper]
    assert plan.members[helper] == {helper, sub}


# ---------------------------------------------------------------- jeu lancé pendant la capture
def test_game_launched_from_the_captured_app_is_cut_at_once(world, monkeypatch):
    """Steam choisi, puis « Jouer » : la capture est coupée sans attendre le regard suivant."""
    w = world
    monkeypatch.setattr(appaudio, "_GUARD_INTERVAL", 0.03)
    steam = w.spawn("steam.exe", ppid=w.explorer)
    w.session(steam, state=1)
    source = new_source("steam.exe", 48000, scan_interval=4.0)
    source.start()
    assert wait_until(lambda: attached(source, steam))
    feed_and_read(w, source, steam, sine(9600, 48000, 440.0, 0.3), 48000)
    scans = w.process_iter_calls                          # le prochain regard complet est dans 4 s
    game = w.spawn("aces.exe", ppid=steam)
    began = time.monotonic()
    assert wait_until(lambda: not source.attached, 2.0)
    assert time.monotonic() - began < 2.0
    assert w.started() == [] and w.captures[0].stop_calls == 1
    assert w.play(game, stereo_bytes(np.full(480, 0.9, dtype=np.float32))) == 0
    assert wait_until(lambda: source.error is not None and "jeu a été lancé depuis Steam" in source.error)
    assert w.process_iter_calls == scans + 1              # un regard complet a suivi tout de suite
    source.read(480)                                      # la fin en fondu
    assert not source.read(480).any()


def test_capture_cut_while_playing_fades_out(world, monkeypatch):
    """La capture est coupée en pleine musique (jeu lancé depuis le programme) : fin en fondu."""
    w = world
    monkeypatch.setattr(appaudio, "_GUARD_INTERVAL", 0.03)
    steam = w.spawn("steam.exe", ppid=w.explorer)
    source = new_source("steam.exe", 48000, scan_interval=4.0)
    source.start()
    assert wait_until(lambda: attached(source, steam))
    before = feed_and_read(w, source, steam, np.full(48000, 0.6, dtype=np.float32), 48000)
    assert before[-1] == pytest.approx(0.6)
    w.spawn("aces.exe", ppid=steam)
    assert wait_until(lambda: not source.attached, 2.0)
    after = np.concatenate([source.read(16) for _ in range(40)])
    y = np.concatenate([before[-480:], after])
    assert max_jump(y) <= 0.6 / 64 + 1e-6                 # pas de clic envoyé dans le micro
    assert after[0] > 0.5 and not after[64:].any()


def test_cut_stream_is_forgotten_once_faded(world, monkeypatch):
    """Le flux d'une capture coupée n'est gardé que le temps de son fondu (ou une seconde au plus)."""
    ids = spotify(world)
    source = new_source("Spotify.exe", 48000)
    source.start()
    assert wait_until(lambda: attached(source))
    feed_and_read(world, source, ids["audio"], np.full(9600, 0.6, dtype=np.float32), 48000)
    world.kill(ids["root"])                               # fermé en pleine musique
    assert wait_until(lambda: not source.attached)
    assert len(source._streams) == 1                      # gardé pour finir en fondu
    assert source.read(480)[0] > 0.5
    assert wait_until(lambda: source._streams == ())      # fondu joué : oublié
    # et si personne ne lit, il est oublié quand même
    again = spotify(world)
    assert wait_until(lambda: attached(source, again["root"]))
    feed_and_read(world, source, again["audio"], np.full(9600, 0.6, dtype=np.float32), 48000)
    monkeypatch.setattr(appaudio, "_FADING_KEEP", 0.1)
    world.kill(again["root"])
    assert wait_until(lambda: not source.attached)
    assert wait_until(lambda: source._streams == (), 2.0)


def test_tree_does_not_trust_an_old_table(world):
    """Entre deux regards, un numéro de processus peut être repris par un autre programme."""
    ids = spotify(world)
    psutil = sys.modules["psutil"]
    table = appaudio._process_table(psutil)
    with world.lock:   # l'enfant se ferme ; le jeu, lancé depuis Spotify, reprend son numéro
        world.procs[ids["crash"]] = {"name": "aces.exe", "ppid": ids["root"],
                                     "create_time": world.clock + 50.0}
    tree = appaudio._tree(psutil, table, ids["root"])
    assert tree.names[ids["crash"]] == "aces.exe"
    assert appaudio._pollution(tree, OWN_PID, False) == "game"
    assert tree.names[ids["audio"]] == "Spotify.exe"      # les autres : nom repris de la table


def test_close_while_playing_fades_out(world):
    """Couper la musique en plein morceau : fin en fondu, pas de clic."""
    ids = spotify(world)
    source = new_source("Spotify.exe", 48000)
    source.start()
    assert wait_until(lambda: attached(source))
    before = feed_and_read(world, source, ids["audio"], np.full(48000, 0.6, dtype=np.float32), 48000)
    assert before[-1] == pytest.approx(0.6)
    source.close()
    after = np.concatenate([source.read(16) for _ in range(40)])
    y = np.concatenate([before[-480:], after])
    assert max_jump(y) <= 0.6 / 64 + 1e-6
    assert not after[64:].any() and after[0] > 0.5


def test_close_stops_everything(world):
    ids = spotify(world)
    source = new_source("Spotify.exe", 48000)
    source.start()
    source.start()                                        # deux fois : une seule surveillance
    assert wait_until(lambda: attached(source))
    assert sum(t.name == "appaudio-surveillance" for t in threading.enumerate()) == 1
    capture = world.captures[0]
    feed_and_read(world, source, ids["audio"], sine(9600, 48000), 48000)
    source.close()
    assert not source.attached and source.pids == () and not source.running
    assert capture.stop_calls == 1 and not capture.is_running
    assert world.started() == []
    source.read(480)                                      # la fin en fondu, s'il restait du son
    assert not source.read(480).any() and source.level == 0.0
    assert not [t for t in threading.enumerate() if t.name in ("appaudio-surveillance", WORKER_NAME)]
    # on peut relancer
    source.start()
    assert wait_until(lambda: attached(source, ids["root"]))
    y = feed_and_read(world, source, ids["audio"], sine(24000, 48000, 440.0, 0.3), 48000)
    assert np.max(np.abs(y)) > 0.25


def test_close_during_callbacks_and_late_callbacks(world):
    """close() pendant que le son arrive, puis un rappel en retard : ni erreur ni son fantôme."""
    ids = spotify(world)
    source = new_source("Spotify.exe", 48000)
    source.start()
    assert wait_until(lambda: attached(source))
    capture = world.captures[0]
    stream = source._streams[0]
    stop = threading.Event()
    packet = stereo_bytes(sine(480, 48000))

    def hammer():
        while not stop.is_set():
            world.play(ids["audio"], packet)
            time.sleep(0.0005)

    def read_loop():
        while not stop.is_set():
            source.read(480)

    threads = [threading.Thread(target=hammer), threading.Thread(target=read_loop)]
    for t in threads:
        t.start()
    time.sleep(0.15)
    source.close()
    time.sleep(0.05)
    stop.set()
    for t in threads:
        t.join(5.0)
    assert capture.callback_errors == 0
    fill = stream.fill
    stream.on_data(packet, -1)                            # rappel arrivé après la fermeture
    assert stream.fill == fill                            # ignoré
    source.read(480)                                      # la fin en fondu
    for _ in range(5):
        stream.on_data(packet, -1)
        assert not source.read(480).any()                 # puis plus rien, quoi qu'il arrive


def test_read_and_close_never_wait_for_windows(world):
    """Pendant une ouverture de capture, read() et close() n'attendent aucun de NOS verrous.

    (Ici l'ouverture attend en lâchant le verrou de Python. Avec le vrai proc-tap elle le garde :
    voir ``test_paused_app_is_opened_only_once``, qui mesure le trou que cela fait.)
    """
    spotify(world)
    world.init_gate = threading.Event()
    source = new_source("Spotify.exe")
    source.start()
    assert wait_until(lambda: any(t.name == "appaudio-surveillance" for t in threading.enumerate()))
    time.sleep(0.1)                                       # le fil est coincé dans le constructeur
    worst = 0.0
    for _ in range(200):
        began = time.perf_counter()
        source.read(441)
        worst = max(worst, time.perf_counter() - began)
    assert worst < 0.05
    began = time.monotonic()
    world.init_gate.set()
    source.close()
    assert time.monotonic() - began < 3.0
    assert wait_until(lambda: world.started() == [])      # la capture ouverte trop tard est refermée
    assert not source.attached


def test_read_is_fast(world):
    ids = spotify(world)
    source = new_source("Spotify.exe", 48000)
    source.start()
    assert wait_until(lambda: attached(source))
    feed_and_read(world, source, ids["audio"], sine(9600, 48000), 48000)
    stream = source._streams[0]
    packet = stereo_bytes(sine(480, 48000))
    times = []
    for _ in range(2000):
        stream.on_data(packet, -1)
        began = time.perf_counter()
        source.read(480)
        times.append(time.perf_counter() - began)
    assert float(np.mean(times)) < 0.0005                 # visé : bien moins de 0,5 ms par bloc


def test_denied_process_names_do_not_break(world):
    """Un processus dont Windows cache le nom (antivirus…) ne casse rien."""
    ids = spotify(world)
    hidden = world.spawn("secret.exe")
    world.access_denied.add(hidden)
    source = new_source("Spotify.exe")
    source.start()
    assert wait_until(lambda: attached(source, ids["root"]))
    assert [a.exe for a in appaudio.list_audio_apps()] == ["Spotify.exe"]


# ---------------------------------------------------------------- musique branchée mais muette
def test_attached_but_silent_says_nothing_plays(world, monkeypatch):
    """MUSIQUE-1 : lecteur en pause, ou coupé / mis à zéro dans le mélangeur de Windows : la
    capture est branchée mais ne reçoit que du silence. L'appli ne dit plus en vert « tes
    coéquipiers entendent la musique » : elle dit que rien ne joue."""
    monkeypatch.setattr(appaudio, "_SILENT_AFTER", 0.3)
    ids = spotify(world)
    source = new_source("Spotify.exe", 48000)
    source.start()
    assert wait_until(lambda: attached(source))
    assert source.status == "Spotify : branché, tes coéquipiers entendent la musique."
    zeros = stereo_bytes(np.zeros(480, dtype=np.float32))
    began = time.monotonic()
    while time.monotonic() - began < 0.6:               # flux ouvert, mais muet (coupé dans Windows)
        world.pump(ids["audio"], zeros)
        source.read(480)
        time.sleep(0.005)
    assert source.silent and source.silent_for > 0.3
    assert source.status == appaudio._msg_silent("Spotify")
    assert "ne joue rien" in source.status and "n'entendent pas" in source.status
    feed_and_read(world, source, ids["audio"], sine(4800, 48000, 440.0, 0.3), 48000)
    assert not source.silent and source.silent_for < 0.3  # la musique reprend : tout de suite
    assert source.status == "Spotify : branché, tes coéquipiers entendent la musique."
    time.sleep(0.45)                                      # plus rien n'arrive du tout (pause)
    assert source.silent and "ne joue rien" in source.status
    source.close()
    assert not source.silent and source.silent_for == 0.0


# ---------------------------------------------------------------- plus de 4 lancements, muets
def test_many_silent_launches_do_not_hide_the_one_that_plays(world, monkeypatch):
    """MUSIQUE-2 : 4 lancements ouverts mais muets (Windows les dit « joue » quand même), puis
    un 5e qui joue vraiment. Avant : les 4 muets étaient gardés pour toujours, rien ne partait.
    Maintenant une capture muette depuis _QUIET_SWAP laisse sa place à un autre lancement."""
    monkeypatch.setattr(appaudio, "_QUIET_SWAP", 0.4)
    pids = webviews(world, 4)
    for pid in pids:
        world.session(pid, state=1)                        # flux ouvert, « joue » d'après Windows
    source = new_source("msedgewebview2.exe", 48000)
    source.start()
    assert wait_until(lambda: sorted(source.pids) == pids)
    host = world.spawn("hote9.exe", ppid=world.explorer)
    player = world.spawn("msedgewebview2.exe", ppid=host)
    world.session(player, state=1)
    tone = stereo_bytes(sine(480, 48000, 440.0, 0.3))
    zeros = stereo_bytes(np.zeros(480, dtype=np.float32))
    began = time.monotonic()
    while player not in source.pids and time.monotonic() - began < 5.0:
        for pid in pids:
            world.play(pid, zeros)
        world.play(player, tone)
        source.read(480)
        time.sleep(0.005)
    assert player in source.pids and len(source.pids) == appaudio._MAX_CAPTURES
    y = feed_and_read(world, source, player, sine(9600, 48000, 440.0, 0.3), 48000)
    assert np.max(np.abs(y)) == pytest.approx(0.3, abs=0.01)  # la musique part
    swapped = len(world.captures)
    time.sleep(1.0)                                        # celui qui joue reste ; pas de valse
    assert player in source.pids and len(world.captures) <= swapped + 1


def test_paused_player_is_kept_while_others_take_turns(world, monkeypatch):
    """5 lancements, celui qui joue est capté. Tu mets la musique en pause longtemps : l'appli
    essaie tour à tour les autres lancements, mais en lâchant ceux qui n'ont jamais rien
    donné, jamais celui qui jouait. Quand tu relances la musique, elle repart tout de suite
    (avant : le lecteur pouvait être lâché, puis mis de côté pendant 60 s)."""
    monkeypatch.setattr(appaudio, "_QUIET_SWAP", 0.2)
    monkeypatch.setattr(appaudio, "_BENCH", 0.3)
    pids = webviews(world, 5)
    for pid in pids:
        world.session(pid, state=1)
    player = pids[3]                                       # le plus récent des 4 captés
    source = new_source("msedgewebview2.exe", 48000)
    source.start()
    assert wait_until(lambda: sorted(source.pids) == pids[:4])
    began = time.monotonic()
    while time.monotonic() - began < 0.6:                  # la musique joue
        feed_and_read(world, source, player, sine(480, 48000, 440.0, 0.3), 48000)
        time.sleep(0.008)
    assert player in source.pids
    opened = len(world.captures)
    began, seen = time.monotonic(), set()
    while time.monotonic() - began < 2.5:                  # longue pause : on fait tourner les autres
        seen.add(player in source.pids)
        time.sleep(0.01)
    assert len(world.captures) > opened                    # les autres ont bien été essayés
    assert seen == {True}                                  # mais le lecteur n'a jamais été lâché
    y = feed_and_read(world, source, player, sine(4800, 48000, 440.0, 0.3), 48000)
    assert np.max(np.abs(y)) == pytest.approx(0.3, abs=0.01)  # la musique repart tout de suite


def test_all_launches_paused_are_not_reopened_in_a_loop(world, monkeypatch):
    """Tout est en pause (6 lancements muets) : on essaie les autres, mais pas en boucle."""
    monkeypatch.setattr(appaudio, "_QUIET_SWAP", 0.2)
    monkeypatch.setattr(appaudio, "_BENCH", 30.0)
    pids = webviews(world, 6)
    for pid in pids:
        world.session(pid, state=1)
    source = new_source("msedgewebview2.exe", 48000)
    source.start()
    assert wait_until(lambda: len(source.pids) == 4)
    time.sleep(1.5)
    assert len(source.pids) == 4
    assert len(world.captures) <= 6                        # 4 + les 2 autres une fois, c'est tout


# ---------------------------------------------------------------- lecture par notre propre fil
def test_captures_are_read_by_one_thread_of_ours(world):
    """MUSIQUE-3 : le fil de proc-tap (réveillé toutes les millisecondes, ~2 % d'un cœur par
    capture sous Windows) n'est plus lancé. Un seul fil de l'appli lit toutes les captures
    toutes les 10 ms, et il dort quand il n'y a rien à lire."""
    ids = spotify(world)
    other = world.spawn("Spotify.exe", ppid=world.explorer)
    world.session(other, state=1)
    source = new_source("Spotify.exe", 48000)
    source.start()
    assert wait_until(lambda: len(source.pids) == 2)
    names = [t.name for t in threading.enumerate() if t.is_alive()]
    assert WORKER_NAME not in names                        # aucun fil de proc-tap
    assert names.count("appaudio-lecture") == 1
    assert all(not c.is_running for c in world.captures)
    assert all(n._capturing for n in world.started()) and len(world.started()) == 2
    y = feed_and_read(world, source, ids["audio"], sine(9600, 48000, 440.0, 0.3), 48000)
    assert np.max(np.abs(y)) == pytest.approx(0.3, abs=0.01)
    reads = sum(n.reads for n in world.started())
    time.sleep(0.5)
    rate = (sum(n.reads for n in world.started()) - reads) / 0.5 / 2
    assert 20 < rate < 160, rate                           # ~1 lecture / 10 ms par capture, pas 1000/s
    world.kill(ids["root"])
    world.kill(other)
    assert wait_until(lambda: not source.attached)
    assert source._readers == ()
    calls = sum(n.reads for n in world.natives)
    time.sleep(0.2)
    assert sum(n.reads for n in world.natives) == calls   # plus de capture : il dort


def test_capture_stopped_while_being_read_is_never_read_again(world):
    """On arrête une capture depuis la surveillance : le fil de lecture ne la touche plus
    (lire une capture arrêtée lève une erreur dans proc-tap)."""
    ids = spotify(world)
    source = new_source("Spotify.exe", 48000)
    source.start()
    assert wait_until(lambda: attached(source))
    native = world.started()[0]
    world.kill(ids["root"])
    assert wait_until(lambda: not source.attached)
    assert not native._capturing
    before = native.reads
    time.sleep(0.1)
    assert native.reads == before and source.read_errors == 0


def test_changed_proctap_falls_back_to_its_own_thread(world, monkeypatch):
    """Si proc-tap change (plus de ``_backend`` lisible), on le laisse lire lui-même."""
    ids = spotify(world)
    monkeypatch.setattr(appaudio, "_backend_of", lambda capture: None)
    source = new_source("Spotify.exe", 48000)
    source.start()
    assert wait_until(lambda: attached(source))
    assert world.captures[-1].is_running                   # le fil de proc-tap tourne
    y = feed_and_read(world, source, ids["audio"], sine(9600, 48000, 440.0, 0.3), 48000)
    assert np.max(np.abs(y)) == pytest.approx(0.3, abs=0.01)


@pytest.mark.skipif(sys.platform != "win32", reason="vrai proc-tap : Windows seulement")
def test_real_proctap_still_has_the_reader_we_use():
    """Garde-fou : la version de proc-tap livrée a bien le lecteur interne qu'on lit nous-mêmes
    (``_backend`` avec start, read, stop). Sinon cet essai échoue (et l'appli repasse sur le fil
    de proc-tap, plus gourmand)."""
    import os

    proctap = pytest.importorskip("proctap")
    capture = proctap.ProcessAudioCapture(os.getpid())
    try:
        backend = appaudio._backend_of(capture)
        assert backend is not None
        backend.start()
        time.sleep(0.05)
        data = backend.read()
        assert data is None or isinstance(data, (bytes, bytearray))
    finally:
        appaudio._quiet_stop(capture)
