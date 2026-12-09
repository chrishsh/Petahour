"""Crypto twins of the Daml oracle checks (BUILD_SPEC b.2, c.3).

Canton/Daml concept: a Daml contract cannot call out to the network, so an off-ledger price
(the TCPI) is brought on-ledger as signed data. The Daml side rebuilds a *canonical text
message* from the choice arguments and checks 2-of-3 ECDSA signatures with
``DA.Crypto.Text.secp256k1``. That only works if Python produces the very same bytes. These
tests pin the c.3 golden values that both languages assert literally.

All keys are demo keys derived from public seeds (demo only).
"""

from __future__ import annotations

import hashlib
import json
import os
import random
from decimal import Decimal

import pytest

from petahour_canton.crypto import canonical as C
from petahour_canton.crypto import keccak as K
from petahour_canton.crypto import secp as S
from petahour_canton.crypto import vectors as V

SPKI = [
    "3056301006072a8648ce3d020106052b8104000a0342000425025f73a613174ea36e637bf08a5303393a056b2bae7f6e9b"
    "ab499e5825edc3d0b2cbcc8748d263ed5d2b4ee364bb6a503350673339fd7b3a1543f5c1a76e4a",
    "3056301006072a8648ce3d020106052b8104000a03420004763e300f4af824aaf37cfa27b1b3e34d293b6d5d5b74d09073"
    "28cb427d520e1e86bf0c35f32f08fbd479dd30cf02d3667e5d18ad70b1504e6d321c3adb870b6d",
    "3056301006072a8648ce3d020106052b8104000a034200044efaebd1124623e21e5e4a30c1b3f06399bb236069e2e7bbf9"
    "2930737464731efdbd3420a59dd0340a3eedfde74e8c74d93fc69e61469475bccc6215221350ee",
]
KEYSET_HASH = "ac3bc567cb1f3f989cb4ff9bdf994a25cec7fba20d439cdc4363bc50a893d2a6"
METH_HASH = "ae129e381d17c91ea94102897eaa05619bd3df1a2c9b139044620bbc6390fb3d"
INPUTS_HASH = "9263f94b88e4bd0224e7f9d0ff8fab7092c91a305e355e546c70e3dfd13db31e"
MSG_SHA256 = "06de0215eafd5cd74f88564a9d142336e74027f930434cc3ef9bd5fca2bd76f0"
KECCAK_EMPTY = "c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470"
KECCAK_ABC = "4e03657aea45a94fc7d47ba826c8d667c0d1e6e33a64a036ec44f58fa12d6c45"


# ------------------------------------------------------------------------------------ keccak
def test_keccak_known():
    """Keccak-256 (Ethereum's, not SHA3-256) of "" and "abc", on both implementations."""
    for fn in (K.keccak256, K.keccak256_pure):
        assert fn(b"") == KECCAK_EMPTY
        assert fn(b"abc") == KECCAK_ABC
    assert K.keccak256_text("TCPI-v0.2-PoC") == METH_HASH == C.methodology_hash()
    assert hashlib.sha3_256(b"").hexdigest() != KECCAK_EMPTY       # the padding differs


def test_keccak_pure_matches_fast():
    """The pure-Python Keccak-f[1600] equals pycryptodome on every length around the 136-byte rate."""
    rng = random.Random(7)
    lengths = list(range(0, 300)) + [1_000, 4_096]
    if not K.HAVE_PYCRYPTODOME:
        pytest.skip("pycryptodome absent: the pure implementation is the only one (known vectors still pass)")
    for n in lengths:
        data = bytes(rng.randrange(256) for _ in range(n))
        assert K.keccak256_pure(data) == K.keccak256_fast(data), n


# ------------------------------------------------------------------------------------ keys
def test_signer_keys_golden():
    """Signer i = sha256("petahour-poc-signer-{i}") mod n; the SPKI DER hex is pinned."""
    for i in range(3):
        expect = int(hashlib.sha256(f"petahour-poc-signer-{i}".encode()).hexdigest(), 16) % S.N
        assert S.demo_scalar(i) == expect
        assert S.Signer(i).spki_hex() == SPKI[i]


def test_keyset_hash_golden():
    assert C.keyset_hash(V.KEYSET) == KEYSET_HASH
    assert V.KEYSET.keys == tuple(SPKI) and V.KEYSET.threshold == 2 and V.KEYSET.keyset_id == "tcpi-fed-v1"


# ------------------------------------------------------------------------------------ messages
def test_tcpi_message_golden():
    """The c.3 canonical TCPI message and its sha256 (what ECDSA-SHA256 signs)."""
    assert C.micros(1_799_020_800) == 1_799_020_800_000_000
    assert C.inputs_hash(V.GOLDEN_TRADES) == INPUTS_HASH
    msg = C.tcpi_message(V.TCPI_FIELDS, KEYSET_HASH)
    assert msg == (
        "PETAHOUR-TCPI-V1|petahour-poc|TCPI-B200|day=1|asOf=1799020800000000|answer=3.68000000|vol=936"
        f"|meth={METH_HASH}|inputs={INPUTS_HASH}|emergency=0|keyset={KEYSET_HASH}"
    )
    assert hashlib.sha256(msg.encode()).hexdigest() == MSG_SHA256


def test_show_numeric_matches_daml_show():
    """Daml ``show`` drops trailing zeros (E1 observed ``show (3.68 : Numeric 8) == "3.68"``),
    which is why the canonical message uses the fixed form."""
    assert C.show_numeric(Decimal("3.68000000"), 8) == "3.68"
    assert C.show_numeric(1234, 0) == "1234.0"
    assert C.show_numeric("0.00000001", 8) == "0.00000001"
    assert C.show_numeric("10", 6) == "10.0"
    assert C.show_fixed("3.68", 8) == "3.68000000"
    with pytest.raises(ValueError):
        C.show_numeric("1.123", 2)


# ------------------------------------------------------------------------------------ ECDSA
def test_sign_verify_low_s():
    """Signatures are deterministic (RFC 6979), DER, low-S normalised and verify; the high-S twin
    is a different encoding of the same signature (E1 observed Daml accepts it too)."""
    msg = C.tcpi_message(V.TCPI_FIELDS, KEYSET_HASH)
    for i in range(3):
        s = S.Signer(i)
        sig = s.sign(msg)
        assert sig == s.sign(msg)                       # deterministic
        assert S.is_low_s(sig)
        assert S.verify(sig, msg, SPKI[i])
        assert not S.verify(sig, msg + " ", SPKI[i])
        assert not S.verify(sig, msg, SPKI[(i + 1) % 3])
        high = S.to_high_s(sig)
        assert not S.is_low_s(high) and S.normalise_low_s(high) == sig
        assert S.verify(high, msg, SPKI[i])            # OpenSSL, like Daml, accepts high-S


def test_quorum_rules():
    """2-of-3, signer indexes strictly ascending, an outsider key never counts."""
    msg = C.tcpi_message(V.TCPI_FIELDS, KEYSET_HASH)
    s = [V.SIGNERS[i].sign(msg) for i in range(3)]
    ks = V.KEYSET
    assert C.quorum_ok(msg, [[0, s[0]], [2, s[2]]], ks)
    assert not C.quorum_ok(msg, [[2, s[2]], [0, s[0]]], ks)        # descending
    assert not C.quorum_ok(msg, [[0, s[0]], [0, s[0]]], ks)        # duplicate
    assert not C.quorum_ok(msg, [[1, s[1]]], ks)                   # one signature
    assert not C.quorum_ok(msg, [[0, s[0]], [1, V.OUTSIDER.sign(msg)]], ks)
    assert not C.quorum_ok(msg, [[0, s[0]], [3, s[2]]], ks)        # index out of range


# ------------------------------------------------------------------------------------ files
def test_vectors_regenerate_identically(vectors_dir, tmp_path):
    """The committed vector files are byte-identical to a fresh generation (E1 compiles them
    into ``Test.Vectors``, so any drift would silently desynchronise the two languages)."""
    written = V.write_all(tmp_path)
    assert len(written) == 4
    for p in written:
        assert p.read_bytes() == (vectors_dir / p.name).read_bytes(), p.name
        assert b"\r" not in p.read_bytes()
    tc = json.loads((vectors_dir / "tcpi_vectors.json").read_text())
    names = {c["name"] for c in tc["cases"]}
    assert {"ok_0_1", "ok_0_2", "ok_1_2", "ok_all", "one_sig", "descending", "duplicate", "wrong_key",
            "tampered_inputs", "high_s"} <= names
    assert tc["keysetHash"] == KEYSET_HASH
    ok_0_2 = next(c for c in tc["cases"] if c["name"] == "ok_0_2")
    assert hashlib.sha256(ok_0_2["message"].encode()).hexdigest() == MSG_SHA256
    assert ok_0_2["msgHex"] == ok_0_2["message"].encode().hex()


def test_eip712_vector_verifies(vectors_dir):
    """The EIP-712 digest signatures verify as prehashed ECDSA (``secp256k1WithEcdsaOnly``)."""
    v = json.loads((vectors_dir / "eip712_vector.json").read_text())
    assert v["typeHash"] == K.keccak256_text(v["typeString"])
    digest = bytes.fromhex(v["digest"])
    assert K.keccak256(bytes.fromhex(v["msgHex"])) == v["digest"]
    assert bytes.fromhex(v["msgHex"])[:2] == b"\x19\x01"
    for idx, sig in v["sigs"]:
        assert S.verify_digest(sig, digest, v["keyset"]["keys"][idx])


def test_no_private_material_in_vectors(vectors_dir):
    """Vector files carry public keys and signatures only, and say they are demo data."""
    for name in os.listdir(vectors_dir):
        if name.endswith(".json") and not name.startswith("trace_") and name != "math_vectors.json":
            text = (vectors_dir / name).read_text()
            assert "demo only" in text
            for i in range(3):
                assert format(S.demo_scalar(i), "x") not in text
