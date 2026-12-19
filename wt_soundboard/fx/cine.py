"""cine.py — effets « bande-annonce / film de guerre », 100 % synthétisés (numpy + scipy).

Aucun échantillon externe, aucune mélodie : uniquement des oscillateurs, du bruit filtré et des
réponses impulsionnelles calculées. Tout est déterministe pour une graine donnée.

Interface commune (voir W/docs/DRAMA.md) :
    SR = 44100
    f(seed=0, intensity=1.0, **params) -> np.ndarray float32 mono, crête <= 0,9
    SOUNDS = {nom: f}, INFO = {nom: {"role", "dur_s", "desc"}}
    PROCESSORS = {"reverb_tail": reverb_tail, "echo": echo}   # f(x, sr, ...) -> float32, même sr

Portage de drama/cine.py : mêmes échantillons, scipy chargé au premier appel, aucune écriture de fichier.
"""
from __future__ import annotations

import zlib

import numpy as np
from ._sp import signal

SR = 44100
PEAK = 0.88  # crête de sortie à intensity >= 1 (contrat : <= 0,9)
BAND = (150.0, 7000.0)  # bande utile d'un chat vocal

__all__ = [
    "SR", "SOUNDS", "INFO", "PROCESSORS", "PROCESSORS_INFO", "measure",
    "impact_boom", "braam", "riser", "war_drum", "war_drum_roll", "tension_drone", "sting_end",
    "impulse_response", "reverb_tail", "echo",
]


# --------------------------------------------------------------------------------------------
# outils
# --------------------------------------------------------------------------------------------
def _rng(seed: int, tag: str) -> np.random.Generator:
    """Générateur déterministe propre à (graine, nom du son)."""
    return np.random.default_rng([int(seed) & 0x7FFFFFFF, zlib.crc32(tag.encode())])


def _sos(kind: str, f, sr: int = SR, order: int = 2):
    nyq = 0.5 * sr
    if kind == "bp":
        lo, hi = f
        hi = min(hi, 0.95 * nyq)
        lo = min(lo, 0.5 * hi)
        return signal.butter(order, [lo / nyq, hi / nyq], btype="band", output="sos")
    wn = min(float(f), 0.95 * nyq) / nyq
    return signal.butter(order, wn, btype={"lp": "low", "hp": "high"}[kind], output="sos")


def _filt(x, kind, f, sr: int = SR, order: int = 2):
    return signal.sosfilt(_sos(kind, f, sr, order), x)


def _fade(x: np.ndarray, in_ms: float, out_ms: float, sr: int = SR) -> np.ndarray:
    """Fondus en cosinus surélevé (pas de clic aux extrémités)."""
    x = np.array(x, dtype=np.float64, copy=True)
    ni = min(len(x) // 2, max(1, int(sr * in_ms / 1000.0)))
    no = min(len(x) // 2, max(1, int(sr * out_ms / 1000.0)))
    x[:ni] *= 0.5 - 0.5 * np.cos(np.pi * np.arange(ni) / ni)
    x[-no:] *= 0.5 + 0.5 * np.cos(np.pi * (np.arange(no) + 1) / no)
    return x


def _gain(intensity: float) -> float:
    return float(np.clip(intensity, 0.05, 1.5))


def _finish(x, intensity: float, fade_in_ms: float, fade_out_ms: float, hp: float = 45.0) -> np.ndarray:
    """Retire la composante continue, applique les fondus, cale la crête, rend du float32."""
    x = np.asarray(x, dtype=np.float64)
    x = x - np.mean(x)
    x = _filt(x, "hp", hp, order=2)
    x = _fade(x, fade_in_ms, fade_out_ms)
    x = x - np.mean(x)
    x = _fade(x, fade_in_ms, fade_out_ms)
    pk = float(np.max(np.abs(x))) if len(x) else 0.0
    if pk > 1e-9:
        x = x * (PEAK * min(1.0, _gain(intensity)) ** 0.75 / pk)
    return np.nan_to_num(x, nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32)


def _sat(x, drive: float):
    """Saturation douce (tanh) à gain unité pour les petits signaux normalisés."""
    drive = max(1e-3, float(drive))
    return np.tanh(drive * x) / np.tanh(drive)


def _additive(freq_t: np.ndarray, fmax: float, rolloff: float = 1.0, phase0: float = 0.0,
              weight=None, odd_boost: float = 0.0, decim: int = 64) -> np.ndarray:
    """Dent de scie à bande limitée par synthèse additive.

    freq_t : fondamentale instantanée (Hz) ; harmoniques jusqu'à fmax (pas de repliement).
    weight(f_inst, idx) -> gain : filtre variable dans le temps, appliqué harmonique par
    harmonique. Il est évalué un échantillon sur `decim` (idx = indices) puis interpolé : les
    filtres bougent lentement (< 30 Hz), 1,5 ms de pas suffit et divise le temps de calcul par ~4.
    """
    n = len(freq_t)
    ph = 2.0 * np.pi * np.cumsum(freq_t) / SR + phase0
    hmax = max(1, int(fmax / float(np.max(freq_t))))
    out = np.zeros(n)
    if weight is not None:
        idx = np.unique(np.concatenate([np.arange(0, n, max(1, int(decim))), [n - 1]]))
        f_c = freq_t[idx]
        full = np.arange(n)
    for h in range(1, hmax + 1):
        a = 1.0 / h ** rolloff
        if odd_boost and h % 2 == 1:
            a *= 1.0 + odd_boost
        if weight is not None:
            a = a * np.interp(full, idx, weight(h * f_c, idx))
        out += a * np.sin(h * ph)
    return out


def _noise(r: np.random.Generator, n: int) -> np.ndarray:
    return r.standard_normal(n)


# --------------------------------------------------------------------------------------------
# réverbération / écho (processeurs, utilisables sur une voix)
# --------------------------------------------------------------------------------------------
def impulse_response(sr: int = SR, size: float = 0.6, seed: int = 0, rt60: float | None = None) -> np.ndarray:
    """Réponse impulsionnelle procédurale d'une grande salle (sans le son direct).

    Normalisée pour un gain moyen de 0 dB dans sa bande (150 Hz–7 kHz) quelle que soit sr :
    somme(ir²) = 6850 / (sr/2). Un signal entretenu dans la bande ressort donc au même niveau.

    = premières réflexions (6 à 12 impulsions filtrées, 8–100 ms) + champ diffus (bruit décroissant
    exponentiellement, 3 bandes : les aigus s'éteignent 2× plus vite que les médiums), limité à
    150 Hz–7 kHz. size 0→1 : RT60 0,35 s → 2,25 s, pré-délai 8 → 38 ms.
    """
    size = float(np.clip(size, 0.0, 1.0))
    r = _rng(seed, "ir")
    if rt60 is None:
        rt60 = 0.35 + 1.9 * size
    n = int(sr * min(3.2, rt60 * 1.15 + 0.12))
    t = np.arange(n) / sr
    pre = 0.008 + 0.030 * size
    ir = np.zeros(n)
    # premières réflexions
    n_er = 6 + int(round(6 * size))
    er_t = pre + np.sort(r.uniform(0.0, 0.020 + 0.075 * size, n_er))
    for k, tk in enumerate(er_t):
        i = int(tk * sr)
        if i < n - 1:
            g = 0.9 * np.exp(-(tk - pre) / (0.03 + 0.05 * size)) * r.uniform(0.6, 1.0)
            ir[i] += g * (1 if r.random() < 0.5 else -1)
    ir = _filt(ir, "lp", 5200.0, sr, 1)
    # champ diffus : 3 bandes, décroissance dépendante de la fréquence
    build = 1.0 - np.exp(-np.maximum(t - pre, 0.0) / (0.006 + 0.030 * size))
    build[t < pre] = 0.0
    late = np.zeros(n)
    for (lo, hi), k_rt, g in (((150.0, 600.0), 1.10, 1.0), ((600.0, 2500.0), 1.0, 0.9), ((2500.0, 7000.0), 0.5, 0.6)):
        nb = _filt(_noise(r, n), "bp", (lo, hi), sr, 2)
        nb /= np.sqrt(np.mean(nb ** 2)) + 1e-12
        late += g * nb * np.exp(-6.908 * np.maximum(t - pre, 0.0) / (rt60 * k_rt))
    late *= build
    e_er = np.sum(ir ** 2) + 1e-12
    e_late = np.sum(late ** 2) + 1e-12
    # réflexions = ~30 % de l'énergie, champ diffus = ~70 %
    ir = ir * np.sqrt(0.3 / e_er) + late * np.sqrt(0.7 / e_late)
    ir = _filt(_filt(ir, "hp", 150.0, sr, 2), "lp", 7000.0, sr, 2)
    no = max(1, int(0.05 * sr))
    ir[-no:] *= 0.5 + 0.5 * np.cos(np.pi * (np.arange(no) + 1) / no)
    ir /= np.sqrt(np.sum(ir ** 2)) + 1e-12
    return ir * np.sqrt(min(1.0, (7000.0 - 150.0) / (0.5 * sr)))


def _env_follow(x: np.ndarray, sr: int, ms: float = 30.0) -> np.ndarray:
    k = max(1, int(sr * ms / 1000.0))
    win = np.hanning(2 * k + 1)
    win /= win.sum()
    return np.sqrt(np.maximum(signal.fftconvolve(x ** 2, win, mode="same"), 0.0))


def _protect(y: np.ndarray, ref_peak: float) -> np.ndarray:
    """Ne laisse jamais la sortie dépasser 0,98 (ni la crête d'entrée si elle est plus haute) :
    si direct + effet dépasse, TOUT le signal est baissé d'autant (pas d'écrêtage)."""
    y = np.nan_to_num(y, nan=0.0, posinf=0.0, neginf=0.0)
    lim = max(0.98, min(ref_peak, 1.0))
    pk = float(np.max(np.abs(y))) if len(y) else 0.0
    if pk > lim:
        y = y * (lim / pk)
    return y.astype(np.float32)


def reverb_tail(x: np.ndarray, sr: int, size: float = 0.6, seed: int = 0, mix: float = 0.5,
                tail_s: float | None = None, duck: float = 0.6) -> np.ndarray:
    """Grande réverbération « cathédrale / hangar » par convolution avec `impulse_response`.

    x : mono float ; sortie float32 au même sr, PLUS LONGUE que l'entrée de `tail_s` secondes
    (défaut : min(RT60, 1,2 s) ; tail_s=0 → même longueur). Le son direct est conservé tel quel.
    mix : niveau du champ réverbéré (0,5 = −6 dB sous le direct pour un signal entretenu, avant `duck`).
    duck (0–1) : pendant que le direct est fort, la réverbération est baissée d'autant (elle
    s'épanouit dans les silences et après la fin) → la réplique reste nette.
    """
    x = np.asarray(x, dtype=np.float64).ravel()
    if len(x) == 0:
        return np.zeros(0, dtype=np.float32)
    size = float(np.clip(size, 0.0, 1.0))
    rt60 = 0.35 + 1.9 * size
    if tail_s is None:
        tail_s = min(rt60, 1.2)
    nt = int(max(0.0, tail_s) * sr)
    ir = impulse_response(sr, size, seed)
    wet = signal.fftconvolve(x, ir, mode="full")[: len(x) + nt]
    if len(wet) < len(x) + nt:
        wet = np.pad(wet, (0, len(x) + nt - len(wet)))
    dry = np.pad(x, (0, nt))
    if duck > 0:
        env = _env_follow(dry, sr, 40.0)
        ref = np.max(env) + 1e-12
        wet = wet * (1.0 - float(np.clip(duck, 0, 1)) * np.clip(env / ref, 0.0, 1.0) ** 0.5)
    y = dry + float(mix) * wet
    if nt > 8:
        nf = max(8, int(nt * 0.6))
        y[-nf:] *= 0.5 + 0.5 * np.cos(np.pi * (np.arange(nf) + 1) / nf)
    else:
        nf = min(len(y) // 2, int(0.01 * sr))
        if nf > 1:
            y[-nf:] *= 0.5 + 0.5 * np.cos(np.pi * (np.arange(nf) + 1) / nf)
    return _protect(y, float(np.max(np.abs(x))))


def echo(x: np.ndarray, sr: int, delay_s: float = 0.24, feedback: float = 0.5, repeats: int = 3,
         mix: float = 0.6, damp: float = 0.5, seed: int = 0, tail_s: float | None = None,
         send_last_s: float | None = None, whole: bool = False) -> np.ndarray:
    """Écho dramatique : `repeats` répétitions, chacune plus faible (×feedback), plus sourde
    (passe-bas qui descend avec `damp`) et plus mince (passe-haut qui monte) que la précédente.

    Par défaut (« écho sur la fin ») seule la fin de la réplique part dans l'écho : les
    `send_last_s` dernières secondes de signal utile (défaut = delay_s), repérées en ignorant le
    silence final. Comme la fenêtre envoyée ne dépasse pas le retard, la première répétition
    commence quand la voix s'arrête : PENDANT la voix la sortie est identique à l'entrée.
    whole=True : écho classique sur toute la réplique (plus spectaculaire, nettement moins
    intelligible — voir CINE.md).
    La première répétition est à `mix` (0,6 = −4,4 dB) sous le direct. Retards légèrement
    irréguliers (±3 %, selon `seed`). Sortie plus longue de `tail_s` (défaut :
    repeats × delay_s + 0,05 s, plafonné à 1,2 s), fondue à la fin.
    """
    x = np.asarray(x, dtype=np.float64).ravel()
    if len(x) == 0:
        return np.zeros(0, dtype=np.float32)
    r = _rng(seed, "echo")
    repeats = int(max(1, repeats))
    delay_s = float(max(0.02, delay_s))
    if tail_s is None:
        tail_s = min(1.2, repeats * delay_s + 0.05)
    nt = int(max(0.0, tail_s) * sr)
    y = np.pad(x, (0, nt))
    rep = x.copy()
    if not whole:
        send = delay_s if send_last_s is None else float(send_last_s)
        env = _env_follow(x, sr, 10.0)
        act = np.nonzero(env > 0.03 * (np.max(env) + 1e-12))[0]
        end = int(act[-1]) + 1 if len(act) else len(x)
        i0 = max(0, end - int(send * sr))
        nfi = min(max(1, end - i0), max(1, int(0.025 * sr)))
        rep[:i0] = 0.0
        rep[i0:i0 + nfi] *= 0.5 - 0.5 * np.cos(np.pi * np.arange(nfi) / nfi)
    for k in range(1, repeats + 1):
        fc_lp = 6500.0 * (1.0 - 0.55 * float(np.clip(damp, 0, 1))) ** k
        fc_hp = 160.0 * (1.0 + 0.6 * k * float(np.clip(damp, 0, 1)))
        rep = _filt(_filt(rep, "lp", max(700.0, fc_lp), sr, 1), "hp", fc_hp, sr, 1)
        d = int(sr * k * delay_s * (1.0 + (r.uniform(-0.03, 0.03) if k > 1 else r.uniform(0.0, 0.03))))
        g = float(mix) * float(feedback) ** (k - 1)
        m = min(len(rep), len(y) - d)
        if m > 0:
            y[d:d + m] += g * rep[:m]
    nf = max(2, min(len(y) // 2, int(max(0.02, 0.35 * tail_s) * sr)))
    y[-nf:] *= 0.5 + 0.5 * np.cos(np.pi * (np.arange(nf) + 1) / nf)
    return _protect(y, float(np.max(np.abs(x))))


# --------------------------------------------------------------------------------------------
# générateurs
# --------------------------------------------------------------------------------------------
def impact_boom(seed: int = 0, intensity: float = 1.0, dur: float = 0.8) -> np.ndarray:
    """Gros impact cinéma : claquement large bande + corps grave qui descend (harmoniques 150–500 Hz
    explicites, saturées) + débris inharmoniques + queue de grondement réverbérée."""
    r = _rng(seed, "impact_boom")
    g = _gain(intensity)
    dur = float(np.clip(dur, 0.4, 1.2))
    n = int(dur * SR)
    t = np.arange(n) / SR
    # corps : glissement de hauteur f_start -> f_end
    f_end = r.uniform(74.0, 104.0)
    f = f_end * (1.0 + r.uniform(1.4, 2.4) * np.exp(-t / r.uniform(0.022, 0.045)))
    ph = 2 * np.pi * np.cumsum(f) / SR
    tau_b = r.uniform(0.15, 0.24)
    hw = [1.0, r.uniform(0.75, 1.0), r.uniform(0.55, 0.85), r.uniform(0.3, 0.55), r.uniform(0.15, 0.3)]
    # saturation AVANT l'enveloppe : la décroissance reste une vraie exponentielle (pas de plateau)
    body = sum(a * np.sin((h + 1) * ph + r.uniform(0, 2 * np.pi)) * np.exp(-t / (tau_b * 2.0 / (1 + 0.6 * h)))
               for h, a in enumerate(hw))
    body = _sat(body / 2.0, 1.6 + 1.6 * g) * np.exp(-t / tau_b)
    # débris / tôle : partiels inharmoniques amortis
    deb = np.zeros(n)
    for _ in range(int(r.integers(5, 9))):
        fk = r.uniform(170.0, 900.0)
        deb += r.uniform(0.12, 0.3) * np.sin(2 * np.pi * fk * t + r.uniform(0, 2 * np.pi)) * np.exp(-t / r.uniform(0.04, 0.17))
    # claquement d'attaque
    crack = _filt(_noise(r, n), "bp", (r.uniform(500, 900), r.uniform(4500, 6500))) * np.exp(-t / r.uniform(0.009, 0.018))
    crack /= np.max(np.abs(crack)) + 1e-12
    # queue : grondement (bande grave-médium lente + bande claire rapide), irrégulier
    dark = _filt(_noise(r, n), "bp", (150.0, r.uniform(700, 1100)))
    brig = _filt(_noise(r, n), "bp", (1000.0, 4200.0))
    dark /= np.std(dark) + 1e-12
    brig /= np.std(brig) + 1e-12
    wob = 1.0 + 0.45 * np.sin(2 * np.pi * r.uniform(9, 17) * t + r.uniform(0, 6.28)) * np.exp(-t / 0.3)
    tail = (dark * np.exp(-t / r.uniform(0.17, 0.27)) * wob + 0.5 * brig * np.exp(-t / r.uniform(0.045, 0.085)))
    tail *= 1.0 - np.exp(-t / 0.004)
    x = 1.0 * body + 0.45 * deb + (0.8 + 0.3 * g) * crack + 0.2 * tail
    # une touche de salle pour lier la queue
    ir = impulse_response(SR, r.uniform(0.3, 0.5), seed)
    x = x + 0.54 * signal.fftconvolve(x, ir, mode="full")[:n]
    # « coup de poing » : les 50 premières ms dominent, la queue reste 6 à 8 dB dessous
    x = x * (0.42 + 0.58 * np.exp(-t / r.uniform(0.05, 0.08)))
    x = _filt(x, "hp", 95.0, order=2)
    return _finish(x, intensity, 0.7, min(180.0, 1000 * dur * 0.3))


def braam(seed: int = 0, intensity: float = 1.0, dur: float = 0.7) -> np.ndarray:
    """« Braam » de bande-annonce : accord de puissance (fondamentale, quinte, octave) de dents de scie
    désaccordées, attaque franche et brillante puis filtre qui se referme, formant « cuivre »,
    battement rauque, saturation. Un seul accord tenu, hauteur tirée au hasard : aucune mélodie."""
    r = _rng(seed, "braam")
    g = _gain(intensity)
    dur = float(np.clip(dur, 0.35, 1.2))
    n = int(dur * SR)
    t = np.arange(n) / SR
    f0 = r.uniform(49.0, 69.0)  # hauteur continue, pas une note de gamme
    scoop = 1.0 - r.uniform(0.04, 0.09) * np.exp(-t / r.uniform(0.02, 0.04))  # le cuivre « monte » à sa note
    sag = 1.0 - r.uniform(0.0, 0.025) * (t / dur) ** 2
    fc0, fc1 = r.uniform(3600, 5200), r.uniform(900, 1500)
    tau_f = r.uniform(0.12, 0.25)
    ff = r.uniform(420.0, 760.0)  # formant du pavillon

    def weight(fi, idx):
        fc = fc1 + (fc0 - fc1) * np.exp(-t[idx] / tau_f)
        lp = 1.0 / np.sqrt(1.0 + (fi / fc) ** 6)
        form = 1.0 + 1.6 * np.exp(-0.5 * (np.log2(np.maximum(fi, 1.0) / ff) / 0.55) ** 2)
        tilt = np.sqrt(np.minimum(1.0, fi / 230.0))  # allège ce qu'un chat vocal ne transmet pas
        return lp * form * tilt

    x = np.zeros(n)
    for ratio, amp, nv in ((1.0, 1.0, 3), (1.5, 0.7, 3), (2.0, 0.8, 3)):
        for v in range(nv):
            cents = (v - 1) * r.uniform(9.0, 24.0) + r.uniform(-3, 3)
            fv = f0 * ratio * 2 ** (cents / 1200.0) * scoop * sag
            x += amp * _additive(fv, 6000.0, rolloff=1.0, phase0=r.uniform(0, 2 * np.pi), weight=weight)
    x /= np.max(np.abs(x)) + 1e-12
    # battement rauque (flatterzunge) qui s'installe après l'attaque
    fl = r.uniform(24.0, 37.0)
    growl = 1.0 - r.uniform(0.18, 0.32) * (1 - np.exp(-t / 0.08)) * (0.5 + 0.5 * np.sin(2 * np.pi * fl * t + r.uniform(0, 6.28)))
    # enveloppe : attaque franche, léger gonflement, relâchement
    att = 1.0 - np.exp(-t / 0.006)
    swell = 0.82 + 0.18 * np.sin(np.pi * np.clip(t / (dur * 0.9), 0, 1)) ** 2
    rel_t = r.uniform(0.13, 0.2)
    rel = np.clip((dur - t) / rel_t, 0.0, 1.0) ** 1.5
    x = x * growl * att * swell * rel
    x = _sat(x, 1.8 + 2.2 * g)
    # souffle d'attaque (bruit d'embouchure)
    puff = _filt(_noise(r, n), "bp", (700.0, 3800.0)) * np.exp(-t / 0.02)
    x = x + 0.12 * puff / (np.max(np.abs(puff)) + 1e-12)
    x = _filt(x, "hp", 110.0, order=2)
    return _finish(x, intensity, 1.0, 12.0)


def riser(seed: int = 0, intensity: float = 1.0, dur: float = 0.8) -> np.ndarray:
    """Montée de tension : bruit dans une bande qui grimpe (≈300 Hz → 5 kHz) + glissando de trois
    voix riches désaccordées, trémolo qui accélère, volume qui gonfle, puis ARRÊT NET (fondu 4 ms)."""
    r = _rng(seed, "riser")
    g = _gain(intensity)
    dur = float(np.clip(dur, 0.3, 2.0))
    n = int(dur * SR)
    t = np.arange(n) / SR
    u = t / dur
    # bruit dans une bande mobile : banc de filtres à pondération gaussienne
    f_lo, f_hi = r.uniform(250, 420), r.uniform(4200, 5800)
    curve = u ** r.uniform(1.2, 1.9)
    fc = f_lo * (f_hi / f_lo) ** curve
    centers = np.geomspace(220.0, 6500.0, 14)
    src = _noise(r, n)
    nz = np.zeros(n)
    bw = r.uniform(0.45, 0.7)
    for c in centers:
        b = _filt(src, "bp", (c / 1.19, c * 1.19))
        nz += b * np.exp(-0.5 * ((np.log2(c) - np.log2(fc)) / bw) ** 2)
    nz /= np.std(nz) + 1e-12
    # glissando
    g0, g1 = r.uniform(170, 260), r.uniform(720, 1150)
    fg = g0 * (g1 / g0) ** (u ** r.uniform(1.3, 2.0))
    gl = np.zeros(n)
    for v in range(3):
        det = 2 ** ((v - 1) * r.uniform(12, 30) / 1200.0)
        gl += _additive(fg * det, 5200.0, rolloff=1.15, phase0=r.uniform(0, 2 * np.pi))
    gl /= np.std(gl) + 1e-12
    # trémolo qui accélère
    tr0, tr1 = r.uniform(5, 8), r.uniform(18, 26)
    trem_ph = 2 * np.pi * np.cumsum(tr0 + (tr1 - tr0) * u ** 1.5) / SR
    trem = 1.0 - r.uniform(0.25, 0.45) * (0.5 + 0.5 * np.sin(trem_ph + r.uniform(0, 6.28)))
    env = (0.06 + 0.94 * u ** r.uniform(1.5, 2.4))
    x = (0.75 * nz + r.uniform(0.55, 0.85) * gl) * env * trem
    x = _sat(x / (np.max(np.abs(x)) + 1e-12), 1.0 + 1.0 * g)
    x = _filt(x, "hp", 150.0, order=2)
    return _finish(x, intensity, 30.0, 4.0)


_MEMBRANE = (1.0, 1.593, 2.136, 2.296, 2.653, 2.918, 3.156, 3.501)  # modes d'une membrane circulaire


def war_drum(seed: int = 0, intensity: float = 1.0, dur: float = 0.55, pitch: float = 1.0) -> np.ndarray:
    """Coup de gros tambour de guerre / taiko : modes de membrane circulaire dont la hauteur glisse
    vers le bas après la frappe, claquement de baguette, « peau » (bruit grave bref), fût en bois."""
    r = _rng(seed, "war_drum")
    g = _gain(intensity)
    dur = float(np.clip(dur, 0.25, 1.0))
    n = int(dur * SR)
    t = np.arange(n) / SR
    f0 = r.uniform(92.0, 118.0) * float(pitch)
    glide = 1.0 + r.uniform(0.22, 0.42) * g ** 0.5 * np.exp(-t / r.uniform(0.018, 0.04))
    tau0 = r.uniform(0.15, 0.25)
    # fondamentale (< 120 Hz, perdue en chat vocal) volontairement en retrait ; le corps est porté
    # par les modes 2 à 5 (≈ 140–300 Hz)
    amps = [0.5, r.uniform(1.0, 1.3), r.uniform(0.9, 1.2), r.uniform(0.5, 0.85), r.uniform(0.4, 0.65),
            r.uniform(0.25, 0.45), r.uniform(0.15, 0.3), r.uniform(0.1, 0.2)]
    x = np.zeros(n)
    for ratio, a in zip(_MEMBRANE, amps):
        ratio = ratio * (1.0 + r.uniform(-0.012, 0.012))
        ph = 2 * np.pi * np.cumsum(f0 * ratio * (1.0 + (glide - 1.0) / ratio ** 0.5)) / SR
        x += a * np.sin(ph + r.uniform(0, 0.6)) * np.exp(-t / (tau0 / ratio ** 1.1))
    x = _sat(x / 2.6, 1.3 + 1.4 * g)
    # fût : deux résonances de bois
    shell = np.zeros(n)
    for _ in range(2):
        shell += r.uniform(0.25, 0.45) * np.sin(2 * np.pi * r.uniform(290, 640) * t + r.uniform(0, 6.28)) * np.exp(-t / r.uniform(0.02, 0.05))
    stick = _filt(_noise(r, n), "bp", (r.uniform(800, 1300), r.uniform(3800, 5200))) * np.exp(-t / r.uniform(0.005, 0.011))
    stick /= np.max(np.abs(stick)) + 1e-12
    skin = _filt(_noise(r, n), "bp", (150.0, r.uniform(600, 900))) * np.exp(-t / r.uniform(0.028, 0.055))
    skin /= np.max(np.abs(skin)) + 1e-12
    x = x + 0.4 * shell + (0.4 + 0.25 * g) * stick + 0.45 * skin
    x = _filt(x, "hp", 120.0, order=2)
    return _finish(x, intensity, 0.6, min(120.0, 1000 * dur * 0.3))


def war_drum_roll(seed: int = 0, intensity: float = 1.0, hits: int | None = None,
                  gap_s: float | None = None) -> np.ndarray:
    """2 à 4 coups de tambour de guerre en crescendo, de plus en plus serrés ; le dernier résonne.
    Chaque coup a sa propre graine (peau, hauteur ±4 %). hits=None → tiré selon la graine."""
    r = _rng(seed, "war_drum_roll")
    hits = int(r.integers(2, 5)) if hits is None else int(np.clip(hits, 2, 4))
    gap = float(r.uniform(0.15, 0.21)) if gap_s is None else float(gap_s)
    accel = r.uniform(0.8, 0.97)
    onsets = [0.0]
    for k in range(hits - 1):
        onsets.append(onsets[-1] + gap * accel ** k * r.uniform(0.94, 1.06))
    last_dur = 0.55
    n = int((onsets[-1] + last_dur) * SR)
    x = np.zeros(n)
    base = int(r.integers(0, 2 ** 20))
    p0 = r.uniform(0.95, 1.05)
    for k, on in enumerate(onsets):
        lvl = 1.0 if k == hits - 1 else r.uniform(0.5, 0.72) + 0.12 * k / max(1, hits - 1)
        h = war_drum(seed=base + 7 * (k % 2), intensity=1.0,
                     dur=last_dur if k == hits - 1 else min(0.4, last_dur),
                     pitch=p0 * (1.0 + r.uniform(-0.04, 0.04)))
        i = int(on * SR)
        m = min(len(h), n - i)
        x[i:i + m] += lvl * h[:m].astype(np.float64)
    return _finish(x, intensity, 0.6, 120.0)


def tension_drone(seed: int = 0, intensity: float = 1.0, dur: float = 2.5) -> np.ndarray:
    """Nappe sombre qui bouge, à passer SOUS la voix : paires de dents de scie désaccordées
    (battements de 1,5 à 5 Hz), grappe dissonante (octave + demi-ton), filtre passe-bande mobile
    (≈280–1100 Hz), pulsation lente et souffle modulé. Rien de stationnaire. Durée libre (0,5–8 s)."""
    r = _rng(seed, "tension_drone")
    g = _gain(intensity)
    dur = float(np.clip(dur, 0.5, 8.0))
    n = int(dur * SR)
    t = np.arange(n) / SR
    root = r.uniform(72.0, 98.0)
    # filtre mobile : deux LFO incommensurables
    l1, l2 = r.uniform(0.45, 0.9), r.uniform(1.1, 1.9)
    p1, p2 = r.uniform(0, 6.28), r.uniform(0, 6.28)
    mod = 0.65 * np.sin(2 * np.pi * l1 * t + p1) + 0.35 * np.sin(2 * np.pi * l2 * t + p2)
    fc = np.exp(np.log(560.0) + 0.68 * mod)  # ≈ 280–1100 Hz
    width = r.uniform(0.75, 1.05)

    def weight(fi, idx):
        return np.exp(-0.5 * (np.log2(np.maximum(fi, 1.0) / fc[idx]) / width) ** 2) + 0.05

    x = np.zeros(n)
    cluster = 2.0 * 2 ** (r.choice([1.0, 1.0, 6.0]) / 12.0)  # demi-ton ou triton au-dessus de l'octave
    for ratio, amp in ((1.0, 0.9), (1.5, 0.6), (2.0, 0.8), (cluster, 0.55)):
        beat = r.uniform(1.5, 5.0)
        drift = 1.0 + 0.004 * np.sin(2 * np.pi * r.uniform(0.2, 0.6) * t + r.uniform(0, 6.28))
        for df in (-0.5 * beat, 0.5 * beat):
            fv = (root * ratio + df) * drift
            x += amp * _additive(fv, 3000.0, rolloff=0.9, phase0=r.uniform(0, 2 * np.pi), weight=weight)
    x /= np.std(x) + 1e-12
    # pulsation (cœur qui bat, 2,5–4,5 Hz) + houle lente
    pr = r.uniform(2.5, 4.5)
    pulse = 1.0 - r.uniform(0.3, 0.5) * (0.5 + 0.5 * np.sin(2 * np.pi * pr * t + r.uniform(0, 6.28))) ** 2
    swell = 0.8 + 0.2 * np.sin(2 * np.pi * r.uniform(0.25, 0.5) * t + r.uniform(0, 6.28))
    # souffle sombre modulé
    br = _filt(_noise(r, n), "bp", (300.0, 1600.0))
    br /= np.std(br) + 1e-12
    br *= 0.5 + 0.5 * np.sin(2 * np.pi * r.uniform(0.6, 1.4) * t + r.uniform(0, 6.28))
    x = (x + 0.16 * br) * pulse * swell
    x = _sat(x / (np.max(np.abs(x)) + 1e-12), 0.8 + 0.8 * g)
    x = _filt(x, "hp", 130.0, order=2)
    return _finish(x, intensity, min(120.0, 250 * dur), min(220.0, 300 * dur))


def sting_end(seed: int = 0, intensity: float = 1.0, dur: float = 0.7) -> np.ndarray:
    """Ponctuation finale : coup sec (tambour court + éclat métallique inharmonique + claquement)
    suivi d'une queue de grande salle, le tout <= 0,8 s."""
    r = _rng(seed, "sting_end")
    g = _gain(intensity)
    dur = float(np.clip(dur, 0.3, 0.8))
    n = int(dur * SR)
    t = np.arange(n) / SR
    f0 = r.uniform(92.0, 128.0)
    f = f0 * (1.0 + r.uniform(0.5, 1.0) * np.exp(-t / r.uniform(0.012, 0.025)))
    ph = 2 * np.pi * np.cumsum(f) / SR
    thump = np.sin(ph) + 0.8 * np.sin(2 * ph + 0.5) + 0.5 * np.sin(3 * ph + 1.1)
    thump = _sat(thump / 2.0, 1.5 + 1.5 * g) * np.exp(-t / r.uniform(0.06, 0.1))
    clang = np.zeros(n)
    base = r.uniform(310.0, 520.0)
    for k in range(int(r.integers(6, 10))):
        fk = base * r.uniform(1.0, 6.5) if k else base
        clang += r.uniform(0.2, 0.5) / (1 + 0.15 * k) * np.sin(2 * np.pi * fk * t + r.uniform(0, 6.28)) * np.exp(-t / r.uniform(0.05, 0.22) * (1 + fk / 3000.0))
    snap = _filt(_noise(r, n), "bp", (900.0, r.uniform(4500, 6200))) * np.exp(-t / r.uniform(0.006, 0.012))
    snap /= np.max(np.abs(snap)) + 1e-12
    hit = thump + 0.4 * clang + (0.7 + 0.25 * g) * snap
    hit = hit * (0.35 + 0.65 * np.exp(-t / r.uniform(0.035, 0.06)))  # le coup domine, l'éclat résonne dessous
    ir = impulse_response(SR, r.uniform(0.45, 0.7), seed + 101)
    wet = signal.fftconvolve(hit, ir, mode="full")[:n]
    x = hit + r.uniform(0.72, 1.07) * wet
    x = _filt(x, "hp", 100.0, order=2)
    return _finish(x, intensity, 0.6, min(200.0, 1000 * dur * 0.35))


SOUNDS = {
    "impact_boom": impact_boom,
    "braam": braam,
    "riser": riser,
    "war_drum": war_drum,
    "war_drum_roll": war_drum_roll,
    "tension_drone": tension_drone,
    "sting_end": sting_end,
}

INFO = {
    "impact_boom": {"role": "avant|apres", "dur_s": (0.6, 1.0),
                    "desc": "gros impact cinéma : claquement + corps grave saturé (harmoniques 150–500 Hz) + queue ; param dur (défaut 0,8)"},
    "braam": {"role": "avant|apres", "dur_s": (0.5, 0.9),
              "desc": "cuivre grave saturé de bande-annonce, accord de puissance désaccordé, sans mélodie ; param dur (défaut 0,7)"},
    "riser": {"role": "avant", "dur_s": (0.5, 1.0),
              "desc": "montée de tension (bruit en bande montante + glissando) qui s'arrête net ; enchaîner un impact ou la voix juste après ; param dur (défaut 0,8)"},
    "war_drum": {"role": "avant|apres", "dur_s": (0.4, 0.7),
                 "desc": "un coup de gros tambour / taiko (membrane, hauteur qui glisse) ; params dur (défaut 0,55), pitch"},
    "war_drum_roll": {"role": "avant", "dur_s": (0.65, 1.2),
                      "desc": "2 à 4 coups de tambour en crescendo qui se resserrent ; params hits (2–4, défaut selon graine), gap_s"},
    "tension_drone": {"role": "sous", "dur_s": (0.5, 8.0),
                      "desc": "nappe sombre mouvante (battements, filtre mobile 280–1100 Hz) à passer sous la voix ; param dur (défaut 2,5)"},
    "sting_end": {"role": "apres", "dur_s": (0.4, 0.8),
                  "desc": "ponctuation finale : coup sec + éclat métallique + queue de salle ; param dur (défaut 0,7, max 0,8)"},
}

PROCESSORS = {"reverb_tail": reverb_tail, "echo": echo}
PROCESSORS_INFO = {
    "reverb_tail": "reverb_tail(x, sr, size=0.6, seed=0, mix=0.5, tail_s=None, duck=0.6) : grande réverbération "
                   "(RI procédurale), rallonge de tail_s (défaut min(RT60, 1,2 s))",
    "echo": "echo(x, sr, delay_s=0.24, feedback=0.5, repeats=3, mix=0.6, damp=0.5, seed=0, tail_s=None, send_last_s=None, whole=False) : "
            "écho dramatique qui s'assombrit, par défaut sur la fin de la réplique seulement ; rallonge de repeats*delay_s+0,05 s (max 1,2 s)",
}


# --------------------------------------------------------------------------------------------
# mesures (numpy seul) — utilisées par la démo, les tests et la doc
# --------------------------------------------------------------------------------------------
def band_share(x: np.ndarray, sr: int = SR, lo: float = BAND[0], hi: float = BAND[1]) -> float:
    """Part de l'énergie spectrale entre lo et hi (0–1)."""
    x = np.asarray(x, dtype=np.float64)
    p = np.abs(np.fft.rfft(x)) ** 2
    f = np.fft.rfftfreq(len(x), 1.0 / sr)
    tot = float(np.sum(p)) + 1e-30
    return float(np.sum(p[(f >= lo) & (f <= hi)]) / tot)


def envelope(x: np.ndarray, sr: int = SR, ms: float = 5.0) -> np.ndarray:
    """Enveloppe RMS glissante (fenêtre ms), une valeur par échantillon."""
    x = np.asarray(x, dtype=np.float64)
    k = max(1, int(sr * ms / 1000.0))
    c = np.cumsum(np.concatenate([[0.0], x ** 2]))
    half = k // 2
    i0 = np.clip(np.arange(len(x)) - half, 0, len(x))
    i1 = np.clip(np.arange(len(x)) + half + 1, 0, len(x))
    return np.sqrt((c[i1] - c[i0]) / np.maximum(i1 - i0, 1))


def peak_envelope(x: np.ndarray, sr: int = SR, ms: float = 20.0) -> np.ndarray:
    """Enveloppe de crête : max de |x| sur une fenêtre glissante centrée de `ms` (insensible à la
    période des graves, contrairement à un RMS court)."""
    from ._sp import maximum_filter1d
    return maximum_filter1d(np.abs(np.asarray(x, dtype=np.float64)), size=max(1, int(sr * ms / 1000.0)), mode="constant")


def measure(x: np.ndarray, sr: int = SR) -> dict:
    """Mesures objectives d'un son : durée, crête, continu, attaque, décroissance, bandes.

    attack_10_90_ms : du premier échantillon >= 10 % de la crête au premier >= 90 % de la crête.
    decay_m20dB_ms  : de la crête au dernier instant où l'enveloppe de crête (20 ms) dépasse −20 dB.
    """
    x = np.asarray(x, dtype=np.float64)
    ax = np.abs(x)
    pk = float(np.max(ax)) + 1e-30
    i10 = int(np.argmax(ax >= 0.1 * pk))
    i90 = int(np.argmax(ax >= 0.9 * pk))
    ipk = int(np.argmax(ax))
    env = peak_envelope(x, sr, 20.0)
    above = np.nonzero(env >= 0.1 * pk)[0]
    p = np.abs(np.fft.rfft(x)) ** 2
    f = np.fft.rfftfreq(len(x), 1.0 / sr)
    tot = float(np.sum(p)) + 1e-30
    k = max(1, int(0.02 * sr))
    return {
        "dur_s": round(len(x) / sr, 4),
        "peak": round(float(np.max(ax)), 4),
        "rms_db": round(float(20 * np.log10(np.sqrt(np.mean(x ** 2)) + 1e-12)), 2),
        "dc": float(np.mean(x)),
        "first_abs": float(ax[0]), "last_abs": float(ax[-1]),
        "max_step": round(float(np.max(np.abs(np.diff(x)))), 4),
        "t_peak_s": round(ipk / sr, 4),
        "attack_10_90_ms": round(1000.0 * (i90 - i10) / sr, 2),
        "attack_10_50_ms": round(1000.0 * (int(np.argmax(ax >= 0.5 * pk)) - i10) / sr, 2),
        "decay_m20dB_ms": round(1000.0 * max(0, int(above[-1]) - ipk) / sr, 1),
        "end_level_db": round(float(20 * np.log10(np.sqrt(np.mean(x[-k:] ** 2)) / (np.sqrt(np.mean(x ** 2)) + 1e-12) + 1e-12)), 1),
        "share_150_7000": round(float(np.sum(p[(f >= 150) & (f <= 7000)]) / tot), 4),
        "share_lt120": round(float(np.sum(p[f < 120]) / tot), 4),
        "share_120_150": round(float(np.sum(p[(f >= 120) & (f < 150)]) / tot), 4),
        "share_gt7000": round(float(np.sum(p[f > 7000]) / tot), 4),
        "share_150_1000": round(float(np.sum(p[(f >= 150) & (f <= 1000)]) / tot), 4),
        "centroid_hz": round(float(np.sum(f * p) / tot), 1),
        "nan": bool(not np.all(np.isfinite(x))),
    }
