"""Écrit la version de l'exe : ``python tools/write_build_info.py SHA`` (ou ``--version-seule``).

- ``wt_soundboard/_build.py`` (avec un SHA seulement) : à lancer dans la CI juste avant
  PyInstaller. Sans ce fichier, l'exe se croit « dev » et ne propose jamais de mise à jour
  (voir ``updater.current_build``).
- ``wt_soundboard/_version_info.txt`` (toujours) : nom et version du fichier pour Windows
  (clic droit → Propriétés → Détails, et nom affiché dans le Gestionnaire des tâches), donné à
  PyInstaller par ``--version-file``. ``--version-seule`` n'écrit que lui (build_exe.bat : un
  exe fait à la maison reste « dev »).
"""
from __future__ import annotations

import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TARGET = ROOT / "wt_soundboard" / "_build.py"
INIT = ROOT / "wt_soundboard" / "__init__.py"
VERSION_FILE_NAME = "_version_info.txt"  # rangé à côté de TARGET
APP_NAME = "WT Soundboard"


def app_version(init: Path = INIT) -> str:
    """``__version__`` de wt_soundboard, lu sans importer le paquet (« 0.0.0 » si introuvable)."""
    try:
        text = init.read_text(encoding="utf-8")
    except OSError:
        return "0.0.0"
    match = re.search(r"""^__version__\s*=\s*["']([^"']+)["']""", text, re.M)
    return match.group(1) if match else "0.0.0"


def version_numbers(version: str) -> tuple[int, int, int, int]:
    """« 2.0.1 » → (2, 0, 1, 0) : quatre nombres de 0 à 65535, comme Windows les veut."""
    numbers = [int(n) for n in re.findall(r"\d+", version)[:4]]
    numbers += [0] * (4 - len(numbers))
    return tuple(min(n, 65535) for n in numbers)  # type: ignore[return-value]


def version_info_text(version: str, sha: str = "") -> str:
    """Bloc de version au format de PyInstaller (``--version-file``), en français."""
    numbers = version_numbers(version)
    product = f"{version} ({sha[:7]})" if sha else version
    strings = [
        ("CompanyName", APP_NAME),
        ("FileDescription", APP_NAME),
        ("FileVersion", ".".join(str(n) for n in numbers)),
        ("InternalName", "WTSoundboard"),
        ("OriginalFilename", "WTSoundboard.exe"),
        ("ProductName", APP_NAME),
        ("ProductVersion", product),
    ]
    table = ",\n".join(f"          StringStruct({key!r}, {value!r})" for key, value in strings)
    return (
        "# Écrit par tools/write_build_info.py : nom et version de WTSoundboard.exe.\n"
        "VSVersionInfo(\n"
        f"  ffi=FixedFileInfo(filevers={numbers}, prodvers={numbers}, mask=0x3f, flags=0x0,\n"
        "                    OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),\n"
        "  kids=[\n"
        "    StringFileInfo([\n"
        "      StringTable('040C04B0', [\n"  # français (France), Unicode
        f"{table}])]),\n"
        "    VarFileInfo([VarStruct('Translation', [0x040C, 1200])])\n"
        "  ]\n"
        ")\n")


def main(argv: list[str]) -> int:
    only_version = "--version-seule" in argv
    args = [a for a in argv if a != "--version-seule"]
    sha = (args[0] if args else "").strip().lower()
    if not only_version and not re.fullmatch(r"[0-9a-f]{7,40}", sha):
        print("Donne le sha du commit (7 à 40 caractères hexadécimaux).", file=sys.stderr)
        return 2
    version = app_version()
    version_file = TARGET.with_name(VERSION_FILE_NAME)
    version_file.write_text(version_info_text(version, "" if only_version else sha),
                            encoding="utf-8")
    print(f"{version_file.name} : {APP_NAME} {version}")
    if only_version:
        return 0
    date = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    TARGET.write_text(f'"""Écrit par la CI : version de l\'exe."""\nBUILD_SHA = "{sha}"\n'
                      f'BUILD_DATE = "{date}"\n', encoding="utf-8")
    print(f"{TARGET.name} : {sha} {date}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
