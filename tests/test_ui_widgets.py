"""Essais des composants communs de l'interface (ui/widgets.py) : fenêtres, choix de touche,
vumètre, choix de la nation. À lancer avec un écran : ``xvfb-run -a pytest tests/test_ui_widgets.py``.
"""

from __future__ import annotations

import sys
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


def test_screen_helpers_never_break_when_windows_answers_badly(app, monkeypatch):
    """Si Windows répond mal (ctypes qui refuse un argument…), on garde des valeurs par défaut :
    une fenêtre doit toujours pouvoir s'ouvrir."""
    import ctypes

    def broken():
        raise ctypes.ArgumentError("argument 1: mauvais type")

    monkeypatch.setattr(widgets, "_user32", broken)
    monkeypatch.setattr(widgets.sys, "platform", "win32")
    area = widgets.work_area(app)
    extra = widgets.frame_extra(app)
    monkeypatch.undo()
    assert area == (0, 0, app.winfo_screenwidth(), app.winfo_screenheight() - widgets.px(48))
    assert extra == (0, widgets.px(32))


def _tall_dialog(app, lines: int = 40, wide: int = 0):
    dlg = widgets.Dialog(app, "Très grande fenêtre", modal=False)
    labels = [tk.ttk.Label(dlg.body, text=f"Ligne {i} " + "x" * wide) for i in range(lines)]
    for label in labels:
        label.pack(anchor="w")
    save = dlg.add_button("Enregistrer", lambda: dlg.close("ok"))
    return dlg, labels, save


def _frame_box(dlg, extra_w: int, extra_h: int) -> tuple[int, int, int, int]:
    """Cadre de la fenêtre (barre de titre comprise), comme ``frame_extra`` le compte."""
    x, y = _geometry_xy(dlg)
    return x, y, x + dlg.winfo_width() + extra_w, y + dlg.winfo_height() + extra_h


def test_dialog_taller_than_the_screen_scrolls_and_keeps_its_buttons(app, monkeypatch):
    """ECRAN-1 : sur un portable avec « Très grande », l'éditeur dépassait sous la barre des
    tâches : « Enregistrer » était caché, la voix enregistrée perdue. La fenêtre prend la place
    qu'il y a, ses boutons restent visibles et le contenu défile (barre + molette)."""
    monkeypatch.setattr(widgets, "work_area", lambda _w: (0, 0, 1366, 708))
    monkeypatch.setattr(widgets, "frame_extra", lambda _w: (16, 30))
    dlg, labels, save = _tall_dialog(app, lines=60)
    dlg.update_idletasks()
    assert dlg.winfo_reqheight() + 30 > 708  # elle ne tiendrait pas
    dlg.show()
    pump(app, 0.2)
    left, top, right, bottom = _frame_box(dlg, 16, 30)
    assert top >= 0 and bottom <= 708 and left >= 0 and right <= 1366
    assert dlg.scrolling and dlg.can_scroll()
    # « Enregistrer » est entier, au-dessus du bas de la zone de travail
    assert save.winfo_viewable()
    assert save.winfo_rooty() + save.winfo_height() <= 708 - 0
    assert save.winfo_rooty() + save.winfo_height() <= dlg.winfo_rooty() + dlg.winfo_height()
    # la dernière ligne n'est pas visible d'abord ; la molette (ou see) la montre
    view_bottom = dlg.holder.winfo_rooty() + dlg.holder.winfo_height()
    assert labels[-1].winfo_rooty() > view_bottom
    dlg.scroll(1000)
    pump(app, 0.1)
    assert dlg.holder.yview()[1] == 1.0
    assert labels[-1].winfo_rooty() + labels[-1].winfo_height() <= view_bottom
    dlg.close()


def test_dialog_wider_than_the_screen_keeps_its_close_cross_visible(app, monkeypatch):
    """ECRAN (oublié) : une fenêtre plus large que l'écran débordait à droite, sa ✕ avec. Elle
    reste entière dans l'écran, le contenu défile de côté."""
    monkeypatch.setattr(widgets, "work_area", lambda _w: (0, 0, 800, 600))
    monkeypatch.setattr(widgets, "frame_extra", lambda _w: (16, 30))
    dlg, labels, save = _tall_dialog(app, lines=3, wide=400)
    dlg.update_idletasks()
    assert dlg.winfo_reqwidth() + 16 > 800
    dlg.show()
    pump(app, 0.2)
    left, top, right, bottom = _frame_box(dlg, 16, 30)
    assert left >= 0 and right <= 800 and bottom <= 600  # la ✕ (en haut à droite) est à l'écran
    assert dlg.scrolling and dlg.holder.xview()[1] < 1.0  # on peut aller voir à droite
    assert save.winfo_rootx() + save.winfo_width() <= 800
    dlg.close()


def test_dialog_that_fits_is_left_as_it_was(app, monkeypatch):
    """Une fenêtre qui tient garde sa taille naturelle, sans barre de défilement."""
    monkeypatch.setattr(widgets, "work_area", lambda _w: (0, 0, 1366, 708))
    monkeypatch.setattr(widgets, "frame_extra", lambda _w: (16, 30))
    dlg, _labels, _save = _tall_dialog(app, lines=3)
    dlg.update_idletasks()
    wanted = (dlg.winfo_reqwidth(), dlg.winfo_reqheight())
    dlg.show()
    pump(app, 0.2)
    assert not dlg.scrolling and not dlg.can_scroll()
    assert (dlg.winfo_width(), dlg.winfo_height()) == wanted
    assert _geometry_xy(dlg) == dlg._place()
    dlg.close()


def test_dialog_that_grows_after_opening_still_fits(app, monkeypatch):
    """Le contenu grandit après l'ouverture (une partie qui s'affiche) : la fenêtre revient
    dans l'écran toute seule, et défile si elle est devenue trop haute."""
    monkeypatch.setattr(widgets, "work_area", lambda _w: (0, 0, 1366, 708))
    monkeypatch.setattr(widgets, "frame_extra", lambda _w: (16, 30))
    dlg, _labels, save = _tall_dialog(app, lines=3)
    dlg.show()
    pump(app, 0.2)
    assert not dlg.scrolling
    tk.Frame(dlg.body, width=300, height=1200).pack()
    assert wait_for(app, lambda: dlg.scrolling, 3.0)
    pump(app, 0.2)
    left, top, right, bottom = _frame_box(dlg, 16, 30)
    assert top >= 0 and bottom <= 708 and right <= 1366
    assert save.winfo_rooty() + save.winfo_height() <= 708
    dlg.close()


def test_dialog_that_grows_but_fits_is_pushed_back_by_its_frame_corner(app, monkeypatch):
    """Elle grandit, dépasse en bas mais tient encore : on la remonte juste assez. Sous Windows,
    le contenu commence sous la barre de titre (8 px à droite, 31 px plus bas que le coin du
    cadre) : la fenêtre ne doit pas glisser de ces 8 px à droite à chaque fois, et son cadre
    entier doit finir au-dessus de la barre des tâches."""
    monkeypatch.setattr(widgets, "work_area", lambda _w: (0, 0, 1366, 708))
    monkeypatch.setattr(widgets, "frame_extra", lambda _w: (16, 39))
    dlg, _labels, _save = _tall_dialog(app, lines=3)
    # comme sous Windows : la place du contenu n'est pas celle du coin du cadre
    monkeypatch.setattr(widgets.Dialog, "winfo_rootx",
                        lambda self: _geometry_xy(self)[0] + 8, raising=False)
    monkeypatch.setattr(widgets.Dialog, "winfo_rooty",
                        lambda self: _geometry_xy(self)[1] + 31, raising=False)
    dlg.show()
    pump(app, 0.2)
    dlg.geometry("+200+300")
    pump(app, 0.2)
    assert _geometry_xy(dlg) == (200, 300)
    tk.Frame(dlg.body, width=10, height=300).pack()  # elle grandit : son bas passe sous 708
    pump(app, 0.3)
    x, y = _geometry_xy(dlg)
    assert not dlg.scrolling
    assert x == 200  # pas déplacée de côté
    assert y + dlg.winfo_height() + 39 <= 708  # le cadre entier est au-dessus de la barre
    assert y >= 300 - 300  # (remontée juste assez)
    dlg.close()


# ---------------------------------------------------------------- questions « danger » (EDITEUR-3)
def _answer(app, monkeypatch, action, **kw):
    """Ouvre ``confirm`` et y fait ``action(fenêtre)`` dès qu'elle s'affiche ; rend la réponse."""
    seen = {}

    def auto(dlg):
        try:
            seen["focus"] = dlg.focus_get()
            seen["safe"] = getattr(dlg, "cancel_button", None)
            seen["safe_text"] = str(seen["safe"].cget("text")) if seen["safe"] else ""
            action(dlg)
        finally:
            if not dlg.closed:  # (jamais de fenêtre restée ouverte : l'essai attendrait sans fin)
                seen["unanswered"] = True
                dlg.close(None)

    monkeypatch.setattr(widgets.Dialog, "auto", auto)
    answer = widgets.confirm(app, "Fermer sans enregistrer ?", "Ta voix sera perdue.", **kw)
    return (None if seen.get("unanswered") else answer), seen


def _press(sequence):
    """Appuie sur une touche dans la fenêtre, là où est le clavier (comme un vrai appui)."""
    def action(dlg):
        dlg.focus_force()
        (dlg.initial_focus if getattr(dlg, "initial_focus", None) else dlg).focus_force()
        dlg.update()
        (dlg.focus_get() or dlg).event_generate(sequence)
    return action


def test_enter_in_a_danger_question_picks_the_safe_button(app, monkeypatch):
    """EDITEUR-3 : Échap dans l'éditeur, puis Entrée par réflexe, jetait la voix tout juste
    enregistrée (Entrée appuyait sur le bouton rouge). Dans une question « danger », Entrée
    choisit toujours le bouton sûr, qui a le clavier dès l'ouverture."""
    kw = {"ok_text": "Fermer sans enregistrer", "cancel_text": "Continuer", "danger": True}
    answer, seen = _answer(app, monkeypatch, _press("<Return>"), **kw)
    assert answer is False
    assert seen["focus"] is seen["safe"]  # on voit quel bouton Entrée choisit
    assert seen["safe_text"] == "Continuer"
    # même avec le clavier sur le bouton rouge (Tab), et avec l'Entrée du pavé numérique
    def on_red(d):
        d.ok_button.focus_force()
        d.update()
        d.ok_button.event_generate("<Return>")

    answer, _ = _answer(app, monkeypatch, on_red, **kw)
    assert answer is False
    if sys.platform != "win32":  # (sous Windows, l'Entrée du pavé numérique arrive comme Entrée)
        answer, _ = _answer(app, monkeypatch, _press("<KP_Enter>"), **kw)
        assert answer is False
    # un vrai clic sur le bouton rouge fait toujours la chose
    answer, _ = _answer(app, monkeypatch, lambda d: d.ok_button.invoke(), **kw)
    assert answer is True
    # une question sans danger : Entrée dit toujours oui
    answer, _ = _answer(app, monkeypatch, _press("<Return>"), ok_text="Oui")
    assert answer is True


# ---------------------------------------------------------------- choix de touche
def _fake_app(root):
    toasts: list[tuple[str, str]] = []
    fake = types.SimpleNamespace(
        toasts=toasts, key_users=lambda _name: [], rebind_inputs=lambda: None,
        toast=lambda text, kind="info", ms=3500, **_kw: toasts.append((kind, text)))
    return fake


def test_push_to_talk_picker_refuses_a_key_the_app_cannot_press(app, monkeypatch):
    """ENTREES-6 : « Pavé 5 » était accepté pour la touche pour parler, mais l'appli ne savait pas
    l'appuyer : le son partait sans que le jeu ou Discord transmette. Elle est refusée, avec un
    message simple, tant que l'appli ne sait pas l'appuyer."""
    fake = _fake_app(app)
    var = tk.StringVar(master=app, value="f8")
    picker = widgets.KeyPicker(app, fake, var, must_press=True, mouse=True)
    real = inputs.PushToTalk._resolve
    monkeypatch.setattr(inputs.PushToTalk, "_resolve",
                        staticmethod(lambda name: None if name == "num5" else real(name)))
    assert picker.choose("num5") is False
    assert var.get() == "f8"
    assert fake.toasts == [("error", "L'appli ne sait pas appuyer sur la touche Pavé 5 pour toi. "
                                     "Choisis-en une autre.")]
    assert picker.choose("f9") is True and var.get() == "f9"
    assert picker.choose("") is True and var.get() == ""  # « pas de touche » reste possible
    # sans l'option (raccourcis, touche de tir) : rien n'est refusé
    other = widgets.KeyPicker(app, fake, tk.StringVar(master=app, value=""))
    assert other.choose("num5") is True
    picker.destroy()
    other.destroy()


def test_can_press_follows_the_push_to_talk(monkeypatch):
    assert widgets.can_press("") is True
    if inputs.keyboard is None:  # pas de clavier simulé ici : on ne refuse rien
        assert widgets.can_press("num5") is True
        return
    for name in ("f8", "a", "mouse_left", "num5", "vk65", "zzz"):
        assert widgets.can_press(name) == (inputs.PushToTalk._resolve(name) is not None)
    monkeypatch.setattr(inputs, "keyboard", None)
    assert widgets.can_press("zzz") is True


def test_can_press_asks_the_push_to_talk_itself(monkeypatch):
    """La touche est refusée selon la règle de la touche pour parler (PushToTalk.can_hold) :
    sous Windows, « 1 » sur un clavier AZERTY demande Maj, l'appli ne sait pas l'appuyer."""
    if inputs.keyboard is None:  # pas de clavier simulé ici : on ne refuse rien
        pytest.skip("pas de clavier simulé")
    asked: list[str] = []

    def can_hold(name):
        asked.append(name)
        return name != "1"

    monkeypatch.setattr(inputs.PushToTalk, "can_hold", staticmethod(can_hold))
    assert widgets.can_press("1") is False and widgets.can_press("f8") is True
    assert asked == ["1", "f8"]


def test_typing_keys_are_letters_digits_and_space():
    for name in ("a", "Z", "5", "&", "é", "space", "ù"):
        assert widgets.is_typing_key(name), name
    for name in ("", "f8", "num5", "mouse_x1", "enter", "ctrl_l", "vk65", "page_up"):
        assert not widgets.is_typing_key(name), name


def test_play_key_on_a_letter_warns_that_it_also_fires_while_typing(app):
    """ENTREES-8 : un son sur « A » part aussi quand le joueur écrit dans Discord ou le tchat :
    on le prévient au moment du choix, sans refuser la touche."""
    fake = _fake_app(app)
    var = tk.StringVar(master=app, value="")
    picker = widgets.KeyPicker(app, fake, var, warn_typing=True, compact=True)
    assert picker.choose("a") is True and var.get() == "a"
    # (F1 à F3 changent de place dans Hell Let Loose, F12 prend une photo, F6 à F10 servent déjà
    # à l'appli : pas conseillées)
    assert fake.toasts == [("warn", "Attention : A sert aussi à écrire. Le son partira aussi quand "
                                    "tu écris dans Discord ou le tchat du jeu. Mieux vaut le pavé "
                                    "numérique, ou une touche comme F5 ou F11.")]
    fake.toasts.clear()
    assert picker.choose("space") is True
    assert fake.toasts and "Espace sert aussi à écrire" in fake.toasts[0][1]
    fake.toasts.clear()
    for name in ("f8", "num3", ""):
        assert picker.choose(name) is True
    assert fake.toasts == []  # F1…F12, pavé numérique, rien : pas d'avertissement
    # « Pause », « Nation suivante »… (option non demandée) : jamais d'avertissement
    quiet = widgets.KeyPicker(app, fake, tk.StringVar(master=app, value=""))
    assert quiet.choose("p") is True and fake.toasts == []
    picker.destroy()
    quiet.destroy()


def test_fire_key_picker_without_clear_cannot_be_emptied(app, box):
    """TEXTES-2 : la touche de tir ne doit pas pouvoir être enlevée (le bandeau disait « Prêt »
    alors qu'aucun son ne partait plus au tir) : sans ✕, et ``clear()`` ne vide rien."""
    fake = _fake_app(app)
    var = tk.StringVar(master=app, value="mouse_left")
    picker = widgets.KeyPicker(box, fake, var, mouse=True, allow_clear=False)
    picker.pack()
    pump(app, 0.05)
    assert not picker.clear_button.winfo_ismapped()
    picker.clear()
    assert var.get() == "mouse_left"
    assert picker.choose("mouse_x1") is True and var.get() == "mouse_x1"
    usual = widgets.KeyPicker(box, fake, tk.StringVar(master=app, value="f8"))
    usual.pack()
    pump(app, 0.05)
    assert usual.clear_button.winfo_ismapped()
    usual.clear()
    assert usual.variable.get() == ""
    picker.destroy()
    usual.destroy()


# ---------------------------------------------------------------- vumètre (PERFORMANCE-13)
def test_vu_meter_redraws_only_when_the_bar_moves(app, box):
    meter = widgets.VuMeter(box, width=110, height=8)
    meter.pack()
    pump(app, 0.05)
    calls: list[tuple] = []
    real_coords = meter.coords

    def counting(*args):
        if len(args) > 1:  # coords(objet, x0, y0, x1, y1) : un vrai changement de dessin
            calls.append(args)
        return real_coords(*args)

    meter.coords = counting
    meter.set(0.5)
    assert calls  # le niveau monte : dessiné
    width = meter.winfo_width()
    bar = meter.coords(meter._bar)
    assert round(bar[2]) == round(width * meter.level)
    calls.clear()
    # un niveau à peine différent : la barre ne bouge pas d'un pixel, rien n'est redessiné
    level = meter.level
    meter.set(0.5 * (1 + 1e-4))
    assert meter.level != level
    assert calls == []
    # le niveau retombe : la barre bouge, elle est redessinée
    for _ in range(3):
        meter.set(0.0)
    assert calls
    assert round(meter.coords(meter._bar)[2]) == round(width * meter.level)
    # le thème change : tout est redessiné, même sans mouvement
    calls.clear()
    meter.event_generate("<<ThemeChanged>>")
    assert calls
    meter.destroy()


# ---------------------------------------------------------------- choix de la nation (PARCOURS-13)
def test_compact_flag_row_names_the_all_nations_tile(app, box):
    """Dans « Mes sons », la rangée de drapeaux n'a pas de noms : le drapeau de « Toutes les
    nations » (inventé) n'était qu'un nombre. Il porte maintenant le mot « Toutes »."""
    picker = widgets.NationPicker(box, include_auto=False, include_common=True, columns=11,
                                  flag=(42, 28), show_names=False)
    picker.pack(fill="x")
    common = picker.tiles["common"]
    assert common.badge_label.cget("text") == "Toutes"
    picker.set_badges({"france": "0", "common": "3"})
    pump(app, 0.1)
    assert common.badge_label.cget("text") == "Toutes · 3"
    assert picker.tiles["france"].badge_label.cget("text") == "0"  # les vrais drapeaux : le nombre
    assert common.badge_label.winfo_width() >= common.badge_label.winfo_reqwidth()
    # avec les noms (fenêtre « Ranger ce son ailleurs ») : rien ne change
    named = widgets.NationPicker(box, include_auto=False, include_common=True)
    named.set_badges({"common": "3"})
    assert named.tiles["common"].badge_label.cget("text") == "3"
    assert named.tiles["common"].text_label.cget("text") == "Toutes"
    picker.destroy()
    named.destroy()


# ---------------------------------------------------------------- touche en double (BOUTONS-2)
def _pads(app, *pads):
    app.cfg["pads"] = [{"id": pid, "label": label, "key": key, "file": ""}
                       for pid, label, key in pads]


def test_key_clash_says_which_one_really_works(app):
    """BOUTONS-2 : l'appli disait seulement « sert aussi pour », alors qu'une seule des deux
    choses part. Elle dit laquelle, avec les règles de l'écoute du clavier : raccourci de
    l'appli avant bouton, puis le premier bouton de la liste ; la touche de tir fait les deux."""
    app.cfg["hotkeys"]["play"] = "f8"
    app.cfg["hotkeys"]["stop"] = "f18"
    app.cfg["fire_key"] = "f17"
    _pads(app, ("p1", "La 440", "f13"), ("p2", "Doublon", "f13"), ("p3", "Sur stop", "f18"),
          ("p4", "Tir", "f17"))
    clash = lambda key, me=None: widgets.key_clash(app, key, me).replace("\u00a0", " ")  # noqa: E731
    assert clash("f13", "pad:p2") == ("F13 sert aussi pour le bouton « La 440 ». Avec F13, c'est "
                                      "le bouton « La 440 » qui marchera, pas ce bouton.")
    assert clash("f13", "pad:p1").endswith("c'est ce bouton qui marchera, pas le bouton « Doublon ».")
    assert "c'est « Couper tous les sons » qui marchera, pas ce bouton." in clash("f18", "pad:p3")
    assert clash("f17", "pad:p4") == ("F17 sert aussi pour le tir. Chaque tir lancera aussi ce "
                                      "bouton. Et ton son de tir risque de ne plus partir, car "
                                      "un son joue déjà.")
    assert "Chaque tir lancera aussi le bouton « Tir »." in clash("f17", "fire_key")
    # le bandeau des Réglages (simple constat) : dit une seule fois que c'est la touche de tir
    assert clash("f17") == ("F17 sert pour le bouton « Tir » et le tir. Chaque tir lancera aussi "
                            "le bouton « Tir ». Et ton son de tir risque de ne plus partir, car "
                            "un son joue déjà.")
    assert clash("f9", "hotkey:toggle") == ""  # rien en double
    # simple constat (bandeau des Réglages) : qui gagne, sans « ce bouton »
    assert clash("f13") == ("F13 sert pour le bouton « La 440 » et le bouton « Doublon ». Avec "
                            "F13, c'est le bouton « La 440 » qui marchera, pas le bouton « Doublon ».")


def test_key_picker_on_a_pad_tells_which_one_wins(app, box, monkeypatch):
    """Au choix de la touche, le message dit ce qui va vraiment se passer."""
    _pads(app, ("p1", "La 440", "f13"), ("p2", "Doublon", ""))
    seen: list[tuple[str, str]] = []
    monkeypatch.setattr(app, "toast",
                        lambda text, kind="info", ms=3500, **_kw: seen.append((kind, text)))
    var = tk.StringVar(master=app, value="")
    picker = widgets.KeyPicker(box, app, var, compact=True, who="pad:p2")
    assert picker.choose("f13") is True  # accepté (le joueur veut peut-être échanger)
    assert seen and seen[0][0] == "warn"
    text = seen[0][1].replace("\u00a0", " ")
    assert "c'est le bouton « La 440 » qui marchera, pas ce bouton." in text
    picker.destroy()


def test_game_keys_warn_that_the_game_gets_them_too(app):
    """RACCOURCIS-2 : l'appli ne garde jamais une touche pour elle, le jeu la reçoit aussi. F1 à
    F3 changent de place dans le char (Hell Let Loose), F12 prend une photo (War Thunder,
    Steam) : prévenu au choix. La touche de tir et la touche pour parler (des touches du jeu
    par nature) ne préviennent pas."""
    fake = _fake_app(app)
    picker = widgets.KeyPicker(app, fake, tk.StringVar(master=app, value=""), compact=True)
    for key in ("f1", "f2", "f3"):
        fake.toasts.clear()
        assert picker.choose(key) is True
        assert fake.toasts == [("warn", widgets.GAME_KEY_WARNINGS[key])]
        assert "Hell Let Loose" in fake.toasts[0][1] and "changent ta place" in fake.toasts[0][1]
    fake.toasts.clear()
    assert picker.choose("f12") is True
    assert "photo" in fake.toasts[0][1] and "Steam" in fake.toasts[0][1]
    fake.toasts.clear()
    for key in ("f5", "f8", "f11", "num4"):
        assert picker.choose(key) is True
    assert fake.toasts == []
    # l'infobulle le rappelle au moment du choix
    assert widgets.GAME_GETS_KEY in picker._compact_tip()
    fire = widgets.KeyPicker(app, fake, tk.StringVar(master=app, value=""), mouse=True)
    assert fire.choose("f2") is True and fake.toasts == []
    picker.destroy()
    fire.destroy()


def test_pause_key_has_its_keyboard_name():
    """BOUTONS : la touche Pause du clavier (« Tout couper » au départ) porte le nom écrit sur un
    clavier français, pour ne pas la confondre avec le bouton « Pause » de l'appli."""
    assert widgets.key_label("pause") == "Pause Attn"
    assert widgets.key_label("f9") == "F9"
