"""Page « Ma voix » (provisoire : sera remplacée)."""

from __future__ import annotations

from wt_soundboard.ui.pages.base import SoonPage


class VoicePage(SoonPage):
    key = "voice"
    title = "Ma voix"
    icon = "🎙"
    soon = "Ici tu pourras parler comme dans une radio et mettre de la musique derrière ta voix."
