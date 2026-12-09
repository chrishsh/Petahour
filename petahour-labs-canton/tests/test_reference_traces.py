"""Trace JSON (the Python half of T-PAR).

Every scenario in ``reference.traces.SCENARIOS`` is run with a recorder that writes the op, the
time and the full expected state after each step. The Daml parity runner (E1) replays the same
files against the ledger; here we prove the Python side is self-consistent:

* each trace replays from its JSON alone with zero mismatches;
* generation is deterministic (byte-identical on a second run);
* tampering with one expected atom is caught by ``replay`` (the checker is not vacuous).

This stage does not own ``tests/vectors/trace_*.json``; the files are written to ``tmp_path``.
"""

from __future__ import annotations

import copy
import json

import pytest

from petahour_canton.reference import traces as TR


@pytest.fixture(scope="module")
def written(tmp_path_factory):
    d = tmp_path_factory.mktemp("traces")
    return d, TR.write_all(str(d))


def test_every_trace_replays(written):
    _, paths = written
    assert len(paths) == len(TR.SCENARIOS) >= 28
    steps = 0
    for p in paths:
        with open(p, encoding="utf-8") as fh:
            trace = json.load(fh)
        steps += len(trace["steps"])
        assert TR.replay(trace) == [], p
    assert steps >= 1_000


def test_traces_are_deterministic(written, tmp_path):
    d, paths = written
    again = TR.write_all(str(tmp_path))
    for a, b in zip(paths, again):
        with open(a, "rb") as fa, open(b, "rb") as fb:
            assert fa.read() == fb.read(), a


def test_traces_carry_no_local_paths(written):
    _, paths = written
    for p in paths:
        with open(p, encoding="utf-8") as fh:
            text = fh.read()
        assert "/Users/" not in text and "\\Users\\" not in text and "@" not in text, p


def test_replay_catches_a_tampered_expectation():
    trace = TR.build("lend_01")
    assert TR.replay(trace) == []
    bad = copy.deepcopy(trace)
    for st in bad["steps"]:
        if st["expect"].get("ok") and "state" in st["expect"]:
            idle = int(st["expect"]["state"]["vault"]["idle"])
            st["expect"]["state"]["vault"]["idle"] = str(idle + 1)          # one atom off
            break
    assert TR.replay(bad) != []


def test_s6_trace_matches_named_constants():
    t = TR.build("s6")
    assert TR.S6_ANSWER == "3.65342900" and TR.S6_CRASH_ANSWER == "1.46137160"
    assert TR.replay(t) == [] and len(t["steps"]) > 5
