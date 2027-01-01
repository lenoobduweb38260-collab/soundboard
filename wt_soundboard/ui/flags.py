"""Images dessinées par le code (aucun fichier embarqué) : drapeaux des nations et pastilles d'état.

    flag_image("france", 48, 32, master=widget) -> tk.PhotoImage   ("auto" et "common" existent aussi)
    status_image("ok", 18, master=widget)       -> tk.PhotoImage   (ok, error, warn, pause, info, off, busy)

``flag_image`` et ``status_image`` gardent leurs images en mémoire (par fenêtre principale) :
pas besoin de garder une référence. ``to_photo`` ne garde RIEN : range l'image qu'elle rend dans
un attribut (``self._photo = to_photo(...)``), sinon elle disparaît de l'écran.
"""

from __future__ import annotations

import base64
import functools
import math
import tkinter as tk
from typing import Callable

import numpy as np

from wt_soundboard import screen
from wt_soundboard.ui import draw

SS = 4  # dessin 4 fois plus grand puis réduit : bords lisses
STATUS_KINDS = ("ok", "error", "warn", "pause", "info", "off", "busy")


def _bgr(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.lstrip("#")
    return int(h[4:6], 16), int(h[2:4], 16), int(h[0:2], 16)


def _canvas(w: int, h: int, color: str) -> np.ndarray:
    img = np.empty((h, w, 3), np.uint8)
    img[:] = _bgr(color)
    return img


def _star(cx: float, cy: float, r: float, rot: float = -90.0, points: int = 5,
          inner: float = 0.382) -> np.ndarray:
    pts = []
    for i in range(points * 2):
        radius = r if i % 2 == 0 else r * inner
        a = math.radians(rot + i * 180.0 / points)
        pts.append((cx + radius * math.cos(a), cy + radius * math.sin(a)))
    return np.array(pts)


def _fill(img: np.ndarray, pts: np.ndarray, color: str) -> None:
    draw.polygon(img, pts, _bgr(color))


def _hbands(w: int, h: int, bands: list[str]) -> np.ndarray:
    img = _canvas(w, h, bands[0])
    for i, color in enumerate(bands):
        img[round(i * h / len(bands)):round((i + 1) * h / len(bands))] = _bgr(color)
    return img


def _vbands(w: int, h: int, bands: list[str]) -> np.ndarray:
    img = _canvas(w, h, bands[0])
    for i, color in enumerate(bands):
        img[:, round(i * w / len(bands)):round((i + 1) * w / len(bands))] = _bgr(color)
    return img


# ---------------------------------------------------------------- les drapeaux
def _usa(w: int, h: int) -> np.ndarray:
    img = _hbands(w, h, ["#b22234", "#ffffff"] * 6 + ["#b22234"])
    cw, ch = round(w * 0.44), round(h * 7 / 13)
    img[:ch, :cw] = _bgr("#3c3b6e")
    rows, cols = 4, 5
    for r in range(rows):
        for c in range(cols):
            _fill(img, _star((c + 0.5) * cw / cols, (r + 0.5) * ch / rows, ch * 0.105), "#ffffff")
    return img


def _germany(w: int, h: int) -> np.ndarray:
    return _hbands(w, h, ["#000000", "#dd0000", "#ffce00"])


def _ussr(w: int, h: int) -> np.ndarray:
    img = _canvas(w, h, "#cc0000")
    gold = "#ffd700"
    cx, cy, r = w * 0.24, h * 0.42, h * 0.19
    _fill(img, _star(cx, h * 0.15, h * 0.085), gold)
    t = max(1, round(h * 0.055))
    # faucille : un arc ouvert à gauche, avec son manche
    draw.arc(img, (round(cx), round(cy)), round(r), -80, 130, _bgr(gold), t)
    draw.line(img, (round(cx - r * 0.62), round(cy + r * 0.78)),
              (round(cx - r * 1.0), round(cy + r * 1.15)), _bgr(gold), t)
    # marteau : un manche en travers et une tête
    draw.line(img, (round(cx + r * 0.95), round(cy + r * 1.15)),
              (round(cx - r * 0.55), round(cy - r * 0.45)), _bgr(gold), t)
    draw.line(img, (round(cx - r * 0.95), round(cy - r * 0.35)),
              (round(cx - r * 0.2), round(cy - r * 1.0)), _bgr(gold), round(t * 1.9))
    return img


def _uk(w: int, h: int) -> np.ndarray:
    img = _canvas(w, h, "#012169")
    white, red = _bgr("#ffffff"), _bgr("#c8102e")
    for a, b in (((0, 0), (w, h)), ((0, h), (w, 0))):
        draw.line(img, a, b, white, round(h * 0.2))
    for a, b in (((0, 0), (w, h)), ((0, h), (w, 0))):
        draw.line(img, a, b, red, round(h * 0.07))
    cx, cy = w // 2, h // 2
    tw, tr = round(h / 6), round(h / 10)
    img[cy - tw:cy + tw] = white
    img[:, cx - tw:cx + tw] = white
    img[cy - tr:cy + tr] = red
    img[:, cx - tr:cx + tr] = red
    return img


def _japan(w: int, h: int) -> np.ndarray:
    img = _canvas(w, h, "#ffffff")
    draw.disc(img, (w // 2, h // 2), round(h * 0.3), _bgr("#bc002d"))
    return img


def _china(w: int, h: int) -> np.ndarray:
    img = _canvas(w, h, "#de2910")
    yellow = "#ffde00"
    u = h / 20
    big = (w * 5 / 30, h * 5 / 20)  # (5, 5) sur une grille 30 × 20
    _fill(img, _star(big[0], big[1], 3 * u), yellow)
    for gx, gy in ((10, 2), (12, 4), (12, 7), (10, 9)):
        x, y = w * gx / 30, h * gy / 20
        rot = math.degrees(math.atan2(big[1] - y, big[0] - x))  # une pointe vers la grande étoile
        _fill(img, _star(x, y, 1.15 * u, rot), yellow)
    return img


def _italy(w: int, h: int) -> np.ndarray:
    return _vbands(w, h, ["#009246", "#ffffff", "#ce2b37"])


def _france(w: int, h: int) -> np.ndarray:
    return _vbands(w, h, ["#0055a4", "#ffffff", "#ef4135"])


def _sweden(w: int, h: int) -> np.ndarray:
    img = _canvas(w, h, "#006aa7")
    yellow = _bgr("#fecc00")
    img[round(h * 0.4):round(h * 0.6)] = yellow
    img[:, round(w * 5 / 16):round(w * 7 / 16)] = yellow
    return img


def _israel(w: int, h: int) -> np.ndarray:
    img = _canvas(w, h, "#ffffff")
    blue = "#0038b8"
    img[round(h * 0.10):round(h * 0.23)] = _bgr(blue)
    img[round(h * 0.77):round(h * 0.90)] = _bgr(blue)
    cx, cy, r = w / 2, h / 2, h * 0.21
    t = max(1, round(h * 0.035))
    for rot in (-90.0, 90.0):
        tri = np.array([(cx + r * math.cos(math.radians(rot + k * 120)),
                         cy + r * math.sin(math.radians(rot + k * 120))) for k in range(3)])
        draw.polyline(img, tri, _bgr(blue), t, closed=True)
    return img


def _auto(w: int, h: int) -> np.ndarray:
    """Vignette « Auto » : deux flèches qui tournent autour d'un A."""
    img = _canvas(w, h, "#2b3a4a")
    light = _bgr("#e8f4ff")
    cx, cy, r = w / 2, h / 2, h * 0.34
    t = max(1, round(h * 0.06))
    for start in (-150, 30):
        draw.arc(img, (round(cx), round(cy)), round(r), start, start + 125, light, t)
        a = math.radians(start + 125)
        tip = (cx + r * math.cos(a), cy + r * math.sin(a))
        d = (-math.sin(a), math.cos(a))  # sens de la flèche
        n = (math.cos(a), math.sin(a))
        s = h * 0.13
        head = np.array([(tip[0] + d[0] * s * 1.1, tip[1] + d[1] * s * 1.1),
                         (tip[0] + n[0] * s * 0.8, tip[1] + n[1] * s * 0.8),
                         (tip[0] - n[0] * s * 0.8, tip[1] - n[1] * s * 0.8)])
        draw.polygon(img, head, light)
    a_h = h * 0.26
    tk_ = max(1, round(h * 0.055))
    top = (round(cx), round(cy - a_h / 2))
    left = (round(cx - a_h * 0.42), round(cy + a_h / 2))
    right = (round(cx + a_h * 0.42), round(cy + a_h / 2))
    draw.line(img, left, top, light, tk_)
    draw.line(img, top, right, light, tk_)
    draw.line(img, (round(cx - a_h * 0.24), round(cy + a_h * 0.14)),
              (round(cx + a_h * 0.24), round(cy + a_h * 0.14)), light, tk_)
    return img


def _common(w: int, h: int) -> np.ndarray:
    """Vignette « Toutes les nations » : quatre bandes de couleurs neutres et une étoile."""
    img = _vbands(w, h, ["#3d5a80", "#5b7a5a", "#a05a4a", "#8a7a3a"])
    _fill(img, _star(w / 2, h / 2, h * 0.3), "#f2f2f2")
    return img


_DRAW: dict[str, Callable[[int, int], np.ndarray]] = {
    "usa": _usa, "germany": _germany, "ussr": _ussr, "uk": _uk, "japan": _japan,
    "china": _china, "italy": _italy, "france": _france, "sweden": _sweden, "israel": _israel,
    "auto": _auto, "common": _common,
}


def _rounded_alpha(w: int, h: int, radius: float) -> np.ndarray:
    """Masque (0..255) d'un rectangle aux coins arrondis, dessiné en grand."""
    mask = np.zeros((h, w), np.uint8)
    r = int(max(0, min(radius, w / 2, h / 2)))
    mask[:, r:w - r] = 255
    mask[r:h - r, :] = 255
    for cx, cy in ((r, r), (w - 1 - r, r), (r, h - 1 - r), (w - 1 - r, h - 1 - r)):
        draw.disc(mask, (cx, cy), r, 255)
    return mask


@functools.lru_cache(maxsize=32)
def _corners(w: int, h: int) -> np.ndarray:
    """Transparence (0..255) d'un drapeau ``w`` × ``h`` aux coins arrondis. Gardée en mémoire :
    c'est la même pour toutes les nations."""
    mask = draw.shrink(_rounded_alpha(w * SS, h * SS, 0.11 * h * SS), SS)
    mask.flags.writeable = False  # partagée entre les drapeaux : personne ne doit la modifier
    return mask


def flag_array(nation: str, w: int = 48, h: int = 32, dim: bool = False) -> np.ndarray:
    """Drapeau en tableau (h, w, 4) BGRA. Nation inconnue : la vignette « Auto »."""
    w, h = max(8, int(w)), max(6, int(h))
    big_w, big_h = w * SS, h * SS
    img = _DRAW.get(nation, _auto)(big_w, big_h)
    # liseré discret : un drapeau blanc ou noir reste visible sur n'importe quel fond
    edge = max(1, SS // 2)
    img[:edge] = img[-edge:] = img[:, :edge] = img[:, -edge:] = (120, 120, 120)
    if dim:
        img = (img * 0.45).astype(np.uint8)
    return np.dstack([draw.shrink(img, SS), _corners(w, h)])


def _status(kind: str, size: int) -> np.ndarray:
    """Pastille d'état en BGRA : rond vert coché, rond rouge barré, triangle orange, petit
    rond gris plein pour « éteint »…"""
    from wt_soundboard.ui import theme

    n = size * SS
    img = np.zeros((n, n, 3), np.uint8)
    alpha = np.zeros((n, n), np.uint8)
    c = n / 2
    white = (255, 255, 255)
    t = max(1, round(n * 0.11))
    key = {"ok": "ok", "error": "error", "warn": "warn", "pause": "pause", "info": "info",
           "off": "faint", "busy": "info"}.get(kind, "faint")
    col = _bgr(theme.colors.get(key, "#888888"))
    img[:] = col  # le bord réduit se mélange avec la bonne couleur, pas avec du noir
    if kind == "warn":
        tri = np.array([(c, n * 0.08), (n * 0.96, n * 0.9), (n * 0.04, n * 0.9)])
        draw.polygon(alpha, tri, 255)
        dark = (20, 20, 20)
        draw.line(img, (round(c), round(n * 0.36)), (round(c), round(n * 0.62)), dark, t)
        draw.disc(img, (round(c), round(n * 0.77)), max(1, round(t * 0.6)), dark)
    elif kind == "off":
        # petit rond plein gris : un anneau vide ressemblait à un bouton rond à cliquer
        # (« ○ Effet radio coupé. » juste à côté de vrais choix « Clair », « Les deux »)
        draw.disc(alpha, (round(c), round(c)), round(n * 0.22), 255)
    else:
        draw.disc(alpha, (round(c), round(c)), round(n * 0.46), 255)
        if kind == "ok":
            pts = np.array([(n * 0.27, n * 0.52), (n * 0.44, n * 0.68), (n * 0.74, n * 0.34)])
            draw.polyline(img, pts, white, t)
        elif kind == "error":
            a, b = round(n * 0.32), round(n * 0.68)
            draw.line(img, (a, a), (b, b), white, t)
            draw.line(img, (a, b), (b, a), white, t)
        elif kind == "pause":
            for x in (0.39, 0.61):
                draw.line(img, (round(n * x), round(n * 0.32)), (round(n * x), round(n * 0.68)),
                          white, t)
        elif kind == "info":
            draw.line(img, (round(c), round(n * 0.46)), (round(c), round(n * 0.72)), white, t)
            draw.disc(img, (round(c), round(n * 0.29)), max(1, round(t * 0.6)), white)
        elif kind == "busy":
            for dx in (-0.2, 0.0, 0.2):
                draw.disc(img, (round(c + n * dx), round(c)), max(1, round(n * 0.06)), white)
    return np.dstack([draw.shrink(img, SS), draw.shrink(alpha, SS)])


def png_bytes(bgra: np.ndarray) -> bytes:
    """Tableau d'image (gris, BGR ou BGRA, uint8) -> octets d'un fichier PNG."""
    return screen.png_bytes(bgra)


def to_photo(bgra: np.ndarray, master: tk.Misc | None = None) -> tk.PhotoImage:
    """Tableau d'image (gris, BGR ou BGRA, uint8) -> image Tk.

    ATTENTION : garde l'image rendue dans un attribut (``self._photo = to_photo(...)``). Tk ne
    la garde pas : sans référence, elle disparaît de l'écran.

    Sans transparence (gris ou BGR : capture d'écran…) l'image passe par un format sans
    compression, environ 4 fois plus rapide qu'un PNG (0,15 s au lieu de 0,6 s pour un écran 4K).
    """
    array = np.asarray(bgra)
    if array.dtype != np.uint8:
        array = np.clip(array, 0, 255).astype(np.uint8)
    if array.ndim == 2:
        array = np.dstack([array] * 3)
    if array.ndim == 3 and array.shape[2] == 3:
        height, width = array.shape[:2]
        rgb = np.ascontiguousarray(array[:, :, ::-1])
        data = b"P6 %d %d 255\n" % (width, height) + rgb.tobytes()
        try:
            return tk.PhotoImage(master=master, data=data, format="ppm")
        except tk.TclError:  # Tk trop ancien pour lire ce format depuis la mémoire
            pass
    return tk.PhotoImage(master=master, data=base64.b64encode(png_bytes(array)), format="png")


def _cache(master: tk.Misc | None) -> dict:
    root = master._root() if master is not None else tk._get_default_root("flag_image")  # noqa: SLF001
    cache = getattr(root, "_wt_images", None)
    if cache is None:
        cache = {}
        root._wt_images = cache  # noqa: SLF001 - les images vivent autant que la fenêtre
    return cache


def flag_image(nation: str, w: int = 48, h: int = 32, master: tk.Misc | None = None,
               dim: bool = False) -> tk.PhotoImage:
    """Drapeau d'une nation (ou "auto", "common"), gardé en mémoire. ``dim`` : version assombrie."""
    cache = _cache(master)
    key = ("flag", nation, int(w), int(h), bool(dim))
    if key not in cache:
        cache[key] = to_photo(flag_array(nation, w, h, dim), master)
    return cache[key]


def status_image(kind: str, size: int = 18, master: tk.Misc | None = None) -> tk.PhotoImage:
    """Pastille d'état : ok, error, warn, pause, info, off, busy."""
    from wt_soundboard.ui import theme

    cache = _cache(master)
    key = ("status", kind, int(size), theme.name)
    if key not in cache:
        cache[key] = to_photo(_status(kind, int(size)), master)
    return cache[key]
