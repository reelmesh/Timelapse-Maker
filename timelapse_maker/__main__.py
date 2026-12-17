"""Keep the desktop entry point while exposing display-independent commands."""
import sys

if len(sys.argv) == 1:
    from .app import main
else:
    from .cli import main

raise SystemExit(main())
