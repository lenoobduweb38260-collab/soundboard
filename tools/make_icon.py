"""Dessine l'icône de l'appli : ``python tools/make_icon.py [assets/icon.ico]``.

Un carré sombre aux coins arrondis (#1c1c1c), un haut-parleur bleu et deux ondes (#57c8ff),
les couleurs du thème. Le fichier ``assets/icon.ico`` (tailles 16 à 256 px, en PNG dedans) est
rangé dans le dépôt et donné à PyInstaller (``--icon``, dans build.yml et build_exe.bat) :
c'est l'icône de WTSoundboard.exe, que l'appli peut reprendre pour ses fenêtres
(``iconbitmap(default=sys.executable)``). Rien que la bibliothèque standard (zlib, struct) :
pas besoin de Pillow pour le refaire.
"""
from __future__ import annotations

import math
import struct
import sys
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TARGET = ROOT / "assets" / "icon.ico"
SIZES = (16, 24, 32, 48, 64, 128, 256)
BG, FG = (0x1C, 0x1C, 0x1C), (0x57, 0xC8, 0xFF)


def pixels(size: int) -> list[list[tuple[int, int, int, int]]]:
    """Grille ``size`` x ``size`` de couleurs (rouge, vert, bleu, opacité)."""
    s = float(size)
    r = 0.18 * s  # rayon des coins
    rows = []
    for y in range(size):
        row = []
        for x in range(size):
            px, py = x + 0.5, y + 0.5
            cx = min(max(px, r), s - r)
            cy = min(max(py, r), s - r)
            if math.hypot(px - cx, py - cy) > r:  # hors des coins arrondis : transparent
                row.append((0, 0, 0, 0))
                continue
            u, v = px / s, py / s  # 0..1
            on = False
            # corps du haut-parleur + pavillon
            if 0.18 <= u <= 0.32 and 0.40 <= v <= 0.60:
                on = True
            if 0.32 <= u <= 0.50 and abs(v - 0.5) <= 0.10 + (u - 0.32) * 1.0:
                on = True
            # deux ondes (arcs centrés sur le pavillon)
            d = math.hypot(u - 0.48, v - 0.5)
            ang = abs(math.atan2(v - 0.5, u - 0.48))
            if ang < 0.85 and (0.16 <= d <= 0.215 or 0.28 <= d <= 0.335) and u > 0.5:
                on = True
            row.append((*FG, 255) if on else (*BG, 255))
        rows.append(row)
    return rows


def png(size: int) -> bytes:
    """L'icône à une taille, en PNG (couleurs + transparence, 8 bits)."""
    raw = b"".join(b"\0" + bytes(v for c in row for v in c) for row in pixels(size))

    def chunk(kind: bytes, body: bytes) -> bytes:
        return (struct.pack(">I", len(body)) + kind + body
                + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def ico_bytes(sizes: tuple[int, ...] = SIZES) -> bytes:
    """Un fichier .ico qui contient l'icône à chaque taille (256 s'écrit 0 dans l'en-tête)."""
    images = [png(size) for size in sizes]
    head = struct.pack("<HHH", 0, 1, len(sizes))
    offset = 6 + 16 * len(sizes)
    entries = b""
    for size, data in zip(sizes, images):
        entries += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
    return head + entries + b"".join(images)


def write_ico(path: Path | str = TARGET, sizes: tuple[int, ...] = SIZES) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(ico_bytes(sizes))
    return path


def main(argv: list[str]) -> int:
    path = write_ico(argv[0] if argv else TARGET)
    print(f"{path} : {', '.join(str(s) for s in SIZES)} px")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
