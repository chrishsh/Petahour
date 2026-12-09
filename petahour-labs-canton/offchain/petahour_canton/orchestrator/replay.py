"""Replay a reference trace through the simulated ledger (the simulator half of T-PAR).

``reference.traces`` records scenarios step by step with the state the exact Python reference
expects after each step. :func:`replay_on_world` runs the same steps through a fresh
``World.offline`` -- every intent goes through ``IntentFactory_Submit`` and the batcher's
``Batch_Apply`` on the simulated Canton ledger (decentralized labs-ops, 2-of-3 confirmation),
every print through the federation's ``TcpiFeed_Publish`` -- and compares, after every step, the
fill (or the error id and meta) and the full ``PoolView`` read back from the ledger.

Trace party names are the ``World`` names (senior1, borrower1, curator, treasury, anyone, ...).
Party ids in ops and error meta are translated both ways.

Expired intents. ``IntentFactory_Submit`` refuses a deadline that has already passed
(``labs/BadDeadline``), so an item whose trace deadline lies before the batch is submitted
back-dated (ledger time = deadline - 1 s, inside the 60 s skew bound): an intent that was sent in
time and expired while queued. Its ``requestedAt`` is therefore 1 s earlier than in the trace,
which only moves it within its class; the batch then rejects it ``labs/IntentExpired`` and it
still counts towards its requester's quota, exactly as in the reference (``backdated`` lists them).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from ..config import START
from ..errors import LabsError
from ..reference import traces as TR

FILL_KEYS = ("assetsIn", "assetsOut", "refund", "sharesMinted", "sharesBurned", "fee", "repaid", "badDebt",
             "seizedHourAtoms")


@dataclass
class ReplayResult:
    name: str
    steps: int = 0
    mismatches: List[str] = field(default_factory=list)
    backdated: List[str] = field(default_factory=list)
    world: Any = None

    @property
    def ok(self) -> bool:
        return not self.mismatches


def _meta_names(w, meta: Optional[dict]) -> dict:
    return {k: w.name(v) if isinstance(v, str) else v for k, v in dict(meta or {}).items()}


def _op_for_ledger(w, op: dict, start: int) -> dict:
    """Trace op JSON -> the simulator's intent op (names -> party ids, receipt expiry offsets -> time)."""
    out = dict(op)
    if "borrower" in out:
        out["borrower"] = w.party(out["borrower"])
    if "receipts" in out:
        out["receipts"] = [{"receiptId": r["receiptId"], "owner": w.party(r["owner"]), "hours": r["hours"],
                            "expiry": start + int(r["expiryOffset"]), "sku": r.get("sku", "B200"),
                            "passportId": r.get("passportId", "pp-0001"), "bailmentHash": ""}
                           for r in out["receipts"]]
    return out


def replay_on_world(trace: dict, start: int = START, *, stop_at_first: bool = False) -> ReplayResult:
    """Run ``trace`` on a fresh simulated World; returns the mismatches (empty = parity)."""
    from .world import World

    res = ReplayResult(trace["name"])
    p = TR.params_from_json(trace["params"], start)
    w = World.offline(params=p, start=start)
    w.bootstrap()
    w.auto_advance = False                          # prints are stamped exactly at the trace's t
    res.world = w
    for n in trace["setup"].get("ineligible", []):
        w.freeze(n)                                 # simulator eligibility = the freeze list
    if trace["setup"].get("answer") is not None:
        w.publish_tcpi(answer=trace["setup"]["answer"])

    def bad(i, label, got, want):
        if got != want:
            res.mismatches.append(f"{trace['name']} step {i} {label}: got {got!r} want {want!r}")

    for i, st in enumerate(trace["steps"]):
        res.steps += 1
        t = start + st["t"]
        if t > w.now:
            w.advance(t - w.now)
        exp = st["expect"]
        try:
            if st["kind"] == "publish":
                w.publish_tcpi(answer=st["answer"], emergency=st["emergency"], local_checks=False)
                bad(i, "ok", True, exp["ok"])
                continue
            if st["kind"] in ("intent", "housekeeping"):
                row = w._act("replay", st["requester"], _op_for_ledger(w, st["op"], start))
                bad(i, "ok", True, exp["ok"])
                bad(i, "fill", {k: row.get(k) for k in FILL_KEYS}, exp.get("fill"))
            else:
                ids: Dict[str, str] = {}
                want = {o["ref"]: o for o in exp.get("outcomes", [])}
                w._deferred += 1
                try:
                    for it in st["items"]:
                        kw = {}
                        if it.get("deadline") is not None:
                            kw["deadline"] = start + it["deadline"]
                            if kw["deadline"] <= w.now:
                                kw["ledger_time"] = kw["deadline"] - 1
                                res.backdated.append(f"{trace['name']} step {i} {it['intentId']}")
                        mine = w._intent(it["requester"], _op_for_ledger(w, it["op"], start), **kw)
                        ids[mine] = it["intentId"]
                finally:
                    w._deferred -= 1
                entries = [q for q in w.batcher.pending() if q.intent_id in ids]
                rep = w.batcher.run_batch(entries, st["mode"])
                got = {}
                for o in rep.outcomes:
                    ref = ids.get(o["ref"], o["ref"])
                    if o["tag"] == "Filled":
                        got[ref] = {"ref": ref, "filled": True,
                                    "fill": {k: o["outcome"].get(k) for k in FILL_KEYS}}
                    else:
                        rj = o["rejection"]
                        got[ref] = {"ref": ref, "filled": False, "error": rj["errorId"],
                                    "meta": _meta_names(w, dict(tuple(m) for m in rj.get("meta", [])))}
                bad(i, "outcomes", got, {k: dict(v, meta=_meta_names(w, v.get("meta"))) if "meta" in v else v
                                          for k, v in want.items()})
                bad(i, "ok", True, exp["ok"])
            bad(i, "state", w.state_json(start), exp.get("state"))
        except LabsError as e:
            bad(i, "error", (False, e.error_id, _meta_names(w, e.meta)),
                (exp["ok"], exp.get("error"), _meta_names(w, exp.get("meta"))))
            if exp["ok"] is False and st["kind"] != "publish" and _last_state(trace, i) is not None:
                bad(i, "state after refusal", w.state_json(start), _last_state(trace, i))
        if stop_at_first and res.mismatches:
            break
    return res


def _last_state(trace: dict, i: int) -> Optional[dict]:
    """The most recent expected state before step ``i`` (a refused step changes nothing)."""
    for st in reversed(trace["steps"][:i]):
        s = st["expect"].get("state")
        if s is not None:
            return s
    return None
