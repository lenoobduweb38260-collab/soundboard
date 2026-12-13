"""Savoir si on est en bataille, sans aucun réglage (Windows).

En bataille, War Thunder cache le pointeur de la souris (on vise avec la souris) ;
au hangar et dans les menus, le pointeur est visible. On vérifie aussi que la fenêtre
au premier plan est bien le jeu (ou GeForce Now).
"""

from __future__ import annotations

import sys

GAME_TITLES = ("war thunder", "geforce now", "geforcenow")

if sys.platform.startswith("win"):
    import ctypes
    from ctypes import wintypes

    class _CURSORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD),
                    ("hCursor", wintypes.HANDLE), ("ptScreenPos", wintypes.POINT)]

    _user32 = ctypes.windll.user32

    def foreground_title() -> str:
        hwnd = _user32.GetForegroundWindow()
        length = _user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(length + 1)
        _user32.GetWindowTextW(hwnd, buf, length + 1)
        return buf.value

    def cursor_visible() -> bool | None:
        info = _CURSORINFO()
        info.cbSize = ctypes.sizeof(_CURSORINFO)
        if not _user32.GetCursorInfo(ctypes.byref(info)):
            return None
        return bool(info.flags & 0x1) and bool(info.hCursor)  # CURSOR_SHOWING
else:
    def foreground_title() -> str:
        return ""

    def cursor_visible() -> bool | None:
        return None


def is_game_title(title: str) -> bool:
    t = (title or "").lower()
    return any(name in t for name in GAME_TITLES)


def mouse_battle_state() -> tuple[bool | None, str]:
    """(en bataille ?, explication). None = impossible à savoir sur ce système."""
    visible = cursor_visible()
    if visible is None:
        return None, "inconnu"
    title = foreground_title()
    if not is_game_title(title):
        return False, "le jeu n'est pas au premier plan"
    if visible:
        return False, "souris visible (hangar / menu)"
    return True, "souris cachée (en bataille)"
