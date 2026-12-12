"""Raccourcis clavier globaux, touche de tir et push-to-talk (via pynput)."""

from __future__ import annotations

import logging
import threading
from typing import Callable

log = logging.getLogger(__name__)

try:
    from pynput import keyboard, mouse
except Exception:  # pragma: no cover - pas d'affichage / pynput absent
    keyboard = mouse = None

MOUSE_NAMES = ["mouse_left", "mouse_right", "mouse_middle", "mouse_x1", "mouse_x2"]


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
    """Écoute clavier + souris globalement et appelle les callbacks."""

    def __init__(self):
        self.hotkeys: dict[str, Callable[[], None]] = {}
        self.fire_key = ""
        self.on_fire: Callable[[], None] | None = None
        self.capture_next: Callable[[str], None] | None = None  # pour « appuyez sur une touche »
        self._kb = self._ms = None
        self.available = keyboard is not None

    def configure(self, hotkeys: dict[str, Callable[[], None]], fire_key: str,
                  on_fire: Callable[[], None] | None) -> None:
        self.hotkeys = {normalize(k): v for k, v in hotkeys.items() if k}
        self.fire_key = normalize(fire_key)
        self.on_fire = on_fire

    def start(self) -> None:
        if not self.available or self._kb is not None:
            return
        try:
            self._kb = keyboard.Listener(on_press=self._on_key)
            self._kb.daemon = True
            self._kb.start()
            self._ms = mouse.Listener(on_click=self._on_click)
            self._ms.daemon = True
            self._ms.start()
        except Exception:  # pragma: no cover
            log.exception("Impossible de démarrer l'écoute clavier/souris")
            self.available = False

    def stop(self) -> None:
        for listener in (self._kb, self._ms):
            if listener is not None:
                listener.stop()
        self._kb = self._ms = None

    def _dispatch(self, name: str) -> None:
        if self.capture_next is not None:
            cb, self.capture_next = self.capture_next, None
            cb(name)
            return
        if self.fire_key and name == self.fire_key and self.on_fire:
            self.on_fire()
        action = self.hotkeys.get(name)
        if action:
            action()

    def _on_key(self, key) -> None:
        try:
            self._dispatch(key_name(key))
        except Exception:  # pragma: no cover
            log.exception("Erreur raccourci")

    def _on_click(self, x, y, button, pressed) -> None:
        if not pressed:
            return
        try:
            self._dispatch(button_name(button))
        except Exception:  # pragma: no cover
            log.exception("Erreur clic")


class PushToTalk:
    """Maintient la touche push-to-talk pendant la lecture d'un son."""

    def __init__(self):
        self._lock = threading.Lock()
        self._timer: threading.Timer | None = None
        self._held: object | None = None
        self._kb = keyboard.Controller() if keyboard is not None else None
        self._ms = mouse.Controller() if mouse is not None else None

    @staticmethod
    def _resolve(name: str):
        name = normalize(name)
        if not name or keyboard is None:
            return None
        if name.startswith("mouse_"):
            return getattr(mouse.Button, name[6:], None)
        if hasattr(keyboard.Key, name):
            return getattr(keyboard.Key, name)
        if len(name) == 1:
            return keyboard.KeyCode.from_char(name)
        if name.startswith("vk") and name[2:].isdigit():
            return keyboard.KeyCode.from_vk(int(name[2:]))
        return None

    def hold(self, name: str, duration: float) -> None:
        key = self._resolve(name)
        if key is None:
            return
        with self._lock:
            if self._timer:
                self._timer.cancel()
            if self._held is None:
                self._press(key)
                self._held = key
            self._timer = threading.Timer(duration, self.release)
            self._timer.daemon = True
            self._timer.start()

    def release(self) -> None:
        with self._lock:
            if self._held is not None:
                self._release(self._held)
                self._held = None

    def _press(self, key) -> None:
        if mouse is not None and isinstance(key, mouse.Button):
            self._ms.press(key)
        else:
            self._kb.press(key)

    def _release(self, key) -> None:
        if mouse is not None and isinstance(key, mouse.Button):
            self._ms.release(key)
        else:
            self._kb.release(key)
