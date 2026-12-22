"""Page « Boutons » : la soundboard libre. Un clic ou une touche = le son part dans le micro.

Les boutons sont dans la config (``cfg["pads"]``) ; leurs sons dans ``sounds/pads/``. Après chaque
changement : ``app.rebind_inputs()`` (les touches), ``app.schedule_save()`` et, si un fichier a
bougé, ``app.refresh_library()``. Rien n'est jamais effacé : un son enlevé part à la corbeille.
"""

from __future__ import annotations

import logging
import random
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, ttk
from typing import Any, Callable

from wt_soundboard import clips, fx
from wt_soundboard.library import LibraryError
from wt_soundboard.nations import PADS
from wt_soundboard.ui import theme, widgets
from wt_soundboard.ui.pages.base import Page
from wt_soundboard.ui.theme import px
from wt_soundboard.ui.widgets import WrapLabel, key_label

log = logging.getLogger(__name__)

TILE_MIN = 190  # largeur minimum d'un bouton (pixels logiques) : 4 colonnes dans la fenêtre normale
MAX_COLUMNS = 8
BATCH = 24  # cases fabriquées d'un coup : au-delà, la suite vient par paquets (fenêtre fluide)
MAX_LABEL = 40  # lettres dans le nom d'un bouton
VOLUME_MAX = 2.0
VOLUME_STEP = 0.05
UNDO_MS = 8000
AUDIO_EXTS = (".wav", ".mp3", ".ogg", ".flac")
FILE_TYPES = [("Sons", "*.wav *.mp3 *.ogg *.flac"), ("Tous les fichiers", "*.*")]


# ---------------------------------------------------------------- aides (remplaçables dans les essais)
def ask_files(parent: tk.Misc, multiple: bool = True) -> list[str]:
    """Fenêtre « choisir un son » (plusieurs à la fois si ``multiple``)."""
    if multiple:
        chosen = filedialog.askopenfilenames(parent=parent, filetypes=FILE_TYPES,
                                             title="Choisis un ou plusieurs sons")
        return [str(p) for p in (chosen or ())]
    one = filedialog.askopenfilename(parent=parent, filetypes=FILE_TYPES, title="Choisis un son")
    return [str(one)] if one else []


def clean_label(text: Any) -> str:
    """Nom d'un bouton : une seule ligne, pas trop long."""
    return " ".join(str(text or "").split())[:MAX_LABEL].strip()


def fit_lines(text: str, width: int, measure: Callable[[str], int], lines: int = 2) -> str:
    """Coupe ``text`` en ``lines`` lignes au plus de ``width`` pixels (« … » si ça ne tient pas)."""
    words = text.split()
    if not words or width <= 0:
        return text
    out: list[str] = []
    current = ""
    rest = list(words)
    while rest and len(out) < lines:
        word = rest[0]
        trial = f"{current} {word}".strip()
        if measure(trial) <= width:
            current = trial
            rest.pop(0)
            continue
        if not current:  # un mot plus large que le bouton : on le coupe
            cut = word
            while len(cut) > 1 and measure(cut + "…") > width:
                cut = cut[:-1]
            out.append(cut + "…")
            rest = []
            current = ""
            break
        out.append(current)
        current = ""
    if current and len(out) < lines:
        out.append(current)
        current = ""
    if (rest or current) and out:  # il restait des mots : la dernière ligne finit par « … »
        last = out[-1]
        while len(last) > 1 and measure(last + "…") > width:
            last = last[:-1]
        out[-1] = last.rstrip() + "…"
    return "\n".join(out)


# ---------------------------------------------------------------- le gros bouton
class PadButton(tk.Label):
    """Gros bouton d'un pad : nom sur deux lignes, coloré pendant que le son joue.

    ``invoke()`` fait comme un clic. ``set_state(playing=…, missing=…)`` change son allure.
    """

    def __init__(self, parent: tk.Misc, text: str, command: Callable[[], None]):
        super().__init__(parent, text=text, font=theme.font("big"), height=2, cursor="hand2",
                         takefocus=1, borderwidth=0, justify="center", anchor="center",
                         padx=px(6), pady=px(10), highlightthickness=max(1, px(1)))
        self.full_text = text
        self.command = command
        self.playing = False
        self.missing = False
        self._hover = False
        self._pressed = False
        self._width = 0
        self.bind("<Enter>", lambda _e: self._set(hover=True), add="+")
        self.bind("<Leave>", lambda _e: self._set(hover=False, pressed=False), add="+")
        self.bind("<ButtonPress-1>", lambda _e: self._set(pressed=True), add="+")
        self.bind("<ButtonRelease-1>", self._release, add="+")
        self.bind("<Return>", lambda _e: self.invoke(), add="+")
        self.bind("<space>", lambda _e: self.invoke(), add="+")
        self.bind("<FocusIn>", lambda _e: self.paint(), add="+")
        self.bind("<FocusOut>", lambda _e: self.paint(), add="+")
        self.bind("<Configure>", self._on_configure, add="+")
        self.bind("<<ThemeChanged>>", lambda _e: self.paint(), add="+")
        self.paint()

    def invoke(self) -> None:
        self.command()

    def _release(self, _event: tk.Event) -> None:
        was = self._pressed
        self._set(pressed=False)
        if was and self._hover:
            self.invoke()

    def _set(self, hover: bool | None = None, pressed: bool | None = None) -> None:
        if hover is not None:
            self._hover = hover
        if pressed is not None:
            self._pressed = pressed
        self.paint()

    def set_text(self, text: str) -> None:
        if text != self.full_text:
            self.full_text = text
            self._fit()

    def set_state(self, *, playing: bool | None = None, missing: bool | None = None) -> None:
        changed = False
        if playing is not None and playing != self.playing:
            self.playing, changed = playing, True
        if missing is not None and missing != self.missing:
            self.missing, changed = missing, True
        if changed:
            self.paint()

    def _measure(self, text: str) -> int:
        try:
            return int(self.tk.call("font", "measure", theme.font("big"), text))
        except tk.TclError:
            return len(text) * px(10)

    def _on_configure(self, event: tk.Event) -> None:
        if abs(event.width - self._width) > 2:
            self._width = event.width
            self._fit()

    def _fit(self) -> None:
        room = self._width - 2 * px(6) - 2 * max(1, px(1)) - px(4)
        text = fit_lines(self.full_text, room, self._measure) if room > px(40) else self.full_text
        if str(self.cget("text")) != text:
            self.configure(text=text)

    def paint(self) -> None:
        c = theme.colors
        if self.playing:
            bg, fg = c["accent"], c["accent_fg"]
        elif self._pressed:
            bg, fg = c["border"], c["fg"]
        elif self._hover:
            bg, fg = c["hover"], c["fg"]
        else:
            bg, fg = c["field"], c["fg"]
        if self.missing and not self.playing:
            fg = c["faint"]
        try:
            focused = self.focus_get() is self
        except (tk.TclError, KeyError):
            focused = False
        edge = c["accent"] if (focused or self.playing) else c["border"]
        self.configure(background=bg, foreground=fg, activebackground=bg, activeforeground=fg,
                       highlightbackground=edge, highlightcolor=edge)


# ---------------------------------------------------------------- une case de la grille
class PadTile(ttk.Frame):
    """Un bouton de la grille : le gros bouton, sa touche, son volume, modifier / enlever."""

    def __init__(self, parent: tk.Misc, page: "PadsPage", pad: dict[str, Any]):
        super().__init__(parent, style="Card.TFrame", padding=px(9))
        self.page = page
        self.pad_id: str = pad["id"]
        self._volume_busy = False
        self.columnconfigure(1, weight=1)

        self.button = PadButton(self, pad.get("label") or "Sans nom",
                                lambda: page.play(self.pad_id))
        self.button.grid(row=0, column=0, columnspan=3, sticky="ew")
        self._tip = widgets.Tooltip(self.button, self._tooltip)

        self.note_text = ""
        self.note = WrapLabel(self, text="", style="Warn.TLabel")
        self.note.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(px(6), 0))
        self.note.grid_remove()

        ttk.Label(self, text="Touche", style="Small.TLabel").grid(
            row=2, column=0, sticky="w", padx=(0, px(6)), pady=(px(8), 0))
        self.key_var = tk.StringVar(master=self, value=str(pad.get("key") or ""))
        # (warn_typing : les boutons jouent même en pause, une lettre partirait en écrivant)
        self.key_picker = widgets.KeyPicker(self, page.app, self.key_var, compact=True, width=6,
                                            warn_typing=True,
                                            on_change=lambda name: page.key_changed(self.pad_id, name))
        self.key_picker.grid(row=2, column=1, columnspan=2, sticky="ew", pady=(px(8), 0))

        ttk.Label(self, text="Volume", style="Small.TLabel").grid(
            row=3, column=0, sticky="w", padx=(0, px(6)), pady=(px(6), 0))
        self.volume_var = tk.DoubleVar(master=self, value=self._clean_volume(pad.get("volume", 1.0)))
        self.volume = ttk.Scale(self, from_=0.0, to=VOLUME_MAX, variable=self.volume_var,
                                length=px(60), command=self._volume_moved)
        self.volume.grid(row=3, column=1, sticky="ew", pady=(px(6), 0))
        self.volume_label = ttk.Label(self, text="", style="Small.TLabel", width=6, anchor="e")
        self.volume_label.grid(row=3, column=2, sticky="e", pady=(px(6), 0))
        widgets.Tooltip(self.volume, "Volume de ce bouton")
        self._show_volume()

        # les cases d'une même rangée ont la même hauteur : « Modifier / Enlever » restent en bas
        self.rowconfigure(4, weight=1)
        actions = ttk.Frame(self)
        actions.grid(row=5, column=0, columnspan=3, sticky="sew", pady=(px(6), 0))
        self.edit_button = ttk.Button(actions, text="✏ Modifier", style="Flat.TButton",
                                      command=lambda: page.edit(self.pad_id))
        self.edit_button.pack(side="left")
        widgets.Tooltip(self.edit_button, "Changer le nom ou le son de ce bouton")
        self.delete_button = ttk.Button(actions, text="🗑 Enlever", style="Flat.TButton",
                                        command=lambda: page.delete(self.pad_id))
        self.delete_button.pack(side="right")
        widgets.Tooltip(self.delete_button, "Enlever ce bouton (son fichier va à la corbeille)")

    @staticmethod
    def _clean_volume(value: Any) -> float:
        try:
            volume = float(value)
        except (TypeError, ValueError):
            return 1.0
        if volume != volume:  # NaN
            return 1.0
        return max(0.0, min(VOLUME_MAX, volume))

    def _tooltip(self) -> str:
        name = self.button.full_text
        if self.button.missing:
            return f"{name} : son introuvable"
        return f"{name} : clique pour l'envoyer dans ton micro"

    def _show_volume(self) -> None:
        try:
            value = float(self.volume_var.get())
        except (tk.TclError, ValueError):
            return
        self.volume_label.configure(text=widgets.percent(value))

    def _volume_moved(self, _raw: str) -> None:
        if self._volume_busy:
            return
        try:
            value = float(self.volume_var.get())
        except (tk.TclError, ValueError):
            return
        snapped = self._clean_volume(round(round(value / VOLUME_STEP) * VOLUME_STEP, 4))
        if abs(snapped - value) > 1e-9:
            self._volume_busy = True
            try:
                self.volume_var.set(snapped)
            finally:
                self._volume_busy = False
        self._show_volume()
        self.page.volume_changed(self.pad_id, snapped)

    def set_volume(self, value: float) -> None:
        """Règle le volume comme si le curseur avait bougé."""
        self.volume_var.set(value)
        self._volume_moved("")

    def refresh(self, pad: dict[str, Any], *, missing: bool, note: str) -> None:
        """Remet la case d'accord avec la config."""
        self.button.set_text(pad.get("label") or "Sans nom")
        self.button.set_state(missing=missing)
        key = str(pad.get("key") or "")
        if self.key_var.get() != key and not self.key_picker.listening:
            self.key_var.set(key)
        volume = self._clean_volume(pad.get("volume", 1.0))
        try:
            shown = float(self.volume_var.get())
        except (tk.TclError, ValueError):
            shown = -1.0
        if abs(shown - volume) > 1e-6:
            self._volume_busy = True
            try:
                self.volume_var.set(volume)
            finally:
                self._volume_busy = False
            self._show_volume()
        if note != self.note_text:
            self.note_text = note
            self.note.configure(text=note)
            if note:
                self.note.grid()
            else:
                self.note.grid_remove()


# ---------------------------------------------------------------- la page
class PadsPage(Page):
    key = "pads"
    title = "Boutons"
    icon = "⌨"
    subtitle = ("Des sons libres, lancés d'un clic ou d'une touche. Ils partent dans ton micro, "
                "même en pause.")
    max_width = None  # la grille prend toute la largeur

    # ------------------------------------------------------------------ construction
    def build(self) -> None:
        app = self.app
        self.tiles: dict[str, PadTile] = {}
        self._order: list[str] = []
        self._columns = 0
        self._playing: dict[str, float] = {}  # id du bouton -> heure de fin du son
        self._preview_token = 0
        self._audio_text = ""
        self._layout: tuple[bool, bool] | None = None
        self._moved: dict[str, Path] = {}  # son mis à la corbeille par cette page -> où il est
        self._build_job: str | None = None
        self._reloads = 0

        self.stop_button = ttk.Button(self.header_actions, text="⏹ Tout couper",
                                      command=self.stop_all)
        self.stop_button.pack(side="right")
        widgets.Tooltip(self.stop_button, "Arrête tous les sons en cours")
        self.new_button = ttk.Button(self.header_actions, text="➕ Nouveau bouton",
                                     style="Accent.TButton", command=self.new_pad)
        self.new_button.pack(side="right", padx=(0, px(8)))

        # le faux micro manque : les coéquipiers n'entendront rien (dit ici, réglé sur l'Accueil)
        self.audio_box = ttk.Frame(self.body)
        self.audio_dot = widgets.StatusDot(self.audio_box, "warn", "", wrap=True)
        self.audio_dot.pack(side="left", fill="x", expand=True)
        self.home_button = ttk.Button(self.audio_box, text="Ouvrir l'Accueil  →",
                                      style="Link.TButton", command=lambda: app.show_page("home"))
        self.home_button.pack(side="right", padx=(px(12), 0))

        self.empty_card = self.card("Aucun bouton pour l'instant", pack=False)
        WrapLabel(self.empty_card.body,
                  text="Un bouton, c'est un son que tu lances quand tu veux : un rire, un cri, une "
                       "musique… Donne-lui une touche pour le lancer sans quitter le jeu.").pack(fill="x")
        self.empty_new_button = ttk.Button(self.empty_card.body, text="➕ Nouveau bouton",
                                           style="Big.Accent.TButton", command=self.new_pad)
        self.empty_new_button.pack(anchor="w", pady=(px(14), 0))

        self.grid_box = ttk.Frame(self.body)
        self.grid_box.bind("<Configure>", self._on_grid_width, add="+")
        self.hint = WrapLabel(self.body, style="Small.TLabel",
                              text="Les touches marchent même quand le jeu est au premier plan. "
                                   "« Tout couper » arrête tous les sons d'un coup.")
        self.reload()

    # ------------------------------------------------------------------ lecture de la config
    def _pads(self) -> list[dict[str, Any]]:
        pads = self.app.cfg.get("pads", [])
        return [p for p in pads if isinstance(p, dict) and isinstance(p.get("id"), str)] \
            if isinstance(pads, list) else []

    def _path(self, pad: dict[str, Any]) -> Path | None:
        try:
            return self.app.engine.pad_path(pad)
        except Exception:  # noqa: BLE001 - nom de fichier impossible
            return None

    def _missing(self, pad: dict[str, Any]) -> bool:
        path = self._path(pad)
        try:
            return path is None or not path.is_file()
        except OSError:
            return True

    def _key_table(self, pads: list[dict[str, Any]]) -> dict[str, list[tuple[str, str]]]:
        """Qui se sert de chaque touche des boutons (une seule question par touche)."""
        table: dict[str, list[tuple[str, str]]] = {}
        for pad in pads:
            key = str(pad.get("key") or "")
            if key and key not in table:
                table[key] = list(self.app.key_users(key))
        return table

    def _note(self, pad: dict[str, Any], missing: bool,
              users: dict[str, list[tuple[str, str]]] | None = None) -> str:
        if missing:
            return "⚠ Son introuvable" if self._path(pad) is not None else "⚠ Pas encore de son"
        key = str(pad.get("key") or "")
        if key:
            found = users.get(key) if users is not None else None
            if found is None:
                found = list(self.app.key_users(key))
            others = [label for who, label in found if who != f"pad:{pad['id']}"]
            if others:
                return f"⚠ {key_label(key)} sert aussi pour {', '.join(others)}"
        return ""

    def _refresh_tile(self, tile: PadTile, pad: dict[str, Any],
                      users: dict[str, list[tuple[str, str]]]) -> None:
        missing = self._missing(pad)
        tile.refresh(pad, missing=missing, note=self._note(pad, missing, users))

    def reload(self) -> None:
        """Remet la grille d'accord avec la config (boutons, noms, touches, sons manquants)."""
        self._reloads += 1
        pads = self._pads()
        order = [p["id"] for p in pads]
        if order != self._order:
            self._rebuild(pads)
        users = self._key_table(pads)
        for pad in pads:
            tile = self.tiles.get(pad["id"])
            if tile is not None:
                self._refresh_tile(tile, pad, users)
        self._refresh_audio()
        self._layout_sections(bool(pads))

    def _rebuild(self, pads: list[dict[str, Any]]) -> None:
        keep = {p["id"] for p in pads}
        for pad_id, tile in list(self.tiles.items()):
            if pad_id not in keep:
                widgets.cancel_timers(tile)
                tile.destroy()
                del self.tiles[pad_id]
                self._playing.pop(pad_id, None)
        self._order = [p["id"] for p in pads]
        self._build_tiles(pads)

    def _build_tiles(self, pads: list[dict[str, Any]] | None = None) -> None:
        """Fabrique les cases qui manquent, par paquets de BATCH (beaucoup de boutons = la
        fenêtre reste fluide : la suite arrive dans les instants qui suivent)."""
        if self._build_job is not None:
            try:
                self.after_cancel(self._build_job)
            except tk.TclError:
                pass
            self._build_job = None
        if pads is None:
            pads = self._pads()
        by_id = {p["id"]: p for p in pads}
        todo = [i for i in self._order if i not in self.tiles and i in by_id]
        made = todo[:BATCH]
        if made:
            users = self._key_table([by_id[i] for i in made])
            for pad_id in made:
                tile = PadTile(self.grid_box, self, by_id[pad_id])
                self.tiles[pad_id] = tile
                self._refresh_tile(tile, by_id[pad_id], users)
        self._regrid()
        if len(todo) > len(made):
            self._build_job = self.after(1, self._build_tiles)

    def tiles_pending(self) -> bool:
        """Des cases sont encore en train d'être fabriquées (beaucoup de boutons)."""
        return self._build_job is not None

    def _layout_sections(self, has_pads: bool) -> None:
        state = (bool(self._audio_text), has_pads)
        if state == self._layout:
            return
        self._layout = state
        for widget in (self.audio_box, self.empty_card, self.grid_box, self.hint):
            widget.pack_forget()
        if self._audio_text:
            self.audio_box.pack(fill="x", pady=(0, px(12)))
        if has_pads:
            self.grid_box.pack(fill="x")
            self.hint.pack(fill="x", pady=(px(10), 0))
            if not self.new_button.winfo_manager():
                self.new_button.pack(side="right", padx=(0, px(8)))
        else:
            self.empty_card.pack(fill="x", pady=(0, px(14)))
            self.new_button.pack_forget()  # le même gros bouton est déjà dans la carte

    def _refresh_audio(self) -> None:
        try:
            kind, text, _detail = self.app.status()
        except Exception:  # noqa: BLE001 - le son est en cours de redémarrage
            kind, text = "ok", ""
        if kind == "error":
            message = f"{text} : tes coéquipiers n'entendront pas tes boutons pour l'instant."
        else:
            message = ""
        if message != self._audio_text:
            self._audio_text = message
            self.audio_dot.set("warn", message)

    # ------------------------------------------------------------------ grille
    def _columns_for(self, width: int) -> int:
        return max(2, min(MAX_COLUMNS, width // px(TILE_MIN)))

    def _on_grid_width(self, event: tk.Event) -> None:
        if event.widget is self.grid_box and event.width > 1:
            columns = self._columns_for(event.width)
            if columns != self._columns:
                self._columns = columns
                self._regrid()

    def _regrid(self) -> None:
        """Place les cases ; une case déjà à sa place n'est pas touchée (peu de travail pour Tk)."""
        columns = self._columns
        if not columns:
            width = self.grid_box.winfo_width()
            columns = self._columns_for(width) if width > 1 else 4
            self._columns = columns
        gap = px(4)
        for col in range(MAX_COLUMNS):
            used = col < columns
            self.grid_box.columnconfigure(col, weight=1 if used else 0,
                                          uniform="pads" if used else "")
        for i, pad_id in enumerate(self._order):
            tile = self.tiles.get(pad_id)
            if tile is None:
                continue
            col = i % columns
            cell = (i // columns, col, columns)
            if getattr(tile, "cell", None) == cell:
                continue
            tile.cell = cell  # type: ignore[attr-defined]
            tile.grid(row=cell[0], column=col, sticky="nsew",
                      padx=(0 if col == 0 else gap, 0 if col == columns - 1 else gap),
                      pady=(0, 2 * gap))

    # ------------------------------------------------------------------ après un changement
    def _changed(self, *, files: bool = False) -> None:
        """Un bouton a changé : touches rebranchées, config rangée, grille refaite."""
        self.app.rebind_inputs()
        self.app.schedule_save()
        before = self._reloads
        if files:
            self.app.refresh_library()  # prévient aussi les autres pages (et rappelle reload)
        if self._reloads == before:  # pas deux fois le même travail
            self.reload()

    def key_changed(self, pad_id: str, name: str) -> None:
        pad = self.app.cfg.pad(pad_id)
        if pad is None:
            self.reload()
            return
        pad["key"] = str(name or "").strip().lower().replace(" ", "_")
        self._changed()

    def volume_changed(self, pad_id: str, value: float) -> None:
        pad = self.app.cfg.pad(pad_id)
        if pad is None:
            return
        if abs(float(pad.get("volume", 1.0)) - value) > 1e-9:
            pad["volume"] = value
            self.app.schedule_save()

    # ------------------------------------------------------------------ jouer, couper
    def play(self, pad_id: str) -> None:
        """Clic sur un bouton : le son part dans le micro (lecture lancée hors du fil principal)."""
        app = self.app
        pad = app.cfg.pad(pad_id)
        if pad is None:
            self.reload()
            return
        name = pad.get("label") or "Sans nom"
        path = self._path(pad)
        if path is None:
            app.toast(f"Le bouton « {name} » n'a pas encore de son. Clique sur « Modifier » pour "
                      "lui en donner un.", "warn", 6000)
            return
        if self._missing(pad):
            app.toast(f"Le son du bouton « {name} » est introuvable ({path.name}). Clique sur "
                      "« Modifier » pour en choisir un autre.", "warn", 7000)
            self.reload()
            return
        engine = app.engine
        lib = engine.library

        def work() -> tuple[bool, str]:
            if engine.play_pad(pad_id):
                return True, ""
            try:  # le fichier est-il en cause ? (lecture de l'en-tête, hors du fil principal)
                return False, str(lib.check(path) or "").strip()
            except Exception:  # noqa: BLE001 - on dit alors seulement que le son n'est pas parti
                return False, ""

        def done(result: tuple[bool, str]) -> None:
            ok, problem = result
            if ok:
                return
            kind, text, detail = app.status()
            # seulement l'explication : le titre du bandeau la répéterait (« le son… le son… »)
            detail = str(detail).strip() or f"{str(text).strip().rstrip('.')}."
            if kind == "error":
                app.toast(f"Le son n'est pas parti. {detail}", "error", 7000)
            elif kind == "warn" and app.audio_problem:  # un appareil a été débranché
                app.toast(f"Le son du bouton « {name} » n'est pas parti. {detail}", "warn", 7000)
            elif problem:
                app.toast(f"Le son du bouton « {name} » n'est pas parti : {problem.rstrip('.')}. "
                          "Clique sur « Modifier » pour choisir un autre son.", "error", 7000)
            else:
                app.toast(f"Le son du bouton « {name} » n'est pas parti. Le détail est dans le "
                          "journal d'activité, sur l'Accueil.", "error", 7000)

        def failed(exc: BaseException) -> None:
            log.warning("Bouton : lecture impossible", exc_info=exc)
            app.toast(f"Le son du bouton « {name} » n'est pas parti. {app.error_text(exc)}",
                      "error", 7000)

        app.run_bg(work, done, failed)

    def stop_all(self) -> None:
        """« Tout couper » : arrête tous les sons en cours."""
        try:
            self.app.stop_sounds()
        except Exception as exc:  # noqa: BLE001
            log.exception("Tout couper : impossible")
            self.app.toast(f"Impossible de couper les sons. {self.app.error_text(exc)}",
                           "error", 6000)
            return
        self._clear_playing()

    def _clear_playing(self) -> None:
        self._playing.clear()
        for tile in self.tiles.values():
            tile.button.set_state(playing=False)

    def _mark_playing(self, pad_id: Any, duration: Any) -> None:
        tile = self.tiles.get(pad_id) if isinstance(pad_id, str) else None
        if tile is None:
            return
        try:
            seconds = max(0.3, float(duration))
        except (TypeError, ValueError):
            seconds = 0.6
        if self.app.cfg.get("one_at_a_time", True):  # un son à la fois : les autres s'éteignent
            for other_id in list(self._playing):
                if other_id != pad_id:
                    del self._playing[other_id]
                    other = self.tiles.get(other_id)
                    if other is not None:
                        other.button.set_state(playing=False)
        self._playing[pad_id] = time.monotonic() + seconds
        tile.button.set_state(playing=True)

    def _expire_playing(self) -> None:
        now = time.monotonic()
        for pad_id, end in list(self._playing.items()):
            if now >= end:
                del self._playing[pad_id]
                tile = self.tiles.get(pad_id)
                if tile is not None:
                    tile.button.set_state(playing=False)

    # ------------------------------------------------------------------ nouveau bouton
    def new_pad(self) -> None:
        """« Nouveau bouton » : un fichier, ma voix, ou un bruitage fabriqué."""
        app = self.app
        effects = [(str(info.get("label", key)), key) for key, info in fx.EFFECTS.items()]
        fx_ok = bool(effects) and fx.available() and app.fx_ok is not False
        dlg = widgets.Dialog(self, "Nouveau bouton")
        ttk.Label(dlg.body, text="D'où vient le son de ce bouton ?").pack(anchor="w")
        rows = ttk.Frame(dlg.body)
        rows.pack(fill="x", pady=(px(12), 0))
        rows.columnconfigure(1, weight=1)

        def option(row: int, text: str, what: str, result: Callable[[], Any]) -> ttk.Button:
            button = ttk.Button(rows, text=text, width=22, command=lambda: dlg.close(result()))
            button.grid(row=row, column=0, sticky="ew", pady=px(5))
            ttk.Label(rows, text=widgets.fr(what), style="Muted.TLabel", wraplength=px(270),
                      justify="left").grid(row=row, column=1, sticky="w", padx=(px(14), 0))
            return button

        dlg.file_button = option(  # type: ignore[attr-defined]
            0, "📁 Choisir un fichier…", "Un son que tu as déjà (wav, mp3, ogg ou flac).",
            lambda: ("file", ""))
        dlg.voice_button = option(  # type: ignore[attr-defined]
            1, "🎙 Enregistrer ma voix", "Tu parles, tu coupes les blancs, c'est rangé.",
            lambda: ("voice", ""))
        choice = tk.StringVar(master=dlg, value=effects[0][0] if effects else "")
        by_label = dict(effects)
        dlg.fx_button = ttk.Button(  # type: ignore[attr-defined]
            rows, text="➕ Fabriquer un bruitage", width=22,
            command=lambda: dlg.close(("fx", by_label.get(choice.get(), ""))))
        dlg.fx_button.grid(row=2, column=0, sticky="ew", pady=px(5))  # type: ignore[attr-defined]
        combo = ttk.Combobox(rows, state="readonly", textvariable=choice, width=26,
                             values=[label for label, _ in effects])
        combo.grid(row=2, column=1, sticky="w", padx=(px(14), 0))
        dlg.fx_combo, dlg.fx_var = combo, choice  # type: ignore[attr-defined]
        if not fx_ok:
            dlg.fx_button.state(["disabled"])  # type: ignore[attr-defined]
            combo.state(["disabled"])
            ttk.Label(rows, style="Small.TLabel", wraplength=px(440), justify="left",
                      text=widgets.fr("Les bruitages ne marchent pas sur ce PC : il manque un "
                                      "morceau de l'appli. Retélécharge-la.")).grid(
                row=3, column=0, columnspan=2, sticky="w", pady=(px(4), 0))
        dlg.add_button("Annuler", dlg.cancel)
        result = dlg.wait()
        if not isinstance(result, tuple):
            return
        what, arg = result
        if what == "file":
            self.add_files()
        elif what == "voice":
            self.record_voice()
        elif what == "fx" and arg:
            self.make_effect(arg)

    def add_files(self) -> None:
        """Un bouton par fichier choisi (le fichier est copié dans le dossier de l'appli)."""
        paths = [Path(p) for p in ask_files(self.winfo_toplevel())]
        if not paths:
            return
        app = self.app
        lib, cfg = app.engine.library, app.cfg

        def work() -> tuple[list[Path], list[str]]:
            added: list[Path] = []
            problems: list[str] = []
            for src in paths:
                try:
                    added.append(lib.add_file(src, PADS, ""))
                except LibraryError as exc:
                    problems.append(str(exc))
            return added, problems

        def done(result: tuple[list[Path], list[str]]) -> None:
            added, problems = result
            for dest in added:
                cfg.add_pad(label=clean_label(dest.stem.replace("_", " ")) or "Sans nom",
                            file=cfg.pad_file(dest))
            if added:
                self._changed(files=True)
                what = "1 bouton ajouté" if len(added) == 1 else f"{len(added)} boutons ajoutés"
                app.toast(f"{what}. Donne-lui une touche si tu veux." if len(added) == 1
                          else f"{what}. Donne-leur une touche si tu veux.", "ok", 5000)
                self._see_last()
            if problems:
                more = f" (et {len(problems) - 1} autre(s) problème(s))" if len(problems) > 1 else ""
                app.toast(problems[0] + more, "error", 7000)

        app.run_bg(work, done, lambda exc: self._report("Le fichier n'a pas pu être ajouté.", exc),
                   busy_text="J'ajoute ton son…")

    def record_voice(self) -> None:
        try:
            self.app.open_recorder(nation=PADS, on_saved=self._sound_saved)
        except Exception as exc:  # noqa: BLE001
            self._report("L'enregistrement ne s'ouvre pas.", exc)

    def make_effect(self, key: str) -> None:
        """Fabrique un bruitage (hors du fil principal) puis l'ouvre dans l'éditeur, rangé en bouton."""
        app = self.app
        if not fx.available() or app.fx_ok is False:
            app.toast("Les bruitages ne marchent pas sur ce PC : il manque un morceau de l'appli. "
                      "Retélécharge-la.", "warn", 7000)
            return
        label = str(fx.EFFECTS.get(key, {}).get("label", key))
        seed = random.randrange(10_000)

        def done(result: tuple[Any, int]) -> None:
            x, sr = result
            try:
                app.open_editor(x, sr, name=label, nation=PADS, on_saved=self._sound_saved)
            except Exception as exc:  # noqa: BLE001
                self._report("L'éditeur ne s'ouvre pas.", exc)

        app.run_bg(lambda: fx.generate(key, seed=seed), done,
                   lambda exc: self._report("Le bruitage n'a pas pu être fabriqué.", exc),
                   busy_text="Je fabrique le bruitage…")

    def _sound_saved(self, path: Any) -> None:
        """L'éditeur vient d'enregistrer un son : s'il est dans « Boutons », il lui faut un bouton."""
        cfg = self.app.cfg
        try:
            dest = Path(path)
            in_pads = dest.resolve().parent == cfg.pads_path.resolve()
        except (TypeError, OSError, ValueError):
            return
        if in_pads and not self._users_of(dest):
            cfg.add_pad(label=clean_label(dest.stem) or "Sans nom", file=cfg.pad_file(dest))
            self.app.rebind_inputs()
            self.app.schedule_save()
        self.reload()
        self._see_last()

    def _users_of(self, path: Path, skip: str = "") -> list[dict[str, Any]]:
        """Les boutons qui jouent ce fichier."""
        try:
            wanted = path.resolve()
        except OSError:
            return []
        users = []
        for pad in self._pads():
            other = self._path(pad)
            try:
                if pad["id"] != skip and other is not None and other.resolve() == wanted:
                    users.append(pad)
            except OSError:
                continue
        return users

    def _see_last(self) -> None:
        if self._order and self.scroller is not None:
            tile = self.tiles.get(self._order[-1])
            if tile is not None:
                self.after(60, lambda: self.scroller.see(tile) if tile.winfo_exists() else None)

    def _report(self, text: str, exc: BaseException) -> None:
        log.warning("%s", text, exc_info=exc)
        detail = self.app.error_text(exc)
        self.app.toast(f"{text} {detail}", "error", 7000)

    # ------------------------------------------------------------------ modifier
    def edit(self, pad_id: str) -> None:
        """« Modifier » : nom du bouton, écouter, rogner / effets, choisir un autre son."""
        app = self.app
        pad = app.cfg.pad(pad_id)
        if pad is None:
            self.reload()
            return
        path = self._path(pad)
        missing = self._missing(pad)
        dlg = widgets.Dialog(self, "Modifier le bouton")
        form = ttk.Frame(dlg.body)
        form.pack(fill="x")
        form.columnconfigure(1, weight=1)
        ttk.Label(form, text="Nom du bouton").grid(row=0, column=0, sticky="w", padx=(0, px(12)))
        name_var = tk.StringVar(master=dlg, value=str(pad.get("label") or ""))
        entry = ttk.Entry(form, textvariable=name_var, width=34)
        entry.grid(row=0, column=1, sticky="ew")
        ttk.Label(form, text="Son").grid(row=1, column=0, sticky="nw", padx=(0, px(12)),
                                         pady=(px(14), 0))
        sound = ttk.Frame(form)
        sound.grid(row=1, column=1, sticky="ew", pady=(px(14), 0))
        if path is None:
            file_text, file_style = "Pas encore de son.", "Warn.TLabel"
        elif missing:
            file_text, file_style = f"⚠ Introuvable : {path.name}", "Warn.TLabel"
        else:
            file_text, file_style = path.name, "Strong.TLabel"
        ttk.Label(sound, text=file_text, style=file_style, wraplength=px(330),
                  justify="left").pack(anchor="w")
        row = ttk.Frame(sound)
        row.pack(anchor="w", pady=(px(8), 0))
        hint = "« Écouter » joue le son dans ton casque seulement, pas dans ton micro."
        error = ttk.Label(dlg.body, text=widgets.fr(hint), style="Small.TLabel",
                          wraplength=px(460), justify="left")
        error.pack(anchor="w", pady=(px(12), 0))

        def name() -> str | None:
            text = clean_label(name_var.get())
            if not text:
                error.configure(text="Donne un nom au bouton.", style="Error.TLabel")
                entry.focus_set()
                return None
            return text

        def finish(action: str) -> None:
            text = name()
            if text is not None:
                dlg.close((action, text))

        dlg.listen_button = ttk.Button(  # type: ignore[attr-defined]
            row, text="▶ Écouter", command=lambda: self.preview(pad_id))
        dlg.listen_button.pack(side="left")  # type: ignore[attr-defined]
        widgets.Tooltip(dlg.listen_button, "Dans ton casque seulement")  # type: ignore[attr-defined]
        dlg.trim_button = ttk.Button(  # type: ignore[attr-defined]
            row, text="✏ Rogner, effets…", command=lambda: finish("trim"))
        dlg.trim_button.pack(side="left", padx=px(8))  # type: ignore[attr-defined]
        dlg.file_button = ttk.Button(  # type: ignore[attr-defined]
            row, text="📁 Choisir un autre son…", command=lambda: finish("file"))
        dlg.file_button.pack(side="left")  # type: ignore[attr-defined]
        if missing:
            dlg.listen_button.state(["disabled"])  # type: ignore[attr-defined]
            dlg.trim_button.state(["disabled"])  # type: ignore[attr-defined]
        dlg.add_button("Enregistrer", lambda: finish("save"), style="Accent.TButton")
        dlg.add_button("Annuler", dlg.cancel)
        dlg.bind("<Return>", lambda _e: finish("save"), add="+")
        dlg.var, dlg.entry, dlg.error = name_var, entry, error  # type: ignore[attr-defined]
        dlg.accept = lambda: finish("save")  # type: ignore[attr-defined]
        entry.focus_set()
        entry.icursor("end")
        result = dlg.wait()
        self._stop_preview()
        if not isinstance(result, tuple):
            return
        action, label = result
        pad = app.cfg.pad(pad_id)
        if pad is None:  # enlevé entre-temps
            self.reload()
            return
        if label != pad.get("label"):
            pad["label"] = label
            self._changed()  # le nom apparaît dans les messages de touches en double
        if action == "trim":
            self.trim(pad_id)
        elif action == "file":
            self.change_file(pad_id)

    def preview(self, pad_id: str) -> None:
        """Fait écouter le son d'un bouton dans le casque seulement (jamais dans le micro)."""
        app = self.app
        pad = app.cfg.pad(pad_id)
        path = self._path(pad) if pad is not None else None
        if path is None:
            return
        self._preview_token += 1
        token = self._preview_token
        audio = app.engine.audio
        volume = PadTile._clean_volume(pad.get("volume", 1.0)) if pad else 1.0

        def work() -> tuple[float, str]:
            x, sr = clips.load_clip(path)
            if token != self._preview_token:
                return 1.0, ""
            length = audio.preview(x * volume, sr)
            return float(length or 0.0), str(getattr(audio, "preview_error", "") or "")

        def done(result: tuple[float, str]) -> None:
            length, problem = result
            if token == self._preview_token and length <= 0:
                app.toast(problem or "Impossible d'écouter : je ne trouve pas ton casque.",
                          "warn", 6000)

        app.run_bg(work, done, lambda exc: self._report("Impossible d'écouter ce son.", exc))

    def _stop_preview(self) -> None:
        self._preview_token += 1
        try:
            self.app.engine.audio.stop_preview()
        except Exception:  # noqa: BLE001 - le son peut être en cours de redémarrage
            log.warning("Arrêt de l'écoute impossible", exc_info=True)

    def trim(self, pad_id: str) -> None:
        """Ouvre l'éditeur sur le son du bouton (rogner, volume, effets)."""
        app = self.app
        pad = app.cfg.pad(pad_id)
        path = self._path(pad) if pad is not None else None
        if pad is None or path is None:
            return
        name = str(pad.get("label") or path.stem)
        if not self._owned(path):
            # son pris ailleurs (hors de « Boutons ») : on rogne une copie rangée avec les
            # boutons, sinon l'éditeur ne pourrait pas le remplacer et ferait un 2e bouton
            lib, cfg = app.engine.library, app.cfg

            def copied(copy: Path) -> None:
                current = cfg.pad(pad_id)
                if current is None:  # enlevé entre-temps
                    return
                current["file"] = cfg.pad_file(copy)
                self._changed(files=True)
                self._open_trim(name, copy)

            app.run_bg(lambda: lib.add_file(path, PADS, ""), copied,
                       lambda exc: self._report("Impossible d'ouvrir ce son.", exc),
                       busy_text="J'ouvre le son…")
            return
        self._open_trim(name, path)

    def _open_trim(self, name: str, path: Path) -> None:
        app = self.app

        def done(result: tuple[Any, int]) -> None:
            x, sr = result
            try:
                app.open_editor(x, sr, name=name, nation=PADS, source_path=path,
                                on_saved=lambda _dest: self.reload())
            except Exception as exc:  # noqa: BLE001
                self._report("L'éditeur ne s'ouvre pas.", exc)

        app.run_bg(lambda: clips.load_clip(path), done,
                   lambda exc: self._report("Impossible d'ouvrir ce son.", exc),
                   busy_text="J'ouvre le son…")

    def change_file(self, pad_id: str) -> None:
        """Donne un autre son au bouton ; l'ancien part à la corbeille s'il ne sert plus."""
        app = self.app
        picked = ask_files(self.winfo_toplevel(), multiple=False)
        if not picked:
            return
        src = Path(picked[0])
        lib, cfg = app.engine.library, app.cfg

        def done(dest: Path) -> None:
            pad = cfg.pad(pad_id)
            if pad is None:
                return
            old = self._path(pad)
            pad["file"] = cfg.pad_file(dest)
            note = ""
            if old is not None and self._owned(old) and not self._users_of(old):
                try:
                    moved = lib.remove(old)
                    if moved != old:
                        self._moved[self._file_key(old)] = moved
                    note = " L'ancien est dans la corbeille."
                except LibraryError as exc:
                    log.warning("Ancien son du bouton non déplacé : %s", exc)
            self._changed(files=True)
            app.toast(f"Le bouton « {pad.get('label') or 'Sans nom'} » a son nouveau son.{note}",
                      "ok", 5000)

        app.run_bg(lambda: lib.add_file(src, PADS, ""), done,
                   lambda exc: self._report("Ce fichier n'a pas pu être ajouté.", exc),
                   busy_text="J'ajoute ton son…")

    def _owned(self, path: Path) -> bool:
        """Le fichier est dans le dossier des boutons de l'appli (on peut le mettre à la corbeille)."""
        try:
            return path.is_file() and path.resolve().parent == self.app.cfg.pads_path.resolve()
        except OSError:
            return False

    # ------------------------------------------------------------------ enlever
    def delete(self, pad_id: str) -> None:
        """Enlève le bouton ; son fichier part à la corbeille. « Annuler » remet tout."""
        app = self.app
        cfg, lib = app.cfg, app.engine.library
        pad = cfg.pad(pad_id)
        if pad is None:
            self.reload()
            return
        pads = cfg.get("pads", [])
        index = pads.index(pad) if pad in pads else len(pads)
        path = self._path(pad)
        cfg.remove_pad(pad_id)
        trashed: Path | None = None
        if path is not None and self._owned(path) and not self._users_of(path):
            try:
                moved = lib.remove(path)
                trashed = moved if moved != path else None
                if trashed is not None:
                    self._moved[self._file_key(path)] = trashed
            except LibraryError as exc:
                log.warning("Son du bouton non déplacé à la corbeille : %s", exc)
        self._changed(files=True)
        name = pad.get("label") or "Sans nom"

        def undo() -> None:
            if cfg.pad(pad_id) is not None:
                return
            problem = self._bring_back(pad, path, trashed)
            key = str(pad.get("key") or "")
            if key and any(who == "ptt_key" for who, _ in app.key_users(key)):
                pad["key"] = ""  # sa touche est devenue la touche pour parler entre-temps
            current = cfg.get("pads", [])
            current.insert(min(index, len(current)), pad)
            self._changed(files=True)
            if problem:
                app.toast(f"Le bouton « {name} » est revenu, mais pas son son. {problem}",
                          "warn", 8000)
            else:
                app.toast(f"Le bouton « {name} » est revenu.", "ok")

        where = " Son fichier est dans la corbeille." if trashed is not None else ""
        app.toast(f"Bouton « {name} » enlevé.{where}", "info", UNDO_MS, action=("Annuler", undo))

    @staticmethod
    def _file_key(path: Path) -> str:
        try:
            return str(path.resolve())
        except (OSError, RuntimeError):
            return str(path)

    def _bring_back(self, pad: dict[str, Any], path: Path | None, trashed: Path | None) -> str:
        """« Annuler » : retrouve le son d'un bouton remis. Rend une phrase s'il reste perdu.

        Le son a pu partir à la corbeille avec un AUTRE bouton qui le partageait (enlevé
        après celui-ci) : on le reprend là où il est, ou là où il a déjà été remis.
        """
        if path is None:
            return ""
        try:
            if path.is_file():
                return ""
        except OSError:
            pass
        lib, cfg = self.app.engine.library, self.app.cfg
        key = self._file_key(path)
        where = self._moved.get(key) or trashed
        lost = "Regarde la corbeille de la page « Mes sons »."
        if where is None:
            return lost
        if self._in_trash(where):
            try:
                if not where.is_file():
                    return lost
                where = lib.restore(where)
            except (LibraryError, OSError) as exc:
                log.warning("Son du bouton non récupéré : %s", exc)
                return lost
            self._moved[key] = where  # un autre bouton remis plus tard le retrouvera ici
        try:
            if not where.is_file():
                return lost
        except OSError:
            return lost
        pad["file"] = cfg.pad_file(where)
        return ""

    def _in_trash(self, path: Path) -> bool:
        try:
            return path.resolve().is_relative_to(self.app.engine.library.trash_dir.resolve())
        except (OSError, RuntimeError, ValueError):
            return False

    # ------------------------------------------------------------------ rendez-vous du socle
    def on_show(self) -> None:
        self._expire_playing()
        self.reload()

    def on_hide(self) -> None:
        self._stop_preview()

    def on_tick(self) -> None:
        if self._playing:
            self._expire_playing()
        self._refresh_audio()
        shown = bool(self.audio_box.winfo_manager())
        if shown != bool(self._audio_text):
            self._layout_sections(bool(self._order))

    def on_close(self) -> None:
        if self._build_job is not None:
            try:
                self.after_cancel(self._build_job)
            except tk.TclError:
                pass
            self._build_job = None

    def on_event(self, kind: str, payload: Any) -> None:
        if kind == "played":
            if isinstance(payload, dict) and payload.get("event") == "pad":
                self._mark_playing(payload.get("pad"), payload.get("duration"))
            elif self.app.cfg.get("one_at_a_time", True):
                self._clear_playing()  # un son de tir vient de prendre la place
        elif kind == "hotkey" and payload == "stop":
            self._clear_playing()  # « couper tous les sons » au clavier
        elif kind in ("library", "audio", "audio_problem"):
            self.reload()
        elif kind == "config":
            if payload is None or payload in ("fire_key", "ptt_key") or (
                    isinstance(payload, str) and payload.startswith("hotkeys.")):
                self.reload()
