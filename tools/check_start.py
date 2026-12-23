"""Vrai démarrage de l'exe, comme un double-clic du joueur (EXE-3).

L'auto-test (``--selftest``) crée l'appli lui-même, dans un dossier à lui : il ne passe ni par
le dossier du profil (%LOCALAPPDATA%), ni par « une seule appli à la fois », ni par la recherche
d'une ancienne version, ni par la fenêtre « Bienvenue ». Un exe qui ne s'ouvrirait plus du tout
passerait donc au vert. Ici, l'exe est lancé SANS option, sur un profil vide :

1. la fenêtre doit être prête (« Interface prête » dans le journal) en moins de READY_TIMEOUT s ;
2. la fenêtre « Bienvenue » du premier lancement doit s'ouvrir (Windows, exe) ;
   une deuxième copie lancée pendant ce temps doit se retirer d'elle-même (Windows) ;
3. la fermeture comme par la croix (message WM_CLOSE de Windows) doit finir avec le code 0 ;
4. le journal ne doit pas dire « n'a pas pu démarrer » ni contenir d'erreur grave.

Usage : ``python tools/check_start.py DOSSIER [--dossier-appli] [--] COMMANDE…``
  ex. ``python tools/check_start.py demarrage_out dist/WTSoundboard.exe``
``--dossier-appli`` (depuis le code source : ``python run.py``) : les données vont dans
DOSSIER/donnees par WT_SOUNDBOARD_DIR (sinon elles iraient dans le dossier du code).
Sans faux micro sur la machine (sinon la croix demande « Réduire ou quitter ? »).
Écrit DOSSIER/demarrage.json et une copie du journal. Code de sortie 0 si tout va bien.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
REPORT = "demarrage.json"
LOG_NAME = "wt_soundboard.log"  # logsetup.LOG_NAME
DATA_FOLDER = "WT Soundboard"  # config.DATA_FOLDER
WINDOW_TITLE = "WT Soundboard"  # titre de la fenêtre principale
WELCOME_TITLE = "Bienvenue"  # ui/app.py FIRST_RUN_TITLE (premier lancement, sans WT_SOUNDBOARD_DIR)
READY_TEXT = "Interface prête"
FAILED_TEXT = "n'a pas pu démarrer"
SECOND_TEXT = "Deuxième lancement"
READY_TIMEOUT = 120.0  # l'exe se déballe d'abord (~10 s) ; machine de GitHub parfois lente
SETTLE = 3.0  # hors Windows : on laisse l'appli s'installer avant la suite
WELCOME_TIMEOUT = 30.0  # « Bienvenue » s'ouvre 0,7 s après la fenêtre (plus sur une machine lente)
SECOND_TIMEOUT = 60.0
CLOSE_TIMEOUT = 30.0
BAD_LEVELS = (" CRITICAL ", " ERROR ")


def read_log(path: Path) -> str:
    try:
        return path.read_text("utf-8", errors="replace")
    except OSError:
        return ""


def bad_lines(text: str) -> list[str]:
    """Lignes graves du journal (niveau ERROR ou CRITICAL, ou démarrage raté)."""
    return [line for line in text.splitlines()
            if any(level in line for level in BAD_LEVELS) or FAILED_TEXT in line][:20]


def wait_for(cond: Callable[[], bool], timeout: float, step: float = 0.25) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(step)
    return cond()


# ------------------------------------------------------------------ fenêtres (Windows)
def _tree_pids(pid: int) -> set[int]:
    pids = {pid}
    try:
        import psutil

        pids |= {p.pid for p in psutil.Process(pid).children(recursive=True)}
    except Exception:  # noqa: BLE001 - psutil absent, programme déjà fini
        pass
    return pids


def windows_of(pid: int) -> list[tuple[int, str]]:
    """Fenêtres visibles (poignée, titre) du programme et de ses enfants (l'exe en un seul
    fichier : un programme qui déballe, puis l'appli elle-même)."""
    if not sys.platform.startswith("win"):
        return []
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.InternalGetWindowText.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    pids = _tree_pids(pid)
    found: list[tuple[int, str]] = []
    proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def visit(hwnd: Any, _param: Any) -> bool:
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value in pids and user32.IsWindowVisible(hwnd):
            title = ctypes.create_unicode_buffer(256)
            user32.InternalGetWindowText(hwnd, title, 256)
            found.append((int(hwnd), title.value))
        return True

    user32.EnumWindows(proc_type(visit), 0)
    return found


def ask_to_close(proc: subprocess.Popen) -> list[str]:
    """Comme la croix : WM_CLOSE aux petites fenêtres d'abord (« Bienvenue »), puis à la
    fenêtre principale. Hors Windows : SIGTERM (les essais de ce fichier)."""
    if not sys.platform.startswith("win"):
        proc.send_signal(signal.SIGTERM)
        return []
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    wm_close = 0x0010
    windows = windows_of(proc.pid)
    order = [w for w in windows if w[1] != WINDOW_TITLE] + [w for w in windows if w[1] == WINDOW_TITLE]
    for hwnd, _title in order:
        user32.PostMessageW(hwnd, wm_close, 0, 0)
        time.sleep(1.0)
    return [title for _hwnd, title in order]


def kill_tree(proc: subprocess.Popen) -> None:
    if sys.platform.startswith("win"):
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
    else:
        proc.kill()
    try:
        proc.wait(10)
    except subprocess.TimeoutExpired:
        pass


def screenshot(path: Path) -> bool:
    try:
        import mss
        import mss.tools

        maker = getattr(mss, "MSS", None) or mss.mss
        with maker() as screen:
            image = screen.grab(screen.monitors[1])
            mss.tools.to_png(image.rgb, image.size, output=str(path))
        return True
    except Exception:  # noqa: BLE001 - capture facultative
        return False


# ------------------------------------------------------------------ essai
def environment(out: Path, source: bool) -> tuple[dict[str, str], Path]:
    """Profil vide : %LOCALAPPDATA% neuf (l'exe y range ses données), hors ligne."""
    env = dict(os.environ)
    env.pop("WT_SOUNDBOARD_DIR", None)
    env["WT_SOUNDBOARD_OFFLINE"] = "1"  # Internet : déjà essayé par l'auto-test
    local = out / "profil" / "AppData" / "Local"
    local.mkdir(parents=True, exist_ok=True)
    env["LOCALAPPDATA"] = str(local)
    if source:
        data = out / "donnees"
        data.mkdir(parents=True, exist_ok=True)
        env["WT_SOUNDBOARD_DIR"] = str(data)
        return env, data
    return env, local / DATA_FOLDER


def check(command: list[str], out: Path, *, source: bool = False,
          ready_timeout: float = READY_TIMEOUT, settle: float = SETTLE,
          second: bool | None = None, welcome: bool | None = None) -> dict[str, Any]:
    """``second`` / ``welcome`` : deuxième copie / attente de « Bienvenue » (par défaut : sous
    Windows ; « Bienvenue » seulement pour l'exe, pas avec ``source``)."""
    out.mkdir(parents=True, exist_ok=True)
    env, data = environment(out, source)
    log_path = data / LOG_NAME
    report: dict[str, Any] = {"command": command, "data": str(data), "ok": False, "problems": []}
    problems: list[str] = report["problems"]
    started = time.monotonic()
    proc = subprocess.Popen(command, env=env)
    try:
        ready = wait_for(lambda: READY_TEXT in read_log(log_path) or proc.poll() is not None,
                         ready_timeout)
        report["ready_s"] = round(time.monotonic() - started, 1)
        if proc.poll() is not None:
            problems.append(f"l'appli s'est arrêtée toute seule au démarrage (code {proc.returncode})")
        elif not ready or READY_TEXT not in read_log(log_path):
            problems.append(f"fenêtre pas prête après {ready_timeout:.0f} s")
        else:
            if welcome if welcome is not None else (sys.platform.startswith("win") and not source):
                # attendre « Bienvenue » plutôt qu'un temps fixe : fermer la fenêtre principale
                # juste au moment où elle s'ouvre ne serait plus le geste du joueur
                report["welcome"] = wait_for(lambda: any(
                    title == WELCOME_TITLE for _h, title in windows_of(proc.pid)), WELCOME_TIMEOUT)
                if not report["welcome"]:
                    problems.append(f"la fenêtre « {WELCOME_TITLE} » ne s'ouvre pas au premier "
                                    f"lancement ({WELCOME_TIMEOUT:.0f} s)")
                time.sleep(0.5)
            else:
                time.sleep(settle)
            report["windows"] = [title for _h, title in windows_of(proc.pid)]
            if screenshot(out / "demarrage.png"):
                report["screenshot"] = "demarrage.png"
            if second if second is not None else sys.platform.startswith("win"):
                report["second"] = second_launch(command, env, log_path, problems)
            if proc.poll() is not None:
                problems.append(f"l'appli s'est fermée toute seule (code {proc.returncode})")
            else:
                report["closed"] = ask_to_close(proc)
                try:
                    proc.wait(CLOSE_TIMEOUT)
                except subprocess.TimeoutExpired:
                    problems.append(f"l'appli ne se ferme pas par la croix en {CLOSE_TIMEOUT:.0f} s")
                else:
                    report["exit_code"] = proc.returncode
                    if proc.returncode != 0:
                        problems.append(f"fermeture avec le code {proc.returncode}")
    finally:
        if proc.poll() is None:
            kill_tree(proc)
    text = read_log(log_path)
    report["bad_lines"] = bad_lines(text)
    if report["bad_lines"]:
        problems.append("erreur dans le journal : " + report["bad_lines"][0])
    if text:
        (out / LOG_NAME).write_text(text, "utf-8")
    elif not problems:
        problems.append(f"aucun journal dans {data}")
    report["ok"] = not problems
    report["duration_s"] = round(time.monotonic() - started, 1)
    (out / REPORT).write_text(json.dumps(report, ensure_ascii=False, indent=2), "utf-8")
    return report


def second_launch(command: list[str], env: dict[str, str], log_path: Path,
                  problems: list[str]) -> dict[str, Any]:
    """Une deuxième copie, appli déjà ouverte : elle remet la fenêtre devant et s'en va."""
    before = read_log(log_path).count(SECOND_TEXT)
    started = time.monotonic()
    other = subprocess.Popen(command, env=env)
    try:
        code = other.wait(SECOND_TIMEOUT)
    except subprocess.TimeoutExpired:
        kill_tree(other)
        problems.append(f"une deuxième copie ne se retire pas en {SECOND_TIMEOUT:.0f} s")
        return {"exit_code": None}
    said = wait_for(lambda: read_log(log_path).count(SECOND_TEXT) > before, 5.0)
    if code != 0:
        problems.append(f"la deuxième copie finit avec le code {code}")
    if not said:
        problems.append("la deuxième copie n'a pas vu l'appli déjà ouverte")
    return {"exit_code": code, "seen": said, "s": round(time.monotonic() - started, 1)}


def parse(argv: list[str]) -> tuple[Path, bool, list[str]]:
    """``DOSSIER [--dossier-appli] [--] COMMANDE…`` (« -- » facultatif : PowerShell l'avale)."""
    if "--" in argv:
        cut = argv.index("--")
        head, command = argv[:cut], argv[cut + 1:]
    else:
        head, command = argv[:1], argv[1:]
        while command and command[0] == "--dossier-appli":
            head.append(command.pop(0))
    source = "--dossier-appli" in head
    rest = [a for a in head if a != "--dossier-appli"]
    if len(rest) != 1 or not command:
        raise SystemExit(__doc__)
    return Path(rest[0]).resolve(), source, command


def main(argv: list[str] | None = None) -> int:
    out, source, command = parse(sys.argv[1:] if argv is None else argv)
    report = check(command, out, source=source)
    for problem in report["problems"]:
        print("ÉCHEC :", problem)
    print(f"Démarrage {'OK' if report['ok'] else 'RATÉ'} : prête en {report.get('ready_s')} s "
          f"(rapport : {out / REPORT})")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
