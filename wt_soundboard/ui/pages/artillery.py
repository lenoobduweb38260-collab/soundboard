"""Page « Artillerie » : calcul de tir pour Hell Let Loose (distance -> millièmes).

Que du calcul et de l'affichage : cette page n'envoie ni touche ni clic au jeu.
Clés de config (créées ici) : ``arty_gun``, ``arty_distance``, ``arty_tilt``, ``arty_height``,
``arty_scale``, ``arty_map_gun``, ``arty_overlay``, ``arty_overlay_pos``, ``arty_overlay_ok`` (vrai une
fois que le joueur a lu l'avertissement de la mini-fenêtre et l'a allumée quand même), et les raccourcis
``hotkeys.arty_map`` (aucune touche d'office) et ``hotkeys.arty_quick`` (aucun).
"""

from __future__ import annotations

import math
import re
import tkinter as tk
from tkinter import ttk
from typing import Any

from wt_soundboard import artillery
from wt_soundboard.ui import theme, widgets
from wt_soundboard.ui.dialogs import mapmeasure
from wt_soundboard.ui import overlay as overlay_mod
from wt_soundboard.ui.overlay import Overlay
from wt_soundboard.ui.pages.base import Page
from wt_soundboard.ui.theme import px

MAX_DISTANCE = 3000
HIDE_DELAY_MS = 280  # le temps que nos fenêtres disparaissent de l'écran avant la photo
QUICK_AFTER_ASK_MS = 300  # après la question : Windows rend d'abord le clavier à l'appli
TEST_SHOT_BELOW_M = 300.0
TABLE_COLUMNS = 4

KIND_LABELS = {"fixe": "Artillerie fixe", "spa": "Canon automoteur"}
TILT_HELP = ("Lis le nombre rouge dans ton viseur et tape-le tel quel. Nez du char vers le "
             "haut : positif. Vers le bas : négatif (−12). À plat : 0.")
HEIGHT_HELP = "Cible plus haute que toi : positif. Plus basse : négatif. Tu ne sais pas : 0."
MAP_HELP = ("Ouvre ta carte dans le jeu, puis appuie sur {key} (ou clique sur le bouton). "
            "L'appli prend une photo de ton écran : tu cliques sur ta pièce, puis sur la cible. "
            "Le jeu doit être en « fenêtré sans bordure ».")
MAP_HELP_NO_KEY = ("Ouvre ta carte dans le jeu, puis clique sur « Mesurer sur la carte ». L'appli "
                   "prend une photo de ton écran : tu cliques sur ta pièce, puis sur la cible. "
                   "Le jeu doit être en « fenêtré sans bordure ». "
                   "Choisis une touche ci-dessus pour le faire sans quitter le jeu.")
MAP_DEFAULT_KEY = ""  # aucune touche d'office (voir _free_default_key)
OLD_MAP_KEY = "f4"  # touche mise d'office par les versions 2.0.0 à 2.1.0
OLD_F4_DONE = "arty_map_f4_dropped"
OLD_F4_LOG = ("Artillerie : F4 n'ouvre plus « Mesurer sur la carte » d'office. "
              "Choisis ta touche dans la page Artillerie si tu t'en sers.")
# (message court montré une fois au lancement : personne ne lit le journal d'activité)
OLD_F4_TOAST = ("Artillerie : F4 n'ouvre plus « Mesurer sur la carte ». Si tu t'en servais, "
                "choisis ta touche dans la page Artillerie.")
OLD_F4_TOAST_MS = 8000
MAP_HONEST = "L'appli ne lit pas le ping toute seule : tu cliques dessus."
GRID_COARSE = ("Sans sous-case, ça peut être faux de 150 m ou plus. Ajoute la sous-case "
               "(par exemple E5-7) ou mesure sur la carte.")
GRID_ONE_SUB = ("Avec une seule sous-case, c'est juste à 50 m près environ. Pour viser juste, "
                "ajoute un 2e chiffre (par exemple E5-7-3) ou mesure sur la carte.")
# marge d'erreur de la mesure par cases selon la plus grosse des deux cases (pièce et cible
# n'importe où dans leur case : 95 % des cas, d'après 200 000 tirages au hasard)
GRID_MARGINS = ((150.0, "peut être faux de 150 m ou plus"), (50.0, "à 50 m près"),
                (0.0, "à 20 m près"))
OVERLAY_HELP = ("Une petite fenêtre reste par-dessus le jeu avec ta pièce, la distance et les "
                "millièmes. Tu peux la glisser où tu veux. Ça marche si le jeu est en "
                "« fenêtré sans bordure ».")
OVERLAY_RISK = ("Attention : dans Hell Let Loose, des joueurs ont été bannis pour toujours à cause "
                "d'un calculateur affiché par-dessus le jeu. Si tu ne veux prendre aucun risque, "
                "laisse cette mini-fenêtre éteinte. Fais ton calcul dans l'appli, avec Alt+Tab "
                "ou sur un autre écran.")
OVERLAY_RISK_TITLE = "Allumer la mini-fenêtre ?"
OVERLAY_RISK_ASK = OVERLAY_RISK + "\n\nTu veux l'allumer quand même ?"
OVERLAY_RISK_OK = "Allumer quand même"
OVERLAY_TURNED_OFF = ("J'ai éteint la mini-fenêtre : lis l'avertissement ci-dessous avant de la "
                      "rallumer.")
QUICK_HELP = ("Saisie rapide : en jeu, appuie sur cette touche, tape la distance, puis Entrée. "
              "Le clavier revient au jeu tout seul.")
DISCLAIMER = ("Calcul valable pour Hell Let Loose. Les chiffres viennent de calculateurs faits "
              "par des joueurs : rien n'a été vérifié dans le jeu. Fais un tir d'essai et corrige.")
RESULT_TITLE = "Règle ton viseur sur"
IMPOSSIBLE_TITLE = "Tir impossible"
NO_KEYS = "Cette page ne fait que calculer : elle n'appuie sur aucune touche à ta place."
NO_SEAT_SWITCH = ("Seul à la pièce ? L'appli ne change pas de place pour toi, car le jeu peut "
                  "interdire qu'un programme appuie sur les touches. Change de place toi-même.")


def gun_short_label(gun: artillery.Gun) -> str:
    """« Artillerie fixe » ou « Canon automoteur — KV-2 » (la faction est dans l'autre liste)."""
    if gun.kind == "fixe":
        return KIND_LABELS["fixe"]
    return gun.label


def parse_number(text: Any) -> float:
    """« −12 », « 12,5 », « +5 », vide = 0. Illisible : NaN (``artillery.solve`` dit alors quoi faire)."""
    cleaned = str(text).strip().replace("\u2212", "-").replace(",", ".").replace(" ", "")
    if not cleaned:
        return 0.0
    try:
        value = float(cleaned)
    except ValueError:
        return math.nan
    return value if math.isfinite(value) else math.nan


def keep_units(text: str) -> str:
    """« 334 m » ne doit pas être coupé en fin de ligne : espace insécable avant l'unité."""
    return re.sub(r"(\d) m\b", "\\1\u00a0m", text)


def show_number(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "0"
    if not math.isfinite(number):
        return "0"
    return str(int(number)) if number == int(number) else f"{number:g}".replace(".", ",")


class ArtilleryPage(Page):
    key = "artillery"
    title = "Artillerie"
    icon = "◎"
    subtitle = "Pour Hell Let Loose : donne la distance, l'appli te dit quoi régler sur ton viseur."

    # ================================================================ construction
    def build(self) -> None:
        app = self.app
        self._built = False  # les rappels de la config attendent que tout soit construit
        self.overlay: Overlay | None = None
        self.measure: mapmeasure.MapMeasure | None = None
        self.solution: artillery.Solution | None = None
        self.distance: float | None = None  # distance lue dans le champ (None : illisible)
        self._capturing = False
        self._keys_muted = False  # raccourcis suspendus pendant la saisie rapide
        self._app_hidden = False
        self._hide_job: str | None = None
        self._quick_wait_job: str | None = None
        # Windows : la fenêtre (le jeu) qui avait le clavier avant la question de la mini-fenêtre
        self._give_back_to: int | None = None
        self._table_gun = ""
        self._table_cells: list[tuple[int, ttk.Label, ttk.Label]] = []
        self._table_mark: int | None = None
        self._measured: int | None = None  # distance venue d'une mesure (cases, carte)

        # --- variables liées à la config
        self.gun_var = app.var("arty_gun", default="fixe_us", on_change=self._gun_changed)
        if self.gun_var.get() not in artillery.GUNS:
            self.gun_var.set("fixe_us")
        self.distance_var = app.var("arty_distance", default=400, transform=self._to_metres,
                                    show=show_number)
        self.tilt_var = app.var("arty_tilt", default=0.0, transform=self._to_stored_number,
                                show=show_number)
        self.height_var = app.var("arty_height", default=0.0, transform=self._to_stored_number,
                                  show=show_number)
        self.overlay_var = app.var("arty_overlay", tk.BooleanVar, default=False,
                                   on_change=self._apply_overlay)
        self._overlay_turned_off = False
        if self.overlay_var.get() and app.cfg.get("arty_overlay_ok") is not True:
            # allumée avant l'avertissement (version d'avant) : éteinte, le joueur choisit en sachant
            self._overlay_turned_off = True
            self.overlay_var.set(False)
            app.log("Artillerie : mini-fenêtre éteinte (avertissement pas encore lu).")
        self._asking_overlay = False
        self._drop_old_f4()
        self.map_key = app.var("hotkeys.arty_map", default=self._free_default_key(),
                               on_change=self._refresh_map_card)
        self.quick_key = app.var("hotkeys.arty_quick", default="")
        app.hotkey_labels["arty_map"] = "Mesurer sur la carte (artillerie)"
        app.hotkey_labels["arty_quick"] = "Saisie rapide de la distance (artillerie)"
        self._setting_distance = False
        self.distance_var.trace_add("write", lambda *_a: self._distance_written())
        for variable in (self.tilt_var, self.height_var):
            variable.trace_add("write", lambda *_a: self.refresh())

        top = ttk.Frame(self.body)
        top.pack(fill="x")
        top.columnconfigure(0, weight=6, uniform="arty")
        top.columnconfigure(1, weight=5, uniform="arty")
        left, right = ttk.Frame(top), ttk.Frame(top)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, px(7)))
        right.grid(row=0, column=1, sticky="nsew", padx=(px(7), 0))
        self._build_gun_card(left)
        self._build_result_card(right)
        self._build_map_card()
        self._build_grid_card()
        self._build_table_card()
        self._build_overlay_card()
        self._build_footer()
        self._built = True

        self._select_gun(self.gun_var.get())
        self.refresh()
        self._refresh_map_card()
        self.after_idle(self._apply_overlay)

    def _build_gun_card(self, parent: tk.Misc) -> None:
        card = self.card("Ta pièce et la distance", parent=parent)
        self.gun_card = card
        body = card.body
        ttk.Label(body, text="Faction", style="Muted.TLabel").pack(anchor="w")
        self.faction_var = tk.StringVar(master=self)
        self.faction_box = ttk.Combobox(body, textvariable=self.faction_var, state="readonly",
                                        values=list(artillery.FACTIONS.values()))
        self.faction_box.pack(fill="x", pady=(px(2), px(8)))
        self.faction_box.bind("<<ComboboxSelected>>", lambda _e: self._faction_picked(), add="+")
        ttk.Label(body, text="Pièce", style="Muted.TLabel").pack(anchor="w")
        self.piece_var = tk.StringVar(master=self)
        self.piece_box = ttk.Combobox(body, textvariable=self.piece_var, state="readonly")
        self.piece_box.pack(fill="x", pady=(px(2), 0))
        self.piece_box.bind("<<ComboboxSelected>>", lambda _e: self._piece_picked(), add="+")
        self.range_label = widgets.WrapLabel(body, text="", style="Small.TLabel")
        self.range_label.pack(fill="x", pady=(px(6), 0))

        ttk.Label(body, text="Distance de la cible", style="Strong.TLabel").pack(
            anchor="w", pady=(px(14), px(4)))
        row = ttk.Frame(body)
        row.pack(fill="x")
        self.distance_entry = ttk.Entry(row, textvariable=self.distance_var, width=7,
                                        font=theme.font("title"), justify="center")
        self.distance_entry.pack(side="left")
        ttk.Label(row, text="mètres", style="Muted.TLabel").pack(side="left", padx=(px(8), 0))
        row = ttk.Frame(body)
        row.pack(fill="x", pady=(px(8), 0))
        self.step_buttons: dict[int, ttk.Button] = {}
        for i, step in enumerate((-10, -1, 1, 10)):
            text = f"−{abs(step)}" if step < 0 else f"+{step}"
            button = ttk.Button(row, text=text, width=4, command=lambda s=step: self.nudge(s))
            button.pack(side="left", padx=(0 if i == 0 else px(6), 0))
            self.step_buttons[step] = button

        # canon automoteur seulement : pente du char et hauteur de la cible
        self.spa_box = ttk.Frame(body)
        ttk.Frame(self.spa_box, style="Line.TFrame", height=1).pack(fill="x", pady=(px(14), px(10)))
        ttk.Label(self.spa_box, text="Nombre rouge du viseur (pente du terrain)",
                  style="Strong.TLabel").pack(anchor="w")
        self.tilt_entry = ttk.Entry(self.spa_box, textvariable=self.tilt_var, width=8)
        self.tilt_entry.pack(anchor="w", pady=(px(4), px(2)))
        widgets.WrapLabel(self.spa_box, text=TILT_HELP, style="Small.TLabel").pack(fill="x")
        ttk.Label(self.spa_box, text="Différence de hauteur (m)",
                  style="Strong.TLabel").pack(anchor="w", pady=(px(10), 0))
        self.height_entry = ttk.Entry(self.spa_box, textvariable=self.height_var, width=8)
        self.height_entry.pack(anchor="w", pady=(px(4), px(2)))
        widgets.WrapLabel(self.spa_box, text=HEIGHT_HELP, style="Small.TLabel").pack(fill="x")

    def _build_result_card(self, parent: tk.Misc) -> None:
        card = self.card(RESULT_TITLE, parent=parent)
        self.result_card = card
        body = card.body
        row = ttk.Frame(body)
        row.pack(fill="x")
        # (tk.Label : la couleur change avec le résultat ; repeint au changement de thème)
        self.mil_label = tk.Label(row, text="—", font=theme.font("huge"), borderwidth=0,
                                  background=theme.colors["bg"], foreground=theme.colors["fg"])
        self.mil_label.pack(side="left")
        self.unit_label = ttk.Label(row, text="millièmes", style="Muted.TLabel")
        self.unit_label.pack(side="left", anchor="s", padx=(px(10), 0), pady=(0, px(12)))
        self.mil_label.bind("<<ThemeChanged>>", lambda _e: self._paint_result(), add="+")
        self.for_label = widgets.WrapLabel(body, text="", style="Muted.TLabel")
        self.for_label.pack(fill="x")
        self.message_label = widgets.WrapLabel(body, text="", style="Error.TLabel")
        self.flight_label = widgets.WrapLabel(body, text="", style="Muted.TLabel")
        self.advice_label = widgets.WrapLabel(body, text="", style="Warn.TLabel")
        self.note_label = widgets.WrapLabel(body, text="", style="Small.TLabel")
        self.note_label.pack(fill="x", pady=(px(10), 0))

    def _build_map_card(self) -> None:
        card = self.card("Depuis la carte")
        self.map_card = card
        body = card.body
        row = ttk.Frame(body)
        row.pack(fill="x")
        self.map_button = ttk.Button(row, text="Mesurer sur la carte", style="Big.Accent.TButton",
                                     command=lambda: self.measure_on_map(hide_app=True))
        self.map_button.pack(side="left")
        keys = ttk.Frame(row)
        keys.pack(side="left", fill="x", expand=True, padx=(px(18), 0))
        ttk.Label(keys, text="Raccourci en jeu").pack(side="left", padx=(0, px(10)))
        self.map_picker = widgets.KeyPicker(keys, self.app, self.map_key)
        self.map_picker.pack(side="left", fill="x", expand=True)
        self.map_help = widgets.WrapLabel(body, text=MAP_HELP_NO_KEY, style="Muted.TLabel")
        self.map_help.pack(fill="x", pady=(px(10), 0))
        widgets.WrapLabel(body, text=MAP_HONEST).pack(fill="x", pady=(px(2), 0))
        row = ttk.Frame(body)
        row.pack(fill="x", pady=(px(10), 0))
        self.scale_dot = widgets.StatusDot(row, "off", "", wrap=True)
        self.scale_dot.pack(side="left", fill="x", expand=True)
        self.rescale_button = ttk.Button(
            row, text="Refaire l'échelle", style="Small.TButton",
            command=lambda: self.measure_on_map(hide_app=True, force_scale=True))
        self.rescale_button.pack(side="right", padx=(px(10), 0))
        self.map_error = widgets.WrapLabel(body, text="", style="Error.TLabel")

    def _build_grid_card(self) -> None:
        card = self.card("Par cases", subtitle="Sans la carte sous les yeux : donne ta case et "
                                               "celle de la cible, par exemple E5-7.")
        self.grid_card = card
        body = card.body
        row = ttk.Frame(body)
        row.pack(fill="x")
        ttk.Label(row, text="Ma case").pack(side="left")
        self.my_cell = tk.StringVar(master=self)
        self.my_cell_entry = ttk.Entry(row, textvariable=self.my_cell, width=8)
        self.my_cell_entry.pack(side="left", padx=(px(8), px(18)))
        ttk.Label(row, text="Case cible").pack(side="left")
        self.target_cell = tk.StringVar(master=self)
        self.target_cell_entry = ttk.Entry(row, textvariable=self.target_cell, width=8)
        self.target_cell_entry.pack(side="left", padx=(px(8), px(18)))
        self.grid_button = ttk.Button(row, text="Calculer la distance", command=self.use_cells)
        self.grid_button.pack(side="left")
        for entry in (self.my_cell_entry, self.target_cell_entry):
            entry.bind("<Return>", lambda _e: self.use_cells(), add="+")
        self.grid_result = widgets.WrapLabel(body, text="", style="Ok.TLabel")
        self.grid_warning = widgets.WrapLabel(body, text="", style="Warn.TLabel")
        self.grid_error = widgets.WrapLabel(body, text="", style="Error.TLabel")
        widgets.WrapLabel(body, style="Small.TLabel",
                          text="Une case fait 200 m. La sous-case se compte comme un pavé "
                               "numérique : 7 8 9 en haut, 1 2 3 en bas.").pack(
            fill="x", pady=(px(8), 0), side="bottom")

    def _build_table_card(self) -> None:
        card = self.card("Aide-mémoire", subtitle="")
        self.table_card = card
        self.table_box = ttk.Frame(card.body)
        self.table_box.pack(fill="x")

    def _build_overlay_card(self) -> None:
        card = self.card("Mini-fenêtre par-dessus le jeu")
        self.overlay_card = card
        body = card.body
        # (l'interrupteur a sa propre variable : la mini-fenêtre ne s'allume qu'après la question)
        self.overlay_switch = tk.BooleanVar(master=self, value=bool(self.overlay_var.get()))
        self.overlay_check = ttk.Checkbutton(body, text="Garder le résultat au-dessus du jeu",
                                             style="Switch.TCheckbutton",
                                             variable=self.overlay_switch,
                                             command=self._overlay_switched)
        self.overlay_check.pack(anchor="w")
        self.overlay_off_label = widgets.WrapLabel(body, text=OVERLAY_TURNED_OFF, style="Warn.TLabel")
        if self._overlay_turned_off:
            self.overlay_off_label.pack(fill="x", pady=(px(6), 0))
        self.overlay_risk = widgets.WrapLabel(body, text=OVERLAY_RISK, style="Warn.TLabel")
        self.overlay_risk.pack(fill="x", pady=(px(6), 0))
        widgets.WrapLabel(body, text=OVERLAY_HELP, style="Muted.TLabel").pack(
            fill="x", pady=(px(6), 0))
        row = ttk.Frame(body)
        row.pack(fill="x", pady=(px(12), 0))
        ttk.Label(row, text="Touche de saisie rapide").pack(side="left", padx=(0, px(10)))
        self.quick_picker = widgets.KeyPicker(row, self.app, self.quick_key)
        self.quick_picker.pack(side="left", fill="x", expand=True)
        widgets.WrapLabel(body, text=QUICK_HELP, style="Small.TLabel").pack(
            fill="x", pady=(px(6), 0))
        row = ttk.Frame(body)
        row.pack(fill="x", pady=(px(8), 0))
        self.quick_button = ttk.Button(row, text="Essayer la saisie rapide", style="Small.TButton",
                                       command=self.quick_entry)
        self.quick_button.pack(side="left")
        self.overlay_reset = ttk.Button(row, text="Remettre la mini-fenêtre en haut à droite",
                                        style="Small.TButton", command=self.reset_overlay)
        self.overlay_reset.pack(side="left", padx=(px(8), 0))

    def _build_footer(self) -> None:
        box = ttk.Frame(self.body)
        box.pack(fill="x", pady=(0, px(8)))
        widgets.WrapLabel(box, text=DISCLAIMER, style="Muted.TLabel").pack(fill="x")
        widgets.WrapLabel(box, text=NO_KEYS, style="Muted.TLabel").pack(fill="x", pady=(px(2), 0))
        widgets.WrapLabel(box, text=NO_SEAT_SWITCH, style="Muted.TLabel").pack(
            fill="x", pady=(px(2), 0))
        # (le détail : licences, versions du jeu… est dans artillery.SOURCES et le README)
        widgets.WrapLabel(box, text=artillery.SOURCE_SHORT, style="Small.TLabel").pack(
            fill="x", pady=(px(8), 0))

    def _free_default_key(self) -> str:
        """Aucune touche d'office pour « Mesurer sur la carte » : le joueur la choisit.

        Cette fenêtre couvre tout l'écran et prend les clics : une touche donnée d'office (F4
        jusqu'à la 2.1.0) l'ouvrait en pleine partie de War Thunder chez qui ne joue pas à Hell
        Let Loose. Le F4 rangé par ces versions est enlevé une fois (voir ``_drop_old_f4``).
        """
        return ""

    def _drop_old_f4(self) -> None:
        """Enlève une fois le F4 qu'avaient mis d'office les versions 2.0.0 à 2.1.0."""
        cfg = self.app.cfg
        if cfg.get(OLD_F4_DONE):
            return
        cfg[OLD_F4_DONE] = True
        hotkeys = cfg.get("hotkeys")
        if isinstance(hotkeys, dict) and str(hotkeys.get("arty_map", "")).lower() == OLD_MAP_KEY:
            hotkeys["arty_map"] = ""
            self.app.log(OLD_F4_LOG)
            # (après le premier affichage : le message arrive quand la fenêtre est là)
            self.after_idle(lambda: self.app.toast(OLD_F4_TOAST, "warn", OLD_F4_TOAST_MS))

    # ================================================================ valeurs
    @staticmethod
    def _to_metres(text: Any) -> int:
        """Champ de distance -> mètres entiers rangés dans la config (ValueError : rien n'est rangé)."""
        try:
            metres = artillery.parse_distance(str(text))
        except ValueError:
            if parse_number(text) != 0.0 or not str(text).strip():
                raise
            metres = 0.0  # « 0 » se range (le calcul dira qu'il faut plus que zéro)
        if not math.isfinite(metres):
            raise ValueError("distance illisible")
        return int(round(max(0.0, min(float(MAX_DISTANCE), metres))))

    @staticmethod
    def _to_stored_number(text: Any) -> float:
        value = parse_number(text)
        if math.isnan(value):
            raise ValueError("nombre illisible")
        return max(-9999.0, min(9999.0, value))

    def gun(self) -> artillery.Gun:
        return artillery.GUNS.get(self.gun_var.get()) or artillery.GUNS["fixe_us"]

    def set_distance(self, metres: float, measured: bool = False) -> None:
        """Range une distance (carte, cases, saisie rapide, boutons) : tout se recalcule.

        ``measured`` : elle vient d'une mesure (cases, carte). Tout au bout de la portée, une mesure
        peut dépasser un peu (cartes de 1 984 m) : ``artillery.solve(..., measured=True)``.
        """
        try:
            value = int(round(max(0.0, min(float(MAX_DISTANCE), float(metres)))))
        except (TypeError, ValueError, OverflowError):
            return
        self._measured = value if measured else None
        self._setting_distance = True
        try:
            self.distance_var.set(str(value))
        finally:
            self._setting_distance = False

    def _distance_written(self) -> None:
        if not self._setting_distance:
            self._measured = None  # tapée à la main : plus une mesure
        self.refresh()

    def nudge(self, step: int) -> None:
        """Boutons −10 / −1 / +1 / +10."""
        try:
            current = artillery.parse_distance(self.distance_var.get())
        except ValueError:
            current = float(self.app.cfg.get("arty_distance", 0) or 0)
        self.set_distance(max(0.0, round(current) + step))

    # ================================================================ pièce
    def _guns_of(self, faction: str) -> list[artillery.Gun]:
        return [g for g in artillery.GUNS.values() if g.faction == faction]

    def _select_gun(self, key: str) -> None:
        """Met les deux listes d'accord avec la pièce ``key``."""
        gun = artillery.GUNS.get(key) or artillery.GUNS["fixe_us"]
        self.faction_var.set(artillery.FACTIONS[gun.faction])
        self.piece_box.configure(values=[gun_short_label(g) for g in self._guns_of(gun.faction)])
        self.piece_var.set(gun_short_label(gun))
        if gun.needs_tilt:
            if not self.spa_box.winfo_manager():
                self.spa_box.pack(fill="x")
        elif self.spa_box.winfo_manager():
            self.spa_box.pack_forget()
        lo, hi = math.ceil(gun.min_m), math.floor(gun.max_m)
        flat = " sur terrain plat" if gun.needs_tilt else ""
        self.range_label.configure(text=f"Tire entre {lo} et {mapmeasure.format_metres(hi)}{flat}.")
        self._fill_table(gun)

    def _faction_picked(self) -> None:
        label = self.faction_var.get()
        faction = next((k for k, v in artillery.FACTIONS.items() if v == label), "us")
        guns = self._guns_of(faction)
        if guns and self.gun().faction != faction:
            self.gun_var.set(guns[0].key)  # l'artillerie fixe de la faction
        self.faction_box.selection_clear()

    def _piece_picked(self) -> None:
        label = self.piece_var.get()
        for gun in self._guns_of(self.gun().faction):
            if gun_short_label(gun) == label:
                self.gun_var.set(gun.key)
                break
        self.piece_box.selection_clear()

    def _gun_changed(self) -> None:
        if not self._built:
            return
        if self.gun_var.get() not in artillery.GUNS:
            self.gun_var.set("fixe_us")
            return
        self._select_gun(self.gun_var.get())
        self.refresh()

    # ================================================================ calcul et affichage
    def refresh(self) -> None:
        """Relit les champs, recalcule et met à jour le résultat, l'aide-mémoire et la mini-fenêtre."""
        if not self._built:
            return
        gun = self.gun()
        tilt = parse_number(self.tilt_var.get()) if gun.needs_tilt else 0.0
        height = parse_number(self.height_var.get()) if gun.needs_tilt else 0.0
        try:
            self.distance = artillery.parse_distance(self.distance_var.get())
            measured = self._measured is not None and self.distance == self._measured
            sol = artillery.solve(gun.key, self.distance, tilt_mil=tilt, height_diff_m=height,
                                  measured=measured)
        except ValueError as exc:  # champ vide ou illisible : phrase en français d'artillery
            self.distance = None
            sol = artillery.Solution(None, None, False, str(exc), gun.min_m, gun.max_m, None)
        self.solution = sol
        ok = sol.in_range and sol.mil_rounded is not None
        self.mil_label.configure(text=str(sol.mil_rounded) if ok else "—")
        self._paint_result()
        if ok:
            self.unit_label.pack(side="left", anchor="s", padx=(px(10), 0), pady=(0, px(12)))
        else:
            self.unit_label.pack_forget()
        where = f"{mapmeasure.format_metres(self.distance)} avec : " if self.distance else ""
        self.for_label.configure(text=f"Pour {where}{gun.label}." if where else gun.label + ".")
        self.result_card.set_status(None if ok and not sol.message else "warn" if ok else "error")
        self.result_card.set_title(RESULT_TITLE if ok else IMPOSSIBLE_TITLE)

        advice = ""
        if ok and not sol.approx and gun.kind == "spa" and self.distance is not None \
                and self.distance < TEST_SHOT_BELOW_M:  # (approx : le message le dit déjà)
            other = artillery.second_opinion(gun.key, self.distance, tilt_mil=tilt)
            if other is not None and other != sol.mil_rounded:
                advice = (f"À moins de 300 m, un autre calculateur donne {other}. "
                          "Fais un tir d'essai et corrige.")
            else:
                advice = ("À moins de 300 m, les calculateurs ne sont pas d'accord entre eux : "
                          "fais un tir d'essai et corrige.")
        flight = ""
        if ok and sol.flight_s is not None and math.isfinite(sol.flight_s):
            seconds = max(1, int(round(sol.flight_s)))
            flight = f"Temps de vol : environ {seconds} seconde{'s' if seconds > 1 else ''}."
        self.message_label.configure(style="Warn.TLabel" if ok else "Error.TLabel")
        for label, text in ((self.message_label, sol.message), (self.flight_label, flight),
                            (self.advice_label, advice)):
            label.pack_forget()
            if text:
                label.configure(text=keep_units(text))
                label.pack(fill="x", pady=(px(6), 0), before=self.note_label)
        # (la note d'une pièce fixe parle « de ce nombre » : inutile quand il n'y en a pas)
        self.note_label.configure(text=artillery.gun_note(gun, tilt) if ok or gun.needs_tilt else "")
        self._mark_table()
        self._update_overlay()

    def _paint_result(self) -> None:
        sol = self.solution
        colors = theme.colors
        ok = sol is not None and sol.in_range
        color = colors["error"] if not ok else colors["warn"] if sol and sol.message else colors["fg"]
        self.mil_label.configure(background=colors["bg"], foreground=color)

    # ================================================================ aide-mémoire
    def _fill_table(self, gun: artillery.Gun) -> None:
        if self._table_gun == gun.key:
            return
        self._table_gun = gun.key
        for child in self.table_box.winfo_children():
            child.destroy()
        self._table_cells = []
        self._table_mark = None
        rows = artillery.table(gun.key, step=50)
        flat = " Sur terrain plat, cible à la même hauteur." if gun.needs_tilt else ""
        self.table_card.set_subtitle(f"{gun.label} : distance → millièmes, tous les 50 m.{flat}")
        if not rows:
            ttk.Label(self.table_box, text="Pas de tableau pour cette pièce.",
                      style="Muted.TLabel").pack(anchor="w")
            return
        per_column = math.ceil(len(rows) / TABLE_COLUMNS)
        for col in range(TABLE_COLUMNS):
            self.table_box.columnconfigure(col * 3 + 2, weight=1)
        for index, (metres, mil) in enumerate(rows):
            col, row = divmod(index, per_column)
            left = ttk.Label(self.table_box, text=mapmeasure.format_metres(metres), anchor="e",
                             style="Muted.TLabel", width=7)
            left.grid(row=row, column=col * 3, sticky="e", pady=px(1))
            right = ttk.Label(self.table_box, text=str(mil), anchor="w", width=5)
            right.grid(row=row, column=col * 3 + 1, sticky="w", padx=(px(10), 0), pady=px(1))
            self._table_cells.append((metres, left, right))

    def _mark_table(self) -> None:
        """Met en avant la ligne de l'aide-mémoire la plus proche de la distance tapée."""
        best: int | None = None
        if self.distance is not None and self.solution is not None and self.solution.in_range:
            near = min(self._table_cells, key=lambda cell: abs(cell[0] - self.distance),
                       default=None)
            if near is not None and abs(near[0] - self.distance) <= 25:
                best = near[0]
        if best == self._table_mark:
            return
        self._table_mark = best
        for metres, left, right in self._table_cells:
            marked = metres == best
            left.configure(style="Accent.TLabel" if marked else "Muted.TLabel")
            right.configure(style="Accent.TLabel" if marked else "TLabel")

    # ================================================================ par cases
    def use_cells(self) -> None:
        """Bouton « Calculer la distance » : deux cases -> distance, reportée en haut."""
        mine, target = self.my_cell.get(), self.target_cell.get()
        for label in (self.grid_result, self.grid_warning, self.grid_error):
            label.pack_forget()
        try:
            for name, text in (("Ma case", mine), ("Case cible", target)):
                try:
                    artillery.parse_grid(text)
                except ValueError as exc:
                    text = str(exc)
                    raise ValueError(f"{name} : {text[:1].lower()}{text[1:]}") from exc
            metres = artillery.grid_distance(mine, target)
            biggest = max(artillery.grid_cell_size(mine), artillery.grid_cell_size(target))
        except ValueError as exc:
            self.grid_error.configure(text=str(exc))
            self.grid_error.pack(fill="x", pady=(px(8), 0))
            return
        self.set_distance(metres, measured=True)
        # (la distance reportée en haut reste au mètre : c'est elle qui donne les millièmes)
        margin = next(text for size, text in GRID_MARGINS if biggest >= size)
        self.grid_result.configure(
            text=keep_units(f"Distance : environ {mapmeasure.format_metres(metres)} ({margin}). "
                            "C'est reporté en haut de la page."))
        self.grid_result.pack(fill="x", pady=(px(8), 0))
        warning = GRID_COARSE if biggest >= artillery.GRID_SQUARE_M - 1e-6 else \
            GRID_ONE_SUB if biggest >= artillery.GRID_SQUARE_M / 3 - 1e-6 else ""
        if warning:
            self.grid_warning.configure(text=warning)
            self.grid_warning.pack(fill="x", pady=(px(4), 0))

    # ================================================================ mesure sur la carte
    def _refresh_map_card(self) -> None:
        if not self._built:
            return
        key = self.map_key.get()
        name = widgets.key_label(key) if key else ""
        self.map_help.configure(text=MAP_HELP.format(key=name) if name else MAP_HELP_NO_KEY)
        scale = self.app.cfg.get("arty_scale")
        try:
            side = artillery.GRID_SQUARE_M / float(scale["m_per_px"])
            width, height = (int(v) for v in scale["screen"])
            if not (math.isfinite(side) and side > 0):
                raise ValueError
        except (TypeError, KeyError, ValueError, IndexError, ZeroDivisionError, OverflowError):
            self.scale_dot.set("off", "Échelle pas encore réglée : on te la demandera au "
                                      "premier essai (un trait sur une ligne de la grille).")
            self.rescale_button.state(["disabled"])
            return
        self.scale_dot.set("ok", f"Échelle réglée pour un écran {width} × {height} : une case "
                                 f"= {side:.0f} pixels. À refaire si tu zoomes ta carte.")
        self.rescale_button.state(["!disabled"])

    def _map_problem(self, text: str) -> None:
        if text:
            self.map_error.configure(text=text)
            self.map_error.pack(fill="x", pady=(px(8), 0))
        else:
            self.map_error.pack_forget()

    def measure_on_map(self, hide_app: bool = False, force_scale: bool = False) -> None:
        """Photo de l'écran puis fenêtre de mesure. ``hide_app`` : l'appli se cache pour la photo."""
        if self._capturing:
            return
        if self.measure is not None and not self.measure.closed:
            try:
                self.measure.lift()
            except tk.TclError:
                pass
            return
        self._capturing = True
        self._map_problem("")
        self.map_button.state(["disabled"])
        if self.overlay is not None:
            self.overlay.park()
        if hide_app:
            try:
                self.app.withdraw()
                self._app_hidden = True
            except tk.TclError:
                pass
        self._hide_job = self.after(HIDE_DELAY_MS if hide_app or self.overlay is not None else 1,
                                    lambda: self._start_capture(force_scale))

    def _start_capture(self, force_scale: bool) -> None:
        self._hide_job = None
        try:
            monitor = int(self.app.cfg.get("monitor_index", 1) or 1)
        except (TypeError, ValueError):
            monitor = 1

        def work() -> Any:  # dans le fil de travail : la photo, sa vérification, sa mise en forme
            return mapmeasure.prepare(mapmeasure.checked(mapmeasure.grab_screen(monitor)))

        self.app.run_bg(work,
                        on_done=lambda result: self._open_measure(result, force_scale),
                        on_error=self._capture_failed)

    def _capture_failed(self, exc: BaseException) -> None:
        self._capturing = False
        self.map_button.state(["!disabled"])
        self._restore_windows()
        if isinstance(exc, mapmeasure.BlankPhoto):  # jeu en plein écran : photo toute noire
            self.app.log("Artillerie : la photo de l'écran est vide (jeu en plein écran ?).")
            text = mapmeasure.BLANK_PHOTO
        else:
            self.app.log(f"Artillerie : photo de l'écran impossible ({type(exc).__name__}).")
            text = mapmeasure.CAPTURE_FAILED
        self._map_problem(text)
        if not self.visible:  # page cachée : le message de la carte ne se verrait pas
            self.app.toast(text, "error", 7000)

    def _open_measure(self, result: Any, force_scale: bool) -> None:
        self._capturing = False
        self.map_button.state(["!disabled"])
        gun = self.gun()
        try:
            image, monitor, ppm = result
            self.measure = mapmeasure.MapMeasure(
                self.app, image, monitor, ppm=ppm, gun_key=gun.key,
                tilt_mil=parse_number(self.tilt_var.get()) if gun.needs_tilt else 0.0,
                height_diff_m=parse_number(self.height_var.get()) if gun.needs_tilt else 0.0,
                force_scale=force_scale,
                on_result=lambda metres: self.set_distance(metres, measured=True),
                on_closed=self._measure_closed)
        except Exception as exc:  # noqa: BLE001 - image inattendue : on le dit, sans planter
            self.measure = None
            self._capture_failed(exc)

    def _measure_closed(self) -> None:
        self.measure = None
        self._restore_windows()
        self._refresh_map_card()

    def _restore_windows(self) -> None:
        if self._app_hidden:
            self._app_hidden = False
            try:
                self.app.deiconify()
            except tk.TclError:
                pass
        if self.overlay is not None:
            self.overlay.unpark()

    # ================================================================ mini-fenêtre
    def _apply_overlay(self) -> None:
        """Affiche ou cache la mini-fenêtre selon la case."""
        if not self._built:
            return
        wanted = bool(self.overlay_var.get())
        if bool(self.overlay_switch.get()) != wanted:
            self.overlay_switch.set(wanted)
        if wanted:
            if self.overlay is None:
                self.overlay = Overlay(self.app, on_distance=self.set_distance,
                                       on_moved=self._overlay_moved,
                                       on_quick_end=self._quick_ended)
            self._update_overlay()
            if not self.overlay.shown:
                self.overlay.show(self.app.cfg.get("arty_overlay_pos"))
        elif self.overlay is not None:
            self.overlay.hide()
        state = ["!disabled"] if wanted else ["disabled"]
        self.overlay_reset.state(state)

    def _overlay_switched(self) -> None:
        """Interrupteur de la mini-fenêtre : pour l'allumer, l'avertissement d'abord."""
        if not self.overlay_switch.get():
            self.overlay_var.set(False)
            return
        self.overlay_switch.set(bool(self.overlay_var.get()))  # rien ne s'allume avant la réponse
        self.turn_on_overlay()

    def turn_on_overlay(self) -> bool:
        """Allume la mini-fenêtre si le joueur le veut après l'avertissement. Vrai si elle est allumée."""
        if self.overlay_var.get():
            return True
        if self._asking_overlay:
            return False
        self._asking_overlay = True
        # (Windows : touche en jeu, le jeu a le clavier ; on le lui rend après la réponse)
        before = overlay_mod.foreground_window()
        was = ""
        try:
            try:  # (raccourci en jeu : l'appli peut être derrière le jeu, la question doit se voir)
                was = str(self.app.state())
                if was in ("withdrawn", "iconic"):
                    self.app.deiconify()
                self.app.lift()
            except tk.TclError:
                pass
            sure = self._ask_overlay_risk()
        finally:
            self._asking_overlay = False
        self._give_back(before, was)
        if not sure or not self._built:
            self.overlay_switch.set(bool(self.overlay_var.get()))
            return bool(self.overlay_var.get())
        self.app.cfg["arty_overlay_ok"] = True
        self.app.schedule_save()
        if self._overlay_turned_off:
            self._overlay_turned_off = False
            self.overlay_off_label.pack_forget()
        self.overlay_var.set(True)
        return True

    def _ask_overlay_risk(self) -> bool:
        """La question avant d'allumer la mini-fenêtre. Entrée ne répond PAS « oui » : en jeu, le
        joueur tape peut-être sa distance puis Entrée sans avoir vu la question (mesuré sous Windows)."""
        dlg = widgets.Dialog(self, OVERLAY_RISK_TITLE)
        ttk.Label(dlg.body, text=widgets.fr(OVERLAY_RISK_ASK), wraplength=px(420),
                  justify="left").pack(anchor="w")
        dlg.add_button(OVERLAY_RISK_OK, lambda: dlg.close(True), style="Danger.TButton")
        dlg.add_button("Annuler", dlg.cancel)
        return bool(dlg.wait())

    def _give_back(self, before: int | None, was: str) -> None:
        """Après la question : le clavier revient à la fenêtre qui l'avait (le jeu, si la question
        vient de la touche en jeu), et l'appli redevient réduite si elle l'était."""
        self._give_back_to = before
        if not self._built:
            return
        if was == "iconic":
            try:
                self.app.iconify()
            except tk.TclError:
                pass
        overlay_mod.give_keyboard(before)

    def _overlay_moved(self, x: int, y: int) -> None:
        self.app.cfg["arty_overlay_pos"] = [int(x), int(y)]
        self.app.schedule_save()

    def reset_overlay(self) -> None:
        self.app.cfg["arty_overlay_pos"] = None
        self.app.schedule_save()
        if self.overlay is not None and self.overlay.shown:
            self.overlay.show(None)

    def _update_overlay(self) -> None:
        if self.overlay is None:
            return
        sol, gun = self.solution, self.gun()
        distance = mapmeasure.format_metres(self.distance) if self.distance else "—"
        if sol is None:
            return
        if sol.in_range and sol.mil_rounded is not None:
            self.overlay.set_content(gun.label, distance, str(sol.mil_rounded), sol.message,
                                     "warn" if sol.message else "ok")
        else:
            self.overlay.set_content(gun.label, distance, "", sol.message, "error")

    def quick_entry(self) -> None:
        """Saisie rapide : la mini-fenêtre prend le clavier le temps de taper la distance."""
        if self._capturing or (self.measure is not None and not self.measure.closed):
            return  # photo ou mesure en cours : la mini-fenêtre reste cachée
        if not self.overlay_var.get():
            if not self.turn_on_overlay():
                return  # la saisie rapide a besoin de la mini-fenêtre : le joueur a dit non
            # la question vient de se fermer et Windows rend le clavier à l'appli juste après :
            # commencée tout de suite, la saisie se fermerait aussitôt (« clic ailleurs »)
            self._cancel_quick_wait()
            self._quick_wait_job = self.after(QUICK_AFTER_ASK_MS, self._quick_after_ask)
            return
        self._apply_overlay()
        if self.overlay is not None:
            self.overlay.begin_quick()
            if self.overlay.quick:
                self._mute_keys()

    def _quick_after_ask(self) -> None:
        self._quick_wait_job = None
        # (Windows active l'appli quand la question se ferme : le jeu doit avoir le clavier quand
        # la saisie commence, pour le récupérer après Entrée)
        before, self._give_back_to = self._give_back_to, None
        if before and overlay_mod.foreground_window() != before:
            overlay_mod.give_keyboard(before)
        self.quick_entry()

    def _cancel_quick_wait(self) -> None:
        if self._quick_wait_job is not None:
            try:
                self.after_cancel(self._quick_wait_job)
            except tk.TclError:
                pass
            self._quick_wait_job = None

    def _mute_keys(self) -> None:
        """Pendant la saisie rapide, les chiffres tapés ne doivent pas déclencher de bouton ni de
        raccourci (l'écoute du clavier ne sait pas quelle fenêtre a le clavier). La touche de
        tir reste branchée si c'est un bouton de souris."""
        if self._keys_muted:
            return
        try:
            fire = str(self.app.cfg.get("fire_key") or "")
            keep_fire = fire if fire.lower().startswith("mouse") else ""
            self.app.inputs.configure({}, keep_fire, self.app.engine.on_fire if keep_fire else None)
            self.app.inputs.clear_dynamic()
            self._keys_muted = True
        except Exception as exc:  # noqa: BLE001 - la saisie marche quand même
            self.app.log(f"Artillerie : raccourcis non suspendus ({type(exc).__name__}).")

    def _quick_ended(self) -> None:
        """Fin de la saisie rapide (Entrée, Échap, clic ailleurs, délai) : raccourcis rebranchés."""
        if not self._keys_muted:
            return
        self._keys_muted = False
        try:
            self.app.rebind_inputs()
        except Exception as exc:  # noqa: BLE001
            self.app.log(f"Artillerie : raccourcis non rebranchés ({type(exc).__name__}).")

    # ================================================================ rendez-vous du socle
    def on_show(self) -> None:
        self._refresh_map_card()
        self.refresh()

    def on_event(self, kind: str, payload: Any) -> None:
        if kind == "hotkey" and payload == "arty_map":
            # en jeu l'appli est derrière : rien à cacher. Si c'est elle qui a le clavier, elle
            # se cache le temps de la photo (sinon on photographierait l'appli).
            self.measure_on_map(hide_app=self._app_has_focus())
        elif kind == "hotkey" and payload == "arty_quick":
            self.quick_entry()

    def _app_has_focus(self) -> bool:
        try:
            return self.app.focus_displayof() is not None
        except (tk.TclError, KeyError):
            return False

    def on_close(self) -> None:
        self._cancel_quick_wait()
        if self._hide_job is not None:
            try:
                self.after_cancel(self._hide_job)
            except tk.TclError:
                pass
            self._hide_job = None
        if self.measure is not None:
            self.measure.on_closed = None
            self.measure.close()
            self.measure = None
        if self.overlay is not None:
            self.overlay.close()
            self.overlay = None
