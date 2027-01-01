"""Bibliothèque de sons : ``sounds/<nation>/<événement>/`` (+ ``common``, ``pads``).

Rien n'est jamais supprimé pour de bon : « supprimer » déplace le son dans
``sounds/.corbeille/`` (récupérable avec ``restore``). Les réglages par son (activé,
volume) sont rangés dans ``sounds/library.json`` (clé = chemin relatif, avec des « / »).

Sons venus de GitHub (listés dans ``sounds/.github_sync.json``) : ``remove`` les met à la
corbeille comme les autres ET note leur chemin dans ``sounds/.github_refus.json`` (les
« refusés ») : la synchro ne les retélécharge plus, même si ``library.json`` est perdu ou si
le dépôt les renomme. ``rename`` / ``move`` déplacent le fichier et refusent l'ancien chemin.
``restore`` (et ``forget_refused``) les rendent à la synchro.
"""

from __future__ import annotations

import collections
import filecmp
import hashlib
import json
import logging
import math
import numbers
import os
import random
import re
import shutil
import threading
import time
import unicodedata
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from wt_soundboard import clips
from wt_soundboard.config import previous_path, read_previous_json, write_safely
from wt_soundboard.nations import COMMON, NATIONS, PADS

try:
    import soundfile as sf
except (ImportError, OSError):  # pragma: no cover
    sf = None

log = logging.getLogger(__name__)

AUDIO_EXTS = {".wav", ".ogg", ".flac", ".mp3", ".aiff", ".aif"}
TRASH = ".corbeille"
META_FILE = "library.json"
GITHUB_MANIFEST = ".github_sync.json"  # écrit par sync.py
REFUSED_FILE = ".github_refus.json"  # sons GitHub que le joueur a supprimés (lu par sync.py)
# volume d'un son (Mes sons, Boutons) : la même limite que l'éditeur (editor.VOLUME_MAX). Un
# ancien réglage plus haut (jusqu'à 200 %) est relu à 150 %
VOLUME_MAX = 1.5
MAX_SECONDS = 300.0  # au-delà, ce n'est plus un son de soundboard (et ça remplirait la mémoire)
# un fichier minuscule peut cacher un son énorme une fois ouvert (OGG à 64 pistes, FLAC à 384 kHz…)
MAX_CHANNELS = 8  # 7.1 au plus
MAX_RATE = 192_000
MAX_SAMPLES = 64 * 1024 * 1024  # échantillons ouverts d'un coup (256 Mo) : 5.1 à 96 kHz ≈ 110 s
TOO_HEAVY = "Son trop lourd : il prendrait trop de mémoire."
# sons décodés gardés en mémoire (les deux copies comptent : telle quelle et au volume réglé) ;
# assez pour les sons du tir et du « canon prêt » d'une nation, sans trop prendre au jeu
CACHE_BYTES = 128 * 1024 * 1024
RESAMPLE_BLOCK = 1 << 16  # échantillons calculés à la fois (pas de grosse copie d'un coup)
READ_TRIES = 3  # un fichier de réglages verrouillé un instant (antivirus…) : on réessaie
READ_WAIT = 0.1

_WINDOWS_RESERVED = {"con", "prn", "aux", "nul"} | {f"com{i}" for i in range(1, 10)} | {
    f"lpt{i}" for i in range(1, 10)}
_FORBIDDEN = '<>:"/\\|?*'


class LibraryError(ValueError):
    """Erreur expliquée en français simple (affichable telle quelle au joueur)."""


class NameTaken(LibraryError):
    """Un autre son porte déjà ce nom dans le même dossier."""


@dataclass
class SoundEntry:
    path: Path
    nation: str  # identifiant de nation, « common » ou « pads »
    event: str  # « reload », « ready »… (vide pour les pads)
    name: str  # nom affiché (nom du fichier sans extension)
    enabled: bool
    volume: float  # 0..2
    source: str  # "local" | "github"
    duration: float = 0.0  # secondes (0 si inconnue)
    error: str = ""  # message simple si le fichier est illisible


# ---------------------------------------------------------------- utilitaires audio
def resample(data: np.ndarray, src_rate: int, dst_rate: int) -> np.ndarray:
    """Rééchantillonnage linéaire (suffisant pour des voix).

    Calculé par tranches, en float32 : un long son ne demande pas une grosse copie en plus.
    """
    if src_rate == dst_rate or len(data) == 0:
        return data.astype(np.float32, copy=False)
    n_in = len(data)
    n_out = max(1, int(round(n_in * dst_rate / src_rate)))
    out = np.empty((n_out, data.shape[1]), dtype=np.float32)
    if n_in == 1 or n_out == 1:
        out[:] = data[0]
        return out
    step = (n_in - 1) / (n_out - 1)  # (mêmes positions que np.linspace(0, n_in - 1, n_out))
    for start in range(0, n_out, RESAMPLE_BLOCK):
        stop = min(n_out, start + RESAMPLE_BLOCK)
        x = np.arange(start, stop, dtype=np.float64) * step
        i = np.minimum(x.astype(np.intp), n_in - 2)
        frac = np.clip(x - i, 0.0, 1.0).astype(np.float32)[:, None]
        a = data[i]
        out[start:stop] = a + (data[i + 1] - a) * frac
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


def soft_limit(data: np.ndarray, knee: float = 0.8) -> np.ndarray:
    """Arrondit les crêtes au-dessus de ``knee`` au lieu de les écrêter net (reste < 1)."""
    mag = np.abs(data)
    if not len(data) or float(mag.max()) <= knee:
        return data
    over = np.maximum(mag - knee, 0.0)
    shaped = np.where(mag > knee, knee + (1.0 - knee) * np.tanh(over / (1.0 - knee)), mag)
    return (np.sign(data) * shaped).astype(np.float32)


def as_float_audio(x: Any) -> np.ndarray:
    """Tableau quelconque (mono, stéréo, entiers) -> float32 2D (échantillons, canaux), fini."""
    try:
        arr = np.asarray(x)
    except (ValueError, TypeError):  # liste irrégulière, objets bizarres
        raise LibraryError("Ce n'est pas un son.") from None
    if arr.dtype.kind in "iu":
        scale = float(np.iinfo(arr.dtype).max)
        arr = arr.astype(np.float32) / scale
    elif arr.dtype.kind == "f":
        arr = arr.astype(np.float32, copy=False)
    else:
        raise LibraryError("Ce n'est pas un son.")
    if arr.ndim == 1:
        arr = arr[:, None]
    if arr.ndim != 2 or arr.shape[1] == 0:  # un son à 0 canal casserait le mixeur
        raise LibraryError("Ce n'est pas un son.")
    if 1 <= arr.shape[0] <= 8 < arr.shape[1]:  # (canaux, échantillons) -> on retourne
        arr = arr.T
    if not np.isfinite(arr).all():
        arr = np.nan_to_num(arr, nan=0.0, posinf=1.0, neginf=-1.0)
    return arr


def is_number(value: Any) -> bool:
    """Vrai pour un nombre fini (entier, décimal, numpy), faux pour un booléen ou un géant."""
    if isinstance(value, (bool, np.bool_)) or not isinstance(value, numbers.Real):
        return False
    try:
        return math.isfinite(float(value))
    except (OverflowError, ValueError, TypeError):
        return False


def valid_rate(sr: Any) -> bool:
    """Fréquence d'échantillonnage acceptable (1 000 à 384 000 Hz)."""
    return is_number(sr) and 1000 <= float(sr) <= 384000


def read_json(path: Path, encoding: str = "utf-8") -> Any:
    """Lit un fichier JSON de réglages.

    ``FileNotFoundError`` s'il n'existe pas, ``OSError`` s'il reste impossible à LIRE après
    quelques essais (verrouillé : son contenu est sans doute bon), ``ValueError`` si son
    contenu est abîmé.
    """
    for attempt in range(READ_TRIES):
        try:
            raw = Path(path).read_bytes()
            break
        except FileNotFoundError:
            raise
        except OSError:
            if attempt == READ_TRIES - 1:
                raise
            time.sleep(READ_WAIT)
    try:
        return json.loads(raw.decode(encoding))
    except RecursionError:  # fichier fait de milliers de « [ » imbriqués
        raise ValueError("fichier trop imbriqué") from None


# ---------------------------------------------------------------- noms de fichiers
def safe_stem(text: str, fallback: str = "son") -> str:
    """Nom de fichier valide sous Windows (accents gardés, noms réservés évités).

    C'est ``clips.safe_stem`` (une seule règle pour toute l'appli) ; ``fallback`` remplace
    seulement le nom donné quand il ne reste rien d'utilisable.
    """
    cleaned = clips.safe_stem(text)
    if fallback != "son" and cleaned == "son" and "son" not in unicodedata.normalize("NFC", str(text)):
        return fallback  # « son » venait du nom de secours de clips, pas du texte
    return cleaned


def strip_audio_ext(name: str) -> str:
    """« boum.wav » -> « boum » : un nom tapé avec son extension ne doit pas la doubler."""
    name = str(name).strip()
    for ext in AUDIO_EXTS:
        if name.lower().endswith(ext) and len(name) > len(ext):
            return name[:-len(ext)]
    return name


def _names_in(folder: Path) -> set[str]:
    try:
        return {p.name.lower() for p in folder.iterdir()}
    except OSError:
        return set()


def unique_path(folder: Path, stem: str, ext: str = ".wav") -> Path:
    """Jamais d'écrasement : nom, nom_2, nom_3… (sans tenir compte des majuscules).

    S'appuie sur ``clips.unique_path`` (un nom pris sous une autre casse ou une autre extension
    compte comme pris). Seul ajout : « nom_2 » déjà pris donne « nom_3 », pas « nom_2_2 ».
    Ne réserve rien : écrire ensuite sans écraser (``clips.save_clip(..., overwrite=False)``).
    """
    folder = Path(folder)
    wanted = clips.safe_stem(stem)
    first = clips.unique_path(folder, wanted, ext)
    match = re.fullmatch(r"(.+)_(\d{1,4})", wanted)
    if first.stem == wanted or match is None:
        return first
    base, n = match.group(1), int(match.group(2)) + 1
    while True:
        candidate = clips.unique_path(folder, f"{base}_{n}", ext)
        if candidate.stem == f"{base}_{n}":
            return candidate
        n += 1


def _safe_folder(name: str, what: str) -> str:
    """Nom de dossier simple (un seul niveau, pas caché, valide sous Windows)."""
    if (not isinstance(name, str) or not name or name != name.strip() or name.startswith(".")
            or name.endswith(".") or any(c in _FORBIDDEN or ord(c) < 32 for c in name)
            or name.lower() in _WINDOWS_RESERVED):
        raise LibraryError(f"{what} inconnu : « {name} ».")
    return name


def _stamp(path: Path) -> tuple[int, int]:
    st = path.stat()
    return st.st_mtime_ns, st.st_size


# ---------------------------------------------------------------- sons GitHub refusés
_REFUSED_LOCK = threading.Lock()  # la bibliothèque (fil de l'interface) et la synchro (fil de fond)


def _refused_from(raw: Any) -> tuple[dict[str, str], set[str]] | None:
    """Le contenu d'un .github_refus.json, ou None s'il n'a pas la bonne forme."""
    sounds = raw.get("sounds") if isinstance(raw, dict) else None
    if not isinstance(sounds, dict):
        return None
    moved = raw.get("moved")
    refused = {k: v for k, v in sounds.items() if isinstance(k, str) and isinstance(v, str)}
    kept = {k for k in moved if isinstance(k, str) and k in refused} if isinstance(moved, list) else set()
    return refused, kept


def _blob_sha(path: Path) -> str | None:
    """Empreinte Git d'un fichier (comme ``sync.git_blob_sha``), None s'il est illisible."""
    try:
        data = path.read_bytes()
    except OSError:
        return None
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def _refused_from_trash(root: Path) -> dict[str, str]:
    """Liste des refusés perdue : on la retrouve grâce à la corbeille. Une voix de GitHub
    (dans le manifeste de la synchro) absente de sa place, dont une copie identique est dans
    ``.corbeille``, a été supprimée par le joueur."""
    root = Path(root)
    manifest = _read_manifest_file(root / GITHUB_MANIFEST)
    found: dict[str, str] = {}
    for rel, sha in manifest.items():
        parts = rel.split("/")
        if not parts or any(p in ("", ".", "..") for p in parts) or "\\" in rel:
            continue
        try:
            if os.path.lexists(root / rel):
                continue
            folder = (root / TRASH / rel).parent
            if not folder.is_dir():
                continue
            stem, suffix = Path(rel).stem, Path(rel).suffix
            for item in folder.iterdir():
                if (item.is_file() and item.name.lower().startswith(stem.lower())
                        and item.suffix.lower() == suffix.lower() and _blob_sha(item) == sha):
                    found[rel] = sha
                    break
        except (OSError, ValueError):
            continue
    return found


def _read_manifest_file(path: Path) -> dict[str, str]:
    """``.github_sync.json`` ({chemin : empreinte}) ; abîmé ou illisible : sa copie de secours ;
    sinon rien."""
    try:
        raw = read_json(path)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        log.warning("%s illisible ou abîmé (%s) : copie de secours", Path(path).name, exc)
        raw = read_previous_json(path)
    if not isinstance(raw, dict):
        return {}
    return {k: v for k, v in raw.items() if isinstance(k, str) and isinstance(v, str)}


def _read_refused_file(root: Path) -> tuple[dict[str, str], set[str]]:
    """({chemin : empreinte} des refusés, chemins refusés parce que la voix a été renommée ou
    rangée ailleurs par le joueur). Jamais de plantage. Fichier absent : rien. Abîmé (coupure
    de courant) ou illisible : sa copie de secours ; à défaut, les voix de GitHub retrouvées
    dans la corbeille (sinon elles reviendraient toutes au prochain lancement)."""
    path = Path(root) / REFUSED_FILE
    try:
        got = _refused_from(read_json(path))
    except FileNotFoundError:
        return {}, set()
    except (OSError, ValueError) as exc:
        log.warning("%s illisible ou abîmé : %s", REFUSED_FILE, exc)
        got = None
    if got is not None:
        return got
    backup = _refused_from(read_previous_json(path))
    if backup is not None:
        log.warning("Sons refusés repris de %s", previous_path(path).name)
        return backup
    found = _refused_from_trash(root)
    log.warning("Sons refusés retrouvés dans la corbeille : %d", len(found))
    return found, set()


def read_refused(root: Path) -> dict[str, str]:
    """Sons GitHub refusés par le joueur : {chemin relatif : empreinte Git du son}.

    (Supprimés, ou renommés / rangés ailleurs : leur ancien chemin ne doit pas revenir.)
    Fichier absent, abîmé ou illisible : rien de refusé (jamais de plantage).
    """
    return _read_refused_file(root)[0]


def read_deleted(root: Path) -> dict[str, str]:
    """Les refusés que le joueur a vraiment supprimés (pas ceux qu'il a renommés ou rangés
    ailleurs : ils existent encore sous un autre nom). « Tout remettre » les fait revenir."""
    refused, moved = _read_refused_file(root)
    return {k: v for k, v in refused.items() if k not in moved}


def update_refused(root: Path, add: dict[str, str] | None = None,
                   drop: Any = (), clear: bool = False, moved: bool = False) -> dict[str, str]:
    """Ajoute / retire des sons refusés (écriture atomique). Lève ``LibraryError`` si le
    fichier ne peut pas être écrit : alors rien n'a changé.

    ``moved`` : les sons ajoutés existent encore sous un autre nom (renommés, rangés ailleurs).
    ``clear`` oublie les sons supprimés, PAS ceux-là (sinon ils reviendraient en double).
    """
    root = Path(root)
    add = dict(add or {})
    with _REFUSED_LOCK:
        before, before_moved = _read_refused_file(root)
        refused = {k: v for k, v in before.items() if k in before_moved} if clear else dict(before)
        refused.update(add)
        kept = set(before_moved) | set(add) if moved else set(before_moved) - set(add)
        for rel in drop:
            refused.pop(rel, None)
        kept &= set(refused)
        if refused == before and kept == before_moved:
            return refused
        path = root / REFUSED_FILE
        try:
            root.mkdir(parents=True, exist_ok=True)
            if refused:
                data: dict[str, Any] = {"version": 1,
                                        "sounds": {k: refused[k] for k in sorted(refused)}}
                if kept:
                    data["moved"] = sorted(kept)
                # à côté, forcé sur le disque, version d'avant gardée, puis remplacement
                write_safely(path, json.dumps(data, indent=1, ensure_ascii=False).encode("utf-8"))
            else:
                path.unlink(missing_ok=True)
                previous_path(path).unlink(missing_ok=True)
        except OSError as exc:
            raise LibraryError(f"Impossible d'enregistrer le réglage ({exc.strerror or exc}).") from exc
        return refused


# ---------------------------------------------------------------- bibliothèque
class SoundLibrary:
    """Sons rangés en ``sons/<nation>/<événement>/*.wav`` (+ ``common`` en secours)."""

    def __init__(self, root: Path):
        self._lock = threading.RLock()
        self._cache: collections.OrderedDict[tuple[str, int, int], dict[str, Any]] = (
            collections.OrderedDict())
        self._last: dict[tuple[str, str], Path] = {}
        self._probe_cache: dict[str, tuple[tuple[int, int], float, str]] = {}
        self._broken: dict[str, tuple[tuple[int, int], str]] = {}
        self._reported: set[str] = set()
        self._meta: dict[str, dict[str, Any]] = {}
        self._github: dict[str, str] = {}
        self._github_stamp: tuple[int, int] | None = None
        self.meta_error: str | None = None
        self._meta_unread = False  # library.json existe mais n'a pas pu être lu
        self._root = Path(root)
        self._load_meta()

    # ------------------------------------------------------------ dossier racine
    @property
    def root(self) -> Path:
        return self._root

    @root.setter
    def root(self, value: Path) -> None:
        with self._lock:
            changed = Path(value) != self._root
            self._root = Path(value)
            if changed:
                self._cache.clear()
                self._last.clear()
                self._probe_cache.clear()
                self._broken.clear()
                self._reported.clear()
                self._github_stamp = None
                self._load_meta()

    @property
    def trash_dir(self) -> Path:
        return self._root / TRASH

    def _rel(self, path: Path | str) -> str:
        """Chemin relatif au dossier de sons (posix). Refuse tout ce qui en sort."""
        p = Path(path)
        if not p.is_absolute():
            p = self._root / p
        try:
            rel = Path(os.path.abspath(p)).relative_to(os.path.abspath(self._root))
            # un lien qui pointe ailleurs ne doit pas non plus faire sortir du dossier
            p.resolve().relative_to(self._root.resolve())
        except ValueError:
            raise LibraryError("Ce fichier n'est pas dans ton dossier de sons : "
                               "je n'y touche pas.") from None
        if not rel.parts:
            raise LibraryError("Ce n'est pas un son.")
        return rel.as_posix()

    def _sound_rel(self, path: Path | str, *, in_trash: bool | None = False) -> tuple[Path, str]:
        """Vérifie que ``path`` est un son existant de la bibliothèque (ou de la corbeille)."""
        rel = self._rel(path)
        full = self._root / rel
        trashed = rel.split("/", 1)[0] == TRASH
        if in_trash is not None and trashed != in_trash:
            raise LibraryError("Ce son est dans la corbeille." if trashed
                               else "Ce son n'est pas dans la corbeille.")
        if not full.is_file():
            raise LibraryError(f"Son introuvable : {full.name}")
        if full.suffix.lower() not in AUDIO_EXTS:
            raise LibraryError(f"Ce n'est pas un son : {full.name}")
        return full, rel

    def _folder(self, nation: str, event: str) -> Path:
        if nation == PADS:
            return self._root / PADS
        if nation != COMMON and nation not in NATIONS:
            raise LibraryError(f"Nation inconnue : « {nation} ».")
        return self._root / nation / _safe_folder(event, "Événement")

    # ------------------------------------------------------------ réglages par son
    def _load_meta(self) -> None:
        self._meta = {}
        self.meta_error = None
        self._meta_unread = False
        path = self._root / META_FILE
        try:
            raw = read_json(path)
            sounds = raw["sounds"] if isinstance(raw, dict) else None
            if not isinstance(sounds, dict):
                raise ValueError("format inattendu")
        except FileNotFoundError:
            return
        except (ValueError, KeyError) as exc:
            previous = read_previous_json(path)
            sounds = previous.get("sounds") if isinstance(previous, dict) else None
            if not isinstance(sounds, dict):
                self._meta_damaged(path, exc)
                return
            # coupure de courant pendant une sauvegarde : la version d'avant, sans rien dire
            log.warning("library.json abîmé (%s) : repris de %s", exc, previous_path(path).name)
            try:
                shutil.copyfile(path, path.with_name("library.abime.json"))
            except OSError:
                pass
        except OSError as exc:  # illisible pour l'instant : le fichier est peut-être bon
            log.warning("library.json illisible : %s", exc)
            self._meta_unread = True
            self.meta_error = ("Je n'arrive pas à lire les réglages de tes sons (volume, "
                               "désactivés) : relance l'appli. D'ici là, ils sont comme neufs.")
            return
        github = self._github_files()
        for rel, item in sounds.items():
            if not isinstance(rel, str) or not isinstance(item, dict):
                continue
            parts = rel.split("/")
            if rel.startswith("/") or ".." in parts or "" in parts or "\\" in rel:
                continue  # clé qui ne désigne pas un fichier du dossier de sons
            try:
                # son disparu : un futur son du même nom ne doit pas en hériter. Sauf un son de
                # GitHub (effacé à la main) : la synchro va le remettre, il doit rester décoché
                if not (self._root / rel).is_file() and rel not in github:
                    continue
            except (OSError, ValueError):
                continue
            clean: dict[str, Any] = {}
            if item.get("enabled") is False:
                clean["enabled"] = False
            vol = item.get("volume")
            if is_number(vol):
                vol = float(min(VOLUME_MAX, max(0.0, vol)))
                if vol != 1.0:
                    clean["volume"] = vol
            if clean:
                self._meta[rel] = clean

    def _meta_damaged(self, path: Path, exc: Exception) -> None:
        log.warning("library.json abîmé : %s", exc)
        self.meta_error = ("Les réglages de tes sons (volume, désactivés) étaient abîmés : "
                           "ils repartent de zéro.")
        try:  # on garde l'ancien fichier de côté
            shutil.copyfile(path, path.with_name("library.abime.json"))
        except OSError:
            self._meta_unread = True  # il sera mis de côté avant la première écriture

    def _save_meta(self) -> None:
        path = self._root / META_FILE
        data = {"version": 1, "sounds": {k: self._meta[k] for k in sorted(self._meta)}}
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            if self._meta_unread and path.exists():
                # l'ancien fichier n'a pas pu être lu : on le met de côté au lieu de l'écraser
                os.replace(path, path.with_name("library.abime.json"))
            # à côté, forcé sur le disque, version d'avant gardée, puis remplacement
            write_safely(path, json.dumps(data, indent=1, ensure_ascii=False).encode("utf-8"))
            self._meta_unread = False
        except OSError as exc:
            raise LibraryError(f"Impossible d'enregistrer le réglage ({exc.strerror or exc}).") from exc

    def _set_meta(self, rel: str, **values: Any) -> None:
        before = self._meta.get(rel)
        item = dict(before or {})
        item.update(values)
        if item.get("enabled", True) is True:
            item.pop("enabled", None)
        if item.get("volume", 1.0) == 1.0:
            item.pop("volume", None)
        if item:
            self._meta[rel] = item
        else:
            self._meta.pop(rel, None)
        try:
            self._save_meta()
        except LibraryError:  # rien n'est enregistré : on ne fait pas croire le contraire
            if before is None:
                self._meta.pop(rel, None)
            else:
                self._meta[rel] = before
            raise

    def _move_meta(self, old_rel: str, new_rel: str) -> None:
        """Les réglages suivent un fichier DÉJÀ déplacé (ne lève jamais : le son a bougé)."""
        item = self._meta.pop(old_rel, None)
        stale = self._meta.pop(new_rel, None)  # restes d'un ancien son du même nom
        if item is not None:
            self._meta[new_rel] = item
        if item is None and stale is None:
            return
        try:
            self._save_meta()
        except LibraryError as exc:
            log.warning("Réglages du son non enregistrés (%s) : %s", new_rel, exc)

    def _fresh_meta(self, rel: str) -> None:
        """Un nouveau son n'hérite pas des réglages d'un ancien fichier du même nom."""
        if self._meta.pop(rel, None) is not None:
            try:
                self._save_meta()
            except LibraryError as exc:
                log.warning("Réglages du son non enregistrés (%s) : %s", rel, exc)

    def _github_files(self) -> dict[str, str]:
        """{chemin relatif : empreinte Git} des sons gérés par la synchro GitHub.

        Sans les refusés : la synchro n'y touche plus (un son à toi posé à cet endroit, par
        exemple la version modifiée d'une voix « remplacée » dans l'éditeur, est à toi).
        """
        path, refused_path = self._root / GITHUB_MANIFEST, self._root / REFUSED_FILE
        try:
            stamp: Any = _stamp(path)
        except OSError:
            self._github, self._github_stamp = {}, None
            return self._github
        try:
            stamp = (stamp, _stamp(refused_path))
        except OSError:
            stamp = (stamp, None)
        if stamp != self._github_stamp:
            github: dict[str, Any] = dict(_read_manifest_file(path))
            refused = read_refused(self._root) if stamp[1] is not None else {}
            self._github = {k: v for k, v in github.items() if k not in refused}
            self._github_stamp = stamp
        return self._github

    def _refuse(self, rel: str, moved: bool = False) -> bool:
        """Note un son GitHub comme refusé AVANT de le déplacer (``LibraryError`` sinon : rien
        n'a bougé). Faux si ce n'est pas un son de GitHub. ``moved`` : renommé / rangé
        ailleurs (il existe encore : « Tout remettre » ne doit pas le faire revenir en double)."""
        sha = self._github_files().get(rel)
        if sha is None:
            return False
        update_refused(self._root, add={rel: str(sha)}, moved=moved)
        return True

    def _unrefuse(self, rel: str) -> None:
        try:
            update_refused(self._root, drop=[rel])
        except LibraryError as exc:
            log.warning("Son GitHub encore refusé (%s) : %s", rel, exc)

    def refused_count(self) -> int:
        """Nombre de sons GitHub que le joueur a supprimés (la synchro ne les remet pas).

        Sans ceux qu'il a renommés ou rangés ailleurs : ils sont encore là, sous un autre nom.
        """
        return len(read_deleted(self._root))

    def forget_refused(self) -> int:
        """Oublie les sons supprimés : la prochaine récupération remet ces voix. Renvoie leur
        nombre. (Les voix renommées ou rangées ailleurs restent refusées à leur ancien nom.)"""
        with self._lock:
            n = len(read_deleted(self._root))
            if n:
                update_refused(self._root, clear=True)
            return n

    def is_enabled(self, path: Path | str) -> bool:
        with self._lock:
            try:
                return self._meta.get(self._rel(path), {}).get("enabled", True)
            except LibraryError:
                return True

    def volume_of(self, path: Path | str) -> float:
        """Volume propre au son (1.0 pour un fichier hors de la bibliothèque)."""
        with self._lock:
            try:
                return float(self._meta.get(self._rel(path), {}).get("volume", 1.0))
            except LibraryError:
                return 1.0

    def source_of(self, path: Path | str) -> str:
        """« github » si la synchro GitHub gère ce fichier, sinon « local »."""
        with self._lock:
            try:
                return "github" if self._rel(path) in self._github_files() else "local"
            except LibraryError:
                return "local"

    def set_enabled(self, path: Path | str, enabled: bool) -> None:
        with self._lock:
            _, rel = self._sound_rel(path)
            self._set_meta(rel, enabled=bool(enabled))

    def set_volume(self, path: Path | str, volume: float) -> float:
        """Volume du son, ramené entre 0 et VOLUME_MAX (1,5). Renvoie la valeur gardée."""
        if not is_number(volume):
            raise LibraryError("Volume invalide.")
        volume = float(min(VOLUME_MAX, max(0.0, volume)))
        with self._lock:
            _, rel = self._sound_rel(path)
            self._set_meta(rel, volume=volume)
        return volume

    # ------------------------------------------------------------ fichiers lisibles ?
    def _probe(self, path: Path) -> tuple[float, str]:
        """(durée, erreur) d'un fichier ; résultat gardé tant que le fichier ne change pas."""
        key = str(path)
        try:
            stamp = _stamp(path)
        except OSError:
            return 0.0, "Fichier introuvable."
        with self._lock:
            broken = self._broken.get(key)
            if broken and broken[0] == stamp:
                return 0.0, broken[1]
            cached = self._probe_cache.get(key)
            if cached and cached[0] == stamp:
                return cached[1], cached[2]
        duration, error = 0.0, ""
        if sf is None:
            error = "La lecture des sons n'est pas disponible sur ce PC."
        elif stamp[1] == 0:
            error = "Fichier vide."
        else:
            try:
                info = sf.info(str(path))
                duration = info.frames / float(info.samplerate) if info.samplerate else 0.0
                if info.frames <= 0:
                    error = "Fichier vide."
                elif duration > MAX_SECONDS:
                    error = f"Son trop long (plus de {int(MAX_SECONDS // 60)} minutes)."
                elif (info.channels > MAX_CHANNELS or info.samplerate > MAX_RATE
                      or info.frames * info.channels > MAX_SAMPLES):
                    error = TOO_HEAVY
            except Exception:  # soundfile lève des erreurs variées selon le format
                error = "Fichier illisible (abîmé ou format non reconnu)."
        with self._lock:
            self._probe_cache[key] = (stamp, duration, error)
            if error:
                self._broken[key] = (stamp, error)
            else:
                self._broken.pop(key, None)
        return duration, error

    def check(self, path: Path | str) -> str:
        """Message d'erreur simple si le fichier est illisible, sinon chaîne vide."""
        return self._probe(Path(path))[1]

    def problems(self) -> dict[Path, str]:
        """Fichiers illisibles rencontrés (toujours présents et inchangés) -> raison."""
        out: dict[Path, str] = {}
        with self._lock:
            items = list(self._broken.items())
        for key, (stamp, message) in items:
            try:
                if _stamp(Path(key)) == stamp:
                    out[Path(key)] = message
            except OSError:
                continue
        return out

    def new_problems(self) -> list[tuple[Path, str]]:
        """Problèmes pas encore signalés (chaque fichier n'est renvoyé qu'une fois)."""
        out = []
        for path, message in self.problems().items():
            with self._lock:
                if str(path) in self._reported:
                    continue
                self._reported.add(str(path))
            out.append((path, message))
        return out

    # ------------------------------------------------------------ listes
    @staticmethod
    def _audio_files(folder: Path) -> list[Path]:
        try:
            return sorted((p for p in folder.iterdir()
                           if p.suffix.lower() in AUDIO_EXTS and not p.name.startswith(".")
                           and p.is_file()), key=lambda p: p.name.lower())
        except OSError:
            return []

    @staticmethod
    def _subdirs(folder: Path) -> list[Path]:
        try:
            return sorted(p for p in folder.iterdir() if p.is_dir() and not p.name.startswith("."))
        except OSError:
            return []

    def _playable(self, folder: Path) -> list[Path]:
        with self._lock:
            return [p for p in self._audio_files(folder)
                    if self._meta.get(p.relative_to(self._root).as_posix(), {}).get("enabled", True)
                    and not self._probe(p)[1]]

    def files(self, nation: str | None, event: str) -> list[Path]:
        """Sons jouables (activés, lisibles) de la nation, sinon ceux de ``common``."""
        for folder in ([nation] if nation else []) + [COMMON]:
            result = self._playable(self._root / folder / event)
            if result:
                return result
        return []

    def counts(self, enabled_only: bool = False) -> dict[str, dict[str, int]]:
        """Nombre de sons par dossier de nation et par événement."""
        out: dict[str, dict[str, int]] = {}
        for nation_dir in self._subdirs(self._root):
            if nation_dir.name == PADS:
                continue
            for ev_dir in self._subdirs(nation_dir):
                n = len(self._playable(ev_dir) if enabled_only else self._audio_files(ev_dir))
                out.setdefault(nation_dir.name, {})[ev_dir.name] = n
        return out

    def counts_both(self) -> tuple[dict[str, dict[str, int]], dict[str, dict[str, int]]]:
        """(``counts()``, ``counts(enabled_only=True)``) en UN seul passage dans les dossiers.

        Pour l'interface, qui recompte toutes les quelques secondes : un passage au lieu de deux.
        """
        every: dict[str, dict[str, int]] = {}
        ready: dict[str, dict[str, int]] = {}
        for nation_dir in self._subdirs(self._root):
            if nation_dir.name == PADS:
                continue
            for ev_dir in self._subdirs(nation_dir):
                files = self._audio_files(ev_dir)
                with self._lock:
                    n = sum(1 for p in files
                            if self._meta.get(p.relative_to(self._root).as_posix(), {}).get("enabled", True)
                            and not self._probe(p)[1])
                every.setdefault(nation_dir.name, {})[ev_dir.name] = len(files)
                ready.setdefault(nation_dir.name, {})[ev_dir.name] = n
        return every, ready

    def _entry(self, path: Path, nation: str, event: str) -> SoundEntry:
        rel = path.relative_to(self._root).as_posix()
        meta = self._meta.get(rel, {})
        duration, error = self._probe(path)
        return SoundEntry(path=path, nation=nation, event=event, name=path.stem,
                          enabled=meta.get("enabled", True), volume=float(meta.get("volume", 1.0)),
                          source="github" if rel in self._github_files() else "local",
                          duration=duration, error=error)

    def entries(self, nation: str | None = None, event: str | None = None) -> list[SoundEntry]:
        """Tous les sons (activés ou non, lisibles ou non). ``nation="pads"`` : sons des boutons.

        Sans ``nation`` : toutes les nations + ``common`` (pas les pads ni la corbeille).
        """
        out: list[SoundEntry] = []
        with self._lock:
            if nation == PADS:
                return [self._entry(p, PADS, "") for p in self._audio_files(self._root / PADS)]
            if nation:
                nation_dirs = [self._root / nation]
            else:
                order = {name: i for i, name in enumerate(list(NATIONS) + [COMMON])}
                nation_dirs = sorted((d for d in self._subdirs(self._root) if d.name != PADS),
                                     key=lambda d: (order.get(d.name, len(order)), d.name))
            for nation_dir in nation_dirs:
                ev_dirs = [nation_dir / event] if event else self._subdirs(nation_dir)
                for ev_dir in ev_dirs:
                    out.extend(self._entry(p, nation_dir.name, ev_dir.name)
                               for p in self._audio_files(ev_dir))
        return out

    def entry(self, path: Path | str) -> SoundEntry:
        """La fiche d'un son de la bibliothèque."""
        with self._lock:
            full, rel = self._sound_rel(path)
            parts = rel.split("/")
            if parts[0] == PADS:
                return self._entry(full, PADS, "")
            return self._entry(full, parts[0], parts[1] if len(parts) > 2 else "")

    def pick(self, nation: str | None, event: str) -> Path | None:
        """Un son jouable au hasard ; jamais deux fois le même d'affilée."""
        files = self.files(nation, event)
        if not files:
            return None
        key = (nation or "", event)
        with self._lock:
            choices = [f for f in files if f != self._last.get(key)] or files
            choice = random.choice(choices)
            self._last[key] = choice
        return choice

    # ------------------------------------------------------------ lecture
    def load(self, path: Path, rate: int, channels: int) -> np.ndarray:
        """Son prêt à jouer (float32, ``rate`` Hz, ``channels`` canaux), volume du son appliqué.

        Relu si le fichier a changé sur le disque. Lève ``LibraryError`` s'il est illisible.
        """
        path = Path(path)
        key = (str(path), int(rate), int(channels))
        try:
            stamp = _stamp(path)
        except OSError:
            raise LibraryError(f"Son introuvable : {path.name}") from None
        volume = self.volume_of(path)
        with self._lock:
            item = self._cache.get(key)
            if item is not None and item["stamp"] == stamp:
                self._cache.move_to_end(key)
                if item["volume"] != volume:
                    item["volume"] = volume
                    item["out"] = self._scaled(item["base"], volume)
                return item["out"]
        _, error = self._probe(path)
        if error:
            raise LibraryError(f"{path.name} : {error}")
        try:
            data, src_rate = sf.read(str(path), dtype="float32", always_2d=True)
            if not np.isfinite(data).all():
                np.nan_to_num(data, copy=False, nan=0.0, posinf=1.0, neginf=-1.0)
            if data.shape[1] > channels:  # d'abord moins de pistes, puis la fréquence
                base = resample(fit_channels(data, channels), src_rate, rate)
            else:  # (l'inverse : la copie en plus de pistes se fait sur le son final)
                base = fit_channels(resample(data, src_rate, rate), channels)
            del data
            base = np.ascontiguousarray(base)
            item = {"stamp": stamp, "base": base, "volume": volume,
                    "out": self._scaled(base, volume)}
        except MemoryError as exc:  # pas assez de mémoire : ce son ne sera plus tiré au sort
            with self._lock:
                self._broken[str(path)] = (stamp, TOO_HEAVY)
            raise LibraryError(f"{path.name} : {TOO_HEAVY[0].lower()}{TOO_HEAVY[1:]}") from exc
        except Exception as exc:
            with self._lock:
                self._broken[str(path)] = (stamp, "Fichier illisible (abîmé ou format non reconnu).")
            raise LibraryError(f"{path.name} : fichier illisible (abîmé ou format non reconnu).") from exc
        with self._lock:
            self._cache[key] = item
            self._cache.move_to_end(key)
            total = sum(self._bytes(i) for i in self._cache.values())
            while total > CACHE_BYTES and len(self._cache) > 1:
                _, old = self._cache.popitem(last=False)
                total -= self._bytes(old)
        return item["out"]

    @staticmethod
    def _bytes(item: dict[str, Any]) -> int:
        """Mémoire prise par un son du cache : la copie au volume réglé compte aussi."""
        base, out = item["base"], item["out"]
        return base.nbytes + (0 if out is base else out.nbytes)

    @staticmethod
    def _scaled(base: np.ndarray, volume: float) -> np.ndarray:
        if volume == 1.0:
            return base
        out = base * np.float32(volume)
        return np.ascontiguousarray(soft_limit(out) if volume > 1.0 else out)

    def clear_cache(self) -> None:
        with self._lock:
            self._cache.clear()
            self._probe_cache.clear()
            self._broken.clear()
            self._reported.clear()
            self._github_stamp = None

    # ------------------------------------------------------------ ajouter
    def add_file(self, src: Path, nation: str, event: str, name: str | None = None) -> Path:
        """Copie un fichier son dans la bibliothèque (jamais d'écrasement : nom, nom_2…).

        Le même fichier ajouté une deuxième fois dans le dossier d'une nation (même son, même
        nom aux numéros près : « gap », « gap_2 », « gap (1) ») est refusé, il serait tiré au
        sort deux fois plus souvent : ``LibraryError``. (Les boutons, eux, peuvent jouer le même
        son : pas de contrôle pour ``pads``.)
        """
        src = Path(src)
        if not src.is_file():
            raise LibraryError(f"Fichier introuvable : {src.name}")
        ext = src.suffix.lower()
        if ext not in AUDIO_EXTS:
            raise LibraryError(f"{src.name} : ce type de fichier n'est pas un son reconnu "
                               "(il faut du wav, mp3, ogg ou flac).")
        _, error = self._probe(src)
        if error:
            with self._lock:  # un fichier hors bibliothèque n'a pas à rester dans la liste
                self._broken.pop(str(src), None)
                self._probe_cache.pop(str(src), None)
            raise LibraryError(f"{src.name} : {error}")
        folder = self._folder(nation, event)
        stem = safe_stem(strip_audio_ext(name) if name else src.stem)
        twin = None if nation == PADS else self._same_file_in(folder, src, stem)
        if twin is not None:
            raise LibraryError(f"« {twin.stem} » est déjà là : je ne l'ajoute pas une deuxième fois.")
        with self._lock:
            try:
                folder.mkdir(parents=True, exist_ok=True)
                dest = unique_path(folder, stem, ext)
                tmp = folder / f".{uuid.uuid4().hex[:8]}.part"
                try:
                    shutil.copyfile(src, tmp)
                    tmp.replace(dest)
                finally:
                    tmp.unlink(missing_ok=True)
            except OSError as exc:
                raise LibraryError(f"Impossible de copier {src.name} ({exc.strerror or exc}).") from exc
            self._fresh_meta(dest.relative_to(self._root).as_posix())
        return dest

    def _same_file_in(self, folder: Path, src: Path, stem: str) -> Path | None:
        """Un son du dossier déjà ajouté depuis ``src`` : même nom aux numéros près (« gap »,
        « gap_2 », « gap (1) ») et mêmes octets. (Un son identique sous un tout autre nom est
        un choix du joueur : il reste permis.)"""
        def base(name: str) -> str:
            return re.sub(r"(_\d{1,4}| \(\d{1,4}\))$", "", name).strip().casefold()

        wanted = base(stem)
        try:
            size = src.stat().st_size
        except OSError:
            return None
        for path in self._audio_files(folder):
            try:
                if (base(path.stem) == wanted and path.stat().st_size == size
                        and filecmp.cmp(src, path, shallow=False)):
                    return path
            except OSError:
                continue
        return None

    def add_array(self, x: np.ndarray, sr: int, nation: str, event: str, name: str) -> Path:
        """Enregistre un son (tableau numpy) en wav dans la bibliothèque."""
        if sf is None:
            raise LibraryError("L'enregistrement des sons n'est pas disponible sur ce PC.")
        data = as_float_audio(x)
        if len(data) == 0:
            raise LibraryError("Le son est vide : rien à enregistrer.")
        if not valid_rate(sr):
            raise LibraryError("Fréquence du son invalide.")
        if len(data) / float(sr) > MAX_SECONDS:
            raise LibraryError(f"Son trop long (plus de {int(MAX_SECONDS // 60)} minutes).")
        folder = self._folder(nation, event)
        stem = safe_stem(strip_audio_ext(name) if isinstance(name, str) else "")
        with self._lock:
            try:
                folder.mkdir(parents=True, exist_ok=True)
                # save_clip ne remplace jamais rien (nom_2… si le nom vient d'être pris ailleurs)
                dest = clips.save_clip(unique_path(folder, stem, ".wav"), data, int(sr),
                                       overwrite=False)
            except clips.ClipError as exc:
                raise LibraryError(str(exc)) from exc
            except OSError as exc:
                raise LibraryError(f"Impossible d'enregistrer le son ({exc.strerror or exc}).") from exc
            self._fresh_meta(dest.relative_to(self._root).as_posix())
        return dest

    # ------------------------------------------------------------ corbeille
    def remove(self, path: Path | str) -> Path:
        """« Supprime » un son : il part dans ``sounds/.corbeille/`` (récupérable).

        Renvoie son nouveau chemin dans la corbeille. Un son venu de GitHub y part aussi, et
        son chemin est noté dans les refusés : la synchro ne le remet pas.
        """
        with self._lock:
            full, rel = self._sound_rel(path)
            try:
                refused = self._refuse(rel)
            except LibraryError as exc:
                why = str(exc)
                raise LibraryError(f"Impossible de mettre {full.name} à la corbeille : "
                                   f"{why[:1].lower()}{why[1:]}") from exc
            target_dir = (self.trash_dir / rel).parent
            try:
                target_dir.mkdir(parents=True, exist_ok=True)
                dest = unique_path(target_dir, full.stem, full.suffix)
                full.rename(dest)
            except OSError as exc:
                if refused:
                    self._unrefuse(rel)
                raise LibraryError(
                    f"Impossible de mettre {full.name} à la corbeille ({exc.strerror or exc}).") from exc
            self._forget(full)
            self._move_meta(rel, dest.relative_to(self._root).as_posix())
            return dest

    def trash(self) -> list[Path]:
        """Sons dans la corbeille (triés par dossier puis par nom)."""
        try:
            found = [p for p in self.trash_dir.rglob("*")
                     if p.is_file() and p.suffix.lower() in AUDIO_EXTS]
        except OSError:
            return []
        return sorted(found, key=lambda p: p.relative_to(self.trash_dir).as_posix().lower())

    def restore(self, path: Path | str) -> Path:
        """Remet un son de la corbeille à sa place (nom_2 si la place est prise).

        Un son GitHub remis à sa place n'est plus refusé : la synchro s'en occupe de nouveau.
        Pour un son GitHub désactivé hors de la corbeille (anciennes versions) : le réactive.
        """
        with self._lock:
            full, rel = self._sound_rel(path, in_trash=None)
            parts = rel.split("/")
            if parts[0] != TRASH:
                if not self._meta.get(rel, {}).get("enabled", True):
                    self._set_meta(rel, enabled=True)
                    return full
                raise LibraryError("Ce son n'est pas dans la corbeille.")
            target_dir = self._root.joinpath(*parts[1:-1]) if len(parts) > 2 else self._root / COMMON / "reload"
            try:
                target_dir.mkdir(parents=True, exist_ok=True)
                dest = unique_path(target_dir, full.stem, full.suffix)
                full.rename(dest)
            except OSError as exc:
                raise LibraryError(f"Impossible de récupérer {full.name} ({exc.strerror or exc}).") from exc
            self._forget(full)
            new_rel = dest.relative_to(self._root).as_posix()
            self._move_meta(rel, new_rel)
            place = "/".join(parts[1:])
            if new_rel == place:  # revenu à sa place exacte
                self._unrefuse(new_rel)
            elif place in (deleted := read_deleted(self._root)):
                # revenu à côté (la place était prise) : la voix existe de nouveau, sous un autre
                # nom ; son ancien nom reste refusé, même après « Tout remettre »
                try:
                    update_refused(self._root, add={place: deleted[place]}, moved=True)
                except LibraryError as exc:
                    log.warning("Son GitHub refusé non mis à jour (%s) : %s", place, exc)
            return dest

    def moved_to_trash(self, old: Path | str, new: Path | str) -> None:
        """La synchro GitHub a mis un son à toi à la corbeille (fichier DÉJÀ déplacé).

        Ses réglages (volume, désactivé) le suivent : le son de GitHub qui prend sa place
        arrive neuf, et le tien les retrouve si tu le récupères. Ne lève jamais.
        """
        with self._lock:
            try:
                old_rel, new_rel = self._rel(old), self._rel(new)
            except LibraryError:
                return
            for path in (Path(old), self._root / old_rel):
                self._forget(path)
            self._move_meta(old_rel, new_rel)

    # ------------------------------------------------------------ renommer / déplacer
    def rename(self, path: Path | str, new_name: str) -> Path:
        """Renomme un son (l'extension est gardée). ``NameTaken`` si le nom est déjà pris.

        Son venu de GitHub : il devient un son à toi, l'ancien chemin est refusé.
        """
        with self._lock:
            full, rel = self._sound_rel(path)
            if (not isinstance(new_name, str)
                    or not safe_stem(strip_audio_ext(new_name), fallback="")):
                raise LibraryError("Donne un nom au son.")
            stem = safe_stem(strip_audio_ext(new_name))
            dest = full.with_name(stem + full.suffix)
            if dest.name == full.name:
                return full
            # seule la casse change ? (vrai sous Windows ; sous Linux « TIR.wav » peut être
            # un AUTRE fichier, qu'il ne faut surtout pas écraser)
            same_file = dest.name.lower() == full.name.lower() and (
                not dest.exists() or os.path.samefile(dest, full))
            if not same_file and dest.name.lower() in _names_in(full.parent):
                raise NameTaken(f"Le nom « {stem} » est déjà pris dans ce dossier.")
            return self._relocate(full, rel, dest)

    def move(self, path: Path | str, nation: str, event: str) -> Path:
        """Range un son dans une autre nation / un autre événement (nom_2 si le nom est pris).

        Son venu de GitHub : il devient un son à toi, l'ancien chemin est refusé.
        """
        with self._lock:
            full, rel = self._sound_rel(path)
            folder = self._folder(nation, event)
            if os.path.abspath(folder) == os.path.abspath(full.parent):
                return full
            try:
                folder.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise LibraryError(f"Impossible de créer le dossier ({exc.strerror or exc}).") from exc
            return self._relocate(full, rel, unique_path(folder, full.stem, full.suffix))

    def _relocate(self, full: Path, rel: str, dest: Path) -> Path:
        new_rel = dest.relative_to(self._root).as_posix()
        # un son GitHub est d'abord refusé à son ancien chemin, sinon la synchro le
        # remettrait : il existerait en double (si ce n'est pas possible, rien ne bouge)
        refused = self._refuse(rel, moved=True)
        try:
            full.rename(dest)
        except OSError as exc:
            if refused:
                self._unrefuse(rel)
            raise LibraryError(f"Impossible de déplacer {full.name} ({exc.strerror or exc}).") from exc
        self._forget(full)
        self._move_meta(rel, new_rel)
        return dest

    def _forget(self, path: Path) -> None:
        """Oublie tout ce qui était gardé en mémoire pour un fichier qui a bougé."""
        key = str(path)
        for cache_key in [k for k in self._cache if k[0] == key]:
            del self._cache[cache_key]
        self._probe_cache.pop(key, None)
        self._broken.pop(key, None)
        self._reported.discard(key)
        for last_key in [k for k, v in self._last.items() if v == path]:
            del self._last[last_key]
