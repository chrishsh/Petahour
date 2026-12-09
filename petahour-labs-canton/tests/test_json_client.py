"""``JsonLedgerClient`` against a local ``http.server`` mock of the JSON Ledger API v2.

The mock answers with bodies shaped like the real sandbox's (captured during the stage build)
and lets each test script error statuses. It covers what the golden-body tests cannot: real
HTTP, the error mapping (400/401/403/404/409/429/503 to ``LabsError`` / ``TransportError``),
the b.4 retry policy, idempotent party/user creation, and response parsing.
Everything binds to 127.0.0.1 on an ephemeral port; nothing leaves the machine.
"""

from __future__ import annotations

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import pytest

from petahour_canton.errors import LabsError, TransportError
from petahour_canton.ledger import templates as T
from petahour_canton.ledger.api import CreateCommand, ExerciseCommand, Submission
from petahour_canton.ledger.json_api import JsonLedgerClient

S1 = "synchronizer-1::1220aa"
S2 = "synchronizer-2::1220bb"
ADMIN = "phl-admin::1220cc"
PKG = "9005ec0910d73469dc8a041e64b2fa44d61a67664764533a9e5abff82d48c227"
SUBMIT = "/v2/commands/submit-and-wait-for-transaction"
REASSIGN = "/v2/commands/submit-and-wait-for-reassignment"


class MockLedger:
    """Scripted JSON Ledger API: per (method, path) a queue of answers; the last one repeats."""

    def __init__(self):
        self.answers = {}
        self.requests = []
        self.script("GET", "/livez", (200, "ok"))
        self.script("GET", "/v2/state/connected-synchronizers", (200, {"connectedSynchronizers": [
            {"synchronizerAlias": "synchronizer-1", "synchronizerId": S1},
            {"synchronizerAlias": "synchronizer-2", "synchronizerId": S2}]}))

    def script(self, method, path, *answers):
        self.answers[(method, path)] = list(answers)

    def answer(self, method, path):
        queue = self.answers.get((method, path))
        if not queue:
            return 404, {"code": "NOT_FOUND", "cause": f"no route {method} {path}", "context": {}}
        return queue.pop(0) if len(queue) > 1 else queue[0]

    def calls(self, path):
        return [r for r in self.requests if r["path"] == path]


def _handler(ledger: MockLedger):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):          # keep pytest output clean
            pass

        def _serve(self, method):
            url = urlparse(self.path)
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n) if n else b""
            body = None
            if raw and self.headers.get("Content-Type") == "application/json":
                body = json.loads(raw)
            ledger.requests.append({"method": method, "path": url.path, "query": parse_qs(url.query),
                                    "headers": dict(self.headers), "body": body, "raw": raw})
            status, payload = ledger.answer(method, url.path)
            if callable(payload):
                payload = payload(ledger.requests[-1])
            data = payload.encode() if isinstance(payload, str) else json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "text/plain" if isinstance(payload, str) else "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            self._serve("GET")

        def do_POST(self):
            self._serve("POST")

    return Handler


@pytest.fixture
def mock():
    ledger = MockLedger()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(ledger))
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    ledger.url = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        yield ledger
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def sleeps():
    return []


@pytest.fixture
def client(mock, sleeps):
    return JsonLedgerClient(mock.url, timeout=5, sleep=sleeps.append)


def canton_error(code, cause="", context=None, category=8):
    return {"code": code, "cause": cause, "correlationId": None, "traceId": "t", "context": context or {},
            "resources": [], "errorCategory": category, "grpcCodeValue": 3, "retryInfo": None, "definiteAnswer": None}


SUB = Submission(act_as=[ADMIN], commands=[ExerciseCommand(T.USDCX_RULES, "001f", "UsdcxRules_Mint",
                                                           {"owner": ADMIN, "amount": "0.0", "preapprovalCid": "0007"})])


# --- business errors ----------------------------------------------------------------------------
def test_daml_failure_becomes_labs_error(mock, client, sleeps):
    mock.script("POST", SUBMIT, (400, canton_error(
        "DAML_FAILURE", "Interpretation error: Error: User failure: labs/ZeroAmount (error category 8): ZeroAmount",
        {"participant": "'sandbox'", "error_id": "labs/ZeroAmount", "amount": "0.0",
         "exercise_trace": "    in choice 9005ec09:MockCash.Usdcx:UsdcxRules:UsdcxRules_Mint on contract 001f (#0)\n",
         "category": "8", "tid": "t", "definite_answer": "false", "commands": "{readAs: []}"})))
    with pytest.raises(LabsError) as ei:
        client.submit(SUB)
    err = ei.value
    assert err.error_id == "labs/ZeroAmount" and err.meta == {"amount": "0.0"}
    assert err.category == "invalidArgument" and err.http_status == 400 and err.canton_code == "DAML_FAILURE"
    assert len(mock.calls(SUBMIT)) == 1 and sleeps == []          # business errors are never retried


def test_labs_id_found_by_regex_anywhere_in_body(mock, client):
    mock.script("POST", SUBMIT, (409, canton_error("ABORTED", "batch rejected: labs/SeqMismatch at item 3",
                                                   {"expected": "'7'", "participant": "'sandbox'"})))
    with pytest.raises(LabsError) as ei:
        client.submit(SUB)
    assert ei.value.error_id == "labs/SeqMismatch" and ei.value.meta == {"expected": "7"}


# --- transport errors and the b.4 retry policy ---------------------------------------------------
CASES = [
    # status, body, code, action, attempts
    (400, "Invalid value for: body (expected \" got 'nope')", "INVALID_ARGUMENT", "fail", 1),
    (401, "", "UNAUTHENTICATED", "fail", 1),
    (403, canton_error("PERMISSION_DENIED", "missing CanActAs"), "PERMISSION_DENIED", "fail", 1),
    (404, canton_error("CONTRACT_NOT_FOUND", "contract 00ab not found", category=11), "CONTRACT_NOT_FOUND",
     "refresh_bisect", 1),
    (404, "", "NOT_FOUND", "fail", 1),
    (409, canton_error("DUPLICATE_COMMAND", "command already submitted", category=10), "DUPLICATE_COMMAND",
     "read_seq", 1),
    (409, canton_error("LOCAL_VERDICT_LOCKED_CONTRACTS", "locked", category=9), "LOCAL_VERDICT_LOCKED_CONTRACTS",
     "backoff", 8),
    (429, "", "HTTP_429", "backoff", 8),
    (429, canton_error("PARTICIPANT_BACKPRESSURE", "too many requests", category=2), "PARTICIPANT_BACKPRESSURE",
     "backoff", 8),
    (503, "", "HTTP_503", "backoff", 8),
    (503, canton_error("SEQUENCER_OVERLOADED", "overloaded", category=2), "SEQUENCER_OVERLOADED", "backoff", 8),
    (400, canton_error("INVALID_LEDGER_TIME", "ledger time out of bounds"), "INVALID_LEDGER_TIME", "restamp", 1),
]


@pytest.mark.parametrize("status,body,code,action,attempts", CASES,
                         ids=[f"{c[0]}-{c[2]}" for c in CASES])
def test_transport_error_mapping_and_retries(mock, client, sleeps, status, body, code, action, attempts):
    mock.script("POST", SUBMIT, (status, body))
    with pytest.raises(TransportError) as ei:
        client.submit(SUB)
    err = ei.value
    assert (err.code, err.http_status, err.action.action) == (code, status, action)
    assert len(mock.calls(SUBMIT)) == attempts
    assert len(sleeps) == attempts - 1
    ceilings = [0.25, 0.5, 1, 2, 4, 8, 8][:attempts - 1]               # 250 ms x 2^n, capped at 8 s
    assert all(0 <= s <= c for s, c in zip(sleeps, ceilings))
    # the same command id is resent on every attempt: Canton deduplicates, so a retry cannot double-commit
    assert len({r["body"]["commands"]["commandId"] for r in mock.calls(SUBMIT)}) == 1


def test_retry_then_success(mock, client, sleeps):
    tx = {"transaction": {"updateId": "u1", "offset": 5, "synchronizerId": S1, "events": []}}
    mock.script("POST", SUBMIT, (503, ""), (429, ""), (200, tx))
    assert client.submit(SUB).offset == 5
    assert len(sleeps) == 2 and client.stats["retries"] == 2


def test_max_tries_and_retry_switch(mock, sleeps):
    mock.script("GET", "/v2/version", (429, ""))
    with pytest.raises(TransportError):
        JsonLedgerClient(mock.url, max_tries=3, sleep=sleeps.append).version()
    assert len(mock.calls("/v2/version")) == 3
    with pytest.raises(TransportError):
        JsonLedgerClient(mock.url, retry=False, sleep=sleeps.append).version()
    assert len(mock.calls("/v2/version")) == 4


def test_unreachable_participant():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]                 # closed again on exit: nothing listens there
    c = JsonLedgerClient(f"http://127.0.0.1:{port}", timeout=2, sleep=lambda _: None)
    assert c.livez() is False
    with pytest.raises(TransportError) as ei:
        c.version()
    assert ei.value.code == "UNAVAILABLE" and ei.value.http_status is None


# --- parties, users, packages -------------------------------------------------------------------
def test_allocate_party_treats_already_exists_as_success(mock, client):
    mock.script("POST", "/v2/parties",
                (200, {"partyDetails": {"party": ADMIN, "isLocal": True}}),
                (400, canton_error("INVALID_ARGUMENT", "The submitted request has invalid arguments: Party already "
                                   "exists: party phl-admin::1220cc... is already allocated on this node")))
    mock.script("GET", "/v2/parties", (200, {"partyDetails": [{"party": "phl-admin-x::1220ee"}, {"party": ADMIN}],
                                             "nextPageToken": ""}))
    assert client.allocate_party("phl-admin") == ADMIN
    assert [r["body"]["synchronizerId"] for r in mock.calls("/v2/parties") if r["method"] == "POST"] == [S1, S2]
    lookup = [r for r in mock.calls("/v2/parties") if r["method"] == "GET"]
    assert lookup[0]["query"] == {"filter-party": ["phl-admin"]}


def test_allocate_party_other_errors_propagate(mock, client):
    mock.script("POST", "/v2/parties", (403, canton_error("PERMISSION_DENIED", "no admin right")))
    with pytest.raises(TransportError) as ei:
        client.allocate_party("phl-x", S1)
    assert ei.value.code == "PERMISSION_DENIED"


def test_create_user_existing_user_gets_rights_granted(mock, client):
    mock.script("POST", "/v2/users", (409, canton_error("USER_ALREADY_EXISTS", 'user "u1" already exists', category=10)))
    mock.script("POST", "/v2/users/u1/rights", (200, {"newlyGrantedRights": []}))
    client.create_user("u1", ADMIN, [ADMIN], [])
    grant = mock.calls("/v2/users/u1/rights")[0]["body"]
    assert grant == {"userId": "u1", "rights": [{"kind": {"CanActAs": {"value": {"party": ADMIN}}}}],
                     "identityProviderId": ""}


def test_upload_dar_errors_are_transport_errors(mock, client, tmp_path):
    dar = tmp_path / "broken.dar"
    dar.write_bytes(b"notadar")
    mock.script("POST", "/v2/dars", (400, canton_error("INVALID_DAR", "Dar file is corrupt")))
    with pytest.raises(TransportError) as ei:
        client.upload_dar(str(dar), S1)
    assert ei.value.code == "INVALID_DAR"
    req = mock.calls("/v2/dars")[0]
    assert req["query"] == {"vetAllPackages": ["true"], "synchronizerId": [S1]} and req["raw"] == b"notadar"


def test_synchronizers_fallback(mock, sleeps):
    mock.script("GET", "/v2/state/connected-synchronizers", (404, ""))
    assert JsonLedgerClient(mock.url, synchronizer_ids=[S2, S1]).synchronizers() == [S1, S2]
    with pytest.raises(TransportError):
        JsonLedgerClient(mock.url).synchronizers()


# --- parsing real-shaped answers ----------------------------------------------------------------
def _created(cid, entity, args, offset=39, node=3, blob=""):
    return {"CreatedEvent": {"offset": offset, "nodeId": node, "contractId": cid,
                             "templateId": f"{PKG}:MockCash.Usdcx:{entity}", "contractKey": None, "createArgument": args,
                             "createdEventBlob": blob, "interfaceViews": [], "witnessParties": [ADMIN],
                             "signatories": [ADMIN], "observers": [], "createdAt": "2027-01-04T00:00:00Z",
                             "packageName": "petahour-labs-mockcash", "acsDelta": True}}


def _exercised(cid, entity, choice, result, consuming=False, node=0):
    return {"ExercisedEvent": {"offset": 39, "nodeId": node, "contractId": cid,
                               "templateId": f"{PKG}:MockCash.Usdcx:{entity}", "interfaceId": None, "choice": choice,
                               "choiceArgument": {}, "actingParties": [ADMIN], "consuming": consuming,
                               "witnessParties": [ADMIN], "lastDescendantNodeId": 3, "exerciseResult": result,
                               "packageName": "petahour-labs-mockcash", "implementedInterfaces": [], "acsDelta": consuming}}


def test_submit_parses_ledger_effects(mock, client):
    holding = {"admin": ADMIN, "owner": ADMIN, "amount": "100.0000000000", "lock": None}
    tx = {"transaction": {"updateId": "1220ab", "commandId": "c", "workflowId": "", "offset": 39, "synchronizerId": S1,
                          "recordTime": "2027-01-04T00:00:00.1Z", "paidTrafficCost": 0, "events": [
                              _exercised("001f", "UsdcxRules", "UsdcxRules_Mint", "00d3"),
                              _exercised("0007", "UsdcxPreapproval", "UsdcxPreapproval_Receive", "00d3", node=2),
                              _created("00d3", "UsdcxHolding", holding)]}}
    mock.script("POST", SUBMIT, (200, tx))
    res = client.submit(SUB)
    assert res.update_id == "1220ab" and res.offset == 39 and res.synchronizer_id == S1
    assert res.exercise_result == "00d3"                       # the root exercise's result
    assert res.created_cid(T.USDCX_HOLDING) == "00d3" and res.archived_cids() == []
    assert [e.kind for e in res.events] == ["exercised", "exercised", "created"]
    assert all(e.synchronizer_id == S1 for e in res.events) and res.bytes_estimate > 0
    # a consuming exercise counts as an archive under the LEDGER_EFFECTS shape
    tx["transaction"]["events"] = [_exercised("00d3", "UsdcxHolding", "UsdcxHolding_Split",
                                              {"_1": "00e1", "_2": "00e2"}, consuming=True)]
    mock.script("POST", SUBMIT, (200, tx))
    res = client.submit(Submission(act_as=[ADMIN], commands=[CreateCommand(T.USDCX_RULES, {})]))
    assert res.archived_cids() == ["00d3"] and res.exercise_result == {"_1": "00e1", "_2": "00e2"}


def test_active_contracts_parsing(mock, client):
    entry = lambda cid, sid, counter: {"workflowId": "", "contractEntry": {"JsActiveContract": {
        "createdEvent": _created(cid, "UsdcxHolding", {"amount": "40.0000000000"}, blob="CgMyLjE=")["CreatedEvent"],
        "synchronizerId": sid, "reassignmentCounter": counter}}}
    mock.script("GET", "/v2/state/ledger-end", (200, {"offset": 41, "synchronizerTimes": []}))
    mock.script("POST", "/v2/state/active-contracts", (200, [
        entry("00e1", S1, 0), entry("00e2", S2, 1), entry("00e1", S1, 0),
        {"workflowId": "", "contractEntry": {"JsEmpty": {}}},
        {"workflowId": "", "contractEntry": {"JsIncompleteUnassigned": {"unassignedEvent": {}}}}]))
    acs = client.active_contracts([ADMIN], [T.USDCX_HOLDING])
    assert [(e.contract_id, e.synchronizer_id, e.reassignment_counter) for e in acs] == [("00e1", S1, 0), ("00e2", S2, 1)]
    assert all(e.template_id == T.USDCX_HOLDING and e.kind == "created" for e in acs)
    d = acs[1].disclosed()
    assert (d.contract_id, d.created_event_blob, d.synchronizer_id) == ("00e2", "CgMyLjE=", S2)
    assert mock.calls("/v2/state/active-contracts")[0]["body"]["activeAtOffset"] == 41


def test_reassign_flow_and_missing_events(mock, client):
    unassigned = {"reassignment": {"updateId": "u", "offset": 44, "paidTrafficCost": 3, "events": [
        {"JsUnassignedEvent": {"value": {"reassignmentId": "rid-9", "contractId": "001f", "source": S1, "target": S2,
                                         "reassignmentCounter": 1}}}]}}
    assigned = {"reassignment": {"updateId": "v", "offset": 47, "paidTrafficCost": 4, "events": [
        {"JsAssignmentEvent": {"source": S1, "target": S2, "reassignmentId": "rid-9", "reassignmentCounter": 1,
                               "createdEvent": {}}}]}}
    mock.script("POST", REASSIGN, (200, unassigned), (200, assigned))
    out = client.reassign("001f", S1, S2, ADMIN)
    assert (out["counter"], out["reassignmentId"], out["offset"], out["paidTrafficCost"]) == (1, "rid-9", 47, 7)
    bodies = [r["body"] for r in mock.calls(REASSIGN)]
    assert "UnassignCommand" in bodies[0]["reassignmentCommands"]["commands"][0]["command"]
    assert bodies[1]["reassignmentCommands"]["commands"][0]["command"]["AssignCommand"]["value"]["reassignmentId"] == "rid-9"
    mock.script("POST", REASSIGN, (200, {"reassignment": {"events": []}}))
    with pytest.raises(TransportError) as ei:
        client.reassign("001f", S1, S2, ADMIN)
    assert ei.value.code == "REASSIGNMENT_WITHOUT_EVENTS"


def test_livez_and_token(mock):
    c = JsonLedgerClient(mock.url, token="demo-only-token")
    assert c.livez() is True
    mock.script("GET", "/v2/version", (200, {"version": "3.7.5"}))
    assert c.version() == {"version": "3.7.5"}
    assert mock.calls("/v2/version")[0]["headers"]["Authorization"] == "Bearer demo-only-token"
