"""Essais des images (détection à l'écran, screen.py), des dessins lissés (ui/draw.py) et de la
fenêtre « Enregistrer ma voix » (ui/dialogs/record.py)."""
import ctypes
import math
import time
from pathlib import Path

import numpy as np
import pytest

from wt_soundboard import screen
from wt_soundboard.ui import draw

from _aides_core import _scene


# ------------------------------------------------------------------ images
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



# ------------------------------------------------------------------ photo de l'écran (ScreenGrabber)
class _FakeScreens:
    """Les écrans vus par mss : une liste qu'on peut changer (résolution changée, écran débranché).
    Chaque ``FakeSct`` lit la liste à sa première demande et la garde, comme mss."""

    def __init__(self, *sizes):
        self.sizes = list(sizes)
        self.grabs: list[dict] = []
        self.context = "session"  # réglage d'échelle du fil (voir full_resolution)
        self.seen: list[tuple[str, str]] = []
        self.broken = False

    def open(self):
        if self.broken:
            raise RuntimeError("écran en cours de changement")
        self.seen.append(("ouverture", self.context))
        return _FakeSct(self)


class _FakeSct:
    def __init__(self, screens):
        self.screens = screens
        self._monitors = None

    @property
    def monitors(self):
        if self._monitors is None:
            self.screens.seen.append(("liste", self.screens.context))
            whole = {"left": 0, "top": 0, "width": sum(w for w, _ in self.screens.sizes),
                     "height": max((h for _, h in self.screens.sizes), default=0)}
            left, mons = 0, [whole]
            for w, h in self.screens.sizes:
                mons.append({"left": left, "top": 0, "width": w, "height": h})
                left += w
            self._monitors = mons
        return self._monitors

    def grab(self, area):
        self.screens.grabs.append(dict(area))
        self.screens.seen.append(("photo", self.screens.context))
        ys, xs = np.mgrid[area["top"]:area["top"] + area["height"],
                          area["left"]:area["left"] + area["width"]]
        return np.dstack([xs % 251, ys % 241, (xs + ys) % 239, np.full_like(xs, 255)]).astype(np.uint8)

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


@pytest.fixture
def fake_screens(monkeypatch):
    screens = _FakeScreens((1920, 1080))
    monkeypatch.setattr(screen, "mss", object())  # (mss « installé »)
    monkeypatch.setattr(screen, "_open_mss", screens.open)
    return screens


def test_missing_screen_falls_back_to_the_main_one_and_says_so(fake_screens):
    """Écran n° 2 choisi puis débranché : la photo se fait sur l'écran principal, et le moteur
    peut le savoir (``used_index``) pour le dire au joueur."""
    fake_screens.sizes = [(1920, 1080), (1280, 1024)]
    two = screen.ScreenGrabber(2)
    assert (two.requested_index, two.used_index, two.size) == (2, 2, (1280, 1024))
    fake_screens.sizes = [(1920, 1080)]
    gone = screen.ScreenGrabber(2)
    assert (gone.requested_index, gone.used_index, gone.size) == (2, 1, (1920, 1080))
    assert screen.ScreenGrabber(1).used_index == 1


def test_current_size_sees_a_new_resolution(fake_screens):
    """Le jeu passe l'écran en 1280×720 après l'ouverture de l'appli : la photo déjà prête garde
    l'ancienne taille (mss la garde), ``current_size`` voit la nouvelle."""
    grabber = screen.ScreenGrabber(1)
    assert grabber.size == screen.current_size(1) == (1920, 1080)
    fake_screens.sizes = [(1280, 720)]
    assert grabber.size == (1920, 1080)  # (c'est pour ça qu'il faut demander à neuf)
    assert screen.current_size(1) == (1280, 720)
    assert screen.current_size(2) == (1280, 720)  # écran absent : le principal, comme la photo
    assert screen.ScreenGrabber(1).size == (1280, 720)
    fake_screens.broken = True
    assert screen.current_size(1) is None  # jamais d'erreur : « je ne sais pas »


def test_grab_parts_takes_one_photo_and_copies_only_the_zones(fake_screens):
    """Deux modèles d'image dans deux coins : une seule photo, mais seules les deux petites zones
    sont copiées (avant, tout le rectangle qui les englobe l'était, presque tout l'écran)."""
    grabber = screen.ScreenGrabber(1)
    boxes = [(20, 20, 150, 60), (1600, 760, 300, 300)]
    parts = grabber.grab_parts(boxes)
    assert len(fake_screens.grabs) == 1
    assert fake_screens.grabs[0] == {"left": 20, "top": 20, "width": 1880, "height": 1040}
    whole = grabber.grab(screen.union_box(boxes))
    for (x, y, w, h), part in zip(boxes, parts):
        assert part.shape == (h, w, 3) and part.dtype == np.uint8 and part.flags.c_contiguous
        assert np.array_equal(part, whole[y - 20:y - 20 + h, x - 20:x - 20 + w])
    assert not np.shares_memory(parts[0], parts[1])
    assert grabber.grab_parts([]) == []


def test_full_resolution_photo_sets_the_thread_then_puts_it_back(fake_screens, monkeypatch):
    """Photo en vraie taille (mesure sur la carte, écran à une autre échelle) : le fil passe en
    « par écran » pour ouvrir mss, lire les écrans et prendre la photo, puis revient à son réglage."""
    calls = []
    per_monitor = ctypes.c_void_p(-4).value  # (vu sans signe par ctypes)

    handles = {"session": 0x1234, "par écran": 0x5678}  # réglage du fil -> son numéro Windows
    names = {0x1234: "session", 0x5678: "par écran", per_monitor: "par écran"}

    def setter(context):
        calls.append(context.value)
        old = fake_screens.context
        fake_screens.context = names[context.value]
        return handles[old]

    monkeypatch.setattr(screen, "_thread_dpi_setter", lambda: setter)
    normal = screen.ScreenGrabber(1)
    normal.grab((0, 0, 10, 10))
    assert calls == [] and normal.full_resolution is False
    assert set(context for _, context in fake_screens.seen) == {"session"}

    fake_screens.seen.clear()
    full = screen.ScreenGrabber(1, full_resolution=True)
    assert full.full_resolution is True and fake_screens.context == "session"
    full.grab((0, 0, 10, 10))
    full.grab_parts([(0, 0, 5, 5)])
    assert fake_screens.context == "session"  # le fil est remis comme avant après chaque photo
    assert [what for what, _ in fake_screens.seen] == ["ouverture", "liste", "photo", "photo"]
    assert set(context for _, context in fake_screens.seen) == {"par écran"}
    assert calls[-4:] == [per_monitor, 0x1234] * 2  # (les deux photos)
    with screen.full_resolution() as applied:
        assert applied is True and fake_screens.context == "par écran"
    assert screen.current_size(1, full_resolution=True) == (1920, 1080)
    assert fake_screens.context == "session"

    # Windows trop ancien (la fonction manque ou refuse) : photo normale, sans erreur
    monkeypatch.setattr(screen, "_thread_dpi_setter", lambda: None)
    assert screen.ScreenGrabber(1, full_resolution=True).full_resolution is False
    monkeypatch.setattr(screen, "_thread_dpi_setter", lambda: lambda context: 0)
    with screen.full_resolution() as applied:
        assert applied is False


def test_full_resolution_does_nothing_outside_windows(monkeypatch):
    monkeypatch.setattr(screen.sys, "platform", "linux")
    assert screen._thread_dpi_setter() is None  # noqa: SLF001
    with screen.full_resolution() as applied:
        assert applied is False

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
    # (« off » n'est plus l'anneau vide d'OpenCV mais un petit rond gris plein, depuis la 2.3.0 :
    # tests/test_ui_flags.py le vérifie)
    for kind in ("ok", "warn"):
        diff = gap(flags._status(kind, 18), f"status_{kind}")  # noqa: SLF001
        assert diff.mean() < 0.8 and diff.max() <= 40, (kind, diff.mean(), diff.max())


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


# ------------------------------------------------------------------ « Enregistrer ma voix »
def _flat(text: str) -> str:
    return " ".join(str(text).split())


def test_the_mic_settings_of_windows_are_named_the_same_everywhere():
    """« Je n'ai rien entendu » et « Ton micro ne s'ouvre pas » montrent le même menu de Windows
    (« Microphone », pas « Micro » ; « Confidentialité et sécurité » sous Windows 11)."""
    pytest.importorskip("tkinter")
    from wt_soundboard import audio
    from wt_soundboard.ui.dialogs import record

    for text in (audio.MIC_BLOCKED_TEXT, record.MUTED):
        assert "Confidentialité et sécurité" in _flat(text), text
        assert "Microphone" in _flat(text), text
    assert "Micro)" not in _flat(record.MUTED)


def _tk_app(tmp_path):
    """L'appli entière, sans réseau ni écoute (fenêtres « Enregistrer ma voix » et suivantes)."""
    tk = pytest.importorskip("tkinter")
    pytest.importorskip("sv_ttk")
    try:
        tk.Tk().destroy()
    except tk.TclError:
        pytest.skip("pas d'écran")
    from wt_soundboard.ui import app as app_mod

    app = app_mod.App(tmp_path, network=False, listen=False, strict_threads=True)
    app.geometry("+0+0")
    return app


def _spin(app, seconds: float = 0.2, until=None) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end and not (until is not None and until()):
        app.update()
        time.sleep(0.005)


@pytest.fixture
def tk_app(tmp_path):
    app = _tk_app(tmp_path)
    _spin(app, 0.15)
    yield app
    from wt_soundboard.ui import widgets

    widgets.Dialog.auto = None
    _spin(app, 60, until=lambda: not app._bg_threads)  # noqa: SLF001 - fils de fond du démarrage
    errors, violations = list(app.errors), list(app.thread_violations)
    app.close()
    assert app.live_threads() == [] and errors == [] and violations == []


def _open_recorder(app):
    dlg = app.open_recorder(event="reload")
    _spin(app, 8, until=lambda: dlg.state in ("idle", "nomic") and not dlg._monitor_busy)  # noqa: SLF001
    assert dlg.state in ("idle", "nomic")
    return dlg


def test_recorder_shrinks_on_a_small_screen(tk_app, monkeypatch):
    """Portable de 768 px de haut avec l'interface agrandie : la fenêtre était plus haute que
    l'écran (mesuré sous Windows : 812 px pour 720 utiles) et « Annuler » passait sous la barre
    des tâches. Elle se fait plus basse : moins de marges et un rond plus petit, puis sans la
    phrase d'explication si ça ne suffit pas."""
    from wt_soundboard.ui import theme
    from wt_soundboard.ui.dialogs import record

    normal = _open_recorder(tk_app)
    assert normal.compact is False and normal.intro_label.winfo_ismapped()
    full = normal.winfo_reqheight()
    normal.close(None)
    margin = theme.px(record.SCREEN_MARGIN)

    small = full + margin - theme.px(40)  # il manque un peu de place
    monkeypatch.setattr(record.RecorderDialog, "winfo_screenheight", lambda self: small)
    dlg = _open_recorder(tk_app)
    assert dlg.compact is True
    assert dlg.winfo_reqheight() + margin <= small
    assert dlg.intro_label.winfo_ismapped()  # la phrase du haut reste : assez de place sans elle
    assert dlg.cancel_button.winfo_ismapped() and dlg.button.winfo_ismapped()
    assert int(dlg.button.cget("height")) == theme.px(record.COMPACT_BUTTON_SIZE)
    dlg.close(None)

    tiny = full + margin - theme.px(140)  # il en manque beaucoup
    monkeypatch.setattr(record.RecorderDialog, "winfo_screenheight", lambda self: tiny)
    dlg = _open_recorder(tk_app)
    assert dlg.compact is True and not dlg.intro_label.winfo_ismapped()
    assert dlg.winfo_reqheight() + margin <= tiny
    assert dlg.cancel_button.winfo_ismapped() and dlg.status.winfo_exists()
    dlg.close(None)
