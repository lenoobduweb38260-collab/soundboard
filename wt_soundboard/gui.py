"""Passerelle vers la nouvelle interface (``wt_soundboard.ui``).

``run.py`` et ``python -m wt_soundboard`` appellent ``gui.main``. L'ancienne interface (v1) a été
entièrement portée dans ``wt_soundboard/ui/`` puis supprimée.
"""

from __future__ import annotations

from wt_soundboard.ui.app import App, main

__all__ = ["App", "main"]

if __name__ == "__main__":
    main()
