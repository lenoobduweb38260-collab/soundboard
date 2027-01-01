"""Essais de la page « Accueil » (sous Xvfb ; sautés proprement sans écran).

    xvfb-run -a -s "-screen 0 1700x1200x24" python -m pytest -q tests/test_ui_home.py

Pas de carte son ici : une fausse (``FakeSD``) remplace ``sounddevice`` dans le moteur audio.
Chaque appli tourne avec ``strict_threads=True`` : la moindre touche à tkinter hors du fil
principal fait échouer l'essai (vérifié à la fermeture par ``app``).
"""

from __future__ import annotations

import threading
import time
import types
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

import wt_soundboard.audio as audio_mod  # noqa: E402
from wt_soundboard import fx  # noqa: E402
from wt_soundboard import engine as engine_mod  # noqa: E402
from wt_soundboard.engine import LastPlayed  # noqa: E402
from wt_soundboard.nations import NATIONS  # noqa: E402
from wt_soundboard.ui import app as app_mod  # noqa: E402
from wt_soundboard.ui import theme, widgets  # noqa: E402
from wt_soundboard.ui.pages import home  # noqa: E402


SR = 44100


# ---------------------------------------------------------------- aides
def pump(app, seconds: float = 0.2) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.update()
        time.sleep(0.005)


def wait_for(app, condition, timeout: float = 10.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        app.update()
        if condition():
            return True
        time.sleep(0.005)
    return bool(condition())


def settle(app, timeout: float = 60.0) -> None:
    """Attend la fin des travaux de fond (chargement des effets au démarrage…)."""
    wait_for(app, lambda: not app._bg_threads, timeout)


def toasts(app, kind: str | None = None) -> list[str]:
    return [t.text for t in app.toasts.toasts if kind is None or t.kind == kind]


def tone(seconds: float = 0.4, freq: float = 220.0) -> np.ndarray:
    t = np.arange(int(SR * seconds)) / SR
    return (0.4 * np.sin(2 * np.pi * freq * t)).astype(np.float32)


def text_of(widget) -> str:
    """Texte d'un label, espaces insécables ramenés à des espaces simples."""
    return str(widget.cget("text")).replace("\u00a0", " ")


def shown(widget) -> bool:
    return bool(widget.winfo_manager()) and bool(widget.winfo_ismapped())


def toast_button(app, label: str):
    """Le bouton d'action d'un message (« Voir le journal »…), ou None."""
    for toast in app.toasts.toasts:
        for child in toast.winfo_children():
            if child.winfo_class() == "TButton" and str(child.cget("text")) == label:
                return child
    return None


# --- fausse carte son (même principe que tests/test_integration.py)
class FakeStream:
    made: list["FakeStream"] = []  # tous les flux ouverts (pour voir ceux qui restent ouverts)

    def __init__(self, kind, device=None, samplerate=None, channels=None, dtype=None,
                 callback=None, latency=None):
        self.kind, self.device, self.samplerate, self.channels = kind, device, samplerate, channels
        self.callback = callback
        self.active = self.closed = False
        FakeStream.made.append(self)

    def start(self):
        self.active = True

    def stop(self):
        self.active = False

    def close(self):
        self.closed = True


class FakeSD:
    """Faux sounddevice : une liste de périphériques, aucun son réel."""

    def __init__(self, devices, default_out=-1, default_in=-1, rate=48000.0):
        self.devices = [{"name": name, "hostapi": 0, "max_input_channels": ins,
                         "max_output_channels": outs, "default_samplerate": rate}
                        for name, ins, outs in devices]
        self.default = types.SimpleNamespace(device=[default_in, default_out])

    def query_devices(self, device=None, kind=None):
        return self.devices if device is None else self.devices[device]

    def query_hostapis(self, index=None):
        apis = [{"name": "MME", "default_input_device": self.default.device[0]}]
        return apis if index is None else apis[index]

    def OutputStream(self, **kw):  # noqa: N802
        return FakeStream("output", **kw)

    def InputStream(self, **kw):  # noqa: N802
        return FakeStream("input", **kw)


CABLE_IN = ("CABLE Input (VB-Audio Virtual Cable)", 0, 2)
CABLE_OUT = ("CABLE Output (VB-Audio Virtual Cable)", 2, 0)
HEADSET = ("Casque (Realtek(R) Audio)", 0, 2)
MIC = ("Microphone (Realtek(R) Audio)", 1, 0)


def fake_sd(cable: bool = True, mic: bool = True, headset: bool = True) -> FakeSD:
    devices = ([CABLE_IN] if cable else []) + ([HEADSET] if headset else []) + (
        [MIC] if mic else []) + ([CABLE_OUT] if cable else [])
    names = [d[0] for d in devices]
    return FakeSD(devices, default_out=names.index(HEADSET[0]) if headset else -1,
                  default_in=names.index(MIC[0]) if mic else -1)


def soundcard(app, monkeypatch, *, cable: bool = True, mic: bool = True, headset: bool = True,
              broken: bool = False) -> None:
    """Remplace la carte son du moteur par une fausse, puis relance le son."""
    monkeypatch.setattr(audio_mod, "sd", None if broken else fake_sd(cable, mic, headset))
    app.engine.restart_audio()
    pump(app, 0.15)
    app.toasts.clear()
    app.pages["home"].refresh(force=True, recount=True)


def add_sound(app, nation: str = "common", event: str = "reload", name: str = "Rechargez",
              seconds: float = 0.4) -> Path:
    path = app.engine.library.add_array(tone(seconds), SR, nation, event, name)
    app.refresh_library()
    pump(app, 0.1)
    return path


def make_app(tmp_path, **kw):
    a = app_mod.App(tmp_path, network=False, listen=False, strict_threads=True, **kw)
    a.geometry("+0+0")
    pump(a, 0.15)
    return a


@pytest.fixture
def app(tmp_path):
    a = make_app(tmp_path)
    yield a
    widgets.Dialog.auto = None
    settle(a)
    errors, violations = list(a.errors), list(a.thread_violations)
    a.close()
    assert a.live_threads() == [] and errors == [] and violations == []


@pytest.fixture
def page(app):
    app.show_page("home")
    pump(app, 0.1)
    return app.pages["home"]


# ---------------------------------------------------------------- phrases (sans widgets)
def test_mic_step_says_what_is_wrong():
    cfg = {"mic_passthrough": True, "output_device": ""}
    audio = types.SimpleNamespace(error=None, cable=None, mic=None)
    step = home.mic_step(audio, cfg)
    assert (step.kind, step.mode, step.todo) == ("error", "missing", "installe le faux micro")
    step = home.mic_step(audio, {"output_device": "CABLE Input (ancien)"})
    assert step.mode == "missing" and "CABLE Input (ancien)" in step.text
    audio.error = "carte son introuvable."
    step = home.mic_step(audio, cfg)
    assert (step.kind, step.mode, step.todo) == ("error", "nocard", "fais marcher le son")
    assert step.text == "Le son ne marche pas : carte son introuvable."
    # une erreur qui se corrige dans Réglages (micro mal choisi, appareil introuvable…)
    audio.error = "Appareil audio introuvable : Casque USB (débranché ?)"
    step = home.mic_step(audio, cfg)
    assert (step.kind, step.mode, step.todo) == ("error", "error", "corrige le réglage du son")
    audio.error, audio.cable = None, object()
    step = home.mic_step(audio, cfg)
    assert (step.kind, step.mode) == ("warn", "novoice") and step.todo
    assert home.mic_step(audio, {"mic_passthrough": False}).kind == "ok"
    audio.mic = object()
    assert home.mic_step(audio, cfg) == home.Step(
        "ok", "Prêt : les sons et ta voix passent par le faux micro.", "", "ok")
    step = home.mic_step(audio, cfg, ["cable"])
    assert (step.kind, step.mode) == ("warn", "stopped") and "Relancer le son" in step.text
    # seul le micro s'est arrêté (débranché) : c'est sa voix qui ne passe plus
    step = home.mic_step(audio, cfg, ["mic"])
    assert (step.kind, step.mode) == ("warn", "stopped")
    assert step.text.startswith("Ta voix ne passe plus : ton micro s'est arrêté")
    assert "Relancer le son" in step.text
    assert home.mic_step(audio, cfg, ["mic", "cable"]).text.startswith("Un appareil de son")
    # l'appli relance le son toute seule : on ne demande pas de rebrancher ni d'installer
    for cable in (object(), None):  # (entre deux essais, le faux micro peut manquer)
        audio.cable = cable
        step = home.mic_step(audio, cfg, ["cable"], recovering=True)
        assert (step.kind, step.mode) == ("warn", "stopped")
        assert step.text == home.RECOVERING_TEXT and "tout seul" in step.text
        assert "Rebranche" not in step.text and "installé" not in step.text


def test_fake_mic_that_refuses_to_start_asks_to_restart_the_sound():
    """Le pilote du faux micro refuse de démarrer (audio.CABLE_BLOCKED_TEXT) : rien à corriger
    dans Réglages, seulement « Relancer le son » (avant : « corrige le réglage du son »)."""
    cfg = {"mic_passthrough": True, "output_device": ""}
    audio = types.SimpleNamespace(error=audio_mod.CABLE_BLOCKED_TEXT, cable=None, mic=None)
    step = home.mic_step(audio, cfg)
    assert (step.kind, step.mode, step.todo) == ("error", "nocard", "relance le son")
    assert step.text == f"Le son ne marche pas : {audio_mod.CABLE_BLOCKED_TEXT}."
    assert "Relancer le son" in step.text


def test_new_devices_are_found_by_restarting_the_sound():
    """« Relancer le son » relit la liste des appareils (audio.refresh_devices) : un micro
    branché après le lancement est trouvé sans relancer l'appli. Seule l'installation de
    VB-Cable demande de redémarrer le PC."""
    cfg = {"mic_passthrough": True, "output_device": ""}
    audio = types.SimpleNamespace(error=None, cable=None, mic=None)
    assert "Si tu viens de l'installer, redémarre le PC." in home.mic_step(audio, cfg).text
    audio.cable = object()
    step = home.mic_step(audio, cfg)
    assert step.mode == "novoice" and "réessaie" not in step.text
    assert step.text.endswith("Branche-le, puis clique sur « Relancer le son ».")
    assert "relance l'appli" not in step.text


def test_windows_output_on_the_fake_mic_is_a_warning():
    """Sortie par défaut de Windows = faux micro : le jeu part dans le micro, le joueur n'entend
    rien. L'étape 1 le dit (avec le geste dans Windows) au lieu de « Prêt »."""
    cfg = {"mic_passthrough": True, "output_device": ""}
    audio = types.SimpleNamespace(error=None, cable=object(), mic=object(), part_problems=[])
    assert home.mic_step(audio, cfg).kind == "ok"  # sans l'information : comme avant
    audio.default_is_cable = True
    step = home.mic_step(audio, cfg)
    assert (step.kind, step.mode) == ("warn", "default_cable")
    assert "tes coéquipiers entendent ton jeu" in step.text and "→ Sortie" in step.text
    # (son casque peut encore donner les sons de l'appli : c'est le jeu qu'il n'entend plus)
    assert "tu ne l'entends plus" in step.text and "n'entends rien" not in step.text
    assert step.todo == "choisis ton casque dans Windows"
    # (vu au lancement du son : après le changement dans Windows, il faut le relancer)
    assert step.text.endswith("Puis clique sur « Relancer le son ».")
    audio.default_is_cable = "oui"  # (seul un vrai True compte)
    assert home.mic_step(audio, cfg).kind == "ok"


def test_sounds_step_counts_for_the_current_nation():
    counts = home.Counts
    assert home.sounds_step(counts(), None).kind == "error"
    assert home.sounds_step(counts(), "france").todo == "ajoute des sons"
    step = home.sounds_step(counts(total=2), "france")  # deux sons, tous désactivés
    assert step.kind == "warn" and "Tu as 2 sons" in step.text
    # (« France : 1 son » : pas d'article à accorder avec le nom de la nation)
    assert home.sounds_step(counts(own=1, ready=1, total=1), "france").text == (
        "France : 1 son. Il part à chaque tir.")
    assert home.sounds_step(counts(own=3, ready=4, total=4), "france").text.startswith(
        "France : 3 sons.")
    step = home.sounds_step(counts(common=1, ready=1, total=1), "japan")
    assert step.kind == "ok" and step.text == (
        "Japon : aucun son. L'appli joue ton son de « Toutes les nations ».")
    step = home.sounds_step(counts(common=2, ready=2, total=2), "japan")
    assert "tes 2 sons de « Toutes les nations »" in step.text
    step = home.sounds_step(counts(ready=6, total=6), "japan")
    assert (step.kind, step.mode) == ("warn", "nation") and step.text.startswith(
        "Japon : aucun son (les tiens sont rangés dans d'autres nations).")
    step = home.sounds_step(counts(ready=1, total=1), "japan")
    assert "(le tien est rangé dans une autre nation)" in step.text
    step = home.sounds_step(counts(common=1, ready=7, total=7), None)
    assert step.kind == "ok" and "Tes 6 autres sons" in step.text
    step = home.sounds_step(counts(common=1, ready=2, total=2), None)
    assert "Ton autre son" in step.text
    step = home.sounds_step(counts(ready=3, total=3), None)  # tout est rangé par nation
    assert (step.kind, step.mode) == ("warn", "unknown") and "Choisis ton drapeau" in step.text
    assert step.text.startswith("Tu as 3 sons, mais ils sont rangés par nation")
    step = home.sounds_step(counts(ready=1, total=1), None)  # un seul : pas de « ils sont »
    assert step.text.startswith("Ton son est rangé dans une nation") and "ils" not in step.text
    # aucun son : les voix toutes prêtes sont proposées en premier
    assert "Récupère les voix toutes prêtes" in home.sounds_step(counts(), None).text
    # elles sont en train d'arriver : attendre, pas « ajoute des sons »
    step = home.sounds_step(counts(), None, syncing=True)
    assert (step.kind, step.todo, step.mode) == ("info", "", "syncing")
    assert step.text == home.SYNCING_TEXT + home.SYNCING_FLAG_HINT and "aucun son" not in step.text
    assert "en bas à gauche" in step.text and "drapeau" in step.text
    # le drapeau, seulement avec GeForce Now (sur ce PC, « Auto » trouve la nation tout seul)
    assert "GeForce Now" in home.SYNCING_FLAG_HINT
    # nation déjà connue : rien à cliquer en attendant
    assert home.sounds_step(counts(), "france", syncing=True).text == home.SYNCING_TEXT
    # des sons déjà là : la récupération ne change rien à la phrase
    assert home.sounds_step(counts(own=1, ready=1, total=1), "france", syncing=True).kind == "ok"


def test_nation_battle_and_headline_texts():
    counts = home.Counts
    step = home.nation_step("manual", "france", counts(), "f10")
    assert step.kind == "ok" and "France" in step.text and "F10" in step.text
    assert "appuie" not in home.nation_step("manual", "france", counts(), "").text
    assert "Trouvée toute seule : Allemagne" in home.nation_step("auto", "germany", counts()).text
    assert home.nation_step("auto", None, counts()).kind == "info"
    step = home.nation_step("auto", None, counts(ready=3, total=3))
    assert (step.kind, step.todo) == ("warn", "choisis ton drapeau")

    assert home.battle_line(True, "souris cachée (en bataille)") == ("ok", "En bataille : oui", "")
    kind, title, detail = home.battle_line(False, "souris visible (hangar / menu)")
    assert (kind, title) == ("off", "En bataille : non (hangar ou menu)")
    assert detail == "Les sons attendent la bataille."
    assert "fenêtre active" in home.battle_line(False, "le jeu n'est pas au premier plan")[1]
    assert "véhicule" in home.battle_line(False, "API du jeu")[1]
    assert home.battle_line(True, "vérification désactivée", "off")[1] == "En bataille : pas vérifié"
    assert home.battle_line(True, "non vérifié")[0] == "info"
    # case décochée : le son ne part que si le jeu est devant (plus « partout »)
    for in_battle, reason in ((True, "vérification désactivée"), (False, engine_mod.NOT_IN_FRONT)):
        kind, title, detail = home.battle_line(in_battle, reason, "off")
        assert (kind, title) == ("info", "En bataille : pas vérifié")
        assert detail.startswith("Le son part à chaque tir dès que le jeu est devant")
        assert "partout" not in detail
    # en avion ou en hélicoptère : aucun son, même case décochée (raison du moteur)
    for detect in ("auto", "off"):
        kind, title, detail = home.battle_line(False, engine_mod.IN_PLANE, detect)
        assert (kind, title) == ("off", "En bataille : non (tu es en avion ou en hélicoptère)")

    ok = home.Step("ok", "")
    assert home.headline([ok, ok, ok], False).startswith("Tout est prêt.")
    # tout est vert : le dernier réglage (le micro du jeu ou de Discord) est rappelé
    assert "« CABLE Output » comme micro" in home.headline([ok, ok, ok], False)
    syncing = home.Step("info", "", "", "syncing")
    assert home.headline([ok, syncing, ok], False) == home.SYNCING_HEADLINE
    assert "ajoute des sons" not in home.SYNCING_HEADLINE
    assert home.headline([ok, ok, ok], True).startswith("En pause")
    todo = home.Step("error", "", "installe le faux micro")
    assert home.headline([todo, ok, ok], False) == (
        "Il reste une chose à faire, à l'étape 1 : installe le faux micro.")
    assert home.headline([ok, todo, todo], True).startswith(
        "Il reste 2 choses à faire. Commence par l'étape 2 :")


def test_nation_step_says_last_nation_and_geforce_now():
    counts = home.Counts
    # Auto, le jeu n'a encore rien dit, le moteur garde la dernière nation sûre : pas « trouvée »
    step = home.nation_step("auto", "germany", counts(own=2, ready=2, total=2), "",
                            engine_mod.LAST_TIME)
    assert (step.kind, step.mode) == ("info", "last") and "Trouvée" not in step.text
    assert "Allemagne (ta dernière nation)" in step.text and "clique sur ton drapeau" in step.text
    assert home.nation_step("auto", "germany", counts(), "", engine_mod.API_SOURCE).mode == "found"
    # GeForce Now vu devant, le jeu ne répond jamais : un avertissement, même avec des sons
    # « Toutes les nations » (avant : une simple information)
    step = home.nation_step("auto", None, counts(common=2, ready=5, total=5), cloud=True)
    assert (step.kind, step.todo) == ("warn", "choisis ton drapeau")
    assert step.text.startswith("Tu joues avec GeForce Now")
    assert home.nation_step("auto", None, counts(common=2, ready=5, total=5)).kind == "info"
    assert home.nation_step("manual", "france", counts(), cloud=True).kind == "ok"
    # GeForce Now et la nation de la dernière fois : elle ne changera jamais toute seule
    step = home.nation_step("auto", "germany", counts(own=2, ready=2, total=2), "",
                            engine_mod.LAST_TIME, cloud=True)
    assert (step.kind, step.todo, step.mode) == ("warn", "choisis ton drapeau", "cloud")
    assert step.text.startswith("Tu joues avec GeForce Now")
    assert "Allemagne (ta dernière nation)" in step.text and "clique sur ton drapeau" in step.text
    # (une nation lue à l'écran reste « trouvée », même avec GeForce Now)
    assert home.nation_step("auto", "germany", counts(), "", "écran", cloud=True).mode == "found"


def test_refused_shot_text():
    """La raison du dernier tir sans son, lue au moment du clic (``engine.last_refusal``)."""
    now = 1_700_000_000.0
    stamp = time.strftime("%H:%M:%S", time.localtime(now - 30))
    text = home.refusal_text((now - 30, "le jeu n'était pas au premier plan"), None, now)
    assert text == f"Dernier tir entendu à {stamp} : pas de son, le jeu n'était pas au premier plan."
    assert home.refusal_text((now - 30, "L'appli était en pause."), None, now).endswith(
        "pas de son, l'appli était en pause.")
    played = LastPlayed(None, None, "reload", now - 10)  # un son est parti depuis : rien à dire
    assert home.refusal_text((now - 30, "pause"), played, now) == ""
    assert home.refusal_text((now - 3600, "pause"), None, now) == ""  # trop vieux
    for broken in (None, (), ("x", "y"), (now, ""), "texte", (float("nan"), "pause")):
        assert home.refusal_text(broken, None, now) == ""
    # la vraie valeur du moteur (Refusal) et ses vraies raisons
    why = engine_mod.REFUSAL_WHY[engine_mod.NOT_IN_FRONT]
    assert home.refusal_text(engine_mod.Refusal(now - 30, why), None, now) == (
        f"Dernier tir entendu à {stamp} : pas de son, {why}.")


def test_session_and_trigger_texts():
    assert home.session_text(None, 0) == "Aucun son joué depuis le lancement."
    last = LastPlayed(Path("sounds/france/reload/Chargez.wav"), "france", "reload", 0.0)
    text = home.session_text(last, 1)
    assert "« Chargez » (France)" in text and text.endswith("1 son joué depuis le lancement.")
    assert home.session_text(last, 7).endswith("7 sons joués depuis le lancement.")
    assert "le bip de test" in home.last_text(LastPlayed(None, None, "reload", 0.0))
    assert "(bouton)" in home.last_text(LastPlayed(Path("pads/Rire.wav"), None, "pad", 0.0))

    cfg = {"fire_key": "mouse_left", "reload_mode": "fire_key",
           "hotkeys": {"play": "f8", "toggle": "f9"}}
    assert home.trigger_text(cfg) == (
        "Un son part tout seul quand tu tires (Clic gauche). F8 : jouer un son · F9 : pause.")
    image = {"templates": [{"kind": "appear", "enabled": True}]}  # un modèle d'image allumé
    assert home.trigger_text({"reload_mode": "screen", "hotkeys": {}, **image}) == (
        "Un son part quand l'appli voit le rechargement à l'écran.")
    assert home.trigger_text({"fire_key": "space", "hotkeys": None}).endswith(")."), "sans raccourci"
    # sans touche de tir, rien ne part quand il tire : ne plus promettre « quand tu tires (Aucune) »
    for empty in ("", None):
        text = home.trigger_text({"fire_key": empty, "reload_mode": "fire_key", "hotkeys": {}})
        assert text.startswith("Aucune touche de tir : aucun son ne part quand tu tires.")
        assert "Aucune)" not in text and "Déclenchement" in text
        text = home.trigger_text({"fire_key": empty, "reload_mode": "both", "hotkeys": {},
                                  **image})
        assert text.startswith("Un son part quand l'appli voit le rechargement à l'écran")
        assert "quand tu tires" not in text
        # « Les deux », sans modèle d'image ni touche de tir : rien ne part
        text = home.trigger_text({"fire_key": empty, "reload_mode": "both", "hotkeys": {}})
        assert text.startswith("Aucune touche de tir : aucun son ne part")
        assert not home.trigger_works({"fire_key": empty, "reload_mode": "both"})
    assert home.trigger_works({"fire_key": "", "reload_mode": "both", **image})


def test_screen_mode_without_image_says_no_sound_will_go():
    """« Quand l'image de rechargement apparaît » sans modèle d'image actif : aucun son ne part,
    et la carte « En jeu » le dit (plus « Un son part quand l'appli voit le rechargement »)."""
    for templates in ([], [{"kind": "appear", "enabled": False}], [{"kind": "capture"}], None):
        cfg = {"fire_key": "mouse_left", "reload_mode": "screen", "hotkeys": {},
               "templates": templates}
        assert home.trigger_text(cfg) == home.NO_TEMPLATE_TEXT
        assert not home.trigger_works(cfg)
        assert "Quand je tire" in home.NO_TEMPLATE_TEXT
        assert "Détection à l'écran" in home.NO_TEMPLATE_TEXT
    # « Les deux » sans modèle : seul le tir compte, c'est ce qui est dit
    cfg = {"fire_key": "mouse_left", "reload_mode": "both", "hotkeys": {}, "templates": []}
    assert home.trigger_text(cfg) == "Un son part tout seul quand tu tires (Clic gauche)."
    assert home.trigger_works(cfg)
    cfg["templates"] = [{"kind": "disappear"}]  # (allumé par défaut)
    assert "ou quand l'appli voit le rechargement" in home.trigger_text(cfg)


def test_vbcable_address_is_the_one_of_the_old_interface():
    # l'adresse de la v1 (gui_v1.py, supprimé depuis que tout est porté)
    assert home.VBCABLE_URL == "https://vb-audio.com/Cable/"


# ---------------------------------------------------------------- la page se construit
def test_first_launch_says_what_is_missing(app, page, monkeypatch):
    soundcard(app, monkeypatch, cable=False)
    assert isinstance(page, home.HomePage) and app.current_page == "home"
    titles = [text_of(c.title_label) for c in (page.mic_card, page.sounds_card,
                                                page.nation_card, page.play_card)]
    assert titles == ["1. Faux micro", "2. Tes sons", "3. Ta nation", "4. En jeu"]
    assert [page.steps[k].kind for k in ("mic", "sounds", "nation")] == ["error", "error", "info"]
    assert text_of(page.subtitle_label) == (
        "Il reste 2 choses à faire. Commence par l'étape 1 : installe le faux micro.")
    assert "pas installé" in text_of(page.mic_text)
    # avec GeForce Now : le geste exact dans Windows, pas seulement « dans le son de Windows »
    # (dans la fenêtre d'installation et dans l'Aide ; ici le faux micro n'est pas encore là)
    # (où dans Discord, et comment vérifier le micro de GeForce Now : Ctrl+G, comme le LISEZ-MOI)
    assert home.CABLE_HINT == (
        "Choisis « CABLE Output » comme micro dans War Thunder ou Discord (Discord : Paramètres "
        "→ Voix et vidéo → Périphérique d'entrée). Avec GeForce Now : clic droit sur le "
        "haut-parleur, en bas à droite → Paramètres du son → Entrée, puis pendant la partie, "
        "appuie sur Ctrl+G pour vérifier que le micro de GeForce Now est allumé.")
    assert not page.cable_link.winfo_manager()
    assert "aucun son" in text_of(page.sounds_text)
    # le bouton à cliquer en premier est le seul en couleur
    assert shown(page.install_button) and shown(page.retry_button)
    styles = {name: str(getattr(page, name).cget("style")) for name in (
        "install_button", "retry_button", "record_button", "pack_button", "test_button")}
    assert [n for n, s in styles.items() if s == "Accent.TButton"] == ["install_button"]
    assert text_of(page.install_button) == "Installer VB-Cable"
    # le même nom que dans le bandeau et Réglages (les textes disent « clique sur « Relancer… »)
    assert text_of(page.retry_button) == "⟳ Relancer le son"
    assert text_of(page.record_button).endswith("Enregistrer ma voix")
    assert text_of(page.pack_button).endswith("Ajouter des bruitages")
    assert text_of(page.test_button).endswith("Tester un son")
    # drapeaux : Auto + toutes les nations, Auto choisi
    for picker in (page.picker_line, page.picker_grid):
        assert list(picker.tiles) == ["auto", *NATIONS] and picker.get() == "auto"
    assert shown(page.picker) and page.picker in (page.picker_line, page.picker_grid)
    # journal replié, avec sa dernière ligne à côté du lien
    assert not page.log_card.winfo_manager()
    assert text_of(page.log_toggle) == "Afficher le journal d'activité"
    assert text_of(page.last_label) == "Aucun son joué depuis le lancement."


def test_everything_ready_state(app, page, monkeypatch):
    soundcard(app, monkeypatch)
    add_sound(app, "france", name="Chargez")
    add_sound(app, "france", name="On recharge")
    app.set_nation("france")
    pump(app, 0.2)
    assert [page.steps[k].kind for k in ("mic", "sounds", "nation")] == ["ok", "ok", "ok"]
    assert text_of(page.subtitle_label).startswith("Tout est prêt.")
    assert text_of(page.mic_text) == "Prêt : les sons et ta voix passent par le faux micro."
    # faux micro là : un lien d'une ligne vers l'Aide (« où le choisir »)
    assert shown(page.cable_link)
    assert text_of(page.cable_link).startswith("Où choisir « CABLE Output » ?")
    assert text_of(page.sounds_text).startswith("France : 2 sons.")
    assert "Choisie par toi : France" in text_of(page.nation_text)
    assert not page.mic_buttons.winfo_manager()  # plus rien à installer ni à réessayer
    assert str(page.test_button.cget("style")) == "Accent.TButton"
    assert str(page.pack_button.cget("style")) == "TButton"
    assert app.status()[0] == "ok"


def test_voice_not_passing_and_no_sound_card(app, page, monkeypatch):
    soundcard(app, monkeypatch, mic=False)
    assert page.steps["mic"].mode == "novoice"
    assert "pas ta voix" in text_of(page.mic_text)
    assert shown(page.retry_button) and not page.install_button.winfo_manager()
    assert "étape 1 : fais passer ta voix" in text_of(page.subtitle_label)

    assert text_of(page.retry_button) == "⟳ Relancer le son"
    soundcard(app, monkeypatch, broken=True)
    assert page.steps["mic"].mode == "nocard"
    assert text_of(page.retry_button) == "⟳ Relancer le son"
    assert text_of(page.mic_text) == "Le son ne marche pas : carte son introuvable."
    assert shown(page.retry_button) and not page.install_button.winfo_manager()
    assert not page.settings_button.winfo_manager()  # rien à choisir dans Réglages
    assert str(page.retry_button.cget("style")) == "Accent.TButton"


def test_sound_error_from_a_setting_points_to_the_settings(app, page, monkeypatch):
    """« Mon micro » réglé sur le faux micro : réessayer ne sert à rien, il faut aller dans Réglages."""
    app.cfg["mic_device"] = CABLE_OUT[0]
    soundcard(app, monkeypatch)
    pump(app, 0.2)
    step = page.steps["mic"]
    # (« Mon micro » devient « Ton micro », le vrai nom du réglage, dans audio.py : l'essai
    # accepte les deux ; le mot « lui-même » choisit le mode et reste dans les deux textes)
    assert (step.kind, step.mode) == ("error", "error") and "lui-même" in step.text
    assert "Ton micro" in step.text or "Mon micro" in step.text
    assert "étape 1 : corrige le réglage du son" in text_of(page.subtitle_label)
    assert shown(page.settings_button) and shown(page.retry_button)
    assert text_of(page.settings_button) == "⚙ Réglages du son"
    accent = [b for b in (page.install_button, page.retry_button, page.settings_button,
                          page.record_button, page.pack_button, page.test_button)
              if str(b.cget("style")) == "Accent.TButton"]
    assert accent == [page.settings_button]
    assert not page.audio_settings_button.winfo_manager()  # pas de lien en double
    page.settings_button.invoke()
    assert app.current_page == "settings"
    settings = app.pages["settings"]
    if hasattr(settings, "show_tab"):
        assert settings._tab == "audio"
    # réglage corrigé : le bouton disparaît, le lien revient
    app.show_page("home")
    app.cfg["mic_device"] = ""
    soundcard(app, monkeypatch)
    pump(app, 0.2)
    assert page.steps["mic"].kind == "ok"
    assert not page.settings_button.winfo_manager() and page.audio_settings_button.winfo_manager()


# ---------------------------------------------------------------- étape 1 : boutons
def test_install_button_explains_and_opens_the_download_page(app, page, monkeypatch):
    soundcard(app, monkeypatch, cable=False)
    opened: list[tuple[str, str]] = []
    import webbrowser

    monkeypatch.setattr(webbrowser, "open",
                        lambda url, *a, **k: opened.append((url, threading.current_thread().name))
                        or True)
    page.install_button.invoke()
    dlg = page._install_dialog
    assert dlg is not None and wait_for(app, lambda: dlg.winfo_viewable(), 3)
    assert dlg.title() == "Installer le faux micro"
    texts = " ".join(text_of(w) for row in dlg.body.winfo_children()
                     for w in ([row] if row.winfo_class() == "TLabel" else row.winfo_children()))
    for word in ("VB-Cable", "gratuit", "Extraire tout", "administrateur", "Redémarre le PC",
                 "CABLE Output", "GeForce Now", "Paramètres du son → Entrée", "Ctrl+G",
                 "Voix et vidéo",
                 # après le redémarrage, le PC peut paraître muet : prévenu avant
                 "Si ton PC n'a plus de son, c'est normal", "où remettre ton casque"):
        assert word in texts, word
    page.install_button.invoke()  # un deuxième clic ne rouvre pas une deuxième fenêtre
    assert page._install_dialog is dlg
    assert len([w for w in app.winfo_children() if isinstance(w, widgets.Dialog)]) == 1

    dlg.open_button.invoke()
    assert wait_for(app, lambda: bool(opened) and bool(toasts(app, "info")), 5)
    assert opened[0][0] == home.VBCABLE_URL
    assert opened[0][1].startswith("wt-ui-travail")  # le navigateur est lancé hors du fil principal
    assert "navigateur" in toasts(app, "info")[0]
    dlg.cancel()
    assert dlg.closed
    page.install_button.invoke()  # refermée : elle se rouvre
    assert page._install_dialog is not dlg
    page._install_dialog.cancel()


@pytest.mark.parametrize("failure", ["refuse", "plante"])
def test_browser_that_does_not_open_gives_the_address(app, page, monkeypatch, failure):
    import webbrowser

    def fake_open(url, *a, **k):
        if failure == "plante":
            raise OSError("pas de navigateur")
        return False

    monkeypatch.setattr(webbrowser, "open", fake_open)
    page.open_vbcable_page()
    assert wait_for(app, lambda: bool(toasts(app, "warn")), 5)
    message = toasts(app, "warn")[0]
    assert "navigateur" in message and ("copiée" in message or "vb-audio.com/Cable" in message)
    try:
        assert app.clipboard_get() == home.VBCABLE_URL
    except tk.TclError:
        pass  # pas de presse-papiers sur cet écran : le message donne alors l'adresse
    assert any("vb-audio.com/Cable" in text for _, text in app.activity)
    assert app.errors == []


def test_retry_finds_the_fake_mic_after_install(app, page, monkeypatch):
    soundcard(app, monkeypatch, cable=False)
    # toujours rien : on le dit, sans le « Le son est relancé. » du socle qui dirait le contraire
    page.retry_button.invoke()
    assert wait_for(app, lambda: any("toujours introuvable" in t for t in toasts(app, "warn")), 10)
    assert page.steps["mic"].mode == "missing"
    assert home.RESTARTED_TEXT not in toasts(app)
    app.toasts.clear()
    # VB-Cable vient d'être installé
    monkeypatch.setattr(audio_mod, "sd", fake_sd())
    page.retry_button.invoke()
    assert wait_for(app, lambda: page.steps["mic"].kind == "ok", 10)
    assert not any("introuvable" in t for t in toasts(app))
    assert not page.mic_buttons.winfo_manager()
    assert "étape 2" in text_of(page.subtitle_label)  # il ne reste que les sons


def test_retry_runs_only_one_restart_at_a_time(app, page, monkeypatch):
    """Clics rapides sur « Réessayer » : une seule relance (sinon des sons restent ouverts)."""
    soundcard(app, monkeypatch, cable=False)
    settle(app)
    monkeypatch.setattr(audio_mod, "sd", fake_sd())  # le faux micro vient d'être installé
    real = app.engine.restart_audio
    calls: list[str] = []

    def slow_restart():
        calls.append(threading.current_thread().name)
        time.sleep(0.3)
        real()

    monkeypatch.setattr(app.engine, "restart_audio", slow_restart)
    FakeStream.made.clear()
    for _ in range(3):
        page.retry_button.invoke()
        pump(app, 0.02)
    assert str(page.retry_button.cget("state")) == "disabled"  # grisé pendant la relance
    page.retry_audio()  # même appelé par le code : ignoré
    assert wait_for(app, lambda: page.steps["mic"].kind == "ok" and not page._retry_asked, 10)
    settle(app)
    assert len(calls) == 1
    assert not any("introuvable" in t for t in toasts(app))  # pas de fausse alerte
    audio = app.engine.audio
    held = {id(getattr(o, "stream", None)) for o in (audio.cable, audio.mic, audio.monitor)
            if o is not None}
    lost = [s.kind for s in FakeStream.made if not s.closed and id(s) not in held]
    assert lost == []  # aucun flux ouvert que le moteur ne tient plus
    # la relance suivante est de nouveau possible
    app.engine.post("audio_problem", ["cable"])
    assert wait_for(app, lambda: page.steps["mic"].mode == "stopped", 5)
    assert str(page.retry_button.cget("state")) == "normal"
    page.retry_button.invoke()
    assert wait_for(app, lambda: page.steps["mic"].kind == "ok" and not page._retry_asked, 10)
    assert len(calls) == 2


def test_retry_that_never_answers_gives_the_button_back(app, page, monkeypatch):
    soundcard(app, monkeypatch, cable=False)
    monkeypatch.setattr(home, "RETRY_TIMEOUT_MS", 300)
    monkeypatch.setattr(app, "restart_audio", lambda: None)  # la relance ne répond jamais
    page.retry_button.invoke()
    pump(app, 0.05)
    assert page._retry_asked and str(page.retry_button.cget("state")) == "disabled"
    assert wait_for(app, lambda: not page._retry_asked, 3)
    assert str(page.retry_button.cget("state")) == "normal"

    def boom():
        raise RuntimeError("relance impossible")

    monkeypatch.setattr(app, "restart_audio", boom)
    page.retry_button.invoke()
    assert not page._retry_asked and str(page.retry_button.cget("state")) == "normal"
    assert toasts(app, "error") == [app_mod.GENERIC_ERROR]


def test_stopped_device_offers_to_restart(app, page, monkeypatch):
    soundcard(app, monkeypatch)
    add_sound(app)
    app.engine.post("audio_problem", ["cable"])
    assert wait_for(app, lambda: page.steps["mic"].mode == "stopped", 5)
    assert text_of(page.retry_button).endswith("Relancer le son") and shown(page.retry_button)
    assert "relance le son" in text_of(page.subtitle_label)
    app.toasts.clear()
    page.retry_button.invoke()
    assert wait_for(app, lambda: page.steps["mic"].kind == "ok", 10)
    assert app.audio_problem == []


def test_sound_cut_by_windows_comes_back_without_a_click(app, page, monkeypatch):
    """Windows coupe le son (service du son relancé au réveil, appareil retiré) : l'appli le voit,
    le relance toute seule et le dit en deux messages courts. Aucun message qui reste à l'écran
    avec un bouton à cliquer (le joueur est en jeu)."""
    soundcard(app, monkeypatch)
    add_sound(app)
    settle(app)
    monkeypatch.setattr(engine_mod, "AUTO_RESTART_DELAYS", (0.3, 0.3))
    app.engine.restart_settle = 0.0  # les faux flux ne tournent jamais
    old = app.engine.audio.cable
    assert old is not None and app.audio_problem == []
    app.toasts.clear()
    for part in (old, app.engine.audio.mic):
        part.stream.active = False  # le flux PortAudio tombe
    assert wait_for(app, lambda: app_mod.AUTO_RESTART_TEXT in toasts(app), 10)
    assert app.status()[1] == app_mod.AUTO_RESTART_TITLE
    assert wait_for(app, lambda: page.steps["mic"].text == home.RECOVERING_TEXT
                    or app_mod.AUDIO_BACK_TEXT in toasts(app), 10)
    assert wait_for(app, lambda: app_mod.AUDIO_BACK_TEXT in toasts(app), 10)
    audio = app.engine.audio
    assert audio.cable is not None and audio.cable is not old and audio.cable.alive
    assert audio.mic is not None and app.audio_problem == []
    pump(app, 0.3)
    assert toasts(app) == [app_mod.AUDIO_BACK_TEXT]  # dit une fois ; « je le relance » s'en va
    assert app_mod.AUDIO_STOPPED_TEXT not in toasts(app)
    assert toast_button(app, "Relancer le son") is None
    assert not app._restart_button.winfo_manager()
    assert app.status()[0] == "ok"
    assert page.steps["mic"].kind == "ok"
    assert any(engine_mod.AUTO_BACK in line for _, line in app.activity)  # et dans le journal


def test_links_go_to_the_right_pages(app, page):
    page.sounds_link.invoke()
    assert app.current_page == "sounds"
    app.show_page("home")
    page.audio_settings_button.invoke()
    assert app.current_page == "settings"
    app.show_page("home")
    pump(app, 0.1)


# ---------------------------------------------------------------- étape 2 : sons
def test_record_button_opens_the_recorder_for_the_current_nation(app, page, monkeypatch):
    calls: list[dict] = []
    monkeypatch.setattr(app, "open_recorder", lambda **kw: calls.append(kw))
    page.record_button.invoke()
    assert calls == [{"nation": "common", "event": "reload"}]  # nation pas encore connue
    app.set_nation("uk")
    page.record_button.invoke()
    assert calls[-1] == {"nation": "uk", "event": "reload"}

    def boom(**kw):
        raise RuntimeError("micro en feu")

    monkeypatch.setattr(app, "open_recorder", boom)
    page.record_button.invoke()
    assert toasts(app, "error") == [app_mod.GENERIC_ERROR]
    assert app.errors == []  # l'erreur est attrapée par la page, avec un message


def test_add_default_pack_writes_sounds_and_refreshes(app, page, monkeypatch):
    pytest.importorskip("scipy")
    soundcard(app, monkeypatch)
    settle(app)
    assert page.steps["sounds"].kind == "error"
    assert str(page.pack_button.cget("style")) == "Accent.TButton"  # c'est le prochain clic
    events: list[str] = []
    monkeypatch.setattr(app.pages["sounds"], "on_event",
                        lambda kind, payload: events.append(kind))
    page.pack_button.invoke()
    assert page._pack_busy and str(page.pack_button.cget("state")) == "disabled"
    assert text_of(page.sounds_text) == home.PACK_BUSY_TEXT
    page.pack_button.invoke()  # bouton grisé : pas de deuxième fabrication
    assert len([t for t in app._bg_threads]) <= 2
    assert wait_for(app, lambda: not page._pack_busy, 60)
    # nation pas encore connue : rangés pour toutes les nations (ils jouent tout de suite)
    root = app.cfg.sounds_path / "common"
    reload_files = sorted(p.name for p in (root / "reload").glob("*.wav"))
    assert len(reload_files) == 9 and "Rechargement mécanique 1.wav" in reload_files
    assert len(list((root / "ready").glob("*.wav"))) == 3
    assert "library" in events  # refresh_library a prévenu les autres pages
    assert page.steps["sounds"].kind == "ok"
    assert text_of(page.sounds_text).startswith("9 sons pour toutes les nations.")
    assert str(page.pack_button.cget("state")) == "normal"
    assert app.cfg["default_pack_done"] is True
    message = toasts(app, "ok")[0]
    assert message.startswith("12 bruitages ajoutés pour toutes les nations")
    # « Canon prêt » est coupé par défaut : on le dit, avec un bouton vers le bon onglet
    assert app.cfg["ready_enabled"] is False
    assert "« Canon prêt » est coupé" in message and "Déclenchement" in message
    assert any("12 bruitages ajoutés" in text for _, text in app.activity)
    assert text_of(page.subtitle_label).startswith("Tout est prêt.")
    assert app.status()[0] == "ok"

    # deuxième clic : rien n'est écrasé, on le dit
    app.toasts.clear()
    page.pack_button.invoke()
    assert wait_for(app, lambda: not page._pack_busy and bool(toasts(app, "info")), 60)
    assert "déjà là" in toasts(app, "info")[0]
    assert len(list((root / "reload").glob("*.wav"))) == 9

    # nation connue : sans voix, les bruitages restent pour toutes les nations (pas de doublon)
    app.toasts.clear()
    app.set_nation("japan")
    assert "toutes les nations" in page._pack_tip()
    page.pack_button.invoke()
    assert wait_for(app, lambda: not page._pack_busy and bool(toasts(app, "info")), 60)
    assert "déjà là, pour toutes les nations" in toasts(app, "info")[0]
    assert not list((app.cfg.sounds_path / "japan").rglob("*.wav"))
    assert text_of(page.sounds_text).startswith("Japon : aucun son. L'appli joue tes 9 sons")
    app.set_nation("germany")  # une autre nation les a aussi, tout de suite
    pump(app, 0.2)
    assert page.steps["sounds"].kind == "ok"


def test_pack_message_when_canon_pret_is_on(app, page, monkeypatch):
    settle(app)
    monkeypatch.setattr(page, "_fx_ok", lambda: True)
    written: list[Path] = []

    def fake_pack(dest, *a, **k):
        written.append(Path(dest))
        return [Path(dest) / "x.wav"]

    monkeypatch.setattr(fx, "write_default_pack", fake_pack)
    app.cfg["ready_enabled"] = True
    app.set_nation("usa")
    page.refresh(force=True)
    page.pack_button.invoke()
    assert wait_for(app, lambda: not page._pack_busy and bool(toasts(app, "ok")), 10)
    root = app.cfg.sounds_path / "common"
    assert written == [root / "reload", root / "ready"]  # même avec une nation connue
    message = toasts(app, "ok")[0]
    assert message == ("2 bruitages ajoutés pour toutes les nations (1 pour le rechargement, "
                       "1 pour « Canon prêt »).")


def test_pack_errors_are_told_in_french(app, page, monkeypatch):
    settle(app)
    monkeypatch.setattr(page, "_fx_ok", lambda: True)

    def refuse(dest, *a, **k):
        raise fx.FxError("Je n'arrive pas à écrire dans ce dossier.")

    monkeypatch.setattr(fx, "write_default_pack", refuse)
    page.refresh(force=True)
    page.pack_button.invoke()
    assert wait_for(app, lambda: not page._pack_busy and bool(toasts(app, "error")), 10)
    assert toasts(app, "error")[0] == ("Les bruitages n'ont pas pu être fabriqués. "
                                      "Je n'arrive pas à écrire dans ce dossier.")
    assert str(page.pack_button.cget("state")) == "normal"  # on peut réessayer
    assert "aucun son" in text_of(page.sounds_text)
    app.toasts.clear()

    def crash(dest, *a, **k):
        raise ZeroDivisionError("oups")

    monkeypatch.setattr(fx, "write_default_pack", crash)
    page.pack_button.invoke()
    assert wait_for(app, lambda: not page._pack_busy and bool(toasts(app, "error")), 10)
    assert toasts(app, "error")[0].endswith(app_mod.GENERIC_ERROR)
    assert "oups" not in toasts(app, "error")[0]  # pas de charabia à l'écran
    assert app.cfg["default_pack_done"] is False
    assert app.errors == []


def test_pack_button_is_greyed_when_effects_are_missing(app, page, monkeypatch):
    soundcard(app, monkeypatch)
    settle(app)
    calls: list[Path] = []
    monkeypatch.setattr(fx, "write_default_pack", lambda dest, *a, **k: calls.append(dest) or [])
    monkeypatch.setattr(app, "fx_ok", False)
    app._emit("fx", False)
    pump(app, 0.1)
    assert str(page.pack_button.cget("state")) == "disabled"
    assert page._pack_tip() == "Les bruitages ne peuvent pas être fabriqués sur ce PC."
    assert str(page.record_button.cget("style")) == "Accent.TButton"  # l'autre façon d'avoir un son
    page.pack_button.invoke()
    page.add_default_pack()  # même appelé par le code : un message, pas de fabrication
    pump(app, 0.2)
    assert calls == [] and not page._pack_busy
    assert any("ne peuvent pas" in t for t in toasts(app, "warn"))


# ---------------------------------------------------------------- étape 3 : nation
def test_clicking_a_flag_chooses_the_nation(app, page, monkeypatch):
    soundcard(app, monkeypatch)
    add_sound(app, "france", name="Chargez")
    assert page.steps["sounds"].mode == "unknown"  # un son, mais rangé par nation
    assert "étape 3 : choisis ton drapeau" in text_of(page.subtitle_label)
    assert page.steps["nation"].kind == "warn"

    page.picker.tiles["france"].event_generate("<Button-1>", x=5, y=5)
    pump(app, 0.2)
    assert app.cfg["nation_mode"] == "manual" and app.cfg["manual_nation"] == "france"
    assert app.engine.nation == "france"
    assert page.picker_line.get() == page.picker_grid.get() == "france"
    assert "Choisie par toi : France" in text_of(page.nation_text)
    assert text_of(page.sounds_text) == "France : 1 son. Il part à chaque tir."
    assert text_of(page.subtitle_label).startswith("Tout est prêt.")

    page.picker.tiles["japan"].event_generate("<Button-1>", x=5, y=5)
    pump(app, 0.2)
    assert app.engine.nation == "japan" and page.steps["sounds"].mode == "nation"
    assert text_of(page.sounds_text).startswith("Japon : aucun son")
    assert page.sounds_card._status == "warn"

    page.picker.tiles["auto"].event_generate("<Button-1>", x=5, y=5)
    pump(app, 0.2)
    assert app.cfg["nation_mode"] == "auto" and app.engine.nation is None
    assert text_of(page.nation_text).startswith("Auto :")

    # le jeu donne la nation tout seul (fil du moteur) : la page suit. Le jeu est « devant »
    # (sous Windows, c'est la fenêtre de l'essai qui l'est : le moteur dirait « pas en bataille »)
    from wt_soundboard import gamestate

    monkeypatch.setattr(gamestate, "front_title", lambda: "War Thunder")
    monkeypatch.setattr(app.engine.api, "poll", lambda: {
        "reachable": True, "in_vehicle": True, "type": "germ_tiger", "nation": "germany"})
    assert wait_for(app, lambda: "Trouvée toute seule : Allemagne" in text_of(page.nation_text), 8)
    assert page.picker.get() == "auto"  # le choix reste « Auto »
    assert text_of(page.battle_dot._label) == "En bataille : oui"

    # nation suivante par le raccourci (fil des raccourcis) : le drapeau suit
    monkeypatch.setattr(app.engine.api, "poll", lambda: {
        "reachable": False, "in_vehicle": False, "type": None, "nation": None})
    threading.Thread(target=app.engine.cycle_nation, name="wt-raccourcis-essai").start()
    assert wait_for(app, lambda: page.picker.get() == "ussr", 5)
    assert "Choisie par toi : URSS" in text_of(page.nation_text)


# ---------------------------------------------------------------- étape 4 : en jeu
def test_test_button_plays_then_cuts_a_sound(app, page, monkeypatch):
    soundcard(app, monkeypatch)
    add_sound(app, "common", name="Rechargez", seconds=4.0)  # assez long pour le couper
    callers: list[str] = []
    real_trigger = app.engine.trigger

    def spy(*a, **k):
        callers.append(threading.current_thread().name)
        return real_trigger(*a, **k)

    monkeypatch.setattr(app.engine, "trigger", spy)
    assert text_of(page.last_label) == "Aucun son joué depuis le lancement."
    page.test_button.invoke()
    assert wait_for(app, lambda: bool(toasts(app, "ok")), 10)
    assert callers and callers[0].startswith("wt-ui-travail")  # lecture hors du fil principal
    assert toasts(app, "ok")[0].startswith("Son joué : « Rechargez ».")
    assert "faux micro" in toasts(app, "ok")[0] and "casque" in toasts(app, "ok")[0]
    assert home.SQUAD_TEST in toasts(app, "ok")[0]  # War Thunder : seule l'escouade l'entend
    assert "« Rechargez »" in text_of(page.last_label)
    assert text_of(page.last_label).endswith("1 son joué depuis le lancement.")
    assert app.engine.stats["total"] == 1

    # pendant que le son joue, le même bouton sert à le couper
    assert app.engine.audio.busy
    assert wait_for(app, lambda: text_of(page.test_button).endswith("Couper le son"), 3)
    page.test_button.invoke()
    assert not app.engine.audio.busy and callers == callers[:1]
    assert wait_for(app, lambda: text_of(page.test_button).endswith("Tester un son"), 3)
    assert app.engine.stats["total"] == 1


def test_test_button_without_sound_or_output(app, page, monkeypatch):
    # aucun son encore : un bip, et on le dit
    soundcard(app, monkeypatch)
    page.test_button.invoke()
    assert wait_for(app, lambda: bool(toasts(app, "ok")), 10)
    assert "Bip de test joué (tu n'as pas encore de son)" in toasts(app, "ok")[0]
    assert "le bip de test" in text_of(page.last_label)
    app.stop_sounds()
    app.toasts.clear()

    # des sons, mais aucun pour la nation choisie : un bip aussi, avec la bonne raison
    add_sound(app, "france", name="Chargez")
    app.set_nation("japan")
    pump(app, 0.2)
    page.test_button.invoke()
    assert wait_for(app, lambda: bool(toasts(app, "ok")), 10)
    assert "aucun son n'est prêt pour ta nation" in toasts(app, "ok")[0]
    app.stop_sounds()
    app.toasts.clear()

    # casque seul : le joueur entend, pas ses coéquipiers
    soundcard(app, monkeypatch, cable=False)
    page.test_button.invoke()
    assert wait_for(app, lambda: bool(toasts(app, "warn")), 10)
    assert "coéquipiers" in toasts(app, "warn")[0] and "étape 1" in toasts(app, "warn")[0]
    app.stop_sounds()
    app.toasts.clear()

    # pas de casque (« M'entendre dans le casque » allumé) : le son part, et on dit la vraie
    # raison (avant : « « M'entendre dans le casque » est décoché », alors qu'il est allumé)
    assert app.cfg["monitor_enabled"] is True
    soundcard(app, monkeypatch, headset=False)
    page.test_button.invoke()
    assert wait_for(app, lambda: bool(toasts(app, "ok")), 10)
    assert "Tu ne l'entends pas toi-même : ton casque n'est pas trouvé" in toasts(app, "ok")[0]
    assert "décoché" not in toasts(app, "ok")[0]
    app.stop_sounds()
    app.toasts.clear()

    # « M'entendre dans le casque » éteint pour de vrai : c'est ce qu'on dit
    app.cfg["monitor_enabled"] = False
    soundcard(app, monkeypatch)
    page.test_button.invoke()
    assert wait_for(app, lambda: bool(toasts(app, "ok")), 10)
    assert ("Tu ne l'entends pas toi-même : « M'entendre dans le casque » est éteint dans "
            "Réglages") in toasts(app, "ok")[0]
    app.cfg["monitor_enabled"] = True
    app.stop_sounds()
    app.toasts.clear()

    # ni faux micro ni casque
    soundcard(app, monkeypatch, cable=False, headset=False)
    page.test_button.invoke()
    assert wait_for(app, lambda: bool(toasts(app, "error")), 10)
    assert toasts(app, "error")[0].startswith("Le son n'est pas parti.")
    assert "étape 1" in toasts(app, "error")[0]
    app.toasts.clear()

    # pas de carte son du tout
    soundcard(app, monkeypatch, broken=True)
    page.test_button.invoke()
    assert wait_for(app, lambda: bool(toasts(app, "error")), 10)
    assert "carte son introuvable" in toasts(app, "error")[0]
    assert str(page.test_button.cget("state")) == "normal"
    app.toasts.clear()

    # le moteur plante : message court, pas de trace à l'écran
    def boom(*a, **k):
        raise RuntimeError("moteur cassé")

    monkeypatch.setattr(app.engine, "trigger", boom)
    page.test_button.invoke()
    assert wait_for(app, lambda: bool(toasts(app, "error")), 10)
    assert toasts(app, "error") == [app_mod.GENERIC_ERROR]
    assert str(page.test_button.cget("state")) == "normal" and not page._test_busy
    assert app.errors == []


def test_battle_pause_and_counter_follow_the_engine(app, page, monkeypatch):
    soundcard(app, monkeypatch)
    path = add_sound(app, "common", name="Rechargez")
    engine = app.engine
    monkeypatch.setattr(engine, "_update_battle", lambda gate: None)  # l'essai tient l'état
    time.sleep(0.5)  # le fil du moteur finit un éventuel calcul commencé avant (vrai sous Windows)
    engine.in_battle, engine.battle_reason = False, "souris visible (hangar / menu)"
    assert wait_for(app, lambda: text_of(page.battle_dot._label) == "En bataille : non (hangar ou menu)", 3)
    assert text_of(page.battle_detail) == "Les sons attendent la bataille."
    assert page.battle_dot.kind == "off" and page.play_card._status == "info"

    engine.in_battle, engine.battle_reason = True, "souris cachée (en bataille)"
    assert wait_for(app, lambda: text_of(page.battle_dot._label) == "En bataille : oui", 3)
    assert page.battle_dot.kind == "ok" and page.play_card._status == "ok"
    assert text_of(page.battle_detail) == ""

    # un son part en jeu (fil du moteur) : dernier son et compteur suivent
    engine.stats["total"] = 3
    engine.last_played = LastPlayed(path, None, "reload", time.time())
    engine.post("played", {"event": "reload", "file": path.name, "source": "tir", "nation": None,
                           "path": path, "duration": 0.4})
    assert wait_for(app, lambda: "3 sons joués" in text_of(page.last_label), 3)
    assert "Dernier son : « Rechargez »" in text_of(page.last_label)

    # pause par le raccourci (fil des raccourcis)
    threading.Thread(target=engine.toggle, name="wt-raccourcis-essai").start()
    assert wait_for(app, lambda: page.play_card._status == "pause", 3)
    assert text_of(page.subtitle_label).startswith("En pause")
    assert text_of(page.play_card.subtitle_label).startswith("En pause")
    app.toggle_pause()
    assert wait_for(app, lambda: page.play_card._status == "ok", 3)
    assert "quand tu tires" in text_of(page.play_card.subtitle_label)

    # « Jouer seulement en bataille » décoché
    app.cfg["battle_detect"] = "off"
    assert wait_for(app, lambda: text_of(page.battle_dot._label) == "En bataille : pas vérifié", 3)
    assert "dès que le jeu est devant" in text_of(page.battle_detail)
    assert "partout" not in text_of(page.battle_detail)
    # le jeu dit « en avion » : pas de son, même case décochée
    engine.in_battle, engine.battle_reason = False, engine_mod.IN_PLANE
    assert wait_for(app, lambda: text_of(page.battle_dot._label) == (
        "En bataille : non (tu es en avion ou en hélicoptère)"), 3)


def test_test_button_says_why_the_headset_is_silent():
    """« Tester » : la raison pour laquelle le joueur ne s'entend pas, selon le cas."""
    cfg = {"monitor_enabled": True}
    audio = types.SimpleNamespace(part_problems=[])
    assert home.monitor_reason(audio, cfg).startswith("ton casque n'est pas trouvé")
    assert home.monitor_reason(audio, {"monitor_enabled": False}).startswith(
        "« M'entendre dans le casque » est éteint")
    audio.part_problems = [audio_mod.MONITOR_MISSING_TEXT]  # le casque n'a pas pu s'ouvrir
    assert home.monitor_reason(audio, cfg).startswith("ton casque ne s'ouvre pas")
    audio.part_problems = []
    audio.default_is_cable = True  # Windows envoie le son du PC dans le faux micro
    assert "Windows envoie le son de ton PC dans le faux micro" in home.monitor_reason(audio, cfg)
    assert home.monitor_reason(audio, cfg).endswith("Puis clique sur « Relancer le son ».")


def test_test_failure_has_a_button_to_the_log(app, page, monkeypatch):
    """« La raison est dans le journal d'activité » : un bouton l'ouvre (il était sous le bas
    de la fenêtre sur un portable, et rien n'y menait)."""
    soundcard(app, monkeypatch)
    app.log("Aucun son pour Inconnue / Rechargement")
    monkeypatch.setattr(app.engine, "trigger", lambda *a, **k: False)
    assert not page._log_open
    page.test_button.invoke()
    assert wait_for(app, lambda: bool(toasts(app, "error")), 10)
    assert "journal d'activité" in toasts(app, "error")[0]
    button = toast_button(app, home.LOG_BUTTON)
    assert button is not None
    app.show_page("help")  # le joueur est allé voir ailleurs entre-temps
    button.invoke()
    assert wait_for(app, lambda: app.current_page == "home" and page._log_open, 3)
    assert shown(page.log_card) and "Aucun son pour Inconnue" in page.log_view.get("1.0", "end")
    pump(app, 0.3)
    bottom = page.scroller.canvas.winfo_rooty() + page.scroller.canvas.winfo_height()
    assert page.log_card.winfo_rooty() < bottom  # le journal est dans la partie visible
    assert toast_button(app, home.LOG_BUTTON) is None  # le message s'est fermé

    # une action de la page qui plante : même bouton
    monkeypatch.setattr(app, "open_recorder", lambda **kw: 1 / 0)
    page.toggle_log()
    page.record_button.invoke()
    assert toasts(app, "error")[-1] == app_mod.GENERIC_ERROR
    toast_button(app, home.LOG_BUTTON).invoke()
    assert page._log_open


def test_windows_output_on_the_fake_mic_on_the_page(app, page, monkeypatch):
    soundcard(app, monkeypatch)
    add_sound(app, "common")
    assert page.steps["mic"].kind == "ok"
    monkeypatch.setattr(app.engine.audio, "default_is_cable", True, raising=False)
    page.refresh(force=True)
    pump(app, 0.1)
    assert page.steps["mic"].mode == "default_cable"
    assert "étape 1 : choisis ton casque dans Windows" in text_of(page.subtitle_label)
    assert shown(page.windows_sound_button)
    assert str(page.windows_sound_button.cget("style")) == "Accent.TButton"
    # puis « Relancer le son » (la sortie de Windows est lue au lancement du son)
    assert shown(page.retry_button) and str(page.retry_button.cget("style")) == "TButton"
    assert shown(page.cable_link)
    import os

    opened: list[str] = []
    if hasattr(os, "startfile"):
        monkeypatch.setattr(os, "startfile", lambda target: opened.append(target))
    page.windows_sound_button.invoke()
    if hasattr(os, "startfile"):
        assert wait_for(app, lambda: opened == ["ms-settings:sound"], 5)
    else:  # pas Windows : le geste à faire à la main
        assert wait_for(app, lambda: bool(toasts(app, "warn")), 5)
        assert "→ Sortie" in toasts(app, "warn")[0]


def test_last_refused_shot_is_shown_on_the_play_card(app, page, monkeypatch):
    """Il revient dans l'appli pour comprendre : « En bataille » dit l'état du moment (toujours
    « non » quand il regarde), cette ligne dit ce qui s'est passé à son dernier tir."""
    soundcard(app, monkeypatch)
    add_sound(app, "common")
    engine = app.engine
    assert not page.refusal_label.winfo_manager()  # (moteur sans last_refusal : rien)
    monkeypatch.setattr(engine, "last_refusal",
                        (time.time() - 5, "le jeu n'était pas au premier plan"), raising=False)
    page.refresh(force=True)
    pump(app, 0.1)
    assert shown(page.refusal_label)
    assert text_of(page.refusal_label).startswith("Dernier tir entendu à ")
    assert text_of(page.refusal_label).endswith("pas de son, le jeu n'était pas au premier plan.")
    # un son part ensuite (« Tester » ou en jeu) : la ligne s'en va
    page.test_button.invoke()
    assert wait_for(app, lambda: not page.refusal_label.winfo_manager(), 10)
    app.stop_sounds()


def test_geforce_now_seen_asks_for_the_flag(app, page, monkeypatch):
    """Le moteur a vu GeForce Now devant et le jeu ne répond jamais (engine.gfn_without_api) :
    l'étape 3 demande de cliquer sur le drapeau, même avec des sons « Toutes les nations »."""
    soundcard(app, monkeypatch)
    add_sound(app, "common")
    engine = app.engine
    assert engine.nation is None and page.steps["nation"].mode == "unknown"
    monkeypatch.setattr(engine, "gfn_seen", True)
    monkeypatch.setattr(engine, "api_ever_answered", False)
    monkeypatch.setattr(engine, "_api_since", time.monotonic() - engine_mod.GFN_SILENT - 1)
    assert engine.gfn_without_api is True
    page.refresh()
    pump(app, 0.1)
    assert (page.steps["nation"].kind, page.steps["nation"].mode) == ("warn", "cloud")
    assert text_of(page.nation_text).startswith("Tu joues avec GeForce Now")
    assert "étape 3 : choisis ton drapeau" in text_of(page.subtitle_label)


def test_voices_arriving_say_wait_not_add_sounds(app, page, monkeypatch):
    """Premier lancement : les voix toutes prêtes arrivent toutes seules. Pendant ce temps, pas
    de « Tu n'as encore aucun son… ajoute des sons » en rouge, ni de bouton en couleur dans la
    carte 2 ; le bandeau ne dit pas non plus « Ajoute des sons »."""
    soundcard(app, monkeypatch)
    app.cfg["github_repo"] = "copain/sons"
    monkeypatch.setattr(app, "syncing", True, raising=False)
    page.refresh(force=True, recount=True)
    pump(app, 0.1)
    step = page.steps["sounds"]
    assert (step.kind, step.mode, step.todo) == ("info", "syncing", "")
    assert page.sounds_card._status == "info"
    assert text_of(page.sounds_text).startswith(home.SYNCING_TEXT)
    assert text_of(page.subtitle_label) == home.SYNCING_HEADLINE
    assert "ajoute des sons" not in text_of(page.subtitle_label)
    # le bouton « Récupérer les voix… » reste visible, grisé ; rien n'est en couleur
    assert shown(page.voices_button) and str(page.voices_button.cget("state")) == "disabled"
    for button in (page.pack_button, page.record_button, page.test_button):
        assert str(button.cget("style")) == "TButton", text_of(button)
    assert app.status()[:2] == ("info", app_mod.SYNCING_TITLE)
    assert "attends quelques secondes" in app.status()[2]
    # fini sans rien récupérer : la carte redit ce qu'il faut faire
    monkeypatch.setattr(app, "syncing", False, raising=False)
    page.refresh(force=True, recount=True)
    pump(app, 0.1)
    assert page.steps["sounds"].mode == "none" and "aucun son" in text_of(page.sounds_text)
    assert app.status()[:2] == ("warn", "Aucun son pour l'instant")


def test_screen_mode_without_image_is_not_ready(app, page, monkeypatch):
    """« Quand l'image de rechargement apparaît » sans modèle d'image : plus aucun son ne part.
    Le bandeau ne dit plus « Prêt » et la carte « En jeu » le dit en orange."""
    soundcard(app, monkeypatch)
    add_sound(app, "france", name="Chargez")
    app.set_nation("france")
    pump(app, 0.2)
    assert app.status()[:2] == ("ok", "Prêt")
    app.cfg["templates"] = []
    app.cfg["reload_mode"] = "screen"
    page.refresh(force=True)
    pump(app, 0.1)
    kind, text, detail = app.status()
    assert (kind, text) == ("warn", app_mod.NO_SCREEN_TEMPLATE_TITLE)
    assert "Quand je tire" in detail and "Détection à l'écran" in detail
    assert text_of(page.play_card.subtitle_label).startswith(home.NO_TEMPLATE_TEXT)
    assert page.play_card._status == "warn"
    # un modèle d'image allumé : prêt, et la promesse parle de l'image (pas du tir)
    app.cfg["templates"] = [{"kind": "appear", "enabled": True}]
    page.refresh(force=True)
    pump(app, 0.1)
    kind, text, detail = app.status()
    assert (kind, text) == ("ok", "Prêt") and "image de rechargement" in detail
    assert "tireras" not in detail
    assert page.play_card._status != "warn"
    app.cfg["templates"] = []
    app.cfg["reload_mode"] = "fire_key"


def test_fetch_voices_button_when_there_is_no_sound(app, page, monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(app, "sync_sounds", lambda *a, **k: calls.append("sync"))
    app.cfg["github_repo"] = "copain/sons"
    page.refresh(force=True)
    pump(app, 0.1)
    assert page.steps["sounds"].mode == "none"
    assert shown(page.voices_button) and text_of(page.voices_button).endswith("Récupérer les voix")
    assert not page.sounds_link.winfo_manager()  # (rien à voir dans « Mes sons » : pas de son)
    page.voices_button.invoke()
    assert calls == ["sync"]
    monkeypatch.setattr(app, "syncing", True, raising=False)  # récupération en cours : grisé
    page.refresh(force=True)
    assert str(page.voices_button.cget("state")) == "disabled"
    monkeypatch.setattr(app, "syncing", False, raising=False)
    app.cfg["github_repo"] = ""  # aucune adresse : pas de bouton
    page.refresh(force=True)
    pump(app, 0.1)
    assert not page.voices_button.winfo_manager() and shown(page.sounds_link)
    app.cfg["github_repo"] = "copain/sons"
    add_sound(app, "common")  # des sons : le bouton s'en va
    page.refresh(force=True, recount=True)
    pump(app, 0.1)
    assert not page.voices_button.winfo_manager()


def test_links_open_the_help_on_the_right_card(app, page, monkeypatch):
    soundcard(app, monkeypatch)
    page.trouble_link.invoke()
    assert app.current_page == "help"
    help_page = app.pages["help"]
    pump(app, 0.3)
    card = help_page.sections["problems"]
    top = help_page.scroller.canvas.winfo_rooty()
    bottom = top + help_page.scroller.canvas.winfo_height()
    assert help_page.scroller.can_scroll() and help_page.scroller.position() > 0.3
    assert top - 2 <= card.winfo_rooty() < bottom  # la carte « Ça ne marche pas ? » est en haut
    # le sommaire du haut de l'Aide fait pareil
    help_page.scroller.scroll_to_top()
    help_page.section_links["trust"].invoke()
    pump(app, 0.2)
    card = help_page.sections["trust"]
    assert top - 2 <= card.winfo_rooty() < bottom
    # étape 1 verte : « Où choisir « CABLE Output » ? » ouvre « La première fois »
    app.show_page("home")
    pump(app, 0.1)
    assert shown(page.cable_link)
    help_page.scroller.scroll_to_bottom()
    page.cable_link.invoke()
    pump(app, 0.2)
    assert app.current_page == "help"
    card = help_page.sections["first"]
    assert top - 2 <= card.winfo_rooty() < bottom


def test_help_texts_answer_the_known_problems(app):
    """Textes de l'Aide : le geste exact avec GeForce Now, l'administrateur seulement si le jeu
    l'est, l'antivirus, ce que l'appli fait sur le PC, et pas de conseil sur « En bataille »."""
    from wt_soundboard.ui.pages import help as help_mod

    answers = dict(help_mod.PROBLEMS)
    gfn = answers["Je joue avec GeForce Now."]
    assert "Paramètres du son → Entrée" in gfn and "réglages de son de Windows" not in gfn
    # (la nation peut quand même se lire à l'écran : ne pas dire « jamais »)
    assert "« Détection à l'écran »" in gfn
    # administrateur et antivirus : le même texte que le LISEZ-MOI
    readme = " ".join((Path(__file__).resolve().parents[1] / "README.md").read_text(
        encoding="utf-8").replace("**", "").split())
    # (tir et touche pour parler aussi : un jeu lancé en administrateur les bloque tous,
    # mesuré sous Windows ; sur un portable, F9 règle d'abord le son : il faut Fn)
    admin = answers["Les touches (tir, F8, F9, touche pour parler) ne marchent pas pendant "
                    "que je joue."]
    assert admin.startswith("Sur un ordinateur portable, appuie sur Fn en même temps que F9.")
    assert "sans doute lancé en administrateur" in admin and "ni au jeu ni à Discord" in admin
    assert "Dans ce cas seulement : ferme l'appli" in admin
    assert "autre compte" in admin and "ne le fais pas" in admin
    assert admin.replace("« ", "").replace(" »", "") in readme
    assert ("Les touches (tir, F8, F9, touche pour parler) ne marchent pas pendant que je joue"
            in readme)
    virus = answers["Mon antivirus dit que l'appli est un virus."]
    assert virus.startswith("C'est une fausse alerte fréquente pour les programmes non signés "
                            "comme celui-ci.")
    assert "Historique de protection. Choisis le fichier, puis Actions → Restaurer." in virus
    # avec GeForce Now, l'appli ne voit pas l'avion : la pause (F9) évite les sons de char
    assert "en avion, mets-la en pause (F9)" in gfn
    never = answers["Le son ne part jamais quand je tire."]
    assert "En bataille : non" not in never and "Dernier tir entendu" in never
    assert "lancé en administrateur" in never  # le jeu en administrateur cache aussi les tirs
    # War Thunder : le chat vocal ne marche qu'en escouade (sans escouade, personne n'entend)
    deaf = answers["Mes coéquipiers n'entendent pas les sons."]
    assert deaf.startswith(home.SQUAD_ONLY) and "escouade" in home.SQUAD_ONLY
    assert "Discord" in home.SQUAD_ONLY and "Sans escouade, personne" in home.SQUAD_ONLY
    assert home.SQUAD_ONLY in readme
    # GeForce Now : le micro doit aussi être allumé dans GeForce Now (seul Ctrl+G est sûr)
    assert "vérifie aussi que le micro est allumé" in gfn and "Ctrl+G" in gfn
    assert "Ctrl+M" not in gfn and help_mod.GFN_MIC in readme  # (le même texte)
    # trop de sons : on peut être signalé (et pas seulement agacé)
    many = answers["Il y a trop de sons."]
    assert "un son part à chaque tir" in many and "signalé" in many and "Hell Let Loose" in many
    # (vrai seulement tant que la chance de départ est 100 % : sinon, changer ce texte)
    from wt_soundboard.config import DEFAULTS
    assert DEFAULTS["chance"] == 1.0
    warning = ("Trop de sons peut agacer ton escouade : tu peux être signalé, rendu muet, ou "
               "exclu d'un serveur Hell Let Loose.")
    assert many.endswith(warning) and warning in readme
    assert any("antivirus" in question for question in answers)
    trust = " ".join(help_mod.TRUST)
    for needle in ("n'en garde aucun", "seule touche", "GitHub", "ne touche pas au jeu", "effacer"):
        assert needle in trust, needle
    # un modèle d'image : l'écran est regardé tout le temps, pas seulement « si tu le demandes »
    assert "plusieurs fois par seconde" in trust and "que si tu le demandes" not in trust
    assert "plusieurs fois par seconde" in readme
    # les règles des jeux : rien n'est promis (ni « sans risque », ni « autorisé »)
    risk = " ".join([help_mod.RISK_TEXT, *help_mod.RISK_TIPS])
    assert "ni Gaijin (War Thunder) ni Team17 (Hell Let Loose) ne l'ont approuvée" in risk
    assert "zéro risque" in risk and "mini-fenêtre" in risk
    for promise in ("sans risque", "autoris", "interdit"):
        assert promise not in risk.lower(), promise
    assert help_mod.RISK_TEXT in readme and all(tip.replace("« ", "").replace(" »", "") in readme
                                                for tip in help_mod.RISK_TIPS)
    assert help_mod.OVERLAY_WARNING in readme
    # (ouverte, l'appli réécrit ses réglages en se fermant, et Windows bloque son journal)
    assert "ferme l'appli, puis supprime ce dossier" in trust
    texts: list[str] = []

    def walk(widget) -> None:
        for child in widget.winfo_children():
            try:
                texts.append(str(child.cget("text")).replace("\u00a0", " "))
            except tk.TclError:
                pass
            walk(child)

    walk(app.pages["help"])
    blob = " ".join(texts)
    assert "fenêtré sans bordure »." in blob  # aussi pour « Mesurer sur la carte »
    # jamais « tes coéquipiers l'entendent » sans dire « en escouade »
    assert "coéquipiers l'entendent" not in blob and "Tes coéquipiers entendent" not in blob
    assert home.SQUAD_ONLY in blob and help_mod.RISK_TITLE in blob
    assert help_mod.OVERLAY_WARNING in blob  # Hell Let Loose : la mini-fenêtre
    assert "sauf si le jeu est lancé en administrateur" in blob and "appuie aussi sur Fn" in blob
    # « Tout couper » en jeu : la touche réglée, ou où en donner une
    assert help_mod.stop_text(app.cfg["hotkeys"]) in blob
    assert ("donne une touche à « Couper tous les sons » sur la page Boutons"
            in help_mod.stop_text({"stop": ""}))
    # BOUTONS-1 : rappuyer arrête un bouton ; Pause (donnée au départ) coupe tout
    for hotkeys in ({"stop": ""}, {"stop": "pause"}, {"stop": "f11"}):
        assert help_mod.stop_text(hotkeys).startswith(
            "Pour arrêter un bouton en jeu, rappuie sur sa touche.")
    paused = help_mod.stop_text({"stop": "pause"})
    assert "La touche Pause du clavier (en haut à droite, souvent « Pause Attn »)" in paused
    assert "sur la page Boutons, à côté de « Tout couper »" in paused
    # un portable n'a souvent pas de touche Pause : on lui dit d'en choisir une autre
    assert help_mod.NO_PAUSE_KEY in paused and help_mod.NO_PAUSE_KEY not in help_mod.stop_text(
        {"stop": "f11"})
    assert help_mod.NO_PAUSE_KEY in readme
    assert app.cfg["hotkeys"]["stop"] == "pause"  # donnée par le moteur au premier lancement
    # textes ajoutés en 2.2.0 (éditeur, musique, artillerie, F6, touches tenues, reprise)
    for needle in ("« Autre version » : la même scène avec d'autres bruits autour de ta voix.",
                   "Le volume monte jusqu'à 150 %.",
                   "Si tu la baisses dans Spotify ou dans Windows, elle baisse aussi pour eux",
                   "Canadiens (Juno Beach) et Afrikakorps (cartes d'Afrique)",
                   "ajoute toujours une sous-case", "Entrée ne suffit pas",
                   "Allume d'abord l'écoute dans « Son du jeu »",
                   "« ◀ Avant » et « Après ▶ » changent la place du bouton",
                   help_mod.CHORD_TIP):
        assert needle in blob, needle
    lost = answers["J'ai perdu mes sons après la mise à jour."]
    assert help_mod.TAKE_OLD_BUTTON in lost and "Rien n'est effacé" in lost
    assert help_mod.CHORD_TIP in readme and help_mod.TAKE_OLD_BUTTON in readme
    # (le nom dans Réglages, qui ajoute « (pas la pause) » à côté de la touche)
    assert help_mod.STOP_KEY_NAME == app_mod.HOTKEY_SHORT["stop"]
    assert app_mod.HOTKEY_LABELS["stop"].startswith(help_mod.STOP_KEY_NAME)
    assert "Ce que l'appli fait sur ton PC" in blob
    assert "en avion, mets-la en pause (F9)" in blob
    # la touche de pause dite dans la réponse GeForce Now est celle que le joueur a réglée
    help_page = app.pages["help"]
    app.cfg["hotkeys"] = {**app.cfg["hotkeys"], "toggle": "f6"}
    help_page._refresh_keys()
    texts.clear()
    walk(help_page)
    blob = " ".join(texts)
    assert "en avion, mets-la en pause (F6)" in blob and "(F9)" not in blob
    app.cfg["hotkeys"] = {**app.cfg["hotkeys"], "stop": "f11"}
    help_page._refresh_keys()
    assert "La touche F11 coupe tous les sons d'un coup" in str(
        help_page._stop_text.cget("text")).replace("\u00a0", " ")
    assert "Couper tous les sons" in help_mod.stop_text({"stop": "  "})  # vide = aucune touche
    assert "pause (bouton « Pause » en haut de l'appli)" in help_mod.with_keys(gfn, {"toggle": ""})


def no_slow_symbols(widget) -> list[str]:
    """Textes de widgets qui contiennent un emoji hors du plan de base d'Unicode."""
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


def test_home_and_help_have_no_slow_symbols(app, page, monkeypatch):
    """Un emoji (🎙 🎧 🔄…) fait parcourir à Tk toutes les polices du PC la première fois qu'il
    est mesuré : 0,2 s à chaque lancement, 1,4 s après le démarrage du PC (mesuré sous Windows).
    L'Accueil et l'Aide sont construites au lancement : sans emoji, sauf « 🔄 Relancer le son »,
    gardé tel quel tant que le bandeau et Réglages l'écrivent ainsi (même bouton, même nom)."""
    for state in ({"cable": False}, {}):
        soundcard(app, monkeypatch, **state)
        page.refresh(force=True)
        assert [t for t in no_slow_symbols(page) if t != home.RESTART_TEXT] == []
    assert no_slow_symbols(app.pages["help"]) == []


# ---------------------------------------------------------------- journal d'activité
def test_activity_log_opens_fills_and_copies(app, page):
    app.log("Première ligne d'essai")
    pump(app, 0.1)
    assert text_of(page.log_last).endswith("Première ligne d'essai")
    page.log_toggle.invoke()
    pump(app, 0.2)
    assert shown(page.log_card) and text_of(page.log_toggle) == "Cacher le journal d'activité"
    assert text_of(page.log_last) == ""  # la dernière ligne est dans le journal ouvert
    content = page.log_view.get("1.0", "end")
    assert "L'appli est lancée." in content and "Première ligne d'essai" in content
    assert str(page.log_view.cget("state")) == "disabled"  # on lit, on n'écrit pas dedans

    # une ligne venue d'un autre fil arrive par call_soon
    worker = threading.Thread(target=lambda: app.log("Ligne d'un autre fil"), name="essai-journal")
    worker.start()
    worker.join()
    assert wait_for(app, lambda: "Ligne d'un autre fil" in page.log_view.get("1.0", "end"), 3)

    # page cachée : rien n'est écrit dans le widget, tout est rattrapé au retour
    app.show_page("help")
    app.log("Pendant que je regardais l'aide")
    pump(app, 0.1)
    assert "regardais l'aide" not in page.log_view.get("1.0", "end")
    app.show_page("home")
    pump(app, 0.1)
    assert "regardais l'aide" in page.log_view.get("1.0", "end")

    # le journal affiché garde au plus LOG_LINES lignes
    for i in range(home.LOG_LINES + 40):
        app.log(f"ligne {i}")
    pump(app, 0.2)
    lines = page.log_view.get("1.0", "end-1c").splitlines()
    assert len(lines) == home.LOG_LINES and lines[-1].endswith(f"ligne {home.LOG_LINES + 39}")

    copy = next(w for w in page.log_card.actions.winfo_children())
    assert text_of(copy) == "Copier le journal"
    copy.invoke()
    assert any("Journal copié" in t for t in toasts(app, "ok")) or toasts(app, "error")

    page.log_toggle.invoke()
    pump(app, 0.1)
    assert not page.log_card.winfo_manager()
    assert text_of(page.log_toggle) == "Afficher le journal d'activité"
    assert text_of(page.log_last) != ""


def test_long_last_line_is_cut_cleanly(app, page):
    app.log("mot " * 80)
    pump(app, 0.2)
    text = text_of(page.log_last)
    assert text.endswith("…") and len(text) < 200
    label = page.log_last
    width = int(app.tk.call("font", "measure", theme.font("small"), str(label.cget("text"))))
    assert width <= label.winfo_width()


# ---------------------------------------------------------------- mise en page
def edges(widget) -> tuple[int, int]:
    left = widget.winfo_rootx()
    return left, left + widget.winfo_width()


def assert_nothing_cut(page) -> None:
    """Aucun bouton, texte ou drapeau ne dépasse de sa carte."""
    for card in (page.mic_card, page.sounds_card, page.nation_card, page.play_card):
        left, right = edges(card)
        stack = list(card.winfo_children())
        while stack:
            widget = stack.pop()
            if not widget.winfo_ismapped() or widget.winfo_class() == "Toplevel":
                continue  # (une bulle d'aide est une fenêtre à part : la souris de la machine
                # d'essai Windows peut se trouver sur un lien et l'ouvrir)
            w_left, w_right = edges(widget)
            assert left <= w_left and w_right <= right, (
                f"{widget.winfo_class()} « {widget.cget('text') if 'text' in widget.keys() else ''} » "
                f"dépasse de la carte « {text_of(card.title_label)} »")
            assert widget.winfo_width() >= widget.winfo_reqwidth() - 1 or isinstance(
                widget, (widgets.WrapLabel, widgets.NationPicker)) or widget.winfo_class() in (
                "TFrame", "Frame"), f"{widget.winfo_class()} est écrasé"
            stack.extend(widget.winfo_children())


@pytest.mark.parametrize("size", [(940, 640), (1060, 720), (1500, 900)])
def test_nothing_is_cut_at_any_size(app, page, monkeypatch, size):
    app.geometry(f"{theme.px(size[0])}x{theme.px(size[1])}+0+0")
    for cable in (False, True):
        soundcard(app, monkeypatch, cable=cable)
        pump(app, 0.4)
        assert_nothing_cut(page)
        # les drapeaux : une seule ligne quand elle tient, sinon la grille repliée
        body = page.nation_card.body.winfo_width()
        fits = body >= page.picker_line.winfo_reqwidth()
        assert page.picker is (page.picker_line if fits else page.picker_grid)
        assert shown(page.picker)
        other = page.picker_grid if fits else page.picker_line
        assert not other.winfo_manager()
        if page.picker is page.picker_line:
            assert page.picker.columns == len(NATIONS) + 1  # vraiment sur une ligne
    # les deux cartes du haut ont la même hauteur
    assert abs(page.mic_card.winfo_height() - page.sounds_card.winfo_height()) <= 1
    add_sound(app, "common", name="Un nom de son vraiment très long pour voir si la ligne se replie")
    app.engine.last_played = LastPlayed(
        next(iter(app.engine.library.files(None, "reload"))), None, "reload", time.time())
    app.engine.stats["total"] = 12
    page.refresh(force=True)
    pump(app, 0.3)
    assert_nothing_cut(page)


def log_link_visible(page) -> bool:
    """Le lien « Afficher le journal d'activité » est-il entier dans la partie visible ?"""
    page.update_idletasks()
    canvas = page.scroller.canvas
    bottom = canvas.winfo_rooty() + canvas.winfo_height()
    return page.log_toggle.winfo_rooty() + page.log_toggle.winfo_height() <= bottom


def test_whole_checklist_fits_the_default_window(app, page, monkeypatch):
    """À 1060 × 720 (la taille de départ) un débutant voit les 4 étapes ET le lien du journal
    d'activité sans faire défiler, au premier lancement comme quand tout est prêt : les messages
    d'erreur y renvoient. Une condition qui ne dépend pas des polices (avant : « pas de barre
    de défilement », faux sous Windows de 13 px, et l'essai y était sauté). Sauté seulement si
    l'écran est plus petit que la fenêtre (machine d'essai en 1024 × 768)."""
    if app.winfo_screenwidth() < theme.px(1060) or app.winfo_screenheight() < theme.px(720):
        pytest.skip("écran plus petit que la fenêtre de départ")
    app.geometry(f"{theme.px(1060)}x{theme.px(720)}+0+0")
    soundcard(app, monkeypatch, cable=False)
    pump(app, 0.5)
    page.scroller.scroll_to_top()
    assert page.picker is page.picker_line
    assert log_link_visible(page), "premier lancement"
    soundcard(app, monkeypatch)
    add_sound(app, "france", name="Chargez")
    app.set_nation("france")
    pump(app, 0.4)
    page.scroller.scroll_to_top()
    assert [page.steps[k].kind for k in ("mic", "sounds", "nation")] == ["ok", "ok", "ok"]
    assert log_link_visible(page), "tout est prêt"
    soundcard(app, monkeypatch, mic=False)  # pas de micro sur ce PC (ou débranché)
    pump(app, 0.4)
    page.scroller.scroll_to_top()
    assert page.steps["mic"].mode == "novoice" and shown(page.retry_button)
    assert log_link_visible(page), "micro introuvable"
    # à la taille minimum la page défile, et le lien du journal reste atteignable
    app.geometry(f"{theme.px(940)}x{theme.px(640)}+0+0")
    pump(app, 0.5)
    assert page.picker is page.picker_grid and page.scroller.can_scroll()
    page.scroller.scroll_to_bottom()
    pump(app, 0.2)
    bottom = page.scroller.winfo_rooty() + page.scroller.winfo_height()
    assert page.log_toggle.winfo_rooty() + page.log_toggle.winfo_height() <= bottom
    page.scroller.scroll_to_top()


def test_home_reuses_the_count_of_the_app(app, page, monkeypatch):
    """Le socle compte déjà les sons toutes les 4 s (``app.sound_counts(...)``, gardé jusqu'au
    comptage suivant) : l'Accueil le relit au lieu de reparcourir tous les dossiers de sons dans
    le fil de l'interface."""
    library = app.engine.library
    calls: list = []  # lectures des dossiers : True / False (counts), "both" (counts_both)
    real = library.counts
    monkeypatch.setattr(library, "counts", lambda enabled_only=False: calls.append(enabled_only)
                        or real(enabled_only=enabled_only))
    real_both = getattr(library, "counts_both", None)
    if real_both is not None:  # (le socle peut compter les deux d'un coup)
        monkeypatch.setattr(library, "counts_both", lambda: calls.append("both") or real_both())
    add_sound(app, "france", name="Chargez")
    add_sound(app, "common", name="Rechargez")
    app.set_nation("france")
    pump(app, 0.1)
    calls.clear()
    app._recount()  # le comptage régulier du socle (bandeau)…
    app.sound_counts(), app.sound_counts(enabled_only=True)  # … et ce qu'il garde pour les pages
    by_the_app = sorted(calls, key=str)
    assert by_the_app in ([False, True], ["both"])
    page._recount()
    page._recount()
    # l'Accueil ne relit aucun dossier : il reprend le comptage du socle
    assert sorted(calls, key=str) == by_the_app
    assert page._counts == home.Counts(own=1, common=1, ready=2, total=2)
    # un son ajouté : le socle recompte avant de prévenir, l'Accueil voit le nouveau compte
    add_sound(app, "france", name="On recharge")
    page.refresh(recount=True)
    assert page._counts == home.Counts(own=2, common=1, ready=3, total=3)
    # sans comptage du socle : l'Accueil compte lui-même, comme avant
    calls.clear()
    monkeypatch.setattr(app, "sound_counts", None, raising=False)
    page._recount()
    assert sorted(calls) == [False, True]
    # fenêtre réduite : le tour régulier ne relit pas les dossiers
    calls.clear()
    monkeypatch.setattr(page, "_minimized", lambda: True)
    page._counted_at = 0.0
    page.on_tick()
    assert calls == []


def test_theme_changed_while_the_log_is_folded(app, page):
    """Le journal replié n'est pas à l'écran : il doit quand même prendre le nouveau thème."""
    assert not page.log_card.winfo_manager()
    app.set_theme("light")
    pump(app, 0.3)
    page.log_toggle.invoke()
    pump(app, 0.2)
    assert str(page.log_view.cget("background")) == theme.LIGHT["wave_bg"]
    assert str(page.log_view.cget("foreground")) == theme.LIGHT["fg"]
    page.log_toggle.invoke()
    app.set_theme("dark")
    pump(app, 0.3)
    page.log_toggle.invoke()
    pump(app, 0.2)
    assert str(page.log_view.cget("background")) == theme.DARK["wave_bg"]
    assert str(page.log_view.cget("foreground")) == theme.DARK["fg"]
    # page cachée pendant le changement : pareil
    page.log_toggle.invoke()
    app.show_page("help")
    app.set_theme("light")
    pump(app, 0.3)
    app.show_page("home")
    page.log_toggle.invoke()
    pump(app, 0.2)
    assert str(page.log_view.cget("background")) == theme.LIGHT["wave_bg"]
    app.set_theme("dark")
    pump(app, 0.2)


def test_light_theme_repaints_the_log(app, page):
    page.log_toggle.invoke()
    app.set_theme("light")
    pump(app, 0.3)
    assert str(page.log_view.cget("background")) == theme.colors["wave_bg"] == theme.LIGHT["wave_bg"]
    assert str(page.log_view.cget("foreground")) == theme.LIGHT["fg"]
    app.set_theme("dark")
    pump(app, 0.2)
    assert str(page.log_view.cget("background")) == theme.DARK["wave_bg"]


# ---------------------------------------------------------------- fils et fermeture
def test_hidden_page_does_not_work_for_nothing(app, page, monkeypatch):
    app.show_page("help")
    renders: list[int] = []
    monkeypatch.setattr(page, "_render", lambda: renders.append(1))
    app.refresh_library()
    app.engine.post("played", {"event": "reload", "file": "x.wav", "source": "tir",
                               "nation": None, "path": None, "duration": 0.1})
    app.log("une ligne")
    pump(app, 0.5)
    assert renders == []  # rien n'est redessiné tant que la page est cachée
    app.show_page("home")
    assert renders == [1]  # tout est remis d'accord au retour


@pytest.mark.parametrize("action", ["bruitages", "essai", "navigateur"])
def test_closing_during_background_work_does_not_crash(tmp_path, monkeypatch, action):
    application = make_app(tmp_path)
    page = application.pages["home"]
    settle(application)
    started, release = threading.Event(), threading.Event()
    finished: list[str] = []

    def slow(*a, **k):
        started.set()
        release.wait(0.6)
        finished.append(action)
        return [] if action == "bruitages" else True

    try:
        if action == "bruitages":
            monkeypatch.setattr(page, "_fx_ok", lambda: True)
            monkeypatch.setattr(fx, "write_default_pack", slow)
            page.refresh(force=True)
            page.pack_button.invoke()
        elif action == "essai":
            monkeypatch.setattr(application.engine, "trigger", slow)
            page.test_button.invoke()
        else:
            import webbrowser

            monkeypatch.setattr(webbrowser, "open", slow)
            page.install_button.invoke()
            page._install_dialog.open_button.invoke()
        assert started.wait(5)
        errors, violations = list(application.errors), list(application.thread_violations)
    finally:
        application.close()  # le travail tourne encore : la fermeture l'attend sans planter
    # (les bruitages appellent deux fois la fabrication : rechargement, puis « canon prêt »)
    assert finished == [action] * (2 if action == "bruitages" else 1)
    assert application.live_threads() == []
    assert errors == [] and violations == [] and application.thread_violations == []
    with pytest.raises(tk.TclError):
        application.winfo_exists()  # la fenêtre est bien détruite
