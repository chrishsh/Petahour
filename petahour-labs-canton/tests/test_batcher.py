"""The single-writer batcher (BUILD_SPEC d.6 "Batcher", the b.4 retry map).

Canton background
-----------------
Every user writes only their own ``PoolIntent``; one batcher party folds the queue into one
``Batch_Apply`` on the hot ``PoolLedger`` contract. That removes contention (two transactions
consuming the same contract would make one of them fail with ``LOCAL_VERDICT_LOCKED_CONTRACTS``
or ``CONTRACT_NOT_FOUND``) and lets Canton deduplicate retries: the command id is
``sha256(poolId|batchSeq)``, so a resubmitted batch for the same ledger version cannot commit twice.

The unit tests drive ``Batcher.select`` / ``_adapt`` directly; the integration tests run the real
batcher on a simulated ``World`` and inject transport errors at the ``Batch_Apply`` submission.
"""

from __future__ import annotations

import pytest

from petahour_canton.config import DEFAULT_PARAMS
from petahour_canton.errors import LabsError, TransportError, retry_rule
from petahour_canton.ledger import templates as T
from petahour_canton.ledger.api import ExerciseCommand, Submission
from petahour_canton.orchestrator import scenarios as S
from petahour_canton.orchestrator.batcher import (BYTE_CAP, K_CAP, K_START, Batcher, PendingIntent,
                                                  batch_command_id)


# ------------------------------------------------------------------------------ helpers
class Faulty:
    """Wraps the batcher's ledger and scripts what the next ``Batch_Apply`` submissions do.

    A script entry is an exception (raised instead of submitting) or a callable
    ``f(inner, sub)`` (e.g. submit, then pretend the response was lost)."""

    def __init__(self, inner, script):
        self.inner, self.script, self.batch_calls = inner, list(script), 0

    def __getattr__(self, name):
        if name.startswith("__") or "inner" not in self.__dict__:
            raise AttributeError(name)
        return getattr(self.inner, name)

    def submit(self, sub):
        if any(getattr(c, "choice", "") == "Batch_Apply" for c in sub.commands):
            self.batch_calls += 1
            if self.script:
                step = self.script.pop(0)
                if callable(step) and not isinstance(step, BaseException):
                    return step(self.inner, sub)
                raise step
        return self.inner.submit(sub)


class Sleeps(list):
    def __call__(self, s):
        self.append(s)


def pi(cid, requester, iid, cls, t, tag="OpSeniorDeposit"):
    return PendingIntent(cid, requester, iid, tag, cls, t)


@pytest.fixture(scope="module")
def base():
    """The main timeline up to (not including) s05: parties onboarded, a print, receipts."""
    return S.main_world("s05_deposits")


@pytest.fixture
def w(base):
    w = base.fork()
    w.batcher.sleep = Sleeps()
    return w


def queue_deposits(w, script, n=3):
    """Queue ``n`` senior/first-loss deposits, install ``script``, then flush on block exit."""
    with w.batch():
        w.deposit_senior("senior1", 1_000)
        w.deposit_senior("senior2", 1_000)
        w.deposit_first_loss("junior1", 500)
        if n > 3:
            w.deposit_senior("senior1", 250)
        w.batcher.ledger = Faulty(w.batcher.ledger, script)
    return w.batcher.ledger


# ------------------------------------------------------------------------------ unit: ordering, quotas, K
def test_command_id_is_deterministic_per_ledger_version():
    pid = {"sku": "B200", "bucket": "2027-04"}
    a, b, c = batch_command_id(pid, 7), batch_command_id(pid, 7), batch_command_id(pid, 8)
    assert a == b != c
    assert a.startswith("batch-") and len(a) == len("batch-") + 64


def test_ordering_is_class_then_time_then_intent_id():
    b = Batcher(None, ops="ops", batcher="batcher", clock=lambda: 0)
    pending = [pi("c1", "a", "i3", 3, 10), pi("c2", "b", "i1", 1, 20, "OpLiquidate"),
               pi("c3", "a", "i2", 3, 10), pi("c4", "c", "i0", 3, 5), pi("c5", "d", "i9", 0, 99, "OpRepay")]
    assert [q.cid for q in b.select(pending, 50)] == ["c5", "c2", "c4", "c3", "c1"]


def test_quota_per_requester_defers_the_rest():
    b = Batcher(None, ops="ops", batcher="batcher", clock=lambda: 0)
    quota = DEFAULT_PARAMS.max_per_requester
    pending = [pi(f"a{i}", "alice", f"i{i:03d}", 2, i) for i in range(quota + 3)]
    pending += [pi("b0", "bob", "i500", 2, 500)]
    chosen = b.select(pending, 50)
    assert sum(q.requester == "alice" for q in chosen) == quota
    assert "b0" in [q.cid for q in chosen]                       # bob is not starved by alice


def test_batch_size_is_min_of_k_and_max_items():
    b = Batcher(None, ops="ops", batcher="batcher", clock=lambda: 0)
    pending = [pi(f"c{i}", f"r{i // 4}", f"i{i:04d}", 2, i) for i in range(150)]
    assert len(b.select(pending, 10)) == 10
    assert len(b.select(pending, 500)) == DEFAULT_PARAMS.max_items == 100


def test_adaptive_k_doubles_on_success_halves_over_the_byte_cap():
    b = Batcher(None, ops="ops", batcher="batcher", clock=lambda: 0)
    assert (b.k, K_START, K_CAP, BYTE_CAP) == (50, 50, 100, 300_000)
    b._adapt(10_000)
    b._adapt(10_000)
    assert b.k == 100                                           # capped
    b._adapt(BYTE_CAP + 1)
    assert b.k == 50
    b._adapt(BYTE_CAP + 1)
    assert b.k == 25
    assert b.k_history == [50, 100, 100, 50, 25]


def test_retry_map_backoff_schedule():
    """b.4: exponential backoff 250 ms doubling, capped at 8 s, seven retries (full jitter on top)."""
    assert Batcher.backoff_schedule() == [0.25, 0.5, 1.0, 2.0, 4.0, 8.0, 8.0]
    assert Batcher.backoff_schedule("SEQUENCER_OVERLOADED") == Batcher.backoff_schedule()
    assert Batcher.backoff_schedule("CONTRACT_NOT_FOUND") == []      # not a backoff code
    assert retry_rule("SOMETHING_NEW", 429).action == "backoff"
    assert retry_rule("SOMETHING_NEW", 503).action == "backoff"
    assert retry_rule("CONTRACT_NOT_FOUND").action == "refresh_bisect"
    assert retry_rule("DUPLICATE_COMMAND").action == "read_seq"
    assert retry_rule("LOCAL_VERDICT_LEDGER_TIME_OUT_OF_BOUND").action == "restamp"
    assert retry_rule("SOMETHING_NEW").action == "fail"


# ------------------------------------------------------------------------------ integration on the simulator
def test_one_batch_one_command_and_readas_only(w):
    n0 = len(w.batcher.reports)
    queue_deposits(w, [])
    reps = w.batcher.reports[n0:]
    assert len(reps) == 1 and (reps[0].items, reps[0].filled) == (3, 3)
    assert reps[0].command_id.startswith("batch-") and reps[0].classes == {"ClsDeposit": 3}
    assert w.batcher.pending() == []


def test_backoff_on_contention_sleeps_the_schedule(w):
    n0 = len(w.batcher.reports)
    f = queue_deposits(w, [TransportError("LOCAL_VERDICT_LOCKED_CONTRACTS", 409)] * 2)
    assert list(w.batcher.sleep) == [0.25, 0.5]
    assert [r[1] for r in w.batcher.retries[-2:]] == ["backoff", "backoff"]
    assert f.batch_calls == 3 and w.batcher.reports[-1].attempts == 3
    assert len(w.batcher.reports) == n0 + 1 and w.batcher.reports[-1].filled == 3


def test_seq_mismatch_rereads_and_commits(w):
    queue_deposits(w, [LabsError("labs/SeqMismatch", {"expected": "1", "actual": "2"})])
    assert w.batcher.retries[-1] == ("labs/SeqMismatch", "read_seq", 0.0)
    assert w.batcher.reports[-1].filled == 3 and w.batcher.reports[-1].attempts == 2


def test_contract_not_found_with_a_cancelled_intent_quarantines_it(w):
    """Race: senior2 cancels its intent after the batcher selected it. The real ledger answers
    CONTRACT_NOT_FOUND; the batcher re-reads the ACS, drops the stale intent and resubmits."""
    victim = {}

    def race(inner, sub):
        q = next(q for q in w.batcher.pending() if q.requester == w.party("senior2"))
        victim["cid"] = q.cid
        inner.submit(Submission(act_as=[q.requester], commands=[
            ExerciseCommand(T.POOL_INTENT, q.cid, "PoolIntent_Cancel", {})]))
        return inner.submit(sub)                                  # the stale cid is now archived

    n0 = len(w.batcher.reports)
    queue_deposits(w, [race])
    rep = w.batcher.reports[-1]
    assert rep.quarantined == [victim["cid"]] and victim["cid"] in w.batcher.quarantine
    assert (rep.items, rep.filled) == (2, 2) and len(w.batcher.reports) == n0 + 1
    assert w.batcher.retries[-1][:2] == ("CONTRACT_NOT_FOUND", "refresh_bisect")


def test_contract_not_found_with_all_intents_live_bisects(w):
    """When every intent is still active the offender is a referenced contract: split in two."""
    n0 = len(w.batcher.reports)
    queue_deposits(w, [TransportError("CONTRACT_NOT_FOUND", 404)], n=4)
    new = w.batcher.reports[n0:]
    assert [r.items for r in new] == [2, 2] and all(r.filled == r.items for r in new)
    assert w.batcher.pending() == []


def test_lost_response_is_deduplicated_by_command_id(w):
    """The batch committed but the client saw an error; the resubmission is a duplicate command,
    the batcher reads batchSeq, sees it advanced and reports success without a second commit."""
    seen = {}

    def lost(inner, sub):
        res = inner.submit(sub)
        seen["cmd"] = sub.command_id
        try:
            inner.submit(sub)                                     # same command id again
        except TransportError as exc:
            seen["dup"] = exc.code
        raise TransportError("DUPLICATE_COMMAND", 409)

    before = w.state().batchSeq
    queue_deposits(w, [lost])
    assert seen["dup"] in ("DUPLICATE_COMMAND", "SUBMISSION_ALREADY_IN_FLIGHT")
    rep = w.batcher.reports[-1]
    assert rep.batch_ref == "dedup" and rep.command_id == seen["cmd"]
    assert w.state().batchSeq == before + 1                       # applied exactly once


def test_timeout_halves_k_and_the_batch(w):
    w.batcher.k = 8
    n0 = len(w.batcher.reports)
    queue_deposits(w, [TransportError("MEDIATOR_SAYS_TX_TIMED_OUT", 504)], n=4)
    new = w.batcher.reports[n0:]
    assert 4 in w.batcher.k_history and w.batcher.retries[-1][1] == "halve_k"
    assert [r.items for r in new] == [2, 2]
    assert w.batcher.pending() == []


def test_ledger_time_error_restamps(w):
    queue_deposits(w, [TransportError("LOCAL_VERDICT_LEDGER_TIME_OUT_OF_BOUND", 400)])
    assert w.batcher.retries[-1][1] == "restamp" and w.batcher.reports[-1].filled == 3


def test_unknown_transport_error_is_raised(w):
    with pytest.raises(TransportError):
        queue_deposits(w, [TransportError("PERMISSION_DENIED", 403)])


def test_strict_refusal_cancels_the_batch_intents(w):
    with pytest.raises(LabsError):
        with w.batch():
            w.deposit_senior("senior1", 1_000)
            w.withdraw_senior("senior2", 1_000_000)                # senior2 holds nothing
    assert w.batcher.pending() == []                              # the queue is not poisoned


def test_priority_batch_runs_first():
    """s10 on the main timeline: the liquidation ran as a class-1 priority batch."""
    res = S.s10_liquidation(S.main_world("s10_liquidation"))
    assert res.ok
    assert any(r.priority and r.classes.get("ClsLiquidation") for r in res.world.batcher.reports)
