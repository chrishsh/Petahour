"""Keccak-256 (the Ethereum hash, *not* NIST SHA3-256).

Canton/Daml concept
-------------------
Daml 3 ships ``DA.Crypto.Text.keccak256 : BytesHex -> BytesHex``. The TCPI methodology hash,
the inputs hash and the EIP-712 digest of the EVM oracle are Keccak-256 values, so the Python
side must produce the same 32 bytes. ``pycryptodome`` is used when it is installed; otherwise
a pure-Python Keccak-f[1600] permutation runs. Both are tested against known vectors and
against each other (``tests/test_crypto.py``).
"""

from __future__ import annotations

try:  # fast path
    from Crypto.Hash import keccak as _pc_keccak  # type: ignore

    HAVE_PYCRYPTODOME = True
except Exception:  # pragma: no cover - depends on the environment
    _pc_keccak = None
    HAVE_PYCRYPTODOME = False

_MASK = (1 << 64) - 1

# Round constants and rotation offsets of Keccak-f[1600].
_RC = [
    0x0000000000000001, 0x0000000000008082, 0x800000000000808A, 0x8000000080008000,
    0x000000000000808B, 0x0000000080000001, 0x8000000080008081, 0x8000000000008009,
    0x000000000000008A, 0x0000000000000088, 0x0000000080008009, 0x000000008000000A,
    0x000000008000808B, 0x800000000000008B, 0x8000000000008089, 0x8000000000008003,
    0x8000000000008002, 0x8000000000000080, 0x000000000000800A, 0x800000008000000A,
    0x8000000080008081, 0x8000000000008080, 0x0000000080000001, 0x8000000080008008,
]
_ROT = [
    [0, 36, 3, 41, 18],
    [1, 44, 10, 45, 2],
    [62, 6, 43, 15, 61],
    [28, 55, 25, 21, 56],
    [27, 20, 39, 8, 14],
]


def _rotl(x: int, n: int) -> int:
    n %= 64
    return ((x << n) | (x >> (64 - n))) & _MASK if n else x


def _keccak_f(state: list) -> None:
    """The 24-round permutation on a 5x5 array of 64-bit lanes, state[x][y]."""
    for rc in _RC:
        c = [state[x][0] ^ state[x][1] ^ state[x][2] ^ state[x][3] ^ state[x][4] for x in range(5)]
        d = [c[(x - 1) % 5] ^ _rotl(c[(x + 1) % 5], 1) for x in range(5)]
        for x in range(5):
            for y in range(5):
                state[x][y] ^= d[x]
        b = [[0] * 5 for _ in range(5)]
        for x in range(5):
            for y in range(5):
                b[y][(2 * x + 3 * y) % 5] = _rotl(state[x][y], _ROT[x][y])
        for x in range(5):
            for y in range(5):
                state[x][y] = b[x][y] ^ ((~b[(x + 1) % 5][y]) & b[(x + 2) % 5][y])
        state[0][0] ^= rc


def keccak256_pure(data: bytes) -> str:
    """Keccak-256 in pure Python: rate 136 bytes, Keccak padding 0x01 ... 0x80."""
    rate = 136
    msg = bytearray(data)
    msg.append(0x01)
    while len(msg) % rate:
        msg.append(0)
    msg[-1] |= 0x80
    state = [[0] * 5 for _ in range(5)]
    for off in range(0, len(msg), rate):
        block = msg[off:off + rate]
        for i in range(rate // 8):
            lane = int.from_bytes(block[8 * i:8 * i + 8], "little")
            state[i % 5][i // 5] ^= lane
        _keccak_f(state)
    out = b"".join(state[i % 5][i // 5].to_bytes(8, "little") for i in range(4))
    return out.hex()


def keccak256_fast(data: bytes) -> str:
    """Keccak-256 through pycryptodome (raises if it is not installed)."""
    if _pc_keccak is None:
        raise RuntimeError("pycryptodome is not installed")
    h = _pc_keccak.new(digest_bits=256)
    h.update(data)
    return h.hexdigest()


def keccak256(data: bytes) -> str:
    """Keccak-256 of ``data`` as lowercase hex (``DA.Crypto.Text.keccak256`` on the hex bytes)."""
    if isinstance(data, str):
        data = data.encode("utf-8")
    return keccak256_fast(data) if HAVE_PYCRYPTODOME else keccak256_pure(data)


def keccak256_text(text: str) -> str:
    """Keccak-256 of the UTF-8 bytes of a text (``keccak256Text`` in Petahour.Crypto)."""
    return keccak256(text.encode("utf-8"))
