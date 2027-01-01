"""Page « Son du jeu » : garder les dernières secondes de ce que joue le PC, puis les rogner.

L'écoute (``app.capture``, un ``LoopbackCapture``) continue quand la page est cachée : le joueur
est dans son jeu, il appuie sur sa touche, la capture est rangée dans ``captures/`` et un message
le dit. Tout ce qui peut attendre (lancer / arrêter l'écoute, lire ou écrire un fichier) se fait
hors du fil principal avec ``app.run_bg``.
"""

from __future__ import annotations

import logging
import os
import shutil
import time
import tkinter as tk
import uuid
from pathlib import Path
from tkinter import filedialog, ttk
from typing import Any

from wt_soundboard import clips
from wt_soundboard.ui import theme, widgets
from wt_soundboard.ui.pages.base import Page
from wt_soundboard.ui.theme import px
from wt_soundboard.ui.widgets import WrapLabel, key_label

log = logging.getLogger(__name__)

MIN_KEEP = 2.0  # bornes du réglage « Secondes gardées »
MAX_KEEP = 30.0
RETRY_SECONDS = 4.0  # après un échec, nouvel essai de l'écoute
WATCH_MS = 1000  # surveillance de l'écoute (elle tourne aussi page cachée)
MAX_ROWS = 40  # captures affichées (les plus récentes)
SILENT_DB = -60.0  # en dessous : rien ne sortait du PC
TRASH = ".corbeille"
AUDIO_EXTS = (".wav", ".mp3", ".ogg", ".flac")
RETRY_TEXT = "Nouvel essai tout seul dans quelques secondes."
LISTEN_KEY = "capture_listen"  # l'écoute était allumée : on la relance au prochain lancement
RESUME_MS = 1500  # délai avant de relancer l'écoute au démarrage de l'appli
AUTO_DEVICE = "Automatique (celui que Windows utilise)"
FAKE_MIC = "Faux micro (ce que tes coéquipiers entendent)"  # nom montré pour VB-Cable
THE_FAKE_MIC = "le faux micro (ce que tes coéquipiers entendent)"
FILE_TYPES = [("Sons", "*.wav *.mp3 *.ogg *.flac"), ("Tous les fichiers", "*.*")]


def whole_seconds(value: float) -> str:
    return f"{float(value):.0f} s"


def new_name() -> str:
    """Nom d'une nouvelle capture (valide sous Windows : pas de « : »)."""
    return time.strftime("Capture %d-%m-%Y %Hh%Mm%S")


def is_fake_mic(name: str) -> bool:
    """Cette sortie est-elle le faux micro (VB-Cable : « Speakers (VB-Audio…) », « CABLE In… ») ?"""
    if not name:
        return False
    try:
        from wt_soundboard import audio as audio_mod

        return bool(audio_mod.is_virtual_cable_input(str(name)))
    except Exception:  # noqa: BLE001 - module du son absent : on se contente du nom
        low = str(name).lower()
        return "vb-audio" in low or "cable in" in low


def device_label(name: str) -> str:
    """Nom d'une sortie tel qu'on le montre au joueur (le faux micro n'est pas « Speakers »)."""
    return FAKE_MIC if is_fake_mic(name) else str(name)


def device_choices(names: list[str]) -> dict[str, str]:
    """Libellés de la liste « Quel appareil écouter ? » → vrais noms (la config garde le vrai).

    Les vraies sorties d'abord, dans l'ordre donné ; le ou les faux micros à la fin."""
    real = [n for n in names if n and not is_fake_mic(n)]
    fake = [n for n in names if n and is_fake_mic(n)]
    out: dict[str, str] = {}
    for name in real:
        out.setdefault(name, name)
    for i, name in enumerate(fake, 1):
        label = FAKE_MIC if i == 1 else FAKE_MIC.replace("Faux micro", f"Faux micro {i}", 1)
        out[label] = name
    return out


def _clamp_seconds(value: Any) -> float:
    return float(max(MIN_KEEP, min(MAX_KEEP, round(float(value)))))


def _file_seconds(path: Path) -> float | None:
    """Durée d'un fichier son (lecture de l'en-tête seulement) ; None s'il est illisible."""
    try:
        import soundfile as sf  # paresseux : le démarrage de l'appli reste rapide

        info = sf.info(str(path))
        return float(info.frames) / float(info.samplerate) if info.samplerate else None
    except Exception:  # noqa: BLE001 - soundfile lève plusieurs types selon le problème
        return None


def scan_captures(folder: Path, limit: int = MAX_ROWS) -> tuple[list[tuple[Path, float | None]], int]:
    """Captures du dossier, les plus récentes d'abord : ([(fichier, durée)], nombre total)."""
    found: list[tuple[float, Path]] = []
    try:
        for path in folder.iterdir():
            if (path.is_file() and path.suffix.lower() in AUDIO_EXTS
                    and not path.name.startswith(".")):
                found.append((path.stat().st_mtime, path))
    except OSError:
        return [], 0
    found.sort(key=lambda item: (-item[0], item[1].name.lower()))
    return [(path, _file_seconds(path)) for _, path in found[:limit]], len(found)


def scan_trash(folder: Path) -> list[Path]:
    """Captures jetées (``captures/.corbeille/``), les plus récentes d'abord."""
    found: list[tuple[float, Path]] = []
    try:
        for path in (folder / TRASH).iterdir():
            if path.is_file() and path.suffix.lower() in AUDIO_EXTS:
                found.append((path.stat().st_mtime, path))
    except OSError:
        return []
    found.sort(key=lambda item: (-item[0], item[1].name.lower()))
    return [path for _, path in found]


def _copy_new(src: Path, folder: Path) -> Path:
    """Copie ``src`` dans ``folder`` sans jamais rien remplacer (nom, nom_2…)."""
    tmp = folder / f".{uuid.uuid4().hex[:8]}.part"
    try:
        shutil.copyfile(src, tmp)
        for _ in range(50):
            dest = clips.unique_path(folder, clips.safe_stem(src.stem), src.suffix.lower())
            try:
                os.link(tmp, dest)  # refuse d'écraser, même si deux copies tombent en même temps
                return dest
            except FileExistsError:
                continue
            except OSError:
                if not dest.exists():
                    os.rename(tmp, dest)
                    return dest
        raise clips.ClipError(f"Impossible de copier « {src.name} ».")
    finally:
        try:
            tmp.unlink()
        except OSError:
            pass


class NameLabel(ttk.Label):
    """Nom sur une seule ligne, fini par « … » quand il est trop long pour la place donnée."""

    def __init__(self, parent: tk.Misc, text: str, style: str = "Strong.TLabel",
                 font: str = "bold"):
        super().__init__(parent, text=text, style=style, anchor="w")
        self.full_text = text
        self._font = font
        self._width = 0
        self.bind("<Configure>", self._on_configure, add="+")

    def _measure(self, text: str) -> int:
        try:
            return int(self.tk.call("font", "measure", theme.font(self._font), text))
        except tk.TclError:
            return len(text) * px(8)

    def _on_configure(self, event: tk.Event) -> None:
        if abs(event.width - self._width) <= 2:
            return
        self._width = event.width
        text, room = self.full_text, event.width - px(4)
        if self._measure(text) > room:
            while len(text) > 1 and self._measure(text + "…") > room:
                text = text[:-1]
            text = text.rstrip() + "…"
        if str(self.cget("text")) != text:
            self.configure(text=text)


class CapturePage(Page):
    key = "capture"
    title = "Son du jeu"
    icon = "🎧"
    subtitle = ("Garde les répliques que joue ton PC, puis rogne-les et range-les avec tes sons "
                "ou sur un bouton.")

    # ------------------------------------------------------------------ construction
    def build(self) -> None:
        app = self.app
        self._cap_want = False  # le joueur veut l'écoute
        self._cap_op: str | None = None  # "start" ou "stop" en cours dans un fil de travail
        self._cap_restart = False  # à relancer (appareil changé)
        self._cap_retry_at = 0.0
        self._cap_said = ""  # dernier problème déjà annoncé (pas de message en rafale)
        self._cap_stopping = False  # lu par le fil de travail : l'appli se ferme
        self._watch_job: str | None = None
        self._keeping = False
        self._scan_token = 0
        self._shown: list[tuple[str, float | None]] = []
        self._rows: dict[Path, dict[str, Any]] = {}
        self._playing: Path | None = None
        self._play_token = 0
        self._play_end = 0.0
        self._mode: bool | None = None  # la partie haute est construite pour « capture possible »
        self._show_new = False  # après la prochaine relecture : amener la liste à l'écran
        self._opening = False  # une capture est en train de s'ouvrir dans l'éditeur
        self._moved_from: str | None = None  # Windows a changé de sortie : on écoutait celle-ci

        self._seconds = app.var("capture_seconds", tk.DoubleVar, on_change=self._refresh_texts,
                                transform=_clamp_seconds)
        self._key = app.var("hotkeys.save_capture", on_change=self._refresh_texts)
        self._listen_var = tk.BooleanVar(master=self, value=False)
        self._step3: WrapLabel | None = None
        self._state: widgets.StatusDot | None = None
        self._meter: widgets.VuMeter | None = None
        self._switch: ttk.Checkbutton | None = None
        self.keep_button: ttk.Button | None = None
        self.device_button: ttk.Button | None = None
        self.key_picker: widgets.KeyPicker | None = None

        self._top = ttk.Frame(self.body)
        self._top.pack(fill="x")
        self._build_top()

        self.list_card = self.card("Tes captures")
        self.add_button = ttk.Button(self.list_card.actions, text="📁 Ajouter des fichiers…",
                                     style="Small.TButton", command=self.add_files)
        self.folder_button = ttk.Button(self.list_card.actions, text="📁 Ouvrir le dossier",
                                        style="Small.TButton", command=self.open_folder)
        self.folder_button.pack(side="left")
        self.trash_button = ttk.Button(self.list_card.actions, text="🗑 Corbeille",
                                       style="Small.TButton", command=self.open_trash)
        widgets.Tooltip(self.trash_button, "Les captures jetées : tu peux les remettre")
        self._trash_count = 0
        self._place_add_button()
        self._empty = WrapLabel(self.list_card.body, text="", style="Muted.TLabel")
        self._empty.pack(fill="x")
        self._list = ttk.Frame(self.list_card.body)
        self._list.columnconfigure(0, weight=1)
        self._more = WrapLabel(self.list_card.body, text="", style="Small.TLabel")

        WrapLabel(self.body, text="Ces enregistrements sont pour ton usage perso.",
                  style="Small.TLabel").pack(fill="x")
        self._refresh_texts()
        self._wire_own_sounds()
        if app.capture is not None and app.cfg.get(LISTEN_KEY, False):
            self.after(RESUME_MS, self._resume_listening)

    def _wire_own_sounds(self) -> None:
        """Les sons que l'appli joue elle-même au casque (tir, « Canon prêt », petits sons) ne
        doivent pas finir dans les captures : le son donne une copie de chaque bloc à
        ``own_sound_tap`` (``LoopbackCapture.feed_reference``), qui les retire ensuite."""
        feed = getattr(self.app.capture, "feed_reference", None)
        audio = getattr(getattr(self.app, "engine", None), "audio", None)
        if audio is None or not callable(feed) or getattr(audio, "own_sound_tap", None) == feed:
            return
        try:
            audio.own_sound_tap = feed
        except Exception:  # noqa: BLE001 - faux moteur des essais : sans gravité
            log.debug("Copie des sons de l'appli non branchée", exc_info=True)

    def _build_top(self) -> None:
        """Partie haute : le mode d'emploi et l'écoute, ou l'explication si elle est impossible."""
        available = self.app.capture is not None
        if available == self._mode:
            return
        self._mode = available
        for child in self._top.winfo_children():
            widgets.cancel_timers(child)
            child.destroy()
        self._step3 = self._state = self._meter = self._switch = None
        self.keep_button = self.device_button = self.key_picker = None
        if available:
            self._build_listening()
        else:
            self._build_unavailable()
        self._place_add_button()

    def _place_add_button(self) -> None:
        """Le petit « Ajouter des fichiers… » de la liste : inutile quand le gros est déjà au-dessus."""
        button = getattr(self, "add_button", None)
        if button is None:
            return
        if self._mode and not button.winfo_manager():
            button.pack(side="left", padx=(0, px(6)), before=self.folder_button)
        elif not self._mode and button.winfo_manager():
            button.pack_forget()

    def _build_listening(self) -> None:
        app = self.app
        card = self.card("Comment faire", parent=self._top)
        steps = [
            "Dans War Thunder : Options → Son. Monte le volume des voix d'équipage et baisse "
            "le reste.",
            "Lance l'écoute ici, puis joue. Ça marche aussi avec GeForce Now.",
            "",  # rempli par _refresh_texts (touche et nombre de secondes)
        ]
        for i, text in enumerate(steps, 1):
            row = ttk.Frame(card.body)
            row.pack(fill="x", pady=(px(6) if i > 1 else 0, 0))
            ttk.Label(row, text=str(i), style="Accent.TLabel", width=2).pack(side="left", anchor="n")
            label = WrapLabel(row, text=text)
            label.pack(side="left", fill="x", expand=True)
            if i == 3:
                self._step3 = label

        card = self.card("Écoute", parent=self._top)
        self.device_button = ttk.Button(card.actions, text="Changer d'appareil…",
                                        style="Small.TButton", command=self.choose_device)
        self.device_button.pack(side="left")
        row = ttk.Frame(card.body)
        row.pack(fill="x")
        self._switch = ttk.Checkbutton(row, text="Écoute du son du PC", style="Switch.TCheckbutton",
                                       variable=self._listen_var, command=self._switch_clicked)
        self._switch.pack(side="left")
        self._meter = widgets.VuMeter(row, width=170, height=10)
        self._meter.pack(side="right")
        ttk.Label(row, text="Niveau", style="Small.TLabel").pack(side="right", padx=(0, px(8)))
        self._state = widgets.StatusDot(card.body, "off", "Écoute arrêtée.", wrap=True)
        self._state.pack(fill="x", pady=(px(8), 0))

        row = ttk.Frame(card.body)
        row.pack(fill="x", pady=(px(12), 0))
        ttk.Label(row, text="Secondes gardées", width=18).pack(side="left")
        self.seconds_slider = widgets.Slider(row, self._seconds, from_=MIN_KEEP, to=MAX_KEEP,
                                             step=1.0, fmt=whole_seconds, length=220)
        self.seconds_slider.pack(side="left", fill="x", expand=True)

        row = ttk.Frame(card.body)
        row.pack(fill="x", pady=(px(8), 0))
        ttk.Label(row, text="Touche pour garder", width=18).pack(side="left")
        self.key_picker = widgets.KeyPicker(row, app, self._key)
        self.key_picker.pack(side="left", fill="x", expand=True)

        row = ttk.Frame(card.body)
        row.pack(fill="x", pady=(px(14), 0))
        self.keep_button = ttk.Button(row, text="● Garder maintenant", style="Big.Accent.TButton",
                                      command=self.keep_now)
        self.keep_button.pack(side="left")
        self._keep_hint = WrapLabel(row, text="", style="Muted.TLabel")
        self._keep_hint.pack(side="left", fill="x", expand=True, padx=(px(14), 0))

    def _build_unavailable(self) -> None:
        app = self.app
        card = self.card("La capture du son du PC ne marche pas ici", parent=self._top,
                         status="error")
        reason = (app.capture_reason or "La capture du son du PC ne marche pas sur ce PC.").strip()
        WrapLabel(card.body, text=reason).pack(fill="x")
        WrapLabel(card.body, style="Muted.TLabel",
                  text="À la place : enregistre le son du jeu avec un autre logiciel, puis ajoute "
                       "le fichier ici. Tu pourras le rogner et le ranger comme une capture. "
                       "Tu peux aussi enregistrer ta propre voix.").pack(fill="x", pady=(px(6), 0))
        row = ttk.Frame(card.body)
        row.pack(fill="x", pady=(px(12), 0))
        self.add_button_big = ttk.Button(row, text="📁 Ajouter des fichiers…",
                                         style="Accent.TButton", command=self.add_files)
        self.add_button_big.pack(side="left")
        self.voice_button = ttk.Button(row, text="🎙 Enregistrer ma voix", command=self.record_voice)
        self.voice_button.pack(side="left", padx=(px(8), 0))

    # ------------------------------------------------------------------ textes et état
    def _keep_seconds(self) -> float:
        try:
            return _clamp_seconds(self.app.cfg.get("capture_seconds", 6.0))
        except (TypeError, ValueError):
            return 6.0

    def _key_name(self) -> str:
        hotkeys = self.app.cfg.get("hotkeys")
        key = hotkeys.get("save_capture", "") if isinstance(hotkeys, dict) else ""
        return key if isinstance(key, str) else ""

    def _refresh_texts(self) -> None:
        key, secs = self._key_name(), self._keep_seconds()
        press = f"appuie sur {key_label(key)}" if key else "clique sur « Garder maintenant »"
        if self._step3 is not None:
            self._step3.configure(text="Quand tu entends une réplique qui te plaît, "
                                       f"{press} : les {secs:.0f} dernières secondes sont gardées.")
        if self.keep_button is not None:
            self._keep_hint.configure(
                text=f"ou appuie sur {key_label(key)}, même pendant le jeu." if key else
                "Choisis une touche au-dessus pour le faire sans quitter le jeu.")
        if not self._shown:
            self._empty.configure(text=self._empty_text())

    def _empty_text(self) -> str:
        if self.app.capture is None:
            return "Aucun fichier pour l'instant. Ajoute un enregistrement avec « Ajouter des fichiers… »."
        key = self._key_name()
        press = f"appuie sur {key_label(key)}" if key else "clique sur « Garder maintenant »"
        return f"Aucune capture pour l'instant. Lance l'écoute, joue, puis {press}."

    def _refresh_state(self) -> None:
        cap = self.app.capture
        if cap is None or self._state is None:
            return
        running = bool(cap.running)
        if self._listen_var.get() != self._cap_want:
            self._listen_var.set(self._cap_want)
        if self._cap_op == "start":
            kind, text = "busy", "Je lance l'écoute…"
        elif self._cap_op == "stop":
            kind, text = "busy", "J'arrête l'écoute…"
        elif running:
            device = str(getattr(cap, "device", "") or "").strip()
            kind = "ok"
            if is_fake_mic(device) and self.app.cfg.get("capture_device"):
                kind = "warn"  # choisi à la main : il n'y aura pas le jeu, seulement ta voix
                text = (f"J'écoute {THE_FAKE_MIC}, pas ton casque : tes "
                        "captures auront ta voix, pas le jeu. Choisis ton casque avec "
                        "« Changer d'appareil ».")
            elif is_fake_mic(device):
                text = f"J'écoute ce que joue ton PC sur {THE_FAKE_MIC}."
            else:
                text = (f"J'écoute ce que joue ton PC sur « {device} »." if device
                        else "J'écoute ce que joue ton PC.")
        elif self._cap_want:
            problem = str(cap.error or "L'écoute ne démarre pas.").strip()
            kind, text = "error", f"{problem} {RETRY_TEXT}"
        else:
            kind, text = "off", "Écoute arrêtée."
        self._state.set(kind, text)

    # ------------------------------------------------------------------ écoute (marche / arrêt)
    def _switch_clicked(self) -> None:
        self.set_listening(bool(self._listen_var.get()))

    def set_listening(self, on: bool, *, remember: bool = True) -> None:
        """Lance ou arrête l'écoute du son du PC (sans bloquer la fenêtre).

        ``remember`` : le choix est gardé dans la config, et l'écoute repart toute seule au
        prochain lancement de l'appli (sinon F6 en jeu ne garderait rien sans que tu le voies).
        """
        if self.app.capture is None:
            self._cap_want = False
            self._listen_var.set(False)
            self.app.toast(self.app.capture_reason or "La capture du son du PC ne marche pas ici.",
                           "warn", 6000)
            return
        if remember and bool(self.app.cfg.get(LISTEN_KEY, False)) != bool(on):
            self.app.cfg[LISTEN_KEY] = bool(on)
            self.app.schedule_save()
        self._cap_want = bool(on)
        self._cap_retry_at = 0.0
        if not on:
            self._cap_said = ""
            self._moved_from = None  # plus de suivi en cours : rien à annoncer au prochain départ
        self._reconcile()
        self._refresh_state()
        self._arm_watch()

    def _resume_listening(self) -> None:
        """Au lancement de l'appli : l'écoute était allumée la dernière fois, on la relance."""
        if self._cap_stopping or self._cap_want or self.app.capture is None:
            return
        if self.app.cfg.get(LISTEN_KEY, False):
            self.app.log("Écoute du son du PC relancée (elle était allumée la dernière fois).")
            self.set_listening(True, remember=False)

    def _arm_watch(self) -> None:
        if self._watch_job is None and not self._cap_stopping and (self._cap_want or self._cap_op):
            self._watch_job = self.after(WATCH_MS, self._watch)

    def _watch(self) -> None:
        """Surveille l'écoute, page visible ou non : sortie débranchée = on relance."""
        self._watch_job = None
        if self._cap_stopping:
            return
        self._check_health()
        self._reconcile()
        self._refresh_state()
        self._arm_watch()

    def _check_health(self) -> None:
        cap = self.app.capture
        if cap is None or self._cap_op or not self._cap_want:
            return
        if cap.running:
            if self._cap_said:
                self._cap_said = ""
                self.app.toast("L'écoute du son du PC est repartie.", "ok")
            if (getattr(cap, "default_moved", False) is True and not self._cap_restart
                    and not self.app.cfg.get("capture_device")):
                # « Automatique » et Windows a changé de sortie (casque branché) : on suit
                self._moved_from = str(getattr(cap, "device", "") or "")
                self._cap_restart = True
            return
        problem = str(cap.error or "").strip()
        if problem and problem != self._cap_said:
            self._cap_said = problem
            self.app.log(f"Écoute du son du PC : {problem}")
            self.app.toast(f"{problem} {RETRY_TEXT}", "warn", 6000)

    def _reconcile(self) -> None:
        """Met l'écoute dans l'état voulu : une seule commande à la fois, dans un fil de travail."""
        cap = self.app.capture
        if cap is None or self._cap_op or self._cap_stopping:
            return
        running = bool(cap.running)
        if running and (not self._cap_want or self._cap_restart):
            self._cap_op = "stop"
            self._cap_restart = False
            self.app.run_bg(cap.stop, self._op_done, self._op_failed)
        elif self._cap_want and not running:
            if time.monotonic() < self._cap_retry_at:
                return
            self._cap_op = "start"
            self._cap_restart = False
            self._wire_own_sounds()
            cap.seconds = max(MAX_KEEP, self._keep_seconds())  # de la marge : le curseur peut bouger
            cap.device_name = self.app.cfg.get("capture_device", "") or None

            def work() -> None:
                cap.start()
                if self._cap_stopping:  # l'appli s'est fermée pendant le démarrage
                    cap.stop()

            self.app.run_bg(work, self._op_done, self._op_failed)

    def _op_done(self, _result: Any = None) -> None:
        op, self._cap_op = self._cap_op, None
        cap = self.app.capture
        if op == "start" and cap is not None and not cap.running:
            self._cap_retry_at = time.monotonic() + RETRY_SECONDS
        elif op == "start" and cap is not None and self._moved_from is not None:
            before, self._moved_from = self._moved_from, None
            now = str(getattr(cap, "device", "") or "")
            if now and now != before:
                text = (f"L'écoute passe sur « {device_label(now)} » : c'est là que Windows "
                        "envoie le son maintenant.")
                self.app.log(text)
                self.app.toast(text, "info", 5000)
        self._check_health()
        self._reconcile()
        self._refresh_state()
        self._arm_watch()

    def _op_failed(self, exc: BaseException) -> None:
        op, self._cap_op = self._cap_op, None
        log.warning("Écoute du son du PC : %s impossible", op, exc_info=exc)
        self._cap_retry_at = time.monotonic() + RETRY_SECONDS
        text = "L'écoute du son du PC ne démarre pas." if op == "start" else \
            "L'écoute du son du PC ne s'arrête pas."
        if text != self._cap_said:
            self._cap_said = text
            self.app.toast(f"{text} {RETRY_TEXT}" if self._cap_want else text,
                           "error", 6000)
        self._refresh_state()
        self._arm_watch()

    # ------------------------------------------------------------------ choix de l'appareil
    def choose_device(self) -> None:
        cap = self.app.capture
        if cap is None:
            return
        if self.device_button is not None:
            self.device_button.state(["disabled"])

        def done(names: Any) -> None:
            if self.device_button is not None:
                self.device_button.state(["!disabled"])
            self._device_dialog([str(n) for n in (names or [])])

        def failed(exc: BaseException) -> None:
            log.warning("Liste des appareils impossible", exc_info=exc)
            done([])

        self.app.run_bg(type(cap).devices, done, failed, busy_text="Je cherche tes appareils…")

    def _device_dialog(self, names: list[str]) -> None:
        app = self.app
        current = str(app.cfg.get("capture_device", "") or "")
        if current and current not in names:
            names = names + [current]
        labels = device_choices(names)  # libellé montré → vrai nom gardé dans la config
        values = [AUTO_DEVICE] + list(labels)
        shown = next((label for label, name in labels.items() if name == current), current)
        dlg = widgets.Dialog(self, "Quel appareil écouter ?")
        WrapLabel(dlg.body, wraplength=px(420),
                  text="L'appli garde le son qui sort de cet appareil (casque, haut-parleurs…). "
                       "Laisse « Automatique » si tu ne sais pas.").pack(fill="x")
        choice = tk.StringVar(master=dlg, value=shown or AUTO_DEVICE)
        combo = ttk.Combobox(dlg.body, state="readonly", values=values, textvariable=choice,
                             width=46)
        combo.pack(fill="x", pady=(px(12), 0))
        if len(values) == 1:
            WrapLabel(dlg.body, style="Muted.TLabel", wraplength=px(420),
                      text="Je ne trouve aucun autre appareil pour l'instant.").pack(
                fill="x", pady=(px(8), 0))
        if any(is_fake_mic(name) for name in labels.values()):
            WrapLabel(dlg.body, style="Muted.TLabel", wraplength=px(420),
                      text="Le faux micro, c'est ce que tes coéquipiers entendent : ta voix et les "
                           "sons de l'appli. Le jeu n'y est pas : ne le choisis pas pour garder "
                           "des répliques.").pack(fill="x", pady=(px(8), 0))

        def accept() -> None:
            picked = choice.get()
            dlg.close("" if picked == AUTO_DEVICE else labels.get(picked, picked))

        dlg.add_button("Enregistrer", accept, style="Accent.TButton")
        dlg.add_button("Annuler", dlg.cancel)
        dlg.combo, dlg.var, dlg.accept = combo, choice, accept  # type: ignore[attr-defined]
        dlg.labels = labels  # type: ignore[attr-defined]
        result = dlg.wait()
        if result is None or result == current:
            return
        app.cfg["capture_device"] = result
        app.sync_vars()
        app.schedule_save()
        cap = app.capture
        if cap is not None and (cap.running or self._cap_op):
            self._cap_restart = True  # l'écoute repart sur le nouvel appareil
        self._reconcile()
        self._refresh_state()
        self._arm_watch()
        app.toast("C'est noté. L'écoute utilisera cet appareil.", "ok")

    # ------------------------------------------------------------------ garder
    def _in_front(self) -> bool:
        """Tu vois cette page en ce moment : elle est affichée ET la fenêtre est devant (pas
        réduite pendant que tu joues)."""
        if not self.visible:
            return False
        try:
            return self.app.focus_displayof() is not None
        except (tk.TclError, KeyError):
            return True

    def _beep(self, what: str) -> None:
        """Petit son dans le casque pour F6 en jeu : « keep » (gardé) ou « keep_fail » (rien
        gardé). Le socle ne le joue que si la fenêtre n'est pas devant (sinon le message suffit)."""
        feedback = getattr(self.app, "_feedback", None)
        if callable(feedback):
            try:
                feedback(what)
            except Exception:  # noqa: BLE001 - un petit son raté ne doit rien casser
                log.debug("Petit son « %s » raté", what, exc_info=True)

    def keep_now(self) -> None:
        """Range les dernières secondes dans ``captures/`` (bouton ou raccourci, page cachée ou non)."""
        app = self.app
        cap = app.capture
        see = None if self.visible else ("Voir", lambda: app.show_page("capture"))
        if cap is None:
            reason = app.capture_reason or "La capture du son du PC ne marche pas ici."
            app.toast(f"Rien n'est gardé. {reason}", "warn", 6000)
            self._beep("keep_fail")
            return
        if not cap.running:
            problem = str(cap.error or "").strip() or (self._cap_said if self._cap_want else "")
            if self._cap_want and problem:  # panne connue : on la dit, pas « L'écoute démarre »
                app.toast(f"Rien n'est gardé : {problem} {RETRY_TEXT}", "warn", 7000)
            elif self._cap_want:
                app.toast("L'écoute démarre. Réessaie dans un instant.", "warn")
            else:
                # éteinte : rien à garder cette fois. On l'allume (et on le garde : sinon le
                # premier appui serait perdu à chaque lancement), mais on le dit clairement, avec
                # de quoi l'arrêter. Page cachée : le message attend que tu reviennes.
                app.log("Rien n'est gardé : l'écoute du son du PC était arrêtée. Je l'allume, "
                        "elle se rallumera à chaque lancement.")
                app.toast("Rien n'est gardé cette fois : l'écoute du son du PC était arrêtée. "
                          "Je viens de l'allumer : la prochaine fois, ce sera gardé. Elle se "
                          "rallumera à chaque lancement de l'appli.", "warn",
                          8000 if self._in_front() else 0,
                          action=("Arrêter l'écoute", lambda: self.set_listening(False)))
                self.set_listening(True)
            self._beep("keep_fail")
            return
        if self._keeping:
            return
        self._keeping = True
        seconds = self._keep_seconds()
        folder = app.cfg.captures_path
        stem = new_name()

        def work() -> tuple[str, Path | None, float, str]:
            device = str(getattr(cap, "device", "") or "").strip()  # ce qui a été écouté
            x, sr = cap.snapshot(seconds)
            if len(x) == 0 or not sr:
                return "empty", None, 0.0, device
            if clips.peak_level_db(x) <= SILENT_DB:
                return "silent", None, 0.0, device
            try:
                folder.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise clips.ClipError("Impossible d'écrire dans le dossier des captures "
                                      f"({exc.strerror or exc}).") from exc
            out = clips.save_clip(clips.unique_path(folder, stem), x, int(sr), overwrite=False)
            return "ok", out, len(x) / float(sr), device

        def done(result: tuple[str, Path | None, float, str]) -> None:
            self._keeping = False
            state, out, length, device = result
            # (après la copie du son : le petit son ne peut pas finir dans cette capture)
            self._beep("keep" if state == "ok" and out is not None else "keep_fail")
            if state == "empty":
                app.toast("Il n'y a encore rien à garder : l'écoute vient de démarrer.", "warn")
            elif state == "silent":
                app.toast(self._silent_text(device), "warn", 8000, action=see)
            elif out is not None:
                app.log(f"Son du jeu gardé : {out.name}")
                self._show_new = True
                if self.visible:
                    app.toast(f"Gardé : {widgets.seconds(length)}. Clique sur « Rogner et ranger ».",
                              "ok", 5000)
                else:
                    app.toast(f"Gardé : {widgets.seconds(length)}. Ça t'attend dans « Son du jeu ».",
                              "ok", 6000, action=see)
                self.reload()

        def failed(exc: BaseException) -> None:
            self._keeping = False
            log.warning("Capture non enregistrée", exc_info=exc)
            self._beep("keep_fail")
            app.toast(f"La capture n'est pas gardée. {app.error_text(exc)}", "error", 6000)

        app.run_bg(work, done, failed)

    def _silent_text(self, device: str) -> str:
        """« Rien entendu » : dit QUELLE sortie a été écoutée et où en changer (le jeu peut sortir
        ailleurs, par exemple dans un casque branché après coup)."""
        where = THE_FAKE_MIC if is_fake_mic(device) else (f"« {device} »" if device else "ton PC")
        how = ("choisis-le avec « Changer d'appareil »" if self.visible else
               "choisis-le dans « Son du jeu », avec « Changer d'appareil »")
        return (f"Rien n'est gardé : je n'ai rien entendu sur {where}. Si ton jeu sort ailleurs "
                f"(un casque, par exemple), {how}.")

    # ------------------------------------------------------------------ liste des captures
    def reload(self) -> None:
        """Relit le dossier des captures (hors du fil principal) puis refait la liste."""
        self._scan_token += 1
        token = self._scan_token
        folder = self.app.cfg.captures_path

        def work() -> tuple[list[tuple[Path, float | None]], int, int]:
            items, total = scan_captures(folder)
            return items, total, len(scan_trash(folder))

        def done(result: tuple[list[tuple[Path, float | None]], int, int]) -> None:
            if token == self._scan_token:
                items, total, binned = result
                self._show_trash_button(binned)
                self._fill(items, total)

        self.app.run_bg(work, done, lambda exc: log.warning(
            "Lecture du dossier des captures impossible", exc_info=exc))

    def _show_trash_button(self, count: int) -> None:
        """« 🗑 Corbeille (n) » : seulement quand des captures ont été jetées."""
        self._trash_count = count
        if count:
            self.trash_button.configure(text=f"🗑 Corbeille ({count})")
            if not self.trash_button.winfo_manager():
                self.trash_button.pack(side="left", padx=(px(6), 0))
        elif self.trash_button.winfo_manager():
            self.trash_button.pack_forget()

    def _show_list(self) -> None:
        """Amène la capture la plus récente à l'écran, en défilant le moins possible."""
        scroller = self.scroller
        if scroller is None or not self.visible or not self._rows:
            return
        first = next(iter(self._rows.values()))["edit"]
        scroller.update_idletasks()
        try:
            bottom = first.winfo_rooty() - scroller.inner.winfo_rooty() + first.winfo_height()
            view = scroller.canvas.winfo_height()
            total = max(1, scroller.inner.winfo_reqheight())
            if bottom > scroller.canvas.canvasy(0) + view:
                scroller.canvas.yview_moveto(max(0.0, (bottom + px(16) - view) / total))
        except tk.TclError:
            pass

    def _fill(self, items: list[tuple[Path, float | None]], total: int) -> None:
        shown = [(str(path), length) for path, length in items]
        self.list_card.set_title(f"Tes captures ({total})" if total else "Tes captures")
        if self._show_new and self.visible:  # (page cachée : ce sera fait quand elle s'affichera)
            self._show_new = False
            self.after_idle(self._show_list)
        if shown == self._shown and (items or self._empty.winfo_manager()):
            return
        self._shown = shown
        for child in self._list.winfo_children():
            widgets.cancel_timers(child)
            child.destroy()
        self._rows = {}
        if self._playing is not None and all(path != self._playing for path, _ in items):
            self._stop_listen()
        if not items:
            self._list.pack_forget()
            self._more.pack_forget()
            self._empty.configure(text=self._empty_text())
            self._empty.pack(fill="x")
            return
        self._empty.pack_forget()
        self._list.pack(fill="x")
        for i, (path, length) in enumerate(items):
            self._add_row(i, path, length)
        hidden = total - len(items)
        if hidden > 0:
            self._more.configure(text=f"… et {hidden} plus anciennes, à retrouver avec "
                                      "« Ouvrir le dossier ».")
            self._more.pack(fill="x", pady=(px(8), 0))
        else:
            self._more.pack_forget()

    def _add_row(self, index: int, path: Path, length: float | None) -> None:
        box = self._list
        row = index * 2
        if index:
            ttk.Frame(box, style="Line.TFrame", height=1).grid(
                row=row - 1, column=0, columnspan=5, sticky="ew", pady=px(3))
        name = NameLabel(box, path.stem)
        name.grid(row=row, column=0, sticky="ew", padx=(0, px(8)))
        widgets.Tooltip(name, path.name)
        readable = length is not None
        ttk.Label(box, text=widgets.seconds(length) if readable else "illisible",
                  style="Muted.TLabel" if readable else "Warn.TLabel").grid(
            row=row, column=1, sticky="e", padx=(0, px(10)))
        listen = ttk.Button(box, text="▶ Écouter", style="Flat.TButton", width=10,
                            command=lambda p=path: self.listen(p))
        listen.grid(row=row, column=2)
        widgets.Tooltip(listen, "Écouter dans ton casque seulement")
        edit = ttk.Button(box, text="✏ Rogner et ranger", command=lambda p=path: self.edit(p))
        edit.grid(row=row, column=3, padx=px(6))
        widgets.Tooltip(edit, "Rogner, puis ranger dans tes sons ou sur un bouton "
                              "(dans « Sert à », choisis « Un bouton (page Boutons) »)")
        trash = ttk.Button(box, text="🗑 Jeter", style="Flat.TButton",
                           command=lambda p=path: self.trash(p))
        trash.grid(row=row, column=4)
        widgets.Tooltip(trash, "Mettre à la corbeille (tu peux annuler)")
        if not readable:
            listen.state(["disabled"])
            edit.state(["disabled"])
        self._rows[path] = {"listen": listen, "edit": edit, "trash": trash, "name": name}
        if path == self._playing:
            listen.configure(text="⏹ Arrêter")

    # ------------------------------------------------------------------ écouter / rogner / jeter
    def _set_playing(self, path: Path | None) -> None:
        old = self._rows.get(self._playing) if self._playing is not None else None
        if old is not None:
            old["listen"].configure(text="▶ Écouter")
        self._playing = path
        self._play_end = 0.0
        new = self._rows.get(path) if path is not None else None
        if new is not None:
            new["listen"].configure(text="⏹ Arrêter")

    def _stop_listen(self) -> None:
        if self._playing is None:
            return
        self._play_token += 1
        self._set_playing(None)
        try:
            self.app.engine.audio.stop_preview()
        except Exception:  # noqa: BLE001 - le son peut être en cours de redémarrage
            log.warning("Arrêt de l'écoute impossible", exc_info=True)

    def listen(self, path: Path) -> None:
        """Fait écouter une capture dans le casque seulement (un deuxième clic arrête)."""
        if self._playing == path:
            self._stop_listen()
            return
        self._play_token += 1
        token = self._play_token
        self._set_playing(path)
        audio = self.app.engine.audio

        def work() -> tuple[float, str]:
            x, sr = clips.load_clip(path)
            length = audio.preview(x, sr)
            return float(length or 0.0), str(getattr(audio, "preview_error", "") or "")

        def done(result: tuple[float, str]) -> None:
            if token != self._play_token:
                return
            length, problem = result
            if length <= 0:
                self._set_playing(None)
                self.app.toast(problem or "Impossible d'écouter : je ne trouve pas ton casque.",
                               "warn", 6000)
                return
            self._play_end = time.monotonic() + length

        def failed(exc: BaseException) -> None:
            if token == self._play_token:
                self._set_playing(None)
            self.app.toast(self.app.error_text(exc), "error", 6000)

        self.app.run_bg(work, done, failed)

    def edit(self, path: Path) -> None:
        """« Rogner et ranger » : ouvre l'éditeur sur la capture."""
        if self._opening:  # double clic : une seule fenêtre
            return
        self._opening = True
        self._stop_listen()
        app = self.app

        def done(result: tuple[Any, int]) -> None:
            self._opening = False
            x, sr = result
            if len(x) == 0:
                app.toast("Cette capture est vide.", "warn")
                return
            try:
                dlg = app.open_editor(x, sr, name=self._nice_name(path), on_saved=self._stored)
                if dlg is not None:  # la capture reste dans « Tes captures » : rien n'est perdu
                    dlg.always_confirm = False
            except Exception as exc:  # noqa: BLE001 - une fenêtre cassée ne doit pas rester muette
                log.exception("L'éditeur ne s'ouvre pas")
                app.toast(f"L'éditeur ne s'ouvre pas. {app.error_text(exc)}", "error", 6000)

        def failed(exc: BaseException) -> None:
            self._opening = False
            app.toast(app.error_text(exc), "error", 6000)
            self.reload()  # le fichier a peut-être disparu

        app.run_bg(lambda: clips.load_clip(path), done, failed, busy_text="J'ouvre la capture…")

    @staticmethod
    def _nice_name(path: Path) -> str:
        stem = path.stem
        return "Réplique" if stem.lower().startswith("capture ") else stem

    def _stored(self, dest: Any) -> None:
        self.app.log(f"Capture rangée : {getattr(dest, 'name', dest)}")

    def trash(self, path: Path) -> None:
        """Met une capture à la corbeille (``captures/.corbeille/``) ; « Annuler » la remet."""
        if self._playing == path:
            self._stop_listen()
        app = self.app
        folder = app.cfg.captures_path
        try:
            bin_dir = folder / TRASH
            bin_dir.mkdir(parents=True, exist_ok=True)
            dest = clips.unique_path(bin_dir, path.stem, path.suffix)
            path.rename(dest)
        except OSError as exc:
            log.warning("Mise à la corbeille impossible : %s", exc)
            app.toast(f"Impossible de jeter « {path.stem} ». Le fichier sert peut-être ailleurs.",
                      "error", 6000)
            self.reload()
            return

        def undo() -> None:
            try:
                back = clips.unique_path(folder, path.stem, path.suffix)
                dest.rename(back)
            except OSError as exc:
                log.warning("Récupération impossible : %s", exc)
                app.toast("Impossible de récupérer cette capture.", "error", 6000)
            else:
                app.toast("Capture remise.", "ok")
            self.reload()

        app.toast("Capture mise à la corbeille.", "info", 7000, action=("Annuler", undo))
        self.reload()

    def open_trash(self) -> None:
        """Fenêtre « Captures jetées » : les remettre dans la liste, ou ouvrir le dossier."""
        folder = self.app.cfg.captures_path
        self.app.run_bg(lambda: scan_trash(folder), self._trash_dialog,
                        lambda exc: log.warning("Corbeille des captures illisible", exc_info=exc))

    def _trash_dialog(self, items: list[Path]) -> None:
        app = self.app
        folder = app.cfg.captures_path
        dlg = widgets.Dialog(self, "Captures jetées")
        WrapLabel(dlg.body, wraplength=px(440),
                  text="Elles ne sont pas effacées. « Remettre » les ramène dans « Tes captures ».").pack(
            fill="x")
        box = ttk.Frame(dlg.body)
        box.pack(fill="x", pady=(px(12), 0))
        box.columnconfigure(0, weight=1)
        empty = WrapLabel(dlg.body, style="Muted.TLabel", wraplength=px(440),
                          text="La corbeille des captures est vide.")
        dlg.rows = {}  # type: ignore[attr-defined]

        def put_back(path: Path) -> None:
            try:
                back = clips.unique_path(folder, path.stem, path.suffix)
                path.rename(back)
            except OSError as exc:
                log.warning("Capture non remise : %s", exc)
                app.toast(f"Impossible de remettre « {path.stem} ».", "error", 6000)
            else:
                app.toast(f"« {back.stem} » est revenue dans tes captures.", "ok")
            for widget in dlg.rows.pop(path, ()):  # type: ignore[attr-defined]
                widget.destroy()
            if not dlg.rows:  # type: ignore[attr-defined]
                empty.pack(fill="x", pady=(px(8), 0))
            self.reload()

        shown = items[:MAX_ROWS]
        for i, path in enumerate(shown):
            name = NameLabel(box, path.stem, style="TLabel", font="body")
            name.grid(row=i, column=0, sticky="ew", padx=(0, px(10)), pady=px(2))
            name.configure(width=40)
            widgets.Tooltip(name, path.name)
            button = ttk.Button(box, text="Remettre", style="Small.TButton",
                                command=lambda p=path: put_back(p))
            button.grid(row=i, column=1, pady=px(2))
            dlg.rows[path] = (name, button)  # type: ignore[attr-defined]
        if not shown:
            empty.pack(fill="x", pady=(px(8), 0))
        elif len(items) > len(shown):
            WrapLabel(dlg.body, style="Small.TLabel", wraplength=px(440),
                      text=f"… et {len(items) - len(shown)} autres, dans le dossier.").pack(
                fill="x", pady=(px(8), 0))

        def open_bin() -> None:
            try:
                (folder / TRASH).mkdir(parents=True, exist_ok=True)
                app.open_folder(folder / TRASH)
            except Exception as exc:  # noqa: BLE001
                log.warning("Ouverture de la corbeille impossible", exc_info=exc)
                app.toast(f"Impossible d'ouvrir le dossier : {folder / TRASH}", "error", 6000)

        dlg.add_button("Fermer", dlg.cancel, style="Accent.TButton")
        dlg.add_button("📁 Ouvrir le dossier", open_bin, side="left")
        dlg.put_back = put_back  # type: ignore[attr-defined]
        dlg.show()

    # ------------------------------------------------------------------ fichiers, dossier, voix
    def _ask_files(self) -> list[str]:
        picked = filedialog.askopenfilenames(parent=self.winfo_toplevel(), filetypes=FILE_TYPES,
                                             title="Choisis des enregistrements")
        return [str(p) for p in (picked or ())]

    def add_files(self) -> None:
        """Ajoute des enregistrements faits ailleurs : ils apparaissent dans la liste, à rogner."""
        paths = [Path(p) for p in self._ask_files()]
        if not paths:
            return
        app = self.app
        folder = app.cfg.captures_path

        def work() -> tuple[int, list[str]]:
            added, problems = 0, []
            for src in paths:
                if src.suffix.lower() not in AUDIO_EXTS:
                    problems.append(f"« {src.name} » n'est pas un son reconnu (il faut du wav, "
                                    "mp3, ogg ou flac).")
                    continue
                seconds = _file_seconds(src)
                if seconds is None:
                    problems.append(f"Impossible de lire « {src.name} » : ce n'est pas un son "
                                    "(ou le fichier est abîmé).")
                    continue
                if seconds > clips.MAX_OPEN_SECONDS:  # l'éditeur le refuserait (trop de mémoire)
                    problems.append(str(clips._too_long(src.name)))
                    continue
                try:
                    folder.mkdir(parents=True, exist_ok=True)
                    _copy_new(src, folder)
                    added += 1
                except (OSError, clips.ClipError) as exc:
                    log.warning("Copie impossible : %s", exc)
                    problems.append(f"Impossible de copier « {src.name} ».")
            return added, problems

        def done(result: tuple[int, list[str]]) -> None:
            added, problems = result
            if added:
                what = "1 fichier ajouté" if added == 1 else f"{added} fichiers ajoutés"
                app.toast(f"{what}. Clique sur « Rogner et ranger ».", "ok", 5000)
            if problems:
                more = f" (et {len(problems) - 1} autre(s) problème(s))" if len(problems) > 1 else ""
                app.toast(problems[0] + more, "error", 7000)
            self.reload()

        app.run_bg(work, done, busy_text="J'ajoute tes fichiers…")

    def open_folder(self) -> None:
        folder = self.app.cfg.captures_path
        try:
            folder.mkdir(parents=True, exist_ok=True)
            self.app.open_folder(folder)
        except Exception as exc:  # noqa: BLE001
            log.warning("Ouverture du dossier impossible", exc_info=exc)
            self.app.toast(f"Impossible d'ouvrir le dossier : {folder}", "error", 6000)

    def record_voice(self) -> None:
        try:
            self.app.open_recorder()
        except Exception as exc:  # noqa: BLE001
            log.exception("La fenêtre d'enregistrement ne s'ouvre pas")
            self.app.toast(f"L'enregistrement ne s'ouvre pas. {self.app.error_text(exc)}",
                           "error", 6000)

    # ------------------------------------------------------------------ rendez-vous du socle
    def on_show(self) -> None:
        self._build_top()
        self._refresh_texts()
        self._refresh_state()
        self.reload()

    def on_hide(self) -> None:
        self._stop_listen()  # l'aperçu s'arrête ; l'écoute du PC, elle, continue pendant le jeu

    def on_tick(self) -> None:
        cap = self.app.capture
        if self._meter is not None:
            self._meter.set(float(cap.level) if cap is not None and cap.running else 0.0)
        self._refresh_state()
        if self._playing is not None and self._play_end and time.monotonic() > self._play_end + 0.15:
            self._set_playing(None)

    def on_event(self, kind: str, payload: Any) -> None:
        if kind == "hotkey" and payload == "save_capture":
            self.keep_now()
        elif kind == "config" and payload in (None, "hotkeys.save_capture", "capture_seconds"):
            self._refresh_texts()

    def on_close(self) -> None:
        self._cap_stopping = True
        self._cap_want = False
        if self._watch_job is not None:
            try:
                self.after_cancel(self._watch_job)
            except tk.TclError:
                pass
            self._watch_job = None
