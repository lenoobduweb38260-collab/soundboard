"""Page « Accueil » (provisoire : sera remplacée)."""

from __future__ import annotations

from wt_soundboard.ui.pages.base import SoonPage


class HomePage(SoonPage):
    key = "home"
    title = "Accueil"
    icon = "🏠"
    soon = "La liste de contrôle arrive ici : faux micro, sons, nation, et l'état en jeu."
