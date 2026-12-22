"""Page « Accueil » : la liste de contrôle en 4 étapes, puis le journal d'activité.

1. Faux micro · 2. Tes sons · 3. Ta nation · 4. En jeu. Chaque carte a une pastille d'état et une
phrase ; la phrase sous le titre de la page dit ce qu'il reste à faire, et le bouton à cliquer en
premier est mis en couleur. À la taille normale de la fenêtre tout tient sans défiler.

Les phrases sont calculées par de petites fonctions sans interface (``mic_step``, ``sounds_step``,
``nation_step``, ``battle_line``…) : elles s'essaient sans écran.
"""

from __future__ import annotations

import logging
import time
import tkinter as tk
from pathlib import Path
from tkinter import ttk
from typing import Any, NamedTuple

from wt_soundboard.nations import COMMON, NATIONS, nation_label
from wt_soundboard.ui import theme, widgets
from wt_soundboard.ui.pages.base import Page
from wt_soundboard.ui.theme import px
from wt_soundboard.ui.widgets import WrapLabel, key_label

log = logging.getLogger(__name__)

# page officielle de VB-Cable (la même adresse que dans l'ancienne interface)
VBCABLE_URL = "https://vb-audio.com/Cable/"
VBCABLE_SHORT = "vb-audio.com/Cable"
CABLE_HINT = ("Choisis « CABLE Output » comme micro dans War Thunder ou Discord (avec GeForce "
              "Now : dans le son de Windows).")
RECOUNT_EVERY = 4.0  # secondes entre deux comptages des sons (lecture de dossiers)
LOG_LINES = 400  # lignes gardées dans le journal affiché
PACK_BUSY_TEXT = "Je fabrique les bruitages… Ça prend quelques secondes."
TEST_TEXT = "▶ Tester un son"
STOP_TEXT = "⏹ Couper le son"
SETTINGS_TEXT = "⚙ Réglages du son"
RETRY_TIMEOUT_MS = 30_000  # « Réessayer » regrisé au plus ce temps si la relance ne répond pas
RESTARTED_TEXT = "Le son est relancé."  # message du socle après une relance réussie
NO_CARD = "carte son introuvable"  # erreur du moteur quand le module de son manque

INSTALL_STEPS: list[str] = [
    "Clique sur « Ouvrir la page de téléchargement », en bas. Sur la page, télécharge VB-CABLE "
    "pour Windows : c'est un fichier .zip.",
    "Ouvre ce fichier .zip, puis clique sur « Extraire tout ».",
    "Dans le dossier obtenu, fais un clic droit sur « VBCABLE_Setup_x64 », choisis « Exécuter en "
    "tant qu'administrateur », puis clique sur « Install Driver ».",
    "Redémarre le PC, puis relance WT Soundboard.",
]


# ---------------------------------------------------------------- phrases (sans interface)
class Step(NamedTuple):
    """État d'une étape de la liste de contrôle."""

    kind: str  # ok | error | warn | info | pause | off (pastille)
    text: str  # la phrase affichée dans la carte
    todo: str = ""  # ce qu'il reste à faire, en quelques mots ("" : rien)
    mode: str = ""  # variante, pour choisir les boutons à montrer


class Counts(NamedTuple):
    """Sons de rechargement prêts à jouer (activés et lisibles), et total de tous les sons."""

    own: int = 0  # ceux de la nation en cours
    common: int = 0  # ceux de « toutes les nations »
    ready: int = 0  # tous les sons de rechargement prêts, toutes nations confondues
    total: int = 0  # tous les fichiers de sons, même désactivés


def plural(n: int, word: str = "son") -> str:
    """« 1 son », « 3 sons »."""
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def count_sounds(library: Any, nation: str | None) -> Counts:
    """Compte les sons de la bibliothèque (lit les dossiers : pas à chaque tour de boucle)."""
    ready = library.counts(enabled_only=True)
    every = library.counts()
    return Counts(
        own=int(ready.get(nation, {}).get("reload", 0)) if nation else 0,
        common=int(ready.get(COMMON, {}).get("reload", 0)),
        ready=sum(int(events.get("reload", 0)) for events in ready.values()),
        total=sum(sum(int(n) for n in events.values()) for events in every.values()))


def mic_step(audio: Any, cfg: Any, audio_problem: list[str] | None = None) -> Step:
    """Étape 1 : le faux micro (VB-Cable)."""
    error = getattr(audio, "error", None)
    if error:
        reason = str(error).strip().rstrip(".").rstrip()
        if reason.lower().startswith(NO_CARD):  # rien à choisir dans Réglages : on réessaie
            return Step("error", f"Le son ne marche pas : {reason}.", "fais marcher le son",
                        "nocard")
        # appareil introuvable, micro mal choisi… : le remède est dans Réglages
        return Step("error", f"Le son ne marche pas : {reason}.", "corrige le réglage du son",
                    "error")
    if getattr(audio, "cable", None) is None:
        chosen = str(cfg.get("output_device", "") or "").strip()
        if chosen:
            return Step("error", f"Le faux micro choisi dans Réglages est introuvable ({chosen}).",
                        "retrouve le faux micro", "missing")
        return Step("error", "Il n'est pas installé sur ce PC, ou pas trouvé.",
                    "installe le faux micro", "missing")
    if audio_problem:
        return Step("warn", "Un appareil de son s'est arrêté (débranché ?). Rebranche-le, puis "
                            "clique sur « Relancer le son ».", "relance le son", "stopped")
    problems = getattr(audio, "part_problems", None)
    if isinstance(problems, list) and problems:  # micro ou casque qui ne s'ouvre pas
        text = " ".join(str(p) for p in problems)
        if "lui-même" in text:  # « Mon micro » réglé sur le faux micro : à corriger dans Réglages
            return Step("error", text, "corrige le réglage du son", "error")
        return Step("warn", text, "relance le son", "stopped")
    if getattr(audio, "mic", None) is not None:
        return Step("ok", "Prêt : les sons et ta voix passent par le faux micro.", "", "ok")
    if cfg.get("mic_passthrough", True):
        return Step("warn", "Les sons passent, mais pas ta voix : ton micro n'est pas trouvé. "
                            "Branche-le et réessaie, ou choisis-le dans Réglages.",
                    "fais passer ta voix", "novoice")
    return Step("ok", "Prêt : les sons passent par le faux micro. Ta voix n'y est pas renvoyée "
                      "(c'est ton réglage).", "", "ok")


def sounds_step(counts: Counts, nation: str | None) -> Step:
    """Étape 2 : y a-t-il un son à jouer pour la nation en cours ?"""
    name = nation_label(nation) if nation else ""
    if counts.total == 0:
        return Step("error", "Tu n'as encore aucun son. Enregistre ta voix, ou ajoute des "
                             "bruitages de char tout faits.", "ajoute des sons", "none")
    if counts.ready == 0:
        return Step("warn", f"Tu as {plural(counts.total)}, mais aucun n'est prêt pour le "
                            "rechargement (désactivé, illisible, ou rangé ailleurs). Regarde "
                            "dans « Mes sons ».", "ajoute des sons", "none")
    if nation and counts.own:
        return Step("ok", f"{plural(counts.own)} pour {name}. Un des sons part à chaque tir."
                    if counts.own > 1 else f"1 son pour {name}. Il part à chaque tir.", "", "ok")
    if nation and counts.common:
        mine = ("ton son" if counts.common == 1 else f"tes {plural(counts.common)}")
        return Step("ok", f"Pas de son spécial pour {name} : l'appli joue {mine} « toutes "
                          "nations ».", "", "ok")
    if nation:
        return Step("warn", f"Aucun son pour {name} (tu en as {counts.ready} pour d'autres "
                            "nations). Enregistre ta voix, ou ajoute des bruitages.",
                    "ajoute des sons pour ta nation", "nation")
    if counts.common:
        extra = counts.ready - counts.common
        more = (f" Tes {plural(extra, 'autre')} sons sont rangés par nation : choisis ton drapeau "
                "pour les entendre.") if extra > 1 else (
            " Ton autre son est rangé par nation : choisis ton drapeau pour l'entendre."
            if extra == 1 else "")
        return Step("ok", f"{plural(counts.common)} pour toutes les nations.{more}", "", "ok")
    return Step("warn", f"Tu as {plural(counts.ready)}, mais ils sont rangés par nation et "
                        "l'appli ne connaît pas encore la tienne. Choisis ton drapeau, juste "
                        "en dessous.", "", "unknown")


def nation_step(mode: str, nation: str | None, counts: Counts, next_key: str = "") -> Step:
    """Étape 3 : la nation (Auto ou choisie à la main)."""
    if mode == "manual" and nation:
        key = f" (ou appuie sur {key_label(next_key)})" if next_key else ""
        return Step("ok", f"Choisie par toi : {nation_label(nation)}. Si tu changes de nation "
                          f"en jeu, change de drapeau ici{key}.", "", "manual")
    if nation:
        return Step("ok", f"Trouvée toute seule : {nation_label(nation)}. Pour la choisir "
                          "toi-même, clique sur un drapeau.", "", "found")
    text = ("Auto : l'appli trouve ta nation toute seule si le jeu est sur ce PC. Avec GeForce "
            "Now, clique sur ton drapeau.")
    if counts.ready and not counts.common:  # des sons, mais aucun jouable sans connaître la nation
        return Step("warn", text, "choisis ton drapeau", "unknown")
    return Step("info", text, "", "unknown")


def battle_line(in_battle: bool, reason: str, detect: str = "auto") -> tuple[str, str, str]:
    """(pastille, titre, précision) de la ligne « En bataille : oui / non »."""
    reason = (reason or "").lower()
    everywhere = "Les sons partent partout, même au hangar."
    if detect == "off" or "désactivée" in reason:
        return "info", "En bataille : pas vérifié", everywhere + " C'est ton réglage."
    if "non vérifié" in reason:
        return "info", "En bataille : impossible à vérifier ici", everywhere
    if in_battle:
        return "ok", "En bataille : oui", ""
    if "premier plan" in reason:
        why = " (le jeu n'est pas la fenêtre active)"
    elif "souris visible" in reason:
        why = " (hangar ou menu)"
    elif "api" in reason:
        why = " (tu n'es pas dans un véhicule)"
    else:
        why = ""
    return "off", f"En bataille : non{why}", "Les sons attendent la bataille."


def trigger_text(cfg: Any) -> str:
    """Comment un son part, en une phrase (sous le titre de la carte « En jeu »)."""
    hotkeys = cfg.get("hotkeys", {})
    hotkeys = hotkeys if isinstance(hotkeys, dict) else {}
    fire = key_label(cfg.get("fire_key", ""))
    mode = cfg.get("reload_mode", "fire_key")
    if mode == "screen":
        how = "Un son part quand l'appli voit le rechargement à l'écran."
    elif mode == "both":
        how = f"Un son part quand tu tires ({fire}), ou quand l'appli voit le rechargement à l'écran."
    else:
        how = f"Un son part tout seul quand tu tires ({fire})."
    keys = [f"{key_label(hotkeys[name])} : {what}"
            for name, what in (("play", "jouer un son"), ("toggle", "pause"))
            if hotkeys.get(name)]
    return how + (" " + " · ".join(keys) + "." if keys else "")


def last_text(last: Any) -> str:
    """« Dernier son : … » d'après ``engine.last_played``."""
    if last is None:
        return "Dernier son : aucun pour l'instant."
    path = getattr(last, "path", None)
    name = f"« {Path(path).stem} »" if path else "le bip de test"
    nation = getattr(last, "nation", None)
    if getattr(last, "event", "") == "pad":
        where = " (bouton)"
    elif nation:
        where = f" ({nation_label(nation)})"
    else:
        where = ""
    try:
        when = time.strftime("%H:%M:%S", time.localtime(float(getattr(last, "time", 0.0))))
    except (TypeError, ValueError, OverflowError, OSError):
        when = ""
    return f"Dernier son : {name}{where}" + (f", à {when}." if when else ".")


def session_text(last: Any, total: int) -> str:
    """Dernier son joué + compteur de la session, en une ligne."""
    if last is None and total <= 0:
        return "Aucun son joué depuis le lancement."
    count = f"{plural(total)} joué{'s' if total > 1 else ''} depuis le lancement."
    return f"{last_text(last)} {count}" if last is not None else count


def headline(steps: list[Step], paused: bool) -> str:
    """La phrase du haut de la page : ce qu'il reste à faire, ou « tout est prêt »."""
    todos = [(number, step.todo) for number, step in enumerate(steps, 1) if step.todo]
    if not todos:
        if paused:
            return ("En pause : aucun son ne part tout seul. Clique sur « ▶ Reprendre », en haut "
                    "à droite.")
        return "Tout est prêt. Lance une bataille et tire : un son partira dans ton micro."
    number, todo = todos[0]
    if len(todos) == 1:
        return f"Il reste une chose à faire, à l'étape {number} : {todo}."
    return f"Il reste {len(todos)} choses à faire. Commence par l'étape {number} : {todo}."


# ---------------------------------------------------------------- petits widgets de la page
class Flow(ttk.Frame):
    """Rangée de boutons qui passent à la ligne quand la place manque (carte étroite).

    Les boutons sont créés avec ce cadre comme parent, puis ``show(b1, b2…)`` dit lesquels
    montrer, dans l'ordre. À placer avec ``pack(fill="x")``.
    """

    def __init__(self, parent: tk.Misc, *, gap: int = 8):
        super().__init__(parent)
        self._gap = px(gap)
        self._items: list[tk.Misc] = []
        self._rows: tuple = ()
        self.bind("<Configure>", self._on_configure, add="+")

    def show(self, *items: tk.Misc | None) -> None:
        wanted = [item for item in items if item is not None]
        if wanted != self._items:
            for item in self._items:
                if item not in wanted:
                    item.grid_remove()
            self._items = wanted
            self._rows = ()
        self._arrange(self.winfo_width())

    @property
    def empty(self) -> bool:
        return not self._items

    def _on_configure(self, event: tk.Event) -> None:
        if event.widget is self:
            self._arrange(event.width)

    def _arrange(self, width: int) -> None:
        if width <= 1:  # pas encore à l'écran : la vraie largeur arrive au premier affichage
            width = 10 ** 6
        rows: list[list[tk.Misc]] = [[]]
        used = 0
        for item in self._items:
            need = item.winfo_reqwidth()
            if rows[-1] and used + need > width:
                rows.append([])
                used = 0
            rows[-1].append(item)
            used += need + self._gap
        layout = tuple(tuple(row) for row in rows)
        if layout == self._rows:
            return
        self._rows = layout
        stacked = all(len(row) == 1 for row in rows) and len(rows) > 1
        for r, row in enumerate(rows):
            for c, item in enumerate(row):
                # empilés : même largeur pour tous (plus net qu'un escalier de boutons)
                item.grid(row=r, column=c, sticky="ew" if stacked else "w",
                          padx=(0, 0 if c == len(row) - 1 else self._gap),
                          pady=(0 if r == 0 else self._gap, 0))


# ---------------------------------------------------------------- la page
class HomePage(Page):
    key = "home"
    title = "Accueil"
    icon = "⌂"
    subtitle = "Ce qu'il faut pour que tes coéquipiers entendent tes sons."

    # ================================================================ construction
    def build(self) -> None:
        app = self.app
        self._counts = Counts()
        self._counted_at = 0.0
        self._count_stale = True
        self._shown: tuple = ()
        self._pack_busy = False
        self._test_busy = False
        self._retry_asked = False
        self._retry_timer: str | None = None
        self._log_open = False
        self._log_stale = True
        self._log_last_text = ""
        self._install_dialog: widgets.Dialog | None = None
        self.steps: dict[str, Step] = {}
        # la phrase du haut dit ce qu'il reste à faire : elle doit se lire, pas rester en gris
        self.subtitle_label.configure(style="TLabel")

        # rangée du haut : la carte des sons est un peu plus large (ses deux boutons côte à côte)
        row = ttk.Frame(self.body)
        row.pack(fill="x")
        columns: list[ttk.Frame] = []
        for index, weight in enumerate((9, 10)):
            row.columnconfigure(index, weight=weight, uniform="haut")
            column = ttk.Frame(row)
            column.grid(row=0, column=index, sticky="nsew",
                        padx=(0, px(7)) if index == 0 else (px(7), 0))
            columns.append(column)
        left, right = columns

        # --- 1. faux micro
        card = self.mic_card = self.card("1. Faux micro", parent=left)
        card.pack_configure(fill="both", expand=True)
        self.audio_settings_button = ttk.Button(card.actions, text="Réglages du son  →",
                                                style="Link.TButton",
                                                command=lambda: self._go("settings", "audio"))
        self.audio_settings_button.pack(side="left")
        self.mic_text = WrapLabel(card.body, text="")
        self.mic_text.pack(fill="x")
        self.mic_hint = WrapLabel(card.body, text=CABLE_HINT, style="Muted.TLabel")
        self.mic_hint.pack(fill="x", pady=(px(4), 0))
        self.mic_buttons = Flow(card.body)
        self.install_button = ttk.Button(self.mic_buttons, text="Installer VB-Cable",
                                         command=self.install_vbcable)
        self.retry_button = ttk.Button(self.mic_buttons, text="🔄 Réessayer",
                                       command=self.retry_audio)
        self.settings_button = ttk.Button(self.mic_buttons, text=SETTINGS_TEXT,
                                          command=lambda: self._go("settings", "audio"))
        widgets.Tooltip(self.settings_button, "Ouvre Réglages, onglet Audio : choisis le faux "
                                              "micro, ton casque et ton vrai micro.")
        widgets.Tooltip(self.install_button, "Le faux micro est un petit programme gratuit. "
                                             "Je t'explique comment l'installer.")
        widgets.Tooltip(self.retry_button, "Cherche à nouveau le faux micro et relance le son.")

        # --- 2. sons
        card = self.sounds_card = self.card("2. Tes sons", parent=right)
        card.pack_configure(fill="both", expand=True)
        self.sounds_link = ttk.Button(card.actions, text="Voir mes sons  →",
                                      style="Link.TButton", command=lambda: self._go("sounds"))
        self.sounds_link.pack(side="left")
        self.sounds_text = WrapLabel(card.body, text="")
        self.sounds_text.pack(fill="x")
        self.sound_buttons = Flow(card.body)
        self.sound_buttons.pack(fill="x", pady=(px(10), 0))
        self.record_button = ttk.Button(self.sound_buttons, text="🎙 Enregistrer ma voix",
                                        command=self.record_voice)
        self.pack_button = ttk.Button(self.sound_buttons, text="➕ Ajouter des bruitages",
                                      command=self.add_default_pack)
        self.sound_buttons.show(self.record_button, self.pack_button)
        widgets.Tooltip(self.record_button, "Tu parles dans ton micro, l'appli garde ta phrase.")
        widgets.Tooltip(self.pack_button, lambda: self._pack_tip())

        # --- 3. nation : les drapeaux sur une seule ligne si la place le permet, sinon sur deux
        card = self.nation_card = self.card("3. Ta nation")
        self.nation_text = WrapLabel(card.body, text="")
        self.nation_text.pack(fill="x")
        value = self._picker_value()
        self.picker_line = widgets.NationPicker(card.body, value=value, command=self.pick_nation,
                                                columns=len(NATIONS) + 1, flag=(42, 28))
        self.picker_grid = widgets.NationPicker(card.body, value=value, command=self.pick_nation,
                                                flag=(45, 30))
        self.picker = self.picker_grid  # celui qui est affiché
        self.picker.pack(fill="x", pady=(px(8), 0))
        card.body.bind("<Configure>", self._fit_picker, add="+")

        # --- 4. en jeu
        card = self.play_card = self.card("4. En jeu", subtitle=trigger_text(app.cfg))
        # un seul bouton : « Tester un son », qui devient « Couper le son » pendant qu'un son joue
        self.test_button = ttk.Button(card.body, text=TEST_TEXT, width=15, command=self.test_or_stop)
        self.test_button.pack(side="right", padx=(px(16), 0))
        widgets.Tooltip(self.test_button, lambda: (
            "Arrête tout de suite le son qui joue." if self._playing() else
            "Joue un son de ta nation tout de suite, comme si tu venais de tirer."))
        info = ttk.Frame(card.body)
        info.pack(side="left", fill="x", expand=True)
        row = ttk.Frame(info)
        row.pack(fill="x")
        self.battle_dot = widgets.StatusDot(row, "off", "En bataille : …", strong=True)
        self.battle_dot.pack(side="left", anchor="n")
        self.battle_detail = WrapLabel(row, text="", style="Muted.TLabel")
        self.battle_detail.pack(side="left", fill="x", expand=True, padx=(px(10), 0))
        self.last_label = WrapLabel(info, text=session_text(None, 0))  # dernier son + compteur
        self.last_label.pack(fill="x", pady=(px(6), 0))

        # --- journal d'activité (replié au départ)
        row = self.log_row = ttk.Frame(self.body)
        row.pack(fill="x")
        self.log_toggle = ttk.Button(row, text="Afficher le journal d'activité",
                                     style="Link.TButton", command=self.toggle_log)
        self.log_toggle.pack(side="left")
        self.log_last = ttk.Label(row, text="", style="Small.TLabel", anchor="e")
        self.log_last.pack(side="left", fill="x", expand=True, padx=(px(16), 0))
        self.log_last.bind("<Configure>", lambda _e: self._fit_log_last(), add="+")
        card = self.log_card = self.card(
            "Journal d'activité", pack=False,
            subtitle="Ce que fait l'appli, ligne par ligne. Si quelqu'un t'aide, copie-le et "
                     "envoie-le-lui.")
        ttk.Button(card.actions, text="Copier le journal", style="Small.TButton",
                   command=self.copy_log).pack(side="left")
        box = ttk.Frame(card.body)
        box.pack(fill="x")
        self.log_view = tk.Text(box, height=9, wrap="word", state="disabled", relief="flat",
                                borderwidth=0, highlightthickness=0, padx=px(10), pady=px(8),
                                font=theme.font("small"), cursor="arrow", takefocus=0)
        bar = ttk.Scrollbar(box, orient="vertical", command=self.log_view.yview)
        self.log_view.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self.log_view.pack(side="left", fill="both", expand=True)
        self.log_view.bind("<<ThemeChanged>>", lambda _e: self._paint_log(), add="+")
        self._paint_log()
        self.refresh(force=True, recount=False)

    # ================================================================ rendez-vous du socle
    def on_show(self) -> None:
        self.refresh(force=True, recount=True)
        if self._log_open and self._log_stale:
            self._fill_log()
        self._fit_log_last()

    def on_tick(self) -> None:
        recount = self._count_stale or time.monotonic() - self._counted_at > RECOUNT_EVERY
        self.refresh(recount=recount)

    def on_event(self, kind: str, payload: Any) -> None:
        if kind == "log":
            self._on_log()
        elif kind == "config" and payload == "theme":
            # (le journal replié n'est pas à l'écran : il ne reçoit pas <<ThemeChanged>>)
            self._paint_log()
            if self.visible:
                self.refresh()
        elif kind in ("library", "nation"):
            self._count_stale = True
            if self.visible:
                self.refresh(recount=True)
        elif kind == "audio":
            if self.visible:
                self.refresh(force=True)
            if self._retry_asked:
                self._end_retry()
                self._after_retry()
        elif kind in ("config", "fx", "audio_problem", "played"):
            if self.visible:
                self.refresh()

    # ================================================================ état affiché
    def _picker_value(self) -> str:
        app = self.app
        if app.nation_mode() == "manual":
            nation = app.cfg.get("manual_nation")
            return nation if nation in NATIONS else "auto"
        return "auto"

    def _fit_picker(self, event: tk.Event) -> None:
        """Les drapeaux tiennent-ils sur une seule ligne ? (sinon : la grille sur deux lignes)"""
        if event.widget is not self.nation_card.body or event.width <= 1:
            return
        wanted = (self.picker_line if event.width >= self.picker_line.winfo_reqwidth()
                  else self.picker_grid)
        if wanted is not self.picker:
            self.picker.pack_forget()
            self.picker = wanted
            wanted.pack(fill="x", pady=(px(8), 0))

    def _recount(self) -> None:
        self._counted_at = time.monotonic()
        self._count_stale = False
        try:
            self._counts = count_sounds(self.app.engine.library, self.app.engine.nation)
        except Exception:  # noqa: BLE001 - dossier illisible un instant : on garde l'ancien compte
            log.debug("Comptage des sons impossible", exc_info=True)

    def _fx_ok(self) -> bool:
        if self.app.fx_ok is False:
            return False
        try:
            from wt_soundboard import fx

            return bool(fx.available())
        except Exception:  # noqa: BLE001
            return False

    def _playing(self) -> bool:
        """Un son est en train de jouer (dans le faux micro ou dans le casque)."""
        try:
            return bool(self.app.engine.audio.busy)
        except Exception:  # noqa: BLE001 - son en cours de redémarrage
            return False

    def _snapshot(self) -> tuple:
        """Tout ce dont l'affichage dépend (peu coûteux : comparé à chaque tour)."""
        app = self.app
        engine, cfg = app.engine, app.cfg
        audio = engine.audio
        hotkeys = cfg.get("hotkeys", {})
        hotkeys = hotkeys if isinstance(hotkeys, dict) else {}
        return (
            str(getattr(audio, "error", None) or ""), getattr(audio, "cable", None) is not None,
            getattr(audio, "mic", None) is not None, getattr(audio, "monitor", None) is not None,
            bool(cfg.get("mic_passthrough", True)), str(cfg.get("output_device", "")),
            tuple(app.audio_problem),
            engine.nation, app.nation_mode(), cfg.get("manual_nation"),
            bool(engine.in_battle), str(getattr(engine, "battle_reason", "")),
            str(cfg.get("battle_detect", "auto")), bool(cfg.get("enabled", True)),
            int(engine.stats.get("total", 0)), engine.last_played,
            cfg.get("reload_mode"), cfg.get("fire_key"),
            tuple(hotkeys.get(name, "") for name in ("play", "toggle", "next_nation")),
            self._counts, self._fx_ok(), self._pack_busy, self._test_busy, self._playing(),
            self._retry_asked, theme.name)

    def refresh(self, force: bool = False, recount: bool = False) -> None:
        """Remet la page d'accord avec l'appli (ne touche aux widgets que si quelque chose change)."""
        if recount:
            self._recount()
        snapshot = self._snapshot()
        if snapshot == self._shown and not force:
            return
        self._shown = snapshot
        self._render()

    def _render(self) -> None:
        app = self.app
        engine, cfg = app.engine, app.cfg
        audio = engine.audio
        hotkeys = cfg.get("hotkeys", {})
        hotkeys = hotkeys if isinstance(hotkeys, dict) else {}
        paused = not cfg.get("enabled", True)
        nation = engine.nation if engine.nation in NATIONS else None
        counts = self._counts

        mic = mic_step(audio, cfg, app.audio_problem)
        sounds = sounds_step(counts, nation)
        where = nation_step(app.nation_mode(), nation, counts, str(hotkeys.get("next_nation", "")))
        self.steps = {"mic": mic, "sounds": sounds, "nation": where}
        self.set_subtitle(headline([mic, sounds, where], paused))

        # --- 1. faux micro
        self.mic_card.set_status(mic.kind)
        self.mic_text.configure(text=mic.text)
        # (grisé pendant une relance : deux relances en même temps laisseraient des sons ouverts)
        self.retry_button.configure(text="🔄 Relancer le son" if mic.mode == "stopped"
                                    else "🔄 Réessayer",
                                    state="disabled" if self._retry_asked else "normal")
        if mic.mode == "missing":
            self.mic_buttons.show(self.install_button, self.retry_button)
        elif mic.mode == "error":
            self.mic_buttons.show(self.settings_button, self.retry_button)
        elif mic.mode in ("nocard", "stopped", "novoice"):
            self.mic_buttons.show(self.retry_button)
        else:
            self.mic_buttons.show()
        # le lien « Réglages du son » ferait doublon avec le gros bouton
        link = self.audio_settings_button
        if mic.mode == "error" and link.winfo_manager():
            link.pack_forget()
        elif mic.mode != "error" and not link.winfo_manager():
            link.pack(side="left")
        if self.mic_buttons.empty and self.mic_buttons.winfo_manager():
            self.mic_buttons.pack_forget()  # (un cadre vidé garderait sa hauteur)
        elif not self.mic_buttons.empty and not self.mic_buttons.winfo_manager():
            self.mic_buttons.pack(fill="x", pady=(px(10), 0))

        # --- 2. sons
        self.sounds_card.set_status(sounds.kind)
        # (pendant la fabrication le bouton garde son texte : la rangée de boutons ne bouge pas)
        self.sounds_text.configure(text=PACK_BUSY_TEXT if self._pack_busy else sounds.text)
        fx_ok = self._fx_ok()
        self.pack_button.configure(state="disabled" if self._pack_busy or not fx_ok else "normal")

        # --- 3. nation
        self.nation_card.set_status(where.kind)
        self.nation_text.configure(text=where.text)
        for picker in (self.picker_line, self.picker_grid):
            picker.set(self._picker_value())

        # --- 4. en jeu
        blocked = mic.kind == "error" or sounds.mode in ("none", "nation", "unknown")
        kind, text, detail = battle_line(bool(engine.in_battle),
                                         str(getattr(engine, "battle_reason", "")),
                                         str(cfg.get("battle_detect", "auto")))
        self.battle_dot.set(kind, text)
        self.battle_detail.configure(text=detail)
        self.play_card.set_status("pause" if paused else "off" if blocked else
                                  "ok" if kind == "ok" else "info")
        self.play_card.set_subtitle("En pause : les sons automatiques sont arrêtés. Le bouton "
                                    "de test marche quand même." if paused else trigger_text(cfg))
        self.last_label.configure(
            text=session_text(engine.last_played, int(engine.stats.get("total", 0))))
        playing = self._playing()
        self.test_button.configure(text=STOP_TEXT if playing else TEST_TEXT,
                                   state="disabled" if self._test_busy else "normal")

        # --- le bouton à cliquer en premier est en couleur
        if mic.todo:
            first = {"missing": self.install_button, "error": self.settings_button}.get(
                mic.mode, self.retry_button)
        elif sounds.todo:
            first = self.pack_button if fx_ok else self.record_button
        elif where.todo:
            first = None  # il faut cliquer sur un drapeau
        else:
            first = None if playing else self.test_button
        for button in (self.install_button, self.retry_button, self.settings_button,
                       self.record_button, self.pack_button, self.test_button):
            style = "Accent.TButton" if button is first else "TButton"
            if str(button.cget("style")) != style:
                button.configure(style=style)

    # ================================================================ actions
    def _fail(self, what: str, exc: BaseException) -> None:
        """Une action a planté : trace au journal, phrase en français à l'écran."""
        log.error("Accueil : %s", what, exc_info=exc)
        self.app.toast(self.app.error_text(exc), "error", 6000)

    def _go(self, page: str, tab: str = "") -> None:
        """Ouvre une page (et, pour Réglages, l'onglet voulu)."""
        try:
            self.app.show_page(page)
            target = self.app.page(page)
            if tab and hasattr(target, "show_tab"):
                target.show_tab(tab)
        except Exception as exc:  # noqa: BLE001
            self._fail(f"ouverture de la page {page}", exc)

    # --- étape 1
    def install_vbcable(self) -> None:
        """Ouvre la petite fenêtre qui explique l'installation du faux micro."""
        try:
            old = self._install_dialog
            if old is not None and not old.closed:
                old.lift()
                old.focus_set()
                return
            dlg = widgets.Dialog(self.app, "Installer le faux micro", modal=False)
            wrap = px(470)
            ttk.Label(dlg.body, wraplength=wrap, justify="left", text=widgets.fr(
                "Le faux micro s'appelle VB-Cable. C'est un petit programme gratuit : l'appli y "
                "envoie ta voix et tes sons, et le jeu l'écoute comme un vrai micro.")).pack(
                anchor="w")
            for number, text in enumerate(INSTALL_STEPS, 1):
                row = ttk.Frame(dlg.body)
                row.pack(fill="x", pady=(px(12) if number == 1 else px(8), 0))
                ttk.Label(row, text=str(number), style="Accent.TLabel", width=2).pack(
                    side="left", anchor="n")
                ttk.Label(row, text=widgets.fr(text), wraplength=wrap - px(26),
                          justify="left").pack(side="left", anchor="w")
            ttk.Label(dlg.body, wraplength=wrap, justify="left", style="Muted.TLabel",
                      text=widgets.fr("Ensuite : " + CABLE_HINT[0].lower() + CABLE_HINT[1:])).pack(
                anchor="w", pady=(px(14), 0))
            dlg.open_button = dlg.add_button(  # type: ignore[attr-defined]
                "Ouvrir la page de téléchargement", self.open_vbcable_page, style="Accent.TButton")
            dlg.add_button("Fermer", dlg.cancel)
            self._install_dialog = dlg
            dlg.show()
        except Exception as exc:  # noqa: BLE001
            self._fail("fenêtre d'installation du faux micro", exc)

    def open_vbcable_page(self) -> None:
        """Ouvre la page de VB-Cable dans le navigateur (hors du fil principal)."""
        def work() -> bool:
            import webbrowser

            return bool(webbrowser.open(VBCABLE_URL))

        def done(opened: bool) -> None:
            if opened:
                self.app.toast("La page de VB-Cable s'ouvre dans ton navigateur.", "info")
            else:
                self._browser_failed()

        def failed(exc: BaseException) -> None:
            log.warning("Navigateur impossible à ouvrir", exc_info=exc)
            self._browser_failed()

        try:
            self.app.run_bg(work, done, failed)
        except Exception as exc:  # noqa: BLE001
            self._fail("ouverture de la page de VB-Cable", exc)

    def _browser_failed(self) -> None:
        copied = False
        try:
            self.app.clipboard_clear()
            self.app.clipboard_append(VBCABLE_URL)
            copied = True
        except tk.TclError:
            pass
        self.app.log(f"Je n'ai pas pu ouvrir le navigateur. Adresse de VB-Cable : {VBCABLE_SHORT}")
        self.app.toast("Je n'arrive pas à ouvrir ton navigateur. "
                       + ("L'adresse est copiée : colle-la dans ton navigateur (Ctrl + V)."
                          if copied else f"Tape cette adresse dedans : {VBCABLE_SHORT}"),
                       "warn", 0)

    def retry_audio(self) -> None:
        """Cherche à nouveau le faux micro : relance le son (en arrière-plan, par le socle).

        Une seule relance à la fois : les clics suivants sont ignorés jusqu'à la réponse
        (événement « audio »), ou au plus ``RETRY_TIMEOUT_MS`` si elle ne vient jamais.
        """
        if self._retry_asked:
            return
        try:
            self._retry_asked = True
            self._retry_timer = self.after(RETRY_TIMEOUT_MS, self._retry_timeout)
            self.refresh(force=True)
            self.app.restart_audio()
        except Exception as exc:  # noqa: BLE001
            self._end_retry()
            self._fail("relance du son", exc)

    def _end_retry(self) -> None:
        self._retry_asked = False
        if self._retry_timer is not None:
            try:
                self.after_cancel(self._retry_timer)
            except tk.TclError:
                pass
            self._retry_timer = None
        if self.visible:
            self.refresh(force=True)

    def _retry_timeout(self) -> None:
        """La relance n'a jamais répondu (elle a planté : le socle l'a déjà dit) : on rend le bouton."""
        self._retry_timer = None
        if self._retry_asked:
            self._end_retry()

    def _after_retry(self) -> None:
        audio = self.app.engine.audio
        if not getattr(audio, "error", None) and getattr(audio, "cable", None) is None:
            # le socle vient de dire « Le son est relancé. » : vrai, mais trompeur ici
            host = getattr(self.app, "toasts", None)
            for toast in list(getattr(host, "toasts", [])):
                if getattr(toast, "kind", "") == "ok" and getattr(toast, "text", "") == RESTARTED_TEXT:
                    host.dismiss(toast)
            self.app.toast("Le faux micro est toujours introuvable. Si tu viens de l'installer, "
                           "redémarre le PC.", "warn", 6000)

    # --- étape 2
    def _target_folder(self) -> str:
        """Dossier où ranger les nouveaux sons : la nation en cours, sinon « toutes les nations ».

        En Auto, tant que la nation n'est pas trouvée, l'appli joue les sons « toutes nations » :
        c'est là qu'il faut ranger pour que le joueur entende tout de suite ce qu'il ajoute.
        """
        nation = self.app.engine.nation
        return nation if nation in NATIONS else COMMON

    def _pack_tip(self) -> str:
        if not self._fx_ok():
            return "Les bruitages ne peuvent pas être fabriqués sur ce PC."
        return ("Fabrique des bruits de char sans voix (culasse, canon…), rangés pour toutes "
                "les nations.")

    def record_voice(self) -> None:
        try:
            self.app.open_recorder(nation=self._target_folder(), event="reload")
        except Exception as exc:  # noqa: BLE001
            self._fail("fenêtre d'enregistrement", exc)

    def add_default_pack(self) -> None:
        """Fabrique les bruitages tout faits (en arrière-plan), puis recharge la bibliothèque."""
        if self._pack_busy:
            return
        app = self.app
        try:
            from wt_soundboard import fx

            if not self._fx_ok():
                app.toast("Les bruitages ne peuvent pas être fabriqués sur ce PC.", "warn", 6000)
                return
            # sans voix, ils vont à toutes les nations : toujours dans « toutes les nations »
            root = Path(app.engine.library.root) / COMMON
            whom = "toutes les nations"

            def work() -> tuple[int, int]:
                reload_made = fx.write_default_pack(root / "reload")
                ready_made = fx.write_default_pack(root / "ready", kinds=("pret",))
                return len(reload_made), len(ready_made)

            def done(result: tuple[int, int]) -> None:
                self._pack_busy = False
                reload_made, ready_made = result
                app.cfg["default_pack_done"] = True
                app.schedule_save()
                self._count_stale = True
                app.refresh_library()
                self.refresh(force=True, recount=True)
                if reload_made + ready_made == 0:
                    app.toast(f"Les bruitages sont déjà là, pour {whom}.", "info")
                    return
                parts = []
                if reload_made:
                    parts.append(f"{reload_made} pour le rechargement")
                if ready_made:
                    parts.append(f"{ready_made} pour « Canon prêt »")
                text = (f"{plural(reload_made + ready_made, 'bruitage')} "
                        f"ajouté{'s' if reload_made + ready_made > 1 else ''} pour {whom} "
                        f"({', '.join(parts)}).")
                app.log(text)
                if ready_made and not app.cfg.get("ready_enabled"):
                    app.toast(text + " Le son « Canon prêt » est coupé : allume-le dans "
                              "Réglages, onglet « Déclenchement ».", "ok", 9000,
                              action=("Ouvrir", lambda: self._go("settings", "trigger")))
                else:
                    app.toast(text, "ok", 6000)

            def failed(exc: BaseException) -> None:
                self._pack_busy = False
                log.warning("Bruitages non fabriqués", exc_info=exc)
                self._count_stale = True
                app.refresh_library()  # une partie des fichiers a pu être écrite
                self.refresh(force=True, recount=True)
                message = app.error_text(exc)
                app.log(f"Les bruitages n'ont pas pu être fabriqués. {message}")
                app.toast(f"Les bruitages n'ont pas pu être fabriqués. {message}", "error", 8000)

            self._pack_busy = True
            self.refresh(force=True)
            app.run_bg(work, done, failed, busy_text="Je fabrique les bruitages…")
        except Exception as exc:  # noqa: BLE001
            self._pack_busy = False
            self.refresh(force=True)
            self._fail("fabrication des bruitages", exc)

    # --- étape 3
    def pick_nation(self, key: str) -> None:
        try:
            self.app.set_nation(key)
            self._count_stale = True
            self.refresh(force=True, recount=True)
        except Exception as exc:  # noqa: BLE001
            self._fail("choix de la nation", exc)

    # --- étape 4
    def test_or_stop(self) -> None:
        """Le bouton de la carte « En jeu » : coupe le son qui joue, sinon en lance un."""
        if self._playing():
            self.stop_sounds()
        else:
            self.test_sound()

    def test_sound(self) -> None:
        """Joue un son tout de suite (hors du fil principal : la lecture du fichier peut durer)."""
        if self._test_busy:
            return
        app = self.app
        engine = app.engine
        try:
            def work() -> bool:
                return bool(engine.trigger("reload", force=True, source="test"))

            def done(played: bool) -> None:
                self._test_busy = False
                self.refresh(force=True)
                self._tell_test(played)

            def failed(exc: BaseException) -> None:
                self._test_busy = False
                self.refresh(force=True)
                self._fail("essai d'un son", exc)

            self._test_busy = True
            self.refresh(force=True)
            app.run_bg(work, done, failed)
        except Exception as exc:  # noqa: BLE001
            self._test_busy = False
            self.refresh(force=True)
            self._fail("essai d'un son", exc)

    def _tell_test(self, played: bool) -> None:
        app = self.app
        audio = app.engine.audio
        if not played:
            error = getattr(audio, "error", None)
            if error:
                why = f"Le son ne marche pas sur ce PC ({str(error).strip().rstrip('.')})."
            elif getattr(audio, "cable", None) is None and getattr(audio, "monitor", None) is None:
                why = "Ni le faux micro ni ton casque ne marchent. Regarde l'étape 1."
            else:
                why = "La raison est dans le journal d'activité, en bas de cette page."
            app.toast(f"Le son n'est pas parti. {why}", "error", 7000)
            return
        last = app.engine.last_played
        path = getattr(last, "path", None)
        if path:
            what = f"Son joué : « {Path(path).stem} »."
        elif self._counts.total == 0:
            what = "Bip de test joué (tu n'as pas encore de son)."
        else:
            what = "Bip de test joué (aucun son n'est prêt pour ta nation)."
        cable = getattr(audio, "cable", None) is not None
        monitor = getattr(audio, "monitor", None) is not None
        if cable and monitor:
            app.toast(f"{what} Il part dans le faux micro, et tu l'entends dans ton casque.", "ok")
        elif cable:
            app.toast(f"{what} Il part dans le faux micro. Tu ne l'entends pas toi-même : "
                      "« M'entendre dans le casque » est décoché dans Réglages.", "ok", 6000)
        else:
            app.toast(f"{what} Tu l'entends dans ton casque, mais tes coéquipiers ne "
                      "l'entendront pas tant que le faux micro manque (étape 1).", "warn", 7000)

    def stop_sounds(self) -> None:
        try:
            self.app.stop_sounds()
            self.refresh()
        except Exception as exc:  # noqa: BLE001
            self._fail("arrêt des sons", exc)

    # ================================================================ journal d'activité
    def _paint_log(self) -> None:
        c = theme.colors
        self.log_view.configure(background=c["wave_bg"], foreground=c["fg"],
                                insertbackground=c["fg"], selectbackground=c["hover"],
                                selectforeground=c["fg"])
        self.log_view.tag_configure("stamp", foreground=c["muted"])

    def _on_log(self) -> None:
        """Une ligne vient d'être ajoutée à ``app.activity``."""
        try:
            stamp, text = self.app.activity[-1]
        except (IndexError, ValueError):
            return
        self._log_last_text = f"{stamp}  {text}"
        if self.visible:
            self._fit_log_last()
        if self._log_open and self.visible and not self._log_stale:
            self._append_log([(stamp, text)])
        else:
            self._log_stale = True

    def _fit_log_last(self) -> None:
        """Dernière ligne du journal, à droite du lien : coupée proprement si elle est trop longue."""
        text = "" if self._log_open else self._log_last_text
        width = self.log_last.winfo_width()
        if text and width > 1:
            try:
                def measure(value: str) -> int:
                    return int(self.tk.call("font", "measure", theme.font("small"), value))

                if measure(text) > width:
                    low, high = 0, len(text)
                    while low < high:  # plus long début qui tient avec « … »
                        middle = (low + high + 1) // 2
                        if measure(text[:middle].rstrip() + "…") <= width:
                            low = middle
                        else:
                            high = middle - 1
                    text = text[:low].rstrip() + "…" if low > 3 else ""
            except tk.TclError:
                text = text[:60]
        elif width <= 1:
            text = ""
        if str(self.log_last.cget("text")) != text:
            self.log_last.configure(text=text)

    def _append_log(self, lines: list[tuple[str, str]]) -> None:
        view = self.log_view
        at_end = view.yview()[1] >= 0.999
        view.configure(state="normal")
        for stamp, text in lines:
            view.insert("end", f"{stamp}  ", ("stamp",), f"{text}\n")
        extra = int(view.index("end-1c").split(".")[0]) - 1 - LOG_LINES
        if extra > 0:
            view.delete("1.0", f"{extra + 1}.0")
        view.configure(state="disabled")
        if at_end:
            view.see("end")

    def _fill_log(self) -> None:
        view = self.log_view
        view.configure(state="normal")
        view.delete("1.0", "end")
        view.configure(state="disabled")
        self._append_log(list(self.app.activity)[-LOG_LINES:])
        view.see("end")
        self._log_stale = False

    def toggle_log(self) -> None:
        """Affiche ou cache le journal d'activité."""
        try:
            self._log_open = not self._log_open
            if self._log_open:
                self.log_toggle.configure(text="Cacher le journal d'activité")
                self.log_card.pack(fill="x", pady=(px(8), px(14)))
                self._paint_log()  # (le thème a pu changer pendant qu'il était replié)
                self._fill_log()
                self._fit_log_last()
                if self.scroller is not None:
                    self.after_idle(self._show_log_card)
            else:
                self.log_toggle.configure(text="Afficher le journal d'activité")
                self.log_card.pack_forget()
                self._fit_log_last()
        except Exception as exc:  # noqa: BLE001
            self._fail("journal d'activité", exc)

    def _show_log_card(self) -> None:
        if self._log_open and self.scroller is not None:
            self.update_idletasks()
            self.scroller.scroll_to_bottom()

    def copy_log(self) -> None:
        try:
            self.app.copy_log()
        except Exception as exc:  # noqa: BLE001
            self._fail("copie du journal", exc)


__all__ = ["HomePage", "Step", "Counts", "Flow", "VBCABLE_URL", "mic_step", "sounds_step",
           "nation_step", "battle_line", "trigger_text", "last_text", "session_text", "headline",
           "count_sounds",
           "plural"]
