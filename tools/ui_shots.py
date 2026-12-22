"""Captures d'écran de l'interface : une image PNG par page (et par fenêtre), pour relecture.

    python tools/ui_shots.py DOSSIER [--light] [--scale 1.25] [--pages home,help] [--no-demo]
                                     [--no-dialogs] [--empty] [--size 1060x720] [--no-min]

- Se relance tout seul sous Xvfb s'il n'y a pas d'écran (commande ``xvfb-run``), avec un écran à
  100 % : la fenêtre fait exactement la taille demandée.
- ``--size LxH`` : taille de la fenêtre (1060x720 par défaut ; le minimum de l'appli est 940x640).
- En plus, chaque page est prise une fois à la taille minimum : ``min_<page>.png`` (``--no-min``
  pour s'en passer). C'est là qu'on voit ce qui est coupé.
- L'appli tourne dans un dossier temporaire (jamais dans le dépôt), sans Internet, sans écoute
  du clavier, et avec la vérification « tkinter seulement dans le fil principal ».
- Des données d'essai sont rangées dans ce dossier, sauf avec ``--empty`` : des voix de
  démonstration, des bruitages fabriqués par l'appli, quatre boutons et trois captures.
- Sans ``--pages`` (et sans ``--no-dialogs``) : toutes les fenêtres aussi (enregistreur, éditeur,
  sélecteur de zone, mesure sur la carte avec une fausse carte, mini-fenêtre, corbeilles…).
- Une page plus haute que la fenêtre donne plusieurs images : ``sounds.png``, ``sounds_2.png``…
- Code de sortie 1 si une erreur a été attrapée pendant la visite (elles sont affichées).

Ce fichier contient aussi ``DemoPage`` : une page qui montre tous les widgets communs.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import sys
import tempfile
import time
import tkinter as tk
from pathlib import Path
from tkinter import ttk
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

from wt_soundboard.ui import widgets  # noqa: E402
from wt_soundboard.ui.pages.base import Page  # noqa: E402
from wt_soundboard.ui.theme import px  # noqa: E402

SR = 44100


def demo_sound(seconds: float = 1.6, seed: int = 0) -> np.ndarray:
    """Un faux « mot » : trois bouffées de son entourées de silence (pour la forme d'onde)."""
    rng = np.random.default_rng(seed)
    n = int(SR * seconds)
    t = np.arange(n) / SR
    x = np.zeros(n, np.float32)
    for start, length, freq in ((0.22, 0.28, 180.0), (0.58, 0.34, 240.0), (1.02, 0.30, 150.0)):
        env = np.clip((t - start * seconds / 1.6) / 0.03, 0, 1) * np.clip(
            (start * seconds / 1.6 + length - t) / 0.08, 0, 1)
        x += (env * (0.55 * np.sin(2 * np.pi * (freq + 20 * seed) * t)
                     + 0.25 * np.sin(2 * np.pi * (freq * 2.1) * t)
                     + 0.12 * rng.standard_normal(n))).astype(np.float32)
    return np.clip(x, -1, 1)


class DemoPage(Page):
    """Tous les widgets communs sur une page (sert d'exemple et de banc d'essai)."""

    key = "demo"
    title = "Widgets communs"
    icon = "⭐"
    subtitle = "Page de démonstration : chaque widget du socle, prêt à copier."

    def build(self) -> None:
        app = self.app
        self._phase = 0.0

        # --- états et boutons
        card = self.card("Pastilles d'état et boutons", status="ok",
                         subtitle="Card(title, subtitle=…, status=…) ; StatusDot(parent, genre, texte).")
        self.dots = {}
        kinds = (("ok", "Prêt"), ("error", "Faux micro introuvable"), ("warn", "Aucun son"),
                 ("pause", "En pause"), ("info", "Info"), ("off", "Éteint"), ("busy", "En cours"))
        for group in (kinds[:4], kinds[4:]):  # deux rangées : tout tient à la largeur minimum
            row = ttk.Frame(card.body)
            row.pack(fill="x", pady=(0, px(4)))
            for kind, text in group:
                dot = widgets.StatusDot(row, kind, text)
                dot.pack(side="left", padx=(0, px(18)))
                self.dots[kind] = dot
        row = ttk.Frame(card.body)
        row.pack(fill="x", pady=(px(12), 0))
        ttk.Button(row, text="Bouton").pack(side="left")
        ttk.Button(row, text="▶ Tester un son", style="Accent.TButton").pack(side="left", padx=px(8))
        ttk.Button(row, text="🗑 Supprimer", style="Danger.TButton").pack(side="left")
        ttk.Button(row, text="✏ Modifier", style="Flat.TButton").pack(side="left", padx=px(8))
        ttk.Button(row, text="Petit", style="Small.TButton").pack(side="left")
        ttk.Button(row, text="Un lien  →", style="Link.TButton").pack(side="left", padx=px(12))
        row = ttk.Frame(card.body)
        row.pack(fill="x", pady=(px(12), 0))
        ttk.Button(row, text="🎙 Enregistrer ma voix", style="Big.Accent.TButton").pack(side="left")
        ttk.Button(row, text="📁 Ajouter des fichiers…", style="Big.TButton").pack(
            side="left", padx=px(10))
        row = ttk.Frame(card.body)
        row.pack(fill="x", pady=(px(10), 0))
        self.switch_var = tk.BooleanVar(master=self, value=True)
        ttk.Checkbutton(row, text="Interrupteur", style="Switch.TCheckbutton",
                        variable=self.switch_var).pack(side="left", padx=(0, px(16)))
        self.check_var = tk.BooleanVar(master=self, value=True)
        ttk.Checkbutton(row, text="Case à cocher", variable=self.check_var).pack(side="left")

        # --- vumètres et curseurs
        left, right = self.columns(2)
        card = self.card("Vumètres", parent=left, subtitle="VuMeter(parent).set(niveau entre 0 et 1)")
        self.meters: list[widgets.VuMeter] = []
        for text in ("Micro", "Sons", "Musique"):
            row = ttk.Frame(card.body)
            row.pack(fill="x", pady=px(3))
            ttk.Label(row, text=text, width=9, style="Muted.TLabel").pack(side="left")
            meter = widgets.VuMeter(row, width=220, height=10)
            meter.pack(side="left")
            self.meters.append(meter)
        card = self.card("Curseurs", parent=right, subtitle="Slider(parent, variable, fmt=percent)")
        self.volume = tk.DoubleVar(master=self, value=0.8)
        self.delay = tk.DoubleVar(master=self, value=6.0)
        for text, var, kw in (("Volume", self.volume, {"to": 1.5, "step": 0.05}),
                              ("Délai", self.delay, {"to": 20.0, "fmt": widgets.seconds,
                                                     "step": 0.5})):
            row = ttk.Frame(card.body)
            row.pack(fill="x", pady=px(3))
            ttk.Label(row, text=text, width=8).pack(side="left")
            slider = widgets.Slider(row, var, **kw)
            slider.pack(side="left", fill="x", expand=True)
            setattr(self, f"slider_{text.lower().replace('é', 'e')}", slider)

        # --- forme d'onde
        card = self.card("Forme d'onde", subtitle="Waveform : tire les poignées jaunes pour "
                                                  "choisir le début et la fin ; clic = tête de lecture.")
        self.wave = widgets.Waveform(card.body, height=150)
        self.wave.pack(fill="x")
        self.wave.set_audio(demo_sound(), SR)
        self.wave.set_selection(0.18, 1.36)
        self.wave.set_playhead(0.7)
        self.wave_info = ttk.Label(card.body, text="", style="Muted.TLabel")
        self.wave_info.pack(anchor="w", pady=(px(6), 0))
        self.wave.on_change = lambda a, b: self.wave_info.configure(
            text=f"Sélection : {widgets.seconds(a)} → {widgets.seconds(b)}")
        self.wave.on_seek = self.wave.set_playhead

        # --- nation, événement
        card = self.card("Choix de la nation et de l'événement",
                         subtitle="NationPicker(value=…, command=…) et EventTabs(value=…, command=…)")
        self.picker = widgets.NationPicker(card.body, value="france",
                                           command=lambda key: app.toast(f"Nation : {key}"))
        self.picker.pack(fill="x")
        self.picker.set_badges({"france": "3 sons", "usa": "1 son", "auto": ""})
        ttk.Label(card.body, text="Version compacte (drapeaux seuls) :",
                  style="Muted.TLabel").pack(anchor="w", pady=(px(12), px(4)))
        self.picker_small = widgets.NationPicker(card.body, value="germany", include_auto=False,
                                                 include_common=True, columns=11, flag=(36, 24),
                                                 show_names=False)
        self.picker_small.pack(fill="x")
        self.tabs = widgets.EventTabs(card.body, value="reload",
                                      command=lambda key: app.toast(f"Événement : {key}"))
        self.tabs.pack(anchor="w", pady=(px(12), 0))
        self.tabs.set_counts({"reload": 4, "ready": 0})

        # --- touches
        card = self.card("Choix d'une touche",
                         subtitle="KeyPicker(parent, app, variable) ; mouse=True pour accepter "
                                  "la souris ; compact=True pour une grille de boutons.")
        row = ttk.Frame(card.body)
        row.pack(fill="x")
        ttk.Label(row, text="Jouer un son", width=20).pack(side="left")
        self.key_picker = widgets.KeyPicker(row, app, app.var("hotkeys.play"))
        self.key_picker.pack(side="left", fill="x", expand=True)
        row = ttk.Frame(card.body)
        row.pack(fill="x", pady=(px(8), 0))
        ttk.Label(row, text="Touche pour parler", width=20).pack(side="left")
        self.ptt_picker = widgets.KeyPicker(row, app, app.var("ptt_key"), exclusive=True,
                                            mouse=True)
        self.ptt_picker.pack(side="left", fill="x", expand=True)
        row = ttk.Frame(card.body)
        row.pack(fill="x", pady=(px(8), 0))
        ttk.Label(row, text="Version compacte", width=20).pack(side="left")
        self.pad_key = tk.StringVar(master=self, value="num1")
        self.compact_picker = widgets.KeyPicker(row, app, self.pad_key, compact=True)
        self.compact_picker.pack(side="left")

        # --- textes et champs
        left, right = self.columns(2)
        card = self.card("Textes", parent=left)
        ttk.Label(card.body, text="Title.TLabel", style="Title.TLabel").pack(anchor="w")
        ttk.Label(card.body, text="Subtitle.TLabel", style="Subtitle.TLabel").pack(anchor="w")
        ttk.Label(card.body, text="Strong.TLabel", style="Strong.TLabel").pack(anchor="w")
        ttk.Label(card.body, text="TLabel (texte normal)").pack(anchor="w")
        ttk.Label(card.body, text="Muted.TLabel (secondaire)", style="Muted.TLabel").pack(anchor="w")
        ttk.Label(card.body, text="Small.TLabel (petit)", style="Small.TLabel").pack(anchor="w")
        row = ttk.Frame(card.body)
        row.pack(anchor="w", pady=(px(4), 0))
        for style in ("Ok", "Warn", "Error", "Accent"):
            ttk.Label(row, text=style, style=f"{style}.TLabel").pack(side="left", padx=(0, px(12)))
        ttk.Label(row, text="(.TLabel)", style="Small.TLabel").pack(side="left")
        ttk.Label(card.body, text="1250", style="Huge.TLabel").pack(anchor="w")
        widgets.WrapLabel(card.body, text="WrapLabel : un texte long qui revient à la ligne tout "
                                          "seul quand la fenêtre est étroite, sans rien régler.",
                          style="Muted.TLabel").pack(fill="x")
        card = self.card("Champs", parent=right)
        self.entry_var = tk.StringVar(master=self, value="Rechargez !")
        ttk.Entry(card.body, textvariable=self.entry_var).pack(fill="x")
        self.combo = ttk.Combobox(card.body, state="readonly",
                                  values=["Automatique", "Casque", "Haut-parleurs"])
        self.combo.set("Automatique")
        self.combo.pack(fill="x", pady=px(8))
        self.spin_var = tk.DoubleVar(master=self, value=5.0)
        ttk.Spinbox(card.body, from_=0, to=60, increment=0.5, textvariable=self.spin_var,
                    width=8).pack(anchor="w")
        self.radio_var = tk.StringVar(master=self, value="a")
        row = ttk.Frame(card.body)
        row.pack(anchor="w", pady=(px(8), 0))
        ttk.Radiobutton(row, text="Choix A", value="a", variable=self.radio_var).pack(side="left")
        ttk.Radiobutton(row, text="Choix B", value="b", variable=self.radio_var).pack(side="left")
        ttk.Progressbar(card.body, mode="determinate", value=40).pack(fill="x", pady=(px(8), 0))

        # --- messages et fenêtres
        card = self.card("Messages et petites fenêtres",
                         subtitle="app.toast(texte, genre) ; ask_text, confirm, show_message ; Tooltip")
        row = ttk.Frame(card.body)
        row.pack(fill="x")
        for kind, text in (("info", "Capture gardée : 6 secondes."), ("ok", "Son enregistré."),
                           ("warn", "Ce son est très court."),
                           ("error", "Impossible de lire ce fichier.")):
            ttk.Button(row, text=f"Toast {kind}",
                       command=lambda k=kind, t=text: app.toast(t, k)).pack(side="left", padx=(0, px(8)))
        ttk.Button(row, text="Toast avec Annuler",
                   command=lambda: app.toast("Son mis à la corbeille.", "info", 6000,
                                             action=("Annuler", lambda: app.toast("Son remis.", "ok")))
                   ).pack(side="left")
        row = ttk.Frame(card.body)
        row.pack(fill="x", pady=(px(10), 0))
        self.answer = ttk.Label(card.body, text="", style="Muted.TLabel")
        ttk.Button(row, text="ask_text", command=self.demo_ask).pack(side="left")
        ttk.Button(row, text="confirm", command=self.demo_confirm).pack(side="left", padx=px(8))
        ttk.Button(row, text="show_message", command=self.demo_message).pack(side="left")
        tip = ttk.Button(row, text="Survole-moi (Tooltip)")
        tip.pack(side="left", padx=px(8))
        self.tooltip = widgets.Tooltip(tip, "Une explication courte, qui disparaît toute seule.")
        self.answer.pack(anchor="w", pady=(px(8), 0))

    def demo_ask(self) -> None:
        name = widgets.ask_text(self, "Renommer le son", "Nouveau nom du son :", "Rechargez",
                                ok_text="Renommer")
        self.answer.configure(text=f"ask_text → {name!r}")

    def demo_confirm(self) -> None:
        yes = widgets.confirm(self, "Vider la corbeille", "Supprimer pour de bon les 3 sons de la "
                                                         "corbeille ? Tu ne pourras plus les récupérer.",
                              ok_text="Supprimer", danger=True)
        self.answer.configure(text=f"confirm → {yes!r}")

    def demo_message(self) -> None:
        widgets.show_message(self, "Mise à jour", "La nouvelle version est téléchargée. Ferme "
                                                  "l'appli, puis lance le nouveau fichier.", kind="ok")
        self.answer.configure(text="show_message → fermé")

    def on_tick(self) -> None:
        self._phase += 0.125
        for i, meter in enumerate(self.meters):
            meter.set(abs(math.sin(self._phase * (0.9 + 0.5 * i))) ** 2 * (0.3 + 0.35 * i))
        if self.wave.duration:
            self.wave.set_playhead((self._phase * 0.12) % self.wave.duration)


# ---------------------------------------------------------------- outil de capture
def pump(app: tk.Misc, seconds: float = 0.35) -> None:
    """Laisse l'interface vivre un instant (boucle d'événements à la main)."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.update()
        time.sleep(0.01)


def grab(widget: tk.Misc, path: Path) -> Path:
    """Capture la zone de l'écran occupée par ``widget`` (une fenêtre, en général)."""
    import mss
    import mss.tools

    widget.update_idletasks()
    x, y = max(0, widget.winfo_rootx()), max(0, widget.winfo_rooty())
    w = max(1, min(widget.winfo_width(), widget.winfo_screenwidth() - x))
    h = max(1, min(widget.winfo_height(), widget.winfo_screenheight() - y))
    with mss.MSS() as screen:
        image = screen.grab({"left": x, "top": y, "width": w, "height": h})
        mss.tools.to_png(image.rgb, image.size, output=str(path))
    return path


def close_toplevels(app: tk.Misc) -> None:
    for child in list(app.winfo_children()):
        if isinstance(child, tk.Toplevel) and child.winfo_exists():
            try:
                if isinstance(child, widgets.Dialog):
                    child.cancel()
                else:
                    child.destroy()
            except tk.TclError:
                pass


def shoot_window(app: Any, out: Path, name: str, opener: Callable[[], Any]) -> list[Path]:
    """Appelle ``opener`` (qui ouvre une fenêtre, même bloquante), la capture, puis la ferme."""
    shots: list[Path] = []

    def later() -> None:
        tops = [c for c in app.winfo_children()
                if isinstance(c, tk.Toplevel) and c.winfo_exists() and c.winfo_viewable()
                and not c.wm_overrideredirect()]
        for i, top in enumerate(tops):
            top.lift()
            app.update()
            time.sleep(0.15)
            app.update()
            shots.append(grab(top, out / (f"{name}.png" if i == 0 else f"{name}_{i + 1}.png")))
        close_toplevels(app)

    job = app.after(700, later)
    try:
        opener()
    except Exception as exc:  # noqa: BLE001 - on veut continuer la visite
        app.errors.append(f"fenêtre {name}: {type(exc).__name__}: {exc}")
    pump(app, 1.0)
    try:
        app.after_cancel(job)
    except tk.TclError:
        pass
    close_toplevels(app)
    return shots


def shoot_page(app: Any, out: Path, key: str, max_parts: int = 6) -> list[Path]:
    """Affiche la page ``key`` et la capture ; plusieurs images si elle défile."""
    app.show_page(key)
    pump(app, 0.45)
    shots = [grab(app, out / f"{key}.png")]
    page = app.pages[key]
    scroller = getattr(page, "scroller", None)
    if scroller is not None and scroller.can_scroll():
        canvas = scroller.canvas
        for part in range(2, max_parts + 1):
            before = canvas.yview()
            if before[1] >= 1.0:
                break
            canvas.yview_moveto(before[1] - 0.04 * (before[1] - before[0]))
            pump(app, 0.25)
            shots.append(grab(app, out / f"{key}_{part}.png"))
        scroller.scroll_to_top()
    return shots


def demo_effect(effect: str, seed: int = 0) -> tuple[np.ndarray, int]:
    """Un bruitage fabriqué par l'appli (``fx.generate``) ; un bip si les effets manquent."""
    try:
        from wt_soundboard import fx

        if fx.available(load=True):
            x, sr = fx.generate(effect, seed=seed)
            return fx.normalize(x, sr), sr
    except Exception:  # noqa: BLE001 - outil de capture : on se contente d'un bip
        pass
    return demo_sound(1.0, seed=seed), SR


def add_demo_content(app: Any) -> None:
    """Des sons réalistes : voix de démonstration, bruitages fabriqués par l'appli (fx), quatre
    boutons, trois captures du « son du jeu »."""
    from wt_soundboard import clips

    lib = app.engine.library
    plan = [("usa", "reload", "Rechargez"), ("usa", "reload", "Obus en place"),
            ("usa", "ready", "Canon prêt"), ("france", "reload", "Chargez"),
            ("france", "reload", "On recharge"), ("france", "reload", "Obus engagé"),
            ("germany", "reload", "Nachladen")]
    for i, (nation, event, name) in enumerate(plan):
        lib.add_array(demo_sound(1.2 + 0.1 * i, seed=i), SR, nation, event, name)
    for i, (effect, name) in enumerate((("rechargement", "Rechargement mécanique"),
                                        ("culasse", "Culasse"), ("canon", "Coup de canon"))):
        x, sr = demo_effect(effect, seed=i)
        lib.add_array(x, sr, "common", "reload" if i < 2 else "ready", name)
    for i, (label, effect) in enumerate((("Rire", None), ("Hourra", None), ("Alarme", "alarme"),
                                         ("Explosion", "explosion"))):
        x, sr = demo_effect(effect, seed=i) if effect else (demo_sound(1.0, seed=10 + i), SR)
        path = lib.add_array(x, sr, "pads", "", label)
        app.cfg.add_pad(label=label, file=app.cfg.pad_file(path), key=f"num{i + 1}")
    captures = Path(app.cfg.captures_path)
    captures.mkdir(parents=True, exist_ok=True)
    for i in range(3):
        clips.save_clip(captures / f"Capture {i + 1:02d}.wav", demo_sound(6.0, seed=20 + i), SR)
    app.rebind_inputs()
    app.refresh_library()


def demo_screen(width: int = 1280, height: int = 720) -> np.ndarray:
    """Une fausse photo d'écran (BGR) : une carte quadrillée avec des lettres et des chiffres."""
    from PIL import Image, ImageDraw, ImageFont

    from wt_soundboard.ui import draw

    def font(size: int) -> Any:
        try:
            return ImageFont.load_default(size)
        except TypeError:  # Pillow 10.0 : la police de secours n'a qu'une taille
            return ImageFont.load_default()

    img = np.zeros((height, width, 3), np.uint8)
    img[:] = (64, 92, 78)
    rng = np.random.default_rng(4)
    for _ in range(40):  # des taches de terrain
        cx, cy, r = int(rng.integers(0, width)), int(rng.integers(0, height)), int(rng.integers(20, 90))
        draw.disc(img, (cx, cy), r, (58 + int(rng.integers(0, 20)), 84, 70))
    cell = height // 7
    img[:, ::cell] = (120, 140, 128)  # le quadrillage
    img[:7 * cell + 1:cell] = (120, 140, 128)
    draw.disc(img, (int(width * 0.3), int(height * 0.6)), 7, (40, 40, 220))  # « ping »
    img[height - 90:height - 39, width - 260:width - 39] = (30, 30, 30)
    # les textes : Pillow écrit dans le tableau tel quel, donc les couleurs restent en BGR
    picture = Image.fromarray(img)
    pen = ImageDraw.Draw(picture)
    small = font(15)
    for i in range(0, width // cell + 1):
        pen.text((i * cell + cell // 2 - 6, 5), "ABCDEFGHIJ"[i % 10], fill=(230, 230, 230), font=small)
    for j in range(0, 8):
        pen.text((4, j * cell + cell // 2 - 13), str(j + 1), fill=(230, 230, 230), font=small)
    pen.text((width - 230, height - 79), "RELOAD", fill=(60, 200, 240), font=font(26))
    return np.array(picture)


def shoot_widget(app: Any, out: Path, name: str, opener: Callable[[], Any],
                 closer: Callable[[Any], None]) -> list[Path]:
    """Fenêtre sans bordure (mesure sur la carte, mini-fenêtre) : ouverte, capturée, fermée."""
    try:
        win = opener()
    except Exception as exc:  # noqa: BLE001
        app.errors.append(f"fenêtre {name}: {type(exc).__name__}: {exc}")
        return []
    shots: list[Path] = []
    try:
        pump(app, 0.8)
        if win is not None and win.winfo_exists():
            shots.append(grab(win, out / f"{name}.png"))
    finally:
        try:
            closer(win)
        except Exception as exc:  # noqa: BLE001
            app.errors.append(f"fermeture {name}: {type(exc).__name__}: {exc}")
        pump(app, 0.2)
    return shots


def shoot_dialogs(app: Any, out: Path) -> list[Path]:
    """Toutes les fenêtres de l'appli, avec des données d'essai."""
    shots: list[Path] = []
    shots += shoot_window(app, out, "dialog_recorder", lambda: app.open_recorder())
    shots += shoot_window(app, out, "dialog_editor",
                          lambda: app.open_editor(demo_sound(), SR, name="Rechargez"))
    x, sr = demo_effect("culasse", seed=2)
    shots += shoot_window(app, out, "dialog_editor_effect",
                          lambda: app.open_editor(x, sr, name="Culasse", nation="common"))

    from wt_soundboard.ui.dialogs import mapmeasure, region
    from wt_soundboard.ui.overlay import Overlay

    screen = demo_screen()
    size = (screen.shape[1], screen.shape[0])
    shots += shoot_window(app, out, "dialog_region", lambda: region.open_region(app, screen, size))
    shots += shoot_widget(app, out, "window_mapmeasure",
                          lambda: mapmeasure.MapMeasure(app, screen, (0, 0, *size)),
                          lambda w: w.close())

    def overlay() -> Any:
        win = Overlay(app)
        win.set_content("Artillerie fixe — États-Unis", "400 m", "907")
        win.show([px(40), px(40)])
        return win

    shots += shoot_widget(app, out, "window_overlay", overlay, lambda w: w.close())
    pages = app.pages
    for name, key, method in (("dialog_install_cable", "home", "install_vbcable"),
                              ("dialog_sounds_trash", "sounds", "open_trash"),
                              ("dialog_new_pad", "pads", "new_pad"),
                              ("dialog_captures_trash", "capture", "open_trash")):
        page = pages.get(key)
        if page is not None and hasattr(page, method):
            app.show_page(key)
            pump(app, 0.3)
            shots += shoot_window(app, out, name, getattr(page, method))
    pads = pages.get("pads")
    pad_list = app.cfg.get("pads", []) or []
    if pads is not None and hasattr(pads, "edit") and pad_list:
        shots += shoot_window(app, out, "dialog_edit_pad", lambda: pads.edit(pad_list[0]["id"]))
    app.toasts.clear()
    return shots


def parse_size(text: str) -> tuple[int, int]:
    """« 1060x720 » -> (1060, 720)."""
    try:
        width, height = (int(part) for part in text.lower().replace("×", "x").split("x"))
    except ValueError:
        raise argparse.ArgumentTypeError("taille attendue : LARGEURxHAUTEUR, par exemple 940x640")
    if width < 200 or height < 200:
        raise argparse.ArgumentTypeError("taille trop petite")
    return width, height


def set_size(app: Any, size: tuple[int, int]) -> None:
    """Donne à la fenêtre une taille en pixels « logiques » (multipliée par la taille de l'interface)."""
    app.geometry(f"{px(size[0])}x{px(size[1])}+0+0")
    pump(app, 0.4)


def run(out: Path, *, light: bool = False, scale: float = 1.0, pages: list[str] | None = None,
        demo: bool = True, dialogs: bool = True, empty: bool = False,
        size: tuple[int, int] = (1060, 720), min_shots: bool = True) -> int:
    from wt_soundboard.ui.app import App
    from wt_soundboard.ui.pages import NAV

    out.mkdir(parents=True, exist_ok=True)
    base = Path(tempfile.mkdtemp(prefix="wt_soundboard_shots_"))
    (base / "config.json").write_text(json.dumps(
        {"theme": "light" if light else "dark", "ui_scale": scale, "auto_sync": False,
         "check_updates": False, "config_version": 2}), encoding="utf-8")
    shots: list[Path] = []
    app = App(base, network=False, listen=False, strict_threads=True)
    try:
        set_size(app, size)
        if not empty:
            add_demo_content(app)
        pump(app, 0.6)
        keys = pages or [key for key, _, _ in NAV]
        for key in keys:
            if key in app.pages:
                shots += shoot_page(app, out, key)
        if demo and not pages:
            app.add_page(DemoPage, nav_text="Démonstration", icon="⭐")
            shots += shoot_page(app, out, "demo")
            # messages courts
            app.toast("Son enregistré dans « France ».", "ok")
            app.toast("Son mis à la corbeille.", "info", 6000, action=("Annuler", lambda: None))
            app.toast("Impossible de lire ce fichier : il est abîmé.", "error")
            pump(app, 0.4)
            shots.append(grab(app, out / "demo_toasts.png"))
            app.toasts.clear()
            page = app.pages["demo"]
            for name, opener in (("dialog_ask_text", page.demo_ask),
                                 ("dialog_confirm", page.demo_confirm),
                                 ("dialog_message", page.demo_message)):
                shots += shoot_window(app, out, name, opener)
        if dialogs and not pages:
            shots += shoot_dialogs(app, out)
        if min_shots and size != (940, 640):
            # la taille minimum de la fenêtre : là où une carte en demi-largeur coupe son contenu
            set_size(app, (940, 640))
            for key in (pages or list(app.pages)):
                if key in app.pages:
                    app.show_page(key)
                    pump(app, 0.4)
                    shots.append(grab(app, out / f"min_{key}.png"))
            set_size(app, size)
        app.show_page("home")
        pump(app, 0.2)
    finally:
        errors = list(app.errors) + list(app.thread_violations)
        app.close()
        leftovers = app.live_threads()
        shutil.rmtree(base, ignore_errors=True)
    for shot in shots:
        print(shot)
    for line in errors:
        print("ERREUR :", line, file=sys.stderr)
    if leftovers:
        print("FILS ENCORE VIVANTS :", leftovers, file=sys.stderr)
    return 1 if errors or leftovers else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Captures d'écran de chaque page de l'interface.")
    parser.add_argument("out", type=Path, help="dossier où écrire les PNG")
    parser.add_argument("--light", action="store_true", help="thème clair")
    parser.add_argument("--scale", type=float, default=1.0, help="taille de l'interface (1.25, 1.5…)")
    parser.add_argument("--pages", default="", help="pages à capturer, séparées par des virgules")
    parser.add_argument("--no-demo", action="store_true", help="sans la page de démonstration")
    parser.add_argument("--no-dialogs", action="store_true", help="sans les fenêtres")
    parser.add_argument("--empty", action="store_true", help="sans sons de démonstration")
    parser.add_argument("--size", type=parse_size, default=(1060, 720),
                        help="taille de la fenêtre, LxH (défaut 1060x720 ; minimum de l'appli 940x640)")
    parser.add_argument("--no-min", action="store_true",
                        help="sans les captures à la taille minimum (min_<page>.png)")
    args = parser.parse_args(argv)

    if (sys.platform.startswith("linux") and not os.environ.get("DISPLAY")
            and not os.environ.get("WT_SHOTS_NO_XVFB") and shutil.which("xvfb-run")):
        env = dict(os.environ, WT_SHOTS_NO_XVFB="1")
        # -dpi 96 : écran à 100 %, sinon Xvfb annonce 105 % et la fenêtre n'a pas la taille dite
        cmd = ["xvfb-run", "-a", "-s", "-screen 0 2000x1400x24 -dpi 96", sys.executable,
               str(Path(__file__).resolve()), *(argv if argv is not None else sys.argv[1:])]
        os.execvpe(cmd[0], cmd, env)

    return run(args.out, light=args.light, scale=args.scale,
               pages=[p.strip() for p in args.pages.split(",") if p.strip()] or None,
               demo=not args.no_demo, dialogs=not args.no_dialogs, empty=args.empty,
               size=args.size, min_shots=not args.no_min)


if __name__ == "__main__":
    raise SystemExit(main())
