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
    assert pads[2]["id"] and pads[2]["volume"] == 2.0
    assert pads[3]["id"] not in ("", "a1") and pads[3]["volume"] == 1.0
    assert pads[4]["key"] == "" and pads[4]["volume"] == 1.0
    assert len({p["id"] for p in pads}) == len(pads)
    assert all(set(p) == {"id", "label", "file", "key", "volume"} for p in pads)
    assert validate_pads("nimp") == [] and validate_pads(None) == []


def test_pad_helpers_and_atomic_save(tmp_path):
    cfg = Config(tmp_path / "config.json")
    cfg.ensure_sound_folders()
    pad = cfg.add_pad("Rire", "pads/rire.wav", "F2", 3)
    assert pad["key"] == "f2" and pad["volume"] == 2.0 and cfg.pad(pad["id"]) is pad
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
    assert sorted(p.name for p in tmp_path.iterdir()) == ["config.json"]  # aucun fichier temporaire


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
