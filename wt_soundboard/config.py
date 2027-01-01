"""Chargement / sauvegarde de la configuration (config.json dans le dossier des données, voir app_dir)."""

from __future__ import annotations

import copy
import json
import logging
import math
import os
import stat
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from wt_soundboard.nations import COMMON, EVENTS, NATIONS, PADS

log = logging.getLogger(__name__)

# Ctrl, Alt (AltGr compris) et Windows : jamais un raccourci ni une touche de bouton (même liste
# que inputs.MODIFIER_KEYS, vérifiée par les essais ; config n'importe pas inputs)
MODIFIER_KEYS = frozenset({"alt", "alt_l", "alt_r", "alt_gr", "ctrl", "ctrl_l", "ctrl_r",
                           "cmd", "cmd_l", "cmd_r"})
DROPPED_KEYS_TEXT = ("Ctrl, Alt et Windows ne peuvent plus servir de raccourci : je les ai "
                     "retirés de tes touches. Choisis-en une autre dans les Réglages, onglet "
                     "Raccourcis, ou sous le bouton concerné.")

CONFIG_VERSION = 2
READ_TRIES = 3  # config.json verrouillé un instant (antivirus, OneDrive…) : on réessaie
READ_WAIT = 0.1
WRITE_TRIES = 10  # remplacement de config.json refusé un instant (antivirus, OneDrive…) : on réessaie
WRITE_WAIT = 0.05


def replace_retrying(src: Path, dest: Path, tries: int = WRITE_TRIES, wait: float = WRITE_WAIT) -> None:
    """``src.replace(dest)``, réessayé quand Windows refuse un instant (fichier tenu par un antivirus)."""
    for attempt in range(max(1, tries)):
        try:
            src.replace(dest)
            return
        except PermissionError:
            if attempt >= tries - 1:
                raise
            time.sleep(wait)


# ---------------------------------------------------------------- écritures sûres
PREVIOUS_TAG = ".precedent"  # config.json -> config.precedent.json : la version d'avant, lisible


def previous_path(path: Path) -> Path:
    """Copie de secours d'un fichier de réglages : ``config.json`` -> ``config.precedent.json``."""
    path = Path(path)
    return path.with_name(path.stem + PREVIOUS_TAG + path.suffix)


def _readable_json(raw: bytes) -> bool:
    """Vrai si ``raw`` est un fichier de réglages lisible (un objet JSON, pas des zéros)."""
    try:
        return isinstance(json.loads(raw.decode("utf-8-sig")), dict)
    except (ValueError, RecursionError):
        return False


def _write_synced(path: Path, data: bytes) -> None:
    """Écrit ``data`` dans ``path`` et force l'écriture sur le disque (coupure de courant)."""
    with open(path, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())


def clear_read_only(path: Path) -> bool:
    """Retire la marque « lecture seule » de ``path`` (Windows). Vrai si elle y était."""
    try:
        st = os.stat(path)
    except OSError:
        return False
    attrs = getattr(st, "st_file_attributes", None)
    if attrs is not None:
        marked = bool(attrs & getattr(stat, "FILE_ATTRIBUTE_READONLY", 1))
    else:
        marked = not st.st_mode & stat.S_IWUSR
    if not marked:
        return False
    try:
        os.chmod(path, stat.S_IMODE(st.st_mode) | stat.S_IWRITE | stat.S_IREAD)
    except OSError:
        return False
    return True


def _replace_or_unlock(tmp: Path, dest: Path) -> None:
    """``replace_retrying`` ; refusé parce que ``dest`` est en lecture seule : on retire cette
    marque et on réessaie une fois. Encore refusé : ``ReadOnlySettings``."""
    try:
        replace_retrying(tmp, dest)
    except PermissionError as exc:
        if not clear_read_only(dest):
            raise
        log.warning("%s était en lecture seule : marque retirée", dest.name)
        try:
            replace_retrying(tmp, dest)
        except PermissionError as again:
            raise ReadOnlySettings(again.errno, again.strerror, str(dest)) from exc


class ReadOnlySettings(PermissionError):
    """Le fichier de réglages est en lecture seule et la marque n'a pas pu être retirée."""


def keep_previous(path: Path) -> None:
    """Range la version actuelle de ``path`` dans sa copie de secours (``previous_path``),
    seulement si elle se relit bien : une version abîmée ne remplace jamais une bonne copie.
    Ne lève jamais (la copie de secours ne doit pas bloquer la vraie sauvegarde)."""
    path = Path(path)
    backup = previous_path(path)
    try:
        raw = path.read_bytes()
    except OSError:
        return
    if not _readable_json(raw):
        return
    try:
        if backup.read_bytes() == raw:
            return
    except OSError:
        pass
    tmp = backup.with_name(f"{backup.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        _write_synced(tmp, raw)
        _replace_or_unlock(tmp, backup)
    except OSError as exc:
        log.warning("Copie de secours de %s non faite : %s", path.name, exc)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def write_safely(path: Path, data: bytes, *, previous: bool = True) -> None:
    """Écriture sûre d'un fichier de réglages : à côté (``.tmp`` forcé sur le disque), copie de
    secours lisible de la version d'avant (``previous``), puis remplacement (``os.replace``).

    Une coupure à n'importe quel moment laisse soit l'ancien fichier, soit le nouveau, jamais un
    fichier à moitié écrit ou rempli de zéros. Lève ``OSError`` si l'écriture est impossible :
    alors le fichier n'a pas changé.
    """
    path = Path(path)
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        _write_synced(tmp, data)
        if previous:
            keep_previous(path)
        _replace_or_unlock(tmp, path)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def read_previous_json(path: Path) -> Any:
    """La copie de secours de ``path`` (objet JSON), ou None si elle manque ou est abîmée."""
    try:
        raw = previous_path(path).read_bytes()
        loaded = json.loads(raw.decode("utf-8-sig"))
    except (OSError, ValueError, RecursionError):
        return None
    return loaded if isinstance(loaded, dict) else None


DATA_FOLDER = "WT Soundboard"  # dossier des réglages et des sons, dans le profil Windows


def exe_dir() -> Path:
    """Dossier du programme : celui du .exe une fois compilé, sinon celui du code source."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def app_dir(*, frozen: bool | None = None, program: Path | None = None,
            local: str | None = None) -> Path:
    """Dossier des réglages, des sons et du journal.

    L'exe est un seul fichier qu'on peut poser n'importe où (Téléchargements, Bureau…) : ses
    données vont dans ``%LOCALAPPDATA%\\WT Soundboard``, jamais à côté de lui. Exception : un
    dossier où une ancienne version a déjà rangé ``config.json`` à côté de l'exe (version 2.0.0)
    est gardé tel quel, pour ne perdre ni sons ni réglages. Depuis le code source : le dossier
    du code, comme avant.
    """
    if not (getattr(sys, "frozen", False) if frozen is None else frozen):
        return Path(__file__).resolve().parent.parent
    here = program if program is not None else exe_dir()
    root = local if local is not None else (os.environ.get("LOCALAPPDATA", "")
                                            or str(Path.home() / "AppData" / "Local"))
    profile = Path(root) / DATA_FOLDER
    if (here / "config.json").is_file():
        # sauf si le profil a déjà noté ce dossier (repris, ou reprise refusée ou incomplète) :
        # le joueur a posé l'exe « à la place de l'ancien » (LISEZ-MOI), ses sons et réglages à
        # jour sont dans le profil
        if _moved_to(profile, here):
            return profile
        return here
    return profile


def _moved_to(profile: Path, here: Path) -> bool:
    """Vrai si ``profile`` a déjà noté l'ancienne installation ``here`` (reprise réussie,
    incomplète ou refusée) : c'est là que cette version range ce que le joueur a fait depuis."""
    try:
        if Path(profile).resolve() == Path(here).resolve():
            return False
        status, folder = old_install_status(profile, check_folder=False)
        # (réponse « Non », ou reprise incomplète : le joueur a quand même utilisé cette version
        # là-bas ; une reprise à refaire copiera de l'ancien dossier vers le profil)
        return (status in ("done", "retry", "refused") and folder is not None
                and folder.resolve() == Path(here).resolve())
    except (OSError, RuntimeError, ValueError):
        return False


# ce qu'une ancienne installation (2.0.0 : tout à côté de l'exe) range dans son dossier
OLD_INSTALL_FOLDERS = ("sounds", "captures", "calibration")
OLD_INSTALL_MAX_FILES = 20000  # garde-fou : un dossier énorme n'est pas une installation de l'appli
OLD_INSTALL_PREFIX = "wtsoundboard"  # dossiers où l'on regarde un niveau plus bas (zip de la 1.0.0)
MOVED_NOTE = "Tes sons ont déménagé.txt"  # laissé dans l'ancien dossier après une reprise réussie
# (des \n seuls : Windows les écrit en fins de ligne à lui, que le Bloc-notes lit bien)
MOVED_NOTE_TEXT = ("Tes sons et tes réglages de WT Soundboard ont été copiés dans ce dossier :\n"
                   "{data}\n\n"
                   "La nouvelle version les prend là-bas, même si tu la lances depuis ici.\n"
                   "Les sons de ce dossier-ci ne servent plus : garde-les comme copie de secours.\n")


def _known_folders(home: Path | None = None) -> list[Path]:
    """Bureau, Téléchargements, Documents (aussi ceux de OneDrive), là où on pose un exe."""
    places: list[Path] = []
    if home is None and sys.platform.startswith("win"):
        try:  # vrais dossiers de Windows (déplacés vers OneDrive ou un autre disque, par exemple)
            import ctypes
            import uuid as uuid_mod
            from ctypes import wintypes

            class GUID(ctypes.Structure):  # noqa: D106
                _fields_ = [("data", ctypes.c_ubyte * 16)]

            shell32 = ctypes.WinDLL("shell32")  # type: ignore[attr-defined]
            ole32 = ctypes.WinDLL("ole32")  # type: ignore[attr-defined]
            get = shell32.SHGetKnownFolderPath
            get.argtypes = [ctypes.POINTER(GUID), wintypes.DWORD, wintypes.HANDLE,
                            ctypes.POINTER(ctypes.c_wchar_p)]
            ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
            for folder_id in ("B4BFCC3A-DB2C-424C-B029-7FE99A87C641",  # Bureau
                              "374DE290-123F-4565-9164-39C4925E467B",  # Téléchargements
                              "FDD39AD0-238F-46AF-ADB4-6C85480369C7"):  # Documents
                guid = GUID()
                guid.data[:] = uuid_mod.UUID(folder_id).bytes_le
                out = ctypes.c_wchar_p()
                if get(ctypes.byref(guid), 0, None, ctypes.byref(out)) == 0 and out.value:
                    places.append(Path(out.value))
                ole32.CoTaskMemFree(ctypes.cast(out, ctypes.c_void_p))
        except Exception:  # noqa: BLE001 - on se rabat sur les noms habituels
            log.debug("Dossiers de Windows illisibles", exc_info=True)
    root = home if home is not None else Path.home()
    for name in ("Desktop", "Downloads", "Documents", "OneDrive/Desktop", "OneDrive/Bureau",
                 "OneDrive/Documents", "Bureau", "Téléchargements"):
        places.append(root / name)
    unique: list[Path] = []
    for place in places:
        if place not in unique:
            unique.append(place)
    return unique


def _looks_like_old_install(folder: Path) -> bool:
    """config.json + dossier sounds/ à côté d'un WTSoundboard*.exe (version 2.0.0)."""
    try:
        return ((folder / "config.json").is_file() and (folder / "sounds").is_dir()
                and any(p.is_file() for p in folder.glob("WTSoundboard*.exe")))
    except OSError:
        return False


def _candidate_folders(place: Path) -> list[Path]:
    """``place``, ses sous-dossiers directs, et un niveau de plus dans ceux qui s'appellent
    « WTSoundboard… » : le zip de la 1.0.0, extrait par Windows dans Téléchargements\\WTSoundboard,
    range l'exe dans Téléchargements\\WTSoundboard\\WTSoundboard."""
    try:
        subdirs = sorted(p for p in place.iterdir() if p.is_dir())[:500]
    except OSError:
        return [place]
    folders = [place] + subdirs
    for sub in subdirs:
        if not sub.name.casefold().startswith(OLD_INSTALL_PREFIX):
            continue
        try:
            folders += sorted(p for p in sub.iterdir() if p.is_dir())[:50]
        except OSError:
            continue
    return folders


def find_old_install(*, data: Path | None = None, frozen: bool | None = None,
                     places: list[Path] | None = None, program: Path | None = None,
                     again: bool = False) -> Path | None:
    """Dossier d'une ancienne installation à reprendre, sinon None.

    Seulement pour l'exe, et seulement quand le dossier des données de cette version est encore
    vide (pas de config.json) : premier lancement d'un joueur qui avait la 2.0.0, avec ses sons
    et réglages à côté de l'ancien exe, et qui a posé le nouveau ailleurs. Cherche dans le
    Bureau, les Téléchargements et les Documents (et leurs sous-dossiers directs, plus un
    niveau dans les dossiers « WTSoundboard… »). Si plusieurs conviennent : le plus récemment
    utilisé. ``again`` : cherche même si cette version a déjà ses réglages (bouton « Reprendre
    mes sons de l'ancienne version »).
    """
    if not (getattr(sys, "frozen", False) if frozen is None else frozen):
        return None
    data = Path(data) if data is not None else app_dir()
    if (data / "config.json").exists() and not again:
        return None
    skip = {Path(data).resolve(), Path(program or exe_dir()).resolve()}
    found: list[tuple[float, Path]] = []
    for place in (places if places is not None else _known_folders()):
        try:
            if not place.is_dir():
                continue
        except OSError:
            continue
        for folder in _candidate_folders(place):
            try:
                if folder.resolve() in skip or not _looks_like_old_install(folder):
                    continue
                found.append(((folder / "config.json").stat().st_mtime, folder))
            except OSError:
                continue
    if not found:
        return None
    found.sort(key=lambda item: item[0], reverse=True)
    return found[0][1]


def remembered_old_install(data: Path) -> Path | None:
    """L'ancienne installation notée dans ``data/config.json`` (``old_install_dir``), si son
    dossier existe encore ; sinon None. Lecture brute : appelée avant l'ouverture de l'appli."""
    try:
        loaded = json.loads((Path(data) / "config.json").read_text("utf-8-sig"))
        folder = loaded.get("old_install_dir") if isinstance(loaded, dict) else None
        if isinstance(folder, str) and folder.strip() and Path(folder).is_dir():
            return Path(folder)
    except (OSError, ValueError, RecursionError):
        pass
    return None


def _read_raw(path: Path) -> dict[str, Any] | None:
    """Un config.json lu tel quel (objet JSON), ou None s'il manque ou est abîmé."""
    try:
        loaded = json.loads(Path(path).read_bytes().decode("utf-8-sig"))
    except (OSError, ValueError, RecursionError):
        return None
    return loaded if isinstance(loaded, dict) else None


# réglages que l'appli pose seule : ils ne disent rien de ce que le joueur a choisi
_AUTO_KEYS = ("config_version", "first_run_done", "default_pack_done", "last_nation",
              "old_install_dir", "old_install_done", "old_install_refused", "old_install_ids",
              "old_settings_taken", "old_levels_done", "old_levels_todo")


def _player_choices(raw: dict[str, Any]) -> dict[str, Any]:
    """Les réglages d'un config.json qui diffèrent de ceux de départ (choisis par le joueur)."""
    return {k: v for k, v in raw.items()
            if k in DEFAULTS and k not in _AUTO_KEYS and v != DEFAULTS[k]}


def old_install_status(data: Path, *, check_folder: bool = True) -> tuple[str, Path | None]:
    """Où en est la reprise de l'ancienne installation notée dans ``data/config.json`` :

    - ``("", None)`` : aucune ancienne installation notée (ou son dossier a disparu) ;
    - ``("done", dossier)`` : reprise réussie ;
    - ``("refused", dossier)`` : le joueur a répondu « Non » ;
    - ``("retry", dossier)`` : la copie a raté (disque plein…) : à reproposer.

    Réglages écrits par la 2.1.0 (sans ``old_install_done``) : la reprise est jugée réussie si
    on retrouve dans ``data`` au moins un réglage choisi dans l'ancienne version (ou s'il n'y
    avait rien à reprendre) ; sinon elle a raté (ou le joueur a dit « Non ») : à reproposer.
    ``check_folder`` : l'ancien dossier doit encore avoir ses sons (ou sa calibration).
    """
    raw = _read_raw(Path(data) / "config.json")
    folder = raw.get("old_install_dir") if raw else None
    if not isinstance(folder, str) or not folder.strip():
        return "", None
    old = Path(folder)
    try:
        # (son exe peut avoir été mis à la corbeille, ou le dossier choisi à la main : ses
        # réglages et ses sons suffisent)
        if not (old / "config.json").is_file() or (
                check_folder and not any((old / name).is_dir() for name in OLD_INSTALL_FOLDERS)):
            return "", None
    except OSError:
        return "", None
    assert raw is not None
    if raw.get("old_install_done") is True:
        return "done", old
    if raw.get("old_install_refused") is True:
        return "refused", old
    if "old_install_done" in raw:
        return "retry", old
    # config.json de la 2.1.0 : on regarde si les choix de l'ancienne version sont là
    before = _read_raw(old / "config.json")
    if before is None:
        return "done", old  # rien de lisible à reprendre là-bas
    wanted = _player_choices(before)
    for key in ("pads", "templates"):
        if before.get(key):
            wanted[key] = before[key]
    if not wanted:
        return "done", old
    if any(raw.get(key) == value for key, value in wanted.items()):
        return "done", old
    ids = {item.get("id") for key in ("pads", "templates") for item in raw.get(key) or []
           if isinstance(item, dict)}
    if any(isinstance(item, dict) and item.get("id") in ids
           for key in ("pads", "templates") for item in before.get(key) or []):
        return "done", old
    return "retry", old


def note_old_install(data: Path, old: Path, status: str) -> None:
    """Note dans ``data/config.json`` l'ancienne installation et où en est sa reprise
    (``status`` : « done », « refused » ou « retry »). Ne lève jamais."""
    path = Path(data) / "config.json"
    raw = _read_raw(path) if path.exists() else {}
    if raw is None:
        return  # config.json abîmé : l'appli s'en occupe (copie mise de côté)
    raw["old_install_dir"] = str(old)
    raw["old_install_done"] = status == "done"
    raw["old_install_refused"] = status == "refused"
    try:
        Path(data).mkdir(parents=True, exist_ok=True)
        write_safely(path, json.dumps(raw, indent=2, ensure_ascii=False).encode("utf-8"))
    except OSError as exc:
        log.warning("Reprise de l'ancienne installation non notée : %s", exc)


def leave_moved_note(old: Path, data: Path) -> bool:
    """Laisse dans l'ancien dossier un petit texte qui dit où sont les sons (ne lève jamais)."""
    try:
        (Path(old) / MOVED_NOTE).write_text(MOVED_NOTE_TEXT.format(data=data), encoding="utf-8")
        return True
    except OSError:
        return False


def _old_ids(raw: dict[str, Any]) -> set[str]:
    """Numéros (``id``) des boutons et des modèles d'un config.json."""
    return {item["id"] for key in ("pads", "templates")
            for item in (raw.get(key) if isinstance(raw.get(key), list) else [])
            if isinstance(item, dict) and isinstance(item.get("id"), str)}


def _already_taken(old: dict[str, Any], current: dict[str, Any]) -> bool:
    """Vrai si les réglages de l'ancienne version ont déjà été repris ici une fois (noté par
    ``old_settings_taken`` ; réglages écrits avant cette note : un de ses boutons ou modèles est
    déjà là)."""
    if current.get("old_settings_taken") is True:
        return True
    return bool(_old_ids(old) & _old_ids(current))


def merge_old_settings(old: dict[str, Any], current: dict[str, Any]) -> dict[str, Any]:
    """Réglages d'une ancienne installation repris PAR-DESSUS ceux de cette version, sans perdre
    ce que le joueur a déjà changé ici.

    Première reprise : un réglage resté comme au départ prend la valeur de l'ancienne version ;
    un réglage changé ici est gardé. Boutons et modèles : ceux des deux.
    Reprise refaite (déjà reprise une fois : reprise incomplète reproposée, ou bouton des
    Réglages) : tout ce qui est ici est gardé tel quel, même remis comme au départ ; un bouton
    déjà repris puis changé ou supprimé ici ne revient pas. Seuls s'ajoutent les boutons et
    modèles jamais repris (``old_install_ids`` : ceux déjà repris).
    """
    again = _already_taken(old, current)
    merged = dict(old)
    for key, value in current.items():
        if key in ("pads", "templates", "hotkeys", "config_version"):
            continue
        if key in ("first_run_done", "default_pack_done"):
            merged[key] = old.get(key) is True or value is True
        elif key == "last_nation":
            merged[key] = value or old.get(key, "")
        elif again or key not in DEFAULTS or key in _AUTO_KEYS or value != DEFAULTS[key]:
            merged[key] = value
    hotkeys = dict(old.get("hotkeys") or {}) if isinstance(old.get("hotkeys"), dict) else {}
    mine = current.get("hotkeys") if isinstance(current.get("hotkeys"), dict) else {}
    for name, key in mine.items():
        # (un raccourci resté comme au départ et inconnu de l'ancienne version n'est pas noté :
        # Config le remet, sauf s'il vole une touche choisie là-bas)
        if again or key != DEFAULTS["hotkeys"].get(name):
            hotkeys[name] = key
    if "hotkeys" in old or "hotkeys" in current:
        merged["hotkeys"] = hotkeys
    taken = current.get("old_install_ids") if isinstance(current.get("old_install_ids"), list) else []
    taken_ids = {i for i in taken if isinstance(i, str)}
    for key in ("pads", "templates"):
        if key not in old and key not in current:
            continue
        before = [i for i in old.get(key) or [] if isinstance(i, dict)] \
            if isinstance(old.get(key), list) else []
        here = [i for i in current.get(key) or [] if isinstance(i, dict)] \
            if isinstance(current.get(key), list) else []
        by_id = {i.get("id"): i for i in here if i.get("id") is not None}
        items: list[dict[str, Any]] = []  # les boutons de là-bas jamais repris, à leur place
        placed: set[int] = set()
        for item in before:
            if item.get("id") in taken_ids or (again and not isinstance(item.get("id"), str)):
                # déjà repris une fois : changé ou supprimé ici, c'est le choix du joueur (un
                # bouton sans numéro en a reçu un ici : on ne peut pas le reconnaître)
                continue
            item = by_id.get(item.get("id"), item)  # le même bouton des deux côtés : celui d'ici
            if id(item) not in placed:
                placed.add(id(item))
                items.append(item)
        if again:  # reprise refaite : ceux d'ici dans leur ordre, les nouveaux venus à la suite
            merged[key] = here + [i for i in items if i.get("id") not in by_id]
        else:
            merged[key] = items + [i for i in here if id(i) not in placed]
    merged["old_install_ids"] = sorted(taken_ids | _old_ids(old))
    merged["old_settings_taken"] = True
    # (sons de la 2.1.0 qui arrivent : si les sons d'ici ont déjà été remis au niveau commun,
    # seuls les sons copiés seront mesurés, notés dans old_levels_todo par _take_old_settings
    # ou App._note_old_sounds ; un son remis à 100 % par le joueur n'est pas rebaissé. Sinon,
    # old_levels_done reste faux et tout sera mesuré : levels.py)
    versions = [v for v in (old.get("config_version"), current.get("config_version"))
                if isinstance(v, int) and not isinstance(v, bool)]
    if versions and len(versions) == 2:
        merged["config_version"] = min(versions)  # les règles de reprise d'une vieille config jouent
    else:
        merged.pop("config_version", None)
    return merged


def _truncated_copy(src: Path, dest: Path) -> bool:
    """Vrai si ``dest`` est le début de ``src`` (copie coupée net : disque plein…)."""
    try:
        have, want = dest.stat().st_size, src.stat().st_size
        if have >= want:
            return False
        with open(dest, "rb") as a, open(src, "rb") as b:
            return a.read() == b.read(have)
    except OSError:
        return False


def _copy_content(src: Path, dest: Path) -> None:
    """Copie le contenu (pas la marque « lecture seule ») à côté, puis renomme : jamais un
    fichier à moitié copié sous le vrai nom, même si le disque se remplit."""
    import shutil

    tmp = dest.with_name(f".{dest.name}.{uuid.uuid4().hex[:8]}.part")
    try:
        shutil.copyfile(src, tmp)
        try:
            st = src.stat()
            os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns))
        except OSError:
            pass
        os.replace(tmp, dest)
    finally:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def copy_old_install(old: Path, data: Path, with_settings: bool = True,
                     copied_sounds: list[str] | None = None) -> int:
    """Copie (jamais déplace) les réglages et les sons d'une ancienne installation.

    Rien n'est écrasé dans ``data`` (sauf une copie coupée net d'une reprise ratée, recopiée en
    entier) ; l'ancien dossier n'est pas touché. Chaque fichier est copié à côté puis renommé.
    Réglages : ``config.json`` copié s'il n'y en a pas encore ; sinon (reprise refaite après
    une panne) fusionné avec ceux de cette version (``merge_old_settings``). Rend le nombre
    de fichiers copiés. Un son déjà mis à la corbeille ici n'est pas recopié. Disque plein :
    OSError tout de suite. Quelques fichiers illisibles : les autres (et les réglages) sont
    copiés, puis ``PartialCopy`` (une OSError). ValueError si le dossier est énorme.
    ``copied_sounds`` : reçoit les sons copiés (chemin dans le dossier de sons), même en cas
    de ``PartialCopy`` (bouton « Reprendre mes sons… », qui fusionne les réglages lui-même).
    """
    old, data = Path(old), Path(data)
    data.mkdir(parents=True, exist_ok=True)
    folders = list(OLD_INSTALL_FOLDERS)
    try:  # dossier de sons à un autre nom (relatif) dans l'ancienne config
        sounds_dir = json.loads((old / "config.json").read_text("utf-8-sig")).get("sounds_dir")
        if isinstance(sounds_dir, str) and sounds_dir.strip() and not Path(sounds_dir).is_absolute() \
                and ".." not in Path(sounds_dir).parts and sounds_dir not in folders:
            folders.append(sounds_dir)
    except (OSError, ValueError, AttributeError):
        pass
    files: list[tuple[Path, Path, Path | None, str]] = []
    for name in folders:
        src = old / name
        if not src.is_dir():
            continue
        # corbeille de cette version : un son repris puis supprimé ici n'est pas recopié
        trash = data / name / TRASH_FOLDER if name not in ("captures", "calibration") else None
        for path in src.rglob("*"):
            if path.is_file() and not path.name.endswith(".part"):
                files.append((path, data / path.relative_to(old),
                              trash / path.relative_to(src) if trash is not None else None,
                              path.relative_to(src).as_posix() if trash is not None else ""))
                if len(files) > OLD_INSTALL_MAX_FILES:
                    raise ValueError("trop de fichiers dans l'ancien dossier")
    copied = 0
    sounds: list[str] = []  # sons copiés cette fois-ci (chemin dans le dossier de sons)
    missed: list[OSError] = []
    for src, dest, trashed, sound in files:
        try:
            if dest.exists() and not _truncated_copy(src, dest):
                continue
            if (not dest.exists() and trashed is not None
                    and _in_trash(src, trashed, old / trashed.relative_to(data))):
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            _copy_content(src, dest)
            copied += 1
            if sound:
                sounds.append(sound)
        except OSError as exc:
            if _disk_full(exc):
                raise  # inutile d'essayer les autres : rien ne passera
            # un seul fichier illisible (OneDrive pas synchronisé, fichier occupé…) : les autres
            # sons et les réglages sont quand même repris ; la reprise sera reproposée
            log.warning("Reprise : %s non copié (%s)", src.name, exc)
            missed.append(exc)
    if copied_sounds is not None:
        copied_sounds.extend(sounds)
    if with_settings:
        # en dernier : la copie des sons est finie
        copied += _take_old_settings(old, data, sounds)
    if missed:
        raise PartialCopy(missed[0].errno, f"{len(missed)} fichier(s) non copié(s) : {missed[0]}",
                          copied=copied)
    return copied


class PartialCopy(OSError):
    """Reprise incomplète : quelques fichiers n'ont pas pu être copiés, le reste l'a été
    (réglages compris si demandés). ``copied`` : nombre de fichiers copiés."""

    def __init__(self, code: int | None, text: str, copied: int = 0):
        super().__init__(code, text)
        self.copied = copied


TRASH_FOLDER = ".corbeille"  # (= library.TRASH : la corbeille du dossier des sons)


def _disk_full(exc: OSError) -> bool:
    import errno

    return exc.errno == errno.ENOSPC or getattr(exc, "winerror", None) in (39, 112)


def _in_trash(src: Path, trashed: Path, old_trashed: Path) -> bool:
    """Vrai si la corbeille de cette version a déjà une copie identique de ``src`` (même nom,
    ou nom_2… : le joueur l'a supprimée ici après une première reprise). Une copie qui vient de
    la corbeille de l'ancienne version (``old_trashed`` : même place là-bas) ne compte pas."""
    import filecmp

    try:
        folder = trashed.parent
        if not folder.is_dir():
            return False
        stem, suffix = trashed.stem.casefold(), trashed.suffix.casefold()
        size = src.stat().st_size
        for item in folder.iterdir():
            name = item.name.casefold()
            if not (name.startswith(stem) and name.endswith(suffix) and item.is_file()
                    and item.stat().st_size == size and filecmp.cmp(src, item, shallow=False)):
                continue
            twin = old_trashed.parent / item.name
            if twin.is_file() and filecmp.cmp(twin, item, shallow=False):
                continue  # recopiée depuis la corbeille de l'ancienne version
            return True
    except OSError:
        return False
    return False


def _take_old_settings(old: Path, data: Path, sounds: list[str] | None = None) -> int:
    """Réglages de l'ancienne installation : ``config.json`` copié s'il n'y en a pas encore ;
    sinon fusionné (``merge_old_settings``). Rend 1 si quelque chose a été écrit.
    ``sounds`` : sons copiés cette fois-ci ; si les anciens sons ont déjà été remis au niveau
    commun (reprise incomplète refaite), ceux-là seuls restent à mesurer (levels.py)."""
    target = data / "config.json"
    if not target.exists():
        raw = (old / "config.json").read_bytes()
        try:
            loaded = json.loads(raw.decode("utf-8-sig"))
        except (ValueError, RecursionError):
            loaded = None
        if isinstance(loaded, dict):
            # noté : une reprise refaite plus tard gardera ce que le joueur change ici
            loaded["old_install_ids"] = sorted(_old_ids(loaded))
            loaded["old_settings_taken"] = True
            raw = json.dumps(loaded, indent=2, ensure_ascii=False).encode("utf-8")
        _write_synced_replace(target, raw)
        return 1
    before, now = _read_raw(old / "config.json"), _read_raw(target)
    if before is None or now is None:
        return 0  # l'un des deux est abîmé : on ne mélange rien
    merged = merge_old_settings(before, now)
    if sounds and merged.get("old_levels_done") is True:
        todo = merged.get("old_levels_todo")
        todo = [t for t in todo if isinstance(t, str)] if isinstance(todo, list) else []
        merged["old_levels_todo"] = sorted(set(todo) | set(sounds))
    if merged != now:
        write_safely(target, json.dumps(merged, indent=2, ensure_ascii=False).encode("utf-8"))
        return 1
    return 0


def _write_synced_replace(path: Path, data: bytes) -> None:
    """Écrit ``path`` à côté (forcé sur le disque), puis renomme (pas de copie de secours)."""
    write_safely(path, data, previous=False)


DEFAULTS: dict[str, Any] = {
    "config_version": CONFIG_VERSION,
    "enabled": True,
    "sounds_dir": "sounds",
    # --- audio ---
    "output_device": "",  # câble virtuel (ex. "CABLE Input (VB-Audio Virtual Cable)")
    "monitor_enabled": True,  # s'entendre soi-même dans le casque
    "monitor_device": "",  # vide = sortie par défaut
    "mic_passthrough": True,  # renvoyer le vrai micro dans le câble virtuel
    "mic_device": "",  # vide = micro par défaut
    "sound_volume": 0.9,
    "monitor_volume": 0.5,
    "mic_volume": 1.0,
    "preview_volume": 0.8,  # écoute d'un son dans le casque (éditeur, bibliothèque)
    "audio_latency": "low",
    "auto_restart_audio": True,  # Windows coupe un appareil : relancer le son tout seul
    "ptt_key": "",  # touche push-to-talk à maintenir pendant le son (vide = aucune)
    "one_at_a_time": True,
    # --- direct : effet radio sur ta voix ---
    "radio_enabled": False,  # parler comme dans une radio
    "radio_amount": 0.6,  # force de l'effet (0..1)
    "radio_crackle": 0.5,  # grésillement pendant que tu parles (0..1)
    "radio_squelch": True,  # clic d'ouverture et « pschit » de fin, comme un talkie-walkie
    "radio_threshold_db": -40.0,  # niveau à partir duquel « tu parles » (-80..0)
    # --- direct : musique d'une application derrière ta voix ---
    "music_enabled": False,
    "music_app": "",  # programme choisi, ex. "Spotify.exe"
    "music_volume": 0.25,  # 0..1
    "music_duck": True,  # baisser la musique pendant qu'un son de soundboard joue
    "music_duck_voice": True,  # baisser la musique pendant que tu parles (voix du micro)
    "music_duck_db": -12.0,  # de combien elle baisse, en dB (-30..-3)
    # --- déclenchement ---
    "reload_mode": "fire_key",  # fire_key | screen | both
    "battle_detect": "auto",  # auto (API, modèle, ou souris cachée) | off
    "fire_key": "mouse_left",
    "fire_delay": 0.25,  # secondes entre le tir et le son
    "cooldown": 5.0,  # délai minimum entre deux sons
    "chance": 1.0,  # probabilité de jouer un son à chaque rechargement (0..1)
    "ready_enabled": False,  # jouer un son « canon prêt » après le tir
    "ready_delay": 6.0,  # secondes entre le tir et le son « canon prêt »
    # --- détection écran ---
    "monitor_index": 1,  # 1 = écran principal
    "scan_fps": 12,
    "confirm_frames": 2,
    "templates": [],  # modèles calibrés (voir new_template)
    # --- nation ---
    "nation_mode": "auto",  # auto | api | screen | manual
    "manual_nation": "usa",
    # dernière nation CONFIRMÉE (drapeau cliqué, F10, ou trouvée par l'API du jeu) ; vide tant
    # que rien n'est sûr (ne jamais se rabattre sur manual_nation, qui vaut « usa » au départ)
    "last_nation": "",
    "api_url": "http://127.0.0.1:8111",
    # --- sons sur GitHub ---
    "github_repo": "lenoobduweb38260-collab/soundboard",
    "github_branch": "",  # vide = branche par défaut du dépôt
    "auto_sync": True,  # télécharger les nouveaux sons au démarrage
    # --- boutons de soundboard (voir new_pad) ---
    "pads": [],
    # (ajouts du lot « boutons ») la touche Pause a déjà été donnée une fois à « Couper tous les
    # sons » (Engine._give_stop_key) ; boutons enlevés dont le son est dans la corbeille :
    # chemin du son dans la corbeille (relatif au dossier de sons) -> le bouton tel qu'il était
    "stop_key_given": False,
    "pads_trash": {},
    # --- capture du son du PC ---
    "capture_seconds": 6.0,  # durée gardée quand on appuie sur la touche de capture
    "capture_device": "",  # vide = sortie par défaut
    # --- interface ---
    "theme": "dark",  # dark | light
    "ui_scale": 1.0,
    "first_run_done": False,
    # dossier d'une ancienne installation (2.0.0) trouvée au premier lancement : tant qu'il existe,
    # l'appli tient aussi son verrou, pour que l'ancien exe ne s'ouvre pas en même temps
    "old_install_dir": "",
    # --- reprise de l'ancienne version (ajouts groupés) ---
    "old_install_done": False,  # sons et réglages de old_install_dir bien copiés
    "old_install_refused": False,  # le joueur a répondu « Non » (le bouton des Réglages reste)
    # boutons et modèles déjà repris de l'ancienne version (changés ou supprimés ici : ils ne
    # reviennent pas à une reprise refaite) ; ses réglages ont déjà été repris une fois
    "old_install_ids": [],
    "old_settings_taken": False,
    "old_exe_kept": [],  # anciens WTSoundboard*.exe que le joueur a voulu garder (plus demandé)
    "check_updates": True,
    "default_pack_done": False,
    # sons du joueur faits par la 2.1.0 (-16 LUFS) mis à 79 % une fois (levels.lower_old_levels)
    "old_levels_done": False,
    "old_levels_todo": [],  # sons repris plus tard (reprise incomplète refaite) : à mesurer aussi
    # petits sons dans le casque (jamais dans le micro) pour F9 pause / F10 nation en jeu
    "hotkey_beeps": True,
    # --- raccourcis ---
    "hotkeys": {
        "capture": "f7",  # capture d'écran (calibration)
        "play": "f8",
        "toggle": "f9",
        "next_nation": "f10",
        "save_capture": "f6",  # garder les dernières secondes du son du PC
        "stop": "",  # couper tous les sons
    },
}

# raccourcis ajoutés par la version 2 (absents des anciennes config.json)
_NEW_HOTKEYS = ("save_capture", "stop")

# valeurs permises / bornes : une valeur hors de ces listes reprend la valeur par défaut
_CHOICES: dict[str, tuple[str, ...]] = {
    "reload_mode": ("fire_key", "screen", "both"),
    "battle_detect": ("auto", "off"),
    "nation_mode": ("auto", "api", "screen", "manual"),
    "theme": ("dark", "light"),
}
_RANGES: dict[str, tuple[float, float]] = {
    "sound_volume": (0.0, 2.0),
    "monitor_volume": (0.0, 2.0),
    "mic_volume": (0.0, 4.0),
    "preview_volume": (0.0, 2.0),
    "fire_delay": (0.0, 60.0),
    "cooldown": (0.0, 3600.0),
    "chance": (0.0, 1.0),
    "ready_delay": (0.0, 600.0),
    "monitor_index": (0, 64),
    "scan_fps": (1, 120),
    "confirm_frames": (1, 60),
    "capture_seconds": (1.0, 60.0),
    "radio_amount": (0.0, 1.0),
    "radio_crackle": (0.0, 1.0),
    "radio_threshold_db": (-80.0, 0.0),
    "music_volume": (0.0, 1.0),
    "music_duck_db": (-30.0, -3.0),
    "ui_scale": (0.5, 3.0),
}
PAD_VOLUME_MAX = 1.5  # = library.VOLUME_MAX, editor.VOLUME_MAX (150 %)

TEMPLATE_KINDS = {
    "appear": "Déclencheur : l'image APPARAÎT (ex. indicateur de rechargement)",
    "disappear": "Déclencheur : l'image DISPARAÎT (ex. icône « prêt à tirer »)",
    "nation": "Nation : drapeau / icône d'une nation",
    "gate": "Condition : en bataille (ex. minimap, réticule)",
}


def new_template(kind: str, region: list[float], ref_size: list[int], *,
                 event: str = "reload", nation: str | None = None,
                 threshold: float = 0.8) -> dict[str, Any]:
    tid = uuid.uuid4().hex[:8]
    return {
        "id": tid,
        "kind": kind,
        "event": event,
        "nation": nation,
        "region": [round(v, 6) for v in region],  # x, y, w, h relatifs à l'écran
        "ref_size": list(ref_size),  # taille de l'écran lors de la capture
        "file": f"calibration/{kind}_{nation or event}_{tid}.png",
        "threshold": threshold,
        "enabled": True,
    }


# ---------------------------------------------------------------- pads
def new_pad(label: str = "", file: str = "", key: str = "", volume: float = 1.0) -> dict[str, Any]:
    """Un bouton de soundboard. ``file`` : relatif au dossier de sons, ou absolu."""
    return {
        "id": uuid.uuid4().hex[:8],
        "label": str(label),
        "file": str(file),
        "key": str(key).strip().lower().replace(" ", "_"),
        "volume": _number(volume, 1.0, 0.0, PAD_VOLUME_MAX),
    }


def validate_pads(value: Any) -> list[dict[str, Any]]:
    """Garde les pads bien formés, répare ce qui peut l'être, ignore le reste."""
    if not isinstance(value, list):
        return []
    pads: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, dict):
            continue
        file = item.get("file", "")
        label = item.get("label", "")
        key = item.get("key", "")
        if not isinstance(file, str) or not isinstance(label, str) or "\x00" in file:
            continue
        pad_id = item.get("id")
        if not isinstance(pad_id, str) or not pad_id.strip() or pad_id in seen:
            pad_id = uuid.uuid4().hex[:8]
        seen.add(pad_id)
        pads.append({
            "id": pad_id,
            "label": label,
            "file": file,
            "key": key.strip().lower().replace(" ", "_") if isinstance(key, str) else "",
            "volume": _number(item.get("volume", 1.0), 1.0, 0.0, PAD_VOLUME_MAX),
        })
    return pads


def clean_app_name(value: Any) -> str:
    """Nom de programme pour ``music_app`` (« Spotify.exe ») : sans dossier, court, sinon vide."""
    if not isinstance(value, str):
        return ""
    name = value.replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not name or len(name) > 120 or any(ord(c) < 32 for c in name):
        return ""
    return name


def _is_number(value: Any) -> bool:
    """Nombre fini (pas un booléen, pas un entier géant qui ne tient pas dans un décimal)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except OverflowError:
        return False


def _number(value: Any, default: float, low: float, high: float) -> float:
    """Nombre fini ramené entre ``low`` et ``high`` (sinon ``default``)."""
    if not _is_number(value):
        return default
    return float(min(high, max(low, value)))


def _coerce(key: str, value: Any, default: Any) -> Any:
    """Valeur lue dans config.json rendue compatible avec le type attendu."""
    if isinstance(default, bool):
        return value if isinstance(value, bool) else default
    if isinstance(default, (int, float)):
        if not _is_number(value):
            return default
        if key in _RANGES:
            low, high = _RANGES[key]
            value = min(high, max(low, value))
        return int(round(value)) if isinstance(default, int) else float(value)
    if isinstance(default, str):
        if not isinstance(value, str):
            return default
        if key in _CHOICES and value not in _CHOICES[key]:
            return default
        return value
    if isinstance(default, list):
        return value if isinstance(value, list) else copy.deepcopy(default)
    return value


RESTORED_TEXT = ("Tes réglages étaient abîmés (coupure de courant ?). Je les ai remis comme "
                 "à la sauvegarde d'avant.")


class Config:
    def __init__(self, path: Path | None = None):
        # un config.json donné explicitement (tests, mode portable) : tout reste dans son dossier
        self.base = Path(path).resolve().parent if path else app_dir()
        self.path = Path(path) if path else (self.base / "config.json")
        self.data: dict[str, Any] = copy.deepcopy(DEFAULTS)
        self.load_error: str | None = None  # message simple si config.json était abîmé / illisible
        self._save_lock = threading.Lock()
        self._set_aside = False  # l'ancien config.json est à mettre de côté avant d'écrire
        self.migrated_from: int | None = None  # version de l'ancienne config relue, sinon None
        self.load()

    # accès type dictionnaire
    def __getitem__(self, key: str) -> Any:
        return self.data[key]

    def __setitem__(self, key: str, value: Any) -> None:
        self.data[key] = value

    def __contains__(self, key: str) -> bool:
        return key in self.data

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)

    # ------------------------------------------------------------ lecture
    def load(self) -> None:
        self.load_error = None
        self.dropped_keys: list[str] = []
        self.migrated_from = None
        self._set_aside = False
        if not self.path.exists():
            return
        try:
            raw = self._read_bytes()
        except OSError as exc:
            # illisible pour l'instant (verrouillé ?) : son contenu est sans doute bon
            log.warning("config.json illisible : %s", exc)
            self._set_aside = True
            self.load_error = ("Je n'arrive pas à lire tes réglages : l'appli repart avec les "
                               "réglages de départ. Ferme-la et relance-la. Si tu changes un "
                               f"réglage, l'ancien fichier sera gardé ici : {self._backup_path().name}")
            return
        try:
            loaded = json.loads(raw.decode("utf-8-sig"))
            if not isinstance(loaded, dict):
                raise ValueError("le fichier ne contient pas des réglages")
        except (ValueError, RecursionError) as exc:
            log.warning("config.json abîmé : %s", exc)
            backup = self._keep_damaged_copy(raw)
            self._set_aside = backup is None
            previous = read_previous_json(self.path)
            if previous is not None:  # coupure de courant pendant une sauvegarde : la version d'avant
                log.warning("config.json repris de %s", previous_path(self.path).name)
                self._apply(previous)
                self.load_error = RESTORED_TEXT
                return
            self.load_error = ("Tes réglages étaient abîmés : l'appli repart avec les réglages "
                               "de départ." + (f" L'ancien fichier est gardé ici : {backup.name}"
                                               if backup else ""))
            return
        self._apply(loaded)

    def _read_bytes(self) -> bytes:
        for attempt in range(READ_TRIES):
            try:
                return self.path.read_bytes()
            except OSError:
                if attempt == READ_TRIES - 1:
                    raise
                time.sleep(READ_WAIT)
        raise OSError("lecture impossible")  # pragma: no cover

    def _backup_path(self) -> Path:
        return self.path.with_name(self.path.stem + ".abime" + self.path.suffix)

    def _keep_damaged_copy(self, raw: bytes) -> Path | None:
        """Met de côté un config.json abîmé (il serait écrasé à la prochaine sauvegarde)."""
        backup = self._backup_path()
        try:
            backup.write_bytes(raw)
            return backup
        except OSError:
            return None

    def _apply(self, loaded: dict[str, Any]) -> None:
        """Fusionne une config lue (ancienne ou actuelle) avec les valeurs par défaut."""
        version = loaded.get("config_version")
        old = not isinstance(version, int) or isinstance(version, bool) or version < CONFIG_VERSION
        for key, value in loaded.items():
            if not isinstance(key, str) or key in ("hotkeys", "pads", "config_version"):
                continue
            if key in DEFAULTS:
                self.data[key] = _coerce(key, value, DEFAULTS[key])
            else:
                self.data[key] = value  # clé inconnue (version plus récente) : gardée telle quelle

        # raccourcis : fusion avec ceux par défaut, valeurs non textuelles ignorées
        hotkeys = self.data["hotkeys"]
        given = loaded.get("hotkeys")
        given = given if isinstance(given, dict) else {}
        for name, key in given.items():
            if isinstance(name, str) and isinstance(key, str):
                hotkeys[name] = key.strip().lower().replace(" ", "_")
        # un nouveau raccourci ne doit pas voler une touche déjà choisie par le joueur
        taken = {v for k, v in hotkeys.items() if k in given and v}
        taken |= {str(self.data.get(k, "")).strip().lower() for k in ("fire_key", "ptt_key")}
        for name in _NEW_HOTKEYS:
            if name not in given and hotkeys.get(name) in taken:
                hotkeys[name] = ""

        self.data["pads"] = validate_pads(loaded.get("pads", []))
        self._drop_modifier_keys()
        self.data["templates"] = [t for t in self.data["templates"] if _valid_template(t)]
        if self.data.get("manual_nation") not in NATIONS:
            self.data["manual_nation"] = "usa"
        if self.data.get("last_nation") not in NATIONS:
            self.data["last_nation"] = ""
        if not self.data["sounds_dir"].strip():
            self.data["sounds_dir"] = DEFAULTS["sounds_dir"]
        self.data["music_app"] = clean_app_name(self.data["music_app"])
        if old:
            self.migrated_from = version if isinstance(version, int) and not isinstance(version, bool) else 1
        self.data["config_version"] = CONFIG_VERSION

    def _drop_modifier_keys(self) -> None:
        """Ctrl, Alt ou Windows choisis comme raccourci ou touche de bouton par une version
        d'avant (le choix n'était pas refusé partout) : ces touches empêchent les raccourcis de
        partir, et Ctrl seule est une touche de jeu (s'accroupir…). Elles sont retirées, et
        ``dropped_keys`` dit lesquelles (l'appli le dit au joueur). La touche pour parler et
        la touche de tir ne sont pas concernées."""
        dropped: list[str] = []
        hotkeys = self.data["hotkeys"]
        for name, key in list(hotkeys.items()):
            if isinstance(key, str) and key in MODIFIER_KEYS:
                hotkeys[name] = ""
                dropped.append(key)
        for pad in self.data["pads"]:
            if pad.get("key") in MODIFIER_KEYS:
                dropped.append(pad["key"])
                pad["key"] = ""
        self.dropped_keys = dropped
        if dropped:
            log.warning("touches Ctrl/Alt/Windows retirées des raccourcis : %s", dropped)

    # ------------------------------------------------------------ écriture
    def save(self) -> None:
        """Écrit config.json (``write_safely`` : fichier temporaire forcé sur le disque, copie
        de secours, puis renommage ; un seul thread à la fois). ``ReadOnlySettings`` si le
        fichier est en lecture seule pour de bon."""
        with self._save_lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            data = json.dumps(self.data, indent=2, ensure_ascii=False).encode("utf-8")
            if self._set_aside and self.path.exists():
                # l'ancien fichier n'a pas pu être relu : on le garde au lieu de l'écraser
                os.replace(self.path, self._backup_path())
            # à côté, forcé sur le disque, version d'avant gardée (config.precedent.json),
            # puis remplacement ; lecture seule retirée si besoin
            write_safely(self.path, data)
            self._set_aside = False

    # ------------------------------------------------------------ chemins
    def resolve(self, relative: str) -> Path:
        p = Path(relative)
        return p if p.is_absolute() else self.base / p

    @property
    def sounds_path(self) -> Path:
        return self.resolve(self.data["sounds_dir"])

    @property
    def pads_path(self) -> Path:
        """Dossier des sons des boutons (dans le dossier de sons)."""
        return self.sounds_path / PADS

    @property
    def captures_path(self) -> Path:
        """Dossier des captures du son du PC (dans le dossier des données)."""
        return self.base / "captures"

    def ensure_sound_folders(self) -> None:
        root = self.sounds_path
        for nation in list(NATIONS) + [COMMON]:
            for event in EVENTS:
                (root / nation / event).mkdir(parents=True, exist_ok=True)
        self.pads_path.mkdir(parents=True, exist_ok=True)
        self.captures_path.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------ pads
    def pad(self, pad_id: str) -> dict[str, Any] | None:
        for pad in self.data.get("pads", []):
            if isinstance(pad, dict) and pad.get("id") == pad_id:
                return pad
        return None

    def add_pad(self, label: str = "", file: str = "", key: str = "",
                volume: float = 1.0) -> dict[str, Any]:
        pad = new_pad(label, file, key, volume)
        self.data.setdefault("pads", []).append(pad)
        return pad

    def remove_pad(self, pad_id: str) -> bool:
        """Retire le bouton de la liste (le fichier son n'est pas touché)."""
        pads = self.data.get("pads", [])
        kept = [p for p in pads if not (isinstance(p, dict) and p.get("id") == pad_id)]
        self.data["pads"] = kept
        return len(kept) != len(pads)

    def pad_file(self, path: Path | str) -> str:
        """Texte à ranger dans ``pad["file"]`` : relatif au dossier de sons si possible."""
        p = Path(path)
        try:
            return p.resolve().relative_to(self.sounds_path.resolve()).as_posix()
        except ValueError:
            return str(p)

    def retarget_pads(self, old: Path | str, new: Path | str) -> int:
        """Après un renommage / déplacement de fichier : met à jour les boutons qui l'utilisent."""
        root = self.sounds_path
        old_path = Path(old) if Path(old).is_absolute() else root / old
        count = 0
        for pad in self.data.get("pads", []):
            file = pad.get("file") if isinstance(pad, dict) else None
            if not isinstance(file, str) or not file:
                continue
            current = Path(file) if Path(file).is_absolute() else root / file
            if current.resolve() == old_path.resolve():
                pad["file"] = self.pad_file(new)
                count += 1
        return count


def _valid_template(spec: Any) -> bool:
    """Un modèle d'écran utilisable par le moteur (sinon il ferait planter la détection)."""
    if not isinstance(spec, dict):
        return False
    region, ref = spec.get("region"), spec.get("ref_size")
    if not (isinstance(spec.get("id"), str) and spec.get("kind") in TEMPLATE_KINDS
            and isinstance(spec.get("file"), str)
            and isinstance(region, list) and len(region) == 4
            and isinstance(ref, list) and len(ref) == 2
            and all(_is_number(v) for v in region + ref + [spec.get("threshold")])):
        return False
    x, y, w, h = region
    return (0 <= x <= 1 and 0 <= y <= 1 and 0 < w <= 1 and 0 < h <= 1
            and ref[0] >= 1 and ref[1] >= 1)
