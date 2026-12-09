"""Petahour Labs on Canton: the Python side of the proof of concept.

What lives here
---------------
* ``atoms``      -- the exact integer kernel, a twin of the Daml modules ``Labs.Math`` and
                    ``Labs.Units`` (Numeric 0 "atoms" with identical overflow and domain errors).
* ``crypto``     -- Keccak-256, the demo secp256k1 signers and the canonical signed messages
                    that the Daml oracle verifies with ``DA.Crypto.Text.secp256k1``.
* ``reference``  -- a pure port of ``Labs.Pool.Logic`` (the lending market, the senior vault
                    with its waterfall, the first-loss tranche and the Labs treasury), plus the
                    oracle and receipt checks and the financial model.
* ``ledger``     -- the JSON Ledger API v2 client (live tier).
* ``sim``        -- the in-memory Canton simulator (sequencers, mediators, confirmations,
                    privacy projections, reassignment, the traffic byte model).
* ``orchestrator`` -- the ``World`` facade over either tier, the single-writer batcher, the
                    health monitor and the scenarios s01 to s17 (each a ``ScenarioResult``).
* ``reports``    -- pandas tables, matplotlib charts and the EVM gas comparison.

The heavier objects (``World``, ``ScenarioResult``, ``CantonSim``, ``JsonLedgerClient``,
``detect_tier``, ``scenarios``) are re-exported lazily, so importing the kernel never pulls in
the simulator or ``requests``.
"""

from __future__ import annotations

import importlib
from typing import Any

__version__ = "0.1.0"

# name -> (module, attribute). Resolved on first access (PEP 562 module __getattr__).
_LAZY = {
    "LabsError": ("petahour_canton.errors", "LabsError"),
    "World": ("petahour_canton.orchestrator.world", "World"),
    "detect_tier": ("petahour_canton.orchestrator.world", "detect_tier"),
    "NotSupportedLive": ("petahour_canton.orchestrator.world", "NotSupportedLive"),
    "ScenarioResult": ("petahour_canton.orchestrator.checks", "ScenarioResult"),
    "scenarios": ("petahour_canton.orchestrator.scenarios", None),
    "reports": ("petahour_canton.reports", None),
    "CantonSim": ("petahour_canton.sim.canton", "CantonSim"),
    "JsonLedgerClient": ("petahour_canton.ledger.json_api", "JsonLedgerClient"),
}

__all__ = ["__version__", *_LAZY]


def __getattr__(name: str) -> Any:
    """Import a re-exported name on first use; a clear error if its module is not built yet."""
    if name not in _LAZY:
        raise AttributeError(f"module 'petahour_canton' has no attribute {name!r}")
    module_name, attr = _LAZY[name]
    try:
        module = importlib.import_module(module_name)
    except ModuleNotFoundError as exc:  # a later work stage has not landed this module yet
        raise AttributeError(f"petahour_canton.{name} is not available yet ({exc})") from exc
    value = module if attr is None else getattr(module, attr)
    globals()[name] = value
    return value
