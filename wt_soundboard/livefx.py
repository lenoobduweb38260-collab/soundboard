"""Effet radio en direct sur la voix du micro (talkie-walkie / radio de char).

``RadioVoice.process`` est appelé dans le callback audio, bloc par bloc. Tout est calculé
échantillon par échantillon (filtres à état, compteurs entiers, tirages aléatoires alignés sur les
échantillons) : le résultat ne dépend pas de la taille des blocs. Aucun tampon d'anticipation.

La chaîne de la voix est calculée en une seule passe par bloc ; seuls le suivi de niveau, le fondu de
la porte et le bruit sont découpés aux instants où la porte s'ouvre ou se ferme.

scipy n'est importé que dans ``RadioVoice.__init__`` (jamais à l'import de ce module).
"""
from __future__ import annotations

import importlib.util
import math

import numpy as np

__all__ = ["RadioVoice", "LiveFxError", "available", "MAX_BLOCK", "GATE_HOLD"]

MAX_BLOCK = 8192                 # au-delà, le bloc est traité par morceaux (même résultat)
_USE_CORE = True                 # False : toujours passer par scipy.signal.lfilter (voir _pick_lfilter)

# --- réglages du son (voir les commentaires de RadioVoice._run et _noise) -------------------------
_BAND = (241.0, 4239.0)          # 2 étages Butterworth d'ordre 2 en série -> -3 dB à 300 et 3400 Hz
_RES = ((1000.0, 2.2, 6.0), (2600.0, 2.8, 5.0), (520.0, 1.6, -3.0))   # résonances (Hz, Q, dB à amount=1)
_REF_PRIOR_DB = -32.0            # niveau de voix supposé avant d'avoir entendu parler
_REF_MIN_DB, _REF_MAX_DB = -50.0, -6.0
_REF_TAU = 0.7                   # s de PAROLE (le suivi de niveau est figé pendant les silences)
# Rodage (premières 0,7 s de parole après un démarrage ou un reset) : le niveau de la voix est la
# moyenne de tout ce qui a été entendu, pour que le premier mot sonne comme les suivants.
_REF_N0 = 0.005                  # poids (s) du niveau supposé au départ
_REF_BETA0 = 0.7                 # au début on n'a entendu que du fort : on vise un peu en dessous
_GM0_DB = 2.6                    # rattrapage typique (dB en puissance, x amount) avant de l'avoir mesuré
_COMP_T2 = 10 ** (-10.0 / 10)    # seuil du compresseur : 10 dB sous le niveau moyen de la voix
_COMP_SLOPE = 0.75               # à amount=1 : rapport 4:1
_MAKEUP = 1.32                   # gain de rattrapage : exp(_MAKEUP * amount^0,65), soit +11,5 dB à amount=1
_SAT_DRIVE, _SAT_ASYM = 0.6, 0.15
_KNEE, _CEIL = 0.80, 0.98        # limiteur doux : rien en dessous de 0,80, jamais plus de 0,98
_LIM_FADE = 0.05                 # sous cet amount le limiteur s'efface (genou et plafond -> 1,0 à amount=0)
# s de maintien de la porte après la dernière syllabe : une pause normale entre deux groupes de
# mots (~0,5 s) ne ferme pas le canal (pas de « pschit… clic » au milieu d'une phrase). Le
# mixeur (audio.VOICE_HOLD) garde le même maintien pour « tu parles ».
GATE_HOLD = 0.7
_HOLD = GATE_HOLD
_TRACK_HOLD = 0.25               # s : le niveau de la voix n'est suivi que si on a parlé il y a moins que ça
_GATE_UP, _GATE_DOWN = 0.006, 0.040
_PAD = 0.006
# Bruit de fond pendant une pause (porte encore ouverte) : le rattrapage de niveau de l'effet
# (jusqu'à +8 dB) ne s'applique qu'à ce qui est proche du niveau de la voix. Ce qui est plus de
# _QUIET_HI dB sous la voix en reçoit de moins en moins, et plus du tout à _QUIET_LO dB :
# le souffle du micro ne « respire » plus entre les mots.
_QUIET_TAU = 0.030               # s : lissage de l'enveloppe qui décide (pas de gain qui vibre)
_QUIET_HI, _QUIET_LO = -14.0, -24.0
_HISS = 10 ** (-20.0 / 20)       # souffle à crackle=1, par rapport au niveau de la voix
_CRK_AMP = 1.0                   # crête d'un craquement moyen (x niveau de la voix) à crackle=1
_CRK_RATE = (8.0, 28.0, 500.0)    # craquements/s : fond, suivi de la voix, pendant une « friture »
_BURST_RATE, _BURST_TAU = 2.0, 0.012
_PARAM_RAMP = 0.06               # s pour passer un réglage de 0 à 1 (pas de clic)


class LiveFxError(RuntimeError):
    """L'effet en direct ne peut pas démarrer (message en français, montrable tel quel)."""


def available() -> bool:
    """Vrai si l'effet radio peut fonctionner (scipy est installé). Ne charge pas scipy."""
    try:
        return importlib.util.find_spec("scipy") is not None
    except Exception:
        return False


def _clamp01(v: float) -> float:
    v = float(v)
    return 0.0 if not v > 0.0 else (1.0 if v > 1.0 else v)


def _clamp_db(v: float) -> float:
    v = float(v)
    return min(0.0, max(-80.0, v)) if v == v else -40.0


def _pick_lfilter(signal):
    """Rend ``f(b, a, x, zi) -> (y, zf)``.

    Sur des blocs de quelques ms, ``scipy.signal.lfilter`` passe les 2/3 de son temps à vérifier
    ses arguments. On appelle donc directement son noyau de calcul quand il est là ET qu'il rend
    exactement la même chose (vérifié ici) ; sinon on garde ``lfilter`` (plus lent, même son).
    """
    def public(b, a, x, zi):
        return signal.lfilter(b, a, x, zi=zi)

    try:
        if not _USE_CORE:
            return public
        from scipy.signal import _sigtools
        core = _sigtools._linear_filter
        b = np.array([0.2, 0.3, 0.1])
        a = np.array([1.0, -0.5, 0.2])
        x = np.linspace(-1.0, 1.0, 16) ** 3
        z = np.array([0.1, -0.2])
        y1, z1 = signal.lfilter(b, a, x, zi=z)
        y2, z2 = core(b, a, x, -1, z)
        if (np.array_equal(y1, y2) and np.array_equal(z1, z2) and y2.dtype == np.float64
                and z[0] == 0.1 and z[1] == -0.2):
            return lambda b, a, x, zi: core(b, a, x, -1, zi)
    except Exception:
        pass
    return public


class RadioVoice:
    """Traite la voix du micro bloc par bloc, en direct.

    ``amount`` : force de l'effet radio (0 = voix inchangée bit à bit, 1 = radio très marquée).
    ``crackle`` : grésillement (souffle + craquements), seulement pendant que tu parles.
    ``squelch`` : clic d'ouverture et « pschit » de fermeture, comme un talkie-walkie.
    ``threshold_db`` : niveau à partir duquel on considère que tu parles (dBFS, voix filtrée).

    Fils : ``process`` dans le callback audio (un seul fil) ; ``set``, ``reset`` et la lecture des
    propriétés depuis n'importe quel fil, sans verrou.
    """

    def __init__(self, samplerate: int, *, amount: float = 0.6, crackle: float = 0.5,
                 squelch: bool = True, seed: int | None = None, threshold_db: float = -40.0):
        try:
            from scipy import signal
        except Exception as exc:
            raise LiveFxError("L'effet radio ne marche pas sur ce PC : il manque un morceau de "
                              "l'appli. Retélécharge-la.") from exc
        try:
            sr = int(samplerate)
        except (TypeError, ValueError, OverflowError):
            sr = 0
        if not 8000 <= sr <= 192000:
            raise LiveFxError(f"L'effet radio ne sait pas travailler à {samplerate} Hz.")
        self.samplerate = sr
        self._lfilter = _pick_lfilter(signal)
        nyq = 0.45 * sr

        def lp1(tau: float) -> tuple[np.ndarray, np.ndarray, float]:
            rho = math.exp(-1.0 / (tau * sr))
            return np.array([1.0 - rho]), np.array([1.0, -rho]), rho

        def band(lo: float, hi: float, order_hi: int = 2) -> tuple[np.ndarray, np.ndarray]:
            bh, ah = signal.butter(2, min(lo, nyq / 4), "highpass", fs=sr)
            bl, al = signal.butter(order_hi, min(hi, nyq), "lowpass", fs=sr)
            return np.polymul(bh, bl), np.polymul(ah, al)

        # voix : passe-bande (utilisé 2 fois), résonances (3 passe-bande en parallèle, un seul filtre)
        self._bp_b, self._bp_a = band(*_BAND)
        secs = []
        for f0, q, db in _RES:
            w0 = 2 * math.pi * min(f0, nyq) / sr
            al = math.sin(w0) / (2 * q)
            g = 10 ** (db / 20) - 1.0
            secs.append((g * np.array([al, 0.0, -al]) / (1 + al),
                         np.array([1 + al, -2 * math.cos(w0), 1 - al]) / (1 + al)))
        den = np.array([1.0])
        for _, a_ in secs:
            den = np.polymul(den, a_)
        num = np.zeros(len(den))
        for i, (b_, _) in enumerate(secs):
            t = b_
            for j, (_, a_) in enumerate(secs):
                if j != i:
                    t = np.polymul(t, a_)
            num[:len(t)] += t
        self._res_b, self._res_a = num, den
        self._env_b, self._env_a, _ = lp1(0.008)
        self._es_b, self._es_a, _ = lp1(_QUIET_TAU)
        self._ref_b, self._ref_a, self._ref_rho = lp1(_REF_TAU)
        self._lv_n0 = max(1, int(round(_REF_N0 * sr)))
        self._lv_N = max(0, int(round(1.0 / (1.0 - self._ref_rho))) - self._lv_n0)   # durée du rodage
        self._gm0 = math.log(10.0) / 10.0 * _GM0_DB
        self._df_b, self._df_a, _ = lp1(0.004)
        self._ds_b, self._ds_a, _ = lp1(0.120)
        self._gs_b, self._gs_a, self._gs_rho = lp1(0.002)
        self._sat_o = math.tanh(_SAT_ASYM)
        self._ref_prior = 10 ** (_REF_PRIOR_DB / 10)
        self._ref_lo, self._ref_hi = 10 ** (_REF_MIN_DB / 10), 10 ** (_REF_MAX_DB / 10)

        # bruit : un seul passe-bande pour le souffle, les craquements et les clics
        self._nz_b, self._nz_a = band(400.0, 3400.0, 4)      # coupe raide en haut : le bruit reste dans la bande
        imp = np.zeros(int(0.08 * sr))
        imp[0] = 1.0
        h = signal.lfilter(self._nz_b, self._nz_a, imp)
        hiss_unit = 1.0 / (math.sqrt(1.0 / 12.0) * math.sqrt(float(np.dot(h, h))))   # souffle de valeur efficace 1
        click_unit = 1.0 / float(np.max(np.abs(h)))                                    # impulsion de crête 1
        self._hiss_g = _HISS * hiss_unit
        self._crk_g = _CRK_AMP * click_unit
        self._rate = tuple(r / sr for r in _CRK_RATE)
        self._trig_t = 0.5 - _BURST_RATE / sr
        rho_b = math.exp(-1.0 / (_BURST_TAU * sr))
        self._be_b, self._be_a = np.array([1.0]), np.array([1.0, -rho_b])

        # porte (compteurs entiers : fondus exacts quel que soit le découpage)
        self._hold_n = max(1, int(round(_HOLD * sr)))
        self._track_n = max(1, int(round(_TRACK_HOLD * sr)))
        up_n, dn_n = max(1, int(round(_GATE_UP * sr))), max(1, int(round(_GATE_DOWN * sr)))
        self._c_max, self._c_up, self._c_dn = up_n * dn_n, dn_n, up_n
        self._pad_n = max(2, int(round(_PAD * sr)))
        self._fade_n = dn_n
        self._ramp_n = max(1, int(round(_PARAM_RAMP * sr)))

        # clic d'ouverture + bouffée de souffle qui s'éteint (85 ms)
        n_op = min(int(round(0.085 * sr)), self._hold_n)
        t = np.arange(n_op) / sr
        env = (1 - np.exp(-t / 0.002)) * np.where(t < 0.022, 1.0, np.exp(-(t - 0.022) / 0.016))
        env *= np.clip((n_op - np.arange(n_op)) / max(1.0, 0.005 * sr), 0.0, 1.0)
        self._op_tab = 0.26 * hiss_unit * env
        self._op_clicks = ((0, 1.1 * click_unit),)
        # « pschit » de fermeture : souffle qui enfle un peu, coupé net, petit clic (105 ms)
        n_cl = int(round(0.105 * sr))
        n_cut = n_cl - max(2, int(round(0.004 * sr)))
        t = np.arange(n_cl) / sr
        env = (1 - np.exp(-t / 0.003)) * (0.7 + 0.3 * np.clip(np.arange(n_cl) / n_cut, 0.0, 1.0))
        env *= np.clip((n_cut - np.arange(n_cl)) / max(1.0, 0.001 * sr), 0.0, 1.0)
        self._cl_tab = 0.26 * hiss_unit * env
        self._cl_clicks = ((0, 0.45 * click_unit), (n_cut, -0.9 * click_unit))

        # tampons de travail
        self._x = np.zeros(MAX_BLOCK)
        self._y = np.zeros(MAX_BLOCK)
        self._w = np.zeros(MAX_BLOCK)
        self._u = np.zeros(MAX_BLOCK)
        self._u2 = np.zeros(MAX_BLOCK)
        self._pin = np.zeros(MAX_BLOCK)
        self._pout = np.zeros(MAX_BLOCK)
        self._rp = np.zeros(MAX_BLOCK)
        self._lam = np.zeros(MAX_BLOCK)
        self._nzb = np.zeros(MAX_BLOCK)
        self._ari = np.arange(1, MAX_BLOCK + 1, dtype=np.int64)

        self._entropy = np.random.SeedSequence(seed).entropy    # graine None : tirée une fois, gardée
        self._amount = _clamp01(amount)
        self._crackle = _clamp01(crackle)
        self._squelch = bool(squelch)
        self._threshold_db = _clamp_db(threshold_db)
        self._req_ka = int(round(self._amount * self._ramp_n))
        self._req_kc = int(round(self._crackle * self._ramp_n))
        self._req_th = 10 ** (self._threshold_db / 20)
        self._pending_reset = False
        self._do_reset()

    # ------------------------------------------------------------------ réglages
    @property
    def amount(self) -> float:
        return self._amount

    @property
    def crackle(self) -> float:
        return self._crackle

    @property
    def squelch(self) -> bool:
        return self._squelch

    @property
    def threshold_db(self) -> float:
        return self._threshold_db

    @property
    def talking(self) -> bool:
        """Vrai pendant que tu parles (porte ouverte). À jour seulement tant que ``process`` est appelé."""
        return self._open and not self._pending_reset

    def set(self, *, amount: float | None = None, crackle: float | None = None,
            squelch: bool | None = None, threshold_db: float | None = None) -> None:
        """Change un réglage pendant que ça tourne (appliqué en douceur au bloc suivant)."""
        if amount is not None:
            self._amount = _clamp01(amount)
            self._req_ka = int(round(self._amount * self._ramp_n))
        if crackle is not None:
            self._crackle = _clamp01(crackle)
            self._req_kc = int(round(self._crackle * self._ramp_n))
        if squelch is not None:
            self._squelch = bool(squelch)
        if threshold_db is not None:
            self._threshold_db = _clamp_db(threshold_db)
            self._req_th = 10 ** (self._threshold_db / 20)

    def reset(self) -> None:
        """Remet l'effet à zéro (filtres, porte, hasard). Pris en compte au prochain bloc.

        À appeler quand on coupe l'effet (``talking`` repasse à False tout de suite) : il repartira
        propre quand on le rallumera.
        """
        self._pending_reset = True

    def _do_reset(self) -> None:
        self._pending_reset = False
        s1, s2 = np.random.SeedSequence(self._entropy).spawn(2)
        self._rng_h = np.random.Generator(np.random.PCG64(s1))
        self._rng_c = np.random.Generator(np.random.PCG64(s2))
        self._z_bp1 = np.zeros(4)
        self._z_bp2 = np.zeros(4)
        self._z_res = np.zeros(len(self._res_a) - 1)
        self._z_env = np.zeros(1)
        self._z_es = np.zeros(1)
        self._z_df = np.zeros(1)
        self._z_ds = np.zeros(1)
        self._z_gs = np.array([self._gs_rho])                      # gain lissé = 1 au départ
        self._z_pin = np.array([self._ref_rho * self._ref_prior])   # niveau de la voix (puissance)
        self._z_pout = np.array([self._ref_rho * self._ref_prior])  # niveau après effet
        self._z_nz = np.zeros(len(self._nz_a) - 1)
        self._z_be = np.zeros(1)
        self._ka = self._ka_t = self._req_ka        # amount (entier / _ramp_n) : courant, cible
        self._kc = self._kc_t = self._req_kc
        self._open = False        # porte ouverte (on parle)
        self._lv_n = 0            # échantillons de parole entendus depuis le départ (plafonné : rodage)
        self._below = 0           # échantillons consécutifs sous le seuil bas
        self._since = 1 << 40     # échantillons depuis le dernier passage au-dessus du seuil bas
        self._tracking = False    # le bloc d'avant suivait le niveau de la voix
        self._c = 0               # fondu de la porte (0.._c_max)
        self._act = 0             # échantillons de bruit restant à produire après la fermeture
        self._op = -1             # position dans le clic d'ouverture (-1 : inactif)
        self._cl = -1             # position dans le « pschit » de fermeture
        self._zeroed = True       # tous les filtres de la voix sont à zéro

    # ------------------------------------------------------------------ traitement
    def process(self, block: np.ndarray, out: np.ndarray | None = None) -> np.ndarray:
        """Bloc mono float32 (n,) -> bloc traité (n,), même longueur. État conservé entre blocs."""
        x = np.asarray(block)
        if x.ndim != 1:
            x = x.reshape(len(x), -1).mean(axis=1) if x.ndim == 2 and x.size else x.reshape(-1)
        n = x.shape[0]
        if out is None or out.shape != (n,):
            out = np.empty(n, dtype=np.float32)
        if self._pending_reset:
            self._do_reset()
        for i in range(0, n, MAX_BLOCK):
            self._chunk(x[i:i + MAX_BLOCK], out[i:i + MAX_BLOCK])
        return out

    def _chunk(self, xin: np.ndarray, out: np.ndarray) -> None:
        n = xin.shape[0]
        x = self._x[:n]
        x[:] = xin
        e = float(np.dot(x, x))
        if not e <= 64.0 and not max(float(x.max()), -float(x.min())) <= 8.0:
            # NaN, infini ou valeur absurde (> 8) : on nettoie, échantillon par échantillon
            np.nan_to_num(x, copy=False, nan=0.0, posinf=8.0, neginf=-8.0)
            np.clip(x, -8.0, 8.0, out=x)
            e = float(np.dot(x, x))
        self._ka_t, self._kc_t = self._req_ka, self._req_kc
        th_on = self._req_th
        if not self._open and self._act == 0:
            self._kc = self._kc_t              # aucun bruit en cours : rien à lisser
        if (e == 0.0 and self._zeroed and not self._open and self._act == 0
                and self._ka == self._ka_t and self._kc == self._kc_t):
            if self._ka == 0:
                out[:] = x                     # amount = 0 : même un « -0.0 » passe tel quel
            else:
                out[:] = 0.0                   # silence complet : rien à calculer
            return
        lf = self._lfilter
        ari = self._ari[:n]
        bp1, self._z_bp1 = lf(self._bp_b, self._bp_a, x, self._z_bp1)
        mag = np.abs(bp1, out=self._w[:n])
        env, self._z_env = lf(self._env_b, self._env_a, mag, self._z_env)
        slow, self._z_es = lf(self._es_b, self._es_a, mag, self._z_es)
        open0 = self._open
        toggles = self._gate(env, n, th_on, 0.5 * th_on)
        cuts = (*toggles, n) if toggles else None      # fins des tronçons où la porte ne change pas
        # réglage `amount` : rampe entière (1 pas par échantillon), jamais de saut
        ka0, kat = self._ka, self._ka_t
        if ka0 == kat:
            a = ka0 / self._ramp_n
            nb = 0 if ka0 == 0 else n          # à partir de nb : amount = 0, la voix passe telle quelle
            mk = math.exp(_MAKEUP * a ** 0.65)
        else:
            ka = np.minimum(ka0 + ari, kat) if kat > ka0 else np.maximum(ka0 - ari, kat)
            self._ka = int(ka[-1])
            a = ka * (1.0 / self._ramp_n)
            nb = ka0 if kat == 0 and ka0 < n else n
            mk = np.exp(_MAKEUP * a ** 0.65)
        wf = a * (2.0 - a)                         # dosage des filtres : 1 - (1 - a)^2
        # 1) bande étroite (1er étage) + résonances de capsule
        y = x + wf * (bp1 - x)
        res, self._z_res = lf(self._res_b, self._res_a, y, self._z_res)
        y += a * res
        # 2) niveau moyen de la voix, suivi seulement pendant la parole (figé sinon) ; fondu de la porte
        rho = self._ref_rho
        full = self._lv_N
        cnt = self._lv_n
        warm = cnt < full                          # rodage : voir _track
        segs = self._segments(env, n, 0.5 * th_on, open0, toggles)
        if cuts is None:
            ramp = self._gate_ramp(n, open0)
        else:
            ramp = self._rp[:n]
            pos, op = 0, open0
            for t in cuts:
                if t > pos:
                    ramp[pos:t] = self._gate_ramp(t - pos, op)
                op = not op
                pos = t
        if segs is None:                           # tout le bloc pareil (suivi ou figé)
            if self._tracking:
                pin, self._z_pin = self._track(x * x, self._z_pin, cnt)
                lam = np.minimum((cnt + ari) * (1.0 / full), 1.0) if warm else None
            else:
                pin = float(self._z_pin[0]) / rho
                lam = cnt / full if warm else None
        else:
            sq = x * x
            pin = self._pin[:n]
            lam = self._lam[:n] if warm else None
            c = cnt
            for s0, s1, on in segs:
                if on:
                    pin[s0:s1], self._z_pin = self._track(sq[s0:s1], self._z_pin, c)
                    if warm:
                        lam[s0:s1] = np.minimum((c + ari[:s1 - s0]) * (1.0 / full), 1.0)
                    c = min(c + s1 - s0, full)
                else:
                    pin[s0:s1] = float(self._z_pin[0]) / rho
                    if warm:
                        lam[s0:s1] = c / full
        p = pin if lam is None else pin * (_REF_BETA0 + (1.0 - _REF_BETA0) * lam)
        if isinstance(p, float):
            ref = math.sqrt(min(max(p, self._ref_lo), self._ref_hi))
        else:
            ref = np.sqrt(np.clip(p, self._ref_lo, self._ref_hi))
        # 3) compression par rapport à ce niveau (détecteur rapide + lent -> léger pompage)
        v = y / ref
        v2 = v * v
        ef, self._z_df = lf(self._df_b, self._df_a, v2, self._z_df)
        es, self._z_ds = lf(self._ds_b, self._ds_a, v2, self._z_ds)
        g = np.maximum(ef, es)
        g *= 1.0 / _COMP_T2
        np.maximum(g, 1.0, out=g)
        np.log(g, out=g)
        g *= a * (-0.5 * _COMP_SLOPE)
        np.exp(g, out=g)
        g, self._z_gs = lf(self._gs_b, self._gs_a, g, self._z_gs)
        v *= g
        v *= mk
        # 4) saturation douce, puis 2e étage de bande (les harmoniques ne sortent pas de la bande)
        s = np.tanh(_SAT_DRIVE * v)                # asymétrique, pente 1 et valeur 0 exactes en 0 :
        s /= 1.0 + self._sat_o * s                 # (tanh(D.v + A) - tanh(A)) / (D.(1 - tanh(A)^2))
        s *= 1.0 / _SAT_DRIVE
        s -= v
        s *= a
        v += s
        bp2, self._z_bp2 = lf(self._bp_b, self._bp_a, v, self._z_bp2)
        bp2 -= v
        bp2 *= wf
        v += bp2
        v *= ref                                   # retour au niveau d'origine
        # 5) rattrapage : même niveau moyen qu'à l'entrée (mesuré pendant la parole)
        if segs is None:
            if self._tracking:
                pout, self._z_pout = self._track(v * v, self._z_pout, cnt)
                self._lv_n = min(cnt + n, full)
            else:
                pout = float(self._z_pout[0]) / rho
        else:
            vv = v * v
            pout = self._pout[:n]
            c = cnt
            for s0, s1, on in segs:
                if on:
                    pout[s0:s1], self._z_pout = self._track(vv[s0:s1], self._z_pout, c)
                    c = min(c + s1 - s0, full)
                else:
                    pout[s0:s1] = float(self._z_pout[0]) / rho
            self._lv_n = c
        ratio = (pin + 1e-12) / (pout + 1e-12)
        if lam is not None:                        # rodage : on part du rattrapage typique
            ratio = np.exp((1.0 - lam) * (self._gm0 * a) + lam * np.log(ratio))
        if isinstance(ratio, float):
            gm = math.sqrt(min(max(ratio, 0.25), 4.0))
        else:
            gm = np.sqrt(np.clip(ratio, 0.25, 4.0))
        gfix = 1.0 + np.minimum(a * 4.0, 1.0) * (gm - 1.0)
        v *= gfix
        # porte fermée : on retire le gain ajouté par l'effet (le bruit de fond du micro ne doit pas
        # ressortir plus fort qu'il n'est entré), en fondu avec la porte. Porte ouverte, on le
        # retire aussi en douceur sur ce qui est loin sous la voix (bruit de fond entre les mots).
        keep = self._keep_gain(slow, ref, ramp, n)
        if keep is not None:
            gc = np.maximum(mk * gfix, 1.0)
            v *= keep + (1.0 - keep) / gc
        # 6) grésillement / clics (seulement pendant la parole et la courte queue de fermeture)
        if cuts is None:
            k = n if open0 else min(n, self._act)
            nz = self._noise(k, open0, ef, ref, ramp) if k > 0 else None
        else:
            k = n
            nz = self._nzb[:n]
            nz[:] = 0.0
            pos, op = 0, open0
            for t in cuts:
                if t > pos:
                    kk = t - pos if op else min(t - pos, self._act)
                    if kk > 0:
                        nz[pos:pos + kk] = self._noise(kk, op, ef[pos:], ref if isinstance(ref, float) else ref[pos:],
                                                         ramp[pos:])
                if t < n:                          # la porte change d'état ici
                    op = not op
                    if op:
                        if self._squelch:
                            self._op = 0
                    elif self._squelch:
                        self._cl = 0
                        self._act = len(self._cl_tab) + self._pad_n
                    else:
                        self._act = self._fade_n + self._pad_n
                pos = t
        # 7) sortie : limiteur doux ; là où amount = 0, la voix d'origine, intacte
        yo = self._y[:n]
        if nb >= n:
            yo[:] = v
            if k > 0:
                yo[:k] += nz
            self._limit(yo, a)
        else:
            yo[:] = x
            if nb > 0:                             # fin de la rampe vers amount = 0
                yo[:nb] = v[:nb]
                kk = min(k, nb)
                if kk > 0:
                    yo[:kk] += nz[:kk]
                self._limit(yo[:nb], a[:nb])
            if k > nb:                             # on ne touche qu'aux échantillons qui reçoivent du bruit
                idx = np.flatnonzero(np.abs(nz[nb:k]) > 1e-9)
                if len(idx):
                    idx += nb
                    t = yo[idx] + nz[idx]
                    np.clip(t, -1.0, 1.0, out=t)
                    yo[idx] = t
        out[:] = yo
        if e == 0.0:                           # entrée muette : on éteint les queues minuscules
            zeroed = True
            for name in ("_z_bp1", "_z_env", "_z_es", "_z_res", "_z_df", "_z_ds", "_z_bp2"):
                z = getattr(self, name)
                if z.any():
                    if float(np.max(np.abs(z))) < 1e-25:
                        z[:] = 0.0
                    else:
                        zeroed = False
            self._zeroed = zeroed
        else:
            self._zeroed = False

    def _segments(self, env: np.ndarray, n: int, th_off: float, open0: bool,
                  toggles: list[int]) -> list[tuple[int, int, bool]] | None:
        """Où suivre le niveau de la voix : porte ouverte ET moins de ``_TRACK_HOLD`` après le
        dernier passage au-dessus du seuil bas (le silence d'une pause, porte encore ouverte,
        ne tire pas le niveau vers le bas). Rend des tronçons (début, fin, suivi), ou None si
        tout le bloc est pareil : ``self._tracking`` dit alors si on suit."""
        tn = self._track_n
        since0 = self._since
        ab = env >= th_off
        if not toggles and (not open0 or since0 + n < tn):
            # porte fermée tout le bloc (rien à suivre), ou ouverte et parole toute récente
            self._since = self._next_since(ab, since0, n)
            self._tracking = open0
            return None
        pos = self._ari[:n] - 1
        last = np.maximum.accumulate(np.where(ab, pos, -1))
        since = np.where(last >= 0, pos - last, since0 + pos + 1)
        self._since = int(min(int(since[-1]), 1 << 40))
        track = since < tn
        if toggles:
            gate = np.empty(n, dtype=bool)
            p, op = 0, open0
            for t in (*toggles, n):
                gate[p:t] = op
                op = not op
                p = t
            track &= gate
        change = np.flatnonzero(track[1:] != track[:-1]) + 1
        self._tracking = bool(track[-1])
        if not len(change):
            return None
        edges = (0, *change.tolist(), n)
        first = bool(track[0])
        return [(edges[i], edges[i + 1], first if i % 2 == 0 else not first)
                for i in range(len(edges) - 1)]

    @staticmethod
    def _next_since(ab: np.ndarray, since0: int, n: int) -> int:
        """Échantillons depuis le dernier passage au-dessus du seuil bas, à la fin du bloc."""
        idx = np.flatnonzero(ab)
        return int(min(since0 + n if not len(idx) else n - 1 - int(idx[-1]), 1 << 40))

    def _keep_gain(self, slow: np.ndarray, ref, ramp, n: int):
        """Part du rattrapage gardée (0..1, nombre ou tableau) ; None = tout (rien à faire).

        Porte fermée : 0. Porte ouverte : 1 près du niveau de la voix, 0 pour ce qui est plus de
        ``-_QUIET_LO`` dB en dessous (bruit de fond), en pente douce entre les deux.
        """
        if isinstance(ramp, float) and ramp == 0.0:
            return 0.0
        rel = slow / ref
        hi = 10.0 ** (_QUIET_HI / 20.0)
        if float(rel.min()) >= hi:
            return None if isinstance(ramp, float) else ramp   # tout près de la voix : rien à retirer
        rel = np.maximum(rel, 1e-6, out=self._u[:n])
        np.log10(rel, out=rel)
        rel *= 20.0
        rel -= _QUIET_LO
        rel *= 1.0 / (_QUIET_HI - _QUIET_LO)
        np.clip(rel, 0.0, 1.0, out=rel)
        rel *= ramp
        return rel

    def _gate(self, env: np.ndarray, n: int, th_on: float, th_off: float) -> list[int]:
        """Porte à hystérésis + maintien. Rend les indices où l'état change (ouvre/ferme)."""
        toggles: list[int] = []
        pos = 0
        hold = self._hold_n
        while pos < n:
            seg = env[pos:] if pos else env
            m = n - pos
            if not self._open:
                hits = seg > th_on
                if not hits.any():
                    break
                i = pos + int(hits.argmax())
                toggles.append(i)
                self._open = True
                self._below = 0
                pos = i + 1
                continue
            ab = seg >= th_off
            if self._below + m < hold:                         # ne peut pas se fermer dans ce bloc
                if ab[-1]:
                    self._below = 0
                elif ab.any():
                    self._below = int(ab[::-1].argmax())
                else:
                    self._below += m
                break
            p = np.concatenate(([-self._below - 1], np.flatnonzero(ab), [m + hold + 1]))
            k = int((np.diff(p) > hold).argmax())
            j = int(p[k]) + hold                               # 1er échantillon après `hold` sous le seuil
            if j >= m:
                self._below = m - 1 - int(p[-2])
                break
            toggles.append(pos + j)
            self._open = False
            self._below = 0
            pos = pos + j + 1
        return toggles

    def _track(self, p: np.ndarray, z: np.ndarray, cnt: int) -> tuple[np.ndarray, np.ndarray]:
        """Niveau moyen (puissance) de ``p``, état ``z``. Rend (niveau, nouvel état).

        Rodage (``cnt`` < durée du rodage) : moyenne de tout ce qui a été entendu depuis le départ,
        sinon le premier mot sortirait trop faible ou trop fort. Ensuite : moyenne glissante (0,7 s).
        Le passage de l'un à l'autre est continu (même poids pour le nouvel échantillon).
        """
        left = self._lv_N - cnt
        if left <= 0:
            return self._lfilter(self._ref_b, self._ref_a, p, z)
        m = len(p)
        j = min(m, left)
        w = self._lv_n0 + cnt
        y = np.cumsum(p[:j])
        y += float(z[0]) * (w / self._ref_rho)
        y /= w + self._ari[:j]
        z = np.array([self._ref_rho * float(y[-1])])
        if j == m:
            return y, z
        y2, z = self._lfilter(self._ref_b, self._ref_a, p[j:], z)
        return np.concatenate((y, y2)), z

    def _gate_ramp(self, m: int, open_: bool):
        """Fondu de la porte sur m échantillons (0 = fermée, 1 = ouverte) : nombre ou tableau."""
        cmax = self._c_max
        if open_:
            if self._c == cmax:
                return 1.0
            ca = np.minimum(self._c + self._c_up * self._ari[:m], cmax)
        elif self._c == 0:
            return 0.0
        else:
            ca = np.maximum(self._c - self._c_dn * self._ari[:m], 0)
        self._c = int(ca[-1])
        return ca * (1.0 / cmax)

    def _limit(self, y: np.ndarray, a) -> None:
        """Limiteur doux sans mémoire : identité sous le genou, plafonne à _CEIL.

        Sous amount = _LIM_FADE il s'efface peu à peu (genou et plafond glissent vers 1,0) : à
        amount = 0 la voix n'est plus touchée, et la bascule se fait sans saut.
        """
        ab = np.abs(y, out=self._w[:len(y)])
        if float(ab.max()) <= _KNEE:
            return
        if isinstance(a, float):
            t = min(a * (1.0 / _LIM_FADE), 1.0)
            knee = 1.0 - (1.0 - _KNEE) * t
            idx = np.flatnonzero(ab > knee)
            if not len(idx):
                return
            span = max((_CEIL - _KNEE) * t, 1e-12)        # plafond - genou
        else:
            t = np.minimum(a * (1.0 / _LIM_FADE), 1.0)
            knee = 1.0 - (1.0 - _KNEE) * t
            idx = np.flatnonzero(ab > knee)
            if not len(idx):
                return
            knee = knee[idx]
            span = np.maximum((_CEIL - _KNEE) * t[idx], 1e-12)
        y[idx] = np.copysign(knee + span * np.tanh((ab[idx] - knee) / span), y[idx])

    def _noise(self, k: int, open_: bool, follow: np.ndarray, ref, ramp) -> np.ndarray:
        """k échantillons de souffle + craquements + clics, déjà au bon niveau."""
        lf = self._lfilter
        ari = self._ari[:k]
        white = self._rng_h.random(out=self._u[:k])     # un flux par usage : tirages alignés sur les échantillons
        white -= 0.5
        u = self._rng_c.random(out=self._u2[:k])
        if not isinstance(ramp, float):
            ramp = ramp[:k]                             # fondu de la porte (voir _gate_ramp)
        # réglage `crackle` : rampe entière
        if self._kc == self._kc_t:
            c = self._kc / self._ramp_n
        else:
            if self._kc_t > self._kc:
                kc = np.minimum(self._kc + ari, self._kc_t)
            else:
                kc = np.maximum(self._kc - ari, self._kc_t)
            self._kc = int(kc[-1])
            c = kc * (1.0 / self._ramp_n)
        base = ramp * c
        # « fritures » : courtes rafales pendant lesquelles les craquements se resserrent
        trig = (white > self._trig_t) + 1e-20
        benv, self._z_be = lf(self._be_b, self._be_a, trig, self._z_be)
        pre = white * (base * self._hiss_g)
        silent = isinstance(base, float) and base == 0.0
        idle = silent and self._op < 0 and self._cl < 0      # rien à filtrer sur ce tronçon
        if not silent:
            r0, r1, rb = self._rate
            lam = np.minimum(follow[:k], 4.0)
            lam *= r1
            lam += r0
            benv *= rb
            lam += benv
            hit = u < lam
            if hit.any():
                idx = np.flatnonzero(hit)
                q = 2.0 * u[idx] / lam[idx]               # uniforme sur [0, 2[
                neg = q >= 1.0
                q -= neg
                amp = np.minimum((q + 1e-9) ** -0.4, 3.0) * self._crk_g   # queue lourde, plafonnée
                amp[neg] *= -1.0
                pre[idx] += amp * (base if isinstance(base, float) else base[idx])
        # clic d'ouverture / « pschit » de fermeture
        if self._op >= 0:
            self._op = self._oneshot(pre, white, k, self._op, self._op_tab, self._op_clicks)
        if self._cl >= 0:
            self._cl = self._oneshot(pre, white, k, self._cl, self._cl_tab, self._cl_clicks)
        if idle and not self._z_nz.any():
            nz = pre                                         # que des zéros
        else:
            nz, self._z_nz = lf(self._nz_b, self._nz_a, pre, self._z_nz)
            if idle and float(np.max(np.abs(self._z_nz))) < 1e-25:
                self._z_nz[:] = 0.0                          # queue éteinte (pas de nombres dénormalisés)
        if not open_:
            left = self._act
            self._act = left - k
            if left == k:                             # fin exacte de la queue : plus rien à lisser
                self._kc = self._kc_t
            if left - k < self._pad_n:                    # fin de queue : retour à zéro exact
                nz *= np.minimum((left + 1 - ari) * (1.0 / self._pad_n), 1.0)
        nz *= ref if isinstance(ref, float) else ref[:k]
        return nz

    @staticmethod
    def _oneshot(pre: np.ndarray, white: np.ndarray, k: int, pos: int, tab: np.ndarray,
                 clicks: tuple[tuple[int, float], ...]) -> int:
        j = min(k, len(tab) - pos)
        pre[:j] += white[:j] * tab[pos:pos + j]
        for off, amp in clicks:
            if pos <= off < pos + j:
                pre[off - pos] += amp
        pos += j
        return pos if pos < len(tab) else -1
