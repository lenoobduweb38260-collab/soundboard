"""Téléchargement automatique des sons depuis le dépôt GitHub.

Les sons déposés sur GitHub dans ``sounds/<nation>/<événement>/`` sont copiés dans le
dossier local ``sounds``. Seuls les fichiers nouveaux ou modifiés sont téléchargés.

Un son que tu as créé ou modifié n'est jamais écrasé ni effacé : au pire il part dans
``sounds/.corbeille/`` (voir ``sync_sounds``). Un son que tu as supprimé n'est jamais remis
(liste des refusés, ``sounds/.github_refus.json``).
"""

from __future__ import annotations

import glob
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

from wt_soundboard.config import write_safely
from wt_soundboard.library import (
    _FORBIDDEN,
    _WINDOWS_RESERVED,
    AUDIO_EXTS,
    REFUSED_FILE,
    TRASH,
    LibraryError,
    _read_manifest_file,
    read_deleted,
    read_refused,
    unique_path,
    update_refused,
)
from wt_soundboard.nations import COMMON, NATIONS, PADS, folder_label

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
    from wt_soundboard.updater import tls_context  # la connexion sécurisée préparée une fois

    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout, context=tls_context()) as resp:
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


def _place(folder: str) -> str:
    """« Suède », « Toutes les nations » : le dossier d'un son, dit au joueur (sans parenthèses,
    il est écrit entre parenthèses)."""
    return "Toutes les nations" if folder == COMMON else folder_label(folder)


def _where(rel: str) -> str:
    """« voix_1 (Suède) » : un son nommé pour le joueur, sans dossier ni extension."""
    parts = str(rel).split("/")
    stem = parts[-1].rsplit(".", 1)[0] if "." in parts[-1] else parts[-1]
    return f"{stem} ({_place(parts[0])})" if len(parts) > 1 else stem


def _local_paths(remote: dict[str, str]) -> tuple[dict[str, str], list[str]]:
    """Chemins du dépôt -> chemins dans le dossier de sons, sans deux noms qui se confondent.

    Un dossier de nation écrit avec des majuscules (« USA/ ») va dans celui de l'appli
    (« usa/ »). Deux sons dont les chemins ne diffèrent que par les majuscules ne font qu'un
    fichier sous Windows : un seul est gardé (d'abord celui rangé dans le bon dossier, puis
    l'ordre alphabétique), partout pareil.
    Renvoie ({chemin local : chemin du dépôt}, chemins du dépôt ignorés).
    """
    known = {name.casefold(): name for name in (*NATIONS, COMMON, PADS)}
    local: dict[str, str] = {}
    seen: set[str] = set()
    skipped: list[str] = []
    for rel in sorted(remote, key=lambda r: (r.partition("/")[0] not in known.values(), r)):
        head, sep, rest = rel.partition("/")
        mine = known.get(head.casefold(), head) + sep + rest if sep else rel
        if mine.casefold() in seen:
            skipped.append(rel)
            continue
        seen.add(mine.casefold())
        local[mine] = rel
    return local, skipped


def _write_manifest(manifest_path: Path, manifest: dict[str, str]) -> None:
    """Écriture sûre du manifeste : à côté, forcée sur le disque, version d'avant gardée
    (``.github_sync.precedent.json``), puis remplacement."""
    write_safely(manifest_path, json.dumps(manifest, indent=1).encode("utf-8"))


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
      sons arrivent quand même. Seule une panne de réseau arrête tout (elle lève) ; ce qui
      est déjà arrivé est alors noté quand même (sinon ces sons passeraient pour « à toi »).
    - Un son que tu as supprimé (refusé, voir ``library.read_refused``) n'est jamais remis, même
      si le dépôt le renomme (même empreinte, même dossier, nom nouveau).
    - Un dossier de nation écrit en majuscules sur le dépôt (« USA/ ») est rangé dans celui de
      l'appli (« usa/ ») ; deux sons du dépôt dont les noms ne diffèrent que par les majuscules
      (un seul fichier sous Windows) : seul le premier est gardé.
    - Les réglages par son (désactivé, volume) ne sont pas touchés : un son GitHub que tu as
      désactivé reste désactivé. Avec ``library`` (la bibliothèque de l'appli), les réglages
      d'un son à toi mis à la corbeille le suivent, et le son de GitHub arrive neuf.
    Résumé : ``downloaded``, ``unchanged``, ``removed``, ``total``, ``kept`` (tes versions
    gardées), ``trashed`` (fichiers à toi mis à la corbeille), ``failed`` (sons de GitHub
    laissés de côté cette fois-ci), ``refused`` (sons que tu as supprimés, pas remis) et
    ``put_back`` (voix supprimées que tu as remises toi-même à leur place : gardées, plus
    refusées).
    """
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    manifest_path = dest / MANIFEST
    previous: dict[str, str] = _read_manifest_file(manifest_path)  # abîmé : sa copie de secours

    progress("Recherche des sons sur GitHub…")
    branch, listed = remote_sounds(repo, branch, fetch=fetch)
    safe = {rel: sha for rel, sha in listed.items() if _safe_rel(rel)}
    for rel in sorted(set(listed) - set(safe)):
        log.info("Synchro : %r ignoré (nom impossible sur ce PC)", rel)
        progress(f"Ignoré (nom de fichier impossible sur ce PC) : {_where(rel)}")
    remote_of, twins = _local_paths(safe)
    for rel in twins:
        log.info("Synchro : %s ignoré (même nom qu'un autre son, aux majuscules près)", rel)
        progress(f"Ignoré (deux sons du dépôt portent le même nom) : {_where(rel)}")
    files = {mine: safe[rel] for mine, rel in remote_of.items()}
    stats = {"downloaded": 0, "unchanged": 0, "removed": 0, "total": len(files),
             "kept": 0, "trashed": 0, "failed": 0, "refused": 0, "put_back": 0}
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
        progress(f"Laissé de côté pour cette fois : {_where(rel)}")

    refused = _refused_now(dest, files, previous)
    deleted = read_deleted(dest)  # (pas celles que le joueur a renommées ou rangées ailleurs)
    todo: list[str] = []
    for rel, sha in files.items():
        old_sha = previous.get(rel)
        if rel in refused and rel in deleted and _put_back_by_hand(dest, rel, {refused[rel], sha}):
            # le joueur a remis lui-même la voix à sa place (copiée depuis la corbeille) : on la
            # garde, elle n'est plus refusée, et la synchro s'en occupe de nouveau
            try:
                update_refused(dest, drop=[rel])
            except LibraryError as exc:
                log.warning("Synchro : liste des sons refusés non enregistrée (%s)", exc)
            log.info("Synchro : %s remise à sa place par le joueur : gardée", rel)
            progress(f"Voix remise à sa place par toi : je la garde ({_where(rel)})")
            stats["put_back"] += 1
            old_sha = old_sha or refused[rel]  # (une version plus récente sur GitHub la remplace)
            del refused[rel]
        if rel in refused:  # supprimé par le joueur : jamais remis
            stats["refused"] += 1
            not_done(rel)
            if rel in deleted:  # remise par une ancienne version de l'appli ?
                _trash_returned(dest, rel, {refused[rel], sha}, library)
            continue
        try:
            state = _state(dest / rel, sha, old_sha)
        except OSError as exc:  # un seul fichier impossible ne bloque pas les autres
            failed(rel, exc)
            continue
        if state == "same":
            stats["unchanged"] += 1
        elif state == "kept":
            stats["kept"] += 1
        else:
            todo.append(rel)

    current = 0  # premier son de ``todo`` pas encore traité
    arrived: list[str] = []  # sons nouveaux posés pendant cette synchro
    try:
        for current, rel in enumerate(todo):
            where = f" ({_place(rel.split('/', 1)[0])})" if "/" in rel else ""
            log.info("Synchro : téléchargement %d/%d : %s", current + 1, len(todo), rel)
            progress(f"Récupération des voix : {current + 1} sur {len(todo)}{where}")
            sha = files[rel]
            url = (f"{RAW}/{repo}/{urllib.parse.quote(branch)}/sounds/"
                   f"{urllib.parse.quote(remote_of[rel])}")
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
            if rel in read_refused(dest):  # supprimé par le joueur pendant le téléchargement
                stats["refused"] += 1
                not_done(rel)
                continue
            before = stats["downloaded"]
            _install(dest, rel, bytes(data), sha, previous.get(rel), library, stats,
                     not_done, failed, progress)
            if stats["downloaded"] > before and rel not in previous:
                arrived.append(rel)
        current = len(todo)
    except BaseException:
        # coupure en route : seuls les sons vraiment installés sont notés comme venus de
        # GitHub (le reste garde ce que disait l'ancien manifeste), et l'écriture du
        # manifeste ne doit pas cacher l'erreur d'origine
        for rel in todo[current:]:
            not_done(rel)
        for rel, old_sha in previous.items():
            manifest.setdefault(rel, old_sha)
        try:
            _refuse_trashed_meanwhile(dest, arrived, files)
            _write_manifest(manifest_path, manifest)
        except Exception:  # noqa: BLE001
            log.exception("Synchro : manifeste non enregistré après la coupure")
        raise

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

    _refuse_trashed_meanwhile(dest, arrived, files)
    _write_manifest(manifest_path, manifest)
    return stats


def _put_back_by_hand(dest: Path, rel: str, github: set[str]) -> bool:
    """Vrai si la voix refusée ``rel``, de retour à sa place à l'identique d'une version de
    GitHub, y a été remise par le joueur lui-même (copiée ou déplacée depuis la corbeille avec
    l'Explorateur). Une copie garde la date du fichier : la même que celle de la corbeille ; un
    déplacement aussi : plus ancienne que le refus. Une ancienne version de l'appli qui la
    retélécharge, elle, écrit un fichier daté du moment. Ne lève jamais."""
    local = dest / rel
    try:
        have = _local_sha(local)
        if have is None or have not in github:
            return False
        when = local.stat().st_mtime_ns
        folder = (dest / TRASH / rel).parent
        pattern = glob.escape(local.stem) + "*" + glob.escape(local.suffix)
        twins = [p for p in folder.glob(pattern) if _local_sha(p) == have] if folder.is_dir() else []
        if twins:  # copiée depuis la corbeille : exactement la même date
            return any(p.stat().st_mtime_ns == when for p in twins)
        # déplacée depuis la corbeille : écrite (téléchargée) avant le refus
        return when < (dest / REFUSED_FILE).stat().st_mtime_ns - 2_000_000_000
    except OSError:
        return False


def _trash_returned(dest: Path, rel: str, github: set[str], library: Any = None) -> bool:
    """Une voix refusée (supprimée par le joueur) est de retour à sa place, à l'identique d'une
    version de GitHub : c'est une ancienne version de l'appli (qui ne connaît pas les refusés)
    qui l'a retéléchargée. Elle repart à la corbeille sans bruit ; si la corbeille en a déjà une
    copie identique, elle est simplement effacée. Un fichier différent (un son à toi posé à cet
    endroit) n'est jamais touché. Vrai si la voix a été retirée. Ne lève jamais."""
    local = dest / rel
    try:
        have = _local_sha(local)
        if have is None or have not in github:
            return False
        folder = (dest / TRASH / rel).parent
        pattern = glob.escape(local.stem) + "*" + glob.escape(local.suffix)
        if folder.is_dir() and any(_local_sha(p) == have for p in folder.glob(pattern)):
            local.unlink()
        else:
            target = _to_trash(dest, rel)
            _settings_follow(library, local, target)
        log.info("Synchro : %s remise à la corbeille (revenue par une ancienne version)", rel)
        return True
    except OSError as exc:
        log.warning("Synchro : voix revenue %s laissée en place (%s)", rel, exc)
        return False


def _refuse_trashed_meanwhile(dest: Path, arrived: list[str], files: dict[str, str]) -> None:
    """Une voix arrivée pendant cette synchro et déjà mise à la corbeille par le joueur (avant
    que le manifeste ne la dise « de GitHub », donc sans refus) : refusée maintenant, sinon la
    prochaine synchro la remettrait. Ne lève jamais."""
    gone: dict[str, str] = {}
    for rel in arrived:
        local = dest / rel
        try:
            if os.path.lexists(local):
                continue
            folder = (dest / TRASH / rel).parent
            pattern = glob.escape(local.stem) + "*" + glob.escape(local.suffix)
            if any(_local_sha(p) == files[rel] for p in folder.glob(pattern)):
                gone[rel] = files[rel]
        except (OSError, ValueError):
            continue
    if gone:
        try:
            update_refused(dest, add=gone)
        except LibraryError as exc:
            log.warning("Synchro : liste des sons refusés non enregistrée (%s)", exc)


def _refused_now(dest: Path, files: dict[str, str], previous: dict[str, str]) -> dict[str, str]:
    """Les sons refusés par le joueur. Un son refusé que le dépôt a seulement renommé (nom
    nouveau, même empreinte, même dossier) est refusé lui aussi, et noté (comme le son
    d'origine : supprimé, ou renommé / rangé ailleurs par le joueur)."""
    refused = read_refused(dest)
    deleted = read_deleted(dest)
    pairs = {(rel.rsplit("/", 1)[0], sha): rel in deleted for rel, sha in refused.items()}
    renamed = {rel: sha for rel, sha in files.items()
               if rel not in refused and rel not in previous
               and (rel.rsplit("/", 1)[0], sha) in pairs and not os.path.lexists(dest / rel)}
    if not renamed:
        return refused
    gone = {rel: sha for rel, sha in renamed.items() if pairs[(rel.rsplit("/", 1)[0], sha)]}
    elsewhere = {rel: sha for rel, sha in renamed.items() if rel not in gone}
    try:
        if gone:
            update_refused(dest, add=gone)
        if elsewhere:
            update_refused(dest, add=elsewhere, moved=True)
    except LibraryError as exc:  # pas noté pour la prochaine fois, mais pas remis cette fois-ci
        log.warning("Synchro : liste des sons refusés non enregistrée (%s)", exc)
    return {**refused, **renamed}


def _install(dest: Path, rel: str, data: bytes, sha: str, old: str | None, library: Any,
             stats: dict[str, int], not_done: Callable[[str], None],
             failed: Callable[[str, object], None], progress: Callable[[str], None]) -> None:
    """Pose le son téléchargé ``data`` à ``dest/rel`` sans jamais perdre un son à toi."""
    local = dest / rel
    tmp: Path | None = None
    try:
        local.parent.mkdir(parents=True, exist_ok=True)
        tmp = local.with_name(f".{uuid.uuid4().hex[:8]}.part")
        tmp.write_bytes(data)
        # le fichier a pu changer pendant le téléchargement : on le regarde MAINTENANT
        state = _state(local, sha, old)
        if state == "same":
            stats["unchanged"] += 1
            return
        if state == "kept":
            stats["kept"] += 1
            return
        if state == "mine":
            try:
                target = _to_trash(dest, rel)
            except OSError:  # pas de corbeille possible : on ne touche pas à ton fichier
                stats["kept"] += 1
                not_done(rel)
                progress(f"Gardé tel quel (impossible de le mettre de côté) : {_where(rel)}")
                return
            stats["trashed"] += 1
            if old is None:  # un son à toi : ses réglages partent avec lui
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
                progress(f"Gardé tel quel (créé pendant la synchro) : {_where(rel)}")
                return
        stats["downloaded"] += 1
    except OSError as exc:
        failed(rel, exc)
    finally:
        if tmp is not None:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass


def upload_url(repo: str, branch: str, nation: str, event: str = "reload") -> str:
    """Page GitHub pour glisser-déposer des sons dans le bon dossier."""
    return f"https://github.com/{repo}/upload/{branch or 'main'}/sounds/{nation}/{event}"
