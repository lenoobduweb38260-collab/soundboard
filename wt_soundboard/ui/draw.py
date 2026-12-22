"""Petits dessins aux bords lisses, posés sur un tableau numpy (image BGR ou masque gris, uint8).

    draw.line(img, (10, 10), (90, 40), (0, 0, 255), 6)     # trait rouge épais de 6, bouts ronds
    draw.disc(img, (50, 50), 20, (255, 255, 255))          # rond plein
    draw.polygon(img, points, couleur) ; draw.ring ; draw.arc ; draw.polyline ; draw.box
    petit = draw.shrink(img, 4)                            # 4 fois plus petit (moyenne par blocs)

Les points sont en pixels, (x, y), et désignent le CENTRE d'un pixel. La couleur est écrite telle
quelle : un triplet pour une image en couleurs (BGR dans cette appli), un nombre pour un masque.

Ces fonctions remplacent les dessins lissés d'OpenCV (``LINE_AA``) que l'appli utilisait avant, et
gardent leurs manies pour que drapeaux et pastilles restent les mêmes : une forme déborde d'environ
0,65 pixel, une épaisseur impaire est dessinée comme l'épaisseur paire au-dessus, un rond est un
peu plus petit que son rayon. Le lissage : chaque pixel est couvert en proportion de sa distance
au bord de la forme.
"""

from __future__ import annotations

import math

import numpy as np

GROW = 0.65  # débord d'une forme lissée, en pixels (mesuré sur OpenCV)
CURVE_GROW = 0.8  # pareil pour un anneau ou un arc (un peu plus épais)
THIN = 0.67  # demi-largeur d'un trait d'épaisseur 1

Point = tuple[float, float]


def _zone(img: np.ndarray, x0: float, y0: float, x1: float, y1: float):
    """Morceau de l'image qui contient la forme : (tranches, xs, ys), ou None s'il est vide."""
    h, w = img.shape[:2]
    xa, xb = max(0, math.floor(x0)), min(w, math.ceil(x1) + 1)
    ya, yb = max(0, math.floor(y0)), min(h, math.ceil(y1) + 1)
    if xa >= xb or ya >= yb:
        return None
    # (simple précision : bien assez pour des pixels, et nettement plus rapide)
    xs = np.arange(xa, xb, dtype=np.float32)[None, :]
    ys = np.arange(ya, yb, dtype=np.float32)[:, None]
    return (slice(ya, yb), slice(xa, xb)), xs, ys


def _cover(distance: np.ndarray, reach: float = GROW) -> np.ndarray:
    """Part couverte de chaque pixel (0 à 1), d'après sa distance à la forme : plein jusqu'à
    ``reach``, puis le bord s'efface sur un pixel."""
    return np.minimum(np.maximum(reach + 0.5 - distance, 0.0), 1.0)


def _paint(img: np.ndarray, where: tuple, cover: np.ndarray, color) -> None:
    """Pose ``color`` sur le morceau ``where`` : en plein là où ``cover`` vaut 1, mélangée à
    l'image là où le pixel n'est couvert qu'en partie."""
    part = img[where]
    full = cover >= 1.0
    rows, cols = np.nonzero((cover > 0.0) & ~full)
    amount = cover[rows, cols]
    # (une couleur à la fois : bien plus rapide pour numpy que les trois ensemble)
    layers = [(part, color)] if part.ndim == 2 else [(part[:, :, i], c) for i, c in enumerate(color)]
    for layer, value in layers:
        layer[full] = value
        old = layer[rows, cols]
        layer[rows, cols] = np.rint(old + (float(value) - old) * amount)


def _far(dx: np.ndarray, dy: np.ndarray) -> np.ndarray:
    """Longueur de chaque écart (dx, dy)."""
    return np.sqrt(dx * dx + dy * dy)  # (plus rapide que np.hypot)


def _half(thickness: int) -> float:
    """Demi-épaisseur dessinée : une épaisseur impaire compte comme la paire au-dessus."""
    return (thickness + (thickness & 1)) / 2


def _round(radius: float) -> float:
    """Rayon dessiné d'un rond : OpenCV traçait un polygone à la place du cercle (4, 12, 20 ou
    72 côtés selon la taille), donc un peu plus petit ; on garde un cercle de même surface."""
    sides = 4 if radius < 3 else 12 if radius < 10 else 20 if radius < 15 else 72
    return radius * math.sqrt(sides * math.sin(2 * math.pi / sides) / (2 * math.pi))


def _sixteenth(points) -> np.ndarray:
    """Points arrondis au seizième de pixel (la précision qu'on donnait à OpenCV)."""
    return np.round(np.asarray(points, np.float64) * 16) / 16


def _box_distance(u: np.ndarray, v: np.ndarray, half_u: float, half_v: float) -> np.ndarray:
    """Distance au bord d'un rectangle centré (négative dedans) ; u, v : coordonnées le long de
    ses deux côtés."""
    du, dv = np.abs(u) - half_u, np.abs(v) - half_v
    return _far(np.maximum(du, 0.0), np.maximum(dv, 0.0)) + np.minimum(np.maximum(du, dv), 0.0)


def _near(xs: np.ndarray, ys: np.ndarray, x: float, y: float, reach: float) -> tuple:
    """Tranches du morceau (xs, ys) qui entourent le point (x, y) à ``reach`` près."""
    left, top = xs[0, 0], ys[0, 0]
    return (slice(max(0, math.floor(y - reach - top)), max(0, math.ceil(y + reach - top) + 1)),
            slice(max(0, math.floor(x - reach - left)), max(0, math.ceil(x + reach - left) + 1)))


def _add_tip(cover: np.ndarray, xs: np.ndarray, ys: np.ndarray, x: float, y: float,
             thickness: int, across: Point | None = None) -> None:
    """Ajoute à ``cover`` le bout rond d'un trait épais, au point (x, y) : calculé seulement
    autour de ce point. ``across`` (bout d'un arc) : direction en travers de la bande, dont le
    bord droit est ajouté aussi."""
    rows, cols = _near(xs, ys, x, y, _half(thickness) + GROW + 1)
    px, py = xs[:, cols] - x, ys[rows] - y
    distance = _far(px, py) - _round(thickness / 2)
    if across is not None:
        ux, uy = across
        distance = np.minimum(distance, _box_distance(px * ux + py * uy, px * uy - py * ux,
                                                      _half(thickness), 0.0))
    part = cover[rows, cols]
    np.maximum(part, _cover(distance), out=part)


def _line_cover(xs: np.ndarray, ys: np.ndarray, a: Point, b: Point, thickness: int) -> np.ndarray:
    """Part couverte par le trait a-b : un rectangle, et un rond à chaque bout."""
    (ax, ay), (bx, by) = a, b
    dx, dy = bx - ax, by - ay
    length = math.hypot(dx, dy)
    px, py = xs - ax, ys - ay
    if thickness <= 1:  # trait fin : tout ce qui est à moins de THIN du segment
        along = np.minimum(np.maximum((px * dx + py * dy) / max(length ** 2, 1e-12), 0.0), 1.0)
        return _cover(_far(px - along * dx, py - along * dy), THIN)
    if length > 0:
        ux, uy = dx / length, dy / length
        cover = _cover(_box_distance(px * ux + py * uy - length / 2,  # le long, depuis le milieu
                                     px * uy - py * ux,  # en travers
                                     length / 2, _half(thickness)))
    else:
        cover = np.zeros((ys.shape[0], xs.shape[1]), np.float32)
    _add_tip(cover, xs, ys, ax, ay, thickness)
    _add_tip(cover, xs, ys, bx, by, thickness)
    return cover


def line(img: np.ndarray, a: Point, b: Point, color, thickness: int = 1) -> None:
    """Trait de ``a`` à ``b``, bouts ronds."""
    polyline(img, [a, b], color, thickness)


def polyline(img: np.ndarray, points, color, thickness: int = 1, closed: bool = False) -> None:
    """Ligne brisée qui passe par ``points`` (refermée si ``closed``), coins et bouts ronds."""
    pts = [(float(x), float(y)) for x, y in _sixteenth(points)]
    reach = _half(thickness) + GROW + 1
    zone = _zone(img, min(p[0] for p in pts) - reach, min(p[1] for p in pts) - reach,
                 max(p[0] for p in pts) + reach, max(p[1] for p in pts) + reach)
    if zone is None:
        return
    where, xs, ys = zone
    cover = None
    for a, b in zip(pts, pts[1:] + pts[:1] if closed else pts[1:]):
        one = _line_cover(xs, ys, a, b, thickness)
        cover = one if cover is None else np.maximum(cover, one, out=cover)
    if cover is not None:
        _paint(img, where, cover, color)


def disc(img: np.ndarray, center: Point, radius: float, color) -> None:
    """Rond plein."""
    reach = _round(radius) + GROW
    zone = _zone(img, center[0] - reach - 1, center[1] - reach - 1,
                 center[0] + reach + 1, center[1] + reach + 1)
    if zone is None:
        return
    where, xs, ys = zone
    _paint(img, where, _cover(_far(xs - center[0], ys - center[1]), reach), color)


def ring(img: np.ndarray, center: Point, radius: float, color, thickness: int) -> None:
    """Cercle (anneau) d'épaisseur ``thickness``, à cheval sur le rayon."""
    arc(img, center, radius, 0, 360, color, thickness)


def arc(img: np.ndarray, center: Point, radius: float, start: float, end: float, color,
        thickness: int) -> None:
    """Arc de cercle de l'angle ``start`` à ``end`` : en degrés, 0 = à droite, dans le sens des
    aiguilles d'une montre (l'axe y de l'image descend). Bouts ronds."""
    cx, cy = float(center[0]), float(center[1])
    thin = thickness <= 1
    half = THIN if thin else _half(thickness) + CURVE_GROW
    zone = _zone(img, cx - radius - half - 1, cy - radius - half - 1,
                 cx + radius + half + 1, cy + radius + half + 1)
    if zone is None:
        return
    where, xs, ys = zone
    dx, dy = xs - cx, ys - cy
    cover = _cover(np.abs(_far(dx, dy) - radius), half)
    if end - start < 360:
        # la bande s'arrête aux deux rayons qui bornent l'arc ; plus loin, il n'y a que les bouts
        (ax, ay), (bx, by) = ((math.cos(math.radians(t)), math.sin(math.radians(t)))
                              for t in (start, end))
        after_start, before_end = ax * dy - ay * dx >= 0, dx * by - dy * bx >= 0
        cover *= after_start & before_end if end - start <= 180 else after_start | before_end
        for ux, uy in ((ax, ay), (bx, by)):
            x, y = cx + radius * ux, cy + radius * uy
            if thin:
                rows, cols = _near(xs, ys, x, y, THIN + 1)
                part = cover[rows, cols]
                np.maximum(part, _cover(_far(xs[:, cols] - x, ys[rows] - y), THIN), out=part)
            else:
                _add_tip(cover, xs, ys, x, y, thickness, across=(ux, uy))
    _paint(img, where, cover, color)


def polygon(img: np.ndarray, points, color) -> None:
    """Polygone plein (comme OpenCV : la hauteur de chaque coin est arrondie au pixel entier)."""
    pts = _sixteenth(points)
    pts[:, 1] = np.floor(pts[:, 1] + 0.5)
    reach = GROW + 1
    zone = _zone(img, pts[:, 0].min() - reach, pts[:, 1].min() - reach,
                 pts[:, 0].max() + reach, pts[:, 1].max() + reach)
    if zone is None:
        return
    where, xs, ys = zone
    # un côté par tranche : tableaux (côtés, lignes, colonnes)
    pts = pts.astype(np.float32)
    side = pts[np.arange(1, len(pts) + 1) % len(pts)] - pts
    ax, ay, dx, dy = (v[:, None, None] for v in (pts[:, 0], pts[:, 1], side[:, 0], side[:, 1]))
    px, py = xs - ax, ys - ay
    along = np.minimum(np.maximum((px * dx + py * dy) / np.maximum(dx * dx + dy * dy, 1e-12), 0.0), 1.0)
    qx, qy = px - along * dx, py - along * dy  # du point le plus proche de chaque côté au pixel
    distance = np.sqrt((qx * qx + qy * qy).min(axis=0))
    # dedans ou dehors : on compte les côtés croisés en partant vers la droite
    crossed = ((py < 0) != (py < dy)) & (px < py * (dx / np.where(dy == 0, 1.0, dy)))
    inside = np.count_nonzero(crossed, axis=0) % 2 == 1
    _paint(img, where, _cover(np.where(inside, -distance, distance)), color)


def box(img: np.ndarray, a: Point, b: Point, color) -> None:
    """Rectangle plein, du coin ``a`` au coin ``b`` (compris)."""
    reach = GROW + 1
    zone = _zone(img, min(a[0], b[0]) - reach, min(a[1], b[1]) - reach,
                 max(a[0], b[0]) + reach, max(a[1], b[1]) + reach)
    if zone is None:
        return
    where, xs, ys = zone
    distance = _box_distance(xs - (a[0] + b[0]) / 2, ys - (a[1] + b[1]) / 2,
                             abs(b[0] - a[0]) / 2, abs(b[1] - a[1]) / 2)
    _paint(img, where, _cover(distance), color)


def shrink(img: np.ndarray, factor: int) -> np.ndarray:
    """Image ``factor`` fois plus petite : chaque pixel est la moyenne d'un bloc de pixels.
    Dessiner en grand puis réduire donne des bords lisses."""
    h, w = img.shape[0] // factor, img.shape[1] // factor
    img = img[:h * factor, :w * factor]
    rows = sum(img[k::factor].astype(np.uint32) for k in range(factor))  # somme de chaque bloc
    total = sum(rows[:, k::factor] for k in range(factor))
    return np.rint(total / float(factor * factor)).astype(np.uint8)
