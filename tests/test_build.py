"""Fabrication et vérification de l'exe : icône, version, travaux de la CI, bureau de la machine
d'essai. Rien de lourd ici (ni Tk, ni son) : ce fichier tourne partout."""
from __future__ import annotations

import ast
import ctypes
import importlib.util
import io
import json
import struct
import subprocess
import sys
import tarfile
import zlib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "build.yml"


def _load_tool(name: str):
    path = ROOT / "tools" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"outil_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _png_pixels(data: bytes) -> tuple[int, list[list[tuple[int, ...]]]]:
    """Lit un PNG RGBA 8 bits sans filtre (celui de make_icon)."""
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    pos, idat, size = 8, b"", 0
    while pos < len(data):
        (length,), kind = struct.unpack(">I", data[pos:pos + 4]), data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + length]
        if kind == b"IHDR":
            size, height, depth, color = struct.unpack(">IIBB", body[:10])
            assert (height, depth, color) == (size, 8, 6)
        elif kind == b"IDAT":
            idat += body
        pos += 12 + length
    raw = zlib.decompress(idat)
    rows, stride = [], 1 + 4 * size
    for y in range(size):
        line = raw[y * stride:(y + 1) * stride]
        assert line[0] == 0
        rows.append([tuple(line[1 + 4 * x:5 + 4 * x]) for x in range(size)])
    return size, rows


def _ico_images(data: bytes) -> dict[int, bytes]:
    reserved, kind, count = struct.unpack("<HHH", data[:6])
    assert (reserved, kind) == (0, 1)
    images = {}
    for i in range(count):
        w, h, _colors, _res, planes, bits, length, offset = struct.unpack(
            "<BBBBHHII", data[6 + 16 * i:22 + 16 * i])
        assert w == h and (planes, bits) == (1, 32)
        images[w or 256] = data[offset:offset + length]
    return images


# ---------------------------------------------------------------- icône de l'exe
def test_the_app_has_its_own_icon_file():
    """assets/icon.ico : 7 tailles, et c'est bien le dessin de tools/make_icon.py."""
    tool = _load_tool("make_icon")
    images = _ico_images((ROOT / "assets" / "icon.ico").read_bytes())
    assert sorted(images) == [16, 24, 32, 48, 64, 128, 256]
    for size, png in images.items():
        read, rows = _png_pixels(png)
        assert read == size
        assert rows == [list(row) for row in tool.pixels(size)], f"{size} px : à refaire"
    # le dessin : coins transparents, fond sombre, haut-parleur bleu
    _size, rows = _png_pixels(images[256])
    assert rows[0][0][3] == 0 and rows[128][10] == (0x1C, 0x1C, 0x1C, 255)
    assert rows[128][60] == (0x57, 0xC8, 0xFF, 255)


def test_make_icon_writes_a_new_file(tmp_path):
    tool = _load_tool("make_icon")
    target = tmp_path / "sous-dossier" / "icone.ico"
    assert tool.main([str(target)]) == 0
    assert sorted(_ico_images(target.read_bytes())) == [16, 24, 32, 48, 64, 128, 256]


def test_both_exe_recipes_give_the_icon_and_the_version():
    """build.yml (CI) et build_exe.bat (à la maison) fabriquent le même exe."""
    for text in (WORKFLOW.read_text("utf-8"), (ROOT / "build_exe.bat").read_text("utf-8")):
        assert "--icon assets/icon.ico" in text
        assert "--version-file wt_soundboard/_version_info.txt" in text
        assert "write_build_info.py" in text
    assert "write_build_info.py --version-seule" in (ROOT / "build_exe.bat").read_text("utf-8")


def test_batch_files_have_windows_line_ends():
    """Un .bat avec des fins de ligne Linux, des accents et « chcp 65001 » est mal lu par
    cmd.exe (mesuré sur la machine Windows : « '001' is not recognized… », rien n'est
    fabriqué). Voir aussi .gitattributes et l'essai suivant."""
    for name in ("build_exe.bat", "lancer.bat"):
        data = (ROOT / name).read_bytes()
        assert data.count(b"\n") == data.count(b"\r\n") > 0, name


def test_batch_files_take_python_3_12_first():
    """L'exe publié est fait avec Python 3.12 (build.yml). Avec « py -3 », une machine qui a
    aussi un Python plus récent le prend (3.15 sur la machine Windows de GitHub) : proc-tap
    n'y a pas sa partie native, et l'auto-test de l'exe fait à la maison échoue (mesuré)."""
    workflow = WORKFLOW.read_text("utf-8")
    assert workflow.count('python-version: "3.12"') >= 2
    for name in ("build_exe.bat", "lancer.bat"):
        lines = (ROOT / name).read_text("utf-8").splitlines()
        assert "where py >nul 2>nul && py -3.12 -c \"\" >nul 2>nul && set PY=py -3.12" in lines, name
        assert "where py >nul 2>nul && set PY=py -3" in lines, name  # repli : le plus récent
        first = lines.index("where py >nul 2>nul && set PY=py -3")
        assert lines.index("where py >nul 2>nul && py -3.12 -c \"\" >nul 2>nul && set PY=py -3.12") > first
        assert not any("(set PY=py -3)" in line for line in lines), name
    bat = (ROOT / "build_exe.bat").read_text("utf-8")
    assert "sys.version_info[:2] != (3, 12)" in bat  # un vieux .venv d'un autre Python : il le dit


def _git(*args: str) -> subprocess.CompletedProcess:
    try:
        done = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        pytest.skip("git introuvable")
    if done.returncode != 0:
        pytest.skip(f"pas un dépôt git : {done.stderr[:200]!r}")
    return done


def test_batch_files_keep_windows_line_ends_whoever_copies_them():
    """.gitattributes : un .bat sort TOUJOURS du dépôt avec des fins de ligne Windows, même
    s'il a été modifié sous Linux, quel que soit le réglage git de la copie, et dans le ZIP
    de GitHub, qui suit .gitattributes comme « git archive » (vérifié sur 3 projets publics :
    gradlew.bat rangé en LF, en CRLF dans le ZIP)."""
    for name in ("build_exe.bat", "lancer.bat"):
        attrs = _git("check-attr", "text", "eol", "--", name).stdout.decode()
        assert f"{name}: text: set" in attrs and f"{name}: eol: crlf" in attrs, attrs
        data = _git("archive", "--format=tar", "HEAD", "--", name).stdout
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            body = tar.extractfile(name).read()
        assert body.count(b"\n") == body.count(b"\r\n") > 0, name


# ---------------------------------------------------------------- LISEZ-MOI
def _constant(module: str, name: str) -> str:
    """Un texte de l'interface, lu dans le code sans l'importer (pas de Tk ici)."""
    tree = ast.parse((ROOT / module).read_text("utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == name for t in node.targets):
            return ast.literal_eval(node.value)
    raise AssertionError(f"{name} introuvable dans {module}")


def test_readme_names_the_buttons_like_the_app():
    """Le LISEZ-MOI dit les mêmes noms que les boutons (le joueur les cherche à l'écran)."""
    readme = (ROOT / "README.md").read_text("utf-8")
    sounds = (ROOT / "wt_soundboard" / "ui" / "pages" / "sounds.py").read_text("utf-8")
    sync = _constant("wt_soundboard/ui/pages/sounds.py", "SYNC_TEXT")
    assert f"**{sync}**" in readme
    assert 'text="Partager mes sons…"' in sounds and "**Partager mes sons…**" in readme
    assert '"Tout remettre"' in sounds and "**Tout remettre**" in readme
    assert 'text="Remettre"' in sounds and "**Remettre**" in readme  # une voix à la fois
    assert 'text="🗑 Corbeille"' in sounds and "**🗑 Corbeille**" in readme
    # le petit LISEZ-MOI du dossier des sons dit les mêmes noms
    folder = (ROOT / "sounds" / "README.txt").read_text("utf-8")
    for name in (sync, "Partager mes sons…", "🗑 Corbeille", "Remettre", "Tout remettre"):
        assert f"« {name} »" in folder, name
    for old in ("Déposer des sons sur GitHub", "🔄 GitHub**", "Réinstalle"):
        assert old not in readme, old
    # le même chemin de Windows que l'Accueil (GeForce Now : où choisir le micro)
    where = _constant("wt_soundboard/ui/pages/home.py", "SOUND_SETTINGS")
    assert "haut-parleur" in where and "Paramètres du son" in where
    assert "**Paramètres du son** → **Entrée**" in readme
    # tout effacer : appli fermée d'abord (une appli ouverte tient ses fichiers)
    assert "Pour tout effacer : ferme l'appli" in readme
    assert readme.count("fenêtré sans bordure") >= 1


def test_readme_keys_are_the_keys_of_the_app():
    """Le tableau des touches du LISEZ-MOI dit les touches de départ de l'appli, y compris
    « Couper tous les sons » (sans elle, une musique de bouton ne s'arrête pas en jeu)."""
    sys.path.insert(0, str(ROOT))
    from wt_soundboard import config

    readme = (ROOT / "README.md").read_text("utf-8")
    # seulement les lignes du tableau des touches : une ligne vide le coupe, et ce qui suit
    # s'affiche alors en texte brut, avec ses « | » (vu sur GitHub)
    lines = readme.splitlines()
    start = lines.index("| Touche | Ce qu'elle fait |")
    table = []
    for line in lines[start + 2:]:
        if not line.startswith("|"):
            break
        table.append(line)
    rows = {line.split("|")[2].strip(): line.split("|")[1].strip()
            for line in table if line.count("|") == 3}
    keys = config.DEFAULTS["hotkeys"]
    for name, what in (("play", "Jouer un son tout de suite"), ("toggle", "Pause / reprise"),
                       ("next_nation", "Nation suivante")):
        assert rows.get(what) == f"**{keys[name].upper()}**", (name, rows.get(what))
    stop = rows.get("Couper tous les sons (une musique de bouton…)")
    assert stop == (f"**{keys['stop'].upper()}**" if keys["stop"] else "*(aucune au départ)*")
    # sur un portable, F1 à F12 règlent souvent le son d'abord : il faut Fn
    assert "**Fn**" in readme


# ---------------------------------------------------------------- nom et version de l'exe
class _Node:
    def __init__(self, *args, **kwargs):
        self.args, self.kwargs = args, kwargs


def _read_version_info(text: str) -> dict:
    names = ("VSVersionInfo", "FixedFileInfo", "StringFileInfo", "StringTable", "StringStruct",
             "VarFileInfo", "VarStruct")
    tree = eval(text, {name: type(name, (_Node,), {}) for name in names})  # noqa: S307
    table = tree.kwargs["kids"][0].args[0][0]
    return {"ffi": tree.kwargs["ffi"].kwargs, "lang": table.args[0],
            "strings": {s.args[0]: s.args[1] for s in table.args[1]}}


def test_version_info_names_the_exe(tmp_path, monkeypatch):
    tool = _load_tool("write_build_info")
    monkeypatch.setattr(tool, "TARGET", tmp_path / "_build.py")
    version = tool.app_version()
    assert version == __import__("wt_soundboard").__version__
    assert tool.main(["ABCDEF0123456789"]) == 0
    info = _read_version_info((tmp_path / "_version_info.txt").read_text("utf-8"))
    numbers = tool.version_numbers(version)
    assert info["ffi"]["filevers"] == numbers == info["ffi"]["prodvers"] and len(numbers) == 4
    assert info["lang"] == "040C04B0"  # français
    strings = info["strings"]
    assert strings["FileDescription"] == strings["ProductName"] == "WT Soundboard"
    assert strings["OriginalFilename"] == "WTSoundboard.exe"
    assert strings["ProductVersion"] == f"{version} (abcdef0)"
    assert (tmp_path / "_build.py").exists()


def test_version_only_keeps_a_home_made_exe_in_dev(tmp_path, monkeypatch):
    tool = _load_tool("write_build_info")
    monkeypatch.setattr(tool, "TARGET", tmp_path / "_build.py")
    assert tool.main(["--version-seule"]) == 0
    info = _read_version_info((tmp_path / "_version_info.txt").read_text("utf-8"))
    assert info["strings"]["ProductVersion"] == tool.app_version()
    assert not (tmp_path / "_build.py").exists()  # pas de sha : l'exe reste « dev »


def test_version_numbers_fit_windows():
    tool = _load_tool("write_build_info")
    assert tool.version_numbers("2.0.1") == (2, 0, 1, 0)
    assert tool.version_numbers("3.1") == (3, 1, 0, 0)
    assert tool.version_numbers("1.2.3.4.5") == (1, 2, 3, 4)
    assert tool.version_numbers("99999.0") == (65535, 0, 0, 0)
    assert tool.app_version(Path("/introuvable/__init__.py")) == "0.0.0"


# ---------------------------------------------------------------- travaux de la CI
def test_ci_matrix_runs_every_test_file_once():
    tool = _load_tool("run_tests")
    entries = tool.entries()
    files = sorted(p.name for p in (ROOT / "tests").glob("test_*.py"))
    main = [e for e in entries if not e["ecran"]]
    seen = [Path(f).name for e in main for f in e["fichiers"]]
    assert sorted(seen) == files and len(seen) == len(set(seen))
    for entry in main:  # un fichier qui ouvre l'appli a sa machine à lui
        names = [Path(f).name for f in entry["fichiers"]]
        assert len(names) == 1 or not any(tool.opens_windows(n) for n in names)
    quick = [e for e in main if e["entree"] == tool.NO_WINDOW_ENTRY]
    assert len(quick) == 1 and len(quick[0]["fichiers"]) >= 10
    # 20 machines à la fois pour tout le dépôt : en laisser pour les essais à la main
    assert len(entries) <= 14
    matrix = json.loads(json.dumps(tool.matrix()))
    assert [m["entree"] for m in matrix["include"]] == [e["entree"] for e in entries]
    assert all(m["entree"].isascii() for m in matrix["include"])
    big = [e for e in entries if e["ecran"]]
    assert big and big[0]["ecran"] == "1920x1080"
    assert all((ROOT / f).is_file() for e in big for f in e["fichiers"])


def test_big_screen_entry_runs_a_real_test():
    """L'entrée « accueil 1920x1080 » prend une machine à chaque envoi : son essai doit exister
    et tourner pour de vrai sous Windows (sauté seulement sur un écran trop petit), sinon
    c'est une machine pour rien."""
    tool = _load_tool("run_tests")
    for entry in tool.BIG_SCREEN_ENTRIES:
        pattern = entry["options"][entry["options"].index("-k") + 1]
        for name in entry["fichiers"]:
            tree = ast.parse((ROOT / name).read_text("utf-8"))
            tests = [n for n in tree.body if isinstance(n, ast.FunctionDef)
                     and n.name.startswith("test_") and pattern in n.name]
            assert len(tests) == 1, (name, pattern)
            marks = " ".join(ast.unparse(d) for d in tests[0].decorator_list)
            assert "skip" not in marks and "win32" not in marks, marks
            body = ast.unparse(tests[0])
            assert "winfo_screenwidth" in body, "sauté seulement si l'écran est trop petit"


def test_ci_matrix_groups_new_quick_files(tmp_path):
    tool = _load_tool("run_tests")
    for name in ("test_ui_neuf.py", "test_selftest.py", "test_a.py", "test_b.py"):
        (tmp_path / name).write_text("", encoding="utf-8")
    names = {e["entree"]: e["fichiers"] for e in tool.entries(tmp_path)}
    assert names["test_ui_neuf.py"] == ["tests/test_ui_neuf.py"]
    assert names["test_selftest.py"] == ["tests/test_selftest.py"]
    assert names[tool.NO_WINDOW_ENTRY] == ["tests/test_a.py", "tests/test_b.py"]


def test_ci_workflow_uses_short_timeouts_and_a_read_only_token():
    text = WORKFLOW.read_text("utf-8")
    assert "--timeout 180" not in text and "--timeout 60" in text
    assert "tools/run_tests.py --matrice" in text and "--relance" in text
    yaml = pytest.importorskip("yaml")
    flow = yaml.safe_load(text)
    assert flow["permissions"] == {"contents": "read"}
    jobs = flow["jobs"]
    for name, job in jobs.items():
        writes = (job.get("permissions") or {}).get("contents") == "write"
        assert writes == (name == "build"), name  # seule la publication écrit
        for step in job["steps"]:
            if str(step.get("uses", "")).startswith("actions/checkout"):
                assert step.get("with", {}).get("persist-credentials") is False, name
    assert "matrix.ecran" in json.dumps(jobs["tests"]["steps"])


def test_ci_installs_the_frozen_versions_with_their_fingerprints():
    """Les essais ET l'exe publié prennent les versions exactes de requirements-lock.txt, avec
    leurs empreintes : une version nouvelle (ou piégée) d'une bibliothèque n'entre pas toute
    seule dans l'exe à l'envoi suivant (CONFIANCE-2)."""
    text = WORKFLOW.read_text("utf-8")
    assert "pip install -r requirements.txt" not in text
    assert text.count("pip install --require-hashes -r requirements-lock.txt") == 2
    yaml = pytest.importorskip("yaml")
    jobs = yaml.safe_load(text)["jobs"]
    for name in ("tests", "build"):
        runs = " ".join(str(step.get("run", "")) for step in jobs[name]["steps"])
        assert "--require-hashes -r requirements-lock.txt" in runs, name


def test_frozen_versions_match_the_requirements():
    """requirements-lock.txt a toutes les bibliothèques de requirements.txt (plus pyinstaller,
    pytest, pytest-timeout), chacune avec ses empreintes et dans les bornes de requirements.txt.
    Sinon : ``python tools/update_lock.py``."""
    tool = _load_tool("update_lock")
    lock = tool.pins((ROOT / "requirements-lock.txt").read_text("utf-8"))
    wanted = tool.requirement_names((ROOT / "requirements.txt").read_text("utf-8"))
    assert len(wanted) >= 10
    for name in wanted + [tool.canonical(n) for n in tool.EXTRA]:
        assert name in lock, f"{name} manque : python tools/update_lock.py"
    assert all(hashes >= 1 for _version, hashes in lock.values()), "empreintes manquantes"
    specifiers = pytest.importorskip("packaging.requirements")
    for line in (ROOT / "requirements.txt").read_text("utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        req = specifiers.Requirement(line)
        if req.marker is not None and not req.marker.evaluate({"sys_platform": "win32"}):
            continue
        version = lock[tool.canonical(req.name)][0]
        assert req.specifier.contains(version, prereleases=True), \
            f"{req.name} {version} hors de « {req.specifier} » : python tools/update_lock.py"


def test_update_lock_resolves_for_the_exe_machine():
    tool = _load_tool("update_lock")
    cmd = tool.command()
    assert cmd[:3] == ["uv", "pip", "compile"] and "--generate-hashes" in cmd
    assert cmd[cmd.index("--python-platform") + 1] == "windows"
    assert cmd[cmd.index("--python-version") + 1] == "3.12"
    assert "--upgrade" not in cmd and "--upgrade" in tool.command(upgrade=True)
    assert tool.requirement_names("# x\nPyAudioWPatch>=0.2; sys_platform == 'win32'\n\nsv_ttk\n") \
        == ["pyaudiowpatch", "sv-ttk"]


def test_run_tests_retries_only_what_failed(tmp_path, monkeypatch):
    """Un fichier raté une fois est relancé seul ; dedans, seuls les essais ratés (--lf)."""
    tool = _load_tool("run_tests")
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")  # pas de cache dans /tmp
    mark = tmp_path / "deja_rate"
    good = tmp_path / "test_bon.py"
    good.write_text(f"from pathlib import Path\ndef test_ok():\n"
                    f"    Path(r'{tmp_path}', 'bon.log').open('a').write('x')\n", encoding="utf-8")
    flaky = tmp_path / "test_capricieux.py"
    flaky.write_text(
        "from pathlib import Path\n"
        f"MARK = Path(r'{mark}')\n"
        f"def test_toujours_bon():\n    Path(r'{tmp_path}', 'voisin.log').open('a').write('x')\n"
        "def test_une_fois():\n"
        "    first = not MARK.exists()\n    MARK.touch()\n    assert not first\n",
        encoding="utf-8")
    summary = tmp_path / "resume.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert tool.main([str(good), str(flaky), "--relance"]) == 0
    assert (tmp_path / "bon.log").read_text() == "x"  # le fichier qui passe : une seule fois
    assert (tmp_path / "voisin.log").read_text() == "x"  # l'essai qui passait : pas rejoué
    assert "`test_capricieux.py` : passé au deuxième essai" in summary.read_text("utf-8")
    # sans --relance, un échec reste un échec ; et un échec qui revient aussi
    mark.unlink()
    assert tool.main([str(flaky)]) == 1
    always = tmp_path / "test_toujours.py"
    always.write_text("def test_ko():\n    assert False\n", encoding="utf-8")
    assert tool.main([str(always), "--relance", "--", "-p", "no:cacheprovider"]) == 1
    assert "`test_toujours.py` : encore en échec" in summary.read_text("utf-8")


def test_run_tests_retry_ignores_failures_noted_by_an_older_run(tmp_path, monkeypatch):
    """Un vieux cache de pytest (essai raté hier, qui passe aujourd'hui) ne doit pas faire croire
    que la relance a tout repassé : un essai qui plante le programme (comme un blocage coupé
    par --timeout) n'est noté nulle part, il faut alors relancer tout le fichier."""
    tool = _load_tool("run_tests")
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")  # cache ici
    crash = tmp_path / "test_plante.py"
    crash.write_text("import os\ndef test_hier():\n    pass\n"
                     "def test_plante():\n    os._exit(3)\n", encoding="utf-8")
    old = tmp_path / ".pytest_cache" / "v" / "cache"
    old.mkdir(parents=True)
    (old / "lastfailed").write_text(json.dumps({"test_plante.py::test_hier": True}),
                                    encoding="utf-8")
    assert tool.main([str(crash), "--relance"]) == 1


def test_run_tests_runs_a_ci_entry(monkeypatch, capsys):
    tool = _load_tool("run_tests")
    calls = []
    monkeypatch.setattr(tool, "run", lambda files, extra, retry=False: calls.append(
        (files, extra, retry)) or 0)
    assert tool.main(["--entree", "accueil 1920x1080", "--relance", "--", "--timeout", "60"]) == 0
    files, extra, retry = calls[0]
    assert [f.name for f in files] == ["test_ui_home.py"] and retry
    assert extra == ["--timeout", "60", "-k", "fits_the_default_window"]
    assert tool.main(["--entree", "n'existe pas"]) == 2
    assert tool.main(["--matrice"]) == 0
    assert json.loads(capsys.readouterr().out.strip())["include"]


def test_ci_listing_works_with_plain_python():
    """Le travail « liste » lance run_tests.py avec le Python d'Ubuntu, sans rien installer."""
    done = subprocess.run([sys.executable, "-I", str(ROOT / "tools" / "run_tests.py"), "--matrice"],
                          capture_output=True, text=True, cwd=ROOT, timeout=60)
    assert done.returncode == 0, done.stderr
    assert len(json.loads(done.stdout)["include"]) >= 3


# ---------------------------------------------------------------- essais à la main (win_run)
def test_win_run_counts_the_checks_in_progress():
    tool = _load_tool("win_run")
    asked = []

    def fetch(path):
        asked.append(path)
        return {"total_count": 2} if "in_progress" in path else {"total_count": 1}

    assert tool.busy_builds("moi/projet", fetch) == 3
    assert all("workflows/build.yml/runs" in p for p in asked)
    assert tool.busy_builds("moi/projet", lambda _p: {}) == 0  # GitHub ne répond pas
    assert tool.busy_builds("moi/projet", lambda _p: {"total_count": "?"}) == 0
    assert "20 machines" in tool.BUSY_TEXT.format(n=3)


# ---------------------------------------------------------------- bureau de la machine d'essai
class _FakeUser32:
    """Trois fenêtres d'autres programmes (la console de GitHub, le bureau, une fenêtre
    cachée), une de ce programme-ci et une déjà réduite."""

    def __init__(self, me: int):
        self.windows = {
            1: ("C:\\ProgramData\\GitHub\\HostedComputeAgent\\agent.exe", "ConsoleWindowClass",
                99, True, False),
            2: ("Program Manager", "Progman", 98, True, False),
            3: ("cachée", "X", 97, False, False),
            4: ("WT Soundboard", "TkTopLevel", me, True, False),
            5: ("déjà réduite", "X", 96, True, True),
            6: ("", "X", 95, True, False),
        }
        self.minimized: list[int] = []

    def EnumWindows(self, callback, _lparam):  # noqa: N802 - nom de l'API Windows
        for hwnd in self.windows:
            callback(hwnd, 0)
        return 1

    def IsWindowVisible(self, hwnd):  # noqa: N802
        return self.windows[hwnd][3]

    def IsIconic(self, hwnd):  # noqa: N802
        return self.windows[hwnd][4]

    def GetWindowTextLengthW(self, hwnd):  # noqa: N802
        return len(self.windows[hwnd][0])

    def GetWindowTextW(self, hwnd, buf, _size):  # noqa: N802
        buf.value = self.windows[hwnd][0]

    def GetClassNameW(self, hwnd, buf, _size):  # noqa: N802
        buf.value = self.windows[hwnd][1]

    def GetWindowThreadProcessId(self, hwnd, ref):  # noqa: N802
        ref._obj.value = self.windows[hwnd][2]

    def ShowWindow(self, hwnd, how):  # noqa: N802
        assert how == 6
        self.minimized.append(hwnd)


class _FakeKernel32:
    def GetCurrentProcessId(self):  # noqa: N802
        return 1234


def _conftest():
    spec = importlib.util.spec_from_file_location("conftest_copie", ROOT / "tests" / "conftest.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.skipif(not hasattr(ctypes, "CFUNCTYPE"), reason="ctypes sans fonctions de rappel")
def test_ci_desktop_is_tidied_only_on_github(monkeypatch):
    """Sur la machine d'essai de GitHub, la console de l'agent recouvre les fenêtres des
    essais : elle est réduite. Sur le PC de quelqu'un, rien n'est touché."""
    conftest = _conftest()
    user32 = _FakeUser32(me=1234)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    assert conftest.tidy_ci_desktop(user32, _FakeKernel32()) == [] and not user32.minimized
    monkeypatch.setenv("GITHUB_ACTIONS", "false")
    assert conftest.tidy_ci_desktop(user32, _FakeKernel32()) == [] and not user32.minimized
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    titles = conftest.tidy_ci_desktop(user32, _FakeKernel32())
    assert user32.minimized == [1]  # ni le bureau, ni nos fenêtres, ni les cachées
    assert titles == ["C:\\ProgramData\\GitHub\\HostedComputeAgent\\agent.exe"]
    monkeypatch.setattr(sys, "platform", "linux")
    assert conftest.tidy_ci_desktop(user32, _FakeKernel32()) == []
