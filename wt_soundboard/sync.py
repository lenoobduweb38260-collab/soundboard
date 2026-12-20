"""Téléchargement automatique des sons depuis le dépôt GitHub.

Les sons déposés sur GitHub dans ``sounds/<nation>/<événement>/`` sont copiés dans le
dossier local ``sounds``. Seuls les fichiers nouveaux ou modifiés sont téléchargés.

Un son que tu as créé ou modifié n'est jamais écrasé ni effacé : au pire il part dans
``sounds/.corbeille/`` (voir ``sync_sounds``).
"""

from __future__ import annotations

import hashlib
import json
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable

from wt_soundboard.library import AUDIO_EXTS, TRASH, unique_path

API = "https://api.github.com"
RAW = "https://raw.githubusercontent.com"
MANIFEST = ".github_sync.json"
USER_AGENT = "wt-soundboard-auto"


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
        if (item.get("type") == "blob" and path.startswith(prefix)
                and Path(path).suffix.lower() in AUDIO_EXTS):
            files[path[len(prefix):]] = item["sha"]
    return branch, files


def _safe_rel(rel: str) -> bool:
    """Chemin relatif simple : ne sort pas du dossier de sons, ne vise ni la corbeille ni un caché."""
    parts = rel.split("/")
    return bool(rel) and "\\" not in rel and not rel.startswith("/") and all(
        part and part not in (".", "..") and not part.startswith(".") and ":" not in part
        for part in parts)


def _local_sha(path: Path) -> str | None:
    """Empreinte du fichier local ; None s'il n'existe pas (ou n'est pas un fichier lisible)."""
    try:
        return git_blob_sha(path.read_bytes()) if path.is_file() else None
    except OSError:
        return None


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


def sync_sounds(repo: str, dest: Path, branch: str = "",
                progress: Callable[[str], None] = lambda msg: None,
                fetch: Callable[[str], bytes] = _get) -> dict[str, int]:
    """Synchronise ``dest`` avec le dossier sounds/ du dépôt. Renvoie un résumé.

    Règle : un son que tu as créé ou modifié n'est JAMAIS écrasé ni effacé.
    - Un fichier local qui n'est pas venu de GitHub (absent de l'ancien manifeste), ou que tu as
      modifié depuis son téléchargement, part dans ``sounds/.corbeille/`` avant d'être remplacé
      ou retiré (récupérable dans l'appli).
    - Tu as modifié un son de GitHub et GitHub n'a rien de neuf pour lui : ta version reste.
    - Les réglages par son (désactivé, volume) ne sont pas touchés : un son GitHub que tu as
      désactivé reste désactivé.
    Résumé : ``downloaded``, ``unchanged``, ``removed``, ``total``, plus ``kept`` (tes versions
    gardées) et ``trashed`` (fichiers à toi mis à la corbeille).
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
    branch, files = remote_sounds(repo, branch, fetch=fetch)
    files = {rel: sha for rel, sha in files.items() if _safe_rel(rel)}
    stats = {"downloaded": 0, "unchanged": 0, "removed": 0, "total": len(files),
             "kept": 0, "trashed": 0}
    manifest = dict(files)

    todo: list[tuple[str, bool]] = []  # (chemin, il y a un fichier à toi à mettre de côté)
    for rel, sha in files.items():
        local = dest / rel
        have = _local_sha(local)
        if have == sha:
            stats["unchanged"] += 1
        elif have is None and not local.exists():
            todo.append((rel, False))
        elif have is not None and have == previous.get(rel):
            todo.append((rel, False))  # copie intacte de l'ancienne version : simple mise à jour
        elif have is not None and previous.get(rel) == sha:
            stats["kept"] += 1  # tu l'as modifié et GitHub n'a rien de neuf : ta version reste
        else:
            todo.append((rel, True))  # son à toi (ou modifié par toi) sous le même nom

    for i, (rel, mine) in enumerate(todo, 1):
        progress(f"Téléchargement {i}/{len(todo)} : {rel}")
        url = f"{RAW}/{repo}/{urllib.parse.quote(branch)}/sounds/{urllib.parse.quote(rel)}"
        data = fetch(url)
        local = dest / rel
        local.parent.mkdir(parents=True, exist_ok=True)
        tmp = local.with_name(local.name + ".part")
        try:
            tmp.write_bytes(data)
            if mine:
                try:
                    _to_trash(dest, rel)
                    stats["trashed"] += 1
                except OSError:  # pas de corbeille possible : on ne touche pas à ton fichier
                    stats["kept"] += 1
                    if rel in previous:
                        manifest[rel] = previous[rel]
                    else:
                        manifest.pop(rel, None)
                    progress(f"Gardé tel quel (impossible de le mettre de côté) : {rel}")
                    continue
            tmp.replace(local)
            stats["downloaded"] += 1
        finally:
            tmp.unlink(missing_ok=True)

    # sons supprimés de GitHub : on retire seulement ceux qu'on avait téléchargés
    for rel, old_sha in previous.items():
        if rel in files or not _safe_rel(rel):
            continue
        local = dest / rel
        have = _local_sha(local)
        if have is None:
            continue
        try:
            if have == old_sha:
                local.unlink()  # copie intacte d'un son GitHub : rien à toi dedans
            else:
                _to_trash(dest, rel)  # tu l'avais modifié : récupérable dans la corbeille
                stats["trashed"] += 1
            stats["removed"] += 1
        except OSError:
            stats["kept"] += 1
            manifest[rel] = old_sha  # on réessaiera à la prochaine synchro

    tmp_manifest = manifest_path.with_name(manifest_path.name + ".part")
    try:
        tmp_manifest.write_text(json.dumps(manifest, indent=1), encoding="utf-8")
        tmp_manifest.replace(manifest_path)
    finally:
        tmp_manifest.unlink(missing_ok=True)
    return stats


def upload_url(repo: str, branch: str, nation: str, event: str = "reload") -> str:
    """Page GitHub pour glisser-déposer des sons dans le bon dossier."""
    return f"https://github.com/{repo}/upload/{branch or 'main'}/sounds/{nation}/{event}"
