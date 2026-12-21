"""Mesure le temps que met Tk à mesurer chaque caractère spécial de l'interface (police de repli)."""
from __future__ import annotations

import sys
import time
import tkinter as tk
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def main() -> None:
    from wt_soundboard.ui import theme

    chars: dict[str, str] = {}
    for path in sorted((ROOT / "wt_soundboard").rglob("*.py")):
        for ch in path.read_text(encoding="utf-8"):
            if ord(ch) > 0x7E and not ch.isspace():
                chars.setdefault(ch, path.name)
    root = tk.Tk()
    root.withdraw()
    theme.apply(root, "dark", 1.0)
    font = theme.font("body") if hasattr(theme, "font") else "TkDefaultFont"
    t0 = time.perf_counter()
    root.tk.call("font", "measure", font, "Bonjour tout le monde")
    print(f"texte simple : {(time.perf_counter() - t0) * 1000:.1f} ms ; police {font} = "
          f"{root.tk.call('font', 'actual', font)}", flush=True)
    results = []
    for ch, where in chars.items():
        t0 = time.perf_counter()
        root.tk.call("font", "measure", font, ch)
        results.append((time.perf_counter() - t0, ch, where))
    total = sum(r[0] for r in results)
    print(f"{len(results)} caractères spéciaux, {total:.2f} s au total", flush=True)
    for seconds, ch, where in sorted(results, reverse=True)[:40]:
        print(f"  {seconds * 1000:8.1f} ms  U+{ord(ch):04X} {ch!r}  ({where})", flush=True)
    root.destroy()


if __name__ == "__main__":
    main()
