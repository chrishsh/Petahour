"""Live round trip against the local multi-synchronizer Canton sandbox (``@live``, BUILD_SPEC f).

Auto-skips unless ``GET /livez`` answers on the JSON Ledger API (default localhost:7575, or
``PETAHOUR_JSON_URL``). The sandbox is shared and long-running: these tests never stop it,
and every party and user gets a fresh random suffix, so reruns never collide with earlier
contracts. They use the MockCash (USDCx stand-in) package because its ``UsdcxRules`` has a
single signatory, which keeps the reassignment demo to one submitting party.

What is shown, in Canton terms:
* one party hosted on two synchronizers (allocate the same hint on each);
* a user with ``CanActAs`` / ``CanReadAs`` rights;
* a DAR uploaded and vetted per synchronizer (``vetAllPackages=true&synchronizerId=...``);
* create, exercise (including a nested exercise), the ACS at two offsets, the ledger end;
* a reassignment synchronizer-1 -> synchronizer-2 -> synchronizer-1 (counter 1, then 2);
* a Daml ``failWithStatus`` surfacing as ``LabsError("labs/ZeroAmount", {"amount": ...})``.
"""

from __future__ import annotations

import json
import os
import uuid
from decimal import Decimal
from types import SimpleNamespace

import pytest

from petahour_canton.config import PORTS
from petahour_canton.errors import LabsError, TransportError
from petahour_canton.ledger import templates as T
from petahour_canton.ledger import values as V
from petahour_canton.ledger.api import CreateCommand, ExerciseCommand, Submission
from petahour_canton.ledger.json_api import JsonLedgerClient

pytestmark = pytest.mark.live

DARS = ("petahour-labs-iface-0.1.0.dar", "petahour-labs-mockcash-0.1.0.dar")


@pytest.fixture(scope="module")
def lv(root):
    url = os.environ.get("PETAHOUR_JSON_URL", f"http://127.0.0.1:{PORTS.json}")
    c = JsonLedgerClient(url, timeout=60)
    if not c.livez():
        pytest.skip("sandbox not answering /livez")
    aliases = c.synchronizer_aliases()
    if not {"synchronizer-1", "synchronizer-2"} <= set(aliases):
        pytest.skip(f"needs the multi-sync sandbox, connected to {sorted(aliases)}")
    dars = root / "build" / "dars"
    if not all((dars / d).exists() for d in DARS):
        pytest.skip("build/dars not built (run make build)")
    tag = uuid.uuid4().hex[:10]
    ns = SimpleNamespace(c=c, s1=aliases["synchronizer-1"], s2=aliases["synchronizer-2"], tag=tag, dars=dars,
                         manifest=json.loads((dars / "manifest.json").read_text()))
    ns.pkg = {d: c.upload_dar(str(dars / d)) for d in DARS}            # on both synchronizers
    ns.admin = c.allocate_party(f"phl-live-admin-{tag}")                # hosted on both synchronizers
    ns.alice = c.allocate_party(f"phl-live-alice-{tag}")
    return ns


def sub(lv, party, *commands, sync=None):
    return Submission(act_as=[party], commands=list(commands), synchronizer_id=sync)


def new_rules(lv, sync=None) -> str:
    """Create a USDCx rules contract (signatory admin, reader alice); returns its contract id."""
    res = lv.c.submit(sub(lv, lv.admin, CreateCommand(T.USDCX_RULES, {
        "admin": lv.admin, "instrumentId": {"admin": lv.admin, "id": "USDCx"}, "readers": [lv.alice]}), sync=sync))
    return res.created_cid(T.USDCX_RULES)


def test_version_and_topology(lv):
    assert lv.c.version()["version"].startswith("3.")
    assert lv.c.synchronizers() == [lv.s1, lv.s2]
    assert lv.c.ledger_end() > 0


def test_party_hosted_on_two_synchronizers(lv):
    hint = f"phl-live-bob-{lv.tag}"
    bob = lv.c.allocate_party(hint)
    assert bob.startswith(hint + "::")
    assert lv.c.allocate_party(hint) == bob              # already allocated on both: idempotent
    assert lv.c.allocate_party(hint, lv.s2) == bob
    assert lv.c.find_party(hint) == bob


def test_user_rights(lv):
    uid = f"phl-live-user-{lv.tag}"
    lv.c.create_user(uid, lv.admin, [lv.admin, lv.alice], [lv.admin])
    lv.c.create_user(uid, lv.admin, [lv.admin], [lv.alice])          # exists: rights are granted, no error
    kinds = {(k, v["value"]["party"]) for r in lv.c.user_rights(uid) for k, v in r["kind"].items()}
    assert {("CanActAs", lv.admin), ("CanActAs", lv.alice), ("CanReadAs", lv.admin), ("CanReadAs", lv.alice)} <= kinds


def test_dar_upload_returns_manifest_ids(lv):
    for d in DARS:
        name = d.rsplit("-", 1)[0]
        assert lv.pkg[d] == lv.manifest[name]["packageId"]
    # uploading the same DAR again (one synchronizer) is a no-op on Canton
    assert lv.c.upload_dar(str(lv.dars / DARS[1]), lv.s1) == lv.pkg[DARS[1]]


def test_create_exercise_acs_round_trip(lv):
    rules = new_rules(lv, lv.s1)
    pa = lv.c.submit(sub(lv, lv.alice, ExerciseCommand(T.USDCX_RULES, rules, "UsdcxRules_RequestPreapproval",
                                                       {"receiver": lv.alice, "providers": []})))
    pa_cid = pa.exercise_result
    assert pa.created_cid(T.USDCX_PREAPPROVAL) == pa_cid
    mint = lv.c.submit(sub(lv, lv.admin, ExerciseCommand(T.USDCX_RULES, rules, "UsdcxRules_Mint", {
        "owner": lv.alice, "amount": Decimal("100"), "preapprovalCid": pa_cid})))
    holding = mint.exercise_result
    assert [e.choice for e in mint.events if e.kind == "exercised"] == ["UsdcxRules_Mint", "UsdcxPreapproval_Receive"]
    created = mint.created(T.USDCX_HOLDING)[0]
    assert created.contract_id == holding and V.decode(created.args["amount"], V.DECIMAL) == Decimal(100)
    assert created.args["amount"] == "100.0000000000"                  # Decimal = Numeric 10 on the wire
    assert sorted(created.signatories) == sorted([lv.admin, lv.alice])

    split = lv.c.submit(sub(lv, lv.alice, ExerciseCommand(T.USDCX_HOLDING, holding, "UsdcxHolding_Split",
                                                          {"splitAmount": Decimal("40")})))
    a, b = V.tuple2(split.exercise_result)
    assert holding in split.archived_cids() and split.offset > mint.offset

    end = lv.c.ledger_end()
    assert end >= split.offset
    now = {e.contract_id: V.decode(e.args["amount"], V.DECIMAL)
           for e in lv.c.active_contracts([lv.alice], [T.USDCX_HOLDING])}
    assert now == {a: Decimal(40), b: Decimal(60)}
    before = {e.contract_id for e in lv.c.active_contracts([lv.alice], [T.USDCX_HOLDING], at_offset=mint.offset)}
    assert before == {holding}                                       # the ACS as of the mint
    acs = lv.c.active_contracts([lv.admin], None)                     # wildcard: every template admin sees
    mine = {e.contract_id: e for e in acs}
    assert {rules, a, b} <= set(mine) and mine[rules].synchronizer_id == lv.s1
    assert mine[a].created_event_blob                                 # includeCreatedEventBlob for disclosure


def test_reassignment_round_trip(lv):
    rules = new_rules(lv, lv.s1)
    out = lv.c.reassign(rules, lv.s1, lv.s2, lv.admin)
    assert out["counter"] == 1 and out["reassignmentId"] and out["unassignMs"] > 0 and out["assignMs"] > 0
    entry = {e.contract_id: e for e in lv.c.active_contracts([lv.admin], [T.USDCX_RULES])}[rules]
    assert (entry.synchronizer_id, entry.reassignment_counter) == (lv.s2, 1)
    # the contract keeps its id and stays usable on its new synchronizer
    tx = lv.c.submit(sub(lv, lv.alice, ExerciseCommand(T.USDCX_RULES, rules, "UsdcxRules_RequestPreapproval",
                                                       {"receiver": lv.alice, "providers": []})))
    assert tx.synchronizer_id == lv.s2
    back = lv.c.reassign(rules, lv.s2, lv.s1, lv.admin)
    assert back["counter"] == 2
    entry = {e.contract_id: e for e in lv.c.active_contracts([lv.admin], [T.USDCX_RULES])}[rules]
    assert (entry.synchronizer_id, entry.reassignment_counter) == (lv.s1, 2)
    # unassigning from a synchronizer the contract is not on is refused by Canton
    with pytest.raises(TransportError) as ei:
        lv.c.reassign(rules, lv.s2, lv.s1, lv.admin)
    assert ei.value.http_status == 400


def test_labs_error_is_parsed(lv):
    rules = new_rules(lv)
    pa = lv.c.submit(sub(lv, lv.alice, ExerciseCommand(T.USDCX_RULES, rules, "UsdcxRules_RequestPreapproval",
                                                       {"receiver": lv.alice, "providers": []}))).exercise_result
    with pytest.raises(LabsError) as ei:
        lv.c.submit(sub(lv, lv.admin, ExerciseCommand(T.USDCX_RULES, rules, "UsdcxRules_Mint", {
            "owner": lv.alice, "amount": Decimal("0"), "preapprovalCid": pa})))
    assert ei.value.error_id == "labs/ZeroAmount" and ei.value.meta == {"amount": "0.0"}
    assert ei.value.canton_code == "DAML_FAILURE" and ei.value.http_status == 400
    with pytest.raises(LabsError) as ei:
        lv.c.submit(sub(lv, lv.admin, ExerciseCommand(T.USDCX_RULES, rules, "UsdcxRules_Mint", {
            "owner": lv.alice, "amount": Decimal("1.0000001"), "preapprovalCid": pa})))
    assert ei.value.error_id == "labs/OffGrid"
    # a template the participant does not know is a transport error, not a business rule
    with pytest.raises(TransportError) as ei:
        lv.c.submit(sub(lv, lv.admin, CreateCommand(T.tid(T.PKG_MOCKCASH, "MockCash.Usdcx", "NoSuchTemplate"), {})))
    assert (ei.value.code, ei.value.http_status) == ("TEMPLATES_OR_INTERFACES_NOT_FOUND", 404)
