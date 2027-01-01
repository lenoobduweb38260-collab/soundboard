"""Essais de la config (config.py) et du dossier des données."""
import json
import sys
import threading
import time
from pathlib import Path

import pytest

from wt_soundboard import config as config_mod
from wt_soundboard.config import DEFAULTS, Config, new_pad, new_template, validate_pads
from wt_soundboard.nations import EVENTS, NATIONS


def test_config_roundtrip(tmp_path):
    cfg = Config(tmp_path / "c.json")
    cfg["cooldown"] = 3.5
    cfg["hotkeys"]["play"] = "f6"
    cfg.save()
    again = Config(tmp_path / "c.json")
    assert again["cooldown"] == 3.5
    assert again["hotkeys"]["play"] == "f6"
    assert again["hotkeys"]["toggle"] == "f9"


def test_sound_folders_for_every_event_plus_pads_and_captures(tmp_path):
    cfg = Config(tmp_path / "config.json")
    assert cfg.base == tmp_path  # un config.json donné : tout reste dans son dossier
    cfg.ensure_sound_folders()
    for nation in list(NATIONS) + ["common"]:
        for event in EVENTS:
            assert (tmp_path / "sounds" / nation / event).is_dir()
    assert cfg.pads_path == tmp_path / "sounds" / "pads" and cfg.pads_path.is_dir()
    assert cfg.captures_path == tmp_path / "captures" and cfg.captures_path.is_dir()
    cfg.ensure_sound_folders()  # deux fois : pas d'erreur


# ------------------------------------------------------------------ config
NEW_KEYS = {"ready_enabled": False, "ready_delay": 6.0, "pads": [], "theme": "dark",
            "capture_seconds": 6.0, "capture_device": "", "first_run_done": False,
            "ui_scale": 1.0, "check_updates": True, "default_pack_done": False,
            "last_nation": "", "hotkey_beeps": True}


def test_new_config_keys_have_defaults(tmp_path):
    cfg = Config(tmp_path / "config.json")
    for key, value in NEW_KEYS.items():
        assert cfg[key] == value, key
    assert cfg["hotkeys"]["save_capture"] == "f6" and cfg["hotkeys"]["stop"] == ""
    assert cfg.load_error is None and cfg.migrated_from is None
    cfg["pads"].append("x")
    assert DEFAULTS["pads"] == []  # les valeurs par défaut ne sont pas partagées


def test_auto_restart_audio_is_a_real_setting(tmp_path):
    """La relance automatique du son est un vrai réglage : présente par défaut, gardée quand on
    la coupe, et une valeur abîmée dans config.json ne la coupe pas en douce."""
    path = tmp_path / "config.json"
    cfg = Config(path)
    assert DEFAULTS["auto_restart_audio"] is True and cfg["auto_restart_audio"] is True
    cfg["auto_restart_audio"] = False
    cfg.save()
    assert Config(path)["auto_restart_audio"] is False
    for broken in (0, "", None, "non"):
        path.write_text(json.dumps({"auto_restart_audio": broken}), encoding="utf-8")
        assert Config(path)["auto_restart_audio"] is True, broken


def test_old_config_is_migrated(tmp_path):
    """Un config.json de la version 1 (sans les nouvelles clés) est relu sans erreur."""
    old = {"enabled": False, "sounds_dir": "sounds", "cooldown": 3.5, "fire_key": "space",
           "manual_nation": "germany", "nation_mode": "manual", "monitor_volume": 0.3,
           "templates": [new_template("appear", [0.1, 0.2, 0.3, 0.4], [1920, 1080])],
           "hotkeys": {"capture": "f7", "play": "f8", "toggle": "f9", "next_nation": "f10"}}
    path = tmp_path / "config.json"
    path.write_text(json.dumps(old), encoding="utf-8")
    cfg = Config(path)
    assert cfg.load_error is None and cfg.migrated_from == 1
    assert (cfg["enabled"], cfg["cooldown"], cfg["fire_key"], cfg["manual_nation"]) == (
        False, 3.5, "space", "germany")
    assert len(cfg["templates"]) == 1
    for key, value in NEW_KEYS.items():
        assert cfg[key] == value, key
    assert cfg["hotkeys"] == {"capture": "f7", "play": "f8", "toggle": "f9", "next_nation": "f10",
                              "save_capture": "f6", "stop": ""}
    cfg.save()
    again = Config(path)
    assert again.migrated_from is None and again.data == cfg.data
    assert json.loads(path.read_text(encoding="utf-8"))["config_version"] == config_mod.CONFIG_VERSION


@pytest.mark.parametrize("old", [
    {"hotkeys": {"play": "f6"}},  # la touche F6 était déjà prise par un raccourci
    {"fire_key": "F6"},  # … ou par la touche de tir
    {"ptt_key": "f6"},  # … ou par le push-to-talk
])
def test_new_hotkey_does_not_steal_a_key_already_used(tmp_path, old):
    path = tmp_path / "config.json"
    path.write_text(json.dumps(old), encoding="utf-8")
    cfg = Config(path)
    assert cfg["hotkeys"]["save_capture"] == ""
    assert cfg["hotkeys"]["toggle"] == "f9"
    # une fois choisie par le joueur, la touche est respectée même en double
    path.write_text(json.dumps({"config_version": 2, "hotkeys": {"play": "f6", "save_capture": "f6"}}),
                    encoding="utf-8")
    assert Config(path)["hotkeys"]["save_capture"] == "f6"


@pytest.mark.parametrize("content", [
    b"{ceci n'est pas du json", b"", b"[1, 2, 3]", b'"texte"', b"null", b"\xff\xfe\x00\x00binaire",
    b'{"cooldown": 3.5, "hotkeys": {',  # fichier coupé pendant l'écriture
])
def test_damaged_config_falls_back_to_defaults(tmp_path, content):
    path = tmp_path / "config.json"
    path.write_bytes(content)
    cfg = Config(path)
    expected = dict(DEFAULTS)
    assert cfg.data == expected
    assert cfg.load_error and "abîmés" in cfg.load_error
    assert (tmp_path / "config.abime.json").read_bytes() == content  # l'ancien fichier est gardé
    cfg.save()  # et l'appli peut réécrire un fichier propre
    assert Config(path).load_error is None


def test_config_with_wrong_types_is_repaired(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({
        "cooldown": "beaucoup", "chance": 7, "sound_volume": -3, "fire_delay": None,
        "enabled": "oui", "scan_fps": 0, "confirm_frames": 2.6, "ready_delay": float("inf"),
        "reload_mode": "telepathie", "nation_mode": 3, "theme": "rose", "manual_nation": "mars",
        "sounds_dir": "  ", "ui_scale": 50, "capture_seconds": 0.01, "monitor_enabled": 1,
        "hotkeys": ["f1"], "pads": {"id": "x"}, "futur_reglage": {"a": 1},
        "templates": [{"id": "ok"}, "n'importe quoi", None,
                      new_template("gate", [0, 0, 0.1, 0.1], [800, 600])],
    }), encoding="utf-8")
    cfg = Config(path)
    assert cfg.load_error is None
    assert (cfg["cooldown"], cfg["chance"], cfg["sound_volume"], cfg["fire_delay"]) == (5.0, 1.0, 0.0, 0.25)
    assert cfg["enabled"] is True and cfg["monitor_enabled"] is True
    assert (cfg["scan_fps"], cfg["confirm_frames"], cfg["ready_delay"]) == (1, 3, 6.0)
    assert isinstance(cfg["confirm_frames"], int)
    assert (cfg["reload_mode"], cfg["nation_mode"], cfg["theme"]) == ("fire_key", "auto", "dark")
    assert cfg["manual_nation"] == "usa" and cfg["sounds_dir"] == "sounds"
    assert (cfg["ui_scale"], cfg["capture_seconds"]) == (3.0, 1.0)
    assert cfg["hotkeys"] == DEFAULTS["hotkeys"] and cfg["pads"] == []
    assert cfg["futur_reglage"] == {"a": 1}  # réglage d'une version plus récente : conservé
    assert [t["kind"] for t in cfg["templates"]] == ["gate"]  # les modèles cassés sont retirés


def test_config_read_with_bom_and_partial_hotkeys(tmp_path):
    path = tmp_path / "config.json"  # le Bloc-notes de Windows ajoute un BOM
    path.write_bytes(b"\xef\xbb\xbf" + json.dumps(
        {"cooldown": 2, "hotkeys": {"play": " F4 ", "toggle": 12, "perso": "f12"}}).encode())
    cfg = Config(path)
    assert cfg.load_error is None and cfg["cooldown"] == 2.0
    assert cfg["hotkeys"]["play"] == "f4" and cfg["hotkeys"]["toggle"] == "f9"
    assert cfg["hotkeys"]["perso"] == "f12" and cfg["hotkeys"]["save_capture"] == "f6"


def test_pads_are_validated_on_load(tmp_path):
    raw = [
        {"id": "a1", "label": "Klaxon", "file": "pads/klaxon.wav", "key": " F1 ", "volume": 0.5},
        "pas un pad", None, 42, ["liste"],
        {"id": "b2", "label": "Sans fichier"},  # gardé : le joueur choisira le son plus tard
        {"label": "Sans id", "file": "x.wav", "volume": 99},
        {"id": "a1", "label": "Doublon", "file": "y.wav", "volume": "fort"},
        {"id": "c3", "label": 12, "file": "z.wav"},  # libellé invalide : ignoré
        {"id": "d4", "label": "Fichier invalide", "file": ["z.wav"]},
        {"id": "e5", "label": "Octet nul", "file": "a\x00b.wav"},
        {"id": "f6", "label": "Touche bizarre", "file": "t.wav", "key": 7, "volume": float("nan")},
    ]
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"pads": raw}), encoding="utf-8")
    pads = Config(path)["pads"]
    assert [p["label"] for p in pads] == ["Klaxon", "Sans fichier", "Sans id", "Doublon", "Touche bizarre"]
    assert pads[0] == {"id": "a1", "label": "Klaxon", "file": "pads/klaxon.wav", "key": "f1", "volume": 0.5}
    assert pads[1]["file"] == "" and pads[1]["key"] == "" and pads[1]["volume"] == 1.0
    assert pads[2]["id"] and pads[2]["volume"] == 1.5
    assert pads[3]["id"] not in ("", "a1") and pads[3]["volume"] == 1.0
    assert pads[4]["key"] == "" and pads[4]["volume"] == 1.0
    assert len({p["id"] for p in pads}) == len(pads)
    assert all(set(p) == {"id", "label", "file", "key", "volume"} for p in pads)
    assert validate_pads("nimp") == [] and validate_pads(None) == []


def test_pad_helpers_and_atomic_save(tmp_path):
    cfg = Config(tmp_path / "config.json")
    cfg.ensure_sound_folders()
    pad = cfg.add_pad("Rire", "pads/rire.wav", "F2", 3)
    assert pad["key"] == "f2" and pad["volume"] == 1.5 and cfg.pad(pad["id"]) is pad
    assert new_pad()["id"] != new_pad()["id"]
    other = cfg.add_pad("Ailleurs", str(tmp_path / "ailleurs.wav"))
    assert cfg.pad_file(cfg.pads_path / "x.wav") == "pads/x.wav"
    assert cfg.pad_file(tmp_path / "dehors.wav") == str(tmp_path / "dehors.wav")
    # un fichier renommé dans la bibliothèque : le bouton suit
    assert cfg.retarget_pads(cfg.pads_path / "rire.wav", cfg.pads_path / "Rire gras.wav") == 1
    assert pad["file"] == "pads/Rire gras.wav" and other["file"] == str(tmp_path / "ailleurs.wav")
    cfg.save()
    assert not (tmp_path / "config.tmp").exists()  # écriture puis renommage
    again = Config(tmp_path / "config.json")
    assert again["pads"] == cfg["pads"]
    assert again.remove_pad(pad["id"]) and not again.remove_pad("inconnu")
    assert [p["label"] for p in again["pads"]] == ["Ailleurs"] and again.pad(pad["id"]) is None


def test_failed_save_keeps_the_previous_file(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    cfg = Config(path)
    cfg["cooldown"] = 2.0
    cfg.save()
    good = path.read_bytes()
    cfg["cooldown"] = object()  # impossible à écrire en JSON
    with pytest.raises(TypeError):
        cfg.save()
    assert path.read_bytes() == good and Config(path)["cooldown"] == 2.0


def test_config_file_locked_is_not_treated_as_damaged(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    cfg = Config(path)
    cfg.add_pad("Mon bouton", "pads/a.wav", "f5")
    cfg["cooldown"] = 9.0
    cfg.save()
    good = path.read_bytes()
    monkeypatch.setattr(config_mod, "READ_WAIT", 0.0)
    real, fails = type(path).read_bytes, [1]

    def locked(self):
        if self.name == "config.json" and fails[0] > 0:
            fails[0] -= 1
            raise PermissionError(13, "Permission denied")
        return real(self)

    monkeypatch.setattr(type(path), "read_bytes", locked)
    # verrouillé un instant (antivirus) : on réessaie, rien n'est perdu
    again = Config(path)
    assert again.load_error is None and again["cooldown"] == 9.0 and len(again["pads"]) == 1
    # verrouillé pour de bon : réglages de départ, mais l'ancien fichier n'est jamais écrasé
    fails[0] = 99
    blocked = Config(path)
    assert blocked.load_error and "Je n'arrive pas à lire" in blocked.load_error
    assert blocked["pads"] == [] and not (tmp_path / "config.abime.json").exists()
    blocked.save()
    assert (tmp_path / "config.abime.json").read_bytes() == good
    fails[0] = 0
    assert Config(path)["pads"] == [] and Config(path).load_error is None
    blocked["cooldown"] = 3.0
    blocked.save()  # la copie de secours n'est faite qu'une fois
    assert (tmp_path / "config.abime.json").read_bytes() == good


@pytest.mark.parametrize("content", [
    "[" * 100000,
    '{"templates": ' + "[" * 100000,
    '{"scan_fps": 1' + "0" * 400 + "}",
    '{"cooldown": 1' + "0" * 400 + ', "pads": [{"file": "a.wav", "volume": 1' + "0" * 400 + "}]}",
])
def test_config_survives_deep_nesting_and_giant_numbers(tmp_path, content):
    path = tmp_path / "config.json"
    path.write_text(content, encoding="utf-8")
    cfg = Config(path)
    assert cfg["scan_fps"] == DEFAULTS["scan_fps"] and cfg["cooldown"] == DEFAULTS["cooldown"]
    assert all(p["volume"] == 1.0 for p in cfg["pads"])
    cfg.save()
    assert Config(path).load_error is None


@pytest.mark.parametrize("change", [
    {"ref_size": [0, 0]}, {"ref_size": [1920, -1]}, {"region": [float("nan"), 0.1, 0.1, 0.1]},
    {"region": [0.1, -5, 0.1, 0.1]}, {"region": [0.1, 0.1, 1e308, 0.1]}, {"region": [0.1, 0.1, 0, 0.1]},
    {"threshold": True}, {"threshold": float("inf")}, {"kind": "zzz"},
])
def test_templates_that_would_crash_the_detection_are_dropped(tmp_path, change):
    good = new_template("appear", [0.1, 0.2, 0.05, 0.05], [1920, 1080])
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"templates": [good, {**good, "id": "bad", **change}]}), encoding="utf-8")
    assert [t["id"] for t in Config(path)["templates"]] == [good["id"]]


def test_concurrent_saves_never_break_config_json(tmp_path):
    path = tmp_path / "config.json"
    cfg = Config(path)
    cfg.save()
    errors: list[BaseException] = []
    broken: list[str] = []
    done = threading.Event()

    def saver():
        try:
            for _ in range(150):
                cfg.save()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    def reader():
        while not done.is_set():
            try:
                json.loads(path.read_text(encoding="utf-8"))
            except PermissionError:
                if sys.platform != "win32":  # Windows : lu pile pendant le renommage, normal
                    broken.append("PermissionError")
            except (OSError, ValueError) as exc:
                broken.append(repr(exc))
            if sys.platform == "win32":
                time.sleep(0.001)  # un vrai lecteur ne tient pas le fichier ouvert en continu

    watcher = threading.Thread(target=reader)
    watcher.start()
    savers = [threading.Thread(target=saver) for _ in range(4)]
    for t in savers:
        t.start()
    for t in savers:
        t.join()
    done.set()
    watcher.join()
    assert errors == [] and broken == []
    # aucun fichier temporaire ; la version d'avant est gardée, lisible
    assert sorted(p.name for p in tmp_path.iterdir()) == ["config.json", "config.precedent.json"]
    assert isinstance(json.loads((tmp_path / "config.precedent.json").read_text("utf-8")), dict)


def test_config_save_retries_when_the_file_is_held_a_moment(tmp_path, monkeypatch):
    from pathlib import Path

    """Antivirus ou OneDrive qui tient config.json un instant : la sauvegarde réessaie."""
    import wt_soundboard.config as config_mod

    cfg = Config(tmp_path / "config.json")
    cfg.save()
    real_replace = Path.replace
    refused = []

    def replace_once_refused(self, target):
        if not refused:
            refused.append(self)
            raise PermissionError(13, "Accès refusé")
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", replace_once_refused)
    monkeypatch.setattr(config_mod, "WRITE_WAIT", 0.0)
    cfg["cooldown"] = 3.0
    cfg.save()
    assert refused and json.loads((tmp_path / "config.json").read_text("utf-8"))["cooldown"] == 3.0
    assert not list(tmp_path.glob("*.tmp"))
    # refusé à chaque fois : l'erreur remonte (l'appli dit alors que le dossier est protégé)
    monkeypatch.setattr(Path, "replace", lambda self, target: (_ for _ in ()).throw(
        PermissionError(13, "Accès refusé")))
    with pytest.raises(PermissionError):
        cfg.save()
    assert not list(tmp_path.glob("*.tmp"))


# ---------------------------------------------------------------- dossier des données
def test_exe_keeps_its_data_out_of_its_own_folder(tmp_path):
    """L'exe est un seul fichier, posé n'importe où : ses données vont dans le profil Windows."""
    from wt_soundboard import config as config_mod

    downloads = tmp_path / "Téléchargements"
    downloads.mkdir()
    local = tmp_path / "AppData" / "Local"
    got = config_mod.app_dir(frozen=True, program=downloads, local=str(local))
    assert got == local / "WT Soundboard"
    assert list(downloads.iterdir()) == []  # rien n'est créé à côté de l'exe


def test_exe_keeps_using_the_folder_of_an_older_version(tmp_path):
    """Version 2.0.0 : config.json et sons à côté de l'exe. On garde ce dossier (rien de perdu)."""
    from wt_soundboard import config as config_mod

    old = tmp_path / "Mes jeux" / "WTSoundboard"
    old.mkdir(parents=True)
    (old / "config.json").write_text("{}", encoding="utf-8")
    assert config_mod.app_dir(frozen=True, program=old, local=str(tmp_path / "local")) == old


def test_source_code_keeps_its_data_next_to_the_code():
    from wt_soundboard import config as config_mod

    assert config_mod.app_dir(frozen=False) == Path(config_mod.__file__).resolve().parent.parent


def _old_install(folder: Path, *, exe: bool = True, cooldown: float = 7.0) -> Path:
    (folder / "sounds" / "germany" / "reload").mkdir(parents=True)
    (folder / "sounds" / "germany" / "reload" / "ma_voix.wav").write_bytes(b"RIFF")
    (folder / "calibration").mkdir()
    (folder / "calibration" / "gate_x.png").write_bytes(b"PNG")
    (folder / "config.json").write_text(json.dumps({"cooldown": cooldown}), "utf-8")
    if exe:
        (folder / "WTSoundboard.exe").write_bytes(b"MZ")
    return folder


def test_old_install_is_found_only_for_a_fresh_exe(tmp_path):
    """Joueur venu de la 2.0.0 qui pose la nouvelle version ailleurs : son ancien dossier (Bureau,
    Téléchargements, Documents ou un de leurs sous-dossiers) est retrouvé."""
    data = tmp_path / "Local" / "WT Soundboard"
    desktop, downloads = tmp_path / "Desktop", tmp_path / "Downloads"
    desktop.mkdir()
    old = _old_install(downloads / "WTSoundboard")
    _old_install(desktop / "pas_l_appli", exe=False)  # config.json sans exe : pas l'appli
    places = [desktop, downloads, tmp_path / "absent"]
    find = config_mod.find_old_install
    assert find(data=data, frozen=True, places=places, program=desktop) == old
    assert find(data=data, frozen=False, places=places) is None  # depuis le code source : rien
    newer = _old_install(desktop / "WTSoundboard 2")
    import os

    os.utime(newer / "config.json", (time.time() + 60, time.time() + 60))
    assert find(data=data, frozen=True, places=places, program=desktop) == newer  # la plus récente
    data.mkdir(parents=True)
    (data / "config.json").write_text("{}", "utf-8")
    assert find(data=data, frozen=True, places=places) is None  # déjà installée : plus rien
    # le dossier du programme lui-même n'est pas une « ancienne installation »
    other = tmp_path / "autre"
    assert find(data=other, frozen=True, places=[downloads], program=old) is None
    # sans dossiers donnés : les dossiers habituels du profil, sans planter
    assert isinstance(config_mod._known_folders(tmp_path), list)
    assert tmp_path / "Downloads" in config_mod._known_folders(tmp_path)


def test_old_install_is_copied_never_moved_nor_overwritten(tmp_path):
    old = _old_install(tmp_path / "ancien")
    (old / "voix").mkdir()
    (old / "voix" / "a.wav").write_bytes(b"A")
    cfg = json.loads((old / "config.json").read_text("utf-8"))
    cfg["sounds_dir"] = "voix"
    (old / "config.json").write_text(json.dumps(cfg), "utf-8")
    (old / "wt_soundboard.log").write_text("journal", "utf-8")
    data = tmp_path / "Local" / "WT Soundboard"
    (data / "sounds" / "germany" / "reload").mkdir(parents=True)
    (data / "sounds" / "germany" / "reload" / "ma_voix.wav").write_bytes(b"NEUF")
    copied = config_mod.copy_old_install(old, data)
    assert copied == 3  # calibration, voix/a.wav, config.json (ma_voix.wav existait déjà)
    assert (data / "sounds" / "germany" / "reload" / "ma_voix.wav").read_bytes() == b"NEUF"
    assert (data / "calibration" / "gate_x.png").read_bytes() == b"PNG"
    assert (data / "voix" / "a.wav").read_bytes() == b"A"
    assert not (data / "wt_soundboard.log").exists()  # le journal reste là-bas
    assert Config(data / "config.json")["cooldown"] == 7.0
    assert (old / "sounds" / "germany" / "reload" / "ma_voix.wav").exists()  # rien n'est déplacé
    assert config_mod.copy_old_install(old, data) == 0  # deuxième fois : rien à faire


def test_last_nation_is_only_a_real_nation(tmp_path):
    """La dernière nation confirmée : vide au départ (jamais « usa » par défaut), une vraie nation
    sinon ; une valeur abîmée redevient vide."""
    cfg = Config(tmp_path / "config.json")
    assert cfg["last_nation"] == "" and cfg["hotkey_beeps"] is True
    cfg["last_nation"] = "germany"
    cfg.save()
    assert Config(tmp_path / "config.json")["last_nation"] == "germany"
    for bad in ("atlantide", 3, None):
        (tmp_path / "config.json").write_text(json.dumps({"last_nation": bad}), "utf-8")
        assert Config(tmp_path / "config.json")["last_nation"] == ""


# ---------------------------------------------------------------- écritures sûres (MIGRATION-4, -6)
def _save_with_pad(path: Path, label: str) -> Config:
    cfg = Config(path)
    cfg.add_pad(label, "pads/a.wav", "f5")
    cfg["ptt_key"] = "v"
    cfg.save()
    return cfg


def test_save_forces_the_disk_and_keeps_the_previous_version(tmp_path, monkeypatch):
    """Coupure de courant juste après une sauvegarde : le fichier temporaire est forcé sur le
    disque AVANT le remplacement, et la version d'avant reste lisible à côté."""
    import os

    path = tmp_path / "config.json"
    cfg = _save_with_pad(path, "Klaxon")
    events: list[str] = []
    real_fsync, real_replace = os.fsync, config_mod.replace_retrying
    monkeypatch.setattr(config_mod.os, "fsync", lambda fd: events.append("fsync") or real_fsync(fd))
    monkeypatch.setattr(config_mod, "replace_retrying",
                        lambda src, dest, *a, **k: events.append(f"replace {dest.name}")
                        or real_replace(src, dest, *a, **k))
    cfg["cooldown"] = 9.0
    cfg.save()
    assert events[0] == "fsync" and events[-1] == "replace config.json"
    backup = json.loads((tmp_path / "config.precedent.json").read_text("utf-8"))
    assert backup["cooldown"] == DEFAULTS["cooldown"] and backup["pads"][0]["label"] == "Klaxon"
    assert json.loads(path.read_text("utf-8"))["cooldown"] == 9.0


@pytest.mark.parametrize("damage", ["vide", "zeros", "coupe"])
def test_damaged_config_comes_back_from_the_previous_version(tmp_path, damage):
    path = tmp_path / "config.json"
    cfg = _save_with_pad(path, "Klaxon")
    cfg["theme"] = "light"
    cfg.save()  # la version d'avant (avec le bouton) est gardée
    good = path.read_bytes()
    path.write_bytes({"vide": b"", "zeros": b"\0" * len(good), "coupe": good[:len(good) // 2]}[damage])
    again = Config(path)
    assert again.load_error == config_mod.RESTORED_TEXT
    assert [p["label"] for p in again["pads"]] == ["Klaxon"] and again["ptt_key"] == "v"
    assert (tmp_path / "config.abime.json").exists()  # le fichier abîmé est gardé aussi
    again.save()  # la sauvegarde suivante ne remplace pas la bonne copie par le fichier abîmé
    assert Config(path).load_error is None
    assert json.loads((tmp_path / "config.precedent.json").read_text("utf-8"))["pads"]


def test_a_damaged_file_never_replaces_the_good_copy(tmp_path):
    path = tmp_path / "config.json"
    _save_with_pad(path, "Klaxon")
    Config(path).save()
    backup = (tmp_path / "config.precedent.json").read_bytes()
    path.write_bytes(b"\0" * 50)
    config_mod.keep_previous(path)
    assert (tmp_path / "config.precedent.json").read_bytes() == backup


def _refuse_read_only(monkeypatch):
    """Comme Windows : remplacer un fichier en lecture seule est refusé."""
    import os

    real = config_mod.replace_retrying

    def replace(src, dest, *a, **k):
        if Path(dest).exists() and not os.access(dest, os.W_OK) or (
                Path(dest).exists() and not os.stat(dest).st_mode & 0o200):
            raise PermissionError(13, "Access is denied")
        return real(src, dest, *a, **k)

    monkeypatch.setattr(config_mod, "replace_retrying", replace)


def test_read_only_config_is_unlocked_once_then_saved(tmp_path, monkeypatch):
    """config.json marqué « lecture seule » (copié depuis une clé, un CD…) : la marque est
    retirée et la sauvegarde passe (avant : chaque réglage était perdu à la fermeture)."""
    import os
    import stat

    path = tmp_path / "config.json"
    cfg = Config(path)
    cfg.save()
    os.chmod(path, stat.S_IREAD)
    _refuse_read_only(monkeypatch)
    cfg["theme"] = "light"
    cfg.save()
    assert Config(path)["theme"] == "light"
    assert os.stat(path).st_mode & stat.S_IWRITE
    # marque impossible à retirer : une erreur à part, pour un message clair
    os.chmod(path, stat.S_IREAD)
    monkeypatch.setattr(config_mod, "clear_read_only", lambda p: True)
    cfg["theme"] = "dark"
    with pytest.raises(config_mod.ReadOnlySettings):
        cfg.save()
    os.chmod(path, stat.S_IREAD | stat.S_IWRITE)


def test_copy_of_an_old_install_does_not_keep_the_read_only_mark(tmp_path):
    import os
    import stat

    old = _old_install(tmp_path / "ancien")
    os.chmod(old / "config.json", stat.S_IREAD)
    os.chmod(old / "sounds" / "germany" / "reload" / "ma_voix.wav", stat.S_IREAD)
    data = tmp_path / "Local" / "WT Soundboard"
    try:
        config_mod.copy_old_install(old, data)
    finally:
        os.chmod(old / "config.json", stat.S_IREAD | stat.S_IWRITE)
        os.chmod(old / "sounds" / "germany" / "reload" / "ma_voix.wav", stat.S_IREAD | stat.S_IWRITE)
    assert os.stat(data / "config.json").st_mode & stat.S_IWRITE
    assert os.stat(data / "sounds" / "germany" / "reload" / "ma_voix.wav").st_mode & stat.S_IWRITE


# ---------------------------------------------------------------- reprise de l'ancienne version
def test_old_install_from_the_v1_zip_is_found(tmp_path):
    """MIGRATION-7 : le zip de la 1.0.0, extrait par Windows, range l'exe un niveau plus bas
    (Téléchargements\\WTSoundboard\\WTSoundboard\\WTSoundboard.exe)."""
    downloads = tmp_path / "Downloads"
    old = _old_install(downloads / "WTSoundboard" / "WTSoundboard")
    _old_install(downloads / "Jeux" / "autre_chose")  # ailleurs : on ne descend pas partout
    data = tmp_path / "Local" / "WT Soundboard"
    found = config_mod.find_old_install(data=data, frozen=True, places=[downloads],
                                        program=tmp_path)
    assert found == old
    assert config_mod.find_old_install(data=data, frozen=True, places=[downloads / "Jeux"],
                                       program=tmp_path) is not None  # un niveau : comme avant


def test_copy_cut_by_a_full_disk_never_leaves_half_a_sound(tmp_path, monkeypatch):
    """Disque plein au milieu d'une copie : rien n'est posé sous le vrai nom ; et une copie
    coupée net laissée par la 2.1.0 est recopiée en entier à la reprise suivante."""
    import shutil

    old = _old_install(tmp_path / "ancien")
    voice = old / "sounds" / "germany" / "reload" / "ma_voix.wav"
    voice.write_bytes(b"RIFF" + bytes(range(256)) * 40)
    data = tmp_path / "Local" / "WT Soundboard"
    real = shutil.copyfile

    def full(src, dst, *a, **k):
        if Path(src).name == "ma_voix.wav":
            Path(dst).write_bytes(Path(src).read_bytes()[:1000])
            raise OSError(28, "No space left on device")
        return real(src, dst, *a, **k)

    monkeypatch.setattr(shutil, "copyfile", full)
    with pytest.raises(OSError):
        config_mod.copy_old_install(old, data)
    target = data / "sounds" / "germany" / "reload" / "ma_voix.wav"
    assert not target.exists() and not list(target.parent.glob("*.part"))
    monkeypatch.setattr(shutil, "copyfile", real)
    target.write_bytes(voice.read_bytes()[:1000])  # copie coupée net (version 2.1.0)
    config_mod.copy_old_install(old, data)
    assert target.read_bytes() == voice.read_bytes()
    mine = data / "sounds" / "germany" / "reload" / "a_moi.wav"  # un son plus court, à moi
    (old / "sounds" / "germany" / "reload" / "a_moi.wav").write_bytes(b"RIFF-ANCIEN-LONG")
    mine.write_bytes(b"RIFF-NEUF")
    config_mod.copy_old_install(old, data)
    assert mine.read_bytes() == b"RIFF-NEUF"  # pas le début de l'ancien : jamais écrasé


def test_second_try_merges_settings_without_losing_new_ones(tmp_path):
    """MIGRATION-1 : la reprise refaite après une panne garde ce que le joueur a changé dans
    la nouvelle version, et reprend le reste (boutons et modèles des deux)."""
    old = tmp_path / "ancien"
    _old_install(old)
    (old / "config.json").write_text(json.dumps({
        "cooldown": 7.0, "theme": "light", "ptt_key": "v", "sound_volume": 1.3,
        "hotkeys": {"play": "f2"}, "first_run_done": True,
        "pads": [{"id": "vieux", "label": "Klaxon", "file": "pads/k.wav"}]}), "utf-8")
    data = tmp_path / "Local" / "WT Soundboard"
    cfg = Config(data / "config.json")  # l'appli a démarré vide après la panne
    cfg["theme"] = "dark"  # (comme au départ)
    cfg["output_device"] = "CABLE Input"  # choisi dans la nouvelle version
    cfg.add_pad("Nouveau", "pads/n.wav")
    cfg["old_levels_done"] = True  # sons de cette version déjà mesurés
    cfg.save()
    config_mod.copy_old_install(old, data)
    got = Config(data / "config.json")
    assert got["ptt_key"] == "v" and got["sound_volume"] == 1.3 and got["cooldown"] == 7.0
    assert got["theme"] == "light"  # resté comme au départ ici : celui de l'ancienne version
    assert got["output_device"] == "CABLE Input"  # changé ici : gardé
    assert got["hotkeys"]["play"] == "f2" and got["first_run_done"] is True
    assert [p["label"] for p in got["pads"]] == ["Klaxon", "Nouveau"]
    # les sons d'ici ont déjà été mesurés (et peut-être remis à 100 % par le joueur) : seul le
    # son copié de la 2.1.0 sera mesuré (levels.py)
    assert got["old_levels_done"] is True
    assert got["old_levels_todo"] == ["germany/reload/ma_voix.wav"]
    assert config_mod.copy_old_install(old, data) == 0  # rien de plus la fois d'après


def test_old_install_status_says_when_to_ask_again(tmp_path):
    old = _old_install(tmp_path / "ancien")
    data = tmp_path / "data"
    data.mkdir()
    status = config_mod.old_install_status
    assert status(data) == ("", None)
    for done, refused, want in ((True, False, "done"), (False, True, "refused"),
                                (False, False, "retry")):
        (data / "config.json").write_text(json.dumps({
            "old_install_dir": str(old), "old_install_done": done,
            "old_install_refused": refused}), "utf-8")
        assert status(data) == (want, old)
    # réglages écrits par la 2.1.0 (sans la clé) : réussie si les réglages anciens sont là
    (data / "config.json").write_text(json.dumps({"old_install_dir": str(old), "cooldown": 7.0}),
                                      "utf-8")
    assert status(data) == ("done", old)
    (data / "config.json").write_text(json.dumps({"old_install_dir": str(old),
                                                  "cooldown": DEFAULTS["cooldown"]}), "utf-8")
    assert status(data) == ("retry", old)  # tout est comme au départ : la copie avait raté
    (old / "config.json").write_text(json.dumps({"theme": "dark"}), "utf-8")
    assert status(data) == ("done", old)  # rien de choisi là-bas : rien à reprendre
    # l'ancien exe mis à la corbeille (ou dossier choisi à la main, sans exe) : ses sons sont
    # encore là, la reprise ratée est toujours reproposée
    (old / "WTSoundboard.exe").unlink()
    (data / "config.json").write_text(json.dumps({
        "old_install_dir": str(old), "old_install_done": False}), "utf-8")
    assert status(data) == ("retry", old)
    import shutil

    shutil.rmtree(old / "sounds")
    shutil.rmtree(old / "calibration")
    assert status(data) == ("", None)  # plus rien à reprendre là-bas


def test_exe_put_back_in_the_old_folder_uses_the_data_already_taken(tmp_path):
    """MIGRATION-2 : après une reprise réussie, l'exe posé « à la place de l'ancien » (LISEZ-MOI)
    travaille sur les données reprises, pas en silence sur l'ancien dossier."""
    old = _old_install(tmp_path / "Documents" / "WTSoundboard")
    local = tmp_path / "AppData" / "Local"
    profile = local / "WT Soundboard"
    profile.mkdir(parents=True)
    (profile / "config.json").write_text(json.dumps({"old_install_dir": str(old),
                                                     "old_install_done": True}), "utf-8")
    assert config_mod.app_dir(frozen=True, program=old, local=str(local)) == profile
    # REGR-ENTREES-DONNEES-5 : reprise refusée (« Non ») ou incomplète : le joueur a quand même
    # joué avec cette version, tout ce qu'il a fait depuis est dans le profil
    for keys in ({"old_install_done": False, "old_install_refused": True},
                 {"old_install_done": False}):
        (profile / "config.json").write_text(json.dumps({"old_install_dir": str(old), **keys}),
                                             "utf-8")
        assert config_mod.app_dir(frozen=True, program=old, local=str(local)) == profile
    # le profil n'a jamais noté cet ancien dossier : l'ancien dossier reste le bon
    (profile / "config.json").write_text(json.dumps({"cooldown": 7.0}), "utf-8")
    assert config_mod.app_dir(frozen=True, program=old, local=str(local)) == old
    # un autre ancien dossier : pas concerné
    other = _old_install(tmp_path / "Bureau" / "WTSoundboard")
    (profile / "config.json").write_text(json.dumps({"old_install_dir": str(old),
                                                     "old_install_done": True}), "utf-8")
    assert config_mod.app_dir(frozen=True, program=other, local=str(local)) == other


def test_note_and_moved_text_after_taking_the_old_install(tmp_path):
    old = _old_install(tmp_path / "ancien")
    data = tmp_path / "data"
    config_mod.note_old_install(data, old, "retry")
    raw = json.loads((data / "config.json").read_text("utf-8"))
    assert raw["old_install_dir"] == str(old) and raw["old_install_done"] is False
    assert config_mod.leave_moved_note(old, data)
    text = (old / config_mod.MOVED_NOTE).read_text("utf-8")
    assert str(data) in text and "copiés" in text
    raw = (old / config_mod.MOVED_NOTE).read_bytes()  # fins de ligne propres (pas de \r\r\n)
    assert b"\r\r" not in raw and raw.count(b"\n") == 5
    if sys.platform == "win32":
        assert raw.count(b"\r\n") == 5


def test_one_unreadable_sound_does_not_stop_the_settings_coming_back(tmp_path, monkeypatch):
    """Un seul fichier illisible là-bas (OneDrive pas synchronisé, fichier occupé…) : les autres
    sons ET les réglages sont repris ; la reprise est dite incomplète (reproposée), et la fois
    d'après le fichier manquant arrive. Le disque plein, lui, arrête tout de suite."""
    import shutil

    old = _old_install(tmp_path / "ancien")
    (old / "config.json").write_text(json.dumps({"cooldown": 7.0, "ptt_key": "v"}), "utf-8")
    (old / "sounds" / "germany" / "reload" / "autre.wav").write_bytes(b"RIFF-AUTRE")
    data = tmp_path / "Local" / "WT Soundboard"
    real = shutil.copyfile

    def locked(src, dst, *a, **k):
        if Path(src).name == "ma_voix.wav":
            raise PermissionError(13, "fichier occupé")
        return real(src, dst, *a, **k)

    monkeypatch.setattr(shutil, "copyfile", locked)
    with pytest.raises(config_mod.PartialCopy):
        config_mod.copy_old_install(old, data)
    assert (data / "sounds" / "germany" / "reload" / "autre.wav").read_bytes() == b"RIFF-AUTRE"
    assert (data / "calibration" / "gate_x.png").exists()
    assert Config(data / "config.json")["ptt_key"] == "v"  # réglages repris quand même
    assert not (data / "sounds" / "germany" / "reload" / "ma_voix.wav").exists()
    monkeypatch.setattr(shutil, "copyfile", real)
    config_mod.copy_old_install(old, data)
    assert (data / "sounds" / "germany" / "reload" / "ma_voix.wav").read_bytes() == b"RIFF"
    # disque plein : on n'essaie pas tous les autres fichiers
    tried: list[str] = []

    def full(src, dst, *a, **k):
        tried.append(Path(src).name)
        raise OSError(28, "No space left on device")

    other = tmp_path / "Local2"
    monkeypatch.setattr(shutil, "copyfile", full)
    with pytest.raises(OSError) as exc:
        config_mod.copy_old_install(old, other)
    assert not isinstance(exc.value, config_mod.PartialCopy) and len(tried) == 1
    assert not (other / "config.json").exists()


def test_second_try_does_not_bring_back_a_sound_deleted_meanwhile(tmp_path):
    """Après une reprise ratée, le joueur supprime ici un son déjà repris (il part dans la
    corbeille) : la reprise suivante ne le remet pas. Mais un son que l'ancienne version avait
    à la fois dans sa corbeille et à sa place revient bien à sa place."""
    old = _old_install(tmp_path / "ancien")
    reload_dir = old / "sounds" / "germany" / "reload"
    (reload_dir / "garde.wav").write_bytes(b"RIFF-GARDE")
    (old / "sounds" / ".corbeille" / "germany" / "reload").mkdir(parents=True)
    (old / "sounds" / ".corbeille" / "germany" / "reload" / "garde.wav").write_bytes(b"RIFF-GARDE")
    data = tmp_path / "Local" / "WT Soundboard"
    config_mod.copy_old_install(old, data, with_settings=False)
    here = data / "sounds" / "germany" / "reload"
    trash = data / "sounds" / ".corbeille" / "germany" / "reload"
    (here / "ma_voix.wav").rename(trash / "ma_voix.wav")  # 🗑 dans la nouvelle version
    (here / "garde.wav").unlink()  # pas encore copié la première fois (panne)
    config_mod.copy_old_install(old, data)
    assert not (here / "ma_voix.wav").exists() and (trash / "ma_voix.wav").exists()
    assert (here / "garde.wav").read_bytes() == b"RIFF-GARDE"


def test_second_try_does_not_give_a_new_shortcut_a_key_taken_in_the_old_version(tmp_path):
    """Comme à la première reprise : un raccourci que l'ancienne version ne connaissait pas ne
    prend pas une touche que le joueur y avait choisie (sinon F6 = parler ET garder le son)."""
    old = _old_install(tmp_path / "ancien")
    (old / "config.json").write_text(json.dumps({"ptt_key": "f6", "hotkeys": {"play": "f2"}}),
                                     "utf-8")
    first = tmp_path / "premier"
    config_mod.copy_old_install(old, first)
    data = tmp_path / "Local" / "WT Soundboard"
    Config(data / "config.json").save()  # l'appli a démarré vide après une reprise ratée
    config_mod.copy_old_install(old, data)
    for folder in (first, data):
        got = Config(folder / "config.json")
        assert got["ptt_key"] == "f6" and got["hotkeys"]["play"] == "f2"
        assert got["hotkeys"]["save_capture"] == ""  # f6 est déjà la touche pour parler
        assert got["hotkeys"]["toggle"] == DEFAULTS["hotkeys"]["toggle"]


def _old_with_pads(old: Path) -> None:
    (old / "sounds" / "pads").mkdir(parents=True)
    for name in ("klaxon", "sirene"):
        (old / "sounds" / "pads" / f"{name}.wav").write_bytes(b"RIFF" + name.encode())
    (old / "config.json").write_text(json.dumps({
        "config_version": 2, "cooldown": 7.0, "hotkeys": {"play": "f5"}, "pads": [
            {"id": "p1", "label": "Klaxon", "file": "pads/klaxon.wav", "key": "num1", "volume": 1.0},
            {"id": "p2", "label": "Sirène", "file": "pads/sirene.wav", "key": "num2",
             "volume": 1.0}]}), "utf-8")


def test_second_try_after_a_partial_copy_keeps_the_buttons_changed_meanwhile(tmp_path, monkeypatch):
    """REGR-ENTREES-DONNEES-2 : un son de l'ancien dossier ne se lit pas (OneDrive) : la reprise
    est reproposée à chaque lancement. Entre-temps, le joueur change un bouton, en supprime un,
    remet un réglage et un raccourci comme au départ : la reprise refaite n'y touche pas."""
    old = _old_install(tmp_path / "OneDrive" / "Bureau" / "WTSoundboard")
    _old_with_pads(old)
    (old / "sounds" / "germany" / "reload" / "lointain.wav").write_bytes(b"RIFF-LOIN")
    data = tmp_path / "profil"
    real = config_mod._copy_content

    def unreadable(src, dest):
        if src.name == "lointain.wav":
            raise PermissionError(13, "fichier seulement en ligne")
        return real(src, dest)

    monkeypatch.setattr(config_mod, "_copy_content", unreadable)
    for _ in range(2):  # deux lancements de suite
        with pytest.raises(config_mod.PartialCopy):
            config_mod.copy_old_install(old, data)
        config_mod.note_old_install(data, old, "retry")
        cfg = Config(data / "config.json")
        if _ == 0:
            assert [p["label"] for p in cfg["pads"]] == ["Klaxon", "Sirène"]
            assert cfg["cooldown"] == 7.0 and cfg["hotkeys"]["play"] == "f5"
            cfg["pads"][0].update(label="Klaxon fort", key="num7", volume=0.4)
            assert cfg.remove_pad("p2")
            cfg["cooldown"] = DEFAULTS["cooldown"]  # remis comme au départ
            cfg["hotkeys"]["play"] = DEFAULTS["hotkeys"]["play"]
            cfg.add_pad("Nouveau", "pads/n.wav")
            cfg["old_levels_done"] = True  # sons repris déjà remis au niveau commun (levels.py)
            cfg.save()
    got = Config(data / "config.json")
    assert got["old_levels_todo"] == []
    assert [(p["label"], p["key"], p["volume"]) for p in got["pads"]] == [
        ("Klaxon fort", "num7", 0.4), ("Nouveau", "", 1.0)]
    assert got["cooldown"] == DEFAULTS["cooldown"]
    assert got["hotkeys"]["play"] == DEFAULTS["hotkeys"]["play"]
    monkeypatch.setattr(config_mod, "_copy_content", real)
    config_mod.copy_old_install(old, data)  # le fichier se lit enfin : il arrive, rien d'autre
    assert (data / "sounds" / "germany" / "reload" / "lointain.wav").read_bytes() == b"RIFF-LOIN"
    last = Config(data / "config.json")
    assert last["pads"] == got["pads"]
    # le son arrivé enfin sera mesuré à son tour, lui seul (les autres l'ont déjà été)
    assert last["old_levels_done"] is True
    assert last["old_levels_todo"] == ["germany/reload/lointain.wav"]


def test_second_take_by_hand_adds_only_buttons_never_taken(tmp_path):
    """Bouton « Reprendre mes sons de l'ancienne version… » après une reprise réussie : les
    boutons déjà repris (changés ou supprimés ici) restent comme le joueur les a laissés ; un
    bouton ajouté là-bas depuis arrive."""
    old = _old_install(tmp_path / "ancien")
    _old_with_pads(old)
    data = tmp_path / "profil"
    config_mod.copy_old_install(old, data)
    cfg = Config(data / "config.json")
    cfg["pads"] = [dict(cfg["pads"][0], key="f12")]  # Sirène supprimée, Klaxon changé
    cfg["hotkeys"]["play"] = "f8"
    cfg.save()
    raw = json.loads((old / "config.json").read_text("utf-8"))
    raw["pads"].append({"id": "p3", "label": "Cloche", "file": "pads/klaxon.wav"})
    (old / "config.json").write_text(json.dumps(raw), "utf-8")
    now = json.loads((data / "config.json").read_text("utf-8"))
    merged = config_mod.merge_old_settings(raw, now)
    assert [(p["label"], p.get("key")) for p in merged["pads"]] == [("Klaxon", "f12"),
                                                                    ("Cloche", None)]
    assert merged["hotkeys"]["play"] == "f8"
    assert set(merged["old_install_ids"]) == {"p1", "p2", "p3"}


def test_modifier_list_matches_inputs():
    from wt_soundboard import inputs
    assert config_mod.MODIFIER_KEYS == inputs.MODIFIER_KEYS


def test_old_modifier_shortcuts_are_dropped(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({
        "config_version": config_mod.CONFIG_VERSION,
        "fire_key": "ctrl_l", "ptt_key": "alt_l",
        "hotkeys": {"stop": "ctrl_l", "arty_map": "alt_gr", "save_capture": "f6", "arty_quick": "cmd"},
        "pads": [{"id": "a1", "label": "Rire", "file": "rire.wav", "key": "ctrl_r"},
                 {"id": "b2", "label": "Hymne", "file": "h.wav", "key": "f2"}],
    }), encoding="utf-8")
    cfg = Config(path)
    hk = cfg["hotkeys"]
    assert hk["stop"] == "" and hk["arty_map"] == "" and hk["arty_quick"] == ""
    assert hk["save_capture"] == "f6"
    keys = {p["id"]: p["key"] for p in cfg["pads"]}
    assert keys == {"a1": "", "b2": "f2"}
    # la touche de tir et la touche pour parler peuvent rester des touches tenues
    assert cfg["fire_key"] == "ctrl_l" and cfg["ptt_key"] == "alt_l"
    assert sorted(cfg.dropped_keys) == ["alt_gr", "cmd", "ctrl_l", "ctrl_r"]


def test_clean_config_drops_nothing(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"config_version": config_mod.CONFIG_VERSION}), encoding="utf-8")
    assert Config(path).dropped_keys == []
