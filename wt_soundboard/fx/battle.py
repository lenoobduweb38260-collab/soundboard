"""battle.py — AMBIANCE DE BATAILLE et RADIO, 100 % synthétisées (numpy + scipy).

Aucun échantillon externe : bruit filtré sous enveloppe, bruit à bande étroite dont le centre
glisse (hétérodyne), trains d'impulsions (moteur, crépitement), synthèse additive (klaxon),
modes amortis (tôle), petites réverbérations à réponse impulsionnelle calculée.
Interface commune de W/docs/DRAMA.md :

    SR = 44100
    son(seed=0, intensity=1.0, **params) -> np.ndarray float32 mono, crête <= 0,9
    SOUNDS = {nom: fonction}    INFO = {nom: {"role", "dur_s", "desc", ...}}

TOUJOURS appeler avec des mots-clés (`engine_roar(seed=3, dur=1.5)`) : le 1er argument positionnel
est la graine, pas la durée (une graine non entière lève TypeError).

`intensity` : <= 1 règle le niveau (crête = 0,85 x intensity) ; > 1 garde la crête à 0,85 et ajoute
une saturation douce (son plus dense). Bornée à [0,05 ; 2].

Portage de drama/battle.py : mêmes échantillons, scipy chargé au premier appel, aucune écriture de fichier.
"""
from __future__ import annotations

import functools
import zlib

import numpy as np
from ._sp import signal

SR = 44100
PEAK = 0.85               # crête de sortie à intensity = 1
BAND = (120.0, 7000.0)    # bande utile d'un chat vocal
MID = (300.0, 3000.0)     # bande de la voix que battle_bed laisse dégagée
T0 = 0.002                # les chocs partent 2 ms après le début du tableau

__all__ = ["SR", "SOUNDS", "INFO", "measure", "distant_explosion", "mg_burst", "mg_burst_near",
           "mg_burst_far", "ricochet", "incoming_whistle", "alarm_klaxon", "engine_roar",
           "radio_squelch_in", "radio_squelch_out", "radio_static", "battle_bed",
           "mg_shot_times", "whistle_plan", "klaxon_plan", "bed_events", "engine_plan",
           "detect_onsets", "track_peak", "band_shares", "mid_scoop"]


# ----------------------------------------------------------------------------------------------
# Outils
# ----------------------------------------------------------------------------------------------
def _seed(seed) -> int:
    if isinstance(seed, (bool, np.bool_)) or float(seed) != int(seed):
        raise TypeError(f"seed doit être un entier (reçu {seed!r}) : appelle avec des mots-clés, "
                        "ex. engine_roar(seed=3, dur=1.5)")
    return int(seed)


def _rng(seed: int, tag: str) -> np.random.Generator:
    """Générateur déterministe propre à (graine, son)."""
    return np.random.default_rng([_seed(seed) % (2 ** 32), zlib.crc32(tag.encode())])


def _n(sec: float) -> int:
    return max(1, int(round(sec * SR)))


@functools.lru_cache(maxsize=512)
def _sos(kind: str, f1: float, f2: float, order: int):
    nyq = SR / 2
    if kind == "band":
        wn = [f1 / nyq, min(f2, 0.45 * SR) / nyq]
    else:
        wn = min(f1, 0.45 * SR) / nyq
    return signal.butter(order, wn, btype=kind, output="sos")


def _lp(x, fc, order=2):
    return signal.sosfilt(_sos("low", round(float(fc), 1), 0.0, order), x)


def _hp(x, fc, order=2):
    return signal.sosfilt(_sos("high", round(float(fc), 1), 0.0, order), x)


def _bp(x, lo, hi, order=2):
    return signal.sosfilt(_sos("band", round(float(lo), 1), round(float(hi), 1), order), x)


def _peak_filter(x, f0, q):
    b, a = signal.iirpeak(f0 / (SR / 2), q)
    return signal.lfilter(b, a, x)


def _noise(rng, n, lo, hi, order=2):
    """Bruit blanc filtré passe-bande, RMS 1, stationnaire dès le 1er échantillon."""
    warm = _n(0.03)
    y = _bp(rng.standard_normal(n + warm), lo, hi, order)[warm:]
    return y / (np.sqrt(np.mean(y ** 2)) + 1e-12)


def _slow(rng, n, fc):
    """Modulation lente aléatoire, centrée, écart-type 1 (bruit passe-bas à fc Hz)."""
    warm = _n(min(2.0 / fc, 0.5))
    y = _lp(rng.standard_normal(n + warm), fc, 2)[warm:]
    y -= y.mean()
    return y / (y.std() + 1e-12)


def _glide_noise(rng, f, bw):
    """Bruit à bande étroite (largeur ~bw Hz) dont le centre suit f[t] (Hz) : deux bruits
    passe-bas en quadrature portés par une phase intégrée. RMS 1."""
    n = len(f)
    warm = _n(0.03)
    a = _lp(rng.standard_normal(n + warm), bw / 2, 2)[warm:]
    b = _lp(rng.standard_normal(n + warm), bw / 2, 2)[warm:]
    ph = 2 * np.pi * np.cumsum(f) / SR
    y = a * np.cos(ph) - b * np.sin(ph)
    return y / (np.sqrt(np.mean(y ** 2)) + 1e-12)


def _modal(n, freqs, t60s, amps, phases=None):
    """Somme de modes amortis : a * exp(-6,91 t / t60) * sin(2 pi f t + phi)."""
    y = np.zeros(n)
    if phases is None:
        phases = np.zeros(len(freqs))
    for f, t60, a, ph in zip(freqs, t60s, amps, phases):
        m = min(n, _n(1.6 * t60))
        t = np.arange(m) / SR
        y[:m] += a * np.exp(-6.908 * t / t60) * np.sin(2 * np.pi * f * t + ph)
    return y


def _place(buf, x, t, gain=1.0):
    """Ajoute x dans buf à l'instant t (s), tronqué à la fin de buf."""
    i = int(round(t * SR))
    if i >= len(buf) or i < 0:
        return
    m = min(len(x), len(buf) - i)
    buf[i:i + m] += gain * x[:m]


def _reverb(x, rng, rt60=0.3, wet_db=-14.0, pre_ms=12.0, lo=200.0, hi=3500.0):
    """Queue diffuse : convolution avec un bruit à décroissance exponentielle (énergie 1)."""
    m = _n(rt60 * 1.15)
    t = np.arange(m) / SR
    ir = _bp(rng.standard_normal(m) * np.exp(-6.908 * t / rt60), lo, hi, 1)
    ir /= np.sqrt(np.sum(ir ** 2)) + 1e-12
    wet = signal.fftconvolve(x, ir)[:len(x)]
    d = _n(pre_ms * 1e-3)
    out = x.copy()
    out[d:] += 10 ** (wet_db / 20) * wet[:len(x) - d]
    return out


def _fades(x, fade_in_ms, fade_out_ms):
    n = len(x)
    a = min(_n(fade_in_ms * 1e-3), n // 2)
    b = min(_n(fade_out_ms * 1e-3), n // 2)
    x[:a] *= 0.5 - 0.5 * np.cos(np.pi * np.arange(a) / a)
    x[n - b:] *= 0.5 + 0.5 * np.cos(np.pi * (np.arange(b) + 1) / b)
    return x


def _finish(x, intensity=1.0, fade_in_ms=0.5, fade_out_ms=25.0, hp=90.0, lp=7500.0):
    """Mise en forme commune : coupe-bas (pas de continu), coupe-haut doux, saturation douce si
    intensity > 1, fondus, crête = 0,85 x min(intensity, 1). Renvoie du float32."""
    inten = float(np.clip(intensity, 0.05, 2.0))
    x = _hp(np.asarray(x, float), hp, 2)
    if lp:
        x = _lp(x, lp, 2)
    pk = np.max(np.abs(x)) + 1e-12
    if inten > 1.0:
        d = 1.0 + 2.5 * (inten - 1.0)
        x = np.tanh(d * x / pk) / np.tanh(d)
        x = _hp(x, hp, 1)
    x = _fades(x, fade_in_ms, fade_out_ms)
    x -= x.mean()
    x = _fades(x, fade_in_ms, fade_out_ms)
    x *= PEAK * min(inten, 1.0) / (np.max(np.abs(x)) + 1e-12)
    return x.astype(np.float32)


def _envelope(x, win_ms=1.0):
    w = max(1, _n(win_ms * 1e-3))
    return np.sqrt(np.convolve(np.asarray(x, float) ** 2, np.ones(w) / w, mode="same"))


def mid_scoop(x, depth_db=12.0, lo=MID[0], hi=MID[1]):
    """Creux large à phase nulle entre lo et hi (profondeur depth_db au fond, flancs en cosinus
    sur ~1/2 octave de part et d'autre, vers l'extérieur de [lo, hi])."""
    x = np.asarray(x, float)
    X = np.fft.rfft(x)
    f = np.fft.rfftfreq(len(x), 1 / SR)
    lf = np.log2(np.maximum(f, 1.0))
    a0, a1 = np.log2(lo / 1.35), np.log2(lo * 1.05)        # flanc bas : 222 -> 315 Hz
    b0, b1 = np.log2(hi * 0.95), np.log2(hi * 1.30)        # flanc haut : 2850 -> 3900 Hz
    w = np.zeros_like(f)
    w[(lf >= a1) & (lf <= b0)] = 1.0
    m = (lf > a0) & (lf < a1)
    w[m] = 0.5 - 0.5 * np.cos(np.pi * (lf[m] - a0) / (a1 - a0))
    m = (lf > b0) & (lf < b1)
    w[m] = 0.5 + 0.5 * np.cos(np.pi * (lf[m] - b0) / (b1 - b0))
    return np.fft.irfft(X * 10 ** (-depth_db * w / 20), n=len(x))


# ----------------------------------------------------------------------------------------------
# 1. Explosion lointaine
# ----------------------------------------------------------------------------------------------
def distant_explosion(seed: int = 0, intensity: float = 1.0, dur: float | None = None,
                      distance: float | None = None) -> np.ndarray:
    """Explosion lointaine : pas de claquement sec, montée de 8–30 ms, corps sourd dont la hauteur
    chute (écrêté -> harmoniques 150–500 Hz), roulement de bruit grave-médium à houle lente,
    2–4 échos assombris. `distance` 0 (proche, plus de médium) à 1 (très loin, très filtré)."""
    r = _rng(seed, "distant_explosion")
    dur = float(np.clip(r.uniform(0.62, 1.0) if dur is None else dur, 0.5, 1.0))
    dist = float(np.clip(r.uniform(0.3, 1.0) if distance is None else distance, 0.0, 1.0))
    n = _n(dur)
    t = np.arange(n) / SR
    rise = 0.004 + 0.012 * dist
    f0 = r.uniform(70.0, 96.0)
    f1 = f0 * r.uniform(1.9, 2.7)
    tb = r.uniform(0.10, 0.16)
    f = f0 + (f1 - f0) * np.exp(-t / r.uniform(0.035, 0.06))
    ph = 2 * np.pi * np.cumsum(f) / SR
    body = np.sin(ph) * np.exp(-t / tb)
    body = np.tanh(3.0 * body) + 0.45 * (body ** 2 - 0.5 * np.exp(-2 * t / tb))   # impairs + pairs
    tr = r.uniform(0.13, 0.19) * dur / 0.8
    swell = 1.0 + 0.55 * _slow(r, n, r.uniform(6.0, 11.0))
    rumble = _noise(r, n, 110.0, 650.0) * np.exp(-t / tr) * np.clip(swell, 0.15, None)
    boom = _noise(r, n, 160.0, 420.0, 2) * np.exp(-t / (1.3 * tr)) * (1 - np.exp(-t / 0.04))
    crack = _noise(r, n, 300.0, 1800.0) * np.exp(-t / 0.014)
    core = 0.8 * body + 0.8 * rumble + 0.75 * boom + (0.75 - 0.55 * dist) * crack
    core *= 1 - np.exp(-t / rise)
    y = core.copy()
    k = int(r.integers(2, 5))                                  # échos = le « roulement »
    delays = np.sort(r.uniform(0.07, 0.34, k)) * dur / 0.8
    for j, d in enumerate(delays):
        e = _lp(core, 900.0 - 150.0 * j, 1)
        _place(y, e, float(d), r.uniform(0.3, 0.55) * 0.72 ** j)
    y = _lp(y, 3400.0 - 2300.0 * dist, 2)
    return _finish(y, intensity, fade_in_ms=1.0, fade_out_ms=90.0, hp=115.0, lp=6500.0)


# ----------------------------------------------------------------------------------------------
# 2. Rafale de mitrailleuse
# ----------------------------------------------------------------------------------------------
def _mg_plan(seed, shots=None, rate=None, distance=None):
    r = _rng(seed, "mg_burst")
    u = r.random(6)
    shots = int(np.clip(3 + int(u[0] * 6) if shots is None else shots, 3, 8))
    rate = float(np.clip(8.0 + 6.0 * u[1] if rate is None else rate, 8.0, 14.0))
    if distance is None:
        distance = 0.25 * u[3] if u[2] < 0.5 else 0.7 + 0.3 * u[3]
    distance = float(np.clip(distance, 0.0, 1.0))
    jit = r.uniform(-0.025, 0.025, shots)                      # régularité d'une arme automatique
    times = T0 + np.arange(shots) / rate + jit / rate
    times[0] = T0
    tail = 0.26 + 0.16 * distance
    return r, shots, rate, distance, times, tail


def mg_shot_times(seed: int = 0, shots: int | None = None, rate: float | None = None,
                  distance: float | None = None) -> dict:
    """Plan de la rafale mg_burst(seed, …) : instants des coups (s), cadence, distance, durée."""
    _, shots, rate, dist, times, tail = _mg_plan(seed, shots, rate, distance)
    return {"times": [round(float(x), 5) for x in times], "shots": shots, "rate": round(rate, 3),
            "distance": round(dist, 3), "dur_s": round(float(times[-1] + tail), 4)}


def _gunshot(r, c, n):
    t = np.arange(n) / SR
    crack = _noise(r, n, c["c_lo"], c["c_hi"]) * np.exp(-t / c["c_tau"])
    blast = _noise(r, n, 150.0, 950.0) * np.exp(-t / c["b_tau"]) * (1 - np.exp(-t / 0.0006))
    f = c["f_body"] * (1 + 1.3 * np.exp(-t / 0.010))
    thump = np.tanh(2.4 * np.sin(2 * np.pi * np.cumsum(f) / SR)) * np.exp(-t / (1.2 * c["b_tau"]))
    y = crack + 0.75 * blast + 0.65 * thump
    m = _n(0.05)                                               # mécanisme : culasse 16–26 ms après
    fm = c["f_mech"] * np.array([1.0, 1.52, 2.31, 3.07]) * (1 + 0.02 * r.uniform(-1, 1, 4))
    tick = _modal(m, fm, [0.03, 0.022, 0.016, 0.012], [1.0, 0.7, 0.5, 0.3])
    _place(y, tick, c["t_mech"], 0.16)
    return y


def mg_burst(seed: int = 0, intensity: float = 1.0, shots: int | None = None,
             rate: float | None = None, distance: float | None = None) -> np.ndarray:
    """Rafale de mitrailleuse : `shots` coups (3–8) à `rate` coups/s (8–14), gigue ±2,5 %.
    `distance` 0 = proche (claquement sec large bande, mécanisme audible), 1 = lointaine
    (aigus absorbés, attaque adoucie, écho de terrain, queue plus longue). Par défaut la graine
    choisit proche (distance <= 0,25) ou lointaine (>= 0,7). Plan : mg_shot_times(seed, …)."""
    r, shots, rate, dist, times, tail = _mg_plan(seed, shots, rate, distance)
    n = _n(times[-1] + tail)
    y = np.zeros(n)
    c = {"c_lo": r.uniform(450.0, 800.0), "c_hi": r.uniform(4800.0, 6800.0),
         "c_tau": r.uniform(0.0035, 0.0065), "b_tau": r.uniform(0.016, 0.028),
         "f_body": r.uniform(105.0, 175.0), "f_mech": r.uniform(1700.0, 2900.0),
         "t_mech": r.uniform(0.016, 0.026)}
    ns = _n(0.13)
    for k, tk in enumerate(times):
        g = 10 ** (r.uniform(-1.3, 1.0) / 20) * (1.12 if k == 0 else 1.0)
        _place(y, _gunshot(r, c, ns), float(tk), g)
    if dist > 0.4:                                             # lointain
        far = (dist - 0.4) / 0.6
        w = signal.windows.hann(max(3, _n(0.0004 + 0.0006 * far)))
        y = np.convolve(y, w / w.sum(), mode="same")           # attaque adoucie (0,4–1 ms)
        y = _hp(y, 170.0, 1)                                   # le grave ne porte pas le claquement
        y = _lp(y, 3600.0 - 1400.0 * far, 1)                   # absorption de l'air
        y = _lp(y, 6500.0 - 1500.0 * far, 2)
        echo = _lp(y, 1500.0, 1)
        d = r.uniform(0.022, 0.036)                            # écho de terrain, nettement sous
        y2 = y.copy()                                          # les coups (-13 dB)
        _place(y2, echo, d, 0.22)
        y = _reverb(y2, r, rt60=0.30 + 0.15 * far, wet_db=-16.0 + 2.0 * far, pre_ms=18.0,
                    lo=180.0, hi=2600.0)
    else:
        y = _reverb(y, r, rt60=r.uniform(0.2, 0.3), wet_db=-17.0, pre_ms=9.0, lo=250.0, hi=4500.0)
    return _finish(y, intensity, fade_in_ms=0.3, fade_out_ms=60.0, hp=110.0, lp=7200.0)


def mg_burst_near(seed: int = 0, intensity: float = 1.0, shots: int | None = None,
                  rate: float | None = None) -> np.ndarray:
    """Rafale PROCHE (distance tirée de la graine dans 0–0,25)."""
    d = 0.25 * _rng(seed, "mg_near").random()
    return mg_burst(seed, intensity, shots=shots, rate=rate, distance=d)


def mg_burst_far(seed: int = 0, intensity: float = 1.0, shots: int | None = None,
                 rate: float | None = None) -> np.ndarray:
    """Rafale LOINTAINE (distance tirée de la graine dans 0,7–1)."""
    d = 0.7 + 0.3 * _rng(seed, "mg_far").random()
    return mg_burst(seed, intensity, shots=shots, rate=rate, distance=d)


# ----------------------------------------------------------------------------------------------
# 3. Ricochet
# ----------------------------------------------------------------------------------------------
_PLATE = np.array([1.0, 1.63, 2.18, 2.71, 3.42, 4.05, 4.92])


def ricochet(seed: int = 0, intensity: float = 1.0, dur: float | None = None) -> np.ndarray:
    """Impact sur blindage (choc de tôle + claquement) puis sifflement qui file : hauteur qui
    DESCEND d'un facteur 2–3 en ~0,2 s, 3 harmoniques + bruit étroit, battement de balle qui
    tournoie, décroissance rapide. Sifflement 8–10 dB sous l'impact, rien de tenu. < 400 ms."""
    r = _rng(seed, "ricochet")
    dur = float(np.clip(r.uniform(0.27, 0.38) if dur is None else dur, 0.18, 0.39))
    n = _n(dur)
    t = np.arange(n) / SR
    y = np.zeros(n)
    # impact
    f0 = r.uniform(620.0, 1100.0)
    fr = f0 * _PLATE * (1 + 0.03 * r.uniform(-1, 1, len(_PLATE)))
    t60 = r.uniform(0.045, 0.085) * (f0 / fr) ** 0.6
    amp = (f0 / fr) ** 0.4 * r.uniform(0.6, 1.0, len(fr))
    ni = _n(0.12)
    ti = np.arange(ni) / SR
    clank = _modal(ni, fr, t60, amp, r.uniform(0, 2 * np.pi, len(fr)))
    tick = _noise(r, ni, 900.0, 6500.0) * np.exp(-ti / 0.0025)
    fth = r.uniform(170.0, 330.0)
    thud = np.sin(2 * np.pi * fth * ti * (1 + 0.5 * np.exp(-ti / 0.006)) + r.uniform(0, 2 * np.pi)) \
        * np.exp(-ti / r.uniform(0.011, 0.02)) * (1 - np.exp(-ti / 0.0004))
    imp = 0.55 * clank / (np.max(np.abs(clank)) + 1e-9) + 0.9 * tick / np.max(np.abs(tick)) + 0.5 * thud
    _place(y, imp, T0, 1.0)
    # sifflement
    td = T0 + r.uniform(0.006, 0.014)
    fa = r.uniform(2500.0, 3600.0)
    fb = fa * r.uniform(0.33, 0.5)
    tw = np.clip(t - td, 0.0, None)
    u = np.clip(tw / (dur - td), 0.0, 1.0)
    f = fa * (fb / fa) ** (u ** r.uniform(0.6, 0.95))
    ph = 2 * np.pi * np.cumsum(f) / SR
    w2 = np.clip((6200.0 - 2 * f) / 2500.0, 0.0, 1.0)         # les harmoniques n'entrent que sous ~6 kHz
    w3 = np.clip((6200.0 - 3 * f) / 2500.0, 0.0, 1.0)
    tone = np.sin(ph) + 0.3 * w2 * np.sin(2 * ph + 1.0) + 0.14 * w3 * np.sin(3 * ph)
    fm = r.uniform(55.0, 120.0) * (1 - 0.45 * u)               # la balle tournoie de moins en moins vite
    flut = 1.0 + r.uniform(0.35, 0.6) * np.sin(2 * np.pi * np.cumsum(fm) / SR)
    whine = (tone + 0.55 * _glide_noise(r, f, r.uniform(250.0, 450.0))) * flut
    env = (1 - np.exp(-tw / 0.004)) * np.exp(-tw / r.uniform(0.07, 0.11)) * (t >= td)
    whine = whine * env
    g = 10 ** (r.uniform(-10.5, -7.5) / 20)                    # crête RMS 3 ms : 7,5–10,5 dB sous l'impact
    y += g * whine * _envelope(y, 3.0).max() / (_envelope(whine, 3.0).max() + 1e-12)
    return _finish(y, intensity, fade_in_ms=0.3, fade_out_ms=35.0, hp=150.0, lp=6500.0)


# ----------------------------------------------------------------------------------------------
# 4. Obus qui arrive
# ----------------------------------------------------------------------------------------------
def _whistle_plan(seed: int = 0, dur: float | None = None) -> dict:
    """Plan de incoming_whistle(seed, dur) : durée, instant de l'impact, hauteurs du sifflement."""
    r = _rng(seed, "incoming_whistle")
    dur = float(np.clip(r.uniform(0.86, 1.0) if dur is None else dur, 0.6, 1.0))
    tail = float(np.clip(r.uniform(0.33, 0.40), 0.0, 0.45 * dur))
    fa = r.uniform(2100.0, 2900.0)
    fb = r.uniform(850.0, 1250.0)
    return {"dur_s": round(dur, 4), "t_impact": round(dur - tail, 4), "f_start": round(fa, 1),
            "f_end": round(fb, 1), "_r": r}


def incoming_whistle(seed: int = 0, intensity: float = 1.0, dur: float | None = None) -> np.ndarray:
    """Sifflement d'obus qui DESCEND (2,1–2,9 kHz -> 0,85–1,25 kHz) en enflant, coupé net par un
    impact sourd (corps grave écrêté + bruit 120–900 Hz, queue ~0,35 s). Le sifflement est un
    bruit à bande étroite + un partiel, pas un sinus pur ; il culmine ~7 dB sous l'impact.
    Plan (instant de l'impact) : whistle_plan(seed, dur)."""
    p = _whistle_plan(seed, dur)
    r = p.pop("_r")
    dur, ti, fa, fb = p["dur_s"], p["t_impact"], p["f_start"], p["f_end"]
    n = _n(dur)
    t = np.arange(n) / SR
    u = np.clip(t / ti, 0.0, 1.0)
    f = fa * (fb / fa) ** (u ** r.uniform(1.2, 1.8))           # la chute s'accélère
    f = f * (1 + 0.008 * np.sin(2 * np.pi * r.uniform(6.0, 10.0) * t))
    ph = 2 * np.pi * np.cumsum(f) / SR
    tone = 0.55 * np.sin(ph) + 0.16 * np.sin(2 * ph) + 0.8 * _glide_noise(r, f, r.uniform(140.0, 260.0))
    tone += 0.25 * _glide_noise(r, 1.9 * f, 500.0) * (1.9 * f < 6000)
    env = (0.08 + 0.92 * u ** r.uniform(1.4, 2.2)) * (t < ti - 0.004)
    env = np.convolve(env, np.ones(_n(0.004)) / _n(0.004), mode="same")
    env *= 1.0 + 0.12 * _slow(r, n, 14.0)
    wh = tone * env
    # impact sourd
    m = n - int(ti * SR)
    tt = np.arange(m) / SR
    f0 = r.uniform(74.0, 100.0)
    fi = f0 + f0 * r.uniform(1.4, 2.0) * np.exp(-tt / 0.03)
    body = np.sin(2 * np.pi * np.cumsum(fi) / SR) * np.exp(-tt / r.uniform(0.09, 0.14))
    body = np.tanh(3.2 * body) + 0.4 * body ** 2
    rum = _noise(r, m, 120.0, 900.0) * np.exp(-tt / r.uniform(0.09, 0.14)) * (1 + 0.4 * _slow(r, m, 9.0))
    crk = _noise(r, m, 280.0, 2400.0) * np.exp(-tt / 0.011)
    imp = (1.0 * body + 1.1 * rum + 0.6 * crk) * (1 - np.exp(-tt / 0.0015))
    imp = _lp(imp, 2600.0, 2)
    g = 10 ** (r.uniform(-8.0, -6.0) / 20)                     # crête RMS 5 ms : 6–8 dB sous l'impact
    y = g * wh * _envelope(imp, 5.0).max() / (_envelope(wh, 5.0).max() + 1e-12)
    _place(y, imp, ti, 1.0)
    return _finish(y, intensity, fade_in_ms=25.0, fade_out_ms=70.0, hp=118.0, lp=6500.0)


# ----------------------------------------------------------------------------------------------
# 5. Alarme de bord (klaxon)
# ----------------------------------------------------------------------------------------------
def _klaxon_plan(seed: int = 0, pulses: int | None = None) -> dict:
    """Plan de alarm_klaxon(seed, pulses) : nombre de pulsations, débuts/fins (s), fondamentaux."""
    r = _rng(seed, "alarm_klaxon")
    pulses = int(np.clip(int(r.integers(2, 4)) if pulses is None else pulses, 2, 3))
    if pulses == 3:
        on, gap = r.uniform(0.19, 0.235), r.uniform(0.075, 0.105)
    else:
        on, gap = r.uniform(0.29, 0.37), r.uniform(0.10, 0.14)
    f0 = r.uniform(270.0, 400.0)
    ratio = float(r.choice([1.189, 1.26, 1.335, 1.498]))     # 2e voix : tierce, quarte ou quinte
    starts = [round(0.004 + k * (on + gap), 4) for k in range(pulses)]
    return {"pulses": pulses, "on_s": round(on, 4), "gap_s": round(gap, 4), "starts": starts,
            "f0": round(f0, 1), "f0_b": round(f0 * ratio, 1),
            "dur_s": round(starts[-1] + on + 0.045, 4), "_r": r}


def _saw(ph, f_max, limit=6800.0):
    """Dent de scie à bande limitée (additive) : harmoniques k tant que k x f_max < limit."""
    y = np.zeros_like(ph)
    k = 1
    while k * f_max < limit:
        y += np.sin(k * ph) / k
        k += 1
    return y


def alarm_klaxon(seed: int = 0, intensity: float = 1.0, pulses: int | None = None) -> np.ndarray:
    """Alarme de bord : 2 ou 3 pulsations d'un klaxon à deux voix (dents de scie désaccordées, à la
    tierce/quarte/quinte), petite montée de hauteur à chaque attaque, battement rauque, pavillon
    (résonances ~1 et ~2,5 kHz), saturation douce. Spectre riche (> 15 partiels), <= 1,0 s."""
    p = _klaxon_plan(seed, pulses)
    r = p.pop("_r")
    n = _n(p["dur_s"])
    t = np.arange(n) / SR
    env = np.zeros(n)
    bend = np.ones(n)
    on = p["on_s"]
    for s in p["starts"]:
        tl = t - s
        m = (tl >= 0) & (tl < on + 0.04)
        e = (1 - np.exp(-tl[m] / 0.006)) * np.where(tl[m] < on, 1.0, np.exp(-(tl[m] - on) / 0.010))
        env[m] = np.maximum(env[m], e)
        bend[m] = 1.0 - 0.07 * np.exp(-tl[m] / 0.03)           # la membrane se lance
    fa = p["f0"] * bend * (1 + 0.004 * _slow(r, n, 8.0))
    fb = p["f0_b"] * bend * (1 + 0.004 * _slow(r, n, 8.0))
    va = _saw(2 * np.pi * np.cumsum(fa) / SR, p["f0"] * 1.01)
    vb = _saw(2 * np.pi * np.cumsum(fb) / SR + 1.3, p["f0_b"] * 1.01)
    rasp = 1.0 + r.uniform(0.18, 0.3) * np.sin(2 * np.pi * r.uniform(27.0, 41.0) * t)
    x = (va + 0.8 * vb) * rasp
    h1, h2 = r.uniform(850.0, 1150.0), r.uniform(2200.0, 2900.0)
    x = 0.45 * x + 1.2 * _peak_filter(x, h1, 2.5) + 0.9 * _peak_filter(x, h2, 3.5)
    x = np.tanh(1.6 * x / (np.std(x) * 2.2 + 1e-9))
    x = _lp(x, 5200.0, 2) * env
    return _finish(x, intensity, fade_in_ms=2.0, fade_out_ms=25.0, hp=180.0, lp=6500.0)


# ----------------------------------------------------------------------------------------------
# 6. Moteur diesel qui monte en régime
# ----------------------------------------------------------------------------------------------
def _engine_plan(seed: int = 0, dur: float | None = None, rev: float | None = None,
                f_start: float | None = None) -> dict:
    """Plan de engine_roar : fréquence d'allumage (Hz) au début et à la fin, durée."""
    r = _rng(seed, "engine_roar")
    dur = float(np.clip(r.uniform(1.0, 1.4) if dur is None else dur, 0.3, 10.0))
    f_start = float(np.clip(r.uniform(58.0, 74.0) if f_start is None else f_start, 40.0, 160.0))
    rev = float(np.clip(r.uniform(1.55, 2.05) if rev is None else rev, 0.5, 3.0))
    return {"dur_s": round(dur, 4), "f_start": round(f_start, 2), "f_end": round(f_start * rev, 2),
            "rev": round(rev, 3), "_r": r}


def engine_roar(seed: int = 0, intensity: float = 1.0, dur: float | None = None,
                rev: float | None = None, f_start: float | None = None,
                swell: float = 1.0) -> np.ndarray:
    """Diesel V12 qui monte en régime : train d'impulsions d'allumage (12 cylindres inégaux, donc
    sous-harmoniques rauques) dont la cadence passe de `f_start` (58–74 Hz) à f_start x `rev`
    (x1,55–2,05) avec un à-coup, résonances d'échappement FIXES (les harmoniques les traversent :
    le timbre bouge), claquement diesel 0,8–3,5 kHz à chaque allumage, souffle modulé, niveau qui
    enfle (`swell` 0 = niveau constant). `dur` 0,3–10 s (défaut 1,0–1,4 s)."""
    p = _engine_plan(seed, dur, rev, f_start)
    r = p.pop("_r")
    n = _n(p["dur_s"])
    t = np.arange(n) / SR
    u = t / p["dur_s"]
    k = r.uniform(0.25, 0.45)                                  # position de l'à-coup d'accélérateur
    s = 1 / (1 + np.exp(-(u - k) / r.uniform(0.09, 0.14)))
    s = (s - s[0]) / (s[-1] - s[0] + 1e-12)
    f = p["f_start"] + (p["f_end"] - p["f_start"]) * s
    f = f * (1 + 0.018 * _slow(r, n, 2.5) + 0.006 * _slow(r, n, 11.0))
    phase = np.cumsum(f) / SR + r.random()
    idx = np.nonzero(np.diff(np.floor(phase)) > 0)[0] + 1      # un allumage par tour de phase
    cyl = r.uniform(0.55, 1.3, 12)
    amp = cyl[np.arange(len(idx)) % 12] * (1 + 0.09 * r.standard_normal(len(idx)))
    imp = np.zeros(n)
    imp[idx] = amp
    # échappement : résonances fixes excitées par les impulsions
    res = [(r.uniform(115, 150), 4.0, 1.0), (r.uniform(190, 260), 5.0, 1.0),
           (r.uniform(330, 470), 5.0, 0.8), (r.uniform(620, 900), 4.0, 0.45),
           (r.uniform(1200, 1700), 3.0, 0.2)]
    exh = np.zeros(n)
    for fc, q, g in res:
        exh += g * _peak_filter(imp, fc, q)
    exh = np.tanh(exh / (np.std(exh) * 2.5 + 1e-9)) * 2.5
    # ordres du moteur (multiples et demi-multiples de l'allumage) : la hauteur monte avec le régime
    orders = np.array([0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0])
    oa = np.array([0.45, 0.8, 0.5, 1.0, 0.4, 0.75, 0.45, 0.3]) * r.uniform(0.7, 1.3, len(orders))
    tonal = np.zeros(n)
    for o, a in zip(orders, oa):
        tonal += a * np.sin(2 * np.pi * o * phase + r.uniform(0, 2 * np.pi))
    tonal = np.tanh(1.2 * tonal / (np.std(tonal) + 1e-9))
    # claquement diesel + souffle, rythmés par l'allumage
    w = _n(0.02)
    fire_env = np.convolve(imp, np.exp(-np.arange(w) / (0.0035 * SR)))[:n]
    knock = _noise(r, n, 800.0, 3500.0) * fire_env
    roar_env = _lp(fire_env, 60.0, 1)
    roar = _noise(r, n, 180.0, 1600.0) * (0.35 + roar_env / (roar_env.max() + 1e-9))
    load = 0.6 + 0.4 * s                                       # plus de charge -> plus de bruit
    y = 0.8 * exh / (np.std(exh) + 1e-9) + 1.0 * tonal / (np.std(tonal) + 1e-9) \
        + 0.32 * load * knock / (np.std(knock) + 1e-9) + 0.3 * load * roar / (np.std(roar) + 1e-9)
    lurch = 1.0 + 0.16 * _slow(r, n, 3.5)
    y *= (1 - swell + swell * (0.42 + 0.58 * u ** 0.8)) * np.clip(lurch, 0.4, None)
    fo = min(120.0, 1000.0 * p["dur_s"] / 4)
    return _finish(y, intensity, fade_in_ms=min(60.0, fo), fade_out_ms=fo, hp=100.0, lp=6000.0)


# ----------------------------------------------------------------------------------------------
# 7. Radio : squelch et grésillement
# ----------------------------------------------------------------------------------------------
def _radio_band(x, r=None):
    y = _bp(x, 380.0, 3400.0, 2)
    return y + 0.6 * _peak_filter(y, 1900.0, 1.5)


def _click(r, ms=1.2):
    m = _n(0.012)
    c = np.zeros(m)
    w = _n(ms * 1e-3)
    c[:w] = r.choice([-1.0, 1.0]) * signal.windows.hann(w + 2)[1:-1]
    c = _radio_band(c)
    return c / (np.max(np.abs(c)) + 1e-12)


def radio_squelch_in(seed: int = 0, intensity: float = 1.0, dur: float | None = None) -> np.ndarray:
    """Ouverture de radio : clic net (alternat) puis bouffée de souffle 400–3400 Hz qui
    S'ÉTEINT (plateau 20–45 ms puis décroissance). 60–200 ms (défaut 95–160 ms)."""
    r = _rng(seed, "radio_squelch_in")
    dur = float(np.clip(r.uniform(0.095, 0.16) if dur is None else dur, 0.06, 0.2))
    n = _n(dur)
    t = np.arange(n) / SR
    y = np.zeros(n)
    _place(y, _click(r, r.uniform(0.8, 1.6)), T0, 1.0)
    t1 = T0 + r.uniform(0.004, 0.009)
    hold = r.uniform(0.02, 0.045) * dur / 0.13
    tau = r.uniform(0.016, 0.028) * dur / 0.13
    tl = t - t1
    env = np.where(tl < 0, 0.0, (1 - np.exp(-np.clip(tl, 0, None) / 0.002)) *
                   np.where(tl < hold, 1.0, np.exp(-(tl - hold) / tau)))
    hiss = _radio_band(r.standard_normal(n + 400))[400:]
    hiss /= np.std(hiss) + 1e-12
    y += r.uniform(0.22, 0.3) * hiss * env * (1 + 0.25 * _slow(r, n, 60.0))
    return _finish(y, intensity, fade_in_ms=0.3, fade_out_ms=12.0, hp=300.0, lp=4200.0)


def radio_squelch_out(seed: int = 0, intensity: float = 1.0, dur: float | None = None) -> np.ndarray:
    """Fermeture de radio : petit clic de relâchement, queue de squelch (souffle plein pendant
    45–110 ms qui ENFLE légèrement) coupée NET, et clic de coupure à la fin. 60–200 ms."""
    r = _rng(seed, "radio_squelch_out")
    dur = float(np.clip(r.uniform(0.11, 0.19) if dur is None else dur, 0.06, 0.2))
    n = _n(dur)
    t = np.arange(n) / SR
    y = np.zeros(n)
    _place(y, _click(r, r.uniform(0.8, 1.4)), T0, r.uniform(0.45, 0.65))
    t_cut = dur - 0.014                                        # le clic final (12 ms) finit le son
    tl = t - (T0 + 0.004)
    env = np.where((tl >= 0) & (t < t_cut), (1 - np.exp(-np.clip(tl, 0, None) / 0.003)) *
                   (0.7 + 0.3 * np.clip(tl / max(t_cut - T0 - 0.004, 1e-3), 0, 1)), 0.0)
    env = np.convolve(env, np.ones(_n(0.001)) / _n(0.001), mode="same")
    hiss = _radio_band(r.standard_normal(n + 400))[400:]
    hiss /= np.std(hiss) + 1e-12
    y += r.uniform(0.26, 0.34) * hiss * env * (1 + 0.3 * _slow(r, n, 45.0))
    _place(y, _click(r, r.uniform(1.0, 1.8)), t_cut, 1.0)
    return _finish(y, intensity, fade_in_ms=0.3, fade_out_ms=6.0, hp=300.0, lp=4200.0)


def radio_static(seed: int = 0, intensity: float = 1.0, dur: float | None = None,
                 rate: float | None = None, hiss_db: float = -32.0) -> np.ndarray:
    """Grésillement irrégulier : craquements (impulsions de 1–3 échantillons, amplitudes à queue
    lourde) tirés d'un processus de Poisson dont le taux fluctue (paquets + accalmies), petites
    « fritures » de 4–12 craquements serrés, sur un souffle 400–3400 Hz très bas (`hiss_db` sous la
    crête des craquements) dont le niveau ondule. `rate` = craquements/s en moyenne (défaut
    18–40). À mixer bas sous la voix."""
    r = _rng(seed, "radio_static")
    dur = float(np.clip(2.0 if dur is None else dur, 0.2, 12.0))
    rate = float(np.clip(r.uniform(18.0, 40.0) if rate is None else rate, 2.0, 150.0))
    n = _n(dur)
    lam = np.exp(1.1 * _slow(r, n, 2.2) + 0.5 * _slow(r, n, 9.0))
    lam *= rate / SR / lam.mean()
    hits = np.nonzero(r.random(n) < lam)[0]
    imp = np.zeros(n)
    for i in hits:
        a = r.lognormal(0.0, 0.75) * r.choice([-1.0, 1.0])
        w = int(r.integers(1, 4))
        imp[i:i + w] += a
        if r.random() < 0.12:                                  # friture : paquet serré
            m = int(r.integers(4, 13))
            off = np.cumsum(r.exponential(0.0016 * SR, m)).astype(int)
            for o in off:
                if i + o < n:
                    imp[i + o] += 0.6 * r.lognormal(0.0, 0.6) * r.choice([-1.0, 1.0])
    crack = _bp(np.concatenate([np.zeros(200), imp]), 350.0, 4500.0, 2)[200:]
    ref = np.percentile(np.abs(crack[np.abs(crack) > 1e-4 * np.abs(crack).max()]), 99.5)
    crack = np.tanh(crack / (ref + 1e-12))                     # les plus gros craquements plafonnent
    hiss = _radio_band(r.standard_normal(n + 400))[400:]
    hiss /= np.std(hiss) + 1e-12
    wave = np.exp(0.45 * _slow(r, n, 3.0))
    y = crack + 10 ** (hiss_db / 20) * hiss * wave
    fo = min(40.0, 1000.0 * dur / 5)
    return _finish(y, intensity, fade_in_ms=min(15.0, fo), fade_out_ms=fo, hp=300.0, lp=5200.0)


# ----------------------------------------------------------------------------------------------
# 8. Fond de bataille
# ----------------------------------------------------------------------------------------------
def _bed_events(seed: int = 0, dur: float | None = None, density: float = 0.5) -> dict:
    """Plan de battle_bed(seed, dur, density) : liste d'événements {type, t, gain_db, seed} triés."""
    r = _rng(seed, "battle_bed")
    # Correction du portage : 10 s au plus (12 dans l'original, mais le moteur du fond est borné à 10 s
    # et battle_bed plantait entre 10 et 12 s). Identique à l'original jusqu'à 10 s.
    dur = float(np.clip(3.0 if dur is None else dur, 1.0, 10.0))
    den = float(np.clip(density, 0.0, 1.0))
    ev = []
    n_exp = max(1, int(round(dur * (0.25 + 0.75 * den))))
    n_mg = int(round(dur * (0.15 + 0.85 * den)))
    for kind, cnt, lead, g_lo in (("distant_explosion", n_exp, 0.75, -6.0), ("mg_burst", n_mg, 0.6, -8.0)):
        if cnt == 0:
            continue
        # un événement par tranche de durée, position tirée dans la tranche (pas d'amas, pas de trou)
        edges = np.linspace(0.03, max(0.05, dur - lead), cnt + 1)
        for k in range(cnt):
            ev.append({"type": kind, "t": round(float(r.uniform(edges[k], edges[k + 1])), 4),
                       "gain_db": round(float(r.uniform(g_lo, 0.0)), 2),
                       "seed": int(r.integers(0, 2 ** 31 - 1))})
    ev.sort(key=lambda e: e["t"])
    return {"dur_s": round(dur, 4), "density": den, "events": ev,
            "engine_seed": int(r.integers(0, 2 ** 31 - 1)), "_r": r}


def battle_bed(seed: int = 0, intensity: float = 1.0, dur: float | None = None,
               density: float = 0.5, scoop_db: float = 14.0, engine_db: float = -25.0) -> np.ndarray:
    """Fond de bataille prêt à passer SOUS une voix : explosions lointaines + rafales à mi-distance
    (événements nets, un par tranche de temps) sur un moteur diesel qui ondule, puis creux de
    `scoop_db` dB à phase nulle entre 300 Hz et 3 kHz : l'énergie vit dans 120–300 Hz (corps) et
    3–7 kHz (claquements). `density` 0 (calme : ~0,25 explosion/s) à 1 (dense : 1 explosion/s et
    1 rafale/s). `dur` 1–10 s (défaut 3). `scoop_db=0` rend le fond plein spectre. Plan :
    bed_events(seed, dur, density). Le niveau de crête est 0,85 : c'est au mixeur de le baisser."""
    p = _bed_events(seed, dur, density)
    r = p.pop("_r")
    n = _n(p["dur_s"])
    y = np.zeros(n)
    for e in p["events"]:
        if e["type"] == "distant_explosion":
            x = distant_explosion(seed=e["seed"]).astype(float)
        else:
            x = mg_burst(seed=e["seed"], distance=0.15 + 0.4 * (e["seed"] % 100) / 99.0).astype(float)
        _place(y, x, e["t"], 10 ** (e["gain_db"] / 20) / PEAK)
    eng = engine_roar(seed=p["engine_seed"], dur=p["dur_s"], rev=r.uniform(1.08, 1.3),
                      f_start=r.uniform(70.0, 95.0), swell=0.0).astype(float)
    eng = _lp(eng, 2200.0, 2)                                  # l'aigu est réservé aux claquements
    eng *= 1.0 + 0.3 * _slow(r, n, 1.2)                        # le moteur respire
    eng /= np.sqrt(np.mean(eng ** 2)) + 1e-12
    y += 10 ** (engine_db / 20) * eng
    y = _hp(y, 120.0, 2)                                       # rien d'utile sous la bande du chat
    if scoop_db > 0:
        y = mid_scoop(y, scoop_db)
    fo = min(250.0, 1000.0 * p["dur_s"] / 6)
    return _finish(y, intensity, fade_in_ms=min(80.0, fo), fade_out_ms=fo, hp=110.0, lp=7000.0)

def _public(plan: dict) -> dict:
    plan.pop("_r", None)
    return plan


def whistle_plan(seed: int = 0, dur: float | None = None) -> dict:
    """Plan de incoming_whistle(seed, dur) : dur_s, t_impact (s), f_start / f_end du sifflement (Hz)."""
    return _public(_whistle_plan(seed, dur))


def klaxon_plan(seed: int = 0, pulses: int | None = None) -> dict:
    """Plan de alarm_klaxon(seed, pulses) : pulses, starts (s), on_s, gap_s, f0, f0_b (Hz), dur_s."""
    return _public(_klaxon_plan(seed, pulses))


def engine_plan(seed: int = 0, dur: float | None = None, rev: float | None = None,
                f_start: float | None = None) -> dict:
    """Plan de engine_roar : dur_s, fréquence d'allumage f_start -> f_end (Hz), rev."""
    return _public(_engine_plan(seed, dur, rev, f_start))


def bed_events(seed: int = 0, dur: float | None = None, density: float = 0.5) -> dict:
    """Plan de battle_bed(seed, dur, density) : événements {type, t, gain_db, seed} triés par t."""
    return _public(_bed_events(seed, dur, density))


# ----------------------------------------------------------------------------------------------
# Registre
# ----------------------------------------------------------------------------------------------
SOUNDS = {
    "distant_explosion": distant_explosion,
    "mg_burst": mg_burst,
    "mg_burst_near": mg_burst_near,
    "mg_burst_far": mg_burst_far,
    "ricochet": ricochet,
    "incoming_whistle": incoming_whistle,
    "alarm_klaxon": alarm_klaxon,
    "engine_roar": engine_roar,
    "radio_squelch_in": radio_squelch_in,
    "radio_squelch_out": radio_squelch_out,
    "radio_static": radio_static,
    "battle_bed": battle_bed,
}

INFO = {
    "distant_explosion": {
        "role": "avant", "roles": ("avant", "sous", "apres"), "dur_s": (0.5, 1.0), "kind": "evenement",
        "desc": "Explosion lointaine : sourde, filtrée, montée douce, roulement d'échos."},
    "mg_burst": {
        "role": "avant", "roles": ("avant", "apres"), "dur_s": (0.4, 1.35), "kind": "evenement",
        "desc": "Rafale de mitrailleuse, 3–8 coups à 8–14 coups/s ; la graine choisit proche ou lointaine."},
    "mg_burst_near": {
        "role": "avant", "roles": ("avant", "apres"), "dur_s": (0.4, 1.2), "kind": "evenement",
        "desc": "Rafale proche : claquements secs large bande, mécanisme audible."},
    "mg_burst_far": {
        "role": "sous", "roles": ("avant", "sous", "apres"), "dur_s": (0.55, 1.35), "kind": "evenement",
        "desc": "Rafale lointaine : aigus absorbés, attaque adoucie, écho de terrain."},
    "ricochet": {
        "role": "avant", "roles": ("avant", "apres"), "dur_s": (0.18, 0.39), "kind": "evenement",
        "desc": "Impact sur blindage puis sifflement descendant qui file ; court, pas strident."},
    "incoming_whistle": {
        "role": "avant", "roles": ("avant",), "dur_s": (0.6, 1.0), "kind": "evenement",
        "desc": "Sifflement d'obus qui descend en enflant, puis impact sourd."},
    "alarm_klaxon": {
        "role": "avant", "roles": ("avant", "apres"), "dur_s": (0.6, 1.0), "kind": "evenement",
        "desc": "Alarme de bord : 2–3 pulsations d'un klaxon à deux voix, timbre riche."},
    "engine_roar": {
        "role": "sous", "roles": ("avant", "sous", "apres"), "dur_s": (0.3, 10.0), "kind": "texture",
        "desc": "Diesel V12 qui monte en régime (dur réglable, défaut 1,0–1,4 s) ; texture qui bouge."},
    "radio_squelch_in": {
        "role": "avant", "roles": ("avant",), "dur_s": (0.06, 0.2), "kind": "evenement",
        "desc": "Ouverture de radio : clic puis bouffée de souffle qui s'éteint."},
    "radio_squelch_out": {
        "role": "apres", "roles": ("apres",), "dur_s": (0.06, 0.2), "kind": "evenement",
        "desc": "Fermeture de radio : queue de squelch coupée net, clic final."},
    "radio_static": {
        "role": "sous", "roles": ("sous",), "dur_s": (0.2, 12.0), "kind": "texture",
        "desc": "Grésillement irrégulier (craquements en paquets) pour passer sous la voix, bas niveau."},
    "battle_bed": {
        "role": "sous", "roles": ("sous",), "dur_s": (1.0, 10.0), "kind": "texture",
        "desc": "Fond de bataille (explosions lointaines + rafales à mi-distance + moteur), milieu 300 Hz–3 kHz creusé."},
}


# ----------------------------------------------------------------------------------------------
# Mesures (servent aux tests, à la démo et à la doc)
# ----------------------------------------------------------------------------------------------
def band_shares(x) -> dict:
    """Parts d'énergie : < 120 Hz, 120–300, 300–3000 (voix), 3000–7000, > 7000."""
    x = np.asarray(x, float)
    X = np.abs(np.fft.rfft(x)) ** 2
    f = np.fft.rfftfreq(len(x), 1 / SR)
    tot = X.sum() + 1e-20
    edges = [0.0, 120.0, 300.0, 3000.0, 7000.0, SR]
    names = ["below_120", "120_300", "300_3k", "3k_7k", "above_7k"]
    return {nm: float(X[(f >= a) & (f < b)].sum() / tot) for nm, a, b in zip(names, edges, edges[1:])}


def detect_onsets(x, hp_hz=1200.0, min_gap_s=0.045, thresh=0.35, smooth_ms=2.0) -> np.ndarray:
    """Instants (s) des attaques : maxima locaux de l'enveloppe (bande > hp_hz, lissée) dépassant
    thresh x le maximum, séparés d'au moins min_gap_s. Renvoie l'instant où chaque attaque passe
    à 50 % de son maximum (front montant)."""
    x = np.asarray(x, float)
    e = _envelope(_hp(x, hp_hz, 2) if hp_hz else x, smooth_ms)
    pk, _ = signal.find_peaks(e, height=thresh * e.max(), distance=_n(min_gap_s))
    out = []
    for p in pk:
        a = max(0, p - _n(0.01))
        seg = e[a:p + 1]
        out.append((a + int(np.argmax(seg >= 0.5 * e[p]))) / SR)
    return np.array(out)


def track_peak(x, fmin=600.0, fmax=4500.0, nperseg=1024, hop=256):
    """Suit le pic spectral dans [fmin, fmax] : renvoie (t, f_pic, niveau_dB relatif au max)."""
    f, t, S = signal.spectrogram(np.asarray(x, float), SR, nperseg=nperseg, noverlap=nperseg - hop,
                                 window="hann", mode="magnitude")
    m = (f >= fmin) & (f <= fmax)
    Sm = S[m]
    i = Sm.argmax(axis=0)
    lvl = 20 * np.log10(Sm.max(axis=0) / (S.max() + 1e-20) + 1e-12)
    return t, f[m][i], lvl


def measure(x: np.ndarray) -> dict:
    """Mesures objectives d'un son : durée, crête, continu, attaque, bords, spectre."""
    x = np.asarray(x, float)
    ax = np.abs(x)
    pk = float(ax.max())
    i_on = int(np.argmax(ax >= 0.1 * pk))
    seg = ax[i_on: i_on + _n(0.020)]
    attack_ms = 1000.0 * int(np.argmax(seg >= 0.7 * seg.max())) / SR
    env10 = _envelope(x, 10.0)
    above40 = np.nonzero(env10 > 0.01 * env10.max())[0]
    X = np.abs(np.fft.rfft(x)) ** 2
    f = np.fft.rfftfreq(len(x), 1 / SR)
    tot = X.sum() + 1e-20
    cum = np.cumsum(X) / tot
    rms = np.sqrt(np.mean(x ** 2))
    e50 = _envelope(x, 50.0)[_n(0.025)::_n(0.05)]
    sh = band_shares(x)
    return {
        "dur_s": round(len(x) / SR, 4),
        "peak": round(pk, 4),
        "peak_at_ms": round(1000.0 * int(ax.argmax()) / SR, 1),
        "rms_db": round(20 * np.log10(rms + 1e-12), 2),
        "crest_db": round(20 * np.log10(pk / (rms + 1e-12)), 2),
        "dc": float(np.mean(x)),
        "edge_start": float(ax[0]),
        "edge_end": float(ax[-1]),
        "attack_ms": round(attack_ms, 2),
        "audible40_ms": round(1000.0 * (above40[-1] - above40[0]) / SR, 1),
        "level_range_db": round(float(20 * np.log10((e50.max() + 1e-9) / (np.percentile(e50, 10) + 1e-9))), 1),
        "share_120_7k": round(sh["120_300"] + sh["300_3k"] + sh["3k_7k"], 4),
        "share_below_120": round(sh["below_120"], 4),
        "share_120_300": round(sh["120_300"], 4),
        "share_300_3k": round(sh["300_3k"], 4),
        "share_3k_7k": round(sh["3k_7k"], 4),
        "share_above_7k": round(sh["above_7k"], 5),
        "centroid_hz": round(float((f * X).sum() / tot), 1),
        "f05_hz": round(float(f[np.searchsorted(cum, 0.05)]), 1),
        "f95_hz": round(float(f[min(np.searchsorted(cum, 0.95), len(f) - 1)]), 1),
        "nan": bool(not np.all(np.isfinite(x))),
    }
