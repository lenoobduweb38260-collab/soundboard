"""Capture d'écran et reconnaissance d'images (modèles calibrés)."""

from __future__ import annotations

import base64
import ctypes
import io
import struct
import sys
import zlib
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

import numpy as np

try:
    import mss
except ImportError:  # pragma: no cover
    mss = None


def _open_mss():
    """``mss.MSS()`` (mss 10+) ; ``mss.mss()`` pour les versions plus anciennes."""
    maker = getattr(mss, "MSS", None) or mss.mss
    return maker()


def _pick_monitor(monitors: list, monitor_index: int) -> int:
    """Numéro d'écran vraiment pris : celui demandé s'il existe, sinon l'écran principal (1),
    ou l'ensemble des écrans (0) si mss n'en voit aucun."""
    if 1 <= monitor_index < len(monitors):
        return monitor_index
    return 1 if len(monitors) > 1 else 0


# ---------------------------------------------------------------- photo en vraie taille (Windows)
_PER_MONITOR_V2 = -4  # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2


def _thread_dpi_setter():
    """``SetThreadDpiAwarenessContext`` de Windows (10 version 1607 et plus), ou None."""
    if sys.platform != "win32":
        return None
    try:
        user32 = ctypes.WinDLL("user32")  # à part : ne change pas les réglages des autres modules
        setter = user32.SetThreadDpiAwarenessContext
    except (AttributeError, OSError):  # Windows trop ancien
        return None
    setter.restype = ctypes.c_void_p
    setter.argtypes = [ctypes.c_void_p]
    return setter


@contextmanager
def full_resolution(wanted: bool = True) -> Iterator[bool]:
    """Le temps du bloc, dans ce fil seulement : Windows donne les vraies tailles des écrans.

    L'appli est réglée sur l'échelle de l'écran principal à l'ouverture de la session. Sur un
    écran à une autre échelle (deuxième écran, échelle changée sans se déconnecter), Windows lui
    donne sinon une photo réduite. Rend True si c'est appliqué ; False hors de Windows, sur un
    Windows trop ancien, ou avec ``wanted=False``. L'ancien réglage du fil est toujours remis.
    """
    setter = _thread_dpi_setter() if wanted else None
    old = None
    if setter is not None:
        try:
            old = setter(ctypes.c_void_p(_PER_MONITOR_V2))
        except OSError:
            old = None
    try:
        yield bool(old)
    finally:
        if old:
            try:
                setter(ctypes.c_void_p(old))
            except OSError:  # pragma: no cover - rien d'autre à faire
                pass


_full_resolution = full_resolution  # (le nom est repris par un argument plus bas)


class ScreenGrabber:
    """Capture rapide d'un écran avec mss. À utiliser dans un seul thread.

    ``monitor_index`` : écran demandé (1 = principal). S'il n'existe pas (deuxième écran
    débranché), l'écran principal est pris : ``used_index`` dit celui qui l'a été.
    ``full_resolution`` : photo en vraie taille même sur un écran à une autre échelle que la
    session (voir ``full_resolution()``) ; les tailles sont alors celles de cette photo.
    """

    def __init__(self, monitor_index: int = 1, *, full_resolution: bool = False):
        if mss is None:
            raise RuntimeError("mss n'est pas installé")
        self._full = bool(full_resolution)
        with self._dpi() as applied:
            self.full_resolution = applied  # vrai seulement si Windows l'a accepté
            self._sct = _open_mss()
            self.set_monitor(monitor_index)

    def _dpi(self):
        return _full_resolution(self._full)

    def set_monitor(self, monitor_index: int) -> None:
        with self._dpi():
            monitors = self._sct.monitors
        self.requested_index = int(monitor_index)
        self.used_index = _pick_monitor(monitors, int(monitor_index))
        self.monitor = monitors[self.used_index]

    @property
    def size(self) -> tuple[int, int]:
        return self.monitor["width"], self.monitor["height"]

    def _grab_raw(self, box: tuple[int, int, int, int] | None) -> np.ndarray:
        """Pixels BGRA de l'écran entier ou de ``box`` = (x, y, w, h), sans copie."""
        if box is None:
            area = self.monitor
        else:
            x, y, w, h = box
            area = {"left": self.monitor["left"] + x, "top": self.monitor["top"] + y,
                    "width": w, "height": h}
        with self._dpi():
            shot = self._sct.grab(area)
        return np.asarray(shot)

    def grab(self, box: tuple[int, int, int, int] | None = None) -> np.ndarray:
        """Renvoie une image BGR de l'écran entier, ou de ``box`` = (x, y, w, h)."""
        return self._grab_raw(box)[:, :, :3].copy()

    def grab_parts(self, boxes: list[tuple[int, int, int, int]]) -> list[np.ndarray]:
        """Images BGR de plusieurs zones (x, y, w, h), prises d'une seule photo.

        La photo couvre le rectangle qui englobe toutes les zones, mais seules les zones sont
        copiées : deux modèles d'image dans deux coins ne font plus copier tout l'écran.
        """
        union = union_box(list(boxes))
        if union is None:
            return []
        raw = self._grab_raw(union)
        ux, uy = union[0], union[1]
        return [np.ascontiguousarray(raw[y - uy:y - uy + h, x - ux:x - ux + w, :3])
                for x, y, w, h in boxes]

    def close(self) -> None:
        self._sct.close()


def monitor_count() -> int:
    if mss is None:
        return 0
    with _open_mss() as sct:
        return len(sct.monitors) - 1


def current_size(monitor_index: int = 1, *, full_resolution: bool = False) -> tuple[int, int] | None:
    """Taille actuelle de l'écran ``monitor_index`` (le principal s'il n'existe plus), lue à neuf.

    Un ``ScreenGrabber`` garde la taille de sa création : si le jeu change la résolution ensuite
    (plein écran à une autre taille que le bureau), comparer ``grabber.size`` à ceci dit qu'il
    faut en créer un nouveau. None si l'écran ne se lit pas (mss absent ou en panne).
    """
    if mss is None:
        return None
    try:
        with _full_resolution(full_resolution):
            with _open_mss() as sct:
                monitors = sct.monitors
                monitor = monitors[_pick_monitor(monitors, int(monitor_index))]
                return int(monitor["width"]), int(monitor["height"])
    except Exception:  # noqa: BLE001 - mss lève des erreurs variées (écran en cours de changement)
        return None


def take_screenshot(monitor_index: int = 1) -> np.ndarray:
    grabber = ScreenGrabber(monitor_index)
    try:
        return grabber.grab()
    finally:
        grabber.close()


# ---------------------------------------------------------------- géométrie
def rel_to_abs(region: list[float], size: tuple[int, int]) -> tuple[int, int, int, int]:
    w, h = size
    x, y, rw, rh = region
    return (int(round(x * w)), int(round(y * h)),
            max(1, int(round(rw * w))), max(1, int(round(rh * h))))


def abs_to_rel(box: tuple[int, int, int, int], size: tuple[int, int]) -> list[float]:
    w, h = size
    x, y, bw, bh = box
    return [x / w, y / h, bw / w, bh / h]


def search_box(region: list[float], size: tuple[int, int], margin: float = 0.25,
               min_margin: int = 6) -> tuple[int, int, int, int]:
    """Zone de recherche = zone calibrée agrandie (tolère de petits décalages)."""
    x, y, w, h = rel_to_abs(region, size)
    mx = max(min_margin, int(w * margin))
    my = max(min_margin, int(h * margin))
    x0, y0 = max(0, x - mx), max(0, y - my)
    x1, y1 = min(size[0], x + w + mx), min(size[1], y + h + my)
    return x0, y0, max(1, x1 - x0), max(1, y1 - y0)


def union_box(boxes: list[tuple[int, int, int, int]]) -> tuple[int, int, int, int] | None:
    if not boxes:
        return None
    x0 = min(b[0] for b in boxes)
    y0 = min(b[1] for b in boxes)
    x1 = max(b[0] + b[2] for b in boxes)
    y1 = max(b[1] + b[3] for b in boxes)
    return x0, y0, x1 - x0, y1 - y0


# ---------------------------------------------------------------- changer la taille d'une image
_EPS = float(np.finfo(np.float64).eps)  # plus petit écart entre deux nombres proches de 1


def _neighbours(src: int, dst: int, area: bool, edge: bool) -> tuple:
    """Pour passer de ``src`` à ``dst`` pixels en mélangeant deux voisins : pour chaque pixel
    d'arrivée, (premier voisin, second voisin, part du second, de 0 à 1).

    Calculé comme le faisait OpenCV (nombres en simple précision) : on retrouve les mêmes pixels.
    """
    grow = dst / src
    step = 1.0 / grow
    target = np.arange(dst)
    if area:  # « area » alors que ce côté grandit
        first = np.floor(target * step).astype(np.intp)
        part = ((target + 1) - (first + 1) * grow).astype(np.float32)
        part = np.where(part <= 0, np.float32(0), part - np.floor(part))
    else:
        where = ((target + 0.5) * step - 0.5).astype(np.float32)
        first = np.floor(where).astype(np.intp)
        part = where - first.astype(np.float32)
    if edge:  # en largeur, au bord de l'image, un seul pixel compte
        part = np.where((first < 0) | (first >= src - 1), np.float32(0), part)
    return np.clip(first, 0, src - 1), np.clip(first + 1, 0, src - 1), part.astype(np.float32)


def _covered(src: int, dst: int) -> tuple[np.ndarray, np.ndarray]:
    """Pour réduire de ``src`` à ``dst`` pixels : les pixels d'origine que recouvre chaque pixel
    d'arrivée, et la part de chacun (une ligne par pixel d'arrivée ; chaque ligne fait 1)."""
    step = 1.0 / (dst / src)
    start = np.arange(dst) * step
    end = start + step
    cell = np.minimum(step, src - start)
    index = np.floor(start).astype(np.intp)[:, None] + np.arange(int(np.ceil(step)) + 1)
    part = np.minimum(end[:, None], index + 1.0) - np.maximum(start[:, None], index)
    part = np.where((part > 1e-3) & (index < src), part, 0.0)  # (les miettes ne comptent pas)
    return np.minimum(index, src - 1), (part / cell[:, None]).astype(np.float32)


def _weighted(image: np.ndarray, axis: int, index: np.ndarray, part: np.ndarray) -> np.ndarray:
    """Somme pondérée de pixels le long d'un axe (en simple précision, comme OpenCV)."""
    shape = [1] * image.ndim
    shape[axis] = len(index)
    out = np.zeros(image.shape[:axis] + (len(index),) + image.shape[axis + 1:], np.float32)
    for k in range(index.shape[1]):
        out += np.take(image, index[:, k], axis=axis) * part[:, k].reshape(shape)
    return out


def resize(image: np.ndarray, size: tuple[int, int], how: str = "area") -> np.ndarray:
    """Image ramenée à ``size`` = (largeur, hauteur).

    ``how`` : "area" (chaque pixel est la moyenne de ceux qu'il recouvre : pour réduire) ou
    "linear" (mélange des deux pixels voisins : pour agrandir). Les pixels sont ceux que donnait
    OpenCV (INTER_AREA, INTER_LINEAR), utilisé avant : un modèle remis à l'échelle garde ses scores.
    """
    if how not in ("area", "linear"):
        raise ValueError(f"manière de redimensionner inconnue : {how!r}")
    image = np.asarray(image)
    w, h = int(size[0]), int(size[1])
    sh, sw = image.shape[:2]
    if (sw, sh) == (w, h):
        return image.copy()
    gray = image.ndim == 2
    if gray:
        image = image[:, :, None]
    whole = image.dtype.kind in "iu"
    if (how == "area" and w <= sw and h <= sh) or (sw, sh) == (2 * w, 2 * h):
        # (moitié de la taille : OpenCV faisait la moyenne des blocs même en "linear")
        step_x, step_y = 1.0 / (w / sw), 1.0 / (h / sh)
        fx, fy = int(round(step_x)), int(round(step_y))
        if abs(step_x - fx) < _EPS and abs(step_y - fy) < _EPS:
            # réduction par un nombre entier : moyenne de chaque bloc
            blocks = image[:h * fy, :w * fx].reshape(h, fy, w, fx, -1)
            if whole:
                total = blocks.sum(axis=(1, 3), dtype=np.int64)
                out = (total + 2) >> 2 if fx == fy == 2 else np.rint(
                    total.astype(np.float32) * np.float32(1.0 / (fx * fy)))
            else:
                out = blocks.mean(axis=(1, 3))
        else:
            out = _weighted(_weighted(image, 1, *_covered(sw, w)), 0, *_covered(sh, h))
            if whole:
                out = np.rint(out)
    else:  # "linear", ou "area" avec un côté qui grandit : deux voisins mélangés
        x1, x2, fx = _neighbours(sw, w, how == "area", edge=True)
        y1, y2, fy = _neighbours(sh, h, how == "area", edge=False)
        fx, fy = fx[None, :, None], fy[:, None, None]
        if image.dtype == np.uint8:  # en entiers (poids sur 2048), avec les arrondis d'OpenCV
            a1, a2 = (np.rint(part * 2048).astype(np.int32) for part in (1 - fx, fx))
            b1, b2 = (np.rint(part * 2048).astype(np.int32) for part in (1 - fy, fy))
            wide = image.astype(np.int32)
            rows = wide[:, x1] * a1 + wide[:, x2] * a2
            out = (((b1 * (rows[y1] >> 4)) >> 16) + ((b2 * (rows[y2] >> 4)) >> 16) + 2) >> 2
        else:
            rows = image[:, x1] * (1 - fx) + image[:, x2] * fx
            out = rows[y1] * (1 - fy) + rows[y2] * fy
            if whole:
                out = np.rint(out)
    if whole:
        info = np.iinfo(image.dtype)
        out = np.clip(out, info.min, info.max)
    out = out.astype(image.dtype)
    return out[:, :, 0] if gray else out


# ---------------------------------------------------------------- comparaison
FLAT = 4.0  # écart-type (sur 255) sous lequel un modèle est « uni »
TIE = 1e-9  # corrélations plus proches que ça : à égalité (le calcul est juste à 1e-12 près)
_EPS32 = float(np.finfo(np.float32).eps)  # plus petit écart autour de 1, en simple précision


def _fast_size(n: int) -> int:
    """Plus petite taille >= ``n`` que la transformée de Fourier calcule vite (2, 3 et 5 seulement)."""
    while True:
        rest = n
        for factor in (2, 3, 5):
            while rest % factor == 0:
                rest //= factor
        if rest == 1:
            return n
        n += 1


def _planes(image: np.ndarray) -> np.ndarray:
    """(hauteur, largeur[, couleurs]) -> (couleurs, hauteur, largeur), en nombres précis."""
    image = np.asarray(image)
    if image.ndim == 2:
        image = image[:, :, None]
    return np.ascontiguousarray(np.moveaxis(image, 2, 0), dtype=np.float64)


def _products(hay: np.ndarray, tpl: np.ndarray) -> np.ndarray:
    """Pour chaque position du modèle dans la zone : la somme des produits pixel par pixel, toutes
    couleurs ensemble. Calculée d'un coup par transformée de Fourier (c'est ce qui va vite)."""
    from numpy import fft  # chargé au premier calcul seulement

    (hh, hw), (th, tw) = hay.shape[1:], tpl.shape[1:]
    size = (_fast_size(hh), _fast_size(hw))
    total = 0.0
    for hay_plane, tpl_plane in zip(hay, tpl):  # une couleur à la fois : plus rapide qu'en bloc
        total = total + fft.rfft2(hay_plane, size) * np.conj(fft.rfft2(tpl_plane, size))
    return fft.irfft2(total, size)[:hh - th + 1, :hw - tw + 1]


def _window_sums(planes: np.ndarray, th: int, tw: int) -> np.ndarray:
    """Somme des pixels de chaque fenêtre ``th`` × ``tw``, pour chaque plan, par sommes cumulées
    (``planes`` sert de brouillon : il est modifié)."""
    np.cumsum(planes, axis=2, out=planes)
    band = planes[:, :, tw - 1:].copy()
    band[:, :, 1:] -= planes[:, :, :-tw]
    cols = np.cumsum(band, axis=1)
    sums = cols[:, th - 1:].astype(np.float64)
    sums[:, 1:] -= cols[:, :-th]
    return sums


def match_score(haystack: np.ndarray, template: np.ndarray) -> float:
    """Score de 0 à 1 : à quel point ``template`` est présent dans ``haystack``."""
    if haystack is None or template is None or haystack.size == 0 or template.size == 0:
        return 0.0
    th, tw = template.shape[:2]
    hh, hw = haystack.shape[:2]
    if hh < th or hw < tw:  # zone trop petite : on réduit le modèle
        scale = min(hh / th, hw / tw)
        template = resize(template, (max(1, int(tw * scale)), max(1, int(th * scale))), "area")
    hay, tpl = _planes(haystack), _planes(template)
    if len(hay) != len(tpl):
        raise ValueError("la zone et le modèle n'ont pas le même nombre de couleurs")
    th, tw = tpl.shape[1:]
    area = th * tw
    mean = tpl.mean(axis=(1, 2))
    tpl = tpl - mean[:, None, None]
    spread = np.einsum("chw,chw->c", tpl, tpl)  # par couleur : somme des carrés des écarts
    if np.sqrt(spread.max() / area) < FLAT:
        # modèle quasi uniforme : la corrélation n'a pas de sens, on compare les couleurs
        gap = hay - mean[:, None, None]
        res = _window_sums(np.einsum("chw,chw->hw", gap, gap)[None], th, tw)[0] + spread.sum()
        if spread.any():
            res = res - 2.0 * _products(hay, tpl)
        min_val = max(0.0, float(res.min())) / tpl.size  # erreur quadratique moyenne par pixel
        return float(max(0.0, 1.0 - np.sqrt(min_val) / 128.0))
    # corrélation (de -1 à 1) à chaque position : le calcul de TM_CCOEFF_NORMED d'OpenCV
    num = _products(hay, tpl)
    # sommes par fenêtre des pixels (par couleur) et de leurs carrés (dernier plan) ; en entiers
    # quand les pixels sont entiers (cas normal) : exact et plus rapide
    whole = np.asarray(haystack).dtype.kind in "biu"
    stack = np.empty((len(hay) + 1,) + hay.shape[1:], np.int64 if whole else np.float64)
    stack[:-1] = hay
    np.einsum("chw,chw->hw", stack[:-1], stack[:-1], out=stack[-1])
    sums = _window_sums(stack, th, tw)
    squares = sums[-1]
    wave = np.maximum(squares - (sums[:-1] ** 2).sum(axis=0) / area, 0.0)
    den = np.sqrt(wave * spread.sum())
    den[wave <= np.minimum(0.5, 10 * _EPS32 * squares)] = 0.0  # fenêtre unie : rien à comparer
    size = np.abs(num)
    with np.errstate(divide="ignore", invalid="ignore"):
        res = np.where(size < den, num / den, np.where(size < den * 1.125, np.sign(num), 0.0))
    # meilleure place ; à égalité (au calcul près), la première en lisant ligne par ligne,
    # comme OpenCV : la vérification de couleur ci-dessous se fait au même endroit
    top = float(res.max())
    by, bx = np.unravel_index(int(np.argmax(res >= top - TIE)), res.shape)
    best = float(res[by, bx])
    # la corrélation ignore la luminosité : on vérifie aussi la couleur moyenne
    # (ex. icône d'obus normale vs grisée pendant le rechargement)
    mean_diff = np.abs(sums[:-1, by, bx] / area - mean).max()
    colour = max(0.0, 1.0 - float(mean_diff) / 128.0)
    return float(max(0.0, min(1.0, best * colour)))


def scale_template(template: np.ndarray, ref_size: list[int] | tuple[int, int],
                   size: tuple[int, int]) -> np.ndarray:
    """Adapte le modèle si la résolution a changé depuis la calibration."""
    sx = size[0] / ref_size[0]
    sy = size[1] / ref_size[1]
    if abs(sx - 1) < 0.01 and abs(sy - 1) < 0.01:
        return template
    h, w = template.shape[:2]
    return resize(template, (max(1, int(round(w * sx))), max(1, int(round(h * sy)))),
                  "area" if sx < 1 else "linear")


# ---------------------------------------------------------------- fichiers PNG
_PNG_KINDS = {1: 0, 3: 2, 4: 6}  # nombre de couleurs -> genre d'image PNG (gris, RGB, RGBA)


def png_bytes(image: np.ndarray) -> bytes:
    """Image uint8 (grise, BGR ou BGRA) -> octets d'un fichier PNG.

    Écrit à la main avec zlib (le format est simple) : rien d'autre à charger au démarrage de
    l'appli, où chaque drapeau passe par ici.
    """
    array = np.asarray(image)
    if array.ndim == 2:
        array = array[:, :, None]
    if (array.dtype != np.uint8 or array.ndim != 3 or array.shape[2] not in _PNG_KINDS
            or array.size == 0):
        raise ValueError("Encodage PNG impossible")
    height, width, colours = array.shape
    if colours >= 3:  # BGR(A) -> RGB(A)
        array = array[:, :, [2, 1, 0, 3][:colours]]
    rows = np.zeros((height, 1 + width * colours), np.uint8)  # un octet « filtre » (0) par ligne
    rows[:, 1:] = array.reshape(height, -1)

    def chunk(name: bytes, body: bytes) -> bytes:
        return (struct.pack(">I", len(body)) + name + body
                + struct.pack(">I", zlib.crc32(name + body)))

    head = struct.pack(">IIBBBBB", width, height, 8, _PNG_KINDS[colours], 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head)
            + chunk(b"IDAT", zlib.compress(rows.tobytes(), 1)) + chunk(b"IEND", b""))


def load_image(path: Path) -> np.ndarray | None:
    """Image du fichier en tableau BGR (uint8) ; None si le fichier manque ou ne se lit pas."""
    path = Path(path)
    data = path.read_bytes() if path.exists() else b""
    if not data:
        return None
    from PIL import Image  # chargé seulement s'il y a un modèle d'image à lire

    try:
        with Image.open(io.BytesIO(data)) as picture:
            if picture.mode.startswith("I"):  # 16 bits par pixel : on garde les 8 bits de poids fort
                deep = np.asarray(picture).astype(np.int64)
                rgb = np.dstack([np.clip(deep >> 8, 0, 255).astype(np.uint8)] * 3)
            else:
                rgb = np.asarray(picture.convert("RGB"))
    except Exception:  # noqa: BLE001 - fichier abîmé, ou qui n'est pas une image
        return None
    return np.ascontiguousarray(rgb[:, :, ::-1])


def save_image(path: Path, image: np.ndarray) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png_bytes(image))


def to_png_base64(image: np.ndarray) -> str:
    """Image BGR -> PNG base64 (utilisable par tkinter.PhotoImage)."""
    return base64.b64encode(png_bytes(image)).decode("ascii")
