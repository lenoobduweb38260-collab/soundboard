"""Auto-test de l'appli entière : ``python run.py --selftest DOSSIER`` (ou ``WTSoundboard.exe
--selftest DOSSIER``).

Démarre l'appli dans un dossier temporaire (sans écoute du clavier), visite chaque
page, ouvre et ferme chaque fenêtre, applique un effet à un son de synthèse, écrit et relit un son,
calcule un tir d'artillerie, interroge les états audio (sans exiger de carte son), essaie
d'importer chaque bibliothèque optionnelle et prend une capture d'écran de chaque page.
Avant l'appli, chaque fonction est essayée avec ses vraies pièces : lecture d'un mp3, effet radio
en direct, écoute du clavier et de la souris (quelques instants, rien n'est gardé), connexion
sûre (https, toujours obligatoire : sans elle, ni voix ni mise à jour), puis Internet pour de vrai :
liste des voix de GitHub, une voix téléchargée et relue, recherche de mise à jour. L'étape Internet
est obligatoire avec ``WT_SELFTEST_RESEAU=1`` (la CI), facultative sinon ; la limite de GitHub ou
une coupure du réseau n'y sont qu'un avertissement (pas une panne de l'exe). Avec un faux micro
(VB-Cable), un son est joué dedans et le son du PC est écouté un instant (facultatif).

Le vrai démarrage de l'exe (double-clic : dossier du profil, une seule appli à la fois, fenêtre
« Bienvenue », fermeture par la croix) est vérifié à part : ``tools/check_start.py``.

Tout est écrit dans ``DOSSIER`` : ``selftest.json`` (réécrit après chaque étape : un arrêt brutal
laisse quand même ce qui a été fait), ``wt_soundboard.log`` et les images ``page_<clé>.png``.
Code de sortie : 0 si toutes les étapes obligatoires ont marché, 1 sinon.

Fait pour tourner sans console (exe fenêtré) et sans personne devant : toute fenêtre de question
est fermée toute seule, chaque attente a une limite, et un garde-fou arrête tout au bout de
``--timeout`` secondes (300 par défaut) en écrivant le rapport.
"""

from __future__ import annotations

import importlib
import json
import logging
import os
import platform
import shutil
import sys
import tempfile
import threading
import time
import traceback
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator

log = logging.getLogger("wt_soundboard.selftest")

REPORT_NAME = "selftest.json"
DEFAULT_TIMEOUT = 300.0
SR = 44100
LISTEN_READY_TIMEOUT = 5.0  # secondes pour que l'écoute du clavier ou de la souris démarre
NETWORK_ENV = "WT_SELFTEST_RESEAU"  # "1" : l'étape Internet est obligatoire (build.yml)
OFFLINE_ENV = "WT_SOUNDBOARD_OFFLINE"  # "1" : pas d'Internet (essais), sauf si obligatoire
NETWORK_TIMEOUT = 20.0  # secondes par demande à GitHub
CABLE_PLAY_TIMEOUT = 3.0  # secondes pour qu'un son joué dans le faux micro en ressorte
CABLE_QUIET_SECONDS = 0.8  # vrai micro coupé : le niveau du faux micro retombe avant l'essai
LOOPBACK_SECONDS = 1.5  # écoute du son du PC (faux micro présent)

# Bibliothèques : (nom à importer, obligatoire ?). Les obligatoires sont dans requirements.txt
# pour cette plateforme : leur absence dans l'exe est un défaut de fabrication. Pour pynput, ses
# parties clavier et souris sont nommées une à une (et, sous Windows, les pièces propres à Windows
# qu'il charge à la demande) : le rapport dit alors laquelle manque à la touche de tir.
COMMON_LIBS: list[tuple[str, bool]] = [
    ("numpy", True), ("soundfile", True), ("sounddevice", True), ("mss", True),
    ("PIL.Image", True), ("pynput.keyboard", True), ("pynput.mouse", True), ("sv_ttk", True),
    ("scipy.signal", True),
]
WINDOWS_LIBS: list[str] = ["pynput.keyboard._win32", "pynput.mouse._win32", "pyaudiowpatch",
                           "proctap", "proctap._native", "pycaw.utils", "comtypes", "psutil"]


def _ready_in_time(listener: Any, timeout: float) -> bool:
    """``listener.wait()`` de pynput, mais borné : si l'écoute meurt avant d'être prête (crochet
    refusé), ``wait()`` attendrait pour toujours et bloquerait tout l'auto-test."""
    waiter = threading.Thread(target=listener.wait, name="selftest-attente-ecoute", daemon=True)
    waiter.start()
    waiter.join(timeout)
    return not waiter.is_alive()


def _is_windows() -> bool:
    return sys.platform.startswith("win")


def network_required() -> bool:
    """L'étape Internet compte-t-elle pour le résultat ? (oui dans la CI, qui a Internet)"""
    return os.environ.get(NETWORK_ENV, "").strip() == "1"


class NetworkWarning(Exception):
    """Demande à GitHub sans réponse utile, mais pas à cause de l'exe (limite, coupure…)."""


def network_verdict(exc: BaseException) -> str:
    """« avertissement » : GitHub a répondu (la connexion sûre marche donc) ou le réseau est
    coupé ; « panne » : c'est l'exe (https absent, certificats illisibles, réponse mal lue…)."""
    import http.client
    import urllib.error

    try:
        import ssl

        ssl_errors: tuple[type[BaseException], ...] = (ssl.SSLError, ssl.CertificateError)
        # connexion coupée en plein échange (réseau, pare-feu) : pas l'exe
        cut: tuple[type[BaseException], ...] = (ssl.SSLEOFError, ssl.SSLZeroReturnError)
    except ImportError:  # (l'exe sans ssl : l'étape « connexion sûre » le dit déjà)
        ssl_errors = cut = ()
    if isinstance(exc, urllib.error.HTTPError):
        return "avertissement"  # limite de 60 demandes par heure, GitHub en panne, page absente
    if isinstance(exc, urllib.error.URLError):
        reason = exc.reason
        if cut and isinstance(reason, cut):
            return "avertissement"
        if isinstance(reason, ssl_errors) or not isinstance(reason, OSError):
            return "panne"  # « unknown url type: https », certificat refusé…
        return "avertissement"  # nom introuvable, délai dépassé, connexion refusée
    if cut and isinstance(exc, cut):
        return "avertissement"
    if ssl_errors and isinstance(exc, ssl_errors):
        return "panne"
    if isinstance(exc, (TimeoutError, ConnectionError, http.client.HTTPException)):
        return "avertissement"  # (HTTPException : réponse coupée en route, IncompleteRead…)
    return "panne"  # réponse mal lue (json, décodage du son…)


def https_ready() -> dict[str, Any]:
    """La connexion sûre est-elle dans l'exe ? Sans réseau : ssl, le https de urllib et, sous
    Windows, les certificats du système. Lève RuntimeError sinon."""
    try:
        import ssl
    except ImportError as exc:
        raise RuntimeError(f"ssl manque dans l'exe ({exc})") from exc
    import urllib.request

    if not hasattr(urllib.request, "HTTPSHandler"):
        raise RuntimeError("urllib ne sait pas ouvrir les adresses https")
    if "https" not in urllib.request.build_opener().handle_open:
        raise RuntimeError("urllib ne sait pas ouvrir les adresses https")
    context = ssl.create_default_context()
    stats = context.cert_store_stats()
    if _is_windows() and int(stats.get("x509_ca", 0)) <= 0:
        raise RuntimeError("aucun certificat de Windows n'est lu : https refusé partout")
    return {"openssl": ssl.OPENSSL_VERSION, "certificates": int(stats.get("x509_ca", 0))}


def library_plan() -> list[tuple[str, bool]]:
    """Bibliothèques à essayer, avec « obligatoire » selon la plateforme."""
    return COMMON_LIBS + [(name, _is_windows()) for name in WINDOWS_LIBS]


def synth_voice(seconds: float = 1.2, seed: int = 0) -> Any:
    """Un faux « mot » : trois bouffées de son, entourées de silence (mono float32, 44 100 Hz)."""
    import numpy as np

    rng = np.random.default_rng(seed)
    n = int(SR * seconds)
    t = np.arange(n) / SR
    x = np.zeros(n, np.float32)
    for start, length, freq in ((0.15, 0.25, 180.0), (0.5, 0.3, 240.0), (0.9, 0.2, 150.0)):
        env = np.clip((t - start) / 0.03, 0, 1) * np.clip((start + length - t) / 0.06, 0, 1)
        x += (env * (0.5 * np.sin(2 * np.pi * freq * t) + 0.2 * np.sin(2 * np.pi * 2.1 * freq * t)
                     + 0.1 * rng.standard_normal(n))).astype(np.float32)
    return np.clip(x, -1.0, 1.0).astype(np.float32)


def synth_screen(width: int = 960, height: int = 540) -> Any:
    """Une fausse photo d'écran (BGR) : un fond de carte quadrillé et un petit carré clair."""
    import numpy as np

    img = np.full((height, width, 3), (58, 74, 66), np.uint8)
    img[::60, :] = (90, 110, 100)
    img[:, ::60] = (90, 110, 100)
    img[200:240, 300:360] = (220, 220, 220)
    return img


# ---------------------------------------------------------------- rapport
class Report:
    """Liste d'étapes, réécrite dans ``selftest.json`` après chacune (fil sûr)."""

    def __init__(self, out: Path):
        self.out = out
        self.path = out / REPORT_NAME
        self.lock = threading.Lock()
        self.started = time.time()
        self.data: dict[str, Any] = {
            "ok": None,
            "finished": False,
            "timed_out": False,
            "started": time.strftime("%Y-%m-%d %H:%M:%S"),
            "duration_s": 0.0,
            "platform": {},
            "versions": {},
            "libraries": {},
            "steps": [],
            "screenshots": [],
            "app_errors": [],
            "thread_violations": [],
            "warnings": [],
        }

    def add_step(self, step: dict[str, Any]) -> None:
        with self.lock:
            self.data["steps"].append(step)
        self.write()

    def required_failures(self) -> list[str]:
        with self.lock:
            return [s["name"] for s in self.data["steps"] if s["required"] and not s["ok"]]

    def write(self, *, final: bool = False) -> None:
        with self.lock:
            self.data["duration_s"] = round(time.time() - self.started, 2)
            if final:
                self.data["finished"] = True
                failures = [s["name"] for s in self.data["steps"]
                            if s["required"] and not s["ok"]]
                self.data["failed_required"] = failures
                self.data["ok"] = not failures and not self.data["timed_out"]
            text = json.dumps(self.data, ensure_ascii=False, indent=2, default=str)
            try:
                tmp = self.path.with_suffix(".json.tmp")
                tmp.write_text(text, encoding="utf-8")
                os.replace(tmp, self.path)
            except OSError:
                log.exception("Auto-test : rapport impossible à écrire")


class SelfTest:
    """Déroule les étapes. Tout se passe dans le fil principal (celui de tkinter)."""

    def __init__(self, out: Path, timeout: float = DEFAULT_TIMEOUT):
        self.out = out
        self.timeout = timeout
        self.report = Report(out)
        self.app: Any = None
        self.base: Path | None = None
        self._opened: list[Any] = []
        self._questions: list[str] = []

    # ------------------------------------------------------------ outils
    @contextmanager
    def step(self, name: str, *, required: bool = True) -> Iterator[dict[str, Any]]:
        """Une étape : son résultat (ok, erreur, trace, durée) va dans le rapport."""
        info: dict[str, Any] = {"name": name, "required": required, "ok": False}
        start = time.monotonic()
        errors_before = len(self.app.errors) if self.app is not None else 0
        log.info("Auto-test : %s…", name)
        try:
            yield info
            info["ok"] = True
        except Exception as exc:  # noqa: BLE001 - on note et on continue
            info["error"] = f"{type(exc).__name__}: {exc}"
            info["trace"] = traceback.format_exc()
            log.error("Auto-test : %s : échec", name, exc_info=True)
        if self.app is not None:
            new = list(self.app.errors[errors_before:])
            if new:
                info["app_errors"] = new
                if info["ok"]:
                    info["ok"] = False
                    info["error"] = "erreur attrapée par l'appli : " + new[0]
        info["duration_s"] = round(time.monotonic() - start, 3)
        self.report.add_step(info)

    def pump(self, seconds: float = 0.3) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.app.update()
            time.sleep(0.01)

    def wait_until(self, cond: Callable[[], bool], timeout: float = 10.0) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            self.app.update()
            if cond():
                return True
            time.sleep(0.01)
        return cond()

    def screenshot(self, widget: Any, name: str) -> None:
        """Capture d'écran (mss) de la zone d'un widget. Étape facultative."""
        with self.step(f"capture d'écran {name}", required=False) as info:
            import mss
            import mss.tools

            widget.update_idletasks()
            x, y = max(0, widget.winfo_rootx()), max(0, widget.winfo_rooty())
            w = max(1, min(widget.winfo_width(), widget.winfo_screenwidth() - x))
            h = max(1, min(widget.winfo_height(), widget.winfo_screenheight() - y))
            maker = getattr(mss, "MSS", None) or mss.mss
            path = self.out / f"{name}.png"
            with maker() as screen:
                image = screen.grab({"left": x, "top": y, "width": w, "height": h})
                mss.tools.to_png(image.rgb, image.size, output=str(path))
            info["file"] = path.name
            with self.report.lock:
                self.report.data["screenshots"].append(path.name)

    def _auto_answer(self, dlg: Any) -> None:
        """Toute fenêtre qui s'ouvre : celles qu'on ouvre exprès sont gardées, une question est
        fermée tout de suite (personne n'est là pour répondre)."""
        if any(dlg is win for win in self._opened):
            return  # (appelé 30 ms après l'ouverture : la fenêtre est déjà notée comme la nôtre)
        try:
            self._questions.append(str(dlg.title()))
        except Exception:  # noqa: BLE001
            self._questions.append("?")
        try:
            dlg.close(None)
        except Exception:  # noqa: BLE001
            log.exception("Auto-test : question impossible à fermer")

    # ------------------------------------------------------------ étapes sans fenêtre
    def environment(self) -> None:
        from wt_soundboard import __version__, updater

        data = self.report.data
        data["platform"] = {
            "system": platform.system(), "release": platform.release(),
            "version": platform.version(), "machine": platform.machine(),
            "python": sys.version.split()[0], "executable": sys.executable,
            "frozen": bool(getattr(sys, "frozen", False)),
        }
        versions: dict[str, Any] = {"wt_soundboard": __version__, "build": updater.current_build()}
        try:
            import tkinter

            versions["tk"] = str(tkinter.TkVersion)
        except Exception as exc:  # noqa: BLE001
            versions["tk"] = f"absent ({exc})"
        data["versions"] = versions
        self.report.write()

    def libraries(self) -> None:
        found: dict[str, Any] = {}
        for name, required in library_plan():
            entry: dict[str, Any] = {"required": required}
            try:
                module = importlib.import_module(name)
                entry["present"] = True
                version = getattr(module, "__version__", None) or getattr(module, "VERSION", None)
                if version is not None:
                    entry["version"] = str(version)
            except Exception as exc:  # noqa: BLE001 - ImportError, OSError (DLL), autre
                entry["present"] = False
                entry["error"] = f"{type(exc).__name__}: {exc}"
            found[name] = entry
        with self.report.lock:
            self.report.data["libraries"] = found
        missing = [n for n, e in found.items() if e["required"] and not e["present"]]
        with self.step("bibliothèques obligatoires") as info:
            info["missing_optional"] = [n for n, e in found.items()
                                        if not e["required"] and not e["present"]]
            if missing:
                raise RuntimeError("manquantes : " + ", ".join(missing))

    def exe_marker(self) -> None:
        """Le fichier témoin (--add-data dans build.yml et build_exe.bat) : sans lui, l'appli ne
        reconnaît pas ses restes dans %TEMP% après un arrêt brutal et ne les efface jamais."""
        from wt_soundboard import tempclean

        with self.step("fichier témoin dans l'exe") as info:
            own = tempclean.own_folder()
            if own is not None:  # l'exe : dans son dossier déballé
                info["folder"] = str(own)
                if not tempclean.is_ours(own):
                    raise RuntimeError(f"{tempclean.MARKER_NAME} manque dans l'exe (--add-data)")
            elif not tempclean.is_ours(tempclean.MARKER_SOURCE.parent):
                raise RuntimeError(f"{tempclean.MARKER_SOURCE} manque ou est faux")

    def effects(self) -> None:
        import numpy as np

        from wt_soundboard import fx

        with self.step("effet sonore sur un son de synthèse") as info:
            if not fx.available(load=True):
                raise RuntimeError("les effets ne sont pas disponibles (scipy manque ?)")
            x = synth_voice()
            y, sr = fx.apply_voice_style(x, SR, "radio", 0.6, seed=1)
            z, sr2 = fx.apply_scene(x, SR, next(iter(fx.SCENES)), seed=1)
            for out, rate in ((y, sr), (z, sr2)):
                if rate <= 0 or len(out) == 0 or not np.all(np.isfinite(out)):
                    raise RuntimeError("résultat d'effet invalide")
            info["samples"] = [int(len(y)), int(len(z))]

    def functions(self) -> None:
        """Chaque fonction de l'appli avec ses vraies pièces (celles que l'exe doit contenir)."""
        import numpy as np

        with self.step("lecture d'un son mp3") as info:
            # (les sons récupérés sur GitHub sont des mp3 : il faut le décodeur dans l'exe)
            import soundfile

            from wt_soundboard import clips

            folder = Path(tempfile.mkdtemp(prefix="wt_soundboard_mp3_"))
            try:
                path = folder / "essai.mp3"
                soundfile.write(str(path), synth_voice(1.0, seed=5), SR, format="MP3")
                y, sr = clips.load_clip(path)
            finally:
                shutil.rmtree(folder, ignore_errors=True)
            if sr != SR or not 0.9 * SR <= len(y) <= 1.2 * SR or float(np.max(np.abs(y))) < 0.05:
                raise RuntimeError(f"mp3 mal relu ({len(y)} points à {sr} Hz)")
            info["samples"] = int(len(y))

        with self.step("effet radio en direct") as info:
            from wt_soundboard import livefx

            radio = livefx.RadioVoice(48000)
            voice = np.resize(synth_voice(0.5, seed=6), 48000 // 100 * 30)
            blocks = [radio.process(block) for block in voice.reshape(30, -1)]  # blocs de 10 ms
            if not all(b.shape == (480,) and np.all(np.isfinite(b)) for b in blocks):
                raise RuntimeError("bloc de son invalide après l'effet radio")
            info["blocks"] = len(blocks)

        # la touche de tir passe par ces crochets : sous Windows, c'est obligatoire
        with self.step("écoute du clavier et de la souris", required=_is_windows()) as info:
            from pynput import keyboard, mouse

            listeners = [keyboard.Listener(on_press=lambda key: None),
                         mouse.Listener(on_click=lambda *args: None)]
            ready: list[Any] = []
            try:
                for listener in listeners:
                    listener.start()
                for listener in listeners:
                    if not _ready_in_time(listener, LISTEN_READY_TIMEOUT):
                        raise RuntimeError(f"{type(listener).__module__} ne démarre pas")
                    ready.append(listener)
                    if not listener.running:
                        raise RuntimeError(f"{type(listener).__module__} ne démarre pas")
            finally:
                for listener in listeners:
                    if listener in ready:
                        listener.stop()
                    elif listener.is_alive():  # (pas prête : stop() attendrait aussi pour toujours)
                        threading.Thread(target=listener.stop, name="selftest-arret-ecoute",
                                         daemon=True).start()
                for listener in ready:
                    listener.join(5)
            info["backends"] = [type(listener).__module__ for listener in listeners]

    def internet(self) -> None:
        """Connexion sûre (toujours obligatoire), puis GitHub pour de vrai : sans elles, le joueur
        n'a aucune voix au premier lancement, et plus jamais de mise à jour (qui réparerait)."""
        with self.step("connexion sûre (https)") as info:
            info.update(https_ready())
        required = network_required()
        with self.step("Internet : voix et mise à jour", required=required) as info:
            if not required and os.environ.get(OFFLINE_ENV, "").strip() == "1":
                info["skipped"] = f"{OFFLINE_ENV}=1 : pas d'Internet demandé"
                return
            warnings = self._internet(info)
            if warnings:
                info["warnings"] = warnings
                with self.report.lock:
                    self.report.data["warnings"].extend(warnings)

    def _internet(self, info: dict[str, Any]) -> list[str]:
        """Liste des voix, une voix téléchargée et relue, recherche de mise à jour. Lève si l'exe
        est en cause ; rend les avertissements (limite de GitHub, réseau coupé)."""
        import urllib.parse

        import numpy as np

        from wt_soundboard import clips, sync, updater
        from wt_soundboard.config import DEFAULTS

        warnings: list[str] = []

        def attempt(what: str, action: Callable[[], Any]) -> Any:
            try:
                return action()
            except Exception as exc:  # noqa: BLE001 - trié juste en dessous
                text = f"{what} : {type(exc).__name__}: {exc}"
                if network_verdict(exc) == "panne":
                    raise RuntimeError(text) from exc
                warnings.append(text)
                log.warning("Auto-test : %s (avertissement, pas une panne de l'exe)", text)
                return None

        def fetch(url: str) -> bytes:
            return sync._get(url, NETWORK_TIMEOUT)  # noqa: SLF001 - la vraie demande de la synchro

        repo = str(DEFAULTS["github_repo"])
        listing = attempt("liste des voix", lambda: sync.remote_sounds(repo, fetch=fetch))
        if listing is not None:
            branch, files = listing
            if not files:
                raise RuntimeError(f"aucune voix trouvée sur GitHub ({repo})")
            rel = (sorted(r for r in files if r.lower().endswith(".mp3")) or sorted(files))[0]
            url = (f"{sync.RAW}/{repo}/{urllib.parse.quote(branch)}/sounds/"
                   f"{urllib.parse.quote(rel)}")
            data = attempt("téléchargement d'une voix", lambda: fetch(url))
            if data is not None:
                if sync.git_blob_sha(bytes(data)) != files[rel]:
                    raise RuntimeError(f"voix « {rel} » : le fichier reçu n'est pas celui annoncé")
                folder = Path(tempfile.mkdtemp(prefix="wt_soundboard_voix_"))
                try:
                    path = folder / ("voix" + Path(rel).suffix.lower())
                    path.write_bytes(bytes(data))
                    y, sr = clips.load_clip(path)
                finally:
                    shutil.rmtree(folder, ignore_errors=True)
                if sr <= 0 or len(y) < sr // 20 or not np.all(np.isfinite(y)):
                    raise RuntimeError(f"voix « {rel} » mal relue ({len(y)} points à {sr} Hz)")
                info["voices"] = len(files)
                info["voice"] = {"file": rel, "bytes": len(data), "seconds": round(len(y) / sr, 2)}

        caught: list[BaseException] = []

        def update_fetch(url: str) -> bytes:
            try:
                return updater._get(url, NETWORK_TIMEOUT)  # noqa: SLF001
            except Exception as exc:
                caught.append(exc)
                raise

        found = updater.check(fetch=update_fetch, timeout=NETWORK_TIMEOUT)
        if found is None:  # (check ne lève jamais : on trie l'erreur qu'il a reçue)
            problem = caught[0] if caught else RuntimeError(
                f"réponse illisible ({updater.last_error or 'sans détail'})")

            def again() -> None:
                raise problem

            attempt("recherche de mise à jour", again)
        else:
            info["update"] = {"available": bool(found.available), "date": found.date}
        return warnings

    def artillery(self) -> None:
        from wt_soundboard import artillery

        with self.step("calcul d'artillerie") as info:
            gun = next(g for g in artillery.GUNS.values() if g.kind == "fixe")
            sol = artillery.solve(gun.key, 400)
            if not sol.in_range or not isinstance(sol.mil_rounded, int):
                raise RuntimeError(f"tir à 400 m refusé : {sol.message}")
            info["gun"], info["mil"] = gun.key, sol.mil_rounded
            far = artillery.solve(gun.key, 5000)
            if far.in_range:
                raise RuntimeError("un tir à 5 km devrait être impossible")

    # ------------------------------------------------------------ appli
    def start_app(self) -> bool:
        from wt_soundboard.ui import widgets
        from wt_soundboard.ui.app import App

        self.base = Path(tempfile.mkdtemp(prefix="wt_soundboard_selftest_"))
        (self.base / "config.json").write_text(json.dumps(
            {"auto_sync": False, "check_updates": False, "config_version": 2}), encoding="utf-8")
        widgets.Dialog.auto = self._auto_answer
        with self.step("démarrage de l'appli") as info:
            self.app = App(self.base, network=False, listen=False, strict_threads=True)
            self.app.geometry("1060x720+0+0")
            self.pump(0.8)
            info["pages"] = sorted(self.app.pages)
            from tkinter import ttk

            # le thème sombre vient des fichiers de sv_ttk : absents de l'exe, l'appli serait grise
            info["ttk_theme"] = used = str(ttk.Style(self.app).theme_use())
            if "sun-valley" not in used:
                raise RuntimeError(f"thème sv_ttk non appliqué (thème « {used} »)")
        return self.app is not None

    def sound_library(self) -> None:
        import numpy as np

        from wt_soundboard import clips

        lib = self.app.engine.library
        with self.step("écrire et relire un son") as info:
            x = synth_voice(1.0, seed=3)
            path = lib.add_array(x, SR, "usa", "reload", "Essai auto-test")
            y, sr = clips.load_clip(path)
            if sr != SR or abs(len(y) - len(x)) > SR // 100:
                raise RuntimeError(f"son relu différent ({len(y)} points à {sr} Hz)")
            if float(np.max(np.abs(y - x[:len(y)]))) > 0.01:
                raise RuntimeError("le son relu ne ressemble pas au son écrit")
            if not any(e.path == path for e in lib.entries("usa", "reload")):
                raise RuntimeError("le son n'apparaît pas dans la bibliothèque")
            trashed = lib.remove(path)
            if path.exists() or not Path(trashed).exists():
                raise RuntimeError("la corbeille ne marche pas")
            back = lib.restore(trashed)
            if not Path(back).exists():
                raise RuntimeError("le son n'est pas revenu de la corbeille")
            info["file"] = Path(back).name
            self.app.refresh_library()
            self.pump(0.2)

    def audio_states(self) -> None:
        app = self.app
        audio = app.engine.audio
        with self.step("états audio (sans exiger de carte son)") as info:
            info["status"] = list(app.status())
            info["audio_error"] = audio.error
            info["cable"] = getattr(audio, "cable_name", "")
            info["levels"] = {k: round(float(v), 3) for k, v in audio.levels().items()}
            info["radio"] = audio.radio_status().get("status")
            info["music"] = audio.music_status().get("status")
            info["capture"] = (app.capture is not None, app.capture_reason)
        self.real_audio()
        with self.step("liste des appareils audio", required=False) as info:
            from wt_soundboard import audio as audio_mod

            info["outputs"] = audio_mod.list_devices("output")
            info["inputs"] = audio_mod.list_devices("input")
        with self.step("musique de fond : applications", required=False) as info:
            from wt_soundboard import appaudio

            info["available"] = list(appaudio.available())

    def real_audio(self) -> None:
        """Avec un vrai faux micro (VB-Cable) : un son joué dedans en ressort-il, et le son du PC
        s'écoute-t-il ? Facultatif : beaucoup de machines (dont celle qui fabrique l'exe) n'ont
        aucun appareil son."""
        app = self.app
        audio = app.engine.audio
        cable = getattr(audio, "cable", None)
        with self.step("son joué dans le faux micro", required=False) as info:
            if cable is None:
                info["skipped"] = "pas de faux micro (VB-Cable) ici"
            else:
                info["device"] = getattr(audio, "cable_name", "")
                # le vrai micro passe aussi dans le faux : coupé le temps de l'essai, sinon une
                # voix ou un bruit de fond feraient croire que le son est sorti
                mic_volume = getattr(cable, "mic_volume", None)
                if mic_volume is not None:
                    cable.mic_volume = 0.0
                try:
                    self.pump(CABLE_QUIET_SECONDS)
                    base = float(audio.levels().get("out", 0.0))
                    info["before"] = round(base, 3)
                    threshold = max(0.02, 2 * base)
                    duration = audio.play_array(synth_voice(0.6, seed=7), SR, to_mic=True,
                                                to_monitor=False)
                    if duration <= 0:
                        raise RuntimeError("le faux micro refuse le son")
                    peak = 0.0
                    end = time.monotonic() + CABLE_PLAY_TIMEOUT
                    while time.monotonic() < end and peak < threshold:
                        app.update()
                        peak = max(peak, float(audio.levels().get("out", 0.0)))
                        time.sleep(0.02)
                finally:
                    if mic_volume is not None:
                        cable.mic_volume = mic_volume
                info["peak"] = round(peak, 3)
                if peak < threshold:
                    raise RuntimeError("le son n'est pas sorti dans le faux micro")
        capture = app.capture
        with self.step("écoute du son du PC", required=False) as info:
            if cable is None or capture is None:
                info["skipped"] = ("pas d'appareil son ici" if cable is None
                                   else app.capture_reason or "pas de capture ici")
            else:
                was_running = bool(capture.running)
                if not was_running:
                    capture.start()
                try:
                    self.pump(LOOPBACK_SECONDS)
                    if not capture.running and capture.error:
                        raise RuntimeError(capture.error)
                    data, rate = capture.snapshot(1.0)
                    info.update(device=capture.device, samples=int(len(data)), rate=int(rate))
                    if not len(data):
                        raise RuntimeError("rien n'a été reçu de la sortie écoutée")
                finally:
                    if not was_running:
                        capture.stop()

    def pages(self) -> None:
        from wt_soundboard.ui.pages import NAV
        from wt_soundboard.ui.pages.base import ErrorPage

        for key, title, _icon in NAV:
            with self.step(f"page {title}") as info:
                page = self.app.pages.get(key)
                if page is None or isinstance(page, ErrorPage):
                    raise RuntimeError(getattr(page, "detail", "page absente"))
                self.app.show_page(key)
                self.pump(0.5)
                if self.app.current_page != key:
                    raise RuntimeError("la page ne s'affiche pas")
                info["class"] = type(page).__name__
            self.screenshot(self.app, f"page_{key}")

    def _window(self, name: str, slug: str, opener: Callable[[], Any],
                closer: Callable[[Any], None], *, shot: bool = True) -> None:
        """Ouvre une fenêtre, la capture, la ferme ; vérifie qu'elle a bien disparu."""
        holder: dict[str, Any] = {}
        with self.step(f"fenêtre {name}") as info:
            holder["win"] = win = opener()
            self._opened.append(win)
            if win is None:
                raise RuntimeError("la fenêtre ne s'est pas ouverte")
            self.pump(0.6)
            if not win.winfo_exists():
                raise RuntimeError("la fenêtre s'est refermée toute seule")
            info["title"] = str(win.title()) if hasattr(win, "title") else ""
        if "win" in holder and holder["win"] is not None and shot:
            try:
                if holder["win"].winfo_exists():
                    self.screenshot(holder["win"], f"window_{slug}")
            except Exception:  # noqa: BLE001
                pass
        with self.step(f"fermeture {name}"):
            win = holder.get("win")
            if win is not None:
                closer(win)
                self.pump(0.3)
                if bool(win.winfo_exists()):
                    raise RuntimeError("la fenêtre est restée ouverte")

    def windows(self) -> None:
        app = self.app
        x = synth_voice()
        self._window("enregistrer ma voix", "recorder", lambda: app.open_recorder(event="reload"),
                     lambda w: w.close(None))
        self._window("éditeur de son", "editor", lambda: app.open_editor(x, SR, name="Essai"),
                     lambda w: w.close(None))

        def open_region() -> Any:
            from wt_soundboard.ui.dialogs import region

            return region.open_region(app, synth_screen(), (960, 540))

        self._window("nouveau modèle d'image", "region", open_region, lambda w: w.close(None))

        def open_measure() -> Any:
            from wt_soundboard.ui.dialogs import mapmeasure

            return mapmeasure.MapMeasure(app, synth_screen(), (0, 0, 960, 540))

        self._window("mesure sur la carte", "mapmeasure", open_measure, lambda w: w.close())

        def open_overlay() -> Any:
            from wt_soundboard.ui.overlay import Overlay

            win = Overlay(app)
            win.set_content("Artillerie fixe", "400 m", "907")
            win.show(None)
            return win

        self._window("mini-fenêtre", "overlay", open_overlay, lambda w: w.close())

        def ask() -> Any:
            from wt_soundboard.ui import widgets

            dlg = widgets.Dialog(app, "Question d'essai")
            dlg.add_button("OK", lambda: dlg.close(True), style="Accent.TButton")
            dlg.show()
            return dlg

        self._window("petite fenêtre", "dialog", ask, lambda w: w.close(None), shot=False)

        with self.step("photo de l'écran (mesure sur la carte)", required=False) as info:
            from wt_soundboard.ui.dialogs import mapmeasure

            image, box = mapmeasure.grab_screen(1)
            info["size"] = [int(box[2]), int(box[3])]

    def finish_app(self) -> None:
        app = self.app
        with self.step("fin des travaux en arrière-plan", required=False):
            if not self.wait_until(lambda: not app._bg_threads, 30.0):  # noqa: SLF001
                raise RuntimeError("des travaux tournent encore après 30 s")
        if self._questions:
            with self.report.lock:
                self.report.data["questions_closed"] = list(self._questions)
        with self.report.lock:
            self.report.data["app_errors"] = list(app.errors)
            self.report.data["thread_violations"] = list(app.thread_violations)
        with self.step("aucune erreur de fil (tkinter)"):
            if app.thread_violations:
                raise RuntimeError(app.thread_violations[0])
        with self.step("fermeture de l'appli"):
            self.app = None  # les erreurs de la fermeture ne sont plus comptées par step()
            app.close()
        with self.step("plus aucun fil de l'appli", required=False) as info:
            left = app.live_threads()
            info["threads"] = left
            if left:
                raise RuntimeError("fils encore vivants : " + ", ".join(left))

    # ------------------------------------------------------------ tout
    def run(self) -> int:
        guard = threading.Timer(self.timeout, self._timed_out)
        guard.daemon = True
        guard.start()
        try:
            self.environment()
            self.libraries()
            self.exe_marker()
            self.effects()
            self.functions()
            self.internet()
            self.artillery()
            if self.start_app():
                self.sound_library()
                self.audio_states()
                self.pages()
                self.windows()
                self.finish_app()
        except Exception as exc:  # noqa: BLE001 - jamais de plantage sans rapport
            self.report.add_step({"name": "auto-test", "required": True, "ok": False,
                                  "error": f"{type(exc).__name__}: {exc}",
                                  "trace": traceback.format_exc()})
            if self.app is not None:
                try:
                    self.app.close()
                except Exception:  # noqa: BLE001
                    log.exception("Fermeture après échec")
        finally:
            guard.cancel()
            from wt_soundboard.ui import widgets

            widgets.Dialog.auto = None
            if self.base is not None:
                shutil.rmtree(self.base, ignore_errors=True)
        self.report.write(final=True)
        ok = bool(self.report.data["ok"])
        log.info("Auto-test terminé : %s", "tout est bon" if ok else
                 "échec : " + ", ".join(self.report.data.get("failed_required", [])))
        return 0 if ok else 1

    def _timed_out(self) -> None:
        """Garde-fou : l'auto-test est bloqué. Rapport écrit, puis sortie immédiate."""
        with self.report.lock:
            self.report.data["timed_out"] = True
        self.report.add_step({"name": "délai dépassé", "required": True, "ok": False,
                              "error": f"l'auto-test a duré plus de {self.timeout:.0f} s"})
        self.report.write(final=True)
        log.error("Auto-test : délai dépassé, arrêt forcé")
        try:
            from wt_soundboard import logsetup

            logsetup.shutdown()
        finally:
            os._exit(1)


def _say(text: str) -> None:
    """Écrit sur la console s'il y en a une (l'exe fenêtré n'en a pas)."""
    stream = sys.stdout
    if stream is None:
        return
    try:
        stream.write(text + "\n")
        stream.flush()
    except Exception:  # noqa: BLE001
        pass


def parse_args(argv: list[str]) -> tuple[Path, float]:
    """``[DOSSIER] [--timeout SECONDES]`` (pas d'argparse : il écrit sur une console absente)."""
    out = Path("selftest")
    timeout = DEFAULT_TIMEOUT
    args = list(argv)
    if "--selftest" in args:
        args.remove("--selftest")
    i = 0
    rest: list[str] = []
    while i < len(args):
        if args[i] == "--timeout" and i + 1 < len(args):
            try:
                timeout = max(10.0, float(args[i + 1]))
            except ValueError:
                pass
            i += 2
            continue
        rest.append(args[i])
        i += 1
    if rest:
        out = Path(rest[0])
    return out, timeout


def main(argv: list[str] | None = None) -> int:
    """Lance l'auto-test ; rend le code de sortie (0 = tout ce qui est obligatoire a marché)."""
    out, timeout = parse_args(sys.argv[1:] if argv is None else argv)
    out = out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    from wt_soundboard import logsetup
    from wt_soundboard.ui import theme

    logsetup.setup(out)
    theme.enable_dpi_awareness()
    try:
        code = SelfTest(out, timeout).run()
    finally:
        logsetup.shutdown()
    report = json.loads((out / REPORT_NAME).read_text(encoding="utf-8"))
    for step in report["steps"]:
        mark = "ok " if step["ok"] else ("ÉCHEC" if step["required"] else "(facultatif) échec")
        _say(f"[{mark}] {step['name']}" + (f" : {step.get('error')}" if not step["ok"] else ""))
    for warning in report.get("warnings", []):
        _say(f"[avertissement] {warning}")
    missing = [n for n, e in report["libraries"].items() if not e.get("present")]
    _say("Bibliothèques absentes : " + (", ".join(missing) if missing else "aucune"))
    _say(f"Rapport : {out / REPORT_NAME} — " + ("TOUT EST BON" if code == 0 else "ÉCHEC"))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
