"""Widgets communs de l'interface, utilisables tels quels par les pages.

    Card, WrapLabel, StatusDot, VuMeter, Slider, Waveform, KeyPicker, ScrollFrame, Tooltip,
    Toast / ToastHost, NationPicker, EventTabs, Dialog, ask_text, confirm, show_message

Tous suivent le thème (sombre / clair) et la taille de l'interface (``theme.px``).
Tout se passe dans le fil principal de Tk.
"""

from __future__ import annotations

import math
import sys
import time
import tkinter as tk
from tkinter import ttk
from typing import Any, Callable

import numpy as np

from wt_soundboard.nations import NATIONS
from wt_soundboard.ui import flags, theme
from wt_soundboard.ui.theme import px

# libellés courts des événements (nations.EVENTS a des libellés longs)
EVENT_LABELS: dict[str, str] = {"reload": "Rechargement", "ready": "Canon prêt"}

KEY_LABELS: dict[str, str] = {
    "": "Aucune",
    "mouse_left": "Clic gauche", "mouse_right": "Clic droit", "mouse_middle": "Clic molette",
    "mouse_x1": "Bouton souris 4", "mouse_x2": "Bouton souris 5",
    "space": "Espace", "enter": "Entrée", "esc": "Échap", "tab": "Tab", "backspace": "Retour",
    "delete": "Suppr", "insert": "Inser", "home": "Début", "end": "Fin",
    "page_up": "Page préc.", "page_down": "Page suiv.", "caps_lock": "Verr. maj",
    "up": "Flèche haut", "down": "Flèche bas", "left": "Flèche gauche", "right": "Flèche droite",
    "shift": "Maj", "shift_l": "Maj gauche", "shift_r": "Maj droite",
    "ctrl": "Ctrl", "ctrl_l": "Ctrl gauche", "ctrl_r": "Ctrl droite",
    "alt": "Alt", "alt_l": "Alt gauche", "alt_r": "Alt droite", "alt_gr": "Alt Gr",
    "cmd": "Touche Windows", "cmd_l": "Touche Windows", "cmd_r": "Touche Windows droite",
}

# touche vue par Tk (repli quand l'écoute globale du clavier ne marche pas) -> nom de touche de l'appli
_TK_KEYS: dict[str, str] = {
    "Return": "enter", "KP_Enter": "enter", "Escape": "esc", "space": "space", "Tab": "tab",
    "BackSpace": "backspace", "Delete": "delete", "Insert": "insert", "Home": "home", "End": "end",
    "Prior": "page_up", "Next": "page_down", "Up": "up", "Down": "down", "Left": "left",
    "Right": "right", "Shift_L": "shift", "Shift_R": "shift_r", "Control_L": "ctrl_l",
    "Control_R": "ctrl_r", "Alt_L": "alt_l", "Alt_R": "alt_r", "Caps_Lock": "caps_lock",
}


def key_label(name: str | None) -> str:
    """Nom lisible d'une touche : « F8 », « Clic gauche », « Aucune »…"""
    name = (name or "").strip().lower()
    if name in KEY_LABELS:
        return KEY_LABELS[name]
    if name.startswith("num") and name[3:].isdigit():
        return f"Pavé {name[3:]}"
    if name.startswith("vk") and name[2:].isdigit():
        return f"Touche n° {name[2:]}"
    return name.upper() if len(name) <= 3 else name.replace("_", " ").capitalize()


def _tk_key_name(event: tk.Event) -> str:
    sym = event.keysym or ""
    if sym in _TK_KEYS:
        return _TK_KEYS[sym]
    if sym.startswith("KP_") and sym[3:].isdigit():
        return f"num{sym[3:]}"
    if len(sym) > 1 and sym[0] == "F" and sym[1:].isdigit():
        return sym.lower()
    char = event.char or ""
    if len(char) == 1 and char.isprintable() and not char.isspace():
        return char.lower()
    return sym.lower()


def fr(text: str) -> str:
    """Espaces insécables du français : « mot », « mot : », « mot ! » ne se coupent plus en fin de ligne."""
    text = str(text).replace("« ", "«\u00a0").replace(" »", "\u00a0»")
    for mark in (":", "!", "?", ";", "→"):
        text = text.replace(f" {mark}", f"\u00a0{mark}")
    return text


# ---------------------------------------------------------------- molette
_NATIVE_SCROLL = {"Text", "Listbox", "Treeview"}


def install_wheel(root: tk.Misc) -> None:
    """Molette de la souris : fait défiler la zone ``ScrollFrame`` sous le pointeur.

    Installé une fois par fenêtre principale. Les listes déroulantes et les champs à flèches
    ne réagissent plus à la molette (sinon on change un réglage sans le vouloir en faisant défiler).
    """
    top = root.winfo_toplevel()
    top = top._root() if hasattr(top, "_root") else top  # noqa: SLF001
    if getattr(top, "_wt_wheel", False):
        return
    top._wt_wheel = True  # noqa: SLF001

    def on_wheel(event: tk.Event) -> str | None:
        if getattr(event, "num", None) == 4:
            steps = -1
        elif getattr(event, "num", None) == 5:
            steps = 1
        else:
            delta = getattr(event, "delta", 0)
            if not delta:
                return None
            steps = -int(delta / 120) if abs(delta) >= 120 else (-1 if delta > 0 else 1)
        try:
            widget = top.winfo_containing(event.x_root, event.y_root)
        except (tk.TclError, KeyError):
            return None
        while widget is not None:
            try:
                if widget.winfo_class() in _NATIVE_SCROLL:
                    return None  # ce widget défile déjà tout seul
            except tk.TclError:
                return None
            target = getattr(widget, "_wt_scroll", None)
            if target is not None and target.can_scroll():
                target.scroll(steps)
                return "break"
            widget = getattr(widget, "master", None)
        return None

    for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
        top.bind_all(seq, on_wheel, add="+")
        for cls in ("TCombobox", "TSpinbox"):
            try:
                top.unbind_class(cls, seq)
            except tk.TclError:
                pass


class ScrollFrame(ttk.Frame):
    """Zone qui défile verticalement (barre + molette). Mets ton contenu dans ``.inner``.

    ``.inner`` prend toujours la largeur visible. La barre disparaît quand tout tient.
    """

    def __init__(self, parent: tk.Misc, *, padding: Any = 0):
        super().__init__(parent)
        self.canvas = tk.Canvas(self, highlightthickness=0, borderwidth=0,
                                background=theme.colors["bg"], yscrollincrement=px(20))
        self.vbar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.inner = ttk.Frame(self.canvas, padding=padding)
        self._window = self.canvas.create_window(0, 0, window=self.inner, anchor="nw")
        self.canvas.configure(yscrollcommand=self._on_view)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.vbar.grid(row=0, column=1, sticky="ns")
        self.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)
        # la colonne de la barre garde sa largeur : la cacher ne change pas la largeur du contenu
        self.columnconfigure(1, minsize=self.vbar.winfo_reqwidth())
        self._bar_shown = True
        self.inner.bind("<Configure>", self._on_inner, add="+")
        self.canvas.bind("<Configure>", self._on_canvas, add="+")
        self.bind("<<ThemeChanged>>", self._restyle, add="+")
        for w in (self, self.canvas, self.inner):
            w._wt_scroll = self  # noqa: SLF001 - repère pour la molette
        install_wheel(self)

    def _restyle(self, _event: tk.Event | None = None) -> None:
        self.canvas.configure(background=theme.colors["bg"])

    def _on_inner(self, _event: tk.Event) -> None:
        self.canvas.configure(scrollregion=(0, 0, self.inner.winfo_reqwidth(),
                                            self.inner.winfo_reqheight()))

    def _on_canvas(self, event: tk.Event) -> None:
        self.canvas.itemconfigure(self._window, width=event.width)

    def _on_view(self, first: str, last: str) -> None:
        self.vbar.set(first, last)
        needed = float(first) > 0.0 or float(last) < 1.0
        if needed != self._bar_shown:
            self._bar_shown = needed
            if needed:
                self.vbar.grid()
            else:
                self.vbar.grid_remove()

    def can_scroll(self) -> bool:
        first, last = self.canvas.yview()
        return first > 0.0 or last < 1.0

    def scroll(self, steps: int) -> None:
        """Défile de ``steps`` crans de molette (négatif = vers le haut)."""
        self.canvas.yview_scroll(int(steps) * 3, "units")

    def scroll_to_top(self) -> None:
        self.canvas.yview_moveto(0.0)

    def scroll_to_bottom(self) -> None:
        self.update_idletasks()
        self.canvas.yview_moveto(1.0)

    def see(self, widget: tk.Misc) -> None:
        """Fait défiler, si besoin, pour que ``widget`` (un descendant de ``.inner``) soit visible."""
        self.update_idletasks()
        try:
            y = widget.winfo_rooty() - self.inner.winfo_rooty()
            height = widget.winfo_height()
        except tk.TclError:
            return
        total = max(1, self.inner.winfo_reqheight())
        top = self.canvas.canvasy(0)
        if y < top or y + height > top + self.canvas.winfo_height():
            self.canvas.yview_moveto(max(0.0, (y - px(12)) / total))

    def position(self) -> float:
        """Haut de la partie visible, entre 0 et 1."""
        return float(self.canvas.yview()[0])


# ---------------------------------------------------------------- textes, cartes
class WrapLabel(ttk.Label):
    """Texte qui revient à la ligne tout seul selon la largeur donnée par son parent.

    À placer avec ``pack(fill="x")`` ou ``grid(sticky="ew")``.
    """

    def __init__(self, parent: tk.Misc, text: str = "", style: str = "TLabel", **kw: Any):
        kw.setdefault("justify", "left")
        kw.setdefault("anchor", "w")
        kw.setdefault("wraplength", px(520))
        super().__init__(parent, text=fr(text), style=style, **kw)
        self._wrap = 0
        self.bind("<Configure>", self._on_configure, add="+")

    def configure(self, cnf: Any = None, **kw: Any) -> Any:  # type: ignore[override]
        if "text" in kw:
            kw["text"] = fr(kw["text"])
        return super().configure(cnf, **kw)

    config = configure  # type: ignore[assignment]

    def _on_configure(self, event: tk.Event) -> None:
        width = max(px(60), event.width - 4)
        if abs(width - self._wrap) > 2:
            self._wrap = width
            self.configure(wraplength=width)


class StatusDot(ttk.Frame):
    """Pastille d'état dessinée (pas un émoji) + texte : ✅ vert, ❌ rouge, ⚠ orange, ⏸ gris…

    ``kind`` : ok | error | warn | pause | info | off | busy.
    ``zone`` : "" (fond des pages), "Band", "Side" ou "Toast" selon l'endroit où elle est posée.
    """

    def __init__(self, parent: tk.Misc, kind: str = "off", text: str = "", *, size: int = 18,
                 zone: str = "", strong: bool = False, wrap: bool = False):
        super().__init__(parent, style=f"{zone}.TFrame" if zone else "TFrame")
        self.kind = ""
        self.text = text
        self._size = px(size)
        label_style = (f"{zone}Strong.TLabel" if strong else f"{zone}.TLabel") if zone else (
            "Strong.TLabel" if strong else "TLabel")
        self._icon = ttk.Label(self, style=f"{zone}.TLabel" if zone else "TLabel")
        self._icon.pack(side="left", anchor="n" if wrap else "center", pady=(px(2), 0) if wrap else 0)
        if wrap:
            self._label: ttk.Label = WrapLabel(self, text=text, style=label_style)
            self._label.pack(side="left", fill="x", expand=True, padx=(px(8), 0))
        else:
            self._label = ttk.Label(self, text=text, style=label_style)
            self._label.pack(side="left", padx=(px(8), 0))
        self.bind("<<ThemeChanged>>", lambda _e: self.set(self.kind, force=True), add="+")
        self.set(kind)

    def set(self, kind: str | None = None, text: str | None = None, *, force: bool = False) -> None:
        """Change l'état et / ou le texte (ne redessine que si ça change)."""
        if kind is not None and (kind != self.kind or force):
            self.kind = kind if kind in flags.STATUS_KINDS else "off"
            self._icon.configure(image=flags.status_image(self.kind, self._size, self))
        if text is not None and text != self.text:
            self.text = text
            self._label.configure(text=text)


class Card(ttk.Frame):
    """Carte : cadre arrondi avec un titre. Mets ton contenu dans ``.body``.

    ``.actions`` : zone à droite du titre (petits boutons). ``set_status("ok")`` affiche une
    pastille d'état devant le titre (liste de contrôle), ``set_status(None)`` l'enlève.
    """

    def __init__(self, parent: tk.Misc, title: str = "", *, subtitle: str = "",
                 status: str | None = None, padding: int = 16):
        super().__init__(parent, style="Card.TFrame", padding=px(padding))
        self.header = ttk.Frame(self)
        self._dot = ttk.Label(self.header)
        self._status: str | None = None
        self.title_label = ttk.Label(self.header, text=title, style="Subtitle.TLabel")
        self.title_label.pack(side="left")
        self.actions = ttk.Frame(self.header)
        self.actions.pack(side="right")
        if title:
            self.header.pack(fill="x")
        self.subtitle_label = WrapLabel(self, text=subtitle, style="Muted.TLabel")
        if subtitle:
            self.subtitle_label.pack(fill="x", pady=(px(2), 0))
        self.body = ttk.Frame(self)
        self.body.pack(fill="both", expand=True, pady=(px(10) if title or subtitle else 0, 0))
        self.bind("<<ThemeChanged>>", lambda _e: self.set_status(self._status, force=True), add="+")
        if status:
            self.set_status(status)

    def set_title(self, title: str) -> None:
        self.title_label.configure(text=title)

    def set_subtitle(self, text: str) -> None:
        self.subtitle_label.configure(text=text)
        if text and not self.subtitle_label.winfo_manager():
            self.subtitle_label.pack(fill="x", pady=(px(2), 0), before=self.body)
        elif not text and self.subtitle_label.winfo_manager():
            self.subtitle_label.pack_forget()

    def set_status(self, kind: str | None, *, force: bool = False) -> None:
        if kind == self._status and not force:
            return
        self._status = kind
        if kind:
            self._dot.configure(image=flags.status_image(kind, px(20), self))
            if not self._dot.winfo_manager():
                self._dot.pack(side="left", padx=(0, px(10)), before=self.title_label)
        elif self._dot.winfo_manager():
            self._dot.pack_forget()


# ---------------------------------------------------------------- vumètre, curseur
class VuMeter(tk.Canvas):
    """Petit vumètre horizontal. ``set(niveau)`` avec un niveau entre 0 et 1 (crête).

    L'affichage retombe en douceur : appelle ``set`` régulièrement (``on_tick`` suffit).
    ``zone`` : "" | "Band" | "Side" selon le fond sur lequel il est posé.
    """

    FLOOR_DB = 48.0

    def __init__(self, parent: tk.Misc, *, width: int = 110, height: int = 8, zone: str = ""):
        self._zone = zone
        super().__init__(parent, width=px(width), height=px(height), highlightthickness=0,
                         borderwidth=0, background=self._bg())
        self.level = 0.0  # ce qui est affiché, 0..1
        self._peak = 0.0
        self._peak_at = 0.0
        self._bar = self.create_rectangle(0, 0, 0, 0, width=0)
        self._hold = self.create_rectangle(0, 0, 0, 0, width=0)
        self._trough = self.create_rectangle(0, 0, 0, 0, width=0)
        self.tag_lower(self._trough)
        self.bind("<Configure>", lambda _e: self._draw(), add="+")
        self.bind("<<ThemeChanged>>", self._restyle, add="+")
        self._draw()

    def _bg(self) -> str:
        return theme.colors.get({"Band": "band", "Side": "sidebar", "Toast": "toast_bg"}.get(
            self._zone, "bg"), theme.colors["bg"])

    def _restyle(self, _event: tk.Event | None = None) -> None:
        self.configure(background=self._bg())
        self._draw()

    @classmethod
    def scale(cls, level: float) -> float:
        """Crête 0..1 -> longueur de barre 0..1 (échelle en décibels : plus lisible à l'œil)."""
        try:
            level = float(level)
        except (TypeError, ValueError):
            return 0.0
        if not level > 0.0:  # couvre aussi NaN
            return 0.0
        db = 20.0 * math.log10(min(1.0, level))
        return max(0.0, min(1.0, 1.0 + db / cls.FLOOR_DB))

    def set(self, level: float) -> None:
        target = self.scale(level)
        now = time.monotonic()
        shown = max(target, self.level * 0.72)
        if shown < 0.02:
            shown = 0.0
        peak = self._peak
        if target >= self._peak or now - self._peak_at > 1.2:
            self._peak, self._peak_at = target, now
        if shown != self.level or peak != self._peak:
            self.level = shown
            self._draw()

    def _draw(self) -> None:
        w, h = max(1, self.winfo_width()), max(1, self.winfo_height())
        if w <= 1:
            w, h = int(self.cget("width")), int(self.cget("height"))
        c = theme.colors
        self.coords(self._trough, 0, 0, w, h)
        self.itemconfigure(self._trough, fill=c["vu_bg"])
        color = c["ok"] if self.level < 0.8 else (c["warn"] if self.level < 0.94 else c["error"])
        self.coords(self._bar, 0, 0, round(w * self.level), h)
        self.itemconfigure(self._bar, fill=color)
        if self._peak > 0.02 and self._peak > self.level + 0.02:
            x = round(w * self._peak)
            self.coords(self._hold, x - max(1, px(2)), 0, x, h)
            self.itemconfigure(self._hold, fill=c["muted"])
        else:
            self.coords(self._hold, 0, 0, 0, 0)


def percent(value: float) -> str:
    return f"{float(value) * 100:.0f} %"


def seconds(value: float) -> str:
    return f"{float(value):.1f} s".replace(".", ",")


class Slider(ttk.Frame):
    """Curseur avec sa valeur écrite à côté : « ───●─── 80 % ».

    ``variable`` : tk.DoubleVar (par exemple ``app.var("sound_volume", tk.DoubleVar)``).
    ``fmt`` : fonction valeur -> texte (``percent`` par défaut, ``seconds`` existe aussi).
    ``step`` : arrondi de la valeur (0.05…). ``command(valeur)`` : appelé quand elle change.
    """

    def __init__(self, parent: tk.Misc, variable: tk.Variable, *, from_: float = 0.0,
                 to: float = 1.0, fmt: Callable[[float], str] = percent, length: int = 180,
                 step: float | None = None, command: Callable[[float], None] | None = None):
        super().__init__(parent)
        self.variable = variable
        self._fmt, self._step, self._command = fmt, step, command
        self._busy = False
        self.scale = ttk.Scale(self, from_=from_, to=to, length=px(length), variable=variable,
                               command=self._moved)
        self.scale.pack(side="left", fill="x", expand=True)
        self.value_label = ttk.Label(self, width=7, anchor="e", style="Muted.TLabel")
        self.value_label.pack(side="left", padx=(px(8), 0))
        self._trace = variable.trace_add("write", lambda *_: self._show())
        self.bind("<Destroy>", self._on_destroy, add="+")
        self._show()

    def _on_destroy(self, event: tk.Event) -> None:
        if event.widget is self:
            try:
                self.variable.trace_remove("write", self._trace)
            except tk.TclError:
                pass

    def _value(self) -> float | None:
        try:
            return float(self.variable.get())
        except (tk.TclError, ValueError):
            return None

    def _show(self) -> None:
        value = self._value()
        if value is not None and self.winfo_exists():
            self.value_label.configure(text=self._fmt(value))

    def _moved(self, _raw: str) -> None:
        if self._busy:
            return
        value = self._value()
        if value is None:
            return
        if self._step:
            snapped = round(round(value / self._step) * self._step, 6)
            if abs(snapped - value) > 1e-9:
                self._busy = True
                try:
                    self.variable.set(snapped)
                finally:
                    self._busy = False
                value = snapped
        if self._command:
            self._command(value)

    def set_state(self, enabled: bool) -> None:
        self.scale.state(["!disabled"] if enabled else ["disabled"])


# ---------------------------------------------------------------- forme d'onde
class Waveform(tk.Canvas):
    """Forme d'onde avec deux poignées (début / fin) déplaçables à la souris et une tête de lecture.

        wave.set_audio(x, sr)                  # x : tableau mono (ou (n, canaux)), sr : fréquence
        wave.set_selection(0.2, 1.4)           # en secondes
        debut, fin = wave.get_selection()
        wave.set_playhead(0.8)  /  wave.set_playhead(None)
        wave.on_change = lambda debut, fin: …  # pendant qu'on tire une poignée
        wave.on_seek = lambda t: …             # clic ailleurs que sur une poignée
    """

    MIN_LENGTH = 0.05  # secondes minimum entre les deux poignées

    def __init__(self, parent: tk.Misc, *, height: int = 150,
                 on_change: Callable[[float, float], None] | None = None,
                 on_seek: Callable[[float], None] | None = None):
        super().__init__(parent, height=px(height), highlightthickness=0, borderwidth=0,
                         background=theme.colors["wave_bg"])
        self.on_change = on_change
        self.on_seek = on_seek
        self.duration = 0.0
        self.sr = 0
        self._x: np.ndarray = np.zeros(0, np.float32)
        self._start = 0.0
        self._end = 0.0
        self._playhead: float | None = None
        self._drag: str | None = None
        self._peaks: np.ndarray | None = None
        self._peaks_w = 0
        self._redraw_job: str | None = None
        self.empty_text = "Pas encore de son"
        self.bind("<Configure>", lambda _e: self._schedule(), add="+")
        self.bind("<<ThemeChanged>>", self._restyle, add="+")
        self.bind("<ButtonPress-1>", self._press)
        self.bind("<B1-Motion>", self._motion)
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<Motion>", self._hover)
        self.bind("<Destroy>", self._on_destroy, add="+")

    # --- données
    def set_audio(self, x: Any, sr: int) -> None:
        """Charge un son et sélectionne tout."""
        data = np.asarray(x, dtype=np.float32) if x is not None else np.zeros(0, np.float32)
        if data.ndim == 2:
            data = data.mean(axis=1 if data.shape[1] <= data.shape[0] else 0)
        data = np.nan_to_num(data.reshape(-1), nan=0.0, posinf=0.0, neginf=0.0)
        self._x = data
        self.sr = int(sr) if sr and sr > 0 else 0
        self.duration = len(data) / self.sr if self.sr else 0.0
        self._start, self._end = 0.0, self.duration
        self._playhead = None
        self._peaks = None
        self.redraw()

    def clear(self) -> None:
        self.set_audio(None, 0)

    def set_selection(self, start: float, end: float) -> None:
        start, end = self._clean(start, end)
        if (start, end) != (self._start, self._end):
            self._start, self._end = start, end
            self._draw_overlay()

    def get_selection(self) -> tuple[float, float]:
        """(début, fin) en secondes."""
        return self._start, self._end

    def select_all(self) -> None:
        self.set_selection(0.0, self.duration)

    def set_playhead(self, t: float | None) -> None:
        """Position de la tête de lecture en secondes, ``None`` pour la cacher."""
        if t is not None:
            t = max(0.0, min(self.duration, float(t)))
        if t != self._playhead:
            self._playhead = t
            self._draw_playhead()

    def _clean(self, start: float, end: float) -> tuple[float, float]:
        try:
            start, end = float(start), float(end)
        except (TypeError, ValueError):
            return self._start, self._end
        if start != start or end != end:  # NaN
            return self._start, self._end
        start, end = min(start, end), max(start, end)
        start = max(0.0, min(self.duration, start))
        end = max(0.0, min(self.duration, end))
        gap = min(self.MIN_LENGTH, self.duration)
        if end - start < gap:
            end = min(self.duration, start + gap)
            start = max(0.0, end - gap)
        return start, end

    # --- dessin
    def _restyle(self, _event: tk.Event | None = None) -> None:
        self.configure(background=theme.colors["wave_bg"])
        self.redraw()

    def _on_destroy(self, event: tk.Event) -> None:
        if event.widget is self and self._redraw_job:
            try:
                self.after_cancel(self._redraw_job)
            except tk.TclError:
                pass
            self._redraw_job = None

    def _schedule(self) -> None:
        if self._redraw_job is None:
            self._redraw_job = self.after_idle(self._redraw_now)

    def _redraw_now(self) -> None:
        self._redraw_job = None
        if self.winfo_exists():
            self.redraw()

    def _size(self) -> tuple[int, int]:
        w, h = self.winfo_width(), self.winfo_height()
        if w <= 1 or h <= 1:
            w, h = max(w, int(self.cget("width"))), max(h, int(self.cget("height")))
        return max(2, w), max(2, h)

    def _pad(self) -> int:
        return px(10)

    def _t2x(self, t: float) -> float:
        w, _ = self._size()
        pad = self._pad()
        if self.duration <= 0:
            return pad
        return pad + (w - 2 * pad) * t / self.duration

    def _x2t(self, x: float) -> float:
        w, _ = self._size()
        pad = self._pad()
        if self.duration <= 0 or w <= 2 * pad:
            return 0.0
        return max(0.0, min(self.duration, (x - pad) * self.duration / (w - 2 * pad)))

    def _compute_peaks(self, bins: int) -> np.ndarray:
        """(bins, 2) minimum / maximum par colonne."""
        n = len(self._x)
        if n == 0 or bins <= 0:
            return np.zeros((0, 2), np.float32)
        bins = min(bins, n)
        edges = np.linspace(0, n, bins + 1).astype(np.int64)[:-1]
        lo = np.minimum.reduceat(self._x, edges)
        hi = np.maximum.reduceat(self._x, edges)
        return np.stack([lo, hi], axis=1).astype(np.float32)

    def _polygon(self, first: int, last: int, mid: float, amp: float, x0: float,
                 step: float) -> list[float]:
        peaks = self._peaks
        assert peaks is not None
        seg = peaks[first:last]
        xs = x0 + (np.arange(first, last) + 0.5) * step
        top = mid - np.clip(seg[:, 1], -1, 1) * amp
        bottom = mid - np.clip(seg[:, 0], -1, 1) * amp
        bottom = np.maximum(bottom, top + 1.0)  # un silence reste un trait visible
        pts = np.concatenate([np.stack([xs, top], 1), np.stack([xs[::-1], bottom[::-1]], 1)])
        return pts.reshape(-1).tolist()

    def redraw(self) -> None:
        """Redessine tout (appelé tout seul quand la taille ou le thème change)."""
        c = theme.colors
        w, h = self._size()
        self.delete("all")
        if self.duration <= 0 or len(self._x) == 0:
            self.create_text(w / 2, h / 2, text=self.empty_text, fill=c["faint"],
                             font=theme.font("body"))
            return
        pad = self._pad()
        bins = max(1, w - 2 * pad)
        if self._peaks is None or self._peaks_w != bins:
            self._peaks = self._compute_peaks(bins)
            self._peaks_w = bins
        mid = h / 2
        self.create_line(pad, mid, w - pad, mid, fill=c["border"], tags="base")
        n = len(self._peaks)
        if n >= 2:
            amp = (h / 2 - px(16))
            step = (w - 2 * pad) / n
            self.create_polygon(self._polygon(0, n, mid, amp, pad, step), fill=c["wave_dim"],
                                outline="", tags="base")
        self._draw_overlay()

    def _draw_overlay(self) -> None:
        """Partie gardée (en clair), poignées et durées : redessiné pendant qu'on tire."""
        self.delete("overlay")
        if self.duration <= 0 or self._peaks is None:
            return
        c = theme.colors
        w, h = self._size()
        pad = self._pad()
        n = len(self._peaks)
        mid = h / 2
        x_start, x_end = self._t2x(self._start), self._t2x(self._end)
        if n >= 2:
            step = (w - 2 * pad) / n
            first = int(max(0, min(n - 1, math.floor((x_start - pad) / step))))
            last = int(max(first + 1, min(n, math.ceil((x_end - pad) / step))))
            if last - first >= 2:
                self.create_polygon(self._polygon(first, last, mid, h / 2 - px(16), pad, step),
                                    fill=c["wave"], outline="", tags="overlay")
        grip_w, grip_h = px(10), px(26)
        for x, side in ((x_start, "start"), (x_end, "end")):
            self.create_line(x, 0, x, h, fill=c["handle"], width=max(2, px(2)), tags="overlay")
            self.create_rectangle(x - grip_w / 2, mid - grip_h / 2, x + grip_w / 2,
                                  mid + grip_h / 2, fill=c["handle"], outline=c["wave_bg"],
                                  tags="overlay")
            text = seconds(self._start if side == "start" else self._end)
            anchor = "nw" if x < w - px(70) else "ne"
            dx = px(6) if anchor == "nw" else -px(6)
            self.create_text(x + dx, px(3), text=text, anchor=anchor, fill=c["handle"],
                             font=theme.font("small"), tags="overlay")
        length = seconds(self._end - self._start)
        self.create_text(w - pad, h - px(3), text=f"Gardé : {length}", anchor="se",
                         fill=c["muted"], font=theme.font("small"), tags="overlay")
        self._draw_playhead()

    def _draw_playhead(self) -> None:
        self.delete("playhead")
        if self._playhead is None or self.duration <= 0:
            return
        _, h = self._size()
        x = self._t2x(self._playhead)
        self.create_line(x, 0, x, h, fill=theme.colors["playhead"], width=max(1, px(1)),
                         tags="playhead")

    # --- souris
    def _nearest_handle(self, x: float) -> str | None:
        if self.duration <= 0:
            return None
        d_start, d_end = abs(x - self._t2x(self._start)), abs(x - self._t2x(self._end))
        reach = px(12)
        if min(d_start, d_end) > reach:
            return None
        if d_start == d_end:  # poignées collées : on prend celle du côté de la souris
            return "start" if x < self._t2x(self._start) else "end"
        return "start" if d_start < d_end else "end"

    def _press(self, event: tk.Event) -> None:
        self._drag = self._nearest_handle(event.x)
        if self._drag is None and self.duration > 0 and self.on_seek:
            self.on_seek(self._x2t(event.x))

    def _motion(self, event: tk.Event) -> None:
        if self._drag is None:
            return
        t = self._x2t(event.x)
        gap = min(self.MIN_LENGTH, self.duration)
        if self._drag == "start":
            start, end = min(t, self._end - gap), self._end
        else:
            start, end = self._start, max(t, self._start + gap)
        start, end = self._clean(start, end)
        if (start, end) != (self._start, self._end):
            self._start, self._end = start, end
            self._draw_overlay()
            if self.on_change:
                self.on_change(start, end)

    def _release(self, _event: tk.Event) -> None:
        self._drag = None

    def _hover(self, event: tk.Event) -> None:
        wanted = "sb_h_double_arrow" if self._nearest_handle(event.x) else ""
        if str(self.cget("cursor")) != wanted:
            self.configure(cursor=wanted)


# ---------------------------------------------------------------- info-bulle
class Tooltip:
    """Petite explication qui apparaît quand la souris reste sur un widget.

    ``Tooltip(bouton, "Écouter dans le casque")`` ; ``text`` peut être une fonction sans argument.
    """

    def __init__(self, widget: tk.Misc, text: str | Callable[[], str], *, delay: int = 500):
        self.widget = widget
        self.text = text
        self.delay = delay
        self._job: str | None = None
        self._tip: tk.Toplevel | None = None
        widget.bind("<Enter>", self._enter, add="+")
        widget.bind("<Leave>", self._leave, add="+")
        widget.bind("<ButtonPress>", self._leave, add="+")
        widget.bind("<Destroy>", self._leave, add="+")

    def _enter(self, _event: tk.Event | None = None) -> None:
        self._cancel()
        try:
            self._job = self.widget.after(self.delay, self.show)
        except tk.TclError:
            self._job = None

    def _cancel(self) -> None:
        if self._job is not None:
            try:
                self.widget.after_cancel(self._job)
            except tk.TclError:
                pass
            self._job = None

    def _leave(self, _event: tk.Event | None = None) -> None:
        self._cancel()
        self.hide()

    def show(self) -> None:
        self._job = None
        text = self.text() if callable(self.text) else self.text
        if not text or self._tip is not None:
            return
        try:
            if not self.widget.winfo_exists():
                return
            c = theme.colors
            tip = tk.Toplevel(self.widget)
            tip.wm_overrideredirect(True)
            try:
                tip.wm_attributes("-topmost", True)
            except tk.TclError:
                pass
            tip.configure(background=c["border"])
            tk.Label(tip, text=text, justify="left", background=c["tooltip_bg"],
                     foreground=c["fg"], font=theme.font("small"), wraplength=px(320),
                     padx=px(8), pady=px(5)).pack(padx=1, pady=1)
            x = self.widget.winfo_rootx() + px(8)
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + px(6)
            tip.update_idletasks()
            x = max(0, min(x, tip.winfo_screenwidth() - tip.winfo_reqwidth() - 4))
            if y + tip.winfo_reqheight() > tip.winfo_screenheight():
                y = self.widget.winfo_rooty() - tip.winfo_reqheight() - px(6)
            tip.wm_geometry(f"+{x}+{y}")
            self._tip = tip
        except tk.TclError:
            self._tip = None

    def hide(self) -> None:
        tip, self._tip = self._tip, None
        if tip is not None:
            try:
                tip.destroy()
            except tk.TclError:
                pass


# ---------------------------------------------------------------- messages courts (toasts)
class Toast(tk.Frame):
    """Un message court : barre de couleur, pastille, texte, bouton d'action facultatif, croix."""

    def __init__(self, parent: tk.Misc, text: str, kind: str = "info", *,
                 action: tuple[str, Callable[[], None]] | None = None,
                 on_close: Callable[["Toast"], None] | None = None):
        c = theme.colors
        super().__init__(parent, background=c["toast_bg"], highlightthickness=1,
                         highlightbackground=c["border"], highlightcolor=c["border"])
        self.text, self.kind = text, kind
        self._on_close = on_close
        self.job: str | None = None
        color = c.get({"ok": "ok", "warn": "warn", "error": "error"}.get(kind, "info"), c["info"])
        tk.Frame(self, background=color, width=px(4)).pack(side="left", fill="y")
        icon_kind = kind if kind in ("ok", "warn", "error") else "info"
        ttk.Label(self, image=flags.status_image(icon_kind, px(18), self),
                  style="Toast.TLabel").pack(side="left", padx=(px(12), px(10)), pady=px(10))
        ttk.Button(self, text="✕", style="Toast.Flat.TButton", width=2,
                   command=self.close).pack(side="right", padx=(0, px(6)))
        if action:
            label, callback = action

            def run() -> None:
                self.close()
                callback()

            ttk.Button(self, text=label, style="Toast.Flat.TButton",
                       command=run).pack(side="right", padx=(px(4), 0))
        self.label = ttk.Label(self, text=fr(text), style="Toast.TLabel", wraplength=px(460),
                               justify="left")
        self.label.pack(side="left", padx=(0, px(12)), pady=px(8))

    def close(self) -> None:
        if self._on_close:
            self._on_close(self)


class ToastHost:
    """Empile les messages courts en bas d'une zone (au plus 3 à la fois)."""

    MAX = 3

    def __init__(self, parent: tk.Misc):
        self.parent = parent
        self.toasts: list[Toast] = []

    def show(self, text: str, kind: str = "info", ms: int = 3500, *,
             action: tuple[str, Callable[[], None]] | None = None) -> Toast | None:
        """Affiche un message. ``ms <= 0`` : il reste jusqu'à ce qu'on le ferme."""
        text = str(text).strip()
        if not text:
            return None
        try:
            if not self.parent.winfo_exists():
                return None
        except tk.TclError:
            return None
        for old in self.toasts:  # le même message déjà affiché : on le prolonge seulement
            if old.text == text and old.kind == kind and action is None:
                self._arm(old, ms)
                return old
        while len(self.toasts) >= self.MAX:
            self.dismiss(self.toasts[0])
        toast = Toast(self.parent, text, kind, action=action, on_close=self.dismiss)
        self.toasts.append(toast)
        self._arm(toast, ms)
        self._layout()
        return toast

    def _arm(self, toast: Toast, ms: int) -> None:
        if toast.job is not None:
            try:
                toast.after_cancel(toast.job)
            except tk.TclError:
                pass
            toast.job = None
        if ms and ms > 0:
            toast.job = toast.after(int(ms), lambda: self.dismiss(toast))

    def dismiss(self, toast: Toast) -> None:
        if toast in self.toasts:
            self.toasts.remove(toast)
        try:
            if toast.job is not None:
                toast.after_cancel(toast.job)
            toast.destroy()
        except tk.TclError:
            pass
        self._layout()

    def clear(self) -> None:
        for toast in list(self.toasts):
            self.dismiss(toast)

    def _layout(self) -> None:
        y = -px(16)
        for toast in reversed(self.toasts):
            try:
                toast.place(relx=0.5, rely=1.0, anchor="s", y=y)
                toast.lift()
                toast.update_idletasks()
                y -= toast.winfo_reqheight() + px(8)
            except tk.TclError:
                pass


# ---------------------------------------------------------------- choix de la nation, de l'événement
class _Tile(tk.Frame):
    """Tuile cliquable (image + texte) avec survol et sélection."""

    def __init__(self, parent: tk.Misc, key: str, image: tk.PhotoImage, text: str,
                 command: Callable[[str], None], *, show_text: bool = True, pad: int = 6):
        c = theme.colors
        super().__init__(parent, background=c["bg"], highlightthickness=max(2, px(2)),
                         highlightbackground=c["bg"], highlightcolor=c["bg"], cursor="hand2",
                         takefocus=1)
        self.key = key
        self.selected = False
        self._hover = False
        self._command = command
        self.image_label = tk.Label(self, image=image, background=c["bg"], borderwidth=0)
        self.image_label.pack(padx=px(pad), pady=(px(pad), px(2) if show_text else px(pad)))
        self.text_label = tk.Label(self, text=text, background=c["bg"], foreground=c["fg"],
                                   font=theme.font("small"), borderwidth=0)
        self.badge_label = tk.Label(self, text="", background=c["bg"], foreground=c["muted"],
                                    font=theme.font("small"), borderwidth=0)
        if show_text:
            self.text_label.pack(padx=px(4), pady=(0, px(4)))
        for w in (self, self.image_label, self.text_label, self.badge_label):
            w.bind("<Button-1>", self._click, add="+")
            w.bind("<Enter>", lambda _e: self._set_hover(True), add="+")
            w.bind("<Leave>", lambda _e: self._set_hover(False), add="+")
        self.bind("<Return>", self._click, add="+")
        self.bind("<space>", self._click, add="+")
        self.bind("<FocusIn>", lambda _e: self.paint(), add="+")
        self.bind("<FocusOut>", lambda _e: self.paint(), add="+")

    def _click(self, _event: tk.Event | None = None) -> None:
        self._command(self.key)

    def _set_hover(self, on: bool) -> None:
        if on != self._hover:
            self._hover = on
            self.paint()

    def set_badge(self, text: str) -> None:
        self.badge_label.configure(text=text)
        if text and not self.badge_label.winfo_manager():
            self.badge_label.pack(padx=px(4), pady=(0, px(4)))
        elif not text and self.badge_label.winfo_manager():
            self.badge_label.pack_forget()

    def paint(self) -> None:
        c = theme.colors
        bg = c["field"] if (self.selected or self._hover) else c["bg"]
        try:
            focused = self.focus_get() is self
        except (tk.TclError, KeyError):
            focused = False
        edge = c["accent"] if self.selected else (c["faint"] if focused else bg)
        self.configure(background=bg, highlightbackground=edge, highlightcolor=edge)
        self.image_label.configure(background=bg)
        self.text_label.configure(background=bg, foreground=c["fg"],
                                  font=theme.font("bold" if self.selected else "small"))
        self.badge_label.configure(background=bg, foreground=c["muted"])


class NationPicker(ttk.Frame):
    """Grille de drapeaux cliquables (+ « Auto », + « Toutes » si demandé).

        picker = NationPicker(parent, value="auto", command=lambda cle: …)
        picker.get() / picker.set("france")     # set() n'appelle pas command
        picker.set_badges({"france": "3 sons"}) # petit texte sous le nom
        picker.set_label("auto", "Auto (France)")

    Clés : celles de ``nations.NATIONS``, plus "auto" (``include_auto``) et "common"
    (``include_common``, « Toutes les nations »). ``flag`` : taille des drapeaux en pixels.
    ``show_names=False`` : drapeaux seuls (le nom apparaît en info-bulle), pour une barre compacte.
    """

    def __init__(self, parent: tk.Misc, *, value: str = "auto",
                 command: Callable[[str], None] | None = None, include_auto: bool = True,
                 include_common: bool = False, columns: int = 6, flag: tuple[int, int] = (48, 32),
                 show_names: bool = True):
        super().__init__(parent)
        self.command = command
        self._value = value
        self.tiles: dict[str, _Tile] = {}
        keys: list[tuple[str, str]] = []
        if include_auto:
            keys.append(("auto", "Auto"))
        keys += list(NATIONS.items())
        if include_common:
            keys.append(("common", "Toutes"))
        fw, fh = px(flag[0]), px(flag[1])
        for i, (key, label) in enumerate(keys):
            tile = _Tile(self, key, flags.flag_image(key, fw, fh, self), label, self._clicked,
                         show_text=show_names, pad=6 if show_names else 4)
            tile.grid(row=i // columns, column=i % columns, padx=px(2), pady=px(2), sticky="n")
            if not show_names:
                Tooltip(tile, "Toutes les nations (sons de secours)" if key == "common" else label)
            self.tiles[key] = tile
        self.bind("<<ThemeChanged>>", lambda _e: self._paint(), add="+")
        self._paint()

    def _clicked(self, key: str) -> None:
        changed = key != self._value
        self.set(key)
        if self.command and changed:
            self.command(key)

    def _paint(self) -> None:
        for key, tile in self.tiles.items():
            tile.selected = key == self._value
            tile.paint()

    def get(self) -> str:
        return self._value

    def set(self, key: str) -> None:
        if key != self._value:
            self._value = key
            self._paint()

    def set_badges(self, badges: dict[str, str]) -> None:
        for key, tile in self.tiles.items():
            tile.set_badge(str(badges.get(key, "")))

    def set_label(self, key: str, text: str) -> None:
        if key in self.tiles:
            self.tiles[key].text_label.configure(text=text)


class EventTabs(ttk.Frame):
    """Onglets « Rechargement | Canon prêt » (ou d'autres choix : ``events={cle: libellé}``).

        tabs = EventTabs(parent, value="reload", command=lambda cle: …)
        tabs.get() / tabs.set("ready") / tabs.set_counts({"reload": 4, "ready": 0})
    """

    def __init__(self, parent: tk.Misc, *, value: str = "reload",
                 command: Callable[[str], None] | None = None,
                 events: dict[str, str] | None = None):
        super().__init__(parent)
        self.command = command
        self.events = dict(events or EVENT_LABELS)
        self._value = value if value in self.events else next(iter(self.events))
        self._counts: dict[str, int] = {}
        self._tabs: dict[str, tuple[tk.Frame, tk.Label, tk.Frame]] = {}
        self._hover: str | None = None
        c = theme.colors
        for i, key in enumerate(self.events):
            tab = tk.Frame(self, background=c["bg"], cursor="hand2")
            label = tk.Label(tab, text="", background=c["bg"], padx=px(14), pady=px(7),
                             borderwidth=0)
            label.pack()
            bar = tk.Frame(tab, height=max(2, px(3)), background=c["bg"])
            bar.pack(fill="x")
            tab.grid(row=0, column=i, padx=(0, px(4)))
            for w in (tab, label, bar):
                w.bind("<Button-1>", lambda _e, k=key: self._clicked(k), add="+")
                w.bind("<Enter>", lambda _e, k=key: self._set_hover(k), add="+")
                w.bind("<Leave>", lambda _e: self._set_hover(None), add="+")
            self._tabs[key] = (tab, label, bar)
        self.bind("<<ThemeChanged>>", lambda _e: self._paint(), add="+")
        self._paint()

    def _clicked(self, key: str) -> None:
        changed = key != self._value
        self.set(key)
        if self.command and changed:
            self.command(key)

    def _set_hover(self, key: str | None) -> None:
        if key != self._hover:
            self._hover = key
            self._paint()

    def _paint(self) -> None:
        c = theme.colors
        for key, (tab, label, bar) in self._tabs.items():
            on = key == self._value
            bg = c["field"] if (key == self._hover and not on) else c["bg"]
            text = self.events[key]
            if key in self._counts:
                text += f" ({self._counts[key]})"
            tab.configure(background=bg)
            label.configure(text=text, background=bg, foreground=c["fg"] if on else c["muted"],
                            font=theme.font("bold" if on else "body"))
            bar.configure(background=c["accent"] if on else bg)

    def get(self) -> str:
        return self._value

    def set(self, key: str) -> None:
        if key in self.events and key != self._value:
            self._value = key
            self._paint()

    def set_counts(self, counts: dict[str, int]) -> None:
        self._counts = dict(counts)
        self._paint()


# ---------------------------------------------------------------- choix d'une touche
class KeyPicker(ttk.Frame):
    """Choix d'une touche : affiche la touche, « Changer » attend l'appui, ✕ l'enlève.

        KeyPicker(parent, app, app.var("hotkeys.play"))
        KeyPicker(parent, app, app.var("ptt_key"), exclusive=True)   # refusée si déjà prise

    ``variable`` : tk.StringVar qui contient le nom de la touche (« f8 », « mouse_left », « »).
    Quand la touche change : l'appli rebranche ses raccourcis (``app.rebind_inputs()``), prévient
    si la touche sert déjà ailleurs, puis appelle ``on_change(nom)``. Une touche déjà prise par
    la touche pour parler (ou n'importe quel doublon si ``exclusive``) est refusée.
    ``mouse=False`` : les boutons de la souris ne sont pas acceptés (raccourcis clavier seulement).
    Échap, ou un clic sur « Annuler », arrête l'attente sans rien changer.
    """

    TIMEOUT_MS = 8000

    def __init__(self, parent: tk.Misc, app: Any, variable: tk.StringVar, *,
                 on_change: Callable[[str], None] | None = None, exclusive: bool = False,
                 allow_clear: bool = True, mouse: bool = True):
        super().__init__(parent)
        self.app = app
        self.variable = variable
        self.on_change = on_change
        self.exclusive = exclusive
        self.mouse = mouse
        self.listening = False
        self._timeout: str | None = None
        self._bind_id: str | None = None
        self._last_capture = 0.0
        # largeur fixe : les boutons ne bougent pas quand le texte change
        self.value_label = ttk.Label(self, width=20, anchor="w", style="Strong.TLabel")
        self.value_label.pack(side="left")
        self.button = ttk.Button(self, text="Changer", command=self._toggle)
        self.button.pack(side="left", padx=(px(8), 0))
        self.clear_button = ttk.Button(self, text="✕", width=2, style="Flat.TButton",
                                       command=self.clear)
        if allow_clear:
            self.clear_button.pack(side="left", padx=(px(4), 0))
            Tooltip(self.clear_button, "Enlever la touche")
        self._trace = variable.trace_add("write", lambda *_: self._show())
        self.bind("<Destroy>", self._on_destroy, add="+")
        self._show()

    def _on_destroy(self, event: tk.Event) -> None:
        if event.widget is not self:
            return
        self._stop_listening()
        try:
            self.variable.trace_remove("write", self._trace)
        except tk.TclError:
            pass

    def _show(self) -> None:
        if not self.winfo_exists():
            return
        try:
            name = self.variable.get()
        except tk.TclError:
            name = ""
        if self.listening:
            self.value_label.configure(text="Appuie sur une touche…")
        else:
            self.value_label.configure(text=key_label(name))

    def _toggle(self) -> None:
        if self.listening:
            self._stop_listening()
        elif time.monotonic() - self._last_capture > 0.4:  # le clic qui vient d'être choisi
            self._start_listening()

    def _start_listening(self) -> None:
        self.listening = True
        self.button.configure(text="Annuler")
        self._show()
        if self._arm_global():
            pass
        else:  # pas d'écoute globale : on prend la touche tapée dans la fenêtre
            top = self.winfo_toplevel()
            self._bind_id = top.bind("<KeyPress>", self._tk_key, add="+")
            try:
                self.focus_set()
            except tk.TclError:
                pass
        self._timeout = self.after(self.TIMEOUT_MS, self._stop_listening)

    def _arm_global(self) -> bool:
        """Demande à l'écoute globale la prochaine touche (ou le prochain clic). Faux si absente."""
        inputs = getattr(self.app, "inputs", None)
        if not getattr(self.app, "inputs_active", False) or inputs is None:
            return False
        inputs.capture_next = lambda name: self.app.call_soon(self._got, name)
        return True

    def _over_own_buttons(self) -> bool:
        try:
            under = self.winfo_containing(*self.winfo_pointerxy())
        except (tk.TclError, KeyError):
            return False
        return under in (self.button, self.clear_button)

    def _stop_listening(self) -> None:
        was = self.listening
        self.listening = False
        if self._timeout is not None:
            try:
                self.after_cancel(self._timeout)
            except tk.TclError:
                pass
            self._timeout = None
        inputs = getattr(self.app, "inputs", None)
        if was and inputs is not None and getattr(self.app, "inputs_active", False):
            inputs.capture_next = None
        if self._bind_id is not None:
            try:
                self.winfo_toplevel().unbind("<KeyPress>", self._bind_id)
            except tk.TclError:
                pass
            self._bind_id = None
        try:
            if self.winfo_exists():
                self.button.configure(text="Changer")
                self._show()
        except tk.TclError:
            pass

    def _tk_key(self, event: tk.Event) -> str | None:
        if not self.listening:
            return None
        self._got(_tk_key_name(event))
        return "break"

    def _got(self, name: str) -> None:
        if not self.listening or not self.winfo_exists():
            return
        name = (name or "").strip().lower().replace(" ", "_")
        if name.startswith("mouse_"):
            if self._over_own_buttons():  # clic sur « Annuler » ou ✕ : ce n'est pas un choix
                name = ""
            elif not self.mouse:  # souris refusée : on continue d'attendre une touche
                self._arm_global()
                return
        self._last_capture = time.monotonic()
        self._stop_listening()
        if name and name != "esc":
            self.choose(name)

    def clear(self) -> None:
        self._stop_listening()
        self.choose("")

    def choose(self, name: str) -> bool:
        """Applique une touche (comme si le joueur venait de l'appuyer). Faux si refusée."""
        try:
            old = self.variable.get()
        except tk.TclError:
            old = ""
        if name == old:
            return True
        app = self.app
        users: list[tuple[str, str]] = []
        if name and hasattr(app, "key_users"):
            users = list(app.key_users(name))
        if users:
            names = ", ".join(label for _, label in users)
            if self.exclusive or any(who == "ptt_key" for who, _ in users):
                app.toast(f"{key_label(name)} sert déjà pour {names}. Choisis une autre touche.",
                          "error", 6000)
                return False
            app.toast(f"Attention : {key_label(name)} sert aussi pour {names}.", "warn", 6000)
        self.variable.set(name)
        if hasattr(app, "rebind_inputs"):
            app.rebind_inputs()
        if self.on_change:
            self.on_change(name)
        return True


# ---------------------------------------------------------------- fenêtres de dialogue
class Dialog(tk.Toplevel):
    """Fenêtre secondaire au thème de l'appli. Mets ton contenu dans ``.body``.

    Le titre est répété en gras en haut de la fenêtre (``heading=False`` pour l'enlever).

        dlg = Dialog(parent, "Titre")
        ttk.Label(dlg.body, text="…").pack()
        dlg.add_button("Enregistrer", lambda: dlg.close("ok"), style="Accent.TButton")
        dlg.add_button("Annuler", dlg.cancel)
        resultat = dlg.wait()        # bloque jusqu'à la fermeture (None si annulé / Échap)
        # ou dlg.show() pour une fenêtre qui ne bloque pas l'appli

    ``Dialog.current`` : la dernière fenêtre ouverte. ``Dialog.auto`` : pour les essais
    automatiques, fonction appelée avec la fenêtre dès qu'elle s'affiche (pour y répondre).
    """

    current: "Dialog | None" = None
    auto: Callable[["Dialog"], None] | None = None

    def __init__(self, parent: tk.Misc, title: str, *, modal: bool = True,
                 resizable: bool = False, padding: int = 22, heading: bool = True):
        self._parent_top = parent.winfo_toplevel()
        super().__init__(self._parent_top)
        self.withdraw()
        self.title(title)
        self.configure(background=theme.colors["bg"])
        self.resizable(resizable, resizable)
        self.modal = modal
        self.result: Any = None
        self.closed = False
        self.on_closed: Callable[[Any], None] | None = None
        pad = px(padding)
        self.buttons = ttk.Frame(self, padding=(pad, 0, pad, pad))
        self.buttons.pack(side="bottom", fill="x")
        self.heading_label = ttk.Label(self, text=title, style="Subtitle.TLabel",
                                       padding=(pad, pad, pad, 0))
        if heading and title:
            self.heading_label.pack(side="top", fill="x")
        self.body = ttk.Frame(self, padding=(pad, px(12) if heading and title else pad, pad, px(16)))
        self.body.pack(side="top", fill="both", expand=True)
        self.protocol("WM_DELETE_WINDOW", self.cancel)
        self.bind("<Escape>", lambda _e: self.cancel(), add="+")
        try:
            self.transient(self._parent_top)
        except tk.TclError:
            pass

    def add_button(self, text: str, command: Callable[[], Any], *, style: str = "TButton",
                   side: str = "right") -> ttk.Button:
        button = ttk.Button(self.buttons, text=text, command=command, style=style)
        button.pack(side=side, padx=(px(8), 0) if side == "right" else (0, px(8)))
        return button

    def show(self) -> None:
        """Affiche la fenêtre, centrée sur l'appli."""
        Dialog.current = self
        self.update_idletasks()
        top = self._parent_top
        w, h = self.winfo_reqwidth(), self.winfo_reqheight()
        try:
            x = top.winfo_rootx() + (top.winfo_width() - w) // 2
            y = top.winfo_rooty() + (top.winfo_height() - h) // 3
            x = max(0, min(x, self.winfo_screenwidth() - w))
            y = max(0, min(y, self.winfo_screenheight() - h))
            self.geometry(f"+{x}+{y}")
        except tk.TclError:
            pass
        self.deiconify()
        theme_window(self)
        self.lift()
        if self.modal:
            try:
                self.wait_visibility()
                self.grab_set()
            except tk.TclError:
                pass
        try:
            self.focus_set()
        except tk.TclError:
            pass
        if Dialog.auto is not None:
            auto = Dialog.auto
            self.after(30, lambda: auto(self) if not self.closed else None)

    def wait(self) -> Any:
        """Affiche la fenêtre et attend sa fermeture ; renvoie ``result``."""
        self.show()
        try:
            self.wait_window(self)
        except tk.TclError:
            pass
        return self.result

    def close(self, result: Any = None) -> None:
        if self.closed:
            return
        self.closed = True
        self.result = result
        if Dialog.current is self:
            Dialog.current = None
        try:
            self.grab_release()
        except tk.TclError:
            pass
        try:
            self.destroy()
        except tk.TclError:
            pass
        if self.on_closed:
            self.on_closed(result)

    def cancel(self) -> None:
        self.close(None)


def theme_window(window: tk.Misc) -> None:
    """Barre de titre sombre sous Windows quand le thème est sombre (sans effet ailleurs)."""
    if not sys.platform.startswith("win"):
        return
    try:
        import ctypes

        window.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(window.winfo_id())
        value = ctypes.c_int(1 if theme.name == "dark" else 0)
        for attribute in (20, 19):  # selon la version de Windows 10 / 11
            if ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    hwnd, attribute, ctypes.byref(value), ctypes.sizeof(value)) == 0:
                break
    except Exception:  # noqa: BLE001 - purement décoratif
        pass


def confirm(parent: tk.Misc, title: str, message: str, *, ok_text: str = "Oui",
            cancel_text: str = "Annuler", danger: bool = False) -> bool:
    """Question oui / non. Vrai si le joueur accepte."""
    dlg = Dialog(parent, title)
    ttk.Label(dlg.body, text=fr(message), wraplength=px(420), justify="left").pack(anchor="w")
    ok = dlg.add_button(ok_text, lambda: dlg.close(True),
                        style="Danger.TButton" if danger else "Accent.TButton")
    dlg.add_button(cancel_text, dlg.cancel)
    dlg.bind("<Return>", lambda _e: dlg.close(True), add="+")
    dlg.ok_button = ok  # type: ignore[attr-defined]
    return bool(dlg.wait())


def show_message(parent: tk.Misc, title: str, message: str, *, kind: str = "info",
                 ok_text: str = "OK") -> None:
    """Message à lire, avec un seul bouton."""
    dlg = Dialog(parent, title)
    row = ttk.Frame(dlg.body)
    row.pack(fill="x")
    ttk.Label(row, image=flags.status_image(kind, px(26), dlg)).pack(side="left", anchor="n",
                                                                     padx=(0, px(14)))
    ttk.Label(row, text=fr(message), wraplength=px(420), justify="left").pack(side="left", anchor="w")
    dlg.add_button(ok_text, lambda: dlg.close(True), style="Accent.TButton")
    dlg.bind("<Return>", lambda _e: dlg.close(True), add="+")
    dlg.wait()


def ask_text(parent: tk.Misc, title: str, prompt: str, initial: str = "", *,
             ok_text: str = "OK", cancel_text: str = "Annuler",
             validate: Callable[[str], str | None] | None = None) -> str | None:
    """Demande un texte court. Renvoie le texte (sans espaces autour) ou ``None`` si annulé.

    ``validate(texte)`` peut renvoyer une phrase d'erreur à afficher (la fenêtre reste ouverte).
    """
    dlg = Dialog(parent, title)
    ttk.Label(dlg.body, text=fr(prompt), wraplength=px(420), justify="left").pack(anchor="w")
    var = tk.StringVar(master=dlg, value=initial)
    entry = ttk.Entry(dlg.body, textvariable=var, width=38)
    entry.pack(fill="x", pady=(px(10), 0))
    error = ttk.Label(dlg.body, text="", style="Error.TLabel", wraplength=px(420), justify="left")
    error.pack(anchor="w", pady=(px(6), 0))

    def accept() -> None:
        text = var.get().strip()
        problem = validate(text) if validate else (None if text else "Écris quelque chose.")
        if problem:
            error.configure(text=problem)
            return
        dlg.close(text)

    dlg.add_button(ok_text, accept, style="Accent.TButton")
    dlg.add_button(cancel_text, dlg.cancel)
    dlg.bind("<Return>", lambda _e: accept(), add="+")
    dlg.entry, dlg.var, dlg.accept = entry, var, accept  # type: ignore[attr-defined]
    entry.focus_set()
    entry.selection_range(0, "end")
    entry.icursor("end")
    dlg.after(60, lambda: entry.focus_set() if entry.winfo_exists() else None)
    result = dlg.wait()
    return result if isinstance(result, str) else None
