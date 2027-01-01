"""Synchro GitHub : un son créé ou modifié par le joueur n'est jamais écrasé ni effacé."""

import json
import os
import urllib.error
import urllib.parse

import numpy as np
import pytest

from wt_soundboard import library as library_mod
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
        return self.files[urllib.parse.unquote(url.split("/main/sounds/", 1)[1])]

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
    lib.set_enabled(a, False)  # case « Actif » décochée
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
    # effacée à la main appli fermée : au lancement suivant, la synchro la remet… décochée
    a.unlink()
    lib = SoundLibrary(dest)
    assert remote.sync(dest)["downloaded"] == 1 and a.exists()
    assert not lib.is_enabled(a) and not SoundLibrary(dest).is_enabled(a)
    assert lib.files("usa", "reload") == [dest / "usa" / "reload" / "b.wav"]


def test_github_sound_put_in_the_trash_never_comes_back(tmp_path):
    """🗑 sur une voix de GitHub : elle ne revient pas, ni mise à jour, ni sans library.json,
    ni renommée sur le dépôt. « Remettre » la rend à la synchro."""
    dest = tmp_path / "sounds"
    voice = _wav(value=0.2)
    remote = Remote({"usa/reload/voix_1.wav": voice, "usa/reload/voix_2.wav": _wav(value=0.3),
                     "france/reload/voix_1.wav": voice})  # la même voix, ailleurs
    remote.sync(dest)
    lib = SoundLibrary(dest)
    a = dest / "usa" / "reload" / "voix_1.wav"
    gone = lib.remove(a)
    assert not a.exists() and lib.trash() == [gone]
    stats = remote.sync(dest)
    assert stats["refused"] == 1 and stats["downloaded"] == 0 and stats["failed"] == 0
    assert not a.exists() and (dest / "france" / "reload" / "voix_1.wav").exists()
    remote.files["usa/reload/voix_1.wav"] = _wav(value=0.4)  # nouvelle version sur GitHub
    assert remote.sync(dest)["downloaded"] == 0 and not a.exists()
    (dest / "library.json").write_text("abîmé", encoding="utf-8")  # réglages perdus
    lib = SoundLibrary(dest)
    assert remote.sync(dest)["downloaded"] == 0 and not a.exists()
    # le dépôt renomme ses voix (même contenu, même dossier) : la voix refusée ne revient pas
    remote.files["usa/reload/voix_1.wav"] = voice
    remote.sync(dest)
    remote.files = {"usa/reload/voix_01.wav": voice, "usa/reload/voix_02.wav": _wav(value=0.3),
                    "france/reload/voix_1.wav": voice}
    stats = remote.sync(dest)
    assert stats["refused"] == 1 and stats["downloaded"] == 1
    names = sorted(p.name for p in (dest / "usa" / "reload").iterdir())
    assert names == ["voix_02.wav"]
    assert "usa/reload/voix_01.wav" in library_mod.read_refused(dest)
    assert lib.files("usa", "reload") == [dest / "usa" / "reload" / "voix_02.wav"]
    # « Remettre » : la voix revient à sa place, et la synchro la suit de nouveau
    back = lib.restore(gone)
    assert back == a and "usa/reload/voix_1.wav" not in library_mod.read_refused(dest)
    stats = remote.sync(dest)  # (son nom n'est plus sur le dépôt : c'est un son à toi, gardé)
    assert a.exists() and stats["removed"] == 0 and lib.source_of(a) == "local"
    # « Tout remettre » oublie les refus : la voix renommée arrive à la récupération suivante
    assert lib.forget_refused() == 1
    stats = remote.sync(dest)
    assert stats["downloaded"] == 1 and (dest / "usa" / "reload" / "voix_01.wav").exists()
    assert _trash(dest) == []


def test_voice_renamed_by_the_player_never_comes_back_twice(tmp_path):
    """Le joueur renomme une voix (« voix_1 » -> « Allez ») : l'ancien nom ne revient pas, même
    si le dépôt renomme la voix, et même après « Tout remettre » (sinon elle serait en double)."""
    dest = tmp_path / "sounds"
    voice = _wav(value=0.2)
    remote = Remote({"usa/reload/voix_1.wav": voice})
    remote.sync(dest)
    lib = SoundLibrary(dest)
    mine = lib.rename(dest / "usa" / "reload" / "voix_1.wav", "Allez")
    assert remote.sync(dest)["downloaded"] == 0
    remote.files = {"usa/reload/voix_01.wav": voice}  # le dépôt renomme sa voix
    stats = remote.sync(dest)
    assert stats["downloaded"] == 0 and stats["refused"] == 1
    assert lib.refused_count() == 0 and lib.forget_refused() == 0  # (« Tout remettre »)
    assert remote.sync(dest)["downloaded"] == 0
    assert sorted(p.name for p in (dest / "usa" / "reload").iterdir()) == [mine.name]


def test_sound_trashed_during_the_download_is_not_put_back(tmp_path):
    dest = tmp_path / "sounds"
    remote = Remote({"usa/reload/a.wav": b"V1"})
    remote.sync(dest)
    lib = SoundLibrary(dest)
    a = dest / "usa" / "reload" / "a.wav"
    remote.files["usa/reload/a.wav"] = b"V2"

    def fetch(url):
        if url.endswith("/sounds/usa/reload/a.wav"):
            lib.remove(a)  # le joueur clique 🗑 pendant le téléchargement
        return remote.fetch(url)

    stats = sync.sync_sounds("me/sb", dest, fetch=fetch)
    assert stats["refused"] == 1 and stats["downloaded"] == 0 and not a.exists()
    assert [p.read_bytes() for p in lib.trash()] == [b"V1"]


def test_new_voice_trashed_before_the_end_of_its_first_download_is_refused(tmp_path):
    """Premier lancement : une voix arrive, le joueur clique 🗑 dessus avant la fin de la
    récupération (elle n'était pas encore notée « de GitHub ») : elle ne revient pas."""
    dest = tmp_path / "sounds"
    remote = Remote({"usa/reload/a.wav": b"A", "usa/reload/b.wav": b"B"})
    lib = SoundLibrary(dest)
    a = dest / "usa" / "reload" / "a.wav"

    def fetch(url):
        if url.endswith("/sounds/usa/reload/b.wav"):
            lib.remove(a)  # « a » vient d'arriver : 🗑
        return remote.fetch(url)

    assert sync.sync_sounds("me/sb", dest, fetch=fetch)["downloaded"] == 2
    assert "usa/reload/a.wav" in library_mod.read_refused(dest) and lib.refused_count() == 1
    stats = remote.sync(dest)
    assert stats["downloaded"] == 0 and stats["refused"] == 1 and not a.exists()
    assert len(lib.trash()) == 1
    # le même cas quand le réseau coupe juste après
    remote.files["usa/reload/c.wav"] = b"C"
    remote.files["usa/reload/d.wav"] = b"D"
    c = dest / "usa" / "reload" / "c.wav"

    def cut(url):
        if url.endswith("/sounds/usa/reload/d.wav"):
            lib.remove(c)
            raise urllib.error.URLError("réseau coupé")
        return remote.fetch(url)

    with pytest.raises(OSError):
        sync.sync_sounds("me/sb", dest, fetch=cut)
    assert "usa/reload/c.wav" in library_mod.read_refused(dest)
    assert remote.sync(dest)["downloaded"] == 1 and not c.exists()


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
    assert SoundLibrary(dest).source_of(mine) == "local"  # (pas noté comme venu de GitHub)


def test_network_cut_notes_the_sounds_that_already_arrived(tmp_path):
    """Coupure en route : les voix déjà arrivées restent « de GitHub » ; 🗑 sur l'une d'elles
    la refuse, et elle ne revient pas à la récupération suivante."""
    dest = tmp_path / "sounds"
    remote = Remote({"usa/reload/old.wav": b"OLD", "usa/reload/gone.wav": b"GONE"})
    remote.sync(dest)
    remote.files = {"usa/reload/old.wav": b"OLD",
                    **{f"usa/reload/v{i}.wav": b"V%d" % i for i in range(5)}}  # gone.wav retiré
    calls = {"n": 0}

    def flaky(url):
        if "raw.githubusercontent" in url:
            calls["n"] += 1
            if calls["n"] > 3:
                raise urllib.error.URLError("réseau coupé")
        return remote.fetch(url)

    with pytest.raises(OSError):
        sync.sync_sounds("me/sb", dest, fetch=flaky)
    manifest = json.loads((dest / sync.MANIFEST).read_text(encoding="utf-8"))
    arrived = sorted(p.name for p in (dest / "usa" / "reload").glob("v*.wav"))
    assert arrived == ["v0.wav", "v1.wav", "v2.wav"]
    assert sorted(manifest) == ["usa/reload/gone.wav", "usa/reload/old.wav",
                                "usa/reload/v0.wav", "usa/reload/v1.wav", "usa/reload/v2.wav"]
    lib = SoundLibrary(dest)
    v1 = dest / "usa" / "reload" / "v1.wav"
    assert lib.source_of(v1) == "github"
    lib.remove(v1)
    stats = remote.sync(dest)
    assert stats["refused"] == 1 and stats["downloaded"] == 2 and stats["removed"] == 1
    assert not v1.exists() and not (dest / "usa" / "reload" / "gone.wav").exists()
    assert len(lib.trash()) == 1 and not list(dest.rglob("*.part"))


def test_manifest_write_failure_after_a_cut_does_not_hide_the_network_error(tmp_path, monkeypatch):
    dest = tmp_path / "sounds"
    remote = Remote({"usa/reload/a.wav": b"A"})

    def down(url):
        if "raw.githubusercontent" in url:
            raise urllib.error.URLError("réseau coupé")
        return remote.fetch(url)

    def no_disk(*args, **kwargs):
        raise OSError("disque plein")

    monkeypatch.setattr(sync, "_write_manifest", no_disk)
    with pytest.raises(urllib.error.URLError):
        sync.sync_sounds("me/sb", dest, fetch=down)


# ====================================================================== reprise après relecture
def test_sound_recorded_during_the_download_goes_to_the_trash_not_overwritten(tmp_path):
    """Le contrôle « à moi / pas à moi » est refait juste avant de toucher au fichier."""
    dest = tmp_path / "sounds"
    remote = Remote({"usa/reload/a.wav": b"GH-A", "usa/reload/tir.wav": b"GH-TIR"})
    mine = dest / "usa" / "reload" / "tir.wav"

    def fetch(url):
        if url.endswith("/sounds/usa/reload/a.wav"):  # pendant que a.wav se télécharge…
            mine.parent.mkdir(parents=True, exist_ok=True)
            mine.write_bytes(b"MA VOIX")  # …le joueur enregistre « tir »
        return remote.fetch(url)

    stats = sync.sync_sounds("me/sb", dest, fetch=fetch)
    assert (dest / ".corbeille" / "usa" / "reload" / "tir.wav").read_bytes() == b"MA VOIX"
    assert mine.read_bytes() == b"GH-TIR"
    assert stats["trashed"] == 1 and stats["downloaded"] == 2


def test_real_recording_made_during_the_download_survives(tmp_path):
    dest = tmp_path / "sounds"
    lib = SoundLibrary(dest)
    remote = Remote({"usa/reload/a.wav": _wav(value=0.1), "usa/reload/tir.wav": _wav(value=0.2)})
    made: list = []

    def fetch(url):
        if url.endswith("/sounds/usa/reload/a.wav"):
            made.append(lib.add_array(np.full(2205, 0.4, np.float32), 22050, "usa", "reload", "tir"))
            made.append(made[0].read_bytes())
        return remote.fetch(url)

    sync.sync_sounds("me/sb", dest, fetch=fetch, library=lib)
    assert [p.read_bytes() for p in lib.trash()] == [made[1]]  # récupérable dans l'appli
    assert made[0].read_bytes() == remote.files["usa/reload/tir.wav"]


def test_github_copy_edited_during_the_download_of_its_update_is_kept_in_the_trash(tmp_path):
    dest = tmp_path / "sounds"
    remote = Remote({"usa/reload/a.wav": b"V1"})
    remote.sync(dest)
    local = dest / "usa" / "reload" / "a.wav"
    remote.files["usa/reload/a.wav"] = b"V2"

    def fetch(url):
        if url.endswith("/sounds/usa/reload/a.wav"):
            local.write_bytes(b"MA RETOUCHE")  # retouché pendant le téléchargement de V2
        return remote.fetch(url)

    stats = sync.sync_sounds("me/sb", dest, fetch=fetch)
    assert (dest / ".corbeille" / "usa" / "reload" / "a.wav").read_bytes() == b"MA RETOUCHE"
    assert local.read_bytes() == b"V2" and stats["trashed"] == 1


def test_file_appearing_at_the_last_moment_is_never_replaced(tmp_path, monkeypatch):
    """Même entre le dernier contrôle et la pose : la pose ne remplace jamais rien."""
    dest = tmp_path / "sounds"
    remote = Remote({"usa/reload/tir.wav": b"GITHUB"})
    mine = dest / "usa" / "reload" / "tir.wav"
    real_state = sync._state

    def state_then_record(local, sha, old):
        result = real_state(local, sha, old)
        if result == "absent" and local.parent.exists() and list(local.parent.glob(".*.part")):
            local.write_bytes(b"MA VOIX")  # créé juste après le contrôle
        return result

    monkeypatch.setattr(sync, "_state", state_then_record)
    said: list[str] = []
    stats = sync.sync_sounds("me/sb", dest, fetch=remote.fetch, progress=said.append)
    assert mine.read_bytes() == b"MA VOIX"
    assert stats["kept"] == 1 and stats["downloaded"] == 0 and any("Gardé" in s for s in said)
    assert not list(dest.rglob("*.part")) and not list(dest.rglob(".*.part"))
    monkeypatch.undo()
    stats = remote.sync(dest)  # la synchro suivante le met de côté proprement
    assert mine.read_bytes() == b"GITHUB" and stats["trashed"] == 1
    assert (dest / ".corbeille" / "usa" / "reload" / "tir.wav").read_bytes() == b"MA VOIX"


def test_stale_or_damaged_download_is_not_installed_and_is_retried(tmp_path):
    dest = tmp_path / "sounds"
    remote = Remote({"usa/reload/a.wav": b"V1"})
    remote.sync(dest)
    local = dest / "usa" / "reload" / "a.wav"
    remote.files["usa/reload/a.wav"] = b"V2"
    remote.files["usa/reload/neuf.wav"] = b"NEUF"
    lying = {"on": True}

    def fetch(url):
        if lying["on"] and url.endswith("/sounds/usa/reload/a.wav"):
            return b"V1"  # le serveur rend encore l'ancienne version (cache)
        if lying["on"] and url.endswith("/sounds/usa/reload/neuf.wav"):
            return b"<html>erreur</html>"
        return remote.fetch(url)

    said: list[str] = []
    stats = sync.sync_sounds("me/sb", dest, fetch=fetch, progress=said.append)
    assert stats["downloaded"] == 0 and stats["failed"] == 2 and stats["kept"] == 0
    assert local.read_bytes() == b"V1" and not (dest / "usa" / "reload" / "neuf.wav").exists()
    assert sum("Laissé de côté" in line for line in said) == 2
    manifest = json.loads((dest / sync.MANIFEST).read_text(encoding="utf-8"))
    assert manifest == {"usa/reload/a.wav": sync.git_blob_sha(b"V1")}
    lying["on"] = False  # le serveur rend enfin les bons fichiers : tout est réparé
    stats = sync.sync_sounds("me/sb", dest, fetch=fetch)
    assert stats["downloaded"] == 2 and stats["kept"] == 0 and stats["failed"] == 0
    assert local.read_bytes() == b"V2"
    assert (dest / "usa" / "reload" / "neuf.wav").read_bytes() == b"NEUF"
    assert remote.sync(dest)["unchanged"] == 2 and _trash(dest) == []


def test_one_impossible_remote_file_does_not_block_the_others(tmp_path):
    dest = tmp_path / "sounds"
    mine = dest / "usa" / "reload" / "tir.wav"
    mine.parent.mkdir(parents=True)
    mine.write_bytes(b"MA VOIX")
    remote = Remote({"usa/reload/tir.wav/x.wav": b"X",  # un dossier du nom d'un son du joueur
                     "usa/reload/parti.wav": b"P",      # retiré entre la liste et le téléchargement
                     "usa/reload/b.wav": b"B", "usa/reload/c.wav": b"C"})

    def fetch(url):
        if url.endswith("/sounds/usa/reload/parti.wav"):
            raise urllib.error.HTTPError(url, 404, "Not Found", None, None)
        return remote.fetch(url)

    said: list[str] = []
    stats = sync.sync_sounds("me/sb", dest, fetch=fetch, progress=said.append)
    assert (dest / "usa" / "reload" / "b.wav").read_bytes() == b"B"
    assert (dest / "usa" / "reload" / "c.wav").read_bytes() == b"C"
    assert mine.read_bytes() == b"MA VOIX" and _trash(dest) == []
    assert stats["downloaded"] == 2 and stats["failed"] == 2
    manifest = json.loads((dest / sync.MANIFEST).read_text(encoding="utf-8"))
    assert sorted(manifest) == ["usa/reload/b.wav", "usa/reload/c.wav"]
    assert not list(dest.rglob("*.part")) and not list(dest.rglob(".*.part"))
    # une autre erreur du serveur (pas un 404) arrête la synchro, comme une panne de réseau

    def down(url):
        if "raw.githubusercontent" in url:
            raise urllib.error.HTTPError(url, 503, "Service Unavailable", None, None)
        return remote.fetch(url)

    remote.files["usa/reload/d.wav"] = b"D"
    with pytest.raises(OSError):
        sync.sync_sounds("me/sb", dest, fetch=down)


def test_remote_names_windows_cannot_write_are_ignored(tmp_path):
    dest = tmp_path / "sounds"
    bad = ["usa/reload/a?.wav", "usa/reload/a\n.wav", "usa./reload/x.wav", "usa/reload /x.wav",
           "usa/reload/con.wav", "usa/reload/COM1.wav", "usa/reload/nul.tar.wav",
           'usa/reload/a"b.wav', "usa/reload/a|b.wav", "usa/reload/a<b>.wav", "usa/reload/a*.wav",
           "usa/reload/" + "é" * 250 + ".wav", "usa/reload/a\tb.wav", "usa/reload/x.wav."]
    good = ["usa/reload/Tir n°2 (été).wav", "usa/reload/a.b.wav", "germany/ready/Feuer!.ogg",
            "usa/reload/console.wav", "usa/reload/" + "é" * 100 + ".wav"]
    for rel in bad:
        assert not sync._safe_rel(rel), rel
    for rel in good:
        assert sync._safe_rel(rel), rel
    remote = Remote({rel: b"OK" for rel in good})
    for rel in bad[:-1]:  # (le dernier n'a pas une extension de son : déjà écarté avant)
        remote.extra_tree.append({"path": "sounds/" + rel, "type": "blob", "sha": "0" * 40})
    remote.extra_tree.append({"path": "sounds/usa/reload/sans_sha.wav", "type": "blob"})
    said: list[str] = []
    stats = sync.sync_sounds("me/sb", dest, fetch=remote.fetch, progress=said.append)
    assert stats["total"] == len(good) and stats["downloaded"] == len(good) and stats["failed"] == 0
    assert sum("Ignoré" in line for line in said) == len(bad) - 1
    names = sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file())
    assert names == sorted(good + [sync.MANIFEST])


def test_case_only_rename_on_github_does_not_delete_the_sound(tmp_path):
    """Disque qui ignore les majuscules (Windows), SIMULÉ : deux noms pour un même fichier."""
    dest = tmp_path / "sounds"
    remote = Remote({"usa/reload/Tir.wav": b"TIR", "usa/reload/b.wav": b"B"})
    remote.sync(dest)
    upper, lower = dest / "usa" / "reload" / "Tir.wav", dest / "usa" / "reload" / "tir.wav"
    if not lower.exists():  # vrai disque sensible à la casse : on fabrique le second nom
        os.link(upper, lower)
    assert lower.samefile(upper)
    remote.files = {"usa/reload/tir.wav": b"TIR", "usa/reload/b.wav": b"B"}  # renommé sur GitHub
    stats = remote.sync(dest)
    assert stats["unchanged"] == 2 and stats["removed"] == 0 and stats["trashed"] == 0
    assert upper.read_bytes() == b"TIR" and lower.read_bytes() == b"TIR"
    assert sorted(json.loads((dest / sync.MANIFEST).read_text(encoding="utf-8"))) == [
        "usa/reload/b.wav", "usa/reload/tir.wav"]
    # un vrai retrait (aucun nom jumeau) efface toujours la copie intacte
    del remote.files["usa/reload/b.wav"]
    assert remote.sync(dest)["removed"] == 1 and not (dest / "usa" / "reload" / "b.wav").exists()


def test_names_differing_only_by_case_on_github_make_a_single_sound(tmp_path):
    """« Voix.wav » et « voix.wav » sur le dépôt : un seul fichier sous Windows. Un seul est
    gardé : pas de fausse alerte « ta version est dans la corbeille »."""
    dest = tmp_path / "sounds"
    remote = Remote({"usa/reload/Voix.wav": b"A", "usa/reload/voix.wav": b"B",
                     "usa/reload/autre.wav": b"C"})
    said: list[str] = []
    stats = sync.sync_sounds("me/sb", dest, fetch=remote.fetch, progress=said.append)
    assert stats["downloaded"] == 2 and stats["trashed"] == 0 and stats["total"] == 2
    assert _trash(dest) == [] and sum("même nom" in line for line in said) == 1
    stats = remote.sync(dest)
    assert stats["unchanged"] == 2 and stats["trashed"] == 0 and stats["kept"] == 0
    assert _trash(dest) == []


def test_nation_folder_in_capitals_on_github_goes_to_the_app_folder(tmp_path):
    """« USA/ » sur le dépôt : rangé dans « usa/ », noté comme venu de GitHub (donc 🗑 le
    refuse au lieu de le laisser revenir à chaque lancement)."""
    dest = tmp_path / "sounds"
    remote = Remote({"USA/reload/tir.wav": b"T", "usa/reload/b.wav": b"B"})
    remote.sync(dest)
    tir = dest / "usa" / "reload" / "tir.wav"
    assert tir.read_bytes() == b"T"
    assert any(url.endswith("/main/sounds/USA/reload/tir.wav") for url in remote.calls)
    manifest = json.loads((dest / sync.MANIFEST).read_text(encoding="utf-8"))
    assert sorted(manifest) == ["usa/reload/b.wav", "usa/reload/tir.wav"]
    lib = SoundLibrary(dest)
    assert lib.source_of(tir) == "github"
    lib.remove(tir)
    for _ in range(2):
        assert remote.sync(dest)["downloaded"] == 0 and not tir.exists()
    assert len(lib.trash()) == 1


def test_progress_speaks_to_the_player(tmp_path):
    """Pendant la récupération : « Récupération des voix : 1 sur 2 (Suède) », pas de chemin."""
    dest = tmp_path / "sounds"
    remote = Remote({"sweden/reload/voix_1.mp3": b"S", "common/ready/x.wav": b"C"})
    said: list[str] = []
    sync.sync_sounds("me/sb", dest, fetch=remote.fetch, progress=said.append)
    assert "Récupération des voix : 2 sur 2 (Suède)" in said
    assert "Récupération des voix : 1 sur 2 (Toutes les nations)" in said
    assert not [line for line in said if "/" in line or ".mp3" in line or ".wav" in line]


def test_settings_follow_a_personal_sound_into_the_trash(tmp_path):
    dest = tmp_path / "sounds"
    lib = SoundLibrary(dest)
    mine = lib.add_array(np.full(2205, 0.4, np.float32), 22050, "usa", "reload", "tir")
    lib.set_enabled(mine, False)
    lib.set_volume(mine, 1.4)  # (150 % au plus)
    remote = Remote({"usa/reload/tir.wav": _wav(value=0.1), "usa/reload/b.wav": _wav(value=0.2)})
    stats = sync.sync_sounds("me/sb", dest, fetch=remote.fetch, library=lib)
    assert stats["trashed"] == 1
    for library in (lib, SoundLibrary(dest)):  # la bibliothèque ouverte, et une neuve (redémarrage)
        entry = library.entry(mine)
        assert entry.source == "github" and entry.enabled and entry.volume == 1.0  # arrive neuf
    back = lib.restore(lib.trash()[0])
    assert back.name == "tir_2.wav"
    assert not lib.is_enabled(back) and lib.volume_of(back) == 1.4  # le mien retrouve ses réglages
    # un son GitHub désactivé puis retouché : la nouvelle version reste désactivée
    b = dest / "usa" / "reload" / "b.wav"
    lib.set_enabled(b, False)
    b.write_bytes(_wav(value=0.9))
    remote.files["usa/reload/b.wav"] = _wav(value=0.3)
    stats = sync.sync_sounds("me/sb", dest, fetch=remote.fetch, library=lib)
    assert stats["trashed"] == 1 and b.read_bytes() == remote.files["usa/reload/b.wav"]
    assert not lib.is_enabled(b) and not SoundLibrary(dest).is_enabled(b)
    # une bibliothèque qui plante ne casse pas la synchro

    class Broken:
        def moved_to_trash(self, old, new):
            raise RuntimeError("cassée")

    perso = dest / "usa" / "reload" / "neuf.wav"
    perso.write_bytes(b"A MOI")
    remote.files["usa/reload/neuf.wav"] = _wav(value=0.5)
    stats = sync.sync_sounds("me/sb", dest, fetch=remote.fetch, library=Broken())
    assert stats["trashed"] == 1 and perso.read_bytes() == remote.files["usa/reload/neuf.wav"]


def test_github_sync(tmp_path):
    import json as _json

    from wt_soundboard import sync

    remote = {"usa/reload/a.wav": b"AAAA", "germany/reload/b.ogg": b"BBBB"}
    calls = []

    def fake_fetch(url):
        calls.append(url)
        if url.endswith("/repos/me/sb"):
            return _json.dumps({"default_branch": "main"}).encode()
        if "/git/trees/" in url:
            tree = [{"path": "sounds/" + k, "type": "blob", "sha": sync.git_blob_sha(v)}
                    for k, v in remote.items()]
            tree += [{"path": "sounds/usa/reload/.gitkeep", "type": "blob", "sha": "x"},
                     {"path": "README.md", "type": "blob", "sha": "y"}]
            return _json.dumps({"tree": tree}).encode()
        rel = url.split("/main/sounds/", 1)[1]
        return remote[rel]

    dest = tmp_path / "sounds"
    stats = sync.sync_sounds("me/sb", dest, fetch=fake_fetch)
    assert stats["downloaded"] == 2
    assert (dest / "usa/reload/a.wav").read_bytes() == b"AAAA"

    # 2e fois : rien à télécharger
    calls.clear()
    stats = sync.sync_sounds("me/sb", dest, fetch=fake_fetch)
    assert stats == {"downloaded": 0, "unchanged": 2, "removed": 0, "total": 2, "kept": 0,
                     "trashed": 0, "failed": 0, "refused": 0, "put_back": 0}
    assert not any("raw.githubusercontent" in c for c in calls)

    # un son modifié et un supprimé sur GitHub ; un son perso local est conservé
    remote["usa/reload/a.wav"] = b"NEW"
    del remote["germany/reload/b.ogg"]
    (dest / "usa/reload/perso.wav").write_bytes(b"mine")
    stats = sync.sync_sounds("me/sb", dest, fetch=fake_fetch)
    assert stats["downloaded"] == 1 and stats["removed"] == 1
    assert (dest / "usa/reload/a.wav").read_bytes() == b"NEW"
    assert not (dest / "germany/reload/b.ogg").exists()
    assert (dest / "usa/reload/perso.wav").exists()


# ====================================================================== ancienne version, coupures
def test_voice_brought_back_by_an_old_version_goes_back_to_the_trash(tmp_path):
    """MIGRATION-3 : l'ancien exe (2.0.0, qui ne connaît pas les refusés) retélécharge une voix
    supprimée. La synchro suivante la remet à la corbeille sans bruit ; un son à toi posé au
    même endroit n'est jamais touché."""
    dest = tmp_path / "sounds"
    voice = _wav(value=0.2)
    remote = Remote({"usa/reload/voix_1.wav": voice, "usa/reload/voix_2.wav": _wav(value=0.3)})
    remote.sync(dest)
    lib = SoundLibrary(dest)
    a = dest / "usa" / "reload" / "voix_1.wav"
    lib.remove(a)
    a.write_bytes(voice)  # remise par la 2.0.0, à l'identique
    stats = remote.sync(dest)
    assert not a.exists() and stats["refused"] == 1 and stats["downloaded"] == 0
    assert _trash(dest) == ["usa/reload/voix_1.wav"]  # une seule copie à la corbeille
    assert "usa/reload/voix_1.wav" in library_mod.read_refused(dest)
    # GitHub a une nouvelle version, et la 2.0.0 la remet : à la corbeille aussi (une 2e copie)
    remote.files["usa/reload/voix_1.wav"] = newer = _wav(value=0.4)
    a.write_bytes(newer)
    remote.sync(dest)
    assert not a.exists() and len(_trash(dest)) == 2
    # un son à toi, différent, posé à cet endroit : il reste
    a.write_bytes(_wav(value=0.7))
    remote.sync(dest)
    assert a.exists() and len(_trash(dest)) == 2
    # une voix renommée par le joueur puis remise à son nom : c'est son choix, elle reste
    b = dest / "usa" / "reload" / "voix_2.wav"
    renamed = lib.rename(b, "ma_voix")
    lib.rename(renamed, "voix_2")
    remote.sync(dest)
    assert b.exists()


def test_voice_put_back_by_hand_from_the_trash_is_kept(tmp_path):
    """REGR-ENTREES-DONNEES-4 : le joueur regrette une voix supprimée et la remet lui-même à sa
    place avec l'Explorateur (copiée ou déplacée depuis .corbeille) : la synchro suivante la
    garde, ne la refuse plus, et le dit ; une version plus récente de GitHub la met à jour."""
    import shutil
    import time

    dest = tmp_path / "sounds"
    voice = _wav(value=0.2)
    remote = Remote({"usa/reload/voix_1.wav": voice, "usa/reload/voix_2.wav": _wav(value=0.3)})
    remote.sync(dest)
    lib = SoundLibrary(dest)
    a = dest / "usa" / "reload" / "voix_1.wav"
    trashed = lib.remove(a)
    shutil.copy2(trashed, a)  # copiée à la main : l'Explorateur garde la date du fichier
    said: list[str] = []
    stats = sync.sync_sounds("me/sb", dest, fetch=remote.fetch, progress=said.append)
    assert a.read_bytes() == voice and stats["put_back"] == 1 and stats["refused"] == 0
    assert "usa/reload/voix_1.wav" not in library_mod.read_refused(dest)
    assert any("remise à sa place par toi" in m for m in said)
    assert remote.sync(dest)["unchanged"] == 2  # de nouveau une voix de GitHub comme les autres
    # déplacée (pas copiée) depuis la corbeille : plus ancienne que le refus, gardée aussi
    b = dest / "usa" / "reload" / "voix_2.wav"
    old = time.time() - 3600
    os.utime(b, (old, old))
    moved = lib.remove(b)
    moved.rename(b)
    stats = remote.sync(dest)
    assert b.exists() and stats["put_back"] == 1
    # remise à la main, puis GitHub en a une version plus récente : simple mise à jour
    trashed = lib.remove(a)
    shutil.copy2(trashed, a)
    remote.files["usa/reload/voix_1.wav"] = newer = _wav(value=0.4)
    stats = remote.sync(dest)
    assert a.read_bytes() == newer and stats["put_back"] == 1 and stats["trashed"] == 0


def test_damaged_refused_list_does_not_bring_deleted_voices_back(tmp_path):
    """MIGRATION-5 : .github_refus.json rempli de zéros (coupure de courant) : la voix supprimée
    ne revient pas (copie de secours, sinon la corbeille)."""
    dest = tmp_path / "sounds"
    remote = Remote({"usa/reload/voix_1.wav": _wav(value=0.2), "usa/reload/voix_2.wav": _wav(value=0.3)})
    remote.sync(dest)
    a = dest / "usa" / "reload" / "voix_1.wav"
    SoundLibrary(dest).remove(a)
    for backup in (True, False):
        (dest / library_mod.REFUSED_FILE).write_bytes(b"\0" * 120)
        if not backup:
            (dest / ".github_refus.precedent.json").unlink(missing_ok=True)
        stats = remote.sync(dest)
        assert stats["downloaded"] == 0 and stats["refused"] == 1 and not a.exists()


def test_damaged_manifest_comes_back_from_the_previous_version(tmp_path):
    dest = tmp_path / "sounds"
    remote = Remote({"usa/reload/voix_1.wav": _wav(value=0.2)})
    remote.sync(dest)
    remote.files["usa/reload/voix_2.wav"] = _wav(value=0.3)
    remote.sync(dest)  # la version d'avant du manifeste est gardée à côté
    mine = dest / "usa" / "reload" / "voix_1.wav"
    mine.write_bytes(_wav(value=0.9))  # le joueur l'a modifiée : c'est la sienne
    (dest / sync.MANIFEST).write_bytes(b"\0" * 200)
    stats = remote.sync(dest)
    assert stats["kept"] == 1 and stats["trashed"] == 0  # reconnue comme sa version, gardée


def test_network_reuses_one_secure_connection_prepared_in_advance(monkeypatch):
    """LONGUE-PARTIE-1 : préparer la connexion sécurisée (certificats de Windows) bloque Python
    0,1 s ; pendant que le son tourne, ça coupait le faux micro. Elle est préparée une seule
    fois (avant le son), puis la synchro et la mise à jour la réutilisent."""
    import ssl
    import urllib.request

    from wt_soundboard import updater

    made: list = []
    real = ssl.create_default_context
    monkeypatch.setattr(ssl, "create_default_context", lambda *a, **k: made.append(1) or real(*a, **k))
    monkeypatch.setattr(updater, "_tls", None)
    assert updater.prepare_network() is True and len(made) == 1
    seen: list = []

    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self, *a):
            return b"ok"

    monkeypatch.setattr(urllib.request, "urlopen",
                        lambda req, timeout=None, context=None: seen.append(context) or Resp())
    assert sync._get("https://api.github.com/x") == b"ok"
    assert sync._get("https://raw.githubusercontent.com/y") == b"ok"
    handlers: list = []

    def fake_open(self, req, data=None, timeout=None):
        handlers.extend(h for h in self.handlers if isinstance(h, urllib.request.HTTPSHandler))
        return Resp()

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", fake_open)
    updater._open_url("https://api.github.com/z", 4)
    updater._open_url("https://api.github.com/z", 4)
    assert seen == [updater.tls_context()] * 2
    assert handlers and all(h._context is updater.tls_context() for h in handlers)
    assert len(made) == 1  # aucune connexion sécurisée refaite en route
    assert updater.tls_context().verify_mode == ssl.CERT_REQUIRED  # certificats vérifiés


_NO_SSL_SCRIPT = r'''
import importlib.abc, sys
class Block(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path, target=None):
        if name == "_ssl":  # comme « DLL load failed while importing _ssl »
            raise ImportError("DLL load failed while importing _ssl (simulé)")
sys.meta_path.insert(0, Block())
from wt_soundboard.ui import app  # l'appli doit s'ouvrir quand même
from wt_soundboard import sync, updater
assert updater.tls_context() is None and updater.prepare_network() is True
try:
    updater._open_url("https://api.github.com/", 5)
except Exception as exc:
    print("MAJ:" + updater.network_problem(exc))
assert updater.check() is None
print("CHECK:" + updater.last_error)
try:
    sync._get("https://api.github.com/", 5)
except Exception as exc:
    print("SYNC:" + app.github_error_text(exc))
'''


def test_app_still_opens_when_ssl_does_not_load(tmp_path):
    """REGR-ENTREES-DONNEES-1 : un antivirus qui met la DLL de ssl de l'exe en quarantaine
    empêchait l'appli de s'ouvrir (« import ssl » en haut de updater.py). Elle s'ouvre, et ce
    qui se télécharge dit simplement que l'appli est abîmée (BROKEN_HTTPS)."""
    import subprocess
    import sys
    from pathlib import Path

    from wt_soundboard import updater

    root = Path(__file__).resolve().parent.parent
    env = dict(os.environ, PYTHONPATH=str(root), PYTHONDONTWRITEBYTECODE="1")
    done = subprocess.run([sys.executable, "-c", _NO_SSL_SCRIPT], cwd=tmp_path, env=env,
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr[-3000:]
    lines = dict(line.split(":", 1) for line in done.stdout.splitlines() if ":" in line)
    assert lines.get("MAJ") == updater.BROKEN_HTTPS
    assert lines.get("CHECK") == updater.BROKEN_HTTPS
    assert lines.get("SYNC") == updater.BROKEN_HTTPS
