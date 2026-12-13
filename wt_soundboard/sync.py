"""Téléchargement automatique des sons depuis le dépôt GitHub.

Les sons déposés sur GitHub dans ``sounds/<nation>/<événement>/`` sont copiés dans le
dossier local ``sounds``. Seuls les fichiers nouveaux ou modifiés sont téléchargés.
"""

from __future__ import annotations

import hashlib
import json
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable

from wt_soundboard.audio import AUDIO_EXTS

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


def sync_sounds(repo: str, dest: Path, branch: str = "",
                progress: Callable[[str], None] = lambda msg: None,
                fetch: Callable[[str], bytes] = _get) -> dict[str, int]:
    """Synchronise ``dest`` avec le dossier sounds/ du dépôt. Renvoie un résumé."""
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    manifest_path = dest / MANIFEST
    try:
        previous: dict[str, str] = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        previous = {}

    progress("Recherche des sons sur GitHub…")
    branch, files = remote_sounds(repo, branch, fetch=fetch)
    stats = {"downloaded": 0, "unchanged": 0, "removed": 0, "total": len(files)}

    todo = []
    for rel, sha in files.items():
        local = dest / rel
        if local.exists() and git_blob_sha(local.read_bytes()) == sha:
            stats["unchanged"] += 1
        else:
            todo.append(rel)

    for i, rel in enumerate(todo, 1):
        progress(f"Téléchargement {i}/{len(todo)} : {rel}")
        url = f"{RAW}/{repo}/{urllib.parse.quote(branch)}/sounds/{urllib.parse.quote(rel)}"
        data = fetch(url)
        local = dest / rel
        local.parent.mkdir(parents=True, exist_ok=True)
        tmp = local.with_name(local.name + ".part")
        tmp.write_bytes(data)
        tmp.replace(local)
        stats["downloaded"] += 1

    # sons supprimés de GitHub : on retire seulement ceux qu'on avait téléchargés
    for rel in previous:
        if rel not in files:
            local = dest / rel
            if local.exists():
                local.unlink()
                stats["removed"] += 1

    manifest_path.write_text(json.dumps(files, indent=1), encoding="utf-8")
    return stats


def upload_url(repo: str, branch: str, nation: str, event: str = "reload") -> str:
    """Page GitHub pour glisser-déposer des sons dans le bon dossier."""
    return f"https://github.com/{repo}/upload/{branch or 'main'}/sounds/{nation}/{event}"
