"""Shared pytest setup for the Petahour Labs on Canton Python suite.

* Puts ``offchain/`` on ``sys.path`` (pyproject also does this; the explicit insert keeps the
  suite runnable from any working directory, e.g. ``pytest path/to/tests``).
* Paths are derived from this file, never hard-coded: ``ROOT`` is the project root.
* ``live`` tests auto-skip unless the local Canton sandbox answers ``GET /livez`` on the JSON
  Ledger API port (BUILD_SPEC f). The probe talks to localhost only and is cached per session.
"""

from __future__ import annotations

import os
import sys
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
OFFCHAIN = ROOT / "offchain"
VECTORS = ROOT / "tests" / "vectors"

if str(OFFCHAIN) not in sys.path:
    sys.path.insert(0, str(OFFCHAIN))

_LIVE: dict = {}


def _sandbox_alive() -> bool:
    """True when the JSON Ledger API on localhost answers /livez (checked once per session)."""
    if "ok" not in _LIVE:
        from petahour_canton.config import PORTS

        url = os.environ.get("PETAHOUR_JSON_URL", f"http://127.0.0.1:{PORTS.json}").rstrip("/") + "/livez"
        try:
            with urllib.request.urlopen(url, timeout=2) as resp:  # localhost only
                _LIVE["ok"] = 200 <= resp.status < 300
        except Exception:
            _LIVE["ok"] = False
    return _LIVE["ok"]


def pytest_collection_modifyitems(config, items):
    live_items = [it for it in items if "live" in it.keywords]
    if live_items and not _sandbox_alive():
        skip = pytest.mark.skip(reason="local Canton sandbox not answering /livez")
        for it in live_items:
            it.add_marker(skip)


@pytest.fixture(scope="session")
def root() -> Path:
    return ROOT


@pytest.fixture(scope="session")
def vectors_dir() -> Path:
    return VECTORS
