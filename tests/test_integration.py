"""Intégration du direct dans le cœur : effet radio sur la voix, musique de fond, écrêtage doux,
réglages à chaud, pannes, « M'écouter », fils. Aucune vraie carte son : tout est simulé."""

import collections
import json
import logging
import subprocess
import sys
import threading
import time
import types

import numpy as np
import pytest

from wt_soundboard import audio as audio_mod
from wt_soundboard import clips, library, livefx
from wt_soundboard.audio import AudioEngine, LiveError, MicSource, OutputMixer, soft_clip
from wt_soundboard.config import DEFAULTS, Config
from wt_soundboard.engine import Engine
from wt_soundboard.library import SoundLibrary

sf = pytest.importorskip("soundfile")
pytest.importorskip("scipy")

RATE = 48000
BLOCK = 480


# ====================================================================== faux matériel
class FakeStream:
    def __init__(self, sd, kind, device=None, samplerate=None, channels=None, dtype=None,
                 callback=None, latency=None):
        self.kind, self.device, self.samplerate, self.channels = kind, device, samplerate, channels
        self.callback = callback
        self.active = self.closed = False
        sd.streams.append(self)

    def start(self):
        self.active = True

    def stop(self):
        self.active = False

    def close(self):
        self.closed = True


class FakeSD:
    """Faux sounddevice : une liste de périphériques, aucun son réel."""

    def __init__(self, devices, default_out=-1, default_in=-1, rate=48000.0):
        self.devices = [{"name": name, "hostapi": 0, "max_input_channels": ins,
                         "max_output_channels": outs, "default_samplerate": rate}
                        for name, ins, outs in devices]
        self.default = types.SimpleNamespace(device=[default_in, default_out])
        self.streams: list[FakeStream] = []

    def query_devices(self, device=None, kind=None):
        return self.devices if device is None else self.devices[device]

    def query_hostapis(self, index=None):
        apis = [{"name": "MME", "default_input_device": self.default.device[0]}]
        return apis if index is None else apis[index]

    def OutputStream(self, **kw):  # noqa: N802
        return FakeStream(self, "output", **kw)

    def InputStream(self, **kw):  # noqa: N802
        return FakeStream(self, "input", **kw)

    def stream(self, kind):
        return next(s for s in self.streams if s.kind == kind and not s.closed)


CABLE_IN = ("CABLE Input (VB-Audio Virtual Cable)", 0, 2)
CABLE_OUT = ("CABLE Output (VB-Audio Virtual Cable)", 2, 0)
HEADSET = ("Casque (Realtek(R) Audio)", 0, 2)
MIC = ("Microphone (Realtek(R) Audio)", 1, 0)
FULL = [CABLE_IN, HEADSET, MIC, CABLE_OUT]


def make_mic(rate=RATE, seconds=10.0) -> MicSource:
    """Vrai MicSource sans flux : on y pousse la voix à la main."""
    mic = MicSource.__new__(MicSource)
    mic.target_rate = mic.rate = rate
    mic.max_frames = int(rate * seconds)
    mic._chunks = collections.deque()
    mic._count = 0
    mic._lock = threading.Lock()
    mic._phase = 0.0
    mic.stream = None
    return mic


def speech(seconds=4.0, rate=RATE, level=0.3, seed=3) -> np.ndarray:
    """Pseudo-parole : voyelle (harmoniques de 140 Hz) hachée en syllabes, avec des silences."""
    t = np.arange(int(seconds * rate)) / rate
    rng = np.random.default_rng(seed)
    vowel = sum(np.sin(2 * np.pi * 140 * k * t + rng.uniform(0, 6)) / k for k in range(1, 18))
    syll = np.clip(np.sin(2 * np.pi * 3.5 * t), 0, None) ** 0.6
    phrase = (np.sin(2 * np.pi * 0.4 * t) > -0.3).astype(float)
    x = vowel * syll * phrase + 0.002 * rng.standard_normal(len(t))
    return (level * x / np.abs(x).max()).astype(np.float32)


class FakeRadio:
    """Faux RadioVoice : divise la voix par deux ; peut tomber en panne."""

    def __init__(self, samplerate=RATE, **settings):
        self.samplerate = samplerate
        self.settings = dict(settings)
        self.sets: list[dict] = []
        self.resets = 0
        self.fail = False
        self.talking = False
        self.calls = 0

    def set(self, **kw):
        self.sets.append(kw)
        self.settings.update(kw)

    def process(self, block, out=None):
        self.calls += 1
        if self.fail:
            raise RuntimeError("effet cassé")
        self.talking = bool(np.abs(block).max() > 0.01) if len(block) else False
        return (block * 0.5).astype(np.float32)

    def reset(self):
        self.resets += 1
        self.talking = False


class FakeSource:
    """Fausse AppAudioSource : rend une valeur fixe ou un signal ; a un vrai fil de surveillance."""

    created: list["FakeSource"] = []

    def __init__(self, exe, target_rate, **kw):
        self.exe, self.target_rate = exe, int(target_rate)
        self.name = exe.rsplit(".", 1)[0]
        self.attached, self.error, self.level = True, None, 0.42
        self.value = 1.0
        self.signal: np.ndarray | None = None
        self.pos = 0
        self.reads = 0
        self.frames_read = 0
        self.fail = False
        self.started = self.closed = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        FakeSource.created.append(self)

    @property
    def status(self):
        return self.error or f"{self.name} : branché, tes coéquipiers entendent la musique."

    def start(self):
        self.started = True
        self._thread = threading.Thread(target=self._stop.wait, name="appaudio-surveillance",
                                        daemon=True)
        self._thread.start()

    def close(self):
        self.closed = True
        self.attached = False
        self._stop.set()
        if self._thread is not None:
            self._thread.join(3)

    def read(self, frames):
        self.reads += 1
        self.frames_read += frames
        if self.fail:
            raise RuntimeError("source cassée")
        if self.signal is not None:
            idx = (self.pos + np.arange(frames)) % len(self.signal)
            self.pos += frames
            return self.signal[idx]
        return np.full(frames, self.value, np.float32)


@pytest.fixture
def fake_apps(monkeypatch):
    """Remplace appaudio dans audio.py par un faux module (disponible, sources factices)."""
    FakeSource.created = []
    fake = types.SimpleNamespace(available=lambda: (True, ""), AppAudioSource=FakeSource)
    monkeypatch.setattr(audio_mod, "appaudio", fake)
    return fake


def bare_cable(mic=True, rate=RATE, channels=2, volume=1.0) -> OutputMixer:
    return OutputMixer(None, volume, mic=make_mic(rate) if mic else None, samplerate=rate,
                       channels=channels, open_stream=False)


def bare_engine(tmp_path, mic=True, monitor=True, **settings):
    """AudioEngine avec des mixeurs sans flux : on appelle mix() à la main."""
    cfg = Config(tmp_path / "config.json")
    cfg.data.update(settings)
    engine = AudioEngine(cfg, SoundLibrary(cfg.sounds_path))
    engine.cable = bare_cable(mic)
    if monitor:
        engine.monitor = OutputMixer(None, 0.5, samplerate=RATE, channels=2, open_stream=False)
    return cfg, engine


def started_engine(tmp_path, monkeypatch, devices=FULL, **settings):
    sd = FakeSD(devices, default_out=1, default_in=2)
    monkeypatch.setattr(audio_mod, "sd", sd)
    cfg = Config(tmp_path / "config.json")
    cfg.data.update(settings)
    engine = AudioEngine(cfg, SoundLibrary(cfg.sounds_path))
    engine.start()
    return cfg, engine, sd


def settle(engine, timeout=5.0):
    """Attend que le fil du direct ait fini son montage."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        with engine._kick_lock:
            idle = engine._worker is None and not engine._dirty
        if idle and engine._live_plan() == engine._live_done:
            return
        time.sleep(0.005)
    raise AssertionError("le fil du direct n'a pas fini")


def run(mixer, blocks, frames=BLOCK, voice=None, start=0):
    """Fait tourner le mixeur ``blocks`` fois en poussant la voix au fur et à mesure."""
    out = []
    for i in range(blocks):
        if voice is not None:
            mixer.mic.push(voice[start + i * frames:start + (i + 1) * frames])
        out.append(mixer.mix(frames))
    return np.concatenate(out)


def max_jump(x) -> float:
    return float(np.abs(np.diff(x, axis=0)).max())


# ====================================================================== écrêtage doux
def test_soft_clip_is_bit_exact_below_the_knee_and_smooth_above():
    rng = np.random.default_rng(0)
    quiet = (0.9 * rng.uniform(-1, 1, (4800, 2))).astype(np.float32)
    quiet[0, 0], quiet[1, 1] = 0.9, -0.9  # pile sur le genou
    work = quiet.copy()
    assert soft_clip(work) == pytest.approx(0.9)
    assert np.array_equal(work, quiet)  # transparent : rien n'a bougé, au bit près

    ramp = np.linspace(-3.0, 3.0, 60001, dtype=np.float32)[:, None].copy()
    shaped = ramp.copy()
    peak = soft_clip(shaped)
    assert peak <= 1.0 and np.abs(shaped).max() <= 1.0
    inside = np.abs(ramp) <= 0.9
    assert np.array_equal(shaped[inside], ramp[inside])
    assert np.all(np.diff(shaped[:, 0]) >= 0)  # jamais de retour en arrière
    assert np.allclose(shaped, -shaped[::-1], atol=1e-6)  # même arrondi en haut et en bas
    slope = np.diff(shaped[:, 0]) / np.diff(ramp[:, 0])
    assert slope.max() <= 1.0 + 1e-3
    assert np.abs(np.diff(slope)).max() < 0.01  # pas de cassure : la pente change en douceur
    assert 0.95 < float(shaped[ramp[:, 0] >= 1.0][0, 0]) < 0.98  # 1,0 en entrée sort vers 0,976


def test_soft_clip_does_not_flatten_a_loud_mix_like_a_hard_clip_and_kills_nan():
    t = np.arange(RATE) / RATE
    loud = (1.25 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)[:, None].copy()
    hard = np.clip(loud, -1, 1)
    soft_clip(loud)
    assert np.abs(loud).max() < 1.0
    assert (np.abs(hard) == 1.0).mean() > 0.3  # l'ancien écrêtage : un tiers du temps à plat
    assert (np.abs(np.diff(loud[:, 0])) == 0).mean() < 0.01  # le nouveau : jamais à plat
    bad = np.array([[0.2], [np.nan], [np.inf], [-np.inf], [0.5]], np.float32)
    assert soft_clip(bad) <= 1.0
    assert np.isfinite(bad).all() and bad[0, 0] == np.float32(0.2) and bad[4, 0] == 0.5
    assert bad[1, 0] == 0.0 and bad[2, 0] == pytest.approx(1.0) and bad[3, 0] == pytest.approx(-1.0)
    assert soft_clip(np.zeros((0, 2), np.float32)) == 0.0


# ====================================================================== tout activé
def _everything(music_volume=0.25, real_radio=True):
    cable = bare_cable()
    monitor = OutputMixer(None, 0.5, samplerate=RATE, channels=2, open_stream=False)
    cable.radio = livefx.RadioVoice(RATE, seed=1) if real_radio else FakeRadio()
    source = FakeSource("Spotify.exe", RATE)
    t = np.arange(RATE) / RATE
    source.signal = (0.8 * np.sin(2 * np.pi * 330 * t)).astype(np.float32)
    cable.music, cable.music_volume = source, music_volume
    return cable, monitor, source


def test_mix_with_everything_on_is_clean(tmp_path):
    cable, monitor, source = _everything()
    voice = speech(4.0)
    t = np.arange(int(1.5 * RATE)) / RATE
    sound = (0.9 * np.sin(2 * np.pi * 500 * t) * np.exp(-2 * t)).astype(np.float32)[:, None]
    sound = np.repeat(sound, 2, axis=1)
    outs, mons = [], []
    for i in range(400):
        if i == 60:
            assert cable.play(sound, 0.9) > 0 and monitor.play(sound, 0.9) > 0
        cable.mic.push(voice[i * BLOCK:(i + 1) * BLOCK])
        outs.append(cable.mix(BLOCK))
        mons.append(monitor.mix(BLOCK))
    out, mon = np.concatenate(outs), np.concatenate(mons)
    assert out.shape == (400 * BLOCK, 2) and out.dtype == np.float32
    assert np.isfinite(out).all() and np.isfinite(mon).all()
    assert np.abs(out).max() < 1.0  # voix + son + musique : arrondi, jamais collé au plafond
    assert (np.abs(out) >= 0.9999).sum() == 0
    assert np.abs(out[:, 0]).max() > 0.9  # le scénario dépasse bien le genou : l'arrondi a servi
    assert np.array_equal(out[:, 0], out[:, 1])
    # la musique n'est lue que par le faux micro, bloc par bloc, et n'arrive jamais au casque
    assert source.reads == 400 and source.frames_read == 400 * BLOCK
    assert monitor.music is None and monitor.radio is None
    assert not mon[:60 * BLOCK].any()  # avant le son : silence complet dans le casque
    expected = np.zeros_like(mon)
    expected[60 * BLOCK:60 * BLOCK + len(sound)] = sound * 0.9 * 0.5
    assert np.allclose(mon, expected, atol=1e-6)  # le casque = le son seul (ni voix ni musique)
    assert cable.radio is not None and not cable.problems
    assert cable.music_meter.value() > 0 and cable.mic_meter.value() > 0


def test_normal_mix_is_untouched_by_the_final_stage():
    """Un mélange normal (sous le genou) sort exactement comme la somme de ses parties."""
    cable = bare_cable()
    source = FakeSource("Spotify.exe", RATE)
    source.value = 0.5
    cable.music, cable.music_volume, cable._music_gain = source, 0.25, 0.25
    cable.mic.push(np.full(BLOCK, 0.3, np.float32))
    cable.play(np.full((BLOCK, 2), 0.4, np.float32))
    out = cable.mix(BLOCK)
    # dernier échantillon du bloc : la musique a fini de baisser d'un cran (son en cours)
    step = (BLOCK / RATE) * 0.75 / audio_mod.MUSIC_DUCK_ATTACK
    want = np.float32(0.4) + np.float32(0.3) + np.float32(0.5) * np.float32(0.25 * (1 - step))
    assert out[-1, 0] == pytest.approx(float(want), abs=1e-6)
    assert np.abs(out).max() < 0.9


# ====================================================================== musique : volume, baisse
def _music_only(volume=0.5, frames=BLOCK, value=1.0):
    cable = bare_cable(mic=False)
    source = FakeSource("Spotify.exe", RATE)
    source.value = value
    cable.music, cable.music_volume = source, volume
    out = run(cable, int(0.2 * RATE / frames), frames)  # le volume monte en douceur depuis 0
    return cable, source, out


def test_music_fades_in_and_follows_the_volume_without_clicks():
    for frames in (64, 480, 1024):
        cable, source, start = _music_only(0.5, frames, value=0.8)  # 0,8 : sous le genou final
        assert start[0, 0] < 0.01 and start[-1, 0] == pytest.approx(0.4)
        limit = 0.8 / (audio_mod.MUSIC_FADE * RATE) + 1e-6  # pente maximale du volume
        assert max_jump(start) <= limit
        cable.music_volume = 1.0  # le curseur saute d'un coup
        up = run(cable, int(0.1 * RATE / frames), frames)
        cable.music_volume = 0.0
        down = run(cable, int(0.1 * RATE / frames), frames)
        whole = np.concatenate([start, up, down])
        assert max_jump(whole) <= limit  # aucun saut, même avec de tout petits blocs
        assert up[-1, 0] == pytest.approx(0.8) and down[-1, 0] == 0.0
        assert not down[-frames:].any()  # volume à zéro : plus rien du tout


def test_music_ducks_while_a_sound_plays_then_comes_back():
    cable, source, _ = _music_only(0.5)
    blocks_per_10ms = 1  # 480 échantillons à 48 kHz
    cable.play(np.zeros((int(0.6 * RATE), 2), np.float32))  # un son (muet, pour ne voir que la musique)
    during = run(cable, 60 * blocks_per_10ms)[:, 0]
    low = 0.5 * audio_mod.MUSIC_DUCK_GAIN
    assert 20 * np.log10(audio_mod.MUSIC_DUCK_GAIN) == pytest.approx(-12.0, abs=0.1)
    assert np.all(np.diff(during) <= 1e-7)  # ça ne fait que descendre
    assert during[int(0.04 * RATE)] == pytest.approx((0.5 + low) / 2, abs=0.02)  # à mi-chemin à 40 ms
    assert during[int(0.085 * RATE)] == pytest.approx(low, abs=1e-4)  # en bas après ~80 ms
    assert during[-1] == pytest.approx(low, abs=1e-6)
    after = run(cable, 60)[:, 0]  # le son est fini
    assert not cable.busy
    assert np.all(np.diff(after) >= -1e-7)
    assert after[int(0.2 * RATE)] == pytest.approx((0.5 + low) / 2, abs=0.02)  # à mi-chemin à 200 ms
    assert after[int(0.41 * RATE)] == pytest.approx(0.5, abs=1e-4)  # revenu après ~400 ms
    assert max_jump(np.concatenate([during, after])) < 2e-4  # ni clic à la baisse ni au retour
    # un son relancé pendant le retour : ça redescend de là où on en est, sans saut
    cable.play(np.zeros((BLOCK * 30, 2), np.float32))
    run(cable, 30)
    half = run(cable, 10)[:, 0]
    cable.play(np.zeros((BLOCK * 30, 2), np.float32))
    again = run(cable, 30)[:, 0]
    assert max_jump(np.concatenate([half, again])) < 2e-4 and again[-1] == pytest.approx(low, abs=1e-6)


def test_no_ducking_when_the_options_are_off():
    cable, source, _ = _music_only(0.5)
    cable.music_duck = False
    cable.play(np.zeros((BLOCK * 30, 2), np.float32))
    assert np.allclose(run(cable, 40)[:, 0], 0.5)
    cable.music_duck = True
    cable.music_duck_voice = False
    cable.mic = make_mic()
    cable.mic.push(np.full(BLOCK * 30, 0.2, np.float32))  # case décochée : parler ne baisse rien
    assert np.allclose(run(cable, 30)[:, 0], 0.5 + 0.2, atol=1e-6)


# ====================================================================== musique : baisse quand tu parles
def _music_and_mic(volume=0.5):
    """Faux micro avec la musique (valeur fixe 1,0) déjà montée à ``volume``."""
    cable = bare_cable()
    source = FakeSource("Spotify.exe", RATE)
    cable.music, cable.music_volume = source, volume
    run(cable, 20, voice=np.zeros(BLOCK * 20, np.float32))
    assert cable._music_gain == pytest.approx(volume)
    return cable


def _talk(seconds_on, seconds_off, syllable=0.15, level=0.2):
    """Phrase simulée : syllabes de ``syllable`` s séparées par autant de silence, puis silence."""
    t = np.arange(int(seconds_on * RATE)) / RATE
    on = level * np.sin(2 * np.pi * 200 * t) * ((t // syllable) % 2 == 0)
    return np.concatenate([on, np.zeros(int(seconds_off * RATE))]).astype(np.float32)


def _music_part(cable, voice):
    """Ce que la musique met dans le micro (la voix passe telle quelle : on la retire)."""
    out = run(cable, len(voice) // BLOCK, voice=voice)[:, 0]
    return out - voice[:len(out)]


def test_music_ducks_while_you_talk_and_comes_back_softly():
    cable = _music_and_mic(0.5)
    assert cable.music_duck_voice is True  # allumé par défaut
    low = 0.5 * audio_mod.MUSIC_DUCK_GAIN
    voice = _talk(1.2, 1.6)  # 1,2 s de phrase (syllabes hachées), puis 1,6 s de silence
    music = _music_part(cable, voice)
    at = lambda s: music[int(s * RATE)]  # noqa: E731
    assert music.max() <= 0.5 + 1e-6 and music.min() >= low - 1e-6  # jamais hors des bornes
    assert at(0.005) == pytest.approx(0.5, abs=1e-6)  # le tout début d'un mot ne coupe rien
    assert at(0.15) == pytest.approx(low, abs=1e-4)  # en bas ~110 ms après le début de la voix
    assert np.all(np.diff(music[:int(0.15 * RATE)]) <= 1e-7)  # descente sans rebond
    # entre les syllabes (150 ms de silence) : elle reste en bas, pas de pompage
    back = 1.05 + audio_mod.VOICE_HOLD  # dernière syllabe finie à 1,05 s, puis le maintien
    assert np.ptp(music[int(0.15 * RATE):int((back - 0.01) * RATE)]) < 1e-5
    # fin de la phrase : maintien VOICE_HOLD, puis remontée douce en MUSIC_DUCK_RELEASE
    rise = music[int(back * RATE):]
    assert np.all(np.diff(rise) >= -1e-7)
    assert at(back + audio_mod.MUSIC_DUCK_RELEASE / 2) == pytest.approx((0.5 + low) / 2, abs=0.03)
    assert at(back + audio_mod.MUSIC_DUCK_RELEASE + 0.03) == pytest.approx(0.5, abs=1e-4)
    assert music[-1] == pytest.approx(0.5, abs=1e-6) and not cable.talking
    # aucune marche : la pente reste celle d'une rampe de ~80 ms au plus (pas de clic)
    assert np.abs(np.diff(music)).max() <= 0.5 * 0.75 / (audio_mod.MUSIC_DUCK_ATTACK * RATE) + 1e-6
    assert not cable.problems


def test_a_click_or_quiet_noise_does_not_duck_the_music():
    cable = _music_and_mic(0.3)
    click = np.zeros(BLOCK * 40, np.float32)
    click[1000:1200] = 0.5  # clic de clavier de ~4 ms
    noise = (0.004 * np.random.default_rng(1).standard_normal(BLOCK * 40)).astype(np.float32)
    for voice in (click, noise):  # bruit de fond sous le seuil (-40 dB)
        assert np.allclose(_music_part(cable, voice), 0.3, atol=1e-6)
        assert not cable.talking


def test_talking_follows_the_threshold_and_the_depth_setting():
    cable = _music_and_mic(0.8)
    cable.music_duck_gain = 10 ** (-6 / 20)  # « De combien » réglé à -6 dB
    music = _music_part(cable, _talk(0.6, 0.0))
    assert music[-1] == pytest.approx(0.8 * 10 ** (-6 / 20), abs=1e-4)
    # un seuil plus haut (micro bruyant) : la même voix ne compte plus comme « tu parles »
    cable = _music_and_mic(0.8)
    cable.voice_threshold = 10 ** (-10 / 20)
    assert np.allclose(_music_part(cable, _talk(0.6, 0.0)), 0.8, atol=1e-6)


def test_talking_and_a_sound_together_duck_only_once():
    cable = _music_and_mic(0.5)
    low = 0.5 * audio_mod.MUSIC_DUCK_GAIN
    cable.play(np.zeros((int(0.8 * RATE), 2), np.float32))
    music = _music_part(cable, _talk(1.0, 0.2))
    assert music.min() >= low - 1e-6 and music[-1] == pytest.approx(low, abs=1e-4)
    # le son s'arrête mais tu parles encore : elle reste en bas, sans remonter entre les deux
    assert np.ptp(music[int(0.15 * RATE):]) < 1e-5


def test_voice_detection_costs_nothing_without_a_mic():
    cable, source, _ = _music_only(0.5)
    assert not cable.talking
    cable._voice_hold = 1.0  # même un état resté « tu parles » ne baisse rien sans micro
    assert np.allclose(run(cable, 5)[:, 0], 0.5)
    assert not cable.talking  # et personne ne parle dans un micro débranché


def test_music_comes_back_with_mic_noise_just_under_the_threshold():
    """Micro qui souffle à -44 dB (ventilateur, PC bruyant) : sous le seuil de -40 dB, mais
    au-dessus de la marge de maintien (-46 dB). La musique doit quand même remonter quand tu te
    tais (avant : elle restait baissée pour toujours après la première phrase)."""
    cable = _music_and_mic(0.5)
    low = 0.5 * audio_mod.MUSIC_DUCK_GAIN
    rng = np.random.default_rng(7)
    noise = lambda s: (0.0063 * rng.standard_normal(int(s * RATE))).astype(np.float32)  # noqa: E731
    assert np.allclose(_music_part(cable, noise(1.0)), 0.5, atol=1e-6)  # le souffle seul : rien
    phrase = _talk(1.2, 0.0)
    music = _music_part(cable, phrase + noise(1.2))
    assert music[-1] == pytest.approx(low, abs=1e-4)  # tu parles : elle baisse
    after = _music_part(cable, noise(4.0))
    # dernière syllabe finie à 1,05 s : on tient encore un peu (voix qui faiblit)…
    assert after[int(0.3 * RATE)] == pytest.approx(low, abs=1e-4)
    # …mais au plus VOICE_KEEP_MAX + VOICE_HOLD, puis elle remonte en MUSIC_DUCK_RELEASE
    back = (audio_mod.VOICE_KEEP_MAX + audio_mod.VOICE_HOLD + audio_mod.MUSIC_DUCK_RELEASE
            - 0.15 + 0.05)  # (0,15 s de silence déjà passées dans la phrase)
    assert back < 2.0
    assert np.allclose(after[int(back * RATE):], 0.5, atol=1e-4)
    assert not cable.talking and np.all(np.diff(after) >= -1e-7)


def test_muted_voice_does_not_duck_the_music():
    """Volume de ta voix à 0 (Réglages) : tes coéquipiers ne t'entendent pas, la musique ne
    baisse donc pas quand tu parles (elle baisse toujours pendant un son)."""
    cable = _music_and_mic(0.5)
    cable.mic_volume = 0.0
    voice = _talk(0.6, 0.0)
    music = run(cable, len(voice) // BLOCK, voice=voice)[:, 0]  # (ta voix n'y est pas)
    assert np.allclose(music, 0.5, atol=1e-6) and cable.talking
    cable.play(np.zeros((int(0.3 * RATE), 2), np.float32))
    assert _music_part(cable, np.zeros(int(0.2 * RATE), np.float32))[-1] == pytest.approx(
        0.5 * audio_mod.MUSIC_DUCK_GAIN, abs=1e-4)


# ====================================================================== effet radio dans le mixeur
def test_radio_touches_the_voice_only():
    cable = bare_cable()
    cable.radio = FakeRadio()
    cable.mic.push(np.full(BLOCK * 2, 0.4, np.float32))
    cable.mix(BLOCK)  # bloc d'allumage (fondu)
    cable.play(np.full((BLOCK, 2), 0.3, np.float32))
    source = FakeSource("Spotify.exe", RATE)
    source.value = 0.2
    cable.music, cable.music_volume, cable._music_gain, cable.music_duck = source, 1.0, 1.0, False
    out = cable.mix(BLOCK)
    # voix 0,4 divisée par deux par l'effet ; son 0,3 et musique 0,2 intacts
    assert np.allclose(out, 0.2 + 0.3 + 0.2, atol=1e-6)
    assert cable.mic_meter.value() == pytest.approx(0.4, abs=0.01)  # vumètre : le vrai micro


def test_radio_switches_on_off_and_swaps_with_a_fade():
    cable = bare_cable()
    cable.mic.push(np.full(BLOCK * 8, 0.4, np.float32))
    dry = cable.mix(BLOCK)[:, 0]
    first = FakeRadio()
    cable.radio = first
    on = cable.mix(BLOCK)[:, 0]
    wet = cable.mix(BLOCK)[:, 0]
    assert np.allclose(dry, 0.4) and np.allclose(wet, 0.2)
    assert on[0] == pytest.approx(0.4, abs=0.001) and on[-1] == pytest.approx(0.2)
    assert max_jump(np.concatenate([dry, on, wet])) < 0.001  # fondu sur le bloc : pas de marche
    second = FakeRadio()
    second.process = lambda block, out=None: (block * 0.25).astype(np.float32)
    cable.radio = second  # échange (fréquence changée…) : fondu aussi, l'ancien est remis à zéro
    swap = cable.mix(BLOCK)[:, 0]
    assert swap[-1] == pytest.approx(0.1) and max_jump(np.concatenate([wet, swap])) < 0.001
    assert first.resets == 1
    cable.radio = None
    off = cable.mix(BLOCK)[:, 0]
    back = cable.mix(BLOCK)[:, 0]
    assert np.allclose(back, 0.4) and max_jump(np.concatenate([swap, off, back])) < 0.001
    assert second.resets == 1 and cable._radio_live is None  # reset() au moment de la coupure


def test_real_radio_live_settings_and_toggle_make_no_click():
    cable = bare_cable()
    t = np.arange(RATE * 6) / RATE
    voice = (0.3 * np.sin(2 * np.pi * 200 * t)).astype(np.float32)
    radio = livefx.RadioVoice(RATE, amount=0.6, crackle=0.0, squelch=False, seed=5)
    pos = 0

    def go(blocks):
        nonlocal pos
        out = run(cable, blocks, voice=voice, start=pos)[:, 0]
        pos += blocks * BLOCK
        return out

    dry = go(50)
    cable.radio = radio
    turn_on = go(1)
    go(149)  # le premier mot sert à régler le niveau
    steady = go(50)
    natural = max(max_jump(dry), max_jump(steady))
    assert max_jump(np.concatenate([dry[-BLOCK:], turn_on])) <= 1.5 * natural + 0.01
    radio.set(amount=1.0)  # curseur poussé à fond d'un coup
    moved = go(30)
    radio.set(amount=0.2, crackle=0.0)
    moved2 = go(30)
    assert max_jump(np.concatenate([steady[-BLOCK:], moved, moved2])) <= 0.05
    last = go(1)
    cable.radio = None
    turn_off = go(1)
    after = go(5)
    assert max_jump(np.concatenate([last, turn_off, after])) <= 1.5 * max(natural, max_jump(last)) + 0.01
    assert np.allclose(after[-BLOCK:], voice[pos - BLOCK:pos], atol=1e-6)  # voix de nouveau intacte
    assert not radio.talking and not cable.problems


# ====================================================================== pannes
def test_failing_effect_is_cut_and_the_voice_goes_on(tmp_path, caplog):
    cfg, engine = bare_engine(tmp_path, radio_enabled=True)
    events = []
    engine.on_event = lambda kind, payload: events.append((kind, payload))
    radio = FakeRadio()
    engine._radio = engine.cable.radio = radio
    engine._live_done = engine._live_plan()
    cable = engine.cable
    cable.play(np.full((BLOCK * 4, 2), 0.1, np.float32))
    cable.mic.push(np.full(BLOCK * 4, 0.4, np.float32))
    cable.mix(BLOCK)
    assert engine.radio_status()["active"] and engine.radio_talking
    radio.fail = True
    broken = cable.mix(BLOCK)  # le bloc de la panne : son et voix normale, pas de trou
    assert np.allclose(broken, 0.1 + 0.4, atol=1e-6)
    assert cable.radio is None and radio.resets >= 1
    assert np.allclose(cable.mix(BLOCK), 0.5, atol=1e-6) and radio.calls == 2  # plus jamais appelé
    with caplog.at_level(logging.ERROR, logger="wt_soundboard.audio"):
        engine.poll_live()
    assert events == [("live_problem", {"what": "radio", "message": audio_mod.RADIO_PROBLEM})]
    assert any("Effet radio coupé" in r.message and r.exc_info for r in caplog.records)
    status = engine.radio_status()
    assert status["error"] == audio_mod.RADIO_PROBLEM and not status["active"]
    assert status["reason"] == status["status"] == audio_mod.RADIO_PROBLEM and not engine.radio_talking
    engine.poll_live()
    assert len(events) == 1  # dit une seule fois
    # pas de relance toute seule ; décocher puis recocher relance
    engine.apply_live_settings()
    settle(engine)
    assert cable.radio is None
    cfg["radio_enabled"] = False
    engine.apply_live_settings()
    settle(engine)
    assert engine.radio_status()["error"] is None and engine.radio_status()["status"] == "Effet radio coupé."
    cfg["radio_enabled"] = True
    engine.apply_live_settings()
    settle(engine)
    assert isinstance(cable.radio, livefx.RadioVoice) and engine.radio_status()["active"]
    engine.stop()


def test_failing_music_source_is_cut_closed_and_reported(tmp_path, fake_apps):
    cfg, engine = bare_engine(tmp_path, music_enabled=True, music_app="Spotify.exe")
    events = []
    engine.on_event = lambda kind, payload: events.append((kind, payload))
    engine.apply_live_settings()
    settle(engine)
    cable, source = engine.cable, FakeSource.created[0]
    assert cable.music is source and source.started and source.target_rate == RATE
    cable.mic.push(np.full(BLOCK * 3, 0.3, np.float32))
    cable.mix(BLOCK)
    source.fail = True
    broken = cable.mix(BLOCK)
    assert np.allclose(broken, 0.3, atol=1e-6) and cable.music is None  # la voix continue
    assert np.allclose(cable.mix(BLOCK), 0.3, atol=1e-6)
    status = engine.music_status()  # traite le signalement
    assert status["error"] == audio_mod.MUSIC_PROBLEM and not status["attached"]
    assert events == [("live_problem", {"what": "music", "message": audio_mod.MUSIC_PROBLEM})]
    settle(engine)
    assert source.closed and engine._music is None and len(FakeSource.created) == 1
    engine.stop()


@pytest.mark.parametrize("bad", ["shape", "nan", "list"])
def test_music_source_returning_garbage_never_reaches_the_mic_as_garbage(bad):
    cable = bare_cable()
    source = FakeSource("Spotify.exe", RATE)
    cable.music, cable.music_volume, cable._music_gain = source, 1.0, 1.0
    if bad == "shape":
        source.read = lambda frames: np.ones(frames + 3, np.float32)
    elif bad == "nan":
        source.read = lambda frames: np.full(frames, np.nan, np.float32)
    else:
        source.read = lambda frames: [1.0] * frames
    cable.mic.push(np.full(BLOCK * 2, 0.3, np.float32))
    out = np.concatenate([cable.mix(BLOCK), cable.mix(BLOCK)])
    assert np.isfinite(out).all() and np.abs(out).max() <= 1.0
    if bad != "nan":
        assert cable.music is None and cable.problems[0][0] == "music"
        assert np.allclose(out, 0.3, atol=1e-6)


def test_engine_forwards_live_problems_to_the_interface(tmp_path):
    cfg = Config(tmp_path / "config.json")
    eng = Engine(cfg)
    eng.audio.cable = bare_cable()
    eng.audio.cable.problems.append(("radio", RuntimeError("boum")))
    eng.audio.poll_live()
    got = []
    while not eng.events.empty():
        got.append(eng.events.get_nowait())
    assert ("live_problem", {"what": "radio", "message": audio_mod.RADIO_PROBLEM}) in got
    assert ("log", audio_mod.RADIO_PROBLEM) in got
    eng.audio.stop()


# ====================================================================== états lisibles
def test_radio_status_says_why_the_effect_does_nothing(tmp_path, monkeypatch):
    cfg, engine = bare_engine(tmp_path, mic=False, radio_enabled=True, mic_passthrough=False)
    engine.apply_live_settings()
    settle(engine)
    status = engine.radio_status()
    assert set(status) == {"available", "reason", "enabled", "active", "talking", "error", "status"}
    assert status["available"] and status["enabled"] and not status["active"]
    assert "Ta voix n'est pas envoyée dans le faux micro" in status["reason"]
    assert "« Envoyer ma voix dans le faux micro »" in status["reason"]  # le vrai nom de la case
    assert engine.cable.radio is None and engine._radio is None  # rien de créé pour rien
    cfg["mic_passthrough"] = True  # coché, mais pas de micro trouvé
    assert "Je ne trouve pas ton micro" in engine.radio_status()["reason"]
    engine.cable = None
    assert "Faux micro introuvable" in engine.radio_status()["reason"]
    cfg["radio_enabled"] = False
    status = engine.radio_status()
    assert status == {"available": True, "reason": "", "enabled": False, "active": False,
                      "talking": False, "error": None, "status": "Effet radio coupé."}
    engine._radio_avail = None
    monkeypatch.setattr(livefx, "available", lambda: False)
    status = engine.radio_status()
    assert not status["available"] and "ne marche pas sur ce PC" in status["reason"]
    assert "scipy" not in status["reason"]
    engine.stop()


def test_radio_that_cannot_start_is_reported_once(tmp_path, monkeypatch):
    def boom(rate, **kw):
        raise livefx.LiveFxError("L'effet radio n'est pas disponible sur cette installation.")

    monkeypatch.setattr(livefx, "RadioVoice", boom)
    cfg, engine = bare_engine(tmp_path, radio_enabled=True)
    events = []
    engine.on_event = lambda kind, payload: events.append(payload)
    for _ in range(20):
        engine.apply_live_settings()
    settle(engine)
    assert events == [{"what": "radio",
                       "message": "L'effet radio n'est pas disponible sur cette installation."}]
    assert engine.radio_status()["error"] == events[0]["message"] and engine.cable.radio is None
    engine.cable.mic.push(np.full(BLOCK, 0.3, np.float32))
    assert np.allclose(engine.cable.mix(BLOCK), 0.3, atol=1e-6)  # la voix passe normalement
    engine.stop()


def test_music_status_and_source_lifecycle(tmp_path, fake_apps):
    cfg, engine = bare_engine(tmp_path, music_app="Spotify.exe")
    engine.apply_live_settings()
    settle(engine)
    assert FakeSource.created == []  # musique décochée : rien n'est ouvert
    status = engine.music_status()
    assert status == {"available": True, "reason": "", "enabled": False, "app": "Spotify.exe",
                      "attached": False, "level": 0.0, "error": None, "status": "Musique coupée."}
    cfg["music_enabled"] = True
    cfg["music_volume"] = 0.4
    cfg["music_duck"] = False
    engine.apply_live_settings()
    settle(engine)
    first = FakeSource.created[0]
    assert (first.exe, first.target_rate, first.started) == ("Spotify.exe", RATE, True)
    assert engine.cable.music is first and engine.monitor.music is None  # jamais dans le casque
    assert engine.cable.music_volume == 0.4 and engine.cable.music_duck is False
    assert engine.cable.music_duck_voice is True and engine.cable.music_duck_gain == pytest.approx(
        10 ** (-12 / 20))
    status = engine.music_status()
    assert status["attached"] and status["level"] == 0.42 and status["status"] == "Spotify : branché, tes coéquipiers entendent la musique."
    first.error, first.attached = "En attente…", False
    assert engine.music_status()["error"] == "En attente…" and not engine.music_status()["attached"]
    # mêmes réglages : la source n'est pas recréée ; volume changé à chaud
    cfg["music_volume"] = 0.9
    for _ in range(5):
        engine.apply_live_settings()
    settle(engine)
    assert len(FakeSource.created) == 1 and engine.cable.music_volume == 0.9
    # autre application : l'ancienne source est fermée, une neuve est ouverte
    cfg["music_app"] = "vlc.exe"
    engine.apply_live_settings()
    settle(engine)
    second = FakeSource.created[1]
    assert first.closed and not second.closed and engine.cable.music is second and second.exe == "vlc.exe"
    # aucune application choisie
    cfg["music_app"] = ""
    engine.apply_live_settings()
    settle(engine)
    assert second.closed and engine.cable.music is None
    assert engine.music_status()["status"] == "Aucune application n'est choisie pour la musique."
    # décochée : fermée ; valeurs bizarres dans les réglages : jamais d'exception
    cfg["music_app"] = "Spotify.exe"
    engine.apply_live_settings()
    settle(engine)
    cfg.data.update(music_enabled=False, music_volume="fort", radio_amount=None, music_app=12)
    engine.apply_live_settings()
    settle(engine)
    assert all(s.closed for s in FakeSource.created) and engine.cable.music is None
    assert engine.cable.music_volume == 0.25
    engine.stop()


def test_music_follows_the_cable_rate_and_is_refused_when_unavailable(tmp_path, monkeypatch, fake_apps):
    cfg, engine = bare_engine(tmp_path, music_enabled=True, music_app="Spotify.exe")
    engine.cable = bare_cable(rate=44100)
    engine.apply_live_settings()
    settle(engine)
    assert FakeSource.created[0].target_rate == 44100
    engine.stop()
    assert FakeSource.created[0].closed
    fake_apps.available = lambda: (False, "La musique d'une application ne marche que sous Windows.")
    cfg2, engine2 = bare_engine(tmp_path, music_enabled=True, music_app="Spotify.exe")
    engine2.apply_live_settings()
    settle(engine2)
    status = engine2.music_status()
    assert not status["available"] and status["reason"] == status["status"] and "Windows" in status["reason"]
    assert len(FakeSource.created) == 1 and engine2.cable.music is None
    engine2.stop()


def test_real_appaudio_on_this_machine_fails_politely(tmp_path):
    """Sans faux module : sous Linux, la vraie brique dit « seulement sous Windows », sans planter."""
    cfg, engine = bare_engine(tmp_path, music_enabled=True, music_app="Spotify.exe")
    engine.apply_live_settings()
    settle(engine)
    status = engine.music_status()
    if sys.platform != "win32":
        assert not status["available"] and "Windows" in status["reason"]
        assert engine.cable.music is None
    engine.stop()


def test_levels_include_the_music(tmp_path):
    cfg, engine = bare_engine(tmp_path)
    assert engine.levels() == {"mic": 0.0, "out": 0.0, "music": 0.0, "monitor": 0.0, "preview": 0.0}
    source = FakeSource("Spotify.exe", RATE)
    engine.cable.music, engine.cable.music_volume, engine.cable._music_gain = source, 0.5, 0.5
    engine.cable.mix(BLOCK)
    engine.monitor.mix(BLOCK)
    levels = engine.levels()
    assert levels["music"] == pytest.approx(0.5, abs=0.02)  # telle qu'elle part, volume compris
    assert levels["out"] == pytest.approx(0.5, abs=0.02) and levels["monitor"] == 0.0


# ====================================================================== « M'écouter »
def test_capture_mic_returns_the_voice_after_the_effect(tmp_path):
    cfg, engine = bare_engine(tmp_path, radio_enabled=True)
    cable = engine.cable
    engine._radio = cable.radio = cable._radio_live = FakeRadio()
    cable.mic_volume = 2.0
    cable.play(np.full((RATE, 2), 0.3, np.float32))  # un son joue : il ne doit pas être dans l'écoute
    source = FakeSource("Spotify.exe", RATE)
    cable.music, cable._music_gain = source, 0.25

    def tick(_seconds):
        cable.mic.push(np.full(BLOCK, 0.2, np.float32))
        cable.mix(BLOCK)

    engine._sleep = tick
    voice, rate = engine.capture_mic(0.5)
    assert rate == RATE and voice.dtype == np.float32 and voice.shape == (RATE // 2,)
    assert np.allclose(voice, 0.2 * 0.5 * 2.0)  # micro 0,2 -> effet (÷2) -> volume du micro (×2)
    assert cable.tap is None  # plus rien n'est copié après
    engine._capture_lock.acquire()
    with pytest.raises(LiveError, match="déjà en cours"):
        engine.capture_mic(0.5)
    engine._capture_lock.release()


def test_capture_mic_without_the_virtual_cable_opens_the_real_mic(tmp_path, monkeypatch):
    sd = FakeSD([HEADSET, MIC], default_out=0, default_in=1, rate=44100.0)
    monkeypatch.setattr(audio_mod, "sd", sd)
    monkeypatch.setattr(livefx, "RadioVoice", FakeRadio)
    cfg = Config(tmp_path / "config.json")
    cfg.data.update(radio_enabled=True, mic_volume=1.5)
    engine = AudioEngine(cfg, SoundLibrary(cfg.sounds_path))  # jamais démarré : pas de faux micro

    def tick(_seconds):
        stream = sd.stream("input")
        assert stream.active and stream.device == 1
        stream.callback(np.full((441, 1), 0.2, np.float32), 441, None, None)

    engine._sleep = tick
    voice, rate = engine.capture_mic(0.3)
    assert rate == 44100 and len(voice) == int(0.3 * 44100)
    assert np.allclose(voice, 0.2 * 0.5 * 1.5)  # effet radio appliqué, volume du micro compris
    assert all(s.closed for s in sd.streams)  # le micro est rendu
    cfg["radio_enabled"] = False
    voice, _ = engine.capture_mic(0.3)
    assert np.allclose(voice, 0.2 * 1.5)


def test_capture_mic_errors_are_clear_and_french(tmp_path, monkeypatch):
    cfg = Config(tmp_path / "config.json")
    engine = AudioEngine(cfg, SoundLibrary(cfg.sounds_path))
    monkeypatch.setattr(audio_mod, "sd", None)
    with pytest.raises(LiveError, match="Pas de carte son"):
        engine.capture_mic(1)
    monkeypatch.setattr(audio_mod, "sd", FakeSD([HEADSET, CABLE_OUT], default_out=0, default_in=1))
    with pytest.raises(LiveError, match="Je ne trouve pas de micro"):
        engine.capture_mic(1)  # le micro virtuel n'est pas un micro
    monkeypatch.setattr(audio_mod, "sd", FakeSD([HEADSET, MIC], default_out=0, default_in=1))
    cfg["mic_device"] = "Micro disparu [MME]"
    with pytest.raises(LiveError, match="introuvable") as info:
        engine.capture_mic(1)
    assert str(info.value).startswith("« Micro disparu » est introuvable") and "[MME]" not in str(info.value)
    assert str(info.value).endswith("Réglages.")  # affiché tel quel : la phrase finit par un point
    cfg["mic_device"] = ""
    sd = FakeSD([HEADSET, MIC], default_out=0, default_in=1)
    sd.InputStream = lambda **kw: (_ for _ in ()).throw(RuntimeError("PaErrorCode -9999"))
    monkeypatch.setattr(audio_mod, "sd", sd)
    with pytest.raises(LiveError, match="Impossible d'ouvrir ton micro"):
        engine.capture_mic(1)
    # micro muet (aucun bloc reçu) : message clair après l'attente, micro rendu
    sd = FakeSD([HEADSET, MIC], default_out=0, default_in=1)
    monkeypatch.setattr(audio_mod, "sd", sd)
    clock = [1000.0]
    monkeypatch.setattr(audio_mod.time, "monotonic", lambda: clock[0])
    engine._sleep = lambda s: clock.__setitem__(0, clock[0] + s)
    with pytest.raises(LiveError, match="rien reçu de ton micro"):
        engine.capture_mic("pas un nombre")
    assert all(s.closed for s in sd.streams)
    assert isinstance(LiveError("x"), RuntimeError)


# ====================================================================== fils
def test_apply_live_settings_a_thousand_times_leaks_no_thread(tmp_path, monkeypatch, fake_apps):
    cfg, engine, sd = started_engine(tmp_path, monkeypatch, radio_enabled=True, music_enabled=True,
                                     music_app="Spotify.exe")
    settle(engine)
    assert isinstance(engine.cable.radio, livefx.RadioVoice) and engine.cable.music is FakeSource.created[0]
    assert engine.cable.radio.samplerate == engine.cable.samplerate == 48000
    base = threading.active_count()  # flux factices + surveillance de la fausse source
    rng = np.random.default_rng(1)
    most = base
    t0 = time.perf_counter()
    for i in range(1000):
        cfg["radio_amount"] = float(rng.uniform(0, 1))
        cfg["radio_crackle"] = float(rng.uniform(0, 1))
        cfg["music_volume"] = float(rng.uniform(0, 1))
        if i % 100 == 50:
            cfg["radio_enabled"] = not cfg["radio_enabled"]
        if i % 250 == 125:
            cfg["music_app"] = "vlc.exe" if cfg["music_app"] == "Spotify.exe" else "Spotify.exe"
        engine.apply_live_settings()
        most = max(most, threading.active_count())
    per_call = (time.perf_counter() - t0) / 1000
    settle(engine)
    assert most <= base + 2  # au plus le fil du direct, et une source en cours d'échange
    assert threading.active_count() == base
    assert not [t for t in threading.enumerate() if t.name == "wt-direct"]
    assert sum(not s.closed for s in FakeSource.created) == 1  # une seule source ouverte à la fin
    assert engine.cable.radio.amount == pytest.approx(cfg["radio_amount"])
    assert engine.cable.music_volume == pytest.approx(cfg["music_volume"])
    assert per_call < 0.001, f"apply_live_settings : {per_call * 1e6:.0f} µs par appel"
    engine.stop()
    assert all(s.closed for s in FakeSource.created)


def test_stop_and_restart_leave_no_orphan_thread(tmp_path, monkeypatch, fake_apps):
    base = threading.active_count()
    cfg, engine, sd = started_engine(tmp_path, monkeypatch, radio_enabled=True, music_enabled=True,
                                     music_app="Spotify.exe")
    for _ in range(5):
        engine.start()  # redémarrage (« Relancer le son »)
        settle(engine)
        assert engine.cable.music is not None and engine.cable.radio is not None
        assert sum(not s.closed for s in FakeSource.created) == 1
    engine.stop()
    assert threading.active_count() == base
    # 5 ou 6 sources : le tout premier démarrage a pu être relancé avant d'avoir ouvert la sienne
    assert all(s.closed for s in FakeSource.created) and len(FakeSource.created) in (5, 6)
    assert all(s.closed for s in sd.streams)
    assert engine.cable is None and engine._radio is None and engine._music is None
    assert not engine.radio_talking and engine.levels()["music"] == 0.0
    # arrêt immédiat après un démarrage (le fil du direct est peut-être en plein montage)
    for _ in range(20):
        engine.start()
        engine.stop()
    assert threading.active_count() == base and all(s.closed for s in FakeSource.created)
    engine.apply_live_settings()  # après l'arrêt : sans effet, sans fil qui traîne
    settle(engine)
    assert threading.active_count() == base and all(s.closed for s in FakeSource.created)


def test_started_engine_runs_the_effect_in_the_real_callback_path(tmp_path, monkeypatch, fake_apps):
    cfg, engine, sd = started_engine(tmp_path, monkeypatch, radio_enabled=True, music_enabled=True,
                                     music_app="Spotify.exe", monitor_enabled=True)
    settle(engine)
    cable_stream = next(s for s in sd.streams if s.kind == "output" and s.device == 0)
    monitor_stream = next(s for s in sd.streams if s.kind == "output" and s.device == 1)
    mic_stream = sd.stream("input")
    voice = speech(2.0)
    out = np.zeros((BLOCK, 2), np.float32)
    mon = np.zeros((BLOCK, 2), np.float32)
    talked = False
    for i in range(200):
        mic_stream.callback(voice[i * BLOCK:(i + 1) * BLOCK, None], BLOCK, None, None)
        cable_stream.callback(out, BLOCK, None, None)
        monitor_stream.callback(mon, BLOCK, None, None)
        assert np.isfinite(out).all() and not mon.any()  # le casque : ni voix ni musique
        talked = talked or engine.radio_talking
    assert talked and engine.radio_status()["status"] == "Effet radio en marche."
    assert FakeSource.created[0].reads == 200
    assert engine.levels()["music"] > 0 and engine.levels()["mic"] > 0
    # décocher l'effet pendant que le flux tourne : fondu fait par le rappel audio, puis reset
    cfg["radio_enabled"] = False
    radio = engine.cable.radio
    engine.apply_live_settings()
    for _ in range(3):
        mic_stream.callback(voice[:BLOCK, None], BLOCK, None, None)
        cable_stream.callback(out, BLOCK, None, None)
        time.sleep(0.01)
    settle(engine)
    assert engine.cable.radio is None and engine.cable._radio_live is None and not radio.talking
    engine.stop()


# ====================================================================== coût
def test_mix_cost_with_everything_on():
    """2 000 blocs de 480 échantillons, tout activé : moyenne visée < 0,6 ms."""
    voice = speech(22.0)
    best = None
    for attempt in range(3):
        cable, monitor, source = _everything()
        t = np.arange(RATE * 30) / RATE
        sound = np.repeat((0.5 * np.sin(2 * np.pi * 500 * t)).astype(np.float32)[:, None], 2, axis=1)
        cable.play(sound, 0.9)
        cable.play(sound[: RATE * 25], 0.5)
        run(cable, 100, voice=voice)  # échauffement
        times = np.empty(2000)
        for i in range(2000):
            cable.mic.push(voice[(100 + i) * BLOCK:(101 + i) * BLOCK])
            t0 = time.perf_counter()
            cable.mix(BLOCK)
            times[i] = time.perf_counter() - t0
        stats = (times.mean() * 1e3, np.median(times) * 1e3, np.percentile(times, 99) * 1e3,
                 times.max() * 1e3)
        if best is None or stats[0] < best[0]:
            best = stats
        if best[0] < 0.3:
            break
    print(f"\ncoût de mix() tout activé (ms) : moyenne {best[0]:.3f}, médiane {best[1]:.3f}, "
          f"99e centile {best[2]:.3f}, pire {best[3]:.3f}")
    assert best[0] < 0.6, best
    assert best[1] < 0.6, best


def test_voice_duck_settings_reach_the_mixer(tmp_path, fake_apps):
    cfg, engine = bare_engine(tmp_path, music_app="Spotify.exe", music_enabled=True)
    engine.apply_live_settings()
    settle(engine)
    cable = engine.cable
    assert cable.music is FakeSource.created[0]
    assert cable.music_duck_voice is True and cable.voice_threshold == pytest.approx(0.01)
    cfg["music_duck_voice"] = False
    cfg["music_duck_db"] = -6.0
    cfg["radio_threshold_db"] = -30.0
    engine.apply_live_settings()  # pris tout de suite, sans remonter la musique
    assert FakeSource.created == [cable.music]
    assert cable.music_duck_voice is False and cable.music_duck_gain == pytest.approx(10 ** (-6 / 20))
    assert cable.voice_threshold == pytest.approx(10 ** (-30 / 20))
    cfg["music_duck_db"] = -500  # valeur folle : ramenée à la borne
    engine.apply_live_settings()
    assert cable.music_duck_gain == pytest.approx(10 ** (-30 / 20))
    engine.stop()


# ====================================================================== config
def test_voice_duck_config_defaults_validation_and_save(tmp_path):
    path = tmp_path / "config.json"
    cfg = Config(path)
    assert cfg["music_duck_voice"] is True and cfg["music_duck_db"] == -12.0
    cfg["music_duck_voice"] = False
    cfg["music_duck_db"] = -20.0
    cfg.save()
    again = Config(path)
    assert again["music_duck_voice"] is False and again["music_duck_db"] == -20.0
    path.write_text(json.dumps({"music_duck_voice": "oui", "music_duck_db": -99}), encoding="utf-8")
    cfg = Config(path)
    assert cfg["music_duck_voice"] is True and cfg["music_duck_db"] == -30.0
    path.write_text(json.dumps({"music_duck_db": "fort"}), encoding="utf-8")
    assert Config(path)["music_duck_db"] == -12.0
    path.write_text(json.dumps({"music_duck_db": 4}), encoding="utf-8")
    assert Config(path)["music_duck_db"] == -3.0


def test_live_config_keys_defaults_and_validation(tmp_path):
    cfg = Config(tmp_path / "config.json")
    assert [cfg[k] for k in ("radio_enabled", "radio_amount", "radio_crackle", "radio_squelch",
                             "music_enabled", "music_app", "music_volume", "music_duck")] == [
        False, 0.6, 0.5, True, False, "", 0.25, True]
    assert cfg["radio_threshold_db"] == -40.0
    path = tmp_path / "config.json"
    path.write_text(json.dumps({
        "config_version": 2, "radio_enabled": "oui", "radio_amount": 7, "radio_crackle": -3,
        "radio_squelch": 0, "music_enabled": True, "music_app": "C:\\Program Files\\Spotify\\Spotify.exe ",
        "music_volume": 12.5, "music_duck": None, "radio_threshold_db": -500}), encoding="utf-8")
    cfg = Config(path)
    assert cfg["radio_enabled"] is False and cfg["radio_amount"] == 1.0 and cfg["radio_crackle"] == 0.0
    assert cfg["radio_squelch"] is True and cfg["music_enabled"] is True and cfg["music_duck"] is True
    assert cfg["music_app"] == "Spotify.exe" and cfg["music_volume"] == 1.0
    assert cfg["radio_threshold_db"] == -80.0 and cfg.load_error is None
    for bad in (["Spotify.exe"], 5, "x" * 300, "a\nb.exe"):
        path.write_text(json.dumps({"music_app": bad, "music_volume": "fort"}), encoding="utf-8")
        cfg = Config(path)
        assert cfg["music_app"] == "" and cfg["music_volume"] == 0.25
    # ancienne config (v1) : les nouvelles clés arrivent avec leurs valeurs de départ
    path.write_text(json.dumps({"sound_volume": 0.7}), encoding="utf-8")
    cfg = Config(path)
    assert cfg.migrated_from == 1 and cfg["sound_volume"] == 0.7
    assert all(cfg[k] == DEFAULTS[k] for k in DEFAULTS if k.startswith(("radio_", "music_")))
    cfg.save()
    assert json.loads(path.read_text(encoding="utf-8"))["music_volume"] == 0.25


# ====================================================================== bibliothèque : doublons, niveaux
def test_library_uses_the_name_rules_of_clips(tmp_path):
    for text in ("Feuer frei !", "a/b:c*?.wav", "CON", "nul.txt", "  ..  ", "é" * 200, "tir\x00\n2",
                 "son", "COM1", "x\u00a0y", "LPT¹"):
        assert library.safe_stem(text) == clips.safe_stem(text)
    assert library.safe_stem("???", fallback="") == "" and library.safe_stem("son", fallback="") == "son"
    assert library.safe_stem("", fallback="clip") == "clip" and library.safe_stem("mon son", fallback="") == "mon son"
    (tmp_path / "Tir.WAV").write_bytes(b"x")
    (tmp_path / "boum.mp3").write_bytes(b"x")
    assert library.unique_path(tmp_path, "tir").name == clips.unique_path(tmp_path, "tir").name == "tir_2.wav"
    assert library.unique_path(tmp_path, "boum").name == "boum_2.wav"  # autre extension : pris aussi
    (tmp_path / "tir_2.wav").write_bytes(b"x")
    assert library.unique_path(tmp_path, "tir_2").name == "tir_3.wav"  # pas « tir_2_2 »
    assert library.unique_path(tmp_path, "libre_7").name == "libre_7.wav"


def test_two_recordings_with_the_same_name_at_the_same_time_never_overwrite(tmp_path, monkeypatch):
    """Deux enregistrements simultanés (deux bibliothèques : aucun verrou commun) -> deux fichiers."""
    root = tmp_path / "sounds"
    libs = [SoundLibrary(root) for _ in range(8)]
    real = library.unique_path
    gate = threading.Barrier(len(libs))

    def racing_unique_path(folder, stem, ext=".wav"):
        path = real(folder, stem, ext)
        try:
            gate.wait(timeout=5)  # tous ont choisi le même nom libre avant que personne n'écrive
        except threading.BrokenBarrierError:
            pass
        return path

    monkeypatch.setattr(library, "unique_path", racing_unique_path)
    paths, errors = [], []

    def record(i):
        try:
            paths.append(libs[i].add_array(np.full(2205, 0.1 * (i + 1), np.float32), 22050,
                                           "usa", "reload", "tir"))
        except Exception as exc:  # pragma: no cover
            errors.append(exc)

    threads = [threading.Thread(target=record, args=(i,)) for i in range(len(libs))]
    for th in threads:
        th.start()
    for th in threads:
        th.join(10)
    assert not errors and len({p.name.lower() for p in paths}) == len(libs)
    levels = sorted(round(float(sf.read(str(p))[0].max()), 1) for p in paths)
    assert levels == [round(0.1 * (i + 1), 1) for i in range(len(libs))]  # aucun n'a écrasé l'autre
    assert not [p for p in (root / "usa" / "reload").iterdir() if p.suffix != ".wav"]  # pas de reste


def test_added_sounds_keep_their_level_and_the_playback_path_never_saturates(tmp_path):
    cfg, engine = bare_engine(tmp_path, monitor=False)
    lib = engine.library
    t = np.arange(RATE) / RATE
    loud = (0.98 * np.sin(2 * np.pi * 300 * t)).astype(np.float32)
    quiet = (0.05 * np.sin(2 * np.pi * 300 * t)).astype(np.float32)
    p_loud = lib.add_array(loud, RATE, "usa", "reload", "fort")
    p_quiet = lib.add_array(quiet, RATE, "usa", "reload", "faible")
    src = tmp_path / "dehors.wav"
    sf.write(str(src), loud, RATE, subtype="PCM_16")
    p_file = lib.add_file(src, "usa", "reload")
    for path, peak in ((p_loud, 0.98), (p_quiet, 0.05), (p_file, 0.98)):
        data, _ = sf.read(str(path), dtype="float32")
        assert np.abs(data).max() == pytest.approx(peak, abs=1e-3)  # pas renormalisé d'office
    assert p_file.read_bytes() == src.read_bytes()
    lib.set_volume(p_loud, 2.0)  # volume du son au maximum…
    engine.cable.volume = 2.0  # … et volume général au maximum, plus la voix
    engine.cable.mic.push(np.full(RATE, 0.5, np.float32))
    assert engine.play_file(p_loud, volume=2.0) > 0
    out = engine.cable.mix(RATE)
    assert np.isfinite(out).all() and np.abs(out).max() <= 1.0
    # réglages normaux : le son fort + la voix passent sans un seul échantillon collé au plafond
    lib.set_volume(p_loud, 1.0)
    engine.cable.volume = cfg["sound_volume"]
    engine.cable.stop_all()
    engine.cable.mic.push((0.4 * np.sin(2 * np.pi * 180 * t)).astype(np.float32))
    assert engine.play_file(p_loud) > 0
    out = engine.cable.mix(RATE)
    assert 0.9 < np.abs(out).max() < 1.0 and (np.abs(out) >= 0.9999).sum() == 0
    # le son faible seul sort tel qu'il est dans le fichier (rien ne le remonte)
    engine.cable.stop_all()
    engine.cable.mic = None
    engine.play_file(p_quiet)
    assert np.abs(engine.cable.mix(RATE)).max() == pytest.approx(0.05 * cfg["sound_volume"], abs=1e-3)


def test_long_ogg_is_written_in_small_pieces(tmp_path):
    """Écrire 290 s en .ogg d'un seul coup fait planter soundfile : save_clip découpe. Dans un
    sous-processus, pour qu'un plantage éventuel ne fasse pas tomber les tests."""
    code = (
        "import sys, numpy as np\n"
        "from wt_soundboard import clips\n"
        "x = (0.3 * np.sin(2 * np.pi * 440 * np.arange(290 * 44100) / 44100)).astype('float32')\n"
        "p = clips.save_clip(sys.argv[1], x, 44100)\n"
        "y, sr = clips.load_clip(p)\n"
        "print('OK', round(len(y) / sr))\n")
    done = subprocess.run([sys.executable, "-c", code, str(tmp_path / "long.ogg")],
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-500:]
    assert done.stdout.strip() == "OK 290"


def test_long_recording_is_added_to_the_library_as_wav(tmp_path):
    lib = SoundLibrary(tmp_path / "sounds")
    x = (0.2 * np.sin(2 * np.pi * 440 * np.arange(290 * 22050) / 22050)).astype(np.float32)
    path = lib.add_array(x, 22050, "pads", "", "long")
    assert path.suffix == ".wav" and lib.entry(path).duration == pytest.approx(290.0, abs=0.01)
    with pytest.raises(library.LibraryError, match="trop long"):
        lib.add_array(np.zeros(301 * 8000, np.float32), 8000, "pads", "", "trop")


# ====================================================================== imports légers
def test_core_modules_import_without_scipy_or_windows_libraries():
    code = ("import sys\n"
            "import wt_soundboard.audio, wt_soundboard.engine, wt_soundboard.sync\n"
            "import wt_soundboard.library, wt_soundboard.config, wt_soundboard.inputs\n"
            "bad = [m for m in sys.modules if m.split('.')[0] in "
            "('scipy', 'proctap', 'pycaw', 'psutil', 'comtypes', 'pyaudiowpatch')]\n"
            "print(bad)\n")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr[-500:]
    assert done.stdout.strip() == "[]"


# ====================================================================== reprise après relecture
def wait_worker(engine, timeout=5.0):
    """Attend seulement que le fil du direct se soit arrêté (sans rien exiger de l'état)."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        with engine._kick_lock:
            if engine._worker is None and not engine._dirty:
                return
        time.sleep(0.005)
    raise AssertionError("le fil du direct ne s'arrête pas")


class Gate:
    """Bloque une étape lente (création de l'effet, ouverture d'une source) jusqu'au feu vert."""

    def __init__(self):
        self.entered, self.go = threading.Event(), threading.Event()
        self.armed = True

    def wait(self):
        if self.armed:
            self.armed = False
            self.entered.set()
            assert self.go.wait(5)


def test_untick_while_the_effect_is_still_being_set_up_ends_with_no_effect(tmp_path, monkeypatch,
                                                                           fake_apps):
    """Double-clic : coché puis décoché pendant le montage (la 1re création dure 0,5 s)."""
    gate = Gate()

    class SlowRadio(FakeRadio):
        def __init__(self, *a, **kw):
            gate.wait()
            super().__init__(*a, **kw)

    monkeypatch.setattr(livefx, "RadioVoice", SlowRadio)
    cfg, engine, sd = started_engine(tmp_path, monkeypatch)
    settle(engine)
    cfg["radio_enabled"] = True
    engine.apply_live_settings()
    assert gate.entered.wait(5)  # le fil du direct est en train de créer l'effet
    cfg["radio_enabled"] = False
    engine.apply_live_settings()  # décoché avant la fin du montage
    gate.go.set()
    wait_worker(engine)
    assert engine.cable.radio is None and engine._radio is None
    status = engine.radio_status()
    assert status["status"] == "Effet radio coupé." and not status["active"]
    engine.cable.mic.push(np.full(BLOCK, 0.3, np.float32))
    assert engine.cable.mix(BLOCK)[-1, 0] == pytest.approx(0.3)  # la voix passe sans effet
    engine.stop()


def test_slider_moved_while_the_effect_is_being_set_up_is_not_lost(tmp_path, monkeypatch, fake_apps):
    gate = Gate()

    class SlowRadio(FakeRadio):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)  # réglages lus AVANT l'attente
            gate.wait()

    monkeypatch.setattr(livefx, "RadioVoice", SlowRadio)
    cfg, engine, sd = started_engine(tmp_path, monkeypatch, radio_amount=0.2)
    settle(engine)
    cfg["radio_enabled"] = True
    engine.apply_live_settings()
    assert gate.entered.wait(5)
    cfg["radio_amount"] = 0.9  # le curseur bouge pendant que l'effet se prépare
    engine.apply_live_settings()
    gate.go.set()
    wait_worker(engine)
    assert engine.cable.radio is not None
    assert engine.cable.radio.settings["amount"] == pytest.approx(0.9)
    engine.stop()


def _slow_sources(monkeypatch, gate, slow="start"):
    class SlowSource(FakeSource):
        def start(self):
            if slow == "start":
                gate.wait()
            super().start()

        def close(self):
            if slow == "close":
                gate.wait()
            super().close()

    FakeSource.created = []
    monkeypatch.setattr(audio_mod, "appaudio", types.SimpleNamespace(
        available=lambda: (True, ""), AppAudioSource=SlowSource))


def test_untick_music_while_its_source_is_opening_sends_no_music(tmp_path, monkeypatch):
    gate = Gate()
    _slow_sources(monkeypatch, gate)
    cfg, engine, sd = started_engine(tmp_path, monkeypatch, music_app="Spotify.exe")
    settle(engine)
    cfg["music_enabled"] = True
    engine.apply_live_settings()
    assert gate.entered.wait(5)
    cfg["music_enabled"] = False
    engine.apply_live_settings()
    gate.go.set()
    wait_worker(engine)
    assert engine.cable.music is None and engine._music is None
    assert all(s.closed for s in FakeSource.created)
    assert not np.concatenate([engine.cable.mix(BLOCK) for _ in range(20)]).any()
    assert engine.music_status()["status"] == "Musique coupée."
    engine.stop()


def test_retick_music_while_its_source_is_closing_brings_it_back(tmp_path, monkeypatch):
    gate = Gate()
    gate.armed = False
    _slow_sources(monkeypatch, gate, slow="close")
    cfg, engine, sd = started_engine(tmp_path, monkeypatch, music_app="Spotify.exe",
                                     music_enabled=True)
    settle(engine)
    assert engine.cable.music is not None
    gate.armed = True
    cfg["music_enabled"] = False
    engine.apply_live_settings()
    assert gate.entered.wait(5)  # la source est en train de se fermer (jusqu'à 3 s en vrai)
    cfg["music_enabled"] = True
    engine.apply_live_settings()
    gate.go.set()
    wait_worker(engine)
    assert engine.cable.music is not None and not engine.cable.music.closed
    assert sum(not s.closed for s in FakeSource.created) == 1
    assert engine.music_status()["status"] == "Spotify : branché, tes coéquipiers entendent la musique."
    engine.stop()


def test_app_changed_twice_quickly_ends_on_the_chosen_app(tmp_path, monkeypatch):
    gate = Gate()
    gate.armed = False
    _slow_sources(monkeypatch, gate)
    cfg, engine, sd = started_engine(tmp_path, monkeypatch, music_app="Spotify.exe",
                                     music_enabled=True)
    settle(engine)
    gate.armed = True
    cfg["music_app"] = "Discord.exe"  # flèche dans la liste déroulante…
    engine.apply_live_settings()
    assert gate.entered.wait(5)
    cfg["music_app"] = "Spotify.exe"  # …et retour avant que Discord soit monté
    engine.apply_live_settings()
    gate.go.set()
    wait_worker(engine)
    assert engine.cable.music.exe == "Spotify.exe"
    assert [s.exe for s in FakeSource.created if not s.closed] == ["Spotify.exe"]
    engine.stop()


def test_worker_never_stops_on_a_mismatch_even_without_another_call(tmp_path, monkeypatch, fake_apps):
    """Le réglage change pendant le montage et PERSONNE ne rappelle apply_live_settings."""
    gate = Gate()

    class SlowRadio(FakeRadio):
        def __init__(self, *a, **kw):
            gate.wait()
            super().__init__(*a, **kw)

    monkeypatch.setattr(livefx, "RadioVoice", SlowRadio)
    cfg, engine, sd = started_engine(tmp_path, monkeypatch)
    settle(engine)
    cfg["radio_enabled"] = True
    engine.apply_live_settings()
    assert gate.entered.wait(5)
    cfg["radio_enabled"] = False  # (l'interface a écrit le réglage mais n'a pas encore prévenu)
    gate.go.set()
    wait_worker(engine)
    assert engine.cable.radio is None and engine._live_plan() == engine._live_done
    engine.stop()


def test_restart_while_another_thread_is_launching_the_live_worker(tmp_path, monkeypatch, fake_apps):
    """« Relancer le son » dans un fil pendant que l'interface règle le direct dans un autre."""
    cfg, engine, sd = started_engine(tmp_path, monkeypatch, mic_passthrough=True)
    settle(engine)
    real_start = threading.Thread.start
    launching, release = threading.Event(), threading.Event()

    def slow_start(self):
        if self.name == "wt-direct" and not launching.is_set():
            launching.set()  # le fil est rangé dans engine._worker mais pas encore lancé
            release.wait(0.3)
        real_start(self)

    monkeypatch.setattr(threading.Thread, "start", slow_start)
    cfg["music_enabled"], cfg["music_app"] = True, "Spotify.exe"
    ui = threading.Thread(target=engine.apply_live_settings, name="interface")
    real_start(ui)
    assert launching.wait(5)
    engine.start()  # ne doit pas lever « cannot join thread before it is started »
    release.set()
    ui.join(5)
    assert engine.error is None and engine.cable is not None
    assert sum(not s.closed for s in sd.streams) == 3  # le son est reparti
    settle(engine)
    assert engine.cable.music is not None
    engine.stop()
    assert all(s.closed for s in FakeSource.created) and all(s.closed for s in sd.streams)


def test_a_lone_full_scale_sound_goes_out_untouched():
    """Un son seul normalisé à 0 dBFS (beaucoup de mp3) sort intact, comme avant l'arrondi."""
    t = np.arange(RATE) / RATE
    sine = np.sin(2 * np.pi * 1000 * t).astype(np.float32)
    sine[100] = 1.0  # pile à la pleine échelle
    sound = np.repeat(sine[:, None], 2, axis=1)
    for mixer in (OutputMixer(None, 1.0, samplerate=RATE, channels=2, open_stream=False),
                  bare_cable(mic=True)):
        assert mixer.play(sound) > 0
        out = np.concatenate([mixer.mix(BLOCK) for _ in range(100)])
        assert np.array_equal(out, sound)  # au bit près (casque, aperçu, faux micro)
        assert mixer.out_meter.value() > 0.9


def test_mix_above_full_scale_is_rounded_and_leaves_the_rounding_smoothly():
    t = np.arange(RATE) / RATE
    wave = np.sin(2 * np.pi * 220 * t)
    level = np.interp(t, [0.0, 0.2, 0.4, 0.6, 0.8, 1.0], [0.5, 1.15, 1.15, 0.97, 0.5, 0.5])
    loud = np.repeat((level * wave).astype(np.float32)[:, None], 2, axis=1)
    mixer = OutputMixer(None, 1.0, samplerate=RATE, channels=2, open_stream=False)
    mixer.play(loud)
    states, outs = [], []
    for _ in range(100):
        outs.append(mixer.mix(BLOCK))
        states.append(mixer._rounding)
    out = np.concatenate(outs)[:, 0]
    assert np.abs(out).max() < 0.9995 and np.abs(loud).max() > 1.1  # arrondi, jamais à plat
    assert np.array_equal(out[np.abs(loud[:, 0]) <= 0.9], loud[np.abs(loud[:, 0]) <= 0.9][:, 0])
    assert not states[0] and any(states) and not states[-1]
    first = states.index(True)
    last = len(states) - 1 - states[::-1].index(True)
    assert all(states[first:last + 1])  # un seul passage arrondi, sans va-et-vient
    # entre 0,9 et 1 après le dépassement : toujours arrondi, donc aucun à-coup en sortant
    late = slice(int(0.575 * RATE), int(0.625 * RATE))
    assert np.abs(loud[late, 0]).max() > 0.9 and np.abs(loud[late, 0]).max() < 1.0
    assert not np.array_equal(out[late], loud[late, 0])
    curve = loud[:, 0].copy()[:, None]
    soft_clip(curve)
    rounded = slice(first * BLOCK, (last + 1) * BLOCK)
    assert np.array_equal(out[rounded], curve[rounded, 0])
    # l'entrée dans l'arrondi : au pire l'écart entre la courbe et la droite (0,024)
    assert np.abs(out - curve[:, 0]).max() <= 0.024 + 1e-6
    assert max_jump(out) <= max_jump(loud[:, 0]) + 0.024 + 1e-6
    # un NaN venu d'une source ne passe jamais, même dans un bloc faible
    quiet = np.full((BLOCK, 2), 0.1, np.float32)
    quiet[5, 0] = np.nan
    mixer.play(quiet)
    block = mixer.mix(BLOCK)
    assert np.isfinite(block).all() and block[5, 0] == 0.0 and block[6, 0] == np.float32(0.1)


def test_effect_already_ticked_is_ready_before_the_streams_start(tmp_path, monkeypatch, fake_apps):
    """Le premier chargement (lourd) de l'effet ne se fait pas pendant que le son tourne."""
    seen: list = []
    real_start = FakeStream.start

    def start(self):
        if self.kind == "output" and self.device == 0:  # le flux du faux micro
            seen.append(self.callback.__self__.radio)
        real_start(self)

    monkeypatch.setattr(FakeStream, "start", start)
    cfg, engine, sd = started_engine(tmp_path, monkeypatch, radio_enabled=True, radio_amount=0.3)
    assert len(seen) == 1 and isinstance(seen[0], livefx.RadioVoice)  # prêt avant le flux
    assert engine.cable.radio is seen[0] and seen[0].amount == pytest.approx(0.3)
    assert engine.radio_status()["status"] == "Effet radio en marche."  # sans attendre le fil
    settle(engine)
    assert engine.cable.radio is seen[0]  # le fil du direct ne le recrée pas
    engine.start()  # « Relancer le son » : pareil
    assert len(seen) == 2 and isinstance(seen[1], livefx.RadioVoice)
    engine.stop()
    # effet non coché, ou micro non renvoyé : rien n'est préparé (pas de chargement inutile)
    seen.clear()
    cfg["radio_enabled"] = False
    engine.start()
    cfg["radio_enabled"], cfg["mic_passthrough"] = True, False
    engine.start()
    assert seen == [None, None]
    engine.stop()


def test_released_music_cannot_come_back_up_in_a_block_still_running():
    cable = bare_cable(mic=False)
    source = FakeSource("Spotify.exe", RATE)
    cable.attach_music(source)
    cable.music_volume = 1.0
    run(cable, 10)
    assert cable._music_gain == pytest.approx(1.0)
    assert cable.release_music() is source and cable.music is None
    # un rappel audio qui avait déjà lu la source finit son bloc APRÈS le débranchement
    out = np.zeros((BLOCK, 2), np.float32)
    cable._add_music(out, source.read(BLOCK), BLOCK, False)
    assert not out.any() and cable._music_gain == 0.0
    other = FakeSource("vlc.exe", RATE)
    cable.attach_music(other)
    out = run(cable, 10)[:, 0]
    assert out[0] < 0.01 and out[-1] == pytest.approx(1.0) and max_jump(out) < 0.01  # remonte de zéro
