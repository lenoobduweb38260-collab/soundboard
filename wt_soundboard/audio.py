"""Audio : mixage vers le câble virtuel (micro), retour casque, écoute d'un son, vumètres.

La bibliothèque de sons vit dans ``library.py`` ; elle reste importable d'ici
(``from wt_soundboard.audio import SoundLibrary``) pour compatibilité.
"""

from __future__ import annotations

import collections
import logging
import math
import re
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np

from wt_soundboard.library import (  # noqa: F401  (ré-exportés)
    AUDIO_EXTS,
    LibraryError,
    SoundEntry,
    SoundLibrary,
    as_float_audio,
    fit_channels,
    is_number,
    resample,
    valid_rate,
)

try:  # PortAudio peut manquer (tests, serveurs sans carte son)
    import sounddevice as sd
except (ImportError, OSError):  # pragma: no cover
    sd = None

try:
    import soundfile as sf
except (ImportError, OSError):  # pragma: no cover
    sf = None

log = logging.getLogger(__name__)

LEVEL_RELEASE = 0.25  # secondes pour qu'un vumètre retombe de moitié
LEVEL_STALE = 0.6  # sans nouvelles du flux audio pendant ce temps : niveau 0
VOICE_GRACE = 1.0  # un son encore « en cours » ce temps après sa fin : le flux ne joue plus


# ---------------------------------------------------------------- utilitaires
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
    raise ValueError(f"Appareil audio introuvable : {label} (débranché ?)")


def is_virtual_cable(name: str) -> bool:
    """Côté « micro » du câble virtuel (à ne jamais prendre comme vrai micro)."""
    n = name.lower()
    return ("cable" in n and "output" in n) or "voicemeeter out" in n


def is_virtual_cable_input(name: str) -> bool:
    """Côté « haut-parleur » du câble virtuel (là où on envoie les sons)."""
    return "cable input" in name.lower()


_CABLE_IN = re.compile(r"\bcable\b.*\bin(put)?\b")  # « CABLE In 16ch », « CABLE-A Input »…
_ALIASES = ("mapper", "mappeur", "principal", "primary")  # noms qui veulent dire « sortie par défaut »


def leads_to_mic(name: str, cable_name: str = "") -> bool:
    """Vrai si jouer sur cette sortie enverrait le son dans le micro virtuel."""
    n = name.lower()
    if "vb-audio" in n or "voicemeeter" in n or _CABLE_IN.search(n):
        return True
    cable = cable_name.lower()
    # MME coupe les noms à 31 caractères : on compare le début
    return bool(cable) and n[:31] == cable[:31]


def is_default_alias(name: str) -> bool:
    """« Mappeur de sons », « Périphérique audio principal » : la sortie par défaut de Windows."""
    n = name.lower()
    return any(word in n for word in _ALIASES)


def _stream_alive(stream: Any) -> bool:
    """Le flux PortAudio tourne-t-il encore ? (faux après un débranchement ou une erreur)"""
    if stream is None:
        return False
    try:
        return bool(stream.active)
    except Exception:
        return False


class _Meter:
    """Crête récente d'un signal (0..1) : monte tout de suite, redescend doucement."""

    def __init__(self) -> None:
        self._state: tuple[float, float] = (0.0, 0.0)  # (crête, heure)

    def feed(self, block: np.ndarray, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        peak = float(np.abs(block).max()) if block.size else 0.0
        if not math.isfinite(peak):
            peak = 1.0
        old, t = self._state
        held = old * 0.5 ** (max(0.0, now - t) / LEVEL_RELEASE)
        self._state = (max(peak, held), now)

    def value(self, now: float | None = None) -> float:
        now = time.monotonic() if now is None else now
        peak, t = self._state
        age = now - t
        if age > LEVEL_STALE:
            return 0.0
        level = peak * 0.5 ** (max(0.0, age) / LEVEL_RELEASE)
        return float(min(1.0, level)) if level >= 1e-4 else 0.0

    def reset(self) -> None:
        self._state = (0.0, 0.0)


# MME accepte toutes les fréquences : c'est le plus tolérant sous Windows
_API_PREFERENCE = ["MME", "Windows DirectSound", "Windows WASAPI"]
_NOT_A_MIC = ("mapper", "mappeur", "principal", "primary", "stereo mix", "mixage st",
              "what u hear", "loopback")


def describe_devices() -> list[dict]:
    out = []
    for i, info in enumerate(sd.query_devices()):
        api = sd.query_hostapis(info["hostapi"])["name"]
        out.append({"index": i, "name": info["name"], "api": api,
                    "in": info["max_input_channels"], "out": info["max_output_channels"]})
    return out


def _api_rank(dev: dict) -> int:
    return _API_PREFERENCE.index(dev["api"]) if dev["api"] in _API_PREFERENCE else 99


def auto_cable(devices: list[dict]) -> int | None:
    """Trouve tout seul « CABLE Input (VB-Audio Virtual Cable) »."""
    cands = [d for d in devices if d["out"] > 0 and is_virtual_cable_input(d["name"])]
    if not cands:
        cands = [d for d in devices if d["out"] > 0 and "voicemeeter input" in d["name"].lower()]
    cands.sort(key=_api_rank)
    return cands[0]["index"] if cands else None


def _real_default_input(devices: list[dict]) -> int | None:
    """Le micro par défaut de Windows (WASAPI donne le vrai nom, MME dit « Mappeur »)."""
    try:
        for api in sd.query_hostapis():
            if api["name"] == "Windows WASAPI" and api.get("default_input_device", -1) >= 0:
                return api["default_input_device"]
        default = sd.default.device[0]
    except Exception:
        return None
    return default if default is not None and 0 <= default < len(devices) else None


def _real_default_output(devices: list[dict]) -> int | None:
    """La sortie par défaut de Windows sous son vrai nom (pas « Mappeur de sons »)."""
    try:
        for api in sd.query_hostapis():
            if api["name"] == "Windows WASAPI" and api.get("default_output_device", -1) >= 0:
                idx = api["default_output_device"]
                return idx if 0 <= idx < len(devices) else None
        default = sd.default.device[1]
    except Exception:
        return None
    return default if default is not None and 0 <= default < len(devices) else None


def _is_real_mic(d: dict) -> bool:
    n = d["name"].lower()
    return d["in"] > 0 and not is_virtual_cable(d["name"]) and not any(w in n for w in _NOT_A_MIC)


def auto_mic(devices: list[dict]) -> int | None:
    """Trouve le vrai micro : le micro par défaut, sauf si c'est le câble virtuel."""
    default = _real_default_input(devices)
    if default is not None and _is_real_mic(devices[default]):
        name = devices[default]["name"]
        # même micro dans l'API la plus tolérante (MME tronque les noms à 31 caractères)
        same = [d for d in devices if d["in"] > 0 and (d["name"] == name or (
            len(d["name"]) >= 20 and name.startswith(d["name"])))]
        same.sort(key=_api_rank)
        return same[0]["index"] if same else default
    cands = [d for d in devices if _is_real_mic(d)]
    cands.sort(key=lambda d: (_api_rank(d), "mic" not in d["name"].lower()))
    return cands[0]["index"] if cands else None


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
        self._voices: list[list] = []  # [données, position, volume, heure limite]
        self._lock = threading.Lock()
        self.clock = time.monotonic  # remplaçable dans les tests
        self._callback_error = ""
        self.out_meter = _Meter()  # ce qui sort (sons + micro)
        self.mic_meter = _Meter()  # le vrai micro seul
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
    def alive(self) -> bool:
        """Faux si le flux s'est arrêté tout seul (appareil débranché, erreur du pilote)."""
        stream = self.stream
        return stream is None or _stream_alive(stream)

    @property
    def busy(self) -> bool:
        """Un son est en cours. Un son que le flux ne joue plus ne compte pas : il est jeté."""
        alive = self.alive
        with self._lock:
            if not alive:
                self._voices = []
            elif self._voices:
                now = self.clock()
                self._voices = [v for v in self._voices if now < v[3]]
            return bool(self._voices)

    def play(self, data: np.ndarray, volume: float = 1.0) -> float:
        """Ajoute un son au mixage. Renvoie sa durée (0 si le flux ne tourne plus)."""
        if (data.ndim != 2 or data.shape[1] not in (1, self.channels) or not len(data)
                or not self.alive):
            return 0.0
        duration = len(data) / self.samplerate
        with self._lock:
            self._voices.append([data, 0, volume, self.clock() + duration + VOICE_GRACE])
        return duration

    @property
    def level(self) -> float:
        """Crête récente de la sortie (0..1)."""
        return self.out_meter.value()

    def stop_all(self) -> None:
        with self._lock:
            self._voices.clear()

    def mix(self, frames: int) -> np.ndarray:
        out = np.zeros((frames, self.channels), dtype=np.float32)
        with self._lock:
            alive = []
            now = self.clock() if self._voices else 0.0
            for voice in self._voices:
                data, pos, vol = voice[:3]
                if now >= voice[3]:  # flux resté bloqué : on ne rejoue pas un vieux son en retard
                    continue
                try:
                    chunk = data[pos:pos + frames]
                    out[:len(chunk)] += chunk * vol
                except Exception:  # une voix fautive ne doit pas arrêter le flux (ni le micro)
                    continue
                voice[1] = pos + len(chunk)
                if voice[1] < len(data):
                    alive.append(voice)
            self._voices = alive
        out *= self.volume
        if self.mic is not None:
            voice = self.mic.read(frames)
            self.mic_meter.feed(voice)
            out += voice[:, None] * self.mic_volume
        np.clip(out, -1.0, 1.0, out=out)
        self.out_meter.feed(out)
        return out

    def _callback(self, outdata, frames, time_info, status) -> None:
        try:
            outdata[:] = self.mix(frames)
        except Exception as exc:  # une erreur ici arrêterait le flux : on joue du silence
            outdata[:] = 0
            if str(exc) != self._callback_error:
                self._callback_error = str(exc)
                log.exception("Erreur dans le mixage audio")


class AudioEngine:
    """Regroupe : câble virtuel (+ micro), retour casque et écoute d'un son (aperçu)."""

    def __init__(self, cfg, library: SoundLibrary):
        self.cfg = cfg
        self.library = library
        self.cable: OutputMixer | None = None
        self.monitor: OutputMixer | None = None
        self.mic: MicSource | None = None
        self.error: str | None = None
        self.preview_error: str | None = None  # pourquoi l'écoute d'un son n'a pas marché
        self.cable_name = self.mic_name = self.monitor_name = self.preview_name = ""
        self._preview: OutputMixer | None = None
        self._preview_lock = threading.RLock()

    def start(self) -> None:
        self.stop()
        self.error = None
        self.cable_name = self.mic_name = self.monitor_name = ""
        if sd is None:
            self.error = "carte son introuvable"
            return
        cfg = self.cfg
        latency = cfg["audio_latency"]
        try:
            devices = describe_devices()
            # 1) micro virtuel : choisi, sinon trouvé automatiquement
            if cfg["output_device"]:
                out_idx = find_device(cfg["output_device"], "output")
            else:
                out_idx = auto_cable(devices)
            if out_idx is not None:
                self.cable = OutputMixer(out_idx, cfg["sound_volume"], latency=latency)
                self.cable_name = devices[out_idx]["name"]
            # 2) vrai micro renvoyé dans le micro virtuel
            if self.cable is not None and cfg["mic_passthrough"]:
                if cfg["mic_device"]:
                    mic_idx = find_device(cfg["mic_device"], "input")
                else:
                    mic_idx = auto_mic(devices)
                if mic_idx is not None:
                    if is_virtual_cable(devices[mic_idx]["name"]):
                        raise ValueError(
                            "« Mon micro » est réglé sur le micro virtuel lui-même : "
                            "choisis ton vrai micro (sinon écho).")
                    self.mic = MicSource(mic_idx, self.cable.samplerate, latency=latency)
                    self.mic_name = devices[mic_idx]["name"]
                    self.cable.mic = self.mic
                    self.cable.mic_volume = cfg["mic_volume"]
            # 3) retour dans le casque
            if cfg["monitor_enabled"]:
                if cfg["monitor_device"]:
                    mon_idx = find_device(cfg["monitor_device"], "output")
                else:
                    mon_idx = sd.default.device[1]
                    if mon_idx is None or mon_idx < 0:
                        mon_idx = next((d["index"] for d in devices if d["out"] > 0), None)
                if (mon_idx is not None and mon_idx != out_idx
                        and not is_virtual_cable_input(devices[mon_idx]["name"])):
                    self.monitor = OutputMixer(mon_idx, cfg["monitor_volume"], latency=latency)
                    self.monitor_name = devices[mon_idx]["name"]
            for part in (self.mic, self.cable, self.monitor):
                if part is not None:
                    part.start()
        except ValueError as exc:  # nos propres messages, déjà en français simple
            log.exception("Erreur audio")
            self.error = str(exc)
            self.stop()
        except Exception as exc:
            log.exception("Erreur audio")
            self.error = f"le son ne démarre pas, vérifie tes appareils audio ({exc})"
            self.stop()

    def stop(self) -> None:
        with self._preview_lock:
            preview, self._preview = self._preview, None
        for part in (self.mic, self.cable, self.monitor, preview):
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
        preview = self._preview  # un autre thread peut l'enlever entre deux lignes
        if preview is not None:
            preview.volume = self._preview_volume()

    @property
    def busy(self) -> bool:
        """Un son (hors aperçu) est en cours sur le micro virtuel ou dans le casque.

        Une sortie dont le flux s'est arrêté (casque débranché…) ne compte pas.
        """
        return any(m is not None and m.busy for m in (self.cable, self.monitor))

    def dead_outputs(self) -> list[str]:
        """Sorties dont le flux s'est arrêté tout seul : ``"cable"``, ``"monitor"``, ``"preview"``.

        Liste vide = tout va bien. Sinon : proposer ``Engine.restart_audio()``.
        """
        parts = (("cable", self.cable), ("monitor", self.monitor), ("preview", self._preview))
        return [name for name, mixer in parts if mixer is not None and not mixer.alive]

    @property
    def previewing(self) -> bool:
        """Une écoute (aperçu dans le casque) est en cours."""
        preview = self._preview
        return bool(preview is not None and preview.busy)

    # ------------------------------------------------------------ lecture
    def _targets(self, to_mic: bool, to_monitor: bool) -> list[OutputMixer]:
        targets = []
        if to_mic and self.cable is not None:
            targets.append(self.cable)
        if to_monitor and self.monitor is not None:
            targets.append(self.monitor)
        return targets

    @staticmethod
    def _volume(volume: Any) -> float:
        if not is_number(volume):
            return 1.0
        return float(min(4.0, max(0.0, float(volume))))

    @staticmethod
    def _prepare(x: Any, sr: int, mixer: OutputMixer) -> np.ndarray:
        """Tableau quelconque -> float32 à la fréquence et au nombre de canaux du mixeur."""
        if not valid_rate(sr):
            raise LibraryError("Fréquence du son invalide.")
        data = fit_channels(as_float_audio(x), mixer.channels)
        return np.ascontiguousarray(resample(data, int(round(float(sr))), mixer.samplerate))

    def play_file(self, path: Path | None, *, volume: float = 1.0, to_mic: bool = True,
                  to_monitor: bool = True) -> float:
        """Joue un fichier (ou un bip si None). Renvoie la durée en secondes."""
        duration = 0.0
        volume = self._volume(volume)
        for mixer in self._targets(to_mic, to_monitor):
            if path is None:
                data = beep(mixer.samplerate, mixer.channels)
            else:
                data = self.library.load(path, mixer.samplerate, mixer.channels)
            duration = max(duration, mixer.play(data, volume))
        return duration

    def play_array(self, x: Any, sr: int, *, to_mic: bool = True, to_monitor: bool = True,
                   volume: float = 1.0) -> float:
        """Joue un son donné en tableau. Renvoie sa durée (0 si rien n'a pu être joué).

        Lève ``LibraryError`` si ``x`` n'est pas un son ou si ``sr`` n'est pas une fréquence.
        """
        duration = 0.0
        volume = self._volume(volume)
        for mixer in self._targets(to_mic, to_monitor):
            data = self._prepare(x, sr, mixer)
            if len(data):
                duration = max(duration, mixer.play(data, volume))
        return duration

    # ------------------------------------------------------------ aperçu (casque seulement)
    def _preview_volume(self) -> float:
        return self._volume(self.cfg.get("preview_volume", 0.8))

    def _preview_device(self, devices: list[dict]) -> int | None:
        """Sortie d'écoute : celle du casque, JAMAIS une sortie qui mène au micro virtuel."""
        cable_name = self.cable_name
        # si la sortie par défaut de Windows est le câble, « Mappeur de sons » y mène aussi
        default = _real_default_output(devices)
        default_is_cable = (default is not None
                            and leads_to_mic(devices[default]["name"], cable_name))

        def usable(idx: int | None) -> bool:
            if idx is None or not 0 <= idx < len(devices) or devices[idx]["out"] <= 0:
                return False
            name = devices[idx]["name"]
            if leads_to_mic(name, cable_name):
                return False
            return not (default_is_cable and is_default_alias(name))

        wanted: int | None = None
        if self.cfg["monitor_device"]:
            try:
                wanted = find_device(self.cfg["monitor_device"], "output")
            except ValueError:
                wanted = None
        if not usable(wanted):
            try:
                wanted = sd.default.device[1]
            except Exception:
                wanted = None
        if usable(wanted):
            return wanted
        cands = [d for d in devices if usable(d["index"])]
        # un vrai appareil d'abord ; « Mappeur de sons » en dernier recours
        cands.sort(key=lambda d: (is_default_alias(d["name"]), _api_rank(d)))
        return cands[0]["index"] if cands else None

    def _ensure_preview(self) -> OutputMixer | None:
        if self._preview is not None:
            if self._preview.alive:
                return self._preview
            dead, self._preview = self._preview, None  # flux mort (casque débranché) : on rouvre
            try:
                dead.close()
            except Exception:
                pass
        if sd is None:
            self.preview_error = "Pas de carte son sur ce PC : impossible d'écouter le son."
            return None
        try:
            devices = describe_devices()
            idx = self._preview_device(devices)
            if idx is None:
                self.preview_error = ("Je ne trouve pas ton casque ou tes haut-parleurs : "
                                      "impossible d'écouter le son.")
                return None
            mixer = OutputMixer(idx, self._preview_volume(), latency=self.cfg["audio_latency"])
            mixer.start()
        except Exception as exc:
            log.exception("Aperçu impossible")
            self.preview_error = f"Impossible d'écouter le son dans ton casque ({exc})."
            return None
        self._preview = mixer
        self.preview_name = devices[idx]["name"]
        return mixer

    def preview(self, x_or_path: Any, sr: int | None = None) -> float:
        """Fait écouter un son dans le casque SEULEMENT (jamais dans le micro).

        ``x_or_path`` : chemin d'un fichier, ou tableau numpy avec ``sr``. Marche sans câble
        virtuel et même si « m'entendre » est décoché. Remplace l'écoute en cours.
        Renvoie la durée ; 0 si impossible (la raison est dans ``preview_error``).
        """
        with self._preview_lock:
            self.preview_error = None
            mixer = self._ensure_preview()
            if mixer is None:
                return 0.0
            try:
                if isinstance(x_or_path, (str, Path)):
                    data = self.library.load(Path(x_or_path), mixer.samplerate, mixer.channels)
                else:
                    if sr is None:
                        raise LibraryError("Fréquence du son inconnue.")
                    data = self._prepare(x_or_path, sr, mixer)
            except LibraryError as exc:
                self.preview_error = str(exc)
                return 0.0
            except Exception:  # entrée inattendue : l'écoute ne doit jamais faire planter l'interface
                log.exception("Aperçu impossible")
                self.preview_error = "Impossible d'écouter ce son."
                return 0.0
            mixer.stop_all()
            if not len(data):
                return 0.0
            mixer.volume = self._preview_volume()
            return mixer.play(data)

    def stop_preview(self) -> None:
        preview = self._preview
        if preview is not None:
            preview.stop_all()

    def stop_sounds(self, preview: bool = True) -> None:
        """Coupe tous les sons en cours (aperçu compris, sauf ``preview=False``)."""
        for mixer in (self.cable, self.monitor):
            if mixer:
                mixer.stop_all()
        if preview:
            self.stop_preview()

    # ------------------------------------------------------------ vumètres
    def levels(self) -> dict[str, float]:
        """Crêtes récentes entre 0 et 1 : ``mic`` (ton vrai micro), ``out`` (ce qui part
        dans le micro virtuel, sinon dans le casque), ``monitor`` et ``preview`` (casque)."""
        cable, monitor, preview = self.cable, self.monitor, self._preview
        out = cable or monitor
        return {
            "mic": cable.mic_meter.value() if cable is not None and cable.mic is not None else 0.0,
            "out": out.out_meter.value() if out is not None else 0.0,
            "monitor": monitor.out_meter.value() if monitor is not None else 0.0,
            "preview": preview.out_meter.value() if preview is not None else 0.0,
        }
