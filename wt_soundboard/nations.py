"""Nations de War Thunder et correspondance avec les noms internes des véhicules."""

from __future__ import annotations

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
    for prefix, nation in _PREFIXES:
        if name.startswith(prefix):
            return nation
    return None


def nation_label(nation: str | None) -> str:
    if not nation:
        return "Inconnue"
    return NATIONS.get(nation, nation)
