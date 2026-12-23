"""Page « Aide » : le mode d'emploi court.

Les noms de boutons sont cités sans leur symbole (« Enregistrer ma voix ») : un emoji comme 🎙
fait parcourir à Tk toutes les polices du PC la première fois qu'il est mesuré, et cette page
est construite au lancement de l'appli.
"""

from __future__ import annotations

from tkinter import ttk
from typing import Any

from wt_soundboard.ui.pages.base import Page
from wt_soundboard.ui.pages.home import CABLE_HINT, SOUND_SETTINGS
from wt_soundboard.ui.theme import px
from wt_soundboard.ui.widgets import WrapLabel, key_label

# (nom du raccourci dans la config, ce qu'il fait)
KEYS: list[tuple[str, str]] = [
    ("play", "jouer un son tout de suite"),
    ("toggle", "mettre en pause, ou reprendre"),
    ("next_nation", "passer à la nation suivante"),
    ("save_capture", "garder les dernières secondes du son du jeu"),
    ("stop", "couper tous les sons"),
    ("arty_map", "mesurer sur la carte (artillerie)"),
]

PROBLEMS: list[tuple[str, str]] = [
    ("Mes coéquipiers n'entendent pas les sons.",
     "Dans War Thunder ou Discord, le micro doit être « CABLE Output ». Regarde aussi le haut de "
     "la fenêtre : il doit dire « Prêt ». S'il dit « Le faux micro n'est pas le bon », va dans "
     "Réglages, onglet « Audio », et remets « Automatique » dans « Faux micro (là où partent "
     "les sons) »."),
    ("Mes coéquipiers n'entendent plus ma voix.",
     "Dans Réglages, onglet « Audio », allume « Envoyer ma voix dans le faux micro » et vérifie "
     "que « Ton micro » est bien ton vrai micro (ou « Automatique »)."),
    # (la ligne « En bataille » de l'Accueil dit l'état du moment : quand on regarde l'appli,
    # le jeu n'est plus devant et elle dit toujours « non ». Elle ne sert donc pas ici.)
    ("Le son ne part jamais quand je tire.",
     "Vérifie « Touche de tir » dans Réglages, onglet « Déclenchement ». Puis tire une fois en "
     "bataille et reviens sur l'Accueil : si la carte « 4. En jeu » dit « Dernier tir entendu… "
     "pas de son », la raison est écrite juste après. Sinon, décoche « Jouer seulement en "
     "bataille » (même onglet) et tire au hangar : si le son part, c'est la détection de la "
     "bataille qui bloque."),
    ("Il y a trop de sons.",
     "Dans Réglages, onglet « Déclenchement », augmente « Temps minimum entre deux sons », ou "
     "baisse « Chance de jouer »."),
    ("Je parle avec une touche (push-to-talk).",
     "Dans Réglages, onglet « Audio », règle « Touche pour parler » : l'appli la tiendra "
     "appuyée pendant le son."),
    ("Le haut de la fenêtre dit « Le son s'est arrêté ».",
     "Un casque ou un micro a été débranché. Rebranche-le, puis clique sur « Relancer le "
     "son »."),
    ("La musique de fond ne marche pas.",
     "Il faut Windows 11, et l'application (Spotify…) doit être lancée et jouer. La page "
     "« Ma voix » dit ce qui manque. Sous Windows 10, elle donne une autre solution."),
    ("Les touches F8, F9… ne marchent pas pendant que je joue.",
     # (le même texte que le LISEZ-MOI)
     "Ça arrive quand le jeu est lancé en administrateur. Dans ce cas seulement : ferme "
     "l'appli, puis relance-la avec un clic droit → « Exécuter en tant qu'administrateur ». Si "
     "Windows demande le mot de passe d'un autre compte (celui d'un parent), ne le fais pas : "
     "l'appli s'ouvrirait sans tes sons ni tes réglages."),
    ("Je joue avec GeForce Now.",
     f"Tout marche pareil. Dans Windows, choisis « CABLE Output » comme micro : "
     f"{SOUND_SETTINGS} → Entrée. Puis choisis ta nation sur l'Accueil : l'appli ne peut pas "
     "la deviner toute seule (sauf si tu règles l'onglet « Détection à l'écran », dans "
     "Réglages). Elle ne voit pas non plus quand tu es en avion : en avion, mets-la en pause "
     "(F9), et remets-la quand tu reviens dans ton char."),
    ("Mon antivirus dit que l'appli est un virus.",
     # (le même texte que le LISEZ-MOI)
     "C'est une fausse alerte fréquente pour les programmes non signés comme celui-ci. Si tu "
     "l'as bien téléchargée depuis la page GitHub de l'appli : ouvre Sécurité Windows → "
     "Protection contre les virus et menaces → Historique de protection. Choisis le fichier, "
     "puis Actions → Restaurer. Relance-la ensuite."),
]

PAUSE_KEY = "(F9)"  # dans une réponse : remplacé par la vraie touche de pause du joueur


def with_keys(answer: str, hotkeys: Any) -> str:
    """Une réponse de PROBLEMS avec la touche de pause que le joueur a vraiment réglée."""
    key = hotkeys.get("toggle", "") if isinstance(hotkeys, dict) else ""
    return answer.replace(PAUSE_KEY, f"({key_label(key)})" if key else
                          "(bouton « Pause » en haut de l'appli)")


# Ce que l'appli fait sur le PC, en clair (pour le joueur, un parent ou un antivirus)
TRUST: list[str] = [
    "Elle regarde les touches et les clics seulement pour reconnaître tes raccourcis et ta "
    "touche de tir. Elle n'en garde aucun.",
    "Si tu as réglé une « Touche pour parler », elle appuie dessus pendant un son. C'est la "
    "seule touche qu'elle envoie.",
    "Sur Internet, elle ne va que sur GitHub : pour les voix toutes prêtes et les mises à "
    "jour. Tu peux couper les deux dans Réglages.",
    "Elle lit seulement ce que War Thunder donne lui-même sur ce PC : elle ne touche pas au "
    "jeu. Elle ne prend une photo de l'écran que si tu le demandes (modèle d'image, "
    "artillerie), et ne l'envoie nulle part.",
    "Tes sons et tes réglages sont dans le dossier de l'appli (bouton « Ouvrir le dossier de "
    "l'appli », en bas). Pour tout effacer : ferme l'appli, puis supprime ce dossier.",
]

# raccourcis en haut de la page : (clé de la carte, texte du lien)
SECTIONS: list[tuple[str, str]] = [
    ("first", "La première fois"),
    ("problems", "Ça ne marche pas ?"),
    ("keys", "Les touches"),
    ("trust", "Ce que l'appli fait sur ton PC"),
]


class HelpPage(Page):
    key = "help"
    title = "Aide"
    icon = "❓"
    subtitle = "Tout ce qu'il faut savoir, en quelques minutes."

    def build(self) -> None:
        app = self.app
        self.sections: dict[str, Any] = {}  # clé -> carte (pour show_section)

        # sommaire : la page est longue, les pannes sont tout en bas
        jump = ttk.Frame(self.body)
        jump.pack(fill="x", pady=(0, px(10)))
        ttk.Label(jump, text="Aller à :", style="Muted.TLabel").pack(side="left")
        self.section_links: dict[str, ttk.Button] = {}
        for key, text in SECTIONS:
            button = ttk.Button(jump, text=text, style="Link.TButton",
                                command=lambda key=key: self.show_section(key))
            button.pack(side="left", padx=(px(10), 0))
            self.section_links[key] = button

        card = self.card("Comment ça marche ?")
        self._text(card, "Quand tu tires, ton char recharge. À ce moment-là, l'appli joue un son "
                         "de ta nation dans ton micro : tes coéquipiers l'entendent, en plus de "
                         "ta voix.")

        card = self.sections["first"] = self.card("La première fois : le faux micro")
        self._steps(card, [
            "Sur l'Accueil, clique sur « Installer VB-Cable » et suis les étapes, puis redémarre "
            "le PC. Ce « faux micro » reçoit ta voix et les sons de l'appli.",
            CABLE_HINT,
            "Ajoute des sons dans « Mes sons » : ta voix, des fichiers, ou des bruitages tout "
            "faits (« ➕ Ajouter des bruitages » sur l'Accueil).",
            "Choisis ta nation sur l'Accueil, ou laisse « Auto » si le jeu est installé sur ce PC.",
        ])
        self._text(card, "C'est tout. Lance une bataille et tire ! « ▶ Tester un son » sur "
                         "l'Accueil fait un essai tout de suite.", top=10)
        self._link(card, "Ouvrir l'Accueil", "home")

        card = self.card("Tes sons")
        self._bullets(card, [
            "Choisis une nation (les drapeaux), puis « Rechargement » ou « Canon prêt ». Les "
            "sons de « Toutes les nations » servent quand ta nation n'a pas de son.",
            "« Enregistrer ma voix » : tu parles, l'appli coupe les blancs, tu ranges le son.",
            "« Ajouter des fichiers… » : n'importe quel son que tu as déjà (wav, mp3, ogg, flac).",
            "« ➕ Bruitages » : des sons de char fabriqués par l'appli (culasse, canon…).",
            "Sur chaque son : la case « Actif », le volume, ▶ pour écouter (toi seul l'entends), "
            "✏ pour le modifier, la poubelle pour le mettre à la corbeille. « Corbeille » les "
            "remet.",
            "« Canon prêt » : un deuxième son, quelques secondes après le tir. Il est coupé au "
            "départ : allume « Jouer un son « Canon prêt » » dans Réglages, onglet "
            "« Déclenchement ».",
        ])
        self._link(card, "Ouvrir « Mes sons »", "sounds")

        card = self.card("Enregistrer ta voix")
        self._steps(card, [
            "Clique sur « Enregistrer ma voix ». Parle : la barre « Niveau » doit bouger.",
            "Clique sur le rond rouge « Enregistrer », dis ta phrase, puis « Arrêter » (15 "
            "secondes au plus). La case « Compte à rebours (3, 2, 1) » te laisse le temps de te "
            "préparer.",
            "L'éditeur s'ouvre : écoute, coupe, ajoute un effet si tu veux, puis « Enregistrer ».",
        ])

        card = self.card("Le son du jeu")
        self._capture_text = self._text(card, "")  # rempli par _refresh_keys (nom de la touche)
        self._bullets(card, [
            "Dans War Thunder : Options → Son, monte le volume des voix d'équipage et baisse le "
            "reste.",
            "Dans « Son du jeu », allume « Écoute du son du PC », puis joue.",
            "Tes répliques arrivent dans « Tes captures » : « ✏ Rogner et ranger » les met avec "
            "tes sons. Ça ne marche que sous Windows.",
        ], top=8)
        self._text(card, "Ces enregistrements sont pour ton usage perso.", muted=True, top=6)
        self._link(card, "Ouvrir « Son du jeu »", "capture")

        card = self.card("Les effets (éditeur de son)")
        self._bullets(card, [
            "Tire les poignées sur le dessin du son pour garder le début et la fin, ou clique sur "
            "« Rogner tout seul ». « ▶ Écouter » : toi seul l'entends.",
            "« Mettre au bon niveau » met tous tes sons au même volume.",
            "« Effet » : des voix (« Voix : Radio du char », « Voix : Mégaphone »…) ou des scènes "
            "(« Scène : Coup de canon », « Scène : Film de guerre »…). « Force » dose l'effet ; "
            "« Écouter avec l'effet » fait un essai.",
            "« Ranger » : le nom, « Sert à » (« Rechargement », « Canon prêt » ou « Bouton de "
            "soundboard ») et la nation. Puis « Enregistrer ».",
            "Si tu fermes sans enregistrer, l'appli te demande avant de jeter ton son.",
        ])

        card = self.card("Les boutons")
        self._text(card, "Des sons libres, lancés d'un clic ou d'une touche, quand tu veux : un "
                         "rire, un cri, une musique… Ils partent dans ton micro, même en pause.")
        self._bullets(card, [
            "« ➕ Nouveau bouton » : choisis un fichier, enregistre ta voix ou fabrique un "
            "bruitage.",
            "Sur chaque bouton : « Touche » pour le lancer en jeu, « Volume », « ✏ Modifier » et "
            "« Enlever ». « ⏹ Tout couper » arrête tous les sons.",
        ], top=8)
        self._link(card, "Ouvrir « Boutons »", "pads")

        card = self.card("Ma voix : radio et musique")
        self._bullets(card, [
            "« Parler comme dans une radio » : ta voix grésille comme une radio de char. Règle "
            "« Force de l'effet » et « Grésillement », puis « M'écouter 5 secondes » pour "
            "t'entendre (toi seul).",
            "« Mettre le son d'une application derrière ma voix » : choisis l'« Application » "
            "(Spotify…) et son « Volume ». Tes coéquipiers entendent la musique. Elle baisse "
            "toute seule quand tu parles et pendant un son (« De combien » règle la baisse). "
            "Il faut Windows 11 (sous Windows 10, la page donne une autre solution).",
            "Pour que ça marche, « Envoyer ma voix dans le faux micro » doit être allumé "
            "(Réglages, onglet « Audio »).",
        ])
        self._link(card, "Ouvrir « Ma voix »", "voice")

        card = self.card("Artillerie (Hell Let Loose)")
        self._text(card, "Un calcul de tir pour un autre jeu, Hell Let Loose. Il n'a rien à voir "
                         "avec les sons : tu donnes une distance, il te donne le nombre à régler "
                         "sur ton viseur.")
        self._bullets(card, [
            "Choisis « Faction » et « Pièce », puis tape la « Distance de la cible ».",
            "« Mesurer sur la carte » (ou F4 en jeu, carte ouverte) : l'appli prend une photo de "
            "ton écran, tu cliques sur ta pièce, puis sur la cible. L'appli ne lit pas le ping "
            "toute seule : tu cliques dessus. Le jeu doit être en « fenêtré sans bordure ».",
            "« Garder le résultat au-dessus du jeu » montre une mini-fenêtre par-dessus le jeu "
            "(jeu en fenêtré sans bordure).",
            "Les chiffres viennent de calculateurs de la communauté : vérifie-les en jeu.",
        ], top=8)
        self._link(card, "Ouvrir « Artillerie »", "artillery")

        card = self.sections["keys"] = self.card("Les touches")
        self._keys_box = ttk.Frame(card.body)
        self._keys_box.pack(fill="x")
        self._text(card, "Elles marchent même quand le jeu est au premier plan. Tu peux les "
                         "changer dans Réglages, onglet « Raccourcis ».", muted=True, top=8)

        card = self.sections["problems"] = self.card("Ça ne marche pas ?")
        self._answers: list[tuple[WrapLabel, str]] = []  # (texte, réponse) : touches à jour
        for i, (question, answer) in enumerate(PROBLEMS):
            ttk.Label(card.body, text=question, style="Strong.TLabel").pack(
                anchor="w", pady=(px(12) if i else 0, 0))
            label = WrapLabel(card.body, text=answer, style="Muted.TLabel")
            label.pack(fill="x", pady=(px(2), 0))
            if PAUSE_KEY in answer:
                self._answers.append((label, answer))

        card = self.sections["trust"] = self.card("Ce que l'appli fait sur ton PC")
        self._bullets(card, TRUST)

        card = self.card("Toujours bloqué ?")
        self._text(card, "Copie le journal de l'appli et envoie-le à la personne qui t'aide : "
                         "il dit ce qui s'est passé.")
        row = ttk.Frame(card.body)
        row.pack(anchor="w", pady=(px(10), 0))
        ttk.Button(row, text="Copier le journal", command=app.copy_log).pack(side="left")
        ttk.Button(row, text="Ouvrir le dossier de l'appli",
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

    def _bullets(self, card: Any, items: list[str], *, top: int = 0) -> None:
        for i, text in enumerate(items):
            row = ttk.Frame(card.body)
            row.pack(fill="x", pady=(px(6) if i else px(top), 0))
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
        press = (f"appuie sur {key_label(capture_key)} (ou clique sur « ● Garder maintenant »)"
                 if capture_key else "clique sur « ● Garder maintenant »")
        self._capture_text.configure(
            text="L'appli peut écouter ce que joue ton PC. Quand ton équipage dit une réplique "
                 f"qui te plaît, {press} : les dernières secondes sont gardées. Tu les coupes, "
                 "puis tu les ranges avec tes sons. Ça marche aussi avec GeForce Now.")
        for label, answer in self._answers:
            label.configure(text=with_keys(answer, hotkeys))
        for name, what in KEYS:
            key = hotkeys.get(name, "") if isinstance(hotkeys, dict) else ""
            row = ttk.Frame(self._keys_box)
            row.pack(fill="x", pady=px(2))
            ttk.Label(row, text=key_label(key) if key else "(pas de touche)", width=16,
                      style="Strong.TLabel" if key else "Muted.TLabel").pack(side="left")
            ttk.Label(row, text=what).pack(side="left")
        self._version.configure(text=self.app.version_text())

    def show_section(self, key: str) -> None:
        """Fait défiler la page jusqu'à une carte (sommaire du haut, liens de l'Accueil)."""
        card = self.sections.get(key)
        if card is None or self.scroller is None:
            return
        self.update_idletasks()
        try:
            y = card.winfo_rooty() - self.body.winfo_rooty()
            total = max(1, self.body.winfo_reqheight())
        except Exception:  # noqa: BLE001 - simple confort
            return
        # la carte en haut de la zone visible (« see » ne bouge pas une carte déjà en partie visible)
        self.scroller.canvas.yview_moveto(max(0.0, (y - px(8)) / total))

    def on_show(self) -> None:
        self._refresh_keys()

    def on_event(self, kind: str, payload: Any) -> None:
        if kind == "config" and self.visible:
            self._refresh_keys()
