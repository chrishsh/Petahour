"""Liquidator bot mock (BUILD_SPEC d.5; the monitor half is in test_monitor_liquidator, stage E2.3b).

The bot reads only ``LiquidationOpportunity`` and its own holdings; its seize amount and
``maxRepay = reference repaid + 0.5%`` agree with ``reference.pool``'s OpLiquidate; the
minimum-restoring-health strategy really restores health; budget and cash caps hold; crash mode
tops up a standing bid instead of submitting one intent per position.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from petahour_canton.atoms import atoms_to_hours
from petahour_canton.config import DAY, START
from petahour_canton.ledger import templates as T
from petahour_canton.ledger.api import CreateCommand, Event, Submission
from petahour_canton.mocks.liquidator import ALLOWED_TEMPLATES, LiquidatorBot, Opportunity, implied_price36
from petahour_canton.reference import pool as P
from petahour_canton.reference.harness import RefPool, U
from petahour_canton.sim.canton import CantonSim
from petahour_canton.sim.clock import iso
from petahour_canton.sim.fixtures import cash_world


def _crashed_pool(crash: str, emergency: bool = True) -> RefPool:
    """One borrower at 98% of a 1,000 h limit at 3.68, then a print of ``crash``."""
    r = RefPool(answer="3.68")
    r.deposit_senior("senior1", U(20_000))
    r.deposit_fl("junior1", U(2_250))
    r.allocate(U(20_000))
    r.post("borrower1", "p1", 1_000, START + 20 * DAY, receipt_id="rc-p1")
    r.borrow("borrower1", "p1", r.max_borrow("p1") * 98 // 100)
    r.skip(60)
    r.publish(crash, emergency=emergency)
    return r


def _opportunity(r: RefPool, cid: str = "00opp1", liquidators=("liq1",)) -> Opportunity:
    """The figures ``Monitor_Flag`` would put on the ledger (Daml units: atoms, hours)."""
    pos = r.positions["p1"]
    args = {"borrower": "borrower1", "positionId": "p1", "debt": str(r.debt("p1")),
            "collateralHours": str(atoms_to_hours(pos.collateral)), "maxBorrow": str(r.max_borrow("p1")),
            "flaggedAt": r.now, "quoteRoundId": 2, "liquidators": list(liquidators)}
    return Opportunity.from_event(Event("created", cid, T.LIQUIDATION_OPPORTUNITY, args))


class RecordingSubmitter:
    def __init__(self):
        self.intents, self.bids = [], []

    def submit_liquidation(self, liquidator, op):
        self.intents.append((liquidator, op))

    def top_up_bid(self, liquidator, amount, max_repay_per_fill, max_price_per_hour):
        self.bids.append((liquidator, amount, max_repay_per_fill, max_price_per_hour))


class FakeLedger:
    """An ACS that answers per party and records every query."""

    def __init__(self, contracts):
        self.contracts, self.queries = contracts, []

    def active_contracts(self, parties, template_ids=None, at_offset=None):
        self.queries.append((tuple(parties), tuple(template_ids or ())))
        return [e for e in self.contracts if (template_ids is None or e.template_id in template_ids)
                and set(parties) & set(e.witnesses)]


# --- arithmetic parity with reference.pool -----------------------------------------------------------

def test_seize_all_matches_reference_repaid_and_buffer():
    r = _crashed_pool("1.4614")                                   # S6-sized crash: bad debt
    opp = _opportunity(r)
    bot = LiquidatorBot("liq1", "100000")
    plan = bot.plan(opp, answer="1.4614")
    assert plan.seize_hour_atoms == r.positions["p1"].collateral   # all collateral
    assert plan.max_repay_atoms == -(-plan.expected_repaid_atoms * 10_050 // 10_000)   # +0.5%, rounded up
    assert not plan.restores_health
    implied = bot.plan(opp)                                       # price implied by maxBorrow
    assert abs(implied.expected_repaid_atoms - plan.expected_repaid_atoms) <= 2
    f = r.liquidate("liq1", "borrower1", "p1", hour_atoms=plan.seize_hour_atoms, max_repay=implied.max_repay_atoms)
    assert f.repaid == plan.expected_repaid_atoms                 # exactly the pool's own computation
    assert f.repaid <= implied.max_repay_atoms and f.refund == implied.max_repay_atoms - f.repaid
    assert f.badDebt > 0                                          # the collateral did not cover the debt
    op = implied.op()
    assert op == {"tag": "OpLiquidate", "borrower": "borrower1", "positionId": "p1",
                  "seizeHours": op["seizeHours"], "maxRepay": op["maxRepay"]}
    assert Decimal(op["maxRepay"]) == implied.max_repay and Decimal(op["seizeHours"]) == Decimal(1000)
    assert implied.ledger_op().tag == "OpLiquidate"


def test_implied_price_is_close_to_oracle_price():
    r = _crashed_pool("2.50")
    opp = _opportunity(r)
    exact = r.quote().price36
    assert abs(implied_price36(opp, r.p) - exact) * 10**6 <= exact                  # within 1 ppm


def test_min_health_seize_restores_health():
    r = _crashed_pool("3.30", emergency=False)                    # a 10% drop: partially liquidatable
    opp = _opportunity(r)
    assert not P.healthy(r.positions["p1"], r.state.market, r.env(), r.now)
    bot = LiquidatorBot("liq1", "100000", strategy="min_health")
    plan = bot.plan(opp, answer="3.30")
    C = r.positions["p1"].collateral
    assert 0 < plan.seize_hour_atoms < C and plan.restores_health
    # about (debt - maxBorrow) / (P x (1/I - LLTV)) ~ 221 h
    assert Decimal(200) < plan.seize_hours < Decimal(240)
    f = r.liquidate("liq1", "borrower1", "p1", hour_atoms=plan.seize_hour_atoms, max_repay=plan.max_repay_atoms)
    assert f.repaid == plan.expected_repaid_atoms and f.badDebt == 0
    assert P.healthy(r.positions["p1"], r.state.market, r.env(), r.now)
    # one GPU-hour less would not have been enough
    r2 = _crashed_pool("3.30", emergency=False)
    short = plan.seize_hour_atoms - 10**18
    r2.liquidate("liq1", "borrower1", "p1", hour_atoms=short, max_repay=plan.max_repay_atoms)
    assert not P.healthy(r2.positions["p1"], r2.state.market, r2.env(), r2.now)


def test_budget_caps_the_offer():
    r = _crashed_pool("1.4614")
    opp = _opportunity(r)
    full = LiquidatorBot("liq1", "100000").plan(opp, answer="1.4614")
    small = LiquidatorBot("liq1", "500").plan(opp, answer="1.4614")
    assert small.max_repay_atoms <= U(500) < full.max_repay_atoms
    assert 0 < small.seize_hour_atoms < full.seize_hour_atoms
    f = r.liquidate("liq1", "borrower1", "p1", hour_atoms=small.seize_hour_atoms, max_repay=small.max_repay_atoms)
    assert f.repaid == small.expected_repaid_atoms
    assert LiquidatorBot("liq1", "0").plan(opp) is None
    with pytest.raises(ValueError):
        LiquidatorBot("liq1", "1", strategy="greedy")


# --- what the bot may see ------------------------------------------------------------------------------

def test_reads_only_opportunities_and_own_holdings():
    r = _crashed_pool("1.4614")
    opp = _opportunity(r)
    a = {"borrower": opp.borrower, "positionId": "p1", "debt": str(opp.debt_atoms), "collateralHours": "1000",
         "maxBorrow": str(opp.max_borrow_atoms), "flaggedAt": START, "liquidators": ["liq1"]}
    ledger = FakeLedger([
        Event("created", "00opp", T.LIQUIDATION_OPPORTUNITY, a, witnesses=["ops", "monitor", "liq1"]),
        Event("created", "00pos", T.LOAN_POSITION, {"owner": "borrower1"}, witnesses=["ops", "borrower1"]),
        Event("created", "00cash", T.USDCX_HOLDING, {"owner": "liq1", "amount": "5000.000000", "lock": None},
              witnesses=["liq1"]),
        Event("created", "00lock", T.USDCX_HOLDING, {"owner": "liq1", "amount": "70.000000",
                                                    "lock": {"holder": "ops"}}, witnesses=["liq1"])])
    bot, sub = LiquidatorBot("liq1", "100000"), RecordingSubmitter()
    plans = bot.run(ledger, sub)
    assert len(plans) == 1 and len(sub.intents) == 1
    assert {q[0] for q in ledger.queries} == {("liq1",)}                         # only its own party
    assert {t for q in ledger.queries for t in q[1]} <= ALLOWED_TEMPLATES
    assert T.LOAN_POSITION not in ALLOWED_TEMPLATES
    with pytest.raises(PermissionError):
        bot._acs(ledger, T.LOAN_POSITION)
    assert bot.cash_on_hand(ledger) == Decimal("5000.000000")                    # the locked 70 is excluded
    assert bot.run(ledger, sub) == [] and len(sub.intents) == 1                   # acted on once


def test_cash_limit_and_crash_mode():
    r = _crashed_pool("1.4614")
    opp = _opportunity(r)
    a = {"borrower": "borrower1", "positionId": "p1", "debt": str(opp.debt_atoms), "collateralHours": "1000",
         "maxBorrow": str(opp.max_borrow_atoms), "flaggedAt": START, "liquidators": ["liq1"]}
    b = dict(a, borrower="borrower2", positionId="p2", flaggedAt=START + 1)
    opps = [Event("created", "00o1", T.LIQUIDATION_OPPORTUNITY, a, witnesses=["liq1"]),
            Event("created", "00o2", T.LIQUIDATION_OPPORTUNITY, b, witnesses=["liq1"])]
    broke = FakeLedger(list(opps))
    assert LiquidatorBot("liq1", "100000").run(broke, RecordingSubmitter()) == []          # no cash, no offer
    rich = FakeLedger(opps + [Event("created", "00c", T.USDCX_HOLDING,
                                    {"owner": "liq1", "amount": "100000.000000", "lock": None}, witnesses=["liq1"])])
    bot, sub = LiquidatorBot("liq1", "100000"), RecordingSubmitter()
    plans = bot.run(rich, sub, crash_mode=True, answer="1.4614")
    assert len(plans) == 2 and sub.intents == [] and len(sub.bids) == 1
    who, amount, per_fill, price = sub.bids[0]
    assert who == "liq1" and amount == sum(p.max_repay for p in plans) and per_fill == plans[0].max_repay
    assert price >= plans[0].price_per_hour and price.as_tuple().exponent == -6
    assert bot.remaining_atoms == U(100_000) - sum(p.max_repay_atoms for p in plans)
    bot.refund(plans[0].max_repay - plans[0].expected_repaid)
    assert bot.remaining_atoms == U(100_000) - plans[0].expected_repaid_atoms - plans[1].max_repay_atoms


def test_simulated_ledger_shows_opportunities_only_to_listed_liquidators():
    sim = CantonSim("poc")
    ops = sim.allocate_party("pool-ops-liqmocktest", participant="P-U1")
    mon = sim.allocate_party("monitor-liqmocktest", participant="P-U1")
    liq1 = sim.allocate_party("liquidator1-liqmocktest", participant="P-U1")
    liq2 = sim.allocate_party("liquidator2-liqmocktest", participant="P-U2")
    cash_world(sim, [liq1], mint="5000.000000", prefix="liqmock")
    r = _crashed_pool("1.4614")
    opp = _opportunity(r)
    sim.submit(Submission(act_as=[ops], commands=[CreateCommand(T.LIQUIDATION_OPPORTUNITY, {
        "ops": ops, "monitor": mon, "liquidators": [liq1], "poolId": {"sku": "B200", "bucket": "2027Q1"},
        "borrower": "borrower1-party", "positionId": "p1", "positionCid": "00position", "debt": str(opp.debt_atoms),
        "collateralHours": "1000.0", "maxBorrow": str(opp.max_borrow_atoms), "flaggedAt": iso(sim.clock.now_us),
        "quoteRoundId": 2})]))
    s1, s2 = RecordingSubmitter(), RecordingSubmitter()
    plans = LiquidatorBot(liq1, "5000").run(sim, s1)
    assert len(plans) == 1 and s1.intents[0][1]["borrower"] == "borrower1-party"
    assert LiquidatorBot(liq2, "5000", limit_to_cash=False).run(sim, s2) == [] and s2.intents == []
    assert plans[0].max_repay_atoms <= U(5000)
