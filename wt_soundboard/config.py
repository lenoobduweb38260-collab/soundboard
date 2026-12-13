"""Chargement / sauvegarde de la configuration (config.json à côté de l'application)."""

from __future__ import annotations

import copy
import json
import sys
import uuid
from pathlib import Path
from typing import Any

from wt_soundboard.nations import NATIONS


def app_dir() -> Path:
    """Dossier de l'application (à côté du .exe une fois compilé)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


DEFAULTS: dict[str, Any] = {
    "enabled": True,
    "sounds_dir": "sounds",
    # --- audio ---
    "output_device": "",  # câble virtuel (ex. "CABLE Input (VB-Audio Virtual Cable)")
    "monitor_enabled": True,  # s'entendre soi-même dans le casque
    "monitor_device": "",  # vide = sortie par défaut
    "mic_passthrough": True,  # renvoyer le vrai micro dans le câble virtuel
    "mic_device": "",  # vide = micro par défaut
    "sound_volume": 0.9,
    "monitor_volume": 0.5,
    "mic_volume": 1.0,
    "audio_latency": "low",
    "ptt_key": "",  # touche push-to-talk à maintenir pendant le son (vide = aucune)
    "one_at_a_time": True,
    # --- déclenchement ---
    "reload_mode": "fire_key",  # fire_key | screen | both
    "battle_detect": "auto",  # auto (API, modèle, ou souris cachée) | off
    "fire_key": "mouse_left",
    "fire_delay": 0.25,  # secondes entre le tir et le son
    "cooldown": 5.0,  # délai minimum entre deux sons
    "chance": 1.0,  # probabilité de jouer un son à chaque rechargement (0..1)
    # --- détection écran ---
    "monitor_index": 1,  # 1 = écran principal
    "scan_fps": 12,
    "confirm_frames": 2,
    "templates": [],  # modèles calibrés (voir new_template)
    # --- nation ---
    "nation_mode": "auto",  # auto | api | screen | manual
    "manual_nation": "usa",
    "api_url": "http://127.0.0.1:8111",
    # --- sons sur GitHub ---
    "github_repo": "lenoobduweb38260-collab/soundboard",
    "github_branch": "",  # vide = branche par défaut du dépôt
    "auto_sync": True,  # télécharger les nouveaux sons au démarrage
    # --- raccourcis ---
    "hotkeys": {
        "capture": "f7",
        "play": "f8",
        "toggle": "f9",
        "next_nation": "f10",
    },
}

TEMPLATE_KINDS = {
    "appear": "Déclencheur : l'image APPARAÎT (ex. indicateur de rechargement)",
    "disappear": "Déclencheur : l'image DISPARAÎT (ex. icône « prêt à tirer »)",
    "nation": "Nation : drapeau / icône d'une nation",
    "gate": "Condition : en bataille (ex. minimap, réticule)",
}


def new_template(kind: str, region: list[float], ref_size: list[int], *,
                 event: str = "reload", nation: str | None = None,
                 threshold: float = 0.8) -> dict[str, Any]:
    tid = uuid.uuid4().hex[:8]
    return {
        "id": tid,
        "kind": kind,
        "event": event,
        "nation": nation,
        "region": [round(v, 6) for v in region],  # x, y, w, h relatifs à l'écran
        "ref_size": list(ref_size),  # taille de l'écran lors de la capture
        "file": f"calibration/{kind}_{nation or event}_{tid}.png",
        "threshold": threshold,
        "enabled": True,
    }


class Config:
    def __init__(self, path: Path | None = None):
        self.base = app_dir()
        self.path = path or (self.base / "config.json")
        self.data: dict[str, Any] = copy.deepcopy(DEFAULTS)
        self.load()

    # accès type dictionnaire
    def __getitem__(self, key: str) -> Any:
        return self.data[key]

    def __setitem__(self, key: str, value: Any) -> None:
        self.data[key] = value

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)

    def load(self) -> None:
        if not self.path.exists():
            return
        try:
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        for key, value in loaded.items():
            if key == "hotkeys" and isinstance(value, dict):
                self.data["hotkeys"].update(value)
            else:
                self.data[key] = value
        if self.data.get("manual_nation") not in NATIONS:
            self.data["manual_nation"] = "usa"

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.path)

    def resolve(self, relative: str) -> Path:
        p = Path(relative)
        return p if p.is_absolute() else self.base / p

    @property
    def sounds_path(self) -> Path:
        return self.resolve(self.data["sounds_dir"])

    def ensure_sound_folders(self) -> None:
        root = self.sounds_path
        for nation in list(NATIONS) + ["common"]:
            (root / nation / "reload").mkdir(parents=True, exist_ok=True)
