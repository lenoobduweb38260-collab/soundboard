"""Noms réels des appareils VB-Cable vus sur une machine Windows (pilote récent)."""

from wt_soundboard import audio


def dev(i, name, api="MME", inn=0, out=0):
    return {"index": i, "name": name, "api": api, "in": inn, "out": out}


def test_recent_driver_names_are_recognised():
    devs = [
        dev(0, "Microsoft Sound Mapper - Input", inn=2),
        dev(1, "CABLE Output (VB-Audio Virtual ", inn=2),
        dev(2, "Microsoft Sound Mapper - Output", out=2),
        dev(3, "CABLE In 16 Ch (VB-Audio Virtua", out=16),
        dev(4, "Speakers (VB-Audio Virtual Cabl", out=2),
        dev(5, "Speakers (VB-Audio Virtual Cable)", api="Windows WASAPI", out=2),
    ]
    idx = audio.auto_cable(devs)
    assert idx == 4, devs[idx]            # la sortie normale, en MME, pas la 16 canaux
    assert audio.is_virtual_cable_input("Speakers (VB-Audio Virtual Cable)")
    assert audio.is_virtual_cable("CABLE Output (VB-Audio Virtual Cable)")
    assert not audio.is_virtual_cable_input("CABLE Output (VB-Audio Virtual Cable)")
    assert audio.auto_mic(devs) is None   # aucun vrai micro : on ne prend jamais le câble


def test_classic_name_still_preferred():
    devs = [
        dev(0, "CABLE In 16 Ch (VB-Audio Virtua", out=16),
        dev(1, "CABLE Input (VB-Audio Virtual C", out=2),
        dev(2, "Haut-parleurs (Realtek Audio)", out=2),
        dev(3, "Microphone (Realtek Audio)", inn=2),
    ]
    assert audio.auto_cable(devs) == 1
    assert not audio.is_virtual_cable_input("Haut-parleurs (Realtek Audio)")
    assert not audio.is_virtual_cable("Microphone (Realtek Audio)")


def test_full_name_undoes_the_31_letters_cut_of_mme():
    """Réglages montre « Speakers (VB-Audio Virtual Cable) », pas « … Virtual Cabl »."""
    devs = [
        dev(4, "Speakers (VB-Audio Virtual Cabl", out=2),
        dev(5, "Speakers (VB-Audio Virtual Cable)", api="Windows WASAPI", out=2),
        dev(6, "Microphone (Realtek(R) Audio)", inn=2),
        dev(7, "Casque (Realtek(R) Audio)", out=2),
    ]
    assert audio.full_name("Speakers (VB-Audio Virtual Cabl", devs) == "Speakers (VB-Audio Virtual Cable)"
    assert audio.full_name("Casque (Realtek(R) Audio)", devs) == "Casque (Realtek(R) Audio)"
    assert audio.full_name("CABLE Input (VB-Audio Virtual C", devs) == "CABLE Input (VB-Audio Virtual C"
    assert audio.full_name("", devs) == "" and audio.full_name(None, devs) == ""


def test_default_device_outside_the_list_is_ignored(monkeypatch):
    """Le micro ou la sortie par défaut de Windows a un numéro hors de la liste : on l'ignore
    au lieu de planter (vu sous Windows avec VB-Cable installé et une liste plus courte)."""
    import types
    fake = types.SimpleNamespace(
        query_hostapis=lambda index=None: [{"name": "Windows WASAPI", "default_input_device": 9,
                                            "default_output_device": 9}],
        default=types.SimpleNamespace(device=[9, 9]))
    monkeypatch.setattr(audio, "sd", fake)
    devs = [dev(0, "CABLE Output (VB-Audio Virtual ", inn=2), dev(1, "Micro (USB)", inn=1)]
    assert audio._real_default_input(devs) is None and audio._real_default_output(devs) is None
    assert audio.auto_mic(devs) == 1
