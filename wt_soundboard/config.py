"""Chargement / sauvegarde de la configuration (config.json dans le dossier des données, voir app_dir)."""

from __future__ import annotations

import copy
import json
import logging
import math
import os
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from wt_soundboard.nations import COMMON, EVENTS, NATIONS, PADS

log = logging.getLogger(__name__)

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
    if (here / "config.json").is_file():
        return here
    root = local if local is not None else (os.environ.get("LOCALAPPDATA", "")
                                            or str(Path.home() / "AppData" / "Local"))
    return Path(root) / DATA_FOLDER


# ce qu'une ancienne installation (2.0.0 : tout à côté de l'exe) range dans son dossier
OLD_INSTALL_FOLDERS = ("sounds", "captures", "calibration")
OLD_INSTALL_MAX_FILES = 20000  # garde-fou : un dossier énorme n'est pas une installation de l'appli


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


def find_old_install(*, data: Path | None = None, frozen: bool | None = None,
                     places: list[Path] | None = None, program: Path | None = None) -> Path | None:
    """Dossier d'une ancienne installation à reprendre, sinon None.

    Seulement pour l'exe, et seulement quand le dossier des données de cette version est encore
    vide (pas de config.json) : premier lancement d'un joueur qui avait la 2.0.0, avec ses sons
    et réglages à côté de l'ancien exe, et qui a posé le nouveau ailleurs. Cherche dans le
    Bureau, les Téléchargements et les Documents (et leurs sous-dossiers directs). Si plusieurs
    conviennent : le plus récemment utilisé.
    """
    if not (getattr(sys, "frozen", False) if frozen is None else frozen):
        return None
    data = Path(data) if data is not None else app_dir()
    if (data / "config.json").exists():
        return None
    skip = {Path(data).resolve(), Path(program or exe_dir()).resolve()}
    found: list[tuple[float, Path]] = []
    for place in (places if places is not None else _known_folders()):
        try:
            if not place.is_dir():
                continue
            folders = [place] + sorted(p for p in place.iterdir() if p.is_dir())[:500]
        except OSError:
            continue
        for folder in folders:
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


def copy_old_install(old: Path, data: Path) -> int:
    """Copie (jamais déplace) les réglages et les sons d'une ancienne installation.

    Rien n'est écrasé dans ``data`` ; l'ancien dossier n'est pas touché. Rend le nombre de
    fichiers copiés. Lève OSError si une copie échoue, ValueError si le dossier est énorme.
    """
    import shutil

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
    files: list[tuple[Path, Path]] = []
    for name in folders:
        src = old / name
        if not src.is_dir():
            continue
        for path in src.rglob("*"):
            if path.is_file():
                files.append((path, data / path.relative_to(old)))
                if len(files) > OLD_INSTALL_MAX_FILES:
                    raise ValueError("trop de fichiers dans l'ancien dossier")
    files.append((old / "config.json", data / "config.json"))  # en dernier : la copie est finie
    copied = 0
    for src, dest in files:
        if dest.exists():
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
        copied += 1
    return copied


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
    "check_updates": True,
    "default_pack_done": False,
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
PAD_VOLUME_MAX = 2.0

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

    # ------------------------------------------------------------ écriture
    def save(self) -> None:
        """Écrit config.json (fichier temporaire puis renommage ; un seul thread à la fois)."""
        with self._save_lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_name(f"{self.path.name}.{uuid.uuid4().hex[:8]}.tmp")
            try:
                tmp.write_text(json.dumps(self.data, indent=2, ensure_ascii=False), encoding="utf-8")
                if self._set_aside and self.path.exists():
                    # l'ancien fichier n'a pas pu être relu : on le garde au lieu de l'écraser
                    os.replace(self.path, self._backup_path())
                replace_retrying(tmp, self.path)
                self._set_aside = False
            finally:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass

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
