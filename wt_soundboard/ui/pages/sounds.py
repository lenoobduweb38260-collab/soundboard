"""Page « Mes sons » : les sons d'une nation et d'un événement, et tout ce qui sert à en ajouter.

La liste réutilise ses lignes d'une nation à l'autre (rien n'est recréé à chaque rafraîchissement),
et la lecture du dossier (durées comprises) se fait dans un fil de travail.
"""

from __future__ import annotations

import dataclasses
import logging
import random
import sys
import time
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import filedialog, ttk
from typing import Any, Callable

from wt_soundboard import clips, fx, sync
from wt_soundboard.library import AUDIO_EXTS, VOLUME_MAX, LibraryError, SoundEntry
from wt_soundboard.nations import COMMON, NATIONS
from wt_soundboard.ui import flags, theme, widgets
from wt_soundboard.ui.pages.base import Page
from wt_soundboard.ui.theme import px


_KEY_TAKEN = "sert maintenant ailleurs"  # même mots que pads.KEY_TAKEN (touche reprise)


def _bring_back_pad(app: Any, trashed: Path, back: Path) -> str:
    """Un son remis depuis la corbeille : s'il est revenu dans « Boutons », son bouton aussi
    (voir ``pads.bring_back_pad``). Rend la phrase à dire, ou "" si aucun bouton n'a été refait."""
    from wt_soundboard.ui.pages import pads  # (pas en tête : les pages se chargent à la demande)

    try:
        return pads.bring_back_pad(app, trashed, back)
    except Exception:  # noqa: BLE001 - le son, lui, est bien revenu
        logging.getLogger(__name__).warning("Bouton non refait après la corbeille", exc_info=True)
        return ""

EVENT_LABELS = widgets.EVENT_LABELS
SYNC_TEXT = "⟳ Récupérer les voix"  # même nom et symbole que l'Accueil (home.VOICES_TEXT)
GITHUB_ORIGIN = "toute prête"  # colonne « Origine » d'une voix récupérée sur Internet
COMMON_LABEL = "Toutes les nations"

# colonnes de la liste (pixels logiques) : case, [nom], durée, origine, volume, boutons
COL_CHECK, COL_DURATION, COL_ORIGIN, COL_VOLUME, COL_ACTIONS = 40, 58, 88, 152, 132
CAPTURE_LONG, CAPTURE_SHORT = "🎧 Depuis le son du jeu", "🎧 Son du jeu"
FIRST_ROWS = 16  # lignes créées tout de suite (celles qu'on voit)
ROWS_PER_PASS = 5  # puis par petits paquets, l'écran se redessine entre deux : rien ne se fige
MAX_ROWS = 400  # lignes affichées au plus (vers 1 170, Tk ne sait plus dessiner la liste)
MAX_TRASH_LINES = 400  # pareil pour la fenêtre « Corbeille »
VOLUME_SAVE_MS = 350  # le volume est rangé quand le curseur s'arrête
REFRESH_TICKS = 40  # relit le dossier toutes les 5 s environ (fichiers posés à la main)
UNDO_MS = 8000
DOUBLE_CLICK_S = 0.5  # un 2e clic aussi rapproché sur une ligne qui vient de changer de son est ignoré
TRASH_FIRST_LINES = 16  # fenêtre Corbeille : lignes créées tout de suite, puis par paquets


# ---------------------------------------------------------------- aides (remplaçables dans les essais)
def ask_files(parent: tk.Misc) -> list[str]:
    """Fenêtre « choisir des fichiers » (plusieurs à la fois)."""
    patterns = " ".join(f"*{ext}" for ext in sorted(AUDIO_EXTS))
    chosen = filedialog.askopenfilenames(
        parent=parent, title="Choisis un ou plusieurs sons",
        filetypes=[("Sons", patterns), ("Tous les fichiers", "*.*")])
    return [str(p) for p in (chosen or ())]


def open_url(url: str) -> bool:
    """Ouvre une adresse dans le navigateur ; False si rien ne s'est ouvert."""
    return bool(webbrowser.open(url))


def post_menu(menu: tk.Menu, x: int, y: int) -> None:
    """Affiche un menu à cet endroit de l'écran."""
    try:
        menu.tk_popup(x, y)
    finally:
        menu.grab_release()


def place_label(nation: str, event: str = "") -> str:
    """« France · Rechargement »."""
    name = COMMON_LABEL if nation == COMMON else NATIONS.get(nation, "Boutons" if nation == "pads"
                                                               else nation)
    return f"{name} · {EVENT_LABELS.get(event, event)}" if event else name


def _refused_count(lib: Any) -> int:
    """Voix toutes prêtes supprimées par le joueur (0 si la bibliothèque ne le sait pas)."""
    count = getattr(lib, "refused_count", None)
    try:
        return int(count()) if callable(count) else 0
    except Exception:  # noqa: BLE001 - ce n'est qu'un compteur affiché
        return 0


def _forget_refused(lib: Any) -> int:
    forget = getattr(lib, "forget_refused", None)
    return int(forget()) if callable(forget) else 0


def duration_text(seconds: float) -> str:
    """« 1,4 s », « 1 min 05 », ou un tiret si la durée n'est pas connue."""
    if not seconds or seconds <= 0:
        return "—"
    if seconds < 60:
        return f"{seconds:.1f} s".replace(".", ",")
    return f"{int(seconds // 60)} min {int(seconds % 60):02d}"


def _columns(frame: ttk.Frame) -> None:
    """Mêmes colonnes pour l'en-tête et pour chaque ligne."""
    for col, width in ((0, COL_CHECK), (2, COL_DURATION), (3, COL_ORIGIN), (4, COL_VOLUME),
                       (5, COL_ACTIONS)):
        frame.columnconfigure(col, minsize=px(width))
    frame.columnconfigure(1, weight=1)


class _Row:
    """Une ligne de la liste. Elle est gardée et réutilisée : ``bind`` ne change que ce qui diffère."""

    def __init__(self, page: "SoundsPage", parent: tk.Misc):
        self.page = page
        self.entry: SoundEntry | None = None
        self.shown = False
        self.playing = False
        self.flash = False
        self.vol_job: str | None = None
        self._name_shown: tuple[str, int, str] | None = None
        self.broken = False
        self._style = ""
        self._acted: tuple[Path, float] | None = None  # dernier clic sur un bouton de la ligne
        f = self.frame = ttk.Frame(parent)
        _columns(f)
        self.enabled = tk.BooleanVar(master=f, value=True)
        self.check = ttk.Checkbutton(f, variable=self.enabled, command=lambda: page.toggle_sound(self))
        self.check.grid(row=0, column=0, sticky="w", padx=(px(8), 0))
        self.name = ttk.Label(f, anchor="w")
        self.name.grid(row=0, column=1, sticky="ew", padx=(0, px(8)))
        self.duration = ttk.Label(f, anchor="e", style="Muted.TLabel")
        self.duration.grid(row=0, column=2, sticky="e", padx=(0, px(12)))
        self.origin = ttk.Label(f, anchor="w", style="Muted.TLabel")
        self.origin.grid(row=0, column=3, sticky="w")
        self.volume = tk.DoubleVar(master=f, value=1.0)
        self.slider = widgets.Slider(f, self.volume, to=VOLUME_MAX, step=0.05, length=84,
                                     command=lambda _v: page.volume_moved(self),
                                     tip="Volume de ce son", warn_above=widgets.LOUD_FROM,
                                     warn_text=widgets.loud_warning,
                                     on_warn=lambda text: page.app.toast(text, "warn", 6000))
        self.slider.value_label.configure(width=6)
        self.slider.grid(row=0, column=4, sticky="ew", padx=(0, px(4)))
        actions = self.actions = ttk.Frame(f)
        actions.grid(row=0, column=5, sticky="e")
        self.play = self._button(actions, "▶", lambda: page.play_sound(self),
                                 lambda: "Arrêter" if self.playing else
                                 "Écouter (dans ton casque seulement)")
        self.edit = self._button(actions, "✏", lambda: page.edit_sound(self),
                                 "Modifier : rogner, volume, effets")
        self.more = self._button(actions, "•••", lambda: page.open_row_menu(self),
                                 "Renommer, ranger dans une autre nation")
        self.trash = self._button(actions, "🗑", lambda: page.remove_sound(self),
                                  "Mettre à la corbeille (tu pourras le récupérer)")
        widgets.Tooltip(self.name, self._name_tip)
        widgets.Tooltip(self.check, "Coché : l'appli peut jouer ce son. Décoché : elle le saute.")
        for widget in (f, self.name, self.duration, self.origin):
            widget.bind("<Button-3>", lambda e: page.open_row_menu(self, (e.x_root, e.y_root)),
                        add="+")

    @staticmethod
    def _button(parent: tk.Misc, text: str, command: Callable[[], None],
                tip: str | Callable[[], str]) -> ttk.Button:
        button = ttk.Button(parent, text=text, style="Flat.TButton", width=2 if len(text) < 3 else 3,
                            command=command, takefocus=0)
        button.pack(side="left")
        widgets.Tooltip(button, tip)
        return button

    def take(self) -> SoundEntry | None:
        """Le son visé par un clic sur un bouton de la ligne, ou None si le clic est à ignorer.

        Ignoré : ligne cachée, ou 2e clic d'un double-clic alors que la ligne montre déjà un
        autre son (le 1er clic a mis le sien à la corbeille, la ligne a pris le suivant).
        """
        entry = self.entry
        if entry is None or not self.shown:
            return None
        now = time.monotonic()
        last = self._acted
        if last is not None and last[0] != entry.path and now - last[1] < DOUBLE_CLICK_S:
            return None
        self._acted = (entry.path, now)
        return entry

    def _name_tip(self) -> str:
        entry = self.entry
        if entry is None:
            return ""
        return f"{entry.path.name}\n{entry.error}" if entry.error else entry.path.name

    def bind(self, entry: SoundEntry) -> None:
        old = self.entry
        if old is not None and old.path != entry.path:
            self.page.save_volume(self)  # le curseur de l'ancien son n'avait pas fini d'être rangé
            self.flash = False
        self.entry = entry
        broken = self.broken = bool(entry.error)
        if self.enabled.get() != entry.enabled:
            self.enabled.set(entry.enabled)
        if self.vol_job is None and abs(float(self.volume.get()) - entry.volume) > 1e-6:
            self.volume.set(entry.volume)
        if old is None or old.duration != entry.duration or bool(old.error) != broken:
            self.duration.configure(text="" if broken else duration_text(entry.duration))
        if old is None or old.source != entry.source or bool(old.error) != broken:
            self.origin.configure(text="" if broken else
                                  GITHUB_ORIGIN if entry.source == "github" else "à toi")
        if old is None or bool(old.error) != broken:
            # un fichier illisible : son nom et la raison prennent aussi la place de la durée
            # et de l'origine (qu'il n'a pas)
            self.name.grid_configure(columnspan=3 if broken else 1)
            # (les étiquettes vides de la durée et de l'origine cacheraient la fin du message)
            for widget in (self.duration, self.origin):
                if broken:
                    widget.grid_remove()
                else:
                    widget.grid()
            state = ["disabled"] if broken else ["!disabled"]
            for widget in (self.check, self.play, self.edit):
                widget.state(state)
            self.slider.set_state(not broken)
        self.set_playing(self.page.playing == entry.path)
        self.restyle()

    def restyle(self) -> None:
        """Nom : rouge si le fichier est illisible, gris si le son est décoché."""
        entry = self.entry
        if entry is None:
            return
        style = ("Error.TLabel" if entry.error else "Accent.TLabel" if self.flash else
                 "TLabel" if entry.enabled else "Muted.TLabel")
        if style != self._style:
            self._style = style
            self.name.configure(style=style)
        self.fit()

    def fit(self) -> None:
        """Écrit le nom ; trop long pour sa colonne, il finit par « … » (le nom entier est en info-bulle)."""
        entry = self.entry
        if entry is None:
            return
        text, width = entry.name, self.page.name_width
        if entry.error:
            text = f"{entry.name} — {entry.error}"
            width += px(COL_DURATION + COL_ORIGIN)
        key = (text, width, self._style)
        if key != self._name_shown:
            self._name_shown = key
            bold = self._style in ("Error.TLabel", "Accent.TLabel")
            self.name.configure(text=self.page.ellipsize(text, width, bold))

    def set_playing(self, playing: bool) -> None:
        if playing != self.playing:
            self.playing = playing
            self.play.configure(text="⏹" if playing else "▶")

    def show(self) -> None:
        if not self.shown:
            self.shown = True
            self.frame.pack(fill="x")

    def hide(self) -> None:
        if self.shown:
            self.shown = False
            self.frame.pack_forget()


class SoundsPage(Page):
    key = "sounds"
    title = "Mes sons"
    icon = "♪"
    subtitle = "Les sons joués quand tu tires, rangés par nation."
    scroll = False
    max_width = 1100

    # ================================================================ construction
    def build(self) -> None:
        app = self.app
        self.nation: str = self._app_nation()
        self.event: str = "reload"
        self.entries: list[SoundEntry] = []
        self.rows: list[_Row] = []
        self.playing: Path | None = None
        self.name_width = 10_000  # largeur de la colonne « Nom » (connue après le premier affichage)
        self._picked = False  # le joueur a choisi une nation ici : on ne suit plus celle du jeu
        self._loading = False
        self._dirty = False
        self._loaded_once = False
        self._focus: Path | None = None
        self._fill_job: str | None = None
        self._fit_job: str | None = None
        self._play_until: float | None = None
        self._ticks = 0
        self._counts: dict[str, dict[str, int]] = {}
        self._trash_count = 0
        self._refused = 0  # voix toutes prêtes supprimées (« Tout remettre » les fait revenir)
        self._menu_row: _Row | None = None
        self._opening = False  # un son est lu (ou un bruitage fabriqué) pour l'éditeur
        self._flag: Any = None

        # --- GitHub (à droite du titre)
        self.upload_button = ttk.Button(self.header_actions, text="Partager mes sons…",
                                        style="Link.TButton", command=self.open_upload)
        self.upload_button.pack(side="left", padx=(0, px(14)))
        widgets.Tooltip(self.upload_button,
                        "Ouvre la page GitHub où déposer tes sons pour les partager "
                        "(il faut y être connecté).")
        self.sync_button = ttk.Button(self.header_actions, text=SYNC_TEXT, command=self.sync_github)
        self.sync_button.pack(side="left")
        widgets.Tooltip(self.sync_button, "Récupérer les voix toutes prêtes, depuis Internet "
                                          "(c'est gratuit)")

        # --- nation
        self.picker = widgets.NationPicker(self.body, value=self.nation, command=self._pick_nation,
                                           include_auto=False, include_common=True, columns=11,
                                           flag=(42, 28), show_names=False)
        self.picker.pack(fill="x", pady=(0, px(8)))

        # --- carte : titre, boutons, liste
        self.card = widgets.Card(self.body, padding=14)
        self.card.pack(fill="both", expand=True)
        body = self.card.body

        head = ttk.Frame(body)
        head.pack(fill="x")
        self.flag_label = ttk.Label(head)
        self.flag_label.pack(side="left", padx=(0, px(10)))
        self.nation_label = ttk.Label(head, style="Subtitle.TLabel")
        self.nation_label.pack(side="left", padx=(0, px(16)))
        self.tabs = widgets.EventTabs(head, value=self.event, command=self._pick_event)
        self.tabs.pack(side="left")
        self.trash_button = ttk.Button(head, text="🗑 Corbeille", style="Link.TButton",
                                       command=self.open_trash)
        self.trash_button.pack(side="right")
        widgets.Tooltip(self.trash_button, "Les sons supprimés sont gardés ici : tu peux les récupérer.")

        bar = self.bar = ttk.Frame(body)
        bar.pack(fill="x", pady=(px(10), 0))
        bar.bind("<Configure>", self._fit_bar, add="+")
        self.record_button = ttk.Button(bar, text="🎙 Enregistrer ma voix", style="Accent.TButton",
                                        command=self.record_voice)
        self.record_button.pack(side="left")
        self.files_button = ttk.Button(bar, text="📁 Ajouter des fichiers…", command=self.add_files)
        self.files_button.pack(side="left", padx=(px(8), 0))
        self.capture_button = ttk.Button(bar, text=CAPTURE_LONG, command=self.go_capture)
        self.capture_button.pack(side="left", padx=(px(8), 0))
        widgets.Tooltip(self.capture_button, "Garder une réplique entendue dans le jeu")
        self.fx_button = ttk.Button(bar, text="➕ Bruitages", command=self.open_fx_menu)
        self.fx_button.pack(side="left", padx=(px(8), 0))
        widgets.Tooltip(self.fx_button, "Fabriquer un bruitage (canon, culasse, alarme…)")
        self.fx_menu = tk.Menu(self.fx_button, tearoff=0)
        self.fx_groups: dict[str, tk.Menu] = {}
        self.fx_keys: dict[str, list[str]] = {}
        for key, info in fx.EFFECTS.items():
            group = str(info.get("group") or "Autres")
            if group not in self.fx_groups:
                self.fx_groups[group] = tk.Menu(self.fx_menu, tearoff=0)
                self.fx_keys[group] = []
                self.fx_menu.add_cascade(label=group, menu=self.fx_groups[group])
            self.fx_groups[group].add_command(label=str(info.get("label", key)),
                                              command=lambda k=key: self.make_effect(k))
            self.fx_keys[group].append(key)

        self.info = widgets.WrapLabel(body, text="", style="Muted.TLabel")
        self.info.pack(fill="x", pady=(px(10), px(6)))

        # --- liste
        self.list_box = ttk.Frame(body)
        self.list_box.pack(fill="both", expand=True)
        self.list = widgets.ScrollFrame(self.list_box)
        self.columns_head = ttk.Frame(self.list_box)
        _columns(self.columns_head)
        for col, text, opts in ((0, "Actif", {"sticky": "w", "padx": (px(4), 0)}),
                                (1, "Nom", {"sticky": "w"}),
                                (2, "Durée", {"sticky": "e", "padx": (0, px(12))}),
                                (3, "Origine", {"sticky": "w"}),
                                (4, "Volume", {"sticky": "w"})):
            ttk.Label(self.columns_head, text=text, style="Small.TLabel").grid(row=0, column=col, **opts)
        self.columns_head.pack(fill="x", padx=(0, self.list.vbar.winfo_reqwidth()))
        self.head_line = ttk.Frame(self.list_box, style="Line.TFrame", height=1)
        self.head_line.pack(fill="x", pady=(px(3), px(2)))
        # (beaucoup de sons : seuls les MAX_ROWS premiers sont listés, le reste est dans le dossier)
        self.more_box = ttk.Frame(self.list_box)
        self.more_label = ttk.Label(self.more_box, text="", style="Muted.TLabel")
        self.more_label.pack(side="left")
        self.more_button = ttk.Button(self.more_box, text="📁 Ouvrir le dossier", style="Small.TButton",
                                      command=self.open_event_folder)
        self.more_button.pack(side="left", padx=(px(8), 0))
        self.more_box.pack(side="bottom", fill="x", pady=(px(4), 0))
        self.more_box.pack_forget()
        self.list.pack(fill="both", expand=True)

        # --- quand il n'y a aucun son
        self.empty = ttk.Frame(body)
        self.empty_dot = widgets.StatusDot(self.empty, "info", "Aucun son ici pour l'instant.",
                                           strong=True)
        self.empty_dot.pack(anchor="w", pady=(px(18), px(6)))
        self.empty_text = widgets.WrapLabel(self.empty, text="", style="Muted.TLabel")
        self.empty_text.pack(fill="x")
        # (pas d'Internet au 1er lancement, récupération coupée : les voix toutes prêtes)
        self.empty_sync = ttk.Button(self.empty, text=SYNC_TEXT + " toutes prêtes",
                                     command=self.sync_github)
        self.empty_sync.pack(anchor="w", pady=(px(10), 0))
        self._empty_shown = False

        # --- menu d'une ligne
        self.row_menu = tk.Menu(self, tearoff=0)
        self.row_menu.add_command(label="Renommer…", command=lambda: self._menu_do(self.rename_sound))
        self.row_menu.add_command(label="Ranger dans une autre nation…",
                                  command=lambda: self._menu_do(self.move_sound))
        self.row_menu.add_separator()
        self.row_menu.add_command(label="Mettre à la corbeille",
                                  command=lambda: self._menu_do(self.remove_sound))
        self.bind("<<ThemeChanged>>", self._restyle_menus, add="+")
        self._restyle_menus()
        self._show_place()

    def _restyle_menus(self, _event: tk.Event | None = None) -> None:
        c = theme.colors
        for menu in (self.row_menu, self.fx_menu, *self.fx_groups.values()):
            menu.configure(background=c["field"], foreground=c["fg"], activebackground=c["hover"],
                           activeforeground=c["fg"], borderwidth=0, activeborderwidth=0,
                           font=theme.font("body"))

    # ================================================================ rendez-vous du socle
    def on_show(self) -> None:
        if not self._picked:
            nation = self._app_nation()
            if nation != self.nation:
                self.nation = nation
                self.picker.set(nation)
                self._show_place()
        self._set_sync_state(self.app.syncing)
        self._ticks = 0
        self.reload()

    def _app_nation(self) -> str:
        """La nation de l'appli ; inconnue (Auto, rien vu dans le jeu) : « Toutes les nations »,
        jamais une nation choisie au hasard (le titre dit où vont les sons ajoutés).
        (``app.known_nation`` : ``current_nation`` rend « usa » quand rien n'est sûr.)"""
        known = getattr(self.app, "known_nation", None)
        nation = known() if callable(known) else self.app.current_nation()
        return nation if nation in NATIONS else COMMON

    def on_hide(self) -> None:
        self.stop_listening()
        self.save_volumes()

    def on_close(self) -> None:
        self.save_volumes()
        # une fenêtre « Enregistrer ma voix » encore ouverte tient le micro : elle le rend
        # (si elle n'a jamais été ouverte, son module n'est pas chargé : rien à faire)
        record = sys.modules.get("wt_soundboard.ui.dialogs.record")
        close_all = getattr(record, "close_all", None)
        if callable(close_all):
            close_all()

    def on_tick(self) -> None:
        if self.playing is not None and self._play_until is not None \
                and time.monotonic() > self._play_until:
            self._set_playing(None)
        self._ticks += 1
        if self._ticks % REFRESH_TICKS == 0:
            self.reload()

    def on_event(self, kind: str, payload: Any) -> None:
        if kind == "library":
            if self.visible:  # (cachée : la page relit de toute façon quand elle revient)
                self.reload()
        elif kind == "sync" and isinstance(payload, dict):
            self._set_sync_state(payload.get("state") == "start")
        elif kind == "config" and payload in (None, "ready_enabled"):
            self._show_info()

    # ================================================================ lecture du dossier
    def reload(self, focus: Path | None = None) -> None:
        """Relit les sons de la nation et de l'événement choisis (dans un fil de travail)."""
        if focus is not None:
            self._focus = Path(focus)
        if self._loading:
            self._dirty = True
            return
        self._loading, self._dirty = True, False
        nation, event, lib = self.nation, self.event, self.app.engine.library

        def work() -> tuple:
            return (nation, event, lib.entries(nation, event), lib.counts(), len(lib.trash()),
                    _refused_count(lib))

        self.app.run_bg(work, self._loaded, self._load_failed)

    def _load_failed(self, exc: BaseException) -> None:
        self._loading = False
        self.app.toast("Je n'arrive pas à lire le dossier des sons. " + self.app.error_text(exc),
                       "error", 6000)

    def _loaded(self, result: tuple) -> None:
        self._loading = False
        nation, event, entries, counts, trash, refused = result
        if (nation, event) != (self.nation, self.event):
            self.reload()
            return
        again = self._dirty
        changed = entries != self.entries or not self._loaded_once
        self._loaded_once = True
        self.entries = entries
        if counts != self._counts or (trash, refused) != (self._trash_count, self._refused):
            self._counts, self._trash_count, self._refused = counts, trash, refused
            self._show_counts()
        if changed:
            self._fill()
        self._show_info()
        self._show_focus(last=not again)
        if again:
            self.reload()

    def _fill(self) -> None:
        """Met les lignes d'accord avec ``self.entries`` : réutilise celles qui existent, crée les
        autres par petits paquets."""
        if self._fill_job is not None:
            self.after_cancel(self._fill_job)
            self._fill_job = None
        entries = self.entries[:MAX_ROWS]
        for row, entry in zip(self.rows, entries):
            row.bind(entry)
            row.show()
        for row in self.rows[len(entries):]:
            self.save_volume(row)
            row.hide()
        self._show_empty(not entries)
        self._show_more(len(self.entries) - len(entries))
        if len(self.rows) < len(entries):
            self._fill_more(FIRST_ROWS - len(self.rows))

    def _show_more(self, hidden: int) -> None:
        """« et N autres sons » sous la liste quand tout ne peut pas être affiché."""
        if hidden > 0:
            self.more_label.configure(text=f"… et {hidden} autre{'s' if hidden > 1 else ''} "
                                           f"son{'s' if hidden > 1 else ''}, dans le dossier :")
            self.more_box.pack(side="bottom", fill="x", pady=(px(4), 0), before=self.list)
        else:
            self.more_box.pack_forget()

    def open_event_folder(self) -> None:
        """Ouvre le dossier des sons affichés (nation + événement)."""
        folder = Path(self.app.engine.library.root) / self.nation / self.event
        self.app.open_folder(folder if folder.is_dir() else Path(self.app.engine.library.root))

    def _fill_more(self, count: int = ROWS_PER_PASS) -> None:
        self._fill_job = None
        entries = self.entries[:MAX_ROWS]
        stop = min(len(entries), len(self.rows) + max(ROWS_PER_PASS, count))
        for index in range(len(self.rows), stop):
            row = _Row(self, self.list.inner)
            if not self.rows:  # la première ligne donne ses largeurs à l'en-tête et aux noms
                row.actions.bind("<Configure>", self._on_actions_width, add="+")
                row.name.bind("<Configure>", self._on_name_width, add="+")
            self.rows.append(row)
            row.bind(entries[index])
            row.show()
        if len(self.rows) < len(entries):
            # d'abord ce qui attend (redessiner, souris), ensuite seulement le paquet suivant
            self._fill_job = self.after_idle(self._fill_soon)
        else:
            self._show_focus(last=not self._loading)

    def _fill_soon(self) -> None:
        self._fill_job = self.after(2, self._fill_more)

    def _show_empty(self, empty: bool) -> None:
        if empty == self._empty_shown:
            return
        self._empty_shown = empty
        if empty:
            self.list_box.pack_forget()
            self.empty.pack(fill="both", expand=True)
        else:
            self.empty.pack_forget()
            self.list_box.pack(fill="both", expand=True)

    def _show_focus(self, last: bool = True) -> None:
        """Montre (et colore un instant) le son qui vient d'être ajouté ou modifié.

        ``last`` : aucune autre lecture du dossier n'est en route ; un son introuvable n'est
        alors plus cherché (il a été rangé ailleurs).
        """
        if self._focus is None or self._fill_job is not None:
            return
        for row in self.rows[:len(self.entries)]:
            if row.entry is not None and row.entry.path == self._focus:
                self._focus = None
                row.flash = True
                row.restyle()
                self.list.see(row.frame)
                self.after(1800, lambda r=row: self._unflash(r))
                return
        if last:
            self._focus = None

    @staticmethod
    def _unflash(row: _Row) -> None:
        if row.flash:
            row.flash = False
            row.restyle()

    # ================================================================ affichage : titre, compteurs, phrase
    def _show_place(self) -> None:
        self._flag = flags.flag_image(self.nation, px(36), px(24), self)
        self.flag_label.configure(image=self._flag)
        self.nation_label.configure(text=COMMON_LABEL if self.nation == COMMON
                                    else NATIONS.get(self.nation, self.nation))

    def _show_counts(self) -> None:
        mine = self._counts.get(self.nation, {})
        self.tabs.set_counts({key: int(mine.get(key, 0)) for key in EVENT_LABELS})
        # (un nombre sous chaque drapeau, même zéro : la rangée garde toujours la même hauteur ;
        # le drapeau « Toutes les nations » est inventé : NationPicker écrit lui-même « Toutes · N »)
        badges = {nation: str(sum(self._counts.get(nation, {}).values()))
                  for nation in (*NATIONS, COMMON)}
        self.picker.set_badges(badges)
        n = self._trash_count
        self.trash_button.configure(text=f"🗑 Corbeille ({n})" if n else "🗑 Corbeille (vide)")
        self.trash_button.state(["!disabled"] if n or self._refused else ["disabled"])

    def _show_info(self) -> None:
        """La phrase sous les boutons : ce que l'appli fera avec ces sons."""
        entries = [e for e in self.entries if not e.error]
        active = sum(1 for e in entries if e.enabled)
        broken = len(self.entries) - len(entries)
        spare = int(self._counts.get(COMMON, {}).get(self.event, 0))
        kind, title = "info", "Aucun son ici pour l'instant."
        if self.nation == COMMON:
            text = ("Sons de secours : l'appli les joue pour les nations qui n'ont pas encore "
                    "leurs propres sons.")
            hint = text + " Ajoute-en avec les boutons au-dessus."
        elif active == 0 and spare:
            text = "Aucun son actif ici : en attendant, l'appli joue ceux de « Toutes les nations »."
            hint = ("En attendant, l'appli joue ceux de « Toutes les nations ». Pour avoir les "
                    "tiens : enregistre ta voix ou ajoute des fichiers avec les boutons au-dessus.")
        elif active == 0:
            text = "Aucun son actif ici : coche un son, ou ajoute-en un."
            hint = ("Enregistre ta voix, ajoute des fichiers ou fabrique un bruitage avec les "
                    "boutons au-dessus.")
            kind = "warn"
        else:
            text = ("1 son actif : l'appli le joue à chaque fois." if active == 1 else
                    f"{active} sons actifs : l'appli en choisit un au hasard à chaque fois.")
            hint = ""
        if self.event == "ready" and not self.app.cfg.get("ready_enabled", False):
            off = ("« Canon prêt » est éteint pour l'instant : allume-le dans Réglages, onglet "
                   "Déclenchement.")
            hint = f"{off} {hint}"
            # (éteint : dire que l'appli « en choisit un au hasard » serait faux)
            text = ("« Canon prêt » est éteint pour l'instant : ces sons ne sont pas joués. Pour "
                    "l'allumer : Réglages, onglet Déclenchement.")
        if broken:
            text += (" Un fichier est illisible (en rouge)." if broken == 1 else
                     f" {broken} fichiers sont illisibles (en rouge).")
        self.info.configure(text=text)
        if not self.entries:
            self.empty_dot.set(kind, title)
            self.empty_text.configure(text=hint)
            if self.info.winfo_manager():
                self.info.pack_forget()
        elif not self.info.winfo_manager():
            self.info.pack(fill="x", pady=(px(10), px(6)), before=self.list_box)

    # ================================================================ largeur de la colonne « Nom »
    def _fit_bar(self, event: tk.Event) -> None:
        """Fenêtre étroite : le bouton « son du jeu » prend son nom court, rien n'est coupé."""
        if event.widget is not self.bar:
            return
        long = str(self.capture_button.cget("text")) == CAPTURE_LONG
        needed = self.bar.winfo_reqwidth()
        if not long:
            try:
                font = theme.font("body")
                needed += (int(self.tk.call("font", "measure", font, CAPTURE_LONG))
                           - int(self.tk.call("font", "measure", font, CAPTURE_SHORT)))
            except tk.TclError:
                needed += px(70)
        if (event.width >= needed) != long:
            self.capture_button.configure(text=CAPTURE_SHORT if long else CAPTURE_LONG)

    def _on_actions_width(self, event: tk.Event) -> None:
        self.columns_head.columnconfigure(5, minsize=event.width)

    def _on_name_width(self, event: tk.Event) -> None:
        width = event.width - px(2)
        first = self.rows[0] if self.rows else None
        if first is not None and first.broken:
            # la ligne qui mesure est un fichier illisible : son nom couvre aussi les colonnes
            # « Durée » et « Origine », plus large que la colonne « Nom » des autres lignes
            width -= px(COL_DURATION + COL_ORIGIN)
        width = max(px(40), width)
        if width != self.name_width:
            self.name_width = width
            if self._fit_job is None:
                self._fit_job = self.after(60, self._fit_names)

    def _fit_names(self) -> None:
        self._fit_job = None
        for row in self.rows[:len(self.entries)]:
            row.fit()

    def ellipsize(self, text: str, width: int, bold: bool = False) -> str:
        """``text`` raccourci avec « … » pour tenir dans ``width`` pixels."""
        font = theme.font("bold" if bold else "body")

        def fits(candidate: str) -> bool:
            try:
                return int(self.tk.call("font", "measure", font, candidate)) <= width
            except tk.TclError:
                return True

        if fits(text):
            return text
        low, high = 0, len(text)
        while low < high:
            middle = (low + high + 1) // 2
            if fits(text[:middle].rstrip() + "…"):
                low = middle
            else:
                high = middle - 1
        return text[:low].rstrip() + "…"

    # ================================================================ choix de la nation, de l'événement
    def _pick_nation(self, nation: str) -> None:
        self._picked = True
        self.show_folder(nation, self.event)

    def _pick_event(self, event: str) -> None:
        self.show_folder(self.nation, event)

    def show_folder(self, nation: str, event: str, focus: Path | None = None) -> None:
        """Affiche les sons de cette nation et de cet événement."""
        if nation not in NATIONS and nation != COMMON:
            return
        if event not in EVENT_LABELS:
            event = "reload"
        if (nation, event) != (self.nation, self.event):
            self.stop_listening()
            self.save_volumes()
            self.nation, self.event = nation, event
            self.picker.set(nation)
            self.tabs.set(event)
            self._show_place()
            self._show_counts()
            self.list.scroll_to_top()
        self.reload(focus)

    # ================================================================ actions d'une ligne
    def toggle_sound(self, row: _Row) -> None:
        entry = row.entry
        if entry is None:
            return
        value = bool(row.enabled.get())
        try:
            self.app.engine.library.set_enabled(entry.path, value)
        except LibraryError as exc:
            row.enabled.set(not value)
            self.app.toast(str(exc), "error", 6000)
            return
        row.entry = dataclasses.replace(entry, enabled=value)
        self.entries = [row.entry if e.path == entry.path else e for e in self.entries]
        row.restyle()
        self._show_info()
        self.app.refresh_library()

    def volume_moved(self, row: _Row) -> None:
        """Le curseur bouge : le volume est rangé quand il s'arrête (pas à chaque pixel)."""
        if row.vol_job is not None:
            self.after_cancel(row.vol_job)
        row.vol_job = self.after(VOLUME_SAVE_MS, lambda: self.save_volume(row))

    def save_volume(self, row: _Row) -> None:
        if row.vol_job is None:
            return
        try:
            self.after_cancel(row.vol_job)
        except tk.TclError:
            pass
        row.vol_job = None
        entry = row.entry
        if entry is None:
            return
        try:
            kept = self.app.engine.library.set_volume(entry.path, float(row.volume.get()))
        except (LibraryError, tk.TclError, ValueError) as exc:
            if isinstance(exc, LibraryError):
                self.app.toast(str(exc), "error", 6000)
            return
        row.entry = dataclasses.replace(entry, volume=kept)
        self.entries = [row.entry if e.path == entry.path else e for e in self.entries]

    def save_volumes(self) -> None:
        for row in self.rows:
            self.save_volume(row)

    def play_sound(self, row: _Row) -> None:
        """Écoute dans le casque seulement (jamais dans le micro). Un second clic arrête."""
        entry = row.take()
        if entry is None:
            return
        audio = self.app.engine.audio
        if self.playing == entry.path:
            self.stop_listening()
            return
        self.save_volume(row)
        path = entry.path
        self._set_playing(path)

        def work() -> tuple[float, str | None]:
            length = audio.preview(path)
            return float(length or 0.0), getattr(audio, "preview_error", None)

        def done(result: tuple[float, str | None]) -> None:
            length, error = result
            if self.playing != path:
                return  # un autre son a été lancé entre-temps
            if length <= 0:
                self._set_playing(None)
                self.app.toast(error or "Impossible d'écouter ce son : je ne trouve ni casque "
                                        "ni haut-parleurs.", "warn", 6000)
            else:
                self._play_until = time.monotonic() + length + 0.15

        def failed(exc: BaseException) -> None:
            if self.playing == path:
                self._set_playing(None)
            self.app.toast("Impossible d'écouter ce son. " + self.app.error_text(exc), "error", 6000)

        self.app.run_bg(work, done, failed)

    def stop_listening(self) -> None:
        if self.playing is not None:
            self._set_playing(None)
            try:
                self.app.engine.audio.stop_preview()
            except Exception as exc:  # noqa: BLE001 - le son est peut-être en train de redémarrer
                self.app.log(f"Arrêt de l'écoute impossible : {exc}")

    def _set_playing(self, path: Path | None) -> None:
        self.playing = path
        self._play_until = None
        for row in self.rows[:len(self.entries)]:
            row.set_playing(path is not None and row.entry is not None and row.entry.path == path)

    def edit_sound(self, row: _Row) -> None:
        """Ouvre l'éditeur sur ce son (lecture du fichier dans un fil de travail)."""
        if self._opening:  # un éditeur est déjà en train de s'ouvrir (double-clic)
            return
        entry = row.take()
        if entry is None:
            return
        self.stop_listening()
        self.save_volume(row)
        self._opening = True

        def done(result: tuple[Any, int]) -> None:
            self._opening = False
            x, sr = result
            try:
                self.app.open_editor(x, sr, name=entry.name, nation=entry.nation, event=entry.event,
                                     source_path=entry.path, on_saved=self._saved)
            except Exception as exc:  # noqa: BLE001 - toujours une phrase pour le joueur
                self._report("Impossible d'ouvrir l'éditeur.", exc)

        def failed(exc: BaseException) -> None:
            self._opening = False
            self._report(f"Impossible d'ouvrir « {entry.name} ».", exc)

        self.app.run_bg(lambda: clips.load_clip(entry.path), done, failed,
                        busy_text="J'ouvre le son…")

    def open_row_menu(self, row: _Row, where: tuple[int, int] | None = None) -> None:
        if row.take() is None:
            return
        self._menu_row = row
        if where is None:
            where = (row.more.winfo_rootx(), row.more.winfo_rooty() + row.more.winfo_height())
        post_menu(self.row_menu, *where)

    def _menu_do(self, action: Callable[[_Row], None]) -> None:
        row = self._menu_row
        if row is not None and row.entry is not None and row.shown:
            action(row)

    def remove_sound(self, row: _Row) -> None:
        """Corbeille (récupérable). Un son de GitHub y part aussi, et ne revient pas tout seul."""
        entry = row.take()
        if entry is None:
            return
        lib = self.app.engine.library
        if self.playing == entry.path:
            self.stop_listening()
        if row.vol_job is not None:
            self.after_cancel(row.vol_job)
            row.vol_job = None
        try:
            dest = lib.remove(entry.path)
        except LibraryError as exc:
            self.app.toast(str(exc), "error", 6000)
            return

        def undo() -> None:
            try:
                back = lib.restore(dest)
            except LibraryError as exc:
                self.app.toast(str(exc), "error", 6000)
                return
            self.app.toast(f"« {entry.name} » est revenu.", "ok")
            self.app.refresh_library()
            self.show_folder(entry.nation, entry.event, focus=back)

        # la liste suit tout de suite (sans attendre la relecture du dossier) : un 2e clic
        # arrive sur une ligne qui montre déjà le bon son, et ``take`` l'ignore
        if dest == entry.path:  # (bibliothèque qui n'a fait que le décocher)
            self.entries = [dataclasses.replace(e, enabled=False) if e.path == entry.path else e
                            for e in self.entries]
            text = f"« {entry.name} » est décoché."
        else:
            self.entries = [e for e in self.entries if e.path != entry.path]
            text = (f"« {entry.name} » est dans la corbeille : il ne reviendra pas."
                    if entry.source == "github" else f"« {entry.name} » est dans la corbeille.")
        self._fill()
        self._show_info()
        self.app.toast(text, "info", UNDO_MS, action=("Annuler", undo))
        self.app.refresh_library()

    def rename_sound(self, row: _Row) -> None:
        entry = row.entry
        if entry is None:
            return
        lib = self.app.engine.library
        self.save_volume(row)
        moved: list[Path] = []

        def rename(text: str) -> str | None:
            if not text:
                return "Écris un nom."
            try:
                moved.append(lib.rename(entry.path, text))
            except LibraryError as exc:
                return str(exc)
            return None

        if widgets.ask_text(self, "Renommer le son", "Nouveau nom du son :", entry.name,
                            ok_text="Renommer", validate=rename) is None or not moved:
            return
        new = moved[-1]
        if new != entry.path:
            self._after_move(entry.path, new)
            self.app.toast(f"Renommé : « {new.stem} ».", "ok")
        self.app.refresh_library()
        self.reload(focus=new)

    def move_sound(self, row: _Row) -> widgets.Dialog | None:
        """Fenêtre « Ranger ailleurs » : choisir une autre nation ou un autre événement."""
        entry = row.entry
        if entry is None:
            return None
        lib = self.app.engine.library
        self.save_volume(row)
        dlg = widgets.Dialog(self, "Ranger ce son ailleurs")
        widgets.WrapLabel(dlg.body, text=f"Où veux-tu ranger « {entry.name} » ?").pack(fill="x")
        picker = widgets.NationPicker(dlg.body, value=entry.nation, include_auto=False,
                                      include_common=True, columns=6)
        picker.set_label(COMMON, COMMON_LABEL)  # le même nom que partout sur la page
        picker.pack(fill="x", pady=(px(10), px(6)))
        tabs = widgets.EventTabs(dlg.body, value=entry.event)
        tabs.pack(anchor="w")
        error = ttk.Label(dlg.body, text="", style="Error.TLabel", wraplength=px(440), justify="left")
        error.pack(anchor="w", pady=(px(8), 0))

        def accept() -> None:
            nation, event = picker.get(), tabs.get()
            if (nation, event) == (entry.nation, entry.event):
                error.configure(text="Il est déjà rangé ici : choisis une autre nation ou un autre "
                                     "onglet.")
                return
            try:
                new = lib.move(entry.path, nation, event)
            except LibraryError as exc:
                error.configure(text=str(exc))
                return
            dlg.close(new)
            self._after_move(entry.path, new)
            renamed = f", sous le nom « {new.stem} »" if new.stem != entry.name else ""
            self.app.toast(f"« {entry.name} » est maintenant dans {place_label(nation, event)}"
                           f"{renamed}.", "ok", 7000,
                           action=("Voir", lambda: self.show_folder(nation, event, focus=new)))
            self.app.refresh_library()

        dlg.add_button("Ranger ici", accept, style="Accent.TButton")
        dlg.add_button("Annuler", dlg.cancel)
        dlg.picker, dlg.tabs = picker, tabs  # type: ignore[attr-defined]
        dlg.accept, dlg.error = accept, error  # type: ignore[attr-defined]
        dlg.show()
        return dlg

    def _after_move(self, old: Path, new: Path) -> None:
        """Un bouton de soundboard qui jouait ce fichier doit suivre son nouveau nom."""
        try:
            if self.app.cfg.retarget_pads(old, new):
                self.app.schedule_save()
                self.app.rebind_inputs()
        except Exception as exc:  # noqa: BLE001 - le son est bien déplacé, seul le bouton ne suit pas
            self.app.log(f"Un bouton n'a pas pu suivre le son déplacé : {exc}")

    # ================================================================ corbeille
    def open_trash(self) -> widgets.Dialog:
        """Fenêtre « Corbeille » : écouter et remettre à leur place les sons supprimés.

        La corbeille ne fait que grossir (rien n'est jamais effacé) : ses lignes sont créées par
        petits paquets, et « Tout remettre » travaille dans un fil de fond. « Tout remettre »
        rend aussi les voix toutes prêtes supprimées dont le fichier n'est plus dans la
        corbeille (effacé à la main) : elles reviendront à la prochaine récupération.
        """
        app, lib = self.app, self.app.engine.library
        dlg = widgets.Dialog(self, "Corbeille")
        widgets.WrapLabel(dlg.body, text="Les sons que tu supprimes sont gardés ici, rien n'est "
                                         "effacé. « Remettre » en renvoie un à sa place.",
                          style="Muted.TLabel", wraplength=px(500)).pack(fill="x")
        zone = widgets.ScrollFrame(dlg.body)
        zone.canvas.configure(width=px(520), height=px(250))
        zone.pack(fill="both", expand=True, pady=(px(10), 0))
        empty = ttk.Label(zone.inner, text="La corbeille est vide.", style="Muted.TLabel")
        more = ttk.Label(dlg.body, text="", style="Muted.TLabel")  # « et N autres sons »
        lines: dict[Path, ttk.Frame] = {}
        pending: list[Path] = list(reversed(lib.trash()))  # (lignes pas encore créées, à l'envers)
        busy = [False]  # « Tout remettre » est en route
        refused = [_refused_count(lib)]  # voix toutes prêtes supprimées (la synchro ne les remet pas)

        def where(path: Path) -> str:
            try:
                parts = path.relative_to(lib.trash_dir).parts
            except ValueError:
                return ""
            return place_label(parts[0], parts[1] if len(parts) > 2 else "") if len(parts) > 1 else ""

        def refresh_empty() -> None:
            if not lines and not pending and not empty.winfo_manager():
                empty.pack(anchor="w", pady=px(8))
            if not lines and not pending:
                empty.configure(text="La corbeille est vide." if not refused[0] else
                                "La corbeille est vide. Tu as supprimé des voix toutes prêtes : "
                                "« Tout remettre » les fera revenir.")
            hidden = len(pending) if len(lines) >= MAX_TRASH_LINES else 0
            if hidden:
                more.configure(text=f"… et {hidden} autre{'s' if hidden > 1 else ''} "
                                    f"son{'s' if hidden > 1 else ''} (« 📁 Ouvrir le dossier » "
                                    "les montre, « Tout remettre » les remet aussi).")
                if not more.winfo_manager():
                    more.pack(fill="x", pady=(px(6), 0))
            elif more.winfo_manager():
                more.pack_forget()
            all_button.state(["disabled"] if busy[0] or not (lines or pending or refused[0])
                             else ["!disabled"])

        def drop_line(path: Path, timers: bool = True) -> None:
            line = lines.pop(path, None)
            if line is not None:
                if timers:
                    widgets.cancel_timers(line)
                line.destroy()
            elif path in pending:
                pending.remove(path)

        def restore(path: Path, quiet: bool = False) -> Path | None:
            if busy[0]:
                return None
            try:
                back = lib.restore(path)
            except LibraryError as exc:
                app.toast(str(exc), "error", 6000)
                return None
            drop_line(path)
            pad_text = _bring_back_pad(app, path, back)  # un son des boutons : son bouton aussi
            if not quiet:
                refused[0] = _refused_count(lib)  # (une voix toute prête n'est plus supprimée)
                app.toast(pad_text or f"« {back.stem} » est revenu dans {where(path) or 'tes sons'}.",
                          "ok")
                app.refresh_library()
                if pending and len(lines) < MAX_TRASH_LINES:
                    add_lines(1)  # une place libre : le son suivant de la corbeille apparaît
                refresh_empty()
            return back

        def restore_all() -> None:
            if busy[0]:
                return
            paths = [*lines, *reversed(pending)]
            if not paths and not refused[0]:
                return
            busy[0] = True
            refresh_empty()
            put_back: list[tuple[Path, Path]] = []  # (dans la corbeille, remis ici)

            def work() -> tuple[list[Path], list[str], int]:
                back: list[Path] = []
                errors: list[str] = []
                for path in paths:
                    try:
                        where_now = lib.restore(path)
                    except LibraryError as exc:
                        errors.append(str(exc))
                    else:
                        back.append(path)
                        put_back.append((path, where_now))
                forgotten = 0
                if not errors:  # tout est remis : les voix effacées de la corbeille reviendront
                    try:
                        forgotten = _forget_refused(lib)
                    except LibraryError as exc:
                        errors.append(str(exc))
                return back, errors, forgotten

            def done(result: tuple[list[Path], list[str], int]) -> None:
                busy[0] = False
                back, errors, forgotten = result
                refused[0] = _refused_count(lib)
                if not dlg.closed:
                    widgets.cancel_timers(zone.inner)  # (une fois pour toutes les lignes)
                    for path in back:
                        drop_line(path, timers=False)
                    refresh_empty()
                n = len(back)
                pads_back = bring_back_pads()
                if n:
                    app.toast("1 son est revenu à sa place." if n == 1 else
                              f"{n} sons sont revenus à leur place.", "ok")
                if len(pads_back) == 1:  # (sa touche, ou qu'elle sert maintenant ailleurs)
                    app.toast(pads_back[0], "ok", 6000)
                elif pads_back:
                    lost = sum(1 for text in pads_back if _KEY_TAKEN in text)
                    app.toast(f"{len(pads_back)} boutons sont revenus dans « Boutons »."
                              + (" Certains ont perdu leur touche, qui sert maintenant ailleurs : "
                                 "donne-leur-en une autre." if lost else ""), "ok", 6000)
                if forgotten:
                    app.toast("Les voix toutes prêtes que tu avais supprimées reviendront à la "
                              "prochaine récupération.", "ok", 6000)
                if errors:
                    more = f" (et {len(errors) - 1} autre(s))" if len(errors) > 1 else ""
                    app.toast(errors[0] + more, "error", 7000)
                app.refresh_library()

            def bring_back_pads() -> list[str]:
                """Les sons des boutons remis : leurs boutons aussi (une seule fois)."""
                done_pairs, put_back[:] = list(put_back), []
                return [text for old, new in done_pairs if (text := _bring_back_pad(app, old, new))]

            def failed(exc: BaseException) -> None:
                busy[0] = False
                if not dlg.closed:
                    refresh_empty()
                bring_back_pads()  # (ceux déjà remis avant la panne)
                app.refresh_library()
                self._report("Je n'ai pas pu tout remettre.", exc)

            app.run_bg(work, done, failed, busy_text="Je remets tes sons…")

        def listen(path: Path) -> None:
            audio = app.engine.audio

            def done(result: tuple[float, str | None]) -> None:
                if result[0] <= 0:
                    app.toast(result[1] or "Impossible d'écouter ce son.", "warn", 6000)

            app.run_bg(lambda: (float(audio.preview(path) or 0.0),
                                getattr(audio, "preview_error", None)),
                       done, lambda exc: app.toast("Impossible d'écouter ce son.", "warn", 6000))

        def add_line(path: Path) -> None:
            line = ttk.Frame(zone.inner)
            line.pack(fill="x", pady=px(1))
            line.columnconfigure(0, weight=1)
            ttk.Label(line, text=self.ellipsize(path.stem, px(210)), anchor="w").grid(
                row=0, column=0, sticky="w")
            ttk.Label(line, text=where(path), style="Small.TLabel").grid(row=0, column=1, sticky="e",
                                                                        padx=px(10))
            play = ttk.Button(line, text="▶", style="Flat.TButton", width=2,
                              command=lambda p=path: listen(p))
            play.grid(row=0, column=2)
            widgets.Tooltip(play, "Écouter (dans ton casque seulement)")
            back = ttk.Button(line, text="Remettre", style="Small.TButton",
                              command=lambda p=path: restore(p))
            back.grid(row=0, column=3, padx=(px(4), px(4)))
            line.restore_button = back  # type: ignore[attr-defined]
            lines[path] = line

        def add_lines(count: int = ROWS_PER_PASS) -> None:
            if dlg.closed:
                return
            for _ in range(count):
                if not pending or len(lines) >= MAX_TRASH_LINES:
                    break
                add_line(pending.pop())
            if pending and len(lines) < MAX_TRASH_LINES:  # d'abord redessiner, puis le paquet suivant
                dlg.after_idle(lambda: None if dlg.closed else dlg.after(2, add_lines))
            refresh_empty()

        dlg.add_button("Fermer", dlg.cancel, style="Accent.TButton")
        all_button = dlg.add_button("Tout remettre", restore_all, side="left")
        dlg.add_button("📁 Ouvrir le dossier", lambda: app.open_folder(lib.trash_dir), side="left")
        dlg.lines, dlg.pending = lines, pending  # type: ignore[attr-defined]
        dlg.restore, dlg.restore_all = restore, restore_all  # type: ignore[attr-defined]
        dlg.all_button, dlg.empty = all_button, empty  # type: ignore[attr-defined]
        dlg.on_closed = lambda _result: app.engine.audio.stop_preview()
        add_lines(TRASH_FIRST_LINES)
        dlg.show()
        return dlg

    # ================================================================ boutons du haut
    def record_voice(self) -> None:
        self.stop_listening()
        try:
            self.app.open_recorder(nation=self.nation, event=self.event, on_saved=self._saved)
        except Exception as exc:  # noqa: BLE001
            self._report("Impossible d'ouvrir l'enregistrement.", exc)

    def add_files(self) -> None:
        """Copie des fichiers choisis dans la nation et l'événement affichés."""
        try:
            chosen = ask_files(self.app)
        except tk.TclError as exc:
            self._report("Impossible d'ouvrir la fenêtre de choix des fichiers.", exc)
            return
        if not chosen:
            return
        nation, event, lib = self.nation, self.event, self.app.engine.library

        def work() -> tuple[list[Path], list[str]]:
            added: list[Path] = []
            errors: list[str] = []
            for src in chosen:
                try:
                    added.append(lib.add_file(Path(src), nation, event))
                except LibraryError as exc:
                    errors.append(str(exc))
                except OSError as exc:
                    errors.append(f"{Path(src).name} : impossible de lire ce fichier "
                                  f"({exc.strerror or 'erreur du disque'}).")
            return added, errors

        def done(result: tuple[list[Path], list[str]]) -> None:
            added, errors = result
            if added:
                n = len(added)
                self.app.toast(("1 son ajouté" if n == 1 else f"{n} sons ajoutés")
                               + f" dans {place_label(nation, event)}.", "ok")
                self.app.refresh_library()
                self.show_folder(nation, event, focus=added[0])
            if errors:
                self._show_refused(errors, len(chosen))

        self.app.run_bg(work, done, lambda exc: self._report("L'ajout des fichiers a échoué.", exc),
                        busy_text="J'ajoute tes fichiers…")

    def _show_refused(self, errors: list[str], total: int) -> widgets.Dialog:
        """Fichiers refusés : une ligne par fichier, avec la raison."""
        n = len(errors)
        dlg = widgets.Dialog(self, "Fichiers non ajoutés")
        head = ("Ce fichier n'a pas pu être ajouté :" if n == 1 and total == 1 else
                "1 fichier n'a pas pu être ajouté :" if n == 1 else
                f"{n} fichiers n'ont pas pu être ajoutés :")
        ttk.Label(dlg.body, text=head, style="Strong.TLabel").pack(anchor="w", pady=(0, px(6)))
        holder: tk.Misc = dlg.body
        if n > 6:
            zone = widgets.ScrollFrame(dlg.body)
            zone.canvas.configure(width=px(470), height=px(240))
            zone.pack(fill="both", expand=True)
            holder = zone.inner
        for message in errors:
            widgets.StatusDot(holder, "error", message, wrap=True).pack(fill="x", pady=px(3))
        ttk.Frame(dlg.body, width=px(470)).pack()
        dlg.errors = list(errors)  # type: ignore[attr-defined]
        dlg.add_button("OK", lambda: dlg.close(True), style="Accent.TButton")
        dlg.show()
        return dlg

    def go_capture(self) -> None:
        self.app.show_page("capture")

    def open_fx_menu(self) -> None:
        """Le menu des bruitages, sous son bouton."""
        button = self.fx_button
        post_menu(self.fx_menu, button.winfo_rootx(), button.winfo_rooty() + button.winfo_height())

    def make_effect(self, key: str) -> None:
        """Fabrique un bruitage (dans un fil de travail) puis l'ouvre dans l'éditeur."""
        if not fx.available() or self.app.fx_ok is False:
            self.app.toast("Les bruitages ne marchent pas sur ce PC : il manque un morceau de "
                           "l'appli. Retélécharge-la.", "warn", 7000)
            return
        if self._opening:  # un bruitage ou un son est déjà en train de s'ouvrir
            return
        label = str(fx.EFFECTS.get(key, {}).get("label", key))
        nation, event = self.nation, self.event
        seed = random.randrange(10_000)
        self._opening = True

        def done(result: tuple[Any, int]) -> None:
            self._opening = False
            x, sr = result
            try:
                self.app.open_editor(x, sr, name=label, nation=nation, event=event,
                                     on_saved=self._saved)
            except Exception as exc:  # noqa: BLE001
                self._report("Impossible d'ouvrir l'éditeur.", exc)

        def failed(exc: BaseException) -> None:
            self._opening = False
            self._report("Le bruitage n'a pas pu être fabriqué.", exc)

        self.app.run_bg(lambda: fx.generate(key, seed=seed), done, failed,
                        busy_text="Je fabrique le bruitage…")

    def sync_github(self) -> None:
        self.app.sync_sounds()

    def _set_sync_state(self, running: bool) -> None:
        for button in (self.sync_button, self.empty_sync):
            button.state(["disabled"] if running else ["!disabled"])
        self.sync_button.configure(text=SYNC_TEXT + "…" if running else SYNC_TEXT)

    def open_upload(self) -> None:
        """Ouvre la page GitHub où déposer des sons pour la nation et l'événement affichés."""
        cfg = self.app.cfg
        repo = str(cfg.get("github_repo", "") or "").strip()
        if not repo:
            self.app.toast("Aucune adresse GitHub n'est indiquée dans Réglages.", "info")
            return
        url = sync.upload_url(repo, str(cfg.get("github_branch", "") or ""), self.nation, self.event)
        place = place_label(self.nation, self.event)

        def done(opened: bool) -> None:
            if opened:
                self.app.toast(f"J'ouvre GitHub dans ton navigateur, dossier {place}. Dépose tes "
                               f"sons sur la page, valide, puis reviens cliquer sur « {SYNC_TEXT} ».",
                               "info", 9000)
            else:
                failed(None)

        def failed(_exc: BaseException | None) -> None:
            try:
                self.clipboard_clear()
                self.clipboard_append(url)
                self.app.toast("Je n'arrive pas à ouvrir ton navigateur. L'adresse est copiée : "
                               "colle-la dans ton navigateur.", "warn", 9000)
            except tk.TclError:
                self.app.toast(f"Je n'arrive pas à ouvrir ton navigateur. L'adresse : {url}",
                               "warn", 0)

        self.app.run_bg(lambda: open_url(url), done, failed)

    # ================================================================ divers
    def _saved(self, path: Path) -> None:
        """Un son vient d'être enregistré (éditeur, micro) : on le montre.

        (Pas de ``clear_cache`` : la bibliothèque relit d'elle-même un fichier dont la date ou
        la taille a changé, et vider son cache ferait relire tous les sons joués en partie.)
        """
        try:
            entry = self.app.engine.library.entry(path)
        except LibraryError:
            self.reload()
            return
        if entry.nation in NATIONS or entry.nation == COMMON:
            if self.visible:
                self.show_folder(entry.nation, entry.event or "reload", focus=entry.path)
            else:
                self.nation, self.event = entry.nation, entry.event or "reload"
                self.picker.set(self.nation)
                self.tabs.set(self.event)
                self._show_place()
                self._focus = entry.path
        else:
            self.reload()

    def _report(self, what: str, exc: BaseException) -> None:
        """Une erreur d'une action du joueur : une phrase en français, le détail au journal."""
        detail = self.app.error_text(exc)
        self.app.log(f"{what} ({type(exc).__name__} : {exc})")
        self.app.toast(f"{what} {detail}", "error", 7000)
