"""voicefx.py — traitement « dramatique » de la VOIX d'équipage (interface VOICE_FX de DRAMA.md).

100 % procédural (numpy + scipy), aucun échantillon externe, déterministe pour (entrée, amount, seed).

    from wt_soundboard.fx.voicefx import VOICE_FX, chain
    y = VOICE_FX["urgency"](x, sr, amount=0.5, seed=0)          # même sr, float32 mono
    y = chain(x, sr, [("intercom", 0.5), ("urgency", 0.4)], seed=3)

Effets : urgency, intercom, commander, doubled, megaphone, shellshock.
Convention de sortie (tous) : même fréquence d'échantillonnage, float32, sonie (pondération K, tranches
actives) égale à celle de l'entrée, crête <= max(crête d'entrée, 0,5) et jamais > 0,98, aucun NaN.
`amount` (0-1) dose l'effet ; amount <= 0 rend l'entrée (copie float32). `seed` choisit une variante
(résonances, désaccords, retards, fréquence du tintement) : même graine -> même sortie au bit près.

Durée : `urgency` raccourcit (débit +3 à +8 %), `megaphone` ajoute une queue d'écho (<= 0,30 s),
`doubled` ajoute <= 0,03 s, les autres gardent la durée. Voir INFO.

Portage de drama/voicefx.py : mêmes échantillons, scipy chargé au premier appel, aucune écriture de fichier.
"""
from __future__ import annotations

import math
from fractions import Fraction

import numpy as np
from ._sp import signal
from ._sp import minimum_filter1d, uniform_filter1d

__all__ = ["VOICE_FX", "INFO", "chain", "urgency", "intercom", "commander", "doubled", "megaphone",
           "shellshock", "pitch_time", "f0_track", "loudness_db"]

WORK_DB = -20.0        # niveau interne (sonie K) auquel les seuils de compression/saturation sont réglés
PEAK_MAX = 0.98


# ----------------------------------------------------------------------------- utilitaires
def _lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def _amt(amount) -> float:
    try:
        a = float(amount)
    except (TypeError, ValueError):
        a = 0.0
    if not math.isfinite(a):
        a = 0.0
    return min(1.0, max(0.0, a))


def _rng(seed: int, salt: int) -> np.random.Generator:
    return np.random.default_rng([int(seed) & 0x7FFFFFFF, int(salt)])


def _prep(x) -> np.ndarray:
    x = np.asarray(x, dtype=np.float64)
    if x.ndim > 1:
        x = x.mean(axis=1)
    return np.nan_to_num(x, nan=0.0, posinf=0.0, neginf=0.0)


def _sos(x: np.ndarray, sos) -> np.ndarray:
    return signal.sosfilt(sos, x)


def _hp(x, fc, sr, order=2):
    fc = min(fc, 0.45 * sr)
    return _sos(x, signal.butter(order, fc, "highpass", fs=sr, output="sos"))


def _lp(x, fc, sr, order=2):
    if fc >= 0.48 * sr:
        return x
    return _sos(x, signal.butter(order, fc, "lowpass", fs=sr, output="sos"))


def _peak(x, fc, gain_db, q, sr):
    """Filtre en cloche (RBJ)."""
    if abs(gain_db) < 1e-3 or fc >= 0.47 * sr:
        return x
    A = 10 ** (gain_db / 40)
    w = 2 * math.pi * fc / sr
    al = math.sin(w) / (2 * q)
    b = np.array([1 + al * A, -2 * math.cos(w), 1 - al * A])
    a = np.array([1 + al / A, -2 * math.cos(w), 1 - al / A])
    return signal.lfilter(b / a[0], a / a[0], x)


def _shelf(x, fc, gain_db, kind, sr):
    """Plateau grave ("low") ou aigu ("high") (RBJ, pente 1)."""
    if abs(gain_db) < 1e-3 or fc >= 0.47 * sr:
        return x
    A = 10 ** (gain_db / 40)
    w = 2 * math.pi * fc / sr
    c, s = math.cos(w), math.sin(w) / 2 * math.sqrt(2.0)
    r = 2 * math.sqrt(A) * s
    if kind == "low":
        b = [A * ((A + 1) - (A - 1) * c + r), 2 * A * ((A - 1) - (A + 1) * c), A * ((A + 1) - (A - 1) * c - r)]
        a = [(A + 1) + (A - 1) * c + r, -2 * ((A - 1) + (A + 1) * c), (A + 1) + (A - 1) * c - r]
    else:
        b = [A * ((A + 1) + (A - 1) * c + r), -2 * A * ((A - 1) + (A + 1) * c), A * ((A + 1) + (A - 1) * c - r)]
        a = [(A + 1) - (A - 1) * c + r, 2 * ((A - 1) - (A + 1) * c), (A + 1) - (A - 1) * c - r]
    return signal.lfilter(np.array(b) / a[0], np.array(a) / a[0], x)


def _k_weight(x: np.ndarray, sr: int) -> np.ndarray:
    """Pondération K approchée (BS.1770) : plateau aigu +4 dB vers 1,7 kHz puis passe-haut 38 Hz."""
    y = _shelf(x, 1680.0, 4.0, "high", sr)
    return _sos(y, signal.butter(2, 38.0, "highpass", fs=sr, output="sos"))


def loudness_db(x: np.ndarray, sr: int) -> float:
    """Sonie pondérée K des tranches actives (blocs de 50 ms à moins de 30 dB du bloc le plus fort),
    en dB re pleine échelle. Sert à rendre chaque effet neutre en niveau. -120 si silence."""
    x = np.asarray(x, dtype=np.float64)
    if len(x) < 8:
        return -120.0
    y = _k_weight(x, sr)
    n = max(8, int(0.05 * sr))
    if len(y) < n:
        ms = np.array([np.mean(y ** 2)])
    else:
        hop = max(1, n // 2)
        idx = np.arange(0, len(y) - n + 1, hop)
        cs = np.concatenate([[0.0], np.cumsum(y ** 2)])
        ms = (cs[idx + n] - cs[idx]) / n
    top = ms.max()
    if top <= 1e-14:
        return -120.0
    act = ms[ms >= top * 1e-3]
    return 10 * math.log10(float(act.mean()))


def _to_level(x: np.ndarray, sr: int, target_db: float) -> np.ndarray:
    l = loudness_db(x, sr)
    if l <= -110.0:
        return x
    return x * 10 ** ((target_db - l) / 20)


def _envelope_follow(lvl_target: np.ndarray, attack: float, release: float, fs: float) -> np.ndarray:
    """Lissage attaque/relâchement d'une réduction de gain (dB >= 0) échantillonnée à `fs`."""
    ca = math.exp(-1 / max(1e-6, attack * fs))
    cr = math.exp(-1 / max(1e-6, release * fs))
    out = np.empty_like(lvl_target)
    g = 0.0
    for i, v in enumerate(lvl_target):
        c = ca if v > g else cr
        g = c * g + (1 - c) * v
        out[i] = g
    return out


def _compress(x: np.ndarray, sr: int, thresh_db: float, ratio: float, attack: float = 0.003,
              release: float = 0.08, knee_db: float = 6.0, makeup: bool = False) -> np.ndarray:
    """Compresseur à genou doux ; gain calculé sur une enveloppe crête décimée puis interpolé."""
    if ratio <= 1.0 or len(x) < 64:
        return x
    dec = max(1, int(sr // 5500))
    n = len(x) // dec * dec
    env = np.abs(x[:n]).reshape(-1, dec).max(axis=1)
    lvl = 20 * np.log10(np.maximum(env, 1e-9))
    over = lvl - thresh_db
    k = 1 - 1 / ratio
    gr = np.where(over <= -knee_db / 2, 0.0,
                  np.where(over >= knee_db / 2, over * k, k * (over + knee_db / 2) ** 2 / (2 * knee_db)))
    g = _envelope_follow(gr, attack, release, sr / dec)
    t = (np.arange(len(g)) + 0.5) * dec
    gain_db = np.interp(np.arange(len(x)), t, g)
    y = x * 10 ** (-gain_db / 20)
    if makeup:
        y = y * 10 ** (float(np.mean(gain_db)) / 20)
    return y


def _saturate(x: np.ndarray, drive: float, asym: float = 0.0) -> np.ndarray:
    """Saturation douce tanh (gain unité aux petits niveaux). `asym` ajoute des harmoniques paires."""
    if drive <= 1e-6:
        return x
    if asym:
        y = (np.tanh(drive * (x + asym)) - math.tanh(drive * asym)) / drive
        return y / max(1e-6, 1 - math.tanh(drive * asym) ** 2)
    return np.tanh(drive * x) / drive


def _limit(x: np.ndarray, ceiling: float, sr: int) -> np.ndarray:
    """Limiteur à anticipation (3 ms) : aucun échantillon ne dépasse `ceiling` (garanti)."""
    a = np.abs(x)
    if len(x) == 0 or a.max() <= ceiling:
        return x
    need = np.minimum(1.0, ceiling / np.maximum(a, 1e-12))
    L = max(2, int(0.003 * sr))
    g = minimum_filter1d(need, size=2 * L + 1, mode="nearest")
    g = uniform_filter1d(g, size=L, mode="nearest")
    return x * np.minimum(g, need)


def _fade_edges(x: np.ndarray, sr: int, t_in: float = 0.003, t_out: float = 0.008) -> np.ndarray:
    n = len(x)
    a, b = min(n // 2, int(t_in * sr)), min(n // 2, int(t_out * sr))
    if a > 1:
        x[:a] *= np.sin(np.linspace(0, math.pi / 2, a)) ** 2
    if b > 1:
        x[-b:] *= np.cos(np.linspace(0, math.pi / 2, b)) ** 2
    return x


def _finish(y: np.ndarray, x_ref: np.ndarray, sr: int) -> np.ndarray:
    """Sortie commune : pas de continu, sonie = celle de l'entrée, crête bornée, float32, pas de NaN."""
    y = np.nan_to_num(np.asarray(y, dtype=np.float64), nan=0.0, posinf=0.0, neginf=0.0)
    if len(y) == 0:
        return y.astype(np.float32)
    if len(y) > 64:                                             # continu (saturation asymétrique) : passe-haut
        y = signal.sosfiltfilt(signal.butter(2, 30.0, "highpass", fs=sr, output="sos"), y,   # 30 Hz, phase nulle
                               padlen=min(len(y) - 1, int(0.05 * sr)))
    lin, lout = loudness_db(x_ref, sr), loudness_db(y, sr)
    if lin > -110.0 and lout > -110.0:
        y = y * 10 ** ((lin - lout) / 20)
    pk_in = float(np.max(np.abs(x_ref))) if len(x_ref) else 0.0
    ceiling = min(PEAK_MAX, max(pk_in, 0.5))
    y = _limit(y, ceiling, sr)
    y = np.clip(y, -ceiling, ceiling)
    return y.astype(np.float32)


# ----------------------------------------------------------------------------- hauteur / débit / formants
def _resample_ratio(x: np.ndarray, ratio: float, max_den: int = 400) -> np.ndarray:
    """Relit `x` `ratio` fois plus vite (durée / ratio, hauteur et formants x ratio). Polyphase."""
    if abs(ratio - 1.0) < 1e-5 or len(x) < 16:
        return x
    fr = Fraction(1.0 / ratio).limit_denominator(max_den)
    return signal.resample_poly(x, fr.numerator, fr.denominator)


def _wsola(x: np.ndarray, sr: int, alpha: float) -> np.ndarray:
    """Étirement temporel WSOLA : durée x alpha, hauteur et formants inchangés.
    Fenêtre de Hann 40 ms, recouvrement 50 %, recherche +-10 ms par corrélation normalisée."""
    if abs(alpha - 1.0) < 2e-3 or len(x) < int(0.12 * sr):
        return x
    N = int(0.040 * sr) // 2 * 2
    Hs = N // 2
    tol = int(0.010 * sr)
    win = signal.get_window("hann", N, fftbins=True)
    n_out = int(round(len(x) * alpha))
    nfr = int(math.ceil(n_out / Hs)) + 1
    xp = np.concatenate([np.zeros(tol + N), x, np.zeros(2 * N + 2 * tol)])
    off = tol + N
    out = np.zeros(nfr * Hs + N)
    prev = None                                   # position (dans xp) du segment précédent
    for k in range(nfr):
        ideal = off + int(round(k * Hs / alpha)) - Hs      # centre la fenêtre : la trame k=0 commence à -Hs
        ideal = min(max(ideal, tol), len(xp) - N - tol - 1)
        if prev is None:
            pos = ideal
        else:
            nat = prev + Hs                         # suite naturelle du segment précédent
            if nat + N > len(xp):
                pos = ideal
            elif abs(nat - ideal) <= 1:
                pos = nat
            else:
                tgt = xp[nat:nat + N]
                seg = xp[ideal - tol: ideal + tol + N]
                cc = np.correlate(seg, tgt, mode="valid")              # 2*tol+1 valeurs
                e = np.concatenate([[0.0], np.cumsum(seg ** 2)])
                en = np.sqrt(np.maximum(e[N:] - e[:-N], 1e-12))
                pos = ideal - tol + int(np.argmax(cc / en))
        out[k * Hs: k * Hs + N] += win * xp[pos: pos + N]
        prev = pos
    return out[Hs: Hs + n_out]


def _spectral_envelope_warp(y: np.ndarray, sr: int, warp: float) -> np.ndarray:
    """Déplace l'enveloppe spectrale (formants) de `y` d'un facteur 1/warp sans toucher aux harmoniques :
    E_voulue(f) = E_actuelle(f * warp). Enveloppe = lissage cepstral trame par trame (quéfrence < 0,9 ms)."""
    nfft = 1024 if sr >= 32000 else 512
    # Correction du portage : un son plus court qu'une trame d'analyse (23 ms) est rendu tel quel.
    # L'original ne s'arrêtait que sous 256 échantillons et plantait entre 256 et nfft (stft impossible).
    if abs(warp - 1.0) < 1e-4 or len(y) < nfft:
        return y
    hop = nfft // 4
    _, _, Z = signal.stft(y, fs=sr, nperseg=nfft, noverlap=nfft - hop, window="hann", padded=True)
    logm = np.log(np.maximum(np.abs(Z), 1e-7))
    cep = np.fft.irfft(logm, axis=0)
    nc = max(8, int(round(0.0009 * sr)))
    lift = np.zeros(cep.shape[0])
    lift[:nc] = 1.0
    lift[-nc + 1:] = 1.0
    env = np.fft.rfft(cep * lift[:, None], axis=0).real
    bins = np.arange(env.shape[0])
    src = np.clip(bins * warp, 0, env.shape[0] - 1)
    i0 = np.floor(src).astype(int)
    i1 = np.minimum(i0 + 1, env.shape[0] - 1)
    w = (src - i0)[:, None]
    env_t = env[i0] * (1 - w) + env[i1] * w
    lim = math.log(10) * 9 / 20                                   # correction bornée à +-9 dB
    g = np.clip(env_t - env, -lim, lim)
    g[bins * warp > env.shape[0] - 1] = 0.0                      # hors bande : ne rien inventer
    _, out = signal.istft(Z * np.exp(g), fs=sr, nperseg=nfft, noverlap=nfft - hop, window="hann")
    out = out[: len(y)]
    if len(out) < len(y):
        out = np.concatenate([out, np.zeros(len(y) - len(out))])
    return out


def pitch_time(x: np.ndarray, sr: int, pitch: float = 1.0, tempo: float = 1.0, formant: float = 1.0) -> np.ndarray:
    """Réglage indépendant : hauteur x `pitch`, débit x `tempo` (durée / tempo), formants x `formant`.
    1) rééchantillonnage (hauteur, formants et débit x pitch) ; 2) WSOLA pour ramener la durée à
    len/tempo ; 3) enveloppe spectrale redéplacée de pitch vers `formant` (cepstre)."""
    x = np.asarray(x, dtype=np.float64)
    if len(x) < 64:
        return x
    y = _resample_ratio(x, pitch)
    n_target = max(16, int(round(len(x) / tempo)))
    y = _wsola(y, sr, n_target / max(1, len(y)))
    y = _spectral_envelope_warp(y, sr, pitch / formant)
    return y


def f0_track(x: np.ndarray, sr: int, fmin: float = 60.0, fmax: float = 400.0) -> np.ndarray:
    """F0 (Hz) des trames voisées, par autocorrélation normalisée (trames 40 ms, pas 10 ms).
    Outil de MESURE (tests, doc) ; non utilisé par les effets."""
    x = np.asarray(x, dtype=np.float64)
    x = _lp(_hp(x, 50.0, sr), 1000.0, sr, 4)
    N, H = int(0.04 * sr), int(0.01 * sr)
    lo, hi = int(sr / fmax), int(sr / fmin)
    if len(x) < N + hi:
        return np.zeros(0)
    rms_all = math.sqrt(float(np.mean(x ** 2))) + 1e-12
    out = []
    for s in range(0, len(x) - N - hi, H):
        fr = x[s:s + N]
        if math.sqrt(float(np.mean(fr ** 2))) < 0.3 * rms_all:
            continue
        seg = x[s:s + N + hi]
        ac = np.correlate(seg, fr, mode="valid")                 # décalages 0..hi
        e = np.concatenate([[0.0], np.cumsum(seg ** 2)])
        en = np.sqrt(np.maximum((e[N:] - e[:-N]) * float(np.sum(fr ** 2)), 1e-18))
        nac = ac / en
        k = lo + int(np.argmax(nac[lo:hi + 1]))
        if nac[k] < 0.6:
            continue
        # préfère la plus petite période presque aussi bonne (évite l'erreur d'octave basse)
        cand = np.where(nac[lo:hi + 1] > 0.92 * nac[k])[0]
        if len(cand):
            k0 = lo + int(cand[0])
            while k0 + 1 <= hi and nac[k0 + 1] > nac[k0]:
                k0 += 1
            k = k0
        if 1 <= k < len(nac) - 1:                                # interpolation parabolique
            a, b, c = nac[k - 1], nac[k], nac[k + 1]
            d = a - 2 * b + c
            k = k + (0.5 * (a - c) / d if abs(d) > 1e-12 else 0.0)
        out.append(sr / k)
    return np.array(out)


# ----------------------------------------------------------------------------- effets
def urgency(x: np.ndarray, sr: int, amount: float = 0.5, seed: int = 0) -> np.ndarray:
    """Effort vocal. Hauteur +0,5 -> +1,5 demi-ton (formants laissés en place), débit +3 -> +8 %,
    pente spectrale redressée (cloche 2,4 kHz +2 -> +6 dB, grave < 180 Hz -1 -> -3 dB), attaques de
    syllabes accentuées, compression 3:1 -> 6:1 rapide, plateau aigu -2 -> -5 dB au-dessus de 5,5 kHz
    (retient les sifflantes que la compression remonte), saturation douce en parallèle (300 Hz-5 kHz)."""
    a = _amt(amount)
    x0 = _prep(x)
    if a <= 0 or len(x0) < 64:
        return x0.astype(np.float32)
    r = _rng(seed, 11)
    semis = _lerp(0.5, 1.5, a)
    tempo = _lerp(1.03, 1.08, a)
    y = pitch_time(x0, sr, pitch=2 ** (semis / 12), tempo=tempo, formant=1.0)
    y = _to_level(y, sr, WORK_DB)
    fpk = 2400.0 * (1 + 0.06 * (r.random() - 0.5))            # variante par graine : +-3 %
    y = _peak(y, fpk, _lerp(2.0, 6.0, a), 0.7, sr)
    y = _shelf(y, 180.0, -_lerp(1.0, 3.0, a), "low", sr)
    # accent des attaques : enveloppe rapide / enveloppe lente
    env = np.abs(y)
    fast = uniform_filter1d(env, size=max(3, int(0.004 * sr)), mode="nearest")
    c = math.exp(-1 / (0.050 * sr))
    slow = signal.lfilter([1 - c], [1, -c], env)
    g = np.clip(20 * np.log10((fast + 1e-5) / (slow + 1e-5)), 0.0, 9.0) / 9.0 * _lerp(1.0, 3.5, a)
    y = y * 10 ** (uniform_filter1d(g, size=max(3, int(0.006 * sr)), mode="nearest") / 20)
    y = _to_level(y, sr, WORK_DB)
    y = _compress(y, sr, thresh_db=-30.0, ratio=_lerp(3.0, 6.0, a), attack=0.002, release=0.045)
    y = _shelf(y, 5500.0, -_lerp(2.0, 5.0, a), "high", sr)     # la compression remonte les sifflantes : on les retient
    y = _to_level(y, sr, WORK_DB)
    drive = _lerp(1.5, 4.0, a)
    wet = _lerp(0.15, 0.45, a)
    hi = _hp(y, 300.0, sr)
    sat = _lp(_saturate(hi, drive, asym=0.05), 5000.0, sr, 2)   # le grain naît entre 300 Hz et 5 kHz
    y = y + wet * (sat - _lp(hi, 5000.0, sr, 2))
    return _finish(_fade_edges(y, sr), x0, sr)


def _resonances(y, sr, freqs, gains, qs):
    for f, g, q in zip(freqs, gains, qs):
        y = _peak(y, f, g, q, sr)
    return y


def intercom(x: np.ndarray, sr: int, amount: float = 0.5, seed: int = 0) -> np.ndarray:
    """Interphone de char / laryngophone. Passe-bande (150-6000 Hz à amount 0 -> 300-3400 Hz dès 0,6),
    résonances de capsule (~1,0 et ~2,6 kHz, +2 -> +7 dB) et creux nasal (~500 Hz), compression en
    deux temps (nivellement rapide 2:1 -> 5:1 puis étage lent 1,3:1 -> 2,5:1, relâchement 0,15 -> 0,30 s
    = léger pompage), saturation asymétrique. Pas de souffle ajouté (le réducteur de bruit
    du chat vocal le mangerait)."""
    a = _amt(amount)
    x0 = _prep(x)
    if a <= 0 or len(x0) < 64:
        return x0.astype(np.float32)
    r = _rng(seed, 23)
    jit = 1 + 0.10 * (r.random(3) - 0.5)                       # résonances +-5 % selon la graine
    b = min(1.0, a / 0.6)
    lo, hi = _lerp(150.0, 300.0, b), _lerp(6000.0, 3400.0, b)
    y = _to_level(x0, sr, WORK_DB)
    y = _hp(y, lo, sr, 2 + (a > 0.5))
    y = _lp(y, hi, sr, 4)
    gdb = _lerp(2.0, 7.0, a)
    y = _resonances(y, sr, [1000.0 * jit[0], 2600.0 * jit[1], 520.0 * jit[2]],
                    [gdb, 0.8 * gdb, -0.5 * gdb], [2.2, 2.8, 1.6])
    y = _to_level(y, sr, WORK_DB)
    y = _compress(y, sr, thresh_db=-30.0, ratio=_lerp(2.0, 5.0, a), attack=0.003, release=0.05)   # nivelle
    y = _to_level(y, sr, WORK_DB)
    y = _compress(y, sr, thresh_db=-16.0, ratio=_lerp(1.3, 2.5, a), attack=0.010,                 # pompe
                  release=_lerp(0.15, 0.30, a), knee_db=6.0)
    y = _to_level(y, sr, WORK_DB)
    y = _saturate(y, _lerp(1.0, 5.0, a), asym=_lerp(0.02, 0.08, a))
    y = _lp(_hp(y, lo, sr, 2), hi, sr, 2)                       # la saturation ne sort pas de la bande
    return _finish(_fade_edges(y, sr), x0, sr)


def commander(x: np.ndarray, sr: int, amount: float = 0.5, seed: int = 0) -> np.ndarray:
    """Voix « chef de char » : hauteur -1 -> -2 demi-tons, formants abaissés de 1 -> 4 % (conduit vocal
    plus long), débit INCHANGÉ ; corps +1,5 -> +5 dB vers 220 Hz, présence +1 -> +3 dB vers 3 kHz,
    compression douce 2:1 -> 3:1."""
    a = _amt(amount)
    x0 = _prep(x)
    if a <= 0 or len(x0) < 64:
        return x0.astype(np.float32)
    r = _rng(seed, 37)
    semis = -_lerp(1.0, 2.0, a)
    formant = 1.0 - _lerp(0.01, 0.04, a)
    y = pitch_time(x0, sr, pitch=2 ** (semis / 12), tempo=1.0, formant=formant)
    y = _to_level(y, sr, WORK_DB)
    fbody = 220.0 * (1 + 0.16 * (r.random() - 0.5))            # 202-238 Hz selon la graine
    y = _peak(y, fbody, _lerp(1.5, 5.0, a), 0.9, sr)
    y = _peak(y, 3000.0, _lerp(1.0, 3.0, a), 0.8, sr)
    y = _hp(y, 70.0, sr, 2)
    y = _to_level(y, sr, WORK_DB)
    y = _compress(y, sr, thresh_db=-24.0, ratio=_lerp(2.0, 3.0, a), attack=0.006, release=0.12)
    y = _saturate(_to_level(y, sr, WORK_DB), _lerp(0.3, 1.2, a))
    return _finish(_fade_edges(y, sr), x0, sr)


def doubled(x: np.ndarray, sr: int, amount: float = 0.5, seed: int = 0) -> np.ndarray:
    """Doublage serré : la voix + 2 copies (3 au-dessus de amount 0,6), chacune désaccordée de
    +-4 à +-12 cents par relecture légèrement plus rapide/lente, donc avec un retard qui GLISSE à
    l'intérieur de 10-25 ms (pas de peigne fixe = pas de timbre « robot »). Copies à -9 -> -3 dB."""
    a = _amt(amount)
    x0 = _prep(x)
    if a <= 0 or len(x0) < 64:
        return x0.astype(np.float32)
    r = _rng(seed, 41)
    dur = len(x0) / sr
    ncopies = 3 if a > 0.6 else 2
    lvl = 10 ** (_lerp(-9.0, -3.0, a) / 20)
    signs = [1, -1, 1]
    if r.random() < 0.5:
        signs = [-s for s in signs]
    pad = int(0.030 * sr)
    out = np.concatenate([x0, np.zeros(pad)])
    n = len(out)
    for i in range(ncopies):
        cents = float(r.uniform(5.0, 12.0)) * _lerp(0.8, 1.0, a)
        drift_max = float(r.uniform(0.008, 0.013))             # le retard parcourt au plus 8-13 ms
        cents = min(cents, 1200 * math.log2(1 + drift_max / max(dur, 0.2)))
        ratio = 2 ** (signs[i] * cents / 1200)
        c = _resample_ratio(x0, ratio, max_den=1500)
        drift = abs(len(c) - len(x0)) / sr
        if signs[i] > 0:                                         # copie plus rapide : part tard, rattrape
            d0 = min(0.025, 0.011 + drift + float(r.uniform(0.0, 0.002)))
        else:                                                    # copie plus lente : part tôt, s'éloigne
            d0 = max(0.010, 0.024 - drift - float(r.uniform(0.0, 0.002)))
        c = _peak(c, float(r.uniform(700.0, 2500.0)), float(r.uniform(-2.0, 2.0)), 1.0, sr)  # timbre un peu autre
        k = int(round(d0 * sr))
        m = min(len(c), n - k)
        g = lvl * (0.85 if i == 2 else 1.0)
        out[k:k + m] += g * c[:m]
    return _finish(_fade_edges(out, sr), x0, sr)


def megaphone(x: np.ndarray, sr: int, amount: float = 0.5, seed: int = 0, echo: float = 1.0,
              duck_db: float = 10.0) -> np.ndarray:
    """Porte-voix / haut-parleur extérieur : bande étroite (250-5000 Hz à amount 0 -> 500-3000 Hz dès
    0,7), résonances de pavillon (~1,2 et ~2,3 kHz, +3 -> +9 dB), saturation, puis UN écho de rappel
    (90-140 ms, -18 -> -10 dB, assombri) et sa répétition (-10 dB de plus). Queue ajoutée <= 0,30 s."""
    a = _amt(amount)
    x0 = _prep(x)
    if a <= 0 or len(x0) < 64:
        return x0.astype(np.float32)
    r = _rng(seed, 53)
    jit = 1 + 0.12 * (r.random(2) - 0.5)
    b = min(1.0, a / 0.7)
    lo, hi = _lerp(250.0, 500.0, b), _lerp(5000.0, 3000.0, b)
    y = _to_level(x0, sr, WORK_DB)
    y = _lp(_hp(y, lo, sr, 4), hi, sr, 4)
    gdb = _lerp(3.0, 9.0, a)
    y = _resonances(y, sr, [1200.0 * jit[0], 2300.0 * jit[1]], [gdb, 0.7 * gdb], [3.0, 3.5])
    y = _to_level(y, sr, WORK_DB)
    y = _compress(y, sr, thresh_db=-30.0, ratio=_lerp(2.5, 5.0, a), attack=0.003, release=0.06)
    y = _to_level(y, sr, WORK_DB)
    y = _saturate(y, _lerp(1.5, 6.0, a), asym=0.04)
    y = _lp(_hp(y, lo, sr, 2), hi, sr, 2)
    # écho de rappel (façade / place d'armes) : retard choisi par la graine
    d = float(r.uniform(0.090, 0.140))
    k = int(d * sr)
    tail = min(int(0.30 * sr), 2 * k + int(0.02 * sr))
    out = np.concatenate([y, np.zeros(tail)])
    e1 = _lp(y, 2200.0, sr, 2) * 10 ** (_lerp(-18.0, -10.0, a) / 20) * max(0.0, float(echo))
    e2 = _lp(e1, 1600.0, sr, 2) * 10 ** (-10.0 / 20)
    wet = np.zeros(len(out))
    wet[k:k + len(y)] += e1
    m = min(len(y), len(out) - 2 * k)
    wet[2 * k:2 * k + m] += e2[:m]
    if duck_db > 0:                                # l'écho s'efface sous la voix directe, revient dans les trous et après
        env = uniform_filter1d(np.abs(out), size=max(3, int(0.030 * sr)), mode="nearest")
        ref = float(np.percentile(env[: len(y)], 90)) + 1e-9
        v = np.clip(env / (0.5 * ref), 0.0, 1.0)
        v = uniform_filter1d(v, size=max(3, int(0.040 * sr)), mode="nearest")
        wet *= 10 ** (-duck_db * v / 20)
    out += wet
    # la queue finit en fondu (pas de coupure nette)
    nf = min(len(out), int(0.08 * sr))
    out[-nf:] *= np.cos(np.linspace(0, math.pi / 2, nf)) ** 2
    return _finish(_fade_edges(out, sr), x0, sr)


def shellshock(x: np.ndarray, sr: int, amount: float = 0.5, seed: int = 0) -> np.ndarray:
    """Sourdine d'après-tir sur le DÉBUT de la réplique seulement : passe-bas dont la coupure part de
    2000 -> 450 Hz (amount 0 -> 1) et s'ouvre en 0,30 -> 0,60 s (glissement exponentiel ; durée
    nominale 0,36 -> 0,70 s, la coupure passe 8 kHz vers 85 % de cette durée), niveau du début abaissé de 1 -> 5 dB, + tintement d'acouphène discret (deux partiels
    voisins entre 3,0 et 4,4 kHz selon la graine, -34 -> -24 dB sous la voix) qui s'éteint
    (constante de temps 0,14 -> 0,25 s). Après l'ouverture, le signal est l'entrée, inchangée."""
    a = _amt(amount)
    x0 = _prep(x)
    # Correction du portage : rendu tel quel sous une trame d'analyse (l'original plantait entre 256
    # échantillons et nfft).
    if a <= 0 or len(x0) < (512 if sr < 32000 else 1024):
        return x0.astype(np.float32)
    r = _rng(seed, 67)
    T = _lerp(0.36, 0.70, a)                    # durée nominale ; la coupure dépasse 8 kHz vers 0,85 T (0,3 -> 0,6 s)
    # le temps part du début de la VOIX (premier dépassement de -30 dB sous la crête), pas du fichier
    env = uniform_filter1d(np.abs(x0), size=max(3, int(0.005 * sr)), mode="nearest")
    pk = float(env.max())
    if pk <= 1e-9:
        return x0.astype(np.float32)
    onset = int(np.argmax(env > pk * 10 ** (-30 / 20)))
    fc0 = _lerp(2000.0, 450.0, a)
    nyq = sr / 2
    nfft = 512 if sr < 32000 else 1024
    hop = nfft // 8
    f, tt, Z = signal.stft(x0, fs=sr, nperseg=nfft, noverlap=nfft - hop, window="hann", padded=True)
    u = np.clip((tt - onset / sr) / T, 0.0, 1.0)                 # 0 = tir, 1 = oreille revenue
    fc = fc0 * (nyq / fc0) ** (u ** 1.3)                          # glissement exponentiel jusqu'à Nyquist
    H = 1.0 / np.sqrt(1.0 + (f[:, None] / fc[None, :]) ** 6)      # pente 18 dB/oct
    open_ = (u >= 1.0)[None, :]
    H = np.where(open_, 1.0, H)
    dip = 10 ** (-_lerp(1.0, 5.0, a) * (1 - u) ** 2 / 20)
    _, y = signal.istft(Z * H * dip[None, :], fs=sr, nperseg=nfft, noverlap=nfft - hop, window="hann")
    y = y[: len(x0)]
    if len(y) < len(x0):
        y = np.concatenate([y, np.zeros(len(x0) - len(y))])
    # après l'ouverture : exactement l'entrée (fondu de 20 ms pour raccorder)
    n_open = onset + int(T * sr) + nfft
    if n_open < len(x0):
        xf = int(0.02 * sr)
        w = np.zeros(len(x0))
        w[n_open:] = 1.0
        w[n_open:n_open + xf] = np.linspace(0, 1, min(xf, len(x0) - n_open), endpoint=False)[: len(x0) - n_open]
        y = (1 - w) * y + w * x0
    # tintement : commence avec la voix, s'éteint
    f1 = float(r.uniform(3000.0, 4400.0))
    f1 = min(f1, 0.40 * sr)
    f2 = f1 * (1 + float(r.uniform(0.006, 0.014)))               # battement lent : pas un sifflement pur
    tau = _lerp(0.14, 0.25, a)
    n = len(x0)
    t = (np.arange(n) - onset) / sr
    on = t >= 0
    ring = np.zeros(n)
    ph = r.uniform(0, 2 * math.pi, 2)
    tp = t[on]
    ring[on] = (np.sin(2 * math.pi * f1 * tp + ph[0]) + 0.6 * np.sin(2 * math.pi * f2 * tp + ph[1])) / 1.6
    ring[on] *= np.exp(-tp / tau) * (1 - np.exp(-tp / 0.012))    # attaque 12 ms : pas de clic
    act = x0[np.abs(x0) > 0.05 * np.max(np.abs(x0))]
    vrms = math.sqrt(float(np.mean(act ** 2))) if len(act) else 0.0
    ring *= vrms * math.sqrt(2) * 10 ** (_lerp(-34.0, -24.0, a) / 20)
    # sonie : on ne recale PAS sur l'entrée (le début assourdi doit rester plus faible) ; crête bornée
    out = np.nan_to_num(y + ring)
    pk_in = float(np.max(np.abs(x0)))
    ceiling = min(PEAK_MAX, max(pk_in, 0.5))
    out = np.clip(_limit(out, ceiling, sr), -ceiling, ceiling)
    return out.astype(np.float32)


# ----------------------------------------------------------------------------- registre et chaîne
VOICE_FX = {
    "urgency": urgency,
    "intercom": intercom,
    "commander": commander,
    "doubled": doubled,
    "megaphone": megaphone,
    "shellshock": shellshock,
}

INFO = {
    "urgency": {"durée": "raccourcie de 3 à 8 %", "desc": "effort vocal : hauteur +0,5..+1,5 demi-ton, débit +3..+8 %, "
                "pente spectrale redressée, compression, saturation douce"},
    "intercom": {"durée": "inchangée", "desc": "interphone de char / laryngophone : bande 300-3400 Hz, résonances, "
                 "saturation, pompage"},
    "commander": {"durée": "inchangée", "desc": "chef de char : hauteur -1..-2 demi-tons, formants -1..-4 %, corps "
                  "220 Hz, présence 3 kHz"},
    "doubled": {"durée": "+0,03 s", "desc": "doublage serré : 2-3 copies désaccordées de 4-12 cents, retard glissant "
                "dans 10-25 ms"},
    "megaphone": {"durée": "+0,20 à +0,30 s (queue d'écho)", "desc": "porte-voix : bande 500-3000 Hz, résonances de "
                  "pavillon, écho de rappel 90-140 ms"},
    "shellshock": {"durée": "inchangée", "desc": "sourdine d'après-tir sur le début : passe-bas qui s'ouvre en "
                   "0,3-0,6 s + tintement qui s'éteint"},
}

# ordre conseillé dans une chaîne : source (voix) -> transducteur -> oreille de l'auditeur
ORDER = ("commander", "urgency", "doubled", "intercom", "megaphone", "shellshock")


def chain(x: np.ndarray, sr: int, steps, seed: int = 0) -> np.ndarray:
    """Enchaîne des effets DANS L'ORDRE DONNÉ : steps = [("intercom", 0.5), ("urgency", 0.4)].
    Chaque étape reçoit une graine dérivée (seed + 101 * rang). Même sr, float32.
    Ordre conseillé (voir ORDER) : commander/urgency -> doubled -> intercom/megaphone -> shellshock."""
    y = _prep(x).astype(np.float32)
    for i, step in enumerate(steps or []):
        name, amount = (step, 0.5) if isinstance(step, str) else (step[0], step[1] if len(step) > 1 else 0.5)
        if name not in VOICE_FX:
            raise KeyError(f"effet inconnu : {name!r} (connus : {sorted(VOICE_FX)})")
        y = VOICE_FX[name](y, sr, amount, int(seed) + 101 * i)
    return y
