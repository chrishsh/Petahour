"""Reassignment between synchronizers in the simulator (BUILD_SPEC d.4 "Reassignment", R-N06).

A contract lives on one synchronizer. Moving it is two separate transactions: **unassign** on
the source (the contract is now *in flight*: inactive everywhere, any use is
``CONTRACT_NOT_FOUND``) and **assign** on the target (active again, reassignment counter +1).
There is no atomicity across synchronizers: if the assign never happens the contract stalls
in flight until a stakeholder assigns it. Every stakeholder must be hosted on a participant
connected to both synchronizers.
"""

from __future__ import annotations

import pytest

from petahour_canton.errors import TransportError
from petahour_canton.ledger import templates as T
from petahour_canton.ledger.api import ExerciseCommand, Submission
from petahour_canton.sim import CantonSim, ParticipantDown, SequencerCrash
from petahour_canton.sim.fixtures import cash_world
from petahour_canton.sim.reassign import REASSIGN_LATENCY_S
from petahour_canton.sim.topology import SUBMISSION

SRC, DST = "labs-sync-sim", "global-sim"


@pytest.fixture
def w():
    sim = CantonSim("poc")
    alice = sim.allocate_party("alice", participant="P-U1")
    bob = sim.allocate_party("bob", participant="P-U2")
    cash = cash_world(sim, [alice, bob])
    cash.update(sim=sim, alice=alice, bob=bob, holding=cash["holdings"][alice])
    return cash


def _split(w, n, sync=None):
    sub = Submission(act_as=[w["alice"]], command_id=f"split-{n}", commands=[ExerciseCommand(
        T.USDCX_HOLDING, w["holding"], "UsdcxHolding_Split", {"splitAmount": "1.000000"})])
    if sync:
        sub.synchronizer_id = sync
    return w["sim"].submit(sub)


def test_reassign_moves_contract_and_bumps_counter(w):
    sim, cid = w["sim"], w["holding"]
    assert sim.contract(cid).synchronizer == SRC and sim.contract(cid).counter == 0
    out = sim.reassign(cid, SRC, DST, w["alice"])
    assert {"unassignMs", "assignMs", "counter"} <= set(out)          # E2.2a contract for the live client too
    assert out["counter"] == 1
    assert out["unassignMs"] + out["assignMs"] == pytest.approx(REASSIGN_LATENCY_S * 1000)
    assert out["assignOffset"] == out["unassignOffset"] + 1           # two separate transactions
    rec = sim.contract(cid)
    assert rec.synchronizer == DST and rec.active
    ev = sim.active_contracts([w["alice"]], [T.USDCX_HOLDING])[0]
    assert ev.synchronizer_id == DST and ev.reassignment_counter == 1
    _split(w, 1)                                                       # usable on the target (routed there)
    assert sim.log[-1].synchronizer == DST


def test_in_flight_contract_is_unusable(w):
    sim, cid = w["sim"], w["holding"]
    rid = sim.unassign(cid, SRC, DST, w["alice"])
    assert not sim.contract(cid).active
    assert sim.active_contracts([w["alice"]], [T.USDCX_HOLDING]) == []
    for sync in (SRC, DST):
        with pytest.raises(TransportError) as e:
            _split(w, sync, sync)
        assert e.value.code == "CONTRACT_NOT_FOUND"
    sim.assign(rid)
    assert sim.contract(cid).active and sim.contract(cid).counter == 1


def test_active_at_history_records_the_gap(w):
    sim, cid = w["sim"], w["holding"]
    before = sim.ledger_end()
    out = sim.reassign(cid, SRC, DST, w["alice"])
    rec = sim.contract(cid)
    assert rec.active_at(before)
    assert not rec.active_at(out["unassignOffset"])                   # in flight between the two steps
    assert rec.active_at(out["assignOffset"])
    assert len(sim.active_contracts([w["alice"]], [T.USDCX_HOLDING], at_offset=out["unassignOffset"])) == 0


def test_no_atomicity_stall_and_repair(w):
    """The target halts after the unassign: the contract stalls in flight; it is assigned later."""
    sim, cid = w["sim"], w["holding"]
    sim.inject(SequencerCrash(DST, 5))                                # global-sim: 13 - 5 < quorum 9
    with pytest.raises(TransportError) as e:
        sim.reassign(cid, SRC, DST, w["alice"])
    assert e.value.code == "SEQUENCER_UNAVAILABLE"
    rid = e.value.reassignment_id
    assert sim.contract(cid).in_flight == rid and not sim.contract(cid).active
    assert not sim.reassignments[rid].completed
    sim.clear_faults()
    out = sim.assign(rid, w["alice"])                                 # repair: a stakeholder assigns later
    assert out["counter"] == 1 and sim.contract(cid).active and sim.contract(cid).synchronizer == DST


def test_other_stakeholder_may_assign(w):
    sim, cid = w["sim"], w["holding"]
    rid = sim.unassign(cid, SRC, DST, w["alice"])
    sim.assign(rid, w["admin"])                                       # the registry admin is a stakeholder too
    assert sim.contract(cid).active


def test_hosting_requirement():
    sim = CantonSim("poc")
    sim.add_participant("P-X", "labs-only node", syncs=[SRC])
    carol = sim.allocate_party("carol", hosts=[("P-X", SUBMISSION)])
    alice = sim.allocate_party("alice", participant="P-U1")
    cash = cash_world(sim, [alice, carol])
    with pytest.raises(TransportError) as e:
        sim.reassign(cash["holdings"][carol], SRC, DST, carol)
    assert e.value.code == "REASSIGNMENT_NOT_POSSIBLE"
    assert sim.contract(cash["holdings"][carol]).active               # nothing happened


def test_bad_requests(w):
    sim, cid = w["sim"], w["holding"]
    with pytest.raises(TransportError) as e:
        sim.reassign(cid, DST, SRC, w["alice"])                       # wrong source
    assert e.value.code == "INVALID_ARGUMENT"
    with pytest.raises(TransportError) as e:
        sim.reassign(cid, SRC, DST, w["bob"])                         # not a stakeholder
    assert e.value.code == "INVALID_ARGUMENT"
    with pytest.raises(TransportError):
        sim.reassign(cid, SRC, SRC, w["alice"])
    rid = sim.unassign(cid, SRC, DST, w["alice"])
    sim.assign(rid)
    with pytest.raises(TransportError):
        sim.assign(rid)                                               # already assigned


def test_inputs_on_two_synchronizers_need_reassignment_first(w):
    sim = w["sim"]
    alice, bob = w["alice"], w["bob"]
    sim.reassign(w["holding"], SRC, DST, alice)
    # mint another holding for alice on the source, then try to merge across synchronizers
    r = sim.submit(Submission(act_as=[w["admin"]], command_id="mint2", commands=[ExerciseCommand(
        T.USDCX_RULES, w["rules"], "UsdcxRules_Mint", {"owner": alice, "amount": "5.000000",
                                                       "preapprovalCid": w["preapprovals"][alice]})]))
    other = r.exercise_result
    with pytest.raises(TransportError) as e:
        sim.submit(Submission(act_as=[alice], command_id="merge", commands=[
            ExerciseCommand(T.USDCX_HOLDING, w["holding"], "UsdcxHolding_Merge", {"otherCids": [other]}),
            ExerciseCommand(T.USDCX_HOLDING, other, "UsdcxHolding_Split", {"splitAmount": "1.000000"})]))
    assert e.value.code == "NO_SYNCHRONIZER_FOR_SUBMISSION"


def test_participant_down_blocks_its_steps(w):
    sim, cid = w["sim"], w["holding"]
    sim.inject(ParticipantDown("P-U1"))
    with pytest.raises(TransportError) as e:
        sim.reassign(cid, SRC, DST, w["alice"])
    assert e.value.code == "SUBMITTER_CANNOT_ACT_VIA_PARTICIPANT"
    assert sim.contract(cid).active
