"""API locale de War Thunder (http://127.0.0.1:8111).

Elle n'existe que si le jeu tourne sur CE PC (pas avec GeForce Now) ; dans ce cas
elle donne le véhicule utilisé, donc la nation, de façon très fiable.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request

from wt_soundboard.nations import nation_from_vehicle_type


def local_opener() -> urllib.request.OpenerDirector:
    """Ouvreur pour l'API du jeu (http, sur ce PC) : sans proxy, et SANS https. build_opener
    ajoute un HTTPSHandler, qui prépare tout de suite une connexion sûre (lecture de tous les
    certificats de Windows, ~0,15 s qui bloque Python) : inutile ici, et fait juste avant
    l'ouverture du son, en même temps que celle préparée en fond pour GitHub."""
    opener = urllib.request.OpenerDirector()
    for handler in (urllib.request.ProxyHandler({}), urllib.request.UnknownHandler(),
                    urllib.request.HTTPHandler(), urllib.request.HTTPDefaultErrorHandler(),
                    urllib.request.HTTPRedirectHandler(), urllib.request.HTTPErrorProcessor()):
        opener.add_handler(handler)
    return opener


class WTApi:
    def __init__(self, base_url: str = "http://127.0.0.1:8111", timeout: float = 0.3):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._opener = local_opener()

    def _get(self, path: str) -> dict | None:
        try:
            with self._opener.open(self.base_url + path, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8", "replace"))
        except (urllib.error.URLError, OSError, ValueError):
            return None

    def poll(self) -> dict:
        """Renvoie {'reachable', 'in_vehicle', 'type', 'nation', 'army'}.

        ``army`` : ce que le jeu dit du véhicule (« tank », « air »…), ou None. En avion ou en
        hélicoptère (``army == "air"``), ``nation`` vaut None : les noms internes des avions
        n'ont souvent pas de préfixe de nation, ou un préfixe trompeur (Il-2 -> « il_ »).
        """
        data = self._get("/indicators")
        if not isinstance(data, dict):
            return unreachable()
        valid = bool(data.get("valid"))
        vtype = data.get("type") if valid and isinstance(data.get("type"), str) else None
        army = data.get("army") if valid and isinstance(data.get("army"), str) else None
        army = army.strip().lower() if army else None
        return {
            "reachable": True,
            "in_vehicle": valid,
            "type": vtype,
            "nation": None if army == AIR else nation_from_vehicle_type(vtype),
            "army": army,
        }


AIR = "air"  # valeur de « army » en avion ou en hélicoptère


def unreachable() -> dict:
    """Réponse quand le jeu ne répond pas (pas lancé sur ce PC, GeForce Now…)."""
    return {"reachable": False, "in_vehicle": False, "type": None, "nation": None, "army": None}
