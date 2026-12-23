"""Allow ``python -m bugbot``."""

import sys

from bugbot.cli import main

if __name__ == "__main__":
    sys.exit(main())
