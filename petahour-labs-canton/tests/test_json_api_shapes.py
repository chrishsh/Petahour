"""Golden request bodies of every ``JsonLedgerClient`` method and Daml-LF JSON codec round trips.

No network: a recording fake session stands in for ``requests.Session`` (BUILD_SPEC f,
``test_json_api_shapes.py``). The bodies asserted here are the exact JSON Ledger API v2 shapes
that were verified against the local sandbox (LIVE_SANDBOX_FACTS); ``test_json_api_live.py``
replays them for real.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
import requests

from petahour_canton.ledger import templates as T
from petahour_canton.ledger import values as V
from petahour_canton.ledger.api import (CreateAndExercise, CreateCommand, Disclosed, ExerciseCommand, LedgerApi,
                                        Submission)
from petahour_canton.ledger.json_api import JsonLedgerClient, parse_event, submission_body

S1 = "synchronizer-1::1220aa"
S2 = "synchronizer-2::1220bb"
ALICE = "alice::1220cc"
BOB = "bob::1220dd"
PKG = "9005ec0910d73469dc8a041e64b2fa44d61a67664764533a9e5abff82d48c227"


def _resp(status: int = 200, body=None) -> requests.Response:
    r = requests.Response()
    r.status_code = status
    r._content = b"" if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode())
    return r


class FakeSession:
    """Records every request; answers from a route table ``{(method, path): body or callable}``."""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def request(self, method, url, data=None, params=None, headers=None, timeout=None):
        path = url.split("://", 1)[1].split("/", 1)[1]
        path = "/" + path
        body = None
        if data and (headers or {}).get("Content-Type") == "application/json":
            body = json.loads(data)
        self.calls.append({"method": method, "path": path, "params": params, "headers": headers or {},
                           "body": body, "data": data})
        ans = self.routes[(method, path)]
        ans = ans(self.calls[-1]) if callable(ans) else ans
        return ans if isinstance(ans, requests.Response) else _resp(200, ans)

    def get(self, url, timeout=None):
        return self.request("GET", url)


SYNCS = {"connectedSynchronizers": [
    {"synchronizerAlias": "synchronizer-2", "synchronizerId": S2, "permission": "PARTICIPANT_PERMISSION_UNSPECIFIED"},
    {"synchronizerAlias": "synchronizer-1", "synchronizerId": S1, "permission": "PARTICIPANT_PERMISSION_UNSPECIFIED"}]}


def client(routes):
    sess = FakeSession(routes)
    return JsonLedgerClient("http://ledger.test:7575", session=sess, sleep=lambda s: None), sess


# --- golden request bodies ----------------------------------------------------------------------
def test_client_satisfies_protocol():
    assert isinstance(JsonLedgerClient(), LedgerApi)


def test_version_and_synchronizers_sorted_by_alias():
    c, s = client({("GET", "/v2/version"): {"version": "3.7.5"},
                   ("GET", "/v2/state/connected-synchronizers"): SYNCS})
    assert c.version()["version"] == "3.7.5"
    assert c.synchronizers() == [S1, S2]
    assert c.synchronizer("synchronizer-2") == S2
    assert [x["path"] for x in s.calls] == ["/v2/version", "/v2/state/connected-synchronizers"]
    c.synchronizers()                                     # cached: no second topology call
    assert len(s.calls) == 2


def test_allocate_party_once_per_synchronizer():
    party = "phl-a::1220ee"
    c, s = client({("GET", "/v2/state/connected-synchronizers"): SYNCS,
                   ("POST", "/v2/parties"): {"partyDetails": {"party": party, "isLocal": True}}})
    assert c.allocate_party("phl-a") == party
    posts = [x["body"] for x in s.calls if x["method"] == "POST"]
    assert posts == [{"partyIdHint": "phl-a", "identityProviderId": "", "synchronizerId": S1},
                     {"partyIdHint": "phl-a", "identityProviderId": "", "synchronizerId": S2}]
    s.calls.clear()
    assert c.allocate_party("phl-a", S2) == party
    assert [x["body"]["synchronizerId"] for x in s.calls] == [S2]


def test_create_user_body():
    c, s = client({("POST", "/v2/users"): {"user": {"id": "u1"}}})
    c.create_user("u1", ALICE, [ALICE, BOB], [BOB])
    assert s.calls[0]["body"] == {
        "user": {"id": "u1", "primaryParty": ALICE, "isDeactivated": False, "identityProviderId": ""},
        "rights": [{"kind": {"CanActAs": {"value": {"party": ALICE}}}},
                   {"kind": {"CanActAs": {"value": {"party": BOB}}}},
                   {"kind": {"CanReadAs": {"value": {"party": BOB}}}}]}


def test_upload_dar_per_synchronizer(tmp_path, root):
    dar = root / "build" / "dars" / "petahour-labs-mockcash-0.1.0.dar"
    if not dar.exists():
        pytest.skip("build/dars not built")
    c, s = client({("GET", "/v2/state/connected-synchronizers"): SYNCS, ("POST", "/v2/dars"): {}})
    manifest = json.loads((root / "build" / "dars" / "manifest.json").read_text())
    assert c.upload_dar(str(dar)) == manifest["petahour-labs-mockcash"]["packageId"]
    ups = [x for x in s.calls if x["path"] == "/v2/dars"]
    assert [u["params"] for u in ups] == [{"vetAllPackages": "true", "synchronizerId": S1},
                                          {"vetAllPackages": "true", "synchronizerId": S2}]
    assert all(u["headers"]["Content-Type"] == "application/octet-stream" and u["data"] == dar.read_bytes()
               for u in ups)
    # without manifest.json the id is read from the DAR's own META-INF/MANIFEST.MF
    lone = tmp_path / dar.name
    lone.write_bytes(dar.read_bytes())
    from petahour_canton.ledger import json_api
    old = json_api.MANIFEST
    json_api.MANIFEST = tmp_path / "missing.json"
    try:
        assert json_api.main_package_id(lone) == manifest["petahour-labs-mockcash"]["packageId"]
    finally:
        json_api.MANIFEST = old


def _tx_answer(call):
    return {"transaction": {"updateId": "1220ff", "commandId": call["body"]["commands"]["commandId"], "offset": 39,
                            "synchronizerId": S1, "recordTime": "2027-01-04T00:00:01Z", "paidTrafficCost": 0,
                            "events": []}}


def test_submit_golden_body():
    sub = Submission(
        act_as=[ALICE], read_as=[BOB], command_id="cmd-1", synchronizer_id=S1,
        commands=[CreateCommand(T.USDCX_RULES, {"admin": ALICE, "instrumentId": {"admin": ALICE, "id": "USDCx"},
                                                "readers": [BOB]}),
                  ExerciseCommand(T.USDCX_RULES, "00abc", "UsdcxRules_Mint",
                                  {"owner": BOB, "amount": Decimal("100.5"), "preapprovalCid": "00def"}),
                  CreateAndExercise(T.OPS_VOTE, {"n": 3}, "OpsVote_Cast", {"approve": True})],
        disclosed=[Disclosed(T.POOL_CONFIG, "00cfg", "CgMxLjE=", S1)])
    assert submission_body(sub) == {
        "commands": {
            "commands": [
                {"CreateCommand": {"templateId": "#petahour-labs-mockcash:MockCash.Usdcx:UsdcxRules",
                                   "createArguments": {"admin": ALICE, "instrumentId": {"admin": ALICE, "id": "USDCx"},
                                                       "readers": [BOB]}}},
                {"ExerciseCommand": {"templateId": "#petahour-labs-mockcash:MockCash.Usdcx:UsdcxRules",
                                     "contractId": "00abc", "choice": "UsdcxRules_Mint",
                                     "choiceArgument": {"owner": BOB, "amount": "100.5", "preapprovalCid": "00def"}}},
                {"CreateAndExerciseCommand": {"templateId": "#petahour-labs-core:Labs.Governance:OpsVote",
                                              "createArguments": {"n": "3"}, "choice": "OpsVote_Cast",
                                              "choiceArgument": {"approve": True}}}],
            "commandId": "cmd-1", "userId": "petahour-labs-poc", "actAs": [ALICE], "readAs": [BOB],
            "disclosedContracts": [{"templateId": "#petahour-labs-core:Labs.Pool.Config:PoolConfig",
                                    "contractId": "00cfg", "createdEventBlob": "CgMxLjE=", "synchronizerId": S1}],
            "synchronizerId": S1},
        "transactionFormat": {
            "eventFormat": {"filtersByParty": {
                p: {"cumulative": [{"identifierFilter": {"WildcardFilter": {"value": {"includeCreatedEventBlob": False}}}}]}
                for p in (ALICE, BOB)}, "verbose": True},
            "transactionShape": "TRANSACTION_SHAPE_LEDGER_EFFECTS"}}
    c, s = client({("POST", "/v2/commands/submit-and-wait-for-transaction"): _tx_answer})
    res = c.submit(sub)
    assert s.calls[0]["body"] == submission_body(sub)
    assert (res.update_id, res.offset, res.command_id, res.synchronizer_id) == ("1220ff", 39, "cmd-1", S1)
    assert res.bytes_estimate == len(s.calls[0]["data"]) + len(json.dumps(_tx_answer(s.calls[0])).encode())


def test_submit_defaults_no_synchronizer_pin():
    sub = Submission(act_as=[ALICE], commands=[CreateCommand(T.USDCX_RULES, {"admin": ALICE})])
    body = submission_body(sub)["commands"]
    assert "synchronizerId" not in body and body["disclosedContracts"] == [] and body["readAs"] == []
    assert len(body["commandId"]) == 32 and body["userId"] == "petahour-labs-poc"
    assert Submission(act_as=[ALICE], commands=[]).command_id != sub.command_id


def test_active_contracts_and_ledger_end_bodies():
    c, s = client({("GET", "/v2/state/ledger-end"): {"offset": 41, "synchronizerTimes": []},
                   ("POST", "/v2/state/active-contracts"): []})
    assert c.ledger_end() == 41
    c.active_contracts([ALICE, BOB], [T.USDCX_HOLDING, T.USDCX_RULES])
    acs = s.calls[-1]
    tf = lambda t: {"identifierFilter": {"TemplateFilter": {"value": {"templateId": t, "includeCreatedEventBlob": True}}}}
    assert acs["body"] == {"activeAtOffset": 41, "eventFormat": {"filtersByParty": {
        p: {"cumulative": [tf(T.USDCX_HOLDING), tf(T.USDCX_RULES)]} for p in (ALICE, BOB)}, "verbose": False}}
    n = len(s.calls)
    c.active_contracts([ALICE], None, at_offset=7)       # wildcard, explicit offset: no ledger-end call
    assert len(s.calls) == n + 1
    assert s.calls[-1]["body"] == {"activeAtOffset": 7, "eventFormat": {"filtersByParty": {ALICE: {"cumulative": [
        {"identifierFilter": {"WildcardFilter": {"value": {"includeCreatedEventBlob": True}}}}]}}, "verbose": False}}


def test_reassign_bodies():
    def answer(call):
        cmd = call["body"]["reassignmentCommands"]["commands"][0]["command"]
        if "UnassignCommand" in cmd:
            return {"reassignment": {"offset": 44, "paidTrafficCost": 0, "events": [{"JsUnassignedEvent": {"value": {
                "reassignmentId": "rid-1", "contractId": "00abc", "reassignmentCounter": 1}}}]}}
        return {"reassignment": {"offset": 47, "paidTrafficCost": 0, "events": [{"JsAssignmentEvent": {
            "source": S1, "target": S2, "reassignmentId": "rid-1", "reassignmentCounter": 1, "createdEvent": {}}}]}}

    c, s = client({("POST", "/v2/commands/submit-and-wait-for-reassignment"): answer})
    out = c.reassign("00abc", S1, S2, ALICE)
    ef = {"filtersByParty": {ALICE: {"cumulative": [{"identifierFilter": {"WildcardFilter": {"value": {
        "includeCreatedEventBlob": False}}}}]}}, "verbose": True}
    un, asg = (x["body"] for x in s.calls)
    assert un["eventFormat"] == ef and asg["eventFormat"] == ef
    assert un["reassignmentCommands"]["commands"] == [{"command": {"UnassignCommand": {"value": {
        "contractId": "00abc", "source": S1, "target": S2}}}}]
    assert asg["reassignmentCommands"]["commands"] == [{"command": {"AssignCommand": {"value": {
        "reassignmentId": "rid-1", "source": S1, "target": S2}}}}]
    assert un["reassignmentCommands"]["submitter"] == ALICE and un["reassignmentCommands"]["userId"] == "petahour-labs-poc"
    assert out["counter"] == 1 and out["reassignmentId"] == "rid-1" and out["offset"] == 47
    assert out["unassignMs"] >= 0 and out["assignMs"] >= 0


def test_token_sets_bearer_header():
    sess = FakeSession({("GET", "/v2/version"): {"version": "x"}})
    JsonLedgerClient("http://ledger.test:7575", token="demo-token", session=sess).version()
    assert sess.calls[0]["headers"]["Authorization"] == "Bearer demo-token"


# --- event parsing (shapes captured from the sandbox) --------------------------------------------
def test_parse_events_normalises_template_ids():
    created = {"CreatedEvent": {"offset": 39, "nodeId": 3, "contractId": "00d3", "templateId": f"{PKG}:MockCash.Usdcx:UsdcxHolding",
                                "createArgument": {"admin": ALICE, "owner": BOB, "amount": "100.0000000000", "lock": None},
                                "createdEventBlob": "", "witnessParties": [BOB], "signatories": [ALICE, BOB],
                                "observers": [], "packageName": "petahour-labs-mockcash"}}
    ex = {"ExercisedEvent": {"offset": 39, "nodeId": 0, "contractId": "001f", "templateId": f"{PKG}:MockCash.Usdcx:UsdcxRules",
                             "choice": "UsdcxRules_Mint", "choiceArgument": {"amount": "100.0000000000"},
                             "actingParties": [ALICE], "consuming": False, "witnessParties": [ALICE],
                             "exerciseResult": "00d3", "packageName": "petahour-labs-mockcash"}}
    arch = {"ArchivedEvent": {"contractId": "00aa", "templateId": f"{PKG}:MockCash.Usdcx:UsdcxHolding", "witnessParties": [BOB]}}
    c_ev, x_ev, a_ev = (parse_event(w, S1) for w in (created, ex, arch))
    assert c_ev.kind == "created" and c_ev.template_id == T.USDCX_HOLDING and c_ev.raw_template_id.startswith(PKG)
    assert c_ev.created_event_blob is None and c_ev.signatories == [ALICE, BOB] and c_ev.offset == 39
    assert V.decode(c_ev.args["amount"], V.DECIMAL) == Decimal(100)
    assert x_ev.kind == "exercised" and x_ev.result == "00d3" and x_ev.choice == "UsdcxRules_Mint" and not x_ev.consuming
    assert a_ev.kind == "archived" and a_ev.template_id == f"{PKG}:MockCash.Usdcx:UsdcxHolding"   # no packageName: raw
    assert T.same_template(a_ev.template_id, T.USDCX_HOLDING)


def test_template_constants_cover_section_b():
    assert len(T.TEMPLATES) == 40 and len(T.INTERFACES) == 4
    for name in ("UsdcxRules", "TcpiFeed", "OpsRules", "LabsMember", "OracleConfig", "WarehouseReceipt",
                 "PoolLedger", "TreasuryLedger", "LoanPosition", "TrancheHolding", "PoolIntent", "PoolSnapshot",
                 "ReserveAttestation", "LiquidationOpportunity", "StandingBid"):
        assert name in T.TEMPLATES
    assert T.tid("#petahour-labs-core", "Labs.Pool.Ledger", "PoolLedger") == "#petahour-labs-core:Labs.Pool.Ledger:PoolLedger"
    assert T.parse_tid(T.POOL_LEDGER) == ("#petahour-labs-core", "Labs.Pool.Ledger", "PoolLedger")
    assert T.normalize(f"{PKG}:MockCash.Usdcx:UsdcxRules", "petahour-labs-mockcash") == T.USDCX_RULES
    assert not T.same_template(T.USDCX_RULES, "#other-pkg:MockCash.Usdcx:UsdcxRules")
    with pytest.raises(ValueError):
        T.parse_tid("NoColons")


# --- codec round trips (d.3 table) --------------------------------------------------------------
UTC = timezone.utc
ROUND_TRIPS = [
    ("party", ALICE, V.PARTY, ALICE),
    ("text", "héllo", V.TEXT, "héllo"),
    ("cid", "00abc", V.CID, "00abc"),
    ("int", 42, V.INT, "42"),
    ("int-neg", -(2**63), V.INT, str(-(2**63))),
    ("decimal", Decimal("100"), V.DECIMAL, "100.0000000000"),
    ("numeric18", Decimal("0.000000000000000001"), V.Numeric(18), "0.000000000000000001"),
    ("numeric0", Decimal("12397906"), V.Numeric(0), "12397906"),
    ("numeric0-max", Decimal(10**38 - 1), V.Numeric(0), "9" * 38),
    ("numeric18-wide", Decimal("12345678901234567890.123456789012345678"), V.Numeric(18),
     "12345678901234567890.123456789012345678"),
    ("bool", True, V.BOOL, True),
    ("time", datetime(2027, 1, 4, tzinfo=UTC), V.TIME, "2027-01-04T00:00:00Z"),
    ("time-us", datetime(2027, 1, 4, 0, 0, 1, 5, tzinfo=UTC), V.TIME, "2027-01-04T00:00:01.000005Z"),
    ("reltime", timedelta(seconds=172800), V.RELTIME, {"microseconds": "172800000000"}),
    ("opt-none", None, V.Opt(V.INT), None),
    ("opt-some", 7, V.Opt(V.INT), "7"),
    ("nested-none", None, V.Opt(V.Opt(V.INT)), None),
    ("nested-some-none", V.Some(None), V.Opt(V.Opt(V.INT)), []),
    ("nested-some-some", V.Some(7), V.Opt(V.Opt(V.INT)), ["7"]),
    ("triple", V.Some(V.Some(None)), V.Opt(V.Opt(V.Opt(V.INT))), [[]]),
    ("list", [1, 2], V.ListT(V.INT), ["1", "2"]),
    ("record", {"owner": ALICE, "amount": Decimal("1.5")}, V.Record({"owner": V.PARTY, "amount": V.DECIMAL}),
     {"owner": ALICE, "amount": "1.5000000000"}),
    ("variant", V.Variant("ItemBidFill", {"seizeHours": Decimal("2")}),
     V.VariantT({"ItemBidFill": V.Record({"seizeHours": V.Numeric(18)}), "ItemNone": V.UNIT_T}),
     {"tag": "ItemBidFill", "value": {"seizeHours": "2.000000000000000000"}}),
    ("variant-unit", V.Variant("ItemNone"), V.VariantT({"ItemNone": V.UNIT_T}), {"tag": "ItemNone", "value": {}}),
    ("enum", "Hardened", V.EnumT(("Parity", "Hardened")), "Hardened"),
    ("textmap", {"requested": 81}, V.TextMapT(V.INT), {"requested": "81"}),
    ("map", V.DamlMap(((ALICE, 1), (BOB, 2))), V.MapT(V.PARTY, V.INT), [[ALICE, "1"], [BOB, "2"]]),
    ("set", V.DamlSet((ALICE, BOB)), V.SetT(V.PARTY), {"map": [[ALICE, {}], [BOB, {}]]}),
    ("unit", V.UNIT, V.UNIT_T, {}),
    ("tuple", ("00a", "00b"), V.TupleT((V.CID, V.CID)), {"_1": "00a", "_2": "00b"}),
]


@pytest.mark.parametrize("name,py,ty,js", ROUND_TRIPS, ids=[r[0] for r in ROUND_TRIPS])
def test_codec_round_trip(name, py, ty, js):
    assert V.encode(py, ty) == js
    assert json.loads(json.dumps(js)) == js                       # JSON-serialisable as is
    back = V.decode(js, ty)
    assert back == py if not isinstance(py, Decimal) else back == py


def test_untyped_encode_matches_table():
    assert V.encode({"a": 1, "b": Decimal("1E+3"), "c": None, "d": True, "e": [Decimal("-0.0")],
                     "f": ("x", 2), "g": datetime(2027, 1, 4, 0, 0, 0, 120000, tzinfo=UTC),
                     "h": V.Variant("Parity"), "i": V.Some(None), "j": V.UNIT}) == {
        "a": "1", "b": "1000", "c": None, "d": True, "e": ["0.0"], "f": {"_1": "x", "_2": "2"},
        "g": "2027-01-04T00:00:00.120000Z", "h": {"tag": "Parity", "value": {}}, "i": [], "j": {}}


def test_codec_refusals():
    with pytest.raises(V.CodecError):
        V.encode(1.5)                                     # floats are never Daml numbers
    with pytest.raises(V.CodecError):
        V.encode(Decimal("0.0000001"), V.Numeric(6))      # off-grid: Daml never rounds silently
    with pytest.raises(V.CodecError):
        V.encode(2**63)                                   # Int is 64-bit
    with pytest.raises(V.CodecError):
        V.encode({"owner": ALICE}, V.Record({"owner": V.PARTY, "amount": V.DECIMAL}))
    with pytest.raises(V.CodecError):
        V.decode([1, 2], V.Opt(V.Opt(V.INT)))
    with pytest.raises(V.CodecError):
        V.parse_time("2027-01-04 00:00:00")


def test_time_parsing_variants():
    assert V.parse_time("2027-01-04T01:00:00+01:00") == datetime(2027, 1, 4, tzinfo=UTC)
    assert V.parse_time("2026-12-08T01:23:49.203474Z").microsecond == 203474
    assert V.time_text(datetime(2027, 1, 4)) == "2027-01-04T00:00:00Z"        # naive = UTC
    assert V.numeric_equal("100.0000000000", 100)
    assert V.tuple2({"_1": "a", "_2": "b"}) == ("a", "b")
