"""Topology of the simulated Canton network: synchronizers, participants and party hosting.

Canton/Daml concept
-------------------
A Canton network has three kinds of node:

* **Synchronizers** order and deliver encrypted messages. Each has a *sequencer* group (here
  CantonBFT: N nodes tolerating f byzantine ones) and a *mediator* group that collects the
  confirmation votes of one transaction and announces the verdict.
* **Participants** (validators) host parties, store the contracts those parties are
  stakeholders of, interpret Daml and vote in the confirmation protocol. A participant is
  *connected* to one or more synchronizers.
* **Parties** are on-ledger identities. A party is *hosted* by one or more participants with
  a permission (``Submission`` > ``Confirmation`` > ``Observation``) and a **confirmation
  threshold**: how many of its hosting participants must approve a transaction for the
  party to be satisfied. ``labs-ops`` is hosted with Confirmation on P-L, P-T and P-A at
  threshold 2 (ADR 7.3), so no single node can act as labs-ops and no single node can
  submit for it.

The presets mirror BUILD_SPEC d.4 and ADR 7.1-7.3. Parties are matched to hosting rules by
hint prefix, so a test may allocate ``labs-ops-3f9a`` (a unique hint on a shared sandbox) and
still get the labs-ops hosting rule.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

SUBMISSION = "Submission"
CONFIRMATION = "Confirmation"
OBSERVATION = "Observation"
PERMISSIONS = (SUBMISSION, CONFIRMATION, OBSERVATION)
#: permissions that may vote in phase 2 of the confirmation protocol
CONFIRMING = (SUBMISSION, CONFIRMATION)


def bft_f(n: int) -> int:
    """Byzantine nodes a CantonBFT group of ``n`` sequencers tolerates: floor((N - 1) / 3)."""
    if n < 1:
        raise ValueError("a sequencer group needs at least one node")
    return (n - 1) // 3


def bft_quorum(n: int) -> int:
    """Votes needed to order a block: floor(2N/3) + 1 (ADR 7.1).

    For the N = 3f + 1 groups of every preset this equals 2f + 1 (BUILD_SPEC d.4). For other
    N it is the safe value: two quorums always overlap in more than f nodes, so at least one
    honest node is in both and two conflicting blocks can never both be ordered.
    """
    return (2 * n) // 3 + 1


@dataclass(frozen=True)
class SyncSpec:
    """One synchronizer: its BFT sequencer group, its mediator group and its time limits."""

    name: str
    sequencers: int
    mediators: int = 1
    mediator_threshold: int = 1
    operators: Optional[int] = None          # distinct organisations running the nodes (ADR 7.1)
    confirmation_timeout_s: float = 30.0     # BUILD_SPEC d.4 (labs-sync production uses 10 s)
    max_skew_s: int = 60                     # ledgerTimeRecordTimeTolerance

    @property
    def f(self) -> int:
        return bft_f(self.sequencers)

    @property
    def quorum(self) -> int:
        return bft_quorum(self.sequencers)

    def __post_init__(self) -> None:
        if not 1 <= self.mediator_threshold <= self.mediators:
            raise ValueError(f"{self.name}: mediator threshold must be in 1..{self.mediators}")


@dataclass(frozen=True)
class ParticipantSpec:
    """A participant node, its operator and the synchronizers it is connected to."""

    pid: str
    operator: str
    syncs: Tuple[str, ...]


@dataclass(frozen=True)
class PartyHosting:
    """How a party is hosted: ``(participant, permission)`` pairs and a confirmation threshold."""

    hint: str
    hosts: Tuple[Tuple[str, str], ...]
    threshold: int = 1

    def __post_init__(self) -> None:
        for _, perm in self.hosts:
            if perm not in PERMISSIONS:
                raise ValueError(f"unknown hosting permission {perm!r}")
        confirmers = [p for p, perm in self.hosts if perm in CONFIRMING]
        if not 1 <= self.threshold <= max(1, len(confirmers)):
            raise ValueError(f"{self.hint}: threshold {self.threshold} needs that many confirming hosts")

    @property
    def participants(self) -> List[str]:
        return [p for p, _ in self.hosts]

    @property
    def confirming(self) -> List[str]:
        """Hosts that vote in phase 2 (Submission or Confirmation permission)."""
        return [p for p, perm in self.hosts if perm in CONFIRMING]

    def can_submit_from(self, pid: str) -> bool:
        """A single participant can submit for the party only with Submission permission at threshold 1."""
        return self.threshold == 1 and (pid, SUBMISSION) in self.hosts


@dataclass
class Topology:
    """A network preset: synchronizers, participants and the party hosting rules."""

    name: str
    syncs: List[SyncSpec]
    participants: List[ParticipantSpec]
    hosting: Dict[str, PartyHosting] = field(default_factory=dict)
    default_participant: str = "P-L"
    user_participants: Tuple[str, ...] = ()

    def sync(self, name: str) -> SyncSpec:
        for s in self.syncs:
            if s.name == name:
                return s
        raise KeyError(f"unknown synchronizer {name!r}")

    def participant(self, pid: str) -> ParticipantSpec:
        for p in self.participants:
            if p.pid == pid:
                return p
        raise KeyError(f"unknown participant {pid!r}")

    def rule_for(self, hint: str) -> Optional[PartyHosting]:
        """The hosting rule whose key is the longest prefix of ``hint`` (None if no rule matches)."""
        best = None
        for key, rule in self.hosting.items():
            if (hint == key or hint.startswith(key + "-") or hint.startswith(key + "_")) and \
                    (best is None or len(key) > len(best[0])):
                best = (key, rule)
        return best[1] if best else None


# --- presets ----------------------------------------------------------------------------------

LABS_HOSTS = ("P-L", "P-T", "P-A")
USER_HOSTS = ("P-U1", "P-U2", "P-U3", "P-U4")


def _participants(sync_names: Sequence[str]) -> List[ParticipantSpec]:
    syncs = tuple(sync_names)
    ops = {"P-L": "Petahour Labs", "P-T": "Independent trustee", "P-A": "Fund administrator",
           "P-PH": "Petahour core", "P-USDC": "USDCx registry"}
    out = [ParticipantSpec(pid, op, syncs) for pid, op in ops.items()]
    out += [ParticipantSpec(pid, f"member node {pid[-1]}", syncs) for pid in USER_HOSTS]
    return out


def _hosting() -> Dict[str, PartyHosting]:
    """ADR 7.3: decentralized labs-ops / labs-compliance, Labs-local parties on P-L, the rest."""
    h: Dict[str, PartyHosting] = {}
    for dec in ("labs-ops", "labs-compliance"):
        h[dec] = PartyHosting(dec, tuple((p, CONFIRMATION) for p in LABS_HOSTS), threshold=2)
    for local in ("labs-batcher", "labs-issuer", "labs-curator", "labs-m-labs", "labs-kyc-officer",
                  "labs-monitor", "labs-treasury", "labs-desk"):
        h[local] = PartyHosting(local, (("P-L", SUBMISSION),))
    h["labs-m-trustee"] = PartyHosting("labs-m-trustee", (("P-T", SUBMISSION),))
    h["labs-batcher-standby"] = PartyHosting("labs-batcher-standby", (("P-T", SUBMISSION),))
    h["labs-m-admin"] = PartyHosting("labs-m-admin", (("P-A", SUBMISSION),))
    for core in ("petahour", "petahour-oracle", "petahour-registry", "petahour-treasury"):
        h[core] = PartyHosting(core, (("P-PH", SUBMISSION),))
    h["usdcx-admin"] = PartyHosting("usdcx-admin", (("P-USDC", SUBMISSION),))
    return h


def poc() -> Topology:
    """The PoC network: a 4-node Labs synchronizer and a 13-node global one (BUILD_SPEC d.4).

    ``labs-sync-sim`` gets the ADR 7.1 labs-shadow mediator group (3, threshold 2); the
    global synchronizer's SV-run mediator group is modelled as 13 mediators at threshold 9
    (an assumption: the ADR does not give its threshold).
    """
    syncs = [SyncSpec("labs-sync-sim", 4, mediators=3, mediator_threshold=2, operators=4),
             SyncSpec("global-sim", 13, mediators=13, mediator_threshold=9, operators=11)]
    return Topology("poc", syncs, _participants([s.name for s in syncs]), _hosting(),
                    default_participant="P-L", user_participants=USER_HOSTS)


def labs_shadow() -> Topology:
    """labs-shadow: 4-node CantonBFT, f = 1, one mediator (BUILD_SPEC d.4)."""
    syncs = [SyncSpec("labs-shadow", 4, mediators=1, mediator_threshold=1, operators=4)]
    return Topology("labs_shadow", syncs, _participants(["labs-shadow"]), _hosting(),
                    user_participants=USER_HOSTS)


def labs_sync() -> Topology:
    """labs-sync (gated G3): N = 7, f = 2, quorum 5; 5 mediators at threshold 3."""
    syncs = [SyncSpec("labs-sync", 7, mediators=5, mediator_threshold=3, operators=7, confirmation_timeout_s=10.0)]
    return Topology("labs_sync", syncs, _participants(["labs-sync"]), _hosting(), user_participants=USER_HOSTS)


def global_sync() -> Topology:
    """The Global Synchronizer: N = 13, f = 4, quorum 9, 11 operators."""
    syncs = [SyncSpec("global", 13, mediators=13, mediator_threshold=9, operators=11)]
    return Topology("global_sync", syncs, _participants(["global"]), _hosting(), user_participants=USER_HOSTS)


PRESETS = {"poc": poc, "labs_shadow": labs_shadow, "labs_sync": labs_sync, "global_sync": global_sync}
