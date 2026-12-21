"""``python -m wt_soundboard`` (``--selftest DOSSIER`` : auto-test, voir ``selftest.py``)."""

import sys

if __name__ == "__main__":
    if "--selftest" in sys.argv[1:]:
        from wt_soundboard.selftest import main as selftest_main

        raise SystemExit(selftest_main(sys.argv[1:]))
    from wt_soundboard.gui import main

    main()
