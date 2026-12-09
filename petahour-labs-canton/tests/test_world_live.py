"""Tier B end to end: the World facade driving the real Daml on the local sandbox (``@live``).

Auto-skips unless the sandbox answers ``/livez`` (conftest) and the five DARs are built in
``build/dars``. One module-scoped World does the whole run (about 1.5 minutes):

* ``World.live().bootstrap()`` uploads and vets the 5 DARs per synchronizer per participant,
  allocates the parties on sandbox / pebblebox / sidebox with a fresh suffix, and creates the
  USDCx registry, the TCPI feed and labs-ops' / labs-compliance's singletons;
* ``World.live_s6(5)`` runs S6 steps 1-5 (onboarding with two refusals, two TCPI prints, the
  pool, the passport and two receipts, deposits, allocation, two post + borrow pairs);
* after every batch the live ``PoolLedger`` / ``TreasuryLedger`` / positions / holdings and
  each fill are compared with ``reference.pool.apply_batch`` at the ledger's own batchTime;
* privacy (``borrower2`` sees none of ``borrower1``'s positions) and the two-step
  reassignment synchronizer-1 -> synchronizer-2 (counter 1, refused while in flight).

The sandbox is shared and never stopped here; every party hint carries a fresh suffix.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from petahour_canton.orchestrator.world import World

pytestmark = pytest.mark.live

ROOT = Path(__file__).resolve().parent.parent
DARS = ROOT / "build" / "dars"


@pytest.fixture(scope="module")
def live_world():
    if not (DARS / "manifest.json").exists():
        pytest.skip("build/dars not built (make daml)")
    w = World.live()
    w.bootstrap()
    out = w.live_s6(5)
    return w, out


def test_live_bootstrap_hosting(live_world):
    w, _ = live_world
    lab = w.live_lab
    hosts = {name: lab.net.host_of[pid] for name, pid in lab.parties.items()}
    assert hosts["ops"] == "sandbox" and hosts["batcher"] == "sandbox"
    assert hosts["borrower1"] == "pebblebox" and hosts["petahour"] == "pebblebox"
    assert hosts["usdcx_admin"] == "sidebox"
    uploaded = lab.uploads
    # 5 DARs x (sandbox: 2 synchronizers + pebblebox: 2 + sidebox: 1), same package ids as the build
    assert len(uploaded) == 5 * 5
    assert all(r["matchesManifest"] for r in uploaded)


def test_live_s6_onboarding_and_prints(live_world):
    _, out = live_world
    assert out["refused"] == {"sanctioned": "labs/ScreeningNotClear", "retail": "labs/InstitutionalOnly"}
    assert [str(p["answer"]) for p in out["prints"]] == ["3.68000000", "3.65342900"]
    assert out["capacity"] == {"encumberedHours": 11_000, "receiptsIssued": 2}


def test_live_equals_reference_every_batch(live_world):
    w, out = live_world
    lab = w.live_lab
    steps = [b.step for b in lab.batches]
    assert steps == ["deposits", "allocate", "post p1", "borrow p1", "post p2", "borrow p2"]
    for b in lab.batches:
        assert b.mismatches == [], (b.step, b.mismatches[:5])
        assert all(o["tag"] == "Filled" for o in b.outcomes), b.step
    table = lab.comparison_table()
    assert len(table) >= 40 and bool(table["equal"].all())
    # the two borrows were sized at 98% of the live limit and filled for that amount
    assert out["fill1"]["assetsOut"] > 0 and out["fill2"]["assetsOut"] > 0


def test_live_privacy(live_world):
    w, _ = live_world
    t = w.live_lab.privacy_table().set_index("party")
    assert t.loc["borrower1", "borrower1 positions"] == 1
    assert t.loc["borrower2", "borrower1 positions"] == 0          # sub-transaction privacy
    assert t.loc["senior1", "LoanPosition"] == 0
    assert t.loc["batcher", "PoolLedger"] == 0                     # the batcher acts via readAs ops


def test_live_reassignment(live_world):
    w, _ = live_world
    r = w.live_lab.reassignment_demo()
    assert r["counter"] == 1 and r["nowOn"] == "synchronizer-2" and r["usedOn"] == "synchronizer-2"
    assert r["inFlight"] != "accepted (unexpected)"
    assert r["usdcxOnSync1"] != "accepted (unexpected)"
