"""Sons faits par la 2.1.0 remis au niveau commun, une seule fois après la mise à jour.

La 2.1.0 calait les sons de l'éditeur, des mises en scène et du pack de bruitages à -16 LUFS ;
depuis, tous les sons de l'appli (voix livrées comprises) sont à ``fx.TARGET_LUFS`` (-18). Sans
rien faire, ces anciens sons restaient 2 dB plus forts que les autres : le volume sautait d'un
tir à l'autre. On ne réécrit AUCUN fichier : on mesure les sons du joueur (pas ceux de GitHub,
que la synchro met à jour), et un son resté à -16 LUFS, au volume de départ (100 %), passe à
79 % dans « Mes sons » (= -2 dB). Le joueur peut le remettre à 100 % s'il préfère.

Fait une seule fois : ``cfg["old_levels_done"]`` (config.json) le note. Sans les effets (scipy
absent), rien n'est mesuré et ce sera réessayé au lancement suivant. Des sons de l'ancienne
version arrivés plus tard (reprise incomplète refaite : ``cfg["old_levels_todo"]``) sont mesurés
à leur tour, eux seuls : un son que le joueur a remis à 100 % n'est jamais rebaissé.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger(__name__)

FLAG = "old_levels_done"  # clé de config.json : déjà fait une fois
TODO = "old_levels_todo"  # clé de config.json : sons repris plus tard, encore à mesurer
OLD_LUFS = -16.0  # niveau des sons faits par la 2.1.0 (éditeur, mises en scène, pack)
TOLERANCE_LU = 0.5  # un son calé par la 2.1.0 mesure -16,0 ; au-delà, ce n'est pas un des siens
OLD_LEVEL_VOLUME = 0.79  # -2 dB : de -16 à -18 LUFS
MAX_FILES = 300  # garde-fou : le joueur n'a pas des milliers de sons à lui
MAX_SECONDS = 30.0  # on ne mesure que le début d'un son long (la 2.1.0 limitait l'éditeur à 30 s)


def _measure(path: Path) -> float | None:
    """Sonie (LUFS) des ``MAX_SECONDS`` premières secondes de ``path`` ; None si illisible."""
    import numpy as np
    import soundfile as sf

    from wt_soundboard.fx import scenes

    try:
        with sf.SoundFile(str(path)) as f:
            rate = int(f.samplerate)
            data = f.read(frames=int(MAX_SECONDS * rate), dtype="float32", always_2d=True)
    except Exception:  # noqa: BLE001 - fichier abîmé, format inconnu… : on n'y touche pas
        return None
    if rate <= 0 or not len(data):
        return None
    mono = np.nan_to_num(data.mean(axis=1).astype(np.float64))
    return float(scenes.lufs(mono, rate))


def _candidates(library: Any) -> list[Path]:
    """Sons du joueur rangés par nation et par événement (pas les boutons, pas la corbeille)."""
    from wt_soundboard.library import AUDIO_EXTS
    from wt_soundboard.nations import EVENTS, PADS

    root = Path(library.root)
    found: list[Path] = []
    try:
        nations = sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith("."))
    except OSError:
        return []
    for nation in nations:
        if nation.name == PADS:
            continue
        for event in EVENTS:
            try:
                files = sorted(p for p in (nation / event).iterdir()
                               if p.is_file() and p.suffix.lower() in AUDIO_EXTS
                               and not p.name.startswith("."))
            except OSError:
                continue
            found.extend(files)
    return found


def _todo(cfg: Any) -> set[str]:
    todo = cfg.get(TODO)
    return {t for t in todo if isinstance(t, str)} if isinstance(todo, list) else set()


def needed(cfg: Any) -> bool:
    """Vrai s'il reste des sons à mesurer (à appeler avant ``lower_old_levels``)."""
    try:
        return cfg.get(FLAG) is not True or bool(_todo(cfg))
    except Exception:  # noqa: BLE001
        return False


def lower_old_levels(library: Any, cfg: Any,
                     measure: Callable[[Path], float | None] | None = None) -> list[Path]:
    """Une seule fois (``cfg[FLAG]``) : met à 79 % le volume des sons du joueur encore au niveau
    de la 2.1.0 (-16 LUFS). Rend la liste des sons baissés. Ne lève jamais. À lancer en fond
    (quelques centièmes de seconde par son), puis enregistrer la config et rafraîchir « Mes sons ».
    ``measure`` : pour les essais."""
    try:
        if not needed(cfg):
            return []
        only = _todo(cfg) if cfg.get(FLAG) is True else None  # déjà fait : les nouveaux venus
        lowered: list[Path] = []
        missed = False  # un volume pas enregistré : on réessaiera au prochain lancement
        paths = _candidates(library)
        if only is not None:
            root = Path(library.root)
            paths = [p for p in paths if p.relative_to(root).as_posix() in only]
        kept: list[Path] = []
        for path in paths[:MAX_FILES]:
            try:
                if library.source_of(path) == "github" or library.volume_of(path) != 1.0:
                    continue  # voix de GitHub (mise à jour par la synchro) ou volume choisi
            except Exception as exc:  # noqa: BLE001
                log.warning("Niveau de %s non réglé : %s", path.name, exc)
                missed = True
                continue
            kept.append(path)
        if kept and measure is None:  # (rien à mesurer : les effets ne sont pas chargés)
            from wt_soundboard import fx

            if not fx.available(load=True):
                return []  # pas de mesure possible : réessayé au prochain lancement
            measure = _measure
        for path in kept:
            try:
                assert measure is not None
                level = measure(path)
                if level is None or abs(level - OLD_LUFS) > TOLERANCE_LU:
                    continue
                library.set_volume(path, OLD_LEVEL_VOLUME)
                lowered.append(path)
            except Exception as exc:  # noqa: BLE001 - un son qui pose souci n'arrête pas les autres
                log.warning("Niveau de %s non réglé : %s", path.name, exc)
                missed = True
        if not missed:
            cfg[FLAG] = True
            cfg[TODO] = []
        if lowered:
            log.info("Sons de la 2.1.0 mis à 79 %% (niveau commun) : %d", len(lowered))
        return lowered
    except Exception:  # noqa: BLE001 - jamais de plantage pour ça
        log.warning("Niveau des anciens sons non réglé", exc_info=True)
        return []
