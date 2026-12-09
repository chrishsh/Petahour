"""Batches (BUILD_SPEC b.9.10) on the Python reference: ``reference.pool.apply_batch``.

Canton/Daml concept: a Canton transaction is atomic, so the batcher packs up to 100 intents
into one ``PoolLedger_ApplyBatch`` exercise. Inside it the items are folded over one state in a
fixed key order ``(opClass, requestedAt, intentId)``: cures, then liquidations, deposits,
releases, borrows, redemptions and housekeeping last. Strict mode aborts the whole transaction
on any failing item; Lenient mode rejects that intent (``PoolIntent_Reject``) and fills the
rest. The headline property: a batch equals the same items applied one by one at the same
``batchTime`` (T-BATCH-01).
"""

from __future__ import annotations

import copy
import dataclasses
import random
from decimal import Decimal

import pytest

from petahour_canton.atoms import atoms_to_shares
from petahour_canton.config import DAY, SEED
from petahour_canton.errors import LabsError
from petahour_canton.reference import pool as P
from petahour_canton.reference.harness import P0, RefPool, U
from petahour_canton.reference.traces import batch_items, f_lend


def prelude() -> RefPool:
    """F-LEND, 1,000 lent, 30 days on, a fresh print: every op class has something to do."""
    r = f_lend(RefPool())
    r.borrow("borrower1", "p1", U(1_000))
    r.skip(30 * DAY)
    r.publish(P0)
    return r


def view(res_state, positions, start):
    """State for comparison: every atom field, positions and holdings (not batchSeq)."""
    return P.state_json(res_state, positions, start)


def outcome_view(o: P.ItemOutcome):
    return (o.filled, o.fill.outcome_json() if o.filled else (o.rejection.error_id, o.rejection.meta_dict),
            sorted(o.fill.payouts) if o.filled else None)


# ------------------------------------------------------------------------------ T-BATCH-01
def test_T_BATCH_01_twelve_items_equal_sequential():
    a, b = prelude(), prelude()
    items = batch_items(a)
    many = a.batch(items, "Strict")
    singles = [b.batch([it], "Strict").outcomes[0] for it in items]
    assert view(a.state, a.positions, a.start) == view(b.state, b.positions, b.start)
    assert [outcome_view(o) for o in many.outcomes] == [outcome_view(o) for o in singles]
    assert a.state.batchSeq + 11 == b.state.batchSeq     # only the sequence number differs


MENU = [
    ("borrower1", "OpRepay", lambda rng, r: dict(positionId="p1", assets=P.usd(rng.randint(1, U(300))))),
    ("borrower1", "OpPostCollateral", None),
    ("senior1", "OpSeniorDeposit", lambda rng, r: dict(assets=P.usd(rng.randint(1, U(2_000))))),
    ("senior2", "OpSeniorDeposit", lambda rng, r: dict(assets=P.usd(rng.randint(1, U(2_000))))),
    ("junior2", "OpFirstLossDeposit", lambda rng, r: dict(assets=P.usd(rng.randint(1, U(500))))),
    ("anyone", "OpDonate", lambda rng, r: dict(assets=P.usd(rng.randint(1, U(5))))),
    ("curator", "OpCuratorAllocate", lambda rng, r: dict(assets=P.usd(rng.randint(1, U(1_500))))),
    ("curator", "OpCuratorDeallocate", lambda rng, r: dict(assets=P.usd(rng.randint(1, U(1_500))))),
    ("borrower1", "OpWithdrawCollateral", lambda rng, r: dict(positionId="p1", hours=str(rng.randint(1, 300)))),
    ("borrower1", "OpBorrow", lambda rng, r: dict(positionId="p1", assets=P.usd(rng.randint(1, U(900))),
                                                   maxFee=P.usd(U(900)))),
    ("senior1", "OpSeniorWithdraw", lambda rng, r: dict(assets=P.usd(rng.randint(1, U(3_000))))),
    ("junior1", "OpFirstLossRedeem", lambda rng, r: dict(shares=atoms_to_shares(
        r.fl_shares("junior1") * rng.randint(1, 60) // 100))),
    ("junior1", "OpFirstLossWithdraw", lambda rng, r: dict(assets=P.usd(rng.randint(1, U(800))))),
    ("anyone", "OpCollectCuratorFees", lambda rng, r: dict(shares="0.000000000001")),
    ("treasury", "OpTreasuryWithdraw", lambda rng, r: dict(assets=P.usd(rng.randint(1, U(3))))),
    ("anyone", "OpSettle", lambda rng, r: {}),
    ("senior2", "OpPayLicence", lambda rng, r: {}),
    ("anyone", "OpClearWorthless", lambda rng, r: {}),
]


def random_items(rng: random.Random, r: RefPool):
    """2..14 random items, at most 5 per requester, sorted into batch key order."""
    items, per = [], {}
    for _ in range(rng.randint(2, 14)):
        who, tag, args = rng.choice(MENU)
        if per.get(who, 0) >= r.p.max_per_requester:
            continue
        per[who] = per.get(who, 0) + 1
        if tag == "OpPostCollateral":
            r._seq += 1
            kw = dict(positionId="p1", receipts=[P.Receipt(f"rr{r._seq}", who, Decimal(rng.randint(1, 50)),
                                                           r.now + 20 * DAY, r.p.sku)])
        else:
            kw = args(rng, r)
        it = r.item(who, tag, **kw)
        items.append(dataclasses.replace(it, requested_at=r.now - rng.randint(0, 3)))
    items.sort(key=lambda it: P.order_key(it, 0, r.now))
    return items


def test_batch_equals_sequential():
    """Property (200 random lists): one Lenient batch == the same items as single Lenient
    batches at the same batchTime, field for field, outcome for outcome."""
    rng = random.Random(SEED + 101)
    base = prelude()
    checked = rejected = 0
    for case in range(200):
        r = copy.deepcopy(base)
        r.skip(rng.randint(0, 5 * DAY))
        items = random_items(rng, r)
        one = copy.deepcopy(r)
        many = r.batch(items, "Lenient")
        singles = [one.batch([it], "Lenient").outcomes[0] for it in items]
        assert view(r.state, r.positions, r.start) == view(one.state, one.positions, one.start), case
        assert [outcome_view(o) for o in many.outcomes] == [outcome_view(o) for o in singles], case
        assert r.wallet == one.wallet
        checked += len(items)
        rejected += sum(not o.filled for o in many.outcomes)
    assert checked > 1_000 and 0 < rejected < checked       # both paths were exercised


# ------------------------------------------------------------------------------ ordering key
def test_ordering_key():
    r = prelude()
    t = r.now
    dep = r.item("senior2", "OpSeniorDeposit", assets="1.000000")
    rep = r.item("borrower1", "OpRepay", positionId="p1", assets="1.000000")
    hk = P.Item("", P.Op.make("HkSettle"))
    early = dataclasses.replace(r.item("senior1", "OpSeniorDeposit", assets="1.000000"), requested_at=t - 10)
    keys = [P.order_key(it, i, t) for i, it in enumerate([rep, early, dep, hk])]
    assert keys == sorted(keys)
    assert keys[0][0] == 0 and keys[-1] == (6, t, "~hk3")
    assert P.order_key(early, 0, t) < P.order_key(dep, 0, t)          # same class: earlier request first
    a = dataclasses.replace(dep, intent_id="i-a")
    b = dataclasses.replace(dep, intent_id="i-b")
    assert P.order_key(a, 0, t) < P.order_key(b, 0, t)                # then intentId
    with pytest.raises(LabsError) as e:                                # T-BATCH-02
        r.batch([dep, rep])
    assert e.value.error_id == "labs/BatchOrderViolation" and e.value.meta["index"] == "1"
    assert [c for c in P.CLASS_NAMES] == ["ClsCure", "ClsLiquidation", "ClsDeposit", "ClsRelease", "ClsBorrow",
                                          "ClsRedeem", "ClsHousekeeping"]


# ------------------------------------------------------------------------------ whole-batch checks
def test_T_BATCH_03_04_06_whole_batch_refusals():
    r = prelude()
    env, s, pos = r.env(), r.state, r.positions
    it = [r.item("anyone", "OpSettle")]
    with pytest.raises(LabsError) as e:
        P.apply_batch(env, s, pos, it, r.now, "Strict", expected_seq=s.batchSeq - 1)
    assert e.value.error_id == "labs/SeqMismatch"
    with pytest.raises(LabsError) as e:
        P.apply_batch(env, s, pos, it, s.lastBatchAt - 1, "Strict")
    assert e.value.error_id == "labs/TimeRegression"
    many = [r.item(f"s{i}", "OpSettle") for i in range(101)]
    with pytest.raises(LabsError) as e:
        P.apply_batch(env, s, pos, many, r.now, "Lenient")
    assert e.value.error_id == "labs/BatchTooLarge"
    P.apply_batch(env, s, pos, many[:100], r.now, "Lenient")          # 100 is allowed


# ------------------------------------------------------------------------------ quotas, modes
def test_T_BATCH_10_quota_per_requester():
    r = prelude()
    items = [r.item("senior1", "OpSeniorDeposit", assets="1.000000") for _ in range(6)]
    res = r.batch(items, "Lenient")
    assert [o.filled for o in res.outcomes] == [True] * 5 + [False]
    assert res.outcomes[5].rejection.error_id == "labs/IntentQuotaExceeded"
    hk = [P.Item("", P.Op.make("HkSettle")) for _ in range(7)]       # housekeeping has no quota
    assert all(o.filled for o in r.batch(hk, "Lenient").outcomes)
    seq = r.state.batchSeq
    with pytest.raises(LabsError) as e:
        r.batch([r.item("senior1", "OpSeniorDeposit", assets="1.000000") for _ in range(6)], "Strict")
    assert e.value.error_id == "labs/IntentQuotaExceeded" and r.state.batchSeq == seq


def test_T_BATCH_07_strict_aborts_and_08_lenient_rejects():
    r = prelude()
    before = view(r.state, r.positions, r.start)
    seq = r.state.batchSeq
    good = r.item("senior2", "OpSeniorDeposit", assets="10.000000")
    bad = r.item("borrower1", "OpBorrow", positionId="p1", assets="5000.000000", maxFee="5000.000000")
    with pytest.raises(LabsError) as e:
        r.batch([good, bad], "Strict")
    assert e.value.error_id == "labs/InsufficientCollateral"
    assert r.state.batchSeq == seq and view(r.state, r.positions, r.start) == before
    res = r.batch([good, bad], "Lenient")
    assert res.outcomes[0].filled and not res.outcomes[1].filled
    assert res.outcomes[1].rejection.error_id == "labs/InsufficientCollateral"
    assert r.state.batchSeq == seq + 1 and r.senior_shares("senior2") > 0


def test_T_BATCH_09_expired_intent_is_soft():
    r = prelude()
    late = dataclasses.replace(r.item("senior2", "OpSeniorDeposit", assets="1.000000"), deadline=r.now - 1)
    ok = r.item("senior1", "OpSeniorDeposit", assets="1.000000")
    res = r.batch([late, ok], "Lenient")
    assert res.outcomes[0].rejection.error_id == "labs/IntentExpired" and res.outcomes[1].filled
    on_time = dataclasses.replace(r.item("senior2", "OpSeniorDeposit", assets="1.000000"), deadline=r.now)
    assert r.batch([on_time], "Strict").outcomes[0].filled            # deadline == batchTime is in time


def test_T_BATCH_12_one_position_twice_in_one_batch():
    """Repay (class 0) and borrow (class 4) on p1 in one batch thread one position state."""
    r = prelude()
    sh0 = r.positions["p1"].borrowShares
    res = r.batch([r.item("borrower1", "OpRepay", positionId="p1", assets="100.000000"),
                   r.item("borrower1", "OpBorrow", positionId="p1", assets="100.000000", maxFee="100.000000")])
    assert all(o.filled for o in res.outcomes)
    assert abs(r.positions["p1"].borrowShares - sh0) <= 10**6        # back to about the same debt


def test_T_BATCH_14_slippage():
    """Fee on a 500 top-up is 2.50 (50 bps); a cap one atom lower is refused before any state moves."""
    r = prelude()
    e = r.attempt("borrower1", "OpBorrow", positionId="p1", assets="500.000000", maxFee="2.499999")
    assert isinstance(e, LabsError) and e.error_id == "labs/SlippageExceeded"
    assert not isinstance(r.attempt("borrower1", "OpBorrow", positionId="p1", assets="100.000000",
                                    maxFee="0.500000"), LabsError)
    r.skip(1)
    r.publish("1.47200000", emergency=True)
    e = r.attempt("liquidator1", "OpLiquidate", borrower="borrower1", positionId="p1", seizeHours="100",
                  maxRepay="1.000000")
    assert isinstance(e, LabsError) and e.error_id == "labs/SlippageExceeded"
