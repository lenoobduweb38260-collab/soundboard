"""Mini-fenêtre « au-dessus du jeu » : la pièce, la distance et les millièmes, toujours visibles.

Petite fenêtre sans bordure, toujours au premier plan, à moitié transparente, qu'on déplace à la
souris. Elle ne prend JAMAIS le clavier, sauf pendant la « saisie rapide » : là on tape une
distance puis Entrée, et elle rend la main à la fenêtre d'avant (le jeu).

Aucune touche ni aucun clic n'est envoyé : sous Windows on demande seulement au système de ne pas
activer la fenêtre, puis de redonner le clavier à la fenêtre d'avant (ctypes, toujours dans un
``try`` ; sans effet ailleurs).

    overlay = Overlay(app, on_distance=lambda metres: ..., on_moved=lambda x, y: ...,
                      on_quick_end=lambda: ...)   # fin de saisie rapide, quelle qu'en soit la raison
    overlay.show((x, y))            # ou overlay.show(None) : en haut à droite de l'écran
    overlay.set_content("Artillerie fixe — États-Unis", "743 m", "825", "", "ok")
    overlay.begin_quick()           # saisie rapide
    overlay.hide() ; overlay.close()
"""

from __future__ import annotations

import math
import sys
import tkinter as tk
from typing import Any, Callable

from wt_soundboard import artillery
from wt_soundboard.ui import theme, widgets
from wt_soundboard.ui.theme import px

# couleurs fixes (lisibles par-dessus un jeu, quel que soit le thème de l'appli)
BG = "#101214"
FG = "#f2f2f2"
MUTED = "#a9b0b6"
NUMBER = "#ffd166"
BAD = "#ff6b61"
WARN = "#f0c24b"
EDGE = "#3d444b"
ALPHA = 0.86
MARGIN = 24  # écart avec le bord de l'écran quand aucune place n'est mémorisée
KEEP_ON_TOP_MS = 2000  # certains jeux repassent devant : on se remet au premier plan
WIDTH = 300  # largeur fixe : la fenêtre ne s'élargit pas (elle sortirait de l'écran)
QUICK_TIMEOUT_MS = 20000  # saisie rapide oubliée : abandonnée toute seule (raccourcis rebranchés)

# styles de fenêtre Windows
GWL_EXSTYLE = -20
WS_EX_NOACTIVATE = 0x08000000  # un clic ne donne pas le clavier à la fenêtre
WS_EX_TOOLWINDOW = 0x00000080  # pas d'icône dans la barre des tâches

HINT_IDLE = "Glisse-moi où tu veux."
HINT_QUICK = "Tape la distance, puis Entrée (Échap : annuler)."


# ------------------------------------------------------------------ Windows (ctypes, facultatif)
def _win() -> Any | None:
    """``ctypes.windll`` sous Windows, None ailleurs (ou si ctypes ne répond pas)."""
    if not sys.platform.startswith("win"):
        return None
    try:
        import ctypes

        return ctypes.windll
    except Exception:  # noqa: BLE001 - jamais bloquant
        return None


def window_handle(window: tk.Misc) -> int | None:
    """Poignée Windows de la fenêtre (None ailleurs ou en cas d'échec)."""
    win = _win()
    if win is None:
        return None
    try:
        return int(win.user32.GetAncestor(int(window.winfo_id()), 2)) or None  # 2 = GA_ROOT
    except Exception:  # noqa: BLE001
        return None


def never_activate(window: tk.Misc) -> bool:
    """Sous Windows : un clic sur la fenêtre ne lui donne plus le clavier (le jeu le garde)."""
    win = _win()
    hwnd = window_handle(window)
    if win is None or hwnd is None:
        return False
    try:
        style = int(win.user32.GetWindowLongW(hwnd, GWL_EXSTYLE))
        win.user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW)
        return True
    except Exception:  # noqa: BLE001
        return False


def foreground_window() -> int | None:
    """La fenêtre qui a le clavier en ce moment (Windows seulement)."""
    win = _win()
    if win is None:
        return None
    try:
        return int(win.user32.GetForegroundWindow()) or None
    except Exception:  # noqa: BLE001
        return None


def give_keyboard(hwnd: int | None) -> bool:
    """Donne le clavier à la fenêtre ``hwnd`` (Windows seulement). N'envoie aucune touche.

    Windows ne laisse passer la demande que si notre fil est « attaché » à celui de la fenêtre
    qui a le clavier : on s'y attache juste le temps de l'appel.
    """
    win = _win()
    if win is None or not hwnd:
        return False
    try:
        user32 = win.user32
        mine = win.kernel32.GetCurrentThreadId()
        front = user32.GetForegroundWindow()
        other = user32.GetWindowThreadProcessId(front, None) if front else 0
        attached = bool(other and other != mine and user32.AttachThreadInput(mine, other, True))
        try:
            return bool(user32.SetForegroundWindow(hwnd))
        finally:
            if attached:
                user32.AttachThreadInput(mine, other, False)
    except Exception:  # noqa: BLE001
        return False


# ------------------------------------------------------------------ la fenêtre
class Overlay(tk.Toplevel):
    """La mini-fenêtre. Créée cachée : ``show()`` l'affiche."""

    def __init__(self, parent: tk.Misc, *, on_distance: Callable[[float], None] | None = None,
                 on_moved: Callable[[int, int], None] | None = None,
                 on_quick_end: Callable[[], None] | None = None):
        super().__init__(parent)
        self.withdraw()
        self.on_distance = on_distance
        self.on_moved = on_moved
        self.on_quick_end = on_quick_end
        self._quick_job: str | None = None
        self.quick = False  # saisie rapide en cours
        self.shown = False
        self._drag: tuple[int, int] | None = None
        self._previous: int | None = None  # fenêtre à qui rendre le clavier
        self._parked = False  # cachée le temps d'une capture d'écran
        self._last_message: tuple[str, str] = ("", "ok")
        self._top_job: str | None = None
        self.title("Artillerie")
        self.configure(background=EDGE)
        try:
            self.overrideredirect(True)
        except tk.TclError:
            pass
        for option, value in (("-topmost", True), ("-alpha", ALPHA)):
            try:
                self.attributes(option, value)
            except tk.TclError:
                pass

        box = tk.Frame(self, background=BG, padx=px(12), pady=px(8))
        box.pack(fill="both", expand=True, padx=1, pady=1)
        self.box = box
        inner = px(WIDTH) - 2 * px(12) - 2
        tk.Frame(box, background=BG, width=inner, height=1).pack()  # tient la largeur
        self.gun_label = tk.Label(box, text="", background=BG, foreground=MUTED,
                                  font=theme.font("small"), anchor="w", justify="left",
                                  wraplength=inner)
        self.gun_label.pack(fill="x")
        line = tk.Frame(box, background=BG)
        line.pack(fill="x")
        self.distance_label = tk.Label(line, text="", background=BG, foreground=FG,
                                       font=theme.font("big"), anchor="w")
        self.distance_label.pack(side="left", anchor="s", pady=(0, px(6)))
        self.unit_label = tk.Label(line, text="millièmes", background=BG, foreground=MUTED,
                                   font=theme.font("small"))
        self.unit_label.pack(side="right", anchor="s", pady=(0, px(8)))
        self.mil_label = tk.Label(line, text="", background=BG, foreground=NUMBER,
                                  font=theme.font("title"), anchor="e")
        self.mil_label.pack(side="right", anchor="s", padx=(px(14), px(6)))
        self.message_label = tk.Label(box, text="", background=BG, foreground=BAD,
                                      font=theme.font("small"), anchor="w", justify="left",
                                      wraplength=inner)
        # saisie rapide (cachée d'habitude)
        self.entry_row = tk.Frame(box, background=BG)
        tk.Label(self.entry_row, text="Distance :", background=BG, foreground=FG,
                 font=theme.font("body")).pack(side="left")
        self.entry_var = tk.StringVar(master=self, value="")
        self.entry = tk.Entry(self.entry_row, textvariable=self.entry_var, width=8,
                              font=theme.font("big"), background="#23282d", foreground=FG,
                              insertbackground=FG, relief="flat", highlightthickness=1,
                              highlightbackground=EDGE, highlightcolor=NUMBER, takefocus=0)
        self.entry.pack(side="left", padx=px(8))
        tk.Label(self.entry_row, text="m", background=BG, foreground=MUTED,
                 font=theme.font("body")).pack(side="left")
        self.hint_label = tk.Label(box, text=HINT_IDLE, background=BG, foreground=MUTED,
                                   font=theme.font("small"), anchor="w", justify="left",
                                   wraplength=inner)
        self.hint_label.pack(fill="x")

        self.entry.bind("<Return>", lambda _e: self.submit_quick())
        self.entry.bind("<KP_Enter>", lambda _e: self.submit_quick())
        self.entry.bind("<Escape>", lambda _e: self.end_quick())
        self.entry.bind("<FocusOut>", self._focus_out)
        for widget in (self, box, line, self.gun_label, self.distance_label, self.unit_label,
                       self.mil_label, self.message_label, self.hint_label):
            widget.bind("<ButtonPress-1>", self._press, add="+")
            widget.bind("<B1-Motion>", self._move, add="+")
            widget.bind("<ButtonRelease-1>", self._release, add="+")
            try:
                widget.configure(cursor="fleur")
            except tk.TclError:
                pass

    # ------------------------------------------------------------ afficher, cacher
    def show(self, pos: Any = None) -> None:
        """Affiche la mini-fenêtre à ``pos`` = (x, y), ramenée dans l'écran ; None : en haut à droite."""
        self.update_idletasks()
        x, y = self._clamp(pos)
        self.geometry(f"+{x}+{y}")
        self.deiconify()
        self.shown = True
        self._parked = False
        self._raise()
        never_activate(self)
        self._keep_on_top()

    def _raise(self) -> None:
        try:
            self.attributes("-topmost", True)
            self.lift()
        except tk.TclError:
            pass

    def _keep_on_top(self) -> None:
        """Tant qu'elle est affichée, la mini-fenêtre se remet devant de temps en temps."""
        if self._top_job is not None:
            try:
                self.after_cancel(self._top_job)
            except tk.TclError:
                pass
            self._top_job = None
        if not self.shown:
            return
        if not self._parked and self._drag is None:
            self._raise()
        self._top_job = self.after(KEEP_ON_TOP_MS, self._keep_on_top)

    def hide(self) -> None:
        if self.quick:
            self.end_quick()
        self.shown = False
        self._parked = False
        self._keep_on_top()  # arrête la minuterie
        try:
            self.withdraw()
        except tk.TclError:
            pass

    def park(self) -> None:
        """Cache la mini-fenêtre un instant (pour ne pas être sur la capture d'écran)."""
        if self.shown and not self._parked:
            if self.quick:
                self.end_quick()
            self._drag = None  # un glisser coupé par la photo ne doit pas rester « en cours »
            self._parked = True
            self.withdraw()

    def unpark(self) -> None:
        if self._parked:
            self._parked = False
            if self.shown:
                self.deiconify()
                self._raise()
                never_activate(self)

    def close(self) -> None:
        self.shown = False
        self.quick = False
        self._top_job = self._quick_job = None
        widgets.cancel_timers(self)  # aucune minuterie ne doit sonner après la fenêtre
        try:
            self.destroy()
        except tk.TclError:
            pass

    def position(self) -> tuple[int, int]:
        return self.winfo_x(), self.winfo_y()

    def _clamp(self, pos: Any) -> tuple[int, int]:
        width = max(self.winfo_reqwidth(), 1)
        height = max(self.winfo_reqheight(), 1)
        screen_w, screen_h = self.winfo_screenwidth(), self.winfo_screenheight()
        try:
            fx, fy = float(pos[0]), float(pos[1])
            if not (math.isfinite(fx) and math.isfinite(fy)):
                raise ValueError("place illisible")
            x, y = int(fx), int(fy)
        except (TypeError, ValueError, IndexError, KeyError, OverflowError):
            x, y = screen_w - width - px(MARGIN), px(MARGIN) * 3
        # (un second écran à gauche a des coordonnées négatives : on garde seulement un coin visible)
        left = min(0, self.winfo_vrootx())
        top = min(0, self.winfo_vrooty())
        right = max(screen_w, left + self.winfo_vrootwidth())
        bottom = max(screen_h, top + self.winfo_vrootheight())
        x = max(left, min(x, right - width))
        y = max(top, min(y, bottom - height))
        return x, y

    # ------------------------------------------------------------ contenu
    def set_content(self, gun: str, distance: str, mil: str, message: str = "",
                    kind: str = "ok") -> None:
        """``kind`` : ok | warn (nombre peu sûr) | error (tir impossible, ``mil`` vide)."""
        self.gun_label.configure(text=gun)
        self.distance_label.configure(text=distance)
        self.mil_label.configure(text=mil if mil else "—",
                                 foreground={"ok": NUMBER, "warn": WARN}.get(kind, BAD))
        self.unit_label.configure(text="millièmes" if mil else "")
        self._last_message = (message, kind)
        if not self.quick:
            self._show_message(message, kind)
        self._keep_inside()

    def _keep_inside(self) -> None:
        """Le contenu a changé de taille : la fenêtre reste entière dans l'écran."""
        if not self.shown or self._parked or self._drag is not None:
            return
        self.update_idletasks()
        x, y = self._clamp((self.winfo_x(), self.winfo_y()))
        if (x, y) != (self.winfo_x(), self.winfo_y()):
            self.geometry(f"+{x}+{y}")

    def _show_message(self, message: str, kind: str = "error") -> None:
        if message:
            self.message_label.configure(text=message, foreground=WARN if kind == "warn" else BAD)
            self.message_label.pack(fill="x", before=self.hint_label)
        else:
            self.message_label.pack_forget()

    # ------------------------------------------------------------ déplacement à la souris
    def _press(self, event: tk.Event) -> None:
        self._drag = (event.x_root - self.winfo_x(), event.y_root - self.winfo_y())

    def _move(self, event: tk.Event) -> None:
        if self._drag is not None:
            self.geometry(f"+{event.x_root - self._drag[0]}+{event.y_root - self._drag[1]}")

    def _release(self, _event: tk.Event) -> None:
        if self._drag is None:
            return
        self._drag = None
        self.update_idletasks()
        if self.on_moved is not None:
            self.on_moved(self.winfo_x(), self.winfo_y())

    def move_to(self, x: int, y: int) -> None:
        """Déplace la mini-fenêtre (comme à la souris) et prévient ``on_moved``."""
        x, y = self._clamp((x, y))
        self.geometry(f"+{x}+{y}")
        self.update_idletasks()
        if self.on_moved is not None:
            self.on_moved(x, y)

    # ------------------------------------------------------------ saisie rapide
    def begin_quick(self) -> None:
        """Prend le clavier le temps de taper une distance."""
        if self.quick or not self.shown or self._parked:
            return
        self.quick = True
        self._previous = foreground_window()
        self.entry_var.set("")
        self._show_message("")
        self.entry_row.pack(fill="x", pady=(px(4), px(2)), before=self.hint_label)
        self.hint_label.configure(text=HINT_QUICK, foreground=FG)
        self._keep_inside()
        give_keyboard(window_handle(self))
        try:
            self.entry.focus_force()
        except tk.TclError:
            pass
        self._quick_job = self.after(QUICK_TIMEOUT_MS, self._quick_timeout)

    def _quick_timeout(self) -> None:
        self._quick_job = None
        self.end_quick()

    def submit_quick(self) -> None:
        """Entrée : lit la distance tapée. Illisible : on le dit et on laisse retaper."""
        if not self.quick:
            return
        try:
            metres = artillery.parse_distance(self.entry_var.get())
        except ValueError as exc:
            self._show_message(str(exc))
            self.entry.selection_range(0, "end")
            return
        self.end_quick()
        if self.on_distance is not None:
            self.on_distance(metres)

    def end_quick(self) -> None:
        """Ferme la saisie rapide et rend le clavier à la fenêtre d'avant."""
        if not self.quick:
            return
        self.quick = False
        if self._quick_job is not None:
            try:
                self.after_cancel(self._quick_job)
            except tk.TclError:
                pass
            self._quick_job = None
        self.entry_row.pack_forget()
        self.hint_label.configure(text=HINT_IDLE, foreground=MUTED)
        self._show_message(*self._last_message)
        previous, self._previous = self._previous, None
        if not give_keyboard(previous):
            try:  # ailleurs que sous Windows : on lâche simplement le clavier
                self.master.focus_set()
            except tk.TclError:
                pass
        if self.on_quick_end is not None:
            self.on_quick_end()

    def _focus_out(self, _event: tk.Event) -> None:
        # le joueur a cliqué ailleurs : la saisie est abandonnée, sans reprendre le clavier
        if self.quick:
            self._previous = None
            self.end_quick()


__all__ = ["Overlay", "never_activate", "foreground_window", "give_keyboard", "window_handle"]
