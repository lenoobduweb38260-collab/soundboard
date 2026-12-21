"""Capture d'écran et reconnaissance d'images (modèles calibrés)."""

from __future__ import annotations

import base64
from pathlib import Path

import cv2
import numpy as np

try:
    import mss
except ImportError:  # pragma: no cover
    mss = None


def _open_mss():
    """``mss.MSS()`` (mss 10+) ; ``mss.mss()`` pour les versions plus anciennes."""
    maker = getattr(mss, "MSS", None) or mss.mss
    return maker()


class ScreenGrabber:
    """Capture rapide d'un écran avec mss. À utiliser dans un seul thread."""

    def __init__(self, monitor_index: int = 1):
        if mss is None:
            raise RuntimeError("mss n'est pas installé")
        self._sct = _open_mss()
        self.set_monitor(monitor_index)

    def set_monitor(self, monitor_index: int) -> None:
        monitors = self._sct.monitors
        if not 1 <= monitor_index < len(monitors):
            monitor_index = 1 if len(monitors) > 1 else 0
        self.monitor = monitors[monitor_index]

    @property
    def size(self) -> tuple[int, int]:
        return self.monitor["width"], self.monitor["height"]

    def grab(self, box: tuple[int, int, int, int] | None = None) -> np.ndarray:
        """Renvoie une image BGR de l'écran entier, ou de ``box`` = (x, y, w, h)."""
        if box is None:
            area = self.monitor
        else:
            x, y, w, h = box
            area = {"left": self.monitor["left"] + x, "top": self.monitor["top"] + y,
                    "width": w, "height": h}
        shot = self._sct.grab(area)
        return np.asarray(shot)[:, :, :3].copy()

    def close(self) -> None:
        self._sct.close()


def monitor_count() -> int:
    if mss is None:
        return 0
    with _open_mss() as sct:
        return len(sct.monitors) - 1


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


# ---------------------------------------------------------------- comparaison
def match_score(haystack: np.ndarray, template: np.ndarray) -> float:
    """Score de 0 à 1 : à quel point ``template`` est présent dans ``haystack``."""
    if haystack is None or template is None or haystack.size == 0 or template.size == 0:
        return 0.0
    th, tw = template.shape[:2]
    hh, hw = haystack.shape[:2]
    if hh < th or hw < tw:  # zone trop petite : on réduit le modèle
        scale = min(hh / th, hw / tw)
        template = cv2.resize(template, (max(1, int(tw * scale)), max(1, int(th * scale))),
                              interpolation=cv2.INTER_AREA)
    hay = haystack.astype(np.float32)
    tpl = template.astype(np.float32)
    if tpl.ndim == 2:
        hay = hay[:, :, None] if hay.ndim == 2 else hay
        tpl = tpl[:, :, None]
    flat = float(tpl.reshape(-1, tpl.shape[2]).std(axis=0).max()) < 4.0
    if flat:
        # modèle quasi uniforme : la corrélation n'a pas de sens, on compare les couleurs
        res = cv2.matchTemplate(hay, tpl, cv2.TM_SQDIFF)
        min_val = float(res.min()) / tpl.size  # erreur quadratique moyenne par pixel
        return float(max(0.0, 1.0 - np.sqrt(min_val) / 128.0))
    res = cv2.matchTemplate(hay, tpl, cv2.TM_CCOEFF_NORMED)
    res = np.nan_to_num(res, nan=0.0, posinf=0.0, neginf=0.0)
    _, best, _, (bx, by) = cv2.minMaxLoc(res)
    # la corrélation ignore la luminosité : on vérifie aussi la couleur moyenne
    # (ex. icône d'obus normale vs grisée pendant le rechargement)
    th, tw = tpl.shape[:2]
    patch = hay[by:by + th, bx:bx + tw]
    mean_diff = np.abs(patch.reshape(-1, tpl.shape[2]).mean(axis=0)
                       - tpl.reshape(-1, tpl.shape[2]).mean(axis=0)).max()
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
    return cv2.resize(template, (max(1, int(round(w * sx))), max(1, int(round(h * sy)))),
                      interpolation=cv2.INTER_AREA if sx < 1 else cv2.INTER_LINEAR)


def load_image(path: Path) -> np.ndarray | None:
    data = np.fromfile(str(path), dtype=np.uint8) if Path(path).exists() else None
    if data is None or data.size == 0:
        return None
    return cv2.imdecode(data, cv2.IMREAD_COLOR)


def save_image(path: Path, image: np.ndarray) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    ok, buf = cv2.imencode(".png", image)
    if not ok:
        raise RuntimeError("Encodage PNG impossible")
    buf.tofile(str(path))  # gère les chemins avec accents sous Windows


def to_png_base64(image: np.ndarray) -> str:
    """Image BGR -> PNG base64 (utilisable par tkinter.PhotoImage)."""
    ok, buf = cv2.imencode(".png", image)
    if not ok:
        raise RuntimeError("Encodage PNG impossible")
    return base64.b64encode(buf.tobytes()).decode("ascii")
