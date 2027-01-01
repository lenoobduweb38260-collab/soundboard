"""Essais de la page « Réglages » et du sélecteur de zone. À lancer avec un écran :

    xvfb-run -a -s "-screen 0 1700x1200x24" python -m pytest -q tests/test_ui_settings.py

Sans écran (ou sans sv-ttk), tout le fichier est sauté. Pas de carte son ici : le matériel est
remplacé par de faux objets (mixeurs sans flux, fausse liste d'appareils, faux réseau).
"""

from __future__ import annotations

import json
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

from wt_soundboard import audio as audio_mod  # noqa: E402
from wt_soundboard import config as config_mod  # noqa: E402
from wt_soundboard import engine as engine_mod  # noqa: E402
from wt_soundboard import screen, sync, updater  # noqa: E402
from wt_soundboard.ui import app as app_mod  # noqa: E402
from wt_soundboard.ui import theme, widgets  # noqa: E402
from wt_soundboard.ui.dialogs import region  # noqa: E402
from wt_soundboard.ui.pages import settings  # noqa: E402

OUTPUTS = ["Mappeur de sons Microsoft - Output [MME]",
           "Casque (Logitech G Pro X Gaming Headset) [MME]",
           "CABLE Input (VB-Audio Virtual Cable) [MME]",
           "Haut-parleurs (Realtek High Definition Audio) [MME]",
           "Casque (Logitech G Pro X Gaming Headset) [Windows DirectSound]",
           "CABLE Input (VB-Audio Virtual Cable) [Windows WASAPI]",
           "Haut-parleurs (Realtek High Definition Audio) [Windows WASAPI]"]
INPUTS = ["Mappeur de sons Microsoft - Input [MME]",
          "Microphone (Logitech G Pro X Gaming Headset) [MME]",
          "CABLE Output (VB-Audio Virtual Cable) [MME]",
          "Microphone (Logitech G Pro X Gaming Headset) [Windows WASAPI]"]
HEADSET = "Casque (Logitech G Pro X Gaming Headset)"


# ---------------------------------------------------------------- aides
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
    """Répond tout seul aux fenêtres ; une fenêtre restée ouverte est annulée au bout de 2 s."""
    def run(dialog) -> None:
        dialog.after(2000, lambda: None if dialog.closed else dialog.cancel())
        answer(dialog)

    widgets.Dialog.auto = run


def toasts(app, kind: str | None = None) -> list[str]:
    return [t.text for t in app.toasts.toasts if kind is None or t.kind == kind]


def has_toast(app, part: str, kind: str | None = None) -> bool:
    return any(part in text for text in toasts(app, kind))


def texts(widget) -> list[str]:
    """Tous les textes visibles sous ``widget`` (libellés et boutons)."""
    found: list[str] = []
    for child in widget.winfo_children():
        try:
            if child.winfo_manager():
                text = str(child.cget("text"))
                if text:
                    found.append(text.replace("\u00a0", " "))
        except tk.TclError:
            pass
        if child.winfo_manager():
            found += texts(child)
    return found


def all_text(widget) -> str:
    return "\n".join(texts(widget))


def fake_screen(w: int = 1920, h: int = 1080) -> np.ndarray:
    img = np.zeros((h, w, 3), np.uint8)
    img[: h // 2] = (150, 110, 70)
    img[h // 2:] = (60, 90, 70)
    img[30:70, w - 110: w - 40] = (50, 50, 200)
    img[h - 150: h - 90, w // 2 - 30: w // 2 + 30] = (40, 180, 240)
    return img


class FakeMic:
    """Un micro ouvert qui donne du son (sans carte son)."""

    def stopped(self, _now: float | None = None) -> bool:
        return False


def fake_outputs(app, *, cable: bool = True, monitor: bool = True) -> None:
    """Un son « qui marche » sans carte son : de vrais mixeurs, sans flux ouvert."""
    audio = app.engine.audio
    audio.error = None
    audio.mic = FakeMic() if cable else None  # sinon le bandeau dit « Ta voix ne passe pas »
    audio.cable = audio_mod.OutputMixer(None, open_stream=False) if cable else None
    audio.monitor = audio_mod.OutputMixer(None, open_stream=False) if monitor else None
    audio.cable_name = "CABLE Input (VB-Audio Virtual Cable)" if cable else ""
    audio.monitor_name = HEADSET if monitor else ""
    audio.mic_name = "Microphone (Logitech G Pro X Gaming Headset)" if cable else ""


def drop_outputs(app) -> None:
    app.engine.audio.cable = app.engine.audio.monitor = app.engine.audio.mic = None


def press_return(app, widget) -> None:
    """Touche Entrée dans ``widget`` (les touches vont au widget qui a le clavier)."""
    widget.focus_force()
    app.update()
    widget.event_generate("<Return>")
    app.update()


def select(box, text: str) -> None:
    """Choisit une ligne d'une liste déroulante, comme le ferait un clic."""
    assert text in list(box.cget("values")), (text, box.cget("values"))
    box.set(text)
    box.event_generate("<<ComboboxSelected>>")


def add_template(app, kind: str = "appear", **kw) -> dict:
    box = (900, 930, 60, 60)
    spec = config_mod.new_template(kind, screen.abs_to_rel(box, (1920, 1080)), [1920, 1080], **kw)
    x, y, w, h = box
    screen.save_image(app.cfg.resolve(spec["file"]), fake_screen()[y:y + h, x:x + w].copy())
    app.cfg["templates"].append(spec)
    app.engine.reload_templates()
    return spec


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(audio_mod, "list_devices",
                        lambda kind: list(OUTPUTS if kind == "output" else INPUTS))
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
    drop_outputs(a)
    a.close()
    assert a.live_threads() == [] and errors == [] and violations == []


@pytest.fixture
def page(app):
    app.show_page("settings")
    pump(app, 0.2)
    return app.pages["settings"]


def open_tab(app, page, key: str):
    page.show_tab(key)
    pump(app, 0.15)
    assert page._ready(key), f"l'onglet {key} ne s'est pas construit"
    return page._frames[key]


# ---------------------------------------------------------------- fonctions sans fenêtre
def test_device_choices_one_line_per_device():
    shown, mapping = settings.device_choices(OUTPUTS, hide=audio_mod.leads_to_mic)
    assert shown == [settings.AUTO, HEADSET, "Haut-parleurs (Realtek High Definition Audio)"]
    assert mapping[settings.AUTO] == ""
    assert mapping[HEADSET] == HEADSET + " [MME]"  # l'exemplaire que le moteur préfère
    assert not any("[" in text or "Mappeur" in text for text in shown)
    # le faux micro : proposé en premier pour « là où partent les sons »
    shown, mapping = settings.device_choices(OUTPUTS, first=audio_mod.leads_to_mic)
    assert shown[1] == "CABLE Input (VB-Audio Virtual Cable)"
    # le côté « micro » du câble n'est jamais proposé comme vrai micro
    shown, _ = settings.device_choices(INPUTS, hide=audio_mod.is_virtual_cable)
    assert shown == [settings.AUTO, "Microphone (Logitech G Pro X Gaming Headset)"]


def test_device_choices_keep_current_choice():
    stored = HEADSET + " [Windows DirectSound]"
    shown, mapping = settings.device_choices(OUTPUTS, stored)
    assert mapping[HEADSET] == stored  # le choix déjà fait n'est pas remplacé par un autre
    gone = "Casque (Sony WH-1000XM4) [MME]"
    shown, mapping = settings.device_choices(OUTPUTS, gone)
    assert shown[-1] == "Casque (Sony WH-1000XM4) (introuvable)" and mapping[shown[-1]] == gone
    shown, _ = settings.device_choices([], gone, loaded=False)
    assert shown == [settings.AUTO, "Casque (Sony WH-1000XM4)"]  # liste pas encore lue
    # nom coupé à 31 lettres par Windows : toujours le même appareil
    cut = "Casque (Logitech G Pro X Gaming [MME]"
    shown, mapping = settings.device_choices([cut, HEADSET + " [Windows WASAPI]"])
    assert shown == [settings.AUTO, HEADSET] and mapping[HEADSET] == cut
    # deux appareils qui commencent pareil : jamais fusionnés, chacun garde son nom entier
    realtek = "Haut-parleurs (Realtek High Definition Audio)"
    second = "Haut-parleurs (Realtek High Definition Audio 2nd output)"
    ambiguous = "Haut-parleurs (Realtek High Def [MME]"
    labels = [ambiguous, ambiguous, realtek + " [Windows WASAPI]", second + " [Windows WASAPI]"]
    shown, mapping = settings.device_choices(labels)
    assert shown == [settings.AUTO, realtek, second]
    assert mapping[realtek] == realtek + " [Windows WASAPI]"
    assert mapping[second] == second + " [Windows WASAPI]"
    shown, mapping = settings.device_choices(labels, ambiguous)  # déjà choisi : gardé
    assert mapping[shown[-1]] == ambiguous and "introuvable" not in shown[-1]
    # un micro virtuel déjà choisi reste affiché (sinon la liste mentirait)
    virtual = "CABLE Output (VB-Audio Virtual Cable) [MME]"
    shown, mapping = settings.device_choices(INPUTS, virtual, hide=audio_mod.is_virtual_cable)
    assert virtual in mapping.values()


def test_numbers_and_texts():
    assert settings.format_number(5.0) == "5"
    assert settings.format_number(0.25, 2) == "0,25"
    assert settings.format_number(5.5) == "5,5"
    assert settings.parse_number("0,4") == 0.4
    assert settings.parse_number(" 6 secondes ") == 6.0
    assert settings.parse_number("2.5s") == 2.5
    for bad in ("", "abc", "nan", "inf", "1,2,3"):
        with pytest.raises(ValueError):
            settings.parse_number(bad)
    assert settings.plain("introuvable : Casque (Sony) [MME] (débranché ?)") == \
        "introuvable : Casque (Sony) (débranché ?)"
    assert settings.plain("Micro [Windows WASAPI]") == "Micro"
    assert "France" in settings.template_text({"kind": "nation", "nation": "france"})
    assert "bataille" in settings.template_text({"kind": "gate"})
    assert "Rechargement" in settings.template_text({"kind": "appear", "event": "reload"})
    assert "disparaît" in settings.template_text({"kind": "disappear", "event": "ready"})


def test_has_focus_never_raises():
    class Broken:  # Tk lève KeyError quand le clavier est dans une liste déroulante ouverte
        def focus_get(self):
            raise KeyError("popdown")

    assert settings.has_focus(Broken()) is False


# ---------------------------------------------------------------- la page
def test_page_builds_and_every_tab_opens(app, page):
    assert page.title == "Réglages" and app.current_page == "settings"
    assert list(page._frames) == ["audio"]  # les autres onglets attendent d'être ouverts
    for key, label in settings.TABS.items():
        frame = open_tab(app, page, key)
        assert frame.winfo_ismapped() and page.tabs.get() == key
        assert [k for k, f in page._frames.items() if f.winfo_manager()] == [key]
        assert label and len(texts(frame)) > 5
    # rien de ce que le joueur voit ne parle « technique »
    everything = "\n".join(all_text(frame) for frame in page._frames.values()).lower()
    for word in ("wasapi", "loopback", "buffer", "template", "latence", "host api", "sample",
                 "push-to-talk", "dépôt", "[mme]", "fps", "pixel"):
        assert word not in everything, word
    # revenir sur la page rouvre le dernier onglet vu
    app.show_page("help")
    app.show_page("settings")
    pump(app, 0.1)
    assert page.tabs.get() == "screen" and page._frames["screen"].winfo_ismapped()


def test_broken_tab_shows_message_not_crash(app, page, monkeypatch):
    def boom(self, tab):
        tk.Label(tab, text="à moitié construit").pack()
        raise RuntimeError("cassé exprès")

    monkeypatch.setattr(settings.SettingsPage, "_build_keys", boom)
    page.show_tab("keys")
    pump(app, 0.15)
    shown = all_text(page._frames["keys"])
    assert "Cet onglet n'a pas pu s'ouvrir" in shown and "à moitié construit" not in shown
    assert "Copier le journal" in shown and not page._ready("keys")
    app._emit("config", "cooldown")  # un événement ne réveille pas l'onglet cassé
    open_tab(app, page, "app")  # les autres onglets marchent


# ---------------------------------------------------------------- Audio
def test_audio_lists_devices_and_shows_what_is_missing(app, page):
    frame = open_tab(app, page, "audio")
    assert wait_for(app, lambda: page._devices is not None)
    pump(app, 0.1)
    for key in ("output_device", "monitor_device", "mic_device"):
        assert page.device_boxes[key].get() == settings.AUTO  # « Automatique » par défaut
    assert list(page.device_boxes["monitor_device"].cget("values")) == [
        settings.AUTO, HEADSET, "Haut-parleurs (Realtek High Definition Audio)"]
    assert list(page.device_boxes["output_device"].cget("values"))[1].startswith("CABLE Input")
    assert list(page.device_boxes["mic_device"].cget("values")) == [
        settings.AUTO, "Microphone (Logitech G Pro X Gaming Headset)"]
    shown = all_text(frame)
    # pas de carte son ici : le manque est dit en clair, avec quoi faire
    assert "Introuvable. Installe le faux micro (VB-Cable)" in shown
    # « Tester » ne fait pas comme en bataille : il joue même hors bataille et en pause
    assert "« Tester » joue un son tout de suite, même hors bataille et en pause" in shown
    assert "comme en bataille" not in shown
    # « Relancer le son » relit la liste des appareils : plus besoin de relancer l'appli
    assert ("Si un appareil que tu viens de brancher n'est pas dans la liste, clique sur "
            "« Relancer le son ».") in shown and "relance l'appli" not in shown
    for label in ("▶ Tester", "⟳ Relancer le son", "M'entendre dans le casque",
                  "Envoyer ma voix dans le faux micro", "Touche pour parler", "Volume des sons"):
        assert label in shown, label
    fake_outputs(app)
    pump(app, 0.4)  # on_tick relit l'état
    shown = all_text(frame)
    assert f"Utilisé en ce moment : {HEADSET}" in shown
    assert "Utilisé en ce moment : CABLE Input (VB-Audio Virtual Cable)" in shown
    assert page.device_dots["mic_device"].kind == "ok"


def test_choosing_a_device_saves_it_and_restarts_sound(app, page, monkeypatch):
    open_tab(app, page, "audio")
    assert wait_for(app, lambda: page._devices is not None)
    calls: list[str] = []
    monkeypatch.setattr(app, "restart_audio", lambda: calls.append("restart"))
    monkeypatch.setattr(settings, "RESTART_DELAY_MS", 30)
    box = page.device_boxes["monitor_device"]
    select(box, HEADSET)
    assert app.cfg["monitor_device"] == HEADSET + " [MME]"
    select(page.device_boxes["mic_device"], "Microphone (Logitech G Pro X Gaming Headset)")
    assert wait_for(app, lambda: calls == ["restart"], 2.0)  # deux changements, une relance
    assert page._restarting and page.restart_button.instate(["disabled"])
    assert page.device_dots["monitor_device"].text == "Je relance le son…"
    page._load_devices()  # pas de lecture des appareils pendant que le son redémarre
    assert not page._devices_loading
    app._emit("audio", None)  # ce que fait le socle quand la relance est finie
    assert not page._restarting and page.restart_button.instate(["!disabled"])
    select(box, settings.AUTO)
    assert app.cfg["monitor_device"] == ""
    assert wait_for(app, lambda: calls == ["restart", "restart"], 2.0)
    app._emit("audio", None)
    select(box, settings.AUTO)  # rien ne change : pas de relance
    pump(app, 0.15)
    assert calls == ["restart", "restart"]


def test_restart_button_really_restarts_and_reports_failure(app, page, monkeypatch):
    open_tab(app, page, "audio")
    fake_outputs(app)  # le faux micro est là (sinon le socle dit « toujours introuvable »)
    started = threading.Event()
    release = threading.Event()
    result: dict[str, str | None] = {"error": None}

    def fake_restart() -> None:  # dans un fil de fond, comme le vrai
        started.set()
        release.wait(5)
        app.engine.audio.error = result["error"]

    monkeypatch.setattr(app.engine, "restart_audio", fake_restart)
    page.restart_button.invoke()
    assert wait_for(app, started.is_set)
    assert page.restart_button.instate(["disabled"])
    page.restart_button.invoke()  # clic pendant la relance : sans effet
    release.set()
    assert wait_for(app, lambda: not page._restarting)
    assert page.restart_button.instate(["!disabled"]) and has_toast(app, "Le son est relancé", "ok")
    # la relance échoue : message, et la raison reste écrite en haut de la carte (sans « [MME] »)
    app.toasts.clear()
    started.clear()
    result["error"] = "Appareil audio introuvable : Casque (Sony) [MME] (débranché ?)"
    page.restart_button.invoke()
    assert wait_for(app, lambda: not page._restarting and bool(toasts(app, "error")))
    assert has_toast(app, "Le son ne redémarre pas", "error")
    assert page.audio_error.winfo_manager()
    assert page.audio_error.text == ("Le son ne marche pas : Appareil audio introuvable : "
                                     "Casque (Sony) (débranché ?).")
    app.engine.audio.error = None


def test_a_device_plugged_in_appears_after_restarting_the_sound(app, page, monkeypatch):
    """La page dit « branche-le, puis clique sur « Relancer le son » » : après la relance, la
    liste des appareils est relue (le son relit lui-même la liste de Windows)."""
    open_tab(app, page, "audio")
    assert wait_for(app, lambda: page._devices is not None)
    box = page.device_boxes["monitor_device"]
    usb = "Casque USB (Corsair HS80)"
    assert usb not in list(box.cget("values"))
    monkeypatch.setattr(audio_mod, "list_devices", lambda kind: list(
        OUTPUTS + [usb + " [MME]"] if kind == "output" else INPUTS))
    monkeypatch.setattr(app, "restart_audio", lambda: None)
    page.restart_button.invoke()
    app._emit("audio", None)  # ce que fait le socle quand la relance est finie
    assert wait_for(app, lambda: usb in list(box.cget("values")))


def test_restart_that_never_answers_frees_the_button(app, page, monkeypatch):
    open_tab(app, page, "audio")
    monkeypatch.setattr(settings, "RESTART_TIMEOUT_MS", 150)
    monkeypatch.setattr(app, "restart_audio", lambda: None)  # ne prévient jamais
    page.restart_button.invoke()
    assert page._restarting
    assert wait_for(app, lambda: not page._restarting, 2.0)
    assert page.restart_button.instate(["!disabled"])

    def boom() -> None:
        raise RuntimeError("cassé exprès")

    monkeypatch.setattr(app, "restart_audio", boom)
    page.restart_button.invoke()
    assert not page._restarting and has_toast(app, "Je n'arrive pas à relancer le son", "error")


def test_missing_device_is_explained(app, page):
    app.cfg["monitor_device"] = "Casque (Sony WH-1000XM4) [MME]"
    app.engine.audio.error = "Appareil audio introuvable : Casque (Sony WH-1000XM4) [MME] (débranché ?)"
    open_tab(app, page, "audio")
    assert wait_for(app, lambda: page._devices is not None)
    pump(app, 0.3)
    assert page.device_boxes["monitor_device"].get() == "Casque (Sony WH-1000XM4) (introuvable)"
    dot = page.device_dots["monitor_device"]
    assert dot.kind == "error" and "n'est plus branché" in dot.text and "Automatique" in dot.text
    app.engine.audio.error = None
    app.cfg["monitor_device"] = ""


def test_test_button_says_where_the_sound_went(app, page):
    open_tab(app, page, "audio")
    # 1) aucune sortie (pas de carte son) : le message dit pourquoi
    page.test_button.invoke()
    assert wait_for(app, lambda: has_toast(app, "Le son de test n'est pas parti", "error"))
    assert has_toast(app, "faux micro", "error") and page.test_button.instate(["!disabled"])
    # 2) faux micro + casque
    app.toasts.clear()
    fake_outputs(app)
    before = app.engine.stats["total"]
    page.test_button.invoke()
    assert wait_for(app, lambda: has_toast(app, "Son de test parti", "ok"))
    assert has_toast(app, "tes coéquipiers l'entendent aussi", "ok")
    assert app.engine.stats["total"] == before + 1  # un son est vraiment parti dans le mixeur
    # 3) faux micro seul : la raison donnée est la vraie
    app.toasts.clear()
    fake_outputs(app, monitor=False)
    page.test_button.invoke()
    # (la même raison que sur l'Accueil : home.monitor_reason)
    assert wait_for(app, lambda: has_toast(app, "Tu ne l'entends pas toi-même :", "ok"))
    assert has_toast(app, "ton casque n'est pas trouvé") and not has_toast(app, "éteint")
    app.toasts.clear()
    app.engine.audio.default_is_cable = True  # la sortie de Windows est le faux micro
    page.test_button.invoke()
    assert wait_for(app, lambda: has_toast(app, "Windows envoie le son de ton PC dans le faux "
                                                "micro", "ok"))
    app.engine.audio.default_is_cable = False
    app.toasts.clear()
    app.cfg["monitor_enabled"] = False
    page.test_button.invoke()
    assert wait_for(app, lambda: has_toast(app, "« M'entendre dans le casque » est éteint", "ok"))
    app.cfg["monitor_enabled"] = True
    # 4) casque seul : prévenir que les coéquipiers n'entendent rien
    app.toasts.clear()
    fake_outputs(app, cable=False)
    page.test_button.invoke()
    assert wait_for(app, lambda: has_toast(app, "tes coéquipiers n'entendent rien", "warn"))


def test_headset_chosen_as_fake_mic_is_not_shown_as_fine(app, page, monkeypatch):
    """Erreur de débutant : son casque choisi comme « faux micro ». Les coéquipiers n'entendent
    rien : la liste, la pastille et le bouton « Tester » doivent le dire."""
    monkeypatch.setattr(app, "restart_audio", lambda: None)
    open_tab(app, page, "audio")
    assert wait_for(app, lambda: page._devices is not None)
    pump(app, 0.1)
    box = page.device_boxes["output_device"]
    values = list(box.cget("values"))
    assert values[1] == "CABLE Input (VB-Audio Virtual Cable)"  # le vrai faux micro, sans note
    assert HEADSET + settings.NOT_FAKE_MIC in values
    select(box, HEADSET + settings.NOT_FAKE_MIC)
    assert app.cfg["output_device"] == HEADSET + " [MME]"
    page._restart_finished()
    fake_outputs(app)
    app.engine.audio.cable_name = HEADSET  # le moteur a ouvert le casque comme « faux micro »
    page._show_audio_state(force=True)
    dot = page.device_dots["output_device"]
    assert dot.kind == "warn" and "n'est pas un faux micro" in dot.text
    assert "Utilisé en ce moment" not in dot.text
    # le seul conseil juste avec tous les pilotes VB-Cable : « Automatique » (le nouveau pilote
    # n'a plus d'appareil « CABLE Input »)
    assert "Choisis « Automatique » dans cette liste." in dot.text and "CABLE Input" not in dot.text
    page.test_button.invoke()
    assert wait_for(app, lambda: has_toast(app, "n'est pas un faux micro", "warn"))
    assert has_toast(app, "choisis « Automatique ».", "warn") and not has_toast(app, "CABLE Input")
    assert not has_toast(app, "l'entendent aussi")
    # aucun faux micro reconnu (autre câble virtuel ?) : on ne colle pas l'étiquette partout
    app.cfg["output_device"] = ""
    page._devices = {"output": [HEADSET + " [MME]"], "input": []}
    page._fill_devices()
    assert list(box.cget("values")) == [settings.AUTO, HEADSET]


def test_headset_missing_gives_the_real_reason(app, page, monkeypatch):
    """« M'entendre dans le casque » coché mais pas de casque : la pastille dit pourquoi."""
    open_tab(app, page, "audio")
    assert wait_for(app, lambda: page._devices is not None)
    fake_outputs(app, monitor=False)
    audio = app.engine.audio
    dot = page.device_dots["monitor_device"]
    # la sortie par défaut de Windows est le faux micro : le casque est sauté exprès
    monkeypatch.setattr(audio, "default_is_cable", True, raising=False)
    page._show_audio_state(force=True)
    assert dot.kind == "warn" and dot.text.startswith(
        "Windows envoie le son de ton PC dans le faux micro : tes coéquipiers entendent ton jeu")
    # le casque choisi ne s'ouvre pas
    monkeypatch.setattr(audio, "default_is_cable", False, raising=False)
    monkeypatch.setattr(audio, "part_problems", [audio_mod.MONITOR_MISSING_TEXT], raising=False)
    page._show_audio_state()  # l'état a changé : redessiné sans forcer
    assert dot.kind == "warn" and dot.text == audio_mod.MONITOR_MISSING_TEXT
    # les deux à la fois : la vraie panne est le casque qui ne s'ouvre pas
    monkeypatch.setattr(audio, "default_is_cable", True, raising=False)
    page._show_audio_state()
    assert dot.text == audio_mod.MONITOR_MISSING_TEXT
    # vraiment rien de branché
    monkeypatch.setattr(audio, "part_problems", [], raising=False)
    monkeypatch.setattr(audio, "default_is_cable", False, raising=False)
    page._show_audio_state()
    assert dot.text == "Aucun casque ni haut-parleur trouvé."
    # un casque choisi dans la liste : la sortie de Windows n'y est pour rien
    monkeypatch.setattr(audio, "default_is_cable", True, raising=False)
    monkeypatch.setitem(app.cfg, "monitor_device", "Casque USB [MME]")
    assert settings.monitor_missing_reason(audio, "Casque USB [MME]") == \
        "Aucun casque ni haut-parleur trouvé."
    assert settings.monitor_missing_reason(audio).startswith("Windows envoie le son de ton PC")


def test_a_part_that_stopped_says_to_restart_the_sound(app, page, monkeypatch):
    """Un appareil qui s'arrête en route (débranché) : sa pastille le dit, micro compris."""
    open_tab(app, page, "audio")
    assert wait_for(app, lambda: page._devices is not None)
    fake_outputs(app)
    dots = page.device_dots
    page._show_audio_state(force=True)
    assert dots["mic_device"].kind == "ok"
    for part, key in (("mic", "mic_device"), ("monitor", "monitor_device"),
                      ("cable", "output_device")):
        monkeypatch.setattr(app, "audio_problem", [part])
        page._show_audio_state()
        assert dots[key].kind == "warn", part
        assert dots[key].text == "Arrêté (débranché ?). Clique sur « Relancer le son ».", part
    monkeypatch.setattr(app, "audio_problem", [])
    page._show_audio_state()
    assert dots["mic_device"].kind == "ok"


def test_device_names_cut_by_windows_are_shown_whole(app, page):
    """Windows coupe certains noms à 31 lettres (« Speakers (VB-Audio Virtual Cabl ») : sous
    chaque liste, on montre le nom entier, pris dans la liste des appareils."""
    assert settings.whole_name("Speakers (VB-Audio Virtual Cabl", [
        "Speakers (VB-Audio Virtual Cabl [MME]",
        "Speakers (VB-Audio Virtual Cable) [Windows WASAPI]"]) == "Speakers (VB-Audio Virtual Cable)"
    assert settings.whole_name("Casque", ["Casque USB [MME]"]) == "Casque"  # nom court : tel quel
    assert settings.whole_name("", ["Casque USB [MME]"]) == ""
    # deux noms entiers possibles : on ne sait pas lequel, le nom reste tel quel (même règle
    # que la liste des appareils)
    assert settings.whole_name("Speakers (VB-Audio Virtual Cabl", [
        "Speakers (VB-Audio Virtual Cable) [Windows WASAPI]",
        "Speakers (VB-Audio Virtual Cable 2) [Windows WASAPI]"]) == "Speakers (VB-Audio Virtual Cabl"
    open_tab(app, page, "audio")
    assert wait_for(app, lambda: page._devices is not None)
    page._devices = {
        "output": ["Speakers (VB-Audio Virtual Cabl [MME]",
                   "Speakers (VB-Audio Virtual Cable) [Windows WASAPI]",
                   "Casque (Logitech G Pro X Gaming [MME]",
                   "Casque (Logitech G Pro X Gaming Headset) [Windows WASAPI]"],
        "input": ["Microphone (Logitech G Pro X Ga [MME]",
                  "Microphone (Logitech G Pro X Gaming Headset) [Windows WASAPI]"]}
    fake_outputs(app)
    audio = app.engine.audio
    audio.cable_name = "Speakers (VB-Audio Virtual Cabl"  # nom donné par Windows (MME)
    audio.monitor_name = "Casque (Logitech G Pro X Gaming"
    audio.mic_name = "Microphone (Logitech G Pro X Ga"
    page._show_audio_state(force=True)
    dots = page.device_dots
    assert dots["output_device"].text == "Utilisé en ce moment : Speakers (VB-Audio Virtual Cable)"
    assert dots["monitor_device"].text == ("Utilisé en ce moment : Casque (Logitech G Pro X Gaming "
                                           "Headset)")
    assert dots["mic_device"].text == ("Utilisé en ce moment : Microphone (Logitech G Pro X "
                                       "Gaming Headset)")
    assert audio.cable_name == "Speakers (VB-Audio Virtual Cabl"  # rien d'autre ne change


def test_test_button_survives_an_exception(app, page, monkeypatch):
    open_tab(app, page, "audio")

    def boom(*_a, **_k):
        raise RuntimeError("cassé exprès")

    monkeypatch.setattr(app.engine, "trigger", boom)
    page.test_button.invoke()
    assert wait_for(app, lambda: has_toast(app, "Le son de test n'est pas parti", "error"))
    assert page.test_button.instate(["!disabled"]) and not page._testing


def test_volumes_and_switches(app, page, monkeypatch):
    open_tab(app, page, "audio")
    applied: list[int] = []
    restarts: list[int] = []
    monkeypatch.setattr(app.engine.audio, "set_volumes", lambda: applied.append(1))
    monkeypatch.setattr(app, "restart_audio", lambda: restarts.append(1))
    monkeypatch.setattr(settings, "RESTART_DELAY_MS", 30)
    app.var("sound_volume", tk.DoubleVar).set(1.2)
    app.var("monitor_volume", tk.DoubleVar).set(0.3)
    app.var("mic_volume", tk.DoubleVar).set(1.5)
    assert (app.cfg["sound_volume"], app.cfg["monitor_volume"], app.cfg["mic_volume"]) == (1.2, 0.3, 1.5)
    assert len(applied) == 3  # pris tout de suite, sans relancer le son
    assert page.monitor_slider.scale.instate(["!disabled"])
    page.monitor_switch.invoke()  # « M'entendre dans le casque » décoché
    assert app.cfg["monitor_enabled"] is False
    assert page.monitor_slider.scale.instate(["disabled"])
    # un interrupteur s'allume ou s'éteint : jamais « coché / décoché » (il n'y a pas de case)
    assert page.device_dots["monitor_device"].text == ("Éteint : allume « M'entendre dans le "
                                                       "casque », plus bas.")
    assert wait_for(app, lambda: restarts == [1], 2.0)
    app._emit("audio", None)
    page.mic_switch.invoke()  # « Envoyer ma voix dans le faux micro » décoché
    assert app.cfg["mic_passthrough"] is False and page.mic_slider.scale.instate(["disabled"])
    # (la relance d'abord : pendant qu'elle tourne, les pastilles disent « Je relance le son… »
    # jusqu'à l'événement « audio » ; sous Windows, elle pouvait partir avant lui)
    assert wait_for(app, lambda: restarts == [1, 1], 2.0)
    app._emit("audio", None)
    assert wait_for(app, lambda: "allume « Envoyer ma voix dans le faux micro »"
                    in page.device_dots["mic_device"].text, 2.0)
    app._emit("audio", None)
    pump(app, 0.1)
    assert restarts == [1, 1]


def test_talk_key_refuses_a_key_already_used(app, page, monkeypatch):
    # sous Linux, l'appli ne sait pas appuyer sur les boutons latéraux de la souris
    monkeypatch.setattr(widgets, "can_press", lambda _name: True)
    open_tab(app, page, "audio")
    assert page.ptt_picker.mouse and page.ptt_picker.exclusive
    assert page.ptt_picker.choose("f8") is False  # F8 = « Jouer un son »
    assert app.cfg["ptt_key"] == "" and has_toast(app, "sert déjà pour", "error")
    assert page.ptt_picker.choose("mouse_x1") is True and app.cfg["ptt_key"] == "mouse_x1"
    # et dans l'autre sens : un raccourci ne peut pas prendre la touche pour parler
    open_tab(app, page, "keys")
    app.toasts.clear()
    assert page.key_pickers["play"].choose("mouse_x1") is False
    assert app.cfg["hotkeys"]["play"] == "f8" and has_toast(app, "ta touche pour parler", "error")


def test_talk_key_the_app_cannot_press_is_refused(app, page, monkeypatch):
    """Une touche pour parler que l'appli ne sait pas appuyer : refusée dès le choix, avec un
    message, au lieu de ne rien faire en partie sans prévenir."""
    open_tab(app, page, "audio")
    assert page.ptt_picker.must_press  # l'option est posée directement, sans détour
    monkeypatch.setattr(widgets, "can_press", lambda name: name != "num5")
    assert page.ptt_picker.choose("num5") is False
    assert app.cfg["ptt_key"] == "" and has_toast(app, "ne sait pas appuyer", "error")
    assert page.ptt_picker.choose("mouse_x1") is True and app.cfg["ptt_key"] == "mouse_x1"
    # seule la touche pour parler est concernée : la touche de tir n'est jamais appuyée par l'appli
    open_tab(app, page, "trigger")
    assert page.fire_picker.choose("num5") is True and app.cfg["fire_key"] == "num5"


# ---------------------------------------------------------------- Déclenchement
def test_trigger_tab_settings(app, page, monkeypatch):
    frame = open_tab(app, page, "trigger")
    shown = all_text(frame)
    for label in ("Touche de tir", "Délai après le tir", "Temps minimum entre deux sons",
                  "Chance de jouer", "Jouer seulement en bataille", "Jouer un son « Canon prêt »",
                  "Secondes après le tir"):
        assert label in shown, label
    assert page.fire_picker.mouse and page.fire_picker.value_label.cget("text") == "Clic gauche"
    # la touche de tir ne peut pas être enlevée : sans elle, plus aucun son au tir
    assert not page.fire_picker.clear_button.winfo_manager()
    assert page.fire_picker.choose("space") and app.cfg["fire_key"] == "space"
    # délai : virgule acceptée, bornes tenues, texte illisible ignoré puis remis
    field = page.fire_delay
    assert field.var.get() == "0,25" and field.unit_label.cget("text") == "seconde"
    field.var.set("0,4")
    assert app.cfg["fire_delay"] == 0.4
    field.var.set("abc")
    assert app.cfg["fire_delay"] == 0.4 and field.entry.instate(["invalid"])
    field.entry.event_generate("<FocusOut>")
    assert field.var.get() == "0,4" and field.entry.instate(["!invalid"])
    field.var.set("99")
    assert app.cfg["fire_delay"] == 10.0  # borne haute
    press_return(app, field.entry)
    assert field.var.get() == "10" and field.unit_label.cget("text") == "secondes"
    field.var.set("-3")
    assert app.cfg["fire_delay"] == 0.0
    field.set(0.25)
    field.plus.invoke()
    assert app.cfg["fire_delay"] == 0.3
    field.minus.invoke()
    field.minus.invoke()
    assert app.cfg["fire_delay"] == 0.2
    page.cooldown.plus.invoke()
    assert app.cfg["cooldown"] == 5.5
    app.var("chance", tk.DoubleVar).set(0.5)
    assert app.cfg["chance"] == 0.5
    # « Jouer seulement en bataille »
    assert app.cfg["battle_detect"] == "auto" and page.battle_var.get() is True
    assert "Si le son ne part jamais en bataille, décoche cette case." in all_text(frame)
    page.battle_check.invoke()
    assert app.cfg["battle_detect"] == "off" and "même dans le hangar" in page.battle_dot.text
    # décoché, le moteur regarde quand même si le jeu est devant : la phrase le dit
    assert page.battle_dot.text == ("Décoché : le son part à chaque tir, même dans le hangar, "
                                    "mais seulement quand le jeu est devant (pas dans Discord "
                                    "ni dans ton navigateur).")
    # décoché, mais le jeu dit « en avion » : pas de son de char, et la page le dit
    app.engine.battle_reason = engine_mod.IN_PLANE
    page._show_battle()
    assert page.battle_dot.kind == "pause"
    assert page.battle_dot.text == "En ce moment : pas de son, tu es en avion ou en hélicoptère."
    app.engine.battle_reason = "vérification désactivée"
    page._show_battle()
    assert page.battle_dot.kind == "off" and "même dans le hangar" in page.battle_dot.text
    page.battle_check.invoke()
    assert app.cfg["battle_detect"] == "auto"
    app.engine.in_battle, app.engine.battle_reason = False, "souris visible (hangar / menu)"
    page._show_battle()
    assert "ne te croit pas en bataille (la souris est visible" in page.battle_dot.text
    app.engine.battle_reason = "en avion ou en hélicoptère"  # le jeu le dit (moteur récent)
    page._show_battle()
    assert "ne te croit pas en bataille (tu es en avion ou en hélicoptère)." in page.battle_dot.text


def test_ready_sound_advice(app, page):
    open_tab(app, page, "trigger")
    assert page.ready_delay.entry.instate(["disabled"]) and not page.advice.winfo_manager()
    page.ready_switch.invoke()
    assert app.cfg["ready_enabled"] is True and page.ready_delay.entry.instate(["!disabled"])
    pump(app, 0.1)
    # pas de son « Canon prêt » : c'est dit, avec le chemin
    assert page.ready_note.winfo_manager() and "Tu n'as pas encore de son « Canon prêt »" in \
        page.ready_note.text
    # même règle que le moteur : avec « Canon prêt » (6 s), le temps minimum entre deux sons
    # vaut le rechargement moins 0,5 s. Plus court (5 s), un clic pendant le rechargement
    # rejouerait le son ; plus long, un vrai tir juste après « Canon prêt » serait muet.
    assert settings.ready_cooldown(6.0) == 5.5 and settings.ready_cooldown(1.0) == 1.5
    assert page.advice.winfo_manager()
    assert "à 5,5 s (il est à 5 s)" in page.advice_text.text and "ou plus" not in \
        page.advice_text.text
    assert page.advice_button.cget("text") == "Mettre 5,5 s"
    page.ready_delay.plus.invoke()
    assert app.cfg["ready_delay"] == 6.5 and page.advice_button.cget("text") == "Mettre 6 s"
    page.advice_button.invoke()
    assert app.cfg["cooldown"] == 6.0 and page.cooldown.var.get() == "6"
    assert not page.advice.winfo_manager() and has_toast(app, "6 s", "ok")
    page.cooldown.minus.invoke()  # le joueur redescend : le conseil revient
    assert app.cfg["cooldown"] == 5.5 and page.advice.winfo_manager()
    # un son « Canon prêt » est ajouté : l'avertissement part
    app.engine.library.add_array(np.zeros(4410, np.float32) + 0.1, 44100, "common", "ready", "Prêt")
    app.refresh_library()
    pump(app, 0.1)
    assert not page.ready_note.winfo_manager()
    page.sounds_link.invoke() if page.sounds_link.winfo_manager() else None
    page.ready_switch.invoke()
    assert app.cfg["ready_enabled"] is False and not page.advice.winfo_manager()


def test_ready_note_names_the_nation(app, page):
    app.cfg["ready_enabled"] = True
    app.sync_vars()
    app.engine.nation = "germany"
    open_tab(app, page, "trigger")
    page._check_ready_sound()
    assert page.ready_note.kind == "warn"
    assert "Tu n'as pas encore de son « Canon prêt » pour la nation « Allemagne » : rien ne " \
        "sera joué." in page.ready_note.text


def test_ready_note_when_nation_not_found_yet(app, page):
    """Nation pas encore reconnue (hangar) : pas de fausse alerte « rien ne sera joué »."""
    x = np.zeros(4410, np.float32) + 0.1
    app.engine.library.add_array(x, 44100, "usa", "ready", "Canon pret")
    app.refresh_library()
    app.cfg["ready_enabled"] = True
    app.sync_vars()
    app.engine.nation = None
    open_tab(app, page, "trigger")
    page._check_ready_sound()
    assert page.ready_note.winfo_manager() and page.ready_note.kind == "info"
    assert "pas encore reconnue" in page.ready_note.text
    assert "rien ne sera joué" not in page.ready_note.text and not page.sounds_link.winfo_manager()
    app.set_nation("usa")
    pump(app, 0.3)
    page._check_ready_sound()
    assert not page.ready_note.winfo_manager()
    # aucune nation n'a de son « Canon prêt » : là, l'avertissement est juste
    app.set_nation("auto")
    app.engine.nation = None
    app.engine.library.remove(app.engine.library.files("usa", "ready")[0])
    app.refresh_library()
    pump(app, 0.2)
    page._check_ready_sound()
    assert page.ready_note.kind == "warn" and "rien ne sera joué" in page.ready_note.text
    assert page.sounds_link.winfo_manager()


# ---------------------------------------------------------------- Raccourcis
def test_keys_tab_lists_every_shortcut(app, page):
    app.var("hotkeys.essai_page", default="f3")  # raccourci déclaré par une page
    app.hotkey_labels["essai_page"] = "Raccourci d'essai"
    app.cfg["hotkeys"]["sans_nom"] = "f2"  # raccourci de la config que personne n'a nommé
    frame = open_tab(app, page, "keys")
    assert set(page.key_pickers) == set(app.cfg["hotkeys"])
    names = list(page.key_pickers)
    assert names[:5] == ["play", "toggle", "stop", "next_nation", "save_capture"]
    assert names[-1] == "capture"  # le raccourci « avancé » à la fin
    shown = all_text(frame)
    for label in ("Jouer un son", "Pause / reprise", "Couper tous les sons", "Nation suivante",
                  "Garder le son du jeu", "Raccourci d'essai", "Sans nom"):
        assert label in shown, label
    # « Nation suivante » (F10) arrête la nation automatique : c'est dit sous la touche
    assert ("Ta nation est alors choisie à la main : l'appli ne la reconnaît plus toute seule. "
            "Pour revenir, clique sur « Auto » dans l'Accueil.") in shown
    assert not any(picker.mouse for picker in page.key_pickers.values())  # clavier seulement
    # seul « Jouer un son » envoie un son dans ton micro : lui seul prévient pour une lettre
    assert [n for n, picker in page.key_pickers.items() if picker.warn_typing] == ["play"]
    assert page.key_pickers["play"].choose("a") and has_toast(app, "sert aussi à écrire", "warn")
    app.toasts.clear()
    assert page.key_pickers["toggle"].choose("b") and not has_toast(app, "sert aussi à écrire")
    page.key_pickers["play"].choose("f8")
    page.key_pickers["toggle"].choose("f9")
    app.toasts.clear()
    assert not page.keys_warning.winfo_manager()
    # changer une touche
    assert page.key_pickers["stop"].choose("f11") and app.cfg["hotkeys"]["stop"] == "f11"
    # un doublon est accepté (hors touche pour parler) mais signalé partout
    assert page.key_pickers["essai_page"].choose("f8") is True
    assert has_toast(app, "F8 sert aussi pour", "warn")
    assert page.keys_warning.winfo_manager() and "F8" in page.keys_warning.text
    assert page._key_notes["play"].winfo_manager() and page._key_notes["essai_page"].winfo_manager()
    assert "Raccourci d'essai" in str(page._key_notes["play"].cget("text"))
    assert not page._key_notes["toggle"].winfo_manager()
    page.key_pickers["essai_page"].clear()
    assert not page.keys_warning.winfo_manager() and not page._key_notes["play"].winfo_manager()
    # la touche de tir en double est signalée aussi
    app.var("fire_key").set("f9")
    pump(app, 0.1)
    assert page._key_notes["toggle"].winfo_manager()
    assert "le tir" in str(page._key_notes["toggle"].cget("text"))
    app.var("fire_key").set("mouse_left")
    # les liens vers les autres touches
    link = next(w for w in frame.winfo_children()[1].body.winfo_children()[0].winfo_children()
                if isinstance(w, tk.ttk.Button))
    link.invoke()
    assert page.tabs.get() == "trigger"


def test_confirmation_sounds_can_be_turned_off(app, page, monkeypatch):
    """Les petits sons de confirmation (F9, F10, tir sans son) se coupent dans Raccourcis."""
    frame = open_tab(app, page, "keys")
    shown = all_text(frame)
    assert "Petits sons de confirmation dans mon casque" in shown
    assert "Tes coéquipiers ne l'entendent pas." in shown
    assert app.cfg["hotkey_beeps"] is True and page.beeps_check.instate(["selected"])
    played: list[object] = []
    monkeypatch.setattr(app, "run_bg", lambda work, *a, **k: played.append(work))
    monkeypatch.setattr(app, "focus_displayof", lambda: None)  # la fenêtre n'est pas devant
    app._feedback("on")
    assert len(played) == 1
    page.beeps_check.invoke()
    assert app.cfg["hotkey_beeps"] is False
    app._feedback("on")
    assert len(played) == 1  # coupé : plus aucun petit son
    page.beeps_check.invoke()
    assert app.cfg["hotkey_beeps"] is True


def test_reset_keys(app, page):
    open_tab(app, page, "keys")
    page.key_pickers["play"].choose("k")
    page.key_pickers["stop"].choose("l")
    reset = next(w for w in page._keys_card.actions.winfo_children())
    asked: list[str] = []

    def cancel(dlg) -> None:
        asked.append(all_text(dlg))
        dlg.cancel()

    auto_answer(cancel)
    reset.invoke()
    assert app.cfg["hotkeys"]["play"] == "k"  # annulé : rien ne bouge
    assert "Pause pour tout couper" in asked[0]  # la question dit que Pause revient
    auto_answer(lambda dlg: dlg.close(True))
    reset.invoke()
    for name, key in config_mod.DEFAULTS["hotkeys"].items():
        if name == "stop":  # Pause, comme au premier lancement (avant : vidée pour toujours)
            assert app.cfg["hotkeys"][name] == engine_mod.STOP_KEY
        else:
            assert app.cfg["hotkeys"][name] == key, name
    assert page.key_pickers["play"].value_label.cget("text") == "F8"
    assert has_toast(app, "Touches d'origine remises.", "ok")
    # la touche pour parler n'est jamais reprise par un raccourci
    app.var("hotkeys.toggle").set("j")
    app.var("ptt_key").set("f9")
    app.toasts.clear()
    reset.invoke()
    assert app.cfg["hotkeys"]["toggle"] == "" and app.cfg["hotkeys"]["play"] == "f8"
    assert has_toast(app, "sauf F9", "warn")
    assert app.key_conflicts() == []
    # Pause déjà prise (ici par la touche pour parler) : « Couper tous les sons » reste vide
    app.var("ptt_key").set("pause")
    app.toasts.clear()
    reset.invoke()
    assert app.cfg["hotkeys"]["stop"] == "" and app.key_conflicts() == []
    assert has_toast(app, "sauf Pause Attn : c'est ta touche pour parler.", "warn")
    # Pause prise par un bouton : on le dit, au lieu d'annoncer « Touches d'origine remises. »
    app.var("ptt_key").set("")
    app.cfg["pads"] = [{**config_mod.new_pad("Rire"), "key": "pause"}]
    app.toasts.clear()
    reset.invoke()
    assert app.cfg["hotkeys"]["stop"] == "" and app.key_conflicts() == []
    assert has_toast(app, "Pause Attn sert déjà (le bouton « Rire ») : « Tout couper » reste "
                          "sans touche.", "warn")


# ---------------------------------------------------------------- Appli
def test_app_tab_theme_scale_folders_log(app, page, monkeypatch):
    frame = open_tab(app, page, "app")
    shown = all_text(frame)
    assert app.version_text() in shown and "au prochain lancement" in shown
    radios = [w for w in frame.winfo_children()[0].body.winfo_children()[0].winfo_children()[1]
              .winfo_children()[0].winfo_children() if isinstance(w, tk.ttk.Radiobutton)]
    assert [str(r.cget("text")) for r in radios] == ["Sombre", "Clair"]
    radios[1].invoke()
    assert theme.name == "light" and app.cfg["theme"] == "light"
    radios[0].invoke()
    assert theme.name == "dark" and app.cfg["theme"] == "dark"
    # taille de l'interface : rangée, et « au prochain lancement » rappelé
    assert page.scale_box.get() == "Normale (100 %)" and not page.scale_note.winfo_manager()
    before = theme.scale
    select(page.scale_box, "Grande (125 %)")
    assert app.cfg["ui_scale"] == 1.25 and page.scale_note.winfo_manager()
    assert theme.scale == before  # rien ne grossit en route : c'est pour le prochain lancement
    select(page.scale_box, "Normale (100 %)")
    assert app.cfg["ui_scale"] == 1.0 and not page.scale_note.winfo_manager()
    app.cfg["ui_scale"] = 1.1  # valeur écrite à la main dans le fichier
    page._refresh_app()
    assert page.scale_box.get() == "Sur mesure (110 %)"
    app.cfg["ui_scale"] = 1.0
    # dossiers et journal
    opened: list[str] = []
    monkeypatch.setattr(app, "open_folder", lambda path: opened.append(str(path)))
    page.folder_button.invoke()
    page.sounds_button.invoke()
    assert opened == [str(app.base), str(app.cfg.sounds_path)]
    page.log_button.invoke()
    assert toasts(app) and ("Journal copié" in toasts(app)[-1]
                            or "Impossible de copier" in toasts(app)[-1])
    box = app.var("check_updates", tk.BooleanVar)
    box.set(False)
    assert app.cfg["check_updates"] is False


def test_check_updates_button(app, page, monkeypatch):
    open_tab(app, page, "app")
    gate = threading.Event()
    answer: dict[str, object] = {"info": None, "error": updater.NO_INTERNET}

    def fake_check(*a, **k):  # sans dépôt : les mises à jour viennent du projet officiel
        gate.wait(5)
        updater.last_error = "" if answer["info"] is not None else answer["error"]
        return answer["info"]

    monkeypatch.setattr(updater, "last_error", "")

    monkeypatch.setattr(updater, "check", fake_check)
    assert page.update_dot.text == "Pas encore vérifié depuis le lancement."
    # 1) pas d'internet
    page.check_button.invoke()
    assert page.check_button.instate(["disabled"]) and page.update_dot.kind == "busy"
    page.check_button.invoke()  # double clic : une seule recherche
    gate.set()
    assert wait_for(app, lambda: not page._checking)
    assert toasts(app, "warn")  # le socle prévient lui aussi
    assert page.check_button.instate(["!disabled"]) and not page.update_button.winfo_manager()
    # la ligne sous la version dit la vraie raison, celle de la vérification (pas « pas encore
    # vérifié »)
    assert page.update_dot.kind == "warn" and page.update_dot.text == updater.NO_INTERNET
    # une autre raison (GitHub débordé) : c'est elle qui est dite
    app.toasts.clear()
    answer["error"] = updater.TOO_MANY
    page.check_button.invoke()
    assert wait_for(app, lambda: not page._checking)
    assert page.update_dot.text == updater.TOO_MANY
    # 2) déjà à jour
    app.toasts.clear()
    answer["info"] = updater.UpdateInfo(available=False, url="", date="", notes="")
    page.check_button.invoke()
    assert wait_for(app, lambda: not page._checking)
    assert page.update_dot.text == "Tu as la dernière version." and page.update_dot.kind == "ok"
    # 3) nouvelle version : le bouton de téléchargement apparaît
    answer["info"] = updater.UpdateInfo(available=True, url="https://exemple.invalid/x.exe",
                                        date="18/12/2026", notes="")
    page.check_button.invoke()
    assert wait_for(app, lambda: not page._checking)
    assert page.update_button.winfo_manager()
    assert page.update_dot.text == "Une nouvelle version est disponible (du 18/12/2026)."
    downloads: list[str] = []
    monkeypatch.setattr(updater, "download", lambda *a, **k: downloads.append("x"))
    auto_answer(lambda dlg: dlg.cancel())  # « Plus tard »
    page.update_button.invoke()
    pump(app, 0.2)
    assert downloads == []


def test_check_updates_that_fails_or_never_answers(app, page, monkeypatch):
    open_tab(app, page, "app")

    def boom(manual=True):
        raise RuntimeError("cassé exprès")

    monkeypatch.setattr(app, "check_updates", boom)
    page.check_button.invoke()
    assert not page._checking and has_toast(app, "Impossible de vérifier les mises à jour", "error")
    assert "Je n'ai pas pu vérifier" in page.update_dot.text
    monkeypatch.setattr(settings, "CHECK_TIMEOUT_MS", 150)
    monkeypatch.setattr(app, "check_updates", lambda manual=True: None)  # ne répond jamais
    page.check_button.invoke()
    assert page._checking
    assert wait_for(app, lambda: not page._checking, 2.0)
    assert page.update_dot.kind == "warn" and "Je n'ai pas pu vérifier" in page.update_dot.text
    monkeypatch.setattr(app, "start_update", boom)
    app.toasts.clear()
    page.start_update()
    assert has_toast(app, "La mise à jour n'a pas pu démarrer", "error")


def test_github_address_and_sync_button(app, page, monkeypatch):
    frame = open_tab(app, page, "app")
    default = config_mod.DEFAULTS["github_repo"]
    assert page.repo_var.get() == default
    # l'adresse ne sert qu'aux sons : les mises à jour viennent toujours du projet officiel
    assert "Sous la forme « nom/projet ». Ne la change que si on te l'a demandé." in all_text(frame)
    assert "mises à jour" not in all_text(page.repo_entry.master.master)
    page.repo_var.set("https://github.com/quelquun/mes-sons.git")
    press_return(app, page.repo_entry)
    assert app.cfg["github_repo"] == "quelquun/mes-sons" and page.repo_var.get() == "quelquun/mes-sons"
    page.repo_var.set("n'importe quoi")
    page.repo_entry.event_generate("<FocusOut>")
    assert app.cfg["github_repo"] == "quelquun/mes-sons" and page.repo_var.get() == "quelquun/mes-sons"
    assert has_toast(app, "Adresse GitHub pas comprise", "error")
    # synchro qui marche
    calls: list[tuple] = []

    def fake_sync(repo, dest, branch="", progress=None, **kw):
        calls.append((repo, threading.current_thread() is threading.main_thread()))
        return {"downloaded": 2, "unchanged": 0, "removed": 0, "total": 2, "kept": 0,
                "trashed": 0, "failed": 0}

    monkeypatch.setattr(sync, "sync_sounds", fake_sync)
    app.toasts.clear()
    page.sync_button.invoke()
    assert wait_for(app, lambda: has_toast(app, "2 nouvelles voix", "ok"))
    assert calls == [("quelquun/mes-sons", False)]  # dans un fil de fond
    # synchro qui échoue (pas d'internet)
    def offline(*a, **k):
        raise OSError("réseau coupé")

    monkeypatch.setattr(sync, "sync_sounds", offline)
    app.toasts.clear()
    assert wait_for(app, lambda: not app.syncing)
    page.sync_button.invoke()
    assert wait_for(app, lambda: has_toast(app, "Impossible de joindre GitHub", "warn"))
    # adresse vide : dit quoi faire, sans rien lancer
    app.toasts.clear()
    page.repo_var.set("")
    page.sync_button.invoke()
    assert app.cfg["github_repo"] == "" and has_toast(app, "Aucune adresse GitHub")
    box = app.var("auto_sync", tk.BooleanVar)
    box.set(False)
    assert app.cfg["auto_sync"] is False
    # le même bouton que sur l'Accueil : c'est d'ici que viennent les voix toutes prêtes
    from wt_soundboard.ui.pages import home
    assert page.sync_button.cget("text") == home.VOICES_TEXT == "⟳ Récupérer les voix"
    shown = all_text(frame)
    assert "Voix toutes prêtes" in shown and "nouvelles voix à chaque lancement" in shown
    assert "Tu n'en as pas besoin" not in shown


# ---------------------------------------------------------------- Détection à l'écran
def fake_capture(app, monkeypatch, *, works: bool = True) -> list[int]:
    """Remplace la photo d'écran du moteur (pas d'écran de jeu ici)."""
    calls: list[int] = []

    def request() -> None:
        calls.append(1)
        if works:
            app.engine.last_capture = fake_screen()
            app.engine.last_capture_size = (1920, 1080)
            app.engine.post("captured", (1920, 1080))

    monkeypatch.setattr(app.engine, "request_capture", request)
    return calls


def test_screen_tab_capture_buttons(app, page, monkeypatch):
    frame = open_tab(app, page, "screen")
    shown = all_text(frame)
    assert "Tu n'en as pas besoin pour jouer" in shown and "appuie sur F7" in shown
    assert "Aucun modèle d'image pour l'instant." in shown
    assert page.capture_dot.text == "Pas encore de photo de ton écran."
    # « Nouveau modèle » sans photo : on dit quoi faire
    page.new_template_button.invoke()
    assert has_toast(app, "Il faut d'abord une photo de ton écran", "warn")
    assert widgets.Dialog.current is None
    # « photo » partout : « capture » veut dire un son gardé (page « Son du jeu »)
    assert page.capture_button.cget("text") == "📷 Prendre la photo"
    assert "Capturer" not in all_text(frame)
    # photo tout de suite
    calls = fake_capture(app, monkeypatch)
    app.toasts.clear()
    page.capture_button.invoke()
    assert calls == [1] and page.capture_dot.kind == "busy"
    assert wait_for(app, lambda: page.capture_dot.kind == "ok")
    assert "Photo de ton écran prise à" in page.capture_dot.text and "1920 × 1080" in page.capture_dot.text
    assert has_toast(app, "Photo de ton écran prise.", "ok")
    # compte à rebours, puis annulation
    monkeypatch.setattr(settings, "CAPTURE_WAIT", 2)
    page.capture_later_button.invoke()
    assert "Photo de l'écran dans 2 s" in page.capture_dot.text
    assert page.capture_later_button.cget("text") == "Annuler"
    page.capture_later_button.invoke()
    assert page._capture_job is None and page.capture_later_button.cget("text") == "Photo dans 2 s"
    pump(app, 0.3)
    assert calls == [1]
    # compte à rebours jusqu'au bout
    monkeypatch.setattr(settings, "CAPTURE_WAIT", 1)
    page.capture_later_button.invoke()
    assert wait_for(app, lambda: calls == [1, 1], 3.0)
    assert wait_for(app, lambda: page.capture_dot.kind == "ok")
    assert page._capture_job is None and page._capture_guard is None


def test_screen_capture_failure_is_said(app, page, monkeypatch):
    open_tab(app, page, "screen")
    monkeypatch.setattr(settings, "CAPTURE_TIMEOUT_MS", 120)
    fake_capture(app, monkeypatch, works=False)  # le moteur ne répond pas
    page.capture_button.invoke()
    assert wait_for(app, lambda: page.capture_dot.kind == "error", 2.0)
    assert has_toast(app, "La photo de l'écran n'a pas marché", "error")

    def boom() -> None:
        raise RuntimeError("cassé exprès")

    monkeypatch.setattr(app.engine, "request_capture", boom)
    app.toasts.clear()
    page.capture_button.invoke()
    assert page.capture_dot.kind == "error" and has_toast(app, "n'a pas marché", "error")
    assert page._capture_guard is None


def test_capture_by_hotkey_from_another_page(app, page, monkeypatch):
    app.show_page("home")
    pump(app, 0.1)
    app.engine.last_capture = fake_screen()
    app.engine.last_capture_size = (1920, 1080)
    app.engine.post("captured", (1920, 1080))
    assert wait_for(app, lambda: has_toast(app, "Photo de ton écran prise.", "ok"))
    toast = next(t for t in app.toasts.toasts if "Photo de ton écran" in t.text)
    button = next(w for w in toast.winfo_children()
                  if isinstance(w, tk.ttk.Button) and "Nouveau modèle" in str(w.cget("text")))
    button.invoke()
    pump(app, 0.2)
    assert app.current_page == "settings" and page.tabs.get() == "screen"
    dialog = page._region_dialog
    assert isinstance(dialog, region.RegionDialog) and not dialog.closed
    page.new_template_button.invoke()  # déjà ouverte : pas de deuxième fenêtre
    assert page._region_dialog is dialog
    dialog.cancel()
    assert app.cfg["templates"] == []


def test_new_template_full_path(app, page, monkeypatch):
    open_tab(app, page, "screen")
    app.engine.last_capture = fake_screen()
    app.engine.last_capture_size = (1920, 1080)
    reloads: list[int] = []
    monkeypatch.setattr(app.engine, "reload_templates", lambda: reloads.append(1))
    page.new_template_button.invoke()
    pump(app, 0.3)
    dialog = page._region_dialog
    assert dialog is widgets.Dialog.current and dialog.winfo_viewable()
    assert 0 < dialog.scale <= 1.0
    assert dialog.winfo_reqwidth() <= dialog.winfo_screenwidth()
    assert dialog.winfo_reqheight() <= dialog.winfo_screenheight()
    shown = all_text(dialog)
    for label in ("Entoure l'image à reconnaître", "Lancer un son quand cette image apparaît",
                  "Reconnaître ma nation", "Savoir si je suis en bataille", "Quel son lancer ?",
                  "Enregistrer le modèle", "Annuler"):
        assert label in shown, label
    assert "Quelle nation ?" not in shown
    # enregistrer sans zone : message, la fenêtre reste
    dialog.save_button.invoke()
    assert not dialog.closed and "Entoure d'abord l'image" in str(dialog.info.cget("text"))
    # zone trop petite tracée à la souris
    canvas = dialog.canvas
    canvas.event_generate("<ButtonPress-1>", x=50, y=50)
    canvas.event_generate("<B1-Motion>", x=51, y=51)
    canvas.event_generate("<ButtonRelease-1>", x=51, y=51)
    assert dialog.box is None and "trop petite" in str(dialog.info.cget("text"))
    # vraie zone tracée à la souris (de droite à gauche, et en sortant de l'image)
    s = dialog.scale
    canvas.event_generate("<ButtonPress-1>", x=int(1880 * s), y=int(70 * s))
    canvas.event_generate("<B1-Motion>", x=int(1850 * s), y=int(50 * s))
    canvas.event_generate("<ButtonRelease-1>", x=int(1810 * s), y=-40)
    x, y, w, h = dialog.box
    tol = 2 + 1 / s  # un pixel de l'écran vaut 1/s pixels de la photo
    assert y == 0 and abs(x - 1810) <= tol and abs(w - 70) <= tol + 1 and abs(h - 70) <= tol
    assert "Zone choisie" in str(dialog.info.cget("text")) and dialog._zoom_photo is not None
    # choix « nation » : la bonne question apparaît
    dialog.kind.set("nation")
    dialog._update_form()
    dialog.update_idletasks()
    assert dialog.nation.winfo_manager() and not dialog.event.winfo_manager()
    dialog.nation.set("France")
    dialog.threshold.set(0.9)
    dialog.select(1810, 30, 1880, 70)
    dialog.save_button.invoke()
    assert dialog.closed and page._region_dialog.closed
    dialog.save()  # double Entrée : rien de plus, pas d'erreur
    (spec,) = app.cfg["templates"]
    assert spec["kind"] == "nation" and spec["nation"] == "france" and spec["threshold"] == 0.9
    assert spec["ref_size"] == [1920, 1080] and spec["enabled"] is True
    assert spec["region"] == pytest.approx([1810 / 1920, 30 / 1080, 70 / 1920, 40 / 1080], abs=1e-5)
    saved = screen.load_image(app.cfg.resolve(spec["file"]))
    assert saved.shape == (40, 70, 3) and (saved == fake_screen()[30:70, 1810:1880]).all()
    assert app.base in app.cfg.resolve(spec["file"]).parents  # rien hors du dossier de l'appli
    assert reloads and has_toast(app, "Modèle d'image enregistré", "ok")
    assert config_mod._valid_template(spec)
    # la ligne du modèle est là
    pump(app, 0.1)
    assert spec["id"] in page._template_rows
    assert "Reconnaît ta nation : France" in all_text(page.templates_box)
    assert not page.templates_empty.winfo_manager()


@pytest.mark.parametrize("ui_scale", [1.0, 1.25, 1.5])
def test_region_window_fits_a_small_screen(tmp_path, monkeypatch, ui_scale):
    """Écran 1366 × 768 + interface agrandie : « Enregistrer le modèle » reste à l'écran."""
    (tmp_path / "config.json").write_text(json.dumps(
        {"ui_scale": ui_scale, "config_version": 2, "auto_sync": False, "check_updates": False}),
        encoding="utf-8")
    monkeypatch.setattr(tk.Misc, "winfo_screenwidth", lambda self: 1366)
    monkeypatch.setattr(tk.Misc, "winfo_screenheight", lambda self: 768)
    # la zone de travail du même écran (sinon, sous Windows, celle du vrai écran de la machine :
    # plus petit, la fenêtre se mettrait à défiler et l'essai ne mesurerait plus la même chose)
    monkeypatch.setattr(widgets, "work_area", lambda _w: (0, 0, 1366, 768 - theme.px(48)))
    a = app_mod.App(tmp_path, network=False, listen=False, strict_threads=True)
    try:
        pump(a, 0.1)
        dialog = region.open_region(a, fake_screen(), (1920, 1080))
        pump(a, 0.2)
        dialog.select(900, 930, 960, 990)
        dialog.update_idletasks()
        room = 768 - theme.px(region.SCREEN_MARGIN)  # barre des tâches et barre de titre
        assert dialog.winfo_reqheight() <= room, (ui_scale, dialog.winfo_reqheight(), room)
        assert dialog.winfo_reqwidth() <= 1366
        assert int(dialog.canvas.cget("height")) >= region.MIN_PHOTO_H
        # la zone tracée tombe toujours au bon endroit sur la photo réduite
        assert dialog.box == (900, 930, 60, 60)
        dialog.cancel()
        pump(a, 0.1)
    finally:
        errors, violations = list(a.errors), list(a.thread_violations)
        a.close()
    assert errors == [] and violations == [] and a.live_threads() == []


def test_region_save_problem_keeps_window_open(app, page, monkeypatch):
    dialog = region.open_region(app, fake_screen(640, 360), (640, 360))
    pump(app, 0.2)
    assert 0 < dialog.scale <= 1.0  # 1.0 sur un grand écran, moins sur un petit (machine d'essai)
    assert dialog.select(10, 10, 60, 40)

    def boom(path, image):
        raise OSError(13, "Permission non accordée")

    monkeypatch.setattr(screen, "save_image", boom)
    dialog.save()
    assert not dialog.closed and app.cfg["templates"] == []
    assert "Impossible d'enregistrer l'image du modèle" in str(dialog.info.cget("text"))
    monkeypatch.undo()
    seen: list[dict] = []
    dialog.on_saved = seen.append
    dialog.kind.set("disappear")
    dialog._update_form()
    dialog.event.set("Canon prêt")
    press_return(app, dialog)  # Entrée enregistre
    assert dialog.closed and seen == app.cfg["templates"]
    assert seen[0]["kind"] == "disappear" and seen[0]["event"] == "ready"
    # photo inutilisable : erreur claire pour celui qui appelle, pas de fenêtre fantôme
    with pytest.raises(ValueError):
        region.open_region(app, np.zeros((0, 0, 3), np.uint8), (0, 0))
    app.engine.last_capture = "pas une image"
    app.engine.last_capture_size = (10, 10)
    open_tab(app, page, "screen")
    page.new_template_button.invoke()
    assert has_toast(app, "n'a pas pu s'ouvrir", "error")
    assert has_toast(app, "Reprends une photo de l'écran et réessaie.", "error")  # quoi faire
    assert has_toast(app, "Si ça revient : Aide, « Copier le journal »", "error")  # et après
    # la fenêtre ratée ne reste pas en mémoire, même cachée
    assert not [c for c in app.winfo_children() if isinstance(c, widgets.Dialog)]
    app.engine.last_capture = None


def test_template_rows_threshold_score_preview_delete(app, page, monkeypatch):
    first = add_template(app, "appear", event="reload", threshold=0.8)
    second = add_template(app, "gate", threshold=0.7)
    frame = open_tab(app, page, "screen")
    assert set(page._template_rows) == {first["id"], second["id"]}
    shown = all_text(frame)
    assert "Lance le son « Rechargement » quand l'image apparaît" in shown
    assert "Dit si tu es en bataille" in shown and "Aucun modèle" not in shown
    row = page._template_rows[first["id"]]
    monkeypatch.setattr(page, "_show_scores", lambda scores: None)  # pas les vrais scores du moteur
    # score en direct
    settings.SettingsPage._show_scores(page, {first["id"]: 0.93, second["id"]: 0.41, "x": 1})
    assert row["score"].cget("text") == "Score : 0,93 · image vue"
    assert str(row["score"].cget("style")) == "Ok.TLabel"
    assert page._template_rows[second["id"]]["score"].cget("text") == "Score : 0,41 · image pas vue"
    # seuil : au-dessus du score, l'image n'est plus « vue »
    reloads: list[int] = []
    monkeypatch.setattr(app.engine, "reload_templates", lambda: reloads.append(1))
    row["threshold"].var.set("0,95")
    assert first["threshold"] == 0.95 and reloads
    assert row["score"].cget("text") == "Score : 0,93 · image pas vue"
    row["threshold"].minus.invoke()
    assert first["threshold"] == 0.94
    row["threshold"].var.set("5")
    assert first["threshold"] == 0.99  # borné
    # actif / éteint
    check = next(w for w in row["threshold"].master.master.winfo_children()
                 if isinstance(w, tk.ttk.Checkbutton))
    check.invoke()
    assert first["enabled"] is False and row["score"].cget("text") == "Éteint"
    check.invoke()
    assert first["enabled"] is True
    # aperçu
    line = row["threshold"].master
    preview, delete = [w for w in line.winfo_children() if isinstance(w, tk.ttk.Button)][::-1][:2]
    assert str(preview.cget("text")) == "Aperçu" and "Supprimer" in str(delete.cget("text"))
    preview.invoke()
    pump(app, 0.2)
    dialog = widgets.Dialog.current
    assert dialog is not None and "C'est ce morceau d'écran" in all_text(dialog)
    dialog.cancel()
    # aperçu d'un modèle dont l'image a disparu
    app.cfg.resolve(second["file"]).unlink()
    page.preview_template(second)
    assert widgets.Dialog.current is None and has_toast(app, "est introuvable", "error")
    # supprimer : annuler garde tout, confirmer enlève le modèle et son image
    path = app.cfg.resolve(first["file"])
    auto_answer(lambda dlg: dlg.cancel())
    delete.invoke()
    assert first in app.cfg["templates"] and path.exists()
    auto_answer(lambda dlg: dlg.close(True))
    delete.invoke()
    assert first not in app.cfg["templates"] and not path.exists()
    assert set(page._template_rows) == {second["id"]}
    page.delete_template(second)  # image déjà absente : pas d'erreur
    assert app.cfg["templates"] == [] and page.templates_empty.winfo_manager()


def test_enter_in_delete_template_keeps_the_template(app, page):
    """EDITEUR-3 (oublié) : dans « Supprimer le modèle », Entrée répondait oui et l'image du
    modèle était effacée pour de bon. Entrée choisit maintenant « Annuler » ; seul un clic sur
    « Supprimer » efface."""
    open_tab(app, page, "screen")
    spec = add_template(app)
    path = app.cfg.resolve(spec["file"])
    asked = []

    def enter(dlg):
        focus = dlg.focus_get()
        asked.append(str(focus.cget("text")) if isinstance(focus, tk.ttk.Button) else "")
        dlg.focus_force()
        dlg.update()
        (dlg.focus_get() or dlg).event_generate("<Return>")

    auto_answer(enter)
    page.delete_template(spec)
    assert asked == ["Annuler"]  # le clavier est sur le bouton sûr : on voit ce que fait Entrée
    assert spec in app.cfg["templates"] and path.exists()
    auto_answer(lambda dlg: dlg.ok_button.invoke())
    page.delete_template(spec)
    assert spec not in app.cfg["templates"] and not path.exists()


def test_same_key_twice_says_which_one_works(app, page):
    """BOUTONS-2 : une touche en double disait « Une seule des deux marchera » sans dire laquelle
    (et c'était faux pour la touche de tir : les deux partent). Les Réglages disent ce qui se
    passe vraiment, avec les mêmes règles que l'écoute du clavier."""
    open_tab(app, page, "keys")
    app.cfg["pads"] = [{"id": "p1", "label": "La 440", "key": "f8", "file": ""}]
    app.var("hotkeys.play").set("f8")
    page._show_conflicts()
    pump(app, 0.1)
    banner = page.keys_warning.text.replace("\u00a0", " ")
    assert "Une seule des deux marchera" not in banner
    assert "Avec F8, c'est « Jouer un son » qui marchera, pas le bouton « La 440 »." in banner
    note = str(page._key_notes["play"].cget("text")).replace("\u00a0", " ")
    assert "c'est ce raccourci qui marchera, pas le bouton « La 440 »." in note
    # la touche de tir : les deux choses arrivent
    app.cfg["pads"] = []
    app.var("fire_key").set("f9")
    app.var("hotkeys.toggle").set("f9")
    page._show_conflicts()
    pump(app, 0.1)
    note = str(page._key_notes["toggle"].cget("text")).replace("\u00a0", " ")
    assert "Chaque tir lancera aussi ce raccourci." in note
    app.var("fire_key").set("mouse_left")
    app.var("hotkeys.toggle").set("f9")
    # la touche pour parler (une vieille config, ou réglée à la main) : la note ne se répète pas
    app.var("ptt_key").set("f9")
    page._show_conflicts()
    pump(app, 0.1)
    note = str(page._key_notes["toggle"].cget("text")).replace("\u00a0", " ")
    assert note == "⚠ F9 sert aussi pour ta touche pour parler. Change l'une des deux."
    banner = page.keys_warning.text.replace("\u00a0", " ")
    assert "F9 sert pour « Pause / reprise » et ta touche pour parler." in banner
    app.var("ptt_key").set("")


def test_keys_tab_says_the_game_gets_the_key_too(app, page):
    """RACCOURCIS-2 : l'appli ne garde jamais une touche pour elle : le jeu la reçoit aussi. C'est
    dit en haut des raccourcis, et choisir F2 ou F12 prévient de ce qu'elles font en jeu."""
    frame = open_tab(app, page, "keys")
    shown = all_text(frame).replace("\u00a0", " ")
    assert "Le jeu reçoit aussi cette touche : prends-en une qui ne sert pas dans ton jeu." in shown
    assert page.key_pickers["stop"].choose("f2")
    assert has_toast(app, "Hell Let Loose", "warn")
    assert page.key_pickers["stop"].choose("f12")
    assert has_toast(app, "photo", "warn")
    # la touche de tir est une touche du jeu par nature : pas de mise en garde
    open_tab(app, page, "trigger")
    app.toasts.clear()
    assert page.fire_picker.choose("f3")
    assert not has_toast(app, "Hell Let Loose")
    app.var("fire_key").set("mouse_left")


def test_reload_mode_and_analysis_settings(app, page, monkeypatch):
    frame = open_tab(app, page, "screen")
    cards = frame.winfo_children()
    radios = [w for w in cards[2].body.winfo_children() if isinstance(w, tk.ttk.Radiobutton)]
    assert len(radios) == 3 and not page.mode_note.winfo_manager()
    radios[1].invoke()  # « à l'écran » sans modèle : aucun son ne partirait, on le dit
    assert app.cfg["reload_mode"] == "screen"
    assert page.mode_note.winfo_manager() and "aucun son ne partira" in page.mode_note.text
    radios[2].invoke()
    assert app.cfg["reload_mode"] == "both" and "seul le tir lance le son" in page.mode_note.text
    add_template(app, "appear")
    page._refresh_screen()
    assert not page.mode_note.winfo_manager()
    radios[0].invoke()
    assert app.cfg["reload_mode"] == "fire_key"
    # nombre d'écrans lu en arrière-plan
    assert wait_for(app, lambda: page._monitors is not None)
    assert "écran" in str(page.monitor_count.cget("text"))
    reloads: list[int] = []
    monkeypatch.setattr(app.engine, "reload_templates", lambda: reloads.append(1))
    page.monitor_field.var.set("0")
    assert app.cfg["monitor_index"] == 1  # jamais 0
    confirm = page._numbers[-1]
    confirm.plus.invoke()
    assert app.cfg["confirm_frames"] == 3 and isinstance(app.cfg["confirm_frames"], int) and reloads
    fps = page._numbers[-2]
    fps.var.set("500")
    assert app.cfg["scan_fps"] == 30


# ---------------------------------------------------------------- fils et fermeture
def test_other_pages_changes_are_followed(app, page, monkeypatch):
    open_tab(app, page, "trigger")
    app.cfg["cooldown"] = 12.0  # changé ailleurs (autre page, moteur)
    app._emit("config", None)
    assert page.cooldown.var.get() == "12"
    app.show_page("home")
    app.cfg["cooldown"] = 3.0
    app._emit("config", None)
    app.show_page("settings")
    pump(app, 0.1)
    assert page.cooldown.var.get() == "3"  # relu en revenant sur la page
    # un changement fait ici est vu par les variables liées des autres pages
    seen: list[float] = []
    var = app.var("cooldown", tk.DoubleVar, on_change=lambda: seen.append(app.cfg["cooldown"]))
    events: list = []
    monkeypatch.setattr(app.pages["help"], "on_event", lambda kind, payload: events.append(kind))
    page.cooldown.plus.invoke()
    assert app.cfg["cooldown"] == 3.5 and var.get() == 3.5 and seen == [3.5]
    assert wait_for(app, lambda: "config" in events, 2.0)  # les autres pages sont prévenues
    assert wait_for(app, lambda: (app.base / "config.json").exists(), 3.0)  # et c'est enregistré
    assert wait_for(app, lambda: json.loads((app.base / "config.json").read_text(
        encoding="utf-8")).get("cooldown") == 3.5, 3.0)


def test_background_work_never_touches_tk_from_a_thread(app, page, monkeypatch):
    """Tout ce qui part en arrière-plan en même temps ; la fixture vérifie les fils fautifs."""
    names: list[str] = []

    def slow_devices(kind):
        names.append(threading.current_thread().name)
        time.sleep(0.05)
        return list(OUTPUTS if kind == "output" else INPUTS)

    monkeypatch.setattr(audio_mod, "list_devices", slow_devices)
    monkeypatch.setattr(updater, "check", lambda *a, **k: (time.sleep(0.05), None)[1])
    monkeypatch.setattr(app.engine, "restart_audio", lambda: time.sleep(0.05))
    fake_outputs(app)
    page._devices = None
    for key in settings.TABS:
        open_tab(app, page, key)
    page.show_tab("audio")
    page.test_button.invoke()
    page.restart_button.invoke()
    page.show_tab("app")
    page.check_button.invoke()
    assert wait_for(app, lambda: not page._restarting and not page._checking and not page._testing
                    and page._devices is not None)
    assert names and all(name.startswith("wt-ui-travail") for name in names)
    assert app.thread_violations == []


def test_closing_during_background_work(tmp_path, monkeypatch):
    release = threading.Event()
    WORK_WAIT = 8.0  # le travail « en cours » dure jusqu'à la fermeture (machine lente : large)

    def slow_devices(kind):
        release.wait(WORK_WAIT)
        return []

    def slow_check(*a, **k):
        release.wait(WORK_WAIT)
        return None

    monkeypatch.setattr(audio_mod, "list_devices", slow_devices)
    monkeypatch.setattr(updater, "check", slow_check)
    a = app_mod.App(tmp_path, network=False, listen=False, strict_threads=True)
    try:
        a.geometry("+0+0")
        pump(a, 0.1)
        monkeypatch.setattr(a.engine, "restart_audio", lambda: release.wait(WORK_WAIT))
        monkeypatch.setattr(a.engine, "trigger", lambda *x, **k: release.wait(WORK_WAIT))
        a.show_page("settings")
        page = a.pages["settings"]
        for key in ("screen", "app", "audio"):
            page.show_tab(key)
        page.test_button.invoke()
        page.restart_button.invoke()
        page.check_updates()
        page.capture_later()  # un compte à rebours en cours
        pump(a, 0.05)
        assert page._testing and page._restarting and page._checking and page._devices_loading
        errors = list(a.errors)
    finally:
        a.close()  # en plein travail : pas de plantage, les fils finissent
    release.set()
    assert errors == [] and a.thread_violations == []
    end = time.monotonic() + 5.0  # les fils libérés finissent
    while a.live_threads() and time.monotonic() < end:
        time.sleep(0.02)
    assert a.live_threads() == []
    assert page._capture_job is None and page._restart_guard is None and page._check_guard is None


def test_ctrl_alt_and_windows_cannot_be_a_shortcut(app, page):
    """RACCOURCIS-4 : tenues, Ctrl, Alt et Windows empêchent tout raccourci de partir : elles
    sont refusées comme raccourci (et comme touche de bouton), avec une phrase simple. La
    touche pour parler, elle, peut rester sur Ctrl (Discord)."""
    from wt_soundboard import inputs

    open_tab(app, page, "keys")
    picker = page.key_pickers["play"]
    before = app.cfg["hotkeys"]["play"]
    for name in ("ctrl_l", "alt_l", "alt_gr", "cmd"):
        assert picker.choose(name) is False, name
        assert app.cfg["hotkeys"]["play"] == before
    assert has_toast(app, inputs.MODIFIER_KEY_TEXT, "error")
    assert picker.choose("shift_r") is True  # Maj, si (le sprint de Hell Let Loose)
    open_tab(app, page, "audio")
    assert page.ptt_picker.choose("ctrl_r") is True and app.cfg["ptt_key"] == "ctrl_r"


def test_take_old_install_button_is_in_the_app_tab(app, page, monkeypatch):
    """MIGRATION-1 : le bouton « Reprendre mes sons de l'ancienne version… » (onglet Appli)
    lance la reprise du socle (App.take_old_install), le même nom que dans l'Aide."""
    from wt_soundboard.ui.pages import help as help_mod

    calls = []
    monkeypatch.setattr(app, "take_old_install", lambda *a, **k: calls.append((a, k)))
    open_tab(app, page, "app")
    assert str(page.take_old_button.cget("text")) == help_mod.TAKE_OLD_BUTTON
    page.take_old_button.invoke()
    assert calls == [((), {})]
