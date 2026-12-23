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
* rien n'arrive quand l'appli ne joue rien : le tampon se vide et ``read`` rend des zéros ;
  baissée ou coupée dans le mélangeur de Windows, elle arrive baissée ou muette (pour les
  coéquipiers aussi : ``silent`` le dit au bout de 3 s) ;
* le fil de lecture de proc-tap se réveille toutes les millisecondes : on ne le lance pas, on
  lit nous-mêmes son lecteur interne (``_backend``) toutes les 10 ms, pour toutes les captures ;
* ouvrir une capture prend jusqu'à ~0,75 s la première fois, mais Python n'est figé qu'une
  petite partie de ce temps (42 ms au plus mesuré sous Windows, 5 ms pour les ouvertures
  suivantes) : le rappel audio du faux micro peut attendre autant, la voix peut avoir un tout
  petit trou. On ouvre donc le moins souvent possible : une fois quand le programme apparaît,
  et jamais « pour voir » tant que Windows ne dit pas que le programme joue.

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
_FADING_KEEP = 1.0       # secondes laissées à une capture coupée pour finir en fondu
_LIST_TIMEOUT = 4.0      # secondes laissées à Windows pour donner la liste des applications
_MAX_CAPTURES = 4        # même programme lancé plusieurs fois : on en suit quatre au plus
_MAX_INSTANCES = 8       # lancements dont on lit l'arbre complet (les autres : voir _plan)
_GUARD_INTERVAL = 0.5    # secondes entre deux contrôles légers des captures ouvertes
_IDLE_REOPEN = 30.0      # secondes sans aucun son reçu avant de demander à Windows si ça joue
_IDLE_REOPEN_MAX = 600.0 # attente maximale quand rouvrir la capture n'a rien changé
_SLOW_OPEN = 1.0         # ouverture ratée qui a duré plus que ça : on n'insiste pas
_RETRY_MAX = 30.0        # attente maximale entre deux essais après un échec
_FADE = 64               # échantillons de fondu à la reprise et à la coupure (pas de clic)
_DRIFT_GAIN = 0.05       # correction de vitesse par seconde d'écart de remplissage
_DRIFT_MAX = 0.005       # jamais plus de 0,5 % (inaudible)
_DRIFT_TAU = 2.0         # secondes de lissage de la mesure de remplissage
_READ_INTERVAL = 0.010   # secondes entre deux lectures des captures (notre propre fil, voir _reader)
_SOUND_PEAK = 1e-4       # crête (-80 dBFS) au-dessus de laquelle une capture « reçoit du son »
_SILENT_AFTER = 3.0      # secondes branché sans aucun son : on dit que rien ne joue
_QUIET_SWAP = 10.0       # plus de _MAX_CAPTURES lancements : capture muette depuis ça -> on essaie un autre
_BENCH = 60.0            # … et celle qu'on a lâchée attend ce temps avant d'être réessayée

_MSG_NOT_WINDOWS = "La musique d'une application ne marche que sous Windows."
_MSG_OLD_WINDOWS = ("Ton Windows est trop ancien : il faut Windows 11 pour reprendre le son "
                    "d'une seule application.")
_MSG_NOT_SPECIFIC = ("Windows n'a pas voulu donner le son de cette seule application (il faut "
                     "Windows 11). La musique reste coupée pour ne pas envoyer tout le son du PC "
                     "dans ton micro.")
_MSG_NO_APP = "Aucune application n'est choisie pour la musique."


def _msg_silent(name: str) -> str:
    return (f"{name} ne joue rien en ce moment (en pause, ou baissé à zéro dans le volume de "
            "Windows). Tes coéquipiers n'entendent pas de musique.")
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
_LAUNCHERS = ("steam", "steamwebhelper", "epicgameslauncher", "battle.net", "galaxyclient",
              "upc", "ubisoftconnect", "eadesktop", "origin", "playnite", "heroic", "xboxpcapp")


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
    if stem in _LAUNCHERS:
        return (f"Évite de choisir {pretty_name(exe)} : le son des jeux lancés depuis ce "
                "programme serait repris aussi, donc envoyé dans ton micro.")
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
    members: dict[int, frozenset[int]] = field(default_factory=dict)   # pid visé -> son arbre


@dataclass(frozen=True)
class _Audio:
    """Ce que Windows dit des sons ouverts, à un instant donné."""
    open: frozenset[int]      # processus du programme demandé qui ont du son ouvert
    playing: frozenset[int]   # processus (tous programmes) dont un son joue en ce moment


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


def _child_name(child: Any, known: _Proc | None) -> str:
    """Nom d'un processus enfant. On ne reprend celui de la table que si c'est bien le même
    processus (même heure de création) : la table peut dater du regard précédent."""
    if known is not None and known.name and known.born > 0.0:
        try:
            if abs(float(child.create_time()) - known.born) <= 1.0:
                return known.name
        except Exception:
            pass
    try:
        return str(child.name() or "")
    except Exception:
        return known.name if known is not None else ""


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
        names[child_pid] = _child_name(child, table.get(child_pid))
    names.pop(pid, None)
    proc = table.get(pid)
    return _Tree(pid, proc.born if proc is not None else 0.0, names)


def _instances(psutil: Any, table: dict[int, _Proc], key: str) -> tuple[list[_Tree], bool]:
    """Un arbre par lancement du programme (le plus ancien processus de chaque arbre).

    Le booléen dit qu'on s'est arrêté à ``_MAX_INSTANCES`` : il reste des lancements non lus.
    """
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
            return trees, any(p.pid not in covered for p in same)
    return trees, False


def _pollution(tree: _Tree, own_pid: int, allow_game: bool) -> str | None:
    """"self" / "game" si capter cet arbre prendrait aussi cette appli ou le jeu."""
    if own_pid in tree.names or tree.root == own_pid:
        return "self"
    if not allow_game and any(is_game(name) for name in tree.names.values()):
        return "game"
    return None


def _clean_subtrees(psutil: Any, table: dict[int, _Proc], pids: Iterable[int], own_pid: int,
                    allow_game: bool) -> dict[int, _Tree]:
    """Arbres de ces processus qu'on peut capter sans prendre le jeu ni cette appli.

    Un processus déjà dans l'arbre d'un autre est retiré : son son serait repris deux fois.
    """
    subs: dict[int, _Tree] = {}
    for pid in pids:
        sub = _tree(psutil, table, pid)
        if sub is not None and _pollution(sub, own_pid, allow_game) is None:
            subs[pid] = sub
    return {pid: sub for pid, sub in subs.items()
            if not any(pid in other.names for other in subs.values())}


def _plan(psutil: Any, table: dict[int, _Proc], exe: str, *, own_pid: int, allow_game: bool,
          audio: Callable[[], _Audio | None], current: Iterable[int] = (),
          quiet: Iterable[int] = (), benched: Iterable[int] = ()) -> _Plan:
    """Décide quels processus capter pour ce programme (ou pourquoi on refuse).

    Plus de ``_MAX_CAPTURES`` lancements : ``quiet`` = captures en cours qui ne reçoivent que du
    silence depuis ``_QUIET_SWAP`` (on préfère essayer un autre lancement), rangées de celle à
    garder le plus longtemps à celle à lâcher d'abord ; ``benched`` = lancements lâchés pour ça
    il y a peu (essayés en dernier).

    ``audio`` n'est appelé que s'il le faut (arbre du programme qui contient le jeu ou cette
    appli, ou programme lancé plus de fois qu'on ne peut en suivre) : il dit quels processus ont
    du son ouvert et lesquels jouent (None si on ne peut pas savoir). ``current`` = processus
    déjà captés : à égalité on les garde, pour ne pas rouvrir de capture pour rien.
    """
    key = _base(exe)
    if not key:
        return _Plan(error=_MSG_NO_APP)
    own = table.get(own_pid)
    if own is not None and own.name.lower() == key:
        return _Plan(error=_MSG_SELF)
    if is_game(key) and not allow_game:
        return _Plan(error=_MSG_GAME)

    asked: list[_Audio | None] = []

    def heard() -> _Audio | None:
        if not asked:
            asked.append(audio())
        return asked[0]

    trees, more = _instances(psutil, table, key)
    plan = _Plan(roots=[t.root for t in trees])
    dirty: list[tuple[_Tree, str]] = []
    for tree in trees:
        kind = _pollution(tree, own_pid, allow_game)
        if kind is None:
            plan.targets[tree.root] = tree.born
            plan.members[tree.root] = frozenset(tree.members)
        else:
            dirty.append((tree, kind))
    if dirty:
        # Le jeu ou cette appli sont dans l'arbre : on ne vise que les processus du programme
        # qui ont du son ouvert, si leur propre arbre est propre.
        message = _msg_tree(dirty[0][1], pretty_name(exe))
        found = heard()
        if found is None:
            return _Plan(error=message, roots=plan.roots)
        in_dirty = sorted(p for p in found.open if any(p in t.members for t, _k in dirty))
        subs = _clean_subtrees(psutil, table, in_dirty, own_pid, allow_game)
        if in_dirty and not subs:
            return _Plan(error=message, roots=plan.roots)
        for pid, sub in subs.items():
            plan.targets[pid] = sub.born
            plan.members[pid] = frozenset(sub.members)
    if more:
        # Trop de lancements pour lire tous les arbres : on ajoute ceux qui ont du son ouvert.
        found = heard()
        if found is not None:
            seen: set[int] = set()
            for tree in trees:
                seen |= tree.members
            late = sorted(p for p in found.open if p not in seen)
            for pid, sub in _clean_subtrees(psutil, table, late, own_pid, allow_game).items():
                plan.targets[pid] = sub.born
                plan.members[pid] = frozenset(sub.members)
    if len(plan.targets) > _MAX_CAPTURES:
        # On ne peut pas tout suivre : d'abord ceux qui jouent, puis ceux qu'on capte déjà et
        # qui reçoivent du son, puis les autres, puis ceux qu'on capte mais qui restent muets
        # (Windows dit « joue » même pour un flux qui n'envoie que du silence), puis ceux qu'on
        # vient de lâcher pour ça ; à égalité ceux qui ont du son ouvert, puis les plus anciens.
        order = list(plan.targets)
        found = heard()
        kept, bench = set(current), set(benched)
        mute = {pid: index for index, pid in enumerate(quiet)}  # ordre : à garder d'abord

        def rank(pid: int) -> tuple[int, int]:
            if pid in kept:
                return (2, mute[pid]) if pid in mute else (0, 0)
            return (3, 0) if pid in bench else (1, 0)

        if found is not None:
            order.sort(key=lambda pid: (not (plan.members[pid] & found.playing), rank(pid),
                                        not (plan.members[pid] & found.open)))
        elif mute or bench:
            # sans Windows : seulement les muets (et ceux qu'on vient de lâcher) après les autres
            order.sort(key=lambda pid: (rank(pid)[0] // 2, rank(pid)))
        chosen = set(order[:_MAX_CAPTURES])
        plan.targets = {pid: born for pid, born in plan.targets.items() if pid in chosen}
        plan.members = {pid: plan.members[pid] for pid in plan.targets}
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
    """Sessions audio regroupées par programme : clé -> exe, pids, active, playing, label.

    ``pids`` = processus qui ont du son ouvert, ``active`` = ceux dont un son joue.
    """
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
                                                      "active": set(), "playing": False,
                                                      "label": ""})
        group["pids"].add(pid)
        if state == 1:
            group["active"].add(pid)
            group["playing"] = True
        if label and not label.startswith("@") and not group["label"]:
            group["label"] = label
    return groups


def _playing(groups: dict[str, dict[str, Any]]) -> frozenset[int]:
    """Tous les processus dont un son joue en ce moment."""
    playing: set[int] = set()
    for group in groups.values():
        playing |= group["active"]
    return frozenset(playing)


def _audio_state(key: str, table: dict[int, _Proc]) -> _Audio | None:
    """Sons ouverts du programme ``key`` et processus qui jouent ; None si on ne peut pas savoir."""
    try:
        mods, reason = _load(_PYCAW)
        if reason:
            return None
        _com_init()
        groups = _session_table(mods[0], table)
        group = groups.get(key)
        return _Audio(frozenset(group["pids"]) if group else frozenset(), _playing(groups))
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


_list_lock = threading.Lock()
_list_jobs: dict[bool, tuple[threading.Thread, float]] = {}   # travail en cours, heure de départ
_list_last: dict[bool, list[AppInfo]] = {}                    # dernière liste obtenue


def list_audio_apps(include_games: bool = False) -> list[AppInfo]:
    """Applications qui ont du son ouvert, une ligne par programme, celles qui jouent d'abord.

    Jamais d'exception : liste vide si ce n'est pas possible (voir ``available()``).
    Cette appli, le jeu, GeForce NOW et les programmes de Windows ne sont pas proposés
    (``include_games=True`` pour voir quand même le jeu ; cette appli n'est jamais proposée).

    L'appel dure d'habitude quelques millisecondes, mais jusqu'à 4 secondes si Windows tarde :
    depuis l'interface, appelle-le dans un fil, pas dans la boucle de tkinter. Le travail est
    fait dans un fil à part, un seul à la fois : tant que Windows ne répond pas, les appels
    suivants rendent tout de suite la dernière liste connue (vide s'il n'y en a pas).
    """
    flag = bool(include_games)
    try:
        with _list_lock:
            job = _list_jobs.get(flag)
            if job is None or not job[0].is_alive():
                worker = threading.Thread(target=_list_work, args=(flag,), name="appaudio-liste",
                                          daemon=True)
                job = (worker, time.monotonic())
                _list_jobs[flag] = job
                worker.start()
        worker, started = job
        worker.join(max(0.0, started + _LIST_TIMEOUT - time.monotonic()))
    except Exception as exc:
        log.warning("liste des applications impossible : %s", exc)
    with _list_lock:
        return list(_list_last.get(flag, ()))


def _list_work(flag: bool) -> None:
    try:
        apps = _list_audio_apps(flag)
    except Exception as exc:
        log.warning("liste des applications impossible : %s", exc)
        apps = []
    with _list_lock:
        _list_last[flag] = apps


def _list_audio_apps(include_games: bool) -> list[AppInfo]:
    mods, reason = _load(_PSUTIL, _PYCAW)
    if reason:
        return []
    psutil, pycaw_utils = mods
    _com_init()
    table = _process_table(psutil)
    own_pid = _own_pid()
    groups = _session_table(pycaw_utils, table)
    playing = _playing(groups)
    titles: dict[int, str] | None = None
    apps: list[AppInfo] = []
    for key, group in groups.items():
        if key in _SYSTEM_EXES:
            continue
        try:
            plan = _plan(psutil, table, key, own_pid=own_pid, allow_game=include_games,
                         audio=lambda g=group: _Audio(frozenset(g["pids"]), playing))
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
        self.last_sound = self.last_data   # dernier paquet qui n'était pas du silence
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
        peak = float(np.abs(mono).max()) if len(mono) else 0.0
        if peak > _SOUND_PEAK:
            self.last_sound = self.last_data
        if self._meter is not None:
            self._meter.feed(peak)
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
            # Débordement : on jette le plus vieux. On garde de quoi finir en fondu ce qui était
            # en cours, puis le plus récent (une réserve entière : fin du tampon + ce paquet),
            # qui entre en fondu.
            self.overruns += 1
            keep = self._setpoint()
            if m > keep:
                x = x[m - keep:]
                m = keep
            old = min(self._n, _FADE)
            if old:
                where = (self._r + np.arange(old)) % cap
                self._buf[where] *= np.arange(old - 1, -1, -1, dtype=np.float32) / old
            tail = min(self._n - old, keep - m)
            if tail > 0:
                recent = self._buf[(self._r + self._n - tail + np.arange(tail)) % cap]
                head = min(tail, _FADE)
                recent[:head] *= _RAMP_UP[:head]
                self._buf[(self._r + old + np.arange(tail)) % cap] = recent
                self._n = old + tail
            else:
                self._n = old
                head = min(m, _FADE)
                x[:head] *= _RAMP_UP[:head]
            self._fill_avg = float(self._n + m)   # le remplissage réel, pour la correction de vitesse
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

    @property
    def finished(self) -> bool:
        """Fermé et éteint : il n'en sortira plus rien."""
        return self.closed and self._state == _IDLE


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


def _backend_of(capture: Any) -> Any | None:
    """Le lecteur interne de proc-tap (``_backend`` : start, read, stop), ou None s'il a changé.

    On le lit nous-mêmes (``_reader``) au lieu de lancer le fil de proc-tap : celui-ci se
    réveille toutes les millisecondes (~2 % d'un cœur par capture, mesuré sous Windows).
    """
    backend = getattr(capture, "_backend", None)
    if backend is None:
        return None
    if all(callable(getattr(backend, name, None)) for name in ("start", "read", "stop")):
        return backend
    return None


@dataclass
class _Capture:
    capture: Any
    stream: _Stream
    born: float       # heure de création du processus (pour repérer un numéro réutilisé)
    opened: float
    checked: float    # dernier moment où on a vérifié qu'il est normal de ne rien recevoir
    idle_wait: float  # secondes de silence avant la prochaine vérification
    backend: Any = None  # lu par notre fil de lecture (None : proc-tap lit lui-même)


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

    À savoir : au moment où la capture s'ouvre (programme trouvé, ou relancé), Python peut être
    figé un court instant pendant que Windows répond (42 ms au plus mesurés, aucun trou mesuré
    dans le faux micro) : on ouvre donc le moins souvent possible. ``last_open_seconds`` dit
    combien de temps l'ouverture a duré et ``open_count`` combien de fois c'est arrivé (les
    deux sont aussi écrits dans le journal).

    Les captures ouvertes sont lues par UN fil de l'appli (``_reader``, toutes les 10 ms), pas
    par le fil de proc-tap (un par capture, réveillé toutes les millisecondes). ``silent`` dit
    quand l'application, branchée, ne donne que du silence (en pause, coupée dans Windows).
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
        self.open_count = 0              # captures ouvertes depuis la création (diagnostic)
        self.last_open_seconds = 0.0     # durée de la dernière ouverture (Python figé pendant)
        self._key = self.exe.lower()
        self._meter = _Meter()
        self._streams: tuple[_Stream, ...] = ()
        self._pids: tuple[int, ...] = ()
        self._ctl = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop: threading.Event | None = None
        self._live: tuple[_Stream, ...] = ()   # flux des captures en cours (sans ceux en fondu)
        # lecture des captures par notre propre fil (voir _backend_of)
        self._read_lock = threading.Lock()
        self._readers: tuple[tuple[Any, _Stream], ...] = ()
        self._wake = threading.Event()
        self._reader_thread: threading.Thread | None = None
        self.read_errors = 0               # lectures ratées (diagnostic)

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
    def silent_for(self) -> float:
        """Secondes depuis le dernier son (non muet) reçu de l'application ; 0 si pas branché.

        Le son est mesuré tel que Windows le donne, avant le volume de la musique et la baisse :
        programme en pause, coupé ou mis à zéro dans le mélangeur de Windows -> silence.
        """
        live = self._live
        if not self.attached or not live:
            return 0.0
        try:
            last = max(stream.last_sound for stream in live)
        except ValueError:
            return 0.0
        return max(0.0, time.monotonic() - last)

    @property
    def silent(self) -> bool:
        """Branché, mais rien n'est arrivé depuis ``_SILENT_AFTER`` secondes."""
        return self.silent_for > _SILENT_AFTER

    @property
    def status(self) -> str:
        """Une phrase simple pour l'interface."""
        if self.error:
            return self.error
        if self.attached:
            if self.silent:
                return _msg_silent(self.name)
            return f"{self.name} : branché, tes coéquipiers entendent la musique."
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
            reader = threading.Thread(target=self._reader, args=(stop,),
                                      name="appaudio-lecture", daemon=True)
            self._stop, self._thread, self._reader_thread = stop, thread, reader
            self._wake.clear()
            thread.start()
            reader.start()

    def close(self) -> None:
        """Arrête tout proprement. ``read`` finit en fondu (64 échantillons) puis rend des zéros."""
        with self._ctl:
            thread, stop, reader = self._thread, self._stop, self._reader_thread
            self._thread, self._stop, self._reader_thread = None, None, None
            for stream in self._streams:
                stream.closed = True   # on les garde : la lecture en cours s'éteint en douceur
            self._pids, self.attached, self._live = (), False, ()
        self._meter.reset()
        if stop is not None:
            stop.set()
        self._wake.set()
        if thread is not None and thread is not threading.current_thread():
            thread.join(_CLOSE_TIMEOUT)
            if thread.is_alive():
                log.warning("la surveillance de %s met du temps à s'arrêter", self.exe)
        if reader is not None and reader is not threading.current_thread():
            reader.join(_CLOSE_TIMEOUT)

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

    # -- lecture des captures (fil à part, toutes les 10 ms ; jamais dans le rappel audio)
    def _reader(self, stop: threading.Event) -> None:
        """Vide le tampon de Windows de chaque capture et range le son dans son flux.

        Un seul fil pour toutes les captures, réveillé toutes les ``_READ_INTERVAL`` (le tampon
        de Windows garde bien plus que ça). Sans capture, il dort.
        """
        failed: set[int] = set()
        while not stop.is_set():
            readers = self._readers
            if not readers:
                self._wake.wait(0.5)
                self._wake.clear()
                continue
            with self._read_lock:   # _drop attend la fin de ce tour avant d'arrêter une capture
                for backend, stream in self._readers:
                    try:
                        for _ in range(64):     # jamais sans fin, même si Windows en rend trop
                            data = backend.read()
                            if not data:
                                break
                            stream.on_data(data)
                    except Exception as exc:
                        self.read_errors += 1
                        if id(backend) not in failed:
                            failed.add(id(backend))
                            log.warning("lecture de la capture de %s : %s", self.exe, exc)
            time.sleep(_READ_INTERVAL)

    def _add_reader(self, backend: Any, stream: _Stream) -> None:
        with self._read_lock:
            self._readers = self._readers + ((backend, stream),)
        self._wake.set()

    def _remove_reader(self, backend: Any) -> None:
        if backend is None:
            return
        with self._read_lock:   # après ça, plus aucune lecture en cours de ce lecteur
            self._readers = tuple(r for r in self._readers if r[0] is not backend)

    # -- surveillance (fil à part : c'est lui seul qui ouvre et ferme les captures)
    def _run(self, stop: threading.Event, psutil: Any, proctap: Any) -> None:
        captures: dict[int, _Capture] = {}
        state: dict[str, Any] = {"not_specific": 0, "gave_up": False, "retry": {}, "idle": {},
                                 "table": {}, "fading": []}
        next_scan = 0.0
        try:
            while not stop.is_set():
                if time.monotonic() >= next_scan:
                    try:
                        error = self._scan(stop, psutil, proctap, captures, state)
                    except Exception as exc:
                        log.exception("surveillance de %s", self.exe)
                        # le détail reste dans le journal (ci-dessus) ; la boucle réessaie
                        error = (f"Je n'arrive pas à trouver {self.name} pour l'instant. "
                                 "Je réessaie tout seul.")
                    self._publish(captures, error, state)
                    next_scan = time.monotonic() + self.scan_interval
                elif captures and self.scan_interval > _GUARD_INTERVAL:
                    try:
                        problem = self._guard(psutil, captures, state)
                    except Exception:
                        log.exception("contrôle des captures de %s", self.exe)
                        problem = None
                    if problem is not None:
                        self._publish(captures, problem, state)
                        next_scan = 0.0     # regard complet tout de suite
                        continue
                wait = next_scan - time.monotonic()
                if captures:
                    wait = min(wait, _GUARD_INTERVAL)
                stop.wait(max(0.005, wait))
        finally:
            for pid in list(captures):
                self._drop(captures, pid, state)
            self._publish(captures, None, state, final=True)

    def _publish(self, captures: dict[int, _Capture], error: str | None, state: dict[str, Any],
                 final: bool = False) -> None:
        # Une capture coupée en pleine musique reste lue un instant : elle finit en fondu.
        now = time.monotonic()
        fading: list[tuple[_Stream, float]] = state["fading"]
        fading[:] = [(stream, since) for stream, since in fading
                     if not stream.finished and now - since < _FADING_KEEP]
        with self._ctl:
            if self._thread is not threading.current_thread():
                return  # close() est passé : ce fil ne décide plus de rien
            self._streams = (tuple(c.stream for c in captures.values())
                             + tuple(stream for stream, _since in fading))
            self._pids = tuple(captures)
            self._live = tuple(c.stream for c in captures.values())
            self.attached = bool(captures)
            if not final:
                self.error = error

    def _drop(self, captures: dict[int, _Capture], pid: int, state: dict[str, Any]) -> None:
        item = captures.pop(pid, None)
        if item is None:
            return
        item.stream.closed = True  # les rappels en retard seront ignorés
        if not item.stream.finished:
            state["fading"].append((item.stream, time.monotonic()))
        self._remove_reader(item.backend)
        _quiet_stop(item.capture)

    def _guard(self, psutil: Any, captures: dict[int, _Capture],
               state: dict[str, Any]) -> str | None:
        """Contrôle léger entre deux regards complets : le jeu (ou cette appli) vient-il d'être
        lancé depuis le programme capté ? Si oui on coupe tout de suite et on rend le message."""
        problem: str | None = None
        own_pid = _own_pid()
        for pid in list(captures):
            tree = _tree(psutil, state["table"], pid)
            if tree is None:
                continue  # programme fermé : le regard complet s'en occupe
            kind = _pollution(tree, own_pid, self.allow_game)
            if kind is not None:
                log.info("capture de %s (pid %s) coupée : %s dans son arbre", self.exe, pid, kind)
                self._drop(captures, pid, state)
                problem = problem or _msg_tree(kind, self.name)
        return problem

    def _scan(self, stop: threading.Event, psutil: Any, proctap: Any,
              captures: dict[int, _Capture], state: dict[str, Any]) -> str | None:
        table = _process_table(psutil)
        state["table"] = table
        asked: list[_Audio | None] = []

        def audio() -> _Audio | None:   # Windows n'est interrogé qu'une fois par regard, au plus
            if not asked:
                asked.append(_audio_state(self._key, table))
            return asked[0]

        now = time.monotonic()
        bench: dict[int, float] = state.setdefault("bench", {})
        for pid in [p for p, since in bench.items() if now - since >= _BENCH]:
            del bench[pid]
        # Captures muettes depuis _QUIET_SWAP. Celle qui a déjà donné du son (le lecteur mis en
        # pause) est gardée le plus longtemps : on lâche d'abord celles qui n'ont jamais rien
        # donné, sinon la musique ne repartirait pas quand tu la relances.
        silent = [(pid, item) for pid, item in captures.items()
                  if now - max(item.opened, item.stream.last_sound) > _QUIET_SWAP]
        silent.sort(key=lambda entry: (entry[1].stream.last_sound <= entry[1].opened,
                                       -entry[1].stream.last_sound))
        quiet = tuple(pid for pid, _item in silent)
        plan = _plan(psutil, table, self._key, own_pid=_own_pid(), allow_game=self.allow_game,
                     audio=audio, current=tuple(captures), quiet=quiet, benched=tuple(bench))
        for pid in quiet:
            if pid not in plan.targets and plan.error is None and pid in table:
                bench[pid] = now  # lâchée parce que muette : réessayée plus tard, en dernier
                log.info("capture de %s (pid %s) muette depuis %.0f s : on essaie un autre "
                         "lancement", self.exe, pid, _QUIET_SWAP)
        idle: dict[int, float] = state["idle"]
        for pid, item in list(captures.items()):
            born = plan.targets.get(pid)
            if born is None or abs(born - item.born) > 1.0:
                self._drop(captures, pid, state)   # programme fermé, relancé, ou interdit
                continue
            if item.stream.last_data > item.opened:
                item.idle_wait = _IDLE_REOPEN          # du son est arrivé : capture vivante
            if now - max(item.checked, item.stream.last_data) <= item.idle_wait:
                continue
            # Plus rien depuis longtemps. Normal si le programme est en pause : on garde la
            # capture (en rouvrir une peut figer Python ~40 ms, donc la voix). On ne rouvre que
            # si Windows dit qu'il joue, et de moins en moins souvent si ça ne change rien.
            heard = audio()
            if heard is not None and plan.members.get(pid, frozenset()) & heard.playing:
                log.info("capture de %s (pid %s) muette alors qu'il joue : on la rouvre",
                         self.exe, pid)
                idle[pid] = min(_IDLE_REOPEN_MAX, item.idle_wait * 2)
                self._drop(captures, pid, state)
            else:
                item.checked = now
        retry: dict[int, tuple[int, float]] = state["retry"]
        for pid in [p for p in retry if p not in plan.targets]:
            del retry[pid]
        for pid in [p for p in idle if p not in plan.targets]:
            del idle[pid]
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
            if state["gave_up"]:
                break
        return error

    def _msg_retry(self) -> str:
        return f"Impossible de reprendre le son de {self.name} pour l'instant. Je réessaie."

    def _open(self, psutil: Any, proctap: Any, captures: dict[int, _Capture],
              state: dict[str, Any], pid: int, born: float) -> str | None:
        """Ouvre la capture d'un processus ; rend None si c'est bon, sinon le message.

        Tout Python est figé pendant que Windows prépare la capture (voir en tête du module) :
        la durée est notée dans ``last_open_seconds`` et dans le journal.
        """
        stream = _Stream(self.target_rate, self.max_latency, self._meter)
        began = time.perf_counter()
        try:
            capture = proctap.ProcessAudioCapture(pid, on_data=stream.on_data)
        except Exception as exc:
            self._opened_in(pid, time.perf_counter() - began)
            log.warning("capture de %s (pid %s) impossible : %s", self.exe, pid, exc)
            return self._msg_retry()
        took = time.perf_counter() - began
        self._opened_in(pid, took)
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
            if state["not_specific"] >= 3 or took > _SLOW_OPEN:
                # (un essai raté qui a duré longtemps a figé la voix tout ce temps : un seul suffit)
                state["gave_up"] = True
            return _MSG_NOT_SPECIFIC
        backend = _backend_of(capture)
        try:
            if backend is not None:
                backend.start()     # notre fil la lira (pas le fil de proc-tap, trop gourmand)
            else:
                capture.start()     # proc-tap a changé : on le laisse lire lui-même
        except Exception as exc:
            log.warning("démarrage de la capture de %s impossible : %s", self.exe, exc)
            _quiet_stop(capture)
            return self._msg_retry()
        state["not_specific"] = 0
        now = time.monotonic()
        captures[pid] = _Capture(capture, stream, born, now, now,
                                 state["idle"].pop(pid, _IDLE_REOPEN), backend)
        if backend is not None:
            self._add_reader(backend, stream)
        return None

    def _opened_in(self, pid: int, seconds: float) -> None:
        self.open_count += 1
        self.last_open_seconds = seconds
        log.info("capture de %s (pid %s) : ouverture en %.0f ms", self.exe, pid, seconds * 1000.0)
