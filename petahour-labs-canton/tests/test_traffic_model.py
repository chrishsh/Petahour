"""The traffic cost model and the cost reports (ADR 9.1 to 9.3, BUILD_SPEC d.6 ``traffic_report``).

Canton background
-----------------
On the Global Synchronizer a validator pays for the bytes its transactions put on the sequencer
(US$60 per MB, after a small free allowance). The simulator meters each transaction with a
fitted byte model, ``bytes = A + sum over views (B + C x payload) x (1 + D x (recipients - 1))``,
calibrated on three measured transfers (4,448 B, 8,554 B and 8,400 B). This file checks the
model, the ADR's annual cost (US$30,940 lean, US$219,625 heavy), the ADR 9.2 batch model and the
per-operation table a ``World`` produces, plus the EVM gas comparison built on top of it.
"""

from __future__ import annotations

import pytest

from petahour_canton.orchestrator import scenarios as S
from petahour_canton.reports import evm as EVM
from petahour_canton.reports import tables as RT
from petahour_canton.sim import traffic as TF
from petahour_canton.sim.fixtures import calibration_bytes


@pytest.fixture(scope="module")
def world():
    return S.main_world()                                        # s01..s07 and s10 on one World


# ------------------------------------------------------------------------------ the fitted model
def test_fit_constants():
    f = TF.FIT
    assert (round(f.A, 4), round(f.B, 4), round(f.C, 3), round(f.D, 3)) == (575.8087, 114.6374, 1.554, 0.096)


def test_formula_by_hand():
    """One view of 1,000 payload bytes to 3 recipients: 575.8 + (114.6 + 1,554) x 1.192."""
    expect = 575.8087 + (114.6374 + 1.554 * 1_000) * (1 + 0.096 * 2)
    assert TF.tx_bytes([(1_000, 3)]) == round(expect)
    assert TF.tx_bytes([(1_000, 1)]) < TF.tx_bytes([(1_000, 3)])
    assert TF.cost_usd(1_000_000) == pytest.approx(60.0)


@pytest.mark.parametrize("key,anchor", [("preapproved", TF.ANCHOR_PREAPPROVED),
                                        ("propose_accept", TF.ANCHOR_PROPOSE_ACCEPT),
                                        ("mainnet_cc", TF.ANCHOR_MAINNET_CC)])
def test_calibration_anchors_within_ten_percent(key, anchor):
    got = calibration_bytes()[key]
    assert abs(got - anchor) <= anchor * 0.10, (key, got, anchor)


# ------------------------------------------------------------------------------ ADR 9.3 annual cost
@pytest.mark.parametrize("scenario,usd,bp", [("L", 30_940, 3.9), ("H", 219_625, 27.0)])
def test_annual_cost_reproduces_adr(scenario, usd, bp):
    r = TF.annual_cost(scenario)
    assert r["cost_usd"] == usd
    assert round(r["bp"], 1 if scenario == "L" else 0) == bp


def test_annual_cost_table_totals():
    df = RT.annual_cost_table()
    total = df[df["operation"] == "Total"].iloc[0]
    assert (total["L US$"], total["H US$"]) == (30_940, 219_625)
    body = df[df["operation"] != "Total"]
    assert len(body) == len(TF.ANNUAL_TABLE)
    assert abs(body["L US$"].sum() - 30_940) <= len(body)        # rows are rounded separately


# ------------------------------------------------------------------------------ ADR 9.2 batch model
@pytest.mark.parametrize("items,kb,secs", [(10, (80, 170), (0.7, 1.5)), (50, (320, 770), (2.9, 7.0)),
                                           (100, (620, 1520), (5.6, 13.8))])
def test_batch_bytes_model(items, kb, secs):
    row = RT.batch_bytes_model().set_index("items").loc[items]
    assert (row["kb_low"], row["kb_high"]) == kb
    assert (row["seconds_low"], row["seconds_high"]) == secs


def test_measured_batches_fit_a_line(world):
    df = RT.batch_bytes_measured(world)
    assert len(df) >= 3 and (df["bytes"] > 0).all()
    if "fit_F" in df:
        assert df["fit_F"].iloc[0] > 0 and df["fit_v"].iloc[0] > 0


# ------------------------------------------------------------------------------ per-operation table
def test_traffic_report_per_operation(world):
    df = world.traffic_report(by="action")
    assert {"action", "n", "calls", "bytes", "usd", "bytes_per_call"} <= set(df.columns)
    assert (df["bytes"] > 0).all()
    assert df["usd"].sum() == pytest.approx(df["bytes"].sum() * 60 / 1e6, rel=1e-6)
    acts = set(df["action"])
    assert {"borrow", "repay", "settle", "publish_tcpi", "post_collateral", "bot_liquidate"} <= acts
    assert (df["source"] == "sim exact model").all()


def test_per_op_table_and_s16(world):
    res = S.s16_traffic(world)
    assert res.ok, res.failed()
    per = RT.per_op_table(world, ["borrow", "settle"])
    assert set(per["action"]) == {"borrow", "settle"}
    assert (per["usd_per_call"] > 0).all()


# ------------------------------------------------------------------------------ the EVM comparison
def test_evm_baseline_lifecycle_gas():
    base = EVM.load_baseline()
    assert EVM.lifecycle_gas(base) == 714_055
    assert len(base["operations"]) == 13
    assert EVM.gas_usd(714_055, 0.01, 3_000) == pytest.approx(0.0214, abs=1e-4)


def test_evm_compare_and_lifecycle(world):
    base = EVM.load_baseline()
    cmp = EVM.compare(base, world.traffic_report(by="action"))
    assert len(cmp) == 13
    mapped = cmp[cmp["canton_action"] != "-"]
    assert mapped["canton_bytes"].notna().all()                  # every mapped op was metered
    life = EVM.lifecycle_summary(base, cmp).set_index("ledger")
    assert life.loc["EVM (Arbitrum-style L2)", "gas"] == 714_055
    assert 30_000 <= life.loc["Canton (simulator)", "bytes"] <= 150_000
    res = S.s17_evm_compare(world)
    assert res.ok, res.failed()
