"""Essais des composants communs de l'interface (ui/widgets.py) : fenêtres, choix de touche,
vumètre, choix de la nation. À lancer avec un écran : ``xvfb-run -a pytest tests/test_ui_widgets.py``.
"""

from __future__ import annotations

import time
import types

import pytest

tk = pytest.importorskip("tkinter")
pytest.importorskip("sv_ttk")


def _has_display() -> bool:
    try:
        root = tk.Tk()
    except tk.TclError:
        return False
    root.destroy()
    return True


if not _has_display():
    pytest.skip("pas d'écran : essais de l'interface sautés", allow_module_level=True)

from wt_soundboard import inputs  # noqa: E402
from wt_soundboard.ui import app as app_mod  # noqa: E402
from wt_soundboard.ui import widgets  # noqa: E402


def pump(app, seconds: float = 0.2) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.update()
        time.sleep(0.005)


def wait_for(app, condition, timeout: float = 5.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        app.update()
        if condition():
            return True
        time.sleep(0.005)
    return False


@pytest.fixture
def app(tmp_path):
    application = app_mod.App(tmp_path, network=False, listen=False, strict_threads=True)
    application.geometry("+0+0")
    pump(application, 0.15)
    yield application
    widgets.Dialog.auto = None
    assert wait_for(application, lambda: not application._bg_threads, 60.0)
    errors = list(application.errors)
    application.close()
    assert application.live_threads() == []
    assert errors == []


@pytest.fixture
def box(app):
    """Une petite fenêtre où poser les composants essayés (la fenêtre de l'appli est en grille)."""
    window = tk.Toplevel(app)
    window.geometry("+40+40")
    yield window
    window.destroy()


def _geometry_xy(window) -> tuple[int, int]:
    _size, x, y = window.wm_geometry().split("+")
    return int(x), int(y)


# ---------------------------------------------------------------- fenêtres (PARCOURS-2)
def test_dialog_stays_above_the_taskbar_counting_its_title_bar(app, monkeypatch):
    """« Nouveau modèle d'image » en 1920×1080 : centrée sur l'appli, la fenêtre passait sous la
    barre des tâches (bornée par l'écran entier, barre de titre oubliée) : boutons invisibles."""
    app.update_idletasks()
    dlg = widgets.Dialog(app, "Grande fenêtre", modal=False)
    tk.Frame(dlg.body, width=300, height=500).pack()
    dlg.add_button("Enregistrer", lambda: dlg.close("ok"))
    dlg.update_idletasks()
    h = dlg.winfo_reqheight()
    centered = app.winfo_rooty() + (app.winfo_height() - h) // 3
    # la zone de travail s'arrête juste sous le bas du contenu centré : sans compter la barre de
    # titre (30 px), les boutons du bas passeraient dessous
    bottom = centered + h + 10
    monkeypatch.setattr(widgets, "work_area", lambda _w: (0, 0, 4000, bottom))
    monkeypatch.setattr(widgets, "frame_extra", lambda _w: (16, 30))
    dlg.show()
    dlg.update_idletasks()
    x, y = _geometry_xy(dlg)
    assert y + h + 30 <= bottom  # le cadre entier (barre de titre comprise) est au-dessus
    assert y >= 0
    assert (x, y) == dlg._place()
    dlg.close()


def test_dialog_never_goes_above_or_left_of_the_work_area(app, monkeypatch):
    """Barre des tâches en haut ou à gauche, ou fenêtre plus haute que la place : le haut de la
    fenêtre (sa barre de titre) reste visible ; le reste se fait défiler par la fenêtre elle-même."""
    dlg = widgets.Dialog(app, "Très grande", modal=False)
    tk.Frame(dlg.body, width=300, height=900).pack()
    dlg.update_idletasks()
    monkeypatch.setattr(widgets, "work_area", lambda _w: (5000, 60, 5800, 700))
    monkeypatch.setattr(widgets, "frame_extra", lambda _w: (16, 30))
    x, y = dlg._place()
    assert y == 60 and x == 5000
    dlg.close()


def test_work_area_and_frame_have_sane_values(app):
    left, top, right, bottom = widgets.work_area(app)
    assert right - left >= 200 and bottom - top >= 200
    assert bottom <= app.winfo_screenheight() + 1
    extra_w, extra_h = widgets.frame_extra(app)
    assert extra_w >= 0 and 0 < extra_h < 200
