"""TCPI oracle: the publish checks of ``TcpiFeed_Publish`` and the read-side ``quotePure``.

Two Canton-specific points are pinned here:

* the staleness boundary is inclusive (``age == maxStaleness`` is fresh, one second more is
  ``StalePrice``), matching ``isLedgerTimeLE``;
* the canonical message is signed by a 2-of-3 demo keyset, and ``quorum_ok`` rejects unordered,
  duplicate or out-of-range signer indexes exactly as Solidity's ``verifyQuorum``.
"""

from __future__ import annotations

import pytest

from petahour_canton.config import START
from petahour_canton.crypto.canonical import keyset_hash, quorum_ok, tcpi_message
from petahour_canton.crypto.vectors import KEYSET, OUTSIDER, SIGNERS, TCPI_FIELDS
from petahour_canton.errors import LabsError
from petahour_canton.reference import oracle as O

T = START


def test_price36_and_price_per_hour():
    assert O.price36(368_000_000) == 3_091_200_000_000_000_000_000_000           # 3.0912e24
    assert str(O.price_per_hour("3.68")) == "3.0912"


def test_stale_boundary_is_inclusive():
    cfg = O.OracleConfig(expected_keyset_hash="kh")
    latest = O.TcpiLatest(1, 1, T, 368_000_000)
    q = O.quote(cfg, "kh", latest, T + 172_800)
    assert isinstance(q, O.Quote) and q.price36 == 3_091_200 * 10**18
    r = O.quote(cfg, "kh", latest, T + 172_801)
    assert isinstance(r, O.Rejection) and r.error_id == "labs/StalePrice" and dict(r.meta) == {"age": "172801"}


def test_quote_rejection_order():
    cfg = O.OracleConfig(expected_keyset_hash="kh")
    stale = O.TcpiLatest(1, 1, T, 368_000_000)
    # keyset first, even when the price is also missing or stale
    assert O.quote(cfg, "other", None, T).error_id == "labs/KeysetMismatch"
    assert O.quote(cfg, "other", stale, T + 10**6).error_id == "labs/KeysetMismatch"
    assert O.quote(cfg, "kh", None, T).error_id == "labs/BadPrice"
    assert O.quote(cfg, "kh", O.TcpiLatest(1, 1, T, 0), T + 10**6).error_id == "labs/BadPrice"
    assert O.quote(cfg, "kh", stale, T + 10**6).error_id == "labs/StalePrice"


def test_publish_error_order_and_rules():
    f = O.TcpiFeed()
    f.publish(1, T, "3.68000000", False, T)
    assert f.latest.round_id == 1 and f.latest.answer == 368_000_000

    def err(*a, **k):
        with pytest.raises(LabsError) as e:
            f.publish(*a, **k)
        return e.value

    assert err(2, T + 10, "0", False, T + 10).error_id == "labs/NonPositive"
    # NonPositive is checked before DayNotIncreasing
    assert err(1, T, "0", False, T).error_id == "labs/NonPositive"
    assert err(1, T + 10, "3.68", False, T + 10).meta == {"last": "1", "got": "1"}
    assert err(2, T, "3.68", False, T).error_id == "labs/AsOfNotIncreasing"
    assert err(2, T + 10, "3.68", False, T + 9).error_id == "labs/FutureAsOf"
    assert err(2, T + 10, "3.68", False, T + 10 + 3_600).error_id == "labs/StaleSubmission"
    e = err(2, T + 10, "1.47200000", False, T + 10)                 # -60%
    assert e.error_id == "labs/DeviationTooLarge" and e.meta == {"bps": "6000"}
    assert err(2, T + 10, "3.68", False, T + 10, quorum=False).error_id == "labs/QuorumNotMet"
    # exactly 25.00% is allowed; an emergency print skips the deviation check
    f.publish(2, T + 10, "4.60000000", False, T + 10)
    f.publish(3, T + 20, "1.00000000", True, T + 20)
    assert (f.latest.round_id, f.latest.emergency) == (3, True)
    assert O.deviation_bps(368_000_000, 460_000_000) == 2_500


def test_quorum_on_canonical_message():
    kh = keyset_hash(KEYSET)
    msg = tcpi_message(TCPI_FIELDS, kh)
    s0, s1, s2 = (s.sign(msg) for s in SIGNERS)
    assert quorum_ok(msg, [(0, s0), (2, s2)], KEYSET)
    assert quorum_ok(msg, [(0, s0), (1, s1), (2, s2)], KEYSET)
    assert not quorum_ok(msg, [(0, s0)], KEYSET)                          # 1 of 3
    assert not quorum_ok(msg, [(2, s2), (0, s0)], KEYSET)                 # not ascending
    assert not quorum_ok(msg, [(0, s0), (0, s0)], KEYSET)                 # duplicate index
    assert not quorum_ok(msg, [(0, s0), (3, s2)], KEYSET)                 # out of range
    assert not quorum_ok(msg, [(0, s0), (1, OUTSIDER.sign(msg))], KEYSET)  # wrong key
    other = tcpi_message(dict(TCPI_FIELDS, day=TCPI_FIELDS["day"] + 1), kh)
    assert not quorum_ok(other, [(0, s0), (1, s1)], KEYSET)               # signatures bind the fields
