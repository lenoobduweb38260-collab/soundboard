"""Page « Son du jeu » (provisoire : sera remplacée)."""

from __future__ import annotations

from wt_soundboard.ui.pages.base import SoonPage


class CapturePage(SoonPage):
    key = "capture"
    title = "Son du jeu"
    icon = "🎧"
    soon = "Ici tu pourras garder les répliques que joue ton PC, puis les rogner et les ranger."
