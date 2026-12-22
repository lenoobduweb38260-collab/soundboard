"""Enregistreurs : le micro, et « ce que joue le PC » (boucle WASAPI, Windows).

Aucune méthode publique ne lève d'exception pour un problème de matériel : le message
(en français, montrable tel quel) est rangé dans ``.error``.
"""

from __future__ import annotations

import logging
import sys
import threading
import time
from collections.abc import Callable
from typing import Any

import numpy as np

log = logging.getLogger(__name__)

_CLOSE_TIMEOUT = 3.0  # secondes laissées à la carte son pour se fermer


class RecorderError(RuntimeError):
    """Problème d'enregistrement ; le message est en français."""


# ---------------------------------------------------------------- utilitaires
def _bounded(value: object, default: float, low: float, high: float) -> float:
    """``value`` en nombre entre ``low`` et ``high`` ; ``default`` si ce n'est pas un nombre."""
    try:
        v = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return default
    if v != v:  # NaN
        return default
    return min(high, max(low, v))


class _Meter:
    """Crête récente (0..1) qui retombe toute seule quand plus rien n'arrive."""

    HALF_LIFE = 0.12  # secondes pour perdre la moitié du niveau

    def __init__(self, clock: Callable[[], float]):
        self._clock = clock
        self._lock = threading.Lock()
        self._peak = 0.0
        self._at = 0.0

    def _now_value(self, now: float) -> float:
        value = self._peak * 0.5 ** (max(0.0, now - self._at) / self.HALF_LIFE)
        return value if value >= 0.002 else 0.0

    def feed(self, peak: float) -> None:
        now = self._clock()
        peak = min(1.0, max(0.0, float(peak)))
        with self._lock:
            if peak >= self._now_value(now):
                self._peak, self._at = peak, now

    def value(self) -> float:
        now = self._clock()
        with self._lock:
            return self._now_value(now)

    def reset(self) -> None:
        with self._lock:
            self._peak = 0.0


def _run_with_timeout(fn: Callable[[], None], timeout: float, what: str) -> bool:
    """Lance ``fn`` à part et attend au plus ``timeout`` s (une carte son peut bloquer)."""

    def guarded() -> None:
        try:
            fn()
        except Exception:
            log.exception("Erreur pendant : %s", what)

    t = threading.Thread(target=guarded, daemon=True, name="wt-audio-close")
    t.start()
    t.join(timeout)
    if t.is_alive():
        log.warning("%s : pas de réponse après %.1f s, on continue sans attendre", what, timeout)
        return False
    return True


def _portaudio_hold() -> Callable[[], None] | None:
    """Prévient le moteur audio qu'un flux du micro s'ouvre : il ne relira pas la liste des
    appareils (ce qui fermerait ce flux) tant qu'il est ouvert. Rend la fonction qui libère.
    Sans moteur audio chargé, rien à prévenir."""
    audio = sys.modules.get("wt_soundboard.audio")
    hold = getattr(audio, "portaudio_hold", None)
    release = getattr(audio, "portaudio_release", None)
    if hold is None or release is None:
        return None
    hold()
    return release


# ---------------------------------------------------------------- micro
_MIC_MISSING = "Il manque un morceau de l'appli pour le micro : retélécharge-la."
_MIC_OPEN = ("Impossible d'ouvrir ton micro. Vérifie qu'il est branché et que Windows "
             "autorise les applis à utiliser le micro.")
_MIC_LOST = "Le micro s'est arrêté tout seul (débranché ?). Rebranche-le puis recommence."
_MIC_STALL = 3.0  # secondes sans son reçu avant de considérer le micro perdu
_MIC_MAX_SECONDS = 600.0  # au-delà, l'enregistrement prendrait trop de mémoire


class MicRecorder:
    """Enregistre le micro. S'arrête tout seul au bout de ``max_seconds``.

    ``start()`` puis ``stop()`` -> ``(mono float32, fréquence)``. La fréquence rendue peut
    différer de celle demandée si le micro la refuse. Après un arrêt automatique
    (``recording`` repasse à False sans erreur), ``stop()`` rend l'enregistrement ; le
    micro est alors rendu à Windows tout seul, sans attendre ``stop()``.
    ``max_seconds`` est borné entre 0,1 s et 10 minutes.
    """

    _clock: Callable[[], float] = staticmethod(time.monotonic)
    _close_timeout: float = _CLOSE_TIMEOUT

    def __init__(self, device: int | None = None, samplerate: int = 44100,
                 max_seconds: float = 20.0):
        self.device = device
        self.max_seconds = _bounded(max_seconds, 20.0, 0.1, _MIC_MAX_SECONDS)
        rate = int(_bounded(samplerate, 44100.0, 0.0, 768000.0)) or 44100
        self.samplerate = rate  # fréquence réelle du dernier enregistrement
        self.error: str | None = None
        self._wanted_rate = rate
        self._ctl = threading.RLock()  # un seul start/stop/cancel à la fois
        self._lock = threading.Lock()  # protège tout ce que touche le callback
        self._chunks: list[np.ndarray] = []
        self._frames = 0
        self._max_frames = 0
        self._active = False
        self._started = False  # le flux a fini de démarrer : on peut surveiller s'il vit
        self._gen = 0  # change à chaque start/stop : les vieux callbacks sont ignorés
        self._stream: Any = None
        self._last_audio = 0.0
        self._meter = _Meter(lambda: self._clock())
        self._pa_release: Callable[[], None] | None = None  # voir _portaudio_hold

    # -- état
    @property
    def recording(self) -> bool:
        with self._lock:
            if not self._active:
                return False
            if not self._started:  # en cours de démarrage
                return True
            stream, gen = self._stream, self._gen
            stalled = self._clock() - self._last_audio > _MIC_STALL
        alive = True
        try:
            alive = bool(getattr(stream, "active", True))
        except Exception:
            alive = False
        if not alive or stalled:
            self._fail(gen, _MIC_LOST)
            return False
        return True

    @property
    def elapsed(self) -> float:
        """Secondes enregistrées (reste affiché après l'arrêt)."""
        with self._lock:
            return self._frames / self.samplerate if self.samplerate > 0 else 0.0

    @property
    def level(self) -> float:
        with self._lock:
            if not self._active:
                return 0.0
        return self._meter.value()

    # -- commandes
    def start(self) -> None:
        """Commence un enregistrement (ne fait rien si un enregistrement est en cours)."""
        with self._ctl:
            with self._lock:
                if self._active:
                    return
                self._gen += 1
                gen = self._gen
                self._chunks, self._frames = [], 0
                self.error = None
            self._close_stream()  # reste d'un arrêt automatique
            self._meter.reset()
            limit = _bounded(self.max_seconds, 20.0, 0.1, _MIC_MAX_SECONDS)
            try:
                import sounddevice as sd
            except (ImportError, OSError):
                self.error = _MIC_MISSING
                return
            if self._pa_release is None:
                self._pa_release = _portaudio_hold()
            try:
                stream, rate = self._open(sd, gen)
            except Exception:
                log.exception("Ouverture du micro impossible")
                self.error = _MIC_OPEN
                self._portaudio_release()
                return
            with self._lock:
                self.samplerate = rate
                self._max_frames = max(1, int(round(limit * rate)))
                self._stream = stream
                self._last_audio = self._clock()
                self._active, self._started = True, False
            try:
                stream.start()
            except Exception:
                log.exception("Démarrage du micro impossible")
                with self._lock:
                    self._active = False
                    self.error = _MIC_OPEN
                self._close_stream()
                return
            with self._lock:  # un micro sans fil peut mettre du temps à démarrer
                self._last_audio = self._clock()
                self._started = True

    def stop(self) -> tuple[np.ndarray, int]:
        """Arrête et rend ``(mono float32, fréquence)`` ; tableau vide si rien d'enregistré."""
        with self._ctl:
            with self._lock:
                self._active = False
                self._gen += 1
            self._close_stream()
            with self._lock:
                if self._chunks:
                    data = np.concatenate(self._chunks).astype(np.float32, copy=False)
                    self._chunks = [data]
                    return data.copy(), self.samplerate
                return np.zeros(0, dtype=np.float32), self.samplerate

    def cancel(self) -> None:
        """Arrête et jette ce qui a été enregistré."""
        with self._ctl:
            self.stop()
            with self._lock:
                self._chunks, self._frames = [], 0

    # -- interne
    def _open(self, sd: Any, gen: int) -> tuple[Any, int]:
        """Ouvre le flux ; si le micro refuse la fréquence demandée, prend la sienne."""
        stop_exc = getattr(sd, "CallbackStop", None)

        def callback(indata: Any, frames: int, time_info: Any, status: Any) -> None:
            try:
                full = self._on_audio(gen, indata)
                if full:  # durée maximum atteinte
                    self._release_later(gen)
            except Exception:
                log.exception("Erreur pendant l'enregistrement du micro")
                self._fail(gen, _MIC_LOST)
                full = True
            if full and stop_exc is not None:
                raise stop_exc

        def finished() -> None:
            self._fail(gen, _MIC_LOST)  # sans effet si l'arrêt est voulu (ou max atteint)

        def make(rate: int, channels: int) -> Any:
            return sd.InputStream(device=self.device, samplerate=rate, channels=channels,
                                  dtype="float32", callback=callback, finished_callback=finished)

        try:
            return make(self._wanted_rate, 1), self._wanted_rate
        except Exception as first:
            log.info("Le micro refuse %d Hz en mono (%s) : on essaie ses réglages à lui",
                     self._wanted_rate, first)
            info = sd.query_devices(self.device, "input")
            rate = int(info["default_samplerate"])
            channels = max(1, min(2, int(info["max_input_channels"])))
            last: Exception = first
            for r, c in ((rate, 1), (rate, channels)):
                if (r, c) == (self._wanted_rate, 1) or r <= 0:
                    continue
                try:
                    return make(r, c), r
                except Exception as exc:
                    last = exc
            raise last

    def _on_audio(self, gen: int, indata: Any) -> bool:
        """Range un bloc ; True quand la durée maximum est atteinte."""
        block = np.asarray(indata, dtype=np.float32)
        if block.size == 0:
            return False
        mono = block.reshape(len(block), -1).mean(axis=1) if block.ndim > 1 else block
        with self._lock:
            if gen != self._gen or not self._active:
                return False
            self._last_audio = self._clock()
            take = mono[:self._max_frames - self._frames].astype(np.float32, copy=True)
            if len(take):
                self._chunks.append(take)
                self._frames += len(take)
                self._meter.feed(float(np.max(np.abs(take))))
            if self._frames >= self._max_frames:
                self._active = False  # arrêt automatique, sans erreur
                return True
        return False

    def _fail(self, gen: int, message: str) -> None:
        with self._lock:
            if gen != self._gen or not self._active:
                return
            self._active = False
            self.error = message
        log.warning("Micro : %s", message)
        self._release_later(gen)

    def _release_later(self, gen: int) -> None:
        """Après un arrêt tout seul (durée maximum, micro perdu) : rend le micro à Windows.

        Fait par un autre fil, car on ne ferme pas un flux depuis son propre callback.
        """

        def release() -> None:
            with self._ctl:
                with self._lock:
                    if gen != self._gen or self._active:
                        return  # un start() ou un stop() s'en est déjà occupé
                self._close_stream()

        try:
            threading.Thread(target=release, daemon=True, name="wt-mic-release").start()
        except RuntimeError:  # plus de fil disponible : stop() ou start() fermera le flux
            log.warning("Impossible de rendre le micro tout de suite")

    def _close_stream(self) -> None:
        with self._lock:
            stream, self._stream = self._stream, None
        if stream is None:
            return

        def close() -> None:
            try:
                stream.stop()
            finally:
                stream.close()

        if _run_with_timeout(close, self._close_timeout, "fermeture du micro"):
            self._portaudio_release()
        # sinon le flux est peut-être encore ouvert : on ne libère pas (pas de relecture)

    def _portaudio_release(self) -> None:
        release, self._pa_release = self._pa_release, None
        if release is not None:
            try:
                release()
            except Exception:  # noqa: BLE001
                log.exception("Libération du micro")


# ---------------------------------------------------------------- son du PC
_LB_SUFFIX = " [Loopback]"
_LB_NOT_WINDOWS = "La capture du son du PC ne marche que sous Windows."
_LB_MISSING = "Il manque un morceau de l'appli pour écouter le son du PC : retélécharge-la."
_LB_NO_DEVICE = ("Aucune sortie audio à capturer. Vérifie qu'un casque ou des haut-parleurs "
                 "sont branchés.")
_LB_OPEN = ("Impossible de capturer le son du PC. Vérifie que ton casque ou tes haut-parleurs "
            "sont branchés, puis réessaie.")
_LB_LOST = ("La sortie audio a été débranchée ou a changé : la capture du son du PC s'est "
            "arrêtée. Relance-la.")
_LB_SLOW = "La capture du son du PC ne démarre pas. Réessaie dans un instant."
_LB_GAP = 0.5  # secondes sans paquet avant de compter du silence
_LB_BLOCK = 512  # trames par paquet (valeur des exemples de PyAudioWPatch)


def _platform() -> str:
    return sys.platform


def _import_pyaudio() -> Any:
    try:
        import pyaudiowpatch
    except Exception as exc:  # absent hors Windows ; DLL cassée possible
        raise RecorderError(_LB_MISSING) from exc
    return pyaudiowpatch


def _clean_name(name: object) -> str:
    text = str(name)
    return text[:-len(_LB_SUFFIX)].rstrip() if text.endswith(_LB_SUFFIX) else text


def _loopback_devices(p: Any) -> list[dict]:
    try:
        return list(p.get_loopback_device_info_generator())
    except OSError:  # pas de WASAPI sur ce PC
        return []


def _default_loopback(p: Any, loopbacks: list[dict]) -> dict | None:
    try:
        return p.get_default_wasapi_loopback()
    except (OSError, LookupError, ValueError, KeyError):
        return loopbacks[0] if loopbacks else None


def _downmix_weights(channels: int) -> np.ndarray:
    """Poids pour passer en mono (ordre Windows : avant G, avant D, centre, basses, arrières…)."""
    if channels == 1:
        return np.ones(1, dtype=np.float32)
    w = np.full(channels, 0.354, dtype=np.float32)
    w[:2] = 0.5
    if channels in (6, 8):
        w[2] = 0.707  # centre : là où sont souvent les voix
        w[3] = 0.0  # caisson de basses
    return w


class LoopbackCapture:
    """Garde en mémoire les dernières secondes de ce que joue le PC (tampon tournant).

    ``start()`` peut prendre une seconde (Windows liste les cartes son). Quand rien ne
    joue, Windows n'envoie rien : le tampon compte alors du silence d'après l'horloge.
    Si la sortie disparaît, ``running`` repasse à False et ``error`` dit pourquoi ; il
    suffit de rappeler ``start()`` : ce qui était déjà capturé est gardé, avec un blanc
    pour le temps où la capture était arrêtée.
    """

    _clock: Callable[[], float] = staticmethod(time.monotonic)
    _start_timeout: float = 8.0
    _stop_timeout: float = _CLOSE_TIMEOUT
    _poll: float = 0.25  # période de surveillance de la sortie

    @staticmethod
    def available() -> tuple[bool, str]:
        """(True, "") si la capture est possible ici, sinon (False, raison en français)."""
        if _platform() != "win32":
            return False, _LB_NOT_WINDOWS
        try:
            _import_pyaudio()
        except RecorderError as exc:
            return False, str(exc)
        return True, ""

    @staticmethod
    def devices() -> list[str]:
        """Noms des sorties capturables ; la sortie par défaut de Windows est en premier."""
        p = None
        try:
            p = _import_pyaudio().PyAudio()
            loopbacks = _loopback_devices(p)
            default = _default_loopback(p, loopbacks)
            ordered = ([default] if default else []) + loopbacks
            names: list[str] = []
            for info in ordered:
                name = _clean_name(info["name"])
                if name not in names:
                    names.append(name)
            return names
        except Exception:
            log.info("Liste des sorties capturables impossible", exc_info=True)
            return []
        finally:
            if p is not None:
                try:
                    p.terminate()
                except Exception:
                    pass

    def __init__(self, seconds: float = 15.0, device_name: str | None = None):
        self.seconds = _bounded(seconds, 15.0, 1.0, 120.0)
        self.device_name = device_name or None
        self.device = ""  # nom de la sortie réellement capturée
        self.samplerate = 48000
        self.channels = 2
        self.error: str | None = None
        self._ctl = threading.RLock()
        self._lock = threading.Lock()
        self._gen = 0
        self._running = False
        self._accept = False
        self._thread: threading.Thread | None = None
        self._stop_evt = threading.Event()
        self._buf = np.zeros(0, dtype=np.float32)
        self._pos = 0  # prochaine case à écrire
        self._filled = 0
        self._t_last = 0.0  # heure de la fin du dernier paquet reçu
        self._meter = _Meter(lambda: self._clock())

    # -- état
    @property
    def running(self) -> bool:
        with self._lock:
            return self._running

    @property
    def level(self) -> float:
        with self._lock:
            if not self._running:
                return 0.0
        return self._meter.value()

    # -- commandes
    def start(self) -> None:
        """Lance la capture (ne fait rien si elle tourne déjà)."""
        with self._ctl:
            if self.running:
                return
            self._join()
            with self._lock:
                self._gen += 1
                gen = self._gen
                self.error = None
            self._meter.reset()
            ready, stop = threading.Event(), threading.Event()
            self._stop_evt = stop
            self._thread = threading.Thread(target=self._run, args=(gen, ready, stop),
                                            daemon=True, name="wt-loopback")
            self._thread.start()
            if not ready.wait(self._start_timeout):
                log.warning("La capture du son du PC ne répond pas")
                stop.set()
                with self._lock:
                    self._gen += 1  # ce que fera ce fil en retard sera ignoré
                    self._running = self._accept = False
                    self.error = _LB_SLOW

    def stop(self) -> None:
        """Arrête la capture ; le contenu du tampon reste lisible avec ``snapshot``."""
        with self._ctl:
            self._join()

    def snapshot(self, last_seconds: float | None = None) -> tuple[np.ndarray, int]:
        """Copie mono des dernières secondes (tout le tampon si ``None``) et sa fréquence.

        Rend moins que demandé si la capture vient de démarrer ; vide si elle n'a jamais tourné.
        Une durée illisible vaut ``None`` ; une durée trop grande est ramenée au tampon.
        """
        with self._lock:
            rate = self.samplerate
            cap = len(self._buf)
            silence = self._pending_silence(self._clock()) if self._running else 0
            want = cap
            if last_seconds is not None and cap:
                whole = cap / rate
                want = min(cap, int(round(_bounded(last_seconds, whole, 0.0, whole) * rate)))
            tail = min(silence, want)
            keep = min(self._filled, want - tail, cap - tail)
            out = np.zeros(keep + tail, dtype=np.float32)
            if keep:  # deux tranches (la copie case par case bloquerait trop longtemps le son)
                first = (self._pos - keep) % cap
                k = min(keep, cap - first)
                out[:k] = self._buf[first:first + k]
                out[k:keep] = self._buf[:keep - k]
        peak = float(np.max(np.abs(out))) if out.size else 0.0
        if peak > 1.0:  # le passage en mono de 6 ou 8 canaux peut dépasser
            out /= peak
        return out, rate

    # -- interne (tampon)
    def _pending_silence(self, now: float) -> int:
        """Trames de silence à compter depuis le dernier paquet (0 si c'est récent)."""
        gap = now - self._t_last
        return int(gap * self.samplerate) if gap > _LB_GAP else 0

    def _write(self, mono: np.ndarray) -> None:
        cap = len(self._buf)
        if cap == 0 or len(mono) == 0:
            return
        mono = mono[-cap:]
        n = len(mono)
        first = min(n, cap - self._pos)
        self._buf[self._pos:self._pos + first] = mono[:first]
        self._buf[:n - first] = mono[first:]
        self._pos = (self._pos + n) % cap
        self._filled = min(cap, self._filled + n)

    def _write_silence(self, frames: int) -> None:
        self._write(np.zeros(min(frames, len(self._buf)), dtype=np.float32))

    def _on_packet(self, gen: int, in_data: Any, channels: int, weights: np.ndarray) -> None:
        if not in_data:
            return
        raw = np.frombuffer(in_data, dtype=np.int16, count=len(in_data) // 2)
        n = len(raw) // channels
        if n == 0:
            return
        block = raw[:n * channels].reshape(n, channels)
        mono = (block.astype(np.float32) @ weights) / np.float32(32768.0)
        now = self._clock()
        with self._lock:
            if gen != self._gen or not self._accept:
                return
            gap = now - self._t_last - n / self.samplerate
            if gap > _LB_GAP:  # rien ne jouait : Windows n'a rien envoyé pendant ce temps
                self._write_silence(int(gap * self.samplerate))
            self._write(mono)
            self._t_last = now
        self._meter.feed(float(np.max(np.abs(mono))))

    # -- interne (fil de capture : lui seul touche à PyAudio)
    def _join(self) -> None:
        thread, self._thread = self._thread, None
        if thread is None:
            return
        self._stop_evt.set()
        thread.join(self._stop_timeout)
        if thread.is_alive():
            log.warning("La capture du son du PC ne s'arrête pas : on continue sans attendre")
            with self._lock:
                self._gen += 1
                self._running = self._accept = False

    def _set_error(self, gen: int, message: str) -> None:
        with self._lock:
            if gen != self._gen or self.error is not None:
                return
            self.error = message
        log.warning("Son du PC : %s", message)

    def _pick_device(self, p: Any) -> dict:
        loopbacks = _loopback_devices(p)
        if not loopbacks:
            raise RecorderError(_LB_NO_DEVICE)
        if self.device_name:
            wanted = _clean_name(self.device_name).casefold()
            for exact in (True, False):
                for info in loopbacks:
                    name = _clean_name(info["name"]).casefold()
                    if not name:
                        continue
                    if name == wanted or (not exact and (wanted in name or name in wanted)):
                        return info
            log.warning("Sortie « %s » introuvable : capture de la sortie par défaut",
                        self.device_name)
        info = _default_loopback(p, loopbacks)
        if info is None:
            raise RecorderError(_LB_NO_DEVICE)
        return info

    def _run(self, gen: int, ready: threading.Event, stop: threading.Event) -> None:
        p: Any = None
        stream: Any = None
        opened = False
        try:
            try:
                pa = _import_pyaudio()
            except RecorderError:
                if _platform() != "win32":  # même raison que available()
                    raise RecorderError(_LB_NOT_WINDOWS) from None
                raise
            p = pa.PyAudio()
            info = self._pick_device(p)
            rate = int(info["defaultSampleRate"])
            channels = int(info["maxInputChannels"])
            if rate <= 0 or channels <= 0:
                raise RecorderError(_LB_OPEN)
            weights = _downmix_weights(channels)
            with self._lock:
                if gen != self._gen:
                    return
                size = int(round(_bounded(self.seconds, 15.0, 1.0, 120.0) * rate))
                now = self._clock()
                gap = int(max(0.0, now - self._t_last) * rate)
                if rate == self.samplerate and size == len(self._buf) and self._filled and gap < size:
                    # relance : on garde ce qui était capturé, avec un blanc pour la coupure
                    self._write_silence(gap)
                else:
                    self._buf = np.zeros(size, dtype=np.float32)
                    self._pos = self._filled = 0
                self.samplerate, self.channels = rate, channels
                self.device = _clean_name(info["name"])
                self._t_last = now
                self._accept = True
            go_on, abort = pa.paContinue, pa.paAbort

            def callback(in_data: Any, frame_count: int, time_info: Any, status: Any) -> tuple:
                try:
                    self._on_packet(gen, in_data, channels, weights)
                except Exception:  # jamais d'exception dans le fil audio
                    log.exception("Erreur pendant la capture du son du PC")
                    self._set_error(gen, _LB_LOST)
                    return None, abort
                return None, go_on

            stream = p.open(format=pa.paInt16, channels=channels, rate=rate, input=True,
                            input_device_index=info["index"], frames_per_buffer=_LB_BLOCK,
                            stream_callback=callback)
            opened = True
            with self._lock:
                if gen == self._gen:
                    self._running = True
            ready.set()
            while not stop.wait(self._poll):
                if not stream.is_active():
                    raise RecorderError(_LB_LOST)
        except RecorderError as exc:
            self._set_error(gen, str(exc))
        except Exception:
            log.exception("Capture du son du PC interrompue")
            self._set_error(gen, _LB_LOST if opened else _LB_OPEN)
        finally:
            with self._lock:
                if gen == self._gen:
                    if self._accept:  # le silence jusqu'à maintenant fait partie du tampon
                        self._write_silence(self._pending_silence(self._clock()))
                        self._t_last = self._clock()
                    self._running = self._accept = False
            for what, obj, names in (("flux", stream, ("stop_stream", "close")),
                                     ("PyAudio", p, ("terminate",))):
                for name in names:
                    if obj is None:
                        continue
                    try:
                        getattr(obj, name)()
                    except Exception:
                        log.info("Fermeture (%s.%s) impossible", what, name, exc_info=True)
            ready.set()
