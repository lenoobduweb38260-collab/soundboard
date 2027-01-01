"""Fenêtre principale : thème, barre latérale, bandeau d'état, pages, et tout ce qui les relie.

Le contrat utilisé par les pages (voir aussi ``pages/base.py`` et ``widgets.py``) :

    app.cfg, app.engine, app.inputs, app.theme, app.base
    app.var(key, kind, on_change, transform, show=None, default=None)   # variable liée à la config
    app.schedule_save()
    app.call_soon(fn, *args)            # depuis n'importe quel fil -> fil principal
    app.run_bg(work, on_done, on_error, busy_text)
    app.toast(text, kind, ms, action=None)
    app.log(text)                       # journal d'activité (app.activity) + fichier journal
    app.show_page(key) ; app.page(key) ; app.current_page
    app.current_nation() ; app.set_nation("auto" | nation)
    app.status() -> (genre, texte, détail)
    app.open_editor(...) ; app.open_recorder(...)
    app.refresh_library()
    app.capture / app.capture_reason
    app.rebind_inputs() ; app.key_users(touche) ; app.hotkey_labels
    app.stop_sounds() ; app.restart_audio()
    app.sync_sounds() ; app.check_updates() ; app.start_update()
    app.copy_log() ; app.open_folder(chemin) ; app.version_text() ; app.set_theme(nom)

Tout appel à tkinter se fait dans le fil principal ; les autres fils passent par ``call_soon``.
"""

from __future__ import annotations

import collections
import gc
import logging
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import ttk
from typing import Any, Callable, Iterable

from wt_soundboard import __version__, logsetup, tempclean, updater
from wt_soundboard import config as config_mod
from wt_soundboard.config import DEFAULTS, Config, exe_dir
from wt_soundboard import engine as engine_mod
from wt_soundboard.engine import HOTKEY_NAMES, Engine
from wt_soundboard.inputs import InputManager
from wt_soundboard.inputs import normalize as normalize_key
from wt_soundboard.nations import NATIONS, event_label, nation_label
from wt_soundboard.ui import flags, theme
from wt_soundboard.ui import pages as pages_pkg
from wt_soundboard.ui.pages.base import Page
from wt_soundboard.ui.theme import px
from wt_soundboard.ui.widgets import (Dialog, StatusDot, ToastHost, Tooltip, VuMeter, confirm,
                                      fr, frame_extra, install_wheel, key_label, show_message,
                                      theme_window, work_area)

log = logging.getLogger(__name__)
activity_log = logging.getLogger("wt_soundboard.activite")

APP_NAME = "WT Soundboard"
POLL_MS = 40  # file d'appels + événements du moteur + vumètres du bandeau
POLL_HIDDEN_MS = 250  # fenêtre réduite : on vide seulement les files (messages, moteur)
# attentes (secondes) avant chaque nouvel essai quand Tcl n'arrive pas à lire ses fichiers au démarrage
START_RETRY_WAITS = (0.3, 0.8, 1.5, 2.5)
TICK_EVERY = 3  # un « tick » de page tous les 3 tours (~8 fois par seconde)
SAVE_DELAY_MS = 400
MAX_EVENTS_PER_POLL = 300
CLOSE_WAIT = 3.0  # secondes laissées aux fils de travail à la fermeture
SYNC_FAILED_TEXT = ("GitHub ne répond pas (pas d'internet ?). Les sons déjà là restent "
                    "utilisables.")
# dernière ligne du journal au démarrage (pas « Prêt » : l'état est dit en haut de la fenêtre)
STARTED_TEXT = "L'appli est lancée."
TICK_PAUSE = 3.0  # après 3 erreurs de suite dans on_tick : pause, puis nouvel essai
TICK_REPORT_EVERY = 30.0  # une trace complète au plus toutes les 30 s par page
MAX_ERRORS_KEPT = 200  # taille de app.errors
EVENT_ERRORS_FULL = 3  # traces complètes par (page, genre d'événement) ; ensuite une ligne rare
GENERIC_ERROR = logsetup.GENERIC_ERROR  # le même texte partout (« Copier le journal »…)
RESTARTED_TEXT = "Le son est relancé."
RESTART_LABEL = "⟳ Relancer le son"
# flux audio arrêté : appareil débranché, ou Windows qui a relancé son service du son (réveil…)
AUDIO_STOPPED_TEXT = ("Le son s'est arrêté. Clique sur « Relancer le son ». Si ça ne repart pas, "
                      "rebranche ton casque ou ton micro.")
AUDIO_BACK_TEXT = "Le son s'était coupé, il est reparti tout seul."
# Windows a coupé un appareil : le moteur relance le son tout seul (``audio_recovery``)
AUTO_RESTART_TITLE = "Le son s'est coupé"
AUTO_RESTART_TEXT = "Le son s'est coupé. Je le relance tout seul, attends quelques secondes…"
# « ❚❚ » : deux barres nettes sous Windows (« ⏸ » y ressemble au carré « ⏹ Tout couper »)
PAUSE_LABEL = "❚❚ Pause"
# bandeau : aucun micro trouvé (le faux micro marche : les sons partent)
NO_MIC_TEXT = ("Les sons partent, mais ton micro n'est pas trouvé : tes coéquipiers n'entendent pas "
               "ta voix. Branche-le, puis regarde l'étape 1 de l'Accueil.")
# premier tir sans son parce que la nation n'est pas connue (dit une fois par lancement)
NO_NATION_SHOT_TEXT = ("Aucun son n'est parti : l'appli ne sait pas quelle nation tu joues. Clique "
                       "sur ton drapeau dans l'Accueil.")
# premier tir sans son alors que la nation est connue (dit une fois par nation et par lancement)
NO_SOUND_SHOT_TEXT = ("Aucun son n'est parti : tu n'as pas de son pour la nation « {nation} ». "
                      "Ajoutes-en dans « Mes sons ». Si ce n'est pas ta nation, clique sur ton "
                      "drapeau dans l'Accueil.")
FIRST_RUN_TITLE = "Bienvenue"
FIRST_RUN_TEXT = ("Tu joues à War Thunder avec GeForce Now, ou avec le jeu installé sur ce PC ?\n\n"
                  "Avec GeForce Now, l'appli ne peut pas deviner ta nation : tu la choisis toi-même "
                  "en cliquant sur ton drapeau.")
# (les messages s'affichent en bas de la fenêtre : les drapeaux sont AU-DESSUS, dans l'Accueil)
GFN_HINT_TEXT = ("Clique sur ton drapeau, ici dans l'Accueil : c'est la nation dont tes sons vont "
                 "partir. Tu peux en changer quand tu veux (touche F10 en jeu).")
PC_HINT_TEXT = "D'accord : l'appli trouvera ta nation toute seule pendant la bataille."
# pynput absent ou cassé : ni raccourcis ni touche de tir
NO_INPUTS_TEXT = ("L'appli ne voit pas ta souris ni ton clavier : aucun son ne partira quand tu "
                  "tires. Relance l'appli ; si ça continue, retélécharge-la.")
CLOSE_TITLE = "Fermer l'appli ?"
CLOSE_TEXT = ("Si tu fermes l'appli, tes coéquipiers n'entendent plus ta voix ni les sons.\n\n"
              "Tu peux la réduire à la place : elle continue, en bas dans la barre des tâches.")
PTT_LEFT_DOWN_TEXT = ("Ta touche pour parler ({key}) était restée appuyée (l'appli s'était mal "
                      "fermée) : je l'ai relâchée.")
LISTEN_AGAIN_TEXT = "L'écoute du clavier et de la souris s'était arrêtée : je l'ai relancée."
# jeu (ou autre programme) lancé en administrateur : l'écoute ne l'entend plus (événement
# ``input_blocked`` de inputs.py, une fois par programme lancé)
ADMIN_GAME_TEXT = ("Ton jeu ({exe}) est lancé en administrateur. L'appli n'entend pas tes tirs ni "
                   "tes touches, et ta touche pour parler n'arrive pas. Ferme l'appli, puis "
                   "relance-la : clic droit → « Exécuter en tant qu'administrateur ».")
ADMIN_MAYBE_TEXT = ("Ton jeu est sans doute lancé en administrateur. L'appli n'entend pas tes tirs "
                    "ni tes touches. Relance l'appli : clic droit → « Exécuter en tant "
                    "qu'administrateur ».")
ADMIN_OTHER_TEXT = ("« {exe} » est lancé en administrateur : tant qu'il est devant, l'appli "
                    "n'entend pas tes touches. Si c'est ton jeu, ferme l'appli, puis relance-la : "
                    "clic droit → « Exécuter en tant qu'administrateur ».")
# touches qui mettent une fenêtre Windows en « mode menu » (l'appli n'a pas de menus) : Tk y
# renvoie la touche à Windows, et la fenêtre ne répond plus jusqu'à Échap (mesuré sous Windows)
MENU_KEYS = ("<KeyPress-F10>", "<KeyRelease-F10>", "<KeyPress-Alt_L>", "<KeyRelease-Alt_L>",
             "<KeyPress-Alt_R>", "<KeyRelease-Alt_R>")
INPUTS_CHECK_EVERY = 5.0  # secondes entre deux contrôles de l'écoute du clavier et de la souris
# nations sûres, gardées dans last_nation (« API du jeu » : nom d'avant de engine.API_SOURCE)
CONFIRMED_SOURCES = ("manuel", engine_mod.API_SOURCE, "API du jeu", "raccourci")
NO_FIRE_KEY_TEXT = ("Aucune touche de tir : rien ne part quand tu tires. Choisis-en une dans "
                    "Réglages, onglet « Déclenchement ».")
# « Quand l'image de rechargement apparaît » sans modèle d'image actif : plus rien ne part
NO_SCREEN_TEMPLATE_TITLE = "Aucun son ne partira"
NO_SCREEN_TEMPLATE_TEXT = ("Tu as choisi de lancer le son quand l'image de rechargement apparaît, "
                           "mais tu n'as aucun modèle d'image actif. Va dans Réglages, onglet "
                           "« Détection à l'écran », et choisis « Quand je tire ».")
# première récupération des voix, encore aucun son : attendre, pas « ajoute des sons »
SYNCING_TITLE = "Les voix arrivent"
SYNCING_TEXT = ("Je récupère les voix toutes prêtes (regarde en bas à gauche) : attends quelques "
                "secondes.")
CABLE_STILL_MISSING = ("Le faux micro est toujours introuvable. Si tu viens de l'installer, "
                       "redémarre le PC.")
# erreurs dont le message est déjà une phrase en français à montrer telle quelle
FRIENDLY_ERRORS = {"LibraryError", "NameTaken", "ClipError", "FxError", "UpdateError",
                   "RecorderError", "ArtilleryError", "AppAudioError", "LiveError"}

HOTKEY_LABELS: dict[str, str] = {
    # « photo » et pas « capture » : la page « Son du jeu » appelle « captures » les sons gardés (F6)
    "capture": "Photo de l'écran (réglages avancés)",
    "play": "Jouer un son",
    "toggle": "Pause / reprise",
    "next_nation": "Nation suivante",
    "save_capture": "Garder le son du jeu",
    # (la touche Pause du clavier, donnée d'office ici, ne met PAS l'appli en pause : c'est F9)
    "stop": "Couper tous les sons (pas la pause)",
}
# nom court dans les phrases sur les touches en double (« c'est « Couper tous les sons » qui
# marchera… ») : la précision entre parenthèses ne sert qu'à côté de la touche, dans Réglages
HOTKEY_SHORT: dict[str, str] = {"stop": "Couper tous les sons"}


def screen_reload_ready(cfg: Any) -> bool:
    """Y a-t-il un modèle d'image de rechargement allumé ? (sans lui, la détection à l'écran ne
    lance aucun son : seuls les modèles « apparaît » / « disparaît » déclenchent)"""
    templates = cfg.get("templates", []) if hasattr(cfg, "get") else []
    return any(isinstance(t, dict) and t.get("kind") in ("appear", "disappear")
               and t.get("enabled", True) for t in templates or [])


# pannes de GitHub dites clairement (le détail technique reste dans le fichier journal)
# sons faits par la 2.1.0 remis au niveau commun (levels.py), une fois, peu après le lancement
OLD_LEVELS_DELAY_MS = 2500
OLD_LEVELS_ONE = ("1 son de l'ancienne version est passé à 79 % dans « Mes sons » : il a "
                  "maintenant le même volume que tes autres sons.")
OLD_LEVELS_MANY = ("{count} sons de l'ancienne version sont passés à 79 % dans « Mes sons » : "
                   "ils ont maintenant le même volume que tes autres sons.")
# synchro : voix supprimées que le joueur a remises lui-même à leur place (sync.py)
PUT_BACK_ONE = "Tu as remis une voix à sa place toi-même : je la garde."
PUT_BACK_MANY = "Tu as remis {count} voix à leur place toi-même : je les garde."
GITHUB_BUSY_TEXT = "GitHub reçoit trop de demandes pour l'instant. Réessaie dans une heure."
GITHUB_REFUSED_TEXT = "GitHub refuse de répondre pour l'instant. Réessaie plus tard."
GITHUB_MISSING_TEXT = ("Je ne trouve pas le projet GitHub « {repo} ». Vérifie l'adresse dans "
                       "Réglages ; si tu n'y as pas touché, préviens qui t'aide.")
GITHUB_PORTAL_TEXT = ("Ta connexion demande peut-être de te connecter (Wi-Fi d'hôtel…) : ouvre ton "
                      "navigateur, puis réessaie.")
GITHUB_DISK_TEXT = "Windows m'empêche d'enregistrer les sons. Redémarre le PC, puis réessaie."
SOUNDS_KEPT = " Les sons déjà là restent utilisables."
UPDATE_UNKNOWN_TEXT = "Impossible de vérifier (pas d'internet ?). Réessaie plus tard."


def update_repo() -> str:
    """Le projet GitHub d'où vient le nouvel exe : TOUJOURS celui de l'appli.

    Jamais le réglage « Adresse du projet GitHub » (``github_repo``), qui sert aux sons : un
    copain qui y met son projet ne doit pas décider du programme que tu lances.
    """
    return str(getattr(updater, "UPDATE_REPO", "") or DEFAULTS["github_repo"])


def github_error_text(exc: BaseException | None, repo: str = "", *, sounds: bool = True) -> str:
    """Phrase simple pour une panne de GitHub, selon sa vraie cause (pas toujours « internet »).

    ``sounds`` : récupération des sons (sinon : recherche d'une mise à jour, dans le projet
    officiel, où « introuvable » ne veut rien dire pour le joueur).
    """
    import urllib.error

    if isinstance(exc, urllib.error.HTTPError):
        headers = getattr(exc, "headers", None)
        try:
            remaining = headers.get("X-RateLimit-Remaining") if headers is not None else None
        except Exception:  # noqa: BLE001
            remaining = None
        if exc.code == 429 or (exc.code == 403 and str(remaining) == "0"):
            return GITHUB_BUSY_TEXT
        if exc.code == 403:
            return GITHUB_REFUSED_TEXT
        if exc.code == 404 and sounds and repo:
            return GITHUB_MISSING_TEXT.format(repo=repo)
    elif isinstance(exc, PermissionError) and sounds:
        return GITHUB_DISK_TEXT
    elif isinstance(exc, ValueError):  # page de connexion d'un Wi-Fi à la place de GitHub
        return GITHUB_PORTAL_TEXT
    if updater.broken_https(exc):  # (une réponse de GitHub, HTTPError, n'en est jamais une)
        return updater.BROKEN_HTTPS
    if sounds:
        return "Impossible de joindre GitHub (pas d'internet ?)."
    return UPDATE_UNKNOWN_TEXT


def update_error_text() -> str:
    """Pourquoi la dernière recherche de mise à jour n'a pas répondu (``updater.last_error`` :
    une phrase déjà simple), sinon une phrase passe-partout. À lire juste après un ``check()``
    qui a rendu None (deux recherches en même temps partagent cette variable)."""
    reason = getattr(updater, "last_error", "")
    if isinstance(reason, BaseException):  # (ancienne forme : l'erreur elle-même)
        return github_error_text(reason, sounds=False)
    return str(reason).strip() if isinstance(reason, str) and reason.strip() \
        else UPDATE_UNKNOWN_TEXT


def _already_downloaded(path: Path, size: Any, sha256: Any) -> bool:
    """Le nouvel exe est-il déjà là, complet et vérifié (même taille, même empreinte) ?"""
    import hashlib

    try:
        if not path.is_file() or not size or path.stat().st_size != int(size):
            return False
        if not sha256:
            return False  # rien pour vérifier : on retélécharge
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
        return digest.hexdigest().lower() == str(sha256).lower()
    except (OSError, ValueError, TypeError):
        return False


def _audio_text(name: str) -> str:
    """Un texte du module audio (MONITOR_MISSING_TEXT…), vide s'il n'existe pas."""
    try:
        from wt_soundboard import audio as audio_mod

        return str(getattr(audio_mod, name, "") or "")
    except Exception:  # noqa: BLE001
        return ""


def feedback_tone(what: str, sr: int = 48000) -> tuple[Any, int]:
    """Petits sons du casque : « on » monte, « pause » descend, « nothing » deux notes graves,
    « nation » un bip court, F6 (« keep » : deux notes qui montent, la réplique est gardée ;
    « keep_fail » : deux notes graves, rien de gardé). Rend ``(tableau, fréquence)``."""
    import numpy as np

    notes = {"on": (523.0, 784.0), "pause": (784.0, 523.0), "nothing": (330.0, 330.0),
             "keep": (660.0, 990.0), "keep_fail": (330.0, 330.0)}.get(what, (660.0,))
    parts = []
    for freq in notes:
        t = np.arange(int(sr * 0.09)) / sr
        env = np.minimum(1.0, np.minimum(t / 0.005, (0.09 - t) / 0.03))
        parts.append(0.25 * np.sin(2 * np.pi * freq * t) * env)
        parts.append(np.zeros(int(sr * 0.04)))
    return np.concatenate(parts).astype(np.float32), sr


def _whole_name(audio: Any, name: str) -> str:
    """Nom entier d'un appareil pour l'afficher (Windows coupe certains noms à 31 caractères),
    d'après la liste déjà lue par le son (jamais relue ici, dans le fil de l'interface)."""
    name = str(name).strip()
    devices = getattr(audio, "devices", None)
    if not isinstance(devices, list):
        return name
    try:
        from wt_soundboard import audio as audio_mod

        return str(audio_mod.full_name(name, devices) or name)
    except Exception:  # noqa: BLE001
        return name


def _is_fake_mic(name: str) -> bool:
    """Le nom de la sortie « faux micro » ressemble-t-il vraiment à un faux micro ?"""
    try:
        from wt_soundboard import audio as audio_mod

        return bool(audio_mod.leads_to_mic(name) or audio_mod.is_default_alias(name))
    except Exception:  # noqa: BLE001 - nom bizarre : on ne crie pas au loup
        return True


class _TkGuard:
    """Mode essai : enveloppe l'interpréteur Tcl et lève si on y touche hors du fil principal."""

    def __init__(self, real: Any, ident: int, violations: list[str],
                 releases: list[str] | None = None):
        object.__setattr__(self, "_real", real)
        object.__setattr__(self, "_ident", ident)
        object.__setattr__(self, "_violations", violations)
        object.__setattr__(self, "_releases", releases if releases is not None else [])

    def __getattr__(self, name: str) -> Any:
        if threading.get_ident() != self._ident:
            frame = sys._getframe(1)  # noqa: SLF001
            where = f"{frame.f_code.co_filename}:{frame.f_lineno} ({frame.f_code.co_name})"
            # un objet Tk libéré par le ramasse-miettes dans un autre fil n'est pas une faute :
            # noté à part (``app.thread_releases``), sans lever
            if frame.f_code.co_name == "__del__":
                if len(self._releases) < 200:
                    self._releases.append(f"{name} libéré dans le fil "
                                          f"« {threading.current_thread().name} » : {where}")
            else:
                message = (f"tkinter touché hors du fil principal ({name}) depuis le fil "
                           f"« {threading.current_thread().name} » : {where}")
                self._violations.append(message)
                raise RuntimeError(message)
        return getattr(self._real, name)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self._real, name, value)


class _Bound:
    """Une variable Tk liée à une clé de la config."""

    def __init__(self, var: tk.Variable, transform: Callable[[Any], Any] | None,
                 show: Callable[[Any], Any] | None):
        self.var = var
        self.transform = transform
        self.show = show
        self.callbacks: list[Callable[[], None]] = []
        self.last: Any = None  # dernière valeur rangée connue (pour ne prévenir qu'une fois)


class _NavItem(tk.Frame):
    """Une entrée de la barre latérale."""

    def __init__(self, parent: tk.Misc, key: str, text: str, icon: str,
                 command: Callable[[str], None]):
        super().__init__(parent, cursor="hand2")
        self.key = key
        self.active = False
        self._hover = False
        self.bar = tk.Frame(self, width=max(3, px(4)))
        self.bar.pack(side="left", fill="y")
        self.icon = tk.Label(self, text=icon, width=2, anchor="center", font=theme.font("nav"),
                             borderwidth=0)
        self.icon.pack(side="left", padx=(px(12), px(6)), pady=px(9))
        self.label = tk.Label(self, text=text, anchor="w", font=theme.font("nav"), borderwidth=0)
        self.label.pack(side="left", fill="x", expand=True)
        for w in (self, self.bar, self.icon, self.label):
            w.bind("<Button-1>", lambda _e: command(key), add="+")
            w.bind("<Enter>", lambda _e: self._set_hover(True), add="+")
            w.bind("<Leave>", lambda _e: self._set_hover(False), add="+")
        self.paint()

    def _set_hover(self, on: bool) -> None:
        if on != self._hover:
            self._hover = on
            self.paint()

    def paint(self) -> None:
        c = theme.colors
        bg = c["sidebar_active"] if self.active else (
            c["sidebar_hover"] if self._hover else c["sidebar"])
        fg = c["fg"] if (self.active or self._hover) else c["muted"]
        self.configure(background=bg)
        self.bar.configure(background=c["accent"] if self.active else bg)
        self.icon.configure(background=bg, foreground=c["accent"] if self.active else fg)
        self.label.configure(background=bg, foreground=fg,
                             font=theme.font("bold" if self.active else "nav"))


class App(tk.Tk):
    """L'appli. ``base`` : dossier de l'appli (config, sons, journal) ; par défaut celui du .exe.

    ``network=False`` : ni vérification de mise à jour ni synchro GitHub au démarrage.
    ``listen=False`` : pas d'écoute globale du clavier et de la souris (essais).
    ``strict_threads=True`` : lève dès qu'un fil autre que le principal touche à tkinter (essais).
    ``notes`` : messages à montrer au démarrage (dits avant l'ouverture de la fenêtre par ``main``).
    """

    theme = theme

    def __init__(self, base: Path | str | None = None, *, network: bool = True,
                 listen: bool = True, strict_threads: bool = False,
                 notes: tuple[str, ...] | list[str] = ()):
        boot = time.perf_counter()
        self.boot_times: list[tuple[str, float]] = []  # (étape, secondes) : où part le démarrage

        def mark(step: str) -> None:
            nonlocal boot
            now = time.perf_counter()
            self.boot_times.append((step, now - boot))
            boot = now

        self._main_ident = threading.get_ident()
        self.thread_violations: list[str] = []
        # objets Tk (images…) libérés par le ramasse-miettes dans un autre fil : pas une faute,
        # mais ce fil doit alors attendre le fil principal ; noté ici en mode essai
        self.thread_releases: list[str] = []
        self._open_window(strict_threads)
        mark("fenêtre")
        self.errors: list[str] = []  # erreurs attrapées dans les rappels (utile aux essais)
        self.network = network
        self._listen = listen
        self._notes = [str(n) for n in notes if n]
        self._closing = False
        self._closed = False
        self._calls: queue.SimpleQueue = queue.SimpleQueue()
        self._bg_threads: set[threading.Thread] = set()
        self._bg_count = 0
        self._busy: dict[int, str] = {}
        self._busy_next = 0
        self._vars: dict[str, _Bound] = {}
        self._var_sync = False
        self._save_job: str | None = None
        self._poll_job: str | None = None
        self._rebind_job: str | None = None
        self._save_failed = False
        self._poll_count = 0
        # on_tick fautif, par page : [erreurs de suite, en pause jusqu'à, dernière trace écrite à]
        self._tick_state: dict[str, list[float]] = {}
        self._event_errors: dict[tuple[str, str], int] = {}
        self._loop_reported = -TICK_REPORT_EVERY
        self._last_error_toast = 0.0
        self.activity: collections.deque[tuple[str, str]] = collections.deque(maxlen=400)
        self.hotkey_labels: dict[str, str] = dict(HOTKEY_LABELS)
        self.audio_problem: list[str] = []  # sorties audio arrêtées toutes seules
        self.update_info: Any = None  # updater.UpdateInfo quand une vérification a répondu
        self.fx_ok: bool | None = None  # None : pas encore vérifié
        self.syncing = False
        self.audio_restarting = False  # une relance du son est en cours
        self.audio_recovering = False  # le moteur relance le son tout seul (appareil coupé)
        self.audio_gave_up = False  # … et il a abandonné : il faut cliquer « Relancer le son »
        # textes des messages « le son s'est arrêté, clique… » (restent jusqu'à ce qu'on les ferme)
        self._click_restart_texts: set[str] = {AUDIO_STOPPED_TEXT}
        self._updating = False
        self._has_sound = True
        self._sound_total = 0
        self._recount_at = 0.0
        self._counts: dict[bool, dict] = {}  # comptages des sons, partagés (voir sound_counts)
        self._hidden = False  # fenêtre réduite : la boucle ralentit
        self._band_state: tuple = ()
        # tir sans son : dit une fois par lancement et par nation (None : nation inconnue)
        self._no_sound_said: set[str | None] = set()
        self._inputs_checked_at = time.monotonic()

        self.cfg = Config(Path(base) / "config.json") if base is not None else Config()
        self.base: Path = self.cfg.base
        # la taille de l'interface est celle du démarrage : la changer en route grossirait les
        # textes mais pas les widgets déjà créés (le nouveau réglage vaut au prochain lancement)
        self._ui_scale = self.cfg.get("ui_scale", 1.0)
        mark("réglages")
        for wait in START_RETRY_WAITS + (None,):
            try:
                theme.apply(self, self.cfg.get("theme", "dark"), self._ui_scale)
                break
            except tk.TclError as exc:
                # Windows : Tcl rate parfois la lecture d'un fichier du thème (antivirus qui le
                # tient…). Le thème reste alors chargé à moitié et ne se relit pas dans la même
                # fenêtre : on repart d'une fenêtre neuve (rien d'autre n'y est encore posé).
                if wait is None:
                    raise
                log.warning("Thème illisible (%s) : nouvel essai avec une fenêtre neuve", exc)
                try:
                    tk.Tk.destroy(self)
                except tk.TclError:
                    pass
                for leftover in ("_wt_themed", "_sv_ttk_loaded", "_wt_images"):
                    self.__dict__.pop(leftover, None)
                time.sleep(wait)
                self._open_window(strict_threads)
        mark("thème")
        self.title(APP_NAME)
        set_window_icon(self)
        # 1060 × 720 à l'échelle de l'écran, sans jamais dépasser un petit écran de portable :
        # la vraie zone de travail (sans la barre des tâches), moins le cadre de la fenêtre
        area_left, area_top, area_right, area_bottom = work_area(self)
        frame_w, frame_h = frame_extra(self)
        screen_w = max(1, area_right - area_left - frame_w)
        screen_h = max(1, area_bottom - area_top - frame_h)
        width, height = min(px(1060), screen_w), min(px(720), screen_h)
        # au milieu de la zone de travail : le bas ne passe pas sous la barre des tâches
        left = area_left + max(0, (screen_w - width) // 2)
        top = area_top + max(0, (screen_h - height) // 2)
        self.geometry(f"{width}x{height}+{left}+{top}")
        self.minsize(min(px(940), screen_w), min(px(640), screen_h))
        self._install_error_hook()
        updater.cleanup(self.base)
        if exe_dir() != self.base:
            updater.cleanup(exe_dir())
        install_wheel(self)

        mark("préparation")
        # la connexion sécurisée (synchro, mise à jour) est préparée maintenant, en même temps
        # que le reste : faite plus tard, pendant que le son tourne, elle coupait le faux micro
        # un instant (lecture des certificats de Windows, 0,1 s de calcul qui bloque Python)
        tls = threading.Thread(target=updater.prepare_network, name="wt-tls", daemon=True)
        if network:
            tls.start()
        self.engine = Engine(self.cfg)
        self._release_leftover_ptt()
        mark("moteur")
        self.inputs = InputManager()
        self.inputs_active = False
        self.capture: Any = None
        self.capture_reason = ""
        self._init_capture()
        mark("capture du son du PC")

        self._build_layout()
        mark("cadre")
        if tls.is_alive():
            tls.join(timeout=TLS_WAIT_S)  # avant d'ouvrir le son
            mark("connexion sécurisée")
        self.engine.start()
        mark("moteur lancé")
        self.rebind_inputs()
        if listen:
            self.inputs.start()
            self.inputs_active = bool(self.inputs.available)
        mark("raccourcis")

        self.pages: dict[str, Page] = {}
        self.current_page: str = ""
        for key, title, _icon in pages_pkg.NAV:
            self._create_page(key, title)
            mark(f"page {key}")
        # une page a pu déclarer un raccourci à elle (app.var("hotkeys.arty_map", default="f4"))
        self.rebind_inputs()
        self._recount()
        self.show_page("home")
        self._refresh_band(force=True)

        # la croix demande d'abord (fermer coupe ta voix chez tes coéquipiers) ; close() reste la
        # vraie sortie
        self.protocol("WM_DELETE_WINDOW", self.ask_close)
        # arrêt du PC ou fin de session : Windows prévient (WM_QUERYENDSESSION), puis termine le
        # programme sans passer par close() : on enregistre tout de suite ce qui ne l'est pas
        self.protocol("WM_SAVE_YOURSELF", self._session_ending)
        self._poll_job = self.after(POLL_MS, self._poll)
        self.bind("<Map>", self._on_map, add="+")
        self._block_menu_keys()
        mark("affichage")
        close_splash()
        self.deiconify()
        theme_window(self)
        mark("fenêtre montrée")
        log.info("Démarrage en %.1f s : %s", sum(t for _s, t in self.boot_times),
                 ", ".join(f"{step} {seconds:.1f}" for step, seconds in self.boot_times
                           if seconds >= 0.05))
        self._startup_messages()
        self._startup_tasks()

    # ================================================================ démarrage
    def _open_window(self, strict_threads: bool) -> None:
        """Crée la fenêtre Tk, encore cachée (peut être rappelé après ``tk.Tk.destroy``)."""
        for attempt, wait in enumerate(START_RETRY_WAITS + (None,)):
            try:
                tk.Tk.__init__(self)
                break
            except tk.TclError as exc:
                # Windows : au tout premier lancement, Tcl n'arrive parfois pas à lire ses propres
                # fichiers (l'antivirus les examine juste après leur écriture) : « couldn't read
                # file …init.tcl: No error », « invalid command name tcl_findLibrary », « Can't
                # find a usable tk.tcl »… Un nouvel essai un instant plus tard suffit.
                if wait is None:
                    raise
                log.warning("Fenêtre impossible à créer (%s) : nouvel essai n° %d", exc, attempt + 2)
                time.sleep(wait)
        if strict_threads:
            self.tk = _TkGuard(self.tk, self._main_ident, self.thread_violations,
                               self.thread_releases)
        self.withdraw()

    def _install_error_hook(self) -> None:
        def notify(text: str) -> None:
            now = time.monotonic()
            if now - self._last_error_toast > 5.0:  # pas une rafale de messages identiques
                self._last_error_toast = now
                self.toast(text, "error", 6000)

        logsetup.install_tk(self, notify)
        inner = self.report_callback_exception

        def report(exc_type: Any, exc: Any, tb: Any) -> None:
            self._remember_error(f"{getattr(exc_type, '__name__', exc_type)}: {exc}")
            inner(exc_type, exc, tb)

        self.report_callback_exception = report  # type: ignore[method-assign]

    def _init_capture(self) -> None:
        """Prépare la capture du son du PC (elle n'est lancée que par la page « Son du jeu »)."""
        try:
            from wt_soundboard.recorder import LoopbackCapture

            ok, reason = LoopbackCapture.available()
            if ok:
                self.capture = LoopbackCapture(self.cfg.get("capture_seconds", 6.0),
                                               self.cfg.get("capture_device", "") or None)
            else:
                self.capture_reason = reason or "La capture du son du PC ne marche pas ici."
        except Exception as exc:  # noqa: BLE001
            log.exception("Capture du son du PC indisponible")
            self.capture = None
            # le détail technique est au journal (log.exception ci-dessus)
            self.capture_reason = "La capture du son du PC ne marche pas ici."

    def _startup_messages(self) -> None:
        build = updater.current_build()
        log.info("Interface prête, version %s", build.get("sha", "dev"))
        if self.cfg.load_error:
            self.log(self.cfg.load_error)
            self.toast(self.cfg.load_error, "warn", 0)
        if getattr(self.cfg, "dropped_keys", None):
            self.log(config_mod.DROPPED_KEYS_TEXT)
            self.toast(config_mod.DROPPED_KEYS_TEXT, "warn", 12000)
            self.schedule_save()
        meta_error = getattr(self.engine.library, "meta_error", None)
        if meta_error:
            self.log(meta_error)
            self.toast(meta_error, "warn", 0)
        problem = logsetup.problem()
        if problem:
            self.log(problem)
        for note in self._notes:  # dits par main() avant la fenêtre (appli lancée depuis un zip…)
            self.log(note)
            self.toast(note, "warn", 0)
        locked = folder_problem(self.cfg.base)
        if locked:  # dossier protégé (Program Files…) : rien ne pourra être enregistré
            self.log(locked)
            self.toast(locked, "error", 0)
        if not self.inputs.available:
            self.log(NO_INPUTS_TEXT)
            if self._listen:  # (pas dans les essais, qui n'écoutent rien)
                self.toast(NO_INPUTS_TEXT, "error", 0)
        duplicates = self.key_conflicts()
        if duplicates:
            keys = ", ".join(key_label(k) for k, _ in duplicates)
            self.log(f"Attention : une même touche sert à plusieurs choses ({keys}). "
                     "Regarde les raccourcis dans Réglages.")
        self.log(STARTED_TEXT)

    def _startup_tasks(self) -> None:
        from wt_soundboard import fx

        def fx_done(ok: bool) -> None:
            self.fx_ok = bool(ok)
            if not ok:
                self.log("Les effets sonores ne sont pas disponibles sur ce PC.")
            self._emit("fx", self.fx_ok)

        if self.cfg.get("radio_enabled", False):
            # effet radio coché : le son le prépare de toute façon (scipy chargé avant d'ouvrir
            # les flux) ; la réponse sûre ne coûte presque rien de plus
            self.run_bg(lambda: fx.available(load=True), fx_done, lambda _exc: fx_done(False))
        elif not fx.available():
            fx_done(False)  # scipy absent : on le sait tout de suite, sans rien charger
        # sinon scipy n'est PAS chargé au démarrage (58 Mo et ~1 s de calcul pour rien) :
        # fx_ok reste None (« sans doute oui ») jusqu'au premier effet
        if self.network and self.cfg.get("check_updates", True):
            self.after(1500, lambda: self.check_updates(manual=False))
        if self.network and self.cfg.get("auto_sync", False):
            self.after(600, lambda: self.sync_sounds(quiet=True))
        self.after(OLD_LEVELS_DELAY_MS, self.lower_old_levels)

    def lower_old_levels(self) -> None:
        """Une fois après la mise à jour (levels.py) : les sons faits par la 2.1.0, plus forts
        de 2 dB que les autres, passent à 79 % dans « Mes sons ». En fond, après la synchro
        (qui range les voix de GitHub) ; aucun fichier n'est réécrit."""
        from wt_soundboard import levels

        if self._closing or not levels.needed(self.cfg):
            return
        if self.syncing:  # la synchro range encore les voix : on attend qu'elle ait fini
            self.after(OLD_LEVELS_DELAY_MS, self.lower_old_levels)
            return
        library, cfg = self.engine.library, self.cfg

        def done(lowered: Any) -> None:
            if self._closing:
                return
            self.schedule_save()
            count = len(lowered or [])
            if count:
                self.refresh_library()
                self.log(OLD_LEVELS_ONE if count == 1 else OLD_LEVELS_MANY.format(count=count))

        self.run_bg(lambda: levels.lower_old_levels(library, cfg), done, lambda _exc: None)

    # ================================================================ mise en page
    def _build_layout(self) -> None:
        c = theme.colors
        self.columnconfigure(1, weight=1)
        self.rowconfigure(0, weight=1)

        # --- barre latérale
        self.sidebar = tk.Frame(self, background=c["sidebar"], width=px(196))
        self.sidebar.grid(row=0, column=0, sticky="ns")
        self.sidebar.pack_propagate(False)
        head = ttk.Frame(self.sidebar, style="Side.TFrame", padding=(px(18), px(20), px(12), px(16)))
        head.pack(fill="x")
        self._side_head = head
        ttk.Label(head, text=APP_NAME, style="SideTitle.TLabel").pack(anchor="w")
        self._side_subtitle = ttk.Label(head, text="Les sons de ton équipage", style="SideMuted.TLabel")
        self._side_subtitle.pack(anchor="w")
        self.nav: dict[str, _NavItem] = {}
        self._side_gap: tk.Frame | None = None
        for key, text, icon in pages_pkg.NAV:
            if key == "settings":  # petit espace avant Réglages / Aide
                self._side_gap = tk.Frame(self.sidebar, background=c["sidebar"], height=px(14))
                self._side_gap.pack(fill="x")
            item = _NavItem(self.sidebar, key, text, icon, self.show_page)
            item.pack(fill="x")
            self.nav[key] = item
        self._side_level = 0  # 0 : menu normal ; 1 à 3 : de plus en plus serré (petit écran)
        self._side_full: tuple[int, int, int] | None = None

        foot = ttk.Frame(self.sidebar, style="Side.TFrame", padding=(px(16), px(8), px(12), px(12)))
        foot.pack(side="bottom", fill="x")
        self._busy_box = ttk.Frame(foot, style="Side.TFrame")
        self._busy_bar = ttk.Progressbar(self._busy_box, mode="indeterminate", length=px(150))
        self._busy_bar.pack(fill="x")
        self._busy_label = ttk.Label(self._busy_box, text="", style="SideMuted.TLabel",
                                     wraplength=px(160), justify="left")
        self._busy_label.pack(anchor="w", pady=(px(4), px(8)))
        self._update_button = ttk.Button(foot, text="● Mise à jour disponible",
                                         style="Side.Flat.TButton", command=self.start_update)
        self._version_label = ttk.Label(foot, text=self.version_text(), style="SideMuted.TLabel")
        self._version_label.pack(anchor="w")
        self._side_foot = foot
        # petit écran à grande taille d'interface : le menu se resserre pour que « Réglages » et
        # « Aide » restent visibles (sinon le joueur ne peut plus remettre la taille normale)
        for widget in (self.sidebar, foot):
            widget.bind("<Configure>", lambda _e: self._fit_sidebar(), add="+")

        # --- zone de droite : bandeau d'état + page
        self.main = ttk.Frame(self)
        self.main.grid(row=0, column=1, sticky="nsew")
        self.main.rowconfigure(2, weight=1)
        self.main.columnconfigure(0, weight=1)
        self.band = ttk.Frame(self.main, style="Band.TFrame", padding=(px(20), px(10), px(16), px(10)))
        self.band.grid(row=0, column=0, sticky="ew")
        ttk.Frame(self.main, style="Line.TFrame", height=1).grid(row=1, column=0, sticky="ew")
        self.content = ttk.Frame(self.main)
        self.content.grid(row=2, column=0, sticky="nsew")
        self.content.rowconfigure(0, weight=1)
        self.content.columnconfigure(0, weight=1)
        self.toasts = ToastHost(self.content)
        self._build_band()

    # menu de gauche resserré : (marges du titre, espace autour de chaque entrée, en pixels
    # avant l'échelle), sous-titre montré, espace avant Réglages montré, titre montré
    _SIDE_LEVELS = (((20, 16), 9, True, True, True), ((8, 6), 6, False, True, True),
                    ((6, 4), 3, False, False, True), ((0, 0), 1, False, False, False))

    def _fit_sidebar(self) -> None:
        """Choisit le menu de gauche le moins serré qui tient dans la hauteur de la fenêtre."""
        try:
            available = self.sidebar.winfo_height()
            if available <= 1:
                return
            if self._side_full is None:  # mesures du menu normal (avant tout resserrement)
                if self._side_level:
                    return
                item = next(iter(self.nav.values()))
                self._side_full = (self._side_head.winfo_reqheight(),
                                   item.winfo_reqheight(),
                                   self._side_subtitle.winfo_reqheight())
            head, item, subtitle = self._side_full
            title = head - subtitle - px(20) - px(16)
            foot = self._side_foot.winfo_reqheight()
            count = len(self.nav)
            level = len(self._SIDE_LEVELS) - 1
            for index, (pads, pady, sub, gap, top) in enumerate(self._SIDE_LEVELS):
                need = (((title + (subtitle if sub else 0) + px(pads[0]) + px(pads[1])) if top else 0)
                        + count * (item - 2 * px(9) + 2 * px(pady))
                        + (px(14) if gap else 0) + foot)
                if need <= available:
                    level = index
                    break
            if level != self._side_level:
                self._apply_side_level(level)
        except (tk.TclError, StopIteration, AttributeError):
            pass

    def _apply_side_level(self, level: int) -> None:
        pads, pady, sub, gap, top = self._SIDE_LEVELS[level]
        self._side_level = level
        first = next(iter(self.nav.values()))
        if top:
            self._side_head.configure(padding=(px(18), px(pads[0]), px(12), px(pads[1])))
            if not self._side_head.winfo_manager():
                self._side_head.pack(fill="x", before=first)
        else:
            self._side_head.pack_forget()
        if sub:
            if not self._side_subtitle.winfo_manager():
                self._side_subtitle.pack(anchor="w")
        else:
            self._side_subtitle.pack_forget()
        if self._side_gap is not None:
            if gap:
                if not self._side_gap.winfo_manager():
                    self._side_gap.pack(fill="x", before=self.nav["settings"])
            else:
                self._side_gap.pack_forget()
        for item in self.nav.values():
            item.icon.pack_configure(pady=px(pady))

    def _build_band(self) -> None:
        band = self.band
        self._status_dot = StatusDot(band, "off", "Démarrage…", size=20, zone="Band", strong=True)
        self._status_dot.pack(side="left")
        for w in (self._status_dot, *self._status_dot.winfo_children()):
            w.bind("<Button-1>", lambda _e: self.show_page("home"), add="+")
            Tooltip(w, lambda: self.status()[2])
        # symboles du plan de base seulement : le premier emoji « double » (🔄, 🎧…) fait parcourir
        # toutes les polices du PC à Tk (1,2 s au premier lancement après démarrage de Windows)
        self._restart_button = ttk.Button(band, text=RESTART_LABEL, command=self.restart_audio)

        self._pause_button = ttk.Button(band, text=PAUSE_LABEL, width=11, style="Big.TButton",
                                        command=self.toggle_pause)
        self._pause_button.pack(side="right")
        Tooltip(self._pause_button, lambda: self._pause_tip())

        meters = ttk.Frame(band, style="Band.TFrame")
        meters.pack(side="right", padx=(px(8), px(18)))
        self._meters_box = meters
        band.bind("<Configure>", lambda _e: self._fit_band(), add="+")
        self._meters: dict[str, VuMeter] = {}
        for row, (key, text, tip) in enumerate((
                ("mic", "Micro", "Ta voix, telle qu'elle part vers tes coéquipiers."),
                ("out", "Sons", "Les sons envoyés dans ton micro."))):
            label = ttk.Label(meters, text=text, style="BandMuted.TLabel")
            label.grid(row=row, column=0, sticky="w", padx=(0, px(8)), pady=px(2))
            meter = VuMeter(meters, width=96, height=7, zone="Band")
            meter.grid(row=row, column=1, pady=px(2))
            Tooltip(label, tip)
            Tooltip(meter, tip)
            self._meters[key] = meter

        nation = ttk.Frame(band, style="Band.TFrame", cursor="hand2")
        nation.pack(side="left", padx=(px(22), 0))
        self._nation_box = nation
        self._flag_label = ttk.Label(nation, style="Band.TLabel")
        self._flag_label.pack(side="left")
        names = ttk.Frame(nation, style="Band.TFrame")
        names.pack(side="left", padx=(px(10), 0))
        self._nation_label = ttk.Label(names, text="", style="BandStrong.TLabel")
        self._nation_label.pack(anchor="w")
        self._nation_hint = ttk.Label(names, text="", style="BandMuted.TLabel")
        self._nation_hint.pack(anchor="w")
        for w in (nation, self._flag_label, names, self._nation_label, self._nation_hint):
            w.bind("<Button-1>", lambda _e: self.show_page("home"), add="+")

    def _fit_band(self) -> None:
        """Fenêtre étroite : les vumètres laissent la place à l'état et à la nation."""
        width = self.band.winfo_width()
        if width <= 1:
            return
        need = (self._status_dot.winfo_reqwidth() + self._nation_box.winfo_reqwidth() + px(22)
                + self._pause_button.winfo_reqwidth() + self._meters_box.winfo_reqwidth() + px(26)
                + px(36))
        if self._restart_button.winfo_manager():
            need += self._restart_button.winfo_reqwidth() + px(14)
        shown = bool(self._meters_box.winfo_manager())
        if need > width and shown:
            self._meters_box.pack_forget()
        elif need <= width and not shown:
            self._meters_box.pack(side="right", padx=(px(8), px(18)))

    def _pause_tip(self) -> str:
        key = self.cfg["hotkeys"].get("toggle", "") if isinstance(self.cfg["hotkeys"], dict) else ""
        extra = f" (touche {key_label(key)})" if key else ""
        if self.cfg["enabled"]:
            return "Arrête les sons automatiques" + extra + ". Les boutons marchent toujours."
        return "Relance les sons automatiques" + extra + "."

    def _create_page(self, key: str, title: str) -> None:
        cls = pages_pkg.page_class(key, title)
        try:
            page = cls(self.content, self)
        except Exception as exc:  # noqa: BLE001 - une page cassée ne bloque pas les autres
            log.exception("La page %s ne s'ouvre pas", key)
            self._remember_error(f"page {key}: {type(exc).__name__}: {exc}")
            for child in self.content.winfo_children():  # restes de la page ratée
                if child not in self.pages.values() and not isinstance(child, tk.Toplevel) \
                        and child not in self.toasts.toasts:
                    child.destroy()
            page = pages_pkg.error_page(key, title, f"{type(exc).__name__} : {exc}")(
                self.content, self)
        self.pages[key] = page

    def add_page(self, cls: type[Page], *, nav_text: str = "", icon: str = "•") -> Page:
        """Ajoute une page en plus (démonstrations, essais). Elle apparaît en bas de la barre."""
        key = cls.key
        page = cls(self.content, self)
        self.pages[key] = page
        if key not in self.nav:
            item = _NavItem(self.sidebar, key, nav_text or cls.title or key, icon, self.show_page)
            item.pack(fill="x")
            self.nav[key] = item
        return page

    # ================================================================ fils et appels différés
    def in_main_thread(self) -> bool:
        return threading.get_ident() == self._main_ident

    def call_soon(self, fn: Callable[..., Any], *args: Any) -> None:
        """Depuis n'importe quel fil : ``fn(*args)`` sera exécuté dans le fil principal.

        Sans effet une fois l'appli en train de se fermer.
        """
        if not self._closing:
            self._calls.put((fn, args))

    def run_bg(self, work: Callable[[], Any], on_done: Callable[[Any], None] | None = None,
               on_error: Callable[[BaseException], None] | None = None,
               busy_text: str | None = None) -> threading.Thread:
        """Lance ``work()`` dans un fil de travail (à appeler depuis le fil principal).

        ``on_done(résultat)`` puis ``on_error(exception)`` sont appelés dans le fil principal.
        Sans ``on_error`` : l'erreur est écrite au journal et un message court s'affiche.
        ``busy_text`` : phrase affichée en bas de la barre latérale pendant le travail.
        ``work`` ne doit PAS toucher à tkinter (ni lire une variable Tk).
        """
        token = self.set_busy(busy_text) if busy_text else None
        self._bg_count += 1

        def runner() -> None:
            try:
                result = work()
            except BaseException as exc:  # noqa: BLE001 - tout doit revenir au fil principal
                if not isinstance(exc, Exception):
                    raise
                log.warning("Travail de fond en échec", exc_info=True)
                self.call_soon(self._bg_finished, thread, token, on_error, exc, True)
            else:
                self.call_soon(self._bg_finished, thread, token, on_done, result, False)

        thread = threading.Thread(target=runner, name=f"wt-ui-travail-{self._bg_count}", daemon=True)
        self._bg_threads.add(thread)
        thread.start()
        return thread

    def _bg_finished(self, thread: threading.Thread, token: int | None,
                     callback: Callable[[Any], None] | None, value: Any, failed: bool) -> None:
        self._bg_threads.discard(thread)
        if token is not None:
            self.clear_busy(token)
        if callback is not None:
            callback(value)
        elif failed:
            self.toast(self.error_text(value), "error", 6000)

    @staticmethod
    def error_text(exc: BaseException) -> str:
        """Phrase à montrer pour une erreur : son message s'il est déjà en français simple."""
        if any(cls.__name__ in FRIENDLY_ERRORS for cls in type(exc).__mro__) and str(exc).strip():
            return str(exc)
        return GENERIC_ERROR

    def set_busy(self, text: str) -> int:
        """Affiche « travail en cours » en bas de la barre latérale ; rend un jeton pour ``clear_busy``."""
        self._busy_next += 1
        self._busy[self._busy_next] = text
        self._show_busy()
        return self._busy_next

    def update_busy(self, token: int, text: str) -> None:
        if token in self._busy:
            self._busy[token] = text
            self._show_busy()

    def clear_busy(self, token: int) -> None:
        self._busy.pop(token, None)
        self._show_busy()

    def _show_busy(self) -> None:
        if self._closed:
            return
        if self._busy:
            self._busy_label.configure(text=list(self._busy.values())[-1])
            if not self._busy_box.winfo_manager():
                self._busy_box.pack(fill="x", before=self._version_label)
                self._busy_bar.start(12)
        elif self._busy_box.winfo_manager():
            self._busy_bar.stop()
            self._busy_box.pack_forget()

    # ================================================================ config liée à des variables
    def _cfg_get(self, key: str, default: Any = None) -> Any:
        node: Any = self.cfg.data
        parts = key.split(".")
        for part in parts[:-1]:
            nxt = node.get(part) if isinstance(node, dict) else None
            if not isinstance(nxt, dict):
                nxt = {}
                node[part] = nxt
            node = nxt
        if parts[-1] not in node:
            node[parts[-1]] = default
        return node[parts[-1]]

    def _cfg_has(self, key: str) -> bool:
        node: Any = self.cfg.data
        for part in key.split("."):
            if not isinstance(node, dict) or part not in node:
                return False
            node = node[part]
        return True

    def _cfg_set(self, key: str, value: Any) -> None:
        node: Any = self.cfg.data
        parts = key.split(".")
        for part in parts[:-1]:
            node = node.setdefault(part, {})
        node[parts[-1]] = value

    def var(self, key: str, kind: type[tk.Variable] = tk.StringVar,
            on_change: Callable[[], None] | None = None,
            transform: Callable[[Any], Any] | None = None, *,
            show: Callable[[Any], Any] | None = None, default: Any = None) -> tk.Variable:
        """Variable Tk liée à la clé ``key`` de la config (sauvegarde différée toute seule).

        - ``key`` peut viser un sous-dictionnaire : ``"hotkeys.play"``.
        - Le même ``key`` rend toujours la MÊME variable (deux pages restent d'accord) ; chaque
          appel peut ajouter son ``on_change()`` : sans argument, appelé chaque fois que la
          valeur rangée change vraiment, que le changement vienne de l'interface ou du moteur
          (pause par raccourci, nation suivante). Un ``on_change`` qui plante est signalé et
          n'empêche pas les autres. Quand le changement vient de l'interface, les pages
          reçoivent aussi ``on_event("config", key)``.
        - ``transform(valeur affichée) -> valeur rangée`` et ``show(valeur rangée) -> valeur
          affichée`` (ex. « (automatique) » ↔ «  ») : ceux du premier appel sont gardés.
          C'est dans ``transform`` qu'on borne une valeur ; s'il lève ValueError, TypeError ou
          ArithmeticError (champ vide passé à ``float``…), la valeur est ignorée sans message.
        - ``default`` : valeur mise dans la config si la clé n'existe pas encore.
        - Une valeur illisible (champ vide dans un nombre…) est ignorée, rien n'est rangé.
        - Une touche (``fire_key``, ``ptt_key``, ``hotkeys.*``) changée, ou créée par
          ``default``, rebranche les raccourcis toute seule.
        """
        bound = self._vars.get(key)
        if bound is None:
            if default is None:
                default = {tk.BooleanVar: False, tk.IntVar: 0, tk.DoubleVar: 0.0}.get(kind, "")
            created = not self._cfg_has(key)
            value = self._cfg_get(key, default)
            bound = _Bound(None, transform, show)  # type: ignore[arg-type]
            bound.last = value
            if show is not None:
                value = show(value)
            try:
                variable = kind(master=self, value=value)
            except (tk.TclError, ValueError, TypeError):
                variable = kind(master=self)
            bound.var = variable
            variable.trace_add("write", lambda *_a, k=key: self._var_changed(k))
            self._vars[key] = bound
            if created and self._is_key_setting(key):
                self._rebind_later()  # un raccourci tout neuf : il faut le brancher
        if on_change is not None and on_change not in bound.callbacks:
            bound.callbacks.append(on_change)
        return bound.var

    @staticmethod
    def _is_key_setting(key: str) -> bool:
        return key in ("fire_key", "ptt_key") or key.startswith("hotkeys.")

    def _var_changed(self, key: str) -> None:
        if self._var_sync:
            return
        bound = self._vars[key]
        try:
            value = bound.var.get()
        except (tk.TclError, ValueError):
            return
        if bound.transform is not None:
            try:
                value = bound.transform(value)
            except (ValueError, TypeError, ArithmeticError):
                return  # valeur en cours de frappe, pas encore lisible : rien n'est rangé
        if self._cfg_get(key) == value:
            return
        self._cfg_set(key, value)
        bound.last = value
        self.schedule_save()
        if self._is_key_setting(key):
            self._rebind_later()
        self._run_callbacks(key, bound)
        self._emit("config", key)

    def _run_callbacks(self, key: str, bound: _Bound) -> None:
        for callback in list(bound.callbacks):
            try:
                callback()
            except Exception as exc:  # noqa: BLE001 - un rappel fautif ne bloque pas les autres
                self._report(f"on_change de « {key} »", exc)

    def sync_vars(self) -> None:
        """Remet les variables liées d'accord avec la config (après un changement fait ailleurs).

        Les ``on_change`` des variables dont la valeur rangée a changé sont appelés.
        """
        changed: list[tuple[str, _Bound]] = []
        self._var_sync = True
        try:
            for key, bound in self._vars.items():
                value = self._cfg_get(key)
                if value != bound.last:
                    bound.last = value
                    changed.append((key, bound))
                shown = bound.show(value) if bound.show is not None else value
                try:
                    if bound.var.get() != shown:
                        bound.var.set(shown)
                except (tk.TclError, ValueError):
                    try:
                        bound.var.set(shown)
                    except (tk.TclError, ValueError):
                        pass
        finally:
            self._var_sync = False
        for key, bound in changed:
            self._run_callbacks(key, bound)

    def schedule_save(self) -> None:
        """Enregistre la config dans un instant (plusieurs demandes = une seule écriture)."""
        if self._closing:
            return
        if not self.in_main_thread():
            self.call_soon(self.schedule_save)
            return
        if self._save_job is not None:
            self.after_cancel(self._save_job)
        self._save_job = self.after(SAVE_DELAY_MS, self.save_now)

    def save_now(self) -> bool:
        """Enregistre la config tout de suite. Faux si l'écriture a échoué (le joueur est prévenu)."""
        if self._save_job is not None:
            try:
                self.after_cancel(self._save_job)
            except tk.TclError:
                pass
            self._save_job = None
        try:
            self.cfg.save()
        except (OSError, TypeError, ValueError) as exc:
            log.warning("Sauvegarde des réglages impossible : %s", exc)
            if not self._save_failed and not self._closing:
                self._save_failed = True
                read_only = isinstance(exc, config_mod.ReadOnlySettings)
                self.toast(SETTINGS_READ_ONLY_TEXT.format(file=self.cfg.path) if read_only
                           else SAVE_FAILED_TEXT, "error", 8000)
            return False
        self._save_failed = False
        return True

    # ================================================================ messages
    def toast(self, text: str, kind: str = "info", ms: int = 3500, *,
              action: tuple[str, Callable[[], None]] | None = None) -> None:
        """Message court en bas de la fenêtre. ``kind`` : info | ok | warn | error.

        ``ms=0`` : reste jusqu'à ce qu'on le ferme. ``action=("Annuler", fonction)`` ajoute un
        bouton. Peut être appelé depuis n'importe quel fil.
        """
        if self._closing:
            return
        if not self.in_main_thread():
            self.call_soon(lambda: self.toast(text, kind, ms, action=action))
            return
        self.toasts.show(text, kind, ms, action=action)

    def log(self, text: str) -> None:
        """Ajoute une ligne au journal d'activité (``app.activity``) et au fichier journal.

        Les pages la reçoivent par ``on_event("log", texte)``. Peut être appelé de n'importe quel fil.
        """
        if self._closing:
            return
        if not self.in_main_thread():
            self.call_soon(self.log, text)
            return
        text = str(text)
        self.activity.append((time.strftime("%H:%M:%S"), text))
        activity_log.info(text)
        self._emit("log", text)

    def _remember_error(self, text: str) -> None:
        """Note une erreur dans ``app.errors`` (les 200 dernières seulement)."""
        self.errors.append(text)
        if len(self.errors) > MAX_ERRORS_KEPT:
            del self.errors[:-MAX_ERRORS_KEPT]

    def _report(self, where: str, exc: BaseException) -> None:
        """Erreur dans un rappel de page : au journal, et un message court (pas en rafale)."""
        log.error("Erreur dans %s", where, exc_info=exc)
        self._remember_error(f"{where}: {type(exc).__name__}: {exc}")
        now = time.monotonic()
        if now - self._last_error_toast > 5.0 and not self._closing:
            self._last_error_toast = now
            self.toasts.show(GENERIC_ERROR, "error", 6000)

    def _emit(self, kind: str, payload: Any = None) -> None:
        """Prévient toutes les pages (visibles ou non)."""
        if self._closing:
            return
        for key, page in list(getattr(self, "pages", {}).items()):
            try:
                page.on_event(kind, payload)
            except Exception as exc:  # noqa: BLE001 - une page ne doit pas bloquer les autres
                # une page fautive sur un événement fréquent ne doit pas remplir le journal :
                # trace complète les premières fois, puis une ligne de temps en temps
                count = self._event_errors.get((key, kind), 0) + 1
                self._event_errors[(key, kind)] = count
                where = f"on_event de la page {key} ({kind})"
                if count <= EVENT_ERRORS_FULL:
                    self._report(where, exc)
                elif count % 200 == 0:
                    log.error("Erreur dans %s : %d fois (%s : %s)", where, count,
                              type(exc).__name__, exc)

    # ================================================================ pages
    def page(self, key: str) -> Page | None:
        return self.pages.get(key)

    def show_page(self, key: str) -> None:
        """Affiche une page : home, sounds, capture, pads, voice, artillery, settings, help."""
        if self._closing:
            return
        if not self.in_main_thread():
            self.call_soon(self.show_page, key)
            return
        page = self.pages.get(key)
        if page is None:
            log.warning("Page inconnue : %s", key)
            return
        if key == self.current_page:
            return
        old = self.pages.get(self.current_page)
        if old is not None:
            old.visible = False
            try:
                old.on_hide()
            except Exception as exc:  # noqa: BLE001
                self._report(f"on_hide de la page {self.current_page}", exc)
            old.grid_remove()
        self.current_page = key
        self._tick_state.pop(key, None)  # une page mise en pause pour erreurs est réessayée
        page.grid(row=0, column=0, sticky="nsew")
        page.visible = True
        for nav_key, item in self.nav.items():
            item.active = nav_key == key
            item.paint()
        try:
            page.on_show()
        except Exception as exc:  # noqa: BLE001
            self._report(f"on_show de la page {key}", exc)
        for toast in self.toasts.toasts:
            toast.lift()

    # ================================================================ nation, état
    def current_nation(self) -> str:
        """Nation utilisée maintenant : celle du moteur, sinon la dernière sûre, sinon celle
        choisie à la main (« usa » au départ : pour ranger un son, préférer ``known_nation``).

        En mode Auto, tant que rien n'est détecté, ``app.engine.nation`` vaut ``None`` (les sons
        de secours « common » sont joués).
        """
        nation = self.known_nation() or self.cfg.get("manual_nation") or "usa"
        return nation if nation in NATIONS else "usa"

    def known_nation(self) -> str | None:
        """Nation SÛRE : celle du moteur, sinon la dernière confirmée (``last_nation`` : drapeau
        cliqué, F10, ou trouvée par l'API du jeu). None si rien n'est sûr : il faut alors
        demander au joueur, ne jamais deviner « États-Unis »."""
        for nation in (self.engine.nation, self.cfg.get("last_nation")):
            if nation in NATIONS:
                return nation
        return None

    def _confirm_nation(self, nation: Any) -> None:
        """Retient une nation sûre (``last_nation``)."""
        if nation in NATIONS and self.cfg.get("last_nation") != nation:
            self.cfg["last_nation"] = nation
            self.schedule_save()

    def ask_first_run(self) -> None:
        """Premier lancement : « GeForce Now ou jeu sur ce PC ? » (une seule fois, jamais si une
        nation est déjà choisie). Avec GeForce Now, l'appli ne peut pas deviner la nation : sans
        drapeau cliqué, aucun son ne partirait au tir."""
        if self._closing or self.cfg.get("first_run_done"):
            return
        if self.nation_mode() == "manual" or self.known_nation():
            self._first_run_answered()
            return
        answer = self._ask_where_played()
        if self._closing or answer is None:
            # fermée par la croix ou Échap : ce n'est pas une réponse (surtout pas « Sur ce PC »,
            # faux avec GeForce Now) ; la question revient au prochain lancement
            return
        self._first_run_answered()
        if answer:
            self.show_page("home")
            self.toast(GFN_HINT_TEXT, "info", 0)
        else:
            self.toast(PC_HINT_TEXT, "info", 6000)

    def _first_run_answered(self) -> None:
        self.cfg["first_run_done"] = True
        self.schedule_save()

    def _ask_where_played(self) -> bool | None:
        """La question du premier lancement : vrai = GeForce Now, faux = sur ce PC, ``None`` =
        fenêtre fermée sans répondre (croix ou Échap)."""
        dlg = Dialog(self, FIRST_RUN_TITLE)
        ttk.Label(dlg.body, text=fr(FIRST_RUN_TEXT), wraplength=px(420),
                  justify="left").pack(anchor="w")
        ok = dlg.add_button("GeForce Now", lambda: dlg.close(True), style="Accent.TButton")
        pc = dlg.add_button("Sur ce PC", lambda: dlg.close(False))
        dlg.bind("<Return>", lambda _e: dlg.close(True), add="+")
        dlg.ok_button = ok  # type: ignore[attr-defined]
        dlg.cancel_button = pc  # type: ignore[attr-defined]
        return dlg.wait()

    # ================================================================ ancienne version
    def take_old_install(self, folder: Path | str | None = None, *,
                         pick: Callable[[], str] | None = None) -> None:
        """Bouton « Reprendre mes sons de l'ancienne version… » (Réglages, onglet Appli).

        Cherche l'ancienne version (celle déjà notée, sinon Bureau, Téléchargements,
        Documents), sinon fait choisir son dossier (``pick`` : pour les essais). Demande, copie
        les sons en fond (rien n'est effacé là-bas, rien n'est écrasé ici), puis reprend ses
        réglages sans perdre ceux changés ici. Ensuite, il faut fermer et rouvrir l'appli.
        """
        if self._closing:
            return
        if folder is None:
            try:
                _status, found = config_mod.old_install_status(self.base)
                if found is None:
                    found = config_mod.find_old_install(data=self.base, frozen=True, again=True)
            except Exception:  # noqa: BLE001 - recherche impossible : on fait choisir
                log.warning("Recherche de l'ancienne version impossible", exc_info=True)
                found = None
            if found is None:
                if pick is None:
                    from tkinter import filedialog

                    show_message(self, "Ancienne version", TAKE_OLD_PICK_TEXT)

                    def pick() -> str:
                        return filedialog.askdirectory(parent=self, title="Dossier de l'ancienne version",
                                                       mustexist=True) or ""
                chosen = pick()
                if not chosen:
                    return
                found = Path(chosen)
            folder = found
        folder = Path(folder)
        try:
            same = folder.resolve() == Path(self.base).resolve()
        except OSError:
            same = False
        if same:
            show_message(self, "Ancienne version", TAKE_OLD_SAME_TEXT)
            return
        if not (folder / "config.json").is_file():
            show_message(self, "Ancienne version", TAKE_OLD_NOT_THERE_TEXT.format(folder=folder),
                         kind="warn")
            return
        if not confirm(self, "Ancienne version", TAKE_OLD_TEXT.format(folder=folder),
                       ok_text="Oui, reprendre", cancel_text="Annuler"):
            return
        self.save_now()
        base = Path(self.base)

        sounds: list[str] = []  # sons copiés cette fois-ci (à remettre au niveau commun)

        def done(count: int) -> None:
            if self._closing:
                return
            try:
                added = self._merge_old_settings(folder)
            except (OSError, ValueError) as exc:
                failed(exc)
                return
            self._note_old_sounds(sounds)
            config_mod.leave_moved_note(folder, base)
            self.refresh_library()
            self.log(f"Ancienne version reprise : {folder}")
            show_message(self, "Ancienne version", TAKE_OLD_DONE_TEXT.format(count=count + added))

        def failed(exc: BaseException) -> None:
            log.warning("Reprise de l'ancienne version incomplète : %s", exc)
            if self._closing:
                return
            if isinstance(exc, config_mod.PartialCopy):  # quelques sons seulement : les
                try:  # réglages sont quand même repris
                    self._merge_old_settings(folder)
                    self._note_old_sounds(sounds)
                except (OSError, ValueError) as again:
                    log.warning("Réglages de l'ancienne version non repris : %s", again)
            self.cfg["old_install_dir"] = str(folder)
            self.cfg["old_install_done"] = False
            self.cfg["old_install_refused"] = False
            self.schedule_save()
            show_message(self, "Ancienne version",
                         OLD_INSTALL_FAILED_TEXT.format(folder=folder), kind="warn")

        self.run_bg(lambda: config_mod.copy_old_install(folder, base, with_settings=False,
                                                        copied_sounds=sounds),
                    done, failed, busy_text="Reprise de l'ancienne version…")

    def _note_old_sounds(self, sounds: list[str]) -> None:
        """Sons de l'ancienne version copiés par le bouton « Reprendre mes sons… » alors que
        les anciens sons ont déjà été remis au niveau commun : ceux-là seuls seront mesurés au
        prochain lancement (levels.py ; un son remis à 100 % par le joueur n'est pas rebaissé).
        Pas encore fait (``old_levels_done`` faux) : tout sera mesuré de toute façon."""
        from wt_soundboard import levels

        if not sounds or self.cfg.get(levels.FLAG) is not True:
            return
        todo = self.cfg.get(levels.TODO)
        todo = [t for t in todo if isinstance(t, str)] if isinstance(todo, list) else []
        self.cfg[levels.TODO] = sorted(set(todo) | set(sounds))
        self.schedule_save()

    def _merge_old_settings(self, folder: Path) -> int:
        """Réglages de l'ancienne version ``folder`` repris dans ceux de l'appli (fil principal :
        rien ne peut être enregistré entre la lecture et l'écriture). Rend 1 si quelque chose a
        changé, sinon 0."""
        import copy
        import json

        before = config_mod._read_raw(folder / "config.json")  # noqa: SLF001
        if before is None:
            raise ValueError("réglages de l'ancienne version illisibles")
        now = json.loads(json.dumps(self.cfg.data))  # copie simple de ce qui est en mémoire
        merged = config_mod.merge_old_settings(before, now)
        merged.update(old_install_dir=str(folder), old_install_done=True, old_install_refused=False)
        changed = merged != now
        config_mod.write_safely(self.cfg.path,
                                json.dumps(merged, indent=2, ensure_ascii=False).encode("utf-8"))
        self.cfg.data = copy.deepcopy(DEFAULTS)
        self.cfg.load()
        self.sync_vars()
        return 1 if changed else 0

    def offer_old_exe_removal(self, *, remove: Callable[[Path], bool] | None = None,
                              current: Path | None = None) -> None:
        """Un ancien ``WTSoundboard*.exe`` est encore là (à côté de celui-ci, ou dans le dossier de
        l'ancienne version) : relancé par un raccourci, il remettrait les voix supprimées. On
        propose de le mettre à la corbeille ; « Non » : plus demandé pour ce fichier.
        Seulement dans l'exe (``current`` / ``remove`` : pour les essais)."""
        if self._closing or (current is None and not getattr(sys, "frozen", False)):
            return
        if self.grab_current() is not None:  # une autre question est ouverte : après elle
            self.after(OLD_EXE_DELAY_MS, lambda: self.offer_old_exe_removal(remove=remove,
                                                                             current=current))
            return
        current = Path(current or sys.executable)
        kept = {str(p) for p in self.cfg.get("old_exe_kept", []) if isinstance(p, str)}
        # le dossier de l'ancienne version : seulement une fois tout repris (sinon son exe est
        # encore le seul moyen de retrouver ses sons, et la reprise ne serait plus reproposée)
        taken = self.cfg.get("old_install_done") is True
        folders = [current.parent, (self.cfg.get("old_install_dir") or None) if taken else None]
        olds = [p for p in find_old_exes(folders, current) if str(p) not in kept]
        if not olds:
            return
        path = olds[0]
        if not confirm(self, "Ancienne version", OLD_EXE_TEXT.format(path=path),
                       ok_text="Oui, à la corbeille", cancel_text="Non, je la garde"):
            self.cfg["old_exe_kept"] = sorted(kept | {str(path)})
            self.schedule_save()
            return
        if (remove or send_to_recycle_bin)(path):
            self.log(f"Ancienne version mise à la corbeille : {path}")
            self.toast("L'ancienne version est dans la corbeille.", "ok", 6000)
        else:
            self.toast(OLD_EXE_FAILED_TEXT.format(path=path), "warn", 0)

    def nation_mode(self) -> str:
        """"auto" ou "manual"."""
        return "manual" if self.cfg.get("nation_mode") == "manual" else "auto"

    def set_nation(self, key: str) -> None:
        """Choix du joueur : ``"auto"`` ou une nation (clé de ``nations.NATIONS``)."""
        if key == "auto":
            self.cfg["nation_mode"] = "auto"
            self.engine.nation = None
            self.engine.nation_source = ""
        elif key in NATIONS:
            self.cfg["nation_mode"] = "manual"
            self.cfg["manual_nation"] = key
            self._confirm_nation(key)
            self.engine.set_nation(key, "manuel")
        else:
            return
        self.schedule_save()
        self.sync_vars()
        self._recount()
        self._refresh_band(force=True)
        self._emit("nation", (self.engine.nation, "manuel" if key != "auto" else ""))

    def status(self) -> tuple[str, str, str]:
        """État en clair : (genre, texte court, explication). Genre : ok | pause | warn | error."""
        audio = self.engine.audio
        if self.audio_recovering:  # (pendant les essais, le faux micro peut manquer un moment)
            return ("warn", AUTO_RESTART_TITLE, AUTO_RESTART_TEXT)
        if audio.error:
            reason = str(audio.error).strip().rstrip(".").rstrip()
            return ("error", "Le son ne marche pas",
                    f"Problème avec le son : {reason}. Regarde la page Accueil.")
        if getattr(audio, "cable", None) is None:
            return ("error", "Faux micro introuvable",
                    "Le faux micro (VB-Cable) n'est pas installé ou pas trouvé. "
                    "Regarde la page Accueil.")
        if self.audio_problem:
            return ("warn", "Le son s'est arrêté", AUDIO_STOPPED_TEXT)
        problems = self._missing_parts(audio)
        if problems:
            # le titre suit le message : seul le casque manque -> « Casque introuvable »
            monitor_text = _audio_text("MONITOR_MISSING_TEXT")
            voice = any(p != monitor_text for p in problems)
            title = "Ta voix ne passe pas" if voice else "Casque introuvable"
            return ("warn", title, " ".join(problems))
        if getattr(audio, "default_is_cable", False) is True:
            # sortie du son de Windows = le faux micro : le jeu part chez les coéquipiers
            return ("warn", "Ton jeu part dans le micro", _audio_text("DEFAULT_IS_CABLE_TEXT"))
        cable_name = getattr(audio, "cable_name", "")
        if isinstance(cable_name, str) and cable_name.strip() and not _is_fake_mic(cable_name):
            return ("warn", "Le faux micro n'est pas le bon",
                    f"Les sons partent dans « {_whole_name(audio, cable_name)} », qui n'est pas "
                    "un faux micro : "
                    "tes coéquipiers ne les entendent pas. Va dans Réglages, onglet « Audio ».")
        if getattr(audio, "mic", None) is None and self.cfg.get("mic_passthrough", True):
            # aucun micro trouvé (pas seulement « refuse de s'ouvrir ») : même alerte que l'Accueil
            return ("warn", "Ta voix ne passe pas", NO_MIC_TEXT)
        if not self.cfg["enabled"]:
            return ("pause", "En pause", "Les sons automatiques sont arrêtés. Clique sur Reprendre.")
        mode = self.cfg.get("reload_mode", "fire_key")
        fire = bool(normalize_key(str(self.cfg.get("fire_key", "") or "")))
        screen = mode in ("screen", "both") and screen_reload_ready(self.cfg)
        if mode == "screen" and not screen:
            return ("warn", NO_SCREEN_TEMPLATE_TITLE, NO_SCREEN_TEMPLATE_TEXT)
        if not fire and not screen:  # (« Les deux » sans modèle : seul le tir compte)
            return ("warn", "Pas de touche de tir", NO_FIRE_KEY_TEXT)
        if not self._has_sound:
            if self._sound_total == 0:
                if self.syncing:  # les voix toutes prêtes sont en train d'arriver
                    return ("info", SYNCING_TITLE, SYNCING_TEXT)
                return ("warn", "Aucun son pour l'instant",
                        "Ajoute des sons dans la page « Mes sons ».")
            if self.engine.nation is None:  # mode Auto, nation pas encore trouvée
                return ("warn", "Choisis ta nation",
                        "Tes sons sont rangés par nation, et l'appli ne sait pas encore laquelle tu "
                        "joues (avec GeForce Now, elle ne peut pas la deviner). Clique sur ton "
                        "drapeau dans la page Accueil.")
            return ("warn", "Aucun son pour cette nation",
                    f"Rien pour la nation « {nation_label(self.engine.nation)} ». "
                    "Ajoutes-en dans « Mes sons ».")
        if mode == "screen" or not fire:  # (« Les deux » sans touche de tir : l'image seule)
            return ("ok", "Prêt", "Tout est en place : un son partira quand l'image de "
                                  "rechargement apparaîtra à l'écran.")
        return ("ok", "Prêt", "Tout est en place : un son partira quand tu tireras.")

    def _missing_parts(self, audio: Any) -> list[str]:
        """Ce qui manque alors que le faux micro marche : micro ou casque qui ne s'ouvre pas
        (``audio.part_problems``), plus le micro introuvable si le casque manque aussi (sinon
        seul le casque serait dit, pas la voix qui ne passe pas)."""
        problems = getattr(audio, "part_problems", None)
        texts = [str(p) for p in problems] if isinstance(problems, list) else []
        monitor_text = _audio_text("MONITOR_MISSING_TEXT")
        no_mic = getattr(audio, "mic", None) is None and self.cfg.get("mic_passthrough", True)
        if no_mic and texts and all(t == monitor_text for t in texts):
            texts.insert(0, NO_MIC_TEXT)
        return texts

    def _recount(self) -> None:
        """Y a-t-il un son jouable pour la nation en cours ? (lecture de dossier : pas à chaque tour)"""
        self._recount_at = time.monotonic()
        self._counts = {}
        try:
            lib = self.engine.library
            self._has_sound = bool(lib.files(self.engine.nation, "reload"))
            self._sound_total = sum(sum(ev.values()) for ev in self.sound_counts().values())
        except Exception:  # noqa: BLE001
            log.debug("Comptage des sons impossible", exc_info=True)

    def sound_counts(self, enabled_only: bool = False) -> dict[str, dict[str, int]]:
        """``library.counts(...)``, lu au plus une fois par recomptage du socle (toutes les 4 s,
        et après chaque ajout ou suppression) : les pages qui comptent les sons le relisent
        ici au lieu de reparcourir tous les dossiers à chaque fois."""
        key = bool(enabled_only)
        if key not in self._counts:
            lib = self.engine.library
            both = getattr(lib, "counts_both", None)
            if callable(both):  # les deux comptages en UN passage dans les dossiers
                every, ready = both()
                self._counts = {False: every, True: ready}
            else:
                self._counts[key] = lib.counts(enabled_only=key) if key else lib.counts()
        return self._counts[key]

    def _refresh_band(self, force: bool = False) -> None:
        kind, text, _detail = self.status()
        mode = self.nation_mode()
        nation = self.engine.nation
        enabled = bool(self.cfg["enabled"])
        source = getattr(self.engine, "nation_source", "")
        offer_restart = bool(self.audio_problem or self.audio_gave_up)
        state = (kind, text, mode, nation, source, enabled, offer_restart, theme.name)
        if state == self._band_state and not force:
            return
        self._band_state = state
        self._status_dot.set(kind, text, force=force)
        flag_key = nation if nation in NATIONS else "auto"
        self._flag_label.configure(image=flags.flag_image(flag_key, px(39), px(26), self))
        if nation in NATIONS:
            self._nation_label.configure(text=NATIONS[nation])
            if mode != "auto":
                hint = "choisie par toi"
            elif source == getattr(engine_mod, "LAST_TIME", None):
                hint = "reprise de la dernière fois"  # le jeu ne l'a pas encore dite
            else:
                hint = "trouvée toute seule"
            self._nation_hint.configure(text=hint)
        else:
            self._nation_label.configure(text="Nation : auto")
            self._nation_hint.configure(text="pas encore trouvée")
        self._pause_button.configure(text=PAUSE_LABEL if enabled else "▶ Reprendre",
                                     style="Big.TButton" if enabled else "Big.Accent.TButton")
        if offer_restart and not self._restart_button.winfo_manager():
            self._restart_button.pack(side="left", padx=(px(14), 0), after=self._status_dot)
        elif not offer_restart and self._restart_button.winfo_manager():
            self._restart_button.pack_forget()
        self.after_idle(self._fit_band)

    def toggle_pause(self) -> None:
        """Bouton Pause / Reprendre (même effet que le raccourci, sans le petit son)."""
        self.engine.toggle()

    def stop_sounds(self) -> None:
        """Coupe tous les sons en cours (et relâche la touche pour parler)."""
        self.engine.stop_sounds()

    def restart_audio(self) -> None:
        """Relance le son (après un appareil débranché, ou un changement d'appareil).

        Une seule relance à la fois : une demande qui arrive pendant une relance est ignorée
        (deux relances en parallèle laisseraient des flux audio ouverts). ``on_event("audio")``
        est toujours envoyé à la fin, même si la relance a planté.
        """
        if self.audio_restarting:
            return
        self.audio_restarting = True
        self.save_now()

        def done(_result: Any) -> None:
            self.audio_restarting = False
            self.audio_problem = []
            self.audio_recovering = self.audio_gave_up = False  # le joueur a repris la main
            self._drop_audio_toasts()  # « clique sur Relancer » : c'est fait
            self._refresh_band(force=True)
            audio = self.engine.audio
            if audio.error:
                reason = str(audio.error).strip().rstrip(".").rstrip()
                self.toast(f"Le son ne redémarre pas : {reason}.", "error", 6000)
            elif getattr(audio, "cable", None) is None:
                self.toast(CABLE_STILL_MISSING, "warn", 6000)
            elif self._missing_parts(audio):
                # le faux micro repart, mais le micro ou le casque manque encore : le dire
                self.toast("Le son est relancé, mais : " + " ".join(self._missing_parts(audio)),
                           "warn", 8000)
            else:
                self.toast(RESTARTED_TEXT, "ok")
            self._emit("audio", None)

        def failed(exc: BaseException) -> None:
            self.audio_restarting = False
            log.error("Relance du son impossible", exc_info=exc)
            self.toast("Je n'arrive pas à relancer le son. Ferme puis relance l'appli.",
                       "error", 6000)
            self._refresh_band(force=True)
            self._emit("audio", None)

        self.run_bg(self.engine.restart_audio, done, failed, busy_text="Je relance le son…")

    # ================================================================ raccourcis
    def rebind_inputs(self) -> list[str]:
        """Rebranche tous les raccourcis. À appeler après tout changement de touche ou de bouton.

        Les raccourcis que le moteur ne connaît pas (toute clé de ``cfg["hotkeys"]`` hors
        capture / play / toggle / next_nation / save_capture / stop) sont branchés aussi : ils
        arrivent aux pages par ``on_event("hotkey", nom)``. Rend les touches en double.
        """
        if self._rebind_job is not None:
            try:
                self.after_cancel(self._rebind_job)
            except tk.TclError:
                pass
            self._rebind_job = None
        self.engine.bind_inputs(self.inputs)
        hotkeys = self.cfg["hotkeys"] if isinstance(self.cfg["hotkeys"], dict) else {}
        extra: dict[str, Callable[[], None]] = {}
        for name, key in hotkeys.items():
            if name in HOTKEY_NAMES or not isinstance(key, str) or not normalize_key(key):
                continue
            extra.setdefault(normalize_key(key), lambda n=name: self.engine.post("hotkey", n))
        if extra:
            merged = dict(self.engine.pad_actions())
            merged.update(extra)
            self.inputs.set_dynamic(merged)
        return [key for key, _ in self.key_conflicts()]

    def _rebind_later(self) -> None:
        if self._rebind_job is None and not self._closing:
            self._rebind_job = self.after_idle(self.rebind_inputs)

    def _key_table(self) -> dict[str, list[tuple[str, str]]]:
        """touche -> [(qui, libellé)] pour tout ce qui utilise une touche."""
        users: dict[str, list[tuple[str, str]]] = {}

        def note(key: Any, who: str, label: str) -> None:
            if isinstance(key, str) and normalize_key(key):
                users.setdefault(normalize_key(key), []).append((who, label))

        hotkeys = self.cfg["hotkeys"] if isinstance(self.cfg["hotkeys"], dict) else {}
        for name, key in hotkeys.items():
            label = HOTKEY_SHORT.get(name) or self.hotkey_labels.get(name, name)
            note(key, f"hotkey:{name}", f"« {label} »")
        for pad in self.cfg.get("pads", []) or []:
            if isinstance(pad, dict):
                note(pad.get("key"), f"pad:{pad.get('id')}",
                     f"le bouton « {pad.get('label') or 'sans nom'} »")
        note(self.cfg.get("fire_key"), "fire_key", "le tir")
        note(self.cfg.get("ptt_key"), "ptt_key", "ta touche pour parler")
        return users

    def key_users(self, key: str) -> list[tuple[str, str]]:
        """Qui utilise déjà cette touche : ``[(qui, libellé lisible)]``.

        « qui » : ``"hotkey:<nom>"``, ``"pad:<id>"``, ``"fire_key"`` ou ``"ptt_key"``.
        """
        return list(self._key_table().get(normalize_key(key), []))

    def key_conflicts(self) -> list[tuple[str, list[str]]]:
        """Touches utilisées plusieurs fois : ``[(touche, [libellés])]``. Vide = tout va bien."""
        return sorted((key, [label for _, label in who])
                      for key, who in self._key_table().items() if len(who) > 1)

    # ================================================================ boucle
    def _poll(self) -> None:
        self._poll_job = None
        if self._closing:
            return
        hidden = self._window_hidden()
        self._hidden = hidden
        # le prochain tour est prévu AVANT de travailler : si un rappel ouvre une fenêtre
        # bloquante (confirm, éditeur…), la boucle continue de tourner pendant qu'elle est ouverte
        self._poll_job = self.after(POLL_HIDDEN_MS if hidden else POLL_MS, self._poll)
        self._drain_calls()  # (toasts, mini-fenêtre, erreurs du moteur : toujours servis)
        self._drain_engine()
        if hidden:
            # réduite : ni vumètres, ni page, ni comptage des sons (personne ne les voit). Mais
            # l'écoute du clavier et de la souris reste surveillée : c'est en jeu, appli réduite,
            # qu'elle sert
            if time.monotonic() - self._inputs_checked_at > INPUTS_CHECK_EVERY:
                self._check_inputs()
            return
        self._poll_count += 1
        try:
            self._update_meters()
            if self._poll_count % TICK_EVERY == 0:
                self._tick()
        except Exception as exc:  # noqa: BLE001 - 25 tours par seconde : pas 25 traces par seconde
            now = time.monotonic()
            if now - self._loop_reported >= TICK_REPORT_EVERY:
                self._loop_reported = now
                self._report("la boucle de l'interface", exc)

    def _window_hidden(self) -> bool:
        """Fenêtre réduite (ou retirée, pendant la mesure d'artillerie) et aucune boîte ouverte."""
        try:
            return self.state() in ("iconic", "withdrawn") and Dialog.current is None
        except tk.TclError:
            return False

    def _on_map(self, event: Any) -> None:
        """La fenêtre réapparaît : la boucle reprend tout de suite son rythme normal."""
        if event.widget is not self or not self._hidden or self._closing:
            return
        self._hidden = False
        if self._poll_job is not None:
            try:
                self.after_cancel(self._poll_job)
            except tk.TclError:
                pass
        self._poll_count = TICK_EVERY - 1  # le prochain tour fait aussi un tick de la page
        self._poll_job = self.after_idle(self._poll)
        self._refresh_band(force=True)

    def _drain_calls(self) -> None:
        for _ in range(MAX_EVENTS_PER_POLL):
            try:
                fn, args = self._calls.get_nowait()
            except queue.Empty:
                return
            if self._closing:
                return
            try:
                fn(*args)
            except Exception as exc:  # noqa: BLE001
                self._report(f"appel différé {getattr(fn, '__qualname__', fn)}", exc)

    def _drain_engine(self) -> None:
        scores = None
        for _ in range(MAX_EVENTS_PER_POLL):
            try:
                kind, payload = self.engine.events.get_nowait()
            except queue.Empty:
                break
            if kind == "scores":  # arrivent en rafale : seul le dernier compte
                scores = payload
                continue
            try:
                self._on_engine_event(kind, payload)
            except Exception as exc:  # noqa: BLE001
                self._report(f"événement {kind}", exc)
        if scores is not None:
            self._emit("scores", scores)

    def _on_engine_event(self, kind: str, payload: Any) -> None:
        if kind == "log":
            self.log(payload)
            return
        if kind == "played":
            name = payload.get("label") or payload.get("file") or "son"
            if payload.get("event") == "pad":
                self.log(f"♪ Bouton « {name} »")
            else:
                where = ", ".join(p for p in (nation_label(payload.get("nation")),
                                              event_label(payload.get("event")).split(" (")[0],
                                              payload.get("source") or "") if p)
                self.log(f"♪ {name} ({where})")
        elif kind == "nation":
            nation, source = (tuple(payload) + ("", ""))[:2] if isinstance(payload, (tuple, list)) \
                else (payload, "")
            if source in CONFIRMED_SOURCES:
                self._confirm_nation(nation)
            self._recount()
            self._refresh_band()
        elif kind == "config":
            self.schedule_save()
            self.sync_vars()
            self._refresh_band()
        elif kind == "hotkey":
            # « toggle » et « next_nation » : déjà faits par le moteur (raccourci en jeu, F9 /
            # F10). Le bouton Pause et les drapeaux de la fenêtre n'envoient pas cet événement.
            if payload == "stop":
                self.engine.stop_sounds()
            elif payload == "toggle":
                self._feedback("on" if self.cfg["enabled"] else "pause")
            elif payload == "next_nation":
                self._feedback("nation", self.engine.nation)  # la voix de la nation, au casque
        elif kind == "no_sound":
            self._say_no_sound(payload)
        elif kind == "pad_stopped":
            name = (payload or {}).get("label") if isinstance(payload, dict) else ""
            self.log(f"⏹ Bouton « {name or 'sans nom'} » arrêté")
        elif kind == "input_blocked":
            self._say_input_blocked(payload)
        elif kind == "sound_error":
            path, message = payload.get("path"), payload.get("message", "")
            name = getattr(path, "name", str(path))
            self.toast(f"Son illisible, je l'ignore : {name}. {message}".strip(), "warn", 6000)
            self._recount()
        elif kind == "audio_recovery":
            self._on_audio_recovery(payload)
        elif kind == "audio_problem":
            was = bool(self.audio_problem)
            self.audio_problem = list(payload or [])
            self._refresh_band(force=True)
            if self.audio_problem and self.audio_recovering:
                # le moteur relance tout seul : un message court, pas de bouton à cliquer en jeu
                self.toast(AUTO_RESTART_TEXT, "warn", 5000)
            elif self.audio_problem:
                self.toast(AUDIO_STOPPED_TEXT, "warn", 0,
                           action=("Relancer le son", self.restart_audio))
            elif was and not self.audio_restarting and not self.audio_recovering:
                # (relance demandée : done() le dit ; relance automatique : « back » le dit)
                self._drop_audio_toasts()
                self.toast(AUDIO_BACK_TEXT, "ok")
        self._emit(kind, payload)

    def _on_audio_recovery(self, payload: Any) -> None:
        """Relance automatique du son par le moteur : « trying » (juste avant le
        ``audio_problem``), « back » (reparti), « failed » (abandon : il faut cliquer),
        « stopped » (le joueur a relancé lui-même)."""
        info = payload if isinstance(payload, dict) else {}
        state, text = info.get("state"), str(info.get("text") or "").strip()
        if state in ("trying", "back", "failed", "stopped"):
            # « je le relance… » ou « clique sur Relancer » d'avant : ce n'est plus vrai
            self._drop_audio_toasts(keep_trying=state == "trying")
        if state == "trying":
            self.audio_recovering, self.audio_gave_up = True, False
        elif state == "back":
            self.audio_recovering = self.audio_gave_up = False
            self.toast(text or AUDIO_BACK_TEXT, "ok")
        elif state == "failed":
            self.audio_recovering, self.audio_gave_up = False, True
            text = text or AUDIO_STOPPED_TEXT
            self._click_restart_texts.add(text)
            self.toast(text, "warn", 0, action=("Relancer le son", self.restart_audio))
        elif state == "stopped":
            self.audio_recovering = self.audio_gave_up = False
        self._refresh_band(force=True)

    def _drop_audio_toasts(self, keep_trying: bool = False) -> None:
        """Enlève les messages sur le son coupé qui ne sont plus vrais : « je le relance tout
        seul… » (sauf ``keep_trying``) et « clique sur Relancer le son » (ceux-là restent
        affichés jusqu'à ce qu'on les ferme : sans ça, ils resteraient après le retour du son)."""
        texts = set(self._click_restart_texts)
        if not keep_trying:
            texts.add(AUTO_RESTART_TEXT)
        for toast in list(getattr(self.toasts, "toasts", [])):
            if getattr(toast, "text", "") in texts:
                self.toasts.dismiss(toast)

    def _release_leftover_ptt(self) -> None:
        """Touche pour parler restée appuyée par une appli tuée ou plantée pendant un son
        (fichier témoin, voir ``PushToTalk.release_leftover``) : relâchée au démarrage, avant
        tout son. C'est aussi cet appel qui dit à PushToTalk où ranger son fichier témoin."""
        try:
            leftover = getattr(getattr(self.engine, "ptt", None), "release_leftover", None)
            name = leftover(self.base) if callable(leftover) else ""
            if name:
                self.log(PTT_LEFT_DOWN_TEXT.format(key=key_label(str(name))))
        except Exception:  # noqa: BLE001 - jamais bloquant au démarrage
            log.warning("Contrôle de la touche pour parler impossible", exc_info=True)

    def _check_inputs(self) -> None:
        """L'écoute du clavier et de la souris (sans elle, rien ne part au tir) : relancée si
        elle s'est arrêtée toute seule."""
        self._inputs_checked_at = time.monotonic()
        revive = getattr(self.inputs, "revive", None)  # (ne fait rien si elle tourne)
        if not self.inputs_active or not callable(revive):
            return
        try:
            if revive():  # relancée (5 fois au plus par lancement, voir InputManager.revive)
                self.rebind_inputs()
                self.log(LISTEN_AGAIN_TEXT)
        except Exception:  # noqa: BLE001
            log.exception("Relance de l'écoute du clavier et de la souris")

    def _say_input_blocked(self, payload: Any) -> None:
        """Le jeu (ou un autre programme) est lancé en administrateur : l'écoute n'entend plus
        rien (événement ``input_blocked`` de inputs.py). Un message qui reste, avec un lien vers
        la bonne réponse de l'Aide ; un petit son au casque si c'est le jeu."""
        info = payload if isinstance(payload, dict) else {}
        exe = str(info.get("exe") or "").strip()
        sure, game = bool(info.get("sure")), bool(info.get("game"))
        help_link = ("Aide", self.show_admin_help)
        if sure and exe and not game:  # un installateur, un outil… : peut-être pas le jeu
            self.toast(ADMIN_OTHER_TEXT.format(exe=exe), "warn", 8000, action=help_link)
            return
        text = ADMIN_GAME_TEXT.format(exe=exe) if sure and exe else ADMIN_MAYBE_TEXT
        self.toast(text, "warn", 0, action=help_link)
        self._feedback("nothing")

    def show_admin_help(self) -> None:
        """L'Aide, ouverte sur « Ça ne marche pas ? » (la réponse sur le jeu en administrateur)."""
        self.show_page("help")
        page = self.pages.get("help")
        show = getattr(page, "show_section", None)
        if callable(show):
            self.after_idle(lambda: show("problems"))

    def _block_menu_keys(self) -> None:
        """F10 ou Alt seule : Windows met la fenêtre en « mode menu » (Tk lui renvoie ces touches
        pour les barres de menus) et toute l'appli se fige jusqu'à Échap. L'appli n'a pas de
        menus : ces touches ne vont plus à Windows. Alt+F4 et Alt+Espace marchent toujours
        (autre liaison de Tk, « Alt-KeyPress »)."""
        for sequence in MENU_KEYS:
            self.bind_class("all", sequence, lambda _event: "break")

    def _say_no_sound(self, payload: Any) -> None:
        """Un tir sans aucun son à jouer (événement ``no_sound`` du moteur) : dit une fois par
        lancement et par nation, avec un petit son dans le casque (le joueur est en jeu)."""
        info = payload if isinstance(payload, dict) else {}
        if info.get("event", "reload") != "reload":  # (« canon prêt » : le tir l'a déjà dit)
            return
        nation = info.get("nation") if info.get("nation") in NATIONS else None
        if nation in self._no_sound_said:
            return
        self._no_sound_said.add(nation)
        if nation is None:
            self.toast(NO_NATION_SHOT_TEXT, "warn", 0,
                       action=("Choisir", lambda: self.show_page("home")))
        else:
            self.toast(NO_SOUND_SHOT_TEXT.format(nation=nation_label(nation)), "warn", 0,
                       action=("Mes sons", lambda: self.show_page("sounds")))
        self._feedback("nothing")

    def _feedback(self, what: str, nation: str | None = None) -> None:
        """Petit son de confirmation dans le casque SEULEMENT (jamais dans le micro), pour ce que
        le joueur fait en jeu sans voir la fenêtre : F9 (« on » / « pause »), F10 (« nation » :
        une voix de la nation, sinon un bip), F6 (« keep » / « keep_fail »), tir sans son ou
        bouton sans son (« nothing »). Rien si l'option
        « hotkey_beeps » est coupée, ou si la fenêtre est devant (il voit déjà le changement)."""
        if not self.cfg.get("hotkey_beeps", True) or self._closing:
            return
        try:
            if self.focus_displayof() is not None:
                return
        except (tk.TclError, KeyError):
            pass
        path = None
        if what == "nation" and nation in NATIONS:
            try:
                files = self.engine.library.files(nation, "reload")
                path = files[0] if files else None
            except Exception:  # noqa: BLE001 - pas de voix : un bip suffit
                path = None
        audio = self.engine.audio

        def play() -> float:
            if path is not None:
                return float(audio.preview(path) or 0.0)
            x, sr = feedback_tone(what)
            return float(audio.preview(x, sr) or 0.0)

        self.run_bg(play, lambda _d: None, lambda exc: log.debug("Petit son raté : %s", exc))

    def _update_meters(self) -> None:
        try:
            levels = self.engine.audio.levels()
        except Exception:  # noqa: BLE001 - moteur audio en cours de redémarrage
            levels = {}
        if not isinstance(levels, dict):
            levels = {}
        for key, meter in self._meters.items():
            meter.set(levels.get(key, 0.0))

    def _tick(self) -> None:
        if time.monotonic() - self._recount_at > 4.0:  # sons ajoutés à la main dans le dossier
            self._recount()
        if time.monotonic() - self._inputs_checked_at > INPUTS_CHECK_EVERY:
            self._check_inputs()
        self._refresh_band()
        key = self.current_page
        page = self.pages.get(key)
        if page is None:
            return
        state = self._tick_state.setdefault(key, [0, 0.0, -TICK_REPORT_EVERY])
        now = time.monotonic()
        if now < state[1]:
            return  # page en pause après des erreurs : on réessaie bientôt
        try:
            page.on_tick()
        except Exception as exc:  # noqa: BLE001
            # une panne passagère (son en cours de redémarrage…) ne doit pas figer la page pour
            # toujours : après 3 erreurs de suite, une pause, puis on réessaie
            state[0] += 1
            if now - state[2] >= TICK_REPORT_EVERY:
                state[2] = now
                self._report(f"on_tick de la page {key}", exc)
            if state[0] >= 3:
                state[0], state[1] = 0, now + TICK_PAUSE
        else:
            state[0] = 0

    # ================================================================ fenêtres et bibliothèque
    def open_editor(self, x: Any, sr: int, *, name: str = "", nation: str | None = None,
                    event: str = "reload", source_path: Path | None = None,
                    on_saved: Callable[[Path], None] | None = None) -> Any:
        """Ouvre l'éditeur de son sur le tableau ``x`` (fréquence ``sr``).

        ``nation`` : clé de nation, "common" ou "pads" (défaut : la nation sûre,
        ``known_nation`` ; None si aucune : l'éditeur la fait choisir).
        ``source_path`` : fichier d'origine si on modifie un son existant.
        ``on_saved(chemin)`` : appelé après l'enregistrement.
        """
        try:
            import wt_soundboard.ui.dialogs.editor as editor
        except ModuleNotFoundError as exc:
            # dans le .exe, tout le paquet « dialogs » manque tant qu'aucune fenêtre n'existe
            if exc.name not in ("wt_soundboard.ui.dialogs", "wt_soundboard.ui.dialogs.editor"):
                raise
            self.toast("L'éditeur de son arrive bientôt.", "info")
            return None
        # nation sûre seulement : sinon l'éditeur la fait choisir (jamais « usa » deviné)
        return editor.open_editor(self, x, sr, name=name, nation=nation or self.known_nation(),
                                  event=event, source_path=source_path, on_saved=on_saved)

    def open_recorder(self, nation: str | None = None, event: str = "reload",
                      on_saved: Callable[[Path], None] | None = None) -> Any:
        """Ouvre la fenêtre « Enregistrer ma voix »."""
        try:
            import wt_soundboard.ui.dialogs.record as record
        except ModuleNotFoundError as exc:
            if exc.name not in ("wt_soundboard.ui.dialogs", "wt_soundboard.ui.dialogs.record"):
                raise
            self.toast("L'enregistrement de ta voix arrive bientôt.", "info")
            return None
        return record.open_recorder(self, nation=nation or self.known_nation(), event=event,
                                    on_saved=on_saved)

    def refresh_library(self) -> None:
        """À appeler après un ajout / une suppression de son : recompte et prévient les pages
        (``on_event("library", None)``). Peut être appelé de n'importe quel fil."""
        if self._closing:
            return
        if not self.in_main_thread():
            self.call_soon(self.refresh_library)
            return
        self._recount()
        self._refresh_band()
        self._emit("library", None)

    def sync_sounds(self, quiet: bool = False,
                    on_done: Callable[[dict | None], None] | None = None) -> None:
        """Récupère les sons du dépôt GitHub réglé (``github_repo``), en arrière-plan.

        ``on_done(résumé ou None si échec)``. Les pages reçoivent ``on_event("sync", {...})``
        avec ``state`` = "start" | "done" | "error".
        """
        from wt_soundboard import sync

        repo = str(self.cfg.get("github_repo", "")).strip()
        if not repo:
            if not quiet:
                self.toast("Aucune adresse GitHub n'est indiquée dans Réglages.", "info")
            return
        if self.syncing:
            return
        self.syncing = True
        token = self.set_busy("Je regarde les sons sur GitHub…")
        self._emit("sync", {"state": "start"})
        dest, branch = self.cfg.sounds_path, self.cfg.get("github_branch", "")
        last = [0.0]

        def progress(message: str) -> None:
            now = time.monotonic()
            if now - last[0] > 0.2:
                last[0] = now
                self.call_soon(self.update_busy, token, message)

        def finish(stats: dict | None, error: BaseException | None) -> None:
            self.syncing = False
            self.clear_busy(token)
            if error is not None:
                log.info("Synchro GitHub impossible : %s", error)  # détail technique : fichier journal
                reason = github_error_text(error, repo)
                generic = reason.startswith("Impossible de joindre GitHub")
                self.log(SYNC_FAILED_TEXT if generic else reason + SOUNDS_KEPT)
                if not quiet:
                    self.toast(reason + SOUNDS_KEPT, "warn", 6000)
                self._emit("sync", {"state": "error", "error": str(error)})
            else:
                assert stats is not None
                self.engine.library.clear_cache()
                self.refresh_library()
                changed = stats.get("downloaded", 0) or stats.get("removed", 0)
                new = int(stats.get("downloaded", 0) or 0)
                news = ("aucune nouvelle voix" if new == 0 else
                        "1 nouvelle voix" if new == 1 else f"{new} nouvelles voix")
                # (les mots de la page « Mes sons » ; « total » compterait aussi les voix que
                # tu as supprimées : pas dit)
                text = f"Voix toutes prêtes à jour : {news}."
                if changed:
                    self.log(text)
                if not quiet:
                    self.toast(text, "ok")
                put_back = int(stats.get("put_back", 0) or 0)
                if put_back:  # (le texte d'attente peut avoir sauté : dit au journal)
                    self.log(PUT_BACK_ONE if put_back == 1 else
                             PUT_BACK_MANY.format(count=put_back))
                trashed = int(stats.get("trashed", 0) or 0)
                if trashed:  # un son du joueur a été mis de côté : il faut le lui dire, toujours
                    moved = ("GitHub a remplacé ou retiré un son que tu avais fait ou modifié : ta "
                             "version est dans la corbeille de « Mes sons », tu peux la récupérer."
                             if trashed == 1 else
                             f"GitHub a remplacé ou retiré {trashed} sons que tu avais faits ou "
                             "modifiés : tes versions sont dans la corbeille de « Mes sons », tu "
                             "peux les récupérer.")
                    self.log(moved)
                    self.toast(moved, "warn", 0)
                failed = int(stats.get("failed", 0) or 0)
                if failed:
                    missed = ("1 son de GitHub n'a pas pu être téléchargé : je réessaierai la "
                              "prochaine fois." if failed == 1 else
                              f"{failed} sons de GitHub n'ont pas pu être téléchargés : je "
                              "réessaierai la prochaine fois.")
                    self.log(missed)
                    if not quiet:
                        self.toast(missed, "warn", 6000)
                self._emit("sync", {"state": "done", **stats})
            if on_done:
                on_done(stats)

        extra: dict[str, Any] = {}
        try:  # la bibliothèque de l'appli : les réglages d'un son mis à la corbeille le suivent
            import inspect

            if "library" in inspect.signature(sync.sync_sounds).parameters:
                extra["library"] = self.engine.library
        except (TypeError, ValueError):
            pass
        self.run_bg(lambda: sync.sync_sounds(repo, dest, branch, progress=progress, **extra),
                    lambda stats: finish(stats, None), lambda exc: finish(None, exc))

    # ================================================================ mise à jour
    def version_text(self) -> str:
        build = updater.current_build()
        sha = str(build.get("sha", "dev"))
        return f"Version {__version__}" + ("" if sha == "dev" else f" · {sha[:7]}")

    def check_updates(self, manual: bool = True) -> None:
        """Cherche une nouvelle version en arrière-plan. ``manual`` : dire aussi « rien de neuf ».

        Toujours dans le projet officiel (``updater.check()`` ne prend plus d'adresse)."""

        def done(info: Any) -> None:
            self.update_info = info
            available = bool(info is not None and info.available)
            if available:
                if not self._update_button.winfo_manager():
                    self._update_button.pack(anchor="w", pady=(0, px(6)),
                                             before=self._version_label)
                self.toast("Une nouvelle version de l'appli est disponible.", "info", 8000,
                           action=("Voir", self.start_update))
            else:
                if self._update_button.winfo_manager():
                    self._update_button.pack_forget()
                if manual:
                    if info is None:
                        self.toast(update_error_text(), "warn")
                    else:
                        self.toast("Tu as déjà la dernière version.", "ok")
            self._emit("update", info)

        self.run_bg(updater.check, done, lambda _exc: done(None),
                    busy_text="Je cherche une nouvelle version…" if manual else None)

    def start_update(self) -> None:
        """Propose la nouvelle version, puis la télécharge à côté de l'appli (sans la remplacer)."""
        info = self.update_info
        if info is None or not info.available or self._updating:
            return
        when = f" du {info.date}" if info.date else ""
        # les notes de la publication restent dans le fichier journal : écrites pour GitHub,
        # elles contrediraient la question posée ici (« télécharge l'exe et lance-le »)
        notes = " ".join((info.notes or "").split())
        if notes:
            log.info("Notes de la nouvelle version%s : %s", when, notes[:500])
        message = (f"Une nouvelle version{when} est disponible.\n\n"
                   "Je la télécharge à côté de l'appli ? Tu peux continuer à jouer pendant ce temps.")
        if not confirm(self, "Mise à jour", message, ok_text="Télécharger", cancel_text="Plus tard"):
            return
        self._updating = True
        token = self.set_busy("Téléchargement de la nouvelle version…")
        program_dir = exe_dir()  # le nouvel exe arrive à côté de l'ancien (pas dans les données)
        last = [0.0]

        def progress(done_bytes: int, total: int) -> None:
            now = time.monotonic()
            if now - last[0] > 0.3:
                last[0] = now
                self.call_soon(self.update_busy, token,
                               "Téléchargement : " + updater.progress_text(done_bytes, total))

        def work() -> Path | None:
            fresh = updater.check()  # la version a pu changer depuis la dernière vérification
            current = fresh if fresh is not None else info
            if not current.available:
                return None
            dest = updater.new_exe_path(program_dir)
            if _already_downloaded(dest, current.size, current.sha256):
                return dest  # déjà là et vérifié : pas besoin de tout retélécharger
            return updater.download(current.url, dest, progress=progress,
                                    expected_size=current.size, expected_sha256=current.sha256)

        def finish() -> None:
            self._updating = False
            self.clear_busy(token)

        def done(path: Path | None) -> None:
            finish()
            if path is None:
                self.toast("Tu as déjà la dernière version.", "ok")
                self._update_button.pack_forget()
                return
            self.log(f"Nouvelle version téléchargée : {path.name}")
            # l'exe sait se remplacer tout seul : un petit script attend que l'appli soit
            # fermée, met la nouvelle à la place de l'ancienne et la relance
            if updater.can_swap() and confirm(self, "Mise à jour", updater.SWAP_QUESTION,
                                              ok_text="Redémarrer", cancel_text="Plus tard"):
                try:
                    updater.start_swap(path)
                except updater.UpdateError as exc:  # rien n'a changé : on dit quoi faire
                    self.log(f"Mise à jour : {exc}")
                    show_message(self, "Mise à jour", str(exc), kind="warn")
                    return
                except Exception:  # noqa: BLE001 - imprévu : l'ancien exe reste, on dit quoi faire
                    log.warning("Remplacement de l'exe impossible", exc_info=True)
                    show_message(self, "Mise à jour", updater.install_hint(path), kind="ok")
                    return
                self.log("Je me ferme pour lancer la nouvelle version.")
                self.close()  # tout de suite : le script attend la fin de l'appli (30 s au plus)
                return
            show_message(self, "Mise à jour", updater.install_hint(path), kind="ok")

        def failed(exc: BaseException) -> None:
            finish()
            self.log(f"Mise à jour : {self.error_text(exc)}")
            show_message(self, "Mise à jour", self.error_text(exc), kind="error")

        self.run_bg(work, done, failed)

    # ================================================================ divers
    def copy_log(self) -> None:
        """Copie le journal de l'appli dans le presse-papiers."""
        text = logsetup.tail()
        if not text:  # fichier journal illisible : le journal d'activité, masqué lui aussi
            text = "\n".join(f"[{stamp}] {line}" for stamp, line in self.activity)
            mask = getattr(logsetup, "_mask_home", None)
            if callable(mask):
                try:
                    text = mask(text)
                except Exception:  # noqa: BLE001
                    log.debug("Masquage du journal impossible", exc_info=True)
        crash = logsetup.crash_tail(self.base)
        if crash:  # un plantage « dur » d'une fois précédente (fichier à part)
            text = f"{text}\n\n--- Dernier plantage ---\n{crash}"
        problem = logsetup.problem()
        try:
            self.clipboard_clear()
            self.clipboard_append(text)
        except tk.TclError:
            self.toast("Impossible de copier le journal.", "error")
            return
        self.toast("Journal copié. Colle-le dans un message (Ctrl + V)."
                   + (f" {problem}" if problem else ""), "ok")

    def open_folder(self, path: Path | str) -> None:
        """Ouvre un dossier dans l'explorateur de fichiers."""
        path = str(path)
        try:
            if sys.platform.startswith("win"):
                os.startfile(path)  # type: ignore[attr-defined]  # noqa: S606
            elif sys.platform == "darwin":
                subprocess.Popen(["open", path])  # noqa: S603, S607
            else:
                subprocess.Popen(["xdg-open", path])  # noqa: S603, S607
        except OSError as exc:
            log.warning("Ouverture du dossier impossible : %s", exc)
            self.toast(f"Impossible d'ouvrir le dossier : {path}", "error", 6000)

    def set_theme(self, name: str) -> None:
        """Passe au thème "dark" ou "light", tout de suite, et le retient."""
        name = "light" if name == "light" else "dark"
        if name == theme.name and self.cfg.get("theme") == name:
            return  # déjà en place (rappel venu d'une variable liée, par exemple)
        self.cfg["theme"] = name
        self.schedule_save()
        theme.apply(self, name, self._ui_scale)
        self.sidebar.configure(background=theme.colors["sidebar"])
        for child in self.sidebar.winfo_children():
            if isinstance(child, _NavItem):
                child.paint()
            elif isinstance(child, tk.Frame):
                child.configure(background=theme.colors["sidebar"])
        self.sync_vars()
        self._refresh_band(force=True)
        self.event_generate("<<ThemeChanged>>")
        theme_window(self)
        self._emit("config", "theme")

    # ================================================================ fermeture
    def ask_close(self) -> None:
        """La croix de la fenêtre. Si le faux micro est ouvert, fermer coupe ta voix et les sons
        chez tes coéquipiers : on propose de réduire la fenêtre à la place."""
        if self._closing:
            return
        if getattr(self.engine.audio, "cable", None) is None:
            self.close()  # rien ne passe par l'appli : on ferme sans question
            return
        try:  # fermée depuis la barre des tâches alors qu'elle est réduite : sans ça, la
            # question resterait invisible (mesuré sous Windows) et rien ne se passerait
            if self.state() == "iconic":
                self.deiconify()
                self.lift()
        except tk.TclError:
            pass
        dlg = Dialog(self, CLOSE_TITLE)
        ttk.Label(dlg.body, text=CLOSE_TEXT, wraplength=px(420), justify="left").pack(anchor="w")
        dlg.add_button("Réduire", lambda: dlg.close("reduce"), style="Accent.TButton")
        dlg.add_button("Quitter quand même", lambda: dlg.close("quit"))
        dlg.bind("<Return>", lambda _e: dlg.close("reduce"), add="+")
        dlg.ok_button = dlg.buttons.winfo_children()[0]  # type: ignore[attr-defined]
        choice = dlg.wait()
        if self._closing:
            return
        if choice == "quit":
            self.close()
        elif choice == "reduce":
            try:
                self.iconify()
            except tk.TclError:
                pass

    def _session_ending(self) -> None:
        """Arrêt du PC ou fin de session : tout ce qui attend d'être enregistré l'est tout de
        suite. L'appli ne se ferme pas (Windows peut encore annuler l'arrêt)."""
        if self._closing:
            return
        self.save_now()
        page = self.pages.get("sounds") if hasattr(self, "pages") else None
        save_volumes = getattr(page, "save_volumes", None)
        if callable(save_volumes):
            try:
                save_volumes()
            except Exception:  # noqa: BLE001
                log.exception("Volumes non enregistrés à l'arrêt du PC")
        log.info("Windows s'arrête ou ferme la session : réglages enregistrés")
        for handler in logging.getLogger().handlers + logging.getLogger("wt_soundboard").handlers:
            try:
                handler.flush()
            except Exception:  # noqa: BLE001
                pass

    def close(self) -> None:
        """Ferme proprement : pages prévenues, config sauvée, fils arrêtés."""
        if self._closing:
            return
        # la fenêtre disparaît tout de suite : l'attente des fils de travail (3 s au plus si le
        # réseau traîne) se fait sans rien à l'écran
        try:
            self._busy_bar.stop()
            self.withdraw()
            self.update_idletasks()
        except (tk.TclError, AttributeError):
            pass
        current = self.pages.get(self.current_page) if hasattr(self, "pages") else None
        if current is not None:
            try:
                current.on_hide()
            except Exception:  # noqa: BLE001
                log.exception("on_hide à la fermeture")
        for key, page in list(getattr(self, "pages", {}).items()):
            try:
                page.on_close()
            except Exception:  # noqa: BLE001
                log.exception("on_close de la page %s", key)
        self._closing = True
        for job in (self._poll_job, self._save_job, self._rebind_job):
            if job is not None:
                try:
                    self.after_cancel(job)
                except tk.TclError:
                    pass
        self._poll_job = self._save_job = self._rebind_job = None
        try:
            self.cfg.save()
        except (OSError, TypeError, ValueError) as exc:
            log.warning("Sauvegarde des réglages impossible à la fermeture : %s", exc)
        for name, stop in (("raccourcis", self.inputs.stop),
                           ("capture", getattr(self.capture, "stop", None)),
                           ("moteur", self.engine.stop)):
            if stop is None:
                continue
            try:
                stop()
            except Exception:  # noqa: BLE001
                log.exception("Arrêt impossible : %s", name)
        deadline = time.monotonic() + CLOSE_WAIT
        for thread in list(self._bg_threads):
            thread.join(timeout=max(0.0, deadline - time.monotonic()))
        # un son lancé juste avant la fermeture (bouton, « essayer ») a pu appuyer la touche pour
        # parler APRÈS l'arrêt du moteur : relâchée pour de bon, plus rien ne peut l'appuyer
        ptt = getattr(self.engine, "ptt", None)
        final = getattr(ptt, "shutdown", None) or getattr(ptt, "release", None)
        if callable(final):
            try:
                final()
            except Exception:  # noqa: BLE001
                log.exception("Relâchement de la touche pour parler à la fermeture")
        self._closed = True
        try:  # plus aucune minuterie en attente : rien ne doit sonner sur une fenêtre détruite
            jobs = self.tk.splitlist(self.tk.call("after", "info"))
        except tk.TclError:
            jobs = ()
        for job in jobs:  # (les commandes Python qu'elles appelaient sont effacées plus bas)
            try:
                self.tk.call("after", "cancel", job)
            except tk.TclError:
                pass
        self._remove_variable_traces()
        # les objets Tk déjà lâchés (images, variables…) sont rendus maintenant, pendant que la
        # fenêtre existe encore : rendus plus tard par le ramasse-miettes, sur une fenêtre détruite,
        # ils ont fait planter Tk (essais : plusieurs centaines d'ouvertures dans un même programme)
        gc.collect()
        try:
            self.destroy()
        except tk.TclError:
            pass
        self._release_tcl_commands()
        gc.collect()

    def _remove_variable_traces(self) -> None:
        """Retire les traces de toutes les variables Tk de cette appli (celles du socle et des pages).

        Une trace retient sa fonction Python, donc la page, donc toute l'appli. ``trace_remove``
        efface aussi la commande proprement (sinon la variable essaie de l'effacer plus tard).
        """
        tcl = getattr(self.tk, "_real", self.tk)
        for obj in gc.get_objects():
            if not isinstance(obj, tk.Variable):
                continue
            if getattr(getattr(obj, "_tk", None), "_real", getattr(obj, "_tk", None)) is not tcl:
                continue
            try:
                for mode, name in obj.trace_info():
                    obj.trace_remove(mode, name)
            except (tk.TclError, ValueError, TypeError, AttributeError):
                pass

    def _release_tcl_commands(self) -> None:
        """Efface les commandes Python encore connues de Tcl (traces, rappels…), fenêtre détruite.

        Sinon elles retiennent l'appli et tout son interpréteur Tcl en mémoire (plusieurs Mo
        chaque fois : sensible dans les essais, qui ouvrent des centaines d'appli).
        """
        try:
            names = self.tk.splitlist(self.tk.call("info", "commands"))
        except tk.TclError:
            return
        for name in names:  # (tkinter les nomme « <nombre><nom de la fonction> »)
            if str(name)[:1].isdigit():
                try:
                    self.tk.deletecommand(str(name))
                except tk.TclError:
                    pass

    @property
    def closing(self) -> bool:
        """Vrai dès que l'appli se ferme (lisible depuis n'importe quel fil)."""
        return self._closing

    def live_threads(self) -> list[str]:
        """Fils de l'appli encore vivants (doit être vide après ``close()``)."""
        names = [t.name for t in self._bg_threads if t.is_alive()]
        names += [t.name for t in threading.enumerate()
                  if t.name in ("wt-engine", "wt-api", "wt-raccourcis", "wt-relance-son")
                  and t.is_alive()]
        return names


# ================================================================ avant d'ouvrir la fenêtre
# l'exe tourne dans le dossier temporaire (double-clic DANS le zip) : les sons et réglages sont à
# l'abri dans le profil, mais une mise à jour téléchargée à côté de l'exe y serait effacée
ZIP_TEXT = ("L'appli tourne depuis un dossier temporaire (dans un fichier zip ?). Tes sons sont à "
            "l'abri, mais pose WTSoundboard.exe sur ton Bureau et lance-le de là : sinon les mises "
            "à jour seront perdues.")
ALREADY_OPEN_TEXT = "L'appli est déjà ouverte. Regarde dans la barre des tâches, en bas de l'écran."
# le nouvel exe d'une mise à jour, lancé pendant que l'ancien tourne encore
OLD_STILL_OPEN_TEXT = ("L'ancienne version de l'appli est encore ouverte. Ferme-la d'abord (croix "
                       "en haut à droite, puis « Quitter »), puis relance celle-ci.")
# dossier des données dans le programme (ancienne installation, ou depuis le code source)
READ_ONLY_TEXT = ("Je ne peux rien enregistrer dans le dossier de l'appli ({folder}). Déplace "
                  "WTSoundboard.exe sur ton Bureau ou dans Documents, "
                  "puis relance-le.")
# dossier des données dans le profil de Windows : déplacer l'exe n'y changerait rien
READ_ONLY_PROFILE_TEXT = ("Windows m'empêche d'écrire dans {folder}. Redémarre le PC, puis relance "
                          "l'appli. Si ça continue : Aide, « Copier le journal ».")
OLD_INSTALL_TEXT = ("J'ai trouvé tes sons et tes réglages de l'ancienne version, ici :\n{folder}\n\n"
                    "Je les reprends ? Je les copie : rien n'est effacé là-bas.")
OLD_INSTALL_FAILED_TEXT = ("Je n'ai pas pu tout reprendre. Tes sons sont toujours dans {folder}.\n\n"
                           "Je réessaierai au prochain lancement.")
# la reprise avait raté (disque plein…) : on la repropose au lancement suivant
OLD_INSTALL_RETRY_TEXT = ("La dernière fois, je n'ai pas pu reprendre tous tes sons et tes réglages "
                          "de l'ancienne version, ici :\n{folder}\n\nJe réessaie ? Je les copie : "
                          "rien n'est effacé là-bas, et ce que tu as changé depuis est gardé.")
# bouton « Reprendre mes sons de l'ancienne version… » des Réglages
TAKE_OLD_TEXT = ("Je reprends les sons et les réglages de l'ancienne version, ici :\n{folder}\n\n"
                 "Je les copie : rien n'est effacé là-bas, et ce que tu as changé ici est gardé.")
TAKE_OLD_PICK_TEXT = ("Je ne trouve pas l'ancienne version toute seule. Choisis son dossier : "
                      "celui où il y a WTSoundboard.exe et le dossier « sounds ».")
TAKE_OLD_NOT_THERE_TEXT = ("Je ne trouve pas de réglages dans ce dossier ({folder}). Choisis le "
                           "dossier où il y a WTSoundboard.exe et le dossier « sounds ».")
TAKE_OLD_SAME_TEXT = "Ce dossier est déjà celui de l'appli : il n'y a rien à reprendre."
TAKE_OLD_DONE_TEXT = ("C'est fait : {count} fichier(s) repris. Ferme l'appli et rouvre-la pour "
                      "tout retrouver.")
# un ancien WTSoundboard*.exe est encore là (raccourci, épingle de la barre des tâches…)
OLD_EXE_TEXT = ("J'ai trouvé une ancienne version de l'appli :\n{path}\n\nSi tu la relances, elle "
                "remet les voix que tu as supprimées, et elle ne voit pas tes nouveaux réglages. "
                "Je la mets à la corbeille ?\n\nEnsuite, épingle cette version-ci dans ta barre "
                "des tâches : clic droit sur son icône, puis « Épingler à la barre des tâches ».")
OLD_EXE_FAILED_TEXT = ("Je n'ai pas pu la mettre à la corbeille. Tu peux la supprimer toi-même : "
                       "{path}")
SAVE_FAILED_TEXT = ("Impossible d'enregistrer tes réglages. Vérifie que le dossier de l'appli "
                    "n'est pas protégé.")
SETTINGS_READ_ONLY_TEXT = ("Ton fichier de réglages est en lecture seule : je ne peux pas "
                           "enregistrer tes changements. Clic droit sur {file}, « Propriétés », "
                           "puis décoche « Lecture seule ».")
OLD_EXE_DELAY_MS = 4000  # la question sur l'ancien exe vient après celle du premier lancement
TLS_WAIT_S = 3.0  # attente au plus de la connexion sécurisée avant d'ouvrir le son
_ERROR_ACCESS_DENIED = 5  # Windows : le verrou existe, mais il appartient à un autre compte
_ERROR_ALREADY_EXISTS = 183  # Windows : le mutex nommé existe déjà
LOCK_NAME = "Local\\WTSoundboard"  # « une seule appli » pour l'exe, quel que soit son dossier
LOCK_WAIT = 8.0  # secondes laissées à une appli qui se ferme pour rendre le verrou
LOCK_RETRY = 0.25


def launched_from_temp(base: Path, *, frozen: bool | None = None, windows: bool | None = None,
                       temp: str | None = None) -> bool:
    """Vrai si l'exe tourne dans le dossier temporaire de Windows (double-clic DANS le zip).

    ``base`` : le dossier du PROGRAMME (``exe_dir()``) ; les données, elles, sont dans le profil.
    Seulement pour l'exe compilé (``sys.frozen``) sous Windows : depuis le code source, rien
    n'est vérifié.
    """
    import tempfile

    if not (getattr(sys, "frozen", False) if frozen is None else frozen):
        return False
    if not (sys.platform.startswith("win") if windows is None else windows):
        return False
    try:
        here = [part.lower() for part in Path(base).resolve().parts]
        tmp = [part.lower() for part in Path(temp or tempfile.gettempdir()).resolve().parts]
    except (OSError, RuntimeError, ValueError):
        return False
    return bool(tmp) and here[:len(tmp)] == tmp


def folder_lock_name(folder: Path) -> str:
    """Nom du verrou d'un dossier (celui des versions 2.0.0 et 2.0.1, et des essais)."""
    import hashlib

    key = os.path.normcase(str(Path(folder).resolve())).lower()
    return "Local\\WTSoundboard-" + hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]


def single_instance(base: Path, *, kernel32: Any = None,
                    last_error: Callable[[], int] | None = None, per_folder: bool = True,
                    others: tuple[Path, ...] = ()) -> tuple[bool, Any]:
    """Une seule appli à la fois (Windows : mutex nommé).

    Rend ``(True, poignées)`` (à garder jusqu'à la fin ; None si rien n'a pu être vérifié) ou
    ``(False, None)`` si une appli tourne déjà.

    - ``per_folder=True`` (essais, auto-test, ``WT_SOUNDBOARD_DIR``) : verrou nommé d'après le
      dossier des données ; une appli ouverte sur un autre dossier ne gêne pas.
    - ``per_folder=False`` (l'appli du joueur) : verrou au nom fixe, quel que soit le dossier
      (nouvel exe posé ailleurs, lancé « en administrateur »…), PLUS celui du dossier, pris aussi
      pour que les anciennes versions (2.0.0, 2.0.1) voient celle-ci et inversement. ``others`` :
      dossiers d'anciennes installations : leur verrou est pris aussi (une ancienne version
      ouverte dessus est vue, et l'ancien exe lancé ensuite voit celle-ci).

    Un verrou qui existe mais appartient à un autre compte de la même session (accès refusé)
    compte comme « déjà ouverte ».
    """
    if kernel32 is None:
        if not sys.platform.startswith("win"):
            return True, None
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
            kernel32.CreateMutexW.restype = ctypes.c_void_p
            kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            last_error = ctypes.get_last_error  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 - impossible de vérifier : on démarre quand même
            return True, None

    def error() -> int:
        try:
            return int(last_error()) if last_error is not None else 0
        except Exception:  # noqa: BLE001
            return 0

    def close(handles: list) -> None:
        for handle in handles:
            try:
                kernel32.CloseHandle(handle)
            except Exception:  # noqa: BLE001
                pass

    held: list = []
    try:
        names = [folder_lock_name(base)] if per_folder else [LOCK_NAME, folder_lock_name(base)]
        for name in names:
            handle = kernel32.CreateMutexW(None, False, name)
            if not handle:
                if error() == _ERROR_ACCESS_DENIED:  # pris par un autre compte
                    close(held)
                    return False, None
                continue  # rien pu vérifier pour ce nom
            held.append(handle)
            if error() == _ERROR_ALREADY_EXISTS:
                close(held)
                return False, None
        if not per_folder:
            for folder in others:
                name = folder_lock_name(folder)
                if name in names:
                    continue
                # pris (pas seulement regardé) : l'ancien exe, lancé après, verra celle-ci
                handle = kernel32.CreateMutexW(None, False, name)
                if not handle:
                    if error() == _ERROR_ACCESS_DENIED:
                        close(held)
                        return False, None
                    continue
                held.append(handle)
                if error() == _ERROR_ALREADY_EXISTS:  # une ancienne version tourne sur ce dossier
                    close(held)
                    return False, None
        return True, (held or None)
    except Exception:  # noqa: BLE001
        log.debug("Vérification « une seule appli » impossible", exc_info=True)
        close(held)
        return True, None


def release_instance(handles: Any, *, kernel32: Any = None) -> None:
    """Rend le verrou « une seule appli » pris par ``single_instance`` (poignées de mutex).
    Sans effet sur ``None``. Ne lève jamais d'erreur."""
    if not handles:
        return
    try:
        if kernel32 is None:
            if not sys.platform.startswith("win"):
                return
            import ctypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        for handle in list(handles):
            kernel32.CloseHandle(handle)
    except Exception:  # noqa: BLE001 - Windows les rend de toute façon à la sortie
        log.debug("Verrou « une seule appli » non rendu", exc_info=True)


def show_existing_window(*, user32: Any = None) -> bool | None:
    """Windows : remet devant la fenêtre de l'appli déjà ouverte (réduite : restaurée).

    Vrai si elle est passée au premier plan ; faux si elle est là mais que Windows refuse (elle
    clignote alors dans la barre des tâches) ; None si elle n'est pas trouvée (appli en train de
    se fermer : sa fenêtre est déjà cachée), ou si rien n'a pu être regardé.
    """
    if user32 is None and not sys.platform.startswith("win"):
        return None
    try:
        import ctypes
        from ctypes import wintypes

        if user32 is None:
            user32 = ctypes.WinDLL("user32", use_last_error=True)  # type: ignore[attr-defined]
            for fn in ("IsWindowVisible", "IsIconic", "SetForegroundWindow"):
                getattr(user32, fn).argtypes = [wintypes.HWND]
            user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
            user32.FlashWindow.argtypes = [wintypes.HWND, wintypes.BOOL]
            user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
            # InternalGetWindowText ne demande rien à la fenêtre : une appli occupée ne bloque pas
            user32.InternalGetWindowText.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
            user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND,
                                                        ctypes.POINTER(wintypes.DWORD)]
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        found: list = []
        mine = os.getpid()

        def visit(hwnd: Any, _param: Any) -> bool:
            name = ctypes.create_unicode_buffer(64)
            user32.GetClassNameW(hwnd, name, 64)
            if name.value != "TkTopLevel" or not user32.IsWindowVisible(hwnd):
                return True
            title = ctypes.create_unicode_buffer(128)
            user32.InternalGetWindowText(hwnd, title, 128)
            pid = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if title.value == APP_NAME and pid.value != mine:
                found.append(hwnd)
            return True

        user32.EnumWindows(callback_type(visit), 0)
        if not found:
            return None
        hwnd = found[0]
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        if user32.SetForegroundWindow(hwnd):
            return True
        user32.FlashWindow(hwnd, True)
        return False
    except Exception:  # noqa: BLE001 - pas grave : le message « déjà ouverte » suit
        log.debug("Fenêtre déjà ouverte non ramenée", exc_info=True)
        return None


def is_new_download(executable: str | None = None, *, frozen: bool | None = None) -> bool:
    """Le programme lancé est-il le nouvel exe d'une mise à jour (« WTSoundboard-nouveau.exe ») ?"""
    if not (getattr(sys, "frozen", False) if frozen is None else frozen):
        return False
    return "nouveau" in Path(executable or sys.executable).stem.lower()


def folder_problem(base: Path, *, program: Path | None = None) -> str:
    """Phrase à montrer si rien ne peut être écrit dans le dossier des données (sinon vide).

    Le conseil dépend du dossier : à côté du programme (ancienne installation), déplacer l'exe
    aide ; dans le profil de Windows (``%LOCALAPPDATA%``), ça ne changerait rien.
    """
    import uuid

    probe = Path(base) / f".wt_essai_{uuid.uuid4().hex[:8]}.tmp"
    try:
        Path(base).mkdir(parents=True, exist_ok=True)
        probe.write_bytes(b"ok")
        probe.unlink()
        return ""
    except OSError as exc:
        log.warning("Dossier de l'appli protégé en écriture (%s) : %s", base, exc)
        try:
            probe.unlink(missing_ok=True)
        except OSError:
            pass
        try:
            beside = Path(base).resolve() == Path(program or exe_dir()).resolve()
        except (OSError, RuntimeError, ValueError):
            beside = True
        return (READ_ONLY_TEXT if beside else READ_ONLY_PROFILE_TEXT).format(folder=base)


def close_splash() -> None:
    """Retire l'image « Démarrage en cours… » de l'exe (sans effet hors de l'exe)."""
    if not getattr(sys, "frozen", False):
        return
    try:
        import pyi_splash  # type: ignore[import-not-found]  # fourni par PyInstaller --splash

        pyi_splash.close()
    except Exception:  # noqa: BLE001 - exe compilé sans image de démarrage, ou déjà retirée
        pass


def set_window_icon(root: tk.Misc) -> None:
    """L'icône de l'appli sur la fenêtre et dans la barre des tâches (pas la plume de Tk).

    Dans l'exe : l'icône rangée dans l'exe lui-même (option --icon de PyInstaller) ; toutes les
    fenêtres et boîtes de dialogue en héritent. Depuis le code source : ``assets/icon.ico`` s'il
    existe. Rien de grave si ça rate (vieille version de l'exe sans icône…).
    """
    if not sys.platform.startswith("win"):
        return
    if getattr(sys, "frozen", False):
        icon = Path(sys.executable)
    else:
        icon = Path(__file__).resolve().parent.parent.parent / "assets" / "icon.ico"
        if not icon.is_file():
            return
    try:
        root.iconbitmap(default=str(icon))
    except tk.TclError:
        log.debug("Icône non posée", exc_info=True)


def _set_app_id() -> None:
    """Depuis le code source : un bouton à elle dans la barre des tâches (pas rangée avec Python).

    Pas dans l'exe : un raccourci épinglé par le joueur ferait sinon un second bouton.
    """
    if not sys.platform.startswith("win") or getattr(sys, "frozen", False):
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("WTSoundboard.Appli")
    except Exception:  # noqa: BLE001
        log.debug("Identifiant de l'appli non posé", exc_info=True)


def _tell_before_start(text: str, kind: str = "info") -> None:
    """Petit message Windows avant la création de la fenêtre (rien ne s'affiche si pas d'écran)."""
    close_splash()  # elle reste au-dessus de tout : le message serait caché dessous
    try:
        from tkinter import messagebox

        root = tk.Tk()
        root.withdraw()
        set_window_icon(root)
        try:
            (messagebox.showwarning if kind == "warn" else messagebox.showinfo)(
                APP_NAME, text, parent=root)
        finally:
            root.destroy()
    except Exception:  # noqa: BLE001 - pas d'écran du tout
        log.warning("Message non affiché : %s", text)


def _ask_before_start(text: str) -> bool:
    """Question Oui / Non avant la création de la fenêtre (faux si pas d'écran)."""
    close_splash()
    try:
        from tkinter import messagebox

        root = tk.Tk()
        root.withdraw()
        set_window_icon(root)
        try:
            return bool(messagebox.askyesno(APP_NAME, text, parent=root))
        finally:
            root.destroy()
    except Exception:  # noqa: BLE001 - pas d'écran du tout
        log.warning("Question non posée : %s", text)
        return False


def _offer_old_install(old: Path, base: Path, again: bool = False) -> str:
    """Ancienne installation trouvée (premier lancement de cette version, ou reprise ratée la
    fois d'avant : ``again``) : propose de la reprendre. Rend « done » (copiée), « refused »
    (le joueur a dit « Non ») ou « retry » (la copie a raté : reproposée la prochaine fois)."""
    from wt_soundboard import config as config_mod

    log.info("Ancienne installation trouvée : %s%s", old, " (nouvel essai)" if again else "")
    text = OLD_INSTALL_RETRY_TEXT if again else OLD_INSTALL_TEXT
    if not _ask_before_start(text.format(folder=old)):
        log.info("Ancienne installation : le joueur ne la reprend pas")
        return "refused"
    try:
        copied = config_mod.copy_old_install(old, base)
        log.info("Ancienne installation reprise : %d fichiers copiés", copied)
    except (OSError, ValueError) as exc:
        log.warning("Reprise de l'ancienne installation incomplète : %s", exc)
        _tell_before_start(OLD_INSTALL_FAILED_TEXT.format(folder=old), "warn")
        return "retry"
    config_mod.leave_moved_note(old, base)
    return "done"


def find_old_exes(folders: Iterable[Path | str | None], current: Path | str) -> list[Path]:
    """Anciens ``WTSoundboard*.exe`` dans ``folders`` : plus anciens que ``current`` (l'exe qui
    tourne), sans lui-même ni la copie que garde la mise à jour le temps du relais."""
    current = Path(current)
    try:
        mine = current.stat().st_mtime
    except OSError:
        return []
    found: list[Path] = []
    for folder in folders:
        if not folder:
            continue
        try:
            items = sorted(Path(folder).glob("*.exe"))
        except OSError:
            continue
        for item in items:
            name = item.name.casefold()
            try:
                if (not name.startswith("wtsoundboard") or name.startswith("wtsoundboard-ancien")
                        or not item.is_file() or item.samefile(current)
                        or item.stat().st_mtime >= mine or item in found):
                    continue
            except OSError:
                continue
            found.append(item)
    return found


def send_to_recycle_bin(path: Path) -> bool:
    """Met ``path`` à la corbeille de Windows (récupérable). Faux si ça rate ou hors Windows."""
    if not sys.platform.startswith("win"):
        return False
    try:
        import ctypes
        from ctypes import wintypes

        class SHFILEOPSTRUCTW(ctypes.Structure):  # noqa: D106, N801
            _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT),
                        ("pFrom", wintypes.LPCWSTR), ("pTo", wintypes.LPCWSTR),
                        ("fFlags", ctypes.c_ushort), ("fAnyOperationsAborted", wintypes.BOOL),
                        ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]

        fo_delete, allow_undo, no_confirm, silent, no_error_ui = 3, 0x40, 0x10, 0x4, 0x400
        op = SHFILEOPSTRUCTW(None, fo_delete, str(Path(path).resolve()) + "\0", None,
                             allow_undo | no_confirm | silent | no_error_ui, False, None, None)
        result = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
        return result == 0 and not op.fAnyOperationsAborted and not Path(path).exists()
    except Exception:  # noqa: BLE001
        log.warning("Corbeille de Windows inutilisable", exc_info=True)
        return False


def after_update(argv: list[str] | tuple[str, ...]) -> bool:
    """Lancée par le script de mise à jour (``updater.AFTER_UPDATE_ARG``) ?"""
    return str(getattr(updater, "AFTER_UPDATE_ARG", "--apres-mise-a-jour")) in list(argv)


def _wait_for_lock(base: Path, per_folder: bool, others: tuple[Path, ...]) -> tuple[bool, Any]:
    """L'appli déjà ouverte se ferme peut-être (fenêtre déjà cachée) : on attend son verrou."""
    end = time.monotonic() + LOCK_WAIT
    while time.monotonic() < end:
        time.sleep(LOCK_RETRY)
        alone, instance = single_instance(base, per_folder=per_folder, others=others)
        if alone:
            return alone, instance
    return False, None


def main() -> None:
    """Point d'entrée de l'appli (``python run.py`` ou le .exe).

    Variables d'environnement pour les essais : ``WT_SOUNDBOARD_DIR`` (dossier de l'appli à la
    place de celui du programme), ``WT_SOUNDBOARD_OFFLINE=1`` (aucun accès à Internet au démarrage).
    """
    from wt_soundboard import config as config_mod

    # l'exe tient son dossier dans %TEMP% dès le début, même s'il s'arrête sur un message (« déjà
    # ouverte »…) : une autre copie qui fait le ménage n'y touche pas (tempclean.py)
    tempclean.protect()
    # avant tout message : sinon Windows agrandit les boîtes en flou à 125 / 150 %
    theme.enable_dpi_awareness()
    _set_app_id()
    env_dir = os.environ.get("WT_SOUNDBOARD_DIR", "").strip()
    base = Path(env_dir) if env_dir else config_mod.app_dir()
    notes: list[str] = []
    if not env_dir and launched_from_temp(exe_dir()):
        notes.append(ZIP_TEXT)  # les données sont à l'abri : on démarre, en le disant
    logsetup.setup(base)
    per_folder = bool(env_dir)
    others: tuple[Path, ...] = ()
    fresh = not env_dir and not (base / "config.json").exists()
    old = None
    again = False  # reprise ratée la dernière fois : reproposée
    status = ""
    if fresh:
        try:
            old = config_mod.find_old_install(data=base)
        except Exception:  # noqa: BLE001 - recherche impossible : on démarre comme une appli neuve
            log.warning("Recherche de l'ancienne installation impossible", exc_info=True)
        others = (old,) if old is not None else ()
    elif not env_dir:  # ancienne installation trouvée un jour : son exe ne doit pas s'ouvrir aussi
        kept = config_mod.remembered_old_install(base)
        others = (kept,) if kept is not None else ()
        try:
            status, folder = config_mod.old_install_status(base)
        except Exception:  # noqa: BLE001
            log.warning("État de la reprise de l'ancienne installation illisible", exc_info=True)
            status, folder = "", None
        if status == "retry" and folder is not None:
            old, again = folder, True
    alone, instance = single_instance(base, per_folder=per_folder, others=others)
    if not alone and after_update(sys.argv[1:]):
        # relancée par le script de mise à jour : l'ancienne version finit de se fermer (sa
        # fenêtre peut encore être là) : on attend qu'elle rende son verrou
        log.info("Après une mise à jour : j'attends que l'ancienne version soit fermée")
        alone, instance = _wait_for_lock(base, per_folder, others)
    if not alone:
        newer = is_new_download()
        shown = show_existing_window()
        if shown and not newer:
            log.info("Deuxième lancement : la fenêtre déjà ouverte est remise devant")
            logsetup.shutdown()
            raise SystemExit(0)
        if shown is None:  # pas de fenêtre visible : l'autre appli se ferme peut-être
            alone, instance = _wait_for_lock(base, per_folder, others)
        if not alone:
            log.info("Deuxième lancement : refusé")
            _tell_before_start(OLD_STILL_OPEN_TEXT if newer else ALREADY_OPEN_TEXT)
            logsetup.shutdown()
            raise SystemExit(0)
    taken = ""
    if old is not None:
        taken = _offer_old_install(old, base, again)
        config_mod.note_old_install(base, old, taken)  # noté tout de suite, même si l'appli plante
    logsetup.enable_crash_log(base)
    # restes d'anciens lancements de l'exe coupé net dans %TEMP% : effacés en fond, plus tard
    tempclean.start_in_background()
    try:
        app = App(base if env_dir else None,
                  network=os.environ.get("WT_SOUNDBOARD_OFFLINE", "") != "1", notes=notes)
    except Exception:
        log.exception("L'appli n'a pas pu démarrer")
        close_splash()
        try:
            from tkinter import messagebox

            messagebox.showerror(APP_NAME, "L'appli n'a pas pu démarrer.\n\nLe détail est dans le "
                                           f"fichier {Path(base) / logsetup.LOG_NAME}.")
        except Exception:  # noqa: BLE001 - pas d'écran du tout
            pass
        logsetup.disable_crash_log()
        logsetup.shutdown()
        release_instance(instance)
        raise SystemExit(1) from None
    if old is not None:  # (reprise ou pas) : retenue, pour tenir aussi son verrou les fois suivantes
        app.cfg["old_install_dir"] = str(old)
        app.cfg["old_install_done"] = taken == "done"
        app.cfg["old_install_refused"] = taken == "refused"
        app.schedule_save()
    elif status == "done" and not app.cfg.get("old_install_done"):
        app.cfg["old_install_done"] = True  # reprise faite par la 2.1.0 : notée pour de bon
        app.schedule_save()
    if not env_dir:  # (les essais et l'auto-test donnent leur dossier : pas de question)
        app.after(700, app.ask_first_run)
        app.after(OLD_EXE_DELAY_MS, app.offer_old_exe_removal)
    try:
        app.mainloop()
    finally:
        if not app._closed:  # noqa: SLF001 - fenêtre détruite sans passer par close()
            try:
                app.close()
            except Exception:  # noqa: BLE001
                log.exception("Fermeture")
        logsetup.disable_crash_log()
        logsetup.shutdown()
        # le verrou est rendu tout de suite : une nouvelle version relancée par la mise à jour
        # (ou l'appli rouverte aussitôt) n'attend pas la toute fin du programme
        release_instance(instance)


if __name__ == "__main__":
    main()
