"""Tests de l'effet radio en direct (wt_soundboard.livefx).

Aucune carte son : on pousse des blocs dans RadioVoice.process comme le ferait le callback audio.
La « parole » est une pseudo-voix calculée (silences = zéros exacts) et, s'il est là, un vrai clip.
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np
import pytest

from wt_soundboard import livefx
from wt_soundboard.livefx import RadioVoice

ROOT = Path(__file__).resolve().parent.parent
REAL_CLIP = ROOT / "sounds" / "france" / "reload" / "voix_2.mp3"  # une vraie voix livrée avec l'appli
SR = 48000
HOLD = livefx.GATE_HOLD   # maintien de la porte après la dernière syllabe (0,7 s)
AFTER = HOLD + 0.25       # maintien + « pschit » (~105 ms) + marge : plus rien ensuite


# ------------------------------------------------------------------ signaux et outils
def synth_voice(sr: int = SR, dur: float = 1.2, f0: float = 118.0, level: float = 0.12,
                seed: int = 1) -> np.ndarray:
    """Pseudo-voix : harmoniques pondérées par 3 formants, 5 syllabes, silences = zéros exacts."""
    n = int(dur * sr)
    t = np.arange(n) / sr
    ph = 2 * np.pi * np.cumsum(f0 * (1 + 0.08 * np.sin(2 * np.pi * 1.3 * t))) / sr
    y = np.zeros(n)
    phases = np.random.default_rng(seed).uniform(0, 2 * np.pi, 64)
    for h in range(1, 64):
        f = h * f0
        if f > 0.45 * sr:
            break
        amp = sum(g * np.exp(-0.5 * ((f - fc) / bw) ** 2)
                  for fc, bw, g in ((600, 160, 1.0), (1300, 220, 0.6), (2700, 320, 0.35))) + 0.02
        y += amp / h ** 0.3 * np.sin(h * ph + phases[h])
    env = np.zeros(n)
    k, seg = 5, n // 5
    half = int(0.02 * sr)
    w = np.hanning(2 * half)
    for i in range(k):
        a, b = i * seg + int(0.12 * seg), (i + 1) * seg - int(0.18 * seg)
        e = np.ones(b - a)
        e[:half], e[-half:] = w[:half], w[half:]
        env[a:b] = e
    y *= env
    y *= level / np.sqrt(np.mean(y[env > 0.5] ** 2))
    return y.astype(np.float32)


def phrase(sr: int = SR, lead: float = 0.3, tail: float = 1.0, **kw) -> tuple[np.ndarray, int, int]:
    """Silence, pseudo-voix, silence. Rend (signal, début de la voix, fin de la voix)."""
    v = synth_voice(sr, **kw)
    nz = np.flatnonzero(v)
    v = v[nz[0]:nz[-1] + 1]
    a = int(lead * sr)
    x = np.concatenate([np.zeros(a, np.float32), v, np.zeros(int(tail * sr), np.float32)])
    return x, a, a + len(v)


def real_voice(sr: int = SR, lead: float = 0.3, tail: float = 1.0) -> tuple[np.ndarray, int, int]:
    sf = pytest.importorskip("soundfile")
    if not REAL_CLIP.exists():
        pytest.skip("clip de voix réel absent")
    v, s = sf.read(str(REAL_CLIP), dtype="float64")
    if v.ndim > 1:
        v = v.mean(axis=1)
    n = int(round(len(v) * sr / s))
    v = np.interp(np.arange(n) * s / sr, np.arange(len(v)), v)
    nz = np.flatnonzero(np.abs(v) > 1e-3)
    v = v[nz[0]:nz[-1] + 1].astype(np.float32)
    a = int(lead * sr)
    x = np.concatenate([np.zeros(a, np.float32), v, np.zeros(int(tail * sr), np.float32)])
    return x, a, a + len(v)


def run(fx: RadioVoice, x: np.ndarray, bs: int = 480) -> np.ndarray:
    return np.concatenate([fx.process(x[i:i + bs]) for i in range(0, len(x), bs)])


def run_sizes(fx: RadioVoice, x: np.ndarray, sizes) -> np.ndarray:
    out, i = [], 0
    it = iter(sizes)
    while i < len(x):
        n = next(it)
        out.append(fx.process(x[i:i + n]))
        i += n
    return np.concatenate(out)


def rms(v: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.square(v, dtype=np.float64)))) if len(v) else 0.0


def db(v: float) -> float:
    return 20 * np.log10(max(float(v), 1e-30))


def band_db(v: np.ndarray, sr: int, lo: float, hi: float) -> float:
    """Énergie (dB) de v entre lo et hi Hz."""
    sp = np.abs(np.fft.rfft(v * np.hanning(len(v)))) ** 2
    fq = np.fft.rfftfreq(len(v), 1 / sr)
    return 10 * np.log10(sp[(fq >= lo) & (fq < hi)].sum() + 1e-30)


# ------------------------------------------------------------------ import, scipy paresseux
def test_import_does_not_load_scipy():
    code = ("import sys; import wt_soundboard.livefx as m; "
            "assert 'scipy' not in sys.modules, 'scipy importé trop tôt'; "
            "assert m.available() is True; assert 'scipy' not in sys.modules; "
            "m.RadioVoice(48000); assert 'scipy.signal' in sys.modules; print('ok')")
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True,
                       env={**os.environ, "PYTHONPATH": str(ROOT)})
    assert r.returncode == 0 and r.stdout.strip() == "ok", r.stderr


def test_without_scipy_clear_french_error(monkeypatch):
    for name in [m for m in sys.modules if m == "scipy" or m.startswith("scipy.")]:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.setitem(sys.modules, "scipy", None)          # « import scipy » échoue
    assert livefx.available() is False
    with pytest.raises(livefx.LiveFxError) as err:
        RadioVoice(48000)
    msg = str(err.value)
    assert "effet radio" in msg and "ne marche pas sur ce PC" in msg and "scipy" not in msg


def test_bad_samplerate_is_a_clear_error():
    for bad in (100, 0, -1, 500000, float("nan"), float("inf"), None, "vite"):
        with pytest.raises(livefx.LiveFxError) as err:
            RadioVoice(bad)
        assert "Hz" in str(err.value)


# ------------------------------------------------------------------ invariance au découpage
@pytest.mark.parametrize("sr", [44100, 48000])
def test_block_split_invariance_spec_case(sr):
    """1 bloc de 4800 = 10 blocs de 480 (à 1e-6 près, à graine égale), en pleine parole."""
    x, a, _ = phrase(sr)
    seg = x[a - 480:a - 480 + 4800 * 3]
    one = run(RadioVoice(sr, seed=5), seg, 4800)
    ten = run(RadioVoice(sr, seed=5), seg, 480)
    assert one.shape == ten.shape == seg.shape and one.dtype == np.float32
    assert np.max(np.abs(one - ten)) <= 1e-6
    assert rms(one) > 0.01                                   # le test porte bien sur du son


@pytest.mark.parametrize("sr", [44100, 48000])
def test_block_split_invariance_many_sizes(sr):
    x, _, _ = phrase(sr, tail=0.7)
    ref = run(RadioVoice(sr, amount=0.8, crackle=1.0, seed=9), x, len(x))
    rng = np.random.default_rng(0)
    cases = {bs: [bs] * (len(x) // bs + 1) for bs in (7, 64, 480, 1024, 8192, 20000)}
    cases["hasard"] = [int(v) for v in rng.integers(1, 3000, 4000)]
    cases["petits"] = [int(v) for v in rng.integers(1, 40, 80000)]
    for name, sizes in cases.items():
        y = run_sizes(RadioVoice(sr, amount=0.8, crackle=1.0, seed=9), x, sizes)
        assert np.max(np.abs(y - ref)) <= 1e-6, name


def test_block_split_invariance_sample_by_sample():
    x, a, _ = phrase(SR)
    seg = x[a - 200:a + 9000]                                # ouverture de la porte comprise
    ref = run(RadioVoice(SR, seed=2), seg, len(seg))
    one = run(RadioVoice(SR, seed=2), seg, 1)
    assert np.max(np.abs(one - ref)) <= 1e-6


def test_block_split_invariance_with_set_and_real_voice():
    x, a, _ = real_voice(SR)

    def go(bs: int, cut: int) -> np.ndarray:                 # même instant du `set` dans tous les cas
        fx = RadioVoice(SR, amount=0.2, crackle=0.2, seed=4)
        y1 = run(fx, x[:cut], bs)
        fx.set(amount=1.0, crackle=1.0, squelch=False)
        return np.concatenate([y1, run(fx, x[cut:], bs)])

    for cut in (a + 9600, a - 4800):                         # en pleine parole / pendant le silence
        ref = go(480, cut)
        for bs in (48, 4800, 1000):
            assert np.max(np.abs(go(bs, cut) - ref)) <= 1e-6, (cut, bs)


def _closing_instants(x: np.ndarray, **kw) -> tuple[int, int]:
    """Rend (instant où la porte se ferme, instant où la queue de fermeture est finie), à 16 éch. près."""
    fx = RadioVoice(SR, **kw)
    closed = end = None
    was = False
    for i in range(0, len(x), 16):
        fx.process(x[i:i + 16])
        if was and not fx.talking and closed is None:
            closed = i
        was = fx.talking
        if closed is not None and end is None and fx._act == 0:
            end = i + 16
    assert closed is not None and end is not None
    return closed, end


def test_block_split_invariance_set_crackle_during_closing_tail():
    """set(crackle) pendant le « pschit », puis la voix reprend juste après : même son quel que soit le découpage."""
    x, a, b = phrase(SR, lead=0.1, tail=1.0)
    kw = dict(amount=0.6, crackle=0.0, squelch=True, seed=1)
    closed, end = _closing_instants(x, **kw)
    assert 0.09 * SR < end - closed < 0.13 * SR              # pschit 105 ms + retour à zéro
    for before_ms, after_ms in ((11, 3), (30, 3), (11, 12), (50, 8)):
        t_set = end - int(before_ms * 1e-3 * SR)
        t_voice = end + int(after_ms * 1e-3 * SR)
        x2 = np.concatenate([x[:b], np.zeros(t_voice - b, np.float32), x[a:b], np.zeros(SR // 2, np.float32)])

        def go(bs: int) -> np.ndarray:
            fx = RadioVoice(SR, **kw)
            y1 = run(fx, x2[:t_set], 480)
            fx.set(crackle=1.0)
            return np.concatenate([y1, run(fx, x2[t_set:], bs)])

        ref = go(len(x2))
        for bs in (480, 64, 2048, 8192):
            assert np.max(np.abs(go(bs) - ref)) <= 1e-6, (before_ms, after_ms, bs)


# ------------------------------------------------------------------ amount = 0, silence
def test_amount_zero_is_bit_exact():
    """amount=0 sans grésillement ni talkie : la voix sort octet pour octet, même forte, en pleine parole."""
    x, a, b = phrase(SR)
    peak = a + int(np.argmax(np.abs(x[a:b])))
    x = (x / abs(float(x[peak]))).astype(np.float32)         # crête à 1,0 au milieu d'une syllabe
    assert abs(float(x[peak])) == 1.0 and rms(x[a:b]) > 0.2
    x[5000] = 1.0                                            # une crête isolée dans le silence
    x[100] = x[a + 3000] = -0.0                              # même le signe d'un zéro est gardé
    t = np.arange(SR) / SR
    sine = np.sin(2 * np.pi * 440 * t).astype(np.float32)    # sinus à 0 dBFS
    for s in (x, sine):
        fx = RadioVoice(SR, amount=0.0, crackle=0.0, squelch=False)
        y = run(fx, s)
        assert y.dtype == np.float32 and y.tobytes() == s.tobytes()
    assert fx.talking is True                                # la porte était bien ouverte (on « parlait »)


def test_amount_zero_is_bit_exact_on_loud_real_voice():
    x, a, b = real_voice(SR)
    x = np.clip(x * (0.3 / rms(x[a:b])), -1.0, 1.0).astype(np.float32)     # voix forte, crêtes à 1,0
    assert np.max(np.abs(x)) == 1.0
    y = run(RadioVoice(SR, amount=0.0, crackle=0.0, squelch=False), x)
    assert y.tobytes() == x.tobytes()


def test_switch_to_amount_zero_is_smooth_on_full_scale_signal():
    """Le limiteur s'efface en douceur quand amount arrive à 0 : pas de saut, puis voix intacte."""
    t = np.arange(2 * SR) / SR
    x = np.sin(2 * np.pi * 100 * t).astype(np.float32)       # 0 dBFS, pente propre 0,013
    fx = RadioVoice(SR, amount=0.6, crackle=0.0, squelch=False)
    y1 = run(fx, x[:SR])
    fx.set(amount=0.0)
    y = np.concatenate([y1, run(fx, x[SR:])])
    assert np.max(np.abs(y1)) <= 0.98 + 1e-6
    assert _max_step_around(y, SR, int(0.2 * SR)) <= 0.05
    assert np.array_equal(y[-SR // 2:], x[-SR // 2:])
    # réglage minuscule : le plafond glisse de 1,0 (amount=0) à 0,98 (amount >= 0,05), jamais au-dessus
    loud = (3.0 * np.sin(2 * np.pi * 700 * t[:SR])).astype(np.float32)
    for amount, ceil in ((0.01, 1.0), (0.03, 1.0), (0.05, 0.98)):
        peak = float(np.max(np.abs(run(RadioVoice(SR, amount=amount, crackle=1.0, seed=2), loud))))
        assert peak <= ceil + 1e-6, (amount, peak)


def test_amount_zero_keeps_voice_and_only_adds_noise_while_talking():
    x, a, b = phrase(SR)
    fx = RadioVoice(SR, amount=0.0, crackle=1.0, squelch=True, seed=1)
    y = run(fx, x)
    assert np.array_equal(y[:a], x[:a])                     # avant la parole : rien
    assert np.array_equal(y[b + int(AFTER * SR):], x[b + int(AFTER * SR):])  # après les queues : rien
    d = (y - x)[a:b]
    assert 0.002 < rms(d) < 0.5 * rms(x[a:b])               # du grésillement, sous la voix


def test_silence_in_silence_out():
    fx = RadioVoice(SR, amount=1.0, crackle=1.0, seed=3)
    for bs in (1, 64, 480, 8192):
        y = fx.process(np.zeros(bs, np.float32))
        assert y.shape == (bs,) and y.dtype == np.float32 and not y.any()
    assert fx.talking is False


def test_output_is_exactly_zero_after_tails():
    for sr in (44100, 48000):
        x, _, b = phrase(sr, tail=3.0)
        fx = RadioVoice(sr, amount=1.0, crackle=1.0, squelch=True, seed=3)
        y = run(fx, x)
        after = y[b:]
        last = np.flatnonzero(after)[-1] / sr                # dernier échantillon non nul après la voix
        assert HOLD < last < HOLD + 0.2, last                # maintien + « pschit » ~105 ms
        assert not after[int(AFTER * sr):].any()             # ensuite : zéros exacts, pas « presque »
        assert fx.talking is False


def test_quiet_room_noise_gets_no_crackle():
    """Un bruit de fond faible (sous le seuil) ne déclenche ni souffle, ni craquement, ni clic."""
    r = np.random.default_rng(0)
    x = (r.standard_normal(SR) * 10 ** (-62 / 20)).astype(np.float32)
    fx = RadioVoice(SR, crackle=1.0, squelch=True, seed=1)
    y = run(fx, x)
    clean = run(RadioVoice(SR, crackle=0.0, squelch=False, seed=1), x)
    assert fx.talking is False and np.array_equal(y, clean)


@pytest.mark.parametrize("amount", [0.3, 0.6, 1.0])
def test_room_noise_is_not_amplified_during_pauses(amount):
    """Pendant les pauses, le bruit de fond du micro ne ressort pas plus fort qu'il n'est entré."""
    x, a, b = phrase(SR, tail=2.6)
    n = len(x)
    w = np.random.default_rng(5).standard_normal(2 * n)
    room = w + 3.0 * np.convolve(w, np.ones(48) / 48, "same")       # bruit de pièce : plus de graves
    room *= 10 ** (-60 / 20) / rms(room)
    xin = (np.tile(x, 2) + room).astype(np.float32)                 # 2e prise de parole : régime établi
    fx = RadioVoice(SR, amount=amount, seed=1)
    y = run(fx, xin)
    assert fx.talking is False
    p0 = n + b + SR                                                 # 1 s après la fin de la voix
    yp, xp = y[p0:p0 + 65536], xin[p0:p0 + 65536]
    assert band_db(yp, SR, 300, 3400) - band_db(xp, SR, 300, 3400) <= 3.0
    assert db(rms(yp)) - db(rms(xp)) <= 0.5
    assert abs(db(rms(y[n + a:n + b])) - db(rms(xin[n + a:n + b]))) <= 2.0     # et la parole reste au bon niveau


def test_voice_too_quiet_to_open_the_gate_is_not_boosted():
    x, a, b = phrase(SR, level=0.004)                        # -48 dBFS : sous le seuil de la porte
    for amount in (0.6, 1.0):
        fx = RadioVoice(SR, amount=amount, seed=1)
        y = run(fx, x)
        assert fx.talking is False
        assert db(rms(y[a:b])) - db(rms(x[a:b])) <= 2.0, amount


@pytest.mark.parametrize("source", ["synth", "real"])
@pytest.mark.parametrize("level_db", [-12.0, -6.0])
def test_first_word_after_start_or_reset_sounds_like_the_next_ones(source, level_db):
    """Démarrage ou reset() : les 100 premières ms de voix sortent au même niveau qu'en régime établi."""
    x, a, b = phrase(SR, tail=0.6) if source == "synth" else real_voice(SR, tail=0.6)
    x = np.clip(x * (10 ** (level_db / 20) / rms(x[a:b])), -1.0, 1.0).astype(np.float32)
    n, w = len(x), int(0.1 * SR)
    s = a + int(np.flatnonzero(np.abs(x[a:]) > 0.3 * np.max(np.abs(x)))[0])
    fx = RadioVoice(SR, amount=1.0, crackle=0.0, squelch=False)
    y = run(fx, np.tile(x, 5))
    steady = db(rms(y[4 * n + s:4 * n + s + w]))             # 5e fois la même phrase
    first = db(rms(y[s:s + w]))
    assert abs(first - steady) <= 2.0, first - steady
    fx.reset()
    again = db(rms(run(fx, x)[s:s + w]))
    assert abs(again - first) < 1e-6                         # reset = comme au démarrage


# ------------------------------------------------------------------ grésillement, porte, talkie
def _noise_part(x: np.ndarray, sr: int, **kw) -> np.ndarray:
    """Ce que le grésillement / les clics ajoutent : sortie avec, moins sortie sans."""
    wet = run(RadioVoice(sr, seed=11, **kw), x)
    dry = run(RadioVoice(sr, seed=11, **{**kw, "crackle": 0.0, "squelch": False}), x)
    return wet - dry


@pytest.mark.parametrize("source", ["synth", "real"])
def test_crackle_only_while_talking(source):
    x, a, b = phrase(SR, lead=0.5) if source == "synth" else real_voice(SR, lead=0.5)
    nz = _noise_part(x, SR, crackle=0.5, squelch=False)
    assert not nz[:a].any()                                  # avant : rien du tout
    assert not nz[b + int((HOLD + 0.15) * SR):].any()        # après le maintien et le fondu : rien
    talk = nz[a + int(0.05 * SR):b]
    voice = run(RadioVoice(SR, seed=11, crackle=0.0, squelch=False), x)[a:b]
    rel = db(rms(talk)) - db(rms(voice))
    assert -32.0 < rel < -14.0, rel                          # présent, nettement sous la voix
    # craquements = impulsions : la crête dépasse de loin le souffle
    assert np.max(np.abs(talk)) > 6 * np.median(np.abs(talk))
    # le bruit ajouté reste dans la bande radio
    seg = talk[:1 << int(np.log2(len(talk)))]
    assert band_db(seg, SR, 400, 3400) - band_db(seg, SR, 8000, 20000) > 25
    assert band_db(seg, SR, 400, 3400) - band_db(seg, SR, 20, 150) > 15


def test_crackle_amount_scales_and_zero_means_none():
    x, a, b = phrase(SR)
    lv = [rms(_noise_part(x, SR, crackle=c, squelch=False)[a:b]) for c in (0.0, 0.25, 0.5, 1.0)]
    assert lv[0] == 0.0 and lv[1] < lv[2] < lv[3]
    assert 3.0 < db(lv[3]) - db(lv[2]) < 9.0


def test_gate_hold_bridges_short_pauses_and_closes_after_hold():
    x, a, b = phrase(SR, tail=1.0)                           # pauses de ~70 ms entre syllabes
    fx = RadioVoice(SR, seed=1)
    flags = []
    for i in range(0, len(x), 240):
        fx.process(x[i:i + 240])
        flags.append(fx.talking)
    t = (np.arange(len(flags)) + 1) * 240
    flags = np.array(flags)
    assert not flags[t <= a].any()
    assert flags[(t > a + int(0.03 * SR)) & (t <= b)].all()  # ne retombe pas entre les syllabes
    closed_at = t[np.flatnonzero(flags)[-1]] - b
    assert (HOLD - 0.05) * SR < closed_at < (HOLD + 0.07) * SR   # maintien ~0,7 s
    assert not flags[t > b + int((HOLD + 0.1) * SR)].any()


def test_normal_pause_in_a_sentence_keeps_the_channel_open():
    """RADIO-2 : une pause normale entre deux groupes de mots (~0,45 s) ne fait ni « pschit » ni
    clic au milieu de la phrase : la porte reste ouverte, comme un talkie dont on tient le bouton."""
    x1, a1, b1 = phrase(SR, lead=0.3, tail=0.0)
    gap = int(0.45 * SR)
    x = np.concatenate([x1, np.zeros(gap, np.float32), x1[a1:], np.zeros(SR, np.float32)])
    fx = RadioVoice(SR, seed=1)
    flags = []
    for i in range(0, len(x), 480):
        fx.process(x[i:i + 480])
        flags.append(fx.talking)
    t = (np.arange(len(flags)) + 1) * 480
    flags = np.array(flags)
    second_end = b1 + gap + (b1 - a1)
    inside = (t > a1 + int(0.03 * SR)) & (t <= second_end)
    assert flags[inside].all()                               # ouverte d'un bout à l'autre
    on = _noise_part(x, SR, crackle=0.0, squelch=True)
    assert np.max(np.abs(on[b1 + int(0.15 * SR):b1 + gap + int(0.12 * SR)])) < 1e-9   # aucun bruit de talkie


@pytest.mark.parametrize("amount", [0.6, 1.0])
def test_room_noise_does_not_breathe_between_words(amount):
    """RADIO-3 : porte encore ouverte juste après un mot, le bruit de fond du micro (ventilateur,
    -50 dBFS) ne ressort pas beaucoup plus fort que quand la porte est fermée (pas de souffle qui
    « respire »), et la voix garde son niveau."""
    x1, a1, b1 = phrase(SR, tail=0.0)
    x = np.concatenate([x1, x1, np.zeros(int(1.8 * SR), np.float32)])   # 2e phrase : régime établi
    x *= 10 ** (-26 / 20) / rms(x1[a1:b1])
    n = len(x)
    w = np.random.default_rng(3).standard_normal(n)
    fan = np.convolve(w, np.ones(12) / 12, "same")               # plus de graves qu'un souffle blanc
    fan *= 10 ** (-50 / 20) / rms(fan)
    xin = (x + fan).astype(np.float32)
    fx = RadioVoice(SR, amount=amount, crackle=0.0, squelch=False, seed=1)
    y = run(fx, xin)
    b = len(x1) + b1
    held = slice(b + int(0.08 * SR), b + int((HOLD - 0.1) * SR))     # pause, porte ouverte
    closed = slice(b + int((HOLD + 0.3) * SR), b + int((HOLD + 1.1) * SR))
    g_held = band_db(y[held], SR, 300, 3400) - band_db(xin[held], SR, 300, 3400)
    g_closed = band_db(y[closed], SR, 300, 3400) - band_db(xin[closed], SR, 300, 3400)
    assert g_held - g_closed < 3.0, (g_held, g_closed)
    voice = slice(len(x1) + a1, b)
    assert abs(db(rms(y[voice])) - db(rms(xin[voice]))) <= 2.0


def test_squelch_open_click_and_closing_pschit():
    x1, a1, b1 = phrase(SR, tail=1.0)
    x = np.concatenate([x1, x1])                             # 2e prise de parole : niveau de voix connu
    a, b = len(x1) + a1, len(x1) + b1
    on = _noise_part(x, SR, crackle=0.0, squelch=True)
    off = _noise_part(x, SR, crackle=0.0, squelch=False)
    assert not off.any()                                     # sans talkie ni grésillement : rien d'ajouté
    assert not on[:a1].any() and not on[b1 + int(AFTER * SR):a].any()
    assert np.max(np.abs(on[a1:a1 + int(0.09 * SR)])) > 0.005    # 1re ouverture : clic aussi (plus discret)
    voice = rms(run(RadioVoice(SR, crackle=0.0, squelch=False), x)[a:b])
    # clic + bouffée à l'ouverture, dans les 90 premières ms
    o = a + int(np.flatnonzero(on[a:])[0])                   # instant où la porte s'ouvre
    assert o - a < 0.03 * SR                                 # ouverture rapide (pas de mot mangé)
    head = on[o:o + int(0.085 * SR)]
    assert 0.3 * voice < np.max(np.abs(head)) < 3.0 * voice
    assert np.max(np.abs(head[:int(0.004 * SR)])) > 2 * np.max(np.abs(head[int(0.03 * SR):]))   # un clic, puis ça s'éteint
    assert np.max(np.abs(on[o + int(0.12 * SR):b + int((HOLD - 0.05) * SR)])) < 1e-9
    # « pschit » de fermeture : 60–150 ms, juste après le maintien, puis plus rien
    idx = np.flatnonzero(on[b:])
    start, end = idx[0] / SR, idx[-1] / SR
    assert HOLD - 0.05 < start < HOLD + 0.05 and 0.06 <= end - start <= 0.15, (start, end)
    tail = on[b + idx[0]:b + idx[-1] + 1]
    assert 0.05 * voice < rms(tail) < 0.6 * voice
    # pas de bip : c'est du souffle, pas une note (aucune raie ne domine le spectre)
    seg = tail[:4096] * np.hanning(4096)
    sp = np.abs(np.fft.rfft(seg)) ** 2
    assert sp.max() < 0.08 * sp.sum()


def test_talking_flag_and_threshold_setting():
    x, _, _ = phrase(SR, level=0.004)                        # voix très faible (-48 dBFS)
    fx = RadioVoice(SR, seed=1)
    run(fx, x[:int(0.8 * SR)])
    assert fx.talking is False                               # sous le seuil par défaut
    fx2 = RadioVoice(SR, seed=1, threshold_db=-60.0)
    run(fx2, x[:int(0.8 * SR)])
    assert fx2.talking is True
    fx.set(threshold_db=-60.0)
    assert fx.threshold_db == -60.0
    run(fx, x[int(0.8 * SR):int(1.2 * SR)])
    assert fx.talking is True


# ------------------------------------------------------------------ bande passante, niveau, crêtes
@pytest.mark.parametrize("sr", [44100, 48000])
def test_bandwidth_is_narrow(sr):
    """Bruit blanc « parlé » : on compare le spectre de sortie à celui d'entrée, bande par bande."""
    r = np.random.default_rng(3)
    n = 1 << 16
    x = (r.standard_normal(n + sr) * 0.05).astype(np.float32)

    def gain(amount: float, lo: float, hi: float) -> float:
        y = run(RadioVoice(sr, amount=amount, crackle=0.0, squelch=False), x)[sr:]
        return band_db(y, sr, lo, hi) - band_db(x[sr:], sr, lo, hi)

    for amount, floor in ((1.0, 30.0), (0.6, 18.0)):
        mid = gain(amount, 600, 2400)
        assert mid - gain(amount, 40, 110) > floor           # graves coupés
        assert mid - gain(amount, 8000, 16000) > floor       # aigus coupés
        assert abs(mid - gain(amount, 1500, 1900)) < 6       # milieu de bande à peu près plat
    # bords de bande à amount=1 : encore là vers 350 et 3000 Hz, déjà bien coupé à 150 et 6000 Hz
    mid = gain(1.0, 600, 2400)
    assert mid - gain(1.0, 330, 400) < 6 and mid - gain(1.0, 2800, 3300) < 6
    assert mid - gain(1.0, 130, 170) > 10 and mid - gain(1.0, 5500, 6500) > 10
    # amount faible : coupe nettement moins
    soft = gain(0.3, 600, 2400)
    assert 6 < soft - gain(0.3, 40, 110) < 25 and 6 < soft - gain(0.3, 8000, 16000) < 25


@pytest.mark.parametrize("source", ["synth", "real"])
@pytest.mark.parametrize("amount", [0.3, 0.6, 1.0])
def test_output_level_close_to_input_level(source, amount):
    x, a, b = phrase(SR, dur=2.4) if source == "synth" else real_voice(SR)
    for gain_db in (-14.0, 0.0):                             # micro faible / micro normal
        xs = (x * 10 ** (gain_db / 20)).astype(np.float32)
        y = run(RadioVoice(SR, amount=amount, seed=6), xs)
        diff = db(rms(y[a:b])) - db(rms(xs[a:b]))
        assert abs(diff) <= 2.0, (gain_db, diff)


@pytest.mark.parametrize("amount", [0.1, 0.6, 1.0])
def test_never_clips_with_full_scale_input(amount):
    t = np.arange(SR) / SR
    r = np.random.default_rng(1)
    voice, _, _ = phrase(SR)
    signals = {
        "sinus 1 kHz": np.sin(2 * np.pi * 1000 * t),
        "sinus 100 Hz": np.sin(2 * np.pi * 100 * t),
        "carré": np.sign(np.sin(2 * np.pi * 440 * t)),
        "bruit": np.clip(r.standard_normal(SR), -1, 1),
        "voix à 0 dBFS": voice / np.max(np.abs(voice)),
        "trop fort (x3)": 3.0 * np.sin(2 * np.pi * 700 * t),
    }
    for name, s in signals.items():
        y = run(RadioVoice(SR, amount=amount, crackle=1.0, seed=2), s.astype(np.float32))
        assert np.isfinite(y).all(), name
        assert np.max(np.abs(y)) <= 0.98 + 1e-6, (name, float(np.max(np.abs(y))))


def test_garbage_input_never_gives_nan():
    fx = RadioVoice(SR, amount=1.0, crackle=1.0, seed=1)
    x, _, _ = phrase(SR)
    x = x.copy()
    x[1000], x[2000], x[3000], x[4000] = np.nan, np.inf, -np.inf, 1e30
    y = run(fx, x)
    assert np.isfinite(y).all() and np.max(np.abs(y)) <= 0.98 + 1e-6
    y2 = run(fx, phrase(SR)[0])                              # et l'effet s'en remet
    assert np.isfinite(y2).all() and rms(y2) > 0.01


def test_no_added_latency():
    """Le son traité n'est pas retardé : le meilleur alignement entrée/sortie est à moins de 5 ms."""
    x, a, b = phrase(SR)
    y = run(RadioVoice(SR, amount=1.0, crackle=0.0, squelch=False), x)
    seg = slice(a, b)
    env_x = np.convolve(np.abs(x[seg]), np.ones(48) / 48, "same")
    env_y = np.convolve(np.abs(y[seg]), np.ones(48) / 48, "same")
    lags = range(-480, 481, 8)
    score = [float(np.dot(env_x[480:-480], np.roll(env_y, -lag)[480:-480])) for lag in lags]
    best = list(lags)[int(np.argmax(score))]
    assert abs(best) <= 0.005 * SR, best
    # et la sortie réagit dès le premier bloc de parole
    first = np.flatnonzero(np.abs(x) > 0.01)[0]
    assert np.max(np.abs(y[first:first + 96])) > 0.003


# ------------------------------------------------------------------ réglages en direct
def _max_step_around(y: np.ndarray, at: int, span: int) -> float:
    return float(np.max(np.abs(np.diff(y[at - 2:at + span]))))


@pytest.mark.parametrize("change", [dict(amount=1.0), dict(amount=0.0), dict(amount=0.2),
                                    dict(squelch=False), dict(crackle=0.0),
                                    dict(amount=0.0, crackle=0.0, squelch=False)])
def test_set_makes_no_click(change):
    t = np.arange(2 * SR) / SR
    x = (0.25 * np.sin(2 * np.pi * 300 * t) * (1 + 0.3 * np.sin(2 * np.pi * 3 * t))).astype(np.float32)
    natural = float(np.max(np.abs(np.diff(x))))              # ~0,013 : pente propre au signal
    fx = RadioVoice(SR, amount=0.6, crackle=0.0, seed=1)
    cut = SR                                                 # réglage changé en plein son
    y1 = run(fx, x[:cut])
    fx.set(**change)
    y2 = run(fx, x[cut:])
    y = np.concatenate([y1, y2])
    step = _max_step_around(y, cut, int(0.2 * SR))
    assert step <= 0.05, step
    assert step <= 4 * max(natural, _max_step_around(y, cut - int(0.3 * SR), int(0.2 * SR)))
    for k, v in change.items():
        assert getattr(fx, k) == v


def test_set_crackle_fades_in_and_values_are_clamped():
    x, a, b = phrase(SR, dur=2.4)
    cut = a + int(0.8 * SR)
    fx = RadioVoice(SR, amount=0.0, crackle=0.0, squelch=False, seed=1)
    y1 = run(fx, x[:cut])
    fx.set(crackle=1.0)
    y2 = run(fx, x[cut:])
    nz = np.concatenate([y1, y2]) - x
    assert not nz[:cut].any()
    assert np.max(np.abs(nz[cut:cut + 48])) < 0.2 * np.max(np.abs(nz[cut + 4800:b]))   # monte en douceur
    fx.set(amount=7, crackle=-3)
    assert fx.amount == 1.0 and fx.crackle == 0.0
    fx.set(amount=float("nan"))
    assert fx.amount == 0.0
    fx.set()                                                 # rien à changer : pas d'erreur
    assert fx.squelch is False


def test_set_from_another_thread_while_processing():
    x, _, _ = phrase(SR, dur=2.4)
    fx = RadioVoice(SR, seed=1)
    stop = threading.Event()

    def fiddle() -> None:
        r = np.random.default_rng(0)
        while not stop.is_set():
            fx.set(amount=float(r.random()), crackle=float(r.random()), squelch=bool(r.random() < 0.5))

    th = threading.Thread(target=fiddle, daemon=True)
    th.start()
    try:
        y = run(fx, np.tile(x, 2), 128)
    finally:
        stop.set()
        th.join(2.0)
    assert not th.is_alive() and np.isfinite(y).all() and np.max(np.abs(y)) <= 0.98 + 1e-6


# ------------------------------------------------------------------ graine, reset
def test_seed_and_reset():
    x, a, b = phrase(SR)
    y1 = run(RadioVoice(SR, seed=42), x)
    assert np.array_equal(y1, run(RadioVoice(SR, seed=42), x))          # même graine : même son
    assert not np.array_equal(y1, run(RadioVoice(SR, seed=43), x))      # autre graine : autre bruit
    fx = RadioVoice(SR, seed=42)
    run(fx, x[:a + 9000])                                               # s'arrête en pleine parole
    assert fx.talking is True
    fx.reset()
    assert fx.talking is False
    assert np.array_equal(run(fx, x), y1)                               # reset = comme neuf
    fx2 = RadioVoice(SR, seed=None)                                     # sans graine : marche aussi
    y3 = run(fx2, x)
    fx2.reset()
    assert np.array_equal(run(fx2, x), y3)


def test_talking_is_false_after_reset_even_if_it_lands_during_a_block():
    """reset() depuis l'interface pendant qu'un bloc est en cours, puis plus aucun bloc : le voyant s'éteint."""
    x, a, _ = phrase(SR)
    fx = RadioVoice(SR, seed=1)
    run(fx, x[:a + 9600])
    assert fx.talking is True
    inner = fx._chunk

    def chunk(xin: np.ndarray, out: np.ndarray) -> None:
        inner(xin, out)
        fx.reset()                                           # ce que ferait l'autre fil à cet instant

    fx._chunk = chunk
    fx.process(x[a + 9600:a + 10080])
    fx._chunk = inner
    assert fx.talking is False
    run(fx, x[:a + 9600])                                    # et ça repart normalement
    assert fx.talking is True
    with pytest.raises(AttributeError):
        fx.talking = False                                   # lecture seule


# ------------------------------------------------------------------ tailles, fréquences, formes
@pytest.mark.parametrize("sr", [8000, 16000, 22050, 44100, 48000, 96000])
def test_all_samplerates_and_block_sizes(sr):
    x, a, b = phrase(sr, dur=0.8, tail=1.0)
    fx = RadioVoice(sr, seed=1)
    sizes = [1, 2, 3, 5, 17, 100, 479, 480, 481, 1023, 1024, 4096, 8191, 8192]
    y = run_sizes(fx, x, sizes * (len(x) // sum(sizes) + 2))
    assert y.shape == x.shape and y.dtype == np.float32 and np.isfinite(y).all()
    assert np.max(np.abs(y)) <= 0.98 + 1e-6
    assert abs(db(rms(y[a:b])) - db(rms(x[a:b]))) < 4.0
    assert not y[:a].any() and not y[b + int(AFTER * sr):].any()


def test_shapes_dtypes_and_out_argument():
    fx = RadioVoice(SR, seed=1)
    assert fx.process(np.zeros(0, np.float32)).shape == (0,)
    x, _, _ = phrase(SR)
    b = x[14000:14480]
    ref = RadioVoice(SR, seed=1).process(b)
    assert np.array_equal(RadioVoice(SR, seed=1).process(b.astype(np.float64)), ref)
    assert np.array_equal(RadioVoice(SR, seed=1).process(b.reshape(-1, 1)), ref)   # colonne (n, 1)
    assert np.array_equal(RadioVoice(SR, seed=1).process(b[::-1][::-1]), ref)      # vue non contiguë
    assert np.array_equal(RadioVoice(SR, seed=1).process(list(b)), ref)
    out = np.empty(480, np.float32)
    assert RadioVoice(SR, seed=1).process(b, out=out) is out and np.array_equal(out, ref)
    buf = b.copy()                                                                  # sur place
    RadioVoice(SR, seed=1).process(buf, out=buf)
    assert np.array_equal(buf, ref)
    big = RadioVoice(SR, seed=1).process(np.tile(x, 2)[:30000])                     # > 8192 d'un coup
    assert big.shape == (30000,)
    assert not b.flags.writeable or np.array_equal(b, x[14000:14480])               # l'entrée n'est pas modifiée


def test_public_lfilter_fallback_gives_same_sound(monkeypatch):
    """Si le noyau rapide de scipy n'est pas utilisable, on retombe sur lfilter : même résultat."""
    x, _, _ = phrase(SR)
    fast = RadioVoice(SR, seed=3)
    monkeypatch.setattr(livefx, "_USE_CORE", False)
    slow = RadioVoice(SR, seed=3)
    monkeypatch.undo()
    assert slow._lfilter is not fast._lfilter and slow._lfilter.__name__ == "public"
    assert np.max(np.abs(run(slow, x) - run(fast, x))) <= 1e-9


# ------------------------------------------------------------------ vitesse (callback audio)
def _timings(fx: RadioVoice, x: np.ndarray, bs: int, nblk: int) -> np.ndarray:
    ts = np.empty(nblk)
    pc = time.perf_counter
    for i in range(nblk):
        blk = x[i * bs:(i + 1) * bs]
        t0 = pc()
        fx.process(blk)
        ts[i] = pc() - t0
    return ts * 1e3


def test_speed_480_sample_blocks():
    """Coût visé : < 0,25 ms par bloc de 480 échantillons (moyenne sur 2 000 blocs de parole)."""
    v, _, _ = phrase(SR, lead=0.1, tail=0.3, dur=2.4)
    nblk, bs = 2000, 480
    x = np.tile(v, nblk * bs // len(v) + 2)
    runs = np.array([_timings(RadioVoice(SR, seed=1), x, bs, nblk) for _ in range(3)])
    best = runs[np.argmin(runs.mean(axis=1))]                # la machine est partagée : meilleur de 3
    own = runs.min(axis=0)                                   # coût propre de chaque bloc (hors ordonnanceur)
    print(f"\nlivefx 480 @48k : moyenne {best.mean() * 1e3:.0f} us, médiane {np.median(best) * 1e3:.0f} us, "
          f"p99 {np.percentile(best, 99) * 1e3:.0f} us, pire {best.max() * 1e3:.0f} us ; "
          f"pire coût propre (min de 3 passages) {own.max() * 1e3:.0f} us")
    assert best.mean() < 0.25, best.mean()
    assert own.max() < 0.5, own.max()                        # aucun bloc n'est cher par construction


def test_worst_block_is_cheap_by_construction():
    """Porte qui se ferme et se rouvre + fin de rampe d'amount dans le même bloc de 480.

    La chaîne de la voix n'est calculée qu'une fois par bloc : seuls le suivi de niveau et le bruit
    sont refaits par tronçon. On compte les passages de filtre (sûr) et on mesure le temps (indicatif).
    """
    x, _, _ = phrase(SR, lead=0.1, tail=1.0)
    closed, _ = _closing_instants(x, seed=1, crackle=1.0)
    x2 = x.copy()
    x2[closed + 40:closed + 4840] = (0.3 * np.sin(2 * np.pi * 900 * np.arange(4800) / SR)).astype(np.float32)
    pad = (100 - closed) % 480                               # la porte se ferme au 100e échantillon d'un bloc
    x2 = np.concatenate([np.zeros(pad, np.float32), x2])
    j0 = (closed + pad) // 480                               # bloc où elle se ferme puis se rouvre
    nblk = j0 + 4

    def play(count: bool) -> np.ndarray:
        fx = RadioVoice(SR, seed=1, amount=0.6, crackle=1.0)
        calls = [0]
        if count:
            inner = fx._lfilter

            def counted(b, a, x, zi):
                calls[0] += 1
                return inner(b, a, x, zi)

            fx._lfilter = counted
        res = np.empty(nblk)
        pc = time.perf_counter
        for j in range(nblk):
            if j == j0:
                fx.set(amount=0.6 + 200 / fx._ramp_n)        # rampe qui finit au milieu de ce bloc
            c0, t0 = calls[0], pc()
            fx.process(x2[j * 480:(j + 1) * 480])
            res[j] = calls[0] - c0 if count else (pc() - t0) * 1e3
        return res

    calls = play(True)
    usual = int(np.median(calls[j0 - 20:j0]))                # bloc de parole ordinaire
    assert calls[j0] > usual                                 # le bloc visé est bien coupé en tronçons
    assert calls.max() <= usual + 8, (calls.max(), usual)    # avant : tout recalculé par tronçon (x 3 ou 4)
    cost = np.min([play(False) for _ in range(9)], axis=0)   # machine partagée : meilleur de 9
    print(f"\nlivefx pire bloc (fermeture + réouverture + fin de rampe) : {cost[j0] * 1e3:.0f} us ; "
          f"bloc ordinaire {np.median(cost[j0 - 20:j0]) * 1e3:.0f} us")
    # visé : 0,25 ms ; la limite laisse de la marge aux machines lentes (CI Windows : 0,36 ms),
    # un bloc dure 10 ms
    assert cost[j0] < 1.0, cost[j0]


def test_silence_is_nearly_free_even_after_speech():
    """Après la parole, les filtres s'éteignent pour de bon (pas de nombres dénormalisés qui rament)."""
    x, _, _ = phrase(SR, tail=0.2)
    fx = RadioVoice(SR, amount=1.0, crackle=1.0, seed=1)
    run(fx, x)
    z = np.zeros(480, np.float32)
    ts = _timings(fx, np.zeros(480 * 3000, np.float32), 480, 3000)      # 30 s de silence
    assert not fx.process(z).any()
    assert np.median(ts[:200]) < 0.25                        # pendant l'extinction : coût normal
    assert np.median(ts[-500:]) < 0.02                       # ensuite : quasi gratuit
    assert fx._zeroed is True
