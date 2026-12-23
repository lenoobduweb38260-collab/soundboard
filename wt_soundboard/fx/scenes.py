"""Mixage des scènes dramatiques autour d'une voix (portage de drama/scenes.py, réglages RECIPE gardés).

    y, info = render_scene(voice, sr, scene, seed, intensity=1.0)

voice : mono (n'importe quelle fréquence) ; y : float32 mono 44 100 Hz, calé à -18 LUFS, crête <= -1,6 dBFS.
scene : "tir" | "cinema" | "bataille" | "alerte".  seed : entier ; il choisit la variante de la recette ET
la graine de chaque son.  intensity : 1.0 = recette nominale ; < 1 baisse les effets sur la voix, les fonds
et les événements. Les doses sont dans RECIPE.

Règles tenues par construction (mesurées dans info) :
- gros événements AVANT ou APRÈS la voix ; tout ce qui n'est pas la voix passe par un bus baissé pendant
  la parole, la baisse étant réglée pour que le rapport voix / fond reste >= RATIO_MIN dB (pondération K,
  fenêtres de 400 ms) ET >= RATIO_SPEECH_MIN dB dans la bande 300-3400 Hz ; en plus, un creux local du
  fond ramène à RATIO_100_MIN + 1 dB toute fenêtre de 100 ms où une explosion du fond tombe sur une syllabe ;
- intro <= 1,2 s, queue <= 1,2 s en fondu, durée = intro + voix + queue (visée 2,0-4,0 s pour une réplique
  courte ; la voix n'est jamais coupée) ;
- sonie intégrée BS.1770 -18 LUFS (fx.TARGET_LUFS, le niveau commun de l'appli), limiteur à anticipation, aucun NaN.

Écarts voulus avec l'original (sinon échantillons identiques) : voix longue gardée entière, fonds rallongés
par blocs (_long_bed), erreur si la voix n'a plus de signal après le coupe-bas, master(sr=...), scipy paresseux.
100 % calculé : les sons viennent de foley.py, cine.py, battle.py, la voix passe par voicefx.py.
"""
from __future__ import annotations

import functools
import math

import numpy as np
from ._sp import signal
from ._sp import maximum_filter1d, minimum_filter1d, uniform_filter1d

from . import battle, cine, foley, voicefx

SR = 44100
SCENES = ("tir", "cinema", "bataille", "alerte")
TARGET_LUFS = -18.0         # = fx.TARGET_LUFS (le niveau commun de tous les sons de l'appli)
CEILING_DB = -1.6          # crête échantillon avant encodage (le mp3 fait remonter des crêtes)
VREF_DB = -24.0            # niveau de travail de la voix (sonie K des tranches actives)
RATIO_MIN = 15.0           # rapport voix / fond minimal visé pendant la parole (exigé : 12 dB)
RATIO_SPEECH_MIN = 12.5    # idem dans la bande de la parole 300-3400 Hz (fenêtres de 400 ms)
RATIO_100_MIN = 6.0        # pire fenêtre de 100 ms (pondération K) : creux local du fond si en dessous
MAX_TOTAL = 3.94           # durée visée d'une réplique courte : au-delà, intro et queue sont réduites au minimum
HARD_TOTAL = 4.5           # plafond de l'original (il coupait la voix) : plus appliqué, gardé pour mémoire

# Doses de la recette nominale (intensity = 1). Modifiables par les scripts d'essai (verify_fix/).
RECIPE = {
    "tir_urgency": 0.35, "tir_intercom": 0.10,     # intercom 0,25 -> 0,10 : voix seule 35 -> 37/40
    # cinema, voix seule en majorité sur 3 passages (critère du mixeur / élargi, sur 40) : 0,4 / 0,3 / 0,36
    # -> 31 / 35 ; 0,4 / 0,15 / 0,22 -> 30 / 36 ; 0,4 / 0 / 0,22 -> 33 / 37 ; 0,25 / 0,15 / 0,22 -> 31 / 37.
    # Retenu : commander 0,25, plus de doublage, écho à une seule répétition. 2e essai, sur le mix complet :
    # réverbération 0,22 -> 0,15 = 33 -> 38/40 tel quel et 31 -> 33/40 après chat vocal (critère du mixeur).
    "cine_commander": 0.25, "cine_doubled": 0.0, "cine_rmix": 0.15, "cine_echo": (1, 0.30),
    "bat_urgency": 0.45, "bat_intercom": 0.0,
    "alerte_urgency": 0.5,
    "voice_crest_db": 11.5,        # plafond de crête de la voix au-dessus de sa sonie active (13 avant,
                                   # et il n'était appliqué qu'une fois : le recalage le défaisait en partie)
    "duck0_engine_db": -12.0,      # baisse initiale du fond pendant la voix (tir, alerte ; -8 avant)
    # grésillement radio : remonté à -18 dB au 1er essai, il coûtait 2 à 3 répliques sur 40 (critère du
    # mixeur, tel quel et après chat) -> remis à -26 dB ; seul le clic d'ouverture reste remonté (-9 -> -6)
    "bat_static_db": -26.0, "bat_static_cap_db": -9.0, "bat_squelch_in_db": -6.0,
    "squelch_gap": 0.005,          # silence entre la fin du clic radio d'ouverture et la voix (s)
    "tir_engine": (1.45, 0.6),     # (rev, swell) : le moteur monte en régime et enfle (1,18 / 0,35 avant)
    "alerte_v1_explosion": True,   # fin de la variante 1 : explosion proche + ricochet (impact_boom avant)
}


class SilentVoice(ValueError):
    """La voix donnée ne contient aucun signal (vide, silence, ou rien d'audible)."""


# ----------------------------------------------------------------------------------------------
# Mesures
def _biquad(b, a):
    return np.array(b) / a[0], np.array(a) / a[0]


def _k_filters(sr: int) -> tuple[tuple[np.ndarray, np.ndarray], tuple[np.ndarray, np.ndarray]]:
    """Les deux filtres de la pondération K à la fréquence `sr` (plateau haut, puis passe-haut)."""
    G, Q, fc = 4.0, 1 / math.sqrt(2), 1500.0
    A = 10 ** (G / 40); w0 = 2 * math.pi * fc / sr; al = math.sin(w0) / (2 * Q); c = math.cos(w0)
    b = [A * ((A + 1) + (A - 1) * c + 2 * math.sqrt(A) * al), -2 * A * ((A - 1) + (A + 1) * c),
         A * ((A + 1) + (A - 1) * c - 2 * math.sqrt(A) * al)]
    a = [(A + 1) - (A - 1) * c + 2 * math.sqrt(A) * al, 2 * ((A - 1) - (A + 1) * c),
         (A + 1) - (A - 1) * c - 2 * math.sqrt(A) * al]
    shelf = _biquad(b, a)
    Q, fc = 0.5, 38.0
    w0 = 2 * math.pi * fc / sr; al = math.sin(w0) / (2 * Q); c = math.cos(w0)
    return shelf, _biquad([(1 + c) / 2, -(1 + c), (1 + c) / 2], [1 + al, -2 * c, 1 - al])


def k_weight(x: np.ndarray, sr: int = SR) -> np.ndarray:
    """Pondération K (UIT-R BS.1770) : plateau haut +4 dB vers 1,5 kHz puis passe-haut 38 Hz."""
    x = np.asarray(x, dtype=np.float64)
    shelf, high = _k_filters(sr)
    x = signal.lfilter(*shelf, x)
    return signal.lfilter(*high, x)


def _db(p: float) -> float:
    return 10.0 * math.log10(max(float(p), 1e-14))


def _gated(ms: np.ndarray) -> float:
    """Portes de BS.1770 (-70 LUFS, puis -10 LU) sur les puissances moyennes des blocs."""
    l = -0.691 + 10 * np.log10(np.maximum(ms, 1e-14))
    keep = ms[l > -70.0]
    if len(keep) == 0:
        return -70.0
    rel = -0.691 + _db(np.mean(keep)) - 10.0
    keep2 = ms[(l > -70.0) & (l > rel)]
    return -0.691 + _db(np.mean(keep2 if len(keep2) else keep))


def lufs(x: np.ndarray, sr: int = SR) -> float:
    """Sonie intégrée BS.1770 (blocs 400 ms, pas 100 ms, portes -70 LUFS et -10 LU)."""
    k = k_weight(x, sr)
    n, hop = int(0.4 * sr), int(0.1 * sr)
    if len(k) < n:
        return -0.691 + _db(np.mean(k ** 2)) if len(k) else -70.0
    cs = np.concatenate([[0.0], np.cumsum(k ** 2)])
    st = np.arange(0, len(k) - n + 1, hop)
    ms = (cs[st + n] - cs[st]) / n
    return _gated(ms)


def lufs_long(x: np.ndarray, sr: int = SR, chunk: int = 1 << 20) -> float:
    """Comme `lufs`, pour un son long : calculé par morceaux, avec très peu de mémoire en plus.

    Même résultat que `lufs` à l'arrondi près quand 400 ms font exactement 4 pas de 100 ms (44 100 et
    48 000 Hz) ; sinon, les blocs sont de 4 pas (écart négligeable)."""
    x = np.asarray(x)
    hop = int(0.1 * sr)
    if len(x) < 4 * hop or hop <= 0:
        return lufs(x, sr)
    shelf, high = _k_filters(sr)
    z1 = np.zeros(2)
    z2 = np.zeros(2)
    sums: list[np.ndarray] = []
    rest = np.zeros(0)
    chunk = max(hop, (int(chunk) // hop) * hop)
    for i in range(0, len(x), chunk):
        part = np.asarray(x[i:i + chunk], dtype=np.float64)
        part, z1 = signal.lfilter(*shelf, part, zi=z1)
        part, z2 = signal.lfilter(*high, part, zi=z2)
        e = np.concatenate([rest, part * part])
        m = len(e) // hop
        sums.append(e[:m * hop].reshape(m, hop).sum(axis=1))
        rest = e[m * hop:]
    hops = np.concatenate(sums)
    ms = (hops[:-3] + hops[1:-2] + hops[2:-1] + hops[3:]) / (4 * hop)
    return _gated(ms)


def active_db(x: np.ndarray, sr: int = SR, floor_db: float = 25.0) -> float:
    """Sonie K des tranches de 50 ms situées à moins de floor_db dB sous la plus forte."""
    k = k_weight(x, sr)
    n = int(0.05 * sr)
    if len(k) < 2 * n:
        return -0.691 + _db(np.mean(k ** 2)) if len(k) else -120.0
    e = np.mean(k[: len(k) // n * n].reshape(-1, n) ** 2, axis=1)
    sel = e > e.max() * 10 ** (-floor_db / 10)
    return -0.691 + _db(np.mean(e[sel]))


def mom_max_db(x: np.ndarray, sr: int = SR, win: float = 0.1) -> float:
    """Sonie K maximale sur une fenêtre glissante de `win` s (niveau perçu d'un événement bref)."""
    k = k_weight(x, sr)
    n = int(win * sr)
    if len(k) <= n:
        return -0.691 + _db(np.mean(k ** 2)) if len(k) else -120.0
    cs = np.concatenate([[0.0], np.cumsum(k ** 2)])
    return -0.691 + _db(np.max(cs[n:] - cs[:-n]) / n)


def true_peak_db(x: np.ndarray) -> float:
    if len(x) == 0:
        return -120.0
    return 20 * math.log10(max(float(np.max(np.abs(signal.resample_poly(np.asarray(x, np.float64), 4, 1)))), 1e-9))


# ----------------------------------------------------------------------------------------------
# Briques
def resample(x: np.ndarray, sr_in: int, sr_out: int = SR) -> np.ndarray:
    x = np.asarray(x, dtype=np.float64)
    if int(sr_in) == int(sr_out):
        return x
    g = math.gcd(int(sr_in), int(sr_out))
    return signal.resample_poly(x, sr_out // g, sr_in // g)


def _cos_ramp(n: int) -> np.ndarray:
    return 0.5 - 0.5 * np.cos(np.pi * (np.arange(n) + 0.5) / max(n, 1))


def fade(x: np.ndarray, sr: int, t_in: float = 0.004, t_out: float = 0.015) -> np.ndarray:
    y = np.array(x, dtype=np.float64)
    a = min(len(y) // 2, int(t_in * sr)); b = min(len(y) // 2, int(t_out * sr))
    if a > 0:
        y[:a] *= _cos_ramp(a)
    if b > 0:
        y[-b:] *= _cos_ramp(b)[::-1]
    return y


def trim_voice(x: np.ndarray, sr: int, thresh_db: float = -42.0, pre: float = 0.012,
               post: float = 0.05) -> np.ndarray:
    """Rogne les silences de tête et de queue. Sûr avec des zéros numériques, des NaN ou un fichier
    vide (aucune division, seuil plancher) : lève SilentVoice (une ValueError) si l'entrée ne contient
    aucun signal."""
    x = np.nan_to_num(np.asarray(x, dtype=np.float64), nan=0.0, posinf=0.0, neginf=0.0)
    if x.ndim > 1:
        x = x.mean(axis=1)
    if x.size == 0 or float(np.max(np.abs(x))) < 1e-6:
        raise SilentVoice("voix vide ou silencieuse")
    n = max(1, int(0.01 * sr))
    # Correction du portage : la moyenne glissante peut rendre -1e-20 après des zéros exacts (silence
    # numérique d'un enregistrement rogné) ; sans le plancher à 0, la racine donnait NaN et tout plantait.
    env = np.sqrt(np.maximum(uniform_filter1d(x * x, size=n, mode="constant"), 0.0))
    thr = max(float(env.max()) * 10 ** (thresh_db / 20), 1e-7)
    idx = np.flatnonzero(env > thr)
    a = max(0, int(idx[0]) - int(pre * sr)); b = min(len(x), int(idx[-1]) + 1 + int(post * sr))
    return fade(x[a:b], sr, 0.004, 0.015)


def highpass_zp(x: np.ndarray, fc: float, sr: int = SR, order: int = 2) -> np.ndarray:
    if len(x) < 64:
        return np.asarray(x, np.float64)
    sos = signal.butter(order, fc / (sr / 2), btype="high", output="sos")
    return signal.sosfiltfilt(sos, np.asarray(x, np.float64))


def limiter_gain(x: np.ndarray, ceiling: float, sr: int = SR, look: float = 0.005,
                 release: float = 0.06) -> np.ndarray:
    """Courbe de gain d'un limiteur à anticipation : |x * g| <= ceiling partout (garanti). Le gain
    descend en ~5 ms avant la pointe (pas d'écrêtage dur) et remonte en ~60 ms."""
    a = np.abs(x)
    if len(a) == 0 or a.max() <= ceiling:
        return np.ones(len(a))
    need = np.minimum(1.0, ceiling / np.maximum(a, 1e-12))
    L = max(2, int(look * sr))
    g = minimum_filter1d(need, size=2 * L + 1, mode="nearest")
    dec = 8
    pad = (-len(g)) % dec
    gd = np.concatenate([g, np.ones(pad)]).reshape(-1, dec).min(axis=1)
    c = math.exp(-dec / (release * sr))
    out = np.empty_like(gd)
    cur = 1.0
    for i, v in enumerate(gd):
        cur = 1.0 - (1.0 - cur) * c
        if v < cur:
            cur = v
        out[i] = cur
    out = minimum_filter1d(out, size=3, mode="nearest")
    g2 = np.minimum(np.repeat(out, dec)[: len(g)], g)
    g2 = uniform_filter1d(g2, size=L, mode="nearest")
    return np.minimum(g2, need)


def master(mix: np.ndarray, target_lufs: float = TARGET_LUFS, ceiling_db: float = CEILING_DB,
           sr: int = SR):
    """Cale la sonie intégrée sur target_lufs puis limite à ceiling_db. Rend (y, courbe de gain totale,
    réduction maximale du limiteur en dB). `sr` : fréquence de `mix` (ajout du portage, pour normalize)."""
    mix = np.asarray(mix, dtype=np.float64)
    ceil = 10 ** (ceiling_db / 20)
    l0 = lufs(mix, sr)
    if l0 <= -69.0:
        return mix.copy(), np.ones(len(mix)), 0.0
    g0 = 10 ** ((target_lufs - l0) / 20)
    gl = np.ones(len(mix))
    for _ in range(8):
        gl = limiter_gain(mix * g0, ceil, sr)
        l = lufs(mix * g0 * gl, sr)
        if abs(target_lufs - l) < 0.02:
            break
        g0 *= 10 ** ((target_lufs - l) / 20)
    gl = limiter_gain(mix * g0, ceil, sr)
    g = g0 * gl
    return mix * g, g, float(-20 * math.log10(max(gl.min(), 1e-9)))


# ----------------------------------------------------------------------------------------------
# Table de mixage
class _Mix:
    def __init__(self, n: int, vpeak: float, k: float):
        self.n = n
        self.duck = np.zeros(n)     # bus baissé pendant la voix (tout sauf la radio)
        self.fixed = np.zeros(n)    # bus non baissé (grésillement radio très bas : il vit avec le canal)
        self.vpeak = vpeak
        self.k = k
        self.events = []

    def add(self, name, x, t, rel_db, mode="mom", cap_db=3.0, bus="duck", seed=None, end=None,
            role="avant", loss=8.0):
        """Place x à l'instant t (s). rel_db = niveau voulu par rapport à la voix (sonie K) :
        mode "mom" = maximum glissant sur 100 ms (événements), "act" = tranches actives (fonds).
        cap_db borne la crête par rapport à celle de la voix. end : coupe (fondu 30 ms) à cet instant."""
        x = np.asarray(x, dtype=np.float64)
        i0 = max(0, int(round(t * SR)))
        if end is not None:
            m = int(round(end * SR)) - i0
            if m <= 64:
                return
            if m < len(x):
                x = fade(x[:m], SR, 0.0, 0.03)
        if i0 >= self.n or len(x) == 0:
            return
        rel = rel_db - (1.0 - self.k) * loss
        lvl = mom_max_db(x) if mode == "mom" else active_db(x)
        g = 10 ** ((VREF_DB + rel - lvl) / 20)
        pk = float(np.max(np.abs(x))) * g
        cap = self.vpeak * 10 ** (cap_db / 20)
        x = x * g
        if pk > cap:
            if mode == "mom":
                # événement bref plus pointu que permis : saturation douce (tanh) au lieu d'une baisse
                # de niveau -> la sonie de l'événement est gardée, le limiteur final travaille moins
                x = cap * np.tanh(x / cap)
            else:
                x *= cap / pk
        x = x[: self.n - i0]
        (self.duck if bus == "duck" else self.fixed)[i0: i0 + len(x)] += x
        self.events.append({"name": name, "role": role, "t0": round(i0 / SR, 3),
                            "t1": round((i0 + len(x)) / SR, 3), "seed": seed,
                            "level_db_re_voice": round((mom_max_db(x) if mode == "mom" else active_db(x)) - VREF_DB, 1),
                            "bus": bus})


def _budget(lv: float, intro: float, tail: float, intro_min: float, tail_min: float):
    """Raccourcit intro et queue si intro + voix + queue dépasse la durée visée."""
    over = intro + lv + tail - MAX_TOTAL
    if over > 0:
        cut = min(over, tail - tail_min); tail -= max(cut, 0.0); over -= max(cut, 0.0)
    if over > 0:
        cut = min(over, intro - intro_min); intro -= max(cut, 0.0)
    return min(intro, 1.2), min(tail, 1.2)


def _voice_ratio(kv: np.ndarray, kb: np.ndarray, i0: int, i1: int):
    """Rapport voix / fond (pondération K) : pire fenêtre de 400 ms dans [i0, i1] et moyenne."""
    n, hop = int(0.4 * SR), int(0.05 * SR)
    ev = np.concatenate([[0.0], np.cumsum(kv ** 2)]); eb = np.concatenate([[0.0], np.cumsum(kb ** 2)])
    mean = _db(ev[i1] - ev[i0]) - _db(eb[i1] - eb[i0])
    if i1 - i0 <= n:
        return mean, mean
    st = np.arange(i0, i1 - n + 1, hop)
    pv = ev[st + n] - ev[st]; pb = eb[st + n] - eb[st]
    ok = pv > pv.max() * 10 ** (-15 / 10)          # fenêtres où la voix parle vraiment
    r = 10 * np.log10(np.maximum(pv[ok], 1e-14) / np.maximum(pb[ok], 1e-14))
    return float(r.min()), mean


@functools.lru_cache(maxsize=1)
def _sos_speech():
    """Passe-bande de la parole 300-3400 Hz (calculé au premier besoin : scipy reste paresseux)."""
    return signal.butter(4, [300 / (SR / 2), 3400 / (SR / 2)], btype="band", output="sos")


def _ratio_100(kv: np.ndarray, kb: np.ndarray, i0: int, i1: int, win: float = 0.1, hop: float = 0.02):
    """Rapport voix / fond par fenêtre de `win` s : (débuts, rapports dB, fenêtres où la voix est à moins
    de 15 dB de sa fenêtre la plus forte)."""
    n, h = int(win * SR), int(hop * SR)
    if i1 - i0 <= n:
        return None
    ev = np.concatenate([[0.0], np.cumsum(kv ** 2)]); eb = np.concatenate([[0.0], np.cumsum(kb ** 2)])
    st = np.arange(i0, i1 - n + 1, h)
    pv = ev[st + n] - ev[st]; pb = eb[st + n] - eb[st]
    ok = pv > pv.max() * 10 ** (-15 / 10)
    r = 10 * np.log10(np.maximum(pv, 1e-14) / np.maximum(pb, 1e-14))
    return st, r, ok


def _local_dip(kv: np.ndarray, kb: np.ndarray, i0: int, i1: int, need: float = RATIO_100_MIN):
    """Creux local du fond : là où une fenêtre de 100 ms a un rapport voix / fond < need dB (une
    explosion du fond tombe sur une syllabe), rend un gain (<= 1) qui ramène cette fenêtre à need + 1 dB,
    élargi de 15 ms et lissé sur 30 ms. Rend (None, pire rapport) s'il n'y a rien à faire."""
    q = _ratio_100(kv, kb, i0, i1)
    if q is None:
        return None, float("inf")
    st, r, ok = q
    bad = ok & (r < need)
    rmin = float(r[ok].min()) if ok.any() else float("inf")
    if not bad.any():
        return None, rmin
    n = int(0.1 * SR)
    gdb = np.zeros(len(kv))
    for j in np.flatnonzero(bad):
        a = st[j]
        gdb[a:a + n] = np.maximum(gdb[a:a + n], need + 1.0 - r[j])
    w = int(0.03 * SR)
    gdb = uniform_filter1d(maximum_filter1d(gdb, size=w, mode="constant"), size=w, mode="constant")
    return 10 ** (-gdb / 20), rmin


def _long_bed(fn, dur: float, cap: float, seed: int, **kw) -> np.ndarray:
    """Fond de `dur` secondes. Jusqu'à `cap` (durée maximale du générateur) : appel direct, identique à
    l'original. Au-delà (ajout du portage, voix longues) : blocs d'au plus `cap` secondes, de graines
    différentes, bords rognés de 0,25 s puis enchaînés en fondu croisé à puissance constante (0,25 s)."""
    if dur <= cap:
        return fn(seed=seed, dur=dur, **kw)
    edge = int(0.25 * SR)
    need = int(round(dur * SR))
    out = np.zeros(0)
    j = 0
    while len(out) < need and j < 64:
        # dernier bloc : seulement ce qui manque (+ bord rogné, fondu croisé, marge pour son fondu de fin)
        d = cap if j == 0 else min(cap, max(1.0, (need - len(out)) / SR + 0.8))
        blk = np.asarray(fn(seed=seed + 7919 * j, dur=d, **kw), dtype=np.float64)
        if j == 0:
            out = blk[: len(blk) - edge]
        else:
            blk = blk[edge:] if len(out) + len(blk) - 2 * edge >= need else blk[edge: len(blk) - edge]
            ramp = np.sin(0.5 * np.pi * (np.arange(edge) + 0.5) / edge)
            head = out[-edge:] * ramp[::-1] + blk[:edge] * ramp
            out = np.concatenate([out[:-edge], head, blk[edge:]])
        j += 1
    out = fade(out[:need], SR, 0.0, 0.12)
    return out.astype(np.float32)


# ----------------------------------------------------------------------------------------------
# Rendu
def render_scene(voice: np.ndarray, sr: int, scene: str, seed: int, intensity: float = 1.0,
                 target_lufs: float = TARGET_LUFS, ceiling_db: float = CEILING_DB,
                 return_stems: bool = False):
    if scene not in SCENES:
        raise ValueError(f"scène inconnue : {scene} (attendu : {SCENES})")
    seed = int(seed)
    k = float(min(1.0, max(0.0, intensity)))
    sc = SCENES.index(scene)
    s = seed * 4 + sc                      # graine des sons : différente d'une scène à l'autre
    var = seed % 3                         # variante de la recette
    var2 = (seed // 3) % 2
    R = RECIPE

    # ---- voix : rognage -> effets à la fréquence d'origine -> 44,1 kHz -> niveau de travail
    v = trim_voice(voice, sr)
    v = highpass_zp(v, 80.0, sr)
    if float(np.max(np.abs(v))) < 1e-7:      # ajout du portage : rien d'audible (ex. tension continue)
        raise SilentVoice("voix vide ou silencieuse")
    steps = []
    use_echo = False
    if scene == "tir":
        steps = [("urgency", R["tir_urgency"] * k), ("intercom", R["tir_intercom"] * k)]
    elif scene == "cinema":
        steps = [("commander", R["cine_commander"] * k)] if var2 == 0 else [("doubled", R["cine_doubled"] * k)]
    elif scene == "bataille":
        steps = [("urgency", R["bat_urgency"] * k), ("intercom", R["bat_intercom"] * k)]
    elif scene == "alerte":
        steps = [("urgency", R["alerte_urgency"] * k)]
    steps = [(n_, round(a_, 3)) for n_, a_ in steps if a_ > 1e-3]
    if steps:
        v = np.asarray(voicefx.chain(v.astype(np.float32), sr, steps, seed=s), dtype=np.float64)
    v = np.nan_to_num(resample(v, sr, SR))
    v = fade(v, SR, 0.004, 0.015)
    v *= 10 ** ((VREF_DB - active_db(v)) / 20)
    # limiteur propre à la voix : crête ramenée à voice_crest_db au-dessus de sa sonie active. Les rares pointes
    # sont traitées ici plutôt que par le limiteur final, qui ferait pomper le fond avec elles.
    # (11,5 dB depuis les corrections : à 13 dB le limiteur final rabotait la voix des fichiers clairsemés.)
    vpeak = min(float(np.max(np.abs(v))), 10 ** ((VREF_DB + 13.0) / 20))   # référence de crête des événements
    vcap = 10 ** ((VREF_DB + R["voice_crest_db"]) / 20)
    for _ in range(3):                 # limiter puis recaler remonte un peu les crêtes : 3 tours suffisent
        v = v * limiter_gain(v, vcap)
        v *= 10 ** ((VREF_DB - active_db(v)) / 20)
    lv = len(v) / SR
    vdry_len = len(v)

    # ---- plan temporel
    plans = {"tir": (1.12, 0.50, 0.90, 0.45), "cinema": (1.10, 0.90, 0.75, 0.75),
             "bataille": (0.85, 0.90, 0.70, 0.60), "alerte": (0.95, 1.05, 0.80, 0.80)}
    intro, tail, intro_min, tail_min = plans[scene]
    intro, tail = _budget(lv, intro, tail, intro_min, tail_min)
    pre = {}
    if scene == "cinema":
        # écho seulement s'il tient dans la durée visée (sa queue demande 1,05 s)
        use_echo = (k >= 0.99 and lv >= 1.4 and var == 1 and intro + lv + 1.05 <= MAX_TOTAL)
        if use_echo:
            tail = min(1.2, max(tail, 1.05))
        if var == 2:                         # roulement de tambour : cale le dernier coup avant la voix
            hits = 2 + (seed // 3) % 3       # 2 à 4 coups : les répliques n et n+3 d'une nation diffèrent
            room = min(1.2, max(intro, MAX_TOTAL - lv - tail_min))
            while True:
                roll = cine.war_drum_roll(seed=s, hits=hits)
                tp = int(np.argmax(np.abs(roll))) / SR
                if tp + 0.40 <= room or hits <= 2:
                    break
                hits -= 1
            pre["roll"], pre["tp"] = roll, tp
            intro = min(1.2, max(intro, tp + 0.40))
    if scene == "alerte":
        kl = battle.alarm_klaxon(seed=s)
        if len(kl) / SR + 0.05 + lv + tail_min > MAX_TOTAL:       # réplique longue : 2 pulsations
            kl = battle.alarm_klaxon(seed=s, pulses=2)
        pre["klaxon"] = kl
        intro = min(1.2, len(kl) / SR + 0.05)
    # budget de durée réappliqué APRÈS les rallonges (écho, roulement, alarme)
    tail = max(tail_min, min(tail, MAX_TOTAL - intro - lv))
    # Correction du portage : l'original bornait `total` à HARD_TOTAL, ce qui COUPAIT la fin d'une voix de
    # plus de ~3 s. Ici la voix est toujours gardée entière ; dès qu'elle tient dans HARD_TOTAL le calcul
    # est identique à l'original (la borne n'agissait que quand intro + voix + queue minimale la dépassait).
    total = intro + lv + tail
    tail = total - intro - lv
    n = int(round(total * SR))
    i0 = int(round(intro * SR)); i1 = min(n, i0 + vdry_len)
    vs, ve = i0 / SR, i1 / SR
    M = _Mix(n, vpeak, k)
    voice_fx = list(steps)

    # ---- recettes
    if scene == "tir":
        rev, swell = R["tir_engine"]
        eng = _long_bed(battle.engine_roar, total + 0.05, 10.0, s, rev=rev, swell=swell)
        M.add("engine_roar", eng, 0.0, -13.0, mode="act", role="sous", seed=s, loss=10.0)
        # variété du canon : départ décalé de 0 à 0,12 s et queue de 0,5 / 0,65 / 0,8 s selon la graine
        t_shot = 0.03 * ((seed * 7) % 5)
        c_tail = min(0.5 + 0.15 * ((seed // 3) % 3), max(0.5, intro - 0.32 - t_shot))
        shot = foley.cannon_shot(seed=s, tail=float(c_tail))
        M.add("cannon_shot", shot, t_shot, +4.0, seed=s, end=vs - 0.02)
        if var == 0:
            M.add("shell_casing", foley.shell_casing(seed=s, bounces=2 + (seed // 3) % 2),
                  0.30 + 0.5 * t_shot, -8.0, seed=s, end=vs - 0.30)
            M.add("breech_clank", foley.breech_clank(seed=s), vs - 0.34, -3.0, seed=s, end=vs - 0.10)
        elif var == 1:
            M.add("ram_shell", foley.ram_shell(seed=s, dur=0.30), vs - 0.66, -6.0, seed=s, end=vs - 0.32)
            M.add("breech_clank", foley.breech_clank(seed=s), vs - 0.34, -3.0, seed=s, end=vs - 0.10)
        else:
            M.add("shell_casing", foley.shell_casing(seed=s), 0.32 + 0.5 * t_shot, -7.0, seed=s,
                  end=vs - 0.11)
        M.add("radio_squelch_in", battle.radio_squelch_in(seed=s, dur=0.10), vs - 0.11 - R["squelch_gap"],
              -9.0, seed=s, end=vs - R["squelch_gap"])
        M.add("radio_squelch_out", battle.radio_squelch_out(seed=s), ve + 0.03, -6.0, seed=s,
              role="apres")

    elif scene == "cinema":
        M.add("tension_drone", _long_bed(cine.tension_drone, total + 0.05, 8.0, s), 0.0, -11.0, mode="act",
              role="sous", seed=s, loss=10.0)
        if var == 0:
            t_imp = vs - 0.40
            # montée longue (toute l'intro) ou courte (0,45 s) selon var2 ; l'impact est coupé 50 ms
            # après le début de la voix : sa queue ne court plus sous la réplique
            rd = max(0.3, t_imp) if var2 == 0 else min(0.45, max(0.3, t_imp))
            M.add("riser", cine.riser(seed=s, dur=rd), max(0.0, t_imp - rd), -3.0, seed=s)
            M.add("impact_boom", cine.impact_boom(seed=s, dur=0.7), t_imp, +4.0, seed=s, end=vs + 0.05)
        elif var == 1:
            if var2 == 0:
                M.add("braam", cine.braam(seed=s, dur=max(0.35, vs - 0.12)), 0.0, +1.0, seed=s)
            else:                            # coup de tambour puis braam plus court
                M.add("war_drum", cine.war_drum(seed=s + 2, dur=0.4), 0.0, +2.0, seed=s + 2)
                M.add("braam", cine.braam(seed=s, dur=max(0.35, vs - 0.12 - 0.26)), 0.26, +1.0, seed=s)
        else:
            M.add("war_drum_roll", pre["roll"], max(0.0, vs - 0.40 - pre["tp"]), +3.0, seed=s)
        wet = v
        if use_echo:
            e_rep, e_mix = R["cine_echo"]
            wet = np.asarray(cine.echo(wet.astype(np.float32), SR, delay_s=0.26, repeats=int(e_rep),
                                       mix=float(e_mix), seed=s), dtype=np.float64)
            voice_fx.append(("echo", float(e_mix)))
        rmix = R["cine_rmix"] * k
        if rmix > 0.02:
            wet = np.asarray(cine.reverb_tail(wet.astype(np.float32), SR, size=0.55, seed=s, mix=rmix,
                                              tail_s=min(0.8, max(0.3, tail - 0.05)), duck=0.7),
                             dtype=np.float64)
            voice_fx.append(("reverb_tail", round(rmix, 3)))
        # reverb_tail peut baisser tout le signal : on recale le direct sur le niveau de travail
        ref = float(np.sqrt(np.mean(v ** 2))); got = float(np.sqrt(np.mean(wet[:vdry_len] ** 2)))
        v = wet * (ref / max(got, 1e-9)) if got > 1e-9 else wet
        v = v * limiter_gain(v, vcap * 10 ** (0.5 / 20))     # la réverbération ne rend pas de crêtes à la voix
        t_end = ve + (0.50 if use_echo else 0.10)
        if var2 == 0:
            M.add("war_drum", cine.war_drum(seed=s, dur=0.55), t_end, +3.0, seed=s, role="apres")
        else:
            M.add("sting_end", cine.sting_end(seed=s, dur=0.7), t_end, +2.0, seed=s, role="apres")

    elif scene == "bataille":
        M.add("battle_bed", _long_bed(battle.battle_bed, max(1.0, total + 0.05), 10.0, s, density=0.8), 0.0,
              -8.0, mode="act", role="sous", seed=s, loss=10.0)
        if var == 0:
            M.add("mg_burst_near", battle.mg_burst_near(seed=s, shots=4 + (seed // 3) % 2, rate=11.5),
                  0.02, -1.0, seed=s, end=vs - 0.02)
        elif var == 1:
            M.add("mg_burst_far", battle.mg_burst_far(seed=s, shots=5), 0.0, -3.0, seed=s, end=vs + 0.2)
            M.add("ricochet", battle.ricochet(seed=s), vs - 0.47, -2.0, seed=s)
        else:
            M.add("distant_explosion", battle.distant_explosion(seed=s, dur=0.6, distance=0.25), 0.0,
                  +2.0, seed=s)
            M.add("ricochet", battle.ricochet(seed=s), vs - 0.45, -2.0, seed=s)
        M.add("radio_squelch_in", battle.radio_squelch_in(seed=s, dur=0.10), vs - 0.11 - R["squelch_gap"],
              R["bat_squelch_in_db"], seed=s, end=vs - R["squelch_gap"])
        st = _long_bed(battle.radio_static, max(0.2, lv + 0.16), 12.0, s)
        M.add("radio_static", st, vs - 0.10, R["bat_static_db"], mode="act", bus="fixed",
              cap_db=R["bat_static_cap_db"], role="sous", seed=s, end=ve + 0.06, loss=6.0)
        M.add("radio_squelch_out", battle.radio_squelch_out(seed=s), ve + 0.03, -6.0, seed=s,
              role="apres")
        if var == 0:
            M.add("ricochet", battle.ricochet(seed=s + 1), ve + 0.24, -1.0, seed=s + 1, role="apres")
        elif var == 1:
            M.add("distant_explosion", battle.distant_explosion(seed=s, dur=0.6, distance=0.2),
                  ve + 0.22, +3.0, seed=s, role="apres")
        else:
            M.add("mg_burst_near", battle.mg_burst_near(seed=s, shots=4, rate=12.0), ve + 0.22, -1.0,
                  seed=s, role="apres")

    elif scene == "alerte":
        M.add("engine_roar", _long_bed(battle.engine_roar, total + 0.05, 10.0, s, rev=1.45, swell=0.6), 0.0,
              -14.0, mode="act", role="sous", seed=s, loss=10.0)
        M.add("alarm_klaxon", pre["klaxon"], 0.0, -2.0, seed=s, end=vs - 0.01)
        if var == 0:
            w = battle.incoming_whistle(seed=s, dur=min(0.95, tail - 0.04))
            M.add("incoming_whistle", w, ve + 0.03, +4.0, seed=s, role="apres")
        elif var == 1:
            if R.get("alerte_v1_explosion", True):   # explosion proche + ricochet : fin distincte du canon
                M.add("distant_explosion", battle.distant_explosion(seed=s, dur=0.6, distance=0.2),
                      ve + 0.08, +3.0, seed=s, role="apres")
                M.add("ricochet", battle.ricochet(seed=s), ve + 0.36, -1.0, seed=s, role="apres")
            else:
                M.add("impact_boom", cine.impact_boom(seed=s, dur=0.8), ve + 0.12, +4.0, seed=s,
                      role="apres")
        else:
            M.add("cannon_shot", foley.cannon_shot(seed=s + 1, distance=0.12, tail=0.65), ve + 0.12,
                  +4.0, seed=s + 1, role="apres")

    # ---- voix dans le mix
    vstem = np.zeros(n)
    vv = v[: n - i0]
    vstem[i0: i0 + len(vv)] = vv

    # ---- ducking : gain 1 hors voix, D pendant la voix (descente 70 ms avant, remontée 90 ms après)
    def duck_env(d_db: float) -> np.ndarray:
        d = 10 ** (d_db / 20)
        e = np.ones(n)
        a = int(0.07 * SR); r = int(0.09 * SR)
        e[i0:i1] = d
        ja = max(0, i0 - a)
        e[ja:i0] = 1.0 + (d - 1.0) * _cos_ramp(a)[a - (i0 - ja):]
        jr = min(n, i1 + r)
        e[i1:jr] = d + (1.0 - d) * _cos_ramp(r)[: jr - i1]
        return e

    kv = k_weight(vstem)
    sv = signal.sosfilt(_sos_speech(), vstem)
    d_db = (R["duck0_engine_db"] if scene in ("tir", "alerte") else -8.0) - (1.0 - k) * 6.0
    boost_db = 0.0
    local = np.ones(n)                    # creux locaux du fond (fenêtres de 100 ms trop chargées)
    # bus non baissé (grésillement radio) : aussi fort que demandé, mais il doit laisser à lui seul 3 dB de
    # marge sur les deux rapports voix / fond (sinon la baisse du reste du fond ne pourrait plus rien)
    fix_db = 0.0
    if np.any(M.fixed):
        for _ in range(6):
            fx = M.fixed * 10 ** (fix_db / 20)
            r1, _ = _voice_ratio(kv, k_weight(fx), i0, i1)
            r2, _ = _voice_ratio(sv, signal.sosfilt(_sos_speech(), fx), i0, i1)
            need = max(RATIO_MIN + 3.0 - r1, RATIO_SPEECH_MIN + 3.0 - r2)
            if need <= 0.05:
                break
            fix_db -= need
    fixed = M.fixed * 10 ** (fix_db / 20)
    for _pass in range(5):
        # saturation douce du bus des effets à +4 dB au-dessus de la crête de la voix : les pointes
        # des coups (canon, impacts) sont arrondies ici, pas rabotées par le limiteur final
        cap_bus = vpeak * 10 ** (4.0 / 20)
        busd = cap_bus * np.tanh(M.duck * 10 ** (boost_db / 20) / cap_bus)
        for _ in range(14):
            bed = (busd * duck_env(d_db) + fixed) * local
            rmin, rmean = _voice_ratio(kv, k_weight(bed), i0, i1)
            rsp, _ = _voice_ratio(sv, signal.sosfilt(_sos_speech(), bed), i0, i1)
            need = max(RATIO_MIN - rmin, RATIO_SPEECH_MIN - rsp)
            if need <= 0 or d_db <= -40.0:
                break
            d_db -= max(0.5, min(need + 0.3, 6.0))
        for _ in range(10):
            dip, _r100 = _local_dip(kv, k_weight(bed), i0, i1)
            if dip is None:
                break
            local *= dip
            bed = (busd * duck_env(d_db) + fixed) * local
        mix = vstem + bed
        # Où la voix atterrira-t-elle une fois le fichier calé à target_lufs ? Si l'habillage est trop
        # clairsemé, la sonie intégrée tire la voix au-dessus de -14,6 LUFS et le limiteur l'écrase :
        # on remonte alors le bus des effets hors voix (4,5 dB au plus) plutôt que la voix.
        voice_at = target_lufs - (lufs(mix) - VREF_DB)
        if voice_at <= -14.6 or boost_db >= 4.5 or _pass == 4:   # (aussi quand intensity < 1 : correction)
            break
        boost_db = min(4.5, boost_db + min(1.5, voice_at + 14.6 + 0.3))
    mix = highpass_zp(mix, 60.0)

    # ---- fondus de bord : entrée 4 ms, queue en fondu
    f_out = int(min(0.35, max(0.12, 0.5 * tail)) * SR)
    edge = np.ones(n)
    edge[:176] = _cos_ramp(176)
    edge[-f_out:] = _cos_ramp(f_out)[::-1]
    mix *= edge
    mix = np.nan_to_num(mix)

    y, g, lim_db = master(mix, target_lufs, ceiling_db)
    y = np.nan_to_num(y).astype(np.float32)
    vfin = vstem * edge * g
    kvf, kbf = k_weight(vfin), k_weight(bed * edge * g)
    rmin, rmean = _voice_ratio(kvf, kbf, i0, i1)
    rsp, _ = _voice_ratio(signal.sosfilt(_sos_speech(), vfin), signal.sosfilt(_sos_speech(), bed * edge * g), i0, i1)
    q100 = _ratio_100(kvf, kbf, i0, i1)
    r100 = float(q100[1][q100[2]].min()) if q100 is not None and q100[2].any() else rmin
    lim_voice = float(-20 * math.log10(max(float(np.min(g[i0:i1])) / max(float(np.max(g)), 1e-12), 1e-9)))
    info = {
        "scene": scene, "seed": seed, "sound_seed": s, "variant": var, "variant2": var2,
        "intensity": round(k, 3), "sr": SR, "dur_s": round(n / SR, 3),
        "intro_s": round(vs, 3), "tail_s": round(n / SR - ve, 3),
        "voice_start_s": round(vs, 3), "voice_end_s": round(ve, 3), "voice_len_s": round(lv, 3),
        "voice_fx": [[a_, b_] for a_, b_ in voice_fx],
        "events": M.events, "duck_db": round(d_db, 1), "bus_boost_db": round(boost_db, 2),
        "voice_bed_ratio_min_db": round(rmin, 1), "voice_bed_ratio_mean_db": round(rmean, 1),
        "voice_bed_ratio_speech_min_db": round(rsp, 1), "voice_bed_ratio_100ms_min_db": round(r100, 1),
        "local_dip_max_db": round(float(-20 * math.log10(max(float(local.min()), 1e-9))), 1),
        "limiter_voice_max_db": round(lim_voice, 2), "voice_i0": i0, "voice_i1": i1,
        "fixed_bus_trim_db": round(fix_db, 1),
        "voice_lufs_in_mix": round(active_db(vfin[i0:i1]), 2),
        "lufs": round(lufs(y), 2), "peak_dbfs": round(20 * math.log10(max(float(np.max(np.abs(y))), 1e-9)), 2),
        "true_peak_db": round(true_peak_db(y), 2), "limiter_max_db": round(lim_db, 2),
        "nan": bool(not np.all(np.isfinite(y))),
    }
    if return_stems:
        info["_premaster"] = mix
        info["_voice"] = (vstem * edge).astype(np.float32)
        info["_bed"] = (bed * edge).astype(np.float32)
    return y, info


def seed_for(nation: str, n: int) -> int:
    """Graine d'une réplique : dérivée de la nation et du numéro, donc différente pour chaque réplique.
    seed % 3 (variante de recette) tourne avec le numéro à l'intérieur d'une nation."""
    nations = ("usa", "uk", "germany", "ussr", "france", "italy", "sweden", "japan", "china", "israel")
    ni = nations.index(nation) if nation in nations else (sum(map(ord, nation)) % 89) + 10
    return 1000 * (ni + 1) + int(n)
