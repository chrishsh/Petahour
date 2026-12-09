"""The financial model of the first-loss tranche, checked by *running* the reference pool.

What this module is for
-----------------------
The Petahour Labs pool funds loans 87% from senior depositors and 13% from first-loss
capital. Interest (12% APR) pays, in order: the curator fee (10% of interest), credit losses,
the seniors' 8% hurdle, and whatever is left goes to first-loss. The spreadsheet form of that
waterfall is one line (``first_loss_return``). The rest of this module proves that the exact
port of the Solidity contracts (``reference.pool``), which is also the algorithm the Daml
``Labs.Pool.Logic`` module runs inside a Canton ``PoolLedger_ApplyBatch`` transaction, produces
those same numbers to the atom:

* ``model_case``: the F-BOOK fixture (8,700 senior, 1,300 first-loss, 10,000 lent against
  6,500 GPU-hours for one year), with a liquidation priced to lose exactly the case's loss.
* ``crash_table``: a full book of 500 small loans drawn to 98% of their limit, hit by a TCPI
  fall of 31/35/40/50/60%, every position liquidated. The 40% row is the design crash
  (about 13.06% of the loans lost, all but covered by the 13% first-loss tranche).
* ``solve_emergency_answer``: the Numeric 8 TCPI answer at which a full liquidation of that
  book loses a target fraction (bisection over answer atoms).

Canton/Daml concept
-------------------
Nothing here is Daml-specific: on Canton the same pure functions run inside one transaction
per batch, and a liquidation's bad debt lands in the *same* transaction (the next
``waterfall`` view reads the new ``badDebtTotal``). That is why the crash rows can be read
straight after the liquidation batch, without a separate ``OpSettle``.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from decimal import Decimal
from typing import Dict, List, Optional, Sequence, Union

from ..atoms import atoms_to_hours
from ..config import DAY, DEFAULT_PARAMS, INCENTIVE_WAD, START, WAD, PoolParams
from ..errors import LabsError
from . import pool as P
from .harness import P0, RefPool, U

YEAR = 365 * DAY
P0_ATOMS = 368_000_000                  # 3.68000000 as Numeric 8 atoms
LOANS = U(10_000)
SENIOR, FIRST_LOSS = U(8_700), U(1_300)
INTEREST, CURATOR, SENIOR_YIELD = U(1_200), U(120), U(696)
BOOK_HOURS = 6_500                      # F-BOOK collateral
CRASH_HOURS = 5_282                     # 10,000 lent at 98% of the limit (S6's ratio)


def answer_text(atoms: int) -> str:
    """Numeric 8 atoms -> the fixed 8-dp text a ``TcpiFeed_Publish`` carries."""
    return f"{atoms // 10**8}.{atoms % 10**8:08d}"


# ------------------------------------------------------------------------------------------
# The spreadsheet line
# ------------------------------------------------------------------------------------------
def first_loss_return(loss_frac: Union[float, Decimal, str]) -> Decimal:
    """``(12% - 1.2% - loss - 0.87 x 8%) / 0.13``: the first-loss return for a loss fraction.

    ``first_loss_return("0.01")`` is 284 / 1,300 = 0.21846 (2,185 bps rounded), the model's base case."""
    loss = Decimal(str(loss_frac))
    return (Decimal("0.12") - Decimal("0.012") - loss - Decimal("0.87") * Decimal("0.08")) / Decimal("0.13")


# ------------------------------------------------------------------------------------------
# F-BOOK model cases
# ------------------------------------------------------------------------------------------
def book(params: PoolParams = DEFAULT_PARAMS, senior: int = SENIOR, first_loss: int = FIRST_LOSS,
         hours: int = BOOK_HOURS, loan: int = LOANS, recorder=None) -> RefPool:
    """F-BOOK: senior1 8,700; junior1 1,300 first-loss; allocate 10,000; borrower1 posts
    ``hours`` (expiry start + 400 d) as position p1 and borrows ``loan``."""
    r = RefPool(params, recorder=recorder)
    r.deposit_senior("senior1", senior)
    if first_loss:
        r.deposit_fl("junior1", first_loss)
    r.allocate(LOANS)
    r.post("borrower1", "p1", hours, START + 400 * DAY)
    if loan:
        r.borrow("borrower1", "p1", loan)
    return r


def lose_on_liquidation(r: RefPool, loss: int, pid: str = "p1", hours: int = BOOK_HOURS,
                        liquidator: str = "liquidator1", borrower: str = "borrower1") -> P.Fill:
    """The Solidity ``_loseOnLiquidation``: print the emergency answer at which seizing all
    collateral repays ``debt - loss``, then liquidate everything."""
    debt = r.debt(pid)
    answer = (debt - loss) * 100 * INCENTIVE_WAD // WAD * 10_000 // r.p.haircut_bps // hours
    r.publish(answer_text(answer), emergency=True)
    return r.liquidate(liquidator, borrower, pid)


@dataclass
class ModelCase:
    loss_bps: int
    bad_debt: int
    curator: int
    senior: int
    first_loss: int
    left: int
    return_bps: int

    @property
    def expected_first_loss(self) -> int:
        return FIRST_LOSS + self.left


def model_case(loss_bps: int, recorder=None) -> ModelCase:
    """Run F-BOOK for a year, lose ``loss_bps`` of the loans on a liquidation, settle."""
    r = book(recorder=recorder)
    r.warp(START + YEAR)
    if loss_bps:
        lose_on_liquidation(r, LOANS * loss_bps // 10_000)
    bad = r.state.market.badDebtTotal
    r.settle()
    left = INTEREST - CURATOR - bad - SENIOR_YIELD
    return ModelCase(loss_bps, bad, r.curator_value(), r.senior_value("senior1"), r.fl_claim(), left,
                     left * 10_000 // FIRST_LOSS)


def model_cases() -> Dict[str, ModelCase]:
    """The four named cases: base 1%, bear 3%, bull 0.5%, and no loss."""
    return {name: model_case(bps) for name, bps in (("base", 100), ("bear", 300), ("bull", 50), ("noloss", 0))}


# ------------------------------------------------------------------------------------------
# The crash table (500 positions at 98%)
# ------------------------------------------------------------------------------------------
@dataclass
class CrashRow:
    fall: Decimal
    answer: str
    loss: int                # bad debt, USD atoms
    loss_frac: Decimal       # of the 10,000 lent
    first_loss_left: int
    senior_value: int
    senior_change: Decimal   # fraction of senior capital
    positions: int


def _crash_params(params: PoolParams) -> PoolParams:
    # One liquidator works through 500 positions, 100 items per batch; the per-requester quota
    # (5 per batch by default) is lifted for this offline model only. Economics are unchanged.
    return dataclasses.replace(params, max_per_requester=params.max_items)


def crash_book(positions: int = 500, params: PoolParams = DEFAULT_PARAMS) -> RefPool:
    """A full book: 8,700 / 1,300, and ``positions`` loans of 10,000/n USD, each against
    5,282/n GPU-hours (98% of its limit at 3.68), so the book equals the Solidity crash test."""
    r = RefPool(_crash_params(params))
    r.deposit_senior("senior1", SENIOR)
    r.deposit_fl("junior1", FIRST_LOSS)
    r.allocate(LOANS)
    each_loan = LOANS // positions
    each_hours = Decimal(CRASH_HOURS) / positions
    names = [f"b{i:03d}" for i in range(positions)]
    for lo in range(0, positions, r.p.max_items):
        chunk = names[lo:lo + r.p.max_items]
        r.batch([r.item(n, "OpPostCollateral", positionId="p-" + n,
                        receipts=[P.Receipt(f"r-{n}", n, each_hours, START + 400 * DAY, r.p.sku)]) for n in chunk])
        r.batch([r.item(n, "OpBorrow", positionId="p-" + n, assets=P.usd(each_loan), maxFee=P.usd(each_loan))
                 for n in chunk])
    return r


def crash(r: RefPool, answer_atoms: int, liquidator: str = "liquidator1") -> RefPool:
    """Publish an emergency print and liquidate every position (all collateral)."""
    r.skip(1)                      # a new print needs asOf > the last one
    r.publish(answer_text(answer_atoms), emergency=True)
    pids = sorted(pid for pid, ps in r.positions.items() if ps.borrowShares > 0)
    for lo in range(0, len(pids), r.p.max_items):
        items = []
        for pid in pids[lo:lo + r.p.max_items]:
            ps = r.positions[pid]
            items.append(r.item(liquidator, "OpLiquidate", borrower=ps.owner, positionId=pid,
                                seizeHours=atoms_to_hours(ps.collateral), maxRepay=P.usd(r.debt(pid))))
        r.batch(items)
    return r


def crash_table(falls: Sequence[Union[float, str]] = (".31", ".35", ".40", ".50", ".60"),
                positions: int = 500) -> List[CrashRow]:
    """For each TCPI fall, run the 500-position book to 98%, crash it, and read the waterfall."""
    rows = []
    for f in falls:
        fall = Decimal(str(f))
        answer = int(P0_ATOMS * (1 - fall))
        r = crash(crash_book(positions), answer)
        loss = r.state.market.badDebtTotal
        sv = r.senior_value("senior1")
        rows.append(CrashRow(fall, answer_text(answer), loss, Decimal(loss) / Decimal(LOANS), r.fl_claim(), sv,
                             Decimal(sv - SENIOR) / Decimal(SENIOR), positions))
    return rows


# ------------------------------------------------------------------------------------------
# Inverse problem: which emergency answer produces a given loss?
# ------------------------------------------------------------------------------------------
def loss_at(answer_atoms: int, hours: int = CRASH_HOURS) -> int:
    """Bad debt (atoms) when the one-position 98% book is fully liquidated at ``answer_atoms``."""
    r = book(hours=hours)
    r.skip(1)
    r.publish(answer_text(answer_atoms), emergency=True)
    try:
        r.liquidate("liquidator1", "borrower1", "p1")
    except LabsError as exc:
        if exc.error_id != "labs/PositionHealthy":
            raise
    return r.state.market.badDebtTotal


def solve_emergency_answer(target_loss: Union[float, str, Decimal], hours: int = CRASH_HOURS,
                           hi: int = P0_ATOMS) -> str:
    """The largest Numeric 8 answer whose full liquidation loses at least ``target_loss``
    (a fraction of the 10,000 lent). Loss falls as the answer rises, so bisection applies."""
    target = int(Decimal(str(target_loss)) * LOANS)
    lo = 1
    if loss_at(lo, hours) < target:
        raise ValueError("target loss is not reachable")
    if loss_at(hi, hours) >= target:
        return answer_text(hi)
    while hi - lo > 1:                 # invariant: loss(lo) >= target > loss(hi)
        mid = (lo + hi) // 2
        if loss_at(mid, hours) >= target:
            lo = mid
        else:
            hi = mid
    return answer_text(lo)
