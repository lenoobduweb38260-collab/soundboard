"""Fenêtre « Éditeur de son » : rogner, régler le volume, ajouter un effet, ranger.

Le socle l'ouvre par ``app.open_editor(x, sr, …)``, qui appelle ``open_editor`` d'ici.

Ce que la fenêtre enregistre, dans l'ordre : la partie gardée (entre les deux poignées), un
petit fondu aux deux bouts, l'effet choisi, la mise au bon niveau, puis le volume.
« Écouter » fait entendre exactement ce qui sera enregistré, dans le casque seulement.

Niveau : le même pour tout ce que l'éditeur enregistre, et le même que les voix livrées, le pack
de bruitages et les mises en scène (``fx.TARGET_LUFS``, -18 LUFS, crête -1,5 dB). Quand les effets
sont disponibles : ``fx.normalize``. Sinon (scipy absent) : ``clips.even_level``, réglée pour
donner à peu près la même force sans scipy.
"""

from __future__ import annotations

import logging
import math
import os
import random
import threading
import time
import tkinter as tk
import weakref
from dataclasses import dataclass, replace
from pathlib import Path
from tkinter import ttk
from typing import Any, Callable

import numpy as np

from wt_soundboard import clips, fx
from wt_soundboard import library as library_mod
from wt_soundboard.library import LibraryError
from wt_soundboard.nations import COMMON, EVENTS, NATIONS, PADS, folder_label
from wt_soundboard.ui import flags, theme, widgets
from wt_soundboard.ui.theme import px
from wt_soundboard.ui.widgets import Dialog

log = logging.getLogger(__name__)

TARGET_LUFS = fx.TARGET_LUFS  # le « bon niveau » : celui des voix livrées, du pack et des scènes
CEILING_DB = -1.5  # crête maximum après mise au bon niveau
VOLUME_MAX = 1.5  # au-delà, le son partait 6 dB plus fort que tous les autres, crêtes salies
LOUD_FROM = 1.0  # au-dessus (105 % et plus), on prévient
SCREEN_MARGIN = 90  # barre de titre de la fenêtre + barre des tâches de Windows
WAVE_MIN_HEIGHT = 48
WAVE_MIN_WIDTH = 360  # largeur minimum de la forme d'onde sur un écran étroit
SLOW_SECONDS = 20.0  # au-delà, même sans effet, le calcul se voit : indicateur d'attente
SCENE_VERSIONS = 6  # les graines 0 à 5 donnent les 6 versions de chaque mise en scène
LONG_OPEN_KEEP = 30.0  # son plus long que la limite : on ouvre avec les 30 premières secondes
MUTE_PEAK = 1e-4  # crête en dessous (-80 dB) : le son est muet (un chuchotement passe largement)
NO_EFFECT = ""
PAD_USE = "pad"  # choix « Un bouton (page Boutons) » de la zone Ranger
PAD_LABEL = "Un bouton (page Boutons)"

NO_EFFECT_LABEL = "Aucun effet"
NO_EFFECT_DESC = "Le son reste comme il est."
FX_MISSING = ("⚠ Les effets ne marchent pas sur ce PC : il manque un morceau de l'appli. "
              "Tout le reste marche.")
HINT = ("Tire les deux poignées pour couper le début et la fin. "
        "Quand tu écoutes, toi seul entends le son.")
EMPTY_SOUND = "Ce son est vide : il n'y a rien à modifier."
NATION_MISSING = "Choisis la nation de ce son (liste « Nation ») : il sera joué quand tu la joues."
BACK_TO_EDITOR = "Revenir à l'éditeur"
NOT_SAVED = ("Ce son n'est pas encore dans tes sons. Pour le garder, appuie sur "
             f"« {BACK_TO_EDITOR} » puis sur « Enregistrer ».")
LOUD = "Plus fort que tes autres sons : tes coéquipiers risquent de te couper."
MUTED = "Ton son est muet : monte le volume ou garde une autre partie."
OTHER_VERSION = "Autre version"
LISTEN_PLAIN = "🎧 Écouter sans l'effet"
# le bouton qui fait entendre l'effet est en haut : on le dit quand un effet est choisi
EFFECT_CHOSEN = ("Appuie sur « ▶ Écouter » pour entendre ton son avec cet effet : "
                 "c'est ce qui sera enregistré.")
PREPARING = "Je prépare le son… Ça peut prendre quelques secondes."
MAX_MINUTES = int(library_mod.MAX_SECONDS // 60)


def duration_text(seconds: float, up: bool = False) -> str:
    """« 12,5 s », « 5 min », « 10 min 30 s » : une durée lisible. ``up`` : arrondi à la seconde
    du dessus (une durée qui dépasse 5 min ne s'écrit jamais « 5 min »)."""
    if seconds < 60:
        return widgets.seconds(seconds)
    total = math.ceil(seconds - 1e-6) if up else int(round(seconds))
    minutes, rest = divmod(total, 60)
    return f"{minutes} min {rest} s" if rest else f"{minutes} min"


def too_long_text(seconds: float) -> str:
    """La partie gardée dépasse la limite d'un son : quoi faire."""
    return (f"Tu gardes {duration_text(seconds, up=True)} : {MAX_MINUTES} minutes au plus. "
            "Tire les poignées pour en garder moins.")


def long_open_text(seconds: float) -> str:
    return (f"Ton son dure {duration_text(seconds, up=True)} : je garde les {int(LONG_OPEN_KEEP)} premières "
            f"secondes. Tire les poignées pour choisir le bon morceau ({MAX_MINUTES} minutes au plus).")


# ---------------------------------------------------------------- calcul (aucun tkinter ici)
@dataclass(frozen=True)
class Settings:
    """Tout ce qui décide du son final. Sert aussi de clé pour ne pas recalculer."""

    start: float  # secondes
    end: float
    effect: str = NO_EFFECT  # "" | "style:<clé>" | "scene:<clé>"
    amount: float = 0.5  # force de l'effet, 0..1
    level: bool = True  # mettre au bon niveau
    volume: float = 1.0  # 0..VOLUME_MAX
    use_fx: bool = True  # les effets (scipy) sont disponibles
    seed: int = 0  # version d'une mise en scène (0 à 5), tirée au hasard quand on la choisit

    def effect_key(self) -> tuple[float, float, str, float, int]:
        """Ce dont dépend l'étape « effet » (la plus longue à calculer)."""
        scene = self.effect.startswith("scene:")
        return (self.start, self.end, self.effect, self.amount if self.effect else 0.0,
                self.seed if scene else 0)

    def level_key(self) -> "Settings":
        """Ce dont dépend le son mis au bon niveau (tout sauf le volume)."""
        key = self.effect_key()
        return replace(self, volume=1.0, amount=key[3], seed=key[4])


def effect_choices() -> list[tuple[str, str, str]]:
    """(clé, libellé, phrase d'explication) : aucun effet, styles de voix, mises en scène."""
    out = [(NO_EFFECT, NO_EFFECT_LABEL, NO_EFFECT_DESC)]
    out += [(f"style:{key}", f"Voix : {info['label']}", info["desc"])
            for key, info in fx.VOICE_STYLES.items()]
    out += [(f"scene:{key}", f"Scène : {info['label']}", info["desc"])
            for key, info in fx.SCENES.items()]
    return out


def apply_effect(x: np.ndarray, sr: int, s: Settings) -> tuple[np.ndarray, int]:
    """Partie gardée + petits fondus + effet. Lève ClipError / FxError (messages affichables)."""
    part = clips.crop(x, sr, s.start, s.end)
    if len(part) == 0:
        raise clips.ClipError("Il ne reste rien entre les deux poignées. Écarte-les un peu.")
    part = clips.fade(part, sr)
    kind, _, key = s.effect.partition(":")
    if kind == "style":
        return fx.apply_voice_style(part, sr, key, amount=s.amount)
    if kind == "scene":
        return fx.apply_scene(part, sr, key, seed=s.seed, intensity=s.amount)
    return part, sr


def level(y: np.ndarray, sr: int, s: Settings) -> tuple[np.ndarray, int]:
    """Bon niveau (une seule règle, voir en haut du fichier), sans le volume."""
    y = np.asarray(y, dtype=np.float32)
    if s.level:
        done = False
        if s.use_fx:
            try:
                y, sr, done = fx.normalize(y, sr, TARGET_LUFS, CEILING_DB), fx.SR, True
            except fx.FxError as exc:  # effets tombés en panne en route : règle de secours
                log.warning("Mise au bon niveau par les effets impossible : %s", exc)
        if not done:
            y = clips.even_level(y, peak_db=CEILING_DB)
    return np.ascontiguousarray(y, dtype=np.float32), int(sr)


def apply_volume(y: np.ndarray, sr: int, s: Settings) -> tuple[np.ndarray, int]:
    """Le volume, sans jamais écrêter (le son mis au niveau n'est pas modifié)."""
    y = np.asarray(y, dtype=np.float32)
    if abs(s.volume - 1.0) > 1e-3:
        y = (y * np.float32(max(0.0, s.volume))).astype(np.float32)
    if len(y) and float(np.max(np.abs(y))) > 1.0:
        y = library_mod.soft_limit(y, knee=0.9)  # volume poussé : crêtes arrondies, jamais coupées net
    return np.ascontiguousarray(y, dtype=np.float32), int(sr)


def finish(y: np.ndarray, sr: int, s: Settings) -> tuple[np.ndarray, int]:
    """Bon niveau puis volume, sans jamais écrêter."""
    y, sr = level(y, sr, s)
    return apply_volume(y, sr, s)


def render(x: np.ndarray, sr: int, s: Settings) -> tuple[np.ndarray, int]:
    """Le son final, tel qu'il sera écouté et enregistré."""
    y, rate = apply_effect(x, sr, s)
    return finish(y, rate, s)


def check_audible(y: np.ndarray) -> None:
    """ClipError si le son final est muet (volume à 0, partie gardée toute silencieuse)."""
    if len(y) == 0 or float(np.max(np.abs(y))) < MUTE_PEAK:
        raise clips.ClipError(MUTED)


@dataclass
class _Job:
    """Un travail de fond : calculer le son, puis l'écouter ou l'enregistrer."""

    ident: int
    action: str  # "play" | "save"
    settings: Settings
    cancel: threading.Event
    mode: str = ""  # pour "save" : "new" | "replace" | "both"
    plain: bool = False  # pour "play" : le son d'origine (rogné, volume), sans l'effet
    # pour "play" : les réglages ont changé pendant le calcul, on relance l'écoute avec les
    # nouveaux (lu et écrit dans le fil principal seulement)
    restart: bool = False


@dataclass
class Stored:
    """Ce que ``write_sound`` a fait sur le disque."""

    path: Path  # le son enregistré
    notes: list[str]  # phrases à ajouter au message de fin
    retarget: bool = False  # les boutons qui jouaient l'ancien son doivent jouer le nouveau


@dataclass
class _Done:
    job: _Job
    y: np.ndarray
    sr: int
    effect: tuple[tuple[float, float, str, float, int], np.ndarray, int] | None
    levelled: tuple[Settings, np.ndarray, int] | None = None  # le son mis au niveau, sans le volume
    played: float = 0.0  # durée de l'écoute lancée (0 : rien ne joue)
    muted: bool = False  # le son final est muet : ni écouté ni enregistré
    started: float = 0.0  # heure (monotonic) du début de l'écoute
    play_error: str = ""
    stored: Stored | None = None  # pour "save" : le son est écrit


def _same_file(a: Path, b: Path) -> bool:
    """Même fichier sur le disque (sans tenir compte des majuscules sous Windows)."""
    try:
        if os.path.samefile(a, b):
            return True
    except OSError:
        pass
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def write_sound(lib: Any, y: np.ndarray, sr: int, nation: str, event: str, name: str,
                mode: str = "new", old: Path | None = None) -> Stored:
    """Écrit le son dans la bibliothèque, jamais par-dessus un autre. Aucun tkinter ici.

    ``mode`` "replace" : l'ancien son ``old`` part ensuite à la corbeille (un son GitHub aussi :
    il ne revient pas) et le nouveau reprend son nom s'il est libre. Lève LibraryError si le
    nouveau son ne peut pas être écrit ; dans ce cas rien n'a bougé.
    """
    new = lib.add_array(y, sr, nation, event, name)  # d'abord le nouveau : rien n'est perdu
    stored = Stored(new, [])
    if mode != "replace" or old is None:
        return stored
    if _same_file(old, new) or not old.is_file():
        # l'ancien a disparu pendant que l'éditeur était ouvert (effacé, ou retiré par la
        # synchro) : surtout ne pas envoyer à la corbeille le son qu'on vient d'écrire
        stored.notes.append("L'ancien son n'était déjà plus là.")
        stored.retarget = not _same_file(old, new)
        return stored
    # le remplaçant garde les réglages de l'ancien (son volume dans « Mes sons », sa case) :
    # lus AVANT la corbeille, qui les emporte avec l'ancien son
    volume, enabled = _old_settings(lib, old)
    try:
        gone = lib.remove(old)
    except LibraryError as exc:
        stored.notes.append(f"L'ancien son est resté à sa place : {exc}")
        return stored
    stored.retarget = True
    if _same_file(Path(gone), old):  # (bibliothèque qui n'a fait que le décocher)
        stored.notes.append("L'ancien son est décoché.")
        _keep_settings(lib, stored, volume, enabled)
        return stored
    stored.notes.append("L'ancien son est dans la corbeille.")
    wanted = library_mod.safe_stem(library_mod.strip_audio_ext(name))
    if new.stem.lower() != wanted.lower():
        try:  # l'ancien est parti : le nouveau reprend le nom demandé s'il est libre
            stored.path = lib.rename(new, name)
        except LibraryError:
            pass  # nom toujours pris (un autre son) : le nouveau garde son nom en « _2 »
    _keep_settings(lib, stored, volume, enabled)
    return stored


def _old_settings(lib: Any, old: Path) -> tuple[float, bool]:
    """(volume, coché) du son remplacé ; (1.0, True) si la bibliothèque ne sait pas."""
    try:
        volume = float(lib.volume_of(old))
        enabled = bool(lib.is_enabled(old))
    except Exception:  # noqa: BLE001 - au pire, le nouveau son part avec les réglages de base
        log.debug("Réglages de l'ancien son illisibles", exc_info=True)
        return 1.0, True
    return (volume if volume == volume else 1.0), enabled


def _keep_settings(lib: Any, stored: Stored, volume: float, enabled: bool) -> None:
    """Remet sur le nouveau son le volume et la case de l'ancien, et le dit."""
    try:
        if abs(volume - 1.0) > 1e-6:
            lib.set_volume(stored.path, volume)
        if not enabled:
            lib.set_enabled(stored.path, False)
    except (LibraryError, OSError, ValueError, TypeError):
        log.warning("Réglages de l'ancien son non repris", exc_info=True)
        stored.notes.append("Son volume et sa case n'ont pas pu être repris : regarde dans « Mes sons ».")
        return
    if not enabled:
        stored.notes.append("Le nouveau reste décoché, comme l'ancien.")
    if abs(volume - 1.0) > 1e-6:
        stored.notes.append(f"Il garde le volume de l'ancien ({int(round(volume * 100))} %).")


def _known_nation(app: Any) -> str:
    """La nation SÛRE de l'appli (choisie ou vue dans le jeu), sinon "" : à choisir.
    (``app.known_nation`` ; ``current_nation`` rend « usa » quand rien n'est sûr.)"""
    try:
        known = getattr(app, "known_nation", None)
        nation = known() if callable(known) else app.current_nation()
    except Exception:  # noqa: BLE001 - au pire, le joueur choisit lui-même
        log.debug("Nation en cours inconnue", exc_info=True)
        return ""
    return nation if nation in NATIONS or nation == COMMON else ""


def _stop_preview(audio: Any) -> None:
    try:
        audio.stop_preview()
    except Exception:  # noqa: BLE001 - couper le son ne doit jamais faire planter
        log.exception("Arrêt de l'écoute impossible")


def ask_replace(parent: tk.Misc, name: str) -> str | None:
    """« Remplacer ce son » ou « Garder les deux » ? Rend "replace", "both" ou None (annulé)."""
    dlg = Dialog(parent, "Tu modifies un son qui existe déjà")
    ttk.Label(dlg.body, wraplength=px(440), justify="left", text=widgets.fr(
        f"Que faire de l'ancien son « {name} » ?")).pack(anchor="w")
    ttk.Label(dlg.body, wraplength=px(440), justify="left", style="Muted.TLabel", text=widgets.fr(
        "Remplacer : l'ancien part à la corbeille (tu peux le récupérer dans « Mes sons »).\n"
        "Garder les deux : le nouveau est rangé à côté de l'ancien.")).pack(anchor="w",
                                                                           pady=(px(8), 0))
    dlg.replace_button = dlg.add_button(  # type: ignore[attr-defined]
        "Remplacer ce son", lambda: dlg.close("replace"), style="Accent.TButton")
    dlg.both_button = dlg.add_button(  # type: ignore[attr-defined]
        "Garder les deux", lambda: dlg.close("both"))
    dlg.add_button("Annuler", dlg.cancel)
    return dlg.wait()


# ---------------------------------------------------------------- place à l'écran
class FitBody:
    """Le contenu d'une fenêtre (``inner``), dans une zone qui a sa taille, et qui ne défile que si
    l'écran est trop petit pour tout montrer. Les boutons du bas de la fenêtre restent visibles et
    rien n'est caché pour de bon (sert à l'éditeur et à « Enregistrer ma voix »).

    ``margin`` : place gardée pour la barre de titre et la barre des tâches (pixels avant échelle),
    en plus de la zone de travail de Windows. Ensuite ``dlg.body`` est ``inner`` (le contenu va
    toujours dans ``.body``) et le cadre d'origine, avec ses marges, est ``dlg.outer_body``."""

    def __init__(self, dlg: Dialog, margin: int):
        self.dlg = dlg
        self.margin = margin
        self.scroller = widgets.ScrollFrame(dlg.body)
        self.scroller.pack(fill="both", expand=True)
        self.inner = self.scroller.inner
        dlg.outer_body, dlg.body = dlg.body, self.inner
        self.limit: int | None = None  # hauteur maximum de la zone (None : celle du contenu)
        self.inner.bind("<Configure>", self.sync, add="+")

    @property
    def scrolling(self) -> bool:
        return self.limit is not None

    def room(self) -> tuple[int, int]:
        """(largeur, hauteur) où la fenêtre se voit en entier, cadre et barre de titre comptés."""
        dlg = self.dlg
        left, top, right, bottom = widgets.work_area(dlg)
        extra_w, extra_h = widgets.frame_extra(dlg)
        height = min(dlg.winfo_screenheight() - px(self.margin), bottom - top - extra_h)
        return right - left - extra_w, height

    def sync(self, _event: tk.Event | None = None) -> None:
        """La zone prend la taille du contenu (sans dépasser ``limit`` : alors sa barre apparaît)."""
        try:
            height = self.inner.winfo_reqheight()
            width = self.inner.winfo_reqwidth()
            bar = self.limit is not None and height > self.limit
            size = (width, height if self.limit is None else min(height, self.limit))
            canvas = self.scroller.canvas
            if (int(canvas.cget("width")), int(canvas.cget("height"))) != size:
                canvas.configure(width=size[0], height=size[1])
            self.scroller.columnconfigure(
                1, minsize=self.scroller.vbar.winfo_reqwidth() if bar else 0)
        except (tk.TclError, ValueError):
            pass

    def _measure(self) -> None:
        self.dlg.update_idletasks()  # tailles voulues du contenu à jour
        self.sync()
        self.dlg.update_idletasks()

    def too_wide(self) -> int:
        """Pixels de trop en largeur (0 ou moins : ça tient)."""
        self._measure()
        return self.dlg.winfo_reqwidth() - self.room()[0]

    def too_high(self) -> int:
        """Pixels de trop en hauteur (0 ou moins : ça tient)."""
        self._measure()
        return self.dlg.winfo_reqheight() - self.room()[1]

    def scroll_if_needed(self) -> bool:
        """Toujours trop haut : la zone s'arrête là où l'écran s'arrête et le contenu défile."""
        extra = self.too_high()
        if extra <= 0:
            return False
        self.limit = max(px(120), int(self.scroller.canvas.cget("height")) - extra)
        self._measure()
        return True

    def see(self, widget: tk.Misc) -> None:
        """Fait défiler (seulement si la zone défile) pour que ``widget`` soit visible."""
        if self.scrolling:
            self.scroller.see(widget)


# ---------------------------------------------------------------- la fenêtre
class EditorDialog(Dialog):
    """L'éditeur de son. ``result`` : chemin du son enregistré, ou None si on a annulé."""

    WAVE_WIDTH = 720
    WAVE_HEIGHT = 112

    def __init__(self, app: Any, x: Any, sr: Any, *, name: str = "", nation: str | None = None,
                 event: str = "reload", source_path: Path | str | None = None,
                 on_saved: Callable[[Path], None] | None = None):
        super().__init__(app, "Éditeur de son", modal=True)
        self.app = app
        self.on_saved = on_saved
        # --- le son
        try:
            self.x = (np.zeros(0, np.float32) if x is None
                      else np.ascontiguousarray(clips.to_mono(x), dtype=np.float32))
        except (clips.ClipError, ValueError, TypeError):
            self.x = np.zeros(0, np.float32)
        self.sr = int(sr) if library_mod.valid_rate(sr) else 0
        self.broken = len(self.x) == 0 or self.sr == 0
        self.duration = len(self.x) / self.sr if self.sr else 0.0
        # --- le son d'origine, seulement s'il est vraiment dans la bibliothèque
        self.source: Path | None = None
        if source_path is not None:
            try:
                self.source = app.engine.library.entry(source_path).path
            except (LibraryError, OSError, ValueError, TypeError):
                self.source = None  # une capture, un fichier d'ailleurs : c'est un nouveau son
        # --- état
        self._choices = effect_choices()
        self._job_count = 0
        self._job: _Job | None = None  # travail de fond en cours
        self._play: tuple[float, float, float, float, bool] | None = None  # écoute en cours
        self._effect_cache: tuple[tuple[float, float, str, float, int], np.ndarray, int] | None = None
        self._level_cache: tuple[Settings, np.ndarray, int] | None = None  # sans le volume
        self._final_cache: tuple[Settings, np.ndarray, int] | None = None
        self.seed = 0  # version de la mise en scène choisie (Settings.seed)
        self._last_effect = NO_EFFECT  # dernier effet choisi dans la liste
        self._notice_key: tuple[bool, bool] = (False, False)  # (trop long, trop fort) déjà montrés
        self._notice_text = ""
        self._fx_enabled = True
        self._waiting = False  # le travail en cours mérite un indicateur d'attente
        self._ticks = 0
        # Vrai : quand le joueur ferme (Annuler, Échap, croix), on demande toujours avant de
        # fermer sans enregistrer, même sans changement. Par défaut pour un son qui ne vient
        # pas d'un fichier (voix tout juste enregistrée, bruitage, capture) : il n'est pas
        # encore dans tes sons. Qui ouvre l'éditeur peut le remettre à False.
        self.always_confirm = source_path is None
        self._flag: tk.PhotoImage | None = None
        # --- variables
        # nation inconnue (Auto, rien vu dans le jeu) : à choisir, jamais une nation au hasard
        start_nation = nation if nation in NATIONS or nation == COMMON else _known_nation(app)
        self.name_var = tk.StringVar(master=self, value=(name or "").strip() or "Nouveau son")
        self.volume_var = tk.DoubleVar(master=self, value=1.0)
        self.level_var = tk.BooleanVar(master=self, value=True)
        self.effect_var = tk.StringVar(master=self, value=NO_EFFECT_LABEL)
        self.amount_var = tk.DoubleVar(master=self, value=0.5)
        self.use_var = tk.StringVar(
            master=self, value=PAD_USE if nation == PADS else (event if event in EVENTS else "reload"))
        self.nation_var = tk.StringVar(master=self,
                                       value=folder_label(start_nation) if start_nation else "")
        self._nation_keys = {folder_label(key): key for key in (*NATIONS, COMMON)}
        self.compact = False  # version basse pour petit écran (voir _fit_screen)
        # tout le contenu est dans une zone qui défile, mais seulement si l'écran est trop petit
        # (sinon elle a la taille du contenu) : « Enregistrer » et « Annuler » restent toujours
        # visibles en bas, et rien n'est caché pour de bon (Nation, Effet, Force…)
        self.fit = FitBody(self, SCREEN_MARGIN)
        self.scroller, self.content = self.fit.scroller, self.fit.inner
        self._build()
        self._fit_screen()
        self.long_open = False
        if not self.broken and self.duration > library_mod.MAX_SECONDS:
            # trop long pour être gardé entier : on ouvre sur un morceau (avant _signature :
            # fermer sans rien toucher ne pose pas de question pour rien)
            self.wave.set_selection(0.0, LONG_OPEN_KEEP)
            self.long_open = True
        self._initial = self._signature()
        self.bind("<Destroy>", self._on_destroy, add="+")
        # fermetures demandées par le joueur (le socle les envoie sur cancel())
        self.protocol("WM_DELETE_WINDOW", self.ask_close)
        self.bind("<Escape>", lambda _e: self.ask_close())  # remplace la liaison du socle
        self._refresh()
        if self.long_open:
            self.set_status("warn", long_open_text(self.duration))
        self._tick()

    # ------------------------------------------------------------ construction
    def _build(self) -> None:
        body = self.content
        self.wave = widgets.Waveform(body, height=self.WAVE_HEIGHT)
        self.wave.configure(width=px(self.WAVE_WIDTH))
        self.wave.empty_text = "Ce son est vide"
        self.wave.pack(fill="x")
        if not self.broken:
            self.wave.set_audio(self.x, self.sr)

        row = ttk.Frame(body)
        row.pack(fill="x", pady=(px(10), 0))
        self.play_button = ttk.Button(row, text="▶ Écouter", style="Accent.TButton",
                                      command=self._guard(self.listen))
        self.play_button.pack(side="left")
        self.stop_button = ttk.Button(row, text="⏹ Arrêter", command=self._guard(self.stop))
        self.stop_button.pack(side="left", padx=(px(8), 0))
        self.trim_button = ttk.Button(row, text="Rogner tout seul",
                                      command=self._guard(self.auto_trim))
        self.trim_button.pack(side="left", padx=(px(20), 0))
        self.all_button = ttk.Button(row, text="Tout garder", command=self._guard(self.keep_all))
        self.all_button.pack(side="left", padx=(px(8), 0))
        widgets.Tooltip(self.play_button, "Écouter ce qui sera enregistré, avec l'effet choisi, "
                                          "dans ton casque seulement")
        widgets.Tooltip(self.trim_button, "Enlève tout seul le silence au début et à la fin")
        widgets.Tooltip(self.all_button, "Remet les poignées aux deux bouts")

        # une seule ligne de messages : conseil, calcul en cours, erreur
        # (hauteur fixe de deux lignes : la fenêtre ne bouge pas quand le message change)
        info = ttk.Frame(body, height=self._lines(2, "body") + px(4))
        info.pack(fill="x", pady=(px(8), 0))
        info.pack_propagate(False)
        self.progress = ttk.Progressbar(info, mode="indeterminate", length=px(110))
        self.status = widgets.StatusDot(info, "info", HINT, wrap=True)
        self.status.pack(side="left", fill="x", expand=True, anchor="n")

        self.columns = columns = ttk.Frame(body)
        columns.pack(fill="x", pady=(px(4), 0))
        columns.columnconfigure(0, weight=1, uniform="col")
        columns.columnconfigure(1, weight=1, uniform="col")
        self.left_card = left = widgets.Card(columns, "Volume et effet", padding=14)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, px(6)))
        self.right_card = right = widgets.Card(columns, "Ranger", padding=14)
        right.grid(row=0, column=1, sticky="nsew", padx=(px(6), 0))
        self._build_sound(left.body)
        self._build_store(right.body)

        self.save_button = self.add_button("Enregistrer", self._guard(self.save),
                                           style="Accent.TButton")
        self.cancel_button = self.add_button("Annuler", self.ask_close)

    def _build_sound(self, parent: ttk.Frame) -> None:
        parent.columnconfigure(1, weight=1)
        ttk.Label(parent, text="Volume").grid(row=0, column=0, sticky="w", padx=(0, px(10)))
        self.volume_slider = widgets.Slider(parent, self.volume_var, to=VOLUME_MAX, step=0.05,
                                            length=120)
        self.volume_slider.grid(row=0, column=1, sticky="ew")
        self.level_check = ttk.Checkbutton(parent, text="Mettre au bon niveau",
                                           variable=self.level_var)
        self.level_check.grid(row=1, column=0, columnspan=2, sticky="w", pady=(px(6), 0))
        widgets.Tooltip(self.level_check, "Tous tes sons auront la même force : ni trop bas, ni trop fort")

        ttk.Frame(parent, style="Line.TFrame", height=1).grid(row=2, column=0, columnspan=2,
                                                              sticky="ew", pady=px(10))
        ttk.Label(parent, text="Effet").grid(row=3, column=0, sticky="w", padx=(0, px(10)))
        self.effect_box = ttk.Combobox(parent, textvariable=self.effect_var, state="readonly",
                                       values=[label for _, label, _ in self._choices],
                                       height=len(self._choices))
        self.effect_box.grid(row=3, column=1, sticky="ew")
        self.effect_box.bind("<<ComboboxSelected>>", lambda _e: self._effect_chosen(), add="+")
        # hauteur fixe : la fenêtre ne bouge pas quand la phrase change de longueur
        desc_box = ttk.Frame(parent, height=self._lines(2))
        desc_box.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(px(6), 0))
        desc_box.pack_propagate(False)
        self.effect_desc = widgets.WrapLabel(desc_box, text=NO_EFFECT_DESC, style="Small.TLabel")
        self.effect_desc.pack(fill="x", anchor="n")
        ttk.Label(parent, text="Force").grid(row=5, column=0, sticky="w", padx=(0, px(10)),
                                             pady=(px(4), 0))
        self.amount_slider = widgets.Slider(parent, self.amount_var, step=0.05, length=120)
        self.amount_slider.grid(row=5, column=1, sticky="ew", pady=(px(4), 0))
        actions = ttk.Frame(parent)
        actions.grid(row=6, column=0, columnspan=2, sticky="w", pady=(px(10), 0))
        self.effect_button = ttk.Button(actions, text=LISTEN_PLAIN,
                                        command=self._guard(self.listen_plain))
        self.effect_button.pack(side="left")
        self.other_button = ttk.Button(actions, text=OTHER_VERSION,
                                       command=self._guard(self.other_version))
        self.other_button.pack(side="left", padx=(px(8), 0))
        widgets.Tooltip(self.effect_button, "Ton son d'origine, sans l'effet, pour comparer. "
                                            "« Écouter » fait entendre ce qui sera enregistré.")
        widgets.Tooltip(self.other_button, "La même scène, avec d'autres bruits autour de ta voix")

    def _build_store(self, parent: ttk.Frame) -> None:
        parent.columnconfigure(1, weight=1)
        ttk.Label(parent, text="Nom").grid(row=0, column=0, sticky="w", padx=(0, px(10)))
        self.name_entry = ttk.Entry(parent, textvariable=self.name_var)
        self.name_entry.grid(row=0, column=1, sticky="ew")
        ttk.Label(parent, text="Sert à").grid(row=1, column=0, sticky="nw", padx=(0, px(10)),
                                              pady=(px(14), 0))
        uses = ttk.Frame(parent)
        uses.grid(row=1, column=1, sticky="ew", pady=(px(10), 0))
        self.use_buttons: dict[str, ttk.Radiobutton] = {}
        for key, label in (*EVENTS.items(), (PAD_USE, PAD_LABEL)):
            button = ttk.Radiobutton(uses, text=label, value=key, variable=self.use_var,
                                     command=self._refresh)
            button.pack(anchor="w")
            self.use_buttons[key] = button
        ttk.Label(parent, text="Nation").grid(row=2, column=0, sticky="w", padx=(0, px(10)),
                                              pady=(px(10), 0))
        nation_row = ttk.Frame(parent)
        nation_row.grid(row=2, column=1, sticky="ew", pady=(px(10), 0))
        self.flag_label = ttk.Label(nation_row)
        self.flag_label.pack(side="left", padx=(0, px(8)))
        self.nation_box = ttk.Combobox(nation_row, textvariable=self.nation_var, state="readonly",
                                       values=list(self._nation_keys), height=len(self._nation_keys))
        self.nation_box.pack(side="left", fill="x", expand=True)
        self.nation_box.bind("<<ComboboxSelected>>", lambda _e: self._refresh(), add="+")
        self.store_hint = widgets.WrapLabel(parent, text="", style="Small.TLabel")
        self.store_hint.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(px(10), 0))

    def _fit_screen(self) -> None:
        """Petit écran (portable de 768 px de haut avec l'affichage agrandi) : la fenêtre se
        fait plus basse pour que « Enregistrer » et « Annuler » restent visibles. D'abord moins
        de marges et une forme d'onde plus basse ; s'il le faut encore, le contenu défile (rien
        n'est caché pour de bon : Nation, Effet et Force restent à portée de molette)."""
        fit = self.fit
        try:
            if fit.too_wide() > 0:  # écran étroit : « Ranger » passe sous « Volume et effet »
                self.columns.columnconfigure(1, weight=0, uniform="")
                self.left_card.grid_configure(padx=0)
                self.right_card.grid_configure(row=1, column=0, padx=0, pady=(px(12), 0))
            extra = fit.too_wide()
            if extra > 0:  # toujours trop large : forme d'onde moins large
                width = int(self.wave.cget("width"))
                self.wave.configure(width=max(px(WAVE_MIN_WIDTH), width - extra))
            if fit.too_high() <= 0:
                return
            self.compact = True
            self.heading_label.pack_forget()  # le titre reste écrit dans la barre de la fenêtre
            pad = px(14)
            self.outer_body.configure(padding=(pad, pad, pad, px(8)))
            self.buttons.configure(padding=(pad, 0, pad, pad))
            extra = fit.too_high()
            if extra > 0:  # il manque encore de la place : forme d'onde plus basse
                height = int(self.wave.cget("height"))
                self.wave.configure(height=max(px(WAVE_MIN_HEIGHT), height - extra))
            fit.scroll_if_needed()  # toujours trop haut : le contenu défile
        except (tk.TclError, ValueError):
            log.debug("Mesure de l'écran impossible", exc_info=True)

    def show_widget(self, widget: tk.Misc) -> None:
        """Fait défiler (petit écran) pour que ``widget`` soit visible."""
        self.fit.see(widget)

    def _lines(self, count: int, font: str = "small") -> int:
        """Hauteur de ``count`` lignes de texte."""
        try:
            line = int(self.tk.call("font", "metrics", theme.font(font), "-linespace"))
        except (tk.TclError, ValueError):
            line = px(16)
        return count * line + px(2)

    # ------------------------------------------------------------ lecture de l'état
    def _effect(self) -> str:
        label = self.effect_var.get()
        for key, text, _ in self._choices:
            if text == label:
                return key
        return NO_EFFECT

    def _number(self, var: tk.Variable, fallback: float, low: float, high: float) -> float:
        try:
            value = float(var.get())
        except (tk.TclError, ValueError, TypeError):
            return fallback
        if value != value:  # NaN
            return fallback
        return max(low, min(high, value))

    def fx_available(self) -> bool:
        """Les effets peuvent être calculés (réponse immédiate, sans charger scipy)."""
        try:
            return getattr(self.app, "fx_ok", None) is not False and bool(fx.available())
        except Exception:  # noqa: BLE001 - ne doit jamais empêcher d'enregistrer
            return False

    def settings(self) -> Settings:
        """L'état des réglages, lu dans le fil principal."""
        start, end = self.wave.get_selection()
        use_fx = self.fx_available()
        effect = self._effect() if use_fx else NO_EFFECT
        return Settings(start=round(start, 3), end=round(end, 3), effect=effect,
                        amount=round(self._number(self.amount_var, 0.5, 0.0, 1.0), 3),
                        level=bool(self.level_var.get()),
                        volume=round(self._number(self.volume_var, 1.0, 0.0, VOLUME_MAX), 3),
                        use_fx=use_fx, seed=self.seed if effect.startswith("scene:") else 0)

    def plain_settings(self) -> Settings:
        """Les mêmes réglages sans l'effet (« Écouter sans l'effet ») : ton son d'origine."""
        return replace(self.settings(), effect=NO_EFFECT, amount=0.0, seed=0)

    def destination(self) -> tuple[str, str]:
        """(nation, événement) où ranger le son ; ("pads", "") pour un bouton."""
        if self.use_var.get() == PAD_USE:
            return PADS, ""
        nation = self._nation_keys.get(self.nation_var.get(), "")  # "" : pas encore choisie
        event = self.use_var.get()
        return nation, event if event in EVENTS else "reload"

    def _signature(self) -> tuple[Any, ...]:
        s = self.settings()
        return (*s.effect_key(), s.level, s.volume, self.name_var.get().strip(), self.destination())

    def changed(self) -> bool:
        """Le joueur a touché à quelque chose depuis l'ouverture."""
        return self._signature() != self._initial

    @property
    def busy(self) -> bool:
        return self._job is not None

    @property
    def playing(self) -> bool:
        return self._play is not None

    # ------------------------------------------------------------ affichage
    def set_status(self, kind: str, text: str) -> None:
        self.status.set(kind, text)

    def _guard(self, action: Callable[[], Any]) -> Callable[[], None]:
        """Un bouton ne doit jamais échouer en silence : l'erreur s'écrit dans la fenêtre."""
        def run() -> None:
            if self.closed:
                return
            try:
                action()
            except Exception as exc:  # noqa: BLE001
                log.exception("Éditeur de son : action en échec")
                if not self.closed:
                    self.set_status("error", self.app.error_text(exc))
                    self._refresh()
        return run

    def _effect_chosen(self) -> None:
        effect = self._effect()
        if effect == self._last_effect:
            # le même effet recliqué dans la liste : on garde la version et la force réglées
            # (sinon le son enregistré n'était plus celui qu'on venait d'écouter)
            self.effect_box.selection_clear()
            return
        self._last_effect = effect
        scene = effect.startswith("scene:")
        # une voix transformée se dose à moitié, une mise en scène se joue à fond
        self.amount_var.set(1.0 if scene else 0.5)
        # une mise en scène : une de ses 6 versions au hasard (sinon tous les sons faits avec
        # « Coup de canon » commençaient par le même tir) ; « Écouter » fait entendre celle-ci
        self.seed = random.randrange(SCENE_VERSIONS) if scene else 0
        self.effect_box.selection_clear()
        self._refresh()
        if self.busy or self.status.kind not in ("info", "ok"):
            return  # un calcul en cours, un avertissement ou une erreur restent affichés
        if effect != NO_EFFECT:
            self.set_status("info", EFFECT_CHOSEN)
        elif self.status.text == EFFECT_CHOSEN:
            self.set_status("info", HINT)

    def other_version(self) -> None:
        """« Une autre version » : la même scène, une autre de ses versions, et on l'écoute."""
        if self.broken or not self._effect().startswith("scene:"):
            return
        self.seed = random.choice([n for n in range(SCENE_VERSIONS) if n != self.seed])
        if self.busy:
            job = self._job
            if job is not None and job.action == "play" and job.plain:
                job.plain = False  # on voulait la scène : l'écoute repart avec l'effet
            return  # le calcul en cours voit le changement et repart avec la nouvelle version
        self.listen()

    # ------------------------------------------------------------ prévenir (trop long, trop fort)
    def _too_long(self) -> bool:
        start, end = self.wave.get_selection()
        return not self.broken and end - start > library_mod.MAX_SECONDS + 1e-6

    def _loud(self) -> bool:
        return self._number(self.volume_var, 1.0, 0.0, VOLUME_MAX) > LOUD_FROM + 1e-3

    def _notices(self) -> None:
        """Dit tout de suite ce qui ne va pas (partie trop longue, volume trop fort), dans la
        ligne de messages, une seule fois par changement ; l'enlève quand c'est réglé."""
        key = (self._too_long(), self._loud())
        if key == self._notice_key or self.busy:  # (pendant un calcul : à la fin)
            return
        self._notice_key = key
        start, end = self.wave.get_selection()
        text = too_long_text(end - start) if key[0] else LOUD if key[1] else ""
        if text:
            self.set_status("warn", text)
        elif self._notice_text and self.status.text == self._notice_text:
            self.set_status("info", HINT)
        self._notice_text = text

    def _refresh(self) -> None:
        """Met les boutons et les phrases d'accord avec l'état."""
        if self.closed:
            return
        fx_ok = self.fx_available()
        if not fx_ok and self._effect() != NO_EFFECT:
            self.effect_var.set(NO_EFFECT_LABEL)
            self._last_effect = NO_EFFECT
        self._fx_enabled = fx_ok
        effect = self._effect()
        usable = not self.broken
        idle = usable and not self.busy
        saving = self._job is not None and self._job.action == "save"

        def state(widget: Any, on: bool) -> None:
            widget.state(["!disabled"] if on else ["disabled"])

        too_long = self._too_long()  # (plus de 5 minutes gardées : ni écoute ni enregistrement)
        state(self.play_button, idle and not too_long)
        state(self.stop_button, usable and not saving and (self.playing or self.busy))
        state(self.trim_button, usable and not saving)
        state(self.all_button, usable and not saving)
        state(self.save_button, idle and not too_long)
        state(self.level_check, usable and not saving)
        self.volume_slider.set_state(usable and not saving)
        state(self.name_entry, usable and not saving)
        for button in self.use_buttons.values():
            state(button, usable and not saving)
        # zone Effet
        can_fx = usable and fx_ok and not saving
        self.effect_box.configure(state="readonly" if can_fx else "disabled")
        self.amount_slider.set_state(can_fx and effect != NO_EFFECT)
        state(self.effect_button, idle and fx_ok and effect != NO_EFFECT and not too_long)
        state(self.other_button, can_fx and effect.startswith("scene:") and not too_long)
        if not fx_ok:
            self.effect_desc.configure(text=FX_MISSING, foreground=theme.colors["warn"])
        else:
            desc = next((d for key, _, d in self._choices if key == effect), NO_EFFECT_DESC)
            self.effect_desc.configure(text=desc, foreground="")
        # zone Ranger
        pad = self.use_var.get() == PAD_USE
        self.nation_box.configure(state="disabled" if pad or not usable or saving else "readonly")
        nation = self._nation_keys.get(self.nation_var.get(), "")
        try:
            self._flag = flags.flag_image(nation, px(36), px(24), self, dim=pad) if nation else None
            self.flag_label.configure(image=self._flag or "")
        except Exception:  # noqa: BLE001 - le drapeau n'est qu'un décor
            log.debug("Drapeau indisponible", exc_info=True)
        if pad:
            hint = "Un bouton marche avec toutes les nations. Tu le retrouveras dans « Boutons »."
        elif not nation:
            hint = NATION_MISSING
        elif nation == COMMON:
            hint = "Ce son servira pour les nations qui n'ont pas encore de son à elles."
        else:
            hint = f"Ce son sera joué quand tu joues : {folder_label(nation)}."
        self.store_hint.configure(text=hint)
        # indicateur d'attente
        waiting = self.busy and self._waiting
        if waiting and not self.progress.winfo_manager():
            self.progress.pack(side="right", anchor="n", padx=(px(12), 0), pady=(px(8), 0))
            self.progress.start(14)
        elif not waiting and self.progress.winfo_manager():
            self.progress.stop()
            self.progress.pack_forget()
        if self.broken:
            self.set_status("error", EMPTY_SOUND)
        else:
            self._notices()

    def _regrab(self) -> None:
        """Après une petite fenêtre de question, l'éditeur redevient la fenêtre du dessus."""
        if self.closed:
            return
        try:
            self.grab_set()
            self.lift()
        except tk.TclError:
            pass

    # ------------------------------------------------------------ rogner
    def auto_trim(self) -> None:
        if self.broken:
            return
        first, last = clips.auto_trim(self.x, self.sr)
        start, end = first / self.sr, last / self.sr
        if end - start < self.wave.MIN_LENGTH or (first <= 0 and last >= len(self.x)):
            self.wave.select_all()
            self.set_status("info", "Je n'ai pas trouvé de silence à enlever. "
                                    "Tu peux tirer les poignées toi-même.")
        else:
            self.wave.set_selection(start, end)
            start, end = self.wave.get_selection()
            self.set_status("ok", f"Silence enlevé : je garde de {widgets.seconds(start)} "
                                  f"à {widgets.seconds(end)}.")

    def keep_all(self) -> None:
        if self.broken:
            return
        self.wave.select_all()
        self.set_status("info", "Tout le son est gardé.")

    # ------------------------------------------------------------ écouter
    def listen(self) -> None:
        """Calcule le son (en fond) puis le fait entendre dans le casque seulement."""
        if self.broken or self.busy:
            return
        if self._too_long():
            self._notice_key = (False, False)  # (redit, même s'il l'était déjà)
            self._refresh()
            return
        self._halt_playback()
        self._start_job("play", self.settings())

    def listen_plain(self) -> None:
        """« Écouter sans l'effet » : le son d'origine (partie gardée, niveau, volume), pour
        comparer avec ce qui sera enregistré. Dans le casque seulement."""
        if self.broken or self.busy:
            return
        if self._too_long():
            self._notice_key = (False, False)
            self._refresh()
            return
        self._halt_playback()
        self._start_job("play", self.plain_settings(), plain=True)

    def _relisten(self, job: _Job) -> None:
        """Relance l'écoute du même genre (avec ou sans l'effet) avec les réglages du moment."""
        if job.plain:
            self.listen_plain()
        else:
            self.listen()

    def stop(self) -> None:
        """Arrête l'écoute, ou renonce à celle qui attend la fin du calcul."""
        job = self._job
        if job is not None and job.action == "play":
            job.restart = False  # « Arrêter » l'emporte sur une relance en attente
            job.cancel.set()
        was_playing = self.playing
        self._halt_playback()
        if was_playing and not self.busy:
            self.set_status("info", HINT)
        self._refresh()

    def _halt_playback(self) -> None:
        if self._play is None:
            return
        self._play = None
        self._silence()
        if not self.closed:
            self.wave.set_playhead(None)

    # ------------------------------------------------------------ travail de fond
    def _start_job(self, action: str, s: Settings, mode: str = "", plain: bool = False) -> None:
        self._job_count += 1
        job = _Job(self._job_count, action, s, threading.Event(), mode, plain=plain)
        self._job = job
        x, sr = self.x, self.sr
        effect_cache, level_cache, final_cache = self._effect_cache, self._level_cache, self._final_cache
        app = self.app
        audio = app.engine.audio
        final_hit = final_cache is not None and final_cache[0] == s
        level_hit = level_cache is not None and level_cache[0] == s.level_key()
        effect_hit = effect_cache is not None and effect_cache[0] == s.effect_key()
        slow_effect = bool(s.effect) and not final_hit and not level_hit and not effect_hit
        # un long son (import de plusieurs minutes) : la mise au bon niveau se voit aussi
        slow_level = not final_hit and not level_hit and s.end - s.start > SLOW_SECONDS
        slow = slow_effect or slow_level
        if action == "save":  # lu ici, dans le fil principal
            lib = app.engine.library
            name = self.name_var.get().strip()
            nation, event = self.destination()
            old = self.source

        def work() -> _Done:  # fil de travail : ni tkinter ni variable Tk ici
            effect = levelled = None
            if final_hit:
                y, rate = final_cache[1], final_cache[2]
            else:
                if level_hit:
                    ly, lrate = level_cache[1], level_cache[2]
                else:
                    if effect_hit:
                        part, part_rate = effect_cache[1], effect_cache[2]
                    else:
                        part, part_rate = apply_effect(x, sr, s)
                    if s.effect:
                        effect = (s.effect_key(), part, part_rate)
                    ly, lrate = level(part, part_rate, s)
                    levelled = (s.level_key(), ly, lrate)
                y, rate = apply_volume(ly, lrate, s)
            done = _Done(job, y, rate, effect, levelled=levelled)
            try:
                check_audible(y)  # un son muet n'est ni écouté ni enregistré
            except clips.ClipError as exc:
                done.play_error = str(exc)
                done.muted = True
                return done
            if action == "save":
                # écrit ici, hors du fil principal : un long son ne fige pas la fenêtre, et le
                # son est écrit même si l'appli se ferme pendant ce temps (elle attend ce fil)
                done.stored = write_sound(lib, y, rate, nation, event, name, mode, old)
            elif not job.cancel.is_set() and not getattr(app, "closing", False):
                done.played = float(audio.preview(y, rate) or 0.0)
                done.started = time.monotonic()
                if done.played <= 0:
                    done.play_error = str(getattr(audio, "preview_error", "") or "")
            return done

        self._waiting = slow or action == "save"  # sinon c'est trop court pour un indicateur
        if action == "save":
            self.set_status("busy", "J'enregistre ton son…")
        elif slow_effect:
            self.set_status("busy", "Je calcule l'effet… Ça peut prendre quelques secondes.")
        elif slow:
            self.set_status("busy", PREPARING)
        busy_text = "J'enregistre ton son…" if action == "save" else (
            "Je calcule l'effet…" if slow_effect else "Je prépare le son…" if slow else None)
        # le fil de travail ne tient la fenêtre que par un lien faible : elle n'est jamais
        # libérée (avec ses variables Tk) depuis un autre fil que le fil principal
        me = weakref.ref(self)

        def on_done(done: _Done) -> None:
            dlg = me()
            if dlg is not None:
                dlg._job_done(done)
            elif done.played > 0:
                _stop_preview(audio)
            elif done.stored is not None:  # fenêtre déjà fermée : le son est écrit quand même
                app.refresh_library()

        def on_error(exc: BaseException) -> None:
            dlg = me()
            if dlg is not None:
                dlg._job_failed(job, exc)

        try:
            self._refresh()
            app.run_bg(work, on_done=on_done, on_error=on_error, busy_text=busy_text)
        except Exception:
            self._job = None  # le travail n'est pas parti : la fenêtre ne reste pas bloquée
            raise

    def _job_done(self, done: _Done) -> None:
        job = done.job
        if self.closed:
            if done.played > 0:  # la fenêtre s'est fermée pendant le calcul : silence
                self._silence()
            if done.stored is not None:  # le son est écrit : les pages doivent le voir
                self.app.refresh_library()
            return
        if self._job is job:
            self._job = None
        s = job.settings
        if done.effect is not None:
            self._effect_cache = done.effect
        if done.levelled is not None:
            self._level_cache = done.levelled
        self._final_cache = (s, done.y, done.sr)
        if job.action == "play" and (job.restart or (
                not job.cancel.is_set() and self._stale(job))):
            # réglages changés pendant le calcul : on n'écoute pas l'ancien son, on relance
            # (aussi quand l'ancien était muet : le volume vient peut-être d'être remonté)
            if done.played > 0:
                self._silence()
            self._refresh()
            self._relisten(job)
            return
        if done.muted and not job.cancel.is_set():
            self.set_status("error", done.play_error or MUTED)
            self._refresh()
            return
        if job.action == "save":
            if done.stored is not None:
                self._store(done.stored)
            return
        if job.cancel.is_set():
            if done.played > 0:
                self._silence()
            self.set_status("info", HINT)
        elif done.played > 0:
            scene = s.effect.startswith("scene:")
            self._play = (done.started, done.played, s.start, s.end, scene)
            if job.plain:
                self.set_status("ok", f"Tu écoutes ton son sans l'effet ({widgets.seconds(done.played)}), "
                                      "pour comparer. Toi seul l'entends.")
            else:
                self.set_status("ok", f"Tu écoutes ce qui sera enregistré ({widgets.seconds(done.played)}). "
                                      "Toi seul l'entends.")
        else:
            self.set_status("error", done.play_error
                            or "Impossible d'écouter le son dans ton casque pour l'instant.")
        self._refresh()

    def _job_failed(self, job: _Job, exc: BaseException) -> None:
        if self.closed:
            return
        if self._job is job:
            self._job = None
        # l'erreur vient des anciens réglages : on essaie les nouveaux, sauf si les effets
        # viennent de casser (alors c'est cette panne qu'il faut dire, pas une écoute sans effet)
        if job.restart and self.fx_available():
            self._refresh()
            self._relisten(job)
            return
        self._show_error(exc)

    def _show_error(self, exc: BaseException) -> None:
        """Message en français dans la fenêtre ; une panne des effets grise la zone Effet."""
        if not isinstance(exc, (fx.FxError, clips.ClipError, LibraryError)):
            log.error("Éditeur de son : erreur inattendue", exc_info=exc)
        self.set_status("error", self.app.error_text(exc))
        self._refresh()

    def _silence(self) -> None:
        _stop_preview(self.app.engine.audio)

    def _stale(self, job: _Job) -> bool:
        """Les réglages ne sont plus ceux avec lesquels ce calcul a commencé."""
        try:
            wanted = self.plain_settings() if job.plain else self.settings()
            return wanted != job.settings
        except Exception:  # noqa: BLE001 - dans le doute, on garde ce qui est calculé
            return False

    def _watch_job(self) -> None:
        """Pendant le calcul d'une écoute : un réglage a bougé ? On n'écoutera pas l'ancien son.

        Le calcul en cours finit quand même (son effet reste en mémoire), puis l'écoute repart
        avec les nouveaux réglages. Ainsi « Tu écoutes ce qui sera enregistré » reste vrai.
        """
        job = self._job
        if (job is None or job.action != "play" or job.restart or job.cancel.is_set()
                or not self._stale(job)):
            return
        job.restart = True
        job.cancel.set()  # le fil de calcul ne lancera pas l'écoute de l'ancien son
        self.set_status("busy", "Tu as changé un réglage : je refais le son…")
        self._waiting = True
        self._refresh()

    # ------------------------------------------------------------ minuterie (tête de lecture)
    def _tick(self) -> None:
        if self.closed:
            return
        self._ticks += 1
        self._watch_job()
        if not self.broken and not self.busy and (self._too_long(), self._loud()) != self._notice_key:
            self._refresh()  # poignées ou volume bougés : prévenir tout de suite
        play = self._play
        if play is not None:
            started, duration, start, end, scene = play
            elapsed = time.monotonic() - started
            try:
                still = bool(self.app.engine.audio.previewing)
            except Exception:  # noqa: BLE001
                still = True
            if elapsed >= duration or (elapsed > 0.3 and not still):
                self._play = None
                self.wave.set_playhead(None)
                if not self.busy:
                    self.set_status("info", HINT)
                self._refresh()
            elif not scene:  # une mise en scène ajoute du son avant la voix : pas de tête de lecture
                self.wave.set_playhead(start + (end - start) * elapsed / duration)
        elif self._ticks % 8 == 0 and self.fx_available() != self._fx_enabled:
            self._refresh()  # les effets viennent d'être vérifiés (ou de tomber en panne)
        self.after(40 if self._play is not None or self.busy else 120, self._tick)

    # ------------------------------------------------------------ enregistrer
    def save(self) -> None:
        if self.broken or self.busy:
            return
        name = self.name_var.get().strip()
        if not library_mod.safe_stem(library_mod.strip_audio_ext(name), fallback=""):
            self.set_status("error", "Donne un nom à ton son avant de l'enregistrer.")
            self.show_widget(self.name_entry)
            self.name_entry.focus_set()
            return
        if not self.destination()[0]:
            self.set_status("warn", NATION_MISSING)
            self.show_widget(self.nation_box)
            self.nation_box.focus_set()
            return
        if self._too_long():
            self._notice_key = (False, False)  # (redit, même s'il l'était déjà)
            self._refresh()
            return
        mode = "new"
        if self.source is not None:
            choice = ask_replace(self, self.source.stem)
            self._regrab()
            if choice not in ("replace", "both") or self.closed:
                return
            mode = choice
        self._halt_playback()
        self._start_job("save", self.settings(), mode)

    def _store(self, stored: Stored) -> None:
        """Le son est écrit : met les boutons à jour, prévient, ferme (fil principal)."""
        app = self.app
        cfg = app.cfg
        name = self.name_var.get().strip()
        nation, event = self.destination()
        new, notes = stored.path, list(stored.notes)
        old = self.source
        moved_pads = 0
        try:  # le son est écrit : un souci de bouton ne doit pas faire croire le contraire
            if stored.retarget and old is not None:
                # un bouton qui jouait l'ancien son joue maintenant le nouveau
                moved_pads = int(cfg.retarget_pads(old, new) or 0)
            if nation == PADS and not moved_pads:
                cfg.add_pad(label=name or new.stem, file=cfg.pad_file(new))
            if nation == PADS or moved_pads:
                app.rebind_inputs()
                app.schedule_save()
        except Exception:  # noqa: BLE001
            log.exception("Éditeur de son : bouton non mis à jour")
            notes.append("Le bouton n'a pas pu être mis à jour : regarde dans « Boutons ».")
        self._saved(new, nation, event, notes)

    def _saved(self, path: Path, nation: str, event: str, notes: list[str]) -> None:
        app, on_saved = self.app, self.on_saved
        where = "Boutons" if nation == PADS else f"{folder_label(nation)}, {widgets.EVENT_LABELS.get(event, event)}"
        self.close(path)
        if on_saved is not None:
            try:
                on_saved(path)
            except Exception:  # noqa: BLE001 - le son est enregistré quoi qu'il arrive
                log.exception("Éditeur de son : on_saved en échec")
        app.refresh_library()
        text = f"Son enregistré : « {path.stem} » ({where})."
        app.toast(" ".join([text, *notes]), "ok", 5000)
        app.log(f"Son enregistré : {path.name} ({where})")

    # ------------------------------------------------------------ fermer
    def ask_close(self) -> None:
        """Annuler, Échap ou la croix : on demande avant de jeter un son pas encore enregistré."""
        self._close_asking(self.always_confirm)

    def cancel(self) -> None:
        """Fermeture demandée par le code (pas par le joueur) : question seulement si quelque
        chose a changé. Sans changement, ne bloque jamais (outil de captures, autre fenêtre)."""
        self._close_asking(False)

    def _close_asking(self, always: bool) -> None:
        if self.closed:
            return
        if self._job is not None and self._job.action == "save":
            return  # l'enregistrement est en route : il finit dans un instant
        changed = self.changed()
        if not self.broken and (changed or always):
            sure = widgets.confirm(self, "Fermer sans enregistrer ?",
                                   NOT_SAVED if always else "Tes changements ne seront pas gardés.",
                                   ok_text="Fermer sans enregistrer", cancel_text=BACK_TO_EDITOR,
                                   danger=True)
            self._regrab()
            if not sure or self.closed:
                return
        self.close(None)

    def close(self, result: Any = None) -> None:
        if self.closed:
            return
        self._release()
        on_closed, self.on_closed = self.on_closed, None
        super().close(result)
        self._drop_variables()
        if on_closed is not None:
            on_closed(result)

    def _drop_variables(self) -> None:
        """Rend les variables Tk tout de suite, dans le fil principal.

        Sinon Python les rendrait plus tard, quand il fait le ménage, et ce ménage peut tomber
        dans un autre fil (moteur, calcul) : tkinter ne le supporte pas.
        """
        for var in (self.name_var, self.volume_var, self.level_var, self.effect_var,
                    self.amount_var, self.use_var, self.nation_var):
            try:
                var.__del__()
            except Exception:  # noqa: BLE001 - l'appli est peut-être déjà fermée
                pass
            var._tk = None  # type: ignore[attr-defined]  # son __del__ ne fera plus rien

    def _release(self) -> None:
        """Arrête l'écoute et renonce au calcul en cours (son résultat sera ignoré).

        Aucun appel tkinter ici : sert aussi quand l'appli se ferme sous la fenêtre.
        Le fil de calcul est celui de ``app.run_bg`` : c'est l'appli qui l'attend à sa fermeture.
        """
        job, self._job = self._job, None
        if job is not None:
            job.cancel.set()
        if self._play is not None or (job is not None and job.action == "play"):
            self._play = None
            self._silence()

    def _on_destroy(self, event: tk.Event) -> None:
        if event.widget is self and not self.closed:  # l'appli se ferme avec l'éditeur ouvert
            self.closed = True
            self._release()
            self._drop_variables()


def open_editor(app: Any, x: Any, sr: Any, *, name: str = "", nation: str | None = None,
                event: str = "reload", source_path: Path | str | None = None,
                on_saved: Callable[[Path], None] | None = None) -> EditorDialog:
    """Ouvre l'éditeur sur le son ``x`` (fréquence ``sr``) et rend la fenêtre (non bloquant).

    ``nation`` : clé de nation, "common" ou "pads". ``source_path`` : le son de la bibliothèque
    qu'on modifie (on proposera de le remplacer). ``on_saved(chemin)`` : après l'enregistrement.
    """
    dlg = EditorDialog(app, x, sr, name=name, nation=nation, event=event,
                       source_path=source_path, on_saved=on_saved)
    dlg.show()
    return dlg


__all__ = ["EditorDialog", "FitBody", "Settings", "Stored", "apply_effect", "apply_volume", "ask_replace",
           "check_audible", "effect_choices", "finish", "level", "open_editor", "render", "write_sound"]
