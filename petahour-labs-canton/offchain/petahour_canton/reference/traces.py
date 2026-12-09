"""Cross-language traces: the contract between the Python reference (E2) and the Daml tests (E1).

What a trace is
---------------
A trace is a JSON file ``trace_<name>.json`` that records a scenario step by step: every
TCPI print, every intent (a one-item Strict batch at ``start + t``) and every multi-item
batch, each with the result the reference expects (the fill, or the error id and meta, and
the full pool state after the step). E1's ``scripts/gen_trace_module.py`` turns each file into
a Daml Script that replays the same steps against the real ``PoolLedger`` and asserts
field-for-field equality (T-PAR). Format: BUILD_SPEC c.3.

Canton/Daml concept
-------------------
A Daml Script test runs against a ledger with ``--static-time``: the script sets the clock
(``passTime``) and submits commands. ``t`` in a trace is exactly that clock, in seconds after
``start = 2027-01-04T00:00:00Z``. The ``state`` object is a ``PoolView`` (every ``Atom`` of
``MarketState``, ``VaultState`` and ``TreasuryState`` as decimal strings, positions and
holdings by party). Party names are the ``World`` record field names (``senior1``,
``junior1``, ``borrower1``, ``liquidator1``, ``curator``, ``treasury``, ``petahour``,
``anyone``, ``outsider``).

Receipts. ``OpPostCollateral`` carries contract ids in Daml, which a JSON file cannot know in
advance. Each receipt therefore appears twice: once in ``setup.receipts`` (``receiptId``,
owner, hours, ``expiryOffset``, ``positionId``, ``post: false``) so the Daml side can mint it
through the capacity registry before the run, and once in the posting step's op by the same
``receiptId`` so the generator can substitute the cid.

Public API: ``TraceRecorder``, ``SCENARIOS``, ``build(name)``, ``write_all(directory)``,
``replay(trace)`` (re-runs a trace and returns the list of mismatches; empty means the trace
is self-consistent).
"""

from __future__ import annotations

import dataclasses
import json
import os
from decimal import Decimal
from typing import Callable, Dict, List, Optional

from ..atoms import atoms_to_hours, atoms_to_shares
from ..config import DAY, DEFAULT_PARAMS, START, PoolParams
from ..errors import LabsError
from . import invariants as INV
from . import model as M
from . import pool as P
from .harness import P0, RefPool, U

YEAR = 365 * DAY


# ============================================================================================
# Recorder and (de)serialisation
# ============================================================================================
def params_json(p: PoolParams, start: int = START) -> dict:
    """All ``PoolConfigData`` economics as atom strings (times as offsets from ``start``)."""
    return {
        "sku": p.sku, "bucket": p.bucket, "mode": p.mode, "maturityOffset": p.maturity - start,
        "lltvWad": str(p.lltv_wad), "aprWad": str(p.apr_wad), "incentiveWad": str(p.incentive_wad),
        "originationFeeBps": p.origination_fee_bps, "curatorFeeBps": p.curator_fee_bps,
        "seniorYieldBps": p.senior_yield_bps, "licenceBps": p.licence_bps, "haircutBps": p.haircut_bps,
        "maxStalenessSeconds": p.max_staleness, "maxDeviationBps": p.max_deviation_bps,
        "escapeGraceSeconds": p.escape_grace, "maxItems": p.max_items, "maxPerRequester": p.max_per_requester,
        "flNoticeSeconds": p.fl_notice_seconds, "minFirstLossBps": p.min_first_loss_bps,
        "paymentDates": list(p.payment_dates),
    }


def params_from_json(d: dict, start: int = START) -> PoolParams:
    return PoolParams(
        sku=d["sku"], bucket=d["bucket"], mode=d["mode"], maturity=start + d["maturityOffset"],
        lltv_wad=int(d["lltvWad"]), apr_wad=int(d["aprWad"]), incentive_wad=int(d["incentiveWad"]),
        origination_fee_bps=d["originationFeeBps"], curator_fee_bps=d["curatorFeeBps"],
        senior_yield_bps=d["seniorYieldBps"], licence_bps=d["licenceBps"], haircut_bps=d["haircutBps"],
        max_staleness=d["maxStalenessSeconds"], max_deviation_bps=d["maxDeviationBps"],
        escape_grace=d["escapeGraceSeconds"], max_items=d["maxItems"], max_per_requester=d["maxPerRequester"],
        fl_notice_seconds=d["flNoticeSeconds"], min_first_loss_bps=d["minFirstLossBps"],
        payment_dates=tuple(d["paymentDates"]))


class TraceRecorder:
    """Collects the steps ``RefPool`` reports (``RefPool(recorder=...)``) into one trace."""

    def __init__(self, name: str, params: PoolParams = DEFAULT_PARAMS, answer: Optional[str] = P0,
                 start: int = START, ineligible=()):
        self.name, self.params, self.answer, self.start = name, params, answer, start
        self.ineligible = sorted(ineligible)
        self.receipts: List[dict] = []
        self.steps: List[dict] = []

    def record(self, step: dict) -> None:
        step = json.loads(json.dumps(step))                   # detach from live objects
        for op in [step.get("op")] + [it.get("op") for it in step.get("items", [])]:
            if op and op.get("tag") == "OpPostCollateral":
                for rc in op.get("receipts", []):
                    rc["expiryOffset"] = rc.pop("expiry") - self.start
                    if all(x["receiptId"] != rc["receiptId"] for x in self.receipts):
                        self.receipts.append(dict(rc, positionId=op["positionId"], post=False))
        self.steps.append(step)

    def to_json(self) -> dict:
        return {"name": self.name, "mode": self.params.mode, "params": params_json(self.params, self.start),
                "setup": {"answer": self.answer, "receipts": self.receipts, "ineligible": self.ineligible},
                "steps": self.steps}


def op_from_json(d: dict, start: int = START) -> P.Op:
    args = {}
    for k, v in d.items():
        if k == "tag":
            continue
        if k == "receipts":
            v = [P.Receipt(x["receiptId"], x["owner"], Decimal(x["hours"]), start + x["expiryOffset"], x["sku"],
                           x.get("passportId", "pp-0001")) for x in v]
        elif k == "holdings":
            v = [tuple(x) for x in v]
        args[k] = v
    return P.Op.make(d["tag"], **args)


def _pool(rec: TraceRecorder) -> RefPool:
    """A ``RefPool`` whose initial print is the trace's ``setup.answer`` (not a step)."""
    r = RefPool(rec.params, answer=rec.answer)
    r.ineligible = set(rec.ineligible)
    r.recorder = rec
    return r


# ============================================================================================
# Scenarios (party names are the Daml World field names)
# ============================================================================================
def f_lend(r: RefPool) -> RefPool:
    """F-LEND: senior1 10,000; junior1 2,000; allocate 12,000; borrower1 posts 1,000 h (30 d) as p1."""
    r.deposit_senior("senior1", U(10_000))
    r.deposit_fl("junior1", U(2_000))
    r.allocate(U(12_000))
    r.post("borrower1", "p1", 1_000, START + 30 * DAY, receipt_id="rc-p1")
    return r


def f_book(r: RefPool, hours: int = M.BOOK_HOURS, loan: int = M.LOANS) -> RefPool:
    """F-BOOK: 8,700 senior; 1,300 first-loss; allocate 10,000; borrower1 posts ``hours`` and borrows."""
    r.deposit_senior("senior1", M.SENIOR)
    r.deposit_fl("junior1", M.FIRST_LOSS)
    r.allocate(M.LOANS)
    r.post("borrower1", "p1", hours, START + 400 * DAY, receipt_id="rc-p1")
    if loan:
        r.borrow("borrower1", "p1", loan)
    return r


def lend_01(rec):   # T-LEND-01/02: borrow exactly to the LLTV limit, one atom more fails
    r = f_lend(_pool(rec))
    r.attempt("borrower1", "OpBorrow", positionId="p1", assets="1932.000001", maxFee="1932.000001")
    r.borrow("borrower1", "p1", U(1_932))


def lend_02(rec):   # T-LEND-03/04: a year of interest, repay in full, collateral back
    r = f_lend(_pool(rec))
    r.borrow("borrower1", "p1", U(1_000))
    r.warp(START + YEAR)
    r.settle()
    r.repay_all("borrower1", "p1")
    r.withdraw_collateral("borrower1", "p1", r.positions["p1"].collateral)


def lend_03(rec):   # T-LEND-05/06/07/08: refusals
    rec.ineligible = ["outsider"]
    r = f_lend(_pool(rec))
    r.borrow("borrower1", "p1", U(1_000))
    r.attempt("borrower1", "OpWithdrawCollateral", positionId="p1", hours="600")
    r.attempt("liquidator1", "OpLiquidate", borrower="borrower1", positionId="p1", seizeHours="1000",
              maxRepay="2000.000000")
    r.attempt("outsider", "OpSeniorDeposit", assets="100.000000")
    r.skip(2 * DAY + 1)
    r.attempt("borrower1", "OpBorrow", positionId="p1", assets="10.000000", maxFee="10.000000")


def lend_04(rec):   # T-LEND-09/10/12: partial liquidation, then a crash first-loss covers
    r = f_lend(_pool(rec))
    r.borrow("borrower1", "p1", U(1_932))
    r.skip(DAY)
    r.publish("2.94400000", emergency=True)              # -20%
    r.liquidate("liquidator1", "borrower1", "p1", hour_atoms=r.positions["p1"].collateral // 2)
    r.skip(DAY)
    r.publish("1.47200000", emergency=True)              # 40% of P0
    r.liquidate("liquidator1", "borrower1", "p1")
    r.settle()
    r.settle()


def lend_05(rec):   # T-LEND-13/14/15 then T-LEND-11 (loss beyond the tranche)
    r = f_lend(_pool(rec))
    r.withdraw_senior("senior1", U(500))                  # idle 0: pulled from the market
    r.deallocate(U(1_000))
    r.attempt("senior1", "OpCuratorAllocate", assets="1.000000")
    r.attempt("senior1", "OpCuratorDeallocate", assets="1.000000")
    r.allocate(U(1_000))
    r.withdraw_fl("junior1", U(1_900))
    r.borrow("borrower1", "p1", U(1_932))
    r.skip(DAY)
    r.publish("0.36800000", emergency=True)              # 10% of P0
    r.liquidate("liquidator1", "borrower1", "p1")
    r.settle()


def fee_01(rec):    # T-FEE-01..04: origination only on growth
    r = f_lend(_pool(rec))
    r.borrow("borrower1", "p1", U(1_000))
    r.repay_all("borrower1", "p1")
    r.borrow("borrower1", "p1", U(1_000))
    r.repay_all("borrower1", "p1")
    r.borrow("borrower1", "p1", U(1_200))
    r.attempt("borrower1", "OpBorrow", positionId="p1", assets="100.000000", maxFee="0.000000")


def fee_02(rec):    # T-FEE-06/07/08/09/11/26: a year of curator fee, late depositor, last lender out
    r = f_lend(_pool(rec))
    r.borrow("borrower1", "p1", U(1_000))
    r.warp(START + YEAR)
    r.settle()
    r.deposit_senior("senior2", U(1_000))
    r.repay_all("borrower1", "p1")
    r.redeem_senior("senior1", r.senior_shares("senior1"))
    r.collect_fees()


def fee_03(rec):    # T-FEE-10: a withdrawal is not a loss (12,397,906)
    r = f_lend(_pool(rec))
    r.borrow("borrower1", "p1", U(1_000))
    r.warp(START + YEAR // 2)
    r.withdraw_senior("senior1", U(1_000))
    r.warp(START + YEAR)
    r.settle()


def fee_04(rec):    # T-FEE-19/20/21/24: licence follows the balance; a withdrawal pays it first
    r = f_lend(_pool(rec))
    r.borrow("borrower1", "p1", U(1_000))
    r.warp(START + 73 * DAY)
    r.repay_all("borrower1", "p1")
    r.warp(START + 146 * DAY)
    r.publish(P0)
    r.borrow("borrower1", "p1", U(1_500))
    r.warp(START + 219 * DAY)
    r.pay_licence("anyone")
    r.pay_licence("anyone")
    r.skip(DAY)
    r.treasury_withdraw(U(4))


def fee_05(rec):    # T-FEE-22/23: six years of licence against five dollars of cash
    r = f_lend(_pool(rec))
    r.borrow("borrower1", "p1", U(1_000))
    r.warp(START + 6 * YEAR)
    r.pay_licence()
    r.attempt("treasury", "OpTreasuryWithdraw", assets="0.000001")
    r.attempt("senior1", "OpTreasuryWithdraw", assets="0.000001")


def fee_06(rec):    # T-FEE-13/14: interest that refills a senior loss pays no fee
    r = f_lend(_pool(rec))
    r.borrow("borrower1", "p1", U(1_932))
    r.redeem_fl("junior1", r.fl_shares("junior1"))
    r.skip(1)
    r.publish("1.47200000", emergency=True)
    r.liquidate("liquidator1", "borrower1", "p1")
    r.settle()
    shortfall = r.state.vault.highWater - r.senior_total()
    r.donate("anyone", shortfall // 2)
    r.settle()
    r.donate("anyone", shortfall // 2 + U(100))
    r.settle()


def _model(bps):
    def scenario(rec):
        r = f_book(_pool(rec))
        r.warp(START + YEAR)
        if bps:
            M.lose_on_liquidation(r, M.LOANS * bps // 10_000)
        r.settle()
    return scenario


def _crash(keep_pct):
    def scenario(rec):
        r = f_book(_pool(rec), hours=M.CRASH_HOURS)
        r.skip(1)
        r.publish(M.answer_text(M.P0_ATOMS * keep_pct // 100), emergency=True)
        r.liquidate("liquidator1", "borrower1", "p1")
        r.settle()
    return scenario


def _inv(seed):
    def scenario(rec):
        INV.run(seed, 64, oracle="feed", recorder=rec, check_every=0, effective=True)
    return scenario


def s6(rec):        # T-S6: the 7 November Solidity S6, at cent precision
    r = _pool(rec)
    r.deposit_senior("senior1", U(20_000))
    r.deposit_fl("junior1", U(2_250))
    r.treasury_fund(U(750))
    r.treasury_coinvest(U(750))
    r.allocate(U(23_000))
    r.post("borrower1", "p1", 1_000, START + 20 * DAY, receipt_id="rc-p1")
    r.borrow("borrower1", "p1", s6_amount(r.max_borrow("p1")))
    r.post("borrower2", "p2", 10_000, START + 60 * DAY, receipt_id="rc-p2")
    r.borrow("borrower2", "p2", s6_amount(r.max_borrow("p2")))
    r.skip(DAY)
    r.settle()
    r.repay_all("borrower2", "p2")
    r.settle()
    r.skip(DAY)
    r.settle()
    try:
        r.publish(S6_CRASH_ANSWER)
    except LabsError:
        pass
    r.publish(S6_CRASH_ANSWER, emergency=True)
    r.liquidate("liquidator1", "borrower1", "p1")
    r.settle()


S6_ANSWER = "3.65342900"
S6_CRASH_ANSWER = "1.46137160"            # 40% of 3.65342900 (shown as 1.4614 in the S6 notes)


def s6_amount(limit: int) -> int:
    """98% of a limit, rounded to the cent (half up), as the S6 borrowers drew."""
    return (limit * 98 // 100 + 5_000) // 10_000 * 10_000


def fly_thin_year(rec):    # T-FLY-08: half lent, a thin year is made up before first-loss earns
    r = f_book(_pool(rec), loan=U(5_000))
    r.warp(START + YEAR)
    r.settle()
    r.publish(P0)
    r.borrow("borrower1", "p1", U(4_400))
    r.warp(START + YEAR + 30 * DAY)
    r.settle()
    r.warp(START + 2 * YEAR)
    r.settle()


def fly_settle_final(rec):  # T-FLY-06/09: seniors compound at settlement (139.20, x1.016)
    r = f_book(_pool(rec))
    r.warp(START + 73 * DAY)
    r.settle()
    r.warp(START + 146 * DAY)
    r.settle()


def fly_wipe(rec):          # T-FLY-13/14/15/16/17: loss beyond first-loss, clear, new money
    r = f_book(_pool(rec))
    r.attempt("anyone", "OpClearWorthless")
    r.skip(1)
    M.lose_on_liquidation(r, U(2_000))
    r.clear_worthless()
    r.deposit_fl("senior2", U(1_000))
    r.settle()


def fly_repaid(rec):        # T-FLY-28: after repay junior redeems 1,684, lender 9,396
    r = f_book(_pool(rec))
    r.warp(START + YEAR)
    r.repay_all("borrower1", "p1")
    r.redeem_fl("junior1", r.fl_shares("junior1"))
    r.redeem_senior("senior1", r.senior_shares("senior1"))
    r.collect_fees()


def fly_coinvest(rec):      # T-FLY-35/39: Labs' 25% co-investment, 96 of 384, then 71.00 of 284
    r = _pool(rec)
    r.deposit_senior("senior1", M.SENIOR)
    r.deposit_fl("junior1", M.FIRST_LOSS * 3 // 4)
    r.treasury_fund(M.FIRST_LOSS // 4)
    r.treasury_coinvest(M.FIRST_LOSS // 4)
    r.allocate(M.LOANS)
    r.post("borrower1", "p1", M.BOOK_HOURS, START + 400 * DAY, receipt_id="rc-p1")
    r.borrow("borrower1", "p1", M.LOANS)
    r.warp(START + YEAR)
    M.lose_on_liquidation(r, M.LOANS // 100)
    r.settle()
    r.treasury_redeem_fl(r.fl_shares("treasury"))


def batch_mixed(rec):       # T-BATCH-01/08/09/10: one Lenient batch of mixed classes and quotas
    r = f_lend(_pool(rec))
    t = r.now
    items = [r.item("borrower1", "OpRepay", positionId="p1", assets="1.000000"),
             r.item("senior2", "OpSeniorDeposit", assets="500.000000"),
             r.item("junior1", "OpFirstLossDeposit", assets="100.000000"),
             r.item("borrower1", "OpBorrow", positionId="p1", assets="300.000000", maxFee="300.000000"),
             r.item("senior1", "OpSeniorWithdraw", assets="100.000000")]
    items.extend(r.item("anyone", "OpSettle") for _ in range(6))
    items[-2] = dataclasses.replace(items[-2], deadline=t - 1)
    r.batch(items, "Lenient")


LIFE_ANSWERS = ["3.70000000", "3.66000000", "3.72000000", "3.69000000", "3.64000000", "3.68000000"]


def life_01(rec):           # a 24-month book: monthly prints and settles, licence, flows in and out
    r = _pool(rec)
    r.deposit_senior("senior1", U(20_000))
    r.deposit_senior("senior2", U(5_000))
    r.deposit_fl("junior1", U(2_500))
    r.deposit_fl("junior2", U(1_250))
    r.allocate(U(28_750))
    r.post("borrower1", "p1", 8_000, START + 400 * DAY, receipt_id="rc-p1")
    r.post("borrower2", "p2", 6_000, START + 400 * DAY, receipt_id="rc-p2")
    r.borrow("borrower1", "p1", U(12_000))
    r.borrow("borrower2", "p2", U(9_000))
    for month in range(1, 25):
        r.skip(30 * DAY)
        r.publish(LIFE_ANSWERS[month % len(LIFE_ANSWERS)])
        r.settle()
        if month % 3 == 0:
            r.pay_licence()
        if month % 2 == 0:
            r.repay("borrower2", "p2", U(500))
        else:
            r.borrow("borrower2", "p2", U(400))
        if month % 4 == 0:
            r.deposit_senior("senior2", U(1_000))
            r.redeem_fl("junior2", r.fl_shares("junior2") // 4)
        if month % 6 == 0:
            r.collect_fees()
    r.repay_all("borrower1", "p1")
    r.repay_all("borrower2", "p2")
    r.settle()


def batch_items(r: RefPool) -> List[P.Item]:
    """Twelve mixed items in class order (T-BATCH-01), all requested at ``r.now``."""
    fl_sh = r.fl_shares("junior1") // 10
    return [r.item("borrower1", "OpRepay", positionId="p1", assets="100.000000"),
            r.item("senior2", "OpSeniorDeposit", assets="1000.000000"),
            r.item("junior2", "OpFirstLossDeposit", assets="200.000000"),
            r.item("anyone", "OpDonate", assets="1.000000"),
            r.item("curator", "OpCuratorAllocate", assets="1000.000000"),
            r.item("curator", "OpCuratorDeallocate", assets="100.000000"),
            r.item("borrower1", "OpBorrow", positionId="p1", assets="200.000000", maxFee="200.000000"),
            r.item("senior1", "OpSeniorWithdraw", assets="300.000000"),
            r.item("junior1", "OpFirstLossRedeem", shares=atoms_to_shares(fl_sh)),
            r.item("anyone", "OpSettle"),
            r.item("anyone", "OpPayLicence"),
            r.item("senior1", "OpSettle")]


def _batch_prelude(r: RefPool) -> RefPool:
    f_lend(r)
    r.borrow("borrower1", "p1", U(1_000))
    r.skip(30 * DAY)
    r.publish(P0)
    return r


def batch_seq_many(rec):    # T-BATCH-01, batch side: the twelve items as one Strict batch
    r = _batch_prelude(_pool(rec))
    r.batch(batch_items(r), "Strict")


def batch_seq_one(rec):     # T-BATCH-01, sequential side: the same items as twelve batches
    r = _batch_prelude(_pool(rec))
    for it in batch_items(r):
        r.batch([it], "Strict")


def fly_no_first_loss(rec):  # T-FLY-24: no first-loss, lender 11,080; a new tranche takes nothing
    r = _pool(rec)
    r.deposit_senior("senior1", M.LOANS)
    r.allocate(M.LOANS)
    r.post("borrower1", "p1", M.BOOK_HOURS, START + 400 * DAY, receipt_id="rc-p1")
    r.borrow("borrower1", "p1", M.LOANS)
    r.warp(START + YEAR)
    r.deposit_fl("junior1", M.FIRST_LOSS)
    r.settle()


def fly_dust(rec):          # T-FLY-25/26: the last first-loss holder leaves; dust goes back to seniors
    r = f_book(_pool(rec))
    r.warp(START + YEAR)
    r.repay_all("borrower1", "p1")
    r.settle()
    r.redeem_fl("junior1", r.fl_shares("junior1"))
    r.settle()


def fly_next_senior(rec):   # T-FLY-29: after the last senior leaves, the next starts at par
    r = f_book(_pool(rec))
    r.warp(START + YEAR)
    r.repay_all("borrower1", "p1")
    r.redeem_senior("senior1", r.senior_shares("senior1"))
    r.collect_fees()
    r.deposit_senior("senior2", U(1_000))


def fly_late(rec):          # T-FLY-23: a late first-loss investor cannot catch past earnings
    r = f_book(_pool(rec))
    r.warp(START + 182 * DAY)
    r.deposit_fl("senior2", U(1_000))
    r.settle()


SCENARIOS: Dict[str, Callable] = {
    "lend_01": lend_01, "lend_02": lend_02, "lend_03": lend_03, "lend_04": lend_04, "lend_05": lend_05,
    "fee_01": fee_01, "fee_02": fee_02, "fee_03": fee_03, "fee_04": fee_04, "fee_05": fee_05, "fee_06": fee_06,
    "fly_model_base": _model(100), "fly_model_bear": _model(300), "fly_model_bull": _model(50),
    "fly_model_noloss": _model(0),
    "crash_31": _crash(69), "crash_35": _crash(65), "crash_40": _crash(60), "crash_50": _crash(50),
    "crash_60": _crash(40),
    **{f"inv_{i}": _inv(i) for i in range(8)},
    "s6": s6,
    "fly_thin_year": fly_thin_year, "fly_settle_final": fly_settle_final, "fly_wipe": fly_wipe,
    "fly_repaid": fly_repaid, "fly_coinvest": fly_coinvest, "batch_mixed": batch_mixed,
    "fly_no_first_loss": fly_no_first_loss, "fly_dust": fly_dust, "fly_next_senior": fly_next_senior,
    "fly_late": fly_late, "life_01": life_01, "batch_seq_many": batch_seq_many, "batch_seq_one": batch_seq_one,
}

_SPECIAL = {f"inv_{i}": dict(params=INV.handler_params(feed=True), answer=INV._answer(INV.FEED_ONE)) for i in range(8)}
_SPECIAL["s6"] = dict(answer=S6_ANSWER)


def build(name: str) -> dict:
    """Run one scenario with a recorder and return its trace JSON object."""
    rec = TraceRecorder(name, **_SPECIAL.get(name, {}))
    SCENARIOS[name](rec)
    return rec.to_json()


def dumps(trace: dict) -> str:
    """Deterministic text: sorted keys, LF line endings, trailing newline."""
    return json.dumps(trace, sort_keys=True, indent=1, ensure_ascii=True) + "\n"


def write_all(directory: str) -> List[str]:
    """Write every trace in ``SCENARIOS`` to ``directory/trace_<name>.json``; returns the paths."""
    os.makedirs(directory, exist_ok=True)
    paths = []
    for name in SCENARIOS:
        path = os.path.join(directory, f"trace_{name}.json")
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(dumps(build(name)))
        paths.append(path)
    return paths


# ============================================================================================
# Replay (the Python half of T-PAR; the Daml half is generated by E1)
# ============================================================================================
def replay(trace: dict, start: int = START) -> List[str]:
    """Re-run a trace from its JSON alone and compare every ``expect``. Returns mismatches."""
    p = params_from_json(trace["params"], start)
    r = RefPool(p, start=start, answer=trace["setup"]["answer"])
    r.ineligible = set(trace["setup"].get("ineligible", []))
    bad: List[str] = []

    def check(i, label, got, want):
        if got != want:
            bad.append(f"step {i} {label}: got {got!r} want {want!r}")

    for i, st in enumerate(trace["steps"]):
        if start + st["t"] > r.now:
            r.warp(start + st["t"])
        exp = st["expect"]
        try:
            if st["kind"] == "publish":
                r.publish(st["answer"], emergency=st["emergency"])
                check(i, "ok", True, exp["ok"])
                continue
            if st["kind"] in ("intent", "housekeeping"):
                items = [P.Item(st["requester"], op_from_json(st["op"], start), f"x{i:05d}", r.now, None)]
                res = r.batch(items, "Strict")
                check(i, "ok", True, exp["ok"])
                check(i, "fill", res.outcomes[0].fill.outcome_json(), exp.get("fill"))
            else:
                items = [P.Item(it["requester"], op_from_json(it["op"], start), it["intentId"],
                                None if it["requestedAt"] is None else start + it["requestedAt"],
                                None if it["deadline"] is None else start + it["deadline"]) for it in st["items"]]
                res = r.batch(items, st["mode"])
                check(i, "ok", True, exp["ok"])
                got = [{"ref": o.ref, "filled": o.filled,
                        **({"fill": o.fill.outcome_json()} if o.filled else
                           {"error": o.rejection.error_id, "meta": o.rejection.meta_dict})} for o in res.outcomes]
                check(i, "outcomes", got, exp.get("outcomes"))
            check(i, "state", P.state_json(r.state, r.positions, start), exp.get("state"))
        except LabsError as e:
            check(i, "error", (False, e.error_id, e.meta), (exp["ok"], exp.get("error"), exp.get("meta")))
    return bad
