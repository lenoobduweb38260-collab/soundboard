"""API locale de War Thunder (http://127.0.0.1:8111).

Elle n'existe que si le jeu tourne sur CE PC (pas avec GeForce Now) ; dans ce cas
elle donne le véhicule utilisé, donc la nation, de façon très fiable.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request

from wt_soundboard.nations import nation_from_vehicle_type


class WTApi:
    def __init__(self, base_url: str = "http://127.0.0.1:8111", timeout: float = 0.3):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        # pas de proxy pour localhost
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def _get(self, path: str) -> dict | None:
        try:
            with self._opener.open(self.base_url + path, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8", "replace"))
        except (urllib.error.URLError, OSError, ValueError):
            return None

    def poll(self) -> dict:
        """Renvoie {'reachable': bool, 'in_vehicle': bool, 'type': str|None, 'nation': str|None}."""
        data = self._get("/indicators")
        if data is None:
            return {"reachable": False, "in_vehicle": False, "type": None, "nation": None}
        vtype = data.get("type") if data.get("valid") else None
        return {
            "reachable": True,
            "in_vehicle": bool(data.get("valid")),
            "type": vtype,
            "nation": nation_from_vehicle_type(vtype),
        }
