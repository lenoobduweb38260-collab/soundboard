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


def find_inputs(part: str) -> list[int]:
    import sounddevice as sd
    found = [i for i, d in enumerate(sd.query_devices())
             if d["max_input_channels"] > 0 and part.lower() in d["name"].lower()]
    if not found:
        raise RuntimeError(f"aucune entrée contenant « {part} »")
    return found


def open_input(part: str, callback):
    """Ouvre la première entrée « part » qui accepte de s'ouvrir (essaie chaque API de Windows)."""
    import sounddevice as sd
    errors = []
    for idx in find_inputs(part):
        info = sd.query_devices(idx)
        api = sd.query_hostapis(info["hostapi"])["name"]
        rate = int(info["default_samplerate"])
        for ch in (1, min(2, info["max_input_channels"])):
            try:
                stream = sd.InputStream(device=idx, channels=ch, samplerate=rate, dtype="float32",
                                        callback=callback)
                stream.start()
                return stream, rate, f"{idx}: {info['name']} [{api}] {ch} canal(aux)", errors
            except Exception as exc:
                errors.append(f"{idx} [{api}] {ch}ch: {exc}")
    raise RuntimeError("aucune entrée ne s'ouvre : " + " | ".join(errors))


def record_while(action, part: str, seconds: float) -> tuple[np.ndarray, int, str]:
    """Enregistre l'entrée « part » pendant ``seconds`` et lance ``action()`` au bout de 0,5 s."""
    chunks: list[np.ndarray] = []
    stream, rate, which, errors = open_input(part, lambda indata, *_: chunks.append(indata[:, 0].copy()))
    try:
        time.sleep(0.5)
        action()
        time.sleep(seconds)
    finally:
        stream.stop()
        stream.close()
    note = which + (" ; refus : " + " | ".join(errors) if errors else "")
    return (np.concatenate(chunks) if chunks else np.zeros(0, np.float32)), rate, note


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
        print("\n".join(listing), flush=True)
        try:
            print("défauts (entrée, sortie) :", sd.default.device, flush=True)
            for a in apis:
                print("API", a["name"], "entrée", a.get("default_input_device"), "sortie",
                      a.get("default_output_device"), flush=True)
        except Exception as exc:
            print("défauts illisibles :", exc, flush=True)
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
        x, rate, note = record_while(
            lambda: eng.play_array(tone(44100, 1.5), 44100, to_mic=True, to_monitor=False),
            "CABLE Output", 2.2)
        ratio, rms = tone_ratio(x, rate)
        if ratio < 0.5 or rms < 0.01:
            raise RuntimeError(f"son absent du faux micro (part à 1 kHz {ratio:.2f}, niveau {rms:.4f}) ; {note}")
        return f"part à 1 kHz {ratio:.2f}, niveau {rms:.3f} ; {note}"

    @step("écrêtage : un son très fort ne dépasse pas 1,0")
    def _loud():
        eng = engine_box["eng"]
        x, rate, _note = record_while(
            lambda: eng.play_array(tone(44100, 1.0, level=1.0), 44100, to_mic=True,
                                   to_monitor=False, volume=2.0), "CABLE Output", 1.6)
        peak = float(np.max(np.abs(x))) if x.size else 0.0
        if peak > 1.0001:
            raise RuntimeError(f"crête {peak:.4f}")
        return f"crête {peak:.3f}"

    @step("l'enregistreur de micro enregistre (sur CABLE Output)")
    def _mic_recorder():
        from wt_soundboard.recorder import MicRecorder
        eng = engine_box["eng"]
        errors = []
        for idx in find_inputs("CABLE Output"):
            rec = MicRecorder(device=idx, max_seconds=5.0)
            try:
                rec.start()
            except Exception as exc:
                errors.append(f"{idx}: {exc}")
                continue
            if rec.error:
                errors.append(f"{idx}: {rec.error}")
                rec.cancel()
                continue
            time.sleep(0.4)
            eng.play_array(tone(44100, 1.2), 44100, to_mic=True, to_monitor=False)
            time.sleep(1.8)
            x, rate = rec.stop()
            ratio, rms = tone_ratio(x, rate)
            if ratio < 0.5:
                errors.append(f"{idx}: part à 1 kHz {ratio:.2f}, niveau {rms:.4f}")
                continue
            return f"entrée {idx} : {x.size / rate:.1f} s, part à 1 kHz {ratio:.2f} ; refus : {errors}"
        raise RuntimeError(" | ".join(errors))

    @step("capture du « son du PC » (boucle)")
    def _loopback():
        from wt_soundboard.recorder import LoopbackCapture
        import sounddevice as sd
        ok, reason = LoopbackCapture.available()
        if not ok:
            raise RuntimeError(reason)
        names = LoopbackCapture.devices()
        results = []
        for name in [None] + names:
            cap = LoopbackCapture(seconds=6.0, device_name=name)
            try:
                cap.start()
                time.sleep(0.8)
                eng = engine_box.get("eng")
                if eng is not None:                 # joue dans le faux micro (sa sortie « haut-parleur »)
                    eng.play_array(tone(44100, 1.5), 44100, to_mic=True, to_monitor=False)
                try:
                    sd.play(tone(48000, 1.5), 48000)    # et sur la sortie par défaut de Windows
                    sd.wait()
                except Exception as exc:
                    results.append(f"sd.play: {exc}")
                time.sleep(0.6)
                x, rate = cap.snapshot(3.0)
                err = cap.error
            finally:
                cap.stop()
            ratio, rms = tone_ratio(x, rate) if len(x) else (0.0, 0.0)
            results.append(f"{name or 'défaut'}: part {ratio:.2f}, niveau {rms:.4f}, {rate} Hz, erreur {err}")
            if ratio >= 0.5 and rms >= 0.005:
                return " | ".join(results)
        raise RuntimeError("rien entendu : " + " | ".join(results))

    @step("diagnostic brut de la capture en boucle (PyAudioWPatch seul)")
    def _loopback_raw():
        import pyaudiowpatch as pyaudio
        import sounddevice as sd
        p = pyaudio.PyAudio()
        out = []
        try:
            loops = list(p.get_loopback_device_info_generator())
            try:
                default = p.get_default_wasapi_loopback()
            except Exception as exc:
                default = None
                out.append(f"pas de boucle par défaut : {exc}")
            for info in ([default] if default else []) + loops:
                stat = {"cb": 0, "frames": 0, "peak": 0.0}

                def cb(in_data, frame_count, time_info, status, stat=stat, ch=int(info["maxInputChannels"])):
                    a = np.frombuffer(in_data, dtype=np.float32)
                    stat["cb"] += 1
                    stat["frames"] += frame_count
                    if a.size:
                        stat["peak"] = max(stat["peak"], float(np.max(np.abs(a))))
                    return (None, pyaudio.paContinue)

                try:
                    stream = p.open(format=pyaudio.paFloat32, channels=int(info["maxInputChannels"]),
                                    rate=int(info["defaultSampleRate"]), input=True,
                                    input_device_index=int(info["index"]), frames_per_buffer=1024,
                                    stream_callback=cb)
                except Exception as exc:
                    out.append(f"{info['name']}: ouverture refusée ({exc})")
                    continue
                try:
                    time.sleep(0.3)
                    eng = engine_box.get("eng")
                    if eng is not None:
                        eng.play_array(tone(44100, 1.2), 44100, to_mic=True, to_monitor=False)
                    try:
                        sd.play(tone(48000, 1.2), 48000)
                        sd.wait()
                    except Exception as exc:
                        out.append(f"sd.play: {exc}")
                    time.sleep(0.5)
                finally:
                    stream.stop_stream()
                    stream.close()
                out.append(f"{info['name']} ({info['maxInputChannels']} ch, {int(info['defaultSampleRate'])} Hz) : "
                           f"{stat['cb']} rappels, {stat['frames']} trames, crête {stat['peak']:.4f}")
        finally:
            p.terminate()
        return " | ".join(out)

    @step("reprise du son d'UNE application (musique de fond)")
    def _appaudio():
        from wt_soundboard import appaudio
        ok, reason = appaudio.available()
        if not ok:
            raise RuntimeError(reason)
        import soundfile as sf
        wav = work / "ton.wav"
        sf.write(str(wav), tone(48000, 14.0), 48000, subtype="PCM_16")
        # un AUTRE programme que nous joue le son : PowerShell (l'appli refuse de se reprendre elle-même)
        child = subprocess.Popen(["powershell", "-NoProfile", "-Command",
                                  f"(New-Object Media.SoundPlayer '{wav}').PlaySync()"])
        status = err = None
        names: list[str] = []
        x = np.zeros(0, np.float32)
        try:
            time.sleep(4.0)
            apps = appaudio.list_audio_apps()
            names = [f"{a.exe}{'*' if a.playing else ''}" for a in apps]
            src = appaudio.AppAudioSource("powershell.exe", 48000)
            src.start()
            try:
                got: list[np.ndarray] = []
                end = time.time() + 6.0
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
