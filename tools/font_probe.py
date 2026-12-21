"""Quelle police Windows dessine chaque caractère spécial de l'interface, et en combien de temps."""
from __future__ import annotations

import sys
import time
import tkinter as tk
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def main() -> None:
    chars: dict[str, str] = {}
    for path in sorted((ROOT / "wt_soundboard").rglob("*.py")):
        for ch in path.read_text(encoding="utf-8"):
            if ord(ch) > 0x7E and not ch.isspace():
                chars.setdefault(ch, path.name)
    extra = "►■▲▼◄○◆★☆✓✔✖✗⋯⟳↻⏺⏵⏴🔊🔇🎵🎤💾🗂📂⚡🔔"
    for ch in extra:
        chars.setdefault(ch, "candidat")
    root = tk.Tk()
    root.withdraw()
    families = ["Segoe UI", "Segoe UI Symbol", "Segoe UI Emoji", "Segoe MDL2 Assets",
                "Segoe Fluent Icons"]
    have = set(root.tk.call("font", "families"))
    print("polices présentes :", [f for f in families if f in have], flush=True)
    for number, family in enumerate(families):
        if family not in have:
            continue
        name = f"probe{number}"
        root.tk.call("font", "create", name, "-family", family, "-size", 11)
        t0 = time.perf_counter()
        root.tk.call("font", "measure", name, "Bonjour é è à ç ê œ É « » … ’ 0123")
        first = time.perf_counter() - t0
        rows = []
        for ch in chars:
            t0 = time.perf_counter()
            actual = root.tk.call("font", "actual", name, "-family", "--", ch) if len(ch) == 1 \
                and ord(ch) <= 0xFFFF else "?"
            root.tk.call("font", "measure", name, ch)
            rows.append((ch, str(actual), time.perf_counter() - t0))
        total = sum(r[2] for r in rows)
        same = [r[0] for r in rows if r[1] == family]
        print(f"=== {family} : texte français {first * 1000:.0f} ms ; {len(rows)} caractères "
              f"en {total:.2f} s", flush=True)
        print("  dessinés par la police elle-même :", " ".join(same), flush=True)
        for ch, actual, seconds in rows:
            if actual != family:
                print(f"    U+{ord(ch):05X} {ch} -> {actual} ({seconds * 1000:.0f} ms)", flush=True)
    # coût par police nommée : le même émoji dans 6 polices différentes
    for size in (9, 10, 11, 12, 14, 18):
        name = f"size{size}"
        root.tk.call("font", "create", name, "-family", "Segoe UI", "-size", size)
        t0 = time.perf_counter()
        root.tk.call("font", "measure", name, "\U0001F504")
        print(f"émoji dans une nouvelle police (taille {size}) : "
              f"{(time.perf_counter() - t0) * 1000:.0f} ms", flush=True)
    root.destroy()


if __name__ == "__main__":
    main()
