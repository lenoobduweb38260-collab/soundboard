"""Effets dramatiques : habiller un son (canon, culasse, radio, cinéma…), 100 % calculés.

Aucun échantillon externe, aucun fichier écrit (sauf `write_default_pack`). Toutes les sorties sont
mono, float32, 44 100 Hz (sauf `normalize`, qui garde la fréquence qu'on lui donne).

    from wt_soundboard import fx
    y, sr = fx.apply_scene(x, sr, "tir", seed=0)          # la voix habillée (coup de canon, radio…)
    y, sr = fx.apply_voice_style(x, sr, "radio", 0.5)     # la voix seule, transformée
    y, sr = fx.generate("canon", seed=3)                  # un bruitage seul
    y = fx.normalize(x, sr)                               # niveau homogène (-16 LUFS)
    fx.write_default_pack(dossier)                        # bruitages de rechargement sans voix

Importer ce module ne charge PAS scipy : les dictionnaires de libellés (SCENES, VOICE_STYLES, EFFECTS,
DEFAULT_PACK) sont disponibles tout de suite ; scipy n'est chargé qu'au premier calcul.
Toute erreur prévisible lève `FxError` avec un message en français simple, à montrer tel quel.
Même entrée + même graine = même sortie.
"""
from __future__ import annotations

import math
import os
from pathlib import Path
from typing import Any, Iterable

import numpy as np

from . import _sp

__all__ = ["SR", "MAX_SECONDS", "FxError", "SCENES", "VOICE_STYLES", "EFFECTS", "DEFAULT_PACK",
           "available", "apply_scene", "apply_voice_style", "generate", "normalize",
           "write_default_pack"]

SR = 44100
MAX_SECONDS = 30.0          # durée maximale d'un son à habiller


class FxError(ValueError):
    """Erreur d'effet ; le message est en français simple et peut être montré à l'utilisateur."""


# ---------------------------------------------------------------------------------------------
# Libellés (français simple) — disponibles sans scipy
# ---------------------------------------------------------------------------------------------
SCENES: dict[str, dict[str, str]] = {
    "tir": {
        "label": "Coup de canon",
        "desc": "Le canon tire, la culasse claque, puis ta voix passe à la radio sur le bruit du moteur."},
    "cinema": {
        "label": "Film de guerre",
        "desc": "Une montée de tension ou des tambours, un gros choc, puis ta voix avec un peu d'écho."},
    "bataille": {
        "label": "En pleine bataille",
        "desc": "Des tirs et des explosions autour de toi, un clic de radio, ta voix au milieu du combat."},
    "alerte": {
        "label": "Alerte !",
        "desc": "Une alarme retentit, ta voix est pressée, puis un obus tombe ou une explosion éclate."},
}

# clé -> (nom de l'effet dans voicefx, libellé, description)
_STYLES: dict[str, tuple[str, str, str]] = {
    "radio": ("intercom", "Radio du char",
              "Ta voix comme dans la radio du char : plus étroite et un peu saturée."),
    "urgence": ("urgency", "Voix pressée",
                "Ta voix plus tendue et un peu plus rapide, comme en plein combat."),
    "chef": ("commander", "Chef de char",
             "Ta voix plus grave et plus posée, comme celle du chef."),
    "megaphone": ("megaphone", "Mégaphone",
                  "Ta voix dans un haut-parleur, avec un petit écho derrière."),
    "double": ("doubled", "Voix doublée",
               "Ta voix plus épaisse, comme si deux personnes parlaient ensemble."),
    "sonne": ("shellshock", "Sonné par le tir",
              "Le début est étouffé avec un sifflement dans les oreilles, puis tout redevient normal."),
}
VOICE_STYLES: dict[str, dict[str, str]] = {
    k: {"label": v[1], "desc": v[2]} for k, v in _STYLES.items()}

# clé -> (module, fonction, réglages, groupe, libellé, description)
_SOURCES: dict[str, tuple[str, str, dict[str, Any], str, str, str]] = {
    "canon": ("foley", "cannon_shot", {}, "Char", "Coup de canon",
              "Un tir de canon de char, avec son écho qui roule."),
    "culasse": ("foley", "breech_clank", {}, "Char", "Culasse qui claque",
                "Le claquement d'acier de la culasse qui se ferme."),
    "douille": ("foley", "shell_casing", {}, "Char", "Douille qui tombe",
                "La douille vide tombe et rebondit sur le plancher."),
    "obus_pousse": ("foley", "ram_shell", {}, "Char", "Obus poussé dans le canon",
                    "L'obus glisse dans le canon et bute au fond."),
    "rechargement": ("foley", "reload_sequence", {}, "Char", "Rechargement complet",
                     "La douille tombe, l'obus est poussé, la culasse claque."),
    "tourelle": ("foley", "turret_servo", {}, "Char", "Moteur de tourelle",
                 "Le petit moteur qui fait tourner la tourelle."),
    "trappe": ("foley", "hatch_slam", {}, "Char", "Trappe qui claque",
               "La lourde trappe d'acier qui retombe."),
    "chenilles": ("foley", "track_clatter", {}, "Char", "Chenilles",
                  "Le cliquetis des chenilles quand le char avance."),
    "moteur": ("battle", "engine_roar", {}, "Char", "Moteur qui accélère",
               "Le gros moteur du char qui monte en régime."),
    "alarme": ("battle", "alarm_klaxon", {}, "Bataille", "Alarme",
               "Deux ou trois coups d'alarme de bord."),
    "rafale": ("battle", "mg_burst_near", {}, "Bataille", "Rafale de mitrailleuse",
               "Une rafale de mitrailleuse toute proche."),
    "rafale_loin": ("battle", "mg_burst_far", {}, "Bataille", "Rafale au loin",
                    "Une rafale de mitrailleuse entendue de loin."),
    "explosion": ("battle", "distant_explosion", {}, "Bataille", "Explosion",
                  "Une explosion sourde, un peu plus loin."),
    "ricochet": ("battle", "ricochet", {}, "Bataille", "Ricochet",
                 "Un tir qui rebondit sur le blindage et file en sifflant."),
    "obus": ("battle", "incoming_whistle", {}, "Bataille", "Obus qui arrive",
             "Un obus qui siffle en tombant, puis l'impact."),
    "bataille": ("battle", "battle_bed", {"dur": 3.0}, "Bataille", "Bruits de bataille",
                 "Trois secondes de combat au loin : tirs, explosions, moteur."),
    "tambour": ("cine", "war_drum", {}, "Cinéma", "Coup de tambour",
                "Un coup de gros tambour de guerre."),
    "tambours": ("cine", "war_drum_roll", {}, "Cinéma", "Roulement de tambours",
                 "Plusieurs coups de tambour de plus en plus forts."),
    "impact": ("cine", "impact_boom", {}, "Cinéma", "Gros impact",
               "Le gros choc grave des bandes-annonces."),
    "cuivres": ("cine", "braam", {}, "Cinéma", "Cuivres graves",
                "Le grand son de cuivres menaçant des bandes-annonces."),
    "montee": ("cine", "riser", {}, "Cinéma", "Montée de tension",
               "Un son qui monte, qui monte, et qui s'arrête net."),
    "final": ("cine", "sting_end", {}, "Cinéma", "Coup final",
              "Un coup sec qui résonne, pour finir une phrase."),
    "nappe": ("cine", "tension_drone", {}, "Cinéma", "Fond inquiétant",
              "Un fond sombre et inquiétant de deux secondes et demie."),
    "radio_clic": ("battle", "radio_squelch_in", {}, "Radio", "Clic de radio (début)",
                   "Le petit clic quand on appuie sur le bouton de la radio."),
    "radio_fin": ("battle", "radio_squelch_out", {}, "Radio", "Clic de radio (fin)",
                  "Le petit souffle coupé net quand on relâche le bouton."),
    "radio_gresil": ("battle", "radio_static", {}, "Radio", "Grésillement radio",
                     "Deux secondes de radio qui grésille."),
}
EFFECTS: dict[str, dict[str, str]] = {
    k: {"label": v[4], "desc": v[5], "group": v[3]} for k, v in _SOURCES.items()}

# Bruitages sans voix écrits par write_default_pack. "event" : à quel moment du jeu ils conviennent.
DEFAULT_PACK: dict[str, dict[str, str]] = {
    "rechargement": {
        "label": "Rechargement mécanique", "event": "reload",
        "desc": "La douille tombe, l'obus est poussé, la culasse claque, la tourelle se replace."},
    "tir_culasse": {
        "label": "Canon puis culasse", "event": "reload",
        "desc": "Le canon tire, la douille tombe, la culasse claque."},
    "tir_rechargement": {
        "label": "Canon puis rechargement", "event": "reload",
        "desc": "Le canon tire, puis tout le rechargement s'enchaîne."},
    "pret": {
        "label": "Canon prêt", "event": "ready",
        "desc": "La tourelle se replace, la culasse se verrouille, un double clic de radio."},
}


# ---------------------------------------------------------------------------------------------
# Outils internes
# ---------------------------------------------------------------------------------------------
_MSG_SILENT = "Ce son est vide ou silencieux : il n'y a rien à habiller."
_MSG_FAILED = "Je n'ai pas réussi à calculer cet effet sur ce son. Essaie avec un autre son."


def available() -> bool:
    """Vrai si les effets peuvent être calculés (scipy est installé). Ne charge pas scipy."""
    return _sp.available()


def _need_scipy() -> None:
    if not available():
        raise FxError("Les effets ne sont pas disponibles sur cette installation "
                      "(il manque un composant de calcul, « scipy »).")


def _seed(seed: Any) -> int:
    """Graine entière entre 0 et 2^31 - 2 (inchangée si elle y est déjà)."""
    try:
        return abs(int(seed)) % (2 ** 31 - 1)
    except (TypeError, ValueError, OverflowError):
        return 0


def _rate(sr: Any) -> int:
    try:
        r = int(round(float(sr)))
    except (TypeError, ValueError, OverflowError):
        r = 0
    if not 4000 <= r <= 384000:
        raise FxError("Ce son a un format que je ne sais pas traiter (fréquence inhabituelle).")
    return r


def _mono(x: Any) -> np.ndarray:
    """Tableau quelconque -> mono float64 sans NaN. Stéréo (n, canaux) ou (canaux, n) : moyenne."""
    try:
        a = np.asarray(x)
        if a.dtype.kind in "iu":                       # entiers (ex. int16) : ramenés entre -1 et 1
            a = a.astype(np.float64) / float(np.iinfo(a.dtype).max + 1)
        a = np.asarray(a, dtype=np.float64)
    except (TypeError, ValueError) as e:
        raise FxError("Ce son a un format que je ne sais pas traiter.") from e
    if a.ndim == 2:
        if a.shape[1] <= 8:
            a = a.mean(axis=1) if a.shape[1] else a.reshape(0)
        elif a.shape[0] <= 8:
            a = a.mean(axis=0)
        else:
            raise FxError("Ce son a un format que je ne sais pas traiter.")
    elif a.ndim != 1:
        raise FxError("Ce son a un format que je ne sais pas traiter.")
    return np.nan_to_num(a, nan=0.0, posinf=0.0, neginf=0.0)


def _is_simple_ratio(src: int, dst: int) -> bool:
    g = math.gcd(src, dst)
    return max(src // g, dst // g) <= 1000


def _to_sr(x: np.ndarray, src: int, dst: int = SR) -> np.ndarray:
    """Change de fréquence : filtre polyphase pour les fréquences courantes, interpolation sinon."""
    if src == dst or len(x) == 0:
        return np.asarray(x, dtype=np.float64)
    if _is_simple_ratio(src, dst):
        from . import scenes

        return np.asarray(scenes.resample(x, src, dst), dtype=np.float64)
    n = max(1, int(round(len(x) * dst / src)))
    return np.interp(np.arange(n) * (src / dst), np.arange(len(x)), x)


def _voice_input(x: Any, sr: Any) -> tuple[np.ndarray, int]:
    """Contrôles communs à apply_scene et apply_voice_style."""
    r = _rate(sr)
    v = _mono(x)
    if v.size == 0 or float(np.max(np.abs(v))) < 1e-6:
        raise FxError(_MSG_SILENT)
    if v.size / r > MAX_SECONDS:
        raise FxError(f"Ce son est trop long pour un effet ({int(MAX_SECONDS)} secondes au maximum). "
                      "Rogne-le d'abord.")
    if not _is_simple_ratio(r, SR):                    # fréquence exotique : on passe tout de suite à 44 100 Hz
        v, r = _to_sr(v, r, SR), SR
    return v, r


def _out(y: Any, peak: float | None = None) -> np.ndarray:
    y = np.nan_to_num(np.asarray(y, dtype=np.float64), nan=0.0, posinf=0.0, neginf=0.0)
    if peak is not None and y.size:
        pk = float(np.max(np.abs(y)))
        if pk > peak:
            y = y * (peak / pk)
    return y.astype(np.float32)


# ---------------------------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------------------------
def apply_scene(x: Any, sr: Any, scene: str, seed: int = 0,
                intensity: float = 1.0) -> tuple[np.ndarray, int]:
    """Habille une voix avec une scène (clé de SCENES). Rend (son mono float32, 44 100).

    Le résultat est calé à -16 LUFS (crête <= -1,6 dB) : court habillage avant, la voix entière, courte
    fin après (environ 1 s de plus au début et 0,5 à 1 s à la fin). `seed` change la version (les
    graines 0 à 5 donnent les 6 variantes de chaque scène) ; `intensity` de 0 (presque rien) à 1.
    FxError si le son est vide, silencieux, trop long (> MAX_SECONDS) ou la scène inconnue."""
    if not isinstance(scene, str) or scene not in SCENES:
        raise FxError(f"Je ne connais pas cet habillage : « {scene} ».")
    _need_scipy()
    v, r = _voice_input(x, sr)
    try:
        k = float(intensity)
    except (TypeError, ValueError):
        k = 1.0
    if not math.isfinite(k):
        k = 1.0
    from . import scenes

    try:
        y, _info = scenes.render_scene(v, r, scene, _seed(seed), intensity=k)
    except scenes.SilentVoice as e:
        raise FxError(_MSG_SILENT) from e
    except Exception as e:                              # imprévu : message simple, cause gardée pour le journal
        raise FxError(_MSG_FAILED) from e
    return _out(y), SR


def apply_voice_style(x: Any, sr: Any, style: str, amount: float = 0.5,
                      seed: int = 0) -> tuple[np.ndarray, int]:
    """Transforme la voix seule (clé de VOICE_STYLES), dosée par `amount` de 0 à 1.
    Rend (son mono float32, 44 100), même niveau perçu que l'entrée, crête <= 0,98.
    La durée change un peu selon le style (« urgence » raccourcit, « megaphone » ajoute un écho)."""
    if not isinstance(style, str) or style not in _STYLES:
        raise FxError(f"Je ne connais pas ce style de voix : « {style} ».")
    _need_scipy()
    v, r = _voice_input(x, sr)
    from . import voicefx

    try:
        y = voicefx.VOICE_FX[_STYLES[style][0]](v, r, amount, _seed(seed))
        return _out(_to_sr(np.asarray(y, dtype=np.float64), r, SR), peak=0.98), SR
    except Exception as e:                              # imprévu : message simple, cause gardée pour le journal
        raise FxError(_MSG_FAILED) from e


def generate(effect: str, seed: int = 0) -> tuple[np.ndarray, int]:
    """Fabrique un bruitage seul (clé de EFFECTS). Rend (son mono float32, 44 100), crête <= 0,9.
    Le niveau n'est pas calé : passe le résultat à `normalize` pour un niveau homogène."""
    if not isinstance(effect, str) or effect not in _SOURCES:
        raise FxError(f"Je ne connais pas ce bruitage : « {effect} ».")
    _need_scipy()
    from . import battle, cine, foley

    mod_name, fn_name, kw = _SOURCES[effect][:3]
    mod = {"battle": battle, "cine": cine, "foley": foley}[mod_name]
    return _out(mod.SOUNDS[fn_name](seed=_seed(seed), **kw), peak=0.9), SR


_MAX_LIMIT_DB = 8.0     # au-delà, on préfère rester un peu sous le niveau visé que d'écraser le son


def normalize(x: Any, sr: Any, target_lufs: float = -16.0, ceiling_db: float = -1.5) -> np.ndarray:
    """Cale le niveau perçu sur `target_lufs` (norme BS.1770) sans dépasser `ceiling_db` en crête.
    Rend un tableau mono float32 À LA MÊME FRÉQUENCE que l'entrée (pas de rééchantillonnage).
    Un son vide ou silencieux est rendu tel quel. Un son très bref et pointu (un clic) peut rester
    sous le niveau visé : le limiteur ne l'écrase pas de plus de 8 dB environ."""
    r = _rate(sr)
    v = _mono(x)
    if v.size == 0 or float(np.max(np.abs(v))) < 1e-6:
        return v.astype(np.float32)
    _need_scipy()
    from . import scenes

    target = float(target_lufs)
    l0 = scenes.lufs(v, r)
    if l0 > -69.0:
        head = float(ceiling_db) - 20.0 * math.log10(float(np.max(np.abs(v))))
        if (target - l0) - head > _MAX_LIMIT_DB:
            target = l0 + head + _MAX_LIMIT_DB
    y, _g, _lim = scenes.master(v, target, float(ceiling_db), r)
    return _out(y, peak=10 ** (float(ceiling_db) / 20))


# ---------------------------------------------------------------------------------------------
# Pack de bruitages par défaut (sans voix)
# ---------------------------------------------------------------------------------------------
def _timeline(parts: list[tuple[float, float, np.ndarray]]) -> np.ndarray:
    """Pose des sons (instant en s, gain en dB, signal) sur une même piste."""
    n = max(int(round(t * SR)) + len(s) for t, _, s in parts)
    y = np.zeros(n)
    for t, g_db, s in parts:
        i = int(round(t * SR))
        y[i:i + len(s)] += 10 ** (g_db / 20) * np.asarray(s, dtype=np.float64)
    return y


def _pack_sound(kind: str, seed: int) -> np.ndarray:
    """Un bruitage du pack : 1,2 à 2,5 s, calé à -16 LUFS, mono float32 44 100 Hz."""
    from . import battle, foley

    def dur(s: np.ndarray) -> float:
        return len(s) / SR

    if kind == "rechargement":
        rel = foley.reload_sequence(seed=seed)
        srv = foley.turret_servo(seed=seed)
        gap = max(0.06, 1.30 - dur(rel) - dur(srv))
        parts = [(0.0, 0.0, rel), (dur(rel) + gap, -7.0, srv)]
    elif kind == "tir_culasse":
        shot = foley.cannon_shot(seed=seed, tail=0.60)
        case = foley.shell_casing(seed=seed, bounces=2 + seed % 2)
        t_case = dur(shot) - 0.18
        t_br = max(1.10, t_case + dur(case) - 0.10)
        parts = [(0.0, 0.0, shot), (t_case, -9.0, case), (t_br, -4.0, foley.breech_clank(seed=seed))]
    elif kind == "tir_rechargement":
        shot = foley.cannon_shot(seed=seed, tail=0.65)
        parts = [(0.0, 0.0, shot), (dur(shot) - 0.10, -5.0, foley.reload_sequence(seed=seed + 1))]
    elif kind == "pret":
        srv = foley.turret_servo(seed=seed)
        br = foley.breech_clank(seed=seed)
        t_br = dur(srv) + 0.05
        t_in = max(t_br + dur(br) + 0.12, 1.00)
        sq_in = battle.radio_squelch_in(seed=seed)
        parts = [(0.0, -4.0, srv), (t_br, 0.0, br), (t_in, -5.0, sq_in),
                 (t_in + dur(sq_in) + 0.07, -5.0, battle.radio_squelch_out(seed=seed))]
    else:
        raise FxError(f"Je ne connais pas ce bruitage : « {kind} ».")
    y = _timeline(parts)[: int(2.5 * SR)]
    nf = min(len(y) // 2, int(0.03 * SR))                # fondu de fin (utile si coupé à 2,5 s)
    y[-nf:] *= 0.5 + 0.5 * np.cos(np.pi * (np.arange(nf) + 1) / nf)
    return _dense_level(y, _PACK_LUFS, _PACK_CEILING_DB)


_PACK_LUFS = -16.0
_PACK_CEILING_DB = -1.5


def _dense_level(y: np.ndarray, target_lufs: float, ceiling_db: float) -> np.ndarray:
    """Cale un bruitage SEUL (sans voix) sur `target_lufs`. Un coup de canon est très pointu : pour
    l'amener à ce niveau, on arrondit d'abord ses pointes (saturation douce tanh, 3 dB au-dessus du
    plafond, comme le bus d'effets des scènes) au lieu de laisser le limiteur tout écraser d'un bloc."""
    from . import scenes

    l0 = scenes.lufs(y, SR)
    if l0 <= -69.0:
        return _out(y)
    w = y * 10 ** ((target_lufs - l0) / 20)
    cap = 10 ** ((ceiling_db + 3.0) / 20)
    w = cap * np.tanh(w / cap)
    z, _g, _lim = scenes.master(w, target_lufs, ceiling_db, SR)
    return _out(z, peak=10 ** (ceiling_db / 20))


def _write_wav(path: Path, x: np.ndarray, sr: int) -> bool:
    """Écrit un wav mono 16 bits sans jamais laisser de fichier à moitié écrit ni écraser un fichier.
    Rend True si le fichier a été créé."""
    import wave

    pcm = (np.clip(np.asarray(x, dtype=np.float64), -1.0, 1.0) * 32767.0).round().astype("<i2")
    tmp = path.with_name(f".{path.stem}.{os.getpid()}.tmp")
    try:
        with wave.open(str(tmp), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(int(sr))
            w.writeframes(pcm.tobytes())
        if path.exists():                                # créé entre-temps : on ne l'écrase pas
            return False
        tmp.replace(path)
        return True
    finally:
        if tmp.exists():
            tmp.unlink()                                 # notre fichier temporaire, pas un son de l'utilisateur


def write_default_pack(dest: Path, per_kind: int = 3,
                       kinds: Iterable[str] | None = None) -> list[Path]:
    """Écrit dans `dest` des bruitages SANS voix (wav mono 16 bits, 1,2 à 2,5 s, -16 LUFS), utilisables
    comme sons par défaut : `per_kind` versions de chaque sorte (« Rechargement mécanique 1.wav »…).

    `kinds` : clés de DEFAULT_PACK ; par défaut celles de l'événement « reload » (rechargement,
    tir_culasse, tir_rechargement). Passe `kinds=("pret",)` pour les sons « canon prêt ».
    Un fichier déjà présent n'est JAMAIS écrasé : il est laissé tel quel. Rend la liste des fichiers
    réellement créés. Toujours les mêmes sons d'un appel à l'autre (graines fixes)."""
    if kinds is None:
        wanted = [k for k, v in DEFAULT_PACK.items() if v["event"] == "reload"]
    else:
        wanted = list(kinds)
        for k in wanted:
            if not isinstance(k, str) or k not in DEFAULT_PACK:
                raise FxError(f"Je ne connais pas ce bruitage : « {k} ».")
    _need_scipy()
    try:
        count = max(1, min(20, int(per_kind)))
    except (TypeError, ValueError):
        count = 3
    folder = Path(dest)
    created: list[Path] = []
    try:
        folder.mkdir(parents=True, exist_ok=True)
        for kind in wanted:
            for i in range(count):
                path = folder / f"{DEFAULT_PACK[kind]['label']} {i + 1}.wav"
                if path.exists():
                    continue
                if _write_wav(path, _pack_sound(kind, i), SR):
                    created.append(path)
    except OSError as e:
        raise FxError(f"Je n'arrive pas à écrire les bruitages dans ce dossier : {folder}") from e
    return created
