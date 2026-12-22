"""Lance les essais un fichier par programme : ``python tools/run_tests.py [fichiers…] [-- options]``.

Lancée dans un seul programme, toute la suite fait tomber Tk (erreur de segmentation vue sous
Xvfb, après plusieurs centaines de fenêtres) ; un fichier par programme, tout passe.
``python -m pytest -q`` fait déjà pareil (voir ``tests/conftest.py``) ; ce script le fait sans
dépendre de ce réglage. Code de sortie : 0 si tous les fichiers passent, 1 sinon.

Pour la CI (``.github/workflows/build.yml``) :

- ``--matrice`` écrit la liste des travaux (JSON pour ``strategy.matrix``) : un travail par
  fichier d'essais avec fenêtres (les plus longs), UN seul travail pour tous les fichiers sans
  fenêtre (ils sont courts : une machine chacun coûtait plus en installation qu'en essais, et la
  CI n'a que 20 machines à la fois), et l'essai de l'accueil sur un grand écran ;
- ``--entree NOM`` lance les fichiers d'un de ces travaux ;
- ``--relance`` relance une fois les seuls fichiers en échec (et, dedans, les seuls essais ratés
  quand pytest a pu les noter : ``--lf``), le dit en avertissement et dans le résumé du travail.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TESTS = ROOT / "tests"
# noms des travaux en ASCII : ils passent par la ligne de commande de Windows (--entree)
NO_WINDOW_ENTRY = "sans fenetre"
# essai qui n'a de sens que sur un écran assez grand pour la fenêtre par défaut (1060 x 720)
BIG_SCREEN_ENTRIES = [
    {"entree": "accueil 1920x1080", "ecran": "1920x1080",
     "fichiers": ["tests/test_ui_home.py"], "options": ["-k", "fits_the_default_window"]},
]


def opens_windows(name: str) -> bool:
    """Fichier d'essais qui ouvre l'appli (long : une machine à lui tout seul dans la CI)."""
    return name.startswith("test_ui") or name == "test_selftest.py"


def entries(tests_dir: Path = TESTS) -> list[dict]:
    """Les travaux de la CI : ``{"entree", "ecran", "fichiers", "options"}``."""
    files = sorted(p.name for p in tests_dir.glob("test_*.py"))
    found = [{"entree": name, "ecran": "", "fichiers": [f"tests/{name}"], "options": []}
             for name in files if opens_windows(name)]
    quick = [f"tests/{name}" for name in files if not opens_windows(name)]
    if quick:
        found.append({"entree": NO_WINDOW_ENTRY, "ecran": "", "fichiers": quick, "options": []})
    return found + [dict(e) for e in BIG_SCREEN_ENTRIES]


def matrix(tests_dir: Path = TESTS) -> dict:
    """Pour ``strategy.matrix`` : seulement le nom du travail et la taille d'écran voulue."""
    return {"include": [{"entree": e["entree"], "ecran": e["ecran"]} for e in entries(tests_dir)]}


def _run_one(path: Path, extra: list[str]) -> int:
    begin = time.monotonic()
    print(f"=== {path.name}", flush=True)
    code = subprocess.call([sys.executable, "-m", "pytest", "-q", str(path), *extra], cwd=ROOT)
    print(f"=== {path.name} : code {code} ({time.monotonic() - begin:.0f} s)", flush=True)
    return code


def _summary(lines: list[str]) -> None:
    target = os.environ.get("GITHUB_STEP_SUMMARY", "")
    if not target or not lines:
        return
    try:
        with open(target, "a", encoding="utf-8") as out:
            out.write("\n".join(lines) + "\n")
    except OSError:
        pass  # le résumé n'est qu'un plus


def _cache_off(extra: list[str]) -> bool:
    """``-p no:cacheprovider`` (ou ``-pno:cacheprovider``) : pas de cache, donc pas de --lf."""
    return any(arg.endswith("no:cacheprovider") for arg in extra)


def run(files: list[Path], extra: list[str], *, retry: bool = False) -> int:
    if not retry or _cache_off(extra):
        return _run(files, extra, retry=retry)
    # cache de pytest neuf, à ce lancement : un essai qui plante le programme (blocage coupé
    # par --timeout) n'y est pas noté, et un vieil échec noté hier ne doit pas faire croire
    # qu'une relance --lf a tout repassé
    cache = tempfile.mkdtemp(prefix="wt-essais-cache-")
    try:
        return _run(files, [*extra, "-o", f"cache_dir={cache}"], retry=True)
    finally:
        shutil.rmtree(cache, ignore_errors=True)


def _run(files: list[Path], extra: list[str], *, retry: bool) -> int:
    failed: list[Path] = []
    codes: dict[Path, int] = {}
    started = time.monotonic()
    for path in files:
        codes[path] = _run_one(path, extra)
        if codes[path] != 0:
            failed.append(path)
    report: list[str] = []
    if retry and failed:
        # --lf : seulement les essais ratés si pytest a pu les noter (pas après un blocage
        # coupé par --timeout : tout le fichier est alors relancé)
        again = extra if _cache_off(extra) else [*extra, "--lf"]
        report.append("### Essais relancés")
        still: list[Path] = []
        for path in failed:
            if os.environ.get("GITHUB_ACTIONS") == "true":
                print(f"::warning title=Essai relancé::{path.name} a échoué une fois, nouvel essai",
                      flush=True)
            print(f"=== {path.name} a échoué (code {codes[path]}) : nouvel essai", flush=True)
            codes[path] = _run_one(path, again)
            if codes[path] != 0:
                still.append(path)
            report.append(f"- `{path.name}` : " + ("encore en échec" if codes[path] else
                                                   "passé au deuxième essai"))
        failed = still
    _summary(report)
    total = time.monotonic() - started
    if failed:
        print(f"ÉCHEC ({total:.0f} s) : "
              + ", ".join(f"{p.name} (code {codes[p]})" for p in failed), flush=True)
        return 1
    print(f"TOUT PASSE : {len(files)} fichiers ({total:.0f} s)", flush=True)
    return 0


def main(argv: list[str]) -> int:
    extra: list[str] = []
    if "--" in argv:
        cut = argv.index("--")
        argv, extra = argv[:cut], argv[cut + 1:]
    argv = list(argv)
    if "--matrice" in argv:
        print(json.dumps(matrix()))
        return 0
    retry = "--relance" in argv
    if retry:
        argv.remove("--relance")
    if "--entree" in argv:
        at = argv.index("--entree")
        name = argv[at + 1] if at + 1 < len(argv) else ""
        chosen = [e for e in entries() if e["entree"] == name]
        if not chosen:
            print(f"Travail inconnu : {name!r}", file=sys.stderr)
            return 2
        files = [ROOT / f for f in chosen[0]["fichiers"]]
        extra = [*extra, *chosen[0]["options"]]
    else:
        files = [Path(a) for a in argv] or sorted(TESTS.glob("test_*.py"))
    return run(files, extra, retry=retry)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
