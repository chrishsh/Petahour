"""Cross-language test vectors (BUILD_SPEC c.3): the contract between the Daml and Python sides.

Canton/Daml concept
-------------------
The Daml tests cannot import Python. Instead, E1's generator turns these JSON files into a
Daml module (``Test.Vectors``) of literals, and ``T-ORA-14`` / ``T-ATT-05`` / ``T-MATH-01``
replay them inside Daml Script. If both languages agree on every case, the canonical
messages, the signatures and the integer kernel are proven identical.

Everything here is deterministic: RFC 6979 signatures, a seeded RNG, sorted keys and LF
line endings, so regenerating a file gives the same bytes (``test_vectors_regenerate_identically``).
Keys are the c.3 demo keys (public seeds, demo only).
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Callable, Dict, List

from ..atoms import gen_math_vectors
from .canonical import (Keyset, attestation_message, inputs_hash, keyset_hash, methodology_hash, quorum_ok,
                        tcpi_message, to_hex)
from .eip712 import DEFAULT_DOMAIN, PUBLISH_TYPE, domain_separator, publish_digest, publish_struct_hash, typed_data_bytes
from .keccak import keccak256_text
from .secp import Signer, to_high_s, verify_digest

DEMO_NOTE = "demo only: keys derived from the public seeds of BUILD_SPEC c.3"

SIGNERS = [Signer(i) for i in range(3)]
OUTSIDER = Signer(3)  # a 4th key that is not in the keyset
KEYSET = Keyset("tcpi-fed-v1", tuple(s.spki_hex() for s in SIGNERS), 2)
ATTEST_KEYSET = Keyset("attest-fed-v1", KEYSET.keys, 2)

GOLDEN_TRADES = [["t-0001", 300.0, 3.7], ["t-0002", 252.0, 3.6]]
TCPI_FIELDS = {
    "universeId": "petahour-poc",
    "indexId": "TCPI-B200",
    "day": 1,
    "asOfMicros": 1_799_020_800_000_000,
    "answer": "3.68000000",
    "volumeGpuHours": 936,
    "methodologyHash": methodology_hash(),
    "inputsHash": inputs_hash(GOLDEN_TRADES),
    "emergency": False,
}
ATTEST_FIELDS = {
    "universeId": "petahour-poc",
    "passportId": "pp-0001",
    "measurementHash": hashlib.sha256(b"petahour-poc-measurement-b200").hexdigest(),
    "eatHash": hashlib.sha256(b"petahour-poc-eat-0001").hexdigest(),
    "nonce": "n-0001",
    "issuedAtMicros": 1_799_020_800_000_000,
    "validUntilMicros": 1_799_020_800_000_000 + 86_400 * 1_000_000,
}


def _dump(obj, path: Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(obj, sort_keys=True, indent=1, ensure_ascii=True) + "\n"
    path.write_bytes(text.encode("ascii"))
    return path


def _sig_cases(fields: dict, build: Callable[[dict, str], str], keyset: Keyset, tamper_key: str) -> List[dict]:
    """The c.3 case list for one message family."""
    kh = keyset_hash(keyset)
    msg = build(fields, kh)
    s = [signer.sign(msg) for signer in SIGNERS]
    out_sig = OUTSIDER.sign(msg)
    tampered = dict(fields)
    tampered[tamper_key] = keccak256_text("tampered") if tamper_key == "inputsHash" else "tampered-" + str(fields[tamper_key])
    specs = [
        ("ok_0_1", fields, [[0, s[0]], [1, s[1]]], "ok"),
        ("ok_0_2", fields, [[0, s[0]], [2, s[2]]], "ok"),
        ("ok_1_2", fields, [[1, s[1]], [2, s[2]]], "ok"),
        ("ok_all", fields, [[0, s[0]], [1, s[1]], [2, s[2]]], "ok"),
        ("one_sig", fields, [[1, s[1]]], "labs/QuorumNotMet"),
        ("descending", fields, [[2, s[2]], [0, s[0]]], "labs/QuorumNotMet"),
        ("duplicate", fields, [[0, s[0]], [0, s[0]]], "labs/QuorumNotMet"),
        ("wrong_key", fields, [[0, s[0]], [1, out_sig]], "labs/QuorumNotMet"),
        ("tampered_" + ("inputs" if tamper_key == "inputsHash" else tamper_key), tampered,
         [[0, s[0]], [1, s[1]]], "labs/QuorumNotMet"),
        ("high_s", fields, [[0, to_high_s(s[0])], [1, s[1]]], "either"),
    ]
    cases = []
    for name, f, sigs, expect in specs:
        m = build(f, kh)
        ok = quorum_ok(m, sigs, keyset)
        if expect == "ok":
            assert ok, name
        elif expect != "either":
            assert not ok, name
        cases.append({"name": name, "fields": f, "message": m, "msgHex": to_hex(m), "sigs": sigs, "expect": expect})
    return cases


def tcpi_vectors() -> Dict:
    return {"note": DEMO_NOTE, "keyset": KEYSET.to_json(), "keysetHash": keyset_hash(KEYSET),
            "cases": _sig_cases(TCPI_FIELDS, tcpi_message, KEYSET, "inputsHash")}


def attestation_vectors() -> Dict:
    return {"note": DEMO_NOTE, "keyset": ATTEST_KEYSET.to_json(), "keysetHash": keyset_hash(ATTEST_KEYSET),
            "cases": _sig_cases(ATTEST_FIELDS, attestation_message, ATTEST_KEYSET, "nonce")}


def eip712_vector() -> Dict:
    """One EIP-712 publish digest and quorum signatures over it (for ``quorumOkKeccak``)."""
    msg = {
        "indexId": keccak256_text("TCPI-B200"),
        "day": 1,
        "answer": 368_000_000,
        "volumeGpuHours": 936,
        "methodologyHash": methodology_hash(),
        "inputsHash": inputs_hash(GOLDEN_TRADES),
        "emergency": False,
    }
    digest = publish_digest(msg)
    sigs = [[i, SIGNERS[i].sign_digest(bytes.fromhex(digest))] for i in range(3)]
    for _, sig in sigs:
        assert verify_digest(sig, bytes.fromhex(digest), KEYSET.keys[_])
    return {
        "note": DEMO_NOTE + "; chainId and verifyingContract are illustrative",
        "domain": DEFAULT_DOMAIN,
        "primaryType": "TCPIPublish",
        "typeString": PUBLISH_TYPE,
        "typeHash": keccak256_text(PUBLISH_TYPE),
        "message": {**msg, "answer": str(msg["answer"])},
        "domainSeparator": domain_separator(),
        "structHash": publish_struct_hash(msg),
        "msgHex": typed_data_bytes(msg).hex(),
        "digest": digest,
        "keyset": KEYSET.to_json(),
        "sigs": sigs,
        "expect": "ok",
    }


def write_tcpi_vectors(path) -> Path:
    return _dump(tcpi_vectors(), path)


def write_attestation_vectors(path) -> Path:
    return _dump(attestation_vectors(), path)


def write_eip712_vector(path) -> Path:
    return _dump(eip712_vector(), path)


def write_math_vectors(path, n: int = 500) -> Path:
    return _dump(gen_math_vectors(n), path)


def write_all(directory) -> List[Path]:
    """Write the four vector files into ``directory`` (normally ``tests/vectors``)."""
    d = Path(directory)
    return [
        write_math_vectors(d / "math_vectors.json"),
        write_tcpi_vectors(d / "tcpi_vectors.json"),
        write_attestation_vectors(d / "attestation_vectors.json"),
        write_eip712_vector(d / "eip712_vector.json"),
    ]


if __name__ == "__main__":  # python -m petahour_canton.crypto.vectors <dir>
    import sys

    for p in write_all(sys.argv[1] if len(sys.argv) > 1 else "tests/vectors"):
        print(p)
