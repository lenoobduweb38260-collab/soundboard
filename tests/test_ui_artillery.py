"""Essais de la page « Artillerie », de la fenêtre « Mesurer sur la carte » et de la mini-fenêtre.

Sous Xvfb (sautés sans écran). Aucun matériel : la photo de l'écran et les appels Windows sont
remplacés par de faux objets.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import numpy as np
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
    pytest.skip("pas d'écran", allow_module_level=True)

from wt_soundboard import artillery  # noqa: E402
from wt_soundboard.ui import app as app_mod  # noqa: E402
from wt_soundboard.ui import overlay as overlay_mod  # noqa: E402
from wt_soundboard.ui import flags as flags_mod  # noqa: E402
from wt_soundboard.ui import theme, widgets  # noqa: E402
from wt_soundboard.ui.dialogs import mapmeasure  # noqa: E402
from wt_soundboard.ui.pages import artillery as page_mod  # noqa: E402

SCREEN = (800, 600)  # taille de la fausse photo d'écran
SIDE = 90  # côté d'une case sur la fausse carte, en pixels


def pump(app, seconds: float = 0.2) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.update()
        time.sleep(0.005)


def pump_until(app, condition, seconds: float = 5.0) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.update()
        if condition():
            return True
        time.sleep(0.005)
    return False


def _close(a) -> None:
    widgets.Dialog.auto = None
    end = time.monotonic() + 60  # fin des fils de fond du démarrage
    while a._bg_threads and time.monotonic() < end:
        a.update()
        time.sleep(0.005)
    errors, violations = list(a.errors), list(a.thread_violations)
    a.close()
    assert a.live_threads() == [] and errors == [] and violations == []


@pytest.fixture(autouse=True)
def overlay_answer():
    """Avertissement de la mini-fenêtre : « Allumer quand même » sauf si l'essai dit autre chose.

    ``asked`` : les avertissements montrés (texte complet). ``answer[0]`` : True = allumer.
    """
    asked: list[str] = []
    answer = [True]

    def reply(dlg) -> None:
        if dlg.title() != page_mod.OVERLAY_RISK_TITLE:
            return
        texts = [str(w.cget("text")) for w in dlg.body.winfo_children() if w.winfo_class() == "TLabel"]
        buttons = [str(b.cget("text")) for b in dlg.buttons.winfo_children()]
        asked.append(" ".join(texts) + " | " + " / ".join(buttons))
        dlg.close(True) if answer[0] else dlg.cancel()

    widgets.Dialog.auto = reply
    yield type("Answer", (), {"asked": asked, "answer": answer})
    widgets.Dialog.auto = None


@pytest.fixture
def app(tmp_path):
    a = app_mod.App(tmp_path, network=False, listen=False, strict_threads=True)
    a.geometry("+0+0")
    pump(a, 0.15)
    yield a
    _close(a)


@pytest.fixture
def page(app):
    app.show_page("artillery")
    pump(app, 0.2)
    return app.pages["artillery"]


def fake_image(size: tuple[int, int] = SCREEN) -> np.ndarray:
    image = np.zeros((size[1], size[0], 3), np.uint8)
    image[:] = (60, 90, 70)
    return image


@pytest.fixture
def fake_grab(monkeypatch):
    """Remplace la photo de l'écran. ``calls`` : les numéros d'écran demandés."""
    calls: list[int] = []

    def grab(monitor_index: int = 1):
        calls.append(monitor_index)
        assert threading.current_thread() is not threading.main_thread()
        return fake_image(), (0, 0, *SCREEN)

    monkeypatch.setattr(mapmeasure, "grab_screen", grab)
    return calls


def shown(widget) -> bool:
    return bool(widget.winfo_manager())


def text_of(widget) -> str:
    return str(widget.cget("text")).replace("\u00a0", " ").replace("\u202f", " ")


def open_measure(app, page, *, button=None):
    (button or page.map_button).invoke()
    assert pump_until(app, lambda: page.measure is not None), "la fenêtre de mesure ne s'ouvre pas"
    pump(app, 0.1)
    return page.measure


def draw_scale(measure, length: int = SIDE, x: int = 100, y: int = 300) -> None:
    measure.press(x, y)
    measure.drag(x + length // 2, y + 2)
    measure.release(x + length, y + 3)  # un peu de travers : le trait est redressé


# ============================================================================ la page
def test_page_builds_with_defaults(app, page):
    assert isinstance(page, page_mod.ArtilleryPage)
    assert page.title == "Artillerie" and app.errors == []
    assert app.cfg["arty_gun"] == "fixe_us" and app.cfg["arty_distance"] == 400
    assert app.cfg["hotkeys"]["arty_map"] == "" and app.cfg["hotkeys"]["arty_quick"] == ""
    assert "arty_map" in app.hotkey_labels and "arty_quick" in app.hotkey_labels
    assert text_of(page.mil_label) == str(artillery.solve("fixe_us", 400).mil_rounded) == "907"
    assert shown(page.unit_label) and not shown(page.message_label)
    assert not shown(page.spa_box)  # pas de pente ni de hauteur pour une pièce fixe
    assert text_of(page.result_card.title_label) == page_mod.RESULT_TITLE
    assert page.overlay is None and page.measure is None


def test_main_texts_say_the_honest_things(app, page):
    def all_text(widget) -> str:
        parts = []
        for child in widget.winfo_children():
            try:
                parts.append(str(child.cget("text")))
            except tk.TclError:
                pass
            parts.append(all_text(child))
        return " ".join(parts).replace("\u00a0", " ")

    text = all_text(page.body)
    assert "L'appli ne lit pas le ping toute seule : tu cliques dessus." in text
    assert "fenêtré sans bordure" in text
    assert "Hell Let Loose" in text and "rien n'a été vérifié dans le jeu" in text
    # la mini-fenêtre : le risque de bannissement est écrit sur sa carte, sans rien inventer
    assert "des joueurs ont été bannis pour toujours" in text
    assert "laisse cette mini-fenêtre éteinte" in text and "Alt+Tab" in text
    assert "interdit par Team17" not in text
    assert "elle n'appuie sur aucune touche" in text
    # « changer de place si je suis seul » : pas fait, et on dit pourquoi (pas un oubli)
    assert "Seul à la pièce ? L'appli ne change pas de place pour toi" in text
    assert "le jeu peut interdire qu'un programme appuie sur les touches" in text
    assert artillery.SOURCE_SHORT.replace("\u00a0", " ")[:40] in text
    for word in ("licence", "patch", "Recoupement", "wagner"):  # le détail reste dans le code
        assert word not in text, word
    for word in ("WASAPI", "loopback", "buffer", "template", "latence"):
        assert word not in text


def test_every_gun_can_be_chosen_with_the_two_lists(app, page):
    labels = list(page.faction_box.cget("values"))
    assert labels == list(artillery.FACTIONS.values())
    assert "Canada" in labels and "Afrikakorps (Afrique)" in labels
    seen = set()
    for faction, label in artillery.FACTIONS.items():
        page.faction_box.set(label)
        page.faction_box.event_generate("<<ComboboxSelected>>")
        pump(app, 0.03)
        guns = [g for g in artillery.GUNS.values() if g.faction == faction]
        assert page.gun().key == guns[0].key and guns[0].kind == "fixe"
        pieces = list(page.piece_box.cget("values"))
        assert len(pieces) == len(guns) == len(set(pieces))
        for gun, piece in zip(guns, pieces):
            page.piece_box.set(piece)
            page.piece_box.event_generate("<<ComboboxSelected>>")
            pump(app, 0.03)
            assert app.cfg["arty_gun"] == gun.key
            assert shown(page.spa_box) == gun.needs_tilt
            assert page._table_gun == gun.key
            assert [c[0] for c in page._table_cells] == [m for m, _ in artillery.table(gun.key)]
            assert [text_of(c[2]) for c in page._table_cells] == [
                str(mil) for _, mil in artillery.table(gun.key)]
            seen.add(gun.key)
    assert seen == set(artillery.GUNS)


def test_step_buttons(app, page):
    page.distance_var.set("400")
    for step, expected in ((10, 410), (1, 411), (-10, 401), (-1, 400)):
        page.step_buttons[step].invoke()
        assert app.cfg["arty_distance"] == expected and page.distance_var.get() == str(expected)
    assert text_of(page.mil_label) == str(artillery.solve("fixe_us", 400).mil_rounded)
    page.distance_var.set("3")
    page.step_buttons[-10].invoke()
    assert app.cfg["arty_distance"] == 0  # jamais en dessous de zéro
    assert shown(page.message_label) and "plus grande que zéro" in text_of(page.message_label)
    page.distance_var.set("abc")  # illisible : les boutons repartent de la dernière bonne valeur
    page.step_buttons[10].invoke()
    assert app.cfg["arty_distance"] == 10


def test_out_of_range_is_red_with_the_reason(app, page):
    page.distance_var.set("1700")
    sol = artillery.solve("fixe_us", 1700)
    assert not sol.in_range
    assert text_of(page.mil_label) == "—" and not shown(page.unit_label)
    assert shown(page.message_label) and text_of(page.message_label) == sol.message
    assert str(page.message_label.cget("style")) == "Error.TLabel"
    assert str(page.mil_label.cget("foreground")) == theme.colors["error"]
    assert text_of(page.result_card.title_label) == page_mod.IMPOSSIBLE_TITLE
    page.distance_var.set("1600")
    assert text_of(page.mil_label) == "622" and not shown(page.message_label)
    assert text_of(page.result_card.title_label) == page_mod.RESULT_TITLE
    assert str(page.mil_label.cget("foreground")) == theme.colors["fg"]


def test_unreadable_values_show_a_message_and_keep_the_config(app, page):
    page.distance_var.set("512")
    page.distance_var.set("abc")
    assert app.cfg["arty_distance"] == 512  # rien d'illisible n'est rangé
    assert text_of(page.mil_label) == "—" and "Distance illisible" in text_of(page.message_label)
    page.distance_var.set("")
    assert "Distance vide" in text_of(page.message_label)
    page.distance_var.set("0,74 km")
    assert app.cfg["arty_distance"] == 740 and text_of(page.mil_label) == str(
        artillery.solve("fixe_us", 740).mil_rounded)
    page.gun_var.set("spa_kv2")
    page.distance_var.set("300")
    page.tilt_var.set("abc")
    assert "Pente illisible" in text_of(page.message_label) and text_of(page.mil_label) == "—"
    assert app.cfg["arty_tilt"] == 0.0
    page.tilt_var.set("−12")  # le vrai signe moins est accepté
    assert app.cfg["arty_tilt"] == -12.0
    assert text_of(page.mil_label) == str(artillery.solve("spa_kv2", 300, tilt_mil=-12).mil_rounded)
    page.height_var.set("x")
    assert "hauteur illisible" in text_of(page.message_label)
    page.height_var.set("")  # vide = 0
    assert app.cfg["arty_height"] == 0.0 and not shown(page.message_label)
    page.tilt_var.set("400")
    assert "penche trop" in text_of(page.message_label)


def test_spa_shows_tilt_height_flight_and_second_opinion(app, page):
    page.gun_var.set("spa_sherman105")
    page.distance_var.set("250")
    page.tilt_var.set("20")
    page.height_var.set("5")
    sol = artillery.solve("spa_sherman105", 250, tilt_mil=20, height_diff_m=5)
    assert sol.in_range and not sol.approx
    assert shown(page.spa_box) and text_of(page.mil_label) == str(sol.mil_rounded)
    assert shown(page.flight_label) and "environ" in text_of(page.flight_label)
    other = artillery.second_opinion("spa_sherman105", 250, tilt_mil=20)
    assert other is not None and other != sol.mil_rounded
    assert shown(page.advice_label) and str(other) in text_of(page.advice_label)
    assert "tir d'essai" in text_of(page.advice_label)
    # le nombre rouge est donné : la note ne le redemande plus
    assert text_of(page.note_label).startswith("Calcul fait avec ton nombre rouge (20)")
    assert "Donne le nombre rouge" not in text_of(page.note_label)
    # hors de la plage du deuxième avis : on conseille quand même le tir d'essai
    page.distance_var.set("60")
    page.tilt_var.set("0")
    page.height_var.set("0")
    assert artillery.second_opinion("spa_sherman105", 60) is None
    assert shown(page.advice_label) and "tir d'essai" in text_of(page.advice_label)
    page.distance_var.set("450")  # au-delà de 300 m : plus de conseil
    assert not shown(page.advice_label)
    # la pente et la hauteur ne comptent pas pour une pièce fixe, et leurs champs disparaissent
    page.tilt_var.set("abc")
    page.gun_var.set("fixe_ger")
    assert not shown(page.spa_box) and not shown(page.flight_label)
    assert text_of(page.mil_label) == str(artillery.solve("fixe_ger", 450).mil_rounded)


def test_approximate_value_shows_the_number_and_the_message(app, page):
    page.gun_var.set("spa_sherman105")
    page.distance_var.set("100")
    page.height_var.set("20")
    sol = artillery.solve("spa_sherman105", 100, height_diff_m=20)
    assert sol.in_range and sol.approx and sol.message == artillery.APPROX_MESSAGE
    assert text_of(page.mil_label) == str(sol.mil_rounded)  # le nombre ET le message
    assert shown(page.message_label) and text_of(page.message_label) == artillery.APPROX_MESSAGE
    assert str(page.message_label.cget("style")) == "Warn.TLabel"
    assert str(page.mil_label.cget("foreground")) == theme.colors["warn"]
    assert text_of(page.result_card.title_label) == page_mod.RESULT_TITLE


def test_table_marks_the_nearest_row(app, page):
    page.distance_var.set("743")
    assert page._table_mark == 750
    marked = [c for c in page._table_cells if str(c[1].cget("style")) == "Accent.TLabel"]
    assert [c[0] for c in marked] == [750]
    page.distance_var.set("5000")  # hors portée : plus rien de marqué
    assert page._table_mark is None
    assert all(str(c[1].cget("style")) == "Muted.TLabel" for c in page._table_cells)


def test_cells_give_a_distance(app, page):
    page.my_cell.set("E5-7")
    page.target_cell.set("f7 3")
    page.grid_button.invoke()
    metres = artillery.grid_distance("E5-7", "f7 3")
    assert app.cfg["arty_distance"] == round(metres)
    assert shown(page.grid_result) and not shown(page.grid_error)
    assert text_of(page.mil_label) == str(artillery.solve("fixe_us", round(metres)).mil_rounded)
    # une seule sous-case : la marge est dite, avec le moyen de faire mieux
    assert "environ" in text_of(page.grid_result) and "à 50 m près" in text_of(page.grid_result)
    assert shown(page.grid_warning) and "2e chiffre" in text_of(page.grid_warning)


def test_cells_with_two_subcells_are_precise(app, page):
    page.my_cell.set("E5-7-3")
    page.target_cell.set("E9-3-1")
    page.grid_button.invoke()
    assert app.cfg["arty_distance"] == round(artillery.grid_distance("E5-7-3", "E9-3-1"))
    assert "à 20 m près" in text_of(page.grid_result) and not shown(page.grid_warning)


def test_cells_at_the_end_of_range_are_fired_at_the_end(app, page):
    """Cartes de 1 984 m : une cible au bout de la portée est mesurée un peu trop loin."""
    page.my_cell.set("A1-5")
    page.target_cell.set("B9-4")  # 1 606 m d'après les cases
    page.grid_button.invoke()
    metres = artillery.grid_distance("A1-5", "B9-4")
    assert 1600 < metres < 1616 and app.cfg["arty_distance"] == round(metres)
    end = str(artillery.solve("fixe_us", 1600).mil_rounded)
    assert text_of(page.mil_label) == end  # pas « Tir impossible »
    assert shown(page.message_label) and "Tout au bout de la portée" in text_of(page.message_label)
    assert page.result_card.title_label.cget("text") == page_mod.RESULT_TITLE
    page.distance_var.set("1599")  # tapé à la main : le calcul normal
    page.distance_var.set(str(round(metres)))  # puis la même distance à la main : refusée
    assert text_of(page.mil_label) == "—" and "Trop loin" in text_of(page.message_label)


def test_cells_without_subcell_warn_about_precision(app, page):
    page.my_cell.set("E5")
    page.target_cell.set("G8-5")
    page.grid_button.invoke()
    assert shown(page.grid_result) and shown(page.grid_warning)
    assert "150 m ou plus" in text_of(page.grid_warning)
    assert "(peut être faux de 150 m ou plus)" in text_of(page.grid_result)
    assert app.cfg["arty_distance"] == round(artillery.grid_distance("E5", "G8-5"))


def test_cells_errors_name_the_field(app, page):
    before = app.cfg["arty_distance"]
    for mine, target, field, word in (("", "E5", "Ma case", "vide"),
                                      ("E5", "Z9", "Case cible", "colonne inconnue"),
                                      ("E5", "blabla", "Case cible", "illisible")):
        page.my_cell.set(mine)
        page.target_cell.set(target)
        page.grid_button.invoke()
        assert shown(page.grid_error) and not shown(page.grid_result)
        message = text_of(page.grid_error)
        assert message.startswith(field + " : ") and word in message
    assert app.cfg["arty_distance"] == before
    page.target_cell.set("E6")
    page.target_cell_entry.focus_force()
    pump(app, 0.05)
    page.target_cell_entry.event_generate("<Return>")  # Entrée dans le champ = le bouton
    pump(app, 0.05)
    assert not shown(page.grid_error) and app.cfg["arty_distance"] == 200


def test_theme_change_repaints_the_big_number(app, page):
    app.set_theme("light")
    pump(app, 0.2)
    assert str(page.mil_label.cget("background")) == theme.colors["bg"] == theme.LIGHT["bg"]
    assert str(page.mil_label.cget("foreground")) == theme.LIGHT["fg"]
    app.set_theme("dark")
    pump(app, 0.2)
    assert str(page.mil_label.cget("background")) == theme.DARK["bg"]


def test_settings_are_saved_and_read_back(app, page, tmp_path):
    page.gun_var.set("spa_bishop")
    page.distance_var.set("612")
    page.tilt_var.set("-7")
    page.height_var.set("12,5")
    assert app.save_now()
    data = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    assert (data["arty_gun"], data["arty_distance"], data["arty_tilt"], data["arty_height"]) == (
        "spa_bishop", 612, -7.0, 12.5)
    assert data["hotkeys"]["arty_map"] == ""
    from wt_soundboard.config import Config

    again = Config(tmp_path / "config.json")  # relu sans erreur, clés gardées
    assert again.load_error is None and again["arty_gun"] == "spa_bishop"
    assert again["hotkeys"]["arty_map"] == ""


def test_damaged_settings_do_not_break_the_page(tmp_path):
    (tmp_path / "config.json").write_text(json.dumps({
        "config_version": 2, "arty_gun": "bidon", "arty_distance": "zz", "arty_tilt": None,
        "arty_height": [1], "arty_scale": "x", "arty_map_gun": {"screen": 3},
        "arty_overlay": True, "arty_overlay_ok": True, "arty_overlay_pos": "ici"}), encoding="utf-8")
    a = app_mod.App(tmp_path, network=False, listen=False, strict_threads=True)
    try:
        a.geometry("+0+0")
        a.show_page("artillery")
        pump(a, 0.3)
        page = a.pages["artillery"]
        assert isinstance(page, page_mod.ArtilleryPage) and a.errors == []
        assert page.gun().key == "fixe_us" and a.cfg["arty_gun"] == "fixe_us"
        assert "plus grande que zéro" in text_of(page.message_label)
        assert page.overlay is not None and page.overlay.shown  # case cochée : affichée, dans l'écran
        x, y = page.overlay.position()
        assert 0 <= x <= a.winfo_screenwidth() and 0 <= y <= a.winfo_screenheight()
        assert "pas encore réglée" in page.scale_dot.text
        page.distance_var.set("800")
        assert text_of(page.mil_label) == str(artillery.solve("fixe_us", 800).mil_rounded)
    finally:
        _close(a)


# ============================================================================ mesure sur la carte
def test_measure_whole_path_scale_gun_target(app, page, fake_grab):
    assert "pas encore réglée" in page.scale_dot.text
    assert page.rescale_button.instate(["disabled"])
    measure = open_measure(app, page)
    assert fake_grab == [app.cfg.get("monitor_index", 1)]
    assert isinstance(measure, mapmeasure.MapMeasure) and mapmeasure.MapMeasure.current is measure
    assert app.state() == "withdrawn"  # l'appli s'est cachée pour la photo
    assert bool(measure.overrideredirect()) and measure.winfo_width() == SCREEN[0]
    assert measure.mode == "scale" and "Étape 1" in text_of(measure.step_label)

    # trait trop court : refusé, avec une phrase
    measure.press(100, 300)
    measure.release(105, 300)
    assert measure.mode == "scale" and shown(measure.error_label)
    assert text_of(measure.error_label) == mapmeasure.TOO_SHORT.replace("\u00a0", " ")
    assert app.cfg.get("arty_scale") is None

    draw_scale(measure)
    scale = app.cfg["arty_scale"]
    assert scale["screen"] == list(SCREEN) and scale["m_per_px"] == pytest.approx(200 / SIDE)
    assert measure.mode == "gun" and not shown(measure.error_label)

    measure.press(200, 500)
    measure.release(200, 500)
    saved = dict(app.cfg["arty_map_gun"])
    assert abs(saved.pop("t") - time.time()) < 60  # l'heure de la pose : reprise peu de temps
    assert saved == {"screen": list(SCREEN), "pos": [200.0, 500.0], "gun": "fixe_us"}
    assert measure.mode == "target"

    measure.hover(400, 300)  # survol : rien n'est reporté tant qu'on n'a pas cliqué
    assert app.cfg["arty_distance"] == 400
    measure.press(500, 100)
    measure.release(500, 100)
    metres = 500 * 200 / SIDE  # triangle 3-4-5 : 300 et 400 pixels -> 500 pixels
    assert measure.distance == pytest.approx(metres)
    assert app.cfg["arty_distance"] == round(metres) and page.distance_var.get() == "1111"
    expected = str(artillery.solve("fixe_us", metres).mil_rounded)
    assert expected in text_of(measure.result_label) and "1 111 m" in text_of(measure.result_label)
    assert text_of(page.mil_label) == str(artillery.solve("fixe_us", 1111).mil_rounded)
    labels = [measure.canvas.itemcget(i, "text") for i in measure.canvas.find_withtag("draw")
              if measure.canvas.type(i) == "text"]
    assert any(expected in t for t in labels)  # affiché à côté du curseur

    # une cible hors de portée : dit en rouge, la distance est reportée quand même
    measure.press(799, 0)
    measure.release(799, 0)
    assert "tir impossible" in text_of(measure.result_label)
    assert "Trop loin" in text_of(measure.result_detail)
    assert text_of(page.mil_label) == "—"

    # déplacer la pièce : on tire le rond bleu, la mesure suit
    measure.press(500, 100)
    measure.release(500, 100)
    measure.press(203, 498)
    assert measure._dragging_gun
    measure.drag(260, 420)
    measure.release(260, 420)
    assert app.cfg["arty_map_gun"]["pos"] == [260.0, 420.0]
    moved = artillery.pixel_distance((260, 420), (500, 100), 200 / SIDE)
    assert app.cfg["arty_distance"] == round(moved)

    measure.next_corner()  # le cadre d'explication change de coin sans erreur
    pump(app, 0.05)
    measure.focus_force()
    pump(app, 0.05)
    measure.event_generate("<Escape>")
    pump(app, 0.1)
    assert measure.closed and page.measure is None and mapmeasure.MapMeasure.current is None
    assert app.state() == "normal"  # l'appli revient
    assert "Échelle réglée" in page.scale_dot.text
    assert page.rescale_button.instate(["!disabled"]) and page.map_button.instate(["!disabled"])


def test_measure_remembers_scale_and_gun(app, page, fake_grab):
    app.cfg["arty_scale"] = {"screen": list(SCREEN), "m_per_px": 2.0}
    app.cfg["arty_map_gun"] = {"screen": list(SCREEN), "pos": [100, 100], "t": time.time() - 60,
                               "gun": "spa_sherman105"}  # posée il y a une minute
    page.gun_var.set("spa_sherman105")
    page.height_var.set("20")
    measure = open_measure(app, page)
    assert measure.mode == "target" and measure.gun_pos == (100.0, 100.0)
    # reprise d'une mesure d'avant : on demande de vérifier que la pièce est toujours là
    assert text_of(measure.help_label) == mapmeasure.STEP_TARGET_KEPT[1].replace("\u00a0", " ")
    assert measure.gun_key == "spa_sherman105" and measure.height_diff_m == 20.0
    measure.press(150, 100)  # 50 pixels = 100 m : valeur approximative, nombre ET message
    measure.release(150, 100)
    sol = artillery.solve("spa_sherman105", 100, height_diff_m=20)
    assert str(sol.mil_rounded) in text_of(measure.result_label)
    assert artillery.APPROX_MESSAGE[:30] in text_of(measure.result_detail)
    assert app.cfg["arty_distance"] == 100

    measure.gun_button.invoke()  # « Replacer ma pièce »
    assert measure.mode == "gun"
    measure.press(300, 300)
    measure.release(300, 300)
    assert measure.mode == "target" and app.cfg["arty_map_gun"]["pos"] == [300.0, 300.0]
    assert app.cfg["arty_map_gun"]["gun"] == "spa_sherman105"
    assert abs(app.cfg["arty_map_gun"]["t"] - time.time()) < 60
    assert text_of(measure.help_label) == mapmeasure.STEP_TARGET[1].replace("\u00a0", " ")
    measure.scale_button.invoke()  # « Refaire l'échelle » dans la fenêtre
    assert measure.mode == "scale"
    draw_scale(measure, 50)
    assert app.cfg["arty_scale"]["m_per_px"] == pytest.approx(4.0)
    # nouvelle échelle = carte zoomée ou déplacée : la pièce est à replacer
    assert measure.mode == "gun" and measure.gun_pos is None
    measure.close_button.invoke()
    pump(app, 0.1)
    assert page.measure is None


def test_measure_asks_scale_again_on_another_screen_size(app, page, fake_grab):
    app.cfg["arty_scale"] = {"screen": [1920, 1080], "m_per_px": 2.0}
    app.cfg["arty_map_gun"] = {"screen": [1920, 1080], "pos": [100, 100]}
    measure = open_measure(app, page)
    assert measure.mode == "scale" and measure.gun_pos is None
    measure.close()


def test_redo_scale_button_of_the_page(app, page, fake_grab):
    app.cfg["arty_scale"] = {"screen": list(SCREEN), "m_per_px": 2.0}
    app.cfg["arty_map_gun"] = {"screen": list(SCREEN), "pos": [100, 100]}
    page.on_show()
    assert page.rescale_button.instate(["!disabled"])
    measure = open_measure(app, page, button=page.rescale_button)
    assert measure.mode == "scale"
    draw_scale(measure, 100)
    assert app.cfg["arty_scale"]["m_per_px"] == pytest.approx(2.0)
    assert measure.mode == "gun" and measure.gun_pos is None  # la pièce est à replacer
    measure.press(300, 300)
    measure.release(300, 300)
    assert measure.mode == "target" and app.cfg["arty_map_gun"]["pos"] == [300.0, 300.0]
    measure.close()


def test_new_scale_forgets_the_gun_also_for_next_time(app, page, fake_grab):
    """Nouveau trait puis fermeture sans reposer la pièce : à la prochaine ouverture, l'ancienne
    place (d'avant le zoom) n'est pas reprise non plus."""
    app.cfg["arty_scale"] = {"screen": list(SCREEN), "m_per_px": 2.0}
    app.cfg["arty_map_gun"] = {"screen": list(SCREEN), "pos": [300, 500], "t": time.time() - 5,
                               "gun": "fixe_us"}
    page.on_show()
    measure = open_measure(app, page, button=page.rescale_button)
    draw_scale(measure, 100)
    assert measure.mode == "gun" and app.cfg.get("arty_map_gun") is None
    measure.close()
    pump(app, 0.1)
    measure = open_measure(app, page)
    assert measure.mode == "gun" and measure.gun_pos is None
    measure.close()


@pytest.mark.parametrize("saved", [
    {"pos": [300, 500]},                                            # version d'avant : sans heure
    {"pos": [300, 500], "t": 1.0, "gun": "fixe_us"},                # il y a longtemps
    {"pos": [300, 500], "t": "x", "gun": "fixe_us"},                # heure illisible
    {"pos": [300, 500], "t": 9e99, "gun": "fixe_us"},               # dans le futur
    {"pos": [300, 500], "t": "now", "gun": "fixe_ger"},             # une autre pièce
    {"pos": [300, 500], "t": "old", "gun": "fixe_us"},              # posée il y a 11 minutes
])
def test_measure_asks_the_gun_again_when_it_may_have_moved(app, page, fake_grab, saved):
    """Partie d'avant, autre carte, autre pièce : l'ancienne place n'est pas reprise en silence."""
    stamp = {"now": time.time() - 5, "old": time.time() - 11 * 60}
    saved = {**saved, "t": stamp.get(saved.get("t"), saved.get("t"))} if "t" in saved else saved
    app.cfg["arty_scale"] = {"screen": list(SCREEN), "m_per_px": 2.0}
    app.cfg["arty_map_gun"] = {"screen": list(SCREEN), **saved}
    measure = open_measure(app, page)
    assert measure.mode == "gun" and measure.gun_pos is None
    assert "Étape 2" in text_of(measure.step_label)
    measure.press(600, 300)  # la vraie place de la pièce, puis la cible
    measure.release(600, 300)
    measure.press(600, 100)
    measure.release(600, 100)
    assert app.cfg["arty_distance"] == 400  # 200 pixels × 2 m
    measure.close()


def test_measure_keeps_a_gun_placed_a_moment_ago(app, page, fake_grab):
    app.cfg["arty_scale"] = {"screen": list(SCREEN), "m_per_px": 2.0}
    app.cfg["arty_map_gun"] = {"screen": list(SCREEN), "pos": [300, 500], "t": time.time() - 5,
                               "gun": "fixe_us"}
    measure = open_measure(app, page)
    assert measure.mode == "target" and measure.gun_pos == (300.0, 500.0)
    assert "toujours sous le rond bleu" in text_of(measure.help_label)
    measure.close()


def test_scale_line_over_several_squares(app, page, fake_grab):
    """Un trait sur plusieurs cases : l'erreur de quelques pixels compte d'autant moins."""
    measure = open_measure(app, page)
    assert measure.mode == "scale" and shown(measure.squares_row)
    assert text_of(measure.squares_row.winfo_children()[0]) == mapmeasure.SQUARES_LABEL
    assert measure.squares_var.get() == "1"
    for _ in range(3):
        measure.squares_box.event_generate("<<Increment>>")
    assert measure.squares == 4
    measure.press(100, 300)
    measure.drag(300, 302)
    assert "4 cases = 800 m" in _trait_labels(measure)
    measure.release(100 + 4 * SIDE, 303)
    scale = app.cfg["arty_scale"]
    assert scale["m_per_px"] == pytest.approx(200 / SIDE) and scale["squares"] == 4
    assert measure.mode == "gun" and shown(measure.squares_row)  # se corrige encore
    measure.press(100, 300)
    measure.release(100, 300)
    measure.press(100 + 4 * SIDE, 300)
    measure.release(100 + 4 * SIDE, 300)
    assert app.cfg["arty_distance"] == 800
    # « en fait c'était 3 cases » : l'échelle et la mesure suivent
    measure.squares_box.event_generate("<<Decrement>>")
    assert app.cfg["arty_scale"]["squares"] == 3
    assert app.cfg["arty_scale"]["m_per_px"] == pytest.approx(600 / (4 * SIDE))
    assert app.cfg["arty_distance"] == 600
    measure.close()
    pump(app, 0.1)
    measure = open_measure(app, page)  # le nombre de cases est gardé pour la prochaine fois
    assert measure.squares == 3 and measure.mode == "target" and not shown(measure.squares_row)
    measure.close()


def _trait_labels(measure) -> list[str]:
    return [text_of_text(measure.canvas.itemcget(i, "text"))
            for i in measure.canvas.find_withtag("draw") if measure.canvas.type(i) == "text"]


def text_of_text(text: str) -> str:
    return str(text).replace("\u00a0", " ").replace("\u202f", " ")


def test_trait_label_says_the_squares_first_even_for_one(app, page, fake_grab):
    measure = open_measure(app, page)
    measure.press(100, 300)
    measure.drag(100 + SIDE, 301)
    assert "1 case = 200 m" in _trait_labels(measure)
    measure.squares_var.set("3")
    measure._squares_changed()
    assert "3 cases = 600 m" in _trait_labels(measure)
    measure.close()


def test_redo_scale_says_the_kept_squares_after_the_trait(app, page, fake_grab):
    """Le nombre de cases reste celui de la dernière fois (3) : après un trait sur UNE case,
    le panneau dit clairement « 3 cases (600 m) » et on peut le corriger avant la mesure."""
    app.cfg["arty_scale"] = {"screen": list(SCREEN), "m_per_px": 200 / SIDE, "squares": 3}
    page.on_show()
    measure = open_measure(app, page, button=page.rescale_button)
    assert measure.mode == "scale" and measure.squares_var.get() == "3"
    assert not shown(measure.squares_note)  # rien avant le trait
    draw_scale(measure, SIDE)  # le joueur trace une seule case
    assert measure.mode == "gun"
    assert shown(measure.squares_row) and shown(measure.squares_note)
    note = text_of(measure.squares_note)
    assert "3 cases (600 m)" in note and "change le nombre" in note
    # la phrase est juste sous la boîte du nombre de cases
    packed = measure.squares_row.master.pack_slaves()
    assert packed.index(measure.squares_note) == packed.index(measure.squares_row) + 1
    # il corrige : 1 case ; la phrase suit, et la mesure est juste
    measure.squares_var.set("1")
    measure._squares_changed()
    assert "1 case (200 m)" in text_of(measure.squares_note)
    assert app.cfg["arty_scale"]["squares"] == 1
    measure.press(100, 300)
    measure.release(100, 300)
    assert measure.mode == "target" and shown(measure.squares_note)
    measure.press(100 + 2 * SIDE, 300)
    measure.release(100 + 2 * SIDE, 300)
    assert app.cfg["arty_distance"] == 400
    measure.redo_scale()
    assert not shown(measure.squares_note)  # de nouveau avant le trait
    measure.close()


def test_scale_line_too_short_for_the_squares(app, page, fake_grab):
    measure = open_measure(app, page)
    measure.squares_var.set("5")
    measure._squares_changed()
    measure.press(100, 300)
    measure.release(180, 300)  # 80 pixels pour 5 cases : 16 pixels par case
    assert measure.mode == "scale" and shown(measure.error_label)
    assert "5 cases" in text_of(measure.error_label) and app.cfg.get("arty_scale") is None
    measure.squares_var.set("1")
    measure._squares_changed()
    measure.press(100, 300)
    measure.release(180, 300)
    assert measure.mode == "gun"
    measure.squares_var.set("5")  # après coup : refusé aussi, l'échelle ne change pas
    measure._squares_changed()
    assert measure.squares == 1 and measure.squares_var.get() == "1" and shown(measure.error_label)
    assert app.cfg["arty_scale"]["m_per_px"] == pytest.approx(200 / 80)
    measure.close()


def test_measure_at_the_end_of_range_is_fired_at_the_end(app, page, fake_grab):
    app.cfg["arty_scale"] = {"screen": list(SCREEN), "m_per_px": 4.0}
    measure = open_measure(app, page)
    measure.press(100, 100)
    measure.release(100, 100)
    measure.press(100 + 402, 100)  # 1 608 m
    measure.release(100 + 402, 100)
    end = str(artillery.solve("fixe_us", 1600).mil_rounded)
    assert f"{end} millièmes" in text_of(measure.result_label)
    assert "Tout au bout de la portée" in text_of(measure.result_detail)
    assert app.cfg["arty_distance"] == 1608 and text_of(page.mil_label) == end
    measure.close()


def test_hotkey_opens_the_measure_once(app, page, fake_grab):
    app.show_page("home")  # le raccourci marche même page cachée
    pump(app, 0.1)
    app.engine.post("hotkey", "arty_map")
    app.engine.post("hotkey", "arty_map")  # deux appuis rapides : une seule fenêtre
    assert pump_until(app, lambda: page.measure is not None)
    first = page.measure
    app.engine.post("hotkey", "arty_map")
    pump(app, 0.5)
    assert page.measure is first and len(fake_grab) == 1
    first.close()
    pump(app, 0.1)
    assert page.measure is None and app.state() == "normal"


def test_capture_failure_shows_a_message(app, page, monkeypatch):
    def boom(_index: int = 1):
        raise RuntimeError("mss n'est pas installé")

    monkeypatch.setattr(mapmeasure, "grab_screen", boom)
    page.map_button.invoke()
    assert page.map_button.instate(["disabled"])  # pas de double clic pendant la photo
    assert pump_until(app, lambda: shown(page.map_error))
    assert text_of(page.map_error) == mapmeasure.CAPTURE_FAILED
    assert page.measure is None and page.map_button.instate(["!disabled"])
    assert app.state() == "normal" and app.errors == []
    # page cachée (raccourci en jeu) : le message arrive en bas de fenêtre
    app.show_page("home")
    pump(app, 0.1)
    app.engine.post("hotkey", "arty_map")
    assert pump_until(app, lambda: any(
        mapmeasure.CAPTURE_FAILED in str(t.text) for t in app.toasts.toasts))


def test_unusable_image_shows_a_message(app, page, monkeypatch):
    monkeypatch.setattr(mapmeasure, "grab_screen", lambda _i=1: ("pas une image", (0, 0, 10, 10)))
    page.map_button.invoke()
    assert pump_until(app, lambda: shown(page.map_error))
    assert page.measure is None and app.state() == "normal" and app.errors == []


def test_black_photo_says_to_use_borderless_window(app, page, monkeypatch):
    """Jeu en plein écran : la photo peut être toute noire. Pas de grande fenêtre noire à cliquer."""
    calls: list[int] = []

    def black(monitor_index: int = 1):
        calls.append(monitor_index)
        return np.zeros((SCREEN[1], SCREEN[0], 4), np.uint8), (0, 0, *SCREEN)  # BGRA (mss)

    monkeypatch.setattr(mapmeasure, "grab_screen", black)
    page.map_button.invoke()
    assert pump_until(app, lambda: shown(page.map_error))
    assert text_of(page.map_error) == mapmeasure.BLANK_PHOTO.replace("\u00a0", " ")
    assert "fenêtré sans bordure" in text_of(page.map_error)
    assert page.measure is None and _measure_windows(app) == [] and len(calls) == 1
    assert page.map_button.instate(["!disabled"]) and app.state() == "normal" and app.errors == []
    # page cachée (raccourci en jeu) : le message arrive en bas de fenêtre
    page._map_problem("")
    app.show_page("home")
    pump(app, 0.1)
    app.engine.post("hotkey", "arty_map")
    assert pump_until(app, lambda: any(
        mapmeasure.BLANK_PHOTO in str(t.text) for t in app.toasts.toasts))
    assert page.measure is None and _measure_windows(app) == []


def test_blank_photo_is_told_apart_from_a_real_map():
    assert mapmeasure.is_blank(np.zeros((60, 80, 3), np.uint8))
    assert mapmeasure.is_blank(np.full((60, 80, 4), (3, 3, 3, 255), np.uint8))  # presque noire
    assert not mapmeasure.is_blank(fake_image())  # une carte unie, mais en couleurs
    carte = np.zeros((600, 800, 3), np.uint8)
    carte[::50, :] = (90, 90, 90)  # des lignes de cases sur fond sombre
    assert not mapmeasure.is_blank(carte)
    for odd in ("pas une image", None, np.zeros((4, 4), np.float32), np.zeros((0, 0, 3), np.uint8)):
        assert not mapmeasure.is_blank(odd)  # image inattendue : la suite s'en occupe


def test_grab_screen_uses_screengrabber_and_closes_it(monkeypatch):
    from wt_soundboard import screen

    events: list[str] = []

    class FakeGrabber:
        def __init__(self, monitor_index: int = 1, *, full_resolution: bool = False):
            events.append(f"open {monitor_index}")
            self.monitor = {"left": -1920, "top": 40, "width": 640, "height": 360}
            self.used_index = monitor_index
            self.full_resolution = False  # (hors de Windows, rien n'est changé)

        def grab(self):
            events.append("grab")
            return fake_image((640, 360))

        def close(self) -> None:
            events.append("close")

    monkeypatch.setattr(screen, "ScreenGrabber", FakeGrabber)
    image, box = mapmeasure.grab_screen(2)
    assert image.shape == (360, 640, 3) and box == (-1920, 40, 640, 360)
    assert events == ["open 2", "grab", "close"]

    class Broken(FakeGrabber):
        def grab(self):
            raise OSError("écran indisponible")

    monkeypatch.setattr(screen, "ScreenGrabber", Broken)
    events.clear()
    with pytest.raises(OSError):
        mapmeasure.grab_screen(1)
    assert events == ["open 1", "close"]  # rendu même en cas d'erreur


def test_grab_screen_takes_the_true_size_photo_and_the_box_seen_by_the_app(monkeypatch):
    """Écran à une autre échelle que la session Windows (mesuré : 150 %, 1920×1080 vu
    1280×720 par l'appli) : la photo est prise en vraie taille, et la boîte de la fenêtre reste
    celle que l'appli voit (sinon la fenêtre de mesure déborderait de l'écran)."""
    from wt_soundboard import screen

    opened: list[tuple[int, bool]] = []

    class FakeGrabber:
        def __init__(self, monitor_index: int = 1, *, full_resolution: bool = False):
            opened.append((monitor_index, full_resolution))
            self.used_index = 1  # l'écran n° 2 est débranché : le principal est pris
            self.full_resolution = full_resolution
            w, h = (1920, 1080) if full_resolution else (1280, 720)
            self.monitor = {"left": 0, "top": 0, "width": w, "height": h}

        def grab(self):
            return fake_image((self.monitor["width"], self.monitor["height"]))

        def close(self) -> None:
            pass

    monkeypatch.setattr(screen, "ScreenGrabber", FakeGrabber)
    image, box = mapmeasure.grab_screen(2)
    assert image.shape == (1080, 1920, 3) and box == (0, 0, 1280, 720)
    assert opened == [(2, True), (1, False)]  # (la boîte : celle de l'écran vraiment pris)


def test_measure_on_a_screen_at_another_scale_counts_in_true_pixels(app, page, monkeypatch):
    """Photo en vraie taille (1,5 × l'écran vu par l'appli) : affichée à la taille de l'écran,
    clics remis à l'échelle de la photo. L'échelle gardée est en vrais pixels : elle reste juste
    quand le joueur revient à une seule échelle (même photo, même taille)."""
    true, view = (1200, 900), SCREEN  # photo de 1200 × 900 pour un écran vu en 800 × 600
    image = fake_image(true)
    image[::50, :] = (200, 200, 200)  # (des lignes : la photo n'est pas d'une seule couleur)
    monkeypatch.setattr(mapmeasure, "grab_screen", lambda _i=1: (image, (0, 0, *view)))
    measure = open_measure(app, page)
    assert measure.size == true and measure.view == view and measure.ratio == (1.5, 1.5)
    assert measure._photo.width() == view[0] and measure._photo.height() == view[1]  # noqa: SLF001
    assert measure.winfo_width() == view[0]
    # un trait de 100 points dans la fenêtre = 150 vrais pixels de l'écran
    x, y = measure.to_photo(60, 200)
    measure.press(x, y)
    measure.release(*measure.to_photo(160, 200))
    assert measure.mode == "gun"
    assert app.cfg["arty_scale"]["screen"] == list(true)
    assert app.cfg["arty_scale"]["m_per_px"] == pytest.approx(artillery.scale_from_square(150.0))
    # la pièce se pose là où on clique (en vrais pixels), et se dessine sous le curseur
    measure.release(*measure.to_photo(200, 300))
    assert measure.gun_pos == pytest.approx((300.0, 450.0))
    assert app.cfg["arty_map_gun"]["screen"] == list(true)
    dots = [measure.canvas.coords(i) for i in measure.canvas.find_withtag("draw")
            if measure.canvas.type(i) == "oval"]
    assert any(abs((c[0] + c[2]) / 2 - 200) < 1 and abs((c[1] + c[3]) / 2 - 300) < 1 for c in dots)
    # attraper le rond bleu : à moins de GRAB_RADIUS points de la fenêtre, pas de la photo
    assert measure.mode == "target"
    measure.press(*measure.to_photo(200 + theme.px(mapmeasure.GRAB_RADIUS) - 2, 300))
    assert measure._dragging_gun  # noqa: SLF001
    measure.release(*measure.to_photo(200, 300))
    measure.close()
    # même photo, même taille d'écran (une seule échelle) : l'échelle et la pièce sont reprises
    monkeypatch.setattr(mapmeasure, "grab_screen", lambda _i=1: (image, (0, 0, *true)))
    measure = open_measure(app, page)
    assert measure.ratio == (1.0, 1.0)
    assert measure.mode == "target" and measure.gun_pos == pytest.approx((300.0, 450.0))
    measure.close()


def test_measure_helpers():
    assert mapmeasure.valid_scale({"screen": [800, 600], "m_per_px": 2.5}, (800, 600)) == 2.5
    for bad in (None, "x", {}, {"screen": [800, 600]}, {"screen": [1, 2], "m_per_px": 2},
                {"screen": [800, 600], "m_per_px": 0}, {"screen": [800, 600], "m_per_px": "nan"},
                {"screen": [800, 600], "m_per_px": -1}, {"screen": "ab", "m_per_px": 2}):
        assert mapmeasure.valid_scale(bad, (800, 600)) is None
    assert mapmeasure.valid_gun_pos({"screen": [800, 600], "pos": [10, 20]}, (800, 600)) == (10, 20)
    for bad in (None, 3, {"screen": [800, 600], "pos": [900, 20]}, {"screen": [800, 600], "pos": 1},
                {"screen": [640, 480], "pos": [1, 2]}, {"screen": [800, 600], "pos": ["a", 2]}):
        assert mapmeasure.valid_gun_pos(bad, (800, 600)) is None
    assert mapmeasure.format_metres(1250.4) == "1\u202f250\u00a0m"
    assert mapmeasure.format_metres(86) == "86\u00a0m"


# ============================================================================ mini-fenêtre
def test_overlay_follows_the_result(app, page):
    assert page.overlay is None and page.overlay_reset.instate(["disabled"])
    page.overlay_check.invoke()
    pump(app, 0.2)
    over = page.overlay
    assert app.cfg["arty_overlay"] is True and over is not None and over.shown
    assert over.winfo_viewable() and bool(over.overrideredirect())
    assert bool(over.attributes("-topmost"))
    assert float(over.attributes("-alpha")) <= 1.0
    assert text_of(over.gun_label) == artillery.GUNS["fixe_us"].label
    assert text_of(over.distance_label) == "400 m" and text_of(over.mil_label) == "907"
    x, y = over.position()  # entière dans l'écran
    assert 0 <= x and x + over.winfo_width() <= app.winfo_screenwidth() and 0 <= y

    page.distance_var.set("743")
    assert text_of(over.distance_label) == "743 m" and text_of(over.mil_label) == "825"
    assert not shown(over.message_label)
    page.gun_var.set("spa_avre")  # hors portée : pas de nombre, la raison en clair
    assert text_of(over.mil_label) == "—" and shown(over.message_label)
    assert "Trop loin" in text_of(over.message_label)
    page.gun_var.set("spa_sherman105")
    page.distance_var.set("100")
    page.height_var.set("20")  # approximatif : le nombre ET le message
    assert text_of(over.mil_label) == str(
        artillery.solve("spa_sherman105", 100, height_diff_m=20).mil_rounded)
    assert shown(over.message_label) and "approximative" in text_of(over.message_label)
    width = over.winfo_width()
    pump(app, 0.1)
    assert over.winfo_width() == width  # la largeur ne bouge pas avec le texte

    page.overlay_check.invoke()
    pump(app, 0.1)
    assert app.cfg["arty_overlay"] is False and not over.shown and not over.winfo_viewable()


def test_overlay_warns_about_bans_before_turning_on(app, page, overlay_answer):
    assert not app.cfg["arty_overlay"] and not page.overlay_switch.get()  # éteinte au départ
    overlay_answer.answer[0] = False
    page.overlay_check.invoke()  # « Annuler » : rien ne s'allume
    pump(app, 0.2)
    assert len(overlay_answer.asked) == 1
    asked = overlay_answer.asked[0].replace("\u00a0", " ")
    assert "bannis pour toujours" in asked and "par-dessus le jeu" in asked
    assert "Allumer quand même" in asked and "Annuler" in asked
    assert page.overlay is None and app.cfg["arty_overlay"] is False
    assert not page.overlay_switch.get() and app.cfg.get("arty_overlay_ok") is not True
    page.quick_button.invoke()  # la saisie rapide a besoin de la mini-fenêtre : même question
    pump(app, 0.5)
    assert len(overlay_answer.asked) == 2 and page.overlay is None and not app.cfg["arty_overlay"]
    app.engine.post("hotkey", "arty_quick")  # par le raccourci aussi
    pump(app, 0.3)
    assert len(overlay_answer.asked) == 3 and page.overlay is None and not app.cfg["arty_overlay"]

    overlay_answer.answer[0] = True
    page.overlay_check.invoke()  # « Allumer quand même »
    pump(app, 0.2)
    assert len(overlay_answer.asked) == 4
    assert page.overlay is not None and page.overlay.shown and page.overlay_switch.get()
    assert app.cfg["arty_overlay"] is True and app.cfg["arty_overlay_ok"] is True
    page.overlay_check.invoke()  # éteindre : pas de question
    pump(app, 0.1)
    assert len(overlay_answer.asked) == 4 and not page.overlay.shown and not app.cfg["arty_overlay"]


def test_overlay_question_from_the_game(app, page, monkeypatch):
    """Touche de saisie rapide en jeu, 1re fois (mesuré sous Windows) : un Entrée réflexe ne
    répond pas « oui » à l'avertissement, et le clavier revient au jeu après la réponse."""
    GAME, APP = 111, 999
    front = [GAME]
    given: list = []

    def give(hwnd):
        given.append(hwnd)
        if hwnd:
            front[0] = hwnd
        return bool(hwnd)

    monkeypatch.setattr(overlay_mod, "foreground_window", lambda: front[0])
    monkeypatch.setattr(overlay_mod, "give_keyboard", give)
    answer = [False]
    seen: list[bool] = []

    def reply(dlg) -> None:
        dlg.event_generate("<Return>")  # le joueur tape sa distance puis Entrée sans lire
        dlg.update()
        seen.append(dlg.closed)
        front[0] = APP  # Windows donne le clavier à l'appli quand la question s'affiche
        dlg.close(True) if answer[0] else dlg.cancel()

    widgets.Dialog.auto = reply
    app.engine.post("hotkey", "arty_quick")
    assert pump_until(app, lambda: len(seen) == 1)
    pump(app, 0.2)
    assert seen == [False]  # Entrée n'a pas allumé la mini-fenêtre
    assert app.cfg["arty_overlay"] is False and app.cfg.get("arty_overlay_ok") is not True
    assert given[-1] == GAME and front[0] == GAME  # « Annuler » : le clavier revient au jeu

    answer[0] = True
    app.engine.post("hotkey", "arty_quick")
    assert pump_until(app, lambda: page.overlay is not None and page.overlay.quick)
    assert seen == [False, False] and app.cfg["arty_overlay_ok"] is True
    assert front[0] != APP and page.overlay._previous == GAME  # après Entrée : retour au jeu
    page.overlay.entry_var.set("850")
    page.overlay.end_quick()
    assert given[-1] == GAME and front[0] == GAME


def test_overlay_question_keeps_a_reduced_app_reduced(app, page):
    """Appli réduite pendant la partie : elle s'affiche pour la question, puis se réduit de nouveau."""
    states: list[str] = []
    widgets.Dialog.auto = lambda dlg: (states.append(str(app.state())), dlg.cancel())
    app.iconify()
    pump(app, 0.2)
    if app.state() != "iconic":
        pytest.skip("pas de gestionnaire de fenêtres pour réduire l'appli")
    app.engine.post("hotkey", "arty_quick")
    assert pump_until(app, lambda: states)
    pump(app, 0.2)
    assert states == ["normal"] and app.state() == "iconic"
    app.deiconify()


def test_overlay_on_from_before_the_warning_is_turned_off(tmp_path, overlay_answer):
    """Allumée avec une version d'avant (sans l'avertissement) : éteinte, et on dit pourquoi."""
    a, page = _app_with_config(tmp_path, {"arty_overlay": True})
    try:
        pump(a, 0.2)
        assert page.overlay is None and not page.overlay_switch.get()
        assert a.cfg["arty_overlay"] is False and overlay_answer.asked == []
        assert shown(page.overlay_off_label) and "avertissement" in text_of(page.overlay_off_label)
        page.overlay_check.invoke()
        pump(a, 0.2)
        assert len(overlay_answer.asked) == 1 and page.overlay is not None and page.overlay.shown
        assert not shown(page.overlay_off_label) and a.cfg["arty_overlay_ok"] is True
    finally:
        _close(a)


def test_overlay_position_is_remembered_and_kept_on_screen(app, page):
    page.overlay_var.set(True)
    pump(app, 0.2)
    over = page.overlay
    over.move_to(120, 150)
    assert app.cfg["arty_overlay_pos"] == [120, 150] and over.position() == (120, 150)
    # déplacement à la souris (appui, glisser, lâcher)
    over._press(type("E", (), {"x_root": 130, "y_root": 160})())
    over._move(type("E", (), {"x_root": 330, "y_root": 260})())
    over._release(type("E", (), {})())
    assert app.cfg["arty_overlay_pos"] == [320, 250]
    page.overlay_var.set(False)
    pump(app, 0.1)
    page.overlay_var.set(True)
    pump(app, 0.2)
    assert over.position() == (320, 250)  # revient à sa place
    over.move_to(99999, -500)  # jamais hors de l'écran
    x, y = app.cfg["arty_overlay_pos"]
    assert x + over.winfo_width() <= app.winfo_screenwidth() and y >= 0
    page.overlay_reset.invoke()
    pump(app, 0.1)
    assert app.cfg["arty_overlay_pos"] is None
    assert over.position()[0] > app.winfo_screenwidth() // 2


def test_overlay_never_takes_the_keyboard_outside_quick_entry(app, page):
    page.distance_entry.focus_force()
    pump(app, 0.1)
    page.overlay_var.set(True)
    pump(app, 0.3)
    over = page.overlay
    page.distance_var.set("500")
    pump(app, 0.1)
    focus = app.focus_get()
    assert focus is page.distance_entry  # le clavier n'a pas bougé
    assert not shown(over.entry_row) and not over.quick
    assert int(over.entry.cget("takefocus")) == 0


def test_quick_entry(app, page):
    page.quick_button.invoke()  # allume la mini-fenêtre (après l'avertissement)
    # (Windows rend le clavier à l'appli quand la question se ferme : la saisie commence après)
    assert pump_until(app, lambda: page.overlay is not None and page.overlay.quick)
    over = page.overlay
    assert app.cfg["arty_overlay"] is True and over.quick and shown(over.entry_row)
    assert text_of(over.hint_label) == overlay_mod.HINT_QUICK
    over.entry_var.set("abc")
    over.entry.event_generate("<Return>")
    pump(app, 0.05)
    assert over.quick and shown(over.message_label)  # illisible : on le dit, on reste en saisie
    assert "Distance illisible" in text_of(over.message_label)
    over.entry_var.set("612")
    over.entry.focus_force()
    pump(app, 0.05)
    over.entry.event_generate("<Return>")
    pump(app, 0.05)
    assert not over.quick and not shown(over.entry_row)
    assert app.cfg["arty_distance"] == 612 and text_of(over.mil_label) == str(
        artillery.solve("fixe_us", 612).mil_rounded)
    assert text_of(over.hint_label) == overlay_mod.HINT_IDLE

    app.engine.post("hotkey", "arty_quick")  # par le raccourci
    assert pump_until(app, lambda: over.quick)
    over.entry_var.set("999")
    over.entry.event_generate("<Escape>")  # Échap : rien n'est changé
    pump(app, 0.05)
    assert not over.quick and app.cfg["arty_distance"] == 612


class FakeWindll:
    """Faux ``ctypes.windll`` : note tous les appels, ne fait rien."""

    def __init__(self, foreground: int = 4242, fail: bool = False):
        self.calls: list[tuple] = []
        self.foreground = foreground
        self.fail = fail
        self.exstyle = 0x100
        self.user32 = self._Lib(self, "user32")
        self.kernel32 = self._Lib(self, "kernel32")

    class _Lib:
        def __init__(self, owner: "FakeWindll", name: str):
            self._owner, self._name = owner, name

        def __getattr__(self, func: str):
            owner = self._owner

            def call(*args):
                owner.calls.append((func, *args))
                if owner.fail:
                    raise OSError("refusé")
                if func == "GetAncestor":
                    return 777
                if func == "GetWindowLongW":
                    return owner.exstyle
                if func == "SetWindowLongW":
                    owner.exstyle = args[2]
                    return 1
                if func == "GetForegroundWindow":
                    return owner.foreground
                if func == "GetWindowThreadProcessId":
                    return 55
                if func == "GetCurrentThreadId":
                    return 11
                return 1

            return call


ALLOWED_WINDOWS_CALLS = {"GetAncestor", "GetWindowLongW", "SetWindowLongW", "GetForegroundWindow",
                         "SetForegroundWindow", "GetWindowThreadProcessId", "AttachThreadInput",
                         "GetCurrentThreadId"}


def test_quick_entry_gives_the_keyboard_back_on_windows(app, page, monkeypatch):
    fake = FakeWindll(foreground=4242)
    monkeypatch.setattr(overlay_mod, "_win", lambda: fake)
    page.overlay_var.set(True)
    pump(app, 0.2)
    over = page.overlay
    assert fake.exstyle & overlay_mod.WS_EX_NOACTIVATE  # un clic ne lui donne pas le clavier
    fake.calls.clear()
    over.begin_quick()
    assert over._previous == 4242  # la fenêtre du jeu est retenue
    assert ("SetForegroundWindow", 777) in fake.calls  # la mini-fenêtre prend le clavier
    fake.calls.clear()
    over.entry_var.set("350")
    over.submit_quick()
    assert ("SetForegroundWindow", 4242) in fake.calls  # et le rend à la fenêtre d'avant
    assert app.cfg["arty_distance"] == 350
    attach = [c for c in fake.calls if c[0] == "AttachThreadInput"]
    assert [c[3] for c in attach] == [True, False]  # attaché puis détaché
    fake.calls.clear()
    over.begin_quick()
    over.end_quick()  # Échap : rendu aussi
    assert ("SetForegroundWindow", 4242) in fake.calls
    assert {c[0] for c in fake.calls} <= ALLOWED_WINDOWS_CALLS  # aucune touche, aucun clic envoyés


def test_windows_calls_that_fail_do_not_crash(app, page, monkeypatch):
    fake = FakeWindll(fail=True)
    monkeypatch.setattr(overlay_mod, "_win", lambda: fake)
    page.overlay_var.set(True)
    pump(app, 0.2)
    over = page.overlay
    assert over.shown and overlay_mod.never_activate(over) is False
    assert overlay_mod.foreground_window() is None and overlay_mod.give_keyboard(5) is False
    over.begin_quick()
    over.entry_var.set("275")
    over.submit_quick()
    assert app.cfg["arty_distance"] == 275 and not over.quick and app.errors == []


def test_overlay_hides_during_the_capture(app, page, fake_grab):
    page.overlay_var.set(True)
    pump(app, 0.2)
    over = page.overlay
    state: list[bool] = []
    original = mapmeasure.grab_screen

    def grab(index: int = 1):
        state.append(bool(over._parked))  # lecture d'un simple attribut, pas d'appel tkinter
        return original(index)

    mapmeasure.grab_screen = grab
    try:
        measure = open_measure(app, page)
    finally:
        mapmeasure.grab_screen = original
    assert state == [True] and over._parked and not over.winfo_viewable()
    over.begin_quick()  # pas de saisie rapide pendant la mesure
    assert not over.quick
    measure.close()
    pump(app, 0.1)
    assert not over._parked and over.winfo_viewable() and app.state() == "normal"


# ============================================================================ fermeture, sûreté
def test_close_during_capture_does_not_crash(tmp_path, monkeypatch):
    started, release = threading.Event(), threading.Event()

    def slow(_index: int = 1):
        started.set()
        release.wait(1.0)
        return fake_image(), (0, 0, *SCREEN)

    monkeypatch.setattr(mapmeasure, "grab_screen", slow)
    a = app_mod.App(tmp_path, network=False, listen=False, strict_threads=True)
    a.geometry("+0+0")
    a.show_page("artillery")
    pump(a, 0.2)
    page = a.pages["artillery"]
    page.overlay_var.set(True)
    pump(a, 0.1)
    page.map_button.invoke()
    assert pump_until(a, started.is_set)
    end = time.monotonic() + 60
    while len(a._bg_threads) > 1 and time.monotonic() < end:  # fils de fond du démarrage
        a.update()
        time.sleep(0.005)
    errors, violations = list(a.errors), list(a.thread_violations)
    threading.Timer(0.3, release.set).start()
    a.close()  # pendant que la photo est en cours
    assert a.live_threads() == [] and errors == [] and violations == []
    assert page.overlay is None and page.measure is None


def test_close_with_windows_open(tmp_path, fake_grab):
    a = app_mod.App(tmp_path, network=False, listen=False, strict_threads=True)
    a.geometry("+0+0")
    a.show_page("artillery")
    pump(a, 0.2)
    page = a.pages["artillery"]
    page.quick_button.invoke()
    assert pump_until(a, lambda: page.overlay is not None and page.overlay.quick)
    measure = open_measure(a, page)
    page.map_button.invoke()  # déjà ouverte : pas de deuxième photo
    pump(a, 0.4)
    assert len(fake_grab) == 1 and page.measure is measure
    _close(a)
    assert measure.closed and page.overlay is None


def test_no_key_or_click_is_ever_sent():
    """Aucun envoi de touches ni de clics : aucun des trois fichiers n'en a le moyen."""
    root = Path(page_mod.__file__).resolve().parents[1]
    for path in (root / "pages" / "artillery.py", root / "dialogs" / "mapmeasure.py",
                 root / "overlay.py"):
        source = path.read_text(encoding="utf-8")
        for word in ("SendInput", "keybd_event", "mouse_event", "pynput", "PostMessage",
                     "SendMessage", "pyautogui", "Controller", "event_generate", "SetCursorPos"):
            assert word not in source, f"{word} dans {path.name}"


def test_overlay_keep_on_top_timer_stops(app, page):
    page.overlay_var.set(True)
    pump(app, 0.2)
    over = page.overlay
    assert over._top_job is not None
    page.overlay_var.set(False)
    pump(app, 0.1)
    assert over._top_job is None
    page.overlay_var.set(True)
    pump(app, 0.1)
    assert over._top_job is not None
    page.on_close()  # la fenêtre est détruite : plus aucune minuterie à elle
    assert page.overlay is None and widgets.cancel_timers(over) == 0
    page.overlay_var.set(False)


def test_measure_gives_the_keyboard_back_on_windows(app, page, fake_grab, monkeypatch):
    fake = FakeWindll(foreground=9001)
    monkeypatch.setattr(overlay_mod, "_win", lambda: fake)
    measure = open_measure(app, page)
    assert measure._previous == 9001
    assert ("SetForegroundWindow", 777) in fake.calls  # pour qu'Échap arrive à la fenêtre
    fake.calls.clear()
    measure.close()
    pump(app, 0.1)
    assert ("SetForegroundWindow", 9001) in fake.calls  # le clavier retourne au jeu
    assert {c[0] for c in fake.calls} <= ALLOWED_WINDOWS_CALLS


# ============================================================================ après relecture
def _app_with_config(tmp_path, config: dict | str):
    """App sur une config écrite à la main (avec un vrai petit son de bouton)."""
    import soundfile as sf

    (tmp_path / "sounds" / "pads").mkdir(parents=True, exist_ok=True)
    sf.write(tmp_path / "sounds" / "pads" / "rire.wav", np.zeros(4410, np.float32), 44100)
    text = config if isinstance(config, str) else json.dumps({"config_version": 2, **config})
    (tmp_path / "config.json").write_text(text, encoding="utf-8")
    a = app_mod.App(tmp_path, network=False, listen=False, strict_threads=True)
    a.geometry("+0+0")
    a.show_page("artillery")
    pump(a, 0.3)
    return a, a.pages["artillery"]


PAD_RIRE = {"id": "p1", "label": "Rire", "file": "pads/rire.wav", "volume": 1.0}


@pytest.mark.parametrize("taken", [{"pads": [{**PAD_RIRE, "key": "f4"}]}, {"fire_key": "f4"}])
def test_f4_is_not_taken_from_a_button_or_the_fire_key(tmp_path, monkeypatch, fake_grab, taken):
    a, page = _app_with_config(tmp_path, taken)
    try:
        played: list[str] = []
        monkeypatch.setattr(a.engine, "play_pad", lambda pad_id: played.append(pad_id) or True)
        assert a.cfg["hotkeys"]["arty_map"] == "" and page.map_key.get() == ""
        assert a.key_conflicts() == []
        assert text_of(page.map_help) == page_mod.MAP_HELP_NO_KEY.replace("\u00a0", " ")
        a.inputs._dispatch("f4")  # ce que fait l'écoute du clavier quand on appuie sur F4
        pump(a, 0.5)
        assert page.measure is None and fake_grab == []
        if "pads" in taken:
            assert played == ["p1"]  # le bouton du joueur joue toujours
    finally:
        _close(a)


def test_f4_chosen_before_is_kept(tmp_path):
    a, page = _app_with_config(tmp_path, {"hotkeys": {"arty_map": "f4"},
                                          page_mod.OLD_F4_DONE: True,
                                          "pads": [{**PAD_RIRE, "key": "f4"}]})
    try:  # le joueur l'avait choisie (après la 2.1.0) : on ne la lui retire pas (le doublon est annoncé ailleurs)
        assert a.cfg["hotkeys"]["arty_map"] == "f4"
    finally:
        _close(a)


def test_help_text_follows_the_map_key(app, page):
    # aucune touche d'office : la carte dit de cliquer ou d'en choisir une
    assert text_of(page.map_help) == page_mod.MAP_HELP_NO_KEY.replace("\u00a0", " ")
    page.map_key.set("f4")
    pump(app, 0.05)
    assert "appuie sur F4" in text_of(page.map_help)
    # la photo ne marche pas avec un jeu en plein écran : la carte le dit, touche ou pas
    assert "Le jeu doit être en « fenêtré sans bordure »" in text_of(page.map_help)
    page.map_key.set("")
    pump(app, 0.05)
    assert text_of(page.map_help) == page_mod.MAP_HELP_NO_KEY.replace("\u00a0", " ")
    assert "Le jeu doit être en « fenêtré sans bordure »" in text_of(page.map_help)
    assert "raccourci" not in text_of(page.map_help)
    page.map_key.set("f2")
    pump(app, 0.05)
    assert "appuie sur F2" in text_of(page.map_help)


def test_measure_works_over_a_blocking_window_of_the_app(app, page, fake_grab):
    dlg = widgets.Dialog(app, "Une fenêtre", modal=True)
    ttk = pytest.importorskip("tkinter.ttk")
    ttk.Label(dlg.body, text="bloquante").pack()
    dlg.show()
    pump(app, 0.3)
    assert app.grab_current() is dlg
    app.engine.post("hotkey", "arty_map")
    assert pump_until(app, lambda: page.measure is not None)
    measure = page.measure
    pump(app, 0.2)
    assert app.grab_current() is measure
    # vrais événements de souris : ils passent par le filtre de Tk qui suit la prise de la souris
    measure.canvas.event_generate("<ButtonPress-1>", x=100, y=300)
    measure.canvas.event_generate("<B1-Motion>", x=150, y=300)
    measure.canvas.event_generate("<ButtonRelease-1>", x=100 + SIDE, y=300)
    pump(app, 0.1)
    assert measure.mode == "gun"  # le trait d'échelle a marché
    button = measure.close_button
    button.event_generate("<Enter>")
    button.event_generate("<ButtonPress-1>", x=5, y=5)
    button.event_generate("<ButtonRelease-1>", x=5, y=5)
    pump(app, 0.2)
    assert measure.closed and page.measure is None
    assert app.grab_current() is dlg and not dlg.closed  # la fenêtre d'avant reprend la main
    dlg.cancel()
    pump(app, 0.1)


def _image_names(app) -> set[str]:
    return set(app.tk.splitlist(app.tk.call("image", "names")))


def test_measure_frees_the_photo_when_closed(app, page, fake_grab):
    before = _image_names(app)
    for _ in range(3):
        measure = open_measure(app, page)
        assert len(_image_names(app) - before) == 1
        measure.close()
        pump(app, 0.1)
        assert measure._photo is None
        assert _image_names(app) == before  # libérée tout de suite, sans ramasse-miettes


def _measure_windows(app) -> list:
    return [w for w in app.winfo_children() if isinstance(w, mapmeasure.MapMeasure)]


def test_half_built_measure_leaves_nothing_behind(app, page, monkeypatch):
    before = _image_names(app)

    def broken(self, *args, **kwargs):  # échec après la création de l'image
        self._photo = flags_mod.to_photo(fake_image(), self)
        raise RuntimeError("panne au milieu")

    monkeypatch.setattr(mapmeasure.MapMeasure, "_build_panel", broken)
    for _ in range(2):
        page.map_button.invoke()
        assert pump_until(app, lambda: shown(page.map_error))
        page._map_problem("")
    assert page.measure is None and _measure_windows(app) == []
    assert _image_names(app) == before and app.state() == "normal"


def test_unusable_image_leaves_no_hidden_window(app, page, monkeypatch):
    monkeypatch.setattr(mapmeasure, "grab_screen", lambda _i=1: ("pas une image", (0, 0, 10, 10)))
    for _ in range(3):
        page.map_button.invoke()
        assert pump_until(app, lambda: shown(page.map_error))
        page._map_problem("")
    assert _measure_windows(app) == [] and app.errors == []


def test_photo_is_prepared_outside_the_main_thread(app, page, monkeypatch):
    image = fake_image()
    image[10, 20] = (1, 2, 3)  # BGR
    _img, box, ppm = mapmeasure.prepare((image, (0, 0, *SCREEN)))
    assert box == (0, 0, *SCREEN) and ppm.startswith(b"P6 800 600 255\n")
    header = len(b"P6 800 600 255\n")
    pixel = header + (10 * SCREEN[0] + 20) * 3
    assert ppm[pixel:pixel + 3] == bytes((3, 2, 1))  # RGB
    bgra = np.dstack([image, np.full(image.shape[:2], 255, np.uint8)])
    assert mapmeasure.prepare((bgra, box))[2] == ppm
    assert mapmeasure.prepare(("pas une image", box))[2] is None
    assert mapmeasure.prepare((np.zeros((4, 4), np.float32), box))[2] is None

    threads: list[bool] = []
    real = mapmeasure.prepare

    def spy(shot):
        threads.append(threading.current_thread() is threading.main_thread())
        return real(shot)

    monkeypatch.setattr(mapmeasure, "grab_screen", lambda _i=1: (image, (0, 0, *SCREEN)))
    monkeypatch.setattr(mapmeasure, "prepare", spy)
    monkeypatch.setattr(flags_mod, "to_photo", lambda *a, **k: pytest.fail("image refaite ici"))
    measure = open_measure(app, page)
    assert threads == [False]
    assert measure._photo.width() == SCREEN[0] and measure._photo.height() == SCREEN[1]
    measure.close()


def test_quick_entry_is_refused_during_the_photo_and_the_measure(app, page, monkeypatch):
    started, release = threading.Event(), threading.Event()

    def slow(_index: int = 1):
        started.set()
        release.wait(2.0)
        return fake_image(), (0, 0, *SCREEN)

    monkeypatch.setattr(mapmeasure, "grab_screen", slow)
    assert not page.overlay_var.get()
    page.map_button.invoke()
    assert pump_until(app, started.is_set)
    app.engine.post("hotkey", "arty_quick")  # pendant la photo
    pump(app, 0.1)
    assert page.overlay is None and not page.overlay_var.get()  # rien sur la photo
    release.set()
    assert pump_until(app, lambda: page.measure is not None)
    pump(app, 0.1)
    page.quick_button.invoke()  # pendant la mesure
    app.engine.post("hotkey", "arty_quick")
    pump(app, 0.1)
    assert page.overlay is None and not page.overlay_var.get()
    assert app.focus_get() is not None and str(app.focus_get()).startswith(str(page.measure))
    page.measure.close()
    pump(app, 0.1)
    page.quick_button.invoke()  # après : de nouveau possible
    assert pump_until(app, lambda: page.overlay is not None and page.overlay.quick)
    page.overlay.end_quick()


def test_quick_entry_mutes_buttons_and_hotkeys_while_typing(tmp_path, monkeypatch):
    a, page = _app_with_config(tmp_path, {"pads": [{**PAD_RIRE, "key": "6"}],
                                          "hotkeys": {"play": "1"}})
    try:
        played: list[str] = []
        monkeypatch.setattr(a.engine, "play_pad", lambda pad_id: played.append(pad_id) or True)
        monkeypatch.setattr(a.engine, "trigger", lambda *x, **k: played.append("play") or True)
        a.rebind_inputs()
        a.inputs._dispatch("6")
        assert played == ["p1"]
        played.clear()

        page.quick_button.invoke()
        assert pump_until(a, lambda: page.overlay is not None and page.overlay.quick)
        over = page.overlay
        assert over.quick and a.inputs.fire_key == "mouse_left"  # le tir à la souris reste branché
        for key in "612":  # le joueur tape 612
            a.inputs._dispatch(key)
        pump(a, 0.2)
        assert played == []
        over.entry_var.set("612")
        over.submit_quick()
        pump(a, 0.1)
        a.inputs._dispatch("6")
        a.inputs._dispatch("1")
        assert played == ["p1", "play"]  # tout est rebranché après Entrée
        assert a.cfg["arty_distance"] == 612

        played.clear()  # même chose avec Échap
        page.quick_entry()
        a.inputs._dispatch("6")
        over.end_quick()
        a.inputs._dispatch("6")
        assert played == ["p1"]

        played.clear()  # saisie oubliée : abandonnée toute seule, tout est rebranché
        monkeypatch.setattr(overlay_mod, "QUICK_TIMEOUT_MS", 50)
        page.quick_entry()
        assert over.quick
        assert pump_until(a, lambda: not over.quick, 2.0)
        a.inputs._dispatch("6")
        assert played == ["p1"]
    finally:
        _close(a)


DAMAGED = {
    "pos_dict": {"arty_overlay": True, "arty_overlay_ok": True, "arty_overlay_pos": {"x": 10, "y": 20}},
    "pos_inf": '{"config_version": 2, "arty_overlay": true, "arty_overlay_ok": true, '
               '"arty_overlay_pos": [1e999, 5]}',
    "pos_nan": '{"config_version": 2, "arty_overlay": true, "arty_overlay_ok": true, '
               '"arty_overlay_pos": [NaN, 5]}',
    "scale_inf": '{"config_version": 2, "arty_scale": {"screen": [1e999, 600], "m_per_px": 2.0}}',
    "mapgun_inf": '{"config_version": 2, "arty_scale": {"screen": [800, 600], "m_per_px": 2.0}, '
                  '"arty_map_gun": {"screen": [800, 600], "pos": [1e999, 3]}}',
    "mapgun_screen_inf": '{"config_version": 2, "arty_scale": {"screen": [800, 600], '
                         '"m_per_px": 2.0}, "arty_map_gun": {"screen": [1e999, 3], "pos": [1, 3]}}',
}


@pytest.mark.parametrize("case", sorted(DAMAGED))
def test_more_damaged_settings(tmp_path, fake_grab, case):
    a, page = _app_with_config(tmp_path, DAMAGED[case])
    try:
        pump(a, 0.2)
        assert a.errors == []
        if case.startswith("pos"):
            assert page.overlay is not None and page.overlay.shown
            x, y = page.overlay.position()
            assert 0 <= x <= a.winfo_screenwidth() and 0 <= y <= a.winfo_screenheight()
            page.overlay_var.set(False)
            page.overlay_var.set(True)
            pump(a, 0.1)
            assert page.overlay.shown and a.errors == []
        measure = open_measure(a, page)  # la mesure s'ouvre (pas de faux « photo impossible »)
        assert not shown(page.map_error)
        expected = "scale" if case == "scale_inf" else "gun" if case.startswith("mapgun") else None
        if expected:
            assert measure.mode == expected
        measure.close()
        pump(a, 0.1)
        assert a.errors == []
    finally:
        _close(a)


def test_overlay_drag_cut_by_the_photo_does_not_stay_stuck(app, page, fake_grab):
    page.overlay_var.set(True)
    pump(app, 0.2)
    over = page.overlay
    over._press(type("Evenement", (), {"x_root": 130, "y_root": 160})())
    measure = open_measure(app, page)
    measure.close()
    pump(app, 0.1)
    assert over._drag is None and over._top_job is not None


# ============================================================================ F4 d'office
@pytest.mark.parametrize("already_done, expected", [(False, ""), (True, "f4")])
def test_old_default_f4_is_dropped_once(tmp_path, already_done, expected):
    """Les versions 2.0.0 à 2.1.0 mettaient F4 d'office : en pleine partie de War Thunder,
    F4 ouvrait une fenêtre qui couvre l'écran et prend les clics. Il est enlevé une seule fois ;
    un F4 choisi ensuite par le joueur est gardé."""
    data = {"hotkeys": {"arty_map": "f4"}}
    if already_done:
        data[page_mod.OLD_F4_DONE] = True
    (tmp_path / "config.json").write_text(json.dumps(data), encoding="utf-8")
    a = app_mod.App(tmp_path, network=False, listen=False, strict_threads=True)
    try:
        a.geometry("+0+0")
        a.show_page("artillery")
        pump(a, 0.2)
        assert a.cfg["hotkeys"]["arty_map"] == expected
        assert a.cfg[page_mod.OLD_F4_DONE] is True
        assert a.key_users("f4") == ([] if expected == "" else a.key_users("f4"))
        # dit une fois en clair (pas seulement dans le journal d'activité)
        said = [t.text for t in a.toasts.toasts if t.text == page_mod.OLD_F4_TOAST]
        assert len(said) == (1 if expected == "" else 0)
        if said:
            assert [t.kind for t in a.toasts.toasts if t.text == page_mod.OLD_F4_TOAST] == ["warn"]
    finally:
        _close(a)
