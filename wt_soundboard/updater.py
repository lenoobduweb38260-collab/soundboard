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
import subprocess
import sys
import tempfile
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
# l'exe a perdu de quoi faire des connexions sûres (https) : ce n'est pas la faute d'Internet
BROKEN_HTTPS = ("L'appli est abîmée : elle ne peut plus rien télécharger. Retélécharge-la au "
                "même endroit que la première fois.")
EXE_NAME = "WTSoundboard.exe"
NEW_EXE_NAME = "WTSoundboard-nouveau.exe"
OLD_EXE_NAME = "WTSoundboard-ancien.exe"  # l'ancienne version, gardée le temps du relais
AFTER_UPDATE_ARG = "--apres-mise-a-jour"  # donné à la nouvelle version qu'on relance
SWAP_WAIT_S = 30  # attente (en secondes) de la fermeture de l'appli avant l'échange
SWAP_RENAME_TRIES = 15  # essais de renommage (1 par seconde) si un fichier est tenu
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


_tls_lock = threading.Lock()
_tls: Any = None


def tls_context() -> Any:
    """La connexion sécurisée (contexte TLS) de toute l'appli, préparée une seule fois.

    La préparer lit tous les certificats de Windows (0,1 à 0,16 s de calcul qui bloque les
    autres fils Python) : faite pendant que le son tourne, elle coupait un instant le faux micro.
    L'appli l'appelle donc AVANT d'ouvrir le son (``prepare_network``), puis toutes les
    connexions (synchro des voix, mise à jour) la réutilisent. Les certificats sont vérifiés
    comme d'habitude. Ne pas la modifier après coup : elle est partagée entre les fils.

    ``None`` si l'exe n'a plus de quoi faire une connexion sûre (ssl qui ne se charge pas, DLL
    mise en quarantaine par un antivirus) : l'appli s'ouvre quand même, et une connexion donne
    alors « unknown url type: https », que ``broken_https`` reconnaît (message BROKEN_HTTPS).
    ``ssl`` n'est donc importé qu'ici, jamais en haut du fichier.
    """
    global _tls
    with _tls_lock:
        if _tls is None:
            try:
                import ssl
            except ImportError as exc:
                log.warning("Connexion sûre impossible (ssl ne se charge pas) : %s", exc)
                return None
            context = ssl.create_default_context()
            try:
                context.set_alpn_protocols(["http/1.1"])  # comme urllib le fait de lui-même
            except NotImplementedError:
                pass
            _tls = context
        return _tls


def prepare_network() -> bool:
    """Prépare ``tls_context`` (à appeler avant d'ouvrir le son). Faux si ça rate (sans gravité :
    la première connexion le refera)."""
    try:
        tls_context()
        return True
    except Exception as exc:  # noqa: BLE001 - certificats de Windows illisibles…
        log.warning("Connexion sécurisée non préparée : %s", exc)
        return False


def _open_url(url: str, timeout: float, accept: str = "*/*") -> Any:
    """Ouvre ``url`` (https seulement) ; renvoie la réponse (à fermer par l'appelant)."""
    if not url.lower().startswith("https://"):
        raise ValueError("adresse refusée (pas en https)")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept})
    # un HTTPSHandler donné : sinon build_opener en refait un, avec un contexte TLS neuf.
    # Sans ssl, urllib n'a pas de HTTPSHandler : l'ouverture donne « unknown url type: https ».
    context = tls_context()
    handlers: list[Any] = [_HttpsOnlyRedirect()]
    if context is not None:
        handlers.insert(0, urllib.request.HTTPSHandler(context=context))
    opener = urllib.request.build_opener(*handlers)
    return opener.open(req, timeout=timeout)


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
    if broken_https(exc):
        return BROKEN_HTTPS
    if isinstance(exc, (json.JSONDecodeError, UnicodeDecodeError)):
        # une page web à la place de la réponse : souvent un Wi-Fi public pas encore connecté
        return ("La réponse reçue ne vient pas de GitHub. Si tu es sur un Wi-Fi public "
                "(hôtel, gare…), connecte-toi d'abord dans ton navigateur.")
    if isinstance(exc, ValueError):
        return "GitHub a envoyé une réponse inattendue. Réessaie plus tard."
    if isinstance(exc, (OSError, http.client.HTTPException)):  # coupure, délai, nom introuvable…
        return NO_INTERNET
    return "Ça n'a pas marché pour l'instant. Réessaie plus tard."


def broken_https(exc: BaseException | None) -> bool:
    """« unknown url type: https » : l'exe n'a plus de quoi faire une connexion sûre (ssl
    manquant). Une URLError dont la raison n'est pas une erreur du réseau (OSError), hors
    réponse de GitHub (HTTPError). Une erreur ssl.SSLError (antivirus, heure du PC) est un
    OSError : pas ici."""
    return (isinstance(exc, urllib.error.URLError) and not isinstance(exc, urllib.error.HTTPError)
            and not isinstance(exc.reason, OSError)
            and "unknown url type" in str(exc.reason).lower())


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
    """Vrai si ``url`` mène à une publication du dépôt officiel (https, github.com).
    Ne lève jamais d'erreur (une adresse mal formée est refusée)."""
    try:
        parts = urllib.parse.urlsplit(url if isinstance(url, str) else "")
        if parts.scheme != "https" or (parts.hostname or "").lower() != "github.com":
            return False
        if parts.username or parts.password or parts.port not in (None, 443):
            return False  # .port lève ValueError pour « :abc » ou « :99999 »
        path = urllib.parse.unquote(parts.path)
    except ValueError:
        return False
    if "\\" in path or any(segment in (".", "..") for segment in path.split("/")):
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
    ``base``, et à l'ancienne version ``WTSoundboard-ancien*.exe`` laissée par un
    remplacement réussi (jamais au programme en train de tourner). Renvoie le nombre de
    fichiers supprimés ; ne lève jamais d'erreur et ne fait rien pendant un
    téléchargement. À appeler une fois au démarrage.
    """
    if not _busy.acquire(blocking=False):
        return 0
    removed = 0
    try:
        stem, suffix = Path(NEW_EXE_NAME).stem, Path(NEW_EXE_NAME).suffix
        old_stem = Path(OLD_EXE_NAME).stem
        running = _running_exe()
        leftovers = list(Path(base).glob(f"{stem}*{suffix}.part"))
        leftovers += [old for old in Path(base).glob(f"{old_stem}*{suffix}")
                      if re.fullmatch(rf"{re.escape(old_stem)}(-\d+)?{re.escape(suffix)}",
                                      old.name, re.IGNORECASE)
                      and not _same_file(old, running)]
        for leftover in leftovers:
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
    """Explique au joueur quoi faire du fichier téléchargé (quand l'appli ne peut pas se
    remplacer toute seule, voir ``start_swap``)."""
    return (f"La nouvelle version est prête : « {Path(path).name} », rangée dans le même "
            "dossier que l'appli. Ferme l'appli, puis lance ce nouveau fichier. Tes sons et "
            "tes réglages sont gardés. Ferme toujours l'appli avant de renommer ou de "
            "déplacer le fichier. Quand tout marche, tu peux supprimer l'ancien fichier.")


SWAP_QUESTION = ("La nouvelle version est prête. Je redémarre l'appli dessus ? Ça prend "
                 "quelques secondes. Tes sons et tes réglages sont gardés.")


# ------------------------------------------------------------------ remplacement de l'exe
#
# Un exe PyInstaller « un seul fichier » relit son propre fichier tant qu'il tourne : on ne
# peut ni le remplacer, ni le renommer sans risque pendant qu'il tourne (il s'arrête net au
# premier module chargé ensuite). Donc l'appli écrit ce petit script juste avant de se
# fermer : il attend qu'elle soit fermée (ses DEUX programmes : le lanceur et Python),
# renomme l'ancienne en WTSoundboard-ancien.exe, met la nouvelle à sa place (même nom,
# même dossier : le raccourci du joueur et config.json d'une 2.0.0 restent bons), et la
# relance. Si un renommage échoue, l'ancienne est remise et relancée.
# Les chemins passent par des variables d'environnement (WTSB_*) : le fichier reste en
# ASCII (cmd lit un .cmd dans la page de code de la console, pas en UTF-8), et un « % », un
# « & » ou un accent dans un chemin ne sont pas interprétés.
_SWAP_SCRIPT = r"""@echo off
rem Mise a jour de WT Soundboard : remplace l'appli par sa nouvelle version, puis s'efface.
rem Sans expansion retardee : un "!" dans un chemin reste un "!" (meme si elle est activee
rem pour tout le PC dans le registre).
setlocal EnableExtensions DisableDelayedExpansion
set "SYS=%SystemRoot%\System32"
set /a n=0
:attente
set "encore="
for %%p in (%WTSB_PIDS%) do call :vivant %%p
if not defined encore goto ancien
set /a n+=1
if %n% geq %WTSB_WAIT% goto ancien
"%SYS%\PING.EXE" -n 2 127.0.0.1 >nul 2>&1
goto attente
:vivant
"%SYS%\tasklist.exe" /fi "PID eq %1" /nh 2>nul | "%SYS%\find.exe" "%1" >nul 2>&1 && set "encore=1"
exit /b 0
:ancien
set /a n=0
:essai_ancien
move /y "%WTSB_OLD%" "%WTSB_BACKUP%" >nul 2>&1 && goto nouveau
set /a n+=1
if %n% geq %WTSB_TRIES% goto relancer
"%SYS%\PING.EXE" -n 2 127.0.0.1 >nul 2>&1
goto essai_ancien
:nouveau
set /a n=0
:essai_nouveau
move /y "%WTSB_NEW%" "%WTSB_OLD%" >nul 2>&1 && goto lancer
set /a n+=1
if %n% geq %WTSB_TRIES% goto retour
"%SYS%\PING.EXE" -n 2 127.0.0.1 >nul 2>&1
goto essai_nouveau
:retour
move /y "%WTSB_BACKUP%" "%WTSB_OLD%" >nul 2>&1
:relancer
if exist "%WTSB_OLD%" goto relancer_ancien
start "" "%WTSB_BACKUP%"
goto fin
:relancer_ancien
start "" "%WTSB_OLD%"
goto fin
:lancer
start "" "%WTSB_OLD%" %WTSB_ARGS%
:fin
(goto) 2>nul & del "%~f0"
"""
_CREATE_NEW_PROCESS_GROUP = 0x00000200
_CREATE_BREAKAWAY_FROM_JOB = 0x01000000
_CREATE_NO_WINDOW = 0x08000000


def can_swap() -> bool:
    """Vrai si l'appli peut se remplacer toute seule par sa nouvelle version (exe Windows).
    Sinon (code source, autre système) : ``install_hint``."""
    return sys.platform == "win32" and bool(getattr(sys, "frozen", False))


def start_swap(new_exe: Path, *, running: Path | None = None,
               wait_pids: Iterable[int] | None = None,
               args: Iterable[str] = (AFTER_UPDATE_ARG,),
               popen: Callable[..., Any] | None = None) -> Path:
    """Lance le remplacement de l'appli par ``new_exe`` ; l'appelant DOIT se fermer juste
    après (le script attend sa fermeture, ``SWAP_WAIT_S`` secondes au plus).

    ``running`` : l'exe à remplacer (celui qui tourne) ; ``wait_pids`` : les programmes à
    attendre (par défaut ce programme et son lanceur PyInstaller) ; ``args`` : donnés à la
    nouvelle version ; ``popen`` : remplaçable pour les tests. Renvoie le chemin du script.
    Seule erreur possible : ``UpdateError`` (rien n'a été changé ; ``install_hint`` reste
    valable).
    """
    manual = UpdateError(_swap_refused(new_exe))
    try:
        new = Path(new_exe)
        old = Path(running) if running is not None else _running_exe()
        if old is None or not old.is_file() or not new.is_file() or _same_file(new, old):
            raise ValueError("fichiers introuvables")
        if not os.path.samefile(new.parent, old.parent):
            raise ValueError("pas dans le même dossier")  # config.json d'une 2.0.0 est là
        with open(new, "rb") as src:
            if src.read(2) != b"MZ":
                raise ValueError("ce n'est pas un programme Windows")
        backup = old.with_name(OLD_EXE_NAME)
        if _same_file(backup, old) or _same_file(backup, new):
            backup = old.with_name(f"{Path(OLD_EXE_NAME).stem}-2{Path(OLD_EXE_NAME).suffix}")
        with contextlib.suppress(OSError):
            backup.unlink()  # reste d'une fois précédente
        pids = [int(p) for p in (wait_pids if wait_pids is not None else _own_pids(old))]
        script = Path(tempfile.gettempdir()) / f"WTSoundboard-maj-{os.getpid()}.cmd"
        script.write_bytes(_SWAP_SCRIPT.replace("\r\n", "\n").replace("\n", "\r\n")
                           .encode("ascii"))
    except Exception as exc:
        log.warning("Remplacement automatique impossible : %s: %s", exc.__class__.__name__, exc)
        raise manual from exc
    env = _child_env()
    env.update(WTSB_OLD=str(old), WTSB_NEW=str(new), WTSB_BACKUP=str(backup),
               WTSB_PIDS=" ".join(str(p) for p in pids if p > 0),
               WTSB_WAIT=str(int(SWAP_WAIT_S)), WTSB_TRIES=str(int(SWAP_RENAME_TRIES)),
               WTSB_ARGS=subprocess.list2cmdline(list(args)))
    comspec = Path(os.environ.get("SystemRoot") or r"C:\Windows") / "System32" / "cmd.exe"
    # /s et les guillemets doublés : cmd garde le chemin du script entier, espaces compris
    command = f'"{comspec}" /d /s /c ""{script}""'
    start = popen if popen is not None else subprocess.Popen
    flags = _CREATE_NO_WINDOW | _CREATE_NEW_PROCESS_GROUP
    last: BaseException | None = None
    # d'abord hors du « job » du lanceur (sinon il pourrait emporter le script en se fermant)
    for extra in (_CREATE_BREAKAWAY_FROM_JOB, 0):
        try:
            start(command, executable=str(comspec), cwd=str(old.parent), env=env,
                  creationflags=flags | extra, stdin=subprocess.DEVNULL,
                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
            log.info("Remplacement lancé : %s -> %s (ancienne gardée sous %s)",
                     new.name, old.name, backup.name)
            return script
        except OSError as exc:
            last = exc
    with contextlib.suppress(OSError):
        script.unlink()
    log.warning("Remplacement automatique impossible : %s: %s",
                last.__class__.__name__ if last else "?", last)
    raise manual from last


def _swap_refused(new_exe: Any) -> str:
    try:
        name = Path(new_exe).name
    except TypeError:
        name = NEW_EXE_NAME
    return (f"Je n'ai pas pu redémarrer l'appli toute seule. Ferme-la, puis lance "
            f"« {name} ». Tes sons et tes réglages sont gardés.")


def _own_pids(exe: Path) -> list[int]:
    """Ce programme, et son lanceur quand c'est le même exe (PyInstaller « un seul
    fichier » : un programme qui déballe, un autre qui fait tourner l'appli)."""
    pids = [os.getpid()]
    try:
        import psutil  # dans requirements.txt ; sans lui, on attend seulement ce programme

        parent = psutil.Process(os.getppid())
        if _same_file(Path(parent.exe()), exe):
            pids.append(parent.pid)
    except Exception:
        pass
    return pids


def _child_env() -> dict[str, str]:
    """Environnement pour la nouvelle version : sans ce que PyInstaller a posé pour CE
    programme (sinon la nouvelle croirait être le second programme de l'ancienne)."""
    env = dict(os.environ)
    meipass = str(getattr(sys, "_MEIPASS", "") or "")
    for key in list(env):
        value = env[key]
        if key.upper().startswith(("_PYI_", "_MEIPASS")):
            del env[key]
        elif meipass and key.upper() != "PATH" and value.lower().startswith(meipass.lower()):
            del env[key]  # TCL_LIBRARY, TK_LIBRARY… : dans le dossier déballé de l'ancienne
    if meipass and "PATH" in {k.upper() for k in env}:
        for key in [k for k in env if k.upper() == "PATH"]:
            env[key] = os.pathsep.join(part for part in env[key].split(os.pathsep)
                                       if not part.lower().startswith(meipass.lower()))
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"  # PyInstaller ≥ 6.9 : « programme neuf »
    return env
