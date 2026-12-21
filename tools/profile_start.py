"""Mesure où part le temps au démarrage de l'appli (à lancer à la main : python tools/profile_start.py)."""
from __future__ import annotations

import cProfile
import io
import pstats
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def main() -> None:
    t0 = time.perf_counter()
    from wt_soundboard.ui import app as app_mod
    print(f"import de l'interface : {time.perf_counter() - t0:.2f} s", flush=True)
    listen = "--listen" in sys.argv
    with tempfile.TemporaryDirectory() as tmp:
        profile = cProfile.Profile()
        t1 = time.perf_counter()
        profile.enable()
        application = app_mod.App(Path(tmp), network=False, listen=listen)
        application.update()
        profile.disable()
        print(f"création de l'appli : {time.perf_counter() - t1:.2f} s", flush=True)
        out = io.StringIO()
        stats = pstats.Stats(profile, stream=out)
        stats.sort_stats("cumulative").print_stats(70)
        print(out.getvalue())
        out = io.StringIO()
        pstats.Stats(profile, stream=out).sort_stats("tottime").print_stats(25)
        print(out.getvalue())
        application.close()


if __name__ == "__main__":
    main()
