"""Fenêtres de la « détection à l'écran » : choisir une zone sur une photo de l'écran pour en
faire un modèle d'image, et revoir l'image d'un modèle.

    from wt_soundboard.ui.dialogs import region
    region.open_region(app, image, (largeur, hauteur), on_saved=lambda modele: …)
    region.open_preview(app, modele)

Ouvertes par la page « Réglages » (onglet « Détection à l'écran »). Tout se passe dans le fil
principal : rien de long ici (une photo d'écran 4K se prépare en 0,2 s environ).
"""

from __future__ import annotations

import logging
import tkinter as tk
from tkinter import ttk
from typing import Any, Callable

import numpy as np

from wt_soundboard import screen
from wt_soundboard.config import new_template
from wt_soundboard.nations import NATIONS
from wt_soundboard.ui import flags, theme, widgets
from wt_soundboard.ui.theme import px
from wt_soundboard.ui.widgets import Dialog, WrapLabel

log = logging.getLogger(__name__)

# ce que fait un modèle : (clé rangée dans la config, phrase, exemple)
KINDS: list[tuple[str, str, str]] = [
    ("appear", "Lancer un son quand cette image apparaît",
     "Exemple : le signe de rechargement."),
    ("disappear", "Lancer un son quand cette image disparaît",
     "Exemple : le signe « prêt à tirer »."),
    ("nation", "Reconnaître ma nation",
     "Exemple : le drapeau de ta nation à l'écran. Pratique avec GeForce Now."),
    ("gate", "Savoir si je suis en bataille",
     "Exemple : la mini-carte ou le viseur, qu'on ne voit qu'en bataille."),
]
MIN_SIDE = 4  # plus petit côté accepté pour une zone, en points de l'écran
SIDE_WIDTH = 300  # largeur de la colonne de réglages
ZOOM_BOX = (170, 100)  # place de l'aperçu agrandi de la zone
MIN_PHOTO_H = 150  # la photo ne descend pas plus bas (points de l'écran)
TALL_SCREEN = 730  # en dessous, pas de grand titre dans la fenêtre
NOTES_WIDTH = 240  # largeur des phrases sous la photo
LONGEST_INFO = ("Impossible d'enregistrer l'image du modèle (le dossier de l'appli est "
                "peut-être protégé).")
SCREEN_MARGIN = 90  # place gardée pour la barre des tâches et la barre de titre
DEFAULT_THRESHOLD = 0.8
OUTLINE = "#ff2d2d"


def _threshold_text(value: float) -> str:
    return f"{float(value):.2f}".replace(".", ",")


def _as_image(image: Any) -> np.ndarray:
    """Vérifie que c'est une image en couleurs utilisable (sinon ValueError)."""
    array = np.asarray(image)
    if array.ndim == 2:
        array = np.dstack([array.astype(np.uint8)] * 3)
    if array.ndim != 3 or array.shape[2] < 3 or array.shape[0] < 2 or array.shape[1] < 2:
        raise ValueError("photo d'écran inutilisable")
    return np.ascontiguousarray(array[:, :, :3]).astype(np.uint8, copy=False)


def _shrink(image: np.ndarray, w: int, h: int) -> np.ndarray:
    """Photo réduite à ``w`` × ``h`` pour l'affichage (Pillow : rapide, même sur un écran 4K)."""
    from PIL import Image  # chargé seulement quand une de ces fenêtres s'ouvre

    return np.asarray(Image.fromarray(image).resize((w, h), Image.Resampling.BILINEAR))


def _fit(image: np.ndarray, max_w: int, max_h: int, *, grow: int = 1) -> np.ndarray:
    """Image ramenée dans ``max_w`` × ``max_h`` (agrandie au plus ``grow`` fois, sans flou)."""
    h, w = image.shape[:2]
    factor = min(max_w / w, max_h / h)
    if factor >= 1:
        zoom = max(1, min(grow, int(factor)))
        if zoom == 1:
            return image
        return np.repeat(np.repeat(image, zoom, axis=0), zoom, axis=1)  # chaque pixel recopié
    return _shrink(image, max(1, int(w * factor)), max(1, int(h * factor)))


class RegionDialog(Dialog):
    """Photo de l'écran + réglages : le joueur entoure une image, choisit ce qu'elle fait, enregistre.

    ``image`` : photo de l'écran (tableau BGR). ``size`` : taille de l'écran au moment de la photo.
    ``on_saved(modèle)`` : appelé après l'enregistrement (le modèle est déjà dans la config).
    ``.box`` : zone choisie ``(x, y, largeur, hauteur)`` en points de la photo, ou None.
    """

    def __init__(self, app: Any, image: Any, size: tuple[int, int], *,
                 on_saved: Callable[[dict], None] | None = None):
        checked = _as_image(image)  # avant de créer la fenêtre : une photo inutilisable n'en laisse pas
        # écran bas (ou interface agrandie) : le titre reste dans la barre de la fenêtre seulement
        tall = app.winfo_screenheight() >= px(TALL_SCREEN)
        super().__init__(app, "Nouveau modèle d'image", modal=True, heading=tall)
        self.app = app
        self.image = checked
        try:
            self._build(size, on_saved)
        except Exception:
            self.destroy()
            raise

    def _build(self, size: tuple[int, int], on_saved: Callable[[dict], None] | None) -> None:
        height, width = self.image.shape[:2]
        try:
            self.size = (int(size[0]), int(size[1]))
        except (TypeError, ValueError, IndexError):
            self.size = (width, height)
        if self.size[0] < 1 or self.size[1] < 1:
            self.size = (width, height)
        self.on_saved = on_saved
        self.box: tuple[int, int, int, int] | None = None
        self.saved: dict | None = None
        self._start: tuple[int, int] | None = None
        self._rect: int | None = None
        self._rect_back: int | None = None
        self._zoom_photo: tk.PhotoImage | None = None

        # la photo tient dans l'écran, à côté de la colonne de réglages ; la hauteur est
        # vérifiée après coup (_fit_screen) : petit écran + grande taille d'interface
        max_w = max(px(320), self.winfo_screenwidth() - px(SIDE_WIDTH) - px(130))
        max_h = max(MIN_PHOTO_H, self.winfo_screenheight() - px(300))
        self.scale = min(max_w / width, max_h / height, 1.0)

        left = ttk.Frame(self.body)
        left.pack(side="left", anchor="n", fill="y")
        self.prompt = ttk.Label(left, text="Entoure l'image à reconnaître : clique, tire, relâche.",
                                style="Strong.TLabel")
        self.prompt.pack(anchor="w", pady=(0, px(8)))
        # (le cadre est autour du dessin, pas dedans : les points de la souris sont ceux de la photo)
        frame = tk.Frame(left, background=theme.colors["border"], padx=1, pady=1)
        frame.pack(anchor="w")
        self.canvas = tk.Canvas(frame, cursor="crosshair", highlightthickness=0, borderwidth=0)
        self._image_item = self.canvas.create_image(0, 0, anchor="nw")
        self.canvas.pack()
        self._show_photo()
        self.canvas.bind("<ButtonPress-1>", self._press, add="+")
        self.canvas.bind("<B1-Motion>", self._drag, add="+")
        self.canvas.bind("<ButtonRelease-1>", self._release, add="+")
        # sous la photo : la zone agrandie et ce qu'on en sait (il y a de la place en largeur)
        under = ttk.Frame(left)
        under.pack(fill="x", pady=(px(10), 0))
        zoom_side = ttk.Frame(under)
        zoom_side.pack(side="left", anchor="n")
        ttk.Label(zoom_side, text="Ta zone, en plus gros").pack(anchor="w", pady=(0, px(4)))
        # place réservée : la fenêtre ne change pas de taille quand la zone est tracée
        holder = ttk.Frame(zoom_side, width=px(ZOOM_BOX[0]), height=px(ZOOM_BOX[1]))
        holder.pack(anchor="w")
        holder.pack_propagate(False)
        self.zoom = ttk.Label(holder)
        self.zoom.pack(anchor="nw")
        notes = ttk.Frame(under)
        notes.pack(side="left", fill="x", expand=True, anchor="n", padx=(px(14), 0))
        # largeur fixe : la hauteur ne dépend pas de la place (mesurée une fois, voir _fit_screen)
        self.info = ttk.Label(notes, text="Pas encore de zone.", style="Muted.TLabel",
                              wraplength=px(NOTES_WIDTH), justify="left")
        self.info.pack(anchor="w", pady=(px(22), 0))
        ttk.Label(notes, style="Small.TLabel", wraplength=px(NOTES_WIDTH), justify="left",
                  text=widgets.fr("Serre au plus près : une zone petite et nette se reconnaît "
                                  "mieux qu'une grande.")).pack(anchor="w", pady=(px(8), 0))

        side = ttk.Frame(self.body)
        side.pack(side="left", fill="y", padx=(px(20), 0), anchor="n")
        self._build_side(side)

        self.save_button = self.add_button("Enregistrer le modèle", self.save,
                                           style="Accent.TButton")
        self.add_button("Annuler", self.cancel)
        self.bind("<Return>", lambda _e: self.save(), add="+")
        self._update_form()
        self._fit_screen()

    def _say(self, text: str, style: str = "Muted.TLabel") -> None:
        """Phrase sous la photo (zone choisie, problème…)."""
        self.info.configure(text=widgets.fr(text), style=style)

    def _show_photo(self) -> None:
        """(Re)dessine la photo à l'échelle ``self.scale``."""
        height, width = self.image.shape[:2]
        shown = self.image if self.scale >= 1 else _shrink(
            self.image, max(1, int(width * self.scale)), max(1, int(height * self.scale)))
        self._photo = flags.to_photo(shown, self)
        self.canvas.configure(width=shown.shape[1], height=shown.shape[0])
        self.canvas.itemconfigure(self._image_item, image=self._photo)

    def _fit_screen(self) -> None:
        """La fenêtre entière (boutons compris) doit tenir dans la hauteur de l'écran, barre des
        tâches de Windows comprise : sinon la photo rapetisse, puis (très grande interface) les
        phrases d'aide de droite partent (celle du seuil reste dans l'info-bulle de « Seuil »)."""
        shown = self.info.cget("text")
        self._say(LONGEST_INFO)  # la place du plus long message possible
        try:
            self.update_idletasks()
            room = self.winfo_screenheight() - px(SCREEN_MARGIN)
            if self._shrink_photo(room):
                return
            for helper in (self.threshold_help, self.kind_hint):
                helper.pack_forget()
                self.update_idletasks()
                if self._shrink_photo(room):
                    return
        finally:
            self.info.configure(text=shown)  # déjà mis en forme

    def _shrink_photo(self, room: int) -> bool:
        """Rapetisse la photo tant que ça aide. Vrai si la fenêtre tient dans ``room``."""
        for _attempt in range(3):
            before = self.winfo_reqheight()
            extra = before - room
            if extra <= 0:
                return True
            shown_h = int(self.canvas.cget("height"))
            wanted = max(MIN_PHOTO_H, shown_h - extra)
            if wanted >= shown_h:
                return False  # la photo est déjà au plus petit
            scale = self.scale
            self.scale = min(scale, wanted / self.image.shape[0])
            self._show_photo()
            self.update_idletasks()
            if self.winfo_reqheight() >= before:
                # c'est la colonne de droite qui fait la hauteur : rapetisser la photo n'y
                # change rien, on la garde à sa taille
                self.scale = scale
                self._show_photo()
                self.update_idletasks()
                return False
        return self.winfo_reqheight() <= room

    # ---------------------------------------------------------------- colonne de réglages
    def _build_side(self, side: ttk.Frame) -> None:
        app = self.app
        ttk.Label(side, text="Cette image sert à…", style="Strong.TLabel").pack(anchor="w")
        self.kind = tk.StringVar(master=self, value="appear")
        self.kind_hint = WrapLabel(side, text="", style="Small.TLabel", wraplength=px(SIDE_WIDTH))
        for key, text, _example in KINDS:
            ttk.Radiobutton(side, text=text, value=key, variable=self.kind,
                            command=self._update_form).pack(anchor="w", pady=(px(4), 0))
        self.kind_hint.pack(fill="x", pady=(px(6), 0))

        self.choice_box = ttk.Frame(side)
        self.choice_box.pack(fill="x", pady=(px(14), 0))
        self.event_label = ttk.Label(self.choice_box, text="Quel son lancer ?")
        self._events = dict(widgets.EVENT_LABELS)
        self.event = ttk.Combobox(self.choice_box, state="readonly",
                                  values=list(self._events.values()))
        self.event.set(self._events.get("reload", next(iter(self._events.values()))))
        self.nation_label = ttk.Label(self.choice_box, text="Quelle nation ?")
        self.nation = ttk.Combobox(self.choice_box, state="readonly", values=list(NATIONS.values()))
        # la nation SÛRE (``known_nation``), sinon rien : le joueur la choisit, jamais une
        # nation au hasard (``current_nation`` rend « usa » quand rien n'est sûr)
        try:
            known = getattr(app, "known_nation", None)
            current = known() if callable(known) else app.current_nation()
        except Exception:  # noqa: BLE001 - faux objet d'essai, moteur en cours d'arrêt
            current = None
        self.nation.set(NATIONS.get(current, "") if current else "")
        for box in (self.event, self.nation):
            box.bind("<<ComboboxSelected>>", lambda _e, b=box: b.selection_clear(), add="+")

        threshold_label = ttk.Label(side, text="Seuil")
        threshold_label.pack(anchor="w", pady=(px(14), 0))
        self.threshold = tk.DoubleVar(master=self, value=DEFAULT_THRESHOLD)
        widgets.Slider(side, self.threshold, from_=0.5, to=0.95, step=0.01,
                       fmt=_threshold_text, length=150).pack(fill="x")
        help_text = ("À quel point l'écran doit ressembler à l'image. 0,80 convient presque "
                     "toujours ; tu pourras le changer après.")
        self.threshold_help = WrapLabel(side, style="Small.TLabel", wraplength=px(SIDE_WIDTH),
                                        text=help_text)
        self.threshold_help.pack(fill="x", pady=(px(2), 0))
        widgets.Tooltip(threshold_label, help_text)

    def _update_form(self) -> None:
        """Montre la question qui va avec le choix : quel son, ou quelle nation."""
        kind = self.kind.get()
        self.kind_hint.configure(text=next((ex for key, _t, ex in KINDS if key == kind), ""))
        for widget in (self.event_label, self.event, self.nation_label, self.nation):
            widget.pack_forget()
        if kind in ("appear", "disappear"):
            self.event_label.pack(anchor="w")
            self.event.pack(fill="x", pady=(px(4), 0))
        elif kind == "nation":
            self.nation_label.pack(anchor="w")
            self.nation.pack(fill="x", pady=(px(4), 0))

    # ---------------------------------------------------------------- tracé de la zone
    def _clamp(self, x: float, y: float) -> tuple[int, int]:
        w, h = int(self.canvas.cget("width")), int(self.canvas.cget("height"))
        return int(max(0, min(w, x))), int(max(0, min(h, y)))

    def _draw_rect(self, x0: int, y0: int, x1: int, y1: int) -> None:
        if self._rect is None:
            self._rect_back = self.canvas.create_rectangle(x0, y0, x1, y1, outline="#000000", width=4)
            self._rect = self.canvas.create_rectangle(x0, y0, x1, y1, outline=OUTLINE, width=2)
        else:
            self.canvas.coords(self._rect_back, x0, y0, x1, y1)
            self.canvas.coords(self._rect, x0, y0, x1, y1)

    def _press(self, event: tk.Event) -> None:
        self._start = self._clamp(event.x, event.y)
        self._draw_rect(*self._start, *self._start)

    def _drag(self, event: tk.Event) -> None:
        if self._start is not None:
            self._draw_rect(*self._start, *self._clamp(event.x, event.y))

    def _release(self, event: tk.Event) -> None:
        if self._start is None:
            return
        (x0, y0), (x1, y1) = self._start, self._clamp(event.x, event.y)
        self._start = None
        self.select(min(x0, x1) / self.scale, min(y0, y1) / self.scale,
                    max(x0, x1) / self.scale, max(y0, y1) / self.scale)

    def select(self, x0: float, y0: float, x1: float, y1: float) -> bool:
        """Choisit la zone (coins en points de la photo). Faux si elle est trop petite."""
        height, width = self.image.shape[:2]
        ax0, ay0 = int(max(0, min(x0, x1))), int(max(0, min(y0, y1)))
        ax1, ay1 = int(min(width, max(x0, x1))), int(min(height, max(y0, y1)))
        if ax1 - ax0 < MIN_SIDE or ay1 - ay0 < MIN_SIDE:
            self.box = None
            if self._rect is not None:
                self.canvas.delete(self._rect)
                self.canvas.delete(self._rect_back)
                self._rect = self._rect_back = None
            self._zoom_photo = None
            self.zoom.configure(image="")
            self._say("Zone trop petite : recommence en tirant un vrai rectangle.", "Warn.TLabel")
            return False
        self.box = (ax0, ay0, ax1 - ax0, ay1 - ay0)
        self._draw_rect(int(ax0 * self.scale), int(ay0 * self.scale),
                        int(ax1 * self.scale), int(ay1 * self.scale))
        crop = self.image[ay0:ay1, ax0:ax1]
        zoomed = _fit(crop, px(ZOOM_BOX[0]), px(ZOOM_BOX[1]), grow=4)
        self._zoom_photo = flags.to_photo(zoomed, self)
        self.zoom.configure(image=self._zoom_photo)
        self._say(f"Zone choisie : {ax1 - ax0} × {ay1 - ay0}. Pour la refaire, "
                  "tire un autre rectangle.")
        return True

    # ---------------------------------------------------------------- enregistrement
    def save(self) -> None:
        """Bouton « Enregistrer le modèle »."""
        if self.closed:
            return  # double Entrée : déjà enregistré
        if self.box is None:
            self._say("Entoure d'abord l'image sur la photo, à gauche.", "Warn.TLabel")
            self.bell()
            return
        app = self.app
        kind = self.kind.get()
        event, nation = "reload", None
        if kind == "nation":
            nation = next((key for key, name in NATIONS.items() if name == self.nation.get()), None)
            if nation is None:
                self._say("Choisis une nation dans la liste.", "Warn.TLabel")
                return
        elif kind in ("appear", "disappear"):
            event = next((key for key, name in self._events.items() if name == self.event.get()),
                         "reload")
        try:
            threshold = round(max(0.3, min(0.99, float(self.threshold.get()))), 2)
        except (tk.TclError, ValueError):
            threshold = DEFAULT_THRESHOLD
        x, y, w, h = self.box
        photo_h, photo_w = self.image.shape[:2]
        spec = new_template(kind, screen.abs_to_rel(self.box, (photo_w, photo_h)), list(self.size),
                            event=event, nation=nation, threshold=threshold)
        try:
            screen.save_image(app.cfg.resolve(spec["file"]), self.image[y:y + h, x:x + w].copy())
        except Exception as exc:  # noqa: BLE001 - disque plein, dossier protégé…
            log.exception("Image du modèle non enregistrée")
            detail = getattr(exc, "strerror", None) or "le dossier de l'appli est peut-être protégé"
            self._say(f"Impossible d'enregistrer l'image du modèle ({detail}).", "Error.TLabel")
            return
        templates = app.cfg.get("templates", None)
        if not isinstance(templates, list):
            templates = []
            app.cfg["templates"] = templates
        templates.append(spec)
        app.schedule_save()
        app.engine.reload_templates()
        self.saved = spec
        on_saved = self.on_saved
        self.close(spec)
        if on_saved is not None:
            on_saved(spec)


def open_region(app: Any, image: Any, size: tuple[int, int], *,
                on_saved: Callable[[dict], None] | None = None) -> RegionDialog:
    """Ouvre le choix d'une zone sur ``image`` (photo de l'écran). Lève ValueError si la photo
    est inutilisable. La fenêtre ne bloque pas : ``on_saved(modèle)`` est appelé à l'enregistrement."""
    dialog = RegionDialog(app, image, size, on_saved=on_saved)
    dialog.show()
    return dialog


def open_preview(app: Any, spec: dict) -> Dialog | None:
    """Montre l'image d'un modèle, agrandie. Image introuvable : message, et None."""
    image = None
    try:
        image = screen.load_image(app.cfg.resolve(str(spec.get("file", ""))))
    except Exception:  # noqa: BLE001 - chemin bizarre, fichier illisible
        log.exception("Image du modèle illisible")
    if image is None or image.size == 0:
        app.toast("L'image de ce modèle est introuvable (fichier effacé ?). Supprime le modèle, "
                  "puis refais-le.", "error", 7000)
        return None
    dialog = Dialog(app, "Image du modèle", modal=True)
    height, width = image.shape[:2]
    shown = _fit(image, px(480), px(320), grow=6)
    dialog.photo = flags.to_photo(shown, dialog)  # type: ignore[attr-defined]
    ttk.Label(dialog.body, image=dialog.photo).pack(anchor="w")  # type: ignore[attr-defined]
    try:
        threshold = _threshold_text(float(spec.get("threshold", DEFAULT_THRESHOLD)))
    except (TypeError, ValueError):
        threshold = _threshold_text(DEFAULT_THRESHOLD)
    WrapLabel(dialog.body, style="Muted.TLabel", wraplength=px(360),
              text=f"C'est ce morceau d'écran que l'appli cherche ({width} × {height}, "
                   f"seuil {threshold}).").pack(fill="x", pady=(px(10), 0))
    dialog.add_button("Fermer", dialog.cancel, style="Accent.TButton")
    dialog.bind("<Return>", lambda _e: dialog.cancel(), add="+")
    dialog.show()
    return dialog


__all__ = ["RegionDialog", "open_region", "open_preview", "KINDS"]
