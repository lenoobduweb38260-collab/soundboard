"""Accès paresseux à scipy : rien n'est importé tant qu'aucun effet n'est calculé.

Les modules d'effets écrivent `signal.butter(...)` comme avant ; scipy ne se charge qu'au premier
appel. Les `import` sont de vraies instructions (dans des fonctions) pour que PyInstaller les voie.
"""
from __future__ import annotations

from typing import Any


def available() -> bool:
    """Vrai si scipy est installé. Ne le charge pas (on cherche seulement où il se trouve)."""
    import importlib.util
    import sys

    if "scipy" in sys.modules:
        return True
    try:
        return importlib.util.find_spec("scipy") is not None
    except (ImportError, ValueError):
        return False


class _Signal:
    """Remplaçant de `scipy.signal` : charge le vrai module à la première utilisation."""

    def __getattr__(self, name: str) -> Any:
        from scipy import signal as _signal

        value = getattr(_signal, name)
        setattr(self, name, value)          # les accès suivants ne repassent plus par ici
        return value


signal = _Signal()


def maximum_filter1d(*args: Any, **kwargs: Any) -> Any:
    from scipy.ndimage import maximum_filter1d as _f

    return _f(*args, **kwargs)


def minimum_filter1d(*args: Any, **kwargs: Any) -> Any:
    from scipy.ndimage import minimum_filter1d as _f

    return _f(*args, **kwargs)


def uniform_filter1d(*args: Any, **kwargs: Any) -> Any:
    from scipy.ndimage import uniform_filter1d as _f

    return _f(*args, **kwargs)
