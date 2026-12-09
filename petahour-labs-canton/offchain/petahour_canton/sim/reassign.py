"""Reassignment of a contract between synchronizers (BUILD_SPEC d.4 "Reassignment").

Canton/Daml concept
-------------------
A contract lives on exactly one synchronizer at a time. To use it together with contracts
on another synchronizer it must be **reassigned**, in two separate steps:

1. **unassign** on the source synchronizer: the contract leaves the source; it is now *in
   flight*, active nowhere, and any attempt to use it fails with ``CONTRACT_NOT_FOUND``;
2. **assign** on the target synchronizer: the contract becomes active there and its
   *reassignment counter* goes up by one.

The steps are distinct transactions ordered by different sequencers, so there is **no
atomicity across synchronizers**: if the target halts after the unassign, the contract stays
in flight (a *stall*); any stakeholder can complete the assign later (*repair*). Both steps
require every stakeholder to be hosted on participants connected to both synchronizers,
otherwise ``REASSIGNMENT_NOT_POSSIBLE``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from ..errors import TransportError
from .engine import canonical_json, sha256_hex

#: the sandbox measurement for one full reassignment (unassign + assign), seconds
REASSIGN_LATENCY_S = 0.71


@dataclass
class Reassignment:
    rid: str
    cid: str
    source: str
    target: str
    submitter: str
    unassign_offset: int
    assign_offset: Optional[int] = None
    counter: Optional[int] = None

    @property
    def completed(self) -> bool:
        return self.assign_offset is not None


def _check_hosting(sim, rec, source: str, target: str) -> None:
    for party in sorted(rec.stakeholders):
        hosts = sim.hosts_of(party)
        if not any(source in sim.connected(pid) and target in sim.connected(pid) for pid in hosts):
            raise TransportError("REASSIGNMENT_NOT_POSSIBLE", 400,
                                 f"stakeholder {party} has no participant connected to both {source} and {target}")


def _check_submitter(sim, rec, submitter: str, sync: str) -> str:
    if submitter not in rec.stakeholders:
        raise TransportError("INVALID_ARGUMENT", 400, f"{submitter} is not a stakeholder of the contract")
    for pid in sim.hosts_of(submitter):
        if sim.can_submit(submitter, pid) and sync in sim.connected(pid) and pid not in sim.down:
            return pid
    raise TransportError("SUBMITTER_CANNOT_ACT_VIA_PARTICIPANT", 403,
                         f"no live participant can submit for {submitter} on {sync}")


def unassign(sim, cid: str, source: str, target: str, submitter: str) -> Reassignment:
    """Step 1: remove the contract from ``source``; it is in flight until assigned."""
    rec = sim.store.get(cid)
    if rec is None or not rec.active or rec.synchronizer != source:
        raise TransportError("INVALID_ARGUMENT", 400, f"contract is not active on {source}")
    if source == target:
        raise TransportError("INVALID_ARGUMENT", 400, "source and target are the same synchronizer")
    sim.topology.sync(target)
    pid = _check_submitter(sim, rec, submitter, source)
    _check_hosting(sim, rec, source, target)
    rid = "rsg-" + sha256_hex(f"{cid}:{rec.counter}:{source}:{target}")[:24]
    size = len(canonical_json(rec.args)) + 200
    offset = sim._sequence_step(source, pid, rec, size, kind="unassigned", rid=rid)
    rec.close(offset)
    rec.in_flight = rid
    r = Reassignment(rid, cid, source, target, submitter, offset)
    sim.reassignments[rid] = r
    return r


def assign(sim, rid: str, submitter: Optional[str] = None) -> Reassignment:
    """Step 2: activate the in-flight contract on the target and bump its counter."""
    r = sim.reassignments.get(rid)
    if r is None:
        raise TransportError("INVALID_ARGUMENT", 400, f"unknown reassignment {rid}")
    if r.completed:
        raise TransportError("INVALID_ARGUMENT", 400, f"reassignment {rid} already assigned")
    rec = sim.store[r.cid]
    submitter = submitter or r.submitter
    pid = _check_submitter(sim, rec, submitter, r.target)
    size = len(canonical_json(rec.args)) + 200
    offset = sim._sequence_step(r.target, pid, rec, size, kind="assigned", rid=rid)   # may raise: stall
    rec.counter += 1
    rec.synchronizer = r.target
    rec.in_flight = None
    rec.segments.append([offset, None, r.target])
    r.assign_offset, r.counter = offset, rec.counter
    return r
