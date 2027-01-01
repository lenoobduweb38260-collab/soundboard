"""Fenêtre « Mesurer sur la carte » (artillerie de Hell Let Loose).

On affiche en plein écran une photo de l'écran (le joueur a sa carte ouverte dans le jeu) et il
clique dessus : d'abord un trait sur une ligne de la grille, sur une ou plusieurs cases (une case
= 200 m), pour l'échelle, puis sa pièce, puis la cible. La distance et les millièmes s'affichent
à côté du curseur. La place de la pièce n'est reprise que si elle a été posée il y a peu, pour la
même pièce (``GUN_MEMORY_S``) : sur une autre carte, elle est ailleurs.

L'appli ne lit rien toute seule sur l'image et n'envoie ni touche ni clic.

    image, monitor = grab_screen(1)                 # hors du fil principal
    MapMeasure(app, image, monitor, gun_key="fixe_us", on_result=lambda metres: ...)

Réglages gardés dans la config :
- ``arty_scale`` = {"screen": [largeur, hauteur], "m_per_px": mètres par pixel, "squares": cases du trait} ;
- ``arty_map_gun`` = {"screen": [largeur, hauteur], "pos": [x, y], "t": heure de la pose (secondes),
  "gun": clé de la pièce} (la pièce sur la carte).
"""

from __future__ import annotations

import math
import time
import tkinter as tk
from tkinter import ttk
from typing import Any, Callable

from wt_soundboard import artillery
from wt_soundboard.ui import flags, overlay, theme, widgets
from wt_soundboard.ui.theme import px

MIN_SCALE_PX = 20  # moins que ça par case : le trait ne peut pas suivre une case
MAX_SQUARES = 10  # la carte fait 10 cases de côté
GUN_MEMORY_S = 10 * 60  # la place de la pièce n'est reprise que si elle a été posée il y a moins que ça
GRAB_RADIUS = 16  # à moins de ça du rond de la pièce, on l'attrape pour la déplacer
CORNERS = (("nw", 0.0, 0.0), ("ne", 1.0, 0.0), ("se", 1.0, 1.0), ("sw", 0.0, 1.0))

# couleurs fixes : elles doivent se voir sur n'importe quelle carte
LINE = "#ffd166"
GUN = "#57c8ff"
TARGET = "#ff6b61"
SHADOW = "#000000"
LABEL_BG = "#101214"
LABEL_FG = "#ffffff"

STEP_SCALE = ("Étape 1 sur 3 : l'échelle",
              "Maintiens le clic et tire un trait bien droit sur une ligne de la grille, d'un "
              "coin de case à un autre. Relâche au bout. Plus ton trait est long, plus c'est "
              "juste : prends plusieurs cases si tu peux, et dis combien juste en dessous.")
SQUARES_LABEL = "Ton trait couvre combien de cases ?"
# (après le trait : le nombre retenu, gardé de la dernière fois, peut ne plus être le bon)
SQUARES_KEPT = ("Ton trait = {cases} ({metres}). Si ce n'est pas ça, change le nombre juste "
                "au-dessus.")
STEP_GUN = ("Étape 2 sur 3 : ta pièce",
            "Clique à l'endroit où se trouve ta pièce (le rond bleu se pose là).")
STEP_TARGET = ("Étape 3 sur 3 : la cible",
               "Clique sur la cible ou sur le ping. Tu peux recliquer autant que tu veux. "
               "Pour déplacer ta pièce, tire le rond bleu.")
STEP_TARGET_KEPT = ("Étape 3 sur 3 : la cible",
                    "Ta pièce est-elle toujours sous le rond bleu ? Si elle a bougé, tire le rond "
                    "bleu dessus. Puis clique sur la cible ou sur le ping.")
TOO_SHORT = "Trait trop court : recommence en suivant tout un côté de case."
TOO_SHORT_SQUARES = ("Trait trop court pour {n} cases : recommence, ou dis moins de cases.")
HONEST = ("L'appli ne lit pas le ping toute seule : tu cliques dessus. Si tu zoomes ou "
          "déplaces ta carte dans le jeu, refais l'échelle et replace ta pièce.")
CAPTURE_FAILED = ("Impossible de prendre une photo de ton écran. Réessaie ; si ça continue, "
                  "donne la distance à la main ou avec les cases.")
BLANK_PHOTO = ("La photo de ton écran est vide : ta carte ne s'y voit pas. Mets le jeu en "
               "« fenêtré sans bordure », puis réessaie.")
BLANK_SPREAD = 8  # moins d'écart que ça entre le point le plus clair et le plus sombre : photo vide


def grab_screen(monitor_index: int = 1) -> tuple[Any, tuple[int, int, int, int]]:
    """Photo d'un écran : (image BGR, (gauche, haut, largeur, hauteur) de l'écran tel que les
    fenêtres de l'appli le voient). À lancer hors du fil principal.

    La photo est en vraie taille (``full_resolution``). Sur un écran à une autre échelle que la
    session Windows (2e écran, échelle changée sans se déconnecter), elle est alors plus grande
    (ou plus petite) que l'écran vu par l'appli : ``MapMeasure`` l'affiche à la taille de
    l'écran et remet les clics à l'échelle de la photo. Partout ailleurs, les deux sont égales.
    """
    from wt_soundboard import screen  # import paresseux (mss)

    grabber = screen.ScreenGrabber(monitor_index, full_resolution=True)
    try:
        image = grabber.grab()
        monitor = grabber.monitor
        used = int(getattr(grabber, "used_index", monitor_index))
        full = bool(getattr(grabber, "full_resolution", False))
    finally:
        grabber.close()
    box = (int(monitor.get("left", 0)), int(monitor.get("top", 0)),
           int(image.shape[1]), int(image.shape[0]))
    if full:  # (Windows a donné les vraies tailles : où est cet écran pour les fenêtres ?)
        box = _view_box(screen, used) or box
    return image, box


def _view_box(screen: Any, monitor_index: int) -> tuple[int, int, int, int] | None:
    """(gauche, haut, largeur, hauteur) de l'écran comme Tk le voit, ou None en cas de panne."""
    try:
        view = screen.ScreenGrabber(monitor_index)
    except Exception:  # noqa: BLE001 - on garde alors la boîte de la photo
        return None
    try:
        monitor = view.monitor
        box = (int(monitor.get("left", 0)), int(monitor.get("top", 0)),
               int(monitor["width"]), int(monitor["height"]))
    except Exception:  # noqa: BLE001
        return None
    finally:
        try:
            view.close()
        except Exception:  # noqa: BLE001
            pass
    return box if box[2] > 0 and box[3] > 0 else None


def photo_size(image: Any) -> tuple[int, int] | None:
    """(largeur, hauteur) d'une photo d'écran utilisable, sinon None."""
    try:
        import numpy as np

        array = np.asarray(image)
    except Exception:  # noqa: BLE001
        return None
    if array.dtype != np.uint8 or array.ndim != 3 or array.shape[2] not in (3, 4) or array.size == 0:
        return None
    return int(array.shape[1]), int(array.shape[0])


def _resized(array: Any, width: int, height: int) -> Any:
    """Photo (BGR ou BGRA) mise à ``width`` × ``height`` pour l'affichage (Pillow, rapide)."""
    import numpy as np
    from PIL import Image  # chargé seulement dans ce cas (écran à une autre échelle)

    rgb = np.ascontiguousarray(array[:, :, :3])
    return np.asarray(Image.fromarray(rgb).resize((width, height), Image.Resampling.BILINEAR))


Box = tuple[int, int, int, int]  # (gauche, haut, largeur, hauteur) d'un écran


class BlankPhoto(Exception):
    """La photo est d'une seule couleur (toute noire, en général)."""


def is_blank(image: Any) -> bool:
    """Photo d'une seule couleur : un jeu en plein écran peut donner une photo toute noire.

    Image inattendue : False (``prepare`` et ``MapMeasure`` s'en occupent). Un point sur 4 suffit.
    """
    try:
        import numpy as np

        array = np.asarray(image)
        if array.dtype != np.uint8 or array.ndim != 3 or array.shape[2] not in (3, 4) \
                or array.size == 0:
            return False
        sample = array[::4, ::4, :3]  # (sans la transparence)
        return int(sample.max()) - int(sample.min()) < BLANK_SPREAD
    except Exception:  # noqa: BLE001 - dans le doute, on montre la photo
        return False


def checked(shot: tuple[Any, Box]) -> tuple[Any, Box]:
    """La photo telle quelle, ou ``BlankPhoto`` si elle est vide (on n'ouvre pas la mesure)."""
    if is_blank(shot[0]):
        raise BlankPhoto("photo de l'écran d'une seule couleur")
    return shot


def prepare(shot: tuple[Any, Box]) -> tuple[Any, Box, bytes | None]:
    """Met la photo en forme pour l'écran, hors du fil principal : (image, écran, octets PPM).

    Le fil principal n'a plus qu'à créer l'image Tk (environ 60 ms de gagnés sur un écran 4K).
    Image inattendue : octets à None (``MapMeasure`` se rabat alors sur ``flags.to_photo``).
    """
    image, box = shot
    try:
        import numpy as np

        array = np.asarray(image)
        if array.dtype != np.uint8 or array.ndim != 3 or array.shape[2] not in (3, 4):
            return image, box, None
        height, width = array.shape[:2]
        view_w, view_h = int(box[2]), int(box[3])
        if (view_w, view_h) != (width, height) and view_w > 0 and view_h > 0:
            # écran à une autre échelle : la photo s'affiche à la taille de l'écran vu par l'appli
            array = _resized(array, view_w, view_h)
            width, height = view_w, view_h
        rgb = np.ascontiguousarray(array[:, :, 2::-1])  # BGR(A) -> RGB
        return image, box, b"P6 %d %d 255\n" % (width, height) + rgb.tobytes()
    except Exception:  # noqa: BLE001 - on laissera flags.to_photo essayer
        return image, box, None


def format_metres(metres: float) -> str:
    """« 1 250 m » (espace insécable entre les milliers)."""
    return f"{int(round(metres)):,}".replace(",", "\u202f") + "\u00a0m"


def valid_scale(value: Any, size: tuple[int, int]) -> float | None:
    """Mètres par pixel mémorisés pour cette taille d'écran, ou None s'il faut refaire l'échelle."""
    try:
        if [int(v) for v in value["screen"]] != [int(size[0]), int(size[1])]:
            return None
        scale = float(value["m_per_px"])
    except (TypeError, KeyError, ValueError, IndexError, OverflowError):
        return None
    return scale if math.isfinite(scale) and 0.0 < scale < 1000.0 else None


def saved_squares(value: Any) -> int:
    """Nombre de cases du dernier trait d'échelle (1 par défaut)."""
    try:
        squares = value["squares"]
        if isinstance(squares, bool) or not isinstance(squares, (int, float)):
            return 1
        squares = int(squares)
    except (TypeError, KeyError, ValueError, IndexError, OverflowError):
        return 1
    return squares if 1 <= squares <= MAX_SQUARES else 1


def squares_text(squares: int) -> str:
    """« 1 case », « 3 cases »."""
    return f"{squares}\u00a0case" + ("s" if squares > 1 else "")


def recent_gun_pos(value: Any, size: tuple[int, int], gun_key: str,
                   now: float | None = None) -> tuple[float, float] | None:
    """Place de la pièce à reprendre : même écran, même pièce, posée il y a moins de
    ``GUN_MEMORY_S`` secondes. Sinon None : sur une nouvelle carte, la pièce est ailleurs."""
    pos = valid_gun_pos(value, size)
    if pos is None:
        return None
    try:
        placed = float(value["t"])
        same_gun = value.get("gun") == gun_key
    except (TypeError, KeyError, ValueError, OverflowError, AttributeError):
        return None
    age = (time.time() if now is None else now) - placed
    if not same_gun or not math.isfinite(age) or not 0 <= age <= GUN_MEMORY_S:
        return None
    return pos


def valid_gun_pos(value: Any, size: tuple[int, int]) -> tuple[float, float] | None:
    """Place de la pièce mémorisée pour cette taille d'écran, ou None (sans regarder son âge)."""
    try:
        if [int(v) for v in value["screen"]] != [int(size[0]), int(size[1])]:
            return None
        x, y = float(value["pos"][0]), float(value["pos"][1])
    except (TypeError, KeyError, ValueError, IndexError, OverflowError):
        return None
    if not (math.isfinite(x) and math.isfinite(y) and 0 <= x <= size[0] and 0 <= y <= size[1]):
        return None
    return x, y


class MapMeasure(tk.Toplevel):
    """La photo de l'écran en plein écran, avec les trois étapes. Échap ferme."""

    current: "MapMeasure | None" = None

    def __init__(self, app: Any, image: Any, monitor: tuple[int, int, int, int], *,
                 ppm: bytes | None = None, gun_key: str = "fixe_us", tilt_mil: float = 0.0,
                 height_diff_m: float = 0.0, force_scale: bool = False,
                 on_result: Callable[[float], None] | None = None,
                 on_closed: Callable[[], None] | None = None):
        super().__init__(app)
        self.withdraw()
        self._photo: tk.PhotoImage | None = None
        self._old_grab: tk.Misc | None = None
        self._previous: int | None = None
        self.closed = False
        try:
            self._build_window(app, image, monitor, ppm, gun_key, tilt_mil, height_diff_m,
                               force_scale, on_result, on_closed)
        except BaseException:
            # (fenêtre à moitié construite : rien ne doit rester caché dans l'appli)
            self.closed = True
            self._forget_photo()
            try:
                self.destroy()
            except tk.TclError:
                pass
            raise

    def _build_window(self, app: Any, image: Any, monitor: tuple[int, int, int, int],
                      ppm: bytes | None, gun_key: str, tilt_mil: float, height_diff_m: float,
                      force_scale: bool, on_result: Callable[[float], None] | None,
                      on_closed: Callable[[], None] | None) -> None:
        self.app = app
        self.gun_key = gun_key
        self.tilt_mil = tilt_mil
        self.height_diff_m = height_diff_m
        self.on_result = on_result
        self.on_closed = on_closed
        left, top, width, height = monitor
        # ``view`` : l'écran tel que la fenêtre le voit ; ``size`` : la photo (vraie taille). Ils
        # diffèrent sur un écran à une autre échelle que la session (``grab_screen``) : la photo
        # s'affiche à la taille de l'écran et les clics sont remis à l'échelle de la photo, où
        # se font tous les calculs (l'échelle gardée reste juste si l'échelle de Windows change).
        self.view = (int(width), int(height))
        self.size = photo_size(image) or self.view
        self.ratio = (self.size[0] / self.view[0], self.size[1] / self.view[1]) \
            if self.view[0] > 0 and self.view[1] > 0 else (1.0, 1.0)
        self.title("Mesurer sur la carte")
        self.configure(background="#000000")
        try:
            self.overrideredirect(True)
            self.attributes("-topmost", True)
        except tk.TclError:
            pass
        self.geometry(f"{width}x{height}+{left}+{top}")

        self._photo = None
        if ppm is not None:  # préparée dans le fil de travail (``prepare``)
            try:
                self._photo = tk.PhotoImage(master=self, data=ppm, format="ppm")
            except tk.TclError:
                self._photo = None
        if self._photo is None:
            shown = image
            if self.size != self.view and photo_size(image) is not None:
                import numpy as np

                shown = _resized(np.asarray(image), *self.view)
            self._photo = flags.to_photo(shown, self)  # à garder : sinon l'image disparaît
        self.canvas = tk.Canvas(self, width=width, height=height, highlightthickness=0,
                                background="#000000", cursor="crosshair")
        self.canvas.pack(fill="both", expand=True)
        self.canvas.create_image(0, 0, image=self._photo, anchor="nw")

        cfg = app.cfg
        self.m_per_px: float | None = None if force_scale else valid_scale(
            cfg.get("arty_scale"), self.size)
        self.gun_pos: tuple[float, float] | None = recent_gun_pos(cfg.get("arty_map_gun"),
                                                                  self.size, gun_key)
        self.gun_kept = self.gun_pos is not None  # reprise d'une mesure d'il y a peu : à vérifier
        self.squares = saved_squares(cfg.get("arty_scale"))
        self._scale_length: float | None = None  # trait d'échelle tiré dans cette fenêtre (pixels)
        self.target: tuple[float, float] | None = None
        self.distance: float | None = None  # dernière distance validée par un clic
        self.mode = "scale"
        self._start: tuple[float, float] | None = None  # début du trait d'échelle
        self._end: tuple[float, float] | None = None
        self._dragging_gun = False
        self._cursor: tuple[float, float] | None = None
        self._corner = 0

        self._build_panel()
        # (les clics arrivent en points de la fenêtre : ``to_photo`` les met en points de la photo)
        self.canvas.bind("<ButtonPress-1>", lambda e: self.press(*self.to_photo(e.x, e.y)))
        self.canvas.bind("<B1-Motion>", lambda e: self.drag(*self.to_photo(e.x, e.y)))
        self.canvas.bind("<ButtonRelease-1>", lambda e: self.release(*self.to_photo(e.x, e.y)))
        self.canvas.bind("<Motion>", lambda e: self.hover(*self.to_photo(e.x, e.y)))
        self.bind("<Escape>", lambda _e: self.close())
        self.protocol("WM_DELETE_WINDOW", self.close)

        self.set_mode("scale" if self.m_per_px is None else
                      "gun" if self.gun_pos is None else "target")
        MapMeasure.current = self
        # (Windows : on retient la fenêtre qui avait le clavier, le jeu, pour le lui rendre)
        self._previous = overlay.foreground_window()
        self.deiconify()
        try:
            self.lift()
            overlay.give_keyboard(overlay.window_handle(self))  # pour qu'Échap arrive ici
            self.focus_force()
        except tk.TclError:
            pass
        # une fenêtre bloquante de l'appli (éditeur, question…) garderait la souris pour elle :
        # on la prend le temps de la mesure, et on la lui rend à la fermeture
        try:
            self._old_grab = self.grab_current()
            if self._old_grab is not None and self._old_grab is not self:
                self.grab_set()
            else:
                self._old_grab = None
        except tk.TclError:
            self._old_grab = None

    # ------------------------------------------------------------ le panneau d'explication
    def _build_panel(self) -> None:
        colors = theme.colors
        self.panel = tk.Frame(self, background=colors["border"], padx=1, pady=1)
        inner = ttk.Frame(self.panel, padding=(px(16), px(12), px(16), px(12)))
        inner.pack(fill="both", expand=True)
        head = ttk.Frame(inner)
        head.pack(fill="x")
        self.step_label = ttk.Label(head, text="", style="Subtitle.TLabel")
        self.step_label.pack(side="left")
        self.close_button = ttk.Button(head, text="Fermer (Échap)", style="Small.TButton",
                                       command=self.close)
        self.close_button.pack(side="right", padx=(px(12), 0))
        width = px(430)
        self.help_label = ttk.Label(inner, text="", wraplength=width, justify="left")
        self.help_label.pack(fill="x", pady=(px(6), 0))
        self.squares_row = ttk.Frame(inner)
        ttk.Label(self.squares_row, text=SQUARES_LABEL).pack(side="left")
        self.squares_var = tk.StringVar(master=self, value=str(self.squares))
        self.squares_box = ttk.Spinbox(self.squares_row, from_=1, to=MAX_SQUARES, increment=1,
                                       width=3, state="readonly", textvariable=self.squares_var,
                                       command=self._squares_changed)
        self.squares_box.pack(side="left", padx=(px(8), 0))
        self.squares_row.pack(fill="x", pady=(px(6), 0))
        self.squares_note = ttk.Label(inner, text="", style="Strong.TLabel", wraplength=width,
                                      justify="left")
        self.result_label = ttk.Label(inner, text="", style="Title.TLabel")
        self.result_detail = ttk.Label(inner, text="", wraplength=width, justify="left")
        self.error_label = ttk.Label(inner, text="", style="Error.TLabel", wraplength=width,
                                     justify="left")
        buttons = ttk.Frame(inner)
        buttons.pack(fill="x", pady=(px(10), 0))
        self.buttons = buttons
        self.scale_button = ttk.Button(buttons, text="Refaire l'échelle", style="Small.TButton",
                                       command=self.redo_scale)
        self.scale_button.pack(side="left")
        self.gun_button = ttk.Button(buttons, text="Replacer ma pièce", style="Small.TButton",
                                     command=self.move_gun)
        self.gun_button.pack(side="left", padx=px(8))
        self.corner_button = ttk.Button(buttons, text="Déplacer ce cadre",
                                        style="Small.TButton", command=self.next_corner)
        self.corner_button.pack(side="left")
        self.scale_label = ttk.Label(inner, text="", style="Small.TLabel", wraplength=width,
                                     justify="left")
        self.scale_label.pack(fill="x", pady=(px(8), 0))
        ttk.Label(inner, text=widgets.fr(HONEST), style="Small.TLabel", wraplength=width,
                  justify="left").pack(fill="x", pady=(px(2), 0))
        self._place_panel()

    def _place_panel(self) -> None:
        anchor, relx, rely = CORNERS[self._corner]
        gap = px(18)
        self.panel.place(relx=relx, rely=rely, anchor=anchor,
                         x=gap if relx == 0 else -gap, y=gap if rely == 0 else -gap)

    def next_corner(self) -> None:
        """Le cadre d'explication cache la carte : on l'envoie dans le coin suivant."""
        self._corner = (self._corner + 1) % len(CORNERS)
        self._place_panel()

    # ------------------------------------------------------------ étapes
    def set_mode(self, mode: str) -> None:
        self.mode = mode
        title, text = {"scale": STEP_SCALE, "gun": STEP_GUN}.get(
            mode, STEP_TARGET_KEPT if self.gun_kept else STEP_TARGET)
        self.step_label.configure(text=title)
        self.help_label.configure(text=widgets.fr(text))
        self._set_error("")
        # (le nombre de cases : avant le trait, et après pour le corriger tant que la fenêtre est là)
        if mode == "scale" or self._scale_length is not None:
            if not self.squares_row.winfo_manager():
                self.squares_row.pack(fill="x", pady=(px(6), 0), after=self.help_label)
        elif self.squares_row.winfo_manager():
            self.squares_row.pack_forget()
        if mode != "scale" and self._scale_length is not None:
            self.squares_note.configure(text=widgets.fr(SQUARES_KEPT.format(
                cases=squares_text(self.squares),
                metres=format_metres(self.squares * artillery.GRID_SQUARE_M))))
            self.squares_note.pack(fill="x", pady=(px(4), 0), after=self.squares_row)
        else:
            self.squares_note.pack_forget()
        self.gun_button.state(["!disabled"] if mode == "target" else ["disabled"])
        self.scale_button.state(["disabled"] if mode == "scale" else ["!disabled"])
        if self.m_per_px:
            side = artillery.GRID_SQUARE_M / self.m_per_px
            self.scale_label.configure(text=widgets.fr(
                f"Échelle : une case = {side:.0f} pixels sur ton écran."))
        else:
            self.scale_label.configure(text="Échelle : pas encore réglée.")
        self._draw()

    def _squares_changed(self) -> None:
        """Nombre de cases du trait changé : l'échelle (et la mesure en cours) suit."""
        try:
            squares = int(self.squares_var.get())
        except (TypeError, ValueError):
            squares = self.squares
        squares = min(max(squares, 1), MAX_SQUARES)
        if self._scale_length is not None and self.mode != "scale":
            if self._scale_length / squares < MIN_SCALE_PX:
                self.squares_var.set(str(self.squares))
                self._set_error(TOO_SHORT_SQUARES.format(n=squares))
                return
            self.squares = squares
            self._save_scale(self._scale_length)
            self.set_mode(self.mode)
            if self.target is not None:
                self._set_target(self.target)
            return
        self.squares = squares
        self._draw()

    def _save_scale(self, length: float) -> None:
        self.m_per_px = artillery.scale_from_square(length / self.squares)
        self.app.cfg["arty_scale"] = {"screen": [self.size[0], self.size[1]],
                                      "m_per_px": self.m_per_px, "squares": self.squares}
        self.app.schedule_save()

    def redo_scale(self) -> None:
        self._start = self._end = None
        self.target = None
        self._show_result(None)
        self.set_mode("scale")

    def move_gun(self) -> None:
        self.target = None
        self._show_result(None)
        self.set_mode("gun")

    def _set_error(self, text: str) -> None:
        if text:
            self.error_label.configure(text=widgets.fr(text))
            self.error_label.pack(fill="x", pady=(px(6), 0), before=self.buttons)
        else:
            self.error_label.pack_forget()

    # ------------------------------------------------------------ souris
    def to_photo(self, x: float, y: float) -> tuple[float, float]:
        """Point de la fenêtre -> point de la photo (les mêmes, sauf écran à une autre échelle)."""
        return float(x) * self.ratio[0], float(y) * self.ratio[1]

    def to_view(self, pos: tuple[float, float]) -> tuple[float, float]:
        """Point de la photo -> point de la fenêtre (pour dessiner)."""
        return pos[0] / self.ratio[0], pos[1] / self.ratio[1]

    def _inside(self, x: float, y: float) -> tuple[float, float]:
        return (min(max(float(x), 0.0), float(self.size[0])),
                min(max(float(y), 0.0), float(self.size[1])))

    @staticmethod
    def _straight(start: tuple[float, float], x: float, y: float) -> tuple[float, float]:
        """Un côté de case est horizontal ou vertical : le trait est redressé."""
        if abs(x - start[0]) >= abs(y - start[1]):
            return x, start[1]
        return start[0], y

    def press(self, x: float, y: float) -> None:
        x, y = self._inside(x, y)
        self._cursor = (x, y)
        if self.mode == "scale":
            self._start, self._end = (x, y), (x, y)
            self._set_error("")
        elif self.mode == "target" and self.gun_pos is not None and math.hypot(
                (x - self.gun_pos[0]) / self.ratio[0],
                (y - self.gun_pos[1]) / self.ratio[1]) <= px(GRAB_RADIUS):
            self._dragging_gun = True
        self._draw()

    def drag(self, x: float, y: float) -> None:
        x, y = self._inside(x, y)
        self._cursor = (x, y)
        if self.mode == "scale" and self._start is not None:
            self._end = self._straight(self._start, x, y)
        elif self._dragging_gun:
            self.gun_pos = (x, y)
            if self.target is not None:
                self._show_result(self._measure(self.target))
        self._draw()

    def release(self, x: float, y: float) -> None:
        x, y = self._inside(x, y)
        self._cursor = (x, y)
        try:
            if self.mode == "scale":
                self._finish_scale(x, y)
            elif self._dragging_gun:
                self._dragging_gun = False
                self._set_gun((x, y))
                if self.target is not None:
                    self._set_target(self.target)
            elif self.mode == "gun":
                self._set_gun((x, y))
                self.set_mode("target")
            elif self.mode == "target":
                self._set_target((x, y))
        except ValueError as exc:  # messages en français d'artillery
            self._set_error(str(exc))
        self._draw()

    def hover(self, x: float, y: float) -> None:
        self._cursor = self._inside(x, y)
        if self.mode == "target" and not self._dragging_gun:
            self._draw()

    def _finish_scale(self, x: float, y: float) -> None:
        if self._start is None:
            return
        end = self._straight(self._start, x, y)
        length = math.hypot(end[0] - self._start[0], end[1] - self._start[1])
        if length / self.squares < MIN_SCALE_PX:
            self._start = self._end = None
            self._set_error(TOO_SHORT if self.squares == 1 else
                            TOO_SHORT_SQUARES.format(n=self.squares))
            return
        self._end = end
        self._scale_length = length
        # nouvelle échelle = carte zoomée ou déplacée : l'ancienne place de la pièce ne vaut plus,
        # ni ici ni à la prochaine ouverture (oubliée aussi dans la config)
        self.app.cfg["arty_map_gun"] = None
        self._save_scale(length)
        self.gun_pos = None
        self.gun_kept = False
        self.target = None
        self._show_result(None)
        self.set_mode("gun")

    def _set_gun(self, pos: tuple[float, float]) -> None:
        self.gun_pos = pos
        if self.gun_kept:
            self.gun_kept = False
            if self.mode == "target":
                self.help_label.configure(text=widgets.fr(STEP_TARGET[1]))
        self.app.cfg["arty_map_gun"] = {"screen": [self.size[0], self.size[1]],
                                        "pos": [round(pos[0], 1), round(pos[1], 1)],
                                        "t": round(time.time(), 1), "gun": self.gun_key}
        self.app.schedule_save()

    def _measure(self, point: tuple[float, float]) -> float | None:
        if self.gun_pos is None or not self.m_per_px:
            return None
        return artillery.pixel_distance(self.gun_pos, point, self.m_per_px)

    def _set_target(self, pos: tuple[float, float]) -> None:
        self.target = pos
        metres = self._measure(pos)
        self._show_result(metres)
        if metres is not None:
            self.distance = metres
            if self.on_result is not None:
                self.on_result(metres)

    # ------------------------------------------------------------ résultat
    def describe(self, metres: float) -> tuple[str, str, bool]:
        """(texte court pour le curseur, phrase de détail, tir possible ?)."""
        sol = artillery.solve(self.gun_key, metres, tilt_mil=self.tilt_mil,
                              height_diff_m=self.height_diff_m, measured=True)
        if sol.in_range and sol.mil_rounded is not None:
            return (f"{format_metres(metres)}  →  {sol.mil_rounded} millièmes", sol.message, True)
        return (f"{format_metres(metres)}  :  tir impossible", sol.message, False)

    def _show_result(self, metres: float | None) -> None:
        if metres is None:
            self.result_label.pack_forget()
            self.result_detail.pack_forget()
            return
        short, detail, ok = self.describe(metres)
        self.result_label.configure(text=short, foreground=theme.colors["fg" if ok else "error"])
        self.result_label.pack(fill="x", pady=(px(8), 0), before=self.buttons)
        gun = artillery.GUNS.get(self.gun_key)
        lines = [detail] if detail else []
        if ok:
            lines.append((gun.label if gun else "") + ". C'est reporté dans l'appli.")
        self.result_detail.configure(text=widgets.fr(" ".join(lines)),
                                     foreground=theme.colors["fg" if ok and not detail else
                                                             "warn" if ok else "error"])
        self.result_detail.pack(fill="x", before=self.buttons)

    # ------------------------------------------------------------ dessin
    def _line(self, a: tuple[float, float], b: tuple[float, float], color: str,
              dash: tuple[int, ...] | None = None) -> None:
        a, b = self.to_view(a), self.to_view(b)
        self.canvas.create_line(*a, *b, fill=SHADOW, width=5, tags="draw")
        self.canvas.create_line(*a, *b, fill=color, width=2, tags="draw", dash=dash)

    def _dot(self, pos: tuple[float, float], color: str, radius: int = 7) -> None:
        x, y = self.to_view(pos)
        self.canvas.create_oval(x - radius - 2, y - radius - 2, x + radius + 2, y + radius + 2,
                                outline=SHADOW, width=3, tags="draw")
        self.canvas.create_oval(x - radius, y - radius, x + radius, y + radius,
                                outline=color, width=2, tags="draw")
        self.canvas.create_line(x - radius - 5, y, x + radius + 5, y, fill=color, tags="draw")
        self.canvas.create_line(x, y - radius - 5, x, y + radius + 5, fill=color, tags="draw")

    def _label(self, pos: tuple[float, float], text: str, color: str = LABEL_FG,
               away: tuple[float, float] | None = None) -> None:
        """Étiquette à côté d'un point, toujours dans l'écran, du côté opposé à ``away``."""
        pos = self.to_view(pos)
        away = self.to_view(away) if away is not None else None
        width, height = self.view
        font = theme.font("big")
        item = self.canvas.create_text(0, 0, text=text, fill=color, font=font, anchor="nw",
                                       tags="draw")
        x0, y0, x1, y1 = self.canvas.bbox(item)
        w, h = x1 - x0, y1 - y0
        pad, gap = px(6), px(18)
        # (du côté opposé à la pièce, pour ne pas cacher le trait ; sinon de l'autre côté)
        left = away is not None and away[0] > pos[0]
        above = away is not None and away[1] > pos[1]
        if left and pos[0] - gap - w - pad < 0:
            left = False
        elif not left and pos[0] + gap + w + 2 * pad > width:
            left = True
        if above and pos[1] - gap - h - pad < 0:
            above = False
        elif not above and pos[1] + gap + h + 2 * pad > height:
            above = True
        x = pos[0] - gap - w if left else pos[0] + gap
        y = pos[1] - gap - h if above else pos[1] + gap
        x = min(max(pad, x), max(pad, width - w - pad))
        y = min(max(pad, y), max(pad, height - h - pad))
        box = self.canvas.create_rectangle(x - pad, y - pad, x + w + pad, y + h + pad,
                                           fill=LABEL_BG, outline=color, tags="draw")
        self.canvas.coords(item, x, y)
        self.canvas.tag_raise(item, box)

    def _draw(self) -> None:
        canvas = self.canvas
        canvas.delete("draw")
        if self.mode == "scale":
            if self._start is not None and self._end is not None:
                self._line(self._start, self._end, LINE)
                length = math.hypot(self._end[0] - self._start[0], self._end[1] - self._start[1])
                if length >= 1:  # le nombre de cases d'abord, même pour une seule
                    metres = format_metres(self.squares * artillery.GRID_SQUARE_M)
                    self._label(self._end, f"{squares_text(self.squares)} = {metres}", LINE)
            return
        if self.gun_pos is not None:
            point = self.target
            fixed = True
            if self.mode == "target" and not self._dragging_gun and self._cursor is not None:
                # la ligne suit la souris ; la dernière cible cliquée reste marquée
                point, fixed = self._cursor, False
            if self.mode == "target" and self.target is not None:
                self._line(self.gun_pos, self.target, TARGET)
                self._dot(self.target, TARGET)
            if self.mode == "target" and point is not None and not fixed:
                self._line(self.gun_pos, point, LINE, dash=(6, 4))
            if self.mode == "target" and point is not None:
                metres = self._measure(point)
                if metres is not None:
                    short, _detail, ok = self.describe(metres)
                    self._label(point, short, LABEL_FG if ok else TARGET, away=self.gun_pos)
            self._dot(self.gun_pos, GUN, radius=9)
            if self.mode != "target" or (self.target is None and self._cursor is None):
                self._label(self.gun_pos, "Ta pièce", GUN)

    # ------------------------------------------------------------ fermeture
    def _forget_photo(self) -> None:
        """Libère tout de suite la photo plein écran (des dizaines de Mo) : sans ça elle attend
        le ramasse-miettes, qui ne passe pas tout seul quand l'appli est au repos."""
        photo, self._photo = self._photo, None
        canvas = getattr(self, "canvas", None)
        if canvas is not None:
            try:
                canvas.delete("all")
            except tk.TclError:
                pass
        if photo is not None:
            try:
                photo.tk.call("image", "delete", photo.name)
            except tk.TclError:
                pass

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        if MapMeasure.current is self:
            MapMeasure.current = None
        widgets.cancel_timers(self)
        try:
            self.grab_release()
        except tk.TclError:
            pass
        self._forget_photo()
        try:
            self.destroy()
        except tk.TclError:
            pass
        old, self._old_grab = self._old_grab, None
        if old is not None:  # la fenêtre bloquante d'avant reprend la main
            try:
                if old.winfo_exists():
                    old.grab_set()
            except tk.TclError:
                pass
        overlay.give_keyboard(self._previous)  # sans effet ailleurs que sous Windows
        if self.on_closed is not None:
            self.on_closed()


__all__ = ["MapMeasure", "grab_screen", "prepare", "checked", "is_blank", "BlankPhoto", "photo_size",
           "valid_scale", "valid_gun_pos", "recent_gun_pos", "saved_squares", "squares_text", "format_metres",
           "CAPTURE_FAILED", "BLANK_PHOTO"]
