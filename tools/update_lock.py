"""Refait ``requirements-lock.txt`` : les versions exactes (avec empreintes) que la CI installe.

    python tools/update_lock.py            # après un changement de requirements.txt
    python tools/update_lock.py --upgrade  # prendre les dernières versions permises (exprès)

L'exe publié et les essais de la CI (``.github/workflows/build.yml``) installent
``pip install --require-hashes -r requirements-lock.txt`` : une nouvelle version d'une
bibliothèque n'entre dans l'exe que quand quelqu'un refait ce fichier, et les essais passent
avec ces mêmes versions. ``requirements.txt`` garde les bornes, pour les développeurs.

Le fichier est calculé pour la machine de l'exe (Windows, Python 3.12), même depuis Linux,
avec l'outil ``uv`` (``pip install uv``). Sans ``--upgrade``, les versions déjà figées sont
gardées tant que requirements.txt les permet.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REQUIREMENTS = ROOT / "requirements.txt"
LOCK = ROOT / "requirements-lock.txt"
# en plus de requirements.txt : la fabrication de l'exe et les essais de la CI
EXTRA = ["pyinstaller", "pytest", "pytest-timeout"]
PLATFORM, PYTHON = "windows", "3.12"  # comme build.yml (windows-latest, python-version 3.12)


def canonical(name: str) -> str:
    """Nom d'une bibliothèque comme pip le compare (« PyAudioWPatch » = « pyaudiowpatch »)."""
    return re.sub(r"[-_.]+", "-", name).lower()


def requirement_names(text: str) -> list[str]:
    """Les bibliothèques nommées dans un requirements.txt (sans commentaires ni conditions)."""
    names = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        match = re.match(r"[A-Za-z0-9][A-Za-z0-9._-]*", line)
        if match:
            names.append(canonical(match.group(0)))
    return names


def pins(text: str) -> dict[str, tuple[str, int]]:
    """Le fichier figé lu : {nom: (version, nombre d'empreintes)}."""
    found: dict[str, tuple[str, int]] = {}
    current = ""
    for line in text.splitlines():
        match = re.match(r"([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s\\;]+)", line)
        if match:
            current = canonical(match.group(1))
            found[current] = (match.group(2), 0)
        elif current and line.strip().startswith("--hash=sha256:"):
            version, hashes = found[current]
            found[current] = (version, hashes + 1)
    return found


def command(upgrade: bool = False) -> list[str]:
    cmd = ["uv", "pip", "compile", "requirements.txt", "-", "--python-platform", PLATFORM,
           "--python-version", PYTHON, "--generate-hashes",
           "--custom-compile-command", "python tools/update_lock.py", "-o", LOCK.name]
    return cmd + (["--upgrade"] if upgrade else [])


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if shutil.which("uv") is None:
        print("Il faut l'outil uv : pip install uv, puis relance.", file=sys.stderr)
        return 2
    done = subprocess.run(command("--upgrade" in args), cwd=ROOT, text=True,
                          input="".join(f"{name}\n" for name in EXTRA))
    if done.returncode == 0:
        print(f"{LOCK.name} refait : {len(pins(LOCK.read_text('utf-8')))} bibliothèques.")
    return done.returncode


if __name__ == "__main__":
    raise SystemExit(main())
