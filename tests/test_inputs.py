"""Essais des raccourcis, de la touche de tir et du push-to-talk (inputs.py)."""
import threading
import time
import types

import pytest

from wt_soundboard import inputs as inputs_mod
from wt_soundboard.inputs import InputManager


@pytest.fixture(autouse=True)
def _no_key_held():
    """Chaque essai part sans touche « tenue par le joueur »."""
    getattr(inputs_mod, "_physical", set()).clear()
    yield
    getattr(inputs_mod, "_physical", set()).clear()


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


def _fake_pynput(monkeypatch, pressed):
    """Faux clavier et fausse souris de pynput : les appuis simulés vont dans ``pressed``."""
    fake_kb = types.SimpleNamespace(
        Key=types.SimpleNamespace(),
        KeyCode=types.SimpleNamespace(from_char=lambda c: c, from_vk=lambda vk, **kw: f"vk{vk}"),
        Controller=lambda: types.SimpleNamespace(press=lambda k: pressed.append(("down", k)),
                                                 release=lambda k: pressed.append(("up", k))))
    fake_ms = types.SimpleNamespace(Button=type("Button", (), {}), Controller=lambda: None)
    monkeypatch.setattr(inputs_mod, "keyboard", fake_kb)
    monkeypatch.setattr(inputs_mod, "mouse", fake_ms)
    monkeypatch.setattr(inputs_mod, "WINDOWS", False)  # mêmes essais sous Windows et ailleurs


def test_real_push_to_talk_reports_whether_it_holds_a_key(monkeypatch):
    pressed: list[tuple] = []
    _fake_pynput(monkeypatch, pressed)
    ptt = inputs_mod.PushToTalk()
    assert ptt.held is False
    ptt.hold("v", 30)
    assert ptt.held is True and pressed == [("down", "v")]
    ptt.release()
    assert ptt.held is False and pressed == [("down", "v"), ("up", "v")]
    ptt._timer.cancel()


# ------------------------------------------------------------------ noms des touches (AZERTY)
class _Key:
    """Fausse touche pynput « caractère » : char tel que traduit avec Maj/Ctrl, _scan = place."""

    def __init__(self, char, scan=None, vk=None):
        self.char, self._scan, self.vk = char, scan, vk


def test_key_name_does_not_change_with_shift_or_ctrl():
    """AZERTY : Maj+& donnait « 1 », Ctrl+A un caractère invisible ; le raccourci ne partait pas
    pendant un sprint (Maj tenue). Le nom vient maintenant de la place de la touche."""
    im = InputManager()
    calls = []
    im.set_dynamic({"&": lambda: calls.append("&"), "a": lambda: calls.append("a")})
    by_scan = {0x02: "&", 0x10: "a"}
    im._kb = types.SimpleNamespace(canonical=lambda key: _Key(by_scan[key._scan]))
    im._on_key(_Key("1", 0x02))  # Maj + &
    im._on_release(_Key("&", 0x02))  # Maj lâchée avant la touche : même nom quand même
    im._on_key(_Key("1", 0x02))  # 2e appui tout de suite : pas pris pour une répétition
    im._on_release(_Key("1", 0x02))
    im._on_key(_Key("\x01", 0x10))  # Ctrl + A
    im._on_release(_Key("\x01", 0x10))
    assert calls == ["&", "&", "a"] and im._down == {}
    # sans code de position (ou sans écoute), la touche garde son nom
    im._on_key(_Key("&"))
    im._kb = None
    im._on_key(_Key("a", 0x10))
    assert calls == ["&", "&", "a", "&", "a"]


def test_a_failing_layout_lookup_keeps_the_key(monkeypatch):
    im = InputManager()
    calls = []
    im.set_dynamic({"&": lambda: calls.append("&")})

    def boom(key):
        raise IndexError("code de position inconnu")
    im._kb = types.SimpleNamespace(canonical=boom)
    im._on_key(_Key("&", 0x99))
    assert calls == ["&"]


def test_a_shifted_hotkey_is_reported_once(monkeypatch, caplog):
    """Une touche réglée sur « 1 » (Maj+& sur AZERTY) ne peut plus partir : on le dit au journal."""
    layout = {"1": (0x31, True), "&": (0x31, False)}
    monkeypatch.setattr(inputs_mod, "char_key", lambda c: layout.get(c))
    im = InputManager()
    with caplog.at_level("WARNING", logger="wt_soundboard.inputs"):
        im.configure({"1": lambda: None, "&": lambda: None, "f8": lambda: None}, "1", None)
        im.set_dynamic({"1": lambda: None})
    lines = [r.getMessage() for r in caplog.records]
    assert len(lines) == 1 and "« 1 »" in lines[0] and "Maj" in lines[0]


def test_an_odd_character_in_the_settings_does_not_break_the_hotkeys(monkeypatch):
    """Un caractère que Windows ne sait pas chercher (emoji…) ne doit pas faire planter le
    réglage des raccourcis : il est simplement ignoré par la vérification « avec Maj »."""
    import ctypes

    def refuse(char):  # ce que fait vraiment ctypes sous Windows (vu sur la machine d'essai)
        raise ctypes.ArgumentError("argument 1: TypeError: one character unicode string expected")
    monkeypatch.setattr(inputs_mod, "WINDOWS", True)
    monkeypatch.setattr(inputs_mod, "_win_user32", lambda: types.SimpleNamespace(VkKeyScanW=refuse))
    assert inputs_mod.char_key("\U0001F600") is None
    im = InputManager()
    im.configure({"\U0001F600": lambda: None}, "", None)
    assert im.set_dynamic({"\U0001F600": lambda: None}) == ["\U0001F600"]


# ------------------------------------------------------------------ touche pour parler
def test_push_to_talk_on_the_number_pad(monkeypatch, caplog):
    """« Pavé 5 » n'était jamais appuyée, sans rien dire ; une touche impossible est signalée."""
    pressed: list[tuple] = []
    _fake_pynput(monkeypatch, pressed)
    ptt = inputs_mod.PushToTalk()
    assert ptt.can_hold("num5") and ptt.can_hold("Num0") and not ptt.can_hold("num12")
    assert ptt.can_hold("")  # « pas de touche » doit rester possible dans les réglages
    ptt.hold("num5", 30)
    assert ptt.held and pressed == [("down", "vk101")]
    ptt.release()
    assert pressed == [("down", "vk101"), ("up", "vk101")]
    with caplog.at_level("WARNING", logger="wt_soundboard.inputs"):
        ptt.hold("touche_inconnue", 1)
        ptt.hold("touche_inconnue", 1)
    assert not ptt.held and len(caplog.records) == 1
    assert "choisis-en une autre" in caplog.records[0].getMessage()


def test_any_key_can_be_chosen_without_pynput(monkeypatch):
    """Sans pynput, aucune touche ne marche : les réglages ne doivent pas toutes les refuser."""
    monkeypatch.setattr(inputs_mod, "keyboard", None)
    assert inputs_mod.PushToTalk.can_hold("v") and inputs_mod.PushToTalk.can_hold("")


def _wait(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while not cond() and time.monotonic() < end:
        time.sleep(0.01)
    return cond()


def test_push_to_talk_can_be_shortened_after_a_cut(monkeypatch):
    """Le moteur coupe une musique et lance un son court : ``replace=True`` raccourcit la touche
    (sinon elle restait appuyée jusqu'à l'ancienne fin, micro ouvert pour rien)."""
    pressed: list[tuple] = []
    _fake_pynput(monkeypatch, pressed)
    ptt = inputs_mod.PushToTalk()
    ptt.hold("v", 30.0)  # une musique
    ptt.hold("v", 0.05, replace=True)  # coupée par un son court
    assert ptt.held and pressed == [("down", "v")]  # pas relâchée puis rappuyée entre les deux
    assert _wait(lambda: not ptt.held, timeout=2.0)
    assert pressed == [("down", "v"), ("up", "v")]


def test_push_to_talk_stays_down_until_the_longest_sound_ends(monkeypatch):
    """Deux sons qui se chevauchent : la touche était relâchée à la fin du plus court."""
    pressed: list[tuple] = []
    _fake_pynput(monkeypatch, pressed)
    ptt = inputs_mod.PushToTalk()
    ptt.hold("v", 1.0)  # une musique
    ptt.hold("v", 0.05)  # un son court par-dessus
    time.sleep(0.3)
    assert ptt.held and pressed == [("down", "v")]
    assert _wait(lambda: not ptt.held)
    assert pressed == [("down", "v"), ("up", "v")]
    # un 2e son plus long que le 1er prolonge la touche
    pressed.clear()
    ptt.hold("v", 0.05)
    ptt.hold("v", 0.8)
    time.sleep(0.3)
    assert ptt.held and pressed == [("down", "v")]
    ptt.release()  # « stop » : relâchée tout de suite, la minuterie ne relâche rien de plus
    time.sleep(0.6)
    assert not ptt.held and pressed == [("down", "v"), ("up", "v")]


def test_push_to_talk_leaves_alone_a_key_the_player_holds(monkeypatch):
    """Le joueur parle (il tient V) quand un son part : le « relâché » de la fin du son lui
    coupait la voix. Les appuis simulés (par l'appli elle-même) ne comptent pas."""
    pressed: list[tuple] = []
    _fake_pynput(monkeypatch, pressed)
    monkeypatch.setattr(inputs_mod, "key_name", lambda key: key)
    im = InputManager()
    ptt = inputs_mod.PushToTalk()
    ptt.key_is_down = lambda key: None  # pas de Windows : seule l'écoute dit ce qui est tenu
    # 1) il tient V AVANT le son : l'appli n'appuie pas et ne relâche pas
    im._on_key("v", False)
    ptt.hold("v", 30)
    assert ptt.held and pressed == []
    ptt.release()
    assert not ptt.held and pressed == []
    im._on_release("v", False)
    # 2) il appuie sur V PENDANT le son : l'appli le laisse la lâcher lui-même
    ptt.hold("v", 30)
    im._on_key("v", True)  # l'appui simulé par l'appli, vu par l'écoute : ignoré
    assert pressed == [("down", "v")] and not inputs_mod.player_holds("v")
    im._on_key("v", False)  # son vrai doigt
    ptt.release()
    assert pressed == [("down", "v")]
    im._on_release("v", False)
    # 3) personne ne la tient : appuyée puis relâchée comme avant
    pressed.clear()
    ptt.hold("v", 30)
    ptt.release()
    assert pressed == [("down", "v"), ("up", "v")]
    # un bouton de souris tenu par le joueur compte aussi
    im._on_click(0, 0, types.SimpleNamespace(name="x1"), True, False)
    assert inputs_mod.player_holds("mouse_x1")
    im._on_click(0, 0, types.SimpleNamespace(name="x1"), False, False)
    assert not inputs_mod.player_holds("mouse_x1")


def test_push_to_talk_takes_over_when_the_player_stops_talking(monkeypatch):
    """Le joueur tenait V au 1er son puis l'a lâchée : un 2e son qui part pendant le 1er doit
    appuyer la touche (sinon les autres ne l'entendent pas), et la relâcher à la fin."""
    pressed: list[tuple] = []
    _fake_pynput(monkeypatch, pressed)
    ptt = inputs_mod.PushToTalk()
    holds = [True]
    ptt.player_holds = lambda name: holds[0]
    ptt.key_is_down = lambda key: None
    ptt.hold("v", 30)
    assert ptt.held and pressed == []
    ptt.hold("v", 1)  # il parle encore : rien ne change
    assert pressed == []
    holds[0] = False  # il a fini de parler
    ptt.hold("v", 1)  # son plus court que le 1er : la touche est quand même appuyée
    assert pressed == [("down", "v")]
    ptt.hold("v", 1)
    assert pressed == [("down", "v")]  # une seule fois
    ptt.release()
    assert not ptt.held and pressed == [("down", "v"), ("up", "v")]


def test_push_to_talk_trusts_windows_before_pressing(monkeypatch):
    """Sous Windows, l'état réel de la touche décide juste avant d'appuyer : une touche vue tenue
    dont le relâchement a été manqué ne bloque pas la touche pour parler pour toujours."""
    pressed: list[tuple] = []
    _fake_pynput(monkeypatch, pressed)
    ptt = inputs_mod.PushToTalk()
    down = [True]
    ptt.key_is_down = lambda key: down[0]
    ptt.hold("v", 30)  # Windows la voit enfoncée (le joueur, ou un autre programme)
    ptt.release()
    assert pressed == []
    inputs_mod._set_physical("v", True)  # relâchement manqué par l'écoute
    down[0] = False
    ptt.hold("v", 30)
    ptt.release()
    assert pressed == [("down", "v"), ("up", "v")] and not inputs_mod.player_holds("v")


def test_listener_callbacks_accept_the_injected_flag():
    """pynput passe ``injected`` aux rappels qui ont deux paramètres (clavier) ou cinq (souris)."""
    import inspect
    im = InputManager()
    assert len(inspect.signature(im._on_key).parameters) == 2
    assert len(inspect.signature(im._on_release).parameters) == 2
    assert len(inspect.signature(im._on_click).parameters) == 5


def test_push_to_talk_sends_the_same_key_down_and_up_on_windows(monkeypatch):
    """Windows : la touche d'un caractère (« & ») est trouvée une fois, à l'appui. Avant, elle
    était recherchée à l'appui ET au relâchement, chacun avec la disposition de clavier de son
    fil : avec deux dispositions, une autre touche était relâchée et « & » restait enfoncée."""
    pressed: list[tuple] = []
    _fake_pynput(monkeypatch, pressed)
    monkeypatch.setattr(inputs_mod.keyboard.KeyCode, "from_vk",
                        lambda vk, **kw: ("vk", vk, kw.get("_scan")))
    monkeypatch.setattr(inputs_mod, "WINDOWS", True)
    layout = {"&": (0x31, False), "1": (0x31, True), "v": (0x56, False)}
    monkeypatch.setattr(inputs_mod, "char_key", lambda c: layout.get(c))
    monkeypatch.setattr(inputs_mod, "_win_user32", lambda: types.SimpleNamespace(
        MapVirtualKeyW=lambda vk, kind: {0x31: 0x02, 0x56: 0x2F}.get(vk, 0)))
    ptt = inputs_mod.PushToTalk()
    ptt.key_is_down = lambda key: False
    ptt.hold("&", 30)
    layout["&"] = (0x37, True)  # le fil qui relâche a une autre disposition : sans effet
    ptt.release()
    assert pressed == [("down", ("vk", 0x31, 0x02)), ("up", ("vk", 0x31, 0x02))]
    # un caractère qui demande Maj n'est pas une touche qu'on peut appuyer : refusé, signalé
    assert not ptt.can_hold("1") and ptt.can_hold("v") and ptt.can_hold("num5")


def test_push_to_talk_stays_up_after_shutdown(monkeypatch):
    """Un son lancé juste avant la fermeture appuyait la touche APRÈS l'arrêt : elle restait
    enfoncée pour le jeu une fois l'appli fermée."""
    pressed: list[tuple] = []
    _fake_pynput(monkeypatch, pressed)
    ptt = inputs_mod.PushToTalk()
    ptt.hold("v", 30)
    ptt.shutdown()
    assert not ptt.held and pressed == [("down", "v"), ("up", "v")]
    ptt.hold("v", 30)  # le son qui finissait de se décoder dans un fil de fond
    assert not ptt.held and pressed == [("down", "v"), ("up", "v")]
    ptt.shutdown()  # deux fois : sans effet
    ptt.release()
    assert pressed == [("down", "v"), ("up", "v")]


def test_a_key_left_down_by_a_killed_app_is_released_at_next_start(monkeypatch, tmp_path, caplog):
    """L'appli tuée pendant un son laissait la touche pour parler enfoncée dans Windows et le jeu.
    Un fichier témoin note la touche pendant le son ; au démarrage suivant, elle est relâchée."""
    pressed: list[tuple] = []
    _fake_pynput(monkeypatch, pressed)
    marker = tmp_path / inputs_mod.MARKER_NAME
    first = inputs_mod.PushToTalk()
    assert first.release_leftover(tmp_path) == "" and pressed == []
    first.hold("v", 30)
    assert marker.exists()
    first.release()  # fin normale du son : plus de témoin
    assert not marker.exists() and pressed == [("down", "v"), ("up", "v")]
    first.hold("v", 30)
    first._timer.cancel()  # ... et l'appli est tuée ici
    pressed.clear()
    again = inputs_mod.PushToTalk()  # appli relancée
    with caplog.at_level("WARNING", logger="wt_soundboard.inputs"):
        assert again.release_leftover(tmp_path) == "v"
    assert pressed == [("up", "v")] and not marker.exists()
    assert "restée appuyée" in caplog.records[-1].getMessage()
    assert again.release_leftover(tmp_path) == ""  # une seule fois
    # un témoin abîmé est effacé sans rien relâcher
    marker.write_text("{pas du json", encoding="utf-8")
    assert again.release_leftover(tmp_path) == "" and not marker.exists()
    assert pressed == [("up", "v")]
    # la touche tenue par le joueur n'est pas notée (l'appli ne l'a pas appuyée)
    again.key_is_down = lambda key: True
    again.hold("v", 30)
    assert not marker.exists()
    again.release()


class _FakeListener:
    made: list["_FakeListener"] = []

    def __init__(self, **callbacks):
        self.callbacks, self.running, self.daemon = callbacks, False, False
        _FakeListener.made.append(self)

    def start(self):
        self.running = True

    def stop(self):
        self.running = False

    def is_alive(self):
        return self.running


def test_a_dead_listener_is_noticed_and_restarted(monkeypatch, caplog):
    """Si l'écoute meurt (Windows retire son crochet, erreur dans pynput), la touche de tir ne
    marchait plus sans aucun message. ``revive`` la relance et le note au journal."""
    _FakeListener.made.clear()
    monkeypatch.setattr(inputs_mod, "keyboard", types.SimpleNamespace(Listener=_FakeListener,
                                                                     Key=type("Key", (), {})))
    monkeypatch.setattr(inputs_mod, "mouse", types.SimpleNamespace(Listener=_FakeListener))
    im = InputManager()
    im.available = True
    assert not im.alive() and not im.revive()  # pas démarrée : rien à relancer
    im.start()
    try:
        assert im.alive() and not im.revive() and len(_FakeListener.made) == 2
        _FakeListener.made[0].running = False  # le fil du clavier est mort
        assert not im.alive()
        with caplog.at_level("WARNING", logger="wt_soundboard.inputs"):
            assert im.revive()
        assert im.alive() and len(_FakeListener.made) == 4
        assert not _FakeListener.made[1].running  # l'ancienne écoute de la souris est arrêtée
        assert "relance" in caplog.records[-1].getMessage()
        assert im._worker is not None and im._worker.is_alive()  # les actions marchent encore
    finally:
        im.stop()
    assert not im.alive()


def test_a_listener_that_keeps_dying_is_not_restarted_forever(monkeypatch, caplog):
    """Une écoute qui meurt à chaque relance (crochet refusé par Windows) : sans limite, l'appli
    la relançait toutes les 5 s et écrivait une ligne au journal à chaque fois, pour toujours."""
    _FakeListener.made.clear()
    monkeypatch.setattr(inputs_mod, "keyboard", types.SimpleNamespace(Listener=_FakeListener,
                                                                     Key=type("Key", (), {})))
    monkeypatch.setattr(inputs_mod, "mouse", types.SimpleNamespace(Listener=_FakeListener))
    limit = getattr(inputs_mod, "MAX_REVIVALS", 5)
    im = InputManager()
    im.available = True
    im.start()
    try:
        with caplog.at_level("WARNING", logger="wt_soundboard.inputs"):
            results = []
            for _ in range(limit + 10):
                im._kb.running = False  # morte aussitôt relancée
                results.append(im.revive())
        assert results == [True] * limit + [False] * 10
        lines = [r.getMessage() for r in caplog.records]
        assert len(lines) == limit + 1 and "Redémarre l'appli" in lines[-1]
    finally:
        im.stop()


# ------------------------------------------------------------------ vie privée
def test_typed_keys_leave_no_trace(tmp_path, caplog):
    """L'écoute voit TOUT ce que le joueur tape (mots de passe compris) : rien ne doit en rester,
    ni au journal (que le joueur peut copier et envoyer), ni dans un fichier, ni en mémoire."""
    import logging
    import re

    from wt_soundboard import logsetup
    logsetup.setup(tmp_path)
    try:
        caplog.set_level(logging.DEBUG)
        caplog.set_level(logging.DEBUG, logger="wt_soundboard")
        im = InputManager()
        im.configure({"f8": lambda: None}, "mouse_left", lambda: None)
        secret = "zorglubmotdepasse2026"
        caplog.clear()
        for char in secret:
            im._on_key(_Key(char), False)
            im._on_release(_Key(char), False)
        for pressed in (True, False):
            im._on_click(0, 0, types.SimpleNamespace(name="right"), pressed, False)
        im.stop()
        assert caplog.records == []  # pas une ligne pour une touche qui n'est pas un raccourci
        assert im._down == {} and im.capture_next is None and inputs_mod._physical == set()
    finally:
        logsetup.shutdown()
    written = b"".join(p.read_bytes() for p in tmp_path.rglob("*") if p.is_file())
    squeezed = re.sub(r"[^a-z0-9]", "", written.decode("utf-8", "replace").lower())
    assert secret not in squeezed
