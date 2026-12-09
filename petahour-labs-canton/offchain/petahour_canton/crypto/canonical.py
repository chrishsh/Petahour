"""Canonical signed messages: byte-identical to ``Petahour.Crypto`` / ``Petahour.Oracle`` in Daml.

Canton/Daml concept
-------------------
A Daml contract cannot call out to verify a signature over JSON; it can only rebuild a text,
hex-encode it with ``toHex`` (UTF-8 bytes) and check it with ``secp256k1``. So both sides must
spell every field identically, byte for byte. This module is the Python spelling of
BUILD_SPEC b.2:

    PETAHOUR-TCPI-V1|<universe>|<index>|day=<n>|asOf=<micros>|answer=<8-dp>|vol=<n>
        |meth=<hex>|inputs=<hex>|emergency=<0|1>|keyset=<keysetHash>
    PETAHOUR-ATTEST-V1|<universe>|<passport>|meas=<hex>|eat=<hex>|nonce=<text>
        |issuedAt=<micros>|validUntil=<micros>|keyset=<keysetHash>

Note on ``show``. Daml's ``show`` on a ``Numeric`` drops trailing zeros
(``show (3.68 : Numeric 8) == "3.68"``, probed on SDK 3.7.5), while the c.3 golden message
carries ``answer=3.68000000``. The Daml side (E1) therefore formats the answer with
``showFixed8`` from its integer atoms, and so does ``tcpi_message`` here (``show_fixed``).
``show_numeric`` reproduces Daml ``show`` exactly, for every other use and for the tests.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from typing import Iterable, List, Sequence, Tuple, Union

from .keccak import keccak256_text
from .secp import verify

Number = Union[int, str, Decimal]


@dataclass(frozen=True)
class Keyset:
    """``Petahour.Crypto.Keyset``: SPKI DER hex keys (lowercase) and a threshold."""

    keyset_id: str
    keys: Tuple[str, ...]
    threshold: int

    def to_json(self) -> dict:
        return {"keysetId": self.keyset_id, "keys": list(self.keys), "threshold": self.threshold}


def keyset_text(keyset: Keyset) -> str:
    return "PETAHOUR-KEYSET-V1|" + keyset.keyset_id + "|" + ",".join(keyset.keys) + "|t=" + str(keyset.threshold)


def keyset_hash(keyset: Keyset) -> str:
    """``keysetHash``: SHA-256 of the UTF-8 keyset text (Daml ``sha256 (toHex text)``)."""
    return hashlib.sha256(keyset_text(keyset).encode("utf-8")).hexdigest()


def micros(t: Union[int, datetime]) -> int:
    """``microsSinceEpoch``: whole seconds (int) or an aware datetime -> microseconds."""
    if isinstance(t, datetime):
        if t.tzinfo is None:
            t = t.replace(tzinfo=timezone.utc)
        delta = t - datetime(1970, 1, 1, tzinfo=timezone.utc)
        return (delta.days * 86_400 + delta.seconds) * 1_000_000 + delta.microseconds
    return int(t) * 1_000_000


def show_numeric(x: Number, scale: int) -> str:
    """Daml ``show`` of a ``Numeric scale``: exact digits, trailing zeros dropped, ``.0`` if integral.

    ``show_numeric("3.68000000", 8) == "3.68"``, ``show_numeric(1234, 0) == "1234.0"``,
    ``show_numeric("0.00000001", 8) == "0.00000001"``. Raises if ``x`` has more than ``scale``
    decimals (such a value cannot be a ``Numeric scale``).
    """
    d = Decimal(str(x))
    q = d.quantize(Decimal(1).scaleb(-scale)) if scale else d.quantize(Decimal(1))
    if q != d:
        raise ValueError(f"{x} is not a Numeric {scale}")
    text = format(q.normalize(), "f")
    if "." not in text:
        text += ".0"
    return text


def show_fixed(x: Number, scale: int) -> str:
    """Fixed-point text with exactly ``scale`` decimals (E1's ``showFixed``): ``3.68 -> "3.68000000"``."""
    d = Decimal(str(x))
    q = d.quantize(Decimal(1).scaleb(-scale))
    if q != d:
        raise ValueError(f"{x} has more than {scale} decimals")
    return format(q, "f")


def show_int(n: int) -> str:
    """Daml ``show`` of an ``Int``."""
    return str(int(n))


def methodology_hash(version: str = "TCPI-v0.2-PoC") -> str:
    """keccak256 of the methodology version text (c.3 golden ``ae12...fb3d``)."""
    return keccak256_text(version)


def inputs_hash(trades: Iterable[Sequence]) -> str:
    """keccak256 of the sorted, compact JSON of ``[tradeId, gpuHours, usdPerHour]`` rows."""
    rows = sorted([[str(t[0]), round(float(t[1]), 6), round(float(t[2]), 6)] for t in trades])
    return keccak256_text(json.dumps(rows, separators=(",", ":")))


def tcpi_message(fields: dict, keyset_hash_hex: str) -> str:
    """The canonical TCPI message. ``fields`` uses the Daml field names (c.3 vectors):
    universeId, indexId, day, asOfMicros, answer (8-dp text or Decimal), volumeGpuHours,
    methodologyHash, inputsHash, emergency."""
    return (
        "PETAHOUR-TCPI-V1|" + fields["universeId"] + "|" + fields["indexId"]
        + "|day=" + show_int(fields["day"])
        + "|asOf=" + show_int(fields["asOfMicros"])
        + "|answer=" + show_fixed(fields["answer"], 8)
        + "|vol=" + show_int(fields["volumeGpuHours"])
        + "|meth=" + fields["methodologyHash"]
        + "|inputs=" + fields["inputsHash"]
        + "|emergency=" + ("1" if fields["emergency"] else "0")
        + "|keyset=" + keyset_hash_hex
    )


def attestation_message(fields: dict, keyset_hash_hex: str) -> str:
    """The canonical attestation message (b.2). ``fields``: universeId, passportId,
    measurementHash, eatHash, nonce, issuedAtMicros, validUntilMicros."""
    return (
        "PETAHOUR-ATTEST-V1|" + fields["universeId"] + "|" + fields["passportId"]
        + "|meas=" + fields["measurementHash"]
        + "|eat=" + fields["eatHash"]
        + "|nonce=" + fields["nonce"]
        + "|issuedAt=" + show_int(fields["issuedAtMicros"])
        + "|validUntil=" + show_int(fields["validUntilMicros"])
        + "|keyset=" + keyset_hash_hex
    )


def to_hex(text: str) -> str:
    """Daml ``toHex`` of a ``Text``: the UTF-8 bytes as lowercase hex."""
    return text.encode("utf-8").hex()


def quorum_ok(msg_text: str, sigs: List[Sequence], keyset: Keyset) -> bool:
    """Python twin of ``quorumOk``: signer indexes strictly ascending and in range, and at
    least ``threshold`` signatures that verify. Any order violation is a failed quorum,
    exactly as Solidity's ``verifyQuorum`` (reported as ``labs/QuorumNotMet``)."""
    last = -1
    valid = 0
    for idx, sig in sigs:
        if idx <= last or idx < 0 or idx >= len(keyset.keys):
            return False
        last = idx
        if verify(sig, msg_text, keyset.keys[idx]):
            valid += 1
    return valid >= keyset.threshold
