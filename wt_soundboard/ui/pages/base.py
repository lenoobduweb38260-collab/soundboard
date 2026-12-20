"""Base de toutes les pages : un titre, une zone de contenu (défilante) et quatre rendez-vous."""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import TYPE_CHECKING, Any

from wt_soundboard.ui import theme
from wt_soundboard.ui.theme import px
from wt_soundboard.ui.widgets import Card, ScrollFrame, WrapLabel

if TYPE_CHECKING:  # pragma: no cover
    from wt_soundboard.ui.app import App


class Page(ttk.Frame):
    """Une page de l'appli. Pour en écrire une : hériter, régler les attributs, remplir ``build``.

        class SoundsPage(Page):
            key = "sounds"
            title = "Mes sons"
            subtitle = "Les sons joués quand tu tires."

            def build(self) -> None:
                card = self.card("Titre de la carte")
                ttk.Label(card.body, text="…").pack(anchor="w")

    Le socle crée toutes les pages au démarrage : ``build`` doit rester léger (pas de lecture de
    gros fichiers, pas de réseau, pas de carte son). Le vrai travail se fait dans ``on_show`` ou
    avec ``self.app.run_bg``.
    """

    key: str = ""  # "home", "sounds", "capture", "pads", "voice", "artillery", "settings", "help"
    title: str = ""  # titre en haut de la page
    icon: str = ""  # symbole simple (la barre latérale a les siens)
    subtitle: str = ""  # phrase courte sous le titre (facultatif)
    scroll: bool = True  # le contenu défile s'il dépasse ; False : la page gère toute sa hauteur
    # largeur maximum du titre et du contenu, en pixels « logiques » : dans une fenêtre agrandie
    # les lignes de texte restent lisibles (le reste de la place est laissé vide à droite).
    # None : la page prend toute la largeur (grande liste, grille de boutons…).
    max_width: int | None = 920

    def __init__(self, parent: tk.Misc, app: "App"):
        super().__init__(parent)
        self.app = app
        self.visible = False  # tenu à jour par le socle
        side = px(28)
        limit = px(self.max_width) if self.max_width else None
        self._limit = limit
        self._extra = 0
        self.header = ttk.Frame(self, padding=(side, px(20), side, px(12)))
        self.header.pack(fill="x")
        self.header_actions = ttk.Frame(self.header)  # boutons à droite du titre
        self.header_actions.pack(side="right", anchor="s")
        titles = ttk.Frame(self.header)
        titles.pack(side="left", fill="x", expand=True)
        self.title_label = ttk.Label(titles, text=self.title, style="Title.TLabel")
        self.title_label.pack(anchor="w")
        self.subtitle_label = WrapLabel(titles, text=self.subtitle, style="Muted.TLabel")
        if self.subtitle:
            self.subtitle_label.pack(fill="x", pady=(px(2), 0))
        body_pad = (side, px(4), side - px(14) if self.scroll else side, px(24))
        self.scroller: ScrollFrame | None = None
        if self.scroll:
            # (la barre de défilement reste au bord de la fenêtre : on retire sa largeur pour
            # que le bord droit des cartes reste aligné avec celui de l'en-tête)
            self.scroller = ScrollFrame(self, padding=body_pad,
                                        max_width=limit - px(14) if limit else None)
            self.scroller.pack(fill="both", expand=True)
            self.body: ttk.Frame = self.scroller.inner
        else:
            self.body = ttk.Frame(self, padding=body_pad)
            self.body.pack(fill="both", expand=True)
        if limit:
            self.bind("<Configure>", self._fit_width, add="+")
        self.build()

    def _fit_width(self, event: tk.Event) -> None:
        """Fenêtre agrandie : le titre et le contenu s'arrêtent à ``max_width``."""
        if event.widget is not self or not self._limit:
            return
        extra = max(0, event.width - self._limit)
        if extra != self._extra:
            self._extra = extra
            for widget in ([self.header] if self.scroll else [self.header, self.body]):
                widget.pack_configure(padx=(0, extra))

    # --- à remplir par la page
    def build(self) -> None:
        """Construit le contenu dans ``self.body`` (appelé une fois, au démarrage)."""

    def on_show(self) -> None:
        """La page devient visible : relire l'état (config, bibliothèque…) et rafraîchir."""

    def on_hide(self) -> None:
        """La page n'est plus visible : arrêter ce qui ne sert qu'à l'écran (écoute, aperçu…)."""

    def on_tick(self) -> None:
        """Appelé environ 8 fois par seconde tant que la page est visible (vumètres, états)."""

    def on_event(self, kind: str, payload: Any) -> None:
        """Événement du moteur ou de l'appli, reçu même si la page est cachée (voir le contrat)."""

    def on_close(self) -> None:
        """L'appli se ferme : arrêter les fils et rendre le matériel (micro…)."""

    # --- aides
    def set_subtitle(self, text: str) -> None:
        self.subtitle_label.configure(text=text)
        if text and not self.subtitle_label.winfo_manager():
            self.subtitle_label.pack(fill="x", pady=(px(2), 0))
        elif not text and self.subtitle_label.winfo_manager():
            self.subtitle_label.pack_forget()

    def card(self, title: str = "", *, subtitle: str = "", status: str | None = None,
             parent: tk.Misc | None = None, pack: bool = True) -> Card:
        """Ajoute une carte dans la page (ou dans ``parent``), déjà placée avec l'espacement habituel."""
        card = Card(parent or self.body, title, subtitle=subtitle, status=status)
        if pack:
            card.pack(fill="x", pady=(0, px(14)))
        return card

    def columns(self, count: int = 2, *, parent: tk.Misc | None = None) -> list[ttk.Frame]:
        """Une rangée de ``count`` colonnes de même largeur (pour poser des cartes côte à côte)."""
        row = ttk.Frame(parent or self.body)
        row.pack(fill="x")
        cols: list[ttk.Frame] = []
        for i in range(count):
            row.columnconfigure(i, weight=1, uniform="cols")
            col = ttk.Frame(row)
            col.grid(row=0, column=i, sticky="nsew",
                     padx=(0 if i == 0 else px(7), 0 if i == count - 1 else px(7)))
            cols.append(col)
        return cols


class SoonPage(Page):
    """Page provisoire : un titre et « bientôt »."""

    soon: str = "Cette page arrive bientôt."

    def build(self) -> None:
        card = self.card("Bientôt")
        WrapLabel(card.body, text=self.soon, style="Muted.TLabel").pack(fill="x")


class ErrorPage(Page):
    """Remplace une page qui n'a pas pu s'ouvrir (l'appli continue de marcher)."""

    detail: str = ""

    def build(self) -> None:
        # ``detail`` (le nom technique de l'erreur) reste dans le journal : il ne dit rien au joueur
        card = self.card("Cette page n'a pas pu s'ouvrir", status="error")
        WrapLabel(card.body, text="Le reste de l'appli marche quand même. Pour te faire aider, "
                                  "copie le journal et envoie-le à la personne qui t'aide.",
                  style="Muted.TLabel").pack(fill="x")
        ttk.Button(card.body, text="Copier le journal",
                   command=self.app.copy_log).pack(anchor="w", pady=(px(10), 0))


__all__ = ["Page", "SoonPage", "ErrorPage", "theme", "px"]
