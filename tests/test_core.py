import math
import sys
import time
from pathlib import Path

import numpy as np
import pytest

from wt_soundboard import screen
from wt_soundboard.audio import MicSource, OutputMixer, SoundLibrary, fit_channels, resample
from wt_soundboard.config import Config, new_template
from wt_soundboard.engine import Engine, TriggerState
from wt_soundboard.nations import nation_from_vehicle_type
from wt_soundboard.ui import draw

sf = pytest.importorskip("soundfile")


# ------------------------------------------------------------------ nations
@pytest.mark.parametrize("vtype,expected", [
    ("germ_pzkpfw_VI_ausf_h1_tiger", "germany"),
    ("tankModels/us_m4a3e8_76w_sherman", "usa"),
    ("ussr_t_34_1941", "ussr"),
    ("uk_a_22f_churchill_vii", "uk"),
    ("jp_type_97_chi_ha", "japan"),
    ("it_m13_40", "italy"),
    ("fr_amx_13", "france"),
    ("sw_strv_103a", "sweden"),
    ("il_merkava_mk_1", "israel"),
    ("cn_type_59", "china"),
    ("dummy_plane", None),
    (None, None),
])
def test_nation_from_type(vtype, expected):
    assert nation_from_vehicle_type(vtype) == expected


# ------------------------------------------------------------------ images
def _scene(with_icon: bool, shift=(0, 0), noise=0):
    rng = np.random.default_rng(1)
    img = np.full((400, 600, 3), 40, np.uint8)
    img += rng.integers(0, 15, img.shape, dtype=np.uint8)
    if with_icon:
        x, y = 300 + shift[0], 350 + shift[1]
        cvimg = img[y:y + 30, x:x + 30]
        cvimg[:] = (30, 30, 200)
        cvimg[8:22, 8:22] = (255, 255, 255)
    if noise:
        img = np.clip(img.astype(int) + rng.integers(-noise, noise, img.shape), 0, 255).astype(np.uint8)
    return img


def test_match_score_detects_icon_with_shift_and_noise():
    ref = _scene(True)
    template = ref[350:380, 300:330].copy()
    region = screen.abs_to_rel((300, 350, 30, 30), (600, 400))
    box = screen.search_box(region, (600, 400))
    x, y, w, h = box

    present = _scene(True, shift=(4, -3), noise=12)
    absent = _scene(False, noise=12)
    s_on = screen.match_score(present[y:y + h, x:x + w], template)
    s_off = screen.match_score(absent[y:y + h, x:x + w], template)
    assert s_on > 0.85
    assert s_off < 0.5


def test_flat_template_uses_colour_distance():
    tpl = np.full((10, 10, 3), (0, 0, 220), np.uint8)
    same = np.full((20, 20, 3), (0, 0, 215), np.uint8)
    other = np.full((20, 20, 3), (200, 200, 200), np.uint8)
    assert screen.match_score(same, tpl) > 0.9
    assert screen.match_score(other, tpl) < 0.5


def test_template_scaling_for_new_resolution():
    tpl = np.zeros((20, 40, 3), np.uint8)
    out = screen.scale_template(tpl, (1920, 1080), (2560, 1440))
    assert out.shape[:2] == (27, 53)
    assert screen.scale_template(tpl, (1920, 1080), (1920, 1080)) is tpl


def test_union_box():
    assert screen.union_box([(0, 0, 10, 10), (20, 5, 5, 30)]) == (0, 0, 25, 35)


# ------------------------------------------------------------------ images : comme avec OpenCV
# L'appli comparait et redimensionnait les images avec OpenCV ; elle le fait maintenant avec
# numpy. Les résultats qu'OpenCV (5.1.0) donnait sur les cas ci-dessous sont gardés dans
# tests/data/match_ref.npz : le nouveau calcul doit redonner les mêmes. Les images sont
# fabriquées par des calculs en entiers, pour être les mêmes sur toutes les machines.
@pytest.fixture(scope="module")
def ref():
    with np.load(Path(__file__).parent / "data" / "match_ref.npz") as data:
        return {name: data[name] for name in data.files}


def _noise(shape, seed):
    """Bruit toujours le même (pas le générateur de numpy : sa suite peut changer d'une version à
    l'autre)."""
    n = np.arange(int(np.prod(shape)), dtype=np.uint64) + np.uint64(seed * 1_000_003)
    for shift, factor in ((15, 2246822519), (13, 3266489917)):
        n = ((n ^ (n >> np.uint64(shift))) * np.uint64(factor)) & np.uint64(0xFFFFFFFF)
    return ((n ^ (n >> np.uint64(16))) & np.uint64(0xFF)).astype(np.uint8).reshape(shape)


def _game(size, box=None, dim=False):
    """Fausse image de jeu (BGR) de taille ``size``, ou seulement son morceau ``box`` = (x, y,
    largeur, hauteur) : fond en dégradé, damier léger, et une icône (carré sombre, rond rouge,
    barre blanche) en bas à droite. Dessinée pareil à toutes les tailles d'écran."""
    w, h = size
    x0, y0, bw, bh = box or (0, 0, w, h)
    y, x = np.mgrid[y0:y0 + bh, x0:x0 + bw]
    u, v = (2 * x + 1) * 500 // w, (2 * y + 1) * 500 // h  # position en millièmes de l'écran
    img = np.empty((bh, bw, 3), np.uint8)
    img[..., 0] = 40 + u // 20 + (v // 7) % 9
    img[..., 1] = 60 + v // 12 + ((u // 50 + v // 80) % 2) * 14
    img[..., 2] = 50 + (u * v) // 9000
    icon = (u >= 700) & (u < 860) & (v >= 620) & (v < 880)
    img[icon] = (30, 30, 30)
    img[icon & ((16 * (u - 780)) ** 2 + (9 * (v - 750)) ** 2 < 900 ** 2)] = (40, 40, 220)
    img[icon & (abs(u - 780) < 9) & (v >= 660) & (v < 840)] = (250, 250, 250)
    if dim:  # l'icône grisée (pendant un rechargement, par exemple)
        img[icon] = (img[icon] * 0.45).astype(np.uint8)
    return img


def _rel_box(size, rel):
    w, h = size
    return (int(rel[0] * w), int(rel[1] * h), int(rel[2] * w), int(rel[3] * h))


ICON = (0.69, 0.60, 0.18, 0.30)  # où est l'icône de _game (part de l'écran)
ZONE = (0.62, 0.50, 0.32, 0.48)  # la zone où on la cherche


def _match_cases():
    """(nom, zone, modèle) : bruit, dégradés, motifs, modèles unis, zones unies, toutes tailles."""
    cases = []
    big = _noise((150, 300, 3), 1)
    cases.append(("bruit, modèle 200x80 dans 300x150", big, big[40:120, 60:260].copy()))
    small = _noise((80, 120, 3), 2)
    cases.append(("bruit, modèle 90x50 dans 120x80", small, small[20:70, 15:105].copy()))
    noisy = np.clip(big.astype(int) + _noise(big.shape, 3) // 8 - 16, 0, 255).astype(np.uint8)
    cases.append(("bruit, zone un peu changée", noisy, big[40:120, 60:260].copy()))
    cases.append(("bruit, modèle absent", big, _noise((80, 200, 3), 4)))
    cases.append(("bruit, tailles impaires", _noise((83, 157, 3), 5), _noise((83, 157, 3), 5)[11:48, 70:111].copy()))
    cases.append(("bruit, modèle aussi grand que la zone", small, small.copy()))
    cases.append(("bruit, même taille mais autre image", small, _noise(small.shape, 6)))
    cases.append(("bruit, petit", _noise((20, 20, 3), 7), _noise((20, 20, 3), 7)[4:14, 6:16].copy()))
    cases.append(("bruit, en gris", big[:, :, 0].copy(), big[40:120, 60:260, 0].copy()))
    cases.append(("bruit, en gris, absent", big[:, :, 1].copy(), _noise((50, 90), 8)))
    # image de jeu : icône présente, décalée, grisée, absente
    screen_size = (640, 360)
    icon = _game(screen_size, _rel_box(screen_size, ICON))
    zone = _rel_box(screen_size, ZONE)
    cases.append(("jeu, icône présente", _game(screen_size, zone), icon))
    moved = (zone[0] - 9, zone[1] + 6, zone[2], zone[3])
    cases.append(("jeu, icône décalée", _game(screen_size, moved), icon))
    cases.append(("jeu, icône grisée", _game(screen_size, zone, dim=True), icon))
    cases.append(("jeu, icône absente", _game(screen_size, (40, 30, zone[2], zone[3])), icon))
    grainy = np.clip(_game(screen_size, zone).astype(int) + _noise((zone[3], zone[2], 3), 9) // 10 - 12,
                     0, 255).astype(np.uint8)
    cases.append(("jeu, icône avec du grain", grainy, icon))
    cases.append(("jeu, en gris", _game(screen_size, zone)[:, :, 2].copy(), icon[:, :, 2].copy()))
    # modèle uni (ou presque) : on compare les couleurs
    flat = np.full((10, 12, 3), (0, 0, 220), np.uint8)
    cases.append(("uni, même couleur", np.full((20, 24, 3), (0, 0, 220), np.uint8), flat))
    cases.append(("uni, couleur voisine", np.full((20, 24, 3), (4, 3, 214), np.uint8), flat))
    cases.append(("uni, autre couleur", np.full((20, 24, 3), (200, 200, 200), np.uint8), flat))
    cases.append(("uni, dans du bruit", small, np.full((50, 90, 3), (128, 120, 110), np.uint8)))
    almost = np.clip(np.array([90, 140, 200]) + _noise((30, 40, 3), 10) % 5 - 2, 0, 255).astype(np.uint8)
    cases.append(("presque uni, présent", np.pad(almost, ((8, 8), (10, 10), (0, 0)), mode="edge"), almost))
    cases.append(("presque uni, absent", small, almost))
    bright = np.full((80, 200, 3), 255, np.uint8)
    cases.append(("uni, blanc, grand", np.full((150, 300, 3), 255, np.uint8), bright))
    # zone unie (aucune fenêtre n'a de relief), avec ou sans le motif
    plain = np.full((60, 90, 3), (40, 90, 200), np.uint8)
    patch = _noise((20, 30, 3), 11)
    with_patch = plain.copy()
    with_patch[25:45, 40:70] = patch
    cases.append(("zone unie, motif présent", with_patch, patch))
    cases.append(("zone unie, motif absent", plain, patch))
    cases.append(("zone unie, modèle plus grand que le motif", with_patch, with_patch[20:50, 30:80].copy()))
    # modèle plus grand que la zone : il est réduit avant la comparaison
    large = _noise((120, 160, 3), 12)
    cases.append(("modèle deux fois plus grand que la zone", large[::2, ::2].copy(), large))
    cases.append(("modèle plus haut que la zone", small[:40], small[5:65, 30:70].copy()))
    cases.append(("modèle plus grand, en gris", large[::2, ::2, 0].copy(), large[:, 3:, 0].copy()))
    little = (320, 180)
    cases.append(("jeu, modèle pris sur un écran plus grand", _game(little, _rel_box(little, ZONE)), icon))
    # blocs répétés : la corrélation est la même à plusieurs places, mais pas la couleur moyenne ;
    # c'est la première place (ligne par ligne) qui compte, comme avec OpenCV
    blocks = np.repeat(np.repeat(_noise((21, 44), 61), 4, axis=0), 4, axis=1)[:81, :175]
    cases.append(("blocs répétés, places à égalité", blocks, np.array([[3], [3], [96], [96]], np.uint8)))
    return cases


def _resize_cases():
    """(image, (largeur, hauteur), manière) : réductions, agrandissements, et les deux à la fois."""
    colour, gray = _noise((12, 16, 3), 20), _noise((12, 16), 21)
    return [
        (colour, (9, 7), "area"), (colour, (5, 5), "area"), (colour, (8, 6), "area"),
        (colour, (4, 4), "area"), (colour, (8, 5), "area"), (colour, (1, 1), "area"),
        (colour, (16, 12), "area"), (colour, (23, 20), "linear"), (colour, (31, 12), "linear"),
        (colour, (10, 17), "linear"), (colour, (21, 7), "area"), (colour, (11, 30), "area"),
        (gray, (7, 5), "area"), (gray, (25, 19), "linear"), (gray, (8, 6), "area"),
        (colour[:1, :1], (5, 4), "linear"), (colour[:, :1], (3, 20), "linear"),
    ]


# le premier écran est celui de la calibration ; ensuite : plus grand, deux fois plus grand, plus
# petit, deux fois plus petit, plus large, plus étroit et plus haut, plus haut
SCREENS = [(320, 180), (480, 270), (640, 360), (256, 144), (160, 90), (426, 180), (267, 200), (320, 240)]


def test_match_score_gives_the_scores_opencv_gave(ref):
    cases = _match_cases()
    assert [name for name, _hay, _tpl in cases] == list(ref["match_names"])
    for (name, hay, tpl), expected in zip(cases, ref["match_scores"]):
        assert screen.match_score(hay, tpl) == pytest.approx(float(expected), abs=1e-3), name
    # les cas sont variés : des scores partout entre 0 et 1
    assert ref["match_scores"].min() < 0.1 and ref["match_scores"].max() > 0.99


def test_resize_gives_the_pixels_opencv_gave(ref):
    for i, (image, size, how) in enumerate(_resize_cases()):
        out = screen.resize(image, size, how)
        expected = ref[f"resize_{i}"]
        assert out.shape == expected.shape and out.dtype == np.uint8, (i, size, how)
        assert np.array_equal(out, expected), (i, size, how, int(np.abs(out.astype(int) - expected).max()))
    same = screen.resize(image, (image.shape[1], image.shape[0]))
    assert np.array_equal(same, image) and same is not image
    floats = screen.resize(_noise((12, 16, 3), 20).astype(np.float32), (9, 7))
    assert floats.dtype == np.float32
    assert np.abs(floats - ref["resize_0"]).max() <= 0.51  # mêmes valeurs, sans l'arrondi


def test_template_from_another_screen_size_keeps_its_score(ref):
    """Modèle calibré sur un écran, utilisé sur un autre (plus grand, plus petit, autre forme)."""
    ref_size = SCREENS[0]
    template = _game(ref_size, _rel_box(ref_size, ICON))
    for i, size in enumerate(SCREENS):
        scaled = screen.scale_template(template, ref_size, size)
        assert np.array_equal(scaled, ref[f"scaled_{i}"]), (size, scaled.shape)
        hay = _game(size, _rel_box(size, ZONE))
        score = screen.match_score(hay, scaled)
        assert score == pytest.approx(float(ref["scaled_scores"][i]), abs=1e-3), size
        if size[0] * ref_size[1] == size[1] * ref_size[0]:  # même forme d'écran : bien reconnu
            assert score > 0.85, size


def test_images_saved_by_the_old_version_are_read_the_same(tmp_path, ref):
    """Les modèles enregistrés avant (PNG écrits par OpenCV) : mêmes pixels, même ordre BGR."""
    for kind in ("bgr", "gray", "bgra"):
        (tmp_path / f"{kind}.png").write_bytes(ref[f"png_{kind}"].tobytes())
        image = screen.load_image(tmp_path / f"{kind}.png")
        assert image.dtype == np.uint8 and image.flags.c_contiguous and image.flags.writeable
        assert np.array_equal(image, ref[f"png_{kind}_pixels"]), kind
    # ce que la nouvelle version écrit se relit pareil
    model = ref["png_bgr_pixels"]
    screen.save_image(tmp_path / "sous" / "dossier" / "modèle.png", model)
    assert np.array_equal(screen.load_image(tmp_path / "sous" / "dossier" / "modèle.png"), model)
    assert (model[0, 0] != model[0, 0][::-1]).any()  # l'essai verrait un échange rouge / bleu
    # fichier absent, vide ou abîmé : None, comme avant
    assert screen.load_image(tmp_path / "absent.png") is None
    for name, data in (("vide.png", b""), ("texte.png", b"pas une image"),
                       ("coupe.png", ref["png_bgr"].tobytes()[:60])):
        (tmp_path / name).write_bytes(data)
        assert screen.load_image(tmp_path / name) is None, name


def test_png_bytes_for_gray_colour_and_transparency():
    from PIL import Image

    import base64
    import io

    for shape, mode in (((7, 9), "L"), ((7, 9, 3), "RGB"), ((7, 9, 4), "RGBA")):
        array = _noise(shape, 30)
        data = screen.png_bytes(array)
        assert data[:8] == b"\x89PNG\r\n\x1a\n"
        with Image.open(io.BytesIO(data)) as picture:
            assert picture.mode == mode and picture.size == (9, 7)
            pixels = np.asarray(picture)
        expected = array if array.ndim == 2 else array[:, :, [2, 1, 0, 3][:shape[2]]]  # BGR -> RGB
        assert np.array_equal(pixels, expected), mode
    assert base64.b64decode(screen.to_png_base64(array)) == screen.png_bytes(array)
    for bad in (np.zeros((4, 4, 3), np.float32), np.zeros((4, 4, 2), np.uint8), np.zeros((0, 4, 3), np.uint8)):
        with pytest.raises(ValueError):
            screen.png_bytes(bad)


def test_match_score_refuses_mixed_gray_and_colour():
    assert screen.match_score(np.zeros((0, 5, 3), np.uint8), np.zeros((2, 2, 3), np.uint8)) == 0.0
    assert screen.match_score(None, np.zeros((2, 2, 3), np.uint8)) == 0.0
    with pytest.raises(ValueError):
        screen.match_score(_noise((20, 20, 3), 1), _noise((5, 5), 2))


# ------------------------------------------------------------------ dessins lissés (ui/draw.py)
def _mask(size=80):
    return np.zeros((size, size), np.uint8)


def test_draw_keeps_the_sizes_opencv_gave():
    """Les largeurs et rayons attendus ont été mesurés sur les dessins lissés d'OpenCV (LINE_AA)."""
    def width(thickness):
        img = _mask()
        draw.line(img, (40, 10), (40, 70), 255, thickness)
        return img[40].sum() / 255

    assert width(1) == pytest.approx(1.345, abs=0.06)
    assert width(2) == pytest.approx(3.435, abs=0.2)
    assert width(4) == pytest.approx(5.435, abs=0.2) and width(3) == width(4)  # impaire = paire au-dessus
    assert width(8) == pytest.approx(9.435, abs=0.2) and width(7) == width(8)
    img = _mask()
    draw.line(img, (40, 20), (40, 60), 255, 8)  # bouts ronds : le trait dépasse de chaque côté
    assert img[:, 40].sum() / 255 == pytest.approx(49.42, abs=0.4)
    for radius, drawn in ((5, 5.541), (10, 10.591), (20, 20.609), (30, 30.627)):
        img = _mask()
        draw.disc(img, (40, 40), radius, 255)
        assert math.sqrt(img.sum() / 255 / math.pi) == pytest.approx(drawn, abs=0.1), radius
    img = _mask()
    draw.ring(img, (40, 40), 26, 255, 8)
    assert img.sum() / 255 / (2 * math.pi * 26) == pytest.approx(9.735, abs=0.3)  # épaisseur moyenne
    assert img[40, 40] == 0 and img[40, 66] == 255 and img[14, 40] == 255
    img = _mask()
    draw.polygon(img, [(20, 20), (60, 20), (60, 60), (20, 60)], 255)
    assert img.sum() / 255 == pytest.approx(1712, abs=12)
    img = _mask()
    draw.box(img, (25, 30), (50, 40), 255)
    assert img[35, 24:52].tolist()[1:-1] == [255] * 26 and 30 < img[35, 24] < 80 and 30 < img[35, 51] < 80
    assert (img[30:41, 25:51] == 255).all() and img[28, 35] == 0 and img[42, 35] == 0


def test_draw_shapes_colours_and_edges_of_the_image():
    img = np.full((40, 60, 3), (10, 20, 30), np.uint8)
    draw.disc(img, (30, 20), 8, (200, 100, 50))
    assert tuple(img[20, 30]) == (200, 100, 50) and tuple(img[2, 2]) == (10, 20, 30)
    edge = img[20, 30 + 8]  # bord du rond : un mélange des deux couleurs, canal par canal
    assert 10 < edge[0] <= 200 and 20 < edge[1] <= 100 and 30 < edge[2] <= 50
    before = img.copy()
    draw.disc(img, (-40, -40), 10, (0, 0, 0))  # entièrement dehors : rien ne change, pas d'erreur
    draw.line(img, (200, 5), (300, 9), (0, 0, 0), 6)
    draw.polygon(img, [(-30, -30), (-10, -30), (-20, -10)], (0, 0, 0))
    draw.arc(img, (500, 500), 20, 0, 90, (0, 0, 0), 4)
    draw.box(img, (70, 50), (90, 80), (0, 0, 0))
    assert np.array_equal(img, before)
    draw.line(img, (-20, 10), (80, 10), (255, 255, 255), 4)  # à cheval sur les bords
    assert (img[10] == 255).all()
    draw.disc(img, (0, 39), 6, (1, 2, 3))
    assert tuple(img[39, 0]) == (1, 2, 3)
    # un trait fermé (triangle) et une ligne brisée : chaque sommet est couvert
    img = _mask()
    draw.polyline(img, [(20.5, 20.25), (60, 20), (40, 60)], 255, 4, closed=True)
    assert img[20, 40] == 255 and img[40, 30] == 255 and img[40, 50] == 255 and img[30, 40] == 0
    opened = _mask()
    draw.polyline(opened, [(20, 20), (60, 20), (40, 60)], 255, 4)
    assert opened[20, 40] == 255 and opened[40, 50] == 255 and opened[40, 30] == 0


def test_draw_arc_angles_and_polygon_rows():
    img = _mask()
    draw.arc(img, (40, 40), 25, 0, 90, 255, 6)  # de la droite vers le bas (l'axe y descend)
    assert img[40, 65] == 255 and img[65, 40] == 255  # les deux bouts
    assert img[58, 58] == 255  # le milieu de l'arc, en bas à droite
    assert img[15, 40] == 0 and img[40, 15] == 0 and img[22, 22] == 0  # rien ailleurs
    wide = _mask()
    draw.arc(wide, (40, 40), 25, -80, 130, 255, 6)  # plus d'un demi-tour
    assert wide[40, 65] == 255 and wide[65, 40] == 255 and wide[40, 15] == 0
    thin = _mask()
    draw.arc(thin, (40, 40), 25, 0, 360, 255, 1)
    assert thin[40, 65] == 255 and thin[40, 62] == 0 and thin[40, 68] == 0
    # polygone : la hauteur des coins est arrondie au pixel (comme le faisait OpenCV)
    a, b = _mask(), _mask()
    draw.polygon(a, [(20, 20.5), (60, 20.5), (40, 55.4)], 255)
    draw.polygon(b, [(20, 21), (60, 21), (40, 55)], 255)
    assert np.array_equal(a, b)
    star = _mask()
    points = [(40 + r * math.cos(math.radians(-90 + 36 * i)), 40 + r * math.sin(math.radians(-90 + 36 * i)))
              for i, r in ((i, 30 if i % 2 == 0 else 11.5) for i in range(10))]
    draw.polygon(star, points, 255)
    assert star[40, 40] == 255 and star[12, 40] == 255 and star[25, 25] == 0 and star[64, 40] == 0


def test_draw_shrink_is_the_mean_of_each_block():
    img = np.zeros((4, 8, 3), np.uint8)
    img[:2, :2] = (0, 255, 10)
    img[0, 2] = (2, 2, 2)  # bloc dont la moyenne tombe sur 0,5 : arrondie au nombre pair (0)
    img[0, 4] = (6, 6, 6)  # moyenne 1,5 : arrondie à 2
    out = draw.shrink(img, 2)
    assert out.shape == (2, 4, 3) and out.dtype == np.uint8
    assert tuple(out[0, 0]) == (0, 255, 10) and tuple(out[0, 1]) == (0, 0, 0) and tuple(out[0, 2]) == (2, 2, 2)
    noise = _noise((12, 20), 50)
    assert np.array_equal(draw.shrink(noise, 4), screen.resize(noise, (5, 3), "area"))


def test_flags_and_status_dots_look_like_before(ref):
    """Drapeaux et pastilles étaient dessinés avec OpenCV : mêmes images, à un souffle près sur
    le bord des formes (les références de tests/data viennent de l'ancien dessin)."""
    pytest.importorskip("tkinter")
    from wt_soundboard.ui import flags

    def gap(new, name):
        old = ref[name]
        assert new.shape == old.shape and new.dtype == old.dtype, name
        return np.abs(new.astype(int) - old.astype(int))

    for nation in ("usa", "uk", "ussr", "israel", "auto", "france"):
        diff = gap(flags.flag_array(nation, 42, 28), f"flag_{nation}")
        assert diff.mean() < 0.8 and diff.max() <= 40, (nation, diff.mean(), diff.max())
    assert gap(flags.flag_array("france", 42, 28), "flag_france")[3:-3, 3:-3].max() == 0  # hors du bord
    for kind in ("ok", "warn", "off"):
        diff = gap(flags._status(kind, 18), f"status_{kind}")  # noqa: SLF001
        assert diff.mean() < 0.8 and diff.max() <= 40, (kind, diff.mean(), diff.max())


# ------------------------------------------------------------------ anti-rebond
def test_trigger_state_rising_edge_only():
    st = TriggerState(confirm=2)
    seq = [False, True, True, True, True, False, False, True, True]
    fired = [st.update(c) for c in seq]
    assert fired == [False, False, True, False, False, False, False, False, True]


def test_single_frame_glitch_is_ignored():
    st = TriggerState(confirm=2)
    assert not any(st.update(c) for c in [False, True, False, True, False])


# ------------------------------------------------------------------ audio
def test_resample_and_channels():
    mono = np.ones((44100, 1), np.float32)
    out = resample(mono, 44100, 48000)
    assert abs(len(out) - 48000) <= 1
    assert fit_channels(out, 2).shape == (len(out), 2)
    assert fit_channels(np.ones((5, 6), np.float32), 2).shape == (5, 2)


def _write_wav(path, seconds=0.1, rate=22050, value=0.5):
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(path), np.full(int(rate * seconds), value, np.float32), rate)


def test_library_pick_and_fallback(tmp_path):
    _write_wav(tmp_path / "germany" / "reload" / "a.wav")
    _write_wav(tmp_path / "germany" / "reload" / "b.wav")
    _write_wav(tmp_path / "common" / "reload" / "c.wav")
    lib = SoundLibrary(tmp_path)
    picks = [lib.pick("germany", "reload").name for _ in range(10)]
    assert set(picks) == {"a.wav", "b.wav"}
    assert all(a != b for a, b in zip(picks, picks[1:]))  # jamais deux fois de suite
    assert lib.pick("ussr", "reload").name == "c.wav"  # secours « common »
    assert lib.pick("ussr", "kill") is None
    data = lib.load(tmp_path / "germany" / "reload" / "a.wav", 48000, 2)
    assert data.shape == (4800, 2)
    assert lib.counts()["germany"]["reload"] == 2


def test_mixer_mixes_voices_and_mic():
    mic = MicSource.__new__(MicSource)
    import collections
    import threading
    mic.target_rate = mic.rate = 48000
    mic.max_frames = 48000
    mic._chunks = collections.deque()
    mic._count = 0
    mic._lock = threading.Lock()
    mic._phase = 0.0
    mic.push(np.full(256, 0.1, np.float32))

    mixer = OutputMixer(None, volume=1.0, mic=mic, mic_volume=1.0, samplerate=48000,
                        channels=2, open_stream=False)
    mixer.play(np.full((100, 2), 0.25, np.float32))
    out = mixer.mix(128)
    assert np.allclose(out[:100], 0.35)
    assert np.allclose(out[100:], 0.1)
    assert not mixer.busy


def test_mic_resampling_keeps_rate():
    mic = MicSource.__new__(MicSource)
    import collections
    import threading
    mic.target_rate, mic.rate = 48000, 44100
    mic.max_frames = 10 ** 9
    mic._chunks = collections.deque()
    mic._count = 0
    mic._lock = threading.Lock()
    mic._phase = 0.0
    for _ in range(100):
        mic.push(np.zeros(441, np.float32))
    assert mic._count == 48000


# ------------------------------------------------------------------ moteur
class FakeAudio:
    def __init__(self):
        self.played = []
        self.busy = False

    def play_file(self, path):
        self.played.append(path)
        return 0.5


class FakeGrabber:
    def __init__(self, frames):
        self.frames = frames
        self.i = 0
        self.size = (600, 400)

    def grab(self, box=None):
        img = self.frames[min(self.i, len(self.frames) - 1)]
        if box is None:
            return img
        x, y, w, h = box
        return img[y:y + h, x:x + w]


def _engine(tmp_path):
    cfg = Config(tmp_path / "config.json")
    cfg.base = tmp_path
    cfg["sounds_dir"] = str(tmp_path / "sounds")
    cfg["cooldown"] = 0
    cfg["nation_mode"] = "screen"
    cfg["reload_mode"] = "screen"
    eng = Engine(cfg)
    eng.audio = FakeAudio()
    eng.api_status = {"reachable": False, "in_vehicle": False, "type": None, "nation": None}
    return cfg, eng


def test_engine_screen_detection_end_to_end(tmp_path):
    cfg, eng = _engine(tmp_path)
    _write_wav(tmp_path / "sounds" / "germany" / "reload" / "nachladen.wav")
    _write_wav(tmp_path / "sounds" / "usa" / "reload" / "reloading.wav")

    on = _scene(True)
    off = _scene(False)
    # icône de rechargement
    spec = new_template("appear", screen.abs_to_rel((300, 350, 30, 30), (600, 400)), [600, 400])
    screen.save_image(tmp_path / spec["file"], on[350:380, 300:330])
    # drapeau allemand (bandes)
    flag_scene = off.copy()
    flag_scene[20:40, 20:60] = (0, 0, 0)
    flag_scene[40:60, 20:60] = (0, 0, 220)
    flag_scene[60:80, 20:60] = (0, 200, 255)
    nat = new_template("nation", screen.abs_to_rel((20, 20, 40, 60), (600, 400)), [600, 400],
                       nation="germany")
    screen.save_image(tmp_path / nat["file"], flag_scene[20:80, 20:60])
    cfg["templates"] = [spec, nat]

    def with_flag(img):
        img = img.copy()
        img[20:80, 20:60] = flag_scene[20:80, 20:60]
        return img

    frames = [with_flag(off)] * 8 + [with_flag(on)] * 4 + [with_flag(off)] * 4 + [with_flag(on)] * 4
    grabber = FakeGrabber(frames)
    eng._load_templates()
    for frame in range(len(frames)):
        grabber.i = frame
        eng._scan(grabber, frame, "screen")

    assert eng.nation == "germany"
    assert [p.name for p in eng.audio.played] == ["nachladen.wav", "nachladen.wav"]


def test_engine_gate_blocks_outside_battle(tmp_path):
    cfg, eng = _engine(tmp_path)
    cfg["nation_mode"] = "manual"
    eng.nation = "usa"
    _write_wav(tmp_path / "sounds" / "usa" / "reload" / "r.wav")
    on, off = _scene(True), _scene(False)
    spec = new_template("appear", screen.abs_to_rel((300, 350, 30, 30), (600, 400)), [600, 400])
    screen.save_image(tmp_path / spec["file"], on[350:380, 300:330])
    gate_img = np.zeros((20, 20, 3), np.uint8)
    gate_img[5:15, 5:15] = 255
    gate = new_template("gate", screen.abs_to_rel((500, 20, 20, 20), (600, 400)), [600, 400])
    screen.save_image(tmp_path / gate["file"], gate_img)
    cfg["templates"] = [spec, gate]
    eng._load_templates()

    frames = [off] * 3 + [on] * 3  # pas de minimap : pas en bataille
    grabber = FakeGrabber(frames)
    for i in range(len(frames)):
        grabber.i = i
        eng._scan(grabber, i, "manual")
    assert eng.audio.played == []
    assert not eng.in_battle

    def battle(img):
        img = img.copy()
        img[20:40, 500:520] = gate_img
        return img

    frames = [battle(off)] * 3 + [battle(on)] * 3
    grabber = FakeGrabber(frames)
    for i in range(len(frames)):
        grabber.i = i
        eng._scan(grabber, i, "manual")
    assert len(eng.audio.played) == 1


def test_cooldown_and_fire_key(tmp_path):
    cfg, eng = _engine(tmp_path)
    eng.nation = "uk"
    _write_wav(tmp_path / "sounds" / "uk" / "reload" / "r.wav")
    cfg["cooldown"] = 10
    cfg["reload_mode"] = "fire_key"
    cfg["fire_delay"] = 0
    assert eng.trigger("reload")
    assert not eng.trigger("reload")  # cooldown
    eng.on_fire()
    assert eng._pending_fire is not None and eng._pending_fire <= time.monotonic()


def test_config_roundtrip(tmp_path):
    cfg = Config(tmp_path / "c.json")
    cfg["cooldown"] = 3.5
    cfg["hotkeys"]["play"] = "f6"
    cfg.save()
    again = Config(tmp_path / "c.json")
    assert again["cooldown"] == 3.5
    assert again["hotkeys"]["play"] == "f6"
    assert again["hotkeys"]["toggle"] == "f9"


def test_dimmed_icon_is_distinguished():
    """Même forme mais grisée (rechargement) : le score doit chuter."""
    rng = np.random.default_rng(3)
    icon = np.full((30, 30, 3), 30, np.uint8)
    icon[5:25, 12:18] = 240  # obus blanc
    dim = (icon.astype(int) * 0.45).astype(np.uint8)
    hay_bright = np.full((50, 50, 3), 30, np.uint8)
    hay_bright[10:40, 10:40] = icon
    hay_dim = np.full((50, 50, 3), 30, np.uint8)
    hay_dim[10:40, 10:40] = dim
    hay_dim = np.clip(hay_dim + rng.integers(0, 5, hay_dim.shape), 0, 255).astype(np.uint8)
    assert screen.match_score(hay_bright, icon) > 0.9
    assert screen.match_score(hay_dim, icon) < 0.8


def test_virtual_cable_names():
    from wt_soundboard.audio import is_virtual_cable
    assert is_virtual_cable("CABLE Output (VB-Audio Virtual Cable)")
    assert is_virtual_cable("VoiceMeeter Output (VB-Audio VoiceMeeter VAIO)")
    assert not is_virtual_cable("Microphone (Realtek(R) Audio)")


def test_auto_device_choice(monkeypatch):
    from wt_soundboard import audio

    devs = [
        {"index": 0, "name": "Mappeur de sons Microsoft - Input", "api": "MME", "in": 2, "out": 0},
        {"index": 1, "name": "CABLE Output (VB-Audio Virtual C", "api": "MME", "in": 2, "out": 0},
        {"index": 2, "name": "Microphone (Realtek(R) Audio)", "api": "MME", "in": 2, "out": 0},
        {"index": 3, "name": "CABLE Input (VB-Audio Virtual C", "api": "MME", "in": 0, "out": 2},
        {"index": 4, "name": "Haut-parleurs (Realtek(R) Audio)", "api": "MME", "in": 0, "out": 2},
        {"index": 5, "name": "CABLE Input (VB-Audio Virtual Cable)", "api": "Windows WASAPI",
         "in": 0, "out": 2},
        {"index": 6, "name": "Microphone (Realtek(R) Audio)", "api": "Windows WASAPI", "in": 2, "out": 0},
        {"index": 7, "name": "CABLE Output (VB-Audio Virtual Cable)", "api": "Windows WASAPI",
         "in": 2, "out": 0},
    ]
    assert audio.auto_cable(devs) == 3

    class FakeSD:
        class default:
            device = [0, 4]

        def __init__(self, wasapi_default):
            self.wasapi_default = wasapi_default

        def query_hostapis(self):
            return [{"name": "MME", "default_input_device": 0},
                    {"name": "Windows WASAPI", "default_input_device": self.wasapi_default}]

    # micro par défaut de Windows = le vrai micro
    monkeypatch.setattr(audio, "sd", FakeSD(6))
    assert audio.auto_mic(devs) == 2
    # micro par défaut de Windows = le câble (cas GeForce Now) : on ne le prend pas
    monkeypatch.setattr(audio, "sd", FakeSD(7))
    assert audio.auto_mic(devs) == 2


def test_github_sync(tmp_path):
    import json as _json

    from wt_soundboard import sync

    remote = {"usa/reload/a.wav": b"AAAA", "germany/reload/b.ogg": b"BBBB"}
    calls = []

    def fake_fetch(url):
        calls.append(url)
        if url.endswith("/repos/me/sb"):
            return _json.dumps({"default_branch": "main"}).encode()
        if "/git/trees/" in url:
            tree = [{"path": "sounds/" + k, "type": "blob", "sha": sync.git_blob_sha(v)}
                    for k, v in remote.items()]
            tree += [{"path": "sounds/usa/reload/.gitkeep", "type": "blob", "sha": "x"},
                     {"path": "README.md", "type": "blob", "sha": "y"}]
            return _json.dumps({"tree": tree}).encode()
        rel = url.split("/main/sounds/", 1)[1]
        return remote[rel]

    dest = tmp_path / "sounds"
    stats = sync.sync_sounds("me/sb", dest, fetch=fake_fetch)
    assert stats["downloaded"] == 2
    assert (dest / "usa/reload/a.wav").read_bytes() == b"AAAA"

    # 2e fois : rien à télécharger
    calls.clear()
    stats = sync.sync_sounds("me/sb", dest, fetch=fake_fetch)
    assert stats == {"downloaded": 0, "unchanged": 2, "removed": 0, "total": 2, "kept": 0,
                     "trashed": 0, "failed": 0}
    assert not any("raw.githubusercontent" in c for c in calls)

    # un son modifié et un supprimé sur GitHub ; un son perso local est conservé
    remote["usa/reload/a.wav"] = b"NEW"
    del remote["germany/reload/b.ogg"]
    (dest / "usa/reload/perso.wav").write_bytes(b"mine")
    stats = sync.sync_sounds("me/sb", dest, fetch=fake_fetch)
    assert stats["downloaded"] == 1 and stats["removed"] == 1
    assert (dest / "usa/reload/a.wav").read_bytes() == b"NEW"
    assert not (dest / "germany/reload/b.ogg").exists()
    assert (dest / "usa/reload/perso.wav").exists()


# ====================================================================== v2
# Tout ce qui suit : nouveautés du chantier v2 (événement « canon prêt », pads,
# AudioEngine.play_array / preview / levels, compteurs, config migrée).
import json
import threading
import types

from wt_soundboard import audio as audio_mod
from wt_soundboard import config as config_mod
from wt_soundboard import engine as engine_mod
from wt_soundboard import inputs as inputs_mod
from wt_soundboard.audio import AudioEngine
from wt_soundboard.config import DEFAULTS, new_pad, validate_pads
from wt_soundboard.engine import LastPlayed
from wt_soundboard.inputs import InputManager
from wt_soundboard.nations import EVENTS, NATIONS, event_label, folder_label


# ------------------------------------------------------------------ nations / dossiers
def test_events_and_labels():
    assert EVENTS == {"reload": "Rechargement (quand tu tires)",
                      "ready": "Canon prêt (quelques secondes après)"}
    assert event_label("ready").startswith("Canon prêt") and event_label("kill") == "kill"
    assert folder_label("common") and folder_label("pads") == "Boutons"
    assert folder_label("france") == "France"


def test_sound_folders_for_every_event_plus_pads_and_captures(tmp_path):
    cfg = Config(tmp_path / "config.json")
    assert cfg.base == tmp_path  # un config.json donné : tout reste dans son dossier
    cfg.ensure_sound_folders()
    for nation in list(NATIONS) + ["common"]:
        for event in EVENTS:
            assert (tmp_path / "sounds" / nation / event).is_dir()
    assert cfg.pads_path == tmp_path / "sounds" / "pads" and cfg.pads_path.is_dir()
    assert cfg.captures_path == tmp_path / "captures" and cfg.captures_path.is_dir()
    cfg.ensure_sound_folders()  # deux fois : pas d'erreur


# ------------------------------------------------------------------ config
NEW_KEYS = {"ready_enabled": False, "ready_delay": 6.0, "pads": [], "theme": "dark",
            "capture_seconds": 6.0, "capture_device": "", "first_run_done": False,
            "ui_scale": 1.0, "check_updates": True, "default_pack_done": False}


def test_new_config_keys_have_defaults(tmp_path):
    cfg = Config(tmp_path / "config.json")
    for key, value in NEW_KEYS.items():
        assert cfg[key] == value, key
    assert cfg["hotkeys"]["save_capture"] == "f6" and cfg["hotkeys"]["stop"] == ""
    assert cfg.load_error is None and cfg.migrated_from is None
    cfg["pads"].append("x")
    assert DEFAULTS["pads"] == []  # les valeurs par défaut ne sont pas partagées


def test_old_config_is_migrated(tmp_path):
    """Un config.json de la version 1 (sans les nouvelles clés) est relu sans erreur."""
    old = {"enabled": False, "sounds_dir": "sounds", "cooldown": 3.5, "fire_key": "space",
           "manual_nation": "germany", "nation_mode": "manual", "monitor_volume": 0.3,
           "templates": [new_template("appear", [0.1, 0.2, 0.3, 0.4], [1920, 1080])],
           "hotkeys": {"capture": "f7", "play": "f8", "toggle": "f9", "next_nation": "f10"}}
    path = tmp_path / "config.json"
    path.write_text(json.dumps(old), encoding="utf-8")
    cfg = Config(path)
    assert cfg.load_error is None and cfg.migrated_from == 1
    assert (cfg["enabled"], cfg["cooldown"], cfg["fire_key"], cfg["manual_nation"]) == (
        False, 3.5, "space", "germany")
    assert len(cfg["templates"]) == 1
    for key, value in NEW_KEYS.items():
        assert cfg[key] == value, key
    assert cfg["hotkeys"] == {"capture": "f7", "play": "f8", "toggle": "f9", "next_nation": "f10",
                              "save_capture": "f6", "stop": ""}
    cfg.save()
    again = Config(path)
    assert again.migrated_from is None and again.data == cfg.data
    assert json.loads(path.read_text(encoding="utf-8"))["config_version"] == config_mod.CONFIG_VERSION


@pytest.mark.parametrize("old", [
    {"hotkeys": {"play": "f6"}},  # la touche F6 était déjà prise par un raccourci
    {"fire_key": "F6"},  # … ou par la touche de tir
    {"ptt_key": "f6"},  # … ou par le push-to-talk
])
def test_new_hotkey_does_not_steal_a_key_already_used(tmp_path, old):
    path = tmp_path / "config.json"
    path.write_text(json.dumps(old), encoding="utf-8")
    cfg = Config(path)
    assert cfg["hotkeys"]["save_capture"] == ""
    assert cfg["hotkeys"]["toggle"] == "f9"
    # une fois choisie par le joueur, la touche est respectée même en double
    path.write_text(json.dumps({"config_version": 2, "hotkeys": {"play": "f6", "save_capture": "f6"}}),
                    encoding="utf-8")
    assert Config(path)["hotkeys"]["save_capture"] == "f6"


@pytest.mark.parametrize("content", [
    b"{ceci n'est pas du json", b"", b"[1, 2, 3]", b'"texte"', b"null", b"\xff\xfe\x00\x00binaire",
    b'{"cooldown": 3.5, "hotkeys": {',  # fichier coupé pendant l'écriture
])
def test_damaged_config_falls_back_to_defaults(tmp_path, content):
    path = tmp_path / "config.json"
    path.write_bytes(content)
    cfg = Config(path)
    expected = dict(DEFAULTS)
    assert cfg.data == expected
    assert cfg.load_error and "abîmés" in cfg.load_error
    assert (tmp_path / "config.abime.json").read_bytes() == content  # l'ancien fichier est gardé
    cfg.save()  # et l'appli peut réécrire un fichier propre
    assert Config(path).load_error is None


def test_config_with_wrong_types_is_repaired(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({
        "cooldown": "beaucoup", "chance": 7, "sound_volume": -3, "fire_delay": None,
        "enabled": "oui", "scan_fps": 0, "confirm_frames": 2.6, "ready_delay": float("inf"),
        "reload_mode": "telepathie", "nation_mode": 3, "theme": "rose", "manual_nation": "mars",
        "sounds_dir": "  ", "ui_scale": 50, "capture_seconds": 0.01, "monitor_enabled": 1,
        "hotkeys": ["f1"], "pads": {"id": "x"}, "futur_reglage": {"a": 1},
        "templates": [{"id": "ok"}, "n'importe quoi", None,
                      new_template("gate", [0, 0, 0.1, 0.1], [800, 600])],
    }), encoding="utf-8")
    cfg = Config(path)
    assert cfg.load_error is None
    assert (cfg["cooldown"], cfg["chance"], cfg["sound_volume"], cfg["fire_delay"]) == (5.0, 1.0, 0.0, 0.25)
    assert cfg["enabled"] is True and cfg["monitor_enabled"] is True
    assert (cfg["scan_fps"], cfg["confirm_frames"], cfg["ready_delay"]) == (1, 3, 6.0)
    assert isinstance(cfg["confirm_frames"], int)
    assert (cfg["reload_mode"], cfg["nation_mode"], cfg["theme"]) == ("fire_key", "auto", "dark")
    assert cfg["manual_nation"] == "usa" and cfg["sounds_dir"] == "sounds"
    assert (cfg["ui_scale"], cfg["capture_seconds"]) == (3.0, 1.0)
    assert cfg["hotkeys"] == DEFAULTS["hotkeys"] and cfg["pads"] == []
    assert cfg["futur_reglage"] == {"a": 1}  # réglage d'une version plus récente : conservé
    assert [t["kind"] for t in cfg["templates"]] == ["gate"]  # les modèles cassés sont retirés


def test_config_read_with_bom_and_partial_hotkeys(tmp_path):
    path = tmp_path / "config.json"  # le Bloc-notes de Windows ajoute un BOM
    path.write_bytes(b"\xef\xbb\xbf" + json.dumps(
        {"cooldown": 2, "hotkeys": {"play": " F4 ", "toggle": 12, "perso": "f12"}}).encode())
    cfg = Config(path)
    assert cfg.load_error is None and cfg["cooldown"] == 2.0
    assert cfg["hotkeys"]["play"] == "f4" and cfg["hotkeys"]["toggle"] == "f9"
    assert cfg["hotkeys"]["perso"] == "f12" and cfg["hotkeys"]["save_capture"] == "f6"


def test_pads_are_validated_on_load(tmp_path):
    raw = [
        {"id": "a1", "label": "Klaxon", "file": "pads/klaxon.wav", "key": " F1 ", "volume": 0.5},
        "pas un pad", None, 42, ["liste"],
        {"id": "b2", "label": "Sans fichier"},  # gardé : le joueur choisira le son plus tard
        {"label": "Sans id", "file": "x.wav", "volume": 99},
        {"id": "a1", "label": "Doublon", "file": "y.wav", "volume": "fort"},
        {"id": "c3", "label": 12, "file": "z.wav"},  # libellé invalide : ignoré
        {"id": "d4", "label": "Fichier invalide", "file": ["z.wav"]},
        {"id": "e5", "label": "Octet nul", "file": "a\x00b.wav"},
        {"id": "f6", "label": "Touche bizarre", "file": "t.wav", "key": 7, "volume": float("nan")},
    ]
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"pads": raw}), encoding="utf-8")
    pads = Config(path)["pads"]
    assert [p["label"] for p in pads] == ["Klaxon", "Sans fichier", "Sans id", "Doublon", "Touche bizarre"]
    assert pads[0] == {"id": "a1", "label": "Klaxon", "file": "pads/klaxon.wav", "key": "f1", "volume": 0.5}
    assert pads[1]["file"] == "" and pads[1]["key"] == "" and pads[1]["volume"] == 1.0
    assert pads[2]["id"] and pads[2]["volume"] == 2.0
    assert pads[3]["id"] not in ("", "a1") and pads[3]["volume"] == 1.0
    assert pads[4]["key"] == "" and pads[4]["volume"] == 1.0
    assert len({p["id"] for p in pads}) == len(pads)
    assert all(set(p) == {"id", "label", "file", "key", "volume"} for p in pads)
    assert validate_pads("nimp") == [] and validate_pads(None) == []


def test_pad_helpers_and_atomic_save(tmp_path):
    cfg = Config(tmp_path / "config.json")
    cfg.ensure_sound_folders()
    pad = cfg.add_pad("Rire", "pads/rire.wav", "F2", 3)
    assert pad["key"] == "f2" and pad["volume"] == 2.0 and cfg.pad(pad["id"]) is pad
    assert new_pad()["id"] != new_pad()["id"]
    other = cfg.add_pad("Ailleurs", str(tmp_path / "ailleurs.wav"))
    assert cfg.pad_file(cfg.pads_path / "x.wav") == "pads/x.wav"
    assert cfg.pad_file(tmp_path / "dehors.wav") == str(tmp_path / "dehors.wav")
    # un fichier renommé dans la bibliothèque : le bouton suit
    assert cfg.retarget_pads(cfg.pads_path / "rire.wav", cfg.pads_path / "Rire gras.wav") == 1
    assert pad["file"] == "pads/Rire gras.wav" and other["file"] == str(tmp_path / "ailleurs.wav")
    cfg.save()
    assert not (tmp_path / "config.tmp").exists()  # écriture puis renommage
    again = Config(tmp_path / "config.json")
    assert again["pads"] == cfg["pads"]
    assert again.remove_pad(pad["id"]) and not again.remove_pad("inconnu")
    assert [p["label"] for p in again["pads"]] == ["Ailleurs"] and again.pad(pad["id"]) is None


def test_failed_save_keeps_the_previous_file(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    cfg = Config(path)
    cfg["cooldown"] = 2.0
    cfg.save()
    good = path.read_bytes()
    cfg["cooldown"] = object()  # impossible à écrire en JSON
    with pytest.raises(TypeError):
        cfg.save()
    assert path.read_bytes() == good and Config(path)["cooldown"] == 2.0


# ------------------------------------------------------------------ raccourcis
def test_input_manager_dynamic_hotkeys():
    im = InputManager()
    calls = []
    im.configure({"F8": lambda: calls.append("play"), "": lambda: calls.append("vide"),
                  "f9": None}, "mouse_left", lambda: calls.append("tir"))
    assert im.set_dynamic({"F1": lambda: calls.append("pad1"), " f2 ": lambda: calls.append("pad2"),
                           "": lambda: calls.append("sans touche")}) == []
    for name in ("f1", "f2", "f8", "mouse_left", "f3", "f9", ""):
        im._dispatch(name)
    assert calls == ["pad1", "pad2", "play", "tir"]
    # reconfigurer les raccourcis fixes garde les pads ; un fixe gagne sur un pad
    calls.clear()
    im.configure({"f1": lambda: calls.append("fixe")}, "", None)
    assert im.conflicts() == ["f1"]
    im._dispatch("f1")
    im._dispatch("f2")
    im._dispatch("mouse_left")
    assert calls == ["fixe", "pad2"]
    assert im.set_dynamic({"f1": lambda: calls.append("pad1"), "f5": lambda: calls.append("pad5")}) == ["f1"]
    im.clear_dynamic()
    calls.clear()
    im._dispatch("f2")
    im._dispatch("f5")
    assert calls == [] and im.conflicts() == []


def test_input_manager_survives_a_failing_callback_and_key_capture():
    im = InputManager()
    calls = []

    def boom():
        raise RuntimeError("raté")

    im.configure({"f8": boom}, "f8", boom)
    im.set_dynamic({"f1": boom, "f2": lambda: calls.append("pad2")})
    im._dispatch("f8")  # ni l'un ni l'autre ne font tomber l'écoute
    im._dispatch("f1")
    im._dispatch("f2")
    assert calls == ["pad2"]
    # « appuie sur une touche » : la touche va au réglage, pas au raccourci
    im.capture_next = lambda name: calls.append("capturé " + name)
    im._dispatch("f2")
    im._dispatch("f2")
    assert calls == ["pad2", "capturé f2", "pad2"]


def test_key_held_down_fires_once(monkeypatch):
    im = InputManager()
    calls = []
    im.set_dynamic({"f1": lambda: calls.append(1)})
    monkeypatch.setattr(inputs_mod, "key_name", lambda key: key)
    clock = [100.0]
    monkeypatch.setattr(inputs_mod.time, "monotonic", lambda: clock[0])
    for _ in range(20):  # répétition automatique du clavier
        im._on_key("f1")
        clock[0] += 0.03
    assert calls == [1]
    im._on_release("f1")
    im._on_key("f1")
    assert calls == [1, 1]
    clock[0] += 5  # relâchement manqué : la touche remarche quand même après un moment
    im._on_key("f1")
    assert calls == [1, 1, 1]


# ------------------------------------------------------------------ audio : faux périphériques
class FakeStream:
    def __init__(self, sd, kind, device=None, samplerate=None, channels=None, dtype=None,
                 callback=None, latency=None):
        self.kind, self.device, self.samplerate, self.channels = kind, device, samplerate, channels
        self.callback = callback
        self.active = self.closed = False
        sd.streams.append(self)

    def start(self):
        self.active = True

    def stop(self):
        self.active = False

    def close(self):
        self.closed = True


class FakeSD:
    """Faux sounddevice : une liste de périphériques, aucun son réel."""

    def __init__(self, devices, default_out=-1, default_in=-1, fail_output=()):
        self.devices = [{"name": name, "hostapi": 0, "max_input_channels": ins,
                         "max_output_channels": outs, "default_samplerate": 48000.0}
                        for name, ins, outs in devices]
        self.default = types.SimpleNamespace(device=[default_in, default_out])
        self.streams: list[FakeStream] = []
        self.fail_output = set(fail_output)

    def query_devices(self, device=None, kind=None):
        return self.devices if device is None else self.devices[device]

    def query_hostapis(self, index=None):
        apis = [{"name": "MME", "default_input_device": self.default.device[0]}]
        return apis if index is None else apis[index]

    def OutputStream(self, **kw):  # noqa: N802
        if kw.get("device") in self.fail_output:
            raise RuntimeError("Error opening OutputStream: Invalid device [PaErrorCode -9996]")
        return FakeStream(self, "output", **kw)

    def InputStream(self, **kw):  # noqa: N802
        return FakeStream(self, "input", **kw)


CABLE_IN = ("CABLE Input (VB-Audio Virtual Cable)", 0, 2)
CABLE_OUT = ("CABLE Output (VB-Audio Virtual Cable)", 2, 0)
HEADSET = ("Casque (Realtek(R) Audio)", 0, 2)
MIC = ("Microphone (Realtek(R) Audio)", 1, 0)


def _audio(tmp_path, monkeypatch, sd, **settings):
    monkeypatch.setattr(audio_mod, "sd", sd)
    cfg = Config(tmp_path / "config.json")
    cfg.data.update(settings)
    engine = AudioEngine(cfg, SoundLibrary(cfg.sounds_path))
    engine.start()
    return cfg, engine


def _out_devices(sd):
    return [s.device for s in sd.streams if s.kind == "output"]


def _tone(seconds=0.5, rate=44100, value=0.5):
    return np.full(int(rate * seconds), value, np.float32)


def _bare_audio(tmp_path, cable=True, monitor=True):
    """AudioEngine avec des mixeurs sans flux (on appelle mix() à la main)."""
    cfg = Config(tmp_path / "config.json")
    engine = AudioEngine(cfg, SoundLibrary(cfg.sounds_path))
    if cable:
        engine.cable = OutputMixer(None, 1.0, samplerate=48000, channels=2, open_stream=False)
    if monitor:
        engine.monitor = OutputMixer(None, 0.5, samplerate=22050, channels=1, open_stream=False)
    return cfg, engine


def test_play_array_goes_to_mic_and_monitor(tmp_path):
    cfg, engine = _bare_audio(tmp_path)
    assert engine.play_array(_tone(0.5), 44100) == pytest.approx(0.5, abs=0.001)
    assert engine.cable.busy and engine.monitor.busy and engine.busy
    out = engine.cable.mix(48000)  # rééchantillonné 44,1 -> 48 kHz, mono -> stéréo
    assert out.shape == (48000, 2)
    assert np.allclose(out[:23990], 0.5, atol=1e-4) and not out[24010:].any()
    mon = engine.monitor.mix(22050)  # volume du casque 0,5
    assert mon.shape == (22050, 1) and np.allclose(mon[:11020], 0.25, atol=1e-4)
    assert not engine.busy


def test_play_array_options(tmp_path):
    cfg, engine = _bare_audio(tmp_path)
    assert engine.play_array(_tone(0.2), 44100, to_mic=False) == pytest.approx(0.2, abs=0.001)
    assert engine.monitor.busy and not engine.cable.busy  # casque seulement
    engine.stop_sounds()
    assert engine.play_array(_tone(0.2), 44100, to_monitor=False, volume=0.5) > 0
    assert engine.cable.busy and not engine.monitor.busy
    assert np.allclose(engine.cable.mix(100), 0.25, atol=1e-4)  # volume appliqué
    engine.stop_sounds()
    assert not engine.busy
    # formats variés : entiers 16 bits, stéréo, (canaux, échantillons), liste
    stereo16 = np.full((4800, 2), 16384, np.int16)
    assert engine.play_array(stereo16, 48000, to_monitor=False) == pytest.approx(0.1)
    assert np.allclose(engine.cable.mix(100), 0.5, atol=1e-3)
    engine.stop_sounds()
    assert engine.play_array(np.zeros((2, 4800), np.float32), 48000) == pytest.approx(0.1)
    assert engine.play_array([0.1] * 480, 48000) == pytest.approx(0.01, abs=0.001)
    engine.stop_sounds()
    # cas limites : vide, volume absurde, rien pour jouer
    assert engine.play_array(np.zeros(0, np.float32), 44100) == 0.0
    assert engine.play_array(_tone(0.1), 44100, to_mic=False, to_monitor=False) == 0.0
    assert not engine.busy
    engine.play_array(_tone(0.1), 48000, to_monitor=False, volume=float("nan"))
    assert np.allclose(engine.cable.mix(10), 0.5, atol=1e-4)  # volume invalide -> normal
    engine.play_array(np.array([np.nan, np.inf] * 100, np.float32), 48000)
    assert np.isfinite(engine.cable.mix(4800)).all()
    with pytest.raises(ValueError):
        engine.play_array(_tone(0.1), 0)
    _, silent = _bare_audio(tmp_path, cable=False, monitor=False)
    assert silent.play_array(_tone(0.1), 44100) == 0.0 and silent.play_file(None) == 0.0


def test_play_file_volume_and_targets(tmp_path):
    cfg, engine = _bare_audio(tmp_path)
    wav = tmp_path / "sounds" / "pads" / "x.wav"
    _write_wav(wav, seconds=0.1, rate=48000, value=0.4)
    assert engine.play_file(wav) == pytest.approx(0.1)  # comme avant
    assert engine.cable.busy and engine.monitor.busy
    engine.stop_sounds()
    assert engine.play_file(wav, volume=0.5, to_monitor=False) == pytest.approx(0.1)
    assert not engine.monitor.busy
    assert np.allclose(engine.cable.mix(100), 0.2, atol=1e-3)
    engine.stop_sounds()
    assert engine.play_file(None) > 0  # bip de test


def test_preview_never_goes_to_the_virtual_mic(tmp_path, monkeypatch):
    """Sortie par défaut de Windows = le câble (cas GeForce Now) : l'aperçu va au casque."""
    sd = FakeSD([CABLE_IN, HEADSET, MIC, CABLE_OUT], default_out=0, default_in=2)
    cfg, engine = _audio(tmp_path, monkeypatch, sd, monitor_enabled=False)
    assert engine.error is None and engine.cable is not None and engine.monitor is None
    assert _out_devices(sd) == [0]  # le câble seulement, pas d'écoute permanente
    assert engine.preview(_tone(0.5), 44100) == pytest.approx(0.5, abs=0.001)
    assert _out_devices(sd) == [0, 1] and sd.streams[-1].active  # ouvert sur le casque
    assert engine.preview_name == HEADSET[0] and engine.preview_error is None
    assert engine.previewing and not engine.cable.busy and not engine.busy
    assert not engine.cable.mix(4800).any()  # rien dans le micro virtuel
    assert np.allclose(engine._preview.mix(100), 0.5 * cfg["preview_volume"], atol=1e-4)
    # une nouvelle écoute remplace la précédente ; le flux est réutilisé
    engine.preview(_tone(0.2, value=0.1), 44100)
    assert len(engine._preview._voices) == 1 and _out_devices(sd) == [0, 1]
    engine.stop_sounds()  # « Stop » coupe tout, aperçu compris
    assert not engine.previewing
    engine.preview(_tone(0.2), 44100)
    engine.stop_sounds(preview=False)
    assert engine.previewing
    engine.stop()
    assert all(s.closed for s in sd.streams) and not engine.previewing


def test_preview_without_cable_and_with_monitor_off(tmp_path, monkeypatch):
    sd = FakeSD([HEADSET, MIC], default_out=0, default_in=1)
    cfg, engine = _audio(tmp_path, monkeypatch, sd, monitor_enabled=False)
    assert engine.cable is None and engine.monitor is None  # pas de VB-Cable, « m'entendre » décoché
    assert engine.play_array(_tone(0.2), 44100) == 0.0  # rien pour jouer « en vrai »…
    assert engine.preview(_tone(0.2), 44100) == pytest.approx(0.2, abs=0.001)  # … mais on peut écouter
    assert _out_devices(sd) == [0] and engine.previewing
    # fichier de la bibliothèque : son volume propre est appliqué
    wav = cfg.sounds_path / "usa" / "reload" / "a.wav"
    _write_wav(wav, seconds=0.1, rate=48000, value=0.5)
    engine.library.set_volume(wav, 0.5)
    assert engine.preview(wav) == pytest.approx(0.1)
    assert np.allclose(engine._preview.mix(100), 0.25 * cfg["preview_volume"], atol=1e-3)
    assert engine.preview(str(wav)) == pytest.approx(0.1)


def test_preview_uses_chosen_headset_and_avoids_cable_under_other_names(tmp_path, monkeypatch):
    sd = FakeSD([("Haut-parleurs (USB)", 0, 2), HEADSET, ("VoiceMeeter Input (VB-Audio)", 0, 2),
                 ("Mon cable perso", 0, 2), ("Mon cable perso", 0, 2)], default_out=3)
    cfg, engine = _audio(tmp_path, monkeypatch, sd, monitor_enabled=False,
                         output_device="Mon cable perso [MME]", monitor_device="Casque (Realtek(R) Audio) [MME]")
    assert engine.cable_name == "Mon cable perso"
    assert engine.preview(_tone(0.1), 44100) > 0
    assert _out_devices(sd)[-1] == 1  # le casque choisi dans les réglages
    engine.stop()
    # casque choisi = le câble (mauvais réglage) et sortie par défaut = le câble : on prend autre chose
    cfg["monitor_device"] = "Mon cable perso [MME]"
    engine.start()
    assert engine.preview(_tone(0.1), 44100) > 0
    assert _out_devices(sd)[-1] == 0 and engine.preview_name == "Haut-parleurs (USB)"


def test_preview_fails_politely(tmp_path, monkeypatch):
    # 1) seules sorties = micro virtuel : on refuse plutôt que d'envoyer le son aux coéquipiers
    sd = FakeSD([CABLE_IN, ("VoiceMeeter Input (VB-Audio VoiceMeeter VAIO)", 0, 2)], default_out=0)
    cfg, engine = _audio(tmp_path, monkeypatch, sd)
    assert engine.preview(_tone(0.2), 44100) == 0.0
    assert "casque" in engine.preview_error and not engine.cable.busy and len(sd.streams) == 1
    # 2) le casque refuse de s'ouvrir
    sd = FakeSD([HEADSET], default_out=0, fail_output={0})
    cfg, engine = _audio(tmp_path, monkeypatch, sd, monitor_enabled=False)
    assert engine.preview(_tone(0.2), 44100) == 0.0 and "Impossible d'écouter" in engine.preview_error
    # 3) fichier illisible / absent / tableau sans fréquence / pas un son
    sd = FakeSD([HEADSET], default_out=0)
    cfg, engine = _audio(tmp_path, monkeypatch, sd, monitor_enabled=False)
    bad = tmp_path / "casse.wav"
    bad.write_bytes(b"pas un son")
    assert engine.preview(bad) == 0.0 and "casse.wav" in engine.preview_error
    assert engine.preview(tmp_path / "absent.wav") == 0.0 and "introuvable" in engine.preview_error
    assert engine.preview(_tone(0.1)) == 0.0 and engine.preview_error
    assert engine.preview(np.array(["a"]), 44100) == 0.0 and engine.preview_error
    assert engine.preview(np.zeros(0, np.float32), 44100) == 0.0
    assert engine.preview(_tone(0.1), 44100) > 0 and engine.preview_error is None  # et ça remarche
    # 4) aucune carte son
    monkeypatch.setattr(audio_mod, "sd", None)
    engine = AudioEngine(cfg, SoundLibrary(cfg.sounds_path))
    engine.start()
    assert engine.error and engine.preview(_tone(0.1), 44100) == 0.0 and engine.preview_error
    assert engine.levels() == {"mic": 0.0, "out": 0.0, "music": 0.0, "monitor": 0.0, "preview": 0.0}
    engine.stop_sounds()  # sans rien d'ouvert : pas d'erreur


def test_audio_start_error_messages_are_french(tmp_path, monkeypatch):
    sd = FakeSD([CABLE_IN, HEADSET, MIC, CABLE_OUT], default_out=1, default_in=2, fail_output={0})
    cfg, engine = _audio(tmp_path, monkeypatch, sd)
    assert engine.error.startswith("le son ne démarre pas") and engine.cable is None
    sd = FakeSD([CABLE_IN, HEADSET, MIC, CABLE_OUT], default_out=1, default_in=2)
    cfg, engine = _audio(tmp_path, monkeypatch, sd, mic_device="CABLE Output (VB-Audio Virtual Cable) [MME]")
    # micro mal choisi : dit clairement, mais le faux micro reste ouvert (les sons partent)
    assert engine.error is None and engine.cable is not None and engine.mic is None
    assert any("choisis ton vrai micro" in p for p in engine.part_problems)
    engine.stop()
    cfg, engine = _audio(tmp_path, monkeypatch, sd, output_device="Débranché [MME]")
    assert engine.error.startswith("Appareil audio introuvable")
    engine.stop()
    cfg, engine = _audio(tmp_path, monkeypatch, sd)  # réglages normaux
    assert engine.error is None and engine.mic_name == MIC[0] and engine.monitor_name == HEADSET[0]
    assert sorted((s.kind, s.device) for s in sd.streams if not s.closed) == [
        ("input", 2), ("output", 0), ("output", 1)]


def test_missing_mic_or_headset_keeps_the_fake_mic_open(tmp_path, monkeypatch):
    """Micro ou casque choisi absent (débranché, refusé par Windows) : les sons partent quand même."""
    sd = FakeSD([CABLE_IN, HEADSET, MIC, CABLE_OUT], default_out=1, default_in=2)
    cfg, engine = _audio(tmp_path, monkeypatch, sd, mic_device="Micro USB débranché [MME]")
    assert engine.error is None and engine.cable is not None and engine.mic is None
    assert engine.part_problems and "pas ta voix" in engine.part_problems[0]
    assert engine.monitor is not None  # le casque, lui, marche
    cfg, engine = _audio(tmp_path, monkeypatch, sd, monitor_device="Casque (USB Audio) [MME]")
    assert engine.error is None and engine.cable is not None and engine.monitor is None
    assert engine.mic is not None and "casque" in engine.part_problems[0]
    open_kinds = sorted(s.kind for s in sd.streams if not s.closed)
    assert open_kinds.count("output") >= 1 and "input" in open_kinds


def test_levels_for_vu_meters(tmp_path):
    cfg, engine = _bare_audio(tmp_path)
    assert engine.levels() == {"mic": 0.0, "out": 0.0, "music": 0.0, "monitor": 0.0, "preview": 0.0}
    mic = MicSource.__new__(MicSource)
    import collections
    mic.target_rate = mic.rate = 48000
    mic.max_frames = 48000
    mic._chunks = collections.deque()
    mic._count = 0
    mic._lock = threading.Lock()
    mic._phase = 0.0
    engine.cable.mic = mic
    mic.push(np.full(480, 0.3, np.float32))
    engine.play_array(_tone(0.1, 48000, 0.5), 48000)
    engine.cable.mix(480)
    engine.monitor.mix(220)
    levels = engine.levels()
    assert levels["mic"] == pytest.approx(0.3, abs=0.02)
    assert levels["out"] == pytest.approx(0.8, abs=0.03)  # son 0,5 + voix 0,3
    assert levels["monitor"] == pytest.approx(0.25, abs=0.02) and levels["preview"] == 0.0
    engine.play_array(_tone(0.1, 48000, 1.0), 48000, volume=4.0)
    engine.cable.mix(480)
    assert 0.99 < engine.levels()["out"] <= 1.0  # jamais au-dessus de 1
    assert 0.99 < engine.cable.level <= 1.0
    # sans câble : « out » montre le casque
    _, mon_only = _bare_audio(tmp_path, cable=False)
    mon_only.play_array(_tone(0.1), 22050)
    mon_only.monitor.mix(100)
    assert mon_only.levels()["out"] == pytest.approx(0.25, abs=0.02) and mon_only.levels()["mic"] == 0.0


def test_meter_rises_fast_falls_slowly_and_goes_stale():
    meter = audio_mod._Meter()
    assert meter.value(now=10.0) == 0.0
    meter.feed(np.array([0.1, -0.9, 0.2], np.float32), now=10.0)
    assert meter.value(now=10.0) == pytest.approx(0.9)
    meter.feed(np.zeros(64, np.float32), now=10.0 + audio_mod.LEVEL_RELEASE)
    assert meter.value(now=10.0 + audio_mod.LEVEL_RELEASE) == pytest.approx(0.45)  # moitié
    meter.feed(np.full(8, 0.6, np.float32), now=10.3)
    assert meter.value(now=10.3) == pytest.approx(0.6)  # remonte tout de suite
    assert 0.0 < meter.value(now=10.5) < 0.6
    assert meter.value(now=10.3 + audio_mod.LEVEL_STALE + 0.01) == 0.0  # flux arrêté
    meter.feed(np.array([np.nan], np.float32), now=20.0)
    assert meter.value(now=20.0) == 1.0
    meter.feed(np.zeros(0, np.float32), now=30.0)
    assert meter.value(now=30.0) == 0.0


# ------------------------------------------------------------------ moteur v2
class RichAudio:
    """Faux AudioEngine complet : note ce qui est joué, coupé."""

    def __init__(self, duration=0.5):
        self.played: list[tuple] = []
        self.busy = False
        self.stops: list[bool] = []
        self.duration = duration
        self.error = None

    def start(self):
        pass

    def stop(self):
        pass

    def play_file(self, path, *, volume=1.0, to_mic=True, to_monitor=True):
        self.played.append((path, volume))
        return self.duration

    def stop_sounds(self, preview=True):
        self.stops.append(preview)
        self.busy = False

    def names(self):
        return [p.name if p else None for p, _ in self.played]


def _engine2(tmp_path, **settings):
    """Moteur prêt pour les tests v2 : horloge réglable, faux audio, nation Royaume-Uni."""
    cfg, eng = _engine(tmp_path)
    cfg.data.update({"reload_mode": "fire_key", "fire_delay": 0.0, "cooldown": 0.0,
                     "nation_mode": "manual", "manual_nation": "uk"})
    cfg.data.update(settings)
    eng.audio = RichAudio()
    eng.nation = "uk"
    now = [100.0]
    eng.clock = lambda: now[0]
    _write_wav(tmp_path / "sounds" / "uk" / "reload" / "r.wav")
    return cfg, eng, now


def _drain(eng):
    out = []
    while not eng.events.empty():
        out.append(eng.events.get_nowait())
    return out


def _shoot(eng, now, at):
    now[0] = at
    eng.on_fire()
    eng.poll_timers()


def test_ready_plays_after_the_delay(tmp_path):
    cfg, eng, now = _engine2(tmp_path, ready_enabled=True, ready_delay=6.0, cooldown=5.0)
    _write_wav(tmp_path / "sounds" / "uk" / "ready" / "ok.wav")
    _shoot(eng, now, 100.0)
    assert eng.audio.names() == ["r.wav"] and eng.ready_in == pytest.approx(6.0)
    now[0] = 105.9
    eng.poll_timers()
    assert eng.audio.names() == ["r.wav"] and eng.ready_in == pytest.approx(0.1)
    now[0] = 106.0
    eng.poll_timers()
    assert eng.audio.names() == ["r.wav", "ok.wav"] and eng.ready_in is None
    eng.poll_timers()
    assert len(eng.audio.played) == 2  # une seule fois
    assert eng.stats == {"total": 2, "reload": 1, "ready": 1, "pad": 0}
    played = [p for kind, p in _drain(eng) if kind == "played"]
    assert [(p["event"], p["file"], p["source"]) for p in played] == [
        ("reload", "r.wav", "touche de tir"), ("ready", "ok.wav", "canon prêt")]
    # « canon prêt » ne relance pas le délai entre deux sons : on peut tirer tout de suite
    _shoot(eng, now, 106.5)
    assert eng.audio.names()[-1] == "r.wav" and len(eng.audio.played) == 3


def test_ready_is_optional_and_silent_without_sound(tmp_path):
    cfg, eng, now = _engine2(tmp_path)  # ready_enabled = False par défaut
    _write_wav(tmp_path / "sounds" / "uk" / "ready" / "ok.wav")
    _shoot(eng, now, 100.0)
    assert eng.ready_in is None
    now[0] = 200.0
    eng.poll_timers()
    assert eng.audio.names() == ["r.wav"]
    # activé mais aucun son « ready » : rien n'est joué, aucun message
    cfg2, eng2, now2 = _engine2(tmp_path / "b", ready_enabled=True)
    _shoot(eng2, now2, 100.0)
    _drain(eng2)
    now2[0] = 106.0
    eng2.poll_timers()
    assert eng2.audio.names() == ["r.wav"] and _drain(eng2) == [] and eng2.ready_in is None
    # le son « ready » de secours (common) sert pour toutes les nations
    _write_wav(tmp_path / "b" / "sounds" / "common" / "ready" / "pret.wav")
    _shoot(eng2, now2, 110.0)
    now2[0] = 116.0
    eng2.poll_timers()
    assert eng2.audio.names()[-1] == "pret.wav"


def test_two_close_shots_give_one_ready_counted_from_the_last(tmp_path):
    cfg, eng, now = _engine2(tmp_path, ready_enabled=True, ready_delay=6.0)
    _write_wav(tmp_path / "sounds" / "uk" / "ready" / "ok.wav")
    _shoot(eng, now, 100.0)
    _shoot(eng, now, 104.0)  # nouveau tir avant « canon prêt » : le compte repart
    assert eng.audio.names() == ["r.wav", "r.wav"]
    now[0] = 106.5  # l'heure du premier « prêt » est passée : rien
    eng.poll_timers()
    assert eng.audio.names() == ["r.wav", "r.wav"] and eng.ready_in == pytest.approx(3.5)
    now[0] = 110.0
    eng.poll_timers()
    now[0] = 130.0
    eng.poll_timers()
    assert eng.audio.names() == ["r.wav", "r.wav", "ok.wav"]  # un seul « prêt »
    assert eng.stats["ready"] == 1 and eng.stats["reload"] == 2


def test_clicks_during_cooldown_do_not_move_ready(tmp_path):
    cfg, eng, now = _engine2(tmp_path, ready_enabled=True, ready_delay=6.0, cooldown=5.0)
    _write_wav(tmp_path / "sounds" / "uk" / "ready" / "ok.wav")
    _shoot(eng, now, 100.0)
    for t in (101.0, 102.5, 104.9):  # clics pendant le rechargement : ignorés
        _shoot(eng, now, t)
    assert eng.audio.names() == ["r.wav"]
    now[0] = 106.0
    eng.poll_timers()
    assert eng.audio.names() == ["r.wav", "ok.wav"]


def test_ready_is_counted_from_the_shot_not_from_the_sound(tmp_path):
    cfg, eng, now = _engine2(tmp_path, ready_enabled=True, ready_delay=6.0, fire_delay=0.25)
    _write_wav(tmp_path / "sounds" / "uk" / "ready" / "ok.wav")
    now[0] = 100.0
    eng.on_fire()
    now[0] = 100.1
    eng.on_fire()  # deuxième clic tout de suite : ne repousse pas le son du tir
    eng.poll_timers()
    assert eng.audio.played == []
    now[0] = 100.25
    eng.poll_timers()
    assert eng.audio.names() == ["r.wav"]
    assert eng.ready_in == pytest.approx(5.75)  # 6 s après le tir (100,0), pas après le son
    assert eng._pending_fire is None


def test_ready_respects_pause_battle_and_setting_changes(tmp_path):
    for change in ({"enabled": False}, {"ready_enabled": False}, "hangar"):
        cfg, eng, now = _engine2(tmp_path / str(len(str(change))), ready_enabled=True)
        _write_wav(cfg.sounds_path / "uk" / "ready" / "ok.wav")
        _shoot(eng, now, 100.0)
        if change == "hangar":
            eng.in_battle = False
        else:
            cfg.data.update(change)
        now[0] = 106.0
        eng.poll_timers()
        assert eng.audio.names() == ["r.wav"] and eng.ready_in is None, change
    # essais (bouton « tester », raccourci) : pas de « canon prêt »
    cfg, eng, now = _engine2(tmp_path / "test", ready_enabled=True)
    assert eng.trigger("reload", force=True, source="test") and eng.ready_in is None


def test_ready_waits_for_the_current_sound_then_gives_up(tmp_path):
    cfg, eng, now = _engine2(tmp_path, ready_enabled=True, ready_delay=6.0)
    _write_wav(tmp_path / "sounds" / "uk" / "ready" / "ok.wav")
    _shoot(eng, now, 100.0)
    eng.audio.busy = True  # une longue réplique joue encore
    now[0] = 106.0
    eng.poll_timers()
    now[0] = 107.0
    eng.poll_timers()
    assert eng.audio.names() == ["r.wav"] and eng.ready_in is not None
    eng.audio.busy = False
    now[0] = 107.2
    eng.poll_timers()
    assert eng.audio.names() == ["r.wav", "ok.wav"]  # joué dès que c'est libre
    # … mais pas indéfiniment : trop tard, on laisse tomber
    _shoot(eng, now, 200.0)
    eng.audio.busy = True
    for t in (206.0, 207.0, 208.1, 209.0):
        now[0] = t
        eng.poll_timers()
    eng.audio.busy = False
    now[0] = 210.0
    eng.poll_timers()
    assert eng.audio.names().count("ok.wav") == 1 and eng.ready_in is None


def test_shot_cuts_the_ready_line(tmp_path):
    cfg, eng, now = _engine2(tmp_path, ready_enabled=True, ready_delay=6.0)
    _write_wav(tmp_path / "sounds" / "uk" / "ready" / "ok.wav")
    eng.audio.duration = 2.0
    _shoot(eng, now, 100.0)
    now[0] = 106.0
    eng.poll_timers()
    assert eng.audio.names() == ["r.wav", "ok.wav"]
    eng.audio.busy = True  # « canon prêt » est en train de jouer et le joueur tire
    _shoot(eng, now, 106.4)
    assert eng.audio.stops == [False]  # coupé (sans toucher à un aperçu)
    assert eng.audio.names() == ["r.wav", "ok.wav", "r.wav"]
    # en revanche un autre son en cours (pas « prêt ») n'est pas coupé
    eng.audio.busy = True
    _shoot(eng, now, 110.0)
    assert len(eng.audio.played) == 3 and eng.audio.stops == [False]


def test_stats_and_last_played(tmp_path):
    cfg, eng, now = _engine2(tmp_path)
    assert eng.stats == {"total": 0, "reload": 0, "ready": 0, "pad": 0} and eng.last_played is None
    before = time.time()
    _shoot(eng, now, 100.0)
    last = eng.last_played
    assert isinstance(last, LastPlayed)
    path, nation, event, when = last
    assert path == tmp_path / "sounds" / "uk" / "reload" / "r.wav"
    assert (nation, event) == ("uk", "reload") and before <= when <= time.time()
    assert eng.trigger("kill", force=True)  # pas de son « kill » : bip de test
    assert eng.last_played.path is None and eng.last_played.event == "kill"
    assert eng.stats == {"total": 2, "reload": 1, "ready": 0, "pad": 0, "kill": 1}
    # un tir refusé (pause) ne compte pas
    cfg["enabled"] = False
    _shoot(eng, now, 120.0)
    assert eng.stats["total"] == 2


def test_play_pad(tmp_path):
    cfg, eng, now = _engine2(tmp_path, enabled=False)  # même en pause : c'est le joueur qui clique
    eng.in_battle = False
    wav = tmp_path / "sounds" / "pads" / "klaxon.wav"
    _write_wav(wav)
    pad = cfg.add_pad("Klaxon", "pads/klaxon.wav", "f1", 0.7)
    assert eng.play_pad(pad["id"]) is True
    assert eng.audio.played == [(wav, 0.7)]
    assert eng.audio.stops == [False]  # « un son à la fois » : le bouton coupe le son en cours
    assert eng.stats == {"total": 1, "reload": 0, "ready": 0, "pad": 1}
    assert eng.last_played[:3] == (wav, None, "pad")
    kind, payload = _drain(eng)[-1]
    assert kind == "played" and payload["event"] == "pad" and payload["file"] == "klaxon.wav"
    assert payload["pad"] == pad["id"] and payload["label"] == "Klaxon" and payload["nation"] is None
    # chemin absolu, hors du dossier de sons : permis pour un bouton
    other = tmp_path / "ailleurs" / "rire.wav"
    _write_wav(other)
    cfg["one_at_a_time"] = False
    assert eng.play_pad(cfg.add_pad("Rire", str(other))["id"]) and eng.audio.played[-1] == (other, 1.0)
    assert eng.audio.stops == [False]  # sons superposés permis : rien n'est coupé


def test_pad_without_file_or_broken_never_crashes(tmp_path):
    cfg, eng, now = _engine2(tmp_path)
    empty = cfg.add_pad("Vide")
    missing = cfg.add_pad("Perdu", "pads/absent.wav")
    folder = cfg.add_pad("Dossier", "pads")
    cfg.ensure_sound_folders()
    cfg["pads"].append({"id": "brut"})  # entrée incomplète ajoutée à la main
    cfg["pads"].append("n'importe quoi")
    for pad_id in (empty["id"], missing["id"], folder["id"], "brut", "inconnu", "", None):
        assert eng.play_pad(pad_id) is False
    logs = [p for kind, p in _drain(eng) if kind == "log"]
    assert logs == ["Le bouton « Vide » n'a pas encore de son.",
                    "Le son du bouton « Perdu » est introuvable (absent.wav).",
                    "Le son du bouton « Dossier » est introuvable (pads).",
                    "Le bouton « sans nom » n'a pas encore de son."]
    assert eng.audio.played == [] and eng.stats["pad"] == 0 and eng.last_played is None
    assert eng.pad_actions() == {}  # aucun de ces boutons n'a de touche

    # le moteur audio plante : message, pas d'exception
    wav = cfg.pads_path / "ok.wav"
    _write_wav(wav)
    ok = cfg.add_pad("Ok", "pads/ok.wav")

    def boom(path, **kw):
        raise RuntimeError("carte son partie")

    eng.audio.play_file = boom
    assert eng.play_pad(ok["id"]) is False
    assert _drain(eng)[-1] == ("log", "Lecture impossible : carte son partie")


def test_pad_with_unreadable_file_and_without_audio(tmp_path):
    cfg, eng, now = _engine2(tmp_path)
    eng.audio = AudioEngine(cfg, eng.library)  # vrai moteur audio, aucun périphérique ouvert
    wav = cfg.pads_path / "ok.wav"
    _write_wav(wav, rate=48000)
    ok = cfg.add_pad("Ok", "pads/ok.wav")
    assert eng.play_pad(ok["id"]) is False  # ni micro virtuel ni casque
    assert "le son n'est pas démarré" in _drain(eng)[-1][1]
    eng.audio.cable = OutputMixer(None, 1.0, samplerate=48000, channels=2, open_stream=False)
    assert eng.play_pad(ok["id"]) is True and eng.audio.cable.busy
    bad = cfg.pads_path / "casse.wav"
    bad.write_bytes(b"pas un son du tout")
    broken = cfg.add_pad("Cassé", "pads/casse.wav")
    assert eng.play_pad(broken["id"]) is False
    events = _drain(eng)
    assert ("sound_error", {"path": bad, "message": "Fichier illisible (abîmé ou format non reconnu)."}) in events
    assert any(kind == "log" and "casse.wav" in text for kind, text in events if kind == "log")


def test_hotkeys_for_the_interface_are_only_forwarded(tmp_path):
    cfg, eng, now = _engine2(tmp_path)
    actions = eng.hotkey_actions()
    assert set(actions) == {"f6", "f7", "f8", "f9", "f10"}  # « stop » n'a pas de touche par défaut
    actions["f6"]()
    assert _drain(eng) == [("hotkey", "save_capture")]
    cfg["hotkeys"]["stop"] = "f11"
    eng.audio.busy = True
    eng.hotkey_actions()["f11"]()
    assert _drain(eng) == [("hotkey", "stop")]
    assert eng.audio.played == [] and eng.audio.stops == [] and eng.audio.busy  # rien d'autre
    eng.on_hotkey("save_capture")
    assert _drain(eng) == [("hotkey", "save_capture")]
    # raccourci vidé ou abîmé : simplement absent
    cfg["hotkeys"].update({"play": "", "toggle": None, "stop": "  "})
    assert set(eng.hotkey_actions()) == {"f6", "f7", "f10"}


def test_bind_inputs_wires_hotkeys_pads_and_fire_key(tmp_path):
    cfg, eng, now = _engine2(tmp_path, fire_key="space")
    _write_wav(cfg.pads_path / "a.wav")
    _write_wav(cfg.pads_path / "b.wav")
    pad_a = cfg.add_pad("A", "pads/a.wav", "f1")
    cfg.add_pad("B", "pads/b.wav", "f8")  # même touche que « jouer un son » : le fixe gagne
    cfg.add_pad("Sans touche", "pads/a.wav")
    im = InputManager()
    assert eng.bind_inputs(im) == ["f8"]
    im._dispatch("f1")
    assert eng.audio.names() == ["a.wav"]
    im._dispatch("f8")
    assert eng.audio.names() == ["a.wav", "r.wav"]  # le raccourci fixe, pas le bouton B
    im._dispatch("space")
    eng.poll_timers()
    assert eng.audio.names() == ["a.wav", "r.wav", "r.wav"]
    im._dispatch("f6")
    assert ("hotkey", "save_capture") in _drain(eng)
    # le joueur change la touche d'un bouton : on rebranche
    pad_a["key"] = "f2"
    assert eng.bind_inputs(im) == ["f8"]
    im._dispatch("f1")
    im._dispatch("f2")
    assert eng.audio.names()[-1] == "a.wav" and len(eng.audio.played) == 4


def test_unreadable_reload_sound_is_skipped_and_reported_once(tmp_path, monkeypatch):
    from wt_soundboard import library as library_mod

    cfg, eng, now = _engine2(tmp_path)
    eng.audio = AudioEngine(cfg, eng.library)
    eng.audio.cable = OutputMixer(None, 1.0, samplerate=22050, channels=1, open_stream=False)
    cfg["one_at_a_time"] = False
    folder = tmp_path / "sounds" / "uk" / "reload"
    (folder / "casse.mp3").write_bytes(b"pas un mp3" * 30)  # illisible dès l'en-tête
    _write_wav(folder / "tronque.wav")  # en-tête correct, lecture qui échoue
    real_read = library_mod.sf.read

    def flaky(path, *args, **kwargs):
        if path.endswith("tronque.wav"):
            raise RuntimeError("fin de fichier inattendue")
        return real_read(path, *args, **kwargs)

    monkeypatch.setattr(library_mod.sf, "read", flaky)
    for i in range(12):
        now[0] = 100.0 + i
        assert eng.trigger("reload") is True  # un autre son est joué à la place
    events = _drain(eng)
    assert {p["file"] for kind, p in events if kind == "played"} == {"r.wav"}
    errors = [p["path"].name for kind, p in events if kind == "sound_error"]
    assert sorted(errors) == ["casse.mp3", "tronque.wav"]  # signalés une seule fois chacun
    assert sum(1 for kind, p in events if kind == "log" and "Son ignoré" in p) == 2
    # il ne reste que des sons illisibles : message clair, pas de plantage
    (folder / "r.wav").unlink()
    now[0] = 200.0
    assert eng.trigger("reload") is False
    assert any(kind == "log" and "Aucun son" in p for kind, p in _drain(eng))


def test_fire_key_works_even_when_screen_capture_fails(tmp_path, monkeypatch):
    """Vrai thread du moteur : la capture d'écran échoue, le son du tir part quand même."""
    cfg, eng = _engine(tmp_path)
    cfg.data.update({"reload_mode": "fire_key", "fire_delay": 0.0, "cooldown": 0.0, "scan_fps": 60,
                     "nation_mode": "manual", "manual_nation": "uk", "battle_detect": "off",
                     "ready_enabled": True, "ready_delay": 0.15})
    eng.audio = RichAudio()
    _write_wav(tmp_path / "sounds" / "uk" / "reload" / "r.wav")
    _write_wav(tmp_path / "sounds" / "uk" / "ready" / "ok.wav")

    def no_screen(index):
        raise RuntimeError("pas d'écran")

    monkeypatch.setattr(engine_mod.screen, "ScreenGrabber", no_screen)
    eng.start()
    try:
        deadline = time.monotonic() + 5
        while eng.nation != "uk" and time.monotonic() < deadline:
            time.sleep(0.01)
        eng.on_fire()
        while len(eng.audio.played) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        eng.request_capture()
        time.sleep(0.1)
    finally:
        eng.stop()
    assert not eng._thread.is_alive()
    assert eng.audio.names() == ["r.wav", "ok.wav"]
    logs = [p for kind, p in _drain(eng) if kind == "log"]
    assert logs.count("Capture d'écran impossible : pas d'écran") == 1  # pas répété en boucle
    assert "Capture d'écran impossible pour l'instant." in logs
    assert eng.ready_in is None and eng._pending_fire is None


def test_hotkey_actions_run_outside_the_listener_thread(monkeypatch):
    """Un rappel lent (décodage d'un long son) ne doit pas retenir le thread d'écoute."""
    im = InputManager()
    monkeypatch.setattr(inputs_mod, "key_name", lambda key: key)
    gate, done, order = threading.Event(), threading.Event(), []

    def slow():
        gate.wait(5)
        order.append(("lent", threading.current_thread().name))

    def last():
        order.append(("clic", threading.current_thread().name))
        done.set()

    im.configure({"f8": slow}, "mouse_left", last)
    im._start_worker()
    try:
        t0 = time.monotonic()
        im._on_key("f8")  # rend la main tout de suite alors que l'action attend
        im._on_click(0, 0, types.SimpleNamespace(name="left"), True)
        im._on_click(0, 0, types.SimpleNamespace(name="left"), False)  # relâchement : ignoré
        assert time.monotonic() - t0 < 1.0 and order == []
        gate.set()
        assert done.wait(5)
    finally:
        im.stop()
    assert order == [("lent", "wt-raccourcis"), ("clic", "wt-raccourcis")]  # dans l'ordre
    assert im._worker is None
    im._on_key("f9")  # écoute arrêtée : pas d'erreur
    # sans thread de travail (tests, écoute pas démarrée), l'action part directement
    order.clear()
    im._on_click(0, 0, types.SimpleNamespace(name="left"), True)
    assert order == [("clic", threading.current_thread().name)]


def test_on_fire_never_waits_for_a_sound_being_loaded(tmp_path):
    """La touche de tir est le clic gauche : on_fire ne doit pas attendre une lecture en cours."""
    cfg, eng, now = _engine2(tmp_path, ready_enabled=True)
    eng.clock = time.monotonic
    entered, release = threading.Event(), threading.Event()

    def slow_play(path, **kw):
        entered.set()
        release.wait(5)
        return 0.5

    eng.audio.play_file = slow_play
    player = threading.Thread(target=lambda: eng.trigger("reload", force=True))
    player.start()
    try:
        assert entered.wait(5)
        t0 = time.monotonic()
        eng.on_fire()
        _ = eng.ready_in
        assert time.monotonic() - t0 < 0.5 and eng._pending_fire is not None
    finally:
        release.set()
        player.join(timeout=5)
    assert not player.is_alive()


def test_engine_start_survives_unwritable_sound_folder(tmp_path, monkeypatch):
    cfg, eng = _engine(tmp_path)
    cfg.data.update({"nation_mode": "manual", "battle_detect": "off"})
    eng.audio = RichAudio()
    monkeypatch.setattr(engine_mod.screen, "ScreenGrabber",
                        lambda index: (_ for _ in ()).throw(RuntimeError("pas d'écran")))

    def denied():
        raise PermissionError(13, "Accès refusé")

    monkeypatch.setattr(cfg, "ensure_sound_folders", denied)
    eng.start()
    try:
        assert eng._thread.is_alive()
    finally:
        eng.stop()
    assert ("log", "Impossible de créer les dossiers de sons (Accès refusé).") in _drain(eng)


# ------------------------------------------------------------------ après relecture
class FakePTT:
    """Faux push-to-talk : note si la touche est tenue."""

    def __init__(self):
        self.held = None
        self.calls: list[tuple] = []

    def hold(self, name, duration):
        self.held = name
        self.calls.append(("hold", name, round(duration, 2)))

    def release(self):
        self.held = None
        self.calls.append(("release",))


def test_busy_counts_the_headset_alone_but_not_a_headset_that_stopped_playing(tmp_path):
    cfg, engine = _bare_audio(tmp_path, cable=False)
    engine.play_array(_tone(0.2), 44100)
    assert engine.busy  # pas de câble : le casque seul compte
    cfg, engine = _bare_audio(tmp_path)
    t = [50.0]
    engine.cable.clock = engine.monitor.clock = lambda: t[0]
    assert engine.play_array(_tone(0.2), 44100) == pytest.approx(0.2, abs=0.001)
    engine.cable.mix(48000)  # le câble joue ; le casque (débranché) ne demande plus rien
    assert not engine.cable.busy and engine.monitor.busy and engine.busy
    t[0] += 0.2 + audio_mod.VOICE_GRACE + 0.01  # bien après la fin du son
    assert not engine.monitor.busy and not engine.busy
    assert not engine.monitor.mix(100).any()  # le vieux son est jeté, pas rejoué plus tard
    # même sans que personne ne demande « busy » : un flux qui repart ne rejoue pas un vieux son
    engine.monitor.play(np.full((22050, 1), 0.5, np.float32))
    t[0] += 3600
    assert not engine.monitor.mix(100).any() and not engine.monitor._voices


def test_one_sound_at_a_time_is_not_blocked_forever_by_a_dead_headset(tmp_path):
    cfg, eng, now = _engine2(tmp_path, cooldown=5.0)
    assert cfg["one_at_a_time"]
    eng.audio = AudioEngine(cfg, eng.library)
    for name in ("cable", "monitor"):
        mixer = OutputMixer(None, 1.0, samplerate=22050, channels=1, open_stream=False)
        mixer.clock = lambda: now[0]
        setattr(eng.audio, name, mixer)
    assert eng.trigger("reload")
    eng.audio.cable.mix(22050)  # seul le câble consomme son son
    now[0] += 110
    assert eng.trigger("reload") and eng.stats["reload"] == 2


def test_stopped_stream_is_not_busy_and_refuses_new_sounds(tmp_path, monkeypatch):
    sd = FakeSD([CABLE_IN, HEADSET], default_out=1)
    cfg, engine = _audio(tmp_path, monkeypatch, sd)
    assert engine.dead_outputs() == []
    assert engine.play_array(_tone(0.2), 44100) > 0 and engine.monitor.busy
    engine.monitor.stream.active = False  # le casque a été débranché : son flux s'arrête
    assert engine.dead_outputs() == ["monitor"]
    assert not engine.monitor.busy and engine.busy  # le câble joue toujours
    engine.cable.mix(48000)
    assert not engine.busy
    assert engine.monitor.play(np.zeros((10, engine.monitor.channels), np.float32)) == 0.0
    assert engine.play_array(_tone(0.2), 44100) == pytest.approx(0.2, abs=0.001)  # câble seul
    assert not engine.monitor._voices


def test_engine_stop_sounds_releases_push_to_talk(tmp_path):
    cfg, eng, now = _engine2(tmp_path, ptt_key="v")
    eng.ptt = FakePTT()
    eng.audio.duration = 60.0
    _write_wav(cfg.pads_path / "long.wav")
    pad = cfg.add_pad("Musique", "pads/long.wav", "f5")
    assert eng.play_pad(pad["id"]) and eng.ptt.held == "v"
    assert eng.ptt.calls == [("hold", "v", 60.15)]
    eng.stop_sounds()
    assert eng.ptt.held is None and eng.audio.stops[-1] is True and eng._playing == ("", 0.0)
    eng.stop_sounds(preview=False)
    assert eng.audio.stops[-1] is False


def test_push_to_talk_is_released_when_someone_else_cuts_the_sound(tmp_path):
    """L'interface actuelle appelle ``audio.stop_sounds()`` : le moteur s'en aperçoit."""
    cfg, eng, now = _engine2(tmp_path, ptt_key="v")
    eng.ptt = FakePTT()
    eng.audio.duration = 60.0
    _write_wav(cfg.pads_path / "long.wav")
    pad = cfg.add_pad("Musique", "pads/long.wav")
    assert eng.play_pad(pad["id"]) and eng.ptt.held == "v"
    eng.audio.busy = True  # le son joue
    now[0] += 5
    eng.poll_timers()
    assert eng.ptt.held == "v"  # toujours en cours : la touche reste tenue
    eng.audio.stop_sounds()  # coupé sans passer par le moteur
    eng.poll_timers()
    assert eng.ptt.held is None and eng.ptt.calls[-1] == ("release",)
    # un son qui se termine normalement n'est pas relâché en avance (la fin passerait mal)
    assert eng.play_pad(pad["id"])
    eng.audio.busy = False
    now[0] += 60.0 - 0.1
    eng.poll_timers()
    assert eng.ptt.held == "v"


def test_real_push_to_talk_reports_whether_it_holds_a_key(monkeypatch):
    pressed: list[tuple] = []
    fake_kb = types.SimpleNamespace(
        Key=types.SimpleNamespace(), KeyCode=types.SimpleNamespace(from_char=lambda c: c),
        Controller=lambda: types.SimpleNamespace(press=lambda k: pressed.append(("down", k)),
                                                 release=lambda k: pressed.append(("up", k))))
    fake_ms = types.SimpleNamespace(Button=type("Button", (), {}), Controller=lambda: None)
    monkeypatch.setattr(inputs_mod, "keyboard", fake_kb)
    monkeypatch.setattr(inputs_mod, "mouse", fake_ms)
    ptt = inputs_mod.PushToTalk()
    assert ptt.held is False
    ptt.hold("v", 30)
    assert ptt.held is True and pressed == [("down", "v")]
    ptt.release()
    assert ptt.held is False and pressed == [("down", "v"), ("up", "v")]
    ptt._timer.cancel()


def test_no_audio_output_is_said_once_and_not_counted(tmp_path):
    cfg, eng, now = _engine2(tmp_path, ready_enabled=True, ready_delay=1.0)
    _write_wav(tmp_path / "sounds" / "uk" / "ready" / "ok.wav")
    eng.audio = AudioEngine(cfg, eng.library)  # jamais démarré : ni câble ni casque
    assert eng.trigger("reload") is False
    now[0] += 2
    eng.poll_timers()  # « canon prêt » ne part pas non plus
    now[0] += 10
    assert eng.trigger("reload") is False
    events = _drain(eng)
    assert [p for kind, p in events if kind == "log"] == [engine_mod.NO_OUTPUT]  # une seule fois
    assert eng.trigger("reload", force=True) is False  # bouton « tester » : toujours une réponse
    events += _drain(eng)
    assert events[-1] == ("log", engine_mod.NO_OUTPUT)
    assert not [e for e in events if e[0] == "played"]
    assert eng.stats == {"total": 0, "reload": 0, "ready": 0, "pad": 0} and eng.last_played is None
    # dès qu'une sortie remarche, le son part et le message pourra être redit plus tard
    eng.audio.cable = OutputMixer(None, 1.0, samplerate=22050, channels=1, open_stream=False)
    now[0] += 10
    assert eng.trigger("reload") is True and eng.stats["reload"] == 1


def test_missing_sound_message_uses_the_event_label(tmp_path):
    cfg, eng, now = _engine2(tmp_path)
    (tmp_path / "sounds" / "uk" / "reload" / "r.wav").unlink()
    assert eng.trigger("reload") is False
    message = _drain(eng)[-1][1]
    assert "Rechargement" in message and "sounds/uk/reload" in message


def test_config_file_locked_is_not_treated_as_damaged(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    cfg = Config(path)
    cfg.add_pad("Mon bouton", "pads/a.wav", "f5")
    cfg["cooldown"] = 9.0
    cfg.save()
    good = path.read_bytes()
    monkeypatch.setattr(config_mod, "READ_WAIT", 0.0)
    real, fails = type(path).read_bytes, [1]

    def locked(self):
        if self.name == "config.json" and fails[0] > 0:
            fails[0] -= 1
            raise PermissionError(13, "Permission denied")
        return real(self)

    monkeypatch.setattr(type(path), "read_bytes", locked)
    # verrouillé un instant (antivirus) : on réessaie, rien n'est perdu
    again = Config(path)
    assert again.load_error is None and again["cooldown"] == 9.0 and len(again["pads"]) == 1
    # verrouillé pour de bon : réglages de départ, mais l'ancien fichier n'est jamais écrasé
    fails[0] = 99
    blocked = Config(path)
    assert blocked.load_error and "Je n'arrive pas à lire" in blocked.load_error
    assert blocked["pads"] == [] and not (tmp_path / "config.abime.json").exists()
    blocked.save()
    assert (tmp_path / "config.abime.json").read_bytes() == good
    fails[0] = 0
    assert Config(path)["pads"] == [] and Config(path).load_error is None
    blocked["cooldown"] = 3.0
    blocked.save()  # la copie de secours n'est faite qu'une fois
    assert (tmp_path / "config.abime.json").read_bytes() == good


@pytest.mark.parametrize("content", [
    "[" * 100000,
    '{"templates": ' + "[" * 100000,
    '{"scan_fps": 1' + "0" * 400 + "}",
    '{"cooldown": 1' + "0" * 400 + ', "pads": [{"file": "a.wav", "volume": 1' + "0" * 400 + "}]}",
])
def test_config_survives_deep_nesting_and_giant_numbers(tmp_path, content):
    path = tmp_path / "config.json"
    path.write_text(content, encoding="utf-8")
    cfg = Config(path)
    assert cfg["scan_fps"] == DEFAULTS["scan_fps"] and cfg["cooldown"] == DEFAULTS["cooldown"]
    assert all(p["volume"] == 1.0 for p in cfg["pads"])
    cfg.save()
    assert Config(path).load_error is None


@pytest.mark.parametrize("change", [
    {"ref_size": [0, 0]}, {"ref_size": [1920, -1]}, {"region": [float("nan"), 0.1, 0.1, 0.1]},
    {"region": [0.1, -5, 0.1, 0.1]}, {"region": [0.1, 0.1, 1e308, 0.1]}, {"region": [0.1, 0.1, 0, 0.1]},
    {"threshold": True}, {"threshold": float("inf")}, {"kind": "zzz"},
])
def test_templates_that_would_crash_the_detection_are_dropped(tmp_path, change):
    good = new_template("appear", [0.1, 0.2, 0.05, 0.05], [1920, 1080])
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"templates": [good, {**good, "id": "bad", **change}]}), encoding="utf-8")
    assert [t["id"] for t in Config(path)["templates"]] == [good["id"]]


def test_concurrent_saves_never_break_config_json(tmp_path):
    path = tmp_path / "config.json"
    cfg = Config(path)
    cfg.save()
    errors: list[BaseException] = []
    broken: list[str] = []
    done = threading.Event()

    def saver():
        try:
            for _ in range(150):
                cfg.save()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    def reader():
        while not done.is_set():
            try:
                json.loads(path.read_text(encoding="utf-8"))
            except PermissionError:
                if sys.platform != "win32":  # Windows : lu pile pendant le renommage, normal
                    broken.append("PermissionError")
            except (OSError, ValueError) as exc:
                broken.append(repr(exc))
            if sys.platform == "win32":
                time.sleep(0.001)  # un vrai lecteur ne tient pas le fichier ouvert en continu

    watcher = threading.Thread(target=reader)
    watcher.start()
    savers = [threading.Thread(target=saver) for _ in range(4)]
    for t in savers:
        t.start()
    for t in savers:
        t.join()
    done.set()
    watcher.join()
    assert errors == [] and broken == []
    assert sorted(p.name for p in tmp_path.iterdir()) == ["config.json"]  # aucun fichier temporaire


def test_scan_error_does_not_block_the_fire_sound(tmp_path, monkeypatch):
    """Vrai thread du moteur : la détection lève à chaque image, le son du tir part quand même."""
    cfg, eng = _engine(tmp_path)
    cfg.data.update({"reload_mode": "both", "fire_delay": 0.0, "cooldown": 0.0, "scan_fps": 60,
                     "nation_mode": "manual", "manual_nation": "uk", "battle_detect": "off",
                     "ready_enabled": True, "ready_delay": 0.15})
    eng.audio = RichAudio()
    _write_wav(tmp_path / "sounds" / "uk" / "reload" / "r.wav")
    _write_wav(tmp_path / "sounds" / "uk" / "ready" / "ok.wav")
    spec = new_template("appear", [0.4, 0.4, 0.1, 0.1], [600, 400])
    screen.save_image(cfg.resolve(spec["file"]), np.zeros((40, 60, 3), np.uint8))
    cfg["templates"] = [spec]

    class BrokenGrabber:
        size = (600, 400)

        def __init__(self, index):
            pass

        def grab(self, box=None):
            raise OSError("gdi32.GetDIBits() failed")

        def close(self):
            pass

    monkeypatch.setattr(engine_mod.screen, "ScreenGrabber", BrokenGrabber)
    monkeypatch.setattr(engine_mod, "SCAN_RETRY", 0.05)
    eng.start()
    try:
        deadline = time.monotonic() + 5
        while eng.nation != "uk" and time.monotonic() < deadline:
            time.sleep(0.01)
        time.sleep(0.2)  # plusieurs images ratées
        eng.on_fire()
        while len(eng.audio.played) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
    finally:
        eng.stop()
    assert eng.audio.names() == ["r.wav", "ok.wav"]
    logs = [p for kind, p in _drain(eng) if kind == "log"]
    assert len([m for m in logs if "détection à l'écran" in m]) == 1  # dit une fois, pas en boucle
    assert not [m for m in logs if m.startswith("Erreur")]


@pytest.mark.parametrize("name, expected", [
    ("CABLE Input (VB-Audio Virtual Cable)", True),
    ("CABLE In 16ch (VB-Audio Virtual Cable)", True),
    ("CABLE In 16ch (VB-Audio Virtual", True),  # nom coupé par MME
    ("CABLE-A Input (VB-Audio Cable A)", True),
    ("CABLE-B Input", True),
    ("Hi-Fi Cable Input (VB-Audio Hi-Fi Cable)", True),
    ("VoiceMeeter VAIO3 Input (VB-Audio VoiceMeeter VAIO3)", True),
    ("Voicemeeter In 1 (VB-Audio Voicemeeter VAIO)", True),
    ("Casque (Realtek(R) Audio)", False),
    ("Haut-parleurs (USB Audio Device)", False),
    ("Speakers (Cable Matters USB Audio)", False),
    ("Écouteurs (Galaxy Buds Stereo)", False),
])
def test_leads_to_mic_knows_the_virtual_cable_family(name, expected):
    assert audio_mod.leads_to_mic(name) is expected


def test_preview_fallback_never_picks_a_cable_twin_or_an_alias_of_the_cable(tmp_path, monkeypatch):
    twin = ("CABLE In 16ch (VB-Audio Virtual Cable)", 0, 16)
    mapper = ("Mappeur de sons Microsoft - Output", 0, 2)
    # sortie par défaut de Windows = le câble : son jumeau 16 canaux et le « Mappeur » y mènent
    sd = FakeSD([CABLE_IN, twin, mapper, MIC], default_out=0, default_in=3)
    cfg, engine = _audio(tmp_path, monkeypatch, sd, monitor_enabled=False)
    assert engine.preview(_tone(0.5), 44100) == 0.0
    assert "casque" in engine.preview_error and _out_devices(sd) == [0]
    # avec un vrai casque en plus (rangé après) : c'est lui, pas le Mappeur
    sd = FakeSD([CABLE_IN, twin, mapper, MIC, HEADSET], default_out=0, default_in=3)
    cfg, engine = _audio(tmp_path, monkeypatch, sd, monitor_enabled=False)
    assert engine.preview(_tone(0.5), 44100) > 0 and engine.preview_name == HEADSET[0]
    # sortie par défaut normale : le Mappeur reste un choix possible
    sd = FakeSD([CABLE_IN, mapper, MIC], default_out=1, default_in=2)
    cfg, engine = _audio(tmp_path, monkeypatch, sd, monitor_enabled=False)
    assert engine.preview(_tone(0.5), 44100) > 0 and engine.preview_name == mapper[0]


def test_preview_never_raises_on_strange_input(tmp_path, monkeypatch):
    sd = FakeSD([CABLE_IN, HEADSET], default_out=1)
    cfg, engine = _audio(tmp_path, monkeypatch, sd)
    for x, sr in ([[0.1, 0.2], [0.3]], 44100), (_tone(0.1), 0.5), (np.zeros((100, 0), np.float32), 44100), \
            (_tone(0.1), "44100"), (object(), 44100), (_tone(0.1), 10 ** 400):
        assert engine.preview(x, sr) == 0.0 and engine.preview_error
        assert not engine.previewing
    monkeypatch.setattr(engine.library, "load", lambda *a: 1 / 0)  # erreur imprévue
    assert engine.preview(tmp_path / "x.wav") == 0.0 and engine.preview_error == "Impossible d'écouter ce son."
    for bad in (np.zeros((100, 0), np.float32), [[0.1, 0.2], [0.3]]):
        with pytest.raises(audio_mod.LibraryError):
            engine.play_array(bad, 44100)
    assert not engine.busy
    with pytest.raises(audio_mod.LibraryError):
        engine.play_array(_tone(0.1), 0.5)


def test_numpy_sample_rates_are_accepted(tmp_path, monkeypatch):
    sd = FakeSD([CABLE_IN, HEADSET], default_out=1)
    cfg, engine = _audio(tmp_path, monkeypatch, sd)
    for sr in (np.int64(44100), np.int32(44100), np.float64(44100.0), 44100.0):
        assert engine.play_array(_tone(0.1), sr) == pytest.approx(0.1, abs=0.001)
        assert engine.preview(_tone(0.1), sr) == pytest.approx(0.1, abs=0.001)


def test_a_faulty_voice_never_stops_the_audio_callback(tmp_path):
    mixer = OutputMixer(None, 1.0, samplerate=48000, channels=2, open_stream=False)
    assert mixer.play(np.zeros((100, 0), np.float32)) == 0.0  # refusée à l'entrée
    assert mixer.play(np.zeros(100, np.float32)) == 0.0
    assert mixer.play(np.full((100, 1), 0.2, np.float32)) > 0  # mono : accepté, joué partout
    mixer._voices.append([np.zeros((100, 3), np.float32), 0, 1.0, 1e18])  # glissée de force
    mixer._voices.append([np.full((100, 2), 0.25, np.float32), 0, 1.0, 1e18])
    out = np.empty((64, 2), np.float32)
    mixer._callback(out, 64, None, None)
    assert np.allclose(out, 0.45)  # les deux bonnes voix jouent, la fautive est jetée
    assert len(mixer._voices) == 2
    mixer.mic = types.SimpleNamespace(read=lambda frames: 1 / 0)  # micro qui plante
    mixer._callback(out, 64, None, None)
    assert not out.any()  # du silence, mais pas d'exception : le flux continue


def test_preview_reopens_a_dead_stream(tmp_path, monkeypatch):
    sd = FakeSD([CABLE_IN, HEADSET], default_out=1)
    cfg, engine = _audio(tmp_path, monkeypatch, sd, monitor_enabled=False)
    assert engine.preview(_tone(0.2), 44100) > 0
    first = engine._preview.stream
    first.active = False  # casque débranché puis rebranché
    assert engine.preview(_tone(0.2), 44100) > 0
    assert engine._preview.stream is not first and first.closed and engine._preview.stream.active
    assert engine.previewing and engine.preview_error is None


def test_set_volumes_reads_the_preview_mixer_once(tmp_path):
    """Un autre thread peut enlever l'aperçu entre deux lignes : on ne le lit qu'une fois."""
    mixer = OutputMixer(None, 1.0, samplerate=48000, channels=2, open_stream=False)

    class Racy(AudioEngine):
        reads = 0

        @property
        def _preview(self):
            Racy.reads += 1
            return mixer if Racy.reads == 1 else None

        @_preview.setter
        def _preview(self, value):
            pass

    cfg = Config(tmp_path / "config.json")
    engine = Racy(cfg, SoundLibrary(cfg.sounds_path))
    Racy.reads = 0
    cfg["preview_volume"] = 0.3
    engine.set_volumes()
    assert mixer.volume == 0.3


def test_duplicate_keys_are_reported_and_resolved_the_same_way_every_time(tmp_path):
    cfg, eng, now = _engine2(tmp_path, fire_key="space", ptt_key="V")
    assert eng.key_conflicts() == []
    cfg["hotkeys"]["stop"] = "F8"  # comme « jouer un son »
    _write_wav(cfg.pads_path / "a.wav")
    a = cfg.add_pad("A", "pads/a.wav", "f1")
    b = cfg.add_pad("B", "pads/a.wav", "f1")
    c = cfg.add_pad("C", "pads/a.wav", "v")  # la touche push-to-talk
    cfg.add_pad("D", "pads/a.wav", "space")  # la touche de tir
    assert eng.key_conflicts() == [
        ("f1", [f"pad:{a['id']}", f"pad:{b['id']}"]),
        ("f8", ["hotkey:play", "hotkey:stop"]),
        ("space", [f"pad:{cfg['pads'][3]['id']}", "fire_key"]),
        ("v", [f"pad:{c['id']}", "ptt_key"]),
    ]
    im = InputManager()
    assert eng.bind_inputs(im) == ["f1", "f8", "space", "v"]
    im._dispatch("f8")  # « jouer » garde sa touche, « stop » ne la lui vole pas
    events = _drain(eng)
    assert eng.audio.names() == ["r.wav"] and ("hotkey", "stop") not in events
    im._dispatch("f1")
    assert [e[1]["pad"] for e in _drain(eng) if e[0] == "played"] == [a["id"]]  # le premier bouton


def test_engine_says_once_when_an_output_stops(tmp_path, monkeypatch):
    sd = FakeSD([CABLE_IN, HEADSET], default_out=1)
    cfg, audio = _audio(tmp_path, monkeypatch, sd)
    cfg2, eng, now = _engine2(tmp_path)
    assert eng.check_outputs() == [] and _drain(eng) == []  # faux audio des tests : rien à dire
    eng.audio = audio
    assert eng.check_outputs() == [] and _drain(eng) == []
    audio.monitor.stream.active = False  # casque débranché
    assert eng.check_outputs() == ["monitor"] and eng.check_outputs() == ["monitor"]
    events = _drain(eng)
    assert events[0] == ("audio_problem", ["monitor"]) and len(events) == 2  # dit une seule fois
    assert "ton casque" in events[1][1] and "relance le son" in events[1][1]
    eng.cfg = cfg  # même dossier de sons que le faux matériel
    eng.restart_audio()
    events = _drain(eng)
    assert ("audio_problem", []) in events  # c'est reparti
    assert ("log", "Son relancé.") in events
    assert eng.check_outputs() == [] and _drain(eng) == []
    audio.stop()


def test_restart_audio_does_not_say_fixed_when_the_fake_mic_is_still_missing(tmp_path, monkeypatch):
    sd = FakeSD([HEADSET], default_out=0)
    cfg, audio = _audio(tmp_path, monkeypatch, sd)
    cfg2, eng, now = _engine2(tmp_path)
    eng.audio, eng.cfg = audio, cfg
    assert audio.error is None and audio.cable is None
    eng.restart_audio()
    logs = [text for kind, text in _drain(eng) if kind == "log"]
    assert logs == ["Son relancé, mais le faux micro est toujours introuvable."]
    audio.stop()


def test_config_save_retries_when_the_file_is_held_a_moment(tmp_path, monkeypatch):
    from pathlib import Path

    """Antivirus ou OneDrive qui tient config.json un instant : la sauvegarde réessaie."""
    import wt_soundboard.config as config_mod

    cfg = Config(tmp_path / "config.json")
    cfg.save()
    real_replace = Path.replace
    refused = []

    def replace_once_refused(self, target):
        if not refused:
            refused.append(self)
            raise PermissionError(13, "Accès refusé")
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", replace_once_refused)
    monkeypatch.setattr(config_mod, "WRITE_WAIT", 0.0)
    cfg["cooldown"] = 3.0
    cfg.save()
    assert refused and json.loads((tmp_path / "config.json").read_text("utf-8"))["cooldown"] == 3.0
    assert not list(tmp_path.glob("*.tmp"))
    # refusé à chaque fois : l'erreur remonte (l'appli dit alors que le dossier est protégé)
    monkeypatch.setattr(Path, "replace", lambda self, target: (_ for _ in ()).throw(
        PermissionError(13, "Accès refusé")))
    with pytest.raises(PermissionError):
        cfg.save()
    assert not list(tmp_path.glob("*.tmp"))


# ---------------------------------------------------------------- dossier des données
def test_exe_keeps_its_data_out_of_its_own_folder(tmp_path):
    """L'exe est un seul fichier, posé n'importe où : ses données vont dans le profil Windows."""
    from wt_soundboard import config as config_mod

    downloads = tmp_path / "Téléchargements"
    downloads.mkdir()
    local = tmp_path / "AppData" / "Local"
    got = config_mod.app_dir(frozen=True, program=downloads, local=str(local))
    assert got == local / "WT Soundboard"
    assert list(downloads.iterdir()) == []  # rien n'est créé à côté de l'exe


def test_exe_keeps_using_the_folder_of_an_older_version(tmp_path):
    """Version 2.0.0 : config.json et sons à côté de l'exe. On garde ce dossier (rien de perdu)."""
    from wt_soundboard import config as config_mod

    old = tmp_path / "Mes jeux" / "WTSoundboard"
    old.mkdir(parents=True)
    (old / "config.json").write_text("{}", encoding="utf-8")
    assert config_mod.app_dir(frozen=True, program=old, local=str(tmp_path / "local")) == old


def test_source_code_keeps_its_data_next_to_the_code():
    from wt_soundboard import config as config_mod

    assert config_mod.app_dir(frozen=False) == Path(config_mod.__file__).resolve().parent.parent
