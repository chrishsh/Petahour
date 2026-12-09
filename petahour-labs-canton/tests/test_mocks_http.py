"""HTTP facade of the mocks (BUILD_SPEC d.5, f: test_mocks_http).

Every endpoint answers JSON; the market-data endpoint needs ``X-API-Key`` (401 otherwise); the
server binds 127.0.0.1 only. Signed artefacts fetched over HTTP verify with ``crypto/`` alone.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request

import pytest

from petahour_canton.config import DAY, START
from petahour_canton.crypto import canonical as C
from petahour_canton.mocks.http_server import MockServer
from petahour_canton.mocks.pod_nras import measurement_hash, verify_eat
from petahour_canton.mocks.silicon_data import API_KEY

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))      # never via a proxy


def call(server, method, path, body=None, headers=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    h = {"Content-Type": "application/json"} if data is not None else {}
    h.update(headers or {})
    req = urllib.request.Request(server.url + path, data=data, method=method, headers=h)
    try:
        with _OPENER.open(req, timeout=5) as resp:
            return resp.status, resp.headers.get("Content-Type"), json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Content-Type"), json.loads(e.read())


@pytest.fixture
def server():
    with MockServer() as s:
        yield s


def test_binds_loopback_only(server):
    host, port = server.address
    assert host == "127.0.0.1" and port > 0 and server.url == f"http://127.0.0.1:{port}"
    with pytest.raises(ValueError):
        MockServer(host="0.0.0.0")
    s = MockServer().start()
    s.stop()
    s.stop()                                                                     # idempotent


def test_silicon_data_needs_api_key(server):
    status, ctype, body = call(server, "GET", "/silicon-data/v1/prices?ticker=SDB200RT")
    assert status == 401 and ctype == "application/json" and body["error"] == "unauthorized"
    status, _, body = call(server, "GET", "/silicon-data/v1/prices?ticker=SDB200RT", headers={"X-API-Key": "nope"})
    assert status == 401
    status, ctype, body = call(server, "GET", "/silicon-data/v1/prices?ticker=SDB200RT", headers={"X-API-Key": API_KEY})
    assert status == 200 and ctype == "application/json"
    assert body["price"] == "6.4400" and body["simulated"] is True and "ASSUMED" in body["schema"]
    assert call(server, "GET", "/silicon-data/v1/prices?ticker=XX", headers={"X-API-Key": API_KEY})[0] == 404
    assert call(server, "GET", "/silicon-data/v1/prices", headers={"X-API-Key": API_KEY})[0] == 400


def test_tcpi_trades_and_latest_round(server):
    assert call(server, "GET", "/tcpi/v1/rounds/latest")[0] == 404
    status, _, body = call(server, "POST", "/tcpi/v1/trades", {
        "day": 1, "asOf": START + 60, "trades": [["t-0001", 300.0, 3.7], ["t-0002", 252.0, 3.6]]})
    assert status == 200 and body["accepted"] == 2 and body["trailingVolume"] == "552.0"
    rnd = body["round"]
    assert rnd["answer"] == "3.65434783" and rnd["basis"] == "VWAP" and rnd["volumeGpuHours"] == 552
    assert rnd["inputsHash"] == "9263f94b88e4bd0224e7f9d0ff8fab7092c91a305e355e546c70e3dfd13db31e"
    fed = server.desk.federation
    assert rnd["message"] == C.tcpi_message(rnd, C.keyset_hash(fed.keyset))
    assert C.quorum_ok(rnd["message"], [tuple(s) for s in rnd["sigs"]], fed.keyset)
    status, _, latest = call(server, "GET", "/tcpi/v1/rounds/latest")
    assert status == 200 and latest == rnd
    # record trades without closing, then a refused close: 422 with the ledger's error id
    status, _, body = call(server, "POST", "/tcpi/v1/trades", {"day": 2, "close": False,
                                                              "trades": [["t-0003", 600, 9.0]]})
    assert status == 200 and "round" not in body
    status, _, body = call(server, "POST", "/tcpi/v1/trades", {"day": 2, "asOf": START + DAY, "trades": []})
    assert status == 422 and body["error"] == "labs/DeviationTooLarge" and int(body["meta"]["bps"]) > 2_500
    status, _, body = call(server, "POST", "/tcpi/v1/trades", {"day": 1, "trades": [["t-0001", 1, 3.7]]})
    assert status == 400                                                         # duplicate trade id


def test_nras_attest_and_jwks(server):
    evidence = {"passportId": "pp-0001", "measurement": measurement_hash("B200"), "nonce": "ab" * 32,
                "iat": START}
    status, _, body = call(server, "POST", "/nras/v1/attest", evidence)
    assert status == 200 and body["kid"] == "mock-nras-es384-1" and body["alg"] == "ES384"
    status, _, jwks = call(server, "GET", "/nras/v1/jwks")
    claims = verify_eat(body["eat"], jwks, now=START)
    assert claims["nonce"] == "ab" * 32 and claims["passportId"] == "pp-0001"
    status, _, err = call(server, "POST", "/nras/v1/attest", dict(evidence, nonce="short"))
    assert status == 400 and err["error"] == "attestation_failed"


def test_kyc_screen_returns_no_name(server):
    status, _, body = call(server, "POST", "/kyc/v1/screen", {"name": "Formosa GPU Co", "party": "tw::1220",
                                                             "country": "TW", "investorClass": "institutional"})
    assert status == 200 and body["decision"] == "Clear" and body["flags"] == ["LEGAL-REVIEW:TW-VASA"]
    assert len(body["caseRef"]) == 16 and "Formosa" not in json.dumps(body)
    status, _, body = call(server, "POST", "/kyc/v1/screen", {"name": "X", "party": "ru::1220", "country": "RU"})
    assert status == 200 and body["decision"] == "Deny"
    assert call(server, "POST", "/kyc/v1/screen", {"name": "X", "party": "p", "country": "Russia"})[0] == 400


def test_warehouse_bailment(server):
    status, _, body = call(server, "POST", "/warehouse/v1/bailments", {
        "passportId": "pp-0001", "host": "host1::1220", "gpuHours": 720, "expiry": START + 30 * DAY})
    assert status == 200 and body["location"] == "TPE-DC1" and len(body["bailmentHash"]) == 64
    assert call(server, "POST", "/warehouse/v1/bailments", {"passportId": "pp", "host": "h", "gpuHours": 0,
                                                            "expiry": START + DAY})[0] == 400


def test_json_only_and_routing(server):
    status, ctype, body = call(server, "POST", "/kyc/v1/screen", raw=b"name=x", headers={"Content-Type": "text/plain"})
    assert status == 415 and ctype == "application/json"
    assert call(server, "POST", "/kyc/v1/screen", raw=b"{not json")[0] == 400
    assert call(server, "POST", "/kyc/v1/screen", raw=b"[1, 2]")[0] == 400
    assert call(server, "GET", "/nope")[0] == 404
    assert call(server, "GET", "/kyc/v1/screen")[0] == 405
    assert call(server, "POST", "/tcpi/v1/rounds/latest", {})[0] == 405
