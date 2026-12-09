"""Sub-transaction privacy in the simulator (BUILD_SPEC d.4 "Privacy", notebook N39).

Canton never broadcasts a transaction. Each node of the transaction tree has **informees**
(create: signatories and observers; consuming exercise: stakeholders, actors and choice
observers; nonconsuming exercise and fetch: signatories and actors). A party **witnesses** a
node when it is an informee of the node or of an ancestor. A participant receives only the
views its hosted parties witness, and the sequencer sees only metadata. The active contract
set a party can query is stakeholder-only.
"""

from __future__ import annotations

import dataclasses

import pytest

from petahour_canton.errors import TransportError
from petahour_canton.ledger import templates as T
from petahour_canton.ledger.api import ExerciseCommand, Submission
from petahour_canton.sim import CantonSim
from petahour_canton.sim import privacy as PV
from petahour_canton.sim.engine import Node
from petahour_canton.sim.fixtures import N39_EXPECTED, N39_TEMPLATES, n39_world, transfer_preapproved


@pytest.fixture(scope="module")
def world():
    sim = CantonSim("poc")
    w = n39_world(sim)
    w["sim"] = sim
    return w


def _node(kind, consuming=False, sigs=("s",), obs=("o",), actors=(), cobs=()):
    return Node(0, kind, "00cid", "#p:M:T", {}, tuple(sigs), tuple(obs), choice="C", actors=tuple(actors),
                choice_observers=tuple(cobs), consuming=consuming)


def test_informee_rules_per_node_kind():
    assert PV.node_informees(_node("create")) == {"s", "o"}
    assert PV.node_informees(_node("exercise", True, actors=("a",), cobs=("c",))) == {"s", "o", "a", "c"}
    assert PV.node_informees(_node("exercise", False, actors=("a",), cobs=("c",))) == {"s", "a", "c"}
    assert PV.node_informees(_node("fetch", actors=("a",))) == {"s", "a"}      # observers of a fetch learn nothing


def test_n39_matrix(world):
    m = world["sim"].privacy_matrix(world["parties"], N39_TEMPLATES)
    assert m == N39_EXPECTED


def test_borrower2_never_sees_borrower1_position(world):
    sim, p, c = world["sim"], world["parties"], world["contracts"]
    pos1 = c["positions"]["borrower1"]
    assert [e.contract_id for e in sim.active_contracts([p["borrower2"]], [T.LOAN_POSITION])] == \
        [c["positions"]["borrower2"]]
    assert pos1 not in sim.visible_contracts(p["borrower2"])
    assert all(ev.contract_id != pos1 for ev in sim.projection("P-U2"))   # the node never received it
    assert any(ev.contract_id == pos1 for ev in sim.projection("P-U1"))


def test_petahour_and_liquidator_see_no_positions(world):
    sim, p, c = world["sim"], world["parties"], world["contracts"]
    positions = set(c["positions"].values())
    for who, pid in (("petahour", "P-PH"), ("liquidator1", "P-U4")):
        assert sim.active_contracts([p[who]], [T.LOAN_POSITION]) == []
        assert not positions & {ev.contract_id for ev in sim.projection(pid)}
    assert sim.active_contracts([p["liquidator1"]], [T.LIQUIDATION_OPPORTUNITY])[0].contract_id == c["opportunity"]


def test_usdcx_admin_sees_every_holding_but_no_pool_state(world):
    sim, p = world["sim"], world["parties"]
    holdings = sim.active_contracts([p["usdcx_admin"]], [T.USDCX_HOLDING])
    assert len(holdings) == 4 and {e.args["owner"] for e in holdings} == \
        {p["borrower1"], p["borrower2"], p["senior1"], p["liquidator1"]}
    pool_templates = {T.LOAN_POSITION, T.TRANCHE_HOLDING, T.POOL_INTENT, T.INTENT_FACTORY}
    seen = {ev.template_id for ev in sim.projection("P-USDC")}
    assert not any(t.split(":", 1)[1] in s for t in pool_templates for s in seen)


def test_active_contracts_is_stakeholder_only(world):
    sim, p = world["sim"], world["parties"]
    for label, party in p.items():
        for ev in sim.active_contracts([party]):
            rec = sim.contract(ev.contract_id)
            assert party in rec.stakeholders, (label, ev.template_id)


def test_witness_is_not_stakeholder():
    """bob witnesses the sender-side change only through ancestors he is an informee of: here none."""
    from petahour_canton.sim.fixtures import cash_world
    sim = CantonSim("poc")
    alice = sim.allocate_party("alice", participant="P-U1")
    bob = sim.allocate_party("bob", participant="P-U2")
    cash = cash_world(sim, [alice, bob])
    r = transfer_preapproved(sim, cash, alice, bob, "100.000000", "priv-1")
    change = r.exercise_result["senderChangeCids"][0]
    received = r.exercise_result["receiverHoldingCid"]
    p_u2 = {ev.contract_id for ev in sim.projection("P-U2") if ev.update_id == r.update_id}
    assert received in p_u2 and change not in p_u2             # bob's view is the Receive subtree only
    p_u1 = {ev.contract_id for ev in sim.projection("P-U1") if ev.update_id == r.update_id}
    assert change in p_u1 and received in p_u1                  # alice witnesses the whole tree she submitted
    assert received not in {e.contract_id for e in sim.active_contracts([alice])}   # witness, not stakeholder


def test_views_and_recipients():
    from petahour_canton.sim.fixtures import cash_world
    sim = CantonSim("poc")
    alice = sim.allocate_party("alice", participant="P-U1")
    bob = sim.allocate_party("bob", participant="P-U2")
    cash = cash_world(sim, [alice, bob])
    r = transfer_preapproved(sim, cash, alice, bob, "100.000000", "priv-2")
    rec = next(x for x in sim.log if x.update_id == r.update_id)
    assert [n for _, n in rec.shapes] == [2, 3]                 # {P-USDC, P-U1} then {P-USDC, P-U1, P-U2}
    msg = sim.sequencers["labs-sync-sim"].log[-1]
    assert set(msg.recipients) == {"P-USDC", "P-U1", "P-U2"} and msg.view_count == 2


def test_contracts_need_stakeholder_or_disclosure():
    """Canton 3: an input contract must have an actAs/readAs stakeholder or be disclosed."""
    from petahour_canton.sim.fixtures import cash_world
    sim = CantonSim("poc")
    alice = sim.allocate_party("alice", participant="P-U1")
    cash = cash_world(sim, [alice])
    sub = Submission(act_as=[alice], command_id="nodisc", commands=[ExerciseCommand(
        T.USDCX_RULES, cash["rules"], "UsdcxRules_RequestPreapproval", {"receiver": alice, "providers": []})])
    with pytest.raises(TransportError) as e:
        sim.submit(sub)
    assert e.value.code == "CONTRACT_NOT_FOUND"
    sub.disclosed = [sim.disclose(cash["rules"])]
    sim.submit(sub)


def test_disclosed_contract_pinned_to_other_synchronizer_is_refused():
    from petahour_canton.sim.fixtures import cash_world
    sim = CantonSim("poc")
    alice = sim.allocate_party("alice", participant="P-U1")
    cash = cash_world(sim, [alice])
    d = dataclasses.replace(sim.disclose(cash["rules"]), synchronizer_id="global-sim")
    sub = Submission(act_as=[alice], command_id="pin", disclosed=[d], commands=[ExerciseCommand(
        T.USDCX_RULES, cash["rules"], "UsdcxRules_RequestPreapproval", {"receiver": alice, "providers": []})])
    with pytest.raises(TransportError) as e:
        sim.submit(sub)
    assert e.value.code == "DISCLOSED_CONTRACTS_SYNCHRONIZER_ID_MISMATCH"
