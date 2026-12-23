"""Raccourcis clavier globaux, touche de tir et push-to-talk (via pynput)."""

from __future__ import annotations

import ctypes
import json
import logging
import ntpath  # chemins de Windows (lus aussi dans les essais sous Linux)
import os
import queue
import sys
import threading
import time
from pathlib import Path
from typing import Callable

log = logging.getLogger(__name__)

try:
    from pynput import keyboard, mouse
except Exception:  # pragma: no cover - pas d'affichage / pynput absent
    keyboard = mouse = None

MOUSE_NAMES = ["mouse_left", "mouse_right", "mouse_middle", "mouse_x1", "mouse_x2"]
REPEAT_WINDOW = 1.5  # une touche gardée enfoncée se répète : on ignore ces répétitions
MAX_REVIVALS = 5  # relances de l'écoute au plus (si elle meurt sans cesse, le journal déborderait)
WINDOWS = sys.platform == "win32"
MARKER_NAME = "touche_tenue.json"  # touche pour parler appuyée en ce moment (voir PushToTalk)

# Ctrl, Alt et Windows : tenues, un raccourci simple ne part pas (Alt+F10 garde un replay chez
# NVIDIA, Alt+F9 filme, Ctrl+G ouvre le menu de GeForce NOW : ce n'est pas pour l'appli). Maj
# n'en fait pas partie : c'est le sprint (Hell Let Loose), un raccourci doit marcher en courant.
MODIFIER_KEYS = frozenset({"alt", "alt_l", "alt_r", "alt_gr", "ctrl", "ctrl_l", "ctrl_r",
                           "cmd", "cmd_l", "cmd_r"})
# Une touche tenue se répète (le premier rappel arrive au plus 1 s après l'appui, selon le
# réglage du clavier de Windows) : sans nouvelle d'elle depuis plus longtemps, on demande à
# Windows si elle est encore enfoncée (son relâchement a pu être manqué : Win+L, écran de l'UAC).
MODIFIER_HOLD = 1.5
_MODIFIER_VK = {"alt": 0x12, "alt_l": 0x12, "alt_r": 0x12, "alt_gr": 0x12, "ctrl": 0x11,
                "ctrl_l": 0x11, "ctrl_r": 0x11, "cmd": 0x5B, "cmd_l": 0x5B, "cmd_r": 0x5C}
MODIFIER_KEY_TEXT = ("Ctrl, Alt et Windows ne peuvent pas servir de raccourci. "
                     "Choisis une autre touche.")

# Jeu lancé en administrateur : Windows cache alors à l'appli (lancée normalement) les touches et
# les clics du joueur, et jette sans rien dire la touche pour parler qu'elle appuie. On le voit
# quand Windows a reçu des touches que l'écoute n'a pas vues depuis BLOCKED_GAP secondes.
BLOCKED_GAP = 2.5
OWN_PRESS_QUIET = 2.0  # secondes ignorées après un appui de l'appli (touche pour parler)
BLOCKED_EVENT = "input_blocked"

_user32 = None


def _win_user32():
    """user32 à nous (pas ctypes.windll.user32, dont pynput règle aussi les types)."""
    global _user32
    if _user32 is None:
        _user32 = ctypes.WinDLL("user32")
        _user32.VkKeyScanW.argtypes = (ctypes.c_wchar,)
        _user32.VkKeyScanW.restype = ctypes.c_short
        _user32.MapVirtualKeyW.argtypes = (ctypes.c_uint, ctypes.c_uint)
        _user32.MapVirtualKeyW.restype = ctypes.c_uint
        _user32.GetAsyncKeyState.argtypes = (ctypes.c_int,)
        _user32.GetAsyncKeyState.restype = ctypes.c_short
        _user32.GetSystemMetrics.argtypes = (ctypes.c_int,)
        _user32.GetSystemMetrics.restype = ctypes.c_int
    return _user32


def char_key(char: str) -> tuple[int, bool] | None:
    """Sous Windows : (code virtuel, faut-il Maj/Ctrl/AltGr ?) de la touche qui fait ce caractère
    avec la disposition de clavier du fil appelant ; None si aucune touche ne le fait (ou hors
    Windows)."""
    if not WINDOWS or len(char) != 1:
        return None
    try:
        res = _win_user32().VkKeyScanW(char)
    except (ctypes.ArgumentError, OSError, TypeError, ValueError):  # emoji… (hors du plan de base)
        return None
    if res == -1:
        return None
    return res & 0xFF, bool((res >> 8) & 0xFF)


_MOUSE_VK = {"left": 0x01, "right": 0x02, "middle": 0x04, "x1": 0x05, "x2": 0x06}
SM_SWAPBUTTON = 23

# Touches que le joueur tient LUI-MÊME en ce moment (vues par l'écoute ; les appuis simulés par
# l'appli ou un autre programme ne comptent pas). Sert à la touche pour parler : l'appli ne doit
# pas relâcher une touche que le joueur tient pour parler. Seulement des noms de touches, en
# mémoire, retirés dès que la touche est lâchée.
_physical_lock = threading.Lock()
_physical: set[str] = set()


def _set_physical(name: str, down: bool) -> None:
    with _physical_lock:
        if down:
            _physical.add(name)
        else:
            _physical.discard(name)


def player_holds(name: str) -> bool:
    """Le joueur tient-il lui-même cette touche ? (faux si l'écoute ne tourne pas)"""
    with _physical_lock:
        return normalize(name) in _physical


def _family(name: str) -> str:
    """« alt_gr » -> « alt », « ctrl_l » -> « ctrl », « cmd_r » -> « cmd »."""
    return name.split("_")[0]


def is_modifier(name: str) -> bool:
    """Ctrl, Alt (AltGr compris) ou Windows ? Ces touches ne doivent pas servir de raccourci ni
    de bouton (voir MODIFIER_KEY_TEXT) ; la touche pour parler, elle, peut en être une."""
    return normalize(name) in MODIFIER_KEYS


# Touche pour parler (noms) et heure du dernier appui ou relâchement envoyé par l'appli : la
# touche pour parler n'empêche pas les raccourcis (le joueur qui parle peut lancer un son), et
# l'appui simulé n'est pas pris pour une touche du joueur que l'écoute n'aurait pas vue.
_talk_keys: set[str] = set()
_own_press_at = 0.0


def _note_own_press() -> None:
    global _own_press_at
    _own_press_at = time.monotonic()


# ------------------------------------------------------------------ jeu en administrateur
def _system_idle() -> float | None:
    """Secondes depuis la dernière touche ou le dernier mouvement de souris reçus par Windows
    (pour toute la session, quelle que soit la fenêtre devant). None hors Windows ou en panne."""
    if not WINDOWS:
        return None
    try:
        from ctypes import wintypes

        class LASTINPUTINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

        info = LASTINPUTINFO()
        info.cbSize = ctypes.sizeof(info)
        user32 = _win_user32()
        if not user32.GetLastInputInfo(ctypes.byref(info)):
            return None
        kernel32 = ctypes.WinDLL("kernel32")
        kernel32.GetTickCount.restype = wintypes.DWORD
        return ((kernel32.GetTickCount() - info.dwTime) & 0xFFFFFFFF) / 1000.0
    except (AttributeError, OSError, ValueError):
        return None


def _foreground_pid() -> int:
    """Numéro du programme de la fenêtre devant (0 si aucune : écran verrouillé, UAC…)."""
    if not WINDOWS:
        return 0
    try:
        from ctypes import wintypes
        user32 = _win_user32()
        user32.GetForegroundWindow.restype = wintypes.HWND
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return 0
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return int(pid.value)
    except (AttributeError, OSError, ValueError):
        return 0


PROCESS_QUERY_LIMITED_INFORMATION = 0x1000  # le moins possible : nom et jeton, rien d'autre
TOKEN_QUERY = 0x0008
TOKEN_INTEGRITY_LEVEL = 25  # (pas TokenElevation : il vaut 1 aussi pour un jeu lancé normalement)


def _token_level(advapi32, token) -> int | None:
    from ctypes import wintypes
    buf = ctypes.create_string_buffer(64)
    size = wintypes.DWORD()
    if not advapi32.GetTokenInformation(token, TOKEN_INTEGRITY_LEVEL, buf, 64, ctypes.byref(size)):
        return None
    sid = ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p))[0]
    count = advapi32.GetSidSubAuthorityCount(sid)[0]
    return int(advapi32.GetSidSubAuthority(sid, count - 1)[0])


def process_level(pid: int | None = None) -> tuple[int | None, str]:
    """Sous Windows : (niveau d'intégrité, chemin du programme) du programme ``pid`` (l'appli
    elle-même si None). 0x2000 = lancé normalement, 0x3000 = en administrateur. Le programme est
    ouvert en « lecture des infos limitées » seulement (comme le Gestionnaire des tâches) : rien
    n'est lu dans sa mémoire. (None, "") si c'est impossible."""
    if not WINDOWS:
        return None, ""
    try:
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32")
        advapi32 = ctypes.WinDLL("advapi32")
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel32.QueryFullProcessImageNameW.argtypes = (
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD))
        advapi32.OpenProcessToken.argtypes = (wintypes.HANDLE, wintypes.DWORD,
                                              ctypes.POINTER(wintypes.HANDLE))
        advapi32.GetTokenInformation.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                                 wintypes.DWORD, ctypes.POINTER(wintypes.DWORD))
        advapi32.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
        advapi32.GetSidSubAuthorityCount.argtypes = (ctypes.c_void_p,)
        advapi32.GetSidSubAuthority.restype = ctypes.POINTER(wintypes.DWORD)
        advapi32.GetSidSubAuthority.argtypes = (ctypes.c_void_p, wintypes.DWORD)
        own = pid is None
        process = (kernel32.GetCurrentProcess() if own
                   else kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid))
        if not process:
            return None, ""
        try:
            path = ""
            buf = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(len(buf))
            if kernel32.QueryFullProcessImageNameW(process, 0, buf, ctypes.byref(size)):
                path = buf.value
            token = wintypes.HANDLE()
            if not advapi32.OpenProcessToken(process, TOKEN_QUERY, ctypes.byref(token)):
                return None, path
            try:
                return _token_level(advapi32, token), path
            finally:
                kernel32.CloseHandle(token)
        finally:
            if not own:
                kernel32.CloseHandle(process)
    except (AttributeError, OSError, ValueError):
        log.debug("Niveau d'un programme illisible", exc_info=True)
        return None, ""


_GAME_PREFIXES = ("aces", "warthunder", "war thunder", "hll", "launcher.exe")


def _looks_like_game(exe: str) -> bool:
    """War Thunder (aces.exe, son lanceur launcher.exe) ou Hell Let Loose (HLL-Win64-…) ? Sinon
    c'est peut-être un installateur (celui du faux micro demande l'administrateur) ou un outil."""
    return exe.lower().startswith(_GAME_PREFIXES)


def _in_windows_folder(path: str) -> bool:
    """Outil de Windows (Gestionnaire des tâches, Éditeur du Registre…) : pas un jeu."""
    root = ntpath.normcase(os.environ.get("SystemRoot") or os.environ.get("windir")
                           or r"C:\Windows")
    try:
        return bool(path) and ntpath.commonpath([ntpath.normcase(path), root]) == root
    except ValueError:  # autre lecteur
        return False


def _vk_of(key) -> int | None:
    """Code virtuel Windows d'une touche ou d'un bouton pynput (None si inconnu)."""
    if mouse is not None and isinstance(key, mouse.Button):
        vk = _MOUSE_VK.get(getattr(key, "name", ""))
        if vk in (0x01, 0x02) and _win_user32().GetSystemMetrics(SM_SWAPBUTTON):
            vk = 0x03 - vk  # souris pour gaucher : Windows lit les boutons physiques
        return vk
    vk = getattr(key, "vk", None)
    if vk is None:  # keyboard.Key : le code est dans sa valeur
        vk = getattr(getattr(key, "value", None), "vk", None)
    return vk if isinstance(vk, int) else None


def key_is_down(key) -> bool | None:
    """Sous Windows : la touche est-elle enfoncée en ce moment (par qui que ce soit) ?
    None hors Windows ou si la touche n'a pas de code connu."""
    if not WINDOWS:
        return None
    vk = _vk_of(key)
    if vk is None:
        return None
    return bool(_win_user32().GetAsyncKeyState(vk) & 0x8000)


def key_name(key) -> str:
    """Nom normalisé d'une touche pynput ('f8', 'a', 'space', 'ctrl_l'...)."""
    if keyboard is not None and isinstance(key, keyboard.Key):
        return key.name
    char = getattr(key, "char", None)
    if char:
        return char.lower()
    vk = getattr(key, "vk", None)
    if vk is not None:
        if 96 <= vk <= 105:  # pavé numérique Windows
            return f"num{vk - 96}"
        return f"vk{vk}"
    return str(key)


def button_name(button) -> str:
    return "mouse_" + getattr(button, "name", str(button))


def normalize(name: str) -> str:
    return (name or "").strip().lower().replace(" ", "_")


class InputManager:
    """Écoute clavier + souris globalement et appelle les callbacks.

    Deux familles de raccourcis : les fixes (``configure``) et les dynamiques
    (``set_dynamic``, pour les boutons de soundboard) qu'on peut changer à tout moment.
    Si une même touche est dans les deux, le raccourci fixe gagne.

    Les actions sont exécutées dans un thread à part : le thread d'écoute de pynput ne
    doit jamais attendre (sous Windows, un rappel lent gèle clavier et souris).
    """

    def __init__(self):
        self._lock = threading.Lock()
        self.hotkeys: dict[str, Callable[[], None]] = {}
        self.dynamic: dict[str, Callable[[], None]] = {}
        self.fire_key = ""
        self.on_fire: Callable[[], None] | None = None
        self.capture_next: Callable[[str], None] | None = None  # pour « appuyez sur une touche »
        self._kb = self._ms = None
        self._down: dict[str, float] = {}  # touches enfoncées -> heure du dernier signal
        self._queue: queue.SimpleQueue[str | None] = queue.SimpleQueue()
        self._worker: threading.Thread | None = None
        self._warned_shifted: set[str] = set()
        self._revivals = 0  # relances de l'écoute (voir revive)
        self._mods: dict[str, float] = {}  # Ctrl/Alt/Windows enfoncées -> heure du dernier signal
        self._warned_modifier: set[str] = set()
        self.talk_key = ""  # touche pour parler : tenue, elle n'empêche pas les raccourcis
        # jeu en administrateur (voir check_blocked) : dernier signal vu par l'écoute (touche,
        # clic, mouvement), niveau de chaque programme déjà regardé, programmes déjà signalés
        self._heard = time.monotonic()
        self._levels: dict[int, tuple[int | None, str]] = {}
        self._blocked_said: set[int] = set()
        self._own_level: int | None = None
        # reçoit les événements simples de l'écoute : notify("input_blocked", {...}) ; à brancher
        # sur Engine.post (appelé depuis le fil qui appelle revive, jamais depuis l'écoute)
        self.notify: Callable[[str, object], None] | None = None
        self.available = keyboard is not None

    def configure(self, hotkeys: dict[str, Callable[[], None]], fire_key: str,
                  on_fire: Callable[[], None] | None) -> None:
        """Raccourcis fixes + touche de tir (les raccourcis dynamiques sont gardés)."""
        fixed = {normalize(k): v for k, v in hotkeys.items() if normalize(k) and callable(v)}
        with self._lock:
            self.hotkeys = fixed
            self.fire_key = normalize(fire_key)
            self.on_fire = on_fire
        self._warn_shifted([*fixed, self.fire_key])
        self._warn_modifier(fixed)

    def set_dynamic(self, bindings: dict[str, Callable[[], None]]) -> list[str]:
        """Remplace les raccourcis dynamiques (pads). Renvoie les touches ignorées car
        déjà prises par un raccourci fixe."""
        dynamic = {normalize(k): v for k, v in bindings.items() if normalize(k) and callable(v)}
        with self._lock:
            self.dynamic = dynamic
            hidden = sorted(k for k in dynamic if k in self.hotkeys)
        self._warn_shifted(dynamic)
        self._warn_modifier(dynamic)
        return hidden

    def _warn_modifier(self, names) -> None:
        """Raccourci ou bouton sur Ctrl, Alt ou Windows (ancien réglage) : il est gardé et marche
        encore, mais pas partout (jeu dans le navigateur en plein écran) ; on le dit une fois."""
        for name in names:
            if is_modifier(name) and name not in self._warned_modifier:
                self._warned_modifier.add(name)
                log.warning("La touche « %s » est Ctrl, Alt ou Windows : elle ne marche pas "
                            "toujours (jeu dans le navigateur en plein écran). Choisis une "
                            "autre touche dans les réglages.", name)

    def _warn_shifted(self, names) -> None:
        """Une touche réglée sur un caractère qui demande Maj (« 1 » sur AZERTY) ne part plus :
        l'écoute nomme la touche sans Maj (« & »). On le dit une fois dans le journal."""
        for name in names:
            if name in self._warned_shifted:
                continue
            found = char_key(name)
            if found is not None and found[1]:
                self._warned_shifted.add(name)
                log.warning("La touche « %s » ne peut pas marcher : sur ton clavier, il faut "
                            "Maj ou AltGr pour la faire. Choisis-la à nouveau dans les réglages.",
                            name)

    def clear_dynamic(self) -> None:
        self.set_dynamic({})

    def conflicts(self) -> list[str]:
        """Touches dynamiques masquées par un raccourci fixe."""
        with self._lock:
            return sorted(k for k in self.dynamic if k in self.hotkeys)

    def _start_worker(self) -> None:
        if self._worker is None or not self._worker.is_alive():
            self._queue = queue.SimpleQueue()
            self._worker = threading.Thread(target=self._work, args=(self._queue,),
                                            name="wt-raccourcis", daemon=True)
            self._worker.start()

    def _stop_worker(self) -> None:
        worker, self._worker = self._worker, None
        if worker is not None and worker.is_alive():
            self._queue.put(None)
            if worker is not threading.current_thread():
                worker.join(timeout=2)

    def _work(self, pending: "queue.SimpleQueue[tuple[str, bool] | None]") -> None:
        while True:
            item = pending.get()
            if item is None:
                return
            try:
                self._run(*item)
            except Exception:  # pragma: no cover
                log.exception("Erreur raccourci")

    def _run(self, name: str, chord: bool) -> None:
        if chord:
            self._dispatch(name, chord=True)
        else:
            self._dispatch(name)

    def _submit(self, name: str, chord: bool = False) -> None:
        """Depuis le thread d'écoute : on note la touche et on rend la main tout de suite.
        ``chord`` : Ctrl, Alt ou Windows était tenue à l'appui (décidé ici, pas plus tard)."""
        worker = self._worker
        if worker is not None and worker.is_alive():
            self._queue.put((name, chord))
        else:
            self._run(name, chord)

    def start(self) -> None:
        if not self.available or self._kb is not None:
            return
        self._start_worker()
        # (ce que Windows a reçu avant que l'écoute tourne ne compte pas comme « pas entendu »)
        self._heard = time.monotonic()
        try:
            self._kb = keyboard.Listener(on_press=self._on_key, on_release=self._on_release)
            self._kb.daemon = True
            self._kb.start()
            self._ms = mouse.Listener(on_click=self._on_click, on_move=self._on_move,
                                      on_scroll=self._on_scroll)
            self._ms.daemon = True
            self._ms.start()
        except Exception:  # pragma: no cover
            log.exception("Impossible de démarrer l'écoute clavier/souris")
            self.available = False

    def alive(self) -> bool:
        """L'écoute du clavier et de la souris tourne-t-elle encore ? (faux si pas démarrée)"""
        listeners = (self._kb, self._ms)
        return all(lis is not None and lis.is_alive() for lis in listeners)

    def revive(self) -> bool:
        """À appeler de temps en temps (toutes les quelques secondes) : si l'écoute s'est arrêtée
        toute seule, la relance et le note au journal. Vrai si elle a été relancée.
        Regarde aussi si un jeu lancé en administrateur lui cache les touches (check_blocked)."""
        try:
            self.check_blocked()
        except Exception:  # noqa: BLE001 - jamais bloquant
            log.debug("Contrôle du jeu en administrateur impossible", exc_info=True)
        if self._kb is None or self.alive():
            return False
        self._revivals += 1
        if self._revivals > MAX_REVIVALS:  # elle meurt à chaque fois : on arrête d'essayer
            if self._revivals == MAX_REVIVALS + 1:
                log.warning("L'écoute du clavier et de la souris s'arrête sans cesse : je "
                            "ne la relance plus. Redémarre l'appli pour que ta touche de tir "
                            "et tes raccourcis remarchent.")
            return False
        log.warning("L'écoute du clavier et de la souris s'était arrêtée : je la relance.")
        for listener in (self._kb, self._ms):
            if listener is not None:
                try:
                    listener.stop()
                except Exception:  # noqa: BLE001
                    log.debug("Arrêt d'une écoute déjà arrêtée", exc_info=True)
        self._kb = self._ms = None
        with _physical_lock:
            _physical.clear()
        with self._lock:
            self._mods.clear()
        self.start()
        return self._kb is not None

    def stop(self) -> None:
        for listener in (self._kb, self._ms):
            if listener is not None:
                listener.stop()
        self._kb = self._ms = None
        with _physical_lock:
            _physical.clear()  # plus d'écoute : on ne sait plus ce que le joueur tient
        with self._lock:
            self._mods.clear()
        self._stop_worker()

    def check_blocked(self, now: float | None = None) -> dict | None:
        """Jeu lancé en administrateur ? Windows a reçu des touches ou des mouvements de souris
        que l'écoute n'a pas vus depuis plus de BLOCKED_GAP s, et le programme devant a un
        niveau plus haut que l'appli (ou illisible). Alors, une fois par programme : au journal,
        et ``notify(BLOCKED_EVENT, {"exe": nom, "sure": niveau lu ?, "game": jeu connu ?})``.
        Le programme devant n'est ouvert (infos limitées) que dans ce cas, une fois. Rend ce
        qui a été signalé."""
        if not WINDOWS or self._kb is None or not self.alive():
            return None
        now = time.monotonic() if now is None else now
        idle = _system_idle()
        if idle is None or (now - self._heard) - idle < BLOCKED_GAP:
            return None  # l'écoute a tout vu
        if now - _own_press_at < OWN_PRESS_QUIET:
            return None  # la touche pour parler que l'appli vient d'appuyer
        pid = _foreground_pid()
        if not pid or pid == os.getpid() or pid in self._blocked_said:
            return None
        if pid not in self._levels:
            self._levels[pid] = process_level(pid)
        level, path = self._levels[pid]
        if self._own_level is None:
            self._own_level = process_level()[0] or 0x2000
        if (level is not None and level <= self._own_level) or _in_windows_folder(path):
            return None  # même niveau (autre raison), ou un outil de Windows
        self._blocked_said.add(pid)
        exe = ntpath.basename(path)
        info = {"exe": exe, "sure": level is not None, "game": _looks_like_game(exe)}
        log.warning("Le programme devant (%s) est %slancé en administrateur : tant qu'il est "
                    "devant, l'appli n'entend ni tes touches ni tes clics, et ta touche pour "
                    "parler n'arrive pas. Si c'est ton jeu, relance l'appli avec un clic droit "
                    "→ « Exécuter en tant qu'administrateur ».", exe or "?",
                    "" if info["sure"] else "sans doute ")
        notify = self.notify
        if callable(notify):
            notify(BLOCKED_EVENT, info)
        return info

    def _chorded(self, name: str, now: float) -> bool:
        """Ctrl, Alt ou Windows est-elle tenue (autre que ``name`` et que la touche pour parler) ?"""
        if name in MODIFIER_KEYS:
            return False
        with self._lock:
            held = list(self._mods.items())
        # (par famille : la touche pour parler « ctrl » arrive dans l'écoute en « ctrl_l »)
        free = {_family(k) for k in (*_talk_keys, normalize(self.talk_key)) if k in MODIFIER_KEYS}
        for mod, seen in held:
            if _family(mod) in free:
                continue
            if now - seen < MODIFIER_HOLD:
                return True
            if WINDOWS:  # plus de nouvelle : Windows la voit-il encore enfoncée ?
                try:
                    if _win_user32().GetAsyncKeyState(_MODIFIER_VK[mod]) & 0x8000:
                        return True
                except (KeyError, OSError, AttributeError):
                    pass
            with self._lock:  # relâchement manqué
                if self._mods.get(mod) == seen:
                    del self._mods[mod]
        return False

    def _dispatch(self, name: str, chord: bool = False) -> None:
        """``chord`` : Ctrl, Alt ou Windows tenue. La touche de tir et le choix d'une touche
        marchent encore ; les raccourcis et les boutons, non (Alt+F10, Ctrl+G…)."""
        with self._lock:  # on décide sous verrou, on appelle hors verrou
            capture, self.capture_next = self.capture_next, None
            fire = self.on_fire if self.fire_key and name == self.fire_key else None
            action = None if chord else (self.hotkeys.get(name) or self.dynamic.get(name))
        if capture is not None:
            capture(name)
            return
        for callback in (fire, action):
            if callback is None:
                continue
            try:
                callback()
            except Exception:
                log.exception("Erreur dans le raccourci %s", name)

    def _is_repeat(self, name: str, now: float | None = None) -> bool:
        """Vrai si la touche est simplement restée enfoncée (répétition automatique)."""
        now = time.monotonic() if now is None else now
        with self._lock:
            last = self._down.get(name)
            self._down[name] = now
        # si le relâchement a été manqué, la touche redevient utilisable après un court délai
        return last is not None and now - last < REPEAT_WINDOW

    def _canonical(self, key):
        """Même nom que Maj, Ctrl ou AltGr soient tenues ou non (sur AZERTY, Maj+& donnait « 1 »
        et Ctrl+A un caractère invisible). pynput retrouve le caractère d'après la place de la
        touche (son code de position) ; les touches spéciales (F8, Espace…) ne sont pas touchées."""
        kb = self._kb
        if (kb is None or getattr(key, "_scan", None) is None
                or (keyboard is not None and isinstance(key, keyboard.Key))):
            return key
        try:
            return kb.canonical(key)
        except Exception:  # noqa: BLE001 - disposition inconnue : on garde la touche telle quelle
            return key

    def _on_key(self, key, injected: bool = False) -> None:
        try:
            now = time.monotonic()
            self._heard = now
            name = key_name(self._canonical(key))
            if not injected:
                _set_physical(name, True)
            if name in MODIFIER_KEYS:  # (appuis simulés compris : NVIDIA, macros…)
                with self._lock:
                    self._mods[name] = now
            if not self._is_repeat(name, now):
                self._submit(name, self._chorded(name, now))
        except Exception:  # pragma: no cover
            log.exception("Erreur raccourci")

    def _on_release(self, key, injected: bool = False) -> None:
        try:
            self._heard = time.monotonic()
            name = key_name(self._canonical(key))
            if not injected:
                _set_physical(name, False)
            with self._lock:
                self._down.pop(name, None)
                self._mods.pop(name, None)
        except Exception:  # pragma: no cover
            log.exception("Erreur raccourci")

    def _on_move(self, x, y, injected: bool = False) -> None:
        self._heard = time.monotonic()  # (rien d'autre : appelé à chaque mouvement de souris)

    def _on_scroll(self, x, y, dx, dy, injected: bool = False) -> None:
        self._heard = time.monotonic()

    def _on_click(self, x, y, button, pressed, injected: bool = False) -> None:
        try:
            self._heard = time.monotonic()
            name = button_name(button)
            if not injected:
                _set_physical(name, pressed)
            if pressed:
                self._submit(name)
        except Exception:  # pragma: no cover
            log.exception("Erreur clic")


class PushToTalk:
    """Maintient la touche push-to-talk pendant la lecture d'un son."""

    def __init__(self):
        self._lock = threading.Lock()
        self._timer: threading.Timer | None = None
        self._held: object | None = None
        self._ours = False  # la touche tenue a-t-elle été appuyée par l'appli (pas par le joueur) ?
        self._held_name = ""
        self._end = 0.0  # heure (time.monotonic) où le son le plus long se termine
        self._gen = 0  # numéro de la minuterie en cours : une minuterie dépassée ne relâche rien
        # créés au premier appui seulement : sous Linux, chaque « Controller » ouvre une connexion
        # à l'écran (X), jamais refermée ; une par démarrage du moteur épuisait l'écran des essais
        self._kb_obj: object | None = None
        self._ms_obj: object | None = None
        self._warned: set[str] = set()  # touches impossibles à appuyer, déjà signalées
        self._closed = False  # appli fermée : plus aucun appui
        self._marker: Path | None = None  # fichier témoin (voir release_leftover)
        # remplaçables dans les essais : le joueur tient-il la touche ? Windows la voit-il enfoncée ?
        self.player_holds: Callable[[str], bool] = player_holds
        self.key_is_down: Callable[[object], bool | None] = key_is_down

    @property
    def _kb(self):
        if self._kb_obj is None and keyboard is not None:
            self._kb_obj = keyboard.Controller()
        return self._kb_obj

    @property
    def _ms(self):
        if self._ms_obj is None and mouse is not None:
            self._ms_obj = mouse.Controller()
        return self._ms_obj

    @staticmethod
    def _resolve(name: str):
        name = normalize(name)
        if not name or keyboard is None:
            return None
        if name.startswith("mouse_"):
            return getattr(mouse.Button, name[6:], None)
        if hasattr(keyboard.Key, name):
            return getattr(keyboard.Key, name)
        vk = None
        if len(name) == 1:
            if not WINDOWS:
                return keyboard.KeyCode.from_char(name)
            # Windows : la touche est trouvée UNE fois, ici, avec la disposition de clavier de ce
            # fil ; l'appui et le relâchement envoient ensuite exactement la même touche (sinon
            # pynput la recherchait à chaque fois, et un fil avec une autre disposition relâchait
            # une autre touche : « & » restait enfoncée)
            found = char_key(name)
            if found is None or found[1]:
                return None  # caractère qui demande Maj ou AltGr : pas une vraie touche à appuyer
            vk = found[0]
        elif name.startswith("vk") and name[2:].isdigit():
            vk = int(name[2:])
        elif name.startswith("num") and name[3:].isdigit() and len(name) == 4:
            vk = 0x60 + int(name[3:])  # pavé numérique 0 à 9
        if vk is None:
            return None
        if WINDOWS:  # code de position figé lui aussi
            return keyboard.KeyCode.from_vk(vk, _scan=_win_user32().MapVirtualKeyW(vk, 0))
        return keyboard.KeyCode.from_vk(vk)

    @classmethod
    def can_hold(cls, name: str) -> bool:
        """L'appli sait-elle appuyer sur cette touche pour le joueur ? (pour refuser dès le choix)

        Vrai pour « pas de touche » (le joueur peut toujours l'enlever) et quand pynput manque
        (alors aucune touche ne marche : ce n'est pas la faute de celle-ci)."""
        if not normalize(name) or keyboard is None:
            return True
        return cls._resolve(name) is not None

    @property
    def held(self) -> bool:
        """Un son tient-il la touche pour parler en ce moment ? (appuyée par l'appli, ou déjà
        tenue par le joueur au début du son)"""
        return self._held is not None

    def hold(self, name: str, duration: float, *, replace: bool = False) -> None:
        """Tient la touche ``name`` pendant ``duration`` s (l'appuie si besoin).

        Par défaut, un son plus long déjà en cours garde la touche jusqu'à sa fin à lui.
        ``replace=True`` : ``duration`` est la fin de TOUT ce qui joue (le moteur le sait, et
        le son long vient peut-être d'être coupé) ; elle remplace l'ancienne, même plus courte.
        """
        if self._closed:
            return
        key = self._resolve(name)
        if key is None:
            name = normalize(name)
            if name and keyboard is not None and name not in self._warned:
                self._warned.add(name)
                log.warning("Je n'arrive pas à appuyer sur ta touche pour parler « %s » : "
                            "choisis-en une autre dans les réglages.", name)
            return
        with self._lock:
            if self._closed:  # fermée pendant qu'un son se préparait
                return
            now = time.monotonic()
            end = now + max(0.0, duration)
            if self._held is None:
                self._held_name = normalize(name)
                _talk_keys.clear()
                _talk_keys.add(self._held_name)
                # le joueur tient déjà la touche (il parle) : on n'y touche pas, sinon le
                # « relâché » envoyé à la fin du son lui couperait la voix
                self._ours = not self._player_has(self._held_name, key)
                if self._ours:
                    self._press(key)
                    self._write_marker(key)
                self._held = key
            elif not self._ours and not self._player_has(self._held_name, self._held):
                # le joueur tenait la touche au 1er son, il l'a lâchée depuis : un nouveau son
                # part, l'appli l'appuie maintenant pour qu'on l'entende
                self._ours = True
                self._press(self._held)
                self._write_marker(self._held)
            if self._end and end <= self._end and not replace:
                return  # un son plus long tient déjà la touche : on la garde jusqu'à sa fin
            self._end = end
            self._start_timer(end - now)

    def _player_has(self, name: str, key) -> bool:
        down = self.key_is_down(key)  # Windows : l'état réel, juste avant d'appuyer
        if down is None:
            return self.player_holds(name)
        if not down:
            _set_physical(name, False)  # vue tenue mais levée : un relâchement a été manqué
        return down

    def _start_timer(self, delay: float) -> None:
        if self._timer:
            self._timer.cancel()
        self._gen += 1
        self._timer = threading.Timer(delay, self._expire, args=(self._gen,))
        self._timer.daemon = True
        self._timer.start()

    def _expire(self, gen: int) -> None:
        """Fin du son le plus long : on relâche (sauf si un son plus long a pris le relais)."""
        with self._lock:
            if gen == self._gen:
                self._release_now()

    def release(self) -> None:
        """Relâche tout de suite (son coupé, arrêt du moteur)."""
        with self._lock:
            self._release_now()

    def shutdown(self) -> None:
        """Fermeture de l'appli : relâche la touche, et plus aucun son ne la rappuie ensuite (un
        son qui finissait de se préparer dans un fil de fond l'appuyait après la fermeture, et
        elle restait enfoncée pour le jeu). À appeler une fois les fils de fond attendus."""
        with self._lock:
            self._closed = True
            self._release_now()

    def _release_now(self) -> None:
        if self._timer:
            self._timer.cancel()
        self._gen += 1
        self._end = 0.0
        if self._held is not None:
            # le joueur a appuyé lui-même pendant le son : il la tient, c'est lui qui la lâchera
            if self._ours and not self.player_holds(self._held_name):
                self._release(self._held)
            if self._ours:
                self._erase_marker()
            self._held = None
            self._ours = False

    # ---------------------------------------------------------------- fichier témoin
    def release_leftover(self, folder) -> str:
        """Au démarrage. Si l'appli s'est arrêtée net pendant un son (tuée, plantée, PC en
        veille), Windows et le jeu croient la touche pour parler encore appuyée : le micro du
        joueur reste ouvert. Un petit fichier dans ``folder`` note la touche tant qu'elle est
        appuyée ; s'il est encore là, on relâche cette touche. Le dossier est retenu pour la
        suite. Rend le nom de la touche relâchée ('' s'il n'y avait rien)."""
        path = Path(folder) / MARKER_NAME
        with self._lock:
            self._marker = path
            if self._held is not None:  # un son tient la touche : ce fichier est le sien
                return ""
            try:
                note = json.loads(path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                return ""
            except (OSError, ValueError):
                note = None
            name = str(note.get("name") or "") if isinstance(note, dict) else ""
            key = self._key_from_note(note) if isinstance(note, dict) else None
            if key is not None:
                try:
                    self._release(key)
                except Exception:  # noqa: BLE001
                    log.exception("Relâchement de la touche restée appuyée")
            self._erase_marker()
        if key is not None:
            log.warning("Ta touche pour parler « %s » était restée appuyée (l'appli s'était "
                        "arrêtée net) : je l'ai relâchée.", name)
            return name
        return ""

    def _key_from_note(self, note: dict):
        button = note.get("mouse")
        if button:
            return getattr(mouse.Button, str(button), None) if mouse is not None else None
        vk, scan = note.get("vk"), note.get("scan")
        if WINDOWS and keyboard is not None and isinstance(vk, int):
            if isinstance(scan, int):
                return keyboard.KeyCode.from_vk(vk, _scan=scan)
            return keyboard.KeyCode.from_vk(vk)
        return self._resolve(str(note.get("name") or ""))

    def _write_marker(self, key) -> None:
        """Dans le fil qui appuie (jamais dans l'écoute) : quelques octets."""
        if self._marker is None:
            return
        is_button = mouse is not None and isinstance(key, mouse.Button)
        note = {"name": self._held_name,
                "mouse": getattr(key, "name", None) if is_button else None,
                "vk": None if is_button else _vk_of(key),
                "scan": None if is_button else getattr(key, "_scan", None)}
        try:
            self._marker.write_text(json.dumps(note), encoding="utf-8")
        except (OSError, TypeError, ValueError):
            log.debug("Fichier témoin de la touche pour parler impossible à écrire", exc_info=True)

    def _erase_marker(self) -> None:
        if self._marker is None:
            return
        try:
            self._marker.unlink(missing_ok=True)
        except OSError:
            log.debug("Fichier témoin de la touche pour parler impossible à effacer", exc_info=True)

    def _press(self, key) -> None:
        _note_own_press()
        if mouse is not None and isinstance(key, mouse.Button):
            self._ms.press(key)
        else:
            self._kb.press(key)

    def _release(self, key) -> None:
        _note_own_press()
        if mouse is not None and isinstance(key, mouse.Button):
            self._ms.release(key)
        else:
            self._kb.release(key)
