"""CantonBFT sequencer groups in the simulator (BUILD_SPEC d.4 "Sequencing", ADR 7.1).

A synchronizer's sequencer group of N nodes tolerates f = floor((N-1)/3) byzantine nodes and
orders a message only with a quorum of floor(2N/3)+1 honest, running nodes. Losing more nodes
than that **halts** the synchronizer (liveness is lost) but never forks it (safety is kept).
"""

from __future__ import annotations

import pytest

from petahour_canton.errors import TransportError
from petahour_canton.ledger import templates as T
from petahour_canton.ledger.api import CreateCommand, Submission
from petahour_canton.sim import (CantonSim, SequencerByzantine, SequencerCrash, UnsafeConfiguration)
from petahour_canton.sim.bft import SequencerGroup, describe, tolerance_table
from petahour_canton.sim.topology import PRESETS, SyncSpec, bft_f, bft_quorum


def _snapshot(sim, ops, n):
    """A single-signatory create (labs-ops bootstrapped on P-L) used as a probe transaction."""
    return Submission(act_as=[ops], command_id=f"bft-{n}", commands=[CreateCommand(T.POOL_SNAPSHOT, {
        "ops": ops, "poolId": {"sku": "B200", "bucket": "q"}, "asOf": n, "readers": []})])


@pytest.fixture
def sim():
    s = CantonSim("poc")
    s.ops = s.allocate_party("labs-ops", hosts=[("P-L", "Submission")], threshold=1)
    return s


@pytest.mark.parametrize("n,f,q", [(4, 1, 3), (7, 2, 5), (13, 4, 9)])
def test_f_and_quorum(n, f, q):
    assert bft_f(n) == f
    assert bft_quorum(n) == q
    assert q == 2 * f + 1                      # N = 3f + 1 groups: floor(2N/3) + 1 = 2f + 1


def test_presets_have_the_spec_sizes():
    sizes = {name: {s.name: (s.sequencers, s.f, s.quorum) for s in mk().syncs} for name, mk in PRESETS.items()}
    assert sizes["poc"] == {"labs-sync-sim": (4, 1, 3), "global-sim": (13, 4, 9)}
    assert sizes["labs_shadow"] == {"labs-shadow": (4, 1, 3)}
    assert sizes["labs_sync"] == {"labs-sync": (7, 2, 5)}
    assert sizes["global_sync"] == {"global": (13, 4, 9)}
    assert describe(PRESETS["poc"]().sync("global-sim"))["quorum"] == 9
    assert [r["halts_at_crashed"] for r in tolerance_table()] == [2, 3, 5]


@pytest.mark.parametrize("n", [4, 7, 13])
def test_crash_f_stays_live_crash_f_plus_one_halts(n):
    g = SequencerGroup(SyncSpec(f"s{n}", n))
    g.set_faults(crashed=g.f, byzantine=0)
    g.order("u1", "P-L", ("P-L",), 1, 100, 0)
    assert g.canonical_order() == ["u1"]
    g.set_faults(crashed=g.f + 1, byzantine=0)
    with pytest.raises(TransportError) as e:
        g.order("u2", "P-L", ("P-L",), 1, 100, 1)
    assert e.value.code == "SEQUENCER_UNAVAILABLE"
    assert g.canonical_order() == ["u1"]          # nothing ordered while halted
    assert g.fork_free()
    g.set_faults(0, 0)                            # recovery: ordering resumes on the same history
    g.order("u3", "P-L", ("P-L",), 1, 100, 2)
    assert g.canonical_order() == ["u1", "u3"] and g.fork_free()


def test_sim_halts_then_resumes_without_fork(sim):
    sim.submit(_snapshot(sim, sim.ops, 1))
    sim.inject(SequencerCrash("labs-sync-sim", 1))          # f = 1 crashed: still live
    sim.submit(_snapshot(sim, sim.ops, 2))
    end = sim.ledger_end()
    sim.inject(SequencerCrash("labs-sync-sim", 1))          # f + 1 = 2 crashed: halt
    with pytest.raises(TransportError) as e:
        sim.submit(_snapshot(sim, sim.ops, 3))
    assert e.value.code == "SEQUENCER_UNAVAILABLE"
    assert sim.ledger_end() == end                          # no commit, no partial state
    assert sim.traffic.report()["tx_count"] == 2            # a halted submission is not charged
    g = sim.sequencers["labs-sync-sim"]
    assert g.halted_attempts == 1 and g.fork_free()
    sim.clear_faults()
    sim.submit(_snapshot(sim, sim.ops, 3))                  # the same command id is accepted after recovery
    assert sim.ledger_end() == end + 1
    assert g.fork_free() and len(g.canonical_order()) == 3


def test_global_synchronizer_tolerates_four_crashes(sim):
    sub = _snapshot(sim, sim.ops, 1)
    sub.synchronizer_id = "global-sim"
    sim.inject(SequencerCrash("global-sim", 4))
    sim.submit(sub)
    sim.inject(SequencerCrash("global-sim", 1))
    sub2 = _snapshot(sim, sim.ops, 2)
    sub2.synchronizer_id = "global-sim"
    with pytest.raises(TransportError):
        sim.submit(sub2)


def test_byzantine_up_to_f_is_detected_and_live(sim):
    sim.inject(SequencerByzantine("labs-sync-sim", 1))
    r = sim.submit(_snapshot(sim, sim.ops, 1))
    g = sim.sequencers["labs-sync-sim"]
    assert r.update_id in g.byzantine_detected
    assert g.fork_free()
    assert any(u.startswith("equivocation:") for u in g.node_logs[0])   # the byzantine node's own log


def test_byzantine_plus_crash_beyond_quorum_halts(sim):
    sim.inject(SequencerByzantine("labs-sync-sim", 1))
    sim.inject(SequencerCrash("labs-sync-sim", 1))          # honest live = 4 - 1 - 1 = 2 < 3
    with pytest.raises(TransportError) as e:
        sim.submit(_snapshot(sim, sim.ops, 1))
    assert e.value.code == "SEQUENCER_UNAVAILABLE"


@pytest.mark.parametrize("sync,k", [("labs-sync-sim", 2), ("global-sim", 5)])
def test_more_than_f_byzantine_is_refused(sim, sync, k):
    with pytest.raises(UnsafeConfiguration):
        sim.inject(SequencerByzantine(sync, k))


def test_sequencer_sees_only_metadata(sim):
    r = sim.submit(_snapshot(sim, sim.ops, 1))
    msg = sim.sequencers["labs-sync-sim"].log[-1]
    assert msg.update_id == r.update_id
    fields = set(vars(msg))
    assert fields <= {"update_id", "sender", "recipients", "view_count", "size_bytes", "record_time_us", "position"}
    assert "args" not in fields and "payload" not in fields


def test_latency_model_is_relative_only():
    g4, g13 = SequencerGroup(SyncSpec("a", 4)), SequencerGroup(SyncSpec("b", 13))
    assert g4.latency_ms() == pytest.approx(250 + 40 * 2)
    assert g13.latency_ms() > g4.latency_ms()
    g4.set_faults(1, 0)
    assert g4.latency_ms() == pytest.approx(2 * (250 + 80))
