"""Interface graphique (tkinter)."""

from __future__ import annotations

import logging
import os
import queue
import subprocess
import sys
import threading
import time
import webbrowser
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import cv2

from wt_soundboard import __version__, screen, sync
from wt_soundboard.audio import list_devices
from wt_soundboard.config import TEMPLATE_KINDS, Config, new_template
from wt_soundboard.engine import Engine
from wt_soundboard.inputs import InputManager
from wt_soundboard.nations import NATIONS, nation_label

log = logging.getLogger(__name__)

RELOAD_MODES = {
    "fire_key": "Quand je tire (simple, rien à régler)",
    "screen": "Quand l'indicateur de rechargement apparaît (à calibrer)",
    "both": "Les deux",
}
EVENTS = ["reload", "kill", "hit", "crit", "destroyed", "spotted"]
DEFAULT_DEVICE = "(automatique)"
VBCABLE_URL = "https://vb-audio.com/Cable/"


def open_folder(path) -> None:
    path = str(path)
    if sys.platform.startswith("win"):
        os.startfile(path)  # noqa: S606
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(f"WT Soundboard Auto {__version__}")
        self.geometry("940x780")
        self.minsize(820, 600)
        self.cfg = Config()
        self.cfg.ensure_sound_folders()
        self.engine = Engine(self.cfg)
        self.inputs = InputManager()
        self.ui_queue: queue.Queue = queue.Queue()
        self._save_job = None
        self._vars: dict[str, tk.Variable] = {}
        self._syncing = False
        self._sound_total = 0
        self._github_branch = ""
        self._btn_bg = tk.Button(self).cget("bg")

        style = ttk.Style(self)
        if "vista" in style.theme_names():
            style.theme_use("vista")
        elif "clam" in style.theme_names():
            style.theme_use("clam")
        style.configure("Big.TLabel", font=("Segoe UI", 18, "bold"))
        style.configure("On.TLabel", font=("Segoe UI", 14, "bold"), foreground="#1a7f37")
        style.configure("Off.TLabel", font=("Segoe UI", 14, "bold"), foreground="#b42318")
        style.configure("Hint.TLabel", foreground="#555")
        style.configure("Step.TLabel", font=("Segoe UI", 12, "bold"))

        nb = ttk.Notebook(self)
        nb.pack(fill="both", expand=True, padx=8, pady=8)
        self._build_dashboard(nb)
        self._build_audio(nb)
        self._build_detection(nb)
        self._build_hotkeys(nb)
        self._build_help(nb)

        self.engine.start()
        self._setup_inputs()
        self._refresh_status()
        self._refresh_templates()
        self._refresh_library()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(100, self._poll)
        self.log("Prêt." + ("" if self.inputs.available else
                            " (Raccourcis clavier indisponibles sur ce système)"))
        if self.cfg["auto_sync"]:
            self.after(500, lambda: self._sync_sounds(quiet=True))

    # ================================================================ outils
    def var(self, key: str, kind=tk.StringVar, on_change=None, transform=None) -> tk.Variable:
        v = kind(value=self.cfg[key])

        def changed(*_):
            try:
                value = v.get()
            except (tk.TclError, ValueError):
                return
            if transform:
                value = transform(value)
            self.cfg[key] = value
            self.schedule_save()
            if on_change:
                on_change()

        v.trace_add("write", changed)
        self._vars[key] = v
        return v

    def schedule_save(self) -> None:
        if self._save_job:
            self.after_cancel(self._save_job)
        self._save_job = self.after(400, self._save)

    def _save(self) -> None:
        self._save_job = None
        try:
            self.cfg.save()
        except OSError as exc:
            self.log(f"Sauvegarde impossible : {exc}")

    def log(self, text: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        self.log_text.configure(state="normal")
        self.log_text.insert("end", f"[{stamp}] {text}\n")
        lines = int(self.log_text.index("end-1c").split(".")[0])
        if lines > 400:
            self.log_text.delete("1.0", f"{lines - 400}.0")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def key_picker(self, parent, key_var: tk.StringVar) -> ttk.Frame:
        frame = ttk.Frame(parent)
        ttk.Entry(frame, textvariable=key_var, width=16).pack(side="left")

        def detect():
            if not self.inputs.available:
                messagebox.showinfo("Raccourcis", "Écoute clavier indisponible sur ce système.")
                return
            btn.configure(text="Appuyez…")
            self.inputs.capture_next = lambda name: self.ui_queue.put(("key", (key_var, name, btn)))

        btn = ttk.Button(frame, text="Détecter", command=detect)
        btn.pack(side="left", padx=4)
        ttk.Button(frame, text="✕", width=3, command=lambda: key_var.set("")).pack(side="left")
        return frame

    # ================================================================ onglets
    def _build_dashboard(self, nb: ttk.Notebook) -> None:
        tab = ttk.Frame(nb, padding=(14, 10))
        nb.add(tab, text="🏠 Accueil")

        # --- en-tête : marche / arrêt ---
        top = ttk.Frame(tab)
        top.pack(fill="x")
        self.state_label = ttk.Label(top, text="", style="On.TLabel")
        self.state_label.pack(side="left")
        self.toggle_btn = ttk.Button(top, text="", command=self.engine.toggle)
        self.toggle_btn.pack(side="left", padx=12)
        ttk.Button(top, text="▶ Tester un son", command=self._test_sound).pack(side="right")
        ttk.Button(top, text="■ Stop", command=self.engine.audio.stop_sounds).pack(side="right", padx=6)

        def step(number: int, title: str) -> tuple[ttk.Frame, ttk.Label]:
            frame = ttk.Frame(tab, padding=(0, 8, 0, 0))
            frame.pack(fill="x")
            head = ttk.Frame(frame)
            head.pack(fill="x")
            icon = ttk.Label(head, text="…", style="Step.TLabel", width=3)
            icon.pack(side="left")
            ttk.Label(head, text=f"Étape {number} — {title}", style="Step.TLabel").pack(side="left")
            body = ttk.Frame(frame, padding=(34, 2, 0, 0))
            body.pack(fill="x")
            return body, icon

        # --- étape 1 : micro ---
        body, self.mic_icon = step(1, "Le micro virtuel")
        self.mic_text = ttk.Label(body, text="", wraplength=780, justify="left")
        self.mic_text.pack(anchor="w")
        row = ttk.Frame(body)
        row.pack(anchor="w", pady=(4, 0))
        self.vbcable_btn = ttk.Button(row, text="⬇ Télécharger VB-Cable (gratuit)",
                                      command=lambda: webbrowser.open(VBCABLE_URL))
        self.vbcable_btn.pack(side="left")
        ttk.Button(row, text="🔄 Réessayer", command=self._apply_audio).pack(side="left", padx=6)
        ttk.Label(row, text="Réglages détaillés : onglet « Réglages audio »",
                  style="Hint.TLabel").pack(side="left", padx=6)

        # --- étape 2 : sons ---
        body, self.sound_icon = step(2, "Les sons")
        self.sound_text = ttk.Label(body, text="", wraplength=780, justify="left")
        self.sound_text.pack(anchor="w")
        row = ttk.Frame(body)
        row.pack(anchor="w", pady=(4, 0))
        self.sync_btn = ttk.Button(row, text="🔄 Récupérer les sons depuis GitHub",
                                   command=self._sync_sounds)
        self.sync_btn.pack(side="left")
        ttk.Button(row, text="➕ Ajouter des sons sur GitHub",
                   command=self._open_upload).pack(side="left", padx=6)
        ttk.Button(row, text="📂 Dossier des sons",
                   command=lambda: open_folder(self.cfg.sounds_path)).pack(side="left")
        self.sync_text = ttk.Label(body, text="", style="Hint.TLabel")
        self.sync_text.pack(anchor="w", pady=(2, 0))

        # --- étape 3 : nation ---
        body, self.nation_icon = step(3, "Ta nation")
        self.nation_text = ttk.Label(body, text="", wraplength=780, justify="left")
        self.nation_text.pack(anchor="w")
        grid = ttk.Frame(body)
        grid.pack(anchor="w", pady=(4, 0))
        self.nation_buttons: dict[str, tk.Button] = {}
        for i, key in enumerate(["auto"] + list(NATIONS)):
            label = "🤖 Auto" if key == "auto" else NATIONS[key]
            btn = tk.Button(grid, text=label, width=11, relief="groove", bd=2,
                            command=lambda k=key: self._pick_nation(k))
            btn.grid(row=i // 6, column=i % 6, padx=2, pady=2)
            self.nation_buttons[key] = btn

        # --- en jeu ---
        body, self.play_icon = step(4, "En jeu, c'est automatique")
        self.play_text = ttk.Label(body, text="", wraplength=780, justify="left")
        self.play_text.pack(anchor="w")

        logf = ttk.LabelFrame(tab, text="Ce qui se passe", padding=4)
        logf.pack(fill="both", expand=True, pady=(10, 0))
        self.log_text = tk.Text(logf, height=6, state="disabled", wrap="word")
        sb = ttk.Scrollbar(logf, command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=sb.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

    def _build_audio(self, nb: ttk.Notebook) -> None:
        tab = ttk.Frame(nb, padding=12)
        nb.add(tab, text="⚙ Réglages audio")
        outputs = [DEFAULT_DEVICE] + list_devices("output")
        inputs = [DEFAULT_DEVICE] + list_devices("input")

        def device_combo(parent, key, values):
            v = self.var(key, transform=lambda s: "" if s == DEFAULT_DEVICE else s)
            if not v.get():
                v.set(DEFAULT_DEVICE)
            return ttk.Combobox(parent, textvariable=v, values=values, width=62, state="readonly")

        def volume(parent, key):
            return ttk.Scale(parent, from_=0, to=1.5, length=180,
                             variable=self.var(key, tk.DoubleVar,
                                               on_change=self.engine.audio.set_volumes))

        dev = ttk.LabelFrame(tab, text="Périphériques (cliquez « Appliquer » après modification)",
                             padding=10)
        dev.pack(fill="x")
        ttk.Label(dev, text="Sortie vers le micro virtuel :").grid(row=0, column=0, sticky="w")
        device_combo(dev, "output_device", outputs).grid(row=0, column=1, columnspan=2, sticky="w")
        ttk.Label(dev, text="→ choisissez « CABLE Input (VB-Audio Virtual Cable) », puis "
                            "« CABLE Output » comme micro dans le jeu / Discord.",
                  style="Hint.TLabel", wraplength=560).grid(row=1, column=1, columnspan=2, sticky="w")
        ttk.Label(dev, text="Volume des sons :").grid(row=2, column=0, sticky="w")
        volume(dev, "sound_volume").grid(row=2, column=1, sticky="w")

        ttk.Checkbutton(dev, text="Renvoyer mon vrai micro dans le micro virtuel",
                        variable=self.var("mic_passthrough", tk.BooleanVar)).grid(
            row=3, column=0, columnspan=2, sticky="w", pady=(10, 0))
        ttk.Label(dev, text="Mon micro :").grid(row=4, column=0, sticky="w")
        device_combo(dev, "mic_device", inputs).grid(row=4, column=1, columnspan=2, sticky="w")
        ttk.Label(dev, text="Volume micro :").grid(row=5, column=0, sticky="w")
        volume(dev, "mic_volume").grid(row=5, column=1, sticky="w")

        ttk.Checkbutton(dev, text="M'entendre dans le casque (retour)",
                        variable=self.var("monitor_enabled", tk.BooleanVar)).grid(
            row=6, column=0, columnspan=2, sticky="w", pady=(10, 0))
        ttk.Label(dev, text="Casque :").grid(row=7, column=0, sticky="w")
        device_combo(dev, "monitor_device", outputs).grid(row=7, column=1, columnspan=2, sticky="w")
        ttk.Label(dev, text="Volume retour :").grid(row=8, column=0, sticky="w")
        volume(dev, "monitor_volume").grid(row=8, column=1, sticky="w")
        ttk.Button(dev, text="Appliquer (redémarrer l'audio)",
                   command=self._apply_audio).grid(row=9, column=0, columnspan=2, sticky="w", pady=10)

        play = ttk.LabelFrame(tab, text="Lecture", padding=10)
        play.pack(fill="x", pady=10)
        ttk.Label(play, text="Touche push-to-talk à maintenir :").grid(row=0, column=0, sticky="w")
        self.key_picker(play, self.var("ptt_key")).grid(row=0, column=1, sticky="w")
        ttk.Label(play, text="Délai minimum entre deux sons (s) :").grid(row=1, column=0, sticky="w")
        ttk.Spinbox(play, from_=0, to=120, increment=0.5, width=8,
                    textvariable=self.var("cooldown", tk.DoubleVar)).grid(row=1, column=1, sticky="w")
        ttk.Label(play, text="Chance de jouer à chaque rechargement :").grid(row=2, column=0, sticky="w")
        chance = self.var("chance", tk.DoubleVar)
        cf = ttk.Frame(play)
        cf.grid(row=2, column=1, sticky="w")
        ttk.Scale(cf, from_=0, to=1, length=180, variable=chance).pack(side="left")
        chance_lbl = ttk.Label(cf, width=6)
        chance_lbl.pack(side="left")
        chance.trace_add("write", lambda *_: chance_lbl.configure(text=f"{chance.get():.0%}"))
        chance_lbl.configure(text=f"{chance.get():.0%}")
        ttk.Checkbutton(play, text="Un seul son à la fois",
                        variable=self.var("one_at_a_time", tk.BooleanVar)).grid(
            row=3, column=0, sticky="w")

        lib_tab = ttk.Frame(nb, padding=12)
        nb.add(lib_tab, text="🎵 Sons")
        lib = ttk.LabelFrame(lib_tab, text="Bibliothèque de sons", padding=10)
        lib.pack(fill="both", expand=True)
        ttk.Label(lib, text="Rangez vos sons dans sounds/<nation>/reload/ (wav, ogg, mp3, flac). "
                            "Le dossier « common » sert de secours si une nation n'a aucun son.",
                  style="Hint.TLabel", wraplength=780).pack(fill="x", pady=(0, 8))
        gh = ttk.Frame(lib)
        gh.pack(fill="x", pady=(0, 8))
        ttk.Label(gh, text="Dépôt GitHub des sons :").pack(side="left")
        ttk.Entry(gh, textvariable=self.var("github_repo"), width=40).pack(side="left", padx=4)
        ttk.Checkbutton(gh, text="Récupérer les nouveaux sons au démarrage",
                        variable=self.var("auto_sync", tk.BooleanVar)).pack(side="left", padx=8)
        bar = ttk.Frame(lib)
        bar.pack(fill="x")
        ttk.Button(bar, text="Ouvrir le dossier des sons",
                   command=lambda: open_folder(self.cfg.sounds_path)).pack(side="left")
        ttk.Button(bar, text="Changer de dossier…", command=self._choose_sounds).pack(side="left", padx=6)
        ttk.Button(bar, text="Actualiser", command=self._refresh_library).pack(side="left")
        ttk.Button(bar, text="🔄 Récupérer depuis GitHub",
                   command=self._sync_sounds).pack(side="left", padx=6)
        self.lib_label = ttk.Label(lib, text="", justify="left", style="Hint.TLabel")
        self.lib_label.pack(fill="x", pady=6)

    def _build_detection(self, nb: ttk.Notebook) -> None:
        tab = ttk.Frame(nb, padding=12)
        nb.add(tab, text="⚙ Détection")

        trig = ttk.LabelFrame(tab, text="Déclenchement du son de rechargement", padding=10)
        trig.pack(fill="x")
        mode_var = tk.StringVar(value=self.cfg["reload_mode"])

        def set_mode(*_):
            self.cfg["reload_mode"] = mode_var.get()
            self.schedule_save()

        mode_var.trace_add("write", set_mode)
        radios = ttk.Frame(trig)
        radios.grid(row=0, column=0, columnspan=3, sticky="w")
        for key, label in RELOAD_MODES.items():
            ttk.Radiobutton(radios, text=label, value=key, variable=mode_var).pack(
                side="left", padx=(0, 14))
        ttk.Label(trig, text="Touche de tir :").grid(row=1, column=0, sticky="w", pady=(8, 0))
        self.key_picker(trig, self.var("fire_key", on_change=self._setup_inputs)).grid(row=1, column=1, columnspan=2, sticky="w", pady=(8, 0))
        ttk.Label(trig, text="Délai après le tir (s) :").grid(row=2, column=0, sticky="w")
        ttk.Spinbox(trig, from_=0, to=10, increment=0.05, width=8,
                    textvariable=self.var("fire_delay", tk.DoubleVar)).grid(row=2, column=1, sticky="w")
        battle = tk.BooleanVar(value=self.cfg["battle_detect"] != "off")

        def set_battle(*_):
            self.cfg["battle_detect"] = "auto" if battle.get() else "off"
            self.schedule_save()

        battle.trace_add("write", set_battle)
        ttk.Checkbutton(trig, variable=battle, text=(
            "Jouer seulement en bataille (détecté par l'API du jeu, un modèle « Condition », "
            "ou la souris cachée quand on vise)")).grid(row=3, column=0, columnspan=3,
                                                        sticky="w", pady=(8, 0))

        scan = ttk.LabelFrame(tab, text="Analyse de l'écran", padding=10)
        scan.pack(fill="x", pady=10)
        n_mon = max(1, screen.monitor_count())
        ttk.Label(scan, text="Écran du jeu :").grid(row=0, column=0, sticky="w")
        ttk.Spinbox(scan, from_=1, to=n_mon, width=5,
                    textvariable=self.var("monitor_index", tk.IntVar)).grid(row=0, column=1, sticky="w")
        ttk.Label(scan, text=f"({n_mon} écran(s))", style="Hint.TLabel").grid(row=0, column=2, sticky="w")
        ttk.Label(scan, text="Analyses / seconde :").grid(row=1, column=0, sticky="w")
        ttk.Spinbox(scan, from_=2, to=30, width=5,
                    textvariable=self.var("scan_fps", tk.IntVar)).grid(row=1, column=1, sticky="w")
        ttk.Label(scan, text="Images de confirmation :").grid(row=2, column=0, sticky="w")
        ttk.Spinbox(scan, from_=1, to=10, width=5,
                    textvariable=self.var("confirm_frames", tk.IntVar,
                                          on_change=self.engine.reload_templates)).grid(
            row=2, column=1, sticky="w")

        tpl = ttk.LabelFrame(tab, text="Modèles calibrés (le score en direct doit dépasser le seuil)",
                             padding=10)
        tpl.pack(fill="both", expand=True)
        bar = ttk.Frame(tpl)
        bar.pack(fill="x")
        hk = self.cfg["hotkeys"]["capture"].upper()
        ttk.Button(bar, text=f"📷 Capturer l'écran ({hk})", command=self.engine.request_capture).pack(side="left")
        ttk.Button(bar, text="Capturer dans 5 s", command=self._delayed_capture).pack(side="left", padx=4)
        ttk.Button(bar, text="➕ Nouveau modèle depuis la capture",
                   command=self._new_template).pack(side="left", padx=4)
        self.capture_label = ttk.Label(bar, text="Aucune capture", style="Hint.TLabel")
        self.capture_label.pack(side="left", padx=8)

        cols = ("type", "what", "threshold", "score", "enabled")
        self.tree = ttk.Treeview(tpl, columns=cols, show="headings", height=7, selectmode="browse")
        for col, title, width in [("type", "Type", 230), ("what", "Événement / nation", 160),
                                  ("threshold", "Seuil", 70), ("score", "Score", 70),
                                  ("enabled", "Actif", 60)]:
            self.tree.heading(col, text=title)
            self.tree.column(col, width=width, anchor="w" if col in ("type", "what") else "center")
        self.tree.pack(fill="both", expand=True, pady=6)
        self.tree.bind("<<TreeviewSelect>>", self._on_select_template)

        edit = ttk.Frame(tpl)
        edit.pack(fill="x")
        ttk.Label(edit, text="Seuil :").pack(side="left")
        self.thr_var = tk.DoubleVar(value=0.8)
        ttk.Spinbox(edit, from_=0.3, to=0.99, increment=0.01, width=6,
                    textvariable=self.thr_var).pack(side="left", padx=4)
        ttk.Button(edit, text="Appliquer le seuil", command=self._apply_threshold).pack(side="left")
        ttk.Button(edit, text="Activer / désactiver", command=self._toggle_template).pack(side="left", padx=4)
        ttk.Button(edit, text="Aperçu", command=self._preview_template).pack(side="left")
        ttk.Button(edit, text="Supprimer", command=self._delete_template).pack(side="right")

    def _build_hotkeys(self, nb: ttk.Notebook) -> None:
        tab = ttk.Frame(nb, padding=12)
        nb.add(tab, text="Raccourcis")
        labels = {"capture": "Capturer l'écran (calibration)", "play": "Jouer un son maintenant",
                  "toggle": "Activer / mettre en pause", "next_nation": "Nation suivante (manuel)"}
        for i, (key, label) in enumerate(labels.items()):
            v = tk.StringVar(value=self.cfg["hotkeys"].get(key, ""))

            def changed(*_, k=key, var=v):
                self.cfg["hotkeys"][k] = var.get().strip().lower()
                self.schedule_save()
                self._setup_inputs()

            v.trace_add("write", changed)
            ttk.Label(tab, text=label + " :").grid(row=i, column=0, sticky="w", pady=4)
            self.key_picker(tab, v).grid(row=i, column=1, sticky="w", padx=8)
        ttk.Label(tab, text="Les raccourcis fonctionnent même quand le jeu (ou GeForce Now) est au "
                            "premier plan.", style="Hint.TLabel").grid(
            row=len(labels), column=0, columnspan=2, sticky="w", pady=12)

    def _build_help(self, nb: ttk.Notebook) -> None:
        tab = ttk.Frame(nb, padding=12)
        nb.add(tab, text="Aide")
        text = tk.Text(tab, wrap="word")
        text.insert("1.0", HELP_TEXT)
        text.configure(state="disabled")
        text.pack(fill="both", expand=True)

    # ================================================================ actions
    def _setup_inputs(self) -> None:
        hk = self.cfg["hotkeys"]
        actions = {
            hk.get("capture", ""): self.engine.request_capture,
            hk.get("play", ""): lambda: self.engine.trigger("reload", force=True, source="raccourci"),
            hk.get("toggle", ""): self.engine.toggle,
            hk.get("next_nation", ""): self.engine.cycle_nation,
        }
        self.inputs.configure(actions, self.cfg["fire_key"], self.engine.on_fire)
        self.inputs.start()

    def _test_sound(self) -> None:
        if self.engine.audio.cable is None and self.engine.audio.monitor is None:
            self.log("Audio non démarré : " + (self.engine.audio.error or "inconnu"))
        self.engine.trigger("reload", force=True, source="test")

    def _apply_audio(self) -> None:
        self._save()
        self.engine.restart_audio()
        self._refresh_status()

    def _choose_sounds(self) -> None:
        path = filedialog.askdirectory(initialdir=str(self.cfg.sounds_path))
        if path:
            self.cfg["sounds_dir"] = path
            self.cfg.ensure_sound_folders()
            self.engine.library.root = self.cfg.sounds_path
            self.engine.library.clear_cache()
            self._save()
            self._refresh_library()

    def _delayed_capture(self) -> None:
        self.capture_label.configure(text="Capture dans 5 s… passez sur le jeu !")
        self.after(5000, self.engine.request_capture)

    # ---------------------------------------------------------------- modèles
    def _selected_template(self) -> dict | None:
        sel = self.tree.selection()
        if not sel:
            return None
        return next((t for t in self.cfg["templates"] if t["id"] == sel[0]), None)

    def _on_select_template(self, _evt=None) -> None:
        t = self._selected_template()
        if t:
            self.thr_var.set(t["threshold"])

    def _apply_threshold(self) -> None:
        t = self._selected_template()
        if not t:
            return
        try:
            t["threshold"] = round(float(self.thr_var.get()), 3)
        except (tk.TclError, ValueError):
            return
        self._templates_changed()

    def _toggle_template(self) -> None:
        t = self._selected_template()
        if t:
            t["enabled"] = not t.get("enabled", True)
            self._templates_changed()

    def _delete_template(self) -> None:
        t = self._selected_template()
        if not t or not messagebox.askyesno("Supprimer", "Supprimer ce modèle ?"):
            return
        self.cfg["templates"] = [x for x in self.cfg["templates"] if x["id"] != t["id"]]
        try:
            self.cfg.resolve(t["file"]).unlink()
        except OSError:
            pass
        self._templates_changed()

    def _preview_template(self) -> None:
        t = self._selected_template()
        if not t:
            return
        img = screen.load_image(self.cfg.resolve(t["file"]))
        if img is None:
            messagebox.showerror("Aperçu", "Image introuvable.")
            return
        h, w = img.shape[:2]
        scale = max(1, min(6, 300 // max(w, h, 1)))
        img = cv2.resize(img, (w * scale, h * scale), interpolation=cv2.INTER_NEAREST)
        win = tk.Toplevel(self)
        win.title("Aperçu du modèle")
        photo = tk.PhotoImage(data=screen.to_png_base64(img))
        lbl = ttk.Label(win, image=photo)
        lbl.image = photo
        lbl.pack(padx=10, pady=10)

    def _templates_changed(self) -> None:
        self._save()
        self.engine.reload_templates()
        self._refresh_templates()

    def _refresh_templates(self) -> None:
        selected = self.tree.selection()
        self.tree.delete(*self.tree.get_children())
        short = {"appear": "Rechargement (apparaît)", "disappear": "Rechargement (disparaît)",
                 "nation": "Nation", "gate": "Condition en bataille"}
        for t in self.cfg["templates"]:
            what = nation_label(t.get("nation")) if t["kind"] == "nation" else (
                "—" if t["kind"] == "gate" else t.get("event", "reload"))
            self.tree.insert("", "end", iid=t["id"], values=(
                short.get(t["kind"], t["kind"]), what, f"{t['threshold']:.2f}", "—",
                "oui" if t.get("enabled", True) else "non"))
        for iid in selected:
            if self.tree.exists(iid):
                self.tree.selection_set(iid)

    def _new_template(self) -> None:
        if self.engine.last_capture is None:
            messagebox.showinfo("Calibration",
                                "Faites d'abord une capture : en jeu, appuyez sur "
                                f"{self.cfg['hotkeys']['capture'].upper()} (ou « Capturer dans 5 s »).")
            return
        RegionSelector(self, self.engine.last_capture, self.engine.last_capture_size)

    def add_template(self, spec: dict, crop) -> None:
        screen.save_image(self.cfg.resolve(spec["file"]), crop)
        self.cfg["templates"].append(spec)
        self._templates_changed()
        what = spec["nation"] if spec["kind"] == "nation" else spec["event"]
        self.log(f"Modèle ajouté : {spec['kind']} / {what}. Surveillez son score en direct.")

    # ---------------------------------------------------------------- rafraîchissement
    def _refresh_library(self) -> None:
        counts = self.engine.library.counts()
        parts = []
        for key in list(NATIONS) + ["common"]:
            events = counts.get(key, {})
            total = sum(events.values())
            detail = ", ".join(f"{ev}: {n}" for ev, n in events.items() if n) or "vide"
            name = "Commun (secours)" if key == "common" else NATIONS[key]
            parts.append(f"{name:<20} {total:>3} son(s)  ({detail})")
        self.lib_label.configure(text=f"Dossier : {self.cfg.sounds_path}\n\n" + "\n".join(parts),
                                 font=("Consolas", 9))
        self._sound_total = sum(sum(ev.values()) for ev in counts.values())

    @staticmethod
    def _set(widget, **kw) -> None:
        """Ne met à jour un widget que si ça change (évite le clignotement)."""
        if any(str(widget.cget(k)) != str(v) for k, v in kw.items()):
            widget.configure(**kw)

    def _icon(self, widget, ok: bool | None) -> None:
        self._set(widget, text={True: "✅", False: "❌", None: "⚠️"}[ok])

    def _refresh_status(self) -> None:
        cfg, eng, audio = self.cfg, self.engine, self.engine.audio
        on = cfg["enabled"]
        self._set(self.state_label, text="● ACTIVÉE" if on else "● EN PAUSE (F9)",
                  style="On.TLabel" if on else "Off.TLabel")
        self._set(self.toggle_btn, text="Mettre en pause" if on else "Activer")

        # étape 1 : micro
        if audio.error:
            self._icon(self.mic_icon, False)
            txt = f"Problème avec le son : {audio.error}"
        elif audio.cable is None:
            self._icon(self.mic_icon, False)
            txt = ("Le micro virtuel n'est pas installé. Clique sur « Télécharger VB-Cable », "
                   "installe-le, redémarre le PC, puis relance l'appli.")
        else:
            self._icon(self.mic_icon, True)
            mic = f"ta voix ({audio.mic_name}) passe avec" if audio.mic else "ta voix ne passe PAS avec"
            txt = (f"OK : les sons vont dans le micro virtuel, et {mic}. "
                   "Dans War Thunder / Discord / Windows, choisis « CABLE Output » comme micro.")
        self._set(self.mic_text, text=txt)
        if audio.cable is None and not audio.error:
            self.vbcable_btn.pack(side="left")
        else:
            self.vbcable_btn.pack_forget()

        # étape 2 : sons
        nation = eng.nation
        n_nation = len(eng.library.files(nation, "reload")) if nation else 0
        total = self._sound_total
        if total == 0:
            self._icon(self.sound_icon, False)
            txt = ("Aucun son pour l'instant. Mets tes sons sur GitHub (bouton « Ajouter des sons »), "
                   "puis clique « Récupérer les sons ».")
        elif nation and not eng.library.files(nation, "reload"):
            self._icon(self.sound_icon, None)
            txt = f"{total} son(s) au total, mais aucun pour {nation_label(nation)}."
        else:
            self._icon(self.sound_icon, True)
            txt = f"{total} son(s) au total" + (
                f", dont {n_nation} pour {nation_label(nation)}." if nation else ".")
        self._set(self.sound_text, text=txt)

        # étape 3 : nation
        mode = cfg["nation_mode"]
        selected = "auto" if mode != "manual" else cfg["manual_nation"]
        for key, btn in self.nation_buttons.items():
            active = key == selected
            self._set(btn, relief="sunken" if active else "groove",
                      bg="#2f6fdb" if active else self._btn_bg,
                      fg="white" if active else "black")
        if mode == "manual":
            self._icon(self.nation_icon, True)
            txt = (f"Nation choisie : {nation_label(nation)}. Pense à changer quand tu changes "
                   "de nation (ou appuie sur F10 en jeu).")
        elif nation:
            self._icon(self.nation_icon, True)
            txt = f"Nation détectée toute seule : {nation_label(nation)} ({eng.nation_source})."
        else:
            self._icon(self.nation_icon, None)
            txt = ("Auto : la nation est détectée toute seule si le jeu est installé sur ce PC. "
                   "Avec GeForce Now, clique simplement sur ta nation avant la bataille.")
        self._set(self.nation_text, text=txt)

        # étape 4 : en jeu
        if cfg["reload_mode"] == "fire_key":
            how = (f"Quand tu tires ({cfg['fire_key'].replace('mouse_left', 'clic gauche')}), "
                   "ton char recharge : un son de ta nation part dans ton micro.")
        elif cfg["reload_mode"] == "screen":
            how = "Le son part quand l'indicateur de rechargement calibré apparaît à l'écran."
        else:
            how = "Le son part au tir ou quand l'indicateur de rechargement apparaît."
        if eng.in_battle:
            self._icon(self.play_icon, True)
            state = f"En bataille : OUI ({eng.battle_reason})" if eng.battle_reason else ""
        else:
            self._icon(self.play_icon, None)
            state = f"En bataille : non — {eng.battle_reason}. Les sons attendent la bataille."
        self._set(self.play_text, text=f"{how}\n{state}  ·  F8 = jouer un son, F9 = pause.")

    # ---------------------------------------------------------------- nation / sons
    def _pick_nation(self, key: str) -> None:
        if key == "auto":
            self.cfg["nation_mode"] = "auto"
            self.engine.nation = None
            self.engine.nation_source = ""
        else:
            self.cfg["nation_mode"] = "manual"
            self.cfg["manual_nation"] = key
            self.engine.set_nation(key, "manuel")
        self.schedule_save()
        self._refresh_status()

    def _sync_sounds(self, quiet: bool = False) -> None:
        repo = self.cfg["github_repo"].strip()
        if not repo:
            if not quiet:
                messagebox.showinfo("Sons", "Aucun dépôt GitHub configuré.")
            return
        if self._syncing:
            return
        self._syncing = True
        self.sync_btn.configure(state="disabled")

        def work():
            try:
                stats = sync.sync_sounds(
                    repo, self.cfg.sounds_path, self.cfg["github_branch"],
                    progress=lambda m: self.ui_queue.put(("sync_progress", m)))
                self.ui_queue.put(("sync_done", stats))
            except Exception as exc:  # pas d'internet, dépôt introuvable…
                self.ui_queue.put(("sync_error", str(exc)))

        threading.Thread(target=work, daemon=True).start()

    def _open_upload(self) -> None:
        nation = self.engine.nation or self.cfg["manual_nation"]
        branch = self.cfg["github_branch"] or self._github_branch

        def go(branch: str) -> None:
            webbrowser.open(sync.upload_url(self.cfg["github_repo"], branch, nation))
            self.log(f"Page GitHub ouverte : glisse tes sons pour {nation_label(nation)}, "
                     "clique « Commit changes », puis « Récupérer les sons ».")

        if branch:
            go(branch)
            return

        def work():
            try:
                b, _ = sync.remote_sounds(self.cfg["github_repo"])
            except Exception:
                b = "main"
            self.ui_queue.put(("upload", (go, b)))

        threading.Thread(target=work, daemon=True).start()

    def _poll(self) -> None:
        latest_scores = None
        try:
            while True:
                kind, payload = self.engine.events.get_nowait()
                if kind == "log":
                    self.log(payload)
                elif kind == "scores":
                    latest_scores = payload
                elif kind == "played":
                    msg = f"{payload['file']} ({nation_label(payload['nation'])}, {payload['event']}"
                    msg += f", {payload['source']})" if payload["source"] else ")"
                    self.log("♪ " + msg)
                elif kind == "captured":
                    w, h = payload
                    self.capture_label.configure(
                        text=f"Capture {w}×{h} prise à {time.strftime('%H:%M:%S')}")
                    self.log("Capture d'écran prise. Cliquez « Nouveau modèle depuis la capture ».")
                    self.bell()
                elif kind == "config":
                    self.schedule_save()
        except queue.Empty:
            pass
        try:
            while True:
                kind, payload = self.ui_queue.get_nowait()
                if kind == "key":
                    var, name, btn = payload
                    var.set(name)
                    btn.configure(text="Détecter")
                    self._setup_inputs()
                elif kind == "sync_progress":
                    self.sync_text.configure(text=payload)
                elif kind == "sync_done":
                    self._syncing = False
                    self.sync_btn.configure(state="normal")
                    self.engine.library.clear_cache()
                    self._refresh_library()
                    st = payload
                    msg = (f"Sons à jour ({time.strftime('%H:%M')}) : {st['total']} sur GitHub, "
                           f"{st['downloaded']} nouveau(x)"
                           + (f", {st['removed']} supprimé(s)" if st["removed"] else "") + ".")
                    self.sync_text.configure(text=msg)
                    if st["downloaded"] or st["removed"]:
                        self.log(msg)
                elif kind == "sync_error":
                    self._syncing = False
                    self.sync_btn.configure(state="normal")
                    self.sync_text.configure(text="Impossible de joindre GitHub (internet ?). "
                                                  "Les sons déjà téléchargés restent utilisables.")
                    self.log(f"GitHub : {payload}")
                elif kind == "upload":
                    go, branch = payload
                    self._github_branch = branch
                    go(branch)
        except queue.Empty:
            pass
        if latest_scores:
            for tid, score in latest_scores.items():
                if self.tree.exists(tid):
                    self.tree.set(tid, "score", f"{score:.2f}")
        self._refresh_status()
        self.after(100, self._poll)

    def _on_close(self) -> None:
        self._save()
        self.inputs.stop()
        self.engine.stop()
        self.destroy()


class RegionSelector(tk.Toplevel):
    """Fenêtre de sélection d'une zone sur la capture d'écran."""

    def __init__(self, app: App, image, size):
        super().__init__(app)
        self.app = app
        self.image = image
        self.size = size
        self.title("Nouveau modèle — tracez un rectangle autour de l'élément")
        h, w = image.shape[:2]
        max_w = int(self.winfo_screenwidth() * 0.95) - 300
        max_h = int(self.winfo_screenheight() * 0.8)
        self.scale = min(max_w / w, max_h / h, 1.0)
        disp = cv2.resize(image, (int(w * self.scale), int(h * self.scale)),
                          interpolation=cv2.INTER_AREA) if self.scale < 1 else image
        self.photo = tk.PhotoImage(data=screen.to_png_base64(disp))

        body = ttk.Frame(self, padding=6)
        body.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(body, width=disp.shape[1], height=disp.shape[0],
                                cursor="crosshair", highlightthickness=0)
        self.canvas.create_image(0, 0, image=self.photo, anchor="nw")
        self.canvas.pack(side="left")
        self.rect = None
        self.start = None
        self.box = None
        self.canvas.bind("<ButtonPress-1>", self._press)
        self.canvas.bind("<B1-Motion>", self._drag)
        self.canvas.bind("<ButtonRelease-1>", self._release)

        side = ttk.Frame(body, padding=(10, 0))
        side.pack(side="left", fill="y")
        ttk.Label(side, text="Type de modèle :", font=("Segoe UI", 10, "bold")).pack(anchor="w")
        self.kind = tk.StringVar(value="appear")
        for key, label in TEMPLATE_KINDS.items():
            tk.Radiobutton(side, text=label, value=key, variable=self.kind, wraplength=250,
                           justify="left", anchor="w",
                           command=self._update_form).pack(anchor="w", fill="x", pady=2)
        ttk.Label(side, text="Événement (dossier de sons) :").pack(anchor="w", pady=(10, 0))
        self.event = ttk.Combobox(side, values=EVENTS, width=22)
        self.event.set("reload")
        self.event.pack(anchor="w")
        ttk.Label(side, text="Nation :").pack(anchor="w", pady=(10, 0))
        self.nation = ttk.Combobox(side, values=list(NATIONS.values()), state="readonly", width=22)
        current = app.engine.nation or app.cfg["manual_nation"]
        self.nation.set(NATIONS.get(current, "États-Unis"))
        self.nation.pack(anchor="w")
        ttk.Label(side, text="Seuil (0.5 – 0.95) :").pack(anchor="w", pady=(10, 0))
        self.thr = tk.DoubleVar(value=0.8)
        ttk.Spinbox(side, from_=0.3, to=0.99, increment=0.01, width=8,
                    textvariable=self.thr).pack(anchor="w")
        self.zoom = ttk.Label(side)
        self.zoom.pack(anchor="w", pady=10)
        self.info = ttk.Label(side, text="Tracez un rectangle serré\nautour de l'élément.",
                              style="Hint.TLabel", justify="left")
        self.info.pack(anchor="w")
        ttk.Button(side, text="Enregistrer le modèle", command=self._save).pack(anchor="w", pady=10)
        ttk.Button(side, text="Annuler", command=self.destroy).pack(anchor="w")
        self._update_form()
        self.transient(app)
        self.grab_set()

    def _update_form(self) -> None:
        kind = self.kind.get()
        self.event.configure(state="normal" if kind in ("appear", "disappear") else "disabled")
        self.nation.configure(state="readonly" if kind == "nation" else "disabled")

    def _press(self, e) -> None:
        self.start = (e.x, e.y)
        if self.rect:
            self.canvas.delete(self.rect)
        self.rect = self.canvas.create_rectangle(e.x, e.y, e.x, e.y, outline="#ff2d2d", width=2)

    def _drag(self, e) -> None:
        if self.start and self.rect:
            self.canvas.coords(self.rect, self.start[0], self.start[1], e.x, e.y)

    def _release(self, e) -> None:
        if not self.start:
            return
        x0, y0 = self.start
        x1, y1 = e.x, e.y
        h, w = self.image.shape[:2]
        ax0 = int(max(0, min(x0, x1)) / self.scale)
        ay0 = int(max(0, min(y0, y1)) / self.scale)
        ax1 = int(min(w, max(x0, x1) / self.scale))
        ay1 = int(min(h, max(y0, y1) / self.scale))
        if ax1 - ax0 < 4 or ay1 - ay0 < 4:
            self.info.configure(text="Zone trop petite, recommencez.")
            self.box = None
            return
        self.box = (ax0, ay0, ax1 - ax0, ay1 - ay0)
        crop = self.image[ay0:ay1, ax0:ax1]
        ch, cw = crop.shape[:2]
        z = max(1, min(4, 220 // max(cw, ch)))
        zoomed = cv2.resize(crop, (cw * z, ch * z), interpolation=cv2.INTER_NEAREST)
        if max(zoomed.shape[:2]) > 260:
            f = 260 / max(zoomed.shape[:2])
            zoomed = cv2.resize(zoomed, (int(zoomed.shape[1] * f), int(zoomed.shape[0] * f)))
        self._zoom_photo = tk.PhotoImage(data=screen.to_png_base64(zoomed))
        self.zoom.configure(image=self._zoom_photo)
        self.info.configure(text=f"Zone : {cw}×{ch} px")

    def _save(self) -> None:
        if not self.box:
            messagebox.showwarning("Modèle", "Tracez d'abord un rectangle.", parent=self)
            return
        kind = self.kind.get()
        nation = None
        if kind == "nation":
            nation = next(k for k, v in NATIONS.items() if v == self.nation.get())
        event = (self.event.get().strip().lower().replace(" ", "_") or "reload")
        try:
            thr = float(self.thr.get())
        except (tk.TclError, ValueError):
            thr = 0.8
        region = screen.abs_to_rel(self.box, self.size)
        spec = new_template(kind, region, list(self.size), event=event, nation=nation, threshold=thr)
        x, y, w, h = self.box
        self.app.add_template(spec, self.image[y:y + h, x:x + w].copy())
        self.destroy()


HELP_TEXT = """\
COMMENT ÇA MARCHE ?

Quand tu tires, ton char recharge. À ce moment-là, l'appli joue un son de ta
nation dans ton micro : tes coéquipiers l'entendent, en plus de ta voix.


LA PREMIÈRE FOIS (5 minutes)

1. Installe VB-Cable (bouton sur l'Accueil), puis redémarre le PC.
   C'est un « faux micro » : l'appli y met ta voix + les sons.

2. Dans War Thunder (Options → Voix) ou Discord, choisis « CABLE Output »
   comme micro. Avec GeForce Now : clic droit sur le haut-parleur de Windows →
   Paramètres du son → Entrée → choisis « CABLE Output ».

3. Mets tes sons sur GitHub : bouton « Ajouter des sons sur GitHub » sur l'Accueil.
   Glisse tes fichiers, clique « Commit changes ». Puis, dans l'appli,
   « Récupérer les sons ». Ils sont aussi récupérés à chaque démarrage.

4. Choisis ta nation sur l'Accueil (ou laisse « Auto » si le jeu est installé
   sur ce PC : il la donne tout seul).

C'est tout. Lance une bataille et tire !


TOUCHES

F8 = jouer un son tout de suite · F9 = pause / reprise
F10 = nation suivante · F7 = capture d'écran (réglages avancés)


ÇA NE MARCHE PAS ?

• Mes potes ne m'entendent plus → « Réglages audio » : vérifie « Mon micro ».
• Le son ne part jamais → regarde l'étape 4 de l'Accueil : si elle dit
  « En bataille : non » alors que tu joues, décoche « Jouer seulement en
  bataille » dans l'onglet Détection.
• Trop de sons → « Réglages audio » : augmente le délai entre deux sons,
  ou baisse la chance de jouer.
• Tu parles en push-to-talk → « Réglages audio » : indique ta touche, l'appli
  l'appuiera pendant le son.


AVANCÉ (facultatif)

L'onglet Détection permet aussi de reconnaître des choses à l'écran : l'indicateur
de rechargement, le drapeau de ta nation (pratique avec GeForce Now) ou la
minimap (pour savoir si tu es en bataille). En jeu, appuie sur F7, puis
« Nouveau modèle depuis la capture » et entoure l'élément. Le « Score » doit
dépasser le « Seuil » quand l'élément est visible.
"""


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if sys.platform.startswith("win"):
        try:  # netteté de l'interface sur les écrans haute résolution
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass
    app = App()
    app.mainloop()


if __name__ == "__main__":
    main()
