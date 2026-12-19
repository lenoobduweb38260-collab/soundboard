"""Moteur : détecte rechargement / nation à l'écran et déclenche la soundboard."""

from __future__ import annotations

import logging
import queue
import random
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, NamedTuple

import numpy as np

from wt_soundboard import gamestate, screen
from wt_soundboard.audio import AudioEngine, SoundLibrary
from wt_soundboard.config import Config
from wt_soundboard.inputs import InputManager, PushToTalk
from wt_soundboard.library import LibraryError
from wt_soundboard.nations import NATIONS, nation_label
from wt_soundboard.wt_api import WTApi

log = logging.getLogger(__name__)


@dataclass
class TriggerState:
    """Anti-rebond : l'état doit être confirmé sur plusieurs images."""

    confirm: int = 2
    active: bool = False
    on_count: int = 0
    off_count: int = 0

    def update(self, condition: bool) -> bool:
        """Renvoie True uniquement au moment où la condition devient vraie."""
        if condition:
            self.on_count += 1
            self.off_count = 0
        else:
            self.off_count += 1
            self.on_count = 0
        if not self.active and self.on_count >= self.confirm:
            self.active = True
            return True
        if self.active and self.off_count >= self.confirm:
            self.active = False
        return False


@dataclass
class LoadedTemplate:
    spec: dict
    image: np.ndarray
    scaled: np.ndarray | None = None
    scaled_for: tuple[int, int] | None = None
    state: TriggerState = field(default_factory=TriggerState)
    score: float = 0.0

    def for_size(self, size: tuple[int, int]) -> np.ndarray:
        if self.scaled_for != size:
            self.scaled = screen.scale_template(self.image, self.spec["ref_size"], size)
            self.scaled_for = size
        return self.scaled


class LastPlayed(NamedTuple):
    """Le dernier son joué."""

    path: Path | None  # None = bip de test
    nation: str | None  # None pour un bouton de soundboard
    event: str  # « reload », « ready », « pad »…
    time: float  # heure (time.time())


READY_PATIENCE = 2.0  # « canon prêt » attend au plus ce temps qu'un autre son se termine


class Engine:
    """Thread principal de détection. Communique avec l'interface via ``self.events``.

    Événements envoyés : ``("log", texte)``, ``("played", {...})``, ``("nation", (nation, source))``,
    ``("config", None)``, ``("captured", taille)``, ``("scores", {...})``,
    ``("hotkey", "save_capture" | "stop")``, ``("sound_error", {"path", "message"})``.
    """

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.events: queue.Queue = queue.Queue()
        self.library = SoundLibrary(cfg.sounds_path)
        self.audio = AudioEngine(cfg, self.library)
        self.api = WTApi(cfg["api_url"])
        self.ptt = PushToTalk()
        self.nation: str | None = cfg["manual_nation"] if cfg["nation_mode"] == "manual" else None
        self.nation_source = "manuel" if self.nation else ""
        self.api_status = {"reachable": False, "in_vehicle": False, "type": None, "nation": None}
        self.in_battle = True
        self.battle_reason = ""
        self._templates: list[LoadedTemplate] = []
        self._templates_dirty = True
        self.clock: Callable[[], float] = time.monotonic  # remplaçable dans les tests
        self._pending_fire: float | None = None
        self._shot_time: float | None = None
        self._last_play = 0.0
        self._ready_at: float | None = None  # heure prévue du son « canon prêt »
        self._ready_deadline = 0.0
        self._playing: tuple[str, float] = ("", 0.0)  # (événement, heure de fin) du dernier son
        self._play_lock = threading.RLock()  # une lecture à la fois (peut durer : décodage)
        self._timer_lock = threading.Lock()  # minuteries ; jamais gardé longtemps
        self.stats: dict[str, int] = {"total": 0, "reload": 0, "ready": 0, "pad": 0}
        self.last_played: LastPlayed | None = None
        self.started_at = time.time()
        self._nation_candidate: tuple[str | None, int] = (None, 0)
        self._capture_request = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self.last_capture: np.ndarray | None = None
        self.last_capture_size: tuple[int, int] | None = None

    # ------------------------------------------------------------ cycle de vie
    def start(self) -> None:
        try:
            self.cfg.ensure_sound_folders()
        except OSError as exc:
            self.post("log", f"Impossible de créer les dossiers de sons ({exc.strerror or exc}).")
        self.audio.start()
        if self.audio.error:
            self.post("log", f"Audio : {self.audio.error}")
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="wt-engine", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
        with self._timer_lock:
            self._pending_fire = self._ready_at = None
        self.ptt.release()
        self.audio.stop()

    def restart_audio(self) -> None:
        self.library.clear_cache()
        self.library.root = self.cfg.sounds_path
        self.audio.start()
        self.post("log", f"Audio : {self.audio.error}" if self.audio.error else "Audio redémarré.")

    def reload_templates(self) -> None:
        self._templates_dirty = True

    def post(self, kind: str, payload=None) -> None:
        self.events.put((kind, payload))

    # ------------------------------------------------------------ commandes
    def request_capture(self) -> None:
        """Capture d'écran (pour la calibration), faite dans le thread du moteur."""
        self._capture_request.set()

    def on_fire(self) -> None:
        """Appelé à chaque appui sur la touche de tir (ne bloque jamais)."""
        if self.cfg["reload_mode"] in ("fire_key", "both"):
            now = self.clock()
            with self._timer_lock:
                if self._pending_fire is None:  # des clics rapprochés ne repoussent pas le son
                    self._shot_time = now
                    self._pending_fire = now + float(self.cfg["fire_delay"])

    def on_hotkey(self, name: str) -> None:
        """Raccourci géré par l'interface : on le lui transmet, rien d'autre."""
        self.post("hotkey", name)

    def hotkey_actions(self) -> dict[str, Callable[[], None]]:
        """Touche -> action, pour tous les raccourcis fixes réglés."""
        named: dict[str, Callable[[], None]] = {
            "capture": self.request_capture,
            "play": lambda: self.trigger("reload", force=True, source="raccourci"),
            "toggle": self.toggle,
            "next_nation": self.cycle_nation,
            "save_capture": lambda: self.on_hotkey("save_capture"),
            "stop": lambda: self.on_hotkey("stop"),
        }
        hotkeys = self.cfg["hotkeys"]
        return {hotkeys[name]: action for name, action in named.items()
                if isinstance(hotkeys.get(name), str) and hotkeys[name].strip()}

    def pad_actions(self) -> dict[str, Callable[[], None]]:
        """Touche -> « jouer ce bouton », pour les pads qui ont une touche."""
        actions: dict[str, Callable[[], None]] = {}
        for pad in self.cfg.get("pads", []):
            key = pad.get("key") if isinstance(pad, dict) else None
            if isinstance(key, str) and key.strip() and isinstance(pad.get("id"), str):
                actions.setdefault(key, lambda pad_id=pad["id"]: self.play_pad(pad_id))
        return actions

    def bind_inputs(self, inputs: InputManager) -> list[str]:
        """Branche tous les raccourcis (fixes, pads, touche de tir) sur ``inputs``.

        À rappeler quand un raccourci ou un pad change. Renvoie les touches de pads
        ignorées parce qu'un raccourci fixe les utilise déjà.
        """
        inputs.configure(self.hotkey_actions(), self.cfg["fire_key"], self.on_fire)
        return inputs.set_dynamic(self.pad_actions())

    def set_nation(self, nation: str | None, source: str) -> None:
        if nation == self.nation:
            self.nation_source = source
            return
        self.nation = nation
        self.nation_source = source
        self.post("nation", (nation, source))
        self.post("log", f"Nation : {nation_label(nation)} ({source})")

    def cycle_nation(self) -> None:
        keys = list(NATIONS)
        idx = (keys.index(self.nation) + 1) % len(keys) if self.nation in keys else 0
        self.cfg["nation_mode"] = "manual"
        self.cfg["manual_nation"] = keys[idx]
        self.set_nation(keys[idx], "manuel")
        self.post("config", None)

    def toggle(self) -> None:
        self.cfg["enabled"] = not self.cfg["enabled"]
        self.post("config", None)
        self.post("log", "Soundboard ACTIVÉE" if self.cfg["enabled"] else "Soundboard en pause")

    def trigger(self, event: str = "reload", *, force: bool = False, source: str = "",
                shot_time: float | None = None) -> bool:
        """Joue un son de la nation actuelle pour ``event``. Renvoie True si joué.

        Un rechargement accepté (hors ``force``) lance aussi le compte « canon prêt »,
        à partir de ``shot_time`` (l'heure du tir) si elle est donnée.
        """
        cfg = self.cfg
        with self._play_lock:
            now = self.clock()
            if not force:
                if not cfg["enabled"] or not self.in_battle:
                    return False
                if now - self._last_play < float(cfg["cooldown"]):
                    return False
                if event == "reload":  # un vrai tir : le compte « canon prêt » repart de zéro
                    self._schedule_ready(shot_time if shot_time is not None else now)
                if cfg["one_at_a_time"] and self.audio.busy:
                    if self._playing[0] != "ready" or now >= self._playing[1]:
                        return False
                    self.audio.stop_sounds(preview=False)  # le tir coupe « canon prêt »
                if random.random() > float(cfg["chance"]):
                    self._last_play = now
                    return False
            try:
                path, duration = self._play_pick(event)
                if path is None and not force:
                    self.post("log", f"Aucun son pour {nation_label(self.nation)} / {event} "
                                     f"(dossier sounds/{self.nation or 'common'}/{event})")
                    self._last_play = now
                    return False
                if path is None:
                    duration = self.audio.play_file(None)  # bip de test
            except Exception as exc:
                self.post("log", f"Lecture impossible : {exc}")
                return False
            self._last_play = now
            self._played(path, event, duration, source, self.nation)
            return True

    def _play_pick(self, event: str) -> tuple[Path | None, float]:
        """Choisit et joue un son ; un fichier illisible est signalé puis ignoré."""
        try:
            for _ in range(5):
                path = self.library.pick(self.nation, event)
                if path is None:
                    return None, 0.0
                try:
                    return path, self.audio.play_file(path)
                except LibraryError:
                    continue  # la bibliothèque ne le proposera plus
            return None, 0.0
        finally:
            self._report_problems()

    def _report_problems(self) -> None:
        for path, message in self.library.new_problems():
            self.post("sound_error", {"path": path, "message": message})
            self.post("log", f"Son ignoré : {path.name} — {message}")

    def _played(self, path: Path | None, event: str, duration: float, source: str,
                nation: str | None, **extra: Any) -> None:
        """Après une lecture : push-to-talk, compteurs, dernier son, message à l'interface."""
        now = self.clock()
        if self.cfg["ptt_key"] and duration > 0:
            self.ptt.hold(self.cfg["ptt_key"], duration + 0.15)
        self._playing = (event, now + max(0.0, duration))
        self.stats["total"] += 1
        self.stats[event] = self.stats.get(event, 0) + 1
        self.last_played = LastPlayed(path, nation, event, time.time())
        payload = {"event": event, "file": path.name if path else "bip de test",
                   "source": source, "nation": nation, "path": path, "duration": duration}
        payload.update(extra)
        self.post("played", payload)

    # ------------------------------------------------------------ « canon prêt »
    def _schedule_ready(self, shot_time: float) -> None:
        with self._timer_lock:
            if self.cfg.get("ready_enabled"):
                self._ready_at = shot_time + max(0.0, float(self.cfg.get("ready_delay", 6.0)))
                self._ready_deadline = self._ready_at + READY_PATIENCE
            else:
                self._ready_at = None

    @property
    def ready_in(self) -> float | None:
        """Secondes avant le son « canon prêt » (None si rien n'est prévu)."""
        with self._timer_lock:
            if self._ready_at is None:
                return None
            return max(0.0, self._ready_at - self.clock())

    def poll_timers(self, now: float | None = None) -> None:
        """Déclenche ce qui est arrivé à échéance : son du tir, puis « canon prêt »."""
        now = self.clock() if now is None else now
        with self._timer_lock:
            fire = self._pending_fire is not None and now >= self._pending_fire
            shot = self._shot_time
            if fire:
                self._pending_fire = None
        if fire:
            self.trigger("reload", source="touche de tir", shot_time=shot)
        with self._timer_lock:
            due = self._ready_at is not None and now >= self._ready_at
        if due:
            with self._play_lock:
                self._play_ready(now)

    def _play_ready(self, now: float) -> bool:
        cfg = self.cfg
        allowed = bool(cfg.get("ready_enabled") and cfg["enabled"] and self.in_battle)
        busy = bool(allowed and cfg["one_at_a_time"] and self.audio.busy)
        with self._timer_lock:
            if self._ready_at is None or now < self._ready_at:  # un tir vient de relancer le compte
                return False
            if busy and now < self._ready_deadline:  # on laisse le son en cours se terminer
                self._ready_at = now + 0.1
            else:
                self._ready_at = None
        if not allowed or busy:
            return False
        try:
            path, duration = self._play_pick("ready")
        except Exception as exc:
            self.post("log", f"Lecture impossible : {exc}")
            return False
        if path is None:  # pas de son « canon prêt » : on ne dit rien
            return False
        self._played(path, "ready", duration, "canon prêt", self.nation)
        return True

    # ------------------------------------------------------------ boutons (pads)
    def pad_path(self, pad: dict) -> Path | None:
        """Fichier d'un bouton (relatif au dossier de sons, ou absolu). None s'il n'en a pas."""
        file = pad.get("file")
        if not isinstance(file, str) or not file.strip():
            return None
        path = Path(file)
        return path if path.is_absolute() else self.cfg.sounds_path / path

    def play_pad(self, pad_id: str) -> bool:
        """Joue le son d'un bouton de soundboard. Ne plante jamais ; True si joué."""
        try:
            pad = self.cfg.pad(pad_id)
            if pad is None:
                return False
            label = pad.get("label") or "sans nom"
            path = self.pad_path(pad)
            if path is None:
                self.post("log", f"Le bouton « {label} » n'a pas encore de son.")
                return False
            if not path.is_file():
                self.post("log", f"Le son du bouton « {label} » est introuvable ({path.name}).")
                return False
            with self._play_lock:
                if self.cfg["one_at_a_time"]:
                    self.audio.stop_sounds(preview=False)
                try:
                    duration = self.audio.play_file(path, volume=pad.get("volume", 1.0))
                finally:
                    self._report_problems()
                if duration <= 0:
                    self.post("log", f"Bouton « {label} » : le son n'est pas démarré "
                                     "(pas de micro virtuel ni de casque).")
                    return False
                self._played(path, "pad", duration, "bouton", None, pad=pad["id"], label=label)
            return True
        except LibraryError as exc:
            self.post("log", f"Bouton : {exc}")
        except Exception as exc:
            log.exception("Erreur bouton")
            self.post("log", f"Lecture impossible : {exc}")
        return False

    # ------------------------------------------------------------ boucle
    def _load_templates(self) -> None:
        loaded = []
        for spec in self.cfg["templates"]:
            if not spec.get("enabled", True):
                continue
            img = screen.load_image(self.cfg.resolve(spec["file"]))
            if img is None:
                self.post("log", f"Image de calibration manquante : {spec['file']}")
                continue
            lt = LoadedTemplate(spec, img)
            lt.state.confirm = max(1, int(self.cfg["confirm_frames"]))
            loaded.append(lt)
        with self._lock:
            self._templates = loaded
        self._templates_dirty = False

    def _run(self) -> None:
        grabber = None
        monitor_idx = None
        next_api = 0.0
        next_grab = 0.0
        grab_error = ""
        frame = 0
        while not self._stop.is_set():
            t0 = time.monotonic()
            try:
                if self._templates_dirty:
                    self._load_templates()
                if (grabber is None or monitor_idx != self.cfg["monitor_index"]) and t0 >= next_grab:
                    if grabber is not None:
                        grabber.close()
                        grabber = None
                    try:
                        grabber = screen.ScreenGrabber(int(self.cfg["monitor_index"]))
                        monitor_idx = self.cfg["monitor_index"]
                        grab_error = ""
                    except Exception as exc:
                        next_grab = t0 + 2
                        if str(exc) != grab_error:  # on ne répète pas le même message
                            grab_error = str(exc)
                            self.post("log", f"Capture d'écran impossible : {exc}")

                if self._capture_request.is_set():
                    self._capture_request.clear()
                    if grabber is not None:
                        self.last_capture = grabber.grab()
                        self.last_capture_size = grabber.size
                        self.post("captured", grabber.size)
                    else:
                        self.post("log", "Capture d'écran impossible pour l'instant.")

                mode = self.cfg["nation_mode"]
                if mode == "manual":
                    self.set_nation(self.cfg["manual_nation"], "manuel")
                if mode in ("auto", "api") and t0 >= next_api:
                    next_api = t0 + 1.5
                    self.api_status = self.api.poll()
                    if self.api_status["nation"]:
                        self.set_nation(self.api_status["nation"], "API du jeu")

                gate = self._scan(grabber, frame, mode) if grabber is not None else None
                self._update_battle(gate)
                frame += 1

                # sons du tir et « canon prêt » : même sans capture d'écran
                self.poll_timers(t0)
            except Exception as exc:  # on ne laisse jamais mourir le thread
                log.exception("Erreur moteur")
                self.post("log", f"Erreur : {exc}")
                self._stop.wait(1)
            fps = max(1.0, float(self.cfg["scan_fps"]))
            self._stop.wait(max(0.0, 1.0 / fps - (time.monotonic() - t0)))
        if grabber is not None:
            grabber.close()

    def _update_battle(self, gate: bool | None) -> None:
        """Décide si on est en bataille (les sons ne partent qu'en bataille)."""
        if self.cfg["battle_detect"] == "off":
            state, reason = True, "vérification désactivée"
        elif self.api_status["reachable"]:
            state = self.api_status["in_vehicle"]
            reason = "API du jeu"
        elif gate is not None:
            state, reason = gate, "modèle « en bataille »"
        else:
            state, reason = gamestate.mouse_battle_state()
            if state is None:
                state, reason = True, "non vérifié"
        self.in_battle = state
        self.battle_reason = reason

    def _scan(self, grabber: screen.ScreenGrabber, frame: int, nation_mode: str) -> bool | None:
        with self._lock:
            templates = list(self._templates)
        size = grabber.size
        api_gives_nation = nation_mode in ("auto", "api") and self.api_status["nation"]
        check_nations = (nation_mode in ("auto", "screen") and not api_gives_nation
                         and frame % 4 == 0)
        active = [t for t in templates if t.spec["kind"] != "nation" or check_nations]
        if not active:
            return None
        boxes = {id(t): screen.search_box(t.spec["region"], size) for t in active}
        union = screen.union_box(list(boxes.values()))
        image = grabber.grab(union)
        ux, uy = union[0], union[1]

        for t in active:
            x, y, w, h = boxes[id(t)]
            crop = image[y - uy:y - uy + h, x - ux:x - ux + w]
            t.score = screen.match_score(crop, t.for_size(size))

        # condition « en bataille »
        gates = [t for t in active if t.spec["kind"] == "gate"]
        gate = any(t.score >= t.spec["threshold"] for t in gates) if gates else None
        if gate is not None:
            self._update_battle(gate)

        # nation par l'écran
        if check_nations:
            best = max((t for t in active if t.spec["kind"] == "nation"),
                       key=lambda t: t.score - t.spec["threshold"], default=None)
            if best is not None and best.score >= best.spec["threshold"]:
                cand, count = self._nation_candidate
                count = count + 1 if cand == best.spec["nation"] else 1
                self._nation_candidate = (best.spec["nation"], count)
                if count >= 2:
                    self.set_nation(best.spec["nation"], "écran")

        # déclencheurs
        if self.cfg["reload_mode"] in ("screen", "both"):
            for t in active:
                kind = t.spec["kind"]
                if kind not in ("appear", "disappear"):
                    continue
                matched = t.score >= t.spec["threshold"]
                condition = matched if kind == "appear" else not matched
                if t.state.update(condition) and self.in_battle:
                    self.trigger(t.spec.get("event") or "reload", source="écran")

        self.post("scores", {t.spec["id"]: t.score for t in active})
        return gate
