"""Essais du chemin audio (audio.py) : mixeur, lecture, aperçu, vumètres, choix des appareils."""
import threading
import types

import numpy as np
import pytest

from wt_soundboard import audio as audio_mod
from wt_soundboard.audio import AudioEngine, MicSource, OutputMixer, SoundLibrary, fit_channels, resample
from wt_soundboard.config import Config

from _aides_core import CABLE_IN, CABLE_OUT, HEADSET, MIC, FakeSD, _audio, _write_wav


# ------------------------------------------------------------------ audio
def test_resample_and_channels():
    mono = np.ones((44100, 1), np.float32)
    out = resample(mono, 44100, 48000)
    assert abs(len(out) - 48000) <= 1
    assert fit_channels(out, 2).shape == (len(out), 2)
    assert fit_channels(np.ones((5, 6), np.float32), 2).shape == (5, 2)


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


def _bare_mic(rate=48000, max_latency=None):
    mic = MicSource.__new__(MicSource)  # sans flux : on pousse la voix à la main
    import collections
    mic.target_rate = mic.rate = rate
    mic.max_frames = int(rate * (audio_mod.MIC_MAX_LATENCY if max_latency is None else max_latency))
    mic._chunks = collections.deque()
    mic._count = 0
    mic._lock = threading.Lock()
    mic._phase = 0.0
    mic.stream = None
    return mic


def test_mic_delay_stays_small_and_cuts_have_no_click():
    """Le micro qui va plus vite que le faux micro : ta voix ne prend jamais plus de 0,07 s de
    retard, et le bout jeté (ou le trou quand il va moins vite) se fait en fondu, sans clic."""
    rate = 48000
    assert audio_mod.MIC_MAX_LATENCY <= 0.07
    mic = _bare_mic(rate)
    t = np.arange(rate) / rate
    wave = (0.5 * np.sin(2 * np.pi * 733 * t)).astype(np.float32)
    step = float(np.abs(np.diff(wave)).max())  # plus grand pas du son lui-même (~0,048)
    pos, out = 0, []
    for i in range(60):  # 2 blocs reçus pour 1 lu, de temps en temps : le tampon déborde
        for _ in range(2 if i % 3 == 0 else 1):
            mic.push(wave[pos:pos + 480])
            pos += 480
        out.append(mic.read(480))
        assert mic._count <= mic.max_frames + 480
    out = np.concatenate(out)
    assert mic.dropped > 0
    assert np.abs(np.diff(out)).max() < step * 2.5  # avant : sauts jusqu'à 1,0
    # le micro va moins vite : le tampon se vide, la voix s'éteint puis revient en douceur
    mic = _bare_mic(rate)
    mic.push(np.full(1000, 0.5, np.float32))
    gap = mic.read(1500)
    assert mic.underruns == 1 and gap[999] < 0.02 and np.abs(np.diff(gap)).max() < 0.02
    mic.push(np.full(480, 0.5, np.float32))
    back = mic.read(480)
    assert back[0] < 0.02 and back[-1] == pytest.approx(0.5) and np.abs(np.diff(back)).max() < 0.02


def test_mic_with_big_blocks_is_not_chopped():
    """Un micro qui donne sa voix par gros blocs (0,08 s, plus que le retard maximal) : rien
    n'est jeté, sinon la voix serait hachée à chaque bloc."""
    rate = 48000
    mic = _bare_mic(rate)
    block = int(rate * 0.08)
    assert block > mic.max_frames
    for i in range(30):
        mic.push(np.full(block, 0.3, np.float32))
        while mic._count >= 500:  # le faux micro lit ~10 ms à la fois : il reste un bout
            mic.read(500)
    assert mic.dropped == 0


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


def _out_devices(sd):
    return [s.device for s in sd.streams if s.kind == "output"]


def _tone(seconds=0.5, rate=44100, value=0.5):
    return np.full(int(rate * seconds), value, np.float32)


def _playing(mixer):
    """Sons en cours, sans ceux qui finissent en fondu après une coupure."""
    return sum(1 for v in mixer._voices if len(v) < 5 or v[4] is None)


def _skip_stop_fade(mixer):
    """Laisse passer le fondu d'un son coupé (quelques millisecondes)."""
    mixer.mix(int(mixer.samplerate * audio_mod.STOP_FADE) + 1)


def _bare_audio(tmp_path, cable=True, monitor=True):
    """AudioEngine avec des mixeurs sans flux (on appelle mix() à la main)."""
    cfg = Config(tmp_path / "config.json")
    engine = AudioEngine(cfg, SoundLibrary(cfg.sounds_path))
    if cable:
        engine.cable = OutputMixer(None, 1.0, samplerate=48000, channels=2, open_stream=False)
    if monitor:
        engine.monitor = OutputMixer(None, 0.5, samplerate=22050, channels=1, open_stream=False)
    return cfg, engine


def test_play_array_goes_to_mic_and_monitor(tmp_path):
    cfg, engine = _bare_audio(tmp_path)
    assert engine.play_array(_tone(0.5), 44100) == pytest.approx(0.5, abs=0.001)
    assert engine.cable.busy and engine.monitor.busy and engine.busy
    out = engine.cable.mix(48000)  # rééchantillonné 44,1 -> 48 kHz, mono -> stéréo
    assert out.shape == (48000, 2)
    assert np.allclose(out[:23990], 0.5, atol=1e-4) and not out[24010:].any()
    mon = engine.monitor.mix(22050)  # volume du casque 0,5
    assert mon.shape == (22050, 1) and np.allclose(mon[:11020], 0.25, atol=1e-4)
    assert not engine.busy


def test_play_array_options(tmp_path):
    cfg, engine = _bare_audio(tmp_path)
    assert engine.play_array(_tone(0.2), 44100, to_mic=False) == pytest.approx(0.2, abs=0.001)
    assert engine.monitor.busy and not engine.cable.busy  # casque seulement
    engine.stop_sounds()
    assert engine.play_array(_tone(0.2), 44100, to_monitor=False, volume=0.5) > 0
    assert engine.cable.busy and not engine.monitor.busy
    assert np.allclose(engine.cable.mix(100), 0.25, atol=1e-4)  # volume appliqué
    engine.stop_sounds()
    assert not engine.busy
    # formats variés : entiers 16 bits, stéréo, (canaux, échantillons), liste
    stereo16 = np.full((4800, 2), 16384, np.int16)
    assert engine.play_array(stereo16, 48000, to_monitor=False) == pytest.approx(0.1)
    assert np.allclose(engine.cable.mix(100), 0.5, atol=1e-3)
    engine.stop_sounds()
    assert engine.play_array(np.zeros((2, 4800), np.float32), 48000) == pytest.approx(0.1)
    assert engine.play_array([0.1] * 480, 48000) == pytest.approx(0.01, abs=0.001)
    engine.stop_sounds()
    # cas limites : vide, volume absurde, rien pour jouer
    assert engine.play_array(np.zeros(0, np.float32), 44100) == 0.0
    assert engine.play_array(_tone(0.1), 44100, to_mic=False, to_monitor=False) == 0.0
    assert not engine.busy
    engine.play_array(_tone(0.1), 48000, to_monitor=False, volume=float("nan"))
    assert np.allclose(engine.cable.mix(10), 0.5, atol=1e-4)  # volume invalide -> normal
    engine.play_array(np.array([np.nan, np.inf] * 100, np.float32), 48000)
    assert np.isfinite(engine.cable.mix(4800)).all()
    with pytest.raises(ValueError):
        engine.play_array(_tone(0.1), 0)
    _, silent = _bare_audio(tmp_path, cable=False, monitor=False)
    assert silent.play_array(_tone(0.1), 44100) == 0.0 and silent.play_file(None) == 0.0


def test_a_cut_sound_fades_out_instead_of_clicking(tmp_path, monkeypatch):
    """Couper un son (Stop, un bouton qui remplace l'autre, le tir qui coupe « canon prêt ») :
    il descend à zéro en quelques millisecondes au lieu de s'arrêter net (clic dans le micro)."""
    sd = FakeSD([CABLE_IN, HEADSET], default_out=1)
    cfg, engine = _audio(tmp_path, monkeypatch, sd, monitor_enabled=False, sound_volume=1.0)
    cable = engine.cable
    rate = cable.samplerate
    t = np.arange(rate) / rate
    engine.play_array((0.8 * np.sin(2 * np.pi * 220 * t)).astype(np.float32), rate)
    first = cable.mix(int(rate * 0.0011))  # le son est en plein milieu de son onde (0,7 environ)
    assert abs(first[-1, 0]) > 0.5
    engine.stop_sounds()
    assert not cable.busy and not engine.busy  # coupé tout de suite pour le moteur
    fade = cable.mix(int(rate * audio_mod.STOP_FADE) + 50)[:, 0]
    steps = np.abs(np.diff(np.concatenate([first[-1:, 0], fade])))
    assert steps.max() < 0.05  # pas de saut : le plus grand pas d'un sinus à 220 Hz est ~0,023
    assert not fade[-50:].any() and not cable._voices  # puis le silence, et le son est rangé
    # sans flux qui tourne (rien pour jouer le fondu) : coupé tout de suite
    mixer = OutputMixer(None, 1.0, samplerate=48000, channels=2, open_stream=False)
    mixer.play(np.full((480, 2), 0.5, np.float32))
    mixer.stop_all()
    assert not mixer._voices and not mixer.mix(10).any()


def test_one_tagged_sound_can_be_cut_alone(tmp_path, monkeypatch):
    """REGR-EDITEUR-BOUTONS-3 : couper le son d'UN bouton (en fondu) sans couper une musique
    lancée par un autre bouton, dans le faux micro comme dans le casque."""
    sd = FakeSD([CABLE_IN, HEADSET], default_out=1)
    cfg, engine = _audio(tmp_path, monkeypatch, sd, sound_volume=1.0, monitor_volume=1.0)
    cable, monitor = engine.cable, engine.monitor
    assert cable is not None and monitor is not None
    rate = cable.samplerate
    engine.play_array(np.full(rate * 2, 0.2, np.float32), rate, tag="musique")
    engine.play_array(np.full(rate, 0.3, np.float32), rate, tag="rire")
    engine.play_array(np.full(rate, 0.1, np.float32), rate)  # un tir : sans étiquette
    assert np.allclose(cable.mix(10), 0.6, atol=1e-3)
    assert not engine.stop_tag(None) and not engine.stop_tag("autre")  # rien de coupé
    assert engine.stop_tag("rire")
    assert not engine.stop_tag("rire")  # (déjà en train de finir)
    assert engine.busy and cable.busy and monitor.busy  # la musique et le tir continuent
    for mixer in (cable, monitor):
        fade = mixer.mix(int(rate * audio_mod.STOP_FADE) + 50)[:, 0]
        assert np.abs(np.diff(fade)).max() < 0.05  # en fondu, pas de clic
        assert np.allclose(fade[-50:], 0.3, atol=1e-3)  # musique + tir, plus le rire
        assert [v[5] for v in mixer._voices] == ["musique", None]
    engine.stop_sounds()  # « Tout couper » coupe toujours tout
    assert not engine.busy
    # sans flux qui tourne : coupé tout de suite, les autres restent
    mixer = OutputMixer(None, 1.0, samplerate=48000, channels=2, open_stream=False)
    mixer.play(np.full((480, 2), 0.5, np.float32), tag="a")
    mixer.play(np.full((480, 2), 0.25, np.float32), tag="b")
    assert mixer.stop_tag("a")
    assert [v[5] for v in mixer._voices] == ["b"]
    assert np.allclose(mixer.mix(10), 0.25)


def test_play_file_volume_and_targets(tmp_path):
    cfg, engine = _bare_audio(tmp_path)
    wav = tmp_path / "sounds" / "pads" / "x.wav"
    _write_wav(wav, seconds=0.1, rate=48000, value=0.4)
    assert engine.play_file(wav) == pytest.approx(0.1)  # comme avant
    assert engine.cable.busy and engine.monitor.busy
    engine.stop_sounds()
    assert engine.play_file(wav, volume=0.5, to_monitor=False) == pytest.approx(0.1)
    assert not engine.monitor.busy
    assert np.allclose(engine.cable.mix(100), 0.2, atol=1e-3)
    engine.stop_sounds()
    assert engine.play_file(None) > 0  # bip de test


def test_preview_never_goes_to_the_virtual_mic(tmp_path, monkeypatch):
    """Sortie par défaut de Windows = le câble (cas GeForce Now) : l'aperçu va au casque."""
    sd = FakeSD([CABLE_IN, HEADSET, MIC, CABLE_OUT], default_out=0, default_in=2)
    cfg, engine = _audio(tmp_path, monkeypatch, sd, monitor_enabled=False)
    assert engine.error is None and engine.cable is not None and engine.monitor is None
    assert _out_devices(sd) == [0]  # le câble seulement, pas d'écoute permanente
    assert engine.preview(_tone(0.5), 44100) == pytest.approx(0.5, abs=0.001)
    assert _out_devices(sd) == [0, 1] and sd.streams[-1].active  # ouvert sur le casque
    assert engine.preview_name == HEADSET[0] and engine.preview_error is None
    assert engine.previewing and not engine.cable.busy and not engine.busy
    assert not engine.cable.mix(4800).any()  # rien dans le micro virtuel
    assert np.allclose(engine._preview.mix(100), 0.5 * cfg["preview_volume"], atol=1e-4)
    # une nouvelle écoute remplace la précédente ; le flux est réutilisé
    engine.preview(_tone(0.2, value=0.1), 44100)
    assert _playing(engine._preview) == 1 and _out_devices(sd) == [0, 1]
    _skip_stop_fade(engine._preview)
    assert len(engine._preview._voices) == 1  # la précédente a fini son fondu
    engine.stop_sounds()  # « Stop » coupe tout, aperçu compris
    assert not engine.previewing
    engine.preview(_tone(0.2), 44100)
    engine.stop_sounds(preview=False)
    assert engine.previewing
    engine.stop()
    assert all(s.closed for s in sd.streams) and not engine.previewing


def test_preview_without_cable_and_with_monitor_off(tmp_path, monkeypatch):
    sd = FakeSD([HEADSET, MIC], default_out=0, default_in=1)
    cfg, engine = _audio(tmp_path, monkeypatch, sd, monitor_enabled=False)
    assert engine.cable is None and engine.monitor is None  # pas de VB-Cable, « m'entendre » décoché
    assert engine.play_array(_tone(0.2), 44100) == 0.0  # rien pour jouer « en vrai »…
    assert engine.preview(_tone(0.2), 44100) == pytest.approx(0.2, abs=0.001)  # … mais on peut écouter
    assert _out_devices(sd) == [0] and engine.previewing
    # fichier de la bibliothèque : son volume propre est appliqué
    wav = cfg.sounds_path / "usa" / "reload" / "a.wav"
    _write_wav(wav, seconds=0.1, rate=48000, value=0.5)
    engine.library.set_volume(wav, 0.5)
    assert engine.preview(wav) == pytest.approx(0.1)
    _skip_stop_fade(engine._preview)  # l'écoute d'avant finit en fondu
    assert np.allclose(engine._preview.mix(100), 0.25 * cfg["preview_volume"], atol=1e-3)
    assert engine.preview(str(wav)) == pytest.approx(0.1)


def test_preview_uses_chosen_headset_and_avoids_cable_under_other_names(tmp_path, monkeypatch):
    sd = FakeSD([("Haut-parleurs (USB)", 0, 2), HEADSET, ("VoiceMeeter Input (VB-Audio)", 0, 2),
                 ("Mon cable perso", 0, 2), ("Mon cable perso", 0, 2)], default_out=3)
    cfg, engine = _audio(tmp_path, monkeypatch, sd, monitor_enabled=False,
                         output_device="Mon cable perso [MME]", monitor_device="Casque (Realtek(R) Audio) [MME]")
    assert engine.cable_name == "Mon cable perso"
    assert engine.preview(_tone(0.1), 44100) > 0
    assert _out_devices(sd)[-1] == 1  # le casque choisi dans les réglages
    engine.stop()
    # casque choisi = le câble (mauvais réglage) et sortie par défaut = le câble : on prend autre chose
    cfg["monitor_device"] = "Mon cable perso [MME]"
    engine.start()
    assert engine.preview(_tone(0.1), 44100) > 0
    assert _out_devices(sd)[-1] == 0 and engine.preview_name == "Haut-parleurs (USB)"


def test_preview_fails_politely(tmp_path, monkeypatch):
    # 1) seules sorties = micro virtuel : on refuse plutôt que d'envoyer le son aux coéquipiers
    sd = FakeSD([CABLE_IN, ("VoiceMeeter Input (VB-Audio VoiceMeeter VAIO)", 0, 2)], default_out=0)
    cfg, engine = _audio(tmp_path, monkeypatch, sd)
    assert engine.preview(_tone(0.2), 44100) == 0.0
    assert "casque" in engine.preview_error and not engine.cable.busy and len(sd.streams) == 1
    # 2) le casque refuse de s'ouvrir
    sd = FakeSD([HEADSET], default_out=0, fail_output={0})
    cfg, engine = _audio(tmp_path, monkeypatch, sd, monitor_enabled=False)
    assert engine.preview(_tone(0.2), 44100) == 0.0 and "Impossible d'écouter" in engine.preview_error
    assert "PaErrorCode" not in engine.preview_error and "Error" not in engine.preview_error
    # 3) fichier illisible / absent / tableau sans fréquence / pas un son
    sd = FakeSD([HEADSET], default_out=0)
    cfg, engine = _audio(tmp_path, monkeypatch, sd, monitor_enabled=False)
    bad = tmp_path / "casse.wav"
    bad.write_bytes(b"pas un son")
    assert engine.preview(bad) == 0.0 and "casse.wav" in engine.preview_error
    assert engine.preview(tmp_path / "absent.wav") == 0.0 and "introuvable" in engine.preview_error
    assert engine.preview(_tone(0.1)) == 0.0 and engine.preview_error
    assert engine.preview(np.array(["a"]), 44100) == 0.0 and engine.preview_error
    assert engine.preview(np.zeros(0, np.float32), 44100) == 0.0
    assert engine.preview(_tone(0.1), 44100) > 0 and engine.preview_error is None  # et ça remarche
    # 4) aucune carte son
    monkeypatch.setattr(audio_mod, "sd", None)
    engine = AudioEngine(cfg, SoundLibrary(cfg.sounds_path))
    engine.start()
    assert engine.error and engine.preview(_tone(0.1), 44100) == 0.0 and engine.preview_error
    assert engine.levels() == {"mic": 0.0, "out": 0.0, "music": 0.0, "monitor": 0.0, "preview": 0.0}
    engine.stop_sounds()  # sans rien d'ouvert : pas d'erreur


def test_audio_start_error_messages_are_french(tmp_path, monkeypatch):
    sd = FakeSD([CABLE_IN, HEADSET, MIC, CABLE_OUT], default_out=1, default_in=2, fail_output={0})
    cfg, engine = _audio(tmp_path, monkeypatch, sd)
    # le faux micro refuse de s'ouvrir : une phrase simple, sans l'anglais de PortAudio
    assert engine.error == audio_mod.CABLE_BLOCKED_TEXT and engine.cable is None
    assert "PaErrorCode" not in engine.error and "Relancer le son" in engine.error
    sd = FakeSD([CABLE_IN, HEADSET, MIC, CABLE_OUT], default_out=1, default_in=2)
    cfg, engine = _audio(tmp_path, monkeypatch, sd, mic_device="CABLE Output (VB-Audio Virtual Cable) [MME]")
    # micro mal choisi : dit clairement, mais le faux micro reste ouvert (les sons partent)
    assert engine.error is None and engine.cable is not None and engine.mic is None
    assert any("choisis ton vrai micro" in p for p in engine.part_problems)
    # le réglage s'appelle « Ton micro » dans Réglages ; « lui-même » sert à l'Accueil
    assert engine.part_problems[0].startswith("« Ton micro » est réglé sur le faux micro lui-même")
    for text in (audio_mod.RADIO_PROBLEM, audio_mod.MUSIC_PROBLEM):  # ce sont des interrupteurs
        assert "Éteins puis rallume" in text and "coche" not in text
    engine.stop()
    cfg, engine = _audio(tmp_path, monkeypatch, sd, output_device="Débranché [MME]")
    assert engine.error.startswith("« Débranché » est introuvable") and "[MME]" not in engine.error
    assert "Automatique" in engine.error and not engine.error.endswith(".")  # l'interface le met
    engine.stop()
    cfg, engine = _audio(tmp_path, monkeypatch, sd)  # réglages normaux
    assert engine.error is None and engine.mic_name == MIC[0] and engine.monitor_name == HEADSET[0]
    assert sorted((s.kind, s.device) for s in sd.streams if not s.closed) == [
        ("input", 2), ("output", 0), ("output", 1)]


def test_missing_mic_or_headset_keeps_the_fake_mic_open(tmp_path, monkeypatch):
    """Micro ou casque choisi absent (débranché, refusé par Windows) : les sons partent quand même."""
    sd = FakeSD([CABLE_IN, HEADSET, MIC, CABLE_OUT], default_out=1, default_in=2)
    cfg, engine = _audio(tmp_path, monkeypatch, sd, mic_device="Micro USB débranché [MME]")
    assert engine.error is None and engine.cable is not None and engine.mic is None
    assert engine.part_problems and "pas ta voix" in engine.part_problems[0]
    assert engine.monitor is not None  # le casque, lui, marche
    cfg, engine = _audio(tmp_path, monkeypatch, sd, monitor_device="Casque (USB Audio) [MME]")
    assert engine.error is None and engine.cable is not None and engine.monitor is None
    assert engine.mic is not None and "casque" in engine.part_problems[0]
    open_kinds = sorted(s.kind for s in sd.streams if not s.closed)
    assert open_kinds.count("output") >= 1 and "input" in open_kinds


class _RefusingSD(FakeSD):
    """Le micro ou le casque s'ouvre, mais refuse de démarrer."""

    def __init__(self, *args, refuse=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.refuse = set(refuse)

    def _stream(self, kind, kw):
        stream = (FakeSD.OutputStream if kind == "output" else FakeSD.InputStream)(self, **kw)
        if kw.get("device") in self.refuse:
            def start():
                raise RuntimeError("Error starting stream: Unanticipated host error [PaErrorCode -9999]")
            stream.start = start
        return stream

    def OutputStream(self, **kw):  # noqa: N802
        return self._stream("output", kw)

    def InputStream(self, **kw):  # noqa: N802
        return self._stream("input", kw)


def test_mic_or_headset_that_refuses_to_start_keeps_the_fake_mic(tmp_path, monkeypatch):
    sd = _RefusingSD([CABLE_IN, HEADSET, MIC, CABLE_OUT], default_out=1, default_in=2, refuse={2})
    cfg, engine = _audio(tmp_path, monkeypatch, sd)
    assert engine.error is None and engine.cable is not None and engine.cable.stream.active
    assert engine.mic is None and engine.cable.mic is None and engine.mic_name == ""
    assert engine.part_problems == [audio_mod.MIC_BLOCKED_TEXT]
    assert engine.monitor is not None and engine.monitor.stream.active
    sd = _RefusingSD([CABLE_IN, HEADSET, MIC, CABLE_OUT], default_out=1, default_in=2, refuse={1})
    cfg, engine = _audio(tmp_path, monkeypatch, sd)
    assert engine.error is None and engine.cable.stream.active and engine.mic is not None
    assert engine.monitor is None and engine.part_problems == [audio_mod.MONITOR_MISSING_TEXT]
    # le faux micro lui-même refuse : tout est refermé, avec une phrase simple
    sd = _RefusingSD([CABLE_IN, HEADSET, MIC, CABLE_OUT], default_out=1, default_in=2, refuse={0})
    cfg, engine = _audio(tmp_path, monkeypatch, sd)
    assert engine.error == audio_mod.CABLE_BLOCKED_TEXT and engine.cable is None
    assert all(s.closed for s in sd.streams)


class _ReloadableSD(FakeSD):
    """Faux sounddevice qui, comme PortAudio, ne voit un nouvel appareil qu'après relecture."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.plugged = list(self.devices)  # ce qui est vraiment branché
        self.reloads = 0

    def _terminate(self):
        assert not [s for s in self.streams if not s.closed], "un flux ouvert serait coupé"
        self.devices = []

    def _initialize(self):
        self.reloads += 1
        self.devices = list(self.plugged)


def test_restart_sees_a_device_plugged_after_the_launch(tmp_path, monkeypatch):
    """VB-Cable (ou un casque) branché après le lancement : « Relancer le son » le trouve."""
    sd = _ReloadableSD([HEADSET, MIC], default_out=0, default_in=1)
    cfg, engine = _audio(tmp_path, monkeypatch, sd)
    assert engine.cable is None and sd.reloads == 0  # au lancement : liste déjà fraîche
    sd.plugged.append({"name": CABLE_IN[0], "hostapi": 0, "max_input_channels": 0,
                       "max_output_channels": 2, "default_samplerate": 48000.0})
    engine.preview(_tone(0.1), 44100)  # une écoute ouverte est fermée avant la relecture
    engine.start()  # « Relancer le son »
    assert sd.reloads == 1 and engine.cable is not None and engine.cable_name == CABLE_IN[0]
    # un enregistrement en cours (flux ouvert ailleurs) : la liste n'est pas relue
    audio_mod.portaudio_hold()
    try:
        engine.start()
        assert sd.reloads == 1 and engine.cable is not None
    finally:
        audio_mod.portaudio_release()
    engine.start()
    assert sd.reloads == 2
    # un vieux sounddevice sans ces fonctions : on démarre quand même, sans relire
    engine.stop()
    assert audio_mod.refresh_devices() is True
    monkeypatch.setattr(audio_mod, "sd", FakeSD([CABLE_IN, HEADSET], default_out=1))
    assert audio_mod.refresh_devices() is False
    engine.start()
    assert engine.error is None and engine.cable is not None


def test_restart_never_reports_a_fake_breakdown(tmp_path, monkeypatch):
    """Pendant « Relancer le son », les flux sont fermés puis pas encore lancés : la boucle du
    moteur ne doit pas croire à une panne (« Le son s'est arrêté » pour rien)."""
    sd = FakeSD([CABLE_IN, HEADSET, MIC], default_out=1, default_in=2)
    cfg, engine = _audio(tmp_path, monkeypatch, sd)
    seen = []
    real_open = engine._open_monitor

    def open_monitor(*args):  # le faux micro et le micro sont prêts, mais pas encore lancés
        seen.append(engine.dead_outputs())
        real_open(*args)

    monkeypatch.setattr(engine, "_open_monitor", open_monitor)
    engine.start()
    assert seen == [[]] and engine.dead_outputs() == []
    engine.cable.stream.active = False  # après la relance, une vraie panne est vue
    assert engine.dead_outputs() == ["cable"]


class _DeadPortAudioSD(_ReloadableSD):
    """Comme sounddevice : PortAudio refuse de redémarrer une fois, puis accepte."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._initialized = 1
        self.refuse_init = 3  # les 3 essais d'une relance échouent

    def _terminate(self):
        if self._initialized <= 0:
            raise RuntimeError("PortAudio not initialized [PaErrorCode -10000]")
        super()._terminate()
        self._initialized -= 1

    def _initialize(self):
        if self.refuse_init:
            self.refuse_init -= 1
            raise RuntimeError("Error initializing PortAudio")
        super()._initialize()
        self._initialized += 1


def test_portaudio_that_failed_to_restart_is_restarted_next_time(tmp_path, monkeypatch):
    """Une relance où PortAudio ne redémarre pas : la relance suivante le redémarre (sinon plus
    aucun son jusqu'à la fermeture de l'appli)."""
    monkeypatch.setattr(audio_mod.time, "sleep", lambda s: None)
    sd = _DeadPortAudioSD([CABLE_IN, HEADSET], default_out=1)
    monkeypatch.setattr(audio_mod, "sd", sd)
    assert audio_mod.refresh_devices() is False and sd._initialized == 0
    assert audio_mod.refresh_devices() is True and sd._initialized == 1 and sd.devices


def test_default_output_of_windows_going_to_the_fake_mic_is_known(tmp_path, monkeypatch):
    """Sortie par défaut de Windows = le faux micro : le son du PC part chez les coéquipiers."""
    sd = FakeSD([CABLE_IN, HEADSET, MIC], default_out=0, default_in=2)
    cfg, engine = _audio(tmp_path, monkeypatch, sd)
    assert engine.default_is_cable and engine.monitor is None
    assert "Relancer le son" in audio_mod.DEFAULT_IS_CABLE_TEXT
    sd = FakeSD([CABLE_IN, HEADSET, MIC], default_out=1, default_in=2)
    cfg, engine = _audio(tmp_path, monkeypatch, sd)
    assert not engine.default_is_cable and engine.monitor is not None
    assert [d["name"] for d in engine.devices] == [CABLE_IN[0], HEADSET[0], MIC[0]]


def test_levels_for_vu_meters(tmp_path):
    cfg, engine = _bare_audio(tmp_path)
    assert engine.levels() == {"mic": 0.0, "out": 0.0, "music": 0.0, "monitor": 0.0, "preview": 0.0}
    mic = MicSource.__new__(MicSource)
    import collections
    mic.target_rate = mic.rate = 48000
    mic.max_frames = 48000
    mic._chunks = collections.deque()
    mic._count = 0
    mic._lock = threading.Lock()
    mic._phase = 0.0
    engine.cable.mic = mic
    mic.push(np.full(480, 0.3, np.float32))
    engine.play_array(_tone(0.1, 48000, 0.5), 48000)
    engine.cable.mix(480)
    engine.monitor.mix(220)
    levels = engine.levels()
    assert levels["mic"] == pytest.approx(0.3, abs=0.02)
    assert levels["out"] == pytest.approx(0.8, abs=0.03)  # son 0,5 + voix 0,3
    assert levels["monitor"] == pytest.approx(0.25, abs=0.02) and levels["preview"] == 0.0
    engine.play_array(_tone(0.1, 48000, 1.0), 48000, volume=4.0)
    engine.cable.mix(480)
    assert 0.99 < engine.levels()["out"] <= 1.0  # jamais au-dessus de 1
    assert 0.99 < engine.cable.level <= 1.0
    # sans câble : « out » montre le casque
    _, mon_only = _bare_audio(tmp_path, cable=False)
    mon_only.play_array(_tone(0.1), 22050)
    mon_only.monitor.mix(100)
    assert mon_only.levels()["out"] == pytest.approx(0.25, abs=0.02) and mon_only.levels()["mic"] == 0.0


def test_meter_rises_fast_falls_slowly_and_goes_stale():
    meter = audio_mod._Meter()
    assert meter.value(now=10.0) == 0.0
    meter.feed(np.array([0.1, -0.9, 0.2], np.float32), now=10.0)
    assert meter.value(now=10.0) == pytest.approx(0.9)
    meter.feed(np.zeros(64, np.float32), now=10.0 + audio_mod.LEVEL_RELEASE)
    assert meter.value(now=10.0 + audio_mod.LEVEL_RELEASE) == pytest.approx(0.45)  # moitié
    meter.feed(np.full(8, 0.6, np.float32), now=10.3)
    assert meter.value(now=10.3) == pytest.approx(0.6)  # remonte tout de suite
    assert 0.0 < meter.value(now=10.5) < 0.6
    assert meter.value(now=10.3 + audio_mod.LEVEL_STALE + 0.01) == 0.0  # flux arrêté
    meter.feed(np.array([np.nan], np.float32), now=20.0)
    assert meter.value(now=20.0) == 1.0
    meter.feed(np.zeros(0, np.float32), now=30.0)
    assert meter.value(now=30.0) == 0.0


def test_busy_counts_the_headset_alone_but_not_a_headset_that_stopped_playing(tmp_path):
    cfg, engine = _bare_audio(tmp_path, cable=False)
    engine.play_array(_tone(0.2), 44100)
    assert engine.busy  # pas de câble : le casque seul compte
    cfg, engine = _bare_audio(tmp_path)
    t = [50.0]
    engine.cable.clock = engine.monitor.clock = lambda: t[0]
    assert engine.play_array(_tone(0.2), 44100) == pytest.approx(0.2, abs=0.001)
    engine.cable.mix(48000)  # le câble joue ; le casque (débranché) ne demande plus rien
    assert not engine.cable.busy and engine.monitor.busy and engine.busy
    t[0] += 0.2 + audio_mod.VOICE_GRACE + 0.01  # bien après la fin du son
    assert not engine.monitor.busy and not engine.busy
    assert not engine.monitor.mix(100).any()  # le vieux son est jeté, pas rejoué plus tard
    # même sans que personne ne demande « busy » : un flux qui repart ne rejoue pas un vieux son
    engine.monitor.play(np.full((22050, 1), 0.5, np.float32))
    t[0] += 3600
    assert not engine.monitor.mix(100).any() and not engine.monitor._voices


def test_stopped_stream_is_not_busy_and_refuses_new_sounds(tmp_path, monkeypatch):
    sd = FakeSD([CABLE_IN, HEADSET], default_out=1)
    cfg, engine = _audio(tmp_path, monkeypatch, sd)
    assert engine.dead_outputs() == []
    assert engine.play_array(_tone(0.2), 44100) > 0 and engine.monitor.busy
    engine.monitor.stream.active = False  # le casque a été débranché : son flux s'arrête
    assert engine.dead_outputs() == ["monitor"]
    assert not engine.monitor.busy and engine.busy  # le câble joue toujours
    engine.cable.mix(48000)
    assert not engine.busy
    assert engine.monitor.play(np.zeros((10, engine.monitor.channels), np.float32)) == 0.0
    assert engine.play_array(_tone(0.2), 44100) == pytest.approx(0.2, abs=0.001)  # câble seul
    assert not engine.monitor._voices


def test_closed_output_refuses_a_sound_launched_just_before_the_stop(tmp_path, monkeypatch):
    """Un son lancé juste avant l'arrêt du son (fermeture, « Relancer le son ») ne part pas sur
    une sortie fermée : il n'est pas annoncé « joué » et n'appuie aucune touche pour parler."""
    sd = FakeSD([CABLE_IN, HEADSET], default_out=1)
    cfg, engine = _audio(tmp_path, monkeypatch, sd)
    wav = tmp_path / "sounds" / "pads" / "x.wav"
    _write_wav(wav, seconds=0.2, rate=48000)
    real_load = engine.library.load

    def slow_load(path, rate, channels):  # décodage long : l'appli se ferme pendant ce temps
        engine.stop()
        return real_load(path, rate, channels)

    monkeypatch.setattr(engine.library, "load", slow_load)
    assert engine.play_file(wav) == 0.0
    mixer = OutputMixer(None, 1.0, samplerate=48000, channels=2, open_stream=False)
    assert mixer.alive and mixer.play(np.zeros((10, 2), np.float32)) > 0  # sans flux : vivant
    mixer.close()
    assert not mixer.alive and mixer.play(np.zeros((10, 2), np.float32)) == 0.0
    assert not mixer.busy


def test_a_microphone_or_output_that_stops_is_noticed(tmp_path, monkeypatch):
    """Le micro qui s'arrête (ou un flux « actif » dont le rappel ne vient plus) est signalé."""
    sd = FakeSD([CABLE_IN, HEADSET, MIC], default_out=1, default_in=2)
    cfg, engine = _audio(tmp_path, monkeypatch, sd)
    assert engine.mic is not None and engine.dead_outputs() == []
    # une exception dans le rappel du micro ne remonte jamais (sinon le flux meurt pour de bon)
    engine.mic.push = lambda mono: 1 / 0
    engine.mic._callback(np.zeros((480, 1), np.float32), 480, None, None)
    assert engine.mic.callback_errors == 1
    now = engine.mic.last_callback
    assert not engine.mic.stopped(now + 1.0)  # un micro muet n'est pas en panne
    assert engine.mic.stopped(now + audio_mod.CALLBACK_STALL + 0.1)  # plus aucun bloc
    engine.mic.stream.active = False  # flux du micro arrêté
    assert engine.dead_outputs() == ["mic"]
    engine.mic.stream.active = True
    engine.mic.last_callback = 0.0  # pas encore démarré : pas compté
    assert engine.dead_outputs() == []
    # sortie « active » dont le rappel ne vient plus (MME après un retrait)
    out = np.empty((480, 2), np.float32)
    engine.monitor._callback(out[:, :engine.monitor.channels], 480, None, None)
    t = engine.monitor.last_callback
    assert not engine.monitor.stalled(t + 0.5) and engine.monitor.stalled(t + audio_mod.CALLBACK_STALL + 0.1)
    # mixage qui plante à chaque bloc : le faux micro ne joue que du silence, c'est une panne
    engine.cable.mic = types.SimpleNamespace(read=lambda frames: 1 / 0)
    for _ in range(audio_mod.CALLBACK_FAILS):
        engine.cable._callback(out, 480, None, None)
    assert "cable" in engine.dead_outputs() and "mic" not in engine.dead_outputs()


@pytest.mark.parametrize("name, expected", [
    ("CABLE Input (VB-Audio Virtual Cable)", True),
    ("CABLE In 16ch (VB-Audio Virtual Cable)", True),
    ("CABLE In 16ch (VB-Audio Virtual", True),  # nom coupé par MME
    ("CABLE-A Input (VB-Audio Cable A)", True),
    ("CABLE-B Input", True),
    ("Hi-Fi Cable Input (VB-Audio Hi-Fi Cable)", True),
    ("VoiceMeeter VAIO3 Input (VB-Audio VoiceMeeter VAIO3)", True),
    ("Voicemeeter In 1 (VB-Audio Voicemeeter VAIO)", True),
    ("Casque (Realtek(R) Audio)", False),
    ("Haut-parleurs (USB Audio Device)", False),
    ("Speakers (Cable Matters USB Audio)", False),
    ("Écouteurs (Galaxy Buds Stereo)", False),
])
def test_leads_to_mic_knows_the_virtual_cable_family(name, expected):
    assert audio_mod.leads_to_mic(name) is expected


def test_preview_fallback_never_picks_a_cable_twin_or_an_alias_of_the_cable(tmp_path, monkeypatch):
    twin = ("CABLE In 16ch (VB-Audio Virtual Cable)", 0, 16)
    mapper = ("Mappeur de sons Microsoft - Output", 0, 2)
    # sortie par défaut de Windows = le câble : son jumeau 16 canaux et le « Mappeur » y mènent
    sd = FakeSD([CABLE_IN, twin, mapper, MIC], default_out=0, default_in=3)
    cfg, engine = _audio(tmp_path, monkeypatch, sd, monitor_enabled=False)
    assert engine.preview(_tone(0.5), 44100) == 0.0
    assert "casque" in engine.preview_error and _out_devices(sd) == [0]
    # avec un vrai casque en plus (rangé après) : c'est lui, pas le Mappeur
    sd = FakeSD([CABLE_IN, twin, mapper, MIC, HEADSET], default_out=0, default_in=3)
    cfg, engine = _audio(tmp_path, monkeypatch, sd, monitor_enabled=False)
    assert engine.preview(_tone(0.5), 44100) > 0 and engine.preview_name == HEADSET[0]
    # sortie par défaut normale : le Mappeur reste un choix possible
    sd = FakeSD([CABLE_IN, mapper, MIC], default_out=1, default_in=2)
    cfg, engine = _audio(tmp_path, monkeypatch, sd, monitor_enabled=False)
    assert engine.preview(_tone(0.5), 44100) > 0 and engine.preview_name == mapper[0]


def test_preview_never_raises_on_strange_input(tmp_path, monkeypatch):
    sd = FakeSD([CABLE_IN, HEADSET], default_out=1)
    cfg, engine = _audio(tmp_path, monkeypatch, sd)
    for x, sr in ([[0.1, 0.2], [0.3]], 44100), (_tone(0.1), 0.5), (np.zeros((100, 0), np.float32), 44100), \
            (_tone(0.1), "44100"), (object(), 44100), (_tone(0.1), 10 ** 400):
        assert engine.preview(x, sr) == 0.0 and engine.preview_error
        assert not engine.previewing
    monkeypatch.setattr(engine.library, "load", lambda *a: 1 / 0)  # erreur imprévue
    assert engine.preview(tmp_path / "x.wav") == 0.0 and engine.preview_error == "Impossible d'écouter ce son."
    for bad in (np.zeros((100, 0), np.float32), [[0.1, 0.2], [0.3]]):
        with pytest.raises(audio_mod.LibraryError):
            engine.play_array(bad, 44100)
    assert not engine.busy
    with pytest.raises(audio_mod.LibraryError):
        engine.play_array(_tone(0.1), 0.5)


def test_numpy_sample_rates_are_accepted(tmp_path, monkeypatch):
    sd = FakeSD([CABLE_IN, HEADSET], default_out=1)
    cfg, engine = _audio(tmp_path, monkeypatch, sd)
    for sr in (np.int64(44100), np.int32(44100), np.float64(44100.0), 44100.0):
        assert engine.play_array(_tone(0.1), sr) == pytest.approx(0.1, abs=0.001)
        assert engine.preview(_tone(0.1), sr) == pytest.approx(0.1, abs=0.001)


def test_a_faulty_voice_never_stops_the_audio_callback(tmp_path):
    mixer = OutputMixer(None, 1.0, samplerate=48000, channels=2, open_stream=False)
    assert mixer.play(np.zeros((100, 0), np.float32)) == 0.0  # refusée à l'entrée
    assert mixer.play(np.zeros(100, np.float32)) == 0.0
    assert mixer.play(np.full((100, 1), 0.2, np.float32)) > 0  # mono : accepté, joué partout
    mixer._voices.append([np.zeros((100, 3), np.float32), 0, 1.0, 1e18])  # glissée de force
    mixer._voices.append([np.full((100, 2), 0.25, np.float32), 0, 1.0, 1e18])
    out = np.empty((64, 2), np.float32)
    mixer._callback(out, 64, None, None)
    assert np.allclose(out, 0.45)  # les deux bonnes voix jouent, la fautive est jetée
    assert len(mixer._voices) == 2
    mixer.mic = types.SimpleNamespace(read=lambda frames: 1 / 0)  # micro qui plante
    mixer._callback(out, 64, None, None)
    assert not out.any()  # du silence, mais pas d'exception : le flux continue


def test_preview_reopens_a_dead_stream(tmp_path, monkeypatch):
    sd = FakeSD([CABLE_IN, HEADSET], default_out=1)
    cfg, engine = _audio(tmp_path, monkeypatch, sd, monitor_enabled=False)
    assert engine.preview(_tone(0.2), 44100) > 0
    first = engine._preview.stream
    first.active = False  # casque débranché puis rebranché
    assert engine.preview(_tone(0.2), 44100) > 0
    assert engine._preview.stream is not first and first.closed and engine._preview.stream.active
    assert engine.previewing and engine.preview_error is None


def test_set_volumes_reads_the_preview_mixer_once(tmp_path):
    """Un autre thread peut enlever l'aperçu entre deux lignes : on ne le lit qu'une fois."""
    mixer = OutputMixer(None, 1.0, samplerate=48000, channels=2, open_stream=False)

    class Racy(AudioEngine):
        reads = 0

        @property
        def _preview(self):
            Racy.reads += 1
            return mixer if Racy.reads == 1 else None

        @_preview.setter
        def _preview(self, value):
            pass

    cfg = Config(tmp_path / "config.json")
    engine = Racy(cfg, SoundLibrary(cfg.sounds_path))
    Racy.reads = 0
    cfg["preview_volume"] = 0.3
    engine.set_volumes()
    assert mixer.volume == 0.3


# ------------------------------------------------------------------ « tu parles » : un seul détecteur
RATE = 48000
BLOCK = 480


def _speech(seconds, level_db, seed=0):
    """Pseudo-voix : harmoniques à ~120 Hz, syllabes de ~180 ms séparées de petits silences."""
    rng = np.random.default_rng(seed)
    t = np.arange(int(seconds * RATE)) / RATE
    f0 = 120.0 * (1 + 0.05 * np.sin(2 * np.pi * 0.7 * t))
    ph = 2 * np.pi * np.cumsum(f0) / RATE
    vowel = sum(np.sin(k * ph + rng.uniform(0, 6)) / k ** 0.7 for k in range(1, 25))
    syll = np.clip(np.sin(2 * np.pi * 2.5 * t), 0, None) ** 0.5
    x = vowel * syll
    active = syll > 0.3
    x *= 10 ** (level_db / 20) / np.sqrt(np.mean(x[active] ** 2))
    return x.astype(np.float32), active


def _noise(seconds, level_db, seed=1, lowpass=0):
    x = np.random.default_rng(seed).standard_normal(int(seconds * RATE))
    if lowpass:  # ventilateur : plus de graves qu'un souffle
        x = np.convolve(x, np.ones(lowpass) / lowpass, "same")
    x *= 10 ** (level_db / 20) / np.sqrt(np.mean(x ** 2))
    return x.astype(np.float32)


def _live_cable(radio=False):
    cable = OutputMixer(None, 1.0, mic=_bare_mic(max_latency=60.0), samplerate=RATE,
                        channels=2, open_stream=False)
    if radio:
        from wt_soundboard import livefx
        cable.radio = livefx.RadioVoice(RATE, seed=1)
    return cable


def _feed(cable, x):
    """Pousse ``x`` bloc par bloc ; rend (« tu parles » du mixeur, porte de l'effet) par bloc."""
    talk, gate = [], []
    for i in range(0, len(x) - BLOCK + 1, BLOCK):
        cable.mic.push(x[i:i + BLOCK])
        cable.mix(BLOCK)
        talk.append(cable.talking)
        gate.append(bool(cable.radio is not None and cable.radio.talking))
    return np.array(talk), np.array(gate)


def _during(active, flags, skip=0.06):
    """Part des blocs « en pleine syllabe » (après ``skip`` s) où le drapeau est levé."""
    blocks = active[:len(flags) * BLOCK].reshape(-1, BLOCK).all(axis=1)
    lead = int(skip * RATE / BLOCK)
    starts = np.flatnonzero(np.diff(blocks.astype(int)) == 1) + 1
    for s in starts:
        blocks[s:s + lead] = False
    return float(flags[blocks].mean())


def test_weak_voice_counts_as_talking_once_the_quiet_room_is_known():
    """RADIO-1 : micro réglé un peu bas (voix à -42 dBFS, barre du micro vers 40 %), pièce calme
    (-65 dBFS). Le seuil se place tout seul au-dessus du bruit de fond : la voix compte comme
    « tu parles » pendant toute la phrase, et la porte de l'effet radio ne bat plus."""
    cable = _live_cable(radio=True)
    room = _noise(3.5, -65)
    _feed(cable, room)
    assert cable.voice_level_db == pytest.approx(-55.0, abs=0.6)  # bruit + 10 dB, borné à -55
    voice, active = _speech(6.0, -42.0)
    talk, gate = _feed(cable, voice + _noise(6.0, -65, seed=2))
    assert cable.radio.threshold_db == pytest.approx(cable.voice_level_db, abs=0.5)
    assert _during(active, talk) > 0.97
    assert _during(active, gate) > 0.97      # avant : la porte n'était ouverte que ~40 % du temps
    assert _during(active, gate & talk) > 0.97   # voyant et effet d'accord


def test_effect_switched_off_then_on_again_gets_the_automatic_threshold_too():
    """Effet radio coupé puis rallumé : le nouvel effet part du réglage (-40 dB) et doit lui
    aussi recevoir le seuil automatique. Avant, le mixeur se souvenait de l'id() de l'ancien
    effet : le nouveau, rangé à la même adresse, gardait -40 dB (la voix faible rebattait)."""
    import gc
    from wt_soundboard import livefx
    cable = _live_cable(radio=True)
    _feed(cable, _noise(3.5, -65))
    assert cable.radio.threshold_db == pytest.approx(-55.0, abs=0.6)
    for k in range(6):
        cable.radio = None          # comme AudioEngine._reconcile_radio quand on décoche
        cable.release_radio(0.0)
        gc.collect()
        cable.radio = livefx.RadioVoice(RATE, seed=1, threshold_db=-40.0)  # nouvel effet
        _feed(cable, _noise(0.05, -65, seed=10 + k))
        assert cable.radio.threshold_db == pytest.approx(cable.voice_level_db, abs=0.5), k


def test_fan_noise_never_counts_as_talking():
    """Piège : un ventilateur à -46 dBFS. Un seuil fixe baissé à -46 dB ouvrirait la porte 40 %
    du temps ; le seuil automatique reste à -40 dB (bruit + 10 dB, jamais plus haut que le
    réglage) : ni « tu parles », ni porte ouverte, ni musique baissée."""
    cable = _live_cable(radio=True)
    talk, gate = _feed(cable, _noise(12.0, -46, lowpass=12))
    assert not talk.any() and not gate.any()
    assert cable.voice_level_db == pytest.approx(-40.0)


def test_threshold_follows_a_room_that_gets_noisy():
    """Pièce calme, puis le ventilateur du PC démarre (-46 dBFS) : le seuil remonte en ~3 s ;
    ensuite, le bruit seul ne compte plus comme « tu parles »."""
    cable = _live_cable(radio=True)
    _feed(cable, _noise(4.0, -65))
    assert cable.voice_level_db < -50
    talk, gate = _feed(cable, _noise(12.0, -46, seed=4, lowpass=12))
    rise = 5.0  # NOISE_WINDOWS fenêtres + maintien + marge
    after = int(rise * RATE / BLOCK)
    assert cable.voice_level_db == pytest.approx(-40.0)
    assert not talk[after:].any() and not gate[after:].any()


def test_a_mic_that_gives_only_zeros_keeps_the_usual_threshold():
    """Micro qui ne rend que des zéros entre les mots (suppression de bruit du pilote) : on ne
    connaît pas le bruit de fond, le seuil reste celui du réglage (-40 dB)."""
    cable = _live_cable()
    _feed(cable, np.zeros(int(4 * RATE), np.float32))
    assert cable.voice_level_db == pytest.approx(-40.0)
    voice, _active = _speech(1.0, -26.0)
    _feed(cable, np.concatenate([voice, np.zeros(int(3.5 * RATE), np.float32)]))
    assert cable.voice_level_db == pytest.approx(-40.0)
    cable.voice_threshold = 10 ** (-30 / 20)  # radio_threshold_db : toujours le plafond
    _feed(cable, _noise(3.5, -65))
    assert cable.voice_level_db == pytest.approx(-55.0, abs=0.6)
    cable.voice_threshold = 10 ** (-60 / 20)
    assert cable.voice_level_db == pytest.approx(-60.0)


def test_talking_is_the_same_with_or_without_the_radio_effect(tmp_path):
    """RADIO-4 : le voyant « Tu parles » (engine.voice_talking) suit le même détecteur que la
    musique, que l'effet radio soit allumé ou non : le même micro donne le même voyant."""
    voice, _active = _speech(4.0, -42.0, seed=3)
    x = np.concatenate([_noise(3.5, -65), voice + _noise(4.0, -65, seed=5)])
    flags = []
    for radio in (False, True):
        _cfg, engine = _bare_audio(tmp_path, monitor=False)
        engine.cable = _live_cable(radio=radio)
        seen = []
        for i in range(0, len(x) - BLOCK + 1, BLOCK):
            engine.cable.mic.push(x[i:i + BLOCK])
            engine.cable.mix(BLOCK)
            seen.append(engine.voice_talking)
        flags.append(np.array(seen))
    assert np.array_equal(flags[0], flags[1]) and flags[0].mean() > 0.3
    engine.cable.mic = None
    assert not engine.voice_talking  # plus de micro : personne ne parle


def test_listen_without_the_fake_mic_uses_the_same_automatic_threshold():
    floor = audio_mod.noise_floor(_noise(2.0, -65), RATE)
    assert 10 * np.log10(floor) == pytest.approx(-65.0, abs=1.0)
    assert audio_mod.noise_floor(np.zeros(RATE, np.float32), RATE) is None
    top = 10 ** (-40 / 20)
    assert audio_mod.voice_auto_level(None, top) == top
    assert 20 * np.log10(audio_mod.voice_auto_level(floor, top)) == pytest.approx(-55.0, abs=1.0)
    assert audio_mod.voice_auto_level(10 ** (-46 / 10), top) == top


def test_music_status_says_when_the_app_plays_nothing(tmp_path):
    """MUSIQUE-1 : la source est branchée mais ne reçoit que du silence : music_status le dit
    (``silent``) et sa phrase n'annonce plus que les coéquipiers entendent la musique."""
    from wt_soundboard import appaudio
    cfg, engine = _bare_audio(tmp_path, monitor=False)
    cfg.data.update(music_enabled=True, music_app="Spotify.exe")
    engine._music_avail = (True, "")
    source = appaudio.AppAudioSource("Spotify.exe", 48000)
    source.attached = True
    stream = appaudio._Stream(48000, 0.2)
    source._live = (stream,)
    engine._music = source
    status = engine.music_status()
    assert status["attached"] and status["silent"] is False
    assert status["status"] == "Spotify : branché, tes coéquipiers entendent la musique."
    stream.last_sound -= 4.0  # plus aucun son depuis 4 s (coupé dans le mélangeur de Windows)
    status = engine.music_status()
    assert status["attached"] and status["silent"] is True
    assert status["status"] == appaudio._msg_silent("Spotify")
    stream.on_data(np.full(960, 0.2, np.float32).tobytes())  # la musique reprend
    assert engine.music_status()["silent"] is False


def test_own_sounds_are_copied_for_the_capture_of_the_pc_sound(tmp_path, monkeypatch):
    """CAPTURE-2 (branchement) : ce que l'appli joue au casque (écoute permanente et aperçu)
    est copié vers la capture du son du PC (``own_sound_tap``), qui le retire de ce qu'elle
    garde. Le faux micro, lui, n'est jamais copié (il porte aussi la musique de fond)."""
    sd = FakeSD([CABLE_IN, HEADSET, MIC, CABLE_OUT], default_out=1, default_in=2)
    cfg, engine = _audio(tmp_path, monkeypatch, sd, monitor_enabled=True)
    assert engine.monitor is not None and engine.cable is not None
    seen: list[tuple[str, int, int]] = []
    engine.monitor.mix(64)  # rien de posé : rien ne se passe
    engine.own_sound_tap = lambda block, rate, source: seen.append((source, rate, len(block)))
    engine.monitor.mix(64)
    engine.cable.mix(64)
    assert seen == [("monitor", engine.monitor.samplerate, 64)]
    assert engine.cable.out_tap is None
    engine.preview(_tone(0.2), 44100)
    engine._preview.mix(32)
    assert seen[-1] == ("preview", engine._preview.samplerate, 32)
    # une copie qui plante ne coupe jamais le son : elle est seulement débranchée
    def boom(*_a):
        raise RuntimeError("capture cassée")

    engine.own_sound_tap = boom
    assert engine.monitor.mix(16).shape == (16, engine.monitor.channels)
    assert engine.monitor.out_tap is None
    engine.stop()
