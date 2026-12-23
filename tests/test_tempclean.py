"""Ménage des restes de l'exe dans le dossier temporaire (``wt_soundboard/tempclean.py``).

Un faux dossier TEMP avec des dossiers ``_MEI…`` : à nous et vieux (effacé), à un autre
programme (gardé), le nôtre (gardé), tenu par une autre copie qui tourne (gardé, en entier),
récent (gardé). Sous Windows, le verrou est un vrai fichier ouvert ou une vraie DLL chargée."""
from __future__ import annotations

import inspect
import os
import shutil
import sys
import time
from pathlib import Path

import pytest

from wt_soundboard import tempclean

ROOT = Path(__file__).resolve().parent.parent
OLD = 2 * 24 * 3600  # deux jours


def _unpacked(temp: Path, name: str, *, ours: bool = True, age: float = OLD,
              marker: str | None = None) -> Path:
    """Un faux dossier déballé par PyInstaller (quelques fichiers, des sous-dossiers)."""
    folder = temp / name
    (folder / "sv_ttk" / "theme").mkdir(parents=True)
    (folder / "python312.dll").write_bytes(b"MZ" + b"\0" * 100)
    (folder / "sv_ttk" / "theme" / "dark.tcl").write_text("# thème", encoding="utf-8")
    (folder / "base_library.zip").write_bytes(b"PK")
    if ours:
        text = marker if marker is not None else tempclean.MARKER_SOURCE.read_text("utf-8")
        (folder / tempclean.MARKER_NAME).write_text(text, encoding="utf-8")
    _make_old(folder, age)
    return folder


@pytest.fixture
def held(monkeypatch):
    """Les fichiers témoins gardés ouverts par hold() pendant l'essai : refermés à la fin."""
    opened: list = []
    monkeypatch.setattr(tempclean, "_held", opened)
    yield opened
    for marker in opened:
        marker.close()


def _make_old(folder: Path, age: float) -> None:
    when = time.time() - age
    for path in [*folder.rglob("*"), folder]:
        os.utime(path, (when, when))


def _files(folder: Path) -> list[str]:
    return sorted(str(p.relative_to(folder)) for p in folder.rglob("*"))


# ---------------------------------------------------------------- fichier témoin
def test_marker_file_is_in_the_repository_and_recognised():
    assert tempclean.MARKER_SOURCE == ROOT / "assets" / tempclean.MARKER_NAME
    assert tempclean.is_ours(ROOT / "assets")
    first = tempclean.MARKER_SOURCE.read_text("utf-8").splitlines()[0]
    assert first == tempclean.MARKER_ID


def test_both_exe_recipes_put_the_marker_in_the_exe():
    """build.yml (CI) et build_exe.bat (à la maison) : le même --add-data, à la racine du
    dossier déballé (là où tempclean le cherche)."""
    wanted = f"--add-data assets/{tempclean.MARKER_NAME}:."
    workflow = (ROOT / ".github" / "workflows" / "build.yml").read_text("utf-8")
    batch = (ROOT / "build_exe.bat").read_text("utf-8")
    for text in (workflow, batch):
        assert wanted in text
        assert text.index(wanted) < text.index("run.py")  # dans la commande pyinstaller


def test_a_file_with_the_same_name_but_other_content_is_not_ours(tmp_path):
    (tmp_path / tempclean.MARKER_NAME).write_text("autre-programme\n", encoding="utf-8")
    assert not tempclean.is_ours(tmp_path)
    assert not tempclean.is_ours(tmp_path / "absent")
    (tmp_path / tempclean.MARKER_NAME).write_bytes(b"")
    assert not tempclean.is_ours(tmp_path)


# ---------------------------------------------------------------- ménage
def test_clean_removes_only_our_old_leftovers(tmp_path):
    ours_old = _unpacked(tmp_path, "_MEI00001c902")
    ours_old2 = _unpacked(tmp_path, "_MEI123456")
    other = _unpacked(tmp_path, "_MEI000023242", ours=False)  # autre programme PyInstaller
    fake = _unpacked(tmp_path, "_MEI777", marker="autre-programme\n")  # même nom de témoin
    mine = _unpacked(tmp_path, "_MEI999")  # celui de l'appli qui tourne
    young = _unpacked(tmp_path, "_MEI555", age=60)  # une autre copie se déballe peut-être
    not_mei = _unpacked(tmp_path, "MonDossier")  # pas un dossier déballé
    (tmp_path / "_MEI42").write_text("un fichier, pas un dossier", encoding="utf-8")
    removed = tempclean.clean(tmp_path, mine)
    assert sorted(removed) == ["_MEI00001c902", "_MEI123456"]
    assert not ours_old.exists() and not ours_old2.exists()
    for kept in (other, fake, mine, young, not_mei):
        assert kept.is_dir() and len(_files(kept)) >= 5, kept.name
    assert (tmp_path / "_MEI42").is_file()
    assert not list(tmp_path.glob("*" + tempclean.TRASH_SUFFIX))


def test_own_folder_is_kept_even_written_differently(tmp_path):
    mine = _unpacked(tmp_path, "_MEI31337")
    other_spelling = Path(str(tmp_path) + os.sep + "." + os.sep + "_MEI31337")
    assert tempclean.clean(tmp_path, other_spelling) == []
    assert mine.is_dir()


def test_a_folder_held_by_a_running_copy_is_left_whole(tmp_path):
    """Renommage refusé (sous Windows : un fichier ouvert ou une DLL chargée dedans) : rien
    n'est effacé, pas même les fichiers qui ne sont pas tenus (thème, témoin…)."""
    held = _unpacked(tmp_path, "_MEI2024")
    free = _unpacked(tmp_path, "_MEI2025")
    before = _files(held)
    calls = []

    def rename(source, target):
        calls.append(Path(source).name)
        if Path(source) == held:
            raise PermissionError(32, "Le processus ne peut pas accéder au fichier")
        os.rename(source, target)

    assert tempclean.clean(tmp_path, None, rename=rename) == ["_MEI2025"]
    assert sorted(calls) == ["_MEI2024", "_MEI2025"]
    assert _files(held) == before
    assert not free.exists()


def test_a_folder_renamed_but_not_finished_is_finished_next_time(tmp_path):
    """Appli fermée au milieu de l'effacement : le dossier renommé (même sans son témoin, déjà
    effacé) part au lancement suivant, même récent."""
    trash = tmp_path / ("_MEI8080" + tempclean.TRASH_SUFFIX)
    (trash / "sous").mkdir(parents=True)
    (trash / "sous" / "reste.pyd").write_bytes(b"x")
    other_trash = tmp_path / "_MEI8081.autre-programme"
    other_trash.mkdir()
    assert tempclean.clean(tmp_path, None) == [trash.name]
    assert not trash.exists() and other_trash.is_dir()


def test_rename_comes_before_any_deletion(tmp_path, monkeypatch):
    """Ordre des opérations : renommer d'abord, effacer seulement le dossier renommé."""
    folder = _unpacked(tmp_path, "_MEI6060")
    seen = []
    real_rmtree = shutil.rmtree

    def rmtree(path, *args, **kwargs):
        seen.append(("efface", Path(path).name))
        return real_rmtree(path, *args, **kwargs)

    def rename(source, target):
        seen.append(("renomme", Path(source).name))
        os.rename(source, target)

    monkeypatch.setattr(tempclean.shutil, "rmtree", rmtree)
    tempclean.clean(tmp_path, None, rename=rename)
    assert seen == [("renomme", "_MEI6060"), ("efface", "_MEI6060" + tempclean.TRASH_SUFFIX)]
    assert not folder.exists()


def test_hold_keeps_the_marker_open(tmp_path, held):
    folder = _unpacked(tmp_path, "_MEI5151")
    assert tempclean.hold(folder)
    assert not tempclean.hold(tmp_path / "absent")
    assert [Path(f.name) for f in held] == [folder / tempclean.MARKER_NAME]
    assert not held[0].closed


def test_clean_never_raises(tmp_path):
    assert tempclean.clean(tmp_path / "absent", None) == []
    _unpacked(tmp_path, "_MEI1")

    def broken(source, target):
        raise OSError("disque plein")

    assert tempclean.clean(tmp_path, None, rename=broken) == []


def test_age_follows_the_marker_too(tmp_path):
    """Un vieux dossier dont le témoin vient d'être écrit (déballage en cours) : pas touché."""
    folder = _unpacked(tmp_path, "_MEI4040")
    os.utime(folder / tempclean.MARKER_NAME)  # maintenant
    assert tempclean.clean(tmp_path, None) == []
    assert tempclean.clean(tmp_path, None, now=time.time() + 2 * tempclean.MIN_AGE_S) \
        == ["_MEI4040"]


# ---------------------------------------------------------------- fil de fond
def test_nothing_happens_from_the_source_code(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.delattr(sys, "_MEIPASS", raising=False)
    assert tempclean.own_folder() is None
    assert tempclean.start_in_background(delay=0) is None


def test_nothing_happens_outside_windows(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path / "_MEI1"), raising=False)
    monkeypatch.setattr(tempclean.sys, "platform", "linux")
    assert tempclean.start_in_background(delay=0) is None


def test_the_exe_cleans_its_temp_folder_in_a_background_thread(monkeypatch, tmp_path, held):
    mine = _unpacked(tmp_path, "_MEI999")
    old = _unpacked(tmp_path, "_MEI111")
    other = _unpacked(tmp_path, "_MEI222", ours=False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(mine), raising=False)
    monkeypatch.setattr(tempclean.sys, "platform", "win32")
    thread = tempclean.start_in_background(delay=0)
    assert thread is not None and thread.daemon and thread.name == "wt-menage-temp"
    thread.join(10)
    assert not old.exists() and mine.is_dir() and other.is_dir()
    # son fichier témoin reste ouvert tant qu'elle tourne (les autres copies n'y touchent pas)
    assert [Path(f.name) for f in held] == [mine / tempclean.MARKER_NAME]
    assert not held[0].closed


def test_the_background_thread_waits_before_working(monkeypatch, tmp_path, held):
    """Le démarrage n'est pas ralenti : rien ne se passe avant le délai."""
    mine = _unpacked(tmp_path, "_MEI999")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(mine), raising=False)
    monkeypatch.setattr(tempclean.sys, "platform", "win32")
    calls = []
    monkeypatch.setattr(tempclean, "clean", lambda temp, own: calls.append((temp, own)))
    assert tempclean.START_DELAY_S >= 5
    thread = tempclean.start_in_background(delay=0.5)
    time.sleep(0.1)
    assert calls == []
    thread.join(5)
    assert calls == [(mine.parent, mine)]


def test_app_starts_the_cleaning_before_the_window():
    pytest.importorskip("tkinter")
    from wt_soundboard.ui import app as app_mod

    source = inspect.getsource(app_mod.main)
    assert source.index("tempclean.start_in_background()") < source.index("app = App(")


def test_protect_holds_the_marker_once_and_only_in_the_exe(monkeypatch, tmp_path, held):
    mine = _unpacked(tmp_path, "_MEI999")
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert not tempclean.protect() and held == []  # depuis le code source : rien
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(mine), raising=False)
    monkeypatch.setattr(tempclean.sys, "platform", "linux")
    assert not tempclean.protect() and held == []  # hors de Windows : rien
    monkeypatch.setattr(tempclean.sys, "platform", "win32")
    assert tempclean.protect() and tempclean.protect()
    monkeypatch.setattr(tempclean, "clean", lambda temp, own: None)
    thread = tempclean.start_in_background(delay=0)
    assert thread is not None
    thread.join(5)
    assert [Path(f.name) for f in held] == [mine / tempclean.MARKER_NAME]  # ouvert une seule fois


@pytest.mark.parametrize("newer", [False, True])
def test_a_copy_stopped_on_a_message_already_holds_its_folder(monkeypatch, tmp_path, newer):
    """Une copie de trop s'arrête sur « déjà ouverte » (ou « ferme l'ancienne version ») sans
    lancer le ménage. Le joueur peut laisser ce message des heures : son dossier doit déjà être
    tenu, sinon une copie lancée plus tard (l'autre fermée entre-temps) l'efface sous ses pieds."""
    pytest.importorskip("tkinter")
    from wt_soundboard.ui import app as app_mod

    monkeypatch.setenv("WT_SOUNDBOARD_DIR", str(tmp_path))
    events: list = []
    monkeypatch.setattr(app_mod.tempclean, "protect", lambda: events.append("tient") or True)
    monkeypatch.setattr(app_mod.tempclean, "start_in_background",
                        lambda: events.append("ménage"))

    def lock(base, **kwargs):
        events.append("verrou")
        return False, None

    monkeypatch.setattr(app_mod, "single_instance", lock)
    monkeypatch.setattr(app_mod, "show_existing_window", lambda: False)
    monkeypatch.setattr(app_mod, "is_new_download", lambda: newer)
    monkeypatch.setattr(app_mod, "_tell_before_start",
                        lambda text, kind="info": events.append("message"))
    monkeypatch.setattr(app_mod, "App", lambda *a, **k: pytest.fail("pas de fenêtre"))
    with pytest.raises(SystemExit) as stop:
        app_mod.main()
    assert stop.value.code == 0
    assert events == ["tient", "verrou", "message"]


# ---------------------------------------------------------------- vrais verrous de Windows
@pytest.mark.skipif(sys.platform != "win32", reason="verrous de fichiers de Windows")
def test_windows_refuses_to_rename_a_folder_with_an_open_file(tmp_path):
    held = _unpacked(tmp_path, "_MEI7001")
    free = _unpacked(tmp_path, "_MEI7002")
    before = _files(held)
    with open(held / "base_library.zip", "rb"):
        assert tempclean.clean(tmp_path, None) == ["_MEI7002"]
        assert _files(held) == before
    assert not free.exists()
    assert tempclean.clean(tmp_path, None) == ["_MEI7001"]  # fermé : il part


@pytest.mark.skipif(sys.platform != "win32", reason="DLL chargée : Windows")
def test_windows_a_loaded_dll_alone_does_not_protect_but_the_held_marker_does(tmp_path, held):
    """Mesuré sous Windows : un dossier dont une DLL est chargée se renomme quand même (puis
    l'effacement retire tout ce qui n'est pas tenu). C'est le fichier témoin gardé ouvert par
    l'appli qui tourne (hold) qui protège son dossier."""
    import ctypes
    import ctypes.wintypes

    source = Path(sys.base_prefix) / "DLLs" / "sqlite3.dll"
    if not source.is_file():
        pytest.skip("pas de sqlite3.dll à copier")
    kernel32 = ctypes.WinDLL("kernel32")  # (à part : ne change pas ctypes.windll)
    kernel32.FreeLibrary.argtypes = [ctypes.wintypes.HMODULE]
    folders = {}
    for name in ("_MEI7003", "_MEI7004"):
        folders[name] = _unpacked(tmp_path, name)
        shutil.copy2(source, folders[name] / "copie_sqlite3.dll")
        _make_old(folders[name], OLD)
    before = _files(folders["_MEI7004"])
    handles = [ctypes.WinDLL(str(f / "copie_sqlite3.dll")) for f in folders.values()]
    try:
        assert tempclean.hold(folders["_MEI7004"])
        assert tempclean.clean(tmp_path, None) == []  # 7003 renommé, mais sa DLL reste tenue
        assert not folders["_MEI7003"].exists()
        assert _files(folders["_MEI7004"]) == before  # tenu : rien n'est effacé
    finally:
        for handle in handles:
            kernel32.FreeLibrary(handle._handle)
        for marker in held:
            marker.close()
    # DLL libérées, plus rien n'est tenu : le reste renommé et le dossier libéré partent
    assert sorted(tempclean.clean(tmp_path, None)) == [
        "_MEI7003" + tempclean.TRASH_SUFFIX, "_MEI7004"]
