"""Fenêtres secondaires de l'interface.

Le socle les ouvre si le module existe (sinon il affiche « bientôt ») :

- ``editor.py`` doit fournir ``open_editor(app, x, sr, *, name="", nation=None, event="reload",
  source_path=None, on_saved=None)`` ;
- ``record.py`` doit fournir ``open_recorder(app, nation=None, event="reload", on_saved=None)``.

Pour le cadre commun (thème, boutons, Échap), partir de ``wt_soundboard.ui.widgets.Dialog``.
"""
