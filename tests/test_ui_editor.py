"""Essais de la fenêtre « Éditeur de son » (sous Xvfb ; sautés proprement sans écran).

Pas de carte son ici : ``engine.audio`` reçoit de fausses fonctions d'écoute. Les effets
longs sont remplacés par de faux effets quand l'essai ne porte pas sur eux.

    xvfb-run -a -s "-screen 0 1700x1200x24" python -m pytest -q tests/test_ui_editor.py
"""

from __future__ import annotations

import gc
import json
import subprocess
import sys
import threading
import time
import weakref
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

import soundfile as sf  # noqa: E402

from wt_soundboard import clips, fx  # noqa: E402
from wt_soundboard import library as library_mod  # noqa: E402
from wt_soundboard.library import LibraryError  # noqa: E402
from wt_soundboard.ui import app as app_mod, theme, widgets  # noqa: E402
from wt_soundboard.ui.dialogs import editor  # noqa: E402

SR = 44100


# ---------------------------------------------------------------- aides
def pump(app, seconds: float = 0.2) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.update()
        time.sleep(0.005)


def wait_for(app, condition, timeout: float = 5.0, what: str = "") -> None:
    """Fait vivre l'interface jusqu'à ce que ``condition()`` soit vraie (s'arrête dès que c'est
    vrai : pas d'attente fixe qui casse quand la machine a un passage lent)."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        app.update()
        if condition():
            return
        time.sleep(0.005)
    raise AssertionError(f"toujours pas : {what or condition}")


class FakeClock:
    """L'horloge de l'éditeur (``editor.time``) : avance seulement quand l'essai le dit."""

    def __init__(self) -> None:
        self.now = 1000.0

    def monotonic(self) -> float:
        return self.now


def wait_idle(app, dlg, seconds: float = 30.0) -> None:
    """Attend la fin du travail de fond de l'éditeur, puis laisse l'interface se poser."""
    end = time.monotonic() + seconds
    while dlg.busy and time.monotonic() < end:
        app.update()
        time.sleep(0.005)
    assert not dlg.busy, "le travail de fond ne finit pas"
    pump(app, 0.1)


def voice(seconds: float = 1.0, lead: float = 0.5, tail: float = 0.6, level: float = 0.3) -> np.ndarray:
    """Du silence, une « voix » (son modulé), du silence."""
    t = np.arange(int(seconds * SR)) / SR
    body = level * np.sin(2 * np.pi * 220 * t) * (0.6 + 0.4 * np.sin(2 * np.pi * 5 * t))
    return np.concatenate([np.zeros(int(lead * SR)), body, np.zeros(int(tail * SR))]).astype(np.float32)


def disabled(widget) -> bool:
    return widget.instate(["disabled"])


def toasts(app) -> list[str]:
    return [t.text for t in app.toasts.toasts]


class FakeAudio:
    """À la place de la carte son : note ce qu'on lui fait écouter."""

    def __init__(self) -> None:
        self.previews: list[tuple[np.ndarray, int]] = []
        self.stops = 0
        self.mic: list[str] = []  # tout ce qui serait parti dans le micro (doit rester vide)
        self.until = 0.0
        self.answer: float | None = None  # durée rendue par preview (None : la vraie durée)
        self.preview_error: str | None = None

    def preview(self, x, sr=None) -> float:
        self.previews.append((np.array(x, copy=True), int(sr)))
        duration = len(x) / float(sr) if self.answer is None else self.answer
        self.until = time.monotonic() + duration
        return duration

    def stop_preview(self) -> None:
        self.stops += 1
        self.until = 0.0

    @property
    def playing(self) -> bool:
        return time.monotonic() < self.until


@pytest.fixture
def app(tmp_path):
    a = app_mod.App(tmp_path, network=False, listen=False, strict_threads=True)
    a.geometry("+0+0")
    pump(a, 0.15)
    # une nation sûre, comme un joueur qui a cliqué son drapeau : sans elle, l'éditeur fait
    # choisir la nation avant d'enregistrer (voir test_unknown_nation_must_be_chosen…)
    a.set_nation("usa")
    pump(a, 0.05)
    yield a
    widgets.Dialog.auto = None
    end = time.monotonic() + 60  # fin des fils de fond du démarrage
    while a._bg_threads and time.monotonic() < end:
        a.update()
        time.sleep(0.005)
    errors, violations = list(a.errors), list(a.thread_violations)
    a.close()
    assert a.live_threads() == [] and errors == [] and violations == []


@pytest.fixture
def audio(app, monkeypatch):
    fake = FakeAudio()
    real = app.engine.audio
    monkeypatch.setattr(real, "preview", fake.preview)
    monkeypatch.setattr(real, "stop_preview", fake.stop_preview)
    monkeypatch.setattr(type(real), "previewing", property(lambda _self: fake.playing))
    monkeypatch.setattr(real, "preview_error", None, raising=False)
    monkeypatch.setattr(real, "play_array", lambda *a, **k: fake.mic.append("play_array") or 0.0)
    monkeypatch.setattr(real, "play_file", lambda *a, **k: fake.mic.append("play_file") or 0.0)
    fake.real = real
    yield fake
    assert fake.mic == [], "l'éditeur ne doit jamais rien envoyer dans le micro"


@pytest.fixture
def fast_fx(monkeypatch):
    """Faux effets, rapides et comptés (les vrais sont essayés dans tests/test_fx.py)."""
    calls: list[tuple] = []

    def style(x, sr, key, amount=0.5, seed=0):
        calls.append(("style", key, round(float(amount), 3), len(x)))
        return (np.asarray(x, np.float32) * 0.5), int(sr)

    def scene(x, sr, key, seed=0, intensity=1.0):
        calls.append(("scene", key, round(float(intensity), 3), len(x)))
        pad = np.full(int(0.2 * sr), 0.1, np.float32)
        return np.concatenate([pad, np.asarray(x, np.float32), pad]), int(sr)

    monkeypatch.setattr(fx, "apply_voice_style", style)
    monkeypatch.setattr(fx, "apply_scene", scene)
    return calls


def open_editor(app, x=None, sr=SR, **kw):
    dlg = app.open_editor(voice() if x is None else x, sr, **kw)
    pump(app, 0.2)
    assert isinstance(dlg, editor.EditorDialog)
    return dlg


def texts(widget) -> str:
    """Tout le texte des étiquettes d'une fenêtre."""
    out = []
    for child in widget.winfo_children():
        try:
            out.append(str(child.cget("text")))
        except tk.TclError:
            pass
        out.append(texts(child))
    return " ".join(t for t in out if t).replace("\u00a0", " ")


def answer(asked: list, how: str):
    """Répond aux questions (« stay » : Revenir à l'éditeur, « ok » : Fermer sans enregistrer)
    et les note."""
    def reply(question) -> None:
        asked.append((question.title(), texts(question)))
        if how == "ok":
            question.ok_button.invoke()
        else:
            question.cancel()
    return reply


def choose_effect(app, dlg, label: str) -> None:
    assert label in dlg.effect_box.cget("values")
    dlg.effect_var.set(label)
    dlg.effect_box.event_generate("<<ComboboxSelected>>")
    pump(app, 0.05)


def files_in(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir() if p.is_file()) if folder.is_dir() else []


# ---------------------------------------------------------------- construction
def test_opens_from_the_app_with_sensible_defaults(app, audio):
    app.set_nation("france")
    dlg = open_editor(app, name="Chargez")
    assert dlg.winfo_viewable() and dlg.title() == "Éditeur de son"
    assert dlg.wave.get_selection() == pytest.approx((0.0, 2.1), abs=0.01)
    assert dlg.name_var.get() == "Chargez"
    assert dlg.level_var.get() is True and dlg.volume_var.get() == 1.0
    assert dlg.effect_var.get() == "Aucun effet"
    assert dlg.destination() == ("france", "reload")
    assert dlg.nation_var.get() == "France"
    # textes des boutons : ceux que la page Aide peut citer
    assert dlg.play_button.cget("text") == "▶ Écouter"
    assert dlg.stop_button.cget("text") == "⏹ Arrêter"
    assert dlg.trim_button.cget("text") == "Rogner tout seul"
    assert dlg.effect_button.cget("text") == "🎧 Écouter sans l'effet"
    assert dlg.use_buttons["pad"].cget("text") == "Un bouton (page Boutons)"
    assert "soundboard" not in texts(dlg)
    assert dlg.save_button.cget("text") == "Enregistrer"
    assert dlg.cancel_button.cget("text") == "Annuler"
    assert dlg.level_check.cget("text") == "Mettre au bon niveau"
    # la liste des effets : aucun, les styles de voix, les mises en scène
    values = list(dlg.effect_box.cget("values"))
    assert values[0] == "Aucun effet"
    assert len(values) == 1 + len(fx.VOICE_STYLES) + len(fx.SCENES)
    for info in fx.VOICE_STYLES.values():
        assert f"Voix : {info['label']}" in values
    for info in fx.SCENES.values():
        assert f"Scène : {info['label']}" in values
    # au repos : pas d'effet donc rien à comparer « sans l'effet », rien à arrêter
    assert disabled(dlg.effect_button) and disabled(dlg.stop_button)
    assert not disabled(dlg.play_button) and not disabled(dlg.save_button)
    # un son tout neuf (pas encore dans tes sons) : Annuler demande toujours
    assert dlg.always_confirm is True
    asked: list = []
    widgets.Dialog.auto = answer(asked, "stay")
    dlg.cancel_button.invoke()
    pump(app, 0.15)
    assert [title for title, _ in asked] == ["Fermer sans enregistrer ?"] and not dlg.closed
    assert "pas encore dans tes sons" in asked[0][1]
    # fermé par le code (outil de captures…) sans changement : jamais de question
    dlg.cancel()
    pump(app, 0.15)
    assert dlg.closed and dlg.result is None and len(asked) == 1
    assert audio.previews == []


def test_pads_and_ready_are_preselected(app, audio):
    dlg = open_editor(app, nation="pads", name="Rire")
    assert dlg.use_var.get() == "pad" and dlg.destination() == ("pads", "")
    assert str(dlg.nation_box.cget("state")) == "disabled"
    assert "Boutons" in dlg.store_hint.cget("text")
    dlg.use_buttons["ready"].invoke()
    assert str(dlg.nation_box.cget("state")) == "readonly"
    assert dlg.destination()[1] == "ready"
    dlg.close()
    dlg = open_editor(app, nation="common", event="ready")
    assert dlg.destination() == ("common", "ready")
    assert dlg.nation_var.get() == "Toutes les nations (secours)"
    dlg.close()
    dlg = open_editor(app, nation="pays inconnu", event="truc")  # valeurs bizarres : repli propre
    assert dlg.destination() == (app.known_nation() or "", "reload")
    dlg.close()


def test_unknown_nation_must_be_chosen_before_saving(app, audio, monkeypatch):
    """Nation pas encore connue (Auto, GeForce Now) : rien n'est rangé dans une nation au hasard."""
    monkeypatch.setattr(app, "current_nation", lambda: None)
    monkeypatch.setattr(app, "known_nation", lambda: None)
    dlg = open_editor(app, name="Feuer")
    assert dlg.nation_var.get() == "" and dlg.destination() == ("", "reload")
    assert "Choisis la nation de ce son" in str(dlg.store_hint.cget("text"))
    dlg.save_button.invoke()
    pump(app, 0.1)
    assert not dlg.closed and "Choisis la nation de ce son" in dlg.status.text
    assert not list(app.cfg.sounds_path.rglob("Feuer*.wav"))
    dlg.nation_var.set("Allemagne")
    dlg.nation_box.event_generate("<<ComboboxSelected>>")
    pump(app, 0.05)
    assert "Allemagne" in dlg.store_hint.cget("text")
    dlg.save_button.invoke()
    wait_idle(app, dlg)
    assert dlg.closed and dlg.result == app.cfg.sounds_path / "germany" / "reload" / "Feuer.wav"


def test_auto_mode_without_sure_nation_never_guesses_one(app, audio):
    """Auto, rien vu dans le jeu, aucun drapeau cliqué : l'éditeur ne pré-remplit pas la nation
    choisie à la main un jour (ni « États-Unis », la valeur de départ), il la fait choisir."""
    app.cfg["nation_mode"], app.cfg["manual_nation"], app.cfg["last_nation"] = "auto", "italy", ""
    app.engine.nation = None
    assert app.known_nation() is None and app.current_nation() == "italy"
    dlg = editor.open_editor(app, voice(), SR, name="Feuer")
    pump(app, 0.2)
    assert dlg.nation_var.get() == "" and dlg.destination() == ("", "reload")
    assert "Choisis la nation de ce son" in str(dlg.store_hint.cget("text"))
    dlg.close()
    app.cfg["last_nation"] = "germany"  # une nation sûre (drapeau cliqué, F10, lue dans le jeu)
    dlg = editor.open_editor(app, voice(), SR, name="Feuer")
    pump(app, 0.2)
    assert dlg.destination() == ("germany", "reload")
    dlg.close()


def test_small_screen_keeps_the_buttons_visible(app, audio, monkeypatch):
    normal = open_editor(app)
    assert normal.compact is False
    full = normal.winfo_reqheight()
    normal.close()
    small = full + 40  # assez pour la fenêtre, pas pour la barre de titre et celle des tâches
    monkeypatch.setattr(editor.EditorDialog, "winfo_screenheight", lambda self: small)
    dlg = open_editor(app)
    assert dlg.compact is True
    assert dlg.winfo_reqheight() + theme.px(editor.SCREEN_MARGIN) <= small
    assert dlg.save_button.winfo_ismapped() and dlg.cancel_button.winfo_ismapped()
    assert dlg.wave.winfo_height() >= theme.px(editor.WAVE_MIN_HEIGHT)
    assert dlg.wave.get_selection() == pytest.approx((0.0, dlg.duration))
    dlg.close()


def test_accepts_stereo_and_integer_sound(app, audio):
    stereo = (np.stack([voice(), voice()], axis=1) * 20000).astype(np.int16)
    dlg = open_editor(app, stereo, 48000)
    assert not dlg.broken and dlg.x.ndim == 1 and dlg.x.dtype == np.float32
    assert dlg.duration == pytest.approx(len(stereo) / 48000)
    assert float(np.max(np.abs(dlg.x))) <= 1.0
    dlg.close()


# ---------------------------------------------------------------- rogner
def test_auto_trim_then_keep_all(app, audio):
    dlg = open_editor(app, voice(1.0, lead=0.5, tail=0.6))
    dlg.trim_button.invoke()
    start, end = dlg.wave.get_selection()
    assert 0.40 <= start <= 0.52 and 1.48 <= end <= 1.60
    assert dlg.status.kind == "ok" and "Silence enlevé" in dlg.status.text
    assert dlg.changed()
    dlg.all_button.invoke()
    assert dlg.wave.get_selection() == pytest.approx((0.0, dlg.duration))
    assert not dlg.changed()
    dlg.close()


def test_auto_trim_says_when_nothing_to_remove(app, audio):
    dlg = open_editor(app, voice(1.0, lead=0.0, tail=0.0))
    dlg.trim_button.invoke()
    assert dlg.wave.get_selection() == pytest.approx((0.0, 1.0))
    assert dlg.status.kind == "info" and "pas trouvé de silence" in dlg.status.text
    dlg.close()


# ---------------------------------------------------------------- écouter
def test_listen_plays_selection_in_headphones_only(app, audio, monkeypatch):
    clock = FakeClock()
    monkeypatch.setattr(editor, "time", clock)  # (tête de lecture : pas de course contre la montre)
    dlg = open_editor(app, voice(1.0, lead=0.5, tail=0.6))
    dlg.wave.set_selection(0.5, 1.5)
    dlg.play_button.invoke()
    wait_idle(app, dlg)
    assert len(audio.previews) == 1
    x, sr = audio.previews[0]
    assert sr == fx.SR and len(x) / sr == pytest.approx(1.0, abs=0.02)
    assert dlg.playing and dlg.status.kind == "ok" and "Toi seul" in dlg.status.text
    assert not disabled(dlg.stop_button) and not dlg.progress.winfo_manager()
    clock.now += 0.5  # la moitié de la sélection (0,5 à 1,5 s) est jouée
    wait_for(app, lambda: dlg.wave._playhead is not None
             and abs(dlg.wave._playhead - 1.0) < 0.01, what="la tête de lecture au milieu")
    dlg.stop_button.invoke()
    pump(app, 0.1)
    assert audio.stops >= 1 and not dlg.playing and dlg.wave._playhead is None
    assert disabled(dlg.stop_button)
    dlg.close()


def test_listen_ends_by_itself(app, audio):
    dlg = open_editor(app, voice(0.3, lead=0.0, tail=0.0))
    dlg.play_button.invoke()
    wait_idle(app, dlg)
    assert dlg.playing
    pump(app, 0.6)
    assert not dlg.playing and dlg.wave._playhead is None and dlg.status.kind == "info"
    dlg.close()


def test_listen_applies_level_and_volume(app, audio):
    quiet = voice(1.0, lead=0.0, tail=0.0, level=0.02)
    dlg = open_editor(app, quiet)
    dlg.play_button.invoke()
    wait_idle(app, dlg)
    levelled = float(np.max(np.abs(audio.previews[-1][0])))
    assert levelled > 0.1  # remonté au bon niveau
    assert levelled <= 10 ** (editor.CEILING_DB / 20) + 1e-3
    dlg.volume_var.set(0.5)
    dlg.play_button.invoke()
    wait_idle(app, dlg)
    assert float(np.max(np.abs(audio.previews[-1][0]))) == pytest.approx(levelled * 0.5, rel=0.02)
    dlg.level_var.set(False)
    dlg.volume_var.set(1.0)
    dlg.play_button.invoke()
    wait_idle(app, dlg)
    x, sr = audio.previews[-1]
    assert sr == SR and float(np.max(np.abs(x))) == pytest.approx(0.02, rel=0.05)  # tel quel
    dlg.volume_var.set(2.0)
    dlg.close()


def test_preview_impossible_shows_the_reason(app, audio):
    audio.answer = 0.0
    audio.real.preview_error = "Je ne trouve pas ton casque ou tes haut-parleurs."
    dlg = open_editor(app)
    dlg.play_button.invoke()
    wait_idle(app, dlg)
    assert dlg.status.kind == "error"
    assert dlg.status.text == "Je ne trouve pas ton casque ou tes haut-parleurs."
    assert not dlg.playing and not disabled(dlg.play_button) and not disabled(dlg.save_button)
    audio.real.preview_error = None
    dlg.play_button.invoke()
    wait_idle(app, dlg)
    assert dlg.status.kind == "error" and "casque" in dlg.status.text  # message de secours
    dlg.close()


# ---------------------------------------------------------------- effets
def test_effect_is_computed_once_then_cached(app, audio, fast_fx):
    dlg = open_editor(app)
    choose_effect(app, dlg, "Voix : Radio du char")
    assert dlg.amount_var.get() == 0.5 and not disabled(dlg.effect_button)
    assert fx.VOICE_STYLES["radio"]["desc"][:20] in dlg.effect_desc.cget("text").replace("\u00a0", " ")
    dlg.play_button.invoke()
    assert dlg.busy and disabled(dlg.play_button) and disabled(dlg.save_button)
    assert dlg.progress.winfo_manager() and dlg.status.kind == "busy"  # indicateur d'attente
    wait_idle(app, dlg)
    assert not dlg.progress.winfo_manager()
    assert fast_fx == [("style", "radio", 0.5, len(dlg.x))]
    dlg.play_button.invoke()  # rien n'a changé : pas de nouveau calcul
    wait_idle(app, dlg)
    dlg.play_button.invoke()  # « Écouter » fait entendre la même chose
    wait_idle(app, dlg)
    assert len(fast_fx) == 1 and len(audio.previews) == 3
    assert np.array_equal(audio.previews[0][0], audio.previews[2][0])
    dlg.volume_var.set(1.5)  # le volume ne redemande pas l'effet
    dlg.play_button.invoke()
    wait_idle(app, dlg)
    assert len(fast_fx) == 1
    dlg.amount_var.set(0.8)  # la force, si
    dlg.play_button.invoke()
    wait_idle(app, dlg)
    assert fast_fx[-1] == ("style", "radio", 0.8, len(dlg.x)) and len(fast_fx) == 2
    dlg.wave.set_selection(0.5, 1.5)  # la partie gardée aussi
    dlg.play_button.invoke()
    wait_idle(app, dlg)
    assert len(fast_fx) == 3 and fast_fx[-1][3] == pytest.approx(SR, abs=50)
    dlg.close()


def test_scene_plays_full_strength_and_back_to_none(app, audio, fast_fx):
    dlg = open_editor(app)
    choose_effect(app, dlg, "Scène : Coup de canon")
    assert dlg.amount_var.get() == 1.0
    dlg.play_button.invoke()
    wait_idle(app, dlg)
    assert fast_fx == [("scene", "tir", 1.0, len(dlg.x))]
    assert len(audio.previews[-1][0]) / audio.previews[-1][1] == pytest.approx(dlg.duration + 0.4, abs=0.03)
    choose_effect(app, dlg, "Aucun effet")
    assert disabled(dlg.effect_button) and disabled(dlg.amount_slider.scale)
    dlg.play_button.invoke()
    wait_idle(app, dlg)
    assert len(fast_fx) == 1
    assert len(audio.previews[-1][0]) / audio.previews[-1][1] == pytest.approx(dlg.duration, abs=0.03)
    dlg.close()


def test_fx_error_is_shown_as_is(app, audio, monkeypatch):
    def boom(*a, **k):
        raise fx.FxError("Ce son est trop long pour un effet. Rogne-le d'abord.")

    monkeypatch.setattr(fx, "apply_scene", boom)
    dlg = open_editor(app)
    choose_effect(app, dlg, "Scène : Film de guerre")
    dlg.play_button.invoke()
    wait_idle(app, dlg)
    assert dlg.status.kind == "error"
    assert dlg.status.text == "Ce son est trop long pour un effet. Rogne-le d'abord."
    assert audio.previews == [] and not dlg.playing
    assert not disabled(dlg.play_button) and not disabled(dlg.save_button)
    dlg.save_button.invoke()  # même erreur à l'enregistrement : rien n'est écrit, la fenêtre reste
    wait_idle(app, dlg)
    assert not dlg.closed and dlg.status.kind == "error"
    assert app.engine.library.entries() == []
    dlg.close()


def test_real_fx_error_on_silent_sound(app, audio):
    dlg = open_editor(app, np.zeros(SR, np.float32))
    choose_effect(app, dlg, "Voix : Mégaphone")
    dlg.play_button.invoke()
    wait_idle(app, dlg)
    assert dlg.status.kind == "error" and "silencieux" in dlg.status.text
    dlg.close()


def test_unexpected_error_gets_a_french_sentence(app, audio, monkeypatch):
    monkeypatch.setattr(fx, "apply_voice_style", lambda *a, **k: 1 / 0)
    dlg = open_editor(app)
    choose_effect(app, dlg, "Voix : Chef de char")
    dlg.play_button.invoke()
    wait_idle(app, dlg)
    assert dlg.status.kind == "error"
    # le texte d'erreur commun de l'appli (celui de logsetup : « Ça n'a pas marché… »), sans
    # le détail technique de l'exception
    assert dlg.status.text == app_mod.GENERIC_ERROR
    assert "ZeroDivision" not in dlg.status.text and "division" not in dlg.status.text
    assert not disabled(dlg.play_button)
    dlg.close()


def test_button_error_never_stays_silent(app, audio, monkeypatch):
    dlg = open_editor(app)
    monkeypatch.setattr(clips, "auto_trim", lambda *a, **k: 1 / 0)
    dlg.trim_button.invoke()
    assert dlg.status.kind == "error" and "journal" in dlg.status.text
    monkeypatch.setattr(dlg, "settings", lambda: 1 / 0)
    dlg.play_button.invoke()
    assert dlg.status.kind == "error" and not dlg.busy
    dlg.close()


def test_effects_greyed_when_unavailable(app, audio, monkeypatch):
    pump(app, 0.3)
    app.fx_ok = False
    monkeypatch.setattr(fx, "normalize", lambda *a, **k: pytest.fail("fx.normalize ne doit pas servir"))
    dlg = open_editor(app, voice(level=0.02))
    assert str(dlg.effect_box.cget("state")) == "disabled"
    assert disabled(dlg.effect_button) and disabled(dlg.amount_slider.scale)
    text = dlg.effect_desc.cget("text").replace("\u00a0", " ")
    assert "Les effets ne marchent pas sur ce PC" in text
    assert dlg.settings().effect == "" and dlg.settings().use_fx is False
    # le reste marche : écouter (niveau fait par clips.normalize, fréquence d'origine) et enregistrer
    dlg.play_button.invoke()
    wait_idle(app, dlg)
    x, sr = audio.previews[-1]
    assert sr == SR and 0.1 < float(np.max(np.abs(x))) <= 10 ** (editor.CEILING_DB / 20) + 1e-3
    dlg.save_button.invoke()
    wait_idle(app, dlg)
    assert dlg.closed and isinstance(dlg.result, Path) and dlg.result.is_file()


def test_effects_come_back_and_break_while_open(app, audio, monkeypatch):
    pump(app, 0.3)
    app.fx_ok = False
    dlg = open_editor(app)
    assert str(dlg.effect_box.cget("state")) == "disabled"
    app.fx_ok = True  # la vérification de fond vient de finir
    wait_for(app, lambda: str(dlg.effect_box.cget("state")) == "readonly",
             what="les effets de nouveau proposés")
    choose_effect(app, dlg, "Voix : Voix doublée")
    # scipy casse en plein calcul : FxError, puis fx.available() répond non
    state = {"ok": True}

    def broken(*a, **k):
        state["ok"] = False
        raise fx.FxError("Les effets ne sont pas disponibles sur ce PC.")

    monkeypatch.setattr(fx, "apply_voice_style", broken)
    monkeypatch.setattr(fx, "available", lambda load=False: state["ok"])
    dlg.play_button.invoke()
    wait_idle(app, dlg)
    assert dlg.status.text == "Les effets ne sont pas disponibles sur ce PC."
    assert str(dlg.effect_box.cget("state")) == "disabled" and dlg.effect_var.get() == "Aucun effet"
    dlg.close()


# ---------------------------------------------------------------- travail de fond
class SlowFx:
    """Faux effet qui attend qu'on le libère (pour agir pendant le calcul)."""

    def __init__(self, monkeypatch) -> None:
        self.started = threading.Event()
        self.release = threading.Event()
        monkeypatch.setattr(fx, "apply_voice_style", self)

    def __call__(self, x, sr, key, amount=0.5, seed=0):
        self.started.set()
        self.release.wait(10)
        return np.asarray(x, np.float32), int(sr)


def test_stop_during_computation_cancels_the_listening(app, audio, monkeypatch):
    slow = SlowFx(monkeypatch)
    dlg = open_editor(app)
    choose_effect(app, dlg, "Voix : Radio du char")
    dlg.play_button.invoke()
    assert slow.started.wait(5)
    pump(app, 0.1)
    assert dlg.busy and not disabled(dlg.stop_button)
    # pendant le calcul l'interface répond : on peut encore bouger les réglages
    dlg.volume_var.set(0.8)
    dlg.stop_button.invoke()
    slow.release.set()
    wait_idle(app, dlg)
    assert audio.previews == [] and not dlg.playing and dlg.status.kind == "info"
    assert not disabled(dlg.play_button)
    dlg.close()


class KeyedSlowFx:
    """Faux effet lent dont le résultat dépend du style (pour savoir lequel on entend)."""

    GAIN = {"radio": 0.5, "megaphone": 0.25}

    def __init__(self, monkeypatch) -> None:
        self.calls: list[str] = []
        self.started = threading.Event()
        self.release = threading.Event()
        monkeypatch.setattr(fx, "apply_voice_style", self)

    def __call__(self, x, sr, key, amount=0.5, seed=0):
        self.calls.append(key)
        self.started.set()
        self.release.wait(10)
        return np.asarray(x, np.float32) * self.GAIN.get(key, 1.0), int(sr)


def test_effect_changed_during_computation_plays_the_new_one(app, audio, monkeypatch):
    slow = KeyedSlowFx(monkeypatch)
    dlg = open_editor(app, voice(1.0, 0, 0, level=0.4))
    dlg.level_var.set(False)  # sans mise au niveau : on reconnaît chaque effet à sa force
    choose_effect(app, dlg, "Voix : Radio du char")
    dlg.play_button.invoke()
    assert slow.started.wait(5)
    choose_effect(app, dlg, "Voix : Mégaphone")
    pump(app, 0.2)
    assert dlg.busy and dlg.status.kind == "busy" and "changé un réglage" in dlg.status.text
    slow.release.set()
    wait_idle(app, dlg)
    assert slow.calls == ["radio", "megaphone"]
    assert len(audio.previews) == 1  # l'ancien réglage n'a jamais été joué
    x, _ = audio.previews[0]
    assert float(np.max(np.abs(x))) == pytest.approx(0.4 * 0.25, rel=0.05)
    assert dlg.playing and dlg.status.text.startswith("Tu écoutes ce qui sera enregistré")
    # ce qu'on a entendu est bien ce qui s'enregistre : pas de nouveau calcul
    dlg.stop_button.invoke()
    dlg.save_button.invoke()
    wait_idle(app, dlg)
    assert slow.calls == ["radio", "megaphone"]
    y, _ = sf.read(str(dlg.result), dtype="float32")
    assert len(y) == len(x) and np.max(np.abs(y - x)) < 2e-4


def test_volume_changed_during_computation_reuses_the_effect(app, audio, monkeypatch):
    slow = KeyedSlowFx(monkeypatch)
    dlg = open_editor(app, voice(1.0, 0, 0, level=0.4))
    dlg.level_var.set(False)
    choose_effect(app, dlg, "Voix : Radio du char")
    dlg.play_button.invoke()
    assert slow.started.wait(5)
    dlg.volume_var.set(0.5)
    pump(app, 0.2)
    slow.release.set()
    wait_idle(app, dlg)
    assert slow.calls == ["radio"]  # l'effet calculé sert encore
    assert len(audio.previews) == 1
    assert float(np.max(np.abs(audio.previews[0][0]))) == pytest.approx(0.4 * 0.5 * 0.5, rel=0.05)
    dlg.close()


def test_stop_wins_over_a_pending_relaunch(app, audio, monkeypatch):
    slow = KeyedSlowFx(monkeypatch)
    dlg = open_editor(app)
    choose_effect(app, dlg, "Voix : Radio du char")
    dlg.play_button.invoke()
    assert slow.started.wait(5)
    choose_effect(app, dlg, "Voix : Mégaphone")
    pump(app, 0.2)  # la relance est prévue…
    dlg.stop_button.invoke()  # … mais le joueur arrête
    slow.release.set()
    wait_idle(app, dlg)
    assert slow.calls == ["radio"] and audio.previews == [] and not dlg.playing
    assert dlg.status.kind == "info"
    dlg.close()


def test_failure_with_old_settings_retries_with_the_new_ones(app, audio, monkeypatch):
    started, release = threading.Event(), threading.Event()
    calls: list[str] = []

    def style(x, sr, key, amount=0.5, seed=0):
        calls.append(key)
        if key == "radio":
            started.set()
            release.wait(10)
            raise fx.FxError("Ce réglage ne marche pas.")
        return np.asarray(x, np.float32), int(sr)

    monkeypatch.setattr(fx, "apply_voice_style", style)
    dlg = open_editor(app)
    choose_effect(app, dlg, "Voix : Radio du char")
    dlg.play_button.invoke()
    assert started.wait(5)
    choose_effect(app, dlg, "Voix : Mégaphone")
    pump(app, 0.2)
    release.set()
    wait_idle(app, dlg)
    assert calls == ["radio", "megaphone"] and dlg.playing and dlg.status.kind == "ok"
    dlg.close()


def test_cancel_during_computation_closes_cleanly(app, audio, monkeypatch):
    slow = SlowFx(monkeypatch)
    dlg = open_editor(app)
    choose_effect(app, dlg, "Voix : Radio du char")
    dlg.play_button.invoke()
    assert slow.started.wait(5)
    widgets.Dialog.auto = lambda d: d.close(True)  # « Fermer sans enregistrer »
    dlg.cancel_button.invoke()
    pump(app, 0.2)
    assert dlg.closed
    slow.release.set()
    end = time.monotonic() + 10
    while app._bg_threads and time.monotonic() < end:
        pump(app, 0.05)
    pump(app, 0.2)
    assert audio.previews == [] and not audio.playing  # rien ne joue après la fermeture
    assert app.engine.library.entries() == []


def test_closing_while_playing_stops_the_sound(app, audio):
    dlg = open_editor(app)
    dlg.play_button.invoke()
    wait_idle(app, dlg)
    assert audio.playing
    dlg.close()
    assert not audio.playing and audio.stops >= 1
    pump(app, 0.3)  # plus aucune minuterie de la fenêtre ne sonne


def test_app_closes_while_the_editor_computes(tmp_path, monkeypatch):
    a = app_mod.App(tmp_path, network=False, listen=False, strict_threads=True)
    a.geometry("+0+0")
    pump(a, 0.3)
    stops: list[int] = []
    monkeypatch.setattr(a.engine.audio, "preview", lambda *args, **k: pytest.fail("écoute après fermeture"))
    monkeypatch.setattr(a.engine.audio, "stop_preview", lambda: stops.append(1))
    slow = SlowFx(monkeypatch)
    dlg = a.open_editor(voice(), SR, name="Tir")
    pump(a, 0.2)
    choose_effect(a, dlg, "Voix : Radio du char")
    dlg.play_button.invoke()
    assert slow.started.wait(5)
    end = time.monotonic() + 60
    while len(a._bg_threads) > 1 and time.monotonic() < end:  # fils de fond du démarrage
        pump(a, 0.05)
    threading.Timer(0.4, slow.release.set).start()
    errors, violations = list(a.errors), list(a.thread_violations)
    a.close()  # ne plante pas, n'attend pas indéfiniment
    assert a.live_threads() == [] and errors == [] and violations == []
    assert dlg.closed


def test_app_closes_while_the_editor_plays(tmp_path, monkeypatch):
    a = app_mod.App(tmp_path, network=False, listen=False, strict_threads=True)
    a.geometry("+0+0")
    pump(a, 0.3)
    fake = FakeAudio()
    monkeypatch.setattr(a.engine.audio, "preview", fake.preview)
    monkeypatch.setattr(a.engine.audio, "stop_preview", fake.stop_preview)
    dlg = a.open_editor(voice(), SR)
    pump(a, 0.2)
    dlg.play_button.invoke()
    wait_idle(a, dlg)
    assert dlg.playing
    end = time.monotonic() + 60
    while a._bg_threads and time.monotonic() < end:
        pump(a, 0.05)
    errors, violations = list(a.errors), list(a.thread_violations)
    a.close()
    assert a.live_threads() == [] and errors == [] and violations == []
    assert dlg.closed and fake.stops >= 1


def test_sound_is_written_off_the_main_thread(app, audio, monkeypatch):
    lib = app.engine.library
    real_add, real_remove = lib.add_array, lib.remove
    where: list[str] = []

    def add(*a, **k):
        where.append("add:" + threading.current_thread().name)
        return real_add(*a, **k)

    def remove(*a, **k):
        where.append("remove:" + threading.current_thread().name)
        return real_remove(*a, **k)

    old = existing(app)
    monkeypatch.setattr(lib, "add_array", add)
    monkeypatch.setattr(lib, "remove", remove)
    edited = open_editor(app, voice(0.5), name="Rechargez", nation="usa", source_path=old)
    widgets.Dialog.auto = lambda dlg: dlg.replace_button.invoke()
    edited.save_button.invoke()
    wait_idle(app, edited)
    main = threading.main_thread().name
    assert [w.split(":")[0] for w in where] == ["add", "remove"]
    assert all(w.split(":", 1)[1] != main for w in where)
    assert edited.closed and edited.result == old and len(lib.trash()) == 1


def test_app_closes_while_saving_still_writes_the_sound(tmp_path, monkeypatch):
    a = app_mod.App(tmp_path, network=False, listen=False, strict_threads=True)
    a.geometry("+0+0")
    pump(a, 0.3)
    slow = SlowFx(monkeypatch)
    dlg = a.open_editor(voice(), SR, name="Pas perdu", nation="usa")
    pump(a, 0.2)
    choose_effect(a, dlg, "Voix : Radio du char")
    dlg.save_button.invoke()
    assert slow.started.wait(5)
    end = time.monotonic() + 60
    while len(a._bg_threads) > 1 and time.monotonic() < end:  # fils de fond du démarrage
        pump(a, 0.05)
    threading.Timer(0.3, slow.release.set).start()
    errors, violations = list(a.errors), list(a.thread_violations)
    a.close()  # l'appli attend le fil d'écriture
    assert a.live_threads() == [] and errors == [] and violations == []
    assert (a.cfg.sounds_path / "usa" / "reload" / "Pas perdu.wav").is_file()


def test_closed_window_can_be_cleaned_up_from_another_thread(app, audio, monkeypatch):
    """Le ménage de Python peut tomber dans un autre fil : il ne doit alors plus toucher à Tk."""
    seen: list = []
    monkeypatch.setattr(sys, "unraisablehook", lambda info: seen.append(repr(info.exc_value)))
    gc.collect()
    dlg = open_editor(app)
    dlg.volume_var.set(0.8)
    dlg.play_button.invoke()
    wait_idle(app, dlg)
    dlg.close()
    pump(app, 0.1)
    gone = weakref.ref(dlg)
    del dlg
    worker = threading.Thread(target=gc.collect)
    worker.start()
    worker.join(10)
    pump(app, 0.1)
    assert gone() is None and seen == []


def test_thirty_seconds_do_not_freeze_the_window(app, audio):
    """Vrai effet sur 30 s : l'interface continue de tourner pendant le calcul."""
    if not fx.available(load=True):
        pytest.skip("effets indisponibles ici")
    long = np.tile(voice(2.6, lead=0.2, tail=0.2), 10)[: 30 * SR]
    t0 = time.perf_counter()
    dlg = open_editor(app, long)
    assert time.perf_counter() - t0 < 1.5  # l'ouverture (0,2 s d'attente comprise)
    choose_effect(app, dlg, "Voix : Radio du char")
    dlg.play_button.invoke()
    worst, last = 0.0, time.perf_counter()
    end = time.monotonic() + 60
    while dlg.busy and time.monotonic() < end:
        app.update()
        now = time.perf_counter()
        worst, last = max(worst, now - last), now
        time.sleep(0.005)
    assert not dlg.busy and dlg.status.kind == "ok", dlg.status.text
    assert worst < 0.5, f"interface figée {worst:.2f} s"
    x, sr = audio.previews[-1]
    assert sr == fx.SR and 27 < len(x) / sr < 31
    dlg.close()


# ---------------------------------------------------------------- enregistrer
def test_save_new_sound(app, audio):
    events: list = []
    app.pages["home"].on_event = lambda kind, payload: events.append(kind)  # type: ignore[method-assign]
    saved: list[Path] = []
    dlg = open_editor(app, voice(1.0, lead=0.5, tail=0.6, level=0.05), on_saved=saved.append)
    dlg.trim_button.invoke()
    dlg.name_var.set("Obus en place")
    dlg.nation_var.set("Allemagne")
    dlg.use_buttons["ready"].invoke()
    dlg.save_button.invoke()
    assert disabled(dlg.save_button)
    wait_idle(app, dlg)
    folder = app.cfg.sounds_path / "germany" / "ready"
    assert dlg.closed and dlg.result == folder / "Obus en place.wav"
    assert saved == [dlg.result] and files_in(folder) == ["Obus en place.wav"]
    assert "library" in events
    x, sr = sf.read(str(dlg.result), dtype="float32")
    assert sr == fx.SR and x.ndim == 1
    assert len(x) / sr == pytest.approx(1.06, abs=0.08)  # la partie gardée seulement
    assert 0.1 < float(np.max(np.abs(x))) <= 10 ** (editor.CEILING_DB / 20) + 1e-3  # au bon niveau
    assert any("Obus en place" in t and "Allemagne" in t for t in toasts(app))
    entry = app.engine.library.entry(dlg.result)
    assert (entry.nation, entry.event, entry.enabled) == ("germany", "ready", True)
    assert audio.previews == []
    assert app.cfg["pads"] == []


def test_save_what_was_heard(app, audio, fast_fx):
    dlg = open_editor(app)
    choose_effect(app, dlg, "Scène : Alerte !")
    dlg.volume_var.set(0.7)
    dlg.play_button.invoke()
    wait_idle(app, dlg)
    heard, heard_sr = audio.previews[-1]
    dlg.stop_button.invoke()
    dlg.save_button.invoke()
    wait_idle(app, dlg)
    assert len(fast_fx) == 1  # l'effet n'est pas recalculé pour enregistrer
    x, sr = sf.read(str(dlg.result), dtype="float32")
    assert sr == heard_sr and len(x) == len(heard)
    assert np.max(np.abs(x - heard)) < 2e-4  # au pas du wav 16 bits près


def test_save_needs_a_name(app, audio):
    dlg = open_editor(app, name="Tir")
    for bad in ("", "   ", "..."):
        dlg.name_var.set(bad)
        dlg.save_button.invoke()
        pump(app, 0.05)
        assert not dlg.busy and not dlg.closed
        assert dlg.status.kind == "error" and "nom" in dlg.status.text
    assert app.engine.library.entries() == []
    dlg.close()


def test_save_never_overwrites_a_same_name(app, audio):
    lib = app.engine.library
    first = lib.add_array(voice(), SR, "usa", "reload", "Tir")
    before = first.read_bytes()
    dlg = open_editor(app, voice(0.5), name="Tir", nation="usa")
    dlg.save_button.invoke()
    wait_idle(app, dlg)
    assert dlg.result == first.with_name("Tir_2.wav")
    assert first.read_bytes() == before
    assert files_in(first.parent) == ["Tir.wav", "Tir_2.wav"]


def test_save_as_soundboard_button_creates_the_pad(app, audio):
    rebinds: list[int] = []
    real = app.rebind_inputs
    app.rebind_inputs = lambda: rebinds.append(1) or real()  # type: ignore[method-assign]
    dlg = open_editor(app, name="Rire du chef")
    dlg.use_buttons["pad"].invoke()
    dlg.save_button.invoke()
    wait_idle(app, dlg)
    path = app.cfg.pads_path / "Rire du chef.wav"
    assert dlg.result == path and path.is_file()
    pads = app.cfg["pads"]
    assert len(pads) == 1 and pads[0]["label"] == "Rire du chef"
    assert pads[0]["file"] == "pads/Rire du chef.wav" and pads[0]["key"] == ""
    assert app.engine.pad_path(pads[0]) == path
    assert rebinds == [1]
    assert any("Boutons" in t for t in toasts(app))
    pump(app, 0.7)  # sauvegarde différée des réglages
    stored = json.loads((app.base / "config.json").read_text(encoding="utf-8"))
    assert [p["label"] for p in stored["pads"]] == ["Rire du chef"]


def test_library_error_on_save_is_shown(app, audio, monkeypatch):
    def full(*a, **k):
        raise LibraryError("Impossible d'enregistrer le son (disque plein).")

    monkeypatch.setattr(app.engine.library, "add_array", full)
    saved: list = []
    dlg = open_editor(app, on_saved=saved.append)
    dlg.save_button.invoke()
    wait_idle(app, dlg)
    assert not dlg.closed and saved == []
    assert dlg.status.kind == "error"
    assert dlg.status.text == "Impossible d'enregistrer le son (disque plein)."
    assert not disabled(dlg.save_button)
    dlg.close()


def test_pad_trouble_after_writing_still_closes(app, audio, monkeypatch):
    monkeypatch.setattr(app.cfg, "add_pad", lambda *a, **k: 1 / 0)
    dlg = open_editor(app, name="Rire", nation="pads")
    dlg.save_button.invoke()
    wait_idle(app, dlg)
    assert dlg.closed and dlg.result.is_file()  # pas de deuxième enregistrement en double
    assert any("Son enregistré" in t and "bouton n'a pas pu" in t for t in toasts(app))


def test_job_that_cannot_start_does_not_block_the_window(app, audio, monkeypatch):
    dlg = open_editor(app)
    real = app.run_bg
    monkeypatch.setattr(app, "run_bg", lambda *a, **k: 1 / 0)
    dlg.play_button.invoke()
    assert dlg.status.kind == "error" and not dlg.busy and not disabled(dlg.play_button)
    monkeypatch.setattr(app, "run_bg", real)
    dlg.play_button.invoke()
    wait_idle(app, dlg)
    assert dlg.playing
    dlg.close()


def test_on_saved_that_fails_does_not_lose_the_sound(app, audio):
    dlg = open_editor(app, name="Tir", on_saved=lambda path: 1 / 0)
    dlg.save_button.invoke()
    wait_idle(app, dlg)
    assert dlg.closed and dlg.result.is_file()
    assert any("Son enregistré" in t for t in toasts(app))


# ---------------------------------------------------------------- modifier un son existant
def existing(app, name: str = "Rechargez", nation: str = "usa") -> Path:
    return app.engine.library.add_array(voice(1.0, level=0.4), SR, nation, "reload", name)


def test_existing_sound_replace_sends_old_to_trash(app, audio):
    lib = app.engine.library
    old = existing(app)
    old_bytes = old.read_bytes()
    pad = app.cfg.add_pad(label="Vieux", file=app.cfg.pad_file(old))
    asked: list = []

    def answer(dlg):
        asked.append(dlg.title())
        assert dlg.replace_button.cget("text") == "Remplacer ce son"
        assert dlg.both_button.cget("text") == "Garder les deux"
        dlg.replace_button.invoke()

    edited = open_editor(app, voice(0.5), name="Rechargez", nation="usa", source_path=old)
    assert edited.source == old
    widgets.Dialog.auto = answer
    edited.save_button.invoke()
    wait_idle(app, edited)
    assert asked == ["Tu modifies un son qui existe déjà"]
    assert edited.closed and edited.result == old  # le nouveau a repris le nom
    assert files_in(old.parent) == ["Rechargez.wav"] and old.read_bytes() != old_bytes
    trash = lib.trash()
    assert len(trash) == 1 and trash[0].read_bytes() == old_bytes  # l'ancien est récupérable
    assert pad["file"] == "usa/reload/Rechargez.wav" and len(app.cfg["pads"]) == 1
    assert any("corbeille" in t for t in toasts(app))


def test_existing_sound_keep_both(app, audio):
    lib = app.engine.library
    old = existing(app)
    old_bytes = old.read_bytes()
    edited = open_editor(app, voice(0.5), name="Rechargez", nation="usa", source_path=old)
    widgets.Dialog.auto = lambda dlg: dlg.both_button.invoke()
    edited.save_button.invoke()
    wait_idle(app, edited)
    assert edited.closed and edited.result == old.with_name("Rechargez_2.wav")
    assert old.read_bytes() == old_bytes and lib.trash() == []
    assert files_in(old.parent) == ["Rechargez.wav", "Rechargez_2.wav"]


def test_existing_sound_question_cancelled_saves_nothing(app, audio):
    old = existing(app)
    old_bytes = old.read_bytes()
    edited = open_editor(app, voice(0.5), name="Rechargez", nation="usa", source_path=old)
    widgets.Dialog.auto = lambda dlg: dlg.cancel()
    edited.save_button.invoke()
    pump(app, 0.3)
    assert not edited.closed and not edited.busy
    assert files_in(old.parent) == ["Rechargez.wav"] and old.read_bytes() == old_bytes
    assert not disabled(edited.save_button)
    widgets.Dialog.auto = None
    edited.close()


def test_replace_with_new_name_and_place(app, audio):
    lib = app.engine.library
    old = existing(app)
    edited = open_editor(app, voice(0.5), name="Rechargez", nation="usa", source_path=old)
    edited.name_var.set("Feu")
    edited.nation_var.set("France")
    widgets.Dialog.auto = lambda dlg: dlg.replace_button.invoke()
    edited.save_button.invoke()
    wait_idle(app, edited)
    assert edited.result == app.cfg.sounds_path / "france" / "reload" / "Feu.wav"
    assert files_in(old.parent) == [] and len(lib.trash()) == 1


def test_replace_keeps_suffix_when_name_still_taken(app, audio):
    old = existing(app, "Rechargez")
    other = existing(app, "Feu")
    other_bytes = other.read_bytes()
    edited = open_editor(app, voice(0.5), name="Rechargez", nation="usa", source_path=old)
    edited.name_var.set("Feu")  # nom d'un AUTRE son : il ne doit pas être écrasé
    widgets.Dialog.auto = lambda dlg: dlg.replace_button.invoke()
    edited.save_button.invoke()
    wait_idle(app, edited)
    assert edited.result == other.with_name("Feu_2.wav")
    assert other.read_bytes() == other_bytes
    assert files_in(old.parent) == ["Feu.wav", "Feu_2.wav"]


def test_replace_a_pad_sound_keeps_its_button(app, audio):
    lib = app.engine.library
    old = lib.add_array(voice(), SR, "pads", "", "Rire")
    pad = app.cfg.add_pad(label="Rire", file=app.cfg.pad_file(old), key="num1")
    edited = open_editor(app, voice(0.5), name="Rire", nation="pads", source_path=old)
    widgets.Dialog.auto = lambda dlg: dlg.replace_button.invoke()
    edited.save_button.invoke()
    wait_idle(app, edited)
    assert edited.result == old and len(lib.trash()) == 1
    assert app.cfg["pads"] == [pad] and pad["file"] == "pads/Rire.wav" and pad["key"] == "num1"


def test_replace_a_github_sound_keeps_its_name(app, audio):
    """« Remplacer » une voix toute prête : l'ancienne part à la corbeille (et ne reviendra
    pas), la nouvelle garde le même nom (pas « Rechargez_2 »)."""
    lib = app.engine.library
    old = existing(app)
    before = old.read_bytes()
    (app.cfg.sounds_path / ".github_sync.json").write_text(
        json.dumps({"usa/reload/Rechargez.wav": "abc"}), encoding="utf-8")
    assert lib.source_of(old) == "github"
    edited = open_editor(app, voice(0.5), name="Rechargez", nation="usa", source_path=old)
    widgets.Dialog.auto = lambda dlg: dlg.replace_button.invoke()
    edited.save_button.invoke()
    wait_idle(app, edited)
    assert edited.result == old and old.read_bytes() != before
    assert [p.read_bytes() for p in lib.trash()] == [before]
    assert "usa/reload/Rechargez.wav" in library_mod.read_refused(app.cfg.sounds_path)
    assert lib.source_of(old) == "local"  # (la version modifiée est à toi)
    assert any("corbeille" in t for t in toasts(app))
    assert not any("GitHub" in t or "désactivé" in t for t in toasts(app))


def test_replace_when_old_cannot_be_removed(app, audio, monkeypatch):
    lib = app.engine.library
    old = existing(app)
    pad = app.cfg.add_pad(label="Vieux", file=app.cfg.pad_file(old))

    def locked(path):
        raise LibraryError("Impossible de déplacer le son (fichier utilisé).")

    monkeypatch.setattr(lib, "remove", locked)
    edited = open_editor(app, voice(0.5), name="Rechargez", nation="usa", source_path=old)
    widgets.Dialog.auto = lambda dlg: dlg.replace_button.invoke()
    edited.save_button.invoke()
    wait_idle(app, edited)
    assert edited.closed and edited.result == old.with_name("Rechargez_2.wav")  # rien n'est perdu
    assert old.is_file() and pad["file"] == "usa/reload/Rechargez.wav"
    assert any("resté à sa place" in t and "fichier utilisé" in t for t in toasts(app))


@pytest.mark.parametrize("rename", [False, True])
def test_replace_when_old_vanished_keeps_the_new_sound(app, audio, rename):
    """L'ancien fichier a disparu pendant l'édition : le nouveau ne part pas à la corbeille."""
    lib = app.engine.library
    old = existing(app)
    pad = app.cfg.add_pad(label="Vieux", file=app.cfg.pad_file(old))
    edited = open_editor(app, voice(0.5), name="Rechargez", nation="usa", source_path=old)
    old.unlink()  # effacé hors de l'appli, ou retiré par la synchro
    if rename:
        edited.name_var.set("Feu")
    widgets.Dialog.auto = lambda dlg: dlg.replace_button.invoke()
    edited.save_button.invoke()
    wait_idle(app, edited)
    wanted = old.with_name("Feu.wav" if rename else "Rechargez.wav")
    assert edited.closed and edited.result == wanted and wanted.is_file()
    assert files_in(old.parent) == [wanted.name] and lib.trash() == []
    assert pad["file"] == f"usa/reload/{wanted.name}"  # le bouton joue le nouveau son
    last = toasts(app)[-1]
    assert "n'était déjà plus là" in last and "corbeille" not in last


def test_source_outside_the_library_is_a_new_sound(app, audio, tmp_path):
    capture = app.cfg.captures_path / "capture.wav"
    capture.parent.mkdir(parents=True, exist_ok=True)
    clips.save_clip(capture, voice(), SR)
    asked: list = []
    edited = open_editor(app, voice(), name="Capture", source_path=capture)
    assert edited.source is None
    widgets.Dialog.auto = answer(asked, "stay")  # jamais bloqué par une question
    edited.save_button.invoke()
    wait_idle(app, edited)
    assert edited.closed and asked == [] and capture.is_file()  # la capture n'est pas touchée


# ---------------------------------------------------------------- annuler
@pytest.mark.parametrize("change", ["volume", "name", "selection", "effect", "place", "level"])
def test_cancel_asks_before_dropping_changes(app, audio, change):
    dlg = open_editor(app, name="Tir")
    if change == "volume":
        dlg.volume_var.set(0.6)
    elif change == "name":
        dlg.name_var.set("Autre nom")
    elif change == "selection":
        dlg.wave.set_selection(0.2, 1.0)
    elif change == "effect":
        choose_effect(app, dlg, "Voix : Mégaphone")
    elif change == "place":
        dlg.use_buttons["pad"].invoke()
    else:
        dlg.level_var.set(False)
    assert dlg.changed()
    asked: list[str] = []
    buttons: list[tuple[str, str]] = []

    def stay(question):
        asked.append(question.title())
        buttons.append((question.cancel_button.cget("text"), question.ok_button.cget("text")))
        question.cancel()

    widgets.Dialog.auto = stay
    dlg.cancel_button.invoke()
    pump(app, 0.15)
    assert asked == ["Fermer sans enregistrer ?"] and not dlg.closed
    # le bouton sûr dit ce qu'il fait (« Continuer » pouvait se lire « continuer à fermer »)
    assert buttons == [("Revenir à l'éditeur", "Fermer sans enregistrer")]
    dlg.focus_force()
    dlg.update()
    dlg.event_generate("<Escape>")  # Échap pose la même question
    pump(app, 0.15)
    assert len(asked) == 2 and not dlg.closed
    widgets.Dialog.auto = lambda question: question.ok_button.invoke()
    dlg.cancel_button.invoke()
    pump(app, 0.15)
    assert dlg.closed and dlg.result is None
    assert app.engine.library.entries() == [] and app.cfg["pads"] == []


def test_always_confirm_for_a_sound_that_exists_nowhere_else(app, audio):
    dlg = open_editor(app, name="Ma voix")
    dlg.always_confirm = True
    asked: list = []
    widgets.Dialog.auto = lambda q: (asked.append(q), q.cancel())
    dlg.cancel_button.invoke()
    pump(app, 0.15)
    assert len(asked) == 1 and not dlg.closed
    widgets.Dialog.auto = None
    dlg.close()


def test_fresh_recording_is_never_dropped_without_a_question(app, audio):
    """Le même appel que « Enregistrer ma voix » (record.py) : Échap, croix et Annuler demandent."""
    clip = voice(1.0, 0.05, 0.05)
    dlg = app.open_editor(clip, SR, name="Ma voix 1", nation="france", event="reload", on_saved=None)
    pump(app, 0.2)
    assert not dlg.changed() and dlg.always_confirm
    asked: list = []
    widgets.Dialog.auto = answer(asked, "stay")
    dlg.focus_force()
    dlg.update()
    dlg.event_generate("<Escape>")
    pump(app, 0.15)
    dlg.tk.call(dlg.protocol("WM_DELETE_WINDOW"))  # la croix de la fenêtre
    pump(app, 0.15)
    dlg.cancel_button.invoke()
    pump(app, 0.15)
    assert [title for title, _ in asked] == ["Fermer sans enregistrer ?"] * 3
    assert all("pas encore dans tes sons" in text for _, text in asked)
    # le bouton sûr dit ce qu'il fait, et la phrase cite ce même bouton
    assert all("« Revenir à l'éditeur » puis sur « Enregistrer »" in text for _, text in asked)
    assert all("Continuer" not in text for _, text in asked)
    assert not dlg.closed and app.engine.library.entries() == []
    widgets.Dialog.auto = answer(asked, "ok")
    dlg.focus_force()
    dlg.update()
    dlg.event_generate("<Escape>")
    pump(app, 0.15)
    assert len(asked) == 4 and dlg.closed and dlg.result is None


def test_unchanged_library_sound_closes_without_question(app, audio):
    old = existing(app)
    dlg = open_editor(app, voice(0.5), name="Rechargez", nation="usa", source_path=old)
    assert dlg.always_confirm is False
    asked: list = []
    widgets.Dialog.auto = answer(asked, "stay")
    dlg.cancel_button.invoke()
    pump(app, 0.15)
    assert dlg.closed and asked == []


def test_cancel_waits_for_a_running_save(app, audio, monkeypatch):
    slow = SlowFx(monkeypatch)
    dlg = open_editor(app, name="Tir")
    choose_effect(app, dlg, "Voix : Radio du char")
    dlg.save_button.invoke()
    assert slow.started.wait(5)
    asked: list = []
    widgets.Dialog.auto = answer(asked, "stay")  # jamais bloqué par une question
    dlg.cancel_button.invoke()  # l'enregistrement est parti : on ne le coupe pas en route
    pump(app, 0.1)
    assert not dlg.closed and asked == [] and dlg.status.kind == "busy"
    assert disabled(dlg.name_entry)
    slow.release.set()
    wait_idle(app, dlg)
    assert dlg.closed and dlg.result.is_file()


# ---------------------------------------------------------------- son vide
@pytest.mark.parametrize("x, sr", [(np.zeros(0, np.float32), SR), (None, SR), (voice(), 0),
                                   ("pas un son", SR)])
def test_empty_or_invalid_sound(app, audio, x, sr):
    import wt_soundboard.ui.dialogs.editor as editor_mod

    dlg = editor_mod.open_editor(app, x, sr, name="Vide", nation="usa")
    pump(app, 0.2)
    assert dlg.broken and dlg.status.kind == "error" and "vide" in dlg.status.text
    for button in (dlg.play_button, dlg.stop_button, dlg.trim_button, dlg.all_button,
                   dlg.save_button, dlg.effect_button):
        assert disabled(button)
        button.invoke()  # sans effet, sans erreur
    assert not disabled(dlg.cancel_button)
    asked: list = []
    widgets.Dialog.auto = answer(asked, "stay")  # jamais bloqué par une question
    dlg.cancel_button.invoke()
    pump(app, 0.1)
    assert dlg.closed and asked == [] and audio.previews == []


# ---------------------------------------------------------------- calcul seul (sans fenêtre)
def test_render_uses_one_level_rule():
    loud, quiet = voice(1.0, 0, 0, level=0.9), voice(1.0, 0, 0, level=0.01)
    s = editor.Settings(0.0, 1.0)
    outs = [editor.render(x, SR, s) for x in (loud, quiet)]
    assert all(sr == fx.SR for _, sr in outs)
    rms = [float(np.sqrt(np.mean(y ** 2))) for y, _ in outs]
    assert rms[0] == pytest.approx(rms[1], rel=0.05)  # même force à l'arrivée
    # sans les effets : secours clips.normalize, fréquence d'origine, même plafond de crête
    y, sr = editor.render(quiet, SR, editor.Settings(0.0, 1.0, use_fx=False))
    assert sr == SR and float(np.max(np.abs(y))) <= 10 ** (editor.CEILING_DB / 20) + 1e-3
    # volume poussé au maximum : jamais au-dessus de 1
    y, _ = editor.render(loud, SR, editor.Settings(0.0, 1.0, level=False, volume=2.0))
    assert 0.9 < float(np.max(np.abs(y))) <= 1.0 and y.dtype == np.float32
    y, _ = editor.render(loud, SR, editor.Settings(0.0, 1.0, volume=2.0))
    assert float(np.max(np.abs(y))) <= 1.0
    y, _ = editor.render(loud, SR, editor.Settings(0.0, 1.0, level=False, volume=0.0))
    assert float(np.max(np.abs(y))) == 0.0
    with pytest.raises(clips.ClipError):
        editor.render(loud, SR, editor.Settings(5.0, 5.0))


def test_render_falls_back_when_fx_breaks(monkeypatch):
    def broken(*a, **k):
        raise fx.FxError("Les effets ne sont pas disponibles sur ce PC.")

    monkeypatch.setattr(fx, "normalize", broken)
    y, sr = editor.render(voice(1.0, 0, 0, level=0.01), SR, editor.Settings(0.0, 1.0))
    assert sr == SR and float(np.max(np.abs(y))) > 0.1


def test_import_stays_light():
    code = ("import sys; import wt_soundboard.ui.dialogs.editor; "
            "print(sorted(m for m in ('scipy', 'pyaudiowpatch', 'sounddevice') if m in sys.modules))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
                         cwd=str(Path(__file__).resolve().parents[1]))
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "[]"


# ---------------------------------------------------------------- audit 2 (éditeur, niveau)
def _visible_in_scroller(dlg, widget) -> bool:
    """Le widget est dans la partie visible de la zone qui défile."""
    dlg.update_idletasks()
    canvas = dlg.scroller.canvas
    top, bottom = canvas.winfo_rooty(), canvas.winfo_rooty() + canvas.winfo_height()
    y = widget.winfo_rooty()
    return top <= y and y + widget.winfo_height() <= bottom + 1


def test_tiny_screen_scrolls_instead_of_hiding(app, audio, monkeypatch):
    """ECRAN-1 : à 1366x768 avec « Très grande », l'éditeur passait 62 à 239 px sous la barre
    des tâches : plus de bouton « Enregistrer ». Maintenant le contenu défile : les boutons du bas
    restent visibles, et Nation, Effet et Force restent à portée de molette."""
    normal = open_editor(app)
    full = normal.winfo_reqheight()
    normal.close()
    margin = theme.px(editor.SCREEN_MARGIN)
    tiny = full + margin - theme.px(260)  # même compacte et forme d'onde au minimum, trop haute
    monkeypatch.setattr(editor.EditorDialog, "winfo_screenheight", lambda self: tiny)
    dlg = open_editor(app)
    assert dlg.compact is True and dlg.fit.scrolling is True
    assert dlg.winfo_reqheight() + margin <= tiny
    pump(app, 0.2)
    assert dlg.save_button.winfo_ismapped() and dlg.cancel_button.winfo_ismapped()
    for widget in (dlg.nation_box, dlg.amount_slider, dlg.effect_box):
        dlg.scroller.see(widget)
        assert _visible_in_scroller(dlg, widget)
    # nation pas encore choisie : « Enregistrer » montre le champ Nation (il était caché en bas)
    dlg.scroller.scroll_to_top()
    dlg.nation_var.set("")
    pump(app, 0.05)
    assert not _visible_in_scroller(dlg, dlg.nation_box)
    dlg.save_button.invoke()
    pump(app, 0.1)
    assert dlg.status.kind == "warn" and _visible_in_scroller(dlg, dlg.nation_box)
    dlg.close()


def test_normal_screen_does_not_scroll(app, audio):
    dlg = open_editor(app)
    assert dlg.fit.scrolling is False and not dlg.scroller.can_scroll()
    assert not dlg.scroller.vbar.winfo_ismapped()
    dlg.close()


def test_narrow_screen_shrinks_the_waveform(app, audio, monkeypatch):
    """La fenêtre plus large que l'écran (46 px de trop mesurés sous Windows) : la forme d'onde
    se fait moins large, la croix de la fenêtre reste dans l'écran."""
    normal = open_editor(app)
    full = normal.winfo_reqwidth()
    normal.close()
    narrow = full - theme.px(120)
    # (la zone de travail de Windows elle-même : sous Windows, elle ne vient pas de winfo_screenwidth)
    monkeypatch.setattr(widgets, "work_area", lambda _w: (0, 0, narrow, 5000))
    monkeypatch.setattr(widgets, "frame_extra", lambda _w: (0, theme.px(32)))
    dlg = open_editor(app)
    assert dlg.winfo_reqwidth() <= narrow
    assert dlg.right_card.grid_info()["row"] == 1  # « Ranger » sous « Volume et effet »
    assert dlg.save_button.winfo_ismapped()
    dlg.close()


def test_recorder_on_a_tiny_screen_scrolls(app, monkeypatch):
    """ECRAN-1 (« Enregistrer ma voix ») : passé 157 px sous la barre des tâches. Le contenu défile,
    « Annuler » reste visible."""
    from wt_soundboard.ui.dialogs import record

    def open_rec():
        rec = app.open_recorder(event="reload")
        wait_for(app, lambda: rec.state in ("idle", "nomic") and not rec._monitor_busy, 10)
        return rec

    normal = open_rec()
    full = normal.winfo_reqheight()
    normal.close(None)
    margin = theme.px(record.SCREEN_MARGIN)
    tiny = full + margin - theme.px(300)
    monkeypatch.setattr(record.RecorderDialog, "winfo_screenheight", lambda self: tiny)
    rec = open_rec()
    assert rec.compact is True and rec.fit.scrolling is True
    assert rec.winfo_reqheight() + margin <= tiny
    assert rec.cancel_button.winfo_ismapped()
    rec.close(None)
    pump(app, 0.3)


def test_scene_gets_a_random_version_and_another_one(app, audio, monkeypatch):
    """EFFETS-3 : chaque son « Coup de canon » commençait par le même tir (graine 0). Une version
    au hasard est tirée au choix de la scène ; « Autre version » en tire une autre et la fait
    entendre ; ce qui est enregistré est ce qu'on vient d'écouter."""
    seeds: list[int] = []

    def scene(x, sr, key, seed=0, intensity=1.0):
        seeds.append(seed)
        return np.concatenate([np.full(int(0.2 * sr), 0.1 * (seed + 1), np.float32),
                               np.asarray(x, np.float32)]), int(sr)

    monkeypatch.setattr(fx, "apply_scene", scene)
    monkeypatch.setattr(editor.random, "randrange", lambda n: 3)
    dlg = open_editor(app)
    choose_effect(app, dlg, "Scène : Coup de canon")
    assert dlg.seed == 3 and dlg.other_button.cget("text") == "Autre version"
    assert not disabled(dlg.other_button)
    dlg.play_button.invoke()
    wait_idle(app, dlg)
    assert seeds == [3]
    dlg.other_button.invoke()  # une autre version, écoutée tout de suite
    wait_idle(app, dlg)
    assert len(seeds) == 2 and seeds[1] != 3 and 0 <= seeds[1] < editor.SCENE_VERSIONS
    assert dlg.changed()
    heard = audio.previews[-1][0]
    dlg.save_button.invoke()
    wait_idle(app, dlg)
    assert len(seeds) == 2  # pas recalculé : c'est bien la version écoutée
    saved, _ = sf.read(str(dlg.result), dtype="float32")
    assert np.allclose(saved, heard, atol=1e-3)
    # un style de voix : pas de version, bouton grisé
    dlg2 = open_editor(app)
    choose_effect(app, dlg2, "Voix : Radio du char")
    assert dlg2.seed == 0 and disabled(dlg2.other_button)
    dlg2.close()


def test_volume_stops_at_one_and_a_half_and_warns(app, audio):
    """EFFETS-4 : au maximum (2), le son partait 6 dB plus fort que les autres, crêtes salies, sans
    rien dire. Le curseur s'arrête à 1,5 et une phrase prévient dès qu'on dépasse 100 %."""
    dlg = open_editor(app)
    assert float(dlg.volume_slider.scale.cget("to")) == pytest.approx(1.5)
    dlg.volume_var.set(2.0)
    assert dlg.settings().volume == 1.5
    pump(app, 0.3)
    assert dlg.status.kind == "warn" and dlg.status.text == editor.LOUD
    dlg.volume_var.set(1.0)
    pump(app, 0.3)
    assert dlg.status.kind == "info" and dlg.status.text == editor.HINT
    dlg.volume_var.set(1.05)  # le premier cran au-dessus de 100 % prévient déjà
    pump(app, 0.3)
    assert dlg.status.text == editor.LOUD
    dlg.close()


def test_moving_the_volume_does_not_redo_the_level(app, audio, monkeypatch):
    """EFFETS-2 : bouger le volume relançait toute la mise au bon niveau (5 à 10 s sur un long
    son). Le son mis au niveau est gardé : seul le volume est refait."""
    calls = []
    real = fx.normalize
    monkeypatch.setattr(fx, "normalize", lambda *a, **k: calls.append(1) or real(*a, **k))
    dlg = open_editor(app)
    dlg.play_button.invoke()
    wait_idle(app, dlg)
    first = audio.previews[-1][0]
    dlg.volume_var.set(0.5)
    dlg.play_button.invoke()
    wait_idle(app, dlg)
    assert len(calls) == 1
    assert np.allclose(audio.previews[-1][0], first * 0.5, atol=1e-6)
    dlg.close()


def test_long_sound_shows_that_it_is_working(app, audio, monkeypatch):
    """EDITEUR-4 : « Écouter » sur un son de plusieurs minutes, sans effet : 3 à 5 s sans aucun
    message. Au-delà de 20 s, « Je prépare le son… » et la barre d'attente."""
    release = threading.Event()
    real = editor.level

    def slow_level(*a, **k):
        release.wait(5)
        return real(*a, **k)

    monkeypatch.setattr(editor, "level", slow_level)
    x = np.tile(voice(1.0, 0.1, 0.1), 21)
    dlg = open_editor(app, x)
    dlg.play_button.invoke()
    pump(app, 0.2)
    assert dlg.busy and dlg.progress.winfo_manager()
    assert dlg.status.kind == "busy" and dlg.status.text == editor.PREPARING
    release.set()
    wait_idle(app, dlg)
    assert not dlg.progress.winfo_manager() and dlg.playing
    # un son court reste sans indicateur (trop rapide pour en avoir besoin)
    dlg.close()
    short = open_editor(app)
    short.play_button.invoke()
    assert not short._waiting
    wait_idle(app, short)
    short.close()


def test_very_long_recording_opens_on_a_piece(app, audio):
    """EDITEUR-1 : un enregistrement de 10 min s'ouvrait entier, s'écoutait (1,8 Go de mémoire),
    puis était refusé seulement à « Enregistrer ». Il s'ouvre sur les 30 premières secondes, et
    garder plus de 5 minutes est dit tout de suite (Écouter et Enregistrer grisés)."""
    rate = 8000
    x = (0.2 * np.sin(np.arange(int(301 * rate)) * 0.05)).astype(np.float32)
    dlg = open_editor(app, x, rate)
    assert dlg.wave.get_selection() == pytest.approx((0.0, 30.0), abs=0.01)
    assert dlg.status.kind == "warn" and dlg.status.text.startswith("Ton son dure 5 min 1 s : je garde")
    assert "30 premières secondes" in dlg.status.text
    assert not dlg.changed() and not disabled(dlg.save_button)
    dlg.keep_all()  # « Tout garder » : 5 min 1 s
    pump(app, 0.3)
    assert disabled(dlg.play_button) and disabled(dlg.save_button)
    assert dlg.status.kind == "warn" and dlg.status.text.startswith("Tu gardes 5 min 1 s : 5 minutes au plus")
    dlg.save()  # (ni écrit ni calculé)
    dlg.listen()
    assert not dlg.busy and audio.previews == []
    dlg.wave.set_selection(10.0, 40.0)
    pump(app, 0.3)
    assert not disabled(dlg.save_button) and dlg.status.text == editor.HINT
    dlg.save_button.invoke()
    wait_idle(app, dlg)
    assert dlg.closed and dlg.result is not None
    assert sf.info(str(dlg.result)).duration == pytest.approx(30.0, abs=0.1)


@pytest.mark.parametrize("how", ["volume", "silent part"])
def test_muted_sound_is_not_saved(app, audio, how):
    """EDITEUR-5 : volume à 0 (ou partie gardée toute silencieuse) : un son muet était rangé avec
    « Son enregistré ». La fenêtre reste ouverte et le dit."""
    dlg = open_editor(app, voice(1.0, lead=0.5, tail=0.6))
    if how == "volume":
        dlg.volume_var.set(0.0)
    else:
        dlg.wave.set_selection(1.6, 2.05)  # dans le silence de la fin
    folder = app.cfg.sounds_path / "usa" / "reload"
    dlg.save_button.invoke()
    wait_idle(app, dlg)
    assert not dlg.closed and dlg.status.kind == "error" and dlg.status.text == editor.MUTED
    assert files_in(folder) == []
    dlg.play_button.invoke()
    wait_idle(app, dlg)
    assert dlg.status.text == editor.MUTED and audio.previews == []
    dlg.close()


def test_replace_keeps_the_volume_and_the_unchecked_box(app, audio):
    """EDITEUR-2 : « Remplacer ce son » oubliait le volume réglé dans « Mes sons » (+11 dB) et la
    case décochée (le son rejouait en partie). Le remplaçant reprend les deux, et le message le dit."""
    lib = app.engine.library
    old = existing(app)
    lib.set_volume(old, 0.4)
    lib.set_enabled(old, False)
    assert lib.files("usa", "reload") == []
    widgets.Dialog.auto = None
    edited = open_editor(app, voice(0.5), name="Rechargez", nation="usa", source_path=old)
    assert edited.volume_var.get() == 1.0  # (pas deux fois : le volume reste celui de « Mes sons »)
    widgets.Dialog.auto = lambda dlg: dlg.replace_button.invoke()
    edited.save_button.invoke()
    wait_idle(app, edited)
    new = edited.result
    assert new == old and len(lib.trash()) == 1
    assert lib.volume_of(new) == pytest.approx(0.4) and lib.is_enabled(new) is False
    assert lib.files("usa", "reload") == []  # toujours pas tiré au sort en partie
    said = toasts(app)[-1]
    assert "reste décoché" in said and "40 %" in said
    # un son coché, au volume normal : rien à dire
    other = existing(app, "Feu")
    widgets.Dialog.auto = None
    edited = open_editor(app, voice(0.5), name="Feu", nation="usa", source_path=other)
    widgets.Dialog.auto = lambda dlg: dlg.replace_button.invoke()
    edited.save_button.invoke()
    wait_idle(app, edited)
    assert lib.is_enabled(edited.result) and lib.volume_of(edited.result) == 1.0
    assert "décoché" not in toasts(app)[-1] and "volume" not in toasts(app)[-1]


def test_fallback_level_gives_the_same_strength():
    """EFFETS-5 : sans les effets (scipy absent ou cassé), la règle de secours rendait les sons 3 à
    11 dB plus faibles. Elle donne maintenant à peu près la même force (mesure BS.1770)."""
    from wt_soundboard.fx import scenes

    root = Path(__file__).resolve().parents[1] / "sounds"
    for name in ("china/reload/voix_3", "uk/reload/voix_1", "italy/reload/voix_6"):
        x, rate = sf.read(str(root / f"{name}.mp3"), dtype="float32")
        quiet = x * 0.1  # un enregistrement trop faible
        normal, r1 = editor.render(quiet, rate, editor.Settings(0.0, len(x) / rate))
        backup, r2 = editor.render(quiet, rate, editor.Settings(0.0, len(x) / rate, use_fx=False))
        l1, l2 = scenes.lufs(normal, r1), scenes.lufs(backup, r2)
        assert abs(l1 - fx.TARGET_LUFS) <= 0.3
        assert abs(l2 - l1) <= 1.5, (name, l1, l2)
        assert float(np.max(np.abs(backup))) <= 10 ** (editor.CEILING_DB / 20) + 1e-4


def test_too_long_never_reads_five_minutes():
    """5 min 0,3 s s'écrivait « Tu gardes 5 min : 5 minutes au plus » : incompréhensible."""
    assert editor.too_long_text(300.3).startswith("Tu gardes 5 min 1 s : 5 minutes au plus")
    assert editor.long_open_text(300.3).startswith("Ton son dure 5 min 1 s : je garde")
    assert editor.duration_text(630.0) == "10 min 30 s" and editor.duration_text(600.2) == "10 min"


def test_muted_then_volume_up_during_the_computation_plays(app, audio, monkeypatch):
    """Volume à 0, « Écouter », puis le volume remonté pendant le calcul : l'écoute repart avec le
    nouveau volume (avant : « Ton son est muet » alors que le curseur n'était plus à 0)."""
    release = threading.Event()
    real = editor.level

    def slow_level(*a, **k):
        release.wait(5)
        return real(*a, **k)

    monkeypatch.setattr(editor, "level", slow_level)
    dlg = open_editor(app)
    dlg.volume_var.set(0.0)
    dlg.play_button.invoke()
    pump(app, 0.2)
    assert dlg.busy
    dlg.volume_var.set(1.0)
    pump(app, 0.3)
    release.set()
    wait_idle(app, dlg)
    assert len(audio.previews) == 1 and dlg.status.text != editor.MUTED
    assert float(np.max(np.abs(audio.previews[0][0]))) > 0.1
    dlg.close()


def test_listen_without_the_effect_to_compare(app, audio, fast_fx):
    """UI-PAGES-SONS-2 : « Écouter » et le bouton du bas faisaient entendre la même chose. Le bouton
    du bas fait entendre le son d'origine (sans l'effet) pour comparer ; « Écouter » et
    « Enregistrer » gardent l'effet."""
    dlg = open_editor(app)
    dlg.play_button.invoke()  # sans effet : le son d'origine
    wait_idle(app, dlg)
    original = audio.previews[-1][0]
    choose_effect(app, dlg, "Scène : Coup de canon")  # (le faux effet ajoute 0,4 s de bruit)
    seed = dlg.seed
    assert not disabled(dlg.effect_button)
    dlg.effect_button.invoke()
    wait_idle(app, dlg)
    assert fast_fx == []  # pas d'effet calculé
    assert np.allclose(audio.previews[-1][0], original)
    assert dlg.status.kind == "ok" and "sans l'effet" in dlg.status.text
    assert "sera enregistré" not in dlg.status.text
    # les réglages de l'effet sont gardés : même scène, même version, même force
    assert dlg._effect() == "scene:tir" and dlg.seed == seed and dlg.amount_var.get() == 1.0
    dlg.play_button.invoke()  # « Écouter » : avec l'effet, ce qui sera enregistré
    wait_idle(app, dlg)
    assert len(fast_fx) == 1
    heard = audio.previews[-1][0]
    assert len(heard) / SR == pytest.approx(len(original) / SR + 0.4, abs=0.03)
    assert "sera enregistré" in dlg.status.text
    dlg.effect_button.invoke()  # on recompare : toujours sans l'effet
    wait_idle(app, dlg)
    assert np.allclose(audio.previews[-1][0], original) and len(fast_fx) == 1
    dlg.save_button.invoke()  # l'enregistrement garde l'effet
    wait_idle(app, dlg)
    assert len(fast_fx) == 1  # pas recalculé : c'est ce qu'on a écouté avec « Écouter »
    saved, _ = sf.read(str(dlg.result), dtype="float32")
    assert np.allclose(saved, heard, atol=1e-3)


def test_listen_without_the_effect_follows_new_settings(app, audio, fast_fx, monkeypatch):
    """Un réglage change pendant le calcul de l'écoute sans l'effet : elle repart sans l'effet ;
    changer seulement l'effet ou la force ne la relance pas."""
    dlg = open_editor(app)
    choose_effect(app, dlg, "Voix : Radio du char")
    dlg.volume_var.set(0.5)
    dlg.effect_button.invoke()
    dlg.volume_var.set(0.8)  # pendant le calcul
    wait_idle(app, dlg)
    pump(app, 0.2)
    wait_idle(app, dlg)
    assert fast_fx == []  # jamais d'effet pour l'écoute sans l'effet
    assert "sans l'effet" in dlg.status.text
    assert dlg._final_cache[0].volume == 0.8 and dlg._final_cache[0].effect == ""
    count = len(audio.previews)
    dlg.amount_var.set(0.9)  # la force ne change rien au son d'origine
    dlg.effect_button.invoke()
    wait_idle(app, dlg)
    assert fast_fx == [] and len(audio.previews) == count + 1
    dlg.close()


def test_same_scene_clicked_again_keeps_the_version(app, audio, monkeypatch):
    """REGR-EDITEUR-BOUTONS-4 : recliquer la même scène dans la liste tirait une autre version (et
    remettait la force à fond) : le son enregistré n'était plus celui écouté."""
    draws = iter([2, 4, 5, 1])
    monkeypatch.setattr(editor.random, "randrange", lambda n: next(draws))
    dlg = open_editor(app)
    choose_effect(app, dlg, "Scène : Coup de canon")
    assert dlg.seed == 2 and dlg.amount_var.get() == 1.0
    dlg.amount_var.set(0.6)
    for _ in range(3):  # le même effet recliqué : rien ne bouge
        choose_effect(app, dlg, "Scène : Coup de canon")
        assert dlg.seed == 2 and dlg.amount_var.get() == pytest.approx(0.6)
    choose_effect(app, dlg, "Voix : Mégaphone")  # un autre effet : réglé comme d'habitude
    assert dlg.seed == 0 and dlg.amount_var.get() == 0.5
    dlg.amount_var.set(0.7)
    choose_effect(app, dlg, "Voix : Mégaphone")
    assert dlg.amount_var.get() == pytest.approx(0.7)
    choose_effect(app, dlg, "Scène : Coup de canon")  # la scène rechoisie : une version au hasard
    assert dlg.seed == 4 and dlg.amount_var.get() == 1.0
    choose_effect(app, dlg, "Aucun effet")
    choose_effect(app, dlg, "Aucun effet")
    assert dlg.seed == 0
    dlg.close()


def test_choosing_an_effect_says_how_to_hear_it(app, audio, fast_fx):
    """Le bouton du bas fait entendre le son SANS l'effet : au choix d'un effet, la ligne de
    messages dit quel bouton le fait entendre (celui d'en haut, ce qui sera enregistré)."""
    dlg = open_editor(app)
    assert dlg.status.text == editor.HINT
    choose_effect(app, dlg, "Voix : Radio du char")
    assert dlg.status.kind == "info" and dlg.status.text == editor.EFFECT_CHOSEN
    assert "« ▶ Écouter »" in editor.EFFECT_CHOSEN and dlg.play_button.cget("text") == "▶ Écouter"
    choose_effect(app, dlg, "Aucun effet")  # plus d'effet : plus de phrase sur l'effet
    assert dlg.status.text == editor.HINT
    dlg.volume_var.set(1.3)  # un avertissement n'est pas effacé par le choix d'un effet
    pump(app, 0.3)
    assert dlg.status.text == editor.LOUD
    choose_effect(app, dlg, "Scène : Coup de canon")
    assert dlg.status.text == editor.LOUD
    dlg.close()


def test_same_scene_clicked_again_saves_what_was_heard(app, audio, monkeypatch):
    """REGR-EDITEUR-BOUTONS-4, comme le joueur : écouter une scène, rouvrir la liste et recliquer
    la même, enregistrer. Le son enregistré est bien celui écouté (même version, même force)."""
    seeds: list[int] = []

    def scene(x, sr, key, seed=0, intensity=1.0):
        seeds.append(seed)
        return np.concatenate([np.full(int(0.2 * sr), 0.1 * (seed + 1) * intensity, np.float32),
                               np.asarray(x, np.float32)]), int(sr)

    monkeypatch.setattr(fx, "apply_scene", scene)
    dlg = open_editor(app)
    dlg.level_var.set(False)  # sans mise au niveau : chaque version a sa propre force
    choose_effect(app, dlg, "Scène : Coup de canon")
    dlg.amount_var.set(0.6)
    dlg.play_button.invoke()
    wait_idle(app, dlg)
    assert len(seeds) == 1
    heard = audio.previews[-1][0]
    for _ in range(8):  # (avant : une autre version 5 fois sur 6)
        choose_effect(app, dlg, "Scène : Coup de canon")
    dlg.save_button.invoke()
    wait_idle(app, dlg)
    assert len(seeds) == 1  # rien recalculé : c'est la version écoutée
    saved, _ = sf.read(str(dlg.result), dtype="float32")
    assert np.allclose(saved, heard, atol=1e-3)


def test_other_version_during_the_listening_without_the_effect(app, audio, monkeypatch, fast_fx):
    """« Autre version » cliqué pendant le calcul de l'écoute sans l'effet : on voulait entendre la
    scène, l'écoute repart avec l'effet (et la nouvelle version)."""
    started, release = threading.Event(), threading.Event()
    real = editor.apply_effect

    def slow_plain(x, sr, s):
        if not s.effect and not release.is_set():
            started.set()
            release.wait(10)
        return real(x, sr, s)

    monkeypatch.setattr(editor, "apply_effect", slow_plain)
    dlg = open_editor(app)
    choose_effect(app, dlg, "Scène : Coup de canon")
    seed = dlg.seed
    dlg.effect_button.invoke()  # sans l'effet…
    assert started.wait(5) and dlg.busy
    dlg.other_button.invoke()  # … puis une autre version pendant le calcul
    assert dlg.seed != seed
    release.set()
    wait_idle(app, dlg)
    pump(app, 0.2)
    wait_idle(app, dlg)
    assert fast_fx == [("scene", "tir", 1.0, len(dlg.x))]  # l'effet a été calculé
    assert len(audio.previews[-1][0]) / SR == pytest.approx(dlg.duration + 0.4, abs=0.03)
    assert dlg.status.kind == "ok" and "sera enregistré" in dlg.status.text
    dlg.close()
