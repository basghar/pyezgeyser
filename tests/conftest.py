"""Shared test helpers: the captured (anonymised) firmware 1.4.0 bodies in `tests/fixtures/`."""

import json
from pathlib import Path
from typing import Any

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def fixture_bytes(name: str) -> bytes:
    """The raw body of `tests/fixtures/<name>.json` (`name` with or without `.json`)."""
    return (FIXTURES_DIR / (name if name.endswith(".json") else f"{name}.json")).read_bytes()


def load_fixture(name: str) -> Any:
    """The decoded JSON of `tests/fixtures/<name>.json`."""
    return json.loads(fixture_bytes(name))
