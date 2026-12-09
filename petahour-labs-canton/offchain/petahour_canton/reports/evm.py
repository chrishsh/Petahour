"""The EVM comparison (BUILD_SPEC d.1 ``reports/evm.py``, notebook N47, ADR 9.3).

``scripts/evm_baseline.json`` holds the average gas of each Labs operation measured in the
Solidity PoC's S6 run on a local Anvil chain (7 November 2026). This module puts it next to the
Canton traffic the simulator meters for the same operations.

What the comparison is and is not
---------------------------------
* EVM cost = gas x gas price x ETH/USD. Gas price and ETH/USD are **parameters** (defaults in the
  JSON are illustrative, not quotes) and L1 data fees are excluded, so the EVM column is an
  order of magnitude.
* Canton cost = bytes x US$60/MB, from the simulator's fitted byte model. A Canton "operation" is
  one ``World`` call: the user's ``PoolIntent`` plus, when the call ran on its own, its
  ``Batch_Apply``. Calls made inside ``with w.batch():`` share one ``Batch_Apply``, which is
  metered under the ``flush`` action instead (so deposits look cheap here).
* The two ledgers do not buy the same thing: Canton adds sub-transaction privacy, deterministic
  finality, atomic DvP with USDCx and institutional controls; the EVM version is public.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

ROOT = Path(__file__).resolve().parents[3]
BASELINE = ROOT / "scripts" / "evm_baseline.json"
USD_PER_MB = 60.0


def load_baseline(path: Optional[Path] = None) -> dict:
    """Read ``scripts/evm_baseline.json``."""
    return json.loads(Path(path or BASELINE).read_text())


def lifecycle_gas(baseline: dict) -> int:
    """Gas of one loan lifecycle: mint + wrap + post + borrow + repay (about 714k)."""
    return sum(baseline["operations"][k]["gas"] for k in baseline["lifecycle"])


def gas_usd(gas: int, gas_price_gwei: float, eth_usd: float) -> float:
    """Execution cost in USD: gas x price (gwei -> ETH) x ETH/USD."""
    return gas * gas_price_gwei * 1e-9 * eth_usd


def _bytes_per_call(per_action, action: str):
    """Mean bytes per World call of ``action``, pooling labelled variants (``onboard:senior1``)."""
    if per_action is None or not len(per_action):
        return None
    names = per_action["action"].astype(str)
    sel = per_action[(names == action) | names.str.startswith(action + ":")]
    if sel.empty:
        return None
    return int(round(sel["bytes"].sum() / sel["calls"].sum()))


def compare(baseline: dict, per_action, gas_price_gwei: Optional[float] = None,
            eth_usd: Optional[float] = None) -> "pd.DataFrame":
    """One row per EVM operation: gas and USD beside the Canton bytes and USD of the same step.

    ``per_action`` is ``World.traffic_report(by="action")`` (needs ``bytes_per_call``).
    """
    import pandas as pd

    par = baseline.get("parameters", {})
    gwei = par.get("gas_price_gwei", 0.01) if gas_price_gwei is None else gas_price_gwei
    eth = par.get("eth_usd", 3000.0) if eth_usd is None else eth_usd
    rows = []
    for name, op in baseline["operations"].items():
        act = op.get("canton_action")
        nbytes = _bytes_per_call(per_action, act) if act else 0
        rows.append({"operation": name, "evm_gas": op["gas"], "evm_usd": round(gas_usd(op["gas"], gwei, eth), 5),
                     "canton_action": act or "-", "canton_bytes": nbytes,
                     "canton_usd": None if nbytes is None else round(nbytes / 1e6 * USD_PER_MB, 4),
                     "note": op.get("canton_note", "")})
    return pd.DataFrame(rows)


def lifecycle_summary(baseline: dict, cmp, gas_price_gwei: Optional[float] = None,
                      eth_usd: Optional[float] = None) -> "pd.DataFrame":
    """Totals for one loan lifecycle on each ledger (ADR 9.3: 714k gas vs about 60-90 KB)."""
    import pandas as pd

    par = baseline.get("parameters", {})
    gwei = par.get("gas_price_gwei", 0.01) if gas_price_gwei is None else gas_price_gwei
    eth = par.get("eth_usd", 3000.0) if eth_usd is None else eth_usd
    life = cmp[cmp["operation"].isin(baseline["lifecycle"])]
    gas = int(life["evm_gas"].sum())
    nbytes = int(life["canton_bytes"].fillna(0).sum())
    return pd.DataFrame([
        {"ledger": "EVM (Arbitrum-style L2)", "gas": gas, "bytes": None, "usd": round(gas_usd(gas, gwei, eth), 4),
         "basis": f"{gwei} gwei, ETH/USD {eth:,.0f}; execution only"},
        {"ledger": "Canton (simulator)", "gas": None, "bytes": nbytes, "usd": round(nbytes / 1e6 * USD_PER_MB, 2),
         "basis": "fitted byte model, US$60/MB"},
        {"ledger": "Canton (ADR 9.3 estimate)", "gas": None, "bytes": 75_000, "usd": 4.5,
         "basis": "about 60 to 90 KB per lifecycle, US$3.6 to 5.4"},
    ])
