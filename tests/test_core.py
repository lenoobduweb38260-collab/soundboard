import time

import numpy as np
import pytest

from wt_soundboard import screen
from wt_soundboard.audio import MicSource, OutputMixer, SoundLibrary, fit_channels, resample
from wt_soundboard.config import Config, new_template
from wt_soundboard.engine import Engine, TriggerState
from wt_soundboard.nations import nation_from_vehicle_type

sf = pytest.importorskip("soundfile")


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
    ("dummy_plane", None),
    (None, None),
])
def test_nation_from_type(vtype, expected):
    assert nation_from_vehicle_type(vtype) == expected


# ------------------------------------------------------------------ images
def _scene(with_icon: bool, shift=(0, 0), noise=0):
    rng = np.random.default_rng(1)
    img = np.full((400, 600, 3), 40, np.uint8)
    img += rng.integers(0, 15, img.shape, dtype=np.uint8)
    if with_icon:
        x, y = 300 + shift[0], 350 + shift[1]
        cvimg = img[y:y + 30, x:x + 30]
        cvimg[:] = (30, 30, 200)
        cvimg[8:22, 8:22] = (255, 255, 255)
    if noise:
        img = np.clip(img.astype(int) + rng.integers(-noise, noise, img.shape), 0, 255).astype(np.uint8)
    return img


def test_match_score_detects_icon_with_shift_and_noise():
    ref = _scene(True)
    template = ref[350:380, 300:330].copy()
    region = screen.abs_to_rel((300, 350, 30, 30), (600, 400))
    box = screen.search_box(region, (600, 400))
    x, y, w, h = box

    present = _scene(True, shift=(4, -3), noise=12)
    absent = _scene(False, noise=12)
    s_on = screen.match_score(present[y:y + h, x:x + w], template)
    s_off = screen.match_score(absent[y:y + h, x:x + w], template)
    assert s_on > 0.85
    assert s_off < 0.5


def test_flat_template_uses_colour_distance():
    tpl = np.full((10, 10, 3), (0, 0, 220), np.uint8)
    same = np.full((20, 20, 3), (0, 0, 215), np.uint8)
    other = np.full((20, 20, 3), (200, 200, 200), np.uint8)
    assert screen.match_score(same, tpl) > 0.9
    assert screen.match_score(other, tpl) < 0.5


def test_template_scaling_for_new_resolution():
    tpl = np.zeros((20, 40, 3), np.uint8)
    out = screen.scale_template(tpl, (1920, 1080), (2560, 1440))
    assert out.shape[:2] == (27, 53)
    assert screen.scale_template(tpl, (1920, 1080), (1920, 1080)) is tpl


def test_union_box():
    assert screen.union_box([(0, 0, 10, 10), (20, 5, 5, 30)]) == (0, 0, 25, 35)


# ------------------------------------------------------------------ anti-rebond
def test_trigger_state_rising_edge_only():
    st = TriggerState(confirm=2)
    seq = [False, True, True, True, True, False, False, True, True]
    fired = [st.update(c) for c in seq]
    assert fired == [False, False, True, False, False, False, False, False, True]


def test_single_frame_glitch_is_ignored():
    st = TriggerState(confirm=2)
    assert not any(st.update(c) for c in [False, True, False, True, False])


# ------------------------------------------------------------------ audio
def test_resample_and_channels():
    mono = np.ones((44100, 1), np.float32)
    out = resample(mono, 44100, 48000)
    assert abs(len(out) - 48000) <= 1
    assert fit_channels(out, 2).shape == (len(out), 2)
    assert fit_channels(np.ones((5, 6), np.float32), 2).shape == (5, 2)


def _write_wav(path, seconds=0.1, rate=22050, value=0.5):
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(path), np.full(int(rate * seconds), value, np.float32), rate)


def test_library_pick_and_fallback(tmp_path):
    _write_wav(tmp_path / "germany" / "reload" / "a.wav")
    _write_wav(tmp_path / "germany" / "reload" / "b.wav")
    _write_wav(tmp_path / "common" / "reload" / "c.wav")
    lib = SoundLibrary(tmp_path)
    picks = [lib.pick("germany", "reload").name for _ in range(10)]
    assert set(picks) == {"a.wav", "b.wav"}
    assert all(a != b for a, b in zip(picks, picks[1:]))  # jamais deux fois de suite
    assert lib.pick("ussr", "reload").name == "c.wav"  # secours « common »
    assert lib.pick("ussr", "kill") is None
    data = lib.load(tmp_path / "germany" / "reload" / "a.wav", 48000, 2)
    assert data.shape == (4800, 2)
    assert lib.counts()["germany"]["reload"] == 2


def test_mixer_mixes_voices_and_mic():
    mic = MicSource.__new__(MicSource)
    import collections
    import threading
    mic.target_rate = mic.rate = 48000
    mic.max_frames = 48000
    mic._chunks = collections.deque()
    mic._count = 0
    mic._lock = threading.Lock()
    mic._phase = 0.0
    mic.push(np.full(256, 0.1, np.float32))

    mixer = OutputMixer(None, volume=1.0, mic=mic, mic_volume=1.0, samplerate=48000,
                        channels=2, open_stream=False)
    mixer.play(np.full((100, 2), 0.25, np.float32))
    out = mixer.mix(128)
    assert np.allclose(out[:100], 0.35)
    assert np.allclose(out[100:], 0.1)
    assert not mixer.busy


def test_mic_resampling_keeps_rate():
    mic = MicSource.__new__(MicSource)
    import collections
    import threading
    mic.target_rate, mic.rate = 48000, 44100
    mic.max_frames = 10 ** 9
    mic._chunks = collections.deque()
    mic._count = 0
    mic._lock = threading.Lock()
    mic._phase = 0.0
    for _ in range(100):
        mic.push(np.zeros(441, np.float32))
    assert mic._count == 48000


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


def test_engine_screen_detection_end_to_end(tmp_path):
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
    grabber = FakeGrabber(frames)
    eng._load_templates()
    for frame in range(len(frames)):
        grabber.i = frame
        eng._scan(grabber, frame, "screen")

    assert eng.nation == "germany"
    assert [p.name for p in eng.audio.played] == ["nachladen.wav", "nachladen.wav"]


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


def test_config_roundtrip(tmp_path):
    cfg = Config(tmp_path / "c.json")
    cfg["cooldown"] = 3.5
    cfg["hotkeys"]["play"] = "f6"
    cfg.save()
    again = Config(tmp_path / "c.json")
    assert again["cooldown"] == 3.5
    assert again["hotkeys"]["play"] == "f6"
    assert again["hotkeys"]["toggle"] == "f9"


def test_dimmed_icon_is_distinguished():
    """Même forme mais grisée (rechargement) : le score doit chuter."""
    rng = np.random.default_rng(3)
    icon = np.full((30, 30, 3), 30, np.uint8)
    icon[5:25, 12:18] = 240  # obus blanc
    dim = (icon.astype(int) * 0.45).astype(np.uint8)
    hay_bright = np.full((50, 50, 3), 30, np.uint8)
    hay_bright[10:40, 10:40] = icon
    hay_dim = np.full((50, 50, 3), 30, np.uint8)
    hay_dim[10:40, 10:40] = dim
    hay_dim = np.clip(hay_dim + rng.integers(0, 5, hay_dim.shape), 0, 255).astype(np.uint8)
    assert screen.match_score(hay_bright, icon) > 0.9
    assert screen.match_score(hay_dim, icon) < 0.8


def test_virtual_cable_names():
    from wt_soundboard.audio import is_virtual_cable
    assert is_virtual_cable("CABLE Output (VB-Audio Virtual Cable)")
    assert is_virtual_cable("VoiceMeeter Output (VB-Audio VoiceMeeter VAIO)")
    assert not is_virtual_cable("Microphone (Realtek(R) Audio)")


def test_auto_device_choice(monkeypatch):
    from wt_soundboard import audio

    devs = [
        {"index": 0, "name": "Mappeur de sons Microsoft - Input", "api": "MME", "in": 2, "out": 0},
        {"index": 1, "name": "CABLE Output (VB-Audio Virtual C", "api": "MME", "in": 2, "out": 0},
        {"index": 2, "name": "Microphone (Realtek(R) Audio)", "api": "MME", "in": 2, "out": 0},
        {"index": 3, "name": "CABLE Input (VB-Audio Virtual C", "api": "MME", "in": 0, "out": 2},
        {"index": 4, "name": "Haut-parleurs (Realtek(R) Audio)", "api": "MME", "in": 0, "out": 2},
        {"index": 5, "name": "CABLE Input (VB-Audio Virtual Cable)", "api": "Windows WASAPI",
         "in": 0, "out": 2},
        {"index": 6, "name": "Microphone (Realtek(R) Audio)", "api": "Windows WASAPI", "in": 2, "out": 0},
        {"index": 7, "name": "CABLE Output (VB-Audio Virtual Cable)", "api": "Windows WASAPI",
         "in": 2, "out": 0},
    ]
    assert audio.auto_cable(devs) == 3

    class FakeSD:
        class default:
            device = [0, 4]

        def __init__(self, wasapi_default):
            self.wasapi_default = wasapi_default

        def query_hostapis(self):
            return [{"name": "MME", "default_input_device": 0},
                    {"name": "Windows WASAPI", "default_input_device": self.wasapi_default}]

    # micro par défaut de Windows = le vrai micro
    monkeypatch.setattr(audio, "sd", FakeSD(6))
    assert audio.auto_mic(devs) == 2
    # micro par défaut de Windows = le câble (cas GeForce Now) : on ne le prend pas
    monkeypatch.setattr(audio, "sd", FakeSD(7))
    assert audio.auto_mic(devs) == 2


def test_github_sync(tmp_path):
    import json as _json

    from wt_soundboard import sync

    remote = {"usa/reload/a.wav": b"AAAA", "germany/reload/b.ogg": b"BBBB"}
    calls = []

    def fake_fetch(url):
        calls.append(url)
        if url.endswith("/repos/me/sb"):
            return _json.dumps({"default_branch": "main"}).encode()
        if "/git/trees/" in url:
            tree = [{"path": "sounds/" + k, "type": "blob", "sha": sync.git_blob_sha(v)}
                    for k, v in remote.items()]
            tree += [{"path": "sounds/usa/reload/.gitkeep", "type": "blob", "sha": "x"},
                     {"path": "README.md", "type": "blob", "sha": "y"}]
            return _json.dumps({"tree": tree}).encode()
        rel = url.split("/main/sounds/", 1)[1]
        return remote[rel]

    dest = tmp_path / "sounds"
    stats = sync.sync_sounds("me/sb", dest, fetch=fake_fetch)
    assert stats["downloaded"] == 2
    assert (dest / "usa/reload/a.wav").read_bytes() == b"AAAA"

    # 2e fois : rien à télécharger
    calls.clear()
    stats = sync.sync_sounds("me/sb", dest, fetch=fake_fetch)
    assert stats == {"downloaded": 0, "unchanged": 2, "removed": 0, "total": 2}
    assert not any("raw.githubusercontent" in c for c in calls)

    # un son modifié et un supprimé sur GitHub ; un son perso local est conservé
    remote["usa/reload/a.wav"] = b"NEW"
    del remote["germany/reload/b.ogg"]
    (dest / "usa/reload/perso.wav").write_bytes(b"mine")
    stats = sync.sync_sounds("me/sb", dest, fetch=fake_fetch)
    assert stats["downloaded"] == 1 and stats["removed"] == 1
    assert (dest / "usa/reload/a.wav").read_bytes() == b"NEW"
    assert not (dest / "germany/reload/b.ogg").exists()
    assert (dest / "usa/reload/perso.wav").exists()
