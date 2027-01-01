"""Tests rapides des effets dramatiques (wt_soundboard.fx) : forme, durée, crête, pas de NaN,
déterminisme, graines différentes, entrées difficiles, pack par défaut, scipy paresseux.

Aucun son externe : la « voix » est une pseudo-voix calculée (syllabes séparées par de vrais zéros).
"""
from __future__ import annotations

import logging
import os
import subprocess
import sys
import threading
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
LEVEL = -18.0  # le niveau commun de tous les sons (fx.TARGET_LUFS)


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
    # un libellé ne désigne qu'une chose, toutes listes confondues (habillages, styles, bruitages, pack)
    labels = [v["label"] for t in (fx.SCENES, fx.VOICE_STYLES, fx.EFFECTS, fx.DEFAULT_PACK) for v in t.values()]
    assert len(set(labels)) == len(labels)
    assert {v["group"] for v in fx.EFFECTS.values()} == {"Char", "Bataille", "Cinéma", "Radio"}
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
    assert (scenes.TARGET_LUFS, scenes.CEILING_DB, scenes.VREF_DB) == (-18.0, -1.6, -24.0)
    assert scenes.TARGET_LUFS == fx.TARGET_LUFS == LEVEL  # un seul niveau pour tous les sons
    assert (scenes.RATIO_MIN, scenes.RATIO_SPEECH_MIN, scenes.RATIO_100_MIN, scenes.MAX_TOTAL) == (15.0, 12.5, 6.0, 3.94)


# ---------------------------------------------------------------------------------------------
# Scènes
# ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize("scene", list(fx.SCENES))
def test_scene_rules(scene, voice, warm, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    before = voice.copy()
    t0, c0 = time.perf_counter(), time.process_time()
    y, sr = fx.apply_scene(voice, SR, scene, seed=3)
    # le plus petit du temps d'horloge et du temps de calcul : une machine chargée gonfle le premier,
    # des calculs sur plusieurs cœurs gonflent le second. Sur un serveur de compilation (CI), lent et
    # partagé, la limite est élargie : l'exigence « moins de 3 s » vaut pour un vrai PC.
    elapsed = min(time.perf_counter() - t0, time.process_time() - c0)
    limit = 10.0 if os.environ.get("CI") else 3.0
    assert elapsed < limit, f"{scene} : {elapsed:.2f} s pour une voix de 1,5 s"
    check_audio(y, sr)
    assert np.array_equal(voice, before)                      # l'entrée n'est pas modifiée
    assert 2.0 <= len(y) / SR <= 4.5
    assert float(np.max(np.abs(y))) <= CEIL + 1e-4
    assert abs(scenes.lufs(y) - LEVEL) <= 0.3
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
    for bad in (np.array([1 + 2j, 0.5]), np.array(["a", "b"]), {"a": 1}, 5.0, None):   # pas du son
        with pytest.raises(fx.FxError):
            fx.apply_scene(bad, SR, "tir")
        with pytest.raises(fx.FxError):
            fx.normalize(bad, SR)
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
    rester un peu sous le niveau visé (le limiteur n'écrase pas tout), jamais au-dessus du plafond."""
    x = np.zeros(int(1.2 * SR), np.float32)
    x[::2205] = 0.9
    y, sr = fx.apply_scene(x, SR, "bataille", seed=1)
    check_audio(y, sr)
    assert float(np.max(np.abs(y))) <= CEIL + 1e-4
    assert LEVEL - 3.0 <= scenes.lufs(y) <= LEVEL + 0.3


@pytest.mark.parametrize("rate,scene", [(8000, "tir"), (16000, "cinema"), (48000, "bataille"),
                                         (48000, "alerte"), (22051, "tir")])
def test_scene_other_sample_rates(rate, scene):
    x = synth_voice(rate, 1.2)
    y, sr = fx.apply_scene(x, rate, scene, seed=5)
    check_audio(y, sr)
    assert 2.0 <= len(y) / SR <= 4.5
    assert abs(scenes.lufs(y) - LEVEL) <= 0.3
    assert float(np.max(np.abs(y))) <= CEIL + 1e-4


def test_scene_long_voice_is_not_cut():
    """Correction du portage : l'original coupait tout à 4,5 s. La voix est gardée entière et le fond
    (rallongé par blocs au-delà de ce que le générateur sait faire) la suit jusqu'au bout."""
    x = synth_voice(SR, 7.4)
    y, info = scenes.render_scene(x, SR, "cinema", 4, return_stems=True)
    assert info["voice_len_s"] > 7.0                                         # (silences de bord rognés)
    assert info["dur_s"] > 8.05                                              # plus long qu'un bloc de fond (8 s)
    assert len(y) / SR >= info["intro_s"] + info["voice_len_s"] + 0.5
    assert np.all(np.isfinite(y)) and abs(info["lufs"] - LEVEL) <= 0.3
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
        assert abs(scenes.lufs(y, SR) - LEVEL) <= 0.2
        assert float(np.max(np.abs(y))) <= ceil + 1e-6
    y = fx.normalize(voice, SR, target_lufs=-23.0, ceiling_db=-6.0)
    assert abs(scenes.lufs(y, SR) + 23.0) <= 0.2 and float(np.max(np.abs(y))) <= 10 ** (-6 / 20) + 1e-6
    # autre fréquence : la sortie est à 44 100 Hz comme tout le module (même durée, autre longueur)
    x8 = synth_voice(8000, 1.2)
    y8 = fx.normalize(np.stack([x8, x8], axis=1), 8000)
    assert y8.dtype == np.float32 and y8.shape == (int(1.2 * SR),)
    assert abs(scenes.lufs(y8, SR) - LEVEL) <= 0.2 and float(np.max(np.abs(y8))) <= ceil + 1e-6
    x48 = synth_voice(48000, 1.2)
    y48 = fx.normalize(x48, 48000)
    assert y48.shape == (int(1.2 * SR),) and abs(scenes.lufs(y48, SR) - LEVEL) <= 0.2
    y22 = fx.normalize(synth_voice(22051, 1.0), 22051)        # fréquence exotique
    assert abs(len(y22) - SR) <= 2 and abs(scenes.lufs(y22, SR) - LEVEL) <= 0.3
    s8 = fx.normalize(np.zeros(800), 8000)                    # silence : même durée, toujours du silence
    assert s8.dtype == np.float32 and len(s8) == 4410 and not np.any(s8)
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
    assert LEVEL - 3.0 <= scenes.lufs(z, SR) <= LEVEL + 0.2
    assert float(np.max(np.abs(z))) <= 10 ** (-1.5 / 20) + 1e-6


def test_normalize_bad_settings(voice):
    """Un réglage qui n'est pas un nombre fini : valeur par défaut (avant : NaN rendait du silence,
    une chaîne levait une erreur brute en anglais)."""
    ref = fx.normalize(voice, SR)
    assert float(np.max(np.abs(ref))) > 0.3
    for kw in ({"target_lufs": float("nan")}, {"ceiling_db": float("nan")}, {"target_lufs": "fort"},
               {"target_lufs": None}, {"ceiling_db": float("inf")}, {"ceiling_db": [1]}):
        assert np.array_equal(fx.normalize(voice, SR, **kw), ref), kw
    y = fx.normalize(voice, SR, target_lufs=-3.0, ceiling_db=6.0)     # plafond au-dessus de 0 dB : ramené à 0
    assert float(np.max(np.abs(y))) <= 1.0


def test_normalize_very_quiet_sound(voice):
    """Un son très faible (sous la porte de mesure à -70 LUFS) est remonté comme les autres."""
    for pk in (0.001, 0.00002):
        y = fx.normalize(voice * (pk / 0.8), SR)
        assert abs(scenes.lufs(y, SR) - LEVEL) <= 0.2, pk
        assert float(np.max(np.abs(y))) <= 10 ** (-1.5 / 20) + 1e-6


def test_lufs_long_gives_the_same_measure():
    """La mesure par morceaux (sons longs) donne la même sonie que la mesure d'un bloc."""
    rng = np.random.default_rng(7)
    for rate in (44100, 48000, 22050):
        n = rate * 12
        x = rng.standard_normal(n) * (0.05 + 0.2 * np.sin(np.arange(n) / rate * 1.3) ** 2)
        assert scenes.lufs_long(x, rate, chunk=rate // 3) == pytest.approx(scenes.lufs(x, rate), abs=1e-6)
    short = 0.1 * rng.standard_normal(int(0.2 * SR))                   # plus court qu'un bloc
    assert scenes.lufs_long(short, SR) == scenes.lufs(short, SR)


def _long_speech(seconds: float, rate: int = SR) -> np.ndarray:
    """De vraies voix livrées mises bout à bout (comme un long enregistrement de partie)."""
    import soundfile as sf

    parts = []
    for p in sorted((ROOT / "sounds").glob("*/reload/*.mp3"))[:12]:
        x, r = sf.read(str(p), dtype="float32")
        parts += [scenes.resample(x, r, rate).astype(np.float32), np.zeros(rate // 3, np.float32)]
    return np.resize(np.concatenate(parts), int(seconds * rate)).astype(np.float32)


def test_normalize_long_sound_is_quick_and_light():
    """Un son importé de 3 min 20 : avant, 9 passes de limiteur en float64 (13 s et 1,1 Go pour 5 min
    sous Linux, 6 à 9 s sous Windows). Maintenant un seul gain, les crêtes arrondies : rapide, peu de
    mémoire, au bon niveau, jamais au-dessus du plafond."""
    import tracemalloc

    x = _long_speech(200.0, 48000)
    fx.normalize(np.zeros(10), SR)                           # (scipy déjà chargé)
    tracemalloc.start()
    t0, c0 = time.perf_counter(), time.process_time()
    try:
        y = fx.normalize(x, 48000)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    elapsed = min(time.perf_counter() - t0, time.process_time() - c0)
    assert elapsed < (8.0 if os.environ.get("CI") else 4.0), f"{elapsed:.1f} s"
    assert peak < 6 * x.nbytes, f"{peak / 1e6:.0f} Mo pour un son de {x.nbytes / 1e6:.0f} Mo"
    assert y.dtype == np.float32 and abs(len(y) - 200 * SR) <= 2 and np.all(np.isfinite(y))
    assert float(np.max(np.abs(y))) <= 10 ** (-1.5 / 20) + 1e-6
    assert abs(scenes.lufs(y, SR) - LEVEL) <= 0.5
    quiet = fx.normalize(x * 0.01, 48000)                    # un enregistrement trop faible remonte pareil
    assert abs(scenes.lufs(quiet, SR) - scenes.lufs(y, SR)) <= 0.1


def test_shipped_voices_share_the_common_level():
    """Les 51 voix livrées étaient entre -21,8 et -16,4 LUFS (4,3 dB d'écart dans une même nation) :
    le volume sautait d'un tir à l'autre. Elles sont toutes au niveau commun, avec de la marge en crête."""
    import soundfile as sf

    paths = sorted((ROOT / "sounds").glob("*/reload/*.mp3"))
    assert len(paths) == 51
    levels = {}
    for p in paths:
        x, r = sf.read(str(p), dtype="float32")
        assert r == SR and x.ndim == 1, p
        levels[p.parent.parent.name + "/" + p.stem] = scenes.lufs(x, r)
        assert float(np.max(np.abs(x))) <= 10 ** (-1.0 / 20), p              # le mp3 n'écrête pas
    off = {k: round(v, 2) for k, v in levels.items() if abs(v - LEVEL) > 0.5}
    assert off == {}


# ---------------------------------------------------------------------------------------------
# Entrées particulières : stéréo en opposition de phase, fréquences élevées
# ---------------------------------------------------------------------------------------------
def test_stereo_out_of_phase_is_not_silence(voice):
    """Deux canaux qui s'annulent (moyenne nulle) : on garde un canal au lieu de dire « silencieux »."""
    ref, _ = fx.apply_scene(voice, SR, "tir", seed=2)
    anti = np.stack([voice, -voice], axis=1)
    y, sr = fx.apply_scene(anti, SR, "tir", seed=2)
    check_audio(y, sr)
    assert np.array_equal(y, ref)
    y, _ = fx.apply_scene(anti.T, SR, "tir", seed=2)                   # (2, n)
    assert np.array_equal(y, ref)
    y, sr = fx.apply_voice_style(anti, SR, "radio", 0.5)
    check_audio(y, sr)
    assert np.array_equal(y, fx.apply_voice_style(voice, SR, "radio", 0.5)[0])
    assert np.array_equal(fx.normalize(anti, SR), fx.normalize(voice, SR))
    # stéréo ordinaire : toujours la moyenne des canaux
    assert np.allclose(fx._mono(np.stack([voice, 0.5 * voice], axis=1)), 0.75 * voice.astype(np.float64))
    assert fx._mono(np.zeros((10, 0))).shape == (0,)


def test_high_sample_rates_are_brought_down_first():
    """Au-dessus de 48 kHz (capture du son du PC), la voix passe à 44 100 Hz AVANT les effets : même
    résultat audible, 2 à 4 fois moins de calcul et de mémoire. Jusqu'à 48 kHz rien ne change."""
    for rate in (88200, 96000, 192000):
        x = synth_voice(rate, 0.6)
        v, r = fx._voice_input(x, rate)
        assert r == SR and abs(len(v) - int(0.6 * SR)) <= 2
    for rate in (8000, 22050, 44100, 48000):
        x = synth_voice(rate, 0.6)
        v, r = fx._voice_input(x, rate)
        assert r == rate and len(v) == len(x) and np.array_equal(v, x.astype(np.float64))
    x = synth_voice(96000, 1.2)
    y, sr = fx.apply_scene(x, 96000, "tir", seed=5)
    check_audio(y, sr)
    assert 2.0 <= len(y) / SR <= 4.5 and abs(scenes.lufs(y) - LEVEL) <= 0.3
    # exactement ce que donne la même voix déjà ramenée à 44 100 Hz
    ref, _ = fx.apply_scene(scenes.resample(x.astype(np.float64), 96000, SR), SR, "tir", seed=5)
    assert np.array_equal(y, ref)
    y, sr = fx.apply_voice_style(synth_voice(192000, 0.5), 192000, "chef", 0.6)
    check_audio(y, sr)
    assert abs(len(y) - int(0.5 * SR)) <= 2


def test_too_long_is_refused_before_any_copy(monkeypatch):
    """Un son trop long est refusé sur sa seule taille, sans le convertir (mémoire)."""
    big = np.zeros((int(31 * 8000), 2), np.int16)
    monkeypatch.setattr(np, "nan_to_num", lambda *a, **k: pytest.fail("son converti avant le refus"))
    with pytest.raises(fx.FxError) as e:
        fx.apply_voice_style(big, 8000, "radio")
    assert "long" in str(e.value)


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
        assert abs(scenes.lufs(x) - LEVEL) <= 0.3, p.name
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
    assert 1.2 <= len(x) / rate <= 2.5 and abs(scenes.lufs(x) - LEVEL) <= 0.3
    with pytest.raises(fx.FxError):
        fx.write_default_pack(tmp_path / "c", kinds=("inconnu",))
    assert not (tmp_path / "c").exists()
    assert len(fx.write_default_pack(tmp_path / "d", per_kind=0, kinds=("pret",))) == 1   # au moins 1
    blocker = tmp_path / "fichier"
    blocker.write_text("x", encoding="utf-8")
    with pytest.raises(fx.FxError):                           # dossier impossible : erreur claire
        fx.write_default_pack(blocker / "sous", per_kind=1)


def test_write_default_pack_odd_arguments(tmp_path):
    a = fx.write_default_pack(tmp_path / "a", per_kind=1, kinds="pret")       # une clé seule, sans tuple
    assert [p.name for p in a] == ["Canon prêt 1.wav"]
    b = fx.write_default_pack(tmp_path / "b", per_kind=float("inf"), kinds=("pret",))   # valeur idiote : 3
    assert [p.name for p in b] == ["Canon prêt 1.wav", "Canon prêt 2.wav", "Canon prêt 3.wav"]
    assert fx.write_default_pack(tmp_path / "c", kinds=()) == []
    assert not (tmp_path / "c").exists()                                       # rien à écrire : pas de dossier
    for bad in (42, ("pret", 3), "licorne"):
        with pytest.raises(fx.FxError):
            fx.write_default_pack(tmp_path / "d", kinds=bad)
    for bad in (None, "", "  ", 3.5):
        with pytest.raises(fx.FxError):
            fx.write_default_pack(bad, per_kind=1)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a", "b"]


def test_write_wav_two_threads_same_file(tmp_path, monkeypatch):
    """Deux fils écrivent le même fichier au même moment : un seul le crée, l'autre rend False, aucune
    erreur, pas de fichier temporaire oublié. (Avant : nom temporaire commun, FileNotFoundError.)"""
    target = tmp_path / "Canon prêt 1.wav"
    x = (0.3 * np.sin(np.arange(2000) / 9.0)).astype(np.float32)
    barrier = threading.Barrier(2, timeout=10)
    real_open = wave.open
    tmp_names: list[str] = []

    def slow_open(name, mode):
        w = real_open(name, mode)
        tmp_names.append(str(name))
        barrier.wait()                                   # les deux fils ont ouvert leur fichier temporaire
        return w

    monkeypatch.setattr(wave, "open", slow_open)
    results: list[object] = []

    def work() -> None:
        try:
            results.append(fx._write_wav(target, x, SR))
        except Exception as e:                           # noqa: BLE001 - on veut voir toute erreur
            results.append(e)

    threads = [threading.Thread(target=work) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    monkeypatch.undo()
    assert len(set(tmp_names)) == 2                      # un nom temporaire par appel
    assert sorted(results, key=str) == [False, True]
    assert [p.name for p in tmp_path.iterdir()] == ["Canon prêt 1.wav"]
    data, rate, ch, width = _read_wav(target)
    assert (rate, ch, width, len(data)) == (SR, 1, 2, 2000)


def test_write_wav_never_overwrites(tmp_path, monkeypatch):
    x = np.zeros(500, np.float32)
    target = tmp_path / "son.wav"
    real_open = wave.open

    def open_then_user_file(name, mode):
        target.write_bytes(b"son de l'utilisateur")      # le fichier apparaît pendant notre écriture
        return real_open(name, mode)

    for link_works in (True, False):                     # avec liens, puis sur un disque sans liens
        with monkeypatch.context() as m:
            m.setattr(wave, "open", open_then_user_file)
            if not link_works:
                m.setattr(os, "link", lambda *a, **k: (_ for _ in ()).throw(OSError(1, "pas de liens ici")))
            assert fx._write_wav(target, x, SR) is False
        assert target.read_bytes() == b"son de l'utilisateur"
        assert [p.name for p in tmp_path.iterdir()] == ["son.wav"]
        target.unlink()
    with monkeypatch.context() as m:                     # disque sans liens, fichier absent : écrit quand même
        m.setattr(os, "link", lambda *a, **k: (_ for _ in ()).throw(OSError(1, "pas de liens ici")))
        assert fx._write_wav(target, x, SR) is True
    assert [p.name for p in tmp_path.iterdir()] == ["son.wav"] and len(_read_wav(target)[0]) == 500


def test_write_default_pack_two_threads(tmp_path):
    """Deux appels en même temps vers le même dossier : chaque fichier est créé une seule fois."""
    out: list[object] = []

    def work() -> None:
        try:
            out.append(fx.write_default_pack(tmp_path / "p", per_kind=1, kinds=("pret", "rechargement")))
        except Exception as e:                           # noqa: BLE001
            out.append(e)

    threads = [threading.Thread(target=work) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert all(isinstance(r, list) for r in out), out
    assert sorted(p.name for r in out for p in r) == ["Canon prêt 1.wav", "Rechargement mécanique 1.wav"]
    assert sorted(p.name for p in (tmp_path / "p").iterdir()) == ["Canon prêt 1.wav", "Rechargement mécanique 1.wav"]


@pytest.mark.parametrize("kind", list(fx.DEFAULT_PACK))
def test_pack_sounds_duration_over_seeds(kind):
    for seed in range(8):
        y = fx._pack_sound(kind, seed)
        assert y.dtype == np.float32 and np.all(np.isfinite(y))
        assert 1.2 <= len(y) / SR <= 2.5, (kind, seed)
        assert abs(scenes.lufs(y) - LEVEL) <= 0.3, (kind, seed)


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
        assert "ne marchent pas" in str(e.value) and "scipy" not in str(e.value)
        # l'appli ne s'installe pas : on la retélécharge (même mot partout)
        assert "Retélécharge" in str(e.value) and "nstalle" not in str(e.value)
    assert not (tmp_path / "p").exists()


_BROKEN_SCIPY = r"""
import importlib.abc, logging, pathlib, sys
import numpy as np

class Casse(importlib.abc.MetaPathFinder):               # scipy est là, mais ses morceaux ne se chargent pas
    def find_spec(self, name, path, target=None):
        if name in ("scipy.signal", "scipy.ndimage"):
            raise ImportError("DLL load failed while importing _sosfilt")

sys.meta_path.insert(0, Casse())
logs = []
class Memo(logging.Handler):
    def emit(self, record):
        logs.append((record.name, record.levelname, record.exc_info is not None))
logging.getLogger("wt_soundboard").addHandler(Memo())

from wt_soundboard import fx
x = (0.5 * np.sin(np.arange(22050) / 20)).astype("float32")
dest = pathlib.Path(sys.argv[1]) / "pack"
assert fx.available() is True                            # installé : on ne sait pas encore qu'il est cassé
calls = {"apply_scene": lambda: fx.apply_scene(x, 44100, "tir"),
         "apply_voice_style": lambda: fx.apply_voice_style(x, 44100, "radio"),
         "generate": lambda: fx.generate("canon"),
         "normalize": lambda: fx.normalize(x, 44100),
         "write_default_pack": lambda: fx.write_default_pack(dest)}
for name, call in calls.items():
    try:
        call()
    except fx.FxError as e:
        assert "ne marchent pas" in str(e) and "scipy" not in str(e), (name, str(e))
        assert e.__cause__ is not None, name
    else:
        raise AssertionError(name + " : pas d'erreur")
assert fx.available() is False and fx.available(load=True) is False
assert not dest.exists(), "dossier créé malgré l'échec"
assert logs == [("wt_soundboard.fx", "ERROR", True)], logs   # la cause est dans le journal, une seule fois
print("OK")
"""


def test_scipy_installed_but_not_loadable(tmp_path):
    """Cas d'un exe mal compilé : scipy est trouvé mais ne se charge pas. Les cinq fonctions disent
    « effets pas disponibles » (FxError), `available()` passe à False, rien n'est écrit."""
    r = subprocess.run([sys.executable, "-c", _BROKEN_SCIPY, str(tmp_path)], cwd=str(ROOT),
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.strip() == "OK"
    assert list(tmp_path.iterdir()) == []


def test_available_states(monkeypatch):
    assert fx.available() is True and fx.available(load=True) is True
    assert "scipy.signal" in sys.modules
    monkeypatch.setattr(fx._sp, "_state", None)               # comme avant tout calcul
    monkeypatch.setitem(sys.modules, "scipy", None)           # import bloqué
    assert fx.available() is False and fx.available(load=True) is False
    monkeypatch.undo()
    monkeypatch.setattr(fx._sp, "_state", False)              # un chargement a déjà échoué
    assert fx.available() is False
    with pytest.raises(fx.FxError) as e:
        fx.generate("canon")
    assert "ne se charge pas" in str(e.value) and "Retélécharge l'appli" in str(e.value)
    monkeypatch.undo()
    assert fx.available() is True


def test_unexpected_error_becomes_fx_error(monkeypatch, voice, tmp_path, caplog):
    """Toute erreur imprévue, dans les cinq fonctions : FxError au message simple, cause chaînée, et
    la trace complète dans le journal (c'est elle que « Copier le journal » doit montrer)."""
    def boom(*a, **k):
        raise RuntimeError("panne interne")

    cases = [
        ("apply_scene(tir)", scenes, "render_scene", lambda: fx.apply_scene(voice, SR, "tir")),
        ("apply_voice_style(radio)", voicefx.VOICE_FX, "intercom", lambda: fx.apply_voice_style(voice, SR, "radio")),
        ("generate(canon)", foley.SOUNDS, "cannon_shot", lambda: fx.generate("canon")),
        ("normalize", scenes, "master", lambda: fx.normalize(voice, SR)),
        ("write_default_pack", fx, "_pack_sound", lambda: fx.write_default_pack(tmp_path / "p", per_kind=1)),
    ]
    for what, holder, name, call in cases:
        caplog.clear()
        with monkeypatch.context() as m, caplog.at_level(logging.ERROR, logger="wt_soundboard.fx"):
            if isinstance(holder, dict):
                m.setitem(holder, name, boom)
            else:
                m.setattr(holder, name, boom)
            with pytest.raises(fx.FxError) as e:
                call()
        assert isinstance(e.value.__cause__, RuntimeError) and "pas réussi" in str(e.value), what
        recs = [r for r in caplog.records if r.name == "wt_soundboard.fx"]
        assert len(recs) == 1 and what in recs[0].getMessage(), what
        assert recs[0].exc_info and recs[0].exc_info[1] is e.value.__cause__, what
        assert "panne interne" in caplog.text
    assert list((tmp_path / "p").iterdir()) == []             # rien d'à moitié écrit

    def no_memory(*a, **k):
        raise MemoryError()

    monkeypatch.setattr(scenes, "render_scene", no_memory)
    with pytest.raises(fx.FxError) as e:
        fx.apply_scene(voice, SR, "tir")
    assert "mémoire" in str(e.value)
    # une erreur prévue (son silencieux, clé inconnue) n'encombre pas le journal
    caplog.clear()
    with pytest.raises(fx.FxError):
        fx.apply_scene(np.zeros(1000), SR, "tir")
    with pytest.raises(fx.FxError):
        fx.generate("licorne")
    assert caplog.records == []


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


def test_sounds_made_by_the_old_version_are_set_to_79_percent_once(tmp_path):
    """REGR-EDITEUR-BOUTONS-7 : les sons faits par la 2.1.0 (éditeur, pack : -16 LUFS) restaient
    2 dB plus forts que les voix livrées et les nouveaux sons (-18). Une seule fois, sans
    réécrire les fichiers : leur volume passe à 79 % ; ni les voix de GitHub, ni un volume
    choisi par le joueur, ni un son déjà au bon niveau, ni les boutons ne sont touchés."""
    import json

    import soundfile as sf

    from wt_soundboard import config as config_mod
    from wt_soundboard import levels, sync
    from wt_soundboard.library import GITHUB_MANIFEST, SoundLibrary

    root = tmp_path / "sounds"
    voice = synth_voice()

    def put(rel: str, lufs: float) -> Path:
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        sf.write(str(path), fx.normalize(voice, SR, lufs), fx.SR, subtype="PCM_16")
        return path

    old_pack = put("common/reload/Rechargement mécanique 1.wav", -16.0)
    old_edit = put("germany/ready/ma voix.wav", -16.0)
    new_edit = put("germany/reload/nouvelle.wav", -18.0)
    chosen = put("germany/reload/choisi.wav", -16.0)
    pad = put("pads/klaxon.wav", -16.0)
    github = put("usa/reload/voix_1.wav", -16.0)
    (root / GITHUB_MANIFEST).write_text(json.dumps(
        {"usa/reload/voix_1.wav": sync.git_blob_sha(github.read_bytes())}), "utf-8")
    lib = SoundLibrary(root)
    lib.set_volume(chosen, 1.3)
    cfg = config_mod.Config(tmp_path / "config.json")
    assert cfg[levels.FLAG] is False
    before = {p: p.read_bytes() for p in (old_pack, old_edit, new_edit, pad, github)}
    lowered = levels.lower_old_levels(lib, cfg)
    assert sorted(lowered) == sorted([old_pack, old_edit])
    assert lib.volume_of(old_pack) == lib.volume_of(old_edit) == levels.OLD_LEVEL_VOLUME
    assert lib.volume_of(new_edit) == lib.volume_of(github) == lib.volume_of(pad) == 1.0
    assert lib.volume_of(chosen) == 1.3
    assert all(p.read_bytes() == data for p, data in before.items())  # aucun fichier réécrit
    assert cfg[levels.FLAG] is True
    cfg.save()
    assert config_mod.Config(tmp_path / "config.json")[levels.FLAG] is True
    lib.set_volume(old_pack, 1.0)  # le joueur le remet à 100 % : plus jamais rebaissé
    assert levels.lower_old_levels(lib, cfg) == [] and lib.volume_of(old_pack) == 1.0
    # un son de la 2.1.0 arrivé plus tard (reprise incomplète refaite) : lui seul est mesuré
    late = put("germany/ready/arrivé tard.wav", -16.0)
    cfg[levels.TODO] = ["germany/ready/arrivé tard.wav"]
    assert levels.needed(cfg)
    assert levels.lower_old_levels(lib, cfg) == [late]
    assert lib.volume_of(old_pack) == 1.0  # remis à 100 % par le joueur : pas rebaissé
    assert cfg[levels.TODO] == [] and not levels.needed(cfg)
    # pas de mesure possible (son illisible) : rien ne casse
    cfg[levels.FLAG] = False
    assert levels.lower_old_levels(lib, cfg, measure=lambda p: None) == []
