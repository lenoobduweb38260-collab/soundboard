"""Page « Aide » : le mode d'emploi court."""

from __future__ import annotations

from tkinter import ttk
from typing import Any

from wt_soundboard.ui.pages.base import Page
from wt_soundboard.ui.theme import px
from wt_soundboard.ui.widgets import WrapLabel, key_label

# (nom du raccourci dans la config, ce qu'il fait)
KEYS: list[tuple[str, str]] = [
    ("play", "jouer un son tout de suite"),
    ("toggle", "mettre en pause, ou reprendre"),
    ("next_nation", "passer à la nation suivante"),
    ("save_capture", "garder les dernières secondes du son du jeu"),
    ("stop", "couper tous les sons"),
]

PROBLEMS: list[tuple[str, str]] = [
    ("Mes coéquipiers n'entendent pas les sons.",
     "Dans le jeu ou Discord, le micro doit être « CABLE Output ». Regarde aussi le haut de la "
     "fenêtre : il doit dire « Prêt »."),
    ("Mes coéquipiers n'entendent plus ma voix.",
     "Va dans Réglages, onglet Audio, et vérifie que le micro choisi est bien ton vrai micro."),
    ("Le son ne part jamais quand je tire.",
     "Regarde l'Accueil : s'il dit « En bataille : non » alors que tu joues, décoche « Jouer "
     "seulement en bataille » dans Réglages."),
    ("Il y a trop de sons.",
     "Dans Réglages, augmente le temps entre deux sons, ou baisse la chance de jouer."),
    ("Je parle avec une touche (push-to-talk).",
     "Dans Réglages, indique ta touche pour parler : l'appli la tiendra appuyée pendant le son."),
    ("Je joue avec GeForce Now.",
     "Tout marche pareil. Choisis juste ta nation à la main sur l'Accueil : l'appli ne peut pas "
     "la deviner."),
]


class HelpPage(Page):
    key = "help"
    title = "Aide"
    icon = "❓"
    subtitle = "Tout ce qu'il faut savoir, en deux minutes."

    def build(self) -> None:
        app = self.app

        card = self.card("Comment ça marche ?")
        self._text(card, "Quand tu tires, ton char recharge. À ce moment-là, l'appli joue un son "
                         "de ta nation dans ton micro : tes coéquipiers l'entendent, en plus de "
                         "ta voix.")

        card = self.card("La première fois")
        self._steps(card, [
            "Installe le faux micro (VB-Cable) avec le bouton de l'Accueil, puis redémarre le PC. "
            "L'appli y envoie ta voix et les sons.",
            "Dans War Thunder ou Discord, choisis « CABLE Output » comme micro. Avec GeForce Now : "
            "mets « CABLE Output » comme micro dans les réglages de son de Windows.",
            "Ajoute des sons dans « Mes sons » : ta voix, des fichiers, ou des bruitages tout faits.",
            "Choisis ta nation sur l'Accueil, ou laisse « Auto » si le jeu est installé sur ce PC.",
        ])
        self._text(card, "C'est tout. Lance une bataille et tire !", top=10)
        self._link(card, "Ouvrir l'Accueil", "home")

        card = self.card("Tes sons")
        self._bullets(card, [
            "« Enregistrer ma voix » : tu parles, l'appli coupe les blancs, tu ranges le son.",
            "« Ajouter des fichiers » : n'importe quel son que tu as déjà (wav, mp3, ogg, flac).",
            "« Bruitages » : des sons de char fabriqués par l'appli (culasse, canon…).",
            "Chaque son a sa case « actif » et son volume. La corbeille garde ce que tu enlèves.",
            "« Canon prêt » : un deuxième son, quelques secondes après le tir (à activer dans "
            "Réglages).",
        ])
        self._link(card, "Ouvrir « Mes sons »", "sounds")

        card = self.card("Le son du jeu")
        self._capture_text = self._text(card, "")  # rempli par _refresh_keys (nom de la touche)
        self._text(card, "Ces enregistrements sont pour ton usage perso.", muted=True, top=6)
        self._link(card, "Ouvrir « Son du jeu »", "capture")

        card = self.card("Les boutons")
        self._text(card, "Des sons libres, lancés d'un clic ou d'une touche, quand tu veux : un "
                         "rire, un cri, une musique… Ils partent dans ton micro, même en pause.")
        self._link(card, "Ouvrir « Boutons »", "pads")

        card = self.card("Ta voix")
        self._text(card, "Tu peux parler comme dans une radio de char, et mettre le son d'une "
                         "application (Spotify…) derrière ta voix, au volume que tu veux.")
        self._link(card, "Ouvrir « Ma voix »", "voice")

        card = self.card("Artillerie (Hell Let Loose)")
        self._text(card, "Un calcul de tir pour un autre jeu, Hell Let Loose. Il n'a rien à voir "
                         "avec les sons : tu donnes une distance, il te donne le réglage du canon.")
        self._link(card, "Ouvrir « Artillerie »", "artillery")

        card = self.card("Les touches")
        self._keys_box = ttk.Frame(card.body)
        self._keys_box.pack(fill="x")
        self._text(card, "Elles marchent même quand le jeu est au premier plan. Tu peux les "
                         "changer dans Réglages.", muted=True, top=8)

        card = self.card("Ça ne marche pas ?")
        for i, (question, answer) in enumerate(PROBLEMS):
            ttk.Label(card.body, text=question, style="Strong.TLabel").pack(
                anchor="w", pady=(px(12) if i else 0, 0))
            WrapLabel(card.body, text=answer, style="Muted.TLabel").pack(fill="x", pady=(px(2), 0))

        card = self.card("Toujours bloqué ?")
        self._text(card, "Copie le journal de l'appli et envoie-le à la personne qui t'aide : "
                         "il dit ce qui s'est passé.")
        row = ttk.Frame(card.body)
        row.pack(anchor="w", pady=(px(10), 0))
        ttk.Button(row, text="Copier le journal", command=app.copy_log).pack(side="left")
        ttk.Button(row, text="📁 Ouvrir le dossier de l'appli",
                   command=lambda: app.open_folder(app.cfg.base)).pack(side="left", padx=px(8))
        self._version = ttk.Label(card.body, text="", style="Small.TLabel")
        self._version.pack(anchor="w", pady=(px(10), 0))
        self._refresh_keys()

    # --- petites aides de mise en page
    def _text(self, card: Any, text: str, *, muted: bool = False, top: int = 0) -> WrapLabel:
        label = WrapLabel(card.body, text=text, style="Muted.TLabel" if muted else "TLabel")
        label.pack(fill="x", pady=(px(top), 0))
        return label

    def _steps(self, card: Any, steps: list[str]) -> None:
        for i, text in enumerate(steps, 1):
            row = ttk.Frame(card.body)
            row.pack(fill="x", pady=(px(8) if i > 1 else 0, 0))
            ttk.Label(row, text=str(i), style="Accent.TLabel", width=2).pack(side="left", anchor="n")
            WrapLabel(row, text=text).pack(side="left", fill="x", expand=True)

    def _bullets(self, card: Any, items: list[str]) -> None:
        for i, text in enumerate(items):
            row = ttk.Frame(card.body)
            row.pack(fill="x", pady=(px(6) if i else 0, 0))
            ttk.Label(row, text="•", style="Muted.TLabel", width=2).pack(side="left", anchor="n")
            WrapLabel(row, text=text).pack(side="left", fill="x", expand=True)

    def _link(self, card: Any, text: str, page: str) -> None:
        ttk.Button(card.body, text=text + "  →", style="Link.TButton",
                   command=lambda: self.app.show_page(page)).pack(anchor="w", pady=(px(8), 0))

    def _refresh_keys(self) -> None:
        for child in self._keys_box.winfo_children():
            child.destroy()
        hotkeys = self.app.cfg["hotkeys"]
        capture_key = hotkeys.get("save_capture", "") if isinstance(hotkeys, dict) else ""
        press = (f"appuie sur {key_label(capture_key)}" if capture_key
                 else "clique sur « Garder maintenant »")
        self._capture_text.configure(
            text="L'appli peut écouter ce que joue ton PC. Quand ton équipage dit une réplique "
                 f"qui te plaît, {press} : les dernières secondes sont gardées. Tu les coupes, "
                 "puis tu les ranges avec tes sons. Ça marche aussi avec GeForce Now.")
        for name, what in KEYS:
            key = hotkeys.get(name, "") if isinstance(hotkeys, dict) else ""
            row = ttk.Frame(self._keys_box)
            row.pack(fill="x", pady=px(2))
            ttk.Label(row, text=key_label(key) if key else "(pas de touche)", width=16,
                      style="Strong.TLabel" if key else "Muted.TLabel").pack(side="left")
            ttk.Label(row, text=what).pack(side="left")
        self._version.configure(text=self.app.version_text())

    def on_show(self) -> None:
        self._refresh_keys()

    def on_event(self, kind: str, payload: Any) -> None:
        if kind == "config" and self.visible:
            self._refresh_keys()
