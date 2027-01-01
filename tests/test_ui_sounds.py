"""Essais de la page « Mes sons » et de la fenêtre « Enregistrer ma voix ».

À lancer avec un écran (sinon tout est sauté) :
    xvfb-run -a -s "-screen 0 1700x1200x24" python -m pytest -q tests/test_ui_sounds.py

Pas de carte son ici : le micro, l'écoute, le navigateur et la fenêtre de choix de fichiers sont
remplacés par de faux objets. L'appli tourne avec ``strict_threads=True`` : le moindre appel à
tkinter hors du fil principal fait échouer l'essai.
"""

from __future__ import annotations

import inspect
import json
import threading
import time
from pathlib import Path

import numpy as np
import pytest

tk = pytest.importorskip("tkinter")
pytest.importorskip("sv_ttk")


def _has_display() -> bool:
    try:
        root = tk.Tk()
    except tk.TclError:
        return False
    root.destroy()
    return True


if not _has_display():
    pytest.skip("pas d'écran", allow_module_level=True)

from wt_soundboard import clips, fx, sync  # noqa: E402
from wt_soundboard.library import LibraryError  # noqa: E402
from wt_soundboard.ui import app as app_mod  # noqa: E402
from wt_soundboard.ui import widgets  # noqa: E402
from wt_soundboard.ui.dialogs import record  # noqa: E402
from wt_soundboard.ui.pages import sounds as sounds_mod  # noqa: E402

SR = 44100
MAIN = threading.main_thread()


# ---------------------------------------------------------------- outils
def pump(app, seconds: float = 0.2) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.update()
        time.sleep(0.005)


def wait(app, condition, timeout: float = 8.0, what: str = "") -> None:
    """Fait vivre l'interface jusqu'à ce que ``condition()`` soit vraie."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        app.update()
        if condition():
            return
        time.sleep(0.005)
    raise AssertionError(f"toujours pas : {what or condition}")


def tone(seconds: float = 0.4, level: float = 0.4) -> np.ndarray:
    t = np.arange(int(SR * seconds)) / SR
    return (level * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


def voice(before: float = 0.6, speech: float = 0.8, after: float = 0.6) -> np.ndarray:
    """Un « mot » entouré de silence, comme un enregistrement au micro."""
    return np.concatenate([np.zeros(int(SR * before), np.float32), tone(speech),
                           np.zeros(int(SR * after), np.float32)])


def toasts(app) -> list[tuple[str, str]]:
    return [(t.kind, t.text) for t in app.toasts.toasts]


def toast_button(app, label: str):
    for toast in app.toasts.toasts:
        for child in toast.winfo_children():
            if child.winfo_class() == "TButton" and str(child.cget("text")) == label:
                return child
    raise AssertionError(f"pas de bouton « {label} » dans les messages : {toasts(app)}")


def shown_rows(page) -> list:
    return [row for row in page.rows if row.shown]


def row_named(page, name: str):
    for row in shown_rows(page):
        if row.entry is not None and row.entry.name == name:
            return row
    raise AssertionError(f"pas de ligne « {name} » : {[r.entry.name for r in shown_rows(page)]}")


def loaded(page) -> bool:
    return not page._loading and not page._dirty and page._fill_job is None  # noqa: SLF001


@pytest.fixture
def app(tmp_path):
    a = app_mod.App(tmp_path, network=False, listen=False, strict_threads=True)
    a.geometry("+0+0")
    pump(a, 0.15)
    yield a
    widgets.Dialog.auto = None
    if not a._closing:  # noqa: SLF001 - (un essai a pu fermer l'appli lui-même)
        end = time.monotonic() + 60  # fin des fils de fond du démarrage
        while a._bg_threads and time.monotonic() < end:  # noqa: SLF001
            a.update()
            time.sleep(0.005)
    errors, violations = list(a.errors), list(a.thread_violations)
    a.close()
    assert a.live_threads() == [] and errors == [] and violations == []


@pytest.fixture
def page(app):
    """La page ouverte sur France / Rechargement avec trois sons."""
    lib = app.engine.library
    app.set_nation("france")  # (comme un clic sur le drapeau : la nation est sûre)
    for name in ("Chargez", "Obus engagé", "On recharge"):
        lib.add_array(tone(), SR, "france", "reload", name)
    lib.add_array(tone(), SR, "france", "ready", "Canon prêt")
    lib.add_array(tone(), SR, "usa", "reload", "Reloading")
    app.show_page("sounds")
    p = app.pages["sounds"]
    wait(app, lambda: loaded(p) and len(shown_rows(p)) == 3, what="la liste de France")
    return p


class FakeAudio:
    """Remplace l'écoute dans le casque : note qui appelle, et depuis quel fil."""

    def __init__(self, app, monkeypatch, length: float = 1.0, error: str | None = None):
        self.calls: list[tuple[object, str]] = []
        self.stops = 0
        self.length, self.error = length, error
        audio = app.engine.audio
        monkeypatch.setattr(audio, "preview", self.preview)
        monkeypatch.setattr(audio, "stop_preview", self.stop_preview)
        monkeypatch.setattr(audio, "play_file", self.forbidden)
        monkeypatch.setattr(audio, "play_array", self.forbidden)
        self.audio = audio

    def preview(self, x_or_path, sr=None):
        self.calls.append((x_or_path, threading.current_thread().name))
        self.audio.preview_error = self.error
        return 0.0 if self.error else self.length

    def stop_preview(self):
        self.stops += 1

    def forbidden(self, *args, **kwargs):  # « écouter » ne doit jamais partir dans le micro
        raise AssertionError("la page ne doit jouer que dans le casque (audio.preview)")


# ================================================================ la page se construit
def test_page_builds_and_lists_sounds(app, page):
    assert type(page).__name__ == "SoundsPage" and page.key == "sounds"
    assert [r.entry.name for r in shown_rows(page)] == ["Chargez", "Obus engagé", "On recharge"]
    assert (page.nation, page.event) == ("france", "reload")
    assert page.picker.get() == "france" and page.tabs.get() == "reload"
    row = row_named(page, "Chargez")
    assert str(row.duration.cget("text")) == "0,4 s"
    assert str(row.origin.cget("text")) == "à toi"
    assert row.enabled.get() is True and abs(row.volume.get() - 1.0) < 1e-6
    assert "3 sons actifs" in str(page.info.cget("text"))
    assert str(page.trash_button.cget("text")) == "🗑 Corbeille (vide)"
    assert page.tabs._counts == {"reload": 3, "ready": 1}  # noqa: SLF001
    # libellés des boutons principaux (repris par la page Aide)
    assert str(page.record_button.cget("text")) == "🎙 Enregistrer ma voix"
    assert str(page.files_button.cget("text")) == "📁 Ajouter des fichiers…"
    assert str(page.capture_button.cget("text")) in ("🎧 Depuis le son du jeu", "🎧 Son du jeu")
    assert str(page.fx_button.cget("text")) == "➕ Bruitages"
    # récupérer les voix toutes prêtes : dit avec des mots du joueur, pas « GitHub »
    assert str(page.sync_button.cget("text")) == "⟳ Récupérer les voix"
    assert str(page.upload_button.cget("text")) == "Partager mes sons…"
    # le drapeau inventé « Toutes les nations » a son nom écrit dessous
    assert page.picker.tiles["common"].badge_label.cget("text") == "Toutes · 0"
    assert page.picker.tiles["france"].badge_label.cget("text") == "4"  # (3 + 1 « Canon prêt »)


def test_empty_folder_says_what_to_do(app):
    app.set_nation("italy")
    app.show_page("sounds")
    page = app.pages["sounds"]
    wait(app, lambda: loaded(page) and page._loaded_once, what="le dossier vide")  # noqa: SLF001
    assert shown_rows(page) == []
    assert page.empty.winfo_manager() and not page.list_box.winfo_manager()
    assert page.empty_dot.text == "Aucun son ici pour l'instant."
    assert "Enregistre ta voix" in str(page.empty_text.cget("text"))
    # pas d'Internet au premier lancement : la liste vide propose les voix toutes prêtes
    assert page.empty_sync.winfo_manager() and "voix toutes prêtes" in str(page.empty_sync.cget("text"))
    calls = []
    app.sync_sounds = lambda *a, **k: calls.append("sync")
    page.empty_sync.invoke()
    assert calls == ["sync"]
    page.on_event("sync", {"state": "start"})
    assert page.empty_sync.instate(["disabled"])
    page.on_event("sync", {"state": "done"})
    assert page.empty_sync.instate(["!disabled"])
    del app.sync_sounds
    # avec un son de secours, la page dit que l'appli joue celui-là en attendant
    app.engine.library.add_array(tone(), SR, "common", "reload", "Secours")
    app.refresh_library()
    wait(app, lambda: "Toutes les nations" in str(page.empty_text.cget("text")), what="le secours")
    # « Canon prêt » éteint : la page le dit
    page.tabs._clicked("ready")  # noqa: SLF001
    wait(app, lambda: loaded(page) and page.event == "ready")
    assert "éteint" in str(page.empty_text.cget("text"))


def test_unknown_nation_shows_all_nations_not_a_random_one(app, monkeypatch):
    """Nation pas encore connue : la page s'ouvre sur « Toutes les nations », pas sur une
    nation que le joueur n'a pas choisie (les sons ajoutés iraient là sans qu'il le sache) :
    ni « États-Unis » (la valeur de départ), ni une nation choisie à la main un jour."""
    app.cfg["nation_mode"], app.cfg["manual_nation"], app.cfg["last_nation"] = "auto", "italy", ""
    monkeypatch.setattr(app.engine, "nation", None)
    assert app.known_nation() is None and app.current_nation() == "italy"
    app.show_page("sounds")
    page = app.pages["sounds"]
    wait(app, lambda: loaded(page) and page._loaded_once, what="la page")  # noqa: SLF001
    assert page.nation == "common" and page.picker.get() == "common"
    assert str(page.nation_label.cget("text")) == "Toutes les nations"


def test_nation_and_event_choice(app, page):
    page.picker._clicked("usa")  # noqa: SLF001 - comme un clic sur le drapeau
    wait(app, lambda: loaded(page) and [r.entry.name for r in shown_rows(page)] == ["Reloading"])
    assert str(page.nation_label.cget("text")) == "États-Unis"
    page.picker._clicked("france")  # noqa: SLF001
    page.tabs._clicked("ready")  # noqa: SLF001 - comme un clic sur l'onglet
    wait(app, lambda: loaded(page) and [r.entry.name for r in shown_rows(page)] == ["Canon prêt"])
    assert "éteint" in str(page.info.cget("text"))  # « Canon prêt » n'est pas allumé dans Réglages
    # la page suit la nation du jeu tant que le joueur n'a rien choisi ici… ensuite elle reste
    app.show_page("home")
    app.set_nation("usa")
    app.show_page("sounds")
    pump(app, 0.1)
    assert page.nation == "france"


def test_broken_file_is_shown_in_red_not_played(app, page, monkeypatch):
    audio = FakeAudio(app, monkeypatch)
    (app.cfg.sounds_path / "france" / "reload" / "Abîmé.wav").write_bytes(b"pas un son")
    page.reload()
    wait(app, lambda: loaded(page) and len(shown_rows(page)) == 4)
    row = row_named(page, "Abîmé")
    assert "illisible" in str(row.name.cget("text")) and str(row.name.cget("style")) == "Error.TLabel"
    assert row.play.instate(["disabled"]) and row.edit.instate(["disabled"])
    assert "illisible" in str(page.info.cget("text"))
    row.play.invoke()
    pump(app, 0.2)
    assert audio.calls == []
    # mais on peut toujours le mettre à la corbeille
    row.trash.invoke()
    wait(app, lambda: loaded(page) and len(shown_rows(page)) == 3)


# ================================================================ une ligne : actif, volume, écouter
def test_checkbox_enables_and_disables(app, page):
    lib = app.engine.library
    row = row_named(page, "Chargez")
    row.check.invoke()
    assert lib.is_enabled(row.entry.path) is False
    assert str(row.name.cget("style")) == "Muted.TLabel"
    assert "2 sons actifs" in str(page.info.cget("text"))
    wait(app, lambda: loaded(page))
    row.check.invoke()
    assert lib.is_enabled(row.entry.path) is True
    assert "3 sons actifs" in str(page.info.cget("text"))


def test_checkbox_error_is_shown_and_undone(app, page, monkeypatch):
    def refuse(path, enabled):
        raise LibraryError("Impossible d'enregistrer ce réglage (disque plein ?).")

    monkeypatch.setattr(app.engine.library, "set_enabled", refuse)
    row = row_named(page, "Chargez")
    row.check.invoke()
    assert row.enabled.get() is True  # la case revient comme avant
    assert ("error", "Impossible d'enregistrer ce réglage (disque plein ?).") in toasts(app)


def test_volume_slider_is_saved_when_it_stops(app, page, monkeypatch):
    lib = app.engine.library
    monkeypatch.setattr(sounds_mod, "VOLUME_SAVE_MS", 60)
    row = row_named(page, "Obus engagé")
    calls = []
    real = lib.set_volume
    monkeypatch.setattr(lib, "set_volume", lambda p, v: (calls.append(v), real(p, v))[1])
    for value in (1.1, 1.2, 1.4):  # le curseur bouge : rien n'est écrit à chaque pas
        row.volume.set(value)
        page.volume_moved(row)
    assert calls == []
    wait(app, lambda: calls == [1.4], what="le volume rangé une seule fois")
    assert abs(lib.volume_of(row.entry.path) - 1.4) < 1e-6
    # quitter la page range tout de suite un volume en attente
    monkeypatch.setattr(sounds_mod, "VOLUME_SAVE_MS", 60_000)
    row.volume.set(0.5)
    page.volume_moved(row)
    app.show_page("home")
    assert abs(lib.volume_of(row.entry.path) - 0.5) < 1e-6


def test_volume_slider_has_the_editor_limit_and_warning(app, page, monkeypatch):
    """UI-PAGES-SONS-1 : le curseur d'un son s'arrête à 150 % comme celui de l'éditeur (100 %
    au même endroit) et, au-dessus de 100 %, prévient comme l'éditeur : « Plus fort que tes
    autres sons… » (valeur en orange, infobulle, et un message en passant au-dessus)."""
    from wt_soundboard import library
    from wt_soundboard.ui.dialogs import editor

    told = []
    monkeypatch.setattr(app, "toast", lambda text, kind="info", ms=0, **kw: told.append((kind, text)))
    row = row_named(page, "Obus engagé")
    slider = row.slider
    assert sounds_mod.VOLUME_MAX == library.VOLUME_MAX == editor.VOLUME_MAX == 1.5
    assert float(slider.scale.cget("to")) == pytest.approx(editor.VOLUME_MAX)
    assert not slider.loud and editor.LOUD not in slider.tip_text()
    row.volume.set(1.25)
    slider._moved("")  # comme un glissement du curseur
    assert slider.loud and str(slider.value_label.cget("style")) == "Warn.TLabel"
    assert editor.LOUD in slider.tip_text() and told == [("warn", editor.LOUD)]
    row.volume.set(1.5)
    slider._moved("")
    assert told == [("warn", editor.LOUD)]  # une fois par passage au-dessus de 100 %
    row.volume.set(1.0)
    slider._moved("")
    assert not slider.loud and str(slider.value_label.cget("style")) == "Muted.TLabel"
    # un ancien réglage à 200 % est relu à 150 %
    assert app.engine.library.set_volume(row.entry.path, 2.0) == 1.5


def test_listen_uses_headphones_only_and_toggles(app, page, monkeypatch):
    audio = FakeAudio(app, monkeypatch, length=30.0)
    row = row_named(page, "Chargez")
    row.play.invoke()
    assert str(row.play.cget("text")) == "⏹"
    wait(app, lambda: len(audio.calls) == 1 and page._play_until is not None)  # noqa: SLF001
    path, thread = audio.calls[0]
    assert path == row.entry.path
    assert thread != MAIN.name  # l'ouverture de la sortie peut bloquer : jamais dans le fil principal
    # un autre son remplace l'écoute en cours
    other = row_named(page, "On recharge")
    other.play.invoke()
    wait(app, lambda: len(audio.calls) == 2)
    assert str(row.play.cget("text")) == "▶" and str(other.play.cget("text")) == "⏹"
    # un second clic arrête
    other.play.invoke()
    assert audio.stops == 1 and str(other.play.cget("text")) == "▶" and page.playing is None
    # changer de page arrête l'écoute
    row.play.invoke()
    wait(app, lambda: len(audio.calls) == 3)
    app.show_page("home")
    assert audio.stops == 2 and page.playing is None


def test_listen_button_comes_back_at_the_end(app, page, monkeypatch):
    FakeAudio(app, monkeypatch, length=0.05)
    row = row_named(page, "Chargez")
    row.play.invoke()
    wait(app, lambda: page._play_until is not None)  # noqa: SLF001
    wait(app, lambda: page.playing is None and str(row.play.cget("text")) == "▶",
         what="le bouton redevient ▶ à la fin du son")


def test_listen_error_shows_the_reason(app, page, monkeypatch):
    FakeAudio(app, monkeypatch, error="Je ne trouve pas ton casque ou tes haut-parleurs.")
    row = row_named(page, "Chargez")
    row.play.invoke()
    wait(app, lambda: ("warn", "Je ne trouve pas ton casque ou tes haut-parleurs.") in toasts(app))
    assert str(row.play.cget("text")) == "▶" and page.playing is None


def test_listen_without_sound_card_says_so(app, page):
    """Le vrai moteur audio, sans carte son : un message, pas de plantage."""
    row = row_named(page, "Chargez")
    row.play.invoke()
    wait(app, lambda: any(kind == "warn" for kind, _ in toasts(app)), what="le message d'écoute")
    assert page.playing is None


# ================================================================ modifier, renommer, déplacer
def test_edit_opens_editor_with_source(app, page, monkeypatch):
    seen = {}

    def fake_editor(x, sr, **kw):
        seen.update(kw, x=x, sr=sr, thread=threading.current_thread())

    monkeypatch.setattr(app, "open_editor", fake_editor)
    row = row_named(page, "Obus engagé")
    row.edit.invoke()
    wait(app, lambda: "x" in seen, what="l'éditeur")
    assert seen["source_path"] == row.entry.path and seen["name"] == "Obus engagé"
    assert (seen["nation"], seen["event"], seen["sr"]) == ("france", "reload", SR)
    assert len(seen["x"]) == len(tone()) and seen["thread"] is MAIN
    assert callable(seen["on_saved"])


def test_edit_error_paths(app, page, monkeypatch):
    row = row_named(page, "Chargez")
    monkeypatch.setattr(clips, "load_clip", lambda p: (_ for _ in ()).throw(
        clips.ClipError("Ce fichier est abîmé : impossible de le lire.")))
    row.edit.invoke()
    wait(app, lambda: any("Ce fichier est abîmé" in text for _, text in toasts(app)))
    app.toasts.clear()
    # l'éditeur lui-même plante : une phrase, pas une trace
    monkeypatch.setattr(clips, "load_clip", lambda p: (tone(), SR))
    monkeypatch.setattr(app, "open_editor", lambda *a, **k: 1 / 0)
    row.edit.invoke()
    wait(app, lambda: any(kind == "error" and text.startswith("Impossible d'ouvrir l'éditeur.")
                          for kind, text in toasts(app)))


def test_saved_sound_is_shown_in_its_folder(app, page):
    """Après l'éditeur (on_saved) : la page va dans le dossier du son et le montre."""
    new = app.engine.library.add_array(tone(), SR, "usa", "ready", "Ready")
    page._saved(new)  # noqa: SLF001 - c'est le on_saved donné à l'éditeur
    wait(app, lambda: loaded(page) and [r.entry.name for r in shown_rows(page)] == ["Ready"])
    assert (page.nation, page.event) == ("usa", "ready")
    assert page.picker.get() == "usa" and page.tabs.get() == "ready"
    row = row_named(page, "Ready")  # le nouveau son est mis en avant un instant
    assert row.flash and str(row.name.cget("style")) == "Accent.TLabel"
    assert page._focus is None  # noqa: SLF001


def test_rename(app, page):
    lib = app.engine.library
    row = row_named(page, "Chargez")
    old = row.entry.path
    widgets.Dialog.auto = lambda dlg: (dlg.var.set("Feu à volonté"), dlg.accept())
    page.rename_sound(row)
    wait(app, lambda: loaded(page) and "Feu à volonté" in [r.entry.name for r in shown_rows(page)])
    assert not old.exists() and (old.parent / "Feu à volonté.wav").exists()
    assert ("ok", "Renommé : « Feu à volonté ».") in toasts(app)
    # nom déjà pris : la raison s'affiche dans la fenêtre, rien ne bouge
    errors = []

    def taken(dlg):
        dlg.var.set("On recharge")
        dlg.accept()
        errors.append(str(dlg.body.winfo_children()[-1].cget("text")))
        dlg.cancel()

    widgets.Dialog.auto = taken
    page.rename_sound(row_named(page, "Feu à volonté"))
    assert errors and "déjà pris" in errors[0]
    assert (old.parent / "Feu à volonté.wav").exists()
    assert len(lib.entries("france", "reload")) == 3


def test_rename_keeps_pad_working(app, page):
    row = row_named(page, "Chargez")
    pad = app.cfg.add_pad(label="Chargez", file=app.cfg.pad_file(row.entry.path))
    widgets.Dialog.auto = lambda dlg: (dlg.var.set("Tirez"), dlg.accept())
    page.rename_sound(row)
    wait(app, lambda: loaded(page) and "Tirez" in [r.entry.name for r in shown_rows(page)])
    assert app.engine.pad_path(app.cfg.pad(pad["id"])).name == "Tirez.wav"


def test_move_to_another_nation(app, page):
    row = row_named(page, "Chargez")
    old = row.entry.path
    dlg = page.move_sound(row)
    pump(app, 0.1)
    # le même nom que partout sur la page
    assert str(dlg.picker.tiles["common"].text_label.cget("text")) == "Toutes les nations"
    dlg.accept()  # sans rien changer : il est déjà là
    assert "déjà rangé ici" in str(dlg.error.cget("text")) and not dlg.closed
    dlg.picker.set("germany")
    dlg.tabs.set("ready")
    dlg.accept()
    assert dlg.closed and not old.exists()
    new = app.cfg.sounds_path / "germany" / "ready" / "Chargez.wav"
    assert new.exists()
    wait(app, lambda: loaded(page) and len(shown_rows(page)) == 2)
    assert any("Allemagne · Canon prêt" in text for _, text in toasts(app))
    assert not any("sous le nom" in text for _, text in toasts(app))
    toast_button(app, "Voir").invoke()
    wait(app, lambda: loaded(page) and [r.entry.name for r in shown_rows(page)] == ["Chargez"])
    assert (page.nation, page.event) == ("germany", "ready")


def test_move_says_the_new_name_when_it_changes(app, page):
    """Le nom était pris dans l'autre nation : le message dit le nom que le son a pris."""
    app.engine.library.add_array(tone(), SR, "germany", "reload", "Chargez")
    dlg = page.move_sound(row_named(page, "Chargez"))
    pump(app, 0.1)
    dlg.picker.set("germany")
    dlg.accept()
    assert dlg.closed and (app.cfg.sounds_path / "germany" / "reload" / "Chargez_2.wav").exists()
    assert any("Allemagne · Rechargement, sous le nom « Chargez_2 »" in text
               for _, text in toasts(app))


def test_row_menu(app, page, monkeypatch):
    posted = []
    monkeypatch.setattr(sounds_mod, "post_menu", lambda menu, x, y: posted.append(menu))
    row = row_named(page, "Chargez")
    row.more.invoke()
    assert posted == [page.row_menu] and page._menu_row is row  # noqa: SLF001
    labels = [page.row_menu.entrycget(i, "label") for i in (0, 1, 3)]
    assert labels == ["Renommer…", "Ranger dans une autre nation…", "Mettre à la corbeille"]
    page.row_menu.invoke(3)
    wait(app, lambda: loaded(page) and len(shown_rows(page)) == 2)
    widgets.Dialog.auto = lambda dlg: dlg.cancel()
    page.open_row_menu(row_named(page, "On recharge"))
    page.row_menu.invoke(0)  # Renommer… puis Annuler : rien ne change
    page.row_menu.invoke(1)  # Ranger… puis Annuler
    pump(app, 0.2)
    assert len(app.engine.library.entries("france", "reload")) == 2


# ================================================================ corbeille
def test_trash_with_undo(app, page):
    lib = app.engine.library
    row = row_named(page, "Chargez")
    path = row.entry.path
    row.trash.invoke()
    assert not path.exists() and len(lib.trash()) == 1  # déplacé, jamais effacé
    wait(app, lambda: loaded(page) and len(shown_rows(page)) == 2)
    assert ("info", "« Chargez » est dans la corbeille.") in toasts(app)
    assert str(page.trash_button.cget("text")) == "🗑 Corbeille (1)"
    toast_button(app, "Annuler").invoke()
    assert path.exists() and lib.trash() == []
    wait(app, lambda: loaded(page) and len(shown_rows(page)) == 3)
    assert ("ok", "« Chargez » est revenu.") in toasts(app)
    assert str(page.trash_button.cget("text")) == "🗑 Corbeille (vide)"


def test_trash_error_is_shown(app, page, monkeypatch):
    monkeypatch.setattr(app.engine.library, "remove", lambda p: (_ for _ in ()).throw(
        LibraryError("Impossible de mettre Chargez.wav à la corbeille (fichier utilisé).")))
    row_named(page, "Chargez").trash.invoke()
    assert ("error", "Impossible de mettre Chargez.wav à la corbeille (fichier utilisé).") in toasts(app)
    assert len(shown_rows(page)) == 3


def test_github_sound_goes_to_the_trash_for_good(app, page):
    """🗑 sur une voix toute prête : elle part vraiment à la corbeille et ne reviendra pas."""
    lib = app.engine.library
    row = row_named(page, "Obus engagé")
    path = row.entry.path
    rel = path.relative_to(app.cfg.sounds_path).as_posix()
    (app.cfg.sounds_path / ".github_sync.json").write_text(json.dumps({rel: "abc"}), encoding="utf-8")
    lib.clear_cache()
    page.reload()
    wait(app, lambda: loaded(page) and str(row.origin.cget("text")) == "toute prête")
    row.trash.invoke()
    assert not path.exists() and len(lib.trash()) == 1 and lib.refused_count() == 1
    assert ("info", "« Obus engagé » est dans la corbeille : il ne reviendra pas.") in toasts(app)
    assert not any("GitHub" in text or "décoché" in text for _, text in toasts(app))
    wait(app, lambda: loaded(page) and len(shown_rows(page)) == 2)
    assert str(page.trash_button.cget("text")) == "🗑 Corbeille (1)"
    toast_button(app, "Annuler").invoke()
    assert path.exists() and lib.trash() == [] and lib.refused_count() == 0
    wait(app, lambda: loaded(page) and len(shown_rows(page)) == 3)


def test_trash_emptied_by_hand_can_still_bring_back_the_voices(app, page):
    """Corbeille vidée dans l'Explorateur : « Tout remettre » fait revenir les voix toutes
    prêtes supprimées (elles arriveront à la prochaine récupération)."""
    lib = app.engine.library
    path = row_named(page, "Obus engagé").entry.path
    rel = path.relative_to(app.cfg.sounds_path).as_posix()
    (app.cfg.sounds_path / ".github_sync.json").write_text(json.dumps({rel: "abc"}), encoding="utf-8")
    lib.clear_cache()
    gone = lib.remove(path)
    gone.unlink()  # effacé à la main
    app.refresh_library()
    wait(app, lambda: loaded(page) and len(shown_rows(page)) == 2 and page._refused == 1)  # noqa: SLF001
    assert str(page.trash_button.cget("text")) == "🗑 Corbeille (vide)"
    assert page.trash_button.instate(["!disabled"])
    page.trash_button.invoke()
    dlg = widgets.Dialog.current
    pump(app, 0.1)
    assert dlg.all_button.instate(["!disabled"]) and dlg.lines == {}
    assert "« Tout remettre » les fera revenir" in str(dlg.empty.cget("text"))
    app.toasts.clear()
    dlg.restore_all()
    wait(app, lambda: lib.refused_count() == 0, what="les refus oubliés")
    wait(app, lambda: any("reviendront à la prochaine récupération" in text
                          for _, text in toasts(app)), what="le message")
    pump(app, 0.05)
    assert dlg.all_button.instate(["disabled"])
    dlg.close()


def test_trash_restoring_the_last_voice_says_the_trash_is_empty(app, page):
    """« Remettre » la seule voix toute prête supprimée : la corbeille est vide, sans phrase
    sur des voix supprimées (il n'y en a plus)."""
    lib = app.engine.library
    path = row_named(page, "Obus engagé").entry.path
    rel = path.relative_to(app.cfg.sounds_path).as_posix()
    (app.cfg.sounds_path / ".github_sync.json").write_text(json.dumps({rel: "abc"}), encoding="utf-8")
    lib.clear_cache()
    lib.remove(path)
    app.refresh_library()
    wait(app, lambda: loaded(page) and page._refused == 1)  # noqa: SLF001
    page.trash_button.invoke()
    dlg = widgets.Dialog.current
    pump(app, 0.1)
    assert len(dlg.lines) == 1
    dlg.restore(next(iter(dlg.lines)))
    pump(app, 0.05)
    assert path.exists() and lib.refused_count() == 0
    assert str(dlg.empty.cget("text")) == "La corbeille est vide."
    assert dlg.all_button.instate(["disabled"])
    dlg.close()


def test_trash_window_restores(app, page, monkeypatch):
    audio = FakeAudio(app, monkeypatch)
    lib = app.engine.library
    for name in ("Chargez", "On recharge"):
        row_named(page, name).trash.invoke()
    wait(app, lambda: loaded(page) and str(page.trash_button.cget("text")) == "🗑 Corbeille (2)")
    app.toasts.clear()
    page.trash_button.invoke()
    dlg = widgets.Dialog.current
    pump(app, 0.1)
    assert dlg is not None and len(dlg.lines) == 2
    first = next(iter(dlg.lines))
    line = dlg.lines[first]
    [child for child in line.winfo_children() if str(child.cget("text")) == "▶"][0].invoke()
    wait(app, lambda: len(audio.calls) == 1)
    assert audio.calls[0][1] != MAIN.name
    line.restore_button.invoke()
    assert len(dlg.lines) == 1 and len(lib.trash()) == 1
    assert any(kind == "ok" and "France · Rechargement" in text for kind, text in toasts(app))
    dlg.restore_all()
    wait(app, lambda: dlg.lines == {} and lib.trash() == [], what="tout remis")
    dlg.cancel()
    assert audio.stops >= 1  # fermer la corbeille coupe l'écoute
    wait(app, lambda: loaded(page) and len(shown_rows(page)) == 3)
    assert page.trash_button.instate(["disabled"])


# ================================================================ boutons du haut
def test_record_button_opens_recorder_for_this_folder(app, page, monkeypatch):
    seen = {}
    monkeypatch.setattr(app, "open_recorder", lambda **kw: seen.update(kw))
    page.tabs._clicked("ready")  # noqa: SLF001
    page.record_button.invoke()
    assert (seen["nation"], seen["event"]) == ("france", "ready") and callable(seen["on_saved"])
    monkeypatch.setattr(app, "open_recorder", lambda **kw: 1 / 0)
    page.record_button.invoke()
    assert any(kind == "error" and text.startswith("Impossible d'ouvrir l'enregistrement.")
               for kind, text in toasts(app))


def test_add_files_reports_each_refused_file(app, page, monkeypatch, tmp_path):
    import soundfile as sf

    src = tmp_path / "ailleurs"
    src.mkdir()
    good, twin = src / "Nouveau son.wav", src / "Chargez.wav"
    sf.write(str(good), tone(level=0.3), SR)
    sf.write(str(twin), tone(level=0.2), SR)  # même nom qu'un son de la page, autre son
    same = src / "Chargez (1).wav"  # le même son qu'un de la page, retéléchargé : pas deux fois
    same.write_bytes((app.cfg.sounds_path / "france" / "reload" / "Chargez.wav").read_bytes())
    (src / "notes.txt").write_text("x", encoding="utf-8")
    (src / "cassé.wav").write_bytes(b"\x00" * 20)
    chosen = [str(good), str(twin), str(same), str(src / "notes.txt"), str(src / "cassé.wav"),
              str(src / "absent.wav")]
    asked = []
    monkeypatch.setattr(sounds_mod, "ask_files", lambda parent: (asked.append(parent), chosen)[1])
    threads = []
    lib = app.engine.library
    real = lib.add_file
    monkeypatch.setattr(lib, "add_file", lambda *a, **k: (
        threads.append(threading.current_thread()), real(*a, **k))[1])
    page.files_button.invoke()
    wait(app, lambda: widgets.Dialog.current is not None, what="la fenêtre des fichiers refusés")
    dlg = widgets.Dialog.current
    assert asked == [app] and MAIN not in threads and len(threads) == 6
    assert len(dlg.errors) == 4
    assert "« Chargez » est déjà là : je ne l'ajoute pas une deuxième fois." in dlg.errors
    assert any(e.startswith("notes.txt") and "pas un son reconnu" in e for e in dlg.errors)
    assert any(e.startswith("cassé.wav") for e in dlg.errors)
    assert any("absent.wav" in e for e in dlg.errors)
    dlg.cancel()
    assert ("ok", "2 sons ajoutés dans France · Rechargement.") in toasts(app)
    wait(app, lambda: loaded(page) and len(shown_rows(page)) == 5)
    names = sorted(p.name for p in (app.cfg.sounds_path / "france" / "reload").iterdir())
    assert names == ["Chargez.wav", "Chargez_2.wav", "Nouveau son.wav", "Obus engagé.wav",
                     "On recharge.wav"]  # jamais d'écrasement
    assert good.exists() and twin.exists()  # les fichiers d'origine sont copiés, pas déplacés


def test_add_files_cancelled_or_failing(app, page, monkeypatch):
    monkeypatch.setattr(sounds_mod, "ask_files", lambda parent: [])
    page.files_button.invoke()
    pump(app, 0.1)
    assert toasts(app) == [] and widgets.Dialog.current is None
    monkeypatch.setattr(sounds_mod, "ask_files", lambda parent: (_ for _ in ()).throw(
        tk.TclError("pas de fenêtre")))
    page.files_button.invoke()
    assert any(kind == "error" and "choix des fichiers" in text for kind, text in toasts(app))
    app.toasts.clear()
    monkeypatch.setattr(sounds_mod, "ask_files", lambda parent: ["/x/y.wav"])
    monkeypatch.setattr(app.engine.library, "add_file", lambda *a, **k: 1 / 0)
    page.files_button.invoke()
    wait(app, lambda: any(kind == "error" and text.startswith("L'ajout des fichiers a échoué.")
                          for kind, text in toasts(app)))


def test_capture_button_goes_to_capture_page(app, page):
    page.capture_button.invoke()
    assert app.current_page == "capture"


def test_effects_menu_generates_in_background_then_opens_editor(app, page, monkeypatch):
    posted = []
    monkeypatch.setattr(sounds_mod, "post_menu", lambda menu, x, y: posted.append(menu))
    page.fx_button.invoke()
    assert posted == [page.fx_menu]
    # le menu contient tous les bruitages de fx.EFFECTS, rangés par groupe
    assert sum(len(keys) for keys in page.fx_keys.values()) == len(fx.EFFECTS)
    assert list(page.fx_groups) == ["Char", "Bataille", "Cinéma", "Radio"]
    made, opened = [], {}

    def fake_generate(effect, seed=0):
        made.append((effect, threading.current_thread()))
        return tone(0.3), fx.SR

    monkeypatch.setattr(fx, "generate", fake_generate)
    monkeypatch.setattr(app, "open_editor", lambda x, sr, **kw: opened.update(kw, x=x, sr=sr))
    group = page.fx_groups["Char"]
    index = page.fx_keys["Char"].index("culasse")
    assert group.entrycget(index, "label") == fx.EFFECTS["culasse"]["label"]
    group.invoke(index)
    wait(app, lambda: "x" in opened, what="l'éditeur après le bruitage")
    assert made[0][0] == "culasse" and made[0][1] is not MAIN
    assert opened["name"] == "Culasse qui claque" and opened["sr"] == fx.SR
    assert (opened["nation"], opened["event"]) == ("france", "reload")
    assert opened.get("source_path") is None and callable(opened["on_saved"])


def test_effects_errors_are_shown(app, page, monkeypatch):
    def broken(effect, seed=0):
        raise fx.FxError("Les effets ne sont pas disponibles sur ce PC.")

    monkeypatch.setattr(fx, "generate", broken)
    page.make_effect("canon")
    wait(app, lambda: any(kind == "error" and "Les effets ne sont pas disponibles sur ce PC." in text
                          for kind, text in toasts(app)))
    app.toasts.clear()
    monkeypatch.setattr(fx, "available", lambda load=False: False)
    page.make_effect("canon")
    assert any(kind == "warn" and "bruitages ne marchent pas" in text and "Retélécharge-la" in text
               for kind, text in toasts(app))


def test_real_effect_reaches_real_editor(app, page):
    """Sans faux objets : un vrai bruitage calculé, le vrai éditeur ouvert dessus."""
    if not fx.available(load=True):
        pytest.skip("scipy absent : pas de bruitages")
    page.make_effect("culasse")
    wait(app, lambda: widgets.Dialog.current is not None, timeout=30, what="l'éditeur")
    dlg = widgets.Dialog.current
    assert type(dlg).__name__ == "EditorDialog" and dlg.name_var.get() == "Culasse qui claque"
    dlg.close(None)


def test_github_buttons(app, page, monkeypatch):
    calls = []
    monkeypatch.setattr(app, "sync_sounds", lambda *a, **k: calls.append("sync"))
    page.sync_button.invoke()
    assert calls == ["sync"]
    # pendant la synchro le bouton est grisé, puis il revient
    page.on_event("sync", {"state": "start"})
    assert page.sync_button.instate(["disabled"])
    page.on_event("sync", {"state": "done"})
    assert page.sync_button.instate(["!disabled"])
    # déposer : l'adresse vient de sync.upload_url, pour la nation et l'événement affichés
    opened = []
    monkeypatch.setattr(sounds_mod, "open_url", lambda url: (
        opened.append((url, threading.current_thread())), True)[1])
    app.cfg["github_repo"], app.cfg["github_branch"] = "quelquun/sons", "main"
    page.tabs._clicked("ready")  # noqa: SLF001
    page.upload_button.invoke()
    wait(app, lambda: opened, what="le navigateur")
    assert opened[0][0] == sync.upload_url("quelquun/sons", "main", "france", "ready")
    assert opened[0][1] is not MAIN
    wait(app, lambda: any("J'ouvre GitHub" in text for _, text in toasts(app)))


def test_upload_link_error_paths(app, page, monkeypatch):
    app.cfg["github_repo"] = ""
    opened = []
    monkeypatch.setattr(sounds_mod, "open_url", lambda url: opened.append(url) or False)
    page.upload_button.invoke()
    assert opened == [] and ("info", "Aucune adresse GitHub n'est indiquée dans Réglages.") in toasts(app)
    app.toasts.clear()
    app.cfg["github_repo"] = "quelquun/sons"
    page.upload_button.invoke()  # le navigateur ne s'ouvre pas : l'adresse est copiée
    wait(app, lambda: any(kind == "warn" and "navigateur" in text for kind, text in toasts(app)))
    assert app.clipboard_get() == sync.upload_url("quelquun/sons", app.cfg.get("github_branch", ""),
                                                  "france", "reload")
    app.toasts.clear()
    monkeypatch.setattr(sounds_mod, "open_url", lambda url: 1 / 0)
    page.upload_button.invoke()
    wait(app, lambda: any(kind == "warn" and "navigateur" in text for kind, text in toasts(app)))


# ================================================================ 200 sons : fluide, rien de recréé
def test_two_hundred_sounds_stay_smooth(app, monkeypatch):
    lib = app.engine.library
    app.set_nation("ussr")
    short = tone(0.05)
    for i in range(200):
        lib.add_array(short, SR, "ussr", "reload", f"Son numéro {i:03d}")
    for i in range(20):
        lib.add_array(short, SR, "uk", "reload", f"Sound {i:02d}")
    page = app.pages["sounds"]
    readers = []
    real = lib.entries
    monkeypatch.setattr(lib, "entries", lambda *a, **k: (
        readers.append(threading.current_thread()), real(*a, **k))[1])
    # une minuterie qui revient sans arrêt : le plus long écart entre deux passages est le plus
    # long moment où l'interface ne répond pas
    gap = {"last": time.perf_counter(), "worst": 0.0, "on": True}

    def beat():
        now = time.perf_counter()
        gap["worst"] = max(gap["worst"], now - gap["last"])
        gap["last"] = now
        if gap["on"]:
            app.after(1, beat)

    app.show_page("sounds")
    beat()
    wait(app, lambda: loaded(page) and len(shown_rows(page)) == 200, timeout=30,
         what="les 200 lignes")
    first_open = gap["worst"]
    assert readers and MAIN not in readers  # le dossier et les durées sont lus hors du fil principal
    assert str(page.rows[199].duration.cget("text")) == "0,1 s"
    frames = [row.frame for row in page.rows]
    # relire sans changement (ce que fait la page toutes les 5 s) ne touche à aucune ligne
    binds = []
    monkeypatch.setattr(sounds_mod._Row, "bind", lambda self, entry: binds.append(entry))  # noqa: SLF001
    for _ in range(3):
        page.reload()
        wait(app, lambda: loaded(page))
    for _ in range(sounds_mod.REFRESH_TICKS * 2):
        page.on_tick()
    wait(app, lambda: loaded(page))
    assert binds == [] and [row.frame for row in page.rows] == frames
    monkeypatch.undo()
    # on_tick est très court
    start = time.perf_counter()
    for _ in range(sounds_mod.REFRESH_TICKS - 1):
        page.on_tick()
    assert (time.perf_counter() - start) / (sounds_mod.REFRESH_TICKS - 1) < 0.005
    wait(app, lambda: loaded(page))
    # changer de nation puis revenir : les mêmes lignes servent, aucune n'est recréée
    gap["worst"], gap["last"] = 0.0, time.perf_counter()
    page.show_folder("uk", "reload")
    wait(app, lambda: loaded(page) and len(shown_rows(page)) == 20)
    page.show_folder("ussr", "reload")
    wait(app, lambda: loaded(page) and len(shown_rows(page)) == 200)
    gap["on"] = False
    assert [row.frame for row in page.rows] == frames
    # (bornes larges : la machine d'essai est partagée ; mesuré ici : 45 ms et 35 ms)
    assert first_open < 0.5, f"interface figée {first_open:.2f} s à la première ouverture"
    assert gap["worst"] < 0.5, f"interface figée {gap['worst']:.2f} s au changement de nation"


def test_library_event_refreshes_only_when_needed(app, page):
    lib = app.engine.library
    lib.add_array(tone(), SR, "france", "reload", "Ajouté ailleurs")
    app.refresh_library()  # ce que font l'éditeur, la capture, la synchro
    wait(app, lambda: loaded(page) and len(shown_rows(page)) == 4)
    # page cachée : rien n'est relu tout de suite, seulement au retour
    app.show_page("home")
    lib.add_array(tone(), SR, "france", "reload", "Pendant l'absence")
    app.refresh_library()
    pump(app, 0.2)
    assert len(shown_rows(page)) == 4
    app.show_page("sounds")
    wait(app, lambda: loaded(page) and len(shown_rows(page)) == 5)
    # un fichier posé à la main dans le dossier apparaît tout seul (relecture périodique)
    clips.save_clip(app.cfg.sounds_path / "france" / "reload" / "Posé à la main.wav", tone(), SR)
    for _ in range(sounds_mod.REFRESH_TICKS):
        page.on_tick()
    wait(app, lambda: loaded(page) and len(shown_rows(page)) == 6)


def test_reading_error_is_shown(app, page, monkeypatch):
    monkeypatch.setattr(app.engine.library, "entries", lambda *a, **k: 1 / 0)
    page.reload()
    wait(app, lambda: any(kind == "error" and "dossier des sons" in text for kind, text in toasts(app)))
    assert page._loading is False  # noqa: SLF001 - la page pourra réessayer


def test_close_app_during_background_work(tmp_path, monkeypatch):
    """Fermer l'appli pendant un ajout de fichiers et une lecture du dossier : pas de plantage."""
    a = app_mod.App(tmp_path, network=False, listen=False, strict_threads=True)
    try:
        a.geometry("+0+0")
        lib = a.engine.library
        lib.add_array(tone(), SR, "usa", "reload", "Un")
        a.set_nation("usa")
        a.show_page("sounds")
        page = a.pages["sounds"]
        wait(a, lambda: loaded(page) and len(shown_rows(page)) == 1)
        started, release = threading.Event(), threading.Event()

        def slow_add(*args, **kwargs):
            started.set()
            release.wait(5)
            raise LibraryError("trop tard")

        monkeypatch.setattr(lib, "add_file", slow_add)
        monkeypatch.setattr(sounds_mod, "ask_files", lambda parent: ["/x/a.wav"])
        page.files_button.invoke()
        page.reload()
        wait(a, started.is_set)
        threading.Timer(0.3, release.set).start()
        errors, violations = list(a.errors), list(a.thread_violations)
    finally:
        a.close()
    assert a.live_threads() == [] and errors == [] and violations == []
    assert a.thread_violations == []


# ================================================================ fenêtre « Enregistrer ma voix »
class FakeRecorder:
    """Faux ``MicRecorder`` : même contrat, pas de matériel. Note les fils qui l'appellent."""

    instances: list["FakeRecorder"] = []
    main_thread_calls: list[str] = []
    start_error: str | None = None  # erreur mise dans ``.error`` par ``start``
    data: np.ndarray | None = None  # ce que rend ``stop`` (défaut : un mot entouré de silence)

    def __init__(self, device=None, samplerate=44100, max_seconds=20.0):
        self.device, self.samplerate, self.max_seconds = device, samplerate, max_seconds
        self.error: str | None = None
        self.recording = False
        self.elapsed = 0.0
        self.level = 0.0
        self.calls: list[str] = []
        FakeRecorder.instances.append(self)

    def _note(self, what: str) -> None:
        self.calls.append(what)
        if threading.current_thread() is MAIN:
            FakeRecorder.main_thread_calls.append(what)

    def start(self) -> None:
        self._note("start")
        if FakeRecorder.start_error:
            self.error = FakeRecorder.start_error
            return
        self.error, self.recording, self.level = None, True, 0.3

    def stop(self):
        self._note("stop")
        self.recording = False
        data = voice() if FakeRecorder.data is None else FakeRecorder.data
        return data.copy(), SR

    def cancel(self) -> None:
        self._note("cancel")
        self.recording = False


MICS = {"mics": [("Micro du casque", 3), ("Micro de la webcam", 7)], "auto": 3,
        "auto_name": "Micro du casque"}


@pytest.fixture
def mic(monkeypatch):
    """Un PC avec deux micros (faux), et la classe du faux enregistreur."""
    FakeRecorder.instances, FakeRecorder.main_thread_calls = [], []
    FakeRecorder.start_error, FakeRecorder.data = None, None
    monkeypatch.setattr(record, "MicRecorder", FakeRecorder)
    monkeypatch.setattr(record, "scan_mics", lambda preferred="": dict(MICS))
    yield FakeRecorder
    assert FakeRecorder.main_thread_calls == []  # le micro n'est jamais touché par le fil principal


def open_dialog(app, **kw):
    dlg = app.open_recorder(**kw)
    wait(app, lambda: dlg.state in ("idle", "nomic") and not dlg._monitor_busy,  # noqa: SLF001
         what="la fenêtre prête")
    return dlg


def press(app, dlg, keysym: str) -> None:
    """Une touche tapée dans la fenêtre ``dlg``. Tk donne une touche à la fenêtre qui a le
    clavier : sur une machine chargée, celui-ci n'est pas toujours encore arrivé dans la fenêtre
    qui vient de s'ouvrir (la touche partirait alors dans la fenêtre principale). On le lui
    donne, et on attend qu'il y soit, avant de taper."""
    dlg.focus_force()
    end = time.monotonic() + 3.0
    while time.monotonic() < end:
        app.update()
        focus = app.focus_get()
        if focus is not None and focus.winfo_toplevel() is dlg:
            break
        time.sleep(0.01)
    dlg.event_generate(f"<{keysym}>")


def test_open_recorder_signature():
    sig = inspect.signature(record.open_recorder)
    assert list(sig.parameters) == ["app", "nation", "event", "on_saved"]
    for name in ("nation", "event", "on_saved"):
        assert sig.parameters[name].kind is inspect.Parameter.KEYWORD_ONLY
    assert sig.parameters["event"].default == "reload"


def test_recorder_without_any_mic(app):
    """La vraie recherche de micros, sur une machine sans carte son."""
    dlg = open_dialog(app, nation="france")
    assert isinstance(dlg, record.RecorderDialog) and dlg.state == "nomic"
    assert (dlg.status_kind, dlg.status_text) == ("error", record.NO_MIC)
    assert not dlg.button.enabled
    dlg.button.invoke()  # sans effet
    dlg.toggle()
    assert dlg.state == "nomic"
    dlg.cancel_button.invoke()
    assert dlg.closed and record._open == []  # noqa: SLF001


def test_recorder_listens_then_records_then_opens_editor(app, mic, monkeypatch):
    opened = {}
    monkeypatch.setattr(app, "open_editor", lambda x, sr, **kw: opened.update(kw, x=x, sr=sr))
    saved = []
    dlg = open_dialog(app, nation="france", event="ready", on_saved=saved.append)
    assert dlg.state == "idle" and dlg.button.mode == "record"
    assert list(dlg.mic_box.cget("values")) == ["Automatique : Micro du casque", "Micro du casque",
                                               "Micro de la webcam"]
    monitor = mic.instances[0]
    assert monitor.calls == ["start"] and monitor.device == 3
    assert monitor.max_seconds == record.MONITOR_SECONDS
    pump(app, 0.3)
    assert dlg.meter.level > 0  # le vumètre vit avant même d'enregistrer
    dlg.button.invoke()
    wait(app, lambda: dlg.state == "rec", what="l'enregistrement")
    rec = mic.instances[1]
    assert monitor.calls == ["start", "cancel"] and rec.calls == ["start"]
    assert rec.max_seconds == record.MAX_SECONDS and rec.device == 3
    assert dlg.button.mode == "stop" and str(dlg.action_label.cget("text")) == "Arrêter"
    assert dlg.mic_box.instate(["disabled"])
    rec.elapsed = 4.2
    wait(app, lambda: str(dlg.time_label.cget("text")) == "4,2 s sur 15 s")
    dlg.button.invoke()
    wait(app, lambda: "x" in opened, what="l'éditeur")
    assert dlg.closed and rec.calls[:2] == ["start", "stop"]
    # le clip arrive rogné tout seul : le silence du début et de la fin est parti
    assert opened["sr"] == SR and 0.8 * SR <= len(opened["x"]) <= 1.05 * SR
    assert (opened["name"], opened["nation"], opened["event"]) == ("Ma voix", "france", "ready")
    assert opened["on_saved"] == saved.append
    pump(app, 0.2)
    assert not any(r.recording for r in mic.instances)


def test_recorder_default_name_counts_up(app, mic, monkeypatch):
    opened = {}
    monkeypatch.setattr(app, "open_editor", lambda x, sr, **kw: opened.update(kw))
    lib = app.engine.library
    lib.add_array(tone(), SR, "usa", "reload", "Ma voix")
    lib.add_array(tone(), SR, "usa", "reload", "ma VOIX 2")
    dlg = open_dialog(app, nation="usa")
    dlg.toggle()
    wait(app, lambda: dlg.state == "rec")
    dlg.toggle()
    wait(app, lambda: opened)
    assert opened["name"] == "Ma voix 3"


def test_recorder_countdown_then_records(app, mic, monkeypatch):
    monkeypatch.setattr(record, "COUNTDOWN", 0.5)
    opened = {}
    monkeypatch.setattr(app, "open_editor", lambda x, sr, **kw: opened.update(kw, x=x))
    # une demi-seconde de « bruit » pendant le compte à rebours, puis silence, puis le mot
    mic.data = np.concatenate([tone(0.5, 0.9), voice(0.5, 0.8, 0.5)])
    dlg = open_dialog(app, nation="france")
    dlg.countdown_box.invoke()
    assert app.cfg["record_countdown"] is True  # le choix est gardé pour la prochaine fois
    dlg.button.invoke()
    wait(app, lambda: dlg.state == "count", what="le compte à rebours")
    rec = mic.instances[1]
    assert rec.max_seconds > record.MAX_SECONDS  # le micro est déjà ouvert : la suite est immédiate
    assert dlg.button.mode == "count" and dlg.button.digit == "1"
    assert str(dlg.action_label.cget("text")) == "Prépare-toi…"
    rec.elapsed = 0.5
    wait(app, lambda: dlg.state == "rec", what="la fin du compte à rebours")
    rec.elapsed = 2.3
    dlg.button.invoke()
    wait(app, lambda: "x" in opened)
    # ce qui a été capté pendant le compte à rebours est enlevé : il reste le mot seul
    assert 0.8 * SR <= len(opened["x"]) <= 1.05 * SR
    assert float(np.max(np.abs(opened["x"]))) < 0.5


def test_recorder_countdown_never_shows_more_than_its_length(app, mic, monkeypatch):
    """Sous Windows, l'horloge avance par pas de 15 ms : (début + 3) - début pouvait valoir
    3,0000000000001 et le rond affichait « 4 » au départ d'un compte à rebours de 3 (vu sous
    Windows : « 31 » pour 30). Horloge figée sur une telle valeur : le rond dit « 3 »."""
    import types

    frozen = 1021.03127103125  # (frozen + 3) - frozen > 3 en nombres à virgule
    assert (frozen + record.COUNTDOWN) - frozen > record.COUNTDOWN
    monkeypatch.setattr(record, "time", types.SimpleNamespace(monotonic=lambda: frozen))
    monkeypatch.setattr(app, "open_editor", lambda *a, **k: pytest.fail("rien à ouvrir"))
    dlg = open_dialog(app)
    dlg.countdown_var.set(True)
    dlg.toggle()
    wait(app, lambda: dlg.state == "count")
    dlg._tick()  # noqa: SLF001 - un tour de l'affichage, à l'heure figée
    assert dlg.state == "count" and dlg.button.digit == str(record.COUNTDOWN)
    dlg.button.invoke()  # « Clique pour annuler »
    wait(app, lambda: dlg.state == "idle" and not dlg._monitor_busy)  # noqa: SLF001
    dlg.cancel()
    app.cfg["record_countdown"] = False


def test_recorder_countdown_can_be_cancelled(app, mic, monkeypatch):
    monkeypatch.setattr(record, "COUNTDOWN", 30)
    monkeypatch.setattr(app, "open_editor", lambda *a, **k: pytest.fail("rien à ouvrir"))
    dlg = open_dialog(app)
    dlg.countdown_var.set(True)
    dlg.toggle()
    wait(app, lambda: dlg.state == "count")
    assert dlg.button.digit == "30"
    rec = mic.instances[1]
    dlg.button.invoke()  # « Clique pour annuler »
    assert dlg.state == "idle"
    wait(app, lambda: rec.calls == ["start", "cancel"] and not dlg._monitor_busy)  # noqa: SLF001
    assert mic.instances[2].recording  # l'écoute du vumètre est repartie
    dlg.cancel()
    app.cfg["record_countdown"] = False


def test_recorder_stops_alone_at_max_duration(app, mic, monkeypatch):
    opened = {}
    monkeypatch.setattr(app, "open_editor", lambda x, sr, **kw: opened.update(kw, x=x))
    mic.data = tone(20.0)  # un micro qui en rendrait trop : on ne garde que 15 secondes
    dlg = open_dialog(app)
    dlg.toggle()
    wait(app, lambda: dlg.state == "rec")
    rec = mic.instances[1]
    rec.elapsed, rec.recording = 15.0, False  # MicRecorder s'arrête tout seul, sans erreur
    wait(app, lambda: "x" in opened, what="l'éditeur après l'arrêt automatique")
    assert len(opened["x"]) <= int(record.MAX_SECONDS * SR) and dlg.closed


def test_recorder_silent_mic_is_detected(app, mic, monkeypatch):
    monkeypatch.setattr(app, "open_editor", lambda *a, **k: pytest.fail("rien à ouvrir"))
    mic.data = np.zeros(SR * 2, np.float32)
    dlg = open_dialog(app)
    dlg.toggle()
    wait(app, lambda: dlg.state == "rec")
    dlg.toggle()
    wait(app, lambda: dlg.state == "idle" and dlg.status_text, what="le message micro muet")
    assert (dlg.status_kind, dlg.status_text) == ("warn", record.MUTED)
    assert not dlg.closed and dlg.status.winfo_manager()
    wait(app, lambda: not dlg._monitor_busy and mic.instances[-1].recording)  # noqa: SLF001
    # on peut recommencer tout de suite, et le message s'en va
    mic.data = None
    dlg.toggle()
    assert dlg.status_text == ""
    dlg.cancel()


def test_recorder_too_short(app, mic, monkeypatch):
    monkeypatch.setattr(app, "open_editor", lambda *a, **k: pytest.fail("rien à ouvrir"))
    mic.data = tone(0.05)
    dlg = open_dialog(app)
    dlg.toggle()
    wait(app, lambda: dlg.state == "rec")
    dlg.toggle()
    wait(app, lambda: dlg.status_text == record.TOO_SHORT)
    dlg.cancel()


def test_recorder_shows_mic_errors_as_they_are(app, mic, monkeypatch):
    monkeypatch.setattr(app, "open_editor", lambda *a, **k: pytest.fail("rien à ouvrir"))
    message = ("Impossible d'ouvrir ton micro. Vérifie qu'il est branché et que Windows "
               "autorise les applis à utiliser le micro.")
    # 1. dès l'ouverture (l'écoute du vumètre ne démarre pas)
    mic.start_error = message
    dlg = open_dialog(app)
    assert (dlg.status_kind, dlg.status_text) == ("error", message) and dlg.state == "idle"
    # 2. au clic sur Enregistrer
    dlg.toggle()
    wait(app, lambda: dlg.state == "idle" and mic.instances[-1].calls == ["start"])
    assert (dlg.status_kind, dlg.status_text) == ("error", message)
    # 3. le micro se débranche pendant l'enregistrement, sans rien avoir capté
    mic.start_error = None
    dlg.toggle()
    wait(app, lambda: dlg.state == "rec")
    rec = mic.instances[-1]
    mic.data = np.zeros(0, np.float32)
    lost = "Le micro s'est arrêté tout seul (débranché ?). Rebranche-le puis recommence."
    rec.error, rec.recording = lost, False
    wait(app, lambda: dlg.state == "idle" and dlg.status_text == lost, what="micro perdu")
    assert dlg.status_kind == "error"
    dlg.cancel()


def test_recorder_keeps_what_was_recorded_when_mic_is_lost(app, mic, monkeypatch):
    opened = {}
    monkeypatch.setattr(app, "open_editor", lambda x, sr, **kw: opened.update(kw, x=x))
    dlg = open_dialog(app)
    dlg.toggle()
    wait(app, lambda: dlg.state == "rec")
    rec = mic.instances[1]
    rec.error, rec.recording = "Le micro s'est arrêté tout seul (débranché ?).", False
    wait(app, lambda: "x" in opened, what="l'éditeur avec le début gardé")
    assert any(kind == "warn" and text.startswith("Le micro s'est arrêté tout seul")
               for kind, text in toasts(app))


def test_recorder_monitor_lost_while_waiting(app, mic):
    dlg = open_dialog(app)
    monitor = mic.instances[0]
    monitor.error, monitor.recording = "Le micro s'est arrêté tout seul (débranché ?).", False
    wait(app, lambda: dlg.status_text.startswith("Le micro s'est arrêté"))
    assert dlg.state == "idle" and len(mic.instances) == 1  # pas de relance en boucle
    dlg.cancel()


def test_recorder_monitor_restarts_and_warns_when_nothing_moves(app, mic, monkeypatch):
    monkeypatch.setattr(record, "QUIET_AFTER", 0.2)
    dlg = open_dialog(app)
    assert str(dlg.hint_label.cget("text")) == record.TRY_HINT
    monitor = mic.instances[0]
    monitor.level = 0.0
    wait(app, lambda: str(dlg.hint_label.cget("text")) == record.QUIET_HINT)
    monitor.level = 0.4
    wait(app, lambda: str(dlg.hint_label.cget("text")) == record.TRY_HINT)
    # au bout de deux minutes l'écoute s'arrête seule (sans erreur) : elle est relancée
    monitor.recording = False
    wait(app, lambda: len(mic.instances) == 2 and mic.instances[1].recording
         and not dlg._monitor_busy, what="l'écoute relancée")  # noqa: SLF001
    assert "cancel" in monitor.calls
    dlg.cancel()


def test_recorder_mic_choice(app, mic):
    dlg = open_dialog(app)
    assert dlg.device() == 3
    dlg.mic_box.set("Micro de la webcam")
    dlg.mic_box.event_generate("<<ComboboxSelected>>")
    wait(app, lambda: len(mic.instances) == 2 and not dlg._monitor_busy)  # noqa: SLF001
    assert mic.instances[1].device == 7 and mic.instances[0].calls == ["start", "cancel"]
    assert app.cfg["record_device"] == "Micro de la webcam"
    dlg.cancel()
    pump(app, 0.2)
    again = open_dialog(app)  # le choix est retrouvé à la prochaine ouverture
    assert again.mic_box.get() == "Micro de la webcam" and again.device() == 7
    again.mic_box.set(again.mic_box.cget("values")[0])
    again.mic_box.event_generate("<<ComboboxSelected>>")
    pump(app, 0.2)
    assert app.cfg["record_device"] == "" and again.device() == 3
    again.cancel()


def test_recorder_without_sure_nation_lets_the_editor_ask(app, mic, monkeypatch):
    """Auto, rien vu dans le jeu, aucun drapeau cliqué : « Enregistrer ma voix » ne range pas
    la voix dans une nation au hasard (ni « États-Unis », ni une nation choisie à la main un
    jour) : la fenêtre le dit, et l'éditeur reçoit nation=None pour la faire choisir."""
    app.cfg["nation_mode"], app.cfg["manual_nation"], app.cfg["last_nation"] = "auto", "italy", ""
    monkeypatch.setattr(app.engine, "nation", None)
    assert app.known_nation() is None and app.current_nation() == "italy"
    opened = {}
    monkeypatch.setattr(app, "open_editor", lambda x, sr, **kw: opened.update(kw, x=x))
    dlg = record.open_recorder(app)
    wait(app, lambda: dlg.state in ("idle", "nomic") and not dlg._monitor_busy)  # noqa: SLF001
    assert dlg.nation is None and dlg._flag is None  # noqa: SLF001 - pas de drapeau au hasard
    labels = [str(w.cget("text")) for w in dlg.body.winfo_children()[2].winfo_children()]
    assert "Rechargement · nation à choisir dans l'éditeur" in labels, labels
    dlg.toggle()
    wait(app, lambda: dlg.state == "rec")
    dlg.toggle()
    wait(app, lambda: "x" in opened, what="l'éditeur")
    assert opened["nation"] is None and opened["name"] == record.DEFAULT_NAME


def test_recorder_close_while_recording_releases_mic(app, mic):
    dlg = open_dialog(app)
    dlg.toggle()
    wait(app, lambda: dlg.state == "rec")
    rec = mic.instances[1]
    app.focus_force()  # (le clavier est ailleurs : la touche doit quand même arriver ici)
    press(app, dlg, "Escape")
    assert dlg.closed
    wait(app, lambda: rec.calls == ["start", "cancel"], what="le micro rendu")
    assert not any(r.recording for r in mic.instances) and record._open == []  # noqa: SLF001


def test_recorder_enter_key_and_double_click(app, mic, monkeypatch):
    opened = []
    monkeypatch.setattr(app, "open_editor", lambda x, sr, **kw: opened.append(kw))
    dlg = open_dialog(app)
    app.focus_force()  # (le clavier est ailleurs : la touche doit quand même arriver ici)
    press(app, dlg, "Return")
    dlg.event_generate("<Return>")  # pendant « Je prépare le micro… » : sans effet
    wait(app, lambda: dlg.state == "rec")
    assert len(mic.instances) == 2
    dlg.toggle()
    dlg.toggle()  # pendant « Un instant… » : sans effet
    wait(app, lambda: opened)
    pump(app, 0.2)
    assert len(opened) == 1 and mic.instances[1].calls.count("stop") == 1


def test_recorder_editor_failure_is_a_message(app, mic, monkeypatch):
    monkeypatch.setattr(app, "open_editor", lambda *a, **k: 1 / 0)
    dlg = open_dialog(app)
    dlg.toggle()
    wait(app, lambda: dlg.state == "rec")
    dlg.toggle()
    wait(app, lambda: any(kind == "error" and text.startswith("Impossible d'ouvrir l'éditeur.")
                          for kind, text in toasts(app)))


def test_recorder_to_real_editor_to_library(app, page, mic):
    """Toute la chaîne avec le vrai éditeur : micro (faux) → éditeur → son rangé → liste à jour."""
    page.record_button.invoke()
    dlg = widgets.Dialog.current
    wait(app, lambda: dlg.state == "idle")
    dlg.button.invoke()
    wait(app, lambda: dlg.state == "rec")
    dlg.button.invoke()
    wait(app, lambda: dlg.editor is not None, what="le vrai éditeur")
    editor = dlg.editor
    assert editor.name_var.get() == "Ma voix" and abs(editor.duration - 0.96) < 0.1
    editor.save()
    wait(app, lambda: editor.closed, timeout=30, what="l'enregistrement par l'éditeur")
    wait(app, lambda: loaded(page) and len(shown_rows(page)) == 4)
    assert "Ma voix" in [r.entry.name for r in shown_rows(page)]
    assert (app.cfg.sounds_path / "france" / "reload" / "Ma voix.wav").exists()


def test_close_app_with_recorder_open(tmp_path, monkeypatch):
    """Fermer l'appli en plein enregistrement : le micro est rendu, aucun fil ne reste."""
    FakeRecorder.instances, FakeRecorder.main_thread_calls = [], []
    FakeRecorder.start_error, FakeRecorder.data = None, None
    monkeypatch.setattr(record, "MicRecorder", FakeRecorder)
    monkeypatch.setattr(record, "scan_mics", lambda preferred="": dict(MICS))
    a = app_mod.App(tmp_path, network=False, listen=False, strict_threads=True)
    try:
        a.geometry("+0+0")
        dlg = open_dialog(a)
        dlg.toggle()
        wait(a, lambda: dlg.state == "rec")
        errors = list(a.errors)
    finally:
        a.close()
    assert a.live_threads() == [] and errors == [] and a.thread_violations == []
    assert FakeRecorder.instances[1].calls == ["start", "cancel"]
    assert not any(r.recording for r in FakeRecorder.instances)
    assert FakeRecorder.main_thread_calls == [] and record._open == []  # noqa: SLF001


def test_close_app_while_recorder_is_opening_the_mic(tmp_path, monkeypatch):
    """Fermer pendant que le micro s'ouvre (cela peut durer) : il est quand même rendu."""
    gate = threading.Event()

    class SlowRecorder(FakeRecorder):
        def start(self) -> None:
            gate.wait(5)
            super().start()

    FakeRecorder.instances, FakeRecorder.main_thread_calls = [], []
    FakeRecorder.start_error, FakeRecorder.data = None, None
    monkeypatch.setattr(record, "MicRecorder", SlowRecorder)
    monkeypatch.setattr(record, "scan_mics", lambda preferred="": dict(MICS))
    a = app_mod.App(tmp_path, network=False, listen=False, strict_threads=True)
    try:
        a.geometry("+0+0")
        dlg = a.open_recorder()
        wait(a, lambda: dlg.state == "idle" and FakeRecorder.instances)
        threading.Timer(0.3, gate.set).start()
    finally:
        a.close()
    assert a.live_threads() == [] and a.errors == [] and a.thread_violations == []
    assert not any(r.recording for r in FakeRecorder.instances)


# ================================================================ calculs de la fenêtre (sans écran)
def test_prepare_clip():
    clip, sr, problem = record.prepare_clip(voice(0.6, 0.8, 0.6), SR)
    assert problem == "" and sr == SR and clip.dtype == np.float32
    assert 0.8 * SR <= len(clip) <= 1.05 * SR  # le mot, avec une petite marge
    # le compte à rebours est enlevé avant de rogner
    noisy = np.concatenate([tone(1.0, 0.9), voice(0.5, 0.8, 0.5)])
    clip, _, problem = record.prepare_clip(noisy, SR, skip=1.0)
    assert problem == "" and len(clip) <= 1.05 * SR and float(np.max(np.abs(clip))) < 0.5
    # micro muet, trop court, entrées bizarres : une phrase, jamais d'exception
    assert record.prepare_clip(np.zeros(SR, np.float32), SR)[2] == record.MUTED
    assert record.prepare_clip(tone(0.05), SR)[2] == record.TOO_SHORT
    assert record.prepare_clip(np.zeros(0, np.float32), SR)[2] == record.TOO_SHORT
    assert record.prepare_clip(tone(1.0), SR, skip=5.0)[2] == record.TOO_SHORT
    assert record.prepare_clip(tone(1.0), 0)[2] == record.TOO_SHORT
    assert record.prepare_clip("pas un son", SR)[2] == record.TOO_SHORT
    # jamais plus de 15 secondes
    clip, _, problem = record.prepare_clip(tone(20.0), SR)
    assert problem == "" and len(clip) <= record.MAX_SECONDS * SR


def test_scan_mics_keeps_real_mics_once(monkeypatch):
    from wt_soundboard import audio

    devices = [
        {"index": 0, "name": "Mappeur de sons Microsoft - Input", "api": "MME", "in": 2, "out": 0},
        {"index": 1, "name": "Microphone (HyperX Cloud II Wire", "api": "MME", "in": 2, "out": 0},
        {"index": 2, "name": "CABLE Output (VB-Audio Virtual ", "api": "MME", "in": 2, "out": 0},
        {"index": 3, "name": "Haut-parleurs (Realtek)", "api": "MME", "in": 0, "out": 2},
        {"index": 4, "name": "Microphone (HyperX Cloud II Wireless)", "api": "Windows WASAPI",
         "in": 2, "out": 0},
        {"index": 5, "name": "Micro de la webcam (C920)", "api": "Windows WASAPI", "in": 1, "out": 0},
        {"index": 6, "name": "Mixage stéréo (Realtek)", "api": "Windows WASAPI", "in": 2, "out": 0},
    ]
    monkeypatch.setattr(audio, "sd", object())
    monkeypatch.setattr(audio, "describe_devices", lambda: devices)
    monkeypatch.setattr(audio, "auto_mic", lambda devs: 1)
    monkeypatch.setattr(audio, "find_device", lambda label, kind: (_ for _ in ()).throw(
        ValueError("débranché")))
    found = record.scan_mics("Un micro débranché")
    assert found["mics"] == [("Microphone (HyperX Cloud II Wireless)", 1),
                             ("Micro de la webcam (C920)", 5)]
    assert found["auto"] == 1 and found["auto_name"] == "Microphone (HyperX Cloud II Wireless)"
    # le micro choisi dans Réglages passe devant
    monkeypatch.setattr(audio, "find_device", lambda label, kind: 5)
    assert record.scan_mics("Micro de la webcam (C920) [Windows WASAPI]")["auto"] == 5
    # rien d'utilisable, ou pas de carte son du tout : liste vide, jamais d'exception
    monkeypatch.setattr(audio, "describe_devices", lambda: devices[2:4])
    assert record.scan_mics()["mics"] == []
    monkeypatch.setattr(audio, "describe_devices", lambda: 1 / 0)
    assert record.scan_mics() == {"mics": [], "auto": None, "auto_name": ""}
    monkeypatch.setattr(audio, "sd", None)
    assert record.scan_mics()["mics"] == []


def test_place_text_and_small_helpers():
    assert record.place_text("france", "ready") == "France · Canon prêt"
    assert record.place_text("common", "reload") == "Toutes les nations · Rechargement"
    assert record.place_text("pads", "") == "Boutons"
    assert record.place_text(None, "reload") == "Rechargement · nation à choisir dans l'éditeur"
    assert sounds_mod.place_label("usa", "reload") == "États-Unis · Rechargement"
    assert sounds_mod.duration_text(1.44) == "1,4 s" and sounds_mod.duration_text(0) == "—"
    assert sounds_mod.duration_text(65.2) == "1 min 05"


def test_modules_import_without_scipy():
    import subprocess
    import sys

    code = ("import sys; import wt_soundboard.ui.pages.sounds, wt_soundboard.ui.dialogs.record; "
            "print(sorted(m for m in sys.modules if m.split('.')[0] in ('scipy', 'pyaudiowpatch')))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120,
                         cwd=str(Path(__file__).resolve().parent.parent))
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "[]"


# ================================================================ double-clics (relecture)
@pytest.mark.parametrize("gap", [0.0, 0.1, 0.3])
def test_double_click_on_trash_sends_only_one_sound(app, page, gap):
    """Deux clics rapprochés sur 🗑 : la ligne a pris le son suivant, le 2e clic est ignoré."""
    lib = app.engine.library
    row = row_named(page, "Chargez")
    row.trash.invoke()
    # la liste suit tout de suite, sans attendre la relecture du dossier
    assert [r.entry.name for r in shown_rows(page)] == ["Obus engagé", "On recharge"]
    pump(app, gap)
    row.trash.invoke()
    wait(app, lambda: loaded(page))
    pump(app, 0.2)
    assert [p.name for p in lib.trash()] == ["Chargez.wav"]
    assert not any(kind == "error" for kind, _ in toasts(app)), toasts(app)
    assert [r.entry.name for r in shown_rows(page)] == ["Obus engagé", "On recharge"]
    # un vrai 2e clic, plus tard, marche normalement
    time.sleep(sounds_mod.DOUBLE_CLICK_S)
    row.trash.invoke()
    assert sorted(p.name for p in lib.trash()) == ["Chargez.wav", "Obus engagé.wav"]


def test_double_click_on_last_row_trash(app, page):
    """Le dernier son : sa ligne disparaît, le 2e clic ne fait rien (pas d'erreur rouge)."""
    row = row_named(page, "On recharge")
    row.trash.invoke()
    row.trash.invoke()
    pump(app, 0.3)
    assert [p.name for p in app.engine.library.trash()] == ["On recharge.wav"]
    assert not any(kind == "error" for kind, _ in toasts(app)), toasts(app)


def test_double_click_on_edit_opens_one_editor(app, page, monkeypatch):
    opened = []
    monkeypatch.setattr(app, "open_editor", lambda x, sr, **kw: opened.append(kw["name"]))
    row = row_named(page, "Chargez")
    row.edit.invoke()
    row.edit.invoke()
    wait(app, lambda: opened, what="l'éditeur")
    pump(app, 0.4)
    assert opened == ["Chargez"] and page._opening is False  # noqa: SLF001
    row.edit.invoke()  # une fois ouvert (puis fermé), on peut le rouvrir
    wait(app, lambda: len(opened) == 2)
    # pareil pour les bruitages lancés deux fois avant la fin du calcul
    monkeypatch.setattr(fx, "available", lambda load=False: True)
    monkeypatch.setattr(fx, "generate", lambda key, seed=0: (tone(0.3), SR))
    page.make_effect("canon")
    page.make_effect("canon")
    row.edit.invoke()  # (et un son pendant qu'un bruitage s'ouvre)
    wait(app, lambda: len(opened) == 3)
    pump(app, 0.4)
    assert len(opened) == 3 and opened[2] == fx.EFFECTS["canon"]["label"]
    assert page._opening is False  # noqa: SLF001


def test_edit_failure_lets_the_player_try_again(app, page, monkeypatch):
    opened = []
    monkeypatch.setattr(app, "open_editor", lambda x, sr, **kw: opened.append(kw["name"]))
    monkeypatch.setattr(clips, "load_clip", lambda p: (_ for _ in ()).throw(
        clips.ClipError("Ce fichier est abîmé : impossible de le lire.")))
    row_named(page, "Chargez").edit.invoke()
    wait(app, lambda: any("abîmé" in text for _, text in toasts(app)))
    assert page._opening is False  # noqa: SLF001
    monkeypatch.setattr(fx, "available", lambda load=False: True)
    monkeypatch.setattr(fx, "generate", lambda key, seed=0: (_ for _ in ()).throw(
        fx.FxError("Les effets ne sont pas disponibles sur ce PC.")))
    page.make_effect("canon")
    wait(app, lambda: any("pas disponibles" in text for _, text in toasts(app)))
    assert page._opening is False  # noqa: SLF001
    monkeypatch.setattr(clips, "load_clip", lambda p: (tone(), SR))
    row_named(page, "Chargez").edit.invoke()
    wait(app, lambda: opened == ["Chargez"])


# ================================================================ affichage (relecture)
def test_long_names_end_with_dots_even_when_a_broken_file_comes_first(app, page):
    lib = app.engine.library
    long = "Rechargement très très long nom de fichier qui ne tient pas du tout dans la colonne"
    lib.add_array(tone(), SR, "france", "reload", long)
    (app.cfg.sounds_path / "france" / "reload" / "Abîmé.wav").write_bytes(b"pas un son")
    page.reload()
    wait(app, lambda: loaded(page) and len(shown_rows(page)) == 5)
    pump(app, 0.5)
    broken = shown_rows(page)[0]
    assert broken.entry.name == "Abîmé" and broken.broken
    # les étiquettes vides de la durée et de l'origine ne cachent plus la fin du message
    assert broken.duration.winfo_manager() == "" and broken.origin.winfo_manager() == ""
    assert broken.name.winfo_reqwidth() <= broken.name.winfo_width() + 2
    row = [r for r in shown_rows(page) if r.entry.name.startswith("Rechargement très")][0]
    assert str(row.name.cget("text")).endswith("…")
    assert row.name.winfo_reqwidth() <= row.name.winfo_width() + 2
    # le fichier abîmé réparé : sa ligne redevient normale, les colonnes reviennent
    lib.add_array(tone(), SR, "france", "reload", "Abîmé")  # (nom pris : « Abîmé_2 »)
    (app.cfg.sounds_path / "france" / "reload" / "Abîmé.wav").unlink()
    page.reload()
    wait(app, lambda: loaded(page) and not shown_rows(page)[0].broken)
    pump(app, 0.5)
    first = shown_rows(page)[0]
    assert first.duration.winfo_manager() == "grid" and first.origin.winfo_manager() == "grid"
    row = [r for r in shown_rows(page) if r.entry.name.startswith("Rechargement très")][0]
    assert str(row.name.cget("text")).endswith("…")
    assert row.name.winfo_reqwidth() <= row.name.winfo_width() + 2


def test_saved_sound_does_not_empty_the_play_cache(app, page, monkeypatch):
    lib = app.engine.library
    cleared = []
    monkeypatch.setattr(lib, "clear_cache", lambda: cleared.append(1))
    path = lib.add_array(tone(), SR, "france", "reload", "Nouveau")
    page._saved(path)  # noqa: SLF001 - comme l'éditeur après « Enregistrer »
    wait(app, lambda: loaded(page) and len(shown_rows(page)) == 4)
    assert cleared == []


def test_big_trash_window_fills_in_steps_and_restores_in_background(app, page, monkeypatch):
    lib = app.engine.library
    for i in range(40):
        lib.remove(lib.add_array(tone(0.05), SR, "usa", "reload", f"Vieux {i:02d}"))
    threads = []
    real_restore = lib.restore

    def restore(path):
        threads.append(threading.current_thread())
        return real_restore(path)

    monkeypatch.setattr(lib, "restore", restore)
    dlg = page.open_trash()  # (comme un clic sur « Corbeille (40) »)
    assert dlg is not None and len(dlg.lines) == sounds_mod.TRASH_FIRST_LINES
    wait(app, lambda: len(dlg.lines) == 40 and not dlg.pending, what="toutes les lignes")
    dlg.all_button.invoke()
    assert dlg.all_button.instate(["disabled"])
    wait(app, lambda: dlg.lines == {} and lib.trash() == [], what="tout remis")
    assert len(threads) == 40 and all(t is not MAIN for t in threads)
    assert any(kind == "ok" and "40 sons sont revenus" in text for kind, text in toasts(app))
    dlg.cancel()


def test_big_trash_window_closed_while_filling(app, page):
    lib = app.engine.library
    for i in range(40):
        lib.remove(lib.add_array(tone(0.05), SR, "usa", "reload", f"Vieux {i:02d}"))
    dlg = page.open_trash()
    dlg.cancel()  # avant la fin du remplissage : plus rien ne tourne pour cette fenêtre
    pump(app, 0.3)
    assert len(dlg.lines) == sounds_mod.TRASH_FIRST_LINES


def test_huge_folder_lists_only_the_first_sounds(app, page, monkeypatch):
    # (vrai cas : plus de 1 100 sons dans un dossier faisaient tomber Tk ; ici la limite est réduite)
    monkeypatch.setattr(sounds_mod, "MAX_ROWS", 6)
    opened = []
    monkeypatch.setattr(app, "open_folder", lambda path: opened.append(Path(path)))
    lib = app.engine.library
    for i in range(7):
        lib.add_array(tone(0.05), SR, "france", "reload", f"En plus {i}")
    page.reload()
    wait(app, lambda: loaded(page) and len(page.entries) == 10, what="les 10 sons")
    wait(app, lambda: page._fill_job is None, what="fin du remplissage")  # noqa: SLF001
    assert len(shown_rows(page)) == 6 and len(page.rows) == 6
    assert page.more_box.winfo_manager() and "4 autres sons" in str(page.more_label.cget("text"))
    page.more_button.invoke()
    assert opened == [Path(lib.root) / "france" / "reload"]
    for entry in list(page.entries)[:5]:
        lib.remove(entry.path)
    page.reload()
    wait(app, lambda: loaded(page) and len(page.entries) == 5, what="5 sons")
    assert len(shown_rows(page)) == 5 and not page.more_box.winfo_manager()


def test_huge_trash_lists_only_the_first_sounds(app, page, monkeypatch):
    monkeypatch.setattr(sounds_mod, "MAX_TRASH_LINES", 4)
    lib = app.engine.library
    for i in range(6):
        lib.remove(lib.add_array(tone(0.05), SR, "usa", "reload", f"Vieux {i}"))
    dlg = page.open_trash()
    pump(app, 0.3)
    assert len(dlg.lines) == 4 and len(dlg.pending) == 2
    more = [w for w in dlg.body.winfo_children()
            if w.winfo_class() == "TLabel" and "autres sons" in str(w.cget("text"))]
    assert more and more[0].winfo_manager()
    dlg.restore(next(iter(dlg.lines)))  # une place se libère : le son suivant apparaît
    pump(app, 0.1)
    assert len(dlg.lines) == 4 and len(dlg.pending) == 1
    dlg.all_button.invoke()  # « Tout remettre » remet aussi ceux qui ne sont pas affichés
    wait(app, lambda: lib.trash() == [], what="tout remis")
    dlg.cancel()


def test_recorder_round_button_without_mic_is_not_waiting(app):
    button = record.RoundButton(app, lambda: None)
    button.set("wait")
    waiting = button._picture(False, False)  # noqa: SLF001
    button.set("off")
    off = button._picture(False, False)  # noqa: SLF001
    size = off.shape[0]
    middle = off[size // 2 - 3: size // 2 + 3, :]
    # « pas de micro » : rond vide, sans les trois points de « un instant »
    assert not np.array_equal(waiting, off)
    assert np.ptp(middle[:, size // 4: 3 * size // 4].reshape(-1, 3), axis=0).max() <= 2
    button.destroy()


def test_fresh_recording_is_not_thrown_away_without_asking(app, page, mic):
    """Échap, Annuler ou la croix dans l'éditeur d'une voix tout juste enregistrée : il demande."""
    page.record_button.invoke()
    dlg = widgets.Dialog.current
    wait(app, lambda: dlg.state == "idle")
    dlg.button.invoke()
    wait(app, lambda: dlg.state == "rec")
    dlg.button.invoke()
    wait(app, lambda: dlg.editor is not None, what="le vrai éditeur")
    editor = dlg.editor
    assert editor.always_confirm is True and not editor.changed()
    asked = []
    widgets.Dialog.auto = lambda d: (asked.append(d.title()), d.close(False))  # « Continuer »
    close = getattr(editor, "ask_close", editor.cancel)  # (ce que font Échap, Annuler, la croix)
    close()
    pump(app, 0.2)
    assert asked == ["Fermer sans enregistrer ?"] and not editor.closed
    widgets.Dialog.auto = lambda d: d.close(True)  # « Fermer sans enregistrer »
    close()
    wait(app, lambda: editor.closed)
    assert "Ma voix" not in [e.name for e in app.engine.library.entries("france", "reload")]
