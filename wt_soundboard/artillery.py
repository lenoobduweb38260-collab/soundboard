"""Calculateur d'artillerie pour Hell Let Loose : distance -> millièmes à régler sur le viseur.

Que du calcul : ce module n'envoie ni touche ni clic et ne lit rien à l'écran.
Bibliothèque standard seulement.

D'où viennent les chiffres (faits de jeu, voir aussi ``SOURCES``) :
- artillerie fixe : formules linéaires du projet IanRos/HLLSWA (licence MIT) ;
- canons automoteurs : mesures en jeu et modèle balistique du projet
  l1tku/hll-spa-calculator v2.2.7 (licence MIT, jeu en version « Update 22 »), portés ici à l'identique
  (fonctions ``spaForwardMeters``, ``spaHeightDeltaMeters``, ``spaInverseMils``,
  ``computeHeightDiffMils`` et le cœur de ``calculate`` de ``dist/main.js``).

Deux écarts voulus avec la source des canons automoteurs, quand la cible n'est pas à la même hauteur :
- elle répond parfois un réglage « collé » qui ne dépend plus de la distance (cible plus basse et proche,
  ou cible plus haute en bout de portée avec un char très incliné) : ici le tir est refusé ;
- cible plus haute et tir court, elle passe sans le dire par un calcul de repli : ici la valeur est la
  même, mais signalée (``Solution.approx``).
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from functools import lru_cache

__all__ = [
    "Gun", "Solution", "GUNS", "FACTIONS", "SOURCES", "SOURCE_SHORT", "gun_note", "solve", "table",
    "second_opinion",
    "parse_grid", "grid_distance", "grid_cell_size", "pixel_distance", "scale_from_square",
    "parse_distance", "GRID_SQUARE_M", "TILT_LIMIT_MIL", "HEIGHT_LIMIT_M", "APPROX_MESSAGE",
    "MEASURE_SLACK", "END_OF_RANGE_MESSAGE",
]


# --------------------------------------------------------------------------------------------
# Types publics
# --------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Gun:
    """Une pièce : artillerie fixe d'une faction ou canon automoteur."""
    key: str
    label: str
    faction: str        # clé de FACTIONS
    kind: str           # "fixe" | "spa"
    min_m: float        # portée la plus courte (terrain plat)
    max_m: float        # portée la plus longue (terrain plat)
    needs_tilt: bool    # True : il faut le « nombre rouge » du viseur (pente du char)
    note: str


@dataclass
class Solution:
    """Réponse de ``solve``.

    ``message`` est vide quand tout va bien. Tir impossible : ``in_range`` est faux et ``message`` dit
    pourquoi. Tir possible mais valeur peu sûre : ``in_range`` et ``approx`` sont vrais et ``message``
    vaut ``APPROX_MESSAGE`` (à montrer À CÔTÉ du nombre, pas à sa place).
    """
    mil: float | None           # millièmes exacts (None si le tir est impossible)
    mil_rounded: int | None     # nombre à régler sur le viseur
    in_range: bool
    message: str
    min_m: float                # portée possible ici, avec la pente et la hauteur données (à quelques mètres près)
    max_m: float
    flight_s: float | None      # temps de vol ESTIMÉ (canons automoteurs seulement), sinon None
    approx: bool = False        # True : cible plus haute et tir court, le modèle mesuré ne sait pas répondre


# Message d'une solution approximative (canon automoteur, cible plus haute, tir court).
APPROX_MESSAGE: str = ("Valeur approximative : la cible est plus haute que toi et proche. "
                       "Fais un tir d'essai, puis corrige.")


# Factions du jeu (mise à jour 22). Canada (mise à jour 20, Juno Beach) : même artillerie fixe que le
# Royaume-Uni ; Afrikakorps (cartes d'Afrique : Tobruk, El Alamein) : même artillerie fixe que
# l'Allemagne (tables CAN = GB et AFRIKA KORPS rangé avec GER chez l1tku/hll-arty-map-calculator,
# canons automoteurs « Canada: Churchill AVRE » et « DAK: Panzer III Ausf.N » chez l1tku/hll-spa-calculator).
FACTIONS: dict[str, str] = {
    "us": "États-Unis",
    "ger": "Allemagne",
    "dak": "Afrikakorps (Afrique)",
    "urss": "Union soviétique",
    "gb": "Royaume-Uni",
    "can": "Canada",
}

# Ce que voit le joueur (une phrase simple) ; le détail des sources est dans ``SOURCES``.
SOURCE_SHORT: str = ("Chiffres tirés de deux calculateurs gratuits faits par des joueurs : "
                     "IanRos (artillerie fixe) et l1tku (canons automoteurs).")

# Détail des sources (pour le code et le README, pas affiché dans l'appli).
SOURCES: list[str] = [
    "Artillerie fixe : formules du projet IanRos/HLLSWA (licence MIT), valables de 100 à 1600 m.",
    "Canons automoteurs : mesures en jeu et modèle du projet l1tku/hll-spa-calculator v2.2.7 "
    "(licence MIT, jeu en version « Update 22 », décembre 2026).",
    "Recoupement : formules simples d'IanRos pour les canons automoteurs (patch 19.1). "
    "La formule de wagner-12 (février 2026, avant le patch 19.1) ne correspond plus au viseur actuel : "
    "elle n'est pas utilisée.",
    "Factions Canada et Afrikakorps, taille des cartes : l1tku/hll-arty-map-calculator v1.4.7 "
    "(licence MIT, « Update 22 ») et README de l1tku/hll-spa-calculator.",
]

# Carte de HLL : colonnes A–J, lignes 1–10, une case = 200 m.
GRID_SQUARE_M: float = 200.0
_GRID_COLS = "ABCDEFGHIJ"
_GRID_ROWS = 10

# Limites de saisie du calculateur l1tku (INPUT_LIMITS) : au-delà de ±356 millièmes de pente,
# le jeu refuse de tirer (« UNSTABLE GRADIENT »).
TILT_LIMIT_MIL: float = 356.0
HEIGHT_LIMIT_M: float = 1000.0
_DISTANCE_LIMIT_M = 2500.0


# --------------------------------------------------------------------------------------------
# Artillerie fixe (source : IanRos/HLLSWA script.js, FA_FORMULAS) : MIL = a − b × mètres
# --------------------------------------------------------------------------------------------

_FIXED_MIN_M = 100.0
_FIXED_MAX_M = 1600.0
_FIXED: dict[str, tuple[float, float]] = {
    "us_ger": (1001.525, 0.237088),   # États-Unis et Allemagne : même formule
    "urss": (1141.375, 0.213382),
    "gb": (551.125, 0.177794),
}


# --------------------------------------------------------------------------------------------
# Canons automoteurs (source : l1tku/hll-spa-calculator dist/main.js, SPA_SOLVE)
# rows = mesures en jeu (millièmes « monde », mètres) ; tail = loi au-delà de la dernière mesure ;
# hm = hauteur de la bouche ; turret = butées de la tourelle ; min_dist = minimum physique testé.
# --------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class _Spa:
    rows: tuple[tuple[float, float], ...]
    tail_max_m: float
    tail_cap_deg: float
    hm_m: float
    turret: tuple[float, float]
    min_dist: float
    ianros: tuple[float, float, float, float]   # recoupement IanRos : MIL = a × m + b, de lo à hi mètres


_SPA: dict[str, _Spa] = {
    "spa_sherman105": _Spa(
        rows=((-89, 23), (-50, 35), (-16, 55), (5, 75), (25, 101), (40, 122), (55, 145), (70, 168), (85, 194),
              (100, 221), (116, 241), (166, 311), (233, 406), (300, 507), (366, 598),
              (400, 644), (424, 676), (448, 702), (466, 719)),
        tail_max_m=600, tail_cap_deg=20.6, hm_m=1.46, turret=(-89, 466), min_dist=23,
        ianros=(0.66647, -33.588, 200, 600)),
    "spa_kv2": _Spa(
        rows=((-89, 22), (-50, 35), (-16, 55), (5, 75), (25, 99), (40, 122), (55, 143), (70, 168), (85, 191),
              (99, 217), (116, 241), (166, 311), (233, 406), (300, 507), (367, 601),
              (403, 648), (426, 676), (451, 703), (466, 720)),
        tail_max_m=600, tail_cap_deg=20.6, hm_m=1.34, turret=(-89, 466), min_dist=22,
        ianros=(0.66647, -33.588, 200, 600)),
    "spa_sturmpanzer": _Spa(
        rows=((-89, 18), (-50, 29), (-16, 48), (5, 67), (25, 92), (40, 115), (55, 139), (70, 164), (85, 190),
              (100, 218), (117, 237), (188, 311), (260, 387), (331, 466), (364, 500), (366, 508),
              (398, 535), (422, 557), (446, 585), (464, 600)),
        tail_max_m=500, tail_cap_deg=20.6, hm_m=1.52, turret=(-89, 466), min_dist=18,
        ianros=(0.88838, -78.059, 200, 500)),
    "spa_panzer3n": _Spa(
        rows=((-87, 18), (-49, 28), (-14, 48), (7, 68), (25, 92), (41, 114), (51, 131), (58, 142), (66, 153),
              (74, 168), (82, 181), (90, 196), (98, 211), (106, 222), (113, 228), (120, 237), (129, 242),
              (137, 251), (146, 264), (153, 272), (163, 282), (170, 289), (203, 324), (252, 377),
              (302, 430), (353, 486), (403, 539), (453, 591), (469, 605)),
        tail_max_m=500, tail_cap_deg=20.6, hm_m=1.04, turret=(-89, 466), min_dist=18,
        ianros=(0.88838, -78.059, 200, 500)),
    "spa_bishop": _Spa(
        rows=((-89, 19), (-50, 32), (-16, 61), (5, 100), (25, 148), (40, 194), (50, 232), (58, 278), (65, 304),
              (73, 338), (81, 381), (89, 424), (97, 459), (105, 500), (112, 535), (120, 573), (128, 611),
              (136, 655), (144, 695), (151, 730), (159, 769), (167, 810), (200, 955), (267, 1238)),
        tail_max_m=800, tail_cap_deg=9.4, hm_m=1.64, turret=(-89, 267), min_dist=19,
        ianros=(0.19518, 10.846, 200, 800)),
    "spa_avre": _Spa(
        rows=((-89, 17), (-20, 35), (10, 48), (82, 98), (100, 114), (110, 124), (120, 132), (131, 142),
              (141, 150), (152, 161), (162, 171), (173, 179), (183, 189), (194, 197), (204, 206), (215, 217),
              (225, 225), (235, 234), (246, 245), (256, 255), (281, 274), (301, 293), (330, 315), (345, 326),
              (356, 334)),
        tail_max_m=250, tail_cap_deg=14.42, hm_m=0.94, turret=(-89, 356), min_dist=17,
        ianros=(1.04456, -4.860, 100, 250)),
}

_SPA["spa_avre_can"] = _SPA["spa_avre"]   # le Canada a le même char que le Royaume-Uni

_SPA_G = 9.8                # SPA_G
_SPA_MIL_DEG = 0.05625      # SPA_MIL_DEG : 1 millième = 0,05625° (6400 par tour)
_MILS_PER_DEG = 17.777779   # MILS_PER_DEG
_SPA_V0_MPS = 112.5         # SPA_V0_MPS (repli quand l'angle de base est nul)
_SEARCH_LO = -89.0          # bornes de la recherche de spaInverseMils
_SEARCH_HI = 800.0
_MISS_TOLERANCE_M = 1.0     # écart toléré entre la distance demandée et le point de chute du modèle
_FLAT_WINDOW_MIL = 0.15     # autour de 0 millième, spaHeightDeltaMeters rend 0 (sinus trop petit)


def _rad(deg: float) -> float:
    return deg * math.pi / 180


def _js_round(x: float) -> int:
    """Arrondi de JavaScript (Math.round) : la moitié monte toujours."""
    return math.floor(x + 0.5)


def _spa_forward(d: _Spa, mil: float) -> float:
    """Millièmes « monde » -> mètres à plat : mesures, puis loi de fin au-delà de la dernière mesure."""
    rows = d.rows
    if mil <= rows[0][0]:
        return float(rows[0][1])
    last = rows[-1]
    if mil <= last[0]:
        for (m1, r1), (m2, r2) in zip(rows, rows[1:]):
            if mil <= m2:
                return r1 + (mil - m1) / (m2 - m1) * (r2 - r1)
    th = _rad(mil * _SPA_MIL_DEG)
    th_top = _rad(last[0] * _SPA_MIL_DEG)
    th_cap = _rad(d.tail_cap_deg)
    c = (d.tail_max_m - 5 * math.cos(th_cap)) / (1.005 * math.sin(2 * th_cap))

    def integ(t: float) -> float:
        return 5 * math.cos(t) + c * math.sin(2 * t)

    return last[1] + integ(th) - integ(th_top)


def _spa_launch(d: _Spa, mil: float) -> tuple[float, float, float, float] | None:
    """Vitesses du modèle pour un angle donné : (vx, vy0, sin, cos), ou None si l'angle est dégénéré."""
    r = _spa_forward(d, mil)
    th_deg = mil * _SPA_MIL_DEG
    rad = th_deg * math.pi / 180
    sin_f, cos_f = math.sin(rad), math.cos(rad)
    if abs(sin_f) < 1e-4 or abs(cos_f) < 1e-4:
        return None
    th_speed = max(th_deg, 2.8) * math.pi / 180
    r_spawn = max(r - 5 * cos_f, 1)
    v2 = _SPA_G * r_spawn / (2.01 * math.sin(th_speed) * math.cos(th_speed))
    if not v2 > 0:
        return None
    v = math.sqrt(v2)
    return v * cos_f, v * sin_f, sin_f, cos_f


def _spa_height_delta(d: _Spa, mil: float, height_m: float) -> float:
    """De combien de mètres le tir s'allonge (ou raccourcit) si la cible est ``height_m`` plus haut."""
    if not height_m:
        return 0.0
    launch = _spa_launch(d, mil)
    if launch is None:
        return 0.0
    vx, vy0, sin_f, cos_f = launch

    def land(dh: float) -> float:
        drop = d.hm_m + 5 * sin_f - dh
        disc = max(0.0, vy0 * vy0 + 2 * _SPA_G * drop)
        return 5 * cos_f + vx * (vy0 + math.sqrt(disc)) / _SPA_G

    return land(height_m) - land(0.0)


def _spa_inverse(d: _Spa, meters: float, height_m: float) -> float:
    """Mètres (+ hauteur) -> millièmes « monde », par dichotomie (mêmes bornes et arrêt que la source)."""
    def f(mil: float) -> float:
        return _spa_forward(d, mil) + _spa_height_delta(d, mil, height_m) - meters

    lo, hi = _SEARCH_LO, _SEARCH_HI
    f_lo, f_hi = f(lo), f(hi)
    if not (math.isfinite(f_lo) and math.isfinite(f_hi)):
        return math.nan
    if f_lo >= 0:
        return lo
    if f_hi <= 0:
        return hi
    for _ in range(60):
        mid = (lo + hi) * 0.5
        f_mid = f(mid)
        if not math.isfinite(f_mid):
            return math.nan
        if f_mid < 0:
            lo = mid
        else:
            hi = mid
        if hi - lo < 1e-4:
            break
    return (lo + hi) * 0.5


def _ballistic_height_diff_mils(base_mil: float, x: float, y: float) -> float:
    """Repli de la source (computeBallisticHeightDiffMils) quand le modèle sature aux petits angles."""
    if not x > 0 or not (math.isfinite(base_mil) and math.isfinite(x) and math.isfinite(y)):
        return 0.0
    straight = math.atan2(y, x) * (180.0 / math.pi) * _MILS_PER_DEG
    base_rad = abs(base_mil / _MILS_PER_DEG) * (math.pi / 180.0)
    v0 = _SPA_V0_MPS
    if base_rad > 0:
        sin2 = math.sin(2.0 * base_rad)
        if sin2 > 1e-6:
            v2 = (x * _SPA_G) / sin2
            if v2 > 0 and math.isfinite(v2):
                v0 = math.sqrt(v2)
    v2 = v0 * v0
    disc = v2 * v2 - _SPA_G * (_SPA_G * x * x + 2.0 * y * v2)
    if not disc >= 0:
        return straight
    root = math.sqrt(disc)
    denom = _SPA_G * x
    a0 = math.atan((v2 + root) / denom)
    a1 = math.atan((v2 - root) / denom)
    chosen = a0 if abs(a0 - base_rad) <= abs(a1 - base_rad) else a1
    return (chosen - base_rad) * (180.0 / math.pi) * _MILS_PER_DEG


def _spa_height_diff_mils(d: _Spa, base_mil: float, meters: float, height_m: float) -> tuple[float, bool, float]:
    """Correction de hauteur en millièmes (computeHeightDiffMils de la source).

    Rend (correction, repli, monde) : ``repli`` est vrai quand c'est le calcul de repli de la source qui a
    servi (le modèle mesuré ne sait pas répondre), ``monde`` est l'angle trouvé par le modèle mesuré.
    """
    world = _spa_inverse(d, meters, height_m)
    flat = _spa_inverse(d, meters, 0.0)
    if not (math.isfinite(world) and math.isfinite(flat)):
        return _ballistic_height_diff_mils(base_mil, meters, height_m), True, math.nan
    # Garde de la source : aux petits angles le modèle ne « sent » plus la hauteur (il sature).
    probe = 1.0 if height_m == 0 else height_m
    test = max(height_m + 50, 100) if height_m >= 0 else min(height_m - 50, -100)
    d_user = _spa_height_delta(d, world, probe)
    d_test = _spa_height_delta(d, world, test)
    if not abs(d_test - d_user) < 0.5:
        return world - flat, False, world
    return _ballistic_height_diff_mils(base_mil, meters, height_m), True, world


def _spa_max_dist(d: _Spa) -> float:
    """Au-delà, la source refuse le tir quelle que soit la hauteur (portée à plat du modèle)."""
    return max(_spa_forward(d, _SEARCH_HI), d.rows[-1][1])


def _spa_core(d: _Spa, dist: float, tilt: float, height: float) -> tuple[str, float, bool]:
    """Cœur de calculate() de la source : base à plat + correction de hauteur − pente du char.

    Rend (verdict, millièmes bruts, approximatif). Verdict vide : tir possible. Sinon, mêmes tests et même
    ordre que les avertissements de la source : "H" butée haute, "P" plus près que le minimum testé,
    "L" butée basse, "D" au-delà du modèle ; "?" si le calcul ne donne rien.
    Deux refus de plus, que la source n'a pas : quand la recherche d'angle reste collée à sa borne, le
    réglage rendu ne dépend plus de la distance et l'obus tomberait ailleurs. "N" : il tomberait plus loin
    (cible plus basse et proche) ; "F" : plus court (cible plus haute, en bout de portée, char très incliné).
    """
    base = _spa_inverse(d, dist, 0.0)
    height_mils, fallback, world = _spa_height_diff_mils(d, base, dist, height)
    raw = base + height_mils - tilt
    if not math.isfinite(raw):
        return "?", raw, False
    final = _js_round(raw)
    if final > d.turret[1]:
        return "H", raw, False
    if dist < d.min_dist:
        return "P", raw, False
    if final < d.turret[0]:
        return "L", raw, False
    if dist > _spa_max_dist(d):
        return "D", raw, False
    if not fallback and world in (_SEARCH_LO, _SEARCH_HI):
        miss = _spa_forward(d, world) + _spa_height_delta(d, world, height) - dist
        if miss > _MISS_TOLERANCE_M:
            return "N", raw, False
        if miss < -_MISS_TOLERANCE_M:
            return "F", raw, False
    return "", raw, fallback and height != 0


@lru_cache(maxsize=512)
def _spa_first_ok(key: str, tilt: float, height: float, hi: float) -> float | None:
    """Cible plus haute : plus petite distance acceptée (au demi-mètre près), None si on ne sait pas mieux.

    Tout près, c'est le canon qui ne monte pas assez (verdict "H") : on cherche par dichotomie où cela
    cesse, entre le minimum de la pièce et le bout de la portée.
    """
    d = _SPA[key]

    def verdict(m: float) -> str:
        return _spa_core(d, m, tilt, height)[0]

    lo = float(d.min_dist)
    first = verdict(lo)
    if first == "":
        return lo
    top = float(math.floor(hi))
    if first != "H" or top <= lo or verdict(top) == "H":
        return None
    a, b = lo, top          # a : le canon ne monte pas assez ; b : si
    while b - a > 0.5:
        mid = (a + b) / 2
        if verdict(mid) == "H":
            a = mid
        else:
            b = mid
    return b if verdict(b) == "" else None


def _spa_reach(key: str, tilt: float, height_m: float) -> tuple[float, float]:
    """Portée possible avec cette pente et cette hauteur (maxRangeMetersAtTerrain de la source).

    En plus de la source, pour que la portée annoncée soit vraiment tirable : l'angle est gardé dans les
    bornes de la recherche, le maximum ne dépasse pas la portée à plat du modèle (au-delà, tir refusé),
    et pour une cible plus haute le minimum est cherché (tout près, le canon ne monte pas assez).
    """
    d = _SPA[key]

    def at(turret_mil: float, inward: float) -> float:
        world = min(max(turret_mil + tilt, _SEARCH_LO), _SEARCH_HI)
        if abs(world) < _FLAT_WINDOW_MIL:   # tube presque horizontal : le modèle y oublie la hauteur
            world = inward * _FLAT_WINDOW_MIL
        return _spa_forward(d, world) + _spa_height_delta(d, world, height_m)

    lo, hi = at(d.turret[0], 1.0), at(d.turret[1], -1.0)
    if not (math.isfinite(lo) and math.isfinite(hi)):
        lo, hi = _spa_forward(d, d.turret[0]), _spa_forward(d, d.turret[1])
    lo = max(lo, d.min_dist)
    hi = max(min(hi, _spa_max_dist(d)), lo)
    if height_m > 0:
        first = _spa_first_ok(key, tilt, height_m, hi)
        if first is not None:
            lo = first
    return lo, hi


def _spa_flight_s(d: _Spa, world_mil: float, height_m: float) -> float | None:
    """Temps de vol estimé avec les vitesses du modèle, pour l'angle réel du tube (pente comprise).

    La source ne l'affiche pas et personne ne l'a mesuré en jeu : c'est un ordre de grandeur.
    """
    launch = _spa_launch(d, world_mil)
    if launch is None:
        return None
    _vx, vy0, sin_f, _cos_f = launch
    drop = d.hm_m + 5 * sin_f - height_m
    t = (vy0 + math.sqrt(max(0.0, vy0 * vy0 + 2 * _SPA_G * drop))) / _SPA_G
    return t if math.isfinite(t) and t > 0 else None


# --------------------------------------------------------------------------------------------
# Liste des pièces (ordre d'affichage : par faction, l'artillerie fixe d'abord)
# --------------------------------------------------------------------------------------------

_NOTE_FIXE = ("Règle le viseur sur ce nombre. La pente et la différence de hauteur ne sont pas "
              "prises en compte pour l'artillerie fixe.")
_NOTE_SPA = ("Portée sur terrain plat. Donne le nombre rouge du viseur (la pente de ton char) pour un tir juste : "
             "char qui pointe vers le haut = tu tires plus loin.")


def gun_note(gun: Gun, tilt_mil: float = 0.0) -> str:
    """Note à afficher sous le résultat ; une fois le nombre rouge donné, on ne le redemande plus."""
    if not gun.needs_tilt or not tilt_mil or not math.isfinite(tilt_mil):
        return gun.note
    extra = gun.note[len(_NOTE_SPA):].strip() if gun.note.startswith(_NOTE_SPA) else ""
    shown = f"{tilt_mil:g}".replace(".", ",")
    text = f"Calcul fait avec ton nombre rouge ({shown}) : char qui pointe vers le haut = tu tires plus loin."
    return text + (" " + extra if extra else "")


def _fixed_gun(key: str, faction: str, extra: str = "") -> Gun:
    return Gun(key=key, label=f"Artillerie fixe — {FACTIONS[faction]}", faction=faction, kind="fixe",
               min_m=_FIXED_MIN_M, max_m=_FIXED_MAX_M, needs_tilt=False,
               note=_NOTE_FIXE + (" " + extra if extra else ""))


def _spa_gun(key: str, name: str, faction: str, extra: str = "") -> Gun:
    lo, hi = _spa_reach(key, 0.0, 0.0)
    return Gun(key=key, label=f"Canon automoteur — {name}", faction=faction, kind="spa",
               min_m=float(lo), max_m=float(hi), needs_tilt=True, note=(_NOTE_SPA + (" " + extra if extra else "")))


# formule fixe utilisée par chaque pièce fixe
_FIXED_OF: dict[str, str] = {"fixe_us": "us_ger", "fixe_ger": "us_ger", "fixe_dak": "us_ger",
                             "fixe_urss": "urss", "fixe_gb": "gb", "fixe_can": "gb"}

GUNS: dict[str, Gun] = {g.key: g for g in (
    _fixed_gun("fixe_us", "us"),
    _spa_gun("spa_sherman105", "Sherman M4A3 (105)", "us"),
    _fixed_gun("fixe_ger", "ger"),
    _spa_gun("spa_sturmpanzer", "Sturmpanzer IV", "ger"),
    # (clé « spa_panzer3n » gardée : une config d'avant reste valable, la pièce passe à l'Afrikakorps)
    _fixed_gun("fixe_dak", "dak", "Même canon que l'Allemagne."),
    _spa_gun("spa_panzer3n", "Panzer III Ausf. N", "dak"),
    _fixed_gun("fixe_urss", "urss"),
    _spa_gun("spa_kv2", "KV-2", "urss"),
    _fixed_gun("fixe_gb", "gb"),
    _spa_gun("spa_bishop", "Bishop", "gb"),
    _spa_gun("spa_avre", "Churchill AVRE", "gb", "Mortier à très courte portée."),
    _fixed_gun("fixe_can", "can", "Même canon que le Royaume-Uni."),
    _spa_gun("spa_avre_can", "Churchill AVRE", "can",
             "Mortier à très courte portée. Même char que le Royaume-Uni."),
)}


# --------------------------------------------------------------------------------------------
# Calcul
# --------------------------------------------------------------------------------------------

def _fmt_m(x: float) -> str:
    return f"{x:.0f}"


def _range_text(lo: float, hi: float) -> tuple[int, int]:
    """Bornes affichables : arrondies vers l'intérieur pour ne jamais promettre trop."""
    a, b = math.ceil(lo - 1e-9), math.floor(hi + 1e-9)
    return (a, max(a, b))


def _to_float(value: object) -> float:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return math.nan


def _fail(message: str, lo: float, hi: float) -> Solution:
    return Solution(mil=None, mil_rounded=None, in_range=False, message=message,
                    min_m=float(lo), max_m=float(hi), flight_s=None)


# Mesure (cases ou carte) : sur 14 cartes sur 21, la carte fait 1 984 m et non 2 000 m (cases de 198,4 m
# d'après l1tku/hll-arty-map-calculator, js/maps.js). Une vraie distance de 1 600 m y est mesurée
# jusqu'à 1 613 m : pour l'artillerie fixe, une distance MESURÉE jusqu'à 1 % au-delà du bout de la
# portée est tirée au bout de la portée, avec ``END_OF_RANGE_MESSAGE``. Tapée à la main : refusée.
MEASURE_SLACK: float = 0.01
END_OF_RANGE_MESSAGE: str = ("Tout au bout de la portée : réglé pour 1600 m. "
                             "Fais un tir d'essai, puis corrige.")


def solve(gun_key: str, distance_m: float, *, tilt_mil: float = 0.0, height_diff_m: float = 0.0,
          measured: bool = False) -> Solution:
    """Millièmes à régler pour toucher à ``distance_m`` mètres.

    ``tilt_mil`` : le nombre rouge du viseur d'un canon automoteur (pente du char ; + nez en l'air, − nez en bas).
    ``height_diff_m`` : hauteur de la cible par rapport au canon (+ plus haut, − plus bas).
    Les deux sont ignorés pour l'artillerie fixe. Ne lève jamais d'exception : toute entrée bizarre
    donne ``in_range=False`` et un message.
    Canon automoteur, cible plus haute et tir court : le nombre est rendu avec ``approx=True`` et
    ``message=APPROX_MESSAGE`` (à afficher avec le nombre).
    ``measured`` : la distance vient d'une mesure (cases, carte), pas de la main du joueur. Artillerie
    fixe un peu au-delà du bout de la portée (``MEASURE_SLACK``) : tir au bout de la portée, avec
    ``approx=True`` et ``message=END_OF_RANGE_MESSAGE``.
    """
    gun = GUNS.get(gun_key) if isinstance(gun_key, str) else None
    if gun is None:
        return _fail("Pièce inconnue : choisis une pièce dans la liste.", 0.0, 0.0)
    dist = _to_float(distance_m)
    if not math.isfinite(dist):
        return _fail("Distance illisible : tape un nombre de mètres.", gun.min_m, gun.max_m)
    if dist <= 0:
        return _fail("Donne une distance en mètres, plus grande que zéro.", gun.min_m, gun.max_m)
    try:
        if gun.kind == "fixe":
            if measured and gun.max_m < dist <= gun.max_m * (1 + MEASURE_SLACK):
                end = _solve_fixed(gun, gun.max_m)
                end.message, end.approx = END_OF_RANGE_MESSAGE, True
                return end
            return _solve_fixed(gun, dist)
        return _solve_spa(gun, dist, _to_float(tilt_mil), _to_float(height_diff_m))
    except (ArithmeticError, ValueError):   # filet de sécurité : jamais d'exception vers l'appelant
        return _fail("Calcul impossible avec ces valeurs.", gun.min_m, gun.max_m)


def _solve_fixed(gun: Gun, dist: float) -> Solution:
    lo, hi = gun.min_m, gun.max_m
    if dist < lo:
        return _fail(f"Trop près : cette pièce tire entre {_fmt_m(lo)} et {_fmt_m(hi)} m.", lo, hi)
    if dist > hi:
        return _fail(f"Trop loin : cette pièce tire entre {_fmt_m(lo)} et {_fmt_m(hi)} m.", lo, hi)
    a, b = _FIXED[_FIXED_OF[gun.key]]
    mil = a - b * dist
    return Solution(mil=mil, mil_rounded=_js_round(mil), in_range=True, message="",
                    min_m=lo, max_m=hi, flight_s=None)


def _solve_spa(gun: Gun, dist: float, tilt: float, height: float) -> Solution:
    d = _SPA[gun.key]
    if not math.isfinite(tilt):
        return _fail("Pente illisible : tape le nombre rouge du viseur (0 si le char est à plat).",
                     gun.min_m, gun.max_m)
    if not math.isfinite(height):
        return _fail("Différence de hauteur illisible : tape un nombre de mètres (0 si tu ne sais pas).",
                     gun.min_m, gun.max_m)
    if abs(tilt) > TILT_LIMIT_MIL:
        return _fail("Ton char penche trop : le jeu refuse de tirer. Mets-toi sur un sol plus plat.",
                     gun.min_m, gun.max_m)
    if abs(height) > HEIGHT_LIMIT_M:
        return _fail(f"Différence de hauteur trop grande : reste entre −{_fmt_m(HEIGHT_LIMIT_M)} "
                     f"et +{_fmt_m(HEIGHT_LIMIT_M)} m.", gun.min_m, gun.max_m)

    lo, hi = _spa_reach(gun.key, tilt, height)
    a, b = _range_text(lo, hi)
    where = "cette pièce" if (tilt == 0 and height == 0) else "ici, cette pièce"
    too_far = f"Trop loin : {where} tire entre {a} et {b} m."
    too_close = f"Trop près : {where} tire entre {a} et {b} m."
    if dist > _DISTANCE_LIMIT_M:
        return _fail(too_far, lo, hi)

    verdict, raw, approx = _spa_core(d, dist, tilt, height)
    if verdict:
        if verdict == "?":
            message = "Calcul impossible avec ces valeurs."
        elif dist < a:
            message = too_close
        elif dist > b:
            message = too_far
        elif verdict == "H":
            message = "Tir impossible ici : le canon ne monte pas assez haut pour cette cible."
        elif verdict in ("P", "L", "N"):
            message = "Tir impossible ici : le canon ne descend pas assez bas pour cette cible."
        else:
            message = "Tir impossible ici : c'est trop loin pour ce canon."
        return _fail(message, lo, hi)
    return Solution(mil=raw, mil_rounded=_js_round(raw), in_range=True, message=APPROX_MESSAGE if approx else "",
                    min_m=float(lo), max_m=float(hi), flight_s=_spa_flight_s(d, raw + tilt, height),
                    approx=approx)


def second_opinion(gun_key: str, distance_m: float, *, tilt_mil: float = 0.0) -> int | None:
    """Deuxième avis pour un canon automoteur : la formule simple d'IanRos (elle suit la table du viseur).

    Elle peut s'écarter du calcul principal d'une quinzaine de millièmes à courte distance.
    ``None`` pour l'artillerie fixe, une pièce inconnue ou une distance hors de la plage d'IanRos.
    """
    d = _SPA.get(gun_key) if isinstance(gun_key, str) else None
    dist, tilt = _to_float(distance_m), _to_float(tilt_mil)
    if d is None or not math.isfinite(dist) or not math.isfinite(tilt):
        return None
    a, b, lo, hi = d.ianros
    if not lo <= dist <= hi:
        return None
    return _js_round(a * dist + b - tilt)


def table(gun_key: str, start: float | None = None, stop: float | None = None,
          step: float = 50) -> list[tuple[int, int]]:
    """Aide-mémoire (mètres, millièmes) sur terrain plat, de ``start`` à ``stop`` tous les ``step`` mètres.

    Sans bornes : toute la portée de la pièce, sur des multiples de ``step``. Les distances hors portée
    sont laissées de côté. Pièce inconnue : liste vide. ``step`` doit valoir au moins 1.
    """
    gun = GUNS.get(gun_key) if isinstance(gun_key, str) else None
    if gun is None:
        return []
    st = _to_float(step)
    if not math.isfinite(st) or st < 1:
        raise ValueError("Le pas du tableau doit être d'au moins 1 mètre.")
    st_i = int(st)
    lo = _to_float(start) if start is not None else math.nan
    hi = _to_float(stop) if stop is not None else math.nan
    if math.isfinite(lo):
        first = math.ceil(lo)
        if first < gun.min_m:      # saute directement à la première distance possible de la série
            first += math.ceil((gun.min_m - first) / st_i) * st_i
    else:
        first = math.ceil(gun.min_m / st_i) * st_i
    last = min(hi, gun.max_m + 1) if math.isfinite(hi) else gun.max_m + 1
    out: list[tuple[int, int]] = []
    m = int(first)
    while m <= last:
        sol = solve(gun_key, m)
        if sol.in_range and sol.mil_rounded is not None:
            out.append((m, sol.mil_rounded))
        m += st_i
    return out


# --------------------------------------------------------------------------------------------
# Carte : cases, pixels, distances tapées
# --------------------------------------------------------------------------------------------

_GRID_HELP = "Écris une case comme « E5 », ou « E5-7 » avec la sous-case du pavé numérique."
_KEYPAD_WORDS = re.compile(r"keypad|numpad|pav[ée]|pad|kp|num|k", re.IGNORECASE)   # les mots longs d'abord


def _grid_cell(text: str) -> tuple[float, float, float]:
    """Coin nord-ouest (x, y) et côté de la case désignée, en mètres."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Case vide. " + _GRID_HELP)
    s = text.strip()
    letter, rest = s[0].upper(), s[1:]
    if not ("A" <= letter <= "Z"):
        raise ValueError(f"Case illisible : « {s} ». " + _GRID_HELP)
    col = _GRID_COLS.find(letter)
    if col < 0:
        raise ValueError(f"Colonne inconnue : « {letter} ». Les colonnes vont de A à J.")
    rest = _KEYPAD_WORDS.sub(" ", rest)
    if re.search(r"[^0-9\s\-_.,;:/]", rest):
        raise ValueError(f"Case illisible : « {s} ». " + _GRID_HELP)
    groups = re.findall(r"[0-9]+", rest)
    if not groups:
        raise ValueError(f"Il manque le numéro de ligne (1 à {_GRID_ROWS}) dans « {s} ».")
    head = groups[0]
    if head.startswith("10"):
        row, extra = 10, head[2:]
    elif head[0] == "0":
        raise ValueError(f"Ligne inconnue dans « {s} ». Les lignes vont de 1 à {_GRID_ROWS}.")
    else:
        row, extra = int(head[0]), head[1:]
    subs = extra + "".join(groups[1:])
    if "0" in subs:
        raise ValueError(f"Sous-case inconnue dans « {s} » : utilise les chiffres 1 à 9, "
                         "comme sur le pavé numérique (7 8 9 en haut, 1 2 3 en bas).")
    if len(subs) > 2:
        raise ValueError(f"Trop de chiffres dans « {s} » : deux sous-cases au maximum (exemple : « E5-7-3 »).")
    x0, y0, size = col * GRID_SQUARE_M, (row - 1) * GRID_SQUARE_M, GRID_SQUARE_M
    for ch in subs:
        k = int(ch)
        size /= 3
        x0 += ((k - 1) % 3) * size          # 1 4 7 à l'ouest, 3 6 9 à l'est
        y0 += (2 - (k - 1) // 3) * size     # 7 8 9 au nord, 1 2 3 au sud
    return x0, y0, size


def parse_grid(text: str) -> tuple[float, float]:
    """« E5 », « e5-7 », « E5 7 3 », « E 5 k7 » -> centre de la case en mètres (x vers l'est, y vers le sud).

    Colonnes A–J, lignes 1–10, case de 200 m ; sous-cases comme le pavé numérique (66,7 m puis 22,2 m).
    ``ValueError`` (message en français) si le texte n'est pas une case.
    """
    x0, y0, size = _grid_cell(text)
    return x0 + size / 2, y0 + size / 2


def grid_cell_size(text: str) -> float:
    """Côté de la case désignée, en mètres (200, 66,7 ou 22,2) : donne une idée de la précision."""
    return _grid_cell(text)[2]


def grid_distance(a: str, b: str) -> float:
    """Distance en mètres entre les centres de deux cases."""
    ax, ay = parse_grid(a)
    bx, by = parse_grid(b)
    return math.hypot(bx - ax, by - ay)


def _point(p: object) -> tuple[float, float]:
    try:
        x, y = p  # type: ignore[misc]
        x, y = float(x), float(y)
    except (TypeError, ValueError, OverflowError):
        raise ValueError("Point illisible : il faut deux nombres (x, y).") from None
    if not (math.isfinite(x) and math.isfinite(y)):
        raise ValueError("Point illisible : il faut deux nombres (x, y).")
    return x, y


def pixel_distance(p_gun: tuple[float, float], p_target: tuple[float, float], meters_per_px: float) -> float:
    """Distance en mètres entre deux points cliqués sur une image de la carte."""
    scale = _to_float(meters_per_px)
    if not math.isfinite(scale) or scale <= 0:
        raise ValueError("Échelle de la carte inconnue : règle d'abord la taille d'une case.")
    gx, gy = _point(p_gun)
    tx, ty = _point(p_target)
    return math.hypot(tx - gx, ty - gy) * scale


def scale_from_square(px_per_square: float) -> float:
    """Mètres par pixel quand une case de la carte (200 m) mesure ``px_per_square`` pixels."""
    px = _to_float(px_per_square)
    if not math.isfinite(px) or px <= 0:
        raise ValueError("Taille de case illisible : il faut un nombre de pixels plus grand que zéro.")
    return GRID_SQUARE_M / px


_DIST_RE = re.compile(r"^([0-9][0-9 .,']*)\s*(km|kilom[eè]tres?|m|m[eè]tres?)?\.?$", re.IGNORECASE)
_THOUSANDS_RE = re.compile(r"^[1-9][0-9]{0,2}(?:[.,'][0-9]{3})+$")


def parse_distance(text: str) -> float:
    """« 743 », « 743m », « 0,74 km », « 1 250 » -> mètres. ``ValueError`` (message en français) sinon.

    Sans « km », un nombre comme « 1.250 » ou « 1,250 » est lu 1250 m (séparateur de milliers) :
    personne ne vise au millimètre.
    """
    if isinstance(text, (int, float)) and not isinstance(text, bool):
        value = _to_float(text)     # un entier énorme devient « illisible », pas une erreur de dépassement
        if not math.isfinite(value):
            raise ValueError("Distance illisible : tape un nombre de mètres, par exemple 743.")
        if value <= 0:
            raise ValueError("La distance doit être plus grande que zéro.")
        return value
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Distance vide : tape un nombre de mètres, par exemple 743.")
    s = text.strip().replace("\u00a0", " ").replace("\u202f", " ").replace("\u2009", " ")
    bad = ValueError(f"Distance illisible : « {text.strip()} ». Tape un nombre de mètres, par exemple 743.")
    if s.startswith(("-", "−", "–")):
        raise ValueError("La distance doit être plus grande que zéro.")
    s = s.removeprefix("+").strip()
    m = _DIST_RE.match(s)
    if not m:
        raise bad
    number = m.group(1).rstrip(" .,'")
    unit = (m.group(2) or "m").lower()
    is_km = unit.startswith("k")
    compact = re.sub(r"\s+", "", number)
    if not is_km and _THOUSANDS_RE.match(compact):
        compact = re.sub(r"[.,']", "", compact)
    else:
        compact = compact.replace("'", "").replace(",", ".")
    if compact.count(".") > 1 or compact.endswith("."):
        raise bad
    try:
        value = float(compact)
    except ValueError:
        raise bad from None
    if is_km:
        value *= 1000.0
    if not math.isfinite(value):
        raise bad
    if value <= 0:
        raise ValueError("La distance doit être plus grande que zéro.")
    return value
