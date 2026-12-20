"""Page « Réglages » (provisoire : sera remplacée)."""

from __future__ import annotations

from wt_soundboard.ui.pages.base import SoonPage


class SettingsPage(SoonPage):
    key = "settings"
    title = "Réglages"
    icon = "⚙"
    soon = "Ici tu trouveras les réglages : son, déclenchement, raccourcis, appli."
