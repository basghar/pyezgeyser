"""`python -m pyezgeyser`: the same command line as `pyezgeyser`."""

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
