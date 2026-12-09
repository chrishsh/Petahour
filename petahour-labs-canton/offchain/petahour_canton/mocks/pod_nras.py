"""Proof-of-Device: a mock NVIDIA NRAS-style attestation service and the attestation pipeline.

What is modelled
----------------
A GPU host proves that its GPUs run genuine firmware in confidential-computing mode. In
production the GPU's evidence goes to NVIDIA's Remote Attestation Service (NRAS), which answers
with an **Entity Attestation Token** (EAT): a JWT signed with ES384 (ECDSA on P-384).

Canton/Daml concept
-------------------
Daml can verify secp256k1 signatures during interpretation, but **not** P-384 (verified fact:
ES384 checks must stay off-ledger, see research/verified.md). So the pipeline is split:

1. **Off-ledger** (this module): the :class:`AttestationService` builds a fresh nonce bound to the
   host's TEE key, gets an EAT from :class:`MockNras`, verifies the ES384 JWS and the expected
   firmware measurement, then has the federation 2-of-3 sign the canonical attestation message
   (BUILD_SPEC b.2) with secp256k1 keys Daml *can* check.
2. **On-ledger**: ``Attestation_Record`` on the passport's ``AttestationState`` re-checks the
   2-of-3 quorum, ``validUntil > issuedAt`` and that ``issuedAt`` is strictly later than the last
   one (``labs/AttestationReplay``), and creates a ``PodAttestation`` (ADR SC-06).

The nonce is ``keccak256(teeKey || issuedAtMicros || random32)``: the TEE key binds the token to
the device, ``issuedAt`` makes it monotonic per passport, and 32 random bytes make it unguessable.
The random part travels with the record so any verifier can recompute the binding.

All keys here are **demo only**: the NRAS P-384 key and the TEE keys are derived from public seeds.
"""

from __future__ import annotations

import base64
import hashlib
import json
import random
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Mapping, Optional, Sequence, Tuple, Union

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature, encode_dss_signature

from ..config import DAY, SEED
from ..crypto.canonical import micros
from ..crypto.keccak import keccak256
from ..crypto.secp import N as SECP256K1_N, Signer
from ..errors import LabsError
from ..ledger import templates as T
from ..ledger.api import CreateCommand, ExerciseCommand, Submission, TxResult
from ..ledger.values import time_text
from .tcpi_federation import DEFAULT_UNIVERSE, Federation

KID = "mock-nras-es384-1"
ALG = "ES384"
ISSUER = "https://mock-nras.petahour.local"   # descriptive only; never contacted
P384_N = int("ffffffffffffffffffffffffffffffffffffffffffffffffc7634d81f4372ddf581a0db248b0a77aecec196accc52973", 16)
NONCE_RE = re.compile(r"^[0-9a-f]{64}$")
DEMO_NOTE = "demo only: NRAS and TEE keys derived from public seeds"

TimeLike = Union[int, datetime]


class AttestationError(Exception):
    """An off-ledger verification failure (bad JWS, wrong measurement, nonce mismatch, expiry)."""


# --- base64url and JWS helpers --------------------------------------------------------------------

def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64url_decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _compact_json(obj: Mapping) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")


def measurement_hash(sku: str) -> str:
    """The golden firmware measurement of an SKU (demo value: sha256 of a fixed text).

    ``measurement_hash("B200")`` equals the ``measurementHash`` of the c.3 attestation vectors.
    """
    return hashlib.sha256(f"petahour-poc-measurement-{sku.lower()}".encode()).hexdigest()


def tee_nonce(tee_key_hex: str, issued_at_us: int, random32: bytes) -> str:
    """``keccak256(teeKey || issuedAtMicros (8 bytes, big-endian) || random32)`` as 64 hex chars."""
    if len(random32) != 32:
        raise ValueError("random part must be 32 bytes")
    return keccak256(bytes.fromhex(tee_key_hex) + int(issued_at_us).to_bytes(8, "big") + random32)


# --- the mock NRAS ---------------------------------------------------------------------------------

class MockNras:
    """Issues EATs as JWS compact tokens (ES384, ``kid = mock-nras-es384-1``).

    The P-384 private scalar is ``sha256("petahour-poc-nras-es384|<seed>") mod n`` (demo only),
    so the JWKS is reproducible. Claims are exactly ``{passportId, measurement, nonce, iat, exp}``.
    """

    def __init__(self, seed: int = SEED, ttl_seconds: int = 3_600):
        scalar = int(hashlib.sha256(f"petahour-poc-nras-es384|{seed}".encode()).hexdigest(), 16) % P384_N
        self._key = ec.derive_private_key(scalar, ec.SECP384R1())
        self.ttl = ttl_seconds
        self.issued = 0

    def public_key(self) -> ec.EllipticCurvePublicKey:
        return self._key.public_key()

    def jwks(self) -> dict:
        """The ``/.well-known/jwks.json`` document verifiers fetch the key from."""
        nums = self.public_key().public_numbers()
        return {"keys": [{"kty": "EC", "crv": "P-384", "kid": KID, "alg": ALG, "use": "sig",
                          "x": b64url(nums.x.to_bytes(48, "big")), "y": b64url(nums.y.to_bytes(48, "big"))}]}

    def _sign(self, signing_input: bytes) -> bytes:
        der = self._key.sign(signing_input, ec.ECDSA(hashes.SHA384(), deterministic_signing=True))
        r, s = decode_dss_signature(der)
        return r.to_bytes(48, "big") + s.to_bytes(48, "big")      # JOSE: raw r || s, 96 bytes

    def attest(self, evidence: Mapping[str, Any], now: int) -> str:
        """Sign an EAT over the device's ``evidence`` (``passportId``, ``measurement``, ``nonce``).

        The mock signs what the device reports; the *relying party* (``AttestationService``)
        compares the measurement with the expected golden value.
        """
        for k in ("passportId", "measurement", "nonce"):
            if not isinstance(evidence.get(k), str) or not evidence[k]:
                raise AttestationError(f"evidence field {k} missing")
        if not NONCE_RE.match(evidence["nonce"]):
            raise AttestationError("nonce must be 64 lowercase hex characters")
        header = {"alg": ALG, "kid": KID, "typ": "JWT"}
        claims = {"passportId": evidence["passportId"], "measurement": evidence["measurement"],
                  "nonce": evidence["nonce"], "iat": int(now), "exp": int(now) + self.ttl}
        signing_input = b64url(_compact_json(header)) + "." + b64url(_compact_json(claims))
        self.issued += 1
        return signing_input + "." + b64url(self._sign(signing_input.encode("ascii")))


def _key_from_jwks(jwks: Mapping, kid: str) -> ec.EllipticCurvePublicKey:
    for k in jwks.get("keys", []):
        if k.get("kid") == kid and k.get("kty") == "EC" and k.get("crv") == "P-384":
            x = int.from_bytes(b64url_decode(k["x"]), "big")
            y = int.from_bytes(b64url_decode(k["y"]), "big")
            return ec.EllipticCurvePublicNumbers(x, y, ec.SECP384R1()).public_key()
    raise AttestationError(f"unknown kid {kid}")


def decode_jws(token: str) -> Tuple[dict, dict, bytes, bytes]:
    """Split a compact JWS into ``(header, claims, signing_input, signature)`` without verifying."""
    parts = token.split(".")
    if len(parts) != 3:
        raise AttestationError("not a compact JWS")
    try:
        header = json.loads(b64url_decode(parts[0]))
        claims = json.loads(b64url_decode(parts[1]))
        sig = b64url_decode(parts[2])
    except (ValueError, json.JSONDecodeError) as e:
        raise AttestationError(f"malformed JWS: {e}") from e
    return header, claims, (parts[0] + "." + parts[1]).encode("ascii"), sig


def verify_eat(token: str, jwks: Mapping, now: Optional[int] = None) -> dict:
    """Verify an EAT: alg ES384, known kid, valid P-384 signature, and ``iat <= now < exp``.

    Returns the claims. Any failure raises :class:`AttestationError`.
    """
    header, claims, signing_input, sig = decode_jws(token)
    if header.get("alg") != ALG:
        raise AttestationError(f"alg {header.get('alg')} not accepted")
    key = _key_from_jwks(jwks, header.get("kid", ""))
    if len(sig) != 96:
        raise AttestationError("ES384 signature must be 96 bytes")
    der = encode_dss_signature(int.from_bytes(sig[:48], "big"), int.from_bytes(sig[48:], "big"))
    try:
        key.verify(der, signing_input, ec.ECDSA(hashes.SHA384()))
    except InvalidSignature as e:
        raise AttestationError("bad ES384 signature") from e
    if now is not None and not (int(claims.get("iat", 0)) <= now < int(claims.get("exp", 0))):
        raise AttestationError("token not valid at this time")
    return claims


# --- the GPU host with a TEE -----------------------------------------------------------------------

class TeeHost:
    """A simulated host whose TEE holds a secp256k1 key (demo key from the passport id).

    ``teeKeyHex`` (SPKI DER hex) is what the ``ComputePassport`` records. A ``compromised`` host
    reports a tampered firmware measurement.
    """

    def __init__(self, passport_id: str, sku: str = "B200", gpu_count: int = 8, *, compromised: bool = False):
        self.passport_id = passport_id
        self.sku = sku
        self.gpu_count = gpu_count
        self.compromised = compromised
        scalar = int(hashlib.sha256(f"petahour-poc-tee|{passport_id}".encode()).hexdigest(), 16) % SECP256K1_N
        self._key = Signer(0, scalar)

    @property
    def tee_key_hex(self) -> str:
        return self._key.spki_hex()

    @property
    def measurement(self) -> str:
        return hashlib.sha256(b"tampered-firmware").hexdigest() if self.compromised else measurement_hash(self.sku)

    def evidence(self, nonce: str) -> dict:
        """The device evidence: the TEE embeds the verifier's nonce next to its measurement."""
        return {"passportId": self.passport_id, "measurement": self.measurement, "nonce": nonce}


# --- the relying party: verify, then have the federation sign ----------------------------------------

@dataclass(frozen=True)
class AttestationRecord:
    """Everything ``Attestation_Record`` needs, plus the evidence trail kept off-ledger."""

    fields: Dict[str, Any]              # canonical-message fields (crypto.canonical.attestation_message)
    sigs: Tuple[Tuple[int, str], ...]
    message: str
    token: str = field(repr=False)
    random_hex: str = ""

    @property
    def passport_id(self) -> str:
        return self.fields["passportId"]

    def to_json(self) -> dict:
        return {**self.fields, "sigs": [[i, s] for i, s in self.sigs], "message": self.message,
                "eat": self.token, "random": self.random_hex}


def _time(us: int) -> str:
    return time_text(datetime.fromtimestamp(us // 1_000_000, tz=timezone.utc).replace(microsecond=us % 1_000_000))


class AttestationService:
    """Verifies EATs and produces 2-of-3 signed attestation records (BUILD_SPEC d.5).

    A replayed (not strictly later) ``issuedAt`` for a passport is refused here with the same id
    the ledger uses, ``labs/AttestationReplay``; the ledger refuses it again on its own.
    """

    def __init__(self, nras: Optional[MockNras] = None, federation: Optional[Federation] = None, *,
                 universe_id: str = DEFAULT_UNIVERSE, expected: Optional[Mapping[str, str]] = None,
                 validity_seconds: int = 30 * DAY, signers: Sequence[int] = (0, 2), seed: int = SEED):
        self.nras = nras or MockNras(seed)
        self.federation = federation or Federation.for_attestation()
        self.universe_id = universe_id
        self.expected = dict(expected or {})
        self.validity = validity_seconds
        self.signers = tuple(signers)
        self._rng = random.Random(f"attestation-random|{seed}")
        self.last_issued_us: Dict[str, int] = {}

    def expected_measurement(self, sku: str) -> str:
        return self.expected.get(sku, measurement_hash(sku))

    def attest(self, host: TeeHost, issued_at: TimeLike, *, signers: Optional[Sequence[int]] = None,
               validity_seconds: Optional[int] = None) -> AttestationRecord:
        """Run the full off-ledger pipeline for one host at ``issued_at`` (seconds or datetime)."""
        pid = host.passport_id
        issued_us = micros(issued_at)
        last = self.last_issued_us.get(pid)
        if last is not None and issued_us <= last:
            raise LabsError("labs/AttestationReplay", {"issuedAt": issued_us // 1_000_000})
        random32 = self._rng.randbytes(32)
        nonce = tee_nonce(host.tee_key_hex, issued_us, random32)
        token = self.nras.attest(host.evidence(nonce), now=issued_us // 1_000_000)
        claims = verify_eat(token, self.nras.jwks(), now=issued_us // 1_000_000)
        if claims.get("nonce") != nonce:
            raise AttestationError("EAT nonce does not match the TEE-bound nonce")
        if claims.get("passportId") != pid:
            raise AttestationError("EAT is for another passport")
        if claims.get("measurement") != self.expected_measurement(host.sku):
            raise AttestationError("firmware measurement does not match the expected value")
        valid = self.validity if validity_seconds is None else validity_seconds
        fields = {"universeId": self.universe_id, "passportId": pid, "measurementHash": claims["measurement"],
                  "eatHash": keccak256(token.encode("ascii")), "nonce": nonce,
                  "issuedAtMicros": issued_us, "validUntilMicros": issued_us + valid * 1_000_000}
        sigs = self.federation.sign_attestation(fields, signers or self.signers)
        self.last_issued_us[pid] = issued_us
        return AttestationRecord(fields, tuple(sigs), self.federation.attestation_message(fields), token,
                                 random32.hex())

    @staticmethod
    def nonce_binds(rec: AttestationRecord, tee_key_hex: str) -> bool:
        """Recompute the nonce from the TEE key, ``issuedAt`` and the random part."""
        return tee_nonce(tee_key_hex, rec.fields["issuedAtMicros"], bytes.fromhex(rec.random_hex)) == rec.fields["nonce"]

    # -- ledger commands (the sister entity's contracts, BUILD_SPEC b.2) ----------------------------
    def passport_create_command(self, registry: str, readers: Sequence[str], host_party: str,
                                host: TeeHost) -> CreateCommand:
        return CreateCommand(T.COMPUTE_PASSPORT, {"registry": registry, "readers": list(readers),
                                                  "passportId": host.passport_id, "host": host_party,
                                                  "sku": host.sku, "gpuCount": host.gpu_count,
                                                  "suspended": False, "teeKeyHex": host.tee_key_hex})

    def state_create_command(self, registry: str, readers: Sequence[str], passport_id: str) -> CreateCommand:
        """The per-passport ``AttestationState`` (the allocator of monotonic ``issuedAt``)."""
        return CreateCommand(T.ATTESTATION_STATE, {"registry": registry, "readers": list(readers),
                                                   "passportId": passport_id, "lastIssuedAt": None,
                                                   "keyset": self.federation.keyset.to_json(),
                                                   "universeId": self.universe_id})

    @staticmethod
    def record_command(state_cid: str, rec: AttestationRecord) -> ExerciseCommand:
        f = rec.fields
        return ExerciseCommand(T.ATTESTATION_STATE, state_cid, "Attestation_Record", {
            "measurementHash": f["measurementHash"], "eatHash": f["eatHash"], "nonce": f["nonce"],
            "issuedAt": _time(f["issuedAtMicros"]), "validUntil": _time(f["validUntilMicros"]),
            "sigs": [(i, s) for i, s in rec.sigs]})

    def submit(self, ledger: Any, registry: str, state_cid: str, rec: AttestationRecord,
               command_id: Optional[str] = None) -> Tuple[str, str, TxResult]:
        """Submit ``Attestation_Record`` as ``registry``: returns (new state cid, PodAttestation cid, tx)."""
        sub = Submission(act_as=[registry], commands=[self.record_command(state_cid, rec)])
        if command_id:
            sub.command_id = command_id
        tx = ledger.submit(sub)
        return tx.created_cid(T.ATTESTATION_STATE), tx.created_cid(T.POD_ATTESTATION), tx
