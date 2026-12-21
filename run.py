"""Point d'entrée : ``python run.py`` (et le .exe).

``python run.py --selftest DOSSIER`` : auto-test complet de l'appli, rapport dans
``DOSSIER/selftest.json`` (code de sortie 0 si tout ce qui est obligatoire a marché).
"""

import sys


def _main() -> None:
    if "--selftest" in sys.argv[1:]:
        from wt_soundboard.selftest import main as selftest_main

        raise SystemExit(selftest_main(sys.argv[1:]))
    from wt_soundboard.gui import main

    main()


if __name__ == "__main__":
    _main()
