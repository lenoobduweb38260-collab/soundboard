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

#: autres extensions de sons : on ne sait pas les écrire, elles sont remplacées par .wav
_OTHER_AUDIO = {".mp3", ".mp2", ".m4a", ".aac", ".wma", ".opus", ".oga", ".aif", ".aiff", ".aifc"}

_WINDOWS = os.name == "nt"
_MAX_RATE = 768_000

_RESERVED = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$",
             *(f"COM{i}" for i in "123456789¹²³"), *(f"LPT{i}" for i in "123456789¹²³")}
_FORBIDDEN = re.compile(r'[<>:"/\\|?*]')
_MAX_STEM = 80
#: au-delà, un son n'est pas ouvert : il prendrait plus d'1 Go de mémoire dans l'éditeur
MAX_OPEN_SECONDS = 20 * 60.0


class ClipError(ValueError):
    """Problème avec un clip ; le message est en français et peut être montré tel quel."""


# ---------------------------------------------------------------- valeurs sûres
def _num(value: object, default: float) -> float:
    """``value`` en nombre fini ; ``default`` si ce n'en est pas un ; l'infini devient très grand."""
    try:
        v = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return default
    if v != v:  # NaN
        return default
    return min(1e9, max(-1e9, v))


def _db(value: object, default: float) -> float:
    """Décibels bornés à ±200 (au-delà, le calcul déborde)."""
    return min(200.0, max(-200.0, _num(value, default)))


def _as_float(a: np.ndarray) -> np.ndarray:
    """Entiers PCM -> flottants entre -1 et 1 ; le reste -> float32 tel quel."""
    if a.dtype.kind in "iu":
        return a.astype(np.float32) / float(np.iinfo(a.dtype).max)
    if a.dtype != np.float32:
        return a.astype(np.float32)
    return a


# ---------------------------------------------------------------- lecture / écriture
def _soundfile():
    try:
        import soundfile
    except (ImportError, OSError) as exc:
        raise ClipError("Il manque un morceau de l'appli pour lire les sons : retélécharge-la.") from exc
    return soundfile


def to_mono(x: np.ndarray) -> np.ndarray:
    """Tableau quelconque -> mono float32 propre (ni NaN ni infini)."""
    a = np.asarray(x)
    if a.dtype.kind in "iu":  # entiers PCM -> -1..1
        a = _as_float(a)
    elif a.dtype.kind not in "f":
        try:
            a = a.astype(np.float32)
        except (TypeError, ValueError) as exc:
            raise ClipError("Ce n'est pas un son : ce ne sont pas des nombres.") from exc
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


def _too_long(name: str) -> ClipError:
    return ClipError(f"« {name} » dure plus de {int(MAX_OPEN_SECONDS // 60)} minutes : c'est trop long "
                     "pour l'ouvrir ici. Coupe-le d'abord avec un autre logiciel.")


def load_clip(path: str | os.PathLike[str]) -> tuple[np.ndarray, int]:
    """Lit un fichier audio -> (mono float32, fréquence). ``ClipError`` s'il est illisible
    ou s'il dure plus de ``MAX_OPEN_SECONDS`` (20 minutes : refusé avant d'être lu)."""
    try:
        p = Path(path)
    except TypeError as exc:
        raise ClipError("Fichier introuvable.") from exc
    if not p.is_file():
        raise ClipError(f"Fichier introuvable : {p.name}")
    sf = _soundfile()
    try:
        with sf.SoundFile(str(p)) as f:
            sr, frames, channels = int(f.samplerate), int(f.frames), int(f.channels)
            if sr > 0 and frames / sr > MAX_OPEN_SECONDS:
                raise _too_long(p.name)
            if channels > 1 and sr > 0 and frames > 60 * sr:
                # long son stéréo : lu par morceaux, déjà en mono (pas de copie stéréo entière)
                parts = [to_mono(block) for block in f.blocks(blocksize=1 << 16, dtype="float32",
                                                                always_2d=True)]
                return (np.concatenate(parts) if parts else np.zeros(0, np.float32)), sr
        data, sr = sf.read(str(p), dtype="float32", always_2d=True)
    except ClipError:
        raise
    except Exception as exc:  # soundfile lève plusieurs types selon le problème
        raise ClipError(f"Impossible de lire « {p.name} » : ce n'est pas un son "
                        "(ou le fichier est abîmé).") from exc
    if sr > 0 and len(data) / sr > MAX_OPEN_SECONDS:  # (durée mal annoncée par le fichier)
        raise _too_long(p.name)
    return to_mono(data), int(sr)


def _target(p: Path) -> Path:
    """Chemin réellement écrit : seule une extension de son connue est remplacée."""
    ext = p.suffix.lower()
    if ext in _WRITE_FORMATS:
        return p
    if ext in _OTHER_AUDIO:
        return p.with_suffix(".wav")
    # pas d'extension, ou un point qui fait partie du nom (« Tir v1.2 final ») : on ajoute
    return p.with_name((p.name.rstrip(". ") or "son") + ".wav")


def _move_new(tmp: Path, dst: Path) -> None:
    """Renomme ``tmp`` en ``dst`` sans jamais rien remplacer (``FileExistsError`` sinon)."""
    if _WINDOWS:
        os.rename(tmp, dst)  # sous Windows, rename refuse tout seul d'écraser
        return
    try:
        os.link(tmp, dst)
    except FileExistsError:
        raise
    except OSError:  # disque sans liens (clé USB…) : on réserve le nom, puis on remplace
        os.close(os.open(dst, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
        try:
            os.replace(tmp, dst)
        except BaseException:
            dst.unlink(missing_ok=True)
            raise
        return
    os.unlink(tmp)


def _place_new(tmp: Path, dst: Path) -> Path:
    """Pose ``tmp`` sous le nom ``dst`` ou, s'il est pris, sous nom_2, nom_3…"""
    candidate = dst
    for _ in range(500):
        try:
            _move_new(tmp, candidate)
            return candidate
        except FileExistsError:
            candidate = _free_path(dst.parent, dst.stem, dst.suffix, first=2)
    raise FileExistsError(str(dst))


def save_clip(path: str | os.PathLike[str], x: np.ndarray, sr: int,
              overwrite: bool = True) -> Path:
    """Écrit un clip et renvoie le chemin réellement écrit (à utiliser à la place de ``path``).

    ``.wav`` (PCM 16 bits) par défaut ; ``.ogg`` et ``.flac`` si l'extension le demande ;
    une autre extension de son (``.mp3``…) devient ``.wav`` ; sinon ``.wav`` est ajouté au
    nom entier. Écriture atomique (fichier temporaire dans le même dossier, puis renommage).

    ``overwrite=True`` remplace un fichier qui porte exactement ce nom. Avec
    ``overwrite=False``, ou si le nom a dû être changé, rien n'est jamais remplacé : si le
    nom est pris, le clip est écrit sous nom_2, nom_3… (sûr même à plusieurs en même temps).
    """
    try:
        asked = Path(path)
    except TypeError as exc:
        raise ClipError("Il manque le nom du fichier.") from exc
    if not asked.name:
        raise ClipError("Il manque le nom du fichier.")
    rate = int(_num(sr, 0.0))
    if rate <= 0:
        raise ClipError("Fréquence du son invalide.")
    p = _target(asked)
    fmt, subtype = _WRITE_FORMATS[p.suffix.lower()]
    try:
        data = np.zeros(0, dtype=np.float32) if x is None else np.asarray(x)
        if data.ndim == 2:
            data = np.nan_to_num(_as_float(data), nan=0.0, posinf=1.0, neginf=-1.0)
        else:
            data = to_mono(data)
    except ClipError:
        raise
    except (TypeError, ValueError) as exc:
        raise ClipError("Ce n'est pas un son : ce ne sont pas des nombres.") from exc
    if data.size == 0:
        raise ClipError("Il n'y a rien à enregistrer : le son est vide.")
    data = np.clip(data, -1.0, 1.0)
    channels = 1 if data.ndim == 1 else data.shape[1]
    sf = _soundfile()
    tmp = p.with_name(f".{p.stem[:40]}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        with sf.SoundFile(str(tmp), "w", samplerate=rate, channels=channels,
                          format=fmt, subtype=subtype) as f:
            step = max(1, rate // 2)  # par petits blocs (l'encodeur ogg n'aime pas les gros)
            for i in range(0, len(data), step):
                f.write(data[i:i + step])
        if overwrite and p == asked:
            os.replace(tmp, p)
        else:
            p = _place_new(tmp, p)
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
    rate = _num(sr, 0.0)
    return len(x) / rate if rate > 0 else 0.0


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
_NOISE_CAP = 0.1  # le seuil relevé pour le bruit de fond ne dépasse jamais -20 dB sous le plus fort
_NOISE_SPREAD = 2.0  # écart maximum entre tranches calmes pour parler de bruit de fond
_NOISE_MARGIN = 2.2  # marge au-dessus du bruit de fond (environ +7 dB)


def auto_trim(x: np.ndarray, sr: int, threshold_db: float = -40.0,
              pad_ms: float = 30) -> tuple[int, int]:
    """Indices (début, fin) de la partie utile : ``x[début:fin]``.

    Le seuil est relatif au passage le plus fort du clip (un enregistrement faible est
    traité comme un fort). S'il y a un bruit de fond régulier (souffle), le seuil remonte
    tout seul juste au-dessus, sans jamais dépasser -20 dB (sauf si ``threshold_db`` le
    demande) : rien de plus fort n'est coupé d'office.
    Un clip vide ou entièrement silencieux est renvoyé entier.
    """
    a = to_mono(x)
    n = len(a)
    sr = _num(sr, 0.0)
    if n == 0 or sr <= 0:
        return 0, n
    win = max(1, int(sr * 0.005))
    env = np.sqrt(_window_power(a, win)[0])  # niveau par tranche de 5 ms
    top = float(env.max())
    if top <= 1e-6:
        return 0, n
    thr = top * 10 ** (min(_db(threshold_db, -40.0), 0.0) / 20)
    # Bruit de fond : les tranches les plus calmes. On ne s'y fie que si elles se
    # ressemblent (un souffle régulier) ; les creux d'une voix ou un fondu varient trop.
    low, floor = (float(v) for v in np.percentile(env, (2, 10)))
    if floor <= low * _NOISE_SPREAD:
        thr = max(thr, min(low * _NOISE_MARGIN, top * _NOISE_CAP))
    hot = np.flatnonzero(env >= thr)
    if hot.size == 0:  # impossible en théorie (le maximum dépasse toujours le seuil)
        return 0, n
    pad = int(sr * max(_num(pad_ms, 0.0), 0.0) / 1000)
    start = max(0, int(hot[0]) * win - pad)
    end = min(n, (int(hot[-1]) + 1) * win + pad)
    return start, end


def crop(x: np.ndarray, sr: int, start_s: float, end_s: float | None) -> np.ndarray:
    """Garde le morceau entre ``start_s`` et ``end_s`` secondes (bornes remises dans le clip)."""
    a = to_mono(x)
    n = len(a)
    sr = _num(sr, 0.0)
    if sr <= 0:
        return a[:0].copy()
    start_s = _num(start_s, 0.0)  # valeur illisible : début du clip
    end_s = n / sr if end_s is None else _num(end_s, n / sr)  # valeur illisible : fin du clip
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
    sr = max(_num(sr, 0.0), 0.0)
    n_in = min(int(sr * max(_num(in_ms, 0.0), 0.0) / 1000), n // 2)
    n_out = min(int(sr * max(_num(out_ms, 0.0), 0.0) / 1000), n // 2)
    if n_in > 0:
        a[:n_in] *= _ramp(n_in)
    if n_out > 0:
        a[n - n_out:] *= _ramp(n_out)[::-1]
    return a


# ---------------------------------------------------------------- niveau
def gain(x: np.ndarray, db: float) -> np.ndarray:
    """Monte ou baisse le volume de ``db`` décibels (sans limite : peut dépasser 1)."""
    return (to_mono(x) * np.float32(10 ** (_db(db, 0.0) / 20))).astype(np.float32)


def normalize(x: np.ndarray, peak_db: float = -1.5, target_rms_db: float = -18.0) -> np.ndarray:
    """Met le clip à un niveau homogène sans jamais écrêter.

    Vise ``target_rms_db`` sur les passages utiles, mais la crête ne dépasse jamais
    ``peak_db`` (lui-même plafonné à 0 dB). Un silence est rendu tel quel. Gain maximum : +40 dB.
    """
    peak_db = min(0.0, _db(peak_db, -1.5))
    target_rms_db = _db(target_rms_db, -18.0)
    a = to_mono(x).copy()
    peak = float(np.max(np.abs(a))) if a.size else 0.0
    if peak <= 1e-6:
        return a
    rms = _active_rms(a)
    g_peak = 10 ** (peak_db / 20) / peak
    g_rms = 10 ** (target_rms_db / 20) / rms if rms > 1e-9 else g_peak
    g = min(g_peak, g_rms, 100.0)
    return (a * np.float32(g)).astype(np.float32)


#: Niveau visé par ``even_level`` (moyenne des passages utiles, en dB). Réglé une fois, hors de
#: l'appli, sur les 51 voix livrées et 26 bruitages : il donne à 1 dB près le même niveau perçu que
#: ``fx.normalize`` (-18 LUFS), qui a besoin de scipy pour le mesurer.
EVEN_RMS_DB = -17.3
_EVEN_PUSH_DB = 6.0  # les crêtes passent au plus 6 dB au-dessus du plafond, puis sont arrondies
_EVEN_KNEE_DB = 4.0  # arrondi des crêtes à partir de 4 dB sous le plafond


def _round_peaks(a: np.ndarray, ceiling: float) -> np.ndarray:
    """Arrondit (tanh) ce qui dépasse le coude, sans jamais dépasser ``ceiling``."""
    knee = ceiling * 10 ** (-_EVEN_KNEE_DB / 20)
    width = ceiling - knee
    mag = np.abs(a)
    over = mag > knee
    if over.any():
        m = mag[over]
        a[over] = np.sign(a[over]) * (knee + width * np.tanh((m - knee) / width))
    return a


def even_level(x: np.ndarray, peak_db: float = -1.5, target_rms_db: float = EVEN_RMS_DB) -> np.ndarray:
    """« Mettre au bon niveau » sans scipy (règle de secours de l'éditeur).

    Vise à peu près le même niveau perçu que ``fx.normalize`` : un son faible monte, un son trop
    fort baisse. Le gain est borné (crêtes au plus 6 dB au-dessus de ``peak_db``, +40 dB au plus),
    puis les crêtes sont arrondies : la crête ne dépasse jamais ``peak_db``. Un silence est rendu tel
    quel. ``normalize``, elle, ne dépasse jamais la crête et peut rester bien plus bas.
    """
    peak_db = min(0.0, _db(peak_db, -1.5))
    target_rms_db = _db(target_rms_db, EVEN_RMS_DB)
    a = to_mono(x).copy()
    peak = float(np.max(np.abs(a))) if a.size else 0.0
    if peak <= 1e-6:
        return a
    ceiling = 10 ** (peak_db / 20)
    rms = _active_rms(a)
    g_rms = 10 ** (target_rms_db / 20) / rms if rms > 1e-9 else ceiling / peak
    g = min(g_rms, ceiling / peak * 10 ** (_EVEN_PUSH_DB / 20), 100.0)
    a *= np.float32(g)
    return _round_peaks(a, ceiling).astype(np.float32, copy=False)


def resample(x: np.ndarray, src: int, dst: int) -> np.ndarray:
    """Change la fréquence d'échantillonnage (interpolation linéaire)."""
    a = to_mono(x)
    src, dst = int(_num(src, 0.0)), int(_num(dst, 0.0))
    if not (0 < src <= _MAX_RATE and 0 < dst <= _MAX_RATE):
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
_MAX_BINS = 1_000_000  # bien plus large que n'importe quel écran


def waveform_peaks(x: np.ndarray, bins: int) -> np.ndarray:
    """Tableau ``(bins, 2)`` des minimum/maximum par tranche, pour dessiner la forme d'onde."""
    wanted = _num(bins, 0.0)
    bins = int(wanted) if 0 < wanted <= _MAX_BINS else 0  # valeur absurde : rien à dessiner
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


def _free_path(folder: Path, stem: str, ext: str, first: int = 1) -> Path:
    """Premier nom libre : stem (si ``first`` vaut 1), stem_2, stem_3…"""
    taken: set[str] = set()
    try:
        for p in folder.iterdir():
            taken.add(p.stem.casefold())
            taken.add(p.name.casefold())
    except OSError:
        pass  # dossier absent : rien n'est pris
    i = max(1, first)
    while True:
        candidate = stem if i == 1 else f"{stem}_{i}"
        if candidate.casefold() not in taken and (candidate + ext).casefold() not in taken:
            return folder / (candidate + ext)
        i += 1


def unique_path(folder: str | os.PathLike[str], stem: str, ext: str = ".wav") -> Path:
    """Chemin libre dans ``folder`` : nom, nom_2, nom_3… (jamais d'écrasement).

    Un fichier du même nom avec une autre extension ou une autre casse compte comme
    déjà pris. Ne crée rien et ne réserve rien : pour être sûr de ne rien remplacer
    (deux enregistrements en même temps), écrire avec ``save_clip(..., overwrite=False)``.
    """
    ext = str(ext) or ".wav"
    ext = ext if ext.startswith(".") else "." + ext
    return _free_path(Path(folder), safe_stem(stem), ext)
