"""Journal de l'appli (fichier ``wt_soundboard.log`` à côté de l'appli).

L'exe n'a pas de console : sans journal, une erreur disparaît sans laisser de trace.
``setup()`` ouvre un journal qui tourne (deux fichiers de 1 Mo au plus) et y envoie
aussi les erreurs non prévues du programme principal et des fils d'exécution.
"""

from __future__ import annotations

import logging
import os
import platform
import re
import shutil
import sys
import threading
import time
from collections import deque
from logging.handlers import RotatingFileHandler
from pathlib import Path
from types import TracebackType
from typing import Any, Callable

LOGGER = "wt_soundboard"  # les modules utilisent getLogger(__name__) : tous en dessous
LOG_NAME = "wt_soundboard.log"
MAX_BYTES = 1_000_000  # 1 Mo par fichier
BACKUPS = 1  # un fichier de réserve (.log.1) : 2 fichiers de 1 Mo en tout
MEMORY_LINES = 1000  # secours si le dossier n'est pas inscriptible
RETRY_SECONDS = 60.0  # rotation impossible : on ne réessaie qu'une fois par minute
HARD_CAP = 5  # … et le journal ne dépasse jamais 5 fois sa taille normale
_FORMAT = "%(asctime)s %(levelname)-7s [%(threadName)s] %(name)s: %(message)s"
_DATEFMT = "%Y-%m-%d %H:%M:%S"
_MARK = "_wt_soundboard_handler"
# Erreur imprévue : ce qu'on montre au joueur (aussi pour une panne qui ne suit pas un de
# ses gestes : pas de « réessaie » ici), et où trouver de l'aide.
GENERIC_ERROR = ("Ça n'a pas marché. Si ça revient : Aide, « Copier le journal », et "
                 "envoie-le à qui t'aide.")

_lock = threading.RLock()
_guard = threading.local()  # évite qu'un crochet se rappelle lui-même en boucle
_path: Path | None = None
_handler: logging.Handler | None = None
_problem: str = ""
_prev_sys_hook: Callable[..., Any] | None = None
_prev_thread_hook: Callable[..., Any] | None = None

# « C:\Users\<nom> » sous toutes ses formes : casse libre, « / », antislash doublé, nom court.
# Le nom va jusqu'au séparateur suivant ; sans séparateur après lui, jusqu'au premier
# « » ) ' " » ou à la fin de la ligne (« Jean Dupont » ne laisse pas voir « Dupont ») ;
# sinon (ligne trop longue) jusqu'à la première espace.
_WIN_USER_RE = re.compile(
    r"(?<![a-z])[a-z]:(?:\\\\|\\|/)users(?:\\\\|\\|/)"
    r"(?:[^\\/:*?\"'<>|\r\n]{1,64}(?=[\\/])"
    r"|[^\\/:*?\"'<>|\r\n«»()]{1,64}?(?=[ \t]*(?:[»)'\"]|[\r\n]|\Z))"
    r"|[^\s\\/:*?\"'<>|]{1,64})", re.IGNORECASE)


class _SafeRotatingHandler(RotatingFileHandler):
    """Journal tournant qui tient sa promesse même si le fichier ne peut pas être renommé.

    Sous Windows, deux fenêtres de l'appli tiennent le même fichier : le renommage
    échoue. On copie alors le fichier vers ``.log.1`` puis on le vide. Si même ça échoue,
    on continue d'écrire, on réessaie une fois par minute, et un fichier devenu énorme
    est vidé (avec une ligne qui le dit).
    """

    _retry_at = 0.0  # pas de nouvel essai de rotation avant cet instant (time.monotonic)

    def shouldRollover(self, record: logging.LogRecord) -> bool:  # noqa: N802 (nom imposé)
        if time.monotonic() < self._retry_at:
            return self._size() > self.maxBytes * HARD_CAP
        return bool(super().shouldRollover(record))

    def doRollover(self) -> None:  # noqa: N802 (nom imposé par logging)
        if self.stream:
            try:
                self.stream.close()
            except OSError:
                pass
            self.stream = None  # type: ignore[assignment]  # FileHandler.emit le rouvre
        try:
            self._rotate_files()
            self._retry_at = 0.0
        except OSError:
            self._retry_at = time.monotonic() + RETRY_SECONDS
            self._empty_if_huge()

    def _size(self) -> int:
        try:
            return os.path.getsize(self.baseFilename)
        except OSError:
            return 0

    def _rotate_files(self) -> None:
        """``.log`` devient ``.log.1`` (toujours au moins un fichier de réserve)."""
        base = self.baseFilename
        if not os.path.exists(base):
            return
        try:
            for i in range(self.backupCount - 1, 0, -1):
                if os.path.exists(f"{base}.{i}"):
                    os.replace(f"{base}.{i}", f"{base}.{i + 1}")
            # d'un seul coup : si ça échoue, l'ancien fichier de réserve reste intact
            os.replace(base, f"{base}.1")
        except OSError:
            # fichier tenu par une autre fenêtre : on le copie, puis on le vide
            with open(base, "rb") as src, open(f"{base}.1", "wb") as dst:
                shutil.copyfileobj(src, dst)
            with open(base, "wb"):
                pass

    def _empty_if_huge(self) -> None:
        if self._size() <= self.maxBytes * HARD_CAP:
            return
        try:
            with open(self.baseFilename, "w", encoding="utf-8") as out:
                out.write(f"{time.strftime(_DATEFMT)} WARNING journal vidé : il devenait trop "
                          "gros et n'a pas pu être rangé dans le fichier de réserve\n")
        except OSError:
            pass


class _MemoryHandler(logging.Handler):
    """Garde les dernières lignes en mémoire quand on ne peut pas écrire de fichier."""

    def __init__(self, lines: int = MEMORY_LINES) -> None:
        super().__init__()
        self.lines: deque[str] = deque(maxlen=lines)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.lines.extend(self.format(record).splitlines())
        except Exception:  # un journal ne doit jamais faire planter l'appli
            pass


def setup(base: Path, *, max_bytes: int = MAX_BYTES, backups: int = BACKUPS) -> Path:
    """Ouvre le journal dans ``base`` et installe les crochets d'erreur.

    Peut être appelé plusieurs fois : un seul gestionnaire reste en place. Ne lève
    jamais d'erreur (dossier protégé : le journal reste en mémoire, voir ``problem()``).
    """
    global _path, _handler, _problem
    try:
        path = Path(base) / LOG_NAME
        valid = "\0" not in str(path)
    except Exception:  # base n'est pas un chemin
        valid = False
    if not valid:
        path = Path(LOG_NAME)  # jamais ouvert : le journal reste en mémoire
    detail = ""
    with _lock:
        logger = logging.getLogger(LOGGER)
        same = _handler is not None and _path == path and _handler in logger.handlers
        if not same:
            _remove_handlers(logger)
            handler: logging.Handler
            try:
                if not valid:
                    raise ValueError("dossier du journal invalide")
                path.parent.mkdir(parents=True, exist_ok=True)
                handler = _SafeRotatingHandler(path, maxBytes=int(max_bytes),
                                               backupCount=int(backups),
                                               encoding="utf-8", errors="replace")
                _problem = ""
            except Exception as exc:  # dossier protégé, nom impossible… : jamais d'erreur
                handler = _MemoryHandler()
                where = f" dans le dossier « {path.parent} »" if valid else ""
                _problem = (f"Impossible d'écrire le journal{where}. Il reste en mémoire "
                            "jusqu'à la fermeture de l'appli.")
                detail = f"{exc.__class__.__name__}: {exc}"
            handler.setFormatter(logging.Formatter(_FORMAT, _DATEFMT))
            handler.setLevel(logging.INFO)
            setattr(handler, _MARK, True)
            logger.addHandler(handler)
            _handler, _path = handler, path
        if logger.level == logging.NOTSET or logger.level > logging.INFO:
            logger.setLevel(logging.INFO)
        _install_hooks()
        if not same:
            logger.info("=== Démarrage : %s ===", _about())
            if _problem:  # le détail technique va dans le journal, pas dans la phrase
                logger.warning("%s [%s]", _problem, detail)
    return path


def shutdown() -> None:
    """Ferme le journal et remet les crochets d'origine (fin de l'appli, tests)."""
    global _path, _handler, _prev_sys_hook, _prev_thread_hook
    with _lock:
        _remove_handlers(logging.getLogger(LOGGER))
        _handler, _path = None, None
        if sys.excepthook is _sys_hook:
            sys.excepthook = _prev_sys_hook or sys.__excepthook__
        if threading.excepthook is _thread_hook:
            threading.excepthook = _prev_thread_hook or threading.__excepthook__
        _prev_sys_hook = _prev_thread_hook = None


def path() -> Path | None:
    """Chemin du journal (``None`` tant que ``setup()`` n'a pas été appelé)."""
    return _path


def problem() -> str:
    """Phrase à montrer si le journal n'a pas pu être écrit sur le disque (sinon vide)."""
    return _problem


def tail(n: int = 200, *, mask_home: bool = True) -> str:
    """Les ``n`` dernières lignes du journal (pour le bouton « Copier le journal »).

    Le dossier personnel (qui contient le nom d'utilisateur Windows) est remplacé
    par ``~`` pour pouvoir coller le texte sans donner son nom. Ne lève jamais d'erreur.
    """
    try:
        n = max(0, int(n))
        with _lock:
            handler, log_path = _handler, _path
        if handler is None or log_path is None or n == 0:
            return ""
        handler.acquire()  # le verrou de l'écriture : pas de rotation pendant la lecture
        try:
            if isinstance(handler, _MemoryHandler):
                lines = list(handler.lines)
            else:
                try:
                    handler.flush()
                except Exception:
                    pass
                lines = _read_lines(log_path)
                if len(lines) < n:  # compléter avec la fin du fichier de réserve
                    lines = _read_lines(log_path.with_name(log_path.name + ".1")) + lines
        finally:
            handler.release()
        text = "\n".join(lines[-n:])
        return _mask_home(text) if mask_home else text
    except Exception:
        return ""


def install_tk(root: Any, notify: Callable[[str], None] | None = None) -> None:
    """Envoie aussi au journal les erreurs des boutons/minuteries tkinter.

    tkinter ne passe pas par ``sys.excepthook`` : sans ceci, ces erreurs sont perdues
    dans l'exe. ``notify`` (facultatif) reçoit une phrase courte à montrer au joueur.
    """

    def report(exc_type: type[BaseException], exc: BaseException,
               tb: TracebackType | None) -> None:
        _write("Erreur non prévue dans l'interface", exc_type, exc, tb)
        if notify is not None:
            try:
                notify(GENERIC_ERROR)
            except Exception:
                pass

    root.report_callback_exception = report


# ------------------------------------------------------------------ interne

def _about() -> str:
    try:
        from wt_soundboard import updater  # léger, importé ici pour éviter une boucle
        build = updater.current_build()
        version = f"version {build['sha'][:12]}" + (f" du {build['date']}" if build["date"] else "")
    except Exception:
        version = "version inconnue"
    frozen = "exe" if getattr(sys, "frozen", False) else "source"
    return (f"{version} ({frozen}), Python {platform.python_version()}, "
            f"{platform.system()} {platform.release()}")


def _remove_handlers(logger: logging.Logger) -> None:
    for handler in list(logger.handlers):
        if getattr(handler, _MARK, False):
            logger.removeHandler(handler)
            try:
                handler.close()
            except Exception:
                pass


def _read_lines(file: Path) -> list[str]:
    try:
        return file.read_bytes().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return []


def mask(text: str) -> str:
    """Cache dans ``text`` le dossier personnel, le nom d'utilisateur et le nom du PC
    (pour tout texte copié par le joueur, pas seulement ``tail``). Ne lève jamais d'erreur."""
    return _mask_home(text)


def _mask_home(text: str) -> str:
    """Remplace le dossier personnel par ``~``, le nom d'utilisateur Windows par ``<toi>``
    et le nom du PC par ``<PC>``."""
    text = _mask_paths(text)
    for key, label in (("USERNAME", "<toi>"), ("COMPUTERNAME", "<PC>")):
        try:
            name = (os.environ.get(key) or "").strip()
            if len(name) >= 3:  # un nom très court cacherait des bouts de mots
                text = re.sub(r"(?<![\w-])" + re.escape(name) + r"(?![\w-])",
                              lambda _m, label=label: label, text, flags=re.IGNORECASE)
        except Exception:
            pass
    return text


def _mask_paths(text: str) -> str:
    try:
        home: Any = Path.home()
        plain = str(home)
        if plain == home.anchor or len(plain) < 2:  # racine : rien à cacher
            raise ValueError("pas de dossier personnel utilisable")
        variants = {plain, home.as_posix(), plain.replace("\\", "\\\\")}
        flags = re.IGNORECASE if home.drive else 0  # Windows ne regarde pas la casse
        for variant in sorted(variants, key=len, reverse=True):
            # (?![\w-]) : ne pas couper en deux un autre nom qui commence pareil
            text = re.sub(re.escape(variant) + r"(?![\w-])", lambda _m: "~", text, flags=flags)
    except Exception:
        pass
    # forme courte (JEANDU~1) ou autre compte : tout « X:\Users\<nom> » est caché aussi
    return _WIN_USER_RE.sub("~", text)


def _write(title: str, exc_type: type[BaseException], exc: BaseException | None,
           tb: TracebackType | None) -> None:
    """Écrit une erreur et sa trace dans le journal, sans jamais lever d'erreur."""
    try:
        if exc is None:
            exc = exc_type()
        logging.getLogger(LOGGER).error(title, exc_info=(exc_type, exc, tb))
    except Exception:
        pass


def _stderr_ok() -> bool:
    return getattr(sys, "stderr", None) is not None


def _chain(previous: Callable[..., Any] | None, *args: Any) -> None:
    """Appelle le crochet d'avant (affichage console) quand il y a une console."""
    if previous is None or not _stderr_ok() or getattr(_guard, "busy", False):
        return
    _guard.busy = True
    try:
        previous(*args)
    except Exception:
        pass
    finally:
        _guard.busy = False


def _sys_hook(exc_type: type[BaseException], exc: BaseException,
              tb: TracebackType | None) -> None:
    if getattr(_guard, "busy", False):
        return  # rappelé par le crochet d'avant (qui nous enveloppait) : déjà écrit
    if not issubclass(exc_type, KeyboardInterrupt):
        _write("Erreur non prévue : l'appli s'est arrêtée", exc_type, exc, tb)
    _chain(_prev_sys_hook, exc_type, exc, tb)


def _thread_hook(args: Any) -> None:
    if getattr(_guard, "busy", False):
        return  # même raison que dans _sys_hook
    exc_type = getattr(args, "exc_type", None)
    if isinstance(exc_type, type) and not issubclass(exc_type, SystemExit):
        thread = getattr(args, "thread", None)
        name = getattr(thread, "name", None) or "inconnu"
        _write(f"Erreur non prévue dans la tâche de fond « {name} »", exc_type,
               getattr(args, "exc_value", None), getattr(args, "exc_traceback", None))
    _chain(_prev_thread_hook, args)


def _install_hooks() -> None:
    global _prev_sys_hook, _prev_thread_hook
    if sys.excepthook is not _sys_hook:
        _prev_sys_hook = sys.excepthook
        sys.excepthook = _sys_hook
    if threading.excepthook is not _thread_hook:
        _prev_thread_hook = threading.excepthook
        threading.excepthook = _thread_hook


# ---------------------------------------------------------------- plantages « durs »
CRASH_NAME = "wt_soundboard_plantage.log"
CRASH_KEEP = 20_000  # octets gardés du fichier de plantage (le reste est ancien)
_crash_file: Any = None


def enable_crash_log(base: Path) -> Path | None:
    """Écrit la pile de tous les fils dans ``wt_soundboard_plantage.log`` si le programme meurt
    d'un coup (bibliothèque compilée qui plante : Tk, carte son…), là où le journal normal ne
    voit rien. Sans effet si quelqu'un surveille déjà (``python -X faulthandler``, pytest).
    Ne lève jamais d'erreur ; rend le chemin du fichier, ou None."""
    global _crash_file
    try:
        import faulthandler

        if faulthandler.is_enabled():
            return None
        path = Path(base) / CRASH_NAME
        try:  # le fichier ne grossit pas sans fin : on ne garde que la fin
            if path.stat().st_size > CRASH_KEEP:
                data = path.read_bytes()[-CRASH_KEEP:]
                path.write_bytes(data)
        except OSError:
            pass
        handle = open(path, "a", encoding="utf-8")  # noqa: SIM115 - gardé ouvert exprès
        handle.write(f"\n=== Démarrage {time.strftime('%Y-%m-%d %H:%M:%S')} ===\n")
        handle.flush()
        faulthandler.enable(handle, all_threads=True)
        _crash_file = handle
        return path
    except Exception:  # noqa: BLE001 - dossier protégé… : tant pis, l'appli démarre quand même
        return None


def disable_crash_log() -> None:
    """Arrête la surveillance ouverte par ``enable_crash_log`` (fermeture normale)."""
    global _crash_file
    if _crash_file is None:
        return
    try:
        import faulthandler

        faulthandler.disable()
        _crash_file.close()
    except Exception:  # noqa: BLE001
        pass
    _crash_file = None


def crash_tail(base: Path, n: int = 60) -> str:
    """Dernier plantage noté dans ``wt_soundboard_plantage.log`` (vide s'il n'y en a pas)."""
    try:
        text = (Path(base) / CRASH_NAME).read_text("utf-8", "replace")
    except OSError:
        return ""
    blocks = [b for b in text.split("=== Démarrage") if "Fatal Python error" in b
              or "Current thread" in b or "Thread 0x" in b]
    if not blocks:
        return ""
    lines = ("=== Démarrage" + blocks[-1]).strip().splitlines()[-max(1, int(n)):]
    return _mask_home("\n".join(lines))
