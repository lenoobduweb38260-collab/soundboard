"""Essai audio de bout en bout sur une vraie machine Windows (lancé par la CI).

La CI installe le faux micro VB-Cable, puis ce script vérifie avec de vrais appareils :
  1. que l'appli trouve le faux micro tout seul ;
  2. qu'un son joué par l'appli arrive bien dans le faux micro (on l'enregistre sur « CABLE Output ») ;
  3. que la capture du « son du PC » entend ce que joue une sortie ;
  4. que le son d'UNE application peut être repris (musique de fond) ;
  5. que l'effet radio tient le rythme du temps réel sur cette machine.

Usage : python tools/ci_audio_check.py <dossier_de_sortie>
Écrit <dossier>/audio_check.json. Code de sortie 1 si une étape obligatoire échoue.
"""

from __future__ import annotations

import json
import platform
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

TONE_HZ = 1000.0
REPORT: dict = {"platform": platform.platform(), "python": sys.version.split()[0], "steps": []}


def tone(rate: int, seconds: float, freq: float = TONE_HZ, level: float = 0.4) -> np.ndarray:
    t = np.arange(int(rate * seconds), dtype=np.float32) / rate
    return (level * np.sin(2 * np.pi * freq * t)).astype(np.float32)


def tone_ratio(x: np.ndarray, rate: int, freq: float = TONE_HZ) -> tuple[float, float]:
    """(part de l'énergie à ±40 Hz de ``freq``, niveau efficace) d'un signal mono."""
    x = np.asarray(x, dtype=np.float64).reshape(-1)
    if x.size < rate // 4:
        return 0.0, 0.0
    rms = float(np.sqrt(np.mean(x * x)))
    spec = np.abs(np.fft.rfft(x * np.hanning(x.size))) ** 2
    freqs = np.fft.rfftfreq(x.size, 1.0 / rate)
    band = (freqs > freq - 40) & (freqs < freq + 40)
    total = float(spec[freqs > 60].sum()) or 1e-30
    return float(spec[band].sum() / total), rms


def step(name: str, required: bool = False):
    def deco(fn):
        entry = {"name": name, "required": required, "ok": False, "detail": ""}
        started = time.time()
        try:
            detail = fn()
            entry["ok"] = True
            entry["detail"] = detail if isinstance(detail, (str, dict, list)) else repr(detail)
        except Exception as exc:  # chaque étape est isolée : on veut le rapport complet
            entry["detail"] = f"{type(exc).__name__}: {exc}"
            entry["trace"] = traceback.format_exc()[-1500:]
        entry["seconds"] = round(time.time() - started, 2)
        REPORT["steps"].append(entry)
        print(("OK   " if entry["ok"] else "FAIL ") + name + " -> " + str(entry["detail"])[:400], flush=True)
        return fn
    return deco


def find_input(part: str) -> int:
    import sounddevice as sd
    for i, d in enumerate(sd.query_devices()):
        if d["max_input_channels"] > 0 and part.lower() in d["name"].lower():
            return i
    raise RuntimeError(f"aucune entrée contenant « {part} »")


def record_while(action, device: int, seconds: float) -> tuple[np.ndarray, int]:
    """Enregistre ``device`` pendant ``seconds`` et lance ``action()`` au bout de 0,5 s."""
    import sounddevice as sd
    rate = int(sd.query_devices(device)["default_samplerate"])
    chunks: list[np.ndarray] = []
    with sd.InputStream(device=device, channels=1, samplerate=rate, dtype="float32",
                        callback=lambda indata, *_: chunks.append(indata[:, 0].copy())):
        time.sleep(0.5)
        action()
        time.sleep(seconds)
    return (np.concatenate(chunks) if chunks else np.zeros(0, np.float32)), rate


def main(out_dir: Path) -> int:
    out_dir.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="wt_audio_"))

    @step("appareils audio visibles", required=True)
    def _devices():
        import sounddevice as sd
        devs = sd.query_devices()
        apis = sd.query_hostapis()
        listing = [f"{i}: {d['name']} [{apis[d['hostapi']]['name']}] in={d['max_input_channels']} "
                   f"out={d['max_output_channels']} {int(d['default_samplerate'])}Hz"
                   for i, d in enumerate(devs)]
        REPORT["devices"] = listing
        if not listing:
            raise RuntimeError("aucun appareil audio")
        return f"{len(listing)} appareils"

    @step("le faux micro est trouvé tout seul", required=True)
    def _auto():
        from wt_soundboard import audio
        devs = audio.describe_devices()
        idx = audio.auto_cable(devs)
        if idx is None:
            raise RuntimeError("auto_cable ne trouve pas CABLE Input")
        return devs[idx]["name"]

    engine_box: dict = {}

    @step("le moteur audio démarre sur le faux micro", required=True)
    def _start():
        from wt_soundboard.config import Config
        from wt_soundboard.library import SoundLibrary
        from wt_soundboard import audio
        cfg = Config(work / "config.json")
        cfg["mic_passthrough"] = False      # la machine n'a pas de vrai micro
        cfg["monitor_enabled"] = False
        lib = SoundLibrary(work / "sounds")
        eng = audio.AudioEngine(cfg, lib)
        eng.start()
        engine_box["eng"] = eng
        if eng.error:
            raise RuntimeError(eng.error)
        if not eng.cable_name:
            raise RuntimeError("le moteur n'a pas pris le faux micro")
        return {"cable": eng.cable_name, "rate": getattr(eng, "rate", None)}

    @step("un son joué par l'appli arrive dans le faux micro", required=True)
    def _roundtrip():
        eng = engine_box["eng"]
        dev = find_input("CABLE Output")
        x, rate = record_while(lambda: eng.play_array(tone(44100, 1.5), 44100, to_mic=True, to_monitor=False),
                               dev, 2.2)
        ratio, rms = tone_ratio(x, rate)
        if ratio < 0.5 or rms < 0.01:
            raise RuntimeError(f"son absent du faux micro (part à 1 kHz {ratio:.2f}, niveau {rms:.4f})")
        return f"part à 1 kHz {ratio:.2f}, niveau {rms:.3f}"

    @step("écrêtage : un son très fort ne dépasse pas 1,0")
    def _loud():
        eng = engine_box["eng"]
        dev = find_input("CABLE Output")
        x, rate = record_while(lambda: eng.play_array(tone(44100, 1.0, level=1.0), 44100, to_mic=True,
                                                     to_monitor=False, volume=2.0), dev, 1.6)
        peak = float(np.max(np.abs(x))) if x.size else 0.0
        if peak > 1.0001:
            raise RuntimeError(f"crête {peak:.4f}")
        return f"crête {peak:.3f}"

    @step("l'enregistreur de micro enregistre (sur CABLE Output)")
    def _mic_recorder():
        from wt_soundboard.recorder import MicRecorder
        eng = engine_box["eng"]
        rec = MicRecorder(device=find_input("CABLE Output"), max_seconds=5.0)
        rec.start()
        time.sleep(0.4)
        eng.play_array(tone(44100, 1.2), 44100, to_mic=True, to_monitor=False)
        time.sleep(1.8)
        x, rate = rec.stop()
        if rec.error:
            raise RuntimeError(rec.error)
        ratio, rms = tone_ratio(x, rate)
        if ratio < 0.5:
            raise RuntimeError(f"part à 1 kHz {ratio:.2f}, niveau {rms:.4f}, {x.size} échantillons")
        return f"{x.size / rate:.1f} s, part à 1 kHz {ratio:.2f}"

    @step("capture du « son du PC » (boucle)")
    def _loopback():
        from wt_soundboard.recorder import LoopbackCapture
        ok, reason = LoopbackCapture.available()
        if not ok:
            raise RuntimeError(reason)
        names = LoopbackCapture.devices()
        cap = LoopbackCapture(seconds=6.0)
        cap.start()
        try:
            time.sleep(0.8)
            import sounddevice as sd
            sd.play(tone(48000, 1.5), 48000)   # sortie par défaut de Windows
            sd.wait()
            time.sleep(0.6)
            x, rate = cap.snapshot(3.0)
        finally:
            cap.stop()
        if cap.error:
            raise RuntimeError(cap.error)
        ratio, rms = tone_ratio(x, rate)
        if ratio < 0.5 or rms < 0.005:
            raise RuntimeError(f"rien entendu (part {ratio:.2f}, niveau {rms:.4f}) ; sorties : {names}")
        return f"part à 1 kHz {ratio:.2f}, niveau {rms:.3f}, {rate} Hz ; sorties : {names}"

    @step("reprise du son d'UNE application (musique de fond)")
    def _appaudio():
        from wt_soundboard import appaudio
        ok, reason = appaudio.available()
        if not ok:
            raise RuntimeError(reason)
        code = ("import numpy as np, sounddevice as sd, time\n"
                "t=np.arange(48000*12,dtype=np.float32)/48000\n"
                "sd.play((0.4*np.sin(2*np.pi*1000*t)).astype(np.float32),48000)\n"
                "time.sleep(12)\n")
        child = subprocess.Popen([sys.executable, "-c", code])
        try:
            time.sleep(2.5)
            apps = appaudio.list_audio_apps()
            names = [a.exe for a in apps]
            exe = Path(sys.executable).name
            src = appaudio.AppAudioSource(exe, 48000)
            src.start()
            try:
                got: list[np.ndarray] = []
                end = time.time() + 5.0
                while time.time() < end:
                    got.append(src.read(480))
                    time.sleep(0.01)
                x = np.concatenate(got)
                status, err = src.status, src.error
            finally:
                src.close()
        finally:
            child.kill()
        ratio, rms = tone_ratio(x[len(x) // 3:], 48000)
        if ratio < 0.5 or rms < 0.005:
            raise RuntimeError(f"rien repris (part {ratio:.2f}, niveau {rms:.4f}) ; état : {status} ; "
                               f"erreur : {err} ; applis vues : {names}")
        return f"part à 1 kHz {ratio:.2f}, niveau {rms:.3f} ; applis vues : {names}"

    @step("effet radio : coût en temps réel")
    def _radio():
        from wt_soundboard import livefx
        fx = livefx.RadioVoice(48000, amount=0.6, crackle=0.5, squelch=True, seed=1)
        rng = np.random.default_rng(0)
        t = np.arange(480 * 2000) / 48000.0
        voice = (0.2 * np.sin(2 * np.pi * 180 * t) * (np.sin(2 * np.pi * 2.5 * t) > 0)
                 + 0.01 * rng.standard_normal(t.size)).astype(np.float32)
        costs = []
        for i in range(2000):
            block = voice[i * 480:(i + 1) * 480]
            t0 = time.perf_counter()
            y = fx.process(block)
            costs.append(time.perf_counter() - t0)
            if not np.all(np.isfinite(y)):
                raise RuntimeError("NaN en sortie")
        c = np.array(costs[50:]) * 1e6
        detail = f"moyenne {c.mean():.0f} µs, p99 {np.percentile(c, 99):.0f} µs, pire {c.max():.0f} µs (bloc de 10 ms)"
        if c.mean() > 2000:
            raise RuntimeError("trop lent : " + detail)
        return detail

    @step("effets dramatiques (scipy) dans cet environnement")
    def _fx():
        from wt_soundboard import fx
        if not fx.available(load=True):
            raise RuntimeError("scipy ne se charge pas")
        y, sr = fx.apply_scene(tone(44100, 1.0, freq=220.0), 44100, "tir", seed=1)
        return f"{len(y) / sr:.2f} s, crête {float(np.max(np.abs(y))):.2f}"

    eng = engine_box.get("eng")
    if eng is not None:
        try:
            eng.stop()
        except Exception:
            pass

    failed = [s["name"] for s in REPORT["steps"] if s["required"] and not s["ok"]]
    REPORT["required_failed"] = failed
    REPORT["optional_failed"] = [s["name"] for s in REPORT["steps"] if not s["required"] and not s["ok"]]
    (out_dir / "audio_check.json").write_text(json.dumps(REPORT, indent=2, ensure_ascii=False), encoding="utf-8")
    print("\nObligatoires en échec :", failed or "aucune")
    print("Facultatives en échec :", REPORT["optional_failed"] or "aucune")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1] if len(sys.argv) > 1 else "audio_check")))
