"""Simulator vs reference parity (BUILD_SPEC c.2 T-PAR, the Python half on the simulator).

Every reference trace (``reference.traces.SCENARIOS``: lending, fees, first-loss, invariants, the
S6 run, batches) is replayed through a fresh simulated ``World``: the same intents go through
``IntentFactory_Submit`` and the batcher's ``Batch_Apply`` on the in-memory Canton ledger, and
after **every step** the ``PoolLedger`` read back from the ACS is compared field for field with
the reference state (``state_json``), together with every fill, rejection id and meta.

Why it matters: the Daml choice bodies are generated from the same logic the reference encodes.
If the simulator (contracts + batcher + ledger plumbing) and the pure reference disagree on a
single atom, the ledger wiring is wrong, not the arithmetic.
"""

from __future__ import annotations

import copy

import pytest

from petahour_canton.orchestrator.replay import replay_on_world
from petahour_canton.reference import traces as TR

NAMES = sorted(TR.SCENARIOS)


@pytest.fixture(scope="module")
def traces():
    return {name: TR.build(name) for name in NAMES}


def test_there_are_enough_traces(traces):
    assert len(traces) >= 28
    assert sum(len(t["steps"]) for t in traces.values()) >= 1_000


@pytest.mark.parametrize("name", NAMES)
def test_simulator_equals_reference(traces, name):
    res = replay_on_world(traces[name])
    assert res.steps == len(traces[name]["steps"])
    assert res.mismatches == [], "\n".join(res.mismatches[:5])


def test_a_tampered_expectation_is_caught(traces):
    """The comparison is real: change one expected atom and the replay reports it."""
    t = copy.deepcopy(traces["s6"])
    i = next(i for i, st in enumerate(t["steps"]) if st["expect"].get("state"))
    t["steps"][i]["expect"]["state"]["vault"]["idle"] = str(int(t["steps"][i]["expect"]["state"]["vault"]["idle"]) + 1)
    res = replay_on_world(t, stop_at_first=True)
    assert res.mismatches and "state" in res.mismatches[0]
