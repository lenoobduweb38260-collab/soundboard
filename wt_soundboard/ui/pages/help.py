"""Page « Aide » : le mode d'emploi court.

Les noms de boutons sont cités sans leur symbole (« Enregistrer ma voix ») : un emoji comme 🎙
fait parcourir à Tk toutes les polices du PC la première fois qu'il est mesuré, et cette page
est construite au lancement de l'appli.
"""

from __future__ import annotations

from tkinter import ttk
from typing import Any

from wt_soundboard.ui.pages.base import Page
from wt_soundboard.ui.pages.home import SOUND_SETTINGS, SQUAD_ONLY, VOICES_TEXT
from wt_soundboard.ui.theme import px
from wt_soundboard.ui.widgets import WrapLabel, key_label

# Portables : F1 à F12 règlent souvent d'abord le son ou la lumière ; Windows reçoit alors
# « volume » et pas F9 (mesuré sous Windows). Le même texte que le LISEZ-MOI.
LAPTOP_TIP = ("Sur un ordinateur portable, appuie sur Fn en même temps que F9. Ou choisis "
              "d'autres touches dans Réglages, onglet « Raccourcis ».")
# Jeu lancé en administrateur : l'appli n'entend plus le tir ni les raccourcis, et sa touche
# pour parler n'arrive nulle part (mesuré sous Windows). Le même titre que le LISEZ-MOI.
ADMIN_QUESTION = ("Les touches (tir, F8, F9, touche pour parler) ne marchent pas pendant que je "
                  "joue.")
# GeForce Now : seul Ctrl+G (son menu, sous Windows) est dit par NVIDIA ; rien ne dit que le
# micro y est coupé au départ, d'où « vérifie ».
GFN_MIC = ("Dans GeForce Now, vérifie aussi que le micro est allumé : pendant la partie, "
           "appuie sur Ctrl+G pour ouvrir son menu.")

# « La première fois » : où choisir « CABLE Output », un endroit par ligne. (À garder d'accord
# avec home.CABLE_HINT, la bulle du lien « Où choisir « CABLE Output » ? » de l'Accueil, qui
# ouvre cette carte.) Le chemin exact des menus de War Thunder n'est pas vérifié : on ne le
# donne pas. Discord en français : Paramètres utilisateur → Voix et vidéo → Périphérique d'entrée.
CABLE_WHERE = "Choisis « CABLE Output » comme micro, là où tu parles :"
CABLE_PLACES: list[str] = [
    "War Thunder : dans les options du jeu, là où tu choisis ton micro pour le chat vocal.",
    "Discord : Paramètres (la roue dentée, en bas à gauche) → Voix et vidéo → Périphérique "
    "d'entrée.",
    f"GeForce Now : dans Windows, {SOUND_SETTINGS} → Entrée. Puis, pendant la partie, appuie "
    "sur Ctrl+G pour vérifier que le micro de GeForce Now est allumé.",
]
# après l'installation de VB-Cable, Windows peut lui envoyer tout le son du PC (mesuré sur la
# machine d'essai) : l'Accueil le dit une fois l'appli relancée. (Même phrase que la fenêtre
# « Installer le faux micro », home.INSTALL_STEPS, et le LISEZ-MOI.)
NO_SOUND_AFTER_RESTART = ("Si ton PC n'a plus de son, c'est normal : l'appli te montre où "
                          "remettre ton casque.")
# les voix toutes prêtes arrivent toutes seules au premier lancement (config auto_sync) ; le
# symbole ⟳ reste collé au nom du bouton (espace insécable)
_VOICES_NAME = VOICES_TEXT.replace(" ", "\u00a0", 1)
VOICES_ARRIVE = ("Les voix toutes prêtes arrivent toutes seules au premier lancement (il faut "
                 f"Internet). Sinon, clique sur « {_VOICES_NAME} » sur l'Accueil.")

# Ctrl, Alt ou Windows tenue : aucun raccourci ne part (Alt+F10 de NVIDIA…), voir inputs.py
CHORD_TIP = ("Si tu tiens Ctrl, Alt ou la touche Windows, tes raccourcis et tes boutons ne "
             "partent pas (avec Maj, si).")
# Reprise d'une ancienne version (bouton des Réglages, App.take_old_install)
TAKE_OLD_BUTTON = "Reprendre mes sons de l'ancienne version…"

# (nom du raccourci dans la config, ce qu'il fait)
KEYS: list[tuple[str, str]] = [
    ("play", "jouer un son tout de suite"),
    ("toggle", "mettre en pause, ou reprendre"),
    ("next_nation", "passer à la nation suivante"),
    ("save_capture", "garder les dernières secondes du son du jeu"),
    ("stop", "couper tous les sons (ce n'est pas la pause)"),
    ("arty_map", "mesurer sur la carte (artillerie)"),
    ("arty_quick", "saisie rapide de la distance (artillerie)"),
    ("capture", "prendre une photo de l'écran (Détection à l'écran)"),
]

PROBLEMS: list[tuple[str, str]] = [
    ("Mes coéquipiers n'entendent pas les sons.",
     f"{SQUAD_ONLY} "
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
     "Vérifie « Touche de tir » dans Réglages, onglet « Déclenchement ». Dans l'onglet "
     "« Détection à l'écran (avancé) », « Quand lancer le son de rechargement ? » doit être sur "
     "« Quand je tire » (sauf si tu as fait un modèle d'image). Puis tire une fois en "
     "bataille et reviens sur l'Accueil : si la carte « 4. En jeu » dit « Dernier tir entendu… "
     "pas de son », la raison est écrite juste après. Sinon, décoche « Jouer seulement en "
     "bataille » (même onglet) et tire au hangar : si le son part, c'est la détection de la "
     "bataille qui bloque. Si rien ne marche pendant que tu joues, ton jeu est peut-être lancé "
     "en administrateur : regarde la réponse « Les touches (tir, F8, F9, touche pour parler) "
     "ne marchent pas », plus bas."),
    ("Il y a trop de sons.",
     "Dans Réglages, onglet « Déclenchement », augmente « Temps minimum entre deux sons », ou "
     "baisse « Chance de jouer ». Au départ, un son part à chaque tir. Trop de sons peut agacer "
     "ton escouade : tu peux être signalé, rendu muet, ou exclu d'un serveur Hell Let Loose."),
    ("Je parle avec une touche (push-to-talk).",
     "Dans Réglages, onglet « Audio », règle « Touche pour parler » : l'appli la tiendra "
     "appuyée pendant le son."),
    ("Le haut de la fenêtre dit « Le son s'est arrêté ».",
     "Un casque ou un micro a été débranché. Rebranche-le, puis clique sur « Relancer le "
     "son »."),
    ("La musique de fond ne marche pas.",
     "Il faut Windows 11, et l'application (Spotify…) doit être lancée et jouer. La page "
     "« Ma voix » dit ce qui manque. Sous Windows 10, elle donne une autre solution."),
    (ADMIN_QUESTION,
     # (le même texte que le LISEZ-MOI)
     f"{LAPTOP_TIP} Si l'appli n'entend aucune de tes touches pendant que tu joues (ni tes "
     "tirs, ni F8), ton jeu est sans doute lancé en administrateur. Alors ta touche pour parler "
     "n'arrive pas non plus, ni au jeu ni à Discord. Dans ce cas seulement : ferme l'appli, "
     "puis relance-la avec un clic droit → « Exécuter en tant qu'administrateur ». Si Windows "
     "demande le mot de passe d'un autre compte (celui d'un parent), ne le fais pas : l'appli "
     "s'ouvrirait sans tes sons ni tes réglages."),
    ("J'ai perdu mes sons après la mise à jour.",
     "Rien n'est effacé. Dans Réglages, onglet « Appli », clique sur « " + TAKE_OLD_BUTTON
     + " » : l'appli retrouve l'ancien dossier et copie tes sons et tes réglages."),
    ("Je joue avec GeForce Now.",
     f"Tout marche pareil. Dans Windows, choisis « CABLE Output » comme micro : "
     f"{SOUND_SETTINGS} → Entrée. {GFN_MIC} Puis choisis ta nation sur l'Accueil : l'appli "
     "ne peut pas la deviner toute seule (sauf si tu règles l'onglet « Détection à l'écran », dans "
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
# nom de la touche « Couper tous les sons » dans Réglages (app.HOTKEY_LABELS["stop"])
STOP_KEY_NAME = "Couper tous les sons"


# beaucoup de portables n'ont pas de touche Pause : la touche donnée d'office ne marche pas chez eux
NO_PAUSE_KEY = "Pas de touche Pause sur ton clavier (souvent sur un portable) ? Choisis-en une autre."


def _pause_is(hotkeys: Any) -> str:
    """La touche Pause du clavier ne met PAS l'appli en pause : dit laquelle le fait."""
    key = hotkeys.get("toggle", "") if isinstance(hotkeys, dict) else ""
    key = key.strip() if isinstance(key, str) else ""
    if key and key.lower() != "pause":
        return f"Pour mettre l'appli en pause, c'est {key_label(key)}."
    return "Pour mettre l'appli en pause, c'est le bouton « Pause » en haut à droite de l'appli."


def stop_text(hotkeys: Any) -> str:
    """Comment couper un son de bouton (une musique…) en jeu, avec la touche vraiment réglée
    (Pause au départ : le moteur la donne au premier lancement)."""
    key = hotkeys.get("stop", "") if isinstance(hotkeys, dict) else ""
    key = key.strip().lower() if isinstance(key, str) else ""
    again = "Pour arrêter un bouton en jeu, rappuie sur sa touche."
    if key == "pause":
        # (la touche Pause ne met PAS l'appli en pause : on dit laquelle le fait)
        return (f"{again} La touche Pause du clavier (en haut à droite, souvent « Pause Attn ») "
                "coupe tous les sons d'un coup, comme « ⏹ Tout couper ». Tu peux la changer sur "
                f"la page Boutons, à côté de « Tout couper ». {NO_PAUSE_KEY} "
                + _pause_is(hotkeys))
    if key:
        return (f"{again} La touche {key_label(key)} coupe tous les sons d'un coup, comme "
                "« ⏹ Tout couper ». Tu peux la changer sur la page Boutons, à côté de « Tout "
                "couper ».")
    return (f"{again} « ⏹ Tout couper » arrête tous les sons. Pour tout couper en jeu, donne une "
            f"touche à « {STOP_KEY_NAME} » sur la page Boutons, à côté de « Tout couper » (ou "
            "dans Réglages, onglet « Raccourcis »).")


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
    "jour. Tu peux couper les deux dans Réglages, onglet « Appli ».",
    "Elle lit seulement ce que War Thunder donne lui-même sur ce PC : elle ne touche pas au "
    "jeu (ni sa mémoire, ni ses fichiers).",
    # (« plusieurs fois » et pas un nombre : la vitesse se règle)
    "L'écran : si tu crées un modèle d'image (« Détection à l'écran »), elle regarde ces coins "
    "de ton écran plusieurs fois par seconde. Sinon, elle ne prend une photo que quand tu le "
    "demandes (bouton « Mesurer sur la carte » de l'artillerie, ou ta touche « Photo de "
    "l'écran »). Elle n'envoie aucune photo.",
    "Tes sons et tes réglages sont dans le dossier de l'appli (bouton « Ouvrir le dossier de "
    "l'appli », en bas). Pour tout effacer : ferme l'appli, puis supprime ce dossier.",
]

# Les règles des jeux : rien n'est promis. Aucune règle de Gaijin, Team17, BattlEye ou Easy
# Anti-Cheat ne parle des soundboards (recherche du 23/12/2026). Pour Hell Let Loose, Team17 a
# banni des joueurs pour un calculateur d'artillerie affiché par-dessus le jeu (fil Steam de
# mai 2023, réponse du support : « permanent ban »).
RISK_TITLE = "Est-ce que je risque d'être banni ?"
RISK_TEXT = ("L'appli ne touche pas au jeu : elle ne lit pas sa mémoire et ne change aucun de ses "
             "fichiers. Elle n'appuie que sur ta touche pour parler. Mais ni Gaijin (War Thunder) "
             "ni Team17 (Hell Let Loose) ne l'ont approuvée : personne ne peut te promettre zéro "
             "risque.")
OVERLAY_WARNING = ("Attention : dans Hell Let Loose, des joueurs ont été bannis pour de bon à "
                   "cause d'un calculateur affiché par-dessus le jeu. Si tu ne veux prendre "
                   "aucun risque, n'allume pas cette mini-fenêtre : fais ton calcul dans "
                   "l'appli, avec Alt+Tab ou sur un autre écran.")
RISK_TIPS: list[str] = [
    "Le plus sûr : laisse l'appli reconnaître tes tirs avec ta « Touche de tir », sans "
    "« Détection à l'écran ».",
    "Dans Hell Let Loose, n'allume pas la mini-fenêtre d'artillerie par-dessus le jeu.",
    "Pas trop de sons : ton escouade peut te signaler ou te rendre muet.",
]

# raccourcis en haut de la page : (clé de la carte, texte du lien)
SECTIONS: list[tuple[str, str]] = [
    ("first", "La première fois"),
    ("problems", "Ça ne marche pas ?"),
    ("keys", "Les touches"),
    ("trust", "Ce que l'appli fait sur ton PC"),
    ("risk", "Risque de bannissement ?"),
]


class HelpPage(Page):
    key = "help"
    title = "Aide"
    icon = "❓"
    subtitle = "Les réponses à tes questions. Clique sur un sujet pour y aller."

    def build(self) -> None:
        app = self.app
        self.sections: dict[str, Any] = {}  # clé -> carte (pour show_section)

        # sommaire : la page est longue, les pannes sont tout en bas
        # (placé à la main, sur plusieurs lignes si la fenêtre est étroite : en « pack » côte à
        # côte, le dernier lien était coupé, « Risque de bannis… », dans la fenêtre de départ)
        jump = self._jump = ttk.Frame(self.body)
        jump.pack(fill="x", pady=(0, px(10)))
        self._jump_items: list[Any] = [ttk.Label(jump, text="Aller à :", style="Muted.TLabel")]
        self._jump_places: list[tuple[int, int]] = []
        self.section_links: dict[str, ttk.Button] = {}
        for key, text in SECTIONS:
            button = ttk.Button(jump, text=text, style="Link.TButton",
                                command=lambda key=key: self.show_section(key))
            self._jump_items.append(button)
            self.section_links[key] = button
        for widget in (jump, *self._jump_items):
            widget.bind("<Configure>", lambda _e: self._flow_jump(), add="+")
        self._flow_jump()

        card = self.card("Comment ça marche ?")
        self._text(card, "Quand tu tires, ton char recharge. À ce moment-là, l'appli joue un son "
                         "de ta nation dans ton micro : ceux qui t'entendent l'entendent aussi, "
                         "en plus de ta voix.")
        self._text(card, SQUAD_ONLY, muted=True, top=6)

        card = self.sections["first"] = self.card("La première fois : le faux micro")
        self._steps(card, [
            "Sur l'Accueil, clique sur « Installer VB-Cable » et suis les étapes, puis redémarre "
            "le PC. Ce « faux micro » reçoit ta voix et les sons de l'appli. "
            + NO_SOUND_AFTER_RESTART,
            (CABLE_WHERE, CABLE_PLACES),
            VOICES_ARRIVE + " Tu peux aussi enregistrer ta voix ou ajouter des bruitages "
            "(« ➕ Ajouter des bruitages » sur l'Accueil).",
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
            "tes sons, ou sur un bouton (« Sert à : Un bouton »). Ça ne marche que sous Windows.",
        ], top=8)
        self._text(card, "Ces enregistrements sont pour ton usage perso.", muted=True, top=6)
        self._link(card, "Ouvrir « Son du jeu »", "capture")

        card = self.card("Les effets (éditeur de son)")
        self._bullets(card, [
            "Tire les poignées sur le dessin du son pour garder le début et la fin, ou clique sur "
            "« Rogner tout seul ». « ▶ Écouter » : toi seul l'entends.",
            "« Mettre au bon niveau » met tous tes sons au même volume.",
            "« Effet » : des voix (« Voix : Radio du char », « Voix : Mégaphone »…) ou des scènes "
            "(« Scène : Coup de canon », « Scène : Film de guerre »…). « Force » dose l'effet. "
            "« ▶ Écouter » joue le son avec l'effet ; « Écouter sans l'effet » fait entendre ta "
            "voix d'origine pour comparer.",
            "« Autre version » : la même scène avec d'autres bruits autour de ta voix.",
            "Le volume monte jusqu'à 150 %.",
            "« Ranger » : le nom, « Sert à » (« Rechargement », « Canon prêt » ou « Un bouton "
            "(page Boutons) ») et la nation. Puis « Enregistrer ».",
            "Si tu fermes sans enregistrer, l'appli te demande avant de jeter ton son.",
        ])

        card = self.card("Les boutons")
        self._text(card, "Des sons libres, lancés d'un clic ou d'une touche, quand tu veux : un "
                         "rire, un cri, une musique… Ils partent dans ton micro, même en pause.")
        self._bullets(card, [
            "« ➕ Nouveau bouton » : choisis un fichier, enregistre ta voix, fabrique un "
            "bruitage ou prends une réplique du son du jeu (« Depuis le son du jeu »).",
            "Sur chaque bouton : « Touche » pour le lancer en jeu (clique sur « Choisir… », puis "
            "appuie sur la touche), « Volume », « ✏ Modifier » et « Enlever ».",
            "Dans « ✏ Modifier », « ◀ Avant » et « Après ▶ » changent la place du bouton.",
        ], top=8)
        self._stop_text = self._text(card, "", top=6)  # rempli par _refresh_keys (la touche)
        self._link(card, "Ouvrir « Boutons »", "pads")

        card = self.card("Ma voix : radio et musique")
        self._bullets(card, [
            "« Parler comme dans une radio » : ta voix grésille comme une radio de char. Règle "
            "« Force de l'effet » et « Grésillement », puis « M'écouter 5 secondes » pour "
            "t'entendre (toi seul).",
            "« Mettre le son d'une application derrière ma voix » : choisis l'« Application » "
            "(Spotify…) et son « Volume ». Ceux qui t'entendent entendent aussi la musique. "
            "Si tu la baisses dans Spotify ou dans Windows, elle baisse aussi pour eux : règle "
            "plutôt « Volume » sur la page Ma voix. "
            "Elle baisse toute seule quand tu parles et pendant un son (« De combien » règle "
            "la baisse). Il faut Windows 11 (sous Windows 10, la page donne une autre solution).",
            "Pour que ça marche, « Envoyer ma voix dans le faux micro » doit être allumé "
            "(Réglages, onglet « Audio »).",
        ])
        self._link(card, "Ouvrir « Ma voix »", "voice")

        card = self.card("Artillerie (Hell Let Loose)")
        self._text(card, "Un calcul de tir pour un autre jeu, Hell Let Loose. Il n'a rien à voir "
                         "avec les sons : tu donnes une distance, il te donne le nombre à régler "
                         "sur ton viseur.")
        self._bullets(card, [
            "Choisis « Faction » et « Pièce », puis tape la « Distance de la cible ». Canadiens "
            "(Juno Beach) et Afrikakorps (cartes d'Afrique) sont dans la liste des factions.",
            "Par cases : ajoute toujours une sous-case, et si possible deux (exemple : E5-7-3). "
            "Sans elles, la distance peut être fausse de plus de 100 m.",
            "« Mesurer sur la carte » (ou ta touche en jeu, carte ouverte, à choisir dans la page "
            "Artillerie : aucune au départ) : l'appli prend une photo de "
            "ton écran, tu cliques sur ta pièce, puis sur la cible. L'appli ne lit pas le ping "
            "toute seule : tu cliques dessus. Le jeu doit être en « fenêtré sans bordure ».",
            "« Garder le résultat au-dessus du jeu » montre une mini-fenêtre par-dessus le jeu "
            "(jeu en fenêtré sans bordure). " + OVERLAY_WARNING + " Pour l'allumer, il faut "
            "cliquer sur « Allumer quand même » : Entrée ne suffit pas.",
            "Les chiffres viennent de calculateurs de la communauté : vérifie-les en jeu.",
        ], top=8)
        self._link(card, "Ouvrir « Artillerie »", "artillery")

        card = self.sections["keys"] = self.card("Les touches")
        self._keys_box = ttk.Frame(card.body)
        self._keys_box.pack(fill="x")
        self._text(card, "Elles marchent même quand le jeu est au premier plan (sauf si le jeu "
                         "est lancé en administrateur : voir « Ça ne marche pas ? »). Sur un "
                         "ordinateur portable, appuie aussi sur Fn. Tu peux les changer dans "
                         "Réglages, onglet « Raccourcis ». " + CHORD_TIP, muted=True, top=8)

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

        card = self.sections["risk"] = self.card(RISK_TITLE)
        self._text(card, RISK_TEXT)
        self._bullets(card, RISK_TIPS, top=8)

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

    def _steps(self, card: Any, steps: list[str | tuple[str, list[str]]]) -> None:
        """Étapes numérotées ; une étape ``(texte, [puces])`` a ses puces juste en dessous."""
        for i, step in enumerate(steps, 1):
            text, items = step if isinstance(step, tuple) else (step, [])
            row = ttk.Frame(card.body)
            row.pack(fill="x", pady=(px(8) if i > 1 else 0, 0))
            ttk.Label(row, text=str(i), style="Accent.TLabel", width=2).pack(side="left", anchor="n")
            column = ttk.Frame(row)
            column.pack(side="left", fill="x", expand=True)
            WrapLabel(column, text=text).pack(fill="x")
            for item in items:
                line = ttk.Frame(column)
                line.pack(fill="x", pady=(px(4), 0))
                ttk.Label(line, text="•", style="Muted.TLabel", width=2).pack(side="left",
                                                                            anchor="n")
                WrapLabel(line, text=item).pack(side="left", fill="x", expand=True)

    def _bullets(self, card: Any, items: list[str], *, top: int = 0) -> None:
        for i, text in enumerate(items):
            row = ttk.Frame(card.body)
            row.pack(fill="x", pady=(px(6) if i else px(top), 0))
            ttk.Label(row, text="•", style="Muted.TLabel", width=2).pack(side="left", anchor="n")
            WrapLabel(row, text=text).pack(side="left", fill="x", expand=True)

    def _flow_jump(self) -> None:
        """Range les liens du sommaire en lignes : un lien qui ne tient plus passe à la ligne
        (sous le premier lien), jamais coupé."""
        width = self._jump.winfo_width()
        gap = px(10)
        first = self._jump_items[0].winfo_reqwidth() + gap  # début des lignes suivantes
        lines: list[list[tuple[Any, int]]] = [[]]  # [[(widget, x)]]
        x = 0
        for i, item in enumerate(self._jump_items):
            w = item.winfo_reqwidth()
            if i > 1 and width > 1 and x + gap + w > width:
                lines.append([])
                x = first if first + w <= width else 0
            elif i:
                x += gap
            lines[-1].append((item, x))
            x += w
        places: list[tuple[int, int]] = []
        y = 0
        for n, line in enumerate(lines):
            y += px(2) if n else 0
            height = max(item.winfo_reqheight() for item, _ in line)
            # centrés dans la ligne, comme « Aller à : » à côté des liens avant
            places += [(x, y + (height - item.winfo_reqheight()) // 2) for item, x in line]
            y += height
        if places == self._jump_places:
            return
        self._jump_places = places
        for item, (x, top) in zip(self._jump_items, places):
            item.place(x=x, y=top)
        self._jump.configure(height=y)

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
                 "puis tu les ranges avec tes sons. Ça marche aussi avec GeForce Now. Allume "
                 "d'abord l'écoute dans « Son du jeu » (sinon le premier appui l'allume "
                 "seulement).")
        for label, answer in self._answers:
            label.configure(text=with_keys(answer, hotkeys))
        self._stop_text.configure(text=stop_text(hotkeys))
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
