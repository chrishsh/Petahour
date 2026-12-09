"""The off-ledger batcher (BUILD_SPEC d.6, ADR 9.4): the pool's single writer.

Canton/Daml concept
-------------------
Shared pool state lives in one hot contract, ``PoolLedger``. If every user exercised it
directly, two users acting in the same second would both try to archive the same contract
and one would fail (Canton's ``LOCAL_VERDICT_LOCKED_CONTRACTS`` / ``CONTRACT_NOT_FOUND``).
So users never touch it: they create ``PoolIntent`` contracts, and one batcher folds many
intents into the ledger in **one** ``Batch_Apply`` transaction.

The batcher is *not trusted* with the numbers: the choice body re-computes every outcome
with ``Labs.Pool.Logic`` (the Python twin is ``reference.pool.apply_batch``) and every
confirming participant re-executes it. The batcher only decides *which* intents go into the
next batch and *when*. What it does here:

1. **Collect** pending ``PoolIntent`` contracts. The batcher party is not a stakeholder of
   intents; it reads them through its user's ``readAs labs-ops`` right (P-L).
2. **Order** them by ``(opClass, requestedAt, intentId)`` (the same key the ledger uses) and
   apply the **quotas** (``maxItems``, ``maxPerRequester``); a liquidation **priority batch**
   (class 1 only, K up to 100) runs first when a ``LiquidationOpportunity`` exists.
3. **Size** the batch with an adaptive K: start at 50, halve when the batch used more than the
   300 KB byte cap or timed out, double after a success, cap at 100.
4. **Stamp** ``batchTime = floor(now)`` and submit with ``commandId = sha256(poolId|batchSeq)``
   so a retried batch can never commit twice (Canton deduplicates on the command id).
5. **Recover** with the b.4 retry map: back off on contention, *bisect* on
   ``CONTRACT_NOT_FOUND`` (quarantining a stale intent), *re-read* on ``labs/SeqMismatch``
   or a duplicate command, *re-stamp* on a ledger-time error.

Everything it needs (ledger cid, ``batchSeq``, the feed, the freeze list, the treasury
ledger and the satellites) is read from the ACS before each batch, exactly as a stateless
production batcher would do after a restart.
"""

from __future__ import annotations

import hashlib
import time as _time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence

from ..config import DEFAULT_PARAMS, PoolParams
from ..errors import LabsError, TransportError, retry_rule
from ..ledger import templates as T
from ..ledger.api import ExerciseCommand, Submission
from ..reference import pool as P

__all__ = ["Batcher", "BatchReport", "PendingIntent", "PoolHandles", "batch_command_id", "TIMEOUT_CODES"]

#: transport codes treated as a timeout (the batch did not commit; halve K and retry)
TIMEOUT_CODES = frozenset({"MEDIATOR_SAYS_TX_TIMED_OUT", "LOCAL_VERDICT_TIMEOUT", "TIMEOUT", "DEADLINE_EXCEEDED"})

K_START, K_CAP, BYTE_CAP = 50, 100, 300_000


def batch_command_id(pool_id: dict, batch_seq: int) -> str:
    """``commandId = sha256(poolId|batchSeq)``: one id per ledger version, so a resubmitted
    batch is deduplicated by Canton instead of being applied twice."""
    key = f"{pool_id.get('sku', '')}/{pool_id.get('bucket', '')}|{batch_seq}"
    return "batch-" + hashlib.sha256(key.encode("utf-8")).hexdigest()


@dataclass
class PoolHandles:
    """The pool's singleton contracts as the batcher reads them from the ACS."""

    ledger_cid: str
    seq: int
    pool_id: dict
    config_cid: str
    treasury_cid: Optional[str] = None
    feed_cid: Optional[str] = None
    freeze_cid: Optional[str] = None
    delegation_cid: Optional[str] = None
    satellites: Dict[str, str] = field(default_factory=dict)
    positions: Dict[str, str] = field(default_factory=dict)          # positionId -> LoanPosition cid
    opportunities: int = 0


@dataclass(frozen=True)
class PendingIntent:
    """A ``PoolIntent`` as the batcher sees it (only what ordering and quotas need)."""

    cid: str
    requester: str
    intent_id: str
    tag: str
    op_class: int
    requested_at: int
    position_id: Optional[str] = None

    @property
    def key(self) -> tuple:
        return (self.op_class, self.requested_at, self.intent_id)


@dataclass
class BatchReport:
    """One committed (or failed) batch: what the notebook's batch tables show."""

    seq: int
    batch_ref: str
    mode: str
    priority: bool
    items: int
    filled: int
    rejected: int
    bytes: int
    k: int
    command_id: str
    attempts: int = 1
    outcomes: List[dict] = field(default_factory=list)
    intents: List[PendingIntent] = field(default_factory=list)
    quarantined: List[str] = field(default_factory=list)
    ledger_cid: Optional[str] = None
    update_id: Optional[str] = None
    classes: Dict[str, int] = field(default_factory=dict)
    error: Optional[str] = None

    def row(self) -> dict:
        return {"seq": self.seq, "ref": self.batch_ref, "mode": self.mode, "priority": self.priority,
                "items": self.items, "filled": self.filled, "rejected": self.rejected, "bytes": self.bytes,
                "K": self.k, "attempts": self.attempts, "classes": dict(self.classes),
                "quarantined": len(self.quarantined)}


def _secs(t: Any) -> int:
    from ..sim.handlers._util import secs

    return secs(t)


class Batcher:
    """Collects intents, orders them, sizes and submits ``Batch_Apply`` (BUILD_SPEC d.6)."""

    def __init__(self, ledger: Any, *, ops: str, batcher: str, clock: Callable[[], int],
                 params: PoolParams = DEFAULT_PARAMS, k_start: int = K_START, k_cap: int = K_CAP,
                 byte_cap: int = BYTE_CAP, sleep: Optional[Callable[[float], None]] = None,
                 time_arg: Optional[Callable[[int], Any]] = None, on_commit: Optional[Callable] = None):
        self.ledger = ledger
        self.ops, self.party = ops, batcher
        self.clock = clock
        self.params = params
        self.k, self.k_start, self.k_cap, self.byte_cap = k_start, k_start, k_cap, byte_cap
        self.sleep = sleep if sleep is not None else _time.sleep
        self.time_arg = time_arg or (lambda t: t)
        self.on_commit = on_commit
        self.reports: List[BatchReport] = []
        self.k_history: List[int] = [k_start]
        self.quarantine: List[str] = []
        self.retries: List[tuple] = []          # (code, action, delay_s) audit of every retry decision
        self._n = 0

    # ------------------------------------------------------------------ reads (readAs labs-ops)
    def _acs(self, template_id: str) -> list:
        return self.ledger.active_contracts([self.party, self.ops], [template_id])

    def handles(self) -> PoolHandles:
        """Read the pool's singleton contracts (the batcher keeps no state between batches)."""
        ledgers = [e for e in self._acs(T.POOL_LEDGER) if e.args.get("ops") == self.ops]
        if len(ledgers) != 1:
            raise TransportError("CONTRACT_NOT_FOUND", 404, f"expected one PoolLedger, found {len(ledgers)}")
        lg = ledgers[0]
        h = PoolHandles(lg.contract_id, int(lg.args["batchSeq"]), lg.args["poolId"], lg.args["configCid"])
        one = lambda tid: next((e.contract_id for e in self._acs(tid)), None)   # noqa: E731
        h.treasury_cid = one(T.TREASURY_LEDGER)
        h.freeze_cid = one(T.FREEZE_LIST)
        feeds = self._acs(T.TCPI_FEED)
        h.feed_cid = feeds[-1].contract_id if feeds else None
        h.delegation_cid = next((e.contract_id for e in self._acs(T.BATCHER_DELEGATION)
                                 if e.args.get("batcher") == self.party and e.args.get("active", True)), None)
        for key, tid in (("licenceCid", T.LICENCE_LEDGER), ("curatorCid", T.CURATOR_FEE_LEDGER),
                         ("snapshotCid", T.POOL_SNAPSHOT)):
            cid = one(tid)
            if cid:
                h.satellites[key] = cid
        h.positions = {e.args["positionId"]: e.contract_id for e in self._acs(T.LOAN_POSITION)}
        h.opportunities = len(self._acs(T.LIQUIDATION_OPPORTUNITY))
        return h

    def pending(self) -> List[PendingIntent]:
        """Every open ``PoolIntent`` of this pool, minus quarantined ones, in ledger order."""
        out = []
        for e in self._acs(T.POOL_INTENT):
            a = e.args
            if a.get("ops") != self.ops or e.contract_id in self.quarantine:
                continue
            op = a["op"]
            tag = op.get("tag") if isinstance(op, dict) else getattr(op, "tag", "")
            out.append(PendingIntent(e.contract_id, a["requester"], a["intentId"], tag, P.OP_CLASS.get(tag, 6),
                                     _secs(a["requestedAt"]), (op.get("positionId") if isinstance(op, dict) else None)))
        return sorted(out, key=lambda q: q.key)

    # ------------------------------------------------------------------ ordering and quotas
    def select(self, pending: Sequence[PendingIntent], k: int) -> List[PendingIntent]:
        """Take up to ``min(k, maxItems)`` intents in key order, at most ``maxPerRequester`` each.

        Intents over a requester's quota wait for the next batch instead of being rejected
        on-ledger (``labs/IntentQuotaExceeded`` stays a safety net, not a routine outcome).
        """
        limit = max(1, min(k, self.params.max_items))
        per: Dict[str, int] = {}
        out: List[PendingIntent] = []
        for q in sorted(pending, key=lambda x: x.key):
            if len(out) >= limit:
                break
            if per.get(q.requester, 0) >= self.params.max_per_requester:
                continue
            per[q.requester] = per.get(q.requester, 0) + 1
            out.append(q)
        return out

    # ------------------------------------------------------------------ the batch command
    def _args(self, h: PoolHandles, entries: Sequence[PendingIntent], mode: str, batch_time: int, ref: str) -> dict:
        items = []
        for q in entries:
            it = {"tag": "ItemIntent", "intentCid": q.cid}
            pid = q.position_id
            if pid and pid in h.positions:
                it["positionCid"] = h.positions[pid]
            items.append(it)
        args = {"batchTime": self.time_arg(batch_time), "expectedSeq": h.seq, "mode": mode, "items": items,
                "batchRef": ref}
        for k, v in (("freezeCid", h.freeze_cid), ("feedCid", h.feed_cid), ("treasuryCid", h.treasury_cid)):
            if v:
                args[k] = v
        if h.satellites:
            args["satellites"] = dict(h.satellites)
        return args

    def _submit(self, h: PoolHandles, entries: Sequence[PendingIntent], mode: str, ref: str):
        batch_time = int(self.clock())                     # floor(now)
        cmd = ExerciseCommand(T.BATCHER_DELEGATION, h.delegation_cid, "Batch_Apply",
                              {"ledgerCid": h.ledger_cid, "args": self._args(h, entries, mode, batch_time, ref)})
        sub = Submission(act_as=[self.party], read_as=[self.ops], commands=[cmd],
                         command_id=batch_command_id(h.pool_id, h.seq))
        return self.ledger.submit(sub)

    def run_batch(self, entries: Sequence[PendingIntent], mode: str = "Strict", *, priority: bool = False,
                  max_attempts: int = 8) -> BatchReport:
        """Submit one batch with the retry map; bisects on stale contracts (returns the last report)."""
        entries = list(entries)
        attempts = 0
        quarantined: List[str] = []
        while True:
            attempts += 1
            h = self.handles()
            self._n += 1
            ref = f"b{h.seq + 1:05d}" + ("-prio" if priority else "")
            try:
                tx = self._submit(h, entries, mode, ref)
            except LabsError as exc:
                if exc.error_id == "labs/SeqMismatch" and attempts < max_attempts:
                    self.retries.append(("labs/SeqMismatch", "read_seq", 0.0))
                    continue                                   # re-read the ledger and its seq
                raise
            except TransportError as exc:
                rule = retry_rule(exc.code, exc.http_status)
                if attempts >= max_attempts:
                    raise
                if exc.code in TIMEOUT_CODES:
                    self._shrink()
                    entries = entries[:max(1, len(entries) // 2)]
                    self.retries.append((exc.code, "halve_k", 0.0))
                    continue
                if rule.action == "backoff":
                    delay = rule.delays_ms()[min(attempts - 1, len(rule.delays_ms()) - 1)] / 1000.0
                    self.retries.append((exc.code, "backoff", delay))
                    self.sleep(delay)
                    continue
                if rule.action == "restamp":
                    self.retries.append((exc.code, "restamp", 0.0))
                    continue                                   # batchTime is re-stamped on resubmit
                if rule.action == "read_seq":
                    self.retries.append((exc.code, "read_seq", 0.0))
                    if self.handles().seq > h.seq:             # the batch already committed
                        return self._report_committed_elsewhere(h, entries, mode, priority, attempts)
                    continue
                if rule.action == "refresh_bisect":
                    self.retries.append((exc.code, "refresh_bisect", 0.0))
                    return self._bisect(entries, mode, priority, attempts, quarantined)
                raise
            report = self._report(h, tx, entries, mode, priority, attempts, ref)
            report.quarantined = quarantined
            return report

    def _bisect(self, entries, mode, priority, attempts, quarantined) -> BatchReport:
        """Drop intents that are no longer active; if all are active, split the batch in two."""
        live = {e.contract_id for e in self._acs(T.POOL_INTENT)}
        stale = [q for q in entries if q.cid not in live]
        if stale:
            for q in stale:
                self.quarantine.append(q.cid)
                quarantined.append(q.cid)
            rest = [q for q in entries if q.cid in live]
            if not rest:
                h = self.handles()
                return BatchReport(h.seq, "none", mode, priority, 0, 0, 0, 0, self.k, "", attempts,
                                   quarantined=quarantined)
            rep = self.run_batch(rest, mode, priority=priority)
            rep.quarantined = quarantined + rep.quarantined
            rep.attempts += attempts
            return rep
        if len(entries) == 1:                                  # the offender is a referenced contract
            self.quarantine.append(entries[0].cid)
            h = self.handles()
            return BatchReport(h.seq, "none", mode, priority, 0, 0, 0, 0, self.k, "", attempts,
                               quarantined=quarantined + [entries[0].cid])
        mid = len(entries) // 2
        first = self.run_batch(entries[:mid], mode, priority=priority)
        second = self.run_batch(entries[mid:], mode, priority=priority)
        second.quarantined = quarantined + first.quarantined + second.quarantined
        second.attempts += attempts + first.attempts
        return second

    def _report_committed_elsewhere(self, h, entries, mode, priority, attempts) -> BatchReport:
        rep = BatchReport(h.seq + 1, "dedup", mode, priority, len(entries), len(entries), 0, 0, self.k,
                          batch_command_id(h.pool_id, h.seq), attempts, intents=list(entries))
        self.reports.append(rep)
        return rep

    def _report(self, h, tx, entries, mode, priority, attempts, ref) -> BatchReport:
        out = tx.exercise_result or {}
        outcomes = list(out.get("outcomes", []))
        filled = sum(1 for o in outcomes if o.get("tag") == "Filled")
        nbytes = int(getattr(tx, "bytes_estimate", 0) or 0)
        classes: Dict[str, int] = {}
        for q in entries:
            name = P.CLASS_NAMES[q.op_class] if q.op_class < len(P.CLASS_NAMES) else str(q.op_class)
            classes[name] = classes.get(name, 0) + 1
        rep = BatchReport(int(out.get("newSeq", h.seq + 1)), ref, mode, priority, len(entries), filled,
                          len(outcomes) - filled, nbytes, self.k, batch_command_id(h.pool_id, h.seq), attempts,
                          outcomes, list(entries), ledger_cid=out.get("ledgerCid"),
                          update_id=getattr(tx, "update_id", None), classes=classes)
        self._adapt(nbytes)
        self.reports.append(rep)
        if self.on_commit:
            self.on_commit(rep, tx)
        return rep

    # ------------------------------------------------------------------ adaptive K
    def _shrink(self) -> None:
        self.k = max(1, self.k // 2)
        self.k_history.append(self.k)

    def _adapt(self, nbytes: int) -> None:
        """Halve K when the batch used more than the byte cap; otherwise double it (cap 100)."""
        if nbytes > self.byte_cap:
            self._shrink()
        else:
            self.k = min(self.k_cap, self.k * 2)
            self.k_history.append(self.k)

    # ------------------------------------------------------------------ the loop
    def flush(self, mode: str = "Strict", *, max_batches: int = 10_000) -> List[BatchReport]:
        """Run batches until no intent is pending. A liquidation priority batch goes first.

        In ``Strict`` mode a refused item fails its whole batch (``LabsError``): the batcher
        then cancels that batch's intents as their requesters (so the queue is not poisoned)
        and re-raises. ``Lenient`` mode rejects items one by one inside the batch.
        """
        done: List[BatchReport] = []
        for _ in range(max_batches):
            pending = self.pending()
            if not pending:
                return done
            prio = [q for q in pending if q.op_class == 1]
            if prio and (self.handles().opportunities or len(prio) == len(pending)):
                chosen = self.select(prio, self.k_cap)        # class 1 only, K up to 100
                is_prio = True
            else:
                chosen = self.select(pending, self.k)
                is_prio = False
            try:
                done.append(self.run_batch(chosen, mode, priority=is_prio))
            except LabsError:
                self.cancel(chosen)
                raise
        raise RuntimeError("flush did not converge")

    def cancel(self, entries: Sequence[PendingIntent]) -> None:
        """Archive intents as their requesters (``PoolIntent_Cancel``) after a Strict failure."""
        for q in entries:
            try:
                self.ledger.submit(Submission(act_as=[q.requester], commands=[
                    ExerciseCommand(T.POOL_INTENT, q.cid, "PoolIntent_Cancel", {})]))
            except (LabsError, TransportError):
                self.quarantine.append(q.cid)

    @staticmethod
    def backoff_schedule(code: str = "LOCAL_VERDICT_LOCKED_CONTRACTS") -> List[float]:
        """The un-jittered backoff ceilings (seconds) of the b.4 retry map for ``code``."""
        return [ms / 1000.0 for ms in retry_rule(code).delays_ms()]
