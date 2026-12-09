"""``CantonSim``: an in-memory Canton network behind the same ``LedgerApi`` as the live client.

Canton/Daml concept
-------------------
``CantonSim`` is Tier A of the PoC: code written against ``LedgerApi`` runs unchanged on the
simulator or on the local sandbox (``JsonLedgerClient``). One ``submit`` walks through the
protocol a real Canton network runs:

1. **Routing.** The submitting participant must host every ``actAs`` party with Submission
   permission at threshold 1 (a decentralized party such as labs-ops never can). The
   synchronizer is the one all input contracts live on.
2. **Phase 1, interpretation** (``engine``): the participant runs the Daml handlers at the
   transaction's **ledger time** and builds the transaction tree, checking authorization.
3. **Views** (``privacy``): the tree is cut into views, each sent only to the participants of
   its witnesses. The size of what is sent is metered (``traffic``).
4. **Sequencing** (``bft``): the BFT sequencer group orders the message and stamps the
   **record time**, or halts when too few honest sequencers are up.
5. **Phase 2, confirmation** (``confirm``): confirming participants check the ledger-time
   skew, re-execute their views and vote; the mediator applies each party's threshold.
6. **Commit**: the staged creates and archives reach the store; each participant appends its
   projection to its event log; the global offset advances.

Sim-only extras (never used by code that must also run live): ``clock``, ``inject``,
``clear_faults``, ``projection``, ``traffic``, ``visible_contracts``, ``rehost``,
``unassign`` / ``assign``, ``privacy_matrix``, ``contract``, ``sequencers``.
"""

from __future__ import annotations

import base64
import hashlib
import os
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple, Union

from ..config import SEED, START
from ..errors import LabsError, TransportError
from ..ledger.api import CreateAndExercise, Event, ExerciseCommand, Submission, TxResult
from ..ledger.templates import parse_tid, same_template
from . import confirm as CF
from . import privacy as PV
from . import reassign as RS
from . import traffic as TR
from .bft import SequencerGroup, UnsafeConfiguration
from .clock import US, SimClock, check_skew, iso, to_us
from .engine import ContractRecord, Interpreter, Transaction, canonical_json, sha256_hex
from .handlers import REGISTRY
from .topology import CONFIRMING, PRESETS, SUBMISSION, PartyHosting, Topology

SIM_VERSION = "3.7.5-sim"


@dataclass
class TxRecord:
    """The simulator's own log of every attempt that reached the sequencer."""

    update_id: str
    command_id: str
    synchronizer: str
    submitter: str
    outcome: str                                  # "commit" | "reject" | "timeout"
    offset: Optional[int]
    bytes: int
    latency_ms: float
    record_time_us: int
    ledger_time_us: int
    verdict: Optional[CF.Verdict] = None
    shapes: List[Tuple[int, int]] = field(default_factory=list)   # per view: (payload bytes, recipients)


@dataclass
class ProjectedEvent:
    """One entry of a participant's event log (what that participant learned)."""

    offset: int
    update_id: str
    kind: str                                     # created | exercised | fetched | unassigned | assigned
    contract_id: str
    template_id: str
    witnesses: Tuple[str, ...]
    choice: Optional[str] = None
    args: Optional[dict] = None
    synchronizer: Optional[str] = None


class CantonSim:
    """In-memory Canton with the d.2 ``LedgerApi`` plus sim-only fault and time controls."""

    def __init__(self, topology: Union[Topology, str] = "poc", start=START, *, seed: int = SEED,
                 require_vetting: bool = False):
        self.topology: Topology = PRESETS[topology]() if isinstance(topology, str) else topology
        self.clock = SimClock(start)
        self.seed = seed
        self.require_vetting = require_vetting   # reserved: package vetting is recorded by upload_dar, not enforced
        self.sequencers: Dict[str, SequencerGroup] = {s.name: SequencerGroup(s) for s in self.topology.syncs}
        self.mediators_down: Dict[str, int] = {s.name: 0 for s in self.topology.syncs}
        self.down: Set[str] = set()
        self.malicious: Dict[str, str] = {}
        self.extra_latency_ms = 0.0
        self.faults: List[Any] = []
        self.parties: Dict[str, PartyHosting] = {}          # party id -> hosting
        self._by_hint: Dict[str, str] = {}
        self._user_rr = 0
        self.users: Dict[str, dict] = {}
        self.packages: Dict[str, str] = {}
        self.store: Dict[str, ContractRecord] = {}
        self.offset = 0
        self.projections: Dict[str, List[ProjectedEvent]] = {p.pid: [] for p in self.topology.participants}
        self.known: Dict[str, Set[str]] = {p.pid: set() for p in self.topology.participants}
        self.traffic = TR.TrafficMeter()
        self.reassignments: Dict[str, RS.Reassignment] = {}
        self.log: List[TxRecord] = []
        self._dedup: Dict[Tuple[str, str], str] = {}

    # =========================================================================================
    # LedgerApi (d.2)
    # =========================================================================================
    def version(self) -> dict:
        return {"version": SIM_VERSION, "features": {"simulator": True, "topology": self.topology.name}}

    def synchronizers(self) -> List[str]:
        return [s.name for s in self.topology.syncs]

    def allocate_party(self, hint: str, synchronizer_id: Optional[str] = None, *, participant: Optional[str] = None,
                       hosts: Optional[Sequence[Tuple[str, str]]] = None, threshold: Optional[int] = None) -> str:
        """Allocate (idempotently) a party; hosting follows the topology rule for ``hint`` unless given."""
        if hint in self._by_hint:
            return self._by_hint[hint]
        if hosts is not None:
            rule = PartyHosting(hint, tuple(hosts), threshold or 1)
        elif participant is not None:
            rule = PartyHosting(hint, ((participant, SUBMISSION),), 1)
        else:
            rule = self.topology.rule_for(hint)
            if rule is None:
                pids = self.topology.user_participants or (self.topology.default_participant,)
                pid = pids[self._user_rr % len(pids)]
                self._user_rr += 1
                rule = PartyHosting(hint, ((pid, SUBMISSION),), 1)
            else:
                rule = PartyHosting(hint, rule.hosts, threshold or rule.threshold)
        for pid in rule.participants:
            self.topology.participant(pid)
            if synchronizer_id is not None and synchronizer_id not in self.connected(pid):
                raise TransportError("INVALID_ARGUMENT", 400, f"{pid} is not connected to {synchronizer_id}")
        namespace = sha256_hex("|".join(sorted(rule.participants)) + f"|{self.seed}")
        party = f"{hint}::1220{namespace[:60]}"
        self.parties[party] = rule
        self._by_hint[hint] = party
        return party

    def create_user(self, user_id: str, primary_party: str, act_as: List[str], read_as: List[str]) -> None:
        u = self.users.setdefault(user_id, {"primary": primary_party, "act_as": set(), "read_as": set()})
        u["act_as"].update(act_as)
        u["read_as"].update(read_as)

    def upload_dar(self, path: str, synchronizer_id: Optional[str] = None) -> str:
        """Record a DAR as vetted; returns a package id (sha256 of the file, or of the name)."""
        if os.path.exists(path):
            with open(path, "rb") as fh:
                pkg = hashlib.sha256(fh.read()).hexdigest()
        else:
            pkg = sha256_hex(os.path.basename(path))
        self.packages[os.path.basename(path)] = pkg
        return pkg

    def ledger_end(self) -> int:
        return self.offset

    def active_contracts(self, parties: List[str], template_ids: Optional[List[str]] = None,
                         at_offset: Optional[int] = None) -> List[Event]:
        """The ACS as Canton returns it: only contracts one of ``parties`` is a stakeholder of."""
        off = self.offset if at_offset is None else at_offset
        ps = set(parties)
        out = []
        for rec in self.store.values():
            if not (rec.stakeholders & ps) or not rec.active_at(off):
                continue
            if template_ids and not any(same_template(rec.template_id, t) for t in template_ids):
                continue
            out.append(self._created_event(rec, sorted(rec.stakeholders & ps)))
        out.sort(key=lambda e: (e.offset or 0, e.contract_id))
        return out

    def submit(self, sub: Submission, *, ledger_time=None, forge: Optional[Callable[[Transaction], None]] = None,
               participant: Optional[str] = None) -> TxResult:
        """Run one transaction through routing, interpretation, sequencing and confirmation.

        Sim-only keyword arguments: ``ledger_time`` (seconds as int/float, ISO text or a
        datetime, as everywhere in ``sim.clock``; default: the clock), ``forge`` (a malicious
        submitter tampers with the interpreted transaction before sending it), ``participant``
        (force the submitting node).
        """
        self._check_user(sub)
        key = (sub.user_id, sub.command_id)
        if key in self._dedup:
            raise TransportError("DUPLICATE_COMMAND", 409, f"command {sub.command_id} already committed")
        pid = participant or self._submitting_participant(sub.act_as, sub.read_as)
        if pid in self.down:
            raise TransportError("UNAVAILABLE", 503, f"submitting participant {pid} is down")
        sync = self._choose_sync(sub, pid)
        lt_us = to_us(ledger_time) if ledger_time is not None else self.clock.now_us
        disclosed = {d.contract_id for d in sub.disclosed}
        seed = f"{self.seed}:{sub.command_id}:{self.offset + 1}"

        readers = set(sub.act_as) | set(sub.read_as)

        def interpret() -> Transaction:
            # Canton 3 contract visibility: an input must have an actAs/readAs party among its
            # stakeholders, or be explicitly disclosed. (Divulged contracts cannot be used.)
            interp = Interpreter(self.store, REGISTRY, synchronizer=sync, ledger_time_us=lt_us, seed=seed,
                                 can_see=lambda cid: cid in disclosed or bool(self.store[cid].stakeholders & readers))
            return interp.run(sub.commands, sub.act_as)

        tx = interpret()                                   # LabsError / TransportError: nothing is sent
        if forge is not None:
            forge(tx)
            tx.forged = True

        # --- views, recipients, traffic -----------------------------------------------------------
        wit = PV.witnesses(tx)
        vs = PV.views(tx)
        shapes = []
        all_recipients: Set[str] = set()
        for v in vs:
            rec_pids = self._participants_of(v.witnesses, sync)
            all_recipients |= rec_pids
            shapes.append((v.payload_bytes(tx), len(rec_pids)))
        nbytes = TR.tx_bytes(shapes)
        update_id = "1220" + sha256_hex(seed)[:60]
        rt_us = self.clock.now_us
        seq = self.sequencers[sync]
        seq.order(update_id, pid, tuple(sorted(all_recipients)), len(vs), nbytes, rt_us)  # may halt
        self.traffic.record(pid, nbytes, self.clock.now)    # sequenced messages are paid, even if rejected
        latency = seq.latency_ms() + self.extra_latency_ms
        record = TxRecord(update_id, sub.command_id, sync, pid, "reject", None, nbytes, latency, rt_us, lt_us,
                          shapes=shapes)
        self.log.append(record)

        # --- phase 2: ledger-time check, re-execution, votes, mediator -----------------------------
        spec = self.topology.sync(sync)
        check_skew(lt_us, rt_us, spec.max_skew_s)
        verdict = self._confirm(tx, wit, sync, interpret, latency, submitter=pid if forge is not None else None)
        record.verdict = verdict
        record.outcome = verdict.outcome
        if verdict.outcome == "timeout":
            self.clock.advance(spec.confirmation_timeout_s)
            raise TransportError(CF.TIMEOUT_CODE, 504, verdict.reason)
        if verdict.outcome == "reject":
            raise TransportError(verdict.reason, 409, f"mediator rejected: {verdict.reason}")

        # --- commit ---------------------------------------------------------------------------------
        self.offset += 1
        record.offset = self.offset
        self._commit(tx, wit, update_id, sync)
        self._dedup[key] = update_id
        events = self._events_for(tx, wit, set(sub.act_as) | set(sub.read_as), sync)
        return TxResult(update_id, self.offset, events, tx.first_exercise_result(), nbytes,
                        command_id=sub.command_id, synchronizer_id=sync, record_time=iso(rt_us),
                        paid_traffic_cost=nbytes)

    def reassign(self, contract_id: str, source: str, target: str, submitter: str) -> Dict[str, Any]:
        """Unassign then assign: two transactions. If the assign fails the contract stays in flight
        and the raised error carries ``reassignment_id`` so a stakeholder can ``assign`` later."""
        r = RS.unassign(self, contract_id, source, target, submitter)
        try:
            RS.assign(self, r.rid, submitter)
        except TransportError as exc:
            exc.reassignment_id = r.rid
            raise
        half = round(RS.REASSIGN_LATENCY_S * 1000 / 2)
        return {"unassignMs": half, "assignMs": half, "counter": r.counter, "reassignmentId": r.rid,
                "unassignOffset": r.unassign_offset, "assignOffset": r.assign_offset}

    # =========================================================================================
    # Sim-only extras
    # =========================================================================================
    def inject(self, fault: Any) -> None:
        """Inject one fault (``confirm.ParticipantDown`` ... ``confirm.Latency``)."""
        if isinstance(fault, CF.ParticipantDown):
            self.topology.participant(fault.pid)
            self.down.add(fault.pid)
        elif isinstance(fault, CF.ParticipantMalicious):
            self.topology.participant(fault.pid)
            self.malicious[fault.pid] = fault.mode
        elif isinstance(fault, CF.SequencerCrash):
            g = self.sequencers[fault.sync]
            g.set_faults(g.crashed + fault.k, g.byzantine)
        elif isinstance(fault, CF.SequencerByzantine):
            g = self.sequencers[fault.sync]
            g.set_faults(g.crashed, g.byzantine + fault.k)      # > f raises UnsafeConfiguration
        elif isinstance(fault, CF.MediatorDown):
            spec = self.topology.sync(fault.sync)
            self.mediators_down[fault.sync] = min(spec.mediators, self.mediators_down[fault.sync] + fault.k)
        elif isinstance(fault, CF.Latency):
            self.extra_latency_ms += fault.ms
        else:
            raise TypeError(f"unknown fault {fault!r}")
        self.faults.append(fault)

    def clear_faults(self) -> None:
        self.down.clear()
        self.malicious.clear()
        self.extra_latency_ms = 0.0
        for g in self.sequencers.values():
            g.set_faults(0, 0)
        for s in self.mediators_down:
            self.mediators_down[s] = 0
        self.faults.clear()

    def rehost(self, party: str, hosts: Sequence[Tuple[str, str]], threshold: int) -> PartyHosting:
        """A topology transaction: change a party's hosting and threshold (ADR 7.3 bootstrap step 3).

        Newly added hosts receive the party's active contracts (Canton's party replication)."""
        old = self.parties[party]
        rule = PartyHosting(old.hint, tuple(hosts), threshold)
        for pid in rule.participants:
            self.topology.participant(pid)
            for rec in self.store.values():
                if party in rec.stakeholders and rec.active:
                    self.known[pid].add(rec.cid)
        self.parties[party] = rule
        return rule

    def projection(self, participant: str) -> List[ProjectedEvent]:
        """Everything ``participant`` learned, in offset order."""
        return list(self.projections[participant])

    def visible_contracts(self, party: str, active_only: bool = True) -> Set[str]:
        """Contracts ``party`` has *witnessed* being created (a superset of its ACS)."""
        seen = set()
        for pid in self.hosts_of(party):
            for ev in self.projections[pid]:
                if ev.kind == "created" and party in ev.witnesses:
                    seen.add(ev.contract_id)
        if active_only:
            seen = {c for c in seen if self.store[c].active}
        return seen

    def privacy_matrix(self, parties: Dict[str, str], templates: Dict[str, str]) -> Dict[str, Dict[str, int]]:
        return PV.privacy_matrix(self, parties, templates)

    def contract(self, cid: str) -> ContractRecord:
        return self.store[cid]

    def unassign(self, contract_id: str, source: str, target: str, submitter: str) -> str:
        return RS.unassign(self, contract_id, source, target, submitter).rid

    def assign(self, reassignment_id: str, submitter: Optional[str] = None) -> Dict[str, Any]:
        r = RS.assign(self, reassignment_id, submitter)
        return {"counter": r.counter, "assignOffset": r.assign_offset}

    def party(self, hint: str) -> str:
        return self._by_hint[hint]

    def add_participant(self, pid: str, operator: str, syncs: Optional[Sequence[str]] = None) -> None:
        """Add a participant node (e.g. the 13 super-validator nodes hosting a MainNet registry party)."""
        from .topology import ParticipantSpec
        if any(p.pid == pid for p in self.topology.participants):
            return
        self.topology.participants.append(ParticipantSpec(pid, operator, tuple(syncs or self.synchronizers())))
        self.projections[pid] = []
        self.known[pid] = set()

    def disclose(self, cid: str, reader: Optional[str] = None):
        """A ``Disclosed`` for ``cid`` built from its create event (as a stakeholder would hand it over)."""
        from ..ledger.api import Disclosed
        rec = self.store[cid]
        ev = self._created_event(rec, sorted(rec.stakeholders))
        return Disclosed(rec.template_id, cid, ev.created_event_blob, rec.synchronizer)

    # =========================================================================================
    # topology helpers
    # =========================================================================================
    def hosting(self, party: str) -> PartyHosting:
        try:
            return self.parties[party]
        except KeyError:
            raise TransportError("PARTY_NOT_KNOWN_ON_LEDGER", 404, f"unknown party {party}") from None

    def hosts_of(self, party: str) -> List[str]:
        return self.hosting(party).participants if party in self.parties else []

    def connected(self, pid: str) -> Tuple[str, ...]:
        return self.topology.participant(pid).syncs

    def can_submit(self, party: str, pid: str) -> bool:
        return party in self.parties and self.parties[party].can_submit_from(pid)

    def _participants_of(self, parties: Iterable[str], sync: str) -> Set[str]:
        return {pid for p in parties for pid in self.hosts_of(p) if sync in self.connected(pid)}

    def _check_user(self, sub: Submission) -> None:
        u = self.users.get(sub.user_id)
        if u is None:
            return                                  # an unknown user id is treated as the admin user
        missing = set(sub.act_as) - u["act_as"] or set(sub.read_as) - (u["read_as"] | u["act_as"])
        if missing:
            raise TransportError("PERMISSION_DENIED", 403, f"user {sub.user_id} lacks rights for {sorted(missing)}")

    def _submitting_participant(self, act_as: Sequence[str], read_as: Sequence[str]) -> str:
        if not act_as:
            raise TransportError("INVALID_ARGUMENT", 400, "actAs is empty")
        for p in list(act_as) + list(read_as):
            self.hosting(p)
        for spec in self.topology.participants:
            pid = spec.pid
            if all(self.can_submit(p, pid) for p in act_as) and all(pid in self.hosts_of(p) for p in read_as):
                return pid
        raise TransportError("SUBMITTER_CANNOT_ACT_VIA_PARTICIPANT", 403,
                             f"no single participant can submit as {list(act_as)} (Submission permission at threshold 1)")

    def _choose_sync(self, sub: Submission, pid: str) -> str:
        inputs = set()
        for cmd in sub.commands:
            if isinstance(cmd, ExerciseCommand):
                rec = self.store.get(cmd.contract_id)
                if rec is not None and rec.active:
                    inputs.add(rec.synchronizer)
        for d in sub.disclosed:
            rec = self.store.get(d.contract_id)
            if rec is not None and rec.active:
                inputs.add(rec.synchronizer)
        if sub.synchronizer_id is not None:
            self.topology.sync(sub.synchronizer_id)
            sync = sub.synchronizer_id
            if inputs and inputs != {sync}:
                raise TransportError("PRESCRIBED_SYNCHRONIZER_ID_MISMATCH", 400,
                                     f"inputs are on {sorted(inputs)}, not {sync}")
        elif len(inputs) > 1:
            raise TransportError("NO_SYNCHRONIZER_FOR_SUBMISSION", 400,
                                 f"inputs on several synchronizers {sorted(inputs)}: reassign first")
        elif inputs:
            sync = inputs.pop()
        else:
            sync = next(s for s in self.synchronizers() if s in self.connected(pid))
        if sync not in self.connected(pid):
            raise TransportError("NO_SYNCHRONIZER_FOR_SUBMISSION", 400, f"{pid} is not connected to {sync}")
        for d in sub.disclosed:
            if d.synchronizer_id is not None and d.synchronizer_id != sync:
                raise TransportError("DISCLOSED_CONTRACTS_SYNCHRONIZER_ID_MISMATCH", 400,
                                     f"disclosed {d.contract_id[:16]}... pinned to {d.synchronizer_id}, tx on {sync}")
        return sync

    # =========================================================================================
    # confirmation and commit
    # =========================================================================================
    def _confirming_parties(self, tx: Transaction) -> Set[str]:
        out: Set[str] = set()
        for n in tx.nodes:
            out.update(n.signatories)
            if n.kind in ("exercise", "fetch"):
                out.update(n.actors)
        return out

    def _confirm(self, tx: Transaction, wit, sync: str, interpret: Callable[[], Transaction],
                 latency_ms: float, submitter: Optional[str] = None) -> CF.Verdict:
        """Phase 2. Honest participants re-execute the commands and compare, view by view, what
        they were sent with what they compute; ``submitter`` (a forging node) approves its own."""
        spec = self.topology.sync(sync)
        confirming: Dict[str, Tuple[List[str], int]] = {}
        voters: Set[str] = set()
        for party in self._confirming_parties(tx):
            rule = self.hosting(party)
            hosts = [pid for pid in rule.confirming if sync in self.connected(pid)]
            confirming[party] = (hosts, rule.threshold)
            voters.update(hosts)
        honest: Optional[Transaction] = None
        honest_failed = False
        votes: Dict[str, Optional[str]] = {}
        reasons: Dict[str, str] = {}
        for pid in sorted(voters):
            if pid in self.down:
                votes[pid] = None
                continue
            mode = self.malicious.get(pid)
            if mode == "reject_all":
                votes[pid], reasons[pid] = CF.REJECT, CF.REASON_MALICIOUS
                continue
            if mode == "approve_all" or pid == submitter:
                votes[pid] = CF.APPROVE
                continue
            if honest is None and not honest_failed:
                try:
                    honest = interpret()                    # deterministic re-execution of the commands
                except (LabsError, TransportError):
                    honest_failed = True
            hosted = [p for p, r in self.parties.items() if pid in r.participants]
            if honest_failed:
                votes[pid], reasons[pid] = CF.REJECT, CF.REASON_CONFORMANCE
                continue
            mine = PV.project(tx, hosted, wit)
            ref = PV.project(honest, hosted)
            ok = PV.projection_hash(mine) == PV.projection_hash(ref)
            votes[pid] = CF.APPROVE if ok else CF.REJECT
            if not ok:
                reasons[pid] = CF.REASON_CONFORMANCE
        alive = spec.mediators - self.mediators_down[sync]
        return CF.mediate(confirming, votes, reasons, alive, spec.mediator_threshold, latency_ms,
                          spec.confirmation_timeout_s)

    def _commit(self, tx: Transaction, wit, update_id: str, sync: str) -> None:
        off = self.offset
        for cid, rec in tx.created.items():
            rec.created_offset = off
            rec.segments = [[off, None, sync]]
            self.store[cid] = rec
        for cid in tx.archived:
            rec = self.store[cid]
            rec.archived_offset = off
            rec.close(off)
        for n in tx.nodes:
            parties = wit[n.nid]
            pids = self._participants_of(parties, sync)
            kind = {"create": "created", "exercise": "exercised", "fetch": "fetched"}[n.kind]
            for pid in pids:
                hosted = tuple(sorted(p for p in parties if pid in self.hosts_of(p)))
                self.projections[pid].append(ProjectedEvent(off, update_id, kind, n.cid, n.template_id, hosted,
                                                            n.choice, n.contract_args if n.kind == "create" else n.choice_args,
                                                            sync))
                self.known[pid].add(n.cid)

    def _sequence_step(self, sync: str, pid: str, rec: ContractRecord, size: int, kind: str, rid: str) -> int:
        """One reassignment step: sequence it, meter it, log it for the stakeholders' participants."""
        if pid in self.down:
            raise TransportError("UNAVAILABLE", 503, f"participant {pid} is down")
        recipients = self._participants_of(rec.stakeholders, sync)
        self.sequencers[sync].order(f"{rid}:{kind}", pid, tuple(sorted(recipients)), 1, size, self.clock.now_us)
        self.traffic.record(pid, size, self.clock.now)
        self.offset += 1
        for p in recipients:
            hosted = tuple(sorted(s for s in rec.stakeholders if p in self.hosts_of(s)))
            self.projections[p].append(ProjectedEvent(self.offset, f"{rid}:{kind}", kind, rec.cid, rec.template_id,
                                                      hosted, synchronizer=sync))
            self.known[p].add(rec.cid)
        return self.offset

    def _created_event(self, rec: ContractRecord, witnesses: List[str], offset: Optional[int] = None) -> Event:
        pkg = parse_tid(rec.template_id)[0].lstrip("#")
        blob = base64.b64encode(canonical_json({"cid": rec.cid, "t": rec.template_id, "a": rec.args}).encode()).decode()
        return Event("created", rec.cid, rec.template_id, rec.args, None, None, witnesses,
                     signatories=list(rec.signatories), observers=list(rec.observers), created_event_blob=blob,
                     synchronizer_id=rec.synchronizer, offset=offset or rec.created_offset, package_name=pkg,
                     raw_template_id=rec.template_id, reassignment_counter=rec.counter)

    def _events_for(self, tx: Transaction, wit, readers: Set[str], sync: str) -> List[Event]:
        out = []
        for n in tx.nodes:
            w = sorted(wit[n.nid] & readers)
            if not w or n.kind == "fetch":
                continue
            if n.kind == "create":
                out.append(self._created_event(self.store[n.cid], w, self.offset))
            else:
                out.append(Event("exercised", n.cid, n.template_id, n.choice_args, n.choice, n.result, w,
                                 signatories=list(n.signatories), observers=list(n.observers),
                                 acting_parties=list(n.actors), consuming=n.consuming, synchronizer_id=sync,
                                 offset=self.offset, node_id=n.nid))
        return out


__all__ = ["CantonSim", "TxRecord", "ProjectedEvent", "UnsafeConfiguration"]
