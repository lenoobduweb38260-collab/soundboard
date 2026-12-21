"""Raccourcis clavier globaux, touche de tir et push-to-talk (via pynput)."""

from __future__ import annotations

import logging
import queue
import threading
import time
from typing import Callable

log = logging.getLogger(__name__)

try:
    from pynput import keyboard, mouse
except Exception:  # pragma: no cover - pas d'affichage / pynput absent
    keyboard = mouse = None

MOUSE_NAMES = ["mouse_left", "mouse_right", "mouse_middle", "mouse_x1", "mouse_x2"]
REPEAT_WINDOW = 1.5  # une touche gardée enfoncée se répète : on ignore ces répétitions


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
        self.available = keyboard is not None

    def configure(self, hotkeys: dict[str, Callable[[], None]], fire_key: str,
                  on_fire: Callable[[], None] | None) -> None:
        """Raccourcis fixes + touche de tir (les raccourcis dynamiques sont gardés)."""
        fixed = {normalize(k): v for k, v in hotkeys.items() if normalize(k) and callable(v)}
        with self._lock:
            self.hotkeys = fixed
            self.fire_key = normalize(fire_key)
            self.on_fire = on_fire

    def set_dynamic(self, bindings: dict[str, Callable[[], None]]) -> list[str]:
        """Remplace les raccourcis dynamiques (pads). Renvoie les touches ignorées car
        déjà prises par un raccourci fixe."""
        dynamic = {normalize(k): v for k, v in bindings.items() if normalize(k) and callable(v)}
        with self._lock:
            self.dynamic = dynamic
            return sorted(k for k in dynamic if k in self.hotkeys)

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

    def _work(self, pending: "queue.SimpleQueue[str | None]") -> None:
        while True:
            name = pending.get()
            if name is None:
                return
            try:
                self._dispatch(name)
            except Exception:  # pragma: no cover
                log.exception("Erreur raccourci")

    def _submit(self, name: str) -> None:
        """Depuis le thread d'écoute : on note la touche et on rend la main tout de suite."""
        worker = self._worker
        if worker is not None and worker.is_alive():
            self._queue.put(name)
        else:
            self._dispatch(name)

    def start(self) -> None:
        if not self.available or self._kb is not None:
            return
        self._start_worker()
        try:
            self._kb = keyboard.Listener(on_press=self._on_key, on_release=self._on_release)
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
        self._stop_worker()

    def _dispatch(self, name: str) -> None:
        with self._lock:  # on décide sous verrou, on appelle hors verrou
            capture, self.capture_next = self.capture_next, None
            fire = self.on_fire if self.fire_key and name == self.fire_key else None
            action = self.hotkeys.get(name) or self.dynamic.get(name)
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

    def _on_key(self, key) -> None:
        try:
            name = key_name(key)
            if not self._is_repeat(name):
                self._submit(name)
        except Exception:  # pragma: no cover
            log.exception("Erreur raccourci")

    def _on_release(self, key) -> None:
        try:
            with self._lock:
                self._down.pop(key_name(key), None)
        except Exception:  # pragma: no cover
            log.exception("Erreur raccourci")

    def _on_click(self, x, y, button, pressed) -> None:
        if not pressed:
            return
        try:
            self._submit(button_name(button))
        except Exception:  # pragma: no cover
            log.exception("Erreur clic")


class PushToTalk:
    """Maintient la touche push-to-talk pendant la lecture d'un son."""

    def __init__(self):
        self._lock = threading.Lock()
        self._timer: threading.Timer | None = None
        self._held: object | None = None
        # créés au premier appui seulement : sous Linux, chaque « Controller » ouvre une connexion
        # à l'écran (X), jamais refermée ; une par démarrage du moteur épuisait l'écran des essais
        self._kb_obj: object | None = None
        self._ms_obj: object | None = None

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
        if len(name) == 1:
            return keyboard.KeyCode.from_char(name)
        if name.startswith("vk") and name[2:].isdigit():
            return keyboard.KeyCode.from_vk(int(name[2:]))
        return None

    @property
    def held(self) -> bool:
        """La touche push-to-talk est-elle enfoncée par l'appli en ce moment ?"""
        return self._held is not None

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
