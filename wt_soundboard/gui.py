"""Passerelle vers la nouvelle interface (``wt_soundboard.ui``).

``run.py`` et ``python -m wt_soundboard`` appellent ``gui.main``. L'ancienne interface est gardée
telle quelle dans ``gui_v1.py`` (pour porter ce qui reste : sélecteur de zone, réglages).
"""

from __future__ import annotations

from wt_soundboard.ui.app import App, main

__all__ = ["App", "main"]

if __name__ == "__main__":
    main()
