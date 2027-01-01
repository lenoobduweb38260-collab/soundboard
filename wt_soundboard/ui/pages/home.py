"""Page « Accueil » : la liste de contrôle en 4 étapes, puis le journal d'activité.

1. Faux micro · 2. Tes sons · 3. Ta nation · 4. En jeu. Chaque carte a une pastille d'état et une
phrase ; la phrase sous le titre de la page dit ce qu'il reste à faire, et le bouton à cliquer en
premier est mis en couleur. À la taille normale de la fenêtre (1060 × 720), le lien du journal
d'activité se voit sans défiler, même sous Windows (essai test_whole_checklist_fits_the_default_window).

Les phrases sont calculées par de petites fonctions sans interface (``mic_step``, ``sounds_step``,
``nation_step``, ``battle_line``…) : elles s'essaient sans écran.
"""

from __future__ import annotations

import logging
import time
import tkinter as tk
from pathlib import Path
from tkinter import ttk
from typing import Any, NamedTuple

from wt_soundboard import audio as audio_mod
from wt_soundboard.nations import COMMON, NATIONS, nation_label
from wt_soundboard.ui import theme, widgets
from wt_soundboard.ui.pages.base import Page
from wt_soundboard.ui.theme import px
from wt_soundboard.ui.widgets import WrapLabel, key_label

log = logging.getLogger(__name__)

# page officielle de VB-Cable (la même adresse que dans l'ancienne interface)
VBCABLE_URL = "https://vb-audio.com/Cable/"
VBCABLE_SHORT = "vb-audio.com/Cable"
# Chemins de Windows : le même geste partout (Accueil, Aide, fenêtre d'installation), et le
# même que le LISEZ-MOI. Il marche sous Windows 10 et 11. (À faire relire sur un Windows en
# français : la machine d'essai est en anglais.)
SOUND_SETTINGS = "clic droit sur le haut-parleur, en bas à droite → Paramètres du son"
# (Le menu de War Thunder où choisir le micro n'est vérifié nulle part : pas de chemin dans le
# jeu tant qu'un joueur ne l'a pas confirmé.)
CABLE_HINT = ("Choisis « CABLE Output » comme micro dans War Thunder ou Discord (Discord : "
              "Paramètres → Voix et vidéo → Périphérique d'entrée). Avec GeForce Now : "
              f"{SOUND_SETTINGS} → Entrée, puis pendant la partie, appuie sur Ctrl+G pour "
              "vérifier que le micro de GeForce Now est allumé.")
# Le chat vocal de War Thunder ne marche qu'entre joueurs d'une même escouade (journal officiel
# du jeu, 2022 ; rien d'autre depuis) : ne jamais dire « tes coéquipiers l'entendent » sans le
# dire. (Repris par l'Aide.)
SQUAD_ONLY = ("Dans War Thunder, seuls les joueurs de ton escouade t'entendent (et tes amis sur "
              "Discord). Sans escouade, personne n'entend ton micro dans le jeu.")
SQUAD_TEST = "Dans War Thunder, seule ton escouade l'entend (et tes amis sur Discord)."
# Sur l'Accueil, CABLE_HINT (4 lignes dans la carte étroite) laisse la place à ce lien d'une
# ligne, sinon le lien du journal passe sous le bas de la fenêtre (mesuré sous Windows). Il
# ouvre l'Aide sur « La première fois », où tout est dit ; sa bulle d'aide donne CABLE_HINT.
# Avant l'installation de VB-Cable, rien : la fenêtre « Installer le faux micro » le dit.
CABLE_LINK_TEXT = "Où choisir « CABLE Output » ?"
RESTART_TEXT = "⟳ Relancer le son"  # même nom et symbole que le bandeau (app.RESTART_LABEL)
VOICES_TEXT = "⟳ Récupérer les voix"  # (⟳ et pas un emoji : voir le bouton « Enregistrer »)
LOG_BUTTON = "Voir le journal"  # bouton des messages qui renvoient au journal d'activité
RECOUNT_EVERY = 4.0  # secondes entre deux comptages des sons (lecture de dossiers)
LOG_LINES = 400  # lignes gardées dans le journal affiché
PACK_BUSY_TEXT = "Je fabrique les bruitages… Ça prend quelques secondes."
# aucun son, et les voix toutes prêtes sont en train d'arriver (premier lancement)
SYNCING_TEXT = ("Les voix toutes prêtes arrivent (regarde en bas à gauche) : attends quelques "
                "secondes.")
# (nation pas encore connue) : seulement avec GeForce Now. Sur ce PC, cliquer un drapeau ferait
# perdre la nation trouvée toute seule (« Auto »)
SYNCING_FLAG_HINT = " Avec GeForce Now, clique en attendant sur ton drapeau, à l'étape 3."
SYNCING_HEADLINE = "Les voix toutes prêtes arrivent : attends quelques secondes."
# « Quand l'image de rechargement apparaît » sans modèle d'image actif (Réglages, avancé)
NO_TEMPLATE_TEXT = ("Aucun modèle d'image actif : aucun son ne part. Reviens à « Quand je tire » "
                    "dans Réglages, onglet « Détection à l'écran ».")
TEST_TEXT = "▶ Tester un son"
STOP_TEXT = "⏹ Couper le son"
SETTINGS_TEXT = "⚙ Réglages du son"
RETRY_TIMEOUT_MS = 30_000  # « Relancer le son » grisé au plus ce temps si la relance ne répond pas
CARD_GAP = 10  # espace entre deux cartes de l'Accueil (14 ailleurs) : la page tient sans défiler
REFUSAL_FRESH = 15 * 60.0  # un tir refusé plus vieux que ça n'est plus montré (secondes)
RESTARTED_TEXT = "Le son est relancé."  # message du socle après une relance réussie
RECOVERING_TEXT = ("Le son s'est coupé : je le relance tout seul, attends quelques secondes. "
                   "Si ça ne repart pas, clique sur « Relancer le son ».")
NO_CARD = "carte son introuvable"  # erreur du moteur quand le module de son manque

INSTALL_STEPS: list[str] = [
    "Clique sur « Ouvrir la page de téléchargement », en bas. Sur la page, télécharge VB-CABLE "
    "pour Windows : c'est un fichier .zip.",
    "Ouvre ce fichier .zip, puis clique sur « Extraire tout ».",
    "Dans le dossier obtenu, fais un clic droit sur « VBCABLE_Setup_x64 », choisis « Exécuter en "
    "tant qu'administrateur », puis clique sur « Install Driver ».",
    # (après l'installation, Windows peut envoyer tout le son du PC dans VB-Cable : le PC paraît
    # muet ; l'appli relancée le dit et ouvre les réglages du son, mais c'est au joueur de
    # rechoisir son casque : pas « un clic »)
    "Redémarre le PC, puis relance WT Soundboard. Si ton PC n'a plus de son, c'est normal : "
    "l'appli te montre où remettre ton casque.",
]


# ---------------------------------------------------------------- phrases (sans interface)
class Step(NamedTuple):
    """État d'une étape de la liste de contrôle."""

    kind: str  # ok | error | warn | info | pause | off (pastille)
    text: str  # la phrase affichée dans la carte
    todo: str = ""  # ce qu'il reste à faire, en quelques mots ("" : rien)
    mode: str = ""  # variante, pour choisir les boutons à montrer


class Counts(NamedTuple):
    """Sons de rechargement prêts à jouer (activés et lisibles), et total de tous les sons."""

    own: int = 0  # ceux de la nation en cours
    common: int = 0  # ceux de « toutes les nations »
    ready: int = 0  # tous les sons de rechargement prêts, toutes nations confondues
    total: int = 0  # tous les fichiers de sons, même désactivés


def plural(n: int, word: str = "son") -> str:
    """« 1 son », « 3 sons »."""
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def count_sounds(library: Any, nation: str | None, ready: dict | None = None,
                 every: dict | None = None) -> Counts:
    """Compte les sons de la bibliothèque (lit les dossiers : pas à chaque tour de boucle).

    ``ready`` / ``every`` : comptes déjà faits (``library.counts(enabled_only=True)`` et
    ``library.counts()``) ; la bibliothèque n'est alors pas relue.
    """
    if ready is None:
        ready = library.counts(enabled_only=True)
    if every is None:
        every = library.counts()
    return Counts(
        own=int(ready.get(nation, {}).get("reload", 0)) if nation else 0,
        common=int(ready.get(COMMON, {}).get("reload", 0)),
        ready=sum(int(events.get("reload", 0)) for events in ready.values()),
        total=sum(sum(int(n) for n in events.values()) for events in every.values()))


def mic_step(audio: Any, cfg: Any, audio_problem: list[str] | None = None,
             recovering: bool = False) -> Step:
    """Étape 1 : le faux micro (VB-Cable). ``recovering`` : l'appli relance le son toute seule
    (entre deux essais, le faux micro peut manquer : pas le moment de dire « installe-le »)."""
    if recovering:
        return Step("warn", RECOVERING_TEXT, "attends quelques secondes", "stopped")
    error = getattr(audio, "error", None)
    if error:
        reason = str(error).strip().rstrip(".").rstrip()
        if reason.lower().startswith(NO_CARD):  # rien à choisir dans Réglages : on réessaie
            return Step("error", f"Le son ne marche pas : {reason}.", "fais marcher le son",
                        "nocard")
        blocked = str(getattr(audio_mod, "CABLE_BLOCKED_TEXT", "") or "")
        if blocked and reason.lower().startswith(blocked.split(".")[0].lower()):
            # le pilote du faux micro refuse de démarrer : rien à choisir dans Réglages non plus
            return Step("error", f"Le son ne marche pas : {reason}.", "relance le son", "nocard")
        # appareil introuvable, micro mal choisi… : le remède est dans Réglages
        return Step("error", f"Le son ne marche pas : {reason}.", "corrige le réglage du son",
                    "error")
    if getattr(audio, "cable", None) is None:
        chosen = str(cfg.get("output_device", "") or "").strip()
        if chosen:
            return Step("error", f"Le faux micro choisi dans Réglages est introuvable ({chosen}).",
                        "retrouve le faux micro", "missing")
        # (« Relancer le son » relit la liste des appareils, mais l'installation de VB-Cable
        # demande de redémarrer le PC)
        return Step("error", "Il n'est pas installé sur ce PC, ou pas trouvé. Si tu viens de "
                             "l'installer, redémarre le PC.",
                    "installe le faux micro", "missing")
    if audio_problem and set(audio_problem) == {"mic"}:  # le flux du micro s'est arrêté
        return Step("warn", "Ta voix ne passe plus : ton micro s'est arrêté (débranché ?). "
                            "Rebranche-le, puis clique sur « Relancer le son ».",
                    "relance le son", "stopped")
    if audio_problem:
        return Step("warn", "Un appareil de son s'est arrêté (débranché ?). Rebranche-le, puis "
                            "clique sur « Relancer le son ».", "relance le son", "stopped")
    problems = getattr(audio, "part_problems", None)
    if isinstance(problems, list) and problems:  # micro ou casque qui ne s'ouvre pas
        text = " ".join(str(p) for p in problems)
        if "lui-même" in text:  # « Ton micro » réglé sur le faux micro : à corriger dans Réglages
            return Step("error", text, "corrige le réglage du son", "error")
        return Step("warn", text, "relance le son", "stopped")
    if getattr(audio, "default_is_cable", False) is True:
        # tout le son du PC part dans le micro (et le joueur n'entend plus son jeu)
        # (vu au lancement du son : après le changement dans Windows, il faut le relancer)
        return Step("warn", "Windows envoie tout le son de ton PC dans le faux micro : tes "
                            "coéquipiers entendent ton jeu, et toi, tu ne l'entends plus. "
                            f"Choisis ton casque comme sortie de Windows : {SOUND_SETTINGS} → "
                            "Sortie. Puis clique sur « Relancer le son ».",
                    "choisis ton casque dans Windows", "default_cable")
    if getattr(audio, "mic", None) is not None:
        return Step("ok", "Prêt : les sons et ta voix passent par le faux micro.", "", "ok")
    if cfg.get("mic_passthrough", True):
        # (« Relancer le son » relit la liste des appareils : un micro branché après le
        # lancement de l'appli est trouvé, sauf pendant un enregistrement)
        return Step("warn", "Les sons passent, mais pas ta voix : ton micro n'est pas trouvé. "
                            "Branche-le, puis clique sur « Relancer le son ».",
                    "fais passer ta voix", "novoice")
    return Step("ok", "Prêt : les sons passent par le faux micro. Ta voix n'y est pas renvoyée "
                      "(c'est ton réglage).", "", "ok")


def sounds_step(counts: Counts, nation: str | None, syncing: bool = False) -> Step:
    """Étape 2 : y a-t-il un son à jouer pour la nation en cours ?

    ``syncing`` : les voix toutes prêtes sont en train d'arriver (``app.syncing``). Sans aucun
    son, on dit d'attendre (pas « ajoute des sons » : elles arrivent toutes seules)."""
    name = nation_label(nation) if nation else ""
    if counts.total == 0 and syncing:
        return Step("info", SYNCING_TEXT + ("" if nation else SYNCING_FLAG_HINT), "", "syncing")
    if counts.total == 0:
        return Step("error", "Tu n'as encore aucun son. Récupère les voix toutes prêtes, "
                             "enregistre la tienne, ou ajoute des bruitages de char.",
                    "ajoute des sons", "none")
    if counts.ready == 0:
        return Step("warn", f"Tu as {plural(counts.total)}, mais aucun n'est prêt pour le "
                            "rechargement (désactivé, illisible, ou rangé ailleurs). Regarde "
                            "dans « Mes sons ».", "ajoute des sons", "none")
    # (« France : 2 sons » plutôt que « 2 sons pour France » : pas d'article à accorder)
    if nation and counts.own:
        return Step("ok", f"{name} : {plural(counts.own)}. Un des sons part à chaque tir."
                    if counts.own > 1 else f"{name} : 1 son. Il part à chaque tir.", "", "ok")
    if nation and counts.common:
        mine = ("ton son" if counts.common == 1 else f"tes {plural(counts.common)}")
        return Step("ok", f"{name} : aucun son. L'appli joue {mine} de « Toutes les nations ».",
                    "", "ok")
    if nation:
        others = ("le tien est rangé dans une autre nation" if counts.ready == 1
                  else "les tiens sont rangés dans d'autres nations")
        return Step("warn", f"{name} : aucun son ({others}). Enregistre ta voix, ou ajoute des "
                            "bruitages.", "ajoute des sons pour ta nation", "nation")
    if counts.common:
        extra = counts.ready - counts.common
        more = (f" Tes {plural(extra, 'autre')} sons sont rangés par nation : choisis ton drapeau "
                "pour les entendre.") if extra > 1 else (
            " Ton autre son est rangé par nation : choisis ton drapeau pour l'entendre."
            if extra == 1 else "")
        return Step("ok", f"{plural(counts.common)} pour toutes les nations.{more}", "", "ok")
    if counts.ready == 1:
        return Step("warn", "Ton son est rangé dans une nation, et l'appli ne connaît pas encore "
                            "la tienne. Choisis ton drapeau, juste en dessous.", "", "unknown")
    return Step("warn", f"Tu as {plural(counts.ready)}, mais ils sont rangés par nation et "
                        "l'appli ne connaît pas encore la tienne. Choisis ton drapeau, juste "
                        "en dessous.", "", "unknown")


def nation_step(mode: str, nation: str | None, counts: Counts, next_key: str = "",
                source: str = "", cloud: bool = False) -> Step:
    """Étape 3 : la nation (Auto ou choisie à la main).

    ``source`` : d'où vient la nation (``engine.nation_source``). En Auto, tant que le jeu n'a
    rien dit, le moteur peut garder la dernière nation sûre (``engine.LAST_TIME``, « la dernière
    fois ») : on le dit, ce n'est pas une nation « trouvée ». ``cloud`` : l'appli a vu GeForce
    Now devant et le jeu ne lui a jamais répondu (``engine.gfn_without_api``) : elle ne
    trouvera pas la nation.
    """
    if mode == "manual" and nation:
        key = f" (ou appuie sur {key_label(next_key)})" if next_key else ""
        return Step("ok", f"Choisie par toi : {nation_label(nation)}. Si tu changes de nation "
                          f"en jeu, change de drapeau ici{key}.", "", "manual")
    last = bool(nation) and "dernière" in (source or "").lower()
    if last and cloud:  # GeForce Now : la nation de la dernière fois ne changera jamais seule
        return Step("warn", "Tu joues avec GeForce Now : l'appli ne peut pas voir ta nation. "
                            f"Elle joue tes sons de {nation_label(nation)} (ta dernière nation). "
                            "Si ce n'est pas la bonne, clique sur ton drapeau.",
                    "choisis ton drapeau", "cloud")
    if last:
        return Step("info", f"Auto : pas encore trouvée. En attendant, l'appli joue tes sons de "
                            f"{nation_label(nation)} (ta dernière nation). Si ce n'est pas la "
                            "bonne, clique sur ton drapeau.", "", "last")
    if nation:
        return Step("ok", f"Trouvée toute seule : {nation_label(nation)}. Pour la choisir "
                          "toi-même, clique sur un drapeau.", "", "found")
    if cloud:
        return Step("warn", "Tu joues avec GeForce Now : l'appli ne peut pas voir ta nation. "
                            "Clique sur ton drapeau.", "choisis ton drapeau", "cloud")
    text = ("Auto : l'appli trouve ta nation toute seule si le jeu est sur ce PC. Avec GeForce "
            "Now, clique sur ton drapeau.")
    if counts.ready and not counts.common:  # des sons, mais aucun jouable sans connaître la nation
        return Step("warn", text, "choisis ton drapeau", "unknown")
    return Step("info", text, "", "unknown")


def battle_line(in_battle: bool, reason: str, detect: str = "auto") -> tuple[str, str, str]:
    """(pastille, titre, précision) de la ligne « En bataille : oui / non ».

    ``reason`` : ``engine.battle_reason``. Le moteur ne fait partir aucun son quand le jeu n'est
    pas devant (``engine.NOT_IN_FRONT``), ni en avion (``engine.IN_PLANE``), même si « Jouer
    seulement en bataille » est décoché.
    """
    reason = (reason or "").lower()
    if "avion" in reason:  # (même case décochée : pas de son de char en avion)
        return ("off", "En bataille : non (tu es en avion ou en hélicoptère)",
                "Pas de son de char en avion : les sons attendent ton char.")
    if detect == "off" or "désactivée" in reason:
        # (quand il regarde l'appli, le jeu n'est jamais devant : pas de « non » ici)
        return ("info", "En bataille : pas vérifié",
                "Le son part à chaque tir dès que le jeu est devant, même au hangar. C'est ton "
                "réglage.")
    if "non vérifié" in reason:
        return "info", "En bataille : impossible à vérifier ici", (
            "Les sons partent partout, même au hangar.")
    if in_battle:
        return "ok", "En bataille : oui", ""
    if "premier plan" in reason:
        why = " (le jeu n'est pas la fenêtre active)"
    elif "souris visible" in reason:
        why = " (hangar ou menu)"
    elif "api" in reason:
        why = " (tu n'es pas dans un véhicule)"
    else:
        why = ""
    return "off", f"En bataille : non{why}", "Les sons attendent la bataille."


def trigger_works(cfg: Any) -> bool:
    """Quelque chose peut-il lancer le son de rechargement ? (touche de tir, ou modèle d'image
    allumé pour la détection à l'écran)"""
    from wt_soundboard.ui.app import screen_reload_ready

    mode = cfg.get("reload_mode", "fire_key")
    key = bool(str(cfg.get("fire_key", "") or "").strip())
    return ((mode in ("fire_key", "both") and key)
            or (mode in ("screen", "both") and screen_reload_ready(cfg)))


def trigger_text(cfg: Any) -> str:
    """Comment un son part, en une phrase (sous le titre de la carte « En jeu »)."""
    hotkeys = cfg.get("hotkeys", {})
    hotkeys = hotkeys if isinstance(hotkeys, dict) else {}
    key = str(cfg.get("fire_key", "") or "").strip()
    fire = key_label(key)
    mode = cfg.get("reload_mode", "fire_key")
    if mode in ("screen", "both"):
        from wt_soundboard.ui.app import screen_reload_ready

        if not screen_reload_ready(cfg):  # sans modèle d'image, l'écran ne lance aucun son
            mode = "fire_key" if mode == "both" else "none"
    if mode == "none":
        how = NO_TEMPLATE_TEXT
    elif mode == "screen":
        how = "Un son part quand l'appli voit le rechargement à l'écran."
    elif mode == "both":
        how = (f"Un son part quand tu tires ({fire}), ou quand l'appli voit le rechargement à "
               "l'écran." if key else "Un son part quand l'appli voit le rechargement à "
                                      "l'écran (aucune touche de tir choisie).")
    elif key:
        how = f"Un son part tout seul quand tu tires ({fire})."
    else:  # sans touche de tir, rien ne part quand il tire : ne pas promettre le contraire
        how = ("Aucune touche de tir : aucun son ne part quand tu tires. Choisis-la dans "
               "Réglages, onglet « Déclenchement ».")
    keys = [f"{key_label(hotkeys[name])} : {what}"
            for name, what in (("play", "jouer un son"), ("toggle", "pause"))
            if hotkeys.get(name)]
    return how + (" " + " · ".join(keys) + "." if keys else "")


def last_text(last: Any) -> str:
    """« Dernier son : … » d'après ``engine.last_played``."""
    if last is None:
        return "Dernier son : aucun pour l'instant."
    path = getattr(last, "path", None)
    name = f"« {Path(path).stem} »" if path else "le bip de test"
    nation = getattr(last, "nation", None)
    if getattr(last, "event", "") == "pad":
        where = " (bouton)"
    elif nation:
        where = f" ({nation_label(nation)})"
    else:
        where = ""
    try:
        when = time.strftime("%H:%M:%S", time.localtime(float(getattr(last, "time", 0.0))))
    except (TypeError, ValueError, OverflowError, OSError):
        when = ""
    return f"Dernier son : {name}{where}" + (f", à {when}." if when else ".")


def session_text(last: Any, total: int) -> str:
    """Dernier son joué + compteur de la session, en une ligne."""
    if last is None and total <= 0:
        return "Aucun son joué depuis le lancement."
    count = f"{plural(total)} joué{'s' if total > 1 else ''} depuis le lancement."
    return f"{last_text(last)} {count}" if last is not None else count


def refusal_text(refusal: Any, last: Any = None, now: float | None = None) -> str:
    """« Dernier tir entendu à 21:03:12 : pas de son, … » d'après ``engine.last_refusal``.

    ``engine.last_refusal`` vaut ``(heure, raison)`` : l'heure (``time.time()``) du dernier VRAI
    tir refusé (pas en bataille, en pause…) et la raison lue au moment du clic, en quelques mots
    qui se lisent après « pas de son, » (« le jeu n'était pas au premier plan »). Rien à dire si
    un son est parti depuis, ou si le refus est vieux : la ligne « En bataille » dit l'état du
    moment, celle-ci dit ce qui s'est passé pendant qu'il jouait.
    """
    try:
        when, reason = refusal
        when = float(when)
        reason = str(reason or "").strip().rstrip(".").strip()
    except (TypeError, ValueError):
        return ""
    if not reason or when != when:  # (NaN)
        return ""
    now = time.time() if now is None else now
    if now - when > REFUSAL_FRESH:
        return ""
    try:
        if last is not None and float(getattr(last, "time", 0.0)) >= when:
            return ""  # un son est parti depuis (en jeu ou par « Tester »)
    except (TypeError, ValueError):
        pass
    if reason[:1].isupper() and not reason[1:2].isupper():  # « Le jeu… » -> « le jeu… »
        reason = reason[0].lower() + reason[1:]
    try:
        stamp = time.strftime("%H:%M:%S", time.localtime(when))
    except (ValueError, OverflowError, OSError):
        return ""
    return f"Dernier tir entendu à {stamp} : pas de son, {reason}."


def monitor_reason(audio: Any, cfg: Any) -> str:
    """Pourquoi le joueur ne s'entend pas dans son casque, alors que le faux micro marche.

    Se lit après « Tu ne l'entends pas toi-même : ». À partager avec le bouton « Tester » de
    Réglages (même question, même réponse).
    """
    if not cfg.get("monitor_enabled", True):
        return "« M'entendre dans le casque » est éteint dans Réglages, onglet « Audio »."
    problems = getattr(audio, "part_problems", None)
    missing = getattr(audio_mod, "MONITOR_MISSING_TEXT", None)
    if isinstance(problems, list) and missing and missing in problems:
        return "ton casque ne s'ouvre pas. Rebranche-le, puis clique sur « Relancer le son »."
    if getattr(audio, "default_is_cable", False) is True:
        return ("Windows envoie le son de ton PC dans le faux micro. Choisis ton casque comme "
                f"sortie de Windows : {SOUND_SETTINGS} → Sortie. Puis clique sur « Relancer le "
                "son ».")
    return "ton casque n'est pas trouvé. Regarde Réglages, onglet « Audio »."


def headline(steps: list[Step], paused: bool) -> str:
    """La phrase du haut de la page : ce qu'il reste à faire, ou « tout est prêt »."""
    todos = [(number, step.todo) for number, step in enumerate(steps, 1) if step.todo]
    if not todos:
        if any(step.mode == "syncing" for step in steps):
            return SYNCING_HEADLINE
        if paused:
            return ("En pause : aucun son ne part tout seul. Clique sur « ▶ Reprendre », en haut "
                    "à droite.")
        # (le dernier réglage, dans le jeu ou Discord, l'appli ne peut pas le voir : le rappeler)
        return ("Tout est prêt. Vérifie juste que ton jeu ou Discord a « CABLE Output » comme "
                "micro, puis tire en bataille.")
    number, todo = todos[0]
    if len(todos) == 1:
        return f"Il reste une chose à faire, à l'étape {number} : {todo}."
    return f"Il reste {len(todos)} choses à faire. Commence par l'étape {number} : {todo}."


# ---------------------------------------------------------------- petits widgets de la page
class Flow(ttk.Frame):
    """Rangée de boutons qui passent à la ligne quand la place manque (carte étroite).

    Les boutons sont créés avec ce cadre comme parent, puis ``show(b1, b2…)`` dit lesquels
    montrer, dans l'ordre. À placer avec ``pack(fill="x")``.
    """

    def __init__(self, parent: tk.Misc, *, gap: int = 8):
        super().__init__(parent)
        self._gap = px(gap)
        self._items: list[tk.Misc] = []
        self._rows: tuple = ()
        self.bind("<Configure>", self._on_configure, add="+")

    def show(self, *items: tk.Misc | None) -> None:
        wanted = [item for item in items if item is not None]
        if wanted != self._items:
            for item in self._items:
                if item not in wanted:
                    item.grid_remove()
            self._items = wanted
            self._rows = ()
        self._arrange(self.winfo_width())

    @property
    def empty(self) -> bool:
        return not self._items

    def _on_configure(self, event: tk.Event) -> None:
        if event.widget is self:
            self._arrange(event.width)

    def _arrange(self, width: int) -> None:
        if width <= 1:  # pas encore à l'écran : la vraie largeur arrive au premier affichage
            width = 10 ** 6
        rows: list[list[tk.Misc]] = [[]]
        used = 0
        for item in self._items:
            need = item.winfo_reqwidth()
            if rows[-1] and used + need > width:
                rows.append([])
                used = 0
            rows[-1].append(item)
            used += need + self._gap
        layout = tuple(tuple(row) for row in rows)
        if layout == self._rows:
            return
        self._rows = layout
        stacked = all(len(row) == 1 for row in rows) and len(rows) > 1
        for r, row in enumerate(rows):
            for c, item in enumerate(row):
                # empilés : même largeur pour tous (plus net qu'un escalier de boutons)
                item.grid(row=r, column=c, sticky="ew" if stacked else "w",
                          padx=(0, 0 if c == len(row) - 1 else self._gap),
                          pady=(0 if r == 0 else self._gap, 0))


# ---------------------------------------------------------------- la page
class HomePage(Page):
    key = "home"
    title = "Accueil"
    icon = "⌂"
    # (pas « tes coéquipiers les entendent » : dans War Thunder, seule ton escouade t'entend)
    subtitle = "Ce qu'il faut pour que tes sons partent dans ton micro."

    # ================================================================ construction
    def build(self) -> None:
        app = self.app
        self._counts = Counts()
        self._counted_at = 0.0
        self._count_stale = True
        self._shown: tuple = ()
        self._pack_busy = False
        self._test_busy = False
        self._retry_asked = False
        self._retry_timer: str | None = None
        self._log_open = False
        self._log_stale = True
        self._log_last_text = ""
        self._install_dialog: widgets.Dialog | None = None
        self.steps: dict[str, Step] = {}
        # la phrase du haut dit ce qu'il reste à faire : elle doit se lire, pas rester en gris
        self.subtitle_label.configure(style="TLabel")

        # rangée du haut : la carte des sons est un peu plus large (ses deux boutons côte à côte)
        row = ttk.Frame(self.body)
        row.pack(fill="x")
        columns: list[ttk.Frame] = []
        for index, weight in enumerate((9, 10)):
            row.columnconfigure(index, weight=weight, uniform="haut")
            column = ttk.Frame(row)
            column.grid(row=0, column=index, sticky="nsew",
                        padx=(0, px(7)) if index == 0 else (px(7), 0))
            columns.append(column)
        left, right = columns

        # --- 1. faux micro
        card = self.mic_card = self.card("1. Faux micro", parent=left)
        card.pack_configure(fill="both", expand=True, pady=(0, px(CARD_GAP)))
        self.audio_settings_button = ttk.Button(card.actions, text="Réglages du son  →",
                                                style="Link.TButton",
                                                command=lambda: self._go("settings", "audio"))
        self.audio_settings_button.pack(side="left")
        self.mic_text = WrapLabel(card.body, text="")
        self.mic_text.pack(fill="x")
        self.cable_link = ttk.Button(card.body, text=CABLE_LINK_TEXT + "  →",
                                     style="Link.TButton", command=self.explain_cable)
        widgets.Tooltip(self.cable_link, CABLE_HINT)
        self.mic_buttons = Flow(card.body)
        self.install_button = ttk.Button(self.mic_buttons, text="Installer VB-Cable",
                                         command=self.install_vbcable)
        self.retry_button = ttk.Button(self.mic_buttons, text=RESTART_TEXT,
                                       command=self.retry_audio)
        self.windows_sound_button = ttk.Button(self.mic_buttons, text="Ouvrir le son de Windows",
                                               command=self.open_windows_sound)
        self.settings_button = ttk.Button(self.mic_buttons, text=SETTINGS_TEXT,
                                          command=lambda: self._go("settings", "audio"))
        widgets.Tooltip(self.settings_button, "Ouvre Réglages, onglet Audio : choisis le faux "
                                              "micro, ton casque et ton vrai micro.")
        widgets.Tooltip(self.install_button, "Le faux micro est un petit programme gratuit. "
                                             "Je t'explique comment l'installer.")
        widgets.Tooltip(self.retry_button, "Cherche à nouveau le faux micro et relance le son.")
        widgets.Tooltip(self.windows_sound_button, "Ouvre les réglages du son de Windows : "
                                                   "choisis ton casque dans « Sortie ».")

        # --- 2. sons
        card = self.sounds_card = self.card("2. Tes sons", parent=right)
        card.pack_configure(fill="both", expand=True, pady=(0, px(CARD_GAP)))
        self.sounds_link = ttk.Button(card.actions, text="Voir mes sons  →",
                                      style="Link.TButton", command=lambda: self._go("sounds"))
        self.sounds_link.pack(side="left")
        # pas encore de son : à la place du lien (rien à voir), les voix toutes prêtes. En haut
        # de la carte : un troisième gros bouton passerait à la ligne et grandirait la carte.
        self.voices_button = ttk.Button(card.actions, text=VOICES_TEXT, style="Link.TButton",
                                        command=self.fetch_voices)
        self.sounds_text = WrapLabel(card.body, text="")
        self.sounds_text.pack(fill="x")
        self.sound_buttons = Flow(card.body)
        self.sound_buttons.pack(fill="x", pady=(px(10), 0))
        # (symboles du plan de base d'Unicode : un emoji comme 🎙 fait parcourir à Tk toutes
        # les polices du PC au premier affichage, ce qui ralentit le lancement)
        self.record_button = ttk.Button(self.sound_buttons, text="● Enregistrer ma voix",
                                        command=self.record_voice)
        self.pack_button = ttk.Button(self.sound_buttons, text="➕ Ajouter des bruitages",
                                      command=self.add_default_pack)
        self.sound_buttons.show(self.record_button, self.pack_button)
        widgets.Tooltip(self.voices_button, "Télécharge les voix toutes prêtes de l'appli "
                                            "(gratuit, il faut Internet).")
        widgets.Tooltip(self.record_button, "Tu parles dans ton micro, l'appli garde ta phrase.")
        widgets.Tooltip(self.pack_button, lambda: self._pack_tip())

        # --- 3. nation : les drapeaux sur une seule ligne si la place le permet, sinon sur deux
        card = self.nation_card = self.card("3. Ta nation")
        card.pack_configure(pady=(0, px(CARD_GAP)))
        self.nation_text = WrapLabel(card.body, text="")
        self.nation_text.pack(fill="x")
        value = self._picker_value()
        self.picker_line = widgets.NationPicker(card.body, value=value, command=self.pick_nation,
                                                columns=len(NATIONS) + 1, flag=(42, 28))
        self.picker_grid = widgets.NationPicker(card.body, value=value, command=self.pick_nation,
                                                flag=(45, 30))
        self.picker = self.picker_grid  # celui qui est affiché
        self.picker.pack(fill="x", pady=(px(8), 0))
        card.body.bind("<Configure>", self._fit_picker, add="+")

        # --- 4. en jeu
        card = self.play_card = self.card("4. En jeu", subtitle=trigger_text(app.cfg))
        card.pack_configure(pady=(0, px(CARD_GAP)))
        self.trouble_link = ttk.Button(card.actions, text="Ça ne marche pas ?  →",
                                       style="Link.TButton",
                                       command=lambda: self._open_help("problems"))
        self.trouble_link.pack(side="left")
        # un seul bouton : « Tester un son », qui devient « Couper le son » pendant qu'un son joue
        self.test_button = ttk.Button(card.body, text=TEST_TEXT, width=15, command=self.test_or_stop)
        self.test_button.pack(side="right", padx=(px(16), 0))
        widgets.Tooltip(self.test_button, lambda: (
            "Arrête tout de suite le son qui joue." if self._playing() else
            "Joue un son de ta nation tout de suite, comme si tu venais de tirer."))
        info = ttk.Frame(card.body)
        info.pack(side="left", fill="x", expand=True)
        row = ttk.Frame(info)
        row.pack(fill="x")
        self.battle_dot = widgets.StatusDot(row, "off", "En bataille : …", strong=True)
        self.battle_dot.pack(side="left", anchor="n")
        self.battle_detail = WrapLabel(row, text="", style="Muted.TLabel")
        self.battle_detail.pack(side="left", fill="x", expand=True, padx=(px(10), 0))
        self.last_label = WrapLabel(info, text=session_text(None, 0))  # dernier son + compteur
        self.last_label.pack(fill="x", pady=(px(6), 0))
        # dernier vrai tir sans son, et pourquoi (montré seulement s'il y en a un, récent)
        self.refusal_label = WrapLabel(info, text="", style="Warn.TLabel")

        # --- journal d'activité (replié au départ)
        row = self.log_row = ttk.Frame(self.body)
        row.pack(fill="x")
        self.log_toggle = ttk.Button(row, text="Afficher le journal d'activité",
                                     style="Link.TButton", command=self.toggle_log)
        self.log_toggle.pack(side="left")
        self.log_last = ttk.Label(row, text="", style="Small.TLabel", anchor="e")
        self.log_last.pack(side="left", fill="x", expand=True, padx=(px(16), 0))
        self.log_last.bind("<Configure>", lambda _e: self._fit_log_last(), add="+")
        card = self.log_card = self.card(
            "Journal d'activité", pack=False,
            subtitle="Ce que fait l'appli, ligne par ligne. Si quelqu'un t'aide, copie-le et "
                     "envoie-le-lui.")
        ttk.Button(card.actions, text="Copier le journal", style="Small.TButton",
                   command=self.copy_log).pack(side="left")
        box = ttk.Frame(card.body)
        box.pack(fill="x")
        self.log_view = tk.Text(box, height=9, wrap="word", state="disabled", relief="flat",
                                borderwidth=0, highlightthickness=0, padx=px(10), pady=px(8),
                                font=theme.font("small"), cursor="arrow", takefocus=0)
        bar = ttk.Scrollbar(box, orient="vertical", command=self.log_view.yview)
        self.log_view.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        self.log_view.pack(side="left", fill="both", expand=True)
        self.log_view.bind("<<ThemeChanged>>", lambda _e: self._paint_log(), add="+")
        self._paint_log()
        self.refresh(force=True, recount=False)

    # ================================================================ rendez-vous du socle
    def on_show(self) -> None:
        self.refresh(force=True, recount=True)
        if self._log_open and self._log_stale:
            self._fill_log()
        self._fit_log_last()

    def on_tick(self) -> None:
        recount = self._count_stale or time.monotonic() - self._counted_at > RECOUNT_EVERY
        if recount and not self._count_stale and self._minimized():
            recount = False  # fenêtre réduite : personne ne regarde, on ne relit pas les dossiers
        self.refresh(recount=recount)

    def on_event(self, kind: str, payload: Any) -> None:
        if kind == "log":
            self._on_log()
        elif kind == "config" and payload == "theme":
            # (le journal replié n'est pas à l'écran : il ne reçoit pas <<ThemeChanged>>)
            self._paint_log()
            if self.visible:
                self.refresh()
        elif kind in ("library", "nation"):
            self._mark_stale()
            if self.visible:
                self.refresh(recount=True)
        elif kind == "audio":
            if self.visible:
                self.refresh(force=True)
            if self._retry_asked:
                self._end_retry()
                self._after_retry()
        elif kind in ("config", "fx", "audio_problem", "audio_recovery", "played", "sync"):
            if self.visible:
                self.refresh()

    # ================================================================ état affiché
    def _picker_value(self) -> str:
        app = self.app
        if app.nation_mode() == "manual":
            nation = app.cfg.get("manual_nation")
            return nation if nation in NATIONS else "auto"
        return "auto"

    def _fit_picker(self, event: tk.Event) -> None:
        """Les drapeaux tiennent-ils sur une seule ligne ? (sinon : la grille sur deux lignes)"""
        if event.widget is not self.nation_card.body or event.width <= 1:
            return
        wanted = (self.picker_line if event.width >= self.picker_line.winfo_reqwidth()
                  else self.picker_grid)
        if wanted is not self.picker:
            self.picker.pack_forget()
            self.picker = wanted
            wanted.pack(fill="x", pady=(px(8), 0))

    def _mark_stale(self) -> None:
        """Les sons ont changé : recompter. (Le socle a recompté juste AVANT de prévenir les
        pages, dans le même fil : son comptage partagé est déjà le bon.)"""
        self._count_stale = True

    def _minimized(self) -> bool:
        try:
            return str(self.app.state()) == "iconic"
        except tk.TclError:
            return False

    def _shared_counts(self) -> tuple[dict, dict] | None:
        """Le comptage du socle : ``app.sound_counts(enabled_only=…)``.

        Le socle compte déjà les sons toutes les 4 s (bandeau) et juste avant de prévenir les
        pages d'un changement (« library », « nation ») ; il garde ce comptage jusqu'au suivant.
        Le relire évite de parcourir tous les dossiers de sons une deuxième fois dans le fil de
        l'interface. ``None`` : pas de comptage partagé (on compte soi-même).
        """
        counts = getattr(self.app, "sound_counts", None)
        if not callable(counts):
            return None
        ready, every = counts(enabled_only=True), counts()
        if isinstance(ready, dict) and isinstance(every, dict):
            return ready, every
        return None

    def _recount(self) -> None:
        self._counted_at = time.monotonic()
        self._count_stale = False
        try:
            shared = self._shared_counts()
            self._counts = (count_sounds(None, self.app.engine.nation, *shared) if shared
                            else count_sounds(self.app.engine.library, self.app.engine.nation))
        except Exception:  # noqa: BLE001 - dossier illisible un instant : on garde l'ancien compte
            log.debug("Comptage des sons impossible", exc_info=True)

    def _fx_ok(self) -> bool:
        if self.app.fx_ok is False:
            return False
        try:
            from wt_soundboard import fx

            return bool(fx.available())
        except Exception:  # noqa: BLE001
            return False

    def _playing(self) -> bool:
        """Un son est en train de jouer (dans le faux micro ou dans le casque)."""
        try:
            return bool(self.app.engine.audio.busy)
        except Exception:  # noqa: BLE001 - son en cours de redémarrage
            return False

    def _cloud(self) -> bool:
        """GeForce Now vu devant, et le jeu ne répond jamais : la nation ne viendra pas seule."""
        try:
            return getattr(self.app.engine, "gfn_without_api", False) is True
        except Exception:  # noqa: BLE001 - simple indication
            return False

    def _snapshot(self) -> tuple:
        """Tout ce dont l'affichage dépend (peu coûteux : comparé à chaque tour)."""
        app = self.app
        engine, cfg = app.engine, app.cfg
        audio = engine.audio
        hotkeys = cfg.get("hotkeys", {})
        hotkeys = hotkeys if isinstance(hotkeys, dict) else {}
        problems = getattr(audio, "part_problems", None)
        refusal = getattr(engine, "last_refusal", None)
        return (
            str(getattr(audio, "error", None) or ""), getattr(audio, "cable", None) is not None,
            getattr(audio, "mic", None) is not None, getattr(audio, "monitor", None) is not None,
            tuple(problems) if isinstance(problems, list) else (),
            getattr(audio, "default_is_cable", False) is True,
            bool(cfg.get("mic_passthrough", True)), str(cfg.get("output_device", "")),
            tuple(app.audio_problem), bool(getattr(app, "audio_recovering", False)),
            engine.nation, app.nation_mode(), cfg.get("manual_nation"),
            str(getattr(engine, "nation_source", "") or ""),
            self._cloud(),
            bool(engine.in_battle), str(getattr(engine, "battle_reason", "")),
            str(cfg.get("battle_detect", "auto")), bool(cfg.get("enabled", True)),
            int(engine.stats.get("total", 0)), engine.last_played,
            refusal if isinstance(refusal, tuple) else None, int(time.time() // 60),
            cfg.get("reload_mode"), cfg.get("fire_key"), self._screen_ready(),
            tuple(hotkeys.get(name, "") for name in ("play", "toggle", "next_nation")),
            bool(getattr(app, "syncing", False)), bool(str(cfg.get("github_repo", "")).strip()),
            self._counts, self._fx_ok(), self._pack_busy, self._test_busy, self._playing(),
            self._retry_asked, theme.name)

    def _screen_ready(self) -> bool:
        """Un modèle d'image de rechargement est allumé (sinon l'écran ne lance rien)."""
        from wt_soundboard.ui.app import screen_reload_ready

        return screen_reload_ready(self.app.cfg)

    def refresh(self, force: bool = False, recount: bool = False) -> None:
        """Remet la page d'accord avec l'appli (ne touche aux widgets que si quelque chose change)."""
        if recount:
            self._recount()
        snapshot = self._snapshot()
        if snapshot == self._shown and not force:
            return
        self._shown = snapshot
        self._render()

    def _render(self) -> None:
        app = self.app
        engine, cfg = app.engine, app.cfg
        audio = engine.audio
        hotkeys = cfg.get("hotkeys", {})
        hotkeys = hotkeys if isinstance(hotkeys, dict) else {}
        paused = not cfg.get("enabled", True)
        nation = engine.nation if engine.nation in NATIONS else None
        counts = self._counts

        recovering = bool(getattr(app, "audio_recovering", False))
        mic = mic_step(audio, cfg, app.audio_problem, recovering)
        syncing = bool(getattr(app, "syncing", False))
        sounds = sounds_step(counts, nation, syncing)
        where = nation_step(app.nation_mode(), nation, counts, str(hotkeys.get("next_nation", "")),
                            str(getattr(engine, "nation_source", "") or ""),
                            self._cloud())
        self.steps = {"mic": mic, "sounds": sounds, "nation": where}
        self.set_subtitle(headline([mic, sounds, where], paused))

        # --- 1. faux micro
        self.mic_card.set_status(mic.kind)
        self.mic_text.configure(text=mic.text)
        # le faux micro est là : où le choisir dans le jeu (pas avant : il faut l'installer)
        if getattr(audio, "cable", None) is not None:
            if not self.cable_link.winfo_manager():
                self.cable_link.pack(anchor="w", pady=(px(2), 0), after=self.mic_text)
        elif self.cable_link.winfo_manager():
            self.cable_link.pack_forget()
        # (grisé pendant une relance : deux relances en même temps laisseraient des sons ouverts)
        self.retry_button.configure(state="disabled" if self._retry_asked else "normal")
        if mic.mode == "missing":
            self.mic_buttons.show(self.install_button, self.retry_button)
        elif mic.mode == "error":
            self.mic_buttons.show(self.settings_button, self.retry_button)
        elif mic.mode in ("nocard", "stopped", "novoice"):
            self.mic_buttons.show(self.retry_button)
        elif mic.mode == "default_cable":  # (puis relancer : c'est vu au lancement du son)
            self.mic_buttons.show(self.windows_sound_button, self.retry_button)
        else:
            self.mic_buttons.show()
        # le lien « Réglages du son » ferait doublon avec le gros bouton
        link = self.audio_settings_button
        if mic.mode == "error" and link.winfo_manager():
            link.pack_forget()
        elif mic.mode != "error" and not link.winfo_manager():
            link.pack(side="left")
        if self.mic_buttons.empty and self.mic_buttons.winfo_manager():
            self.mic_buttons.pack_forget()  # (un cadre vidé garderait sa hauteur)
        elif not self.mic_buttons.empty and not self.mic_buttons.winfo_manager():
            self.mic_buttons.pack(fill="x", pady=(px(10), 0))

        # --- 2. sons
        self.sounds_card.set_status(sounds.kind)
        # (pendant la fabrication le bouton garde son texte : la rangée de boutons ne bouge pas)
        self.sounds_text.configure(text=PACK_BUSY_TEXT if self._pack_busy else sounds.text)
        fx_ok = self._fx_ok()
        self.pack_button.configure(state="disabled" if self._pack_busy or not fx_ok else "normal")
        # pas encore de son : les voix toutes prêtes d'abord (s'il y a une adresse où les prendre)
        voices = (sounds.mode in ("none", "syncing") and counts.total == 0
                  and bool(str(cfg.get("github_repo", "")).strip()))
        self.voices_button.configure(state="disabled" if syncing else "normal",
                                     text=VOICES_TEXT + "…" if syncing else VOICES_TEXT)
        shown_link, hidden_link = ((self.voices_button, self.sounds_link) if voices
                                   else (self.sounds_link, self.voices_button))
        if hidden_link.winfo_manager():
            hidden_link.pack_forget()
        if not shown_link.winfo_manager():
            shown_link.pack(side="left")

        # --- 3. nation
        self.nation_card.set_status(where.kind)
        self.nation_text.configure(text=where.text)
        for picker in (self.picker_line, self.picker_grid):
            picker.set(self._picker_value())

        # --- 4. en jeu
        blocked = (mic.kind == "error"
                   or sounds.mode in ("none", "nation", "unknown", "syncing"))
        kind, text, detail = battle_line(bool(engine.in_battle),
                                         str(getattr(engine, "battle_reason", "")),
                                         str(cfg.get("battle_detect", "auto")))
        self.battle_dot.set(kind, text)
        self.battle_detail.configure(text=detail)
        self.play_card.set_status("pause" if paused else "warn" if not trigger_works(cfg) else
                                  "off" if blocked else "ok" if kind == "ok" else "info")
        self.play_card.set_subtitle("En pause : les sons automatiques sont arrêtés. Le bouton "
                                    "de test marche quand même." if paused else trigger_text(cfg))
        self.last_label.configure(
            text=session_text(engine.last_played, int(engine.stats.get("total", 0))))
        refused = refusal_text(getattr(engine, "last_refusal", None), engine.last_played)
        self.refusal_label.configure(text=refused)
        if refused and not self.refusal_label.winfo_manager():
            self.refusal_label.pack(fill="x", pady=(px(4), 0), after=self.last_label)
        elif not refused and self.refusal_label.winfo_manager():
            self.refusal_label.pack_forget()
        playing = self._playing()
        self.test_button.configure(text=STOP_TEXT if playing else TEST_TEXT,
                                   state="disabled" if self._test_busy else "normal")

        # --- le bouton à cliquer en premier est en couleur
        if mic.todo:
            first = {"missing": self.install_button, "error": self.settings_button,
                     "default_cable": self.windows_sound_button}.get(mic.mode, self.retry_button)
        elif sounds.todo:
            first = self.pack_button if fx_ok else self.record_button
        elif where.todo or sounds.mode == "syncing":
            first = None  # il faut cliquer sur un drapeau, ou attendre les voix
        else:
            first = None if playing else self.test_button
        for button in (self.install_button, self.retry_button, self.settings_button,
                       self.windows_sound_button, self.record_button, self.pack_button,
                       self.test_button):
            style = "Accent.TButton" if button is first else "TButton"
            if str(button.cget("style")) != style:
                button.configure(style=style)

    # ================================================================ actions
    def _fail(self, what: str, exc: BaseException) -> None:
        """Une action a planté : trace au journal, phrase en français à l'écran."""
        log.error("Accueil : %s", what, exc_info=exc)
        self.app.toast(self.app.error_text(exc), "error", 6000, action=(LOG_BUTTON, self.show_log))

    def _open_help(self, section: str) -> None:
        """Ouvre l'Aide sur une de ses cartes (« first », « problems »…)."""
        try:
            self.app.show_page("help")
            target = self.app.page("help")
            if hasattr(target, "show_section"):
                target.show_section(section)
        except Exception as exc:  # noqa: BLE001
            self._fail("ouverture de l'Aide", exc)

    def show_log(self) -> None:
        """Bouton « Voir le journal » des messages : l'Accueil, journal ouvert, tout en bas."""
        try:
            if self.app.current_page != self.key:
                self.app.show_page(self.key)
            if not self._log_open:
                self.toggle_log()  # (il descend tout seul jusqu'au journal)
            elif self.scroller is not None:
                self.after_idle(self._show_log_card)
        except Exception as exc:  # noqa: BLE001
            log.error("Accueil : ouverture du journal", exc_info=exc)

    def _go(self, page: str, tab: str = "") -> None:
        """Ouvre une page (et, pour Réglages, l'onglet voulu)."""
        try:
            self.app.show_page(page)
            target = self.app.page(page)
            if tab and hasattr(target, "show_tab"):
                target.show_tab(tab)
        except Exception as exc:  # noqa: BLE001
            self._fail(f"ouverture de la page {page}", exc)

    # --- étape 1
    def install_vbcable(self) -> None:
        """Ouvre la petite fenêtre qui explique l'installation du faux micro."""
        try:
            old = self._install_dialog
            if old is not None and not old.closed:
                old.lift()
                old.focus_set()
                return
            dlg = widgets.Dialog(self.app, "Installer le faux micro", modal=False)
            wrap = px(470)
            ttk.Label(dlg.body, wraplength=wrap, justify="left", text=widgets.fr(
                "Le faux micro s'appelle VB-Cable. C'est un petit programme gratuit : l'appli y "
                "envoie ta voix et tes sons, et le jeu l'écoute comme un vrai micro.")).pack(
                anchor="w")
            for number, text in enumerate(INSTALL_STEPS, 1):
                row = ttk.Frame(dlg.body)
                row.pack(fill="x", pady=(px(12) if number == 1 else px(8), 0))
                ttk.Label(row, text=str(number), style="Accent.TLabel", width=2).pack(
                    side="left", anchor="n")
                ttk.Label(row, text=widgets.fr(text), wraplength=wrap - px(26),
                          justify="left").pack(side="left", anchor="w")
            ttk.Label(dlg.body, wraplength=wrap, justify="left", style="Muted.TLabel",
                      text=widgets.fr("Ensuite : " + CABLE_HINT[0].lower() + CABLE_HINT[1:])).pack(
                anchor="w", pady=(px(14), 0))
            dlg.open_button = dlg.add_button(  # type: ignore[attr-defined]
                "Ouvrir la page de téléchargement", self.open_vbcable_page, style="Accent.TButton")
            dlg.add_button("Fermer", dlg.cancel)
            self._install_dialog = dlg
            dlg.show()
        except Exception as exc:  # noqa: BLE001
            self._fail("fenêtre d'installation du faux micro", exc)

    def open_vbcable_page(self) -> None:
        """Ouvre la page de VB-Cable dans le navigateur (hors du fil principal)."""
        def work() -> bool:
            import webbrowser

            return bool(webbrowser.open(VBCABLE_URL))

        def done(opened: bool) -> None:
            if opened:
                self.app.toast("La page de VB-Cable s'ouvre dans ton navigateur.", "info")
            else:
                self._browser_failed()

        def failed(exc: BaseException) -> None:
            log.warning("Navigateur impossible à ouvrir", exc_info=exc)
            self._browser_failed()

        try:
            self.app.run_bg(work, done, failed)
        except Exception as exc:  # noqa: BLE001
            self._fail("ouverture de la page de VB-Cable", exc)

    def _browser_failed(self) -> None:
        copied = False
        try:
            self.app.clipboard_clear()
            self.app.clipboard_append(VBCABLE_URL)
            copied = True
        except tk.TclError:
            pass
        self.app.log(f"Je n'ai pas pu ouvrir le navigateur. Adresse de VB-Cable : {VBCABLE_SHORT}")
        self.app.toast("Je n'arrive pas à ouvrir ton navigateur. "
                       + ("L'adresse est copiée : colle-la dans ton navigateur (Ctrl + V)."
                          if copied else f"Tape cette adresse dedans : {VBCABLE_SHORT}"),
                       "warn", 0)

    def explain_cable(self) -> None:
        """Lien « Où choisir « CABLE Output » ? » : l'Aide, carte « La première fois »."""
        self._open_help("first")

    def open_windows_sound(self) -> None:
        """Ouvre les réglages du son de Windows (sortie par défaut), hors du fil principal."""
        def work() -> bool:
            import os

            starter = getattr(os, "startfile", None)
            if starter is None:  # pas Windows
                return False
            starter("ms-settings:sound")
            return True

        def done(opened: bool) -> None:
            if not opened:
                self._windows_sound_failed()

        def failed(exc: BaseException) -> None:
            log.warning("Réglages du son de Windows impossibles à ouvrir", exc_info=exc)
            self._windows_sound_failed()

        try:
            self.app.run_bg(work, done, failed)
        except Exception as exc:  # noqa: BLE001
            self._fail("ouverture du son de Windows", exc)

    def _windows_sound_failed(self) -> None:
        self.app.toast("Je n'arrive pas à ouvrir le son de Windows. Fais-le à la main : "
                       f"{SOUND_SETTINGS} → Sortie, puis choisis ton casque.", "warn", 0)

    def retry_audio(self) -> None:
        """Cherche à nouveau le faux micro : relance le son (en arrière-plan, par le socle).

        Une seule relance à la fois : les clics suivants sont ignorés jusqu'à la réponse
        (événement « audio »), ou au plus ``RETRY_TIMEOUT_MS`` si elle ne vient jamais.
        """
        if self._retry_asked:
            return
        try:
            self._retry_asked = True
            self._retry_timer = self.after(RETRY_TIMEOUT_MS, self._retry_timeout)
            self.refresh(force=True)
            self.app.restart_audio()
        except Exception as exc:  # noqa: BLE001
            self._end_retry()
            self._fail("relance du son", exc)

    def _end_retry(self) -> None:
        self._retry_asked = False
        if self._retry_timer is not None:
            try:
                self.after_cancel(self._retry_timer)
            except tk.TclError:
                pass
            self._retry_timer = None
        if self.visible:
            self.refresh(force=True)

    def _retry_timeout(self) -> None:
        """La relance n'a jamais répondu (elle a planté : le socle l'a déjà dit) : on rend le bouton."""
        self._retry_timer = None
        if self._retry_asked:
            self._end_retry()

    def _after_retry(self) -> None:
        audio = self.app.engine.audio
        if not getattr(audio, "error", None) and getattr(audio, "cable", None) is None:
            # le socle vient de dire « Le son est relancé. » : vrai, mais trompeur ici
            host = getattr(self.app, "toasts", None)
            for toast in list(getattr(host, "toasts", [])):
                if getattr(toast, "kind", "") == "ok" and getattr(toast, "text", "") == RESTARTED_TEXT:
                    host.dismiss(toast)
            self.app.toast("Le faux micro est toujours introuvable. Si tu viens de l'installer, "
                           "redémarre le PC.", "warn", 6000)

    # --- étape 2
    def _target_folder(self) -> str:
        """Dossier où ranger les nouveaux sons : la nation en cours, sinon « toutes les nations ».

        En Auto, tant que la nation n'est pas trouvée, l'appli joue les sons « toutes nations » :
        c'est là qu'il faut ranger pour que le joueur entende tout de suite ce qu'il ajoute.
        """
        nation = self.app.engine.nation
        return nation if nation in NATIONS else COMMON

    def _pack_tip(self) -> str:
        if not self._fx_ok():
            return "Les bruitages ne peuvent pas être fabriqués sur ce PC."
        return ("Fabrique des bruits de char sans voix (culasse, canon…), rangés pour toutes "
                "les nations.")

    def fetch_voices(self) -> None:
        """Bouton « Récupérer les voix » : les voix toutes prêtes, par le socle (en arrière-plan)."""
        try:
            self.app.sync_sounds()
            self.refresh(force=True)
        except Exception as exc:  # noqa: BLE001
            self._fail("récupération des voix", exc)

    def record_voice(self) -> None:
        try:
            self.app.open_recorder(nation=self._target_folder(), event="reload")
        except Exception as exc:  # noqa: BLE001
            self._fail("fenêtre d'enregistrement", exc)

    def add_default_pack(self) -> None:
        """Fabrique les bruitages tout faits (en arrière-plan), puis recharge la bibliothèque."""
        if self._pack_busy:
            return
        app = self.app
        try:
            from wt_soundboard import fx

            if not self._fx_ok():
                app.toast("Les bruitages ne peuvent pas être fabriqués sur ce PC.", "warn", 6000)
                return
            # sans voix, ils vont à toutes les nations : toujours dans « toutes les nations »
            root = Path(app.engine.library.root) / COMMON
            whom = "toutes les nations"

            def work() -> tuple[int, int]:
                reload_made = fx.write_default_pack(root / "reload")
                ready_made = fx.write_default_pack(root / "ready", kinds=("pret",))
                return len(reload_made), len(ready_made)

            def done(result: tuple[int, int]) -> None:
                self._pack_busy = False
                reload_made, ready_made = result
                app.cfg["default_pack_done"] = True
                app.schedule_save()
                self._mark_stale()
                app.refresh_library()
                self.refresh(force=True, recount=True)
                if reload_made + ready_made == 0:
                    app.toast(f"Les bruitages sont déjà là, pour {whom}.", "info")
                    return
                parts = []
                if reload_made:
                    parts.append(f"{reload_made} pour le rechargement")
                if ready_made:
                    parts.append(f"{ready_made} pour « Canon prêt »")
                text = (f"{plural(reload_made + ready_made, 'bruitage')} "
                        f"ajouté{'s' if reload_made + ready_made > 1 else ''} pour {whom} "
                        f"({', '.join(parts)}).")
                app.log(text)
                if ready_made and not app.cfg.get("ready_enabled"):
                    app.toast(text + " Le son « Canon prêt » est coupé : allume-le dans "
                              "Réglages, onglet « Déclenchement ».", "ok", 9000,
                              action=("Ouvrir", lambda: self._go("settings", "trigger")))
                else:
                    app.toast(text, "ok", 6000)

            def failed(exc: BaseException) -> None:
                self._pack_busy = False
                log.warning("Bruitages non fabriqués", exc_info=exc)
                self._mark_stale()
                app.refresh_library()  # une partie des fichiers a pu être écrite
                self.refresh(force=True, recount=True)
                message = app.error_text(exc)
                app.log(f"Les bruitages n'ont pas pu être fabriqués. {message}")
                app.toast(f"Les bruitages n'ont pas pu être fabriqués. {message}", "error", 8000)

            self._pack_busy = True
            self.refresh(force=True)
            app.run_bg(work, done, failed, busy_text="Je fabrique les bruitages…")
        except Exception as exc:  # noqa: BLE001
            self._pack_busy = False
            self.refresh(force=True)
            self._fail("fabrication des bruitages", exc)

    # --- étape 3
    def pick_nation(self, key: str) -> None:
        try:
            self.app.set_nation(key)
            self._mark_stale()
            self.refresh(force=True, recount=True)
        except Exception as exc:  # noqa: BLE001
            self._fail("choix de la nation", exc)

    # --- étape 4
    def test_or_stop(self) -> None:
        """Le bouton de la carte « En jeu » : coupe le son qui joue, sinon en lance un."""
        if self._playing():
            self.stop_sounds()
        else:
            self.test_sound()

    def test_sound(self) -> None:
        """Joue un son tout de suite (hors du fil principal : la lecture du fichier peut durer)."""
        if self._test_busy:
            return
        app = self.app
        engine = app.engine
        try:
            def work() -> bool:
                return bool(engine.trigger("reload", force=True, source="test"))

            def done(played: bool) -> None:
                self._test_busy = False
                self.refresh(force=True)
                self._tell_test(played)

            def failed(exc: BaseException) -> None:
                self._test_busy = False
                self.refresh(force=True)
                self._fail("essai d'un son", exc)

            self._test_busy = True
            self.refresh(force=True)
            app.run_bg(work, done, failed)
        except Exception as exc:  # noqa: BLE001
            self._test_busy = False
            self.refresh(force=True)
            self._fail("essai d'un son", exc)

    def _tell_test(self, played: bool) -> None:
        app = self.app
        audio = app.engine.audio
        if not played:
            error = getattr(audio, "error", None)
            if error:
                why = f"Le son ne marche pas sur ce PC ({str(error).strip().rstrip('.')})."
            elif getattr(audio, "cable", None) is None and getattr(audio, "monitor", None) is None:
                why = "Ni le faux micro ni ton casque ne marchent. Regarde l'étape 1."
            else:
                why = "La raison est dans le journal d'activité, en bas de cette page."
                app.toast(f"Le son n'est pas parti. {why}", "error", 7000,
                          action=(LOG_BUTTON, self.show_log))
                return
            app.toast(f"Le son n'est pas parti. {why}", "error", 7000)
            return
        last = app.engine.last_played
        path = getattr(last, "path", None)
        if path:
            what = f"Son joué : « {Path(path).stem} »."
        elif self._counts.total == 0:
            what = "Bip de test joué (tu n'as pas encore de son)."
        else:
            what = "Bip de test joué (aucun son n'est prêt pour ta nation)."
        cable = getattr(audio, "cable", None) is not None
        monitor = getattr(audio, "monitor", None) is not None
        if cable and monitor:
            app.toast(f"{what} Il part dans le faux micro, et tu l'entends dans ton casque. "
                      f"{SQUAD_TEST}", "ok", 6000)
        elif cable:
            app.toast(f"{what} Il part dans le faux micro. {SQUAD_TEST} Tu ne l'entends pas "
                      f"toi-même : {monitor_reason(audio, app.cfg)}", "ok", 9000)
        else:
            app.toast(f"{what} Tu l'entends dans ton casque, mais tes coéquipiers ne "
                      "l'entendront pas tant que le faux micro manque (étape 1).", "warn", 7000)

    def stop_sounds(self) -> None:
        try:
            self.app.stop_sounds()
            self.refresh()
        except Exception as exc:  # noqa: BLE001
            self._fail("arrêt des sons", exc)

    # ================================================================ journal d'activité
    def _paint_log(self) -> None:
        c = theme.colors
        self.log_view.configure(background=c["wave_bg"], foreground=c["fg"],
                                insertbackground=c["fg"], selectbackground=c["hover"],
                                selectforeground=c["fg"])
        self.log_view.tag_configure("stamp", foreground=c["muted"])

    def _on_log(self) -> None:
        """Une ligne vient d'être ajoutée à ``app.activity``."""
        try:
            stamp, text = self.app.activity[-1]
        except (IndexError, ValueError):
            return
        self._log_last_text = f"{stamp}  {text}"
        if self.visible:
            self._fit_log_last()
        if self._log_open and self.visible and not self._log_stale:
            self._append_log([(stamp, text)])
        else:
            self._log_stale = True

    def _fit_log_last(self) -> None:
        """Dernière ligne du journal, à droite du lien : coupée proprement si elle est trop longue."""
        text = "" if self._log_open else self._log_last_text
        width = self.log_last.winfo_width()
        if text and width > 1:
            try:
                def measure(value: str) -> int:
                    return int(self.tk.call("font", "measure", theme.font("small"), value))

                if measure(text) > width:
                    low, high = 0, len(text)
                    while low < high:  # plus long début qui tient avec « … »
                        middle = (low + high + 1) // 2
                        if measure(text[:middle].rstrip() + "…") <= width:
                            low = middle
                        else:
                            high = middle - 1
                    text = text[:low].rstrip() + "…" if low > 3 else ""
            except tk.TclError:
                text = text[:60]
        elif width <= 1:
            text = ""
        if str(self.log_last.cget("text")) != text:
            self.log_last.configure(text=text)

    def _append_log(self, lines: list[tuple[str, str]]) -> None:
        view = self.log_view
        at_end = view.yview()[1] >= 0.999
        view.configure(state="normal")
        for stamp, text in lines:
            view.insert("end", f"{stamp}  ", ("stamp",), f"{text}\n")
        extra = int(view.index("end-1c").split(".")[0]) - 1 - LOG_LINES
        if extra > 0:
            view.delete("1.0", f"{extra + 1}.0")
        view.configure(state="disabled")
        if at_end:
            view.see("end")

    def _fill_log(self) -> None:
        view = self.log_view
        view.configure(state="normal")
        view.delete("1.0", "end")
        view.configure(state="disabled")
        self._append_log(list(self.app.activity)[-LOG_LINES:])
        view.see("end")
        self._log_stale = False

    def toggle_log(self) -> None:
        """Affiche ou cache le journal d'activité."""
        try:
            self._log_open = not self._log_open
            if self._log_open:
                self.log_toggle.configure(text="Cacher le journal d'activité")
                self.log_card.pack(fill="x", pady=(px(8), px(14)))
                self._paint_log()  # (le thème a pu changer pendant qu'il était replié)
                self._fill_log()
                self._fit_log_last()
                if self.scroller is not None:
                    self.after_idle(self._show_log_card)
            else:
                self.log_toggle.configure(text="Afficher le journal d'activité")
                self.log_card.pack_forget()
                self._fit_log_last()
        except Exception as exc:  # noqa: BLE001
            self._fail("journal d'activité", exc)

    def _show_log_card(self) -> None:
        if self._log_open and self.scroller is not None:
            self.update_idletasks()
            self.scroller.scroll_to_bottom()

    def copy_log(self) -> None:
        try:
            self.app.copy_log()
        except Exception as exc:  # noqa: BLE001
            self._fail("copie du journal", exc)


__all__ = ["HomePage", "Step", "Counts", "Flow", "VBCABLE_URL", "CABLE_HINT", "SQUAD_ONLY",
           "mic_step", "sounds_step", "nation_step", "battle_line", "trigger_works",
           "trigger_text", "last_text",
           "session_text", "refusal_text", "monitor_reason", "headline", "count_sounds", "plural"]
