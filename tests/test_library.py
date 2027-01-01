"""Bibliothèque de sons v2 : corbeille, renommer, déplacer, activer, volume, source GitHub."""

import json
import os
import subprocess
import sys
import threading

import numpy as np
import pytest

from wt_soundboard import library
from wt_soundboard.library import (
    LibraryError,
    NameTaken,
    SoundEntry,
    SoundLibrary,
    safe_stem,
    unique_path,
)

sf = pytest.importorskip("soundfile")


def _wav(path, seconds=0.1, rate=22050, value=0.5):
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(path), np.full(int(rate * seconds), value, np.float32), rate)
    return path


def _tree(tmp_path):
    """Dossier de sons avec quelques fichiers ; renvoie (racine, bibliothèque)."""
    root = tmp_path / "sounds"
    _wav(root / "germany" / "reload" / "a.wav")
    _wav(root / "germany" / "reload" / "b.wav")
    _wav(root / "germany" / "ready" / "pret.wav")
    _wav(root / "common" / "reload" / "c.wav")
    return root, SoundLibrary(root)


def _all_files(root):
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file())


# ------------------------------------------------------------------ imports
def test_audio_reexports_the_same_class():
    from wt_soundboard import audio
    assert audio.SoundLibrary is SoundLibrary
    assert audio.SoundEntry is SoundEntry
    assert audio.AUDIO_EXTS is library.AUDIO_EXTS
    assert {".wav", ".ogg", ".flac", ".mp3"} <= library.AUDIO_EXTS


def test_core_modules_do_not_import_scipy():
    code = ("import sys; import wt_soundboard.library, wt_soundboard.config, wt_soundboard.audio, "
            "wt_soundboard.inputs, wt_soundboard.nations, wt_soundboard.engine; "
            "bad = [m for m in ('scipy', 'pyaudiowpatch') if m in sys.modules]; "
            "print(bad); sys.exit(1 if bad else 0)")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr


# ------------------------------------------------------------------ noms de fichiers
@pytest.mark.parametrize("text,expected", [
    ("Rechargé !", "Rechargé !"),
    ('a<b>c:d"e/f\\g|h?i*j', "a b c d e f g h i j"),
    ("  point final.  ", "point final"),
    ("CON", "_CON"),
    ("nul.wav", "_nul.wav"),
    ("com1", "_com1"),
    ("", "son"),
    ("...", "son"),
    ("a\tb\nc", "a b c"),
])
def test_safe_stem(text, expected):
    assert safe_stem(text) == expected


def test_safe_stem_is_short_and_keeps_accents():
    assert len(safe_stem("é" * 300)) <= 80
    assert safe_stem("Feuer frei — Über") == "Feuer frei — Über"


def test_unique_path_never_reuses_a_name(tmp_path):
    assert unique_path(tmp_path, "tir").name == "tir.wav"
    (tmp_path / "tir.wav").write_bytes(b"x")
    (tmp_path / "TIR_2.WAV").write_bytes(b"x")  # Windows ne distingue pas les majuscules
    assert unique_path(tmp_path, "tir").name == "tir_3.wav"


# ------------------------------------------------------------------ listes
def test_entries_fields_and_filters(tmp_path):
    root, lib = _tree(tmp_path)
    entries = lib.entries()
    assert [(e.nation, e.event, e.name) for e in entries] == [
        ("germany", "ready", "pret"), ("germany", "reload", "a"), ("germany", "reload", "b"),
        ("common", "reload", "c")]
    first = entries[1]
    assert first.path == root / "germany" / "reload" / "a.wav"
    assert first.enabled is True and first.volume == 1.0 and first.source == "local"
    assert first.error == "" and first.duration == pytest.approx(0.1, abs=0.01)
    assert [e.name for e in lib.entries("germany", "reload")] == ["a", "b"]
    assert [e.name for e in lib.entries(event="ready")] == ["pret"]
    assert lib.entries("ussr") == []
    assert lib.entries("germany", "kill") == []
    assert lib.entry(root / "germany" / "ready" / "pret.wav").event == "ready"


def test_missing_root_does_not_crash(tmp_path):
    lib = SoundLibrary(tmp_path / "nulle_part")
    assert lib.entries() == [] and lib.counts() == {} and lib.trash() == []
    assert lib.pick("usa", "reload") is None and lib.files("usa", "reload") == []


def test_hidden_and_non_audio_files_are_ignored(tmp_path):
    root, lib = _tree(tmp_path)
    (root / "germany" / "reload" / "notes.txt").write_text("x", encoding="utf-8")
    (root / "germany" / "reload" / ".cache.wav").write_bytes(b"x")
    (root / "germany" / "reload" / "dossier.wav").mkdir()
    assert [e.name for e in lib.entries("germany", "reload")] == ["a", "b"]
    assert lib.counts()["germany"] == {"ready": 1, "reload": 2}


# ------------------------------------------------------------------ ajouter
def test_add_file_copies_and_never_overwrites(tmp_path):
    root, lib = _tree(tmp_path)
    src = _wav(tmp_path / "ailleurs" / "a.wav", value=0.25)
    original = (root / "germany" / "reload" / "a.wav").read_bytes()
    dest = lib.add_file(src, "germany", "reload")
    assert dest == root / "germany" / "reload" / "a_2.wav"
    assert (root / "germany" / "reload" / "a.wav").read_bytes() == original  # pas écrasé
    assert dest.read_bytes() == src.read_bytes() and src.exists()  # copie, pas déplacement
    other = _wav(tmp_path / "ailleurs2" / "a.wav", value=0.3)  # même nom, autre son
    again = lib.add_file(other, "germany", "reload")
    assert again.name == "a_3.wav"
    named = lib.add_file(src, "ussr", "ready", name='Canon: "prêt" ?')
    assert named == root / "ussr" / "ready" / "Canon prêt.wav"
    assert not [p for p in root.rglob("*.part")]


def test_add_file_twice_the_same_sound_is_refused(tmp_path):
    """Le même fichier ajouté deux fois dans un dossier y serait joué deux fois plus souvent."""
    root, lib = _tree(tmp_path)
    src = _wav(tmp_path / "ailleurs" / "gap.wav", value=0.25)
    first = lib.add_file(src, "germany", "reload")
    copy = _wav(tmp_path / "téléchargements" / "gap (1).wav", value=0.25)  # même son, autre nom
    for again in (src, copy):
        with pytest.raises(LibraryError, match="« gap » est déjà là : je ne l'ajoute pas"):
            lib.add_file(again, "germany", "reload")
    assert [e.name for e in lib.entries("germany", "reload")] == ["a", "b", "gap"]
    gap2 = lib.add_file(_wav(tmp_path / "v2" / "gap.wav", value=0.3), "germany", "reload")
    assert gap2.name == "gap_2.wav"  # même nom, autre son : ajouté
    with pytest.raises(LibraryError, match="« gap_2 » est déjà là"):
        lib.add_file(tmp_path / "v2" / "gap.wav", "germany", "reload")
    assert lib.add_file(src, "usa", "reload").name == "gap.wav"  # ailleurs : permis
    other = tmp_path / "ailleurs" / "boum.wav"  # le même son sous un tout autre nom : un choix
    other.write_bytes(src.read_bytes())
    assert lib.add_file(other, "germany", "reload").name == "boum.wav"
    # deux boutons peuvent jouer le même son (rien n'y est tiré au sort)
    assert [lib.add_file(src, "pads", "").name for _ in range(2)] == ["gap.wav", "gap_2.wav"]
    assert first.exists() and not [p for p in root.rglob("*.part")]


def test_add_file_keeps_format_and_lowercases_extension(tmp_path):
    root, lib = _tree(tmp_path)
    src = tmp_path / "TIR.FLAC"
    sf.write(str(src), np.zeros(2000, np.float32), 22050, format="FLAC")
    dest = lib.add_file(src, "usa", "reload")
    assert dest.name == "TIR.flac"
    assert lib.load(dest, 22050, 1).shape == (2000, 1)


def test_add_file_rejects_bad_sources(tmp_path):
    root, lib = _tree(tmp_path)
    before = _all_files(root)
    fake = tmp_path / "faux.wav"
    fake.write_bytes(b"ceci n'est pas un son" * 20)
    empty = tmp_path / "vide.wav"
    empty.write_bytes(b"")
    text = tmp_path / "notes.txt"
    text.write_text("bonjour", encoding="utf-8")
    good = _wav(tmp_path / "bon.wav")
    with pytest.raises(LibraryError, match="illisible"):
        lib.add_file(fake, "usa", "reload")
    with pytest.raises(LibraryError, match="vide"):
        lib.add_file(empty, "usa", "reload")
    with pytest.raises(LibraryError, match="pas un son reconnu"):
        lib.add_file(text, "usa", "reload")
    with pytest.raises(LibraryError, match="introuvable"):
        lib.add_file(tmp_path / "absent.wav", "usa", "reload")
    with pytest.raises(LibraryError, match="Nation inconnue"):
        lib.add_file(good, "atlantide", "reload")
    for bad_event in ("../ailleurs", "", ".cache", "a/b", "nul"):
        with pytest.raises(LibraryError):
            lib.add_file(good, "usa", bad_event)
    assert _all_files(root) == before  # rien n'a été écrit
    assert lib.problems() == {}  # un fichier refusé n'est pas un problème de la bibliothèque


def test_add_array_writes_wav_without_overwriting(tmp_path):
    root, lib = _tree(tmp_path)
    x = (0.5 * np.sin(np.linspace(0, 200, 4410))).astype(np.float32)
    dest = lib.add_array(x, 44100, "france", "reload", "Ma voix")
    assert dest == root / "france" / "reload" / "Ma voix.wav"
    info = sf.info(str(dest))
    assert (info.samplerate, info.channels, info.frames, info.subtype) == (44100, 1, 4410, "PCM_16")
    back, _ = sf.read(str(dest), dtype="float32")
    assert np.allclose(back, x, atol=1e-3)
    assert lib.add_array(x, 44100, "france", "reload", "Ma voix").name == "Ma voix_2.wav"
    assert lib.add_array(x, 44100, "france", "reload", "").name == "son.wav"
    assert not [p for p in root.rglob("*.part")]


def test_add_array_edge_cases(tmp_path):
    root, lib = _tree(tmp_path)
    with pytest.raises(LibraryError, match="vide"):
        lib.add_array(np.zeros(0, np.float32), 44100, "usa", "reload", "rien")
    with pytest.raises(LibraryError):
        lib.add_array(np.zeros(100, np.float32), 0, "usa", "reload", "rien")
    with pytest.raises(LibraryError):
        lib.add_array(np.array(["a", "b"]), 44100, "usa", "reload", "rien")
    # entiers 16 bits, stéréo, valeurs folles : écrit quand même un fichier propre
    stereo = np.zeros((1000, 2), np.int16)
    stereo[:, 0] = 16000
    p = lib.add_array(stereo, 48000, "usa", "reload", "stereo")
    data, rate = sf.read(str(p), dtype="float32", always_2d=True)
    assert data.shape == (1000, 2) and rate == 48000
    assert data[:, 0].mean() == pytest.approx(16000 / 32767, abs=1e-3)
    wild = np.array([np.nan, np.inf, -np.inf, 5.0, -5.0] * 100, np.float32)
    data, _ = sf.read(str(lib.add_array(wild, 22050, "usa", "reload", "fou")), dtype="float32")
    assert np.isfinite(data).all() and np.abs(data).max() <= 1.0
    assert not (root / "usa" / "reload" / "rien.wav").exists()


def test_too_long_sound_is_refused(tmp_path, monkeypatch):
    root, lib = _tree(tmp_path)
    monkeypatch.setattr(library, "MAX_SECONDS", 0.05)
    with pytest.raises(LibraryError, match="trop long"):
        lib.add_array(np.zeros(22050, np.float32), 22050, "usa", "reload", "long")
    assert lib.files("germany", "reload") == []  # 0,1 s > 0,05 s : signalés, pas joués
    assert "trop long" in lib.entries("germany", "reload")[0].error


# ------------------------------------------------------------------ corbeille
def test_remove_moves_to_trash_and_restore_brings_back(tmp_path):
    root, lib = _tree(tmp_path)
    a = root / "germany" / "reload" / "a.wav"
    content = a.read_bytes()
    lib.set_volume(a, 1.5)
    trashed = lib.remove(a)
    assert trashed == root / ".corbeille" / "germany" / "reload" / "a.wav"
    assert not a.exists() and trashed.read_bytes() == content  # déplacé, jamais détruit
    assert lib.trash() == [trashed]
    assert [e.name for e in lib.entries("germany", "reload")] == ["b"]
    assert all(lib.pick("germany", "reload").name == "b.wav" for _ in range(5))
    assert "germany/reload/a.wav" not in json.loads((root / "library.json").read_text("utf-8"))["sounds"]

    back = lib.restore(trashed)
    assert back == a and a.read_bytes() == content and lib.trash() == []
    assert lib.entry(a).volume == 1.5  # le réglage a suivi l'aller-retour


def test_trash_never_overwrites_and_restore_finds_a_free_name(tmp_path):
    root, lib = _tree(tmp_path)
    a = root / "germany" / "reload" / "a.wav"
    first = lib.remove(a)
    _wav(a, value=0.1)  # un nouveau son reprend le même nom
    second = lib.remove(a)
    assert first.name == "a.wav" and second.name == "a_2.wav"
    assert lib.trash() == [first, second]
    _wav(a, value=0.2)  # et encore un : la place d'origine est prise
    restored = lib.restore(first)
    assert restored.name == "a_2.wav" and a.exists()
    assert lib.restore(second).name == "a_3.wav"
    assert len(lib.entries("germany", "reload")) == 4  # a, a_2, a_3, b : rien de perdu


def test_trash_is_invisible_to_the_rest(tmp_path):
    root, lib = _tree(tmp_path)
    lib.remove(root / "common" / "reload" / "c.wav")
    assert ".corbeille" not in lib.counts()
    assert all(".corbeille" not in e.path.parts for e in lib.entries())
    assert lib.pick("ussr", "reload") is None
    with pytest.raises(LibraryError, match="corbeille"):
        lib.remove(lib.trash()[0])  # on ne « supprime » pas depuis la corbeille
    with pytest.raises(LibraryError, match="corbeille"):
        lib.restore(root / "germany" / "reload" / "a.wav")  # pas dans la corbeille
    assert len(lib.trash()) == 1


# ------------------------------------------------------------------ renommer / déplacer
def test_rename(tmp_path):
    root, lib = _tree(tmp_path)
    a = root / "germany" / "reload" / "a.wav"
    lib.set_volume(a, 0.5)
    lib.set_enabled(a, False)
    new = lib.rename(a, "Nachladen !")
    assert new == root / "germany" / "reload" / "Nachladen !.wav" and not a.exists()
    entry = lib.entry(new)
    assert (entry.name, entry.volume, entry.enabled) == ("Nachladen !", 0.5, False)
    assert lib.rename(new, "Nachladen !") == new  # même nom : rien à faire
    assert lib.rename(new, "CON").name == "_CON.wav"  # nom interdit sous Windows évité


def test_rename_name_already_taken(tmp_path):
    root, lib = _tree(tmp_path)
    a, b = root / "germany" / "reload" / "a.wav", root / "germany" / "reload" / "b.wav"
    before = (a.read_bytes(), b.read_bytes())
    with pytest.raises(NameTaken, match="déjà pris"):
        lib.rename(a, "b")
    with pytest.raises(NameTaken):
        lib.rename(a, "B")  # Windows : « B.wav » et « b.wav » sont le même fichier
    assert (a.read_bytes(), b.read_bytes()) == before
    for empty in ("", "   ", "???", "..."):
        with pytest.raises(LibraryError, match="Donne un nom"):
            lib.rename(a, empty)
    assert lib.rename(a, "A").name == "A.wav"  # changer seulement la casse est permis
    assert issubclass(NameTaken, LibraryError) and issubclass(LibraryError, ValueError)


def test_move(tmp_path):
    root, lib = _tree(tmp_path)
    a = root / "germany" / "reload" / "a.wav"
    lib.set_volume(a, 1.4)
    moved = lib.move(a, "ussr", "ready")
    assert moved == root / "ussr" / "ready" / "a.wav" and not a.exists()
    assert lib.entry(moved).volume == 1.4 and lib.entry(moved).nation == "ussr"
    assert lib.move(moved, "ussr", "ready") == moved  # déjà à cette place
    # la place est prise : nom_2, aucun écrasement
    c = root / "common" / "reload" / "c.wav"
    _wav(root / "germany" / "reload" / "c.wav", value=0.9)
    kept = (root / "germany" / "reload" / "c.wav").read_bytes()
    assert lib.move(c, "germany", "reload").name == "c_2.wav"
    assert (root / "germany" / "reload" / "c.wav").read_bytes() == kept
    with pytest.raises(LibraryError, match="Nation inconnue"):
        lib.move(moved, "mars", "reload")
    with pytest.raises(LibraryError):
        lib.move(moved, "usa", "../../dehors")
    assert moved.exists()


# ------------------------------------------------------------------ hors du dossier de sons
def test_paths_outside_the_sounds_folder_are_refused(tmp_path):
    root, lib = _tree(tmp_path)
    outside = _wav(tmp_path / "prive" / "secret.wav")
    content = outside.read_bytes()
    sneaky = root / "germany" / ".." / ".." / "prive" / "secret.wav"
    for path in (outside, sneaky, "../prive/secret.wav", str(outside)):
        for action in (lib.remove, lib.restore, lambda p: lib.rename(p, "x"),
                       lambda p: lib.move(p, "usa", "reload"), lambda p: lib.set_enabled(p, False),
                       lambda p: lib.set_volume(p, 0.5), lib.entry):
            with pytest.raises(LibraryError, match="pas dans ton dossier de sons"):
                action(path)
    assert outside.read_bytes() == content
    assert not (root / "library.json").exists() and lib.trash() == []
    # lecture seule : pas d'erreur, valeurs neutres
    assert lib.is_enabled(outside) and lib.volume_of(outside) == 1.0
    assert lib.source_of(outside) == "local"
    assert lib.load(outside, 22050, 1).shape == (2205, 1)  # écouter un fichier d'ailleurs est permis


def test_other_files_of_the_folder_are_not_sounds(tmp_path):
    root, lib = _tree(tmp_path)
    lib.set_volume(root / "germany" / "reload" / "a.wav", 0.5)  # crée library.json
    for path in (root / "library.json", root / "germany" / "reload", root, root / "absent.wav"):
        with pytest.raises(LibraryError):
            lib.remove(path)
        with pytest.raises(LibraryError):
            lib.rename(path, "x")
    assert (root / "library.json").exists()


@pytest.mark.skipif(not hasattr(os, "symlink"), reason="pas de liens symboliques")
def test_symlink_pointing_outside_is_refused(tmp_path):
    root, lib = _tree(tmp_path)
    outside = _wav(tmp_path / "prive" / "secret.wav")
    link = root / "germany" / "reload" / "lien.wav"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("liens symboliques interdits ici")
    with pytest.raises(LibraryError, match="pas dans ton dossier de sons"):
        lib.remove(link)
    assert outside.exists() and link.is_symlink()


# ------------------------------------------------------------------ activer / volume
def test_counts_both_gives_the_two_counts_in_one_pass(tmp_path, monkeypatch):
    """L'interface recompte toutes les 4 s : un seul passage dans les dossiers pour les deux."""
    root, lib = _tree(tmp_path)
    lib.set_enabled(root / "germany" / "reload" / "a.wav", False)
    (root / "germany" / "reload" / "cassé.wav").write_bytes(b"pas un son")
    _wav(root / "pads" / "klaxon.wav")
    expected = (lib.counts(), lib.counts(enabled_only=True))
    assert expected[0]["germany"] == {"ready": 1, "reload": 3}
    assert expected[1]["germany"] == {"ready": 1, "reload": 1}
    visits = []
    real = SoundLibrary._audio_files
    monkeypatch.setattr(SoundLibrary, "_audio_files",
                        staticmethod(lambda folder: (visits.append(folder), real(folder))[1]))
    assert lib.counts_both() == expected
    assert len(visits) == len(set(visits)) == 3  # germany/reload, germany/ready, common/reload


def test_disabled_sounds_are_never_picked(tmp_path):
    root, lib = _tree(tmp_path)
    a, b = root / "germany" / "reload" / "a.wav", root / "germany" / "reload" / "b.wav"
    lib.set_enabled(a, False)
    assert not lib.is_enabled(a) and lib.is_enabled(b)
    assert {lib.pick("germany", "reload").name for _ in range(20)} == {"b.wav"}
    assert [e.enabled for e in lib.entries("germany", "reload")] == [False, True]
    assert lib.counts()["germany"]["reload"] == 2
    assert lib.counts(enabled_only=True)["germany"]["reload"] == 1
    lib.set_enabled(b, False)  # plus rien pour la nation : on retombe sur « common »
    assert lib.pick("germany", "reload").name == "c.wav"
    lib.set_enabled(root / "common" / "reload" / "c.wav", False)
    assert lib.pick("germany", "reload") is None
    lib.set_enabled(a, True)
    assert lib.pick("germany", "reload") == a


def test_pick_never_twice_in_a_row_with_three_sounds(tmp_path):
    root, lib = _tree(tmp_path)
    _wav(root / "germany" / "reload" / "d.wav")
    picks = [lib.pick("germany", "reload").name for _ in range(60)]
    assert set(picks) == {"a.wav", "b.wav", "d.wav"}
    assert all(x != y for x, y in zip(picks, picks[1:]))


def test_settings_are_saved_with_posix_relative_keys(tmp_path):
    root, lib = _tree(tmp_path)
    a = root / "germany" / "reload" / "a.wav"
    lib.set_enabled(a, False)
    assert lib.set_volume(a, 0.25) == 0.25
    assert lib.set_volume("germany/reload/b.wav", 5) == 1.5  # ramené à 150 % (comme l'éditeur)
    assert lib.set_volume(root / "common" / "reload" / "c.wav", -1) == 0.0
    raw = json.loads((root / "library.json").read_text(encoding="utf-8"))
    assert raw["sounds"] == {"germany/reload/a.wav": {"enabled": False, "volume": 0.25},
                             "germany/reload/b.wav": {"volume": 1.5},
                             "common/reload/c.wav": {"volume": 0.0}}
    assert not (root / "library.json.tmp").exists()
    again = SoundLibrary(root)  # relu au prochain démarrage
    entry = again.entry(a)
    assert (entry.enabled, entry.volume) == (False, 0.25)
    # revenir aux valeurs de départ retire la ligne
    again.set_enabled(a, True)
    again.set_volume(a, 1.0)
    assert "germany/reload/a.wav" not in json.loads((root / "library.json").read_text("utf-8"))["sounds"]
    for bad in (float("nan"), float("inf"), "fort", None, True):
        with pytest.raises(LibraryError, match="Volume"):
            again.set_volume(a, bad)


def test_damaged_library_json_starts_fresh_and_keeps_a_copy(tmp_path):
    root, _ = _tree(tmp_path)
    (root / "library.json").write_text("{pas du json", encoding="utf-8")
    lib = SoundLibrary(root)
    assert lib.meta_error and "abîmés" in lib.meta_error
    assert (root / "library.abime.json").read_text(encoding="utf-8") == "{pas du json"
    assert all(e.enabled and e.volume == 1.0 for e in lib.entries())
    lib.set_volume(root / "germany" / "reload" / "a.wav", 0.5)  # et on peut réécrire dessus
    assert SoundLibrary(root).meta_error is None
    # contenu inattendu mais JSON valide : valeurs folles ignorées
    (root / "library.json").write_text(json.dumps({"sounds": {
        "germany/reload/a.wav": {"enabled": "non", "volume": "fort"},
        "germany/reload/b.wav": {"volume": 99}, "x": 3, "common/reload/c.wav": {"volume": None}}}),
        encoding="utf-8")
    lib = SoundLibrary(root)
    assert lib.meta_error is None
    assert [(e.name, e.enabled, e.volume) for e in lib.entries("germany", "reload")] == [
        ("a", True, 1.0), ("b", True, 1.5)]  # ramené à 150 %
    (root / "library.json").write_text("[1, 2]", encoding="utf-8")
    assert SoundLibrary(root).meta_error


def test_load_applies_volume_and_follows_changes(tmp_path):
    root, lib = _tree(tmp_path)
    a = root / "germany" / "reload" / "a.wav"
    assert np.allclose(lib.load(a, 22050, 2), 0.5, atol=1e-3)
    assert lib.load(a, 22050, 2) is lib.load(a, 22050, 2)  # gardé en mémoire
    lib.set_volume(a, 0.5)
    assert np.allclose(lib.load(a, 22050, 2), 0.25, atol=1e-3)
    assert lib.set_volume(a, 2.0) == 1.5  # ramené à 150 % (la limite de l'éditeur)
    boosted = lib.load(a, 22050, 2)
    assert np.allclose(boosted, 0.75, atol=1e-3) and boosted.dtype == np.float32
    # plus fort que le plafond : arrondi en douceur, jamais au-dessus de 1
    loud = lib._scaled(np.full((100, 2), 0.9, np.float32), 1.5)
    assert 0.8 < float(loud.max()) < 1.0
    lib.set_volume(a, 0.0)
    assert not lib.load(a, 22050, 2).any()
    lib.set_volume(a, 1.0)
    assert np.allclose(lib.load(a, 22050, 2), 0.5, atol=1e-3)  # l'original n'a pas été abîmé


def test_cache_is_invalidated_when_the_file_changes(tmp_path):
    root, lib = _tree(tmp_path)
    a = root / "germany" / "reload" / "a.wav"
    assert lib.load(a, 22050, 1).shape == (2205, 1)
    _wav(a, seconds=0.2, value=0.1)  # le joueur remplace le fichier (taille différente)
    data = lib.load(a, 22050, 1)
    assert data.shape == (4410, 1) and np.allclose(data, 0.1, atol=1e-3)
    assert lib.entry(a).duration == pytest.approx(0.2, abs=0.01)
    # même taille, autre contenu, date changée
    _wav(a, seconds=0.2, value=0.3)
    st = a.stat()
    os.utime(a, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    assert np.allclose(lib.load(a, 22050, 1), 0.3, atol=1e-3)


def test_cache_stays_bounded(tmp_path, monkeypatch):
    root, lib = _tree(tmp_path)
    monkeypatch.setattr(library, "CACHE_BYTES", 10_000)
    for name in ("a", "b"):
        lib.load(root / "germany" / "reload" / f"{name}.wav", 22050, 2)  # 17 640 octets chacun
    assert len(lib._cache) == 1
    assert lib.load(root / "germany" / "reload" / "a.wav", 22050, 2).shape == (2205, 2)


def test_cache_counts_the_copy_at_the_set_volume(tmp_path, monkeypatch):
    """Un son à un volume réglé est gardé deux fois (tel quel + au volume) : les deux comptent."""
    root, lib = _tree(tmp_path)
    a, b = root / "germany" / "reload" / "a.wav", root / "germany" / "reload" / "b.wav"
    assert 96 * 2**20 <= library.CACHE_BYTES <= 128 * 2**20  # (au lieu de 256 Mo)
    monkeypatch.setattr(library, "CACHE_BYTES", 40_000)
    lib.set_volume(a, 0.5)
    lib.load(b, 22050, 2)  # 17 640 octets
    lib.load(a, 22050, 2)  # 2 x 17 640 octets
    assert list(lib._cache) == [(str(a), 22050, 2)]


def test_resample_matches_linear_interpolation_in_small_blocks(monkeypatch):
    rng = np.random.default_rng(3)
    monkeypatch.setattr(library, "RESAMPLE_BLOCK", 7)  # beaucoup de tranches
    for n, src, dst, ch in ((1000, 44100, 48000, 2), (999, 48000, 22050, 1), (2, 8000, 48000, 1),
                            (1, 8000, 48000, 2), (50, 48000, 1000, 1)):
        data = rng.standard_normal((n, ch)).astype(np.float32)
        n_out = max(1, int(round(n * dst / src)))
        ref = np.stack([np.interp(np.linspace(0, n - 1, n_out), np.arange(n), data[:, c])
                        for c in range(ch)], axis=1)
        out = library.resample(data, src, dst)
        assert out.dtype == np.float32 and out.shape == (n_out, ch)
        assert np.allclose(out, ref, atol=1e-5)


def test_long_sound_is_prepared_without_a_huge_memory_peak(tmp_path):
    """Un son long à préparer pour le faux micro : plus de grosse copie en float64."""
    import tracemalloc

    path = tmp_path / "sounds" / "pads" / "long.wav"
    path.parent.mkdir(parents=True)
    sf.write(str(path), np.zeros((48000 * 20, 2), np.float32), 48000, subtype="PCM_16")
    lib = SoundLibrary(tmp_path / "sounds")
    lib.set_volume(path, 0.8)
    tracemalloc.start()
    try:
        out = lib.load(path, 44100, 2)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert out.shape == (44100 * 20, 2)
    # lu (7,7 Mo) + son prêt (7,1 Mo) + copie au volume (7,1 Mo) : avant, plus de 40 Mo
    assert peak < 3.3 * out.nbytes, peak


@pytest.mark.parametrize("channels,rate,heavy", [(16, 48000, True), (2, 384000, True),
                                                 (6, 48000, False), (8, 192000, False)])
def test_sound_too_heavy_once_opened_is_refused(tmp_path, channels, rate, heavy):
    """Un petit fichier peut cacher un son énorme (64 pistes, 384 kHz…) : il est refusé avant
    d'être ouvert, au lieu de prendre des Go de mémoire en pleine bataille."""
    root, lib = _tree(tmp_path)
    path = root / "germany" / "reload" / "gros.wav"
    sf.write(str(path), np.zeros((rate // 20, channels), np.float32), rate)
    if heavy:
        assert lib.check(path) == library.TOO_HEAVY
        with pytest.raises(LibraryError, match="trop lourd"):
            lib.load(path, 48000, 2)
        assert {lib.pick("germany", "reload").name for _ in range(10)} == {"a.wav", "b.wav"}
        with pytest.raises(LibraryError, match="trop lourd"):
            lib.add_file(path, "usa", "reload")
    else:
        assert lib.check(path) == "" and lib.load(path, 48000, 2).shape[1] == 2


def test_sound_with_too_many_samples_is_refused(tmp_path, monkeypatch):
    root, lib = _tree(tmp_path)
    monkeypatch.setattr(library, "MAX_SAMPLES", 2204)  # (a.wav : 2 205 échantillons)
    assert lib.check(root / "germany" / "reload" / "a.wav") == library.TOO_HEAVY


def test_out_of_memory_while_loading_marks_the_sound_and_skips_it(tmp_path, monkeypatch):
    root, lib = _tree(tmp_path)
    a = root / "germany" / "reload" / "a.wav"
    real_read = library.sf.read

    def no_memory(path, *args, **kwargs):
        if str(path) == str(a):
            raise MemoryError("Unable to allocate 3.56 GiB")
        return real_read(path, *args, **kwargs)

    monkeypatch.setattr(library.sf, "read", no_memory)
    with pytest.raises(LibraryError, match="trop lourd"):
        lib.load(a, 48000, 2)
    assert lib.problems() == {a: library.TOO_HEAVY}
    assert {lib.pick("germany", "reload").name for _ in range(10)} == {"b.wav"}


# ------------------------------------------------------------------ fichier illisible
def test_unreadable_file_is_ignored_and_reported(tmp_path):
    root, lib = _tree(tmp_path)
    bad = root / "germany" / "reload" / "casse.mp3"
    bad.write_bytes(b"\x00\x01pas un mp3" * 50)
    empty = root / "germany" / "reload" / "vide.wav"
    empty.write_bytes(b"")
    assert {p.name for p in lib.files("germany", "reload")} == {"a.wav", "b.wav"}
    assert {lib.pick("germany", "reload").name for _ in range(20)} == {"a.wav", "b.wav"}
    errors = {e.name: e.error for e in lib.entries("germany", "reload")}
    assert errors["a"] == "" and "illisible" in errors["casse"] and "vide" in errors["vide"]
    assert set(lib.problems()) == {bad, empty}
    assert {p for p, _ in lib.new_problems()} == {bad, empty}
    assert lib.new_problems() == []  # signalé une seule fois
    assert lib.check(bad) and not lib.check(root / "germany" / "reload" / "a.wav")
    with pytest.raises(LibraryError, match="casse.mp3"):
        lib.load(bad, 48000, 2)
    with pytest.raises(LibraryError, match="introuvable"):
        lib.load(root / "germany" / "reload" / "absent.wav", 48000, 2)
    # le joueur répare le fichier : il redevient jouable tout seul
    sf.write(str(empty), np.zeros(500, np.float32), 22050)
    assert empty in lib.files("germany", "reload") and set(lib.problems()) == {bad}
    # on peut quand même le ranger / le jeter
    assert lib.remove(bad).exists() and lib.problems() == {}


def test_only_unreadable_files_falls_back_to_common(tmp_path):
    root, lib = _tree(tmp_path)
    (root / "usa" / "reload").mkdir(parents=True)
    (root / "usa" / "reload" / "casse.wav").write_bytes(b"RIFFnimportequoi")
    assert lib.pick("usa", "reload").name == "c.wav"


def test_truncated_file_fails_at_load_then_is_skipped(tmp_path, monkeypatch):
    """L'en-tête est bon mais la lecture échoue : signalé, puis plus jamais proposé."""
    root, lib = _tree(tmp_path)
    a = root / "germany" / "reload" / "a.wav"
    real_read = library.sf.read

    def flaky_read(path, *args, **kwargs):
        if path.endswith("a.wav"):
            raise RuntimeError("données abîmées")
        return real_read(path, *args, **kwargs)

    monkeypatch.setattr(library.sf, "read", flaky_read)
    with pytest.raises(LibraryError, match="illisible"):
        lib.load(a, 22050, 1)
    assert {lib.pick("germany", "reload").name for _ in range(10)} == {"b.wav"}
    assert a in lib.problems()


# ------------------------------------------------------------------ sons venus de GitHub
def _github(root, *rels):
    (root / ".github_sync.json").write_text(json.dumps({r: "sha" for r in rels}), encoding="utf-8")


def test_github_sound_goes_to_the_trash_and_is_refused(tmp_path):
    """🗑 sur une voix de GitHub : vraie corbeille, et la synchro ne la remettra pas."""
    root, lib = _tree(tmp_path)
    a, b = root / "germany" / "reload" / "a.wav", root / "germany" / "reload" / "b.wav"
    _github(root, "germany/reload/a.wav")
    assert lib.source_of(a) == "github" and lib.source_of(b) == "local"
    assert [e.source for e in lib.entries("germany", "reload")] == ["github", "local"]
    lib.set_volume(a, 1.3)
    result = lib.remove(a)
    assert result == root / ".corbeille" / "germany" / "reload" / "a.wav" and not a.exists()
    assert lib.trash() == [result] and [e.name for e in lib.entries("germany", "reload")] == ["b"]
    assert library.read_refused(root) == {"germany/reload/a.wav": "sha"} and lib.refused_count() == 1
    assert {lib.pick("germany", "reload").name for _ in range(10)} == {"b.wav"}
    back = lib.restore(result)  # « Remettre » : à sa place, de nouveau suivi par la synchro
    assert back == a and lib.volume_of(a) == 1.3 and lib.source_of(a) == "github"
    assert library.read_refused(root) == {} and not (root / library.REFUSED_FILE).exists()
    assert lib.remove(b).parent.parent.parent.name == ".corbeille"  # un son local : pas de refus
    assert library.read_refused(root) == {}


def test_github_sound_restored_beside_another_stays_refused(tmp_path):
    root, lib = _tree(tmp_path)
    a = root / "germany" / "reload" / "a.wav"
    _github(root, "germany/reload/a.wav")
    gone = lib.remove(a)
    _wav(a, value=0.1)  # un autre son a pris la place entre-temps
    back = lib.restore(gone)
    assert back.name == "a_2.wav" and "germany/reload/a.wav" in library.read_refused(root)
    # la voix est revenue (sous le nom « a_2 ») : plus rien de supprimé, mais « a » reste refusé
    assert lib.refused_count() == 0 and lib.forget_refused() == 0  # « tout remettre »
    assert "germany/reload/a.wav" in library.read_refused(root)


def test_refused_list_damaged_or_missing_never_crashes(tmp_path):
    root, lib = _tree(tmp_path)
    assert library.read_refused(root) == {} and lib.refused_count() == 0
    for content in ("pas du json", "[1, 2]", '{"sounds": [1]}', '{"sounds": {"a.wav": 3}}',
                    "[" * 100_000):
        (root / library.REFUSED_FILE).write_text(content, encoding="utf-8")
        assert library.read_refused(root) == {}
    library.update_refused(root, add={"usa/reload/x.wav": "s1"})
    assert library.read_refused(root) == {"usa/reload/x.wav": "s1"}  # le fichier abîmé est remplacé
    assert not list(root.glob("*.tmp"))


def test_missing_github_sound_keeps_its_settings_at_load(tmp_path):
    """Voix décochée effacée à la main : la synchro la remet, elle doit rester décochée."""
    root, lib = _tree(tmp_path)
    a, b = root / "germany" / "reload" / "a.wav", root / "germany" / "reload" / "b.wav"
    _github(root, "germany/reload/a.wav")
    lib.set_enabled(a, False)
    lib.set_enabled(b, False)
    a.unlink()
    b.unlink()
    again = SoundLibrary(root)
    assert again._meta == {"germany/reload/a.wav": {"enabled": False}}  # (b : son à toi, oublié)
    _wav(a)
    _wav(b)
    assert not again.is_enabled(a) and again.is_enabled(b)


def test_github_manifest_changes_are_noticed(tmp_path):
    root, lib = _tree(tmp_path)
    a = root / "germany" / "reload" / "a.wav"
    assert lib.source_of(a) == "local"
    _github(root, "germany/reload/a.wav", "germany/reload/b.wav")
    assert lib.source_of(a) == "github"
    (root / ".github_sync.json").write_text("pas du json du tout", encoding="utf-8")
    assert lib.source_of(a) == "local"  # manifeste abîmé : pas de plantage
    (root / ".github_sync.json").unlink()
    assert lib.source_of(a) == "local"


def test_github_sound_rename_and_move_refuse_the_old_name(tmp_path):
    """Renommer / ranger ailleurs une voix de GitHub : un seul fichier, l'ancien nom est refusé
    (sinon la synchro le remettrait et la voix existerait en double)."""
    root, lib = _tree(tmp_path)
    a, b = root / "germany" / "reload" / "a.wav", root / "germany" / "reload" / "b.wav"
    _github(root, "germany/reload/a.wav", "germany/reload/b.wav")
    before = a.read_bytes()
    lib.set_volume(a, 1.4)
    new = lib.rename(a, "Feuer")
    assert not a.exists() and new.read_bytes() == before
    entry = lib.entry(new)
    assert (entry.source, entry.enabled, entry.volume) == ("local", True, 1.4)
    moved = lib.move(b, "usa", "reload")
    assert not b.exists() and moved == root / "usa" / "reload" / "b.wav"
    assert lib.entry(moved).source == "local" and lib.entry(moved).enabled
    assert sorted(library.read_refused(root)) == ["germany/reload/a.wav", "germany/reload/b.wav"]
    assert [e.name for e in lib.entries("germany", "reload")] == ["Feuer"]
    assert not [p for p in root.rglob("*.part")]
    # pas « supprimées » : la corbeille n'en parle pas, et « Tout remettre » ne les fait pas
    # revenir (elles existeraient en double, sous l'ancien et le nouveau nom)
    assert lib.refused_count() == 0 and lib.forget_refused() == 0
    assert sorted(library.read_refused(root)) == ["germany/reload/a.wav", "germany/reload/b.wav"]


def test_forget_refused_keeps_the_voices_renamed_by_the_player(tmp_path):
    root, lib = _tree(tmp_path)
    a, b = root / "germany" / "reload" / "a.wav", root / "germany" / "reload" / "b.wav"
    _github(root, "germany/reload/a.wav", "germany/reload/b.wav")
    lib.rename(a, "Feuer")
    lib.remove(b).unlink()  # (fichier de la corbeille effacé à la main : seul le refus reste)
    assert lib.refused_count() == 1
    assert lib.forget_refused() == 1 and lib.refused_count() == 0
    assert library.read_refused(root) == {"germany/reload/a.wav": "sha"}
    assert library.read_deleted(root) == {}


def test_a_sound_of_yours_at_a_refused_place_is_yours(tmp_path):
    """Une voix refusée, puis un son à toi posé au même endroit (« Remplacer » dans l'éditeur) :
    c'est un son à toi, pas une voix toute prête."""
    root, lib = _tree(tmp_path)
    a = root / "germany" / "reload" / "a.wav"
    _github(root, "germany/reload/a.wav")
    lib.remove(a)
    _wav(a, value=0.3)
    assert lib.source_of(a) == "local" and lib.entry(a).source == "local"
    gone = lib.remove(a)  # à la corbeille comme un son à toi ; la voix reste refusée
    assert gone.parent.parent.parent.name == ".corbeille"
    assert library.read_refused(root) == {"germany/reload/a.wav": "sha"}


def test_real_sync_then_library_sees_github_sources(tmp_path):
    """Avec le vrai sync.py (réseau simulé) : supprimer puis resynchroniser ne ramène rien."""
    from wt_soundboard import sync

    wav = _wav(tmp_path / "modele.wav").read_bytes()
    remote = {"usa/reload/a.wav": wav}

    def fake_fetch(url):
        if url.endswith("/repos/me/sb"):
            return json.dumps({"default_branch": "main"}).encode()
        if "/git/trees/" in url:
            return json.dumps({"tree": [{"path": "sounds/" + k, "type": "blob",
                                         "sha": sync.git_blob_sha(v)} for k, v in remote.items()]}).encode()
        return remote[url.split("/main/sounds/", 1)[1]]

    root = tmp_path / "sounds"
    sync.sync_sounds("me/sb", root, fetch=fake_fetch)
    lib = SoundLibrary(root)
    a = root / "usa" / "reload" / "a.wav"
    mine = lib.add_array(np.zeros(100, np.float32), 22050, "usa", "reload", "perso")
    assert lib.entry(a).source == "github" and lib.entry(mine).source == "local"
    lib.remove(a)
    stats = sync.sync_sounds("me/sb", root, fetch=fake_fetch)
    assert stats["downloaded"] == 0 and stats["refused"] == 1 and not a.exists()
    assert lib.pick("usa", "reload") == mine  # le son GitHub supprimé ne revient pas
    assert (root / library.REFUSED_FILE).exists() and mine.exists()  # la synchro n'y touche pas


# ------------------------------------------------------------------ pads
def test_pads_folder(tmp_path):
    root, lib = _tree(tmp_path)
    src = _wav(tmp_path / "klaxon.wav")
    pad = lib.add_file(src, "pads", "")
    assert pad == root / "pads" / "klaxon.wav"
    arr = lib.add_array(np.zeros(100, np.float32), 22050, "pads", "", "rire")
    assert arr == root / "pads" / "rire.wav"
    entries = lib.entries("pads")
    assert [(e.nation, e.event, e.name) for e in entries] == [("pads", "", "klaxon"), ("pads", "", "rire")]
    assert all(e.nation != "pads" for e in lib.entries())  # pas mélangés aux sons des nations
    assert "pads" not in lib.counts()
    assert lib.entry(pad).nation == "pads"
    trashed = lib.remove(pad)
    assert trashed == root / ".corbeille" / "pads" / "klaxon.wav"
    assert lib.restore(trashed) == pad
    assert lib.move(pad, "usa", "reload") == root / "usa" / "reload" / "klaxon.wav"
    assert lib.move(root / "usa" / "reload" / "klaxon.wav", "pads", "") == pad


# ------------------------------------------------------------------ divers
def test_changing_root_reloads_everything(tmp_path):
    root, lib = _tree(tmp_path)
    lib.set_enabled(root / "germany" / "reload" / "a.wav", False)
    other = tmp_path / "autres"
    _wav(other / "germany" / "reload" / "a.wav")
    lib.root = other
    assert lib.root == other and lib.is_enabled(other / "germany" / "reload" / "a.wav")
    assert lib.pick("germany", "reload") == other / "germany" / "reload" / "a.wav"
    lib.root = root
    assert not lib.is_enabled(root / "germany" / "reload" / "a.wav")
    lib.clear_cache()  # utilisé par l'interface actuelle
    assert lib.load(root / "germany" / "reload" / "b.wav", 22050, 1).shape == (2205, 1)


def test_concurrent_use_does_not_crash(tmp_path):
    root, lib = _tree(tmp_path)
    a = root / "germany" / "reload" / "a.wav"
    errors = []
    stop = threading.Event()

    def player():
        try:
            while not stop.is_set():
                p = lib.pick("germany", "reload")
                if p is not None:
                    lib.load(p, 22050, 2)
                lib.entries()
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=player) for _ in range(3)]
    for t in threads:
        t.start()
    try:
        for i in range(40):
            lib.set_enabled(a, i % 2 == 0)
            lib.set_volume(a, 0.5 + (i % 3) * 0.5)
    finally:
        stop.set()
        for t in threads:
            t.join(timeout=5)
    assert errors == [] and not any(t.is_alive() for t in threads)
    assert json.loads((root / "library.json").read_text(encoding="utf-8"))["version"] == 1


# ------------------------------------------------------------------ après relecture
def _case_sensitive(folder):
    probe = folder / "CaSe.tmp"
    probe.write_text("x", encoding="utf-8")
    try:
        return not (folder / "case.tmp").exists()
    finally:
        probe.unlink()


def test_names_differing_only_by_case_never_collide(tmp_path):
    root, lib = _tree(tmp_path)
    x = np.zeros(1000, np.float32)
    assert lib.add_array(x, 22050, "germany", "reload", "A").name == "A_2.wav"  # a.wav existe
    src = _wav(tmp_path / "B.WAV", value=0.3)  # (un autre son que ceux du dossier)
    assert lib.add_file(src, "germany", "reload").name == "B_2.wav"
    assert unique_path(root / "germany" / "reload", "A_2").name == "A_3.wav"


def test_a_name_typed_with_its_extension_is_not_doubled(tmp_path):
    root, lib = _tree(tmp_path)
    a = root / "germany" / "reload" / "a.wav"
    assert lib.rename(a, "boum.wav").name == "boum.wav"
    assert lib.rename(root / "germany" / "reload" / "boum.wav", "Boum.WAV").name == "Boum.wav"
    x = np.zeros(1000, np.float32)
    assert lib.add_array(x, 22050, "germany", "reload", "tir.wav").name == "tir.wav"
    assert lib.add_array(x, 22050, "germany", "reload", "cri.mp3").name == "cri.wav"
    assert lib.add_file(_wav(tmp_path / "src.wav", value=0.3), "germany", "reload", "obus.flac").name == "obus.wav"
    assert lib.add_array(x, 22050, "germany", "reload", "v1.2").name == "v1.2.wav"  # pas une extension de son
    assert lib.add_array(x, 22050, "germany", "reload", ".wav").name == "wav.wav"  # jamais de nom vide
    with pytest.raises(LibraryError):
        lib.rename(root / "germany" / "reload" / "tir.wav", "  ")


def test_rename_to_another_case_never_overwrites_a_different_file(tmp_path):
    root, lib = _tree(tmp_path)
    folder = root / "germany" / "reload"
    if not _case_sensitive(folder):
        pytest.skip("disque insensible à la casse : TIR.wav et tir.wav sont le même fichier")
    tir = _wav(folder / "tir.wav", value=0.1)
    big = _wav(folder / "TIR.wav", value=0.9)
    before = big.read_bytes()
    with pytest.raises(NameTaken):
        lib.rename(tir, "TIR")
    assert tir.exists() and big.read_bytes() == before
    assert lib.rename(tir, "Tir").name == "Tir.wav"  # libre : seule la casse change


def test_new_sound_does_not_inherit_settings_of_a_vanished_one(tmp_path):
    root, lib = _tree(tmp_path)
    x = np.zeros(1000, np.float32)
    old = lib.add_array(x, 22050, "usa", "reload", "tir")
    lib.set_enabled(old, False)
    lib.set_volume(old, 0.2)
    os.remove(old)  # effacé dans l'Explorateur, ou retiré par la synchro GitHub
    new = lib.add_array(x, 22050, "usa", "reload", "tir")
    assert new == old and lib.is_enabled(new) and lib.volume_of(new) == 1.0
    assert "usa/reload/tir.wav" not in json.loads((root / "library.json").read_text("utf-8"))["sounds"]
    # même chose avec add_file, move, rename et restore vers un nom laissé libre
    for make in (lambda: lib.add_file(_wav(tmp_path / "src.wav"), "usa", "reload", "tir"),
                 lambda: lib.move(_wav(root / "usa" / "ready" / "tir.wav"), "usa", "reload"),
                 lambda: lib.rename(_wav(root / "usa" / "reload" / "autre.wav"), "tir"),
                 lambda: lib.restore(lib.remove(_wav(root / "usa" / "ready" / "tir.wav")))):
        lib.set_enabled(new, False)
        lib.set_volume(new, 0.2)
        os.remove(new)
        new = make()
        if new.parent.name == "ready":  # restore remet à sa place d'origine
            new = lib.move(new, "usa", "reload")
        assert new.name == "tir.wav" and lib.is_enabled(new) and lib.volume_of(new) == 1.0
    # un son déplacé AVEC ses réglages les garde
    lib.set_volume(new, 0.5)
    assert lib.volume_of(lib.move(new, "usa", "ready")) == 0.5


def test_settings_of_missing_or_outside_files_are_dropped_at_load(tmp_path):
    root, lib = _tree(tmp_path)
    a = root / "germany" / "reload" / "a.wav"
    lib.set_volume(a, 0.4)
    gone = lib.remove(root / "germany" / "reload" / "b.wav")
    assert gone.exists()
    raw = json.loads((root / "library.json").read_text("utf-8"))
    raw["sounds"].update({"usa/reload/parti.wav": {"enabled": False}, "../dehors.wav": {"enabled": False},
                          "/abs.wav": {"volume": 0.1}, "a\\b.wav": {"volume": 0.1}})
    (root / "library.json").write_text(json.dumps(raw), encoding="utf-8")
    again = SoundLibrary(root)
    assert again.meta_error is None and again._meta == {"germany/reload/a.wav": {"volume": 0.4}}
    _wav(root / "usa" / "reload" / "parti.wav")  # déposé à la main plus tard : comme neuf
    assert again.is_enabled(root / "usa" / "reload" / "parti.wav")


def test_library_json_locked_is_not_overwritten(tmp_path, monkeypatch):
    root, lib = _tree(tmp_path)
    a, b = root / "germany" / "reload" / "a.wav", root / "germany" / "reload" / "b.wav"
    lib.set_volume(a, 0.4)
    lib.set_enabled(a, False)
    good = (root / "library.json").read_bytes()
    monkeypatch.setattr(library, "READ_WAIT", 0.0)
    real, fails = type(root).read_bytes, [1]

    def locked(self):
        if self.name == "library.json" and fails[0] > 0:
            fails[0] -= 1
            raise PermissionError(13, "Permission denied")
        return real(self)

    monkeypatch.setattr(type(root), "read_bytes", locked)
    once = SoundLibrary(root)  # verrouillé un instant : on réessaie
    assert once.meta_error is None and once.volume_of(a) == 0.4 and not once.is_enabled(a)
    fails[0] = 99
    blocked = SoundLibrary(root)  # verrouillé pour de bon
    assert blocked.meta_error and "Je n'arrive pas à lire" in blocked.meta_error
    assert not (root / "library.abime.json").exists()
    blocked.set_volume(b, 0.9)  # le joueur règle un autre son : l'ancien fichier est gardé
    assert (root / "library.abime.json").read_bytes() == good
    fails[0] = 0
    assert SoundLibrary(root)._meta == {"germany/reload/b.wav": {"volume": 0.9}}


@pytest.mark.parametrize("content", [
    "[" * 100000,
    '{"sounds": {"germany/reload/a.wav": {"volume": 1' + "0" * 400 + "}}}",
    '{"sounds": {"germany/reload/a.wav": ' + "[" * 100000,
])
def test_library_json_deep_nesting_and_giant_numbers(tmp_path, content):
    root, _ = _tree(tmp_path)
    (root / "library.json").write_text(content, encoding="utf-8")
    (root / ".github_sync.json").write_text("[" * 100000, encoding="utf-8")
    lib = SoundLibrary(root)
    a = root / "germany" / "reload" / "a.wav"
    assert lib.volume_of(a) == 1.0 and lib.source_of(a) == "local"
    assert len(lib.entries()) == 4
    for bad in (10 ** 400, float("nan"), "1", None, True):
        with pytest.raises(LibraryError):
            lib.set_volume(a, bad)
    assert lib.set_volume(a, np.float32(0.5)) == 0.5


def test_remove_succeeds_even_if_settings_cannot_be_saved(tmp_path, monkeypatch):
    root, lib = _tree(tmp_path)
    a, b = root / "germany" / "reload" / "a.wav", root / "germany" / "reload" / "b.wav"
    lib.set_volume(a, 0.4)

    def full_disk(self):
        raise LibraryError("Impossible d'enregistrer le réglage (disque plein).")

    monkeypatch.setattr(SoundLibrary, "_save_meta", full_disk)
    gone = lib.remove(a)  # le son a bougé : on le dit, pas d'erreur
    assert gone.exists() and not a.exists() and lib.trash() == [gone] and lib.volume_of(gone) == 0.4
    back = lib.restore(gone)
    assert back == a and a.exists() and lib.volume_of(a) == 0.4
    assert lib.move(a, "usa", "reload").exists() and lib.rename(b, "c").name == "c.wav"
    # un réglage qui ne s'enregistre pas : erreur, et la bibliothèque ne fait pas croire le contraire
    c = root / "germany" / "reload" / "c.wav"
    with pytest.raises(LibraryError):
        lib.set_enabled(c, False)
    with pytest.raises(LibraryError):
        lib.set_volume(c, 0.1)
    assert lib.is_enabled(c) and lib.volume_of(c) == 1.0 and lib.entry(c).enabled


def test_github_sound_does_not_move_when_its_refusal_cannot_be_saved(tmp_path, monkeypatch):
    """Sans refus enregistré, la synchro remettrait la voix : alors rien ne bouge."""
    root, lib = _tree(tmp_path)
    a = root / "germany" / "reload" / "a.wav"
    _github(root, "germany/reload/a.wav")

    def full_disk(*args, **kwargs):
        raise LibraryError("Impossible d'enregistrer le réglage (disque plein).")

    monkeypatch.setattr(library, "update_refused", full_disk)
    for action in (lambda: lib.rename(a, "copie"), lambda: lib.move(a, "usa", "reload"),
                   lambda: lib.remove(a)):
        with pytest.raises(LibraryError) as err:
            action()
        assert str(err.value).count("Impossible") == 1, str(err.value)
        assert a.exists() and lib.is_enabled(a) and lib.trash() == []
    assert not (a.parent / "copie.wav").exists() and not (root / "usa" / "reload" / "a.wav").exists()


def test_github_sound_refusal_is_undone_when_the_move_fails(tmp_path, monkeypatch):
    root, lib = _tree(tmp_path)
    a = root / "germany" / "reload" / "a.wav"
    _github(root, "germany/reload/a.wav")
    real_rename = type(a).rename

    def locked(self, target):
        if self == a:
            raise PermissionError(13, "Fichier ouvert ailleurs")
        return real_rename(self, target)

    monkeypatch.setattr(type(a), "rename", locked)
    with pytest.raises(LibraryError):
        lib.remove(a)
    assert a.exists() and library.read_refused(root) == {}


@pytest.mark.parametrize("x", [np.zeros((100, 0), np.float32), [[0.1, 0.2], [0.3]], "son", None,
                               np.zeros((2, 3, 4), np.float32)])
def test_things_that_are_not_sounds_are_refused(tmp_path, x):
    root, lib = _tree(tmp_path)
    with pytest.raises(LibraryError):
        library.as_float_audio(x)
    with pytest.raises(LibraryError):
        lib.add_array(x, 22050, "germany", "reload", "x")
    assert not (root / "germany" / "reload" / "x.wav").exists()


def test_add_array_accepts_numpy_sample_rates(tmp_path):
    root, lib = _tree(tmp_path)
    x = np.zeros(1000, np.float32)
    for i, sr in enumerate((np.int64(44100), np.int32(22050), np.float64(48000.0), 44100)):
        assert sf.info(str(lib.add_array(x, sr, "usa", "reload", f"s{i}"))).samplerate == int(sr)
    for bad in (0, 500, 10 ** 7, "44100", None, True, float("nan"), 10 ** 400):
        with pytest.raises(LibraryError):
            lib.add_array(x, bad, "usa", "reload", "bad")


# ------------------------------------------------------------------ écritures sûres (MIGRATION-4, -5)
def test_damaged_sound_settings_come_back_from_the_previous_version(tmp_path):
    """library.json rempli de zéros (coupure de courant) : les réglages des sons reviennent de
    la version d'avant, gardée à côté."""
    root, lib = _tree(tmp_path)
    a, b = root / "germany" / "reload" / "a.wav", root / "germany" / "reload" / "b.wav"
    lib.set_enabled(a, False)
    lib.set_volume(b, 0.4)  # la version d'avant (a décoché) est gardée
    assert (root / "library.precedent.json").exists()
    good = (root / library.META_FILE).read_bytes()
    (root / library.META_FILE).write_bytes(b"\0" * len(good))
    again = SoundLibrary(root)
    assert again.meta_error is None and not again.is_enabled(a)
    assert (root / "library.abime.json").exists()


def _refused_voice(tmp_path):
    root, lib = _tree(tmp_path)
    a = root / "germany" / "reload" / "a.wav"
    import hashlib

    data = a.read_bytes()
    sha = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()  # comme Git
    (root / ".github_sync.json").write_text(json.dumps({"germany/reload/a.wav": sha}), "utf-8")
    lib.remove(a)  # à la corbeille + refusée
    return root, lib, sha


def test_damaged_refused_list_comes_back_from_the_previous_version(tmp_path):
    root, lib, sha = _refused_voice(tmp_path)
    library.update_refused(root, add={"usa/reload/x.wav": "s1"})  # garde la version d'avant
    good = (root / library.REFUSED_FILE).read_bytes()
    (root / library.REFUSED_FILE).write_bytes(b"\0" * len(good))
    assert library.read_refused(root) == {"germany/reload/a.wav": sha}


def test_damaged_refused_list_without_copy_is_found_again_in_the_trash(tmp_path):
    """Liste des refusés illisible et sans copie : les voix de GitHub qui sont dans la corbeille
    (et plus à leur place) restent refusées, au lieu de toutes revenir."""
    root, lib, sha = _refused_voice(tmp_path)
    (root / library.REFUSED_FILE).write_bytes(b"\0" * 80)
    (root / ".github_refus.precedent.json").unlink(missing_ok=True)
    assert library.read_refused(root) == {"germany/reload/a.wav": sha}
    library.update_refused(root, add={"usa/reload/x.wav": "s1"})  # réparée à l'écriture suivante
    assert json.loads((root / library.REFUSED_FILE).read_text("utf-8"))["sounds"] == {
        "germany/reload/a.wav": sha, "usa/reload/x.wav": "s1"}
    # « Tout remettre » : la liste et sa copie s'en vont ensemble
    library.update_refused(root, drop=["germany/reload/a.wav", "usa/reload/x.wav"])
    assert not (root / library.REFUSED_FILE).exists()
    assert not (root / ".github_refus.precedent.json").exists()
