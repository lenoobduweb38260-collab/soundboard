"""Tests des outils : journal (logsetup) et mise à jour (updater). Aucun accès réseau."""

from __future__ import annotations

import hashlib
import http.client
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
import types
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path, PurePosixPath, PureWindowsPath

import pytest

from wt_soundboard import logsetup, updater

PY = sys.executable
ROOT = Path(__file__).resolve().parent.parent
REPO = updater.UPDATE_REPO  # la mise à jour ne vient que du dépôt officiel
OLD = "a" * 40
NEW = "b" * 40
EXE = b"MZ" + bytes(range(256)) * 40  # faux exe : commence par « MZ »
URL = f"https://github.com/{REPO}/releases/latest/download/WTSoundboard.exe"


# ------------------------------------------------------------------ outils de test

@pytest.fixture(autouse=True)
def _clean_hooks():
    """Chaque test repart avec les crochets d'origine et sans journal ouvert."""
    sys_hook, thread_hook = sys.excepthook, threading.excepthook
    yield
    logsetup.shutdown()
    sys.excepthook, threading.excepthook = sys_hook, thread_hook


@pytest.fixture
def quiet(monkeypatch):
    """Crochets « d'avant » muets, qui notent leurs appels."""
    calls: list[tuple] = []
    monkeypatch.setattr(sys, "excepthook", lambda *a: calls.append(("sys", a)))
    monkeypatch.setattr(threading, "excepthook", lambda a: calls.append(("thread", a)))
    return calls


@pytest.fixture
def build(monkeypatch):
    """Fait croire que la CI a écrit wt_soundboard/_build.py."""
    import wt_soundboard

    def set_build(sha: str | None, date: str = "") -> None:
        mod = types.ModuleType("wt_soundboard._build")
        if sha is not None:
            mod.BUILD_SHA = sha  # type: ignore[attr-defined]
            mod.BUILD_DATE = date  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "wt_soundboard._build", mod)
        monkeypatch.setattr(wt_soundboard, "_build", mod, raising=False)

    return set_build


def local_date(iso: str) -> str:
    """Date « JJ/MM/AAAA » à l'heure de la machine qui lance les tests."""
    moment = datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone()
    return moment.strftime("%d/%m/%Y")


PUBLISHED = "2026-12-18T12:00:00Z"


@pytest.fixture
def timezone_of(monkeypatch):
    """Change le fuseau horaire du processus (sauté là où c'est impossible : Windows)."""
    if not hasattr(time, "tzset"):
        pytest.skip("pas de time.tzset sur ce système")

    def set_tz(name: str) -> None:
        monkeypatch.setenv("TZ", name)
        time.tzset()

    yield set_tz
    monkeypatch.undo()
    time.tzset()


def release(sha: str = NEW, **over) -> bytes:
    data = {
        "tag_name": "latest",
        "target_commitish": sha,
        "published_at": PUBLISHED,
        "created_at": "2026-12-18T11:50:00Z",
        "body": "Télécharge WTSoundboard.exe, mets-le dans un dossier et lance-le.",
        "assets": [
            {"name": "WTSoundboard.zip", "size": 111, "state": "uploaded"},
            {"name": "WTSoundboard.exe", "size": len(EXE), "state": "uploaded",
             "digest": "sha256:" + hashlib.sha256(EXE).hexdigest()},
        ],
    }
    data.update(over)
    return json.dumps(data).encode("utf-8")


class Fetch:
    """Faux ``fetch`` : renvoie des octets ou lève l'erreur donnée, et note les adresses."""

    def __init__(self, result):
        self.result = result
        self.urls: list[str] = []

    def __call__(self, url: str) -> bytes:
        self.urls.append(url)
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


class FakeResp:
    """Fausse réponse HTTP : sert ``data`` par morceaux, peut casser en route."""

    def __init__(self, data: bytes, length: int | None = -1, fail_after: int | None = None,
                 error: BaseException | None = None):
        self.data, self.pos = data, 0
        self.fail_after = fail_after
        self.error = error or ConnectionResetError("connexion coupée")
        self.headers = {} if length is None else {
            "Content-Length": str(len(data) if length == -1 else length)}
        self.closed = False

    def read(self, n: int = -1) -> bytes:
        if self.fail_after is not None and self.pos >= self.fail_after:
            raise self.error
        end = len(self.data) if n < 0 else min(len(self.data), self.pos + n)
        if self.fail_after is not None:
            end = min(end, max(self.fail_after, self.pos))
        out = self.data[self.pos:end]
        self.pos = end
        return out

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.closed = True
        return False


def http_error(code: int, msg: str = "erreur") -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://api.github.com/x", code, msg, {}, None)  # type: ignore[arg-type]


def names(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir())


def our_handlers() -> list[logging.Handler]:
    return [h for h in logging.getLogger(logsetup.LOGGER).handlers
            if getattr(h, logsetup._MARK, False)]


# ================================================================== logsetup

def test_setup_cree_le_journal_et_renvoie_son_chemin(tmp_path, quiet, build):
    build(None)  # comme sans _build.py, même si la CI (ou une compilation locale) en a écrit un
    path = logsetup.setup(tmp_path)
    assert path == tmp_path / "wt_soundboard.log" == logsetup.path()
    logging.getLogger("wt_soundboard.audio").info("carte son trouvée : été")
    logging.getLogger("wt_soundboard.audio").debug("détail inutile")
    text = path.read_text(encoding="utf-8")
    assert "Démarrage" in text and "version dev" in text
    assert "carte son trouvée : été" in text and "wt_soundboard.audio" in text
    assert "détail inutile" not in text
    assert logsetup.problem() == ""


def test_reglages_par_defaut_1_mo_fois_2(tmp_path, quiet):
    logsetup.setup(tmp_path)
    (handler,) = our_handlers()
    assert handler.maxBytes == 1_000_000  # type: ignore[attr-defined]
    assert handler.backupCount == 1  # type: ignore[attr-defined]  # .log + .log.1


def test_setup_deux_fois_pas_de_doublon(tmp_path, quiet):
    logsetup.setup(tmp_path)
    logsetup.setup(tmp_path)
    logsetup.setup(tmp_path)
    assert len(our_handlers()) == 1
    logging.getLogger("wt_soundboard").warning("ligne unique 123")
    text = (tmp_path / "wt_soundboard.log").read_text(encoding="utf-8")
    assert text.count("ligne unique 123") == 1
    assert text.count("Démarrage") == 1
    # les crochets ne s'enchaînent pas sur eux-mêmes
    assert sys.excepthook is logsetup._sys_hook
    assert threading.excepthook is logsetup._thread_hook
    assert logsetup._prev_sys_hook is not logsetup._sys_hook
    assert logsetup._prev_thread_hook is not logsetup._thread_hook
    # une erreur n'est écrite qu'une fois, et le crochet d'avant n'est appelé qu'une fois
    sys.excepthook(ValueError, ValueError("une seule fois"), None)
    text = (tmp_path / "wt_soundboard.log").read_text(encoding="utf-8")
    assert text.count("ValueError: une seule fois") == 1
    assert [c[0] for c in quiet] == ["sys"]


def test_crochet_enveloppe_par_un_autre_puis_setup_pas_de_doublon(tmp_path, quiet):
    """Un autre code enveloppe notre crochet, puis setup() repasse : une seule trace."""
    logsetup.setup(tmp_path / "a")
    ours_sys, ours_thread = sys.excepthook, threading.excepthook
    seen: list[str] = []

    def wrap_sys(*args):
        seen.append("sys")
        ours_sys(*args)

    def wrap_thread(args):
        seen.append("thread")
        ours_thread(args)

    sys.excepthook, threading.excepthook = wrap_sys, wrap_thread
    path = logsetup.setup(tmp_path / "b")
    sys.excepthook(ValueError, ValueError("pas en double"), None)
    threading.excepthook(types.SimpleNamespace(exc_type=KeyError, exc_value=KeyError("fil"),
                                               exc_traceback=None, thread=None))
    text = path.read_text(encoding="utf-8")
    assert text.count("ValueError: pas en double") == 1
    assert text.count("KeyError: 'fil'") == 1
    assert seen == ["sys", "thread"]  # l'autre crochet est bien prévenu, une fois


def test_setup_autre_dossier_remplace_le_gestionnaire(tmp_path, quiet):
    a, b = tmp_path / "a", tmp_path / "b"
    logsetup.setup(a)
    (first,) = our_handlers()
    assert logsetup.setup(b) == b / "wt_soundboard.log"
    (second,) = our_handlers()
    assert second is not first
    assert first.stream is None or first.stream.closed  # type: ignore[attr-defined]
    logging.getLogger("wt_soundboard").info("dans b seulement")
    assert "dans b seulement" in (b / "wt_soundboard.log").read_text(encoding="utf-8")
    assert "dans b seulement" not in (a / "wt_soundboard.log").read_text(encoding="utf-8")


def test_journal_qui_tourne(tmp_path, quiet):
    path = logsetup.setup(tmp_path, max_bytes=2000, backups=1)
    log = logging.getLogger("wt_soundboard.test")
    for i in range(300):
        log.info("ligne numéro %04d %s", i, "x" * 30)
    assert names(tmp_path) == ["wt_soundboard.log", "wt_soundboard.log.1"]  # pas de .2
    # petite marge : accents et fins de ligne Windows comptent pour plus d'un octet
    assert path.stat().st_size <= 2100
    assert (tmp_path / "wt_soundboard.log.1").stat().st_size <= 2100
    assert "ligne numéro 0299" in path.read_text(encoding="utf-8")
    assert "ligne numéro 0000" not in path.read_text(encoding="utf-8")
    # tail : les dernières lignes, dans l'ordre, en piochant dans le fichier de réserve
    last = logsetup.tail(5).splitlines()
    assert [line[-35:-31] for line in last] == ["0295", "0296", "0297", "0298", "0299"]
    many = logsetup.tail(30).splitlines()
    # les deux fichiers ne gardent qu'environ 2 × 2000 octets : sous Windows (fins de ligne
    # \r\n), un peu moins de 30 lignes peuvent rester ; elles doivent se suivre jusqu'à 0299
    assert 25 <= len(many) <= 30
    numbers = [int(re.search(r"numéro (\d{4})", line).group(1)) for line in many]  # type: ignore[union-attr]
    assert numbers == list(range(300 - len(many), 300))


def _refuse(*_a, **_k):
    raise PermissionError(13, "fichier utilisé par un autre programme")


def _count_opens(monkeypatch) -> list[int]:
    """Compte les réouvertures du fichier journal."""
    opens: list[int] = []
    real_open = logsetup._SafeRotatingHandler._open

    def counting(self):
        opens.append(1)
        return real_open(self)

    monkeypatch.setattr(logsetup._SafeRotatingHandler, "_open", counting)
    return opens


def test_rotation_renommage_impossible_copie_puis_vide(tmp_path, quiet, monkeypatch):
    """Deux fenêtres sous Windows : le fichier ne peut pas être renommé."""
    path = logsetup.setup(tmp_path, max_bytes=2000, backups=1)
    log = logging.getLogger("wt_soundboard.test")
    for i in range(100):
        log.info("avant %04d %s", i, "x" * 30)
    assert names(tmp_path) == ["wt_soundboard.log", "wt_soundboard.log.1"]
    monkeypatch.setattr(os, "rename", _refuse)
    monkeypatch.setattr(os, "replace", _refuse)
    for i in range(2000):
        log.info("pendant %04d %s", i, "x" * 30)
    monkeypatch.undo()
    # la promesse « 2 fichiers de taille limitée » tient toujours, sans fichier en plus
    assert names(tmp_path) == ["wt_soundboard.log", "wt_soundboard.log.1"]
    assert path.stat().st_size <= 2100
    assert (tmp_path / "wt_soundboard.log.1").stat().st_size <= 2100
    # et aucune ligne récente n'est perdue : la suite est complète à cheval sur les 2 fichiers
    numbers = [int(n) for n in re.findall(r"pendant (\d{4})", logsetup.tail(1000))]
    assert len(numbers) > 12 and numbers == list(range(numbers[0], 2000))


def test_rotation_totalement_bloquee_taille_bornee(tmp_path, quiet, monkeypatch):
    """Ni renommage ni copie possibles : un essai par minute, et le fichier reste borné."""
    import builtins
    path = logsetup.setup(tmp_path, max_bytes=2000, backups=1)
    log = logging.getLogger("wt_soundboard.test")
    for i in range(100):
        log.info("avant %04d %s", i, "x" * 30)
    reserve = (tmp_path / "wt_soundboard.log.1").read_bytes()
    real_open = builtins.open

    def fake_open(file, mode="r", *a, **k):
        if str(file).endswith(".log.1") and "w" in mode:
            raise PermissionError(13, "fichier de réserve protégé")
        return real_open(file, mode, *a, **k)

    monkeypatch.setattr(os, "rename", _refuse)
    monkeypatch.setattr(os, "replace", _refuse)
    monkeypatch.setattr(os, "remove", _refuse)
    monkeypatch.setattr(os, "unlink", _refuse)
    monkeypatch.setattr(builtins, "open", fake_open)
    opens = _count_opens(monkeypatch)
    biggest = 0
    for i in range(2000):
        log.info("pendant %04d %s", i, "x" * 30)
        biggest = max(biggest, path.stat().st_size)
    monkeypatch.undo()
    assert biggest <= 5 * 2000 + 200  # jamais plus de 5 fois la limite
    assert len(opens) < 60  # avant : une fermeture/réouverture par ligne (près de 2000)
    assert (tmp_path / "wt_soundboard.log.1").read_bytes() == reserve  # réserve pas détruite
    text = path.read_text(encoding="utf-8")
    assert "pendant 1999" in text
    assert "journal vidé" in text  # le trou est expliqué dans le journal lui-même
    # dès que le blocage cesse (et la minute passée), la rotation normale reprend
    (handler,) = our_handlers()
    handler._retry_at = 0.0  # type: ignore[attr-defined]
    for i in range(100):
        log.info("après %04d %s", i, "x" * 30)
    assert path.stat().st_size <= 2100
    assert (tmp_path / "wt_soundboard.log.1").stat().st_size <= 2100


def test_rotation_bloquee_un_essai_par_minute(tmp_path, quiet, monkeypatch):
    import builtins
    path = logsetup.setup(tmp_path, max_bytes=2000, backups=1)
    log = logging.getLogger("wt_soundboard.test")
    real_open = builtins.open

    def fake_open(file, mode="r", *a, **k):
        if str(file).endswith(".log.1") and "w" in mode:
            raise PermissionError(13, "fichier de réserve protégé")
        return real_open(file, mode, *a, **k)

    tries: list[int] = []

    def refuse(*_a, **_k):
        tries.append(1)
        raise PermissionError(13, "fichier utilisé par un autre programme")

    now = [1000.0]
    monkeypatch.setattr(logsetup.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(os, "rename", refuse)
    monkeypatch.setattr(os, "replace", refuse)
    monkeypatch.setattr(builtins, "open", fake_open)
    for i in range(60):  # dépasse la limite, mais reste loin du plafond
        log.info("ligne %04d %s", i, "x" * 30)
    assert len(tries) == 1
    now[0] += 61
    log.info("une minute plus tard")
    assert len(tries) == 2
    monkeypatch.undo()
    assert "ligne 0000" in path.read_text(encoding="utf-8")  # rien n'a été perdu


def test_backups_zero_garde_un_fichier_de_reserve(tmp_path, quiet):
    logsetup.setup(tmp_path, max_bytes=2000, backups=0)  # 0 = jamais de rotation dans logging
    log = logging.getLogger("wt_soundboard.test")
    for i in range(300):
        log.info("ligne %04d %s", i, "x" * 30)
    assert names(tmp_path) == ["wt_soundboard.log", "wt_soundboard.log.1"]
    assert (tmp_path / "wt_soundboard.log").stat().st_size <= 2100


def test_exception_dans_un_thread_ecrite_dans_le_journal(tmp_path, quiet):
    path = logsetup.setup(tmp_path)

    def casse():
        raise ZeroDivisionError("division dans le fil")

    thread = threading.Thread(target=casse, name="fil-audio")
    thread.start()
    thread.join(5)
    assert not thread.is_alive()
    text = path.read_text(encoding="utf-8")
    assert "fil-audio" in text
    assert "Traceback (most recent call last)" in text
    assert "ZeroDivisionError: division dans le fil" in text
    assert "in casse" in text  # la trace complète, pas juste le message
    assert [c[0] for c in quiet] == ["thread"]  # le crochet d'avant est prévenu une fois


def test_systemexit_dans_un_thread_ignore(tmp_path, quiet):
    path = logsetup.setup(tmp_path)
    args = types.SimpleNamespace(exc_type=SystemExit, exc_value=SystemExit(0),
                                 exc_traceback=None, thread=None)
    threading.excepthook(args)
    assert "SystemExit" not in path.read_text(encoding="utf-8")


def test_excepthook_principal(tmp_path, quiet):
    path = logsetup.setup(tmp_path)
    try:
        raise RuntimeError("boum éà")
    except RuntimeError:
        sys.excepthook(*sys.exc_info())
    text = path.read_text(encoding="utf-8")
    assert "RuntimeError: boum éà" in text and "Traceback" in text
    assert "test_excepthook_principal" in text
    assert quiet and quiet[0][0] == "sys"


def test_ctrl_c_pas_dans_le_journal(tmp_path, quiet):
    path = logsetup.setup(tmp_path)
    sys.excepthook(KeyboardInterrupt, KeyboardInterrupt(), None)
    assert "KeyboardInterrupt" not in path.read_text(encoding="utf-8")
    assert [c[0] for c in quiet] == ["sys"]


def test_crochets_ne_levent_jamais(tmp_path, quiet, monkeypatch):
    logsetup.setup(tmp_path)

    def casse(*_a, **_k):
        raise OSError("disque plein")

    monkeypatch.setattr(logging.Logger, "error", casse)
    monkeypatch.setattr(sys, "stderr", None)  # comme dans l'exe sans console
    sys.excepthook(ValueError, ValueError("x"), None)
    threading.excepthook(types.SimpleNamespace(exc_type=ValueError, exc_value=None,
                                               exc_traceback=None, thread=None))
    assert quiet == []  # pas de console : le crochet d'avant n'est pas appelé


def test_shutdown_remet_les_crochets(tmp_path, quiet):
    before_sys, before_thread = sys.excepthook, threading.excepthook
    logsetup.setup(tmp_path)
    assert sys.excepthook is not before_sys
    logsetup.shutdown()
    assert sys.excepthook is before_sys and threading.excepthook is before_thread
    assert our_handlers() == []
    assert logsetup.tail() == "" and logsetup.path() is None
    logsetup.shutdown()  # deux fois : sans effet


def test_tail(tmp_path, quiet):
    assert logsetup.tail() == ""  # avant setup : vide, pas d'erreur
    logsetup.setup(tmp_path)
    log = logging.getLogger("wt_soundboard.test")
    for i in range(10):
        log.info("L%d", i)
    assert [line.rsplit(" ", 1)[-1] for line in logsetup.tail(3).splitlines()] == ["L7", "L8", "L9"]
    assert logsetup.tail(0) == ""
    assert logsetup.tail(-5) == ""
    assert len(logsetup.tail().splitlines()) == 11  # 10 lignes + la ligne de démarrage
    with open(tmp_path / "wt_soundboard.log", "ab") as raw:
        raw.write(b"\xff\xfe pas de l'utf-8\n")
    assert "pas de l'utf-8" in logsetup.tail()  # fichier abîmé : pas d'erreur


def test_tail_cache_le_dossier_personnel(tmp_path, quiet, monkeypatch):
    home = tmp_path / "Users" / "JeanDupont"
    home.mkdir(parents=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    path = logsetup.setup(tmp_path)
    logging.getLogger("wt_soundboard").info("fichier %s", home / "Desktop" / "son.wav")
    assert "JeanDupont" in path.read_text(encoding="utf-8")  # le fichier garde tout
    shown = logsetup.tail()
    assert "JeanDupont" not in shown
    assert str(Path("~") / "Desktop" / "son.wav") in shown
    assert "JeanDupont" in logsetup.tail(mask_home=False)


@pytest.mark.parametrize("texte, attendu", [
    (r"C:\Users\Jean Dupont\Desktop\son.wav", r"~\Desktop\son.wav"),
    (r"c:\Users\Jean Dupont\Desktop\son.wav", r"~\Desktop\son.wav"),  # lecteur en minuscule
    (r"C:\users\jean dupont\Desktop\son.wav", r"~\Desktop\son.wav"),  # autre casse
    (r"C:\USERS\JEAN DUPONT", "~"),
    ("C:/Users/jean dupont/x.wav", "~/x.wav"),
    (r"'C:\\Users\\Jean Dupont\\a.py'", r"'~\\a.py'"),  # antislashs doublés (repr)
    (r"'c:\\users\\JEAN DUPONT\\a.py'", r"'~\\a.py'"),
    # forme courte de Windows (fréquente dans le dossier temporaire de l'exe)
    (r"C:\Users\JEANDU~1\AppData\Local\Temp\_MEI1\x.py", r"~\AppData\Local\Temp\_MEI1\x.py"),
    (r'File "c:\users\jeandu~1\AppData\x.py", line 3', r'File "~\AppData\x.py", line 3'),
    (r"'C:\\Users\\JEANDU~1\\x.py'", r"'~\\x.py'"),
    # un autre compte que le dossier personnel connu : caché aussi
    (r"D:\Users\Marie Curie\Music\a.wav", r"~\Music\a.wav"),
    # sans séparateur après le nom : on cache jusqu'à la fin de la ligne (un peu trop,
    # plutôt que de laisser voir la fin d'un nom à espaces)
    (r"dossier C:\Users\Paul introuvable", "dossier ~"),
    (r"dossier « C:\Users\Marie Curie » introuvable", "dossier « ~ » introuvable"),
    (r"(C:\Users\Marie Curie)", "(~)"),
    ("'C:\\Users\\Marie Curie' absent", "'~' absent"),
    ("C:\\Users\\Marie Curie\nligne suivante", "~\nligne suivante"),
    (r"x_C:\Users\Marie\a.wav", r"x_~\a.wav"),  # collé derrière « _ »
    # un nom qui commence pareil n'est pas coupé en deux
    (r"C:\Users\Jean Dupontel\a.wav", r"~\a.wav"),
    # rien à cacher : inchangé
    (r"C:\Jeux\WarThunder\sons\a.wav", r"C:\Jeux\WarThunder\sons\a.wav"),
    ("carte son : Casque (Realtek)", "carte son : Casque (Realtek)"),
])
def test_masque_du_dossier_personnel_sous_windows(monkeypatch, texte, attendu):
    home = PureWindowsPath(r"C:\Users\Jean Dupont")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    assert logsetup._mask_home(texte) == attendu


@pytest.mark.parametrize("texte, attendu", [
    ("connecté : runneradmin sur RUNNERVM8Z2IT", "connecté : <toi> sur <PC>"),
    ("Casque de RunnerAdmin (Bluetooth)", "Casque de <toi> (Bluetooth)"),
    ("runneradmin2 et xrunneradmin et runneradmin-bis", "runneradmin2 et xrunneradmin et runneradmin-bis"),
    ("rien à cacher", "rien à cacher"),
])
def test_masque_le_nom_d_utilisateur_et_du_pc(monkeypatch, texte, attendu):
    home = PureWindowsPath(r"C:\Users\runneradmin")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setenv("USERNAME", "runneradmin")
    monkeypatch.setenv("COMPUTERNAME", "runnervm8z2it")
    assert logsetup._mask_home(texte) == attendu
    assert logsetup.mask(texte) == attendu  # pour les textes copiés ailleurs que tail()
    monkeypatch.setenv("USERNAME", "Al")  # trop court : on ne cache pas des bouts de mots
    assert logsetup._mask_home("Al a lancé l'appli") == "Al a lancé l'appli"


def test_masque_du_dossier_personnel_cas_limites(monkeypatch):
    def casse(cls):
        raise RuntimeError("pas de dossier personnel")

    monkeypatch.setattr(Path, "home", classmethod(casse))
    assert logsetup._mask_home("texte /home/x") == "texte /home/x"
    # même sans dossier personnel connu, la forme Windows est cachée
    assert logsetup._mask_home(r"C:\Users\Paul\a.wav") == r"~\a.wav"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: Path("/")))
    assert logsetup._mask_home("fichier /etc/x") == "fichier /etc/x"
    # hors Windows la casse compte : un autre dossier n'est pas touché
    home = PurePosixPath("/home/jean")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    assert logsetup._mask_home("/home/JEAN/a.wav") == "/home/JEAN/a.wav"
    assert logsetup._mask_home("lu : /home/jean/a.wav, /home/jean") == "lu : ~/a.wav, ~"
    assert logsetup._mask_home("/home/jeanne/a.wav") == "/home/jeanne/a.wav"  # autre nom


def test_tail_pendant_une_rotation_ne_perd_ni_ne_double_rien(tmp_path, quiet, monkeypatch):
    """Une rotation qui tombe entre la lecture des deux fichiers ne fausse pas ``tail``."""
    logsetup.setup(tmp_path, max_bytes=2000, backups=1)
    log = logging.getLogger("wt_soundboard.test")
    for i in range(100):
        log.info("ligne %04d %s", i, "x" * 30)
    real_read = logsetup._read_lines
    started: list[threading.Thread] = []

    def ecrit_beaucoup():
        for i in range(100, 160):  # de quoi déclencher au moins une rotation
            log.info("ligne %04d %s", i, "x" * 30)

    read_files: list[str] = []

    def read(file):
        lines = real_read(file)
        read_files.append(file.name)
        if not started:  # juste après la lecture du premier fichier
            thread = threading.Thread(target=ecrit_beaucoup)
            started.append(thread)
            thread.start()
            thread.join(0.4)  # sans verrou, la rotation a le temps de passer ici
        return lines

    monkeypatch.setattr(logsetup, "_read_lines", read)
    shown = logsetup.tail(1000)
    started[0].join(5)
    assert not started[0].is_alive()
    numbers = [int(n) for n in re.findall(r"ligne (\d{4})", shown)]
    # l'état d'avant, complet et sans doublon, lu dans les deux fichiers
    assert read_files == ["wt_soundboard.log", "wt_soundboard.log.1"]
    assert len(numbers) > 12 and numbers == list(range(numbers[0], 100))
    monkeypatch.undo()
    numbers = [int(n) for n in re.findall(r"ligne (\d{4})", logsetup.tail(1000))]
    # et les lignes écrites entre-temps sont là
    assert len(numbers) > 12 and numbers == list(range(numbers[0], 160))


def test_tail_en_memoire_pendant_que_des_fils_ecrivent(tmp_path, quiet):
    blocker = tmp_path / "fichier.txt"
    blocker.write_text("x", encoding="utf-8")
    logsetup.setup(blocker / "sous-dossier")
    stop = threading.Event()

    def ecrit(k: int) -> None:
        log = logging.getLogger(f"wt_soundboard.fil{k}")
        while not stop.is_set():
            log.info("fil %d", k)

    threads = [threading.Thread(target=ecrit, args=(k,)) for k in range(3)]
    for thread in threads:
        thread.start()
    try:
        deadline = time.monotonic() + 0.3
        results = []
        while time.monotonic() < deadline:
            results.append(logsetup.tail(50))
    finally:
        stop.set()
        for thread in threads:
            thread.join(5)
    assert results and all(results)  # jamais vide


@pytest.mark.parametrize("base", [None, 3, "a\0b", b"octets"])
def test_setup_ne_leve_jamais_meme_avec_un_dossier_invalide(base, quiet, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # dossier courant vide : on voit si quelque chose y est écrit
    path = logsetup.setup(base)
    assert isinstance(path, Path) and not path.exists()
    assert "Impossible d'écrire le journal" in logsetup.problem()
    assert "\0" not in logsetup.problem()
    logsetup.setup(base)  # deux fois : toujours un seul gestionnaire
    assert len(our_handlers()) == 1
    logging.getLogger("wt_soundboard").info("noté quand même")
    assert "noté quand même" in logsetup.tail()
    assert names(tmp_path) == []  # rien n'est écrit dans le dossier courant


def test_setup_nom_de_dossier_trop_long(tmp_path, quiet):
    path = logsetup.setup(tmp_path / ("z" * 300))
    assert path.name == "wt_soundboard.log"
    assert "Impossible d'écrire le journal" in logsetup.problem()
    assert names(tmp_path) == []
    logging.getLogger("wt_soundboard").info("noté quand même")
    assert "noté quand même" in logsetup.tail()


def test_probleme_sans_jargon(tmp_path, quiet):
    blocker = tmp_path / "fichier.txt"
    blocker.write_text("x", encoding="utf-8")
    logsetup.setup(blocker / "sous-dossier")
    shown = logsetup.problem()
    assert shown.startswith("Impossible d'écrire le journal dans le dossier «")
    assert not re.search(r"\w+(Error|Exception)\b", shown)  # pas de nom de classe Python
    # le détail technique reste dans le journal, pour le dépannage
    assert re.search(r"Impossible d'écrire le journal.*\[\w+Error: ", logsetup.tail())


def test_ligne_de_demarrage_avec_la_version_de_la_ci(tmp_path, quiet, build):
    build("0123456789abcdef0123456789abcdef01234567", "2026-12-19T10:00:00Z")
    path = logsetup.setup(tmp_path)
    assert "version 0123456789ab du 2026-12-19T10:00:00Z" in path.read_text(encoding="utf-8")


def test_dossier_non_inscriptible_journal_en_memoire(tmp_path, quiet):
    blocker = tmp_path / "fichier.txt"
    blocker.write_text("x", encoding="utf-8")
    path = logsetup.setup(blocker / "sous-dossier")  # impossible : le parent est un fichier
    assert path == blocker / "sous-dossier" / "wt_soundboard.log"
    assert not path.exists()
    assert "Impossible d'écrire le journal" in logsetup.problem()
    logging.getLogger("wt_soundboard").info("toujours noté")
    sys.excepthook(ValueError, ValueError("erreur gardée"), None)
    shown = logsetup.tail()
    assert "toujours noté" in shown and "ValueError: erreur gardée" in shown
    assert len(our_handlers()) == 1
    logsetup.setup(tmp_path)  # un dossier correct ensuite : retour au fichier
    assert logsetup.problem() == "" and len(our_handlers()) == 1


def test_install_tk(tmp_path, quiet):
    path = logsetup.setup(tmp_path)
    root = types.SimpleNamespace()
    seen: list[str] = []
    logsetup.install_tk(root, notify=seen.append)
    try:
        raise KeyError("clic cassé")
    except KeyError:
        root.report_callback_exception(*sys.exc_info())
    text = path.read_text(encoding="utf-8")
    assert "KeyError: 'clic cassé'" in text and "interface" in text
    # dit où trouver le journal et quoi en faire, pas seulement « le détail est dans le journal »
    assert seen == [logsetup.GENERIC_ERROR]
    assert "Aide" in seen[0] and "Copier le journal" in seen[0] and "envoie" in seen[0]

    def notify_casse(_msg):
        raise RuntimeError("fenêtre fermée")

    logsetup.install_tk(root, notify=notify_casse)
    root.report_callback_exception(ValueError, ValueError("v"), None)  # ne lève pas


def test_install_tk_avec_un_vrai_tk(tmp_path, quiet):
    """Avec une vraie fenêtre tkinter (sauté s'il n'y a pas d'écran)."""
    tkinter = pytest.importorskip("tkinter")
    try:
        root = tkinter.Tk()
    except tkinter.TclError as exc:
        pytest.skip(f"pas d'écran pour tkinter : {exc}")
    try:
        root.withdraw()
        path = logsetup.setup(tmp_path)
        seen: list[str] = []
        logsetup.install_tk(root, notify=seen.append)

        def casse():
            raise KeyError("minuterie cassée")

        root.after(1, casse)
        root.after(150, root.quit)
        root.mainloop()
    finally:
        root.destroy()
    assert "KeyError: 'minuterie cassée'" in path.read_text(encoding="utf-8")
    assert len(seen) == 1


_SCRIPT = """
import sys, threading
from pathlib import Path
from wt_soundboard import logsetup
if sys.argv[2] == "sans-console":
    sys.stderr = None
logsetup.setup(Path(sys.argv[1]))
logsetup.setup(Path(sys.argv[1]))
def casse():
    raise ZeroDivisionError("division dans le fil")
t = threading.Thread(target=casse, name="fil-test"); t.start(); t.join()
raise RuntimeError("boum principal")
"""


@pytest.mark.parametrize("mode", ["sans-console", "console"])
def test_vrai_processus_qui_plante(tmp_path, mode):
    """De bout en bout : un vrai programme plante, les deux traces sont dans le journal."""
    done = subprocess.run([PY, "-c", _SCRIPT, str(tmp_path), mode], cwd=ROOT,
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 1
    text = (tmp_path / "wt_soundboard.log").read_text(encoding="utf-8")
    assert text.count("ZeroDivisionError: division dans le fil") == 1
    assert text.count("RuntimeError: boum principal") == 1
    assert "fil-test" in text and text.count("Traceback (most recent call last)") == 2
    if mode == "console":  # avec une console, la trace s'affiche toujours comme avant
        assert "boum principal" in done.stderr and "division dans le fil" in done.stderr
    else:
        assert "boum principal" not in done.stderr


def test_imports_legers():
    code = ("import sys; import wt_soundboard.logsetup, wt_soundboard.updater; "
            "lourds = [m for m in ('numpy', 'scipy', 'sounddevice', 'soundfile', 'tkinter', "
            "'PIL', 'pyaudiowpatch') if m in sys.modules]; print(lourds)")
    done = subprocess.run([PY, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "[]"


# ================================================================== updater.current_build

def test_current_build_sans_fichier_de_ci():
    if (ROOT / "wt_soundboard" / "_build.py").exists():
        pytest.skip("un _build.py est présent dans le dépôt")
    assert updater.current_build() == {"sha": "dev", "date": ""}


def test_current_build_ecrit_par_la_ci(build):
    build(f"  {OLD}\n", "2026-12-01T10:00:00Z")
    assert updater.current_build() == {"sha": OLD, "date": "2026-12-01T10:00:00Z"}


def test_current_build_abime(build, monkeypatch):
    build(None)  # module sans BUILD_SHA
    assert updater.current_build() == {"sha": "dev", "date": ""}
    build("", "2026-12-01")
    assert updater.current_build() == {"sha": "dev", "date": ""}
    import wt_soundboard
    monkeypatch.delattr(wt_soundboard, "_build", raising=False)
    monkeypatch.setitem(sys.modules, "wt_soundboard._build", None)  # import impossible
    assert updater.current_build() == {"sha": "dev", "date": ""}


# ================================================================== updater.check

@pytest.mark.parametrize("error", [
    urllib.error.URLError("pas de réseau"),
    OSError("réseau injoignable"),
    TimeoutError("trop long"),
    ConnectionResetError("coupé"),
    RuntimeError("n'importe quoi"),
])
def test_check_hors_ligne(build, error):
    build(OLD)
    fetch = Fetch(error)
    assert updater.check(REPO, fetch=fetch) is None
    assert fetch.urls == [f"https://api.github.com/repos/{REPO}/releases/tags/latest"]


@pytest.mark.parametrize("code", [403, 429, 404, 500])
def test_check_limite_d_api_ou_erreur_http(build, code):
    build(OLD)
    assert updater.check(REPO, fetch=Fetch(http_error(code, "rate limit exceeded"))) is None


def _http_error_with(code: int, msg: str, headers: dict) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://api.github.com/x", code, msg, headers, None)  # type: ignore[arg-type]


@pytest.mark.parametrize("error, attendu", [
    (urllib.error.URLError("pas de réseau"), "pas d'internet"),
    (TimeoutError("trop long"), "pas d'internet"),
    (ConnectionResetError("coupé"), "pas d'internet"),
    (http.client.RemoteDisconnected("fermé"), "pas d'internet"),
    (_http_error_with(403, "Forbidden", {"X-RateLimit-Remaining": "0"}), "trop de demandes"),
    (http_error(403, "rate limit exceeded"), "trop de demandes"),
    (http_error(429), "trop de demandes"),
    (_http_error_with(403, "Forbidden", {"X-RateLimit-Remaining": "41"}), "refuse"),
    (http_error(404), "pas en ligne pour l'instant"),
    (http_error(500), "souci"),
    (http_error(418), "418"),
    (RuntimeError("n'importe quoi"), "Réessaie plus tard"),
])
def test_check_dit_pourquoi_il_n_a_pas_pu_verifier(build, error, attendu):
    """La cause est dite au joueur (updater.last_error) : pas toujours « pas d'internet ? »."""
    build(OLD)
    assert updater.check(REPO, fetch=Fetch(error)) is None
    assert attendu in updater.last_error
    if attendu != "pas d'internet":
        assert "internet" not in updater.last_error.lower()
    assert updater.check(REPO, fetch=Fetch(release(NEW))) is not None
    assert updater.last_error == ""  # elle a répondu : plus rien à dire


@pytest.mark.parametrize("body, attendu", [
    (b"<html>Connecte-toi au wifi de l'hotel</html>", "Wi-Fi public"),
    (b"", "Wi-Fi public"),
    (b"\xff\xfe\x00", "Wi-Fi public"),
    (b"[]", "réponse inattendue"),
    (b'{"message": "API rate limit exceeded"}', "réponse inattendue"),
])
def test_check_reponse_qui_n_est_pas_celle_de_github(build, body, attendu):
    build(OLD)
    assert updater.check(REPO, fetch=Fetch(body)) is None
    assert attendu in updater.last_error and "internet" not in updater.last_error.lower()


def test_check_corps_de_la_limite_d_api(build):
    build(OLD)
    body = json.dumps({"message": "API rate limit exceeded for 1.2.3.4.",
                       "documentation_url": "https://docs.github.com/rest"}).encode()
    assert updater.check(REPO, fetch=Fetch(body)) is None


@pytest.mark.parametrize("body", [
    b"", b"<html>portail wifi</html>", b"[]", b"null", b"42", b'"texte"', b"\xff\xfe\x00",
    b"{}", b'{"target_commitish": 5}', b'{"target_commitish": null}',
    b'{"target_commitish": "main"}', b'{"target_commitish": ""}',
    b'{"target_commitish": "' + b"g" * 40 + b'"}', b'{"target_commitish": "abc"}',
    b'{"target_commitish": ["' + b"b" * 40 + b'"]}',
])
def test_check_json_inattendu(build, body):
    build(OLD)
    assert updater.check(REPO, fetch=Fetch(body)) is None


def test_check_champs_bizarres_mais_version_lisible(build):
    build(OLD)
    info = updater.check(REPO, fetch=Fetch(release(
        NEW, published_at=12, created_at=None, body=["pas", "du", "texte"], assets="rien")))
    assert info == updater.UpdateInfo(True, URL, "", "", 0, "")
    info = updater.check(REPO, fetch=Fetch(release(NEW, assets=[
        None, 3, {"name": "WTSoundboard.exe", "size": "gros", "digest": "sha256:zz"}])))
    assert info is not None and info.available and info.size == 0 and info.sha256 == ""
    info = updater.check(REPO, fetch=Fetch(release(NEW, assets=[
        {"name": "WTSoundboard.exe", "size": True, "digest": 7}])))
    assert info is not None and info.size == 0 and info.sha256 == ""


@pytest.mark.parametrize("repo", ["copain-sympa/sons-de-ouf", "quelquun/soundboard", "", "  ",
                                  "pas un dépôt", "a/b/c", "../../etc", "a/b?x=1", "a/b#c",
                                  "https://github.com/a/b", "/b", "a/", "a/..", "a/.", None, 12])
def test_check_demande_toujours_au_depot_officiel(build, repo):
    """Le dépôt des sons (réglable) ne décide jamais d'où vient le nouvel exe."""
    build(OLD)
    fetch = Fetch(release(NEW))
    info = updater.check(repo, fetch=fetch)
    assert fetch.urls == [
        "https://api.github.com/repos/lenoobduweb38260-collab/soundboard/releases/tags/latest"]
    assert info is not None and info.available
    assert info.url == ("https://github.com/lenoobduweb38260-collab/soundboard/releases/latest/"
                        "download/WTSoundboard.exe")
    assert updater.check(fetch=Fetch(release(NEW))) == info  # sans dépôt du tout : pareil


def test_check_version_identique(build):
    build(NEW, "2026-12-18T11:40:00Z")
    info = updater.check(REPO, fetch=Fetch(release(NEW)))
    assert info is not None and info.available is False
    assert info.url == URL and info.date == local_date(PUBLISHED)
    assert info.notes.startswith("Télécharge WTSoundboard.exe")
    build(NEW[:7].upper())  # sha court / majuscules
    info = updater.check(REPO, fetch=Fetch(release(NEW)))
    assert info is not None and info.available is False


def test_check_version_plus_recente(build):
    build(OLD, "2026-12-01T10:00:00Z")
    fetch = Fetch(release(NEW))
    info = updater.check(f"  {REPO} ", fetch=fetch)
    assert info == updater.UpdateInfo(
        available=True, url=URL, date=local_date(PUBLISHED),
        notes="Télécharge WTSoundboard.exe, mets-le dans un dossier et lance-le.",
        size=len(EXE), sha256=hashlib.sha256(EXE).hexdigest())
    assert fetch.urls == [f"https://api.github.com/repos/{REPO}/releases/tags/latest"]


@pytest.mark.parametrize("tz, attendu", [
    ("UTC0", "18/12/2026"),
    ("XXX-13", "19/12/2026"),  # UTC+13 (Nouvelle-Zélande en été) : déjà le lendemain
    ("XXX+11", "18/12/2026"),  # UTC-11
    ("XXX-1", "18/12/2026"),  # France en hiver
])
def test_check_date_a_l_heure_du_pc(build, timezone_of, tz, attendu):
    timezone_of(tz)
    build(OLD)
    info = updater.check(REPO, fetch=Fetch(release(NEW)))
    assert info is not None and info.date == attendu == local_date(PUBLISHED)
    info = updater.check(REPO, fetch=Fetch(release(NEW, published_at="2026-12-18T23:30:00Z")))
    assert info is not None and info.date == ("18/12/2026" if tz in ("UTC0", "XXX+11") else "19/12/2026")


def test_check_plus_recente_sans_dates(build):
    build(OLD)  # pas de BUILD_DATE
    info = updater.check(REPO, fetch=Fetch(release(NEW, published_at=None, created_at=None)))
    assert info is not None and info.available is True and info.date == ""
    build(OLD, "le 1er décembre")  # date illisible : on se fie au sha
    info = updater.check(REPO, fetch=Fetch(release(NEW)))
    assert info is not None and info.available is True


def test_check_publication_plus_vieille_que_l_appli(build):
    build(OLD, "2026-12-19T08:00:00Z")  # exe compilé APRÈS la publication (autre branche)
    info = updater.check(REPO, fetch=Fetch(release(NEW)))
    assert info is not None and info.available is False


def test_check_version_de_developpement(build):
    build(None)
    info = updater.check(REPO, fetch=Fetch(release(NEW)))
    assert info is not None and info.available is False and info.url == URL


def test_check_exe_pas_encore_en_ligne(build):
    build(OLD)
    info = updater.check(REPO, fetch=Fetch(release(
        NEW, assets=[{"name": "WTSoundboard.zip", "size": 5, "state": "uploaded"}])))
    assert info is not None and info.available is False
    info = updater.check(REPO, fetch=Fetch(release(
        NEW, assets=[{"name": "WTSoundboard.exe", "size": 5, "state": "new"}])))
    assert info is not None and info.available is False
    data = json.loads(release(NEW))
    del data["assets"]  # liste absente : on ne bloque pas
    info = updater.check(REPO, fetch=Fetch(json.dumps(data).encode()))
    assert info is not None and info.available is True and info.size == 0


def test_check_notes_longues_et_texte_str(build):
    build(OLD)
    info = updater.check(REPO, fetch=Fetch(release(NEW, body="  " + "é" * 5000)))
    assert info is not None and len(info.notes) == updater.MAX_NOTES
    info = updater.check(REPO, fetch=Fetch(release(NEW).decode("utf-8")))  # fetch qui rend du texte
    assert info is not None and info.available is True


def test_check_ne_leve_jamais(build, monkeypatch):
    def casse():
        raise RuntimeError("fichier de version cassé")

    monkeypatch.setattr(updater, "current_build", casse)
    assert updater.check(REPO, fetch=Fetch(release(NEW))) is None


def test_check_fetch_par_defaut(build, monkeypatch):
    """Sans ``fetch`` : passe par urllib avec le délai demandé (réseau simulé)."""
    build(OLD)
    seen: list[tuple] = []

    def fake_open(url, timeout, accept="*/*"):
        seen.append((url, timeout, accept))
        return FakeResp(release(NEW))

    monkeypatch.setattr(updater, "_open_url", fake_open)
    info = updater.check(REPO, timeout=3)
    assert info is not None and info.available is True
    assert seen == [(f"https://api.github.com/repos/{REPO}/releases/tags/latest", 3,
                     "application/vnd.github+json")]

    def offline(url, timeout, accept="*/*"):
        raise urllib.error.URLError("hors ligne")

    monkeypatch.setattr(updater, "_open_url", offline)
    assert updater.check(REPO) is None

    monkeypatch.setattr(updater, "_open_url",
                        lambda *a, **k: FakeResp(b" " * (updater.MAX_API_BYTES + 10)))
    assert updater.check(REPO) is None  # réponse énorme : refusée


def test_open_url_entetes_et_https_seulement(monkeypatch):
    captured: list[tuple] = []

    def fake_open(self, req, data=None, timeout=None):
        captured.append((req.full_url, dict(req.header_items()), timeout))
        return FakeResp(b"ok")

    monkeypatch.setattr(urllib.request.OpenerDirector, "open", fake_open)
    assert updater._get("https://api.github.com/x", timeout=4) == b"ok"
    url, headers, timeout = captured[0]
    assert url == "https://api.github.com/x" and timeout == 4
    assert headers["User-agent"] == "wt-soundboard-auto"
    with pytest.raises(ValueError):
        updater._open_url("http://api.github.com/x", 4)
    with pytest.raises(ValueError):
        updater._open_url("file:///etc/passwd", 4)
    assert len(captured) == 1


def test_meme_user_agent_que_sync():
    source = (ROOT / "wt_soundboard" / "sync.py").read_text(encoding="utf-8")
    found = re.search(r'^USER_AGENT\s*=\s*"([^"]+)"', source, re.M)
    if not found:
        pytest.skip("sync.py ne définit plus USER_AGENT")
    assert updater.USER_AGENT == found.group(1)


def test_redirection_https_seulement():
    handler = updater._HttpsOnlyRedirect()
    req = urllib.request.Request(URL)
    with pytest.raises(urllib.error.HTTPError):
        handler.redirect_request(req, None, 302, "Found", {}, "http://exemple.invalid/a.exe")
    with pytest.raises(urllib.error.HTTPError):
        handler.redirect_request(req, None, 302, "Found", {}, "ftp://exemple.invalid/a.exe")
    again = handler.redirect_request(req, None, 302, "Found", {},
                                     "https://objects.githubusercontent.com/a.exe")
    assert again is not None and again.full_url == "https://objects.githubusercontent.com/a.exe"


# ================================================================== updater.download

def test_download_ok(tmp_path, monkeypatch):
    monkeypatch.setattr(updater, "CHUNK", 1000)
    dest = tmp_path / "WTSoundboard-nouveau.exe"
    steps: list[tuple[int, int]] = []
    fetch = Fetch(EXE)
    out = updater.download(URL, dest, progress=lambda d, t: steps.append((d, t)), fetch=fetch)
    assert out == dest and dest.read_bytes() == EXE
    assert names(tmp_path) == ["WTSoundboard-nouveau.exe"]  # pas de .part
    assert fetch.urls == [URL]
    assert len(steps) > 5 and steps[-1] == (len(EXE), len(EXE))
    assert [d for d, _ in steps] == sorted(d for d, _ in steps)
    assert all(t == len(EXE) for _, t in steps)


def test_download_remplace_un_ancien_telechargement(tmp_path):
    dest = tmp_path / "WTSoundboard-nouveau.exe"
    dest.write_bytes(b"MZ vieux")
    (tmp_path / "WTSoundboard-nouveau.exe.part").write_bytes(b"reste d'un plantage")
    assert updater.download(URL, dest, fetch=Fetch(EXE)) == dest
    assert dest.read_bytes() == EXE and names(tmp_path) == ["WTSoundboard-nouveau.exe"]


def test_download_par_le_reseau_simule(tmp_path, monkeypatch):
    monkeypatch.setattr(updater, "CHUNK", 777)
    resp = FakeResp(EXE)
    seen: list[tuple] = []

    def fake_open(url, timeout, accept="*/*"):
        seen.append((url, timeout))
        return resp

    monkeypatch.setattr(updater, "_open_url", fake_open)
    steps: list[tuple[int, int]] = []
    out = updater.download(URL, tmp_path, progress=lambda d, t: steps.append((d, t)),
                           expected_size=len(EXE),
                           expected_sha256=hashlib.sha256(EXE).hexdigest())
    assert out == tmp_path / "WTSoundboard-nouveau.exe" and out.read_bytes() == EXE
    assert seen == [(URL, 30)] and resp.closed
    assert steps[-1] == (len(EXE), len(EXE)) and len(steps) == -(-len(EXE) // 777)


def test_download_sans_content_length(tmp_path, monkeypatch):
    monkeypatch.setattr(updater, "_open_url", lambda *a, **k: FakeResp(EXE, length=None))
    steps: list[tuple[int, int]] = []
    out = updater.download(URL, tmp_path / "n.exe", progress=lambda d, t: steps.append((d, t)))
    assert out.read_bytes() == EXE and steps[-1] == (len(EXE), 0)
    monkeypatch.setattr(updater, "_open_url",
                        lambda *a, **k: FakeResp(EXE, length="pas un nombre"))  # type: ignore[arg-type]
    assert updater.download(URL, tmp_path / "n2.exe").read_bytes() == EXE


@pytest.mark.parametrize("error", [
    ConnectionResetError("coupé"),
    TimeoutError("trop long"),
    http.client.IncompleteRead(b"xx", 100),
    urllib.error.URLError("réseau perdu"),
])
def test_download_interrompu_ne_laisse_rien(tmp_path, monkeypatch, error):
    monkeypatch.setattr(updater, "CHUNK", 1000)
    monkeypatch.setattr(updater, "_open_url",
                        lambda *a, **k: FakeResp(EXE, fail_after=3000, error=error))
    with pytest.raises(updater.UpdateError) as caught:
        updater.download(URL, tmp_path / "WTSoundboard-nouveau.exe")
    assert "coupé" in str(caught.value) and "connexion" in str(caught.value)
    assert caught.value.__cause__ is error
    assert names(tmp_path) == []  # ni fichier final, ni fichier partiel


def test_download_interrompu_garde_l_ancien_fichier(tmp_path, monkeypatch):
    dest = tmp_path / "WTSoundboard-nouveau.exe"
    dest.write_bytes(b"MZ ancien fichier complet")
    monkeypatch.setattr(updater, "CHUNK", 1000)
    monkeypatch.setattr(updater, "_open_url", lambda *a, **k: FakeResp(EXE, fail_after=2000))
    with pytest.raises(updater.UpdateError):
        updater.download(URL, dest)
    assert dest.read_bytes() == b"MZ ancien fichier complet"
    assert names(tmp_path) == ["WTSoundboard-nouveau.exe"]


def test_download_tronque_sans_erreur_reseau(tmp_path, monkeypatch):
    # la connexion se ferme « proprement » mais il manque la moitié du fichier
    monkeypatch.setattr(updater, "_open_url",
                        lambda *a, **k: FakeResp(EXE[:5000], length=len(EXE)))
    with pytest.raises(updater.UpdateError, match="avant la fin"):
        updater.download(URL, tmp_path / "n.exe")
    assert names(tmp_path) == []
    # même chose sans Content-Length, mais avec la taille annoncée par check()
    monkeypatch.setattr(updater, "_open_url", lambda *a, **k: FakeResp(EXE[:5000], length=None))
    with pytest.raises(updater.UpdateError, match="avant la fin"):
        updater.download(URL, tmp_path / "n.exe", expected_size=len(EXE))
    assert names(tmp_path) == []


@pytest.mark.parametrize("error, mot", [
    (http_error(404), "pas encore en ligne"),
    (http_error(403), "trop de demandes"),
    (http_error(429), "trop de demandes"),
    (http_error(500), "500"),
    (urllib.error.URLError("hors ligne"), "connexion"),
    (RuntimeError("surprise"), "pas marché"),
])
def test_download_erreurs_de_fetch(tmp_path, error, mot):
    with pytest.raises(updater.UpdateError, match=mot):
        updater.download(URL, tmp_path / "n.exe", fetch=Fetch(error))
    assert names(tmp_path) == []


@pytest.mark.parametrize("data, mot", [
    (b"", "avant la fin"),
    (b"<html>Connecte-toi au wifi</html>", "n'est pas l'appli"),
    (b"M", "n'est pas l'appli"),
    ("du texte", "pas marché"),
    (None, "pas marché"),
])
def test_download_contenu_refuse(tmp_path, data, mot):
    with pytest.raises(updater.UpdateError, match=mot):
        updater.download(URL, tmp_path / "n.exe", fetch=Fetch(data))
    assert names(tmp_path) == []


def test_download_empreinte_et_taille(tmp_path):
    good = hashlib.sha256(EXE).hexdigest()
    with pytest.raises(updater.UpdateError, match="Relance la recherche de mise à jour"):
        updater.download(URL, tmp_path / "n.exe", fetch=Fetch(EXE), expected_sha256="0" * 64)
    with pytest.raises(updater.UpdateError, match="Relance la recherche de mise à jour"):
        updater.download(URL, tmp_path / "n.exe", fetch=Fetch(EXE), expected_size=len(EXE) + 1)
    assert names(tmp_path) == []
    out = updater.download(URL, tmp_path / "n.exe", fetch=Fetch(EXE),
                           expected_size=len(EXE), expected_sha256=f" {good.upper()} ")
    assert out.read_bytes() == EXE
    # valeurs « inconnues » sous d'autres formes : pas de vérification, pas d'erreur
    for size, sha in ((None, None), ("", ""), ("gros", ""), (-5, "")):
        out = updater.download(URL, tmp_path / "n.exe", fetch=Fetch(EXE),
                               expected_size=size, expected_sha256=sha)  # type: ignore[arg-type]
        assert out.read_bytes() == EXE


def test_download_version_changee_entre_check_et_download(tmp_path, monkeypatch):
    """Une publication plus récente est sortie : le fichier est complet mais n'est plus le même."""
    newer = EXE + b"plus recent"
    old_sha = hashlib.sha256(EXE).hexdigest()
    for kwargs in ({"expected_size": len(EXE), "expected_sha256": old_sha},
                   {"expected_size": len(EXE)}, {"expected_sha256": old_sha}):
        with pytest.raises(updater.UpdateError) as caught:
            updater.download(URL, tmp_path / "n.exe", fetch=Fetch(newer), **kwargs)
        assert "Relance la recherche de mise à jour" in str(caught.value)
        assert "connexion" not in str(caught.value)  # ce n'est pas la faute d'Internet
    # pareil par le réseau, avec ou sans taille annoncée par le serveur
    for length in (-1, None):
        monkeypatch.setattr(updater, "_open_url", lambda *a, **k: FakeResp(newer, length=length))
        with pytest.raises(updater.UpdateError) as caught:
            updater.download(URL, tmp_path / "n.exe", expected_size=len(EXE))
        assert "Relance la recherche de mise à jour" in str(caught.value)
        assert "connexion" not in str(caught.value)
    assert names(tmp_path) == []


def test_download_version_changee_dite_tout_de_suite(tmp_path, monkeypatch):
    """Le serveur annonce une autre taille que celle vue par check() : on ne télécharge rien."""
    newer = EXE + b"plus recent"
    resp = FakeResp(newer)
    monkeypatch.setattr(updater, "_open_url", lambda *a, **k: resp)
    steps: list[int] = []
    with pytest.raises(updater.UpdateError, match="Relance la recherche de mise à jour"):
        updater.download(URL, tmp_path / "n.exe", progress=lambda d, t: steps.append(d),
                         expected_size=len(EXE))
    assert resp.pos == 0 and steps == [] and resp.closed  # pas un octet lu pour rien
    assert names(tmp_path) == []
    # taille annoncée par le serveur = taille attendue, mais la connexion tombe : coupure
    monkeypatch.setattr(updater, "_open_url",
                        lambda *a, **k: FakeResp(EXE[:500], length=len(EXE)))
    with pytest.raises(updater.UpdateError, match="avant la fin"):
        updater.download(URL, tmp_path / "n.exe", expected_size=len(EXE))
    # sans taille annoncée par le serveur : trop court = coupure, trop long = autre version
    monkeypatch.setattr(updater, "_open_url", lambda *a, **k: FakeResp(EXE[:500], length=None))
    with pytest.raises(updater.UpdateError, match="avant la fin"):
        updater.download(URL, tmp_path / "n.exe", expected_size=len(EXE))
    monkeypatch.setattr(updater, "_open_url", lambda *a, **k: FakeResp(newer, length=None))
    with pytest.raises(updater.UpdateError, match="Relance la recherche de mise à jour"):
        updater.download(URL, tmp_path / "n.exe", expected_size=len(EXE))
    assert names(tmp_path) == []


def _network_errors() -> list[BaseException]:
    import errno
    import socket
    import ssl
    return [
        OSError(errno.ENETDOWN, "Network is down"),
        OSError(errno.ENETUNREACH, "Network is unreachable"),
        OSError(errno.EHOSTUNREACH, "No route to host"),
        OSError(10051, "WinError 10051"),
        OSError(errno.ENOSPC, "No space left on device"),  # même ce code : il vient du réseau
        ssl.SSLError(1, "[SSL] record layer failure"),  # errno 1 = EPERM : piège à éviter
        ssl.SSLEOFError(8, "EOF occurred in violation of protocol"),
        socket.gaierror(-3, "Temporary failure in name resolution"),
        PermissionError(13, "pare-feu"),
    ]


@pytest.mark.parametrize("error", _network_errors(), ids=lambda e: f"{type(e).__name__}-{e.errno}")
def test_download_coupure_reseau_pas_annoncee_comme_un_probleme_de_disque(tmp_path, monkeypatch,
                                                                         error):
    monkeypatch.setattr(updater, "CHUNK", 1000)
    # pendant la lecture (chemin réseau réel de download)
    monkeypatch.setattr(updater, "_open_url",
                        lambda *a, **k: FakeResp(EXE, fail_after=3000, error=error))
    with pytest.raises(updater.UpdateError) as caught:
        updater.download(URL, tmp_path / "n.exe")
    assert "connexion Internet" in str(caught.value)
    assert "enregistrer" not in str(caught.value) and "dossier" not in str(caught.value)
    assert "place" not in str(caught.value)
    assert caught.value.__cause__ is error
    # à l'ouverture de la connexion
    def refuse(*_a, **_k):
        raise error

    monkeypatch.setattr(updater, "_open_url", refuse)
    with pytest.raises(updater.UpdateError, match="connexion Internet"):
        updater.download(URL, tmp_path / "n.exe")
    # et levée par un fetch injecté
    with pytest.raises(updater.UpdateError, match="connexion Internet"):
        updater.download(URL, tmp_path / "n.exe", fetch=Fetch(error))
    assert names(tmp_path) == []


def test_download_erreurs_de_disque_toujours_bien_expliquees(tmp_path, monkeypatch):
    import builtins
    import errno
    real_open = builtins.open

    class FullDisk:
        """Fichier qui s'ouvre mais ne peut plus rien écrire après 2000 octets."""

        def __init__(self, real):
            self.real, self.written = real, 0

        def write(self, data):
            if self.written + len(data) > 2000:
                raise OSError(errno.ENOSPC, "No space left on device")
            self.written += len(data)
            return self.real.write(data)

        def __getattr__(self, name):
            return getattr(self.real, name)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.real.close()
            return False

    def fake_open(file, mode="r", *a, **k):
        real = real_open(file, mode, *a, **k)
        return FullDisk(real) if str(file).endswith(".part") else real

    monkeypatch.setattr(updater, "CHUNK", 1000)
    monkeypatch.setattr(builtins, "open", fake_open)
    with pytest.raises(updater.UpdateError, match="plus assez de place") as caught:
        updater.download(URL, tmp_path / "n.exe", fetch=Fetch(EXE))
    assert isinstance(caught.value.__cause__, OSError)
    monkeypatch.undo()
    assert names(tmp_path) == []
    # dossier d'arrivée impossible à créer
    blocker = tmp_path / "fichier.txt"
    blocker.write_text("x", encoding="utf-8")
    with pytest.raises(updater.UpdateError, match="Impossible d'enregistrer"):
        updater.download(URL, blocker / "sous" / "n.exe", fetch=Fetch(EXE))
    # fsync qui échoue (clé USB retirée…)
    monkeypatch.setattr(os, "fsync", _refuse)
    with pytest.raises(updater.UpdateError, match="Impossible d'écrire dans le dossier"):
        updater.download(URL, tmp_path / "n.exe", fetch=Fetch(EXE))
    monkeypatch.undo()
    assert names(tmp_path) == ["fichier.txt"]


@pytest.mark.parametrize("dest", ["x" * 300 + ".exe", "a\0b.exe", None, 12])
def test_download_destination_invalide_donne_une_phrase(tmp_path, dest):
    if isinstance(dest, str) and "\0" not in dest:
        dest = tmp_path / dest
    fetch = Fetch(EXE)
    with pytest.raises(updater.UpdateError) as caught:
        updater.download(URL, dest, fetch=fetch)
    assert "ranger la nouvelle version" in str(caught.value) or "enregistrer" in str(caught.value)
    assert names(tmp_path) == []
    # le verrou n'est pas resté pris
    assert updater.download(URL, tmp_path / "ok.exe", fetch=Fetch(EXE)).read_bytes() == EXE


@pytest.mark.parametrize("base", ["y" * 300, "a\0b", None, 12])
def test_new_exe_path_ne_leve_que_update_error(tmp_path, base):
    if isinstance(base, str) and "\0" not in base:
        base = tmp_path / base
    try:
        out = updater.new_exe_path(base)
    except updater.UpdateError as exc:
        assert "ranger la nouvelle version" in str(exc)
    else:  # ou un chemin, que download refusera proprement
        assert out.name == "WTSoundboard-nouveau.exe"
        with pytest.raises(updater.UpdateError):
            updater.download(URL, out, fetch=Fetch(EXE))


def test_download_renommage_final_reessaye(tmp_path, monkeypatch):
    """Un antivirus tient le fichier tout juste écrit une fraction de seconde."""
    monkeypatch.setattr(updater, "REPLACE_WAIT", 0.0, raising=False)
    real_replace = Path.replace
    tries: list[int] = []

    def flaky(self, target):
        tries.append(1)
        if len(tries) < 3:
            raise PermissionError(13, "fichier utilisé par un autre programme")
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", flaky)
    out = updater.download(URL, tmp_path / "WTSoundboard-nouveau.exe", fetch=Fetch(EXE))
    assert out.read_bytes() == EXE and len(tries) == 3
    assert names(tmp_path) == ["WTSoundboard-nouveau.exe"]


def test_cleanup_supprime_les_restes_d_un_telechargement_tue(tmp_path, monkeypatch):
    assert updater.cleanup(tmp_path) == 0
    for name in ("WTSoundboard-nouveau.exe.part", "WTSoundboard-nouveau-2.exe.part"):
        (tmp_path / name).write_bytes(b"MZ moitie")
    keep = ["WTSoundboard-nouveau.exe", "WTSoundboard.exe", "autre.part", "config.json"]
    for name in keep:
        (tmp_path / name).write_bytes(b"x")
    (tmp_path / "sounds").mkdir()
    (tmp_path / "sounds" / "WTSoundboard-nouveau.exe.part").write_bytes(b"son du joueur ?")
    # pendant un téléchargement : on ne touche à rien
    assert updater._busy.acquire(blocking=False)
    try:
        assert updater.cleanup(tmp_path) == 0
        assert (tmp_path / "WTSoundboard-nouveau.exe.part").exists()
    finally:
        updater._busy.release()
    assert updater.cleanup(tmp_path) == 2
    assert names(tmp_path) == sorted(keep + ["sounds"])
    assert names(tmp_path / "sounds") == ["WTSoundboard-nouveau.exe.part"]  # pas de sous-dossier
    # ne lève jamais
    for bad in (None, 12, "a\0b", tmp_path / "absent", tmp_path / "config.json"):
        assert updater.cleanup(bad) == 0
    (tmp_path / "WTSoundboard-nouveau.exe.part").write_bytes(b"MZ")
    monkeypatch.setattr(Path, "unlink", _refuse)
    assert updater.cleanup(tmp_path) == 0
    monkeypatch.undo()
    assert updater.download(URL, tmp_path / "n.exe", fetch=Fetch(EXE)).exists()  # verrou rendu


def test_cleanup_efface_l_ancienne_version_apres_un_remplacement(tmp_path, monkeypatch):
    for name in ("WTSoundboard-ancien.exe", "WTSoundboard-ancien-2.exe", "WTSoundboard.exe",
                 "WTSoundboard-ancien.txt", "WTSoundboard-ancienne-copie.exe",
                 "WTSoundboard-nouveau.exe.verifie"):
        (tmp_path / name).write_bytes(b"MZ")
    monkeypatch.setattr(sys, "executable", str(tmp_path / "WTSoundboard.exe"))
    assert updater.cleanup(tmp_path) == 2
    assert names(tmp_path) == ["WTSoundboard-ancien.txt", "WTSoundboard-ancienne-copie.exe",
                               "WTSoundboard-nouveau.exe.verifie", "WTSoundboard.exe"]
    # le joueur a relancé l'ancienne version lui-même : on n'efface pas ce qui tourne
    (tmp_path / "WTSoundboard-ancien.exe").write_bytes(b"MZ")
    monkeypatch.setattr(sys, "executable", str(tmp_path / "WTSoundboard-ancien.exe"))
    assert updater.cleanup(tmp_path) == 0
    assert (tmp_path / "WTSoundboard-ancien.exe").exists()


# ================================================================== updater.start_swap

class FakePopen:
    """Faux ``subprocess.Popen`` : note la commande, peut refuser les premiers essais."""

    def __init__(self, refuse: int = 0):
        self.calls: list[dict] = []
        self.refuse = refuse

    def __call__(self, command, **kwargs):
        self.calls.append({"command": command, **kwargs})
        if len(self.calls) <= self.refuse:
            raise PermissionError(5, "Accès refusé")
        return types.SimpleNamespace(pid=1234)


def _two_exes(folder: Path) -> tuple[Path, Path]:
    folder.mkdir(parents=True, exist_ok=True)
    old, new = folder / "WTSoundboard.exe", folder / "WTSoundboard-nouveau.exe"
    old.write_bytes(b"MZ ancienne")
    new.write_bytes(b"MZ nouvelle")
    return old, new


def test_start_swap_prepare_le_relais(tmp_path, monkeypatch):
    monkeypatch.setattr(updater.tempfile, "gettempdir", lambda: str(tmp_path))
    old, new = _two_exes(tmp_path / "Clément & 100% (jeux) ^!")
    (old.parent / "WTSoundboard-ancien.exe").write_bytes(b"MZ reste d'avant")
    monkeypatch.setenv("_PYI_APPLICATION_HOME_DIR", r"C:\Temp\_MEI123")
    monkeypatch.setenv("_MEIPASS2", r"C:\Temp\_MEI123")
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path / "_MEI123"), raising=False)
    monkeypatch.setenv("TCL_LIBRARY", str(tmp_path / "_MEI123" / "tcl"))
    monkeypatch.setenv("PATH", os.pathsep.join([str(tmp_path / "_MEI123"), "/usr/bin"]))
    popen = FakePopen()
    script = updater.start_swap(new, running=old, wait_pids=[111, 222], popen=popen)
    assert len(popen.calls) == 1
    call = popen.calls[0]
    env = call["env"]
    assert env["WTSB_OLD"] == str(old) and env["WTSB_NEW"] == str(new)
    assert env["WTSB_BACKUP"] == str(old.parent / "WTSoundboard-ancien.exe")
    assert env["WTSB_PIDS"] == "111 222" and env["WTSB_ARGS"] == "--apres-mise-a-jour"
    assert env["WTSB_WAIT"] == "30" and env["WTSB_TRIES"] == "15"
    # la nouvelle version ne doit pas se croire le second programme de l'ancienne
    assert env["PYINSTALLER_RESET_ENVIRONMENT"] == "1"
    assert "_PYI_APPLICATION_HOME_DIR" not in env and "_MEIPASS2" not in env
    assert "TCL_LIBRARY" not in env and env["PATH"] == "/usr/bin"
    assert call["cwd"] == str(old.parent)
    assert call["creationflags"] & 0x08000000  # pas de fenêtre noire
    assert call["command"].endswith(f'/d /s /c ""{script}""')
    assert call["executable"].lower().endswith("cmd.exe")
    raw = script.read_bytes()
    raw.decode("ascii")  # aucun accent dans le script : les chemins passent à part
    assert b"DisableDelayedExpansion" in raw  # un « ! » dans un chemin reste un « ! »
    assert b"\r\n" in raw and raw.count(b"\n") == raw.count(b"\r\n")
    assert str(old.parent).encode("utf-8") not in raw
    assert not (old.parent / "WTSoundboard-ancien.exe").exists()  # reste d'avant enlevé
    assert old.read_bytes() == b"MZ ancienne" and new.read_bytes() == b"MZ nouvelle"


def test_start_swap_attend_ce_programme_et_son_lanceur(tmp_path, monkeypatch):
    monkeypatch.setattr(updater.tempfile, "gettempdir", lambda: str(tmp_path))
    old, new = _two_exes(tmp_path / "jeu")

    class Parent:
        pid = 4321

        def exe(self):
            return str(old)

    fake = types.ModuleType("psutil")
    fake.Process = lambda pid: Parent()  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "psutil", fake)
    popen = FakePopen()
    updater.start_swap(new, running=old, popen=popen)
    assert popen.calls[0]["env"]["WTSB_PIDS"] == f"{os.getpid()} 4321"
    Parent.exe = lambda self: r"C:\Windows\explorer.exe"  # lancé depuis l'Explorateur
    updater.start_swap(new, running=old, popen=popen)
    assert popen.calls[1]["env"]["WTSB_PIDS"] == str(os.getpid())


def test_start_swap_hors_du_job_si_possible(tmp_path, monkeypatch):
    monkeypatch.setattr(updater.tempfile, "gettempdir", lambda: str(tmp_path))
    old, new = _two_exes(tmp_path / "jeu")
    popen = FakePopen(refuse=1)  # sortir du « job » est refusé : on lance sans
    updater.start_swap(new, running=old, wait_pids=[], popen=popen)
    assert popen.calls[0]["creationflags"] & 0x01000000
    assert not popen.calls[1]["creationflags"] & 0x01000000


def test_start_swap_refuse_proprement(tmp_path, monkeypatch):
    monkeypatch.setattr(updater.tempfile, "gettempdir", lambda: str(tmp_path / "temp"))
    (tmp_path / "temp").mkdir()
    old, new = _two_exes(tmp_path / "jeu")
    other = tmp_path / "ailleurs" / "WTSoundboard-nouveau.exe"
    other.parent.mkdir()
    other.write_bytes(b"MZ")
    not_exe = old.parent / "pas-un-exe.exe"
    not_exe.write_bytes(b"<html>")
    cases = [(other, old), (new, None), (old, old), (not_exe, old), (tmp_path / "absent.exe", old),
             (new, tmp_path / "absent.exe"), (None, old)]
    monkeypatch.setattr(sys, "executable", "")
    for candidate, running in cases:
        popen = FakePopen()
        with pytest.raises(updater.UpdateError) as caught:
            updater.start_swap(candidate, running=running, popen=popen)  # type: ignore[arg-type]
        assert "Ferme-la, puis lance" in str(caught.value) and popen.calls == []
    popen = FakePopen(refuse=2)  # Windows refuse de lancer le script
    with pytest.raises(updater.UpdateError, match="« WTSoundboard-nouveau.exe »"):
        updater.start_swap(new, running=old, wait_pids=[], popen=popen)
    assert names(tmp_path / "temp") == []  # script effacé
    assert names(old.parent) == ["WTSoundboard-nouveau.exe", "WTSoundboard.exe", "pas-un-exe.exe"]


def test_can_swap_seulement_pour_l_exe_windows(monkeypatch):
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    assert updater.can_swap() is False
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert updater.can_swap() is (sys.platform == "win32")


@pytest.mark.skipif(sys.platform != "win32", reason="script cmd de Windows")
def test_start_swap_vrai_relais_sous_windows(tmp_path, monkeypatch):
    """Vrai cmd.exe : attend la fin du programme donné, échange les fichiers, relance."""
    psutil = pytest.importorskip("psutil")
    ping = Path(os.environ["SystemRoot"]) / "System32" / "PING.EXE"
    folder = tmp_path / "Clément & 100% (jeux) ^!"  # rien n'y est interprété par cmd
    folder.mkdir()
    old, new = folder / "WTSoundboard.exe", folder / "WTSoundboard-nouveau.exe"
    import shutil
    shutil.copyfile(ping, old)
    shutil.copyfile(ping, new)
    old_id, new_id = os.stat(old).st_ino, os.stat(new).st_ino
    sleeper = subprocess.Popen([PY, "-c", "import time; time.sleep(4)"])
    started = time.monotonic()
    script = updater.start_swap(new, running=old, wait_pids=[sleeper.pid],
                                args=["-n", "8", "127.0.0.1"])
    backup = folder / "WTSoundboard-ancien.exe"
    try:
        while not backup.exists() and time.monotonic() - started < 40:
            time.sleep(0.05)
        swapped_at = time.monotonic() - started
        assert sleeper.poll() is not None, "renommé avant la fin du programme attendu"
        assert 3.5 <= swapped_at < 40
        deadline = time.monotonic() + 20
        relaunched = []
        while not relaunched and time.monotonic() < deadline:
            relaunched = [p for p in psutil.process_iter(["exe", "cmdline"])
                          if (p.info["exe"] or "").lower() == str(old).lower()]
            time.sleep(0.1)
        assert relaunched and relaunched[0].info["cmdline"][1:] == ["-n", "8", "127.0.0.1"]
        assert os.stat(old).st_ino == new_id and os.stat(backup).st_ino == old_id
        assert not new.exists()
        deadline = time.monotonic() + 10
        while script.exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        assert not script.exists()  # le script s'efface tout seul
    finally:
        sleeper.wait(10)
        for proc in psutil.process_iter(["exe"]):
            if (proc.info["exe"] or "").lower().startswith(str(folder).lower()):
                proc.kill()


@pytest.mark.skipif(sys.platform != "win32", reason="script cmd de Windows")
def test_start_swap_remet_l_ancienne_si_la_nouvelle_ne_peut_pas_prendre_sa_place(tmp_path,
                                                                                monkeypatch):
    psutil = pytest.importorskip("psutil")
    ping = Path(os.environ["SystemRoot"]) / "System32" / "PING.EXE"
    old, new = tmp_path / "WTSoundboard.exe", tmp_path / "WTSoundboard-nouveau.exe"
    import shutil
    shutil.copyfile(ping, old)
    shutil.copyfile(ping, new)
    old_id = os.stat(old).st_ino
    monkeypatch.setattr(updater, "SWAP_RENAME_TRIES", 3)
    held = open(new, "rb")  # Python n'autorise pas le renommage d'un fichier ouvert
    try:
        script = updater.start_swap(new, running=old, wait_pids=[],
                                    args=["-n", "8", "127.0.0.1"])
        deadline = time.monotonic() + 30
        while script.exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        assert not script.exists()  # le script est allé au bout
        # l'ancienne est remise à sa place et relancée sans les arguments de la nouvelle
        # (PING sans arguments s'arrête aussitôt : on ne peut pas le voir tourner ici)
        assert os.stat(old).st_ino == old_id and new.exists()
        assert not (tmp_path / "WTSoundboard-ancien.exe").exists()
        assert not [p for p in psutil.process_iter(["exe", "cmdline"])
                    if "-n" in (p.info["cmdline"] or [])
                    and (p.info["exe"] or "").lower() == str(old).lower()]
    finally:
        held.close()
        for proc in psutil.process_iter(["exe"]):
            if (proc.info["exe"] or "").lower().startswith(str(tmp_path).lower()):
                proc.kill()


@pytest.mark.parametrize("url", [
    "http://github.com/a/b/releases/latest/download/WTSoundboard.exe",
    "https://exemple.invalid/WTSoundboard.exe",
    "https://github.com.exemple.invalid/a/b/WTSoundboard.exe",
    "https://exemple.invalid/@github.com/x.exe",
    "ftp://github.com/x.exe", "file:///C:/x.exe", "", "github.com/a/b", None,
    # GitHub, mais pas le dépôt de l'appli : le dépôt d'un copain ne fournit jamais l'exe
    "https://github.com/copain-sympa/sons-de-ouf/releases/latest/download/WTSoundboard.exe",
    "https://github.com/lenoobduweb38260-collab/soundboard-pirate/releases/latest/download/x.exe",
    "https://github.com/lenoobduweb38260-collab/soundboard/../../pirate/x/releases/a.exe",
    "https://github.com/lenoobduweb38260-collab/soundboard/%2e%2e/%2e%2e/pirate/releases/a.exe",
    "https://github.com/lenoobduweb38260-collab/soundboard/archive/main.zip",
    "https://a:b@github.com/lenoobduweb38260-collab/soundboard/releases/latest/download/x.exe",
    "https://github.com:8443/lenoobduweb38260-collab/soundboard/releases/latest/download/x.exe",
    # adresse mal formée : refusée avec la phrase, pas une erreur technique
    "https://github.com:99999/lenoobduweb38260-collab/soundboard/releases/latest/download/x.exe",
    "https://github.com:abc/lenoobduweb38260-collab/soundboard/releases/latest/download/x.exe",
    "https://[github.com/lenoobduweb38260-collab/soundboard/releases/latest/download/x.exe",
    "https://github.com/lenoobduweb38260-collab/soundboard/releases/..",
    "https://github.com/lenoobduweb38260-collab/soundboard/releases/%2e%2e",
])
def test_download_adresse_refusee(tmp_path, url):
    fetch = Fetch(EXE)
    with pytest.raises(updater.UpdateError, match="refusée"):
        updater.download(url, tmp_path / "n.exe", fetch=fetch)
    assert fetch.urls == [] and names(tmp_path) == []


def test_download_ne_remplace_jamais_l_exe_en_cours(tmp_path, monkeypatch):
    running = tmp_path / "WTSoundboard.exe"
    running.write_bytes(b"MZ exe en cours")
    monkeypatch.setattr(sys, "executable", str(running))
    out = updater.download(URL, running, fetch=Fetch(EXE))
    assert out == tmp_path / "WTSoundboard-nouveau.exe" and out.read_bytes() == EXE
    assert running.read_bytes() == b"MZ exe en cours"
    assert updater.new_exe_path(tmp_path) == tmp_path / "WTSoundboard-nouveau.exe"


def test_download_quand_l_exe_en_cours_est_deja_le_nouveau(tmp_path, monkeypatch):
    running = tmp_path / "WTSoundboard-nouveau.exe"
    running.write_bytes(b"MZ exe en cours")
    monkeypatch.setattr(sys, "executable", str(running))
    assert updater.new_exe_path(tmp_path) == tmp_path / "WTSoundboard-nouveau-2.exe"
    for dest in (running, tmp_path):  # chemin exact ou dossier : même résultat
        out = updater.download(URL, dest, fetch=Fetch(EXE))
        assert out == tmp_path / "WTSoundboard-nouveau-2.exe" and out.read_bytes() == EXE
        assert running.read_bytes() == b"MZ exe en cours"


def test_download_cree_le_dossier(tmp_path):
    out = updater.download(URL, tmp_path / "nouveau dossier é" / "WTSoundboard-nouveau.exe",
                           fetch=Fetch(EXE))
    assert out.read_bytes() == EXE


def test_download_annule(tmp_path, monkeypatch):
    monkeypatch.setattr(updater, "CHUNK", 1000)
    steps: list[int] = []

    def progress(done: int, total: int) -> bool:
        steps.append(done)
        return done < 3000

    with pytest.raises(updater.UpdateError, match="annulé"):
        updater.download(URL, tmp_path / "n.exe", progress=progress, fetch=Fetch(EXE))
    assert steps == [1000, 2000, 3000] and names(tmp_path) == []


def test_download_erreur_dans_progress_sans_effet(tmp_path, quiet, monkeypatch):
    monkeypatch.setattr(updater, "CHUNK", 1000)
    logsetup.setup(tmp_path / "journal")

    def progress(done: int, total: int) -> None:
        raise RuntimeError("fenêtre fermée")

    out = updater.download(URL, tmp_path / "n.exe", progress=progress, fetch=Fetch(EXE))
    assert out.read_bytes() == EXE
    # mauvaise forme de fonction (un seul argument, comme dans sync.py) : pareil
    out = updater.download(URL, tmp_path / "n2.exe", progress=lambda msg: None,  # type: ignore[arg-type,misc]
                           fetch=Fetch(EXE))
    assert out.read_bytes() == EXE
    shown = logsetup.tail()  # noté au journal, une seule fois par téléchargement
    assert shown.count("Erreur dans l'affichage de l'avancement") == 2
    assert "RuntimeError: fenêtre fermée" in shown and "TypeError" in shown


def test_download_un_seul_a_la_fois(tmp_path):
    assert updater._busy.acquire(blocking=False)
    try:
        with pytest.raises(updater.UpdateError, match="déjà en cours"):
            updater.download(URL, tmp_path / "n.exe", fetch=Fetch(EXE))
    finally:
        updater._busy.release()
    assert names(tmp_path) == []
    with pytest.raises(updater.UpdateError):  # un échec libère bien le verrou
        updater.download(URL, tmp_path / "n.exe", fetch=Fetch(b"pas un exe"))
    assert updater.download(URL, tmp_path / "n.exe", fetch=Fetch(EXE)).read_bytes() == EXE


def test_download_ecriture_impossible(tmp_path, monkeypatch):
    dest = tmp_path / "WTSoundboard-nouveau.exe"
    dest.write_bytes(b"MZ ancien")

    def refuse(self, target):
        raise PermissionError(13, "fichier utilisé")

    monkeypatch.setattr(updater, "REPLACE_WAIT", 0.0, raising=False)
    monkeypatch.setattr(Path, "replace", refuse)
    with pytest.raises(updater.UpdateError) as caught:
        updater.download(URL, dest, fetch=Fetch(EXE))
    # le fichier est fini mais tenu (antivirus) : ce n'est ni le dossier, ni une autre fenêtre
    assert "antivirus" in str(caught.value) and "réessaie" in str(caught.value)
    assert "dossier" not in str(caught.value) and "fenêtre" not in str(caught.value)
    monkeypatch.undo()
    # sans empreinte connue on ne pourrait pas le revérifier : il n'est pas gardé
    assert dest.read_bytes() == b"MZ ancien" and names(tmp_path) == ["WTSoundboard-nouveau.exe"]


def test_download_renommage_reessaye_une_quinzaine_de_secondes(tmp_path, monkeypatch):
    """Un antivirus peut tenir un exe neuf plusieurs secondes : ~15 s d'essais, pas 1 s."""
    waits: list[float] = []
    monkeypatch.setattr(updater.time, "sleep", waits.append)
    monkeypatch.setattr(Path, "replace", _refuse)
    with pytest.raises(updater.UpdateError, match="antivirus"):
        updater.download(URL, tmp_path / "WTSoundboard-nouveau.exe", fetch=Fetch(EXE))
    assert len(waits) == updater.REPLACE_TRIES - 1
    assert waits[:4] == [0.25, 0.5, 1.0, 2.0] and max(waits) == 2.0
    assert 12 <= sum(waits) <= 16


def test_download_fichier_tenu_garde_et_reutilise_sans_retelecharger(tmp_path, monkeypatch):
    dest = tmp_path / "WTSoundboard-nouveau.exe"
    good = hashlib.sha256(EXE).hexdigest()
    monkeypatch.setattr(updater, "REPLACE_WAIT", 0.0)
    real_replace = Path.replace

    def held(self, target):  # le nouvel exe est tenu ; le mettre de côté marche encore
        if Path(target) == dest:
            raise PermissionError(32, "utilisé par un autre processus")
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", held)
    with pytest.raises(updater.UpdateError) as caught:
        updater.download(URL, dest, fetch=Fetch(EXE), expected_size=len(EXE),
                         expected_sha256=good)
    assert "antivirus" in str(caught.value) and "ne sera pas retéléchargée" in str(caught.value)
    assert names(tmp_path) == ["WTSoundboard-nouveau.exe.verifie"]
    # un redémarrage de l'appli ne l'efface pas (cleanup ne touche qu'aux .part)
    assert updater.cleanup(tmp_path) == 0
    assert names(tmp_path) == ["WTSoundboard-nouveau.exe.verifie"]
    # toujours tenu au clic suivant : même phrase, il reste là
    with pytest.raises(updater.UpdateError, match="ne sera pas retéléchargée"):
        updater.download(URL, dest, fetch=Fetch(EXE), expected_size=len(EXE),
                         expected_sha256=good)
    assert names(tmp_path) == ["WTSoundboard-nouveau.exe.verifie"]
    monkeypatch.setattr(Path, "replace", real_replace)  # l'antivirus a fini
    offline = Fetch(urllib.error.URLError("hors ligne"))
    out = updater.download(URL, dest, fetch=offline, expected_size=len(EXE),
                           expected_sha256=good)
    assert out == dest and dest.read_bytes() == EXE and offline.urls == []  # rien retéléchargé
    assert names(tmp_path) == ["WTSoundboard-nouveau.exe"]
    # et s'il est déjà là, entier et vérifié : pas retéléchargé non plus
    assert updater.download(URL, dest, fetch=offline, expected_sha256=good) == dest
    assert offline.urls == []


def test_download_fichier_tenu_meme_pour_le_mettre_de_cote(tmp_path, monkeypatch):
    """Tenu au point de ne pas pouvoir être renommé du tout : il reste en .part, réutilisé."""
    dest = tmp_path / "WTSoundboard-nouveau.exe"
    good = hashlib.sha256(EXE).hexdigest()
    monkeypatch.setattr(updater, "REPLACE_WAIT", 0.0)
    monkeypatch.setattr(Path, "replace", _refuse)
    with pytest.raises(updater.UpdateError, match="ne sera pas retéléchargée"):
        updater.download(URL, dest, fetch=Fetch(EXE), expected_sha256=good)
    assert names(tmp_path) == ["WTSoundboard-nouveau.exe.part"]
    monkeypatch.undo()
    offline = Fetch(urllib.error.URLError("hors ligne"))
    assert updater.download(URL, dest, fetch=offline, expected_sha256=good).read_bytes() == EXE
    assert offline.urls == [] and names(tmp_path) == ["WTSoundboard-nouveau.exe"]


def test_download_fichier_garde_d_une_autre_version_jete(tmp_path):
    dest = tmp_path / "WTSoundboard-nouveau.exe"
    (tmp_path / "WTSoundboard-nouveau.exe.verifie").write_bytes(b"MZ autre version")
    dest.write_bytes(b"MZ ancienne mise a jour")
    fetch = Fetch(EXE)
    out = updater.download(URL, dest, fetch=fetch, expected_sha256=hashlib.sha256(EXE).hexdigest())
    assert out.read_bytes() == EXE and fetch.urls == [URL]  # téléchargé pour de vrai
    assert names(tmp_path) == ["WTSoundboard-nouveau.exe"]


def test_download_dossier_protege_dit_ou_mettre_l_appli(tmp_path, monkeypatch):
    import builtins
    real_open = builtins.open

    def fake_open(file, mode="r", *a, **k):
        if str(file).endswith(".part"):
            raise PermissionError(13, "Accès refusé")
        return real_open(file, mode, *a, **k)

    monkeypatch.setattr(builtins, "open", fake_open)
    with pytest.raises(updater.UpdateError) as caught:
        updater.download(URL, tmp_path / "n.exe", fetch=Fetch(EXE))
    assert "Impossible d'écrire dans le dossier" in str(caught.value)
    assert "Bureau" in str(caught.value) and "antivirus" not in str(caught.value)


def test_download_disque_plein(tmp_path, monkeypatch):
    import builtins
    import errno
    real_open = builtins.open

    def fake_open(file, mode="r", *a, **k):
        if str(file).endswith(".part"):
            raise OSError(errno.ENOSPC, "No space left on device")
        return real_open(file, mode, *a, **k)

    monkeypatch.setattr(builtins, "open", fake_open)
    with pytest.raises(updater.UpdateError, match="plus assez de place"):
        updater.download(URL, tmp_path / "n.exe", fetch=Fetch(EXE))
    monkeypatch.undo()
    assert names(tmp_path) == []


@pytest.fixture
def local_server(monkeypatch):
    """Vrai petit serveur HTTP local : ``_open_url`` y est détourné (vrai urllib, vraies prises)."""
    import http.server

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Length", str(len(EXE)))
            self.end_headers()
            if self.path == "/complet":
                self.wfile.write(EXE)
            else:  # /coupe : la connexion tombe au milieu du fichier
                self.wfile.write(EXE[:4000])
                self.wfile.flush()
                self.connection.close()

        def log_message(self, *_a):
            pass

    try:
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    except OSError as exc:
        pytest.skip(f"impossible d'ouvrir un serveur local : {exc}")
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05},
                              daemon=True)
    thread.start()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # sans proxy
    route = {"path": "/complet"}
    seen: list[str] = []

    def fake_open(url, timeout, accept="*/*"):
        seen.append(url)
        port = server.server_address[1]
        return opener.open(f"http://127.0.0.1:{port}{route['path']}", timeout=timeout)

    monkeypatch.setattr(updater, "_open_url", fake_open)
    yield route
    server.shutdown()
    server.server_close()
    thread.join(5)


def test_download_vraie_connexion_complete(tmp_path, local_server, monkeypatch):
    monkeypatch.setattr(updater, "CHUNK", 1024)
    out = updater.download(URL, tmp_path / "WTSoundboard-nouveau.exe",
                           expected_sha256=hashlib.sha256(EXE).hexdigest())
    assert out.read_bytes() == EXE and names(tmp_path) == ["WTSoundboard-nouveau.exe"]


def test_download_vraie_connexion_coupee(tmp_path, local_server, monkeypatch):
    monkeypatch.setattr(updater, "CHUNK", 1024)
    local_server["path"] = "/coupe"
    dest = tmp_path / "WTSoundboard-nouveau.exe"
    with pytest.raises(updater.UpdateError) as caught:
        updater.download(URL, dest)
    assert "réessaie" in str(caught.value)
    assert names(tmp_path) == []  # rien de partiel sur le disque
    local_server["path"] = "/complet"  # et on peut recommencer tout de suite
    assert updater.download(URL, dest).read_bytes() == EXE


def test_download_echec_ecrit_dans_le_journal(tmp_path, quiet):
    logsetup.setup(tmp_path / "journal")
    with pytest.raises(updater.UpdateError):
        updater.download(URL, tmp_path / "n.exe", fetch=Fetch(http_error(404)))
    assert updater.check(REPO, fetch=Fetch(http_error(403, "rate limit exceeded"))) is None
    shown = logsetup.tail()
    assert "Téléchargement de la mise à jour raté" in shown
    assert "Vérification de mise à jour impossible" in shown and "403" in shown


# ================================================================== textes

def test_textes_pour_l_interface(tmp_path):
    assert updater.progress_text(12_300_000, 45_000_000) == "12,3 Mo sur 45,0 Mo (27 %)"
    assert updater.progress_text(5_000_000) == "5,0 Mo"
    assert updater.progress_text(50, 40) == "0,0 Mo sur 0,0 Mo (100 %)"
    hint = updater.install_hint(tmp_path / "WTSoundboard-nouveau.exe")
    assert "WTSoundboard-nouveau.exe" in hint and str(tmp_path) not in hint
    # un exe « un seul fichier » renommé pendant qu'il tourne s'arrête net : on le dit
    assert "Ferme toujours l'appli avant de renommer ou de déplacer le fichier" in hint
    assert "Ferme l'appli, puis lance ce nouveau fichier" in hint
    assert "redémarre" in updater.SWAP_QUESTION and "gardés" in updater.SWAP_QUESTION
    assert updater.download_url("a/b") == "https://github.com/a/b/releases/latest/download/WTSoundboard.exe"


# ---------------------------------------------------------------- outils de la CI
def _load_tool(name: str):
    import importlib.util

    path = Path(__file__).resolve().parent.parent / "tools" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"tool_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_write_build_info_gives_the_exe_its_version(tmp_path, monkeypatch):
    tool = _load_tool("write_build_info")
    target = tmp_path / "_build.py"
    monkeypatch.setattr(tool, "TARGET", target)
    assert tool.main(["pas-un-sha"]) == 2 and not target.exists()
    sha = "0123456789ABCDEF0123456789abcdef01234567"
    assert tool.main([sha]) == 0
    namespace: dict = {}
    exec(target.read_text("utf-8"), namespace)  # noqa: S102 - fichier qu'on vient d'écrire
    assert namespace["BUILD_SHA"] == sha.lower()
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", namespace["BUILD_DATE"])


def test_run_tests_runs_each_file_alone_and_reports(tmp_path):
    tool = _load_tool("run_tests")
    good, bad = tmp_path / "test_bon.py", tmp_path / "test_mauvais.py"
    good.write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    bad.write_text("def test_ko():\n    assert False\n", encoding="utf-8")
    assert tool.main([str(good)]) == 0
    assert tool.main([str(good), str(bad), "--", "-p", "no:cacheprovider"]) == 1


def test_whole_suite_runs_one_file_per_program(tmp_path):
    import shutil

    suite = tmp_path / "tests"
    suite.mkdir()
    shutil.copy(Path(__file__).resolve().parent / "conftest.py", suite / "conftest.py")
    (suite / "test_a.py").write_text(
        "import os\ndef test_a():\n    assert os.environ.get('WT_TESTS_CHILD') == '1'\n",
        encoding="utf-8")
    (suite / "test_b.py").write_text("def test_b():\n    assert False\n", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith("WT_TESTS_")}
    run = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"],
                         cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120)
    assert run.returncode == 1, run.stdout
    assert "=== test_a.py" in run.stdout and "=== test_b.py" in run.stdout
    assert "ÉCHEC" in run.stdout and "test_b.py (code 1)" in run.stdout
    (suite / "test_b.py").write_text("def test_b():\n    assert True\n", encoding="utf-8")
    run = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"],
                         cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120)
    assert run.returncode == 0 and "TOUT PASSE : 2 fichiers" in run.stdout, run.stdout
    # l'ancien fonctionnement reste possible (pour chercher la cause du plantage de Tk)
    run = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests"],
                         cwd=tmp_path, env=dict(env, WT_TESTS_ONE_PROCESS="1"),
                         capture_output=True, text=True, timeout=120)
    assert "=== test_a.py" not in run.stdout and run.returncode == 1  # (test_a veut être un enfant)
