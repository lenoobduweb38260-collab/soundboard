"""Page « Réglages » : Audio, Déclenchement, Raccourcis, Appli, Détection à l'écran (avancé).

Tout est enregistré tout seul. Chaque onglet n'est construit que la première fois qu'on l'ouvre
(le démarrage de l'appli reste rapide). Le sélecteur de zone et l'aperçu d'un modèle d'image sont
dans ``ui/dialogs/region.py`` (chargé seulement quand on s'en sert).
"""

from __future__ import annotations

import logging
import re
import time
import tkinter as tk
from tkinter import ttk
from typing import Any, Callable

from wt_soundboard import audio as audio_mod
from wt_soundboard import engine as engine_mod
from wt_soundboard import updater
from wt_soundboard.config import DEFAULTS
from wt_soundboard.nations import NATIONS, nation_label
from wt_soundboard.ui import widgets
from wt_soundboard.ui.pages.base import Page
from wt_soundboard.ui.pages.help import TAKE_OLD_BUTTON
from wt_soundboard.ui.pages.home import VOICES_TEXT, monitor_reason
from wt_soundboard.ui.theme import px
from wt_soundboard.ui.widgets import WrapLabel, key_label

log = logging.getLogger(__name__)

TABS: dict[str, str] = {
    "audio": "Audio",
    "trigger": "Déclenchement",
    "keys": "Raccourcis",
    "app": "Appli",
    "screen": "Détection à l'écran (avancé)",
}

AUTO = "Automatique"
MISSING = "(introuvable)"
# même ordre de préférence que le moteur audio quand un appareil existe en plusieurs exemplaires
_API_ORDER = ("MME", "Windows DirectSound", "Windows WASAPI")

RELOAD_MODES: dict[str, str] = {
    "fire_key": "Quand je tire (simple, rien à régler)",
    "screen": "Quand l'image de rechargement apparaît à l'écran (il faut un modèle d'image)",
    "both": "Les deux",
}

# raisons données par le moteur -> mots simples
BATTLE_REASONS: dict[str, str] = {
    "API du jeu": "c'est le jeu qui le dit",
    "modèle « en bataille »": "d'après ton modèle d'image",
    engine_mod.NOT_IN_FRONT: "le jeu n'est pas la fenêtre active",
    "souris visible (hangar / menu)": "la souris est visible, comme dans le hangar ou un menu",
    "souris cachée (en bataille)": "la souris est cachée, comme quand tu vises",
    "non vérifié": "elle ne peut pas le vérifier sur ce PC",
    engine_mod.IN_PLANE: "tu es en avion ou en hélicoptère",
}

# « Jouer seulement en bataille » décoché (le moteur garde quand même « le jeu est devant »)
BATTLE_OFF_TEXT = ("Décoché : le son part à chaque tir, même dans le hangar, mais seulement "
                   "quand le jeu est devant (pas dans Discord ni dans ton navigateur).")
# décoché, mais le jeu dit « en avion » : le moteur ne joue pas de son de char
BATTLE_OFF_PLANE_TEXT = "En ce moment : pas de son, tu es en avion ou en hélicoptère."

UI_SCALES: list[tuple[float, str]] = [
    (0.9, "Petite (90 %)"),
    (1.0, "Normale (100 %)"),
    (1.15, "Un peu plus grande (115 %)"),
    (1.25, "Grande (125 %)"),
    (1.5, "Très grande (150 %)"),
]

HOTKEY_ORDER = ("play", "toggle", "stop", "next_nation", "save_capture")
HOTKEY_LAST = ("capture",)

# sous le raccourci « Nation suivante » (engine.cycle_nation passe la nation en choix à la main)
NEXT_NATION_HINT = ("Ta nation est alors choisie à la main : l'appli ne la reconnaît plus toute "
                    "seule. Pour revenir, clique sur « Auto » dans l'Accueil.")

CAPTURE_WAIT = 5  # secondes de « Photo dans 5 s »
CAPTURE_TIMEOUT_MS = 2500  # sans réponse du moteur après ce temps : on dit que ça n'a pas marché
CHECK_TIMEOUT_MS = 30000
RESTART_DELAY_MS = 350  # plusieurs changements d'appareil de suite = une seule relance
RESTART_TIMEOUT_MS = 12000  # la relance ne répond pas : le bouton redevient utilisable


# ---------------------------------------------------------------- appareils audio
def _split_label(label: str) -> tuple[str, str]:
    """« Casque (USB) [MME] » -> (« Casque (USB) », « MME »)."""
    name, sep, api = label.rpartition(" [")
    if sep and api.endswith("]"):
        return name, api[:-1]
    return label, ""


_API_TAG = re.compile(r"\s*\[(?:MME|ASIO|ALSA|JACK[^\]]*|Core Audio|Windows [^\]]*)\]")


def plain(text: str) -> str:
    """Retire d'un message les précisions techniques entre crochets (« [MME] »…)."""
    return _API_TAG.sub("", str(text))


def _cut_from(short: str, long_: str) -> bool:
    """``short`` est-il ``long_`` coupé par Windows (certains noms s'arrêtent à 31 lettres) ?"""
    short, long_ = short.lower(), long_.lower()
    return len(short) >= 30 and len(long_) > len(short) and long_.startswith(short)


def whole_name(name: str, labels: list[str]) -> str:
    """Nom entier d'un appareil pour l'afficher (Windows coupe certains noms à 31 lettres :
    « Speakers (VB-Audio Virtual Cabl »). Cherché parmi les appareils de la liste, avec la même
    règle que ``device_choices`` : seulement s'il n'y a qu'un nom entier possible (sinon on ne
    sait pas lequel, le nom reste tel quel). Le nom rangé dans les réglages ne change pas."""
    longer = {other.lower(): other for other in (_split_label(str(label))[0] for label in labels)
              if _cut_from(name, other)}
    return next(iter(longer.values())) if len(longer) == 1 else name


NOT_FAKE_MIC = " (pas un faux micro)"
STOPPED_TEXT = "Arrêté (débranché ?). Clique sur « Relancer le son »."


def monitor_missing_reason(audio: Any, chosen: str = "") -> str:
    """Pourquoi le casque n'est pas utilisé alors que « M'entendre dans le casque » est allumé.

    ``chosen`` : le casque choisi dans la liste (vide = « Automatique »). La sortie de Windows
    n'explique un casque absent qu'en « Automatique » : c'est alors elle que l'appli prend."""
    missing = audio_mod.MONITOR_MISSING_TEXT
    if missing in list(getattr(audio, "part_problems", None) or ()):
        return missing  # le casque ne s'ouvre pas : c'est la vraie panne, même si Windows…
    if not chosen and getattr(audio, "default_is_cable", False) is True:
        return audio_mod.DEFAULT_IS_CABLE_TEXT
    return "Aucun casque ni haut-parleur trouvé."


def device_choices(labels: list[str], current: str = "", *,
                   hide: Callable[[str], bool] | None = None,
                   first: Callable[[str], bool] | None = None,
                   note: Callable[[str], str] | None = None,
                   loaded: bool = True) -> tuple[list[str], dict[str, str]]:
    """Liste d'appareils à montrer au joueur : ``(textes affichés, {affiché: valeur rangée})``.

    Le moteur audio connaît chaque appareil en plusieurs exemplaires (« Nom [technique] ») : on
    n'en montre qu'un par appareil, sous son nom seul, et on range l'exemplaire que le moteur
    préfère. Un nom coupé à 31 lettres n'est rattaché à un nom entier que s'il n'y en a qu'un
    qui commence pareil ; sinon il est laissé de côté (on ne sait pas de quel appareil il s'agit)
    et on range l'exemplaire qui porte le nom entier.
    ``current`` (valeur déjà rangée) est toujours proposé, même s'il n'est plus branché.
    ``hide(nom)`` : appareils à ne pas proposer. ``first(nom)`` : appareils à mettre en tête.
    ``note(nom)`` : précision ajoutée au nom affiché. ``loaded=False`` : la liste n'est pas
    encore lue, on ne dit donc pas « introuvable ».
    """
    groups: dict[str, tuple[list[str], list[tuple[int, int, str]]]] = {}  # nom exact -> groupe
    for index, label in enumerate(labels):
        name, api = _split_label(str(label))
        if not name.strip() or audio_mod.is_default_alias(name):
            continue  # « Mappeur de sons » : c'est déjà le choix « Automatique »
        rank = _API_ORDER.index(api) if api in _API_ORDER else 99
        names, items = groups.setdefault(name.lower(), ([], []))
        names.append(name)
        items.append((rank, index, str(label)))
    for key in list(groups):
        longer = [other for other in groups if other != key and _cut_from(key, other)]
        if not longer:
            continue
        names, items = groups.pop(key)
        if len(longer) == 1:  # un seul appareil possible : c'est le même
            groups[longer[0]][0].extend(names)
            groups[longer[0]][1].extend(items)
        elif current in [label for _, _, label in items]:
            groups[key] = (names, items)  # déjà choisi : on le garde tel quel
    entries: list[tuple[bool, str, str]] = []  # (pas en tête, nom affiché, valeur rangée)
    for names, items in groups.values():
        stored_labels = [label for _, _, label in items]
        name = max(names, key=len)
        if hide is not None and hide(name) and current not in stored_labels:
            continue
        stored = current if current in stored_labels else min(items)[2]
        late = not (first is not None and first(name))
        if note is not None:
            name += note(name)
        entries.append((late, name, stored))
    entries.sort(key=lambda entry: entry[0])  # tri stable : l'ordre de Windows est gardé
    shown: list[str] = [AUTO]
    mapping: dict[str, str] = {AUTO: ""}
    for _late, name, stored in entries:
        text, n = name, 2
        while text in mapping:
            text, n = f"{name} ({n})", n + 1
        shown.append(text)
        mapping[text] = stored
    if current and current not in mapping.values():
        text = _split_label(current)[0] + (f" {MISSING}" if loaded else "")
        shown.append(text)
        mapping[text] = current
    return shown, mapping


def is_fake_mic(name: str) -> bool:
    """Ce nom d'appareil ressemble-t-il à un faux micro (VB-Cable, Voicemeeter…) ?"""
    try:
        return bool(audio_mod.leads_to_mic(_split_label(str(name))[0]))
    except Exception:  # noqa: BLE001 - nom bizarre : on ne crie pas au loup
        return True


# ---------------------------------------------------------------- petits outils de mise en page
def format_number(value: float, decimals: int = 1) -> str:
    """5.0 -> « 5 », 0.25 -> « 0,25 » (virgule française, pas de zéros inutiles)."""
    text = f"{float(value):.{max(0, decimals)}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text.replace(".", ",") or "0"


def ready_cooldown(ready_delay: float) -> float:
    """« Temps minimum entre deux sons » conseillé avec « Canon prêt » : le rechargement moins
    une petite marge, comme le moteur (qui ne garde jamais plus que ça, pour qu'un vrai tir
    juste après « Canon prêt » ne soit pas muet). La marge absorbe aussi un son parti en retard."""
    margin = float(getattr(engine_mod, "READY_MARGIN", 0.5))
    lowest = float(getattr(engine_mod, "READY_MIN_COOLDOWN", 1.5))
    return round(max(lowest, float(ready_delay) - margin), 2)


def parse_number(text: str) -> float:
    """« 0,25 », « 0.25 », « 5 s » -> nombre. Lève ValueError si ce n'en est pas un."""
    cleaned = str(text).strip().lower().replace(",", ".").replace(" ", "").replace("\u00a0", "")
    for unit in ("secondes", "seconde", "sec", "s", "%"):
        if cleaned.endswith(unit):
            cleaned = cleaned[:-len(unit)]
            break
    value = float(cleaned)
    if value != value or value in (float("inf"), float("-inf")):
        raise ValueError(text)
    return value


def has_focus(widget: tk.Misc) -> bool:
    """Le clavier est dans ``widget`` (ne lève jamais : Tk se trompe quand une liste est ouverte)."""
    try:
        return widget.focus_get() is widget
    except (KeyError, tk.TclError):
        return False


class NumberField(ttk.Frame):
    """Petit champ nombre : « − [ 5,5 ] + s ». Bornes tenues, virgule acceptée.

    ``get()`` lit la valeur rangée, ``put(valeur)`` la range (déjà bornée). Tant que le texte
    tapé n'est pas un nombre, rien n'est rangé ; en quittant le champ il reprend la valeur rangée.
    """

    def __init__(self, parent: tk.Misc, *, get: Callable[[], Any], put: Callable[[Any], None],
                 low: float, high: float, step: float, unit: str = "", decimals: int = 1,
                 integer: bool = False, width: int = 6):
        super().__init__(parent)
        self._get, self._put = get, put
        self._unit = unit
        self.low, self.high, self.step = low, high, step
        self.decimals = 0 if integer else decimals
        self.integer = integer
        self._writing = False
        self.var = tk.StringVar(master=self)
        self.minus = ttk.Button(self, text="−", width=2, command=lambda: self.bump(-1))
        self.minus.pack(side="left")
        self.entry = ttk.Entry(self, textvariable=self.var, width=width, justify="center")
        self.entry.pack(side="left", padx=px(4))
        self.plus = ttk.Button(self, text="+", width=2, command=lambda: self.bump(1))
        self.plus.pack(side="left")
        self.unit_label = ttk.Label(self, text=unit, style="Muted.TLabel", width=len(unit) + 1)
        if unit:
            self.unit_label.pack(side="left", padx=(px(8), 0))
        self.var.trace_add("write", lambda *_: self._typed())
        self.entry.bind("<FocusOut>", lambda _e: self.refresh(force=True), add="+")
        self.entry.bind("<Return>", lambda _e: self.refresh(force=True), add="+")
        self.refresh(force=True)

    def value(self) -> float:
        """Valeur rangée (la borne basse si elle est illisible)."""
        try:
            return float(self._get())
        except (TypeError, ValueError):
            return self.low

    def _clean(self, value: float) -> Any:
        value = max(self.low, min(self.high, value))
        return int(round(value)) if self.integer else round(value, 4)

    def _typed(self) -> None:
        if self._writing:
            return
        try:
            value = self._clean(parse_number(self.var.get()))
        except ValueError:
            self.entry.state(["invalid"])
            return
        self.entry.state(["!invalid"])
        if value != self.value():
            self._put(value)
            self._show_unit()

    def set(self, value: float) -> None:
        """Range une valeur (bornée) et l'affiche."""
        value = self._clean(value)
        if value != self.value():
            self._put(value)
        self.refresh(force=True)

    def bump(self, direction: int) -> None:
        """Bouton − ou + : un cran de plus ou de moins, sur un multiple du cran."""
        steps = round(self.value() / self.step) + direction
        self.set(steps * self.step)

    def refresh(self, force: bool = False) -> None:
        """Remet le texte d'accord avec la valeur rangée (sauf pendant qu'on tape dedans)."""
        if not force and has_focus(self.entry):
            return
        text = format_number(self.value(), self.decimals)
        self._writing = True
        try:
            if self.var.get() != text:
                self.var.set(text)
        finally:
            self._writing = False
        self.entry.state(["!invalid"])
        self._show_unit()

    def _show_unit(self) -> None:
        """« seconde » jusqu'à 1,99 ; « secondes » à partir de 2."""
        unit = self._unit
        if unit.endswith("s") and len(unit) > 2 and abs(self.value()) < 2:
            unit = unit[:-1]
        if str(self.unit_label.cget("text")) != unit:
            self.unit_label.configure(text=unit)

    def set_state(self, enabled: bool) -> None:
        for widget in (self.minus, self.entry, self.plus):
            widget.state(["!disabled"] if enabled else ["disabled"])


class Form(ttk.Frame):
    """Lignes « libellé à gauche, réglage à droite, phrase d'aide dessous »."""

    def __init__(self, parent: tk.Misc, label_width: int = 215):
        super().__init__(parent)
        self.columnconfigure(0, minsize=px(label_width))
        self.columnconfigure(1, weight=1)
        self._rows = 0

    def row(self, label: str, hint: str = "") -> ttk.Frame:
        """Ajoute une ligne et rend la case où poser le réglage (``pack`` dedans)."""
        top = px(12) if self._rows else 0
        text = WrapLabel(self, text=label, wraplength=px(200))
        text.grid(row=self._rows, column=0, sticky="new", padx=(0, px(14)), pady=(top + px(8), 0))
        cell = ttk.Frame(self)
        cell.grid(row=self._rows, column=1, sticky="ew", pady=(top, 0))
        control = ttk.Frame(cell)
        control.pack(fill="x")
        if hint:
            WrapLabel(cell, text=hint, style="Small.TLabel").pack(fill="x", pady=(px(3), 0))
        self._rows += 1
        return control

    def wide(self, hint: str = "") -> ttk.Frame:
        """Ajoute une ligne sur toute la largeur (case à cocher avec sa phrase d'aide)."""
        top = px(12) if self._rows else 0
        cell = ttk.Frame(self)
        cell.grid(row=self._rows, column=0, columnspan=2, sticky="ew", pady=(top, 0))
        control = ttk.Frame(cell)
        control.pack(fill="x")
        if hint:
            WrapLabel(cell, text=hint, style="Small.TLabel").pack(fill="x", pady=(px(3), 0))
        self._rows += 1
        return control


def template_text(spec: dict) -> str:
    """Ce que fait un modèle d'image, en une phrase courte."""
    kind = spec.get("kind")
    if kind == "nation":
        return f"Reconnaît ta nation : {nation_label(spec.get('nation'))}"
    if kind == "gate":
        return "Dit si tu es en bataille"
    event = str(spec.get("event") or "reload")
    name = widgets.EVENT_LABELS.get(event, event)
    if kind == "disappear":
        return f"Lance le son « {name} » quand l'image disparaît"
    return f"Lance le son « {name} » quand l'image apparaît"


# ---------------------------------------------------------------- la page
class SettingsPage(Page):
    key = "settings"
    title = "Réglages"
    icon = "⚙"
    subtitle = "Tout est enregistré tout seul, dès que tu changes quelque chose."

    def build(self) -> None:
        self._frames: dict[str, ttk.Frame] = {}
        self._tab = "audio"
        self._numbers: list[NumberField] = []  # champs à remettre d'accord avec la config
        # audio
        self._devices: dict[str, list[str]] | None = None  # listes lues en arrière-plan
        self._devices_loading = False
        self._device_maps: dict[str, dict[str, str]] = {}
        self._audio_state: tuple = ()
        self._restart_job: str | None = None
        self._restart_guard: str | None = None
        self._restarting = False
        self._restart_again = False
        self._testing = False
        # « Canon prêt » coché, mais : "" rien à dire, "missing" aucun son à jouer,
        # "later" ta nation n'est pas encore reconnue (son son partira quand elle le sera)
        self._ready_missing = ""
        # raccourcis
        self._key_names: list[str] = []
        self._key_notes: dict[str, ttk.Label] = {}
        # mises à jour
        self._checking = False
        self._check_failed = False  # la dernière vérification n'a pas eu de réponse
        self._check_reason = ""  # pourquoi (phrase de updater.last_error), si on le sait
        self._check_guard: str | None = None
        # détection à l'écran
        self._capture_job: str | None = None
        self._capture_guard: str | None = None
        self._capture_left = 0
        self._capture_info = ""
        self._capture_kind = "off"
        self._monitors: int | None = None
        self._monitors_loading = False
        self._template_rows: dict[str, dict[str, Any]] = {}
        self._templates_seen: list[str] | None = None  # None : liste jamais remplie
        self._region_dialog: Any = None

        side = px(28)
        bar = ttk.Frame(self, padding=(side, 0, side, px(6)))
        bar.pack(fill="x", before=self.scroller)
        self.tabs = widgets.EventTabs(bar, value=self._tab, command=self.show_tab, events=TABS)
        self.tabs.pack(anchor="w")
        ttk.Frame(bar, style="Line.TFrame", height=1).pack(fill="x")

    # ================================================================ onglets
    def show_tab(self, key: str) -> None:
        """Affiche un onglet : audio, trigger, keys, app ou screen."""
        if key not in TABS:
            return
        self.tabs.set(key)
        old = self._frames.get(self._tab)
        if key != self._tab and old is not None:
            old.pack_forget()
        self._tab = key
        frame = self._ensure(key)
        if not frame.winfo_manager():
            frame.pack(fill="x")
        if self.scroller is not None:
            self.scroller.scroll_to_top()
        self._refresh(key)
        if self._ready(key):  # ce qui se lit sur le disque ou le matériel : à l'ouverture seulement
            if key == "audio":
                self._load_devices()
            elif key == "trigger":
                self._check_ready_sound()

    def _ensure(self, key: str) -> ttk.Frame:
        frame = self._frames.get(key)
        if frame is None:
            frame = ttk.Frame(self.body)
            try:
                getattr(self, f"_build_{key}")(frame)
            except Exception:  # noqa: BLE001 - un onglet cassé ne doit pas bloquer les autres
                log.exception("L'onglet %s des réglages ne s'ouvre pas", key)
                for child in frame.winfo_children():
                    child.destroy()
                card = self.card("Cet onglet n'a pas pu s'ouvrir", parent=frame, status="error")
                WrapLabel(card.body, style="Muted.TLabel",
                          text="Les autres onglets marchent quand même. Pour te faire aider, "
                               "copie le journal et envoie-le à la personne qui t'aide.").pack(fill="x")
                ttk.Button(card.body, text="Copier le journal",
                           command=self.app.copy_log).pack(anchor="w", pady=(px(10), 0))
                setattr(self, f"_broken_{key}", True)
            self._frames[key] = frame
        return frame

    def _ready(self, key: str) -> bool:
        """L'onglet est construit (et pas cassé)."""
        return key in self._frames and not getattr(self, f"_broken_{key}", False)

    def _refresh(self, key: str) -> None:
        if not self._ready(key):
            return
        for field in self._numbers:
            field.refresh()
        getattr(self, f"_refresh_{key}")()

    def on_show(self) -> None:
        self.show_tab(self._tab)

    def on_tick(self) -> None:
        if self._tab == "audio" and self._ready("audio"):
            self._show_audio_state()
        elif self._tab == "trigger" and self._ready("trigger"):
            self._show_battle()

    def on_event(self, kind: str, payload: Any) -> None:
        if kind == "config":
            if self.visible:  # les autres onglets sont relus quand on les ouvre
                self._refresh(self._tab)
        elif kind == "audio":
            was_restarting = self._restarting
            self._restart_finished()
            if self._ready("audio") and not was_restarting:
                self._load_devices()
                self._show_audio_state(force=True)
        elif kind == "audio_problem":
            if self._ready("audio"):
                self._show_audio_state(force=True)
        elif kind == "captured":
            self._captured(payload)
        elif kind == "scores":
            if self.visible and self._tab == "screen" and isinstance(payload, dict):
                self._show_scores(payload)
        elif kind == "update":
            self._check_failed = payload is None  # vérification faite, réussie ou non
            # lu tout de suite : une autre vérification pourrait l'écraser
            self._check_reason = (str(getattr(updater, "last_error", "") or "").strip()
                                  if payload is None else "")
            self._check_finished()
            if self._ready("app"):
                self._refresh_app()
        elif kind in ("library", "nation"):
            if self.visible and self._tab == "trigger":
                self._check_ready_sound()

    # ---------------------------------------------------------------- config
    def _set_cfg(self, key: str, value: Any) -> bool:
        """Range une valeur dans la config ; vrai si elle a changé."""
        app = self.app
        if app.cfg.get(key) == value:
            return False
        app.cfg[key] = value
        app.schedule_save()
        app.sync_vars()  # les variables liées à ce réglage (ici ou ailleurs) suivent tout de suite
        app.engine.post("config", None)  # et les pages sont prévenues au prochain tour de boucle
        return True

    def _number(self, parent: tk.Misc, key: str, *, low: float, high: float, step: float,
                unit: str = "", decimals: int = 1, integer: bool = False,
                on_change: Callable[[], None] | None = None) -> NumberField:
        """Champ nombre lié à une clé de la config."""
        def put(value: Any) -> None:
            if self._set_cfg(key, value) and on_change is not None:
                on_change()

        field = NumberField(parent, get=lambda: self.app.cfg.get(key, low), put=put, low=low,
                            high=high, step=step, unit=unit, decimals=decimals, integer=integer)
        self._numbers.append(field)
        return field

    # ================================================================ onglet Audio
    def _build_audio(self, tab: ttk.Frame) -> None:
        app = self.app
        card = self.card("Tes appareils", parent=tab,
                         subtitle="Laisse « Automatique » : l'appli trouve toute seule le faux "
                                  "micro, ton casque et ton micro.")
        self.audio_error = widgets.StatusDot(card.body, "error", "", wrap=True, strong=True)
        form = Form(card.body)
        form.pack(fill="x")
        self._audio_form = form
        self.device_boxes: dict[str, ttk.Combobox] = {}
        self.device_dots: dict[str, widgets.StatusDot] = {}
        for key, label in (("output_device", "Faux micro (là où partent les sons)"),
                           ("monitor_device", "Ton casque"),
                           ("mic_device", "Ton micro")):
            cell = form.row(label)
            box = ttk.Combobox(cell, state="readonly", values=[AUTO])
            box.set(AUTO)
            box.pack(fill="x")
            box.bind("<<ComboboxSelected>>", lambda _e, k=key: self._device_chosen(k), add="+")
            dot = widgets.StatusDot(cell, "off", "", size=14, wrap=True)
            dot.pack(fill="x", pady=(px(4), 0))
            self.device_boxes[key] = box
            self.device_dots[key] = dot
        row = ttk.Frame(card.body)
        row.pack(fill="x", pady=(px(16), 0))
        self.test_button = ttk.Button(row, text="▶ Tester", style="Accent.TButton",
                                      command=self.test_sound)
        self.test_button.pack(side="left")
        self.restart_button = ttk.Button(row, text="⟳ Relancer le son", command=self.restart_audio)
        self.restart_button.pack(side="left", padx=(px(8), 0))
        WrapLabel(card.body, style="Small.TLabel",
                  text="« Tester » joue un son tout de suite, même hors bataille et en pause : "
                       "tu dois l'entendre dans ton casque. Si un appareil que tu viens de "
                       "brancher n'est pas dans la liste, clique sur « Relancer le son ».").pack(
            fill="x", pady=(px(8), 0))

        card = self.card("Les sons", parent=tab)
        form = Form(card.body)
        form.pack(fill="x")
        cell = form.row("Volume des sons", "Ce que tes coéquipiers entendent.")
        widgets.Slider(cell, app.var("sound_volume", tk.DoubleVar, on_change=self._volumes_changed),
                       to=2.0, step=0.05).pack(fill="x")
        cell = form.wide("Tu entends les sons en même temps que tes coéquipiers.")
        self.monitor_switch = ttk.Checkbutton(
            cell, text="M'entendre dans le casque", style="Switch.TCheckbutton",
            variable=app.var("monitor_enabled", tk.BooleanVar, on_change=self._audio_setting_changed))
        self.monitor_switch.pack(anchor="w")
        cell = form.row("Volume dans ton casque")
        self.monitor_slider = widgets.Slider(
            cell, app.var("monitor_volume", tk.DoubleVar, on_change=self._volumes_changed),
            to=2.0, step=0.05)
        self.monitor_slider.pack(fill="x")

        card = self.card("Ta voix", parent=tab)
        form = Form(card.body)
        form.pack(fill="x")
        cell = form.wide("À laisser allumé : sinon tes coéquipiers entendent les sons, mais plus "
                         "ta voix.")
        self.mic_switch = ttk.Checkbutton(
            cell, text="Envoyer ma voix dans le faux micro", style="Switch.TCheckbutton",
            variable=app.var("mic_passthrough", tk.BooleanVar, on_change=self._audio_setting_changed))
        self.mic_switch.pack(anchor="w")
        cell = form.row("Volume de ta voix", "100 % = ta voix telle quelle.")
        self.mic_slider = widgets.Slider(
            cell, app.var("mic_volume", tk.DoubleVar, on_change=self._volumes_changed),
            to=2.0, step=0.05)
        self.mic_slider.pack(fill="x")
        cell = form.row("Touche pour parler",
                        "Seulement si tu parles en appuyant sur une touche (dans le jeu ou "
                        "Discord) : l'appli la tiendra appuyée pendant le son. Sinon, laisse vide.")
        # une touche que l'appli ne sait pas appuyer pour toi est refusée dès le choix
        self.ptt_picker = widgets.KeyPicker(cell, app, app.var("ptt_key"), exclusive=True,
                                            mouse=True, must_press=True, who="ptt_key",
                                            on_change=lambda _n: self._keys_changed())
        self.ptt_picker.pack(fill="x")

    def _refresh_audio(self) -> None:
        self._fill_devices()
        self._show_audio_state(force=True)

    def _volumes_changed(self) -> None:
        try:
            self.app.engine.audio.set_volumes()
        except Exception:  # noqa: BLE001 - son en cours de relance : le volume sera lu au démarrage
            log.debug("Volumes non appliqués tout de suite", exc_info=True)

    def _audio_setting_changed(self) -> None:
        """« M'entendre » ou « Envoyer ma voix » a changé : il faut relancer le son."""
        if self._ready("audio"):
            self._show_audio_state(force=True)
        if self.visible:  # changé ici (pas par une autre page, qui s'en occupe elle-même)
            self._restart_soon()

    def _load_devices(self) -> None:
        """Lit la liste des appareils audio, en arrière-plan."""
        if self._devices_loading or self._restarting:
            return  # pendant une relance du son, on attend qu'elle soit finie
        self._devices_loading = True

        def work() -> dict[str, list[str]]:
            return {"output": list(audio_mod.list_devices("output")),
                    "input": list(audio_mod.list_devices("input"))}

        def done(result: dict[str, list[str]]) -> None:
            self._devices_loading = False
            self._devices = result
            self._fill_devices()

        def failed(exc: BaseException) -> None:
            self._devices_loading = False
            log.warning("Liste des appareils audio illisible : %s", exc)
            if self._devices is None:
                self._devices = {"output": [], "input": []}
                self._fill_devices()
                self.app.toast("Je n'arrive pas à lire la liste de tes appareils audio. "
                               "Le choix « Automatique » marche quand même.", "warn", 6000)

        self.app.run_bg(work, done, failed)

    def _fill_devices(self) -> None:
        """Remplit les trois listes déroulantes d'après les appareils trouvés et la config."""
        if not self._ready("audio"):
            return
        cfg = self.app.cfg
        devices = self._devices or {"output": [], "input": []}
        plans = {
            "output_device": (devices["output"], None, audio_mod.leads_to_mic),
            "monitor_device": (devices["output"], audio_mod.leads_to_mic, None),
            "mic_device": (devices["input"], audio_mod.is_virtual_cable, None),
        }
        # le faux micro est reconnu dans la liste : les autres sorties sont signalées comme
        # n'en étant pas (choisir son casque ici est l'erreur la plus courante)
        cables_known = any(is_fake_mic(label) for label in devices["output"])
        for key, (labels, hide, first) in plans.items():
            current = str(cfg.get(key, "") or "")
            note = None
            if key == "output_device" and cables_known:
                note = lambda name: "" if is_fake_mic(name) else NOT_FAKE_MIC  # noqa: E731
            shown, mapping = device_choices(labels, current, hide=hide, first=first, note=note,
                                            loaded=self._devices is not None)
            self._device_maps[key] = mapping
            box = self.device_boxes[key]
            if list(box.cget("values")) != shown:
                box.configure(values=shown)
            text = next((t for t, stored in mapping.items() if stored == current), AUTO)
            if box.get() != text:
                box.set(text)
        self._show_audio_state()

    def _device_chosen(self, key: str) -> None:
        box = self.device_boxes[key]
        box.selection_clear()
        stored = self._device_maps.get(key, {}).get(box.get(), "")
        if self._set_cfg(key, stored):
            self._restart_soon()

    def _show_audio_state(self, force: bool = False) -> None:
        """Sous chaque liste : l'appareil vraiment utilisé en ce moment (ou ce qui manque)."""
        app = self.app
        audio, cfg = app.engine.audio, app.cfg
        error = plain(str(getattr(audio, "error", "") or "")).strip()
        cable = getattr(audio, "cable", None) is not None
        devices = self._devices or {"output": [], "input": []}
        # noms entiers (pas « Speakers (VB-Audio Virtual Cabl ») : ceux de la liste des appareils
        cable_name = whole_name(str(getattr(audio, "cable_name", "") or ""), devices["output"])
        monitor_name = whole_name(str(getattr(audio, "monitor_name", "") or ""), devices["output"])
        mic_name = whole_name(str(getattr(audio, "mic_name", "") or ""), devices["input"])
        monitor_on, mic_on = bool(cfg.get("monitor_enabled")), bool(cfg.get("mic_passthrough"))
        missing = {key: box.get().endswith(MISSING) for key, box in self.device_boxes.items()}
        no_monitor = (monitor_missing_reason(audio, str(cfg.get("monitor_device", "") or ""))
                      if monitor_on and not monitor_name else "")
        state = (error, cable, cable_name, monitor_name, mic_name, monitor_on, mic_on,
                 self._restarting, tuple(app.audio_problem), tuple(missing.values()), no_monitor)
        if state == self._audio_state and not force:
            return
        self._audio_state = state
        if error:
            self.audio_error.set("error", f"Le son ne marche pas : {error.rstrip('.')}.")
            if not self.audio_error.winfo_manager():
                self.audio_error.pack(fill="x", pady=(0, px(12)), before=self._audio_form)
        elif self.audio_error.winfo_manager():
            self.audio_error.pack_forget()
        dots = self.device_dots
        if self._restarting:
            for dot in dots.values():
                dot.set("busy", "Je relance le son…")
        else:
            stopped = set(app.audio_problem)
            if error:
                dots["output_device"].set("off", "Pas utilisé pour l'instant.")
            elif cable and "cable" in stopped:
                dots["output_device"].set("warn", STOPPED_TEXT)
            elif cable and cable_name and not is_fake_mic(cable_name):
                dots["output_device"].set(
                    "warn", f"Les sons partent dans « {plain(cable_name)} », qui n'est pas un faux "
                            f"micro : tes coéquipiers ne les entendent pas. Choisis « {AUTO} » "
                            "dans cette liste.")
            elif cable:
                dots["output_device"].set("ok", f"Utilisé en ce moment : {cable_name or 'trouvé'}")
            else:
                dots["output_device"].set("error", "Introuvable. Installe le faux micro (VB-Cable) "
                                                   "depuis la page Accueil.")
            if not monitor_on:
                dots["monitor_device"].set("off", "Éteint : allume « M'entendre dans le casque », "
                                                  "plus bas.")
            elif error:
                dots["monitor_device"].set("off", "Pas utilisé pour l'instant.")
            elif monitor_name and "monitor" in stopped:
                dots["monitor_device"].set("warn", STOPPED_TEXT)
            elif monitor_name:
                dots["monitor_device"].set("ok", f"Utilisé en ce moment : {monitor_name}")
            else:  # la vraie raison : sortie de Windows = faux micro, casque qui ne s'ouvre pas…
                dots["monitor_device"].set("warn", no_monitor)
            if not mic_on:
                dots["mic_device"].set("off", "Éteint : allume « Envoyer ma voix dans le faux "
                                              "micro », plus bas.")
            elif error:
                dots["mic_device"].set("off", "Pas utilisé pour l'instant.")
            elif "mic" in stopped:  # le micro ne donne plus rien : ta voix ne passe plus
                dots["mic_device"].set("warn", STOPPED_TEXT)
            elif mic_name:
                dots["mic_device"].set("ok", f"Utilisé en ce moment : {mic_name}")
            elif not cable:
                dots["mic_device"].set("off", "En attente du faux micro.")
            else:
                dots["mic_device"].set("error", "Aucun micro trouvé : tes coéquipiers n'entendent "
                                                "pas ta voix.")
            for key, gone in missing.items():
                if gone and self._devices is not None:  # choisi, mais plus branché
                    dots[key].set("error", "Cet appareil n'est plus branché. Rebranche-le puis "
                                           "clique sur « Relancer le son », ou choisis "
                                           f"« {AUTO} ».")
        self.monitor_slider.set_state(monitor_on)
        self.mic_slider.set_state(mic_on)
        self.restart_button.state(["disabled"] if self._restarting else ["!disabled"])

    # --- relancer le son
    def restart_audio(self) -> None:
        """Bouton « Relancer le son » (et relance automatique après un changement d'appareil)."""
        if self._restart_job is not None:
            self.after_cancel(self._restart_job)
            self._restart_job = None
        if self._restarting:
            self._restart_again = True  # une relance tourne déjà : une autre suivra
            return
        self._restarting = True
        self._restart_again = False
        self._restart_guard = self.after(RESTART_TIMEOUT_MS, self._restart_finished)
        if self._ready("audio"):
            self._show_audio_state(force=True)
        try:
            self.app.restart_audio()
        except Exception:  # noqa: BLE001
            log.exception("Relance du son impossible")
            self._restart_finished()
            self.app.toast("Je n'arrive pas à relancer le son. Ferme puis relance l'appli.",
                           "error", 6000)

    def _restart_soon(self) -> None:
        if self._restart_job is not None:
            self.after_cancel(self._restart_job)
        self._restart_job = self.after(RESTART_DELAY_MS, self.restart_audio)

    def _restart_finished(self) -> None:
        if self._restart_guard is not None:
            self.after_cancel(self._restart_guard)
            self._restart_guard = None
        if not self._restarting:
            return
        self._restarting = False
        if self._ready("audio"):
            self._show_audio_state(force=True)
            self._load_devices()
        if self._restart_again:
            self._restart_again = False
            self._restart_soon()

    # --- tester
    def test_sound(self) -> None:
        """Bouton « Tester » : joue un son tout de suite (sans attendre la bataille, même en
        pause), et dit s'il est parti."""
        if self._testing:
            return
        app = self.app
        engine = app.engine
        self._testing = True
        self.test_button.state(["disabled"])

        def finish() -> None:
            self._testing = False
            self.test_button.state(["!disabled"])

        def done(played: Any) -> None:
            finish()
            audio = engine.audio
            cable = getattr(audio, "cable", None) is not None
            monitor = getattr(audio, "monitor", None) is not None
            if not played:
                kind, _text, detail = app.status()
                reason = detail if kind == "error" else (
                    "Clique sur « Relancer le son », puis réessaie.")
                app.toast(f"Le son de test n'est pas parti. {plain(reason)}", "error", 7000)
            elif cable and (cable_name := str(getattr(audio, "cable_name", "") or "")) \
                    and not is_fake_mic(cable_name):
                cable_name = whole_name(cable_name, (self._devices or {}).get("output", []))
                app.toast(f"Son de test parti dans « {plain(cable_name)} », qui n'est pas un "
                          "faux micro : tes coéquipiers ne l'entendent pas. Dans « Faux micro », "
                          f"choisis « {AUTO} ».", "warn", 8000)
            elif cable and monitor:
                app.toast("Son de test parti : tu dois l'entendre dans ton casque, et tes "
                          "coéquipiers l'entendent aussi.", "ok", 5000)
            elif cable:  # même raison que sur l'Accueil
                app.toast("Son de test parti dans le faux micro. Tu ne l'entends pas toi-même : "
                          f"{monitor_reason(audio, app.cfg)}", "ok", 7000)
            else:
                app.toast("Son de test joué dans ton casque seulement : le faux micro n'est pas "
                          "trouvé, tes coéquipiers n'entendent rien.", "warn", 7000)

        def failed(exc: BaseException) -> None:
            finish()
            app.toast(f"Le son de test n'est pas parti. {app.error_text(exc)}", "error", 7000)

        app.run_bg(lambda: engine.trigger("reload", force=True, source="test"), done, failed)

    # ================================================================ onglet Déclenchement
    def _build_trigger(self, tab: ttk.Frame) -> None:
        app = self.app
        card = self.card("Quand tu tires", parent=tab,
                         subtitle="Tu tires, ton char recharge : un son de ta nation part dans "
                                  "ton micro.")
        form = Form(card.body)
        form.pack(fill="x")
        cell = form.row("Touche de tir", "La touche avec laquelle tu tires dans le jeu "
                                         "(d'habitude le clic gauche).")
        # pas de ✕ : sans touche de tir, plus aucun son ne partirait quand tu tires
        self.fire_picker = widgets.KeyPicker(cell, app, app.var("fire_key"), mouse=True,
                                             allow_clear=False, who="fire_key",
                                             on_change=lambda _n: self._keys_changed())
        self.fire_picker.pack(fill="x")
        cell = form.row("Délai après le tir", "Le temps d'attente entre ton tir et le son.")
        self.fire_delay = self._number(cell, "fire_delay", low=0.0, high=10.0, step=0.05,
                                       unit="secondes", decimals=2)
        self.fire_delay.pack(anchor="w")
        cell = form.row("Temps minimum entre deux sons",
                        "Si tu tires plus vite que ça, les tirs en trop ne lancent pas de son.")
        self.cooldown = self._number(cell, "cooldown", low=0.0, high=120.0, step=0.5,
                                     unit="secondes", on_change=self._show_advice)
        self.cooldown.pack(anchor="w")
        cell = form.row("Chance de jouer", "100 % : un son à chaque tir. 50 % : une fois sur deux.")
        widgets.Slider(cell, app.var("chance", tk.DoubleVar), to=1.0, step=0.05).pack(fill="x")
        cell = form.wide("L'appli attend que tu sois dans une bataille. Si le son ne part jamais "
                         "en bataille, décoche cette case.")
        self.battle_var = tk.BooleanVar(master=self, value=True)
        self.battle_check = ttk.Checkbutton(cell, text="Jouer seulement en bataille",
                                            variable=self.battle_var, command=self._battle_changed)
        self.battle_check.pack(anchor="w")
        self.battle_dot = widgets.StatusDot(form, "off", "", size=14, wrap=True)
        self.battle_dot.grid(row=form._rows, column=0, columnspan=2, sticky="ew",  # noqa: SLF001
                             pady=(px(6), 0), padx=(px(26), 0))
        form._rows += 1  # noqa: SLF001
        cell = form.wide("Tant qu'un son joue encore, un nouveau tir n'en lance pas un autre.")
        ttk.Checkbutton(cell, text="Un seul son à la fois",
                        variable=app.var("one_at_a_time", tk.BooleanVar)).pack(anchor="w")

        card = self.card("Son « Canon prêt »", parent=tab,
                         subtitle="Un deuxième son, quelques secondes après le tir, quand ton "
                                  "canon est rechargé.")
        self._ready_card = card
        form = Form(card.body)
        form.pack(fill="x")
        cell = form.wide()
        self.ready_switch = ttk.Checkbutton(
            cell, text="Jouer un son « Canon prêt »", style="Switch.TCheckbutton",
            variable=app.var("ready_enabled", tk.BooleanVar, on_change=self._ready_changed))
        self.ready_switch.pack(anchor="w")
        cell = form.row("Secondes après le tir", "Mets le temps de rechargement de ton char.")
        self.ready_delay = self._number(cell, "ready_delay", low=0.5, high=120.0, step=0.5,
                                        unit="secondes", on_change=self._show_advice)
        self.ready_delay.pack(anchor="w")
        self.ready_note = widgets.StatusDot(card.body, "warn", "", wrap=True)
        self.advice = ttk.Frame(card.body)
        self.advice_text = widgets.StatusDot(self.advice, "warn", "", wrap=True)
        self.advice_text.pack(fill="x")
        self.advice_button = ttk.Button(self.advice, text="", command=self._apply_advice)
        self.advice_button.pack(anchor="w", pady=(px(8), 0), padx=(px(26), 0))
        self.sounds_link = ttk.Button(card.body, text="Ouvrir « Mes sons »  →", style="Link.TButton",
                                      command=lambda: app.show_page("sounds"))

    def _refresh_trigger(self) -> None:
        self.battle_var.set(self.app.cfg.get("battle_detect", "auto") != "off")
        self._show_battle()
        self.ready_delay.set_state(bool(self.app.cfg.get("ready_enabled")))
        self._show_advice()

    def _battle_changed(self) -> None:
        self._set_cfg("battle_detect", "auto" if self.battle_var.get() else "off")
        self._show_battle()

    def _show_battle(self) -> None:
        """Sous la case : ce que l'appli croit en ce moment (pour comprendre un son qui ne part pas)."""
        app = self.app
        if app.cfg.get("battle_detect", "auto") == "off":
            if getattr(app.engine, "battle_reason", "") == engine_mod.IN_PLANE:
                kind, text = "pause", BATTLE_OFF_PLANE_TEXT
            else:
                kind, text = "off", BATTLE_OFF_TEXT
        else:
            reason = BATTLE_REASONS.get(str(getattr(app.engine, "battle_reason", "") or ""), "")
            if getattr(app.engine, "in_battle", True):
                kind, text = "ok", "En ce moment : l'appli te croit en bataille"
            else:
                kind, text = "pause", "En ce moment : l'appli ne te croit pas en bataille"
            text += f" ({reason})." if reason else "."
        if (kind, text) != (self.battle_dot.kind, self.battle_dot.text):
            self.battle_dot.set(kind, text)

    def _ready_changed(self) -> None:
        if not self._ready("trigger"):
            return
        self.ready_delay.set_state(bool(self.app.cfg.get("ready_enabled")))
        self._check_ready_sound()

    def _check_ready_sound(self) -> None:
        """Y a-t-il un son « Canon prêt » à jouer ? (lecture de dossier : pas à chaque réglage)"""
        if not self._ready("trigger"):
            return
        app = self.app
        missing = ""
        if app.cfg.get("ready_enabled"):
            try:
                library, nation = app.engine.library, app.engine.nation
                if not library.files(nation, "ready"):
                    missing = "missing"
                    if nation not in NATIONS:
                        # nation pas encore reconnue (hangar, menu) : seuls les sons « pour toutes
                        # les nations » peuvent partir ; ceux d'une nation partiront plus tard
                        counts = library.counts(enabled_only=True)
                        if any(int(events.get("ready", 0) or 0) > 0
                               for folder, events in counts.items() if folder in NATIONS):
                            missing = "later"
            except Exception:  # noqa: BLE001 - dossier illisible : pas de conseil
                log.debug("Sons « Canon prêt » illisibles", exc_info=True)
        self._ready_missing = missing
        self._show_advice()

    def _show_advice(self) -> None:
        """Conseils sous « Canon prêt » : son manquant, temps entre deux sons trop court."""
        if not self._ready("trigger"):
            return
        app = self.app
        cfg = app.cfg
        enabled = bool(cfg.get("ready_enabled"))
        if enabled and self._ready_missing == "later":
            self.ready_note.set("info", "Ta nation n'est pas encore reconnue : ton son « Canon "
                                        "prêt » partira dès qu'elle le sera.")
            if not self.ready_note.winfo_manager():
                self.ready_note.pack(fill="x", pady=(px(12), 0))
            self.sounds_link.pack_forget()
        elif enabled and self._ready_missing:
            nation = app.engine.nation
            where = f" pour la nation « {nation_label(nation)} »" if nation in NATIONS else ""
            self.ready_note.set("warn", f"Tu n'as pas encore de son « Canon prêt »{where} : rien "
                                        "ne sera joué. Ajoutes-en un dans « Mes sons », onglet "
                                        "« Canon prêt ».")
            if not self.ready_note.winfo_manager():
                self.ready_note.pack(fill="x", pady=(px(12), 0))
            if not self.sounds_link.winfo_manager():
                self.sounds_link.pack(anchor="w", pady=(px(4), 0), padx=(px(26), 0),
                                      after=self.ready_note)
        elif self.ready_note.winfo_manager():
            self.ready_note.pack_forget()
            self.sounds_link.pack_forget()
        try:
            cooldown, delay = float(cfg.get("cooldown", 0.0)), float(cfg.get("ready_delay", 0.0))
        except (TypeError, ValueError):
            cooldown = delay = 0.0
        target = ready_cooldown(delay)
        if enabled and cooldown < target:
            wanted = format_number(target, 2)
            self.advice_text.set("warn", f"Conseil : mets le « Temps minimum entre deux sons » à "
                                         f"{wanted} s (il est à {format_number(cooldown)} s). "
                                         "Sinon un clic pendant le rechargement rejoue le son et "
                                         "repousse « Canon prêt ».")
            self.advice_button.configure(text=f"Mettre {wanted} s")
            if not self.advice.winfo_manager():
                self.advice.pack(fill="x", pady=(px(12), 0))
        elif self.advice.winfo_manager():
            self.advice.pack_forget()

    def _apply_advice(self) -> None:
        """Bouton du conseil : le temps minimum entre deux sons suit le délai « Canon prêt »."""
        try:
            target = ready_cooldown(float(self.app.cfg.get("ready_delay", 0.0)))
        except (TypeError, ValueError):
            return
        self.cooldown.set(target)
        self._show_advice()
        self.app.toast(f"Temps minimum entre deux sons : {format_number(target, 2)} s.", "ok")

    # ================================================================ onglet Raccourcis
    def _build_keys(self, tab: ttk.Frame) -> None:
        app = self.app
        card = self.card("Raccourcis clavier", parent=tab,
                         subtitle="Ils marchent même quand le jeu est au premier plan. Clique sur "
                                  "« Changer », puis appuie sur la touche voulue. "
                                  + widgets.GAME_GETS_KEY)
        self._keys_card = card
        self.keys_warning = widgets.StatusDot(card.body, "warn", "", wrap=True)
        self.keys_box = ttk.Frame(card.body)
        self.keys_box.pack(fill="x")
        self.keys_box.columnconfigure(0, minsize=px(215))
        self.keys_box.columnconfigure(1, weight=1)
        beeps = ttk.Frame(card.body)
        beeps.pack(fill="x", pady=(px(18), 0))
        # en jeu, sans voir la fenêtre : un petit son dans le casque seulement (jamais le micro)
        self.beeps_check = ttk.Checkbutton(
            beeps, text="Petits sons de confirmation dans mon casque", style="Switch.TCheckbutton",
            variable=app.var("hotkey_beeps", tk.BooleanVar))
        self.beeps_check.pack(anchor="w")
        WrapLabel(beeps, style="Small.TLabel",
                  text="En jeu, un petit son confirme tes raccourcis : pause, reprise, nation "
                       "suivante. Il te prévient aussi quand un tir ne trouve pas de son. Tes "
                       "coéquipiers ne l'entendent pas.").pack(fill="x", pady=(px(3), 0))
        ttk.Button(card.actions, text="Remettre les touches d'origine", style="Small.TButton",
                   command=self.reset_keys).pack(side="left")
        self.key_pickers: dict[str, widgets.KeyPicker] = {}

        card = self.card("Les autres touches", parent=tab)
        for text, label, target in (
                ("La touche de tir est dans l'onglet « Déclenchement ».", "Ouvrir  →", "trigger"),
                ("La touche pour parler est dans l'onglet « Audio ».", "Ouvrir  →", "audio"),
                ("Les touches de tes boutons se règlent dans la page « Boutons ».", "Ouvrir  →",
                 "page:pads")):
            row = ttk.Frame(card.body)
            row.pack(fill="x", pady=px(2))
            ttk.Label(row, text=widgets.fr(text)).pack(side="left")
            ttk.Button(row, text=label, style="Link.TButton",
                       command=lambda t=target: self._go(t)).pack(side="left", padx=(px(12), 0))
        self.keys_summary = WrapLabel(card.body, text="", style="Small.TLabel")
        self.keys_summary.pack(fill="x", pady=(px(8), 0))

    def _go(self, target: str) -> None:
        if target.startswith("page:"):
            self.app.show_page(target[5:])
        else:
            self.show_tab(target)

    def _hotkey_names(self) -> list[str]:
        """Tous les raccourcis : ceux de la config et ceux déclarés par les pages."""
        hotkeys = self.app.cfg["hotkeys"] if isinstance(self.app.cfg["hotkeys"], dict) else {}
        names = [n for n in self.app.hotkey_labels if n in hotkeys or n not in DEFAULTS["hotkeys"]]
        names += [n for n in hotkeys if n not in names]
        names = [n for n in names if isinstance(n, str) and n]
        # les plus utiles d'abord, ceux des pages ensuite, le raccourci « avancé » à la fin
        rank = {name: i for i, name in enumerate(HOTKEY_ORDER)}
        return sorted(names, key=lambda n: (2 if n in HOTKEY_LAST else 0 if n in rank else 1,
                                            rank.get(n, 0)))

    def _hotkey_label(self, name: str) -> str:
        return self.app.hotkey_labels.get(name) or name.replace("_", " ").capitalize()

    def _refresh_keys(self) -> None:
        app = self.app
        names = self._hotkey_names()
        if names != self._key_names:
            self._key_names = names
            for child in self.keys_box.winfo_children():
                child.destroy()
            self.key_pickers.clear()
            self._key_notes.clear()
            for i, name in enumerate(names):
                top = px(10) if i else 0
                WrapLabel(self.keys_box, text=self._hotkey_label(name), wraplength=px(200)).grid(
                    row=i, column=0, sticky="new", padx=(0, px(14)), pady=(top + px(8), 0))
                cell = ttk.Frame(self.keys_box)
                cell.grid(row=i, column=1, sticky="ew", pady=(top, 0))
                # « Jouer un son » envoie un son dans ton micro : prévenir si la touche sert
                # aussi à écrire (Discord, tchat du jeu)
                picker = widgets.KeyPicker(cell, app, app.var(f"hotkeys.{name}", default=""),
                                           warn_typing=(name == "play"), who=f"hotkey:{name}",
                                           on_change=lambda _n: self._keys_changed())
                picker.pack(fill="x")
                if name == "next_nation":  # en jeu, sans voir la fenêtre : le joueur doit le savoir
                    WrapLabel(cell, text=NEXT_NATION_HINT, style="Small.TLabel").pack(
                        fill="x", pady=(px(3), 0))
                note = WrapLabel(cell, text="", style="Warn.TLabel")
                self.key_pickers[name] = picker
                self._key_notes[name] = note
        self._show_conflicts()

    def _keys_changed(self) -> None:
        if self._ready("keys"):
            self._show_conflicts()

    def _show_conflicts(self) -> None:
        """Signale les touches qui servent à plusieurs choses."""
        app = self.app
        hotkeys = app.cfg["hotkeys"] if isinstance(app.cfg["hotkeys"], dict) else {}
        for name, note in self._key_notes.items():
            key = hotkeys.get(name, "")
            # qui gagne vraiment, avec les mêmes règles que l'écoute du clavier
            clash = widgets.key_clash(app, key, f"hotkey:{name}") if key else ""
            if clash:
                note.configure(text=f"⚠ {clash} Change l'une des deux.")
                if not note.winfo_manager():
                    note.pack(fill="x", pady=(px(3), 0))
            elif note.winfo_manager():
                note.pack_forget()
        conflicts = app.key_conflicts()
        if conflicts:
            parts = [widgets.key_clash(app, key) or f"{key_label(key)} sert pour {', '.join(labels)}."
                     for key, labels in conflicts]
            self.keys_warning.set("warn", "Une même touche sert à plusieurs choses. "
                                  + " ".join(parts))
            if not self.keys_warning.winfo_manager():
                self.keys_warning.pack(fill="x", pady=(0, px(12)), before=self.keys_box)
        elif self.keys_warning.winfo_manager():
            self.keys_warning.pack_forget()
        if not getattr(app.inputs, "available", True):
            self.keys_summary.configure(text="Attention : les raccourcis ne marchent pas sur ce PC.")
        else:
            fire = key_label(app.cfg.get("fire_key", ""))
            ptt = key_label(app.cfg.get("ptt_key", ""))
            self.keys_summary.configure(text=f"En ce moment : tir = {fire} ; touche pour parler = {ptt}.")

    def reset_keys(self) -> None:
        """Remet les raccourcis de l'appli comme au premier lancement."""
        app = self.app
        if not widgets.confirm(self, "Raccourcis", "Remettre les touches d'origine ? (F6, F7, F8, "
                                                   "F9, F10, et Pause pour tout couper)",
                               ok_text="Remettre"):
            return
        hotkeys = app.cfg["hotkeys"]
        skipped: list[str] = []
        for name in DEFAULTS["hotkeys"]:
            hotkeys[name] = ""  # d'abord vidé : la touche ne se gêne pas elle-même
        for name, key in DEFAULTS["hotkeys"].items():
            if key and any(who == "ptt_key" for who, _ in app.key_users(key)):
                skipped.append(key_label(key))  # jamais sur la touche pour parler
                continue
            hotkeys[name] = key
        # « Couper tous les sons » : Pause, comme au premier lancement (engine._give_stop_key),
        # si rien d'autre ne s'en sert. Sans ça, la touche disparaissait pour toujours.
        busy = ""  # Pause déjà prise par un bouton, le tir… : on le dit (la question l'annonçait)
        if not hotkeys.get("stop"):
            users = app.key_users(engine_mod.STOP_KEY)
            if not users:
                hotkeys["stop"] = engine_mod.STOP_KEY
            elif any(who == "ptt_key" for who, _ in users):
                skipped.append(key_label(engine_mod.STOP_KEY))
            else:
                busy = (f" {key_label(engine_mod.STOP_KEY)} sert déjà ({users[0][1]}) : "
                        "« Tout couper » reste sans touche.")
        app.schedule_save()
        app.sync_vars()
        app.rebind_inputs()
        self._refresh_keys()
        if skipped:
            app.toast("Touches d'origine remises, sauf " + ", ".join(skipped)
                      + " : c'est ta touche pour parler." + busy, "warn", 6000)
        elif busy:
            app.toast("Touches d'origine remises." + busy, "warn", 6000)
        else:
            app.toast("Touches d'origine remises.", "ok")

    # ================================================================ onglet Appli
    def _build_app(self, tab: ttk.Frame) -> None:
        app = self.app
        card = self.card("Apparence", parent=tab)
        form = Form(card.body)
        form.pack(fill="x")
        cell = form.row("Thème")
        self.theme_var = tk.StringVar(master=self, value="dark")
        for value, text in (("dark", "Sombre"), ("light", "Clair")):
            ttk.Radiobutton(cell, text=text, value=value, variable=self.theme_var,
                            command=self._theme_chosen).pack(side="left", padx=(0, px(18)))
        cell = form.row("Taille de l'interface",
                        "Pour un écran où tout paraît trop petit. Le changement se voit au "
                        "prochain lancement de l'appli.")
        self.scale_box = ttk.Combobox(cell, state="readonly", width=28,
                                      values=[text for _, text in UI_SCALES])
        self.scale_box.pack(anchor="w")
        self.scale_box.bind("<<ComboboxSelected>>", lambda _e: self._scale_chosen(), add="+")
        self.scale_note = widgets.StatusDot(card.body, "info", "Ferme puis relance l'appli pour "
                                                               "voir la nouvelle taille.", wrap=True)

        card = self.card("Mises à jour", parent=tab)
        self.version_label = ttk.Label(card.body, text="", style="Strong.TLabel")
        self.version_label.pack(anchor="w")
        self.update_dot = widgets.StatusDot(card.body, "off", "", wrap=True)
        self.update_dot.pack(fill="x", pady=(px(6), 0))
        row = ttk.Frame(card.body)
        row.pack(fill="x", pady=(px(10), 0))
        self.check_button = ttk.Button(row, text="🔄 Vérifier les mises à jour",
                                       command=self.check_updates)
        self.check_button.pack(side="left")
        self.update_button = ttk.Button(row, text="Télécharger la nouvelle version",
                                        style="Accent.TButton", command=self.start_update)
        ttk.Checkbutton(card.body, text="Vérifier toute seule à chaque lancement",
                        variable=app.var("check_updates", tk.BooleanVar)).pack(
            anchor="w", pady=(px(12), 0))

        card = self.card("Dossier et dépannage", parent=tab)
        WrapLabel(card.body, style="Muted.TLabel",
                  text="Quelque chose ne marche pas ? Copie le journal et envoie-le à la personne "
                       "qui t'aide : il dit ce qui s'est passé.").pack(fill="x")
        row = ttk.Frame(card.body)
        row.pack(fill="x", pady=(px(10), 0))
        self.folder_button = ttk.Button(row, text="📁 Ouvrir le dossier de l'appli",
                                        command=lambda: app.open_folder(app.base))
        self.folder_button.pack(side="left")
        self.sounds_button = ttk.Button(row, text="📁 Ouvrir le dossier des sons",
                                        command=lambda: app.open_folder(app.cfg.sounds_path))
        self.sounds_button.pack(side="left", padx=px(8))
        self.log_button = ttk.Button(row, text="Copier le journal", command=app.copy_log)
        self.log_button.pack(side="left")
        # sons et réglages d'une ancienne version (exe posé ailleurs que l'ancien, reprise ratée)
        row = ttk.Frame(card.body)
        row.pack(fill="x", pady=(px(10), 0))
        self.take_old_button = ttk.Button(row, text=TAKE_OLD_BUTTON,
                                          command=lambda: self.app.take_old_install())
        self.take_old_button.pack(side="left")
        widgets.Tooltip(self.take_old_button, "Copie les sons et les réglages d'une ancienne "
                                              "version (rien n'est effacé là-bas).")

        # les voix toutes prêtes de l'Accueil viennent d'ici : même nom de bouton partout
        card = self.card("Voix toutes prêtes (Internet)", parent=tab,
                         subtitle="L'appli récupère les voix toutes prêtes sur GitHub. Tes "
                                  "propres sons n'en dépendent pas.")
        ttk.Checkbutton(card.body, text="Récupérer les nouvelles voix à chaque lancement",
                        variable=app.var("auto_sync", tk.BooleanVar)).pack(anchor="w")
        form = Form(card.body)
        form.pack(fill="x", pady=(px(12), 0))
        cell = form.row("Adresse du projet GitHub",
                        "Sous la forme « nom/projet ». Ne la change que si on te l'a demandé.")
        self.repo_var = tk.StringVar(master=self)
        self.repo_entry = ttk.Entry(cell, textvariable=self.repo_var)
        self.repo_entry.pack(fill="x")
        self.repo_entry.bind("<FocusOut>", lambda _e: self._repo_typed(), add="+")
        self.repo_entry.bind("<Return>", lambda _e: self._repo_typed(), add="+")
        self.sync_button = ttk.Button(card.body, text=VOICES_TEXT,
                                      command=self.sync_now)
        self.sync_button.pack(anchor="w", pady=(px(12), 0))

    def _refresh_app(self) -> None:
        app = self.app
        cfg = app.cfg
        self.theme_var.set("light" if cfg.get("theme") == "light" else "dark")
        try:
            scale = float(cfg.get("ui_scale", 1.0))
        except (TypeError, ValueError):
            scale = 1.0
        choices = list(UI_SCALES)
        if not any(abs(value - scale) < 0.005 for value, _ in choices):
            choices.append((scale, f"Sur mesure ({scale * 100:.0f} %)"))
            choices.sort()
        self._scales = choices
        self.scale_box.configure(values=[text for _, text in choices])
        self.scale_box.set(next(text for value, text in choices if abs(value - scale) < 0.005))
        used = float(getattr(app, "_ui_scale", scale) or scale)
        if abs(used - scale) > 0.005:
            if not self.scale_note.winfo_manager():
                self.scale_note.pack(fill="x", pady=(px(12), 0))
        elif self.scale_note.winfo_manager():
            self.scale_note.pack_forget()
        self.version_label.configure(text=app.version_text())
        info = app.update_info
        if self._checking:
            self.update_dot.set("busy", "Je cherche une nouvelle version…")
        elif info is not None and getattr(info, "available", False):
            when = f" (du {info.date})" if getattr(info, "date", "") else ""
            self.update_dot.set("info", f"Une nouvelle version est disponible{when}.")
        elif info is not None:
            self.update_dot.set("ok", "Tu as la dernière version.")
        elif self._check_failed:
            self.update_dot.set("warn", self._check_reason or "Je n'ai pas pu vérifier (pas "
                                                              "d'internet ?). Réessaie plus tard.")
        else:
            self.update_dot.set("off", "Pas encore vérifié depuis le lancement.")
        available = bool(info is not None and getattr(info, "available", False))
        if available and not self.update_button.winfo_manager():
            self.update_button.pack(side="left", padx=(px(8), 0))
        elif not available and self.update_button.winfo_manager():
            self.update_button.pack_forget()
        self.check_button.state(["disabled"] if self._checking else ["!disabled"])
        if not has_focus(self.repo_entry):
            self.repo_var.set(str(cfg.get("github_repo", "") or ""))

    def _theme_chosen(self) -> None:
        self.app.set_theme(self.theme_var.get())

    def _scale_chosen(self) -> None:
        self.scale_box.selection_clear()
        text = self.scale_box.get()
        value = next((v for v, t in getattr(self, "_scales", UI_SCALES) if t == text), None)
        if value is not None and self._set_cfg("ui_scale", value):
            self._refresh_app()

    def check_updates(self) -> None:
        """Bouton « Vérifier les mises à jour »."""
        if self._checking:
            return
        self._checking = True
        self._check_guard = self.after(CHECK_TIMEOUT_MS, self._check_timed_out)
        self._refresh_app()
        try:
            self.app.check_updates(manual=True)
        except Exception:  # noqa: BLE001
            log.exception("Vérification de mise à jour impossible")
            self._check_failed, self._check_reason = True, ""
            self._check_finished()
            self.app.toast("Impossible de vérifier les mises à jour pour l'instant.", "error", 6000)

    def _check_timed_out(self) -> None:
        self._check_guard = None
        self._check_failed, self._check_reason = True, ""  # pas de réponse : raison inconnue
        self._check_finished()

    def _check_finished(self) -> None:
        if self._check_guard is not None:
            self.after_cancel(self._check_guard)
            self._check_guard = None
        if self._checking:
            self._checking = False
            if self._ready("app"):
                self._refresh_app()

    def start_update(self) -> None:
        """Bouton « Télécharger la nouvelle version »."""
        try:
            self.app.start_update()
        except Exception:  # noqa: BLE001
            log.exception("Mise à jour impossible")
            self.app.toast("La mise à jour n'a pas pu démarrer. Réessaie plus tard.", "error", 6000)

    def _repo_typed(self) -> None:
        """Adresse GitHub : « nom/projet » ; une adresse entière collée est raccourcie."""
        text = self.repo_var.get().strip()
        for prefix in ("https://", "http://", "www.", "github.com/"):
            if text.lower().startswith(prefix):
                text = text[len(prefix):]
        text = text.strip("/ ")
        if text.lower().endswith(".git"):
            text = text[:-4]
        parts = [p for p in text.split("/") if p]
        if text and (len(parts) < 2 or any(c.isspace() for c in text)):
            self.app.toast("Adresse GitHub pas comprise. Il faut « nom/projet », par exemple "
                           f"« {DEFAULTS['github_repo']} ».", "error", 6000)
            self.repo_var.set(str(self.app.cfg.get("github_repo", "") or ""))
            self.repo_entry.state(["!invalid"])  # l'ancienne adresse est remise
            return
        self.repo_entry.state(["!invalid"])
        text = "/".join(parts[:2])
        self.repo_var.set(text)
        self._set_cfg("github_repo", text)

    def sync_now(self) -> None:
        """Bouton « ⟳ Récupérer les voix »."""
        self._repo_typed()
        app = self.app
        if app.syncing:
            app.toast("Je suis déjà en train de récupérer les voix.", "info")
            return
        try:
            app.sync_sounds()
        except Exception:  # noqa: BLE001
            log.exception("Synchro GitHub impossible")
            app.toast("Impossible de récupérer les voix pour l'instant.", "error", 6000)

    # ================================================================ onglet Détection à l'écran
    def _build_screen(self, tab: ttk.Frame) -> None:
        app = self.app
        card = self.card("À quoi ça sert ?", parent=tab)
        WrapLabel(card.body,
                  text="Tu n'en as pas besoin pour jouer : le son part déjà quand tu tires. Ici, "
                       "l'appli peut en plus regarder ton écran pour reconnaître une image : le "
                       "signe de rechargement, le drapeau de ta nation (pratique avec GeForce "
                       "Now) ou la mini-carte (pour savoir si tu es en bataille).").pack(fill="x")

        card = self.card("Modèles d'image", parent=tab,
                         subtitle="Un modèle d'image = un petit morceau d'écran que l'appli "
                                  "apprend à reconnaître.")
        self._steps_box = ttk.Frame(card.body)
        self._steps_box.pack(fill="x")
        self._step_labels: list[WrapLabel] = []
        for i in range(3):
            row = ttk.Frame(self._steps_box)
            row.pack(fill="x", pady=(px(6) if i else 0, 0))
            ttk.Label(row, text=str(i + 1), style="Accent.TLabel", width=2).pack(side="left", anchor="n")
            label = WrapLabel(row, text="")
            label.pack(side="left", fill="x", expand=True)
            self._step_labels.append(label)
        row = ttk.Frame(card.body)
        row.pack(fill="x", pady=(px(14), 0))
        self.capture_button = ttk.Button(row, text="📷 Prendre la photo", command=self.capture_now)
        self.capture_button.pack(side="left")
        self.capture_later_button = ttk.Button(row, text=f"Photo dans {CAPTURE_WAIT} s",
                                               command=self.capture_later)
        self.capture_later_button.pack(side="left", padx=px(8))
        self.new_template_button = ttk.Button(row, text="➕ Nouveau modèle…",
                                              style="Accent.TButton", command=self.new_template)
        self.new_template_button.pack(side="left")
        self.capture_dot = widgets.StatusDot(card.body, "off", "", wrap=True)
        self.capture_dot.pack(fill="x", pady=(px(10), 0))
        ttk.Frame(card.body, style="Line.TFrame", height=1).pack(fill="x", pady=(px(14), px(10)))
        self.templates_empty = WrapLabel(card.body, style="Muted.TLabel",
                                         text="Aucun modèle d'image pour l'instant.")
        self.templates_box = ttk.Frame(card.body)
        self.templates_hint = WrapLabel(
            card.body, style="Small.TLabel",
            text="Le score dit à quel point l'image est vue à l'écran en ce moment (de 0 à 1). "
                 "Il doit dépasser le seuil quand l'image est là, et rester en dessous sinon : "
                 "règle le seuil entre les deux.")

        card = self.card("Quand lancer le son de rechargement ?", parent=tab)
        self.mode_var = tk.StringVar(master=self, value="fire_key")
        for value, text in RELOAD_MODES.items():
            ttk.Radiobutton(card.body, text=text, value=value, variable=self.mode_var,
                            command=self._mode_chosen).pack(anchor="w", pady=px(2))
        self.mode_note = widgets.StatusDot(card.body, "warn", "", wrap=True)

        card = self.card("Réglages de l'analyse", parent=tab,
                         subtitle="À ne changer que si la reconnaissance marche mal.")
        form = Form(card.body)
        form.pack(fill="x")
        cell = form.row("Écran du jeu", "Si tu as plusieurs écrans : le numéro de celui où "
                                        "tourne le jeu (1 = l'écran principal).")
        self.monitor_field = self._number(cell, "monitor_index", low=1, high=8, step=1,
                                          integer=True)
        self.monitor_field.pack(side="left")
        self.monitor_count = ttk.Label(cell, text="", style="Muted.TLabel")
        self.monitor_count.pack(side="left", padx=(px(12), 0))
        cell = form.row("Coups d'œil par seconde",
                        "Combien de fois par seconde l'appli regarde l'écran. Plus haut = plus "
                        "rapide à réagir, mais le PC travaille plus.")
        self._number(cell, "scan_fps", low=2, high=30, step=1, integer=True).pack(anchor="w")
        cell = form.row("Fois de suite avant de compter",
                        "L'image doit être vue ce nombre de fois de suite : ça évite les "
                        "fausses alertes.")
        self._number(cell, "confirm_frames", low=1, high=10, step=1, integer=True,
                     on_change=lambda: app.engine.reload_templates()).pack(anchor="w")

    def _refresh_screen(self) -> None:
        app = self.app
        hotkeys = app.cfg["hotkeys"] if isinstance(app.cfg["hotkeys"], dict) else {}
        key = hotkeys.get("capture", "")
        press = (f"appuie sur {key_label(key)}" if key
                 else f"reviens ici et clique sur « Photo dans {CAPTURE_WAIT} s », puis "
                      "retourne vite dans le jeu")
        steps = [f"En bataille, quand l'image à reconnaître est à l'écran, {press} : l'appli "
                 "prend une photo de ton écran.",
                 "Reviens ici, clique sur « Nouveau modèle… » et entoure l'image avec la souris.",
                 "Retourne en bataille et regarde le score du modèle : il doit dépasser le seuil "
                 "quand l'image est visible."]
        for label, text in zip(self._step_labels, steps):
            label.configure(text=text)
        self.mode_var.set(app.cfg.get("reload_mode", "fire_key")
                          if app.cfg.get("reload_mode") in RELOAD_MODES else "fire_key")
        self._show_capture_state()
        self._fill_templates()
        self._show_mode_note()
        if self._monitors is None and not self._monitors_loading:
            self._monitors_loading = True

            def work() -> int:
                from wt_soundboard import screen

                return int(screen.monitor_count())

            def done(count: int) -> None:
                self._monitors_loading = False
                self._monitors = max(0, int(count))
                self._show_monitors()

            def failed(_exc: BaseException) -> None:
                self._monitors_loading = False
                self._monitors = 0
                self._show_monitors()

            app.run_bg(work, done, failed)
        else:
            self._show_monitors()

    def _show_monitors(self) -> None:
        if not self._ready("screen") or self._monitors is None:
            return
        count = self._monitors
        if count <= 0:
            self.monitor_count.configure(text="(je n'arrive pas à compter tes écrans)")
        elif count == 1:
            self.monitor_count.configure(text="(tu as 1 écran)")
        else:
            self.monitor_count.configure(text=f"(tu as {count} écrans)")
            self.monitor_field.high = max(self.monitor_field.high, count)

    def _mode_chosen(self) -> None:
        self._set_cfg("reload_mode", self.mode_var.get())
        self._show_mode_note()

    def _show_mode_note(self) -> None:
        """Mode « à l'écran » sans modèle de rechargement actif : rien ne partirait."""
        cfg = self.app.cfg
        mode = cfg.get("reload_mode", "fire_key")
        usable = any(isinstance(t, dict) and t.get("kind") in ("appear", "disappear")
                     and t.get("enabled", True) for t in cfg.get("templates", []) or [])
        if mode in ("screen", "both") and not usable:
            self.mode_note.set("warn", "Tu n'as pas de modèle d'image actif pour le rechargement : "
                               + ("aucun son ne partira. Crée un modèle, ou reviens à « Quand je "
                                  "tire »." if mode == "screen" else
                                  "pour l'instant, seul le tir lance le son."))
            if not self.mode_note.winfo_manager():
                self.mode_note.pack(fill="x", pady=(px(10), 0))
        elif self.mode_note.winfo_manager():
            self.mode_note.pack_forget()

    # --- capture d'écran
    def _set_capture_info(self, kind: str, text: str) -> None:
        self._capture_kind, self._capture_info = kind, text
        self._show_capture_state()

    def _show_capture_state(self) -> None:
        if not self._ready("screen"):
            return
        engine = self.app.engine
        if self._capture_info:
            self.capture_dot.set(self._capture_kind, self._capture_info)
        elif getattr(engine, "last_capture", None) is not None:
            size = getattr(engine, "last_capture_size", None) or (0, 0)
            self.capture_dot.set("ok", f"Une photo de ton écran est prête ({size[0]} × {size[1]}).")
        else:
            self.capture_dot.set("off", "Pas encore de photo de ton écran.")
        self.capture_later_button.configure(
            text="Annuler" if self._capture_job is not None else f"Photo dans {CAPTURE_WAIT} s")

    def capture_now(self) -> None:
        """Demande au moteur une photo de l'écran, tout de suite."""
        self._cancel_countdown()
        self._request_capture()

    def capture_later(self) -> None:
        """« Photo dans 5 s » : le temps de revenir dans le jeu. Un second clic annule."""
        if self._capture_job is not None:
            self._cancel_countdown()
            self._set_capture_info("off", "")
            return
        self._capture_left = CAPTURE_WAIT
        self._countdown()

    def _countdown(self) -> None:
        self._capture_job = None
        if self._capture_left <= 0:
            self._request_capture()
            return
        left = self._capture_left
        self._capture_left -= 1
        self._capture_job = self.after(1000, self._countdown)
        self._set_capture_info("busy", f"Photo de l'écran dans {left} s… passe vite sur le jeu !")

    def _cancel_countdown(self) -> None:
        if self._capture_job is not None:
            self.after_cancel(self._capture_job)
            self._capture_job = None

    def _request_capture(self) -> None:
        if self._capture_guard is not None:
            self.after_cancel(self._capture_guard)
        self._capture_guard = self.after(CAPTURE_TIMEOUT_MS, self._capture_failed)
        self._set_capture_info("busy", "Je prends une photo de ton écran…")
        try:
            self.app.engine.request_capture()
        except Exception:  # noqa: BLE001
            log.exception("Capture d'écran impossible")
            self._capture_failed()

    def _capture_failed(self) -> None:
        if self._capture_guard is not None:
            self.after_cancel(self._capture_guard)
            self._capture_guard = None
        text = "La photo de l'écran n'a pas marché. Réessaie dans un instant."
        self._set_capture_info("error", text)
        self.app.toast(text, "error", 6000)

    def _captured(self, payload: Any) -> None:
        """Le moteur a pris la photo (bouton d'ici, ou raccourci pendant le jeu)."""
        if self._capture_guard is not None:
            self.after_cancel(self._capture_guard)
            self._capture_guard = None
        try:
            width, height = int(payload[0]), int(payload[1])
        except (TypeError, ValueError, IndexError):
            width = height = 0
        stamp = time.strftime("%H:%M:%S")
        self._set_capture_info("ok", f"Photo de ton écran prise à {stamp} ({width} × {height}). "
                                     "Clique sur « Nouveau modèle… ».")
        try:
            self.bell()  # le joueur est dans le jeu : un petit son lui dit que c'est fait
        except tk.TclError:
            pass
        self.app.toast("Photo de ton écran prise.", "ok", 6000,
                       action=("Nouveau modèle", self._open_from_toast))

    def _open_from_toast(self) -> None:
        self.app.show_page("settings")
        self.show_tab("screen")
        self.new_template()

    # --- modèles
    def new_template(self) -> None:
        """Ouvre le sélecteur de zone sur la dernière photo de l'écran."""
        app = self.app
        engine = app.engine
        image = getattr(engine, "last_capture", None)
        size = getattr(engine, "last_capture_size", None)
        if image is None or not size:
            hotkeys = app.cfg["hotkeys"] if isinstance(app.cfg["hotkeys"], dict) else {}
            key = hotkeys.get("capture", "")
            how = f"appuie sur {key_label(key)} en jeu, ou " if key else ""
            app.toast(f"Il faut d'abord une photo de ton écran : {how}clique sur « Photo dans "
                      f"{CAPTURE_WAIT} s ».", "warn", 7000)
            return
        if self._region_dialog is not None and not getattr(self._region_dialog, "closed", True):
            self._region_dialog.lift()
            return
        try:
            from wt_soundboard.ui.dialogs import region

            self._region_dialog = region.open_region(app, image, tuple(size),
                                                     on_saved=self._template_saved)
        except Exception:  # noqa: BLE001
            log.exception("Le sélecteur de zone ne s'ouvre pas")
            app.toast("La fenêtre « Nouveau modèle » n'a pas pu s'ouvrir. Reprends une photo de "
                      "l'écran et réessaie. Si ça revient : Aide, « Copier le journal », et "
                      "envoie-le à qui t'aide.", "error", 9000)

    def _template_saved(self, spec: dict) -> None:
        self._set_capture_info("off", "")
        self.app.log(f"Modèle d'image ajouté : {template_text(spec)}.")
        self.app.toast("Modèle d'image enregistré. Regarde son score en bataille.", "ok", 5000)
        if self._ready("screen"):
            self._fill_templates(force=True)
            self._show_mode_note()

    def _templates(self) -> list[dict]:
        return [t for t in (self.app.cfg.get("templates", []) or [])
                if isinstance(t, dict) and isinstance(t.get("id"), str)]

    def _templates_changed(self) -> None:
        self.app.schedule_save()
        self.app.engine.reload_templates()
        self._show_mode_note()

    def _fill_templates(self, force: bool = False) -> None:
        """Une ligne par modèle : actif, ce qu'il fait, seuil, score en direct, aperçu, supprimer."""
        templates = self._templates()
        seen = [f"{t['id']}:{id(t)}:{t.get('kind')}:{t.get('event')}:{t.get('nation')}"
                for t in templates]
        if seen == self._templates_seen and not force:
            for spec in templates:
                row = self._template_rows.get(spec["id"])
                if row is not None:
                    row["enabled"].set(bool(spec.get("enabled", True)))
                    row["threshold"].refresh()
            return
        self._templates_seen = seen
        box = self.templates_box
        for child in box.winfo_children():
            child.destroy()
        self._template_rows.clear()
        if not templates:
            box.pack_forget()
            self.templates_hint.pack_forget()
            if not self.templates_empty.winfo_manager():
                self.templates_empty.pack(fill="x")
            return
        self.templates_empty.pack_forget()
        if not box.winfo_manager():
            box.pack(fill="x")
            self.templates_hint.pack(fill="x", pady=(px(10), 0))
        for i, spec in enumerate(templates):
            tid = spec["id"]
            enabled = tk.BooleanVar(master=box, value=bool(spec.get("enabled", True)))

            def toggled(s: dict = spec, v: tk.BooleanVar = enabled) -> None:
                s["enabled"] = bool(v.get())
                self._templates_changed()
                self._paint_score(s["id"])

            def put(value: float, s: dict = spec) -> None:
                s["threshold"] = round(float(value), 3)
                self._templates_changed()
                self._paint_score(s["id"])

            block = ttk.Frame(box)
            block.pack(fill="x", pady=(px(12) if i else 0, 0))
            ttk.Checkbutton(block, text=widgets.fr(template_text(spec)), variable=enabled,
                            command=toggled).pack(anchor="w")
            line = ttk.Frame(block)
            line.pack(fill="x", pady=(px(4), 0), padx=(px(30), 0))
            ttk.Button(line, text="🗑 Supprimer", style="Small.TButton",
                       command=lambda s=spec: self.delete_template(s)).pack(side="right")
            ttk.Button(line, text="Aperçu", style="Small.TButton",
                       command=lambda s=spec: self.preview_template(s)).pack(
                side="right", padx=(0, px(6)))
            ttk.Label(line, text="Seuil").pack(side="left", padx=(0, px(8)))
            threshold = NumberField(line, get=lambda s=spec: s.get("threshold", 0.8), put=put,
                                    low=0.3, high=0.99, step=0.01, decimals=2, width=5)
            threshold.pack(side="left")
            score = ttk.Label(line, text="", style="Muted.TLabel")
            score.pack(side="left", padx=(px(16), 0))
            self._template_rows[tid] = {"enabled": enabled, "threshold": threshold, "score": score,
                                        "spec": spec, "value": None}
            self._paint_score(tid)

    def _show_scores(self, scores: dict) -> None:
        for tid, value in scores.items():
            row = self._template_rows.get(tid)
            if row is None:
                continue
            try:
                row["value"] = float(value)
            except (TypeError, ValueError):
                continue
            self._paint_score(tid)

    def _paint_score(self, tid: str) -> None:
        """Score en direct d'un modèle, avec ce qu'il veut dire."""
        row = self._template_rows.get(tid)
        if row is None:
            return
        value, spec = row["value"], row["spec"]
        if not spec.get("enabled", True):
            text, style = "Éteint", "Muted.TLabel"
        elif value is None:
            text, style = "Score : pas encore mesuré", "Muted.TLabel"
        else:
            try:
                reached = value >= float(spec.get("threshold", 0.8))
            except (TypeError, ValueError):
                reached = False
            text = f"Score : {format_number(value, 2)} · " + ("image vue" if reached
                                                              else "image pas vue")
            style = "Ok.TLabel" if reached else "Muted.TLabel"
        label = row["score"]
        if str(label.cget("text")) != text:
            label.configure(text=text)
        if str(label.cget("style")) != style:
            label.configure(style=style)

    def preview_template(self, spec: dict) -> None:
        """Bouton « Aperçu » : montre l'image du modèle, agrandie."""
        try:
            from wt_soundboard.ui.dialogs import region

            region.open_preview(self.app, spec)
        except Exception:  # noqa: BLE001
            log.exception("Aperçu du modèle impossible")
            self.app.toast("Impossible de montrer l'image de ce modèle.", "error", 6000)

    def delete_template(self, spec: dict) -> None:
        """Bouton « Supprimer » : enlève le modèle et son image (après confirmation)."""
        app = self.app
        if not widgets.confirm(self, "Supprimer le modèle",
                               f"Supprimer ce modèle d'image ?\n\n« {template_text(spec)} »",
                               ok_text="Supprimer", danger=True):
            return
        templates = app.cfg.get("templates", []) or []
        app.cfg["templates"] = [t for t in templates
                                if not (isinstance(t, dict) and t.get("id") == spec.get("id"))]
        try:
            path = app.cfg.resolve(str(spec.get("file", "")))
            if path.is_file() and path.suffix.lower() == ".png":
                path.unlink()
        except OSError as exc:  # l'image reste sur le disque : sans gravité
            log.warning("Image du modèle non effacée : %s", exc)
        self._templates_changed()
        self._fill_templates(force=True)
        app.toast("Modèle d'image supprimé.", "info")

    # ================================================================ fermeture
    def on_close(self) -> None:
        for name in ("_restart_job", "_restart_guard", "_check_guard", "_capture_job",
                     "_capture_guard"):
            job = getattr(self, name, None)
            if job is not None:
                try:
                    self.after_cancel(job)
                except tk.TclError:
                    pass
                setattr(self, name, None)


__all__ = ["SettingsPage", "NumberField", "Form", "device_choices", "format_number",
           "parse_number", "plain", "template_text", "TABS", "AUTO"]
