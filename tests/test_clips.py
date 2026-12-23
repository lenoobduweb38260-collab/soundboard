import subprocess
import sys
import threading
from pathlib import Path

import numpy as np
import pytest

from wt_soundboard import clips

sf = pytest.importorskip("soundfile")

SR = 44100


def tone(seconds: float, freq: float = 440.0, amp: float = 0.5, sr: int = SR) -> np.ndarray:
    t = np.arange(int(sr * seconds)) / sr
    return (amp * np.sin(2 * np.pi * freq * t)).astype(np.float32)


def silence(seconds: float, sr: int = SR) -> np.ndarray:
    return np.zeros(int(sr * seconds), dtype=np.float32)


# ------------------------------------------------------------------ import
def test_import_is_light():
    """Le module s'importe sans scipy ni soundfile (imports paresseux)."""
    code = ("import sys; import wt_soundboard.clips; "
            "bad = [m for m in ('scipy', 'soundfile') if m in sys.modules]; "
            "print(bad); sys.exit(1 if bad else 0)")
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         cwd=Path(__file__).resolve().parents[1])
    assert res.returncode == 0, res.stdout + res.stderr


# ------------------------------------------------------------------ lecture / écriture
def test_missing_sound_library_message_speaks_to_the_player(monkeypatch):
    """Il manque un morceau de l'exe : une phrase simple, sans nom de bibliothèque."""
    monkeypatch.setitem(sys.modules, "soundfile", None)  # « import soundfile » échoue
    with pytest.raises(clips.ClipError) as e:
        clips._soundfile()
    text = str(e.value)
    assert "retélécharge" in text and "soundfile" not in text and "nstalle" not in text


def test_save_load_roundtrip_wav_pcm16(tmp_path):
    x = tone(0.5)
    out = clips.save_clip(tmp_path / "sous" / "dossier" / "voix.wav", x, SR)
    assert out == tmp_path / "sous" / "dossier" / "voix.wav"
    info = sf.info(str(out))
    assert (info.format, info.subtype, info.channels, info.samplerate) == ("WAV", "PCM_16", 1, SR)
    y, sr = clips.load_clip(out)
    assert sr == SR and y.dtype == np.float32 and y.ndim == 1 and len(y) == len(x)
    assert np.max(np.abs(y - x)) < 1e-3
    assert [p.name for p in out.parent.iterdir()] == ["voix.wav"]  # aucun fichier temporaire


@pytest.mark.parametrize("ext,fmt", [(".ogg", "OGG"), (".flac", "FLAC"), (".OGG", "OGG")])
def test_save_other_formats(tmp_path, ext, fmt):
    x = tone(3.0)  # plusieurs blocs d'écriture
    out = clips.save_clip(tmp_path / f"voix{ext}", x, SR)
    assert out.suffix == ext and sf.info(str(out)).format == fmt
    y, sr = clips.load_clip(out)
    assert sr == SR and abs(len(y) - len(x)) < 2048
    assert 0.3 < np.max(np.abs(y)) < 0.6


@pytest.mark.parametrize("name,expected", [
    ("voix", "voix.wav"), ("voix.mp3", "voix.wav"), ("voix.M4A", "voix.wav"), ("voix.aiff", "voix.wav"),
    # un point dans le nom n'est pas une extension : rien n'est coupé
    ("voix.txt", "voix.txt.wav"), ("v1.2", "v1.2.wav"), ("Tir v1.2 final", "Tir v1.2 final.wav"),
    ("M. Dupont", "M. Dupont.wav"), ("Feu ! 2.0", "Feu ! 2.0.wav"), ("12.7 mm", "12.7 mm.wav"),
    ("char n°1. en avant", "char n°1. en avant.wav"), ("fin.", "fin.wav"),
])
def test_save_unknown_extension_becomes_wav(tmp_path, name, expected):
    out = clips.save_clip(tmp_path / name, tone(0.1), SR)
    assert out.name == expected and sf.info(str(out)).format == "WAV"
    assert [q.name for q in tmp_path.iterdir()] == [expected]


def test_save_never_overwrites_a_neighbour_when_it_changes_the_name(tmp_path):
    """Le nom écrit diffère du nom demandé : un autre son du joueur ne doit pas disparaître."""
    old = np.full(SR, 0.25, dtype=np.float32)
    new = np.full(SR // 2, -0.5, dtype=np.float32)
    for existing, asked, written in (("Tir v1.wav", "Tir v1.2 final", "Tir v1.2 final.wav"),
                                     ("voix.wav", "voix.mp3", "voix_2.wav"),
                                     ("cri.wav", "cri", "cri_2.wav")):
        clips.save_clip(tmp_path / existing, old, SR)
        out = clips.save_clip(tmp_path / asked, new, SR)
        assert out.name == written
        kept, _ = clips.load_clip(tmp_path / existing)
        assert len(kept) == SR and kept[0] == pytest.approx(0.25, abs=1e-3)  # intact
        assert len(clips.load_clip(out)[0]) == SR // 2
    again = clips.save_clip(tmp_path / "voix.mp3", new, SR)  # encore : toujours un nouveau nom
    assert again.name == "voix_3.wav"
    assert not list(tmp_path.glob("*.tmp")) and not list(tmp_path.glob(".*"))


def test_save_without_overwrite_takes_the_next_free_name(tmp_path):
    a = clips.save_clip(tmp_path / "tir.wav", np.full(100, 0.1, np.float32), SR, overwrite=False)
    b = clips.save_clip(tmp_path / "tir.wav", np.full(200, 0.2, np.float32), SR, overwrite=False)
    c = clips.save_clip(tmp_path / "tir.wav", np.full(300, 0.3, np.float32), SR, overwrite=False)
    assert [q.name for q in (a, b, c)] == ["tir.wav", "tir_2.wav", "tir_3.wav"]
    assert [len(clips.load_clip(q)[0]) for q in (a, b, c)] == [100, 200, 300]
    d = clips.save_clip(tmp_path / "tir.ogg", tone(0.2), SR, overwrite=False)
    assert d.name == "tir.ogg"  # autre extension = autre fichier : rien à remplacer
    e = clips.save_clip(tmp_path / "tir.wav", np.full(50, 0.5, np.float32), SR)  # défaut : remplace
    assert e == a and len(clips.load_clip(a)[0]) == 50
    assert sorted(q.name for q in tmp_path.iterdir()) == ["tir.ogg", "tir.wav", "tir_2.wav", "tir_3.wav"]


def test_save_without_overwrite_from_many_threads_loses_nothing(tmp_path):
    """Plusieurs enregistrements demandent le même nom libre en même temps : aucun n'est perdu."""
    count = 12
    wanted = clips.unique_path(tmp_path, "capture")  # tous reçoivent le même chemin
    barrier = threading.Barrier(count)
    written: list[Path] = []
    errors: list[BaseException] = []

    def record(i: int) -> None:
        try:
            barrier.wait(5)
            written.append(clips.save_clip(wanted, np.full(100 + i, 0.5, np.float32), SR,
                                           overwrite=False))
        except BaseException as exc:  # noqa: BLE001 - on veut tout voir
            errors.append(exc)

    threads = [threading.Thread(target=record, args=(i,)) for i in range(count)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    assert not errors
    names = sorted(q.name for q in tmp_path.iterdir())
    assert len(names) == count and len(set(written)) == count
    assert set(names) == {"capture.wav"} | {f"capture_{i}.wav" for i in range(2, count + 1)}
    assert sorted(len(clips.load_clip(q)[0]) for q in written) == [100 + i for i in range(count)]


def test_save_without_overwrite_on_a_disk_without_links(tmp_path, monkeypatch):
    """Clé USB (exFAT) : pas de liens ; le nom est réservé puis rempli, toujours sans écraser."""
    def no_link(src, dst):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(clips.os, "link", no_link)
    a = clips.save_clip(tmp_path / "tir.wav", np.full(100, 0.1, np.float32), SR, overwrite=False)
    b = clips.save_clip(tmp_path / "tir.wav", np.full(200, 0.2, np.float32), SR, overwrite=False)
    assert (a.name, b.name) == ("tir.wav", "tir_2.wav")
    assert [len(clips.load_clip(q)[0]) for q in (a, b)] == [100, 200]

    def boom(src, dst):
        raise OSError("disque plein")

    monkeypatch.setattr(clips.os, "replace", boom)
    monkeypatch.setattr(clips.os, "rename", boom)  # sous Windows, c'est rename qui pose le fichier
    with pytest.raises(clips.ClipError):
        clips.save_clip(tmp_path / "neuf.wav", tone(0.1), SR, overwrite=False)
    assert sorted(q.name for q in tmp_path.iterdir()) == ["tir.wav", "tir_2.wav"]  # ni reste ni vide


def test_save_without_overwrite_windows_way(tmp_path, monkeypatch):
    """Sous Windows, ``os.rename`` refuse d'écraser : c'est lui qui est utilisé (rejoué ici)."""
    real_rename = clips.os.rename
    calls = []

    def windows_rename(src, dst):
        calls.append(Path(dst).name)
        if Path(dst).exists():
            raise FileExistsError(183, "Impossible de créer un fichier déjà existant")
        real_rename(src, dst)

    def no_link(src, dst):
        raise AssertionError("os.link ne doit pas servir sous Windows")

    monkeypatch.setattr(clips, "_WINDOWS", True)
    monkeypatch.setattr(clips.os, "rename", windows_rename)
    monkeypatch.setattr(clips.os, "link", no_link)
    a = clips.save_clip(tmp_path / "tir.wav", np.full(100, 0.1, np.float32), SR, overwrite=False)
    b = clips.save_clip(tmp_path / "tir.wav", np.full(200, 0.2, np.float32), SR, overwrite=False)
    assert (a.name, b.name) == ("tir.wav", "tir_2.wav") and calls == ["tir.wav", "tir.wav", "tir_2.wav"]
    assert [len(clips.load_clip(q)[0]) for q in (a, b)] == [100, 200]
    assert sorted(q.name for q in tmp_path.iterdir()) == ["tir.wav", "tir_2.wav"]


@pytest.mark.parametrize("ext", [".wav", ".ogg", ".flac"])
@pytest.mark.parametrize("empty", [np.zeros(0, np.float32), np.zeros((0, 2), np.float32),
                                   np.zeros((100, 0), np.float32), [], None])
def test_save_empty_clip_is_refused(tmp_path, ext, empty):
    with pytest.raises(clips.ClipError, match="rien à enregistrer"):
        clips.save_clip(tmp_path / f"vide{ext}", empty, SR)
    assert list(tmp_path.iterdir()) == []


def test_save_empty_clip_does_not_touch_an_existing_file(tmp_path):
    p = clips.save_clip(tmp_path / "a.wav", tone(0.2), SR)
    before = p.read_bytes()
    with pytest.raises(clips.ClipError):
        clips.save_clip(p, np.zeros(0, np.float32), SR)
    assert p.read_bytes() == before


def test_save_integer_input_has_the_same_level_in_mono_and_stereo(tmp_path):
    mono = (tone(0.1) * 16000).astype(np.int16)  # crête à 8000 sur 32767
    stereo = np.stack([mono, mono], axis=1)
    y1, _ = clips.load_clip(clips.save_clip(tmp_path / "m.wav", mono, SR))
    out = clips.save_clip(tmp_path / "s.wav", stereo, SR)
    y2, _ = clips.load_clip(out)
    assert sf.info(str(out)).channels == 2
    assert np.max(np.abs(y1)) == pytest.approx(8000 / 32767, abs=2e-3)
    assert np.max(np.abs(y2)) == pytest.approx(8000 / 32767, abs=2e-3)  # et pas 1.0 (saturé)
    assert np.max(np.abs(y1 - y2)) < 1e-3


@pytest.mark.parametrize("path", ["", ".", None])
def test_save_without_a_name(path):
    with pytest.raises(clips.ClipError, match="nom du fichier"):
        clips.save_clip(path, tone(0.1), SR)


@pytest.mark.parametrize("sr", [float("nan"), float("inf") * 0, None, "abc", -44100, 0, 0.4])
def test_save_bad_samplerate(tmp_path, sr):
    with pytest.raises(clips.ClipError, match="Fréquence"):
        clips.save_clip(tmp_path / "a.wav", tone(0.1), sr)
    assert list(tmp_path.iterdir()) == []


def test_save_something_that_is_not_sound(tmp_path):
    for junk in (np.array(["a", "b"]), np.array([["a", "b"], ["c", "d"]]), [object()]):
        with pytest.raises(clips.ClipError, match="pas un son"):
            clips.save_clip(tmp_path / "a.wav", junk, SR)
    with pytest.raises(clips.ClipError, match="pas un son"):
        clips.to_mono(np.array(["a", "b"]))
    with pytest.raises(clips.ClipError):
        clips.load_clip(None)
    assert list(tmp_path.iterdir()) == []


def test_save_clips_values_and_replaces_atomically(tmp_path):
    p = tmp_path / "a.wav"
    clips.save_clip(p, tone(0.2), SR)
    loud = np.array([0.0, 3.0, -3.0, np.nan, np.inf], dtype=np.float32)
    clips.save_clip(p, loud, 8000)
    y, sr = clips.load_clip(p)
    assert sr == 8000 and len(y) == 5
    assert np.all(np.abs(y) <= 1.0) and y[1] > 0.99 and y[2] < -0.99 and y[3] == 0
    assert [q.name for q in tmp_path.iterdir()] == ["a.wav"]
    for ext in (".ogg", ".flac"):  # trop fort : écrêté proprement dans tous les formats
        y, _ = clips.load_clip(clips.save_clip(tmp_path / f"fort{ext}", clips.gain(tone(0.3), 20), SR))
        assert 0.9 < np.max(np.abs(y)) < 1.2


def test_save_stereo_and_int16_input(tmp_path):
    stereo = np.stack([tone(0.1), -tone(0.1)], axis=1)
    out = clips.save_clip(tmp_path / "st.wav", stereo, SR)
    assert sf.info(str(out)).channels == 2
    y, _ = clips.load_clip(out)  # relu en mono : gauche + droite opposés = silence
    assert np.max(np.abs(y)) < 1e-3
    ints = (tone(0.1) * 32767).astype(np.int16)
    y2, _ = clips.load_clip(clips.save_clip(tmp_path / "i.wav", ints, SR))
    assert abs(np.max(np.abs(y2)) - 0.5) < 0.01


def test_save_errors_are_french_and_leave_nothing(tmp_path):
    with pytest.raises(clips.ClipError, match="Fréquence"):
        clips.save_clip(tmp_path / "a.wav", tone(0.1), 0)
    blocker = tmp_path / "fichier"
    blocker.write_text("x", encoding="utf-8")
    with pytest.raises(clips.ClipError, match="Impossible d'enregistrer"):
        clips.save_clip(blocker / "a.wav", tone(0.1), SR)  # le « dossier » est un fichier
    assert sorted(q.name for q in tmp_path.iterdir()) == ["fichier"]


def test_save_failure_keeps_previous_file(tmp_path, monkeypatch):
    p = tmp_path / "a.wav"
    clips.save_clip(p, tone(0.2), SR)
    before = p.read_bytes()

    def boom(src, dst):
        raise OSError("disque plein")

    monkeypatch.setattr(clips.os, "replace", boom)
    with pytest.raises(clips.ClipError):
        clips.save_clip(p, tone(0.4), SR)
    assert p.read_bytes() == before
    assert [q.name for q in tmp_path.iterdir()] == ["a.wav"]


def test_load_errors(tmp_path):
    with pytest.raises(clips.ClipError, match="introuvable"):
        clips.load_clip(tmp_path / "absent.wav")
    with pytest.raises(clips.ClipError, match="introuvable"):
        clips.load_clip(tmp_path)  # un dossier
    bad = tmp_path / "faux.wav"
    bad.write_bytes(b"ceci n'est pas un son" * 10)
    with pytest.raises(clips.ClipError, match="Impossible de lire"):
        clips.load_clip(bad)
    empty = tmp_path / "vide.wav"
    empty.write_bytes(b"")
    with pytest.raises(clips.ClipError):
        clips.load_clip(empty)
    assert issubclass(clips.ClipError, ValueError)


def test_load_stereo_is_downmixed(tmp_path):
    stereo = np.stack([tone(0.2, amp=0.8), silence(0.2)], axis=1)
    sf.write(str(tmp_path / "st.wav"), stereo, 22050, subtype="PCM_16")
    y, sr = clips.load_clip(str(tmp_path / "st.wav"))  # accepte aussi une chaîne
    assert sr == 22050 and y.ndim == 1 and abs(np.max(np.abs(y)) - 0.4) < 0.01


def test_load_mp3(tmp_path):
    if "MP3" not in sf.available_formats():
        pytest.skip("cette version de libsndfile ne sait pas écrire de mp3")
    sf.write(str(tmp_path / "voix.mp3"), tone(1.0), SR, format="MP3")
    y, sr = clips.load_clip(tmp_path / "voix.mp3")
    assert sr == SR and y.ndim == 1 and abs(len(y) - SR) < 4000 and 0.4 < np.max(np.abs(y)) < 0.6


def test_load_zero_length_file(tmp_path):
    sf.write(str(tmp_path / "z.wav"), np.zeros(0, dtype=np.float32), SR)
    y, sr = clips.load_clip(tmp_path / "z.wav")
    assert len(y) == 0 and y.dtype == np.float32 and sr == SR


# ------------------------------------------------------------------ rognage
def test_auto_trim_finds_the_useful_part():
    x = np.concatenate([silence(0.5), tone(1.0), silence(0.7)])
    start, end = clips.auto_trim(x, SR)
    assert abs(start - (0.5 - 0.03) * SR) <= 0.006 * SR
    assert abs(end - (1.5 + 0.03) * SR) <= 0.006 * SR
    start0, end0 = clips.auto_trim(x, SR, pad_ms=0)
    assert start < start0 <= 0.5 * SR + 1 and 1.5 * SR - 1 <= end0 < end


def test_auto_trim_is_independent_of_level():
    x = np.concatenate([silence(0.3), tone(0.5), silence(0.3)])
    assert clips.auto_trim(x, SR) == clips.auto_trim(x * 0.01, SR)


def test_auto_trim_ignores_background_noise():
    rng = np.random.default_rng(3)
    x = np.concatenate([silence(0.6), tone(0.8), silence(0.6)])
    x = x + (0.5 * 10 ** (-30 / 20) * rng.standard_normal(len(x))).astype(np.float32)
    start, end = clips.auto_trim(x, SR)  # bruit à -30 dB : au-dessus du seuil de -40 dB
    assert abs(start - 0.57 * SR) <= 0.01 * SR and abs(end - 1.43 * SR) <= 0.01 * SR


def test_auto_trim_keeps_quiet_tail_above_threshold():
    x = np.concatenate([silence(0.2), tone(0.3), tone(0.3, amp=0.5 * 10 ** (-30 / 20)), silence(0.2)])
    _, end = clips.auto_trim(x, SR, pad_ms=0)
    assert abs(end - 0.8 * SR) <= 0.006 * SR  # la fin faible (-30 dB) est gardée
    _, end = clips.auto_trim(x, SR, threshold_db=-20, pad_ms=0)
    assert abs(end - 0.5 * SR) <= 0.006 * SR  # seuil plus haut : elle est coupée


def voice_like(seed: int, syllables: int = 7) -> np.ndarray:
    """Phrase de synthèse : syllabes de niveaux très différents qui s'éteignent l'une sur l'autre.

    Comme une vraie voix, il n'y a pas de vrai silence à l'intérieur ; la première et la
    dernière syllabe sont faibles (-28 dB) et la fin s'éteint doucement.
    """
    rng = np.random.default_rng(seed)
    t = np.arange(int(SR * (0.16 * syllables + 0.3))) / SR
    env = np.zeros(len(t))
    pos = 0.0
    for i in range(syllables):
        if i in (0, syllables - 1):
            level_db = -28.0
        else:
            level_db = 0.0 if i == syllables // 2 else -rng.uniform(0, 22)
        attack = np.clip((t - pos) / 0.012, 0, 1)
        decay = np.exp(-np.clip(t - pos - 0.012, 0, None) / rng.uniform(0.03, 0.07))
        env += 10 ** (level_db / 20) * attack * decay
        pos += rng.uniform(0.11, 0.2)
    carrier = (np.sin(2 * np.pi * 180 * t) + 0.5 * np.sin(2 * np.pi * 360 * t + 1)
               + 0.3 * np.sin(2 * np.pi * 900 * t + 2))
    x = (env * carrier)[:int(SR * (pos + 0.25))]
    return (0.5 * x / np.max(np.abs(x))).astype(np.float32)


def test_auto_trim_fade_is_not_cut_at_an_audible_level():
    """Son sans vrai silence (fondus de 1 s) : le seuil demandé (-40 dB) est respecté."""
    t = np.arange(4 * SR) / SR
    ramp = np.clip(np.minimum(t / 1.0, (4 - t) / 1.0), 0, 1)
    x = (0.5 * np.sin(2 * np.pi * 220 * t) * ramp).astype(np.float32)
    start, end = clips.auto_trim(x, SR, pad_ms=0)
    assert ramp[start] <= 10 ** (-38 / 20) and ramp[end - 1] <= 10 ** (-38 / 20)  # coupé vers -40 dB
    assert start < 0.02 * SR and end > 3.98 * SR
    for threshold in (-60, -40, -30):  # et jamais plus haut que -20 dB, quel que soit le réglage
        start, end = clips.auto_trim(x, SR, threshold_db=threshold, pad_ms=0)
        assert ramp[start] < 0.1 and ramp[end - 1] < 0.1


@pytest.mark.parametrize("seed", [0, 3, 4, 5, 6])
@pytest.mark.parametrize("pad_ms", [30, 0])
def test_auto_trim_twice_changes_nothing(seed, pad_ms):
    """Rogner un son déjà rogné ne le raccourcit pas encore (début et fin faibles gardés)."""
    voice = voice_like(seed)
    first = int(0.7 * SR)
    x = np.concatenate([silence(0.7), voice, silence(0.9)])
    start, end = clips.auto_trim(x, SR, pad_ms=pad_ms)
    pad = SR * pad_ms / 1000
    assert first - pad - 1 <= start <= first - pad + 0.01 * SR  # dès la première syllabe, faible
    assert first + len(voice) - 0.4 * SR <= end <= first + len(voice)  # fin : quand elle s'éteint
    once = x[start:end]
    start2, end2 = clips.auto_trim(once, SR, pad_ms=pad_ms)
    slack = int(SR * 0.005) + 1  # une tranche de mesure
    assert start2 <= slack and end2 >= len(once) - slack, (start2, len(once) - end2)


def test_auto_trim_twice_with_background_noise():
    rng = np.random.default_rng(5)
    voice = tone(0.8)
    x = np.concatenate([silence(0.6), voice, silence(0.6)])
    x = x + (0.5 * 10 ** (-34 / 20) * rng.standard_normal(len(x))).astype(np.float32)
    start, end = clips.auto_trim(x, SR)  # souffle à -34 dB : plus fort que le seuil de -40 dB
    assert abs(start - 0.57 * SR) <= 0.01 * SR and abs(end - 1.43 * SR) <= 0.01 * SR
    once = x[start:end]
    assert clips.auto_trim(once, SR) == (0, len(once))


def test_auto_trim_never_cuts_louder_than_minus_20_db():
    """Fond sonore fort et régulier (-16 dB) : trop fort pour être coupé d'office, tout est gardé."""
    rng = np.random.default_rng(7)
    x = np.concatenate([silence(0.6), tone(0.8), silence(0.6)])
    x = x + (0.5 * 10 ** (-16 / 20) * rng.standard_normal(len(x))).astype(np.float32)
    assert clips.auto_trim(x, SR) == (0, len(x))
    assert clips.auto_trim(x, SR, threshold_db=-10, pad_ms=0)[0] > 0.5 * SR  # sauf si on le demande


@pytest.mark.parametrize("x", [np.zeros(0, np.float32), np.zeros(1000, np.float32),
                               np.ones(3, np.float32), tone(1.0)])
def test_auto_trim_edge_cases(x):
    start, end = clips.auto_trim(x, SR)
    assert (start, end) == (0, len(x))


def test_auto_trim_pad_stays_inside_and_accepts_stereo():
    x = np.concatenate([silence(0.01), tone(0.2), silence(0.01)])
    assert clips.auto_trim(x, SR, pad_ms=500) == (0, len(x))
    st = np.stack([x, x], axis=1)
    assert clips.auto_trim(st, SR, pad_ms=500) == (0, len(x))


def test_crop():
    x = np.arange(SR * 2, dtype=np.float32) / (SR * 2)
    y = clips.crop(x, SR, 0.5, 1.5)
    assert len(y) == SR and y[0] == x[SR // 2] and y.dtype == np.float32
    y[0] = 99
    assert x[SR // 2] != 99  # copie
    assert len(clips.crop(x, SR, -3, 99)) == len(x)
    assert np.array_equal(clips.crop(x, SR, 1.5, 0.5), clips.crop(x, SR, 0.5, 1.5))
    assert len(clips.crop(x, SR, 1.0, None)) == SR
    assert len(clips.crop(x, SR, 5, 6)) == 0 and len(clips.crop(x[:0], SR, 0, 1)) == 0


def test_fade():
    x = np.ones(SR, dtype=np.float32)
    y = clips.fade(x, SR, in_ms=10, out_ms=50)
    n_in, n_out = int(SR * 0.01), int(SR * 0.05)
    assert y[0] == 0 and abs(y[-1]) < 1e-6 and np.all(y[n_in:-n_out] == 1)
    assert np.all(np.diff(y[:n_in]) >= 0) and np.all(np.diff(y[-n_out:]) <= 0)
    assert np.all(x == 1)  # l'entrée n'est pas modifiée
    assert np.array_equal(clips.fade(x, SR, 0, 0), x)
    short = clips.fade(np.ones(10, dtype=np.float32), SR)  # plus court que les fondus
    assert len(short) == 10 and short[0] == 0 and np.max(short) <= 1
    assert len(clips.fade(np.zeros(0, np.float32), SR)) == 0
    assert len(clips.fade(np.ones(1, np.float32), SR)) == 1


# ------------------------------------------------------------------ valeurs bizarres
NAN, INF = float("nan"), float("inf")
ODD = [NAN, INF, -INF, None, "abc", 1e300, -1e300, 0, -1]


@pytest.mark.parametrize("odd", ODD)
def test_odd_numbers_never_raise_raw_errors(odd, tmp_path):
    """NaN, infini, None, texte… : jamais d'exception Python brute, au pire une ``ClipError``."""
    x = tone(0.2)
    calls = [
        lambda: clips.crop(x, SR, odd, 0.1), lambda: clips.crop(x, SR, 0.05, odd),
        lambda: clips.crop(x, odd, 0.0, 0.1), lambda: clips.crop(x, odd, 0.0, None),
        lambda: clips.fade(x, SR, in_ms=odd), lambda: clips.fade(x, SR, out_ms=odd),
        lambda: clips.fade(x, odd),
        lambda: clips.auto_trim(x, SR, threshold_db=odd), lambda: clips.auto_trim(x, SR, pad_ms=odd),
        lambda: clips.auto_trim(x, odd),
        lambda: clips.waveform_peaks(x, odd),
        lambda: clips.gain(x, odd), lambda: clips.normalize(x, peak_db=odd),
        lambda: clips.normalize(x, target_rms_db=odd), lambda: clips.duration(x, odd),
        lambda: clips.clean(x, odd),
    ]
    for i, call in enumerate(calls):
        out = call()
        if isinstance(out, np.ndarray):
            assert np.isfinite(out).all(), i
    for call in (lambda: clips.resample(x, odd, SR), lambda: clips.resample(x, SR, odd),
                 lambda: clips.save_clip(tmp_path / "a.wav", x, odd)):
        try:
            call()
        except clips.ClipError:
            pass


def test_odd_numbers_give_sensible_results():
    x = tone(1.0)
    assert len(clips.crop(x, 0, 0.0, None)) == 0 and len(clips.crop(x, 0, 0.0, 1.0)) == 0
    assert len(clips.crop(x, SR, 0.5, INF)) == SR // 2  # jusqu'à la fin
    assert len(clips.crop(x, SR, NAN, 0.25)) == SR // 4  # depuis le début
    assert len(clips.crop(x, SR, 0.5, NAN)) == SR // 2
    assert len(clips.crop(x, SR, -INF, INF)) == SR and len(clips.crop(x, SR, INF, INF)) == 0
    assert np.array_equal(clips.fade(x, SR, in_ms=NAN, out_ms=NAN), x)  # pas de fondu
    ones = clips.fade(np.ones(SR, np.float32), SR, in_ms=INF, out_ms=INF)  # fondus sur tout le clip
    assert ones[0] == 0 and 0.4 < ones[SR // 4] < 0.6 and ones[SR // 2 - 1] > 0.99 and ones[-1] < 1e-3
    assert clips.auto_trim(x, SR, pad_ms=NAN) == clips.auto_trim(x, SR, pad_ms=0)
    assert clips.auto_trim(x, SR, threshold_db=NAN) == clips.auto_trim(x, SR)
    assert clips.waveform_peaks(x, NAN).shape == (0, 2) and clips.waveform_peaks(x, 7.9).shape == (7, 2)
    assert np.array_equal(clips.gain(x, NAN), x)
    assert np.max(np.abs(clips.gain(x, -INF))) < 1e-6 and np.isfinite(clips.gain(x, INF)).all()
    assert np.max(np.abs(clips.normalize(x, peak_db=12, target_rms_db=40))) <= 1.0 + 1e-6
    assert np.allclose(clips.normalize(x, peak_db=NAN, target_rms_db=NAN), clips.normalize(x))


# ------------------------------------------------------------------ niveau
def rms_db(x):
    return 20 * np.log10(np.sqrt(np.mean(np.asarray(x, dtype=np.float64) ** 2)))


def test_normalize_hits_target_rms():
    for amp in (0.02, 0.2, 0.9):
        y = clips.normalize(tone(1.0, amp=amp))
        assert abs(rms_db(y) - (-18.0)) < 0.2
        assert y.dtype == np.float32


def test_normalize_ignores_surrounding_silence():
    x = np.concatenate([silence(2.0), tone(0.5, amp=0.1), silence(2.0)])
    y = clips.normalize(x)
    assert abs(rms_db(y[2 * SR:int(2.5 * SR)]) - (-18.0)) < 0.5


def test_normalize_never_clips():
    x = silence(1.0)
    x[::2000] = 0.3  # des clics : très faible en moyenne, crête haute
    y = clips.normalize(x, peak_db=-1.5, target_rms_db=-6.0)
    assert abs(np.max(np.abs(y)) - 10 ** (-1.5 / 20)) < 1e-4
    y2 = clips.normalize(tone(0.5, amp=1.0), peak_db=-6, target_rms_db=0)
    assert np.max(np.abs(y2)) <= 10 ** (-6 / 20) + 1e-6


def test_normalize_silence_and_limits():
    assert np.array_equal(clips.normalize(silence(0.1)), silence(0.1))
    assert len(clips.normalize(np.zeros(0, np.float32))) == 0
    tiny = tone(0.5, amp=1e-5)
    assert np.max(np.abs(clips.normalize(tiny))) <= 1e-5 * 100 * 1.001  # gain plafonné à +40 dB
    x = tone(0.2)
    clips.normalize(x)
    assert abs(np.max(np.abs(x)) - 0.5) < 1e-3  # entrée intacte


def test_gain():
    x = tone(0.1, amp=0.25)
    assert np.allclose(clips.gain(x, 6.0206), x * 2, atol=1e-5)
    assert np.allclose(clips.gain(x, -20), x * 0.1, atol=1e-6)
    assert np.array_equal(clips.gain(x, 0), x) and clips.gain(x, 0) is not x
    assert clips.gain(x, 3).dtype == np.float32


def test_peak_db_and_duration():
    assert abs(clips.peak_level_db(tone(0.1, amp=0.5)) - (-6.02)) < 0.05
    assert clips.peak_level_db(silence(0.1)) == -120.0 and clips.peak_level_db(np.zeros(0)) == -120.0
    assert clips.duration(silence(1.5), SR) == pytest.approx(1.5, abs=1e-4)
    assert clips.duration(silence(1.5), 0) == 0.0


# ------------------------------------------------------------------ fréquence
@pytest.mark.parametrize("src,dst", [(48000, 44100), (44100, 48000), (96000, 44100), (8000, 44100)])
def test_resample_length_and_pitch(src, dst):
    x = tone(1.0, freq=300.0, sr=src)
    y = clips.resample(x, src, dst)
    assert y.dtype == np.float32 and abs(len(y) - dst) <= 1
    spec = np.abs(np.fft.rfft(y * np.hanning(len(y))))
    assert abs(np.argmax(spec) * dst / len(y) - 300.0) < 3.0  # même note
    assert abs(np.max(np.abs(y)) - 0.5) < 0.02


def test_resample_edge_cases():
    x = tone(0.1)
    same = clips.resample(x, SR, SR)
    assert np.array_equal(same, x) and same is not x
    assert len(clips.resample(np.zeros(0, np.float32), 48000, 44100)) == 0
    assert len(clips.resample(np.ones(1, np.float32), 48000, 8000)) == 1
    with pytest.raises(clips.ClipError):
        clips.resample(x, 0, 44100)


# ------------------------------------------------------------------ forme d'onde
def test_waveform_peaks_shape_and_values():
    x = np.concatenate([np.full(1000, 0.5), np.full(1000, -0.25), np.zeros(2000)]).astype(np.float32)
    x[3500] = 1.0
    x[3600] = -1.0
    pk = clips.waveform_peaks(x, 4)
    assert pk.shape == (4, 2) and pk.dtype == np.float32
    assert pk.tolist() == [[0.5, 0.5], [-0.25, -0.25], [0.0, 0.0], [-1.0, 1.0]]
    big = clips.waveform_peaks(tone(2.0), 800)
    assert big.shape == (800, 2) and np.all(big[:, 0] <= big[:, 1])
    assert big[:, 0].min() == pytest.approx(-0.5, abs=1e-3) and big[:, 1].max() == pytest.approx(0.5, abs=1e-3)


def test_waveform_peaks_covers_every_sample():
    rng = np.random.default_rng(0)
    x = rng.uniform(-1, 1, 10007).astype(np.float32)
    for bins in (1, 3, 64, 999, 10007):
        pk = clips.waveform_peaks(x, bins)
        assert pk[:, 0].min() == x.min() and pk[:, 1].max() == x.max()


def test_waveform_peaks_edge_cases():
    assert clips.waveform_peaks(np.zeros(0, np.float32), 10).tolist() == [[0, 0]] * 10
    assert clips.waveform_peaks(tone(0.1), 0).shape == (0, 2)
    assert clips.waveform_peaks(tone(0.1), -5).shape == (0, 2)
    few = clips.waveform_peaks(np.array([0.1, -0.2, 0.3], dtype=np.float32), 6)
    assert few.shape == (6, 2)
    assert few[:, 0].tolist() == pytest.approx([0.1, 0.1, -0.2, -0.2, 0.3, 0.3])
    assert np.array_equal(few[:, 0], few[:, 1])
    st = clips.waveform_peaks(np.stack([tone(0.1), tone(0.1)], axis=1), 20)
    assert st.shape == (20, 2)


# ------------------------------------------------------------------ noms de fichiers
@pytest.mark.parametrize("text,expected", [
    ("Rechargé !", "Rechargé !"),
    ("  canon   prêt  ", "canon prêt"),
    ("a/b\\c:d*e?f\"g<h>i|j", "a b c d e f g h i j"),
    ("fin.", "fin"), ("fin. . ", "fin"), (".caché", "caché"), ("...", "son"),
    ("", "son"), ("   ", "son"), ("\t\n\x00", "son"),
    ("CON", "_CON"), ("con", "_con"), ("nul.tir", "_nul.tir"), ("COM1", "_COM1"),
    ("lpt9", "_lpt9"), ("AUX ", "_AUX"), ("CONSOLE", "CONSOLE"), ("COM10", "COM10"),
    ("Обстрел 砲撃", "Обстрел 砲撃"),
    ("ligne1\nligne2", "ligne1 ligne2"),
    ("e\u0301te\u0301", "été"),
])
def test_safe_stem(text, expected):
    assert clips.safe_stem(text) == expected


def test_safe_stem_is_always_usable_on_disk(tmp_path):
    weird = ["a" * 500, "x" * 79 + ". suite", "🔥 feu", "\ud800 seul", "nom\u200bcollé", 42]
    for text in weird:
        stem = clips.safe_stem(text)
        assert 0 < len(stem) <= 80 and stem == stem.strip(" .")
        assert not set(stem) & set('<>:"/\\|?*')
        (tmp_path / (stem + ".wav")).write_bytes(b"")  # le nom est accepté par le disque
    assert clips.safe_stem(clips.safe_stem("CON")) == "_CON"  # stable


def test_unique_path_never_overwrites(tmp_path):
    p1 = clips.unique_path(tmp_path, "tir")
    assert p1 == tmp_path / "tir.wav" and not p1.exists()
    p1.write_bytes(b"")
    p2 = clips.unique_path(tmp_path, "tir")
    assert p2.name == "tir_2.wav"
    p2.write_bytes(b"")
    (tmp_path / "TIR_3.OGG").write_bytes(b"")  # autre casse, autre extension : pris quand même
    assert clips.unique_path(tmp_path, "Tir").name == "Tir_4.wav"
    assert clips.unique_path(tmp_path, "tir", "ogg").name == "tir_4.ogg"
    assert clips.unique_path(tmp_path, "a/b:c").name == "a b c.wav"
    assert clips.unique_path(tmp_path, "").name == "son.wav"
    assert clips.unique_path(tmp_path / "pas_encore", "tir").name == "tir.wav"
    assert not (tmp_path / "pas_encore").exists()
    assert clips.unique_path(str(tmp_path), "nul").name == "_nul.wav"
    assert clips.unique_path(tmp_path, "neuf", "").name == "neuf.wav"
    assert clips.unique_path(tmp_path, "Tir v1.2 final").name == "Tir v1.2 final.wav"


def test_unique_path_many(tmp_path):
    for i in range(12):
        clips.unique_path(tmp_path, "voix").write_bytes(b"")
    names = sorted(p.name for p in tmp_path.iterdir())
    assert len(names) == 12 and "voix.wav" in names and "voix_12.wav" in names


# ------------------------------------------------------------------ tout ensemble
def test_clean_pipeline(tmp_path):
    x = np.concatenate([silence(1.0), tone(0.6, amp=0.05), silence(1.0)])
    y = clips.clean(x, SR)
    assert abs(len(y) / SR - 0.66) < 0.02
    assert y[0] == 0 and abs(y[-1]) < 1e-3 and np.max(np.abs(y)) <= 10 ** (-1.5 / 20) + 1e-6
    assert abs(rms_db(y[2000:-2000]) - (-18.0)) < 0.5
    out = clips.save_clip(clips.unique_path(tmp_path, "Ma voix : rechargé"), y, SR)
    assert out.name == "Ma voix rechargé.wav"
    z, _ = clips.load_clip(out)
    assert len(z) == len(y)
    assert len(clips.clean(np.zeros(0, np.float32), SR)) == 0


# ------------------------------------------------------------------ audit 2 : niveau de secours, sons trop longs
def test_even_level_gives_the_same_strength_to_quiet_and_loud_sounds():
    """Règle de secours de l'éditeur (sans scipy) : un son faible monte, un son fort baisse, au même
    niveau ; la crête ne dépasse jamais le plafond. ``normalize`` laissait les sons pointus 3 à 11 dB
    trop bas (bloquée par la crête)."""
    rng = np.random.default_rng(3)
    t = np.arange(SR) / SR
    speech = (np.sin(2 * np.pi * 180 * t) * (0.3 + 0.7 * np.abs(np.sin(2 * np.pi * 3 * t)))).astype(np.float32)
    clicky = speech * 0.2
    clicky[::4410] = 1.0  # des crêtes très pointues : normalize ne pouvait presque pas monter
    ceil = 10 ** (-1.5 / 20)
    levels = []
    for x in (speech * 0.01, speech * 0.9, clicky, clicky * 0.05):
        y = clips.even_level(x)
        assert y.dtype == np.float32 and y.shape == x.shape
        assert float(np.max(np.abs(y))) <= ceil + 1e-6
        levels.append(20 * np.log10(clips._active_rms(y)))
    assert max(levels) - min(levels) <= 3.0, levels
    assert abs(levels[0] - clips.EVEN_RMS_DB) <= 0.2  # son ordinaire : pile au niveau visé
    old = 20 * np.log10(clips._active_rms(clips.normalize(clicky)))
    assert levels[2] - old >= 3.0  # (là où l'ancienne règle restait bien trop bas)
    # silence et vide : tels quels ; bruit très faible : +40 dB au plus
    assert np.array_equal(clips.even_level(silence(0.1)), silence(0.1))
    assert len(clips.even_level(np.zeros(0, np.float32))) == 0
    tiny = (1e-5 * rng.standard_normal(SR)).astype(np.float32)
    assert float(np.max(np.abs(clips.even_level(tiny)))) <= float(np.max(np.abs(tiny))) * 100 * 1.001


def test_load_clip_refuses_a_file_that_is_far_too_long(tmp_path, monkeypatch):
    """EDITEUR-1 : un fichier de 17 min faisait monter l'appli à 3 Go. Au-delà de 20 minutes, il
    n'est même pas lu : une phrase simple le dit."""
    p = tmp_path / "partie.wav"
    sf.write(p, tone(3.0, amp=0.3), SR)
    monkeypatch.setattr(clips, "MAX_OPEN_SECONDS", 2.0)
    with pytest.raises(clips.ClipError) as e:
        clips.load_clip(p)
    assert "partie.wav" in str(e.value) and "trop long" in str(e.value)
    monkeypatch.setattr(clips, "MAX_OPEN_SECONDS", 20 * 60.0)
    x, sr = clips.load_clip(p)
    assert sr == SR and len(x) == 3 * SR


def test_load_clip_long_stereo_is_read_piece_by_piece(tmp_path):
    """Un long son stéréo est lu par morceaux, directement en mono : même résultat que d'un coup."""
    rate = 8000
    n = 61 * rate
    left = (0.5 * np.sin(np.arange(n) * 0.01)).astype(np.float32)
    right = (0.25 * np.sin(np.arange(n) * 0.03)).astype(np.float32)
    p = tmp_path / "long.flac"
    sf.write(p, np.stack([left, right], axis=1), rate)
    x, sr = clips.load_clip(p)
    ref, _ = sf.read(str(p), dtype="float32", always_2d=True)
    assert sr == rate and x.dtype == np.float32 and len(x) == n
    assert np.allclose(x, ref.mean(axis=1), atol=1e-6)
