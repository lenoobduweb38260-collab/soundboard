"""Essais du moteur (engine.py) : nations, anti-rebond, déclenchement, « canon prêt »,
boutons, raccourcis transmis, détection à l'écran."""
import threading
import time
import types

import numpy as np
import pytest

from wt_soundboard import engine as engine_mod
from wt_soundboard import gamestate, screen, wt_api
from wt_soundboard.audio import AudioEngine, OutputMixer
from wt_soundboard.config import Config, new_template
from wt_soundboard.engine import Engine, LastPlayed, TriggerState
from wt_soundboard.inputs import InputManager
from wt_soundboard.nations import EVENTS, event_label, folder_label, nation_from_vehicle_type

from _aides_core import CABLE_IN, HEADSET, MIC, FakeSD, _audio, _scene, _write_wav


@pytest.fixture(autouse=True)
def _screen_size_unknown(monkeypatch):
    """Les faux grabbers ont leur propre taille : la vraie taille de l'écran (vérifiée toutes
    les 2 s par le moteur) ne doit pas les faire recréer. Un essai peut la remplacer."""
    monkeypatch.setattr(screen, "current_size", lambda *a, **k: None)
    monkeypatch.setattr(screen, "monitor_count", lambda: 1)  # (un seul écran, comme ici)


# ------------------------------------------------------------------ nations
@pytest.mark.parametrize("vtype,expected", [
    ("germ_pzkpfw_VI_ausf_h1_tiger", "germany"),
    ("tankModels/us_m4a3e8_76w_sherman", "usa"),
    ("ussr_t_34_1941", "ussr"),
    ("uk_a_22f_churchill_vii", "uk"),
    ("jp_type_97_chi_ha", "japan"),
    ("it_m13_40", "italy"),
    ("fr_amx_13", "france"),
    ("sw_strv_103a", "sweden"),
    ("il_merkava_mk_1", "israel"),
    ("cn_type_59", "china"),
    # avions : pas de préfixe de nation, ou un préfixe trompeur (Il-2 soviétique, FR-1 américain)
    ("il_2_1941", None),
    ("il_2m_1943", None),
    ("il_28sh", None),
    ("fr_1_fireball", None),
    ("bf-109f-4", None),
    ("ah_1g", None),
    ("il_9a33bm3", "israel"),  # un char, lui
    ("dummy_plane", None),
    (None, None),
])
def test_nation_from_type(vtype, expected):
    assert nation_from_vehicle_type(vtype) == expected


# ------------------------------------------------------------------ anti-rebond
def test_trigger_state_rising_edge_only():
    st = TriggerState(confirm=2)
    seq = [False, True, True, True, True, False, False, True, True]
    fired = [st.update(c) for c in seq]
    assert fired == [False, False, True, False, False, False, False, False, True]


def test_single_frame_glitch_is_ignored():
    st = TriggerState(confirm=2)
    assert not any(st.update(c) for c in [False, True, False, True, False])


# ------------------------------------------------------------------ moteur
class FakeAudio:
    def __init__(self):
        self.played = []
        self.busy = False

    def play_file(self, path):
        self.played.append(path)
        return 0.5


class FakeGrabber:
    def __init__(self, frames):
        self.frames = frames
        self.i = 0
        self.size = (600, 400)

    def grab(self, box=None):
        img = self.frames[min(self.i, len(self.frames) - 1)]
        if box is None:
            return img
        x, y, w, h = box
        return img[y:y + h, x:x + w]


class PartsGrabber(FakeGrabber):
    """Comme le vrai : ``grab_parts`` (une photo, seules les zones copiées) ; jamais tout l'écran."""

    def __init__(self, frames):
        super().__init__(frames)
        self.calls: list[list[tuple]] = []

    def grab(self, box=None):
        raise AssertionError("le moteur doit passer par grab_parts")

    def grab_parts(self, boxes):
        self.calls.append(list(boxes))
        img = self.frames[min(self.i, len(self.frames) - 1)]
        return [img[y:y + h, x:x + w] for x, y, w, h in boxes]


def _engine(tmp_path):
    cfg = Config(tmp_path / "config.json")
    cfg.base = tmp_path
    cfg["sounds_dir"] = str(tmp_path / "sounds")
    cfg["cooldown"] = 0
    cfg["nation_mode"] = "screen"
    cfg["reload_mode"] = "screen"
    eng = Engine(cfg)
    eng.audio = FakeAudio()
    eng.api_status = {"reachable": False, "in_vehicle": False, "type": None, "nation": None}
    return cfg, eng


@pytest.mark.parametrize("grabber_class", [FakeGrabber, PartsGrabber])
def test_engine_screen_detection_end_to_end(tmp_path, grabber_class):
    cfg, eng = _engine(tmp_path)
    _write_wav(tmp_path / "sounds" / "germany" / "reload" / "nachladen.wav")
    _write_wav(tmp_path / "sounds" / "usa" / "reload" / "reloading.wav")

    on = _scene(True)
    off = _scene(False)
    # icône de rechargement
    spec = new_template("appear", screen.abs_to_rel((300, 350, 30, 30), (600, 400)), [600, 400])
    screen.save_image(tmp_path / spec["file"], on[350:380, 300:330])
    # drapeau allemand (bandes)
    flag_scene = off.copy()
    flag_scene[20:40, 20:60] = (0, 0, 0)
    flag_scene[40:60, 20:60] = (0, 0, 220)
    flag_scene[60:80, 20:60] = (0, 200, 255)
    nat = new_template("nation", screen.abs_to_rel((20, 20, 40, 60), (600, 400)), [600, 400],
                       nation="germany")
    screen.save_image(tmp_path / nat["file"], flag_scene[20:80, 20:60])
    cfg["templates"] = [spec, nat]

    def with_flag(img):
        img = img.copy()
        img[20:80, 20:60] = flag_scene[20:80, 20:60]
        return img

    frames = [with_flag(off)] * 8 + [with_flag(on)] * 4 + [with_flag(off)] * 4 + [with_flag(on)] * 4
    grabber = grabber_class(frames)
    eng._load_templates()
    for frame in range(len(frames)):
        grabber.i = frame
        eng._scan(grabber, frame, "screen")

    assert eng.nation == "germany"
    assert [p.name for p in eng.audio.played] == ["nachladen.wav", "nachladen.wav"]
    if grabber_class is PartsGrabber:  # une seule photo par image, une zone par modèle
        assert [len(c) for c in grabber.calls] == [2 if f % 4 == 0 else 1 for f in range(len(frames))]


def test_engine_gate_blocks_outside_battle(tmp_path):
    cfg, eng = _engine(tmp_path)
    cfg["nation_mode"] = "manual"
    eng.nation = "usa"
    _write_wav(tmp_path / "sounds" / "usa" / "reload" / "r.wav")
    on, off = _scene(True), _scene(False)
    spec = new_template("appear", screen.abs_to_rel((300, 350, 30, 30), (600, 400)), [600, 400])
    screen.save_image(tmp_path / spec["file"], on[350:380, 300:330])
    gate_img = np.zeros((20, 20, 3), np.uint8)
    gate_img[5:15, 5:15] = 255
    gate = new_template("gate", screen.abs_to_rel((500, 20, 20, 20), (600, 400)), [600, 400])
    screen.save_image(tmp_path / gate["file"], gate_img)
    cfg["templates"] = [spec, gate]
    eng._load_templates()

    frames = [off] * 3 + [on] * 3  # pas de minimap : pas en bataille
    grabber = FakeGrabber(frames)
    for i in range(len(frames)):
        grabber.i = i
        eng._scan(grabber, i, "manual")
    assert eng.audio.played == []
    assert not eng.in_battle

    def battle(img):
        img = img.copy()
        img[20:40, 500:520] = gate_img
        return img

    frames = [battle(off)] * 3 + [battle(on)] * 3
    grabber = FakeGrabber(frames)
    for i in range(len(frames)):
        grabber.i = i
        eng._scan(grabber, i, "manual")
    assert len(eng.audio.played) == 1


def test_cooldown_and_fire_key(tmp_path):
    cfg, eng = _engine(tmp_path)
    eng.nation = "uk"
    _write_wav(tmp_path / "sounds" / "uk" / "reload" / "r.wav")
    cfg["cooldown"] = 10
    cfg["reload_mode"] = "fire_key"
    cfg["fire_delay"] = 0
    assert eng.trigger("reload")
    assert not eng.trigger("reload")  # cooldown
    eng.on_fire()
    assert eng._pending_fire is not None and eng._pending_fire <= time.monotonic()


# ------------------------------------------------------------------ nations / dossiers
def test_events_and_labels():
    assert EVENTS == {"reload": "Rechargement (quand tu tires)",
                      "ready": "Canon prêt (quelques secondes après)"}
    assert event_label("ready").startswith("Canon prêt") and event_label("kill") == "kill"
    assert folder_label("common") and folder_label("pads") == "Boutons"
    assert folder_label("france") == "France"


# ------------------------------------------------------------------ moteur v2
class RichAudio:
    """Faux AudioEngine complet : note ce qui est joué, coupé."""

    def __init__(self, duration=0.5):
        self.played: list[tuple] = []
        self.busy = False
        self.stops: list[bool] = []
        self.duration = duration
        self.error = None

    def start(self):
        pass

    def stop(self):
        pass

    def play_file(self, path, *, volume=1.0, to_mic=True, to_monitor=True, tag=None):
        self.played.append((path, volume))
        return self.duration

    def stop_sounds(self, preview=True):
        self.stops.append(preview)
        self.busy = False

    def names(self):
        return [p.name if p else None for p, _ in self.played]


def _engine2(tmp_path, **settings):
    """Moteur prêt pour les tests v2 : horloge réglable, faux audio, nation Royaume-Uni."""
    cfg, eng = _engine(tmp_path)
    cfg.data.update({"reload_mode": "fire_key", "fire_delay": 0.0, "cooldown": 0.0,
                     "nation_mode": "manual", "manual_nation": "uk"})
    cfg.data.update(settings)
    eng.audio = RichAudio()
    eng.nation = "uk"
    now = [100.0]
    eng.clock = lambda: now[0]
    _write_wav(tmp_path / "sounds" / "uk" / "reload" / "r.wav")
    return cfg, eng, now


def _drain(eng):
    out = []
    while not eng.events.empty():
        out.append(eng.events.get_nowait())
    return out


def _shoot(eng, now, at):
    now[0] = at
    eng.on_fire()
    eng.poll_timers()


def test_ready_plays_after_the_delay(tmp_path):
    cfg, eng, now = _engine2(tmp_path, ready_enabled=True, ready_delay=6.0, cooldown=5.0)
    _write_wav(tmp_path / "sounds" / "uk" / "ready" / "ok.wav")
    _shoot(eng, now, 100.0)
    assert eng.audio.names() == ["r.wav"] and eng.ready_in == pytest.approx(6.0)
    now[0] = 105.9
    eng.poll_timers()
    assert eng.audio.names() == ["r.wav"] and eng.ready_in == pytest.approx(0.1)
    now[0] = 106.0
    eng.poll_timers()
    assert eng.audio.names() == ["r.wav", "ok.wav"] and eng.ready_in is None
    eng.poll_timers()
    assert len(eng.audio.played) == 2  # une seule fois
    assert eng.stats == {"total": 2, "reload": 1, "ready": 1, "pad": 0}
    played = [p for kind, p in _drain(eng) if kind == "played"]
    assert [(p["event"], p["file"], p["source"]) for p in played] == [
        ("reload", "r.wav", "touche de tir"), ("ready", "ok.wav", "canon prêt")]
    # « canon prêt » ne relance pas le délai entre deux sons : on peut tirer tout de suite
    _shoot(eng, now, 106.5)
    assert eng.audio.names()[-1] == "r.wav" and len(eng.audio.played) == 3


def test_ready_is_optional_and_silent_without_sound(tmp_path):
    cfg, eng, now = _engine2(tmp_path)  # ready_enabled = False par défaut
    _write_wav(tmp_path / "sounds" / "uk" / "ready" / "ok.wav")
    _shoot(eng, now, 100.0)
    assert eng.ready_in is None
    now[0] = 200.0
    eng.poll_timers()
    assert eng.audio.names() == ["r.wav"]
    # activé mais aucun son « ready » : rien n'est joué, aucun message
    cfg2, eng2, now2 = _engine2(tmp_path / "b", ready_enabled=True)
    _shoot(eng2, now2, 100.0)
    _drain(eng2)
    now2[0] = 106.0
    eng2.poll_timers()
    assert eng2.audio.names() == ["r.wav"] and _drain(eng2) == [] and eng2.ready_in is None
    # le son « ready » de secours (common) sert pour toutes les nations
    _write_wav(tmp_path / "b" / "sounds" / "common" / "ready" / "pret.wav")
    _shoot(eng2, now2, 110.0)
    now2[0] = 116.0
    eng2.poll_timers()
    assert eng2.audio.names()[-1] == "pret.wav"


def test_two_close_shots_give_one_ready_counted_from_the_last(tmp_path):
    cfg, eng, now = _engine2(tmp_path, ready_enabled=True, ready_delay=6.0)
    _write_wav(tmp_path / "sounds" / "uk" / "ready" / "ok.wav")
    _shoot(eng, now, 100.0)
    _shoot(eng, now, 104.0)  # nouveau tir avant « canon prêt » : le compte repart
    assert eng.audio.names() == ["r.wav", "r.wav"]
    now[0] = 106.5  # l'heure du premier « prêt » est passée : rien
    eng.poll_timers()
    assert eng.audio.names() == ["r.wav", "r.wav"] and eng.ready_in == pytest.approx(3.5)
    now[0] = 110.0
    eng.poll_timers()
    now[0] = 130.0
    eng.poll_timers()
    assert eng.audio.names() == ["r.wav", "r.wav", "ok.wav"]  # un seul « prêt »
    assert eng.stats["ready"] == 1 and eng.stats["reload"] == 2


def test_clicks_during_cooldown_do_not_move_ready(tmp_path):
    cfg, eng, now = _engine2(tmp_path, ready_enabled=True, ready_delay=6.0, cooldown=5.0)
    _write_wav(tmp_path / "sounds" / "uk" / "ready" / "ok.wav")
    _shoot(eng, now, 100.0)
    for t in (101.0, 102.5, 104.9):  # clics pendant le rechargement : ignorés
        _shoot(eng, now, t)
    assert eng.audio.names() == ["r.wav"]
    now[0] = 106.0
    eng.poll_timers()
    assert eng.audio.names() == ["r.wav", "ok.wav"]


def test_ready_is_counted_from_the_shot_not_from_the_sound(tmp_path):
    cfg, eng, now = _engine2(tmp_path, ready_enabled=True, ready_delay=6.0, fire_delay=0.25)
    _write_wav(tmp_path / "sounds" / "uk" / "ready" / "ok.wav")
    now[0] = 100.0
    eng.on_fire()
    now[0] = 100.1
    eng.on_fire()  # deuxième clic tout de suite : ne repousse pas le son du tir
    eng.poll_timers()
    assert eng.audio.played == []
    now[0] = 100.25
    eng.poll_timers()
    assert eng.audio.names() == ["r.wav"]
    assert eng.ready_in == pytest.approx(5.75)  # 6 s après le tir (100,0), pas après le son
    assert eng._pending_fire is None


def test_ready_respects_pause_battle_and_setting_changes(tmp_path):
    for change in ({"enabled": False}, {"ready_enabled": False}, "hangar"):
        cfg, eng, now = _engine2(tmp_path / str(len(str(change))), ready_enabled=True)
        _write_wav(cfg.sounds_path / "uk" / "ready" / "ok.wav")
        _shoot(eng, now, 100.0)
        if change == "hangar":
            eng.in_battle = False
        else:
            cfg.data.update(change)
        now[0] = 106.0
        eng.poll_timers()
        assert eng.audio.names() == ["r.wav"] and eng.ready_in is None, change
    # essais (bouton « tester », raccourci) : pas de « canon prêt »
    cfg, eng, now = _engine2(tmp_path / "test", ready_enabled=True)
    assert eng.trigger("reload", force=True, source="test") and eng.ready_in is None


def test_ready_waits_for_the_current_sound_then_gives_up(tmp_path):
    cfg, eng, now = _engine2(tmp_path, ready_enabled=True, ready_delay=6.0)
    _write_wav(tmp_path / "sounds" / "uk" / "ready" / "ok.wav")
    _shoot(eng, now, 100.0)
    eng.audio.busy = True  # une longue réplique joue encore
    now[0] = 106.0
    eng.poll_timers()
    now[0] = 107.0
    eng.poll_timers()
    assert eng.audio.names() == ["r.wav"] and eng.ready_in is not None
    eng.audio.busy = False
    now[0] = 107.2
    eng.poll_timers()
    assert eng.audio.names() == ["r.wav", "ok.wav"]  # joué dès que c'est libre
    # … mais pas indéfiniment : trop tard, on laisse tomber
    _shoot(eng, now, 200.0)
    eng.audio.busy = True
    for t in (206.0, 207.0, 208.1, 209.0):
        now[0] = t
        eng.poll_timers()
    eng.audio.busy = False
    now[0] = 210.0
    eng.poll_timers()
    assert eng.audio.names().count("ok.wav") == 1 and eng.ready_in is None


def test_shot_cuts_the_ready_line(tmp_path):
    cfg, eng, now = _engine2(tmp_path, ready_enabled=True, ready_delay=6.0)
    _write_wav(tmp_path / "sounds" / "uk" / "ready" / "ok.wav")
    eng.audio.duration = 2.0
    _shoot(eng, now, 100.0)
    now[0] = 106.0
    eng.poll_timers()
    assert eng.audio.names() == ["r.wav", "ok.wav"]
    eng.audio.busy = True  # « canon prêt » est en train de jouer et le joueur tire
    _shoot(eng, now, 106.4)
    assert eng.audio.stops == [False]  # coupé (sans toucher à un aperçu)
    assert eng.audio.names() == ["r.wav", "ok.wav", "r.wav"]
    # en revanche un autre son en cours (pas « prêt ») n'est pas coupé
    eng.audio.busy = True
    _shoot(eng, now, 110.0)
    assert len(eng.audio.played) == 3 and eng.audio.stops == [False]


def test_stats_and_last_played(tmp_path):
    cfg, eng, now = _engine2(tmp_path)
    assert eng.stats == {"total": 0, "reload": 0, "ready": 0, "pad": 0} and eng.last_played is None
    before = time.time()
    _shoot(eng, now, 100.0)
    last = eng.last_played
    assert isinstance(last, LastPlayed)
    path, nation, event, when = last
    assert path == tmp_path / "sounds" / "uk" / "reload" / "r.wav"
    assert (nation, event) == ("uk", "reload") and before <= when <= time.time()
    assert eng.trigger("kill", force=True)  # pas de son « kill » : bip de test
    assert eng.last_played.path is None and eng.last_played.event == "kill"
    assert eng.stats == {"total": 2, "reload": 1, "ready": 0, "pad": 0, "kill": 1}
    # un tir refusé (pause) ne compte pas
    cfg["enabled"] = False
    _shoot(eng, now, 120.0)
    assert eng.stats["total"] == 2


def test_play_pad(tmp_path):
    cfg, eng, now = _engine2(tmp_path, enabled=False)  # même en pause : c'est le joueur qui clique
    eng.in_battle = False
    wav = tmp_path / "sounds" / "pads" / "klaxon.wav"
    _write_wav(wav)
    pad = cfg.add_pad("Klaxon", "pads/klaxon.wav", "f1", 0.7)
    assert eng.play_pad(pad["id"]) is True
    assert eng.audio.played == [(wav, 0.7)]
    assert eng.audio.stops == [False]  # « un son à la fois » : le bouton coupe le son en cours
    assert eng.stats == {"total": 1, "reload": 0, "ready": 0, "pad": 1}
    assert eng.last_played[:3] == (wav, None, "pad")
    kind, payload = _drain(eng)[-1]
    assert kind == "played" and payload["event"] == "pad" and payload["file"] == "klaxon.wav"
    assert payload["pad"] == pad["id"] and payload["label"] == "Klaxon" and payload["nation"] is None
    # chemin absolu, hors du dossier de sons : permis pour un bouton
    other = tmp_path / "ailleurs" / "rire.wav"
    _write_wav(other)
    cfg["one_at_a_time"] = False
    assert eng.play_pad(cfg.add_pad("Rire", str(other))["id"]) and eng.audio.played[-1] == (other, 1.0)
    assert eng.audio.stops == [False]  # sons superposés permis : rien n'est coupé


def test_pad_without_file_or_broken_never_crashes(tmp_path):
    cfg, eng, now = _engine2(tmp_path)
    empty = cfg.add_pad("Vide")
    missing = cfg.add_pad("Perdu", "pads/absent.wav")
    folder = cfg.add_pad("Dossier", "pads")
    cfg.ensure_sound_folders()
    cfg["pads"].append({"id": "brut"})  # entrée incomplète ajoutée à la main
    cfg["pads"].append("n'importe quoi")
    for pad_id in (empty["id"], missing["id"], folder["id"], "brut", "inconnu", "", None):
        assert eng.play_pad(pad_id) is False
    logs = [p for kind, p in _drain(eng) if kind == "log"]
    assert logs == ["Le bouton « Vide » n'a pas encore de son.",
                    "Le son du bouton « Perdu » est introuvable (absent.wav).",
                    "Le son du bouton « Dossier » est introuvable (pads).",
                    "Le bouton « sans nom » n'a pas encore de son."]
    assert eng.audio.played == [] and eng.stats["pad"] == 0 and eng.last_played is None
    assert eng.pad_actions() == {}  # aucun de ces boutons n'a de touche

    # le moteur audio plante : message, pas d'exception
    wav = cfg.pads_path / "ok.wav"
    _write_wav(wav)
    ok = cfg.add_pad("Ok", "pads/ok.wav")

    def boom(path, **kw):
        raise RuntimeError("carte son partie")

    eng.audio.play_file = boom
    assert eng.play_pad(ok["id"]) is False
    assert _drain(eng)[-1] == ("log", "Lecture impossible : carte son partie")


def test_pad_with_unreadable_file_and_without_audio(tmp_path):
    cfg, eng, now = _engine2(tmp_path)
    eng.audio = AudioEngine(cfg, eng.library)  # vrai moteur audio, aucun périphérique ouvert
    wav = cfg.pads_path / "ok.wav"
    _write_wav(wav, rate=48000)
    ok = cfg.add_pad("Ok", "pads/ok.wav")
    assert eng.play_pad(ok["id"]) is False  # ni faux micro ni casque
    assert _drain(eng)[-1][1] == "Bouton « Ok » : le son n'est pas parti (ni faux micro ni casque)."
    eng.audio.cable = OutputMixer(None, 1.0, samplerate=48000, channels=2, open_stream=False)
    assert eng.play_pad(ok["id"]) is True and eng.audio.cable.busy
    bad = cfg.pads_path / "casse.wav"
    bad.write_bytes(b"pas un son du tout")
    broken = cfg.add_pad("Cassé", "pads/casse.wav")
    assert eng.play_pad(broken["id"]) is False
    events = _drain(eng)
    assert ("sound_error", {"path": bad, "message": "Fichier illisible (abîmé ou format non reconnu)."}) in events
    assert any(kind == "log" and "casse.wav" in text for kind, text in events if kind == "log")


def test_hotkeys_for_the_interface_are_only_forwarded(tmp_path):
    cfg, eng, now = _engine2(tmp_path)
    actions = eng.hotkey_actions()
    assert set(actions) == {"f6", "f7", "f8", "f9", "f10", "pause"}  # Pause : « tout couper »
    actions["f6"]()
    assert _drain(eng) == [("hotkey", "save_capture")]
    cfg["hotkeys"]["stop"] = "f11"
    eng.audio.busy = True
    eng.hotkey_actions()["f11"]()
    assert _drain(eng) == [("hotkey", "stop")]
    assert eng.audio.played == [] and eng.audio.stops == [] and eng.audio.busy  # rien d'autre
    eng.on_hotkey("save_capture")
    assert _drain(eng) == [("hotkey", "save_capture")]
    # raccourci vidé ou abîmé : simplement absent
    cfg["hotkeys"].update({"play": "", "toggle": None, "stop": "  "})
    assert set(eng.hotkey_actions()) == {"f6", "f7", "f10"}


# ------------------------------------------------------------------ boutons : rappui, touche stop
def test_stop_key_is_given_once_when_free(tmp_path):
    """« Couper tous les sons » reçoit la touche Pause une fois (installation neuve, ou config
    d'avant où elle était vide), jamais si Pause sert déjà ; enlevée ensuite, elle ne revient pas."""
    cfg = Config(tmp_path / "config.json")
    assert cfg["hotkeys"]["stop"] == "" and cfg["stop_key_given"] is False
    Engine(cfg)
    assert cfg["hotkeys"]["stop"] == "pause" and cfg["stop_key_given"] is True
    cfg["hotkeys"]["stop"] = ""  # le joueur l'enlève
    cfg.save()
    again = Config(tmp_path / "config.json")
    Engine(again)
    assert again["hotkeys"]["stop"] == ""
    # config d'avant (2.1.0) : touche vide, pas de repère -> Pause donnée
    import json
    old = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    old.pop("stop_key_given")
    (tmp_path / "config.json").write_text(json.dumps(old), encoding="utf-8")
    cfg = Config(tmp_path / "config.json")
    Engine(cfg)
    assert cfg["hotkeys"]["stop"] == "pause"
    # Pause déjà prise (un bouton, la touche pour parler, un raccourci) : rien ne change
    for where in ("pad", "ptt_key", "hotkey"):
        cfg = Config(tmp_path / f"{where}.json")
        if where == "pad":
            cfg.add_pad("Klaxon", "pads/k.wav", "Pause")
        elif where == "ptt_key":
            cfg["ptt_key"] = "pause"
        else:
            cfg["hotkeys"]["play"] = "pause"
        Engine(cfg)
        assert cfg["hotkeys"]["stop"] == "" and cfg["stop_key_given"] is True
    # une touche déjà choisie par le joueur est gardée
    cfg = Config(tmp_path / "mien.json")
    cfg["hotkeys"]["stop"] = "f11"
    Engine(cfg)
    assert cfg["hotkeys"]["stop"] == "f11"


def test_pressing_a_playing_pad_again_stops_it(tmp_path):
    """BOUTONS-1 : rappuyer sur la touche d'un bouton qui joue l'ARRÊTE (avant : il repartait
    du début, et une musique de 5 min ne s'arrêtait qu'en sortant du jeu)."""
    cfg, eng, now = _engine2(tmp_path, ptt_key="v")
    eng.ptt = FakePTT()
    eng.audio.duration = 300.0
    _write_wav(cfg.pads_path / "musique.wav")
    _write_wav(cfg.pads_path / "rire.wav")
    music = cfg.add_pad("Musique", "pads/musique.wav", "f13")
    rire = cfg.add_pad("Rire", "pads/rire.wav", "f14")
    im = InputManager()
    eng.bind_inputs(im)
    im._dispatch("f13")
    eng.audio.busy = True  # la musique joue
    assert eng.audio.names() == ["musique.wav"] and eng.pad_playing(music["id"])
    _drain(eng)
    now[0] += 3
    im._dispatch("f13")  # rappui : arrêt, pas de 2e lecture
    assert eng.audio.names() == ["musique.wav"]
    assert eng.audio.stops[-1] is False  # (l'écoute d'un son dans l'éditeur continue)
    assert eng.ptt.held is None and eng._playing == ("", 0.0)
    assert _drain(eng) == [("pad_stopped", {"pad": music["id"], "label": "Musique", "all": True})]
    assert not eng.pad_playing(music["id"])
    im._dispatch("f13")  # encore : elle repart
    assert eng.audio.names() == ["musique.wav", "musique.wav"]
    # un AUTRE bouton pendant la musique : il la remplace (un son à la fois), il ne l'arrête pas
    eng.audio.busy = True
    im._dispatch("f14")
    eng.audio.busy = True  # (le faux son n'est plus « en cours » après la coupure)
    assert eng.audio.names()[-1] == "rire.wav" and eng.pad_playing(rire["id"])
    assert not eng.pad_playing(music["id"])
    # le son est fini (ou coupé par quelqu'un d'autre) : la touche le relance
    eng.audio.busy = False
    assert eng.press_pad(rire["id"]) == "played"
    now[0] += 301
    eng.audio.busy = True
    assert eng.press_pad(rire["id"]) == "played"  # 300 s plus tard : fini, donc rejoué
    eng.audio.busy = True
    assert eng.press_pad(rire["id"]) == "stopped"
    assert eng.press_pad("inconnu") == ""


def test_pressing_again_without_one_at_a_time_does_not_stack_a_copy(tmp_path):
    """« Un son à la fois » décoché : avant, le rappui lançait une 2e copie par-dessus la 1re
    (écho pour les coéquipiers, touche pour parler tenue jusqu'au bout)."""
    cfg, eng, now = _engine2(tmp_path, ptt_key="v", one_at_a_time=False)
    eng.ptt = FakePTT()
    eng.audio.duration = 60.0
    _write_wav(cfg.pads_path / "musique.wav")
    music = cfg.add_pad("Musique", "pads/musique.wav", "f15")
    assert eng.press_pad(music["id"]) == "played"
    eng.audio.busy = True
    now[0] += 2
    assert eng.press_pad(music["id"]) == "stopped"
    assert len(eng.audio.played) == 1 and eng.ptt.held is None
    # « Tout couper » oublie aussi les boutons en cours
    assert eng.press_pad(music["id"]) == "played"
    eng.audio.busy = True
    eng.stop_sounds()
    eng.audio.busy = True  # (un autre son joue encore)
    assert eng.press_pad(music["id"]) == "played"


def test_restarting_the_sound_forgets_the_pads_that_were_playing(tmp_path):
    """« Relancer le son » perd les sons en cours : la musique n'est plus « en cours ». Sinon,
    un son de tir lancé après la relance rendait le flux occupé, et la touche de la musique
    coupait ce son de tir au lieu de rejouer la musique."""
    cfg, eng, now = _engine2(tmp_path, auto_restart_audio=False)
    eng.audio.duration = 60.0
    _write_wav(cfg.pads_path / "musique.wav")
    music = cfg.add_pad("Musique", "pads/musique.wav", "f15")
    assert eng.press_pad(music["id"]) == "played"
    eng.restart_audio()
    eng.audio.busy = True  # un autre son (un tir) joue depuis la relance
    now[0] += 2
    assert not eng.pad_playing(music["id"])
    assert eng.press_pad(music["id"]) == "played"


def test_pad_on_the_push_to_talk_key_is_not_wired(tmp_path):
    """L'appli appuie elle-même la touche pour parler pendant un son : un bouton sur cette
    touche s'arrêterait aussitôt lancé (rappui). Il n'est donc pas branché."""
    cfg, eng, now = _engine2(tmp_path, ptt_key="V")
    _write_wav(cfg.pads_path / "a.wav")
    cfg.add_pad("Sur parler", "pads/a.wav", "v")
    ok = cfg.add_pad("Ok", "pads/a.wav", "f13")
    assert set(eng.pad_actions()) == {"f13"}
    eng.pad_actions()["f13"]()
    assert [e[1]["pad"] for e in _drain(eng) if e[0] == "played"] == [ok["id"]]


def test_missing_pad_sound_is_told_to_the_interface(tmp_path):
    """BOUTONS-4 : la touche d'un bouton dont le son a disparu ne faisait rien, sans aucun
    signal (seulement une ligne de journal). L'interface reçoit maintenant ``pad_missing``,
    au plus une fois toutes les 3 s par bouton."""
    cfg, eng, now = _engine2(tmp_path)
    wav = cfg.pads_path / "la880.wav"
    _write_wav(wav)
    pad = cfg.add_pad("La 880", "pads/la880.wav", "f14")
    empty = cfg.add_pad("Vide", "", "f16")
    wav.unlink()
    assert eng.press_pad(pad["id"]) == ""
    events = _drain(eng)
    assert ("log", "Le son du bouton « La 880 » est introuvable (la880.wav).") in events
    assert ("pad_missing", {"pad": pad["id"], "label": "La 880", "file": "la880.wav"}) in events
    now[0] += 1
    assert eng.press_pad(pad["id"]) == ""  # martelé : le journal oui, le signal non
    assert [k for k, _ in _drain(eng)] == ["log"]
    now[0] += 3
    eng.press_pad(pad["id"])
    assert "pad_missing" in [k for k, _ in _drain(eng)]
    eng.press_pad(empty["id"])
    assert ("pad_missing", {"pad": empty["id"], "label": "Vide", "file": ""}) in _drain(eng)


def test_bind_inputs_wires_hotkeys_pads_and_fire_key(tmp_path):
    cfg, eng, now = _engine2(tmp_path, fire_key="space")
    _write_wav(cfg.pads_path / "a.wav")
    _write_wav(cfg.pads_path / "b.wav")
    pad_a = cfg.add_pad("A", "pads/a.wav", "f1")
    cfg.add_pad("B", "pads/b.wav", "f8")  # même touche que « jouer un son » : le fixe gagne
    cfg.add_pad("Sans touche", "pads/a.wav")
    im = InputManager()
    assert eng.bind_inputs(im) == ["f8"]
    im._dispatch("f1")
    assert eng.audio.names() == ["a.wav"]
    im._dispatch("f8")
    assert eng.audio.names() == ["a.wav", "r.wav"]  # le raccourci fixe, pas le bouton B
    im._dispatch("space")
    eng.poll_timers()
    assert eng.audio.names() == ["a.wav", "r.wav", "r.wav"]
    im._dispatch("f6")
    assert ("hotkey", "save_capture") in _drain(eng)
    # le joueur change la touche d'un bouton : on rebranche
    pad_a["key"] = "f2"
    assert eng.bind_inputs(im) == ["f8"]
    im._dispatch("f1")
    im._dispatch("f2")
    assert eng.audio.names()[-1] == "a.wav" and len(eng.audio.played) == 4


def test_bind_inputs_gives_the_talk_key_and_the_event_exit(tmp_path):
    """Branchements de inputs.py : la touche pour parler (tenue, Ctrl sur Discord n'empêche pas
    les raccourcis, même avant le premier son) et la sortie des événements de l'écoute (jeu
    lancé en administrateur) vers la boucle de l'interface."""
    cfg, eng, _now = _engine2(tmp_path)
    cfg["ptt_key"] = "ctrl_l"
    im = InputManager()
    eng.bind_inputs(im)
    assert im.talk_key == "ctrl_l" and im.notify == eng.post
    im.notify("input_blocked", {"exe": "aces.exe", "sure": True, "game": True})
    assert ("input_blocked", {"exe": "aces.exe", "sure": True, "game": True}) in _drain(eng)
    cfg["ptt_key"] = ""  # changée dans les Réglages : le rebranchement la suit
    eng.bind_inputs(im)
    assert im.talk_key == ""


def test_unreadable_reload_sound_is_skipped_and_reported_once(tmp_path, monkeypatch):
    from wt_soundboard import library as library_mod

    cfg, eng, now = _engine2(tmp_path)
    eng.audio = AudioEngine(cfg, eng.library)
    eng.audio.cable = OutputMixer(None, 1.0, samplerate=22050, channels=1, open_stream=False)
    cfg["one_at_a_time"] = False
    folder = tmp_path / "sounds" / "uk" / "reload"
    (folder / "casse.mp3").write_bytes(b"pas un mp3" * 30)  # illisible dès l'en-tête
    _write_wav(folder / "tronque.wav")  # en-tête correct, lecture qui échoue
    real_read = library_mod.sf.read

    def flaky(path, *args, **kwargs):
        if path.endswith("tronque.wav"):
            raise RuntimeError("fin de fichier inattendue")
        return real_read(path, *args, **kwargs)

    monkeypatch.setattr(library_mod.sf, "read", flaky)
    for i in range(12):
        now[0] = 100.0 + i
        assert eng.trigger("reload") is True  # un autre son est joué à la place
    events = _drain(eng)
    assert {p["file"] for kind, p in events if kind == "played"} == {"r.wav"}
    errors = [p["path"].name for kind, p in events if kind == "sound_error"]
    assert sorted(errors) == ["casse.mp3", "tronque.wav"]  # signalés une seule fois chacun
    assert sum(1 for kind, p in events if kind == "log" and "Son ignoré" in p) == 2
    # il ne reste que des sons illisibles : message clair, pas de plantage
    (folder / "r.wav").unlink()
    now[0] = 200.0
    assert eng.trigger("reload") is False
    assert ("log", "Tir sans son : rien dans « Royaume-Uni · Rechargement ».") in _drain(eng)


def test_fire_key_works_even_when_screen_capture_fails(tmp_path, monkeypatch):
    """Vrai thread du moteur : la capture d'écran échoue, le son du tir part quand même."""
    cfg, eng = _engine(tmp_path)
    cfg.data.update({"reload_mode": "fire_key", "fire_delay": 0.0, "cooldown": 0.0, "scan_fps": 60,
                     "nation_mode": "manual", "manual_nation": "uk", "battle_detect": "off",
                     "ready_enabled": True, "ready_delay": 0.15})
    eng.audio = RichAudio()
    _write_wav(tmp_path / "sounds" / "uk" / "reload" / "r.wav")
    _write_wav(tmp_path / "sounds" / "uk" / "ready" / "ok.wav")

    def no_screen(index):
        raise RuntimeError("pas d'écran")

    monkeypatch.setattr(engine_mod.screen, "ScreenGrabber", no_screen)
    # case « en bataille » décochée : le son part… si le jeu est devant. Sous Windows, la fenêtre
    # devant pendant l'essai est un terminal : on fait comme si on ne pouvait pas le savoir.
    monkeypatch.setattr(engine_mod.gamestate, "front_title", lambda: None)
    eng.start()
    try:
        deadline = time.monotonic() + 5
        while eng.nation != "uk" and time.monotonic() < deadline:
            time.sleep(0.01)
        eng.on_fire()
        while len(eng.audio.played) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        eng.request_capture()
        time.sleep(0.1)
    finally:
        eng.stop()
    assert not eng._thread.is_alive()
    assert eng.audio.names() == ["r.wav", "ok.wav"]
    logs = [p for kind, p in _drain(eng) if kind == "log"]
    assert logs.count("Capture d'écran impossible : pas d'écran") == 1  # pas répété en boucle
    assert "Capture d'écran impossible pour l'instant." in logs
    assert eng.ready_in is None and eng._pending_fire is None


def test_on_fire_never_waits_for_a_sound_being_loaded(tmp_path):
    """La touche de tir est le clic gauche : on_fire ne doit pas attendre une lecture en cours."""
    cfg, eng, now = _engine2(tmp_path, ready_enabled=True)
    eng.clock = time.monotonic
    entered, release = threading.Event(), threading.Event()

    def slow_play(path, **kw):
        entered.set()
        release.wait(5)
        return 0.5

    eng.audio.play_file = slow_play
    player = threading.Thread(target=lambda: eng.trigger("reload", force=True))
    player.start()
    try:
        assert entered.wait(5)
        t0 = time.monotonic()
        eng.on_fire()
        _ = eng.ready_in
        assert time.monotonic() - t0 < 0.5 and eng._pending_fire is not None
    finally:
        release.set()
        player.join(timeout=5)
    assert not player.is_alive()


def test_engine_start_survives_unwritable_sound_folder(tmp_path, monkeypatch):
    cfg, eng = _engine(tmp_path)
    cfg.data.update({"nation_mode": "manual", "battle_detect": "off"})
    eng.audio = RichAudio()
    monkeypatch.setattr(engine_mod.screen, "ScreenGrabber",
                        lambda index: (_ for _ in ()).throw(RuntimeError("pas d'écran")))

    def denied():
        raise PermissionError(13, "Accès refusé")

    monkeypatch.setattr(cfg, "ensure_sound_folders", denied)
    eng.start()
    try:
        assert eng._thread.is_alive()
    finally:
        eng.stop()
    assert ("log", "Impossible de créer les dossiers de sons (Accès refusé).") in _drain(eng)


# ------------------------------------------------------------------ après relecture
class FakePTT:
    """Faux push-to-talk : note si la touche est tenue."""

    def __init__(self):
        self.held = None
        self.calls: list[tuple] = []

    def hold(self, name, duration, *, replace=False):
        assert replace  # le moteur donne toujours la fin de tout ce qui joue
        self.held = name
        self.calls.append(("hold", name, round(duration, 2)))

    def release(self):
        self.held = None
        self.calls.append(("release",))


def test_one_sound_at_a_time_is_not_blocked_forever_by_a_dead_headset(tmp_path):
    cfg, eng, now = _engine2(tmp_path, cooldown=5.0)
    assert cfg["one_at_a_time"]
    eng.audio = AudioEngine(cfg, eng.library)
    for name in ("cable", "monitor"):
        mixer = OutputMixer(None, 1.0, samplerate=22050, channels=1, open_stream=False)
        mixer.clock = lambda: now[0]
        setattr(eng.audio, name, mixer)
    assert eng.trigger("reload")
    eng.audio.cable.mix(22050)  # seul le câble consomme son son
    now[0] += 110
    assert eng.trigger("reload") and eng.stats["reload"] == 2


def test_engine_stop_sounds_releases_push_to_talk(tmp_path):
    cfg, eng, now = _engine2(tmp_path, ptt_key="v")
    eng.ptt = FakePTT()
    eng.audio.duration = 60.0
    _write_wav(cfg.pads_path / "long.wav")
    pad = cfg.add_pad("Musique", "pads/long.wav", "f5")
    assert eng.play_pad(pad["id"]) and eng.ptt.held == "v"
    assert eng.ptt.calls == [("hold", "v", 60.15)]
    eng.stop_sounds()
    assert eng.ptt.held is None and eng.audio.stops[-1] is True and eng._playing == ("", 0.0)
    eng.stop_sounds(preview=False)
    assert eng.audio.stops[-1] is False


def test_push_to_talk_is_released_when_someone_else_cuts_the_sound(tmp_path):
    """L'interface actuelle appelle ``audio.stop_sounds()`` : le moteur s'en aperçoit."""
    cfg, eng, now = _engine2(tmp_path, ptt_key="v")
    eng.ptt = FakePTT()
    eng.audio.duration = 60.0
    _write_wav(cfg.pads_path / "long.wav")
    pad = cfg.add_pad("Musique", "pads/long.wav")
    assert eng.play_pad(pad["id"]) and eng.ptt.held == "v"
    eng.audio.busy = True  # le son joue
    now[0] += 5
    eng.poll_timers()
    assert eng.ptt.held == "v"  # toujours en cours : la touche reste tenue
    eng.audio.stop_sounds()  # coupé sans passer par le moteur
    eng.poll_timers()
    assert eng.ptt.held is None and eng.ptt.calls[-1] == ("release",)
    # un son qui se termine normalement n'est pas relâché en avance (la fin passerait mal)
    assert eng.play_pad(pad["id"])
    eng.audio.busy = False
    now[0] += 60.0 - 0.1
    eng.poll_timers()
    assert eng.ptt.held == "v"


def test_no_audio_output_is_said_once_and_not_counted(tmp_path):
    cfg, eng, now = _engine2(tmp_path, ready_enabled=True, ready_delay=1.0)
    _write_wav(tmp_path / "sounds" / "uk" / "ready" / "ok.wav")
    eng.audio = AudioEngine(cfg, eng.library)  # jamais démarré : ni câble ni casque
    assert eng.trigger("reload") is False
    now[0] += 2
    eng.poll_timers()  # « canon prêt » ne part pas non plus
    now[0] += 10
    assert eng.trigger("reload") is False
    events = _drain(eng)
    assert [p for kind, p in events if kind == "log"] == [engine_mod.NO_OUTPUT]  # une seule fois
    assert eng.trigger("reload", force=True) is False  # bouton « tester » : toujours une réponse
    events += _drain(eng)
    assert events[-1] == ("log", engine_mod.NO_OUTPUT)
    assert not [e for e in events if e[0] == "played"]
    assert eng.stats == {"total": 0, "reload": 0, "ready": 0, "pad": 0} and eng.last_played is None
    # dès qu'une sortie remarche, le son part et le message pourra être redit plus tard
    eng.audio.cable = OutputMixer(None, 1.0, samplerate=22050, channels=1, open_stream=False)
    now[0] += 10
    assert eng.trigger("reload") is True and eng.stats["reload"] == 1


def test_missing_sound_message_uses_the_event_label(tmp_path):
    cfg, eng, now = _engine2(tmp_path)
    (tmp_path / "sounds" / "uk" / "reload" / "r.wav").unlink()
    assert eng.trigger("reload") is False
    logs = [p for kind, p in _drain(eng) if kind == "log"]
    assert logs == ["Tir sans son : rien dans « Royaume-Uni · Rechargement »."]
    eng.nation = None  # nation pas encore connue et aucun son « toutes nations »
    now[0] += 10
    assert eng.trigger("reload") is False
    message = [p for kind, p in _drain(eng) if kind == "log"][-1]
    assert "pas encore ta nation" in message and "Choisis ton drapeau" in message
    assert "sounds/" not in message and "(" not in message  # ni chemin ni parenthèses


def test_journal_lines_speak_plainly(tmp_path):
    cfg, eng, now = _engine2(tmp_path)
    eng.toggle()
    eng.toggle()
    eng.set_nation("germany", engine_mod.API_SOURCE)
    assert [p for kind, p in _drain(eng) if kind == "log"] == [
        "Sons automatiques : en pause (les boutons marchent)", "Sons automatiques : repris",
        "Nation : Allemagne (lue dans le jeu)"]
    assert engine_mod.NO_OUTPUT == "Le son n'est pas parti : ni le faux micro ni ton casque ne marchent."
    assert engine_mod.OUTPUT_LABELS["cable"] == "le faux micro"


def test_scan_error_does_not_block_the_fire_sound(tmp_path, monkeypatch):
    """Vrai thread du moteur : la détection lève à chaque image, le son du tir part quand même."""
    cfg, eng = _engine(tmp_path)
    cfg.data.update({"reload_mode": "both", "fire_delay": 0.0, "cooldown": 0.0, "scan_fps": 60,
                     "nation_mode": "manual", "manual_nation": "uk", "battle_detect": "off",
                     "ready_enabled": True, "ready_delay": 0.15})
    eng.audio = RichAudio()
    _write_wav(tmp_path / "sounds" / "uk" / "reload" / "r.wav")
    _write_wav(tmp_path / "sounds" / "uk" / "ready" / "ok.wav")
    spec = new_template("appear", [0.4, 0.4, 0.1, 0.1], [600, 400])
    screen.save_image(cfg.resolve(spec["file"]), np.zeros((40, 60, 3), np.uint8))
    cfg["templates"] = [spec]

    class BrokenGrabber:
        size = (600, 400)

        def __init__(self, index):
            pass

        def grab(self, box=None):
            raise OSError("gdi32.GetDIBits() failed")

        def close(self):
            pass

    monkeypatch.setattr(engine_mod.screen, "ScreenGrabber", BrokenGrabber)
    monkeypatch.setattr(engine_mod, "SCAN_RETRY", 0.05)
    monkeypatch.setattr(engine_mod.gamestate, "front_title", lambda: None)  # voir plus haut
    eng.start()
    try:
        deadline = time.monotonic() + 5
        while eng.nation != "uk" and time.monotonic() < deadline:
            time.sleep(0.01)
        time.sleep(0.2)  # plusieurs images ratées
        eng.on_fire()
        while len(eng.audio.played) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
    finally:
        eng.stop()
    assert eng.audio.names() == ["r.wav", "ok.wav"]
    logs = [p for kind, p in _drain(eng) if kind == "log"]
    assert len([m for m in logs if "détection à l'écran" in m]) == 1  # dit une fois, pas en boucle
    assert not [m for m in logs if m.startswith("Erreur")]


def test_duplicate_keys_are_reported_and_resolved_the_same_way_every_time(tmp_path):
    cfg, eng, now = _engine2(tmp_path, fire_key="space", ptt_key="V")
    assert eng.key_conflicts() == []
    cfg["hotkeys"]["stop"] = "F8"  # comme « jouer un son »
    _write_wav(cfg.pads_path / "a.wav")
    a = cfg.add_pad("A", "pads/a.wav", "f1")
    b = cfg.add_pad("B", "pads/a.wav", "f1")
    c = cfg.add_pad("C", "pads/a.wav", "v")  # la touche push-to-talk
    cfg.add_pad("D", "pads/a.wav", "space")  # la touche de tir
    assert eng.key_conflicts() == [
        ("f1", [f"pad:{a['id']}", f"pad:{b['id']}"]),
        ("f8", ["hotkey:play", "hotkey:stop"]),
        ("space", [f"pad:{cfg['pads'][3]['id']}", "fire_key"]),
        ("v", [f"pad:{c['id']}", "ptt_key"]),
    ]
    im = InputManager()
    assert eng.bind_inputs(im) == ["f1", "f8", "space", "v"]
    im._dispatch("f8")  # « jouer » garde sa touche, « stop » ne la lui vole pas
    events = _drain(eng)
    assert eng.audio.names() == ["r.wav"] and ("hotkey", "stop") not in events
    im._dispatch("f1")
    assert [e[1]["pad"] for e in _drain(eng) if e[0] == "played"] == [a["id"]]  # le premier bouton


def test_engine_says_once_when_an_output_stops(tmp_path, monkeypatch):
    sd = FakeSD([CABLE_IN, HEADSET], default_out=1)
    cfg, audio = _audio(tmp_path, monkeypatch, sd)
    cfg2, eng, now = _engine2(tmp_path, auto_restart_audio=False)  # relance tout seul : plus bas
    assert eng.check_outputs() == [] and _drain(eng) == []  # faux audio des tests : rien à dire
    eng.audio = audio
    assert eng.check_outputs() == [] and _drain(eng) == []
    audio.monitor.stream.active = False  # casque débranché
    assert eng.check_outputs() == ["monitor"] and eng.check_outputs() == ["monitor"]
    events = _drain(eng)
    assert events[0] == ("audio_problem", ["monitor"]) and len(events) == 2  # dit une seule fois
    assert "ton casque" in events[1][1] and "relance le son" in events[1][1]
    eng.cfg = cfg  # même dossier de sons que le faux matériel
    eng.restart_audio()
    events = _drain(eng)
    assert ("audio_problem", []) in events  # c'est reparti
    assert ("log", "Son relancé.") in events
    assert eng.check_outputs() == [] and _drain(eng) == []
    audio.stop()


def test_restart_audio_does_not_say_fixed_when_the_fake_mic_is_still_missing(tmp_path, monkeypatch):
    sd = FakeSD([HEADSET], default_out=0)
    cfg, audio = _audio(tmp_path, monkeypatch, sd)
    cfg2, eng, now = _engine2(tmp_path)
    eng.audio, eng.cfg = audio, cfg
    assert audio.error is None and audio.cable is None
    eng.restart_audio()
    logs = [text for kind, text in _drain(eng) if kind == "log"]
    assert logs == ["Son relancé, mais le faux micro est toujours introuvable."]
    audio.stop()


def test_a_stopped_mic_is_named_in_plain_words(tmp_path):
    """« mic » n'est pas une sortie : jamais « le son ne sort plus vers mic »."""
    import types

    cfg, eng, now = _engine2(tmp_path, auto_restart_audio=False)
    dead: list[str] = []
    eng.audio = types.SimpleNamespace(dead_outputs=lambda: list(dead))
    dead[:] = ["mic"]
    assert eng.check_outputs() == ["mic"]
    events = _drain(eng)
    assert events == [("audio_problem", ["mic"]), ("log", engine_mod.MIC_STOPPED)]
    assert "Ton micro" in engine_mod.MIC_STOPPED and "relance le son" in engine_mod.MIC_STOPPED
    dead[:] = ["monitor", "mic"]
    eng.check_outputs()
    logs = [text for kind, text in _drain(eng) if kind == "log"]
    assert len(logs) == 2 and "vers ton casque (" in logs[0] and logs[1] == engine_mod.MIC_STOPPED
    assert not [text for text in logs if "mic " in text or "mic)" in text]
    assert engine_mod.OUTPUT_LABELS["mic"] == "ton micro"
    assert "micro virtuel" not in engine_mod.NO_OUTPUT and "faux micro" in engine_mod.NO_OUTPUT


def test_restart_audio_says_what_is_still_broken(tmp_path):
    """« Son relancé. » seulement si tout marche ; sinon ce qui reste en panne (micro, casque)."""
    import types

    from wt_soundboard import audio as audio_mod

    cfg, eng, now = _engine2(tmp_path)
    eng.audio = types.SimpleNamespace(start=lambda: None, error=None, cable=object(),
                                      part_problems=[audio_mod.MIC_BLOCKED_TEXT])
    eng.restart_audio()
    logs = [text for kind, text in _drain(eng) if kind == "log"]
    assert logs == ["Son relancé, mais ton micro ne s'ouvre pas" + audio_mod.MIC_BLOCKED_TEXT[24:]]
    eng.audio.part_problems = [audio_mod.MIC_BLOCKED_TEXT, audio_mod.MONITOR_MISSING_TEXT]
    eng.restart_audio()
    (log_line,) = [text for kind, text in _drain(eng) if kind == "log"]
    assert log_line.startswith("Son relancé, mais ton micro") and log_line.endswith(
        audio_mod.MONITOR_MISSING_TEXT)
    eng.audio.part_problems = []
    eng.restart_audio()
    assert [text for kind, text in _drain(eng) if kind == "log"] == ["Son relancé."]


# ------------------------------------------------------------------ relance automatique du son
def _auto_engine(tmp_path, monkeypatch, devices, **settings):
    """Moteur avec le vrai son (faux matériel) ; les relances tout seul se font sur place."""
    sd = FakeSD(devices, default_out=next((i for i, d in enumerate(devices) if d == HEADSET), -1))
    cfg, audio = _audio(tmp_path, monkeypatch, sd, **settings)
    _cfg2, eng, now = _engine2(tmp_path)
    eng.audio, eng.cfg = audio, cfg
    eng.restart_settle = 0.0  # les faux flux ne tournent jamais
    eng._spawn = lambda work: work()
    starts: list[int] = []
    real_start = audio.start

    def counted_start():
        starts.append(1)
        real_start()

    audio.start = counted_start
    return sd, audio, eng, now, starts


def _dev(spec):
    """Un appareil comme FakeSD le range."""
    name, ins, outs = spec
    return {"name": name, "hostapi": 0, "max_input_channels": ins, "max_output_channels": outs,
            "default_samplerate": 48000.0}


def _recoveries(events):
    return [payload for kind, payload in events if kind == "audio_recovery"]


def test_sound_cut_by_windows_restarts_by_itself(tmp_path, monkeypatch):
    """Windows relance son service du son (réveil du PC) : les flux tombent ; l'appli attend un
    peu, relance toute seule et le dit en mots simples. Le joueur n'a rien à cliquer."""
    sd, audio, eng, now, starts = _auto_engine(tmp_path, monkeypatch, [CABLE_IN, HEADSET, MIC])
    old_cable = audio.cable
    assert audio.mic is not None and audio.monitor is not None
    for part in (audio.cable, audio.mic, audio.monitor):
        part.stream.active = False  # le service du son de Windows vient de redémarrer
    assert eng.check_outputs() == ["cable", "monitor"]
    events = _drain(eng)
    assert events[0] == ("audio_recovery", {"state": "trying", "text": engine_mod.AUTO_TRYING})
    assert events[1] == ("audio_problem", ["cable", "monitor"])  # même événement qu'avant
    logs = [text for kind, text in events if kind == "log"]
    assert logs and logs[0].endswith("Je relance le son tout seul…")
    assert not any("Rebranche" in text for text in logs)  # rien n'a été débranché
    assert eng.recovering
    assert not eng.recover_tick() and starts == []  # on laisse à l'appareil le temps de revenir
    now[0] += engine_mod.AUTO_RESTART_DELAYS[0]
    assert eng.recover_tick() and starts == [1]
    assert audio.cable is not old_cable and audio.cable.alive
    assert audio.mic is not None and audio.monitor is not None
    events = _drain(eng)
    assert ("audio_problem", []) in events
    assert ("log", engine_mod.AUTO_BACK) in events
    assert _recoveries(events) == [{"state": "back", "text": engine_mod.AUTO_BACK}]
    assert not eng.recovering
    assert eng.check_outputs() == [] and _drain(eng) == []
    now[0] += 100
    assert not eng.recover_tick() and starts == [1]  # une seule relance
    audio.stop()


def test_auto_restart_gives_up_after_a_few_tries(tmp_path, monkeypatch):
    """Le faux micro ne revient pas : des essais de plus en plus espacés, un nombre limité, puis
    le message avec le bouton. Pas de boucle sans fin."""
    sd, audio, eng, now, starts = _auto_engine(tmp_path, monkeypatch, [CABLE_IN, HEADSET])
    audio.cable.stream.active = False
    sd.devices.pop(0)  # VB-Cable a disparu pour de bon
    eng.check_outputs()
    _drain(eng)
    times, quiet = [], []
    for _ in range(2000):  # dix minutes de boucle du moteur, par pas de 0,5 s
        now[0] += 0.5
        gave_up = eng._gave_up
        if eng.recover_tick():
            (quiet if gave_up else times).append(now[0])
    assert len(times) == len(engine_mod.AUTO_RESTART_DELAYS)
    gaps = [b - a for a, b in zip(times, times[1:])]
    assert gaps == sorted(gaps) and gaps[-1] >= 30  # de plus en plus espacés
    # ensuite (rien ne part : un essai ne coupe rien), des essais muets, de plus en plus rares
    gaps = [b - a for a, b in zip(times[-1:] + quiet, quiet)]
    assert len(quiet) <= 6 and gaps == sorted(gaps) and gaps[0] >= engine_mod.AUTO_QUIET_FIRST
    events = _drain(eng)
    failed = [p for p in _recoveries(events) if p["state"] == "failed"]
    assert failed == [{"state": "failed", "text": engine_mod.AUTO_FAILED_CABLE}]
    assert ("log", engine_mod.AUTO_FAILED_CABLE) in events
    assert "⟳ Relancer le son" in engine_mod.AUTO_FAILED_CABLE
    assert not eng.recovering
    # une nouvelle coupure juste après : plus d'essai tout seul (le joueur clique)
    sd.devices.insert(0, _dev(CABLE_IN))
    eng.restart_audio()  # le joueur clique : il reprend la main, l'abandon est oublié
    assert ("audio_recovery", {"state": "stopped", "text": ""}) in _drain(eng)
    assert audio.cable is not None
    audio.cable.stream.active = False
    eng.check_outputs()
    assert _recoveries(_drain(eng))[0]["state"] == "trying"  # de nouveau tout seul
    audio.stop()


def test_sound_comes_back_by_itself_even_after_giving_up(tmp_path, monkeypatch):
    """Le service du son de Windows reste arrêté plus de 3 minutes : l'appli abandonne et le
    dit. Quand il revient, la liste des appareils de Windows n'a pas bougé (mesuré) : rien ne
    disait à l'appli de réessayer. Comme plus rien ne part, un essai ne coupe rien : elle
    réessaie sans rien dire, et le son repart sans clic."""
    sd, audio, eng, now, starts = _auto_engine(tmp_path, monkeypatch, [CABLE_IN, HEADSET])
    audio.cable.stream.active = False
    cable = sd.devices.pop(0)  # le service du son est arrêté : plus de faux micro
    eng.check_outputs()
    for _ in range(1000):
        now[0] += 0.5
        eng.recover_tick()
        if eng._gave_up:
            break
    events = _drain(eng)
    assert [p["state"] for p in _recoveries(events)] == ["trying", "failed"]
    n = len(starts)
    for _ in range(600):  # cinq minutes encore sans son : rien à dire
        now[0] += 0.5
        eng.recover_tick()
    assert 1 <= len(starts) - n <= 5 and _drain(eng) == []
    sd.devices.insert(0, cable)  # le service revient (la liste d'appareils n'a pas bougé)
    for _ in range(int(engine_mod.AUTO_QUIET_MAX / 0.5) + 2):
        now[0] += 0.5
        eng.recover_tick()
        if audio.cable is not None:
            break
    assert audio.cable is not None and audio.cable.alive
    events = _drain(eng)
    assert _recoveries(events) == [{"state": "back", "text": engine_mod.AUTO_BACK}]
    assert not eng._gave_up and eng._recover is None
    n = len(starts)
    now[0] += 3600
    assert not eng.recover_tick() and len(starts) == n  # reparti : plus aucun essai
    audio.stop()
    # le faux micro revient, mais pas le micro : les sons repartent, les essais muets
    # s'arrêtent (ils couperaient les sons), et le message dit ce qui manque encore
    sd, audio, eng, now, starts = _auto_engine(tmp_path / "c", monkeypatch,
                                               [CABLE_IN, HEADSET, MIC])
    assert audio.mic is not None
    audio.cable.stream.active = False
    cable, mic = sd.devices.pop(0), sd.devices.pop()
    eng.check_outputs()
    for _ in range(1000):
        now[0] += 0.5
        eng.recover_tick()
        if eng._gave_up:
            break
    _drain(eng)
    sd.devices.insert(0, cable)
    for _ in range(int(engine_mod.AUTO_QUIET_MAX / 0.5) + 2):
        now[0] += 0.5
        eng.recover_tick()
        if audio.cable is not None:
            break
    assert audio.cable is not None and audio.mic is None
    assert _recoveries(_drain(eng)) == [{"state": "failed", "text": engine_mod.AUTO_FAILED_MIC}]
    n = len(starts)
    for _ in range(2000):
        now[0] += 0.5
        eng.recover_tick()
    assert len(starts) == n and _drain(eng) == []
    audio.stop()
    # seul le casque manque (les sons partent) : pas d'essai muet, il couperait les sons
    sd, audio, eng, now, starts = _auto_engine(
        tmp_path / "b", monkeypatch, [CABLE_IN, HEADSET, MIC],
        monitor_device="Casque (Realtek(R) Audio) [MME]")
    audio.monitor.stream.active = False
    sd.devices[1] = _dev(("Autre chose", 0, 0))
    eng.check_outputs()
    for _ in range(2000):
        now[0] += 0.5
        eng.recover_tick()
    assert len(starts) == engine_mod.AUTO_MONITOR_TRIES
    audio.stop()


def test_quick_failures_share_the_same_tries(tmp_path, monkeypatch):
    """Un appareil qui se recoupe sans cesse juste après être reparti : les essais sont comptés
    ensemble, l'appli finit par abandonner."""
    sd, audio, eng, now, starts = _auto_engine(tmp_path, monkeypatch, [CABLE_IN, HEADSET])
    for _ in range(30):  # recoupé à chaque fois une demi-seconde après être reparti
        audio.cable.stream.active = False
        eng.check_outputs()
        before = len(starts)
        for _ in range(200):
            now[0] += 0.5
            eng.recover_tick()
            if len(starts) > before:
                break
    assert len(starts) == len(engine_mod.AUTO_RESTART_DELAYS)
    events = _drain(eng)
    states = [p["state"] for p in _recoveries(events)]
    assert states == ["trying", "back"] * len(engine_mod.AUTO_RESTART_DELAYS)
    # la coupure d'après : plus de relance tout seul, le message d'avant avec le bouton
    assert events[-2][0] == "audio_problem" and events[-2][1] == ["cable"]
    assert events[-1][0] == "log" and "Rebranche-le puis relance le son." in events[-1][1]
    audio.stop()


def test_lost_headset_alone_is_not_retried_forever(tmp_path, monkeypatch):
    """Seul le casque manque (les coéquipiers entendent tout) : deux essais, puis le message.
    Chaque essai coupe le son un instant : pas question d'en faire huit pour rien."""
    sd, audio, eng, now, starts = _auto_engine(
        tmp_path, monkeypatch, [CABLE_IN, HEADSET, MIC],
        monitor_device="Casque (Realtek(R) Audio) [MME]")
    assert audio.monitor is not None
    audio.monitor.stream.active = False
    sd.devices[1] = _dev(("Autre chose", 0, 0))  # casque débranché
    eng.check_outputs()
    for _ in range(400):
        now[0] += 0.5
        eng.recover_tick()
    assert len(starts) == engine_mod.AUTO_MONITOR_TRIES
    assert audio.cable is not None and audio.mic is not None  # sons et voix passent
    failed = [p for p in _recoveries(_drain(eng)) if p["state"] == "failed"]
    assert failed and failed[0]["text"] == engine_mod.AUTO_FAILED_MONITOR
    audio.stop()


def test_auto_restart_never_runs_with_the_players_restart(tmp_path, monkeypatch):
    """Le joueur clique « Relancer le son » : la relance automatique attend son tour (jamais
    deux en même temps), et celle du joueur attend la fin de l'automatique."""
    sd, audio, eng, now, starts = _auto_engine(tmp_path, monkeypatch, [CABLE_IN, HEADSET])
    audio.cable.stream.active = False
    eng.check_outputs()
    _drain(eng)
    now[0] += 5
    assert eng._restart_lock.acquire(blocking=False)  # une relance du joueur tourne
    try:
        assert eng.recover_tick()
        assert starts == []  # pas de deuxième relance pendant la sienne
        assert eng.recovering  # elle reste prévue…
        assert not eng.recover_tick()  # … un peu plus tard, sans compter d'essai
    finally:
        eng._restart_lock.release()
    now[0] += engine_mod.AUTO_BUSY_RETRY
    assert eng.recover_tick() and starts == [1]
    # pendant une relance automatique (lente), le clic du joueur attend, puis relance
    audio.cable.stream.active = False
    eng.check_outputs()
    gate, inside = threading.Event(), threading.Event()
    slow_start = audio.start

    def slow():
        inside.set()
        gate.wait(5)
        slow_start()

    audio.start = slow
    eng._spawn = eng._spawn_thread  # le vrai fil « wt-relance-son »
    now[0] += 60
    assert eng.recover_tick()
    assert inside.wait(5)
    clicked = threading.Thread(target=eng.restart_audio)
    clicked.start()
    time.sleep(0.1)
    assert len(starts) == 1 and clicked.is_alive()  # il attend son tour
    gate.set()
    clicked.join(5)
    eng._recover_thread.join(5)
    assert len(starts) == 3  # l'automatique, puis celle du joueur
    audio.stop()


def test_no_auto_restart_when_the_app_closes_or_when_turned_off(tmp_path, monkeypatch):
    sd, audio, eng, now, starts = _auto_engine(tmp_path, monkeypatch, [CABLE_IN, HEADSET])
    audio.cable.stream.active = False
    eng.check_outputs()
    _drain(eng)
    eng.stop()  # l'appli se ferme : la relance prévue n'a pas lieu
    now[0] += 60
    assert not eng.recover_tick() and starts == []
    eng.restart_audio()  # même un clic arrivé trop tard ne rouvre pas le son
    assert starts == [] and audio.cable is None
    # coupée dans les réglages : on prévient comme avant, sans rien relancer
    sd2, audio2, eng2, now2, starts2 = _auto_engine(
        tmp_path / "b", monkeypatch, [CABLE_IN, HEADSET], auto_restart_audio=False)
    audio2.cable.stream.active = False
    eng2.check_outputs()
    events = _drain(eng2)
    assert _recoveries(events) == [] and ("audio_problem", ["cable"]) in events
    assert any("relance le son" in text and "Rebranche" in text
               for kind, text in events if kind == "log")
    now2[0] += 60
    assert not eng2.recover_tick() and starts2 == []
    audio2.stop()


def test_plugged_device_is_taken_without_a_click(tmp_path, monkeypatch):
    """Un micro branché après le lancement : Windows le voit (liste d'appareils changée), l'appli
    relance le son pour le prendre. Rien ne manque : un appareil branché ne relance rien."""
    sd, audio, eng, now, starts = _auto_engine(tmp_path, monkeypatch, [CABLE_IN, HEADSET])
    assert audio.mic is None  # pas de micro
    sig = [("CABLE Input", "Casque"), ()]
    audio.device_signature = lambda: (tuple(sig[0]), tuple(sig[1]))
    eng.check_devices()
    now[0] += 10
    assert not eng.recover_tick()
    sd.devices.append(_dev(MIC))
    sig[1] = ("Microphone",)
    eng.check_devices()
    assert not eng.recover_tick()  # on laisse l'appareil finir d'arriver
    now[0] += engine_mod.DEVICE_SETTLE
    assert eng.recover_tick() and starts == [1]
    assert audio.mic is not None
    assert _recoveries(_drain(eng)) == [{"state": "back", "text": engine_mod.AUTO_DEVICE}]
    sig[0] = ("CABLE Input", "Casque", "Écran HDMI")  # tout marche déjà : rien à relancer
    eng.check_devices()
    now[0] += 10
    assert not eng.recover_tick() and starts == [1]
    # un appareil qui clignote sans cesse (pas un micro), alors qu'il manque le micro : une
    # seule relance pour lui (REGR-SON-2), elle n'a rien réparé
    sd.devices.pop()
    eng.restart_audio()
    assert audio.mic is None
    for i in range(40):
        sig[1] = ("Microphone",) if i % 2 else ()
        eng.check_devices()
        now[0] += 3
        eng.recover_tick()
    assert len(starts) == 3  # (le 1er branchement, le clic, puis une seule relance)
    # des appareils chaque fois différents : relances limitées quand même
    for i in range(40):
        sig[1] = (f"Appareil {i}",) if i % 2 else ()
        eng.check_devices()
        now[0] += 3
        eng.recover_tick()
    assert len(starts) == 1 + engine_mod.DEVICE_TRIES  # (le clic, puis 5 relances en 10 min)
    audio.stop()


def test_unplugging_a_device_does_not_cut_the_sound(tmp_path, monkeypatch):
    """Un appareil retiré (webcam, écran HDMI qui s'éteint, autre casque) ne peut pas faire
    revenir ce qui manque : pas de relance (elle couperait le son pour rien). Un appareil
    branché, lui, est pris."""
    sd, audio, eng, now, starts = _auto_engine(tmp_path, monkeypatch, [CABLE_IN, HEADSET])
    assert audio.mic is None  # pas de micro : il « manque » tout le temps
    sig = [("CABLE Input", "Casque", "Écran HDMI"), ("Webcam",)]
    audio.device_signature = lambda: (tuple(sig[0]), tuple(sig[1]))
    eng.check_devices()
    for outs, ins in ((("CABLE Input", "Casque"), ("Webcam",)),  # écran éteint
                      (("CABLE Input", "Casque"), ())):  # webcam débranchée
        sig[:] = [outs, ins]
        eng.check_devices()
        now[0] += 3
        assert not eng.recover_tick()
    assert starts == []
    sig[1] = ("Webcam",)  # rebranchée : peut-être un micro, on la prend
    eng.check_devices()
    now[0] += engine_mod.DEVICE_SETTLE
    assert eng.recover_tick() and starts == [1]
    audio.stop()


def test_lost_headset_or_mic_message_says_the_sounds_still_go(tmp_path, monkeypatch):
    """Abandon alors que seul le casque (ou le micro) manque : le faux micro marche, les
    coéquipiers entendent les sons. Le dire, au lieu de « le son ne repart pas »."""
    sd, audio, eng, now, starts = _auto_engine(
        tmp_path, monkeypatch, [CABLE_IN, HEADSET, MIC],
        monitor_device="Casque (Realtek(R) Audio) [MME]")
    audio.monitor.stream.active = False
    sd.devices[1] = _dev(("Autre chose", 0, 0))  # casque débranché
    eng.check_outputs()
    for _ in range(400):
        now[0] += 0.5
        eng.recover_tick()
    failed = [p["text"] for p in _recoveries(_drain(eng)) if p["state"] == "failed"]
    assert failed == [engine_mod.AUTO_FAILED_MONITOR]
    assert "coéquipiers entendent toujours les sons" in failed[0]
    assert "ne repart pas" not in failed[0] and "⟳ Relancer le son" in failed[0]
    audio.stop()
    # le micro seul
    sd, audio, eng, now, starts = _auto_engine(tmp_path / "b", monkeypatch,
                                               [CABLE_IN, HEADSET, MIC])
    assert audio.mic is not None
    audio.mic.stream.active = False
    sd.devices.pop()  # micro débranché
    assert eng.check_outputs() == ["mic"]
    for _ in range(2000):
        now[0] += 0.5
        eng.recover_tick()
    failed = [p["text"] for p in _recoveries(_drain(eng)) if p["state"] == "failed"]
    assert failed == [engine_mod.AUTO_FAILED_MIC]
    assert "les sons partent, mais pas ta voix" in failed[0]
    assert "ne repart pas" not in failed[0] and "⟳ Relancer le son" in failed[0]
    audio.stop()
    assert "ne repart pas tout seul" in engine_mod.AUTO_FAILED_CABLE  # là, plus rien ne part


def test_a_restarted_stream_that_never_runs_is_not_called_fixed(tmp_path, monkeypatch):
    """Relancé pendant que Windows redémarre son service : le flux s'ouvre mais ne tourne
    jamais. Ce n'est pas « reparti » : on réessaie."""
    sd, audio, eng, now, starts = _auto_engine(tmp_path, monkeypatch, [CABLE_IN, HEADSET])
    eng.restart_settle = 0.1
    r = {"want": {"cable", "monitor"}, "tries": 1, "next": None}
    assert eng._still_missing(r) == {"cable", "monitor"}  # aucun rappel audio encore
    audio.cable.last_callback = audio.monitor.last_callback = time.monotonic()
    assert eng._still_missing(r) == set()
    audio.stop()


def _run(eng, now, seconds, step=0.5, starts=None, every=None):
    """Fait tourner la boucle du moteur ``seconds`` secondes (horloge de l'essai)."""
    for i in range(int(seconds / step)):
        now[0] += step
        if every is not None:
            every(i * step)
        eng.recover_tick()


def test_headset_alone_comes_back_without_fake_mic(tmp_path, monkeypatch):
    """REGR-SON-1 : pas encore de faux micro (VB-Cable pas installé), le joueur se sert de
    l'appli au casque. Le casque décroche une fois et revient : UNE relance, « c'est reparti »,
    puis plus rien. Avant : 8 relances en 3 min (chacune coupait le casque), un faux « redémarre
    le PC », puis une relance cachée toutes les 5 min, sans fin."""
    sd, audio, eng, now, starts = _auto_engine(tmp_path, monkeypatch, [HEADSET])
    assert audio.cable is None and audio.monitor is not None
    audio.monitor.stream.active = False  # le flux tombe ; le casque, lui, est toujours là
    assert eng.check_outputs() == ["monitor"]
    _run(eng, now, 3600)
    assert starts == [1]
    events = _drain(eng)
    assert _recoveries(events) == [{"state": "trying", "text": engine_mod.AUTO_TRYING},
                                   {"state": "back", "text": engine_mod.AUTO_BACK}]
    assert not any("redémarre le PC" in str(p) for _k, p in events)
    assert audio.monitor is not None and audio.monitor.alive and audio.cable is None
    assert not eng.recovering and eng._recover is None
    audio.stop()


def test_headset_alone_that_stays_away_is_retried_quietly(tmp_path, monkeypatch):
    """Pas de faux micro, et le casque ne revient pas : plus aucun son ne sort nulle part, donc
    un essai ne coupe rien. Le message parle du casque (pas de « redémarre le PC », pas de
    « tes coéquipiers entendent ») ; des essais muets reprennent le casque quand il revient."""
    sd, audio, eng, now, starts = _auto_engine(tmp_path, monkeypatch, [HEADSET])
    audio.monitor.stream.active = False
    headset = sd.devices.pop(0)  # débranché pour de bon
    sd.default.device[1] = -1
    eng.check_outputs()
    _run(eng, now, 600)
    assert len(starts) > len(engine_mod.AUTO_RESTART_DELAYS)  # essais muets après l'abandon
    events = _drain(eng)
    failed = [p["text"] for p in _recoveries(events) if p["state"] == "failed"]
    assert failed == [engine_mod.AUTO_FAILED_HEADSET]
    assert "⟳ Relancer le son" in failed[0] and "redémarre" not in failed[0]
    assert "coéquipiers" not in failed[0]
    sd.devices.insert(0, headset)
    sd.default.device[1] = 0
    _run(eng, now, engine_mod.AUTO_QUIET_MAX + 1)
    assert audio.monitor is not None and audio.monitor.alive
    assert _recoveries(_drain(eng)) == [{"state": "back", "text": engine_mod.AUTO_BACK}]
    n = len(starts)
    _run(eng, now, 3600)
    assert len(starts) == n  # reparti : plus d'essai
    audio.stop()


def test_lost_fake_mic_with_working_headset_is_not_retried_forever(tmp_path, monkeypatch):
    """REGR-SON-1 : le faux micro disparaît, le casque marche encore. Après l'abandon, plus
    d'essai muet toutes les 5 min (chacun coupait le casque et une écoute en cours). Le message
    dit que le joueur entend encore les sons, mais plus ses coéquipiers."""
    sd, audio, eng, now, starts = _auto_engine(tmp_path, monkeypatch, [CABLE_IN, HEADSET, MIC])
    audio.cable.stream.active = False
    sd.devices[0] = _dev(("Autre chose", 0, 0))  # VB-Cable retiré
    eng.check_outputs()
    _run(eng, now, 3600)
    assert len(starts) == len(engine_mod.AUTO_RESTART_DELAYS)
    assert audio.cable is None and audio.monitor is not None
    failed = [p["text"] for p in _recoveries(_drain(eng)) if p["state"] == "failed"]
    assert failed == [engine_mod.AUTO_FAILED_CABLE_ONLY]
    assert "casque" in failed[0] and "coéquipiers" in failed[0]
    assert "⟳ Relancer le son" in failed[0]
    audio.stop()


def _cable_only_engine(tmp_path, monkeypatch):
    """L'état de la machine d'essai Windows : la sortie de Windows EST le faux micro (donc pas
    de casque), pas de vrai micro. Il manque le micro et le casque."""
    sd = FakeSD([CABLE_IN], default_out=0)
    cfg, audio = _audio(tmp_path, monkeypatch, sd)
    _cfg2, eng, now = _engine2(tmp_path)
    eng.audio, eng.cfg = audio, cfg
    eng.restart_settle = 0.0
    eng._spawn = lambda work: work()
    starts: list[int] = []
    real_start = audio.start
    audio.start = lambda: (starts.append(1), real_start())[1]
    assert eng._missing_parts() == {"mic", "monitor"}
    return sd, audio, eng, now, starts


def test_plugged_device_that_fixes_nothing_restarts_once(tmp_path, monkeypatch):
    """REGR-SON-2 : il manque déjà le micro et le casque. Un écran HDMI qui s'éteint et se
    rallume toutes les 2 min ne relance le son qu'une fois (avant : 30 fois par heure, un clic
    et ~0,7 s de silence pour les coéquipiers à chaque fois, sans un mot)."""
    sd, audio, eng, now, starts = _cable_only_engine(tmp_path, monkeypatch)
    sig = [("CABLE Input",), ("CABLE Output",)]
    audio.device_signature = lambda: (tuple(sig[0]), tuple(sig[1]))
    eng.check_devices()
    hdmi = [False]

    def blink(t):
        if t % 60 == 0 and t > 0:
            hdmi[0] = not hdmi[0]
            sig[0] = ("CABLE Input", "Écran HDMI") if hdmi[0] else ("CABLE Input",)
        if t % 2 == 0:
            eng.check_devices()

    _run(eng, now, 3600, every=blink)
    assert starts == [1]
    assert eng._missing_parts() == {"mic", "monitor"}
    assert [k for k, _p in _drain(eng) if k in ("audio_recovery", "log")] == []
    # un AUTRE appareil (un casque USB, cette fois) : on essaie, il peut réparer
    sd.devices.append(_dev(("Casque USB", 0, 2)))
    sd.default.device[1] = 1
    sig[0] = ("CABLE Input", "Casque USB")
    eng.check_devices()
    now[0] += engine_mod.DEVICE_SETTLE
    assert eng.recover_tick() and len(starts) == 2
    assert audio.monitor is not None
    assert ("log", engine_mod.AUTO_DEVICE) in _drain(eng)  # le casque est pris : on le dit
    audio.stop()


def test_plugged_device_waits_for_the_sound_to_end(tmp_path, monkeypatch):
    """REGR-SON-2 : pas de relance « appareil branché » pendant un son, une écoute ou pendant
    que le joueur parle (elle coupe tout) : elle attend, puis se fait."""
    sd, audio, eng, now, starts = _cable_only_engine(tmp_path, monkeypatch)
    sig = [("CABLE Input",), ("CABLE Output",)]
    audio.device_signature = lambda: (tuple(sig[0]), tuple(sig[1]))
    eng.check_devices()
    rate = audio.cable.samplerate
    assert audio.play_array(np.full(rate * 60, 0.2, np.float32), rate) > 0  # une musique
    sig[0] = ("CABLE Input", "Casque USB")
    eng.check_devices()
    _run(eng, now, 30)
    assert starts == []  # la musique joue : pas de coupure
    audio.stop_sounds()
    talking = [True]
    monkeypatch.setattr(type(audio), "voice_talking", property(lambda self: talking[0]))
    _run(eng, now, 30)
    assert starts == []  # le joueur parle
    talking[0] = False
    audio._preview = types.SimpleNamespace(busy=True)
    _run(eng, now, 30)
    assert starts == []  # une écoute dans l'éditeur
    audio._preview = None
    now[0] += 0.5
    assert eng.recover_tick() and starts == [1]  # tout est calme : la relance se fait
    audio.stop()


def _slow_restart(audio, gate, inside):
    """``audio.start`` qui ferme les sorties puis attend ``gate`` avant de les rouvrir (comme
    une relance sous Windows, en plus lent)."""
    real_start = audio.start

    def slow():
        audio.stop()
        inside.set()
        gate.wait(5)
        real_start()

    audio.start = slow


def test_a_shot_during_a_restart_waits_for_the_sound(tmp_path, monkeypatch):
    """REGR-SON-3 : un tir pendant une relance automatique attend que le faux micro soit
    rouvert (au plus ``RESTART_WAIT``), puis part. Avant : pas de son, et « ni le faux micro ni
    ton casque ne marchent » au journal."""
    sd, audio, eng, now, starts = _auto_engine(tmp_path, monkeypatch, [CABLE_IN, HEADSET])
    gate, inside = threading.Event(), threading.Event()
    _slow_restart(audio, gate, inside)
    worker = threading.Thread(target=eng.restart_audio)
    worker.start()
    assert inside.wait(5) and audio.cable is None
    threading.Timer(0.2, gate.set).start()
    t0 = time.monotonic()
    assert eng.trigger("reload", force=True, source="essai")
    assert 0.1 < time.monotonic() - t0 < engine_mod.RESTART_WAIT + 0.5
    worker.join(5)
    assert audio.cable is not None and audio.cable.busy  # le son est dans le faux micro
    logs = [p for k, p in _drain(eng) if k == "log"]
    assert engine_mod.NO_OUTPUT not in logs
    audio.stop()


def test_a_pad_pressed_during_a_restart_plays_and_stays_stoppable(tmp_path, monkeypatch):
    """REGR-SON-3 : un bouton appuyé pendant une relance attend la fin de la relance, puis
    part. Il reste « en cours » : le rappui l'arrête (la relance ne l'oublie pas juste après
    l'avoir laissé partir, sinon le rappui le relancerait par-dessus)."""
    sd, audio, eng, now, starts = _auto_engine(tmp_path, monkeypatch, [CABLE_IN, HEADSET])
    _write_wav(eng.cfg.pads_path / "rire.wav", seconds=3, rate=48000)
    rire = eng.cfg.add_pad("Rire", "pads/rire.wav", "f14")
    gate, inside = threading.Event(), threading.Event()
    _slow_restart(audio, gate, inside)
    ready = eng._audio_ready

    class SlowReady:  # la relance rend la main, puis traîne un peu : le bouton part entre-temps
        def __getattr__(self, name):
            return getattr(ready, name)

        def set(self):
            ready.set()
            time.sleep(0.3)

    eng._audio_ready = SlowReady()
    worker = threading.Thread(target=eng.restart_audio)
    worker.start()
    assert inside.wait(5)
    threading.Timer(0.1, gate.set).start()
    assert eng.press_pad(rire["id"]) == "played"
    worker.join(5)
    assert audio.cable is not None and audio.cable.busy
    assert eng.pad_playing(rire["id"])
    assert eng.press_pad(rire["id"]) == "stopped"
    audio.stop()


def test_a_shot_during_a_long_restart_is_not_called_a_breakdown(tmp_path, monkeypatch):
    """REGR-SON-3 : la relance dure plus que ``RESTART_WAIT`` : le tir n'a pas de son, et le
    journal dit que le son redémarrait (pas une panne du faux micro et du casque)."""
    monkeypatch.setattr(engine_mod, "RESTART_WAIT", 0.1)
    sd, audio, eng, now, starts = _auto_engine(tmp_path, monkeypatch, [CABLE_IN, HEADSET])
    _write_wav(eng.cfg.pads_path / "rire.wav")
    rire = eng.cfg.add_pad("Rire", "pads/rire.wav", "f14")
    gate, inside = threading.Event(), threading.Event()
    _slow_restart(audio, gate, inside)
    worker = threading.Thread(target=eng.restart_audio)
    worker.start()
    try:
        assert inside.wait(5)
        assert not eng.trigger("reload", force=True, source="essai")
        assert not eng.play_pad(rire["id"])
    finally:
        gate.set()
        worker.join(5)
    logs = [p for k, p in _drain(eng) if k == "log"]
    assert engine_mod.NO_OUTPUT_RESTARTING in logs
    assert engine_mod.PAD_RESTARTING.format(label="Rire") in logs
    assert engine_mod.NO_OUTPUT not in logs and not any("ni faux micro" in t for t in logs)
    assert not eng._no_output_said
    # une vraie panne, elle, est toujours dite
    audio.stop()
    assert not eng.trigger("reload", force=True, source="essai")
    assert ("log", engine_mod.NO_OUTPUT) in _drain(eng)


def test_pressing_again_stops_only_this_pad_without_one_at_a_time(tmp_path, monkeypatch):
    """REGR-EDITEUR-BOUTONS-3 : « un son à la fois » décoché, une musique (bouton 1) et un
    rire (bouton 2) par-dessus. Rappuyer sur le rire n'arrête QUE le rire : la musique continue,
    la touche pour parler reste tenue. Avec « un son à la fois », le rappui coupe tout."""
    sd, audio, eng, now, starts = _auto_engine(tmp_path, monkeypatch, [CABLE_IN, HEADSET],
                                               one_at_a_time=False, ptt_key="v")
    eng.ptt = FakePTT()
    cfg = eng.cfg
    _write_wav(cfg.pads_path / "musique.wav", seconds=20, rate=48000)
    _write_wav(cfg.pads_path / "rire.wav", seconds=2, rate=48000)
    music = cfg.add_pad("Musique", "pads/musique.wav", "f13")
    rire = cfg.add_pad("Rire", "pads/rire.wav", "f14")
    assert eng.press_pad(music["id"]) == "played"
    assert eng.press_pad(rire["id"]) == "played"
    _drain(eng)
    now[0] += 0.5
    assert eng.press_pad(rire["id"]) == "stopped"
    assert _drain(eng) == [("pad_stopped", {"pad": rire["id"], "label": "Rire", "all": False})]
    for mixer in (audio.cable, audio.monitor):
        playing = [v[5] for v in mixer._voices if v[4] is None]
        assert playing == [music["id"]]  # la musique continue, le rire finit en fondu
    assert audio.busy and eng.pad_playing(music["id"]) and not eng.pad_playing(rire["id"])
    assert eng.ptt.held == "v"  # la musique part toujours dans le micro
    assert eng.press_pad(rire["id"]) == "played"  # le rire repart
    assert eng.press_pad(music["id"]) == "stopped"  # puis la musique seule s'arrête
    assert eng.pad_playing(rire["id"]) and eng.ptt.held == "v"
    assert eng.press_pad(rire["id"]) == "stopped"  # plus rien ne joue : la touche est lâchée
    assert not audio.busy and eng.ptt.held is None and eng._playing == ("", 0.0)
    # « un son à la fois » : un seul son joue, le rappui coupe tout, comme avant
    cfg["one_at_a_time"] = True
    assert eng.press_pad(music["id"]) == "played"
    now[0] += 0.5
    assert eng.press_pad(music["id"]) == "stopped"
    assert not audio.busy and eng.ptt.held is None
    assert _drain(eng)[-1] == ("pad_stopped", {"pad": music["id"], "label": "Musique",
                                               "all": True})
    audio.stop()


# ------------------------------------------------------------------ API du jeu, bataille
class FakeApi:
    """Faux jeu sur le port 8111 : répond ``answer`` après ``delay`` secondes."""

    def __init__(self, answer=None, delay=0.0):
        self.answer = answer or wt_api.unreachable()
        self.delay = delay
        self.calls: list[float] = []

    def poll(self):
        self.calls.append(time.monotonic())
        if self.delay:
            time.sleep(self.delay)
        return dict(self.answer)


def _vehicle(nation="germany", vtype="germ_tiger", army="tank", in_vehicle=True):
    return {"reachable": True, "in_vehicle": in_vehicle, "type": vtype, "nation": nation,
            "army": army}


def _wait(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while not cond() and time.monotonic() < end:
        time.sleep(0.005)
    return cond()


def _threaded_engine(tmp_path, monkeypatch, api, **settings):
    """Vrai fil du moteur, sans écran, avec un faux jeu sur le port 8111."""
    cfg, eng = _engine(tmp_path)
    cfg.data.update({"reload_mode": "fire_key", "fire_delay": 0.0, "cooldown": 0.0, "scan_fps": 60,
                     "nation_mode": "manual", "manual_nation": "uk", "battle_detect": "auto"})
    cfg.data.update(settings)
    eng.audio = RichAudio()
    eng.api = api
    _write_wav(tmp_path / "sounds" / "uk" / "reload" / "r.wav")
    monkeypatch.setattr(engine_mod.screen, "ScreenGrabber",
                        lambda index: (_ for _ in ()).throw(RuntimeError("pas d'écran")))
    monkeypatch.setattr(engine_mod.gamestate, "front_title", lambda: None)  # comme hors Windows
    monkeypatch.setattr(engine_mod.gamestate, "cursor_visible", lambda: None)
    return cfg, eng


def test_wt_api_reads_the_kind_of_vehicle(monkeypatch):
    api = wt_api.WTApi()
    answers = {"tank": {"valid": True, "type": "tankModels/germ_pzkpfw_VI_ausf_h1_tiger",
                        "army": "tank"},
               "air": {"valid": True, "type": "il_2_1941", "army": "air"},
               "hangar": {"valid": False, "type": "germ_tiger", "army": "tank"}}
    for name, data in answers.items():
        monkeypatch.setattr(api, "_get", lambda path, data=data: data)
        status = api.poll()
        assert status["reachable"] is True, name
        if name == "tank":
            assert status == {"reachable": True, "in_vehicle": True, "nation": "germany",
                              "type": "tankModels/germ_pzkpfw_VI_ausf_h1_tiger", "army": "tank"}
        elif name == "air":  # Il-2 : pas Israël ; en avion, la nation n'est jamais déduite
            assert status["in_vehicle"] and status["army"] == "air" and status["nation"] is None
        else:
            assert not status["in_vehicle"] and status["nation"] is None and status["army"] is None
    for broken in (None, [], "texte"):
        monkeypatch.setattr(api, "_get", lambda path, broken=broken: broken)
        assert api.poll() == wt_api.unreachable()


def test_wt_api_needs_no_secure_connection(monkeypatch):
    """LONGUE-PARTIE-1 : l'API du jeu est en http sur ce PC. Son ouvreur ne prépare plus de
    connexion sûre (https : ~0,15 s de calcul qui bloque Python, juste avant le son), mais lit
    toujours la réponse du jeu, sans passer par un proxy."""
    import http.server
    import ssl
    import threading
    import urllib.request

    made = []
    real = ssl.create_default_context
    monkeypatch.setattr(ssl, "create_default_context", lambda *a, **k: made.append(1) or real(*a, **k))
    monkeypatch.setattr(urllib.request.HTTPSHandler, "__init__",
                        lambda *a, **k: made.append(2) or None)
    api = wt_api.WTApi()
    assert made == []
    assert not any(isinstance(h, urllib.request.HTTPSHandler) for h in api._opener.handlers)
    assert not any(isinstance(h, urllib.request.ProxyHandler) and h.proxies
                   for h in api._opener.handlers)
    # un proxy réglé dans Windows (ou l'environnement) n'est jamais utilisé pour le jeu
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")

    class Game(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = b'{"valid": true, "type": "tankModels/us_m4a1_sherman", "army": "tank"}'
            self.send_response(200 if self.path == "/indicators" else 404)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_a):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Game)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        api = wt_api.WTApi(f"http://127.0.0.1:{server.server_port}", timeout=2.0)
        status = api.poll()
        assert status["reachable"] and status["nation"] == "usa" and status["army"] == "tank"
        assert api._get("/rien") is None  # une erreur du jeu (404) : pas de réponse, pas d'erreur
    finally:
        server.shutdown()
        server.server_close()
    assert made == []


def test_a_slow_game_api_never_delays_the_fire_sound(tmp_path, monkeypatch):
    """Sans le jeu sur ce PC, l'API met jusqu'à 0,3 s à ne pas répondre : le tir n'attend pas."""
    api = FakeApi(delay=0.5)
    cfg, eng = _threaded_engine(tmp_path, monkeypatch, api, nation_mode="auto",
                                fire_delay=0.1, one_at_a_time=False)
    eng.nation = "uk"
    heard: list[float] = []
    real_play = eng.audio.play_file

    def play(path, **kw):
        heard.append(time.monotonic())
        return real_play(path, **kw)

    eng.audio.play_file = play
    eng.start()
    delays = []
    try:
        assert _wait(lambda: len(api.calls) >= 1)
        for _ in range(6):  # 6 tirs sur 1,8 s : au moins un tombe pendant une question au jeu
            before = len(heard)
            shot = time.monotonic()
            eng.on_fire()
            assert _wait(lambda: len(heard) > before, 3)
            delays.append(heard[-1] - shot)
            time.sleep(0.3 - (time.monotonic() - shot) % 0.3)
        threads = {t.name for t in threading.enumerate()}
        assert "wt-api" in threads and "wt-engine" in threads
    finally:
        eng.stop()
    assert max(delays) < 0.1 + 0.15, delays
    assert not eng._api_thread.is_alive() and not eng._thread.is_alive()


def test_game_api_is_asked_less_often_when_it_never_answers(tmp_path, monkeypatch):
    monkeypatch.setattr(engine_mod, "API_EVERY", 0.02)
    monkeypatch.setattr(engine_mod, "API_SLOW_EVERY", 30.0)
    api = FakeApi()
    cfg, eng = _threaded_engine(tmp_path, monkeypatch, api)
    eng.start()
    try:
        assert _wait(lambda: len(api.calls) >= engine_mod.API_FAILS_BEFORE_SLOW)
        time.sleep(0.3)
        assert len(api.calls) == engine_mod.API_FAILS_BEFORE_SLOW  # puis on attend 30 s
        cfg["nation_mode"] = "auto"  # le joueur repasse en Auto : on redemande tout de suite
        assert _wait(lambda: len(api.calls) == engine_mod.API_FAILS_BEFORE_SLOW + 1, 2)
        assert not eng.api_ever_answered
        api.answer = _vehicle()
        assert _wait(lambda: eng.nation == "germany") and eng.api_ever_answered
        calls = len(api.calls)
        time.sleep(0.3)
        assert len(api.calls) > calls + 3  # le jeu répond : on lui redemande souvent
        started = time.monotonic()
    finally:
        eng.stop()
    assert time.monotonic() - started < 1.0  # l'arrêt n'attend pas la prochaine question
    assert not eng._api_thread.is_alive()


def test_choosing_a_flag_keeps_following_the_game_for_the_battle(tmp_path, monkeypatch):
    """Nation choisie à la main (drapeau, F10) : l'API dit toujours si on est en bataille."""
    monkeypatch.setattr(engine_mod, "API_EVERY", 0.02)
    api = FakeApi(_vehicle(in_vehicle=False, vtype=None, nation=None, army=None))
    cfg, eng = _threaded_engine(tmp_path, monkeypatch, api)  # nation choisie : uk
    eng.start()
    try:
        assert _wait(lambda: eng.battle_reason == "API du jeu" and not eng.in_battle)
        api.answer = _vehicle()  # il entre en bataille (char allemand)
        assert _wait(lambda: eng.in_battle)
        assert eng.nation == "uk" and eng.nation_source == "manuel"  # la nation reste la sienne
        eng.on_fire()
        assert _wait(lambda: eng.audio.names() == ["r.wav"])
        api.answer = wt_api.unreachable()  # il quitte le jeu : plus de « en bataille » figé
        assert _wait(lambda: eng.battle_reason != "API du jeu")
    finally:
        eng.stop()


def test_no_tank_sound_and_no_nation_in_a_plane(tmp_path, monkeypatch):
    monkeypatch.setattr(engine_mod, "API_EVERY", 0.02)
    api = FakeApi(_vehicle(nation="israel", vtype="il_2_1941", army="air"))
    cfg, eng = _threaded_engine(tmp_path, monkeypatch, api, nation_mode="auto")
    eng.start()
    try:
        assert _wait(lambda: eng.battle_reason == engine_mod.IN_PLANE)
        eng.on_fire()
        time.sleep(0.2)
        assert not eng.in_battle and eng.audio.played == [] and eng.nation is None
        api.answer = _vehicle(nation="uk", vtype="uk_a_22f_churchill_vii")  # retour en char
        assert _wait(lambda: eng.nation == "uk" and eng.in_battle)
    finally:
        eng.stop()


@pytest.mark.parametrize("detect,api,title,cursor,expected", [
    # l'API dit « dans un véhicule », mais le joueur est dans Discord / dans l'appli
    ("auto", _vehicle(), "Discord", True, (False, "le jeu n'est pas au premier plan")),
    ("auto", _vehicle(), "", True, (False, "le jeu n'est pas au premier plan")),
    ("auto", _vehicle(), "War Thunder", False, (True, "API du jeu")),
    ("auto", _vehicle(), None, None, (True, "API du jeu")),  # hors Windows : on ne bloque rien
    ("auto", _vehicle(in_vehicle=False), "War Thunder", False, (False, "API du jeu")),
    ("auto", _vehicle(army="air"), "War Thunder", False, (False, "en avion ou en hélicoptère")),
    ("auto", _vehicle(army="ship"), "War Thunder", False, (True, "API du jeu")),  # seul « air » coupe
    # case « jouer seulement en bataille » décochée : toujours rien hors du jeu
    ("off", wt_api.unreachable(), "Discord", True, (False, "le jeu n'est pas au premier plan")),
    ("off", wt_api.unreachable(), "War Thunder", True, (True, "vérification désactivée")),
    ("off", wt_api.unreachable(), None, None, (True, "vérification désactivée")),
    # … et jamais de son de char en avion, même case décochée
    ("off", _vehicle(army="air"), "War Thunder", False, (False, "en avion ou en hélicoptère")),
    ("off", _vehicle(army="air", in_vehicle=False), "War Thunder", False,
     (True, "vérification désactivée")),
    # sans API (GeForce Now) : souris
    ("auto", wt_api.unreachable(), "War Thunder on GeForce NOW", False,
     (True, "souris cachée (en bataille)")),
    ("auto", wt_api.unreachable(), "Hell Let Loose on GeForce NOW", False,
     (False, "le jeu n'est pas au premier plan")),
    ("auto", wt_api.unreachable(), None, None, (True, "non vérifié")),
])
def test_sounds_only_go_when_the_game_is_in_front(tmp_path, monkeypatch, detect, api, title,
                                                  cursor, expected):
    cfg, eng = _engine(tmp_path)
    cfg["battle_detect"] = detect
    eng.api_status = api
    monkeypatch.setattr(engine_mod.gamestate, "front_title", lambda: title)
    monkeypatch.setattr(engine_mod.gamestate, "cursor_visible", lambda: cursor)
    eng._update_battle(None)
    assert (eng.in_battle, eng.battle_reason) == expected
    assert eng.gfn_seen is ("GeForce NOW" in (title or ""))


def test_foreground_title_never_asks_our_own_window(monkeypatch):
    """Lire le titre d'une fenêtre de l'appli attendrait l'interface (bloqué 1,3 s mesuré)."""
    import os

    class FakeUser32:
        hwnd = 42

        def GetForegroundWindow(self):  # noqa: N802
            return self.hwnd

    asked: list[int] = []
    owner = {"pid": os.getpid()}
    monkeypatch.setattr(gamestate, "_user32", FakeUser32())
    monkeypatch.setattr(gamestate, "_window_pid", lambda hwnd: owner["pid"])
    monkeypatch.setattr(gamestate, "_window_text", lambda hwnd: asked.append(hwnd) or "War Thunder")
    assert gamestate.front_title() == "" and asked == []  # l'appli : titre jamais lu
    assert gamestate.game_in_front() is False and gamestate.foreground_title() == ""
    owner["pid"] = os.getpid() + 1
    assert gamestate.front_title() == "War Thunder" and asked == [42]
    assert gamestate.game_in_front() is True
    FakeUser32.hwnd = 0  # aucune fenêtre devant à cet instant : on ne sait pas
    assert gamestate.front_title() is None and gamestate.game_in_front() is None
    monkeypatch.setattr(gamestate, "_user32", None)  # hors Windows
    assert gamestate.front_title() is None and gamestate.foreground_title() == ""
    assert gamestate.is_game_title("War Thunder - In battle")
    assert not gamestate.is_game_title("Hell Let Loose on GeForce NOW")
    assert gamestate.is_gfn_title("GeForce NOW") and not gamestate.is_gfn_title("War Thunder")


def test_a_shot_without_sound_says_why_at_most_every_20_seconds(tmp_path):
    cfg, eng, now = _engine2(tmp_path, cooldown=5.0)
    eng.in_battle, eng.battle_reason = False, "souris visible (hangar / menu)"
    now[0] = 100.0
    eng.on_fire()
    eng.battle_reason = "le jeu n'est pas au premier plan"  # le joueur est déjà revenu dans l'appli
    eng.poll_timers()
    assert eng.audio.played == []
    why = "la souris était visible, l'appli t'a cru au hangar ou dans un menu"
    assert _drain(eng) == [("log", f"Tir entendu, mais pas de son : {why}.")]
    assert eng.last_refusal.why == why and eng.last_refusal.time <= time.time()
    _shoot(eng, now, 110.0)  # encore un : noté, mais pas redit dans le journal
    assert _drain(eng) == [] and eng.last_refusal.why == REFUSAL_WHY_NOT_IN_FRONT
    cfg["enabled"] = False  # en pause (F9)
    _shoot(eng, now, 120.5)
    assert _drain(eng) == [("log", "Tir entendu, mais pas de son : tu avais mis les sons "
                                   "automatiques en pause (appuie sur F9 pour les remettre).")]
    # le délai entre deux sons, un essai, un raccourci : voulus, rien à dire
    cfg["enabled"] = True
    eng.in_battle = True
    _shoot(eng, now, 200.0)
    _shoot(eng, now, 201.0)
    assert eng.trigger("reload", force=True, source="test")
    eng.in_battle = False
    assert not eng.trigger("reload", source="raccourci")
    assert [e for e in _drain(eng) if e[0] == "log"] == []
    assert eng.audio.names() == ["r.wav", "r.wav"]


REFUSAL_WHY_NOT_IN_FRONT = "le jeu n'était pas la fenêtre active"


def test_a_click_in_the_app_itself_is_never_a_refused_shot(tmp_path, monkeypatch):
    """Le joueur revient dans l'appli pour lire pourquoi son tir était muet : ses clics dans
    l'appli ne doivent ni remplacer cette raison, ni remplir le journal."""
    cfg, eng, now = _engine2(tmp_path)
    monkeypatch.setattr(engine_mod.gamestate, "cursor_visible", lambda: True)
    monkeypatch.setattr(engine_mod.gamestate, "front_title", lambda: "War Thunder")
    eng._update_battle(None)  # dans le jeu, souris visible : pas en bataille
    assert not eng.app_in_front and not eng.in_battle
    _shoot(eng, now, 100.0)
    why = "la souris était visible, l'appli t'a cru au hangar ou dans un menu"
    assert _drain(eng) == [("log", f"Tir entendu, mais pas de son : {why}.")]
    monkeypatch.setattr(engine_mod.gamestate, "front_title", lambda: "")  # l'appli est devant
    eng._update_battle(None)
    assert eng.app_in_front and eng.battle_reason == "le jeu n'est pas au premier plan"
    for t in (130.0, 160.0):  # clics dans l'appli, bien après les 20 s
        _shoot(eng, now, t)
    cfg["enabled"] = False  # même en pause
    _shoot(eng, now, 190.0)
    assert _drain(eng) == [] and eng.last_refusal.why == why
    assert eng.audio.played == []
    monkeypatch.setattr(engine_mod.gamestate, "front_title", lambda: "Discord")  # autre programme
    eng._update_battle(None)
    cfg["enabled"] = True
    _shoot(eng, now, 220.0)
    assert not eng.app_in_front and eng.last_refusal.why == REFUSAL_WHY_NOT_IN_FRONT
    assert len(_drain(eng)) == 1


def test_push_to_talk_waits_for_the_end_of_the_sound_in_the_fake_mic(tmp_path):
    """Le son met encore la latence du flux à sortir du faux micro : la touche attend."""
    import types

    cfg, eng, now = _engine2(tmp_path, ptt_key="v")
    eng.ptt = FakePTT()
    eng.audio.cable = types.SimpleNamespace(stream=types.SimpleNamespace(latency=0.09))
    assert eng.output_latency() == pytest.approx(0.09)
    assert eng.trigger("reload")
    assert eng.ptt.calls == [("hold", "v", 0.74)]  # 0,5 s de son + 0,09 s de flux + 0,15 s
    assert eng._playing == ("reload", pytest.approx(100.59))
    for odd in (None, "bizarre", True, -1.0, 50.0, (0.01, 0.2)):
        eng.audio.cable.stream.latency = odd
        assert 0.0 <= eng.output_latency() <= 1.0
    eng.audio.cable.stream.latency = (0.01, 0.2)
    assert eng.output_latency() == pytest.approx(0.2)


def test_push_to_talk_is_held_until_the_longest_sound_ends(tmp_path):
    cfg, eng, now = _engine2(tmp_path, ptt_key="v", one_at_a_time=False)
    eng.ptt = FakePTT()
    _write_wav(cfg.pads_path / "long.wav")
    pad = cfg.add_pad("Musique", "pads/long.wav")
    eng.audio.duration = 30.0
    assert eng.play_pad(pad["id"])
    now[0] = 101.0
    eng.audio.duration = 0.5
    assert eng.trigger("reload", force=True, source="raccourci")  # par-dessus la musique
    assert eng.ptt.calls == [("hold", "v", 30.15), ("hold", "v", 29.15)]  # pas 0,65 s
    assert eng._playing == ("pad", 130.0)
    # « un son à la fois » : le bouton coupe la musique, sa fin à elle ne compte plus
    cfg["one_at_a_time"] = True
    now[0] = 102.0
    assert eng.play_pad(pad["id"]) and eng._playing == ("pad", 102.5)
    assert eng.ptt.calls[-1] == ("hold", "v", 0.65)


def test_a_cut_sound_no_longer_keeps_the_real_push_to_talk_key_down(tmp_path, monkeypatch):
    """Un bouton coupe une musique de 30 s (« un son à la fois ») : la vraie touche pour parler
    est relâchée à la fin du son court, pas 30 s plus tard (micro ouvert pour rien)."""
    import types

    from wt_soundboard import inputs as inputs_mod

    pressed: list[tuple] = []
    controller = types.SimpleNamespace(press=lambda k: pressed.append(("down", k)),
                                       release=lambda k: pressed.append(("up", k)))
    monkeypatch.setattr(inputs_mod, "keyboard", types.SimpleNamespace(
        Key=types.SimpleNamespace(), KeyCode=types.SimpleNamespace(from_char=lambda c: c),
        Controller=lambda: controller))
    monkeypatch.setattr(inputs_mod, "mouse", types.SimpleNamespace(Button=type("B", (), {})))
    monkeypatch.setattr(inputs_mod, "WINDOWS", False)
    cfg, eng, now = _engine2(tmp_path, ptt_key="v", one_at_a_time=True)
    eng.ptt = inputs_mod.PushToTalk()
    eng.ptt.player_holds = lambda name: False
    eng.ptt.key_is_down = lambda key: None
    _write_wav(cfg.pads_path / "long.wav")
    pad = cfg.add_pad("Musique", "pads/long.wav")
    try:
        eng.audio.duration = 30.0
        assert eng.play_pad(pad["id"])
        now[0] = 101.0
        eng.audio.duration = 0.2
        assert eng.play_pad(pad["id"])  # coupe la musique
        assert eng.ptt.held and pressed == [("down", "v")]
        deadline = time.monotonic() + 3
        while eng.ptt.held and time.monotonic() < deadline:
            time.sleep(0.01)
        assert not eng.ptt.held and pressed == [("down", "v"), ("up", "v")]
    finally:
        eng.ptt.shutdown()


def test_auto_starts_with_the_last_sure_nation(tmp_path):
    cfg = Config(tmp_path / "config.json")
    cfg["sounds_dir"] = str(tmp_path / "sounds")
    assert cfg["nation_mode"] == "auto"
    eng = Engine(cfg)
    assert eng.nation is None and cfg.get("last_nation") == ""  # jamais « usa » par défaut
    eng.set_nation("germany", "écran")  # pas sûr : pas gardé
    assert cfg["last_nation"] == ""
    eng.set_nation("japan", engine_mod.API_SOURCE)
    assert cfg["last_nation"] == "japan"
    eng.set_nation("ussr", "manuel")
    eng.set_nation(None, "manuel")
    assert cfg["last_nation"] == "ussr"
    cfg.save()
    again = Engine(Config(tmp_path / "config.json"))  # lancement suivant, toujours en Auto
    assert (again.nation, again.nation_source) == ("ussr", engine_mod.LAST_TIME)
    cfg["nation_mode"], cfg["manual_nation"] = "manual", "italy"
    assert Engine(cfg).nation == "italy"
    cfg["nation_mode"] = "auto"
    for nothing in ("atlantide", "", None):  # inconnue, vide (défaut), ou None : aucune nation
        cfg["last_nation"] = nothing
        assert Engine(cfg).nation is None
    del cfg.data["last_nation"]  # clé absente (réglages remis à zéro) : posée vide, pas None
    assert Engine(cfg).nation is None and cfg["last_nation"] == ""


def test_geforce_now_without_game_api_is_noticed(tmp_path, monkeypatch):
    cfg, eng = _engine(tmp_path)
    assert not eng.gfn_without_api  # pas encore lancé
    eng._api_since = time.monotonic() - engine_mod.GFN_SILENT - 1
    assert not eng.gfn_without_api  # GeForce Now jamais vu devant
    monkeypatch.setattr(engine_mod.gamestate, "front_title", lambda: "GeForce NOW")
    monkeypatch.setattr(engine_mod.gamestate, "cursor_visible", lambda: True)
    eng._update_battle(None)
    assert eng.gfn_seen and eng.gfn_without_api
    eng._api_since = time.monotonic()
    assert not eng.gfn_without_api  # trop tôt pour le dire
    eng._api_since = time.monotonic() - engine_mod.GFN_SILENT - 1
    eng.api_ever_answered = True  # le jeu a répondu : il est sur ce PC
    assert not eng.gfn_without_api


def test_the_nation_sounds_are_decoded_before_the_first_shot(tmp_path, monkeypatch):
    cfg, eng, now = _engine2(tmp_path)
    assert eng.preload("uk") is None  # faux son des essais : aucune sortie, rien à faire
    eng.audio = AudioEngine(cfg, eng.library)
    eng.audio.cable = OutputMixer(None, 1.0, samplerate=22050, channels=1, open_stream=False)
    eng.audio.monitor = OutputMixer(None, 1.0, samplerate=48000, channels=2, open_stream=False)
    _write_wav(tmp_path / "sounds" / "germany" / "reload" / "nachladen.wav")
    _write_wav(tmp_path / "sounds" / "germany" / "ready" / "bereit.wav")
    _write_wav(tmp_path / "sounds" / "common" / "ready" / "pret.wav")
    _write_wav(tmp_path / "sounds" / "germany" / "reload" / "longue.wav", seconds=30.0, rate=48000)
    monkeypatch.setattr(engine_mod, "PRELOAD_MAX_BYTES", 1_000_000)  # « longue » fait 2,8 Mo
    loaded: list[tuple[str, int, int]] = []
    threads: list[str] = []
    real_load = eng.library.load

    def spy(path, rate, channels):
        loaded.append((path.name, rate, channels))
        threads.append(threading.current_thread().name)
        return real_load(path, rate, channels)

    eng.library.load = spy
    eng.set_nation("germany", "manuel")
    assert _wait(lambda: eng._preload_thread is None and len(loaded) == 4)
    assert sorted(loaded) == [("bereit.wav", 22050, 1), ("bereit.wav", 48000, 2),
                              ("nachladen.wav", 22050, 1), ("nachladen.wav", 48000, 2)]
    assert set(threads) == {"wt-prechargement"}  # pas dans le fil du moteur
    loaded.clear()
    eng.set_nation("germany", "manuel")  # même nation : rien à refaire
    time.sleep(0.05)
    assert eng._preload_thread is None and loaded == []
    eng.set_nation(None, "")  # nation inconnue : les sons de secours
    assert _wait(lambda: eng._preload_thread is None and len(loaded) == 2)
    assert sorted(loaded) == [("pret.wav", 22050, 1), ("pret.wav", 48000, 2)]
    # le premier tir trouve son son déjà prêt : rien à décoder
    loaded.clear()
    eng.set_nation("germany", "manuel")
    assert _wait(lambda: eng._preload_thread is None and len(loaded) == 4)
    key = (str(tmp_path / "sounds" / "germany" / "reload" / "nachladen.wav"), 22050, 1)
    assert key in eng.library._cache


def test_pause_and_next_nation_keys_tell_the_interface(tmp_path):
    """En plein jeu la fenêtre est cachée : l'interface doit pouvoir le faire entendre."""
    cfg, eng, now = _engine2(tmp_path)
    actions = eng.hotkey_actions()
    actions["f9"]()
    assert cfg["enabled"] is False and _drain(eng)[-1] == ("hotkey", "toggle")
    actions["f10"]()
    events = _drain(eng)
    assert eng.nation == "japan" and events[-1] == ("hotkey", "next_nation")
    assert ("nation", ("japan", "manuel")) in events
    eng.toggle()  # bouton de la fenêtre : le joueur la voit, rien de plus
    eng.cycle_nation()
    assert not [e for e in _drain(eng) if e[0] == "hotkey"]
    assert eng.audio.played == []  # jamais rien dans le faux micro pour ça


def test_a_shot_with_no_sound_at_all_is_told_to_the_interface(tmp_path):
    cfg, eng, now = _engine2(tmp_path)
    (tmp_path / "sounds" / "uk" / "reload" / "r.wav").unlink()
    assert eng.trigger("reload") is False
    assert ("no_sound", {"event": "reload", "nation": "uk"}) in _drain(eng)
    assert eng.trigger("reload", force=True) is True  # « Tester » : bip, pas d'événement
    assert not [e for e in _drain(eng) if e[0] == "no_sound"]


def test_ready_works_for_a_tank_that_reloads_faster_than_the_cooldown(tmp_path):
    """Rechargement 3,5 s, délai entre deux sons 5 s : chaque vrai tir compte quand même."""
    cfg, eng, now = _engine2(tmp_path, ready_enabled=True, ready_delay=3.5, cooldown=5.0)
    _write_wav(tmp_path / "sounds" / "uk" / "ready" / "ok.wav")
    assert eng.cooldown() == pytest.approx(3.0)
    t = 100.0
    for _ in range(8):  # il tire dès que c'est rechargé
        _shoot(eng, now, t)
        now[0] = t + 3.5
        eng.poll_timers()
        t += 3.7
    assert eng.stats["reload"] == 8 and eng.stats["ready"] == 8
    # les clics pendant le rechargement restent ignorés
    _shoot(eng, now, t)
    _shoot(eng, now, t + 1.0)
    assert eng.stats["reload"] == 9
    # sans « canon prêt », ou avec un délai déjà court : le réglage du joueur, tel quel
    cfg["ready_enabled"] = False
    assert eng.cooldown() == 5.0
    cfg.data.update({"ready_enabled": True, "cooldown": 2.0})
    assert eng.cooldown() == 2.0
    cfg.data.update({"ready_delay": 0.5, "cooldown": 5.0})
    assert eng.cooldown() == engine_mod.READY_MIN_COOLDOWN


# ------------------------------------------------------------------ taille et numéro de l'écran
def _wait_until(cond, timeout=5.0):
    deadline = time.monotonic() + timeout
    while not cond() and time.monotonic() < deadline:
        time.sleep(0.01)
    return cond()


def _run_loop(eng, until):
    """Fait tourner la boucle du moteur (sans son ni API) jusqu'à ``until()``."""
    thread = threading.Thread(target=eng._run, daemon=True)
    thread.start()
    try:
        return _wait_until(until)
    finally:
        eng._stop.set()
        thread.join(5)


def test_engine_follows_a_screen_that_changes_size(tmp_path, monkeypatch):
    """Le jeu passe en plein écran à une autre taille : la photo est reprise à la bonne taille."""
    cfg, eng = _engine(tmp_path)
    made: list[tuple[int, int]] = []
    size = [(1920, 1080)]

    class SizedGrabber:
        def __init__(self, index):
            self.size = size[0]
            self.requested_index = self.used_index = index
            made.append(self.size)

        def grab_parts(self, boxes):
            return [np.zeros((h, w, 3), np.uint8) for x, y, w, h in boxes]

        def close(self):
            pass

    monkeypatch.setattr(engine_mod, "OUTPUT_CHECK", 0.05)
    monkeypatch.setattr(engine_mod.screen, "ScreenGrabber", SizedGrabber)
    monkeypatch.setattr(engine_mod.screen, "current_size", lambda index=1, **k: size[0])
    monkeypatch.setattr(engine_mod.gamestate, "front_title", lambda: None)
    thread = threading.Thread(target=eng._run, daemon=True)
    thread.start()
    try:
        assert _wait_until(lambda: len(made) == 1)
        time.sleep(0.2)
        assert made == [(1920, 1080)]  # même taille : rien à refaire
        for step, new in enumerate([(1280, 720), (1920, 1080), (1280, 720)], start=2):
            size[0] = new  # le jeu en plein écran, le bureau (alt-tab), encore le jeu
            assert _wait_until(lambda: len(made) == step)
        time.sleep(0.2)
    finally:
        eng._stop.set()
        thread.join(5)
    assert made == [(1920, 1080), (1280, 720), (1920, 1080), (1280, 720)]
    logs = [text for kind, text in _drain(eng) if kind == "log"]
    assert logs == ["La taille de ton écran a changé (1920×1080 → 1280×720) : "
                    "la détection s'adapte."]  # une fois, pas à chaque alt-tab
    # taille illisible (écran en plein changement) : on ne touche à rien
    monkeypatch.setattr(engine_mod.screen, "current_size", lambda index=1, **k: None)
    grabber = SizedGrabber(1)
    assert eng._screen_size_changed(grabber) is False


def test_engine_says_once_that_the_chosen_screen_is_missing(tmp_path, monkeypatch):
    import types

    cfg, eng = _engine(tmp_path)
    cfg["monitor_index"] = 2  # deuxième écran, débranché
    made = []

    class FallbackGrabber:
        size = (600, 400)

        def __init__(self, index):
            self.requested_index, self.used_index = index, 1
            made.append(index)

        def grab_parts(self, boxes):
            return [np.zeros((h, w, 3), np.uint8) for x, y, w, h in boxes]

        def close(self):
            pass

    monkeypatch.setattr(engine_mod.screen, "ScreenGrabber", FallbackGrabber)
    monkeypatch.setattr(engine_mod.gamestate, "front_title", lambda: None)
    assert _run_loop(eng, lambda: len(made) == 1)
    eng._stop.clear()
    assert _run_loop(eng, lambda: len(made) == 2)  # relancé : pas redit
    logs = [text for kind, text in _drain(eng) if kind == "log"]
    assert logs == ["L'écran n° 2 est introuvable (débranché ?) : je regarde l'écran principal."]
    eng._say_missing_screen(types.SimpleNamespace(requested_index=1, used_index=1))  # trouvé
    eng._say_missing_screen(types.SimpleNamespace(requested_index=0, used_index=1))  # « tous »
    eng._say_missing_screen(FakeGrabber([]))  # faux grabber sans numéro : rien
    assert _drain(eng) == []


def test_engine_looks_again_at_the_chosen_screen_once_plugged_back(tmp_path, monkeypatch):
    """Écran n° 2 débranché au lancement, puis rebranché : le moteur revient dessus tout seul,
    même s'il a la même taille que l'écran principal."""
    cfg, eng = _engine(tmp_path)
    cfg["monitor_index"] = 2
    screens = [1]  # nombre d'écrans branchés
    made = []

    class Grabber:
        size = (1920, 1080)  # les deux écrans ont la même taille

        def __init__(self, index):
            self.requested_index = index
            self.used_index = index if index <= screens[0] else 1
            made.append(self.used_index)

        def grab_parts(self, boxes):
            return [np.zeros((h, w, 3), np.uint8) for x, y, w, h in boxes]

        def close(self):
            pass

    monkeypatch.setattr(engine_mod, "OUTPUT_CHECK", 0.05)
    monkeypatch.setattr(engine_mod.screen, "ScreenGrabber", Grabber)
    monkeypatch.setattr(engine_mod.screen, "current_size", lambda index=1, **k: (1920, 1080))
    monkeypatch.setattr(engine_mod.screen, "monitor_count", lambda: screens[0])
    monkeypatch.setattr(engine_mod.gamestate, "front_title", lambda: None)
    thread = threading.Thread(target=eng._run, daemon=True)
    thread.start()
    try:
        assert _wait_until(lambda: made == [1])
        time.sleep(0.2)
        assert made == [1]  # toujours absent : on ne refait rien
        screens[0] = 2  # rebranché
        assert _wait_until(lambda: made == [1, 2])
        time.sleep(0.2)
        assert made == [1, 2]
    finally:
        eng._stop.set()
        thread.join(5)
    logs = [text for kind, text in _drain(eng) if kind == "log"]
    assert logs == ["L'écran n° 2 est introuvable (débranché ?) : je regarde l'écran principal.",
                    "L'écran n° 2 est revenu : je le regarde de nouveau."]

    # compté mais encore impossible à prendre (écran en train de s'allumer) : on réessaie
    # sans rien redire au journal
    screens[0] = 1
    eng._screens_said.clear()
    monkeypatch.setattr(engine_mod.screen, "monitor_count", lambda: 2)
    made.clear()
    eng._stop.clear()
    assert _run_loop(eng, lambda: len(made) >= 3)
    logs = [text for kind, text in _drain(eng) if kind == "log"]
    assert logs == ["L'écran n° 2 est introuvable (débranché ?) : je regarde l'écran principal."]


def test_choosing_another_screen_is_not_told_as_a_size_change(tmp_path, monkeypatch):
    """Le joueur choisit l'écran n° 2 (plus petit) dans les réglages : le moteur le prend, sans
    dire au journal que « la taille de ton écran a changé »."""
    cfg, eng = _engine(tmp_path)
    sizes = {1: (1920, 1080), 2: (1280, 1024)}
    made = []

    class Grabber:
        def __init__(self, index):
            self.size = sizes[index]
            self.requested_index = self.used_index = index
            made.append(index)

        def grab_parts(self, boxes):
            return [np.zeros((h, w, 3), np.uint8) for x, y, w, h in boxes]

        def close(self):
            pass

    monkeypatch.setattr(engine_mod, "OUTPUT_CHECK", 0.05)
    monkeypatch.setattr(engine_mod.screen, "ScreenGrabber", Grabber)
    monkeypatch.setattr(engine_mod.screen, "current_size", lambda index=1, **k: sizes[index])
    monkeypatch.setattr(engine_mod.screen, "monitor_count", lambda: 2)
    monkeypatch.setattr(engine_mod.gamestate, "front_title", lambda: None)
    thread = threading.Thread(target=eng._run, daemon=True)
    thread.start()
    try:
        assert _wait_until(lambda: made == [1])
        time.sleep(0.2)
        cfg["monitor_index"] = 2
        assert _wait_until(lambda: made == [1, 2])
        time.sleep(0.2)
        assert made == [1, 2]
    finally:
        eng._stop.set()
        thread.join(5)
    assert [text for kind, text in _drain(eng) if kind == "log"] == []
