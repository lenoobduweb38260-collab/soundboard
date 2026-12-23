"""Fabrique assets/splash.png, l'image montrée pendant que l'exe se prépare (PyInstaller --splash).

À relancer seulement pour changer l'image : il faut la police Inter (pas nécessaire à l'appli).

L'exe est « dpiAware » (assets/wt_soundboard.manifest) : Windows montre l'image pixel pour pixel,
nette, sans l'agrandir. Elle est donc dessinée à SCALE (1,25 : le réglage le plus courant des PC
portables) : à 125 % elle a la taille d'avant, à 100 % un peu plus grande, à 150 % un peu plus
petite, et toujours nette (avant : agrandie en flou par Windows à 125 % et 150 %).
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

OUT = Path(__file__).resolve().parent.parent / "assets" / "splash.png"
FONTS = Path("/usr/share/fonts/opentype/inter")


SCALE = 1.25
BASE_SIZE = (460, 190)  # taille à 100 % (dessin d'origine)


def size() -> tuple[int, int]:
    return round(BASE_SIZE[0] * SCALE), round(BASE_SIZE[1] * SCALE)


def main() -> None:
    def s(value: float) -> int:
        return round(value * SCALE)

    w, h = size()
    img = Image.new("RGB", (w, h), "#1c1c1c")
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, w - 1, h - 1], outline="#3a3a3a")
    d.rectangle([0, 0, s(5), h], fill="#57c8ff")
    title = ImageFont.truetype(str(FONTS / "Inter-Bold.otf"), s(30))
    body = ImageFont.truetype(str(FONTS / "Inter-Regular.otf"), s(16))
    small = ImageFont.truetype(str(FONTS / "Inter-Regular.otf"), s(13))
    d.text((s(32), s(34)), "WT Soundboard", font=title, fill="#fafafa")
    d.text((s(32), s(88)), "Démarrage en cours…", font=body, fill="#57c8ff")
    d.text((s(32), s(126)), "Le premier lancement peut prendre quelques secondes.", font=small,
           fill="#a0a0a0")
    d.text((s(32), s(146)), "Inutile de cliquer une deuxième fois.", font=small, fill="#a0a0a0")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    img.save(OUT, optimize=True)
    print(OUT, OUT.stat().st_size)


if __name__ == "__main__":
    main()
