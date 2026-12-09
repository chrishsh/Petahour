"""Tier A: ``CantonSim``, an in-memory model of a Canton network (BUILD_SPEC d.4).

Canton/Daml concept
-------------------
A Canton network is made of **participants** (nodes that host parties and keep their private
contract stores) connected to **synchronizers** (a BFT sequencer group that orders encrypted
messages, plus a mediator group that aggregates confirmation verdicts). No node sees the
whole ledger: each participant sees exactly the sub-transactions (views) its hosted parties
are informed of. ``CantonSim`` models this in pure Python behind the same ``LedgerApi`` as
the live JSON client, so every scenario can run in milliseconds and with injected faults.

Modules
-------
``topology``  presets, participants, party hosting and thresholds
``bft``       CantonBFT sequencer groups: N, f, quorum, crash and byzantine faults
``clock``     ledger time vs record time, the 60 s skew bound, a monotone sim clock
``engine``    the Daml interpreter: transaction trees, authorization, contract lookup
``privacy``   informees, witnesses, projections and views
``confirm``   the two-phase confirmation protocol and the mediator verdict
``traffic``   byte metering, the fitted A/B/C/D model and the ADR 9.3 annual cost
``reassign``  non-atomic unassign/assign between synchronizers
``handlers``  executable models of every Daml template and choice (BUILD_SPEC b)
``canton``    ``CantonSim`` itself
``fixtures``  calibration runs and a Labs bootstrap helper
"""

from .bft import UnsafeConfiguration
from .canton import CantonSim, ProjectedEvent, TxRecord
from .clock import ClockRegression, SimClock
from .confirm import (Latency, MediatorDown, ParticipantDown, ParticipantMalicious, SequencerByzantine,
                      SequencerCrash)
from .topology import CONFIRMATION, OBSERVATION, PRESETS, SUBMISSION, Topology

__all__ = [
    "CantonSim", "ProjectedEvent", "TxRecord", "UnsafeConfiguration", "ClockRegression", "SimClock",
    "Latency", "MediatorDown", "ParticipantDown", "ParticipantMalicious", "SequencerByzantine", "SequencerCrash",
    "CONFIRMATION", "OBSERVATION", "SUBMISSION", "PRESETS", "Topology",
]
