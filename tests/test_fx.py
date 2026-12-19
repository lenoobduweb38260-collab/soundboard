"""Tests rapides des effets dramatiques (wt_soundboard.fx) : forme, durée, crête, pas de NaN,
déterminisme, graines différentes, entrées difficiles, pack par défaut, scipy paresseux.

Aucun son externe : la « voix » est une pseudo-voix calculée (syllabes séparées par de vrais zéros).
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
import wave
from pathlib import Path

import numpy as np
import pytest

from wt_soundboard import fx
from wt_soundboard.fx import battle, cine, foley, scenes, voicefx

ROOT = Path(__file__).resolve().parent.parent
SR = 44100
CEIL = 10 ** (scenes.CEILING_DB / 20)


def synth_voice(sr: int = 44100, dur: float = 1.5, f0: float = 118.0) -> np.ndarray:
    """Pseudo-voix : harmoniques pondérées par 3 formants, 4-5 syllabes, silences = zéros exacts."""
    n = int(dur * sr)
    t = np.arange(n) / sr
    ph = 2 * np.pi * np.cumsum(f0 * (1 + 0.08 * np.sin(2 * np.pi * 1.3 * t))) / sr
    y = np.zeros(n)
    phases = np.random.default_rng(1).uniform(0, 2 * np.pi, 45)   # phases étalées : crête d'une vraie voix
    for h in range(1, 45):
        f = h * f0
        if f > 0.45 * sr:
            break
        amp = sum(g * np.exp(-0.5 * ((f - fc) / bw) ** 2)
                  for fc, bw, g in ((600, 160, 1.0), (1300, 220, 0.6), (2700, 320, 0.35))) + 0.02
        y += amp / h ** 0.3 * np.sin(h * ph + phases[h])
    env = np.zeros(n)
    on = 0.05
    while on + 0.22 < dur:
        m = (t >= on) & (t < on + 0.22)
        env[m] = np.hanning(int(m.sum())) ** 0.5
        on += 0.30
    y *= env
    return (0.8 * y / np.max(np.abs(y))).astype(np.float32)


@pytest.fixture(scope="module")
def voice() -> np.ndarray:
    return synth_voice()


@pytest.fixture(scope="module")
def warm(voice) -> None:
    """Premier calcul (chargement de scipy) fait une fois, hors des mesures de temps."""
    fx.apply_scene(voice, SR, "tir", seed=0)


def check_audio(y: np.ndarray, sr: int) -> None:
    assert isinstance(y, np.ndarray) and y.dtype == np.float32 and y.ndim == 1
    assert sr == SR
    assert np.all(np.isfinite(y))


# ---------------------------------------------------------------------------------------------
# Import paresseux, libellés
# ---------------------------------------------------------------------------------------------
def test_import_does_not_load_scipy():
    code = (
        "import sys\n"
        "import wt_soundboard.fx as fx\n"
        "assert 'scipy' not in sys.modules, 'scipy chargé par import'\n"
        "assert fx.SCENES['tir']['label'] and fx.VOICE_STYLES['radio']['label'] and fx.EFFECTS['canon']['label']\n"
        "ok = fx.available()\n"
        "assert 'scipy' not in sys.modules, 'scipy chargé par available()'\n"
        "print('OK', ok)\n"
    )
    r = subprocess.run([sys.executable, "-c", code], cwd=str(ROOT), capture_output=True, text=True,
                       timeout=60)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "OK True"


def test_no_sys_path_hack_and_no_toplevel_scipy():
    for p in (ROOT / "wt_soundboard" / "fx").glob("*.py"):
        src = p.read_text(encoding="utf-8")
        assert "sys.path" not in src, p.name
        for line in src.splitlines():
            assert not line.startswith(("import scipy", "from scipy")), (p.name, line)


def test_labels():
    assert list(fx.SCENES) == ["tir", "cinema", "bataille", "alerte"]
    assert tuple(fx.SCENES) == scenes.SCENES
    assert set(fx.VOICE_STYLES) == {"radio", "urgence", "chef", "megaphone", "double", "sonne"}
    assert {v[0] for v in fx._STYLES.values()} == set(voicefx.VOICE_FX)
    wanted = {"canon", "culasse", "douille", "rechargement", "trappe", "alarme", "rafale", "explosion",
              "ricochet", "obus", "tambour", "impact", "radio_clic"}
    assert wanted <= set(fx.EFFECTS)
    for table in (fx.SCENES, fx.VOICE_STYLES, fx.EFFECTS, fx.DEFAULT_PACK):
        for key, item in table.items():
            assert key == key.lower() and " " not in key
            assert isinstance(item["label"], str) and 3 <= len(item["label"]) <= 40
            assert isinstance(item["desc"], str) and len(item["desc"]) >= 15
    labels = [v["label"] for v in fx.EFFECTS.values()]
    assert len(set(labels)) == len(labels)
    assert {v["event"] for v in fx.DEFAULT_PACK.values()} == {"reload", "ready"}
    # chaque bruitage annoncé a bien une source dans les modules
    mods = {"foley": foley, "cine": cine, "battle": battle}
    for key, src in fx._SOURCES.items():
        assert src[1] in mods[src[0]].SOUNDS, key


def test_recipe_kept():
    """Les réglages validés (RECIPE) n'ont pas bougé pendant le portage."""
    r = scenes.RECIPE
    assert (r["tir_urgency"], r["tir_intercom"]) == (0.35, 0.10)
    assert (r["cine_commander"], r["cine_doubled"], r["cine_rmix"], r["cine_echo"]) == (0.25, 0.0, 0.15, (1, 0.30))
    assert (r["bat_urgency"], r["bat_intercom"], r["alerte_urgency"]) == (0.45, 0.0, 0.5)
    assert (r["voice_crest_db"], r["duck0_engine_db"]) == (11.5, -12.0)
    assert (r["bat_static_db"], r["bat_static_cap_db"], r["bat_squelch_in_db"]) == (-26.0, -9.0, -6.0)
    assert r["tir_engine"] == (1.45, 0.6) and r["squelch_gap"] == 0.005 and r["alerte_v1_explosion"] is True
    assert (scenes.TARGET_LUFS, scenes.CEILING_DB, scenes.VREF_DB) == (-16.0, -1.6, -24.0)
    assert (scenes.RATIO_MIN, scenes.RATIO_SPEECH_MIN, scenes.RATIO_100_MIN, scenes.MAX_TOTAL) == (15.0, 12.5, 6.0, 3.94)


# ---------------------------------------------------------------------------------------------
# Scènes
# ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize("scene", list(fx.SCENES))
def test_scene_rules(scene, voice, warm, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    before = voice.copy()
    t0 = time.perf_counter()
    y, sr = fx.apply_scene(voice, SR, scene, seed=3)
    elapsed = time.perf_counter() - t0
    assert elapsed < 3.0, f"{scene} : {elapsed:.2f} s pour une voix de 1,5 s"
    check_audio(y, sr)
    assert np.array_equal(voice, before)                      # l'entrée n'est pas modifiée
    assert 2.0 <= len(y) / SR <= 4.5
    assert float(np.max(np.abs(y))) <= CEIL + 1e-4
    assert abs(scenes.lufs(y) + 16.0) <= 0.3
    # même graine -> même son, et c'est bien le mixeur d'origine qui est appelé
    y2, info = scenes.render_scene(voice, SR, scene, 3)
    assert np.array_equal(y, y2)
    assert info["intro_s"] <= 1.2 + 1e-6 and info["tail_s"] <= 1.2 + 1e-6
    assert info["voice_bed_ratio_min_db"] >= 12.0
    assert info["voice_bed_ratio_speech_min_db"] >= 12.0
    assert info["nan"] is False
    for e in info["events"]:                                  # gros événements hors de la voix
        if e["role"] == "avant":
            assert e["t0"] < info["voice_start_s"]
        if e["role"] == "apres":
            assert e["t0"] >= info["voice_end_s"]
    # autre graine -> autre habillage (l'intro change)
    y3, _ = fx.apply_scene(voice, SR, scene, seed=4)
    a, b = int(0.02 * SR), int(0.6 * SR)
    assert abs(np.corrcoef(y[a:b], y3[a:b])[0, 1]) < 0.9
    assert list(tmp_path.iterdir()) == []                     # aucun fichier écrit


def test_scene_intensity_lowers_effects(voice):
    _, a = scenes.render_scene(voice, SR, "bataille", 3003, intensity=1.0)
    _, b = scenes.render_scene(voice, SR, "bataille", 3003, intensity=0.45)
    assert b["voice_bed_ratio_mean_db"] > a["voice_bed_ratio_mean_db"]
    assert b["voice_fx"][0][1] < a["voice_fx"][0][1]
    y, sr = fx.apply_scene(voice, SR, "tir", seed=1, intensity=0.0)
    check_audio(y, sr)
    y, sr = fx.apply_scene(voice, SR, "tir", seed=1, intensity="beaucoup")   # valeur idiote : recette normale
    check_audio(y, sr)


def test_scene_empty_silent_unknown():
    for bad in (np.zeros(0, np.float32), np.zeros(SR, np.float32), np.full(100, np.nan), []):
        with pytest.raises(fx.FxError) as e:
            fx.apply_scene(bad, SR, "tir")
        assert "vide" in str(e.value)
    with pytest.raises(fx.FxError):
        fx.apply_scene(synth_voice(dur=0.5), SR, "inconnue")
    with pytest.raises(fx.FxError):
        fx.apply_scene(synth_voice(dur=0.5), SR, ["tir"])
    with pytest.raises(fx.FxError):
        fx.apply_scene(synth_voice(dur=0.5), 0, "tir")
    with pytest.raises(fx.FxError):
        fx.apply_scene(np.zeros((3, 3, 3)), SR, "tir")
    with pytest.raises(fx.FxError) as e:
        fx.apply_scene(np.ones(int((fx.MAX_SECONDS + 1) * 8000), np.float32) * 0.1, 8000, "tir")
    assert "long" in str(e.value)
    assert isinstance(fx.FxError("x"), ValueError)
    with pytest.raises(scenes.SilentVoice):
        scenes.trim_voice(np.zeros(1000), SR)


@pytest.mark.parametrize("n,scene", [(1, "tir"), (2, "cinema"), (50, "bataille"), (300, "alerte"),
                                      (500, "tir"), (900, "cinema"), (2205, "bataille")])
def test_scene_very_short_input(n, scene, voice):
    x = voice[6000:6000 + n] + np.float32(1e-3)
    y, sr = fx.apply_scene(x, SR, scene, seed=n)
    check_audio(y, sr)
    assert 0.8 <= len(y) / SR <= 3.0
    assert float(np.max(np.abs(y))) <= CEIL + 1e-4


def test_scene_stereo_int16_nan(voice):
    ref, _ = fx.apply_scene(voice, SR, "tir", seed=2)
    st = np.stack([voice, voice], axis=1)                     # (n, 2)
    y, sr = fx.apply_scene(st, SR, "tir", seed=2)
    check_audio(y, sr)
    assert np.array_equal(y, ref)
    y, _ = fx.apply_scene(st.T, SR, "tir", seed=2)            # (2, n)
    assert np.array_equal(y, ref)
    y, sr = fx.apply_scene((voice * 32767).astype(np.int16), SR, "tir", seed=2)
    check_audio(y, sr)
    assert len(y) == pytest.approx(len(ref), abs=200)
    bad = voice.copy()
    bad[100:200] = np.nan
    bad[300] = np.inf
    y, sr = fx.apply_scene(bad, SR, "tir", seed=2)
    check_audio(y, sr)
    padded = np.concatenate([np.zeros(SR // 2, np.float32), voice, np.zeros(SR // 2, np.float32)])
    y, _ = fx.apply_scene(padded, SR, "tir", seed=2)          # les silences de bord sont rognés
    assert len(y) == pytest.approx(len(ref), abs=int(0.08 * SR))


def test_scene_on_non_voice_sound():
    """« Habiller n'importe quel son » : un train de clics très pointu passe sans plantage. Le niveau peut
    rester un peu sous -16 LUFS (le limiteur n'écrase pas tout), jamais au-dessus du plafond."""
    x = np.zeros(int(1.2 * SR), np.float32)
    x[::2205] = 0.9
    y, sr = fx.apply_scene(x, SR, "bataille", seed=1)
    check_audio(y, sr)
    assert float(np.max(np.abs(y))) <= CEIL + 1e-4
    assert -19.0 <= scenes.lufs(y) <= -15.7


@pytest.mark.parametrize("rate,scene", [(8000, "tir"), (16000, "cinema"), (48000, "bataille"),
                                         (48000, "alerte"), (22051, "tir")])
def test_scene_other_sample_rates(rate, scene):
    x = synth_voice(rate, 1.2)
    y, sr = fx.apply_scene(x, rate, scene, seed=5)
    check_audio(y, sr)
    assert 2.0 <= len(y) / SR <= 4.5
    assert abs(scenes.lufs(y) + 16.0) <= 0.3
    assert float(np.max(np.abs(y))) <= CEIL + 1e-4


def test_scene_long_voice_is_not_cut():
    """Correction du portage : l'original coupait tout à 4,5 s. La voix est gardée entière et le fond
    (rallongé par blocs au-delà de ce que le générateur sait faire) la suit jusqu'au bout."""
    x = synth_voice(SR, 7.4)
    y, info = scenes.render_scene(x, SR, "cinema", 4, return_stems=True)
    assert info["voice_len_s"] > 7.0                                         # (silences de bord rognés)
    assert info["dur_s"] > 8.05                                              # plus long qu'un bloc de fond (8 s)
    assert len(y) / SR >= info["intro_s"] + info["voice_len_s"] + 0.5
    assert np.all(np.isfinite(y)) and abs(info["lufs"] + 16.0) <= 0.3
    i0, i1 = info["voice_i0"], info["voice_i1"]
    last = info["_voice"][i1 - SR // 2: i1]
    assert float(np.sqrt(np.mean(last.astype(np.float64) ** 2))) > 1e-3     # la fin de la voix est là
    bed = info["_bed"].astype(np.float64)
    rms = [float(np.sqrt(np.mean(bed[a:a + SR // 2] ** 2))) for a in range(i0, i1 - SR // 2, SR // 2)]
    assert min(rms) > 0.05 * max(rms)                                        # pas de trou dans le fond


def test_long_bed_blocks():
    short = scenes._long_bed(battle.engine_roar, 2.0, 10.0, 7, rev=1.45, swell=0.6)
    assert np.array_equal(short, battle.engine_roar(seed=7, dur=2.0, rev=1.45, swell=0.6))   # chemin d'origine
    y = scenes._long_bed(battle.radio_static, 13.0, 4.0, 7)
    assert y.dtype == np.float32 and len(y) == int(round(13.0 * SR)) and np.all(np.isfinite(y))
    assert float(np.max(np.abs(y))) <= 1.3
    assert np.array_equal(y, scenes._long_bed(battle.radio_static, 13.0, 4.0, 7))
    eng = scenes._long_bed(battle.engine_roar, 5.0, 2.0, 7, rev=1.2, swell=0.0).astype(np.float64)
    rms = [float(np.sqrt(np.mean(eng[a:a + SR // 4] ** 2))) for a in range(0, len(eng) - SR // 2, SR // 4)]
    assert min(rms) > 0.4 * max(rms)                                         # raccords sans creux
    assert len(battle.battle_bed(seed=0, dur=11.0)) == 10 * SR               # (l'original plantait ici)


# ---------------------------------------------------------------------------------------------
# Styles de voix
# ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize("style", list(fx.VOICE_STYLES))
def test_voice_style(style):
    rate = 24000
    x = synth_voice(rate, 1.3)
    y, sr = fx.apply_voice_style(x, rate, style, 0.6, seed=1)
    check_audio(y, sr)
    assert float(np.max(np.abs(y))) <= 0.98 + 1e-6
    assert 0.85 * 1.3 <= len(y) / SR <= 1.3 + 0.36
    y2, _ = fx.apply_voice_style(x, rate, style, 0.6, seed=1)
    assert np.array_equal(y, y2)
    y3, _ = fx.apply_voice_style(x, rate, style, 0.6, seed=2)
    assert len(y3) != len(y) or not np.array_equal(y, y3)
    # dose 0 : la voix d'origine, seulement passée à 44 100 Hz
    y0, _ = fx.apply_voice_style(x, rate, style, 0.0)
    ref = scenes.resample(x.astype(np.float64), rate, SR)
    assert len(y0) == len(ref) and float(np.max(np.abs(y0 - ref))) < 1e-4
    # même niveau perçu que l'entrée (sauf « sonne », qui étouffe volontairement le début)
    if style != "sonne":
        assert abs(voicefx.loudness_db(y, SR) - voicefx.loudness_db(ref, SR)) < 1.5


def test_voice_style_durations():
    x = synth_voice(SR, 1.3)
    n = len(x)
    assert 0.90 * n <= len(fx.apply_voice_style(x, SR, "urgence", 1.0)[0]) <= 0.975 * n
    assert n < len(fx.apply_voice_style(x, SR, "megaphone", 0.5)[0]) <= n + int(0.301 * SR)
    assert n <= len(fx.apply_voice_style(x, SR, "double", 0.5)[0]) <= n + int(0.031 * SR)
    for style in ("radio", "chef", "sonne"):
        assert abs(len(fx.apply_voice_style(x, SR, style, 0.5)[0]) - n) <= 2


def test_voice_style_radio_is_narrow_band():
    x = synth_voice(SR, 1.3)
    y, _ = fx.apply_voice_style(x, SR, "radio", 1.0)

    def share(sig: np.ndarray, lo: float, hi: float) -> float:
        p = np.abs(np.fft.rfft(sig.astype(np.float64))) ** 2
        f = np.fft.rfftfreq(len(sig), 1 / SR)
        return float(p[(f >= lo) & (f < hi)].sum() / p.sum())

    assert share(y, 250, 3600) > 0.97
    assert share(y, 4500, SR / 2) < 0.01 < share(x, 3600, SR / 2) + 0.01


@pytest.mark.parametrize("style", list(fx.VOICE_STYLES))
def test_voice_style_hard_inputs(style, voice):
    with pytest.raises(fx.FxError):
        fx.apply_voice_style(np.zeros(0), SR, style)
    with pytest.raises(fx.FxError):
        fx.apply_voice_style(np.zeros(500), SR, style)
    for n in (1, 30, 100, 300, 700, 1000, 2205):          # 256-1024 : l'original plantait (trame d'analyse)
        y, sr = fx.apply_voice_style(voice[6000:6000 + n] + np.float32(1e-3), SR, style, 0.8)
        check_audio(y, sr)
        assert float(np.max(np.abs(y))) <= 0.98 + 1e-6
    for rate in (8000, 48000):
        y, sr = fx.apply_voice_style(synth_voice(rate, 0.9), rate, style, 1.0, seed=3)
        check_audio(y, sr)
        assert float(np.max(np.abs(y))) <= 0.98 + 1e-6
        assert 0.7 <= len(y) / SR <= 1.3
    st = np.stack([voice, 0.5 * voice], axis=1)
    y, sr = fx.apply_voice_style(st, SR, style, 0.5)
    check_audio(y, sr)


def test_voice_style_unknown(voice):
    with pytest.raises(fx.FxError):
        fx.apply_voice_style(voice, SR, "robot")
    with pytest.raises(KeyError):
        voicefx.chain(voice, SR, [("robot", 0.5)])
    y = voicefx.chain(voice, SR, [("urgency", 0.4), ("intercom", 0.5)], seed=3)
    assert y.dtype == np.float32 and np.all(np.isfinite(y))


# ---------------------------------------------------------------------------------------------
# Bruitages seuls
# ---------------------------------------------------------------------------------------------
_ALL_SOUNDS = [(m.__name__.rsplit(".", 1)[-1], name) for m in (foley, cine, battle) for name in m.SOUNDS]


@pytest.mark.parametrize("mod,name", _ALL_SOUNDS)
def test_generators(mod, name):
    m = {"foley": foley, "cine": cine, "battle": battle}[mod]
    fn = m.SOUNDS[name]
    a = fn(seed=0)
    assert a.dtype == np.float32 and a.ndim == 1 and np.all(np.isfinite(a))
    pk = float(np.max(np.abs(a)))
    assert 0.5 <= pk <= 0.9
    assert abs(float(np.mean(a))) < 2e-3                       # pas de composante continue
    assert abs(float(a[0])) < 0.05 and abs(float(a[-1])) < 0.05   # pas de clic aux bords
    lo, hi = m.INFO[name]["dur_s"]
    assert lo - 0.06 <= len(a) / SR <= hi + 0.06
    assert np.array_equal(a, fn(seed=0))                       # déterministe
    b = fn(seed=1)
    assert len(a) != len(b) or not np.array_equal(a, b)        # la graine change le son


@pytest.mark.parametrize("effect", list(fx.EFFECTS))
def test_generate(effect):
    y, sr = fx.generate(effect, seed=2)
    check_audio(y, sr)
    assert 0.05 <= len(y) / SR <= 3.05
    assert 0.5 <= float(np.max(np.abs(y))) <= 0.9
    mod, name, kw = fx._SOURCES[effect][:3]
    ref = {"foley": foley, "cine": cine, "battle": battle}[mod].SOUNDS[name](seed=2, **kw)
    assert np.array_equal(y, ref)


def test_generate_unknown_and_odd_seeds():
    with pytest.raises(fx.FxError):
        fx.generate("licorne")
    a, _ = fx.generate("culasse", seed=-3)
    b, _ = fx.generate("culasse", seed=3)
    assert np.array_equal(a, b)
    for s in (2 ** 40, "abc", None, 1.0):
        y, sr = fx.generate("culasse", seed=s)
        check_audio(y, sr)


def test_cine_processors(voice):
    y = cine.reverb_tail(voice, SR, size=0.55, seed=1, mix=0.15, tail_s=0.5)
    assert y.dtype == np.float32 and len(y) == len(voice) + int(0.5 * SR) and np.all(np.isfinite(y))
    assert float(np.max(np.abs(y))) <= 0.98 + 1e-6
    e = cine.echo(voice, SR, delay_s=0.26, repeats=1, mix=0.30, seed=1)
    assert e.dtype == np.float32 and len(e) > len(voice) and np.all(np.isfinite(e))
    assert len(cine.reverb_tail(np.zeros(0), SR)) == 0 and len(cine.echo(np.zeros(0), SR)) == 0


# ---------------------------------------------------------------------------------------------
# Niveau
# ---------------------------------------------------------------------------------------------
def test_normalize(voice):
    ceil = 10 ** (-1.5 / 20)
    for gain in (0.05, 1.0, 4.0):
        y = fx.normalize(voice * gain, SR)
        assert y.dtype == np.float32 and y.shape == voice.shape and np.all(np.isfinite(y))
        assert abs(scenes.lufs(y, SR) + 16.0) <= 0.2
        assert float(np.max(np.abs(y))) <= ceil + 1e-6
    y = fx.normalize(voice, SR, target_lufs=-23.0, ceiling_db=-6.0)
    assert abs(scenes.lufs(y, SR) + 23.0) <= 0.2 and float(np.max(np.abs(y))) <= 10 ** (-6 / 20) + 1e-6
    # autre fréquence : même longueur (pas de rééchantillonnage), niveau mesuré à cette fréquence
    x8 = synth_voice(8000, 1.2)
    y8 = fx.normalize(np.stack([x8, x8], axis=1), 8000)
    assert y8.shape == x8.shape and abs(scenes.lufs(y8, 8000) + 16.0) <= 0.2
    x48 = synth_voice(48000, 1.2)
    assert abs(scenes.lufs(fx.normalize(x48, 48000), 48000) + 16.0) <= 0.2
    # vide, silence, clic
    e = fx.normalize(np.zeros(0), SR)
    assert e.dtype == np.float32 and len(e) == 0
    s = fx.normalize(np.zeros(1000), SR)
    assert len(s) == 1000 and not np.any(s)
    click = np.zeros(400)
    click[200] = 0.3
    c = fx.normalize(click, SR)
    assert np.all(np.isfinite(c)) and float(np.max(np.abs(c))) <= ceil + 1e-6 and len(c) == 400
    assert np.array_equal(fx.normalize(voice, SR), fx.normalize(voice, SR))
    with pytest.raises(fx.FxError):
        fx.normalize(voice, -5)


def test_normalize_does_not_crush_sharp_sounds():
    """Un son très pointu n'est pas écrasé de plus de ~8 dB : il peut rester sous le niveau visé."""
    y, _ = fx.generate("culasse", seed=0)
    z = fx.normalize(y, SR)
    assert -19.0 <= scenes.lufs(z, SR) <= -15.8
    assert float(np.max(np.abs(z))) <= 10 ** (-1.5 / 20) + 1e-6


# ---------------------------------------------------------------------------------------------
# Pack par défaut
# ---------------------------------------------------------------------------------------------
def _read_wav(path: Path) -> tuple[np.ndarray, int, int, int]:
    with wave.open(str(path), "rb") as w:
        ch, width, rate, n = w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()
        data = np.frombuffer(w.readframes(n), dtype="<i2").astype(np.float64) / 32768.0
    return data, rate, ch, width


def test_write_default_pack(tmp_path):
    dest = tmp_path / "sons" / "common" / "reload"
    dest.mkdir(parents=True)
    mine = dest / "Rechargement mécanique 1.wav"              # un son de l'utilisateur porte déjà ce nom
    mine.write_bytes(b"son de l'utilisateur")
    files = fx.write_default_pack(dest)
    assert len(files) == 8 and mine not in files
    assert mine.read_bytes() == b"son de l'utilisateur"       # jamais écrasé
    names = sorted(p.name for p in dest.iterdir())
    assert names == sorted([f"{fx.DEFAULT_PACK[k]['label']} {i}.wav"
                            for k in ("rechargement", "tir_culasse", "tir_rechargement") for i in (1, 2, 3)])
    for p in files:
        assert p.parent == dest and p.suffix == ".wav"
        x, rate, ch, width = _read_wav(p)
        assert (rate, ch, width) == (SR, 1, 2)
        assert 1.2 <= len(x) / SR <= 2.5, p.name
        assert abs(scenes.lufs(x) + 16.0) <= 0.3, p.name
        assert float(np.max(np.abs(x))) <= 10 ** (-1.5 / 20) + 1e-3, p.name
        assert abs(float(x[0])) < 0.02 and abs(float(x[-1])) < 0.02
    # deuxième appel : rien de recréé, rien de modifié
    stamp = {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in dest.iterdir()}
    assert fx.write_default_pack(dest) == []
    assert {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in dest.iterdir()} == stamp
    # rien d'écrit ailleurs
    assert sorted(p.name for p in tmp_path.iterdir()) == ["sons"]
    assert [p.name for p in (tmp_path / "sons").iterdir()] == ["common"]


def test_write_default_pack_kinds_and_determinism(tmp_path):
    a = fx.write_default_pack(tmp_path / "a", per_kind=1, kinds=("pret", "rechargement"))
    b = fx.write_default_pack(tmp_path / "b", per_kind=1, kinds=["pret", "rechargement"])
    assert [p.name for p in a] == ["Canon prêt 1.wav", "Rechargement mécanique 1.wav"]
    assert [p.read_bytes() for p in a] == [p.read_bytes() for p in b]
    x, rate, _, _ = _read_wav(a[0])
    assert 1.2 <= len(x) / rate <= 2.5 and abs(scenes.lufs(x) + 16.0) <= 0.3
    with pytest.raises(fx.FxError):
        fx.write_default_pack(tmp_path / "c", kinds=("inconnu",))
    assert not (tmp_path / "c").exists()
    assert len(fx.write_default_pack(tmp_path / "d", per_kind=0, kinds=("pret",))) == 1   # au moins 1
    blocker = tmp_path / "fichier"
    blocker.write_text("x", encoding="utf-8")
    with pytest.raises(fx.FxError):                           # dossier impossible : erreur claire
        fx.write_default_pack(blocker / "sous", per_kind=1)


@pytest.mark.parametrize("kind", list(fx.DEFAULT_PACK))
def test_pack_sounds_duration_over_seeds(kind):
    for seed in range(8):
        y = fx._pack_sound(kind, seed)
        assert y.dtype == np.float32 and np.all(np.isfinite(y))
        assert 1.2 <= len(y) / SR <= 2.5, (kind, seed)
        assert abs(scenes.lufs(y) + 16.0) <= 0.3, (kind, seed)


# ---------------------------------------------------------------------------------------------
# Sans scipy
# ---------------------------------------------------------------------------------------------
def test_without_scipy_fails_cleanly(monkeypatch, voice, tmp_path):
    monkeypatch.setattr(fx._sp, "available", lambda: False)
    assert fx.available() is False
    assert fx.SCENES and fx.VOICE_STYLES and fx.EFFECTS            # les libellés restent là
    for call in (lambda: fx.apply_scene(voice, SR, "tir"),
                 lambda: fx.apply_voice_style(voice, SR, "radio"),
                 lambda: fx.generate("canon"),
                 lambda: fx.normalize(voice, SR),
                 lambda: fx.write_default_pack(tmp_path / "p")):
        with pytest.raises(fx.FxError) as e:
            call()
        assert "pas disponibles" in str(e.value)
    assert not (tmp_path / "p").exists()


def test_unexpected_error_becomes_fx_error(monkeypatch, voice):
    def boom(*a, **k):
        raise RuntimeError("panne")

    monkeypatch.setattr(scenes, "render_scene", boom)
    with pytest.raises(fx.FxError) as e:
        fx.apply_scene(voice, SR, "tir")
    assert isinstance(e.value.__cause__, RuntimeError) and "pas réussi" in str(e.value)


# ---------------------------------------------------------------------------------------------
# Comparaison avec le code d'origine (facultatif : WT_FX_DRAMA_DIR=/chemin/vers/drama)
# ---------------------------------------------------------------------------------------------
@pytest.mark.skipif(not os.environ.get("WT_FX_DRAMA_DIR"), reason="WT_FX_DRAMA_DIR non défini")
def test_same_samples_as_original(voice):
    import importlib.util

    drama = Path(os.environ["WT_FX_DRAMA_DIR"])
    sys.path.insert(0, str(drama))
    try:
        spec = importlib.util.spec_from_file_location("drama_scenes_orig", drama / "scenes.py")
        orig = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(orig)
    finally:
        sys.path.remove(str(drama))
    # un souffle très faible partout : le code d'origine plante sur des zéros exacts (voir trim_voice)
    x = voice + 1e-4 * np.random.default_rng(0).standard_normal(len(voice)).astype(np.float32)
    worst = 0.0
    for scene in scenes.SCENES:
        for seed in (0, 1, 2, 3003):
            a, _ = orig.render_scene(x, SR, scene, seed)
            b, _ = scenes.render_scene(x, SR, scene, seed)
            assert a.shape == b.shape, (scene, seed)
            worst = max(worst, float(np.max(np.abs(a.astype(np.float64) - b.astype(np.float64)))))
    assert worst == 0.0
