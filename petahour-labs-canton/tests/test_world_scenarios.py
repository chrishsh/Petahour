"""The ``World`` facade and the seventeen scenarios, offline (BUILD_SPEC d.6, notebook N1-N47).

The main timeline (s01 onboarding .. s07 settle, then s10 liquidation) runs once on one simulated
World, exactly as the notebook does; the side studies (s08 licence, s09 model cases, s11 crash
book, s12 wipe-out, s13 BFT, s15 reassignment) build their own worlds; s14 privacy, s16 traffic
and s17 EVM run on the main World. Every scenario returns a ``ScenarioResult`` whose checks pin
the ADR / Solidity numbers (S6 limit 1,918.05, borrows 1,879.69 and 18,796.89, the one-day split,
the 40% crash at 13.06%, and so on).

Live tests (marker ``live``) only probe the local sandbox and never allocate parties on it.
"""

from __future__ import annotations

import pytest

import petahour_canton as PC
from petahour_canton.errors import LabsError
from petahour_canton.orchestrator import NotSupportedLive, ScenarioResult, World, detect_tier
from petahour_canton.orchestrator import scenarios as S
from petahour_canton.reports import tables as RT


@pytest.fixture(scope="module")
def main():
    """The notebook's main timeline: one World through s01..s07 and s10."""
    out = []
    w = S.main_world(results=out)
    return w, {r.name: r for r in out}


def _assert_ok(res: ScenarioResult):
    assert isinstance(res, ScenarioResult)
    bad = [(c.name, c.expected, c.actual) for c in res.failed()]
    assert res.ok and not bad, bad
    assert res.checks, "a scenario without checks proves nothing"


# ------------------------------------------------------------------------------ the main timeline
@pytest.mark.parametrize("name", S.TIMELINE)
def test_timeline_scenario(main, name):
    _assert_ok(main[1][name])


def test_s14_privacy(main):
    res = S.s14_privacy(main[0])
    _assert_ok(res)
    pj = res.tables["projection"].set_index("participant")
    assert pj.loc["P-U2", "events"] == 0 and pj.loc["P-L", "events"] > 0


def test_s16_traffic(main):
    _assert_ok(S.s16_traffic(main[0]))


def test_s17_evm_compare(main):
    _assert_ok(S.s17_evm_compare(main[0]))


# ------------------------------------------------------------------------------ side studies
def test_s08_licence():
    _assert_ok(S.s08_licence())


def test_s09_model_cases():
    res = S.s09_model_cases()
    _assert_ok(res)
    cases = res.tables["cases"].set_index("case")
    for name, bps in {"base": 2185, "bear": 646, "bull": 2569, "noloss": 2953}.items():
        assert abs(int(cases.loc[name, "returnBps"]) - bps) <= 1, name


def test_s11_crash_book():
    """500 positions, one borrower, liquidated in priority batches after a 40% fall."""
    _assert_ok(S.s11_crash_book())


def test_s12_wipeout():
    _assert_ok(S.s12_wipeout())


def test_s13_bft():
    _assert_ok(S.s13_bft())


def test_s15_reassignment():
    _assert_ok(S.s15_reassignment())


def test_registry_lists_seventeen():
    names = list(S.SCENARIOS)
    assert [n[:3] for n in names] == [f"s{i:02d}" for i in range(1, 18)]


# ------------------------------------------------------------------------------ World behaviour
def test_fork_is_independent(main):
    w = main[0]
    seq, senior = w.state().batchSeq, w.senior_value("senior1")
    f = w.fork()
    f.advance(3_600)
    f.settle()
    assert f.state().batchSeq == seq + 1
    assert w.state().batchSeq == seq and w.senior_value("senior1") == senior


def test_checks_frame_accumulates(main):
    df = main[0].checks()
    assert len(df) >= sum(len(r.checks) for r in main[1].values())
    assert {"name", "expected", "actual", "ok"} <= set(df.columns)


def test_refusals_are_labs_errors(main):
    f = main[0].fork()
    with pytest.raises(LabsError) as e:
        f.borrow("borrower1", "p1", 1_000_000)
    assert e.value.error_id.startswith("labs/")


def test_reports_tables(main):
    res = list(main[1].values())
    summary = RT.scenario_summary(res)
    assert summary["ok"].all() and len(summary) == len(S.TIMELINE)
    assert len(RT.checks_table(res)) == sum(len(r.checks) for r in res)


def test_charts_render(tmp_path, main):
    pytest.importorskip("matplotlib")
    from petahour_canton.reports import charts as C

    m = RT.batch_bytes_model()
    paths = [C.save(C.batch_bytes(m, RT.batch_bytes_measured(main[0])), tmp_path / "batch.png"),
             C.save(C.privacy_heatmap(main[0].privacy_matrix()), tmp_path / "privacy.png"),
             C.save(C.model_cases_bar(S.s09_model_cases().tables["cases"]), tmp_path / "cases.png"),
             C.save(C.licence_line(S.s08_licence().tables["licence"]), tmp_path / "licence.png"),
             C.save(C.crash_chart(S.s11_crash_book(positions=20).tables["crash_table"]), tmp_path / "crash.png"),
             C.save(C.latency(S.s13_bft().tables["latency"]), tmp_path / "latency.png")]
    assert all(p.exists() and p.stat().st_size > 1_000 for p in paths)
    C.close_all()


# ------------------------------------------------------------------------------ tiers and live guards
def test_package_reexports():
    assert PC.World is World and PC.detect_tier is detect_tier
    assert PC.ScenarioResult is ScenarioResult and PC.NotSupportedLive is NotSupportedLive
    assert PC.scenarios.SCENARIOS is S.SCENARIOS
    assert hasattr(PC.reports, "evm")


def test_detect_tier_env_override(monkeypatch):
    monkeypatch.setenv("PETAHOUR_TIER", "A")
    assert detect_tier() == "A"
    assert detect_tier(explain=True) == ("A", "PETAHOUR_TIER=A")


def test_detect_tier_offline_reasons(monkeypatch, tmp_path):
    monkeypatch.delenv("PETAHOUR_TIER", raising=False)
    tier, why = detect_tier(dars_dir=str(tmp_path), explain=True)
    assert tier == "A" and "manifest.json" in why
    (tmp_path / "manifest.json").write_text("{}")
    tier, why = detect_tier("http://example.com:7575", dars_dir=str(tmp_path), explain=True)
    assert tier == "A" and "not localhost" in why


def test_live_world_guards():
    with pytest.raises(NotSupportedLive):
        World.live("http://example.com:7575")
    w = World.live()                                           # no network until a call is made
    with pytest.raises(NotSupportedLive):
        w.advance(301)
    with pytest.raises(NotSupportedLive):
        w.fork()
    # (w.bootstrap() on a live World now drives the sandbox: see tests/test_world_live.py)


@pytest.mark.live
def test_detect_tier_live(monkeypatch):
    """With the local sandbox up and the DARs built (build/dars/manifest.json) the tier is B."""
    monkeypatch.delenv("PETAHOUR_TIER", raising=False)
    tier, why = detect_tier(explain=True)
    assert tier == "B", why
