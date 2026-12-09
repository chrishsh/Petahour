"""BFT sequencing model of one synchronizer (BUILD_SPEC d.4 "Sequencing").

Canton/Daml concept
-------------------
The sequencer of a synchronizer gives every submitted message a place in one total order
and a **record time**. Since Canton 3.8 the only sequencer is CantonBFT: N nodes run a
byzantine-fault-tolerant ordering protocol that tolerates f = floor((N - 1) / 3) faulty
nodes. A block is ordered once a **quorum** of floor(2N/3) + 1 nodes signs it.

* **Liveness** needs at least ``quorum`` honest, running nodes. With fewer, the group
  **halts**: nothing is ordered, so nothing commits, but nothing *wrong* commits either and
  there is never a fork (two honest nodes with different orders). Clients see
  ``SEQUENCER_UNAVAILABLE`` and retry later.
* **Safety** holds as long as at most f nodes are byzantine. A byzantine node may
  *equivocate* (send different proposals to different peers); the honest nodes detect the
  conflicting signed proposals and ignore them, so ordering continues.
* With more than f byzantine nodes the protocol guarantees nothing. The simulator refuses
  to run such a configuration (``UnsafeConfiguration``) instead of pretending to know what
  would happen.

The sequencer sees only *metadata*: sender, recipients, sizes. Payloads are encrypted per
view for the informee participants (see ``privacy.py``); ``SequencedMessage`` records exactly
what a sequencer node could log.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from ..errors import TransportError
from .topology import SyncSpec, bft_f, bft_quorum


class UnsafeConfiguration(Exception):
    """More than f byzantine sequencers: CantonBFT gives no guarantee, so the sim stops."""


@dataclass(frozen=True)
class SequencedMessage:
    """What the sequencer group learns about one transaction: metadata only, no payload."""

    update_id: str
    sender: str                          # submitting participant
    recipients: Tuple[str, ...]          # participants that receive at least one view
    view_count: int
    size_bytes: int
    record_time_us: int
    position: int                        # index in this synchronizer's total order


@dataclass
class SequencerGroup:
    """The N sequencer nodes of one synchronizer and the faults injected into them."""

    spec: SyncSpec
    crashed: int = 0
    byzantine: int = 0
    log: List[SequencedMessage] = field(default_factory=list)
    node_logs: List[List[str]] = field(default_factory=list)       # per node: ordered update ids
    byzantine_detected: List[str] = field(default_factory=list)    # update ids with detected equivocation
    halted_attempts: int = 0

    def __post_init__(self) -> None:
        if not self.node_logs:
            self.node_logs = [[] for _ in range(self.spec.sequencers)]

    # --- parameters --------------------------------------------------------------------------
    @property
    def n(self) -> int:
        return self.spec.sequencers

    @property
    def f(self) -> int:
        return bft_f(self.n)

    @property
    def quorum(self) -> int:
        return bft_quorum(self.n)

    @property
    def honest_live(self) -> int:
        return self.n - self.crashed - self.byzantine

    # --- faults ------------------------------------------------------------------------------
    def set_faults(self, crashed: int, byzantine: int) -> None:
        """Apply crash and byzantine counts; refuses a configuration beyond the BFT bound."""
        if crashed < 0 or byzantine < 0 or crashed + byzantine > self.n:
            raise ValueError(f"{self.spec.name}: bad fault counts crashed={crashed} byzantine={byzantine}")
        if byzantine > self.f:
            raise UnsafeConfiguration(
                f"{self.spec.name}: {byzantine} byzantine sequencers > f = {self.f}; CantonBFT guarantees nothing")
        self.crashed, self.byzantine = crashed, byzantine
        # Recovery: every node that is now running and honest catches up by state transfer
        # from its peers, so its log becomes the canonical order (a lagging node never forks).
        canon = self.canonical_order()
        for i in range(self.crashed + self.byzantine, self.n):
            self.node_logs[i] = list(canon)

    def can_order(self) -> bool:
        """Liveness: at least a quorum of honest, running nodes."""
        return self.honest_live >= self.quorum

    # --- ordering ----------------------------------------------------------------------------
    def order(self, update_id: str, sender: str, recipients: Tuple[str, ...], view_count: int, size_bytes: int,
              record_time_us: int) -> SequencedMessage:
        """Order one message, or halt with ``SEQUENCER_UNAVAILABLE`` (nothing is ordered then)."""
        if self.byzantine > self.f:      # defensive: set_faults already refuses this
            raise UnsafeConfiguration(f"{self.spec.name}: byzantine > f")
        if not self.can_order():
            self.halted_attempts += 1
            raise TransportError("SEQUENCER_UNAVAILABLE", 503,
                                 f"{self.spec.name}: {self.honest_live} honest live sequencers < quorum {self.quorum}")
        msg = SequencedMessage(update_id, sender, tuple(sorted(recipients)), view_count, size_bytes, record_time_us,
                               len(self.log))
        self.log.append(msg)
        # Node layout: [0, crashed) are down, [crashed, crashed + byzantine) equivocate, the rest are honest.
        for i, node_log in enumerate(self.node_logs):
            if i < self.crashed:
                continue                                   # a crashed node lags; it catches up after recovery
            if i < self.crashed + self.byzantine:
                node_log.append("equivocation:" + update_id)   # its conflicting proposal never reaches quorum
                continue
            node_log.append(update_id)
        if self.byzantine:
            self.byzantine_detected.append(update_id)
        return msg

    def canonical_order(self) -> List[str]:
        return [m.update_id for m in self.log]

    def fork_free(self) -> bool:
        """True when every honest node's log is a prefix of the one canonical order."""
        canon = self.canonical_order()
        for i, node_log in enumerate(self.node_logs):
            if self.crashed <= i < self.crashed + self.byzantine:
                continue                                   # byzantine logs are not trusted
            honest = [u for u in node_log if not u.startswith("equivocation:")]
            if honest != canon[:len(honest)]:
                return False
        return True

    def latency_ms(self) -> float:
        """Relative ordering latency: 250 ms + 40 ms x log2(N), one extra round if a node is down.

        The extra round models the leader change the protocol runs when a crashed node was the
        leader. Only used for relative plots (BUILD_SPEC d.4), never for pass/fail decisions.
        """
        base = 250.0 + 40.0 * math.log2(self.n)
        return base * (2 if self.crashed > 0 else 1)


def describe(spec: SyncSpec) -> dict:
    """N, f and quorum of a synchronizer, for tables and docs."""
    return {"synchronizer": spec.name, "N": spec.sequencers, "f": spec.f, "quorum": spec.quorum,
            "mediators": spec.mediators, "mediator_threshold": spec.mediator_threshold}


def tolerance_table(sizes=(4, 7, 13)) -> List[dict]:
    """For each N: f, quorum, the crashes that keep it live, the crashes that halt it."""
    return [{"N": n, "f": bft_f(n), "quorum": bft_quorum(n), "max_crashed_live": n - bft_quorum(n),
             "halts_at_crashed": n - bft_quorum(n) + 1} for n in sizes]

