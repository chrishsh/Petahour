"""A Labs batch end to end in the simulator (smoke test of ``sim/handlers/pool.py``).

The batcher (P-L, Submission) exercises ``Batch_Apply`` on its ``BatcherDelegation``; the
body runs ``PoolLedger_ApplyBatch`` with labs-ops' authority, folds the intents with
``reference.pool.apply_batch`` and applies the effects (``PoolIntent_Fill`` creates the
requester's ``TrancheHolding``). labs-ops is decentralized (2 of P-L/P-T/P-A), so the batch
commits only after two Labs nodes re-execute it. The new ``PoolLedger`` must equal the
reference state field for field. (Full trace parity is ``test_sim_vs_reference``, a later stage.)
"""

from __future__ import annotations

import pytest

from petahour_canton.config import DEFAULT_PARAMS
from petahour_canton.errors import LabsError, TransportError
from petahour_canton.ledger import templates as T
from petahour_canton.ledger.api import CreateCommand, ExerciseCommand, Submission
from petahour_canton.reference import pool as P
from petahour_canton.sim import CantonSim, ParticipantDown
from petahour_canton.sim.handlers import pool as HP
from petahour_canton.sim.topology import CONFIRMATION, LABS_HOSTS, SUBMISSION


def _sub(act, cmd, cid, **kw):
    return Submission(act_as=list(act), commands=[cmd], command_id=cid, **kw)


@pytest.fixture
def lab():
    sim = CantonSim("poc")
    p = {"ops": sim.allocate_party("labs-ops", hosts=[("P-L", SUBMISSION)], threshold=1),
         "compliance": sim.allocate_party("labs-compliance", hosts=[("P-L", SUBMISSION)], threshold=1),
         "batcher": sim.allocate_party("labs-batcher"), "curator": sim.allocate_party("labs-curator"),
         "treasury": sim.allocate_party("labs-treasury"), "petahour": sim.allocate_party("petahour"),
         "senior1": sim.allocate_party("senior1", participant="P-U3"),
         "senior2": sim.allocate_party("senior2", participant="P-U4")}
    ops, now = p["ops"], sim.clock.now
    cfg = HP.config_data(DEFAULT_PARAMS, curator=p["curator"], treasury=p["treasury"], petahour=p["petahour"])
    c = {"pool_id": cfg["poolId"], "t0": now}
    c["config"] = sim.submit(_sub([ops], CreateCommand(T.POOL_CONFIG, {"ops": ops, "config": cfg}), "cfg")).created_cid()
    c["ledger"] = sim.submit(_sub([ops], CreateCommand(T.POOL_LEDGER, HP.zero_ledger_args(
        ops, c["config"], cfg["poolId"], now)), "ledger")).created_cid()
    c["freeze"] = sim.submit(_sub([p["compliance"]], CreateCommand(T.FREEZE_LIST, {
        "compliance": p["compliance"], "ops": ops, "frozen": [p["senior2"]]}), "freeze")).created_cid()
    c["factory"] = sim.submit(_sub([ops], CreateCommand(T.INTENT_FACTORY, {
        "ops": ops, "poolId": cfg["poolId"], "paused": False, "observers": [p["senior1"], p["senior2"]]}),
        "factory")).created_cid()
    c["delegation"] = sim.submit(_sub([ops], CreateCommand(T.BATCHER_DELEGATION, {
        "ops": ops, "batcher": p["batcher"], "active": True}), "delegation")).created_cid()
    for party in ("ops", "compliance"):                 # ADR 7.3 step 3: decentralize after bootstrap
        sim.rehost(p[party], [(pid, CONFIRMATION) for pid in LABS_HOSTS], threshold=2)
    return {"sim": sim, "p": p, "c": c}


def _intent(lab, who, n, assets="1000.000000"):
    p, c = lab["p"], lab["c"]
    return lab["sim"].submit(_sub([p[who]], ExerciseCommand(T.INTENT_FACTORY, c["factory"], "IntentFactory_Submit", {
        "requester": p[who], "intentId": f"i{n}", "op": {"tag": "OpSeniorDeposit", "assets": assets}}),
        f"intent-{n}")).created_cid(T.POOL_INTENT)


def _batch(lab, intents, n, expected_seq=0, read_as=True, mode="Lenient"):
    sim, p, c = lab["sim"], lab["p"], lab["c"]
    args = {"batchTime": sim.clock.now, "expectedSeq": expected_seq, "mode": mode, "freezeCid": c["freeze"],
            "items": [{"tag": "ItemIntent", "intentCid": i} for i in intents], "batchRef": f"b{n}"}
    return sim.submit(_sub([p["batcher"]], ExerciseCommand(T.BATCHER_DELEGATION, c["delegation"], "Batch_Apply", {
        "ledgerCid": c["ledger"], "args": args}), f"batch-{n}", read_as=[p["ops"]] if read_as else []))


def test_batch_matches_reference(lab):
    sim, p, c = lab["sim"], lab["p"], lab["c"]
    i1 = _intent(lab, "senior1", 1)
    i2 = _intent(lab, "senior2", 2)                     # frozen: rejected inside the batch
    sim.clock.advance(5)
    r = _batch(lab, [i1, i2], 1)
    out = r.exercise_result
    assert out["newSeq"] == 1
    assert [o["tag"] for o in out["outcomes"]] == ["Filled", "Rejected"]
    assert out["outcomes"][1]["rejection"]["errorId"] == "labs/NotEligible"
    holding = sim.active_contracts([p["senior1"]], [T.TRANCHE_HOLDING])[0].args
    assert (holding["tranche"], holding["shares"]) == ("Senior", "1000.000000000000")
    assert sim.active_contracts([p["senior2"]], [T.POOL_INTENT]) == []    # the rejected intent is archived

    t0 = c["t0"]
    env = P.Env(DEFAULT_PARAMS, None, lambda who: who != p["senior2"], p["curator"], p["treasury"], p["petahour"])
    items = [P.Item(p["senior1"], P.Op.make("OpSeniorDeposit", assets="1000.000000"), "i1", t0, None),
             P.Item(p["senior2"], P.Op.make("OpSeniorDeposit", assets="1000.000000"), "i2", t0, None)]
    ref = P.apply_batch(env, P.new_pool(t0), {}, items, t0 + 5, "Lenient", 0)
    new_ledger = sim.contract(out["ledgerCid"]).args
    assert HP.state_to_args(ref.state) == {k: new_ledger[k] for k in ("market", "vault", "book")}
    assert not sim.contract(c["ledger"]).active                           # single writer: old ledger archived

    ops_v = next(pv for pv in sim.log[-1].verdict.parties if pv.party == p["ops"])
    assert ops_v.threshold == 2 and ops_v.status == "approved"


def test_batch_survives_one_labs_node_down(lab):
    i1 = _intent(lab, "senior1", 1)
    lab["sim"].inject(ParticipantDown("P-A"))
    assert _batch(lab, [i1], 1).exercise_result["newSeq"] == 1


def test_wrong_expected_seq_fails_whole_batch(lab):
    i1 = _intent(lab, "senior1", 1)
    end = lab["sim"].ledger_end()
    with pytest.raises(LabsError):
        _batch(lab, [i1], 1, expected_seq=7)
    assert lab["sim"].ledger_end() == end


def test_batcher_needs_ops_read_rights(lab):
    i1 = _intent(lab, "senior1", 1)
    with pytest.raises(TransportError) as e:
        _batch(lab, [i1], 1, read_as=False)           # the PoolLedger is invisible to the batcher alone
    assert e.value.code == "CONTRACT_NOT_FOUND"
