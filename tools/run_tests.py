"""Lance les essais un fichier par programme : ``python tools/run_tests.py [fichiers…] [-- options]``.

Lancée dans un seul programme, toute la suite fait tomber Tk (erreur de segmentation vue sous
Xvfb, après plusieurs centaines de fenêtres) ; un fichier par programme, tout passe.
``python -m pytest -q`` fait déjà pareil (voir ``tests/conftest.py``) ; ce script le fait sans
dépendre de ce réglage. Code de sortie : 0 si tous les fichiers passent, 1 sinon.
"""
from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main(argv: list[str]) -> int:
    extra: list[str] = []
    if "--" in argv:
        cut = argv.index("--")
        argv, extra = argv[:cut], argv[cut + 1:]
    files = [Path(a) for a in argv] or sorted((ROOT / "tests").glob("test_*.py"))
    failed: list[str] = []
    started = time.monotonic()
    for path in files:
        begin = time.monotonic()
        print(f"=== {path.name}", flush=True)
        code = subprocess.call([sys.executable, "-m", "pytest", "-q", str(path), *extra], cwd=ROOT)
        print(f"=== {path.name} : code {code} ({time.monotonic() - begin:.0f} s)", flush=True)
        if code != 0:
            failed.append(f"{path.name} (code {code})")
    total = time.monotonic() - started
    if failed:
        print(f"ÉCHEC ({total:.0f} s) : " + ", ".join(failed), flush=True)
        return 1
    print(f"TOUT PASSE : {len(files)} fichiers ({total:.0f} s)", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
