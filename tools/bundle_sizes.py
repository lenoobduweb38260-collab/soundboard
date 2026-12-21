"""Après PyInstaller : dit ce qui pèse le plus lourd dans l'exe (python tools/bundle_sizes.py)."""
from __future__ import annotations

import ast
import collections
import os
import sys
from pathlib import Path


def main() -> None:
    build = Path(sys.argv[1] if len(sys.argv) > 1 else "build/WTSoundboard")
    tocs = sorted(build.glob("PKG-*.toc"))
    if not tocs:
        print("pas de fichier PKG-*.toc dans", build)
        return
    data = ast.literal_eval(tocs[0].read_text(encoding="utf-8"))
    entries = next(item for item in data if isinstance(item, list))
    groups: collections.Counter[str] = collections.Counter()
    files: list[tuple[int, str]] = []
    for entry in entries:
        dest, src = str(entry[0]), str(entry[1])
        try:
            size = os.path.getsize(src)
        except OSError:
            continue
        top = dest.replace("\\", "/").split("/")[0]
        groups[top.split(".")[0] if "/" not in dest.replace("\\", "/") else top] += size
        files.append((size, dest))
    total = sum(groups.values())
    print(f"total avant compression : {total / 1e6:.0f} Mo, {len(files)} fichiers")
    for name, size in groups.most_common(25):
        print(f"  {size / 1e6:7.1f} Mo  {name}")
    print("plus gros fichiers :")
    for size, dest in sorted(files, reverse=True)[:25]:
        print(f"  {size / 1e6:7.1f} Mo  {dest}")


if __name__ == "__main__":
    main()
