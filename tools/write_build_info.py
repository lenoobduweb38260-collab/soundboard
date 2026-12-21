"""Écrit ``wt_soundboard/_build.py`` (version de l'exe) : ``python tools/write_build_info.py SHA``.

À lancer dans la CI juste avant PyInstaller. Sans ce fichier, l'exe se croit « dev » et ne
propose jamais de mise à jour (voir ``updater.current_build``).
"""
from __future__ import annotations

import re
import sys
import time
from pathlib import Path

TARGET = Path(__file__).resolve().parent.parent / "wt_soundboard" / "_build.py"


def main(argv: list[str]) -> int:
    sha = (argv[0] if argv else "").strip()
    if not re.fullmatch(r"[0-9a-fA-F]{7,40}", sha):
        print("Donne le sha du commit (7 à 40 caractères hexadécimaux).", file=sys.stderr)
        return 2
    date = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    TARGET.write_text(f'"""Écrit par la CI : version de l\'exe."""\nBUILD_SHA = "{sha.lower()}"\n'
                      f'BUILD_DATE = "{date}"\n', encoding="utf-8")
    print(f"{TARGET.name} : {sha.lower()} {date}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
