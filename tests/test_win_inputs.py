"""Essais avec de VRAIES touches Windows (SendInput / GetAsyncKeyState) : noms des touches sur un
clavier AZERTY, touche pour parler (pavé numérique, joueur qui parle déjà, sons qui se chevauchent,
son long coupé, deux dispositions de clavier, appli tuée), écoute relancée. Sautés hors Windows.

Les essais qui changent la disposition du clavier (LoadKeyboardLayout) tournent dans un programme
à part : ce réglage vaut pour tout le programme et gênerait les autres essais.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time

import pytest

if __name__ == "__main__":  # programme à part (voir plus bas) : le dépôt doit être trouvable
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="vraies touches Windows")

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    ULONG_PTR = ctypes.c_size_t

    class KEYBDINPUT(ctypes.Structure):
        _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                    ("dwExtraInfo", ULONG_PTR)]

    class _U(ctypes.Union):
        _fields_ = [("ki", KEYBDINPUT), ("pad", ctypes.c_byte * 32)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("u", _U)]

    user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
    user32.LoadKeyboardLayoutW.restype = ctypes.c_void_p
    user32.GetKeyboardLayout.restype = ctypes.c_void_p
    user32.MapVirtualKeyExW.argtypes = (wintypes.UINT, wintypes.UINT, ctypes.c_void_p)
    user32.MapVirtualKeyExW.restype = wintypes.UINT
    user32.GetAsyncKeyState.argtypes = (ctypes.c_int,)
    user32.GetAsyncKeyState.restype = ctypes.c_short

VK_V, SCAN_V = 0x56, 0x2F
VK_B, SCAN_B = 0x42, 0x30
VK_NUM5 = 0x65
VK_F23 = 0x86
KLF_ACTIVATE, KLF_SETFORPROCESS = 0x1, 0x100


def key(vk, scan=0, up=False):
    i = INPUT(type=1)
    i.u.ki = KEYBDINPUT(vk, scan, 2 if up else 0, 0, 0)
    user32.SendInput(1, ctypes.byref(i), ctypes.sizeof(INPUT))


def down(vk) -> bool:
    return bool(user32.GetAsyncKeyState(vk) & 0x8000)


def wait_until(cond, timeout=3.0) -> bool:
    end = time.monotonic() + timeout
    while not cond() and time.monotonic() < end:
        time.sleep(0.02)
    return cond()


def run_child(mode: str, *args: str, timeout: float = 60) -> dict:
    done = subprocess.run([sys.executable, os.path.abspath(__file__), "--child", mode, *args],
                          capture_output=True, text=True, timeout=timeout,
                          cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    lines = [line for line in done.stdout.splitlines() if line.startswith("RESULT ")]
    assert done.returncode == 0 and lines, done.stdout + done.stderr
    return json.loads(lines[-1][7:])


@pytest.fixture
def clean_keys():
    """Aucune touche laissée enfoncée pour la suite, quoi qu'il arrive."""
    yield
    for vk, scan in ((VK_V, SCAN_V), (VK_B, SCAN_B), (VK_NUM5, 0x4C), (0x31, 0x02)):
        if down(vk):
            key(vk, scan, up=True)


# ------------------------------------------------------------------ noms des touches
def test_azerty_names_ignore_shift_and_ctrl():
    """ENTREES-7 : Maj+& donnait « 1 », Ctrl+& « vk49 », Ctrl+A un caractère invisible."""
    got = run_child("azerty_names")
    assert got["&"] == ["&"]
    assert got["Maj+&"] == ["&"]
    assert got["Ctrl+&"] == ["&"]
    assert got["Ctrl+A"] == ["a"]
    assert got["Maj+A"] == ["a"]
    assert got["F8"] == ["f8"]
    assert got["pavé 5"] == ["num5"]
    assert got["Maj+& deux fois, Maj lâchée avant &"] == ["&", "&"]


def _child_azerty_names() -> dict:
    from wt_soundboard import inputs
    hkl = user32.LoadKeyboardLayoutW("0000040C", KLF_ACTIVATE | KLF_SETFORPROCESS)
    vk_amp = user32.MapVirtualKeyExW(0x02, 1, hkl)  # scan 0x02 : « & » sur AZERTY
    vk_a = user32.MapVirtualKeyExW(0x10, 1, hkl)  # scan 0x10 : « a » sur AZERTY
    seen: list[str] = []
    im = inputs.InputManager()
    im.configure({}, "", None)
    im._dispatch = lambda name, chord=False: seen.append(name)
    im.start()
    time.sleep(0.8)
    out = {}
    mods = {"shift", "shift_r", "ctrl", "ctrl_l", "ctrl_r"}

    def names(label, presses):
        before = len(seen)
        for vk, scan in presses:
            key(vk, scan)
        time.sleep(0.03)
        for vk, scan in reversed(presses):
            key(vk, scan, up=True)
        time.sleep(0.15)
        out[label] = [n for n in seen[before:] if n not in mods]

    shift, ctrl = (0x10, 0x2A), (0xA2, 0x1D)
    names("&", [(vk_amp, 0x02)])
    names("Maj+&", [shift, (vk_amp, 0x02)])
    names("Ctrl+&", [ctrl, (vk_amp, 0x02)])
    names("Ctrl+A", [ctrl, (vk_a, 0x10)])
    names("Maj+A", [shift, (vk_a, 0x10)])
    names("F8", [(0x77, 0x42)])
    names("pavé 5", [(VK_NUM5, 0x4C)])
    before = len(seen)
    key(*shift); key(vk_amp, 0x02); key(*shift, up=True); key(vk_amp, 0x02, up=True)
    time.sleep(0.2)
    key(*shift); key(vk_amp, 0x02); key(vk_amp, 0x02, up=True); key(*shift, up=True)
    time.sleep(0.2)
    out["Maj+& deux fois, Maj lâchée avant &"] = [n for n in seen[before:] if n not in mods]
    im.stop()
    return out


def test_simulated_keys_do_not_count_as_held_by_the_player(clean_keys):
    """ENTREES-2 : l'écoute reçoit bien le drapeau « simulé » de Windows ; l'appui que l'appli
    envoie elle-même pour la touche pour parler n'est donc pas pris pour le doigt du joueur."""
    from wt_soundboard import inputs
    seen: list[str] = []
    im = inputs.InputManager()
    im.configure({}, "", None)
    im._dispatch = lambda name, chord=False: seen.append(name)
    im.start()
    try:
        time.sleep(0.8)
        key(VK_V, SCAN_V)
        assert wait_until(lambda: "v" in seen)
        assert not inputs.player_holds("v")
        key(VK_V, SCAN_V, up=True)
    finally:
        im.stop()


def test_a_stopped_listener_is_restarted(clean_keys):
    """ENTREES-11 : l'écoute arrêtée est vue et relancée ; les raccourcis remarchent."""
    from wt_soundboard import inputs
    calls: list[str] = []
    im = inputs.InputManager()
    im.configure({"f23": lambda: calls.append("f23")}, "", None)
    im.start()
    try:
        time.sleep(0.8)
        assert im.alive()
        im._kb.stop()  # comme un fil d'écoute mort
        assert wait_until(lambda: not im.alive())
        assert im.revive() and wait_until(im.alive)
        time.sleep(0.5)
        key(VK_F23)
        key(VK_F23, up=True)
        assert wait_until(lambda: calls == ["f23"])
    finally:
        im.stop()


# ------------------------------------------------------------------ touche pour parler
def test_push_to_talk_number_pad(clean_keys):
    """ENTREES-6 : « Pavé 5 » n'était jamais appuyée."""
    from wt_soundboard.inputs import PushToTalk
    ptt = PushToTalk()
    ptt.hold("num5", 0.4)
    time.sleep(0.15)
    assert down(VK_NUM5) and ptt.held
    assert wait_until(lambda: not down(VK_NUM5) and not ptt.held)


def test_push_to_talk_leaves_the_key_of_a_player_who_talks(clean_keys):
    """ENTREES-2 : le joueur tient V (il parle) quand un son part ; à la fin du son, l'appli
    levait V pour Windows et lui coupait la voix."""
    from wt_soundboard.inputs import PushToTalk
    ptt = PushToTalk()
    key(VK_V, SCAN_V)  # le « joueur »
    time.sleep(0.1)
    assert down(VK_V)
    ptt.hold("v", 0.3)
    time.sleep(0.6)
    assert not ptt.held
    assert down(VK_V)  # Windows la voit toujours tenue
    key(VK_V, SCAN_V, up=True)
    assert wait_until(lambda: not down(VK_V))
    # personne ne la tient : appuyée pendant le son, relâchée à la fin
    ptt.hold("v", 0.3)
    time.sleep(0.1)
    assert down(VK_V)
    assert wait_until(lambda: not down(VK_V))


def test_push_to_talk_takes_over_when_the_player_stops_talking(clean_keys):
    """Le joueur tenait V au 1er son puis l'a lâchée : le son suivant (pendant le 1er) appuie V,
    et V est relâchée à la fin du son le plus long."""
    from wt_soundboard.inputs import PushToTalk
    ptt = PushToTalk()
    key(VK_V, SCAN_V)  # le « joueur » parle
    time.sleep(0.1)
    ptt.hold("v", 1.2)
    key(VK_V, SCAN_V, up=True)  # il a fini
    assert wait_until(lambda: not down(VK_V))
    ptt.hold("v", 0.2)  # un 2e son, plus court
    time.sleep(0.1)
    assert down(VK_V) and ptt.held
    time.sleep(0.4)
    assert down(VK_V)  # gardée jusqu'à la fin du 1er son
    assert wait_until(lambda: not down(VK_V) and not ptt.held, timeout=3)


def test_push_to_talk_overlapping_sounds(clean_keys):
    """ENTREES-9 : un son court par-dessus un long relâchait la touche à la fin du court."""
    from wt_soundboard.inputs import PushToTalk
    ptt = PushToTalk()
    ptt.hold("v", 1.5)
    time.sleep(0.1)
    ptt.hold("v", 0.2)
    time.sleep(0.6)
    assert down(VK_V) and ptt.held
    assert wait_until(lambda: not down(VK_V), timeout=3)


def test_push_to_talk_shortened_when_the_long_sound_is_cut(clean_keys):
    """Une musique de 20 s coupée par un son court (« un son à la fois ») : le moteur demande
    ``replace=True``, et Windows voit V relâchée à la fin du son court, sans trou entre les deux."""
    from wt_soundboard.inputs import PushToTalk
    ptt = PushToTalk()
    try:
        ptt.hold("v", 20.0)
        time.sleep(0.1)
        assert down(VK_V)
        ptt.hold("v", 0.3, replace=True)
        assert down(VK_V) and ptt.held  # toujours appuyée : pas de relâché-rappuyé
        assert wait_until(lambda: not down(VK_V) and not ptt.held, timeout=3)
    finally:
        ptt.shutdown()


def test_push_to_talk_releases_the_same_key_with_two_layouts():
    """ENTREES-5 : appui dans un fil en AZERTY, relâchement dans un fil en QWERTY : « & »
    restait enfoncée."""
    got = run_child("two_layouts")
    assert got["layouts_differ"], got
    assert got["&_pendant"] is True
    assert got["&_apres"] is False


def _child_two_layouts() -> dict:
    from wt_soundboard.inputs import PushToTalk
    hkl = user32.LoadKeyboardLayoutW("0000040C", KLF_ACTIVATE | KLF_SETFORPROCESS)
    box = {}
    t = threading.Thread(target=lambda: box.setdefault("l", user32.GetKeyboardLayout(0)))
    t.start()
    t.join()
    vk_amp = user32.MapVirtualKeyExW(0x02, 1, hkl)
    ptt = PushToTalk()
    ptt.hold("&", 0.3)  # appui ici (AZERTY), relâchement dans le fil de la minuterie
    time.sleep(0.15)
    during = down(vk_amp)
    time.sleep(0.5)
    after = down(vk_amp)
    if after:
        key(vk_amp, 0x02, up=True)
    return {"layouts_differ": (box["l"] or 0) != (user32.GetKeyboardLayout(0) or 0),
            "&_pendant": during, "&_apres": after}


def test_push_to_talk_left_down_by_a_killed_app_is_released(tmp_path, clean_keys):
    """ENTREES-3 : l'appli tuée pendant un son laissait la touche enfoncée dans Windows ; au
    démarrage suivant, le fichier témoin permet de la relâcher."""
    from wt_soundboard.inputs import PushToTalk
    p = subprocess.Popen([sys.executable, os.path.abspath(__file__), "--child", "hold_b",
                          str(tmp_path)], stdout=subprocess.PIPE, text=True,
                         cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    try:
        assert p.stdout.readline().strip() == "HELD"
        time.sleep(0.3)
        assert down(VK_B)
    finally:
        p.kill()
        p.wait(10)
    time.sleep(1.0)
    assert down(VK_B)  # Windows la croit toujours appuyée
    assert PushToTalk().release_leftover(tmp_path) == "b"
    assert wait_until(lambda: not down(VK_B))


def _child_hold_b(folder: str) -> None:
    from wt_soundboard.inputs import PushToTalk
    ptt = PushToTalk()
    ptt.release_leftover(folder)
    ptt.hold("b", 20.0)
    print("HELD", flush=True)
    time.sleep(60)


# ------------------------------------------------------------------ Ctrl, Alt tenues (RACCOURCIS-1)
VK_LMENU, SCAN_ALT = 0xA4, 0x38
VK_LCONTROL, SCAN_CTRL = 0xA2, 0x1D
VK_LSHIFT, SCAN_SHIFT = 0xA0, 0x2A
VK_F10, VK_F22 = 0x79, 0x85


def tap(*keys, hold: float = 0.04):
    for vk, scan in keys:
        key(vk, scan)
        time.sleep(hold)
    for vk, scan in reversed(keys):
        key(vk, scan, up=True)
        time.sleep(0.04)


@pytest.fixture
def no_modifier_left():
    yield
    for vk, scan in ((VK_LMENU, SCAN_ALT), (VK_LCONTROL, SCAN_CTRL), (VK_LSHIFT, SCAN_SHIFT)):
        if down(vk):
            key(vk, scan, up=True)


def test_alt_f10_does_not_change_the_nation(tmp_path, no_modifier_left):
    """RACCOURCIS-1, avec le VRAI moteur : Alt+F10 (garder un replay NVIDIA) passait à la nation
    suivante et coupait la nation « Auto » ; Alt+F9 (filmer) mettait en pause ; Ctrl+G (menu de
    GeForce NOW) jouait le bouton « G ». Maj reste permise ; Ctrl + tir reste un tir."""
    from wt_soundboard import inputs
    from wt_soundboard.config import Config
    from wt_soundboard.engine import Engine
    cfg = Config(str(tmp_path / "config.json"))
    cfg["sounds_dir"] = str(tmp_path / "sounds")
    cfg["nation_mode"] = "auto"
    cfg["enabled"] = True
    cfg["fire_key"] = "f22"
    eng = Engine(cfg)
    im = inputs.InputManager()
    shots, pad = [], []
    eng.bind_inputs(im)
    im.configure(eng.hotkey_actions(), "f22", lambda: shots.append(1))
    im.set_dynamic({"g": lambda: pad.append("g")})
    im.start()
    try:
        time.sleep(0.8)
        alt, ctrl, shift = (VK_LMENU, SCAN_ALT), (VK_LCONTROL, SCAN_CTRL), (VK_LSHIFT, SCAN_SHIFT)
        tap(alt, (VK_F10, 0x44))
        tap(alt, (0x78, 0x43))  # Alt+F9
        tap(alt, shift, (VK_F10, 0x44))
        tap(ctrl, (0x47, 0x22))  # Ctrl+G
        tap(ctrl, (VK_F22, 0x6D))  # Ctrl + tir
        time.sleep(0.6)
        assert cfg["nation_mode"] == "auto" and cfg["enabled"] is True and pad == []
        assert shots == [1]
        # Alt tenue 2 s sans se répéter (SendInput ne répète pas), puis F10 : Windows la voit
        # encore enfoncée, F10 ne part pas
        key(*alt)
        time.sleep(inputs.MODIFIER_HOLD + 0.5)
        tap((VK_F10, 0x44))
        key(*alt, up=True)
        time.sleep(0.6)
        assert cfg["nation_mode"] == "auto"
        # sans Alt, ou avec Maj : ça marche
        tap(shift, (0x47, 0x22))
        assert wait_until(lambda: pad == ["g"])
        tap((VK_F10, 0x44))
        assert wait_until(lambda: cfg["nation_mode"] == "manual")
    finally:
        im.stop()


# ------------------------------------------------------------------ jeu en administrateur
def _is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


def _medium(cmdline: str, folder: str) -> int:
    """Lance ``cmdline`` au niveau d'intégrité MOYEN (= appli lancée normalement) depuis un
    programme en administrateur : jeton dupliqué, niveau abaissé (exemple de Microsoft,
    « Designing Applications to Run at a Low Integrity Level »)."""
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    W = wintypes
    k32.GetCurrentProcess.restype = W.HANDLE
    adv.OpenProcessToken.argtypes = (W.HANDLE, W.DWORD, ctypes.POINTER(W.HANDLE))
    adv.DuplicateTokenEx.argtypes = (W.HANDLE, W.DWORD, ctypes.c_void_p, ctypes.c_int,
                                     ctypes.c_int, ctypes.POINTER(W.HANDLE))
    adv.ConvertStringSidToSidW.argtypes = (W.LPCWSTR, ctypes.POINTER(ctypes.c_void_p))
    adv.GetLengthSid.argtypes = (ctypes.c_void_p,)
    adv.SetTokenInformation.argtypes = (W.HANDLE, ctypes.c_int, ctypes.c_void_p, W.DWORD)
    adv.CreateProcessAsUserW.argtypes = (W.HANDLE, W.LPCWSTR, W.LPWSTR, ctypes.c_void_p,
                                         ctypes.c_void_p, W.BOOL, W.DWORD, ctypes.c_void_p,
                                         W.LPCWSTR, ctypes.c_void_p, ctypes.c_void_p)

    class SAA(ctypes.Structure):
        _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", W.DWORD)]

    class STARTUPINFO(ctypes.Structure):
        _fields_ = [("cb", W.DWORD), ("lpReserved", W.LPWSTR), ("lpDesktop", W.LPWSTR),
                    ("lpTitle", W.LPWSTR), ("dwX", W.DWORD), ("dwY", W.DWORD),
                    ("dwXSize", W.DWORD), ("dwYSize", W.DWORD), ("dwXCountChars", W.DWORD),
                    ("dwYCountChars", W.DWORD), ("dwFillAttribute", W.DWORD),
                    ("dwFlags", W.DWORD), ("wShowWindow", W.WORD), ("cbReserved2", W.WORD),
                    ("lpReserved2", ctypes.c_void_p), ("hStdInput", W.HANDLE),
                    ("hStdOutput", W.HANDLE), ("hStdError", W.HANDLE)]

    class PI(ctypes.Structure):
        _fields_ = [("hProcess", W.HANDLE), ("hThread", W.HANDLE), ("dwProcessId", W.DWORD),
                    ("dwThreadId", W.DWORD)]

    tok, new = W.HANDLE(), W.HANDLE()
    assert adv.OpenProcessToken(k32.GetCurrentProcess(), 0x0002 | 0x0008 | 0x0080 | 0x0001,
                                ctypes.byref(tok)), ctypes.get_last_error()
    assert adv.DuplicateTokenEx(tok, 0x02000000, None, 2, 1, ctypes.byref(new))
    sid = ctypes.c_void_p()
    assert adv.ConvertStringSidToSidW("S-1-16-8192", ctypes.byref(sid))
    label = SAA(sid, 0x20)
    assert adv.SetTokenInformation(new, 25, ctypes.byref(label),
                                   ctypes.sizeof(SAA) + adv.GetLengthSid(sid))
    si, pi = STARTUPINFO(), PI()
    si.cb = ctypes.sizeof(si)
    ok = adv.CreateProcessAsUserW(new, None, ctypes.create_unicode_buffer(cmdline), None, None,
                                  False, 0, None, folder, ctypes.byref(si), ctypes.byref(pi))
    assert ok, ctypes.get_last_error()
    return pi.dwProcessId


def _child_cmd(mode: str, *args: str) -> str:
    return " ".join(f'"{a}"' for a in (sys.executable, os.path.abspath(__file__), "--child",
                                         mode, *args))


@pytest.mark.skipif(sys.platform == "win32" and not _is_admin(),
                    reason="il faut lancer les essais en administrateur (machine d'essai)")
@pytest.mark.parametrize("game_admin", [True, False], ids=["jeu_admin", "jeu_normal"])
def test_a_game_run_as_administrator_is_noticed(game_admin, no_modifier_left):
    """ANTI-TRICHE-1 : jeu en administrateur, appli lancée normalement. Windows cache à l'appli
    les touches, les clics et les mouvements de souris du joueur ; l'appli disait « Prêt ».
    Elle le voit maintenant (Windows a reçu des touches que l'écoute n'a pas vues, et le jeu a
    un niveau plus haut) et le signale une fois. Jeu lancé normalement : rien."""
    import tempfile
    folder = tempfile.mkdtemp(dir=os.environ.get("PUBLIC", None))
    subprocess.run(["icacls", folder, "/grant", "*S-1-1-0:(OI)(CI)F"], capture_output=True)
    title = f"JEU_ESSAI_{os.getpid()}_{int(game_admin)}"
    game_cmd = _child_cmd("game", title, "40")
    game = subprocess.Popen(game_cmd) if game_admin else None
    if not game_admin:
        _medium(game_cmd, folder)
    out = os.path.join(folder, "appli.json")
    ready = os.path.join(folder, "pret")
    _medium(_child_cmd("blocked_app", out, ready, "14"), folder)
    try:
        hwnd = 0
        for _ in range(80):
            hwnd = user32.FindWindowW(None, title)
            if hwnd:
                break
            time.sleep(0.25)
        assert hwnd, "la fenêtre du « jeu » ne s'est pas ouverte"
        assert wait_until(lambda: os.path.exists(ready), 30)
        tap((VK_LSHIFT, SCAN_SHIFT))  # (permet de passer la fenêtre devant)
        user32.SetForegroundWindow(hwnd)
        time.sleep(0.5)
        assert user32.GetForegroundWindow() == hwnd
        rect = wintypes.RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        user32.SetCursorPos((rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2)
        end = time.monotonic() + 7
        step = 0
        while time.monotonic() < end:  # le joueur joue : touches et souris
            tap((0x77, 0x42))  # F8
            _mouse_move(1 if step % 2 else -1)
            step += 1
            time.sleep(0.3)
        assert wait_until(lambda: os.path.exists(out), 30)
        time.sleep(0.3)
        with open(out, encoding="utf-8") as f:
            got = json.load(f)
    finally:
        if game is not None:
            game.kill()
        else:
            user32.PostMessageW(user32.FindWindowW(None, title), 0x0010, 0, 0)  # WM_CLOSE
    print("ESSAI", game_admin, got)
    assert got["own"] == 0x2000  # l'appli tourne bien au niveau « lancée normalement »
    if game_admin:
        assert "f8" not in got["keys"]  # Windows lui cache les touches
        assert len(got["events"]) == 1, got
        kind, info = got["events"][0]
        assert kind == "input_blocked" and info["sure"] is True
        assert info["exe"].lower().endswith(".exe")
    else:
        assert "f8" in got["keys"] and got["events"] == []


def _mouse_move(dx: int) -> None:
    class MOUSEINPUT(ctypes.Structure):
        _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                    ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD),
                    ("dwExtraInfo", ULONG_PTR)]

    class _MU(ctypes.Union):
        _fields_ = [("mi", MOUSEINPUT), ("pad", ctypes.c_byte * 32)]

    class MINPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("u", _MU)]

    i = MINPUT(type=0)
    i.u.mi = MOUSEINPUT(dx, 0, 0, 0x0001, 0, 0)  # MOUSEEVENTF_MOVE
    ctypes.WinDLL("user32").SendInput(1, ctypes.byref(i), ctypes.sizeof(MINPUT))


def _child_game(title: str, seconds: str) -> None:
    import tkinter as tk
    root = tk.Tk()
    root.title(title)
    root.geometry("500x400+60+60")
    root.after(int(float(seconds) * 1000), root.destroy)
    root.mainloop()


def _child_blocked_app(out: str, ready: str, seconds: str) -> None:
    from wt_soundboard import inputs
    keys: list[str] = []
    events: list = []
    moves = [0]
    im = inputs.InputManager()
    im.configure({"f8": lambda: keys.append("f8")}, "", None)
    im.notify = lambda kind, info: events.append([kind, info])
    on_move = im._on_move

    def counted(x, y, injected=False):
        moves[0] += 1
        on_move(x, y, injected)
    im._on_move = counted
    im.start()
    time.sleep(0.5)
    open(ready, "w").close()
    end = time.monotonic() + float(seconds)
    while time.monotonic() < end:
        im.revive()  # ce que fait l'appli toutes les 5 s (ici plus souvent)
        time.sleep(0.5)
    im.stop()
    with open(out, "w", encoding="utf-8") as f:
        json.dump({"keys": keys, "events": events, "moves": moves[0],
                   "own": inputs.process_level()[0]}, f)


if __name__ == "__main__" and "--child" in sys.argv:
    _mode = sys.argv[sys.argv.index("--child") + 1]
    if _mode == "hold_b":
        _child_hold_b(sys.argv[-1])
    elif _mode == "game":
        _child_game(*sys.argv[-2:])
    elif _mode == "blocked_app":
        _child_blocked_app(*sys.argv[-3:])
    else:
        _result = {"azerty_names": _child_azerty_names, "two_layouts": _child_two_layouts}[_mode]()
        print("RESULT " + json.dumps(_result, ensure_ascii=False), flush=True)
