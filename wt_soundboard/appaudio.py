"""Reprendre le son d'UNE application (Spotify, navigateur, VLC…) pour le glisser sous la voix.

Windows sait donner le son d'un seul programme (« process loopback »). La bibliothèque
``proc-tap`` l'expose : 48 000 Hz, 2 canaux, float32. Ici on la pilote pour obtenir un tampon
mono prêt à être additionné dans le mixeur, à la fréquence du faux micro.

Ce qu'il faut savoir (lu dans le code de proc-tap 1.1.1, ``_native.cpp``) :

* la capture vise un pid ET tous ses processus enfants. On vise donc le processus « racine »
  du programme (le Spotify.exe lancé par Windows) : ses enfants suivent tout seuls. Revers :
  si le jeu a été lancé DEPUIS ce programme, son son viendrait avec — dans ce cas on refuse ;
* si Windows refuse la capture d'un seul programme (Windows trop ancien, pid disparu), la
  bibliothèque bascule SANS LE DIRE sur « tout le son du PC ». On le vérifie
  (``is_process_specific``) et on refuse : sinon le jeu partirait dans le micro ;
* rien n'arrive quand l'appli ne joue rien : le tampon est alors vide et ``read`` rend des zéros.

Aucune méthode publique ne lève d'exception pour un problème de matériel ou de Windows : le
message (en français, montrable tel quel) est rangé dans ``.error``. ``proctap``, ``pycaw``,
``psutil`` et ``comtypes`` ne sont importés que dans les fonctions qui s'en servent.
"""

from __future__ import annotations

import importlib
import logging
import os
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import numpy as np

log = logging.getLogger(__name__)

SOURCE_RATE = 48000      # ce que rend proc-tap
SOURCE_CHANNELS = 2
_FRAME_BYTES = 4 * SOURCE_CHANNELS

# proc-tap 1.1.1 exige ce numéro de version de Windows (sinon il capte tout le PC) : Windows 11.
MIN_WINDOWS_BUILD = 20438

_CLOSE_TIMEOUT = 3.0     # secondes laissées au fil de surveillance pour s'arrêter
_MAX_CAPTURES = 4        # même programme lancé plusieurs fois : on en suit quatre au plus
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


# ---------------------------------------------------------------- noms de programmes
_GAME_EXACT = frozenset({
    "aces.exe", "launcher.exe", "gaijin_downloader.exe", "gjagent.exe", "bpreport.exe",
    "eac_launcher.exe", "easyanticheat.exe", "easyanticheat_eos.exe",
})
_GAME_PREFIXES = ("aces_", "aces-", "warthunder", "war thunder", "geforcenow", "geforce now",
                  "nvidia geforce now", "gfnstreamer")

_PRETTY = {
    "spotify": "Spotify", "chrome": "Google Chrome", "msedge": "Microsoft Edge",
    "firefox": "Firefox", "opera": "Opera", "brave": "Brave", "vivaldi": "Vivaldi",
    "vlc": "VLC", "deezer": "Deezer", "discord": "Discord", "itunes": "iTunes",
    "applemusic": "Apple Music", "amazon music": "Amazon Music", "foobar2000": "foobar2000",
    "wmplayer": "Lecteur Windows Media", "musicbee": "MusicBee", "aimp": "AIMP",
    "tidal": "TIDAL", "youtube music": "YouTube Music", "winamp": "Winamp",
    "microsoft.media.player": "Lecteur multimédia", "msedgewebview2": "Edge (fenêtre intégrée)",
}


def _base(exe: str) -> str:
    """Nom de fichier seul, en minuscules (« C:\\…\\Spotify.exe » -> « spotify.exe »)."""
    return str(exe or "").replace("\\", "/").rsplit("/", 1)[-1].strip().lower()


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


def _load(*modules: tuple[str, str]) -> tuple[list[Any], str]:
    """Importe les modules demandés ; rend (modules, "") ou ([], raison en français)."""
    if not _is_windows():
        return [], _MSG_NOT_WINDOWS
    build = _windows_build()
    if build is not None and build < MIN_WINDOWS_BUILD:
        return [], _MSG_OLD_WINDOWS
    loaded: list[Any] = []
    for name, label in modules:
        try:
            loaded.append(importlib.import_module(name))
        except Exception as exc:  # ImportError, ou DLL qui ne se charge pas
            log.info("module %s indisponible : %s", name, exc)
            return [], _msg_missing(label)
    return loaded, ""


_CAPTURE_MODULES = (("psutil", "psutil"), ("proctap", "proc-tap"), ("proctap._native", "proc-tap"))
_LIST_MODULES = (("psutil", "psutil"), ("pycaw.utils", "pycaw"))


def available() -> tuple[bool, str]:
    """(True, "") si on peut reprendre le son d'une application, sinon (False, raison)."""
    _mods, reason = _load(*_CAPTURE_MODULES, ("pycaw.utils", "pycaw"))
    return (not reason, reason)


# ---------------------------------------------------------------- processus
@dataclass(frozen=True)
class _Proc:
    pid: int
    name: str
    ppid: int


def _process_table(psutil: Any) -> dict[int, _Proc]:
    """Tous les processus : pid -> (nom, pid du parent)."""
    table: dict[int, _Proc] = {}
    for proc in psutil.process_iter(["pid", "name", "ppid"]):
        try:
            info = proc.info
            pid = info.get("pid")
            if pid is None:
                continue
            ppid = info.get("ppid")
            table[int(pid)] = _Proc(int(pid), str(info.get("name") or ""),
                                    int(ppid) if ppid is not None else -1)
        except Exception:
            continue
    return table


def _program_roots(table: dict[int, _Proc], exe_key: str) -> list[int]:
    """Processus du programme dont le parent n'est pas ce même programme (un par lancement)."""
    same = [p for p in table.values() if p.name.lower() == exe_key]
    roots = []
    for proc in same:
        parent = table.get(proc.ppid)
        if parent is None or parent.pid == proc.pid or parent.name.lower() != exe_key:
            roots.append(proc.pid)
    if same and not roots:  # boucle de parents (pid réutilisé) : on prend le plus ancien numéro
        roots = [min(p.pid for p in same)]
    return sorted(roots)


def _created(psutil: Any, pid: int) -> float | None:
    try:
        return float(psutil.Process(pid).create_time())
    except Exception:
        return None


def _link_is_real(psutil: Any, parent: int, child: int) -> bool:
    """Un parent est forcément plus vieux que son enfant (sinon : numéro de pid réutilisé)."""
    born_parent, born_child = _created(psutil, parent), _created(psutil, child)
    if born_parent is None or born_child is None:
        return True  # dans le doute on garde le lien (le plus prudent)
    return born_parent <= born_child + 1.0


def _tree_problem(psutil: Any, table: dict[int, _Proc], root: int, own_pid: int,
                  allow_game: bool) -> str | None:
    """"self" / "game" si l'arbre de ``root`` contient cette appli ou le jeu, sinon None.

    La capture Windows prend le processus ET ses enfants : il faut donc regarder tout l'arbre.
    """
    children: dict[int, list[int]] = {}
    for proc in table.values():
        if proc.ppid != proc.pid:
            children.setdefault(proc.ppid, []).append(proc.pid)
    came_from: dict[int, int] = {root: root}
    todo = [root]
    while todo:
        pid = todo.pop()
        for child in children.get(pid, ()):
            if child in came_from:
                continue
            came_from[child] = pid
            todo.append(child)
            proc = table[child]
            kind = "self" if child == own_pid else "game" if is_game(proc.name) else None
            if kind == "game" and allow_game:
                kind = None
            if kind is None:
                continue
            # on vérifie la chaîne jusqu'à la racine avant de refuser
            node, real = child, True
            while node != root and real:
                real = _link_is_real(psutil, came_from[node], node)
                node = came_from[node]
            if real:
                return kind
    return None


def _own_family(table: dict[int, _Proc], own_pid: int) -> set[int]:
    """Cette appli et ses parents (le lanceur de l'exe, l'explorateur…)."""
    family = {own_pid}
    pid = own_pid
    while pid in table:
        parent = table[pid].ppid
        if parent in family or parent not in table:
            break
        family.add(parent)
        pid = parent
    return family


def _own_pid() -> int:
    return os.getpid()


def _refusal(psutil: Any, table: dict[int, _Proc], exe: str, *, allow_game: bool,
             own_pid: int | None = None) -> str | None:
    """Raison (en français) de ne PAS reprendre le son de ce programme, ou None si c'est bon."""
    key = _base(exe)
    own_pid = _own_pid() if own_pid is None else own_pid
    if not key:
        return _MSG_NO_APP
    own = table.get(own_pid)
    if own is not None and own.name.lower() == key:
        return _MSG_SELF
    if is_game(key) and not allow_game:
        return _MSG_GAME
    for root in _program_roots(table, key):
        if root == own_pid:
            return _MSG_SELF
        problem = _tree_problem(psutil, table, root, own_pid, allow_game)
        if problem == "self":
            return (f"Cette appli a été lancée depuis {pretty_name(exe)} : reprendre son son "
                    "ferait tourner le son en boucle.")
        if problem == "game":
            return (f"Le jeu a été lancé depuis {pretty_name(exe)} : son son partirait aussi "
                    "dans ton micro. Choisis une autre application.")
    return None


# ---------------------------------------------------------------- liste des applications
@dataclass
class AppInfo:
    """Une application qui a du son ouvert sous Windows."""
    pid: int        # processus principal du programme
    exe: str        # "Spotify.exe" : c'est ce nom qu'on garde dans la configuration
    name: str       # "Spotify"
    title: str      # titre de sa fenêtre (souvent le morceau en cours), "" si inconnu
    playing: bool   # joue du son en ce moment


_com_ready = threading.local()


def _com_init() -> None:
    """Prépare COM pour le fil courant (pycaw en a besoin) ; une fois par fil, jamais défait."""
    if getattr(_com_ready, "done", False):
        return
    try:
        comtypes = importlib.import_module("comtypes")
        comtypes.CoInitialize()
    except Exception as exc:  # déjà prêt dans un autre mode, ou comtypes absent
        log.debug("CoInitialize : %s", exc)
    _com_ready.done = True


def _all_sessions(pycaw_utils: Any) -> list[Any]:
    """Sessions audio de toutes les sorties actives (casque, enceintes, câble…)."""
    utilities = pycaw_utils.AudioUtilities
    try:
        constants = importlib.import_module("pycaw.constants")
        policy = importlib.import_module("pycaw.api.audiopolicy")
        sessions: list[Any] = []
        for device in utilities.GetAllDevices(data_flow=constants.EDataFlow.eRender.value,
                                              device_state=constants.DEVICE_STATE.ACTIVE.value):
            if device is None:
                continue
            try:
                enumerator = device.AudioSessionManager.GetSessionEnumerator()
                for index in range(enumerator.GetCount()):
                    control = enumerator.GetSession(index)
                    if control is None:
                        continue
                    control2 = control.QueryInterface(policy.IAudioSessionControl2)
                    if control2 is not None:
                        sessions.append(pycaw_utils.AudioSession(control2))
            except Exception as exc:
                log.debug("sessions d'une sortie illisibles : %s", exc)
        if sessions:
            return sessions
    except Exception as exc:
        log.debug("liste par sortie impossible, on prend la sortie par défaut : %s", exc)
    return list(utilities.GetAllSessions())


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


def list_audio_apps(include_games: bool = False) -> list[AppInfo]:
    """Applications qui ont du son ouvert, une ligne par programme, celles qui jouent d'abord.

    Jamais d'exception : liste vide si ce n'est pas possible (voir ``available()``).
    Cette appli, le jeu et GeForce NOW ne sont pas proposés (``include_games=True`` pour voir
    quand même le jeu ; cette appli n'est jamais proposée).
    """
    try:
        return _list_audio_apps(include_games)
    except Exception as exc:
        log.warning("liste des applications impossible : %s", exc)
        return []


def _list_audio_apps(include_games: bool) -> list[AppInfo]:
    mods, reason = _load(*_LIST_MODULES)
    if reason:
        return []
    psutil, pycaw_utils = mods
    _com_init()
    table = _process_table(psutil)
    own_pid = _own_pid()
    family = _own_family(table, own_pid)

    groups: dict[str, dict[str, Any]] = {}
    for session in _all_sessions(pycaw_utils):
        try:
            pid = int(session.ProcessId)
            if pid <= 0 or pid in family:
                continue  # sons système de Windows, ou nous-mêmes
            process = session.Process
            if process is None:
                continue
            exe = str(process.name() or "")
            if not exe:
                continue
            playing = int(session.State) == 1  # 0 = en pause, 1 = joue, 2 = terminé
            if int(session.State) == 2:
                continue
            try:
                label = str(session.DisplayName or "")
            except Exception:
                label = ""
        except Exception:
            continue  # session morte entre-temps
        group = groups.setdefault(exe.lower(), {"exe": exe, "pids": [], "playing": False,
                                                "label": ""})
        group["pids"].append(pid)
        group["playing"] = group["playing"] or playing
        if label and not label.startswith("@") and not group["label"]:
            group["label"] = label

    titles = _window_titles() if groups else {}
    apps: list[AppInfo] = []
    for key, group in groups.items():
        if _refusal(psutil, table, key, allow_game=include_games, own_pid=own_pid) is not None:
            continue
        roots = _program_roots(table, key)
        members = [p.pid for p in table.values() if p.name.lower() == key]
        title = next((titles[p] for p in roots + members + group["pids"] if p in titles), "")
        apps.append(AppInfo(pid=roots[0] if roots else group["pids"][0], exe=group["exe"],
                            name=pretty_name(group["exe"]), title=title or group["label"],
                            playing=bool(group["playing"])))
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


class _Stream:
    """Le son d'une capture : converti en mono à la bonne fréquence, rangé dans un tampon tournant.

    Un fil écrit (``on_data``, appelé par proc-tap), un autre lit (``read``, le mixeur).
    Le tampon garde une petite réserve (``target``) pour absorber les à-coups ; la vitesse de
    conversion est retouchée de quelques dixièmes de pour cent pour que la réserve reste stable
    quand l'horloge de l'application et celle du faux micro ne battent pas exactement pareil.
    """

    def __init__(self, target_rate: int, max_latency: float, meter: _Meter | None = None):
        self.rate = int(target_rate)
        self.capacity = max(_FADE * 4, int(round(self.rate * max(0.02, float(max_latency)))))
        self.target = max(_FADE * 2, int(self.capacity * 0.4))
        self.closed = False
        self.underruns = 0   # le lecteur a manqué de son en pleine musique
        self.overruns = 0    # trop de son d'un coup : le plus vieux a été jeté
        self.drift_gain = _DRIFT_GAIN
        self._meter = meter
        self._resampler = _LinearResampler(SOURCE_RATE, self.rate)
        self._buf = np.zeros(self.capacity, dtype=np.float32)
        self._lock = threading.Lock()
        self._r = 0          # prochain échantillon à lire
        self._n = 0          # échantillons en attente
        self._primed = False # la réserve est faite, on joue
        self._fade_pos = _FADE
        self._fill_avg = float(self.target)
        self._ramp = (np.arange(1, _FADE + 1, dtype=np.float32) / _FADE)

    # -- écriture (fil de capture)
    def on_data(self, data: bytes, _frames: int = -1) -> None:
        """Rappel de proc-tap : ``data`` = float32 entrelacé 48 kHz stéréo (``_frames`` vaut -1)."""
        if self.closed or not data:
            return
        usable = len(data) - len(data) % _FRAME_BYTES
        if usable <= 0:
            return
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
        if not self._primed or self.drift_gain <= 0.0:
            return 1.0
        alpha = min(1.0, (n_in / SOURCE_RATE) / _DRIFT_TAU)
        self._fill_avg += alpha * (self._n - self._fill_avg)
        error = (self._fill_avg - self.target) / self.rate  # secondes de trop dans la réserve
        return 1.0 + min(_DRIFT_MAX, max(-_DRIFT_MAX, self.drift_gain * error))

    def _write(self, x: np.ndarray) -> None:
        m = len(x)
        if m == 0:
            return
        cap = self.capacity
        if self._n + m > cap:
            # débordement : on ne garde que le plus récent (une réserve), le plus vieux est jeté
            if self._primed:
                self.overruns += 1
                self._fill_avg = float(self.target)
            keep = self.target
            if m >= keep:
                x = x[m - keep:]
                m = keep
                self._r, self._n = 0, 0
            else:
                drop = self._n - (keep - m)
                self._r = (self._r + drop) % cap
                self._n -= drop
        w = (self._r + self._n) % cap
        first = min(m, cap - w)
        self._buf[w:w + first] = x[:first]
        if m > first:
            self._buf[:m - first] = x[first:]
        self._n += m

    # -- lecture (fil audio)
    def read(self, frames: int) -> np.ndarray:
        out = np.zeros(frames, dtype=np.float32)
        if frames <= 0 or self.closed:
            return out
        with self._lock:
            n = self._n
            if not self._primed:
                if n < min(self.capacity, max(self.target, frames)):
                    return out  # on attend d'avoir une réserve
                self._primed = True
                self._fade_pos = 0
                self._fill_avg = float(self.target)
            take = min(frames, n)
            r = self._r
            first = min(take, self.capacity - r)
            out[:first] = self._buf[r:r + first]
            if take > first:
                out[first:take] = self._buf[:take - first]
            self._r = (r + take) % self.capacity
            self._n = n - take
            if self._fade_pos < _FADE and take:  # reprise en fondu
                m = min(take, _FADE - self._fade_pos)
                out[:m] *= self._ramp[self._fade_pos:self._fade_pos + m]
                self._fade_pos += m
            if take < frames:  # plus rien : fin en fondu, puis silence jusqu'à la prochaine réserve
                m = min(take, _FADE)
                if m:
                    out[take - m:take] *= self._ramp[:m][::-1]
                self._primed = False
                self.underruns += 1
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
    born: float   # heure de naissance du processus (pour repérer un pid réutilisé)


class AppAudioSource:
    """Lit le son d'une application dans un tampon tournant, prêt à être mixé.

    ``exe`` est le nom du programme (« Spotify.exe ») : on le suit même s'il est fermé puis
    relancé. ``read(frames)`` rend toujours ``frames`` échantillons mono float32 à ``target_rate``
    (des zéros si rien ne joue) et n'attend jamais.
    """

    def __init__(self, exe: str, target_rate: int, *, max_latency: float = 0.2,
                 scan_interval: float = 2.0, allow_game: bool = False):
        self.exe = str(exe or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
        self.name = pretty_name(self.exe)
        self.target_rate = int(target_rate)
        self.max_latency = float(max_latency)
        self.scan_interval = max(0.05, float(scan_interval))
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
            mods, reason = _load(*_CAPTURE_MODULES)
            if reason:
                self.error = reason
                return
            psutil, proctap = mods[0], mods[1]
            stop = threading.Event()
            thread = threading.Thread(target=self._run, args=(stop, psutil, proctap),
                                      name="appaudio-surveillance", daemon=True)
            self._stop, self._thread = stop, thread
            thread.start()

    def close(self) -> None:
        """Arrête tout proprement ; ``read`` rend des zéros dès maintenant."""
        with self._ctl:
            thread, stop = self._thread, self._stop
            self._thread, self._stop = None, None
            for stream in self._streams:
                stream.closed = True
            self._streams, self._pids, self.attached = (), (), False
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
        state = {"not_specific": 0, "gave_up": False}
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
        error = _refusal(psutil, table, self._key, allow_game=self.allow_game)
        wanted: dict[int, float] = {}
        if error is None:
            for root in _program_roots(table, self._key):
                born = _created(psutil, root)
                if born is not None:
                    wanted[root] = born
        for pid, item in list(captures.items()):
            born = wanted.get(pid)
            if born is None or abs(born - item.born) > 1.0:  # fermé, relancé, ou devenu interdit
                self._drop(captures, pid)
        if error is not None:
            return error
        if state["gave_up"]:
            return _MSG_NOT_SPECIFIC
        for pid, born in wanted.items():
            if stop.is_set():
                break
            if pid in captures or len(captures) >= _MAX_CAPTURES:
                continue
            problem = self._open(psutil, proctap, captures, state, pid, born)
            error = error or problem
        return error

    def _open(self, psutil: Any, proctap: Any, captures: dict[int, _Capture],
              state: dict[str, Any], pid: int, born: float) -> str | None:
        stream = _Stream(self.target_rate, self.max_latency, self._meter)
        try:
            capture = proctap.ProcessAudioCapture(pid, on_data=stream.on_data)
        except Exception as exc:
            log.warning("capture de %s (pid %s) impossible : %s", self.exe, pid, exc)
            return f"Impossible de reprendre le son de {self.name} pour l'instant. Je réessaie."
        if _is_process_specific(capture) is not True:
            # proc-tap s'est rabattu sur « tout le son du PC » : on ne démarre surtout pas
            _quiet_stop(capture)
            try:
                alive = bool(psutil.pid_exists(pid))
            except Exception:
                alive = True
            if not alive:
                return None  # le programme vient de se fermer : on verra au prochain tour
            state["not_specific"] += 1
            if state["not_specific"] >= 3:
                state["gave_up"] = True
            return _MSG_NOT_SPECIFIC
        try:
            capture.start()
        except Exception as exc:
            log.warning("démarrage de la capture de %s impossible : %s", self.exe, exc)
            _quiet_stop(capture)
            return f"Impossible de reprendre le son de {self.name} pour l'instant. Je réessaie."
        state["not_specific"] = 0
        captures[pid] = _Capture(capture, stream, born)
        return None
