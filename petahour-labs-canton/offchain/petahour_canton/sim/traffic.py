"""Traffic metering and the cost model (BUILD_SPEC d.4 "Traffic", ADR 9).

Canton/Daml concept
-------------------
On the Global Synchronizer every message a participant *submits* to the sequencer is paid
for in **traffic**, priced per byte (US$60/MB, i.e. US$0.06/KB, in the PoC cost model).
Confirmation responses are free since 2026-03-02, so the bill is driven by the submitted
transaction: an envelope plus, per view, the encrypted payload and the per-recipient key
material. Each participant also gets a **free tier** of 200,000 B per 20 minutes, which
covers occasional user actions but not a batcher (ADR 9.3, C12).

The simulator meters each transaction with

    bytes(tx) = A + sum over views of (B + C * payload_bytes(view)) * (1 + D * (recipients(view) - 1))

where ``payload_bytes`` is the length of the canonical JSON of the view's arguments and
results and ``recipients`` the number of participants the view is sent to. A, B, C and D
are fitted (non-negative least squares, minimum-norm among exact fits, see ``fit``) to three
measured anchors and frozen in ``FIT`` with the fit date:

* a preapproved USDCx transfer: **4,448 B**;
* a propose-and-accept transfer (allocate, then execute): **8,554 B**;
* a MainNet-shaped Canton Coin transfer, where the registry party is hosted by 13
  super-validator nodes: **about 8.4 KB**.

``annual_cost`` reproduces the ADR 9.3 table exactly (L = US$30,940, H = US$219,625).
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from typing import Dict, List, Sequence, Tuple

import numpy as np

from ..config import FREE_BYTES_PER_20MIN, TRAFFIC_USD_PER_MB

FREE_WINDOW_S = 20 * 60
BOOK_USD = 80_000_000            # ADR 9.3: about US$80M of loans in the 2031 book

#: measured anchors (ADR 9.1), bytes
ANCHOR_PREAPPROVED = 4_448
ANCHOR_PROPOSE_ACCEPT = 8_554
ANCHOR_MAINNET_CC = 8_400


@dataclass(frozen=True)
class TrafficParams:
    """The four coefficients of the byte model and when they were fitted."""

    A: float          # envelope bytes per transaction
    B: float          # fixed bytes per view
    C: float          # bytes per byte of view payload (serialization + encryption overhead)
    D: float          # extra fraction of a view's bytes per additional recipient
    fit_date: str = ""


#: Frozen fit (re-run ``fit_from_simulator()`` to reproduce; ``test_sim_traffic`` checks it).
#: Fitted 2026-12-08 on the three ``fixtures.calibration_runs`` anchors; the fit is exact
#: (4,448 / 8,554 / 8,400 B). Read as: a 576 B envelope, 115 B per view, 1.55 B per payload
#: byte (serialization and encryption overhead) and +9.6% of a view's bytes per extra recipient.
#: Kept here rather than in ``config.py`` (owned by an earlier stage); ``config`` users import it.
FIT = TrafficParams(A=575.8087, B=114.6374, C=1.554, D=0.096, fit_date="2026-12-08")


ViewShape = Tuple[int, int]       # (payload_bytes, recipients)


def view_bytes(payload: int, recipients: int, p: TrafficParams = None) -> float:
    p = p or FIT
    return (p.B + p.C * payload) * (1 + p.D * (max(1, recipients) - 1))


def tx_bytes(shapes: Sequence[ViewShape], p: TrafficParams = None) -> int:
    """Modelled bytes of one transaction, rounded to whole bytes."""
    p = p or FIT
    return int(round(p.A + sum(view_bytes(pl, r, p) for pl, r in shapes)))


def cost_usd(nbytes: float) -> float:
    """US$60 per MB (10^6 bytes)."""
    return nbytes * TRAFFIC_USD_PER_MB / 1e6


# --- the per-participant meter -------------------------------------------------------------------

@dataclass
class ParticipantTraffic:
    total_bytes: int = 0
    tx_count: int = 0
    free_bytes: int = 0                       # covered by the free tier
    windows: Dict[int, int] = field(default_factory=dict)   # 20-minute window -> bytes used

    @property
    def billable_bytes(self) -> int:
        return self.total_bytes - self.free_bytes


class TrafficMeter:
    """Bytes per submitting participant; the free tier is tracked but reported separately."""

    def __init__(self, free_bytes_per_window: int = FREE_BYTES_PER_20MIN, window_s: int = FREE_WINDOW_S):
        self.free_per_window = free_bytes_per_window
        self.window_s = window_s
        self.by_participant: Dict[str, ParticipantTraffic] = {}

    def record(self, pid: str, nbytes: int, t_s: int) -> ParticipantTraffic:
        acct = self.by_participant.setdefault(pid, ParticipantTraffic())
        w = t_s // self.window_s
        used = acct.windows.get(w, 0)
        acct.free_bytes += max(0, min(nbytes, self.free_per_window - used))
        acct.windows[w] = used + nbytes
        acct.total_bytes += nbytes
        acct.tx_count += 1
        return acct

    def report(self, pid: str = None) -> dict:
        """Totals for one participant (or all): bytes, cost at US$60/MB, and the free-tier share."""
        accts = [self.by_participant[pid]] if pid else list(self.by_participant.values())
        total = sum(a.total_bytes for a in accts)
        free = sum(a.free_bytes for a in accts)
        return {"tx_count": sum(a.tx_count for a in accts), "bytes": total, "cost_usd": cost_usd(total),
                "free_tier_bytes": free, "billable_bytes_after_free_tier": total - free,
                "billable_cost_usd_after_free_tier": cost_usd(total - free)}


# --- fitting --------------------------------------------------------------------------------------

def _features(txs: Sequence[Sequence[ViewShape]], D: float) -> np.ndarray:
    """Row per anchor: [number of transactions, sum of (1 + D(r-1)), sum of payload x (1 + D(r-1))]."""
    rows = []
    for anchor in txs:
        n_tx = len(anchor)
        fan = [(pl, 1 + D * (max(1, r) - 1)) for tx in anchor for pl, r in tx]
        rows.append([n_tx, sum(f for _, f in fan), sum(pl * f for pl, f in fan)])
    return np.array(rows, dtype=float)


def _nnls_small(X: np.ndarray, y: np.ndarray) -> np.ndarray:
    """Non-negative least squares by enumerating active sets (3 unknowns: 8 subsets)."""
    best, best_res = np.zeros(X.shape[1]), float(np.sum(y ** 2))
    for k in range(1, X.shape[1] + 1):
        for cols in itertools.combinations(range(X.shape[1]), k):
            sol, *_ = np.linalg.lstsq(X[:, cols], y, rcond=None)
            if np.any(sol < -1e-9):
                continue
            theta = np.zeros(X.shape[1])
            theta[list(cols)] = np.maximum(sol, 0)
            res = float(np.sum((X @ theta - y) ** 2))
            if res < best_res - 1e-9:
                best, best_res = theta, res
    return best


def fit(anchor_txs: Sequence[Sequence[Sequence[ViewShape]]], targets: Sequence[float],
        d_grid: Sequence[float] = None, fit_date: str = "") -> TrafficParams:
    """Fit A, B, C, D >= 0 to the anchors.

    Each anchor is a list of transactions, each a list of (payload, recipients) views. For a
    fixed D the model is linear in (A, B, C), solved by non-negative least squares. Three
    anchors and four unknowns leave a one-parameter family of exact fits, so among the D
    values whose residual is within 1 B^2 of the best, the one with the smallest norm of
    (A/1000, B/1000, C, D) is chosen (the minimum-norm exact fit in natural units).
    """
    y = np.array(targets, dtype=float)
    d_grid = d_grid if d_grid is not None else [i / 1000 for i in range(0, 2001)]
    cands = []
    for D in d_grid:
        theta = _nnls_small(_features(anchor_txs, D), y)
        res = float(np.sum((_features(anchor_txs, D) @ theta - y) ** 2))
        cands.append((res, D, theta))
    best_res = min(c[0] for c in cands)
    ok = [c for c in cands if c[0] <= best_res + 1.0]
    res, D, theta = min(ok, key=lambda c: (c[2][0] / 1000) ** 2 + (c[2][1] / 1000) ** 2 + c[2][2] ** 2 + c[1] ** 2)
    A, B, Cc = (round(float(v), 4) for v in theta)
    return TrafficParams(A, B, Cc, round(D, 4), fit_date)


def calibration_shapes() -> Dict[str, List[List[ViewShape]]]:
    """Run the three anchor transactions in fresh simulators and return their view shapes."""
    from .fixtures import calibration_runs     # local import: fixtures builds a CantonSim
    return calibration_runs()


def fit_from_simulator(fit_date: str = "") -> TrafficParams:
    shapes = calibration_shapes()
    return fit([shapes["preapproved"], shapes["propose_accept"], shapes["mainnet_cc"]],
               [ANCHOR_PREAPPROVED, ANCHOR_PROPOSE_ACCEPT, ANCHOR_MAINNET_CC], fit_date=fit_date)


# --- ADR 9.3 annual cost --------------------------------------------------------------------------

#: (operation class, L count/yr, L bytes/op, H count/yr, H bytes/op): ADR 9.3
ANNUAL_TABLE: List[Tuple[str, int, int, int, int]] = [
    ("TCPI publish (2-of-3 signatures)", 365, 6_000, 1_460, 9_000),
    ("Settle and licence sweep", 365, 9_000, 8_760, 12_000),
    ("Borrow / repay / roll", 24_000, 17_000, 120_000, 23_000),
    ("Collateral post / withdraw", 4_000, 15_000, 20_000, 22_000),
    ("Receipt mint (request and approve)", 2_000, 14_000, 10_000, 20_000),
    ("LP deposit / redeem", 600, 15_000, 2_400, 24_000),
    ("KYC credential issue / renew", 300, 8_554, 1_000, 12_000),
    ("Liquidation (standing bid)", 50, 20_000, 500, 40_000),
    ("Proof-of-reserve attestation", 365, 4_448, 8_760, 6_000),
]


def annual_cost(scenario: str = "L", book_usd: float = BOOK_USD) -> dict:
    """ADR 9.3: yearly ops, bytes and traffic cost of scenario ``L`` (lean) or ``H`` (heavy)."""
    if scenario not in ("L", "H"):
        raise ValueError("scenario must be 'L' or 'H'")
    rows = []
    for name, lc, lb, hc, hb in ANNUAL_TABLE:
        count, per = (lc, lb) if scenario == "L" else (hc, hb)
        rows.append({"operation": name, "count": count, "bytes_per_op": per, "bytes": count * per,
                     "cost_usd": cost_usd(count * per)})
    ops = sum(r["count"] for r in rows)
    total = sum(r["bytes"] for r in rows)
    usd = cost_usd(total)
    return {"scenario": scenario, "rows": rows, "ops": ops, "bytes": total, "mb": total / 1e6,
            "avg_kb": total / ops / 1e3, "cost_usd": round(usd), "cost_usd_exact": usd,
            "bp": usd / book_usd * 1e4}
