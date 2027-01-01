"""Moteur : détecte rechargement / nation à l'écran et déclenche la soundboard."""

from __future__ import annotations

import logging
import queue
import random
import re
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, NamedTuple

import numpy as np

from wt_soundboard import gamestate, screen
from wt_soundboard.audio import AudioEngine, SoundLibrary
from wt_soundboard.config import Config
from wt_soundboard.inputs import InputManager, PushToTalk
from wt_soundboard.inputs import normalize as normalize_key
from wt_soundboard.library import LibraryError
from wt_soundboard.nations import EVENTS, NATIONS, event_label, nation_label
from wt_soundboard.wt_api import AIR, WTApi, unreachable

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


class Refusal(NamedTuple):
    """Le dernier tir entendu qui n'a pas fait de son, et pourquoi (en mots simples)."""

    time: float  # heure (time.time())
    why: str  # « le jeu n'était pas la fenêtre active »…


READY_PATIENCE = 2.0  # « canon prêt » attend au plus ce temps qu'un autre son se termine
READY_MARGIN = 0.5  # avec « canon prêt », le délai entre deux sons reste sous le rechargement…
READY_MIN_COOLDOWN = 1.5  # … sans descendre sous ce temps (rafales de clics)
PTT_EARLY = 0.3  # son coupé plus tôt que ça avant sa fin : on relâche la touche push-to-talk
SCAN_RETRY = 2.0  # après une erreur de détection à l'écran, on attend avant de réessayer
NO_OUTPUT = "Le son n'est pas parti : ni le faux micro ni ton casque ne marchent."
# un son demandé pendant que la relance du son rouvre les sorties : il attend au plus ce temps
# qu'elles soient rouvertes (sur Windows, elles le sont en ~0,1 s), puis part
RESTART_WAIT = 1.0
NO_OUTPUT_RESTARTING = ("Ce son n'est pas parti : l'appli relançait le son à ce moment-là (ce "
                        "n'est pas une panne).")
PAD_RESTARTING = ("Bouton « {label} » : pas parti, l'appli relançait le son à ce moment-là (ce "
                  "n'est pas une panne).")
OUTPUT_CHECK = 2.0  # secondes entre deux vérifications des sorties audio
OUTPUT_LABELS = {"cable": "le faux micro", "monitor": "ton casque", "preview": "ton casque (écoute)",
                 "mic": "ton micro"}
MIC_STOPPED = ("Ton micro s'est arrêté (débranché ?) : ta voix ne passe plus. "
               "Rebranche-le puis relance le son.")
MIC_STOPPED_AUTO = ("Ton micro s'est arrêté (débranché ?) : ta voix ne passe plus. "
                    "Je relance le son tout seul…")
# Relance automatique du son (Windows a coupé un appareil : casque débranché, service du son
# relancé au réveil du PC…). Attente avant chaque essai : l'appareil revient souvent en 1 à 3 s.
AUTO_RESTART_DELAYS = (2.0, 3.0, 5.0, 10.0, 20.0, 30.0, 60.0, 60.0)  # 8 essais, ~3 min en tout
AUTO_RESTART_CALM = 60.0  # recoupé moins de 60 s après être reparti : les essais continuent
AUTO_RESTART_PAUSE = 600.0  # après l'abandon : plus d'essai tout seul (sauf appareil branché)
# … sauf si plus rien ne sort nulle part (ni faux micro, ni casque) : un essai ne coupe alors
# rien. On réessaie sans rien dire, de plus en plus rarement : le service du son de Windows resté
# arrêté plus de 3 min ne change pas la liste des appareils quand il revient. Si le casque
# marche, pas d'essai muet : chacun couperait le casque (et une écoute en cours) pour rien.
AUTO_QUIET_FIRST = 30.0
AUTO_QUIET_MAX = 300.0
AUTO_MONITOR_TRIES = 2  # seul le casque manque (sons et voix passent) : pas plus d'essais que ça
AUTO_BUSY_RETRY = 2.0  # une relance tourne déjà (le joueur a cliqué) : on regarde de nouveau après
DEVICE_SETTLE = 1.5  # un appareil vient d'apparaître : on lui laisse ce temps avant de relancer
RESTART_SETTLE = 1.0  # après une relance : le temps laissé aux flux pour donner signe de vie
AUTO_TRYING = "Je relance le son tout seul…"
AUTO_BACK = "Le son s'était coupé, il est reparti tout seul."
# le faux micro marche (les sons partent) : seul le micro et/ou le casque manque
AUTO_FAILED_MIC = ("Ton micro ne revient pas : les sons partent, mais pas ta voix. Rebranche-le, "
                   "puis clique sur « ⟳ Relancer le son ».")
AUTO_FAILED_MONITOR = ("Ton casque ne revient pas : tes coéquipiers entendent toujours les sons, "
                       "mais pas toi. Rebranche-le, puis clique sur « ⟳ Relancer le son ».")
AUTO_FAILED_BOTH = ("Ton micro et ton casque ne reviennent pas : les sons partent, mais pas ta "
                    "voix, et tu ne les entends plus. Rebranche-les, puis clique sur "
                    "« ⟳ Relancer le son ».")
AUTO_FAILED_CABLE = ("Le son ne repart pas tout seul. Clique sur « ⟳ Relancer le son » ; si ça ne "
                     "marche toujours pas, redémarre le PC.")
# le faux micro ne revient pas, mais le casque marche : les coéquipiers n'entendent plus rien
AUTO_FAILED_CABLE_ONLY = ("Le faux micro ne revient pas : tu entends les sons dans ton casque, mais "
                          "tes coéquipiers ne les entendent plus. Clique sur « ⟳ Relancer le son » "
                          "; si ça ne marche toujours pas, redémarre le PC.")
# pas de faux micro depuis le début (pas encore installé) : seul le casque comptait
AUTO_FAILED_HEADSET = ("Ton casque ne revient pas : tu n'entends plus les sons. Rebranche-le, "
                       "puis clique sur « ⟳ Relancer le son ».")
DEVICE_TRIES = 5  # relances pour un appareil branché : pas plus que ça…
DEVICE_TRIES_WINDOW = 600.0  # … sur ce temps (un appareil qui clignote ne relance pas sans fin)
AUTO_DEVICE = "Tu as branché un appareil : j'ai relancé le son pour le prendre."
HOTKEY_NAMES = ("capture", "play", "toggle", "next_nation", "save_capture", "stop")
# Touche « Couper tous les sons » donnée une fois (installation neuve ou config d'avant 2.2) si
# le joueur n'en a pas : Pause (Pause/Attn) ne sert ni dans War Thunder, ni dans Hell Let Loose,
# ni à NVIDIA / GeForce NOW / Steam / au navigateur (F5 recharge la page, F11 plein écran, F12
# photo, F1-F4 places du char dans HLL, Alt+F9/F10 NVIDIA, F6-F10 déjà pris par l'appli).
STOP_KEY = "pause"
PAD_MISSING_EVERY = 3.0  # un bouton sans son martelé : un seul signal toutes les 3 s
NOT_IN_FRONT = "le jeu n'est pas au premier plan"  # mêmes mots que gamestate.mouse_battle_state
IN_PLANE = "en avion ou en hélicoptère"
INTERNAL_ERROR = "Un souci interne est arrivé ; l'appli continue."  # détail dans le fichier journal
REAL_SHOTS = ("touche de tir", "écran")  # sources d'un vrai tir (pas un essai ni un raccourci)
REFUSAL_LOG_EVERY = 20.0  # au plus une ligne de journal « tir sans son » par 20 s
# raison donnée par _update_battle -> ce qu'on dit au joueur après un tir sans son
REFUSAL_WHY = {
    NOT_IN_FRONT: "le jeu n'était pas la fenêtre active",
    "souris visible (hangar / menu)": "la souris était visible, l'appli t'a cru au hangar "
                                      "ou dans un menu",
    "API du jeu": "le jeu disait que tu n'étais pas dans un véhicule",
    "modèle « en bataille »": "ton image « en bataille » n'était pas à l'écran",
    IN_PLANE: "tu étais en avion ou en hélicoptère",
}
# API du jeu (port 8111), interrogée dans son propre fil pour ne jamais retarder le son du tir
API_EVERY = 1.5  # secondes entre deux questions
API_SLOW_EVERY = 10.0  # … quand le jeu n'a pas répondu API_FAILS_BEFORE_SLOW fois de suite
API_FAILS_BEFORE_SLOW = 3
API_SOURCE = "lue dans le jeu"  # source de la nation quand c'est le jeu qui la donne
LAST_TIME = "la dernière fois"  # source de la nation reprise du lancement d'avant
CONFIRMED_SOURCES = ("manuel", API_SOURCE)  # nations sûres, gardées dans « last_nation »
# Sons du tir et « canon prêt » de la nation décodés à l'avance, dans un fil : le premier tir
# n'a plus à décoder pendant que le joueur vise (le décodage fait saccader la souris).
PRELOAD_MAX_FILES = 40  # par événement
PRELOAD_MAX_BYTES = 5_000_000  # un fichier plus gros (longue musique) n'est pas préchargé
GFN_SILENT = 30.0  # GeForce Now vu devant et jeu muet depuis ce temps : la nation ne viendra pas


def _called_back(part: Any) -> bool:
    """Le flux de ce morceau (faux micro, micro, casque) a déjà tourné au moins une fois.
    Vrai pour un objet qui ne le dit pas (faux moteur audio des essais)."""
    if part is None:
        return True
    last = getattr(part, "last_callback", None)
    return not isinstance(last, (int, float)) or last > 0.0


def _failed_text(missing: set[str], cable_open: bool = True, monitor_open: bool = False) -> str:
    """Message d'abandon de la relance automatique : ce qui ne revient pas, en mots simples.

    ``cable_open`` / ``monitor_open`` : le faux micro / le casque sont ouverts en ce moment.
    « Redémarre le PC » n'est dit que si plus aucun son ne sort nulle part."""
    if "cable" in missing:
        return AUTO_FAILED_CABLE_ONLY if monitor_open else AUTO_FAILED_CABLE
    if not cable_open:  # jamais eu de faux micro : seul le casque pouvait manquer
        return AUTO_FAILED_HEADSET
    if "mic" in missing:
        return AUTO_FAILED_BOTH if "monitor" in missing else AUTO_FAILED_MIC
    return AUTO_FAILED_MONITOR


def _plugged(old: Any, new: Any) -> bool:
    """Un appareil de son est apparu entre les deux listes de ``audio.device_signature``
    (sorties, entrées). Un appareil retiré ne compte pas : il ne peut rien faire revenir, et
    relancer le son pour lui le couperait pour rien (un flux qui tombe est vu à part)."""
    try:
        return any(Counter(n) - Counter(o) for o, n in zip(old, new, strict=True))
    except (TypeError, ValueError):  # forme inattendue : on fait comme si ça avait changé
        return old != new


class Engine:
    """Thread principal de détection. Communique avec l'interface via ``self.events``.

    Événements envoyés : ``("log", texte)``, ``("played", {...})``, ``("nation", (nation, source))``,
    ``("config", None)``, ``("captured", taille)``, ``("scores", {...})``,
    ``("hotkey", "save_capture" | "stop" | "toggle" | "next_nation")`` (« toggle » et
    « next_nation » : déjà faits par le moteur, l'interface peut le faire entendre dans le
    casque), ``("no_sound", {"event", "nation"})`` (un tir sans aucun son à jouer),
    ``("sound_error", {"path", "message"})``,
    ``("audio_problem", ["cable" | "monitor" | "preview" | "mic", …])`` (liste vide = c'est reparti),
    ``("audio_recovery", {"state": "trying" | "back" | "failed" | "stopped", "text": str})``
    (relance automatique du son : « trying » est envoyé JUSTE AVANT le ``audio_problem`` qu'elle
    va réparer ; « back » = reparti tout seul, « failed » = abandon, il faut cliquer ; « stopped »
    = le joueur a relancé lui-même),
    ``("live_problem", {"what": "radio" | "music", "message": str})`` (effet radio ou musique
    de fond coupés après un problème ; le son et la voix continuent).
    """

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.events: queue.Queue = queue.Queue()
        self.library = SoundLibrary(cfg.sounds_path)
        self.audio = AudioEngine(cfg, self.library)
        self.audio.on_event = self._audio_event
        self.api = WTApi(cfg["api_url"])
        self.ptt = PushToTalk()
        self.nation: str | None = cfg["manual_nation"] if cfg["nation_mode"] == "manual" else None
        self.nation_source = "manuel" if self.nation else ""
        if "last_nation" not in cfg:  # posée ici, avant tout fil (réglages remis à zéro…)
            cfg["last_nation"] = ""  # comme config.DEFAULTS : "" (ou None, ou inconnue) = aucune
        if self.nation is None and cfg.get("last_nation") in NATIONS:
            # Auto : en attendant que le jeu la donne, la dernière nation sûre (jamais « usa »
            # par défaut). Sans elle, avec des sons rangés par nation, aucun son ne partirait.
            self.nation, self.nation_source = cfg.get("last_nation"), LAST_TIME
        # dernière réponse de l'API du jeu, posée par le fil « wt-api » (le moteur ne fait que lire)
        self.api_status = unreachable()
        self._api_thread: threading.Thread | None = None
        self._api_wake = threading.Event()  # réveille le fil de l'API (arrêt, passage en Auto)
        self.gfn_seen = False  # une fenêtre GeForce Now a été vue au premier plan
        self.api_ever_answered = False  # le jeu a répondu au moins une fois sur ce PC
        self._api_since: float | None = None  # heure (monotonic) du lancement du fil de l'API
        self.in_battle = True
        self.battle_reason = ""
        self._templates: list[LoadedTemplate] = []
        self._templates_dirty = True
        self.clock: Callable[[], float] = time.monotonic  # remplaçable dans les tests
        self._pending_fire: float | None = None
        self._shot_time: float | None = None
        # (en bataille ?, raison, l'appli était devant ?) au moment du clic
        self._shot_state: tuple[bool, str, bool] | None = None
        self.app_in_front = False  # une fenêtre de l'appli elle-même est au premier plan
        self.last_refusal: Refusal | None = None  # dernier vrai tir sans son (pause, pas en bataille)
        self._refusal_said = float("-inf")  # heure (clock) de la dernière ligne de journal à ce sujet
        self._last_play = 0.0
        self._ready_at: float | None = None  # heure prévue du son « canon prêt »
        self._ready_deadline = 0.0
        # (événement, heure de fin dans le faux micro) du son qui finit le plus tard
        self._playing: tuple[str, float] = ("", 0.0)
        self._play_lock = threading.RLock()  # une lecture à la fois (peut durer : décodage)
        # boutons qui jouent encore : id -> heure (clock) de fin dans le faux micro. Rappuyer sur
        # la touche d'un bouton qui joue l'arrête (voir press_pad).
        self._pads_on: dict[str, float] = {}
        self._pad_missing_said: dict[str, float] = {}  # id -> heure du dernier « introuvable »
        self._timer_lock = threading.Lock()  # minuteries ; jamais gardé longtemps
        self._no_output_said = False  # pour ne pas répéter « le son n'est pas parti »
        self._dead_outputs: list[str] = []  # sorties audio arrêtées, déjà signalées
        # Relance du son : une seule à la fois, celle du joueur (bouton) comme l'automatique.
        self._restart_lock = threading.Lock()
        self._recover_lock = threading.RLock()  # état ci-dessous (jamais gardé pendant une relance)
        # relance automatique en cours : {"want", "tries", "next" (heure clock ou None)}
        self._recover: dict | None = None
        self._recent_tries: tuple[int, float] = (0, float("-inf"))  # (essais, valables jusqu'à)
        self._recover_thread: threading.Thread | None = None
        self._device_sig: Any = None  # appareils vus par Windows (audio.device_signature)
        self._device_changed_at: float | None = None
        self.restart_settle = RESTART_SETTLE  # remplaçable dans les tests (faux flux muets)
        self._gave_up = False  # la relance automatique a abandonné (le joueur doit cliquer)
        self._device_tries: list[float] = []  # heures des relances pour un appareil branché
        # (appareils vus, ce qui manquait encore) après une relance « appareil branché » qui n'a
        # rien réparé : les mêmes appareils ne relancent plus le son pour rien
        self._device_useless: tuple[Any, frozenset] | None = None
        # levé sauf pendant qu'une relance rouvre les sorties (un son demandé alors attend)
        self._audio_ready = threading.Event()
        self._audio_ready.set()
        self._closed = False  # moteur arrêté (fermeture de l'appli) : plus aucune relance
        # lance la relance automatique (un fil à part : la détection du tir ne s'arrête pas)
        self._spawn: Callable[[Callable[[], None]], Any] = self._spawn_thread
        self.stats: dict[str, int] = {"total": 0, "reload": 0, "ready": 0, "pad": 0}
        self.last_played: LastPlayed | None = None
        self.started_at = time.time()
        self._nation_candidate: tuple[str | None, int] = (None, 0)
        self._capture_request = threading.Event()
        self._preload_lock = threading.Lock()
        self._preload_want: str | None = None
        self._preload_thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self.last_capture: np.ndarray | None = None
        self.last_capture_size: tuple[int, int] | None = None
        self._sizes_said: set[tuple[int, int]] = set()  # tailles d'écran déjà dites au journal
        self._screens_said: set[int] = set()  # écrans introuvables déjà dits au journal
        self._give_stop_key()

    def _give_stop_key(self) -> None:
        """Une seule fois : « Couper tous les sons » reçoit la touche Pause si le joueur n'a
        rien mis et que Pause ne sert à rien d'autre (sans ça, un long bouton lancé en jeu ne
        s'arrête qu'en sortant du jeu). Un joueur qui l'enlève ensuite ne la revoit pas."""
        cfg = self.cfg
        if cfg.get("stop_key_given"):
            return
        cfg["stop_key_given"] = True
        hotkeys = cfg.get("hotkeys")
        if not isinstance(hotkeys, dict) or normalize_key(str(hotkeys.get("stop") or "")):
            return
        taken = {normalize_key(k) for k in hotkeys.values() if isinstance(k, str)}
        taken |= {normalize_key(str(cfg.get(k) or "")) for k in ("fire_key", "ptt_key")}
        for pad in cfg.get("pads", []) or []:
            if isinstance(pad, dict) and isinstance(pad.get("key"), str):
                taken.add(normalize_key(pad["key"]))
        if STOP_KEY not in taken:
            hotkeys["stop"] = STOP_KEY

    # ------------------------------------------------------------ cycle de vie
    def start(self) -> None:
        self._closed = False
        try:
            self.cfg.ensure_sound_folders()
        except OSError as exc:
            self.post("log", f"Impossible de créer les dossiers de sons ({exc.strerror or exc}).")
        self.audio.start()
        if self.audio.error:
            self.post("log", f"Audio : {self.audio.error}")
        self._stop.clear()
        self.preload(self.nation)
        self._api_wake.clear()
        self._api_since = time.monotonic()
        self._api_thread = threading.Thread(target=self._api_loop, name="wt-api", daemon=True)
        self._api_thread.start()
        self._thread = threading.Thread(target=self._run, name="wt-engine", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._closed = True  # plus aucune relance du son, ni automatique ni demandée
        self._stop.set()
        self._api_wake.set()
        if self._thread:
            self._thread.join(timeout=2)
        if self._api_thread:
            self._api_thread.join(timeout=2)
        with self._recover_lock:
            self._recover = None
            thread = self._recover_thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=5)
        with self._timer_lock:
            self._pending_fire = self._ready_at = None
        # une relance en cours (bouton) finit d'abord : sinon elle rouvrirait le son après l'arrêt
        locked = self._restart_lock.acquire(timeout=5)
        try:
            self.ptt.release()
            self.audio.stop()
        finally:
            if locked:
                self._restart_lock.release()

    def restart_audio(self) -> None:
        """Relance le son : bouton « ⟳ Relancer le son », appareil changé dans Réglages.

        Une seule relance à la fois : si la relance automatique tourne, on attend qu'elle
        finisse, puis on relance quand même (le joueur a pu changer d'appareil entre-temps).
        Le joueur reprend la main : la relance automatique en attente est oubliée.
        """
        with self._restart_lock:
            if self._closed:
                return
            with self._recover_lock:
                stopped = self._recover is not None or self._gave_up
                self._recover = None
                self._recent_tries = (0, float("-inf"))
                self._gave_up = False
            if stopped:
                self.post("audio_recovery", {"state": "stopped", "text": ""})
            self._restart_core()
        self._say_restarted()

    def _restart_core(self) -> None:
        """La relance elle-même (verrou ``_restart_lock`` tenu)."""
        self._audio_ready.clear()  # un son demandé maintenant attend les sorties rouvertes
        try:
            self.library.clear_cache()
            self.library.root = self.cfg.sounds_path
            self.audio.start()
        finally:
            # les sons en cours sont perdus : un bouton qui jouait n'est plus « en cours » (sinon
            # son prochain appui couperait un AUTRE son, lancé depuis, au lieu de le rejouer).
            # AVANT de rendre la main aux sons en attente : un bouton qui part juste après la
            # relance reste « en cours » (son rappui l'arrête, il ne le relance pas par-dessus)
            self._pads_on.clear()
            self._audio_ready.set()
        self.preload(self.nation)  # le cache vient d'être vidé
        self._no_output_said = False
        if self._dead_outputs:
            self._dead_outputs = []
            self.post("audio_problem", [])

    def _say_restarted(self) -> None:
        if self.audio.error:
            self.post("log", f"Audio : {self.audio.error}")
        elif getattr(self.audio, "cable", None) is None:
            self.post("log", "Son relancé, mais le faux micro est toujours introuvable.")
        else:
            problems = getattr(self.audio, "part_problems", None)  # micro ou casque restés en panne
            problems = [str(p).strip() for p in problems or () if str(p).strip()]
            if problems:
                first = problems[0][:1].lower() + problems[0][1:]
                self.post("log", "Son relancé, mais " + " ".join([first] + problems[1:]))
            else:
                self.post("log", "Son relancé.")

    def check_outputs(self) -> list[str]:
        """Sorties audio arrêtées toutes seules (casque débranché…) ; prévient une fois.

        Appelée par la boucle du moteur. Quand la liste change : ``("audio_problem", liste)``
        et une ligne de journal. Le remède est ``restart_audio()``.
        """
        try:
            dead = list(self.audio.dead_outputs())
        except Exception:  # faux moteur audio (tests), pilote capricieux
            return self._dead_outputs
        if dead != self._dead_outputs:
            self._dead_outputs = dead
            auto = bool(dead) and self._plan_recovery()
            if auto:  # avant « audio_problem » : l'interface sait déjà que ça va repartir
                self.post("audio_recovery", {"state": "trying", "text": AUTO_TRYING})
            self.post("audio_problem", list(dead))
            outputs = [d for d in dead if d != "mic"]  # le micro n'est pas une sortie : à part
            if outputs:
                names = " et ".join(dict.fromkeys(OUTPUT_LABELS.get(d, d) for d in outputs))
                self.post("log", f"Le son ne sort plus vers {names} (appareil débranché ?). "
                                 + (AUTO_TRYING if auto else "Rebranche-le puis relance le son."))
            if "mic" in dead:
                self.post("log", MIC_STOPPED_AUTO if auto else MIC_STOPPED)
        return dead

    # ------------------------------------------------------------ relance automatique du son
    def _plan_recovery(self) -> bool:
        """Une sortie (ou le micro) vient de s'arrêter toute seule : prévoit une relance.

        Faux (rien de prévu : le joueur clique) si l'appli se ferme, si la relance automatique
        est coupée dans les réglages (``auto_restart_audio``), ou si elle vient d'abandonner
        (``AUTO_RESTART_PAUSE``). Des pannes rapprochées partagent le même nombre d'essais
        (``AUTO_RESTART_CALM``) : jamais de relances sans fin.
        """
        if self._closed or not self.cfg.get("auto_restart_audio", True):
            return False
        now = self.clock()
        with self._recover_lock:
            r = self._recover
            if r is not None and not r.get("device") and not r.get("quiet"):
                if r["next"] is None and not self._recover_running():
                    r["next"] = now + self._delay(r["tries"])
                return True
            tries, until = self._recent_tries
            if now >= until:
                tries = 0
            if tries >= len(AUTO_RESTART_DELAYS):
                return False
            want = {name for name in ("cable", "mic", "monitor")
                    if getattr(self.audio, name, None) is not None}
            self._recover = {"want": want or {"cable"}, "tries": tries,
                             "next": now + self._delay(tries)}
            return True

    @staticmethod
    def _delay(tries: int) -> float:
        return AUTO_RESTART_DELAYS[min(max(0, tries), len(AUTO_RESTART_DELAYS) - 1)]

    def _recover_running(self) -> bool:
        thread = self._recover_thread
        return thread is not None and thread.is_alive()

    def _spawn_thread(self, work: Callable[[], None]) -> threading.Thread:
        thread = threading.Thread(target=work, name="wt-relance-son", daemon=True)
        self._recover_thread = thread
        thread.start()
        return thread

    @property
    def recovering(self) -> bool:
        """Une relance automatique du son est prévue ou en cours."""
        r = self._recover
        return r is not None and not r.get("device") and not r.get("quiet")

    def check_devices(self) -> None:
        """Regarde si Windows voit d'autres appareils de son qu'avant (casque, micro ou VB-Cable
        branché ou retiré). Appelée par la boucle du moteur, toutes les ``OUTPUT_CHECK`` s."""
        reader = getattr(self.audio, "device_signature", None)
        if not callable(reader):
            return
        try:
            sig = reader()
        except Exception:  # noqa: BLE001 - pilote capricieux : on regardera la prochaine fois
            return
        if sig is None:
            return
        with self._recover_lock:
            old, self._device_sig = self._device_sig, sig
            if old is not None and _plugged(old, sig):
                self._device_changed_at = self.clock()

    def _missing_parts(self) -> set[str]:
        """Ce que les réglages demandent et qui n'est pas ouvert en ce moment."""
        audio, cfg = self.audio, self.cfg
        missing = set()
        if getattr(audio, "error", None) or getattr(audio, "cable", None) is None:
            missing.add("cable")
        if cfg.get("mic_passthrough", True) and getattr(audio, "mic", None) is None:
            missing.add("mic")
        if cfg.get("monitor_enabled", True) and getattr(audio, "monitor", None) is None:
            missing.add("monitor")
        return missing

    def _sound_in_use(self) -> bool:
        """Un son joue (faux micro ou casque), une écoute est en cours, ou le joueur parle :
        une relance « pour voir » (appareil branché, essai muet) les couperait."""
        audio = self.audio
        try:
            if getattr(audio, "busy", False) is True or getattr(audio, "previewing", False) is True:
                return True
            talking = getattr(audio, "voice_talking", False)  # (une propriété)
            return (talking() if callable(talking) else talking) is True
        except Exception:  # noqa: BLE001 - faux moteur audio, pilote capricieux
            return False

    def recover_tick(self) -> bool:
        """Appelée par la boucle du moteur : lance la relance prévue quand son heure est venue,
        ou tout de suite (après ``DEVICE_SETTLE``) quand un appareil vient d'apparaître. Vrai
        si une relance est lancée (dans un fil à part).

        Une relance « pour voir » (appareil branché alors que tout ne marche pas, essai muet
        après l'abandon) attend qu'aucun son ne joue et que le joueur ne parle pas. Les mêmes
        appareils ne relancent pas deux fois le son pour rien (``_device_useless``)."""
        if self._closed:
            return False
        now = self.clock()
        launch = None
        with self._recover_lock:
            if self._recover_running():
                return False
            r = self._recover
            changed = self._device_changed_at
            device_ready = changed is not None and now >= changed + DEVICE_SETTLE
            due = r is not None and r["next"] is not None and (now >= r["next"] or device_ready)
            if due and r.get("quiet") and self._sound_in_use():
                return False  # (l'heure est passée : on regarde de nouveau au prochain tour)
            if device_ready and r is not None:
                self._device_changed_at = None
            if due:
                r["next"] = None  # l'appareil est peut-être revenu : on essaie sans attendre
                r["tries"] += 1
                launch = r
            elif device_ready and r is None:
                if not self.cfg.get("auto_restart_audio", True):
                    self._device_changed_at = None
                elif not self._sound_in_use():  # sinon : on attend la fin du son
                    self._device_changed_at = None
                    missing = frozenset(self._missing_parts())
                    recent = [t for t in self._device_tries if now - t < DEVICE_TRIES_WINDOW]
                    self._device_tries = recent
                    useless = self._device_useless == (self._device_sig, missing)
                    if missing and not useless and len(recent) < DEVICE_TRIES:
                        self._device_tries.append(now)
                        launch = self._recover = {"want": None, "tries": 0, "next": None,
                                                  "device": True, "sig": self._device_sig}
        if launch is None:
            return False
        self._spawn(lambda: self._recover_once(launch))
        return True

    def _recover_once(self, r: dict) -> None:
        """Un essai de relance automatique (fil « wt-relance-son »)."""
        if not self._restart_lock.acquire(blocking=False):
            # le joueur relance lui-même en ce moment : on regarde de nouveau un peu après
            with self._recover_lock:
                if self._recover is r and not r.get("device"):
                    r["tries"] -= 1
                    r["next"] = self.clock() + AUTO_BUSY_RETRY
                elif self._recover is r:
                    self._recover = None
            return
        try:
            with self._recover_lock:
                if self._recover is not r or self._closed:
                    return
            before = self._missing_parts()
            log.info("Relance automatique du son (essai %s)", r["tries"])
            try:
                self._restart_core()
            except Exception:  # noqa: BLE001 - compté comme un essai raté
                log.exception("Relance automatique du son impossible")
            missing = self._still_missing(r)
        finally:
            self._restart_lock.release()
        self._recover_result(r, missing, before)

    def _still_missing(self, r: dict) -> set[str]:
        """Après une relance : ce qui ne marche toujours pas parmi ce qui marchait avant la panne
        (ou, pour un appareil branché, parmi ce que les réglages demandent)."""
        audio = self.audio
        want = r["want"] if r.get("want") is not None else {"cable", "mic", "monitor"}
        missing = {p for p in want if getattr(audio, p, None) is None}
        if r.get("want") is None:
            missing &= self._missing_parts()
        # le faux micro ne compte que s'il marchait avant la panne : sans faux micro (pas encore
        # installé), « le casque est revenu » veut dire « c'est reparti »
        if "cable" in want and getattr(audio, "error", None):
            missing.add("cable")
        if not missing and self.restart_settle > 0:
            # un flux ouvert pendant que Windows relance son service peut ne jamais tourner
            deadline = time.monotonic() + self.restart_settle
            while True:
                silent = {p for p in want if not _called_back(getattr(audio, p, None))}
                if not silent or time.monotonic() >= deadline or self._closed:
                    break
                time.sleep(0.05)
            missing |= silent
        try:
            missing |= set(audio.dead_outputs()) - {"preview"}
        except Exception:  # noqa: BLE001 - faux moteur audio (essais)
            pass
        return missing

    def _recover_result(self, r: dict, missing: set[str], before: set[str]) -> None:
        now = self.clock()
        post: list[tuple[str, Any]] = []
        with self._recover_lock:
            if self._recover is not r:  # le joueur a relancé lui-même entre-temps
                return
            device = bool(r.get("device"))
            cable_ok = "cable" not in missing and getattr(self.audio, "cable", None) is not None
            monitor_ok = ("monitor" not in missing
                          and getattr(self.audio, "monitor", None) is not None)
            nothing_out = not cable_ok and not monitor_ok  # aucun son ne sort nulle part
            if not missing:
                self._recover = None
                self._device_useless = None
                was_given_up, self._gave_up = self._gave_up, False
                if not device:
                    self._recent_tries = (r["tries"], now + AUTO_RESTART_CALM)
                text = AUTO_BACK if (not device or was_given_up) else AUTO_DEVICE
                if not device or was_given_up or before:
                    post += [("log", text), ("audio_recovery", {"state": "back", "text": text})]
            elif device:
                self._recover = None  # rien de mieux : pas d'autre essai pour cet appareil
                # ces appareils ne réparent pas ce qui manque : pas de nouvelle relance pour eux
                self._device_useless = (r.get("sig"), frozenset(self._missing_parts()))
                log.info("Appareil branché : le son est relancé, il manque encore %s",
                         sorted(missing))
                if before - missing:  # quelque chose est quand même revenu
                    post.append(("log", AUTO_DEVICE))
            elif r.get("quiet") and nothing_out:  # après l'abandon : rien ne sort encore
                r["wait"] = min(AUTO_QUIET_MAX, r["wait"] * 2)
                r["next"] = now + r["wait"]
            elif r.get("quiet"):
                # des sons repartent, mais pas tout : plus d'essai muet (il couperait les sons)
                self._recover = None
                text = _failed_text(missing, cable_ok, monitor_ok)
                post += [("log", text), ("audio_recovery", {"state": "failed", "text": text})]
            elif (r["tries"] >= len(AUTO_RESTART_DELAYS)
                  or (missing <= {"monitor"} and cable_ok and r["tries"] >= AUTO_MONITOR_TRIES)):
                self._recover = None
                self._gave_up = True
                self._recent_tries = (len(AUTO_RESTART_DELAYS), now + AUTO_RESTART_PAUSE)
                if nothing_out:
                    # rien ne sort : réessayer ne coupe rien (le joueur peut aussi cliquer)
                    self._recover = {"want": r["want"], "tries": r["tries"], "quiet": True,
                                     "wait": AUTO_QUIET_FIRST, "next": now + AUTO_QUIET_FIRST}
                text = _failed_text(missing, cable_ok, monitor_ok)
                post += [("log", text), ("audio_recovery", {"state": "failed", "text": text})]
            else:
                r["next"] = now + self._delay(r["tries"])
                log.info("Le son ne repart pas encore (%s) : nouvel essai dans %.0f s",
                         sorted(missing), r["next"] - now)
        for kind, payload in post:
            self.post(kind, payload)

    def _audio_event(self, kind: str, payload: Any) -> None:
        """Ce que le son a à dire à l'interface (effet radio ou musique coupés…)."""
        self.post(kind, payload)
        if kind == "live_problem" and isinstance(payload, dict) and payload.get("message"):
            self.post("log", str(payload["message"]))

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
                    self._shot_state = (bool(self.in_battle), str(self.battle_reason),
                                        bool(self.app_in_front))
                    self._pending_fire = now + float(self.cfg["fire_delay"])

    def on_hotkey(self, name: str) -> None:
        """Raccourci géré par l'interface : on le lui transmet, rien d'autre."""
        self.post("hotkey", name)

    def stop_sounds(self, preview: bool = True) -> None:
        """Coupe tous les sons en cours ET relâche la touche push-to-talk.

        C'est la méthode à appeler pour le bouton et le raccourci « stop » (pas
        ``audio.stop_sounds``, qui laisserait la touche enfoncée). ``preview=False`` : l'écoute
        dans le casque continue. « Canon prêt », s'il est prévu, reste prévu.
        """
        with self._play_lock:
            self.audio.stop_sounds(preview)
            self.ptt.release()
            self._playing = ("", 0.0)
            self._pads_on.clear()

    def hotkey_actions(self) -> dict[str, Callable[[], None]]:
        """Touche -> action, pour tous les raccourcis fixes réglés.

        Deux raccourcis sur la même touche : le premier de ``HOTKEY_NAMES`` gagne
        (voir ``key_conflicts``).
        """
        named: dict[str, Callable[[], None]] = {
            "capture": self.request_capture,
            "play": lambda: self.trigger("reload", force=True, source="raccourci"),
            "toggle": lambda: self._from_hotkey("toggle", self.toggle),
            "next_nation": lambda: self._from_hotkey("next_nation", self.cycle_nation),
            "save_capture": lambda: self.on_hotkey("save_capture"),
            "stop": lambda: self.on_hotkey("stop"),
        }
        hotkeys = self.cfg["hotkeys"]
        actions: dict[str, Callable[[], None]] = {}
        for name in HOTKEY_NAMES:
            key = hotkeys.get(name) if isinstance(hotkeys, dict) else None
            if isinstance(key, str) and normalize_key(key):
                actions.setdefault(normalize_key(key), named[name])
        return actions

    def _from_hotkey(self, name: str, action: Callable[[], None]) -> None:
        """Raccourci fait par le moteur (pause, nation suivante), puis dit à l'interface : en
        plein jeu, le joueur ne voit pas la fenêtre (petit son dans son casque, lot interface)."""
        action()
        self.post("hotkey", name)

    def pad_actions(self) -> dict[str, Callable[[], None]]:
        """Touche -> « jouer ce bouton (ou l'arrêter s'il joue) », pour les pads qui ont une touche.

        Deux boutons sur la même touche : le premier de la liste gagne. Un bouton sur la touche
        pour parler n'est pas branché : l'appli l'appuie elle-même pendant chaque son, le
        bouton s'arrêterait aussitôt lancé.
        """
        ptt = normalize_key(str(self.cfg.get("ptt_key") or ""))
        actions: dict[str, Callable[[], None]] = {}
        for pad in self.cfg.get("pads", []):
            key = pad.get("key") if isinstance(pad, dict) else None
            if not (isinstance(key, str) and normalize_key(key) and isinstance(pad.get("id"), str)):
                continue
            if normalize_key(key) == ptt:
                continue
            actions.setdefault(normalize_key(key), lambda pad_id=pad["id"]: self.press_pad(pad_id))
        return actions

    def key_conflicts(self) -> list[tuple[str, list[str]]]:
        """Touches utilisées plusieurs fois : ``[(touche, [qui, qui…]), …]``, triées par touche.

        « qui » vaut ``"hotkey:<nom>"`` (play, stop…), ``"pad:<id>"``, ``"fire_key"`` ou
        ``"ptt_key"``. Liste vide = aucun doublon. Quand il y a doublon, un seul gagne :
        raccourci fixe avant bouton, puis le premier de la liste. Une touche push-to-talk en
        double est à refuser : l'appli l'enfonce elle-même pendant un son, ce qui
        déclencherait l'autre action.
        """
        users: dict[str, list[str]] = {}

        def note(key: Any, who: str) -> None:
            if isinstance(key, str) and normalize_key(key):
                users.setdefault(normalize_key(key), []).append(who)

        hotkeys = self.cfg["hotkeys"] if isinstance(self.cfg["hotkeys"], dict) else {}
        for name in HOTKEY_NAMES:
            note(hotkeys.get(name), f"hotkey:{name}")
        for pad in self.cfg.get("pads", []):
            if isinstance(pad, dict) and isinstance(pad.get("id"), str):
                note(pad.get("key"), f"pad:{pad['id']}")
        note(self.cfg["fire_key"], "fire_key")
        note(self.cfg["ptt_key"], "ptt_key")
        return sorted((key, who) for key, who in users.items() if len(who) > 1)

    def bind_inputs(self, inputs: InputManager) -> list[str]:
        """Branche tous les raccourcis (fixes, pads, touche de tir) sur ``inputs``.

        À rappeler quand un raccourci ou un pad change. Renvoie les touches en double
        (triées) ; le détail est dans ``key_conflicts()``.
        """
        inputs.configure(self.hotkey_actions(), self.cfg["fire_key"], self.on_fire)
        inputs.set_dynamic(self.pad_actions())
        try:
            # tenue, la touche pour parler (Ctrl sur Discord…) n'empêche pas les raccourcis ;
            # et ce que l'écoute signale (jeu en administrateur) arrive comme un événement
            inputs.talk_key = str(self.cfg.get("ptt_key") or "")
            inputs.notify = self.post
        except AttributeError:  # (écoute de remplacement sans ces attributs)
            pass
        return [key for key, _ in self.key_conflicts()]

    @property
    def gfn_without_api(self) -> bool:
        """Vrai si le joueur joue avec GeForce Now : sa fenêtre a été vue devant, et le jeu n'a
        jamais répondu sur ce PC depuis ``GFN_SILENT`` s. En Auto, la nation ne sera alors
        jamais trouvée toute seule : il faut le dire (« clique sur ton drapeau »)."""
        since = self._api_since
        return bool(self.gfn_seen and not self.api_ever_answered and since is not None
                    and time.monotonic() - since >= GFN_SILENT)

    def set_nation(self, nation: str | None, source: str) -> None:
        if nation in NATIONS and source in CONFIRMED_SOURCES and self.cfg.get("last_nation") != nation:
            self.cfg["last_nation"] = nation  # resservira au prochain lancement, en Auto
        if nation == self.nation:
            self.nation_source = source
            return
        self.nation = nation
        self.nation_source = source
        self.preload(nation)
        self.post("nation", (nation, source))
        self.post("log", f"Nation : {nation_label(nation)} ({source})")

    # ------------------------------------------------------------ préchargement
    def _preload_targets(self) -> list:
        """Sorties ouvertes (faux micro, casque) : chacune a sa fréquence et ses canaux."""
        out = []
        for name in ("cable", "monitor"):
            mixer = getattr(self.audio, name, None)
            rate, channels = getattr(mixer, "samplerate", None), getattr(mixer, "channels", None)
            if isinstance(rate, int) and isinstance(channels, int) and rate > 0 and channels > 0:
                out.append(mixer)
        return out

    def preload(self, nation: str | None) -> threading.Thread | None:
        """Décode à l'avance (fil « wt-prechargement ») les sons du tir et « canon prêt » de
        ``nation`` (ou ceux de secours). Rien si aucune sortie n'est ouverte. Rend le fil."""
        if not self._preload_targets():
            return None
        with self._preload_lock:
            self._preload_want = nation
            if self._preload_thread is not None:  # celui qui tourne prendra la nouvelle nation
                return self._preload_thread
            thread = threading.Thread(target=self._preload_run, name="wt-prechargement",
                                      daemon=True)
            self._preload_thread = thread
        thread.start()
        return thread

    def _preload_run(self) -> None:
        done: object = object()  # aucune nation encore préchargée
        while True:
            with self._preload_lock:
                want = self._preload_want
                if want == done or self._stop.is_set():
                    self._preload_thread = None
                    return
            try:
                self._preload_now(want)
            except Exception:  # le préchargement n'est qu'un bonus
                log.debug("Préchargement des sons", exc_info=True)
            done = want

    def _preload_now(self, nation: str | None) -> None:
        for event in EVENTS:
            for path in self.library.files(nation, event)[:PRELOAD_MAX_FILES]:
                if self._stop.is_set():
                    return
                try:
                    if path.stat().st_size > PRELOAD_MAX_BYTES:
                        continue
                except OSError:
                    continue
                for mixer in self._preload_targets():
                    try:
                        self.library.load(path, mixer.samplerate, mixer.channels)
                    except LibraryError:
                        break  # illisible : il sera signalé quand il sera tiré au sort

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
        self.post("log", "Sons automatiques : repris" if self.cfg["enabled"]
                  else "Sons automatiques : en pause (les boutons marchent)")

    def trigger(self, event: str = "reload", *, force: bool = False, source: str = "",
                shot_time: float | None = None,
                shot_state: tuple[bool, str, bool] | None = None) -> bool:
        """Joue un son de la nation actuelle pour ``event``. Renvoie True si joué.

        Un rechargement accepté (hors ``force``) lance aussi le compte « canon prêt »,
        à partir de ``shot_time`` (l'heure du tir) si elle est donnée. Un vrai tir refusé
        (pause, pas en bataille) est noté dans ``last_refusal``, avec la raison vue au moment
        du clic (``shot_state``) : quand le joueur regarde l'appli, le jeu n'est plus devant.
        """
        cfg = self.cfg
        with self._play_lock:
            now = self.clock()
            if not force:
                if not cfg["enabled"] or not self.in_battle:
                    if source in REAL_SHOTS:
                        self._refused(shot_state)
                    return False
                if now - self._last_play < self.cooldown():
                    return False
                if event == "reload":  # un vrai tir : le compte « canon prêt » repart de zéro
                    self._schedule_ready(shot_time if shot_time is not None else now)
                if cfg["one_at_a_time"] and self.audio.busy:
                    if self._playing[0] != "ready" or now >= self._playing[1]:
                        return False
                    self.audio.stop_sounds(preview=False)  # le tir coupe « canon prêt »
                    self._playing = ("", 0.0)
                if random.random() > float(cfg["chance"]):
                    self._last_play = now
                    return False
            try:
                self._wait_audio_ready()
                path, duration = self._play_pick(event)
                if path is None and not force:
                    self.post("log", self._no_sound_text(event))
                    self.post("no_sound", {"event": event, "nation": self.nation})
                    self._last_play = now
                    return False
                if path is None:
                    duration = self.audio.play_file(None)  # bip de test
            except Exception as exc:
                self.post("log", f"Lecture impossible : {exc}")
                return False
            self._last_play = now
            if not self._started(duration, always=force):
                return False
            self._played(path, event, duration, source, self.nation)
            return True

    def _no_sound_text(self, event: str) -> str:
        what = event_label(event).split(" (")[0]
        if not self.nation:
            return ("Tir sans son : l'appli ne connaît pas encore ta nation, et tu n'as pas de "
                    f"son « {what} » pour toutes les nations. Choisis ton drapeau.")
        return f"Tir sans son : rien dans « {nation_label(self.nation)} · {what} »."

    def cooldown(self) -> float:
        """Délai minimum entre deux sons de tir (réglage « cooldown »).

        Avec « canon prêt », jamais plus long que le rechargement réglé (moins
        ``READY_MARGIN``, au moins ``READY_MIN_COOLDOWN``) : sinon, pour un char qui recharge
        plus vite que ce délai, un vrai tir sur deux serait muet et sans « canon prêt ».
        """
        try:
            cooldown = max(0.0, float(self.cfg["cooldown"]))
        except (TypeError, ValueError):
            cooldown = 0.0
        if self.cfg.get("ready_enabled"):
            try:
                reload_time = float(self.cfg.get("ready_delay", 6.0))
            except (TypeError, ValueError):
                reload_time = 6.0
            cooldown = min(cooldown, max(READY_MIN_COOLDOWN, reload_time - READY_MARGIN))
        return cooldown

    def _refused(self, shot_state: tuple[bool, str, bool] | None) -> None:
        """Un vrai tir n'a pas fait de son : on le note, et on le dit au plus toutes les 20 s.

        Un clic dans l'appli elle-même n'est jamais un tir : il ne remplace pas ce qui s'est
        passé dans le jeu (le joueur revient justement dans l'appli pour le lire).
        """
        if shot_state is not None and len(shot_state) > 2 and shot_state[2]:
            return
        if not self.cfg["enabled"]:
            key = self.cfg["hotkeys"].get("toggle") if isinstance(self.cfg["hotkeys"], dict) else ""
            key = key.strip().lower() if isinstance(key, str) else ""
            why = "tu avais mis les sons automatiques en pause"
            if re.fullmatch(r"f\d{1,2}", key):
                why += f" (appuie sur {key.upper()} pour les remettre)"
        else:
            reason = self.battle_reason
            if shot_state is not None and not shot_state[0]:  # ce qui était vrai au clic
                reason = shot_state[1]
            why = REFUSAL_WHY.get(reason, "l'appli ne te croyait pas en bataille")
        self.last_refusal = Refusal(time.time(), why)
        now = self.clock()
        if now - self._refusal_said >= REFUSAL_LOG_EVERY:
            self._refusal_said = now
            self.post("log", f"Tir entendu, mais pas de son : {why}.")

    def _wait_audio_ready(self) -> None:
        """Une relance du son rouvre les sorties en ce moment : le son attend qu'elles soient
        rouvertes (au plus ``RESTART_WAIT``), au lieu de partir dans le vide."""
        if not self._audio_ready.is_set():
            self._audio_ready.wait(RESTART_WAIT)

    def _restarting(self) -> bool:
        """Une relance du son est en train de fermer et rouvrir les sorties."""
        return (not self._audio_ready.is_set()
                or getattr(self.audio, "_starting", False) is True)

    def _started(self, duration: float, always: bool = False) -> bool:
        """Faux si aucune sortie n'a pris le son (dit une seule fois, pas à chaque tir)."""
        if duration > 0:
            self._no_output_said = False
            return True
        if self._restarting():  # pas une panne : le son se relançait à ce moment-là
            self.post("log", NO_OUTPUT_RESTARTING)
            return False
        if always or not self._no_output_said:
            self._no_output_said = True
            self.post("log", NO_OUTPUT)
        return False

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
        """Après une lecture : push-to-talk, compteurs, dernier son, message à l'interface.

        Le son met encore ``output_latency()`` à sortir du faux micro : la touche push-to-talk
        est tenue jusque-là (+ 0,15 s). Si un son plus long joue encore, elle est tenue jusqu'à
        la fin de celui-là, pas relâchée à la fin du plus court.
        """
        now = self.clock()
        end = now + self.output_latency() + max(0.0, duration)
        if self._playing[1] > end:  # un son plus long joue encore : c'est lui qui finit
            end = self._playing[1]
        else:
            self._playing = (event, end)
        if self.cfg["ptt_key"] and duration > 0:
            # ``end`` est la fin de tout ce qui joue : un son long que le moteur vient de couper
            # (« un son à la fois », le tir qui coupe « canon prêt ») ne tient plus la touche
            self.ptt.hold(self.cfg["ptt_key"], end - now + 0.15, replace=True)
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
            shot, state = self._shot_time, self._shot_state
            if fire:
                self._pending_fire = None
        if fire:
            self.trigger("reload", source="touche de tir", shot_time=shot, shot_state=state)
        with self._timer_lock:
            due = self._ready_at is not None and now >= self._ready_at
        if due:
            with self._play_lock:
                self._play_ready(now)
        self._release_ptt_if_cut(now)

    def output_latency(self) -> float:
        """Temps (s) que met un son à sortir du faux micro une fois donné au flux (0 si inconnu)."""
        stream = getattr(getattr(self.audio, "cable", None), "stream", None)
        latency = getattr(stream, "latency", 0.0)
        if isinstance(latency, (tuple, list)):  # flux entrée + sortie : (entrée, sortie)
            latency = latency[-1] if latency else 0.0
        if isinstance(latency, bool) or not isinstance(latency, (int, float)):
            return 0.0
        return min(1.0, max(0.0, float(latency)))

    def _release_ptt_if_cut(self, now: float) -> None:
        """Filet de sécurité : un son coupé avant la fin (par n'importe qui) relâche la touche."""
        early = PTT_EARLY + self.output_latency()  # la fin du son est encore dans le flux
        if self._playing[1] - now <= early or not getattr(self.ptt, "held", False):
            return
        with self._play_lock:
            if self._playing[1] - now > early and not self.audio.busy:
                self.ptt.release()
                self._playing = ("", 0.0)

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
        if not self._started(duration):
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

    def pad_playing(self, pad_id: Any) -> bool:
        """Le son de ce bouton joue encore (dans le faux micro ou le casque)."""
        end = self._pads_on.get(pad_id) if isinstance(pad_id, str) else None
        if end is None:
            return False
        if self.clock() >= end or not self.audio.busy:
            self._pads_on.pop(pad_id, None)
            return False
        return True

    def press_pad(self, pad_id: str) -> str:
        """Touche (ou clic) d'un bouton : le joue, ou l'ARRÊTE s'il joue encore (comme la
        plupart des soundboards). Rend ``"played"``, ``"stopped"`` ou ``""``
        (rien n'est parti : la raison est au journal). ``play_pad`` n'envoie jamais
        d'exception ; dans le fil des touches, ``InputManager._dispatch`` les attrape de toute façon.

        Avec « un son à la fois », arrêter coupe les sons du faux micro et du casque (il n'y a
        que celui-là ; pas l'écoute d'un son dans l'éditeur) et relâche la touche pour parler.
        Sans, seul le son de ce bouton s'arrête : une musique lancée par un autre bouton, ou un
        son de tir, continue (et la touche pour parler reste tenue pour eux). L'événement
        ``pad_stopped`` dit lequel : ``{"pad", "label", "all"}`` (``all`` : tout a été coupé).
        """
        with self._play_lock:
            if self.pad_playing(pad_id):
                pad = self.cfg.pad(pad_id) or {}
                alone = self._stop_pad_alone(pad_id)
                if not alone:
                    self.stop_sounds(preview=False)
                self.post("pad_stopped", {"pad": pad_id, "label": pad.get("label") or "sans nom",
                                          "all": not alone})
                return "stopped"
            return "played" if self.play_pad(pad_id) else ""

    def _stop_pad_alone(self, pad_id: str) -> bool:
        """Sans « un son à la fois » : coupe le son de ce bouton seul. Faux si ce n'est pas
        possible (réglage coché, moteur audio qui ne sait pas) : il faut alors tout couper."""
        stop_tag = getattr(self.audio, "stop_tag", None)
        if self.cfg["one_at_a_time"] or not callable(stop_tag):
            return False
        try:
            stop_tag(pad_id)
        except Exception:  # noqa: BLE001 - au pire, on coupe tout comme avant
            log.debug("Arrêt d'un seul bouton impossible", exc_info=True)
            return False
        self._pads_on.pop(pad_id, None)
        if not self.audio.busy:  # plus rien ne joue : la touche pour parler est relâchée
            self.ptt.release()
            self._playing = ("", 0.0)
        return True

    def _pad_missing(self, pad: dict, label: str, path: Path | None) -> None:
        """Bouton sans son : dit au journal, et à l'interface (événement ``pad_missing``) pour
        qu'elle le montre et fasse un petit son dans le casque. Pas plus d'une fois toutes les
        ``PAD_MISSING_EVERY`` s pour un même bouton (le joueur martèle sa touche en jeu)."""
        if path is None:
            self.post("log", f"Le bouton « {label} » n'a pas encore de son.")
        else:
            self.post("log", f"Le son du bouton « {label} » est introuvable ({path.name}).")
        now = self.clock()
        pad_id = str(pad.get("id") or "")
        if now - self._pad_missing_said.get(pad_id, float("-inf")) < PAD_MISSING_EVERY:
            return
        self._pad_missing_said[pad_id] = now
        self.post("pad_missing", {"pad": pad_id, "label": label,
                                  "file": path.name if path is not None else ""})

    def play_pad(self, pad_id: str) -> bool:
        """Joue le son d'un bouton de soundboard (toujours, même s'il joue déjà : voir
        ``press_pad`` pour le rappui qui arrête). Ne plante jamais ; True si joué."""
        try:
            pad = self.cfg.pad(pad_id)
            if pad is None:
                return False
            label = pad.get("label") or "sans nom"
            path = self.pad_path(pad)
            if path is None or not path.is_file():
                self._pad_missing(pad, label, path)
                return False
            with self._play_lock:
                if self.cfg["one_at_a_time"]:
                    self.audio.stop_sounds(preview=False)
                    self._playing = ("", 0.0)
                    self._pads_on.clear()
                self._wait_audio_ready()
                try:
                    duration = self.audio.play_file(path, volume=pad.get("volume", 1.0),
                                                    tag=pad["id"])
                finally:
                    self._report_problems()
                if duration <= 0 and self._restarting():
                    self.post("log", PAD_RESTARTING.format(label=label))
                    return False
                if duration <= 0:
                    self._no_output_said = True
                    self.post("log", f"Bouton « {label} » : le son n'est pas parti "
                                     "(ni faux micro ni casque).")
                    return False
                self._no_output_said = False
                self._played(path, "pad", duration, "bouton", None, pad=pad["id"], label=label)
                self._pads_on[pad["id"]] = self.clock() + self.output_latency() + duration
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
        next_grab = 0.0
        next_scan = 0.0
        next_outputs = 0.0
        next_size = 0.0
        grab_error = ""
        scan_error = ""
        frame = 0
        last_mode = None
        while not self._stop.is_set():
            t0 = time.monotonic()
            try:
                if self._templates_dirty:
                    self._load_templates()
                # (écran changé dans les réglages : recréé juste en dessous, sans parler de taille)
                if (grabber is not None and monitor_idx == self.cfg["monitor_index"]
                        and t0 >= next_size):
                    next_size = t0 + OUTPUT_CHECK
                    if self._screen_size_changed(grabber):
                        try:
                            grabber.close()  # recréé juste en dessous, à la nouvelle taille
                        finally:
                            grabber = None
                if (grabber is None or monitor_idx != self.cfg["monitor_index"]) and t0 >= next_grab:
                    if grabber is not None:
                        grabber.close()
                        grabber = None
                    try:
                        grabber = screen.ScreenGrabber(int(self.cfg["monitor_index"]))
                        monitor_idx = self.cfg["monitor_index"]
                        grab_error = ""
                        next_size = t0 + OUTPUT_CHECK
                        self._say_missing_screen(grabber)
                        size = getattr(grabber, "size", None)
                        if size:  # (aller-retour vers cette taille : pas redit)
                            self._sizes_said.add(tuple(size))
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
                if mode != last_mode:
                    if mode in ("auto", "api") and last_mode is not None:
                        self._api_wake.set()  # repassé en Auto : on redemande au jeu tout de suite
                    last_mode = mode
                if mode == "manual":
                    self.set_nation(self.cfg["manual_nation"], "manuel")
                # L'API est interrogée quel que soit le mode (fil « wt-api ») : elle sert aussi
                # à savoir si on est en bataille. Elle ne choisit la nation qu'en Auto.
                status = self.api_status
                if mode in ("auto", "api") and status.get("nation") and status.get("army") != AIR:
                    self.set_nation(status["nation"], API_SOURCE)

                gate = None
                if grabber is not None and t0 >= next_scan:
                    try:
                        gate = self._scan(grabber, frame, mode)
                        scan_error = ""
                    except Exception as exc:  # la détection à l'écran ne doit rien bloquer d'autre
                        next_scan = t0 + SCAN_RETRY
                        if str(exc) != scan_error:  # on ne répète pas le même message
                            scan_error = str(exc)
                            log.exception("Erreur de détection à l'écran")
                            self.post("log", "La détection à l'écran ne marche pas. "
                                             "Le son du tir continue de marcher.")
                self._update_battle(gate)
                frame += 1
            except Exception:  # on ne laisse jamais mourir le thread
                log.exception("Erreur moteur")
                self.post("log", INTERNAL_ERROR)
                self._stop.wait(1)
            try:  # sons du tir et « canon prêt » : quoi qu'il soit arrivé au-dessus
                if t0 >= next_outputs:
                    next_outputs = t0 + OUTPUT_CHECK
                    self.check_outputs()
                    self.check_devices()
                self.recover_tick()  # relance automatique du son (dans un fil à part)
                poll_live = getattr(self.audio, "poll_live", None)
                if poll_live is not None:  # effet radio / musique coupés par le rappel audio
                    poll_live()
                self.poll_timers()
            except Exception:
                log.exception("Erreur moteur (minuteries)")
                self.post("log", INTERNAL_ERROR)
            fps = max(1.0, float(self.cfg["scan_fps"]))
            self._stop.wait(max(0.0, 1.0 / fps - (time.monotonic() - t0)))
        if grabber is not None:
            try:
                grabber.close()
            except Exception:  # pragma: no cover
                pass

    def _screen_size_changed(self, grabber: screen.ScreenGrabber) -> bool:
        """Le jeu a changé la taille de l'écran (plein écran à une autre résolution que le
        bureau) : la photo garde l'ancienne taille, il faut un nouveau grabber. Les modèles
        d'image sont remis à l'échelle tout seuls (``LoadedTemplate.for_size``). Dit une fois
        par nouvelle taille ; rien si la taille ne se lit pas.

        Aussi vrai quand l'écran choisi, introuvable au départ, est rebranché : le grabber
        regardait l'écran principal à sa place.
        """
        if self._screen_is_back(grabber):
            return True
        try:
            now = screen.current_size(int(self.cfg["monitor_index"]))
            old = tuple(grabber.size)
        except Exception:  # noqa: BLE001 - écran en plein changement, faux grabber
            return False
        if not now or tuple(now) == old:
            return False
        if tuple(now) not in self._sizes_said:
            self._sizes_said.add(tuple(now))
            self.post("log", f"La taille de ton écran a changé ({old[0]}×{old[1]} → "
                             f"{now[0]}×{now[1]}) : la détection s'adapte.")
        return True

    def _screen_is_back(self, grabber: screen.ScreenGrabber) -> bool:
        """L'écran choisi manquait (le grabber a pris l'écran principal) et il est revenu : il
        faut un nouveau grabber. Le journal le dit une fois le nouveau grabber sur cet écran."""
        wanted = getattr(grabber, "requested_index", None)
        used = getattr(grabber, "used_index", wanted)
        if not isinstance(wanted, int) or wanted < 1 or used == wanted:
            return False
        try:
            if screen.monitor_count() < wanted:
                return False
        except Exception:  # noqa: BLE001 - écran en plein changement : on verra au tour suivant
            return False
        return True

    def _say_missing_screen(self, grabber: screen.ScreenGrabber) -> None:
        """L'écran choisi dans les réglages n'existe pas (débranché) : le grabber a pris
        l'écran principal. On le dit une fois par écran, et aussi quand il revient."""
        wanted = getattr(grabber, "requested_index", None)
        used = getattr(grabber, "used_index", wanted)
        if not isinstance(wanted, int) or wanted < 1:
            return
        if used == wanted:
            if wanted in self._screens_said:  # il manquait : rebranché
                self._screens_said.discard(wanted)  # s'il repart, on le redira
                self.post("log", f"L'écran n° {wanted} est revenu : je le regarde de nouveau.")
            return
        if wanted not in self._screens_said:
            self._screens_said.add(wanted)
            self.post("log", f"L'écran n° {wanted} est introuvable (débranché ?) : "
                             "je regarde l'écran principal.")

    def _api_loop(self) -> None:
        """Fil « wt-api » : demande au jeu (port 8111) s'il est dans un véhicule, et lequel.

        Sans le jeu sur ce PC (GeForce Now), chaque question attend jusqu'à 0,3 s : c'est pour
        ça qu'elle est posée ici et pas dans la boucle du moteur, qui déclenche le son du tir.
        Après ``API_FAILS_BEFORE_SLOW`` échecs de suite, on ne redemande que toutes les
        ``API_SLOW_EVERY`` s. ``_api_wake`` (passage en Auto, arrêt) fait redemander tout de suite.
        """
        fails = 0
        while not self._stop.is_set():
            if self._api_wake.is_set():
                self._api_wake.clear()
                fails = 0
            try:
                status = self.api.poll()  # lu à chaque fois : un essai peut le remplacer
            except Exception:  # l'API ne doit jamais arrêter ce fil
                log.exception("API du jeu")
                status = None
            if not isinstance(status, dict):
                status = unreachable()
            if self._stop.is_set():
                break
            self.api_status = status
            if status.get("reachable"):
                self.api_ever_answered = True
            fails = 0 if status.get("reachable") else fails + 1
            self._api_wake.wait(API_SLOW_EVERY if fails >= API_FAILS_BEFORE_SLOW else API_EVERY)

    def _update_battle(self, gate: bool | None) -> None:
        """Décide si on est en bataille (les sons ne partent qu'en bataille).

        Avec l'API du jeu, ou la vérification décochée : si Windows dit que le jeu n'est PAS
        la fenêtre active, aucun son automatique ne part (un clic dans Discord, le navigateur
        ou l'appli n'est pas un tir). Hors Windows (impossible à savoir), on ne bloque rien.
        Quand le jeu dit « en avion ou en hélicoptère », aucun son, même case décochée.
        """
        title = gamestate.front_title()
        in_front = gamestate.game_in_front(title)
        self.app_in_front = title == ""
        if gamestate.is_gfn_title(title):
            self.gfn_seen = True
        api = self.api_status
        if self.cfg["battle_detect"] == "off":
            state, reason = True, "vérification désactivée"
            if api.get("reachable") and api.get("in_vehicle") and api.get("army") == AIR:
                state, reason = False, IN_PLANE  # même case décochée : pas de son de char en avion
            elif in_front is False:
                state, reason = False, NOT_IN_FRONT
        elif api.get("reachable"):
            state, reason = bool(api.get("in_vehicle")), "API du jeu"
            if state and api.get("army") == AIR:  # mitrailleuses au clic gauche : pas un tir de char
                state, reason = False, IN_PLANE
            elif state and in_front is False:
                state, reason = False, NOT_IN_FRONT
        elif gate is not None:
            state, reason = gate, "modèle « en bataille »"
        else:
            state, reason = gamestate.mouse_battle_state(title)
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
        boxes = [screen.search_box(t.spec["region"], size) for t in active]
        grab_parts = getattr(grabber, "grab_parts", None)
        if callable(grab_parts):  # une seule photo, mais seules les zones sont copiées
            parts = grab_parts(boxes)
        else:  # ancienne façon (faux grabbers des essais) : la zone qui les englobe, découpée
            union = screen.union_box(boxes)
            image = grabber.grab(union)
            ux, uy = union[0], union[1]
            parts = [image[y - uy:y - uy + h, x - ux:x - ux + w] for x, y, w, h in boxes]

        for t, part in zip(active, parts):
            t.score = screen.match_score(part, t.for_size(size))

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
