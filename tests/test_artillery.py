"""Tests du calculateur d'artillerie de Hell Let Loose (wt_soundboard/artillery.py).

Les tables de référence en bas de fichier ont été produites UNE FOIS avec node, en exécutant les fonctions de
calcul du projet l1tku/hll-spa-calculator v2.2.7 (dist/main.js). Aucun appel à node ici.
"""

from __future__ import annotations

import math
import subprocess
import sys
from pathlib import Path

import pytest

from wt_soundboard import artillery as A

ROOT = Path(__file__).resolve().parent.parent
FIXED_KEYS = ["fixe_us", "fixe_ger", "fixe_dak", "fixe_urss", "fixe_gb", "fixe_can"]
SPA_KEYS = ["spa_sherman105", "spa_kv2", "spa_sturmpanzer", "spa_panzer3n", "spa_bishop", "spa_avre"]
# Formules d'IanRos/HLLSWA recopiées ici à la main, pour ne pas tester le module avec lui-même.
IANROS_FIXED = {
    "fixe_us": (1001.525, 0.237088),
    "fixe_ger": (1001.525, 0.237088),
    "fixe_urss": (1141.375, 0.213382),
    "fixe_gb": (551.125, 0.177794),
    "fixe_dak": (1001.525, 0.237088),   # Afrikakorps : même canon que l'Allemagne
    "fixe_can": (551.125, 0.177794),    # Canada : même canon que le Royaume-Uni
}
IANROS_SPA = {   # MIL = a × m + b, entre lo et hi mètres
    "spa_sherman105": (0.66647, -33.588, 200, 600),
    "spa_kv2": (0.66647, -33.588, 200, 600),
    "spa_sturmpanzer": (0.88838, -78.059, 200, 500),
    "spa_panzer3n": (0.88838, -78.059, 200, 500),
    "spa_avre": (1.04456, -4.860, 100, 250),
    "spa_bishop": (0.19518, 10.846, 200, 800),
}
WARN_CODES = {"H", "P", "L", "D"}   # hors portée dans la référence (butée haute, trop près, butée basse, trop loin)


# --------------------------------------------------------------------------------------------
# Liste des pièces
# --------------------------------------------------------------------------------------------

def test_guns_list_is_complete_and_coherent():
    assert list(A.GUNS) == [
        "fixe_us", "spa_sherman105", "fixe_ger", "spa_sturmpanzer", "fixe_dak", "spa_panzer3n",
        "fixe_urss", "spa_kv2", "fixe_gb", "spa_bishop", "spa_avre", "fixe_can", "spa_avre_can",
    ]
    assert set(A.FACTIONS) == {"us", "ger", "dak", "urss", "gb", "can"}
    for key, gun in A.GUNS.items():
        assert gun.key == key
        assert gun.faction in A.FACTIONS
        assert gun.kind in ("fixe", "spa")
        assert gun.needs_tilt == (gun.kind == "spa")
        assert 0 < gun.min_m < gun.max_m
        assert gun.label and gun.note
        assert A.FACTIONS[gun.faction] in gun.label or gun.kind == "spa"
    assert sum(g.kind == "spa" for g in A.GUNS.values()) == 7
    assert A.GUNS["fixe_us"].label == "Artillerie fixe — États-Unis"
    # chaque faction a son artillerie fixe et au moins un canon automoteur
    for faction in A.FACTIONS:
        kinds = {g.kind for g in A.GUNS.values() if g.faction == faction}
        assert kinds == {"fixe", "spa"}


# Tables de l'artillerie fixe de l1tku/hll-arty-map-calculator v1.4.7 (js/ballistics.js, « Update 22 ») :
# CAN est la même table que GB ; l'Afrikakorps (« AFRIKA KORPS ») est rangé avec GER (script.js).
L1TKU_FIXED = {
    "fixe_can": {100: 533, 200: 516, 800: 409, 1500: 284, 1600: 267},
    "fixe_dak": {100: 978, 200: 954, 800: 812, 1500: 646, 1600: 622},
}


def test_canada_and_afrikakorps_are_in_the_list_with_the_right_guns():
    assert A.FACTIONS["can"] == "Canada" and "Afrikakorps" in A.FACTIONS["dak"]
    by_faction = {f: [g.key for g in A.GUNS.values() if g.faction == f] for f in A.FACTIONS}
    assert by_faction["can"] == ["fixe_can", "spa_avre_can"]
    assert by_faction["dak"] == ["fixe_dak", "spa_panzer3n"]   # (clé d'avant gardée)
    assert by_faction["ger"] == ["fixe_ger", "spa_sturmpanzer"]
    assert by_faction["gb"] == ["fixe_gb", "spa_bishop", "spa_avre"]
    assert "Même canon que le Royaume-Uni." in A.GUNS["fixe_can"].note
    assert "Même canon que l'Allemagne." in A.GUNS["fixe_dak"].note
    assert A.GUNS["fixe_can"].label == "Artillerie fixe — Canada"
    for key, points in L1TKU_FIXED.items():
        for meters, mil in points.items():
            assert A.solve(key, meters).mil_rounded == mil, (key, meters)
    for meters in range(100, 1601, 25):   # mêmes nombres que la faction d'origine
        assert A.solve("fixe_can", meters) == A.solve("fixe_gb", meters)
        assert A.solve("fixe_dak", meters) == A.solve("fixe_ger", meters)
    # même char pour le Canada : mêmes réglages que l'AVRE britannique, pente et hauteur comprises
    avre, can = A.GUNS["spa_avre"], A.GUNS["spa_avre_can"]
    assert (can.min_m, can.max_m) == (avre.min_m, avre.max_m)
    for meters in (17, 60, 150, 250, 330, 400):
        for tilt, height in ((0, 0), (30, 0), (-20, 10), (0, -15)):
            assert A.solve("spa_avre_can", meters, tilt_mil=tilt, height_diff_m=height) == \
                A.solve("spa_avre", meters, tilt_mil=tilt, height_diff_m=height)
        assert A.second_opinion("spa_avre_can", meters) == A.second_opinion("spa_avre", meters)
    assert A.table("spa_avre_can") == A.table("spa_avre")


def test_measured_distance_just_past_the_end_of_range_is_fired_at_the_end():
    """Cartes de 1 984 m : une vraie distance de 1 600 m est mesurée jusqu'à 1 613 m."""
    for key in FIXED_KEYS:
        typed, measured = A.solve(key, 1613), A.solve(key, 1613, measured=True)
        assert not typed.in_range and typed.message.startswith("Trop loin")   # à la main : strict
        end = A.solve(key, 1600)
        assert measured.in_range and measured.mil_rounded == end.mil_rounded
        assert measured.approx and measured.message == A.END_OF_RANGE_MESSAGE
        assert A.solve(key, 1616, measured=True).in_range
        assert not A.solve(key, 1616.5, measured=True).in_range     # au-delà de 1 % : trop loin
        assert A.solve(key, 1200, measured=True) == A.solve(key, 1200)  # ailleurs : rien ne change
    assert A.solve("fixe_us", 1613, measured=True).mil_rounded == 622
    assert "tir d'essai" in A.END_OF_RANGE_MESSAGE
    # canon automoteur : rien ne change
    hi = A.GUNS["spa_kv2"].max_m
    assert A.solve("spa_kv2", hi + 3, measured=True) == A.solve("spa_kv2", hi + 3)


def test_gun_is_frozen_and_sources_are_listed():
    with pytest.raises(Exception):
        A.GUNS["fixe_us"].min_m = 5  # type: ignore[misc]
    assert len(A.SOURCES) >= 2
    text = " ".join(A.SOURCES)
    assert "IanRos" in text and "l1tku" in text and "wagner-12" in text
    assert "IanRos" in A.SOURCE_SHORT and "l1tku" in A.SOURCE_SHORT
    assert "licence" not in A.SOURCE_SHORT and "patch" not in A.SOURCE_SHORT


def test_gun_note_drops_the_tilt_request_once_given():
    spa, avre, fixe = A.GUNS["spa_sherman105"], A.GUNS["spa_avre"], A.GUNS["fixe_us"]
    assert A.gun_note(spa, 0.0) == spa.note and "Donne le nombre rouge" in spa.note
    assert A.gun_note(spa, 40) == ("Calcul fait avec ton nombre rouge (40) : char qui pointe vers "
                                   "le haut = tu tires plus loin.")
    assert A.gun_note(spa, -12.5).startswith("Calcul fait avec ton nombre rouge (-12,5)")
    assert A.gun_note(avre, 10).endswith("Mortier à très courte portée.")
    assert A.gun_note(A.GUNS["spa_avre_can"], 10).endswith("Même char que le Royaume-Uni.")
    assert A.gun_note(fixe, 40) == fixe.note


@pytest.mark.parametrize("key", SPA_KEYS)
def test_spa_flat_range_matches_reference(key):
    lo, hi, _mil_lo, _mil_hi = REF_INFO[key]
    gun = A.GUNS[key]
    assert gun.min_m == pytest.approx(lo, abs=1e-6)
    assert gun.max_m == pytest.approx(hi, abs=1e-3)


# --------------------------------------------------------------------------------------------
# Artillerie fixe
# --------------------------------------------------------------------------------------------

@pytest.mark.parametrize("key, d100, d1600", [
    ("fixe_us", 978, 622), ("fixe_ger", 978, 622), ("fixe_urss", 1120, 800), ("fixe_gb", 533, 267),
])
def test_fixed_known_end_points(key, d100, d1600):
    near, far = A.solve(key, 100), A.solve(key, 1600)
    assert (near.mil_rounded, far.mil_rounded) == (d100, d1600)
    assert near.in_range and far.in_range and near.message == "" and far.message == ""
    assert (near.min_m, near.max_m) == (100, 1600)
    assert near.flight_s is None


@pytest.mark.parametrize("key, points", [
    ("fixe_us", {400: 907, 800: 812, 1000: 764, 1200: 717}),
    ("fixe_ger", {400: 907, 800: 812, 1000: 764, 1200: 717}),
    ("fixe_urss", {400: 1056, 800: 971, 1000: 928, 1200: 885}),
    ("fixe_gb", {400: 480, 800: 409, 1000: 373, 1200: 338}),
])
def test_fixed_intermediate_points(key, points):
    for meters, mil in points.items():
        assert A.solve(key, meters).mil_rounded == mil


@pytest.mark.parametrize("key", FIXED_KEYS)
def test_fixed_follows_ianros_formula_every_metre(key):
    a, b = IANROS_FIXED[key]
    for meters in range(100, 1601):
        sol = A.solve(key, meters)
        assert sol.in_range
        assert sol.mil == pytest.approx(a - b * meters, abs=1e-9)
        assert sol.mil_rounded == math.floor(a - b * meters + 0.5)
    assert A.solve(key, 743.5).mil == pytest.approx(a - b * 743.5, abs=1e-9)


@pytest.mark.parametrize("key", FIXED_KEYS)
def test_fixed_out_of_range(key):
    close, far = A.solve(key, 99.9), A.solve(key, 1600.1)
    assert close.message == "Trop près : cette pièce tire entre 100 et 1600 m."
    assert far.message == "Trop loin : cette pièce tire entre 100 et 1600 m."
    for sol in (close, far):
        assert not sol.in_range and sol.mil is None and sol.mil_rounded is None
        assert (sol.min_m, sol.max_m) == (100, 1600)


def test_fixed_ignores_tilt_and_height():
    assert A.solve("fixe_us", 800, tilt_mil=50, height_diff_m=30).mil_rounded == A.solve("fixe_us", 800).mil_rounded


# --------------------------------------------------------------------------------------------
# Canons automoteurs : comparaison au calculateur l1tku (tables produites avec node)
# --------------------------------------------------------------------------------------------

@pytest.mark.parametrize("key", SPA_KEYS)
def test_spa_matches_l1tku_on_grid(key):
    cells = REF_GRID[key].split()
    assert len(cells) == len(REF_DISTS) * len(REF_TILTS) * len(REF_HEIGHTS)
    it = iter(cells)
    checked = exact = stuck = flagged = 0
    for dist in REF_DISTS:
        for tilt in REF_TILTS:
            for height in REF_HEIGHTS:
                want = next(it)
                sol = A.solve(key, dist, tilt_mil=tilt, height_diff_m=height)
                where = f"{key} {dist} m, pente {tilt}, hauteur {height}"
                if want in WARN_CODES:
                    assert not sol.in_range, where
                    assert sol.mil is None and sol.mil_rounded is None and sol.message, where
                elif not sol.in_range:
                    # Seul refus ajouté à la source sur cette grille : cible plus basse et proche, où la source
                    # répond sans avertir une valeur collée à la borne (−89 − pente) qui tombe plus loin.
                    assert height < 0 and int(want) == -89 - tilt, where
                    assert sol.message.startswith("Trop près : ici, cette pièce tire entre "), where
                    assert dist < sol.min_m - 1 and sol.mil is None and sol.mil_rounded is None, where
                    stuck += 1
                else:
                    if sol.approx:      # calcul de repli de la source : même valeur, mais signalée
                        assert height > 0 and sol.message == A.APPROX_MESSAGE, where
                        flagged += 1
                    else:
                        assert sol.message == "", where
                    assert abs(sol.mil_rounded - int(want)) <= 1, where
                    assert sol.mil_rounded == math.floor(sol.mil + 0.5), where
                    checked += 1
                    exact += sol.mil_rounded == int(want)
                assert math.isfinite(sol.min_m) and math.isfinite(sol.max_m) and sol.min_m <= sol.max_m, where
    assert checked > 250   # la grille contient bien des tirs possibles, pas seulement des refus
    assert exact >= 0.995 * checked     # ±1 toléré case par case, mais presque tout doit tomber pile
    assert (stuck, flagged) == REF_NEW[key]     # ni plus ni moins de refus ajoutés et de valeurs signalées


@pytest.mark.parametrize("key", SPA_KEYS)
def test_spa_matches_l1tku_on_flat_ground(key):
    cells = REF_FLAT[key].split()
    checked = 0
    for i, want in enumerate(cells):
        dist = 1 + i * REF_FLAT_STEP
        sol = A.solve(key, dist)
        if want in WARN_CODES:
            assert not sol.in_range, (key, dist)
        else:
            assert sol.in_range, (key, dist)
            assert abs(sol.mil_rounded - int(want)) <= 1, (key, dist)
            checked += 1
    assert checked > 40


@pytest.mark.parametrize("key", SPA_KEYS)
def test_spa_turret_limits_are_respected(key):
    lo, hi, mil_lo, mil_hi = REF_INFO[key]
    for dist in range(1, 2501, 3):
        for tilt in (-100, 0, 100):
            sol = A.solve(key, dist, tilt_mil=tilt)
            if sol.in_range:
                assert mil_lo <= sol.mil_rounded <= mil_hi
    # à plat : la portée annoncée est bien tirable, un peu au-delà ne l'est plus
    # (l'arrondi au millième laisse 2 ou 3 m de marge au bout de la portée, comme dans la source)
    assert A.solve(key, math.ceil(lo)).in_range
    assert A.solve(key, math.floor(hi)).in_range
    assert not A.solve(key, lo - 1).in_range
    assert not A.solve(key, hi + 5).in_range


@pytest.mark.parametrize("key", SPA_KEYS)
def test_spa_mils_grow_with_distance_on_flat_ground(key):
    gun = A.GUNS[key]
    previous = None
    for dist in range(math.ceil(gun.min_m), math.floor(gun.max_m) + 1):
        sol = A.solve(key, dist)
        assert sol.in_range, (key, dist)
        if previous is not None:
            assert sol.mil >= previous - 1e-3, (key, dist)
        previous = sol.mil


def test_rounding_is_the_same_as_the_source():
    # Math.round de JavaScript : la moitié monte toujours (round() de Python ferait 2 et -2 pour 2,5 et -2,5).
    assert [A._js_round(x) for x in (2.5, 3.5, -2.5, -3.5, 0.5, -0.5, 2.4999, 2.5001)] == [3, 4, -2, -3, 1, 0, 2, 3]


def test_spa_tilt_is_subtracted_and_height_raises_the_gun():
    flat = A.solve("spa_sherman105", 400)
    assert A.solve("spa_sherman105", 400, tilt_mil=50).mil == pytest.approx(flat.mil - 50, abs=1e-9)
    assert A.solve("spa_sherman105", 400, tilt_mil=-50).mil == pytest.approx(flat.mil + 50, abs=1e-9)
    higher = A.solve("spa_sherman105", 400, height_diff_m=10)
    lower = A.solve("spa_sherman105", 400, height_diff_m=-10)
    assert lower.mil < flat.mil < higher.mil
    # une pente qui monte allonge la portée, une pente qui descend la raccourcit
    assert A.solve("spa_sherman105", 400, tilt_mil=100).max_m > flat.max_m > A.solve(
        "spa_sherman105", 400, tilt_mil=-100).max_m


def test_spa_out_of_range_messages():
    far = A.solve("spa_sherman105", 800)
    assert not far.in_range and far.message == "Trop loin : cette pièce tire entre 23 et 719 m."
    close = A.solve("spa_sherman105", 10)
    assert not close.in_range and close.message == "Trop près : cette pièce tire entre 23 et 719 m."
    # avec une pente, la portée annoncée est celle du terrain
    slope = A.solve("spa_sherman105", 700, tilt_mil=-60)
    assert not slope.in_range and slope.message == "Trop loin : ici, cette pièce tire entre 23 et 652 m."
    assert A.solve("spa_sherman105", 800, tilt_mil=200).in_range     # en montée, 800 m devient possible
    # un message « entre X et Y m » ne contient jamais la distance demandée
    for key in SPA_KEYS:
        for dist in (5, 30, 150, 400, 900, 1300, 2400):
            for tilt in (-300, -60, 0, 60, 300):
                for height in (-300, -30, 0, 30, 300):
                    sol = A.solve(key, dist, tilt_mil=tilt, height_diff_m=height)
                    if sol.in_range:
                        continue
                    assert sol.message.endswith(".") and sol.mil is None
                    if " entre " in sol.message:
                        lo, hi = (int(w) for w in sol.message.split(" entre ")[1].rstrip(" m.").split(" et "))
                        assert not lo <= dist <= hi, (key, dist, tilt, height, sol.message)


def test_spa_limits_on_tilt_and_height():
    for tilt in (356, -356):       # à la limite : pas de message « penche trop », le calcul est tenté
        assert "penche trop" not in A.solve("spa_kv2", 400, tilt_mil=tilt).message
    assert A.solve("spa_kv2", 800, tilt_mil=356).in_range
    too_tilted = A.solve("spa_kv2", 400, tilt_mil=357)
    assert not too_tilted.in_range and "penche trop" in too_tilted.message
    too_high = A.solve("spa_kv2", 400, height_diff_m=-1001)
    assert not too_high.in_range and "hauteur" in too_high.message
    for bad in (float("nan"), float("inf"), "abc", None):
        assert not A.solve("spa_kv2", 400, tilt_mil=bad).in_range          # type: ignore[arg-type]
        assert not A.solve("spa_kv2", 400, height_diff_m=bad).in_range     # type: ignore[arg-type]
    assert A.solve("spa_kv2", 400, tilt_mil="12").mil_rounded == A.solve("spa_kv2", 400, tilt_mil=12).mil_rounded


@pytest.mark.parametrize("key", SPA_KEYS)
def test_spa_flight_time_is_a_plausible_estimate(key):
    gun = A.GUNS[key]
    times = [A.solve(key, d).flight_s for d in range(math.ceil(gun.min_m) + 30, math.floor(gun.max_m), 20)]
    assert all(t is not None and 0 < t < 30 for t in times)
    assert times == sorted(times)     # plus loin = plus long


# --------------------------------------------------------------------------------------------
# Canons automoteurs : refus et avertissements ajoutés après relecture (la source ne les a pas)
# --------------------------------------------------------------------------------------------

def _landing(key, sol, tilt, height):
    """Où tombe l'obus, d'après le modèle mesuré, avec le réglage rendu."""
    d = A._SPA[key]
    world = sol.mil + tilt
    return A._spa_forward(d, world) + A._spa_height_delta(d, world, height)


def test_spa_low_and_close_target_is_refused():
    # Avant : cible 10 m plus bas, 23 à 60 m donnaient tous −89, un réglage qui tombe à 63 m.
    for dist in (23, 25, 40, 60):
        sol = A.solve("spa_sherman105", dist, height_diff_m=-10)
        assert not sol.in_range and sol.mil is None and sol.mil_rounded is None, dist
        assert sol.message == "Trop près : ici, cette pièce tire entre 64 et 738 m."
    edge = A.solve("spa_sherman105", 63, height_diff_m=-10)      # −89 tombe à 63,3 m : là, c'est juste
    assert edge.in_range and edge.mil_rounded == -89 and edge.message == ""
    assert _landing("spa_sherman105", edge, 0, -10) == pytest.approx(63.3, abs=0.05)
    assert A.solve("spa_sherman105", 64, height_diff_m=-10).mil_rounded == -88
    assert A.solve("spa_sherman105", 70, height_diff_m=-10).mil_rounded == -79
    for key, height, dist, text in [
        ("spa_avre", -10, 30, "entre 54 et 358 m."), ("spa_sherman105", -20, 60, "entre 87 et 756 m."),
        ("spa_sherman105", -50, 100, "entre 136 et 807 m."), ("spa_sherman105", -2, 28, "entre 35 et 722 m."),
        ("spa_bishop", -10, 40, "entre 55 et 1273 m."), ("spa_kv2", -10, 40, "entre 62 et 739 m."),
        ("spa_sturmpanzer", -10, 40, "entre 53 et 620 m."), ("spa_panzer3n", -10, 40, "entre 56 et 621 m."),
    ]:
        sol = A.solve(key, dist, height_diff_m=height)
        assert not sol.in_range and sol.message == "Trop près : ici, cette pièce tire " + text, (key, height)
    # char qui pique du nez : même refus (avant : +111, sans rapport avec la distance)
    nose_down = A.solve("spa_sherman105", 40, tilt_mil=-200, height_diff_m=-10)
    assert not nose_down.in_range and nose_down.message == "Trop près : ici, cette pièce tire entre 64 et 489 m."
    # à plat, rien ne change au minimum de la pièce
    assert A.solve("spa_sherman105", 23).mil_rounded == -89 and A.solve("spa_sherman105", 23).message == ""


def test_spa_far_high_target_on_a_steep_slope_is_refused():
    # Même défaut à l'autre bout (char très incliné vers le haut, cible plus haute) :
    # avant, 855 à 903 m donnaient tous 460, un réglage qui tombe à 852 m.
    for dist in (856, 880, 903):
        sol = A.solve("spa_sherman105", dist, tilt_mil=340, height_diff_m=50)
        assert not sol.in_range and sol.mil is None, dist
        assert sol.message == "Trop loin : ici, cette pièce tire entre 47 et 852 m."
    last = A.solve("spa_sherman105", 852, tilt_mil=340, height_diff_m=50)
    assert last.in_range and last.mil_rounded == 459
    assert abs(_landing("spa_sherman105", last, 340, 50) - 852) < 0.01


@pytest.mark.parametrize("key", SPA_KEYS)
def test_spa_answer_lands_where_asked(key):
    """Un réglage rendu (hors valeurs signalées approximatives) retombe, d'après le modèle, à la distance demandée."""
    checked = 0
    top = int(A.GUNS[key].max_m * 1.3)
    for tilt in (-356, -30, 0, 200, 340):
        for height in (-50, -10, 0, 10, 50):
            for dist in range(15, top, 9):
                sol = A.solve(key, dist, tilt_mil=tilt, height_diff_m=height)
                if sol.in_range and not sol.approx:
                    assert abs(_landing(key, sol, tilt, height) - dist) <= 2.5, (key, dist, tilt, height)
                    checked += 1
    assert checked > 400


def test_spa_high_and_close_target_is_flagged_as_approximate():
    near = A.solve("spa_sherman105", 100, height_diff_m=20)
    assert near.in_range and near.approx and near.mil_rounded == 225 and near.message == A.APPROX_MESSAGE
    far = A.solve("spa_sherman105", 300, height_diff_m=20)
    assert far.in_range and not far.approx and far.mil_rounded == 235 and far.message == ""
    assert A.APPROX_MESSAGE.startswith("Valeur approximative") and "tir d'essai" in A.APPROX_MESSAGE

    def zone(key, height):
        dists = [d for d in range(1, 600) if A.solve(key, d, height_diff_m=height).approx]
        return dists[0], dists[-1], len(dists)

    # étendue de la zone où la source passe par son calcul de repli (pente nulle) : dès +2 m
    assert zone("spa_sherman105", 2) == (23, 42, 20)
    assert zone("spa_sherman105", 20) == (37, 171, 135)
    assert zone("spa_bishop", 50) == (231, 471, 241)
    # le saut connu à la sortie de la zone : le côté « repli » est signalé
    a, b = A.solve("spa_sturmpanzer", 194, height_diff_m=30), A.solve("spa_sturmpanzer", 195, height_diff_m=30)
    assert (a.mil_rounded, a.approx, b.mil_rounded, b.approx) == (245, True, 273, False)
    # jamais pour une cible à la même hauteur ou plus basse, ni pour l'artillerie fixe
    for key in SPA_KEYS:
        for height in (0, -2, -20, -100):
            for dist in range(15, 700, 13):
                assert not A.solve(key, dist, height_diff_m=height).approx, (key, dist, height)
    assert not A.solve("fixe_us", 800, height_diff_m=20).approx
    assert A.Solution(None, None, False, "x", 0.0, 0.0, None).approx is False      # champ facultatif


def test_fallback_height_formula_matches_the_source():
    # computeBallisticHeightDiffMils de la source, valeurs produites avec node. Les premières lignes ont un
    # angle de base nul : c'est le seul cas où la vitesse de repli (SPA_V0_MPS) sert.
    for base, x, y, want in [
        (0, 100, 10, 141.15159874549417), (0, 400, -30, 82.20190816444955), (0, 50, 2, 60.46012073470502),
        (0, 1500, 300, 201.06548002805462), (0, 900, 100, 531.2295247378995), (1e-9, 200, 20, 181.34400658749405),
        (35.7, 116, 10, 87.70181750317707), (85, 194, 30, 157.4161932741009), (-66.2, 30, 10, 329.2436532684861),
        (-24.5, 50, 30, 550.83135263371), (99.3, 471, 50, 108.79418718855895), (228.8, 400, -30, -80.30614476125731),
        (100, 0, 5, 0.0), (100, 200, 5000, 1559.2781508867918),
    ]:
        assert A._ballistic_height_diff_mils(base, x, y) == pytest.approx(want, abs=1e-9), (base, x, y)


def test_spa_announced_range_with_height():
    flat = A.solve("spa_sherman105", 400)
    assert (flat.min_m, flat.max_m) == (23, 719)
    # maximum : mêmes valeurs que maxRangeMetersAtTerrain de la source
    lower = A.solve("spa_sherman105", 400, height_diff_m=-10)
    assert (lower.min_m, lower.max_m) == pytest.approx((63.316, 738.381), abs=0.01)
    higher = A.solve("spa_sherman105", 400, height_diff_m=20)
    assert (higher.min_m, higher.max_m) == pytest.approx((36.4, 676.742), abs=0.3)
    assert A.solve("spa_sherman105", 400, height_diff_m=50).min_m == pytest.approx(110.2, abs=0.3)
    # avant : 23 m annoncés pour une cible 20 m plus haut, alors que rien n'est tirable sous 37 m
    assert not A.solve("spa_sherman105", 36, height_diff_m=20).in_range
    assert A.solve("spa_sherman105", 36, height_diff_m=20).message == "Trop près : ici, cette pièce tire entre 37 et 676 m."
    assert A.solve("spa_sherman105", 37, height_diff_m=20).in_range
    # char très incliné et cible plus haute : il reste des trous plus loin (le canon ne descend pas assez),
    # le minimum annoncé reste la première distance tirable (74 m)
    steep = A.solve("spa_bishop", 74, tilt_mil=334, height_diff_m=50)
    assert steep.in_range and steep.min_m == pytest.approx(73.3, abs=0.6)
    assert not A.solve("spa_bishop", 72, tilt_mil=334, height_diff_m=50).in_range
    hole = A.solve("spa_bishop", 500, tilt_mil=334, height_diff_m=50)
    assert not hole.in_range and hole.message == "Tir impossible ici : le canon ne descend pas assez bas pour cette cible."
    assert A.solve("spa_bishop", 1000, tilt_mil=334, height_diff_m=50).mil_rounded == -70
    # la source refuse au-delà de la portée à plat du modèle, même vers le bas : le maximum annoncé le sait
    deep = A.solve("spa_sherman105", 400, height_diff_m=-200)
    assert deep.max_m == pytest.approx(904.6, abs=0.05)
    assert A.solve("spa_sherman105", 904, height_diff_m=-200).in_range
    assert A.solve("spa_sherman105", 905, height_diff_m=-200).message == "Trop loin : ici, cette pièce tire entre 270 et 904 m."
    # bornes non entières : arrondies vers l'intérieur (601,8 m -> 601 ; 63,3 m -> 64)
    assert A.solve("spa_sturmpanzer", 700).message == "Trop loin : cette pièce tire entre 18 et 601 m."
    # tube presque horizontal à la butée (nombre rouge 89) : la hauteur compte quand même
    mins = [A.solve("spa_sherman105", 400, tilt_mil=t, height_diff_m=-10).min_m for t in (88, 89, 90)]
    assert mins == sorted(mins) and mins[2] - mins[0] < 4 and mins[0] > 140


@pytest.mark.parametrize("key", SPA_KEYS)
def test_spa_announced_range_is_what_solve_accepts(key):
    """Autour des deux bouts de la portée annoncée : tirable dedans, refusé dehors (à l'arrondi du millième près)."""
    checked = 0
    for tilt, height in ((0, 0), (0, -10), (0, 20), (-60, -10), (14, 50), (60, -20), (0, -50), (-356, -10), (89, -10)):
        sol = A.solve(key, 100, tilt_mil=tilt, height_diff_m=height)
        lo, hi = sol.min_m, sol.max_m
        where = (key, tilt, height, lo, hi)
        slack = 3 if key != "spa_bishop" else 7      # Bishop : un millième vaut 4 à 5 m

        def ok(dist):
            return A.solve(key, dist, tilt_mil=tilt, height_diff_m=height).in_range

        if hi - lo < 30 or not any(ok(d) for d in range(math.ceil(lo), math.floor(hi) + 1, 5)):
            continue        # rien de tirable avec cette pente et cette hauteur (ex. Bishop, nez à −356)
        checked += 1
        assert all(ok(d) for d in range(math.ceil(lo), math.ceil(lo) + 4)), where
        assert all(ok(d) for d in range(math.floor(hi) - 3, math.floor(hi) + 1)), where
        assert not any(ok(d) for d in range(max(1, math.floor(lo) - 30), math.floor(lo) - slack + 1)), where
        assert not any(ok(d) for d in range(math.ceil(hi) + slack, math.ceil(hi) + 30)), where
    assert checked >= 6


def test_spa_flight_time_follows_the_real_barrel_angle():
    flat = A.solve("spa_sherman105", 400)
    assert flat.flight_s == pytest.approx(4.40, abs=0.01)
    # même cible avec un char incliné : le tube pointe au même endroit, le temps de vol ne change pas
    for tilt in (100, -60):
        assert A.solve("spa_sherman105", 400, tilt_mil=tilt).flight_s == pytest.approx(flat.flight_s, rel=1e-9)
    assert A.solve("spa_sherman105", 400, height_diff_m=-10).flight_s != pytest.approx(flat.flight_s, rel=1e-3)


# --------------------------------------------------------------------------------------------
# Recoupement entre sources (écarts connus, voir le rapport)
# --------------------------------------------------------------------------------------------

@pytest.mark.parametrize("key", SPA_KEYS)
def test_ianros_formula_reproduces_the_sight_table_noted_by_l1tku(key):
    """Deux sources d'accord : la formule simple d'IanRos et la table du viseur relevée par l1tku (±1)."""
    a, b, lo, hi = IANROS_SPA[key]
    table = SIGHT_TABLES[key]
    assert (min(table), max(table)) == (lo, hi)
    for meters, mil in table.items():
        assert abs(a * meters + b - mil) <= 0.51
        assert abs(A.second_opinion(key, meters) - mil) <= 1


@pytest.mark.parametrize("key, worst", [
    ("spa_sherman105", 14), ("spa_kv2", 13), ("spa_sturmpanzer", 16), ("spa_panzer3n", 14),
    ("spa_bishop", 9), ("spa_avre", 16),
])
def test_known_gap_between_ballistic_model_and_simple_formula(key, worst):
    """Écart connu : le modèle l1tku s'éloigne de la formule simple, surtout à courte distance."""
    a, b, lo, hi = IANROS_SPA[key]
    gaps = [abs(a * m + b - A.solve(key, m).mil) for m in range(lo, hi + 1)]
    assert max(gaps) <= worst
    assert max(gaps) > worst - 2          # si la source change, ce test le dira
    assert gaps[-1] <= 6                  # au bout de la plage d'IanRos, les deux sources se rejoignent


def test_second_opinion_edges():
    assert A.second_opinion("spa_sherman105", 400) == 233
    assert A.second_opinion("spa_sherman105", 400, tilt_mil=10) == 223
    assert A.second_opinion("spa_sherman105", 199) is None
    assert A.second_opinion("spa_sherman105", 601) is None
    assert A.second_opinion("fixe_us", 400) is None
    assert A.second_opinion("inconnu", 400) is None
    assert A.second_opinion("spa_sherman105", float("nan")) is None
    assert A.second_opinion("spa_sherman105", "abc") is None      # type: ignore[arg-type]


# --------------------------------------------------------------------------------------------
# Jamais d'exception pour une entrée bizarre
# --------------------------------------------------------------------------------------------

@pytest.mark.parametrize("key", FIXED_KEYS + SPA_KEYS)
@pytest.mark.parametrize("distance", [
    -5, 0, -0.0, 1e-9, float("nan"), float("inf"), float("-inf"), 1e9, 1e300, sys.float_info.max,
    "abc", "", None, [], True,
])
def test_solve_never_raises_on_weird_distance(key, distance):
    sol = A.solve(key, distance)
    assert isinstance(sol, A.Solution)
    assert not sol.in_range
    assert sol.mil is None and sol.mil_rounded is None and sol.flight_s is None
    assert sol.message and sol.message[0].isupper() and sol.message.endswith(".")
    assert sol.min_m == A.GUNS[key].min_m and sol.max_m == A.GUNS[key].max_m


def test_solve_accepts_numbers_given_as_text_and_ints():
    assert A.solve("fixe_us", "800").mil_rounded == 812       # type: ignore[arg-type]
    assert A.solve("fixe_us", 800).mil_rounded == 812


def test_solve_unknown_gun_does_not_raise():
    for key in ("canon_inconnu", "", None, 3):
        sol = A.solve(key, 500)        # type: ignore[arg-type]
        assert not sol.in_range and sol.mil is None and "inconnue" in sol.message


def test_solve_random_inputs_never_raise():
    import random
    rng = random.Random(1234)
    keys = list(A.GUNS)
    for _ in range(4000):
        dist = rng.choice([rng.uniform(-50, 3000), rng.uniform(0, 60), 10 ** rng.uniform(-6, 12)])
        tilt = rng.choice([0, rng.uniform(-400, 400), rng.uniform(-30, 30)])
        height = rng.choice([0, rng.uniform(-1100, 1100), rng.uniform(-30, 30)])
        sol = A.solve(rng.choice(keys), dist, tilt_mil=tilt, height_diff_m=height)
        assert sol.message if not sol.in_range else sol.message == (A.APPROX_MESSAGE if sol.approx else "")
        assert not sol.approx or (sol.in_range and height > 0)
        assert (sol.mil is not None) == sol.in_range == (sol.mil_rounded is not None)
        if sol.in_range:
            assert math.isfinite(sol.mil)
        assert math.isfinite(sol.min_m) and math.isfinite(sol.max_m) and sol.min_m <= sol.max_m


# --------------------------------------------------------------------------------------------
# Aide-mémoire
# --------------------------------------------------------------------------------------------

def test_table_fixed_default():
    rows = A.table("fixe_us")
    assert rows[0] == (100, 978) and rows[-1] == (1600, 622)
    assert [m for m, _ in rows] == list(range(100, 1601, 50))
    mils = [mil for _, mil in rows]
    assert mils == sorted(mils, reverse=True)
    assert all(isinstance(m, int) and isinstance(mil, int) for m, mil in rows)


def test_table_spa_default_and_bounds():
    rows = A.table("spa_avre")
    assert [m for m, _ in rows] == [50, 100, 150, 200, 250, 300]
    assert [mil for _, mil in rows] == sorted(mil for _, mil in rows)
    assert A.table("spa_sherman105", 100, 300, 100) == [
        (m, A.solve("spa_sherman105", m).mil_rounded) for m in (100, 200, 300)]
    assert A.table("fixe_gb", start=1500, step=25) == [(m, A.solve("fixe_gb", m).mil_rounded)
                                                       for m in (1500, 1525, 1550, 1575, 1600)]
    # bornes hors portée : seules les distances tirables restent, et ça ne tourne pas sans fin
    assert A.table("fixe_us", -1e15, 1e15, 500) == [(500, 883), (1000, 764), (1500, 646)]
    assert A.table("fixe_us", 2000, 3000) == []
    assert A.table("fixe_us", 900, 100) == []
    assert A.table("canon_inconnu") == []


def test_table_rejects_bad_step():
    for step in (0, -10, float("nan"), "abc"):
        with pytest.raises(ValueError, match="pas"):
            A.table("fixe_us", step=step)       # type: ignore[arg-type]


# --------------------------------------------------------------------------------------------
# Carte : cases
# --------------------------------------------------------------------------------------------

def test_parse_grid_examples():
    assert A.parse_grid("E5") == (900.0, 900.0)
    assert A.parse_grid("A1") == (100.0, 100.0)
    assert A.parse_grid("J10") == (1900.0, 1900.0)
    assert A.parse_grid("e5-7") == pytest.approx((800 + 100 / 3, 800 + 100 / 3))
    assert A.parse_grid("E5 7 3") == pytest.approx((800 + 500 / 9, 800 + 500 / 9))
    assert A.parse_grid("E 5 k7") == pytest.approx(A.parse_grid("E5-7"))
    assert A.parse_grid("E5 numpad 7") == pytest.approx(A.parse_grid("E5-7"))     # avant : refusé


def test_parse_grid_equivalent_spellings():
    want = A.parse_grid("E5-7-3")
    for text in ("e573", "E5 73", " E5 - 7 - 3 ", "E5.7.3", "E5/7/3", "E5 kp7 kp3", "e5 K7 K3", "E5 pavé 7 3",
                 "E5\u00a07\u00a03", "E5,7,3", "E5_7_3", "E5 keypad 7 3", "E5 numpad 7 3", "E5 NumPad7 numpad3",
                 "E5 pad 7 3"):
        assert A.parse_grid(text) == pytest.approx(want), text
    assert A.parse_grid("E10") == (900.0, 1900.0)
    assert A.parse_grid("e 10") == (900.0, 1900.0)
    assert A.parse_grid("E105") == A.parse_grid("E10-5") == (900.0, 1900.0)
    assert A.parse_grid("E17") == A.parse_grid("E1-7")        # la ligne 17 n'existe pas : ligne 1, sous-case 7
    assert A.parse_grid("E10-7") == pytest.approx((800 + 100 / 3, 1800 + 100 / 3))


def test_parse_grid_keypad_layout():
    cx, cy = A.parse_grid("C4")
    third = 200 / 3
    layout = {7: (-1, -1), 8: (0, -1), 9: (1, -1), 4: (-1, 0), 5: (0, 0), 6: (1, 0), 1: (-1, 1), 2: (0, 1), 3: (1, 1)}
    for digit, (dx, dy) in layout.items():      # x vers l'est, y vers le sud : 7 8 9 en haut, 1 2 3 en bas
        assert A.parse_grid(f"C4-{digit}") == pytest.approx((cx + dx * third, cy + dy * third))
    assert A.parse_grid("C4-5-5") == pytest.approx((cx, cy))
    assert A.grid_cell_size("C4") == 200
    assert A.grid_cell_size("C4-5") == pytest.approx(66.667, abs=1e-3)
    assert A.grid_cell_size("C4-5-1") == pytest.approx(22.222, abs=1e-3)


def test_parse_grid_all_cells_stay_on_the_map():
    seen = set()
    for col in "ABCDEFGHIJ":
        for row in range(1, 11):
            for sub in ("", "-1", "-9", "-5-5", "-7-7", "-3-3"):
                x, y = A.parse_grid(f"{col}{row}{sub}")
                assert 0 < x < 2000 and 0 < y < 2000
                seen.add((round(x, 3), round(y, 3)))
    assert len(seen) == 100 * 5       # « -5-5 » retombe sur le centre de la case


@pytest.mark.parametrize("text", [
    "", "   ", "E", "K5", "Z1", "E0", "E5-0", "E50", "E11-0", "E5 1 2 3", "E5-1234", "5E", "55", "E5x", "E-5 a",
    "EE5", "É5", "E5 !", "E1 0", "E٥", None, 42, ["E5"],
])
def test_parse_grid_rejects_garbage_in_french(text):
    with pytest.raises(ValueError) as err:
        A.parse_grid(text)          # type: ignore[arg-type]
    message = str(err.value)
    assert message and message[0].isupper()
    with pytest.raises(ValueError):
        A.grid_distance("E5", text)     # type: ignore[arg-type]


def test_grid_distance():
    assert A.grid_distance("E5", "E5") == 0
    assert A.grid_distance("E5", "E6") == pytest.approx(200)
    assert A.grid_distance("E5", "F5") == pytest.approx(200)
    assert A.grid_distance("A1", "J10") == pytest.approx(1800 * math.sqrt(2))
    assert A.grid_distance("E5-7", "E5-9") == pytest.approx(400 / 3)
    assert A.grid_distance("C3", "F7") == pytest.approx(1000)           # 3 cases à l'est, 4 au sud
    assert A.grid_distance("B2-5", "g8 k5") == pytest.approx(A.grid_distance("G8", "B2"))
    assert A.solve("fixe_us", A.grid_distance("C3", "F7")).mil_rounded == 764


# --------------------------------------------------------------------------------------------
# Carte : pixels
# --------------------------------------------------------------------------------------------

def test_pixel_distance_and_scale():
    assert A.scale_from_square(100) == 2.0
    assert A.scale_from_square(200) == 1.0
    assert A.scale_from_square("80") == 2.5       # type: ignore[arg-type]
    assert A.pixel_distance((0, 0), (3, 4), 2.0) == pytest.approx(10.0)
    assert A.pixel_distance((10, 10), (10, 10), 2.0) == 0
    assert A.pixel_distance([120.5, 40], (320.5, 40), A.scale_from_square(100)) == pytest.approx(400)
    assert A.pixel_distance((0, 0), (3, 4), 2.0) == A.pixel_distance((3, 4), (0, 0), 2.0)


@pytest.mark.parametrize("bad", [0, -3, float("nan"), float("inf"), "abc", None])
def test_scale_and_pixel_distance_reject_bad_scale(bad):
    with pytest.raises(ValueError):
        A.scale_from_square(bad)            # type: ignore[arg-type]
    with pytest.raises(ValueError):
        A.pixel_distance((0, 0), (1, 1), bad)       # type: ignore[arg-type]


@pytest.mark.parametrize("point", [None, (1,), (1, 2, 3), ("a", "b"), (float("nan"), 0), 5,
                                   pytest.param((10 ** 400, 0), id="x_enorme"),
                                   pytest.param((0, -(10 ** 400)), id="y_enorme")])
def test_pixel_distance_rejects_bad_points(point):
    with pytest.raises(ValueError):
        A.pixel_distance(point, (0, 0), 1.0)        # type: ignore[arg-type]
    with pytest.raises(ValueError):
        A.pixel_distance((0, 0), point, 1.0)        # type: ignore[arg-type]


# --------------------------------------------------------------------------------------------
# Distance tapée
# --------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text, meters", [
    ("743", 743), ("743m", 743), ("743 m", 743), ("743 M", 743), (" 743 mètres ", 743), ("743 metres", 743),
    ("1 mètre", 1), ("0,74 km", 740), ("0.74km", 740), ("1,2 km", 1200), ("2 KM", 2000), ("1 kilomètre", 1000),
    ("1 250", 1250), ("1\u00a0250", 1250), ("1\u202f250 m", 1250), ("1 250,5", 1250.5), ("12,5", 12.5),
    ("12.5 m", 12.5), ("1.250", 1250), ("1,250", 1250), ("1'250", 1250), ("1,250 km", 1250), ("0,740", 0.74),
    ("+743", 743), ("743.", 743), ("0743", 743), (743, 743), (743.5, 743.5),
])
def test_parse_distance_accepts(text, meters):
    assert A.parse_distance(text) == pytest.approx(meters)


@pytest.mark.parametrize("text", [
    "", "   ", "abc", "m", "km", "-5", "−5", "0", "0 m", "0,0", "1.2.3", "1,2,3 km", "12 cm", "7 4 3 x", "1e3",
    "sept cents", ".", ",5", "743 m m", None, [], float("nan"), float("inf"), -3, 0, True,
    pytest.param(10 ** 400, id="entier_enorme"), pytest.param(-(10 ** 400), id="entier_enorme_negatif"),
    pytest.param("9" * 400, id="texte_400_chiffres"),
])
def test_parse_distance_rejects_in_french(text):
    with pytest.raises(ValueError) as err:
        A.parse_distance(text)          # type: ignore[arg-type]
    message = str(err.value)
    assert message[0].isupper() and message.endswith(".")
    assert "distance" in message.lower()


def test_huge_integers_give_a_french_error_not_an_overflow():
    # Avant : OverflowError (« int too large to convert to float ») au lieu d'une ValueError en français.
    with pytest.raises(ValueError, match="Distance illisible"):
        A.parse_distance(10 ** 400)
    with pytest.raises(ValueError, match="Point illisible"):
        A.pixel_distance((10 ** 400, 0), (0, 0), 1)
    with pytest.raises(ValueError, match="Échelle"):
        A.pixel_distance((0, 0), (1, 1), 10 ** 400)
    with pytest.raises(ValueError):
        A.scale_from_square(10 ** 400)
    assert not A.solve("fixe_us", 10 ** 400).in_range
    assert not A.solve("spa_kv2", 400, tilt_mil=10 ** 400).in_range
    assert A.table("fixe_us", start=10 ** 400, stop=10 ** 400) == A.table("fixe_us")     # bornes illisibles : ignorées


def test_parse_distance_then_solve():
    assert A.solve("fixe_urss", A.parse_distance("0,8 km")).mil_rounded == 971
    assert not A.solve("fixe_urss", A.parse_distance("99999999")).in_range


# --------------------------------------------------------------------------------------------
# Hygiène du module
# --------------------------------------------------------------------------------------------

def test_import_is_light_and_has_no_input_code():
    code = ("import sys; import wt_soundboard.artillery; "
            "bad = [m for m in ('scipy', 'numpy', 'tkinter', 'pynput', 'sounddevice', 'PIL', 'mss') "
            "if m in sys.modules]; print(bad)")
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "[]"
    source = (ROOT / "wt_soundboard" / "artillery.py").read_text(encoding="utf-8")
    for word in ("pynput", "keyboard", "SendInput", "ctypes", "pyautogui", "mouse", "subprocess", "open("):
        assert word not in source, word      # que du calcul : ni touches, ni clics, ni fichiers


def test_all_public_names_exist():
    for name in A.__all__:
        assert hasattr(A, name), name


# --------------------------------------------------------------------------------------------
# Tables de référence (produites avec node à partir de l1tku/hll-spa-calculator v2.2.7, dist/main.js)
# Une case = millièmes affichés par leur calculateur ; lettre = tir refusé (H butée haute, L butée basse,
# P plus près que le minimum testé, D au-delà de la portée du modèle).
# REF_GRID : pour chaque distance, chaque pente (nombre rouge), chaque différence de hauteur, dans cet ordre.
# --------------------------------------------------------------------------------------------

REF_DISTS = [10, 20, 25, 50, 75, 100, 150, 200, 250, 300, 350, 400, 500, 600, 700, 800, 1000, 1238, 1500, 2000, 2500]
REF_TILTS = [-200, -60, -7, 0, 14, 60, 200]
REF_HEIGHTS = [-80, -20, -5, 0, 1, 10, 40, 300]
REF_GRID = {
    "spa_sherman105": (
        "P P P P P H H H P P P P P H H H P P P P P H H H P P P P P H H H P P P P P H H H P P P P P H H H P P "
        "P P P H H H P P P P P H H H P P P P P P H H P P P P P P H H P P P P P P H H P P P P P P H H P P P P "
        "P P H H P P P P P P H H 111 111 111 118 155 H H H -29 -29 -29 -22 15 368 H H -82 -82 -82 -75 -38 315 "
        "H H -89 -89 -89 -82 -45 308 H H L L L L -59 294 H H L L L L L 248 H H L L L L L 108 H H 111 111 116 "
        "175 199 377 H H -29 -29 -24 35 59 237 H H -82 -82 -77 -18 6 184 H H -89 -89 -84 -25 -1 177 H H L L L "
        "-39 -15 163 H H L L L -85 -61 117 H H L L L L L -23 463 H 111 111 158 205 220 340 H H -29 -29 18 65 "
        "80 200 H H -82 -82 -35 12 27 147 H H -89 -89 -42 5 20 140 H H L L -56 -9 6 126 H H L L L -55 -40 80 "
        "444 H L L L L L -60 304 H 111 127 186 224 237 326 H H -29 -13 46 84 97 186 H H -82 -66 -7 31 44 133 "
        "419 H -89 -73 -14 24 37 126 412 H L -87 -28 10 23 112 398 H L L -74 -36 -23 66 352 H L L L L L -74 "
        "212 H 111 173 221 258 266 332 H H -29 33 81 118 126 192 385 H -82 -20 28 65 73 139 332 H -89 -27 21 "
        "58 66 132 325 H L -41 7 44 52 118 311 H L -87 -39 -2 6 72 265 H L L L L L -68 125 H 131 203 257 288 "
        "294 348 H H -9 63 117 148 154 208 351 H -62 10 64 95 101 155 298 H -69 3 57 88 94 148 291 H -83 -11 "
        "43 74 80 134 277 H L -57 -3 28 34 88 231 H L L L L L -52 91 H 159 226 294 322 328 371 H H 19 86 154 "
        "182 188 231 357 H -34 33 101 129 135 178 304 H -41 26 94 122 128 171 297 H -55 12 80 108 114 157 283 "
        "H L -34 34 62 68 111 237 H L L L -78 -72 -29 97 H 182 263 337 358 362 398 H H 42 123 197 218 222 258 "
        "363 H -11 70 144 165 169 205 310 H -18 63 137 158 162 198 303 H -32 49 123 144 148 184 289 H -78 3 "
        "77 98 102 138 243 H L L -63 -42 -38 -2 103 H 198 316 376 394 397 427 H H 58 176 236 254 257 287 377 "
        "H 5 123 183 201 204 234 324 H -2 116 176 194 197 227 317 H -16 102 162 180 183 213 303 H -62 56 116 "
        "134 137 167 257 H L -84 -24 -6 -3 27 117 H 213 367 414 429 432 456 H H 73 227 274 289 292 316 396 H "
        "20 174 221 236 239 263 343 H 13 167 214 229 232 256 336 H -1 153 200 215 218 242 322 H -47 107 154 "
        "169 172 196 276 H L -33 14 29 32 56 136 H 244 452 H H H H H H 104 312 345 355 357 378 444 H 51 259 "
        "292 302 304 325 391 H 44 252 285 295 297 318 384 H 30 238 271 281 283 304 370 H -16 192 225 235 237 "
        "258 324 H L 52 85 95 97 118 184 H 409 H H H H H H H 269 389 418 427 429 446 H H 216 336 365 374 376 "
        "393 451 H 209 329 358 367 369 386 444 H 195 315 344 353 355 372 430 H 149 269 298 307 309 326 384 H "
        "9 129 158 167 169 186 244 H H H H H H H H H 366 H H H H H H H 313 417 443 453 455 H H H 306 410 436 "
        "446 448 H H H 292 396 422 432 434 453 H H 246 350 376 386 388 407 465 H 106 210 236 246 248 267 325 "
        "H H H H H H H H H 463 H H H H H H H 410 H H H H H H H 403 H H H H H H H 389 H H H H H H H 343 452 H "
        "H H H H H 203 312 341 351 353 371 436 H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H "
        "H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H "
        "H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H "
        "H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H "
        "H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H "
        "H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H "
    ),
    "spa_kv2": (
        "P P P P P H H H P P P P P H H H P P P P P H H H P P P P P H H H P P P P P H H H P P P P P H H H P P "
        "P P P H H H P P P P P H H H P P P P P P H H P P P P P P H H P P P P P P H H P P P P P P H H P P P P "
        "P P H H P P P P P P H H 111 111 111 120 157 H H H -29 -29 -29 -20 17 370 H H -82 -82 -82 -73 -36 317 "
        "H H -89 -89 -89 -80 -43 310 H H L L L L -57 296 H H L L L L L 250 H H L L L L L 110 H H 111 111 118 "
        "175 201 377 H H -29 -29 -22 35 61 237 H H -82 -82 -75 -18 8 184 H H -89 -89 -82 -25 1 177 H H L L L "
        "-39 -13 163 H H L L L -85 -59 117 H H L L L L L -23 463 H 111 111 158 205 222 340 H H -29 -29 18 65 "
        "82 200 H H -82 -82 -35 12 29 147 H H -89 -89 -42 5 22 140 H H L L -56 -9 8 126 H H L L L -55 -38 80 "
        "444 H L L L L L -60 304 H 111 127 185 226 237 327 H H -29 -13 45 86 97 187 H H -82 -66 -8 33 44 134 "
        "420 H -89 -73 -15 26 37 127 413 H L -87 -29 12 23 113 399 H L L -75 -34 -23 67 353 H L L L L L -73 "
        "213 H 111 172 221 259 267 333 H H -29 32 81 119 127 193 386 H -82 -21 28 66 74 140 333 H -89 -28 21 "
        "59 67 133 326 H L -42 7 45 53 119 312 H L -88 -39 -1 7 73 266 H L L L L L -67 126 H 131 202 258 290 "
        "295 349 H H -9 62 118 150 155 209 353 H -62 9 65 97 102 156 300 H -69 2 58 90 95 149 293 H -83 -12 "
        "44 76 81 135 279 H L -58 -2 30 35 89 233 H L L L L L -51 93 H 159 227 296 322 328 371 H H 19 87 156 "
        "182 188 231 357 H -34 34 103 129 135 178 304 H -41 27 96 122 128 171 297 H -55 13 82 108 114 157 283 "
        "H L -33 36 62 68 111 237 H L L L -78 -72 -29 97 H 181 264 336 358 362 398 H H 41 124 196 218 222 258 "
        "363 H -12 71 143 165 169 205 310 H -19 64 136 158 162 198 303 H -33 50 122 144 148 184 289 H -79 4 "
        "76 98 102 138 243 H L L -64 -42 -38 -2 103 H 198 316 376 394 397 427 H H 58 176 236 254 257 287 377 "
        "H 5 123 183 201 204 234 324 H -2 116 176 194 197 227 317 H -16 102 162 180 183 213 303 H -62 56 116 "
        "134 137 167 257 H L -84 -24 -6 -3 27 117 H 213 366 414 429 432 456 H H 73 226 274 289 292 316 396 H "
        "20 173 221 236 239 263 343 H 13 166 214 229 232 256 336 H -1 152 200 215 218 242 322 H -47 106 154 "
        "169 172 196 276 H L -34 14 29 32 56 136 H 244 452 H H H H H H 104 312 345 355 357 378 443 H 51 259 "
        "292 302 304 325 390 H 44 252 285 295 297 318 383 H 30 238 271 281 283 304 369 H -16 192 225 235 237 "
        "258 323 H L 52 85 95 97 118 183 H 409 H H H H H H H 269 389 417 426 428 446 H H 216 336 364 373 375 "
        "393 453 H 209 329 357 366 368 386 446 H 195 315 343 352 354 372 432 H 149 269 297 306 308 326 386 H "
        "9 129 157 166 168 186 246 H H H H H H H H H 366 H H H H H H H 313 417 446 455 457 H H H 306 410 439 "
        "448 450 466 H H 292 396 425 434 436 452 H H 246 350 379 388 390 406 464 H 106 210 239 248 250 266 "
        "324 H H H H H H H H H 463 H H H H H H H 410 H H H H H H H 403 H H H H H H H 389 H H H H H H H 343 "
        "451 H H H H H H 203 311 340 350 352 370 434 H H H H H H H H H H H H H H H H H H H H H H H H H H H H "
        "H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H "
        "H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H "
        "H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H "
        "H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H "
        "H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H "
        "H H H "
    ),
    "spa_sturmpanzer": (
        "P P P P P H H H P P P P P H H H P P P P P H H H P P P P P H H H P P P P P H H H P P P P P H H H P P "
        "P P P H H H 111 111 111 118 155 H H H -29 -29 -29 -22 15 454 H H -82 -82 -82 -75 -38 401 H H -89 -89 "
        "-89 -82 -45 394 H H L L L L -59 380 H H L L L L L 334 H H L L L L L 194 H H 111 111 111 136 166 H H "
        "H -29 -29 -29 -4 26 385 H H -82 -82 -82 -57 -27 332 H H -89 -89 -89 -64 -34 325 H H L L L -78 -48 "
        "311 H H L L L L L 265 H H L L L L L 125 H H 111 111 133 186 206 387 H H -29 -29 -7 46 66 247 H H -82 "
        "-82 -60 -7 13 194 H H -89 -89 -67 -14 6 187 H H L L -81 -28 -8 173 H H L L L -74 -54 127 H H L L L L "
        "L -13 H H 111 113 169 211 226 346 H H -29 -27 29 71 86 206 H H -82 -80 -24 18 33 153 H H -89 -87 -31 "
        "11 26 146 H H L L -45 -3 12 132 H H L L L -49 -34 86 451 H L L L L L -54 311 H 111 145 194 230 241 "
        "332 H H -29 5 54 90 101 192 H H -82 -48 1 37 48 139 425 H -89 -55 -6 30 41 132 418 H L -69 -20 16 27 "
        "118 404 H L L -66 -30 -19 72 358 H L L L L L -68 218 H 115 184 228 262 269 336 H H -25 44 88 122 129 "
        "196 388 H -78 -9 35 69 76 143 335 H -85 -16 28 62 69 136 328 H L -30 14 48 55 122 314 H L -76 -32 2 "
        "9 76 268 H L L L L L -64 128 H 149 210 263 290 295 357 H H 9 70 123 150 155 217 353 H -44 17 70 97 "
        "102 164 300 H -51 10 63 90 95 157 293 H -65 -4 49 76 81 143 279 H L -50 3 30 35 97 233 H L L L L L "
        "-43 93 H 171 233 297 329 336 388 H H 31 93 157 189 196 248 385 H -22 40 104 136 143 195 332 H -29 33 "
        "97 129 136 188 325 H -43 19 83 115 122 174 311 H -89 -27 37 69 76 128 265 H L L L -71 -64 -12 125 H "
        "190 271 351 377 382 424 H H 50 131 211 237 242 284 399 H -3 78 158 184 189 231 346 H -10 71 151 177 "
        "182 224 339 H -24 57 137 163 168 210 325 H -70 11 91 117 122 164 279 H L L -49 -23 -18 24 139 H 207 "
        "327 405 425 429 463 H H 67 187 265 285 289 323 421 H 14 134 212 232 236 270 368 H 7 127 205 225 229 "
        "263 361 H -7 113 191 211 215 249 347 H -53 67 145 165 169 203 301 H L -73 5 25 29 63 161 H 220 400 "
        "456 H H H H H 80 260 316 332 335 362 448 H 27 207 263 279 282 309 395 H 20 200 256 272 275 302 388 H "
        "6 186 242 258 261 288 374 H -40 140 196 212 215 242 328 H L 0 56 72 75 102 188 H 250 H H H H H H H "
        "110 373 411 424 425 447 H H 57 320 358 371 372 394 466 H 50 313 351 364 365 387 459 H 36 299 337 350 "
        "351 373 445 H -10 253 291 304 305 327 399 H L 113 151 164 165 187 259 H H H H H H H H H 345 H H H H "
        "H H H 292 431 459 H H H H H 285 424 452 464 466 H H H 271 410 438 450 452 H H H 225 364 392 404 406 "
        "426 H H 85 224 252 264 266 286 356 H H H H H H H H H H H H H H H H H 431 H H H H H H H 424 H H H H H "
        "H H 410 H H H H H H H 364 H H H H H H H 224 350 388 400 403 428 H H H H H H H H H H H H H H H H H H "
        "H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H D H H H H H H H H H H H H H H H H H "
        "H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H "
        "H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H "
        "H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H "
        "H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H "
        "H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H "
        "H H H H H H H H H H H H H H H H H H H H "
    ),
    "spa_panzer3n": (
        "P P P P P H H H P P P P P H H H P P P P P H H H P P P P P H H H P P P P P H H H P P P P P H H H P P "
        "P P P H H H 111 111 111 121 181 H H H -29 -29 -29 -19 41 456 H H -82 -82 -82 -72 -12 403 H H -89 -89 "
        "-89 -79 -19 396 H H L L L L -33 382 H H L L L L -79 336 H H L L L L L 196 H H 111 111 111 140 191 H "
        "H H -29 -29 -29 0 51 389 H H -82 -82 -82 -53 -2 336 H H -89 -89 -89 -60 -9 329 H H L L L -74 -23 315 "
        "H H L L L L -69 269 H H L L L L L 129 H H 111 111 132 188 213 389 H H -29 -29 -8 48 73 249 H H -82 "
        "-82 -61 -5 20 196 H H -89 -89 -68 -12 13 189 H H L L -82 -26 -1 175 H H L L L -72 -47 129 H H L L L "
        "L L -11 H H 111 111 168 212 229 347 H H -29 -29 28 72 89 207 H H -82 -82 -25 19 36 154 H H -89 -89 "
        "-32 12 29 147 H H L L -46 -2 15 133 H H L L L -48 -31 87 451 H L L L L L -53 311 H 111 144 193 231 "
        "243 332 H H -29 4 53 91 103 192 H H -82 -49 0 38 50 139 426 H -89 -56 -7 31 43 132 419 H L -70 -21 "
        "17 29 118 405 H L L -67 -29 -17 72 359 H L L L L L -68 219 H 115 183 226 264 271 341 H H -25 43 86 "
        "124 131 201 390 H -78 -10 33 71 78 148 337 H -85 -17 26 64 71 141 330 H L -31 12 50 57 127 316 H L "
        "-77 -34 4 11 81 270 H L L L L L -59 130 H 151 209 264 292 297 361 H H 11 69 124 152 157 221 355 H "
        "-42 16 71 99 104 168 302 H -49 9 64 92 97 161 295 H -63 -5 50 78 83 147 281 H L -51 4 32 37 101 235 "
        "H L L L L L -39 95 H 171 232 298 336 341 391 H H 31 92 158 196 201 251 389 H -22 39 105 143 148 198 "
        "336 H -29 32 98 136 141 191 329 H -43 18 84 122 127 177 315 H -89 -28 38 76 81 131 269 H L L L -64 "
        "-59 -9 129 H 190 272 353 380 385 426 H H 50 132 213 240 245 286 402 H -3 79 160 187 192 233 349 H "
        "-10 72 153 180 185 226 342 H -24 58 139 166 171 212 328 H -70 12 93 120 125 166 282 H L L -47 -20 "
        "-15 26 142 H 206 337 407 427 431 464 H H 66 197 267 287 291 324 423 H 13 144 214 234 238 271 370 H 6 "
        "137 207 227 231 264 363 H -8 123 193 213 217 250 349 H -54 77 147 167 171 204 303 H L -63 7 27 31 64 "
        "163 H 219 403 457 H H H H H 79 263 317 334 337 365 451 H 26 210 264 281 284 312 398 H 19 203 257 274 "
        "277 305 391 H 5 189 243 260 263 291 377 H -41 143 197 214 217 245 331 H L 3 57 74 77 105 191 H 249 H "
        "H H H H H H 109 377 414 426 429 450 H H 56 324 361 373 376 397 466 H 49 317 354 366 369 390 459 H 35 "
        "303 340 352 355 376 445 H -11 257 294 306 309 330 399 H L 117 154 166 169 190 259 H H H H H H H H H "
        "348 H H H H H H H 295 429 459 H H H H H 288 422 452 463 466 H H H 274 408 438 449 452 H H H 228 362 "
        "392 403 406 426 H H 88 222 252 263 266 286 355 H H H H H H H H H H H H H H H H H 428 H H H H H H H "
        "421 H H H H H H H 407 H H H H H H H 361 H H H H H H H 221 349 387 400 402 427 H H H H H H H H H H H "
        "H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H D H H H H H H H H H H "
        "H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H "
        "H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H "
        "H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H "
        "H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H "
        "H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H "
        "H H H H H H H H H H H H H H H H H H H H H H H H H H H "
    ),
    "spa_bishop": (
        "P P P P P H H H P P P P P H H H P P P P P H H H P P P P P H H H P P P P P H H H P P P P P H H H P P "
        "P P P H H H 111 111 111 114 145 H H H -29 -29 -29 -26 5 H H H -82 -82 -82 -79 -48 H H H -89 -89 -89 "
        "-86 -55 H H H L L L L -69 H H H L L L L L H H H L L L L L 190 H H 111 111 111 129 156 H H H -29 -29 "
        "-29 -11 16 H H H -82 -82 -82 -64 -37 H H H -89 -89 -89 -71 -44 H H H L L L -85 -58 H H H L L L L L "
        "259 H H L L L L L 119 H H 111 111 128 171 187 H H H -29 -29 -12 31 47 232 H H -82 -82 -65 -22 -6 179 "
        "H H -89 -89 -72 -29 -13 172 H H L L -86 -43 -27 158 H H L L L -89 -73 112 H H L L L L L -28 H H 111 "
        "111 160 192 203 H H H -29 -29 20 52 63 187 H H -82 -82 -33 -1 10 134 H H -89 -89 -40 -8 3 127 H H L "
        "L -54 -22 -11 113 H H L L L -68 -57 67 H H L L L L L -73 H H 111 138 180 205 214 H H H -29 -2 40 65 "
        "74 167 H H -82 -55 -13 12 21 114 H H -89 -62 -20 5 14 107 H H L -76 -34 -9 0 93 H H L L -80 -55 -46 "
        "47 H H L L L L L L 193 H 112 170 202 226 232 H H H -28 30 62 86 92 154 H H -81 -23 9 33 39 101 H H "
        "-88 -30 2 26 32 94 H H L -44 -12 12 18 80 H H L L -58 -34 -28 34 231 H L L L L L L 91 H 141 191 220 "
        "242 246 H H H 1 51 80 102 106 144 H H -52 -2 27 49 53 91 250 H -59 -9 20 42 46 84 243 H -73 -23 6 28 "
        "32 70 229 H L -69 -40 -18 -14 24 183 H L L L L L L 43 H 160 205 237 253 256 H H H 20 65 97 113 116 "
        "147 H H -33 12 44 60 63 94 222 H -40 5 37 53 56 87 215 H -54 -9 23 39 42 73 201 H L -55 -23 -7 -4 27 "
        "155 H L L L L L L 15 H 176 218 251 264 267 H H H 36 78 111 124 127 153 259 H -17 25 58 71 74 100 206 "
        "H -24 18 51 64 67 93 199 H -38 4 37 50 53 79 185 H -84 -42 -9 4 7 33 139 H L L L L L L -1 H 188 232 "
        "262 H H H H H 48 92 122 135 137 160 252 H -5 39 69 82 84 107 199 H -12 32 62 75 77 100 192 H -26 18 "
        "48 61 63 86 178 H -72 -28 2 15 17 40 132 H L L L L L L -8 H 197 244 H H H H H H 57 104 135 145 147 "
        "167 247 H 4 51 82 92 94 114 194 H -3 44 75 85 87 107 187 H -17 30 61 71 73 93 173 H -63 -16 15 25 27 "
        "47 127 H L L L L L L -13 H 215 H H H H H H H 75 131 156 165 167 184 241 H 22 78 103 112 114 131 188 "
        "H 15 71 96 105 107 124 181 H 1 57 82 91 93 110 167 H -45 11 36 45 47 64 121 H L L L L L -76 -19 H "
        "232 H H H H H H H 92 155 178 186 187 200 250 H 39 102 125 133 134 147 197 H 32 95 118 126 127 140 "
        "190 H 18 81 104 112 113 126 176 H -28 35 58 66 67 80 130 H L L -82 -74 -73 -60 -10 H 248 H H H H H H "
        "H 108 179 198 205 206 219 262 H 55 126 145 152 153 166 209 H 48 119 138 145 146 159 202 H 34 105 124 "
        "131 132 145 188 H -12 59 78 85 86 99 142 H L -81 -62 -55 -54 -41 2 H H H H H H H H H 137 202 219 225 "
        "226 238 H H 84 149 166 172 173 185 225 H 77 142 159 165 166 178 218 H 63 128 145 151 152 164 204 H "
        "17 82 99 105 106 118 158 H L -58 -41 -35 -34 -22 18 H H H H H H H H H 191 249 265 H H H H H 138 196 "
        "212 218 219 229 261 H 131 189 205 211 212 222 254 H 117 175 191 197 198 208 240 H 71 129 145 151 152 "
        "162 194 H -69 -11 5 11 12 22 54 H H H H H H H H H 255 H H H H H H H 202 257 H H H H H H 195 250 263 "
        "267 H H H H 181 236 249 253 254 262 H H 135 190 203 207 208 216 242 H -5 50 63 67 68 76 102 H H H H "
        "H H H H H H H H H H H H H H H H H H H H H H H H H H H H H 258 H H H H H H H 212 257 H H H H H H 72 "
        "117 129 132 133 140 163 H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H "
        "H H H H H H H H H H H 228 H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H "
        "H H H H H H H H H H H H H H H H H H H H H H H H H H "
    ),
    "spa_avre": (
        "P P P P P H H H P P P P P H H H P P P P P H H H P P P P P H H H P P P P P H H H P P P P P H H H P P "
        "P P P H H H 111 111 111 123 209 H H H -29 -29 -29 -17 69 H H H -82 -82 -82 -70 16 H H H -89 -89 -89 "
        "-77 9 H H H L L L L -5 H H H L L L L -51 338 H H L L L L L 198 H H 111 111 111 142 213 H H H -29 -29 "
        "-29 2 73 H H H -82 -82 -82 -51 20 338 H H -89 -89 -89 -58 13 331 H H L L L -72 -1 317 H H L L L L "
        "-47 271 H H L L L L L 131 H H 111 111 132 213 238 H H H -29 -29 -8 73 98 274 H H -82 -82 -61 20 45 "
        "221 H H -89 -89 -68 13 38 214 H H L L -82 -1 24 200 H H L L L -47 -22 154 H H L L L L L 14 H H 111 "
        "113 185 249 267 H H H -29 -27 45 109 127 244 H H -82 -80 -8 56 74 191 H H -89 -87 -15 49 67 184 H H "
        "L L -29 35 53 170 H H L L -75 -11 7 124 H H L L L L L -16 349 H 111 145 220 284 295 H H H -29 5 80 "
        "144 155 243 H H -82 -48 27 91 102 190 H H -89 -55 20 84 95 183 H H L -69 6 70 81 169 H H L L -40 24 "
        "35 123 H H L L L L L -17 275 H 116 205 304 341 347 H H H -24 65 164 201 207 269 H H -77 12 111 148 "
        "154 216 H H -84 5 104 141 147 209 H H L -9 90 127 133 195 H H L -55 44 81 87 149 352 H L L L -59 -53 "
        "9 212 H 152 279 H H H H H H 12 139 229 257 262 307 H H -41 86 176 204 209 254 H H -48 79 169 197 202 "
        "247 H H -62 65 155 183 188 233 H H L 19 109 137 142 187 342 H L L -31 -3 2 47 202 H 189 H H H H H H "
        "H 49 224 292 311 315 354 H H -4 171 239 258 262 301 H H -11 164 232 251 255 294 H H -25 150 218 237 "
        "241 280 H H -71 104 172 191 195 234 H H L -36 32 51 55 94 224 H 216 H H H H H H H 76 299 352 H H H H "
        "H 23 246 299 317 321 H H H 16 239 292 310 314 350 H H 2 225 278 296 300 336 H H -44 179 232 250 254 "
        "290 H H L 39 92 110 114 150 263 H 296 H H H H H H H 156 H H H H H H H 103 314 H H H H H H 96 307 H H "
        "H H H H 82 293 347 H H H H H 36 247 301 317 321 352 H H L 107 161 177 181 212 316 H H H H H H H H H "
        "267 H H H H H H H 214 H H H H H H H 207 H H H H H H H 193 H H H H H H H 147 327 H H H H H H 7 187 "
        "235 251 254 284 H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H "
        "335 H H H H H H H 195 H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H "
        "H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H "
        "H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H "
        "H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H "
        "H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H "
        "H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H "
        "H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H "
        "H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H "
        "H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H "
        "H H H H H H H H H H H H H H H H "
    ),
}
REF_FLAT_STEP = 7   # à plat : 1, 8, 15… m
REF_FLAT = {
    "spa_sherman105": (
        "P P P P -69 -48 -36 -25 -14 -7 1 7 13 18 23 29 34 39 43 48 52 57 62 66 71 75 79 83 87 91 94 98 103 "
        "109 114 120 125 130 135 140 145 150 155 160 165 170 174 179 184 189 194 199 204 209 214 219 224 229 "
        "234 238 243 248 252 257 262 266 271 275 280 285 289 294 299 304 309 314 319 324 329 334 339 344 349 "
        "354 359 365 370 375 380 385 390 396 401 406 411 416 422 428 434 441 447 454 462 H H H H H H H H H H "
        "H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H "
        "H H H H H H H H H H H H H H H H H H H H H H H "
    ),
    "spa_kv2": (
        "P P P -89 -68 -48 -36 -25 -14 -7 1 7 13 19 25 30 34 39 44 49 54 58 62 66 71 75 80 84 88 92 96 100 "
        "105 110 115 120 125 130 135 140 145 150 155 160 165 170 174 179 184 189 194 199 204 209 214 219 224 "
        "229 234 238 243 248 252 257 262 266 271 275 280 285 289 294 299 304 309 314 319 324 329 333 338 343 "
        "348 353 358 363 369 374 379 385 390 395 401 406 412 418 424 430 436 443 449 455 462 H H H H H H H H "
        "H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H "
        "H H H H H H H H H H H H H H H H H H H H H H H H H "
    ),
    "spa_sturmpanzer": (
        "P P P -75 -50 -37 -25 -14 -6 2 8 14 19 25 30 34 39 43 48 52 56 60 65 69 73 77 81 85 89 92 96 100 106 "
        "113 119 126 132 139 146 153 159 166 173 179 186 193 199 206 213 219 226 233 239 246 252 259 265 272 "
        "278 284 291 297 303 309 316 322 328 335 342 348 355 362 365 371 379 387 396 403 411 419 425 431 437 "
        "443 451 459 H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H "
        "H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H "
        "H H H H H H "
    ),
    "spa_panzer3n": (
        "P P P -72 -47 -35 -23 -12 -5 3 9 14 20 25 30 35 40 45 49 53 57 62 67 71 75 79 83 87 91 94 98 103 109 "
        "116 124 133 138 143 149 155 162 169 176 182 189 195 202 209 215 221 228 234 241 247 254 260 267 274 "
        "280 287 294 300 307 313 319 326 332 338 345 351 358 364 371 378 384 391 397 404 411 417 424 431 438 "
        "444 451 459 H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H "
        "H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H "
        "H H H H H H "
    ),
    "spa_bishop": (
        "P P P -80 -59 -45 -37 -29 -21 -14 -11 -7 -3 1 4 7 10 13 16 19 22 25 27 30 32 34 36 39 41 43 44 46 48 "
        "50 51 52 54 55 56 57 59 61 63 64 66 68 69 71 73 74 75 77 78 79 81 82 83 85 86 87 88 90 92 93 95 96 "
        "98 99 101 102 103 105 106 107 109 110 112 113 115 116 117 119 120 122 123 125 126 128 129 130 132 "
        "133 134 135 137 138 140 141 142 144 145 147 148 149 151 152 154 155 157 158 159 161 162 163 165 166 "
        "168 169 171 172 174 176 177 179 180 182 184 185 187 188 190 192 193 195 196 198 200 201 203 204 206 "
        "208 209 211 213 214 216 218 219 221 223 224 226 228 229 231 233 234 236 238 239 241 243 244 246 248 "
        "249 251 253 254 256 258 259 261 263 264 266 267 H H H H H H H H "
    ),
    "spa_avre": (
        "P P P -70 -43 -18 -2 13 23 33 43 53 63 73 83 91 99 106 114 122 130 139 146 153 160 169 177 184 194 "
        "202 209 216 225 233 240 247 254 263 272 281 288 296 304 313 322 331 341 350 H H H H H H H H H H H H "
        "H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H "
        "H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H H "
        "H H H H H H H H H H H H H H H H H H H H H H H H H H "
    ),
}
# Tables du viseur relevées par l1tku (« tables » de dist/main.js) : mètres -> millièmes.
SIGHT_TABLES = {
    "spa_sherman105": {
        200: 100, 225: 116, 250: 133, 275: 150, 300: 166, 325: 183, 350: 200, 375: 216, 400: 233, 425:
        250, 450: 266, 475: 283, 500: 300, 525: 316, 550: 333, 575: 350, 600: 366,
    },
    "spa_kv2": {
        200: 100, 225: 116, 250: 133, 275: 150, 300: 166, 325: 183, 350: 200, 375: 216, 400: 233, 425:
        250, 450: 266, 475: 283, 500: 300, 525: 316, 550: 333, 575: 350, 600: 366,
    },
    "spa_sturmpanzer": {
        200: 100, 220: 117, 240: 135, 260: 153, 280: 171, 300: 188, 320: 206, 340: 224, 360: 242, 380:
        260, 400: 277, 420: 295, 440: 313, 460: 331, 480: 348, 500: 366,
    },
    "spa_panzer3n": {
        200: 100, 220: 117, 240: 135, 260: 153, 280: 171, 300: 188, 320: 206, 340: 224, 360: 242, 380:
        260, 400: 277, 420: 295, 440: 313, 460: 331, 480: 348, 500: 366,
    },
    "spa_bishop": {
        200: 50, 240: 58, 280: 65, 320: 73, 360: 81, 400: 89, 440: 97, 480: 105, 520: 112, 560: 120,
        600: 128, 640: 136, 680: 144, 720: 151, 760: 159, 800: 167,
    },
    "spa_avre": {
        100: 100, 110: 110, 120: 120, 130: 131, 140: 141, 150: 152, 160: 162, 170: 173, 180: 183, 190:
        194, 200: 204, 210: 215, 220: 225, 230: 235, 240: 246, 250: 256,
    },
}
# Sur REF_GRID : (tirs refusés ici alors que la source répond une valeur collée, valeurs signalées approximatives).
REF_NEW = {
    "spa_sherman105": (36, 47), "spa_kv2": (36, 47), "spa_sturmpanzer": (40, 52),
    "spa_panzer3n": (40, 52), "spa_bishop": (40, 56), "spa_avre": (40, 23),
}
REF_INFO = {   # portée à plat et butées, d'après le calculateur l1tku
    "spa_sherman105": (23, 719, -89, 466),
    "spa_kv2": (22, 720, -89, 466),
    "spa_sturmpanzer": (18, 601.792, -89, 466),
    "spa_panzer3n": (18, 602.375, -89, 466),
    "spa_bishop": (19, 1238, -89, 267),
    "spa_avre": (17, 334, -89, 356),
}
