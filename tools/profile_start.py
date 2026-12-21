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
    if "--pages" in sys.argv:  # coût de mise en page de chaque page, une par une
        real_create = app_mod.App._create_page
        real_layout = app_mod.App._build_layout

        def timed_layout(self):
            real_layout(self)
            a = time.perf_counter()
            self.update_idletasks()
            print(f"  mise en page du cadre : {time.perf_counter() - a:.2f} s", flush=True)

        def timed_create(self, key, title):
            a = time.perf_counter()
            real_create(self, key, title)
            b = time.perf_counter()
            detail = cProfile.Profile() if key in ("help", "artillery") else None
            if detail is not None:
                detail.enable()
            self.update_idletasks()
            if detail is not None:
                detail.disable()
                text = io.StringIO()
                pstats.Stats(detail, stream=text).sort_stats("cumulative").print_stats(18)
                print(text.getvalue(), flush=True)
            c = time.perf_counter()
            page = self.pages[key]
            count = 0
            stack = [page]
            while stack:
                widget = stack.pop()
                count += 1
                stack.extend(widget.winfo_children())
            print(f"  page {key} : création {b - a:.2f} s, mise en page {c - b:.2f} s, "
                  f"{count} widgets", flush=True)

        app_mod.App._create_page = timed_create
        app_mod.App._build_layout = timed_layout
    if sys.platform.startswith("win"):  # détail de l'étape « fenêtre montrée »
        import ctypes

        def timed_theme_window(window):
            a = time.perf_counter()
            window.update_idletasks()
            b = time.perf_counter()
            hwnd = ctypes.windll.user32.GetParent(window.winfo_id())
            c = time.perf_counter()
            value = ctypes.c_int(1)
            result = ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(value), 4)
            d = time.perf_counter()
            print(f"  détail : update_idletasks {b - a:.2f} s, GetParent {c - b:.2f} s, "
                  f"DwmSetWindowAttribute {d - c:.2f} s (code {result})", flush=True)

        real_deiconify = app_mod.App.deiconify

        def timed_deiconify(self):
            a = time.perf_counter()
            real_deiconify(self)
            print(f"  détail : deiconify {time.perf_counter() - a:.2f} s", flush=True)

        app_mod.theme_window = timed_theme_window
        app_mod.App.deiconify = timed_deiconify
    with tempfile.TemporaryDirectory() as tmp:
        profile = cProfile.Profile()
        t1 = time.perf_counter()
        if "--pages" not in sys.argv:
            profile.enable()
        application = app_mod.App(Path(tmp), network=False, listen=listen)
        t2 = time.perf_counter()
        application.update()
        t3 = time.perf_counter()
        if "--pages" in sys.argv:
            print(f"App() : {t2 - t1:.2f} s", flush=True)
            application.close()
            return
        profile.disable()
        print(f"App() : {t2 - t1:.2f} s ; premier affichage (update) : {t3 - t2:.2f} s", flush=True)
        print(f"création de l'appli : {time.perf_counter() - t1:.2f} s", flush=True)
        for step, seconds in application.boot_times:
            print(f"  {seconds:6.2f} s  {step}", flush=True)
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
