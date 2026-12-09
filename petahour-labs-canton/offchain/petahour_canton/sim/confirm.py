"""Two-phase confirmation and the mediator rule (BUILD_SPEC d.4 "Two-phase confirmation").

Canton/Daml concept
-------------------
Canton commits a transaction without any node seeing all of it:

1. **Phase 1, submission.** The submitting participant interprets the commands, cuts the
   result into views and sends each view (encrypted) to the participants hosting its
   informees, through the sequencer.
2. **Phase 2, confirmation.** Every participant that hosts a **confirming party** (the
   signatories of the touched contracts and the actors of exercises) re-executes its views
   with its own copy of the Daml code and contracts, then votes *approve* or *reject* to the
   mediator. A participant that is down does not vote.
3. **Mediator verdict.** For each confirming party the mediator counts the votes of that
   party's hosting participants against the party's **confirmation threshold**:

   * satisfied when approvals >= threshold;
   * rejected when rejections > (hosting count - threshold), i.e. the threshold can no
     longer be reached;
   * otherwise undecided. If any party is still undecided when the confirmation timeout
     expires, the transaction **times out**.

   The transaction commits iff every confirming party is satisfied *and* enough mediators of
   the mediator group are alive to issue the verdict.

**Safety versus liveness.** With labs-ops at threshold 2 of {P-L, P-T, P-A}:

* one host down: the two others approve, the system stays **live**;
* two hosts down: no verdict can be reached, the transaction **times out**; the system halts
  but nothing wrong commits (**safe**);
* one malicious host that rejects everything is outvoted (live);
* one malicious host that approves an invalid (forged) transaction cannot commit it, because
  the honest re-executions reject and the threshold needs at least one of them.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Mapping, Optional, Sequence, Tuple

APPROVE, REJECT = "approve", "reject"
CONFIRMATION_TIMEOUT_S = 30.0

#: reasons a confirming participant gives when it rejects
REASON_CONFORMANCE = "LOCAL_VERDICT_FAILED_MODEL_CONFORMANCE_CHECK"   # honest re-execution disagrees
REASON_MALICIOUS = "LOCAL_VERDICT_MALFORMED_REQUEST"                  # what a reject_all node claims
TIMEOUT_CODE = "MEDIATOR_SAYS_TX_TIMED_OUT"


# --- fault kinds (inject them with ``CantonSim.inject``) -----------------------------------------

@dataclass(frozen=True)
class ParticipantDown:
    """The participant is unreachable: it neither submits nor votes."""
    pid: str


@dataclass(frozen=True)
class ParticipantMalicious:
    """``reject_all`` votes reject on everything; ``approve_all`` approves without checking."""
    pid: str
    mode: str = "reject_all"

    def __post_init__(self) -> None:
        if self.mode not in ("reject_all", "approve_all"):
            raise ValueError("mode must be reject_all or approve_all")


@dataclass(frozen=True)
class SequencerCrash:
    """``k`` sequencer nodes of ``sync`` are down."""
    sync: str
    k: int


@dataclass(frozen=True)
class SequencerByzantine:
    """``k`` sequencer nodes of ``sync`` equivocate (must be <= f)."""
    sync: str
    k: int


@dataclass(frozen=True)
class MediatorDown:
    """``k`` mediator nodes of ``sync`` are down."""
    sync: str
    k: int


@dataclass(frozen=True)
class Latency:
    """Extra network latency, in milliseconds, on every confirmation response."""
    ms: float


# --- the verdict ----------------------------------------------------------------------------------

@dataclass
class PartyVerdict:
    party: str
    hosts: Tuple[str, ...]
    threshold: int
    approvals: int = 0
    rejections: int = 0
    status: str = "pending"            # "approved" | "rejected" | "pending"


@dataclass
class Verdict:
    outcome: str                       # "commit" | "reject" | "timeout"
    parties: List[PartyVerdict] = field(default_factory=list)
    votes: Dict[str, Optional[str]] = field(default_factory=dict)
    reasons: Dict[str, str] = field(default_factory=dict)
    mediators_alive: int = 0
    mediator_threshold: int = 1
    latency_ms: float = 0.0
    reason: str = ""

    @property
    def committed(self) -> bool:
        return self.outcome == "commit"


def party_verdict(party: str, hosts: Sequence[str], threshold: int, votes: Mapping[str, Optional[str]]) -> PartyVerdict:
    """The per-party mediator rule."""
    pv = PartyVerdict(party, tuple(hosts), threshold)
    pv.approvals = sum(1 for h in hosts if votes.get(h) == APPROVE)
    pv.rejections = sum(1 for h in hosts if votes.get(h) == REJECT)
    if pv.approvals >= threshold:
        pv.status = "approved"
    elif pv.rejections > len(hosts) - threshold:
        pv.status = "rejected"
    return pv


def mediate(confirming: Mapping[str, Tuple[Sequence[str], int]], votes: Mapping[str, Optional[str]],
            reasons: Mapping[str, str], mediators_alive: int, mediator_threshold: int,
            latency_ms: float = 0.0, timeout_s: float = CONFIRMATION_TIMEOUT_S) -> Verdict:
    """Combine per-party verdicts into the transaction verdict.

    ``confirming`` maps each confirming party to (its confirming hosts, its threshold);
    ``votes`` maps participant -> "approve" | "reject" | None (no vote).
    """
    v = Verdict("commit", votes=dict(votes), reasons=dict(reasons), mediators_alive=mediators_alive,
                mediator_threshold=mediator_threshold, latency_ms=latency_ms)
    if latency_ms > timeout_s * 1000:
        # every response arrives after the deadline: nothing is counted
        votes = {}
    v.parties = [party_verdict(p, hosts, thr, votes) for p, (hosts, thr) in sorted(confirming.items())]
    if mediators_alive < mediator_threshold:
        v.outcome, v.reason = "timeout", f"only {mediators_alive} mediators alive < threshold {mediator_threshold}"
        return v
    rejected = [pv for pv in v.parties if pv.status == "rejected"]
    if rejected:
        first = rejected[0]
        bad = [h for h in first.hosts if votes.get(h) == REJECT]
        v.outcome, v.reason = "reject", reasons.get(bad[0], REASON_CONFORMANCE) if bad else REASON_CONFORMANCE
        return v
    if any(pv.status == "pending" for pv in v.parties):
        pending = [pv.party for pv in v.parties if pv.status == "pending"]
        v.outcome, v.reason = "timeout", f"no verdict for {pending} within {timeout_s:g} s"
    return v
