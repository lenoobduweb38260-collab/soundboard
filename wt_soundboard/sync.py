"""Téléchargement automatique des sons depuis le dépôt GitHub.

Les sons déposés sur GitHub dans ``sounds/<nation>/<événement>/`` sont copiés dans le
dossier local ``sounds``. Seuls les fichiers nouveaux ou modifiés sont téléchargés.

Un son que tu as créé ou modifié n'est jamais écrasé ni effacé : au pire il part dans
``sounds/.corbeille/`` (voir ``sync_sounds``).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable

from wt_soundboard.library import (
    _FORBIDDEN,
    _WINDOWS_RESERVED,
    AUDIO_EXTS,
    TRASH,
    unique_path,
)

log = logging.getLogger(__name__)

API = "https://api.github.com"
RAW = "https://raw.githubusercontent.com"
MANIFEST = ".github_sync.json"
USER_AGENT = "wt-soundboard-auto"
MAX_NAME = 120  # caractères par dossier ou fichier (Windows limite le chemin complet à 260)
MAX_REL = 200


def git_blob_sha(data: bytes) -> str:
    """Empreinte calculée comme Git (permet de savoir si un fichier a changé)."""
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def _get(url: str, timeout: float = 20) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def remote_sounds(repo: str, branch: str = "", prefix: str = "sounds/",
                  fetch: Callable[[str], bytes] = _get) -> tuple[str, dict[str, str]]:
    """Renvoie (branche, {chemin relatif à sounds/: sha}) des sons du dépôt."""
    if not branch:
        branch = json.loads(fetch(f"{API}/repos/{repo}"))["default_branch"]
    ref = urllib.parse.quote(branch, safe="")
    tree = json.loads(fetch(f"{API}/repos/{repo}/git/trees/{ref}?recursive=1"))
    files = {}
    for item in tree.get("tree", []):
        path = item.get("path", "")
        if (isinstance(path, str) and item.get("type") == "blob" and path.startswith(prefix)
                and Path(path).suffix.lower() in AUDIO_EXTS):
            sha = item.get("sha")
            if isinstance(sha, str) and sha:
                files[path[len(prefix):]] = sha
    return branch, files


def _safe_rel(rel: str) -> bool:
    """Chemin relatif simple, que Windows sait écrire.

    Refusé : tout ce qui sort du dossier de sons, la corbeille et les dossiers cachés, les
    caractères interdits sous Windows (``< > : " | ? *``, caractères de contrôle), un nom qui
    finit par un point ou une espace, un nom réservé (CON, NUL, COM1…), un nom trop long.
    """
    if (not isinstance(rel, str) or not rel or len(rel) > MAX_REL or "\\" in rel
            or rel.startswith("/")):
        return False
    for part in rel.split("/"):
        if (not part or part.startswith(".") or part.endswith((".", " ")) or len(part) > MAX_NAME
                or any(ch in _FORBIDDEN or ord(ch) < 32 for ch in part)
                or part.split(".", 1)[0].strip().lower() in _WINDOWS_RESERVED):
            return False
    return True


def _local_sha(path: Path) -> str | None:
    """Empreinte du fichier local ; None s'il n'existe pas (ou n'est pas un fichier lisible)."""
    try:
        return git_blob_sha(path.read_bytes()) if path.is_file() else None
    except OSError:
        return None


def _state(local: Path, sha: str, old: str | None) -> str:
    """Où en est le fichier local par rapport à GitHub (``sha`` : version de GitHub, ``old`` :
    version téléchargée la dernière fois). Peut lever ``OSError`` (nom impossible…).

    - ``"same"`` : déjà la bonne version ;
    - ``"absent"`` : rien à cet endroit ;
    - ``"stale"`` : copie intacte de l'ancienne version, simple mise à jour ;
    - ``"kept"`` : tu l'as modifié et GitHub n'a rien de neuf, ta version reste ;
    - ``"mine"`` : son à toi (ou modifié par toi) sous le même nom, à mettre de côté d'abord.
    """
    have = _local_sha(local)
    if have == sha:
        return "same"
    if have is None:
        return "mine" if os.path.lexists(local) else "absent"
    if have == old:
        return "stale"
    return "kept" if old == sha else "mine"


def _to_trash(dest: Path, rel: str) -> Path:
    """Déplace ``dest/rel`` dans ``dest/.corbeille/`` (même rangement que ``library.remove``).

    Jamais d'écrasement dans la corbeille (nom, nom_2…). Lève ``OSError`` si c'est impossible :
    l'appelant ne doit alors PAS toucher au fichier.
    """
    source = dest / rel
    folder = (dest / TRASH / rel).parent
    folder.mkdir(parents=True, exist_ok=True)
    target = unique_path(folder, source.stem, source.suffix)
    if target.exists():  # ne devrait jamais arriver ; on ne remplace rien dans la corbeille
        raise FileExistsError(str(target))
    source.rename(target)
    return target


def _move_new(tmp: Path, target: Path) -> None:
    """Pose ``tmp`` sous le nom ``target`` SANS rien remplacer (``FileExistsError`` sinon)."""
    if os.name == "nt":
        os.rename(tmp, target)  # sous Windows, rename refuse tout seul d'écraser
        return
    try:
        os.link(tmp, target)
    except FileExistsError:
        raise
    except OSError:  # disque sans liens (clé USB…) : on réserve le nom, puis on remplace
        os.close(os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
        try:
            os.replace(tmp, target)
        except BaseException:
            target.unlink(missing_ok=True)
            raise
        return
    os.unlink(tmp)


def _settings_follow(library: Any, old: Path, new: Path) -> None:
    """Les réglages (volume, désactivé) d'un son à toi le suivent dans la corbeille."""
    if library is None:
        return
    try:
        library.moved_to_trash(old, new)
    except Exception:
        log.exception("Réglages du son non déplacés (%s)", old.name)


def sync_sounds(repo: str, dest: Path, branch: str = "",
                progress: Callable[[str], None] = lambda msg: None,
                fetch: Callable[[str], bytes] = _get,
                library: Any = None) -> dict[str, int]:
    """Synchronise ``dest`` avec le dossier sounds/ du dépôt. Renvoie un résumé.

    Règle : un son que tu as créé ou modifié n'est JAMAIS écrasé ni effacé.
    - Un fichier local qui n'est pas venu de GitHub (absent de l'ancien manifeste), ou que tu as
      modifié depuis son téléchargement, part dans ``sounds/.corbeille/`` avant d'être remplacé
      ou retiré (récupérable dans l'appli). Le contrôle est refait juste avant de toucher au
      fichier : un son enregistré PENDANT la synchro est protégé aussi.
    - Tu as modifié un son de GitHub et GitHub n'a rien de neuf pour lui : ta version reste.
    - Un téléchargement qui n'est pas le fichier annoncé par GitHub (abîmé, périmé) n'est pas
      installé : il sera redemandé à la prochaine synchro.
    - Un fichier qui pose problème (nom impossible, disque) est laissé de côté ; les autres
      sons arrivent quand même. Seule une panne de réseau arrête tout (elle lève).
    - Les réglages par son (désactivé, volume) ne sont pas touchés : un son GitHub que tu as
      désactivé reste désactivé. Avec ``library`` (la bibliothèque de l'appli), les réglages
      d'un son à toi mis à la corbeille le suivent, et le son de GitHub arrive neuf.
    Résumé : ``downloaded``, ``unchanged``, ``removed``, ``total``, ``kept`` (tes versions
    gardées), ``trashed`` (fichiers à toi mis à la corbeille) et ``failed`` (sons de GitHub
    laissés de côté cette fois-ci).
    """
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    manifest_path = dest / MANIFEST
    try:
        loaded = json.loads(manifest_path.read_text(encoding="utf-8"))
        previous: dict[str, str] = {k: v for k, v in loaded.items()
                                    if isinstance(k, str) and isinstance(v, str)}
    except (OSError, ValueError, AttributeError, RecursionError):
        previous = {}

    progress("Recherche des sons sur GitHub…")
    branch, listed = remote_sounds(repo, branch, fetch=fetch)
    files = {rel: sha for rel, sha in listed.items() if _safe_rel(rel)}
    for rel in sorted(set(listed) - set(files)):
        progress(f"Ignoré (nom de fichier impossible sur ce PC) : {rel}")
    stats = {"downloaded": 0, "unchanged": 0, "removed": 0, "total": len(files),
             "kept": 0, "trashed": 0, "failed": 0}
    manifest = dict(files)

    def not_done(rel: str) -> None:
        """Rien n'a été installé pour ce son : le manifeste garde ce qu'il disait avant."""
        if rel in previous:
            manifest[rel] = previous[rel]
        else:
            manifest.pop(rel, None)

    def failed(rel: str, why: object) -> None:
        stats["failed"] += 1
        not_done(rel)
        log.warning("Synchro : %s laissé de côté (%s)", rel, why)
        progress(f"Laissé de côté pour cette fois : {rel}")

    todo: list[str] = []
    for rel, sha in files.items():
        try:
            state = _state(dest / rel, sha, previous.get(rel))
        except OSError as exc:  # un seul fichier impossible ne bloque pas les autres
            failed(rel, exc)
            continue
        if state == "same":
            stats["unchanged"] += 1
        elif state == "kept":
            stats["kept"] += 1
        else:
            todo.append(rel)

    for i, rel in enumerate(todo, 1):
        progress(f"Téléchargement {i}/{len(todo)} : {rel}")
        sha = files[rel]
        url = f"{RAW}/{repo}/{urllib.parse.quote(branch)}/sounds/{urllib.parse.quote(rel)}"
        try:
            data = fetch(url)  # une panne de réseau arrête toute la synchro (elle lève)
        except urllib.error.HTTPError as exc:
            if exc.code != 404:
                raise
            failed(rel, "introuvable sur GitHub")  # retiré entre la liste et le téléchargement
            continue
        if not isinstance(data, (bytes, bytearray)) or git_blob_sha(bytes(data)) != sha:
            # pas le fichier annoncé (périmé, abîmé, page d'erreur) : on ne l'installe pas,
            # sinon il passerait ensuite pour « ta version » et ne serait plus jamais réparé
            failed(rel, "téléchargement différent du fichier annoncé")
            continue
        local = dest / rel
        tmp: Path | None = None
        try:
            local.parent.mkdir(parents=True, exist_ok=True)
            tmp = local.with_name(f".{uuid.uuid4().hex[:8]}.part")
            tmp.write_bytes(data)
            # le fichier a pu changer pendant le téléchargement : on le regarde MAINTENANT
            state = _state(local, sha, previous.get(rel))
            if state == "same":
                stats["unchanged"] += 1
                continue
            if state == "kept":
                stats["kept"] += 1
                continue
            if state == "mine":
                try:
                    target = _to_trash(dest, rel)
                except OSError:  # pas de corbeille possible : on ne touche pas à ton fichier
                    stats["kept"] += 1
                    not_done(rel)
                    progress(f"Gardé tel quel (impossible de le mettre de côté) : {rel}")
                    continue
                stats["trashed"] += 1
                if rel not in previous:  # un son à toi : ses réglages partent avec lui
                    _settings_follow(library, local, target)
                state = "absent"
            if state == "stale":
                tmp.replace(local)  # copie intacte de l'ancienne version : simple mise à jour
            else:
                try:
                    _move_new(tmp, local)  # la place est libre : on pose sans rien remplacer
                except FileExistsError:  # un son vient d'apparaître ici : il reste
                    stats["kept"] += 1
                    not_done(rel)
                    progress(f"Gardé tel quel (créé pendant la synchro) : {rel}")
                    continue
            stats["downloaded"] += 1
        except OSError as exc:
            failed(rel, exc)
        finally:
            if tmp is not None:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass

    # sons supprimés de GitHub : on retire seulement ceux qu'on avait téléchargés
    folded = {rel.casefold(): rel for rel in files}
    for rel, old_sha in previous.items():
        if rel in files or not _safe_rel(rel):
            continue
        local = dest / rel
        try:
            have = _local_sha(local)
            if have is None:
                continue
            twin = folded.get(rel.casefold())
            if twin is not None and (dest / twin).exists() and local.samefile(dest / twin):
                # GitHub a seulement changé les majuscules du nom : sur un disque qui les
                # ignore (Windows), c'est LE fichier qu'on vient de vérifier, pas un son retiré
                continue
            if have == old_sha:
                local.unlink()  # copie intacte d'un son GitHub : rien à toi dedans
            else:
                target = _to_trash(dest, rel)  # tu l'avais modifié : récupérable dans la corbeille
                stats["trashed"] += 1
                _settings_follow(library, local, target)  # ce nom n'existe plus sur GitHub
            stats["removed"] += 1
        except OSError:
            stats["kept"] += 1
            manifest[rel] = old_sha  # on réessaiera à la prochaine synchro

    tmp_manifest = manifest_path.with_name(f"{MANIFEST}.{uuid.uuid4().hex[:8]}.part")
    try:
        tmp_manifest.write_text(json.dumps(manifest, indent=1), encoding="utf-8")
        tmp_manifest.replace(manifest_path)
    finally:
        tmp_manifest.unlink(missing_ok=True)
    return stats


def upload_url(repo: str, branch: str, nation: str, event: str = "reload") -> str:
    """Page GitHub pour glisser-déposer des sons dans le bon dossier."""
    return f"https://github.com/{repo}/upload/{branch or 'main'}/sounds/{nation}/{event}"
