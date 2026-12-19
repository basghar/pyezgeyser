"""`python -m pygeyser`: the same command line as `pygeyser`."""

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
