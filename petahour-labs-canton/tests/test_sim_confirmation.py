"""Two-phase confirmation in the simulator (BUILD_SPEC d.4 "Two-phase confirmation", ADR 7.3).

labs-ops is hosted on P-L, P-T and P-A with Confirmation permission at threshold 2. Every
transaction where labs-ops must confirm (it signs the IntentFactory and the new PoolIntent)
needs 2 of those 3 participants to re-execute and approve. One node down or one malicious node
is tolerated; two down times out (liveness lost, nothing committed); a lying node cannot make
an invalid transaction commit while the honest majority rejects it.
"""

from __future__ import annotations

import copy

import pytest

from petahour_canton.errors import LabsError, TransportError
from petahour_canton.ledger import templates as T
from petahour_canton.ledger.api import CreateCommand, ExerciseCommand, Submission
from petahour_canton.sim import (CantonSim, Latency, MediatorDown, ParticipantDown, ParticipantMalicious)
from petahour_canton.sim import confirm as CF
from petahour_canton.sim.fixtures import POOL_ID, n39_world


@pytest.fixture
def world():
    sim = CantonSim("poc")
    w = n39_world(sim)                      # labs-ops rehosted: P-L/P-T/P-A Confirmation, threshold 2
    w["sim"] = sim
    return w


def _intent(w, n, user="borrower1"):
    p = w["parties"]
    return Submission(act_as=[p[user]], command_id=f"conf-{n}", commands=[ExerciseCommand(
        T.INTENT_FACTORY, w["contracts"]["factory"], "IntentFactory_Submit",
        {"requester": p[user], "intentId": f"conf-{n}", "op": {"tag": "OpBorrow", "amount": "100"}})])


def _last_verdict(sim):
    return sim.log[-1].verdict


def test_decentralized_party_cannot_submit_alone(world):
    sim, ops = world["sim"], world["parties"]["ops"]
    with pytest.raises(TransportError) as e:
        sim.submit(Submission(act_as=[ops], command_id="solo", commands=[CreateCommand(T.POOL_SNAPSHOT, {
            "ops": ops, "poolId": POOL_ID, "readers": []})]))
    assert e.value.code == "SUBMITTER_CANNOT_ACT_VIA_PARTICIPANT"


def test_all_up_commits_with_two_of_three(world):
    sim = world["sim"]
    r = sim.submit(_intent(world, 1))
    v = _last_verdict(sim)
    assert v.committed and r.created_cid(T.POOL_INTENT)
    ops_v = next(pv for pv in v.parties if pv.party == world["parties"]["ops"])
    assert (ops_v.threshold, ops_v.approvals, ops_v.status) == (2, 3, "approved")


@pytest.mark.parametrize("down", ["P-L", "P-T", "P-A"])
def test_one_labs_node_down_stays_live(world, down):
    sim = world["sim"]
    sim.inject(ParticipantDown(down))
    sim.submit(_intent(world, 2))
    assert _last_verdict(sim).committed


def test_two_labs_nodes_down_times_out(world):
    sim = world["sim"]
    sim.inject(ParticipantDown("P-T"))
    sim.inject(ParticipantDown("P-A"))
    end, t0 = sim.ledger_end(), sim.clock.now
    with pytest.raises(TransportError) as e:
        sim.submit(_intent(world, 3))
    assert e.value.code == CF.TIMEOUT_CODE == "MEDIATOR_SAYS_TX_TIMED_OUT"
    assert sim.ledger_end() == end                                  # nothing committed
    assert sim.clock.now - t0 == 30                                 # the 30 s confirmation timeout elapsed
    assert sim.log[-1].outcome == "timeout"
    sim.clear_faults()
    sim.submit(_intent(world, 3))                                   # the retry commits once nodes are back
    assert _last_verdict(sim).committed


def test_reject_all_minority_stays_live(world):
    sim = world["sim"]
    sim.inject(ParticipantMalicious("P-A", "reject_all"))
    sim.submit(_intent(world, 4))
    v = _last_verdict(sim)
    assert v.committed and v.votes["P-A"] == CF.REJECT


def test_reject_all_plus_one_down_rejects(world):
    sim = world["sim"]
    sim.inject(ParticipantMalicious("P-A", "reject_all"))
    sim.inject(ParticipantDown("P-T"))
    with pytest.raises(TransportError) as e:
        sim.submit(_intent(world, 5))
    # approvals 1 < 2 and rejections 1 is not > 3 - 2: pending until the timeout
    assert e.value.code == "MEDIATOR_SAYS_TX_TIMED_OUT"


def _forge_amount(tx):
    """A malicious submitter changes the intent's op after interpretation."""
    for n in tx.nodes:
        if n.kind == "create" and n.template_id.endswith("PoolIntent"):
            n.contract_args = copy.deepcopy(n.contract_args)
            n.contract_args["op"]["amount"] = "1000000"


def test_forged_transaction_is_rejected_by_honest_confirmers(world):
    sim = world["sim"]
    end = sim.ledger_end()
    with pytest.raises(TransportError) as e:
        sim.submit(_intent(world, 6), forge=_forge_amount)
    assert e.value.code == CF.REASON_CONFORMANCE
    v = _last_verdict(sim)
    assert v.outcome == "reject" and {v.votes[p] for p in ("P-L", "P-T", "P-A")} == {CF.REJECT}
    assert sim.ledger_end() == end
    assert sim.traffic.report("P-U1")["tx_count"] >= 1          # the rejected submission still paid traffic


def test_approve_all_on_invalid_transaction_does_not_commit(world):
    sim = world["sim"]
    sim.inject(ParticipantMalicious("P-L", "approve_all"))
    with pytest.raises(TransportError):
        sim.submit(_intent(world, 7), forge=_forge_amount)
    v = _last_verdict(sim)
    ops_v = next(pv for pv in v.parties if pv.party == world["parties"]["ops"])
    assert (ops_v.approvals, ops_v.rejections, ops_v.status) == (1, 2, "rejected")
    assert not v.committed


def test_threshold_is_the_trust_assumption(world):
    """Two colluding Labs nodes out of three meet the threshold: documented, not prevented."""
    sim = world["sim"]
    sim.inject(ParticipantMalicious("P-L", "approve_all"))
    sim.inject(ParticipantMalicious("P-T", "approve_all"))
    sim.submit(_intent(world, 8), forge=_forge_amount)
    assert _last_verdict(sim).committed


def test_honest_rejection_of_business_rule_never_reaches_the_ledger(world):
    """An interpretation failure (labs/*) is local to the submitter: nothing is sequenced."""
    sim, p = world["sim"], world["parties"]
    before = len(sim.sequencers["labs-sync-sim"].log)
    sub = _intent(world, 9)
    sub.commands[0].args["deadline"] = sim.clock.now - 1
    with pytest.raises(LabsError) as e:
        sim.submit(sub)
    assert e.value.error_id == "labs/BadDeadline"
    assert len(sim.sequencers["labs-sync-sim"].log) == before


def test_mediator_threshold(world):
    sim = world["sim"]
    sim.inject(MediatorDown("labs-sync-sim", 1))                 # 2 of 3 mediators alive >= threshold 2
    sim.submit(_intent(world, 10))
    assert _last_verdict(sim).committed
    sim.inject(MediatorDown("labs-sync-sim", 1))                 # 1 alive < 2
    with pytest.raises(TransportError) as e:
        sim.submit(_intent(world, 11))
    assert e.value.code == "MEDIATOR_SAYS_TX_TIMED_OUT"
    assert "mediators alive" in _last_verdict(sim).reason


def test_latency_beyond_timeout_times_out(world):
    sim = world["sim"]
    sim.inject(Latency(31_000))
    with pytest.raises(TransportError) as e:
        sim.submit(_intent(world, 12))
    assert e.value.code == "MEDIATOR_SAYS_TX_TIMED_OUT"


def test_labs_sync_preset_has_ten_second_timeout():
    sim = CantonSim("labs_sync")
    w = n39_world(sim)
    w["sim"] = sim
    sim.inject(ParticipantDown("P-T"))
    sim.inject(ParticipantDown("P-A"))
    t0 = sim.clock.now
    with pytest.raises(TransportError):
        sim.submit(_intent(w, 1))
    assert sim.clock.now - t0 == 10


def test_party_verdict_rule():
    votes = {"a": CF.APPROVE, "b": CF.REJECT, "c": None}
    assert CF.party_verdict("x", ["a", "b", "c"], 1, votes).status == "approved"
    assert CF.party_verdict("x", ["a", "b", "c"], 2, votes).status == "pending"
    assert CF.party_verdict("x", ["a", "b", "c"], 3, votes).status == "rejected"   # 1 > 3 - 3


def test_duplicate_command_is_refused(world):
    sim = world["sim"]
    sim.submit(_intent(world, 13))
    with pytest.raises(TransportError) as e:
        sim.submit(_intent(world, 13))
    assert e.value.code == "DUPLICATE_COMMAND"


def test_submitting_participant_down_is_unavailable(world):
    sim = world["sim"]
    sim.inject(ParticipantDown("P-U1"))
    with pytest.raises(TransportError) as e:
        sim.submit(_intent(world, 14))
    assert e.value.code == "UNAVAILABLE"
