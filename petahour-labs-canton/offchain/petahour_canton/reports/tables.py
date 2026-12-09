"""pandas tables for the notebook and the docs (BUILD_SPEC d.1 ``reports/tables.py``).

Everything here is a pure function of a :class:`~petahour_canton.orchestrator.world.World`, a list
of :class:`~petahour_canton.orchestrator.checks.ScenarioResult`, or the ADR cost model, so the
notebook cells stay one line long.

The traffic model in one paragraph (ADR 9.2)
--------------------------------------------
On the Global Synchronizer a validator pays for the bytes its submissions put on the sequencer
(US$60/MB). A Labs batch costs a fixed part F (the hot ``PoolLedger`` archive and re-create, the
delegation exercise, the feed and config fetches, the envelope) plus a part v per item (the intent
archive, the position or holding update, the USDCx allocation with the registry admin as informee,
the payout): ``bytes(batch) = F + B x v``. With F about 20 KB and v between 6 and 15 KB, 50 items
take 320 to 770 KB, i.e. 2.9 to 7.0 s of the 880 kbps per-client budget.
"""

from __future__ import annotations

from typing import Iterable, Sequence

#: ADR 9.2 batch model constants (bytes)
BATCH_F = 20_000
BATCH_V_LOW, BATCH_V_HIGH = 6_000, 15_000
CLIENT_KBPS = 880                       # per-client bandwidth cap on the Global Synchronizer
GLOBAL_KBPS = 2_000


def checks_table(results: Iterable) -> "pd.DataFrame":
    """All checks of the given scenario results (or worlds' check logs) in one frame."""
    import pandas as pd

    frames = [r.frame() for r in results]
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(
        columns=["scenario", "name", "expected", "actual", "tol", "ok", "note"])


def scenario_summary(results: Iterable) -> "pd.DataFrame":
    """One row per scenario: checks, passed, ok."""
    import pandas as pd

    return pd.DataFrame([{"scenario": r.name, "checks": len(r.checks), "passed": sum(c.ok for c in r.checks),
                          "ok": r.ok} for r in results])


def annual_cost_table() -> "pd.DataFrame":
    """ADR 9.3 side by side: per operation class, L and H counts, bytes per op, US$ per year."""
    import pandas as pd

    from ..sim import traffic as TF

    lo, hi = TF.annual_cost("L"), TF.annual_cost("H")
    rows = []
    for a, b in zip(lo["rows"], hi["rows"]):
        rows.append({"operation": a["operation"], "L count/yr": a["count"], "L bytes/op": a["bytes_per_op"],
                     "L US$": round(a["cost_usd"]), "H count/yr": b["count"], "H bytes/op": b["bytes_per_op"],
                     "H US$": round(b["cost_usd"])})
    rows.append({"operation": "Total", "L count/yr": lo["ops"], "L bytes/op": round(lo["bytes"] / lo["ops"]),
                 "L US$": lo["cost_usd"], "H count/yr": hi["ops"], "H bytes/op": round(hi["bytes"] / hi["ops"]),
                 "H US$": hi["cost_usd"]})
    return pd.DataFrame(rows)


def batch_bytes_model(items: Sequence[int] = (10, 50, 100), f: int = BATCH_F, v_low: int = BATCH_V_LOW,
                      v_high: int = BATCH_V_HIGH, kbps: int = CLIENT_KBPS) -> "pd.DataFrame":
    """ADR 9.2: batch bytes F + B x v for each B, and the seconds of the per-client budget it uses."""
    import pandas as pd

    rows = []
    for b in items:
        lo, hi = f + b * v_low, f + b * v_high
        rows.append({"items": b, "kb_low": lo // 1000, "kb_high": hi // 1000,
                     "seconds_low": round(lo * 8 / (kbps * 1000), 1), "seconds_high": round(hi * 8 / (kbps * 1000), 1),
                     "usd_low": round(lo / 1e6 * 60, 2), "usd_high": round(hi / 1e6 * 60, 2)})
    return pd.DataFrame(rows)


def batch_bytes_measured(w) -> "pd.DataFrame":
    """The simulator's ``Batch_Apply`` bytes against the item count, with a least-squares F and v."""
    import numpy as np
    import pandas as pd

    df = w.batch_table()
    if df.empty:
        return df
    out = df[["seq", "items", "bytes", "priority"]].copy()
    if out["items"].nunique() >= 2:
        v, f = np.polyfit(out["items"].astype(float), out["bytes"].astype(float), 1)
        out["fit_F"] = round(f)
        out["fit_v"] = round(v)
    return out


def per_op_table(w, actions: Sequence[str] = ()) -> "pd.DataFrame":
    """Bytes and US$ per World call (``bytes_per_call``), optionally restricted to ``actions``."""
    df = w.traffic_report(by="action")
    if actions:
        df = df[df["action"].isin(actions)]
    df = df.copy()
    df["usd_per_call"] = (df["bytes_per_call"] / 1e6 * 60).round(4)
    return df.reset_index(drop=True)


def fmt_usd(x) -> str:
    """``1234.5`` -> ``'1,234.50'`` (tables in the docs)."""
    return f"{float(x):,.2f}"
