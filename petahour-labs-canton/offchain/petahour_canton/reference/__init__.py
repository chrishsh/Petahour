"""The pure Python reference of Petahour Labs on Canton.

``pool`` is the exact port of the Solidity lending market, credit vault, first-loss tranche and
treasury, written as the same pure functions the Daml ``Labs.Pool.Logic`` module runs inside a
``PoolLedger_ApplyBatch`` transaction. ``oracle`` and ``receipts`` port the TCPI adapter and
the warehouse-receipt checks. ``harness.RefPool`` drives one pool intent by intent; ``model``
checks the financial model by running it; ``invariants`` ports the Foundry vault invariant
handler; ``traces`` writes and replays the cross-language traces that the Daml tests replay.
"""

from . import harness, invariants, model, oracle, pool, receipts, traces  # noqa: F401
from .harness import P0, RefPool, U  # noqa: F401
