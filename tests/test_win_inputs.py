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
    im._dispatch = seen.append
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
    im._dispatch = seen.append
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


if __name__ == "__main__" and "--child" in sys.argv:
    _mode = sys.argv[sys.argv.index("--child") + 1]
    if _mode == "hold_b":
        _child_hold_b(sys.argv[-1])
    else:
        _result = {"azerty_names": _child_azerty_names, "two_layouts": _child_two_layouts}[_mode]()
        print("RESULT " + json.dumps(_result, ensure_ascii=False), flush=True)
