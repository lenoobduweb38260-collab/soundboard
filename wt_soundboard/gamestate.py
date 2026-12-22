"""Savoir si on est en bataille, sans aucun réglage (Windows).

En bataille, War Thunder cache le pointeur de la souris (on vise avec la souris) ;
au hangar et dans les menus, le pointeur est visible. On vérifie aussi que la fenêtre
au premier plan est bien le jeu (ou GeForce Now).
"""

from __future__ import annotations

import os
import sys

GAME_TITLES = ("war thunder", "geforce now", "geforcenow")
GFN_TITLES = ("geforce now", "geforcenow")
# Autres jeux joués avec la même souris : jamais pris pour War Thunder, même dans GeForce Now
OTHER_GAMES = ("hell let loose",)
TITLE_CHARS = 512  # assez pour n'importe quel titre de fenêtre

_user32 = None  # Windows seulement (remplaçable dans les essais)
_READ = object()  # « titre pas encore lu » (None veut dire « impossible à savoir »)

if sys.platform.startswith("win"):
    import ctypes
    from ctypes import wintypes

    class _CURSORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD),
                    ("hCursor", wintypes.HANDLE), ("ptScreenPos", wintypes.POINT)]

    # Bibliothèque à part : régler argtypes ici ne change rien pour le reste du programme
    _user32 = ctypes.WinDLL("user32")
    _user32.GetForegroundWindow.restype = wintypes.HWND
    _user32.GetForegroundWindow.argtypes = []
    _user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    _user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    _user32.InternalGetWindowText.restype = ctypes.c_int
    _user32.InternalGetWindowText.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetCursorInfo.restype = wintypes.BOOL
    _user32.GetCursorInfo.argtypes = [ctypes.POINTER(_CURSORINFO)]

    def _window_pid(hwnd) -> int:
        pid = wintypes.DWORD(0)
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return int(pid.value)

    def _window_text(hwnd) -> str:
        # InternalGetWindowText lit le titre gardé par Windows sans rien demander à la
        # fenêtre : GetWindowText (et GetWindowTextLength) attendent qu'elle réponde, et
        # restent bloqués tant que son programme est occupé.
        buf = ctypes.create_unicode_buffer(TITLE_CHARS)
        _user32.InternalGetWindowText(hwnd, buf, TITLE_CHARS)
        return buf.value

    def cursor_visible() -> bool | None:
        info = _CURSORINFO()
        info.cbSize = ctypes.sizeof(_CURSORINFO)
        if not _user32.GetCursorInfo(ctypes.byref(info)):
            return None
        return bool(info.flags & 0x1) and bool(info.hCursor)  # CURSOR_SHOWING
else:
    def _window_pid(hwnd) -> int:
        return 0

    def _window_text(hwnd) -> str:
        return ""

    def cursor_visible() -> bool | None:
        return None


def front_title() -> str | None:
    """Titre de la fenêtre au premier plan.

    None : impossible à savoir (pas Windows, ou aucune fenêtre devant à cet instant).
    "" : c'est une fenêtre de l'appli elle-même. On ne lit alors pas son titre : la lire
    attendrait l'interface, qui peut être occupée (et ce n'est jamais le jeu).
    """
    if _user32 is None:
        return None
    hwnd = _user32.GetForegroundWindow()
    if not hwnd:
        return None
    if _window_pid(hwnd) == os.getpid():
        return ""
    return _window_text(hwnd)


def foreground_title() -> str:
    """Titre de la fenêtre au premier plan ("" si inconnu ou si c'est l'appli)."""
    return front_title() or ""


def is_game_title(title: str | None) -> bool:
    t = (title or "").lower()
    if any(name in t for name in OTHER_GAMES):
        return False
    return any(name in t for name in GAME_TITLES)


def is_gfn_title(title: str | None) -> bool:
    """La fenêtre est celle de GeForce Now (le jeu n'est alors pas sur ce PC)."""
    t = (title or "").lower()
    return any(name in t for name in GFN_TITLES)


def game_in_front(title: str | None | object = _READ) -> bool | None:
    """Le jeu (ou GeForce Now) est la fenêtre active ? None = impossible à savoir ici."""
    if title is _READ:
        title = front_title()
    if title is None:
        return None
    return is_game_title(title)  # type: ignore[arg-type]


def mouse_battle_state(title: str | None | object = _READ) -> tuple[bool | None, str]:
    """(en bataille ?, explication). None = impossible à savoir sur ce système.

    ``title`` : titre déjà lu par ``front_title()`` (sinon il est lu ici).
    """
    visible = cursor_visible()
    if visible is None:
        return None, "inconnu"
    if title is _READ:
        title = front_title()
    if not is_game_title(title):  # type: ignore[arg-type]
        return False, "le jeu n'est pas au premier plan"
    if visible:
        return False, "souris visible (hangar / menu)"
    return True, "souris cachée (en bataille)"
