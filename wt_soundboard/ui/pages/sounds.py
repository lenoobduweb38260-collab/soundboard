"""Page « Mes sons » (provisoire : sera remplacée)."""

from __future__ import annotations

from wt_soundboard.ui.pages.base import SoonPage


class SoundsPage(SoonPage):
    key = "sounds"
    title = "Mes sons"
    icon = "🎵"
    soon = "Ici tu pourras enregistrer ta voix, ajouter des fichiers et régler chaque son."
