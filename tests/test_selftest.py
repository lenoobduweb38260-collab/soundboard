"""Auto-test (``python run.py --selftest DOSSIER``) : il tourne en entier ici sous Xvfb."""

from __future__ import annotations

import json
import os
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
            "print(sorted(m for m in ('scipy', 'cv2', 'sounddevice', 'tkinter') if m in sys.modules))")
    out = subprocess.run([sys.executable, "-c", code], cwd=str(ROOT), capture_output=True,
                         text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "[]"


def test_library_plan_depends_on_platform(monkeypatch):
    monkeypatch.setattr(selftest, "_is_windows", lambda: False)
    plan = dict(selftest.library_plan())
    assert plan["sv_ttk"] and plan["scipy.signal"] and not plan["pyaudiowpatch"]
    monkeypatch.setattr(selftest, "_is_windows", lambda: True)
    plan = dict(selftest.library_plan())
    assert plan["pyaudiowpatch"] and plan["proctap"] and plan["pycaw.utils"]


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
    for step in ("effet sonore sur un son de synthèse", "écrire et relire un son",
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
