"""Réglage commun des essais : la suite entière est lancée un fichier par programme.

Lancée dans un seul programme, la suite fait tomber Tk (erreur de segmentation vue sous Xvfb
après plusieurs centaines de fenêtres, cause non trouvée) ; un fichier par programme, tout passe.
Donc ``python -m pytest -q`` avec plusieurs fichiers relance pytest une fois par fichier et
rend 0 seulement si tous passent. Un seul fichier (ou un essai précis) : rien ne change.
``WT_TESTS_ONE_PROCESS=1`` force l'ancien fonctionnement (pour chercher la cause du plantage).
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

CHILD_ENV = "WT_TESTS_CHILD"
ONE_PROCESS_ENV = "WT_TESTS_ONE_PROCESS"
NO_TESTS = 5  # code de pytest : aucun essai choisi (par exemple avec -k)


def _test_files(config) -> tuple[list[str], list[str]]:
    """(cibles, une par fichier d'essais ; options à repasser à chaque programme)."""
    here = Path(str(config.invocation_params.dir))
    raw = [str(a) for a in config.invocation_params.args]
    positional = [str(a) for a in config.args]
    targets: list[str] = []
    for arg in positional:
        path = here / arg.split("::", 1)[0]
        if path.is_dir():
            targets += [str(p) for p in sorted(path.rglob("test_*.py"))
                        if "__pycache__" not in p.parts]
        else:
            targets.append(arg)
    options = [a for a in raw if a not in positional]
    return list(dict.fromkeys(targets)), options


def pytest_cmdline_main(config):
    if os.environ.get(CHILD_ENV) or os.environ.get(ONE_PROCESS_ENV) == "1":
        return None
    option = config.option
    if any(getattr(option, name, False) for name in (
            "collectonly", "help", "version", "showfixtures", "show_fixtures_per_test",
            "markers")):
        return None
    targets, options = _test_files(config)
    if len({t.split("::", 1)[0] for t in targets}) <= 1:
        return None  # un seul fichier : pytest normal
    env = dict(os.environ, **{CHILD_ENV: "1"})
    started = time.monotonic()
    failed: list[str] = []
    codes: list[int] = []
    for target in targets:
        name = Path(target.split("::", 1)[0]).name
        print(f"=== {name}", flush=True)
        code = subprocess.call([sys.executable, "-m", "pytest", *options, target], env=env,
                               cwd=str(config.invocation_params.dir))
        codes.append(code)
        if code not in (0, NO_TESTS):
            failed.append(f"{name} (code {code})")
    total = time.monotonic() - started
    if failed:
        print(f"ÉCHEC ({total:.0f} s, un programme par fichier) : " + ", ".join(failed), flush=True)
        return 1
    if codes and all(code == NO_TESTS for code in codes):
        return NO_TESTS
    print(f"TOUT PASSE : {len(targets)} fichiers, un programme par fichier ({total:.0f} s)",
          flush=True)
    return 0


def pytest_sessionstart(session):
    """Sous Windows, la toute première fenêtre Tk d'un programme rate parfois (l'antivirus tient
    encore les fichiers de Tcl) : on en ouvre une ici, avec patience, avant les essais. L'appli
    elle-même réessaie aussi (voir App._open_window)."""
    if sys.platform != "win32" or os.environ.get(ONE_PROCESS_ENV) == "1":
        return
    try:
        import tkinter
    except ImportError:
        return
    for wait in (0.3, 0.8, 1.5, 2.5, None):
        try:
            root = tkinter.Tk()
            root.withdraw()
            root.update_idletasks()
            root.destroy()
            return
        except tkinter.TclError:
            if wait is None:
                return  # les essais diront ce qui ne va pas
            time.sleep(wait)
