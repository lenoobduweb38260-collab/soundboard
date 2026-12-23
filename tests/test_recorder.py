"""Tests des enregistreurs avec de faux modules ``sounddevice`` et ``pyaudiowpatch``.

Les faux modules reprennent l'API réelle (signatures, dictionnaires, codes d'erreur lus dans
sounddevice 0.5.6 et PyAudioWPatch 0.2.12.9) et sont volontairement stricts : un mauvais
paramètre d'ouverture lève la même erreur que la vraie bibliothèque.
"""

import subprocess
import sys
import threading
import time
import types
from pathlib import Path

import numpy as np
import pytest

from wt_soundboard import recorder
from wt_soundboard.recorder import LoopbackCapture, MicRecorder


# ====================================================================== outils communs
class FakeClock:
    def __init__(self, t: float = 1000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


def wait_until(cond, timeout: float = 3.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.005)
    return cond()


def tone(seconds: float, sr: int, freq: float = 440.0, amp: float = 0.5) -> np.ndarray:
    t = np.arange(int(round(sr * seconds))) / sr
    return (amp * np.sin(2 * np.pi * freq * t)).astype(np.float32)


_TO_STOP: list = []


def our_threads() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name.startswith("wt-")]


@pytest.fixture(autouse=True)
def no_thread_trouble(monkeypatch, request):
    """Aucune exception dans un fil, aucun fil oublié à la fin du test."""
    crashes = []
    monkeypatch.setattr(threading, "excepthook", lambda args: crashes.append(args))
    yield
    while _TO_STOP:  # un test qui échoue en route ne doit pas laisser de fil derrière lui
        _TO_STOP.pop().stop()
    if not request.node.name.startswith("test_real_"):  # vrai matériel : il peut traîner
        assert wait_until(lambda: not our_threads()), f"fils encore vivants : {our_threads()}"
    assert not crashes, [f"{c.thread.name}: {c.exc_type.__name__}: {c.exc_value}" for c in crashes]


def test_import_is_light():
    code = ("import sys; import wt_soundboard.recorder; "
            "bad = [m for m in ('scipy', 'sounddevice', 'soundfile', 'pyaudiowpatch') "
            "if m in sys.modules]; print(bad); sys.exit(1 if bad else 0)")
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         cwd=Path(__file__).resolve().parents[1])
    assert res.returncode == 0, res.stdout + res.stderr


def test_meter_rises_and_falls():
    clock = FakeClock()
    meter = recorder._Meter(clock)
    assert meter.value() == 0.0
    meter.feed(0.8)
    assert meter.value() == pytest.approx(0.8)
    meter.feed(0.3)  # plus faible que le niveau en cours : ignoré
    assert meter.value() == pytest.approx(0.8)
    clock.advance(0.12)
    assert meter.value() == pytest.approx(0.4, rel=0.01)
    meter.feed(0.6)
    assert meter.value() == pytest.approx(0.6)
    meter.feed(7.0)  # borné à 1
    assert meter.value() == 1.0
    values = []
    for _ in range(40):
        clock.advance(0.05)
        values.append(meter.value())
    assert values == sorted(values, reverse=True) and values[-1] == 0.0  # retombe à zéro


# ====================================================================== faux sounddevice
class FakeInputStream:
    """Même signature que ``sounddevice.InputStream`` ; ``feed`` joue le rôle de la carte son."""

    def __init__(self, samplerate=None, blocksize=None, device=None, channels=None, dtype=None,
                 latency=None, extra_settings=None, callback=None, finished_callback=None,
                 clip_off=None, dither_off=None, never_drop_input=None,
                 prime_output_buffers_using_stream_callback=None):
        sd = self.sd
        if sd.fail_all or samplerate in sd.fail_rates:
            raise sd.PortAudioError("Error opening InputStream: Invalid sample rate "
                                    "[PaErrorCode -9997]", -9997)
        if channels is None or channels > sd.max_input_channels or channels in sd.fail_channels:
            raise sd.PortAudioError("Error opening InputStream: Invalid number of channels "
                                    "[PaErrorCode -9998]", -9998)
        assert dtype == "float32" and callback is not None
        self.samplerate, self.device, self.channels = samplerate, device, channels
        self.callback, self.finished_callback = callback, finished_callback
        self.active = self.closed = False
        self.stop_calls = 0
        self.hang = threading.Event()  # « carte son bloquée » : stop() ne revient pas
        self.hang.set()
        self._cb_lock = threading.Lock()  # tenu pendant un callback, comme PortAudio
        sd.streams.append(self)

    def start(self):
        if self.sd.fail_start:
            raise self.sd.PortAudioError("Error starting stream: Unanticipated host error", -9999)
        self.sd.start_gate.wait(10)  # un micro sans fil met du temps à démarrer
        self.active = True

    def stop(self, ignore_errors=True):
        self.stop_calls += 1
        self.hang.wait(30)
        with self._cb_lock:  # PortAudio attend la fin du callback en cours
            was, self.active = self.active, False
        if was and self.finished_callback:
            self.finished_callback()

    def abort(self, ignore_errors=True):
        self.stop()

    def close(self, ignore_errors=True):
        if self.active:
            self.stop()
        self.closed = True

    # ---- côté « matériel »
    def feed(self, mono: np.ndarray, block: int = 441) -> bool:
        """Envoie du son par blocs ; False si le flux s'est arrêté."""
        mono = np.asarray(mono, dtype=np.float32)
        for i in range(0, len(mono), block):
            done = False
            with self._cb_lock:
                if not self.active:
                    return False
                chunk = np.repeat(mono[i:i + block, None], self.channels, axis=1)
                try:
                    self.callback(chunk, len(chunk), None, None)
                except self.sd.CallbackStop:
                    done = True
                except self.sd.CallbackAbort:
                    done = True
                finally:
                    chunk[:] = np.nan  # PortAudio réutilise son tampon : il faut avoir copié
                if done:
                    self.active = False
            if done:
                if self.finished_callback:
                    self.finished_callback()
                return False
        return True

    def unplug(self):
        """Le micro disparaît : PortAudio arrête le flux et prévient."""
        with self._cb_lock:
            self.active = False
        if self.finished_callback:
            self.finished_callback()


def make_fake_sd():
    sd = types.ModuleType("sounddevice")

    class PortAudioError(Exception):
        pass

    class CallbackStop(Exception):
        pass

    class CallbackAbort(Exception):
        pass

    def query_devices(device=None, kind=None):
        if sd.fail_query:
            raise PortAudioError("Error querying device -1")
        return {"name": "Microphone (USB)", "index": 3, "hostapi": 0,
                "max_input_channels": sd.max_input_channels, "max_output_channels": 0,
                "default_samplerate": float(sd.default_samplerate)}

    sd.PortAudioError, sd.CallbackStop, sd.CallbackAbort = PortAudioError, CallbackStop, CallbackAbort
    sd.query_devices = query_devices
    sd.InputStream = type("InputStream", (FakeInputStream,), {"sd": sd})
    sd.streams = []
    sd.fail_rates, sd.fail_channels = set(), set()
    sd.fail_all = sd.fail_start = sd.fail_query = False
    sd.start_gate = threading.Event()
    sd.start_gate.set()
    sd.default_samplerate, sd.max_input_channels = 48000, 2
    return sd


@pytest.fixture
def sd(monkeypatch):
    fake = make_fake_sd()
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    return fake


# ====================================================================== micro
def test_mic_records_and_returns_mono(sd):
    rec = MicRecorder(device=3)
    assert (rec.recording, rec.elapsed, rec.level, rec.error) == (False, 0.0, 0.0, None)
    rec.start()
    assert rec.recording and rec.error is None
    stream = sd.streams[-1]
    assert (stream.samplerate, stream.channels, stream.device) == (44100, 1, 3)
    x = tone(1.0, 44100)
    assert stream.feed(x)
    assert rec.recording and rec.elapsed == pytest.approx(1.0, abs=0.001)
    data, sr = rec.stop()
    assert sr == 44100 and data.dtype == np.float32 and data.ndim == 1
    assert np.array_equal(data, x)  # rien de perdu, rien d'écrasé par le tampon réutilisé
    assert not rec.recording and rec.error is None and rec.level == 0.0
    assert stream.closed and not stream.active and stream.stop_calls == 1
    assert rec.elapsed == pytest.approx(1.0, abs=0.001)  # la durée reste affichable
    again, _ = rec.stop()  # deuxième stop : même enregistrement, pas d'erreur
    assert np.array_equal(again, x)


def test_mic_tells_the_sound_engine_while_its_stream_is_open(sd):
    """Pendant un enregistrement, « Relancer le son » ne relit pas la liste des appareils
    (ce qui fermerait le micro au milieu de l'enregistrement)."""
    from wt_soundboard import audio

    base = audio._pa_users  # un autre essai a pu laisser un enregistrement ouvert
    rec = MicRecorder(device=3)
    rec.start()
    assert rec.recording and audio._pa_users == base + 1
    rec.start()  # déjà en cours : rien de plus
    assert audio._pa_users == base + 1
    rec.stop()
    assert audio._pa_users == base
    rec.stop()
    assert audio._pa_users == base
    sd.fail_all = True  # le micro refuse de s'ouvrir : rien ne reste compté
    rec.start()
    assert rec.error and audio._pa_users == base


def test_mic_stops_alone_at_max_seconds(sd):
    rec = MicRecorder(samplerate=44100, max_seconds=0.5)
    rec.start()
    stream = sd.streams[-1]
    assert stream.feed(tone(1.0, 44100)) is False  # l'enregistreur a demandé l'arrêt
    assert not stream.active  # arrêté par CallbackStop, sans appel bloquant depuis le callback
    assert rec.recording is False and rec.error is None
    assert rec.elapsed == pytest.approx(0.5)
    data, sr = rec.stop()
    assert len(data) == 22050 and sr == 44100
    assert np.array_equal(data, tone(1.0, 44100)[:22050])
    assert stream.closed


def test_mic_restart_after_auto_stop_starts_fresh(sd):
    rec = MicRecorder(max_seconds=0.1)
    rec.start()
    sd.streams[-1].feed(np.full(44100, 0.25, dtype=np.float32))
    assert not rec.recording
    rec.start()  # sans stop() entre les deux
    assert rec.recording and len(sd.streams) == 2 and sd.streams[0].closed
    assert rec.elapsed == 0.0
    sd.streams[-1].feed(np.full(441, 0.75, dtype=np.float32))
    data, _ = rec.stop()
    assert len(data) == 441 and np.all(data == 0.75)


def test_mic_start_twice_keeps_one_stream(sd):
    rec = MicRecorder()
    rec.start()
    sd.streams[-1].feed(tone(0.2, 44100))
    rec.start()
    rec.start()
    assert len(sd.streams) == 1 and rec.recording
    sd.streams[-1].feed(tone(0.2, 44100))
    data, _ = rec.stop()
    assert len(data) == 2 * 8820


def test_mic_stop_and_cancel_without_start(sd):
    rec = MicRecorder(samplerate=22050)
    data, sr = rec.stop()
    assert data.dtype == np.float32 and len(data) == 0 and sr == 22050
    rec.cancel()
    assert rec.error is None and not rec.recording and sd.streams == []


def test_mic_cancel_discards(sd):
    rec = MicRecorder()
    rec.start()
    sd.streams[-1].feed(tone(0.3, 44100))
    rec.cancel()
    assert not rec.recording and rec.elapsed == 0.0 and sd.streams[-1].closed
    data, _ = rec.stop()
    assert len(data) == 0


def test_mic_level_follows_voice_then_falls(sd):
    clock = FakeClock()
    rec = MicRecorder()
    rec._clock = clock
    rec.start()
    stream = sd.streams[-1]
    stream.feed(np.full(441, 0.02, dtype=np.float32))
    assert rec.level == pytest.approx(0.02, abs=1e-3)
    stream.feed(np.full(441, -0.9, dtype=np.float32))
    assert rec.level == pytest.approx(0.9, abs=1e-3)
    levels = []
    for _ in range(12):  # silence : le niveau retombe
        clock.advance(0.1)
        stream.feed(np.zeros(441, dtype=np.float32))
        levels.append(rec.level)
    assert levels == sorted(levels, reverse=True) and levels[0] < 0.6 and levels[-1] == 0.0
    stream.feed(np.full(441, 5.0, dtype=np.float32))  # saturation : borné
    assert rec.level == 1.0
    rec.stop()
    assert rec.level == 0.0


def test_mic_falls_back_to_device_samplerate(sd):
    sd.fail_rates = {44100}
    rec = MicRecorder(samplerate=44100, max_seconds=1.0)
    rec.start()
    assert rec.recording and rec.error is None and rec.samplerate == 48000
    stream = sd.streams[-1]
    assert stream.samplerate == 48000 and stream.channels == 1
    stream.feed(tone(2.0, 48000))
    data, sr = rec.stop()
    assert sr == 48000 and len(data) == 48000  # max_seconds compté à la vraie fréquence


def test_mic_falls_back_to_stereo_device(sd):
    sd.fail_channels = {1}
    rec = MicRecorder()
    rec.start()
    assert rec.recording and sd.streams[-1].channels == 2 and rec.samplerate == 48000
    sd.streams[-1].feed(np.full(480, 0.5, dtype=np.float32))
    data, _ = rec.stop()
    assert data.ndim == 1 and len(data) == 480 and np.allclose(data, 0.5)


@pytest.mark.parametrize("breakage", ["fail_all", "fail_start", "fail_query"])
def test_mic_open_failure_is_a_french_error(sd, breakage):
    setattr(sd, breakage, True)
    if breakage == "fail_query":
        sd.fail_rates = {44100}
    rec = MicRecorder()
    rec.start()  # ne lève pas
    assert rec.recording is False and rec.level == 0.0
    assert rec.error and "micro" in rec.error and "PaErrorCode" not in rec.error
    data, sr = rec.stop()
    assert len(data) == 0 and sr == 44100
    assert all(s.closed for s in sd.streams)
    setattr(sd, breakage, False)
    sd.fail_rates = set()
    rec.start()  # une nouvelle tentative efface l'erreur
    assert rec.recording and rec.error is None
    rec.stop()


def test_mic_without_sounddevice(monkeypatch):
    monkeypatch.setitem(sys.modules, "sounddevice", None)  # import impossible
    rec = MicRecorder()
    rec.start()
    assert not rec.recording and rec.error == recorder._MIC_MISSING and "sounddevice" not in rec.error
    assert len(rec.stop()[0]) == 0


def test_mic_unplugged_keeps_what_was_recorded(sd):
    rec = MicRecorder()
    rec.start()
    stream = sd.streams[-1]
    stream.feed(tone(0.4, 44100))
    stream.unplug()
    assert rec.error and "micro" in rec.error.lower()  # prévenu par la carte son, sans attendre
    assert rec.recording is False and rec.level == 0.0
    data, _ = rec.stop()
    assert len(data) == 17640  # le début n'est pas perdu
    assert stream.closed


def test_mic_dead_stream_detected_when_polling(sd):
    rec = MicRecorder()
    rec.start()
    sd.streams[-1].active = False  # le flux meurt sans prévenir
    assert rec.recording is False and rec.error


def test_mic_slow_start_is_not_an_error(sd):
    clock = FakeClock()
    rec = MicRecorder()
    rec._clock = clock
    sd.start_gate.clear()
    starter = threading.Thread(target=rec.start)
    starter.start()
    assert wait_until(lambda: len(sd.streams) == 1 and rec.recording)
    clock.advance(5.0)  # le démarrage traîne 5 s
    assert rec.recording and rec.error is None  # ni « micro perdu », ni « plus de son »
    sd.start_gate.set()
    starter.join(2)
    assert not starter.is_alive() and rec.recording and rec.error is None
    sd.streams[-1].feed(tone(0.1, 44100))
    assert len(rec.stop()[0]) == 4410


def test_mic_stall_detected_by_clock(sd):
    clock = FakeClock()
    rec = MicRecorder()
    rec._clock = clock
    rec.start()
    stream = sd.streams[-1]
    stream.feed(tone(0.1, 44100))
    clock.advance(2.5)
    assert rec.recording and rec.error is None  # un petit trou est toléré
    clock.advance(1.0)  # plus de 3 s sans rien recevoir
    assert rec.recording is False and rec.error
    assert len(rec.stop()[0]) == 4410


def test_mic_callback_garbage_does_not_raise(sd):
    rec = MicRecorder()
    rec.start()
    stream = sd.streams[-1]
    stream.callback(np.zeros((0, 1), dtype=np.float32), 0, None, None)
    stream.callback(np.full(10, 0.5, dtype=np.float32), 10, None, None)  # 1 dimension
    stream.callback(np.full((10, 1), 0.5, dtype=np.float64), 10, None, "input overflow")
    with pytest.raises(sd.CallbackStop):  # donnée illisible : arrêt propre, pas d'autre exception
        stream.callback("pas du son", 1, None, None)
    assert not rec.recording and rec.error
    data, _ = rec.stop()
    assert len(data) == 20 and np.allclose(data, 0.5)


def test_mic_stop_during_callback(sd):
    """stop() pendant qu'un callback tourne : pas d'interblocage, rien de corrompu."""
    rec = MicRecorder(max_seconds=60)
    rec.start()
    stream = sd.streams[-1]
    inside, release = threading.Event(), threading.Event()
    original = rec._on_audio

    def slow(gen, indata):
        inside.set()
        release.wait(5)
        return original(gen, indata)

    rec._on_audio = slow
    feeder = threading.Thread(target=stream.feed, args=(np.full(441, 0.5, dtype=np.float32),))
    feeder.start()
    assert inside.wait(2)
    threading.Timer(0.15, release.set).start()
    t0 = time.monotonic()
    data, _ = rec.stop()  # doit attendre la fin du callback puis rendre la main
    took = time.monotonic() - t0
    feeder.join(2)
    assert not feeder.is_alive() and 0.1 < took < 2.0
    assert len(data) == 0  # le bloc arrivé après la demande d'arrêt est ignoré
    assert stream.closed and rec.error is None and not rec.recording


def test_mic_start_stop_hammer(sd):
    rec = MicRecorder(max_seconds=60)
    running = threading.Event()
    running.set()

    def feeder():
        while running.is_set():
            for s in list(sd.streams[-1:]):
                s.feed(np.full(64, 0.1, dtype=np.float32), block=16)

    t = threading.Thread(target=feeder)
    t.start()
    try:
        for _ in range(60):
            rec.start()
            data, sr = rec.stop()
            assert sr == 44100 and len(data) % 16 == 0 and np.all(data == np.float32(0.1))
    finally:
        running.clear()
        t.join(2)
    assert rec.error is None and all(s.closed for s in sd.streams) and len(sd.streams) == 60


@pytest.mark.parametrize("value,expected", [(float("inf"), 600.0), (float("nan"), 20.0), (None, 20.0),
                                            ("abc", 20.0), (-1, 0.1), (0, 0.1), (5, 5.0), (1e9, 600.0)])
def test_mic_max_seconds_never_raises(sd, value, expected):
    rec = MicRecorder(max_seconds=value)
    assert rec.max_seconds == expected
    rec.start()  # ne lève pas, et ne laisse pas de micro ouvert derrière lui
    assert rec.recording and rec.error is None
    rec.stop()
    assert all(s.closed for s in sd.streams)


def test_mic_max_seconds_changed_to_nonsense_after_creation(sd):
    rec = MicRecorder()
    rec.max_seconds = float("inf")
    rec.start()
    assert rec.recording and rec.error is None
    sd.streams[-1].feed(tone(0.1, 44100))
    assert len(rec.stop()[0]) == 4410 and sd.streams[-1].closed


@pytest.mark.parametrize("value", [None, 0, -5, float("nan"), "abc"])
def test_mic_bad_samplerate_falls_back_to_44100(sd, value):
    rec = MicRecorder(samplerate=value)
    rec.start()
    assert rec.recording and sd.streams[-1].samplerate == 44100
    rec.stop()


def test_mic_is_released_alone_after_auto_stop(sd):
    """Durée maximum atteinte : le micro est rendu à Windows sans attendre stop()."""
    rec = MicRecorder(max_seconds=0.2)
    rec.start()
    stream = sd.streams[-1]
    assert stream.feed(tone(1.0, 44100)) is False
    assert wait_until(lambda: stream.closed)  # personne n'a appelé stop()
    assert rec.recording is False and rec.error is None
    data, sr = rec.stop()  # l'enregistrement est toujours là
    assert len(data) == 8820 and sr == 44100 and stream.stop_calls == 1


def test_mic_is_released_alone_when_unplugged(sd):
    rec = MicRecorder()
    rec.start()
    stream = sd.streams[-1]
    stream.feed(tone(0.1, 44100))
    stream.unplug()
    assert wait_until(lambda: stream.closed)
    assert rec.error and len(rec.stop()[0]) == 4410


def test_mic_release_does_not_close_a_newer_recording(sd):
    """La fermeture tardive d'un vieil enregistrement ne touche pas au suivant."""
    rec = MicRecorder(max_seconds=0.1)
    for _ in range(10):
        with rec._ctl:  # la fermeture lancée à l'arrêt tout seul attend ici…
            rec.start()
            old = sd.streams[-1]
            assert old.feed(tone(0.3, 44100)) is False
            rec.start()  # …et ne passera qu'après ce nouveau départ
            new = sd.streams[-1]
            assert new is not old and old.closed
        assert wait_until(lambda: not [t for t in our_threads() if t.name == "wt-mic-release"])
        assert rec.recording and new.active and not new.closed  # le nouveau flux est intact
        new.feed(tone(0.05, 44100))
        assert len(rec.stop()[0]) == 2205 and new.closed


def test_mic_stop_does_not_hang_on_a_stuck_device(sd):
    rec = MicRecorder()
    rec._close_timeout = 0.2
    rec.start()
    stream = sd.streams[-1]
    stream.feed(tone(0.1, 44100))
    stream.hang.clear()  # stop() du flux ne revient plus
    t0 = time.monotonic()
    data, _ = rec.stop()
    assert time.monotonic() - t0 < 1.5 and len(data) == 4410
    stream.hang.set()  # on libère le fil de fermeture
    assert wait_until(lambda: stream.closed)


# ====================================================================== faux pyaudiowpatch
class FakeWorld:
    """Les cartes son d'un PC Windows vues par PyAudioWPatch (MME, DirectSound, WASAPI)."""

    WASAPI_INDEX = 2

    def __init__(self, outputs=(("Haut-parleurs (Realtek(R) Audio)", 2, 48000),), default=0,
                 loopback=True, wasapi=True):
        self.devices: list[dict] = []
        self.wasapi = wasapi
        self.instances: list = []
        self.streams: list = []
        self.init_error = self.open_error = None
        self._add("Microsoft Sound Mapper - Output", 0, 0, 2, 44100, False)
        for name, ch, rate in outputs:
            self._add(name[:31], 0, 0, 2, 44100, False)  # MME tronque les noms
        self.default_output = -1
        if wasapi:
            for i, (name, ch, rate) in enumerate(outputs):
                idx = self._add(name, self.WASAPI_INDEX, 0, ch, rate, False)
                if i == default:
                    self.default_output = idx
            self.default_input = self._add("Microphone (USB Audio)", self.WASAPI_INDEX, 1, 0, 48000, False)
            if loopback:
                for name, ch, rate in outputs:
                    self._add(f"{name} [Loopback]", self.WASAPI_INDEX, ch, 0, rate, True)

    def _add(self, name, host, n_in, n_out, rate, loop) -> int:
        self.devices.append({
            "index": len(self.devices), "structVersion": 2, "name": name, "hostApi": host,
            "maxInputChannels": n_in, "maxOutputChannels": n_out,
            "defaultLowInputLatency": 0.003, "defaultLowOutputLatency": 0.003,
            "defaultHighInputLatency": 0.01, "defaultHighOutputLatency": 0.01,
            "defaultSampleRate": float(rate), "isLoopbackDevice": loop})
        return len(self.devices) - 1

    @property
    def stream(self):
        return self.streams[-1]


def make_fake_pyaudio(world: FakeWorld):
    pa = types.ModuleType("pyaudiowpatch")
    pa.paFloat32, pa.paInt32, pa.paInt24, pa.paInt16, pa.paInt8, pa.paUInt8 = 1, 2, 4, 8, 16, 32
    pa.paDirectSound, pa.paMME, pa.paWASAPI = 1, 2, 13
    pa.paContinue, pa.paComplete, pa.paAbort = 0, 1, 2
    pa.paFramesPerBufferUnspecified = 0
    pa.paInvalidChannelCount, pa.paInvalidSampleRate, pa.paInvalidDevice = -9998, -9997, -9996
    pa.paBadStreamPtr, pa.paHostApiNotFound = -9988, -9979
    sizes = {1: 4, 2: 4, 4: 3, 8: 2, 16: 1, 32: 1}

    def get_sample_size(fmt):
        if fmt not in sizes:
            raise ValueError("Invalid format")
        return sizes[fmt]

    pa.get_sample_size = get_sample_size

    class Stream:
        def __init__(self, PA_manager, rate, channels, format, input=False, output=False,
                     input_device_index=None, output_device_index=None,
                     frames_per_buffer=pa.paFramesPerBufferUnspecified, start=True,
                     input_host_api_specific_stream_info=None,
                     output_host_api_specific_stream_info=None, stream_callback=None):
            if not (input or output):
                raise ValueError("Must specify an input or output stream.")
            if world.open_error is not None:
                raise world.open_error
            assert input and not output, "une boucle WASAPI est un flux d'entrée seulement"
            index = world.default_input if input_device_index is None else input_device_index
            if not 0 <= index < len(world.devices):
                raise OSError(pa.paInvalidDevice, "Invalid device")
            dev = world.devices[index]
            if dev["maxInputChannels"] < 1:
                raise OSError(pa.paInvalidDevice, "Invalid device")
            # WASAPI partagé : le format est celui du mélangeur de la sortie, rien d'autre
            if channels != dev["maxInputChannels"]:
                raise OSError(pa.paInvalidChannelCount, "Invalid number of channels")
            if type(rate) is not int or rate != int(dev["defaultSampleRate"]):
                raise OSError(pa.paInvalidSampleRate, "Invalid sample rate")
            get_sample_size(format)
            self._parent, self.device = PA_manager, dev
            self.rate, self.channels, self.format = rate, channels, format
            self.frames_per_buffer, self.callback = frames_per_buffer, stream_callback
            self.closed = self.lost = self.is_active_raises = False
            self._running = self._active = bool(start)
            self.callback_errors: list[BaseException] = []
            self.hang = threading.Event()
            self.hang.set()
            self.owner_thread = threading.current_thread()
            self.foreign_calls: list[str] = []
            self._cb_lock = threading.Lock()
            world.streams.append(self)

        def _check(self, what):
            if threading.current_thread() is not self.owner_thread:
                self.foreign_calls.append(what)
            if self.closed:
                raise OSError(pa.paBadStreamPtr, "Stream closed")

        def start_stream(self):
            self._check("start_stream")
            self._running = self._active = True

        def stop_stream(self):
            self._check("stop_stream")
            self.hang.wait(30)
            with self._cb_lock:  # PortAudio attend la fin du callback en cours
                self._running = self._active = False

        def close(self):
            self._check("close")
            with self._cb_lock:
                self._running = self._active = False
                self.closed = True
            self._parent._remove_stream(self)

        def is_active(self):
            self._check("is_active")
            if self.is_active_raises:
                raise OSError(-9999, "Unanticipated host error")
            return self._active and not self.lost

        def is_stopped(self):
            self._check("is_stopped")
            return not self._running

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.stop_stream()
            self.close()

        # ---- côté « matériel »
        def feed(self, frames: np.ndarray) -> bool:
            """Ce que joue le PC, tableau (n,) ou (n, canaux) entre -1 et 1 ; False si arrêté."""
            frames = np.asarray(frames, dtype=np.float32)
            if frames.ndim == 1:
                frames = np.repeat(frames[:, None], self.channels, axis=1)
            assert frames.shape[1] == self.channels
            step = self.frames_per_buffer or self.rate // 100
            for i in range(0, len(frames), step):
                chunk = frames[i:i + step]
                if self.format == pa.paInt16:
                    data = np.round(chunk * 32767).astype("<i2").tobytes()
                elif self.format == pa.paFloat32:
                    data = chunk.astype("<f4").tobytes()
                else:
                    raise AssertionError("format non simulé")
                with self._cb_lock:
                    if not self._active or self.lost:
                        return False
                    try:
                        result = self.callback(data, len(chunk), {
                            "input_buffer_adc_time": 0.0, "current_time": 0.0,
                            "output_buffer_dac_time": 0.0}, 0)
                        out, flag = result
                        if flag != pa.paContinue:
                            self._active = False
                    except BaseException as exc:  # la vraie lib affiche la trace et abandonne
                        self.callback_errors.append(exc)
                        self._active = False
            return True

    class PyAudio:
        def __init__(self):
            if world.init_error is not None:
                raise world.init_error
            self._streams = set()
            self.terminated = False
            world.instances.append(self)

        def terminate(self):
            for stream in self._streams.copy():
                stream.close()
            self._streams = set()
            self.terminated = True

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.terminate()

        def open(self, *args, **kwargs):
            stream = Stream(self, *args, **kwargs)
            self._streams.add(stream)
            return stream

        def _remove_stream(self, stream):
            self._streams.discard(stream)

        def get_device_count(self):
            return len(world.devices)

        def get_device_info_by_index(self, device_index):
            if not 0 <= device_index < len(world.devices):
                raise OSError(pa.paInvalidDevice, "Invalid device info")
            return dict(world.devices[device_index])

        def get_host_api_info_by_type(self, host_api_type):
            if host_api_type != pa.paWASAPI or not world.wasapi:
                raise OSError(pa.paHostApiNotFound, "Host API not found")
            mine = [d for d in world.devices if d["hostApi"] == world.WASAPI_INDEX]
            return {"index": world.WASAPI_INDEX, "structVersion": 1, "type": pa.paWASAPI,
                    "name": "Windows WASAPI", "deviceCount": len(mine),
                    "defaultInputDevice": world.default_input,
                    "defaultOutputDevice": world.default_output}

        def get_device_info_generator(self):
            for i in range(len(world.devices)):
                yield self.get_device_info_by_index(i)

        def get_device_info_generator_by_host_api(self, *, host_api_index=None, host_api_type=None):
            if host_api_type is not None:
                host_api_index = self.get_host_api_info_by_type(host_api_type)["index"]
            for d in world.devices:
                if d["hostApi"] == host_api_index:
                    yield dict(d)

        def get_loopback_device_info_generator(self):
            for d in self.get_device_info_generator_by_host_api(host_api_type=pa.paWASAPI):
                if d["isLoopbackDevice"]:
                    yield d

        def get_default_wasapi_device(self, *, d_out=False, d_in=False):
            info = self.get_host_api_info_by_type(pa.paWASAPI)
            return self.get_device_info_by_index(
                info["defaultOutputDevice" if d_out else "defaultInputDevice"])

        def get_wasapi_loopback_analogue_by_dict(self, info_dict):
            if info_dict["isLoopbackDevice"]:
                return info_dict
            if info_dict["maxOutputChannels"] < 1:
                raise ValueError("`info_dict` must represent an output device")
            for loopback in self.get_loopback_device_info_generator():
                if info_dict["name"] in loopback["name"]:
                    return loopback
            raise LookupError("No analogue is found for passed device")

        def get_wasapi_loopback_analogue_by_index(self, index):
            return self.get_wasapi_loopback_analogue_by_dict(self.get_device_info_by_index(index))

        def get_default_wasapi_loopback(self):
            return self.get_wasapi_loopback_analogue_by_dict(
                self.get_default_wasapi_device(d_out=True))

    pa.PyAudio, pa.Stream = PyAudio, Stream
    return pa


STEREO = ("Haut-parleurs (Realtek(R) Audio)", 2, 48000)
SURROUND = ("Casque (HyperX 7.1 Audio)", 6, 48000)


def install(monkeypatch, world: FakeWorld):
    pa = make_fake_pyaudio(world)
    monkeypatch.setitem(sys.modules, "pyaudiowpatch", pa)
    return pa


def make_capture(world: FakeWorld, **kwargs) -> tuple[LoopbackCapture, FakeClock]:
    cap = LoopbackCapture(**kwargs)
    _TO_STOP.append(cap)
    clock = FakeClock()
    cap._clock = clock
    cap._poll = 0.01
    return cap, clock


def play(world: FakeWorld, clock: FakeClock, frames: np.ndarray) -> None:
    """Le PC joue ``frames`` : les paquets arrivent au rythme de l'horloge."""
    stream = world.stream
    step = stream.frames_per_buffer
    for i in range(0, len(frames), step):
        chunk = frames[i:i + step]
        clock.advance(len(chunk) / stream.rate)
        assert stream.feed(chunk)


def assert_clean(world: FakeWorld) -> None:
    """Tout est refermé, tout PyAudio a été fait depuis un seul et même fil."""
    assert all(s.closed for s in world.streams)
    assert all(p.terminated for p in world.instances)
    assert all(s.callback_errors == [] for s in world.streams)
    assert all(s.foreign_calls == [] for s in world.streams)


# ---------------------------------------------------------------------- le faux est strict
def test_fake_pyaudio_refuses_wrong_parameters():
    world = FakeWorld(outputs=(STEREO, SURROUND))
    pa = make_fake_pyaudio(world)
    p = pa.PyAudio()
    loop = p.get_default_wasapi_loopback()
    assert loop["name"] == "Haut-parleurs (Realtek(R) Audio) [Loopback]"
    assert loop["isLoopbackDevice"] and loop["maxInputChannels"] == 2 and loop["maxOutputChannels"] == 0
    ok = dict(format=pa.paInt16, channels=2, rate=48000, input=True,
              input_device_index=loop["index"], stream_callback=lambda *a: (None, pa.paContinue))
    for change, code in (({"rate": 44100}, -9997), ({"rate": 48000.0}, -9997), ({"channels": 1}, -9998),
                         ({"input_device_index": world.default_output}, -9996),
                         ({"input_device_index": None}, -9998), ({"input_device_index": 99}, -9996)):
        with pytest.raises(OSError) as err:
            p.open(**{**ok, **change})
        assert err.value.args[0] == code
    with pytest.raises(ValueError):
        p.open(**{**ok, "input": False})
    stream = p.open(**ok)
    assert stream.is_active() and not stream.is_stopped()
    p.terminate()
    assert stream.closed
    with pytest.raises(OSError):
        stream.is_active()


# ---------------------------------------------------------------------- disponibilité
def test_available_reasons(monkeypatch):
    monkeypatch.setitem(sys.modules, "pyaudiowpatch", None)
    monkeypatch.setattr(recorder, "_platform", lambda: "linux")
    ok, why = LoopbackCapture.available()
    assert ok is False and "Windows" in why
    monkeypatch.setattr(recorder, "_platform", lambda: "win32")
    ok, why = LoopbackCapture.available()
    assert ok is False and "retélécharge" in why and "PyAudioWPatch" not in why
    install(monkeypatch, FakeWorld())
    assert LoopbackCapture.available() == (True, "")


def test_real_loopback_never_raises():
    """Vraies bibliothèques de la machine (Linux ici, Windows sur la CI) : jamais d'exception."""
    ok, why = LoopbackCapture.available()
    assert isinstance(ok, bool) and isinstance(why, str) and (ok or why)
    names = LoopbackCapture.devices()
    assert isinstance(names, list) and all(isinstance(n, str) for n in names)
    cap = LoopbackCapture(seconds=1)
    cap.start()
    try:
        assert cap.running or cap.error
        assert 0.0 <= cap.level <= 1.0
        x, sr = cap.snapshot()
        assert x.dtype == np.float32 and x.ndim == 1 and sr > 0
    finally:
        cap.stop()
    assert cap.running is False
    if sys.platform != "win32":  # refus poli hors Windows
        assert ok is False and "Windows" in why and names == [] and cap.error and len(x) == 0


def test_real_mic_never_raises():
    """Vrai ``sounddevice`` de la machine, avec ou sans micro : jamais d'exception."""
    rec = MicRecorder(max_seconds=0.2)
    rec.start()
    try:
        assert rec.recording or rec.error or rec.elapsed > 0
        assert 0.0 <= rec.level <= 1.0 and rec.elapsed >= 0.0
    finally:
        data, sr = rec.stop()
    assert data.dtype == np.float32 and data.ndim == 1 and sr > 0 and rec.recording is False
    rec.cancel()


def test_devices_lists_clean_names_default_first(monkeypatch):
    world = FakeWorld(outputs=(STEREO, SURROUND), default=1)
    install(monkeypatch, world)
    assert LoopbackCapture.devices() == ["Casque (HyperX 7.1 Audio)", "Haut-parleurs (Realtek(R) Audio)"]
    assert_clean(world)
    assert len(world.instances) == 1


@pytest.mark.parametrize("world", [FakeWorld(loopback=False), FakeWorld(wasapi=False), FakeWorld(outputs=())])
def test_devices_empty_when_nothing_to_capture(monkeypatch, world):
    install(monkeypatch, world)
    assert LoopbackCapture.devices() == []
    cap, _ = make_capture(world)
    cap.start()
    assert not cap.running and "Aucune sortie" in cap.error
    assert_clean(world)


def test_devices_when_portaudio_cannot_start(monkeypatch):
    world = FakeWorld()
    world.init_error = OSError(-9999, "Unanticipated host error")
    install(monkeypatch, world)
    assert LoopbackCapture.devices() == []
    cap, _ = make_capture(world)
    cap.start()
    assert not cap.running and "Impossible de capturer" in cap.error
    cap.stop()


# ---------------------------------------------------------------------- capture
def test_loopback_stereo_48k(monkeypatch):
    world = FakeWorld(outputs=(STEREO,))
    pa = install(monkeypatch, world)
    cap, clock = make_capture(world, seconds=15)
    assert not cap.running and cap.snapshot()[0].size == 0
    cap.start()
    assert cap.running and cap.error is None
    stream = world.stream
    assert stream.device["name"] == "Haut-parleurs (Realtek(R) Audio) [Loopback]"
    assert (stream.rate, stream.channels, stream.format) == (48000, 2, pa.paInt16)
    assert stream.frames_per_buffer > 0 and stream.owner_thread.name == "wt-loopback"
    assert (cap.samplerate, cap.channels, cap.device) == (48000, 2, "Haut-parleurs (Realtek(R) Audio)")
    left, right = tone(1.0, 48000, 440), tone(1.0, 48000, 880, amp=0.25)
    play(world, clock, np.stack([left, right], axis=1))
    x, sr = cap.snapshot()
    assert sr == 48000 and x.dtype == np.float32 and x.ndim == 1 and len(x) == 48000
    assert np.max(np.abs(x - (left + right) / 2)) < 1e-4  # mono = moyenne gauche/droite
    half, _ = cap.snapshot(0.5)
    assert np.array_equal(half, x[-24000:])
    assert len(cap.snapshot(0)[0]) == 0 and len(cap.snapshot(-1)[0]) == 0
    assert np.array_equal(cap.snapshot(99)[0], x)  # plus que ce qu'il y a : tout
    x[:] = 9  # une copie : le tampon n'est pas touché
    assert np.max(np.abs(cap.snapshot()[0])) < 1
    cap.stop()
    assert not cap.running and cap.error is None
    assert len(cap.snapshot()[0]) == 48000  # encore lisible après l'arrêt
    assert_clean(world)


def test_loopback_six_channels(monkeypatch):
    world = FakeWorld(outputs=(STEREO, SURROUND), default=1)
    install(monkeypatch, world)
    cap, clock = make_capture(world)
    cap.start()
    assert cap.running and (cap.channels, cap.device) == (6, "Casque (HyperX 7.1 Audio)")
    assert world.stream.channels == 6
    n = 4800
    voice = tone(0.1, 48000, 300, amp=0.5)
    for channel, expected in ((0, 0.5), (1, 0.5), (2, 0.707), (3, 0.0), (4, 0.354), (5, 0.354)):
        frames = np.zeros((n, 6), dtype=np.float32)
        frames[:, channel] = voice
        play(world, clock, frames)
        got, sr = cap.snapshot(0.1)
        assert sr == 48000 and len(got) == n
        assert np.max(np.abs(got - voice * expected)) < 1e-3, channel
    loud = np.full((n, 6), 0.9, dtype=np.float32)  # tout à fond partout : pas de dépassement
    play(world, clock, loud)
    got, _ = cap.snapshot(0.1)
    assert np.max(np.abs(got)) <= 1.0
    cap.stop()
    assert_clean(world)


@pytest.mark.parametrize("channels,rate", [(1, 44100), (2, 44100), (8, 96000), (4, 48000), (2, 192000)])
def test_loopback_other_formats(monkeypatch, channels, rate):
    world = FakeWorld(outputs=(("Sortie", channels, rate),))
    install(monkeypatch, world)
    cap, clock = make_capture(world, seconds=2)
    cap.start()
    assert cap.running and (cap.samplerate, cap.channels) == (rate, channels)
    play(world, clock, tone(0.5, rate, amp=0.4))
    x, sr = cap.snapshot()
    assert sr == rate and len(x) == rate // 2 and 0.1 < np.max(np.abs(x)) <= 1.0
    cap.stop()
    assert_clean(world)


def test_loopback_no_packets_means_silence(monkeypatch):
    world = FakeWorld()
    install(monkeypatch, world)
    cap, clock = make_capture(world, seconds=10)
    cap.start()
    assert len(cap.snapshot()[0]) == 0
    clock.advance(1.0)  # le PC ne joue rien : Windows n'envoie aucun paquet
    x, sr = cap.snapshot()
    assert len(x) == 48000 and not x.any()
    play(world, clock, tone(0.5, 48000))
    assert cap.level > 0.3
    clock.advance(1.0)  # de nouveau rien pendant 1 s
    assert cap.level == 0.0  # le vumètre est retombé
    last, _ = cap.snapshot(1.0)
    assert len(last) == 48000 and not last.any()  # la dernière seconde est bien du silence
    x, _ = cap.snapshot()
    assert len(x) == int(2.5 * 48000)
    assert not x[:48000].any() and np.max(np.abs(x[48000:72000])) > 0.45 and not x[72000:].any()
    assert np.array_equal(cap.snapshot()[0], x)  # lire ne change rien
    play(world, clock, tone(0.2, 48000, amp=0.25))  # le son reprend après le trou
    x, _ = cap.snapshot()
    assert len(x) == int(2.7 * 48000)
    assert not x[72000:120000].any() and np.max(np.abs(x[120000:])) == pytest.approx(0.25, abs=1e-3)
    clock.advance(0.3)  # petit trou (irrégularité normale) : pas de silence inventé
    assert len(cap.snapshot()[0]) == int(2.7 * 48000)
    clock.advance(0.7)
    cap.stop()  # le silence jusqu'à l'arrêt reste dans le tampon
    x, _ = cap.snapshot()
    assert len(x) == int(3.7 * 48000) and not x[-48000:].any()
    clock.advance(50)
    assert len(cap.snapshot()[0]) == int(3.7 * 48000)  # arrêté : le temps ne compte plus
    assert_clean(world)


def test_loopback_burst_after_a_stall_is_not_cut_by_silence(monkeypatch):
    world = FakeWorld()
    install(monkeypatch, world)
    cap, clock = make_capture(world)
    cap.start()
    x = tone(1.0, 48000)
    play(world, clock, x[:24000])
    clock.advance(0.4)  # le programme a été ralenti : 0,4 s de paquets arrivent d'un coup
    assert world.stream.feed(x[24000:43200])
    play(world, clock, x[43200:])
    got, _ = cap.snapshot()
    assert len(got) == 48000 and np.max(np.abs(got - x)) < 1e-4


def test_loopback_ring_keeps_only_the_last_seconds(monkeypatch):
    world = FakeWorld()
    install(monkeypatch, world)
    cap, clock = make_capture(world, seconds=2)
    cap.start()
    ramp = (np.arange(5 * 48000) % 30000 / 32767).astype(np.float32)  # valeurs exactes en 16 bits
    play(world, clock, ramp)
    x, sr = cap.snapshot()
    assert len(x) == 2 * 48000 and np.max(np.abs(x - ramp[-96000:])) < 1e-4
    x, _ = cap.snapshot(0.5)
    assert np.max(np.abs(x - ramp[-24000:])) < 1e-4
    clock.advance(1.5)  # 1,5 s de silence : il ne reste que 0,5 s de son au début
    x, _ = cap.snapshot()
    assert len(x) == 96000 and np.max(np.abs(x[:24000] - ramp[-24000:])) < 1e-4 and not x[24000:].any()
    clock.advance(100)  # très long silence : tampon entièrement silencieux, taille inchangée
    x, _ = cap.snapshot()
    assert len(x) == 96000 and not x.any()
    play(world, clock, ramp[:4800])  # un paquet après un très long trou
    x, _ = cap.snapshot()
    assert len(x) == 96000 and not x[:-4800].any() and np.max(np.abs(x[-4800:] - ramp[:4800])) < 1e-4
    huge = (np.arange(3 * 48000) % 20000 / 32767).astype(np.float32)  # paquet plus long que le tampon
    packet = np.round(np.repeat(huge[:, None], 2, axis=1) * 32767).astype("<i2").tobytes()
    assert world.stream.callback(packet, len(huge), {}, 0) == (None, 0)
    x, _ = cap.snapshot()
    assert cap.error is None and len(x) == 96000 and np.max(np.abs(x - huge[-96000:])) < 1e-4
    cap.stop()


def test_loopback_seconds_are_bounded(monkeypatch):
    install(monkeypatch, FakeWorld())
    assert LoopbackCapture(seconds=0).seconds == 1.0
    assert LoopbackCapture(seconds=1e9).seconds == 120.0
    assert LoopbackCapture().seconds == 15.0


def test_loopback_level(monkeypatch):
    world = FakeWorld()
    install(monkeypatch, world)
    cap, clock = make_capture(world)
    assert cap.level == 0.0
    cap.start()
    assert cap.level == 0.0
    world.stream.feed(np.full(480, 0.6, dtype=np.float32))
    assert cap.level == pytest.approx(0.6, abs=1e-3)
    seen = []
    for _ in range(30):
        clock.advance(0.05)
        seen.append(cap.level)
    assert seen == sorted(seen, reverse=True) and seen[0] < 0.6 and seen[-1] == 0.0
    world.stream.feed(np.full(480, 0.6, dtype=np.float32))
    cap.stop()
    assert cap.level == 0.0


# ---------------------------------------------------------------------- choix de la sortie
def test_loopback_named_device(monkeypatch):
    world = FakeWorld(outputs=(STEREO, SURROUND), default=0)
    install(monkeypatch, world)
    for wanted in ("Casque (HyperX 7.1 Audio)", "Casque (HyperX 7.1 Audio) [Loopback]", "hyperx"):
        cap, _ = make_capture(world, device_name=wanted)
        cap.start()
        assert cap.running and cap.device == "Casque (HyperX 7.1 Audio)" and cap.channels == 6
        cap.stop()
    cap, _ = make_capture(world, device_name="Enceinte disparue")
    cap.start()  # sortie mémorisée mais absente : on prend celle par défaut
    assert cap.running and cap.error is None and cap.device == "Haut-parleurs (Realtek(R) Audio)"
    cap.stop()
    cap, _ = make_capture(world, device_name="")
    cap.start()
    assert cap.device == "Haut-parleurs (Realtek(R) Audio)"
    cap.stop()
    assert_clean(world)


def test_loopback_default_without_twin_uses_first_loopback(monkeypatch):
    world = FakeWorld(outputs=(STEREO, SURROUND), default=0)
    world.devices[world.default_output]["name"] = "Sortie renommée"  # plus de jumeau [Loopback]
    install(monkeypatch, world)
    cap, _ = make_capture(world)
    cap.start()
    assert cap.running and cap.device == "Haut-parleurs (Realtek(R) Audio)"
    cap.stop()
    world.default_output = -1  # Windows n'a aucune sortie par défaut
    cap.start()
    assert cap.running
    cap.stop()
    assert LoopbackCapture.devices()[0] == "Haut-parleurs (Realtek(R) Audio)"


# ---------------------------------------------------------------------- cycle de vie
def test_loopback_start_twice_stop_twice(monkeypatch):
    world = FakeWorld()
    install(monkeypatch, world)
    cap, clock = make_capture(world)
    cap.stop()  # stop sans start
    assert cap.error is None and not cap.running and world.instances == []
    cap.start()
    play(world, clock, tone(0.3, 48000))
    cap.start()
    cap.start()
    assert len(world.streams) == 1 and len(our_threads()) == 1
    assert len(cap.snapshot()[0]) == 14400  # le deuxième start n'a rien effacé
    cap.stop()
    cap.stop()
    assert not our_threads() and not cap.running
    cap.start()  # redémarrage : nouveau flux, ce qui était capturé est gardé
    assert cap.running and len(world.streams) == 2 and len(cap.snapshot()[0]) == 14400
    assert world.streams[0].feed(tone(0.1, 48000)) is False  # l'ancien flux est fermé
    cap.stop()
    assert_clean(world)


def test_loopback_scenario_stereo_then_surround_then_silence(monkeypatch):
    """Le joueur passe des enceintes au casque 5.1, puis plus rien ne joue pendant 1 s."""
    world = FakeWorld(outputs=(STEREO, SURROUND), default=0)
    install(monkeypatch, world)
    cap, clock = make_capture(world, seconds=6)
    cap.start()
    play(world, clock, tone(0.5, 48000))
    assert cap.channels == 2 and len(cap.snapshot()[0]) == 24000
    cap.stop()
    world.default_output += 1  # Windows bascule sur le casque
    cap.start()  # même fréquence : le son des enceintes reste dans le tampon
    assert cap.running and cap.channels == 6 and len(cap.snapshot()[0]) == 24000
    frames = np.zeros((24000, 6), dtype=np.float32)
    frames[:, 2] = tone(0.5, 48000)
    play(world, clock, frames)
    clock.advance(1.0)
    x, sr = cap.snapshot()
    assert sr == 48000 and len(x) == 96000
    assert np.max(np.abs(x[:24000])) == pytest.approx(0.5, abs=1e-3)  # enceintes
    assert np.max(np.abs(x[24000:48000])) == pytest.approx(0.5 * 0.707, abs=1e-3)  # casque
    assert not x[48000:].any()
    cap.stop()
    assert_clean(world)


def test_loopback_stop_during_callback(monkeypatch):
    world = FakeWorld()
    install(monkeypatch, world)
    cap, clock = make_capture(world)
    cap.start()
    stream = world.stream
    inside, release = threading.Event(), threading.Event()
    original = cap._on_packet

    def slow(*args):
        inside.set()
        release.wait(5)
        return original(*args)

    cap._on_packet = slow
    feeder = threading.Thread(target=stream.feed, args=(np.full(512, 0.5, dtype=np.float32),))
    feeder.start()
    assert inside.wait(2)
    threading.Timer(0.15, release.set).start()
    t0 = time.monotonic()
    cap.stop()  # attend la fin du callback en cours, sans interblocage
    took = time.monotonic() - t0
    feeder.join(2)
    assert not feeder.is_alive() and 0.1 < took < 2.0
    assert not cap.running and cap.error is None
    assert len(cap.snapshot()[0]) in (0, 512)
    assert_clean(world)


def test_loopback_start_stop_hammer(monkeypatch):
    world = FakeWorld(outputs=(SURROUND,))
    install(monkeypatch, world)
    cap = LoopbackCapture(seconds=1)
    _TO_STOP.append(cap)
    cap._poll = 0.002
    running = threading.Event()
    running.set()
    readers_ok = []

    def feeder():
        block = np.full((256, 6), 0.1, dtype=np.float32)
        while running.is_set():
            for s in world.streams[-1:]:
                s.feed(block)

    def reader():
        while running.is_set():
            x, sr = cap.snapshot(0.2)
            readers_ok.append(sr == 48000 and np.all(np.abs(x) <= 1.0) and cap.level >= 0.0)

    threads = [threading.Thread(target=feeder), threading.Thread(target=reader)]
    for t in threads:
        t.start()
    try:
        for _ in range(40):
            cap.start()
            assert cap.running and cap.error is None
            cap.stop()
            assert not cap.running
    finally:
        running.clear()
        for t in threads:
            t.join(2)
    assert len(world.streams) == 40 and readers_ok and all(readers_ok)
    assert_clean(world)


# ---------------------------------------------------------------------- pannes
@pytest.mark.parametrize("how", ["inactive", "raises"])
def test_loopback_device_disappears(monkeypatch, how):
    world = FakeWorld()
    install(monkeypatch, world)
    cap, clock = make_capture(world)
    cap.start()
    play(world, clock, tone(0.5, 48000))
    stream = world.stream
    if how == "inactive":
        stream.lost = True  # casque débranché : le flux n'est plus actif
    else:
        stream.is_active_raises = True
    assert wait_until(lambda: not cap.running)
    assert wait_until(lambda: not our_threads())  # le fil s'arrête tout seul, sans exception
    assert cap.error and "sortie audio" in cap.error and "Errno" not in cap.error
    assert cap.level == 0.0
    assert len(cap.snapshot()[0]) == 24000  # ce qui était capturé reste disponible
    assert_clean(world)
    cap.stop()  # sans effet, sans erreur
    stream.lost = stream.is_active_raises = False
    cap.start()  # le casque est rebranché : on relance, l'erreur s'efface
    assert cap.running and cap.error is None and len(world.streams) == 2
    cap.stop()
    assert_clean(world)


@pytest.mark.parametrize("exc", [OSError(-9996, "Invalid device"), OSError(-9999, "Unanticipated host error"),
                                 RuntimeError("boom"), MemoryError()])
def test_loopback_open_failure(monkeypatch, exc):
    world = FakeWorld()
    world.open_error = exc
    install(monkeypatch, world)
    cap, _ = make_capture(world)
    cap.start()  # ne lève pas
    assert cap.running is False and "Impossible de capturer" in cap.error
    assert wait_until(lambda: not our_threads())
    assert_clean(world)
    world.open_error = None
    cap.start()
    assert cap.running and cap.error is None
    cap.stop()


def test_loopback_without_library(monkeypatch):
    monkeypatch.setitem(sys.modules, "pyaudiowpatch", None)
    monkeypatch.setattr(recorder, "_platform", lambda: "win32")
    cap = LoopbackCapture()
    cap.start()
    assert not cap.running and cap.error == recorder._LB_MISSING and "PyAudioWPatch" not in cap.error
    cap.stop()


def test_loopback_start_outside_windows_gives_the_same_reason_as_available(monkeypatch):
    monkeypatch.setitem(sys.modules, "pyaudiowpatch", None)
    monkeypatch.setattr(recorder, "_platform", lambda: "linux")
    cap = LoopbackCapture()
    cap.start()
    assert not cap.running and cap.error == LoopbackCapture.available()[1]
    assert "Windows" in cap.error and "retélécharge" not in cap.error
    cap.stop()


# ---------------------------------------------------------------------- relance
def test_loopback_restart_after_loss_keeps_what_was_captured(monkeypatch):
    """La sortie disparaît, l'interface relance : le son d'avant est encore là, puis un blanc."""
    world = FakeWorld()
    install(monkeypatch, world)
    cap, clock = make_capture(world, seconds=5)
    cap.start()
    before = tone(1.0, 48000)
    play(world, clock, before)
    world.stream.lost = True
    assert wait_until(lambda: not cap.running) and cap.error
    world.stream.lost = False
    clock.advance(0.75)  # la capture est restée arrêtée 0,75 s
    cap.start()
    assert cap.running and cap.error is None
    x, sr = cap.snapshot()
    assert sr == 48000 and len(x) == 48000 + 36000
    assert np.max(np.abs(x[:48000] - before)) < 1e-4 and not x[48000:].any()
    after = tone(0.5, 48000, freq=880.0)
    play(world, clock, after)
    x, _ = cap.snapshot()
    assert len(x) == 48000 + 36000 + 24000
    assert np.max(np.abs(x[:48000] - before)) < 1e-4 and np.max(np.abs(x[-24000:] - after)) < 1e-4
    cap.stop()
    assert_clean(world)


def test_loopback_restart_after_a_long_stop_starts_empty(monkeypatch):
    world = FakeWorld()
    install(monkeypatch, world)
    cap, clock = make_capture(world, seconds=2)
    cap.start()
    play(world, clock, tone(1.0, 48000))
    cap.stop()
    clock.advance(2.5)  # plus long que le tampon : il n'y aurait que du silence à garder
    cap.start()
    assert cap.running and len(cap.snapshot()[0]) == 0
    cap.stop()


def test_loopback_restart_on_another_samplerate_starts_empty(monkeypatch):
    world = FakeWorld(outputs=(STEREO, ("Casque USB", 2, 44100)), default=0)
    install(monkeypatch, world)
    cap, clock = make_capture(world, seconds=2)
    cap.start()
    play(world, clock, tone(1.0, 48000))
    cap.stop()
    world.default_output += 1
    cap.start()  # autre fréquence : l'ancien son ne peut pas être gardé tel quel
    assert cap.running and cap.samplerate == 44100 and len(cap.snapshot()[0]) == 0
    cap.stop()


# ---------------------------------------------------------------------- valeurs bizarres
def test_loopback_snapshot_accepts_any_duration(monkeypatch):
    world = FakeWorld()
    install(monkeypatch, world)
    cap, clock = make_capture(world, seconds=2)
    cap.start()
    play(world, clock, tone(0.1, 48000))
    for value, frames in ((float("inf"), 4800), (1e12, 4800), (float("nan"), 4800), ("abc", 4800),
                          ("0.05", 2400), (0.05, 2400), (-1, 0), (float("-inf"), 0), (0, 0)):
        x, sr = cap.snapshot(value)  # ne lève jamais
        assert (len(x), sr) == (frames, 48000), value
    cap.stop()


@pytest.mark.parametrize("value,expected", [(float("nan"), 15.0), (float("inf"), 120.0), (None, 15.0),
                                            ("abc", 15.0), (-3, 1.0), ("6", 6.0), (500, 120.0)])
def test_loopback_seconds_never_raise(value, expected):
    assert LoopbackCapture(seconds=value).seconds == expected


def test_loopback_snapshot_copy_is_exact_and_direct(monkeypatch):
    """Tampon plein qui a fait le tour : la copie est juste, et faite en deux tranches.

    L'ancienne copie case par case fabriquait une table d'indices et une copie de plus
    (5 fois la taille du résultat) pendant que le son attendait : 61 ms au lieu de 15 ms
    mesurés ici pour 120 s de tampon.
    """
    import tracemalloc

    world = FakeWorld()
    install(monkeypatch, world)
    cap, clock = make_capture(world, seconds=120)
    cap.start()
    size = 120 * 48000
    ramp = (np.arange(size, dtype=np.float32) % 1000) / 2000
    with cap._lock:  # comme si 120 s avaient été capturées, la dernière case écrite au milieu
        cap._buf[:] = np.roll(ramp, 12345)
        cap._pos, cap._filled, cap._t_last = 12345, size, clock()
    x, _ = cap.snapshot()
    assert np.array_equal(x, ramp)
    x, _ = cap.snapshot(1.0)
    assert np.array_equal(x, ramp[-48000:])
    with cap._lock:
        cap._pos = 10  # les dernières secondes sont à cheval sur la fin du tampon
    x, _ = cap.snapshot(0.5)
    assert np.array_equal(x, np.roll(np.roll(ramp, 12345), -10)[-24000:])
    del x
    tracemalloc.start()
    try:
        before = tracemalloc.get_traced_memory()[0]
        tracemalloc.reset_peak()
        x, _ = cap.snapshot()
        used = tracemalloc.get_traced_memory()[1] - before
    finally:
        tracemalloc.stop()
    # le résultat, plus une copie pour mesurer la crête (hors verrou) ; l'ancienne façon : 5 fois
    assert x.nbytes <= used < 2.5 * x.nbytes, (used, x.nbytes)
    cap.stop()


def test_loopback_bad_packets_are_ignored(monkeypatch):
    world = FakeWorld()
    install(monkeypatch, world)
    cap, clock = make_capture(world)
    cap.start()
    stream = world.stream
    for junk in (None, b"", b"\x01", b"\x01\x02\x03", b"\x00\x40" * 2 + b"\x7f"):
        assert stream.callback(junk, 0, {}, 0) == (None, 0)  # paContinue
    assert cap.error is None and cap.running
    x, _ = cap.snapshot()
    assert len(x) == 1 and x[0] == pytest.approx(0.5, abs=1e-3)  # la seule trame complète
    cap.stop()


def test_loopback_callback_crash_is_reported_not_raised(monkeypatch):
    world = FakeWorld()
    install(monkeypatch, world)
    cap, clock = make_capture(world)
    cap.start()
    stream = world.stream

    def broken(*args):
        raise ZeroDivisionError("bug")

    cap._on_packet = broken
    assert stream.callback(b"\x00\x00" * 4, 2, {}, 0) == (None, 2)  # paAbort, pas d'exception
    stream._active = False  # PortAudio arrête le flux après paAbort
    assert wait_until(lambda: not cap.running)
    assert cap.error and wait_until(lambda: not our_threads())
    assert_clean(world)


def test_loopback_stop_does_not_hang_on_a_stuck_device(monkeypatch):
    world = FakeWorld()
    install(monkeypatch, world)
    cap, clock = make_capture(world)
    cap._stop_timeout = 0.2
    cap.start()
    stream = world.stream
    stream.hang.clear()  # stop_stream() ne revient plus
    t0 = time.monotonic()
    cap.stop()
    assert time.monotonic() - t0 < 1.5 and not cap.running
    assert stream.feed(np.full(512, 0.5, dtype=np.float32))  # paquets tardifs : ignorés
    assert len(cap.snapshot()[0]) == 0
    cap._stop_timeout = 3.0
    cap.start()  # on peut relancer malgré l'ancien fil bloqué
    assert cap.running and len(world.streams) == 2
    cap.stop()
    stream.hang.set()
    assert wait_until(lambda: stream.closed)


def test_loopback_start_gives_up_when_windows_is_too_slow(monkeypatch):
    world = FakeWorld()
    pa = install(monkeypatch, world)
    gate = threading.Event()
    real_init = pa.PyAudio.__init__

    def slow_init(self):
        gate.wait(10)
        real_init(self)

    pa.PyAudio.__init__ = slow_init
    cap, _ = make_capture(world)
    cap._start_timeout = 0.1
    cap.start()
    assert not cap.running and "ne démarre pas" in cap.error
    gate.set()  # Windows finit par répondre : le fil en retard doit tout refermer tout seul
    assert wait_until(lambda: not our_threads())
    assert not cap.running and "ne démarre pas" in cap.error
    assert_clean(world)
    pa.PyAudio.__init__ = real_init
    cap._start_timeout = 8.0
    cap.start()
    assert cap.running and cap.error is None
    cap.stop()


# ---------------------------------------------------------------------- vraie horloge, bout en bout
def test_loopback_real_time_with_a_pause(monkeypatch):
    """Paquets cadencés par la vraie horloge : son, 1 s sans rien, son."""
    world = FakeWorld()
    install(monkeypatch, world)
    cap = LoopbackCapture(seconds=10)
    _TO_STOP.append(cap)
    cap.start()
    stream = world.stream
    first, second = tone(0.3, 48000, 440), tone(0.3, 48000, 660, amp=0.25)

    def play_live(frames: np.ndarray) -> None:
        t0 = time.monotonic()
        for i in range(0, len(frames), 512):
            delay = t0 + (i + 512) / 48000 - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            assert stream.feed(frames[i:i + 512])

    play_live(first)
    t_pause = time.monotonic()
    time.sleep(1.0)
    during, _ = cap.snapshot(0.5)
    assert len(during) == 24000 and not during.any()  # pendant la pause : du silence, pas du vieux son
    pause = time.monotonic() - t_pause
    play_live(second)
    x, sr = cap.snapshot()
    cap.stop()
    silence = len(x) - len(first) - len(second)
    assert abs(silence / sr - pause) < 0.2, (silence / sr, pause)
    assert np.max(np.abs(x[-len(second):] - second)) < 1e-4  # la reprise est intacte
    start = len(x) - len(second) - silence - len(first)
    assert start >= 0 and np.max(np.abs(x[start:start + len(first)] - first)) < 1e-4
    assert not x[start + len(first):-len(second)].any()
    assert_clean(world)


def test_capture_to_clip_file(monkeypatch, tmp_path):
    """Du son du PC jusqu'au fichier rangé : capture, nettoyage, enregistrement, relecture."""
    from wt_soundboard import clips

    world = FakeWorld(outputs=(SURROUND,))
    install(monkeypatch, world)
    cap, clock = make_capture(world, seconds=6)
    cap.start()
    voice = np.zeros((int(0.8 * 48000), 6), dtype=np.float32)
    voice[:, 2] = tone(0.8, 48000, 300, amp=0.2)
    clock.advance(2.0)
    play(world, clock, voice)
    clock.advance(1.5)
    x, sr = cap.snapshot(6.0)
    cap.stop()
    assert len(x) == int(4.3 * 48000)
    cleaned = clips.clean(x, sr)
    assert abs(len(cleaned) / sr - 0.86) < 0.02  # il ne reste que la voix (+ 30 ms de chaque côté)
    out = clips.save_clip(clips.unique_path(tmp_path / "germany" / "reload", "Feuer frei !"), cleaned, sr)
    assert out.name == "Feuer frei !.wav"
    y, sr2 = clips.load_clip(out)
    assert sr2 == 48000 and len(y) == len(cleaned) and clips.peak_level_db(y) <= -1.4


# ---------------------------------------------------------------------- sons de l'appli (CAPTURE-2)
def noise_voice(seconds: float, sr: int, seed: int, amp: float = 0.15) -> np.ndarray:
    """Une « voix » : bruit filtré, modulé comme des syllabes (rien de périodique)."""
    rng = np.random.default_rng(seed)
    n = int(round(seconds * sr))
    x = np.convolve(rng.standard_normal(n), np.ones(6) / 6, mode="same")
    env = 0.5 + 0.5 * np.sin(2 * np.pi * 4.0 * np.arange(n) / sr) ** 2
    x = x * env
    return (amp * x / np.max(np.abs(x))).astype(np.float32)


def play_with_app(world, clock, cap, game, app_at, app_sound, *, ref_rate=48000,
                  delay=0.08, gain=0.7, block=None, windows_resampler=None, feed=True):
    """Le PC joue ``game`` (48 kHz) ; l'appli joue ``app_sound`` (à ``ref_rate``) dans le casque
    à partir de ``app_at`` secondes. Windows le mélange au jeu ``delay`` s plus tard, à
    ``gain``. L'appli donne une copie de chaque bloc à la capture (sauf ``feed=False``)."""
    n_app = int(round((len(game) / 48000 + 1.0) * ref_rate))
    ref = np.zeros(n_app, np.float32)
    a0 = int(round(app_at * ref_rate))
    ref[a0:a0 + len(app_sound)] = app_sound[:max(0, n_app - a0)]
    heard = windows_resampler(ref) if windows_resampler else ref  # ce que Windows en fait
    heard = heard[:len(game)] if ref_rate == 48000 or windows_resampler else heard
    pc = game.copy()
    d = int(round(delay * 48000))
    pc[d:] += gain * heard[:len(pc) - d]
    stream = world.stream
    step = stream.frames_per_buffer
    block = block or ref_rate // 100
    t0, fed = clock(), 0
    for i in range(0, len(pc), step):
        chunk = pc[i:i + step]
        clock.advance(len(chunk) / stream.rate)
        while feed and fed + block <= len(ref) and t0 + (fed + block) / ref_rate <= clock() + 1e-9:
            stereo = np.repeat(ref[fed:fed + block, None], 2, axis=1)
            cap.feed_reference(stereo, ref_rate, "monitor")
            fed += block
        assert stream.feed(chunk)
    return pc


def db(x: np.ndarray) -> float:
    return 10 * np.log10(max(1e-20, float(np.mean(np.square(x, dtype=np.float64)))))


def test_app_sounds_are_taken_out_of_the_capture(monkeypatch):
    """Le « Canon prêt » de l'appli tombe en plein sur la réplique du jeu : il est retiré."""
    world = FakeWorld()
    install(monkeypatch, world)
    cap, clock = make_capture(world, seconds=10)
    cap.start()
    game = noise_voice(6.0, 48000, seed=1)
    beep = noise_voice(1.2, 48000, seed=2, amp=0.3)
    play_with_app(world, clock, cap, game, 2.0, beep)
    x, sr = cap.snapshot(6.0)
    assert sr == 48000 and len(x) == len(game)
    app_part = x - game
    assert db(app_part) < db(game) - 40  # le son de l'appli n'y est plus (avant : -6 dB)
    assert np.max(np.abs(app_part)) < 0.01 and cap.own_removed > 0.2
    cap.stop()
    assert_clean(world)


def test_app_sounds_out_even_with_another_samplerate_and_delay(monkeypatch):
    """Casque ouvert à 44 100 Hz (MME), Windows mélange à 48 000 Hz avec son propre filtre."""
    from scipy.signal import resample

    world = FakeWorld()
    install(monkeypatch, world)
    cap, clock = make_capture(world, seconds=10)
    cap.start()
    game = noise_voice(6.0, 48000, seed=3)
    beep = noise_voice(0.8, 44100, seed=4, amp=0.3)

    def windows(x):
        return resample(x, int(round(len(x) * 48000 / 44100))).astype(np.float32)

    pc = play_with_app(world, clock, cap, game, 3.5, beep, ref_rate=44100, delay=0.31,
                       gain=0.5, block=441, windows_resampler=windows)
    x, _ = cap.snapshot(6.0)
    before = db(pc - game)
    assert db(x - game) < before - 20  # au moins 100 fois moins fort
    cap.stop()


def test_capture_without_app_sound_is_left_alone(monkeypatch):
    """L'appli joue sur une autre sortie (la capture ne l'entend pas) : rien n'est touché."""
    world = FakeWorld()
    install(monkeypatch, world)
    cap, clock = make_capture(world, seconds=10)
    cap.start()
    game = noise_voice(5.0, 48000, seed=5)
    beep = noise_voice(1.0, 48000, seed=6, amp=0.3)
    play_with_app(world, clock, cap, game, 1.0, beep, gain=0.0)  # copie donnée, mais pas entendu
    x, _ = cap.snapshot(5.0)
    assert np.max(np.abs(x - game)) < 1e-4 and cap.own_removed == 0.0
    cap.stop()


def test_reference_is_ignored_while_not_listening_and_never_raises(monkeypatch):
    world = FakeWorld()
    install(monkeypatch, world)
    cap, clock = make_capture(world, seconds=5)
    cap.feed_reference(np.ones((480, 2), np.float32), 48000)  # écoute arrêtée : rien gardé
    assert cap._refs == {}
    cap.start()
    for bad in (None, "abc", np.ones((2, 2, 2)), np.ones(0), [[1.0, 2.0]]):
        cap.feed_reference(bad, 48000)  # jamais d'exception dans le rappel audio
    cap.feed_reference(np.ones(480, np.float32), 0)
    cap.feed_reference(np.ones(480, np.float32), "x")
    play(world, clock, tone(1.0, 48000))
    x, _ = cap.snapshot()
    assert len(x) == 48000
    cap.stop()


# ---------------------------------------------------------------------- sortie de Windows changée (CAPTURE-1)
def test_automatic_listening_sees_windows_switch_to_another_output(monkeypatch):
    """Casque branché après le lancement : Windows change de sortie, l'écoute le voit."""
    world = FakeWorld(outputs=(STEREO, SURROUND), default=0)
    install(monkeypatch, world)
    current = {"id": "{haut-parleurs}"}
    monkeypatch.setattr(recorder, "_default_output_id", lambda: current["id"])
    cap, clock = make_capture(world, seconds=5)
    cap._follow = 0.02
    cap.start()
    assert cap.device == "Haut-parleurs (Realtek(R) Audio)" and not cap.default_moved
    time.sleep(0.1)
    assert not cap.default_moved  # rien n'a changé
    play(world, clock, tone(1.0, 48000))
    current["id"] = "{casque}"
    world.default_output += 1
    assert wait_until(lambda: cap.default_moved)
    assert cap.running and cap.error is None  # elle continue en attendant qu'on la relance
    cap.stop()
    cap.start()  # la relance suit la nouvelle sortie et garde ce qui était déjà capturé
    assert cap.device == "Casque (HyperX 7.1 Audio)" and not cap.default_moved
    assert len(cap.snapshot()[0]) >= 48000
    time.sleep(0.1)
    assert not cap.default_moved
    cap.stop()
    assert_clean(world)


def test_chosen_device_or_unreadable_windows_never_moves(monkeypatch):
    world = FakeWorld(outputs=(STEREO, SURROUND), default=0)
    install(monkeypatch, world)
    ids = iter(["{a}", "{b}", "{c}", "{d}"] * 100)
    monkeypatch.setattr(recorder, "_default_output_id", lambda: next(ids))
    cap, _ = make_capture(world, device_name="Haut-parleurs (Realtek(R) Audio)")
    cap._follow = 0.01
    cap.start()
    time.sleep(0.1)
    assert not cap.default_moved  # appareil choisi à la main : on ne le change pas
    cap.stop()
    monkeypatch.setattr(recorder, "_default_output_id", lambda: None)  # Windows ne répond pas
    cap2, _ = make_capture(world)
    cap2._follow = 0.01
    cap2.start()
    time.sleep(0.1)
    assert cap2.running and not cap2.default_moved
    cap2.stop()


def test_default_output_id_outside_windows_is_none(monkeypatch):
    monkeypatch.setattr(recorder, "_platform", lambda: "linux")
    assert recorder._default_output_id() is None


def test_lost_output_does_not_ask_to_restart_by_hand():
    """La page relance l'écoute toute seule : le message ne dit pas « Relance-la »."""
    assert "Relance" not in recorder._LB_LOST and "débranchée" in recorder._LB_LOST


def test_snapshot_copies_only_the_useful_part_of_the_app_sounds(monkeypatch):
    """Le verrou des sons de l'appli est aussi pris dans le rappel audio des sorties : F6 ne doit
    copier que le morceau utile (quelques secondes), pas les 31 s gardées (sinon le son peut
    craquer au moment où on garde)."""
    world = FakeWorld()
    install(monkeypatch, world)
    cap, clock = make_capture(world, seconds=30)
    cap.start()
    game = noise_voice(20.0, 48000, seed=7)
    beep = noise_voice(1.0, 48000, seed=8, amp=0.3)
    play_with_app(world, clock, cap, game, 16.5, beep)
    copied: list[int] = []
    real = recorder._OwnSound.chrono

    def chrono(self, last=None):
        out = real(self, last)
        copied.append(len(out))
        return out

    monkeypatch.setattr(recorder._OwnSound, "chrono", chrono)
    x, _ = cap.snapshot(6.0)
    assert copied and max(copied) < 8 * 48000  # 6 s + la marge, pas 21 s
    assert db(x - game[-len(x):]) < db(game) - 35  # et le son de l'appli est toujours retiré
    cap.stop()
