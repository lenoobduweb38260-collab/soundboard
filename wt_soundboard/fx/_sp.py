"""Accès paresseux à scipy : rien n'est importé tant qu'aucun effet n'est calculé.

Les modules d'effets écrivent `signal.butter(...)` comme avant ; scipy ne se charge qu'au premier
appel. Les `import` sont de vraies instructions (dans des fonctions) pour que PyInstaller les voie.
"""
from __future__ import annotations

import threading
from typing import Any

_lock = threading.Lock()
_state: bool | None = None            # None : pas encore essayé ; True : chargé ; False : ne se charge pas
_error: BaseException | None = None   # pourquoi scipy ne se charge pas (pour le journal)


def available() -> bool:
    """Vrai si scipy est installé et n'a pas déjà refusé de se charger. Ne le charge pas (on cherche
    seulement où il se trouve) : la vraie réponse vient de `load()`, au premier calcul."""
    import importlib.util
    import sys

    if _state is not None:
        return _state
    if sys.modules.get("scipy") is not None:
        return True
    try:
        return importlib.util.find_spec("scipy") is not None
    except (ImportError, ValueError):
        return False


def load() -> None:
    """Charge vraiment scipy et fait un calcul minuscule avec. Un scipy installé peut ne pas se charger
    (morceau manquant dans l'exe, DLL absente) : on lève alors ImportError, et l'échec est retenu
    (`available()` rend False ensuite, sans réessayer à chaque appel)."""
    global _state, _error
    if _state:
        return
    with _lock:
        if _state is None:
            try:
                import scipy.ndimage
                import scipy.signal

                sos = scipy.signal.butter(2, 0.5, output="sos")
                scipy.signal.sosfilt(sos, [0.0, 1.0])
                scipy.ndimage.minimum_filter1d([0.0, 1.0], size=2)
                _state = True
            except Exception as e:           # ImportError, OSError (DLL)… : tout veut dire « pas utilisable »
                _state, _error = False, e
    if not _state:
        raise ImportError("scipy ne se charge pas") from _error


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
