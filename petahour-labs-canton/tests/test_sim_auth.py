"""Daml authorization and the ``LedgerApi`` surface of the simulator (BUILD_SPEC d.4, test plan).

Daml's rules: a create needs every signatory among the authorizers; an exercise needs every
controller; inside a choice body the authorizers are the contract's signatories plus the
choice's controllers, which is how authority *chains* (a preapproval signed by the receiver
lets the registry create the receiver's holding later without the receiver submitting).
"""

from __future__ import annotations

import pytest

from petahour_canton.errors import TransportError
from petahour_canton.ledger import templates as T
from petahour_canton.ledger.api import CreateCommand, ExerciseCommand, LedgerApi, Submission
from petahour_canton.sim import CantonSim
from petahour_canton.sim.fixtures import cash_world
from petahour_canton.sim.handlers import REGISTRY


@pytest.fixture
def w():
    sim = CantonSim("poc")
    alice = sim.allocate_party("alice", participant="P-U1")
    bob = sim.allocate_party("bob", participant="P-U2")
    cash = cash_world(sim, [alice, bob])
    cash.update(sim=sim, alice=alice, bob=bob)
    return cash


def _sub(act_as, cmd, cid, **kw):
    return Submission(act_as=list(act_as), commands=[cmd], command_id=cid, **kw)


def test_every_template_has_a_handler():
    names = {T.qualified_name(t) for t in T.TEMPLATES.values()}
    assert names <= set(REGISTRY.names())
    assert len(names) == 40


def test_sim_implements_ledger_api():
    sim = CantonSim("poc")
    assert isinstance(sim, LedgerApi)
    assert sim.synchronizers() == ["labs-sync-sim", "global-sim"]
    assert sim.version()["features"]["simulator"] is True
    a = sim.allocate_party("alice")
    assert sim.allocate_party("alice") == a and a.startswith("alice::1220")
    assert sim.ledger_end() == 0


def test_create_needs_all_signatories(w):
    sim = w["sim"]
    with pytest.raises(TransportError) as e:          # alice cannot mint herself a holding
        sim.submit(_sub([w["alice"]], CreateCommand(T.USDCX_HOLDING, {
            "admin": w["admin"], "owner": w["alice"], "amount": "5.000000", "lock": None}), "forge-holding"))
    assert e.value.code == "DAML_AUTHORIZATION_ERROR"


def test_exercise_needs_all_controllers(w):
    sim = w["sim"]
    h = w["holdings"][w["alice"]]
    with pytest.raises(TransportError) as e:          # bob cannot even see alice's holding
        sim.submit(_sub([w["bob"]], ExerciseCommand(T.USDCX_HOLDING, h, "UsdcxHolding_Split",
                                                    {"splitAmount": "1.000000"}), "steal-1"))
    assert e.value.code == "CONTRACT_NOT_FOUND"
    with pytest.raises(TransportError) as e:          # disclosed, he still is not the controller
        sim.submit(_sub([w["bob"]], ExerciseCommand(T.USDCX_HOLDING, h, "UsdcxHolding_Split",
                                                    {"splitAmount": "1.000000"}), "steal-2",
                        disclosed=[sim.disclose(h)]))
    assert e.value.code == "DAML_AUTHORIZATION_ERROR"


def test_authority_chains_through_signatories(w):
    """The admin alone mints into bob's preapproval: bob's authority comes from the preapproval."""
    sim = w["sim"]
    r = sim.submit(_sub([w["admin"]], ExerciseCommand(T.USDCX_RULES, w["rules"], "UsdcxRules_Mint", {
        "owner": w["bob"], "amount": "7.000000", "preapprovalCid": w["preapprovals"][w["bob"]]}), "chain"))
    rec = sim.contract(r.exercise_result)
    assert set(rec.signatories) == {w["admin"], w["bob"]}


def test_consuming_choice_archives(w):
    sim = w["sim"]
    h = w["holdings"][w["alice"]]
    r = sim.submit(_sub([w["alice"]], ExerciseCommand(T.USDCX_HOLDING, h, "UsdcxHolding_Split",
                                                      {"splitAmount": "1.000000"}), "split"))
    assert h in r.archived_cids() and len(r.exercise_result) == 2
    with pytest.raises(TransportError) as e:
        sim.submit(_sub([w["alice"]], ExerciseCommand(T.USDCX_HOLDING, h, "UsdcxHolding_Split",
                                                      {"splitAmount": "1.000000"}), "split-again"))
    assert e.value.code == "CONTRACT_NOT_FOUND"


def test_type_and_template_errors(w):
    sim = w["sim"]
    h = w["holdings"][w["alice"]]
    with pytest.raises(TransportError) as e:
        sim.submit(_sub([w["alice"]], ExerciseCommand(T.LOAN_POSITION, h, "LoanPosition_Close", {}), "wrong-type"))
    assert e.value.code == "WRONGLY_TYPED_CONTRACT"
    with pytest.raises(TransportError) as e:
        sim.submit(_sub([w["alice"]], CreateCommand("#nope:No.Such:Template", {}), "no-template"))
    assert e.value.code == "TEMPLATES_OR_INTERFACES_NOT_FOUND"
    # through the Holding interface the type check passes (UsdcxHolding implements it), but the
    # implicit Archive is controlled by *all* signatories: the owner alone may not archive.
    with pytest.raises(TransportError) as e:
        sim.submit(_sub([w["alice"]], ExerciseCommand(T.HOLDING, h, "Archive", {}), "iface-archive"))
    assert e.value.code == "DAML_AUTHORIZATION_ERROR"


def test_ensure_violation(w):
    sim = w["sim"]
    with pytest.raises(TransportError) as e:
        sim.submit(_sub([w["admin"]], CreateCommand(T.USDCX_RULES, {
            "admin": w["admin"], "instrumentId": {"admin": w["alice"], "id": "USDCx"}}), "bad-rules"))
    assert e.value.code == "DAML_INTERPRETATION_ERROR"


def test_user_rights(w):
    sim = w["sim"]
    sim.create_user("alice-app", w["alice"], [w["alice"]], [])
    with pytest.raises(TransportError) as e:
        sim.submit(_sub([w["bob"]], CreateCommand(T.USDCX_PREAPPROVAL, {
            "admin": w["admin"], "receiver": w["bob"]}), "rights", user_id="alice-app"))
    assert e.value.code == "PERMISSION_DENIED"
