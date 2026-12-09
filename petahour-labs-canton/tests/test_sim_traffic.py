"""Traffic metering and cost in the simulator (BUILD_SPEC d.4 "Traffic", ADR 9, R-N04).

Each submitted transaction is metered with the fitted model

    bytes = A + sum over views (B + C x payload) x (1 + D x (recipients - 1))

and priced at US$60/MB. The fit reproduces the three measured anchors (4,448 B preapproved
transfer, 8,554 B propose-and-accept, about 8.4 KB on the 13-SV MainNet shape) within 10%.
``annual_cost`` reproduces the ADR 9.3 table exactly.
"""

from __future__ import annotations

import pytest

from petahour_canton.config import FREE_BYTES_PER_20MIN, TRAFFIC_USD_PER_MB
from petahour_canton.errors import TransportError
from petahour_canton.ledger import templates as T
from petahour_canton.ledger.api import ExerciseCommand, Submission
from petahour_canton.sim import CantonSim
from petahour_canton.sim import fixtures as F
from petahour_canton.sim import traffic as TR

ANCHORS = {"preapproved": TR.ANCHOR_PREAPPROVED, "propose_accept": TR.ANCHOR_PROPOSE_ACCEPT,
           "mainnet_cc": TR.ANCHOR_MAINNET_CC}


@pytest.fixture(scope="module")
def shapes():
    return F.calibration_runs()


def test_fit_is_frozen_with_a_date():
    p = TR.FIT
    assert p.fit_date == "2026-12-08"
    assert min(p.A, p.B, p.C, p.D) >= 0                      # non-negative least squares
    assert p.A > 0 and p.C > 0 and p.D > 0


def test_anchors_within_ten_percent(shapes):
    for name, txs in shapes.items():
        got = sum(TR.tx_bytes(tx) for tx in txs)
        assert abs(got - ANCHORS[name]) <= 0.10 * ANCHORS[name], (name, got)


def test_simulator_meters_the_anchor_bytes():
    sim = CantonSim("poc")
    alice = sim.allocate_party("alice", participant="P-U1")
    bob = sim.allocate_party("bob", participant="P-U2")
    cash = F.cash_world(sim, [alice, bob])
    before = sim.traffic.report("P-U1")["bytes"]
    r = F.transfer_preapproved(sim, cash, alice, bob, "100.000000", "traffic-1")
    assert r.bytes_estimate == r.paid_traffic_cost
    assert sim.traffic.report("P-U1")["bytes"] - before == r.bytes_estimate
    assert abs(r.bytes_estimate - TR.ANCHOR_PREAPPROVED) <= 0.10 * TR.ANCHOR_PREAPPROVED


def test_refit_reproduces_frozen_constants(shapes):
    p = TR.fit([shapes["preapproved"], shapes["propose_accept"], shapes["mainnet_cc"]],
               [ANCHORS["preapproved"], ANCHORS["propose_accept"], ANCHORS["mainnet_cc"]], fit_date="2026-12-08")
    for k in "ABCD":
        assert getattr(p, k) == pytest.approx(getattr(TR.FIT, k), rel=1e-3, abs=1e-3), k


def test_more_recipients_cost_more():
    assert TR.tx_bytes([(1000, 15)]) > TR.tx_bytes([(1000, 3)]) > TR.tx_bytes([(1000, 1)])
    assert TR.tx_bytes([(2000, 2)]) > TR.tx_bytes([(1000, 2)])


def test_price_is_sixty_usd_per_mb():
    assert TRAFFIC_USD_PER_MB == 60.0
    assert TR.cost_usd(1_000_000) == pytest.approx(60.0)
    assert TR.cost_usd(TR.ANCHOR_PREAPPROVED) == pytest.approx(0.26688)


def test_free_tier_tracked_separately():
    assert FREE_BYTES_PER_20MIN == 200_000
    m = TR.TrafficMeter()
    m.record("P-L", 150_000, 0)
    m.record("P-L", 100_000, 60)                 # same 20-minute window: 50,000 B free, 50,000 B billable
    m.record("P-L", 10_000, 1200)                # next window: free again
    rep = m.report("P-L")
    assert rep["bytes"] == 260_000
    assert rep["cost_usd"] == pytest.approx(TR.cost_usd(260_000))         # the headline cost ignores the tier
    assert rep["free_tier_bytes"] == 210_000
    assert rep["billable_bytes_after_free_tier"] == 50_000


def test_rejected_transactions_still_pay():
    """A transaction rejected in phase 2 was sequenced, so its submitter paid for it."""
    sim = CantonSim("poc")
    alice = sim.allocate_party("alice", participant="P-U1")
    bob = sim.allocate_party("bob", participant="P-U2")
    cash = F.cash_world(sim, [alice, bob])
    n = sim.traffic.report("P-U1")["tx_count"]
    with pytest.raises(TransportError):
        sim.submit(Submission(act_as=[alice], command_id="late", disclosed=[sim.disclose(cash["rules"])],
                              commands=[ExerciseCommand(T.USDCX_RULES, cash["rules"], "UsdcxRules_RequestPreapproval",
                                                        {"receiver": alice, "providers": []})]),
                   ledger_time=sim.clock.now + 120)            # out of the skew bound: rejected after sequencing
    assert sim.traffic.report("P-U1")["tx_count"] == n + 1


@pytest.mark.parametrize("scenario,usd,bp", [("L", 30_940, 3.9), ("H", 219_625, 27)])
def test_annual_cost_reproduces_adr(scenario, usd, bp):
    out = TR.annual_cost(scenario)
    assert out["cost_usd"] == usd
    assert out["cost_usd_exact"] == pytest.approx(usd, abs=0.5)
    assert round(out["bp"], 1 if scenario == "L" else 0) == bp


def test_annual_cost_rejects_unknown_scenario():
    with pytest.raises(ValueError):
        TR.annual_cost("M")
