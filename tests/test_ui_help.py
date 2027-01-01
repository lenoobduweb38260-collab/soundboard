"""Essais de la page « Aide ». À lancer avec un écran :

    xvfb-run -a -s "-screen 0 1700x1200x24" python -m pytest -q tests/test_ui_help.py

Sans écran (ou sans sv-ttk), tout le fichier est sauté.
"""

from __future__ import annotations

import time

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

from wt_soundboard.ui import app as app_mod  # noqa: E402
from wt_soundboard.ui import widgets  # noqa: E402
from wt_soundboard.ui.pages import help as help_mod  # noqa: E402
from wt_soundboard.ui.pages import home  # noqa: E402


def pump(app, seconds: float = 0.2) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.update()
        time.sleep(0.005)


@pytest.fixture
def app(tmp_path):
    a = app_mod.App(tmp_path, network=False, listen=False)
    a.geometry("1062x713+0+0")
    pump(a, 0.15)
    yield a
    widgets.Dialog.auto = None
    end = time.monotonic() + 60
    while a._bg_threads and time.monotonic() < end:
        a.update()
        time.sleep(0.005)
    errors = list(a.errors)
    a.close()
    assert errors == []


@pytest.fixture
def page(app):
    app.show_page("help")
    pump(app, 0.3)
    return app.pages["help"]


def texts_of(widget) -> list[str]:
    found: list[str] = []
    for child in widget.winfo_children():
        try:
            text = str(child.cget("text")).replace("\u00a0", " ")
        except tk.TclError:
            text = ""
        if text:
            found.append(text)
        found.extend(texts_of(child))
    return found


def blob_of(widget) -> str:
    return " ".join(texts_of(widget))


# ---------------------------------------------------------------- sommaire
def test_summary_leads_to_the_ban_question(app, page):
    """« Est-ce que je risque d'être banni ? » avait sa carte, mais aucun lien n'y menait :
    il fallait faire défiler 9 écrans (UI-PAGES-REGLAGES-2)."""
    assert "risk" in page.section_links
    assert "quelques minutes" not in page.subtitle  # la page est longue : on ne le promet pas
    page.scroller.scroll_to_top()
    page.section_links["risk"].invoke()
    pump(app, 0.2)
    top = page.scroller.canvas.winfo_rooty()
    bottom = top + page.scroller.canvas.winfo_height()
    card = page.sections["risk"]
    assert page.scroller.position() > 0.5
    assert top - 2 <= card.winfo_rooty() < bottom


def _summary_is_whole(app, page) -> int:
    """Aucun lien du sommaire n'est coupé ni ne dépasse ; rend le nombre de lignes."""
    right = page.body.winfo_rootx() + page.body.winfo_width()
    links = list(page.section_links.values())
    for link in links:
        assert link.winfo_ismapped(), link.cget("text")
        assert link.winfo_width() >= link.winfo_reqwidth(), link.cget("text")  # pas rogné
        assert link.winfo_rootx() + link.winfo_width() <= right, link.cget("text")
    return len({link.winfo_rooty() for link in links})


def test_summary_links_are_never_cut(app, page):
    """En « pack » côte à côte, le 5e lien était rogné (« Risque de bannis… ») dans la fenêtre
    de départ, et coupé de moitié dans la plus petite : il passe maintenant à la ligne."""
    page.scroller.scroll_to_top()
    pump(app, 0.2)
    _summary_is_whole(app, page)
    app.geometry("700x640+0+0")  # plus étroit que la fenêtre la plus petite permise
    pump(app, 0.4)
    assert _summary_is_whole(app, page) >= 2
    height = page._jump.winfo_height()
    assert height >= 2 * page.section_links["risk"].winfo_reqheight()
    # et « Comment ça marche ? » commence bien sous le sommaire, sans le recouvrir
    below = page._jump.winfo_rooty() + height
    assert all(card.winfo_rooty() >= below for card in page.sections.values())
    app.geometry("1400x713+0+0")  # plus large : de nouveau une seule ligne
    pump(app, 0.4)
    assert _summary_is_whole(app, page) == 1


# ---------------------------------------------------------------- les touches
def test_keys_list_every_key_the_app_listens_to(app, page):
    """F7 (photo de l'écran) est réglée d'office : elle était absente de « Les touches », et la
    phrase « (artillerie, F7) » était écrite en dur (UI-PAGES-REGLAGES-3)."""
    rows = texts_of(page._keys_box)
    assert "F7" in rows and "prendre une photo de l'écran (Détection à l'écran)" in rows
    assert "saisie rapide de la distance (artillerie)" in rows
    names = [name for name, _ in help_mod.KEYS]
    assert set(app_mod.HOTKEY_LABELS) <= set(names)
    assert {"arty_map", "arty_quick"} <= set(names)
    assert not any("F7" in line for line in help_mod.TRUST)
    assert any("ta touche « Photo de l'écran »" in line for line in help_mod.TRUST)
    # une touche changée est montrée telle quelle
    app.cfg["hotkeys"] = {**app.cfg["hotkeys"], "capture": "f2"}
    page._refresh_keys()
    rows = texts_of(page._keys_box)
    assert "F2" in rows and "F7" not in rows


def test_pause_key_is_not_the_app_pause(app, page):
    """La touche Pause du clavier coupe les sons, elle ne met pas l'appli en pause : l'Aide le dit
    et donne la vraie touche de pause (REGR-EDITEUR-BOUTONS-5)."""
    paused = help_mod.stop_text({"stop": "pause", "toggle": "f9"})
    assert paused.endswith("Pour mettre l'appli en pause, c'est F9.")
    assert help_mod.stop_text({"stop": "pause", "toggle": "f4"}).endswith(
        "Pour mettre l'appli en pause, c'est F4.")
    assert "bouton « Pause » en haut à droite de l'appli" in help_mod.stop_text(
        {"stop": "pause", "toggle": ""})
    assert "pause, c'est" not in help_mod.stop_text({"stop": "f11", "toggle": "f9"})
    assert app.cfg["hotkeys"]["stop"] == "pause"  # donnée au premier lancement
    assert "Pour mettre l'appli en pause, c'est F9." in str(page._stop_text.cget("text"))
    assert "couper tous les sons (ce n'est pas la pause)" in texts_of(page._keys_box)


# ---------------------------------------------------------------- la première fois
def test_first_time_says_where_to_choose_cable_output(app, page):
    """« Où choisir « CABLE Output » ? » menait à un texte qui ne disait pas où : ni le menu de
    Discord, ni Ctrl+G pour GeForce Now (UI-PREMIER-LANCEMENT-3). Les voix toutes prêtes
    arrivent seules (UI-PREMIER-LANCEMENT-4). Après le redémarrage, le PC peut sembler muet
    (UI-PREMIER-LANCEMENT-5)."""
    blob = blob_of(page.sections["first"])
    assert help_mod.CABLE_WHERE in blob
    assert "Discord : Paramètres (la roue dentée, en bas à gauche) → Voix et vidéo → " \
           "Périphérique d'entrée." in blob
    assert "appuie sur Ctrl+G pour vérifier que le micro de GeForce Now est allumé" in blob
    assert home.SOUND_SETTINGS + " → Entrée" in blob
    for place in help_mod.CABLE_PLACES:
        assert place in blob  # une ligne par endroit
    assert "Si ton PC n'a plus de son, c'est normal : l'appli te montre où remettre ton " \
           "casque." in blob
    assert "Les voix toutes prêtes arrivent toutes seules au premier lancement" in blob
    assert f"« {home.VOICES_TEXT} »" in blob


# ---------------------------------------------------------------- éditeur, boutons
def test_editor_and_pads_texts(app, page):
    """Textes de l'éditeur et des boutons : « Écouter sans l'effet » (UI-PAGES-SONS-2), « Un
    bouton (page Boutons) » au lieu de « Bouton de soundboard » (UI-PAGES-SONS-4), une réplique
    du son du jeu sur un bouton (UI-PAGES-SONS-9)."""
    blob = blob_of(page)
    assert "« Écouter sans l'effet » fait entendre ta voix d'origine pour comparer." in blob
    assert "« Écouter avec l'effet »" not in blob
    assert "« Un bouton (page Boutons) »" in blob
    assert "de soundboard" not in blob.lower()
    assert "prends une réplique du son du jeu (« Depuis le son du jeu »)" in blob
    assert "ou sur un bouton (« Sert à : Un bouton »)" in blob
    # aucun emoji lent à mesurer (l'Aide est construite au lancement)
    assert not [t for t in texts_of(page) if any(ord(c) > 0xFFFF for c in t)]
    assert "Réglages, onglet « Appli »" in blob  # où couper les voix et les mises à jour
