"""Decentralized governance in the simulator (smoke test of ``sim/handlers/governance.py``).

After bootstrap, no node can submit as labs-ops. Its authority is reached only through
``OpsRules``: a member proposes an ``OpsAction``, another member approves, and a member
executes once the vote has the threshold. The executed action runs with labs-ops' authority
(the rules contract's signatory), and labs-ops' three hosting nodes confirm it at 2 of 3.
"""

from __future__ import annotations

import pytest

from petahour_canton.errors import LabsError, TransportError
from petahour_canton.ledger import templates as T
from petahour_canton.ledger.api import CreateCommand, ExerciseCommand, Submission
from petahour_canton.sim import CantonSim
from petahour_canton.sim.clock import iso
from petahour_canton.sim.handlers.governance import default_config
from petahour_canton.sim.topology import CONFIRMATION, LABS_HOSTS, SUBMISSION


def _sub(act, cmd, cid, **kw):
    return Submission(act_as=list(act), commands=[cmd], command_id=cid, **kw)


@pytest.fixture
def gov():
    sim = CantonSim("poc")
    p = {"ops": sim.allocate_party("labs-ops", hosts=[("P-L", SUBMISSION)], threshold=1),
         "m_labs": sim.allocate_party("labs-m-labs"), "m_trustee": sim.allocate_party("labs-m-trustee"),
         "m_admin": sim.allocate_party("labs-m-admin"), "batcher": sim.allocate_party("labs-batcher"),
         "curator": sim.allocate_party("labs-curator"), "treasury": sim.allocate_party("labs-treasury"),
         "petahour": sim.allocate_party("petahour"), "outsider": sim.allocate_party("outsider", participant="P-U1")}
    members = [p["m_labs"], p["m_trustee"], p["m_admin"]]
    rules = sim.submit(_sub([p["ops"]], CreateCommand(T.OPS_RULES, {"ops": p["ops"], "members": members,
                                                                    "threshold": 2}), "rules")).created_cid()
    sim.rehost(p["ops"], [(pid, CONFIRMATION) for pid in LABS_HOSTS], threshold=2)
    return {"sim": sim, "p": p, "rules": rules}


def _propose(g, action, n):
    p = g["p"]
    return g["sim"].submit(_sub([p["m_labs"]], ExerciseCommand(T.OPS_RULES, g["rules"], "OpsRules_Propose", {
        "proposer": p["m_labs"], "action": action, "expiresAt": iso(g["sim"].clock.now_us + 86_400 * 10**6)}),
        f"propose-{n}")).created_cid(T.OPS_VOTE)


def _execute(g, vote, n, who="m_labs"):
    p = g["p"]
    return g["sim"].submit(_sub([p[who]], ExerciseCommand(T.OPS_RULES, g["rules"], "OpsRules_Execute", {
        "executor": p[who], "voteCid": vote}), f"execute-{n}"))


def _create_pool_action(g):
    p = g["p"]
    return {"tag": "CreatePool", "config": default_config(p["curator"], p["treasury"], p["petahour"]),
            "batcher": p["batcher"], "factoryObservers": [], "snapshotReaders": [p["petahour"]]}


def test_two_of_three_members_create_a_pool(gov):
    sim, p = gov["sim"], gov["p"]
    vote = _propose(gov, _create_pool_action(gov), 1)
    vote = sim.submit(_sub([p["m_trustee"]], ExerciseCommand(T.OPS_VOTE, vote, "OpsVote_Approve", {
        "approver": p["m_trustee"]}), "approve-1")).created_cid(T.OPS_VOTE)
    res = _execute(gov, vote, 1).exercise_result
    assert res["tag"] == "PoolCreated"
    assert sim.contract(res["ledgerCid"]).signatories == (p["ops"],)
    assert sim.active_contracts([p["petahour"]], [T.POOL_SNAPSHOT])[0].contract_id == res["satellites"]["snapshotCid"]
    ops_v = next(pv for pv in sim.log[-1].verdict.parties if pv.party == p["ops"])
    assert ops_v.threshold == 2 and ops_v.status == "approved"


def test_one_approval_is_not_enough(gov):
    vote = _propose(gov, _create_pool_action(gov), 2)
    with pytest.raises(LabsError) as e:
        _execute(gov, vote, 2)
    assert e.value.error_id == "labs/VoteThreshold"


def test_outsider_cannot_propose_or_act_as_ops(gov):
    sim, p = gov["sim"], gov["p"]
    with pytest.raises(TransportError) as e:         # not an observer of OpsRules: cannot even see it
        sim.submit(_sub([p["outsider"]], ExerciseCommand(T.OPS_RULES, gov["rules"], "OpsRules_Propose", {
            "proposer": p["outsider"], "action": {"tag": "SetIntentsPaused"}, "expiresAt": 0}), "outsider"))
    assert e.value.code == "CONTRACT_NOT_FOUND"
    with pytest.raises(TransportError) as e:
        sim.submit(_sub([p["ops"]], CreateCommand(T.POOL_SNAPSHOT, {"ops": p["ops"], "readers": []}), "solo"))
    assert e.value.code == "SUBMITTER_CANNOT_ACT_VIA_PARTICIPANT"
