"""Nations de War Thunder et correspondance avec les noms internes des véhicules."""

from __future__ import annotations

import re

# identifiant -> nom affiché
NATIONS: dict[str, str] = {
    "usa": "États-Unis",
    "germany": "Allemagne",
    "ussr": "URSS",
    "uk": "Royaume-Uni",
    "japan": "Japon",
    "china": "Chine",
    "italy": "Italie",
    "france": "France",
    "sweden": "Suède",
    "israel": "Israël",
}

# événement -> libellé (un dossier de sons par événement : sounds/<nation>/<événement>/)
EVENTS: dict[str, str] = {
    "reload": "Rechargement (quand tu tires)",
    "ready": "Canon prêt (quelques secondes après)",
}

# dossiers spéciaux du dossier de sons
COMMON = "common"  # sons de secours, pour toutes les nations
PADS = "pads"  # sons libres des boutons de soundboard

# Noms d'AVIONS qui commencent comme un préfixe de nation : Iliouchine (« il_2_1941 »,
# « il_28 »… : URSS, Allemagne, Chine, pas Israël) et FR-1 Fireball (États-Unis, pas France).
_NOT_A_PREFIX = re.compile(r"^(il_(2|8|28)(m|sh)?(_|$)|fr_1_)")

# Préfixes des noms internes des véhicules (ex. "germ_pzkpfw_vi_ausf_h1_tiger")
_PREFIXES: list[tuple[str, str]] = [
    ("ussr_", "ussr"),
    ("us_", "usa"),
    ("germ_", "germany"),
    ("uk_", "uk"),
    ("gb_", "uk"),
    ("jp_", "japan"),
    ("cn_", "china"),
    ("it_", "italy"),
    ("fr_", "france"),
    ("sw_", "sweden"),
    ("il_", "israel"),
]


def nation_from_vehicle_type(vehicle_type: str | None) -> str | None:
    """Déduit la nation depuis le champ ``type`` de l'API locale (port 8111)."""
    if not vehicle_type:
        return None
    name = vehicle_type.replace("\\", "/").rsplit("/", 1)[-1].strip().lower()
    if _NOT_A_PREFIX.match(name):
        return None
    for prefix, nation in _PREFIXES:
        if name.startswith(prefix):
            return nation
    return None


def nation_label(nation: str | None) -> str:
    if not nation:
        return "Inconnue"
    return NATIONS.get(nation, nation)


def event_label(event: str | None) -> str:
    if not event:
        return "Inconnu"
    return EVENTS.get(event, event)


def folder_label(folder: str | None) -> str:
    """Nom affiché d'un dossier de sons (nation, « common » ou « pads »)."""
    if folder == COMMON:
        return "Toutes les nations (secours)"
    if folder == PADS:
        return "Boutons"
    return nation_label(folder)
