"""Synchro GitHub : un son créé ou modifié par le joueur n'est jamais écrasé ni effacé."""

import json

import numpy as np
import pytest

from wt_soundboard import sync
from wt_soundboard.library import SoundLibrary

sf = pytest.importorskip("soundfile")


class Remote:
    """Faux GitHub : un dictionnaire {chemin relatif à sounds/: octets}."""

    def __init__(self, files=None):
        self.files = dict(files or {})
        self.calls: list[str] = []
        self.extra_tree: list[dict] = []

    def fetch(self, url):
        self.calls.append(url)
        if url.endswith("/repos/me/sb"):
            return json.dumps({"default_branch": "main"}).encode()
        if "/git/trees/" in url:
            tree = [{"path": "sounds/" + k, "type": "blob", "sha": sync.git_blob_sha(v)}
                    for k, v in self.files.items()]
            return json.dumps({"tree": tree + self.extra_tree}).encode()
        return self.files[url.split("/main/sounds/", 1)[1]]

    def sync(self, dest):
        return sync.sync_sounds("me/sb", dest, fetch=self.fetch)


def _wav(seconds=0.05, value=0.5, rate=22050) -> bytes:
    import io
    buf = io.BytesIO()
    sf.write(buf, np.full(int(rate * seconds), value, np.float32), rate, format="WAV")
    return buf.getvalue()


def _trash(dest):
    root = dest / ".corbeille"
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()) if root.exists() else []


def test_personal_sound_with_the_same_name_goes_to_the_trash_not_overwritten(tmp_path):
    dest = tmp_path / "sounds"
    mine = dest / "usa" / "reload" / "tir.wav"
    mine.parent.mkdir(parents=True)
    mine.write_bytes(b"MA VOIX")
    remote = Remote({"usa/reload/tir.wav": b"GITHUB"})
    stats = remote.sync(dest)
    assert mine.read_bytes() == b"GITHUB"
    assert _trash(dest) == ["usa/reload/tir.wav"]
    assert (dest / ".corbeille" / "usa" / "reload" / "tir.wav").read_bytes() == b"MA VOIX"
    assert stats["downloaded"] == 1 and stats["trashed"] == 1 and stats["kept"] == 0
    # 2e synchro : plus rien à faire, la corbeille ne bouge pas
    stats = remote.sync(dest)
    assert stats["unchanged"] == 1 and stats["downloaded"] == 0 and stats["trashed"] == 0
    assert _trash(dest) == ["usa/reload/tir.wav"]


def test_trash_never_replaces_an_older_trashed_file(tmp_path):
    dest = tmp_path / "sounds"
    old = dest / ".corbeille" / "usa" / "reload" / "tir.wav"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"DEJA A LA CORBEILLE")
    mine = dest / "usa" / "reload" / "tir.wav"
    mine.parent.mkdir(parents=True)
    mine.write_bytes(b"MA VOIX")
    Remote({"usa/reload/tir.wav": b"GITHUB"}).sync(dest)
    assert old.read_bytes() == b"DEJA A LA CORBEILLE"
    assert (old.parent / "tir_2.wav").read_bytes() == b"MA VOIX"


def test_github_sound_edited_locally_is_kept_while_github_has_nothing_new(tmp_path):
    dest = tmp_path / "sounds"
    remote = Remote({"usa/reload/a.wav": b"V1"})
    remote.sync(dest)
    local = dest / "usa" / "reload" / "a.wav"
    local.write_bytes(b"V1 ROGNEE PAR MOI")
    for _ in range(2):  # autant de synchros qu'on veut : ma version reste
        stats = remote.sync(dest)
        assert local.read_bytes() == b"V1 ROGNEE PAR MOI"
        assert stats["kept"] == 1 and stats["downloaded"] == 0 and _trash(dest) == []
    # GitHub publie une nouvelle version : elle arrive, la mienne part à la corbeille
    remote.files["usa/reload/a.wav"] = b"V2"
    stats = remote.sync(dest)
    assert local.read_bytes() == b"V2" and stats["trashed"] == 1 and stats["downloaded"] == 1
    assert (dest / ".corbeille" / "usa" / "reload" / "a.wav").read_bytes() == b"V1 ROGNEE PAR MOI"


def test_untouched_github_sound_is_simply_updated_or_removed(tmp_path):
    dest = tmp_path / "sounds"
    remote = Remote({"usa/reload/a.wav": b"V1", "usa/reload/b.wav": b"B"})
    remote.sync(dest)
    remote.files["usa/reload/a.wav"] = b"V2"
    del remote.files["usa/reload/b.wav"]
    stats = remote.sync(dest)
    assert (dest / "usa" / "reload" / "a.wav").read_bytes() == b"V2"
    assert not (dest / "usa" / "reload" / "b.wav").exists()
    assert stats["downloaded"] == 1 and stats["removed"] == 1 and stats["trashed"] == 0
    assert _trash(dest) == []  # rien à moi là-dedans : pas de corbeille


def test_sound_removed_from_github_but_edited_locally_goes_to_the_trash(tmp_path):
    dest = tmp_path / "sounds"
    remote = Remote({"usa/reload/a.wav": b"V1", "usa/reload/b.wav": b"B"})
    remote.sync(dest)
    (dest / "usa" / "reload" / "b.wav").write_bytes(b"B MODIFIE PAR MOI")
    del remote.files["usa/reload/b.wav"]
    stats = remote.sync(dest)
    assert not (dest / "usa" / "reload" / "b.wav").exists()
    assert (dest / ".corbeille" / "usa" / "reload" / "b.wav").read_bytes() == b"B MODIFIE PAR MOI"
    assert stats["removed"] == 1 and stats["trashed"] == 1
    assert json.loads((dest / sync.MANIFEST).read_text(encoding="utf-8")) == {
        "usa/reload/a.wav": sync.git_blob_sha(b"V1")}


def test_lost_or_damaged_manifest_never_costs_a_local_file(tmp_path):
    dest = tmp_path / "sounds"
    remote = Remote({"usa/reload/a.wav": b"V1", "usa/reload/b.wav": b"B"})
    remote.sync(dest)
    (dest / "usa" / "reload" / "a.wav").write_bytes(b"MODIFIE")
    for content in (None, "{pas du json", "[1, 2]", '{"usa/reload/a.wav": 5}'):
        (dest / "usa" / "reload" / "a.wav").write_bytes(b"MODIFIE")
        if content is None:
            (dest / sync.MANIFEST).unlink()
        else:
            (dest / sync.MANIFEST).write_text(content, encoding="utf-8")
        before = len(_trash(dest))
        remote.sync(dest)
        assert (dest / "usa" / "reload" / "a.wav").read_bytes() == b"V1"
        assert (dest / "usa" / "reload" / "b.wav").read_bytes() == b"B"  # intact : pas retéléchargé
        trash = _trash(dest)
        assert len(trash) == before + 1  # la version modifiée est à la corbeille, à chaque fois
    assert all((dest / ".corbeille" / rel).read_bytes() == b"MODIFIE" for rel in _trash(dest))


def test_file_stays_put_when_the_trash_cannot_be_used(tmp_path, monkeypatch):
    dest = tmp_path / "sounds"
    mine = dest / "usa" / "reload" / "tir.wav"
    mine.parent.mkdir(parents=True)
    mine.write_bytes(b"MA VOIX")

    def refuse(dest_, rel):
        raise PermissionError("corbeille interdite")

    monkeypatch.setattr(sync, "_to_trash", refuse)
    said: list[str] = []
    stats = sync.sync_sounds("me/sb", dest, fetch=Remote({"usa/reload/tir.wav": b"GITHUB"}).fetch,
                             progress=said.append)
    assert mine.read_bytes() == b"MA VOIX"  # ni écrasé ni effacé
    assert stats["kept"] == 1 and stats["downloaded"] == 0
    assert not list(dest.rglob("*.part"))
    assert "usa/reload/tir.wav" not in json.loads((dest / sync.MANIFEST).read_text(encoding="utf-8"))
    assert any("Gardé" in line for line in said)
    # suppression côté GitHub d'un son modifié, corbeille toujours impossible : il reste
    monkeypatch.undo()
    remote = Remote({"usa/reload/z.wav": b"Z"})
    remote.sync(dest)
    (dest / "usa" / "reload" / "z.wav").write_bytes(b"Z A MOI")
    del remote.files["usa/reload/z.wav"]
    monkeypatch.setattr(sync, "_to_trash", refuse)
    stats = remote.sync(dest)
    assert (dest / "usa" / "reload" / "z.wav").read_bytes() == b"Z A MOI" and stats["removed"] == 0


def test_disabled_github_sound_stays_disabled_after_sync(tmp_path):
    dest = tmp_path / "sounds"
    remote = Remote({"usa/reload/a.wav": _wav(value=0.2), "usa/reload/b.wav": _wav(value=0.3)})
    remote.sync(dest)
    lib = SoundLibrary(dest)
    a = dest / "usa" / "reload" / "a.wav"
    assert lib.source_of(a) == "github"
    assert lib.remove(a) == a and not lib.is_enabled(a)  # « supprimé » = désactivé
    lib.set_volume(dest / "usa" / "reload" / "b.wav", 1.5)
    # synchro sans changement, puis avec une nouvelle version du son désactivé
    remote.sync(dest)
    remote.files["usa/reload/a.wav"] = _wav(value=0.4)
    stats = remote.sync(dest)
    assert stats["downloaded"] == 1 and stats["trashed"] == 0
    for library in (lib, SoundLibrary(dest)):  # la bibliothèque ouverte, et une neuve (redémarrage)
        assert not library.is_enabled(a)
        assert library.volume_of(dest / "usa" / "reload" / "b.wav") == 1.5
        assert library.files("usa", "reload") == [dest / "usa" / "reload" / "b.wav"]
        assert library.source_of(a) == "github"
    assert lib.pick("usa", "reload").name == "b.wav"


def test_sound_the_player_recorded_and_restored_from_trash_survives(tmp_path):
    dest = tmp_path / "sounds"
    lib = SoundLibrary(dest)
    mine = lib.add_array(np.full(2205, 0.4, np.float32), 22050, "usa", "reload", "tir")
    mine_bytes = mine.read_bytes()
    remote = Remote({"usa/reload/tir.wav": _wav(value=0.1)})
    remote.sync(dest)
    trashed = lib.trash()
    assert [p.read_bytes() for p in trashed] == [mine_bytes]  # visible dans la corbeille de l'appli
    back = lib.restore(trashed[0])
    assert back.name == "tir_2.wav" and back.read_bytes() == mine_bytes
    remote.sync(dest)  # et la synchro suivante le laisse tranquille
    assert back.read_bytes() == mine_bytes and lib.trash() == []


def test_strange_remote_paths_are_ignored(tmp_path):
    dest = tmp_path / "sounds"
    outside = tmp_path / "dehors.wav"
    remote = Remote({"usa/reload/a.wav": b"A"})
    for bad in ("../dehors.wav", "usa/../../dehors.wav", ".corbeille/usa/reload/x.wav",
                "usa/.cache/x.wav", "/abs.wav", "usa\\reload\\x.wav", "C:/x.wav", ""):
        remote.extra_tree.append({"path": "sounds/" + bad, "type": "blob", "sha": "0" * 40})
    stats = remote.sync(dest)
    assert stats["total"] == 1 and stats["downloaded"] == 1
    assert not outside.exists() and _trash(dest) == []
    assert sorted(p.name for p in dest.rglob("*") if p.is_file()) == [".github_sync.json", "a.wav"]


def test_network_error_in_the_middle_leaves_everything_in_place(tmp_path):
    dest = tmp_path / "sounds"
    mine = dest / "usa" / "reload" / "tir.wav"
    mine.parent.mkdir(parents=True)
    mine.write_bytes(b"MA VOIX")
    remote = Remote({"usa/reload/tir.wav": b"GITHUB"})

    def flaky(url):
        if "raw.githubusercontent" in url:
            raise OSError("réseau coupé")
        return remote.fetch(url)

    with pytest.raises(OSError):
        sync.sync_sounds("me/sb", dest, fetch=flaky)
    assert mine.read_bytes() == b"MA VOIX" and _trash(dest) == []
    assert not list(dest.rglob("*.part"))
