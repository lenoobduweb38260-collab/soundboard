"""Audio : mixage vers le câble virtuel (micro), retour casque, écoute d'un son, vumètres.

Dans le faux micro passent : les sons de la soundboard, ta voix (avec l'effet radio si tu
l'as choisi) et, si tu le veux, la musique d'une application. Le casque ne reçoit que les sons.

La bibliothèque de sons vit dans ``library.py`` ; elle reste importable d'ici
(``from wt_soundboard.audio import SoundLibrary``) pour compatibilité.
"""

from __future__ import annotations

import collections
import logging
import math
import re
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable

import numpy as np

from wt_soundboard import appaudio, livefx  # légers : scipy et Windows ne sont chargés qu'à l'usage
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
SOFT_KNEE = 0.9  # quand le mélange dépasse 1 : les crêtes sont arrondies à partir d'ici
MUSIC_DUCK_GAIN = 0.25  # musique pendant un son ou pendant que tu parles : environ -12 dB
MUSIC_DUCK_DB = (-30.0, -3.0)  # bornes du réglage « de combien » (config music_duck_db)
MUSIC_DUCK_ATTACK = 0.08  # secondes pour baisser la musique
MUSIC_DUCK_RELEASE = 0.4  # secondes pour la remonter
# « Tu parles » : UN seul détecteur, dans le mixeur du faux micro, pour le voyant de la page
# Ma voix ET la baisse de la musique ; l'effet radio ouvre sa porte au même seuil.
# Le niveau moyen (RMS) du vrai micro passe le seuil pendant VOICE_ATTACK de suite (un clic de
# clavier ou le souffle du micro ne suffisent pas), puis on reste « en train de parler »
# VOICE_HOLD après le dernier bout de voix (le même maintien que la porte de l'effet radio : pas
# de pompage entre les mots). Pendant le maintien, 6 dB de moins suffisent à tenir, mais
# seulement VOICE_KEEP_MAX après la dernière fois au-dessus du seuil : un micro qui souffle
# juste sous le seuil ne garde pas la musique baissée pour toujours.
VOICE_ATTACK = 0.03
VOICE_HOLD = livefx.GATE_HOLD
VOICE_KEEP = 0.5  # seuil × 0,5 (-6 dB) pour prolonger le maintien
VOICE_KEEP_MAX = 0.8  # secondes au plus de prolongation par une voix faible (avec VOICE_HOLD : 1,5 s)
# Seuil automatique : le bruit de fond du micro (le plus bas des niveaux moyens sur 50 ms, sur
# les ~3 dernières secondes) + VOICE_MARGIN_DB. Il ne descend jamais sous VOICE_AUTO_MIN_DB et ne
# monte jamais au-dessus de radio_threshold_db (-40 dB) : un micro réglé un peu bas compte
# quand même comme « tu parles », un ventilateur fort ne compte jamais. Tant que le bruit de
# fond n'est pas connu (micro qui ne rend que des zéros), on garde radio_threshold_db.
VOICE_MARGIN_DB = 10.0
VOICE_AUTO_MIN_DB = -55.0
NOISE_SEGMENT = 0.05  # secondes par mesure
NOISE_WINDOW = 1.0  # secondes par fenêtre (on garde le plus bas de chaque fenêtre)
NOISE_WINDOWS = 3  # fenêtres gardées : le seuil suit un bruit qui monte en ~3 s
NOISE_SILENT = 1e-9  # puissance (-90 dB) : en dessous, des zéros (micro muet), pas du bruit
MUSIC_FADE = 0.05  # secondes pour que le volume de la musique passe de 0 à 1 (pas de clic)
LIVE_SETTLE = 0.15  # attente maximale d'un fondu fait par le rappel audio
CALLBACK_STALL = 2.0  # flux « actif » mais sans rappel depuis ce temps : il ne tourne plus
CALLBACK_FAILS = 50  # rappels de suite en erreur (silence) : la sortie est comptée en panne
STOP_FADE = 0.005  # secondes de fondu quand un son est coupé (sinon un clic dans le micro)
MIC_MAX_LATENCY = 0.07  # retard maximal de ta voix dans l'appli : au-delà, le plus vieux est jeté
MIC_FADE = 64  # échantillons de fondu quand un bout de voix est jeté ou manque (pas de clic)
CAPTURE_MIN, CAPTURE_MAX = 0.2, 30.0  # secondes pour « M'écouter »

RADIO_PROBLEM = ("L'effet radio a eu un problème : il est coupé, ta voix passe normalement. "
                 "Éteins puis rallume l'effet radio pour réessayer.")
MUSIC_PROBLEM = ("La musique de fond a eu un problème : elle est coupée, ta voix passe "
                 "normalement. Éteins puis rallume la musique pour réessayer.")


class LiveError(RuntimeError):
    """Problème du direct (micro, effet radio, musique) ; message en français, affichable tel quel."""


# ---------------------------------------------------------------- utilitaires
def beep(rate: int = 48000, channels: int = 2, freq: float = 880.0, dur: float = 0.35) -> np.ndarray:
    t = np.arange(int(rate * dur)) / rate
    env = np.minimum(1.0, np.minimum(t / 0.01, (dur - t) / 0.05))
    tone = 0.4 * np.sin(2 * np.pi * freq * t) * env
    return fit_channels(tone.astype(np.float32), channels)


def voice_auto_level(floor_power: float | None, top: float) -> float:
    """Seuil « tu parles » (RMS, 0..1) d'après la puissance du bruit de fond du micro :
    bruit + ``VOICE_MARGIN_DB``, au moins ``VOICE_AUTO_MIN_DB``, jamais plus que ``top``."""
    if floor_power is None or not floor_power >= 0.0:
        return top
    auto = max(10.0 ** (VOICE_AUTO_MIN_DB / 20.0),
               math.sqrt(floor_power) * 10.0 ** (VOICE_MARGIN_DB / 20.0))
    return min(top, auto)


def noise_floor(voice: np.ndarray, rate: int) -> float | None:
    """Puissance du bruit de fond d'un enregistrement du micro (le plus bas des niveaux moyens
    sur 50 ms, zéros exclus), ou None s'il n'y a que des zéros."""
    seg = max(1, int(NOISE_SEGMENT * rate))
    count = len(voice) // seg
    if count <= 0:
        return None
    x = np.asarray(voice[:count * seg], dtype=np.float64).reshape(count, seg)
    power = np.einsum("ij,ij->i", x, x) / seg
    power = power[np.isfinite(power) & (power >= NOISE_SILENT)]
    return float(power.min()) if len(power) else None


# ---------------------------------------------------------------- PortAudio partagé
# PortAudio lit la liste des appareils une seule fois. Pour voir un appareil branché après le
# lancement, il faut le fermer puis le rouvrir (``refresh_devices``) : cela couperait tout flux
# encore ouvert. Les flux ouverts hors d'AudioEngine (enregistreur, « M'écouter » sans faux
# micro) se déclarent donc avec ``portaudio_hold`` / ``portaudio_release``.
_PA_LOCK = threading.RLock()
_pa_users = 0


def portaudio_hold() -> None:
    """Un flux PortAudio va s'ouvrir hors d'AudioEngine : pas de relecture tant qu'il vit."""
    global _pa_users
    with _PA_LOCK:
        _pa_users += 1


def portaudio_release() -> None:
    global _pa_users
    with _PA_LOCK:
        _pa_users = max(0, _pa_users - 1)


def refresh_devices() -> bool:
    """Relit la liste des appareils (un casque, un micro ou VB-Cable branché après le lancement
    de l'appli devient visible). Ne fait rien si un autre flux est ouvert. Vrai si relue."""
    if sd is None:
        return False
    terminate = getattr(sd, "_terminate", None)
    initialize = getattr(sd, "_initialize", None)
    if terminate is None or initialize is None:
        return False
    with _PA_LOCK:
        if _pa_users:
            log.info("Liste des appareils non relue : un enregistrement est en cours")
            return False
        try:
            terminate()
        except Exception:
            # PortAudio déjà arrêté (une relecture d'avant n'a pas pu le relancer) : on le
            # relance quand même, sinon plus aucun son jusqu'à la fermeture de l'appli.
            if getattr(sd, "_initialized", 1) > 0:
                log.exception("Relecture des appareils audio impossible")
                return False
        for attempt in range(3):  # sans PortAudio, plus aucun son : on insiste
            try:
                initialize()
                return True
            except Exception:
                log.exception("PortAudio ne redémarre pas (essai %d)", attempt + 1)
                time.sleep(0.2)
    return False


def device_signature() -> tuple | None:
    """Les appareils de son que Windows voit EN CE MOMENT (noms des sorties, puis des entrées),
    lus sans PortAudio : sa liste à lui ne bouge qu'à la relecture (``refresh_devices``), qui
    couperait le son. Sert à voir qu'un casque, un micro ou VB-Cable vient d'être branché ou
    retiré. Peu coûteux (quelques appels à Windows). None hors de Windows ou si ça ne se lit pas.
    """
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class _Caps(ctypes.Structure):  # début commun de WAVEOUTCAPSW et WAVEINCAPSW
            _fields_ = [("wMid", wintypes.WORD), ("wPid", wintypes.WORD),
                        ("vDriverVersion", wintypes.UINT), ("szPname", ctypes.c_wchar * 32),
                        ("rest", ctypes.c_byte * 16)]

        winmm = ctypes.windll.winmm
        names: list[tuple[str, ...]] = []
        for count, caps in ((winmm.waveOutGetNumDevs, winmm.waveOutGetDevCapsW),
                            (winmm.waveInGetNumDevs, winmm.waveInGetDevCapsW)):
            found = []
            for i in range(min(int(count()), 64)):
                info = _Caps()
                if caps(i, ctypes.byref(info), ctypes.sizeof(info)) == 0:
                    found.append(info.szPname)
                else:
                    found.append("?")
            names.append(tuple(found))
        return tuple(names)
    except Exception:  # noqa: BLE001 - jamais une raison de gêner le son
        return None


def full_name(name: str, devices: list[dict] | None = None) -> str:
    """Nom entier d'un appareil, pour l'afficher : MME coupe les noms à 31 caractères
    (« Speakers (VB-Audio Virtual Cabl »), les autres façons de parler à Windows non. Ne
    change rien d'autre (le nom enregistré dans les réglages reste celui de MME)."""
    name = str(name or "").strip()
    if len(name) < 31:
        return name
    if devices is None:
        try:
            devices = describe_devices()
        except Exception:
            return name
    best = name
    for dev in devices or ():
        other = str(dev.get("name", "")).strip()
        if len(other) > len(best) and other.startswith(name):
            best = other
    return best


def device_label(index: int) -> str:
    with _PA_LOCK:  # jamais pendant une relecture de la liste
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
        with _PA_LOCK:  # jamais pendant une relecture de la liste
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
    with _PA_LOCK:
        devices = sd.query_devices()
        labels = {i: device_label(i) for i, info in enumerate(devices) if info[key] > 0}
    for i, info in enumerate(devices):
        if info[key] > 0 and labels.get(i) == label:
            return i
    name = label.rsplit(" [", 1)[0].lower()  # le libellé a pu changer d'API
    for i, info in enumerate(devices):
        if info[key] > 0 and info["name"].lower() == name:
            return i
    for i, info in enumerate(devices):
        if info[key] > 0 and name in info["name"].lower():
            return i
    # Sans point final : l'interface l'écrit après « Le son ne marche pas : ».
    raise ValueError(f"« {label.rsplit(' [', 1)[0].strip()} » est introuvable (débranché ?) : "
                     f"rebranche-le, ou choisis « Automatique » dans Réglages")


_CABLE_IN = re.compile(r"\bcable\b.*\bin(put)?\b")  # « CABLE In 16ch », « CABLE-A Input »…


def is_virtual_cable(name: str) -> bool:
    """Côté « micro » du câble virtuel (à ne jamais prendre comme vrai micro)."""
    n = name.lower()
    return ("cable" in n and "output" in n) or "voicemeeter out" in n or "vb-audio" in n


def is_virtual_cable_input(name: str) -> bool:
    """Côté « haut-parleur » du câble virtuel (là où on envoie les sons)."""
    n = name.lower()
    if "cable input" in n:
        return True
    # Les pilotes récents de VB-Cable appellent parfois la sortie « Speakers (VB-Audio Virtual
    # Cable) » ou « CABLE In 16 Ch » (vu sur une vraie machine Windows) : on les reconnaît aussi.
    return "output" not in n and ("vb-audio virtual" in n or bool(_CABLE_IN.search(n)))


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
        self.feed_peak(float(np.abs(block).max()) if block.size else 0.0, now)

    def feed_peak(self, peak: float, now: float | None = None) -> None:
        """Comme ``feed``, quand la crête du bloc est déjà connue."""
        now = time.monotonic() if now is None else now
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


def soft_clip(out: np.ndarray, knee: float = SOFT_KNEE) -> float:
    """Arrondit SUR PLACE les crêtes au-dessus de ``knee`` ; renvoie la crête finale (≤ 1).

    Tout ce qui est sous ``knee`` sort intact, au bit près. Aucun retard. La courbe et sa
    pente sont continues : pas de cassure nette. Le mixeur ne l'appelle que pour un mélange
    qui dépasse la pleine échelle (voir ``OutputMixer._finish``).
    """
    if not out.size:
        return 0.0
    peak = max(float(out.max()), -float(out.min()))
    if peak <= knee:
        return peak
    if not math.isfinite(peak):  # NaN ou infini venu d'une source : jamais dans le micro
        np.nan_to_num(out, copy=False, nan=0.0, posinf=4.0, neginf=-4.0)
        peak = max(float(out.max()), -float(out.min()))
        if peak <= knee:
            return peak
    room = 1.0 - knee
    mag = np.abs(out)
    over = mag > knee
    with np.errstate(over="ignore"):  # une valeur énorme donne tanh(infini) = 1 : c'est voulu
        shaped = knee + room * np.tanh((mag[over] - knee) / room)
    out[over] = np.copysign(shaped, out[over])
    return min(1.0, float(shaped.max()))


def _slew(current: float, target: float, step: float) -> float:
    """Rapproche ``current`` de ``target`` d'au plus ``step``."""
    if current < target:
        return min(target, current + step)
    return max(target, current - step)


# MME accepte toutes les fréquences : c'est le plus tolérant sous Windows
_API_PREFERENCE = ["MME", "Windows DirectSound", "Windows WASAPI"]
_NOT_A_MIC = ("mapper", "mappeur", "principal", "primary", "stereo mix", "mixage st",
              "what u hear", "loopback")


def describe_devices() -> list[dict]:
    out = []
    with _PA_LOCK:  # jamais pendant une relecture de la liste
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
    # d'abord la sortie normale du câble, en dernier la variante 16 canaux
    cands.sort(key=lambda d: ("cable input" not in d["name"].lower(), "16" in d["name"],
                              _api_rank(d)))
    return cands[0]["index"] if cands else None


def _real_default_input(devices: list[dict]) -> int | None:
    """Le micro par défaut de Windows (WASAPI donne le vrai nom, MME dit « Mappeur »)."""
    try:
        with _PA_LOCK:  # jamais pendant une relecture de la liste
            for api in sd.query_hostapis():
                if api["name"] == "Windows WASAPI" and api.get("default_input_device", -1) >= 0:
                    idx = api["default_input_device"]
                    return idx if 0 <= idx < len(devices) else None
            default = sd.default.device[0]
    except Exception:
        return None
    return default if default is not None and 0 <= default < len(devices) else None


def _real_default_output(devices: list[dict]) -> int | None:
    """La sortie par défaut de Windows sous son vrai nom (pas « Mappeur de sons »)."""
    try:
        with _PA_LOCK:  # jamais pendant une relecture de la liste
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
# micro ou casque qui ne s'ouvre pas : le faux micro marche quand même (les sons partent)
MIC_BLOCKED_TEXT = ("Ton micro ne s'ouvre pas : les sons partent, mais pas ta voix. Vérifie qu'il "
                    "est branché. Sinon Windows le bloque : Paramètres, Confidentialité et "
                    "sécurité, Microphone, puis active l'accès pour les applications de bureau. "
                    "Clique ensuite sur « Relancer le son ».")
MONITOR_MISSING_TEXT = ("Ton casque ne s'ouvre pas : tes coéquipiers entendent les sons, mais pas "
                        "toi. Rebranche-le, puis clique sur « Relancer le son ».")
# La sortie par défaut de Windows est le faux micro : le son du jeu part chez les coéquipiers.
DEFAULT_IS_CABLE_TEXT = ("Windows envoie le son de ton PC dans le faux micro : tes coéquipiers "
                         "entendent ton jeu, et toi tu n'entends rien. Dans les paramètres du son "
                         "de Windows, choisis ton casque comme sortie, puis clique sur « Relancer "
                         "le son ».")
# Le faux micro lui-même refuse de démarrer (erreur du pilote). Sans point final : l'interface
# l'écrit après « Le son ne marche pas : ».
CABLE_BLOCKED_TEXT = ("le faux micro ne s'ouvre pas. Clique sur « Relancer le son ». Si ça "
                      "continue, redémarre le PC")


class MicSource:
    """Capture le vrai micro et le met à disposition du mixeur (tampon circulaire)."""

    # Valeurs par défaut au niveau de la classe : les essais fabriquent des MicSource sans
    # passer par __init__.
    last_callback = 0.0  # heure (time.monotonic) du dernier bloc reçu ; 0 = aucun encore
    callback_errors = 0
    dropped = 0  # morceaux de voix jetés (tampon trop plein : le micro va plus vite)
    underruns = 0  # lectures incomplètes (tampon vide : le micro va moins vite)
    _xfade: np.ndarray | None = None  # début du morceau jeté : fondu vers la suite
    _fade_in = False  # le tampon s'est vidé : la voix suivante revient en fondu

    def __init__(self, device: int | None, target_rate: int, max_latency: float = MIC_MAX_LATENCY,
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
        # Une exception ici arrêterait le flux du micro pour de bon (sounddevice l'abandonne) :
        # on la note et on continue.
        self.last_callback = time.monotonic()
        try:
            self.push(indata[:, 0].copy())
        except Exception:
            self.callback_errors += 1
            if self.callback_errors == 1:
                log.exception("Erreur dans le rappel du micro")

    def stopped(self, now: float | None = None) -> bool:
        """Le flux du micro ne donne plus rien : arrêté, ou plus aucun bloc depuis un moment.

        On compte les blocs reçus, pas le son : un micro muet n'est pas en panne. Un flux qui
        n'a encore jamais rien donné n'est pas compté (il peut mettre du temps à démarrer).
        """
        stream = self.stream
        if stream is None:
            return False
        if not _stream_alive(stream):
            return True
        last = self.last_callback
        now = time.monotonic() if now is None else now
        return last > 0.0 and now - last > CALLBACK_STALL

    def push(self, mono: np.ndarray) -> None:
        if self.rate != self.target_rate and len(mono):
            ratio = self.target_rate / self.rate
            n_out = int(len(mono) * ratio + self._phase)
            self._phase = len(mono) * ratio + self._phase - n_out
            if n_out <= 0:
                return
            mono = np.interp(np.linspace(0, len(mono) - 1, n_out),
                             np.arange(len(mono)), mono).astype(np.float32)
        # Un micro qui donne de gros blocs (réglage « high ») garde au moins deux blocs : sinon
        # un bout de voix serait jeté à chaque bloc (voix hachée).
        limit = max(self.max_frames, 2 * len(mono))
        with self._lock:
            self._chunks.append(mono.astype(np.float32, copy=False))
            self._count += len(mono)
            while self._count > limit and len(self._chunks) > 1:
                old = self._chunks.popleft()
                self._count -= len(old)
                self.dropped += 1
                if self._xfade is None:  # la suite naturelle de ce qui a déjà été lu
                    self._xfade = old[:MIC_FADE].copy()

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
            if pos and (self._fade_in or self._xfade is not None):
                n = min(pos, MIC_FADE)
                ramp = np.arange(1, n + 1, dtype=np.float32) / np.float32(n)
                if self._fade_in:  # après un trou : la voix revient en douceur
                    out[:n] *= ramp
                else:  # après un bout jeté : fondu enchaîné, pas de saut
                    old = self._xfade
                    m = min(n, len(old))
                    out[:m] = old[:m] * (1.0 - ramp[:m]) + out[:m] * ramp[:m]
                self._fade_in, self._xfade = False, None
            if pos < frames:  # plus rien dans le tampon : la voix s'éteint en douceur
                if pos:
                    n = min(pos, MIC_FADE)
                    out[pos - n:pos] *= np.arange(n, 0, -1, dtype=np.float32) / np.float32(n + 1)
                    self.underruns += 1
                self._fade_in, self._xfade = True, None
        return out


# ---------------------------------------------------------------- mixeur
class OutputMixer:
    """Flux de sortie qui mixe les sons en cours (+ éventuellement le micro).

    Sur le faux micro seulement, ``AudioEngine`` peut poser ``radio`` (effet sur la voix du
    micro, pas sur les sons ni la musique) et ``music`` (son d'une application, à ``music_volume``,
    baissé pendant un son si ``music_duck``). Ces deux-là ne peuvent pas arrêter le flux : une
    erreur les débranche et se note dans ``problems``. La sortie finit par ``soft_clip``.
    """

    _closed = False  # close() appelé : plus aucun son accepté
    last_callback = 0.0  # heure du dernier rappel audio ; 0 = aucun encore
    callback_failures = 0  # rappels de suite qui ont levé une erreur (silence joué)

    def __init__(self, device: int | None, volume: float = 1.0, mic: MicSource | None = None,
                 mic_volume: float = 1.0, latency: str = "low", samplerate: int | None = None,
                 channels: int | None = None, open_stream: bool = True):
        self.volume = volume
        self.mic = mic
        self.mic_volume = mic_volume
        # [données, position, volume, heure limite, fondu ([reste, durée] si coupé), étiquette]
        self._voices: list[list] = []
        self._lock = threading.Lock()
        self.clock = time.monotonic  # remplaçable dans les tests
        self._callback_error = ""
        self.out_meter = _Meter()  # ce qui sort (sons + micro + musique)
        self.mic_meter = _Meter()  # le vrai micro seul (avant l'effet radio)
        self.music_meter = _Meter()  # la musique telle qu'elle part dans le micro
        # --- direct : effet radio sur la voix, musique de fond (posés par AudioEngine) ---
        self.radio: Any = None  # livefx.RadioVoice ou None ; lu une fois par bloc
        self._radio_live: Any = None  # celui que le rappel audio a utilisé au bloc d'avant
        self.music: Any = None  # appaudio.AppAudioSource ou None ; seulement sur le faux micro
        self.music_volume = 0.25
        self.music_duck = True  # baisser pendant un son de soundboard
        self.music_duck_voice = True  # baisser pendant que tu parles (voix du vrai micro)
        self.music_duck_gain = MUSIC_DUCK_GAIN  # volume gardé pendant la baisse (0,25 = -12 dB)
        self.voice_threshold = 0.01  # niveau (RMS) du micro à partir duquel « tu parles » (-40 dB)
        self._voice_run = 0.0  # secondes de suite au-dessus du seuil
        self._voice_hold = 0.0  # secondes de maintien restantes (> 0 : tu parles)
        self._voice_quiet = 0.0  # secondes depuis le dernier bloc au-dessus du seuil
        # bruit de fond du micro (seuil automatique, voir VOICE_MARGIN_DB)
        self._nz_energy = 0.0  # somme des puissances du morceau de 50 ms en cours
        self._nz_frames = 0
        self._nz_min = math.inf  # plus basse puissance de la fenêtre en cours
        self._nz_time = 0.0  # secondes dans la fenêtre en cours
        self._nz_mins: collections.deque = collections.deque(maxlen=NOISE_WINDOWS)
        self._nz_floor: float | None = None  # puissance du bruit de fond, None = pas connue
        # (effet, seuil en dB) déjà donnés à l'effet. On garde l'effet lui-même, pas son id() :
        # un effet coupé puis rallumé est souvent rangé à la même adresse que l'ancien.
        self._radio_th_sent: tuple | None = None
        self.music_on = True  # False : la musique descend à zéro (avant de la débrancher)
        self._music_gain = 0.0  # volume réellement appliqué (rejoint music_volume en douceur)
        self._duck = 1.0  # baisse pendant un son (1 = aucune)
        self._ramps: dict[int, np.ndarray] = {}
        self._rounding = False  # l'étage final arrondit en ce moment (voir _finish)
        self.tap: collections.deque | None = None  # copie de la voix après effet (capture_mic)
        # appelé avec (bloc, fréquence) à chaque bloc qui sort : copie pour la capture du son
        # du PC, qui retire ensuite les sons de l'appli de ce qu'elle garde (F6)
        self.out_tap: Callable[[np.ndarray, int], None] | None = None
        self.problems: collections.deque = collections.deque(maxlen=8)  # (quoi, exception)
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
        self._closed = True  # un son lancé pendant la fermeture ne part pas (play rend 0)
        if self.stream is not None:
            self.stream.stop()
            self.stream.close()
            self.stream = None

    @property
    def alive(self) -> bool:
        """Faux si le flux s'est arrêté tout seul (appareil débranché, erreur du pilote) ou s'il
        a été fermé. Un mixeur sans flux (essais) est toujours vivant."""
        if self._closed:
            return False
        stream = self.stream
        return stream is None or _stream_alive(stream)

    def stalled(self, now: float | None = None) -> bool:
        """Flux « actif » qui ne tourne plus : plus aucun rappel depuis ``CALLBACK_STALL``
        (appareil retiré avec MME), ou rappels qui échouent tous (silence)."""
        if self.stream is None or self._closed:
            return False
        if self.callback_failures >= CALLBACK_FAILS:
            return True
        last = self.last_callback
        now = time.monotonic() if now is None else now
        return last > 0.0 and now - last > CALLBACK_STALL

    @property
    def busy(self) -> bool:
        """Un son est en cours. Un son que le flux ne joue plus ne compte pas : il est jeté.
        Un son coupé (en train de finir en fondu) ne compte pas non plus."""
        alive = self.alive
        with self._lock:
            if not alive:
                self._voices = []
            elif self._voices:
                now = self.clock()
                self._voices = [v for v in self._voices if now < v[3]]
            return any(len(v) < 5 or v[4] is None for v in self._voices)

    def play(self, data: np.ndarray, volume: float = 1.0, tag: Any = None) -> float:
        """Ajoute un son au mixage. Renvoie sa durée (0 si le flux ne tourne plus).

        ``tag`` (l'id d'un bouton…) permet de couper ce son seul (``stop_tag``)."""
        if (data.ndim != 2 or data.shape[1] not in (1, self.channels) or not len(data)
                or not self.alive):
            return 0.0
        duration = len(data) / self.samplerate
        with self._lock:
            self._voices.append([data, 0, volume, self.clock() + duration + VOICE_GRACE, None,
                                 tag])
        return duration

    @property
    def level(self) -> float:
        """Crête récente de la sortie (0..1)."""
        return self.out_meter.value()

    def stop_all(self) -> None:
        """Coupe tous les sons. Si le flux tourne, ils finissent par un fondu de quelques
        millisecondes (``STOP_FADE``) : couper net fait un clic dans le micro des coéquipiers."""
        self._fade_out(lambda voice: True)

    def stop_tag(self, tag: Any) -> bool:
        """Coupe seulement les sons lancés avec cette étiquette (même fondu que ``stop_all``) ;
        les autres continuent. Vrai si un son en cours a été coupé."""
        if tag is None:
            return False
        return self._fade_out(lambda voice: len(voice) > 5 and voice[5] == tag)

    def _fade_out(self, chosen: Callable[[list], bool]) -> bool:
        """Coupe les sons choisis : en fondu si le flux tourne, tout de suite sinon."""
        with self._lock:
            hit = [v for v in self._voices if chosen(v) and (len(v) < 5 or v[4] is None)]
            if not self._callback_runs():
                self._voices = [v for v in self._voices if not chosen(v)]
                return bool(hit)
            n = max(1, int(self.samplerate * STOP_FADE))
            for voice in hit:
                if len(voice) < 5:
                    voice.append(None)
                voice[4] = [n, n]
            return bool(hit)

    def mix(self, frames: int) -> np.ndarray:
        out = np.zeros((frames, self.channels), dtype=np.float32)
        playing = False  # un son de soundboard joue dans ce bloc
        with self._lock:
            alive = []
            now = self.clock() if self._voices else 0.0
            for voice in self._voices:
                data, pos, vol = voice[:3]
                if now >= voice[3]:  # flux resté bloqué : on ne rejoue pas un vieux son en retard
                    continue
                fade = voice[4] if len(voice) > 4 else None  # [reste, durée] : son coupé
                try:
                    chunk = data[pos:pos + frames]
                    if fade is None:
                        out[:len(chunk)] += chunk * vol
                    else:
                        left, total = fade
                        chunk = chunk[:left]
                        gain = (left - np.arange(len(chunk), dtype=np.float32)) / np.float32(total + 1)
                        out[:len(chunk)] += chunk * (vol * gain)[:, None]
                        fade[0] = left - len(chunk)
                except Exception:  # une voix fautive ne doit pas arrêter le flux (ni le micro)
                    continue
                if fade is None:
                    playing = True
                voice[1] = pos + len(chunk)
                if voice[1] < len(data) and (fade is None or fade[0] > 0):
                    alive.append(voice)
            self._voices = alive
        out *= self.volume
        if frames > 0:
            mic = self.mic
            if mic is not None:
                voice = mic.read(frames)
                if voice.size:
                    self.mic_meter.feed_peak(max(float(voice.max()), -float(voice.min())))
                    self._detect_voice(math.sqrt(float(np.dot(voice, voice)) / voice.size), frames)
                else:
                    self.mic_meter.feed_peak(0.0)
                if self.radio is not None or self._radio_live is not None:
                    self._radio_threshold()
                    voice = self._radio_voice(voice, frames)
                voice = voice * self.mic_volume
                tap = self.tap
                if tap is not None:
                    tap.append(voice)
                out += voice[:, None]
            music = self.music
            if music is not None:
                try:
                    self._add_music(out, music.read(frames), frames, playing)
                except Exception as exc:  # la source fautive est débranchée, le reste continue
                    self.music = None
                    self._music_gain = 0.0
                    self.problems.append(("music", exc))
        self.out_meter.feed_peak(self._finish(out))
        tap = self.out_tap
        if tap is not None:
            try:
                tap(out, self.samplerate)
            except Exception:  # noqa: BLE001 - une copie ratée ne doit jamais couper le son
                self.out_tap = None
        return out

    def _finish(self, out: np.ndarray) -> float:
        """Étage final, SUR PLACE ; renvoie la crête de ce qui sort (≤ 1).

        Tant que rien ne dépasse la pleine échelle, la sortie n'est pas touchée : un son seul
        normalisé à 0 dBFS sort intact, au bit près. Dès qu'un bloc dépasse 1, ses crêtes sont
        arrondies à partir de ``SOFT_KNEE`` (``soft_clip``) au lieu d'être coupées net, et on
        continue d'arrondir tant que le signal n'est pas repassé sous le genou : la sortie de
        l'arrondi se fait donc sans à-coup.
        """
        if not out.size:
            return 0.0
        peak = max(float(out.max()), -float(out.min()))
        if peak <= SOFT_KNEE:
            self._rounding = False
            return peak
        if peak <= 1.0 and not self._rounding:  # (un NaN ou un infini ne passe pas par ici)
            return peak
        self._rounding = True
        return soft_clip(out)

    def _ramp(self, frames: int) -> np.ndarray:
        """Rampe 1/n … 1 (gardée en mémoire : les blocs ont presque toujours la même taille)."""
        ramp = self._ramps.get(frames)
        if ramp is None:
            if len(self._ramps) >= 8:
                self._ramps.clear()
            ramp = self._ramps[frames] = (
                np.arange(1, frames + 1, dtype=np.float32) / np.float32(frames))
        return ramp

    def _radio_voice(self, voice: np.ndarray, frames: int) -> np.ndarray:
        """Voix du micro après l'effet radio. Allumage, coupure, échange : en fondu sur le bloc.

        Une erreur de l'effet le coupe (``problems`` le dit) et laisse passer la voix normale.
        """
        radio, prev = self.radio, self._radio_live
        try:
            if radio is prev:
                return radio.process(voice)
            ramp = self._ramp(frames)
            start = voice if prev is None else prev.process(voice)
            end = voice if radio is None else radio.process(voice)
            self._radio_live = radio
            if prev is not None:
                prev.reset()  # coupé : il repartira propre
            return (start + (end - start) * ramp).astype(np.float32, copy=False)
        except Exception as exc:
            self.radio = self._radio_live = None
            self.problems.append(("radio", exc))
            for fx in (radio, prev):
                try:
                    if fx is not None:
                        fx.reset()
                except Exception:
                    pass
            return voice

    def _track_noise(self, rms: float, frames: int, seconds: float) -> None:
        """Mesure le bruit de fond du micro : le plus bas des niveaux moyens sur 50 ms."""
        if not rms == rms:  # NaN : ce bloc ne compte pas
            return
        self._nz_energy += rms * rms * frames
        self._nz_frames += frames
        if self._nz_frames >= NOISE_SEGMENT * self.samplerate:
            power = self._nz_energy / self._nz_frames
            self._nz_energy, self._nz_frames = 0.0, 0
            if power >= NOISE_SILENT:  # des zéros (micro muet, trou) ne sont pas du bruit
                self._nz_min = min(self._nz_min, power)
        self._nz_time += seconds
        if self._nz_time >= NOISE_WINDOW - 1e-9:
            self._nz_time = 0.0
            if self._nz_min < math.inf:
                self._nz_mins.append(self._nz_min)
            elif self._nz_mins:
                self._nz_mins.popleft()  # que des zéros : l'ancien bruit s'oublie peu à peu
            self._nz_min = math.inf
            self._nz_floor = min(self._nz_mins) if self._nz_mins else None

    @property
    def voice_level(self) -> float:
        """Seuil « tu parles » en ce moment (RMS du micro, 0..1) : automatique, voir
        ``VOICE_MARGIN_DB``, jamais au-dessus de ``voice_threshold`` (radio_threshold_db)."""
        return voice_auto_level(self._nz_floor, self.voice_threshold)

    @property
    def voice_level_db(self) -> float:
        level = self.voice_level
        return 20.0 * math.log10(level) if level > 0.0 else -80.0

    def _radio_threshold(self) -> None:
        """Donne à l'effet radio le même seuil que « tu parles » (arrondi à 0,5 dB)."""
        radio = self.radio
        if radio is None:
            return
        db = max(-80.0, min(0.0, round(self.voice_level_db * 2.0) / 2.0))
        sent = self._radio_th_sent
        if sent is not None and sent[0] is radio and sent[1] == db:
            return
        try:
            radio.set(threshold_db=db)
        except Exception:  # un seuil refusé ne doit pas couper la voix
            pass
        self._radio_th_sent = (radio, db)

    def _detect_voice(self, rms: float, frames: int) -> None:
        """Suit « tu parles » d'après le niveau du vrai micro dans ce bloc (sans allocation)."""
        seconds = frames / float(self.samplerate)
        self._track_noise(rms, frames, seconds)
        threshold = self.voice_level
        if not rms >= threshold:  # (un NaN compte comme du silence)
            self._voice_run = 0.0
            self._voice_quiet += seconds
            if (self._voice_hold > 0.0 and rms >= threshold * VOICE_KEEP
                    and self._voice_quiet <= VOICE_KEEP_MAX):
                self._voice_hold = VOICE_HOLD  # voix qui faiblit en fin de mot : on tient
            else:
                self._voice_hold = max(0.0, self._voice_hold - seconds)
            return
        self._voice_quiet = 0.0
        self._voice_run += seconds
        if self._voice_run >= VOICE_ATTACK - 1e-9 or self._voice_hold > 0.0:
            self._voice_hold = VOICE_HOLD

    @property
    def talking(self) -> bool:
        """Le vrai micro entend que tu parles (avec le maintien ``VOICE_HOLD``)."""
        return self.mic is not None and self._voice_hold > 0.0

    def _add_music(self, out: np.ndarray, block: np.ndarray, frames: int, playing: bool) -> None:
        """Ajoute la musique : volume lissé, baissée en douceur pendant un son de soundboard
        (``music_duck``) et pendant que tu parles (``music_duck_voice``)."""
        if block.shape != (frames,):
            raise ValueError("bloc de musique de mauvaise taille")
        per_second = frames / float(self.samplerate)
        g0, d0 = self._music_gain, self._duck
        g1 = _slew(g0, float(self.music_volume) if self.music_on else 0.0, per_second / MUSIC_FADE)
        # voix coupée (volume de ta voix à 0) : personne ne t'entend, rien à laisser passer
        talking = (self.music_duck_voice and self.mic is not None and self.mic_volume > 0.0
                   and self._voice_hold > 0.0)
        low = (self.music_duck and playing) or talking
        floor = min(1.0, max(0.0, float(self.music_duck_gain)))
        d1 = _slew(d0, floor if low else 1.0, per_second * max(0.05, 1.0 - floor)
                   / (MUSIC_DUCK_ATTACK if low else MUSIC_DUCK_RELEASE))
        if g0 == g1 and d0 == d1:
            block = block * np.float32(g1 * d1)
        else:
            ramp = self._ramp(frames)
            block = block * ((g0 + (g1 - g0) * ramp) * (d0 + (d1 - d0) * ramp))
        self._music_gain, self._duck = g1, d1
        self.music_meter.feed(block)
        out += block[:, None]

    # ------------------------------------------------------------ direct (hors rappel audio)
    def _callback_runs(self) -> bool:
        return self.stream is not None and _stream_alive(self.stream)

    def release_radio(self, timeout: float = LIVE_SETTLE) -> None:
        """Après ``radio = None`` : laisse le rappel audio finir en fondu, sinon range lui-même."""
        if self._callback_runs() and self.mic is not None:
            end = time.monotonic() + timeout
            while self._radio_live is not None and time.monotonic() < end:
                time.sleep(0.005)
        prev, self._radio_live = self._radio_live, None
        if prev is not None:
            prev.reset()

    def release_music(self, timeout: float = LIVE_SETTLE) -> Any:
        """Baisse la musique en douceur puis la débranche. Renvoie la source (à fermer)."""
        music = self.music
        if music is not None and self._callback_runs():
            self.music_on = False
            end = time.monotonic() + timeout
            while self._music_gain > 0.0 and self.music is not None and time.monotonic() < end:
                time.sleep(0.005)
        self.music_on = False  # reste coupée : un bloc encore en cours ne peut pas la remonter
        self.music = None
        self._music_gain = 0.0
        return music

    def attach_music(self, source: Any) -> None:
        """Branche une source de musique : elle monte en douceur depuis zéro."""
        self.music = None
        self._music_gain = 0.0
        self.music_on = True
        self.music = source

    def _callback(self, outdata, frames, time_info, status) -> None:
        self.last_callback = time.monotonic()
        try:
            outdata[:] = self.mix(frames)
            self.callback_failures = 0
        except Exception as exc:  # une erreur ici arrêterait le flux : on joue du silence
            outdata[:] = 0
            self.callback_failures += 1
            if str(exc) != self._callback_error:
                self._callback_error = str(exc)
                log.exception("Erreur dans le mixage audio")


class AudioEngine:
    """Regroupe : câble virtuel (+ micro), retour casque et écoute d'un son (aperçu)."""

    _starting = False  # (re)mise en route en cours : les flux ne tournent pas encore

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
        # --- direct : effet radio et musique de fond ---
        self.on_event: Callable[[str, Any], None] | None = None  # (genre, contenu) vers l'interface
        self._radio: Any = None  # livefx.RadioVoice en service
        self._radio_error: str | None = None
        self._radio_failed = False  # l'effet a planté : on ne le relance pas tout seul
        self._radio_avail: bool | None = None
        self._music: Any = None  # appaudio.AppAudioSource en service
        self._music_key: tuple[str, int] | None = None  # (programme, fréquence) de la source
        self._music_error: str | None = None
        self._music_failed = False
        self._music_avail: tuple[bool, str] | None = None  # appaudio.available(), demandé une fois
        self._live_lock = threading.RLock()  # montage / démontage (jamais pris par l'interface)
        self._live_done: tuple | None = None  # dernier montage fait (voir _live_plan)
        self._kick_lock = threading.Lock()
        self._dirty = False
        self._worker: threading.Thread | None = None
        self._capture_lock = threading.Lock()
        self._sleep: Callable[[float], None] = time.sleep  # remplaçable dans les tests
        self.part_problems: list[str] = []  # micro / casque en panne, faux micro ouvert
        # la sortie par défaut de Windows mène au faux micro (DEFAULT_IS_CABLE_TEXT)
        self.default_is_cable = False
        self.devices: list[dict] = []  # appareils vus au dernier démarrage (pour full_name)
        self._started_once = False
        # posé par la page « Son du jeu » (LoopbackCapture.feed_reference) : reçoit une copie de
        # ce que l'appli joue au casque et en écoute, ``(bloc, fréquence, source)``
        self.own_sound_tap: Callable[[np.ndarray, int, str], None] | None = None

    def _own_tap(self, source: str) -> Callable[[np.ndarray, int], None]:
        """Le ``out_tap`` d'une sortie : passe chaque bloc à ``own_sound_tap`` s'il est posé
        (une source par sortie : leurs retards diffèrent). Le faux micro n'en a pas : il porte
        aussi la musique de fond, qui peut venir d'un jeu à garder."""
        def tap(out: np.ndarray, rate: int) -> None:
            fn = self.own_sound_tap
            if fn is not None:
                fn(out, rate, source)
        return tap

    def start(self) -> None:
        """Démarre le son. Une relance relit d'abord la liste des appareils : un appareil
        branché depuis le lancement de l'appli est alors trouvé."""
        # Pendant ce temps, les flux sont fermés ou pas encore lancés : ce n'est pas une panne
        # (sinon « Le son s'est arrêté » s'afficherait le temps de la relance).
        self._starting = True
        try:
            self.stop()
            if self._started_once:
                with self._preview_lock:  # aucune écoute ne s'ouvre pendant la relecture
                    preview, self._preview = self._preview, None
                    if preview is not None:
                        try:
                            preview.close()
                        except Exception:  # pragma: no cover
                            pass
                    refresh_devices()
            self._started_once = True
            with self._live_lock:
                self._start()
        finally:
            self._starting = False
        self.apply_live_settings()  # effet radio et musique : préparés dans un fil à part

    def _open_mic(self, devices: list[dict], latency: Any) -> None:
        cfg = self.cfg
        if cfg["mic_device"]:
            mic_idx = find_device(cfg["mic_device"], "input")
        else:
            mic_idx = auto_mic(devices)
        if mic_idx is None:
            return
        if is_virtual_cable(devices[mic_idx]["name"]):
            raise ValueError("« Ton micro » est réglé sur le faux micro lui-même : choisis ton "
                             "vrai micro dans Réglages, onglet « Audio » (sinon écho).")
        self.mic = MicSource(mic_idx, self.cable.samplerate, latency=latency)
        self.mic_name = devices[mic_idx]["name"]
        self.cable.mic = self.mic
        self.cable.mic_volume = cfg["mic_volume"]

    def _open_monitor(self, devices: list[dict], out_idx: int | None, latency: Any) -> None:
        cfg = self.cfg
        if cfg["monitor_device"]:
            mon_idx = find_device(cfg["monitor_device"], "output")
        else:
            mon_idx = sd.default.device[1]
            if mon_idx is None or mon_idx < 0:
                mon_idx = next((d["index"] for d in devices if d["out"] > 0), None)
        if (mon_idx is not None and mon_idx != out_idx
                and not is_virtual_cable_input(devices[mon_idx]["name"])):
            self.monitor = OutputMixer(mon_idx, cfg["monitor_volume"], latency=latency)
            self.monitor.out_tap = self._own_tap("monitor")
            self.monitor_name = devices[mon_idx]["name"]

    def _close_part(self, name: str) -> None:
        """Referme le micro ou le casque à moitié ouvert (le faux micro reste ouvert)."""
        part = getattr(self, name, None)
        if part is not None:
            try:
                part.close()
            except Exception:  # noqa: BLE001
                pass
        setattr(self, name, None)
        if name == "mic":
            self.mic_name = ""
            if self.cable is not None:
                self.cable.mic = None
        else:
            self.monitor_name = ""

    def _start(self) -> None:
        self.error = None
        self.part_problems: list[str] = []  # micro / casque en panne, faux micro ouvert
        self.default_is_cable = False
        self.devices = []
        self.cable_name = self.mic_name = self.monitor_name = ""
        if sd is None:
            self.error = "carte son introuvable"
            return
        cfg = self.cfg
        latency = cfg["audio_latency"]
        try:
            devices = self.devices = describe_devices()
            # 1) micro virtuel : choisi, sinon trouvé automatiquement
            if cfg["output_device"]:
                out_idx = find_device(cfg["output_device"], "output")
            else:
                out_idx = auto_cable(devices)
            if out_idx is not None:
                self.cable = OutputMixer(out_idx, cfg["sound_volume"], latency=latency)
                self.cable_name = devices[out_idx]["name"]
            self.default_is_cable = self._default_output_is_cable(devices)
            # 2) vrai micro renvoyé dans le micro virtuel. Seul le faux micro est indispensable :
            # un micro ou un casque qui ne s'ouvre pas est signalé, mais les sons partent quand même.
            if self.cable is not None and cfg["mic_passthrough"]:
                try:
                    self._open_mic(devices, latency)
                except Exception as exc:  # noqa: BLE001
                    log.warning("Micro impossible à ouvrir : %s", exc, exc_info=True)
                    self._close_part("mic")
                    own = isinstance(exc, ValueError) and "lui-même" in str(exc)
                    self.part_problems.append(str(exc) if own else MIC_BLOCKED_TEXT)
            # 3) retour dans le casque
            if cfg["monitor_enabled"]:
                try:
                    self._open_monitor(devices, out_idx, latency)
                except Exception as exc:  # noqa: BLE001
                    log.warning("Casque impossible à ouvrir : %s", exc, exc_info=True)
                    self._close_part("monitor")
                    self.part_problems.append(MONITOR_MISSING_TEXT)
            if self.mic is not None and cfg.get("radio_enabled"):
                # Effet déjà coché : on le prépare AVANT de lancer les flux. Sa toute première
                # mise en route charge un gros composant de calcul (une demi-seconde) ; faite
                # pendant que le son tourne, elle retarderait le rappel audio (voix hachée).
                self._reconcile_radio(self._live_plan())
            # le faux micro d'abord : lui seul est indispensable
            if self.cable is not None:
                self.cable.start()
            self._start_part("mic", MIC_BLOCKED_TEXT)
            self._start_part("monitor", MONITOR_MISSING_TEXT)
        except ValueError as exc:  # nos propres messages, déjà en français simple
            log.exception("Erreur audio")
            self.error = str(exc)
            self._teardown()
        except Exception:  # le détail technique reste dans le journal (ci-dessus)
            log.exception("Erreur audio")
            self.error = CABLE_BLOCKED_TEXT
            self._teardown()

    def _default_output_is_cable(self, devices: list[dict]) -> bool:
        """La sortie par défaut de Windows mène au faux micro (le son du PC part dans le micro)."""
        try:
            idx = _real_default_output(devices)
            return idx is not None and leads_to_mic(devices[idx]["name"], self.cable_name)
        except Exception:  # noqa: BLE001 - jamais une raison de ne pas démarrer
            return False

    def _start_part(self, name: str, problem: str) -> None:
        """Démarre le micro ou le casque ; s'il refuse, il est refermé et signalé, le faux micro
        continue (les sons partent)."""
        part = getattr(self, name)
        if part is None:
            return
        try:
            part.start()
        except Exception as exc:  # noqa: BLE001
            log.warning("%s : démarrage impossible : %s", name, exc, exc_info=True)
            self._close_part(name)
            self.part_problems.append(problem)

    def stop(self) -> None:
        with self._live_lock:
            self._teardown()
        # Le fil du direct finit tout seul : on l'attend (aucun fil orphelin). On le lit sous le
        # verrou que _kick garde de sa création à son lancement : un fil lu ici est donc lancé
        # (sinon join() lèverait, et le son resterait arrêté).
        with self._kick_lock:
            worker = self._worker
        if worker is not None and worker is not threading.current_thread():
            worker.join(5.0)

    def _teardown(self) -> None:
        """Ferme tout (verrou du direct tenu) : la musique et l'effet d'abord, puis les flux."""
        self._drop_live()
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
        """Flux qui se sont arrêtés tout seuls : ``"cable"``, ``"monitor"``, ``"preview"``, et
        ``"mic"`` (ton micro ne donne plus rien alors que le faux micro tourne).

        Un flux compte aussi comme arrêté s'il se dit actif mais que son rappel ne vient plus
        (appareil retiré : MME laisse parfois le flux « actif »). Liste vide = tout va bien.
        Sinon : proposer ``Engine.restart_audio()``. Vide pendant une (re)mise en route.
        """
        if self._starting:
            return []
        now = time.monotonic()
        parts = (("cable", self.cable), ("monitor", self.monitor), ("preview", self._preview))
        dead = [name for name, mixer in parts
                if mixer is not None and (not mixer.alive or mixer.stalled(now))]
        mic, cable = self.mic, self.cable
        if mic is not None and cable is not None and "cable" not in dead and mic.stopped(now):
            dead.append("mic")
        return dead

    def device_signature(self) -> tuple | None:
        """Appareils vus par Windows en ce moment (voir ``device_signature``)."""
        return device_signature()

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
                  to_monitor: bool = True, tag: Any = None) -> float:
        """Joue un fichier (ou un bip si None). Renvoie la durée en secondes. ``tag`` : voir
        ``stop_tag``."""
        duration = 0.0
        volume = self._volume(volume)
        for mixer in self._targets(to_mic, to_monitor):
            if path is None:
                data = beep(mixer.samplerate, mixer.channels)
            else:
                data = self.library.load(path, mixer.samplerate, mixer.channels)
            duration = max(duration, mixer.play(data, volume, tag))
        return duration

    def play_array(self, x: Any, sr: int, *, to_mic: bool = True, to_monitor: bool = True,
                   volume: float = 1.0, tag: Any = None) -> float:
        """Joue un son donné en tableau. Renvoie sa durée (0 si rien n'a pu être joué).

        Lève ``LibraryError`` si ``x`` n'est pas un son ou si ``sr`` n'est pas une fréquence.
        """
        duration = 0.0
        volume = self._volume(volume)
        for mixer in self._targets(to_mic, to_monitor):
            data = self._prepare(x, sr, mixer)
            if len(data):
                duration = max(duration, mixer.play(data, volume, tag))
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
            mixer.out_tap = self._own_tap("preview")
            mixer.start()
        except Exception:  # le détail technique (souvent en anglais) reste dans le journal
            log.exception("Aperçu impossible")
            self.preview_error = ("Impossible d'écouter le son dans ton casque. Vérifie qu'il est "
                                  "branché, puis réessaie.")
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

    def stop_tag(self, tag: Any) -> bool:
        """Coupe seulement les sons lancés avec ``tag`` (un bouton), dans le faux micro et le
        casque ; les autres sons continuent. Vrai si un son a été coupé."""
        stopped = False
        for mixer in (self.cable, self.monitor):
            if mixer:
                stopped = mixer.stop_tag(tag) or stopped
        return stopped

    # ------------------------------------------------------------ vumètres
    def levels(self) -> dict[str, float]:
        """Crêtes récentes entre 0 et 1 : ``mic`` (ton vrai micro, avant l'effet radio), ``out``
        (ce qui part dans le micro virtuel, sinon dans le casque), ``music`` (la musique telle
        qu'elle part dans le micro, volume compris), ``monitor`` et ``preview`` (casque)."""
        cable, monitor, preview = self.cable, self.monitor, self._preview
        out = cable or monitor
        return {
            "mic": cable.mic_meter.value() if cable is not None and cable.mic is not None else 0.0,
            "out": out.out_meter.value() if out is not None else 0.0,
            "music": cable.music_meter.value() if cable is not None else 0.0,
            "monitor": monitor.out_meter.value() if monitor is not None else 0.0,
            "preview": preview.out_meter.value() if preview is not None else 0.0,
        }

    # ------------------------------------------------------------ direct : réglages
    def _num(self, key: str, default: float, low: float, high: float) -> float:
        value = self.cfg.get(key, default)
        if not is_number(value):
            return default
        return float(min(high, max(low, float(value))))

    def _radio_settings(self) -> dict[str, Any]:
        return {"amount": self._num("radio_amount", 0.6, 0.0, 1.0),
                "crackle": self._num("radio_crackle", 0.5, 0.0, 1.0),
                "squelch": bool(self.cfg.get("radio_squelch", True)),
                "threshold_db": self._num("radio_threshold_db", -40.0, -80.0, 0.0)}

    def _music_app(self) -> str:
        app = self.cfg.get("music_app", "")
        return app.strip() if isinstance(app, str) else ""

    def _live_plan(self) -> tuple:
        """Ce qu'il faut monter d'après les réglages : (câble, radio, fréquence, musique, appli)."""
        cable = self.cable
        if cable is None:
            return (False, False, 0, False, "")
        avail = self._music_avail
        app = self._music_app()
        want_music = bool(self.cfg.get("music_enabled")) and bool(app) and (avail is None or avail[0])
        want_radio = bool(self.cfg.get("radio_enabled")) and cable.mic is not None
        return (True, want_radio, int(cable.samplerate), want_music, app.lower())

    def apply_live_settings(self) -> None:
        """Relit ``radio_*`` et ``music_*`` et les applique sans couper le son.

        Peu coûteux et jamais bloquant : à appeler à chaque mouvement d'un curseur. Les réglages
        simples (force, grésillement, volume…) sont pris tout de suite et en douceur ; allumer
        l'effet, changer d'application… est fait dans un fil à part (la première mise en route
        de l'effet radio prend environ une demi-seconde).
        """
        self._apply_simple()
        cable = self.cable
        # Si un montage est déjà en cours avec les réglages d'avant (case cochée puis décochée
        # très vite, application changée deux fois…), rien à faire ici : le fil du direct
        # compare lui-même son travail aux réglages du moment avant de s'arrêter.
        if self._live_stale() or (cable is not None and cable.problems):
            self._kick()

    def _apply_simple(self) -> None:
        """Réglages pris tout de suite, sans montage : force, grésillement, clic, volumes."""
        radio, cable = self._radio, self.cable
        try:
            if radio is not None:
                settings = self._radio_settings()
                if cable is not None and cable.mic is not None:
                    del settings["threshold_db"]  # le mixeur lui donne le seuil automatique
                radio.set(**settings)
            if cable is not None:
                self._apply_music_settings(cable)
        except Exception:  # un réglage ne doit jamais faire planter l'interface
            log.exception("Réglage du direct impossible")

    def _apply_music_settings(self, cable: OutputMixer) -> None:
        """Volume de la musique et quand/de combien elle baisse (``music_*``)."""
        cable.music_volume = self._num("music_volume", 0.25, 0.0, 1.0)
        cable.music_duck = bool(self.cfg.get("music_duck", True))
        cable.music_duck_voice = bool(self.cfg.get("music_duck_voice", True))
        cable.music_duck_gain = 10.0 ** (self._num("music_duck_db", -12.0, *MUSIC_DUCK_DB) / 20.0)
        cable.voice_threshold = 10.0 ** (self._num("radio_threshold_db", -40.0, -80.0, 0.0) / 20.0)

    def _live_stale(self) -> bool:
        """Le dernier montage fait ne correspond plus aux réglages."""
        try:
            return self._live_plan() != self._live_done
        except Exception:
            log.exception("Réglages du direct illisibles")
            return False

    def _kick(self) -> None:
        """Demande un montage au fil du direct (un seul fil à la fois, qui s'arrête tout seul)."""
        with self._kick_lock:
            self._dirty = True
            if self._worker is not None:
                return
            worker = threading.Thread(target=self._live_loop, name="wt-direct", daemon=True)
            self._worker = worker
            try:
                worker.start()
            except Exception:
                self._worker = None
                log.exception("Impossible de lancer le fil du direct")

    def _live_loop(self) -> None:
        """Fil du direct : monte jusqu'à ce que le son corresponde aux réglages, puis s'arrête.

        Il ne s'arrête jamais sur un écart : si les réglages ont changé pendant un montage (qui
        peut durer une demi-seconde), il refait une passe avec ceux du moment.
        """
        failed = False
        while True:
            with self._kick_lock:
                if not self._dirty and (failed or not self._live_stale()):
                    self._worker = None
                    return
                self._dirty = False
            try:
                with self._live_lock:
                    self._reconcile()
                failed = False
            except Exception:
                failed = True  # pas de boucle folle : on attend la prochaine demande
                log.exception("Erreur dans le montage du direct")

    def _emit(self, what: str, message: str) -> None:
        handler = self.on_event
        if handler is not None:
            try:
                handler("live_problem", {"what": what, "message": message})
            except Exception:
                log.exception("Événement du direct non transmis")

    def poll_live(self) -> None:
        """Traite ce que le rappel audio a signalé (effet ou musique coupés après une erreur).

        Écrit au journal, prévient l'interface (``("live_problem", {"what", "message"})``).
        Appelée par la boucle du moteur et par les fonctions d'état ; peu coûteuse.
        """
        cable = self.cable
        if cable is None or not cable.problems:
            return
        while True:
            try:
                what, exc = cable.problems.popleft()
            except IndexError:
                break
            if what == "radio":
                log.error("Effet radio coupé après une erreur", exc_info=exc)
                self._radio, self._radio_failed = None, True
                self._radio_error = RADIO_PROBLEM
                self._emit("radio", RADIO_PROBLEM)
            else:
                log.error("Musique de fond coupée après une erreur", exc_info=exc)
                self._music_failed = True
                self._music_error = MUSIC_PROBLEM
                self._emit("music", MUSIC_PROBLEM)
                self._kick()  # la source est fermée par le fil du direct, pas ici

    def _reconcile(self) -> None:
        """Monte ou démonte l'effet radio et la musique (fil du direct, verrou tenu)."""
        self.poll_live()
        if self._music_avail is None:
            try:
                ok, reason = appaudio.available()
                self._music_avail = (bool(ok), str(reason or ""))
            except Exception:
                log.exception("Musique de fond : vérification impossible")
                self._music_avail = (False, "La musique d'une application n'est pas disponible "
                                            "sur ce PC.")
        plan = self._live_plan()
        try:
            self._reconcile_radio(plan)
            self._reconcile_music(plan)
        finally:
            self._live_done = plan
            self._apply_simple()  # un curseur a pu bouger pendant que l'effet se préparait

    def _reconcile_radio(self, plan: tuple) -> None:
        cable, want, rate = self.cable, plan[1], plan[2]
        if not want:
            self._radio_failed, self._radio_error = False, None
        radio = self._radio
        if radio is not None and (not want or radio.samplerate != rate):
            self._radio = radio = None
        if cable is not None and cable.radio is not radio:
            cable.radio = radio
            if radio is None:
                cable.release_radio()
        if not want or radio is not None or self._radio_failed or cable is None:
            return
        try:
            radio = livefx.RadioVoice(rate, **self._radio_settings())
        except livefx.LiveFxError as exc:
            self._radio_failed, self._radio_error = True, str(exc)
        except Exception:
            log.exception("L'effet radio ne démarre pas")
            self._radio_failed = True
            self._radio_error = "L'effet radio n'a pas pu démarrer : ta voix passe normalement."
        else:
            self._radio, self._radio_error = radio, None
            cable.radio = radio
            return
        self._emit("radio", self._radio_error or RADIO_PROBLEM)

    def _reconcile_music(self, plan: tuple) -> None:
        cable, want, key = self.cable, plan[3], (plan[4], plan[2])
        if not want:
            self._music_failed, self._music_error = False, None
        music = self._music
        if music is not None and (not want or self._music_key != key or self._music_failed):
            self._close_music(cable)
        if not want or self._music is not None or self._music_failed or cable is None:
            return
        try:
            source = appaudio.AppAudioSource(self._music_app(), key[1])
            source.start()  # rend la main tout de suite
        except Exception:
            log.exception("La musique de fond ne démarre pas")
            self._music_failed = True
            self._music_error = "La musique de fond n'a pas pu démarrer."
            self._emit("music", self._music_error)
            return
        self._music, self._music_key, self._music_error = source, key, None
        self._apply_music_settings(cable)
        cable.attach_music(source)  # lue seulement par le faux micro : jamais par le casque

    def _close_music(self, cable: OutputMixer | None) -> None:
        """Débranche la source (en fondu si le flux tourne) puis la ferme, hors rappel audio."""
        music, self._music, self._music_key = self._music, None, None
        if cable is not None:
            cable.release_music()
        if music is not None:
            try:
                music.close()
            except Exception:
                log.exception("Fermeture de la musique de fond")

    def _drop_live(self) -> None:
        """Arrêt du son : plus d'effet ni de musique, états remis à neuf (verrou tenu)."""
        cable = self.cable
        radio, self._radio = self._radio, None
        if cable is not None:
            cable.radio = None
            cable.release_radio(0.0)
        if radio is not None:
            radio.reset()
        music, self._music, self._music_key = self._music, None, None
        if cable is not None:
            cable.music = None
        if music is not None:
            try:
                music.close()
            except Exception:
                log.exception("Fermeture de la musique de fond")
        self._radio_failed = self._music_failed = False
        self._radio_error = self._music_error = None
        self._live_done = None

    # ------------------------------------------------------------ direct : états
    @property
    def voice_talking(self) -> bool:
        """« Tu parles » d'après ton vrai micro (pour le voyant de la page Ma voix). C'est le
        même détecteur que celui qui baisse la musique, effet radio allumé ou non."""
        cable = self.cable
        try:
            return bool(cable is not None and cable.mic is not None and cable.alive
                        and cable.talking)
        except Exception:
            return False

    @property
    def radio_talking(self) -> bool:
        """Ta voix est active dans l'effet radio (pour un voyant). Faux si l'effet est coupé."""
        cable = self.cable
        radio = cable.radio if cable is not None else None
        try:
            return bool(radio is not None and cable.alive and radio.talking)
        except Exception:
            return False

    def radio_status(self) -> dict[str, Any]:
        """État de l'effet radio, lisible tel quel.

        ``available`` : l'effet peut marcher sur cette installation ; ``reason`` : pourquoi il
        ne fait rien en ce moment (vide si tout va bien ou s'il est simplement décoché) ;
        ``enabled`` : coché ; ``active`` : il traite vraiment ta voix ; ``talking`` ;
        ``error`` : message si l'effet a été coupé par un problème ; ``status`` : une phrase.
        """
        self.poll_live()
        if self._radio_avail is None:
            try:
                self._radio_avail = bool(livefx.available())
            except Exception:
                self._radio_avail = False
        cable = self.cable
        enabled = bool(self.cfg.get("radio_enabled"))
        active = bool(enabled and cable is not None and cable.mic is not None
                      and cable.radio is not None and cable.alive)
        error = self._radio_error if enabled else None
        reason = ""
        if not self._radio_avail:
            reason = ("L'effet radio ne marche pas sur ce PC : il manque un morceau de "
                      "l'appli. Retélécharge-la.")
        elif enabled and error:
            reason = error
        elif enabled and cable is None:
            reason = ("Faux micro introuvable : l'effet radio ne peut pas partir. Regarde "
                      "l'étape 1 de l'Accueil.")
        elif enabled and cable.mic is None:
            if self.cfg.get("mic_passthrough"):
                reason = ("Je ne trouve pas ton micro : pas de voix à transformer. Branche-le, "
                          "puis regarde l'Accueil.")
            else:
                reason = ("Ta voix n'est pas envoyée dans le faux micro. Dans Réglages, onglet "
                          "« Audio », allume « Envoyer ma voix dans le faux micro ».")
        if reason:
            status = reason
        elif not enabled:
            status = "Effet radio coupé."
        elif active:
            status = "Effet radio en marche."
        else:
            status = "L'effet radio se prépare…"
        return {"available": bool(self._radio_avail), "reason": reason, "enabled": enabled,
                "active": active, "talking": self.radio_talking, "error": error,
                "status": status}

    def music_status(self) -> dict[str, Any]:
        """État de la musique de fond, lisible tel quel.

        ``available`` / ``reason`` : possible sur ce PC, sinon pourquoi ; ``enabled`` : cochée ;
        ``app`` : programme choisi (« Spotify.exe ») ; ``attached`` : son repris en ce moment ;
        ``level`` : niveau du son de l'application (0..1, avant ton volume) ; ``error`` :
        message s'il y a un problème ; ``status`` : une phrase à afficher. Quand la source
        tourne, ``silent`` en plus : branché, mais l'application ne donne que du silence depuis
        3 s (en pause, ou baissée à zéro dans Windows) ; tes coéquipiers n'entendent rien.
        """
        self.poll_live()
        avail = self._music_avail
        if avail is None:  # demandé dans le fil du direct (peut charger des bibliothèques)
            self._kick()
            avail = (True, "")
        cable, source = self.cable, self._music
        enabled = bool(self.cfg.get("music_enabled"))
        app = self._music_app()
        error: str | None = None
        attached, level = False, 0.0
        if not avail[0]:
            status = avail[1]
        elif not enabled:
            status = "Musique coupée."
        elif self._music_error:
            status = error = self._music_error
        elif not app:
            status = "Aucune application n'est choisie pour la musique."
        elif cable is None:
            status = error = ("Faux micro introuvable : la musique ne peut pas partir. Regarde "
                              "l'étape 1 de l'Accueil.")
        elif source is None:
            status = "La musique se prépare…"
        else:
            silent = False
            try:
                error = source.error
                attached = bool(source.attached) and cable.alive
                level = float(source.level)
                silent = attached and bool(getattr(source, "silent", False))
                status = str(source.status)
            except Exception:
                log.exception("État de la musique illisible")
                status = error = MUSIC_PROBLEM
            return {"available": bool(avail[0]), "reason": avail[1], "enabled": enabled,
                    "app": app, "attached": attached, "level": level, "error": error,
                    "status": status, "silent": silent}
        return {"available": bool(avail[0]), "reason": avail[1], "enabled": enabled, "app": app,
                "attached": attached, "level": level, "error": error, "status": status}

    # ------------------------------------------------------------ « M'écouter »
    def capture_mic(self, seconds: float) -> tuple[np.ndarray, int]:
        """Enregistre ta voix pendant ``seconds`` et la rend telle que les autres l'entendent.

        BLOQUANT (à lancer hors du fil de l'interface). Renvoie ``(voix mono float32,
        fréquence)`` : après l'effet radio s'il est coché, volume du micro compris, sans les sons
        ni la musique. Marche aussi sans faux micro, tant qu'un micro existe.
        Lève ``LiveError`` (message en français) s'il n'y a pas de micro ou s'il ne donne rien.
        """
        seconds = float(min(CAPTURE_MAX, max(CAPTURE_MIN, float(seconds)))) if is_number(seconds) else 5.0
        if not self._capture_lock.acquire(blocking=False):
            raise LiveError("Une écoute de ton micro est déjà en cours.")
        try:
            cable = self.cable
            if cable is not None and cable.mic is not None and cable.alive:
                return self._capture_cable(cable, seconds)
            return self._capture_direct(seconds)
        finally:
            self._capture_lock.release()

    def _capture_cable(self, cable: OutputMixer, seconds: float) -> tuple[np.ndarray, int]:
        """Copie la voix au passage dans le mixeur du faux micro (donc avec l'effet en cours)."""
        blocks: collections.deque = collections.deque()
        want = int(seconds * cable.samplerate)
        cable.tap = blocks
        try:
            deadline = time.monotonic() + seconds + 1.5
            while (sum(map(len, blocks)) < want and time.monotonic() < deadline
                   and self.cable is cable):
                self._sleep(0.02)
        finally:
            cable.tap = None
        if not blocks:
            raise LiveError("Je n'ai rien reçu de ton micro. Vérifie qu'il est branché, "
                            "puis relance le son.")
        voice = np.concatenate(list(blocks))[:want]
        return np.ascontiguousarray(voice, dtype=np.float32), int(cable.samplerate)

    def _capture_direct(self, seconds: float) -> tuple[np.ndarray, int]:
        """Sans faux micro (ou micro non renvoyé) : ouvre le micro le temps de l'écoute."""
        if sd is None:
            raise LiveError("Pas de carte son sur ce PC : impossible d'écouter ton micro.")
        cfg = self.cfg
        mic: MicSource | None = None
        portaudio_hold()  # pas de relecture des appareils pendant que ce flux est ouvert
        try:
            devices = describe_devices()
            idx = find_device(cfg["mic_device"], "input") if cfg["mic_device"] else auto_mic(devices)
            if idx is None:
                raise LiveError("Je ne trouve pas de micro sur ce PC. Branche un micro, "
                                "puis réessaie.")
            if is_virtual_cable(devices[idx]["name"]):
                raise LiveError("« Ton micro » est réglé sur le faux micro lui-même : "
                                "choisis ton vrai micro dans Réglages.")
            rate = int(sd.query_devices(idx, "input")["default_samplerate"])
            mic = MicSource(idx, rate, max_latency=seconds + 2.0, latency=cfg["audio_latency"])
            mic.start()
            want = int(seconds * rate)
            deadline = time.monotonic() + seconds + 1.5
            while mic._count < want and time.monotonic() < deadline:
                self._sleep(0.02)
            voice = mic.read(min(want, mic._count))
        except LiveError:
            raise
        except ValueError as exc:  # « … est introuvable » : déjà en français, sans point final
            raise LiveError(str(exc).rstrip(".") + ".") from exc
        except Exception as exc:
            log.exception("Écoute du micro impossible")
            raise LiveError("Impossible d'ouvrir ton micro. Vérifie qu'il est branché et que "
                            "Windows autorise les applis à l'utiliser.") from exc
        finally:
            if mic is not None:
                try:
                    mic.close()
                except Exception:
                    pass
            portaudio_release()
        if not len(voice):
            raise LiveError("Je n'ai rien reçu de ton micro. Vérifie qu'il est branché et que "
                            "Windows autorise les applis à l'utiliser.")
        if cfg.get("radio_enabled"):
            try:
                settings = self._radio_settings()  # même seuil automatique que dans le faux micro
                top = 10.0 ** (settings["threshold_db"] / 20.0)
                level = voice_auto_level(noise_floor(voice, rate), top)
                settings["threshold_db"] = 20.0 * math.log10(level) if level > 0.0 else -80.0
                voice = livefx.RadioVoice(rate, **settings).process(voice)
            except Exception as exc:  # effet indisponible : on rend la voix telle quelle
                log.warning("Écoute sans effet radio : %s", exc)
        voice = voice * np.float32(self._num("mic_volume", 1.0, 0.0, 4.0))
        return np.ascontiguousarray(voice, dtype=np.float32), rate
