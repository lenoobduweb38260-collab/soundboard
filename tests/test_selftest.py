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
    # et pas d'Internet : l'étape Internet est essayée à part, avec de fausses réponses
    env = dict(os.environ, PYTHONIOENCODING="utf-8", WT_SOUNDBOARD_DIR=str(tmp_path / "jamais"),
               WT_SOUNDBOARD_OFFLINE="1")
    env.pop(selftest.NETWORK_ENV, None)
    return env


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
    monkeypatch.setenv(selftest.OFFLINE_ENV, "1")
    monkeypatch.delenv(selftest.NETWORK_ENV, raising=False)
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


# ---------------------------------------------------------------- Internet (EXE-1)
def test_https_is_always_checked_even_without_internet(tmp_path, monkeypatch):
    """Un exe sans connexion sûre (ssl oublié) passait son auto-test : le joueur n'avait ensuite
    ni voix ni mise à jour, avec « pas d'internet ? » à l'écran. Cette étape ne demande rien au
    réseau : elle est obligatoire partout."""
    monkeypatch.setenv(selftest.OFFLINE_ENV, "1")
    monkeypatch.delenv(selftest.NETWORK_ENV, raising=False)
    test = selftest.SelfTest(tmp_path)
    test.internet()
    steps = {s["name"]: s for s in test.report.data["steps"]}
    https = steps["connexion sûre (https)"]
    assert https["required"] and https["ok"] and "OpenSSL" in https["openssl"]
    net = steps["Internet : voix et mise à jour"]
    assert net["ok"] and not net["required"] and "skipped" in net  # (essais : hors ligne)


def test_an_exe_without_https_fails_its_selftest(tmp_path, monkeypatch):
    import urllib.request

    monkeypatch.setenv(selftest.OFFLINE_ENV, "1")
    monkeypatch.setitem(sys.modules, "ssl", None)  # comme --exclude-module ssl
    test = selftest.SelfTest(tmp_path / "a")
    (tmp_path / "a").mkdir()
    test.internet()
    assert test.report.required_failures() == ["connexion sûre (https)"]
    assert "ssl manque" in test.report.data["steps"][0]["error"]
    monkeypatch.undo()
    monkeypatch.setenv(selftest.OFFLINE_ENV, "1")
    monkeypatch.delattr(urllib.request, "HTTPSHandler")
    test = selftest.SelfTest(tmp_path / "b")
    (tmp_path / "b").mkdir()
    test.internet()
    assert test.report.required_failures() == ["connexion sûre (https)"]


def test_network_errors_are_sorted_between_the_exe_and_github():
    import json as json_mod
    import socket
    import ssl
    import urllib.error

    warn, broken = "avertissement", "panne"
    limit = urllib.error.HTTPError("https://api.github.com/x", 403, "rate limit exceeded", {}, None)
    assert selftest.network_verdict(limit) == warn  # la limite de GitHub : pas l'exe
    assert selftest.network_verdict(urllib.error.HTTPError("u", 503, "x", {}, None)) == warn
    assert selftest.network_verdict(urllib.error.URLError(socket.timeout("timed out"))) == warn
    assert selftest.network_verdict(urllib.error.URLError(socket.gaierror(11001, "x"))) == warn
    assert selftest.network_verdict(TimeoutError()) == warn
    # ce que fait un exe sans ssl (mesuré sous Windows : « unknown url type: https »)
    assert selftest.network_verdict(urllib.error.URLError("unknown url type: https")) == broken
    assert selftest.network_verdict(
        urllib.error.URLError(ssl.SSLCertVerificationError(1, "certificate verify failed"))) == broken
    assert selftest.network_verdict(ssl.SSLError(1, "x")) == broken
    assert selftest.network_verdict(json_mod.JSONDecodeError("x", "<html>", 0)) == broken
    # connexion coupée en plein téléchargement : le réseau, pas l'exe (la publication ne doit
    # pas rater au hasard)
    import http.client

    assert selftest.network_verdict(http.client.IncompleteRead(b"abc", 100)) == warn
    assert selftest.network_verdict(http.client.RemoteDisconnected("x")) == warn
    assert selftest.network_verdict(ssl.SSLEOFError(8, "EOF occurred")) == warn
    assert selftest.network_verdict(urllib.error.URLError(ssl.SSLEOFError(8, "EOF"))) == warn


class _FakeGitHub:
    """Fausses réponses de GitHub : le dépôt, la liste des sons, une voix mp3, la version."""

    def __init__(self, tmp_path, failure=None, where=""):
        import soundfile

        from wt_soundboard import sync

        mp3 = tmp_path / "voix.mp3"
        soundfile.write(str(mp3), selftest.synth_voice(0.8, seed=2), selftest.SR, format="MP3")
        self.voice = mp3.read_bytes()
        self.sha = sync.git_blob_sha(self.voice)
        self.failure, self.where, self.asked = failure, where, []

    def __call__(self, url, timeout=None):
        self.asked.append(url)
        if self.where and self.where in url:
            raise self.failure
        if url.endswith("/releases/tags/latest"):
            return json.dumps({"target_commitish": "abcdef0", "published_at": "2026-12-22T10:00:00Z",
                               "assets": []}).encode()
        if "/git/trees/" in url:
            return json.dumps({"tree": [
                {"path": "sounds/usa/reload/voix_1.mp3", "type": "blob", "sha": self.sha},
                {"path": "sounds/README.txt", "type": "blob", "sha": "0" * 40}]}).encode()
        if url.endswith("/repos/" + selftest_repo()):
            return json.dumps({"default_branch": "main"}).encode()
        if url.endswith("/sounds/usa/reload/voix_1.mp3"):
            return self.voice
        raise AssertionError(url)


def selftest_repo():
    from wt_soundboard.config import DEFAULTS

    return DEFAULTS["github_repo"]


def _internet_step(tmp_path, monkeypatch, github, required):
    from wt_soundboard import sync, updater

    monkeypatch.setattr(sync, "_get", github)
    monkeypatch.setattr(updater, "_get", github)
    monkeypatch.delenv(selftest.OFFLINE_ENV, raising=False)
    if required:
        monkeypatch.setenv(selftest.NETWORK_ENV, "1")
    else:
        monkeypatch.delenv(selftest.NETWORK_ENV, raising=False)
    out = tmp_path / "rapport"
    out.mkdir(exist_ok=True)
    test = selftest.SelfTest(out)
    test.internet()
    return test, {s["name"]: s for s in test.report.data["steps"]}["Internet : voix et mise à jour"]


def test_internet_step_gets_a_voice_and_the_latest_version(tmp_path, monkeypatch):
    """La CI pose WT_SELFTEST_RESEAU=1 : liste des voix, une voix téléchargée ET relue (mp3),
    recherche de mise à jour. Tout passe par les vraies fonctions de l'appli."""
    pytest.importorskip("soundfile")
    github = _FakeGitHub(tmp_path)
    test, step = _internet_step(tmp_path, monkeypatch, github, required=True)
    assert step["required"] and step["ok"], step
    assert step["voices"] == 1 and step["voice"]["file"] == "usa/reload/voix_1.mp3"
    assert 0.7 < step["voice"]["seconds"] < 1.0
    assert step["update"]["date"] == "22/12/2026"
    assert any(u.startswith("https://raw.githubusercontent.com/") for u in github.asked)
    assert test.report.data["warnings"] == []


def test_github_limit_is_only_a_warning(tmp_path, monkeypatch):
    """60 demandes par heure sans jeton, adresses partagées entre machines de GitHub : un refus
    « limite » ne doit pas bloquer la publication au hasard."""
    import urllib.error

    pytest.importorskip("soundfile")
    limit = urllib.error.HTTPError("u", 403, "rate limit exceeded", {"X-RateLimit-Remaining": "0"},
                                   None)
    test, step = _internet_step(tmp_path, monkeypatch, _FakeGitHub(tmp_path, limit, "api.github"),
                                required=True)
    assert step["ok"] and len(step["warnings"]) == 2, step  # liste des voix, mise à jour
    assert "HTTPError" in step["warnings"][0]
    assert test.report.data["warnings"] == step["warnings"]
    assert test.report.required_failures() == []


@pytest.mark.parametrize("where", ["api.github", "raw.githubusercontent", "releases"])
def test_an_exe_that_cannot_open_https_fails_the_internet_step(tmp_path, monkeypatch, where):
    import urllib.error

    pytest.importorskip("soundfile")
    broken = urllib.error.URLError("unknown url type: https")
    test, step = _internet_step(tmp_path, monkeypatch, _FakeGitHub(tmp_path, broken, where),
                                required=True)
    assert not step["ok"] and "unknown url type" in step["error"], step
    assert test.report.required_failures() == ["Internet : voix et mise à jour"]
    # sans WT_SELFTEST_RESEAU (joueur sans Internet, PC d'un copain) : seulement noté
    test, step = _internet_step(tmp_path, monkeypatch, _FakeGitHub(tmp_path, broken, where),
                                required=False)
    assert not step["ok"] and not step["required"] and test.report.required_failures() == []


def test_a_voice_that_does_not_decode_fails_the_internet_step(tmp_path, monkeypatch):
    from wt_soundboard import clips

    pytest.importorskip("soundfile")

    def broken(path):
        raise clips.ClipError("Impossible de lire « voix.mp3 »")

    monkeypatch.setattr(clips, "load_clip", broken)
    _test, step = _internet_step(tmp_path, monkeypatch, _FakeGitHub(tmp_path), required=True)
    assert not step["ok"] and "Impossible de lire" in step["error"]


def test_a_voice_that_is_not_the_announced_file_fails_the_internet_step(tmp_path, monkeypatch):
    """La voix reçue doit avoir l'empreinte annoncée par GitHub (sinon : mauvaise lecture)."""
    pytest.importorskip("soundfile")
    github = _FakeGitHub(tmp_path)
    github.sha = "0" * 40
    _test, step = _internet_step(tmp_path, monkeypatch, github, required=True)
    assert not step["ok"] and "pas celui annoncé" in step["error"], step


# ---------------------------------------------------------------- vrai appareil son
class _FakeMixer:
    def __init__(self, sound_comes_out=True):
        self.cable = object()
        self.cable_name = "CABLE Input (VB-Audio Virtual Cable)"
        self.played, self.out = [], 0.0
        self.sound_comes_out = sound_comes_out

    def play_array(self, x, sr, *, to_mic=True, to_monitor=True, volume=1.0):
        self.played.append((len(x), sr, to_mic, to_monitor))
        self.out = 0.4 if self.sound_comes_out else 0.0
        return len(x) / sr

    def levels(self):
        return {"out": self.out}


class _FakeCapture:
    def __init__(self):
        self.running, self.error, self.device, self.calls = False, None, "Haut-parleurs", []

    def start(self):
        self.calls.append("start")
        self.running = True

    def stop(self):
        self.calls.append("stop")
        self.running = False

    def snapshot(self, seconds=None):
        import numpy as np

        return np.zeros(48000, np.float32), 48000


class _Cable:
    def __init__(self):
        self.mic_volume = 1.0


class _NoisyMicMixer(_FakeMixer):
    """Le vrai micro passe dans le faux : un bruit de fond (ou la voix du joueur) y fait déjà
    du niveau, que le son joué sorte ou non."""

    def __init__(self, sound_comes_out):
        super().__init__(sound_comes_out)
        self.cable = _Cable()

    def levels(self):
        mic = 0.3 if self.cable.mic_volume > 0 else 0.0
        return {"out": max(mic, self.out)}


def _audio_steps(tmp_path, audio, capture):
    from types import SimpleNamespace

    tmp_path.mkdir(parents=True, exist_ok=True)
    test = selftest.SelfTest(tmp_path)
    test.app = SimpleNamespace(engine=SimpleNamespace(audio=audio), capture=capture,
                               capture_reason="", errors=[], update=lambda: None)
    test.real_audio()
    return {s["name"]: s for s in test.report.data["steps"]}


def test_with_a_fake_mic_a_sound_really_goes_into_it(tmp_path, monkeypatch):
    """Avec VB-Cable (machine d'essai, PC du joueur) : un son joué dans le faux micro doit en
    ressortir, et le son du PC s'écouter ; sans appareil son (machine qui fabrique l'exe), les
    deux étapes sont sautées. Jamais obligatoires."""
    monkeypatch.setattr(selftest, "LOOPBACK_SECONDS", 0.05)
    monkeypatch.setattr(selftest, "CABLE_QUIET_SECONDS", 0.05)
    audio, capture = _FakeMixer(), _FakeCapture()
    steps = _audio_steps(tmp_path, audio, capture)
    played = steps["son joué dans le faux micro"]
    assert played["ok"] and not played["required"] and played["peak"] == 0.4
    assert audio.played and audio.played[0][2:] == (True, False)  # dans le micro seulement
    heard = steps["écoute du son du PC"]
    assert heard["ok"] and heard["samples"] == 48000 and capture.calls == ["start", "stop"]
    monkeypatch.setattr(selftest, "CABLE_PLAY_TIMEOUT", 0.2)
    steps = _audio_steps(tmp_path / "x", _FakeMixer(sound_comes_out=False), _FakeCapture())
    assert not steps["son joué dans le faux micro"]["ok"]
    assert "pas sorti" in steps["son joué dans le faux micro"]["error"]
    none = _FakeMixer()
    none.cable = None
    steps = _audio_steps(tmp_path / "y", none, _FakeCapture())
    assert all(s["ok"] and "skipped" in s for s in steps.values()) and not none.played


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


def test_the_real_mic_does_not_pass_for_the_sound_in_the_fake_mic(tmp_path, monkeypatch):
    """Le niveau du faux micro compte aussi le vrai micro : coupé le temps de l'essai (puis
    remis), sinon un bruit de fond faisait passer un son qui n'est jamais sorti."""
    monkeypatch.setattr(selftest, "CABLE_PLAY_TIMEOUT", 0.2)
    monkeypatch.setattr(selftest, "CABLE_QUIET_SECONDS", 0.05)
    monkeypatch.setattr(selftest, "LOOPBACK_SECONDS", 0.05)
    silent = _NoisyMicMixer(sound_comes_out=False)
    steps = _audio_steps(tmp_path / "a", silent, _FakeCapture())
    played = steps["son joué dans le faux micro"]
    assert not played["ok"] and "pas sorti" in played["error"], played
    assert silent.cable.mic_volume == 1.0  # remis comme avant
    loud = _NoisyMicMixer(sound_comes_out=True)
    steps = _audio_steps(tmp_path / "b", loud, _FakeCapture())
    assert steps["son joué dans le faux micro"]["ok"] and loud.cable.mic_volume == 1.0
