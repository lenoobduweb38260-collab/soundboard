"""Essais des raccourcis, de la touche de tir et du push-to-talk (inputs.py)."""
import threading
import time
import types

from wt_soundboard import inputs as inputs_mod
from wt_soundboard.inputs import InputManager


# ------------------------------------------------------------------ raccourcis
def test_input_manager_dynamic_hotkeys():
    im = InputManager()
    calls = []
    im.configure({"F8": lambda: calls.append("play"), "": lambda: calls.append("vide"),
                  "f9": None}, "mouse_left", lambda: calls.append("tir"))
    assert im.set_dynamic({"F1": lambda: calls.append("pad1"), " f2 ": lambda: calls.append("pad2"),
                           "": lambda: calls.append("sans touche")}) == []
    for name in ("f1", "f2", "f8", "mouse_left", "f3", "f9", ""):
        im._dispatch(name)
    assert calls == ["pad1", "pad2", "play", "tir"]
    # reconfigurer les raccourcis fixes garde les pads ; un fixe gagne sur un pad
    calls.clear()
    im.configure({"f1": lambda: calls.append("fixe")}, "", None)
    assert im.conflicts() == ["f1"]
    im._dispatch("f1")
    im._dispatch("f2")
    im._dispatch("mouse_left")
    assert calls == ["fixe", "pad2"]
    assert im.set_dynamic({"f1": lambda: calls.append("pad1"), "f5": lambda: calls.append("pad5")}) == ["f1"]
    im.clear_dynamic()
    calls.clear()
    im._dispatch("f2")
    im._dispatch("f5")
    assert calls == [] and im.conflicts() == []


def test_input_manager_survives_a_failing_callback_and_key_capture():
    im = InputManager()
    calls = []

    def boom():
        raise RuntimeError("raté")

    im.configure({"f8": boom}, "f8", boom)
    im.set_dynamic({"f1": boom, "f2": lambda: calls.append("pad2")})
    im._dispatch("f8")  # ni l'un ni l'autre ne font tomber l'écoute
    im._dispatch("f1")
    im._dispatch("f2")
    assert calls == ["pad2"]
    # « appuie sur une touche » : la touche va au réglage, pas au raccourci
    im.capture_next = lambda name: calls.append("capturé " + name)
    im._dispatch("f2")
    im._dispatch("f2")
    assert calls == ["pad2", "capturé f2", "pad2"]


def test_key_held_down_fires_once(monkeypatch):
    im = InputManager()
    calls = []
    im.set_dynamic({"f1": lambda: calls.append(1)})
    monkeypatch.setattr(inputs_mod, "key_name", lambda key: key)
    clock = [100.0]
    monkeypatch.setattr(inputs_mod.time, "monotonic", lambda: clock[0])
    for _ in range(20):  # répétition automatique du clavier
        im._on_key("f1")
        clock[0] += 0.03
    assert calls == [1]
    im._on_release("f1")
    im._on_key("f1")
    assert calls == [1, 1]
    clock[0] += 5  # relâchement manqué : la touche remarche quand même après un moment
    im._on_key("f1")
    assert calls == [1, 1, 1]


def test_hotkey_actions_run_outside_the_listener_thread(monkeypatch):
    """Un rappel lent (décodage d'un long son) ne doit pas retenir le thread d'écoute."""
    im = InputManager()
    monkeypatch.setattr(inputs_mod, "key_name", lambda key: key)
    gate, done, order = threading.Event(), threading.Event(), []

    def slow():
        gate.wait(5)
        order.append(("lent", threading.current_thread().name))

    def last():
        order.append(("clic", threading.current_thread().name))
        done.set()

    im.configure({"f8": slow}, "mouse_left", last)
    im._start_worker()
    try:
        t0 = time.monotonic()
        im._on_key("f8")  # rend la main tout de suite alors que l'action attend
        im._on_click(0, 0, types.SimpleNamespace(name="left"), True)
        im._on_click(0, 0, types.SimpleNamespace(name="left"), False)  # relâchement : ignoré
        assert time.monotonic() - t0 < 1.0 and order == []
        gate.set()
        assert done.wait(5)
    finally:
        im.stop()
    assert order == [("lent", "wt-raccourcis"), ("clic", "wt-raccourcis")]  # dans l'ordre
    assert im._worker is None
    im._on_key("f9")  # écoute arrêtée : pas d'erreur
    # sans thread de travail (tests, écoute pas démarrée), l'action part directement
    order.clear()
    im._on_click(0, 0, types.SimpleNamespace(name="left"), True)
    assert order == [("clic", threading.current_thread().name)]


def test_real_push_to_talk_reports_whether_it_holds_a_key(monkeypatch):
    pressed: list[tuple] = []
    fake_kb = types.SimpleNamespace(
        Key=types.SimpleNamespace(), KeyCode=types.SimpleNamespace(from_char=lambda c: c),
        Controller=lambda: types.SimpleNamespace(press=lambda k: pressed.append(("down", k)),
                                                 release=lambda k: pressed.append(("up", k))))
    fake_ms = types.SimpleNamespace(Button=type("Button", (), {}), Controller=lambda: None)
    monkeypatch.setattr(inputs_mod, "keyboard", fake_kb)
    monkeypatch.setattr(inputs_mod, "mouse", fake_ms)
    ptt = inputs_mod.PushToTalk()
    assert ptt.held is False
    ptt.hold("v", 30)
    assert ptt.held is True and pressed == [("down", "v")]
    ptt.release()
    assert ptt.held is False and pressed == [("down", "v"), ("up", "v")]
    ptt._timer.cancel()
