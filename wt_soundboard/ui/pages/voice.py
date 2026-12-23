"""Page « Ma voix » : effet radio en direct sur la voix, et musique d'une application en fond.

Tout ce qui touche au son passe par ``app.engine.audio`` (voir API du cœur) :
``apply_live_settings()`` après chaque réglage, ``radio_status()`` / ``music_status()`` /
``levels()`` pour l'affichage (lus dans ``on_tick``, jamais bloquants), ``capture_mic()`` puis
``preview()`` dans un fil de fond pour « M'écouter ». La liste des applications
(``appaudio.list_audio_apps()``) est demandée dans un fil de fond elle aussi.
"""

from __future__ import annotations

import logging
import threading
import time
import tkinter as tk
from tkinter import ttk
from typing import Any

import numpy as np

from wt_soundboard import appaudio
from wt_soundboard.audio import MUSIC_DUCK_DB, MUSIC_PROBLEM, RADIO_PROBLEM, LiveError
from wt_soundboard.ui import widgets
from wt_soundboard.ui.pages.base import Page
from wt_soundboard.ui.theme import px

log = logging.getLogger(__name__)

LISTEN_DEFAULT = ("Tu parles, puis tu te réentends dans ton casque. Personne d'autre ne "
                  "l'entend.")
LISTEN_STOPPED = ("Écoute arrêtée parce que tu as quitté la page. Reclique sur « M'écouter » "
                  "pour recommencer.")
LISTEN_STOPPING = "Écoute arrêtée parce que tu as quitté la page. Attends un instant…"
# quand ça rate encore : copier le journal (Aide) et l'envoyer à qui l'aide
HELP_LOG = ("Si ça revient : dans l'Aide, clique sur « Copier le journal » et envoie-le à "
            "qui t'aide.")
LISTEN_FAILED = f"Impossible d'écouter ton micro. Réessaie. {HELP_LOG}"
REPLAY_FAILED = "Impossible de te faire réécouter ta voix dans ton casque."
QUIET_PEAK = 0.004  # en dessous : on n'a presque rien entendu
APPLY_FAILED = f"Ce réglage n'a pas pu être appliqué. Réessaie. {HELP_LOG}"
CHOOSE_FAILED = "Je n'ai pas pu choisir cette application. Clique sur « Actualiser » et réessaie."
REFRESH_TEXT = "⟳ Actualiser"  # (pas d'emoji : il ralentirait le lancement de l'appli)
APPS_FAILED = ("Je n'ai pas pu chercher les applications. Clique sur Actualiser pour "
               "réessayer.")
APPS_SEARCHING = "Je cherche les applications qui jouent du son…"
APPS_NONE = ("Je ne vois aucune application qui joue du son. Lance ta musique (Spotify, "
             "navigateur…), puis clique sur Actualiser.")
CHOOSE_APP = "Choisis une application…"
NO_APP = "Aucune application trouvée"
RADIO_UNAVAILABLE = "L'effet radio n'est pas disponible sur cette installation."
MUSIC_UNAVAILABLE = "La musique de fond n'est pas possible sur ce PC"
# Windows 10 ne sait pas donner le son d'UNE application à l'appli, mais il sait envoyer une
# application dans un autre appareil : Spotify directement dans le faux micro.
WIN10_SETTINGS = "ms-settings:apps-volume"
WIN10_TITLE = "Autre solution sous Windows 10"
WIN10_STEPS = [
    "Lance ta musique (Spotify…).",
    "Clique sur « Ouvrir les réglages de Windows », juste en dessous. (Sinon : Paramètres → "
    "Système → Son → « Volume des applications et préférences des appareils », tout en bas.)",
    "En face de ton application, dans « Sortie », choisis « CABLE Input » (son nom contient "
    "« VB-Audio Virtual Cable »).",
]
WIN10_LIMITS = ("Tes coéquipiers entendent alors ta musique, au volume de l'application. Mais "
                "toi, tu ne l'entends plus, et elle ne baisse pas pendant les sons ni quand tu "
                "parles. Pour revenir "
                "comme avant, remets « Par défaut » dans « Sortie ».")
# L'interrupteur est remis à l'arrêt par la page : on dit « rallume », pas « décoche puis recoche ».
PROBLEM_TEXTS = {
    RADIO_PROBLEM: ("L'effet radio a eu un problème : je l'ai coupé, ta voix passe normalement. "
                    "Rallume l'interrupteur pour réessayer."),
    MUSIC_PROBLEM: ("La musique de fond a eu un problème : je l'ai coupée, ta voix passe "
                    "normalement. Rallume l'interrupteur pour réessayer."),
}


DUCK_SOUND_TEXT = "Baisser la musique quand un son joue"
DUCK_VOICE_TEXT = "Baisser la musique quand je parle"
DUCK_AMOUNT_TEXT = "De combien"
DUCK_HINT = "Elle remonte toute seule quand tu te tais."
MUSIC_SUBTITLE = "Tes coéquipiers entendront la musique d'une de tes applications, derrière ta voix."
# Baisser l'appli de musique (dans l'appli ou dans le volume de Windows) la baisse AUSSI pour
# les coéquipiers : l'appli reprend le son tel que Windows le donne. On ne promet rien d'autre.
METER_HINT = ("Ce que tes coéquipiers reçoivent. Si tu baisses ta musique dans ton lecteur "
              "(Spotify…) ou dans Windows, elle baisse aussi pour eux. Pour régler ce qu'ils "
              "entendent, utilise plutôt « Volume » ici.")


def _duck_db(value: Any) -> float:
    """Valeur du curseur « De combien » -> dB rangés dans la config (entiers, bornés)."""
    low, high = MUSIC_DUCK_DB
    return float(min(high, max(low, round(float(value)))))


def duck_text(db: Any) -> str:
    """« −75 % » : de combien la musique baisse, en volume (-12 dB -> le quart du volume)."""
    try:
        kept = 10.0 ** (_duck_db(db) / 20.0)
    except (TypeError, ValueError, OverflowError):
        return ""
    return f"−{round((1.0 - kept) * 100)} %"


def _unit(value: Any) -> float:
    """Valeur d'un curseur rangée dans la config : entre 0 et 1."""
    return round(max(0.0, min(1.0, float(value))), 4)


def radio_view(status: dict[str, Any], problem: str = "") -> tuple[str, str]:
    """(genre de pastille, phrase) pour l'effet radio, d'après ``radio_status()``."""
    enabled = bool(status.get("enabled"))
    text = str(status.get("status") or "")
    if problem and not enabled:
        return "error", problem
    if not status.get("available", True):
        return "warn", str(status.get("reason") or text or RADIO_UNAVAILABLE)
    if status.get("error"):
        return "error", str(status["error"])
    if status.get("reason"):
        return "warn", str(status["reason"])
    if not enabled:
        return "off", text or "Effet radio coupé."
    if status.get("active"):
        return "ok", text or "Effet radio en marche."
    return "busy", text or "L'effet radio se prépare…"


def music_view(status: dict[str, Any], problem: str = "") -> tuple[str, str]:
    """(genre de pastille, phrase) pour la musique de fond, d'après ``music_status()``."""
    enabled = bool(status.get("enabled"))
    text = str(status.get("status") or "")
    if problem and not enabled:
        return "error", problem
    if not status.get("available", True):
        return "warn", str(status.get("reason") or text or MUSIC_UNAVAILABLE + ".")
    if not enabled:
        return "off", text or "Musique coupée."
    if status.get("error"):
        return "error", str(status["error"])
    if status.get("attached"):
        if status.get("silent"):  # branché, mais rien ne part : pas de vert trompeur
            name = appaudio.pretty_name(str(status.get("app") or "")) or "L'application"
            return "warn", text if "ne joue rien" in text else appaudio._msg_silent(name)
        return "ok", text
    if not status.get("app"):
        return "warn", text or "Aucune application n'est choisie pour la musique."
    return "busy", text or "La musique se prépare…"


def order_apps(apps: list[Any], chosen: str = "") -> list[tuple[str, str]]:
    """Liste (programme, libellé) à proposer : Spotify d'abord, jamais le jeu, sans doublon.

    Le programme déjà choisi reste dans la liste même s'il ne tourne pas (« pas lancé »).
    """
    rows: list[tuple[str, str, bool]] = []
    seen: set[str] = set()
    for info in apps or []:
        exe = str(getattr(info, "exe", "") or "").strip()
        key = exe.lower()
        if not exe or key in seen or appaudio.is_game(exe):
            continue
        seen.add(key)
        name = str(getattr(info, "name", "") or "").strip() or appaudio.pretty_name(exe)
        rows.append((exe, name, bool(getattr(info, "playing", False))))
    rows.sort(key=lambda row: not row[0].lower().startswith("spotify"))  # tri stable
    names = [name.lower() for _exe, name, _playing in rows]
    out: list[tuple[str, str]] = []
    for exe, name, playing in rows:
        label = name if names.count(name.lower()) == 1 else f"{name} ({exe})"
        out.append((exe, f"{label} — joue en ce moment" if playing else label))
    chosen = (chosen or "").strip()
    if chosen and chosen.lower() not in seen:
        out.append((chosen, f"{appaudio.pretty_name(chosen)} — pas lancé"))
    return out


class VoicePage(Page):
    """Deux cartes : « Effet radio » (ta voix en direct) et « Musique de fond »."""

    key = "voice"
    title = "Ma voix"
    icon = "🎙"
    subtitle = "Parle comme dans une radio de char, et mets de la musique derrière ta voix."

    LISTEN_SECONDS = 5.0  # durée de « M'écouter »
    REPLAY_GRACE = 0.3  # secondes laissées au casque pour démarrer la réécoute

    # ------------------------------------------------------------------ construction
    def build(self) -> None:
        app = self.app
        self._problems: dict[str, str] = {"radio": "", "music": ""}  # dernier « live_problem »
        self._listen_state = "idle"  # idle | recording | playing
        self._listen_token = 0
        self._listen_started = 0.0
        self._replay_started = 0.0
        self._listen_cancel = threading.Event()
        self._listen_shown: tuple[str, str] = ("", "")
        self._apps: list[tuple[str, str]] = []  # (programme, libellé affiché)
        self._found: list[Any] = []  # dernière liste rendue par appaudio
        self._listing = False
        self._listed = False
        self._notice_key: tuple | None = None
        self._notice_target = "home"
        self._music_ok: bool | None = None
        self._radio_ok: bool | None = None

        # --- variables liées à la config : chaque changement est appliqué au son tout de suite
        self.radio_on = app.var("radio_enabled", tk.BooleanVar, on_change=self._radio_toggled)
        self.radio_amount = app.var("radio_amount", tk.DoubleVar, on_change=self._apply_live,
                                    transform=_unit)
        self.radio_crackle = app.var("radio_crackle", tk.DoubleVar, on_change=self._apply_live,
                                     transform=_unit)
        self.radio_squelch = app.var("radio_squelch", tk.BooleanVar, on_change=self._apply_live)
        self.music_on = app.var("music_enabled", tk.BooleanVar, on_change=self._music_toggled)
        self.music_app = app.var("music_app", on_change=self._music_app_changed)
        self.music_volume = app.var("music_volume", tk.DoubleVar, on_change=self._apply_live,
                                    transform=_unit)
        self.music_duck = app.var("music_duck", tk.BooleanVar, on_change=self._duck_changed)
        self.music_duck_voice = app.var("music_duck_voice", tk.BooleanVar, default=True,
                                        on_change=self._duck_changed)
        self.music_duck_db = app.var("music_duck_db", tk.DoubleVar, default=-12.0,
                                     on_change=self._apply_live, transform=_duck_db)

        self._build_notice()
        self._build_radio()
        self._build_music()

    def _build_notice(self) -> None:
        """Carte d'alerte (cachée tant que le faux micro et le micro sont là)."""
        self.notice = self.card("Faux micro introuvable", status="warn", pack=False)
        self.notice_text = widgets.WrapLabel(self.notice.body, text="", style="Muted.TLabel")
        self.notice_text.pack(fill="x")
        self.notice_button = ttk.Button(self.notice.actions, text="Ouvrir l'Accueil",
                                        style="Small.TButton", command=self._open_notice_target)
        self.notice_button.pack(side="left")

    def _split(self, parent: tk.Misc) -> tuple[ttk.Frame, ttk.Frame]:
        """Deux colonnes dans une carte : les réglages à gauche, le contrôle à droite."""
        row = ttk.Frame(parent)
        row.pack(fill="x", pady=(px(12), 0))
        row.columnconfigure(0, weight=11, uniform="voix")
        row.columnconfigure(1, weight=9, uniform="voix")
        left, right = ttk.Frame(row), ttk.Frame(row)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, px(14)))
        right.grid(row=0, column=1, sticky="nsew", padx=(px(14), 0))
        left.columnconfigure(1, weight=1)
        return left, right

    def _build_radio(self) -> None:
        card = self.radio_card = self.card(
            "Effet radio", subtitle="L'effet s'applique à ta voix en direct, pas aux sons.")
        body = card.body
        self.radio_switch = ttk.Checkbutton(body, text="Parler comme dans une radio",
                                            style="Switch.TCheckbutton", variable=self.radio_on)
        self.radio_switch.pack(anchor="w")
        self.radio_dot = widgets.StatusDot(body, "off", "Effet radio coupé.", wrap=True)
        self.radio_dot.pack(fill="x", pady=(px(6), 0))

        left, right = self._split(body)
        ttk.Label(left, text="Force de l'effet").grid(row=0, column=0, sticky="w",
                                                      padx=(0, px(12)), pady=px(4))
        self.amount_slider = widgets.Slider(left, self.radio_amount, step=0.05, length=120)
        self.amount_slider.grid(row=0, column=1, sticky="ew", pady=px(4))
        ttk.Label(left, text="Grésillement").grid(row=1, column=0, sticky="w",
                                                  padx=(0, px(12)), pady=px(4))
        self.crackle_slider = widgets.Slider(left, self.radio_crackle, step=0.05, length=120)
        self.crackle_slider.grid(row=1, column=1, sticky="ew", pady=px(4))
        self.squelch_check = ttk.Checkbutton(left, text="Clic de talkie au début et à la fin",
                                             variable=self.radio_squelch)
        self.squelch_check.grid(row=2, column=0, columnspan=2, sticky="w", pady=(px(6), 0))

        row = ttk.Frame(right)
        row.pack(fill="x", pady=(px(4), 0))
        ttk.Label(row, text="Ton micro", style="Muted.TLabel").pack(side="left")
        self.mic_meter = widgets.VuMeter(row, width=110, height=10)
        self.mic_meter.pack(side="left", padx=(px(10), 0))
        self.talk_dot = widgets.StatusDot(right, "off", "Tu ne parles pas")
        self.talk_dot.pack(anchor="w", pady=(px(8), 0))
        self.listen_button = ttk.Button(right, text=self._listen_text(), command=self.listen)
        self.listen_button.pack(anchor="w", pady=(px(12), 0))
        self.listen_dot = widgets.StatusDot(body, "info", LISTEN_DEFAULT, wrap=True)
        self.listen_dot.pack(fill="x", pady=(px(12), 0))

    def _build_music(self) -> None:
        card = self.music_card = self.card("Musique de fond", subtitle=MUSIC_SUBTITLE)
        body = card.body
        self.music_switch = ttk.Checkbutton(
            body, text="Mettre le son d'une application derrière ma voix",
            style="Switch.TCheckbutton", variable=self.music_on)
        self.music_switch.pack(anchor="w")
        self.music_dot = widgets.StatusDot(body, "off", "Musique coupée.", wrap=True)
        self.music_dot.pack(fill="x", pady=(px(6), 0))

        # --- ce PC ne peut pas : la raison à la place des réglages
        self.music_blocked = ttk.Frame(body)
        self.music_blocked_title = widgets.StatusDot(self.music_blocked, "warn",
                                                     MUSIC_UNAVAILABLE, strong=True)
        self.music_blocked_title.pack(anchor="w", pady=(px(10), 0))
        self.music_blocked_text = widgets.WrapLabel(self.music_blocked, text="",
                                                    style="Muted.TLabel")
        self.music_blocked_text.pack(fill="x", pady=(px(4), 0))
        # Windows 10 seulement : l'autre solution (cachée sinon)
        self.win10_box = ttk.Frame(self.music_blocked)
        ttk.Label(self.win10_box, text=WIN10_TITLE, style="Strong.TLabel").pack(
            anchor="w", pady=(px(10), 0))
        for number, text in enumerate(WIN10_STEPS, 1):
            row = ttk.Frame(self.win10_box)
            row.pack(fill="x", pady=(px(6), 0))
            ttk.Label(row, text=str(number), style="Accent.TLabel", width=2).pack(
                side="left", anchor="n")
            widgets.WrapLabel(row, text=text).pack(side="left", fill="x", expand=True)
        self.win10_limits = widgets.WrapLabel(self.win10_box, text=WIN10_LIMITS,
                                              style="Muted.TLabel")
        self.win10_limits.pack(fill="x", pady=(px(6), 0))
        self.win10_button = ttk.Button(self.win10_box, text="Ouvrir les réglages de Windows",
                                       command=self.open_app_volume)
        self.win10_button.pack(anchor="w", pady=(px(8), 0))

        # --- réglages
        self.music_settings = ttk.Frame(body)
        self.music_settings.pack(fill="x")
        row = ttk.Frame(self.music_settings)
        row.pack(fill="x", pady=(px(12), 0))
        ttk.Label(row, text="Application").pack(side="left", padx=(0, px(12)))
        self.refresh_button = ttk.Button(row, text=REFRESH_TEXT, command=self.refresh_apps)
        self.refresh_button.pack(side="right")
        self.app_combo = ttk.Combobox(row, state="disabled", values=[], width=24)
        self.app_combo.set(NO_APP)
        self.app_combo.pack(side="left", fill="x", expand=True, padx=(0, px(10)))
        self.app_combo.bind("<<ComboboxSelected>>", self._app_selected, add="+")
        self.apps_hint = widgets.WrapLabel(self.music_settings, text=APPS_NONE,
                                           style="Small.TLabel")
        self.apps_hint.pack(fill="x", pady=(px(6), 0))
        self.advice_dot = widgets.StatusDot(self.music_settings, "warn", "", wrap=True)

        left, right = self._split(self.music_settings)
        self.music_columns = left.master
        ttk.Label(left, text="Volume").grid(row=0, column=0, sticky="w", padx=(0, px(12)),
                                            pady=px(4))
        self.volume_slider = widgets.Slider(left, self.music_volume, step=0.05, length=120)
        self.volume_slider.grid(row=0, column=1, sticky="ew", pady=px(4))
        self.duck_check = ttk.Checkbutton(left, text=DUCK_SOUND_TEXT, variable=self.music_duck)
        self.duck_check.grid(row=1, column=0, columnspan=2, sticky="w", pady=(px(6), 0))
        self.duck_voice_check = ttk.Checkbutton(left, text=DUCK_VOICE_TEXT,
                                                variable=self.music_duck_voice)
        self.duck_voice_check.grid(row=2, column=0, columnspan=2, sticky="w", pady=(px(4), 0))
        ttk.Label(left, text=DUCK_AMOUNT_TEXT).grid(row=3, column=0, sticky="w",
                                                    padx=(0, px(12)), pady=px(4))
        # à droite = elle baisse plus (de -3 dB à -30 dB)
        self.duck_slider = widgets.Slider(left, self.music_duck_db, from_=MUSIC_DUCK_DB[1],
                                          to=MUSIC_DUCK_DB[0], fmt=duck_text, step=1.0,
                                          length=120)
        self.duck_slider.grid(row=3, column=1, sticky="ew", pady=px(4))
        self.duck_hint = widgets.WrapLabel(left, text=DUCK_HINT, style="Small.TLabel")
        self.duck_hint.grid(row=4, column=0, columnspan=2, sticky="ew")
        self._duck_state()
        row = ttk.Frame(right)
        row.pack(fill="x", pady=(px(4), 0))
        ttk.Label(row, text="Musique", style="Muted.TLabel").pack(side="left")
        self.music_meter = widgets.VuMeter(row, width=110, height=10)
        self.music_meter.pack(side="left", padx=(px(10), 0))
        self.meter_hint = widgets.WrapLabel(right, text=METER_HINT, style="Small.TLabel")
        self.meter_hint.pack(fill="x", pady=(px(6), 0))

    # ------------------------------------------------------------------ rendez-vous du socle
    def on_show(self) -> None:
        self._refresh_state()
        self._refresh_listen()
        self._show_apps()
        self._show_advice()
        if self._music_ok is not False:
            self.refresh_apps()

    def on_hide(self) -> None:
        self._listen_cancel.set()  # pas de réécoute une fois la page quittée
        if self._listen_state == "playing":
            self._stop_replay()

    def on_close(self) -> None:
        self._listen_cancel.set()

    def on_tick(self) -> None:
        self._refresh_state()
        self._refresh_listen()

    def on_event(self, kind: str, payload: Any) -> None:
        if kind == "live_problem":
            self._on_live_problem(payload)
        elif kind == "audio":  # le son vient d'être relancé
            self._refresh_state()

    # ------------------------------------------------------------------ réglages -> son
    def _apply_live(self) -> None:
        """Fait prendre les réglages radio_* et music_* par le son (jamais bloquant)."""
        try:
            self.app.engine.audio.apply_live_settings()
        except Exception:  # noqa: BLE001 - un réglage ne doit jamais faire planter la page
            log.exception("apply_live_settings a échoué")
            self.app.toast(APPLY_FAILED, "error", 6000)
        self._refresh_state()

    def _duck_changed(self) -> None:
        self._duck_state()
        self._apply_live()

    def _duck_state(self) -> None:
        """« De combien » ne sert que si une des deux baisses est cochée."""
        on = self._enabled("music_duck") or self._enabled("music_duck_voice")
        self.duck_slider.set_state(on)

    def _radio_toggled(self) -> None:
        if self._enabled("radio_enabled"):
            self._problems["radio"] = ""  # nouvel essai : l'ancien message s'en va
        self._apply_live()

    def _music_toggled(self) -> None:
        if self._enabled("music_enabled"):
            self._problems["music"] = ""
        self._apply_live()

    def _music_app_changed(self) -> None:
        self._problems["music"] = ""
        self._apply_live()
        self._show_apps()
        self._show_advice()

    def _enabled(self, key: str) -> bool:
        return bool(self.app.cfg.get(key))

    def _on_live_problem(self, payload: Any) -> None:
        """Le cœur a coupé l'effet ou la musique : on le dit, l'interrupteur repasse à l'arrêt."""
        info = payload if isinstance(payload, dict) else {}
        what = info.get("what")
        message = str(info.get("message") or "").strip()
        if what not in ("radio", "music"):
            if message:
                self.app.toast(message, "error", 9000)
            return
        if not message:
            message = ("L'effet radio a eu un problème : il est coupé." if what == "radio"
                       else "La musique de fond a eu un problème : elle est coupée.")
        message = PROBLEM_TEXTS.get(message, message)
        self._problems[what] = message
        variable = self.radio_on if what == "radio" else self.music_on
        try:
            if variable.get():
                variable.set(False)  # la config suit, et le son est prévenu par on_change
        except tk.TclError:
            log.exception("Interrupteur illisible")
        self.app.toast(message, "error", 9000)
        self._refresh_state()

    # ------------------------------------------------------------------ état affiché
    def _hardware(self) -> tuple[str, bool, bool]:
        """(erreur du son, faux micro présent, micro présent)."""
        audio = self.app.engine.audio
        error = str(getattr(audio, "error", "") or "").strip()
        cable = getattr(audio, "cable", None)
        return error, cable is not None, getattr(cable, "mic", None) is not None

    def _refresh_notice(self, hardware: tuple[str, bool, bool], music_ok: bool) -> None:
        error, has_cable, has_mic = hardware
        passthrough = bool(self.app.cfg.get("mic_passthrough", True))
        key = (error, has_cable, has_mic, passthrough, music_ok)
        music_note = " La musique, elle, marche quand même." if music_ok else ""
        if key == self._notice_key:
            return
        self._notice_key = key
        target, button = "home", "Ouvrir l'Accueil"
        if error:
            title = "Le son ne marche pas"
            text = (f"Problème avec le son : {error.rstrip('. ')}. L'effet radio et la musique "
                    "ne peuvent pas marcher pour l'instant. Regarde la page « Accueil ».")
        elif not has_cable:
            title = "Faux micro introuvable"
            text = ("Sans le faux micro, ni l'effet radio ni la musique ne peuvent arriver "
                    "jusqu'à tes coéquipiers. La page « Accueil » t'explique comment l'installer.")
        elif not has_mic and passthrough:
            title = "Micro introuvable"
            text = ("Je ne trouve pas ton micro : pas de voix à transformer pour l'effet radio. "
                    "Branche ton micro, puis vérifie-le sur la page « Accueil »." + music_note)
        elif not has_mic:
            title = "Ton micro n'est pas envoyé dans le faux micro"
            text = ("L'effet radio n'a donc pas de voix à transformer. Dans Réglages, onglet "
                    "« Audio », allume « Envoyer ma voix dans le faux micro »." + music_note)
            target, button = "settings", "Ouvrir les réglages"
        else:
            if self.notice.winfo_manager():
                self.notice.pack_forget()
            return
        self._notice_target = target
        self.notice.set_title(title)
        self.notice_text.configure(text=text)
        self.notice_button.configure(text=button)
        if not self.notice.winfo_manager():
            self.notice.pack(fill="x", pady=(0, px(14)), before=self.radio_card)

    def _open_notice_target(self) -> None:
        self.app.show_page(self._notice_target)
        if self._notice_target != "settings":
            return
        page = self.app.page("settings")
        if page is None or not hasattr(page, "show_tab"):
            return
        try:
            page.show_tab("audio")  # sinon la page Réglages rouvre le dernier onglet vu
        except Exception:  # noqa: BLE001 - la page Réglages reste ouverte quand même
            log.exception("Onglet Audio des réglages impossible à ouvrir")
            return
        self.after(60, self._see_mic_switch, page)

    @staticmethod
    def _see_mic_switch(page: Any) -> None:
        """Fait défiler les réglages jusqu'à l'interrupteur « Envoyer ma voix dans le faux micro »."""
        switch = getattr(page, "mic_switch", None)
        scroller = getattr(page, "scroller", None)
        if switch is None or scroller is None or not getattr(page, "visible", False):
            return
        try:
            scroller.see(switch)
        except Exception:  # noqa: BLE001 - simple confort
            log.debug("Défilement vers l'interrupteur du micro impossible", exc_info=True)

    def _refresh_state(self) -> None:
        """Vumètres, voyant et phrases d'état (lecture seule, très court)."""
        audio = self.app.engine.audio
        try:
            levels = audio.levels()
            radio = audio.radio_status()
            music = audio.music_status()
            hardware = self._hardware()
        except Exception:  # noqa: BLE001 - son en cours de redémarrage : on garde l'affichage
            log.debug("État du direct illisible", exc_info=True)
            return
        levels = levels if isinstance(levels, dict) else {}
        radio = radio if isinstance(radio, dict) else {}
        music = music if isinstance(music, dict) else {}
        self._refresh_notice(hardware, bool(music.get("available", True)))

        mic_level = self._number(levels.get("mic"))
        self.mic_meter.set(mic_level)
        self.music_meter.set(self._number(levels.get("music")))
        # Le voyant suit LE détecteur du son (celui qui baisse la musique et dont le seuil sert
        # à l'effet radio) : la même règle, que l'effet soit allumé ou non.
        try:
            talking = bool(getattr(audio, "voice_talking", False))
        except Exception:  # noqa: BLE001 - son en cours de redémarrage
            talking = False
        if not hardware[2] and not talking:
            self.talk_dot.set("off", "Pas de micro")
        else:
            self.talk_dot.set("ok" if talking else "off",
                              "Tu parles" if talking else "Tu ne parles pas")

        self.radio_dot.set(*radio_view(radio, self._problems["radio"]))
        radio_ok = bool(radio.get("available", True))
        if radio_ok != self._radio_ok:
            self._radio_ok = radio_ok
            self.radio_switch.state(["!disabled"] if radio_ok else ["disabled"])
            self.squelch_check.state(["!disabled"] if radio_ok else ["disabled"])
            self.amount_slider.set_state(radio_ok)
            self.crackle_slider.set_state(radio_ok)

        music_ok = bool(music.get("available", True))
        if music_ok != self._music_ok:
            self._set_music_available(music_ok)
        if music_ok:
            self.music_dot.set(*music_view(music, self._problems["music"]))
        else:
            reason = str(music.get("reason") or music.get("status") or "")
            self.music_blocked_text.configure(text=reason)
            self._show_win10(reason)

    @staticmethod
    def _number(value: Any, default: float = 0.0) -> float:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return default
        return number if number == number else default  # NaN -> défaut

    def _set_music_available(self, ok: bool) -> None:
        """Musique possible : les réglages. Impossible : la raison à leur place."""
        first = self._music_ok is None
        self._music_ok = ok
        self.music_switch.state(["!disabled"] if ok else ["disabled"])
        if ok:
            self.music_blocked.pack_forget()
            self.music_dot.pack(fill="x", pady=(px(6), 0), after=self.music_switch)
            self.music_settings.pack(fill="x")
            if self.visible and not first and not self._listed:
                self.refresh_apps()
        else:
            self.music_settings.pack_forget()
            self.music_dot.pack_forget()
            self.music_blocked.pack(fill="x")

    def _show_win10(self, reason: str) -> None:
        """L'autre solution, seulement quand la raison est « Windows trop ancien »."""
        old = str(getattr(appaudio, "_MSG_OLD_WINDOWS", "") or "")
        wanted = bool(old) and reason.strip() == old.strip()
        if wanted and not self.win10_box.winfo_manager():
            self.win10_box.pack(fill="x")
        elif not wanted and self.win10_box.winfo_manager():
            self.win10_box.pack_forget()

    def open_app_volume(self) -> None:
        """Ouvre la page de Windows où l'on choisit la sortie de chaque application."""
        def work() -> bool:
            import os

            starter = getattr(os, "startfile", None)
            if starter is None:  # pas Windows
                return False
            starter(WIN10_SETTINGS)
            return True

        def done(opened: bool) -> None:
            if not opened:
                failed(None)

        def failed(exc: BaseException | None) -> None:
            if exc is not None:
                log.warning("Réglages de Windows impossibles à ouvrir", exc_info=exc)
            self.app.toast("Je n'arrive pas à ouvrir les réglages de Windows. Fais-le à la main : "
                           "Paramètres → Système → Son → « Volume des applications et préférences "
                           "des appareils ».", "warn", 0)

        try:
            self.app.run_bg(work, done, failed)
        except Exception as exc:  # noqa: BLE001
            failed(exc)

    # ------------------------------------------------------------------ « M'écouter »
    def _listen_text(self) -> str:
        seconds = f"{self.LISTEN_SECONDS:g}".replace(".", ",")
        unit = "seconde" if self.LISTEN_SECONDS < 2 else "secondes"
        return f"▶ M'écouter {seconds} {unit}"  # (pas d'emoji : lancement plus rapide)

    def _set_listen(self, kind: str, text: str) -> None:
        if (kind, text) != self._listen_shown:
            self._listen_shown = (kind, text)
            self.listen_dot.set(kind, text)

    def listen(self) -> None:
        """Bouton « M'écouter » : enregistre la voix (avec l'effet), la rejoue dans le casque."""
        if self._listen_state == "playing":
            self._stop_replay()
            return
        if self._listen_state != "idle":
            return
        audio = self.app.engine.audio
        seconds = float(self.LISTEN_SECONDS)
        cancel = self._listen_cancel = threading.Event()
        self._listen_token += 1
        token = self._listen_token
        self._listen_state = "recording"
        self._listen_started = time.monotonic()
        self.listen_button.state(["disabled"])
        self._refresh_listen()

        def work() -> tuple[float, str | None, float, bool]:
            voice, rate = audio.capture_mic(seconds)  # bloquant : toute la durée
            voice = np.asarray(voice, dtype=np.float32)
            peak = float(np.max(np.abs(voice))) if voice.size else 0.0
            if cancel.is_set():
                return 0.0, None, peak, True
            duration = float(audio.preview(voice, int(rate)) or 0.0)
            reason = None if duration > 0 else getattr(audio, "preview_error", None)
            return duration, reason, peak, False

        try:
            self.app.run_bg(work, lambda result: self._listen_done(token, result),
                            lambda exc: self._listen_failed(token, exc))
        except Exception:  # noqa: BLE001 - impossible de lancer le fil : on le dit
            log.exception("Écoute du micro impossible à lancer")
            self._listen_reset()
            self._set_listen("error", LISTEN_FAILED)

    def _listen_reset(self) -> None:
        self._listen_state = "idle"
        self.listen_button.configure(text=self._listen_text())
        self.listen_button.state(["!disabled"])

    def _refresh_listen(self) -> None:
        """Compte à rebours pendant l'enregistrement ; fin de la réécoute coupée d'ailleurs."""
        if self._listen_state == "playing":
            self._check_replay_alive()
            return
        if self._listen_state != "recording":
            return
        if self._listen_cancel.is_set():  # page quittée : le micro finit, rien ne sera rejoué
            self._set_listen("info", LISTEN_STOPPING)
            return
        left = self.LISTEN_SECONDS - (time.monotonic() - self._listen_started)
        if left > 0:
            count = max(1, int(left + 0.999))
            unit = "seconde" if count == 1 else "secondes"
            self._set_listen("busy", f"Parle maintenant ! Encore {count} {unit}…")
        else:
            self._set_listen("busy", "Je prépare la réécoute…")

    def _listen_done(self, token: int, result: tuple[float, str | None, float, bool]) -> None:
        if token != self._listen_token:
            return
        duration, reason, peak, cancelled = result
        audio = self.app.engine.audio
        if cancelled or self._listen_cancel.is_set():
            if duration > 0:  # la page a été quittée juste avant la réécoute
                try:
                    audio.stop_preview()
                except Exception:  # noqa: BLE001
                    log.exception("Arrêt de la réécoute impossible")
            self._listen_reset()
            self._set_listen("info", LISTEN_STOPPED)
            return
        if duration <= 0:
            self._listen_reset()
            self._set_listen("error", str(reason or "").strip() or REPLAY_FAILED)
            return
        self._listen_state = "playing"
        self._replay_started = time.monotonic()
        self.listen_button.configure(text="⏹ Arrêter la réécoute")
        self.listen_button.state(["!disabled"])
        if peak < QUIET_PEAK:
            self._set_listen("warn", "Je n'ai presque rien entendu. Vérifie ton micro, ou parle "
                                     "plus près de lui.")
        else:
            self._set_listen("ok", "Réécoute dans ton casque : c'est ta voix telle que tes "
                                   "coéquipiers l'entendent.")
        self.after(int(duration * 1000) + 250, self._replay_finished, token)

    def _listen_failed(self, token: int, exc: BaseException) -> None:
        if token != self._listen_token:
            return
        self._listen_reset()
        if isinstance(exc, LiveError) and str(exc).strip():
            self._set_listen("error", str(exc))  # déjà une phrase en français
        else:
            self._set_listen("error", LISTEN_FAILED)

    def _replay_finished(self, token: int) -> None:
        if token != self._listen_token or self._listen_state != "playing":
            return
        self._listen_reset()
        self._set_listen("info", LISTEN_DEFAULT)

    def _check_replay_alive(self) -> None:
        """« Tout couper » (ou une panne du casque) a coupé la réécoute : le bouton revient."""
        if time.monotonic() - self._replay_started < self.REPLAY_GRACE:
            return  # le casque vient d'être lancé : on lui laisse le temps de démarrer
        try:
            playing = bool(getattr(self.app.engine.audio, "previewing", True))
        except Exception:  # noqa: BLE001 - état illisible : on attend la fin prévue
            return
        if not playing:
            self._listen_token += 1  # la minuterie de fin n'a plus rien à faire
            self._listen_reset()
            self._set_listen("info", LISTEN_DEFAULT)

    def _stop_replay(self) -> None:
        try:
            self.app.engine.audio.stop_preview()
        except Exception:  # noqa: BLE001
            log.exception("Arrêt de la réécoute impossible")
        self._listen_token += 1  # la minuterie de fin n'a plus rien à faire
        self._listen_reset()
        self._set_listen("info", LISTEN_DEFAULT)

    # ------------------------------------------------------------------ liste des applications
    def refresh_apps(self) -> None:
        """Bouton « Actualiser » : cherche, dans un fil de fond, les applications qui ont du son."""
        if self._listing:
            return
        self._listing = True
        self.refresh_button.state(["disabled"])
        self.apps_hint.configure(text=APPS_SEARCHING)
        try:
            self.app.run_bg(appaudio.list_audio_apps, self._apps_loaded, self._apps_failed)
        except Exception as exc:  # noqa: BLE001
            self._apps_failed(exc)

    def _apps_loaded(self, apps: Any) -> None:
        self._listing = False
        self._listed = True
        self.refresh_button.state(["!disabled"])
        self._found = list(apps) if isinstance(apps, (list, tuple)) else []
        self._show_apps()
        running = sum(1 for _exe, label in self._apps if not label.endswith("— pas lancé"))
        if running == 0:
            self.apps_hint.configure(text=APPS_NONE)
        else:
            found = ("1 application trouvée." if running == 1
                     else f"{running} applications trouvées.")
            self.apps_hint.configure(
                text=f"{found} Ta musique n'y est pas ? Lance-la, puis clique sur Actualiser.")

    def _apps_failed(self, exc: BaseException) -> None:
        log.warning("Liste des applications impossible : %s", exc)
        self._listing = False
        self.refresh_button.state(["!disabled"])
        self.apps_hint.configure(text=APPS_FAILED)

    def _show_apps(self) -> None:
        """Remplit la liste déroulante et y montre le programme choisi."""
        chosen = str(self.app.cfg.get("music_app") or "").strip()
        self._apps = order_apps(self._found, chosen)
        labels = [label for _exe, label in self._apps]
        self.app_combo.configure(values=labels, state="readonly" if labels else "disabled")
        for index, (exe, _label) in enumerate(self._apps):
            if exe.lower() == chosen.lower():
                self.app_combo.current(index)
                return
        self.app_combo.set(CHOOSE_APP if labels else NO_APP)

    def _app_selected(self, _event: tk.Event | None = None) -> None:
        try:
            index = self.app_combo.current()
            if not 0 <= index < len(self._apps):
                return
            exe = self._apps[index][0]
            self.app_combo.selection_clear()
            if exe != self.music_app.get():
                self.music_app.set(exe)  # rangé dans la config ; on_change prévient le son
            else:
                self._show_advice()
        except Exception:  # noqa: BLE001 - un choix ne doit jamais rester sans réponse
            log.exception("Choix de l'application impossible")
            self.app.toast(CHOOSE_FAILED, "error", 6000)

    def _show_advice(self) -> None:
        """Mise en garde propre au programme choisi (Discord, navigateur, lanceur de jeux…)."""
        chosen = str(self.app.cfg.get("music_app") or "").strip()
        try:
            text = appaudio.advice(chosen) if chosen else None
        except Exception:  # noqa: BLE001
            log.exception("Conseil illisible pour %s", chosen)
            text = None
        if text:
            self.advice_dot.set("warn", str(text))
            if not self.advice_dot.winfo_manager():
                self.advice_dot.pack(fill="x", pady=(px(8), 0), after=self.apps_hint)
        elif self.advice_dot.winfo_manager():
            self.advice_dot.pack_forget()
