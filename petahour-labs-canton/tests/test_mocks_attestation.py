"""Proof-of-Device mock (BUILD_SPEC d.5, f: test_mocks_attestation).

ES384 EAT verifies; a tampered claim, signature, alg, kid or validity fails; the nonce is 64 hex
characters bound to the TEE key, issuedAt and 32 random bytes; the federation's 2-of-3 signatures
verify against ``crypto/`` on the canonical attestation message; a replayed ``issuedAt`` is refused
locally and again by the simulated ledger (``labs/AttestationReplay``).
"""

from __future__ import annotations

import json

import pytest

from petahour_canton.config import DAY, START
from petahour_canton.crypto import canonical as C
from petahour_canton.crypto import secp as S
from petahour_canton.crypto import vectors as V
from petahour_canton.crypto.keccak import keccak256
from petahour_canton.errors import LabsError
from petahour_canton.ledger import templates as T
from petahour_canton.ledger.api import Submission
from petahour_canton.mocks.pod_nras import (ALG, KID, NONCE_RE, AttestationError, AttestationRecord,
                                            AttestationService, MockNras, TeeHost, b64url, b64url_decode,
                                            decode_jws, measurement_hash, tee_nonce, verify_eat)
from petahour_canton.sim.canton import CantonSim

NONCE = "ab" * 32


def _evidence(**over):
    return {"passportId": "pp-0001", "measurement": measurement_hash("B200"), "nonce": NONCE, **over}


def _resign_payload(token: str, claims: dict) -> str:
    h, _, s = token.split(".")
    return h + "." + b64url(json.dumps(claims, sort_keys=True, separators=(",", ":")).encode()) + "." + s


def test_es384_eat_verifies():
    nras = MockNras()
    token = nras.attest(_evidence(), now=START)
    header, claims, _, sig = decode_jws(token)
    assert header == {"alg": ALG, "kid": KID, "typ": "JWT"} and KID == "mock-nras-es384-1"
    assert set(claims) == {"passportId", "measurement", "nonce", "iat", "exp"}
    assert claims["iat"] == START and claims["exp"] == START + 3_600 and len(sig) == 96
    assert verify_eat(token, nras.jwks(), now=START) == claims
    assert verify_eat(token, nras.jwks(), now=START + 3_599) == claims
    # the key is derived from the seed: a second instance publishes the same JWKS (demo only)
    assert MockNras().jwks() == nras.jwks() and MockNras(seed=1).jwks() != nras.jwks()
    jwk = nras.jwks()["keys"][0]
    assert (jwk["crv"], jwk["alg"], len(b64url_decode(jwk["x"]))) == ("P-384", "ES384", 48)


def test_tampered_or_invalid_eat_fails():
    nras = MockNras()
    token = nras.attest(_evidence(), now=START)
    _, claims, _, _ = decode_jws(token)
    for field, value in (("measurement", "00" * 32), ("nonce", "cd" * 32), ("passportId", "pp-9999"),
                         ("exp", START + 10 * DAY)):
        with pytest.raises(AttestationError, match="signature"):
            verify_eat(_resign_payload(token, dict(claims, **{field: value})), nras.jwks(), now=START)
    h, p, s = token.split(".")
    flipped = b64url(bytes([b64url_decode(s)[0] ^ 1]) + b64url_decode(s)[1:])
    with pytest.raises(AttestationError):
        verify_eat(f"{h}.{p}.{flipped}", nras.jwks())
    none_alg = b64url(json.dumps({"alg": "none", "kid": KID}).encode())
    with pytest.raises(AttestationError, match="alg"):
        verify_eat(f"{none_alg}.{p}.{s}", nras.jwks())
    other_kid = b64url(json.dumps({"alg": ALG, "kid": "someone-else"}).encode())
    with pytest.raises(AttestationError, match="kid"):
        verify_eat(f"{other_kid}.{p}.{s}", nras.jwks())
    with pytest.raises(AttestationError, match="kid"):                           # wrong NRAS key set
        verify_eat(token, {"keys": []})
    with pytest.raises(AttestationError):                                         # another NRAS key, same kid
        verify_eat(token, MockNras(seed=7).jwks())
    with pytest.raises(AttestationError, match="valid"):
        verify_eat(token, nras.jwks(), now=START + 3_600)                         # expired
    with pytest.raises(AttestationError, match="valid"):
        verify_eat(token, nras.jwks(), now=START - 1)                             # not yet issued
    with pytest.raises(AttestationError, match="compact"):
        verify_eat("a.b", nras.jwks())
    with pytest.raises(AttestationError, match="nonce"):
        nras.attest(_evidence(nonce="0xABC"), now=START)


def test_nonce_format_and_tee_binding():
    svc = AttestationService()
    host = TeeHost("pp-0001")
    rec = svc.attest(host, START)
    nonce = rec.fields["nonce"]
    assert NONCE_RE.match(nonce) and len(nonce) == 64
    raw = bytes.fromhex(host.tee_key_hex) + (START * 1_000_000).to_bytes(8, "big") + bytes.fromhex(rec.random_hex)
    assert nonce == keccak256(raw) == tee_nonce(host.tee_key_hex, START * 1_000_000, bytes.fromhex(rec.random_hex))
    assert len(bytes.fromhex(rec.random_hex)) == 32
    assert AttestationService.nonce_binds(rec, host.tee_key_hex)
    assert not AttestationService.nonce_binds(rec, TeeHost("pp-0002").tee_key_hex)    # another device
    later = svc.attest(host, START + 1)
    assert later.fields["nonce"] != nonce and later.random_hex != rec.random_hex
    _, claims, _, _ = decode_jws(rec.token)
    assert claims["nonce"] == nonce and rec.fields["eatHash"] == keccak256(rec.token.encode("ascii"))
    with pytest.raises(ValueError):
        tee_nonce(host.tee_key_hex, 1, b"short")


def test_expected_measurement_is_enforced():
    svc = AttestationService()
    with pytest.raises(AttestationError, match="measurement"):
        svc.attest(TeeHost("pp-bad", compromised=True), START)
    assert "pp-bad" not in svc.last_issued_us                                     # nothing was recorded
    strict = AttestationService(expected={"B200": "11" * 32})
    with pytest.raises(AttestationError, match="measurement"):
        strict.attest(TeeHost("pp-0001"), START)


def test_attestation_signatures_verify_against_crypto():
    svc = AttestationService()
    rec = svc.attest(TeeHost("pp-0001"), START)
    ks = svc.federation.keyset
    assert ks.keyset_id == "attest-fed-v1" and ks.keys == V.ATTEST_KEYSET.keys and ks.threshold == 2
    msg = C.attestation_message(rec.fields, C.keyset_hash(ks))
    assert rec.message == msg and msg.startswith("PETAHOUR-ATTEST-V1|petahour-poc|pp-0001|meas=")
    assert f"|issuedAt={START * 1_000_000}|validUntil={(START + 30 * DAY) * 1_000_000}|" in msg
    assert rec.fields["measurementHash"] == V.ATTEST_FIELDS["measurementHash"]    # golden B200 measurement
    assert C.quorum_ok(msg, list(rec.sigs), ks)
    assert [i for i, _ in rec.sigs] == [0, 2]
    for i, der in rec.sigs:
        assert S.verify(der, msg, ks.keys[i]) and S.is_low_s(der)
    assert not C.quorum_ok(msg, list(rec.sigs)[:1], ks)
    tampered = dict(rec.fields, validUntilMicros=rec.fields["validUntilMicros"] + 1)
    assert not svc.federation.verify_attestation(tampered, rec.sigs)


def test_federation_reproduces_attestation_vectors(vectors_dir):
    """Same keys, same canonical text, RFC 6979: the mock's signatures are the c.3 vectors that the
    Daml tests (Test.Vectors, E1) verify with ``DA.Crypto.Text.secp256k1``."""
    from petahour_canton.mocks.tcpi_federation import Federation

    data = json.loads((vectors_dir / "attestation_vectors.json").read_text())
    fed = Federation.for_attestation()
    assert data["keyset"]["keys"] == list(fed.keyset.keys) and data["keysetHash"] == fed.keyset_hash
    ok = [c for c in data["cases"] if c["expect"] == "ok"]
    assert len(ok) == 4
    for case in ok:
        assert fed.attestation_message(case["fields"]) == case["message"]
        signers = [i for i, _ in case["sigs"]]
        assert [list(s) for s in fed.sign_attestation(case["fields"], signers)] == case["sigs"]


def test_replay_refused_locally():
    svc = AttestationService()
    host = TeeHost("pp-0001")
    svc.attest(host, START + 10)
    for t in (START + 10, START + 9):
        with pytest.raises(LabsError) as ex:
            svc.attest(host, t)
        assert ex.value.error_id == "labs/AttestationReplay"
    svc.attest(TeeHost("pp-0002"), START + 10)                                    # per passport
    svc.attest(host, START + 11)


@pytest.fixture
def registry_world():
    sim = CantonSim("poc")
    registry = sim.allocate_party("petahour-registry-mocktest")
    labs = sim.allocate_party("labs-ops-mocktest")
    host_party = sim.allocate_party("host1-mocktest")
    svc = AttestationService()
    host = TeeHost("pp-0001")
    tx = sim.submit(Submission(act_as=[registry], commands=[
        svc.passport_create_command(registry, [labs], host_party, host),
        svc.state_create_command(registry, [labs], host.passport_id)]))
    return {"sim": sim, "registry": registry, "labs": labs, "svc": svc, "host": host,
            "passport": tx.created_cid(T.COMPUTE_PASSPORT), "state": tx.created_cid(T.ATTESTATION_STATE)}


def test_record_on_ledger_and_replay_refused(registry_world):
    w = registry_world
    sim, svc, host = w["sim"], w["svc"], w["host"]
    sim.clock.advance(60)
    rec = svc.attest(host, sim.clock.now)
    state, pod, _ = svc.submit(sim, w["registry"], w["state"], rec)
    seen = [e for e in sim.active_contracts([w["labs"]], [T.POD_ATTESTATION]) if e.contract_id == pod]
    assert seen and seen[0].args["nonce"] == rec.fields["nonce"]
    passport = sim.active_contracts([w["labs"]], [T.COMPUTE_PASSPORT])[0]
    assert passport.args["teeKeyHex"] == host.tee_key_hex
    # a second service (no local memory) re-attests with the same issuedAt: the ledger refuses
    replay = AttestationService().attest(host, sim.clock.now)
    with pytest.raises(LabsError) as ex:
        svc.submit(sim, w["registry"], state, replay)
    assert ex.value.error_id == "labs/AttestationReplay"
    sim.clock.advance(60)
    ok = svc.attest(host, sim.clock.now, signers=(1, 2))                          # any two of three
    state2, _, _ = svc.submit(sim, w["registry"], state, ok)
    sim.clock.advance(60)
    weak = svc.attest(host, sim.clock.now)
    one_sig = AttestationRecord(weak.fields, weak.sigs[:1], weak.message, weak.token, weak.random_hex)
    with pytest.raises(LabsError) as ex:
        svc.submit(sim, w["registry"], state2, one_sig)
    assert ex.value.error_id == "labs/QuorumNotMet"
