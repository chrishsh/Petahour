"""T-S6: the 7 November Solidity S6 scenario, replayed on the Python reference at cent precision.

S6 is the demo's crash day: a 20,000 senior / 3,000 first-loss pool (Labs co-invests 25% of the
first-loss), two borrowers at 98% of their limits, a day of interest, then the TCPI prints 60%
lower. A normal print that far away is refused (DeviationTooLarge, 6,000 bps); the federation's
emergency print is accepted, and the liquidator takes all of p1 in one transaction.

BUILD_SPEC c.1: S6 is asserted at cent precision (half a cent either way); its Solidity
timestamps are not reproduced to the second.
"""

from __future__ import annotations

import pytest

from petahour_canton.config import DAY, START
from petahour_canton.errors import LabsError
from petahour_canton.reference import pool as P
from petahour_canton.reference import traces as T
from petahour_canton.reference.harness import RefPool, U

HALF_CENT = 5_000   # atoms


def at_cents(value_atoms: int, pin: str) -> bool:
    return abs(value_atoms - U(pin)) <= HALF_CENT


@pytest.fixture(scope="module")
def s6():
    """Run S6 once, recording every value the c.2 T-S6 list pins."""
    out = {}
    r = RefPool(answer=T.S6_ANSWER)
    # 1. deposits: senior 20,000; first-loss 2,250 + Labs co-invest 750 (25%); allocate 23,000
    r.deposit_senior("senior1", U(20_000))
    r.deposit_fl("junior1", U(2_250))
    r.treasury_fund(U(750))
    r.treasury_coinvest(U(750))
    r.allocate(U(23_000))
    # 2./3. two borrowers at 98% of their limits
    r.post("borrower1", "p1", 1_000, START + 20 * DAY, receipt_id="rc-p1")
    out["limit1"] = r.max_borrow("p1")
    f1 = r.borrow("borrower1", "p1", T.s6_amount(out["limit1"]))
    out["borrow1"], out["fee1"] = f1.assetsOut + f1.fee, f1.fee
    r.post("borrower2", "p2", 10_000, START + 60 * DAY, receipt_id="rc-p2")
    f2 = r.borrow("borrower2", "p2", T.s6_amount(r.max_borrow("p2")))
    out["borrow2"] = f2.assetsOut + f2.fee
    m = r.state.market
    out["util_bp10"] = (m.tBA * 10_000 + m.tSA // 2) // m.tSA        # tenths of a percent x 10
    # 4. one day, then settle
    base = dict(senior=r.senior_value("senior1"), fl=r.fl_claim(), cur=r.curator_value(),
                labs=r.fl_value("treasury"), tsa=m.tSA)
    r.skip(DAY)
    out["interest"] = P.view_sa(r.state.market, r.p, r.now) - base["tsa"]
    r.settle()
    out["curator"] = r.curator_value() - base["cur"]
    out["seniors"] = r.senior_value("senior1") - base["senior"]
    out["fl"] = r.fl_claim() - base["fl"]
    out["labs"] = r.fl_value("treasury") - base["labs"]
    out["licence"] = r.licence_accrued()
    # 5. borrower2 repays; settle; a thin day
    r.repay_all("borrower2", "p2")
    r.settle()
    fl1 = r.fl_claim()
    r.skip(DAY)
    r.settle()
    out["thin_day_fl"] = r.fl_claim() - fl1
    # 6. prints
    try:
        r.publish(T.S6_CRASH_ANSWER)
        out["normal_print"] = None
    except LabsError as exc:
        out["normal_print"] = exc
    r.publish(T.S6_CRASH_ANSWER, emergency=True)
    # 7. liquidate all of p1
    out["senior_before"] = r.senior_value("senior1")
    out["fl_before"], labs_before = r.fl_claim(), r.fl_value("treasury")
    f = r.liquidate("liquidator1", "borrower1", "p1")
    out["repaid"], out["bad"] = f.repaid, f.badDebt
    out["bad_total_same_tx"] = r.state.market.badDebtTotal
    out["senior_after_liq"] = r.senior_value("senior1")
    r.settle()
    out["senior_after_settle"] = r.senior_value("senior1")
    out["fl_after"] = r.fl_claim()
    out["labs_loss"] = labs_before - r.fl_value("treasury")
    out["pool"] = r
    return out


def test_s6_setup_pins(s6):
    assert at_cents(s6["limit1"], "1918.05")
    assert s6["borrow1"] == U("1879.69") and at_cents(s6["fee1"], "9.40")
    assert s6["borrow2"] == U("18796.89")
    assert round(s6["util_bp10"] / 100, 1) == 89.9                   # 89.9% utilisation


def test_s6_one_day_pins(s6):
    for key, pin in (("interest", "6.7979"), ("curator", "0.6798"), ("seniors", "4.3843"), ("fl", "1.7338"),
                     ("labs", "0.4335"), ("licence", "0.0566")):
        assert at_cents(s6[key], pin), (key, s6[key], pin)
    assert s6["thin_day_fl"] == 0, "after the repay, a thin day pays first-loss nothing"


def test_s6_print_pins(s6):
    e = s6["normal_print"]
    assert isinstance(e, LabsError) and e.error_id == "labs/DeviationTooLarge" and e.meta["bps"] == "6000"
    assert T.S6_CRASH_ANSWER == "1.46137160"          # 40% of 3.65342900, shown as 1.4614


def test_s6_liquidation_pins(s6):
    assert at_cents(s6["repaid"], "1089.45") and at_cents(s6["bad"], "791.47")
    assert s6["bad_total_same_tx"] == s6["bad"], "bad debt is booked in the liquidation transaction"
    assert at_cents(s6["senior_before"], "20004.94")
    assert at_cents(s6["senior_after_liq"], "20004.94") and at_cents(s6["senior_after_settle"], "20004.94")
    assert at_cents(s6["fl_before"], "3001.73") and at_cents(s6["fl_after"], "2210.26")
    assert at_cents(s6["labs_loss"], "197.87")


def test_s6_trace_scenario_matches(s6):
    """The ``s6`` trace (what Daml's Test.Traces replays) ends in the same state as this run."""
    trace = T.build("s6")
    last = trace["steps"][-1]["expect"]["state"]
    r = s6["pool"]
    assert last == P.state_json(r.state, r.positions, r.start)
