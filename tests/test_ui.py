"""Essais de fumée de l'interface v2 (socle). À lancer avec un écran : ``xvfb-run -a pytest tests/test_ui.py``.

Sans écran (ou sans sv-ttk), tout le fichier est sauté. Chaque essai ouvre l'appli dans un dossier
temporaire, sans Internet, sans écoute du clavier, avec la vérification « tkinter seulement dans
le fil principal », et vérifie à la fin : aucune erreur attrapée, aucun fil encore vivant.
"""

from __future__ import annotations

import collections
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import types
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

from wt_soundboard import engine as engine_mod  # noqa: E402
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
    releases = list(application.thread_releases)
    application.close()
    assert application.live_threads() == []
    assert errors == []
    assert violations == []
    assert releases == []  # aucun objet Tk rendu par le ramasse-miettes dans un fil de travail


def fake_audio_ok(app, monkeypatch) -> None:
    """Fait croire que le faux micro marche (il n'y a pas de carte son ici)."""
    monkeypatch.setattr(app.engine.audio, "error", None, raising=False)
    # (``problems`` : les pannes du flux, lues par audio.poll_live ; aucune ici)
    monkeypatch.setattr(app.engine.audio, "cable", types.SimpleNamespace(problems=collections.deque()),
                        raising=False)
    monkeypatch.setattr(app.engine.audio, "mic", object(), raising=False)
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
    assert (app_mod.STARTED_TEXT in [text for _, text in app.activity])
    assert "Prêt." not in [text for _, text in app.activity]  # pas de « Prêt » à côté de « Faux micro introuvable »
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
    monkeypatch.setattr(app.engine.library, "counts_both", lambda: ({"usa": {"reload": 1}},) * 2)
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
    expected = "Choisis ta nation" if app.engine.nation is None else "Aucun son pour cette nation"
    assert app.status()[:2] == ("warn", expected)
    app.engine.nation = "germany"  # nation connue : il manque vraiment des sons
    assert app.status()[:2] == ("warn", "Aucun son pour cette nation")
    assert "Rien pour la nation « Allemagne »" in app.status()[2]
    app.engine.nation = None
    assert app.status()[:2] == ("warn", "Choisis ta nation") and "drapeau" in app.status()[2]
    monkeypatch.setattr(app.engine.library, "counts_both", lambda: ({}, {}))
    app._recount()
    assert app.status()[:2] == ("warn", "Aucun son pour l'instant")
    monkeypatch.setattr(app.engine.audio, "cable", None, raising=False)
    assert app.status()[:2] == ("error", "Faux micro introuvable")


def test_status_band_never_says_ready_when_something_is_missing(app, monkeypatch):
    """« Prêt » promet qu'un son partira au tir et que la voix passe : jamais si c'est faux."""
    from wt_soundboard import audio as audio_mod

    fake_audio_ok(app, monkeypatch)
    monkeypatch.setattr(app.engine.library, "files", lambda nation, event: [Path("a.wav")])
    monkeypatch.setattr(app.engine.library, "counts_both", lambda: ({"usa": {"reload": 1}},) * 2)
    app._recount()
    assert app.status()[:2] == ("ok", "Prêt")
    # aucun micro trouvé (micro Bluetooth pas encore connecté…) : la voix ne passe pas
    monkeypatch.setattr(app.engine.audio, "mic", None, raising=False)
    kind, text, detail = app.status()
    assert (kind, text) == ("warn", "Ta voix ne passe pas") and "micro n'est pas trouvé" in detail
    pump(app, 0.4)
    assert app._status_dot.text == "Ta voix ne passe pas"
    app.cfg["mic_passthrough"] = False  # voix coupée exprès : rien à dire
    assert app.status()[:2] == ("ok", "Prêt")
    app.cfg["mic_passthrough"] = True
    monkeypatch.setattr(app.engine.audio, "mic", object(), raising=False)
    # plus de touche de tir (✕ dans Réglages) : rien ne partira au tir
    app.cfg["fire_key"] = ""
    kind, text, detail = app.status()
    assert (kind, text) == ("warn", "Pas de touche de tir") and "Déclenchement" in detail
    app.cfg["reload_mode"] = "both"  # sans modèle d'image, l'écran ne lance rien non plus
    assert app.status()[:2] == ("warn", "Pas de touche de tir")
    app.cfg["templates"] = [{"kind": "appear", "enabled": True}]
    kind, text, detail = app.status()  # la détection à l'écran déclenche encore
    assert (kind, text) == ("ok", "Prêt")
    assert "image de rechargement" in detail and "tireras" not in detail  # (pas de touche de tir)
    # « Quand l'image apparaît » : il faut un modèle d'image allumé, sinon rien ne part
    app.cfg["reload_mode"] = "screen"
    assert app.status()[:2] == ("ok", "Prêt")
    app.cfg["templates"] = [{"kind": "appear", "enabled": False}]
    kind, text, detail = app.status()
    assert (kind, text) == ("warn", "Aucun son ne partira") and "Quand je tire" in detail
    app.cfg["templates"] = []
    app.cfg["reload_mode"], app.cfg["fire_key"] = "fire_key", "mouse_left"
    # seul le casque manque : le titre parle du casque, pas de la voix
    monkeypatch.setattr(app.engine.audio, "part_problems", [audio_mod.MONITOR_MISSING_TEXT],
                        raising=False)
    assert app.status()[:2] == ("warn", "Casque introuvable")
    monkeypatch.setattr(app.engine.audio, "mic", None, raising=False)  # pas de micro du tout
    kind, text, detail = app.status()  # les deux manquent : les deux sont dits, la voix d'abord
    assert (kind, text) == ("warn", "Ta voix ne passe pas")
    assert detail == app_mod.NO_MIC_TEXT + " " + audio_mod.MONITOR_MISSING_TEXT
    monkeypatch.setattr(app.engine.audio, "part_problems",
                        [audio_mod.MIC_BLOCKED_TEXT, audio_mod.MONITOR_MISSING_TEXT], raising=False)
    assert app.status()[:2] == ("warn", "Ta voix ne passe pas")
    monkeypatch.setattr(app.engine.audio, "part_problems", [], raising=False)
    monkeypatch.setattr(app.engine.audio, "mic", object(), raising=False)
    # la sortie du son de Windows est le faux micro : le jeu part chez les coéquipiers
    monkeypatch.setattr(app.engine.audio, "default_is_cable", True, raising=False)
    assert app.status() == ("warn", "Ton jeu part dans le micro", audio_mod.DEFAULT_IS_CABLE_TEXT)
    monkeypatch.setattr(app.engine.audio, "default_is_cable", False, raising=False)
    assert app.status()[:2] == ("ok", "Prêt")


def test_startup_texts_have_no_slow_emoji(app):
    """Aucun symbole hors du plan de base dans la barre latérale et le bandeau : le premier
    emoji « double » mesuré par Tk coûte 1,2 s au premier lancement (mesuré sous Windows)."""
    texts = [icon for _, _, icon in pages_pkg.NAV]
    texts += [str(w.cget("text")) for w in (app._restart_button, app._pause_button)]
    for item in app.nav.values():
        texts.append(str(item.icon.cget("text")))
    assert all(ord(ch) <= 0xFFFF for text in texts for ch in text), texts
    assert app._pause_button.cget("text") == "❚❚ Pause"  # pas « ⏸ », pris pour « ⏹ » sous Windows
    assert "Relancer le son" in app._restart_button.cget("text")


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


def test_last_nation_is_only_a_nation_that_is_sure(app):
    """Nation sûre (drapeau, F10, API du jeu) retenue dans last_nation ; jamais « usa » deviné."""
    assert app.cfg["last_nation"] == "" and app.known_nation() is None
    assert app.current_nation() in nations.NATIONS  # (les fenêtres qui en attendent une)
    app.engine.post("nation", ("japan", "écran"))  # détection à l'écran : pas assez sûre
    pump(app, 0.2)
    assert app.cfg["last_nation"] == ""
    app.engine.post("nation", ("germany", engine_mod.API_SOURCE))  # (« lue dans le jeu »)
    assert wait_for(app, lambda: app.cfg["last_nation"] == "germany")
    app.engine.nation = None  # l'API ne répond plus (GeForce Now…)
    assert app.known_nation() == "germany" and app.current_nation() == "germany"
    app.set_nation("italy")
    assert app.cfg["last_nation"] == "italy"
    app.set_nation("auto")
    assert app.cfg["last_nation"] == "italy" and app.known_nation() == "italy"
    pump(app, 0.5)
    assert json.loads((app.base / "config.json").read_text("utf-8"))["last_nation"] == "italy"


def _ear(app, monkeypatch):
    """Ce qui est joué dans le casque (preview) ; la fenêtre n'est pas devant (le joueur est en jeu)."""
    heard: list = []
    monkeypatch.setattr(app.engine.audio, "preview",
                        lambda x, sr=None: heard.append(x if sr is None else ("tone", len(x))) or 0.2,
                        raising=False)
    monkeypatch.setattr(app.engine.audio, "play_file",
                        lambda *a, **k: pytest.fail("rien ne doit partir dans le micro"))
    monkeypatch.setattr(app, "focus_displayof", lambda: None)
    return heard


def _press(app, name):
    """Le raccourci ``name`` (« toggle » = F9, « next_nation » = F10) comme en jeu : par
    l'action que le moteur branche sur la touche (pas par un appel direct)."""
    app.engine.hotkey_actions()[app_mod.normalize_key(app.cfg["hotkeys"][name])]()


def test_f9_and_f10_in_game_are_heard_in_the_headset_only(app, monkeypatch):
    heard = _ear(app, monkeypatch)
    voice = app.cfg.sounds_path / "germany" / "reload" / "Nachladen.wav"
    voice.parent.mkdir(parents=True, exist_ok=True)
    voice.write_bytes(b"RIFF")
    monkeypatch.setattr(app.engine.library, "files",
                        lambda nation, event: [voice] if nation == "germany" else [])
    tones: list[str] = []  # quel petit son (« on » monte, « pause » descend, « nation »…)
    real_tone = app_mod.feedback_tone
    monkeypatch.setattr(app_mod, "feedback_tone", lambda what, *a: tones.append(what) or
                        real_tone(what, *a))
    app.cfg["nation_mode"], app.engine.nation = "manual", "usa"
    app.cfg["enabled"] = True
    _press(app, "next_nation")  # F10 : usa -> germany, une voix allemande au casque
    assert wait_for(app, lambda: heard and not app._bg_threads)
    assert heard == [voice] and app.cfg["last_nation"] == "germany"
    _press(app, "next_nation")  # germany -> ussr, pas de voix : un bip
    assert wait_for(app, lambda: len(heard) == 2 and not app._bg_threads)
    assert heard[1][0] == "tone"
    _press(app, "toggle")  # F9 : pause
    assert wait_for(app, lambda: len(heard) == 3 and not app._bg_threads)
    _press(app, "toggle")  # F9 : reprise
    assert wait_for(app, lambda: len(heard) == 4 and not app._bg_threads)
    assert heard[2][0] == heard[3][0] == "tone"
    assert heard[2][1] == heard[3][1]  # (deux notes chacun : « pause » descend, « on » monte)
    assert tones == ["nation", "pause", "on"]  # 1re F9 : la pause ; 2e : la reprise
    # le bouton de la fenêtre et le clic sur un drapeau : pas de petit son (il voit déjà)
    app.toggle_pause()
    app.toggle_pause()
    app.set_nation("france")
    pump(app, 0.4)
    assert len(heard) == 4
    # option coupée : plus rien
    app.cfg["hotkey_beeps"] = False
    _press(app, "next_nation")
    pump(app, 0.4)
    assert len(heard) == 4
    # fenêtre devant : rien non plus
    app.cfg["hotkey_beeps"] = True
    monkeypatch.setattr(app, "focus_displayof", lambda: app)
    _press(app, "toggle")
    pump(app, 0.4)
    assert len(heard) == 4
    _press(app, "toggle")
    pump(app, 0.2)


def test_manual_nation_at_start_makes_no_sound(tmp_path, monkeypatch):
    """Mode manuel : au démarrage, le moteur annonce sa nation (source « manuel », comme F10).
    Ce n'est pas un geste du joueur : aucun petit son à chaque lancement. F10 ensuite : oui."""
    (tmp_path / "config.json").write_text(
        json.dumps({"nation_mode": "manual", "manual_nation": "germany"}), "utf-8")
    fed: list = []
    monkeypatch.setattr(app_mod.App, "_feedback",
                        lambda self, what, nation=None: fed.append((what, nation)))
    application = make_app(tmp_path)
    try:
        assert wait_for(application, lambda: application.engine.nation == "germany")
        pump(application, 0.3)
        assert fed == []
        _press(application, "next_nation")  # F10
        assert wait_for(application, lambda: fed)
        assert fed[0][0] == "nation" and fed[0][1] != "germany"
    finally:
        settle(application)
        application.close()


def test_shot_without_a_nation_is_said_once(app, monkeypatch):
    """Tir sans aucun son (événement « no_sound » du moteur) : dit une fois, petit son au casque."""
    heard = _ear(app, monkeypatch)
    app.engine.nation = None
    for _ in range(3):
        app.engine.post("no_sound", {"event": "reload", "nation": None})
    assert wait_for(app, lambda: heard and not app._bg_threads)
    pump(app, 0.2)
    said = [t for t in app.toasts.toasts if t.text == app_mod.NO_NATION_SHOT_TEXT]
    assert len(said) == 1 and said[0].kind == "warn" and len(heard) == 1
    app.toasts.clear()
    # nation connue, mais aucun son pour elle : dit aussi, une fois (pas pour « canon prêt »)
    app.engine.post("no_sound", {"event": "ready", "nation": "japan"})
    for _ in range(2):
        app.engine.post("no_sound", {"event": "reload", "nation": "japan"})
    assert wait_for(app, lambda: len(heard) == 2 and not app._bg_threads)
    pump(app, 0.2)
    texts = [t.text for t in app.toasts.toasts]
    assert texts == [app_mod.NO_SOUND_SHOT_TEXT.format(nation=nations.nation_label("japan"))]
    assert "« Japon »" in texts[0] and len(heard) == 2
    app.toasts.clear()


def test_a_real_shot_without_sound_reaches_the_player(app, monkeypatch):
    """Par le vrai moteur : un tir sans son (aucun son rangé) est dit au joueur."""
    heard = _ear(app, monkeypatch)
    monkeypatch.setattr(app.engine.library, "files", lambda nation, event: [])
    app.engine.nation = None
    app.cfg["enabled"] = True
    app.engine.in_battle = True
    assert app.engine.trigger("reload") is False
    assert wait_for(app, lambda: any(t.text == app_mod.NO_NATION_SHOT_TEXT
                                     for t in app.toasts.toasts))
    assert wait_for(app, lambda: heard and not app._bg_threads)
    app.toasts.clear()


def test_band_says_when_the_nation_comes_from_last_time(app):
    """En Auto, nation reprise du lancement d'avant : le bandeau ne dit pas « trouvée toute seule »."""
    app.cfg["nation_mode"] = "auto"
    app.engine.nation, app.engine.nation_source = "germany", engine_mod.LAST_TIME
    app._refresh_band(force=True)
    assert app._nation_hint.cget("text") == "reprise de la dernière fois"
    app.engine.nation_source = engine_mod.API_SOURCE
    app._refresh_band()
    assert app._nation_hint.cget("text") == "trouvée toute seule"


def test_first_run_asks_geforce_now_once(app, monkeypatch):
    asked: list = []

    def answer(dialog) -> None:
        asked.append(dialog)
        dialog.ok_button.invoke()  # « GeForce Now »

    auto_answer(answer)
    app.show_page("help")
    assert app.cfg["first_run_done"] is False
    app.ask_first_run()
    assert len(asked) == 1 and app.cfg["first_run_done"] is True
    assert app.current_page == "home"
    assert any(t.text == app_mod.GFN_HINT_TEXT for t in app.toasts.toasts)
    assert "en dessous" not in app_mod.GFN_HINT_TEXT  # le message est en bas, sous les drapeaux
    assert app.nation_mode() == "auto"  # rien n'est deviné : c'est lui qui clique son drapeau
    app.ask_first_run()  # une seule fois
    assert len(asked) == 1
    app.toasts.clear()
    # nation déjà choisie (ancienne config) : pas de question
    app.cfg["first_run_done"] = False
    app.set_nation("france")
    app.ask_first_run()
    assert len(asked) == 1 and app.cfg["first_run_done"] is True


def test_first_run_question_closed_without_answer_asks_again(app):
    """Fermer « Bienvenue » par la croix ou Échap n'est pas « Sur ce PC » : pas de « l'appli
    trouvera ta nation toute seule » (faux avec GeForce Now), et la question revient."""
    asked: list = []

    def close(dialog) -> None:
        asked.append((dialog.title(), str(dialog.ok_button.cget("text")),
                      str(dialog.cancel_button.cget("text"))))
        dialog.cancel()  # (la croix et Échap font la même chose)

    auto_answer(close)
    app.ask_first_run()
    assert asked == [(app_mod.FIRST_RUN_TITLE, "GeForce Now", "Sur ce PC")]
    assert app.cfg["first_run_done"] is False
    texts = [t.text for t in app.toasts.toasts]
    assert app_mod.PC_HINT_TEXT not in texts and app_mod.GFN_HINT_TEXT not in texts
    # au lancement suivant (ici : un nouvel appel), elle revient ; « Sur ce PC » répond
    auto_answer(lambda dialog: (asked.append(dialog), dialog.cancel_button.invoke()))
    app.ask_first_run()
    assert len(asked) == 2 and app.cfg["first_run_done"] is True
    assert any(t.text == app_mod.PC_HINT_TEXT for t in app.toasts.toasts)
    app.ask_first_run()
    assert len(asked) == 2


def test_main_asks_the_first_run_question_for_the_player_only(tmp_path, monkeypatch):
    from wt_soundboard import config as config_mod

    monkeypatch.delenv("WT_SOUNDBOARD_DIR", raising=False)
    monkeypatch.setattr(config_mod, "app_dir", lambda: tmp_path)
    monkeypatch.setattr(app_mod, "launched_from_temp", lambda folder: False)
    monkeypatch.setattr(config_mod, "find_old_install", lambda **k: None)
    _FakeApp.made = []
    monkeypatch.setattr(app_mod, "App", _FakeApp)
    app_mod.main()
    made = _FakeApp.made[0]
    assert made.later and made.later[0][1] == made.ask_first_run
    monkeypatch.setenv("WT_SOUNDBOARD_DIR", str(tmp_path / "essai"))
    app_mod.main()
    assert _FakeApp.made[1].later == []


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
    for needle in ("CABLE", "GeForce Now", "Copier le journal", "F8", "Enregistrer ma voix",
                   "appuie sur F6", "Hell Let Loose", "onglet « Audio »"):
        assert needle in blob.replace("\u00a0", " ")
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
    # le même texte que celui du journal (Aide, « Copier le journal ») : un seul texte partout
    from wt_soundboard import logsetup

    assert app_mod.GENERIC_ERROR == logsetup.GENERIC_ERROR and "Copier le journal" in app_mod.GENERIC_ERROR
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
    assert any(t.text == app_mod.AUDIO_BACK_TEXT for t in app.toasts.toasts)
    app.toasts.clear()
    # pendant une relance demandée par le joueur, c'est la relance qui dit le résultat
    post("audio_problem", ["cable"])
    assert wait_for(app, lambda: app.audio_problem == ["cable"])
    assert any(t.text == app_mod.AUDIO_STOPPED_TEXT for t in app.toasts.toasts)
    assert "débranché ?" not in app_mod.AUDIO_STOPPED_TEXT  # Windows coupe aussi le son seul
    app.toasts.clear()
    app.audio_restarting = True
    post("audio_problem", [])
    assert wait_for(app, lambda: app.audio_problem == [])
    pump(app, 0.1)
    assert not any(t.text == app_mod.AUDIO_BACK_TEXT for t in app.toasts.toasts)
    app.audio_restarting = False
    app.toasts.clear()

    # une page qui plante dans on_event ne bloque pas les autres
    monkeypatch.setattr(app.pages["home"], "on_event",
                        lambda kind, payload: 1 / 0 if kind == "piege" else None)
    post("piege", None)
    assert wait_for(app, lambda: ("piege", None) in spy.events)
    assert len(app.errors) == 1 and "home" in app.errors[0]
    app.errors.clear()
    app.toasts.clear()


def test_hidden_window_only_serves_messages_then_comes_back(app, monkeypatch):
    """Fenêtre réduite (le joueur joue) : plus de vumètres, de page ni de comptage des sons ;
    les messages (toasts, mini-fenêtre, moteur) passent toujours. Elle revient : tout repart."""
    spy = app.add_page(SpyPage)
    app.show_page("spy")
    counted: list = []
    real_files = app.engine.library.files
    monkeypatch.setattr(app.engine.library, "files",
                        lambda *a, **k: counted.append(1) or real_files(*a, **k))
    pump(app, 0.4)
    assert spy.calls.count("tick") >= 2
    app.withdraw()  # (sous Xvfb, sans gestionnaire de fenêtres, iconify ne réduit pas)
    pump(app, 0.3)
    spy.calls.clear()
    counted.clear()
    app._recount_at = 0.0  # un comptage serait dû
    ran: list = []
    app.call_soon(ran.append, 1)
    app.engine.post("log", "pendant que c'est réduit")
    pump(app, 1.0)
    assert ran == [1] and "pendant que c'est réduit" in [t for _, t in app.activity]
    assert "tick" not in spy.calls and counted == []
    assert app._hidden
    # en jeu, appli réduite : l'écoute du clavier et de la souris reste surveillée
    restarted: list = []
    app.inputs_active = True
    monkeypatch.setattr(app.inputs, "revive", lambda: restarted.append("revive") or True)
    app._inputs_checked_at = 0.0
    pump(app, 0.6)
    assert restarted[:1] == ["revive"] and app._hidden
    assert app_mod.LISTEN_AGAIN_TEXT in [t for _, t in app.activity]
    app.inputs_active = False
    app.deiconify()
    assert wait_for(app, lambda: "tick" in spy.calls, 2.0)
    assert not app._hidden and counted  # comptage refait dès le retour
    app.show_page("home")


def test_sound_counts_are_read_once_per_recount(app, monkeypatch):
    """Les pages relisent les comptages du socle au lieu de reparcourir tous les dossiers ; les
    deux comptages (tous les sons, sons prêts) se font en UN passage (library.counts_both)."""
    reads: list = []
    every, ready = {"usa": {"reload": 3}}, {"usa": {"reload": 2}}
    monkeypatch.setattr(app.engine.library, "counts_both", lambda: reads.append(1) or (every, ready))
    app._recount()
    assert reads == [1] and app._sound_total == 3
    assert app.sound_counts() == every and app.sound_counts(enabled_only=True) == ready
    assert reads == [1]
    app.refresh_library()  # un son ajouté : le socle relit
    assert reads == [1, 1]
    app.sound_counts(enabled_only=True)
    app.sound_counts()
    assert reads == [1, 1]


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
    # aucune nation sûre (Auto, rien trouvé, jamais choisie) : pas de nation devinée
    assert app.known_nation() is None and app.current_nation() == "usa"
    app.open_editor(np.zeros(10, np.float32), 48000)
    app.open_recorder()
    assert calls[0][4]["nation"] is None and calls[1][2]["nation"] is None
    calls.clear()
    app.set_nation("france")
    saved = lambda path: None  # noqa: E731
    assert app.open_editor(np.zeros(10, np.float32), 48000, name="Tir", on_saved=saved) == "fenêtre"
    assert app.open_recorder(event="ready") == "fenêtre"
    assert calls[0] == ("editor", app, 10, 48000, {"name": "Tir", "nation": "france",
                                                   "event": "reload", "source_path": None,
                                                   "on_saved": saved})
    assert calls[1] == ("record", app, {"nation": "france", "event": "ready", "on_saved": None})


def test_update_is_offered_then_downloaded(app, monkeypatch, tmp_path):
    info = updater.UpdateInfo(True, updater.download_url(),
                              "01/12/2026", "Nouvelles voix. Télécharge WTSoundboard.exe et lance-le.",
                              10, "")
    checks: list[tuple] = []
    monkeypatch.setattr(updater, "check", lambda *a, **k: checks.append(a) or info)
    app.check_updates(manual=False)
    assert wait_for(app, lambda: app.update_info is info)
    assert app._update_button.winfo_manager()
    assert any("nouvelle version" in t.text for t in app.toasts.toasts)
    app.toasts.clear()

    # le nouvel exe arrive à côté de l'ancien, pas dans le dossier des données
    program = tmp_path / "Bureau"
    program.mkdir()
    monkeypatch.setattr(app_mod, "exe_dir", lambda: program)
    new_exe = program / "WTSoundboard-nouveau.exe"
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
    assert "01/12/2026" in seen[0] and "Je la télécharge" in seen[0]
    assert "Nouvelles voix." not in seen[0]  # les notes de GitHub restent dans le journal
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
    monkeypatch.setattr(updater, "check", lambda *a, **k: updater.UpdateInfo(False, "", "", ""))
    app.check_updates(manual=True)
    assert wait_for(app, lambda: any("dernière version" in t.text for t in app.toasts.toasts))
    assert not app._update_button.winfo_manager()
    app.toasts.clear()
    monkeypatch.setattr(updater, "check", lambda *a, **k: None)
    monkeypatch.setattr(updater, "last_error", "", raising=False)
    app.check_updates(manual=True)
    assert wait_for(app, lambda: any("Impossible de vérifier" in t.text for t in app.toasts.toasts))
    app.toasts.clear()


def test_update_comes_from_the_official_project_whatever_the_sounds_address(app, monkeypatch,
                                                                              tmp_path):
    """« Adresse du projet GitHub » sert aux sons d'un copain : jamais au programme qu'on lance.
    Vraie recherche (``updater.check``), seule la réponse de GitHub est simulée."""
    official = updater.UPDATE_REPO
    assert app_mod.update_repo() == official == "lenoobduweb38260-collab/soundboard"
    app.cfg["github_repo"] = "copain/sons"
    asked: list[str] = []

    def fake_get(url, timeout=8):
        asked.append(url)
        return json.dumps({"target_commitish": "abcdef1234", "published_at": "2026-12-01T10:00:00Z",
                           "body": "", "assets": [{"name": updater.EXE_NAME, "size": 2,
                                                   "state": "uploaded"}]}).encode()

    monkeypatch.setattr(updater, "_get", fake_get)
    monkeypatch.setattr(updater, "current_build", lambda: {"sha": "1234567", "date": ""})
    app.check_updates(manual=False)
    assert wait_for(app, lambda: app.update_info is not None)
    assert app.update_info.available and app.update_info.url == updater.download_url()
    program = tmp_path / "Bureau"
    program.mkdir()
    monkeypatch.setattr(app_mod, "exe_dir", lambda: program)
    downloads: list = []
    monkeypatch.setattr(updater, "download", lambda url, dest, **k: downloads.append(url) or Path(dest))
    auto_answer(lambda dialog: dialog.close(True))
    app.start_update()
    assert wait_for(app, lambda: len(asked) == 2 and downloads and not app._updating)
    assert all(f"/repos/{official}/" in url and "copain" not in url for url in asked)
    assert downloads == [updater.download_url()]
    app.toasts.clear()


def test_update_already_downloaded_is_not_downloaded_again(app, monkeypatch, tmp_path):
    import hashlib

    program = tmp_path / "Bureau"
    program.mkdir()
    body = b"MZ" + b"x" * 1000
    (program / "WTSoundboard-nouveau.exe").write_bytes(body)
    info = updater.UpdateInfo(True, updater.download_url(),
                              "", "", len(body), hashlib.sha256(body).hexdigest())
    monkeypatch.setattr(updater, "check", lambda *a, **k: info)
    monkeypatch.setattr(app_mod, "exe_dir", lambda: program)
    monkeypatch.setattr(updater, "download", lambda *a, **k: pytest.fail("retéléchargé"))
    app.update_info = info
    seen: list = []
    auto_answer(lambda dialog: seen.append(dialog.title()) or dialog.close(True))
    app.start_update()
    assert wait_for(app, lambda: len(seen) >= 2 and not app._updating)
    assert any("WTSoundboard-nouveau.exe" in text for _, text in app.activity)
    # fichier différent (coupé, abîmé) : il est bien retéléchargé
    (program / "WTSoundboard-nouveau.exe").write_bytes(body[:-1] + b"y")
    assert not app_mod._already_downloaded(program / "WTSoundboard-nouveau.exe", info.size,
                                           info.sha256)
    assert app_mod._already_downloaded(program / "absent.exe", 1, "ab") is False


def _update_ready(application, monkeypatch, tmp_path, answers):
    """Nouvelle version téléchargée, l'exe sait se remplacer (``can_swap``) ; ``answers`` : les
    réponses aux questions, dans l'ordre. Rend (questions vues, remplacements demandés)."""
    new_exe = tmp_path / "WTSoundboard-nouveau.exe"
    info = updater.UpdateInfo(True, updater.download_url(), "", "", 2, "")
    monkeypatch.setattr(updater, "check", lambda *a, **k: info)
    monkeypatch.setattr(app_mod, "exe_dir", lambda: tmp_path)
    monkeypatch.setattr(updater, "download", lambda url, dest, **k: new_exe)
    monkeypatch.setattr(updater, "can_swap", lambda: True)
    swapped: list = []
    seen: list = []
    replies = list(answers)

    def answer(dialog) -> None:
        texts: list[str] = []

        def walk(widget) -> None:
            for child in widget.winfo_children():
                if isinstance(child, tk.ttk.Label):
                    texts.append(str(child.cget("text")))
                walk(child)

        walk(dialog.body)
        seen.append(" ".join(texts).replace("\u00a0", " "))
        dialog.close(replies.pop(0) if replies else True)

    application.update_info = info
    auto_answer(answer)
    return seen, swapped, new_exe


def test_update_can_restart_on_the_new_version(tmp_path, monkeypatch):
    """L'exe sait se remplacer (updater.can_swap / start_swap) : on propose de redémarrer
    dessus ; « Redémarrer » lance le remplacement puis ferme l'appli tout de suite."""
    application = make_app(tmp_path)
    try:
        settle(application)
        seen, swapped, new_exe = _update_ready(application, monkeypatch, tmp_path, [True, True])
        monkeypatch.setattr(updater, "start_swap", lambda path: swapped.append(path) or path)
        application.start_update()
        assert wait_for(application, lambda: application.closing, 10)
        assert swapped == [new_exe] and application._closed
        assert updater.SWAP_QUESTION in seen[1]
    finally:
        widgets.Dialog.auto = None
        application.close()


def test_update_restart_later_or_refused_says_what_to_do(app, monkeypatch, tmp_path):
    """« Plus tard » : on dit où est le nouveau fichier. Remplacement refusé par Windows : la
    phrase de l'updater (« Ferme-la, puis lance … ») est montrée, l'appli reste ouverte."""
    seen, swapped, new_exe = _update_ready(app, monkeypatch, tmp_path, [True, False, True])
    monkeypatch.setattr(updater, "start_swap", lambda path: pytest.fail("pas demandé"))
    app.start_update()
    assert wait_for(app, lambda: len(seen) >= 3 and not app._updating)
    assert updater.install_hint(new_exe) in seen[2] and not app.closing
    seen.clear()

    def refused(path):
        raise updater.UpdateError(updater._swap_refused(path))

    monkeypatch.setattr(updater, "start_swap", refused)
    app.start_update()
    assert wait_for(app, lambda: len(seen) >= 3 and not app._updating)
    assert "Ferme-la, puis lance « WTSoundboard-nouveau.exe »" in seen[2] and not app.closing
    widgets.Dialog.auto = None


def test_github_failures_say_the_real_reason(app, monkeypatch):
    import email.message
    import urllib.error

    def http(code, remaining=None):
        headers = email.message.Message()
        if remaining is not None:
            headers["X-RateLimit-Remaining"] = remaining
        return urllib.error.HTTPError("https://api.github.com/x", code, "x", headers, None)

    text = app_mod.github_error_text
    assert text(http(403, "0"), "a/b") == app_mod.GITHUB_BUSY_TEXT
    assert text(http(429), "a/b") == app_mod.GITHUB_BUSY_TEXT
    assert text(http(403, "12"), "a/b") == app_mod.GITHUB_REFUSED_TEXT
    assert "« copain/sons »" in text(http(404), "copain/sons")
    assert text(ValueError("pas du JSON"), "a/b") == app_mod.GITHUB_PORTAL_TEXT
    assert text(PermissionError("refusé"), "a/b") == app_mod.GITHUB_DISK_TEXT
    assert "pas d'internet" in text(urllib.error.URLError("hors ligne"), "a/b")
    assert text(http(404), "a/b", sounds=False) == app_mod.UPDATE_UNKNOWN_TEXT
    assert text(http(403, "0"), sounds=False) == app_mod.GITHUB_BUSY_TEXT
    assert text(None, sounds=False) == app_mod.UPDATE_UNKNOWN_TEXT

    from wt_soundboard import sync

    app.cfg["github_repo"] = "copain/sons"
    monkeypatch.setattr(sync, "sync_sounds", lambda *a, **k: (_ for _ in ()).throw(http(404)))
    app.sync_sounds()
    assert wait_for(app, lambda: not app.syncing and app.toasts.toasts)
    told = [t.text for t in app.toasts.toasts]
    assert any("Je ne trouve pas le projet GitHub « copain/sons »" in t and
               "restent utilisables" in t for t in told)
    assert not any("pas d'internet" in t for t in told)
    app.toasts.clear()
    # recherche de mise à jour : la phrase de updater.last_error (vraie recherche) est dite
    def busy(url, timeout=8):
        raise http(403, "0")

    monkeypatch.setattr(updater, "_get", busy)
    app.check_updates(manual=True)
    assert wait_for(app, lambda: any(t.text == updater.TOO_MANY for t in app.toasts.toasts))
    assert updater.last_error == updater.TOO_MANY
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
    assert any(t.text == "Voix toutes prêtes à jour : 1 nouvelle voix." for t in app.toasts.toasts)
    app.toasts.clear()
    given: dict = {}

    def with_library(repo, dest, branch, progress=None, library=None):
        given["library"] = library
        return {"downloaded": 3, "unchanged": 0, "removed": 0, "total": 4, "trashed": 2}

    monkeypatch.setattr(sync, "sync_sounds", with_library)
    app.sync_sounds(quiet=True, on_done=results.append)
    assert wait_for(app, lambda: len(results) == 2)
    assert given["library"] is app.engine.library  # la bibliothèque de l'appli, pas une autre
    # un son du joueur mis de côté : dit même quand la synchro est silencieuse (au démarrage)
    told = [t for t in app.toasts.toasts if "corbeille" in t.text]
    assert len(told) == 1 and told[0].kind == "warn" and "2 sons que tu avais faits" in told[0].text
    app.toasts.clear()
    app.sync_sounds(on_done=results.append)
    assert wait_for(app, lambda: len(results) == 3)
    assert any("3 nouvelles voix." in t.text for t in app.toasts.toasts)
    assert not any("(x)" in t.text for t in app.toasts.toasts)
    results.pop()
    results.pop()
    app.toasts.clear()
    app.cfg["github_repo"] = ""
    app.sync_sounds()
    assert any("adresse GitHub" in t.text for t in app.toasts.toasts)
    assert not any("dépôt" in t.text for t in app.toasts.toasts)
    app.cfg["github_repo"] = "x/y"
    app.toasts.clear()

    def offline(*a, **k):
        raise OSError("pas de réseau")

    monkeypatch.setattr(sync, "sync_sounds", offline)
    app.sync_sounds(on_done=results.append)
    assert wait_for(app, lambda: len(results) == 2)
    assert results[1] is None
    assert any("GitHub" in t.text and t.kind == "warn" for t in app.toasts.toasts)
    # le journal d'activité, que le joueur voit, n'affiche pas l'erreur brute
    activity = [text for _, text in app.activity]
    assert app_mod.SYNC_FAILED_TEXT in activity
    assert not any("pas de réseau" in text for text in activity)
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
def test_copied_log_hides_the_home_folder_even_without_the_log_file(app, monkeypatch):
    """Secours (fichier journal illisible) : le journal d'activité copié cache aussi ton dossier
    personnel (donc ton nom)."""
    from wt_soundboard import logsetup

    monkeypatch.setattr(logsetup, "tail", lambda *a, **k: "")
    app.log(f"Son ajouté : {Path.home() / 'Musique' / 'cri.wav'}")
    app.copy_log()
    copied = app.clipboard_get()
    assert "cri.wav" in copied and str(Path.home()) not in copied
    app.toasts.clear()


def test_screen_photo_hotkey_is_not_called_capture(app):
    """F6 garde un son (« Tes captures ») ; F7 prend une photo de l'écran : pas le même mot."""
    assert app.hotkey_labels["capture"].startswith("Photo de l'écran")
    assert "aptur" not in app.hotkey_labels["capture"]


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


def test_theme_read_failure_restarts_with_a_fresh_window(tmp_path, monkeypatch):
    """Windows rate parfois la lecture d'un fichier du thème : il reste chargé à moitié et ne se
    relit pas dans la même fenêtre (« Theme sun-valley-light already exists »). L'appli doit
    repartir d'une fenêtre neuve et s'ouvrir normalement."""
    import sv_ttk

    real = theme.apply
    calls: list[int] = []

    def flaky(root, *args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            light = Path(sv_ttk.__file__).parent / "theme" / "light.tcl"
            root.tk.call("source", str(light))  # la moitié du thème est chargée…
            raise tk.TclError("couldn't read file dark.tcl: No error")  # …puis la panne
        return real(root, *args, **kwargs)

    monkeypatch.setattr(theme, "apply", flaky)
    application = app_mod.App(tmp_path, network=False, listen=False, strict_threads=True)
    try:
        pump(application, 0.3)
        assert len(calls) == 2
        assert str(application.tk.call("ttk::style", "theme", "use")) == "sun-valley-dark"
        assert application.winfo_viewable() and set(application.pages) >= {"home", "help"}
        assert application.errors == [] and application.thread_violations == []
    finally:
        application.close()
    assert application.live_threads() == []


@pytest.mark.parametrize("message", [
    'Can\'t find a usable init.tcl in the following directories: … couldn\'t read file "init.tcl": No error',
    'invalid command name "tcl_findLibrary"',
    'Can\'t find a usable tk.tcl in the following directories: … no such file or directory',
])
def test_window_creation_is_retried_when_tcl_cannot_read_its_files(tmp_path, monkeypatch, message):
    """Premier lancement sous Windows : l'antivirus tient encore les fichiers de Tcl. Les trois
    messages ont été vus sur la machine d'essai ; l'appli doit réessayer, pas renoncer."""
    monkeypatch.setattr(app_mod, "START_RETRY_WAITS", (0.01, 0.01))
    real = tk.Tk.__init__
    calls: list[int] = []

    def flaky(self, *args, **kwargs):
        calls.append(1)
        if len(calls) <= 2:
            raise tk.TclError(message)
        real(self, *args, **kwargs)

    monkeypatch.setattr(tk.Tk, "__init__", flaky)
    application = app_mod.App(tmp_path, network=False, listen=False, strict_threads=True)
    try:
        pump(application, 0.2)
        assert len(calls) == 3 and application.winfo_viewable()
        assert application.errors == [] and application.thread_violations == []
    finally:
        application.close()
    # la panne dure : après le dernier essai, l'erreur remonte (main() l'explique au joueur)
    calls.clear()
    monkeypatch.setattr(tk.Tk, "__init__", lambda self, *a, **k: (_ for _ in ()).throw(tk.TclError(message)))
    with pytest.raises(tk.TclError):
        app_mod.App(tmp_path, network=False, listen=False)


def press_key(app, keysym: str) -> None:
    """Une touche tapée dans la fenêtre. Sous Windows, Tk ne livre une touche simulée qu'à une
    fenêtre au premier plan (pas toujours vrai sur la machine d'essai) : on la donne alors à la
    liaison <KeyPress> de la fenêtre, comme Tk le ferait."""
    app.focus_force()
    pump(app, 0.05)
    if sys.platform == "win32" and app.focus_get() is None:
        picker = widgets.KeyPicker._active
        if picker is not None:
            picker._tk_key(types.SimpleNamespace(keysym=keysym, char="", widget=app))
        return
    app.event_generate("<KeyPress>", keysym=keysym)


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
    press_key(app, "F5")
    pump(app, 0.1)
    assert not picker.listening and app.cfg["hotkeys"]["play"] == "f5"
    assert picker.value_label.cget("text") == "F5" and "f5" in app.inputs.hotkeys
    picker._last_capture = 0.0
    picker.button.invoke()
    press_key(app, "Escape")  # Échap annule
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
    # souris refusée (c'est le défaut) : on continue d'attendre, puis la touche est prise
    assert picker.mouse is False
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


# ---------------------------------------------------------------- corrections après relecture
def test_hotkey_declared_by_a_page_is_bound_at_first_start(tmp_path, monkeypatch):
    """Un raccourci créé par une page avec ``default=`` marche dès le premier lancement."""
    real = pages_pkg._import

    class Arty(Page):
        key = "artillery"
        title = "Artillerie"

        def build(self) -> None:
            self.got: list = []
            self.key_var = self.app.var("hotkeys.arty_map", default="f4")
            self.app.hotkey_labels["arty_map"] = "Mesurer sur la carte"

        def on_event(self, kind, payload) -> None:
            if kind == "hotkey":
                self.got.append(payload)

    monkeypatch.setattr(pages_pkg, "_import", lambda key: Arty if key == "artillery" else real(key))
    application = make_app(tmp_path)
    try:
        page = application.pages["artillery"]
        assert application.cfg["hotkeys"]["arty_map"] == "f4"
        assert "f4" in application.inputs.dynamic  # branché sans rien demander
        application.inputs.dynamic["f4"]()
        assert wait_for(application, lambda: page.got == ["arty_map"])
        # déclaré plus tard (dans un on_show, par exemple) : branché tout seul aussi
        application.var("hotkeys.arty_quick", default="f3")
        assert wait_for(application, lambda: "f3" in application.inputs.dynamic, 2.0)
        application.var("hotkeys.sans_touche", default="")  # pas de touche : rien à brancher
        pump(application, 0.1)
        assert application.errors == [] and application.thread_violations == []
        settle(application)
    finally:
        application.close()
    assert json.loads((tmp_path / "config.json").read_text("utf-8"))["hotkeys"]["arty_map"] == "f4"


def test_var_ignores_unreadable_values_and_survives_bad_callbacks(app):
    spy = app.add_page(SpyPage)
    # transform qui lève (champ vidé) : ignoré, sans message ni trace
    delay = app.var("fire_delay", tk.StringVar, transform=lambda text: float(text.replace(",", ".")),
                    show=lambda value: str(value).replace(".", ","))
    delay.set("3,5")
    assert app.cfg["fire_delay"] == 3.5
    for unreadable in ("", "abc", "3,5,1"):
        delay.set(unreadable)
        assert app.cfg["fire_delay"] == 3.5
    weird = app.var("chance", tk.StringVar, transform=lambda text: 1 / float(text))
    weird.set("0")  # division par zéro dans transform : ignorée aussi
    assert app.cfg["chance"] == 1.0
    assert app.errors == [] and app.toasts.toasts == []

    # un on_change qui plante : signalé, les suivants et les pages sont prévenus quand même
    calls: list[str] = []
    cooldown = app.var("cooldown", tk.DoubleVar, on_change=lambda: 1 / 0)
    app.var("cooldown", tk.DoubleVar, on_change=lambda: calls.append("suivant"))
    cooldown.set(8.0)
    assert app.cfg["cooldown"] == 8.0 and calls == ["suivant"]
    assert ("config", "cooldown") in spy.events
    assert len(app.errors) == 1 and "cooldown" in app.errors[0]
    app.errors.clear()
    app.toasts.clear()


def test_on_change_is_called_when_the_engine_changes_a_value(app):
    calls: list[bool] = []
    enabled = app.var("enabled", tk.BooleanVar, on_change=lambda: calls.append(app.cfg["enabled"]))
    app.engine.toggle()  # comme le raccourci Pause, depuis le moteur
    assert wait_for(app, lambda: calls == [False])
    assert enabled.get() is False
    pump(app, 0.2)
    assert calls == [False]  # une seule fois
    enabled.set(True)  # depuis l'interface : une fois aussi
    assert calls == [False, True]
    nations_seen: list[str] = []
    app.var("manual_nation", on_change=lambda: nations_seen.append(app.cfg["manual_nation"]))
    app.set_nation("japan")
    assert nations_seen == ["japan"]
    app.set_nation("japan")
    assert nations_seen == ["japan"]


def test_tick_errors_pause_the_page_then_it_is_tried_again(tmp_path, monkeypatch):
    monkeypatch.setattr(app_mod, "TICK_PAUSE", 1.0)
    application = make_app(tmp_path)

    class Flaky(Page):
        key = "flaky"
        title = "Capricieuse"

        def build(self) -> None:
            self.broken = False
            self.good = self.bad = 0

        def on_tick(self) -> None:
            if self.broken:
                self.bad += 1
                raise RuntimeError("panne passagère")
            self.good += 1

    try:
        page = application.add_page(Flaky)
        application.show_page("flaky")
        assert wait_for(application, lambda: page.good >= 2, 3.0)
        page.broken = True
        assert wait_for(application, lambda: page.bad >= 3, 3.0)
        pump(application, 0.3)
        assert page.bad == 3  # en pause : la page n'est pas rappelée en boucle
        page.broken = False
        good = page.good
        assert wait_for(application, lambda: page.good > good, 3.0)  # réessayée toute seule
        assert len(application.errors) == 1 and "flaky" in application.errors[0]  # une trace, pas 3
        # revenir sur la page la réessaie tout de suite, sans attendre la fin de la pause
        page.broken = True
        bad = page.bad
        assert wait_for(application, lambda: page.bad >= bad + 3, 3.0)
        page.broken = False
        application.show_page("home")
        good = page.good
        application.show_page("flaky")
        assert wait_for(application, lambda: page.good > good, 0.6)
        application.toasts.clear()
        settle(application)
    finally:
        application.close()
    assert application.thread_violations == []


def test_loop_survives_a_sound_engine_that_answers_nonsense(app, monkeypatch):
    spy = app.add_page(SpyPage)
    app.show_page("spy")
    for answer in (None, "n'importe quoi", {"mic": "fort", "out": None}, {"mic": float("nan")}):
        monkeypatch.setattr(app.engine.audio, "levels", lambda value=answer: value)
        ticks = spy.calls.count("tick")
        assert wait_for(app, lambda: spy.calls.count("tick") >= ticks + 2, 3.0), answer
    assert app.errors == []
    # une faute dans la boucle elle-même : une seule trace, et la boucle continue
    monkeypatch.setattr(app, "_refresh_band", lambda *a, **k: 1 / 0)
    count = app._poll_count
    pump(app, 0.6)
    assert app._poll_count > count + 5
    assert len(app.errors) == 1 and "boucle" in app.errors[0]
    monkeypatch.undo()
    app.errors.clear()
    app.toasts.clear()


def test_faulty_page_cannot_flood_the_log_with_event_errors(app):
    class Bad(Page):
        key = "bad"
        title = "Fautive"

        def on_event(self, kind, payload) -> None:
            if kind == "played":
                raise KeyError("label")

    app.add_page(Bad)
    spy = app.add_page(SpyPage)
    for i in range(60):
        app.engine.post("played", {"event": "pad", "file": f"{i}.wav", "label": str(i)})
    assert wait_for(app, lambda: sum(1 for kind, _ in spy.events if kind == "played") == 60)
    assert len(app.errors) == app_mod.EVENT_ERRORS_FULL  # 3 traces, pas 60
    app.errors.clear()
    for i in range(app_mod.MAX_ERRORS_KEPT + 50):  # app.errors ne grossit pas sans fin
        app._remember_error(f"erreur {i}")
    assert len(app.errors) == app_mod.MAX_ERRORS_KEPT and app.errors[-1].endswith("249")
    app.errors.clear()
    app.toasts.clear()


def test_close_hides_the_window_before_waiting_for_workers(tmp_path, monkeypatch):
    application = make_app(tmp_path)
    settle(application)
    token = application.set_busy("Je télécharge…")
    assert token and application._busy_box.winfo_manager()
    states: list[str] = []
    real_stop = application.engine.stop

    def stop() -> None:
        states.append(application.state())
        real_stop()

    monkeypatch.setattr(application.engine, "stop", stop)
    application.run_bg(lambda: time.sleep(0.5))
    application.close()
    assert states == ["withdrawn"]  # plus rien à l'écran pendant l'attente des fils
    assert application.live_threads() == [] and application.errors == []


def test_small_wheel_movements_add_up_to_one_notch(app):
    app.show_page("help")
    pump(app, 0.3)
    scroller = app.pages["help"].scroller
    assert scroller.can_scroll() and scroller.position() == 0.0
    x = scroller.winfo_rootx() + scroller.winfo_width() // 2
    y = scroller.winfo_rooty() + scroller.winfo_height() // 2
    for _ in range(9):  # pavé tactile : dix petits mouvements valent UN cran
        app.event_generate("<MouseWheel>", delta=-12, rootx=x, rooty=y)
    pump(app, 0.05)
    assert scroller.position() == 0.0
    app.event_generate("<MouseWheel>", delta=-12, rootx=x, rooty=y)
    pump(app, 0.05)
    one_notch = scroller.position()
    assert one_notch > 0.0
    scroller.scroll_to_top()
    pump(app, 0.05)
    app.event_generate("<MouseWheel>", delta=-120, rootx=x, rooty=y)  # une vraie molette
    pump(app, 0.05)
    assert scroller.position() == pytest.approx(one_notch)
    app.event_generate("<MouseWheel>", delta=240, rootx=x, rooty=y)
    pump(app, 0.05)
    assert scroller.position() == 0.0
    if not sys.platform.startswith("linux"):  # boutons latéraux de la souris : rien ne défile
        assert not app.bind_all("<Button-4>") and not app.bind_all("<Button-5>")


def test_editor_says_soon_when_the_whole_dialogs_package_is_missing(app, monkeypatch):
    """Dans le .exe, tant qu'aucune fenêtre n'existe, c'est tout le paquet « dialogs » qui manque."""
    class Missing:  # comme dans le .exe : le paquet lui-même est introuvable
        @staticmethod
        def find_spec(fullname, path=None, target=None):
            if fullname.startswith("wt_soundboard.ui.dialogs"):
                raise ModuleNotFoundError(f"No module named {fullname!r}", name=fullname)
            return None

    for name in list(sys.modules):
        if name.startswith("wt_soundboard.ui.dialogs"):
            monkeypatch.delitem(sys.modules, name)
    monkeypatch.delattr(sys.modules["wt_soundboard.ui"], "dialogs", raising=False)
    monkeypatch.setattr(sys, "meta_path", [Missing, *sys.meta_path])
    with pytest.raises(ModuleNotFoundError) as caught:
        importlib.import_module("wt_soundboard.ui.dialogs.editor")
    assert caught.value.name == "wt_soundboard.ui.dialogs"  # c'est bien le paquet qui manque
    assert app.open_editor(np.zeros(100, np.float32), 44100) is None
    assert app.open_recorder() is None
    assert sum("bientôt" in t.text for t in app.toasts.toasts) == 2
    app.toasts.clear()


def test_to_photo_keeps_colours_with_and_without_transparency(app):
    bgr = np.zeros((40, 60, 3), np.uint8)
    bgr[:, :] = (10, 120, 250)  # bleu 10, vert 120, rouge 250
    photo = flags.to_photo(bgr, app)
    assert (photo.width(), photo.height()) == (60, 40)
    assert tuple(int(v) for v in photo.get(30, 20)) == (250, 120, 10)
    bgra = np.dstack([bgr, np.full((40, 60), 255, np.uint8)])
    photo2 = flags.to_photo(bgra, app)
    assert tuple(int(v) for v in photo2.get(30, 20)) == (250, 120, 10)
    gray = flags.to_photo(np.full((8, 9), 77, np.uint8), app)
    assert (gray.width(), gray.height()) == (9, 8) and int(gray.get(1, 1)[0]) == 77


def test_theme_switch_reaches_sticky_toasts_and_opened_lists(app):
    app.show_page("help")
    combo = tk.ttk.Combobox(app.pages["help"].body, state="readonly", values=["Casque", "Enceintes"])
    combo.pack()
    pump(app, 0.2)
    listbox = f"{combo}.popdown.f.l"
    try:  # la liste n'existe qu'après avoir été ouverte une fois
        app.tk.call("ttk::combobox::Post", str(combo))
        pump(app, 0.1)
        app.tk.call("ttk::combobox::Unpost", str(combo))
        opened = bool(int(app.tk.call("winfo", "exists", listbox)))
    except tk.TclError:  # pragma: no cover - Tk sans ces commandes
        opened = False
    if opened:
        assert str(app.tk.call(listbox, "cget", "-background")).lower() == theme.DARK["bg"]
    app.toast("Tes réglages étaient abîmés.", "warn", 0)
    toast = app.toasts.toasts[0]
    size = app.tk.call("font", "configure", theme.font("body"), "-size")
    scale = theme.scale
    app.cfg["ui_scale"] = 1.5  # changé dans Réglages : ne vaut qu'au prochain lancement
    app.set_theme("light")
    pump(app, 0.3)
    assert str(toast.cget("background")).lower() == theme.LIGHT["toast_bg"]
    assert str(toast.cget("highlightbackground")).lower() == theme.LIGHT["border"]
    assert str(toast._bar.cget("background")).lower() == theme.LIGHT["warn"]
    if opened:
        assert str(app.tk.call(listbox, "cget", "-background")).lower() == theme.LIGHT["bg"]
    assert app.tk.call("font", "configure", theme.font("body"), "-size") == size
    assert theme.scale == scale
    app.set_theme("dark")
    pump(app, 0.2)
    assert str(toast.cget("background")).lower() == theme.DARK["toast_bg"]
    app.cfg["ui_scale"] = 1.0
    app.toasts.clear()
    combo.destroy()


def test_field_text_follows_the_interface_size(tmp_path):
    (tmp_path / "config.json").write_text(json.dumps(
        {"ui_scale": 1.25, "auto_sync": False, "check_updates": False, "config_version": 2}),
        encoding="utf-8")
    application = make_app(tmp_path)
    try:
        def line_height(font_name) -> int:
            return int(application.tk.call("font", "metrics", str(font_name), "-linespace"))

        body = line_height(theme.font("body"))
        small = line_height(theme.font("small"))
        assert body > small
        parent = application.pages["home"].body
        for widget in (tk.ttk.Entry(parent), tk.ttk.Combobox(parent), tk.ttk.Spinbox(parent)):
            assert line_height(widget.cget("font")) == body, widget.winfo_class()
        assert line_height(theme.font("smallbold")) == small  # la tuile choisie ne grandit pas
        settle(application)
    finally:
        application.close()
    assert application.errors == []


def test_nation_picker_wraps_and_does_not_move_when_clicked(app):
    page = app.pages["home"]
    app.show_page("home")
    narrow = tk.ttk.Frame(page.body, width=theme.px(306), height=theme.px(400))
    narrow.pack(anchor="w")
    narrow.pack_propagate(False)
    picker = widgets.NationPicker(narrow, value="usa")
    picker.pack(anchor="w")
    pump(app, 0.3)
    width = narrow.winfo_width()
    assert 1 <= picker.columns < 6  # replié : moins de colonnes que le maximum
    for key, tile in picker.tiles.items():  # aucune nation coupée
        assert tile.winfo_ismapped(), key
        right = tile.winfo_rootx() + tile.winfo_width()
        assert right <= narrow.winfo_rootx() + width, key
        assert tile.winfo_rooty() + tile.winfo_height() <= picker.winfo_rooty() + picker.winfo_height()

    def places() -> dict:
        app.update()
        return {key: (tile.winfo_rootx(), tile.winfo_rooty(), tile.winfo_width(), tile.winfo_height())
                for key, tile in picker.tiles.items()}

    before = places()
    for key in ("uk", "japan", "auto", "usa"):  # choisir une nation ne pousse pas ses voisines
        picker.tiles[key].event_generate("<Button-1>")
        assert picker.get() == key
        assert places() == before, key
    # plus de place : la grille reprend ses 6 colonnes, sans jamais dépasser le maximum demandé
    narrow.configure(width=theme.px(700))
    pump(app, 0.3)
    assert picker.columns == 6
    narrow.configure(width=theme.px(120))
    pump(app, 0.3)
    assert picker.columns == 1 and all(t.winfo_ismapped() for t in picker.tiles.values())
    # un petit texte plus large que sa tuile élargit sa colonne : rien n'est coupé
    narrow.configure(width=theme.px(700))
    pump(app, 0.3)
    before_width = picker.tiles["france"].winfo_width()
    picker.set_badges({"france": "123 sons désactivés"})
    pump(app, 0.3)
    france = picker.tiles["france"]
    assert france.winfo_width() > before_width
    assert france.badge_label.winfo_width() >= france.badge_label.winfo_reqwidth()
    column = france.grid_info()["column"]
    same = {t.winfo_width() for t in picker.tiles.values() if t.grid_info()["column"] == column}
    assert len(same) == 1  # toute la colonne a la même largeur
    last = max(picker.tiles.values(), key=lambda t: t.winfo_rootx() + t.winfo_width())
    assert last.winfo_rootx() + last.winfo_width() <= picker.winfo_rootx() + picker.winfo_width()
    narrow.destroy()


def test_dialog_timers_do_not_outlive_the_dialog(app):
    """Une minuterie posée dans une fenêtre fermée avant l'échéance ne doit plus jamais sonner."""
    rang: list[str] = []
    dialog = widgets.Dialog(app, "Essai")
    label = tk.ttk.Label(dialog.body, text="…")
    label.pack()
    dialog.show()
    dialog.after(150, lambda: rang.append("fenêtre"))
    label.after(150, lambda: rang.append("texte"))
    app.after(150, lambda: rang.append("appli"))  # celle de l'appli, elle, doit sonner
    pending = len(app.tk.splitlist(app.tk.call("after", "info")))
    dialog.close()
    assert len(app.tk.splitlist(app.tk.call("after", "info"))) == pending - 2
    pump(app, 0.4)
    assert rang == ["appli"]


def test_key_picker_mouse_space_compact_and_narrow(app):
    page = app.pages["home"]
    app.show_page("home")
    box = tk.ttk.Frame(page.body, width=theme.px(234), height=theme.px(200))
    box.pack(anchor="w")
    box.pack_propagate(False)
    toggle = widgets.KeyPicker(box, app, app.var("hotkeys.toggle"))  # clavier seulement (défaut)
    toggle.pack(fill="x")
    fire = widgets.KeyPicker(box, app, app.var("fire_key"), mouse=True)
    fire.pack(fill="x", pady=4)
    pad_key = tk.StringVar(master=app, value="num1")
    compact = widgets.KeyPicker(box, app, pad_key, compact=True)
    compact.pack(anchor="w")
    other = tk.ttk.Button(page.body, text="Un autre bouton")
    other.pack(anchor="w")
    pump(app, 0.3)

    # carte étroite : les boutons restent entiers, c'est le texte qui raccourcit
    for picker in (toggle, fire):
        for button in (picker.button, picker.clear_button):
            assert button.winfo_width() >= button.winfo_reqwidth()
            assert button.winfo_rootx() + button.winfo_width() <= box.winfo_rootx() + box.winfo_width()
    assert compact.winfo_reqwidth() <= theme.px(165)  # tient dans une colonne de la grille des pads
    assert compact.button.cget("text") == "Pavé 1"

    def warp_to(widget) -> bool:
        x = widget.winfo_rootx() - app.winfo_rootx() + 6
        y = widget.winfo_rooty() - app.winfo_rooty() + 6
        app.event_generate("<Motion>", warp=True, x=x, y=y)
        pump(app, 0.1)
        return toggle._pointer_widget() is widget

    app.inputs_active = True  # comme avec l'écoute globale du clavier et de la souris
    # 1. clavier seulement : un clic ailleurs annule, il ne devient jamais « Clic gauche »
    toggle.button.invoke()
    assert toggle.listening and app.inputs.capture_next is not None
    warp_to(other)
    app.inputs.capture_next("mouse_left")
    pump(app, 0.1)
    assert not toggle.listening and app.cfg["hotkeys"]["toggle"] == "f9"
    assert app.inputs.capture_next is None and app.toasts.toasts == []

    # 2. Espace peut être choisie : le clavier n'est plus sur le bouton « Annuler »
    toggle._last_capture = 0.0
    toggle.button.focus_force()
    app.update()
    toggle.button.invoke()
    app.update()
    assert toggle.listening and app.focus_get() is not toggle.button
    focused = app.focus_get() or app
    focused.event_generate("<KeyPress-space>")
    focused.event_generate("<KeyRelease-space>")
    app.update()
    assert toggle.listening  # Espace n'a pas « cliqué » sur Annuler
    app.inputs.capture_next("space")
    pump(app, 0.1)
    assert not toggle.listening and app.cfg["hotkeys"]["toggle"] == "space"
    assert toggle.value_label.cget("text") == "Espace"

    # 3. souris acceptée : un bouton latéral est pris, même la souris restée sur « Annuler »
    fire._last_capture = 0.0
    fire.button.invoke()
    assert fire.listening
    assert fire.value_label.cget("text") in ("Appuie sur une touche, ou clique ici",
                                             "Touche, ou clique ici", "Appuie…")
    warp_to(fire.button)
    app.inputs.capture_next("mouse_x1")
    pump(app, 0.1)
    assert not fire.listening and app.cfg["fire_key"] == "mouse_x1"
    #    le clic gauche : ailleurs il annule, sur le texte d'attente il est choisi
    fire._last_capture = 0.0
    fire.button.invoke()
    warp_to(other)
    if not fire._over_label():
        app.inputs.capture_next("mouse_left")
        pump(app, 0.1)
        assert not fire.listening and app.cfg["fire_key"] == "mouse_x1"
        assert app.inputs.capture_next is None
    else:  # pragma: no cover - souris non pilotable, restée par hasard sur le texte
        fire._stop_listening()
    fire._last_capture = 0.0
    fire.button.invoke()
    if warp_to(fire.value_label):  # la machine d'essai a bien déplacé la souris
        app.inputs.capture_next("mouse_left")
        pump(app, 0.1)
        assert not fire.listening and app.cfg["fire_key"] == "mouse_left"
    else:  # pragma: no cover - pas de souris pilotable ici
        fire._stop_listening()

    # 4. version compacte : la touche est écrite sur le bouton, qui ne change pas de taille
    width = compact.button.winfo_width()
    compact.button.invoke()
    app.update()
    assert compact.listening and compact.button.cget("text") == "Appuie…"
    assert compact.button.winfo_width() == width
    app.inputs.capture_next("f2")
    pump(app, 0.1)
    assert pad_key.get() == "f2" and compact.button.cget("text") == "F2"
    compact.clear()
    # (sans touche, le petit bouton invite à cliquer : « Choisir… », pas la valeur « Aucune »)
    assert pad_key.get() == "" and compact.button.cget("text") == widgets.CHOOSE_KEY
    assert compact.clear_button.instate(["disabled"])  # rien à enlever

    # deux « Changer » de suite : un seul choix de touche en attente à la fois
    toggle._last_capture = fire._last_capture = 0.0
    toggle.button.invoke()
    fire.button.invoke()
    assert fire.listening and not toggle.listening
    assert toggle.value_label.cget("text") == "Espace" and toggle.button.cget("text") == "Changer"
    fire._stop_listening()
    assert app.inputs.capture_next is None

    # 5. sans écoute globale : un clic ailleurs dans la fenêtre annule aussi ; un clic sur le
    #    texte d'attente choisit le bouton de souris (si la souris est acceptée)
    app.inputs_active = False
    toggle._last_capture = 0.0
    toggle.button.invoke()
    assert toggle.listening
    other.event_generate("<ButtonPress-1>", x=3, y=3)
    other.event_generate("<ButtonRelease-1>", x=3, y=3)
    app.update()
    assert not toggle.listening and app.cfg["hotkeys"]["toggle"] == "space"
    fire.choose("f1")
    fire._last_capture = 0.0
    fire.button.invoke()
    fire.value_label.event_generate("<ButtonPress-3>", x=3, y=3)
    app.update()
    assert not fire.listening and app.cfg["fire_key"] == "mouse_right"
    toggle._last_capture = 0.0
    toggle.button.invoke()
    toggle.value_label.event_generate("<ButtonPress-1>", x=3, y=3)  # clavier seulement : annule
    app.update()
    assert not toggle.listening and app.cfg["hotkeys"]["toggle"] == "space"
    app.toasts.clear()
    box.destroy()
    other.destroy()


def test_page_content_stops_growing_in_a_wide_window(app):
    """Le titre et le contenu d'une page s'arrêtent à ``max_width`` (lignes de texte lisibles).

    Essayé avec de petites limites pour ne pas dépendre de la taille de l'écran d'essai.
    """
    class Narrow(Page):
        key = "narrow"
        title = "Texte"
        max_width = 500

        def build(self) -> None:
            self.text = widgets.WrapLabel(self.card("Carte").body, text="mot " * 200)
            self.text.pack(fill="x")

    class Fixed(Page):
        key = "fixed"
        title = "Sans défilement"
        scroll = False
        max_width = 400

    class Wide(Page):
        key = "wide"
        title = "Grande liste"
        scroll = False
        max_width = None

    narrow, fixed, wide = app.add_page(Narrow), app.add_page(Fixed), app.add_page(Wide)
    assert app.pages["help"]._limit == theme.px(920)  # la limite par défaut des pages
    assert app.pages["help"].scroller.max_width == theme.px(920) - theme.px(14)

    app.show_page("narrow")
    pump(app, 0.4)
    limit = theme.px(500)
    assert narrow.winfo_width() > limit + theme.px(100)  # la fenêtre est plus large que la limite
    assert narrow.body.winfo_width() <= limit and narrow.header.winfo_width() <= limit
    assert narrow.text.winfo_width() < limit  # le texte se replie dans la limite
    assert narrow.body.winfo_rootx() == narrow.winfo_rootx()  # calé à gauche
    assert narrow.scroller.winfo_width() == narrow.winfo_width()  # la barre reste au bord

    app.show_page("fixed")
    pump(app, 0.3)
    assert fixed.body.winfo_width() <= theme.px(400) and fixed.header.winfo_width() <= theme.px(400)
    assert fixed.body.winfo_rootx() == fixed.winfo_rootx()

    app.show_page("wide")
    pump(app, 0.3)
    assert wide.body.winfo_width() == wide.winfo_width()  # max_width = None : toute la largeur
    assert wide.header.winfo_width() == wide.winfo_width()

    # fenêtre plus étroite que la limite : rien n'est retiré, la page prend toute la place
    app.show_page("help")
    pump(app, 0.3)
    page = app.pages["help"]
    if page.winfo_width() < page._limit:
        assert page._extra == 0 and page.header.winfo_width() == page.winfo_width()
        assert page.body.winfo_width() >= page.winfo_width() - theme.px(40)


def test_waveform_labels_never_overlap(app):
    shots = load_shots_module()
    page = app.pages["home"]
    app.show_page("home")
    wave = widgets.Waveform(page.body, height=150)
    wave.pack(fill="x")
    wave.set_audio(shots.demo_sound(), shots.SR)
    pump(app, 0.3)

    def boxes() -> tuple[list, list[float]]:
        texts = [wave.bbox(item) for item in wave.find_withtag("overlay")
                 if wave.type(item) == "text"]
        lines = [wave.coords(item)[0] for item in wave.find_withtag("overlay")
                 if wave.type(item) == "line"]
        return texts, lines

    def overlap(a, b) -> bool:
        return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]

    for start, end in ((0.70, 0.76), (0.0, 0.05), (1.55, 1.6), (1.45, 1.6), (0.0, 1.6),
                       (0.3, 0.42), (0.02, 0.09), (1.2, 1.3)):
        wave.set_selection(start, end)
        app.update()
        texts, lines = boxes()
        assert len(texts) == 3 and len(lines) == 2, (start, end)
        for i, a in enumerate(texts):
            assert a[0] >= -1 and a[2] <= wave.winfo_width() + 1, (start, end, a)  # dans le dessin
            for b in texts[i + 1:]:
                assert not overlap(a, b), (start, end, a, b)
        kept = texts[2]  # « Gardé : … » : aucune poignée ne le traverse
        assert not any(kept[0] < x < kept[2] for x in lines), (start, end, kept, lines)
    wave.destroy()


def test_card_keeps_its_actions_when_the_title_is_long(app):
    page = app.pages["home"]
    app.show_page("home")
    box = tk.ttk.Frame(page.body, width=theme.px(306), height=theme.px(200))
    box.pack(anchor="w")
    box.pack_propagate(False)
    card = widgets.Card(box, "Enregistrements du son du jeu", status="warn")
    card.pack(fill="x")
    first = tk.ttk.Button(card.actions, text="📁 Dossier", style="Small.TButton")
    first.pack(side="left")
    second = tk.ttk.Button(card.actions, text="🔄 Actualiser", style="Small.TButton")
    second.pack(side="left")
    tk.ttk.Label(card.body, text="contenu").pack(anchor="w")
    pump(app, 0.3)
    def whole_buttons() -> None:  # les boutons restent entiers et dans la carte
        for button in (first, second):
            assert button.winfo_width() >= button.winfo_reqwidth()
            assert button.winfo_rootx() + button.winfo_width() <= card.winfo_rootx() + card.winfo_width()

    def measure(text: str) -> int:
        return int(app.tk.call("font", "measure", theme.font("subtitle"), text))

    whole_buttons()
    title = card.title_label
    # pas la place pour le titre ET les boutons : les boutons passent sous le titre
    assert card.actions.winfo_rooty() >= title.winfo_rooty() + title.winfo_height()
    assert title.winfo_width() >= measure("Enregistrements")  # aucun mot coupé en morceaux
    line = int(app.tk.call("font", "metrics", theme.font("subtitle"), "-linespace"))
    assert title.winfo_height() >= 2 * line  # le titre trop long passe à la ligne
    card.set_title("Tes sons")
    pump(app, 0.2)
    wait_for(app, lambda: title.winfo_height() < 2 * line, 3)  # machine lente : laisser se placer
    whole_buttons()
    assert title.winfo_height() < 2 * line
    box.configure(width=theme.px(520))  # avec de la place : titre et boutons sur la même ligne
    pump(app, 0.3)
    whole_buttons()
    assert card.actions.winfo_rooty() < title.winfo_rooty() + title.winfo_height()
    assert card.actions.winfo_rootx() > title.winfo_rootx()
    right = card.actions.winfo_rootx() + card.actions.winfo_width()
    assert right == card.body.winfo_rootx() + card.body.winfo_width()  # calés à droite
    card.set_status(None)
    pump(app, 0.1)
    assert not card._dot.winfo_ismapped()
    box.destroy()


def test_messages_stay_in_plain_french(tmp_path, monkeypatch):
    real = pages_pkg._import

    class Boom(Page):
        key = "voice"
        title = "Ma voix"

        def build(self) -> None:
            raise KeyError("radio_amount")

    monkeypatch.setattr(pages_pkg, "_import", lambda key: Boom if key == "voice" else real(key))
    application = make_app(tmp_path)
    try:
        # une page qui ne s'ouvre pas : pas de nom d'erreur brut, mais un bouton pour se faire aider
        page = application.pages["voice"]
        assert isinstance(page, ErrorPage)
        texts: list[str] = []
        buttons: list[str] = []

        def walk(widget) -> None:
            for child in widget.winfo_children():
                try:
                    (buttons if isinstance(child, tk.ttk.Button) else texts).append(
                        str(child.cget("text")))
                except tk.TclError:
                    pass
                walk(child)

        walk(page)
        assert "Copier le journal" in buttons
        assert not any("KeyError" in text or "radio_amount" in text for text in texts)
        assert any("KeyError" in line for line in application.errors)  # gardé pour le journal
        # l'explication de l'état ne colle pas deux points à la suite
        monkeypatch.setattr(application.engine.audio, "error",
                            "Aucun appareil pour t'entendre (sinon écho).", raising=False)
        detail = application.status()[2]
        assert ".." not in detail and "(sinon écho). Regarde" in detail
        settle(application)
    finally:
        application.close()


def test_shots_tool_reads_a_window_size():
    shots = load_shots_module()
    assert shots.parse_size("940x640") == (940, 640)
    assert shots.parse_size("1400×900") == (1400, 900)
    for bad in ("grand", "100x100", "940"):
        with pytest.raises(Exception):
            shots.parse_size(bad)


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


def test_close_lets_go_of_the_push_to_talk_key_for_good(tmp_path, monkeypatch):
    """Un son lancé juste avant la fermeture a pu appuyer la touche après l'arrêt du moteur :
    la fermeture la relâche en tout dernier (arrêt définitif si PushToTalk sait le faire)."""
    order: list = []
    application = make_app(tmp_path)
    settle(application)
    ptt = application.engine.ptt
    real_stop = application.engine.stop
    stopped = threading.Event()  # (pas une attente fixe : sous Windows, la fermeture peut
    # mettre plus de 0,3 s à arriver à l'arrêt du moteur quand la machine est chargée)
    monkeypatch.setattr(application.engine, "stop",
                        lambda: real_stop() or order.append("moteur") or stopped.set())
    if hasattr(ptt, "shutdown"):
        monkeypatch.setattr(ptt, "shutdown", lambda: order.append("touche"))
    else:
        monkeypatch.setattr(ptt, "release", lambda: order.append("touche"))
    application.run_bg(lambda: stopped.wait(2.5) and (time.sleep(0.05) or order.append("son lancé")))
    application.close()
    assert "moteur" in order and order[-2:] == ["son lancé", "touche"]
    assert order.index("moteur") < order.index("son lancé")


def test_push_to_talk_left_down_by_a_crash_is_released_at_start(tmp_path, monkeypatch):
    """L'appli d'avant s'est arrêtée net pendant un son : son fichier témoin est encore là. La
    touche notée est relâchée au démarrage (vrai PushToTalk.release_leftover), et c'est dit."""
    from wt_soundboard import inputs as inputs_mod

    released: list = []
    monkeypatch.setattr(inputs_mod.PushToTalk, "_release",
                        lambda self, key: released.append(key), raising=False)
    monkeypatch.setattr(inputs_mod.PushToTalk, "_key_from_note",
                        lambda self, note: "touche " + str(note.get("name")), raising=False)
    marker = tmp_path / inputs_mod.MARKER_NAME
    marker.write_text(json.dumps({"name": "v", "mouse": None, "vk": 86, "scan": 47}), "utf-8")
    application = make_app(tmp_path)
    try:
        assert released == ["touche v"] and not marker.exists()
        said = app_mod.PTT_LEFT_DOWN_TEXT.format(key=widgets.key_label("v"))
        assert said in [text for _, text in application.activity]
        # la touche pour parler sait maintenant où noter qu'elle est tenue
        assert getattr(application.engine.ptt, "_marker", None) == marker
        settle(application)
    finally:
        application.close()
    # lancement suivant, rien de resté appuyé : rien à dire
    released.clear()
    application = make_app(tmp_path)
    try:
        assert released == []
        assert not [t for _, t in application.activity if "restée appuyée" in t]
        settle(application)
    finally:
        application.close()


class _Listener:
    """Faux écouteur pynput : vivant ou mort à la demande."""

    def __init__(self, alive=True):
        self.alive = alive

    def is_alive(self):
        return self.alive

    def stop(self):
        self.alive = False


def test_dead_keyboard_and_mouse_listening_is_restarted(app, monkeypatch):
    """L'écoute meurt toute seule : relancée par le vrai InputManager.revive, et c'est dit."""
    started: list = []

    def start():
        started.append("start")
        app.inputs._kb, app.inputs._ms = _Listener(), _Listener()

    monkeypatch.setattr(app.inputs, "start", start)
    app.inputs._kb, app.inputs._ms = _Listener(alive=False), _Listener()
    app.inputs_active = True
    try:
        app._inputs_checked_at = 0.0
        pump(app, 0.3)
        assert started == ["start"] and app.inputs.alive()
        assert app_mod.LISTEN_AGAIN_TEXT in [text for _, text in app.activity]
        app._inputs_checked_at = 0.0
        pump(app, 0.3)
        assert started == ["start"]  # elle tourne : rien à faire
    finally:
        app.inputs_active = False
        app.inputs._kb = app.inputs._ms = None


def test_live_threads_include_the_game_api_thread(tmp_path):
    """Le fil qui interroge le jeu (« wt-api ») compte parmi les fils à arrêter à la fermeture."""
    application = make_app(tmp_path)
    try:
        settle(application)
        assert "wt-api" in application.live_threads()
    finally:
        application.close()
    assert application.live_threads() == []


def test_no_keyboard_and_mouse_is_said_plainly(tmp_path, monkeypatch):
    class Deaf(app_mod.InputManager):
        def __init__(self):
            super().__init__()
            self.available = False

    monkeypatch.setattr(app_mod, "InputManager", Deaf)
    application = app_mod.App(tmp_path, network=False, listen=False, strict_threads=True)
    try:
        pump(application, 0.15)
        settle(application)
        assert app_mod.NO_INPUTS_TEXT in [text for _, text in application.activity]
        assert "tires" in app_mod.NO_INPUTS_TEXT and "retélécharge-la" in app_mod.NO_INPUTS_TEXT
    finally:
        application.close()


def test_window_cross_offers_to_reduce_when_the_fake_mic_is_in_use(tmp_path, monkeypatch):
    """La croix : fermer coupe la voix du joueur chez ses coéquipiers. Elle propose « Réduire » ;
    fermer la question ne fait rien ; « Quitter quand même » ferme vraiment."""
    application = make_app(tmp_path)
    try:
        settle(application)
        cross = lambda: application.tk.call(application.protocol("WM_DELETE_WINDOW"))  # noqa: E731
        fake_audio_ok(application, monkeypatch)
        texts: list = []

        def answer_with(result):
            def answer(dialog) -> None:
                texts.append(" ".join(str(w.cget("text")) for w in dialog.body.winfo_children()))
                dialog.close(result)
            return answer

        reduced: list = []
        monkeypatch.setattr(application, "iconify", lambda: reduced.append(1))  # (Xvfb : pas de
        auto_answer(answer_with("reduce"))  # gestionnaire de fenêtres pour la réduire vraiment)
        cross()
        pump(application, 0.2)
        assert not application.closing and reduced == [1]
        assert "n'entendent plus ta voix" in texts[0]
        auto_answer(answer_with(None))  # question fermée (Échap, croix) : rien
        cross()
        pump(application, 0.1)
        assert not application.closing and reduced == [1]
        # fermée depuis la barre des tâches alors qu'elle est réduite : la fenêtre revient
        # d'abord, sinon la question reste invisible (mesuré sous Windows)
        shown: list = []
        monkeypatch.setattr(application, "state", lambda *a: "iconic")
        monkeypatch.setattr(application, "deiconify", lambda: shown.append(1))
        cross()
        pump(application, 0.1)
        assert shown == [1] and len(texts) == 3 and not application.closing
        monkeypatch.undo()
        fake_audio_ok(application, monkeypatch)
        auto_answer(answer_with("quit"))
        cross()
        assert application.closing and application._closed
    finally:
        widgets.Dialog.auto = None
        application.close()


def test_window_cross_closes_at_once_without_a_fake_mic(tmp_path):
    application = make_app(tmp_path)
    settle(application)
    widgets.Dialog.auto = lambda dialog: pytest.fail("question posée")
    try:
        assert getattr(application.engine.audio, "cable", None) is None  # pas de carte son ici
        application.tk.call(application.protocol("WM_DELETE_WINDOW"))
        assert application._closed
    finally:
        widgets.Dialog.auto = None


def test_pc_shutdown_saves_settings_right_away(app):
    """Arrêt du PC : Windows termine le programme sans passer par close() ; ce qui attendait
    d'être enregistré (0,4 s de délai) l'est tout de suite."""
    app.var("cooldown", tk.DoubleVar).set(8.5)
    assert json.loads((app.base / "config.json").read_text("utf-8")).get("cooldown") != 8.5 \
        if (app.base / "config.json").exists() else True
    app.tk.call(app.protocol("WM_SAVE_YOURSELF"))
    assert json.loads((app.base / "config.json").read_text("utf-8"))["cooldown"] == 8.5
    assert not app.closing  # Windows peut encore annuler l'arrêt


def test_start_does_not_load_the_effects_library_for_nothing(tmp_path):
    """Sans effet radio coché, scipy (58 Mo, ~1 s de calcul) n'est pas chargé au démarrage."""
    def script(folder: Path, longest: float = 3.0) -> str:
        # (le dossier passe par repr : sous Windows, ses « \\ » y sont doublés). 3 s au moins ;
        # jusqu'à ``longest`` s si l'effet radio se prépare encore (scipy à froid, sous Windows)
        return ("import sys, time\n"
                f"sys.path.insert(0, {str(ROOT)!r})\n"
                "from wt_soundboard.ui import app as app_mod\n"
                f"a = app_mod.App({str(folder)!r}, network=False, listen=False)\n"
                "start = time.monotonic()\n"
                "while time.monotonic() - start < 3 or (a.fx_ok is None and "
                f"time.monotonic() - start < {longest}):\n"
                "    a.update(); time.sleep(0.02)\n"
                "print('scipy' in sys.modules, a.fx_ok)\n"
                "a.close()\n")

    done = subprocess.run([sys.executable, "-c", script(tmp_path / "a")], capture_output=True,
                          text=True, timeout=120)
    assert done.stdout.split()[-2:] == ["False", "None"], done.stdout + done.stderr[-2000:]
    (tmp_path / "b").mkdir()
    (tmp_path / "b" / "config.json").write_text('{"radio_enabled": true}', "utf-8")
    done = subprocess.run([sys.executable, "-c", script(tmp_path / "b", longest=30.0)],
                          capture_output=True, text=True, timeout=120)
    assert done.stdout.split()[-2:] == ["True", "True"], done.stdout + done.stderr[-2000:]


def test_run_py_keeps_the_maths_library_to_one_thread():
    script = (f"import sys, os; sys.path.insert(0, {str(ROOT)!r}); os.environ.pop("
              "'OPENBLAS_NUM_THREADS', None); import run; "
              "print(os.environ.get('OPENBLAS_NUM_THREADS'), 'numpy' in sys.modules)")
    done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True,
                          timeout=60, cwd=str(ROOT))
    assert done.stdout.split() == ["1", "False"], done.stderr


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
    assert "Interface prête" in text and app_mod.STARTED_TEXT in text and "Traceback" not in text
    assert (tmp_path / "config.json").exists()
    assert application.errors == [] and application.thread_violations == []


def test_gui_is_a_bridge_and_v1_is_gone():
    from wt_soundboard import gui

    assert gui.main is app_mod.main and gui.App is app_mod.App
    assert not (ROOT / "wt_soundboard" / "gui_v1.py").exists()  # tout est porté dans ui/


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


# ---------------------------------------------------------------- assemblage (intégration)
def test_status_says_when_the_fake_mic_is_not_a_fake_mic(app, monkeypatch):
    fake_audio_ok(app, monkeypatch)
    monkeypatch.setattr(app.engine.audio, "cable_name", "Casque (Logitech G Pro X)", raising=False)
    kind, text, detail = app.status()
    assert (kind, text) == ("warn", "Le faux micro n'est pas le bon")
    assert "Casque (Logitech G Pro X)" in detail and "onglet « Audio »" in detail
    # nom coupé à 31 caractères par Windows : le nom entier est montré (liste déjà lue)
    cut = "Casque (Logitech G Pro X Wirele"
    monkeypatch.setattr(app.engine.audio, "cable_name", cut, raising=False)
    monkeypatch.setattr(app.engine.audio, "devices",
                        [{"name": cut}, {"name": cut + "ss Gaming Headset)"}], raising=False)
    assert "« Casque (Logitech G Pro X Wireless Gaming Headset) »" in app.status()[2]
    for name in ("CABLE Input (VB-Audio Virtual Cable)", "Voicemeeter Input", ""):
        monkeypatch.setattr(app.engine.audio, "cable_name", name, raising=False)
        assert app.status()[1] != "Le faux micro n'est pas le bon", name


def test_restart_audio_runs_once_and_tells_the_truth(app, monkeypatch):
    import threading as _threading

    from wt_soundboard import audio as audio_mod

    gate = _threading.Event()
    calls: list[int] = []

    def slow_restart() -> None:
        calls.append(1)
        gate.wait(5)

    seen: list[str] = []
    monkeypatch.setattr(app.engine, "restart_audio", slow_restart)
    monkeypatch.setattr(app, "_emit", lambda kind, payload=None: seen.append(kind))
    for _ in range(3):  # trois clics rapides (bandeau, Accueil, Réglages…)
        app.restart_audio()
    pump(app, 0.2)
    assert app.audio_restarting and len(calls) == 1
    gate.set()
    assert wait_for(app, lambda: not app.audio_restarting)
    assert calls == [1] and seen.count("audio") == 1
    texts = [t.text for t in app.toasts.toasts]
    # pas de carte son ici : le faux micro manque, on ne dit pas « Le son est relancé. »
    assert app_mod.RESTARTED_TEXT not in texts
    assert any(t == app_mod.CABLE_STILL_MISSING or "ne redémarre pas" in t for t in texts)
    app.toasts.clear()

    def broken() -> None:
        raise RuntimeError("panne")

    monkeypatch.setattr(app.engine, "restart_audio", broken)
    app.restart_audio()
    assert wait_for(app, lambda: not app.audio_restarting)
    assert seen.count("audio") == 2  # les pages sont prévenues même après une panne
    assert any("relancer le son" in t.text for t in app.toasts.toasts)
    app.toasts.clear()

    # le faux micro repart mais le casque manque encore : on ne dit pas « tout est relancé »
    fake_audio_ok(app, monkeypatch)
    monkeypatch.setattr(app.engine.audio, "part_problems", ["Ton casque ne s'ouvre pas."],
                        raising=False)
    monkeypatch.setattr(app.engine, "restart_audio", lambda: None)
    app.restart_audio()
    assert wait_for(app, lambda: not app.audio_restarting)
    texts = [t.text for t in app.toasts.toasts]
    assert app_mod.RESTARTED_TEXT not in texts
    assert any(t.startswith("Le son est relancé, mais") and "casque" in t for t in texts)
    app.toasts.clear()
    monkeypatch.setattr(app.engine.audio, "part_problems", [], raising=False)
    # relancé, le casque manque toujours ET aucun micro : les deux sont dits
    monkeypatch.setattr(app.engine.audio, "part_problems", [audio_mod.MONITOR_MISSING_TEXT],
                        raising=False)
    monkeypatch.setattr(app.engine.audio, "mic", None, raising=False)
    app.restart_audio()
    assert wait_for(app, lambda: not app.audio_restarting)
    texts = [t.text for t in app.toasts.toasts]
    assert texts == ["Le son est relancé, mais : " + app_mod.NO_MIC_TEXT + " "
                     + audio_mod.MONITOR_MISSING_TEXT]
    app.toasts.clear()
    monkeypatch.setattr(app.engine.audio, "part_problems", [], raising=False)
    # le son ne repart pas : la phrase finit par un point (le texte du son n'en a pas)
    monkeypatch.setattr(app.engine, "restart_audio", lambda: None)
    monkeypatch.setattr(app.engine.audio, "error", audio_mod.CABLE_BLOCKED_TEXT, raising=False)
    app.restart_audio()
    assert wait_for(app, lambda: not app.audio_restarting)
    assert [t.text for t in app.toasts.toasts] == [
        f"Le son ne redémarre pas : {audio_mod.CABLE_BLOCKED_TEXT}."]
    app.toasts.clear()


def test_automatic_sound_restart_is_said_simply(app, monkeypatch):
    """Relance du son par le moteur : un message court sans bouton, puis « reparti tout seul »
    une seule fois ; s'il abandonne, le message avec le bouton, et le bouton du bandeau reste."""
    post = app.engine.post
    fake_audio_ok(app, monkeypatch)
    app.toasts.clear()
    post("audio_recovery", {"state": "trying", "text": engine_mod.AUTO_TRYING})
    post("audio_problem", ["cable"])
    assert wait_for(app, lambda: app.audio_problem == ["cable"])
    assert app.audio_recovering
    assert [t.text for t in app.toasts.toasts] == [app_mod.AUTO_RESTART_TEXT]
    assert not any("Relancer" in str(w.cget("text")) for t in app.toasts.toasts
                   for w in t.winfo_children()
                   if isinstance(w, tk.ttk.Button))  # rien à cliquer : ça repart tout seul
    assert app.status()[:2] == ("warn", app_mod.AUTO_RESTART_TITLE)
    # entre deux essais, le faux micro peut manquer un instant : pas de « Faux micro introuvable »
    monkeypatch.setattr(app.engine.audio, "cable", None, raising=False)
    assert app.status()[1] == app_mod.AUTO_RESTART_TITLE
    fake_audio_ok(app, monkeypatch)
    post("audio_problem", [])  # (envoyé par la relance elle-même)
    post("log", engine_mod.AUTO_BACK)
    post("audio_recovery", {"state": "back", "text": engine_mod.AUTO_BACK})
    assert wait_for(app, lambda: not app.audio_recovering and app.audio_problem == [])
    pump(app, 0.2)
    # « reparti » une seule fois, et « je le relance… » n'est plus affiché (ce n'est plus vrai)
    assert [t.text for t in app.toasts.toasts] == [app_mod.AUDIO_BACK_TEXT]
    assert engine_mod.AUTO_BACK == app_mod.AUDIO_BACK_TEXT
    assert not app._restart_button.winfo_manager()
    app.toasts.clear()
    # l'appareil ne revient pas : le moteur abandonne, il faut cliquer
    post("audio_recovery", {"state": "trying", "text": engine_mod.AUTO_TRYING})
    post("audio_problem", ["cable"])
    post("audio_problem", [])
    post("audio_recovery", {"state": "failed", "text": engine_mod.AUTO_FAILED_CABLE})
    assert wait_for(app, lambda: app.audio_gave_up)
    pump(app, 0.2)
    assert app._restart_button.winfo_manager()  # le bouton reste, même sans flux arrêté
    failed = [t for t in app.toasts.toasts if t.text == engine_mod.AUTO_FAILED_CABLE]
    assert len(failed) == 1 and any("Relancer le son" in str(w.cget("text"))
                                    for w in failed[0].winfo_children()
                                    if isinstance(w, tk.ttk.Button))
    assert app_mod.AUDIO_BACK_TEXT not in [t.text for t in app.toasts.toasts]
    # le joueur clique : c'est lui qui a la main
    monkeypatch.setattr(app.engine, "restart_audio", lambda: None)
    app.restart_audio()
    assert wait_for(app, lambda: not app.audio_restarting)
    pump(app, 0.2)
    assert not app.audio_gave_up and not app._restart_button.winfo_manager()
    app.toasts.clear()


def test_old_click_to_restart_message_goes_away_when_the_sound_is_back(app, monkeypatch):
    """« Le son ne repart pas tout seul… clique » reste affiché tant qu'on ne le ferme pas : il
    doit partir quand le son revient (appareil rebranché, clic sur le bouton du bandeau), et
    ne pas s'empiler d'une panne à l'autre."""
    post = app.engine.post
    fake_audio_ok(app, monkeypatch)
    app.toasts.clear()

    def give_up():
        post("audio_recovery", {"state": "trying", "text": engine_mod.AUTO_TRYING})
        post("audio_problem", ["cable"])
        post("audio_problem", [])
        post("audio_recovery", {"state": "failed", "text": engine_mod.AUTO_FAILED_CABLE})
        assert wait_for(app, lambda: app.audio_gave_up)
        pump(app, 0.2)

    give_up()
    assert [t.text for t in app.toasts.toasts] == [engine_mod.AUTO_FAILED_CABLE]
    give_up()  # dix minutes plus tard, nouvelle panne, nouvel abandon : un seul message
    assert [t.text for t in app.toasts.toasts] == [engine_mod.AUTO_FAILED_CABLE]
    # VB-Cable rebranché : le moteur l'a pris tout seul
    post("audio_recovery", {"state": "back", "text": engine_mod.AUTO_BACK})
    assert wait_for(app, lambda: not app.audio_gave_up)
    pump(app, 0.2)
    assert [t.text for t in app.toasts.toasts] == [app_mod.AUDIO_BACK_TEXT]
    app.toasts.clear()
    # même chose pour l'ancien message (relance automatique coupée), puis clic du bandeau
    post("audio_problem", ["monitor"])
    assert wait_for(app, lambda: app_mod.AUDIO_STOPPED_TEXT in [t.text for t in app.toasts.toasts])
    give_up()
    monkeypatch.setattr(app.engine, "restart_audio", lambda: None)
    app._restart_button.invoke()
    assert wait_for(app, lambda: not app.audio_restarting)
    pump(app, 0.2)
    texts = [t.text for t in app.toasts.toasts]
    assert engine_mod.AUTO_FAILED_CABLE not in texts and app_mod.AUDIO_STOPPED_TEXT not in texts
    assert texts == [app_mod.RESTARTED_TEXT]
    app.toasts.clear()


def test_live_error_message_is_shown_as_is():
    from wt_soundboard.audio import LiveError

    assert app_mod.App.error_text(LiveError("Je ne trouve pas ton micro.")) == (
        "Je ne trouve pas ton micro.")


def test_ask_text_gives_back_its_variable_in_the_main_thread(app):
    seen: dict = {}

    def answer(dlg) -> None:
        seen["dlg"] = dlg
        dlg.var.set("Nom")
        dlg.accept()

    widgets.Dialog.auto = answer
    assert widgets.ask_text(app, "Renommer", "Nom :") == "Nom"
    assert seen["dlg"].var is None and seen["dlg"].accept is None


def test_closing_is_public(app):
    assert app.closing is False


def test_closed_app_is_released_from_memory(tmp_path):
    import gc
    import weakref

    application = make_app(tmp_path)
    settle(application)
    application.close()
    ref = weakref.ref(application)
    del application
    gc.collect()
    assert ref() is None  # traces, minuteries et rappels ne retiennent plus l'appli


def test_recorder_images_are_released_in_the_main_thread(app):
    import gc

    for _ in range(8):
        dlg = app.open_recorder(event="reload")
        pump(app, 0.03)
        dlg.close(None)
        pump(app, 0.01)
    worker = threading.Thread(target=gc.collect, name="essai-ramasse-miettes")
    worker.start()
    worker.join(10)
    assert app.thread_releases == []


# ---------------------------------------------------------------- avant la fenêtre (Windows)
def test_exe_started_inside_the_zip_is_detected(tmp_path):
    temp = tmp_path / "Temp"
    inside = temp / "Temp1_WTSoundboard.zip" / "WTSoundboard"
    inside.mkdir(parents=True)
    mine = tmp_path / "Documents" / "WTSoundboard"
    mine.mkdir(parents=True)
    assert app_mod.launched_from_temp(inside, frozen=True, windows=True, temp=str(temp))
    assert app_mod.launched_from_temp(temp, frozen=True, windows=True, temp=str(temp))
    assert not app_mod.launched_from_temp(mine, frozen=True, windows=True, temp=str(temp))
    assert not app_mod.launched_from_temp(tmp_path / "Temperature", frozen=True, windows=True,
                                          temp=str(temp))  # même début de nom : pas dedans
    # depuis le code source, ou hors de Windows : rien n'est refusé
    assert not app_mod.launched_from_temp(inside, frozen=False, windows=True, temp=str(temp))
    assert not app_mod.launched_from_temp(inside, frozen=True, windows=False, temp=str(temp))


class _FakeApp:
    """Remplace App dans les essais de main() : retient comment elle a été créée."""

    made: list = []

    def __init__(self, base=None, **kwargs):
        self.base, self.kwargs, self._closed = base, kwargs, False
        self.later: list = []
        self.cfg: dict = {}
        _FakeApp.made.append(self)

    def schedule_save(self) -> None:
        pass

    def after(self, ms, fn):
        self.later.append((ms, fn))

    def ask_first_run(self) -> None:
        pass

    def offer_old_exe_removal(self) -> None:
        pass

    def mainloop(self, n: int = 0) -> None:
        pass

    def close(self) -> None:
        self._closed = True


def test_main_inside_the_zip_starts_and_says_it(tmp_path, monkeypatch):
    """Exe lancé depuis le dossier temporaire : les données sont dans le profil, donc à l'abri.
    L'appli démarre (ne bloque plus le joueur) et le dit ; c'est le dossier du PROGRAMME qui compte."""
    from wt_soundboard import config as config_mod

    data = tmp_path / "donnees"
    monkeypatch.delenv("WT_SOUNDBOARD_DIR", raising=False)
    monkeypatch.setattr(config_mod, "app_dir", lambda: data)
    looked: list = []
    monkeypatch.setattr(app_mod, "exe_dir", lambda: tmp_path / "Temp" / "WTSoundboard")
    monkeypatch.setattr(app_mod, "launched_from_temp",
                        lambda folder: looked.append(folder) or True)
    monkeypatch.setattr(config_mod, "find_old_install", lambda **k: None)
    told: list = []
    monkeypatch.setattr(app_mod, "_tell_before_start", lambda text, kind="info": told.append(text))
    _FakeApp.made = []
    monkeypatch.setattr(app_mod, "App", _FakeApp)
    app_mod.main()
    assert looked == [tmp_path / "Temp" / "WTSoundboard"]  # le programme, pas les données
    assert told == []  # aucune boîte bloquante
    made = _FakeApp.made[0]
    assert made.kwargs["notes"] == [app_mod.ZIP_TEXT] and made._closed
    assert "Bureau" in app_mod.ZIP_TEXT and "à l'abri" in app_mod.ZIP_TEXT


def test_zip_note_is_shown_in_the_window(tmp_path):
    application = app_mod.App(tmp_path, network=False, listen=False, strict_threads=True,
                              notes=[app_mod.ZIP_TEXT])
    try:
        pump(application, 0.15)
        settle(application)
        kept = [t for t in application.toasts.toasts if t.text == app_mod.ZIP_TEXT]
        assert kept and kept[0].kind == "warn"
        assert app_mod.ZIP_TEXT in [text for _, text in application.activity]
    finally:
        application.close()


class FakeKernel32:
    """Faux Windows pour le mutex : se souvient des noms déjà pris.

    ``other_account`` : noms pris par un autre compte de la session (accès refusé)."""

    def __init__(self):
        self.names: set = set()
        self.other_account: set = set()
        self.closed: list = []
        self.last = 0
        self.count = 100

    def CreateMutexW(self, _attrs, _owner, name):  # noqa: N802 (nom de Windows)
        if name in self.other_account:
            self.last = 5
            return 0
        self.last = 183 if name in self.names else 0
        self.names.add(name)
        self.count += 1
        return self.count

    def CloseHandle(self, handle):  # noqa: N802
        self.closed.append(handle)


def test_main_gives_the_lock_back_when_it_ends(tmp_path, monkeypatch):
    """Fin de l'appli : le verrou « une seule appli » est rendu tout de suite (la nouvelle
    version relancée par la mise à jour, ou un second main() dans le même programme, le
    retrouve libre)."""
    monkeypatch.setenv("WT_SOUNDBOARD_DIR", str(tmp_path))
    k = FakeKernel32()
    monkeypatch.setattr(app_mod, "single_instance",
                        lambda base, **kw: (True, [k.CreateMutexW(None, False, "verrou")]))
    real_release = app_mod.release_instance
    monkeypatch.setattr(app_mod, "release_instance",
                        lambda handles: real_release(handles, kernel32=k))
    _FakeApp.made = []
    monkeypatch.setattr(app_mod, "App", _FakeApp)
    app_mod.main()
    assert len(_FakeApp.made) == 1 and k.closed == [101]
    app_mod.release_instance(None)  # rien à rendre : sans effet


def test_single_instance_per_folder(tmp_path):
    k = FakeKernel32()
    one, two = tmp_path / "a", tmp_path / "b"
    first = app_mod.single_instance(one, kernel32=k, last_error=lambda: k.last)
    assert first[0] is True and first[1]
    again = app_mod.single_instance(one, kernel32=k, last_error=lambda: k.last)
    assert again == (False, None) and k.closed  # double-clic de trop : refusé
    other = app_mod.single_instance(two, kernel32=k, last_error=lambda: k.last)
    assert other[0] is True  # autre dossier (auto-test) : pas gêné
    assert all(name.startswith("Local\\WTSoundboard-") for name in k.names)
    # hors de Windows : rien à vérifier, l'appli démarre
    if not sys.platform.startswith("win"):
        assert app_mod.single_instance(one) == (True, None)


def test_single_instance_has_one_fixed_name_for_the_player(tmp_path):
    """L'exe du joueur : un seul verrou quel que soit le dossier (nouvel exe posé ailleurs,
    appli lancée avec le compte d'un parent…), et les anciennes versions sont vues."""
    k = FakeKernel32()
    one, two = tmp_path / "a", tmp_path / "b"
    first = app_mod.single_instance(one, kernel32=k, last_error=lambda: k.last, per_folder=False)
    assert first[0] is True and len(first[1]) == 2
    assert app_mod.LOCK_NAME in k.names and app_mod.folder_lock_name(one) in k.names
    # autre dossier des données : refusé quand même
    assert app_mod.single_instance(two, kernel32=k, last_error=lambda: k.last,
                                   per_folder=False) == (False, None)
    # verrou pris par un autre compte de la même session : accès refusé = déjà ouverte
    k2 = FakeKernel32()
    k2.other_account.add(app_mod.LOCK_NAME)
    assert app_mod.single_instance(one, kernel32=k2, last_error=lambda: k2.last,
                                   per_folder=False) == (False, None)
    # une 2.0.1 ouverte sur le même dossier (verrou par dossier seulement) : vue
    k3 = FakeKernel32()
    app_mod.single_instance(one, kernel32=k3, last_error=lambda: k3.last)  # comme la 2.0.1
    assert app_mod.single_instance(one, kernel32=k3, last_error=lambda: k3.last,
                                   per_folder=False) == (False, None)
    # une 2.0.0 ouverte dans son ancien dossier (posé ailleurs) : vue aussi
    k4 = FakeKernel32()
    old = tmp_path / "Telechargements" / "WTSoundboard"
    app_mod.single_instance(old, kernel32=k4, last_error=lambda: k4.last)  # comme la 2.0.0
    assert app_mod.single_instance(one, kernel32=k4, last_error=lambda: k4.last,
                                   per_folder=False, others=(old,)) == (False, None)
    assert k4.closed  # rien n'est gardé ouvert pour rien
    # personne d'autre : on démarre, et les essais (verrou par dossier) ne sont pas gênés
    k5 = FakeKernel32()
    assert app_mod.single_instance(one, kernel32=k5, last_error=lambda: k5.last,
                                   per_folder=False, others=(old,))[0] is True
    assert app_mod.single_instance(two, kernel32=k5, last_error=lambda: k5.last)[0] is True


def _second_launch(tmp_path, monkeypatch, *, shown=None, frees_after=None, newer=False):
    """main() alors qu'une appli tient déjà le verrou ; rend (messages, applis créées)."""
    monkeypatch.setenv("WT_SOUNDBOARD_DIR", str(tmp_path))
    calls = {"n": 0}

    def fake_lock(base, **kwargs):
        calls["n"] += 1
        free = frees_after is not None and calls["n"] > frees_after
        return (True, None) if free else (False, None)

    monkeypatch.setattr(app_mod, "single_instance", fake_lock)
    monkeypatch.setattr(app_mod, "show_existing_window", lambda: shown)
    monkeypatch.setattr(app_mod, "is_new_download", lambda: newer)
    monkeypatch.setattr(app_mod, "LOCK_WAIT", 0.6)
    monkeypatch.setattr(app_mod, "LOCK_RETRY", 0.05)
    told: list = []
    monkeypatch.setattr(app_mod, "_tell_before_start", lambda text, kind="info": told.append(text))
    _FakeApp.made = []
    monkeypatch.setattr(app_mod, "App", _FakeApp)
    hook_before = sys.excepthook
    code = None
    try:
        app_mod.main()
    except SystemExit as exc:
        code = exc.code
    assert sys.excepthook is hook_before
    return code, told, _FakeApp.made, calls["n"]


def test_main_second_launch_says_already_open(tmp_path, monkeypatch):
    code, told, made, tries = _second_launch(tmp_path, monkeypatch)
    assert code == 0 and told == [app_mod.ALREADY_OPEN_TEXT] and made == []
    assert tries > 3  # on a laissé à l'autre le temps de se fermer avant d'abandonner


def test_main_second_launch_brings_the_window_back(tmp_path, monkeypatch):
    """Double-clic de trop : la fenêtre déjà ouverte revient devant, sans message à fermer."""
    code, told, made, tries = _second_launch(tmp_path, monkeypatch, shown=True)
    assert code == 0 and told == [] and made == [] and tries == 1


def test_main_window_seen_but_not_brought_back_says_it_at_once(tmp_path, monkeypatch):
    """Fenêtre trouvée mais Windows refuse de la mettre devant (elle clignote) : l'autre appli
    ne se ferme pas, inutile de faire attendre le joueur 8 s avant le message."""
    code, told, made, tries = _second_launch(tmp_path, monkeypatch, shown=False)
    assert code == 0 and told == [app_mod.ALREADY_OPEN_TEXT] and made == [] and tries == 1


def test_main_waits_for_an_app_that_is_closing(tmp_path, monkeypatch):
    """L'ancienne appli se ferme (fenêtre déjà cachée) : la nouvelle attend son verrou et démarre."""
    code, told, made, _tries = _second_launch(tmp_path, monkeypatch, frees_after=3)
    assert code is None and told == [] and len(made) == 1


def test_main_after_an_update_waits_for_the_old_version_to_close(tmp_path, monkeypatch):
    """Relancée par le script de mise à jour : l'ancienne version a encore sa fenêtre (elle se
    ferme) ; la nouvelle attend son verrou au lieu de s'arrêter en la remettant devant."""
    monkeypatch.setattr(sys, "argv", ["WTSoundboard.exe", updater.AFTER_UPDATE_ARG])
    code, told, made, tries = _second_launch(tmp_path, monkeypatch, shown=True, frees_after=3)
    assert code is None and told == [] and len(made) == 1 and tries == 4
    # sans l'argument : la fenêtre déjà ouverte revient devant, comme avant
    monkeypatch.setattr(sys, "argv", ["WTSoundboard.exe"])
    code, told, made, tries = _second_launch(tmp_path, monkeypatch, shown=True, frees_after=3)
    assert code == 0 and made == [] and tries == 1


def test_main_new_download_says_to_close_the_old_version(tmp_path, monkeypatch):
    assert app_mod.is_new_download("C:/x/WTSoundboard-nouveau.exe", frozen=True)
    assert not app_mod.is_new_download("C:/x/WTSoundboard.exe", frozen=True)
    assert not app_mod.is_new_download("C:/x/WTSoundboard-nouveau.exe", frozen=False)
    code, told, made, _tries = _second_launch(tmp_path, monkeypatch, shown=True, newer=True)
    assert code == 0 and told == [app_mod.OLD_STILL_OPEN_TEXT] and made == []


def test_show_existing_window_is_harmless_without_windows():
    if not sys.platform.startswith("win"):
        assert app_mod.show_existing_window() is None


def test_main_offers_to_take_back_the_old_install(tmp_path, monkeypatch):
    """Joueur venu de la 2.0.0 qui pose la nouvelle version ailleurs : on lui propose de reprendre
    ses sons et réglages (copiés), une seule fois."""
    from wt_soundboard import config as config_mod

    data = tmp_path / "LocalAppData" / "WT Soundboard"
    old = tmp_path / "Bureau" / "WTSoundboard"
    (old / "sounds" / "germany" / "reload").mkdir(parents=True)
    (old / "sounds" / "germany" / "reload" / "ma_voix.wav").write_bytes(b"RIFF")
    (old / "config.json").write_text('{"cooldown": 7.0, "manual_nation": "germany"}', "utf-8")
    (old / "WTSoundboard.exe").write_bytes(b"MZ")
    monkeypatch.delenv("WT_SOUNDBOARD_DIR", raising=False)
    monkeypatch.setattr(config_mod, "app_dir", lambda: data)
    monkeypatch.setattr(app_mod, "launched_from_temp", lambda folder: False)
    monkeypatch.setattr(config_mod, "find_old_install",
                        lambda data=None, **k: old if not (data / "config.json").exists() else None)
    asked: list = []
    monkeypatch.setattr(app_mod, "_ask_before_start", lambda text: asked.append(text) or True)
    monkeypatch.setattr(app_mod, "_tell_before_start", lambda text, kind="info": pytest.fail(text))
    _FakeApp.made = []
    monkeypatch.setattr(app_mod, "App", _FakeApp)
    app_mod.main()
    assert len(asked) == 1 and str(old) in asked[0] and "rien n'est effacé" in asked[0]
    assert (data / "sounds" / "germany" / "reload" / "ma_voix.wav").read_bytes() == b"RIFF"
    assert json.loads((data / "config.json").read_text("utf-8"))["cooldown"] == 7.0
    assert (old / "sounds" / "germany" / "reload" / "ma_voix.wav").exists()  # copié, pas déplacé
    assert _FakeApp.made[-1].cfg["old_install_dir"] == str(old)  # retenue pour son verrou
    app_mod.main()  # config.json est là maintenant : plus de question
    assert len(asked) == 1


def test_old_install_found_once_keeps_its_old_exe_from_opening_too(tmp_path, monkeypatch):
    """Les fois suivantes, l'appli tient aussi le verrou de l'ancien dossier : l'ancien exe
    (raccourci du Bureau…) ne s'ouvre pas en même temps qu'elle."""
    from wt_soundboard import config as config_mod

    data, old = tmp_path / "donnees", tmp_path / "Bureau" / "WTSoundboard"
    old.mkdir(parents=True)
    data.mkdir()
    (data / "config.json").write_text(json.dumps({"old_install_dir": str(old)}), "utf-8")
    monkeypatch.delenv("WT_SOUNDBOARD_DIR", raising=False)
    monkeypatch.setattr(config_mod, "app_dir", lambda: data)
    monkeypatch.setattr(app_mod, "launched_from_temp", lambda folder: False)
    monkeypatch.setattr(config_mod, "find_old_install", lambda **k: pytest.fail("cherché"))
    seen: list = []
    real_lock = app_mod.single_instance
    monkeypatch.setattr(app_mod, "single_instance",
                        lambda base, **k: seen.append(k) or (True, None))
    _FakeApp.made = []
    monkeypatch.setattr(app_mod, "App", _FakeApp)
    app_mod.main()
    assert seen == [{"per_folder": False, "others": (old,)}]
    assert config_mod.remembered_old_install(data) == old
    shutil.rmtree(old)  # ancien dossier effacé : plus rien à tenir
    assert config_mod.remembered_old_install(data) is None
    # la 2.0.0 lancée après la nouvelle voit qu'une appli est ouverte
    k = FakeKernel32()
    assert real_lock(data, kernel32=k, last_error=lambda: k.last, per_folder=False,
                     others=(old,))[0] is True
    assert real_lock(old, kernel32=k, last_error=lambda: k.last) == (False, None)


def test_main_old_install_refused_is_left_alone(tmp_path, monkeypatch):
    from wt_soundboard import config as config_mod

    data = tmp_path / "donnees"
    monkeypatch.delenv("WT_SOUNDBOARD_DIR", raising=False)
    monkeypatch.setattr(config_mod, "app_dir", lambda: data)
    monkeypatch.setattr(app_mod, "launched_from_temp", lambda folder: False)
    monkeypatch.setattr(config_mod, "find_old_install", lambda **k: tmp_path / "ancien")
    monkeypatch.setattr(app_mod, "_ask_before_start", lambda text: False)
    monkeypatch.setattr(config_mod, "copy_old_install", lambda *a: pytest.fail("copié"))
    _FakeApp.made = []
    monkeypatch.setattr(app_mod, "App", _FakeApp)
    app_mod.main()
    assert len(_FakeApp.made) == 1


def test_read_only_folder_is_said_at_start(tmp_path, monkeypatch):
    monkeypatch.setattr(app_mod, "folder_problem",
                        lambda base: app_mod.READ_ONLY_TEXT.format(folder=base))
    application = make_app(tmp_path)
    try:
        settle(application)
        kept = [t for t in application.toasts.toasts if "Je ne peux rien enregistrer" in t.text]
        assert kept and kept[0].kind == "error"
        assert "Documents" in kept[0].text
    finally:
        application.close()


def test_read_only_text_says_what_helps(tmp_path, monkeypatch):
    """Dossier protégé : « déplace l'exe » seulement quand les données sont à côté de lui."""
    import pathlib

    blocked = tmp_path / "bloque"

    def refuse(self, *a, **k):
        if blocked in self.parents or self == blocked:
            raise PermissionError("refusé")
        return real_write(self, *a, **k)

    real_write = pathlib.Path.write_bytes
    monkeypatch.setattr(pathlib.Path, "write_bytes", refuse)
    beside = app_mod.folder_problem(blocked, program=blocked)
    assert beside == app_mod.READ_ONLY_TEXT.format(folder=blocked) and "Déplace" in beside
    profile = app_mod.folder_problem(blocked, program=tmp_path / "Bureau")
    assert profile == app_mod.READ_ONLY_PROFILE_TEXT.format(folder=blocked)
    assert "Déplace" not in profile and "Redémarre le PC" in profile


def test_window_icon_comes_from_the_exe(monkeypatch, tmp_path):
    """Pas la plume de Tk : dans l'exe, l'icône rangée dans l'exe (toutes les fenêtres en
    héritent) ; depuis le code source, assets/icon.ico s'il existe."""
    calls: list = []

    class Root:
        def iconbitmap(self, default=None):
            calls.append(default)

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "WTSoundboard.exe"))
    app_mod.set_window_icon(Root())
    assert calls == [str(tmp_path / "WTSoundboard.exe")]
    monkeypatch.setattr(sys, "frozen", False)
    icon = ROOT / "assets" / "icon.ico"
    app_mod.set_window_icon(Root())
    assert calls[1:] == ([str(icon)] if icon.is_file() else [])
    monkeypatch.setattr(sys, "platform", "linux")
    app_mod.set_window_icon(Root())  # hors de Windows : rien
    assert len(calls) == (2 if icon.is_file() else 1)


def test_folder_problem_on_a_writable_folder(tmp_path):
    assert app_mod.folder_problem(tmp_path) == ""
    assert list(tmp_path.iterdir()) == []  # l'essai d'écriture ne laisse rien


def test_crash_log_keeps_a_trace_of_a_hard_crash(tmp_path):
    script = (
        "import sys, ctypes\n"
        f"sys.path.insert(0, {str(ROOT)!r})\n"
        "from pathlib import Path\n"
        "from wt_soundboard import logsetup\n"
        f"base = Path({str(tmp_path)!r})\n"
        "assert logsetup.enable_crash_log(base) is not None\n"
        "ctypes.string_at(0)\n")
    env = {k: v for k, v in os.environ.items() if k != "PYTHONFAULTHANDLER"}  # comme chez un joueur
    done = subprocess.run([sys.executable, "-c", script], capture_output=True, timeout=60, env=env)
    assert done.returncode != 0
    from wt_soundboard import logsetup

    text = logsetup.crash_tail(tmp_path)
    # « Fatal Python error » sous Linux, « Windows fatal exception » sous Windows
    assert ("Fatal Python error" in text or "fatal exception" in text) and "<string>" in text
    assert logsetup.crash_tail(tmp_path / "nulle-part") == ""


# ====================================================================== ancienne version (2e audit)
def _v2_install(folder: Path) -> Path:
    (folder / "sounds" / "germany" / "reload").mkdir(parents=True)
    (folder / "sounds" / "germany" / "reload" / "ma_voix.wav").write_bytes(b"RIFF" * 50)
    (folder / "config.json").write_text(json.dumps({
        "cooldown": 7.0, "ptt_key": "v", "theme": "light",
        "pads": [{"id": "k1", "label": "Klaxon", "file": "pads/k.wav"}]}), "utf-8")
    (folder / "WTSoundboard.exe").write_bytes(b"MZ")
    return folder


def _main_env(monkeypatch, data: Path, old: Path, asked: list, told: list, answer=True):
    from wt_soundboard import config as config_mod

    monkeypatch.delenv("WT_SOUNDBOARD_DIR", raising=False)
    monkeypatch.setattr(config_mod, "app_dir", lambda: data)
    monkeypatch.setattr(app_mod, "launched_from_temp", lambda folder: False)
    monkeypatch.setattr(config_mod, "find_old_install",
                        lambda data=None, **k: old if not (data / "config.json").exists() else None)
    monkeypatch.setattr(app_mod, "_ask_before_start", lambda text: asked.append(text) or answer)
    monkeypatch.setattr(app_mod, "_tell_before_start", lambda text, kind="info": told.append(text))
    _FakeApp.made = []
    monkeypatch.setattr(app_mod, "App", _FakeApp)


def test_main_asks_again_after_a_copy_that_failed(tmp_path, monkeypatch):
    """MIGRATION-1 : la copie rate (disque plein) : au lancement suivant, la reprise est
    reproposée, et elle garde ce que le joueur a changé entre-temps."""
    import shutil as shutil_mod

    from wt_soundboard import config as config_mod

    data = tmp_path / "LocalAppData" / "WT Soundboard"
    old = _v2_install(tmp_path / "Documents" / "WTSoundboard")
    asked: list = []
    told: list = []
    _main_env(monkeypatch, data, old, asked, told)
    real = shutil_mod.copyfile
    monkeypatch.setattr(shutil_mod, "copyfile",
                        lambda *a, **k: (_ for _ in ()).throw(OSError(28, "disque plein")))
    app_mod.main()
    assert len(asked) == 1 and told and "réessaierai" in told[0]
    raw = json.loads((data / "config.json").read_text("utf-8"))
    assert raw["old_install_dir"] == str(old) and raw["old_install_done"] is False
    # le joueur a utilisé l'appli entre-temps : il a choisi son faux micro
    cfg = config_mod.Config(data / "config.json")
    cfg["output_device"] = "CABLE Input"
    cfg.save()
    monkeypatch.setattr(shutil_mod, "copyfile", real)
    app_mod.main()
    assert len(asked) == 2 and "La dernière fois" in asked[1]
    got = config_mod.Config(data / "config.json")
    assert got["ptt_key"] == "v" and got["output_device"] == "CABLE Input"
    assert [p["label"] for p in got["pads"]] == ["Klaxon"] and got["old_install_done"] is True
    assert (data / "sounds" / "germany" / "reload" / "ma_voix.wav").exists()
    assert (old / config_mod.MOVED_NOTE).exists()  # l'ancien dossier dit où sont les sons
    assert _FakeApp.made[-1].cfg["old_install_done"] is True
    app_mod.main()
    assert len(asked) == 2  # réussie : plus de question


def test_main_no_then_no_more_question(tmp_path, monkeypatch):
    data = tmp_path / "LocalAppData" / "WT Soundboard"
    old = _v2_install(tmp_path / "Documents" / "WTSoundboard")
    asked: list = []
    _main_env(monkeypatch, data, old, asked, [], answer=False)
    app_mod.main()
    app_mod.main()
    assert len(asked) == 1
    raw = json.loads((data / "config.json").read_text("utf-8"))
    assert raw["old_install_refused"] is True and raw["old_install_done"] is False


def test_main_asks_again_when_version_2_1_0_lost_the_settings(tmp_path, monkeypatch):
    """Joueurs déjà passés par la 2.1.0 avec une copie ratée (ou « Non ») : config.json sans la
    nouvelle clé, réglages de départ. La reprise leur est reproposée une fois."""
    data = tmp_path / "LocalAppData" / "WT Soundboard"
    old = _v2_install(tmp_path / "Documents" / "WTSoundboard")
    data.mkdir(parents=True)
    (data / "config.json").write_text(json.dumps({"old_install_dir": str(old), "theme": "dark",
                                                  "pads": []}), "utf-8")
    asked: list = []
    _main_env(monkeypatch, data, old, asked, [])
    app_mod.main()
    assert len(asked) == 1
    assert json.loads((data / "config.json").read_text("utf-8"))["ptt_key"] == "v"
    # copie réussie en 2.1.0 (réglages là) : pas de question, et c'est noté
    (data / "config.json").write_text(json.dumps({"old_install_dir": str(old), "ptt_key": "v"}),
                                      "utf-8")
    app_mod.main()
    assert len(asked) == 1 and _FakeApp.made[-1].cfg["old_install_done"] is True


def test_take_old_install_button_merges_and_says_to_restart(tmp_path, monkeypatch):
    """Bouton des Réglages : l'ancienne version (dossier choisi à la main) est reprise ;
    les réglages changés ici sont gardés ; il faut rouvrir l'appli."""
    from wt_soundboard import config as config_mod

    old = _v2_install(tmp_path / "ailleurs" / "WTSoundboard")
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setattr(config_mod, "find_old_install", lambda **k: None)
    application = make_app(data)
    try:
        application.cfg["sound_volume"] = 1.4  # changé ici
        texts: list[str] = []

        def answer(dialog):
            texts.append(" ".join(str(w.cget("text")) for w in dialog.body.winfo_children()
                                  if isinstance(w, (widgets.ttk.Label,))))
            dialog.close(True)

        auto_answer(answer)
        application.take_old_install(pick=lambda: str(old))
        assert wait_for(application, lambda: application.cfg.get("old_install_done") is True, 10)
        settle(application)
        assert application.cfg["ptt_key"] == "v" and application.cfg["sound_volume"] == 1.4
        assert [p["label"] for p in application.cfg["pads"]] == ["Klaxon"]
        assert (application.base / "sounds" / "germany" / "reload" / "ma_voix.wav").exists()
        application.save_now()
        assert config_mod.Config(data / "config.json")["ptt_key"] == "v"
        assert (old / "config.json").exists() and (old / config_mod.MOVED_NOTE).exists()
        # un dossier sans réglages : on le dit, rien n'est copié
        empty = tmp_path / "vide"
        empty.mkdir()
        application.take_old_install(empty)
    finally:
        widgets.Dialog.auto = None
        application.close()


def test_take_old_install_button_keeps_the_settings_when_one_sound_fails(tmp_path, monkeypatch):
    """Bouton des Réglages, un seul son illisible là-bas : les réglages sont quand même repris,
    et la reprise reste « à refaire » (le joueur est prévenu)."""
    from wt_soundboard import config as config_mod

    old = _v2_install(tmp_path / "ailleurs" / "WTSoundboard")
    data = tmp_path / "data"
    data.mkdir()

    def partial(*_a, **_k):
        raise config_mod.PartialCopy(13, "1 fichier(s) non copié(s)", copied=3)

    monkeypatch.setattr(config_mod, "copy_old_install", partial)
    application = make_app(data)
    try:
        auto_answer(lambda d: d.close(True))
        application.take_old_install(old)
        assert wait_for(application, lambda: application.cfg.get("old_install_dir") == str(old), 10)
        settle(application)
        assert application.cfg["ptt_key"] == "v"
        assert application.cfg["old_install_done"] is False
    finally:
        widgets.Dialog.auto = None
        application.close()


def test_old_exe_is_offered_to_the_recycle_bin_once(tmp_path):
    """MIGRATION-3 : l'ancien WTSoundboard.exe à côté (mise à jour de la 2.0.x) : proposé à la
    corbeille ; « Non » : plus demandé pour ce fichier."""
    folder = tmp_path / "WTSoundboard"
    folder.mkdir()
    old_exe, current = folder / "WTSoundboard.exe", folder / "WTSoundboard-nouveau.exe"
    old_exe.write_bytes(b"MZ ancien")
    (folder / "WTSoundboard-ancien.exe").write_bytes(b"MZ relais")  # gardé par la mise à jour
    current.write_bytes(b"MZ nouveau")
    os.utime(old_exe, (time.time() - 86400, time.time() - 86400))
    os.utime(folder / "WTSoundboard-ancien.exe", (time.time() - 86400, time.time() - 86400))
    assert app_mod.find_old_exes([folder, None], current) == [old_exe]
    application = make_app(tmp_path / "data")
    try:
        asked: list = []
        removed: list = []
        auto_answer(lambda d: asked.append(1) or d.cancel())
        application.offer_old_exe_removal(current=current, remove=removed.append)
        assert len(asked) == 1 and removed == []
        assert application.cfg["old_exe_kept"] == [str(old_exe)]
        application.offer_old_exe_removal(current=current, remove=removed.append)
        assert len(asked) == 1  # plus demandé
        application.cfg["old_exe_kept"] = []
        auto_answer(lambda d: d.close(True))
        application.offer_old_exe_removal(current=current, remove=lambda p: removed.append(p) or True)
        assert removed == [old_exe]
    finally:
        widgets.Dialog.auto = None
        application.close()


def test_old_exe_question_waits_for_the_other_questions(tmp_path, monkeypatch):
    """La question sur l'ancien exe ne s'ouvre pas par-dessus une autre (premier lancement…) :
    elle attend qu'elle soit fermée. Le dossier de l'ancienne version n'est regardé qu'une
    fois tout repris (sinon son exe est encore le seul moyen de retrouver ses sons)."""
    monkeypatch.setattr(app_mod, "OLD_EXE_DELAY_MS", 50)
    folder = tmp_path / "WTSoundboard"
    folder.mkdir()
    old_exe, current = folder / "WTSoundboard.exe", tmp_path / "WTSoundboard-2.2.exe"
    old_exe.write_bytes(b"MZ ancien")
    current.write_bytes(b"MZ nouveau")
    os.utime(old_exe, (time.time() - 86400, time.time() - 86400))
    application = make_app(tmp_path / "data")
    try:
        asked: list = []
        application.cfg["old_install_dir"] = str(folder)
        application.cfg["old_install_done"] = False  # reprise ratée : on n'y touche pas
        auto_answer(lambda d: asked.append(1) or d.cancel())
        application.offer_old_exe_removal(current=current, remove=lambda p: True)
        pump(application, 0.2)
        assert asked == []
        application.cfg["old_install_done"] = True
        widgets.Dialog.auto = None
        other = widgets.Dialog(application, "Premier lancement")
        other.show()
        pump(application, 0.1)
        application.offer_old_exe_removal(current=current, remove=lambda p: True)
        auto_answer(lambda d: asked.append(1) or d.cancel())
        pump(application, 0.3)
        assert asked == []  # l'autre fenêtre est encore ouverte
        other.cancel()
        assert wait_for(application, lambda: asked == [1], 3.0)
        assert application.cfg["old_exe_kept"] == [str(old_exe)]
    finally:
        widgets.Dialog.auto = None
        application.close()


def test_read_only_settings_file_is_said_plainly(tmp_path, monkeypatch):
    from wt_soundboard import config as config_mod

    application = make_app(tmp_path)
    try:
        def refuse():
            raise config_mod.ReadOnlySettings(13, "Access is denied", "config.json")

        monkeypatch.setattr(application.cfg, "save", refuse)
        assert application.save_now() is False
        texts = [t.text for t in application.toasts.toasts]
        assert any("lecture seule" in t and "Propriétés" in t for t in texts)
    finally:
        monkeypatch.undo()
        application.close()


def test_secure_connection_is_ready_before_the_sound_opens(tmp_path, monkeypatch):
    """LONGUE-PARTIE-1 : la connexion sécurisée est préparée AVANT l'ouverture du faux micro
    (préparée après, elle bloquait Python 0,1 s et coupait le son des coéquipiers)."""
    order: list[str] = []
    monkeypatch.setattr(updater, "prepare_network", lambda: order.append("tls") or True,
                        raising=False)
    real_start = engine_mod.Engine.start
    monkeypatch.setattr(engine_mod.Engine, "start",
                        lambda self: order.append("son") or real_start(self))
    (tmp_path / "config.json").write_text(json.dumps({"check_updates": False, "auto_sync": False}),
                                          "utf-8")
    application = app_mod.App(tmp_path, network=True, listen=False)
    try:
        assert order == ["tls", "son"]
    finally:
        application.close()
    order.clear()
    application = app_mod.App(tmp_path, network=False, listen=False)
    try:
        assert order == ["son"]  # hors ligne : rien à préparer
    finally:
        application.close()


@pytest.mark.parametrize("height", [600, 520])
def test_left_menu_keeps_settings_and_help_on_a_small_screen(tmp_path, height):
    """ECRAN-2 : petit portable + « Très grande » : le menu de gauche se resserre, « Réglages »
    et « Aide » restent visibles (avant : coupés sous le bas de la fenêtre)."""
    (tmp_path / "config.json").write_text(json.dumps({"ui_scale": 1.875}), "utf-8")
    application = make_app(tmp_path)
    try:
        application.minsize(1, 1)
        application.geometry(f"1300x{height}+0+0")
        pump(application, 0.4)
        bottom = application.sidebar.winfo_height()
        foot_top = application._side_foot.winfo_y()
        for key in ("settings", "help"):
            item = application.nav[key]
            assert item.winfo_ismapped()
            assert item.winfo_y() + item.winfo_height() <= min(bottom, foot_top), key
        application.geometry("1300x1100+0+0")
        pump(application, 0.4)
        if application.winfo_height() >= 1050:  # (l'écran de la machine d'essai peut être plus petit)
            assert application._side_level == 0  # assez de place : le menu normal revient
    finally:
        application.close()


def test_main_window_fits_the_work_area(tmp_path, monkeypatch):
    """La fenêtre tient dans la zone de travail (sans la barre des tâches), cadre compris."""
    monkeypatch.setattr(app_mod, "work_area", lambda w: (0, 0, 1366, 708), raising=False)
    monkeypatch.setattr(app_mod, "frame_extra", lambda w: (16, 46), raising=False)
    (tmp_path / "config.json").write_text(json.dumps({"ui_scale": 1.875}), "utf-8")
    application = app_mod.App(tmp_path, network=False, listen=False)
    try:
        pump(application, 0.2)
        width, height = application.minsize()
        assert width <= 1366 - 16 and height <= 708 - 46
        assert application.winfo_height() <= 708 - 46
    finally:
        application.close()


# ---------------------------------------------------------------- branchements de la 2.2.0
def _toast_button(toast, text):
    return next(w for w in toast.winfo_children()
                if isinstance(w, widgets.ttk.Button) and str(w.cget("text")) == text)


def test_game_run_as_admin_is_said_with_a_link_to_the_help(app, monkeypatch):
    """ANTI-TRICHE-1 : l'écoute voit que le jeu est lancé en administrateur (inputs.py,
    événement « input_blocked ») : un message qui reste, un petit son au casque, et le bouton
    « Aide » ouvre la bonne réponse."""
    assert app.inputs.notify == app.engine.post  # branché par Engine.bind_inputs
    beeps: list[str] = []
    monkeypatch.setattr(app, "_feedback", lambda what, nation=None: beeps.append(what))
    app.inputs.notify("input_blocked", {"exe": "aces.exe", "sure": True, "game": True})
    assert wait_for(app, lambda: app.toasts.toasts)
    toast = app.toasts.toasts[-1]
    assert toast.text == app_mod.ADMIN_GAME_TEXT.format(exe="aces.exe") and toast.kind == "warn"
    assert toast.job is None  # reste jusqu'à ce qu'on le ferme
    assert "aces.exe" in toast.text and "Exécuter en tant qu'administrateur" in toast.text
    assert beeps == ["nothing"]
    shown: list[str] = []
    monkeypatch.setattr(app.pages["help"], "show_section", shown.append)
    _toast_button(toast, "Aide").invoke()
    pump(app, 0.2)
    assert app.current_page == "help" and shown == ["problems"]
    # pas sûr (niveau illisible) : la phrase « sans doute »
    app.toasts.clear()
    app.engine.post("input_blocked", {"exe": "", "sure": False, "game": False})
    assert wait_for(app, lambda: app.toasts.toasts)
    assert app.toasts.toasts[-1].text == app_mod.ADMIN_MAYBE_TEXT and beeps == ["nothing"] * 2
    # un autre programme (installateur) : un message qui s'en va, pas de son
    app.toasts.clear()
    app.engine.post("input_blocked", {"exe": "setup.exe", "sure": True, "game": False})
    assert wait_for(app, lambda: app.toasts.toasts)
    toast = app.toasts.toasts[-1]
    assert toast.text == app_mod.ADMIN_OTHER_TEXT.format(exe="setup.exe") and toast.job is not None
    assert beeps == ["nothing"] * 2
    app.toasts.clear()


def test_f6_beeps_are_two_different_sounds():
    """F6 en jeu : « keep » (gardé, deux notes qui montent) et « keep_fail » (rien gardé, deux
    notes graves) ne sont plus le même bip."""
    keep, _sr = app_mod.feedback_tone("keep")
    fail, _sr = app_mod.feedback_tone("keep_fail")
    nothing, _sr = app_mod.feedback_tone("nothing")
    beep, _sr = app_mod.feedback_tone("nation")
    assert len(keep) == len(fail) > len(beep)
    assert not np.allclose(keep, fail) and np.allclose(fail, nothing)

    def pitch(x):  # passages par zéro de la première note
        half = x[: len(x) // 2]
        return int(np.count_nonzero(np.diff(np.signbit(half))))

    assert pitch(keep) > pitch(fail)


def test_stopped_pad_is_written_in_the_activity_log(app):
    app.engine.post("pad_stopped", {"pad": "p1", "label": "Rire"})
    assert wait_for(app, lambda: any("Bouton « Rire » arrêté" in t for _, t in app.activity))


def test_f10_and_alt_alone_no_longer_freeze_the_window(app):
    """F10 ou Alt seule, fenêtre devant : Tk renvoyait la touche à Windows (barres de menus),
    qui mettait la fenêtre en « mode menu » et figeait toute l'appli jusqu'à Échap (mesuré
    sous Windows). L'appli n'a pas de menus : ces touches s'arrêtent là."""
    for sequence in app_mod.MENU_KEYS:
        script = app.bind_class("all", sequence)
        assert script and "WinMenuKey" not in script and "FirstMenu" not in script, sequence
    entry = widgets.ttk.Entry(app)
    entry.place(x=0, y=0)
    pump(app, 0.05)
    entry.focus_force()
    entry.event_generate("<KeyPress-F10>")
    entry.event_generate("<KeyRelease-F10>")
    pump(app, 0.05)
    entry.destroy()


def test_broken_https_is_not_called_a_missing_internet():
    """Exe sans de quoi faire du https (« unknown url type: https ») : le joueur lisait « pas
    d'internet ? » alors qu'Internet marche. Une vraie panne de GitHub (500) n'est jamais
    prise pour une appli abîmée."""
    import urllib.error

    broken = urllib.error.URLError("unknown url type: https")
    assert app_mod.github_error_text(broken, "a/b") == updater.BROKEN_HTTPS
    assert app_mod.github_error_text(broken, sounds=False) == updater.BROKEN_HTTPS
    assert updater.network_problem(broken) == updater.BROKEN_HTTPS
    for text in (updater.BROKEN_HTTPS, app_mod.github_error_text(broken)):
        assert "internet" not in text.lower()
    server = urllib.error.HTTPError("u", 500, "x", {}, None)
    assert app_mod.github_error_text(server, "a/b") != updater.BROKEN_HTTPS
    assert updater.network_problem(server) != updater.BROKEN_HTTPS
    offline = urllib.error.URLError(OSError("hors ligne"))
    assert "pas d'internet" in app_mod.github_error_text(offline, "a/b")
    assert updater.network_problem(offline) == updater.NO_INTERNET


def test_bigger_interface_is_capped_to_the_screen(app, monkeypatch):
    """ECRAN-2 : « Très grande » sur un portable 1366x768 faisait passer « Aide » et
    « Réglages » sous la barre des tâches. L'agrandissement choisi s'arrête là où la plus petite
    fenêtre de l'appli tient encore ; jamais plus petit qu'à « Normale »."""
    monkeypatch.setattr(widgets, "work_area", lambda _w: (0, 0, 1366, 720))
    monkeypatch.setattr(widgets, "frame_extra", lambda _w: (16, 40))
    base = theme._screen_factor(app)
    try:
        theme.apply(app, "dark", 1.5)
        width, height = theme.MIN_WINDOW
        assert theme.scale <= base * 1.5
        assert width * theme.scale + 16 <= 1366 and height * theme.scale + 40 <= 720 + 1e-6
        assert theme.scale >= base
        theme.apply(app, "dark", 0.8)  # plus petit que « Normale » : toujours permis
        assert theme.scale == pytest.approx(base * 0.8)
        monkeypatch.setattr(widgets, "work_area", lambda _w: (0, 0, 3840, 2100))
        theme.apply(app, "dark", 1.5)  # grand écran : l'agrandissement est entier
        assert theme.scale == pytest.approx(base * 1.5)
    finally:
        theme.apply(app, "dark", app._ui_scale)


# ---------------------------------------------------------------- branchements de la 2.3.0
def test_old_levels_are_lowered_once_after_the_start(app, monkeypatch):
    """REGR-EDITEUR-BOUTONS-7 : levels.lower_old_levels est lancé en fond après le démarrage
    (pas pendant la synchro), la config est enregistrée et le journal le dit."""
    from wt_soundboard import levels

    calls: list[object] = []

    def lower(library, cfg):
        assert threading.current_thread() is not threading.main_thread()
        calls.append(library)
        cfg[levels.FLAG] = True
        return [Path("a.wav"), Path("b.wav")]

    monkeypatch.setattr(levels, "lower_old_levels", lower)
    app.cfg[levels.FLAG] = False
    app.syncing = True  # synchro en cours : on attend
    app.lower_old_levels()
    pump(app, 0.1)
    assert calls == []
    app.syncing = False
    app.lower_old_levels()
    assert wait_for(app, lambda: calls)
    assert calls == [app.engine.library]
    text = app_mod.OLD_LEVELS_MANY.format(count=2)
    assert wait_for(app, lambda: any(t == text for _, t in app.activity))
    app.lower_old_levels()  # déjà fait : rien
    pump(app, 0.1)
    assert len(calls) == 1


def test_old_sounds_taken_later_are_noted_to_be_measured(app):
    """Bouton « Reprendre mes sons… » refait après la remise au niveau commun : seuls les sons
    copiés cette fois-ci seront mesurés (un son remis à 100 % par le joueur n'est pas rebaissé)."""
    from wt_soundboard import levels

    app.cfg[levels.FLAG] = False
    app._note_old_sounds(["germany/reload/a.wav"])
    assert app.cfg.get(levels.TODO) == []  # pas encore fait : tout sera mesuré de toute façon
    app.cfg[levels.FLAG] = True
    app.cfg[levels.TODO] = ["france/ready/b.wav"]
    app._note_old_sounds(["germany/reload/a.wav"])
    assert app.cfg[levels.TODO] == ["france/ready/b.wav", "germany/reload/a.wav"]
    assert levels.needed(app.cfg)


def test_voice_put_back_by_hand_is_said_in_the_log(app, monkeypatch):
    """REGR-ENTREES-DONNEES-4 : la synchro garde une voix remise à sa place par le joueur ;
    le journal le dit (le texte d'attente peut sauter)."""
    from wt_soundboard import sync

    monkeypatch.setattr(sync, "sync_sounds", lambda *a, **k: {
        "downloaded": 0, "removed": 0, "kept": 3, "trashed": 0, "failed": 0, "refused": 0,
        "put_back": 1})
    app.cfg["github_repo"] = "exemple/sons"
    app.sync_sounds(quiet=True)
    assert wait_for(app, lambda: not app.syncing)
    assert any(t == app_mod.PUT_BACK_ONE for _, t in app.activity)
