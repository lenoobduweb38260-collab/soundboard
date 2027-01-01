"""Essais des pages « Son du jeu » et « Boutons ». À lancer avec un écran :
``xvfb-run -a pytest tests/test_ui_capture_pads.py``. Sans écran, tout le fichier est sauté.

Pas de carte son ni de Windows ici : la capture du son du PC, la lecture des sons, l'éditeur et
l'enregistreur sont remplacés par de faux objets qui notent ce qu'on leur demande (et depuis
quel fil). Chaque essai tourne avec la vérification « tkinter seulement dans le fil principal »
et finit par : aucune erreur attrapée, aucun fil encore vivant.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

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

import numpy as np  # noqa: E402

from wt_soundboard import clips  # noqa: E402
from wt_soundboard.ui import app as app_mod  # noqa: E402
from wt_soundboard.ui import widgets  # noqa: E402
from wt_soundboard.ui.pages import capture as capture_mod  # noqa: E402
from wt_soundboard.ui.pages import pads as pads_mod  # noqa: E402
from wt_soundboard.ui.theme import px  # noqa: E402

SR = 44100


# ---------------------------------------------------------------- aides
def spin(app, budget: float = 0.05) -> None:
    """Traite les événements Tk en attente, pendant ``budget`` secondes au plus.

    Pas ``app.update()`` : il traite tout jusqu'à ce qu'il ne reste rien, et des minuteries
    rapides (40 ms dans ces essais) plus lentes que leur propre période sur une machine lente
    (Windows de la CI) le font tourner sans fin : l'essai se figeait.
    """
    import _tkinter

    end = time.monotonic() + budget
    while time.monotonic() < end:
        if not app.tk.dooneevent(_tkinter.ALL_EVENTS | _tkinter.DONT_WAIT):
            break


def pump(app, seconds: float = 0.2) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        spin(app)
        time.sleep(0.005)


def wait_for(app, condition, timeout: float = 5.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        spin(app)
        if condition():
            return True
        time.sleep(0.005)
    return False


def idle(app, timeout: float = 5.0) -> None:
    """Attend la fin des travaux de fond lancés par l'essai."""
    assert wait_for(app, lambda: not app._bg_threads, timeout)
    pump(app, 0.08)


def tone(seconds: float = 1.0, freq: float = 330.0, sr: int = SR, level: float = 0.4) -> np.ndarray:
    t = np.arange(int(sr * seconds)) / sr
    return (level * np.sin(2 * np.pi * freq * t)).astype(np.float32)


def auto_answer(answer) -> None:
    """Répond tout seul aux fenêtres ; une fenêtre restée ouverte est annulée au bout de 2 s."""
    def run(dialog) -> None:
        dialog.after(2000, lambda: None if dialog.closed else dialog.cancel())
        answer(dialog)

    widgets.Dialog.auto = run


class Toasts:
    """Note tous les messages courts (l'appli n'en garde que 3 à l'écran)."""

    def __init__(self, app, monkeypatch):
        self.items: list[tuple[str, str, object]] = []
        real = app.toast

        def toast(text, kind="info", ms=3500, *, action=None):
            self.items.append((str(text), kind, action))
            return real(text, kind, ms, action=action)

        monkeypatch.setattr(app, "toast", toast)

    def texts(self, kind: str | None = None) -> list[str]:
        return [t for t, k, _ in self.items if kind is None or k == kind]

    def has(self, part: str, kind: str | None = None) -> bool:
        return any(part in t for t in self.texts(kind))

    def action(self, part: str):
        for text, _kind, action in reversed(self.items):
            if part in text and action is not None:
                return action
        raise AssertionError(f"pas de message avec bouton contenant {part!r} : {self.texts()}")

    def clear(self) -> None:
        self.items.clear()


class FakeCapture:
    """Faux ``LoopbackCapture`` : note chaque appel et s'il vient du fil principal."""

    def __init__(self, seconds: float = 6.0, device_name: str | None = None):
        self.seconds = seconds
        self.device_name = device_name
        self.device = ""
        self.samplerate = 48000
        self.error: str | None = None
        self.level = 0.35
        self._running = False
        self.calls: list[tuple[str, bool]] = []
        self.fail = 0  # nombre de démarrages qui échouent
        self.delay = 0.0
        self.buffer = tone(30.0, sr=48000)
        self._main = threading.get_ident()

    @staticmethod
    def devices() -> list[str]:
        return ["Casque (Realtek Audio)", "Haut-parleurs (USB Audio)"]

    @property
    def running(self) -> bool:
        return self._running

    def _note(self, name: str) -> None:
        self.calls.append((name, threading.get_ident() == self._main))

    def names(self) -> list[str]:
        return [name for name, _ in self.calls]

    def start(self) -> None:
        self._note("start")
        time.sleep(self.delay)
        if self.fail > 0:
            self.fail -= 1
            self.error = "Impossible de capturer le son du PC. Vérifie que ton casque est branché."
            return
        self.error = None
        self.device = self.device_name or "Casque (Realtek Audio)"
        self._running = True

    def stop(self) -> None:
        self._note("stop")
        self._running = False

    def snapshot(self, last_seconds: float | None = None):
        self._note("snapshot")
        n = len(self.buffer) if last_seconds is None else int(last_seconds * self.samplerate)
        return self.buffer[len(self.buffer) - min(n, len(self.buffer)):].copy(), self.samplerate


class FakeAudio:
    """Remplace ``engine.audio.preview`` / ``stop_preview`` (pas de casque ici)."""

    def __init__(self, app, monkeypatch, length: float = 0.4, error: str = ""):
        self.previews: list[tuple[int, int, bool]] = []
        self.stops = 0
        self.length = length
        main = threading.get_ident()
        audio = app.engine.audio

        def preview(x, sr=None):
            self.previews.append((len(x), int(sr or 0), threading.get_ident() == main))
            audio.preview_error = error or None
            return self.length

        def stop_preview():
            self.stops += 1

        monkeypatch.setattr(audio, "preview", preview)
        monkeypatch.setattr(audio, "stop_preview", stop_preview)


@pytest.fixture
def app(tmp_path):
    a = app_mod.App(tmp_path, network=False, listen=False, strict_threads=True)
    a.geometry("+0+0")
    pump(a, 0.15)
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
def toasts(app, monkeypatch):
    return Toasts(app, monkeypatch)


@pytest.fixture
def cap(app, monkeypatch):
    """Page « Son du jeu » avec une fausse capture qui marche."""
    fake = FakeCapture()
    app.capture, app.capture_reason = fake, ""
    monkeypatch.setattr(capture_mod, "WATCH_MS", 40)
    monkeypatch.setattr(capture_mod, "RETRY_SECONDS", 0.15)
    app.show_page("capture")
    pump(app, 0.2)
    return fake


def no_capture(app) -> None:
    """Comme hors Windows : pas de capture du son du PC (même si l'essai tourne sous Windows)."""
    app.capture = None
    app.capture_reason = "La capture du son du PC ne marche que sous Windows."


def capture_page(app):
    return app.pages["capture"]


def captures(app) -> list[Path]:
    folder = app.cfg.captures_path
    return sorted(p for p in folder.glob("*.wav")) if folder.is_dir() else []


def add_pad(app, label: str, key: str = "", seconds: float = 0.6, volume: float = 1.0) -> dict:
    path = app.engine.library.add_array(tone(seconds), SR, "pads", "", label)
    pad = app.cfg.add_pad(label=label, file=app.cfg.pad_file(path), key=key, volume=volume)
    app.rebind_inputs()
    return pad


def pad_keys(app) -> set[str]:
    """Touches du pavé numérique réellement branchées (les autres pages ont leurs raccourcis)."""
    return {key for key in app.inputs.dynamic if key.startswith("num")}


def pads_page(app):
    app.show_page("pads")
    pump(app, 0.2)
    return app.pages["pads"]


class FakePlayer:
    """Remplace ``engine.play_pad`` : note l'identifiant et le fil."""

    def __init__(self, app, monkeypatch, result: bool = True, delay: float = 0.0):
        self.calls: list[tuple[str, bool]] = []
        self.result = result
        main = threading.get_ident()

        def play_pad(pad_id):
            self.calls.append((pad_id, threading.get_ident() == main))
            time.sleep(delay)
            return self.result

        monkeypatch.setattr(app.engine, "play_pad", play_pad)


# ================================================================ Son du jeu
def test_capture_page_explains_when_capture_is_unavailable(app, toasts):
    """Hors Windows : la page dit pourquoi, propose d'ajouter des fichiers, et rien ne plante."""
    assert isinstance(app.pages["capture"], capture_mod.CapturePage)
    no_capture(app)
    app.show_page("capture")
    pump(app, 0.3)
    page = capture_page(app)
    texts = [str(w.cget("text")).replace("\u00a0", " ") for w in _labels(page)]
    assert any(app.capture_reason in t for t in texts)
    assert any("usage perso" in t for t in texts)
    assert page.keep_button is None and str(page.add_button_big.cget("text")).startswith("📁")
    assert not page.add_button.winfo_manager()  # pas deux fois le même bouton
    # le raccourci et le bouton répondent quand même, par une phrase
    app.engine.post("hotkey", "save_capture")
    assert wait_for(app, lambda: toasts.has("Rien n'est gardé", "warn"))
    page.set_listening(True)
    assert page._cap_want is False and len(toasts.texts("warn")) == 2
    assert captures(app) == []


def _labels(widget):
    out = []
    for child in widget.winfo_children():
        if child.winfo_class() in ("TLabel", "Label"):
            out.append(child)
        out.extend(_labels(child))
    return out


def test_unavailable_buttons_add_files_and_record_voice(app, toasts, tmp_path, monkeypatch):
    no_capture(app)
    app.show_page("capture")
    pump(app, 0.2)
    page = capture_page(app)
    good = clips.save_clip(tmp_path / "ailleurs" / "Réplique du jeu.wav", tone(1.5), SR)
    bad = tmp_path / "ailleurs" / "notes.txt"
    bad.write_text("pas un son", encoding="utf-8")
    broken = tmp_path / "ailleurs" / "abîmé.wav"
    broken.write_bytes(b"RIFF pas vraiment")
    monkeypatch.setattr(page, "_ask_files", lambda: [str(good), str(bad), str(broken)])
    page.add_button_big.invoke()
    idle(app)
    assert [p.name for p in captures(app)] == ["Réplique du jeu.wav"]
    assert toasts.has("1 fichier ajouté", "ok")
    assert toasts.has("notes.txt", "error") and toasts.has("autre(s) problème(s)", "error")
    assert wait_for(app, lambda: len(page._rows) == 1)
    # le même fichier une deuxième fois : jamais d'écrasement
    monkeypatch.setattr(page, "_ask_files", lambda: [str(good)])
    page.add_button_big.invoke()
    idle(app)
    assert [p.name for p in captures(app)] == ["Réplique du jeu.wav", "Réplique du jeu_2.wav"]
    # annuler la fenêtre de choix : rien
    monkeypatch.setattr(page, "_ask_files", lambda: [])
    page.add_button_big.invoke()
    idle(app)
    assert len(captures(app)) == 2
    # « Enregistrer ma voix » passe par le socle ; une fenêtre qui plante donne une phrase
    seen = []
    monkeypatch.setattr(app, "open_recorder", lambda **kw: seen.append(kw))
    page.voice_button.invoke()
    assert seen == [{}]

    def boom(**_kw):
        raise RuntimeError("micro cassé")

    monkeypatch.setattr(app, "open_recorder", boom)
    page.voice_button.invoke()
    assert toasts.has("L'enregistrement ne s'ouvre pas", "error")


def test_too_long_file_is_refused_when_added(app, toasts, tmp_path, monkeypatch):
    """EDITEUR-1 : un fichier trop long pour l'éditeur (plus de 20 minutes) est refusé dès
    l'ajout, avec la phrase de l'éditeur, au lieu d'être refusé plus tard à l'ouverture."""
    no_capture(app)
    page = capture_page(app)
    monkeypatch.setattr(clips, "MAX_OPEN_SECONDS", 1.0)
    long = clips.save_clip(tmp_path / "ailleurs" / "Toute la partie.wav", tone(1.5), SR)
    monkeypatch.setattr(page, "_ask_files", lambda: [str(long)])
    page.add_files()
    idle(app)
    assert captures(app) == []
    assert toasts.has("« Toute la partie.wav » dure plus de", "error")
    assert toasts.has("Coupe-le d'abord avec un autre logiciel.", "error")


def test_listening_switch_starts_and_stops_off_the_main_thread(app, cap, toasts):
    page = capture_page(app)
    assert page.keep_button is not None and page._state.text == "Écoute arrêtée."
    assert page.add_button.winfo_manager()
    page._switch.invoke()
    assert wait_for(app, lambda: cap.running)
    idle(app)
    page.on_tick()
    assert page._state.kind == "ok" and "Casque (Realtek Audio)" in page._state.text
    assert cap.seconds >= 30 and page._meter.level > 0
    page._switch.invoke()
    assert wait_for(app, lambda: not cap.running)
    idle(app)
    assert page._state.text == "Écoute arrêtée."
    assert cap.calls == [("start", False), ("stop", False)]  # jamais dans le fil principal
    assert toasts.texts("error") == []


def test_keep_now_saves_in_captures_and_never_overwrites(app, cap, toasts, monkeypatch):
    page = capture_page(app)
    assert capture_mod.new_name().startswith("Capture ") and ":" not in capture_mod.new_name()
    monkeypatch.setattr(capture_mod, "new_name", lambda: "Capture 20-12-2026 21h05m09")
    page.set_listening(True)
    assert wait_for(app, lambda: cap.running)
    idle(app)
    app.cfg["capture_seconds"] = 4.0
    page.keep_button.invoke()
    idle(app)
    files = captures(app)
    assert [p.name for p in files] == ["Capture 20-12-2026 21h05m09.wav"]
    x, sr = clips.load_clip(files[0])
    assert sr == 48000 and abs(len(x) / sr - 4.0) < 0.01  # les 4 dernières secondes, pas plus
    assert toasts.has("Gardé : 4,0 s", "ok")
    assert ("snapshot", False) in cap.calls and ("snapshot", True) not in cap.calls
    page.keep_button.invoke()  # même seconde : un autre nom
    idle(app)
    assert [p.name for p in captures(app)] == ["Capture 20-12-2026 21h05m09.wav",
                                               "Capture 20-12-2026 21h05m09_2.wav"]
    assert wait_for(app, lambda: len(page._rows) == 2)
    assert str(page.list_card.title_label.cget("text")).replace("\u00a0", " ") == "Tes captures (2)"


def test_hotkey_keeps_the_sound_while_the_page_is_hidden(app, cap, toasts):
    page = capture_page(app)
    page.set_listening(True)
    assert wait_for(app, lambda: cap.running)
    app.show_page("home")
    pump(app, 0.1)
    assert cap.running  # l'écoute continue quand la page est cachée
    app.engine.post("hotkey", "save_capture")
    assert wait_for(app, lambda: len(captures(app)) == 1)
    idle(app)
    assert toasts.has("Ça t'attend dans « Son du jeu »", "ok")
    toasts.action("Gardé")[1]()  # bouton « Voir » du message
    pump(app, 0.1)
    assert app.current_page == "capture"
    assert wait_for(app, lambda: len(page._rows) == 1)


def test_keep_says_why_nothing_is_kept(app, cap, toasts):
    page = capture_page(app)
    page.keep_button.invoke()  # écoute arrêtée : rien cette fois, mais elle s'allume
    assert toasts.has("l'écoute du son du PC était arrêtée. Je viens de l'allumer", "warn")
    assert toasts.has("Elle se rallumera à chaque lancement", "warn")
    assert wait_for(app, lambda: cap.running)
    assert page._listen_var.get() is True and app.cfg["capture_listen"] is True
    assert captures(app) == []
    idle(app)
    cap.buffer = np.zeros(48000 * 8, np.float32)  # rien ne sortait du PC
    page.keep_button.invoke()
    idle(app)
    # la sortie écoutée est nommée, et on dit où en changer (CAPTURE-4)
    assert toasts.has("Rien n'est gardé : je n'ai rien entendu sur « Casque (Realtek Audio) ». "
                      "Si ton jeu sort ailleurs (un casque, par exemple), choisis-le avec "
                      "« Changer d'appareil ».", "warn")
    cap.buffer = np.zeros(0, np.float32)  # l'écoute vient de démarrer
    page.keep_button.invoke()
    idle(app)
    assert toasts.has("Il n'y a encore rien à garder", "warn")
    assert captures(app) == [] and toasts.texts("error") == []


def test_keep_error_is_told_in_french(app, cap, toasts, monkeypatch):
    page = capture_page(app)
    page.set_listening(True)
    assert wait_for(app, lambda: cap.running)

    def full(*_a, **_k):
        raise clips.ClipError("Impossible d'écrire le fichier : le disque est plein.")

    monkeypatch.setattr(capture_mod.clips, "save_clip", full)
    page.keep_button.invoke()
    idle(app)
    assert toasts.has("La capture n'est pas gardée. Impossible d'écrire le fichier", "error")

    def crash(*_a, **_k):
        raise RuntimeError("boum technique")

    monkeypatch.setattr(capture_mod.clips, "save_clip", crash)
    page.keep_button.invoke()
    idle(app)
    last = toasts.texts("error")[-1]
    assert "boum technique" not in last and "journal" in last  # pas de jargon à l'écran
    assert page._keeping is False and captures(app) == []


def test_listening_restarts_after_an_error(app, cap, toasts):
    page = capture_page(app)
    cap.fail = 1
    page.set_listening(True)
    assert wait_for(app, lambda: toasts.has("Nouvel essai tout seul", "warn"))
    assert wait_for(app, lambda: cap.running, 5.0)  # nouvel essai tout seul
    idle(app)
    assert wait_for(app, lambda: toasts.has("est repartie", "ok"))
    # la sortie audio disparaît en route : la page le dit et relance
    cap._running, cap.error = False, "La sortie audio a été débranchée."
    assert wait_for(app, lambda: toasts.has("débranchée", "warn"))
    assert wait_for(app, lambda: cap.running, 5.0)
    idle(app)
    assert cap.names().count("start") == 3 and all(not main for _, main in cap.calls)


def test_start_that_raises_is_reported(app, cap, toasts, monkeypatch):
    page = capture_page(app)
    state = {"n": 0}
    real = cap.start

    def start():
        state["n"] += 1
        if state["n"] == 1:
            raise OSError("pilote audio")
        real()

    monkeypatch.setattr(cap, "start", start)
    page.set_listening(True)
    assert wait_for(app, lambda: toasts.has("L'écoute du son du PC ne démarre pas", "error"))
    assert wait_for(app, lambda: cap.running, 5.0)
    idle(app)


def test_hotkey_while_listening_is_off_turns_it_on(app, cap, toasts):
    """F6 en jeu, écoute éteinte : rien n'est gardé, c'est dit, et l'appui suivant marche."""
    app.show_page("home")
    pump(app, 0.1)
    app.engine.post("hotkey", "save_capture")
    assert wait_for(app, lambda: cap.running)
    assert toasts.has("Je viens de l'allumer : la prochaine fois, ce sera gardé", "warn")
    # (CAPTURE-3) on dit qu'elle reste allumée, le message attend ton retour, et il l'arrête
    text = next(t for t in toasts.texts("warn") if "Je viens de l'allumer" in t)
    assert "Elle se rallumera à chaque lancement de l'appli." in text
    assert any(getattr(t, "text", "") == text for t in app.toasts.toasts)
    assert toasts.action("Je viens de l'allumer")[0] == "Arrêter l'écoute"
    assert any("l'écoute du son du PC était arrêtée" in t for _, t in app.activity)
    assert app.cfg["capture_listen"] is True
    idle(app)
    app.engine.post("hotkey", "save_capture")
    assert wait_for(app, lambda: len(captures(app)) == 1)
    idle(app)
    toasts.action("Je viens de l'allumer")[1]()  # « Arrêter l'écoute »
    assert wait_for(app, lambda: not cap.running)
    idle(app)
    assert app.cfg["capture_listen"] is False and capture_page(app)._listen_var.get() is False


def test_f6_with_listening_off_while_the_window_is_down_waits_for_you(app, cap, toasts,
                                                                     monkeypatch):
    """La page « Son du jeu » est ouverte, mais la fenêtre est réduite (tu joues) : le message
    « Je viens de l'allumer » reste jusqu'à ce que tu reviennes (CAPTURE-3)."""
    page = capture_page(app)
    durations: list[tuple[str, int]] = []
    shown = app.toast

    def toast(text, kind="info", ms=3500, *, action=None):
        durations.append((str(text), ms))
        return shown(text, kind, ms, action=action)

    monkeypatch.setattr(app, "toast", toast)
    monkeypatch.setattr(app, "focus_displayof", lambda: None)  # fenêtre pas devant
    assert page.visible
    app.engine.post("hotkey", "save_capture")
    assert wait_for(app, lambda: cap.running)
    idle(app)
    assert [ms for text, ms in durations if "Je viens de l'allumer" in text] == [0]
    page.set_listening(False)
    idle(app)


def test_keep_during_a_lasting_failure_tells_the_reason(app, cap, toasts):
    page = capture_page(app)
    cap.fail = 10 ** 6  # chaque essai échoue
    page.set_listening(True)
    assert wait_for(app, lambda: cap.error is not None and page._cap_op is None)
    toasts.clear()
    for _ in range(2):
        page.keep_now()
        pump(app, 0.3)
    texts = toasts.texts("warn")
    assert texts and all(t.startswith("Rien n'est gardé : Impossible de capturer le son du PC.")
                         for t in texts)
    assert not toasts.has("L'écoute démarre") and captures(app) == []
    page.set_listening(False)
    idle(app)


def test_listening_comes_back_at_next_launch(tmp_path, monkeypatch):
    """L'interrupteur est gardé : l'appli relancée réécoute toute seule (F6 marche en jeu)."""
    from wt_soundboard import recorder

    made: list[FakeCapture] = []

    class Launchable(FakeCapture):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            made.append(self)

        @staticmethod
        def available():
            return True, ""

    monkeypatch.setattr(recorder, "LoopbackCapture", Launchable)
    monkeypatch.setattr(capture_mod, "RESUME_MS", 50)
    monkeypatch.setattr(capture_mod, "WATCH_MS", 40)

    def launch():
        a = app_mod.App(tmp_path, network=False, listen=False, strict_threads=True)
        a.geometry("+0+0")
        pump(a, 0.3)
        return a

    def close(a):
        assert wait_for(a, lambda: not a._bg_threads, 30)
        errors, violations = list(a.errors), list(a.thread_violations)
        a.close()
        assert a.live_threads() == [] and errors == [] and violations == []

    a = launch()
    assert not made[-1].running  # rien d'allumé la première fois
    a.pages["capture"].set_listening(True)
    assert wait_for(a, lambda: made[-1].running)
    assert a.save_now()
    close(a)
    a = launch()
    assert wait_for(a, lambda: made[-1].running, 5.0)  # relancée toute seule, page cachée
    assert a.pages["capture"]._listen_var.get() is True
    a.pages["capture"].set_listening(False)  # éteinte : elle le reste au prochain lancement
    assert wait_for(a, lambda: not made[-1].running)
    assert a.save_now()
    close(a)
    a = launch()
    pump(a, 0.4)
    assert not made[-1].running and "start" not in made[-1].names()
    close(a)


def test_choose_device_restarts_listening_on_it(app, cap, toasts):
    page = capture_page(app)
    page.set_listening(True)
    assert wait_for(app, lambda: cap.running)
    idle(app)
    seen = {}

    def answer(dlg):
        seen["values"] = list(dlg.combo.cget("values"))
        dlg.var.set("Haut-parleurs (USB Audio)")
        dlg.accept()

    auto_answer(answer)
    page.device_button.invoke()
    assert wait_for(app, lambda: app.cfg["capture_device"] == "Haut-parleurs (USB Audio)")
    assert seen["values"][0].startswith("Automatique") and len(seen["values"]) == 3
    assert wait_for(app, lambda: cap.names() == ["start", "stop", "start"] and cap.running)
    idle(app)
    page.on_tick()
    assert cap.device_name == "Haut-parleurs (USB Audio)"
    assert "Haut-parleurs (USB Audio)" in page._state.text
    # annuler ne change rien
    auto_answer(lambda dlg: dlg.cancel())
    page.device_button.invoke()
    idle(app)
    pump(app, 0.2)
    assert app.cfg["capture_device"] == "Haut-parleurs (USB Audio)"
    assert cap.names() == ["start", "stop", "start"]


def test_f6_gives_a_little_sound_in_the_headset(app, cap, toasts, monkeypatch):
    """En jeu, la fenêtre est cachée : F6 répond par un petit son, joué APRÈS la copie du son
    (sinon il finirait dans la capture)."""
    heard: list[tuple[str, list[str]]] = []
    monkeypatch.setattr(app, "_feedback", lambda what, nation=None: heard.append(
        (what, cap.names())))
    app.show_page("home")
    pump(app, 0.1)
    app.engine.post("hotkey", "save_capture")  # écoute éteinte : rien n'est gardé
    assert wait_for(app, lambda: cap.running)
    idle(app)
    assert [w for w, _ in heard] == ["keep_fail"]
    app.engine.post("hotkey", "save_capture")  # gardé
    assert wait_for(app, lambda: len(captures(app)) == 1)
    idle(app)
    assert heard[-1][0] == "keep" and "snapshot" in heard[-1][1]
    cap.buffer = np.zeros(48000 * 8, np.float32)  # rien entendu
    app.engine.post("hotkey", "save_capture")
    assert wait_for(app, lambda: len(heard) == 3)
    idle(app)
    assert heard[-1][0] == "keep_fail" and len(captures(app)) == 1
    assert toasts.has("Rien n'est gardé : je n'ai rien entendu sur « Casque (Realtek Audio) »",
                      "warn")
    assert toasts.action("je n'ai rien entendu")[0] == "Voir"  # page cachée : un bouton


def test_listening_follows_windows_when_it_switches_output(app, cap, toasts):
    """« Automatique » : Windows passe sur le casque branché après coup, l'écoute suit seule
    (CAPTURE-1). Ce qui est déjà capturé reste (``start`` le garde)."""
    page = capture_page(app)
    real_start = cap.start

    def start():
        real_start()
        cap.default_moved = False
        if cap.names().count("start") > 1:
            cap.device = "Casque USB (Logitech G Pro)"

    cap.start = start
    cap.default_moved = False
    page.set_listening(True)
    assert wait_for(app, lambda: cap.running)
    idle(app)
    pump(app, 0.2)
    assert cap.names() == ["start"]  # rien ne bouge tant que Windows ne change pas
    cap.default_moved = True
    assert wait_for(app, lambda: cap.names() == ["start", "stop", "start"] and cap.running)
    idle(app)
    page.on_tick()
    assert "Casque USB (Logitech G Pro)" in page._state.text and page._state.kind == "ok"
    assert toasts.has("L'écoute passe sur « Casque USB (Logitech G Pro) »")
    assert any("L'écoute passe sur" in t for _, t in app.activity)
    pump(app, 0.3)
    assert cap.names() == ["start", "stop", "start"]  # une seule relance par changement
    # appareil choisi à la main : on ne le change jamais tout seul
    app.cfg["capture_device"] = "Casque (Realtek Audio)"
    cap.default_moved = True
    pump(app, 0.3)
    assert cap.names() == ["start", "stop", "start"]
    page.set_listening(False)
    idle(app)


def test_listening_stopped_during_a_switch_does_not_announce_it_later(app, cap, toasts):
    """Tu arrêtes l'écoute pendant qu'elle suit Windows : plus tard, quand tu la rallumes sur un
    appareil choisi, on ne te dit pas « Windows a changé de sortie »."""
    page = capture_page(app)
    real_stop = cap.stop

    def slow_stop():
        time.sleep(0.3)  # tu cliques pendant que l'écoute s'arrête pour suivre Windows
        real_stop()

    cap.stop = slow_stop
    cap.default_moved = False
    page.set_listening(True)
    assert wait_for(app, lambda: cap.running)
    idle(app)
    cap.default_moved = True
    assert wait_for(app, lambda: page._cap_op == "stop")
    assert page._moved_from is not None
    page.set_listening(False)
    cap.default_moved = False
    assert wait_for(app, lambda: not cap.running and page._cap_op is None)
    idle(app)
    app.cfg["capture_device"] = "Haut-parleurs (USB Audio)"
    page.set_listening(True)
    assert wait_for(app, lambda: cap.running and cap.device == "Haut-parleurs (USB Audio)")
    idle(app)
    pump(app, 0.2)
    assert not toasts.has("Windows envoie") and not toasts.has("L'écoute passe sur")
    page.set_listening(False)
    idle(app)


def test_fake_mic_is_named_and_put_last_in_the_device_list(app, cap, toasts, monkeypatch):
    """Le faux micro (VB-Cable) s'appelle « Speakers (VB-Audio…) » : on ne le montre pas comme
    des haut-parleurs (CAPTURE-5). La config garde le vrai nom."""
    monkeypatch.setattr(FakeCapture, "devices", staticmethod(lambda: [
        "Speakers (VB-Audio Virtual Cable)", "Casque (Realtek Audio)",
        "CABLE In 16 Ch (VB-Audio Virtual Cable)", "Haut-parleurs (USB Audio)"]))
    page = capture_page(app)
    page.set_listening(True)
    assert wait_for(app, lambda: cap.running)
    idle(app)
    seen = {}

    def answer(dlg):
        seen["values"] = list(dlg.combo.cget("values"))
        seen["texts"] = [str(w.cget("text")) for w in _labels(dlg.body)]
        dlg.var.set(capture_mod.FAKE_MIC)
        dlg.accept()

    auto_answer(answer)
    page.device_button.invoke()
    assert wait_for(app, lambda: app.cfg["capture_device"] == "Speakers (VB-Audio Virtual Cable)")
    assert seen["values"] == [capture_mod.AUTO_DEVICE, "Casque (Realtek Audio)",
                              "Haut-parleurs (USB Audio)", capture_mod.FAKE_MIC,
                              "Faux micro 2 (ce que tes coéquipiers entendent)"]
    assert any("Le jeu n'y est pas" in t for t in seen["texts"])
    assert not any("Speakers" in v for v in seen["values"])
    assert wait_for(app, lambda: cap.running and cap.device == "Speakers (VB-Audio Virtual Cable)")
    idle(app)
    page.on_tick()
    assert page._state.kind == "warn" and "faux micro" in page._state.text
    assert "Speakers" not in page._state.text and "Choisis ton casque" in page._state.text

    def look(dlg):
        seen["shown"] = dlg.var.get()
        dlg.cancel()

    auto_answer(look)
    page.device_button.invoke()
    idle(app)
    pump(app, 0.2)
    assert seen["shown"] == capture_mod.FAKE_MIC  # le choix actuel, sous son nom clair
    assert app.cfg["capture_device"] == "Speakers (VB-Audio Virtual Cable)"
    # « Automatique » tombé sur le faux micro : nom clair aussi, sans alarme (l'Accueil prévient)
    app.cfg["capture_device"] = ""
    page.on_tick()
    assert page._state.kind == "ok" and "faux micro" in page._state.text
    page.set_listening(False)
    idle(app)


def test_app_sounds_are_given_to_the_capture(app, cap):
    """Le son reçoit de quoi copier ce que l'appli joue au casque, pour le retirer (CAPTURE-2)."""
    fed: list = []
    cap.feed_reference = lambda block, rate, source="monitor": fed.append(source)
    page = capture_page(app)
    page.set_listening(True)
    assert wait_for(app, lambda: cap.running)
    idle(app)
    assert app.engine.audio.own_sound_tap == cap.feed_reference
    page.set_listening(False)
    idle(app)


def test_seconds_and_key_settings_update_the_explanation(app, cap):
    page = capture_page(app)
    step = lambda: str(page._step3.cget("text")).replace("\u00a0", " ")  # noqa: E731
    assert "appuie sur F6" in step() and "les 6 dernières secondes" in step()
    page._seconds.set(12.0)
    pump(app, 0.1)
    assert app.cfg["capture_seconds"] == 12.0 and "les 12 dernières secondes" in step()
    page._seconds.set(500.0)  # borné
    assert app.cfg["capture_seconds"] == 30.0
    assert page.key_picker.choose("f3")
    pump(app, 0.1)
    assert app.cfg["hotkeys"]["save_capture"] == "f3" and "appuie sur F3" in step()
    page.key_picker.clear()
    pump(app, 0.1)
    assert "clique sur « Garder maintenant »" in step()  # le libellé que cite la page Aide
    assert str(page.keep_button.cget("text")) == "● Garder maintenant"


def test_capture_list_listen_edit_trash(app, cap, toasts, monkeypatch):
    page = capture_page(app)
    audio = FakeAudio(app, monkeypatch)
    folder = app.cfg.captures_path
    folder.mkdir(parents=True, exist_ok=True)
    one = clips.save_clip(folder / "Capture 01.wav", tone(2.0), SR)
    two = clips.save_clip(folder / "Chargez.wav", tone(1.0), SR)
    (folder / "abîmé.wav").write_bytes(b"RIFF????")
    page.reload()
    assert wait_for(app, lambda: len(page._rows) == 3)
    broken = folder / "abîmé.wav"
    assert page._rows[broken]["listen"].instate(["disabled"])
    assert page._rows[broken]["edit"].instate(["disabled"])

    # écouter : dans le casque, lecture préparée hors du fil principal ; un 2e clic arrête
    page._rows[one]["listen"].invoke()
    idle(app)
    assert audio.previews == [(2 * SR, SR, False)]
    assert str(page._rows[one]["listen"].cget("text")) == "⏹ Arrêter"
    page._rows[one]["listen"].invoke()
    assert audio.stops == 1 and str(page._rows[one]["listen"].cget("text")) == "▶ Écouter"
    # le son se termine tout seul : le bouton revient
    audio.length = 0.05
    page._rows[two]["listen"].invoke()
    idle(app)
    assert page._playing == two
    pump(app, 0.3)
    page.on_tick()
    assert page._playing is None
    # pas de casque : une phrase
    audio.length = 0.0
    page._rows[two]["listen"].invoke()
    idle(app)
    assert toasts.has("je ne trouve pas ton casque", "warn") and page._playing is None

    # rogner et ranger : l'éditeur reçoit le son et un nom propre
    opened = []
    monkeypatch.setattr(app, "open_editor",
                        lambda x, sr, **kw: opened.append((len(x), sr, kw)))
    page._rows[one]["edit"].invoke()
    page._rows[one]["edit"].invoke()  # double clic : une seule fenêtre
    idle(app)
    page._rows[two]["edit"].invoke()
    idle(app)
    assert [(n, sr, kw["name"]) for n, sr, kw in opened] == [(2 * SR, SR, "Réplique"),
                                                             (SR, SR, "Chargez")]
    assert callable(opened[0][2]["on_saved"])

    def boom(*_a, **_k):
        raise RuntimeError("fenêtre cassée")

    monkeypatch.setattr(app, "open_editor", boom)
    page._rows[one]["edit"].invoke()
    idle(app)
    assert toasts.has("L'éditeur ne s'ouvre pas", "error")

    # corbeille : le fichier est déplacé, jamais effacé ; « Annuler » le remet
    page._rows[one]["trash"].invoke()
    assert not one.exists() and (folder / ".corbeille" / "Capture 01.wav").is_file()
    assert wait_for(app, lambda: len(page._rows) == 2)
    toasts.action("corbeille")[1]()
    assert one.is_file() and toasts.has("Capture remise", "ok")
    assert wait_for(app, lambda: len(page._rows) == 3)
    idle(app)


def test_capture_trash_window_puts_captures_back(app, cap, toasts):
    page = capture_page(app)
    folder = app.cfg.captures_path
    folder.mkdir(parents=True, exist_ok=True)
    one = clips.save_clip(folder / "Capture 01.wav", tone(0.5), SR)
    page.reload()
    assert wait_for(app, lambda: len(page._rows) == 1)
    assert not page.trash_button.winfo_manager()  # rien de jeté : pas de bouton
    page._rows[one]["trash"].invoke()
    assert wait_for(app, lambda: page.trash_button.winfo_manager() != "")
    assert str(page.trash_button.cget("text")) == "🗑 Corbeille (1)"
    seen = {}

    def look(dlg):
        seen["title"] = dlg.title()
        seen["rows"] = [p.name for p in dlg.rows]
        dlg.put_back(next(iter(dlg.rows)))
        seen["left"] = len(dlg.rows)
        dlg.after(100, dlg.cancel)

    auto_answer(look)
    page.trash_button.invoke()
    assert wait_for(app, lambda: "left" in seen)
    assert seen == {"title": "Captures jetées", "rows": ["Capture 01.wav"], "left": 0}
    assert one.is_file() and toasts.has("« Capture 01 » est revenue dans tes captures.", "ok")
    assert wait_for(app, lambda: len(page._rows) == 1 and not page.trash_button.winfo_manager())
    # une capture du même nom est revenue entre-temps : rien n'est écrasé (nom_2)
    page._rows[one]["trash"].invoke()
    clips.save_clip(one, tone(0.2), SR)
    auto_answer(lambda dlg: (dlg.put_back(next(iter(dlg.rows))), dlg.after(50, dlg.cancel)))
    assert wait_for(app, lambda: page.trash_button.winfo_manager() != "")
    page.trash_button.invoke()
    assert wait_for(app, lambda: (folder / "Capture 01_2.wav").is_file())
    assert one.is_file()
    idle(app)


def test_capture_file_removed_behind_our_back(app, cap, toasts):
    page = capture_page(app)
    folder = app.cfg.captures_path
    folder.mkdir(parents=True, exist_ok=True)
    one = clips.save_clip(folder / "Capture 01.wav", tone(1.0), SR)
    page.reload()
    assert wait_for(app, lambda: len(page._rows) == 1)
    row = page._rows[one]
    one.unlink()  # supprimé à la main dans l'explorateur
    row["listen"].invoke()
    idle(app)
    assert toasts.has("Fichier introuvable", "error")
    row["trash"].invoke()
    assert toasts.has("Impossible de jeter", "error")
    assert wait_for(app, lambda: len(page._rows) == 0)
    # même chose pour « Rogner et ranger » : une phrase, puis la ligne disparaît
    two = clips.save_clip(folder / "Capture 02.wav", tone(1.0), SR)
    page.reload()
    assert wait_for(app, lambda: len(page._rows) == 1)
    row = page._rows[two]
    two.unlink()
    toasts.clear()
    row["edit"].invoke()
    idle(app)
    assert toasts.has("Fichier introuvable", "error") and page._opening is False
    assert wait_for(app, lambda: len(page._rows) == 0)
    idle(app)


def test_open_folder_button(app, cap, toasts, monkeypatch):
    page = capture_page(app)
    opened = []
    monkeypatch.setattr(app, "open_folder", lambda path: opened.append(Path(path)))
    page.folder_button.invoke()
    assert opened == [app.cfg.captures_path] and app.cfg.captures_path.is_dir()

    def boom(_path):
        raise OSError("pas d'explorateur")

    monkeypatch.setattr(app, "open_folder", boom)
    page.folder_button.invoke()
    assert toasts.has("Impossible d'ouvrir le dossier", "error")


def test_closing_while_listening_starts(tmp_path, monkeypatch):
    """Fermer l'appli pendant le démarrage de l'écoute et un enregistrement : ni plantage ni fil oublié."""
    a = app_mod.App(tmp_path, network=False, listen=False, strict_threads=True)
    a.geometry("+0+0")
    pump(a, 0.15)
    fake = FakeCapture()
    fake.delay = 0.5
    a.capture, a.capture_reason = fake, ""
    a.show_page("capture")
    pump(a, 0.1)
    page = a.pages["capture"]
    page.set_listening(True)
    pump(a, 0.05)
    assert page._cap_op == "start" and not fake.running
    errors, violations = list(a.errors), list(a.thread_violations)
    a.close()
    assert a.live_threads() == [] and errors == [] and violations == []
    assert fake.running is False and "stop" in fake.names()  # rien ne continue d'écouter


def test_closing_while_a_capture_is_being_saved(tmp_path, monkeypatch):
    a = app_mod.App(tmp_path, network=False, listen=False, strict_threads=True)
    a.geometry("+0+0")
    pump(a, 0.15)
    fake = FakeCapture()
    a.capture, a.capture_reason = fake, ""
    a.show_page("capture")
    page = a.pages["capture"]
    page.set_listening(True)
    assert wait_for(a, lambda: fake.running)
    real = clips.save_clip

    def slow(*args, **kwargs):
        time.sleep(0.4)
        return real(*args, **kwargs)

    monkeypatch.setattr(capture_mod.clips, "save_clip", slow)
    page.keep_now()
    pump(a, 0.05)
    errors, violations = list(a.errors), list(a.thread_violations)
    a.close()
    assert a.live_threads() == [] and errors == [] and violations == []
    assert len(list(a.cfg.captures_path.glob("*.wav"))) == 1  # l'enregistrement est allé au bout


# ================================================================ Boutons
def test_fit_lines_cuts_long_names():
    measure = lambda text: len(text) * 10  # noqa: E731
    assert pads_mod.fit_lines("Rire", 100, measure) == "Rire"
    assert pads_mod.fit_lines("Rechargement mécanique", 130, measure) == "Rechargement\nmécanique"
    assert pads_mod.fit_lines("un deux trois quatre cinq six", 100, measure) == "un deux\ntrois…"
    assert pads_mod.fit_lines("Anticonstitutionnellement", 100, measure) == "Anticonst…"
    assert pads_mod.fit_lines("", 100, measure) == ""
    assert pads_mod.clean_label("  Mon\n  bouton  ") == "Mon bouton"
    assert len(pads_mod.clean_label("x" * 200)) == pads_mod.MAX_LABEL


def test_pads_page_empty_then_filled(app):
    page = pads_page(app)
    assert isinstance(page, pads_mod.PadsPage)
    assert page.empty_card.winfo_manager() and not page.grid_box.winfo_manager()
    assert page.tiles == {}
    for name in ("Rire", "Hourra", "Rechargement mécanique", "Cri", "Musique"):
        add_pad(app, name)
    app.refresh_library()
    pump(app, 0.3)
    assert not page.empty_card.winfo_manager() and page.grid_box.winfo_manager()
    assert [page.tiles[i].button.full_text for i in page._order] == [
        "Rire", "Hourra", "Rechargement mécanique", "Cri", "Musique"]
    # autant de colonnes que la largeur en laisse (l'écran d'essai change d'une machine à l'autre)
    width = page.grid_box.winfo_width()
    expected = max(2, min(pads_mod.MAX_COLUMNS, width // px(pads_mod.TILE_MIN)))
    assert page._columns == expected
    # la promesse : 4 colonnes dans la fenêtre à sa taille normale (1060 de large), quand un petit
    # écran ne l'a pas rétrécie ; le 5e bouton passe alors à la ligne
    if app.winfo_width() >= px(1060):
        assert page._columns == 4, (app.winfo_width(), width)
    rows = [int(page.tiles[i].grid_info()["row"]) for i in page._order]
    assert rows == [i // expected for i in range(5)]
    # (tailles en pixels « logiques » : l'écran d'essai n'est pas toujours à 100 %)
    assert page._columns_for(px(690)) == 3 and page._columns_for(px(810)) == 4
    assert page._columns_for(px(5000)) == pads_mod.MAX_COLUMNS and page._columns_for(10) == 2


def test_click_plays_the_pad_off_the_main_thread(app, toasts, monkeypatch):
    pad = add_pad(app, "Rire")
    page = pads_page(app)
    player = FakePlayer(app, monkeypatch)
    tile = page.tiles[pad["id"]]
    tile.button.invoke()
    idle(app)
    assert player.calls == [(pad["id"], False)]
    assert toasts.items == []
    # le moteur annonce le son : le bouton s'allume, puis s'éteint à la fin
    app.engine.post("played", {"event": "pad", "pad": pad["id"], "label": "Rire",
                               "file": "Rire.wav", "duration": 0.3, "nation": None,
                               "source": "bouton", "path": None})
    assert wait_for(app, lambda: tile.button.playing)
    pump(app, 0.45)
    page.on_tick()
    assert tile.button.playing is False
    # un son de tir ou le raccourci « couper » éteignent le bouton tout de suite
    for kind, payload in (("played", {"event": "reload", "file": "x.wav", "duration": 1.0,
                                      "nation": "usa", "source": "tir", "path": None}),
                          ("hotkey", "stop")):
        page._mark_playing(pad["id"], 30.0)
        assert tile.button.playing
        app.engine.post(kind, payload)
        assert wait_for(app, lambda: not tile.button.playing)


def test_play_failure_and_missing_file_are_explained(app, toasts, monkeypatch):
    pad = add_pad(app, "Rire")
    gone = add_pad(app, "Perdu")
    app.engine.pad_path(gone).unlink()
    empty = app.cfg.add_pad(label="Vide")
    page = pads_page(app)
    player = FakePlayer(app, monkeypatch, result=False)
    # pas de faux micro : l'appli le dit en haut de la page et dans le message
    monkeypatch.setattr(app, "status", lambda: (
        "error", "Faux micro introuvable",
        "Le faux micro (VB-Cable) n'est pas installé ou pas trouvé. Regarde la page Accueil."))
    page.on_tick()
    assert page.audio_box.winfo_manager() and "Faux micro introuvable" in page.audio_dot.text
    page.home_button.invoke()
    assert app.current_page == "home"
    app.show_page("pads")
    page.tiles[pad["id"]].button.invoke()
    idle(app)
    # l'explication seule, sans redire le titre du bandeau (« faux micro introuvable. Le faux micro… »)
    assert toasts.texts("error") == ["Le son n'est pas parti. Le faux micro (VB-Cable) n'est pas "
                                     "installé ou pas trouvé. Regarde la page Accueil."]
    # avec un faux micro et un fichier bon : pas d'accusation, le détail est au journal
    monkeypatch.setattr(app, "status", lambda: ("ok", "Prêt", ""))
    page.tiles[pad["id"]].button.invoke()
    idle(app)
    assert toasts.has("n'est pas parti. Le détail est dans le journal d'activité", "error")
    assert not toasts.has("abîmé")
    page.on_tick()
    assert not page.audio_box.winfo_manager()
    # un appareil débranché (le son s'est arrêté) : c'est ça qui est dit, pas le fichier
    monkeypatch.setattr(app, "audio_problem", ["cable"])
    monkeypatch.setattr(app, "status", lambda: (
        "warn", "Le son s'est arrêté", "Un appareil audio a été débranché. Rebranche-le, puis "
        "clique sur « Relancer le son »."))
    toasts.clear()
    page.tiles[pad["id"]].button.invoke()
    idle(app)
    assert toasts.texts() == ["Le son du bouton « Rire » n'est pas parti. Un appareil audio a "
                              "été débranché. Rebranche-le, puis clique sur « Relancer le son »."]
    monkeypatch.setattr(app, "audio_problem", [])
    monkeypatch.setattr(app, "status", lambda: ("ok", "Prêt", ""))
    # le fichier est vraiment abîmé : on le dit, avec quoi faire
    app.engine.pad_path(pad).write_bytes(b"RIFF pas un son")
    toasts.clear()
    page.tiles[pad["id"]].button.invoke()
    idle(app)
    assert toasts.has("Le son du bouton « Rire » n'est pas parti : ", "error")
    assert toasts.has("Clique sur « Modifier » pour choisir un autre son.", "error")
    clips.save_clip(app.engine.pad_path(pad), tone(0.3), SR)

    # fichier disparu : montré comme tel, et le clic l'explique sans rien lancer
    tile = page.tiles[gone["id"]]
    note = str(tile.note.cget("text")).replace("\u00a0", " ")
    assert tile.button.missing and note == "⚠ Son introuvable" and tile.note.winfo_manager()
    tile.button.invoke()
    assert toasts.has("est introuvable (Perdu.wav)", "warn")
    tile = page.tiles[empty["id"]]
    assert str(tile.note.cget("text")).replace("\u00a0", " ") == "⚠ Pas encore de son"
    tile.button.invoke()
    assert toasts.has("n'a pas encore de son", "warn")
    assert [c[0] for c in player.calls] == [pad["id"]] * 4

    def crash(_pad_id):
        raise RuntimeError("boum")

    monkeypatch.setattr(app.engine, "play_pad", crash)
    page.tiles[pad["id"]].button.invoke()
    idle(app)
    # le texte d'erreur commun de l'appli (celui de logsetup : « Ça n'a pas marché… »)
    assert toasts.has(f"n'est pas parti. {app_mod.GENERIC_ERROR}", "error")
    assert not toasts.has("boum")


def test_mouse_click_on_the_big_button(app, monkeypatch):
    pad = add_pad(app, "Rire")
    page = pads_page(app)
    player = FakePlayer(app, monkeypatch)
    button = page.tiles[pad["id"]].button
    button.event_generate("<Enter>")
    button.event_generate("<ButtonPress-1>", x=10, y=10)
    button.event_generate("<ButtonRelease-1>", x=10, y=10)
    idle(app)
    assert [c[0] for c in player.calls] == [pad["id"]]
    # bouton relâché en dehors : rien
    button.event_generate("<ButtonPress-1>", x=10, y=10)
    button.event_generate("<Leave>")
    button.event_generate("<ButtonRelease-1>", x=900, y=900)
    idle(app)
    assert len(player.calls) == 1


def test_key_change_rebinds_and_reports_conflicts(app, toasts, monkeypatch):
    pad = add_pad(app, "Rire")
    other = add_pad(app, "Hourra", key="num2")
    page = pads_page(app)
    rebinds = []
    real = app.rebind_inputs
    monkeypatch.setattr(app, "rebind_inputs", lambda: rebinds.append(1) or real())
    tile = page.tiles[pad["id"]]
    assert tile.key_picker.choose("num5")
    assert app.cfg.pad(pad["id"])["key"] == "num5" and rebinds
    assert pad_keys(app) == {"num2", "num5"}  # la touche est vraiment branchée
    assert not tile.note.winfo_manager() and toasts.items == []
    # touche déjà prise par un raccourci : prévenu tout de suite, et rappelé sur le bouton
    assert tile.key_picker.choose("f8")
    assert toasts.has("F8 sert aussi pour « Jouer un son »", "warn")
    note = str(tile.note.cget("text")).replace("\u00a0", " ")
    # (ce qui se passe vraiment : le raccourci gagne, le bouton ne part pas)
    assert note == "⚠ F8 sert déjà à « Jouer un son » : ce bouton ne partira pas avec F8."
    assert tile.note.winfo_manager()
    # deux boutons sur la même touche : les deux le disent, avec celui qui part
    assert tile.key_picker.choose("num2")
    assert "le bouton « Hourra »" in str(tile.note.cget("text")).replace("\u00a0", " ")
    assert "le bouton « Rire »" in str(page.tiles[other["id"]].note.cget("text")).replace("\u00a0", " ")
    # la touche pour parler est refusée
    app.cfg["ptt_key"] = "v"
    assert tile.key_picker.choose("v") is False
    assert app.cfg.pad(pad["id"])["key"] == "num2" and toasts.has("Choisis une autre touche", "error")
    # enlever la touche
    tile.key_picker.clear()
    assert app.cfg.pad(pad["id"])["key"] == "" and pad_keys(app) == {"num2"}
    assert not tile.note.winfo_manager() and not page.tiles[other["id"]].note.winfo_manager()
    # une touche changée ailleurs (Réglages) met les avertissements à jour
    app.var("hotkeys.play").set("num2")
    pump(app, 0.2)
    assert "« Jouer un son »" in str(page.tiles[other["id"]].note.cget("text")).replace("\u00a0", " ")


def test_letter_key_on_a_pad_warns_it_also_types(app, toasts):
    """Une lettre, un chiffre ou Espace sur un bouton : le son partirait aussi quand le joueur
    écrit dans Discord ou le tchat du jeu (les boutons jouent même en pause). Prévenu, mais
    la touche est gardée ; F5, F11 et le pavé numérique ne préviennent pas."""
    pad = add_pad(app, "Rire")
    tile = pads_page(app).tiles[pad["id"]]
    assert tile.key_picker.choose("num7") and not toasts.has("sert aussi à écrire")
    assert tile.key_picker.choose("g")
    assert app.cfg.pad(pad["id"])["key"] == "g"
    assert toasts.has("Attention : G sert aussi à écrire.", "warn")
    assert toasts.has("Mieux vaut le pavé numérique, ou une touche comme F5 ou F11.", "warn")


def test_ctrl_or_alt_cannot_be_the_key_of_a_pad(app, toasts):
    """RACCOURCIS-4 : tenues, Ctrl, Alt et Windows empêchent les boutons de partir : elles sont
    refusées comme touche de bouton (le bouton sait qu'il est « pad:<id> »)."""
    from wt_soundboard import inputs

    pad = add_pad(app, "Rire")
    tile = pads_page(app).tiles[pad["id"]]
    assert tile.key_picker.owner() == f"pad:{pad['id']}"
    assert tile.key_picker.choose("alt_l") is False and not app.cfg.pad(pad["id"])["key"]
    assert toasts.has(inputs.MODIFIER_KEY_TEXT, "error")


def test_volume_slider_is_saved(app):
    pad = add_pad(app, "Rire")
    page = pads_page(app)
    tile = page.tiles[pad["id"]]
    assert str(tile.volume_label.cget("text")).replace("\u00a0", " ") == "100 %"
    tile.set_volume(0.52)
    assert app.cfg.pad(pad["id"])["volume"] == pytest.approx(0.5)  # par pas de 5 %
    assert str(tile.volume_label.cget("text")).replace("\u00a0", " ") == "50 %"
    tile.set_volume(9.0)  # UI-PAGES-SONS-1 : 150 % au plus, comme l'éditeur et Mes sons
    assert app.cfg.pad(pad["id"])["volume"] == pytest.approx(1.5)
    assert wait_for(app, lambda: app._save_job is None, 2.0)
    assert '"volume": 1.5' in (app.base / "config.json").read_text(encoding="utf-8")


def test_pad_volume_is_the_same_slider_as_the_editor(app, toasts):
    """UI-PAGES-SONS-1 : une seule règle de volume (Boutons, Mes sons, éditeur) : même limite
    (150 %), donc « 100 % » au même endroit, et le même avertissement au-dessus de 100 %. Un
    ancien réglage à 200 % est relu (et joué) à 150 %."""
    from wt_soundboard import library
    from wt_soundboard.ui.dialogs import editor

    assert pads_mod.VOLUME_MAX == library.VOLUME_MAX == editor.VOLUME_MAX == 1.5
    assert widgets.LOUD_FROM == editor.LOUD_FROM and widgets.loud_warning() == editor.LOUD
    old = add_pad(app, "Ancien", volume=2.0)  # réglé à 200 % par une version d'avant
    pad = add_pad(app, "Rire")
    page = pads_page(app)
    tile = page.tiles[pad["id"]]
    assert float(tile.volume.cget("to")) == pytest.approx(1.5)
    assert isinstance(tile.volume_slider, widgets.Slider)
    assert not tile.volume_slider.loud and str(tile.volume_label.cget("style")) != "Warn.TLabel"
    assert editor.LOUD not in tile.volume_slider.tip_text()
    tile.set_volume(1.2)
    assert app.cfg.pad(pad["id"])["volume"] == pytest.approx(1.2)
    assert tile.volume_slider.loud and str(tile.volume_label.cget("style")) == "Warn.TLabel"
    assert editor.LOUD in tile.volume_slider.tip_text()
    assert toasts.texts("warn") == [editor.LOUD]  # dit une fois en passant au-dessus de 100 %
    tile.set_volume(1.4)
    assert toasts.texts("warn") == [editor.LOUD]  # pas à chaque cran
    tile.set_volume(0.8)
    assert not tile.volume_slider.loud and str(tile.volume_label.cget("style")) != "Warn.TLabel"
    # l'ancien réglage : le curseur montre 150 % et le bouton joue à 150 % (config rangée)
    loud = page.tiles[old["id"]]
    assert str(loud.volume_label.cget("text")).replace("\u00a0", " ") == "150 %"
    assert loud.volume_slider.loud and app.cfg.pad(old["id"])["volume"] == pytest.approx(1.5)
    assert wait_for(app, lambda: app._save_job is None, 2.0)
    assert '"volume": 2.0' not in (app.base / "config.json").read_text(encoding="utf-8")


def test_every_key_picker_refuses_ctrl_alt_and_windows(app, cap, toasts, monkeypatch):
    """REGR-ENTREES-DONNEES-3 : Ctrl, Alt et Windows tenues empêchent les raccourcis de partir
    (et Ctrl seule = s'accroupir dans Hell Let Loose) : refusées avec la même phrase par TOUS
    les choix de touche, pas seulement dans Réglages → Raccourcis. Seule la touche pour parler
    peut en être une."""
    from wt_soundboard import inputs

    monkeypatch.setattr(widgets, "can_press", lambda _name: True)
    pad = add_pad(app, "Rire")
    pads = pads_page(app)
    pickers = {"Tout couper": (pads.stop_key_picker, "hotkey:stop"),
               "bouton": (pads.tiles[pad["id"]].key_picker, f"pad:{pad['id']}")}
    app.show_page("capture")
    pump(app, 0.2)
    pickers["Son du jeu"] = (capture_page(app).key_picker, "hotkey:save_capture")
    app.show_page("artillery")
    pump(app, 0.2)
    arty = app.pages["artillery"]
    pickers["Mesurer sur la carte"] = (arty.map_picker, "hotkey:arty_map")
    pickers["saisie rapide"] = (arty.quick_picker, "hotkey:arty_quick")
    app.show_page("settings")
    pump(app, 0.2)
    settings = app.pages["settings"]
    settings.show_tab("keys")
    pump(app, 0.15)
    assert settings.key_pickers
    for name, picker in settings.key_pickers.items():
        pickers[f"raccourci {name}"] = (picker, f"hotkey:{name}")
    for where, (picker, owner) in pickers.items():
        assert picker.owner() == owner, where
        before = picker.variable.get()
        for key in ("ctrl_l", "ctrl_r", "alt_l", "alt_r", "cmd", "cmd_l"):
            toasts.clear()
            assert picker.choose(key) is False, (where, key)
            assert picker.variable.get() == before, (where, key)
            assert toasts.texts("error") == [inputs.MODIFIER_KEY_TEXT], (where, key)
    assert not any(inputs.is_modifier(k) for k in app.cfg["hotkeys"].values() if k)
    # la touche pour parler, elle, peut être Ctrl (elle est tenue pour parler, pas un raccourci)
    settings.show_tab("audio")
    pump(app, 0.15)
    toasts.clear()
    assert settings.ptt_picker.choose("ctrl_l") is True and app.cfg["ptt_key"] == "ctrl_l"
    assert inputs.MODIFIER_KEY_TEXT not in toasts.texts()


def test_pad_stopped_alone_keeps_the_music_tile_lit(app):
    """Sans « un son à la fois », rappuyer sur un bouton n'arrête que lui (pad_stopped avec
    all=False) : la case de la musique d'un autre bouton reste allumée. all=True (ou absent,
    ancien moteur) : tout a été coupé, toutes les cases s'éteignent."""
    music, rire = add_pad(app, "Musique"), add_pad(app, "Rire")
    page = pads_page(app)
    app.cfg["one_at_a_time"] = False
    page._mark_playing(music["id"], 30.0)
    page._mark_playing(rire["id"], 30.0)
    page.on_event("pad_stopped", {"pad": rire["id"], "label": "Rire", "all": False})
    assert page.tiles[music["id"]].button.playing
    assert not page.tiles[rire["id"]].button.playing
    page._mark_playing(rire["id"], 30.0)
    page.on_event("pad_stopped", {"pad": rire["id"], "label": "Rire", "all": True})
    assert not page.tiles[music["id"]].button.playing
    page._mark_playing(music["id"], 30.0)
    page.on_event("pad_stopped", {"pad": music["id"], "label": "Musique"})
    assert not page.tiles[music["id"]].button.playing and page._playing == {}


def test_stop_all_button(app, toasts, monkeypatch):
    pad = add_pad(app, "Rire")
    page = pads_page(app)
    stops = []
    monkeypatch.setattr(app.engine, "stop_sounds", lambda *a, **k: stops.append(1))
    page._mark_playing(pad["id"], 5.0)
    assert page.tiles[pad["id"]].button.playing
    page.stop_button.invoke()
    assert stops == [1] and not page.tiles[pad["id"]].button.playing

    def boom(*_a, **_k):
        raise RuntimeError("son en panne")

    monkeypatch.setattr(app.engine, "stop_sounds", boom)
    page.stop_button.invoke()
    assert toasts.has("Impossible de couper les sons", "error")


def _note(tile) -> str:
    return str(tile.note.cget("text")).replace("\u00a0", " ")


def test_duplicate_key_notes_say_which_one_really_plays(app, toasts):
    """BOUTONS-2 : « sert aussi pour » laissait croire que la touche lance les deux. La case dit
    maintenant ce qui se passe (même règle que le moteur : raccourci, puis 1er bouton)."""
    first = add_pad(app, "La 440", key="f13")
    second = add_pad(app, "Doublon F13", key="f13")
    stop = add_pad(app, "Sur la touche stop", key="pause")
    page = pads_page(app)
    assert app.cfg["hotkeys"]["stop"] == "pause"
    assert _note(page.tiles[first["id"]]) == (
        "⚠ F13 est aussi sur le bouton « Doublon F13 » : seul celui-ci part.")
    assert _note(page.tiles[second["id"]]) == (
        "⚠ F13 lance déjà le bouton « La 440 » : celui-ci ne partira pas.")
    assert _note(page.tiles[stop["id"]]) == (
        "⚠ Pause Attn sert déjà à « Couper tous les sons » : ce bouton ne partira pas avec "
        "Pause Attn.")
    # la touche de tir : le bouton part (ou s'arrête) à chaque tir
    app.var("fire_key").set("f17")
    page.tiles[second["id"]].key_picker.choose("f17")
    assert _note(page.tiles[second["id"]]) == (
        "⚠ F17 est aussi ta touche de tir : chaque tir lance ou arrête ce bouton, et ton son "
        "de tir ne part pas pendant ce bouton.")
    assert _note(page.tiles[first["id"]]) == ""
    app.var("one_at_a_time", tk.BooleanVar).set(False)
    pump(app, 0.1)
    assert _note(page.tiles[second["id"]]).endswith("en plus de ton son de tir.")
    # une vieille config avec un bouton sur la touche pour parler (le choix est refusé) :
    # ce bouton n'est pas branché, et c'est dit
    app.cfg["ptt_key"] = "f13"
    page.reload()
    assert _note(page.tiles[first["id"]]) == (
        "⚠ F13 est ta touche pour parler : ce bouton ne partira pas. Prends une autre touche.")
    app.rebind_inputs()
    assert "f13" not in app.inputs.dynamic and "f17" in app.inputs.dynamic


def test_stop_key_is_on_the_pads_page(app, toasts, monkeypatch):
    """BOUTONS-1 : la touche « Tout couper » (Pause d'office) se voit et se change sur la page
    Boutons ; la phrase du bas dit qu'un rappui arrête un bouton."""
    add_pad(app, "Rire", key="f13")
    page = pads_page(app)
    assert app.cfg["hotkeys"]["stop"] == "pause" and "pause" in app.inputs.hotkeys
    assert page.stop_key_picker.winfo_ismapped()
    hint = str(page.hint.cget("text"))
    assert "Rappuie sur la touche d'un bouton pour l'arrêter." in hint
    assert "La touche Pause du clavier (en haut à droite" in hint.replace("\u00a0", " ")
    assert "Pas de touche Pause sur ton clavier" in hint.replace("\u00a0", " ")
    assert page.stop_key_picker.choose("f12")
    assert app.cfg["hotkeys"]["stop"] == "f12" and "f12" in app.inputs.hotkeys
    assert "pause" not in app.inputs.hotkeys
    assert "La touche F12 coupe" in str(page.hint.cget("text"))
    page.stop_key_picker.clear()
    pump(app, 0.1)
    assert app.cfg["hotkeys"]["stop"] == ""
    assert "donne une touche à « Tout couper »" in str(page.hint.cget("text")).replace("\u00a0", " ")
    # la même touche que dans Réglages → Raccourcis
    app.var("hotkeys.stop").set("f11")
    pump(app, 0.1)
    assert "La touche F11 coupe" in str(page.hint.cget("text"))
    # la touche, appuyée en jeu : « Couper tous les sons »
    stops = []
    monkeypatch.setattr(app.engine, "stop_sounds", lambda *a, **k: stops.append(1))
    app.inputs._dispatch("f11")
    assert wait_for(app, lambda: stops == [1])


def test_stop_key_name_is_shown_whole(app):
    """La touche de « Tout couper » (Pause d'office) s'écrit « Pause Attn » : la case la
    montrait coupée (« Pause A »), à la taille de l'appli comme à la plus petite fenêtre."""
    from tkinter import font as tkfont

    page = pads_page(app)
    assert app.cfg["hotkeys"]["stop"] == "pause"
    button = page.stop_key_picker.button
    for size in ("1200x760", f"{px(940)}x{px(640)}"):
        app.geometry(size)
        pump(app, 0.3)
        text = str(button.cget("text"))
        assert text == widgets.key_label("pause") == "Pause Attn"
        style = str(button.cget("style")) or "TButton"
        name = widgets.ttk.Style().lookup(style, "font") or "TkDefaultFont"
        font = tkfont.nametofont(name)
        # (une largeur en lettres coupe le texte : ttk ne dessine que « largeur × un chiffre »)
        letters = int(str(button.cget("width")) or 0)
        assert letters <= 0 or letters * font.measure("0") >= font.measure(text), (size, letters)
        assert button.winfo_width() >= font.measure(text), (size, button.winfo_width())


def test_click_again_on_a_playing_pad_stops_it(app, toasts, monkeypatch):
    """BOUTONS-1 : un 2e clic (ou la touche) sur un bouton qui joue l'arrête, au lieu de le
    relancer du début. Vrai moteur ; seul le son est faux (pas de carte son ici)."""
    pad = add_pad(app, "Musique", key="f13")
    page = pads_page(app)
    audio = app.engine.audio
    played, stops, on = [], [], [False]

    def play_file(path, **_kw):
        played.append(path)
        on[0] = True
        return 300.0

    def stop_sounds(preview=True):
        stops.append(preview)
        on[0] = False

    monkeypatch.setattr(audio, "play_file", play_file)
    monkeypatch.setattr(type(audio), "busy", property(lambda self: on[0]))
    monkeypatch.setattr(audio, "stop_sounds", stop_sounds)
    tile = page.tiles[pad["id"]]
    # un double-clic (habitude de beaucoup de joueurs) lance le son, il ne l'arrête pas aussitôt
    tile.button.invoke()
    tile.button.invoke()
    assert wait_for(app, lambda: tile.button.playing)
    started = len(stops)  # (« un son à la fois » coupe ce qui jouait avant de lancer)
    pump(app, 0.2)
    assert len(played) == 1 and len(stops) == started and tile.button.playing
    assert "clique encore pour l'arrêter" in tile._tooltip()
    pump(app, pads_mod.DOUBLE_CLICK)
    tile.button.invoke()
    assert wait_for(app, lambda: not tile.button.playing)
    idle(app)
    assert len(played) == 1 and stops[-1] is False  # arrêté, pas relancé
    assert not app.engine.pad_playing(pad["id"])
    # par la touche du bouton (comme en jeu)
    stops.clear()
    app.inputs._dispatch("f13")
    assert wait_for(app, lambda: tile.button.playing) and len(played) == 2
    app.inputs._dispatch("f13")
    assert wait_for(app, lambda: not tile.button.playing) and len(played) == 2
    assert toasts.texts("error") == []
    idle(app)


def test_pad_key_with_a_vanished_sound_says_so(app, toasts, monkeypatch):
    """BOUTONS-4 : fichier effacé pendant que l'appli tourne, touche appuyée en jeu : la case
    passe à « Son introuvable », un message le dit et un petit son part dans le casque."""
    pad = add_pad(app, "La 880", key="f14")
    page = pads_page(app)
    beeps = []
    monkeypatch.setattr(app, "_feedback", lambda what, nation=None: beeps.append(what))
    tile = page.tiles[pad["id"]]
    assert not tile.button.missing
    app.engine.pad_path(pad).unlink()
    app.inputs._dispatch("f14")
    assert wait_for(app, lambda: tile.button.missing)
    assert _note(tile) == "⚠ Son introuvable"
    assert toasts.has("Le son du bouton « La 880 » est introuvable (La 880.wav).", "warn")
    assert beeps == ["nothing"]
    app.inputs._dispatch("f14")  # martelé : pas de pluie de messages
    pump(app, 0.2)
    assert beeps == ["nothing"] and len(toasts.texts("warn")) == 1


def test_move_a_pad_earlier_or_later(app, toasts):
    """BOUTONS-5 : « ◀ Avant » / « Après ▶ » dans « Modifier » changent la place du bouton
    (gardée dans la config). Le premier bouton d'une touche en double est celui qui part."""
    a = add_pad(app, "A", key="f13")
    b = add_pad(app, "B", key="f13")
    c = add_pad(app, "C")
    page = pads_page(app)
    seen = {}

    def answer(dlg):
        seen["first"] = (dlg.before_button.instate(["disabled"]),
                         dlg.after_button.instate(["disabled"]), str(dlg.place_label.cget("text")))
        dlg.after_button.invoke()
        seen["moved"] = str(dlg.place_label.cget("text"))
        dlg.after_button.invoke()
        seen["last"] = (dlg.after_button.instate(["disabled"]), str(dlg.place_label.cget("text")))
        dlg.after_button.invoke()  # déjà au bout : rien
        dlg.accept()  # « Enregistrer »

    auto_answer(answer)
    page.tiles[a["id"]].edit_button.invoke()
    idle(app)
    assert seen == {"first": (True, False, "1 sur 3"), "moved": "2 sur 3", "last": (True, "3 sur 3")}
    assert [p["id"] for p in app.cfg["pads"]] == [b["id"], c["id"], a["id"]]
    assert page._order == [b["id"], c["id"], a["id"]]
    for i, pad_id in enumerate(page._order):
        info = page.tiles[pad_id].grid_info()
        assert (int(info["row"]), int(info["column"])) == (i // page._columns, i % page._columns)
    # B est maintenant le premier sur F13 : c'est lui qui part, et les cases le disent
    assert _note(page.tiles[a["id"]]) == "⚠ F13 lance déjà le bouton « B » : celui-ci ne partira pas."
    assert page.move(b["id"], -1) is False
    assert wait_for(app, lambda: app._save_job is None, 2.0)
    saved = (app.base / "config.json").read_text(encoding="utf-8")
    assert saved.index(f'"{b["id"]}"') < saved.index(f'"{a["id"]}"')

    # « Annuler » remet le bouton à sa place d'avant (comme pour le nom)
    def cancel(dlg):
        dlg.before_button.invoke()
        dlg.before_button.invoke()
        seen["cancel"] = str(dlg.place_label.cget("text"))
        dlg.cancel()

    auto_answer(cancel)
    page.tiles[a["id"]].edit_button.invoke()
    idle(app)
    assert seen["cancel"] == "1 sur 3"
    assert [p["id"] for p in app.cfg["pads"]] == [b["id"], c["id"], a["id"]]
    assert page._order == [b["id"], c["id"], a["id"]]
    assert _note(page.tiles[a["id"]]) == "⚠ F13 lance déjà le bouton « B » : celui-ci ne partira pas."
    assert "f13" in app.inputs.dynamic


def test_pad_comes_back_with_its_sound_from_the_trash(app, toasts):
    """BOUTONS-3 : « Annuler » raté, appli fermée : remettre le son depuis la corbeille de
    « Mes sons » refait le bouton (nom, touche, volume), au lieu d'un message trompeur."""
    pad = add_pad(app, "Rire du chef", key="f13", volume=1.4)
    other = add_pad(app, "Hourra", key="f14")
    page = pads_page(app)
    page.delete(pad["id"])
    assert app.cfg.pad(pad["id"]) is None
    app.save_now()
    sounds = app.pages["sounds"]
    dlg = sounds.open_trash()
    pump(app, 0.2)
    trashed = list(dlg.lines)[0]
    toasts.clear()
    dlg.restore(trashed)
    pump(app, 0.2)
    back = app.cfg.pad(pad["id"])
    assert back is not None and back["label"] == "Rire du chef" and back["key"] == "f13"
    assert back["volume"] == pytest.approx(1.4) and app.engine.pad_path(back).is_file()
    assert toasts.has("Le bouton « Rire du chef » est revenu, avec sa touche F13.", "ok")
    assert "f13" in app.inputs.dynamic and pad["id"] in page.tiles
    assert app.cfg["pads_trash"] == {}
    dlg.cancel()
    # sa touche a été reprise entre-temps : le bouton revient sans elle, et c'est dit
    page.delete(pad["id"])
    page.tiles[other["id"]].key_picker.choose("f13")
    dlg = sounds.open_trash()
    pump(app, 0.2)
    toasts.clear()
    dlg.restore_all()
    idle(app)
    back = app.cfg.pad(pad["id"])
    assert back is not None and back["key"] == "" and app.cfg.pad(other["id"])["key"] == "f13"
    # (« Tout remettre » dit aussi pourquoi la touche n'est pas revenue)
    assert toasts.has("Le bouton « Rire du chef » est revenu. Sa touche F13 sert maintenant "
                      "ailleurs : donne-lui-en une autre.", "ok")
    assert pad["id"] in page.tiles
    dlg.cancel()
    # un son des boutons sans souvenir (vieille corbeille) : un bouton au nom du fichier
    path = app.engine.pad_path(back)
    app.cfg.remove_pad(back["id"])
    app.cfg["pads_trash"] = {}
    app.engine.library.remove(path)
    app.refresh_library()
    dlg = sounds.open_trash()
    pump(app, 0.2)
    toasts.clear()
    dlg.restore(list(dlg.lines)[0])
    pump(app, 0.2)
    assert [p["label"] for p in app.cfg["pads"]] == ["Hourra", "Rire du chef"]
    assert toasts.has("Le bouton « Rire du chef » est revenu.", "ok")
    dlg.cancel()
    idle(app)
    # « Tout remettre » de plusieurs boutons, dont un a perdu sa touche : c'est dit aussi
    x = add_pad(app, "Klaxon", key="f15")
    y = add_pad(app, "Sirène", key="f16")
    page.delete(x["id"])
    page.delete(y["id"])
    app.var("hotkeys.stop").set("f15")
    pump(app, 0.1)
    dlg = sounds.open_trash()
    pump(app, 0.2)
    toasts.clear()
    dlg.restore_all()
    idle(app)
    assert app.cfg.pad(x["id"])["key"] == "" and app.cfg.pad(y["id"])["key"] == "f16"
    assert toasts.has("2 boutons sont revenus dans « Boutons ». Certains ont perdu leur touche, "
                      "qui sert maintenant ailleurs : donne-leur-en une autre.", "ok")
    dlg.cancel()
    idle(app)


def test_new_pad_from_files(app, toasts, tmp_path, monkeypatch):
    page = pads_page(app)
    good = clips.save_clip(tmp_path / "ailleurs" / "cri_de_guerre.wav", tone(0.8), SR)
    bad = tmp_path / "ailleurs" / "image.png"
    bad.write_bytes(b"\x89PNG")
    monkeypatch.setattr(pads_mod, "ask_files", lambda parent, multiple=True: [str(good), str(bad)])
    auto_answer(lambda dlg: dlg.file_button.invoke())
    page.empty_new_button.invoke()
    idle(app)
    pads = app.cfg["pads"]
    assert [p["label"] for p in pads] == ["cri de guerre"]
    assert pads[0]["file"] == "pads/cri_de_guerre.wav"  # copié dans le dossier de l'appli
    assert app.engine.pad_path(pads[0]).is_file() and good.is_file()
    assert toasts.has("1 bouton ajouté", "ok") and toasts.has("image.png", "error")
    assert list(page.tiles) == [pads[0]["id"]] and not page.empty_card.winfo_manager()
    # annuler la fenêtre, ou n'y choisir aucun fichier : rien ne change
    auto_answer(lambda dlg: dlg.cancel())
    page.new_button.invoke()
    monkeypatch.setattr(pads_mod, "ask_files", lambda parent, multiple=True: [])
    auto_answer(lambda dlg: dlg.file_button.invoke())
    page.new_button.invoke()
    idle(app)
    assert len(app.cfg["pads"]) == 1
    assert wait_for(app, lambda: app._save_job is None, 2.0)
    assert "cri de guerre" in (app.base / "config.json").read_text(encoding="utf-8")


def test_pad_without_key_says_choose(app, toasts, tmp_path, monkeypatch):
    """UI-PAGES-SONS-8 : un bouton sans touche montre « Choisir… » (un bouton, pas la valeur
    « Aucune »), ✕ est grisé (rien à enlever), et le message après l'ajout dit où cliquer."""
    good = clips.save_clip(tmp_path / "ailleurs" / "klaxon.wav", tone(0.5), SR)
    monkeypatch.setattr(pads_mod, "ask_files", lambda parent, multiple=True: [str(good)])
    page = pads_page(app)
    auto_answer(lambda dlg: dlg.file_button.invoke())
    page.empty_new_button.invoke()
    idle(app)
    pad = app.cfg["pads"][0]
    picker = page.tiles[pad["id"]].key_picker
    assert str(picker.button.cget("text")) == widgets.CHOOSE_KEY == "Choisir…"
    assert picker.clear_button.instate(["disabled"])
    assert toasts.has("1 bouton ajouté. Pour le lancer en jeu, clique sur « Choisir… » à côté "
                      "de « Touche ».", "ok")
    assert picker.choose("f14") is True
    assert str(picker.button.cget("text")) == "F14" and not picker.clear_button.instate(["disabled"])
    picker.clear_button.invoke()
    assert app.cfg.pad(pad["id"])["key"] == "" and str(picker.button.cget("text")) == "Choisir…"
    assert picker.clear_button.instate(["disabled"])
    # la touche de « Tout couper » enlevée : pareil
    page.stop_key_picker.clear()
    assert str(page.stop_key_picker.button.cget("text")) == "Choisir…"
    assert page.stop_key_picker.clear_button.instate(["disabled"])


def test_new_pad_from_the_game_sound(app, toasts):
    """UI-PAGES-SONS-9 : « Nouveau bouton » propose aussi « Depuis le son du jeu » (comme Mes
    sons) : la page Son du jeu s'ouvre, et la phrase dit quoi faire ensuite."""
    from wt_soundboard.ui.dialogs import editor
    from wt_soundboard.ui.pages import sounds

    page = pads_page(app)
    seen = {}

    def answer(dlg):
        seen["button"] = str(dlg.capture_button.cget("text"))
        seen["text"] = " ".join(str(w.cget("text")) for w in _labels(dlg)).replace("\u00a0", " ")
        dlg.capture_button.invoke()

    auto_answer(answer)
    page.empty_new_button.invoke()
    pump(app, 0.1)
    assert seen["button"] == pads_mod.CAPTURE_TEXT == sounds.CAPTURE_LONG
    key = widgets.key_label(app.cfg["hotkeys"]["save_capture"])
    assert (f"Une réplique gardée avec {key} : « Rogner et ranger », puis « Sert à : "
            "Un bouton (page Boutons) ».") in seen["text"]
    assert app.current_page == "capture" and app.cfg["pads"] == []
    # « Un bouton (page Boutons) » est bien le nom du choix dans l'éditeur
    assert pads_mod.CAPTURE_USE == editor.PAD_LABEL == "Un bouton (page Boutons)"
    assert f'"{pads_mod.CAPTURE_USE}"' in Path(editor.__file__).read_text(encoding="utf-8")
    # la page Son du jeu le dit aussi
    assert "ou sur un bouton" in capture_mod.CapturePage.subtitle
    # sans touche pour garder : la phrase ne parle pas d'une touche
    app.cfg["hotkeys"]["save_capture"] = ""
    assert page._capture_help().startswith("Une réplique entendue en jeu : ")


def test_new_pad_from_voice_and_effect(app, toasts, monkeypatch):
    page = pads_page(app)
    recorder, editor = [], []
    monkeypatch.setattr(app, "open_recorder", lambda **kw: recorder.append(kw))
    monkeypatch.setattr(app, "open_editor", lambda x, sr, **kw: editor.append((len(x), sr, kw)))
    auto_answer(lambda dlg: dlg.voice_button.invoke())
    page.new_button.invoke()
    assert len(recorder) == 1 and recorder[0]["nation"] == "pads"
    # bruitage : fabriqué hors du fil principal, puis ouvert dans l'éditeur, rangé en bouton
    made = []
    main = threading.get_ident()

    def generate(effect, seed=0):
        made.append((effect, threading.get_ident() == main))
        return tone(0.5), SR

    monkeypatch.setattr(pads_mod.fx, "generate", generate)
    monkeypatch.setattr(pads_mod.fx, "available", lambda *a, **k: True)
    app.fx_ok = True
    seen = {}

    def answer(dlg):
        seen["values"] = list(dlg.fx_combo.cget("values"))
        dlg.fx_var.set("Alarme" if "Alarme" in seen["values"] else seen["values"][1])
        dlg.fx_button.invoke()

    auto_answer(answer)
    page.new_button.invoke()
    idle(app)
    assert len(seen["values"]) == len(pads_mod.fx.EFFECTS)
    assert len(made) == 1 and made[0][1] is False
    assert len(editor) == 1 and editor[0][2]["nation"] == "pads"
    label = pads_mod.fx.EFFECTS[made[0][0]]["label"]
    assert editor[0][2]["name"] == label
    # l'éditeur enregistre le son dans « Boutons » : un bouton apparaît (une seule fois)
    saved = app.engine.library.add_array(tone(0.5), SR, "pads", "", label)
    for on_saved in (editor[0][2]["on_saved"], recorder[0]["on_saved"]):
        on_saved(saved)
    assert [p["label"] for p in app.cfg["pads"]] == [label]
    assert len(page.tiles) == 1
    # un son rangé ailleurs (une nation) ne crée pas de bouton
    elsewhere = app.engine.library.add_array(tone(0.5), SR, "france", "reload", "Chargez")
    editor[0][2]["on_saved"](elsewhere)
    assert len(app.cfg["pads"]) == 1

    # effets en panne : le choix est grisé, et la fabrication explique pourquoi
    app.fx_ok = False
    state = {}

    def look(dlg):
        state["disabled"] = dlg.fx_button.instate(["disabled"])
        state["text"] = " ".join(str(w.cget("text")) for w in _labels(dlg))
        dlg.cancel()

    auto_answer(look)
    page.new_button.invoke()
    assert state["disabled"] is True
    # l'appli est un seul fichier, sans installation : on dit de la retélécharger
    assert "Retélécharge-la." in state["text"] and "nstalle" not in state["text"]
    page.make_effect("canon")
    assert toasts.has("Les bruitages ne marchent pas sur ce PC", "warn")
    assert toasts.has("Retélécharge-la.", "warn") and not toasts.has("nstalle")
    app.fx_ok = True

    def broken(effect, seed=0):
        raise pads_mod.fx.FxError("Les effets ne sont pas disponibles.")

    monkeypatch.setattr(pads_mod.fx, "generate", broken)
    page.make_effect("canon")
    idle(app)
    assert toasts.has("Le bruitage n'a pas pu être fabriqué. Les effets ne sont pas disponibles.",
                      "error")

    def boom(**_kw):
        raise RuntimeError("micro cassé")

    monkeypatch.setattr(app, "open_recorder", boom)
    page.record_voice()
    assert toasts.has("L'enregistrement ne s'ouvre pas", "error")
    idle(app)


def test_edit_dialog_rename_listen_trim(app, toasts, monkeypatch):
    pad = add_pad(app, "Rire", key="num1", volume=0.5)
    page = pads_page(app)
    audio = FakeAudio(app, monkeypatch)
    tile = page.tiles[pad["id"]]
    seen = {}

    def rename(dlg):
        seen["error_before"] = str(dlg.error.cget("style"))
        dlg.var.set("   ")
        dlg.accept()  # nom vide : la fenêtre reste, avec une phrase
        seen["error"] = str(dlg.error.cget("text")) + " / " + str(dlg.error.cget("style"))
        seen["open"] = not dlg.closed
        dlg.listen_button.invoke()
        dlg.var.set("Gros rire")
        dlg.after(250, dlg.accept)

    auto_answer(rename)
    tile.edit_button.invoke()
    idle(app)
    assert seen == {"error_before": "Small.TLabel", "open": True,
                    "error": "Donne un nom au bouton. / Error.TLabel"}
    assert app.cfg.pad(pad["id"])["label"] == "Gros rire" and tile.button.full_text == "Gros rire"
    assert app.cfg.pad(pad["id"])["key"] == "num1"  # le reste n'a pas bougé
    assert len(audio.previews) == 1 and audio.previews[0][2] is False  # casque, hors fil principal
    assert audio.stops >= 1  # l'écoute s'arrête quand la fenêtre se ferme

    opened = []
    monkeypatch.setattr(app, "open_editor", lambda x, sr, **kw: opened.append((len(x), sr, kw)))
    auto_answer(lambda dlg: dlg.trim_button.invoke())
    tile.edit_button.invoke()
    idle(app)
    assert len(opened) == 1
    n, sr, kw = opened[0]
    assert kw["nation"] == "pads" and kw["name"] == "Gros rire"
    assert Path(kw["source_path"]) == app.engine.pad_path(app.cfg.pad(pad["id"]))
    # annuler ne change rien
    auto_answer(lambda dlg: (dlg.var.set("Autre"), dlg.cancel()))
    tile.edit_button.invoke()
    idle(app)
    assert app.cfg.pad(pad["id"])["label"] == "Gros rire"


def test_edit_dialog_change_file(app, toasts, tmp_path, monkeypatch):
    pad = add_pad(app, "Rire")
    twin = app.cfg.add_pad(label="Rire bis", file=pad["file"])
    page = pads_page(app)
    old = app.engine.pad_path(pad)
    new_src = clips.save_clip(tmp_path / "ailleurs" / "Autre rire.wav", tone(0.7, 500.0), SR)
    monkeypatch.setattr(pads_mod, "ask_files", lambda parent, multiple=True: [str(new_src)])
    auto_answer(lambda dlg: dlg.file_button.invoke())
    page.tiles[pad["id"]].edit_button.invoke()
    idle(app)
    assert app.cfg.pad(pad["id"])["file"] == "pads/Autre rire.wav"
    assert old.is_file()  # un autre bouton s'en sert encore : il reste en place
    assert toasts.has("a son nouveau son.", "ok") and not toasts.has("corbeille")
    # le deuxième bouton change aussi : l'ancien son ne sert plus, il part à la corbeille
    auto_answer(lambda dlg: dlg.file_button.invoke())
    page.tiles[twin["id"]].edit_button.invoke()
    idle(app)
    assert not old.exists() and [p.name for p in app.engine.library.trash()] == ["Rire.wav"]
    assert toasts.has("L'ancien est dans la corbeille", "ok")
    # un fichier illisible est refusé avec une phrase, le bouton garde son son
    bad = tmp_path / "ailleurs" / "faux.wav"
    bad.write_bytes(b"pas un son")
    monkeypatch.setattr(pads_mod, "ask_files", lambda parent, multiple=True: [str(bad)])
    before = app.cfg.pad(pad["id"])["file"]
    auto_answer(lambda dlg: dlg.file_button.invoke())
    page.tiles[pad["id"]].edit_button.invoke()
    idle(app)
    assert app.cfg.pad(pad["id"])["file"] == before
    assert toasts.has("Ce fichier n'a pas pu être ajouté. faux.wav", "error")


def test_edit_dialog_for_a_missing_sound(app, toasts):
    pad = add_pad(app, "Perdu")
    app.engine.pad_path(pad).unlink()
    page = pads_page(app)
    seen = {}

    def look(dlg):
        seen["listen"] = dlg.listen_button.instate(["disabled"])
        seen["trim"] = dlg.trim_button.instate(["disabled"])
        seen["file"] = dlg.file_button.instate(["disabled"])
        dlg.cancel()

    auto_answer(look)
    page.tiles[pad["id"]].edit_button.invoke()
    assert seen == {"listen": True, "trim": True, "file": False}


def test_delete_goes_to_trash_and_can_be_undone(app, toasts, monkeypatch):
    first = add_pad(app, "Rire", key="num1")
    second = add_pad(app, "Hourra", key="num2")
    page = pads_page(app)
    path = app.engine.pad_path(first)
    page.tiles[first["id"]].delete_button.invoke()
    assert [p["id"] for p in app.cfg["pads"]] == [second["id"]]
    assert not path.exists() and [p.name for p in app.engine.library.trash()] == ["Rire.wav"]
    assert pad_keys(app) == {"num2"}  # sa touche ne fait plus rien
    assert list(page.tiles) == [second["id"]]
    assert toasts.has("Bouton « Rire » enlevé. Son fichier est dans la corbeille.", "info")
    toasts.action("enlevé")[1]()  # « Annuler »
    assert [p["id"] for p in app.cfg["pads"]] == [first["id"], second["id"]]  # à sa place
    assert path.is_file() and app.engine.library.trash() == []
    assert pad_keys(app) == {"num1", "num2"}
    assert page._order == [first["id"], second["id"]] and not page.tiles[first["id"]].button.missing
    # un bouton dont le fichier est ailleurs sur le disque : le fichier n'est pas touché
    outside = clips.save_clip(app.base / "ailleurs" / "dehors.wav", tone(0.3), SR)
    far = app.cfg.add_pad(label="Dehors", file=str(outside))
    page.reload()
    page.tiles[far["id"]].delete_button.invoke()
    assert outside.is_file() and toasts.has("Bouton « Dehors » enlevé.", "info")
    assert not toasts.has("Bouton « Dehors » enlevé. Son fichier")
    idle(app)


def test_trim_a_sound_from_outside_works_on_a_copy(app, toasts, monkeypatch):
    """« Rogner, effets… » sur un son pris hors de l'appli : copie rangée, original intact."""
    outside = clips.save_clip(app.base / "ailleurs" / "Rire perso.wav", tone(0.5), SR)
    pad = app.cfg.add_pad(label="Rire", file=str(outside), key="num1")
    app.rebind_inputs()
    page = pads_page(app)
    opened = []
    monkeypatch.setattr(app, "open_editor", lambda x, sr, **kw: opened.append(kw))
    page.trim(pad["id"])
    idle(app)
    assert len(opened) == 1
    source = Path(opened[0]["source_path"])
    assert source.parent.resolve() == app.cfg.pads_path.resolve() and source.is_file()
    assert app.cfg.pad(pad["id"])["file"] == app.cfg.pad_file(source)
    assert app.cfg.pad(pad["id"])["key"] == "num1" and len(app.cfg["pads"]) == 1
    assert outside.is_file()  # le fichier d'origine n'est pas touché
    page.trim(pad["id"])  # la deuxième fois, plus de copie : c'est déjà le bon fichier
    idle(app)
    assert Path(opened[1]["source_path"]) == source
    assert len(list(app.cfg.pads_path.glob("*.wav"))) == 1


def test_trim_from_outside_through_the_real_editor_keeps_one_pad(app, toasts, monkeypatch):
    editor = pytest.importorskip("wt_soundboard.ui.dialogs.editor")
    FakeAudio(app, monkeypatch)
    outside = clips.save_clip(app.base / "ailleurs" / "Rire perso.wav", tone(1.0), SR)
    pad = app.cfg.add_pad(label="Rire", file=str(outside), key="num1")
    app.rebind_inputs()
    page = pads_page(app)
    page.trim(pad["id"])
    dlg = _real_editor(app)
    # « Remplacer » l'ancien son quand l'éditeur le demande
    widgets.Dialog.auto = lambda d: None if isinstance(d, editor.EditorDialog) else \
        d.after(50, lambda: d.close("replace"))
    dlg.save_button.invoke()
    assert wait_for(app, lambda: dlg.closed, 30.0)
    idle(app)
    widgets.Dialog.auto = None
    pads = app.cfg["pads"]
    assert [(p["id"], p["label"], p["key"]) for p in pads] == [(pad["id"], "Rire", "num1")]
    assert app.engine.pad_path(pads[0]).is_file() and list(page.tiles) == [pad["id"]]
    assert outside.is_file()


def test_undo_finds_a_sound_shared_with_another_removed_pad(app, toasts):
    first = add_pad(app, "Rire", key="num1")
    second = app.cfg.add_pad(label="Rire bis", file=first["file"], key="num2")
    app.rebind_inputs()
    page = pads_page(app)
    path = app.engine.pad_path(first)
    page.delete(first["id"])  # le fichier reste : l'autre bouton s'en sert
    undo_first = toasts.action("Bouton « Rire » enlevé")[1]
    assert path.is_file()
    page.delete(second["id"])  # cette fois il part à la corbeille
    undo_second = toasts.action("Bouton « Rire bis » enlevé")[1]
    assert not path.exists() and len(app.engine.library.trash()) == 1
    undo_first()  # le premier revient AVEC son son, repris dans la corbeille
    assert path.is_file() and not page.tiles[first["id"]].button.missing
    assert toasts.has("Le bouton « Rire » est revenu.", "ok") and not toasts.has("mais pas")
    undo_second()  # le second retrouve le même fichier, sans erreur
    assert not page.tiles[second["id"]].button.missing
    assert app.engine.pad_path(app.cfg.pad(second["id"])) == path
    assert app.engine.library.trash() == [] and pad_keys(app) == {"num1", "num2"}
    # le son a disparu de la corbeille entre-temps : le bouton revient, et c'est dit
    page.delete(first["id"])
    page.delete(second["id"])
    undo = toasts.action("Bouton « Rire bis » enlevé")[1]
    for lost in app.engine.library.trash():
        lost.unlink()
    toasts.clear()
    undo()
    assert app.cfg.pad(second["id"]) is not None and page.tiles[second["id"]].button.missing
    assert toasts.has("Le bouton « Rire bis » est revenu, mais pas son son. Regarde la "
                      "corbeille de la page « Mes sons ».", "warn")
    idle(app)


def test_many_pads_are_built_in_batches(app):
    page = pads_page(app)
    path = app.engine.library.add_array(tone(0.2), SR, "pads", "", "Bip")
    count = pads_mod.BATCH * 2 + 5
    pads = [app.cfg.add_pad(label=f"Bip {i}", file=app.cfg.pad_file(path)) for i in range(count)]
    app.rebind_inputs()
    page.reload()
    assert len(page.tiles) == pads_mod.BATCH and page.tiles_pending()  # la suite arrive
    assert wait_for(app, lambda: not page.tiles_pending())
    assert list(page.tiles) == [p["id"] for p in pads]
    columns = page._columns
    for i, pad in enumerate(pads):
        info = page.tiles[pad["id"]].grid_info()
        assert (int(info["row"]), int(info["column"])) == (i // columns, i % columns)
    page.delete(pads[0]["id"])  # tout se décale d'une case
    for i, pad in enumerate(pads[1:]):
        info = page.tiles[pad["id"]].grid_info()
        assert (int(info["row"]), int(info["column"])) == (i // columns, i % columns)
    idle(app)


def test_pads_follow_changes_made_elsewhere(app):
    pad = add_pad(app, "Rire")
    page = pads_page(app)
    app.show_page("home")
    # une autre page (l'éditeur, Mes sons) ajoute, renomme, enlève
    other = add_pad(app, "Hourra")
    app.cfg.pad(pad["id"])["label"] = "Rire gras"
    app.refresh_library()
    pump(app, 0.1)
    assert list(page.tiles) == [pad["id"], other["id"]]
    assert page.tiles[pad["id"]].button.full_text == "Rire gras"
    app.engine.pad_path(other).unlink()
    app.cfg.remove_pad(pad["id"])
    app.show_page("pads")
    pump(app, 0.2)
    assert list(page.tiles) == [other["id"]] and page.tiles[other["id"]].button.missing


def test_closing_while_a_pad_is_starting(tmp_path, monkeypatch):
    """Fermer l'appli pendant qu'un son se lance et qu'un fichier se copie : ni plantage ni fil oublié."""
    a = app_mod.App(tmp_path, network=False, listen=False, strict_threads=True)
    a.geometry("+0+0")
    pump(a, 0.15)
    pad = add_pad(a, "Rire")
    page = pads_page(a)
    FakePlayer(a, monkeypatch, delay=0.4)
    src = clips.save_clip(tmp_path / "ailleurs" / "long.wav", tone(1.0), SR)
    real = a.engine.library.add_file

    def slow(*args, **kwargs):
        time.sleep(0.4)
        return real(*args, **kwargs)

    monkeypatch.setattr(a.engine.library, "add_file", slow)
    monkeypatch.setattr(pads_mod, "ask_files", lambda parent, multiple=True: [str(src)])
    page.tiles[pad["id"]].button.invoke()
    page.add_files()
    pump(a, 0.05)
    errors, violations = list(a.errors), list(a.thread_violations)
    a.close()
    assert a.live_threads() == [] and errors == [] and violations == []


# ================================================================ avec le vrai éditeur de son
def _real_editor(app):
    """La fenêtre de l'éditeur qui vient de s'ouvrir (essai sauté si l'éditeur n'est pas là)."""
    editor = pytest.importorskip("wt_soundboard.ui.dialogs.editor")
    assert wait_for(app, lambda: isinstance(widgets.Dialog.current, editor.EditorDialog), 10.0)
    return widgets.Dialog.current


def test_capture_goes_through_the_real_editor(app, cap, toasts, monkeypatch):
    pytest.importorskip("wt_soundboard.ui.dialogs.editor")
    FakeAudio(app, monkeypatch)
    app.set_nation("germany")  # nation sûre (drapeau cliqué) : l'éditeur la reprend
    page = capture_page(app)
    folder = app.cfg.captures_path
    folder.mkdir(parents=True, exist_ok=True)
    one = clips.save_clip(folder / "Capture 20-12-2026 21h05m09.wav", tone(2.0), 48000)
    page.reload()
    assert wait_for(app, lambda: len(page._rows) == 1)
    page._rows[one]["edit"].invoke()
    dlg = _real_editor(app)
    assert dlg.name_var.get() == "Réplique"
    dlg.save_button.invoke()
    assert wait_for(app, lambda: dlg.closed, 30.0)
    idle(app)
    stored = sorted(p.name for p in (app.cfg.sounds_path / "germany" / "reload").glob("*.wav"))
    assert stored == ["Réplique.wav"]  # rangé avec les sons de la nation en cours
    assert one.is_file()  # la capture d'origine reste dans la liste
    assert app.cfg["pads"] == []


def test_new_effect_pad_through_the_real_editor(app, toasts, monkeypatch):
    pytest.importorskip("wt_soundboard.ui.dialogs.editor")
    FakeAudio(app, monkeypatch)
    page = pads_page(app)
    monkeypatch.setattr(pads_mod.fx, "generate", lambda effect, seed=0: (tone(0.8), SR))
    monkeypatch.setattr(pads_mod.fx, "available", lambda *a, **k: True)
    app.fx_ok = True
    page.make_effect("culasse")
    dlg = _real_editor(app)
    dlg.save_button.invoke()
    assert wait_for(app, lambda: dlg.closed, 30.0)
    idle(app)
    label = pads_mod.fx.EFFECTS["culasse"]["label"]
    pads = app.cfg["pads"]
    assert [p["label"] for p in pads] == [label]  # un seul bouton, pas deux
    assert app.engine.pad_path(pads[0]).is_file()
    assert list(page.tiles) == [pads[0]["id"]] and not page.tiles[pads[0]["id"]].button.missing


def test_region_nation_template_never_guesses_the_nation(app):
    """« Reconnaître ma nation » (Réglages, photo de l'écran) : sans nation sûre, la liste est
    vide et il faut la choisir ; ni « États-Unis » (la valeur de départ), ni une nation choisie
    à la main un jour. Avec une nation sûre (drapeau cliqué, F10, lue dans le jeu), elle est là."""
    from wt_soundboard.ui.dialogs import region

    picture = np.full((360, 640, 3), 90, np.uint8)
    app.cfg["nation_mode"], app.cfg["manual_nation"], app.cfg["last_nation"] = "auto", "italy", ""
    app.engine.nation = None
    assert app.known_nation() is None and app.current_nation() == "italy"
    dialog = region.open_region(app, picture, (640, 360))
    pump(app, 0.2)
    try:
        assert dialog.nation.get() == ""
        dialog.kind.set("nation")
        dialog._update_form()  # noqa: SLF001 - comme un clic sur « Reconnaître ma nation »
        assert dialog.select(10, 10, 60, 40)
        dialog.save()
        assert not dialog.closed and app.cfg["templates"] == []
        assert "Choisis une nation dans la liste." in str(dialog.info.cget("text"))
    finally:
        dialog.cancel()
    app.cfg["last_nation"] = "germany"
    dialog = region.open_region(app, picture, (640, 360))
    pump(app, 0.2)
    try:
        assert dialog.nation.get() == "Allemagne"
    finally:
        dialog.cancel()
    pump(app, 0.1)
