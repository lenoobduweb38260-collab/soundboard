"""Auto-test (``python run.py --selftest DOSSIER``) : il tourne en entier ici sous Xvfb."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

tk = pytest.importorskip("tkinter")
pytest.importorskip("sv_ttk")


def _has_display() -> bool:
    try:
        root = tk.Tk()
    except tk.TclError:
        return False
    root.destroy()
    return True


ROOT = Path(__file__).resolve().parent.parent
import wt_soundboard  # noqa: E402
from wt_soundboard import selftest  # noqa: E402


def _env(tmp_path: Path) -> dict[str, str]:
    # le dossier de l'appli n'est jamais celui du dépôt : l'auto-test prend un dossier temporaire
    return dict(os.environ, PYTHONIOENCODING="utf-8", WT_SOUNDBOARD_DIR=str(tmp_path / "jamais"))


def test_parse_args():
    assert selftest.parse_args(["--selftest", "out"]) == (Path("out"), selftest.DEFAULT_TIMEOUT)
    assert selftest.parse_args(["--selftest", "--timeout", "42", "x"]) == (Path("x"), 42.0)
    assert selftest.parse_args(["--timeout", "abc"]) == (Path("selftest"), selftest.DEFAULT_TIMEOUT)
    assert selftest.parse_args(["--timeout", "1"])[1] == 10.0  # jamais moins de 10 s


def test_import_is_light():
    code = ("import sys, wt_soundboard.selftest; "
            "print(sorted(m for m in ('scipy', 'PIL', 'sounddevice', 'tkinter') if m in sys.modules))")
    out = subprocess.run([sys.executable, "-c", code], cwd=str(ROOT), capture_output=True,
                         text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "[]"


def test_library_plan_depends_on_platform(monkeypatch):
    monkeypatch.setattr(selftest, "_is_windows", lambda: False)
    plan = dict(selftest.library_plan())
    assert plan["sv_ttk"] and plan["scipy.signal"] and not plan["pyaudiowpatch"]
    # la touche de tir a besoin des parties clavier et souris de pynput, pas de « pynput » seul
    assert plan["pynput.keyboard"] and plan["pynput.mouse"] and "pynput" not in plan
    assert not plan["pynput.keyboard._win32"]
    monkeypatch.setattr(selftest, "_is_windows", lambda: True)
    plan = dict(selftest.library_plan())
    assert plan["pyaudiowpatch"] and plan["proctap"] and plan["pycaw.utils"]
    assert plan["pynput.keyboard._win32"] and plan["pynput.mouse._win32"]


def _functions_report(tmp_path, monkeypatch) -> dict:
    """Seulement les étapes « sans fenêtre » de l'auto-test (pas l'appli)."""
    monkeypatch.setattr(selftest.SelfTest, "start_app", lambda self: False)
    code = selftest.main(["--selftest", str(tmp_path)])
    report = json.loads((tmp_path / "selftest.json").read_text("utf-8"))
    return {"code": code, "report": report, "steps": {s["name"]: s for s in report["steps"]}}


def test_each_function_is_tried_with_its_real_parts(tmp_path, monkeypatch):
    """Lecture d'un mp3 (les sons de GitHub), effet radio en direct, écoute du clavier et de la
    souris : un exe auquel il manquerait une pièce serait arrêté avant d'arriver chez le joueur."""
    pytest.importorskip("soundfile")
    pytest.importorskip("scipy")
    got = _functions_report(tmp_path, monkeypatch)
    steps = got["steps"]
    assert steps["lecture d'un son mp3"]["ok"] and steps["lecture d'un son mp3"]["required"]
    assert steps["effet radio en direct"]["ok"] and steps["effet radio en direct"]["required"]
    listen = steps["écoute du clavier et de la souris"]
    assert listen["required"] is selftest._is_windows()  # noqa: SLF001 - obligatoire sous Windows
    if listen["ok"]:
        assert all(name.startswith(("pynput.keyboard.", "pynput.mouse.")) for name in listen["backends"])
    if sys.platform == "win32":
        assert listen["ok"] and listen["backends"] == ["pynput.keyboard._win32", "pynput.mouse._win32"]


def _marker_step(tmp_path, monkeypatch, unpacked=None) -> dict:
    from wt_soundboard import tempclean

    if unpacked is not None:  # comme dans l'exe : sys._MEIPASS = son dossier déballé
        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "_MEIPASS", str(unpacked), raising=False)
    assert (tempclean.own_folder() is None) is (unpacked is None)
    test = selftest.SelfTest(tmp_path / "rapport")
    (tmp_path / "rapport").mkdir(parents=True)
    test.exe_marker()
    return {s["name"]: s for s in test.report.data["steps"]}["fichier témoin dans l'exe"]


def test_selftest_checks_the_marker_file_of_the_exe(tmp_path, monkeypatch):
    """Sans le fichier témoin (--add-data oublié), l'appli ne reconnaîtrait jamais ses restes
    dans %TEMP% : l'exe est arrêté par son auto-test."""
    from wt_soundboard import tempclean

    step = _marker_step(tmp_path, monkeypatch)  # depuis le code source : le fichier du dépôt
    assert step["ok"] and step["required"]
    good = tmp_path / "_MEI100"
    good.mkdir()
    shutil.copy2(tempclean.MARKER_SOURCE, good / tempclean.MARKER_NAME)
    step = _marker_step(tmp_path / "a", monkeypatch, good)
    assert step["ok"] and step["folder"] == str(good)


def test_an_exe_without_its_marker_file_fails_its_selftest(tmp_path, monkeypatch):
    bad = tmp_path / "_MEI200"
    bad.mkdir()
    step = _marker_step(tmp_path, monkeypatch, bad)
    assert step["required"] and not step["ok"] and "--add-data" in step["error"]
    assert "fichier témoin dans l'exe" in [
        s["name"] for s in _functions_report(tmp_path / "b", monkeypatch)["report"]["steps"]]


def test_a_missing_mp3_reader_gives_exit_code_1(tmp_path, monkeypatch):
    from wt_soundboard import clips

    def broken(path):
        raise clips.ClipError("Impossible de lire « essai.mp3 »")

    monkeypatch.setattr(clips, "load_clip", broken)
    got = _functions_report(tmp_path, monkeypatch)
    assert got["code"] == 1
    assert "lecture d'un son mp3" in got["report"]["failed_required"]
    assert not got["steps"]["lecture d'un son mp3"]["ok"]


def test_a_listener_that_dies_does_not_block_the_selftest(tmp_path, monkeypatch):
    """L'écoute du clavier meurt avant d'être prête (crochet refusé par Windows) : pynput
    attendrait pour toujours. L'étape échoue vite, et la suite de l'auto-test continue."""
    import threading

    try:
        from pynput import keyboard
    except ImportError:
        pytest.skip("pynput ne marche pas ici (pas d'écran)")

    class Dead(keyboard.Listener):
        def _run(self):
            raise RuntimeError("crochet refusé")

    monkeypatch.setattr(keyboard, "Listener", Dead)
    monkeypatch.setattr(selftest, "LISTEN_READY_TIMEOUT", 1.0, raising=False)
    monkeypatch.setattr(threading, "excepthook", lambda args: None)  # (l'erreur voulue du fil)
    test = selftest.SelfTest(tmp_path)
    runner = threading.Thread(target=test.functions, daemon=True)
    runner.start()
    runner.join(20)
    assert not runner.is_alive(), "l'auto-test reste bloqué sur l'écoute du clavier"
    steps = {s["name"]: s for s in test.report.data["steps"]}
    listen = steps["écoute du clavier et de la souris"]
    assert not listen["ok"] and "ne démarre pas" in listen["error"]


@pytest.mark.skipif(not _has_display(), reason="pas d'écran")
def test_selftest_runs_the_whole_app(tmp_path):
    out = tmp_path / "rapport"
    proc = subprocess.run([sys.executable, str(ROOT / "run.py"), "--selftest", str(out)],
                          cwd=str(tmp_path), env=_env(tmp_path), capture_output=True, text=True,
                          encoding="utf-8", timeout=400)
    report = json.loads((out / "selftest.json").read_text("utf-8"))
    failed = [s for s in report["steps"] if not s["ok"]]
    assert proc.returncode == 0, (proc.stdout, proc.stderr, failed)
    assert report["ok"] is True and report["finished"] is True and not report["timed_out"]
    names = [s["name"] for s in report["steps"]]
    for title in ("Accueil", "Mes sons", "Son du jeu", "Boutons", "Ma voix", "Artillerie",
                  "Réglages", "Aide"):
        assert f"page {title}" in names
        assert (out / "page_{}.png".format(
            {"Accueil": "home", "Mes sons": "sounds", "Son du jeu": "capture",
             "Boutons": "pads", "Ma voix": "voice", "Artillerie": "artillery",
             "Réglages": "settings", "Aide": "help"}[title])).stat().st_size > 1000
    for window in ("enregistrer ma voix", "éditeur de son", "nouveau modèle d'image",
                   "mesure sur la carte", "mini-fenêtre"):
        assert f"fenêtre {window}" in names and f"fermeture {window}" in names
    for step in ("effet sonore sur un son de synthèse", "lecture d'un son mp3", "effet radio en direct",
                 "écoute du clavier et de la souris", "écrire et relire un son",
                 "calcul d'artillerie", "états audio (sans exiger de carte son)",
                 "bibliothèques obligatoires", "fermeture de l'appli"):
        assert step in names
    assert report["libraries"]["sv_ttk"]["present"] and report["libraries"]["scipy.signal"]["present"]
    assert "pyaudiowpatch" in report["libraries"]  # absente ici : notée, pas obligatoire
    assert report["versions"]["wt_soundboard"] == wt_soundboard.__version__
    assert report["app_errors"] == [] and report["thread_violations"] == []
    assert (out / "wt_soundboard.log").exists()
    assert "TOUT EST BON" in proc.stdout
    assert not (tmp_path / "jamais").exists()  # rien écrit ailleurs que dans le dossier donné


@pytest.mark.skipif(not _has_display(), reason="pas d'écran")
def test_missing_required_library_gives_exit_code_1(tmp_path, monkeypatch):
    monkeypatch.setattr(selftest, "COMMON_LIBS",
                        selftest.COMMON_LIBS + [("module_qui_n_existe_pas", True)])
    monkeypatch.setattr(selftest.SelfTest, "start_app", lambda self: False)
    assert selftest.main(["--selftest", str(tmp_path)]) == 1
    report = json.loads((tmp_path / "selftest.json").read_text("utf-8"))
    assert report["ok"] is False and report["failed_required"] == ["bibliothèques obligatoires"]
    assert report["libraries"]["module_qui_n_existe_pas"]["present"] is False


@pytest.mark.skipif(not _has_display(), reason="pas d'écran")
def test_stuck_selftest_stops_and_writes_its_report(tmp_path):
    script = textwrap.dedent(f"""
        import sys, time
        sys.path.insert(0, {str(ROOT)!r})
        from wt_soundboard import selftest
        selftest.SelfTest.effects = lambda self: time.sleep(60)   # une étape bloquée
        raise SystemExit(selftest.main(["--selftest", {str(tmp_path)!r}, "--timeout", "10"]))
    """)
    proc = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True,
                          timeout=60, env=_env(tmp_path))
    assert proc.returncode == 1
    report = json.loads((tmp_path / "selftest.json").read_text("utf-8"))
    assert report["timed_out"] is True and report["ok"] is False
    assert report["steps"][-1]["name"] == "délai dépassé"


def test_requirements_never_take_a_new_major_version():
    """Chaque bibliothèque a une borne haute (prochaine version majeure), pour qu'une version qui
    casse tout n'arrive pas chez le joueur sans avoir été essayée : requirements-lock.txt (les
    versions exactes de l'exe publié) est refait dans ces bornes. pycaw est numérotée par dates :
    pas de version majeure."""
    import re

    lines = [line.split("#", 1)[0].strip()
             for line in (ROOT / "requirements.txt").read_text("utf-8").splitlines()]
    lines = [line for line in lines if line]
    assert len(lines) >= 10
    for line in lines:
        spec = line.split(";", 1)[0].replace(" ", "")
        name = re.match(r"[A-Za-z0-9_.-]+", spec).group(0)
        if name == "pycaw":
            continue
        assert "==" in spec or re.search(r"<\d", spec), f"{name} sans borne haute : {line}"
        assert re.search(r">=\d|==\d", spec), f"{name} sans version minimum : {line}"
