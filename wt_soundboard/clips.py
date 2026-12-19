"""Outils pour les clips audio : lire, écrire, rogner, mettre à niveau, dessiner, nommer.

Tout est en mono ``float32`` entre -1 et 1. Seulement numpy et soundfile (pas de scipy).
"""

from __future__ import annotations

import logging
import os
import re
import unicodedata
import uuid
from pathlib import Path

import numpy as np

log = logging.getLogger(__name__)

#: extension -> (format, sous-type) pour l'écriture
_WRITE_FORMATS: dict[str, tuple[str, str]] = {
    ".wav": ("WAV", "PCM_16"),
    ".flac": ("FLAC", "PCM_16"),
    ".ogg": ("OGG", "VORBIS"),
}

_RESERVED = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$",
             *(f"COM{i}" for i in "123456789¹²³"), *(f"LPT{i}" for i in "123456789¹²³")}
_FORBIDDEN = re.compile(r'[<>:"/\\|?*]')
_MAX_STEM = 80


class ClipError(ValueError):
    """Problème avec un clip ; le message est en français et peut être montré tel quel."""


# ---------------------------------------------------------------- lecture / écriture
def _soundfile():
    try:
        import soundfile
    except (ImportError, OSError) as exc:
        raise ClipError("Il manque un composant audio (soundfile) : réinstalle l'appli.") from exc
    return soundfile


def to_mono(x: np.ndarray) -> np.ndarray:
    """Tableau quelconque -> mono float32 propre (ni NaN ni infini)."""
    a = np.asarray(x)
    if a.dtype.kind in "iu":  # entiers PCM -> -1..1
        a = a.astype(np.float32) / float(np.iinfo(a.dtype).max)
    elif a.dtype.kind not in "f":
        a = a.astype(np.float32)
    if a.ndim == 0:
        a = a.reshape(1)
    elif a.ndim > 1:
        if a.shape[0] == 0:
            a = np.zeros(0, dtype=np.float32)
        else:
            a = a.reshape(a.shape[0], -1).mean(axis=1)
    a = a.astype(np.float32, copy=False)
    if a.size and not np.isfinite(a).all():
        a = np.nan_to_num(a, nan=0.0, posinf=1.0, neginf=-1.0)
    return a


def load_clip(path: str | os.PathLike[str]) -> tuple[np.ndarray, int]:
    """Lit un fichier audio -> (mono float32, fréquence). ``ClipError`` s'il est illisible."""
    p = Path(path)
    if not p.is_file():
        raise ClipError(f"Fichier introuvable : {p.name}")
    sf = _soundfile()
    try:
        data, sr = sf.read(str(p), dtype="float32", always_2d=True)
    except Exception as exc:  # soundfile lève plusieurs types selon le problème
        raise ClipError(f"Impossible de lire « {p.name} » : ce n'est pas un son "
                        "(ou le fichier est abîmé).") from exc
    return to_mono(data), int(sr)


def save_clip(path: str | os.PathLike[str], x: np.ndarray, sr: int) -> Path:
    """Écrit un clip et renvoie le chemin réellement écrit.

    ``.wav`` (PCM 16 bits) par défaut ; ``.ogg`` et ``.flac`` si l'extension le demande ;
    toute autre extension est remplacée par ``.wav``. Écriture atomique : fichier
    temporaire dans le même dossier puis renommage (remplace un fichier du même nom).
    """
    p = Path(path)
    sr = int(sr)
    if sr <= 0:
        raise ClipError("Fréquence du son invalide.")
    ext = p.suffix.lower()
    if ext not in _WRITE_FORMATS:
        p = p.with_name(p.name + ".wav") if ext == "" else p.with_suffix(".wav")
        ext = ".wav"
    fmt, subtype = _WRITE_FORMATS[ext]
    data = np.asarray(x)
    data = to_mono(data) if data.ndim != 2 else np.nan_to_num(data.astype(np.float32))
    data = np.clip(data, -1.0, 1.0)
    channels = 1 if data.ndim == 1 else data.shape[1]
    sf = _soundfile()
    tmp = p.with_name(f".{p.stem[:40]}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        with sf.SoundFile(str(tmp), "w", samplerate=sr, channels=channels,
                          format=fmt, subtype=subtype) as f:
            step = max(1, sr // 2)  # par petits blocs (l'encodeur ogg n'aime pas les gros)
            for i in range(0, len(data), step):
                f.write(data[i:i + step])
        os.replace(tmp, p)
    except Exception as exc:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise ClipError(f"Impossible d'enregistrer « {p.name} » (disque plein, dossier protégé "
                        "ou fichier déjà ouvert ailleurs ?).") from exc
    return p


# ---------------------------------------------------------------- mesures
def duration(x: np.ndarray, sr: int) -> float:
    """Durée en secondes."""
    return len(x) / float(sr) if sr > 0 else 0.0


def peak_level_db(x: np.ndarray) -> float:
    """Crête en dB (0 = maximum ; -120 pour du silence)."""
    a = np.asarray(x)
    peak = float(np.max(np.abs(a))) if a.size else 0.0
    return 20.0 * float(np.log10(peak)) if peak > 1e-6 else -120.0


def _window_power(x: np.ndarray, win: int) -> tuple[np.ndarray, np.ndarray]:
    """Puissance moyenne par fenêtre de ``win`` échantillons, et taille de chaque fenêtre."""
    n = len(x)
    idx = np.arange(0, n, win)
    sizes = np.diff(np.append(idx, n))
    return np.add.reduceat(x.astype(np.float64) ** 2, idx) / sizes, sizes


def _active_rms(x: np.ndarray, win: int = 1024) -> float:
    """Niveau moyen des passages « utiles » (les silences ne comptent pas)."""
    if len(x) == 0:
        return 0.0
    power, sizes = _window_power(x, win)
    loud = power >= power.max() * 10 ** (-30 / 10)
    return float(np.sqrt(np.sum(power[loud] * sizes[loud]) / np.sum(sizes[loud])))


# ---------------------------------------------------------------- rognage
def auto_trim(x: np.ndarray, sr: int, threshold_db: float = -40.0,
              pad_ms: float = 30) -> tuple[int, int]:
    """Indices (début, fin) de la partie utile : ``x[début:fin]``.

    Le seuil est relatif au passage le plus fort du clip (un enregistrement faible est
    traité comme un fort) et remonte tout seul au-dessus du bruit de fond s'il y en a.
    Un clip vide ou entièrement silencieux est renvoyé entier.
    """
    a = to_mono(x)
    n = len(a)
    if n == 0 or sr <= 0:
        return 0, n
    win = max(1, int(sr * 0.005))
    env = np.sqrt(_window_power(a, win)[0])  # niveau par tranche de 5 ms
    top = float(env.max())
    if top <= 1e-6:
        return 0, n
    thr = top * 10 ** (min(threshold_db, 0.0) / 20)
    # bruit de fond : niveau des tranches les plus calmes, +6 dB de marge, plafonné à -12 dB
    floor = float(np.percentile(env, 10))
    thr = max(thr, min(floor * 2.0, top * 0.25))
    hot = np.flatnonzero(env >= thr)
    if hot.size == 0:  # impossible en théorie (le maximum dépasse toujours le seuil)
        return 0, n
    pad = int(sr * max(pad_ms, 0) / 1000)
    start = max(0, int(hot[0]) * win - pad)
    end = min(n, (int(hot[-1]) + 1) * win + pad)
    return start, end


def crop(x: np.ndarray, sr: int, start_s: float, end_s: float | None) -> np.ndarray:
    """Garde le morceau entre ``start_s`` et ``end_s`` secondes (bornes remises dans le clip)."""
    a = to_mono(x)
    n = len(a)
    end_s = n / sr if end_s is None else end_s
    if end_s < start_s:
        start_s, end_s = end_s, start_s
    i = min(n, max(0, int(round(start_s * sr))))
    j = min(n, max(0, int(round(end_s * sr))))
    return a[i:j].copy()


def _ramp(n: int) -> np.ndarray:
    """Montée douce de 0 (inclus) vers 1 (exclu)."""
    return (np.sin(np.linspace(0.0, np.pi / 2, n, endpoint=False)) ** 2).astype(np.float32)


def fade(x: np.ndarray, sr: int, in_ms: float = 5, out_ms: float = 20) -> np.ndarray:
    """Petit fondu au début et à la fin (évite les « clics »)."""
    a = to_mono(x).copy()
    n = len(a)
    n_in = min(int(sr * max(in_ms, 0) / 1000), n // 2)
    n_out = min(int(sr * max(out_ms, 0) / 1000), n // 2)
    if n_in > 0:
        a[:n_in] *= _ramp(n_in)
    if n_out > 0:
        a[n - n_out:] *= _ramp(n_out)[::-1]
    return a


# ---------------------------------------------------------------- niveau
def gain(x: np.ndarray, db: float) -> np.ndarray:
    """Monte ou baisse le volume de ``db`` décibels (sans limite : peut dépasser 1)."""
    return (to_mono(x) * np.float32(10 ** (db / 20))).astype(np.float32)


def normalize(x: np.ndarray, peak_db: float = -1.5, target_rms_db: float = -18.0) -> np.ndarray:
    """Met le clip à un niveau homogène sans jamais écrêter.

    Vise ``target_rms_db`` sur les passages utiles, mais la crête ne dépasse jamais
    ``peak_db``. Un silence est rendu tel quel. Gain maximum : +40 dB.
    """
    a = to_mono(x).copy()
    peak = float(np.max(np.abs(a))) if a.size else 0.0
    if peak <= 1e-6:
        return a
    rms = _active_rms(a)
    g_peak = 10 ** (peak_db / 20) / peak
    g_rms = 10 ** (target_rms_db / 20) / rms if rms > 1e-9 else g_peak
    g = min(g_peak, g_rms, 100.0)
    return (a * np.float32(g)).astype(np.float32)


def resample(x: np.ndarray, src: int, dst: int) -> np.ndarray:
    """Change la fréquence d'échantillonnage (interpolation linéaire)."""
    a = to_mono(x)
    src, dst = int(src), int(dst)
    if src <= 0 or dst <= 0:
        raise ClipError("Fréquence du son invalide.")
    if src == dst or len(a) == 0:
        return a.copy()
    n_out = max(1, int(round(len(a) * dst / src)))
    pos = np.arange(n_out, dtype=np.float64) * (src / dst)
    return np.interp(pos, np.arange(len(a), dtype=np.float64), a).astype(np.float32)


def clean(x: np.ndarray, sr: int) -> np.ndarray:
    """Nettoyage en un geste : enlève les silences autour, fondus, niveau homogène."""
    a = to_mono(x)
    start, end = auto_trim(a, sr)
    return normalize(fade(a[start:end], sr))


# ---------------------------------------------------------------- dessin
def waveform_peaks(x: np.ndarray, bins: int) -> np.ndarray:
    """Tableau ``(bins, 2)`` des minimum/maximum par tranche, pour dessiner la forme d'onde."""
    bins = max(0, int(bins))
    out = np.zeros((bins, 2), dtype=np.float32)
    a = to_mono(x)
    n = len(a)
    if bins == 0 or n == 0:
        return out
    if n <= bins:  # moins d'échantillons que de tranches : on étire
        idx = np.minimum((np.arange(bins) * n) // bins, n - 1)
        out[:, 0] = out[:, 1] = a[idx]
        return out
    edges = (np.arange(bins, dtype=np.int64) * n) // bins
    out[:, 0] = np.minimum.reduceat(a, edges)
    out[:, 1] = np.maximum.reduceat(a, edges)
    return out


# ---------------------------------------------------------------- noms de fichiers
def safe_stem(text: str) -> str:
    """Nom de fichier (sans extension) valide sous Windows ; les accents sont gardés."""
    s = unicodedata.normalize("NFC", str(text))
    s = _FORBIDDEN.sub(" ", s)
    s = "".join(" " if unicodedata.category(c)[0] in "CZ" else c for c in s)
    s = " ".join(s.split())[:_MAX_STEM]
    s = s.strip(" .")  # ni point ni espace au bout (Windows), ni fichier caché
    if not s:
        return "son"
    if s.split(".")[0].strip().upper() in _RESERVED:  # CON, NUL, COM1… même suivis d'un point
        s = "_" + s
    return s


def unique_path(folder: str | os.PathLike[str], stem: str, ext: str = ".wav") -> Path:
    """Chemin libre dans ``folder`` : nom, nom_2, nom_3… (jamais d'écrasement).

    Un fichier du même nom avec une autre extension ou une autre casse compte comme
    déjà pris. Ne crée rien.
    """
    d = Path(folder)
    stem = safe_stem(stem)
    ext = ext if ext.startswith(".") else "." + ext
    taken: set[str] = set()
    try:
        for p in d.iterdir():
            taken.add(p.stem.casefold())
            taken.add(p.name.casefold())
    except OSError:
        pass  # dossier absent : rien n'est pris
    candidate, i = stem, 1
    while candidate.casefold() in taken or (candidate + ext).casefold() in taken:
        i += 1
        candidate = f"{stem}_{i}"
    return d / (candidate + ext)
