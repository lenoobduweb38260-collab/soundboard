"""Les pages de l'appli, dans l'ordre de la barre latérale.

Chaque module ``ui/pages/<clé>.py`` fournit UNE classe qui hérite de ``base.Page`` :

    home.HomePage · sounds.SoundsPage · capture.CapturePage · pads.PadsPage ·
    voice.VoicePage · artillery.ArtilleryPage · settings.SettingsPage · help.HelpPage
"""

from __future__ import annotations

import logging

from wt_soundboard.ui.pages.base import ErrorPage, Page

log = logging.getLogger(__name__)

# (clé, libellé de la barre latérale, symbole). Symboles du plan de base d'Unicode seulement :
# un emoji « double » (🎧, 🎙…) visible au démarrage fait parcourir à Tk toutes les polices du PC
# (1,2 s au premier lancement après le démarrage de Windows, mesuré).
NAV: list[tuple[str, str, str]] = [
    ("home", "Accueil", "⌂"),
    ("sounds", "Mes sons", "♪"),
    ("capture", "Son du jeu", "☊"),
    ("pads", "Boutons", "⌨"),
    ("voice", "Ma voix", "●"),
    ("artillery", "Artillerie", "◎"),
    ("settings", "Réglages", "⚙"),
    ("help", "Aide", "❓"),
]


def _import(key: str) -> type[Page]:
    # imports écrits en toutes lettres : l'outil qui fabrique le .exe doit les voir
    if key == "home":
        from wt_soundboard.ui.pages.home import HomePage as cls
    elif key == "sounds":
        from wt_soundboard.ui.pages.sounds import SoundsPage as cls
    elif key == "capture":
        from wt_soundboard.ui.pages.capture import CapturePage as cls
    elif key == "pads":
        from wt_soundboard.ui.pages.pads import PadsPage as cls
    elif key == "voice":
        from wt_soundboard.ui.pages.voice import VoicePage as cls
    elif key == "artillery":
        from wt_soundboard.ui.pages.artillery import ArtilleryPage as cls
    elif key == "settings":
        from wt_soundboard.ui.pages.settings import SettingsPage as cls
    elif key == "help":
        from wt_soundboard.ui.pages.help import HelpPage as cls
    else:
        raise KeyError(key)
    return cls


def error_page(key: str, title: str, detail: str) -> type[Page]:
    """Classe de remplacement pour une page qui ne s'ouvre pas."""
    return type("ErrorPage_" + key, (ErrorPage,), {"key": key, "title": title, "detail": detail})


def page_class(key: str, title: str = "") -> type[Page]:
    """Classe de la page ``key`` ; une page de remplacement si son module ne se charge pas."""
    try:
        cls = _import(key)
        if not (isinstance(cls, type) and issubclass(cls, Page)):
            raise TypeError(f"{cls!r} n'hérite pas de Page")
        return cls
    except Exception as exc:  # noqa: BLE001 - une page cassée ne doit pas empêcher l'appli de s'ouvrir
        log.exception("La page %s ne se charge pas", key)
        return error_page(key, title or key, f"{type(exc).__name__} : {exc}")
