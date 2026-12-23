"""Fenêtre « Enregistrer ma voix » : choisir le micro, voir qu'il marche, enregistrer.

Le socle l'ouvre par ``app.open_recorder(...)``, qui appelle ``open_recorder`` d'ici.

Dès l'ouverture, le micro est écouté pour le vumètre (rien n'est gardé). Un clic sur le gros
bouton rond lance l'enregistrement (après un compte à rebours si la case est cochée), un second
clic l'arrête ; il s'arrête tout seul au bout de 15 secondes. Le silence du début et de la fin
est enlevé, puis l'éditeur de son s'ouvre : c'est lui qui range le son.

Le micro (``recorder.MicRecorder``) n'est jamais touché depuis le fil de l'interface : ouvrir ou
fermer un micro peut bloquer plusieurs secondes. Tout passe par ``app.run_bg``.
"""

from __future__ import annotations

import logging
import math
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import ttk
from typing import Any, Callable

import numpy as np

from wt_soundboard import clips
from wt_soundboard.nations import COMMON, NATIONS, PADS
from wt_soundboard.recorder import MicRecorder
from wt_soundboard.ui import draw, flags, theme, widgets
from wt_soundboard.ui.dialogs.editor import FitBody
from wt_soundboard.ui.theme import px
from wt_soundboard.ui.widgets import Dialog

log = logging.getLogger(__name__)

MAX_SECONDS = 15.0  # durée maximum d'un enregistrement
COUNTDOWN = 3  # secondes du compte à rebours
MONITOR_SECONDS = 120.0  # l'écoute pour le vumètre repart à zéro toutes les 2 minutes
TICK_MS = 80
MIN_SECONDS = 0.2  # en dessous : rien d'utilisable
SILENT_DB = -60.0  # crête en dessous : le micro n'a rien entendu
TRIM_PAD_MS = 80  # marge gardée autour de la voix (l'éditeur permet de couper plus près)
QUIET_AFTER = 4.0  # secondes sans rien entendre avant de proposer de vérifier le micro
SCREEN_MARGIN = 90  # barre de titre de la fenêtre + barre des tâches de Windows (comme l'éditeur)
BUTTON_SIZE = 96  # le gros bouton rond
COMPACT_BUTTON_SIZE = 64  # le même sur un petit écran
AUTO = "Automatique"
DEFAULT_NAME = "Ma voix"

INTRO = ("Dis ta réplique, puis arrête. Juste après, tu pourras l'écouter, couper le début et "
         "la fin, et lui donner un nom.")
NO_MIC = ("Je ne trouve aucun micro sur ce PC. Branche un micro (ou un casque avec micro), puis "
          "ferme l'appli et relance-la.")
MUTED = ("Je n'ai rien entendu. Ton micro est peut-être coupé (regarde le bouton du casque), ou "
         "ce n'est pas le bon : essaie-en un autre dans la liste. Vérifie aussi que Windows "
         "laisse les applis utiliser le micro (Paramètres, Confidentialité et sécurité, "
         "Microphone).")
TOO_SHORT = "C'était trop court : je n'ai rien pu garder. Recommence et parle un peu plus longtemps."
QUIET_HINT = "Rien ne bouge ? Ton micro est peut-être coupé."
TRY_HINT = "Parle pour essayer : la barre doit bouger."
MIC_TROUBLE = "Le micro a eu un problème. Ferme cette fenêtre et recommence."

# mots qui trahissent une entrée qui n'est pas un vrai micro (comme dans audio.py)
_NOT_A_MIC = ("mapper", "mappeur", "principal", "primary", "stereo mix", "mixage st",
              "what u hear", "loopback")
_API_ORDER = ("MME", "Windows DirectSound", "Windows WASAPI")  # du plus tolérant au plus strict

_open: list["RecorderDialog"] = []  # fenêtres ouvertes (pour ``close_all``)


# ---------------------------------------------------------------- calcul (aucun tkinter ici)
def scan_mics(preferred: str = "") -> dict[str, Any]:
    """Cherche les vrais micros du PC. À appeler hors du fil de l'interface.

    Rend ``{"mics": [(nom, numéro)], "auto": numéro ou None, "auto_name": nom}``. Chaque micro
    n'apparaît qu'une fois (Windows le montre sous plusieurs formes). ``preferred`` : le micro
    choisi dans Réglages (``mic_device``), pris pour « Automatique » s'il existe encore.
    Ne lève jamais : sans carte son, la liste est vide.
    """
    from wt_soundboard import audio

    empty: dict[str, Any] = {"mics": [], "auto": None, "auto_name": ""}
    if audio.sd is None:
        return empty
    try:
        devices = audio.describe_devices()
    except Exception:  # noqa: BLE001 - PortAudio lève des erreurs variées
        log.exception("Liste des micros impossible")
        return empty
    groups: dict[str, list[dict]] = {}
    for dev in devices:
        name = str(dev.get("name", ""))
        low = name.lower()
        if dev.get("in", 0) <= 0 or audio.is_virtual_cable(name) or any(w in low for w in _NOT_A_MIC):
            continue
        groups.setdefault(low.strip()[:31], []).append(dev)  # MME coupe les noms à 31 caractères
    mics: list[tuple[str, int]] = []
    for same in groups.values():
        same.sort(key=lambda d: _API_ORDER.index(d["api"]) if d["api"] in _API_ORDER else 99)
        label = max((str(d["name"]).strip() for d in same), key=len)
        mics.append((label, int(same[0]["index"])))
    if not mics:
        return empty
    auto: int | None = None
    if preferred:
        try:
            auto = audio.find_device(preferred, "input")
        except Exception:  # noqa: BLE001 - micro des réglages débranché : on prend l'automatique
            auto = None
    if auto is None:
        try:
            auto = audio.auto_mic(devices)
        except Exception:  # noqa: BLE001
            auto = None
    if auto is None:
        auto = mics[0][1]
    auto_name = next((label for label, index in mics if index == auto), "")
    if not auto_name:
        try:
            raw = str(devices[auto]["name"]).strip()
            auto_name = next((label for label, _ in mics if label.lower()[:31] == raw.lower()[:31]), raw)
        except (IndexError, KeyError, TypeError):
            auto_name = ""
    return {"mics": mics, "auto": auto, "auto_name": auto_name}


def prepare_clip(x: Any, sr: int, skip: float = 0.0) -> tuple[np.ndarray, int, str]:
    """Met en forme ce que le micro a rendu : ``(clip, fréquence, problème)``.

    Enlève les ``skip`` premières secondes (le compte à rebours), coupe à 15 secondes, puis rogne
    le silence du début et de la fin. ``problème`` est une phrase à montrer, vide si tout va bien.
    """
    try:
        data = np.asarray(x, dtype=np.float32).reshape(-1)
        rate = int(sr)
    except (TypeError, ValueError):
        return np.zeros(0, np.float32), 0, TOO_SHORT
    if rate <= 0:
        return np.zeros(0, np.float32), 0, TOO_SHORT
    data = data[max(0, int(round(skip * rate))):][:int(MAX_SECONDS * rate)]
    if len(data) < MIN_SECONDS * rate:
        return data, rate, TOO_SHORT
    if clips.peak_level_db(data) <= SILENT_DB:
        return data, rate, MUTED
    first, last = clips.auto_trim(data, rate, pad_ms=TRIM_PAD_MS)
    if last - first >= MIN_SECONDS * rate:
        data = data[first:last]
    return np.ascontiguousarray(data), rate, ""


def next_name(library: Any, nation: str | None, event: str) -> str:
    """« Ma voix », puis « Ma voix 2 », « Ma voix 3 »… selon ce qui existe déjà
    (nation pas encore choisie : « Ma voix », l'éditeur évite lui-même un nom déjà pris)."""
    if nation is None:
        return DEFAULT_NAME
    try:
        taken = {entry.name.lower() for entry in library.entries(nation, event if nation != PADS else None)}
    except Exception:  # noqa: BLE001 - un nom par défaut ne vaut pas une erreur
        return DEFAULT_NAME
    if DEFAULT_NAME.lower() not in taken:
        return DEFAULT_NAME
    number = 2
    while f"{DEFAULT_NAME} {number}".lower() in taken:
        number += 1
    return f"{DEFAULT_NAME} {number}"


NATION_LATER = "nation à choisir dans l'éditeur"


def place_text(nation: str | None, event: str) -> str:
    """« France · Rechargement » : où le son sera proposé au rangement (nation pas encore
    sûre : « Rechargement · nation à choisir dans l'éditeur »)."""
    if nation == PADS:
        return "Boutons"
    if nation is None:
        return f"{widgets.EVENT_LABELS.get(event, event)} · {NATION_LATER}"
    name = "Toutes les nations" if nation == COMMON else NATIONS.get(nation, nation)
    return f"{name} · {widgets.EVENT_LABELS.get(event, event)}"


def _sure_nation(app: Any) -> str | None:
    """La nation SÛRE de l'appli (``app.known_nation``), sinon None."""
    try:
        known = getattr(app, "known_nation", None)
        nation = known() if callable(known) else app.current_nation()
    except Exception:  # noqa: BLE001 - au pire, le joueur la choisit dans l'éditeur
        log.debug("Nation en cours inconnue", exc_info=True)
        return None
    return nation if nation in NATIONS else None


# ---------------------------------------------------------------- le gros bouton rond
class RoundButton(tk.Canvas):
    """Gros bouton rond dessiné : rond rouge (enregistrer), carré (arrêter), chiffre, attente
    (trois points), éteint (rond vide grisé : pas de micro).

    ``invoke()`` fait comme un clic. ``set(mode, digit="")`` : record | stop | count | wait | off.
    """

    def __init__(self, parent: tk.Misc, command: Callable[[], None], size: int = BUTTON_SIZE):
        self._size = px(size)
        super().__init__(parent, width=self._size, height=self._size, highlightthickness=0,
                         borderwidth=0, background=theme.colors["bg"], cursor="hand2", takefocus=1)
        self.command = command
        self.mode = "wait"
        self.digit = ""
        self._hover = False
        self._photo: tk.PhotoImage | None = None
        self._drawn: tuple | None = None
        self.bind("<Button-1>", lambda _e: self.invoke(), add="+")
        self.bind("<space>", lambda _e: self.invoke(), add="+")
        self.bind("<Enter>", lambda _e: self._set_hover(True), add="+")
        self.bind("<Leave>", lambda _e: self._set_hover(False), add="+")
        self.bind("<FocusIn>", lambda _e: self._draw(), add="+")
        self.bind("<FocusOut>", lambda _e: self._draw(), add="+")
        self.bind("<<ThemeChanged>>", lambda _e: self._draw(force=True), add="+")
        # l'image est rendue à la destruction, dans le fil principal (pas par le ramasse-miettes)
        self.bind("<Destroy>", lambda e: self._forget_photo() if e.widget is self else None,
                  add="+")
        self._draw()

    def _forget_photo(self) -> None:
        self._photo = None

    def resize(self, size: int) -> None:
        """Change la taille du bouton (``size`` avant mise à l'échelle, comme à la création)."""
        self._size = px(size)
        self.configure(width=self._size, height=self._size)
        self._draw(force=True)

    @property
    def enabled(self) -> bool:
        return self.mode in ("record", "stop", "count")

    def invoke(self) -> None:
        if self.enabled:
            self.command()

    def set(self, mode: str, digit: str = "") -> None:
        if (mode, digit) != (self.mode, self.digit):
            self.mode, self.digit = mode, digit
            self.configure(cursor="hand2" if self.enabled else "")
            self._draw()

    def _set_hover(self, on: bool) -> None:
        if on != self._hover:
            self._hover = on
            self._draw()

    def _draw(self, force: bool = False) -> None:
        try:
            focused = self.focus_get() is self
        except (tk.TclError, KeyError):
            focused = False
        key = (self.mode, self.digit, self._hover and self.enabled, focused, theme.name)
        if key == self._drawn and not force:
            return
        self._drawn = key
        c = theme.colors
        self.configure(background=c["bg"])
        self.delete("all")
        self._photo = flags.to_photo(self._picture(self._hover and self.enabled, focused), self)
        middle = self._size // 2
        self.create_image(middle, middle, image=self._photo)
        if self.mode == "count" and self.digit:
            self.create_text(middle, middle, text=self.digit, fill=c["fg"], font=theme.font("title"))

    def _picture(self, hover: bool, focused: bool) -> np.ndarray:
        """Le bouton en image (dessiné 4 fois plus grand puis réduit : bords lisses)."""
        def bgr(color: str) -> tuple[int, int, int]:
            h = color.lstrip("#")
            return int(h[4:6], 16), int(h[2:4], 16), int(h[0:2], 16)

        c = theme.colors
        ss = 4
        big = self._size * ss
        img = np.empty((big, big, 3), np.uint8)
        img[:] = bgr(c["bg"])
        mid = big // 2
        outer = mid - 2 * ss
        ring = c["accent"] if focused else c["fg"] if hover else c["muted"]
        if self.mode in ("wait", "off"):
            ring = c["border"]
        draw.disc(img, (mid, mid), outer, bgr(ring))
        draw.disc(img, (mid, mid), outer - max(ss, int(0.035 * big)), bgr(c["field"]))
        red = bgr(c["error"])
        if self.mode == "record":
            draw.disc(img, (mid, mid), int(big * (0.33 if hover else 0.31)), red)
        elif self.mode == "stop":
            half = int(big * (0.19 if hover else 0.175))
            draw.box(img, (mid - half, mid - half), (mid + half, mid + half), red)
        elif self.mode == "wait":  # trois points : « un instant »
            step = int(big * 0.15)
            for i in (-1, 0, 1):
                draw.disc(img, (mid + i * step, mid), int(big * 0.035), bgr(c["faint"]))
        return draw.shrink(img, ss)


# ---------------------------------------------------------------- la fenêtre
class RecorderDialog(Dialog):
    """« Enregistrer ma voix ». ``state`` : search | nomic | idle | prepare | count | rec | finish."""

    def __init__(self, app: Any, *, nation: str | None = None, event: str = "reload",
                 on_saved: Callable[[Path], None] | None = None):
        super().__init__(app, "Enregistrer ma voix", modal=True)
        self.app = app
        self.on_saved = on_saved
        # nation pas encore sûre (Auto, rien vu dans le jeu) : None, l'éditeur la fera choisir ;
        # jamais une nation au hasard (``current_nation`` rend « usa » quand rien n'est sûr)
        self.nation: str | None = (nation if nation in NATIONS or nation in (COMMON, PADS)
                                   else _sure_nation(app))
        self.event = event if event in widgets.EVENT_LABELS else "reload"
        self.state = "search"
        self.mics: list[tuple[str, int]] = []
        self.editor: Any = None  # l'éditeur ouvert après l'enregistrement (pour les essais)
        self._auto: int | None = None
        self._auto_label = AUTO
        self._monitor: Any = None  # MicRecorder qui écoute pour le vumètre
        self._monitor_busy = False
        self._rec: Any = None  # MicRecorder de l'enregistrement
        self._skip = 0.0  # secondes de compte à rebours à enlever au début
        self._count_end = 0.0
        self._quiet_since = time.monotonic()
        self._dead = threading.Event()  # la fenêtre est fermée : plus personne n'ouvre le micro
        self._hw = threading.Lock()  # une seule commande au micro à la fois
        self._flag: Any = None
        self._hint = ""
        self.compact = False  # version basse pour petit écran (voir _fit_screen)
        # le contenu ne défile que si l'écran est vraiment trop petit (voir _fit_screen)
        self.fit = FitBody(self, SCREEN_MARGIN)
        self.content = self.fit.inner
        self._build()
        self._fit_screen()
        self.bind("<Destroy>", self._on_destroy, add="+")
        self.bind("<Return>", lambda _e: self.toggle(), add="+")
        _open.append(self)
        self._set_state("search")
        self._scan()
        self._tick()

    # ------------------------------------------------------------ construction
    def _build(self) -> None:
        app, body = self.app, self.content
        ttk.Frame(body, width=px(450)).pack()  # largeur de la fenêtre
        self.intro_label = widgets.WrapLabel(body, text=INTRO, style="Muted.TLabel",
                                             wraplength=px(450))
        self.intro_label.pack(fill="x")
        place = ttk.Frame(body)
        place.pack(fill="x", pady=(px(8), 0))
        ttk.Label(place, text="Pour :", style="Muted.TLabel").pack(side="left")
        if self.nation is not None and self.nation != PADS:
            self._flag = flags.flag_image(self.nation, px(27), px(18), self)
            ttk.Label(place, image=self._flag).pack(side="left", padx=(px(8), 0))
        ttk.Label(place, text=place_text(self.nation, self.event), style="Strong.TLabel").pack(
            side="left", padx=(px(8), 0))

        self.grid_frame = grid = ttk.Frame(body)
        grid.pack(fill="x", pady=(px(16), 0))
        grid.columnconfigure(1, weight=1)
        ttk.Label(grid, text="Micro").grid(row=0, column=0, sticky="w", padx=(0, px(12)))
        # (pas de variable Tk : la liste garde elle-même son texte)
        self.mic_box = ttk.Combobox(grid, state="readonly", values=[AUTO])
        self.mic_box.set(AUTO)
        self.mic_box.grid(row=0, column=1, sticky="ew")
        self.mic_box.bind("<<ComboboxSelected>>", lambda _e: self._mic_chosen(), add="+")
        ttk.Label(grid, text="Niveau").grid(row=1, column=0, sticky="w", padx=(0, px(12)),
                                            pady=(px(10), 0))
        self.meter = widgets.VuMeter(grid, width=300, height=12)
        self.meter.grid(row=1, column=1, sticky="ew", pady=(px(10), 0))
        self.hint_label = ttk.Label(grid, text="", style="Small.TLabel")
        self.hint_label.grid(row=2, column=1, sticky="w", pady=(px(4), 0))

        self.button = RoundButton(body, self.toggle)
        self.button.pack(pady=(px(14), px(6)))
        self.action_label = ttk.Label(body, text="", style="Subtitle.TLabel")
        self.action_label.pack()
        self.time_label = ttk.Label(body, text="", style="Muted.TLabel")
        self.time_label.pack(pady=(px(2), px(6)))
        # (la barre n'apparaît que pendant l'enregistrement ; sa place est gardée)
        holder = ttk.Frame(body, width=px(300), height=px(8))
        holder.pack()
        holder.pack_propagate(False)
        self.progress = ttk.Progressbar(holder, mode="determinate", maximum=MAX_SECONDS,
                                        length=px(300))

        self.countdown_var = app.var("record_countdown", tk.BooleanVar, default=False)
        self.countdown_box = ttk.Checkbutton(
            body, text="Compte à rebours (3, 2, 1) avant de commencer",
            variable=self.countdown_var)
        self.countdown_box.pack(anchor="w", pady=(px(14), 0))

        # la place du message est réservée : la fenêtre ne change pas de taille quand il arrive
        self.message_holder = holder = ttk.Frame(body, height=px(98))
        holder.pack(fill="x", pady=(px(10), 0))
        holder.pack_propagate(False)
        self.status = widgets.StatusDot(holder, "info", "", wrap=True)
        self._status_shown = False
        self.status_kind, self.status_text = "", ""
        self.cancel_button = self.add_button("Annuler", self.cancel)

    def _fit_screen(self) -> None:
        """Petit écran (portable de 768 px de haut avec l'affichage agrandi) : la fenêtre se
        fait plus basse pour que le bouton « Annuler » reste visible. D'abord moins de marges et
        un rond plus petit, puis, s'il le faut encore, sans la phrase d'explication du haut ;
        en dernier, le contenu défile (la place est mesurée dans la zone de travail de Windows,
        barre des tâches et barre de titre comptées)."""
        fit = self.fit
        try:
            if fit.too_high() <= 0:
                return
            self.compact = True
            self.heading_label.pack_forget()  # le titre reste écrit dans la barre de la fenêtre
            pad = px(14)
            self.outer_body.configure(padding=(pad, pad, pad, px(8)))
            self.buttons.configure(padding=(pad, 0, pad, pad))
            self.grid_frame.pack_configure(pady=(px(8), 0))
            self.button.resize(COMPACT_BUTTON_SIZE)
            self.button.pack_configure(pady=(px(6), px(2)))
            self.time_label.pack_configure(pady=(px(2), px(2)))
            self.countdown_box.pack_configure(pady=(px(6), 0))
            self.message_holder.pack_configure(pady=(px(4), 0))
            if fit.too_high() > 0:
                self.intro_label.pack_forget()
            fit.scroll_if_needed()
        except (tk.TclError, ValueError):
            log.debug("Mesure de l'écran impossible", exc_info=True)

    # ------------------------------------------------------------ affichage
    def set_status(self, kind: str = "", text: str = "") -> None:
        """Message sous les réglages (``kind`` vide : plus de message)."""
        self.status_kind, self.status_text = kind, text
        if not text:
            if self._status_shown:
                self._status_shown = False
                self.status.pack_forget()
            return
        self.status.set(kind, text)
        if not self._status_shown:
            self._status_shown = True
            self.status.pack(fill="x")

    def _set_hint(self, text: str) -> None:
        if text != self._hint:
            self._hint = text
            self.hint_label.configure(text=text)

    def _set_state(self, state: str) -> None:
        self.state = state
        seconds = f"{int(MAX_SECONDS)} secondes au plus"
        mode, action, line = {
            "search": ("wait", "Je cherche ton micro…", ""),
            "nomic": ("off", "Pas de micro", ""),
            "idle": ("record", "Enregistrer", f"Clique sur le rond rouge · {seconds}"),
            "prepare": ("wait", "Je prépare le micro…", ""),
            "count": ("count", "Prépare-toi…", "Clique pour annuler"),
            "rec": ("stop", "Arrêter", ""),
            "finish": ("wait", "Un instant…", ""),
        }[state]
        self.button.set(mode, str(max(1, math.ceil(COUNTDOWN))) if state == "count" else "")
        self.action_label.configure(text=action)
        self.time_label.configure(text=line)
        if state == "rec":
            self.progress.configure(value=0)
            self.progress.pack(fill="x")
        elif self.progress.winfo_manager():
            self.progress.pack_forget()
        free = ["!disabled"] if state == "idle" else ["disabled"]
        self.mic_box.state(free)
        self.countdown_box.state(free)
        if state in ("search", "nomic", "prepare", "finish"):
            self._set_hint("")
            self.meter.set(0.0)
        elif state == "idle":
            self._quiet_since = time.monotonic()
            self._set_hint(TRY_HINT)
        else:
            self._set_hint("Parle !" if state == "rec" else "")

    # ------------------------------------------------------------ fils de travail
    def _bg(self, work: Callable[[], Any], done: Callable[[Any], None] | None = None) -> None:
        """``work`` dans un fil de travail ; ``done`` dans le fil principal, si la fenêtre vit encore."""

        def on_done(result: Any) -> None:
            if not self.closed and done is not None:
                done(result)

        def on_error(exc: BaseException) -> None:
            log.error("Enregistrement de la voix : travail de fond en échec", exc_info=exc)
            if self.closed:
                return
            self._rec = None
            if self.state != "nomic":
                self._set_state("idle")
            self.set_status("error", MIC_TROUBLE)

        self.app.run_bg(work, on_done, on_error)

    def _guarded(self, *steps: Callable[[], Any]) -> Callable[[], Any]:
        """Enchaîne des commandes au micro, une fenêtre à la fois, et plus du tout après la fermeture."""

        def work() -> Any:
            with self._hw:
                result = None
                for step in steps:
                    if self._dead.is_set():
                        return None
                    result = step()
                return result

        return work

    # ------------------------------------------------------------ micros
    def _scan(self) -> None:
        preferred = str(self.app.cfg.get("mic_device", "") or "")
        self._bg(lambda: scan_mics(preferred), self._scanned)

    def _scanned(self, found: dict[str, Any]) -> None:
        self.mics = list(found.get("mics") or [])
        self._auto = found.get("auto")
        if not self.mics:
            self._set_state("nomic")
            self.set_status("error", NO_MIC)
            return
        auto_name = str(found.get("auto_name") or "")
        self._auto_label = self._fit(f"{AUTO} : {auto_name}") if auto_name else AUTO
        names = [name for name, _ in self.mics]
        self.mic_box.configure(values=[self._auto_label, *names])
        saved = str(self.app.cfg.get("record_device", "") or "")
        self.mic_box.set(saved if saved in names else self._auto_label)
        self._set_state("idle")
        self._start_monitor()

    def _fit(self, text: str) -> str:
        """Raccourcit un texte pour qu'il tienne dans la liste des micros (« … » à la fin)."""
        room = px(330)

        def fits(candidate: str) -> bool:
            try:
                return int(self.tk.call("font", "measure", "TkTextFont", candidate)) <= room
            except tk.TclError:
                return len(candidate) <= 44

        if fits(text):
            return text
        cut = len(text)
        while cut > 8 and not fits(text[:cut].rstrip() + "…"):
            cut -= 1
        return text[:cut].rstrip() + "…"

    def device(self) -> int | None:
        """Numéro du micro choisi (``None`` : celui que Windows donne par défaut)."""
        chosen = self.mic_box.get()
        for name, index in self.mics:
            if name == chosen:
                return index
        return self._auto

    def _mic_chosen(self) -> None:
        chosen = self.mic_box.get()
        names = [name for name, _ in self.mics]
        self.app.cfg["record_device"] = chosen if chosen in names else ""
        self.app.schedule_save()
        self.mic_box.selection_clear()
        if self.state == "idle":
            self.set_status()
            self._start_monitor()

    def _new_recorder(self, seconds: float) -> Any:
        return MicRecorder(device=self.device(), max_seconds=seconds)

    def _start_monitor(self, *also_cancel: Any) -> None:
        """(Re)lance l'écoute du micro pour le vumètre ; rien n'est gardé."""
        old = [r for r in (self._monitor, *also_cancel) if r is not None]
        monitor = self._monitor = self._new_recorder(MONITOR_SECONDS)
        self._monitor_busy = True
        self._quiet_since = time.monotonic()

        def done(_result: Any) -> None:
            if monitor is not self._monitor:
                return
            self._monitor_busy = False
            if monitor.error:
                self._monitor = None
                if self.state == "idle":
                    self.set_status("error", monitor.error)
                    self._set_hint("")

        self._bg(self._guarded(*(r.cancel for r in old), monitor.start), done)

    # ------------------------------------------------------------ enregistrer
    def toggle(self) -> None:
        """Le gros bouton (ou Entrée) : enregistrer, annuler le compte à rebours, arrêter."""
        if self.closed:
            return
        if self.state == "idle":
            self._begin()
        elif self.state == "count":
            self._abort()
        elif self.state == "rec":
            self._finish()

    def _begin(self) -> None:
        countdown = bool(self.countdown_var.get())
        old, self._monitor = self._monitor, None
        # avec le compte à rebours, le micro s'ouvre avant : on enlèvera ce début ensuite
        rec = self._rec = self._new_recorder(MAX_SECONDS + (COUNTDOWN + 1.0 if countdown else 0.0))
        self._skip = 0.0
        self.set_status()
        self._set_state("prepare")

        def done(_result: Any) -> None:
            if rec is not self._rec or self.state != "prepare":
                return
            if rec.error or not rec.recording:
                self._rec = None
                self._set_state("idle")
                self.set_status("error", rec.error or MIC_TROUBLE)
                self._set_hint("")
                return
            if countdown:
                self._count_end = time.monotonic() + COUNTDOWN
                self._set_state("count")
            else:
                self._set_state("rec")

        steps = ([old.cancel] if old is not None else []) + [rec.start]
        self._bg(self._guarded(*steps), done)

    def _abort(self, kind: str = "", text: str = "") -> None:
        """Retour à l'attente (compte à rebours annulé, micro perdu) : rien n'est gardé."""
        rec, self._rec = self._rec, None
        self._set_state("idle")
        self.set_status(kind, text)
        self._start_monitor(rec)

    def _finish(self) -> None:
        """Arrête le micro, rogne le silence, puis ouvre l'éditeur (ou dit ce qui ne va pas)."""
        rec = self._rec
        if rec is None or self.state != "rec":
            return
        skip = self._skip
        library, nation, event = self.app.engine.library, self.nation, self.event
        self._set_state("finish")

        def work() -> tuple[np.ndarray, int, str, str, str] | None:
            taken = self._guarded(rec.stop)()
            if taken is None:
                return None
            x, sr = taken
            clip, rate, problem = prepare_clip(x, sr, skip)
            return clip, rate, problem, str(rec.error or ""), next_name(library, nation, event)

        def done(result: tuple[np.ndarray, int, str, str, str] | None) -> None:
            if result is None or rec is not self._rec:
                return
            clip, rate, problem, error, name = result
            if problem:
                # (un micro débranché en route explique mieux le silence que « trop court »)
                self._abort("error" if error else "warn", error or problem)
                return
            self._rec = None
            self._open_editor(clip, rate, name, error)

        self._bg(work, done)

    def _open_editor(self, clip: np.ndarray, rate: int, name: str, warning: str = "") -> None:
        app, nation, event, on_saved = self.app, self.nation, self.event, self.on_saved
        self.close("recorded")
        if warning:  # micro perdu en route : ce qui a été enregistré avant est gardé
            app.toast(warning + " J'ai gardé ce qui était enregistré.", "warn", 7000)
        try:
            self.editor = app.open_editor(clip, rate, name=name, nation=nation, event=event,
                                          on_saved=on_saved)
            if self.editor is not None:
                # ce son n'existe encore nulle part : fermer l'éditeur sans enregistrer demande
                # toujours confirmation, même si rien n'y a été changé
                self.editor.always_confirm = True
        except Exception as exc:  # noqa: BLE001 - toujours une phrase pour le joueur
            log.exception("Ouverture de l'éditeur impossible après l'enregistrement")
            app.toast("Impossible d'ouvrir l'éditeur. " + app.error_text(exc), "error", 7000)

    # ------------------------------------------------------------ boucle d'affichage
    def _tick(self) -> None:
        if self.closed:
            return
        self.after(TICK_MS, self._tick)
        now = time.monotonic()
        if self.state == "idle":
            monitor = self._monitor
            if monitor is None or self._monitor_busy:
                self.meter.set(0.0)
                return
            level = float(monitor.level or 0.0)
            self.meter.set(level)
            if level > 0.01:
                self._quiet_since = now
                self._set_hint(TRY_HINT)
            elif now - self._quiet_since > QUIET_AFTER:
                self._set_hint(QUIET_HINT)
            if not monitor.recording:
                if monitor.error:  # micro débranché pendant l'attente
                    self._monitor = None
                    self.set_status("error", monitor.error)
                    self._set_hint("")
                else:  # deux minutes d'écoute : on repart à zéro pour ne pas remplir la mémoire
                    self._start_monitor()
        elif self.state == "count":
            rec = self._rec
            if rec is None:
                return
            self.meter.set(float(rec.level or 0.0))
            if not rec.recording:
                self._abort("error", rec.error or MIC_TROUBLE)
                return
            left = self._count_end - now
            if left <= 0:
                self._skip = float(rec.elapsed)
                self._set_state("rec")
            else:
                # (jamais plus que le compte de départ : sous Windows, l'horloge avance par pas
                # de 15 ms, et (début + 3) - début peut valoir 3,0000000000001 : « 4 » s'affichait)
                shown = min(math.ceil(COUNTDOWN), math.ceil(left - 1e-6))
                self.button.set("count", str(max(1, shown)))
        elif self.state == "rec":
            rec = self._rec
            if rec is None:
                return
            self.meter.set(float(rec.level or 0.0))
            took = max(0.0, float(rec.elapsed) - self._skip)
            shown = min(took, MAX_SECONDS)
            self.progress.configure(value=shown)
            self.time_label.configure(
                text=f"{widgets.seconds(shown)} sur {int(MAX_SECONDS)} s")
            # ``recording`` repasse à faux tout seul : durée maximum atteinte, ou micro perdu
            if took >= MAX_SECONDS or not rec.recording:
                self._finish()
        else:
            self.meter.set(0.0)  # (le vumètre ne retombe que si on le lui redit)

    # ------------------------------------------------------------ fermer
    def cancel(self) -> None:
        self.close(None)

    def close(self, result: Any = None) -> None:
        if self.closed:
            return
        self._release()
        super().close(result)

    def _release(self) -> None:
        """Rend le micro (dans un fil de travail). Aucun appel tkinter ici."""
        if self._dead.is_set():
            return
        self._dead.set()
        if self in _open:
            _open.remove(self)
        recorders = [r for r in (self._monitor, self._rec) if r is not None]
        self._monitor = self._rec = None
        if not recorders:
            return

        def work() -> None:
            with self._hw:
                for recorder in recorders:
                    try:
                        recorder.cancel()
                    except Exception:  # noqa: BLE001 - on ferme : rien à montrer
                        log.exception("Micro : arrêt impossible à la fermeture")

        try:
            self.app.run_bg(work, None, lambda _exc: None)
        except Exception:  # noqa: BLE001 - l'appli est déjà partie
            threading.Thread(target=work, name="wt-ui-micro", daemon=True).start()

    def _on_destroy(self, event: tk.Event) -> None:
        if event.widget is self and not self.closed:  # l'appli se ferme avec la fenêtre ouverte
            self.closed = True
            self._release()


def close_all() -> None:
    """Ferme les fenêtres d'enregistrement encore ouvertes et rend le micro (fermeture de l'appli)."""
    for dialog in list(_open):
        try:
            dialog.close(None)
        except Exception:  # noqa: BLE001
            log.exception("Fermeture de la fenêtre d'enregistrement impossible")
            dialog._release()  # noqa: SLF001


def open_recorder(app: Any, *, nation: str | None = None, event: str = "reload",
                  on_saved: Callable[[Path], None] | None = None) -> RecorderDialog:
    """Ouvre « Enregistrer ma voix » et rend la fenêtre (non bloquant).

    ``nation`` : clé de nation, "common" ou "pads" (défaut : la nation sûre de l'appli, sinon
    aucune : l'éditeur la fera choisir).
    ``on_saved(chemin)`` : appelé par l'éditeur quand le son est enregistré.
    """
    dialog = RecorderDialog(app, nation=nation, event=event, on_saved=on_saved)
    dialog.show()
    return dialog


__all__ = ["NATION_LATER", "RecorderDialog", "RoundButton", "close_all", "next_name", "open_recorder",
           "place_text", "prepare_clip", "scan_mics"]
