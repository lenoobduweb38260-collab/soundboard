"""Mise à jour de l'appli : savoir s'il existe une version plus récente, la télécharger.

La CI publie l'exe dans la « release » GitHub ``latest`` et écrit ``_build.py``
(``BUILD_SHA``, ``BUILD_DATE``) dans le paquet. On compare les deux. Le nouvel exe est
rangé À CÔTÉ de l'exe en cours (``WTSoundboard-nouveau.exe``) : on ne remplace jamais
le programme qui tourne.

La mise à jour vient TOUJOURS du dépôt officiel ``UPDATE_REPO``, quel que soit le dépôt
passé par l'appelant : le réglage « Adresse du projet GitHub » ne sert qu'aux sons. Sinon,
mettre le dépôt d'un copain ferait télécharger et lancer SON programme (ou couperait les
mises à jour en silence, s'il n'a pas de publication).
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import http.client
import json
import logging
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

log = logging.getLogger(__name__)

UPDATE_REPO = "lenoobduweb38260-collab/soundboard"  # le seul dépôt d'où vient l'appli
API = "https://api.github.com"
SITE = "https://github.com"
USER_AGENT = "wt-soundboard-auto"  # le même que sync.py
TAG = "latest"
EXE_NAME = "WTSoundboard.exe"
NEW_EXE_NAME = "WTSoundboard-nouveau.exe"
MAX_API_BYTES = 2_000_000  # une réponse de l'API plus grosse que ça n'est pas normale
MAX_NOTES = 2000
CHUNK = 64 * 1024
# un antivirus peut tenir le fichier tout juste écrit plusieurs secondes : on réessaie
# pendant ~15 s en tout (attentes de 0,25 s, 0,5 s, 1 s, puis 2 s)
REPLACE_TRIES = 10
REPLACE_WAIT = 0.25  # première attente (doublée à chaque essai)
REPLACE_MAX_WAIT = 2.0
# nouvel exe complet et vérifié, mais pas encore renommé (antivirus) : gardé sous ce nom,
# que cleanup() ne touche pas, et réutilisé au clic suivant sans retélécharger
KEPT_SUFFIX = ".verifie"

_BAD_DEST = ("Impossible de ranger la nouvelle version dans ce dossier. Mets l'appli dans un "
             "dossier simple (par exemple sur le Bureau), puis réessaie.")
_CHANGED = ("La version en ligne n'est plus celle qui était annoncée (une plus récente vient "
            "peut-être de sortir). Relance la recherche de mise à jour, puis réessaie.")
_CUT = ("Le téléchargement s'est arrêté avant la fin. Vérifie ta connexion Internet et "
        "réessaie.")
_HELD = "Ton antivirus (ou un autre programme) vérifie encore la nouvelle version."
_HELD_KEPT = (_HELD + " Attends une minute, puis clique de nouveau sur « Télécharger » : "
              "elle ne sera pas retéléchargée.")
_HELD_LOST = _HELD + " Attends une minute, puis réessaie."

_REPO_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+")
_SHA_RE = re.compile(r"[0-9a-f]{7,40}")
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_busy = threading.Lock()  # un seul téléchargement à la fois

# Pourquoi la dernière vérification n'a pas répondu (phrase pour le joueur ; vide si elle a
# répondu). ``check`` garde sa promesse « None = je ne sais pas » ; l'interface montre ceci.
last_error: str = ""

NO_INTERNET = "Impossible de joindre GitHub (pas d'internet ?). Réessaie plus tard."
TOO_MANY = "GitHub reçoit trop de demandes pour l'instant. Réessaie dans une heure."


class UpdateError(Exception):
    """Téléchargement raté ; le message est une phrase en français à montrer telle quelle."""


class _DiskError(Exception):
    """Erreur d'écriture sur le disque (à ne pas confondre avec une coupure réseau)."""


class _HeldError(Exception):
    """Le fichier complet et vérifié n'a pas pu prendre son nom : il est tenu (antivirus)."""


@contextlib.contextmanager
def _disk() -> Iterator[None]:
    """Marque les erreurs du bloc comme venant du disque, pas du réseau."""
    try:
        yield
    except OSError as exc:
        raise _DiskError(str(exc)) from exc


@dataclass(frozen=True)
class UpdateInfo:
    available: bool  # une version plus récente que la tienne existe
    url: str  # lien direct vers le nouvel exe
    date: str  # date de publication, « JJ/MM/AAAA » (vide si inconnue)
    notes: str  # texte de la publication
    size: int = 0  # taille attendue de l'exe en octets (0 = inconnue)
    sha256: str = ""  # empreinte attendue de l'exe (vide = inconnue)


# ------------------------------------------------------------------ version en cours

def current_build() -> dict[str, str]:
    """Version de l'appli : ``{"sha": ..., "date": ...}`` (``sha == "dev"`` hors CI)."""
    try:
        from wt_soundboard import _build  # écrit par la CI ; absent en développement
        sha = str(getattr(_build, "BUILD_SHA", "") or "").strip()
        date = str(getattr(_build, "BUILD_DATE", "") or "").strip()
    except Exception:  # fichier absent ou abîmé
        return {"sha": "dev", "date": ""}
    return {"sha": sha or "dev", "date": date if sha else ""}


# ------------------------------------------------------------------ réseau

class _HttpsOnlyRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse les redirections vers autre chose que du https."""

    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any,
                         newurl: str) -> Any:
        if not newurl.lower().startswith("https://"):
            raise urllib.error.HTTPError(newurl, code, "redirection refusée (pas en https)",
                                         headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open_url(url: str, timeout: float, accept: str = "*/*") -> Any:
    """Ouvre ``url`` (https seulement) ; renvoie la réponse (à fermer par l'appelant)."""
    if not url.lower().startswith("https://"):
        raise ValueError("adresse refusée (pas en https)")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
    return urllib.request.build_opener(_HttpsOnlyRedirect()).open(req, timeout=timeout)


def _get(url: str, timeout: float = 8) -> bytes:
    with _open_url(url, timeout, "application/vnd.github+json") as resp:
        data: bytes = resp.read(MAX_API_BYTES + 1)
    if len(data) > MAX_API_BYTES:
        raise ValueError("réponse trop grosse")
    return data


# ------------------------------------------------------------------ vérification

def check(repo: Any = None, fetch: Callable[[str], bytes] | None = None,
          timeout: float = 8) -> UpdateInfo | None:
    """Regarde s'il existe une version plus récente de l'appli sur GitHub.

    ``repo`` est ignoré (gardé pour les anciens appels) : on demande toujours au dépôt
    officiel ``UPDATE_REPO``. Renvoie ``None`` si on ne peut pas savoir (pas d'Internet,
    GitHub trop sollicité, réponse inattendue…) ; ne lève jamais d'erreur.
    ``fetch(url) -> bytes`` est remplaçable pour les tests, comme dans ``sync.py``.
    """
    if isinstance(repo, str) and repo.strip().lower() != UPDATE_REPO.lower():
        log.info("Mise à jour : le dépôt « %s » est ignoré, elle vient toujours de %s",
                 repo.strip()[:100], UPDATE_REPO)
    global last_error
    try:
        info = _check(UPDATE_REPO, fetch, timeout)
    except Exception as exc:
        log.info("Vérification de mise à jour impossible : %s: %s",
                 exc.__class__.__name__, exc)
        last_error = _check_problem(exc)
        return None
    last_error = ""
    return info


def network_problem(exc: BaseException) -> str:
    """Phrase simple pour une demande à GitHub qui n'a pas abouti (le détail va au journal).

    Ne parle d'Internet que quand c'est vraiment la connexion : la limite de GitHub, un
    Wi-Fi d'hôtel qui demande de se connecter ou un serveur en panne ont leur phrase.
    """
    if isinstance(exc, urllib.error.HTTPError):
        if exc.code == 429 or (exc.code == 403 and _rate_limited(exc)):
            return TOO_MANY
        if exc.code == 403:
            return "GitHub refuse de répondre pour l'instant. Réessaie plus tard."
        if exc.code == 404:
            return "Cette page n'existe pas (ou plus) sur GitHub."
        if exc.code >= 500:
            return "GitHub a un souci en ce moment. Réessaie plus tard."
        return f"GitHub a répondu par une erreur ({exc.code}). Réessaie plus tard."
    if isinstance(exc, (json.JSONDecodeError, UnicodeDecodeError)):
        # une page web à la place de la réponse : souvent un Wi-Fi public pas encore connecté
        return ("La réponse reçue ne vient pas de GitHub. Si tu es sur un Wi-Fi public "
                "(hôtel, gare…), connecte-toi d'abord dans ton navigateur.")
    if isinstance(exc, ValueError):
        return "GitHub a envoyé une réponse inattendue. Réessaie plus tard."
    if isinstance(exc, (OSError, http.client.HTTPException)):  # coupure, délai, nom introuvable…
        return NO_INTERNET
    return "Ça n'a pas marché pour l'instant. Réessaie plus tard."


def _rate_limited(exc: urllib.error.HTTPError) -> bool:
    """Un 403 de GitHub n'est la limite de demandes que si le compteur restant est à 0."""
    try:
        remaining = exc.headers.get("X-RateLimit-Remaining") if exc.headers else None
    except Exception:
        remaining = None
    if remaining is not None:
        return str(remaining).strip() == "0"
    return "rate limit" in str(getattr(exc, "msg", "") or exc).lower()


def _check_problem(exc: BaseException) -> str:
    if isinstance(exc, urllib.error.HTTPError) and exc.code == 404:
        # le dépôt est fixe : sans page « latest », une publication est en cours
        return ("La dernière version n'est pas en ligne pour l'instant. "
                "Réessaie dans quelques minutes.")
    return network_problem(exc)


def _check(repo: str, fetch: Callable[[str], bytes] | None, timeout: float) -> UpdateInfo:
    repo = repo.strip()
    if not _REPO_RE.fullmatch(repo) or repo.split("/")[1] in (".", ".."):
        raise ValueError(f"nom de dépôt invalide : {repo!r}")
    get = fetch if fetch is not None else (lambda url: _get(url, timeout))
    data = json.loads(get(f"{API}/repos/{repo}/releases/tags/{TAG}"))
    if not isinstance(data, dict):
        raise ValueError("réponse inattendue (pas un objet)")
    target = data.get("target_commitish")
    if not isinstance(target, str) or not _SHA_RE.fullmatch(target.strip().lower()):
        raise ValueError("réponse inattendue (version publiée illisible)")
    target = target.strip().lower()

    published = data.get("published_at") or data.get("created_at")
    published = published if isinstance(published, str) else ""
    notes = data.get("body")
    notes = notes.strip()[:MAX_NOTES] if isinstance(notes, str) else ""

    size, sha256, has_exe = 0, "", True
    assets = data.get("assets")
    if isinstance(assets, list):
        exe = next((a for a in assets if isinstance(a, dict) and a.get("name") == EXE_NAME),
                   None)
        has_exe = exe is not None and exe.get("state", "uploaded") == "uploaded"
        if exe is not None:
            raw_size = exe.get("size")
            if isinstance(raw_size, int) and not isinstance(raw_size, bool) and raw_size > 0:
                size = raw_size
            digest = exe.get("digest")
            if isinstance(digest, str) and digest.lower().startswith("sha256:"):
                hexa = digest[7:].strip().lower()
                sha256 = hexa if _SHA256_RE.fullmatch(hexa) else ""

    build = current_build()
    mine = build["sha"].lower()
    if not _SHA_RE.fullmatch(mine):
        available = False  # version de développement : on ne peut pas comparer
    elif mine.startswith(target) or target.startswith(mine):
        available = False  # déjà à jour
    elif not has_exe:
        available = False  # publication en cours : l'exe n'est pas encore en ligne
    else:
        mine_dt, theirs_dt = _parse_date(build["date"]), _parse_date(published)
        # une publication plus vieille que notre exe n'est pas une mise à jour
        available = not (mine_dt and theirs_dt and theirs_dt < mine_dt)
    return UpdateInfo(available=available, url=download_url(repo), date=_fr_date(published),
                      notes=notes, size=size, sha256=sha256)


def download_url(repo: str = UPDATE_REPO) -> str:
    """Lien direct vers le dernier exe publié."""
    return f"{SITE}/{repo}/releases/latest/download/{EXE_NAME}"


def _official(url: Any) -> bool:
    """Vrai si ``url`` mène à une publication du dépôt officiel (https, github.com)."""
    parts = urllib.parse.urlsplit(url if isinstance(url, str) else "")
    if parts.scheme != "https" or (parts.hostname or "").lower() != "github.com":
        return False
    if parts.username or parts.password or parts.port not in (None, 443):
        return False
    path = urllib.parse.unquote(parts.path)
    if "/../" in path or "/./" in path or "\\" in path:
        return False
    return path.lower().startswith(f"/{UPDATE_REPO.lower()}/releases/")


def _parse_date(text: str) -> datetime | None:
    try:
        moment = datetime.fromisoformat(text.strip())
    except (ValueError, AttributeError):
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _fr_date(text: str) -> str:
    moment = _parse_date(text)
    if moment is None:
        return ""
    try:
        moment = moment.astimezone()  # heure du PC
    except (OSError, OverflowError, ValueError):
        pass
    return moment.strftime("%d/%m/%Y")


# ------------------------------------------------------------------ téléchargement

def new_exe_path(base: Path) -> Path:
    """Où ranger le nouvel exe : ``WTSoundboard-nouveau.exe`` dans le dossier de l'appli.

    Seule erreur possible : ``UpdateError`` (dossier inutilisable).
    """
    try:
        return _safe_dest(Path(base) / NEW_EXE_NAME)
    except UpdateError:
        raise
    except Exception as exc:
        raise UpdateError(_BAD_DEST) from exc


def cleanup(base: Path) -> int:
    """Supprime les restes d'un téléchargement interrompu (appli fermée en plein milieu).

    Ne touche qu'aux fichiers ``WTSoundboard-nouveau*.exe.part`` posés directement dans
    ``base``. Renvoie le nombre de fichiers supprimés ; ne lève jamais d'erreur et ne fait
    rien pendant un téléchargement. À appeler une fois au démarrage.
    """
    if not _busy.acquire(blocking=False):
        return 0
    removed = 0
    try:
        stem, suffix = Path(NEW_EXE_NAME).stem, Path(NEW_EXE_NAME).suffix
        for leftover in Path(base).glob(f"{stem}*{suffix}.part"):
            try:
                if leftover.is_file():
                    leftover.unlink()
                    removed += 1
            except OSError:  # tenu par une autre fenêtre de l'appli : on le laisse
                pass
    except Exception as exc:
        log.info("Nettoyage des restes de téléchargement impossible : %s: %s",
                 exc.__class__.__name__, exc)
    finally:
        _busy.release()
    if removed:
        log.info("Restes d'un téléchargement interrompu supprimés : %d fichier(s)", removed)
    return removed


def download(url: str, dest: Path,
             progress: Callable[[int, int], Any] | None = None,
             fetch: Callable[[str], bytes] | None = None, *,
             expected_size: int = 0, expected_sha256: str = "",
             timeout: float = 30) -> Path:
    """Télécharge le nouvel exe dans ``dest`` et renvoie le chemin réellement écrit.

    - écrit d'abord ``<dest>.part`` puis renomme : jamais de fichier à moitié écrit ;
    - si ``dest`` est un dossier, ou l'exe en train de tourner, le fichier est rangé à
      côté sous le nom ``WTSoundboard-nouveau.exe`` (on ne remplace jamais l'exe en cours) ;
    - ``progress(octets_reçus, total)`` (total = 0 si inconnu) ; s'il renvoie ``False``,
      le téléchargement est annulé ;
    - ``expected_size`` / ``expected_sha256`` (voir ``UpdateInfo``) : vérifiés si donnés ;
      si le serveur annonce déjà une autre taille, on s'arrête avant de télécharger ;
    - en cas de problème : ``UpdateError`` (et rien d'autre) avec une phrase en français,
      rien n'est laissé sur le disque et un ancien fichier ``dest`` n'est pas touché ;
      seule exception : un fichier complet et vérifié (empreinte connue) que l'antivirus
      tient encore est gardé (``<dest>.verifie`` ou ``.part``) pour le clic suivant ;
    - si ``dest`` (ou ce fichier gardé) est déjà exactement l'exe annoncé (taille et
      empreinte), il n'est pas retéléchargé ;
    - ``url`` doit mener au dépôt officiel ``UPDATE_REPO`` : toute autre adresse est
      refusée, même sur GitHub.
    """
    if not _official(url):
        raise UpdateError("Adresse de téléchargement refusée (ce n'est pas celle de l'appli).")
    try:
        dest = _safe_dest(Path(dest))
        part = dest.with_name(dest.name + ".part")
    except UpdateError:
        raise
    except Exception as exc:  # nom trop long, caractère interdit, mauvais type…
        log.warning("Dossier d'arrivée inutilisable : %s: %s", exc.__class__.__name__, exc)
        raise UpdateError(_BAD_DEST) from exc
    if not _busy.acquire(blocking=False):
        raise UpdateError("Un téléchargement est déjà en cours.")
    progress = _safe_progress(progress)
    keep_part = False
    sha_known = bool(_SHA256_RE.fullmatch(str(expected_sha256 or "").strip().lower()))
    try:
        with _disk():
            dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            ready = _already_there(dest, part, expected_size, expected_sha256)
        except _HeldError:
            keep_part = True  # le fichier vérifié reste là pour le prochain clic
            raise
        if ready is not None:
            return ready
        if fetch is not None:
            data = fetch(url)
            if not isinstance(data, (bytes, bytearray)):
                raise TypeError("fetch doit renvoyer des octets")
            chunks = (bytes(data[i:i + CHUNK]) for i in range(0, len(data), CHUNK))
            _save(chunks, len(data), part, progress, expected_size, expected_sha256)
        else:
            with _open_url(url, timeout, "application/octet-stream") as resp:
                try:
                    total = max(0, int(resp.headers.get("Content-Length") or 0))
                except (TypeError, ValueError):
                    total = 0
                chunks = iter(lambda: resp.read(CHUNK), b"")
                _save(chunks, total, part, progress, expected_size, expected_sha256)
        try:
            _replace(part, dest)
        except PermissionError as exc:
            # fichier complet et vérifié, mais tenu : on le garde pour ne pas tout
            # retélécharger (seulement si son empreinte permet de le revérifier)
            keep_part = sha_known and _keep(part, dest)
            raise _HeldError(str(exc)) from exc
        except OSError as exc:
            raise _DiskError(str(exc)) from exc
        log.info("Nouvelle version téléchargée : %s", dest.name)
        return dest
    except UpdateError as exc:
        log.warning("Téléchargement de la mise à jour raté : %s", exc)
        raise
    except _HeldError as exc:
        log.warning("Téléchargement de la mise à jour : fichier fini mais tenu par un autre "
                    "programme (%s)%s", exc.__cause__ or exc,
                    " ; gardé pour le prochain essai" if keep_part else "")
        raise UpdateError(_HELD_KEPT if keep_part else _HELD_LOST) from exc.__cause__
    except Exception as exc:
        # l'erreur d'origine, sans l'emballage qui dit seulement « ça vient du disque »
        cause = exc.__cause__ if isinstance(exc, _DiskError) and exc.__cause__ else exc
        log.warning("Téléchargement de la mise à jour raté : %s: %s",
                    cause.__class__.__name__, cause)
        raise UpdateError(_explain(exc, dest)) from cause
    finally:
        if not keep_part:
            try:
                part.unlink(missing_ok=True)
            except OSError:
                pass
        _busy.release()


def _kept_path(dest: Path) -> Path:
    return dest.with_name(dest.name + KEPT_SUFFIX)


def _keep(part: Path, dest: Path) -> bool:
    """Met de côté le fichier vérifié (nom que cleanup() ne touche pas). Vrai s'il reste."""
    try:
        part.replace(_kept_path(dest))
        return True
    except OSError:
        # tenu aussi pour ce renommage : il reste sous son nom « .part », réutilisable
        # tant que l'appli est ouverte (cleanup() l'efface au démarrage suivant)
        return part.exists()


def _matches(file: Path, expected_size: int, expected_sha256: str) -> bool:
    """Vrai si ``file`` est exactement l'exe annoncé (taille et empreinte)."""
    try:
        size = file.stat().st_size
        if not file.is_file() or (expected_size and size != expected_size):
            return False
        digest = hashlib.sha256()
        with open(file, "rb") as src:
            if src.read(2) != b"MZ":
                return False
            src.seek(0)
            for block in iter(lambda: src.read(1024 * 1024), b""):
                digest.update(block)
        return digest.hexdigest() == expected_sha256
    except OSError:
        return False


def _already_there(dest: Path, part: Path, expected_size: Any,
                   expected_sha256: Any) -> Path | None:
    """Le nouvel exe est-il déjà sur le disque (téléchargé avant) ? Alors pas besoin de
    retélécharger. Sans empreinte connue, on ne peut pas le savoir : ``None``."""
    sha = str(expected_sha256 or "").strip().lower()
    if not _SHA256_RE.fullmatch(sha):
        return None
    try:
        size = max(0, int(expected_size or 0))
    except (TypeError, ValueError):
        size = 0
    if _matches(dest, size, sha):
        log.info("Nouvelle version déjà téléchargée : %s", dest.name)
        return dest
    for kept in (_kept_path(dest), part):
        if not kept.exists():
            continue
        if not _matches(kept, size, sha):
            with contextlib.suppress(OSError):
                kept.unlink()  # reste d'une autre version : inutile
            continue
        try:
            _replace(kept, dest)
        except PermissionError as exc:
            raise _HeldError(str(exc)) from exc
        except OSError as exc:
            raise _DiskError(str(exc)) from exc
        log.info("Nouvelle version déjà téléchargée, reprise sans retélécharger : %s",
                 dest.name)
        return dest
    return None


def _save(chunks: Iterable[bytes], total: int, part: Path,
          progress: Callable[[int, int], Any],
          expected_size: int, expected_sha256: str) -> None:
    """Écrit les morceaux dans ``part`` puis vérifie que le fichier est complet et sain."""
    try:
        expected_size = max(0, int(expected_size or 0))
    except (TypeError, ValueError):
        expected_size = 0  # taille annoncée illisible : on fait sans
    if expected_size and total and total != expected_size:
        # le serveur propose déjà un autre fichier que celui vu par check() (nouvelle
        # publication) : on le dit tout de suite, sans télécharger pour rien
        raise UpdateError(_CHANGED)
    digest = hashlib.sha256()
    done = 0
    head = b""
    with _disk():
        out = open(part, "wb")
    with out:
        for chunk in chunks:  # la lecture : une erreur ici vient du réseau
            if not chunk:
                continue
            with _disk():
                out.write(chunk)
            digest.update(chunk)
            if len(head) < 2:
                head = (head + chunk[:2])[:2]
            done += len(chunk)
            if progress(done, total) is False:
                raise UpdateError("Téléchargement annulé.")
        with _disk():
            out.flush()
            os.fsync(out.fileno())
    if done == 0 or (total and done != total):
        raise UpdateError(_CUT)
    if head != b"MZ":  # tout programme Windows commence par ces deux lettres
        raise UpdateError("Le fichier reçu n'est pas l'appli (la connexion a renvoyé autre "
                          "chose). Réessaie plus tard.")
    if expected_size and done != expected_size:
        # ici le serveur n'avait pas dit la taille : s'il en manque, c'est une coupure ;
        # s'il y en a trop, ce n'est plus le fichier que check() avait vu
        raise UpdateError(_CUT if done < expected_size else _CHANGED)
    expected_sha256 = str(expected_sha256 or "").strip().lower()
    if expected_sha256 and digest.hexdigest() != expected_sha256:
        raise UpdateError(_CHANGED)


def _replace(part: Path, dest: Path) -> None:
    """Renomme le fichier fini ; réessaie ~15 s s'il est tenu par un autre programme
    (antivirus qui l'examine : WinError 32 ou 5, qui donnent tous deux PermissionError)."""
    wait = REPLACE_WAIT
    for attempt in range(1, REPLACE_TRIES + 1):
        try:
            part.replace(dest)
            return
        except PermissionError:
            if attempt >= REPLACE_TRIES:
                raise
            time.sleep(max(0.0, min(wait, REPLACE_MAX_WAIT)))
            wait *= 2


def _safe_progress(progress: Callable[[int, int], Any] | None) -> Callable[[int, int], Any]:
    """Une erreur de l'interface ne casse pas le téléchargement (notée une fois au journal)."""
    if progress is None:
        return lambda done, total: None
    warned = False

    def call(done: int, total: int) -> Any:
        nonlocal warned
        try:
            return progress(done, total)
        except Exception:
            if not warned:
                warned = True
                log.warning("Erreur dans l'affichage de l'avancement (le téléchargement "
                            "continue)", exc_info=True)
            return None

    return call


def _running_exe() -> Path | None:
    try:
        return Path(sys.executable).resolve() if sys.executable else None
    except OSError:
        return None


def _same_file(a: Path, b: Path | None) -> bool:
    if b is None:
        return False
    try:
        if a.exists() and b.exists():
            return os.path.samefile(a, b)
        return os.path.normcase(str(a.resolve())) == os.path.normcase(str(b))
    except OSError:
        return os.path.normcase(str(a)) == os.path.normcase(str(b))


def _safe_dest(dest: Path) -> Path:
    """Chemin d'arrivée qui n'est ni un dossier ni le programme en train de tourner."""
    if "\0" in str(dest):
        raise ValueError("caractère interdit dans le chemin")
    if dest.is_dir():
        dest = dest / NEW_EXE_NAME
    running = _running_exe()
    if not _same_file(dest, running):
        return dest
    stem, suffix = Path(NEW_EXE_NAME).stem, Path(NEW_EXE_NAME).suffix
    for i in range(1, 100):
        candidate = dest.with_name(NEW_EXE_NAME if i == 1 else f"{stem}-{i}{suffix}")
        if not _same_file(candidate, running):
            return candidate
    raise UpdateError("Impossible de trouver où ranger la nouvelle version.")


def _explain(exc: BaseException, dest: Path) -> str:
    """Phrase simple pour le joueur, d'après l'erreur technique."""
    if isinstance(exc, _DiskError):
        cause = exc.__cause__
        if isinstance(cause, OSError) and cause.errno == errno.ENOSPC:
            return "Il n'y a plus assez de place sur le disque pour la nouvelle version."
        if isinstance(cause, PermissionError):
            # refusé dès l'écriture : le dossier est protégé (le cas « fichier tenu par
            # l'antivirus », au renommage final, a sa propre phrase : _HELD)
            return (f"Impossible d'écrire dans le dossier « {dest.parent} ». Mets "
                    f"{EXE_NAME} sur ton Bureau ou dans Documents, puis réessaie.")
        return f"Impossible d'enregistrer la nouvelle version dans « {dest.parent} »."
    if isinstance(exc, urllib.error.HTTPError):
        if exc.code in (403, 429):
            return TOO_MANY
        if exc.code == 404:
            return ("La nouvelle version n'est pas encore en ligne. "
                    "Réessaie dans quelques minutes.")
        return (f"Le site de téléchargement a répondu par une erreur ({exc.code}). "
                "Réessaie plus tard.")
    # toute autre erreur du système vient du réseau (les erreurs du disque sont des
    # _DiskError) : coupure, pare-feu, nom introuvable, erreur de chiffrement…
    if isinstance(exc, (OSError, http.client.HTTPException)):
        return "Le téléchargement a été coupé. Vérifie ta connexion Internet et réessaie."
    return "Le téléchargement n'a pas marché. Réessaie plus tard."


# ------------------------------------------------------------------ textes pour l'interface

def progress_text(done: int, total: int = 0) -> str:
    """« 12,3 Mo sur 45,0 Mo (27 %) » : pour afficher l'avancement."""
    def mo(n: int) -> str:
        return f"{max(0, n) / 1_000_000:.1f}".replace(".", ",") + " Mo"
    if total > 0:
        pct = min(100, max(0, round(100 * done / total)))
        return f"{mo(done)} sur {mo(total)} ({pct} %)"
    return mo(done)


def install_hint(path: Path) -> str:
    """Explique au joueur quoi faire du fichier téléchargé."""
    return (f"La nouvelle version est prête : « {Path(path).name} », rangée dans le même "
            "dossier que l'appli. Ferme l'appli, puis lance ce nouveau fichier. Tes sons et "
            "tes réglages sont gardés. Ferme toujours l'appli avant de renommer ou de "
            "déplacer le fichier. Quand tout marche, tu peux supprimer l'ancien fichier.")
