"""Dessins de ui/flags.py (sans fenêtre : ce ne sont que des tableaux d'image)."""

from __future__ import annotations

from wt_soundboard.ui import flags


def test_off_status_is_a_small_filled_dot_not_a_ring():
    """« Éteint » (« ○ Effet radio coupé. », « Pas encore vérifié… ») : avant, un anneau vide,
    la même forme que les vrais boutons ronds à choisir (« Clair », « Les deux ») juste à côté.
    Maintenant un petit rond plein : le centre est opaque et la pastille reste plus petite que
    les autres."""
    size = 18
    off = flags._status("off", size)
    c = size // 2
    assert off[c, c, 3] > 200  # plein au milieu (un anneau y était transparent)
    filled_off = int((off[:, :, 3] > 128).sum())
    filled_ok = int((flags._status("ok", size)[:, :, 3] > 128).sum())
    assert 0 < filled_off < filled_ok // 2  # petit : rien qui ressemble à une case à cocher
    # aucun trou entre le bord et le centre : plein du centre jusqu'au bord du rond
    row = off[c, :, 3] > 128
    inside = [i for i, on in enumerate(row) if on]
    assert inside == list(range(inside[0], inside[-1] + 1))
