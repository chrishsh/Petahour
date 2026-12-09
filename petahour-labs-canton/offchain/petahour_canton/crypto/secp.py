"""Demo secp256k1 signers for the TCPI federation and the attestation registry.

Canton/Daml concept
-------------------
``DA.Crypto.Text.secp256k1 : SignatureHex -> BytesHex -> PublicKeyHex -> Bool`` checks an
ECDSA signature *inside* Daml interpretation. It SHA-256-hashes the decoded message bytes,
expects the signature in DER and the public key as an X.509 SubjectPublicKeyInfo (SPKI) DER
blob. A Daml contract can therefore refuse a TCPI print unless a quorum of federation keys
signed it (``TcpiRound``'s ``ensure``), with no off-ledger trust in the publisher.

``secp256k1WithEcdsaOnly`` takes a 32-byte digest instead; ``sign_digest`` produces such
signatures over a Keccak-256 EIP-712 digest (``crypto/eip712.py``).

DEMO ONLY: the private keys are derived from public seeds (BUILD_SPEC c.3:
``sha256("petahour-poc-signer-{i}") mod n``). Anyone can recompute them. They exist so that
Python and Daml tests agree on golden values; they must never sign anything real.

Signatures are deterministic (RFC 6979), so the vector files regenerate byte for byte, and
low-S normalised (``s <= n/2``), as production and mock signers always are.
"""

from __future__ import annotations

import hashlib
from typing import Optional

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils

# Order of the secp256k1 group.
N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
HALF_N = N // 2


def demo_scalar(index: int) -> int:
    """The c.3 demo private scalar of signer ``index`` (public seed; demo only)."""
    digest = hashlib.sha256(f"petahour-poc-signer-{index}".encode("utf-8")).hexdigest()
    return int(digest, 16) % N


def _der(r: int, s: int) -> str:
    return utils.encode_dss_signature(r, s).hex()


def normalise_low_s(sig_hex: str) -> str:
    """Return the same signature with ``s`` replaced by ``n - s`` when ``s > n/2``."""
    r, s = utils.decode_dss_signature(bytes.fromhex(sig_hex))
    return _der(r, N - s) if s > HALF_N else sig_hex


def to_high_s(sig_hex: str) -> str:
    """The malleated twin of a low-S signature (``s -> n - s``): still a valid ECDSA signature."""
    r, s = utils.decode_dss_signature(bytes.fromhex(sig_hex))
    return _der(r, N - s)


class Signer:
    """A federation signer built from the c.3 demo scalar (demo only)."""

    def __init__(self, index: int, scalar: Optional[int] = None):
        self.index = index
        self.scalar = demo_scalar(index) if scalar is None else scalar
        self._key = ec.derive_private_key(self.scalar, ec.SECP256K1())

    def spki_hex(self) -> str:
        """Public key as SPKI DER hex, lowercase: the ``keys`` entry of a Daml ``Keyset``."""
        return self._key.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        ).hex()

    def sign(self, msg_text: str) -> str:
        """DER hex of ECDSA-SHA256 over the UTF-8 bytes of ``msg_text`` (what Daml ``toHex`` encodes)."""
        der = self._key.sign(msg_text.encode("utf-8"), ec.ECDSA(hashes.SHA256(), deterministic_signing=True))
        return normalise_low_s(der.hex())

    def sign_digest(self, digest: bytes) -> str:
        """DER hex of ECDSA over a precomputed 32-byte digest (for ``secp256k1WithEcdsaOnly``)."""
        if len(digest) != 32:
            raise ValueError("digest must be 32 bytes")
        der = self._key.sign(digest, ec.ECDSA(utils.Prehashed(hashes.SHA256()), deterministic_signing=True))
        return normalise_low_s(der.hex())


def _public_key(spki_hex: str):
    return serialization.load_der_public_key(bytes.fromhex(spki_hex))


def verify(sig_hex: str, msg_text: str, spki_hex: str) -> bool:
    """Python twin of ``secp256k1 sig (toHex msg) pk``: False on any malformed input."""
    try:
        _public_key(spki_hex).verify(bytes.fromhex(sig_hex), msg_text.encode("utf-8"), ec.ECDSA(hashes.SHA256()))
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


def verify_digest(sig_hex: str, digest: bytes, spki_hex: str) -> bool:
    """Python twin of ``secp256k1WithEcdsaOnly sig digestHex pk``."""
    try:
        _public_key(spki_hex).verify(bytes.fromhex(sig_hex), digest, ec.ECDSA(utils.Prehashed(hashes.SHA256())))
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


def is_low_s(sig_hex: str) -> bool:
    _, s = utils.decode_dss_signature(bytes.fromhex(sig_hex))
    return s <= HALF_N
