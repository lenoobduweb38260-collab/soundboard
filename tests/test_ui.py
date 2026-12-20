"""Essais de fumée de l'interface v2 (socle). À lancer avec un écran : ``xvfb-run -a pytest tests/test_ui.py``.

Sans écran (ou sans sv-ttk), tout le fichier est sauté. Chaque essai ouvre l'appli dans un dossier
temporaire, sans Internet, sans écoute du clavier, avec la vérification « tkinter seulement dans
le fil principal », et vérifie à la fin : aucune erreur attrapée, aucun fil encore vivant.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

tk = pytest.importorskip("tkinter")
pytest.importorskip("sv_ttk")

ROOT = Path(__file__).resolve().parent.parent


def _has_display() -> bool:
    try:
        root = tk.Tk()
    except tk.TclError:
        return False
    root.destroy()
    return True


if not _has_display():
    pytest.skip("pas d'écran : essais de l'interface sautés", allow_module_level=True)

import numpy as np  # noqa: E402

from wt_soundboard import nations, updater  # noqa: E402
from wt_soundboard.ui import app as app_mod  # noqa: E402
from wt_soundboard.ui import flags, theme, widgets  # noqa: E402
from wt_soundboard.ui import pages as pages_pkg  # noqa: E402
from wt_soundboard.ui.pages.base import ErrorPage, Page  # noqa: E402

PAGE_KEYS = ["home", "sounds", "capture", "pads", "voice", "artillery", "settings", "help"]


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


def auto_answer(answer) -> None:
    """Répond tout seul aux fenêtres qui s'ouvrent ; si la réponse ne ferme pas la fenêtre, elle
    est annulée au bout de 2 s (un essai ne doit jamais rester bloqué sur une fenêtre)."""
    def run(dialog) -> None:
        dialog.after(2000, lambda: None if dialog.closed else dialog.cancel())
        answer(dialog)

    widgets.Dialog.auto = run


def load_shots_module():
    spec = importlib.util.spec_from_file_location("wt_ui_shots", ROOT / "tools" / "ui_shots.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def make_app(tmp_path):
    application = app_mod.App(tmp_path, network=False, listen=False, strict_threads=True)
    application.geometry("+0+0")
    pump(application, 0.15)
    return application


def settle(application) -> None:
    """Attend la fin des fils de fond du démarrage (le premier chargement de scipy peut être long
    sur une machine froide) : la fermeture ne leur laisse que 3 secondes."""
    assert wait_for(application, lambda: not application._bg_threads, 60.0)


@pytest.fixture
def app(tmp_path):
    application = make_app(tmp_path)
    yield application
    widgets.Dialog.auto = None
    settle(application)
    errors = list(application.errors)
    violations = list(application.thread_violations)
    application.close()
    assert application.live_threads() == []
    assert errors == []
    assert violations == []


def fake_audio_ok(app, monkeypatch) -> None:
    """Fait croire que le faux micro marche (il n'y a pas de carte son ici)."""
    monkeypatch.setattr(app.engine.audio, "error", None, raising=False)
    monkeypatch.setattr(app.engine.audio, "cable", object(), raising=False)
    monkeypatch.setattr(app.engine.audio, "levels", lambda: {"mic": 0.5, "out": 0.25})
    monkeypatch.setattr(app.engine.audio, "stop", lambda: None)


# ---------------------------------------------------------------- démarrage, pages
def test_starts_in_its_own_folder_with_all_pages(app, tmp_path):
    assert app.base == tmp_path.resolve()
    assert list(app.pages) == PAGE_KEYS
    assert [key for key, _, _ in pages_pkg.NAV] == PAGE_KEYS
    assert app.current_page == "home"
    assert app.title() == "WT Soundboard"
    assert theme.name == "dark"
    assert ("Prêt." in [text for _, text in app.activity])
    for key in PAGE_KEYS:
        app.show_page(key)
        pump(app, 0.05)
        page = app.pages[key]
        assert app.current_page == key
        assert page.visible and page.winfo_ismapped()
        assert not isinstance(page, ErrorPage), f"la page {key} ne s'est pas ouverte"
        assert app.nav[key].active
        assert [k for k, item in app.nav.items() if item.active] == [key]
        others = [p for k, p in app.pages.items() if k != key]
        assert not any(p.visible or p.winfo_ismapped() for p in others)
    app.show_page("pas_une_page")  # ignoré sans erreur
    assert app.current_page == "help"


def test_status_band_says_what_is_wrong_then_ready(app, monkeypatch):
    kind, text, detail = app.status()
    assert kind == "error" and text and detail  # pas de carte son dans ce conteneur
    assert app._status_dot.text == text and app._status_dot.kind == "error"

    fake_audio_ok(app, monkeypatch)
    monkeypatch.setattr(app.engine.library, "files", lambda nation, event: [Path("a.wav")])
    monkeypatch.setattr(app.engine.library, "counts", lambda *a, **k: {"usa": {"reload": 1}})
    app._recount()
    assert app.status()[:2] == ("ok", "Prêt")
    pump(app, 0.5)
    assert app._status_dot.text == "Prêt" and app._status_dot.kind == "ok"
    assert app._meters["mic"].level > app._meters["out"].level > 0  # vumètres vivants

    app.toggle_pause()
    assert wait_for(app, lambda: app._status_dot.text == "En pause")
    assert app.cfg["enabled"] is False
    assert "Reprendre" in app._pause_button.cget("text")
    app.toggle_pause()
    assert wait_for(app, lambda: app._status_dot.text == "Prêt")
    assert "Pause" in app._pause_button.cget("text")

    monkeypatch.setattr(app.engine.library, "files", lambda nation, event: [])
    app._recount()
    assert app.status()[:2] == ("warn", "Aucun son pour cette nation")
    monkeypatch.setattr(app.engine.library, "counts", lambda *a, **k: {})
    app._recount()
    assert app.status()[:2] == ("warn", "Aucun son pour l'instant")
    monkeypatch.setattr(app.engine.audio, "cable", None, raising=False)
    assert app.status()[:2] == ("error", "Faux micro introuvable")


def test_nation_choice(app):
    assert app.nation_mode() == "auto"
    assert app.current_nation() in nations.NATIONS
    app.set_nation("france")
    assert app.cfg["nation_mode"] == "manual" and app.cfg["manual_nation"] == "france"
    assert app.current_nation() == "france" and app.engine.nation == "france"
    pump(app, 0.3)
    assert app._nation_label.cget("text") == "France"
    app.set_nation("auto")
    assert app.nation_mode() == "auto" and app.engine.nation is None
    pump(app, 0.3)
    assert "auto" in app._nation_label.cget("text").lower()
    app.set_nation("atlantide")  # inconnue : ignorée
    assert app.nation_mode() == "auto"


def test_help_page_has_real_content(app):
    app.show_page("help")
    pump(app, 0.2)
    texts: list[str] = []

    def walk(widget) -> None:
        for child in widget.winfo_children():
            try:
                texts.append(str(child.cget("text")))
            except tk.TclError:
                pass
            walk(child)

    walk(app.pages["help"])
    blob = " ".join(texts)
    for needle in ("CABLE", "GeForce Now", "Copier le journal", "F8", "Enregistrer ma voix"):
        assert needle in blob
    for word in ("WASAPI", "loopback", "buffer", "template", "latence"):
        assert word.lower() not in blob.lower()
    assert app.pages["help"].scroller.can_scroll()


def test_broken_page_does_not_stop_the_app(tmp_path, monkeypatch):
    real = pages_pkg._import

    class Boom(Page):
        key = "pads"
        title = "Boutons"

        def build(self) -> None:
            raise RuntimeError("cassé exprès")

    def fake(key):
        if key == "voice":
            raise ImportError("module cassé exprès")
        return Boom if key == "pads" else real(key)

    monkeypatch.setattr(pages_pkg, "_import", fake)
    application = make_app(tmp_path)
    try:
        assert list(application.pages) == PAGE_KEYS
        assert isinstance(application.pages["voice"], ErrorPage)
        assert isinstance(application.pages["pads"], ErrorPage)
        assert any("pads" in line for line in application.errors)
        for key in PAGE_KEYS:
            application.show_page(key)
            pump(application, 0.03)
        assert application.thread_violations == []
        settle(application)
    finally:
        application.close()
    assert application.live_threads() == []


# ---------------------------------------------------------------- messages, fils
def test_toast_shows_stacks_and_goes_away(app):
    app.toast("Son enregistré.", "ok", 150)
    assert [t.text for t in app.toasts.toasts] == ["Son enregistré."]
    assert app.toasts.toasts[0].winfo_manager() == "place"
    assert wait_for(app, lambda: not app.toasts.toasts, 2.0)

    for i in range(5):
        app.toast(f"message {i}", "info", 0)
    assert [t.text for t in app.toasts.toasts] == ["message 2", "message 3", "message 4"]
    app.toast("message 4", "info", 0)  # déjà affiché : pas de doublon
    assert len(app.toasts.toasts) == 3

    clicked = []
    app.toast("Son mis à la corbeille.", "info", 0, action=("Annuler", lambda: clicked.append(1)))
    toast = app.toasts.toasts[-1]
    buttons = [w for w in toast.winfo_children() if isinstance(w, tk.ttk.Button)]
    next(b for b in buttons if b.cget("text") == "Annuler").invoke()
    assert clicked == [1] and toast not in app.toasts.toasts
    app.toasts.clear()
    assert app.toasts.toasts == []


def test_toast_and_log_from_another_thread(app):
    def worker() -> None:
        app.toast("depuis un autre fil", "warn", 0)
        app.log("ligne depuis un autre fil")
        app.show_page("help")
        app.refresh_library()

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join()
    assert wait_for(app, lambda: app.current_page == "help" and app.toasts.toasts)
    assert app.toasts.toasts[0].text == "depuis un autre fil"
    assert "ligne depuis un autre fil" in [text for _, text in app.activity]
    app.toasts.clear()


def test_call_soon_runs_in_main_thread(app):
    seen: list[tuple[int, int]] = []
    main_ident = threading.get_ident()

    def worker(i: int) -> None:
        app.call_soon(lambda n: seen.append((n, threading.get_ident())), i)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert wait_for(app, lambda: len(seen) == 20)
    assert sorted(n for n, _ in seen) == list(range(20))
    assert {ident for _, ident in seen} == {main_ident}


def test_call_soon_error_is_reported_not_fatal(app):
    done = []
    app.call_soon(lambda: 1 / 0)
    app.call_soon(done.append, "suite")
    assert wait_for(app, lambda: done == ["suite"])
    assert len(app.errors) == 1 and "ZeroDivisionError" in app.errors[0]
    assert any(t.kind == "error" for t in app.toasts.toasts)
    app.errors.clear()
    app.toasts.clear()


def test_blocking_dialog_opened_from_a_callback_does_not_freeze_the_loop(app):
    """Une fenêtre bloquante ouverte depuis un rappel (on_done, call_soon) : les fils de travail
    lancés pendant qu'elle est ouverte doivent quand même pouvoir répondre."""
    answers: list = []

    def answer_later(dialog) -> None:
        app.run_bg(lambda: 42, lambda value: dialog.close(value == 42))

    auto_answer(answer_later)
    app.run_bg(lambda: "prêt", lambda _v: answers.append(
        widgets.confirm(app, "Question", "La boucle tourne toujours ?")))
    assert wait_for(app, lambda: answers, 6.0)
    assert answers == [True]
    ticks = app._poll_count
    pump(app, 0.3)
    assert app._poll_count > ticks  # et elle continue après


def test_error_in_a_button_is_logged_and_told(app):
    button = tk.ttk.Button(app.pages["home"].body, text="Boum", command=lambda: 1 / 0)
    button.pack()
    button.invoke()
    assert len(app.errors) == 1 and "ZeroDivisionError" in app.errors[0]
    assert [t.kind for t in app.toasts.toasts] == ["error"]
    button.invoke()  # pas une rafale de messages
    assert len(app.toasts.toasts) == 1
    app.errors.clear()
    app.toasts.clear()


def test_run_bg_result_error_and_busy_text(app):
    main_ident = threading.get_ident()
    gate = threading.Event()
    results: list = []

    def work():
        gate.wait(5)
        return threading.get_ident()

    thread = app.run_bg(work, lambda ident: results.append((ident, threading.get_ident())),
                        busy_text="Je calcule l'effet…")
    pump(app, 0.1)
    assert app._busy_box.winfo_manager() and app._busy_label.cget("text") == "Je calcule l'effet…"
    assert results == []
    gate.set()
    assert wait_for(app, lambda: results)
    worker_ident, callback_ident = results[0]
    assert worker_ident != main_ident and callback_ident == main_ident
    assert not app._busy_box.winfo_manager()
    thread.join(2)
    assert not thread.is_alive() and thread not in app._bg_threads

    failures: list = []
    app.run_bg(lambda: 1 / 0, results.append, failures.append)
    assert wait_for(app, lambda: failures)
    assert isinstance(failures[0], ZeroDivisionError)

    class LibraryError(ValueError):
        pass

    app.run_bg(lambda: (_ for _ in ()).throw(LibraryError("Ce fichier n'est pas un son.")))
    assert wait_for(app, lambda: any(t.kind == "error" for t in app.toasts.toasts))
    assert app.toasts.toasts[-1].text == "Ce fichier n'est pas un son."
    app.toasts.clear()
    app.run_bg(lambda: (_ for _ in ()).throw(KeyError("detail technique")))
    assert wait_for(app, lambda: any(t.kind == "error" for t in app.toasts.toasts))
    assert app.toasts.toasts[-1].text == app_mod.GENERIC_ERROR
    app.toasts.clear()


def test_tkinter_outside_main_thread_is_caught(app):
    caught: list[BaseException] = []

    def worker() -> None:
        try:
            app.title("interdit")
        except BaseException as exc:  # noqa: BLE001
            caught.append(exc)

    thread = threading.Thread(target=worker, name="fil-fautif")
    thread.start()
    thread.join(5)
    assert len(caught) == 1 and isinstance(caught[0], RuntimeError)
    assert "fil-fautif" in str(caught[0]) and "hors du fil principal" in str(caught[0])
    assert len(app.thread_violations) == 1
    app.thread_violations.clear()
    assert app.title() == "WT Soundboard"  # le fil principal, lui, a toujours le droit


# ---------------------------------------------------------------- config
def test_var_is_bound_to_config_and_saved(app, tmp_path):
    cooldown = app.var("cooldown", tk.DoubleVar)
    assert cooldown.get() == app.cfg["cooldown"]
    assert app.var("cooldown", tk.DoubleVar) is cooldown
    calls: list[str] = []
    app.var("cooldown", tk.DoubleVar, on_change=lambda: calls.append("change"))
    cooldown.set(7.5)
    assert app.cfg["cooldown"] == 7.5 and calls == ["change"]
    cooldown.set(7.5)  # même valeur : rien
    assert calls == ["change"]

    play = app.var("hotkeys.play")
    assert play.get() == "f8"
    play.set("f5")
    assert app.cfg["hotkeys"]["play"] == "f5"
    pump(app, 0.1)
    assert "f5" in app.inputs.hotkeys and "f8" not in app.inputs.hotkeys  # rebranché tout seul

    device = app.var("mic_device", transform=lambda s: "" if s == "(automatique)" else s,
                     show=lambda s: s or "(automatique)")
    assert device.get() == "(automatique)" and app.cfg["mic_device"] == ""
    device.set("Micro USB")
    assert app.cfg["mic_device"] == "Micro USB"
    device.set("(automatique)")
    assert app.cfg["mic_device"] == ""

    new = app.var("cle_toute_neuve", tk.IntVar, default=3)
    assert new.get() == 3 and app.cfg["cle_toute_neuve"] == 3
    flag = app.var("autre_cle_neuve", tk.BooleanVar)
    assert flag.get() is False and app.cfg["autre_cle_neuve"] is False

    number = app.var("fire_delay", tk.DoubleVar)
    before = app.cfg["fire_delay"]
    number._tk.globalsetvar(number._name, "pas un nombre")  # champ en cours de frappe
    assert app.cfg["fire_delay"] == before

    assert wait_for(app, lambda: (tmp_path / "config.json").exists()
                    and json.loads((tmp_path / "config.json").read_text("utf-8"))["cooldown"] == 7.5,
                    3.0)
    saved = json.loads((tmp_path / "config.json").read_text("utf-8"))
    assert saved["hotkeys"]["play"] == "f5" and saved["cle_toute_neuve"] == 3


def test_vars_follow_changes_made_by_the_engine(app):
    enabled = app.var("enabled", tk.BooleanVar)
    assert enabled.get() is True
    app.engine.toggle()  # comme le raccourci F9, depuis le moteur
    assert wait_for(app, lambda: enabled.get() is False)
    nation = app.var("manual_nation")
    app.engine.cycle_nation()
    assert wait_for(app, lambda: nation.get() == app.cfg["manual_nation"] != "")


def test_save_failure_is_told_once(app, monkeypatch):
    def boom() -> None:
        raise OSError("disque plein")

    monkeypatch.setattr(app.cfg, "save", boom)
    assert app.save_now() is False
    assert app.save_now() is False
    errors = [t for t in app.toasts.toasts if t.kind == "error"]
    assert len(errors) == 1 and "enregistrer tes réglages" in errors[0].text
    app.toasts.clear()


# ---------------------------------------------------------------- événements du moteur
class SpyPage(Page):
    key = "spy"
    title = "Espion"

    def build(self) -> None:
        self.events: list[tuple[str, object]] = []
        self.calls: list[str] = []

    def on_show(self) -> None:
        self.calls.append("show")

    def on_hide(self) -> None:
        self.calls.append("hide")

    def on_tick(self) -> None:
        self.calls.append("tick")

    def on_close(self) -> None:
        self.calls.append("close")

    def on_event(self, kind, payload) -> None:
        self.events.append((kind, payload))


def test_engine_events_reach_pages_and_are_handled(app, monkeypatch):
    spy = app.add_page(SpyPage)
    stopped: list[int] = []
    monkeypatch.setattr(app.engine, "stop_sounds", lambda *a, **k: stopped.append(1))
    post = app.engine.post

    post("log", "une ligne du moteur")
    post("played", {"event": "reload", "file": "tir.wav", "source": "test", "nation": "france",
                    "path": Path("tir.wav"), "duration": 1.0})
    post("played", {"event": "pad", "file": "rire.wav", "source": "bouton", "nation": None,
                    "path": Path("rire.wav"), "duration": 1.0, "pad": "abc", "label": "Rire"})
    post("scores", {"a": 0.1})
    post("scores", {"a": 0.9})
    post("hotkey", "stop")
    post("hotkey", "save_capture")
    post("sound_error", {"path": Path("casse.wav"), "message": "Fichier abîmé."})
    post("captured", (1920, 1080))
    post("truc_inconnu", 42)
    assert wait_for(app, lambda: ("truc_inconnu", 42) in spy.events)

    kinds = [kind for kind, _ in spy.events]
    lines = [text for _, text in app.activity]
    assert "une ligne du moteur" in lines
    assert any("tir.wav" in line and "France" in line for line in lines)
    assert any("Rire" in line for line in lines)
    assert ("scores", {"a": 0.9}) in spy.events and ("scores", {"a": 0.1}) not in spy.events
    assert stopped == [1]
    assert ("hotkey", "stop") in spy.events and ("hotkey", "save_capture") in spy.events
    assert kinds.count("sound_error") == 1 and ("captured", (1920, 1080)) in spy.events
    assert any("casse.wav" in t.text and t.kind == "warn" for t in app.toasts.toasts)
    app.toasts.clear()

    post("audio_problem", ["monitor"])
    assert wait_for(app, lambda: app.audio_problem == ["monitor"])
    fake_audio_ok(app, monkeypatch)
    assert app.status()[:2] == ("warn", "Le son s'est arrêté")
    pump(app, 0.2)
    assert app._restart_button.winfo_manager()
    assert any("Relancer le son" in [w.cget("text") for w in t.winfo_children()
                                     if isinstance(w, tk.ttk.Button)] for t in app.toasts.toasts)
    post("audio_problem", [])
    assert wait_for(app, lambda: app.audio_problem == [])
    pump(app, 0.2)
    assert not app._restart_button.winfo_manager()
    assert any("reparti" in t.text for t in app.toasts.toasts)
    app.toasts.clear()

    # une page qui plante dans on_event ne bloque pas les autres
    monkeypatch.setattr(app.pages["home"], "on_event",
                        lambda kind, payload: 1 / 0 if kind == "piege" else None)
    post("piege", None)
    assert wait_for(app, lambda: ("piege", None) in spy.events)
    assert len(app.errors) == 1 and "home" in app.errors[0]
    app.errors.clear()
    app.toasts.clear()


def test_page_lifecycle_show_tick_hide_close(tmp_path):
    application = make_app(tmp_path)
    spy = application.add_page(SpyPage)
    assert "spy" in application.nav
    application.show_page("spy")
    assert spy.calls == ["show"]
    assert wait_for(application, lambda: spy.calls.count("tick") >= 3, 3.0)
    ticks = spy.calls.count("tick")
    application.show_page("home")
    assert spy.calls[-1] == "hide"
    pump(application, 0.4)
    assert spy.calls.count("tick") == ticks  # plus de tick quand la page est cachée
    application.refresh_library()
    assert ("library", None) in spy.events
    settle(application)
    application.close()
    assert spy.calls[-1] == "close"
    assert application.live_threads() == []
    assert application.errors == [] and application.thread_violations == []


def test_extra_hotkeys_are_bound_and_conflicts_are_named(app):
    app.cfg["hotkeys"]["arty_map"] = "f4"
    app.hotkey_labels["arty_map"] = "Mesurer sur la carte"
    pad = app.cfg.add_pad(label="Rire", file="pads/rire.wav", key="num1")
    assert app.rebind_inputs() == []
    assert "f4" in app.inputs.dynamic and "num1" in app.inputs.dynamic
    spy = app.add_page(SpyPage)
    app.inputs.dynamic["f4"]()  # comme si la touche était appuyée (fil des raccourcis)
    assert wait_for(app, lambda: ("hotkey", "arty_map") in spy.events)

    assert app.key_users("F8") == [("hotkey:play", "« Jouer un son »")]
    assert app.key_users("num1") == [(f"pad:{pad['id']}", "le bouton « Rire »")]
    assert app.key_users("mouse_left") == [("fire_key", "le tir")]
    assert app.key_users("f4") == [("hotkey:arty_map", "« Mesurer sur la carte »")]
    assert app.key_users("f1") == []
    app.cfg["hotkeys"]["stop"] = "f8"
    assert app.rebind_inputs() == ["f8"]
    assert app.key_conflicts() == [("f8", ["« Jouer un son »", "« Couper tous les sons »"])]


# ---------------------------------------------------------------- fenêtres facultatives, mise à jour
def test_editor_and_recorder_say_soon_when_missing(app):
    for module, opener in (("editor", lambda: app.open_editor(np.zeros(100, np.float32), 44100)),
                           ("record", lambda: app.open_recorder())):
        if importlib.util.find_spec(f"wt_soundboard.ui.dialogs.{module}") is not None:
            continue  # la fenêtre existe maintenant : ses propres essais la couvrent
        assert opener() is None
        assert any("bientôt" in t.text for t in app.toasts.toasts)
        app.toasts.clear()


def test_editor_and_recorder_are_called_when_present(app, monkeypatch):
    calls: list[tuple] = []

    class FakeEditor:
        @staticmethod
        def open_editor(application, x, sr, **kw):
            calls.append(("editor", application, len(x), sr, kw))
            return "fenêtre"

    class FakeRecord:
        @staticmethod
        def open_recorder(application, **kw):
            calls.append(("record", application, kw))
            return "fenêtre"

    import wt_soundboard.ui.dialogs as dialogs

    monkeypatch.setitem(sys.modules, "wt_soundboard.ui.dialogs.editor", FakeEditor)
    monkeypatch.setitem(sys.modules, "wt_soundboard.ui.dialogs.record", FakeRecord)
    monkeypatch.setattr(dialogs, "editor", FakeEditor, raising=False)
    monkeypatch.setattr(dialogs, "record", FakeRecord, raising=False)
    app.set_nation("france")
    saved = lambda path: None  # noqa: E731
    assert app.open_editor(np.zeros(10, np.float32), 48000, name="Tir", on_saved=saved) == "fenêtre"
    assert app.open_recorder(event="ready") == "fenêtre"
    assert calls[0] == ("editor", app, 10, 48000, {"name": "Tir", "nation": "france",
                                                   "event": "reload", "source_path": None,
                                                   "on_saved": saved})
    assert calls[1] == ("record", app, {"nation": "france", "event": "ready", "on_saved": None})


def test_update_is_offered_then_downloaded(app, monkeypatch, tmp_path):
    info = updater.UpdateInfo(True, "https://github.com/x/y/releases/latest/download/WTSoundboard.exe",
                              "01/12/2026", "Nouvelles voix.", 10, "")
    checks: list[str] = []
    monkeypatch.setattr(updater, "check", lambda repo, *a, **k: checks.append(repo) or info)
    app.check_updates(manual=False)
    assert wait_for(app, lambda: app.update_info is info)
    assert app._update_button.winfo_manager()
    assert any("nouvelle version" in t.text for t in app.toasts.toasts)
    app.toasts.clear()

    new_exe = app.base / "WTSoundboard-nouveau.exe"
    downloads: list[tuple] = []

    def fake_download(url, dest, progress=None, **kw):
        downloads.append((url, Path(dest), kw))
        progress(5, 10)
        new_exe.write_bytes(b"MZ")
        return new_exe

    monkeypatch.setattr(updater, "download", fake_download)
    seen: list[str] = []

    def answer(dialog) -> None:
        texts: list[str] = []

        def walk(widget) -> None:
            for child in widget.winfo_children():
                if isinstance(child, tk.ttk.Label):
                    texts.append(str(child.cget("text")))
                walk(child)

        walk(dialog.body)
        seen.append(dialog.title() + " | " + " ".join(texts).replace("\u00a0", " "))
        dialog.close(True)

    auto_answer(answer)
    app.start_update()
    assert wait_for(app, lambda: len(seen) >= 2 and not app._updating)
    assert "01/12/2026" in seen[0] and "Nouvelles voix." in seen[0]
    assert len(checks) == 2  # revérifié juste avant de télécharger
    assert downloads[0][0] == info.url and downloads[0][1] == new_exe
    assert downloads[0][2] == {"expected_size": 10, "expected_sha256": ""}
    assert any("WTSoundboard-nouveau.exe" in text for _, text in app.activity)
    assert not app._busy

    # échec du téléchargement : la phrase de l'erreur est montrée telle quelle
    def failing(url, dest, progress=None, **kw):
        raise updater.UpdateError("Le téléchargement a été coupé. Vérifie ta connexion Internet "
                                  "et réessaie.")

    monkeypatch.setattr(updater, "download", failing)
    seen.clear()
    app.start_update()
    assert wait_for(app, lambda: len(seen) >= 2 and not app._updating)
    assert "Le téléchargement a été coupé." in seen[1]

    # rien de neuf, demandé à la main
    monkeypatch.setattr(updater, "check", lambda repo, *a, **k: updater.UpdateInfo(False, "", "", ""))
    app.check_updates(manual=True)
    assert wait_for(app, lambda: any("dernière version" in t.text for t in app.toasts.toasts))
    assert not app._update_button.winfo_manager()
    app.toasts.clear()
    monkeypatch.setattr(updater, "check", lambda repo, *a, **k: None)
    app.check_updates(manual=True)
    assert wait_for(app, lambda: any("Impossible de vérifier" in t.text for t in app.toasts.toasts))
    app.toasts.clear()


def test_sync_sounds_reports_and_refreshes(app, monkeypatch):
    from wt_soundboard import sync

    spy = app.add_page(SpyPage)
    monkeypatch.setattr(sync, "sync_sounds", lambda repo, dest, branch, progress=None, **k: (
        progress("Téléchargement 1/1 : usa/reload/a.wav"),
        {"downloaded": 1, "unchanged": 0, "removed": 0, "total": 1})[1])
    results: list = []
    app.sync_sounds(on_done=results.append)
    assert app.syncing
    assert wait_for(app, lambda: results)
    assert results[0]["downloaded"] == 1 and not app.syncing and not app._busy
    states = [payload["state"] for kind, payload in spy.events if kind == "sync"]
    assert states == ["start", "done"] and ("library", None) in spy.events
    app.toasts.clear()

    def offline(*a, **k):
        raise OSError("pas de réseau")

    monkeypatch.setattr(sync, "sync_sounds", offline)
    app.sync_sounds(on_done=results.append)
    assert wait_for(app, lambda: len(results) == 2)
    assert results[1] is None
    assert any("GitHub" in t.text and t.kind == "warn" for t in app.toasts.toasts)
    app.toasts.clear()


def test_copy_log_and_theme_switch(app):
    app.log("ligne à copier")
    app.copy_log()
    assert any("Journal copié" in t.text or "Impossible de copier" in t.text
               for t in app.toasts.toasts)
    app.toasts.clear()
    app.show_page("help")
    app.set_theme("light")
    pump(app, 0.3)
    assert theme.name == "light" and theme.colors["bg"] == theme.LIGHT["bg"]
    assert app.cfg["theme"] == "light"
    assert str(app.sidebar.cget("background")) == theme.LIGHT["sidebar"]
    app.set_theme("dark")
    pump(app, 0.3)
    assert theme.name == "dark" and theme.colors["bg"] == theme.DARK["bg"]


# ---------------------------------------------------------------- widgets
def test_flags_exist_for_every_nation_and_differ():
    arrays = {key: flags.flag_array(key, 48, 32) for key in list(nations.NATIONS) + ["auto", "common"]}
    for key, array in arrays.items():
        assert array.shape == (32, 48, 4) and array.dtype == np.uint8, key
        assert array[16, 24, 3] == 255 and array[0, 0, 3] < 255  # plein au centre, coin arrondi
    keys = list(arrays)
    for i, a in enumerate(keys):
        for b in keys[i + 1:]:
            diff = np.abs(arrays[a][..., :3].astype(int) - arrays[b][..., :3].astype(int)).mean()
            assert diff > 12, f"{a} et {b} se ressemblent trop"
    assert np.array_equal(flags.flag_array("pays_inconnu"), flags.flag_array("auto"))
    # quelques couleurs attendues
    assert tuple(arrays["japan"][16, 24, :3]) == (0x2d, 0x00, 0xbc)  # rond rouge (BGR)
    assert tuple(arrays["france"][16, 4, :3]) == (0xa4, 0x55, 0x00)  # bleu à gauche
    assert tuple(arrays["germany"][28, 24, :3]) == (0x00, 0xce, 0xff)  # or en bas
    assert flags.png_bytes(arrays["usa"])[:8] == b"\x89PNG\r\n\x1a\n"


def test_flag_and_status_images_are_cached(app):
    one = flags.flag_image("france", 48, 32, app)
    assert flags.flag_image("france", 48, 32, app) is one
    assert (one.width(), one.height()) == (48, 32)
    assert flags.flag_image("france", 36, 24, app) is not one
    for kind in flags.STATUS_KINDS:
        image = flags.status_image(kind, 18, app)
        assert (image.width(), image.height()) == (18, 18)


def test_demo_page_exercises_every_widget(app):
    shots = load_shots_module()
    demo = app.add_page(shots.DemoPage, nav_text="Démonstration")
    app.show_page("demo")
    pump(app, 0.5)

    # forme d'onde : poignées déplacées à la souris, tête de lecture, sélection bornée
    wave = demo.wave
    assert wave.duration == pytest.approx(1.6, abs=0.01)
    changes: list[tuple[float, float]] = []
    wave.on_change = lambda a, b: changes.append((a, b))
    start, end = wave.get_selection()
    x0, y = int(wave._t2x(start)), wave.winfo_height() // 2
    wave.event_generate("<ButtonPress-1>", x=x0, y=y)
    wave.event_generate("<B1-Motion>", x=x0 + 90, y=y)
    wave.event_generate("<ButtonRelease-1>", x=x0 + 90, y=y)
    new_start, new_end = wave.get_selection()
    assert new_start > start + 0.05 and new_end == end and changes and changes[-1] == (new_start, new_end)
    x1 = int(wave._t2x(new_end))
    wave.event_generate("<ButtonPress-1>", x=x1, y=y)
    wave.event_generate("<B1-Motion>", x=0, y=y)  # la fin ne passe pas devant le début
    wave.event_generate("<ButtonRelease-1>", x=0, y=y)
    assert wave.get_selection()[1] == pytest.approx(new_start + wave.MIN_LENGTH)
    seeks: list[float] = []
    wave.on_seek = seeks.append
    wave.event_generate("<ButtonPress-1>", x=int(wave._t2x(1.5)), y=y)
    wave.event_generate("<ButtonRelease-1>", x=int(wave._t2x(1.5)), y=y)
    assert seeks and seeks[0] == pytest.approx(1.5, abs=0.02)
    wave.set_selection(5.0, -3.0)  # hors du son, à l'envers : ramené dans les bornes
    assert wave.get_selection() == (0.0, pytest.approx(wave.duration))
    wave.set_selection(float("nan"), 1.0)  # illisible : ignoré
    assert wave.get_selection() == (0.0, pytest.approx(wave.duration))
    wave.set_playhead(99)
    assert wave._playhead == pytest.approx(wave.duration)
    wave.set_playhead(None)
    wave.set_audio(np.zeros((2000, 2), np.float32), 8000)  # stéréo acceptée
    assert wave.duration == pytest.approx(0.25)
    wave.clear()
    assert wave.duration == 0.0 and wave.get_selection() == (0.0, 0.0)
    wave.event_generate("<ButtonPress-1>", x=10, y=y)  # clic sur une forme d'onde vide : rien
    pump(app, 0.1)

    # défilement : par le code, puis à la molette
    scroller = demo.scroller
    assert scroller.can_scroll() and scroller.position() == 0.0
    scroller.scroll(3)
    pump(app, 0.05)
    assert scroller.position() > 0.0
    scroller.scroll_to_top()
    pump(app, 0.05)
    if sys.platform.startswith("linux"):
        x = scroller.winfo_rootx() + scroller.winfo_width() // 2
        y_root = scroller.winfo_rooty() + scroller.winfo_height() // 2
        app.event_generate("<Button-5>", rootx=x, rooty=y_root)
        pump(app, 0.05)
        assert scroller.position() > 0.0
        app.event_generate("<Button-4>", rootx=x, rooty=y_root)
        pump(app, 0.05)
        assert scroller.position() == 0.0

    # vumètre, curseur
    assert widgets.VuMeter.scale(0) == 0 and widgets.VuMeter.scale(1) == 1
    assert widgets.VuMeter.scale(float("nan")) == 0 and widgets.VuMeter.scale("x") == 0
    assert 0 < widgets.VuMeter.scale(0.1) < widgets.VuMeter.scale(0.5) < 1
    meter = demo.meters[0]
    meter.set(1.0)
    assert meter.level == 1.0
    for _ in range(40):
        meter.set(0.0)
    assert meter.level == 0.0
    assert demo.slider_volume.value_label.cget("text") == "80 %"
    demo.volume.set(1.0)
    assert demo.slider_volume.value_label.cget("text") == "100 %"
    demo.slider_volume._moved("0.5234")
    demo.volume.set(0.5234)
    demo.slider_volume._moved("0.5234")
    assert demo.volume.get() == pytest.approx(0.5)  # arrondi au pas de 0,05
    assert demo.slider_delai.value_label.cget("text") == "6,0 s"

    # choix de la nation et de l'événement
    picked: list[str] = []
    demo.picker.command = picked.append
    demo.picker.tiles["japan"].event_generate("<Button-1>")
    assert demo.picker.get() == "japan" and picked == ["japan"]
    demo.picker.tiles["japan"].event_generate("<Button-1>")  # déjà choisi : pas de rappel
    assert picked == ["japan"]
    demo.picker.set("auto")
    assert demo.picker.get() == "auto" and picked == ["japan"]
    assert set(demo.picker.tiles) == {"auto", *nations.NATIONS}
    assert set(demo.picker_small.tiles) == {*nations.NATIONS, "common"}
    tabs: list[str] = []
    demo.tabs.command = tabs.append
    demo.tabs._clicked("ready")
    assert demo.tabs.get() == "ready" and tabs == ["ready"]
    demo.tabs.set("nimporte")
    assert demo.tabs.get() == "ready"

    # choix d'une touche (repli : touche tapée dans la fenêtre)
    picker = demo.key_picker
    assert picker.value_label.cget("text") == "F8"
    picker.button.invoke()
    assert picker.listening and "Appuie" in picker.value_label.cget("text")
    app.event_generate("<KeyPress>", keysym="F5")
    pump(app, 0.1)
    assert not picker.listening and app.cfg["hotkeys"]["play"] == "f5"
    assert picker.value_label.cget("text") == "F5" and "f5" in app.inputs.hotkeys
    picker._last_capture = 0.0
    picker.button.invoke()
    app.event_generate("<KeyPress>", keysym="Escape")  # Échap annule
    pump(app, 0.05)
    assert not picker.listening and app.cfg["hotkeys"]["play"] == "f5"
    # avec l'écoute globale (fil des raccourcis) : la touche arrive par un autre fil
    app.inputs_active = True
    picker._last_capture = 0.0
    picker.button.invoke()
    assert picker.listening and app.inputs.capture_next is not None
    threading.Thread(target=app.inputs.capture_next, args=("f7",)).start()
    assert wait_for(app, lambda: app.cfg["hotkeys"]["play"] == "f7" and not picker.listening)
    assert app.inputs.capture_next is None
    # un clic sur « Annuler » n'est pas pris pour « clic gauche »
    scroller.see(picker)
    pump(app, 0.1)
    assert scroller.position() > 0.0
    top = scroller.canvas.winfo_rooty()
    assert top <= picker.winfo_rooty() < top + scroller.canvas.winfo_height()
    picker._last_capture = 0.0
    before_x = picker.button.winfo_rootx()
    picker.button.invoke()
    pump(app, 0.1)
    assert picker.button.winfo_rootx() == before_x  # le bouton ne bouge pas sous la souris
    bx = picker.button.winfo_rootx() - app.winfo_rootx() + 5
    by = picker.button.winfo_rooty() - app.winfo_rooty() + 5
    app.event_generate("<Motion>", warp=True, x=bx, y=by)
    pump(app, 0.1)
    if picker._over_own_buttons():  # la machine d'essai a bien déplacé la souris
        app.inputs.capture_next("mouse_left")
        pump(app, 0.1)
        assert not picker.listening and app.cfg["hotkeys"]["play"] == "f7"
    else:  # pragma: no cover - pas de souris pilotable ici
        picker._stop_listening()
    # souris refusée : on continue d'attendre, puis la touche est prise
    picker.mouse = False
    picker._last_capture = 0.0
    app.event_generate("<Motion>", warp=True, x=5, y=5)
    pump(app, 0.1)
    picker.button.invoke()
    app.inputs.capture_next("mouse_right")
    pump(app, 0.1)
    assert picker.listening and app.cfg["hotkeys"]["play"] == "f7"
    app.inputs.capture_next("f5")
    pump(app, 0.1)
    assert not picker.listening and app.cfg["hotkeys"]["play"] == "f5"
    picker.mouse = True
    app.inputs_active = False
    # doublon simple : accepté avec un avertissement ; avec la touche pour parler : refusé
    assert picker.choose("f9") is True and app.cfg["hotkeys"]["play"] == "f9"
    assert any(t.kind == "warn" and "F9" in t.text for t in app.toasts.toasts)
    app.toasts.clear()
    assert demo.ptt_picker.choose("f10") is False and app.cfg["ptt_key"] == ""
    assert any(t.kind == "error" for t in app.toasts.toasts)
    app.toasts.clear()
    assert demo.ptt_picker.choose("v") is True and app.cfg["ptt_key"] == "v"
    assert picker.choose("v") is False and app.cfg["hotkeys"]["play"] == "f9"
    app.toasts.clear()
    picker.clear()
    assert app.cfg["hotkeys"]["play"] == "" and picker.value_label.cget("text") == "Aucune"
    assert widgets.key_label("mouse_left") == "Clic gauche" and widgets.key_label("num3") == "Pavé 3"

    # petites fenêtres
    def type_name(dialog) -> None:
        dialog.var.set("  Nouveau nom  ")
        dialog.accept()

    auto_answer(type_name)
    demo.demo_ask()
    assert demo.answer.cget("text") == "ask_text → 'Nouveau nom'"
    auto_answer(lambda dialog: dialog.cancel())
    demo.demo_ask()
    assert demo.answer.cget("text") == "ask_text → None"
    auto_answer(lambda dialog: dialog.ok_button.invoke())
    demo.demo_confirm()
    assert demo.answer.cget("text") == "confirm → True"
    def press_escape(dialog) -> None:
        dialog.focus_force()
        dialog.update()
        dialog.event_generate("<Escape>")

    auto_answer(press_escape)
    demo.demo_confirm()
    assert demo.answer.cget("text") == "confirm → False"
    auto_answer(lambda dialog: dialog.close(True))
    demo.demo_message()
    assert demo.answer.cget("text") == "show_message → fermé"
    refused: list[str] = []

    def empty_then_ok(dialog) -> None:
        dialog.var.set("   ")
        dialog.accept()
        refused.append("ouverte" if dialog.winfo_exists() else "fermée")
        dialog.var.set("ok")
        dialog.accept()

    auto_answer(empty_then_ok)
    assert widgets.ask_text(app, "Nom", "Nom du son :") == "ok" and refused == ["ouverte"]

    # info-bulle
    demo.tooltip.show()
    assert demo.tooltip._tip is not None
    demo.tooltip.hide()
    assert demo.tooltip._tip is None
    assert widgets.fr("il dit « Prêt » : oui ?") == "il dit «\u00a0Prêt\u00a0»\u00a0: oui\u00a0?"


# ---------------------------------------------------------------- fermeture, point d'entrée
def test_close_is_clean_and_saves(tmp_path):
    before = {t.ident for t in threading.enumerate()}
    application = make_app(tmp_path)
    settle(application)
    assert any(t.name == "wt-engine" for t in threading.enumerate())
    application.var("cooldown", tk.DoubleVar).set(9.0)  # pas encore écrit (sauvegarde différée)
    slow = threading.Event()
    application.run_bg(lambda: slow.wait(0.4))
    late: list[int] = []
    application.close()
    application.close()  # deux fois : sans effet
    application.call_soon(late.append, 1)  # après la fermeture : ignoré
    application.toast("trop tard")
    application.log("trop tard")
    assert application.live_threads() == []
    assert json.loads((tmp_path / "config.json").read_text("utf-8"))["cooldown"] == 9.0
    time.sleep(0.1)
    left = [t for t in threading.enumerate() if t.ident not in before and t.is_alive()]
    assert left == [], [t.name for t in left]
    assert late == [] and application.errors == [] and application.thread_violations == []
    with pytest.raises(tk.TclError):
        application.winfo_exists()  # la fenêtre est bien détruite


def test_main_sets_up_the_log_and_closes_cleanly(tmp_path, monkeypatch):
    monkeypatch.setenv("WT_SOUNDBOARD_DIR", str(tmp_path))
    monkeypatch.setenv("WT_SOUNDBOARD_OFFLINE", "1")
    seen: dict = {}

    def fake_mainloop(self, n: int = 0) -> None:
        pump(self, 0.4)
        settle(self)
        seen["app"] = self
        seen["network"] = self.network
        seen["base"] = self.base
        self.destroy()  # comme une fenêtre fermée sans passer par close()

    monkeypatch.setattr(app_mod.App, "mainloop", fake_mainloop)
    hook_before = sys.excepthook
    app_mod.main()
    application = seen["app"]
    assert seen["network"] is False and seen["base"] == tmp_path.resolve()
    assert application._closed and application.live_threads() == []
    assert sys.excepthook is hook_before  # journal refermé, crochets remis
    text = (tmp_path / "wt_soundboard.log").read_text("utf-8", "replace")
    assert "Interface prête" in text and "Prêt." in text and "Traceback" not in text
    assert (tmp_path / "config.json").exists()
    assert application.errors == [] and application.thread_violations == []


def test_gui_is_a_bridge_and_v1_is_kept():
    from wt_soundboard import gui

    assert gui.main is app_mod.main and gui.App is app_mod.App
    v1 = (ROOT / "wt_soundboard" / "gui_v1.py").read_text("utf-8")
    assert "class RegionSelector" in v1 and "def _build_detection" in v1


def test_run_py_starts_and_stays_out_of_the_repo(tmp_path):
    env = dict(os.environ, WT_SOUNDBOARD_DIR=str(tmp_path), WT_SOUNDBOARD_OFFLINE="1",
               PYTHONIOENCODING="utf-8")
    proc = subprocess.Popen([sys.executable, str(ROOT / "run.py")], cwd=str(tmp_path), env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        log_file = tmp_path / "wt_soundboard.log"
        end = time.monotonic() + 60
        ready = False
        while time.monotonic() < end and proc.poll() is None and not ready:
            time.sleep(0.2)
            ready = log_file.exists() and "Interface prête" in log_file.read_text("utf-8", "replace")
        assert proc.poll() is None, proc.stdout.read().decode("utf-8", "replace")
        assert ready, "l'appli n'a pas dit « Interface prête » dans son journal"
        time.sleep(0.5)
        assert proc.poll() is None  # elle tourne toujours
    finally:
        proc.terminate()
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()
    assert (tmp_path / "sounds" / "usa" / "reload").is_dir()
    text = log_file.read_text("utf-8", "replace")
    assert "n'a pas pu démarrer" not in text
