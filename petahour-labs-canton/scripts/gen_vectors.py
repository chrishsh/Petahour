#!/usr/bin/env python3
"""Generate the cross-language test vectors for the Daml test package (BUILD_SPEC c.3).

Output (default run, `make vectors`):
    tests/vectors/math_vectors.json, tcpi_vectors.json, attestation_vectors.json,
    eip712_vector.json   written by the PYTHON PACKAGE (`petahour_canton.crypto.vectors`
                         on top of `petahour_canton.atoms` and `petahour_canton.crypto`),
                         i.e. by the same code the off-ledger services use;
    daml/test/daml/Test/Vectors.daml     generated Daml module: mathCases, tcpiCases,
                                         attCases, eip712Case, the federation keyset and the
                                         DEMO-ONLY signer keys used by Daml Script tests.

Why this is a cross-language check: the Daml module is generated FROM the Python JSON, so
`Test.Math` (T-MATH-01) recomputes the 500 Python mulDiv results with `Labs.Math`, and
`Test.Oracle` / `Test.Attestation` verify the Python-made secp256k1 signatures with
`DA.Crypto.Text.secp256k1` and the EIP-712 digest with `keccak256` +
`secp256k1WithEcdsaOnly`. Any disagreement between the two languages fails a Daml test.

Sources, in order of authority:
    * tests/vectors/<name>.json as written by the Python package (the default run rewrites
      them first; `--check` and `--no-python` read what is on disk).
    * Only if a file is missing and the package cannot be imported, the built-in generator
      below (an independent re-implementation from the public demo seeds of c.3) is used.

Demo keys: signer i has the private scalar int(sha256("petahour-poc-signer-{i}"), 16) mod n
on secp256k1. The seeds are public, so these keys are DEMO ONLY and protect nothing.

Signatures are deterministic (RFC 6979) and normalised to low-S, so re-running produces no
diff. Run:  python3 scripts/gen_vectors.py [--no-python] [--write-json] [--check]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
from decimal import Decimal
from pathlib import Path

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils

ROOT = Path(__file__).resolve().parent.parent
VECTORS_DIR = ROOT / "tests" / "vectors"
DAML_OUT = ROOT / "daml" / "test" / "daml" / "Test" / "Vectors.daml"

N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141  # secp256k1 order
SEED = 20261207
START_MICROS = 1_799_020_800_000_000          # 2027-01-04T00:00:00Z
DAY_MICROS = 86_400_000_000
MAX_ATOM = 10**38 - 1
WIDE_C_BOUND = 10**29
WAD = 10**18
YEAR = 31_536_000

UNIVERSE = "petahour-poc"
INDEX = "TCPI-B200"
KEYSET_ID = "tcpi-fed-v1"
THRESHOLD = 2
INPUTS_HASH = "9263f94b88e4bd0224e7f9d0ff8fab7092c91a305e355e546c70e3dfd13db31e"  # c.3 golden
EIP712_VERIFYING_CONTRACT = "0x5FbDB2315678afecb367f032d93F642f64180aa3"   # vector domain only
EIP712_CHAIN_ID = 31337

# Golden values of BUILD_SPEC c.3, asserted on every run.
GOLDEN_SPKI = [
    "3056301006072a8648ce3d020106052b8104000a0342000425025f73a613174ea36e637bf08a5303393a056b2bae7f6e9bab499e5825edc3d0b2cbcc8748d263ed5d2b4ee364bb6a503350673339fd7b3a1543f5c1a76e4a",
    "3056301006072a8648ce3d020106052b8104000a03420004763e300f4af824aaf37cfa27b1b3e34d293b6d5d5b74d0907328cb427d520e1e86bf0c35f32f08fbd479dd30cf02d3667e5d18ad70b1504e6d321c3adb870b6d",
    "3056301006072a8648ce3d020106052b8104000a034200044efaebd1124623e21e5e4a30c1b3f06399bb236069e2e7bbf92930737464731efdbd3420a59dd0340a3eedfde74e8c74d93fc69e61469475bccc6215221350ee",
]
GOLDEN_KEYSET_HASH = "ac3bc567cb1f3f989cb4ff9bdf994a25cec7fba20d439cdc4363bc50a893d2a6"
GOLDEN_METHODOLOGY = "ae129e381d17c91ea94102897eaa05619bd3df1a2c9b139044620bbc6390fb3d"
GOLDEN_TCPI_SHA256 = "06de0215eafd5cd74f88564a9d142336e74027f930434cc3ef9bd5fca2bd76f0"
GOLDEN_KECCAK = {b"": "c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470",
                 b"abc": "4e03657aea45a94fc7d47ba826c8d667c0d1e6e33a64a036ec44f58fa12d6c45"}


# --------------------------------------------------------------------------- keccak
def _keccak_pure(data: bytes) -> str:
    """Pure-Python Keccak-256 (the pre-NIST padding Ethereum uses). Always tested."""
    rc = [0x0000000000000001, 0x0000000000008082, 0x800000000000808A, 0x8000000080008000,
          0x000000000000808B, 0x0000000080000001, 0x8000000080008081, 0x8000000000008009,
          0x000000000000008A, 0x0000000000000088, 0x0000000080008009, 0x000000008000000A,
          0x000000008000808B, 0x800000000000008B, 0x8000000000008089, 0x8000000000008003,
          0x8000000000008002, 0x8000000000000080, 0x000000000000800A, 0x800000008000000A,
          0x8000000080008081, 0x8000000000008080, 0x0000000080000001, 0x8000000080008008]
    rot = [[0, 36, 3, 41, 18], [1, 44, 10, 45, 2], [62, 6, 43, 15, 61],
           [28, 55, 25, 21, 56], [27, 20, 39, 8, 14]]
    mask = (1 << 64) - 1

    def rol(x, n):
        return ((x << n) | (x >> (64 - n))) & mask if n else x

    rate = 136
    msg = bytearray(data) + b"\x01"
    while len(msg) % rate:
        msg += b"\x00"
    msg[-1] |= 0x80
    st = [[0] * 5 for _ in range(5)]
    for off in range(0, len(msg), rate):
        block = msg[off:off + rate]
        for i in range(rate // 8):
            st[i % 5][i // 5] ^= int.from_bytes(block[8 * i:8 * i + 8], "little")
        for r in range(24):
            c = [st[x][0] ^ st[x][1] ^ st[x][2] ^ st[x][3] ^ st[x][4] for x in range(5)]
            d = [c[(x - 1) % 5] ^ rol(c[(x + 1) % 5], 1) for x in range(5)]
            st = [[st[x][y] ^ d[x] for y in range(5)] for x in range(5)]
            b = [[0] * 5 for _ in range(5)]
            for x in range(5):
                for y in range(5):
                    b[y][(2 * x + 3 * y) % 5] = rol(st[x][y], rot[x][y])
            st = [[b[x][y] ^ ((~b[(x + 1) % 5][y]) & b[(x + 2) % 5][y]) for y in range(5)] for x in range(5)]
            st[0][0] ^= rc[r]
    out = b"".join(st[i % 5][i // 5].to_bytes(8, "little") for i in range(4))
    return out.hex()


def _keccak_fast(data: bytes) -> str | None:
    try:
        from Crypto.Hash import keccak  # pycryptodome (optional)
    except ImportError:
        return None
    h = keccak.new(digest_bits=256)
    h.update(data)
    return h.hexdigest()


def keccak256(data: bytes) -> str:
    fast = _keccak_fast(data)
    return fast if fast is not None else _keccak_pure(data)


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# --------------------------------------------------------------------------- signers
class Signer:
    """Federation signer i (DEMO ONLY: the seed is public)."""

    def __init__(self, index: int):
        self.index = index
        d = int(sha256_hex(f"petahour-poc-signer-{index}".encode()), 16) % N
        self.key = ec.derive_private_key(d, ec.SECP256K1())
        pub = self.key.public_key()
        self.spki = pub.public_bytes(serialization.Encoding.DER,
                                     serialization.PublicFormat.SubjectPublicKeyInfo).hex()
        self.pkcs8 = self.key.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8,
                                            serialization.NoEncryption()).hex()
        raw = pub.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        self.eth_address = "0x" + keccak256(raw[1:])[-40:]

    @staticmethod
    def _low_s(der: bytes) -> str:
        r, s = utils.decode_dss_signature(der)
        if s > N // 2:
            s = N - s
        return utils.encode_dss_signature(r, s).hex()

    def sign_text(self, text: str) -> str:
        """ECDSA-SHA256 over the UTF-8 bytes (what DA.Crypto.Text.secp256k1 verifies)."""
        der = self.key.sign(text.encode("utf-8"), ec.ECDSA(hashes.SHA256(), deterministic_signing=True))
        return self._low_s(der)

    def sign_digest(self, digest_hex: str) -> str:
        """ECDSA over a ready 32-byte digest (what secp256k1WithEcdsaOnly verifies)."""
        der = self.key.sign(bytes.fromhex(digest_hex),
                            ec.ECDSA(utils.Prehashed(hashes.SHA256()), deterministic_signing=True))
        return self._low_s(der)


def high_s(der_hex: str) -> str:
    r, s = utils.decode_dss_signature(bytes.fromhex(der_hex))
    return utils.encode_dss_signature(r, N - s).hex()


def keyset_hash(keyset_id: str, keys: list[str], threshold: int) -> str:
    return sha256_hex(f"PETAHOUR-KEYSET-V1|{keyset_id}|{','.join(keys)}|t={threshold}".encode())


def fixed8(x: str) -> str:
    return f"{Decimal(x):.8f}"


def tcpi_message(f: dict, kh: str) -> str:
    return (f"PETAHOUR-TCPI-V1|{f['universeId']}|{f['indexId']}|day={f['day']}|asOf={f['asOfMicros']}"
            f"|answer={fixed8(f['answer'])}|vol={f['volumeGpuHours']}|meth={f['methodologyHash']}"
            f"|inputs={f['inputsHash']}|emergency={1 if f['emergency'] else 0}|keyset={kh}")


def att_message(f: dict, kh: str) -> str:
    return (f"PETAHOUR-ATTEST-V1|{f['universeId']}|{f['passportId']}|meas={f['measurementHash']}"
            f"|eat={f['eatHash']}|nonce={f['nonce']}|issuedAt={f['issuedAtMicros']}"
            f"|validUntil={f['validUntilMicros']}|keyset={kh}")


# --------------------------------------------------------------------------- built-in vectors
def sig_cases(fields: dict, build, tamper_name: str, tamper_key: str, tamper_value: str,
              signers, outsider, kh) -> list[dict]:
    msg = build(fields, kh)
    s = {i: signers[i].sign_text(msg) for i in range(3)}
    tampered = dict(fields, **{tamper_key: tamper_value})
    cases = [
        ("ok_0_1", fields, [[0, s[0]], [1, s[1]]], "ok"),
        ("ok_0_2", fields, [[0, s[0]], [2, s[2]]], "ok"),
        ("ok_1_2", fields, [[1, s[1]], [2, s[2]]], "ok"),
        ("ok_all", fields, [[0, s[0]], [1, s[1]], [2, s[2]]], "ok"),
        ("one_sig", fields, [[0, s[0]]], "labs/QuorumNotMet"),
        ("descending", fields, [[2, s[2]], [0, s[0]]], "labs/QuorumNotMet"),
        ("duplicate", fields, [[0, s[0]], [0, s[0]]], "labs/QuorumNotMet"),
        ("wrong_key", fields, [[0, s[0]], [1, outsider.sign_text(msg)]], "labs/QuorumNotMet"),
        (tamper_name, tampered, [[0, s[0]], [2, s[2]]], "labs/QuorumNotMet"),
        ("high_s", fields, [[0, high_s(s[0])], [2, s[2]]], "either"),
    ]
    return [{"name": n, "fields": f, "message": build(f, kh), "sigs": sg, "expect": e} for n, f, sg, e in cases]


def builtin_sig_vectors(signers, outsider):
    keys = [s.spki for s in signers]
    kh = keyset_hash(KEYSET_ID, keys, THRESHOLD)
    keyset = {"keysetId": KEYSET_ID, "keys": keys, "threshold": THRESHOLD}
    tcpi_fields = {"universeId": UNIVERSE, "indexId": INDEX, "day": 1, "asOfMicros": START_MICROS,
                   "answer": "3.68000000", "volumeGpuHours": 936, "methodologyHash": GOLDEN_METHODOLOGY,
                   "inputsHash": INPUTS_HASH, "emergency": False}
    tcpi = {"keyset": keyset, "keysetHash": kh,
            "cases": sig_cases(tcpi_fields, tcpi_message, "tampered_inputs", "inputsHash", "00" * 32,
                               signers, outsider, kh)}
    att_fields = {"universeId": UNIVERSE, "passportId": "P-1",
                  "measurementHash": keccak256(b"PETAHOUR-MEASUREMENT|B200|mock-pod-image-v1"),
                  "eatHash": sha256_hex(b"mock-nras-eat|P-1|1799020800000000"),
                  "nonce": keccak256(b"mock-tee-key-P-1|1799020800000000|" + bytes(32)),
                  "issuedAtMicros": START_MICROS, "validUntilMicros": START_MICROS + 30 * DAY_MICROS}
    att = {"keyset": keyset, "keysetHash": kh,
           "cases": sig_cases(att_fields, att_message, "tampered_measurement", "measurementHash", "11" * 32,
                              signers, outsider, kh)}
    return tcpi, att


def abi_uint(n: int) -> str:
    return n.to_bytes(32, "big").hex()


def eip712_vector(signers) -> dict:
    f = {"indexId": INDEX, "day": 1, "answer": "3.68000000", "volumeGpuHours": 936,
         "methodologyHash": GOLDEN_METHODOLOGY, "inputsHash": INPUTS_HASH, "emergency": False}
    type_str = ("TCPIPublish(bytes32 indexId,uint64 day,int256 answer,uint128 volumeGpuHours,"
                "bytes32 methodologyHash,bytes32 inputsHash,bool emergency)")
    dom_type = "EIP712Domain(string name,string version,uint256 chainId,address verifyingContract)"
    answer_atoms = int(Decimal(f["answer"]) * 10**8)
    struct = keccak256(bytes.fromhex(
        keccak256(type_str.encode()) + keccak256(f["indexId"].encode()) + abi_uint(f["day"])
        + abi_uint(answer_atoms) + abi_uint(f["volumeGpuHours"]) + f["methodologyHash"]
        + f["inputsHash"] + abi_uint(1 if f["emergency"] else 0)))
    domain = {"name": "Petahour TCPI Oracle", "version": "1", "chainId": EIP712_CHAIN_ID,
              "verifyingContract": EIP712_VERIFYING_CONTRACT}
    sep = keccak256(bytes.fromhex(
        keccak256(dom_type.encode()) + keccak256(domain["name"].encode()) + keccak256(domain["version"].encode())
        + abi_uint(domain["chainId"]) + domain["verifyingContract"][2:].lower().rjust(64, "0")))
    digest = keccak256(bytes.fromhex("1901" + sep + struct))
    return {"fields": f, "domain": domain, "domainSeparator": sep, "structHash": struct, "digest": digest,
            "sigs": [[0, signers[0].sign_digest(digest)], [2, signers[2].sign_digest(digest)]],
            "signerAddresses": [s.eth_address for s in signers],
            "note": "secp256k1 ECDSA over the EIP-712 digest, DER (r,s), low-S; verified in Daml with "
                    "secp256k1WithEcdsaOnly. Domain verifyingContract is a vector constant."}


def math_expect(a: int, b: int, c: int) -> dict:
    case = {"a": str(a), "b": str(b), "c": str(c)}
    if a < 0 or b < 0 or c <= 0:
        return dict(case, error="labs/MathDomain")
    fast = b == 0 or a <= MAX_ATOM // b
    if not fast and c >= WIDE_C_BOUND:
        return dict(case, error="labs/MathDomain")
    fl, ce = (a * b) // c, -((-(a * b)) // c)
    if fl > MAX_ATOM:
        return dict(case, error="labs/MathOverflow")
    if ce > MAX_ATOM:
        return {}  # floor fits but ceil does not: not representable in this vector shape
    return dict(case, floor=str(fl), ceil=str(ce))


def builtin_math_vectors(n: int = 500, seed: int = SEED) -> list[dict]:
    rng = random.Random(seed)
    fixed = [
        (10**37, 1, 1), (10**37, 9, 7), (MAX_ATOM, 1, 1), (MAX_ATOM, 1, 3), (MAX_ATOM, 1, WIDE_C_BOUND - 1),
        (MAX_ATOM, 1, 10**37), (10**19, 10**19 - 1, 1),            # a*b == 10^38 - 10^19 (fast)
        (11111111111111111111, 9000000000000000000, 1),             # fast, near the top
        (10**19, 10**19, 1), (10**19, 10**19, 10),                  # a*b == 10^38: wide path
        (10**19, 10**19, WIDE_C_BOUND - 1), (10**19, 10**19, WIDE_C_BOUND),   # bound, then domain
        (MAX_ATOM, MAX_ATOM, WIDE_C_BOUND - 1),                     # wide, overflow
        (10**30, 625 * 10**15, 10**24), (10**30, 12 * 10**16 * YEAR, WAD * YEAR),
        (10**21, 3_091_200_000_000_000_000_000_000, 10**36),        # value of 1000 h at 3.68
        (10**18, 3_091_200_000_000_000_000_000_000, 10**36),        # 3,091,200
        (0, MAX_ATOM, 1), (MAX_ATOM, 0, 1), (5, 1, 2), (7, 1, 2), (1, 1, 3),
        (1, 1, 0), (-1, 1, 1), (1, -1, 1), (1, 1, -1),
    ]
    out, seen = [], set()

    def add(a, b, c):
        if (a, b, c) in seen:
            return
        e = math_expect(a, b, c)
        if e:
            seen.add((a, b, c))
            out.append(e)

    for t in fixed:
        add(*t)
    while len(out) < n:
        kind = rng.random()
        if kind < 0.40:     # fast path
            a = rng.randint(0, 10 ** rng.randint(1, 30))
            b = rng.randint(0, max(1, MAX_ATOM // max(a, 1)))
            c = rng.randint(1, 10 ** rng.randint(1, 37))
        elif kind < 0.75:   # wide path with a result that fits
            a = rng.randint(10**19, MAX_ATOM)
            b = rng.randint(MAX_ATOM // a + 1, MAX_ATOM)
            lo = -(-(a * b) // MAX_ATOM)
            if lo >= WIDE_C_BOUND:
                continue
            c = rng.randint(lo, WIDE_C_BOUND - 1)
        elif kind < 0.82:   # WAD / ORACLE scale style
            a = rng.randint(0, 10**30)
            b = rng.choice([625 * 10**15, 12 * 10**16 * rng.randint(1, YEAR), 1_126_760_563_380_281_690,
                            368_000_000 * 8400 * 10**12, WAD])
            c = rng.choice([WAD, 10**24, WAD * YEAR, 10**36, 10**4 * YEAR])
        elif kind < 0.91:   # wide path, result above 10^38 - 1
            a = rng.randint(10**30, MAX_ATOM)
            b = rng.randint(10**30, MAX_ATOM)
            c = rng.randint(1, 10**6)
        else:               # domain errors
            a = rng.randint(10**20, MAX_ATOM)
            b = rng.randint(MAX_ATOM // a + 1, MAX_ATOM)
            c = rng.choice([rng.randint(WIDE_C_BOUND, MAX_ATOM), 0, -rng.randint(1, 10**9)])
        add(a, b, c)
    return out[:n]


# --------------------------------------------------------------------------- Daml emitter
def dq(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def n0(s: str) -> str:
    v = int(s)
    return f"({v}.0)" if v < 0 else f"{v}.0"


def daml_sigs(sigs) -> str:
    return "[" + ", ".join(f"({int(i)}, {dq(h)})" for i, h in sigs) + "]"


def daml_tcpi_fields(f: dict) -> str:
    return (f"TcpiSig TcpiFields with universeId = {dq(f['universeId'])}; indexId = {dq(f['indexId'])}; "
            f"day = {f['day']}; asOf = fromMicros {f['asOfMicros']}; answer = {fixed8(f['answer'])}; "
            f"volumeGpuHours = {f['volumeGpuHours']}; methodologyHash = {dq(f['methodologyHash'])}; "
            f"inputsHash = {dq(f['inputsHash'])}; emergency = {'True' if f['emergency'] else 'False'}")


def daml_att_fields(f: dict) -> str:
    return (f"AttSig AttestationFields with universeId = {dq(f['universeId'])}; passportId = {dq(f['passportId'])}; "
            f"measurementHash = {dq(f['measurementHash'])}; eatHash = {dq(f['eatHash'])}; nonce = {dq(f['nonce'])}; "
            f"issuedAt = fromMicros {f['issuedAtMicros']}; validUntil = fromMicros {f['validUntilMicros']}")


def daml_sig_cases(name: str, vec: dict, fields_fn) -> list[str]:
    lines = [f"{name} : [SigCase]", f"{name} ="]
    for k, c in enumerate(vec["cases"]):
        lead = "  [ " if k == 0 else "  , "
        lines.append(f"{lead}SigCase with")
        lines.append(f"      name = {dq(c['name'])}")
        lines.append(f"      fields = {fields_fn(c['fields'])}")
        lines.append(f"      message = {dq(c['message'])}")
        lines.append(f"      msgSha256 = {dq(sha256_hex(c['message'].encode()))}")
        lines.append(f"      sigs = {daml_sigs(c['sigs'])}")
        lines.append(f"      expect = {dq(c['expect'])}")
    lines.append("  ]")
    return lines


def emit_daml(math, tcpi, att, eip, signers, sources) -> str:
    L = []
    L += [
        "-- | GENERATED by scripts/gen_vectors.py. DO NOT EDIT BY HAND; re-run the script.",
        "--",
        "-- Cross-language vectors of BUILD_SPEC c.3:",
        "--   * mathCases  exact floor/ceil of a*b/c (or the expected kernel error), T-MATH-01;",
        "--   * tcpiCases  federation-signed TCPI prints, T-ORA-14;",
        "--   * attCases   federation-signed pod attestations, T-ATT-05;",
        "--   * eip712Case the cross-ledger EIP-712 digest and its signatures (ADR 3.1 item 8).",
        "-- Sources: " + ", ".join(f"{k}={v}" for k, v in sorted(sources.items())),
        "--",
        "-- DEMO ONLY: the signer keys derive from the PUBLIC seeds \"petahour-poc-signer-{i}\"",
        "-- (BUILD_SPEC c.3). They exist so tests can sign; they protect nothing.",
        "module Test.Vectors where",
        "",
        "import Petahour.Crypto (Keyset(..))",
        "import Petahour.Oracle (TcpiFields(..))",
        "import Petahour.Passport (AttestationFields(..))",
        "import Labs.Time (fromMicros)",
        "",
        "-- | Expected kernel outcome.",
        "data MathExpected",
        "  = MathResult with floorQ : Numeric 0; ceilQ : Numeric 0",
        "  | MathError with errorId : Text",
        "  deriving (Eq, Show)",
        "",
        "-- | One `mulDivFloor` / `mulDivCeil` case.",
        "data MathCase = MathCase with",
        "    name : Text",
        "    a : Numeric 0",
        "    b : Numeric 0",
        "    c : Numeric 0",
        "    expected : MathExpected",
        "  deriving (Eq, Show)",
        "",
        "-- | The signed fields of a case (TCPI print or pod attestation).",
        "data SigFields = TcpiSig TcpiFields | AttSig AttestationFields",
        "  deriving (Eq, Show)",
        "",
        "-- | One federation-signature case. `expect` is \"ok\", a labs error id, or \"either\".",
        "data SigCase = SigCase with",
        "    name : Text",
        "    fields : SigFields",
        "    message : Text",
        "    msgSha256 : Text",
        "    sigs : [(Int, Text)]",
        "    expect : Text",
        "  deriving (Eq, Show)",
        "",
        "-- | The EIP-712 cross-ledger vector.",
        "data Eip712Case = Eip712Case with",
        "    fields : TcpiFields",
        "    chainId : Int",
        "    verifyingContract : Text",
        "    domainSeparator : Text",
        "    structHash : Text",
        "    digest : Text",
        "    sigs : [(Int, Text)]",
        "    signerAddresses : [Text]",
        "  deriving (Eq, Show)",
        "",
        "-- | The federation keyset of the vectors (keysetId \"tcpi-fed-v1\", threshold 2).",
        "vectorKeyset : Keyset",
        "vectorKeyset = Keyset with",
        f"  keysetId = {dq(tcpi['keyset']['keysetId'])}",
        "  keys =",
    ]
    for k, key in enumerate(tcpi["keyset"]["keys"]):
        L.append(f"    {'[' if k == 0 else ','} {dq(key)}")
    L += ["    ]", f"  threshold = {tcpi['keyset']['threshold']}", "",
          "-- | keysetHash vectorKeyset (c.3 golden).",
          "vectorKeysetHash : Text", f"vectorKeysetHash = {dq(tcpi['keysetHash'])}", ""]
    # The attestation vectors may carry their own keyset (same keys, another keysetId,
    # e.g. "attest-fed-v1"); its hash is part of every attestation message.
    L += [f"-- | The keyset of the attestation vectors (keysetId {dq(att['keyset']['keysetId'])}).",
          "attVectorKeyset : Keyset", "attVectorKeyset = Keyset with",
          f"  keysetId = {dq(att['keyset']['keysetId'])}", "  keys ="]
    for k, key in enumerate(att["keyset"]["keys"]):
        L.append(f"    {'[' if k == 0 else ','} {dq(key)}")
    L += ["    ]", f"  threshold = {att['keyset']['threshold']}", "",
          "-- | keysetHash attVectorKeyset.",
          "attVectorKeysetHash : Text", f"attVectorKeysetHash = {dq(att['keysetHash'])}", "",
          "-- | DEMO ONLY. SPKI DER (hex) public keys of signers 0, 1, 2 and of the outsider (index 3).",
          "demoSignerSpki : [Text]", "demoSignerSpki ="]
    for k, s in enumerate(signers):
        L.append(f"  {'[' if k == 0 else ','} {dq(s.spki)}")
    L += ["  ]", "",
          "-- | DEMO ONLY. PKCS#8 DER (hex) private keys of signers 0, 1, 2 and the outsider (index 3),",
          "-- derived from the public seeds; used with Daml Script's `secp256k1sign`.",
          "demoSignerPkcs8 : [Text]", "demoSignerPkcs8 ="]
    for k, s in enumerate(signers):
        L.append(f"  {'[' if k == 0 else ','} {dq(s.pkcs8)}")
    L += ["  ]", "",
          "-- | The c.3 golden methodology hash, keccak256(\"TCPI-v0.2-PoC\").",
          "goldenMethodologyHash : Text", f"goldenMethodologyHash = {dq(GOLDEN_METHODOLOGY)}", "",
          "-- | The c.3 golden inputsHash of trades [[\"t-0001\",300.0,3.7],[\"t-0002\",252.0,3.6]].",
          "goldenInputsHash : Text", f"goldenInputsHash = {dq(INPUTS_HASH)}", "",
          "-- | sha256 of the c.3 golden TCPI message (day 1, 3.68, vol 936, not emergency).",
          "goldenTcpiSha256 : Text", f"goldenTcpiSha256 = {dq(GOLDEN_TCPI_SHA256)}", ""]
    L.append("mathCases : [MathCase]")
    L.append("mathCases =")
    for k, c in enumerate(math):
        lead = "  [ " if k == 0 else "  , "
        exp = (f"MathError with errorId = {dq(c['error'])}" if "error" in c
               else f"MathResult with floorQ = {n0(c['floor'])}; ceilQ = {n0(c['ceil'])}")
        L.append(f"{lead}MathCase with name = \"m{k:03d}\"; a = {n0(c['a'])}; b = {n0(c['b'])}; "
                 f"c = {n0(c['c'])}; expected = ({exp})")
    L += ["  ]", ""]
    L += daml_sig_cases("tcpiCases", tcpi, daml_tcpi_fields) + [""]
    L += daml_sig_cases("attCases", att, daml_att_fields) + [""]
    f = eip["fields"]
    L += [
        "eip712Case : Eip712Case",
        "eip712Case = Eip712Case with",
        f"  fields = TcpiFields with universeId = {dq(UNIVERSE)}; indexId = {dq(f['indexId'])}; day = {f['day']}; "
        f"asOf = fromMicros {START_MICROS}; answer = {fixed8(f['answer'])}; volumeGpuHours = {f['volumeGpuHours']}; "
        f"methodologyHash = {dq(f['methodologyHash'])}; inputsHash = {dq(f['inputsHash'])}; "
        f"emergency = {'True' if f['emergency'] else 'False'}",
        f"  chainId = {eip['domain']['chainId']}",
        f"  verifyingContract = {dq(eip['domain']['verifyingContract'])}",
        f"  domainSeparator = {dq(eip['domainSeparator'])}",
        f"  structHash = {dq(eip['structHash'])}",
        f"  digest = {dq(eip['digest'])}",
        f"  sigs = {daml_sigs(eip['sigs'])}",
        "  signerAddresses = [" + ", ".join(dq(a) for a in eip["signerAddresses"]) + "]",
        "",
    ]
    return "\n".join(L)


# --------------------------------------------------------------------------- main
def self_check(signers, tcpi):
    for data, want in GOLDEN_KECCAK.items():
        assert _keccak_pure(data) == want, "pure keccak mismatch"
        assert keccak256(data) == want, "keccak mismatch"
    assert keccak256(b"TCPI-v0.2-PoC") == GOLDEN_METHODOLOGY
    assert [s.spki for s in signers[:3]] == GOLDEN_SPKI, "signer SPKI differs from c.3 golden"
    assert keyset_hash(KEYSET_ID, GOLDEN_SPKI, THRESHOLD) == GOLDEN_KEYSET_HASH
    ok02 = next(c for c in tcpi["cases"] if c["name"] == "ok_0_2")
    if ok02["fields"] == {"universeId": UNIVERSE, "indexId": INDEX, "day": 1, "asOfMicros": START_MICROS,
                          "answer": "3.68000000", "volumeGpuHours": 936, "methodologyHash": GOLDEN_METHODOLOGY,
                          "inputsHash": INPUTS_HASH, "emergency": False}:
        assert sha256_hex(ok02["message"].encode()) == GOLDEN_TCPI_SHA256, "TCPI message golden differs"


def write_python_vectors():
    """Regenerate the four vector files with the Python package (BUILD_SPEC c.3: "E2 writes
    it through petahour_canton.crypto.vectors"). Returns the paths, or [] when the package
    cannot be imported (then whatever is on disk, or the built-in generator, is used)."""
    sys.path.insert(0, str(ROOT / "offchain"))
    try:
        from petahour_canton.crypto import vectors as pyvec
    except ImportError as exc:                       # pragma: no cover - package missing
        print(f"warning: petahour_canton not importable ({exc}); using files on disk")
        return []
    return pyvec.write_all(VECTORS_DIR)


def load_or(name: str, builder):
    path = VECTORS_DIR / name
    if path.exists():
        return json.loads(path.read_text()), f"{name} (read)"
    return builder(), "built-in"


def normalize_eip712(e: dict, signers) -> dict:
    """Accept both EIP-712 vector shapes and return the one `emit_daml` uses.

    The Python package (E2) writes the EIP-712 *message* as ABI-ready words: `indexId` is
    already the bytes32 keccak256 of the label and `answer` is the integer 1e-8 atom count.
    The Daml side rebuilds the struct hash from the human-readable `TcpiFields`, so the
    label is recovered here (it must be the known index) and the atoms are spelled as an
    8-dp decimal. The signer Ethereum addresses are derived from the demo keys. The digest,
    struct hash, domain separator and signatures are taken verbatim from the file, so the
    Daml test verifies E2's numbers, not ours.
    """
    if "fields" in e:
        out = dict(e)
        out.setdefault("signerAddresses", [s.eth_address for s in signers[:3]])
        return out
    msg = e["message"]
    labels = {keccak256(INDEX.encode()): INDEX}
    index_hex = msg["indexId"].lower().removeprefix("0x")
    if index_hex not in labels:
        raise SystemExit(f"eip712_vector.json: unknown indexId word {index_hex}; expected keccak256({INDEX!r})")
    answer = f"{Decimal(int(msg['answer'])) / Decimal(10**8):.8f}"
    fields = {"indexId": labels[index_hex], "day": int(msg["day"]), "answer": answer,
              "volumeGpuHours": int(msg["volumeGpuHours"]), "methodologyHash": msg["methodologyHash"],
              "inputsHash": msg["inputsHash"], "emergency": bool(msg["emergency"])}
    return {"fields": fields, "domain": e["domain"], "domainSeparator": e["domainSeparator"],
            "structHash": e["structHash"], "digest": e["digest"],
            "sigs": e["sigs"], "signerAddresses": [s.eth_address for s in signers[:3]]}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--write-json", action="store_true", help="also write tests/vectors/*.json (built-in ones only)")
    ap.add_argument("--check", action="store_true", help="fail if Test/Vectors.daml would change")
    ap.add_argument("--no-python", action="store_true",
                    help="do not regenerate tests/vectors/*.json with the Python package first")
    args = ap.parse_args(argv)

    if not (args.check or args.no_python):
        written = write_python_vectors()
        if written:
            print("python package wrote: " + ", ".join(sorted(p.name for p in written)))

    signers = [Signer(i) for i in range(4)]          # index 3 = outsider ("wrong_key")
    built = {}

    def sig_builder():
        if "sig" not in built:
            built["sig"] = builtin_sig_vectors(signers[:3], signers[3])
        return built["sig"]

    math, src_m = load_or("math_vectors.json", builtin_math_vectors)
    tcpi, src_t = load_or("tcpi_vectors.json", lambda: sig_builder()[0])
    att, src_a = load_or("attestation_vectors.json", lambda: sig_builder()[1])
    eip, src_e = load_or("eip712_vector.json", lambda: eip712_vector(signers))
    eip = normalize_eip712(eip, signers)
    self_check(signers, tcpi)

    text = emit_daml(math, tcpi, att, eip, signers,
                     {"math": src_m, "tcpi": src_t, "attestation": src_a, "eip712": src_e}) + "\n"
    if args.check:
        same = DAML_OUT.exists() and DAML_OUT.read_text() == text
        print("Test/Vectors.daml up to date" if same else "Test/Vectors.daml would change")
        return 0 if same else 1
    DAML_OUT.parent.mkdir(parents=True, exist_ok=True)
    DAML_OUT.write_text(text, newline="\n") if sys.version_info >= (3, 10) else DAML_OUT.write_text(text)
    print(f"wrote {DAML_OUT.relative_to(ROOT)}: {len(math)} math, {len(tcpi['cases'])} tcpi, "
          f"{len(att['cases'])} attestation cases; sources math={src_m} tcpi={src_t} att={src_a} eip712={src_e}")
    if args.write_json:
        VECTORS_DIR.mkdir(parents=True, exist_ok=True)
        for name, obj, src in [("math_vectors.json", math, src_m), ("tcpi_vectors.json", tcpi, src_t),
                               ("attestation_vectors.json", att, src_a), ("eip712_vector.json", eip, src_e)]:
            if src == "built-in":
                (VECTORS_DIR / name).write_text(json.dumps(obj, indent=1, sort_keys=True) + "\n")
                print(f"wrote tests/vectors/{name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
