"""Aides partagées par les essais tirés de l'ancien test_core.py (images de jeu, faux sons,
faux périphériques audio). Ce n'est pas un fichier d'essais : pytest ne le lance pas."""
import types

import numpy as np
import pytest

from wt_soundboard import audio as audio_mod
from wt_soundboard.audio import AudioEngine, SoundLibrary
from wt_soundboard.config import Config

sf = pytest.importorskip("soundfile")


# ------------------------------------------------------------------ images de jeu
def _scene(with_icon: bool, shift=(0, 0), noise=0):
    rng = np.random.default_rng(1)
    img = np.full((400, 600, 3), 40, np.uint8)
    img += rng.integers(0, 15, img.shape, dtype=np.uint8)
    if with_icon:
        x, y = 300 + shift[0], 350 + shift[1]
        cvimg = img[y:y + 30, x:x + 30]
        cvimg[:] = (30, 30, 200)
        cvimg[8:22, 8:22] = (255, 255, 255)
    if noise:
        img = np.clip(img.astype(int) + rng.integers(-noise, noise, img.shape), 0, 255).astype(np.uint8)
    return img


def _write_wav(path, seconds=0.1, rate=22050, value=0.5):
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(path), np.full(int(rate * seconds), value, np.float32), rate)


# ------------------------------------------------------------------ audio : faux périphériques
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

    def __init__(self, devices, default_out=-1, default_in=-1, fail_output=()):
        self.devices = [{"name": name, "hostapi": 0, "max_input_channels": ins,
                         "max_output_channels": outs, "default_samplerate": 48000.0}
                        for name, ins, outs in devices]
        self.default = types.SimpleNamespace(device=[default_in, default_out])
        self.streams: list[FakeStream] = []
        self.fail_output = set(fail_output)

    def query_devices(self, device=None, kind=None):
        return self.devices if device is None else self.devices[device]

    def query_hostapis(self, index=None):
        apis = [{"name": "MME", "default_input_device": self.default.device[0]}]
        return apis if index is None else apis[index]

    def OutputStream(self, **kw):  # noqa: N802
        if kw.get("device") in self.fail_output:
            raise RuntimeError("Error opening OutputStream: Invalid device [PaErrorCode -9996]")
        return FakeStream(self, "output", **kw)

    def InputStream(self, **kw):  # noqa: N802
        return FakeStream(self, "input", **kw)


CABLE_IN = ("CABLE Input (VB-Audio Virtual Cable)", 0, 2)


CABLE_OUT = ("CABLE Output (VB-Audio Virtual Cable)", 2, 0)


HEADSET = ("Casque (Realtek(R) Audio)", 0, 2)


MIC = ("Microphone (Realtek(R) Audio)", 1, 0)


def _audio(tmp_path, monkeypatch, sd, **settings):
    monkeypatch.setattr(audio_mod, "sd", sd)
    cfg = Config(tmp_path / "config.json")
    cfg.data.update(settings)
    engine = AudioEngine(cfg, SoundLibrary(cfg.sounds_path))
    engine.start()
    return cfg, engine
