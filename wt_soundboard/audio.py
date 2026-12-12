"""Audio : bibliothèque de sons, mixage vers le câble virtuel (micro) et retour casque."""

from __future__ import annotations

import collections
import logging
import random
import threading
from pathlib import Path

import numpy as np

try:  # PortAudio peut manquer (tests, serveurs sans carte son)
    import sounddevice as sd
except (ImportError, OSError):  # pragma: no cover
    sd = None

try:
    import soundfile as sf
except (ImportError, OSError):  # pragma: no cover
    sf = None

log = logging.getLogger(__name__)

AUDIO_EXTS = {".wav", ".ogg", ".flac", ".mp3", ".aiff", ".aif"}


# ---------------------------------------------------------------- utilitaires
def resample(data: np.ndarray, src_rate: int, dst_rate: int) -> np.ndarray:
    """Rééchantillonnage linéaire (suffisant pour des voix)."""
    if src_rate == dst_rate or len(data) == 0:
        return data.astype(np.float32, copy=False)
    n_out = max(1, int(round(len(data) * dst_rate / src_rate)))
    x_old = np.arange(len(data), dtype=np.float64)
    x_new = np.linspace(0, len(data) - 1, n_out)
    out = np.empty((n_out, data.shape[1]), dtype=np.float32)
    for c in range(data.shape[1]):
        out[:, c] = np.interp(x_new, x_old, data[:, c])
    return out


def fit_channels(data: np.ndarray, channels: int) -> np.ndarray:
    if data.ndim == 1:
        data = data[:, None]
    have = data.shape[1]
    if have == channels:
        return data
    if have == 1:
        return np.repeat(data, channels, axis=1)
    if channels == 1:
        return data.mean(axis=1, keepdims=True)
    if have > channels:
        return data[:, :channels]
    return np.concatenate([data, np.repeat(data[:, -1:], channels - have, axis=1)], axis=1)


def beep(rate: int = 48000, channels: int = 2, freq: float = 880.0, dur: float = 0.35) -> np.ndarray:
    t = np.arange(int(rate * dur)) / rate
    env = np.minimum(1.0, np.minimum(t / 0.01, (dur - t) / 0.05))
    tone = 0.4 * np.sin(2 * np.pi * freq * t) * env
    return fit_channels(tone.astype(np.float32), channels)


def device_label(index: int) -> str:
    info = sd.query_devices(index)
    api = sd.query_hostapis(info["hostapi"])["name"]
    return f"{info['name']} [{api}]"


def list_devices(kind: str) -> list[str]:
    """Liste les périphériques ('output' ou 'input') sous forme 'Nom [API]'."""
    if sd is None:
        return []
    key = "max_output_channels" if kind == "output" else "max_input_channels"
    labels = []
    try:
        for i, info in enumerate(sd.query_devices()):
            if info[key] > 0:
                labels.append(device_label(i))
    except Exception:  # pragma: no cover
        log.exception("Impossible de lister les périphériques audio")
    return labels


def find_device(label: str, kind: str) -> int | None:
    """Retrouve l'index d'un périphérique depuis son libellé (None = défaut)."""
    if not label or sd is None:
        return None
    key = "max_output_channels" if kind == "output" else "max_input_channels"
    devices = sd.query_devices()
    for i, info in enumerate(devices):
        if info[key] > 0 and device_label(i) == label:
            return i
    name = label.rsplit(" [", 1)[0].lower()  # le libellé a pu changer d'API
    for i, info in enumerate(devices):
        if info[key] > 0 and info["name"].lower() == name:
            return i
    for i, info in enumerate(devices):
        if info[key] > 0 and name in info["name"].lower():
            return i
    raise ValueError(f"Périphérique introuvable : {label}")


def is_virtual_cable(name: str) -> bool:
    n = name.lower()
    return ("cable" in n and "output" in n) or "voicemeeter out" in n


# ---------------------------------------------------------------- bibliothèque
class SoundLibrary:
    """Sons rangés en ``sons/<nation>/<événement>/*.wav`` (+ ``common`` en secours)."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self._cache: dict[tuple[str, int, int], np.ndarray] = {}
        self._last: dict[tuple[str, str], Path] = {}

    def files(self, nation: str | None, event: str) -> list[Path]:
        result: list[Path] = []
        for folder in ([nation] if nation else []) + ["common"]:
            d = self.root / folder / event
            if d.is_dir():
                result = sorted(p for p in d.iterdir() if p.suffix.lower() in AUDIO_EXTS)
            if result:
                break
        return result

    def counts(self) -> dict[str, dict[str, int]]:
        out: dict[str, dict[str, int]] = {}
        if not self.root.is_dir():
            return out
        for nation_dir in sorted(p for p in self.root.iterdir() if p.is_dir()):
            for ev_dir in sorted(p for p in nation_dir.iterdir() if p.is_dir()):
                n = sum(1 for p in ev_dir.iterdir() if p.suffix.lower() in AUDIO_EXTS)
                out.setdefault(nation_dir.name, {})[ev_dir.name] = n
        return out

    def pick(self, nation: str | None, event: str) -> Path | None:
        files = self.files(nation, event)
        if not files:
            return None
        key = (nation or "", event)
        choices = [f for f in files if f != self._last.get(key)] or files
        choice = random.choice(choices)
        self._last[key] = choice
        return choice

    def load(self, path: Path, rate: int, channels: int) -> np.ndarray:
        key = (str(path), rate, channels)
        if key not in self._cache:
            if sf is None:
                raise RuntimeError("soundfile n'est pas installé")
            data, src_rate = sf.read(str(path), dtype="float32", always_2d=True)
            data = fit_channels(data, channels)
            self._cache[key] = np.ascontiguousarray(resample(data, src_rate, rate))
        return self._cache[key]

    def clear_cache(self) -> None:
        self._cache.clear()


# ---------------------------------------------------------------- micro
class MicSource:
    """Capture le vrai micro et le met à disposition du mixeur (tampon circulaire)."""

    def __init__(self, device: int | None, target_rate: int, max_latency: float = 0.15,
                 latency: str = "low"):
        self.target_rate = target_rate
        self.max_frames = int(target_rate * max_latency)
        self._chunks: collections.deque[np.ndarray] = collections.deque()
        self._count = 0
        self._lock = threading.Lock()
        self._phase = 0.0
        self.stream = None
        if sd is None:
            return
        info = sd.query_devices(device if device is not None else sd.default.device[0], "input")
        try:  # on tente directement la fréquence du câble
            self.rate = target_rate
            self.stream = sd.InputStream(device=device, samplerate=target_rate, channels=1,
                                         dtype="float32", callback=self._callback, latency=latency)
        except Exception:
            self.rate = int(info["default_samplerate"])
            self.stream = sd.InputStream(device=device, samplerate=self.rate, channels=1,
                                         dtype="float32", callback=self._callback, latency=latency)

    def start(self) -> None:
        if self.stream is not None:
            self.stream.start()

    def close(self) -> None:
        if self.stream is not None:
            self.stream.stop()
            self.stream.close()
            self.stream = None

    def _callback(self, indata, frames, time_info, status) -> None:
        self.push(indata[:, 0].copy())

    def push(self, mono: np.ndarray) -> None:
        if self.rate != self.target_rate and len(mono):
            ratio = self.target_rate / self.rate
            n_out = int(len(mono) * ratio + self._phase)
            self._phase = len(mono) * ratio + self._phase - n_out
            if n_out <= 0:
                return
            mono = np.interp(np.linspace(0, len(mono) - 1, n_out),
                             np.arange(len(mono)), mono).astype(np.float32)
        with self._lock:
            self._chunks.append(mono.astype(np.float32, copy=False))
            self._count += len(mono)
            while self._count > self.max_frames and len(self._chunks) > 1:
                self._count -= len(self._chunks.popleft())

    def read(self, frames: int) -> np.ndarray:
        out = np.zeros(frames, dtype=np.float32)
        pos = 0
        with self._lock:
            while pos < frames and self._chunks:
                chunk = self._chunks[0]
                take = min(frames - pos, len(chunk))
                out[pos:pos + take] = chunk[:take]
                pos += take
                if take == len(chunk):
                    self._chunks.popleft()
                else:
                    self._chunks[0] = chunk[take:]
                self._count -= take
        return out


# ---------------------------------------------------------------- mixeur
class OutputMixer:
    """Flux de sortie qui mixe les sons en cours (+ éventuellement le micro)."""

    def __init__(self, device: int | None, volume: float = 1.0, mic: MicSource | None = None,
                 mic_volume: float = 1.0, latency: str = "low", samplerate: int | None = None,
                 channels: int | None = None, open_stream: bool = True):
        self.volume = volume
        self.mic = mic
        self.mic_volume = mic_volume
        self._voices: list[list] = []  # [données, position, volume]
        self._lock = threading.Lock()
        self.stream = None
        if open_stream and sd is not None:
            info = sd.query_devices(device if device is not None else sd.default.device[1], "output")
            self.samplerate = samplerate or int(info["default_samplerate"])
            self.channels = channels or min(2, int(info["max_output_channels"]))
            self.stream = sd.OutputStream(device=device, samplerate=self.samplerate,
                                          channels=self.channels, dtype="float32",
                                          callback=self._callback, latency=latency)
        else:
            self.samplerate = samplerate or 48000
            self.channels = channels or 2

    def start(self) -> None:
        if self.stream is not None:
            self.stream.start()

    def close(self) -> None:
        if self.stream is not None:
            self.stream.stop()
            self.stream.close()
            self.stream = None

    @property
    def busy(self) -> bool:
        with self._lock:
            return bool(self._voices)

    def play(self, data: np.ndarray, volume: float = 1.0) -> float:
        with self._lock:
            self._voices.append([data, 0, volume])
        return len(data) / self.samplerate

    def stop_all(self) -> None:
        with self._lock:
            self._voices.clear()

    def mix(self, frames: int) -> np.ndarray:
        out = np.zeros((frames, self.channels), dtype=np.float32)
        with self._lock:
            alive = []
            for voice in self._voices:
                data, pos, vol = voice
                chunk = data[pos:pos + frames]
                out[:len(chunk)] += chunk * vol
                voice[1] = pos + len(chunk)
                if voice[1] < len(data):
                    alive.append(voice)
            self._voices = alive
        out *= self.volume
        if self.mic is not None:
            out += self.mic.read(frames)[:, None] * self.mic_volume
        np.clip(out, -1.0, 1.0, out=out)
        return out

    def _callback(self, outdata, frames, time_info, status) -> None:
        outdata[:] = self.mix(frames)


class AudioEngine:
    """Regroupe : câble virtuel (+ micro) et retour casque."""

    def __init__(self, cfg, library: SoundLibrary):
        self.cfg = cfg
        self.library = library
        self.cable: OutputMixer | None = None
        self.monitor: OutputMixer | None = None
        self.mic: MicSource | None = None
        self.error: str | None = None

    def start(self) -> None:
        self.stop()
        self.error = None
        if sd is None:
            self.error = "PortAudio / sounddevice indisponible"
            return
        cfg = self.cfg
        latency = cfg["audio_latency"]
        try:
            out_idx = find_device(cfg["output_device"], "output")
            # création du mixeur d'abord pour connaître sa fréquence
            self.cable = OutputMixer(out_idx, cfg["sound_volume"], latency=latency)
            if cfg["mic_passthrough"]:
                mic_idx = find_device(cfg["mic_device"], "input")
                mic_name = sd.query_devices(
                    mic_idx if mic_idx is not None else sd.default.device[0], "input")["name"]
                if is_virtual_cable(mic_name):
                    raise ValueError(
                        f"Le micro choisi ({mic_name}) est le câble virtuel lui-même : "
                        "choisissez votre VRAI micro dans « Mon micro » (risque d'écho).")
                self.mic = MicSource(mic_idx, self.cable.samplerate, latency=latency)
                self.cable.mic = self.mic
                self.cable.mic_volume = cfg["mic_volume"]
            if cfg["monitor_enabled"]:
                mon_idx = find_device(cfg["monitor_device"], "output")
                if out_idx is None or mon_idx != out_idx:
                    self.monitor = OutputMixer(mon_idx, cfg["monitor_volume"], latency=latency)
            for part in (self.mic, self.cable, self.monitor):
                if part is not None:
                    part.start()
        except Exception as exc:
            log.exception("Erreur audio")
            self.error = str(exc)
            self.stop()

    def stop(self) -> None:
        for part in (self.mic, self.cable, self.monitor):
            if part is not None:
                try:
                    part.close()
                except Exception:  # pragma: no cover
                    pass
        self.cable = self.monitor = self.mic = None

    def set_volumes(self) -> None:
        if self.cable:
            self.cable.volume = self.cfg["sound_volume"]
            self.cable.mic_volume = self.cfg["mic_volume"]
        if self.monitor:
            self.monitor.volume = self.cfg["monitor_volume"]

    @property
    def busy(self) -> bool:
        return bool(self.cable and self.cable.busy)

    def play_file(self, path: Path | None) -> float:
        """Joue un fichier (ou un bip si None). Renvoie la durée en secondes."""
        duration = 0.0
        for mixer in (self.cable, self.monitor):
            if mixer is None:
                continue
            if path is None:
                data = beep(mixer.samplerate, mixer.channels)
            else:
                data = self.library.load(path, mixer.samplerate, mixer.channels)
            duration = max(duration, mixer.play(data))
        return duration

    def stop_sounds(self) -> None:
        for mixer in (self.cable, self.monitor):
            if mixer:
                mixer.stop_all()
