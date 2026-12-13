"""Moteur : détecte rechargement / nation à l'écran et déclenche la soundboard."""

from __future__ import annotations

import logging
import queue
import random
import threading
import time
from dataclasses import dataclass, field

import numpy as np

from wt_soundboard import gamestate, screen
from wt_soundboard.audio import AudioEngine, SoundLibrary
from wt_soundboard.config import Config
from wt_soundboard.inputs import PushToTalk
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


class Engine:
    """Thread principal de détection. Communique avec l'interface via ``self.events``."""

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
        self._pending_fire: float | None = None
        self._last_play = 0.0
        self._nation_candidate: tuple[str | None, int] = (None, 0)
        self._capture_request = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self.last_capture: np.ndarray | None = None
        self.last_capture_size: tuple[int, int] | None = None

    # ------------------------------------------------------------ cycle de vie
    def start(self) -> None:
        self.cfg.ensure_sound_folders()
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
        if self.cfg["reload_mode"] in ("fire_key", "both"):
            self._pending_fire = time.monotonic() + float(self.cfg["fire_delay"])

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

    def trigger(self, event: str = "reload", *, force: bool = False, source: str = "") -> bool:
        """Joue un son de la nation actuelle pour ``event``. Renvoie True si joué."""
        cfg = self.cfg
        now = time.monotonic()
        if not force:
            if not cfg["enabled"] or not self.in_battle:
                return False
            if now - self._last_play < float(cfg["cooldown"]):
                return False
            if cfg["one_at_a_time"] and self.audio.busy:
                return False
            if random.random() > float(cfg["chance"]):
                self._last_play = now
                return False
        path = self.library.pick(self.nation, event)
        if path is None and not force:
            self.post("log", f"Aucun son pour {nation_label(self.nation)} / {event} "
                             f"(dossier sounds/{self.nation or 'common'}/{event})")
            self._last_play = now
            return False
        try:
            duration = self.audio.play_file(path)
        except Exception as exc:
            self.post("log", f"Lecture impossible : {exc}")
            return False
        self._last_play = now
        if cfg["ptt_key"] and duration > 0:
            self.ptt.hold(cfg["ptt_key"], duration + 0.15)
        name = path.name if path else "bip de test"
        self.post("played", {"event": event, "file": name, "source": source,
                             "nation": self.nation})
        return True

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
        frame = 0
        while not self._stop.is_set():
            t0 = time.monotonic()
            try:
                if self._templates_dirty:
                    self._load_templates()
                if grabber is None or monitor_idx != self.cfg["monitor_index"]:
                    if grabber is not None:
                        grabber.close()
                    try:
                        grabber = screen.ScreenGrabber(int(self.cfg["monitor_index"]))
                        monitor_idx = self.cfg["monitor_index"]
                    except Exception as exc:
                        grabber = None
                        self.post("log", f"Capture d'écran impossible : {exc}")
                        self._stop.wait(2)
                        continue

                if self._capture_request.is_set():
                    self._capture_request.clear()
                    self.last_capture = grabber.grab()
                    self.last_capture_size = grabber.size
                    self.post("captured", grabber.size)

                mode = self.cfg["nation_mode"]
                if mode == "manual":
                    self.set_nation(self.cfg["manual_nation"], "manuel")
                if mode in ("auto", "api") and t0 >= next_api:
                    next_api = t0 + 1.5
                    self.api_status = self.api.poll()
                    if self.api_status["nation"]:
                        self.set_nation(self.api_status["nation"], "API du jeu")

                gate = self._scan(grabber, frame, mode)
                self._update_battle(gate)
                frame += 1

                if self._pending_fire is not None and t0 >= self._pending_fire:
                    self._pending_fire = None
                    self.trigger("reload", source="touche de tir")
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
