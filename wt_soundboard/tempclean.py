"""Ménage dans le dossier temporaire de Windows : les restes des anciens lancements de l'exe.

L'exe « un seul fichier » (PyInstaller ``--onefile``) se déballe à chaque lancement dans
``%TEMP%\\_MEIxxxxx`` et efface ce dossier quand l'appli se ferme. S'il est tué (gestionnaire des
tâches, plantage, coupure de courant), le dossier (plus de 100 Mo) reste pour toujours. Au
démarrage, :func:`start_in_background` efface ces restes dans un fil de fond, un peu après
l'affichage de la fenêtre.

Règles (chacune a son essai dans ``tests/test_tempclean.py``) :

- seuls les dossiers ``_MEI…`` qui contiennent le fichier témoin de l'appli (:data:`MARKER_NAME`,
  ajouté à l'exe par ``--add-data`` dans ``build.yml`` et ``build_exe.bat``) sont à nous : ceux des
  autres programmes faits avec PyInstaller ne sont jamais touchés ;
- jamais le dossier de l'appli en train de tourner (``sys._MEIPASS``) ;
- jamais un dossier récent (:data:`MIN_AGE_S`) : une autre copie est peut-être en train de se
  déballer ;
- jamais le dossier d'une autre copie de l'appli qui tourne encore : chaque copie garde son
  fichier témoin OUVERT tant qu'elle tourne (:func:`protect`, tout au début de ``main()`` : aussi
  une copie de trop qui attend devant le message « déjà ouverte »), et le dossier est d'abord
  RENOMMÉ, puis effacé. Sous Windows, un dossier dont un fichier est ouvert ne peut pas être
  renommé : le renommage échoue sans bruit et on n'efface rien du tout (effacer directement aurait
  retiré une partie de ses fichiers avant de buter sur ceux qui sont tenus). Les DLL chargées ne
  suffisent pas : mesuré sous Windows, un dossier dont une DLL est chargée se renomme quand même ;
- un dossier renommé (:data:`TRASH_SUFFIX`) mais pas fini d'effacer (appli fermée en plein
  milieu) est fini au lancement suivant.

Rien ne se passe depuis le code source ni hors de Windows (là, un dossier ouvert se renomme : la
protection des copies qui tournent ne marcherait pas). Ne lève jamais d'erreur.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import sys
import threading
import time
from pathlib import Path
from typing import Callable

log = logging.getLogger(__name__)

MARKER_NAME = "wt_soundboard_exe.txt"  # à la racine du dossier déballé (--add-data …:.)
MARKER_ID = "wt-soundboard-exe"  # première ligne du fichier témoin
MARKER_SOURCE = Path(__file__).resolve().parent.parent / "assets" / MARKER_NAME
MIN_AGE_S = 60 * 60  # un dossier de moins d'une heure n'est jamais touché
START_DELAY_S = 20.0  # après le premier affichage : le démarrage n'est pas ralenti
TRASH_SUFFIX = ".wt-soundboard-a-effacer"
_UNPACKED = re.compile(r"_MEI[0-9A-Za-z]+")
_TRASH = re.compile(r"_MEI[0-9A-Za-z]+" + re.escape(TRASH_SUFFIX))


def is_ours(folder: Path) -> bool:
    """Le dossier déballé contient le fichier témoin de l'appli (et pas seulement un fichier qui
    porterait le même nom)."""
    try:
        with open(Path(folder) / MARKER_NAME, "rb") as marker:
            first = marker.read(200).splitlines()
    except OSError:
        return False
    return bool(first) and first[0].strip().decode("utf-8", "replace") == MARKER_ID


def _same(a: Path, b: Path) -> bool:
    norm = lambda p: os.path.normcase(os.path.abspath(str(p)))  # noqa: E731
    if norm(a) == norm(b):
        return True
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _age(folder: Path, now: float) -> float:
    """Âge du dossier, d'après sa date et celle du fichier témoin (la plus récente des deux)."""
    times = [folder.stat().st_mtime]
    try:
        times.append((folder / MARKER_NAME).stat().st_mtime)
    except OSError:
        pass
    return now - max(times)


def clean(temp: Path, own: Path | None, *, min_age: float = MIN_AGE_S,
          now: float | None = None,
          rename: Callable[[Path, Path], object] | None = None) -> list[str]:
    """Efface dans ``temp`` les vieux dossiers déballés de l'appli, sauf ``own``.

    Renvoie les noms des dossiers effacés. ``rename`` sert aux essais (un dossier « tenu » par
    une autre copie : renommage refusé, comme sous Windows).
    """
    now = time.time() if now is None else now
    rename = rename or os.rename
    removed: list[str] = []
    try:
        entries = sorted(Path(temp).iterdir())
    except OSError as exc:
        log.info("Dossier temporaire illisible (%s) : pas de ménage", exc.__class__.__name__)
        return removed
    for folder in entries:
        try:
            if not folder.is_dir() or folder.is_symlink():
                continue
            if own is not None and _same(folder, own):
                continue
            if _TRASH.fullmatch(folder.name):
                trash = folder  # renommé par un lancement d'avant : à finir
            elif _UNPACKED.fullmatch(folder.name) and is_ours(folder):
                if _age(folder, now) < min_age:
                    continue
                trash = folder.with_name(folder.name + TRASH_SUFFIX)
                try:
                    rename(folder, trash)
                except OSError:  # une autre copie de l'appli s'en sert encore
                    continue
            else:
                continue
            shutil.rmtree(trash, ignore_errors=True)
            if not trash.exists():
                removed.append(folder.name)
        except OSError:
            continue
    if removed:
        log.info("Restes d'anciens lancements effacés du dossier temporaire : %s",
                 ", ".join(removed))
    return removed


_held: list = []  # fichier témoin de l'appli en cours, gardé ouvert jusqu'à sa fermeture


def hold(folder: Path) -> bool:
    """Garde ouvert le fichier témoin de ``folder`` (le dossier de l'appli qui tourne) : les
    autres copies ne peuvent alors pas renommer ce dossier, donc ne l'effacent pas."""
    try:
        _held.append(open(Path(folder) / MARKER_NAME, "rb"))  # noqa: SIM115 - ouvert exprès
    except OSError:
        return False
    return True


def protect() -> bool:
    """Garde ouvert le fichier témoin de l'exe en cours (sous Windows), une seule fois : à appeler
    tout au début, avant toute question ou tout message. Une copie de trop (« déjà ouverte »,
    « ferme l'ancienne version ») peut rester des heures devant son message sans jamais lancer
    le ménage : sans ça, une autre copie lancée plus tard effacerait son dossier sous ses pieds.
    Vrai si le dossier est protégé."""
    own = own_folder()
    if own is None or not sys.platform.startswith("win"):
        return False
    if any(not marker.closed for marker in _held):
        return True
    return hold(own)


def own_folder() -> Path | None:
    """Le dossier où l'exe en cours s'est déballé (``None`` depuis le code source)."""
    here = getattr(sys, "_MEIPASS", None)
    return Path(here) if here and getattr(sys, "frozen", False) else None


def start_in_background(*, delay: float = START_DELAY_S) -> threading.Thread | None:
    """Lance le ménage dans un fil de fond (seulement l'exe, sous Windows). Renvoie le fil."""
    own = own_folder()
    if own is None or not sys.platform.startswith("win"):
        return None
    protect()  # (déjà fait au début de main()) : pas dans le fil, pour les copies lancées après

    def work() -> None:
        time.sleep(delay)
        try:
            clean(own.parent, own)
        except Exception:  # noqa: BLE001 - un ménage raté ne doit rien casser
            log.info("Ménage du dossier temporaire impossible", exc_info=True)

    thread = threading.Thread(target=work, name="wt-menage-temp", daemon=True)
    thread.start()
    return thread
