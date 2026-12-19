"""foley.py — sons de TIR et de MÉCANIQUE d'un char, 100 % synthétisés (numpy + scipy).

Aucun échantillon externe : synthèse modale (sommes de sinusoïdes amorties inharmoniques), bruit
filtré sous enveloppe, résonateurs, petites réverbérations procédurales (réponse impulsionnelle
calculée). Interface commune de W/docs/DRAMA.md :

    SR = 44100
    son(seed=0, intensity=1.0, **params) -> np.ndarray float32 mono, crête <= 0,9
    SOUNDS = {nom: fonction}    INFO = {nom: {"role", "dur_s", "desc", ...}}

`intensity` : <= 1 règle le niveau (crête = 0,85 x intensity) ; > 1 garde la crête à 0,85 et ajoute
de la saturation douce (son plus dense, donc plus fort à crête égale). Bornée à [0,05 ; 2].

Portage de drama/foley.py : mêmes échantillons, scipy chargé au premier appel, aucune écriture de fichier.
"""
from __future__ import annotations

import functools
import zlib

import numpy as np
from ._sp import signal

SR = 44100
PEAK = 0.85          # crête de sortie à intensity = 1
BAND = (150.0, 7000.0)   # bande utile d'un chat vocal
MIN_SHARE = 0.60     # part minimale d'énergie dans BAND (garde-fou : visé >= 0,66)

__all__ = ["SR", "SOUNDS", "INFO", "measure", "cannon_shot", "breech_clank", "shell_casing",
           "ram_shell", "turret_servo", "hatch_slam", "track_clatter", "reload_sequence",
           "casing_impacts"]


# ----------------------------------------------------------------------------------------------
# Outils
# ----------------------------------------------------------------------------------------------
def _rng(seed: int, tag: str) -> np.random.Generator:
    """Générateur déterministe propre à (graine, son)."""
    return np.random.default_rng([int(seed) % (2 ** 32), zlib.crc32(tag.encode())])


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
    """Bruit blanc filtré passe-bande, stationnaire dès le 1er échantillon (amorce jetée)."""
    warm = _n(0.03)
    y = _bp(rng.standard_normal(n + warm), lo, hi, order)[warm:]
    return y / (np.sqrt(np.mean(y ** 2)) + 1e-12)


def _slow(rng, n, fc):
    """Modulation lente aléatoire, centrée, écart-type 1 (bruit passe-bas à fc Hz)."""
    warm = _n(min(2.0 / fc, 0.5))
    y = _lp(rng.standard_normal(n + warm), fc, 2)[warm:]
    y -= y.mean()
    return y / (y.std() + 1e-12)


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


def _metal(rng, n, f0, ratios, t60_0, slope=0.6, jitter=0.03, tilt=0.5, fmax=6800.0):
    """Choc métallique : modes inharmoniques f0 x ratios (désaccordés), les aigus s'éteignent
    plus vite (t60 ~ f^-slope) et sont moins excités (a ~ f^-tilt)."""
    ratios = np.asarray(ratios, float)
    freqs = f0 * ratios * (1 + jitter * rng.uniform(-1, 1, len(ratios)))
    t60 = t60_0 * (f0 / freqs) ** slope * rng.uniform(0.7, 1.2, len(ratios))
    amps = rng.uniform(0.45, 1.0, len(ratios)) * (freqs / f0) ** (-tilt)
    keep = freqs < fmax
    return _modal(n, freqs[keep], t60[keep], amps[keep])


def _burst(rng, n, lo, hi, tau_ms, order=2):
    """Bouffée de bruit filtré à décroissance exponentielle (claquement de contact)."""
    t = np.arange(n) / SR
    return _noise(rng, n, lo, hi, order) * np.exp(-t / (tau_ms * 1e-3))


def _thump(n, f_hi, f_lo, tau_f, t60, drive=2.0, even=0.25):
    """Coup sourd : sinus dont la hauteur chute de f_hi à f_lo, écrêté en douceur (tanh) avec
    une asymétrie -> harmoniques paires ET impaires au-dessus du fondamental (audibles > 150 Hz)."""
    t = np.arange(n) / SR
    f = f_lo + (f_hi - f_lo) * np.exp(-t / tau_f)
    ph = 2 * np.pi * np.cumsum(f) / SR
    y = np.sin(ph) * np.exp(-6.908 * t / t60)
    return np.tanh(drive * (y + even * y * y)) / np.tanh(drive)


def _place(buf, x, t, gain=1.0):
    i = int(round(t * SR))
    if i < 0:
        x, i = x[-i:], 0
    j = min(len(buf), i + len(x))
    if j > i:
        buf[i:j] += gain * x[: j - i]


def _reverb(x, rng, rt60=0.12, wet_db=-14.0, pre_ms=3.0, lo=220.0, hi=5200.0, early=6,
            early_span_ms=28.0):
    """Petite réverbération procédurale : réflexions précoces éparses + queue de bruit filtré à
    décroissance exponentielle. Renvoie un signal de même longueur que x (queue tronquée)."""
    n_ir = _n(rt60 * 1.25)
    t = np.arange(n_ir) / SR
    ir = _noise(rng, n_ir, lo, hi) * np.exp(-6.908 * t / rt60) * 0.35
    for _ in range(early):
        i = _n(rng.uniform(0.0015, early_span_ms * 1e-3))
        if i < n_ir:
            ir[i] += rng.choice([-1.0, 1.0]) * rng.uniform(0.4, 1.0) * 6.0
    ir /= np.sqrt(np.sum(ir ** 2)) + 1e-12
    wet = signal.fftconvolve(x, ir)[: len(x)]
    out = x.copy()
    _place(out, wet, pre_ms * 1e-3, 10 ** (wet_db / 20))
    return out


def _band_share(x, lo=BAND[0], hi=BAND[1]):
    X = np.abs(np.fft.rfft(np.asarray(x, float))) ** 2
    f = np.fft.rfftfreq(len(x), 1 / SR)
    tot = X.sum()
    return float(X[(f >= lo) & (f <= hi)].sum() / tot) if tot > 0 else 0.0


def _fades(x, fade_in_ms, fade_out_ms):
    n = len(x)
    a = min(_n(fade_in_ms * 1e-3), n // 2)
    b = min(_n(fade_out_ms * 1e-3), n // 2)
    x[:a] *= 0.5 - 0.5 * np.cos(np.pi * np.arange(a) / a)
    x[n - b:] *= 0.5 + 0.5 * np.cos(np.pi * (np.arange(b) + 1) / b)
    return x


def _finish(x, intensity=1.0, fade_in_ms=0.5, fade_out_ms=20.0, hp=45.0, lp=None):
    """Mise en forme commune : coupe-bas (pas de continu), garde-fou de bande utile, saturation
    douce si intensity > 1, fondus, crête = 0,85 x min(intensity, 1). Renvoie du float32."""
    inten = float(np.clip(intensity, 0.05, 2.0))
    x = _hp(np.asarray(x, float), hp, 2)
    if lp:
        x = _lp(x, lp, 2)
    for fc in (90.0, 110.0, 130.0, 150.0, 170.0):      # garde-fou : rarement actif
        if _band_share(x) >= MIN_SHARE + 0.06:
            break
        x = _hp(x, fc, 2)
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


T0 = 0.002   # les chocs partent 2 ms après le début (le fondu d'entrée ne les touche pas)

# Rapports de modes (inharmoniques) utilisés par les chocs
_BAR = np.array([1.0, 1.47, 2.09, 2.76, 3.60, 4.40, 5.40, 6.90, 8.93])       # bloc / barre d'acier
_TUBE = np.array([1.0, 1.52, 2.24, 2.89, 3.63, 4.71, 5.60])                    # douille (coque ouverte)
_PLATE = np.array([1.0, 1.63, 2.18, 2.71, 3.42, 4.05, 4.92, 5.77, 6.83, 8.1, 9.6, 11.4, 13.5])


# ----------------------------------------------------------------------------------------------
# 1. Coup de canon
# ----------------------------------------------------------------------------------------------
def cannon_shot(seed: int = 0, intensity: float = 1.0, caliber: float | None = None,
                distance: float | None = None, tail: float | None = None) -> np.ndarray:
    """Coup de canon de char. caliber en mm (75–125 : plus gros = plus grave et plus long),
    distance 0 (dans/à côté du char : claquement vif) … 1 (lointain : sourd, plus d'écho),
    tail = durée de la queue qui roule en s (0,5–0,9). Tirés de la graine si None."""
    rng = _rng(seed, "cannon_shot")
    u = rng.uniform(size=3)
    cal = float(np.clip(caliber if caliber is not None else 75 + 50 * u[0], 37, 155))
    dist = float(np.clip(distance if distance is not None else 0.75 * u[1], 0, 1))
    tail_s = float(np.clip(tail if tail is not None else 0.5 + 0.4 * u[2], 0.3, 1.2))
    k = float(np.clip((cal - 75) / 50, -0.6, 1.5))

    n = _n(0.10 + tail_s)
    t = np.arange(n) / SR
    nd = min(n, _n(0.45))                      # durée du « direct »
    direct = np.zeros(nd)

    # (a) claquement : transitoire large bande très bref
    crack = _burst(rng, _n(0.06), 700, 6800, 5.0 + 3.0 * k, order=1)
    crack[: _n(0.03)] += 0.6 * _burst(rng, _n(0.03), 2500, 6800, 2.0)
    _place(direct, crack, T0, 1.3 * (1.0 - 0.45 * dist))

    # (b) souffle de bouche : les bandes hautes s'éteignent plus vite que les basses
    for lo, hi, tau, g in ((2500, 6500, 16, 0.55), (1000, 2500, 34, 0.75),
                           (400, 1000, 70, 0.95), (150, 400, 120, 1.0)):
        tau_k = tau * (1 + 0.35 * k) * rng.uniform(0.85, 1.15)
        g_d = g * (1.0 - 0.55 * dist * (lo >= 1000))
        _place(direct, _burst(rng, nd, lo, hi, tau_k), T0, 0.42 * g_d)

    # (c) corps grave : chute de hauteur + harmoniques (tanh asymétrique)
    f_lo = (88 - 22 * k) * rng.uniform(0.95, 1.05)
    body = _thump(nd, 3.1 * f_lo, f_lo, 0.030 + 0.012 * k, 0.24 + 0.10 * k, drive=2.6, even=0.3)
    body = 0.8 * body + 0.62 * _thump(nd, 5.2 * f_lo, 2.07 * f_lo, 0.025, 0.19 + 0.06 * k, drive=1.6)
    body += 0.36 * _thump(nd, 6.5 * f_lo, 3.2 * f_lo, 0.020, 0.14, drive=1.2)
    _place(direct, body, T0, 0.95)

    # (d) la caisse et le tube sonnent : quelques modes 170–700 Hz
    ring = _metal(rng, nd, (175 + 40 * (1 - k)) * rng.uniform(0.9, 1.1),
                  [1.0, 1.58, 2.31, 3.07, 3.94], 0.30 + 0.1 * k, slope=0.5, jitter=0.06)
    _place(direct, ring, T0 + 0.003, 0.13)

    y = np.zeros(n)
    _place(y, direct, 0.0)

    # (e) réflexions discrètes (terrain, bâtiments) : copies retardées, assombries, diffusées
    n_ref = int(rng.integers(3, 7))
    d_max = min(0.60, 0.80 * tail_s)
    delays = np.sort(rng.uniform(0.075, d_max, n_ref))
    src = direct[: _n(0.22)]
    for d in delays:
        g = (0.36 + 0.18 * dist) * np.exp(-d / 0.38) * rng.uniform(0.6, 1.0)
        kern = _burst(rng, _n(rng.uniform(0.008, 0.028)), 200, 4000, 8.0, order=1)
        kern /= np.sqrt(np.sum(kern ** 2)) + 1e-12
        echo = signal.fftconvolve(_lp(src, 3800 * np.exp(-d / 0.30) + 500, 2), kern)
        _place(y, echo, d, g)

    # (f) queue qui roule : bruit grave-médium, décroissance sur `tail`, houle lente aléatoire
    nt = n - _n(0.012)
    tt = np.arange(nt) / SR
    roll = np.clip(1.0 + 0.55 * _slow(rng, nt, rng.uniform(5.0, 11.0)), 0.12, None)
    rise = 1 - np.exp(-tt / 0.022)
    low = _noise(rng, nt, 140, 900) * np.exp(-6.908 * tt / (tail_s * 1.9))
    mid = _noise(rng, nt, 600, 2600) * np.exp(-6.908 * tt / (tail_s * 0.9))
    _place(y, (low + 0.45 * (1 - 0.5 * dist) * mid) * roll * rise, 0.012, 0.15 + 0.10 * dist)

    y = _lp(y, 7400 - 4600 * dist, 2)           # l'air mange les aigus avec la distance
    # le front d'onde domine (transitoire), puis écrêtage doux : corps dense, harmoniques
    y = y * (1.0 + 0.8 * np.exp(-np.maximum(t - T0, 0.0) / 0.004))
    y = np.tanh(2.6 * y / (np.max(np.abs(y)) + 1e-12))
    return _finish(y, intensity, fade_in_ms=0.5, fade_out_ms=140.0, hp=55.0)


# ----------------------------------------------------------------------------------------------
# 2. Culasse qui se ferme
# ----------------------------------------------------------------------------------------------
def breech_clank(seed: int = 0, intensity: float = 1.0, dur: float | None = None,
                 double: bool | None = None) -> np.ndarray:
    """Culasse qui claque : choc métallique (modes inharmoniques amortis), 80–250 ms.
    double=True : petit « clac » du coin qui glisse 40–70 ms avant le verrouillage."""
    rng = _rng(seed, "breech_clank")
    u = rng.uniform(size=4)
    d = float(np.clip(dur if dur is not None else 0.17 + 0.08 * u[0], 0.08, 0.25))
    dbl = bool(double) if double is not None else (u[1] < 0.6 and d >= 0.15)
    n = _n(d)
    y = np.zeros(n)
    t_main = T0
    f0 = 430 + 290 * u[2]
    if dbl:
        gap = 0.040 + 0.030 * u[3]
        m = _n(0.07)
        pre = _metal(rng, m, f0 * rng.uniform(1.5, 1.9), _BAR[:6], 0.045, slope=0.7)
        pre = pre / (np.max(np.abs(pre)) + 1e-12)
        pre += 0.5 * _burst(rng, m, 1800, 6500, 1.2)
        _place(y, pre, T0, 0.38)
        t_main = T0 + gap
    m = n - _n(t_main)
    ring_t60 = min(0.36, 1.7 * (d - t_main))
    hit = _metal(rng, m, f0, _BAR, ring_t60, slope=0.55, jitter=0.04)
    hit += 0.5 * _metal(rng, m, f0 * rng.uniform(1.28, 1.36), _BAR[:5], ring_t60 * 0.7)
    hit *= 1.5 / (np.max(np.abs(hit)) + 1e-12)
    hit += 0.45 * _burst(rng, m, 1500, 6800, 1.6)                       # contact acier/acier
    hit += 0.45 * _thump(m, 320, 150 + 50 * u[3], 0.012, 0.075, drive=1.8)  # masse du bloc
    _place(y, hit, t_main, 1.0)
    y = _reverb(y, rng, rt60=0.10, wet_db=-15.0, early=5)
    return _finish(y, intensity, fade_out_ms=25.0, hp=70.0)


# ----------------------------------------------------------------------------------------------
# 3. Douille qui tombe et rebondit
# ----------------------------------------------------------------------------------------------
def _casing_plan(seed, bounces=None, first_gap=None, restitution=None, ring=None):
    """Chronologie de la douille : instants et amplitudes des impacts (1er choc, rebonds, roulement)."""
    rng = _rng(seed, "shell_casing")
    u = rng.uniform(size=5)
    nb = int(np.clip(bounces if bounces is not None else 2 + int(u[0] * 4), 1, 6))
    gap0 = float(np.clip(first_gap if first_gap is not None else 0.13 + 0.07 * u[1], 0.05, 0.30))
    e = float(np.clip(restitution if restitution is not None else 0.55 + 0.13 * u[2], 0.35, 0.8))
    t60 = float(np.clip(ring if ring is not None else 0.28 + 0.17 * u[3], 0.05, 0.6))
    f0 = 880 + 520 * u[4]
    times, amps = [T0], [1.0]
    gap = gap0
    for _ in range(nb):
        times.append(times[-1] + gap * rng.uniform(0.96, 1.04))
        amps.append(amps[-1] * e ** 0.75 * rng.uniform(0.9, 1.1))
        gap *= e
    n_main = len(times)
    gap *= 0.8
    while gap > 0.011 and len(times) < n_main + 6:          # roulement final
        times.append(times[-1] + gap)
        amps.append(amps[-1] * 0.72)
        gap *= e * 0.85
    return rng, times, amps, n_main, t60, f0


def casing_impacts(seed: int = 0, **params) -> dict:
    """Instants (s) des impacts de shell_casing(seed, **params) : {"main": [1er choc, rebonds…],
    "rattle": [micro-rebonds du roulement final]}. Sert au mixeur (calage) et aux tests."""
    _, times, _, n_main, _, _ = _casing_plan(seed, params.get("bounces"), params.get("first_gap"),
                                             params.get("restitution"), params.get("ring"))
    return {"main": [float(t) for t in times[:n_main]], "rattle": [float(t) for t in times[n_main:]]}


def shell_casing(seed: int = 0, intensity: float = 1.0, bounces: int | None = None,
                 first_gap: float | None = None, restitution: float | None = None,
                 ring: float | None = None) -> np.ndarray:
    """Douille en laiton qui tombe sur le plancher d'acier : 1er impact puis `bounces` rebonds
    (2–5) de plus en plus rapprochés (intervalle x restitution) et de plus en plus faibles, puis
    un court roulement de micro-rebonds. Chaque impact fait tinter la douille (deux familles de
    modes : culot / collet, en alternance) et cogner la tôle. ring = t60 du tintement (s)."""
    rng, times, amps, n_main, t60, f0 = _casing_plan(seed, bounces, first_gap, restitution, ring)
    n = _n(times[-1] + 0.42 * t60 + 0.04)
    y = np.zeros(n)

    # deux familles de modes fixes (même douille à chaque impact), excitées différemment
    fam = []
    for mult in (1.0, rng.uniform(1.19, 1.31)):
        fr = f0 * mult * _TUBE * (1 + 0.025 * rng.uniform(-1, 1, len(_TUBE)))
        fam.append(fr[fr < 6800])
    fl = rng.uniform(190, 300) * np.array([1.0, 1.71, 2.43, 3.3])     # tôle du plancher
    for i, (ti, ai) in enumerate(zip(times, amps)):
        m = n - int(round(ti * SR))
        if m <= 8:
            break
        fr = fam[i % 2]
        a_modes = rng.uniform(0.25, 1.0, len(fr)) * (fr / fr[0]) ** -0.7
        t_modes = t60 * (fr[0] / fr) ** 0.5 * (0.6 if i >= n_main else 1.0)
        tink = _modal(m, fr, t_modes, a_modes)
        tink += 0.3 * _modal(m, fam[(i + 1) % 2][:3], t_modes[:3] * 0.6, a_modes[:3])
        tink /= np.max(np.abs(tink)) + 1e-12
        floor = _modal(m, fl, [0.05, 0.04, 0.03, 0.025], rng.uniform(0.5, 1.0, 4))
        floor /= np.max(np.abs(floor)) + 1e-12
        ev = tink + 0.60 * floor + 0.40 * _burst(rng, m, 2000, 6800, 0.9)
        # le contact suivant étouffe ce qui sonne encore
        if i + 1 < len(times):
            j = int(round((times[i + 1] - ti) * SR))
            ramp = _n(0.003)
            g = np.ones(m)
            g[j:j + ramp] = np.linspace(1.0, 0.25, len(g[j:j + ramp]))
            g[j + ramp:] = 0.25
            ev *= g
        _place(y, ev, ti, ai)
    y = _reverb(y, rng, rt60=0.11, wet_db=-17.0, early=5)
    return _finish(y, intensity, fade_out_ms=40.0, hp=120.0)


# ----------------------------------------------------------------------------------------------
# 4. Obus poussé dans la chambre
# ----------------------------------------------------------------------------------------------
def ram_shell(seed: int = 0, intensity: float = 1.0, dur: float | None = None) -> np.ndarray:
    """Obus refoulé dans la chambre : frottement métal sur métal qui s'accélère (bruit filtré
    résonant, grain de broutage) puis butée sourde (coup grave + choc mat), 250–500 ms."""
    rng = _rng(seed, "ram_shell")
    u = rng.uniform(size=5)
    d = float(np.clip(dur if dur is not None else 0.30 + 0.18 * u[0], 0.25, 0.50))
    n = _n(d)
    t_stop = d - (0.095 + 0.03 * u[1])            # instant de la butée
    ns = _n(t_stop)
    ts = np.arange(ns) / SR
    prog = ts / t_stop

    # frottement : deux bandes en fondu enchaîné (le son monte quand l'obus s'enfonce)
    lo_band = _noise(rng, ns, 350, 1500)
    hi_band = _noise(rng, ns, 1100, 4800)
    fr = lo_band * (1 - 0.6 * prog) + hi_band * (0.35 + 0.75 * prog)
    # broutage : grain périodique qui s'accélère + irrégularité
    f_grain = (38 + 30 * u[2]) * (0.6 + 1.1 * prog)
    grain = 0.5 + 0.5 * np.sin(2 * np.pi * np.cumsum(f_grain) / SR)
    fr *= (0.35 + 0.65 * grain ** 2) * np.clip(1 + 0.35 * _slow(rng, ns, 45.0), 0.2, None)
    # la chambre / le tube résonnent
    f_a, f_b = 300 + 120 * u[3], 900 + 500 * u[4]
    fr = fr + 1.4 * _peak_filter(fr, f_a, 5.0) + 1.0 * _peak_filter(fr, f_b, 7.0)
    env = np.minimum(1.0, ts / 0.035) * (0.30 + 0.70 * prog ** 1.2)
    env *= np.clip((t_stop - ts) / 0.006, 0.0, 1.0) * 0.6 + 0.4      # le frottement cesse à la butée
    fr *= env
    fr /= np.max(np.abs(fr)) + 1e-12

    y = np.zeros(n)
    _place(y, fr, 0.0, 1.25)
    # butée sourde
    m = n - ns
    f_th = 105 + 45 * u[2]
    stop = _thump(m, 2.6 * f_th, f_th, 0.014, 0.085, drive=2.4, even=0.3)
    stop += 0.5 * _thump(m, 4.6 * f_th, 2.1 * f_th, 0.012, 0.06, drive=1.5)
    stop += 0.55 * _burst(rng, m, 250, 1100, 14.0)                     # choc mat
    stop += 0.22 * _burst(rng, m, 1500, 5500, 2.0)                     # contact
    rg = _metal(rng, m, 520 + 300 * u[3], _BAR[:6], 0.07, slope=0.8)
    stop += 0.18 * rg / (np.max(np.abs(rg)) + 1e-12)                   # douille contre la chambre
    _place(y, stop, t_stop, 1.0)
    y = _reverb(y, rng, rt60=0.09, wet_db=-16.0, early=4)
    return _finish(y, intensity, fade_in_ms=8.0, fade_out_ms=25.0, hp=60.0)


# ----------------------------------------------------------------------------------------------
# 5. Moteur de tourelle / vérin
# ----------------------------------------------------------------------------------------------
def turret_servo(seed: int = 0, intensity: float = 1.0, direction: int | None = None,
                 dur: float | None = None) -> np.ndarray:
    """Moteur de pointage / vérin : gémissement dont la hauteur monte (direction=+1) ou descend
    (-1), harmoniques de moteur + sifflement d'engrenage + souffle hydraulique, 300–700 ms.
    Relais au départ, léger à-coup à l'arrêt."""
    rng = _rng(seed, "turret_servo")
    u = rng.uniform(size=6)
    d = float(np.clip(dur if dur is not None else 0.36 + 0.30 * u[0], 0.30, 0.70))
    up = (direction > 0) if direction is not None else (int(u[1] * 1000) % 2 == 0)
    f1 = 140 + 70 * u[2]
    ratio = 1.8 + 0.8 * u[3]
    n = _n(d)
    t = np.arange(n) / SR
    tau = 0.38 * d
    prog = (1 - np.exp(-t / tau)) / (1 - np.exp(-d / tau))
    f = f1 * ratio ** (prog if up else 1 - prog)
    f = f * (1 + 0.006 * _slow(rng, n, 25.0))
    ph = 2 * np.pi * np.cumsum(f) / SR

    tone = np.zeros(n)
    for h in range(1, 15):
        w = h ** -0.9 * rng.uniform(0.45, 1.0)
        if h == 1:
            w *= 0.6                                   # le fondamental peut être sous 150 Hz utiles
        mask = np.clip((5200 - h * f) / 800, 0, 1)     # rien au-dessus de ~5 kHz
        tone += w * mask * np.sin(h * ph + rng.uniform(0, 2 * np.pi))
    gr = 6.3 + 3.4 * u[4]                              # rapport d'engrenage non entier
    gmask = np.clip((5600 - gr * f) / 800, 0, 1)
    gear = 0.32 * gmask * np.sin(gr * ph) * (1 + 0.6 * np.sin(ph + 1.0))
    rough = 1 + 0.28 * np.sin(ph / 3 + rng.uniform(0, 6.28)) + 0.14 * _slow(rng, n, 60.0)
    hiss = 0.22 * _noise(rng, n, 700, 4200) * (0.5 + 0.5 * (prog if up else 1 - prog))
    y = (tone + gear) * rough + hiss
    y = y + 0.8 * _peak_filter(y, 380 + 160 * u[5], 4.0) + 0.6 * _peak_filter(y, 1050 + 500 * u[4], 5.0)
    att, rel = _n(0.030), _n(0.085)
    env = np.ones(n)
    env[:att] = 0.5 - 0.5 * np.cos(np.pi * np.arange(att) / att)
    env[n - rel:] = 0.5 + 0.5 * np.cos(np.pi * np.arange(rel) / rel)
    env *= 0.72 + 0.28 * (prog if up else 1 - prog)    # plus de régime = plus fort
    y *= env
    y /= np.max(np.abs(y)) + 1e-12

    relay = _metal(rng, _n(0.05), 1150 * rng.uniform(0.8, 1.3), _BAR[:5], 0.028, slope=0.8)
    relay = relay / (np.max(np.abs(relay)) + 1e-12) + 0.6 * _burst(rng, _n(0.05), 1500, 6000, 1.0)
    _place(y, relay, T0, 0.42)
    clunk = _thump(_n(0.08), 420, 170, 0.010, 0.05, drive=1.6) + 0.4 * _burst(rng, _n(0.08), 500, 3000, 3.0)
    _place(y, clunk, d - 0.075, 0.30)
    y = _reverb(y, rng, rt60=0.09, wet_db=-18.0, early=4)
    return _finish(y, intensity, fade_in_ms=0.5, fade_out_ms=30.0, hp=90.0, lp=5600.0)


# ----------------------------------------------------------------------------------------------
# 6. Trappe qui claque
# ----------------------------------------------------------------------------------------------
def hatch_slam(seed: int = 0, intensity: float = 1.0, dur: float | None = None) -> np.ndarray:
    """Trappe d'acier qui retombe : gros choc (plaque épaisse : modes denses et graves, coup
    sourd), rebond du loquet 55–95 ms après, résonance de caisse. 300–600 ms."""
    rng = _rng(seed, "hatch_slam")
    u = rng.uniform(size=4)
    d = float(np.clip(dur if dur is not None else 0.36 + 0.22 * u[0], 0.30, 0.60))
    n = _n(d)
    y = np.zeros(n)
    f0 = 165 + 75 * u[1]
    m = n - _n(T0)
    plate = _metal(rng, m, f0, _PLATE, 1.3 * d, slope=0.4, jitter=0.05, tilt=0.35)
    plate *= 2.2 / (np.max(np.abs(plate)) + 1e-12)
    hit = plate + 0.85 * _thump(m, 300, 95 + 30 * u[2], 0.018, 0.11, drive=2.4, even=0.3)
    hit += 0.6 * _burst(rng, m, 900, 6500, 2.5) + 0.45 * _burst(rng, m, 250, 1200, 18.0)
    _place(y, hit, T0, 1.0)
    gap = 0.055 + 0.040 * u[3]
    m2 = _n(0.12)
    latch = _metal(rng, m2, f0 * rng.uniform(3.2, 4.4), _BAR[:7], 0.06, slope=0.7)
    latch = latch / (np.max(np.abs(latch)) + 1e-12) + 0.5 * _burst(rng, m2, 1500, 6500, 1.2)
    _place(y, latch, T0 + gap, 0.34)
    _place(y, latch[: _n(0.05)], T0 + gap * 1.62, 0.15)                 # 2e rebond du loquet
    y = _reverb(y, rng, rt60=0.16, wet_db=-13.0, early=7, lo=180, hi=4500)
    return _finish(y, intensity, fade_out_ms=45.0, hp=60.0)


# ----------------------------------------------------------------------------------------------
# 7. Chenilles qui cliquettent
# ----------------------------------------------------------------------------------------------
def track_clatter(seed: int = 0, intensity: float = 1.0, dur: float | None = None,
                  rate: float | None = None) -> np.ndarray:
    """Cliquetis de chenilles : patins qui frappent le barbotin, `rate` chocs/s (9–14) dont la
    cadence dérive (le char accélère ou ralentit), quelques grincements d'axe. 0,6–1,2 s.
    Texture faite d'événements nets (pas de bruit stationnaire)."""
    rng = _rng(seed, "track_clatter")
    u = rng.uniform(size=5)
    d = float(np.clip(dur if dur is not None else 0.70 + 0.40 * u[0], 0.40, 1.20))
    r0 = float(np.clip(rate if rate is not None else 9 + 5 * u[1], 4, 22))
    drift = 1.0 + (0.60 if u[2] < 0.5 else -0.40) * rng.uniform(0.7, 1.0)   # cadence finale / initiale
    n = _n(d)
    y = np.zeros(n)
    f0 = 520 + 380 * u[3]
    fl = 150 + 70 * u[4]
    t_ev, k = 0.004 + rng.uniform(0, 0.02), 0
    t_last = t_ev
    while t_ev < d - 0.05:
        m = _n(0.11)
        link = _metal(rng, m, f0 * rng.uniform(0.93, 1.07), _BAR[:7], 0.10, slope=0.6, jitter=0.05)
        link *= 1.4 / (np.max(np.abs(link)) + 1e-12)
        link += 0.55 * _thump(m, 2.2 * fl, fl, 0.010, 0.05, drive=1.8)
        link += 0.45 * _burst(rng, m, 1200, 6500, 1.5)
        a = rng.uniform(0.55, 1.0) * (1.0 if k % 2 == 0 else 0.78)      # un patin sur deux plus fort
        _place(y, link, t_ev, a)
        t_last = t_ev
        if rng.uniform() < 0.3:                                          # grincement d'axe
            ms = _n(rng.uniform(0.03, 0.055))
            tq = np.arange(ms) / SR
            fq = rng.uniform(1700, 2600) * (1 + 0.25 * tq / tq[-1])
            sq = np.sin(2 * np.pi * np.cumsum(fq) / SR) * np.hanning(ms)
            _place(y, sq, t_ev + 0.02, 0.10)
        rate_now = r0 * (1 + (drift - 1) * t_ev / d)
        t_ev += (1.0 / rate_now) * rng.uniform(0.9, 1.1)
        k += 1
    n = min(n, _n(t_last + 0.16))                 # pas de blanc après le dernier patin
    y = y[:n]
    swell = 0.75 + 0.25 * np.sin(np.pi * np.arange(n) / n) + 0.08 * _slow(rng, n, 4.0)
    y *= np.clip(swell, 0.3, None)
    y = _reverb(y, rng, rt60=0.10, wet_db=-17.0, early=4)
    return _finish(y, intensity, fade_in_ms=3.0, fade_out_ms=50.0, hp=80.0)


# ----------------------------------------------------------------------------------------------
# 8. Séquence de rechargement prête à l'emploi
# ----------------------------------------------------------------------------------------------
def reload_sequence(seed: int = 0, intensity: float = 1.0, max_dur: float = 1.2) -> np.ndarray:
    """Enchaînement mécanique : douille éjectée qui rebondit -> obus refoulé dans la chambre ->
    culasse qui claque. <= 1,2 s (max_dur). Chaque élément varie avec la graine."""
    rng = _rng(seed, "reload_sequence")
    u = rng.uniform(size=6)
    case = shell_casing(seed, 1.0, bounces=2 + int(u[0] * 2), first_gap=0.10 + 0.04 * u[1],
                        restitution=0.52 + 0.1 * u[2], ring=0.22 + 0.08 * u[2]).astype(float)
    ram = ram_shell(seed, 1.0, dur=0.29 + 0.07 * u[3]).astype(float)
    breech = breech_clank(seed, 1.0, dur=0.19 + 0.05 * u[4]).astype(float)
    t_ram = 0.27 + 0.08 * u[5]
    t_breech = t_ram + len(ram) / SR + 0.03 + 0.06 * u[4]
    total = min(float(max_dur), t_breech + len(breech) / SR)
    if t_breech + len(breech) / SR > total:              # resserre si max_dur plus court
        t_breech = max(0.0, total - len(breech) / SR)
        t_ram = max(0.0, min(t_ram, t_breech - len(ram) / SR))
    y = np.zeros(_n(total))
    case_fade = case[: _n(t_ram + 0.22)].copy()          # la douille s'efface sous le refoulement
    _fades(case_fade, 0.5, 120.0)
    _place(y, case_fade, 0.0, 0.62)
    _place(y, ram, t_ram, 0.74)
    _place(y, breech, t_breech, 1.0)
    return _finish(y, intensity, fade_out_ms=25.0, hp=60.0)


SOUNDS = {
    "cannon_shot": cannon_shot,
    "breech_clank": breech_clank,
    "shell_casing": shell_casing,
    "ram_shell": ram_shell,
    "turret_servo": turret_servo,
    "hatch_slam": hatch_slam,
    "track_clatter": track_clatter,
    "reload_sequence": reload_sequence,
}

# role = placement conseillé (un seul) ; roles = tous les placements acceptables ; dur_s = bornes
# tenues avec les paramètres par défaut (mesurées sur 200 graines ; test_foley.py en revérifie 60) ; kind = "choc" (attaque < 10 ms exigée) ou "texture".
INFO = {
    "cannon_shot": {"role": "avant", "roles": ("avant", "apres"), "dur_s": (0.60, 1.00), "kind": "choc",
                    "desc": "Coup de canon : claquement large bande, corps grave 60–300 Hz avec "
                            "harmoniques, queue qui roule 0,5–0,9 s avec échos. Params : caliber (mm), "
                            "distance (0–1), tail (s)."},
    "breech_clank": {"role": "avant", "roles": ("avant", "apres"), "dur_s": (0.16, 0.25), "kind": "choc",
                     "desc": "Culasse qui se ferme : choc d'acier à modes inharmoniques, parfois "
                             "précédé du clac du coin. Params : dur, double."},
    "shell_casing": {"role": "avant", "roles": ("avant", "apres"), "dur_s": (0.40, 0.80), "kind": "choc",
                     "desc": "Douille qui tombe sur l'acier : 2–5 rebonds qui s'accélèrent, tintement "
                             "de laiton. Params : bounces, first_gap, restitution, ring."},
    "ram_shell": {"role": "avant", "roles": ("avant",), "dur_s": (0.29, 0.50), "kind": "texture",
                  "desc": "Obus refoulé dans la chambre : frottement qui s'accélère puis butée "
                          "sourde. Param : dur."},
    "turret_servo": {"role": "sous", "roles": ("avant", "sous", "apres"), "dur_s": (0.35, 0.68),
                     "kind": "texture",
                     "desc": "Moteur de tourelle / vérin : gémissement qui monte ou descend, relais "
                             "au départ. Params : direction (+1/-1), dur."},
    "hatch_slam": {"role": "apres", "roles": ("avant", "apres"), "dur_s": (0.35, 0.60), "kind": "choc",
                   "desc": "Trappe d'acier qui claque : gros choc de plaque + rebond du loquet. "
                           "Param : dur."},
    "track_clatter": {"role": "sous", "roles": ("avant", "sous", "apres"), "dur_s": (0.60, 1.12),
                      "kind": "texture",
                      "desc": "Cliquetis de chenilles : chocs de patins à cadence qui dérive, "
                              "grincements. Params : dur, rate."},
    "reload_sequence": {"role": "avant", "roles": ("avant",), "dur_s": (0.75, 1.10), "kind": "choc",
                        "desc": "Séquence prête à l'emploi : douille -> obus refoulé -> culasse, "
                                "<= 1,2 s. Param : max_dur."},
}


# ----------------------------------------------------------------------------------------------
# Mesures (servent aux tests, à la démo et à la doc)
# ----------------------------------------------------------------------------------------------
def _envelope(x, win_ms=1.0):
    w = max(1, _n(win_ms * 1e-3))
    return np.sqrt(np.convolve(np.asarray(x, float) ** 2, np.ones(w) / w, mode="same"))


def measure(x: np.ndarray) -> dict:
    """Mesures objectives d'un son : durée, crête, continu, attaque, décroissance, spectre."""
    x = np.asarray(x, float)
    ax = np.abs(x)
    pk = float(ax.max())
    i_pk = int(ax.argmax())
    # attaque du 1er événement : de 10 % de la crête globale à 70 % du maximum atteint dans les
    # 20 ms qui suivent ce début (|x| échantillon par échantillon)
    i_on = int(np.argmax(ax >= 0.1 * pk))
    seg = ax[i_on: i_on + _n(0.020)]
    attack_ms = 1000.0 * int(np.argmax(seg >= 0.7 * seg.max())) / SR
    # montée de l'événement le plus fort : enveloppe RMS 1 ms, du dernier instant sous 20 % de
    # son maximum jusqu'au 1er passage à 70 % de ce maximum
    env = _envelope(x, 1.0)
    i70 = int(np.argmax(env >= 0.7 * env.max()))
    below = np.nonzero(env[:i70] < 0.2 * env.max())[0]
    rise_ms = 1000.0 * (i70 - (below[-1] if len(below) else 0)) / SR
    # décroissance : temps après la crête pour que l'enveloppe 10 ms reste sous -20 dB
    env10 = _envelope(x, 10.0)
    p10 = int(env10.argmax())
    above = np.nonzero(env10[p10:] > 0.1 * env10[p10])[0]
    decay20_ms = 1000.0 * (above[-1] if len(above) else 0) / SR
    above40 = np.nonzero(env10 > 0.01 * env10[p10])[0]
    audible_ms = 1000.0 * (above40[-1] - above40[0]) / SR      # étendue au-dessus de -40 dB
    X = np.abs(np.fft.rfft(x)) ** 2
    f = np.fft.rfftfreq(len(x), 1 / SR)
    tot = X.sum() + 1e-20
    cum = np.cumsum(X) / tot
    return {
        "dur_s": round(len(x) / SR, 4),
        "peak": round(pk, 4),
        "peak_at_ms": round(1000.0 * i_pk / SR, 1),
        "rms_db": round(20 * np.log10(np.sqrt(np.mean(x ** 2)) + 1e-12), 2),
        "dc": float(np.mean(x)),
        "edge_start": float(ax[0]),
        "edge_end": float(ax[-1]),
        "attack_ms": round(attack_ms, 2),
        "rise_ms": round(rise_ms, 2),
        "decay20_ms": round(decay20_ms, 1),
        "audible40_ms": round(audible_ms, 1),
        "share_150_7k": round(float(X[(f >= 150) & (f <= 7000)].sum() / tot), 4),
        "share_below_150": round(float(X[f < 150].sum() / tot), 4),
        "share_above_7k": round(float(X[f > 7000].sum() / tot), 4),
        "share_150_1k": round(float(X[(f >= 150) & (f <= 1000)].sum() / tot), 4),
        "centroid_hz": round(float((f * X).sum() / tot), 1),
        "f05_hz": round(float(f[np.searchsorted(cum, 0.05)]), 1),
        "f95_hz": round(float(f[min(np.searchsorted(cum, 0.95), len(f) - 1)]), 1),
        "nan": bool(not np.all(np.isfinite(x))),
    }
