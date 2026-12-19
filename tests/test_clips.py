import subprocess
import sys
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


@pytest.mark.parametrize("name,expected", [("voix", "voix.wav"), ("voix.mp3", "voix.wav"),
                                           ("voix.txt", "voix.wav"), ("v1.2", "v1.wav")])
def test_save_unknown_extension_becomes_wav(tmp_path, name, expected):
    out = clips.save_clip(tmp_path / name, tone(0.1), SR)
    assert out.name == expected and sf.info(str(out)).format == "WAV"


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
