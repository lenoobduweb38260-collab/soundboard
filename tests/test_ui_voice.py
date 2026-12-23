"""Essais de la page « Ma voix » (effet radio en direct, musique de fond d'une application).

À lancer avec un écran : ``xvfb-run -a pytest tests/test_ui_voice.py``. Sans écran (ou sans
sv-ttk), tout le fichier est sauté. Il n'y a pas de carte son ici : le direct du moteur
(``engine.audio``) et la liste des applications (``appaudio``) sont remplacés par de faux objets.
Chaque essai vérifie à la fin : aucune erreur attrapée, aucun fil fautif, aucun fil encore vivant.
"""

from __future__ import annotations

import threading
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

import numpy as np  # noqa: E402

from wt_soundboard import appaudio  # noqa: E402
from wt_soundboard.audio import MUSIC_PROBLEM, RADIO_PROBLEM, LiveError  # noqa: E402
from wt_soundboard.ui import app as app_mod  # noqa: E402
from wt_soundboard.ui import widgets  # noqa: E402
from wt_soundboard.ui.pages import voice as voice_mod  # noqa: E402
from wt_soundboard.ui.pages.base import ErrorPage  # noqa: E402

OLD_WINDOWS = ("Ton Windows est trop ancien : il faut Windows 11 pour reprendre le son "
               "d'une seule application.")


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
    return bool(condition())


class FakeLive:
    """Le « direct » du moteur, sans matériel : remplace les fonctions de ``engine.audio``."""

    def __init__(self, app, monkeypatch):
        self.app = app
        self.main = threading.get_ident()
        self.applied = 0
        self.apply_error: Exception | None = None
        self.levels = {"mic": 0.0, "out": 0.0, "music": 0.0, "monitor": 0.0, "preview": 0.0}
        self.radio = {"available": True, "reason": "", "error": None, "talking": False}
        self.music = {"available": True, "reason": "", "error": None, "attached": False,
                      "level": 0.0, "status": ""}
        self.capture_result: object = (0.3 * np.ones(4800, np.float32), 48000)
        self.capture_gate: threading.Event | None = None  # attendre avant de rendre la voix
        self.capture_calls: list[tuple[float, bool]] = []  # (secondes, hors du fil principal)
        self.preview_result = 0.35
        self.preview_reason: str | None = None
        self.preview_calls: list[tuple[int, int, bool]] = []
        self.preview_until = 0.0  # heure de fin de la réécoute en cours
        self.stopped = 0
        audio = app.engine.audio
        # ``previewing`` est une propriété de la classe : remplacée là (rendue à la fin de l'essai)
        monkeypatch.setattr(type(audio), "previewing",
                            property(lambda _audio: time.monotonic() < self.preview_until))
        self.talking = False  # « tu parles » d'après le détecteur du son (engine.voice_talking)
        monkeypatch.setattr(type(audio), "voice_talking", property(lambda _audio: self.talking))
        monkeypatch.setattr(audio, "apply_live_settings", self.apply_live_settings, raising=True)
        monkeypatch.setattr(audio, "levels", lambda: dict(self.levels), raising=True)
        monkeypatch.setattr(audio, "radio_status", self.radio_status, raising=True)
        monkeypatch.setattr(audio, "music_status", self.music_status, raising=True)
        monkeypatch.setattr(audio, "capture_mic", self.capture_mic, raising=True)
        monkeypatch.setattr(audio, "preview", self.preview, raising=True)
        monkeypatch.setattr(audio, "stop_preview", self.stop_preview, raising=True)

    def apply_live_settings(self) -> None:
        self.applied += 1
        if self.apply_error is not None:
            raise self.apply_error

    def radio_status(self) -> dict:
        on = bool(self.app.cfg.get("radio_enabled"))
        out = dict(self.radio, enabled=on)
        out["active"] = on and out["available"] and not out["reason"]
        out["talking"] = bool(out["active"] and self.radio["talking"])
        out["status"] = out["reason"] or ("Effet radio en marche." if out["active"]
                                          else "Effet radio coupé.")
        return out

    def music_status(self) -> dict:
        on = bool(self.app.cfg.get("music_enabled"))
        exe = self.app.cfg.get("music_app", "")
        out = dict(self.music, enabled=on, app=exe)
        if not out["available"]:
            out["status"] = out["reason"]
        elif not on:
            out["status"] = "Musique coupée."
        elif out["error"]:
            out["status"] = out["error"]
        elif not exe:
            out["status"] = "Aucune application n'est choisie pour la musique."
        elif not out["status"]:
            name = appaudio.pretty_name(exe)
            out["status"] = (f"{name} : branché, tes coéquipiers entendent la musique." if out["attached"]
                             else f"En attente de {name}… Lance-le et mets de la musique.")
        return out

    def capture_mic(self, seconds: float):
        self.capture_calls.append((float(seconds), threading.get_ident() != self.main))
        if self.capture_gate is not None:
            self.capture_gate.wait(10)
        if isinstance(self.capture_result, Exception):
            raise self.capture_result
        return self.capture_result

    def preview(self, x, sr=None) -> float:
        self.preview_calls.append((len(x), int(sr or 0), threading.get_ident() != self.main))
        self.app.engine.audio.preview_error = self.preview_reason
        self.preview_until = time.monotonic() + max(0.0, float(self.preview_result))
        return self.preview_result

    def stop_preview(self) -> None:
        self.stopped += 1
        self.preview_until = 0.0


def fake_apps(monkeypatch, apps, calls=None):
    """Remplace ``appaudio.list_audio_apps`` (``apps`` : liste, ou exception à lever)."""
    main = threading.get_ident()

    def listing(*_args, **_kwargs):
        if calls is not None:
            calls.append(threading.get_ident() != main)
        if isinstance(apps, Exception):
            raise apps
        return list(apps)

    monkeypatch.setattr(appaudio, "list_audio_apps", listing)


def some_apps() -> list:
    return [appaudio.AppInfo(4120, "chrome.exe", "Google Chrome", "YouTube", True),
            appaudio.AppInfo(77, "vlc.exe", "VLC", "", False),
            appaudio.AppInfo(888, "Spotify.exe", "Spotify", "Daft Punk", True),
            appaudio.AppInfo(99, "Discord.exe", "Discord", "", False),
            appaudio.AppInfo(5, "aces.exe", "War Thunder", "", True)]


def toast_texts(app) -> list[str]:
    return [toast.text for toast in app.toasts.toasts]


def make_app(tmp_path):
    a = app_mod.App(tmp_path, network=False, listen=False, strict_threads=True)
    a.geometry("+0+0")
    pump(a, 0.15)
    return a


@pytest.fixture
def app(tmp_path):
    a = make_app(tmp_path)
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
def live(app, monkeypatch):
    """Tout est branché (faux micro, micro), rien n'est allumé, aucune application."""
    fake = FakeLive(app, monkeypatch)
    fake_apps(monkeypatch, [])
    page = app.pages["voice"]
    monkeypatch.setattr(page, "_hardware", lambda: ("", True, True))
    monkeypatch.setattr(page, "LISTEN_SECONDS", 0.3)
    return fake


def open_page(app):
    app.show_page("voice")
    pump(app, 0.3)
    return app.pages["voice"]


# ---------------------------------------------------------------- fonctions sans écran
def test_radio_view_gives_a_dot_and_a_sentence():
    view = voice_mod.radio_view
    assert view({"available": True, "enabled": False, "status": "Effet radio coupé."}) == (
        "off", "Effet radio coupé.")
    assert view({"available": True, "enabled": True, "active": True,
                 "status": "Effet radio en marche."}) == ("ok", "Effet radio en marche.")
    assert view({"available": True, "enabled": True, "active": False,
                 "status": "L'effet radio se prépare…"})[0] == "busy"
    assert view({"available": True, "enabled": True, "reason": "Je ne trouve pas ton micro.",
                 "status": "Je ne trouve pas ton micro."}) == ("warn", "Je ne trouve pas ton micro.")
    assert view({"available": False, "reason": "Il manque un composant.", "enabled": False,
                 "status": "Il manque un composant."}) == ("warn", "Il manque un composant.")
    assert view({"available": True, "enabled": True, "error": "Coupé.", "reason": "Coupé.",
                 "status": "Coupé."}) == ("error", "Coupé.")
    # le cœur a coupé l'effet, la page a remis l'interrupteur à l'arrêt : le message reste
    assert view({"available": True, "enabled": False, "status": "Effet radio coupé."},
                "Gros problème.") == ("error", "Gros problème.")
    assert view({})[1]  # jamais de phrase vide


def test_music_view_gives_a_dot_and_a_sentence():
    view = voice_mod.music_view
    assert view({"available": True, "enabled": False, "status": "Musique coupée."}) == (
        "off", "Musique coupée.")
    assert view({"available": True, "enabled": True, "app": "Spotify.exe", "attached": True,
                 "status": "Spotify : branché, tes coéquipiers entendent la musique."}) == ("ok", "Spotify : branché, tes coéquipiers entendent la musique.")
    assert view({"available": True, "enabled": True, "app": "Spotify.exe", "attached": False,
                 "status": "En attente de Spotify…"}) == ("busy", "En attente de Spotify…")
    assert view({"available": True, "enabled": True, "app": "",
                 "status": "Aucune application n'est choisie pour la musique."})[0] == "warn"
    assert view({"available": True, "enabled": True, "app": "Spotify.exe", "error": "Raté.",
                 "status": "Raté."}) == ("error", "Raté.")
    assert view({"available": False, "reason": OLD_WINDOWS, "status": OLD_WINDOWS}) == (
        "warn", OLD_WINDOWS)


def test_music_view_is_not_green_when_nothing_plays():
    """MUSIQUE-1 : branché, mais Spotify ne joue rien (pause, coupé ou baissé à zéro dans le
    mélangeur de Windows). Avant : pastille verte « tes coéquipiers entendent la musique »."""
    view = voice_mod.music_view
    silent = appaudio._msg_silent("Spotify")
    assert view({"available": True, "enabled": True, "app": "Spotify.exe", "attached": True,
                 "silent": True, "status": silent}) == ("warn", silent)
    # même si le texte du cœur n'a pas suivi : jamais de vert
    kind, text = view({"available": True, "enabled": True, "app": "Spotify.exe",
                       "attached": True, "silent": True,
                       "status": "Spotify : branché, tes coéquipiers entendent la musique."})
    assert kind == "warn" and text == silent
    assert "ne joue rien" in text and "n'entendent pas" in text
    assert view({"available": True, "enabled": True, "app": "Spotify.exe", "attached": True,
                 "silent": False, "status": "ok"})[0] == "ok"
    assert view({"available": True, "enabled": False, "status": "Musique coupée."},
                "Musique en panne.") == ("error", "Musique en panne.")
    assert view({})[1]


def test_order_apps_spotify_first_never_the_game():
    rows = voice_mod.order_apps(some_apps())
    assert [exe for exe, _ in rows] == ["Spotify.exe", "chrome.exe", "vlc.exe", "Discord.exe"]
    assert rows[0][1] == "Spotify — joue en ce moment"
    assert rows[2][1] == "VLC"
    # le programme déjà choisi reste proposé même s'il ne tourne pas
    rows = voice_mod.order_apps(some_apps()[:2], "Deezer.exe")
    assert rows[-1] == ("Deezer.exe", "Deezer — pas lancé")
    assert voice_mod.order_apps([], "") == []
    # deux programmes du même nom : on voit lequel est lequel ; une entrée cassée est ignorée
    twins = [appaudio.AppInfo(1, "a.exe", "Lecteur", "", False),
             appaudio.AppInfo(2, "b.exe", "Lecteur", "", False), object(), None]
    assert [label for _, label in voice_mod.order_apps(twins)] == ["Lecteur (a.exe)",
                                                                   "Lecteur (b.exe)"]


# ---------------------------------------------------------------- la page
def test_page_builds_with_the_expected_controls(app, live):
    page = open_page(app)
    assert isinstance(page, voice_mod.VoicePage) and not isinstance(page, ErrorPage)
    assert page.title_label.cget("text") == "Ma voix"
    assert page.radio_switch.cget("text") == "Parler comme dans une radio"
    assert page.music_switch.cget("text") == "Mettre le son d'une application derrière ma voix"
    assert page.squelch_check.cget("text") == "Clic de talkie au début et à la fin"
    assert page.duck_check.cget("text") == "Baisser la musique quand un son joue"
    assert "M'écouter" in page.listen_button.cget("text")
    assert "Actualiser" in page.refresh_button.cget("text")
    # réglages de départ = ceux de la config
    assert page.radio_on.get() is False and page.music_on.get() is False
    assert abs(page.radio_amount.get() - 0.6) < 1e-6 and abs(page.music_volume.get() - 0.25) < 1e-6
    assert page.radio_dot.text == "Effet radio coupé." and page.radio_dot.kind == "off"
    assert page.music_dot.text == "Musique coupée." and page.music_dot.kind == "off"
    assert not page.notice.winfo_manager()  # tout est branché : pas d'alerte
    assert page.music_settings.winfo_manager() and not page.music_blocked.winfo_manager()


def test_every_radio_setting_is_saved_and_applied(app, live):
    page = open_page(app)
    seen = live.applied
    page.radio_switch.invoke()
    assert app.cfg["radio_enabled"] is True and live.applied == seen + 1
    wait_for(app, lambda: page.radio_dot.kind == "ok")
    assert page.radio_dot.text == "Effet radio en marche."

    # un curseur : comme un glissement de souris (la valeur est arrondie par le curseur, le son
    # est prévenu à chaque valeur rangée)
    seen = live.applied
    page.amount_slider.scale.set(0.83)
    assert app.cfg["radio_amount"] == pytest.approx(0.85) and live.applied > seen
    seen = live.applied
    page.crackle_slider.scale.set(0.0)
    assert app.cfg["radio_crackle"] == 0.0 and live.applied > seen
    seen = live.applied
    page.squelch_check.invoke()
    assert app.cfg["radio_squelch"] is False and live.applied == seen + 1

    page.radio_switch.invoke()
    assert app.cfg["radio_enabled"] is False and live.applied == seen + 2
    wait_for(app, lambda: page.radio_dot.kind == "off")
    # une valeur hors bornes écrite dans la variable est ramenée entre 0 et 1
    page.radio_amount.set(7.0)
    assert app.cfg["radio_amount"] == 1.0


def test_every_music_setting_is_saved_and_applied(app, live):
    page = open_page(app)
    seen = live.applied
    page.music_switch.invoke()
    assert app.cfg["music_enabled"] is True and live.applied == seen + 1
    wait_for(app, lambda: page.music_dot.kind == "warn")
    assert page.music_dot.text == "Aucune application n'est choisie pour la musique."
    seen = live.applied
    page.volume_slider.scale.set(0.52)
    assert app.cfg["music_volume"] == pytest.approx(0.5) and live.applied > seen
    seen = live.applied
    page.duck_check.invoke()
    assert app.cfg["music_duck"] is False and live.applied == seen + 1
    page.music_switch.invoke()
    assert app.cfg["music_enabled"] is False and live.applied == seen + 2


def test_music_ducks_when_you_talk_setting_is_saved_and_applied(app, live):
    page = open_page(app)
    assert page.duck_voice_check.cget("text") == "Baisser la musique quand je parle"
    assert page.music_duck_voice.get() is True and app.cfg["music_duck_voice"] is True  # par défaut
    assert app.cfg["music_duck_db"] == -12.0 and page.duck_slider.value_label.cget("text") == "−75 %"
    assert page.duck_hint.cget("text") == "Elle remonte toute seule quand tu te tais."
    seen = live.applied
    page.duck_voice_check.invoke()
    assert app.cfg["music_duck_voice"] is False and live.applied == seen + 1
    # « De combien » : vers la droite, elle baisse plus ; rangé en dB entiers, bornés
    seen = live.applied
    page.duck_slider.scale.set(-20.4)
    assert app.cfg["music_duck_db"] == -20.0 and live.applied > seen
    assert page.duck_slider.value_label.cget("text") == "−90 %"
    page.music_duck_db.set(-80.0)
    assert app.cfg["music_duck_db"] == -30.0
    page.music_duck_db.set(0.0)
    assert app.cfg["music_duck_db"] == -3.0
    assert voice_mod.duck_text(-6) == "−50 %" and voice_mod.duck_text("x") == ""
    # les deux baisses décochées : le curseur ne sert plus, il est grisé
    assert page.duck_slider.scale.instate(["!disabled"])
    page.duck_check.invoke()
    assert page.duck_slider.scale.instate(["disabled"])
    page.duck_voice_check.invoke()
    assert app.cfg["music_duck_voice"] is True and page.duck_slider.scale.instate(["!disabled"])
    assert app.save_now()
    from wt_soundboard.config import Config
    again = Config(app.cfg.path)
    assert again["music_duck_voice"] is True and again["music_duck_db"] == -3.0
    assert again["music_duck"] is False


def test_talk_light_and_meters_follow_the_engine(app, live):
    page = open_page(app)
    assert page.talk_dot.text == "Tu ne parles pas" and page.talk_dot.kind == "off"
    live.levels.update(mic=0.4, music=0.2)
    live.talking = True
    assert wait_for(app, lambda: page.talk_dot.kind == "ok")
    assert page.talk_dot.text == "Tu parles"
    assert page.mic_meter.level > 0.5 and page.music_meter.level > 0.3
    live.talking = False
    assert wait_for(app, lambda: page.talk_dot.text == "Tu ne parles pas")


def test_talk_light_keeps_the_same_rule_when_the_effect_is_switched_on(app, live):
    """RADIO-4 : le voyant suit le détecteur du son (le même que la musique qui baisse), effet
    radio allumé ou non. Avant : effet coupé, il suivait la crête du micro ; effet allumé, la
    porte de l'effet. Il passait du vert au clignotement en allumant l'effet."""
    page = open_page(app)
    live.levels.update(mic=0.4)  # crête bien au-dessus de -40 dB…
    live.talking = False         # …mais le détecteur dit que tu ne parles pas
    pump(app, 0.3)
    assert page.talk_dot.kind == "off"
    page.radio_switch.invoke()
    assert wait_for(app, lambda: page.radio_dot.kind == "ok")
    live.talking = True
    live.radio["talking"] = False  # la porte de l'effet ne change pas le voyant
    assert wait_for(app, lambda: page.talk_dot.kind == "ok")
    pump(app, 0.3)
    assert page.talk_dot.kind == "ok"
    page.radio_switch.invoke()  # effet coupé : même voyant
    pump(app, 0.3)
    assert page.talk_dot.kind == "ok" and page.talk_dot.text == "Tu parles"


def test_radio_reason_from_the_engine_is_shown(app, live):
    page = open_page(app)
    live.radio["reason"] = ("Je ne trouve pas ton micro : pas de voix à transformer. "
                            "Branche-le, puis regarde l'Accueil.")
    page.radio_switch.invoke()
    assert wait_for(app, lambda: page.radio_dot.kind == "warn")
    assert page.radio_dot.text == live.radio["reason"]
    # effet impossible sur cette installation : interrupteur et réglages grisés
    live.radio.update(available=False, reason="L'effet radio n'est pas disponible.")
    assert wait_for(app, lambda: page.radio_switch.instate(["disabled"]))
    assert page.squelch_check.instate(["disabled"])
    assert page.amount_slider.scale.instate(["disabled"])
    assert page.radio_dot.text == "L'effet radio n'est pas disponible."
    live.radio.update(available=True, reason="")
    assert wait_for(app, lambda: page.radio_switch.instate(["!disabled"]))


# ---------------------------------------------------------------- « M'écouter »
def test_listen_records_in_background_then_replays(app, live):
    page = open_page(app)
    live.capture_gate = threading.Event()
    page.listen_button.invoke()
    assert page.listen_button.instate(["disabled"])
    assert wait_for(app, lambda: len(live.capture_calls) == 1)
    assert "Parle maintenant" in page.listen_dot.text and page.listen_dot.kind == "busy"
    page.listen()  # second appel pendant l'enregistrement (le bouton grisé ne suffit pas) : ignoré
    # les 0,3 s passent, le micro n'a pas encore rendu la voix (machine lente : on attend le texte)
    assert wait_for(app, lambda: page.listen_dot.text == "Je prépare la réécoute…", 5.0)
    live.capture_gate.set()
    assert wait_for(app, lambda: "Arrêter" in page.listen_button.cget("text"))
    assert live.capture_calls == [(0.3, True)]  # une seule écoute, hors du fil principal
    assert live.preview_calls == [(4800, 48000, True)]
    assert page.listen_dot.kind == "ok" and "casque" in page.listen_dot.text
    assert page.listen_button.instate(["!disabled"])
    # fin de la réécoute (0,35 s) : retour à l'état de départ, tout seul
    assert wait_for(app, lambda: "M'écouter" in page.listen_button.cget("text"), 3.0)
    assert page.listen_dot.text == voice_mod.LISTEN_DEFAULT and page.listen_dot.kind == "info"
    assert live.stopped == 0
    assert len(live.capture_calls) == 1 and len(live.preview_calls) == 1


def test_coming_back_during_recording_says_it_was_stopped(app, live):
    page = open_page(app)
    live.capture_gate = threading.Event()
    page.listen_button.invoke()
    assert wait_for(app, lambda: len(live.capture_calls) == 1)
    app.show_page("help")  # clic sur Aide par erreur…
    pump(app, 0.1)
    page = open_page(app)  # … et il revient tout de suite
    assert "Parle maintenant" not in page.listen_dot.text
    assert page.listen_dot.text == voice_mod.LISTEN_STOPPING
    live.capture_gate.set()
    assert wait_for(app, lambda: page._listen_state == "idle")
    assert live.preview_calls == []  # rien n'est rejoué
    assert page.listen_dot.text == voice_mod.LISTEN_STOPPED
    assert page.listen_button.instate(["!disabled"])
    # nouvelle écoute : elle marche normalement
    live.capture_gate = None
    page.listen_button.invoke()
    assert wait_for(app, lambda: page._listen_state == "playing")
    assert len(live.preview_calls) == 1


def test_stop_everything_during_replay_resets_the_button(app, live):
    page = open_page(app)
    live.preview_result = 30.0
    page.listen_button.invoke()
    assert wait_for(app, lambda: page._listen_state == "playing")
    pump(app, 0.5)  # la réécoute continue tant que le casque joue
    assert "Arrêter" in page.listen_button.cget("text")
    app.engine.post("hotkey", "stop")  # raccourci « Tout couper »
    assert wait_for(app, lambda: "M'écouter" in page.listen_button.cget("text"), 1.0)
    assert page.listen_dot.text == voice_mod.LISTEN_DEFAULT
    assert live.stopped == 1 and page._listen_state == "idle"


def test_listen_replay_can_be_stopped(app, live):
    page = open_page(app)
    live.preview_result = 30.0
    page.listen_button.invoke()
    assert wait_for(app, lambda: "Arrêter" in page.listen_button.cget("text"))
    page.listen_button.invoke()
    assert live.stopped == 1
    assert "M'écouter" in page.listen_button.cget("text")
    assert page.listen_dot.text == voice_mod.LISTEN_DEFAULT
    # et on peut recommencer tout de suite
    page.listen_button.invoke()
    assert wait_for(app, lambda: len(live.preview_calls) == 2)
    assert wait_for(app, lambda: "Arrêter" in page.listen_button.cget("text"))
    page.listen_button.invoke()


def test_listen_shows_the_live_error_as_is(app, live):
    page = open_page(app)
    message = "Je ne trouve pas de micro sur ce PC. Branche un micro, puis réessaie."
    live.capture_result = LiveError(message)
    page.listen_button.invoke()
    assert wait_for(app, lambda: page.listen_dot.kind == "error")
    assert page.listen_dot.text == message
    assert live.preview_calls == []
    assert page.listen_button.instate(["!disabled"])
    assert "M'écouter" in page.listen_button.cget("text")


def test_listen_unexpected_error_gives_a_french_sentence(app, live):
    page = open_page(app)
    live.capture_result = OSError("[Errno -9996] Invalid input device")
    page.listen_button.invoke()
    assert wait_for(app, lambda: page.listen_dot.kind == "error")
    assert page.listen_dot.text == voice_mod.LISTEN_FAILED
    assert "Errno" not in page.listen_dot.text
    assert page.listen_button.instate(["!disabled"])


def test_listen_says_why_the_replay_failed(app, live):
    page = open_page(app)
    live.preview_result = 0.0
    live.preview_reason = "Je ne trouve pas ton casque ou tes haut-parleurs : impossible d'écouter le son."
    page.listen_button.invoke()
    assert wait_for(app, lambda: page.listen_dot.kind == "error")
    assert page.listen_dot.text == live.preview_reason
    # pas de raison connue : une phrase quand même
    live.preview_reason = None
    page.listen_button.invoke()
    assert wait_for(app, lambda: page.listen_dot.text == voice_mod.REPLAY_FAILED)
    assert page.listen_button.instate(["!disabled"])


def test_listen_warns_when_nothing_was_heard(app, live):
    page = open_page(app)
    live.capture_result = (np.zeros(4800, np.float32), 48000)
    page.listen_button.invoke()
    assert wait_for(app, lambda: page.listen_dot.kind == "warn")
    assert "presque rien entendu" in page.listen_dot.text
    page.listen_button.invoke()  # arrête la réécoute


def test_leaving_the_page_cancels_the_replay(app, live):
    page = open_page(app)
    live.capture_gate = threading.Event()
    page.listen_button.invoke()
    assert wait_for(app, lambda: len(live.capture_calls) == 1)
    app.show_page("help")  # il s'en va pendant l'enregistrement
    live.capture_gate.set()
    assert wait_for(app, lambda: page._listen_state == "idle")
    assert live.preview_calls == []  # rien n'est rejoué dans son dos
    assert page.listen_button.instate(["!disabled"])
    # il s'en va pendant la réécoute : elle s'arrête
    live.capture_gate = None
    live.preview_result = 30.0
    page = open_page(app)
    page.listen_button.invoke()
    assert wait_for(app, lambda: page._listen_state == "playing")
    app.show_page("help")
    assert live.stopped == 1 and page._listen_state == "idle"


# ---------------------------------------------------------------- applications
def test_refresh_lists_the_apps_in_background(app, live, monkeypatch):
    calls: list[bool] = []
    fake_apps(monkeypatch, some_apps(), calls)
    page = open_page(app)  # la liste est demandée à l'ouverture de la page
    assert wait_for(app, lambda: len(page.app_combo.cget("values")) == 4)
    assert calls and all(calls)  # jamais dans le fil principal
    values = list(page.app_combo.cget("values"))
    assert values[0] == "Spotify — joue en ce moment"
    assert not any("War Thunder" in value for value in values)
    assert page.app_combo.get() == voice_mod.CHOOSE_APP
    assert str(page.app_combo.cget("state")) == "readonly"
    assert "4 applications trouvées" in page.apps_hint.cget("text")
    assert page.refresh_button.instate(["!disabled"])

    # choisir Spotify : rangé dans la config, son prévenu, pas de mise en garde
    before = live.applied
    page.app_combo.current(0)
    page.app_combo.event_generate("<<ComboboxSelected>>")
    pump(app, 0.1)
    assert app.cfg["music_app"] == "Spotify.exe" and live.applied == before + 1
    assert not page.advice_dot.winfo_manager()
    # choisir le navigateur : la mise en garde de appaudio.advice s'affiche
    page.app_combo.current(1)
    page.app_combo.event_generate("<<ComboboxSelected>>")
    pump(app, 0.1)
    assert app.cfg["music_app"] == "chrome.exe" and live.applied == before + 2
    assert page.advice_dot.winfo_manager()
    assert page.advice_dot.text == appaudio.advice("chrome.exe")
    # état en clair, tel que le donne le cœur
    page.music_switch.invoke()
    assert wait_for(app, lambda: page.music_dot.kind == "busy")
    assert page.music_dot.text == "En attente de Google Chrome… Lance-le et mets de la musique."
    live.music["attached"] = True
    assert wait_for(app, lambda: page.music_dot.kind == "ok")
    assert page.music_dot.text == "Google Chrome : branché, tes coéquipiers entendent la musique."
    live.music["silent"] = True  # Chrome en pause, ou coupé dans le mélangeur de Windows
    live.music["status"] = appaudio._msg_silent("Google Chrome")
    assert wait_for(app, lambda: page.music_dot.kind == "warn")
    assert page.music_dot.text.startswith("Google Chrome ne joue rien en ce moment")
    live.music["silent"], live.music["status"] = False, ""
    assert wait_for(app, lambda: page.music_dot.kind == "ok")
    live.music["error"] = "Impossible de reprendre le son de Google Chrome pour l'instant. Je réessaie."
    assert wait_for(app, lambda: page.music_dot.kind == "error")
    assert page.music_dot.text == live.music["error"]

    # bouton Actualiser : l'application choisie n'est plus là -> elle reste, « pas lancé »
    fake_apps(monkeypatch, some_apps()[1:2], calls)
    page.refresh_button.invoke()
    assert page.refresh_button.instate(["disabled"])
    assert wait_for(app, lambda: len(page.app_combo.cget("values")) == 2)
    assert page.app_combo.get() == "Google Chrome — pas lancé"
    assert "1 application trouvée." in page.apps_hint.cget("text")
    assert page.refresh_button.instate(["!disabled"])


def test_refresh_with_no_app_says_what_to_do(app, live):
    page = open_page(app)
    page.refresh_button.invoke()
    assert wait_for(app, lambda: page.refresh_button.instate(["!disabled"]))
    assert page.apps_hint.cget("text") == widgets.fr(voice_mod.APPS_NONE)
    assert page.app_combo.get() == voice_mod.NO_APP
    assert str(page.app_combo.cget("state")) == "disabled"


def test_refresh_failure_shows_a_message(app, live, monkeypatch):
    page = open_page(app)
    assert wait_for(app, lambda: page.refresh_button.instate(["!disabled"]))
    fake_apps(monkeypatch, RuntimeError("COM en panne"))
    page.refresh_button.invoke()
    assert wait_for(app, lambda: page.apps_hint.cget("text") == widgets.fr(voice_mod.APPS_FAILED))
    assert page.refresh_button.instate(["!disabled"])
    assert "COM" not in page.apps_hint.cget("text")


def test_saved_app_is_shown_before_any_listing(app, live):
    app.cfg["music_app"] = "Discord.exe"
    app.sync_vars()
    page = open_page(app)
    assert wait_for(app, lambda: page.refresh_button.instate(["!disabled"]))
    assert page.app_combo.get() == "Discord — pas lancé"
    assert page.advice_dot.winfo_manager() and "Discord" in page.advice_dot.text


# ---------------------------------------------------------------- problèmes
def test_live_problem_turns_the_switch_off_and_says_why(app, live):
    page = open_page(app)
    page.radio_switch.invoke()
    page.music_switch.invoke()
    assert app.cfg["radio_enabled"] and app.cfg["music_enabled"]
    before = live.applied

    app.engine.post("live_problem", {"what": "radio", "message": RADIO_PROBLEM})
    assert wait_for(app, lambda: not page.radio_on.get())
    assert app.cfg["radio_enabled"] is False and app.cfg["music_enabled"] is True
    assert live.applied == before + 1  # le son a été prévenu de l'arrêt
    shown = voice_mod.PROBLEM_TEXTS[RADIO_PROBLEM]
    assert page.radio_dot.kind == "error" and page.radio_dot.text == shown
    assert shown in toast_texts(app)
    pump(app, 0.4)  # le message reste affiché malgré les rafraîchissements
    assert page.radio_dot.text == shown

    # un message inconnu du cœur est montré tel quel
    custom = "La musique de fond n'a pas pu démarrer."
    app.engine.post("live_problem", {"what": "music", "message": custom})
    assert wait_for(app, lambda: not page.music_on.get())
    assert app.cfg["music_enabled"] is False
    assert page.music_dot.kind == "error" and page.music_dot.text == custom
    assert custom in toast_texts(app)

    # rallumer = nouvel essai : l'ancien message s'en va
    page.radio_switch.invoke()
    assert wait_for(app, lambda: page.radio_dot.kind == "ok")
    assert page.radio_dot.text == "Effet radio en marche."
    page.radio_switch.invoke()  # recouper soi-même : plus de vieux message d'erreur
    assert wait_for(app, lambda: page.radio_dot.kind == "off")
    assert page.radio_dot.text == "Effet radio coupé."
    page.radio_switch.invoke()
    page.music_switch.invoke()
    assert wait_for(app, lambda: page.music_dot.kind != "error")
    app.toasts.clear()


def test_live_problem_is_handled_while_the_page_is_hidden(app, live):
    page = app.pages["voice"]
    app.cfg["music_enabled"] = True
    app.sync_vars()
    app.show_page("home")
    app.engine.post("live_problem", {"what": "music", "message": MUSIC_PROBLEM})
    assert wait_for(app, lambda: app.cfg["music_enabled"] is False)
    assert voice_mod.PROBLEM_TEXTS[MUSIC_PROBLEM] in toast_texts(app)
    app.toasts.clear()
    page = open_page(app)
    assert page.music_dot.kind == "error"
    assert page.music_dot.text == voice_mod.PROBLEM_TEXTS[MUSIC_PROBLEM]


def test_odd_live_problem_payloads_do_not_break(app, live):
    page = open_page(app)
    page.radio_switch.invoke()
    for payload in (None, "texte", {}, {"what": "autre"}, {"what": "radio"},
                    {"what": "autre", "message": "Quelque chose s'est coupé."}):
        app.engine.post("live_problem", payload)
    pump(app, 0.4)
    assert app.cfg["radio_enabled"] is False  # {"what": "radio"} sans message : coupé quand même
    assert page.radio_dot.kind == "error" and page.radio_dot.text
    assert "Quelque chose s'est coupé." in toast_texts(app)
    app.toasts.clear()


def test_apply_failure_gives_a_message_not_a_crash(app, live):
    page = open_page(app)
    live.apply_error = RuntimeError("boum")
    page.radio_switch.invoke()
    assert app.cfg["radio_enabled"] is True
    assert voice_mod.APPLY_FAILED in toast_texts(app)
    live.apply_error = None
    app.toasts.clear()


def test_status_functions_that_fail_do_not_break_the_page(app, live, monkeypatch):
    page = open_page(app)

    def broken():
        raise RuntimeError("son en cours de redémarrage")

    monkeypatch.setattr(app.engine.audio, "music_status", broken)
    pump(app, 0.5)
    monkeypatch.setattr(app.engine.audio, "music_status", lambda: "n'importe quoi")
    monkeypatch.setattr(app.engine.audio, "levels", lambda: {"mic": float("nan"), "music": "x"})
    pump(app, 0.5)
    assert page.mic_meter.level == 0.0 and page.music_meter.level == 0.0


def test_failures_say_what_to_do_not_just_see_the_log():
    """« Le détail est dans le journal » ne disait ni où il est, ni quoi faire."""
    for text in (voice_mod.LISTEN_FAILED, voice_mod.APPLY_FAILED, voice_mod.CHOOSE_FAILED):
        assert "Le détail est dans le journal" not in text
        assert "éessaie" in text  # (« Réessaie » ou « réessaie » : quoi faire)
    for text in (voice_mod.LISTEN_FAILED, voice_mod.APPLY_FAILED):
        assert "dans l'Aide, clique sur « Copier le journal »" in text and "envoie-le" in text
    assert "« Actualiser »" in voice_mod.CHOOSE_FAILED


def test_choosing_an_app_that_fails_says_what_to_do(app, live, monkeypatch):
    fake_apps(monkeypatch, some_apps())
    page = open_page(app)
    assert wait_for(app, lambda: bool(page._apps))
    monkeypatch.setattr(page.app_combo, "current", lambda *a: 1 / 0)
    page._app_selected()
    assert voice_mod.CHOOSE_FAILED in toast_texts(app)
    app.toasts.clear()


def no_slow_symbols(widget) -> list[str]:
    found: list[str] = []
    for child in widget.winfo_children():
        try:
            text = str(child.cget("text"))
        except tk.TclError:
            text = ""
        if any(ord(char) > 0xFFFF for char in text):
            found.append(text)
        found.extend(no_slow_symbols(child))
    return found


def test_page_has_no_slow_symbols(app, live):
    """Un emoji (🎧 🔄…) fait parcourir à Tk toutes les polices du PC la première fois qu'il est
    mesuré (0,2 s à chaque lancement, 1,4 s après le démarrage du PC, mesuré sous Windows), et
    cette page est construite au lancement."""
    page = open_page(app)
    assert no_slow_symbols(page) == []
    assert page.listen_button.cget("text").startswith("▶ M'écouter")


def test_missing_mic_notice_says_there_is_no_voice_to_transform(app, live, monkeypatch):
    page = open_page(app)
    monkeypatch.setattr(page, "_hardware", lambda: ("", True, False))
    assert wait_for(app, lambda: bool(page.notice.winfo_manager()))
    assert "pas de voix à transformer" in page.notice_text.cget("text")
    app.cfg["mic_passthrough"] = False
    assert wait_for(app, lambda: "pas envoyé" in page.notice.title_label.cget("text"))
    assert "pas de voix à transformer" in page.notice_text.cget("text")
    assert "rien à traiter" not in page.notice_text.cget("text")


def test_windows_10_gets_another_way_for_the_music(app, live, monkeypatch):
    """Windows 10 ne donne pas le son d'une seule application à l'appli, mais il sait envoyer
    Spotify directement dans le faux micro : la page l'explique, avec ses limites."""
    page = open_page(app)
    old = appaudio._MSG_OLD_WINDOWS
    assert OLD_WINDOWS == old
    live.music.update(available=False, reason=old)
    assert wait_for(app, lambda: bool(page.music_blocked.winfo_manager()))
    assert page.win10_box.winfo_manager() and page.win10_box.winfo_ismapped()
    texts = " ".join(str(w.cget("text")) for row in page.win10_box.winfo_children()
                     for w in [row, *row.winfo_children()] if "text" in w.keys())
    for needle in ("CABLE Input", "Sortie", "tu ne l'entends plus", "ne baisse pas",
                   "Par défaut"):
        assert widgets.fr(needle) in texts, needle
    import os

    opened: list[str] = []
    if hasattr(os, "startfile"):
        monkeypatch.setattr(os, "startfile", lambda target: opened.append(target))
    page.win10_button.invoke()
    if hasattr(os, "startfile"):
        assert wait_for(app, lambda: opened == [voice_mod.WIN10_SETTINGS])
    else:  # pas Windows : le chemin à suivre à la main
        assert wait_for(app, lambda: bool(toast_texts(app)))
        assert "Volume des applications" in toast_texts(app)[0]
    app.toasts.clear()
    # une autre raison (pas Windows, bibliothèque absente) : pas de « Windows 10 »
    live.music.update(reason="La musique d'une application ne marche que sous Windows.")
    assert wait_for(app, lambda: not page.win10_box.winfo_manager())


def test_music_not_possible_shows_the_reason_instead_of_the_settings(app, live):
    page = open_page(app)
    live.music.update(available=False, reason=OLD_WINDOWS)
    assert wait_for(app, lambda: bool(page.music_blocked.winfo_manager()))
    assert not page.music_settings.winfo_manager()
    assert page.music_blocked_text.cget("text") == widgets.fr(OLD_WINDOWS)
    assert page.music_switch.instate(["disabled"])
    # redevenu possible (le premier état du cœur est provisoire) : les réglages reviennent
    live.music.update(available=True, reason="")
    assert wait_for(app, lambda: bool(page.music_settings.winfo_manager()))
    assert not page.music_blocked.winfo_manager()
    assert page.music_switch.instate(["!disabled"])
    assert page.music_dot.winfo_manager()


def test_missing_hardware_notice_leads_to_the_right_page(app, live, monkeypatch):
    page = open_page(app)
    assert not page.notice.winfo_manager()
    monkeypatch.setattr(page, "_hardware", lambda: ("", False, False))
    assert wait_for(app, lambda: bool(page.notice.winfo_manager()))
    assert page.notice.title_label.cget("text") == widgets.fr("Faux micro introuvable")
    page.notice_button.invoke()
    assert app.current_page == "home"

    page = open_page(app)
    monkeypatch.setattr(page, "_hardware", lambda: ("", True, False))
    assert wait_for(app, lambda: page.notice.title_label.cget("text") == widgets.fr(
        "Micro introuvable"))
    assert "marche quand même" in page.notice_text.cget("text")
    assert wait_for(app, lambda: page.talk_dot.text == "Pas de micro")
    app.cfg["mic_passthrough"] = False
    assert wait_for(app, lambda: "pas envoyé" in page.notice.title_label.cget("text"))
    settings = app.pages["settings"]
    assert widgets.fr("onglet « Audio », allume « Envoyer ma voix dans le faux micro »") in (
        page.notice_text.cget("text"))
    # il avait laissé les réglages sur un autre onglet : c'est bien l'onglet Audio qui s'ouvre
    app.show_page("settings")
    pump(app, 0.2)
    settings.show_tab("app")
    page = open_page(app)
    page.notice_button.invoke()
    assert app.current_page == "settings"
    assert settings._tab == "audio"
    pump(app, 0.3)
    switch = settings.mic_switch
    assert switch.cget("text") == "Envoyer ma voix dans le faux micro"
    assert switch.winfo_ismapped()
    if settings.scroller is not None:  # l'interrupteur est dans la partie visible
        top = settings.scroller.canvas.winfo_rooty()
        y = switch.winfo_rooty()
        assert top <= y <= top + settings.scroller.canvas.winfo_height()

    page = open_page(app)
    monkeypatch.setattr(page, "_hardware", lambda: ("carte son introuvable", False, False))
    assert wait_for(app, lambda: page.notice.title_label.cget("text") == widgets.fr(
        "Le son ne marche pas"))
    assert "carte son introuvable" in page.notice_text.cget("text")
    monkeypatch.setattr(page, "_hardware", lambda: ("", True, True))
    assert wait_for(app, lambda: not page.notice.winfo_manager())


# ---------------------------------------------------------------- avec le vrai moteur d'ici
def test_real_engine_without_sound_card(app):
    """Pas de carte son, pas Windows : la page le dit et rien ne plante."""
    page = open_page(app)
    pump(app, 0.6)
    assert page.notice.winfo_manager()  # son en panne ou faux micro introuvable
    assert page.notice_text.cget("text")
    # musique : impossible ici, la raison de appaudio à la place des réglages
    # (sous Windows 11, la machine d'essai sait reprendre le son d'une appli : rien à cacher)
    if not appaudio.available()[0]:
        assert wait_for(app, lambda: bool(page.music_blocked.winfo_manager()), 10.0)
        assert page.music_blocked_text.cget("text") == widgets.fr(appaudio.available()[1])
    assert "marche quand même" not in page.notice_text.cget("text")
    # réglages : passent par le vrai apply_live_settings
    page.radio_switch.invoke()
    page.amount_slider.scale.set(0.3)
    assert app.cfg["radio_enabled"] is True and app.cfg["radio_amount"] == pytest.approx(0.3)
    assert wait_for(app, lambda: page.radio_dot.kind in ("warn", "error"))
    assert page.radio_dot.text == app.engine.audio.radio_status()["status"]
    page.radio_switch.invoke()
    # « M'écouter » : le vrai capture_mic lève LiveError, montrée telle quelle
    page.listen_button.invoke()
    assert wait_for(app, lambda: page.listen_dot.kind == "error", 10.0)
    with pytest.raises(LiveError) as caught:
        app.engine.audio.capture_mic(0.2)
    assert page.listen_dot.text == str(caught.value)
    # la vraie liste (vide ici) ne plante pas
    page.refresh_apps()
    assert wait_for(app, lambda: page.refresh_button.instate(["!disabled"]), 10.0)


# ---------------------------------------------------------------- fermeture
def test_closing_during_background_work_does_not_crash(tmp_path, monkeypatch):
    a = make_app(tmp_path)
    try:
        fake = FakeLive(a, monkeypatch)
        gate = threading.Event()
        started: list[int] = []

        def slow_list(*_args, **_kwargs):
            started.append(1)
            gate.wait(10)
            return some_apps()

        monkeypatch.setattr(appaudio, "list_audio_apps", slow_list)
        fake.capture_gate = gate
        page = open_page(a)  # lance la recherche des applications
        page.listen_button.invoke()  # et une écoute du micro
        assert wait_for(a, lambda: bool(started) and len(fake.capture_calls) == 1)
        threading.Timer(0.3, gate.set).start()  # les deux travaux finissent pendant la fermeture
        errors, violations = list(a.errors), list(a.thread_violations)
    finally:
        a.close()
    assert gate.wait(5)
    assert a.live_threads() == [] and errors == [] and violations == []
    assert list(a.thread_violations) == []
    assert fake.preview_calls == []  # fermeture = pas de réécoute


def test_closing_during_replay_does_not_crash(tmp_path, monkeypatch):
    a = make_app(tmp_path)
    try:
        fake = FakeLive(a, monkeypatch)
        fake_apps(monkeypatch, [])
        fake.preview_result = 30.0
        page = open_page(a)
        monkeypatch.setattr(page, "LISTEN_SECONDS", 0.2)
        page.listen_button.invoke()
        assert wait_for(a, lambda: page._listen_state == "playing")
        errors, violations = list(a.errors), list(a.thread_violations)
    finally:
        a.close()
    assert a.live_threads() == [] and errors == [] and violations == []
    assert fake.stopped == 1  # la réécoute est arrêtée en quittant


def test_music_card_says_lowering_the_app_lowers_it_for_the_team_too(app, live):
    """MUSIQUE-1 : baisser Spotify (dans Spotify ou dans Windows) la baisse aussi pour les
    coéquipiers. La carte ne dit plus « Toi, tu l'entends déjà normalement » (qui faisait
    croire à deux réglages séparés) et le dit sous le vumètre de la musique."""
    page = open_page(app)
    assert "déjà normalement" not in page.music_card.subtitle_label.cget("text")
    hint = page.meter_hint.cget("text").replace("\u00a0", " ")
    assert "baisse aussi pour eux" in hint and "Windows" in hint and "Volume" in hint
    # « l'application » se lirait comme cette appli-ci, où « Volume » est justement le bon réglage
    assert "Spotify" in hint and "l'application" not in hint
