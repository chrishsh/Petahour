"""Warehouse receipts: ``Issuer_ApproveMint`` checks and the capacity registry (BUILD_SPEC b.8).

The capacity rule is the heart of the receipt design: a passport with N GPUs can never back more
than ``N x (expiry - mintTime) / 3600`` GPU-hours, and encumbered hours are never released (as in
Solidity). These tests pin that rule and the order in which the mint checks fire, so the Daml
choice and the Python twin report the same error for the same bad request.
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from petahour_canton.config import START
from petahour_canton.errors import LabsError
from petahour_canton.reference import receipts as RC

T = START
TEN_HOURS = T + 10 * 3_600          # 8 GPUs x 10 h = 80 GPU-hours of physical capacity


def fixture(gpu_hours: int = 50, expiry: int = TEN_HOURS):
    """A host with an attested 8-GPU passport, an empty registry and a matching bailment."""
    pp = RC.Passport("pp-1", "host1", "B200-SXM-80GB", 8)
    att = RC.Attestation("pp-1", issued_at=T - 60, valid_until=T + 30 * 86_400)
    cap = RC.CapacityRegistry("pp-1")
    bail = RC.Bailment("pp-1", "host1", gpu_hours=10_000, expiry=expiry)
    req = RC.MintRequest("host1", "req-1", "pp-1", "B200-SXM-80GB", gpu_hours, expiry)
    return pp, att, cap, bail, req


def mint(req, pp, att, cap, bail, eligible=True, at=T, mode="Parity", rid="r-1"):
    return RC.approve_mint(req, pp, att, cap, bail, eligible, at, rid, mode)


def err(fn) -> LabsError:
    with pytest.raises(LabsError) as e:
        fn()
    return e.value


def test_physical_hours_is_floor():
    assert RC.physical_hours(8, T, TEN_HOURS) == 80
    assert RC.physical_hours(8, T, TEN_HOURS - 1) == 79        # floor(8 x 35999 / 3600)
    assert RC.physical_hours(1, T, T + 3_599) == 0


def test_happy_mint_encumbers_and_counts():
    pp, att, cap, bail, req = fixture()
    cap2, rec = mint(req, pp, att, cap, bail)
    assert (cap2.encumbered_hours, cap2.receipts_issued) == (50, 1)
    assert (rec.owner, rec.gpu_hours, rec.expiry, rec.bailment_hash) == ("host1", 50, TEN_HOURS, "bailment-001")
    assert cap.encumbered_hours == 0                             # registries are values, not mutated


def test_T_RCP_07_exceeds_physical_capacity():
    pp, att, cap, bail, req = fixture(gpu_hours=81)
    e = err(lambda: mint(req, pp, att, cap, bail))
    assert e.error_id == "labs/ExceedsPhysicalCapacity"
    assert e.meta == {"requested": "81", "available": "80"}
    # exactly the physical capacity is allowed
    cap2, _ = mint(replace(req, gpu_hours=80), pp, att, cap, bail)
    assert cap2.encumbered_hours == 80


def test_T_RCP_08_capacity_is_cumulative_and_never_released():
    pp, att, cap, bail, req = fixture(gpu_hours=50)
    cap, _ = mint(req, pp, att, cap, bail)
    e = err(lambda: mint(replace(req, request_id="req-2"), pp, att, cap, bail, rid="r-2"))
    assert e.error_id == "labs/ExceedsPhysicalCapacity"
    assert e.meta == {"requested": "50", "available": "30"}
    # later in time the physical bound shrinks; the 50 already encumbered still count
    at = T + 5 * 3_600                                           # 8 x 5 h = 40 < 50 encumbered
    e = err(lambda: mint(replace(req, gpu_hours=1), pp, att, cap, bail, at=at))
    assert e.meta == {"requested": "1", "available": "0"}


def test_T_RCP_11_bad_expiry():
    pp, att, cap, bail, req = fixture(expiry=T)
    e = err(lambda: mint(req, pp, att, cap, bail))
    assert e.error_id == "labs/BadExpiry" and e.meta == {"expiry": str(T)}


def test_T_RCP_12_sku_mismatch():
    pp, att, cap, bail, req = fixture()
    e = err(lambda: mint(replace(req, sku="H100-SXM-80GB"), pp, att, cap, bail))
    assert e.error_id == "labs/SkuMismatch"
    assert e.meta == {"passport": "B200-SXM-80GB", "request": "H100-SXM-80GB"}


def test_T_RCP_13_bailment_mismatch():
    pp, att, cap, bail, req = fixture()
    for bad in (replace(bail, passport_id="pp-2"), replace(bail, host="host2"),
                replace(bail, gpu_hours=49), replace(bail, expiry=TEN_HOURS + 1)):
        e = err(lambda: mint(req, pp, att, cap, bad))
        assert e.error_id == "labs/BailmentMismatch" and e.meta == {"requestId": "req-1"}


def test_attestation_rules():
    pp, att, cap, bail, req = fixture()
    assert err(lambda: mint(req, replace(pp, suspended=True), att, cap, bail)).error_id == "labs/NotAttested"
    assert err(lambda: mint(req, pp, replace(att, valid_until=T - 1), cap, bail)).error_id == "labs/NotAttested"
    assert err(lambda: mint(req, pp, replace(att, passport_id="pp-9"), cap, bail)).error_id == "labs/NotAttested"
    # boundary: t == validUntil is still attested
    mint(req, pp, replace(att, valid_until=T), cap, bail)
    # Hardened mode: an attestation older than one hour is stale; Parity accepts it
    old = replace(att, issued_at=T - 3_601)
    mint(req, pp, old, cap, bail)
    e = err(lambda: mint(req, pp, old, cap, bail, mode="Hardened"))
    assert e.error_id == "labs/AttestationStale" and e.meta == {"age": "3601"}
    mint(req, pp, replace(att, issued_at=T - 3_600), cap, bail, mode="Hardened")


def test_not_eligible_host():
    pp, att, cap, bail, req = fixture()
    e = err(lambda: mint(req, pp, att, cap, bail, eligible=False))
    assert e.error_id == "labs/NotEligible" and e.meta == {"who": "host1"}


def test_b8_check_order():
    """A request that breaks every rule reports them one by one, in Solidity order, as each is fixed:
    BadExpiry, NotAttested, SkuMismatch, ExceedsPhysicalCapacity, NotEligible, BailmentMismatch."""
    pp, att, cap, bail, req = fixture()
    bad_req = replace(req, expiry=T, sku="H100", gpu_hours=10**6)
    bad_pp, bad_bail = replace(pp, suspended=True), replace(bail, host="nobody")
    seen = []
    fixes = [lambda q, p, b: (replace(q, expiry=TEN_HOURS), p, b),
             lambda q, p, b: (q, replace(p, suspended=False), b),
             lambda q, p, b: (replace(q, sku=pp.sku), p, b),
             lambda q, p, b: (replace(q, gpu_hours=50), p, b),
             None,                                                 # eligibility is fixed by the flag
             lambda q, p, b: (q, p, replace(b, host="host1"))]
    q, p, b, eligible = bad_req, bad_pp, bad_bail, False
    for fix in fixes:
        seen.append(err(lambda: mint(q, p, att, cap, b, eligible=eligible)).error_id)
        if fix is None:
            eligible = True
        else:
            q, p, b = fix(q, p, b)
    mint(q, p, att, cap, b, eligible=eligible)                     # all fixed: it mints
    assert seen == ["labs/BadExpiry", "labs/NotAttested", "labs/SkuMismatch",
                    "labs/ExceedsPhysicalCapacity", "labs/NotEligible", "labs/BailmentMismatch"]
