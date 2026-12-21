"""Fabrique assets/splash.png, l'image montrée pendant que l'exe se prépare (PyInstaller --splash).

À relancer seulement pour changer l'image : il faut Pillow et la police Inter (pas nécessaires à l'appli).
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

OUT = Path(__file__).resolve().parent.parent / "assets" / "splash.png"
FONTS = Path("/usr/share/fonts/opentype/inter")


def main() -> None:
    w, h = 460, 190
    img = Image.new("RGB", (w, h), "#1c1c1c")
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, w - 1, h - 1], outline="#3a3a3a")
    d.rectangle([0, 0, 5, h], fill="#57c8ff")
    title = ImageFont.truetype(str(FONTS / "Inter-Bold.otf"), 30)
    body = ImageFont.truetype(str(FONTS / "Inter-Regular.otf"), 16)
    small = ImageFont.truetype(str(FONTS / "Inter-Regular.otf"), 13)
    d.text((32, 34), "WT Soundboard", font=title, fill="#fafafa")
    d.text((32, 88), "Démarrage en cours…", font=body, fill="#57c8ff")
    d.text((32, 126), "Le premier lancement peut prendre quelques secondes.", font=small,
           fill="#a0a0a0")
    d.text((32, 146), "Inutile de cliquer une deuxième fois.", font=small, fill="#a0a0a0")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    img.save(OUT, optimize=True)
    print(OUT, OUT.stat().st_size)


if __name__ == "__main__":
    main()
