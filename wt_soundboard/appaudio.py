"""Reprendre le son d'UNE application (Spotify, navigateur, VLC…) pour le glisser sous la voix.

Windows sait donner le son d'un seul programme (« process loopback »). La bibliothèque
``proc-tap`` l'expose : 48 000 Hz, 2 canaux, float32. Ici on la pilote pour obtenir un tampon
mono prêt à être additionné dans le mixeur, à la fréquence du faux micro.

Ce qu'il faut savoir (lu dans le code de proc-tap 1.1.1, ``_native.cpp`` et ``core.py``) :

* la capture vise un processus ET tous ses enfants. On vise donc le processus de départ du
  programme (le Spotify.exe lancé par Windows) : le processus enfant qui sort le son suit tout
  seul, même s'il change. Revers : si le jeu ou cette appli ont été lancés DEPUIS ce programme,
  leur son viendrait avec ; dans ce cas on ne vise que les processus qui ont du son ouvert
  (liste donnée par ``pycaw``), ou on refuse ;
* si Windows refuse la capture d'un seul programme, la bibliothèque bascule SANS LE DIRE sur
  « tout le son du PC ». On le vérifie (``is_process_specific``) et on refuse : sinon le jeu
  partirait dans le micro. proc-tap 1.1.1 exige Windows 11 (numéro de version 20438 ou plus) ;
* rien n'arrive quand l'appli ne joue rien : le tampon se vide et ``read`` rend des zéros.

Aucune méthode publique ne lève d'exception pour un problème de matériel ou de Windows : le
message (en français, montrable tel quel) est rangé dans ``.error``. ``proctap``, ``pycaw``,
``psutil`` et ``comtypes`` ne sont importés que dans les fonctions qui s'en servent.
"""

from __future__ import annotations

import logging
import os
import sys
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

import numpy as np

log = logging.getLogger(__name__)

__all__ = ["AppInfo", "AppAudioSource", "available", "list_audio_apps", "is_game", "pretty_name",
           "advice", "MIN_WINDOWS_BUILD"]

SOURCE_RATE = 48000      # ce que rend proc-tap
SOURCE_CHANNELS = 2
_FRAME_BYTES = 4 * SOURCE_CHANNELS

# En dessous de ce numéro de version de Windows, proc-tap 1.1.1 capte tout le PC (donc le jeu).
MIN_WINDOWS_BUILD = 20438

_CLOSE_TIMEOUT = 3.0     # secondes laissées au fil de surveillance pour s'arrêter
_LIST_TIMEOUT = 4.0      # secondes laissées à Windows pour donner la liste des applications
_MAX_CAPTURES = 4        # même programme lancé plusieurs fois : on en suit quatre au plus
_MAX_INSTANCES = 8
_IDLE_REOPEN = 30.0      # secondes sans aucun son reçu avant de rouvrir la capture (au cas où)
_RETRY_MAX = 30.0        # attente maximale entre deux essais après un échec
_FADE = 64               # échantillons de fondu à la reprise et à la coupure (pas de clic)
_DRIFT_GAIN = 0.05       # correction de vitesse par seconde d'écart de remplissage
_DRIFT_MAX = 0.005       # jamais plus de 0,5 % (inaudible)
_DRIFT_TAU = 2.0         # secondes de lissage de la mesure de remplissage

_MSG_NOT_WINDOWS = "La musique d'une application ne marche que sous Windows."
_MSG_OLD_WINDOWS = ("Ton Windows est trop ancien : il faut Windows 11 pour reprendre le son "
                    "d'une seule application.")
_MSG_NOT_SPECIFIC = ("Windows n'a pas voulu donner le son de cette seule application (il faut "
                     "Windows 11). La musique reste coupée pour ne pas envoyer tout le son du PC "
                     "dans ton micro.")
_MSG_NO_APP = "Aucune application n'est choisie pour la musique."
_MSG_SELF = "Tu ne peux pas choisir cette appli elle-même : le son tournerait en boucle."
_MSG_GAME = ("C'est le jeu : son son partirait dans ton micro. Choisis une autre application "
             "(Spotify, navigateur…).")


def _msg_missing(label: str) -> str:
    return f"Il manque un morceau de l'appli ({label}). Retélécharge l'appli pour avoir la musique."


def _msg_tree(kind: str, name: str) -> str:
    if kind == "self":
        return (f"Cette appli a été ouverte depuis {name} : son propre son reviendrait en boucle. "
                f"Ferme-la, rouvre-la depuis son dossier, puis choisis de nouveau {name}.")
    return (f"Le jeu a été lancé depuis {name} : son son partirait aussi dans ton micro. "
            "Choisis une autre application.")


# ---------------------------------------------------------------- noms de programmes
_GAME_EXACT = frozenset({
    "aces.exe", "launcher.exe", "gaijin_downloader.exe", "gjagent.exe", "bpreport.exe",
    "eac_launcher.exe", "easyanticheat.exe", "easyanticheat_eos.exe",
})
_GAME_PREFIXES = ("aces_", "aces-", "warthunder", "war thunder", "geforcenow", "geforce now",
                  "nvidia geforce now", "gfnstreamer")

# Programmes de Windows qui ont parfois du son ouvert mais ne sont pas de la musique.
_SYSTEM_EXES = frozenset({
    "svchost.exe", "audiodg.exe", "explorer.exe", "shellexperiencehost.exe", "sihost.exe",
    "systemsettings.exe", "searchhost.exe", "startmenuexperiencehost.exe", "textinputhost.exe",
    "lockapp.exe", "runtimebroker.exe", "dwm.exe", "taskhostw.exe",
})

_PRETTY = {
    "spotify": "Spotify", "chrome": "Google Chrome", "msedge": "Microsoft Edge",
    "firefox": "Firefox", "opera": "Opera", "brave": "Brave", "vivaldi": "Vivaldi",
    "vlc": "VLC", "deezer": "Deezer", "discord": "Discord", "itunes": "iTunes",
    "applemusic": "Apple Music", "amazon music": "Amazon Music", "foobar2000": "foobar2000",
    "wmplayer": "Lecteur Windows Media", "musicbee": "MusicBee", "aimp": "AIMP",
    "tidal": "TIDAL", "youtube music": "YouTube Music", "winamp": "Winamp",
    "microsoft.media.player": "Lecteur multimédia", "msedgewebview2": "Edge (fenêtre intégrée)",
}

_TALK_APPS = ("discord", "teamspeak", "ts3client", "mumble", "skype", "teams", "ms-teams", "zoom")
_BROWSERS = ("chrome", "msedge", "firefox", "opera", "brave", "vivaldi")


def _base(exe: str) -> str:
    """Nom de fichier seul, en minuscules (« C:\\…\\Spotify.exe » -> « spotify.exe »)."""
    return str(exe or "").replace("\\", "/").rsplit("/", 1)[-1].strip().lower()


def _stem(exe: str) -> str:
    name = _base(exe)
    return name[:-4] if name.endswith(".exe") else name


def is_game(exe: str) -> bool:
    """Vrai pour War Thunder, son lanceur et GeForce NOW : leur son ne doit pas aller dans le micro."""
    name = _base(exe)
    if not name:
        return False
    return name in _GAME_EXACT or name.startswith(_GAME_PREFIXES)


def pretty_name(exe: str) -> str:
    """Nom lisible d'un programme (« Spotify.exe » -> « Spotify »)."""
    raw = str(exe or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    stem = raw[:-4] if raw.lower().endswith(".exe") else raw
    known = _PRETTY.get(stem.lower())
    if known:
        return known
    if stem and stem == stem.lower():
        return stem[:1].upper() + stem[1:]
    return stem or raw


def advice(exe: str) -> str | None:
    """Mise en garde à montrer quand on choisit ce programme, ou None."""
    stem = _stem(exe)
    if stem.startswith(_TALK_APPS):
        return ("Attention : tes coéquipiers entendraient aussi les voix qui sortent de "
                f"{pretty_name(exe)} (eux-mêmes en écho).")
    if stem in _BROWSERS:
        return ("Tout le son du navigateur est repris (tous les onglets). Si tu joues dans le "
                "navigateur, le son du jeu partirait aussi dans ton micro.")
    return None


# ---------------------------------------------------------------- disponibilité
def _is_windows() -> bool:
    return sys.platform == "win32"


def _windows_build() -> int | None:
    """Numéro de version réel de Windows (22000 et plus = Windows 11), None si inconnu."""
    try:
        version = sys.getwindowsversion()  # type: ignore[attr-defined]
        real = getattr(version, "platform_version", None)
        return int(real[2]) if real else int(version.build)
    except Exception:
        return None


def _own_pid() -> int:
    return os.getpid()


# De vrais « import » (et pas importlib) : PyInstaller doit les voir pour les mettre dans l'exe.
def _import_psutil() -> Any:
    import psutil
    return psutil


def _import_proctap() -> Any:
    import proctap
    import proctap._native  # noqa: F401  l'extension Windows : sans elle, pas de capture
    return proctap


def _import_pycaw() -> Any:
    import pycaw.utils
    return sys.modules["pycaw.utils"]


_PSUTIL = (_import_psutil, "psutil")
_PROCTAP = (_import_proctap, "proc-tap")
_PYCAW = (_import_pycaw, "pycaw")


def _load(*wanted: tuple[Callable[[], Any], str]) -> tuple[list[Any], str]:
    """Importe les bibliothèques demandées ; rend (modules, "") ou ([], raison en français)."""
    if not _is_windows():
        return [], _MSG_NOT_WINDOWS
    build = _windows_build()
    if build is not None and build < MIN_WINDOWS_BUILD:
        return [], _MSG_OLD_WINDOWS
    loaded: list[Any] = []
    for importer, label in wanted:
        try:
            loaded.append(importer())
        except Exception as exc:  # ImportError, ou DLL qui ne se charge pas
            log.info("bibliothèque %s indisponible : %s", label, exc)
            return [], _msg_missing(label)
    return loaded, ""


def available() -> tuple[bool, str]:
    """(True, "") si on peut reprendre le son d'une application, sinon (False, raison)."""
    _mods, reason = _load(_PSUTIL, _PROCTAP, _PYCAW)
    return (not reason, reason)


# ---------------------------------------------------------------- processus
@dataclass(frozen=True)
class _Proc:
    pid: int
    name: str
    born: float   # heure de création (0.0 si inconnue) : sert à repérer un numéro réutilisé


@dataclass(frozen=True)
class _Tree:
    """Un processus et tous ses descendants (ce que Windows capte d'un coup)."""
    root: int
    born: float
    names: dict[int, str]   # descendants : pid -> nom du programme

    @property
    def members(self) -> set[int]:
        return {self.root, *self.names}


@dataclass
class _Plan:
    targets: dict[int, float] = field(default_factory=dict)   # pid à capter -> heure de création
    error: str | None = None                                  # raison de ne rien capter
    roots: list[int] = field(default_factory=list)            # processus de départ du programme


def _process_table(psutil: Any) -> dict[int, _Proc]:
    """Tous les processus : pid -> nom et heure de création.

    On ne demande pas le parent ici : sous Windows psutil relit toute la liste des processus
    à chaque demande de parent.
    """
    table: dict[int, _Proc] = {}
    for proc in psutil.process_iter(["pid", "name", "create_time"]):
        try:
            info = proc.info
            pid = info.get("pid")
            if pid is None:
                continue
            born = info.get("create_time")
            table[int(pid)] = _Proc(int(pid), str(info.get("name") or ""),
                                    float(born) if born is not None else 0.0)
        except Exception:
            continue
    return table


def _tree(psutil: Any, table: dict[int, _Proc], pid: int) -> _Tree | None:
    """Arbre d'un processus, ou None s'il vient de se fermer."""
    try:
        children = psutil.Process(pid).children(recursive=True)
    except psutil.NoSuchProcess:
        return None
    names: dict[int, str] = {}
    for child in children:
        try:
            child_pid = int(child.pid)
        except Exception:
            continue
        known = table.get(child_pid)
        try:
            names[child_pid] = (known.name if known is not None and known.name
                                else str(child.name() or ""))
        except Exception:
            names[child_pid] = ""
    names.pop(pid, None)
    proc = table.get(pid)
    return _Tree(pid, proc.born if proc is not None else 0.0, names)


def _instances(psutil: Any, table: dict[int, _Proc], key: str) -> list[_Tree]:
    """Un arbre par lancement du programme (le plus ancien processus de chaque arbre)."""
    same = sorted((p for p in table.values() if p.name.lower() == key),
                  key=lambda p: (p.born <= 0.0, p.born, p.pid))
    trees: list[_Tree] = []
    covered: set[int] = set()
    for proc in same:
        if proc.pid in covered:
            continue
        tree = _tree(psutil, table, proc.pid)
        if tree is None:
            continue
        members = tree.members
        trees = [t for t in trees if t.root not in members]  # arbre déjà vu, inclus dans celui-ci
        trees.append(tree)
        covered |= members
        if len(trees) >= _MAX_INSTANCES:
            break
    return trees


def _pollution(tree: _Tree, own_pid: int, allow_game: bool) -> str | None:
    """"self" / "game" si capter cet arbre prendrait aussi cette appli ou le jeu."""
    if own_pid in tree.names or tree.root == own_pid:
        return "self"
    if not allow_game and any(is_game(name) for name in tree.names.values()):
        return "game"
    return None


def _plan(psutil: Any, table: dict[int, _Proc], exe: str, *, own_pid: int, allow_game: bool,
          session_pids: Callable[[], Iterable[int] | None]) -> _Plan:
    """Décide quels processus capter pour ce programme (ou pourquoi on refuse).

    ``session_pids`` n'est appelé que si l'arbre du programme contient le jeu ou cette appli :
    il donne les processus du programme qui ont du son ouvert (None si on ne peut pas savoir).
    """
    key = _base(exe)
    if not key:
        return _Plan(error=_MSG_NO_APP)
    own = table.get(own_pid)
    if own is not None and own.name.lower() == key:
        return _Plan(error=_MSG_SELF)
    if is_game(key) and not allow_game:
        return _Plan(error=_MSG_GAME)

    trees = _instances(psutil, table, key)
    plan = _Plan(roots=[t.root for t in trees])
    dirty: list[tuple[_Tree, str]] = []
    for tree in trees:
        kind = _pollution(tree, own_pid, allow_game)
        if kind is None:
            plan.targets[tree.root] = tree.born
        else:
            dirty.append((tree, kind))
    if dirty:
        message = _msg_tree(dirty[0][1], pretty_name(exe))
        found = session_pids()
        if found is None:
            return _Plan(error=message, roots=plan.roots)
        in_dirty = sorted({int(p) for p in found if any(int(p) in t.members for t, _k in dirty)})
        covered: set[int] = set()
        usable = 0
        for pid in in_dirty:
            if pid in covered:
                usable += 1
                continue
            sub = _tree(psutil, table, pid)
            if sub is None or _pollution(sub, own_pid, allow_game) is not None:
                continue
            plan.targets[pid] = sub.born
            covered |= sub.members
            usable += 1
        if in_dirty and not usable:
            return _Plan(error=message, roots=plan.roots)
    if len(plan.targets) > _MAX_CAPTURES:
        plan.targets = dict(list(plan.targets.items())[:_MAX_CAPTURES])
    return plan


# ---------------------------------------------------------------- sessions audio de Windows
_com_ready = threading.local()


def _com_init() -> None:
    """Prépare COM pour le fil courant (pycaw en a besoin) ; une fois par fil, jamais défait."""
    if getattr(_com_ready, "done", False):
        return
    try:
        import comtypes
        comtypes.CoInitialize()
    except Exception as exc:  # déjà prêt dans un autre mode : sans gravité
        log.debug("CoInitialize : %s", exc)
    _com_ready.done = True


def _all_sessions(pycaw_utils: Any) -> list[Any]:
    """Sessions audio de toutes les sorties actives (casque, enceintes, câble…)."""
    utilities = pycaw_utils.AudioUtilities
    try:
        from pycaw.api.audiopolicy import IAudioSessionControl2
        from pycaw.constants import DEVICE_STATE, EDataFlow

        sessions: list[Any] = []
        for device in utilities.GetAllDevices(data_flow=EDataFlow.eRender.value,
                                              device_state=DEVICE_STATE.ACTIVE.value):
            if device is None:
                continue
            try:
                enumerator = device.AudioSessionManager.GetSessionEnumerator()
                for index in range(enumerator.GetCount()):
                    control = enumerator.GetSession(index)
                    if control is None:
                        continue
                    control2 = control.QueryInterface(IAudioSessionControl2)
                    if control2 is not None:
                        sessions.append(pycaw_utils.AudioSession(control2))
            except Exception as exc:
                log.debug("sessions d'une sortie illisibles : %s", exc)
        if sessions:
            return sessions
    except Exception as exc:
        log.debug("liste par sortie impossible, on prend la sortie par défaut : %s", exc)
    return list(utilities.GetAllSessions())


def _session_table(pycaw_utils: Any, table: dict[int, _Proc]) -> dict[str, dict[str, Any]]:
    """Sessions audio regroupées par programme : clé -> exe, pids, playing, label."""
    groups: dict[str, dict[str, Any]] = {}
    for session in _all_sessions(pycaw_utils):
        try:
            pid = int(session.ProcessId)
            state = int(session.State)  # 0 = en pause, 1 = joue, 2 = terminée
        except Exception:
            continue  # session morte entre-temps
        if pid <= 0 or state == 2:
            continue  # sons système de Windows, ou session finie
        proc = table.get(pid)
        if proc is None or not proc.name:
            continue
        try:
            label = str(session.DisplayName or "")
        except Exception:
            label = ""
        group = groups.setdefault(proc.name.lower(), {"exe": proc.name, "pids": set(),
                                                      "playing": False, "label": ""})
        group["pids"].add(pid)
        group["playing"] = group["playing"] or state == 1
        if label and not label.startswith("@") and not group["label"]:
            group["label"] = label
    return groups


def _session_pids(key: str, table: dict[int, _Proc]) -> list[int] | None:
    """Processus du programme ``key`` qui ont du son ouvert ; None si on ne peut pas savoir."""
    try:
        mods, reason = _load(_PYCAW)
        if reason:
            return None
        _com_init()
        group = _session_table(mods[0], table).get(key)
        return sorted(group["pids"]) if group else []
    except Exception as exc:
        log.info("sessions audio illisibles : %s", exc)
        return None


def _window_titles() -> dict[int, str]:
    """Titre de la première fenêtre visible de chaque processus (Windows) ; {} ailleurs."""
    if not _is_windows():
        return {}
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32")  # type: ignore[attr-defined]
        proto = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)  # type: ignore[attr-defined]
        user32.EnumWindows.argtypes = [proto, wintypes.LPARAM]
        user32.EnumWindows.restype = wintypes.BOOL
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int
        own = os.getpid()
        titles: dict[int, str] = {}

        def visit(hwnd: Any, _param: Any) -> bool:
            try:
                if not user32.IsWindowVisible(hwnd):
                    return True
                pid = wintypes.DWORD(0)
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                # nos propres fenêtres : leur demander leur titre pourrait bloquer l'interface
                if pid.value == own or pid.value in titles:
                    return True
                buffer = ctypes.create_unicode_buffer(512)
                if user32.GetWindowTextW(hwnd, buffer, 512) > 0 and buffer.value.strip():
                    titles[int(pid.value)] = buffer.value.strip()
            except Exception:
                pass
            return True

        user32.EnumWindows(proto(visit), 0)
        return titles
    except Exception as exc:
        log.debug("titres de fenêtres illisibles : %s", exc)
        return {}


# ---------------------------------------------------------------- liste des applications
@dataclass
class AppInfo:
    """Une application qui a du son ouvert sous Windows."""
    pid: int        # processus de départ du programme
    exe: str        # "Spotify.exe" : c'est ce nom qu'on garde dans la configuration
    name: str       # "Spotify"
    title: str      # titre de sa fenêtre (souvent le morceau en cours), "" si inconnu
    playing: bool   # joue du son en ce moment


def list_audio_apps(include_games: bool = False) -> list[AppInfo]:
    """Applications qui ont du son ouvert, une ligne par programme, celles qui jouent d'abord.

    Jamais d'exception : liste vide si ce n'est pas possible (voir ``available()``).
    Cette appli, le jeu, GeForce NOW et les programmes de Windows ne sont pas proposés
    (``include_games=True`` pour voir quand même le jeu ; cette appli n'est jamais proposée).
    Le travail est fait dans un fil à part et abandonné après quelques secondes : on peut
    l'appeler depuis l'interface sans risquer de la figer longtemps.
    """
    box: list[list[AppInfo]] = []

    def work() -> None:
        try:
            box.append(_list_audio_apps(include_games))
        except Exception as exc:
            log.warning("liste des applications impossible : %s", exc)

    try:
        worker = threading.Thread(target=work, name="appaudio-liste", daemon=True)
        worker.start()
        worker.join(_LIST_TIMEOUT)
    except Exception as exc:
        log.warning("liste des applications impossible : %s", exc)
    return box[0] if box else []


def _list_audio_apps(include_games: bool) -> list[AppInfo]:
    mods, reason = _load(_PSUTIL, _PYCAW)
    if reason:
        return []
    psutil, pycaw_utils = mods
    _com_init()
    table = _process_table(psutil)
    own_pid = _own_pid()
    groups = _session_table(pycaw_utils, table)
    titles: dict[int, str] | None = None
    apps: list[AppInfo] = []
    for key, group in groups.items():
        if key in _SYSTEM_EXES:
            continue
        try:
            plan = _plan(psutil, table, key, own_pid=own_pid, allow_game=include_games,
                         session_pids=lambda g=group: g["pids"])
        except Exception as exc:
            log.debug("programme %s illisible : %s", key, exc)
            continue
        if plan.error is not None:
            continue
        if titles is None:
            titles = _window_titles()
        members = sorted(p.pid for p in table.values() if p.name.lower() == key)
        order = plan.roots + members + sorted(group["pids"])
        title = next((titles[p] for p in order if p in titles), "")
        apps.append(AppInfo(pid=order[0], exe=group["exe"], name=pretty_name(group["exe"]),
                            title=title or group["label"], playing=bool(group["playing"])))
    apps.sort(key=lambda app: (not app.playing, app.name.lower(), app.exe.lower()))
    return apps


# ---------------------------------------------------------------- traitement du son
class _Meter:
    """Crête récente (0..1) qui retombe toute seule quand plus rien n'arrive."""

    HALF_LIFE = 0.15

    def __init__(self, clock: Callable[[], float] = time.monotonic):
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


class _LinearResampler:
    """Change de fréquence par interpolation linéaire, en gardant son état entre deux blocs.

    Le résultat ne dépend pas du découpage en blocs : pas de clic aux frontières.
    """

    def __init__(self, src_rate: int, dst_rate: int):
        self.step = float(src_rate) / float(dst_rate)  # échantillons d'entrée par sortie
        self._prev = np.float32(0.0)
        self._pos = 1.0  # position de la prochaine sortie ; 0 = dernier échantillon du bloc d'avant

    def reset(self) -> None:
        self._prev = np.float32(0.0)
        self._pos = 1.0

    def process(self, x: np.ndarray, speed: float = 1.0) -> np.ndarray:
        """``speed`` > 1 : on avance un peu plus vite dans l'entrée (moins de sorties)."""
        n = len(x)
        if n == 0:
            return np.zeros(0, dtype=np.float32)
        step = self.step * speed
        pos = self._pos
        ext = np.empty(n + 1, dtype=np.float32)
        ext[0] = self._prev
        ext[1:] = x
        self._prev = ext[n]
        if pos > n:
            self._pos = pos - n
            return np.zeros(0, dtype=np.float32)
        count = int((n - pos) // step) + 1
        where = pos + step * np.arange(count, dtype=np.float64)
        index = np.minimum(where.astype(np.int64), n - 1)
        frac = (where - index).astype(np.float32)
        low = ext[index]
        out = low + frac * (ext[index + 1] - low)
        self._pos = pos + count * step - n
        return out


_IDLE, _PLAY, _FADE_OUT = 0, 1, 2
_RAMP_UP = np.arange(1, _FADE + 1, dtype=np.float32) / _FADE          # 1/64 … 1
_RAMP_DOWN = np.arange(_FADE - 1, -1, -1, dtype=np.float32) / _FADE   # 63/64 … 0


class _Stream:
    """Le son d'une capture : converti en mono à la bonne fréquence, rangé dans un tampon tournant.

    Un fil écrit (``on_data``, appelé par proc-tap), un autre lit (``read``, le mixeur).
    Le tampon garde une petite réserve pour absorber les à-coups ; la vitesse de conversion est
    retouchée de quelques dixièmes de pour cent pour que la réserve reste stable quand l'horloge
    de l'application et celle du faux micro ne battent pas exactement pareil.
    Reprise et coupure se font en fondu (64 échantillons) : jamais de clic.
    """

    def __init__(self, target_rate: int, max_latency: float, meter: _Meter | None = None):
        self.rate = int(target_rate)
        self.capacity = max(_FADE * 8, int(round(self.rate * max(0.02, float(max_latency)))))
        self.target = max(_FADE * 2, int(self.capacity * 0.4))
        self.closed = False
        self.underruns = 0   # le lecteur a manqué de son en pleine musique
        self.overruns = 0    # trop de son d'un coup : le plus vieux a été jeté
        self.drift_gain = _DRIFT_GAIN
        self.last_data = time.monotonic()
        self._meter = meter
        self._resampler = _LinearResampler(SOURCE_RATE, self.rate)
        self._buf = np.zeros(self.capacity, dtype=np.float32)
        self._lock = threading.Lock()
        self._r = 0              # prochain échantillon à lire
        self._n = 0              # échantillons en attente
        self._state = _IDLE
        self._fade_in = _FADE    # avancement du fondu d'entrée (_FADE = terminé)
        self._fade_out = 0       # avancement du fondu de sortie
        self._block = 0          # plus grand bloc demandé par le lecteur
        self._fill_avg = float(self.target)

    # -- réglage de la réserve
    def _setpoint(self) -> int:
        """Réserve visée : assez pour un bloc et demi du lecteur, sans dépasser le tampon."""
        return int(min(max(self.target, self._block * 3 // 2), self.capacity * 0.7))

    # -- écriture (fil de capture)
    def on_data(self, data: bytes, _frames: int = -1) -> None:
        """Rappel de proc-tap : ``data`` = float32 entrelacé 48 kHz stéréo (``_frames`` vaut -1)."""
        if self.closed or not data:
            return
        usable = len(data) - len(data) % _FRAME_BYTES
        if usable <= 0:
            return
        self.last_data = time.monotonic()
        stereo = np.frombuffer(data, dtype="<f4", count=usable // 4).reshape(-1, SOURCE_CHANNELS)
        mono = (stereo[:, 0] + stereo[:, 1]) * np.float32(0.5)
        if not np.isfinite(mono).all():
            mono = np.nan_to_num(mono, nan=0.0, posinf=0.0, neginf=0.0)
        np.clip(mono, -1.0, 1.0, out=mono)
        if self._meter is not None:
            self._meter.feed(float(np.abs(mono).max()))
        with self._lock:
            speed = self._speed(len(mono))
        out = self._resampler.process(mono, speed)
        with self._lock:
            if not self.closed:
                self._write(out)

    def _speed(self, n_in: int) -> float:
        if self._state != _PLAY or self.drift_gain <= 0.0:
            return 1.0
        alpha = min(1.0, (n_in / SOURCE_RATE) / _DRIFT_TAU)
        self._fill_avg += alpha * (self._n - self._fill_avg)
        error = (self._fill_avg - self._setpoint()) / self.rate  # secondes de trop en réserve
        return 1.0 + min(_DRIFT_MAX, max(-_DRIFT_MAX, self.drift_gain * error))

    def _write(self, x: np.ndarray) -> None:
        m = len(x)
        if m == 0:
            return
        cap = self.capacity
        if self._n + m > cap:
            # Débordement : on jette le plus vieux. On garde juste de quoi finir en fondu ce qui
            # était en cours, puis le plus récent (une réserve), qui entre en fondu.
            self.overruns += 1
            keep = self._setpoint()
            if m > keep:
                x = x[m - keep:]
                m = keep
            old = min(self._n, _FADE)
            if old:
                where = (self._r + np.arange(old)) % cap
                self._buf[where] *= np.arange(old - 1, -1, -1, dtype=np.float32) / old
            self._n = old
            head = min(m, _FADE)
            x[:head] *= _RAMP_UP[:head]
            self._fill_avg = float(keep)
        w = (self._r + self._n) % cap
        first = min(m, cap - w)
        self._buf[w:w + first] = x[:first]
        if m > first:
            self._buf[:m - first] = x[first:]
        self._n += m

    # -- lecture (fil audio)
    def _take(self, out: np.ndarray, pos: int, count: int) -> None:
        r = self._r
        first = min(count, self.capacity - r)
        out[pos:pos + first] = self._buf[r:r + first]
        if count > first:
            out[pos + first:pos + count] = self._buf[:count - first]
        self._r = (r + count) % self.capacity
        self._n -= count

    def read(self, frames: int) -> np.ndarray:
        out = np.zeros(frames, dtype=np.float32)
        if frames <= 0:
            return out
        with self._lock:
            closed = self.closed  # fermé : on finit en fondu ce qui était en cours, puis silence
            if frames > self._block:
                self._block = frames
            pos = 0
            while pos < frames:
                if self._state == _IDLE:
                    if closed or self._n < self._setpoint():
                        break  # on attend d'avoir une réserve : silence
                    self._state = _PLAY
                    self._fade_in = 0
                    self._fill_avg = float(self._setpoint())
                if self._state == _PLAY:
                    # on garde toujours de quoi finir en fondu
                    count = 0 if closed else min(frames - pos, self._n - _FADE)
                    if count > 0:
                        self._take(out, pos, count)
                        if self._fade_in < _FADE:
                            m = min(count, _FADE - self._fade_in)
                            out[pos:pos + m] *= _RAMP_UP[self._fade_in:self._fade_in + m]
                            self._fade_in += m
                        pos += count
                    if pos >= frames:
                        break
                    self._state = _FADE_OUT  # plus assez de son : on termine en douceur
                    self._fade_out = _FADE - self._fade_in if self._fade_in < _FADE else 0
                    if not closed:
                        self.underruns += 1
                if self._state == _FADE_OUT:
                    count = min(frames - pos, _FADE - self._fade_out, self._n)
                    if count > 0:
                        self._take(out, pos, count)
                        out[pos:pos + count] *= _RAMP_DOWN[self._fade_out:self._fade_out + count]
                        self._fade_out += count
                        pos += count
                    if self._fade_out >= _FADE or self._n == 0:
                        self._state = _IDLE
                    else:
                        break  # bloc plein : le fondu continue au bloc suivant
        return out

    @property
    def fill(self) -> int:
        return self._n


# ---------------------------------------------------------------- la source
def _is_process_specific(capture: Any) -> bool | None:
    """La capture vise-t-elle bien UN programme ? None si on ne peut pas le savoir."""
    try:
        return bool(capture._backend._native.is_process_specific())
    except Exception as exc:
        log.warning("impossible de vérifier la capture : %s", exc)
        return None


def _quiet_stop(capture: Any) -> None:
    try:
        capture.stop()
    except Exception as exc:
        log.debug("arrêt de capture : %s", exc)


@dataclass
class _Capture:
    capture: Any
    stream: _Stream
    born: float       # heure de création du processus (pour repérer un numéro réutilisé)
    opened: float


class AppAudioSource:
    """Lit le son d'une application dans un tampon tournant, prêt à être mixé.

    ``exe`` est le nom du programme (« Spotify.exe ») : on le suit même s'il est fermé puis
    relancé. ``read(frames)`` rend toujours ``frames`` échantillons mono float32 à ``target_rate``
    (des zéros si rien ne joue) et n'attend jamais. Le volume est à appliquer par le mixeur.

    Dans le mixeur::

        musique = AppAudioSource("Spotify.exe", frequence_du_faux_micro)
        musique.start()                      # rend la main tout de suite
        ...
        bloc += musique.read(frames) * volume    # dans le rappel audio
        ...
        musique.close()

    ``max_latency`` est la taille du tampon : le retard de la musique est d'environ 40 % de
    cette durée, et les blocs demandés doivent rester bien plus courts qu'elle.
    """

    def __init__(self, exe: str, target_rate: int, *, max_latency: float = 0.2,
                 scan_interval: float = 2.0, allow_game: bool = False):
        self.exe = str(exe or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
        if self.exe and "." not in self.exe:
            self.exe += ".exe"               # « Spotify » -> « Spotify.exe »
        self.name = pretty_name(self.exe)
        self.target_rate = int(target_rate)
        self.max_latency = float(max_latency)
        self.scan_interval = max(0.02, float(scan_interval))
        self.allow_game = bool(allow_game)
        self.attached = False            # une capture tourne sur le programme
        self.error: str | None = None    # message en français, ou None
        self._key = self.exe.lower()
        self._meter = _Meter()
        self._streams: tuple[_Stream, ...] = ()
        self._pids: tuple[int, ...] = ()
        self._ctl = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop: threading.Event | None = None

    # -- état
    @property
    def level(self) -> float:
        """Crête récente du son de l'application (0..1), pour un vumètre."""
        return self._meter.value()

    @property
    def running(self) -> bool:
        thread = self._thread
        return thread is not None and thread.is_alive()

    @property
    def pids(self) -> tuple[int, ...]:
        """Processus actuellement captés."""
        return self._pids

    @property
    def status(self) -> str:
        """Une phrase simple pour l'interface."""
        if self.error:
            return self.error
        if self.attached:
            return f"{self.name} : son repris."
        if self.running:
            return f"En attente de {self.name}… Lance-le et mets de la musique."
        return "Musique arrêtée."

    # -- marche / arrêt
    def start(self) -> None:
        """Lance la surveillance (rend la main tout de suite). Sans effet si déjà lancée."""
        with self._ctl:
            if self._thread is not None and self._thread.is_alive():
                return
            self.error = None
            if not self._key:
                self.error = _MSG_NO_APP
                return
            mods, reason = _load(_PSUTIL, _PROCTAP)
            if reason:
                self.error = reason
                return
            psutil, proctap = mods
            stop = threading.Event()
            thread = threading.Thread(target=self._run, args=(stop, psutil, proctap),
                                      name="appaudio-surveillance", daemon=True)
            self._stop, self._thread = stop, thread
            thread.start()

    def close(self) -> None:
        """Arrête tout proprement. ``read`` finit en fondu (64 échantillons) puis rend des zéros."""
        with self._ctl:
            thread, stop = self._thread, self._stop
            self._thread, self._stop = None, None
            for stream in self._streams:
                stream.closed = True   # on les garde : la lecture en cours s'éteint en douceur
            self._pids, self.attached = (), False
        self._meter.reset()
        if stop is not None:
            stop.set()
        if thread is not None and thread is not threading.current_thread():
            thread.join(_CLOSE_TIMEOUT)
            if thread.is_alive():
                log.warning("la surveillance de %s met du temps à s'arrêter", self.exe)

    # -- lecture (fil audio)
    def read(self, frames: int) -> np.ndarray:
        """``frames`` échantillons mono float32 ; zéros si rien ne joue. Ne bloque jamais."""
        frames = max(0, int(frames))
        streams = self._streams
        if not streams:
            return np.zeros(frames, dtype=np.float32)
        out = streams[0].read(frames)
        if len(streams) > 1:
            for stream in streams[1:]:
                out += stream.read(frames)
            np.clip(out, -1.0, 1.0, out=out)
        return out

    # -- surveillance (fil à part : c'est lui seul qui ouvre et ferme les captures)
    def _run(self, stop: threading.Event, psutil: Any, proctap: Any) -> None:
        captures: dict[int, _Capture] = {}
        state: dict[str, Any] = {"not_specific": 0, "gave_up": False, "retry": {}}
        try:
            while not stop.is_set():
                try:
                    error = self._scan(stop, psutil, proctap, captures, state)
                except Exception as exc:
                    log.exception("surveillance de %s", self.exe)
                    error = f"Problème pendant la recherche de {self.name} ({type(exc).__name__})."
                self._publish(captures, error)
                stop.wait(self.scan_interval)
        finally:
            for pid in list(captures):
                self._drop(captures, pid)
            self._publish(captures, None, final=True)

    def _publish(self, captures: dict[int, _Capture], error: str | None,
                 final: bool = False) -> None:
        with self._ctl:
            if self._thread is not threading.current_thread():
                return  # close() est passé : ce fil ne décide plus de rien
            self._streams = tuple(c.stream for c in captures.values())
            self._pids = tuple(captures)
            self.attached = bool(captures)
            if not final:
                self.error = error

    @staticmethod
    def _drop(captures: dict[int, _Capture], pid: int) -> None:
        item = captures.pop(pid, None)
        if item is None:
            return
        item.stream.closed = True  # les rappels en retard seront ignorés
        _quiet_stop(item.capture)

    def _scan(self, stop: threading.Event, psutil: Any, proctap: Any,
              captures: dict[int, _Capture], state: dict[str, Any]) -> str | None:
        table = _process_table(psutil)
        plan = _plan(psutil, table, self._key, own_pid=_own_pid(), allow_game=self.allow_game,
                     session_pids=lambda: _session_pids(self._key, table))
        now = time.monotonic()
        for pid, item in list(captures.items()):
            born = plan.targets.get(pid)
            if born is None or abs(born - item.born) > 1.0:
                self._drop(captures, pid)   # programme fermé, relancé, ou devenu interdit
            elif now - max(item.opened, item.stream.last_data) > _IDLE_REOPEN:
                self._drop(captures, pid)   # plus rien depuis longtemps : on rouvre, au cas où
        retry: dict[int, tuple[int, float]] = state["retry"]
        for pid in [p for p in retry if p not in plan.targets]:
            del retry[pid]
        if plan.error is not None:
            return plan.error
        if state["gave_up"]:
            return _MSG_NOT_SPECIFIC
        error: str | None = None
        for pid, born in plan.targets.items():
            if stop.is_set():
                break
            if pid in captures:
                continue
            fails, not_before = retry.get(pid, (0, 0.0))
            if now < not_before:
                error = error or self._msg_retry()
                continue
            problem = self._open(psutil, proctap, captures, state, pid, born)
            if problem is None:
                retry.pop(pid, None)
            else:
                wait = min(_RETRY_MAX, self.scan_interval * 2 ** fails)
                retry[pid] = (fails + 1, time.monotonic() + wait)
                error = error or problem
        return error

    def _msg_retry(self) -> str:
        return f"Impossible de reprendre le son de {self.name} pour l'instant. Je réessaie."

    def _open(self, psutil: Any, proctap: Any, captures: dict[int, _Capture],
              state: dict[str, Any], pid: int, born: float) -> str | None:
        """Ouvre la capture d'un processus ; rend None si c'est bon, sinon le message."""
        stream = _Stream(self.target_rate, self.max_latency, self._meter)
        try:
            capture = proctap.ProcessAudioCapture(pid, on_data=stream.on_data)
        except Exception as exc:
            log.warning("capture de %s (pid %s) impossible : %s", self.exe, pid, exc)
            return self._msg_retry()
        if _is_process_specific(capture) is not True:
            # proc-tap s'est rabattu sur « tout le son du PC » : on ne démarre surtout pas
            _quiet_stop(capture)
            try:
                alive = bool(psutil.pid_exists(pid))
            except Exception:
                alive = True
            if not alive:
                return self._msg_retry()  # le programme vient de se fermer
            state["not_specific"] += 1
            if state["not_specific"] >= 3:
                state["gave_up"] = True
            return _MSG_NOT_SPECIFIC
        try:
            capture.start()
        except Exception as exc:
            log.warning("démarrage de la capture de %s impossible : %s", self.exe, exc)
            _quiet_stop(capture)
            return self._msg_retry()
        state["not_specific"] = 0
        captures[pid] = _Capture(capture, stream, born, time.monotonic())
        return None
