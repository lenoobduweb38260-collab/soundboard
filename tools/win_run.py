"""Lance un script Python d'essai sur une vraie machine Windows (GitHub Actions) et montre sa sortie.

    python tools/win_run.py essai.py                 # le code de la branche, tel qu'il est sur GitHub
    python tools/win_run.py essai.py --with-diff     # + les modifications locales pas encore envoyées
    python tools/win_run.py essai.py --vbcable       # avec le faux micro VB-Cable installé
    python tools/win_run.py essai.py --args "--rapide 3"
    python tools/win_run.py essai.py --resolution 1920x1080 --out retour/

Fichiers en retour : tout ce que le script écrit dans le dossier ``essai_out/`` (captures
d'écran, sons, json… 8 Mo au plus) est rapporté ici dans le dossier donné par ``--out``.

Le script tourne à la racine du dépôt (``import wt_soundboard`` marche après
``sys.path.insert(0, os.getcwd())``), avec les bibliothèques de requirements.txt, pytest et
pytest-timeout. Tout ce qu'il écrit (print) revient ici ; le code de sortie est le sien
(2 : la machine n'a pas pu lancer l'essai, 3 : les modifications locales ne s'appliquent pas).

Limites : script + modifications ≤ ~45 Ko une fois compressés ; il faut l'outil ``gh`` connecté ;
la branche doit être sur GitHub. Compter 2 à 4 minutes par essai.
"""
from __future__ import annotations

import argparse
import base64
import gzip
import json
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = "windows-essai.yml"
BUILD_WORKFLOW = "build.yml"  # vérification de chaque envoi (essais puis exe)
DEFAULT_REF = "medal_dev/loving-gates-wka0yr"  # branche principale du dépôt
LIMIT = 60000  # GitHub refuse plus de 65 535 caractères pour l'ensemble des champs


def run(cmd: list[str], *, data: str | None = None, check: bool = True) -> str:
    done = subprocess.run(cmd, input=data, capture_output=True, text=True, cwd=ROOT)
    if check and done.returncode != 0:
        raise SystemExit(f"commande en échec : {' '.join(cmd[:4])}…\n{done.stderr.strip()[:2000]}")
    return done.stdout


def pack(raw: bytes) -> str:
    return base64.b64encode(gzip.compress(raw, 9)).decode("ascii")


def repo_name() -> str:
    url = run(["git", "remote", "get-url", "origin"]).strip()
    match = re.search(r"([\w.-]+)/([\w.-]+?)(?:\.git)?/?$", url)
    if not match:
        raise SystemExit(f"dépôt GitHub introuvable dans l'adresse {url!r}")
    return f"{match.group(1)}/{match.group(2)}"


def local_diff(ref: str) -> bytes:
    """Les modifications locales (commits pas encore envoyés, fichiers modifiés et nouveaux)
    par rapport à la branche ``ref`` telle qu'elle est sur GitHub."""
    base = f"origin/{ref}"
    run(["git", "fetch", "-q", "origin", ref], check=False)
    parts = [subprocess.run(["git", "diff", "--binary", base], capture_output=True, cwd=ROOT).stdout]
    others = run(["git", "ls-files", "--others", "--exclude-standard"]).split("\n")
    for name in filter(None, others):
        done = subprocess.run(["git", "diff", "--binary", "--no-index", "--", "/dev/null", name],
                              capture_output=True, cwd=ROOT)
        parts.append(done.stdout)
    return b"".join(parts)


def gh_json(path: str) -> dict:
    for attempt in range(5):
        done = subprocess.run(["gh", "api", path], capture_output=True, text=True, cwd=ROOT)
        if done.returncode == 0:
            return json.loads(done.stdout)
        time.sleep(3 + 3 * attempt)
    raise SystemExit(f"GitHub ne répond pas pour {path} : {done.stderr.strip()[:500]}")


def _gh_once(path: str) -> dict:
    """Une seule question à GitHub, sans attendre en cas d'échec ({} si pas de réponse)."""
    done = subprocess.run(["gh", "api", path], capture_output=True, text=True, cwd=ROOT)
    try:
        return json.loads(done.stdout) if done.returncode == 0 else {}
    except ValueError:
        return {}


def busy_builds(repo: str, fetch=_gh_once) -> int:
    """Vérifications « Build Windows » (build.yml) en cours ou en attente de machine."""
    total = 0
    for status in ("in_progress", "queued"):
        listing = fetch(f"repos/{repo}/actions/workflows/{BUILD_WORKFLOW}/runs?status={status}")
        try:
            total += int(listing.get("total_count", 0) or 0)
        except (TypeError, ValueError, AttributeError):
            pass
    return total


BUSY_TEXT = ("[win_run] attention : {n} vérification(s) « Build Windows » en cours. GitHub ne "
             "donne que 20 machines à la fois à tout le dépôt : chaque essai en prend une et "
             "retarde la publication. Évite d'en lancer beaucoup en même temps.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("script")
    parser.add_argument("--args", default="", help="arguments passés au script")
    parser.add_argument("--with-diff", action="store_true",
                        help="applique d'abord les modifications locales pas encore envoyées "
                             "(commits locaux compris, par rapport à la branche sur GitHub)")
    parser.add_argument("--vbcable", action="store_true", help="installe le faux micro VB-Cable")
    parser.add_argument("--timeout", type=int, default=1800, help="attente maximale en secondes")
    parser.add_argument("--ref", default="", help="branche à essayer (défaut : la branche courante)")
    parser.add_argument("--raw", action="store_true", help="montre tout le journal de la machine")
    parser.add_argument("--resolution", default="", help="taille de l'écran, ex. 1920x1080")
    parser.add_argument("--out", default="", help="dossier où ranger les fichiers de essai_out/")
    opts = parser.parse_args()

    repo = repo_name()
    ref = opts.ref or run(["git", "rev-parse", "--abbrev-ref", "HEAD"]).strip()
    if opts.with_diff and not opts.ref:
        # branche locale (copie de travail d'un agent) absente de GitHub : on part de la branche
        # principale du dépôt, et on envoie tout ce qui diffère d'elle
        known = subprocess.run(["git", "ls-remote", "--exit-code", "--heads", "origin", ref],
                               capture_output=True, cwd=ROOT).returncode == 0
        if not known:
            ref = DEFAULT_REF
    tag = uuid.uuid4().hex[:10]
    inputs = {"tag": tag, "script_b64": pack(Path(opts.script).read_bytes()), "args": opts.args,
              "vbcable": "true" if opts.vbcable else "false"}
    if opts.resolution:
        if not re.fullmatch(r"\d{3,5}x\d{3,5}", opts.resolution):
            raise SystemExit("--resolution s'écrit comme 1920x1080")
        inputs["resolution"] = opts.resolution
    if opts.with_diff:
        diff = local_diff(ref)
        if diff.strip():
            inputs["patch_b64"] = pack(diff)
    size = sum(len(str(v)) for v in inputs.values())
    if size > LIMIT:
        raise SystemExit(f"trop gros pour GitHub ({size} caractères, limite {LIMIT}) : envoie "
                         "d'abord les modifications sur la branche, ou raccourcis le script")
    busy = busy_builds(repo)
    if busy:
        print(BUSY_TEXT.format(n=busy), file=sys.stderr, flush=True)
    body = json.dumps({"ref": ref, "inputs": inputs})
    for attempt in range(4):  # GitHub répond parfois « introuvable » juste après un envoi
        done = subprocess.run(["gh", "api", "-X", "POST",
                               f"repos/{repo}/actions/workflows/{WORKFLOW}/dispatches", "--input", "-"],
                              input=body, capture_output=True, text=True, cwd=ROOT)
        if done.returncode == 0:
            break
        time.sleep(8)
    else:
        raise SystemExit(f"GitHub refuse de lancer l'essai : {done.stderr.strip()[:800]}")
    print(f"[win_run] essai {tag} demandé sur {repo}@{ref}", file=sys.stderr, flush=True)

    started = time.monotonic()
    run_id = None
    while run_id is None:
        if time.monotonic() - started > 300:
            raise SystemExit("l'essai n'apparaît pas sur GitHub après 5 minutes")
        time.sleep(6)
        listing = gh_json(f"repos/{repo}/actions/workflows/{WORKFLOW}/runs?per_page=30&event=workflow_dispatch")
        for item in listing.get("workflow_runs", []):
            if item.get("display_title") == f"essai {tag}" or item.get("name") == f"essai {tag}":
                run_id = item["id"]
                break
    print(f"[win_run] https://github.com/{repo}/actions/runs/{run_id}", file=sys.stderr, flush=True)
    while True:
        info = gh_json(f"repos/{repo}/actions/runs/{run_id}")
        if info.get("status") == "completed":
            break
        if time.monotonic() - started > opts.timeout:
            raise SystemExit(f"essai toujours en cours après {opts.timeout} s : {info.get('html_url')}")
        time.sleep(15)
    print(f"[win_run] code essayé : {str(info.get('head_sha', '?'))[:10]} ; "
          f"résultat de la machine : {info.get('conclusion')}", file=sys.stderr, flush=True)
    jobs = gh_json(f"repos/{repo}/actions/runs/{run_id}/jobs").get("jobs", [])
    if not jobs:
        raise SystemExit("aucun travail dans cet essai")
    log = ""
    for attempt in range(6):  # le journal arrive parfois quelques secondes après la fin
        done = subprocess.run(["gh", "api", f"repos/{repo}/actions/jobs/{jobs[0]['id']}/logs"],
                              capture_output=True, cwd=ROOT)
        if done.returncode == 0 and done.stdout:
            log = done.stdout.decode("utf-8", errors="replace")
            break
        time.sleep(5)
    lines = [re.sub(r"^\ufeff?\d{4}-\d\d-\d\dT[\d:.]+Z ", "", line) for line in log.splitlines()]
    if opts.raw:
        print("\n".join(lines))
    code = 2
    inside = False
    current: str | None = None
    chunks: list[str] = []
    saved: list[str] = []
    for line in lines:
        if line.startswith("=== FICHIER IGNORE "):
            print(f"[win_run] fichier trop gros, pas rapporté : {line[19:]}", file=sys.stderr)
            continue
        if line.startswith("=== FICHIER "):
            current, chunks = line[12:].strip(), []
            continue
        if current is not None:
            if line.startswith("B64 "):
                chunks.append(line[4:].strip())
            elif line.startswith("=== FIN FICHIER"):
                if opts.out:
                    target = Path(opts.out) / current
                    if ".." not in Path(current).parts and not Path(current).is_absolute():
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_bytes(gzip.decompress(base64.b64decode("".join(chunks))))
                        saved.append(str(target))
                current = None
            continue
        if line.startswith("=== PATCH code ") and not line.endswith(" 0"):
            print("[win_run] les modifications locales ne s'appliquent pas sur la branche envoyée",
                  file=sys.stderr)
            code = 3
        if line.startswith("=== DEBUT ESSAI"):
            inside = True
            continue
        if line.startswith("=== FIN ESSAI code "):
            inside = False
            try:
                code = int(line.rsplit(" ", 1)[1])
            except ValueError:
                code = 2
            continue
        if inside and not opts.raw:
            print(line)
    if saved:
        print(f"[win_run] {len(saved)} fichier(s) rapporté(s) dans {opts.out} : "
              + ", ".join(Path(name).name for name in saved[:40]), file=sys.stderr)
    if code == 2 and not opts.raw:
        steps = [f"{s['name']}: {s.get('conclusion')}" for s in jobs[0].get("steps", [])]
        print("[win_run] l'essai n'a pas tourné jusqu'au bout. Étapes : " + " | ".join(steps),
              file=sys.stderr)
        print("\n".join(lines[-60:]), file=sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
