"""The exact atom kernel: a Python twin of the Daml modules ``Labs.Math`` and ``Labs.Units``.

Canton/Daml concept
-------------------
Solidity works in ``uint256``. Daml has no 256-bit integer, but it has ``Numeric n``: an exact
decimal with at most 38 significant digits and ``n`` digits after the point. The PoC stores
every amount as ``Numeric 0`` "atoms" (whole units of the smallest step), so all arithmetic
is integer arithmetic below 10^38, and an overflow is a Daml runtime error rather than a
silent wrap. The units are:

==========  ==============  ===========================================
quantity    one atom        Daml type it converts from (``shift``)
==========  ==============  ===========================================
USD         1e-6            ``Decimal`` (Numeric 10) on a 6-dp grid
shares      1e-12           ``Numeric 12``
GPU-hours   1e-18           ``Numeric 18`` (= wrapped receipt units)
answer      1e-8            ``Numeric 8`` (TCPI, Chainlink decimals)
WAD         1e-18           ``Numeric 18``
==========  ==============  ===========================================

``mulDiv`` must reproduce OpenZeppelin's ``Math.mulDiv`` exactly, including when ``a * b``
exceeds 10^38. Daml cannot hold that product, so ``Labs.Math`` has a *wide path*: it splits
``a`` and ``b`` into base-10^9 limbs, multiplies them schoolbook-style and long-divides by
``c``. Each step stays below 10^38 only while ``c < 10^29``; a larger divisor on the wide
path is ``labs/MathDomain``. Python integers are unbounded, so this module could simply
compute ``a * b // c``; instead it keeps the *same* rules (range checks, fast/wide choice,
the ``c < 10^29`` bound, ``MathOverflow`` above ``10^38 - 1``) so that a case that fails in
Daml fails here with the same error id, and vice versa. The limb routines are kept too, for
teaching and for the cross-check in ``tests/test_atoms.py``.

The reference vectors (``tests/vectors/math_vectors.json``) are produced by
``gen_math_vectors`` and replayed by the Daml test ``T-MATH-01``.
"""

from __future__ import annotations

import random
from decimal import ROUND_CEILING, ROUND_DOWN, ROUND_FLOOR, Decimal, localcontext
from typing import List, Optional, Tuple

from .config import SEED, WAD, YEAR
from .errors import LabsError

MAX_ATOM = 10**38 - 1          # the largest Numeric 0 value
LIMB_BASE = 10**9              # wide-path limb base L
WIDE_DIVISOR_BOUND = 10**29    # wide path requires c < 10^29 (r * L + limb < 10^38)


def _domain(**meta) -> LabsError:
    return LabsError("labs/MathDomain", meta)


def _overflow(**meta) -> LabsError:
    return LabsError("labs/MathOverflow", meta)


def _check_atom(x: int, name: str) -> None:
    """An input that Daml could not even hold (|x| > 10^38 - 1) cannot reach the kernel."""
    if not isinstance(x, int) or isinstance(x, bool):
        raise TypeError(f"{name} must be an int atom, got {type(x).__name__}")
    if x > MAX_ATOM or x < -MAX_ATOM:
        raise _overflow(op="input", **{name: str(x)})


# --- powers of ten ---------------------------------------------------------------------------
def pow10(n: int) -> int:
    """``pow10`` of Labs.Math: a table of 10^0 .. 10^37; anything else is MathDomain."""
    if n < 0 or n > 37:
        raise _domain(op="pow10", n=str(n))
    return 10**n


# --- division --------------------------------------------------------------------------------
def floor_div(a: int, c: int) -> int:
    """``floorDiv a c`` for ``a >= 0``, ``c > 0`` (else MathDomain): the exact floor of a / c."""
    _check_atom(a, "a")
    _check_atom(c, "c")
    if a < 0 or c <= 0:
        raise _domain(op="floorDiv", a=str(a), c=str(c))
    return a // c


def _half_even_div(a: int, c: int) -> int:
    """What Daml's ``(/) : Numeric 0 -> Numeric 0 -> Numeric 0`` returns: a / c rounded half-even."""
    q, r = divmod(a, c)
    twice = 2 * r
    if twice > c or (twice == c and q % 2 == 1):
        q += 1
    return q


def floor_div_daml(a: int, c: int) -> int:
    """The literal Daml algorithm of ``Labs.Math.floorDiv`` (kept to show it equals ``floor_div``).

    ``q = a / c`` rounds half-even, so it may be one too high. Daml then tests
    ``a - (q - 1) * c >= c`` rather than ``q * c > a``: when ``a`` is near 10^38 the product
    ``q * c`` can itself exceed 10^38 - 1 (for example ``floorDiv maxAtom 2``), which would be a
    Daml arithmetic error, while ``(q - 1) * c <= a`` always fits.
    """
    if a < 0 or c <= 0:
        raise _domain(op="floorDiv", a=str(a), c=str(c))
    q = _half_even_div(a, c)
    if q == 0:
        return 0
    return q if a - (q - 1) * c >= c else q - 1


def ceil_div(a: int, c: int) -> int:
    """``ceilDiv a c``: floor, plus one when there is a remainder."""
    q = floor_div(a, c)
    return q + 1 if q * c < a else q


def mod_a(a: int, c: int) -> int:
    """``modA a c = a - floorDiv a c * c``."""
    return a - floor_div(a, c) * c


# --- limbs (the wide path) ------------------------------------------------------------------
def to_limbs(a: int) -> List[int]:
    """Little-endian base-10^9 limbs of a non-negative atom (``toLimbs``)."""
    if a < LIMB_BASE:
        return [a]
    q, r = divmod(a, LIMB_BASE)
    return [r] + to_limbs(q)


def from_limbs(limbs: List[int]) -> Optional[int]:
    """Re-assemble limbs; ``None`` when the value would exceed 10^38 - 1 (``fromLimbs``)."""
    acc = 0
    for limb in reversed(limbs):
        if acc > (MAX_ATOM - limb) // LIMB_BASE:
            return None
        acc = acc * LIMB_BASE + limb
    return acc


def mul_limbs(xs: List[int], ys: List[int]) -> List[int]:
    """Schoolbook product with carries; every partial product < 10^18, column sums < 10^20."""
    m, n = len(xs), len(ys)
    columns = [sum(xs[i] * ys[k - i] for i in range(m) if 0 <= k - i < n) for k in range(m + n - 1)]
    out, carry = [], 0
    for col in columns:
        carry, limb = divmod(col + carry, LIMB_BASE)
        out.append(limb)
    while carry:
        carry, limb = divmod(carry, LIMB_BASE)
        out.append(limb)
    return out


def div_limbs(limbs: List[int], c: int) -> Tuple[List[int], int]:
    """Long division from the most significant limb; ``r < c < 10^29`` keeps ``r*L + limb < 10^38``."""
    qs: List[int] = []
    r = 0
    for limb in reversed(limbs):
        cur = r * LIMB_BASE + limb
        assert cur <= MAX_ATOM, "wide path invariant broken (c must be < 10^29)"
        q = cur // c
        qs.insert(0, q)
        r = cur - q * c
    return qs, r


# --- mulDiv ----------------------------------------------------------------------------------
def fits_fast_path(a: int, b: int) -> bool:
    """``b == 0 || a <= floorDiv maxAtom b``: the product ``a * b`` is a valid Numeric 0."""
    return b == 0 or a <= floor_div(MAX_ATOM, b)


def mul_div(rounding: str, a: int, b: int, c: int) -> int:
    """``mulDiv`` of Labs.Math. ``rounding`` is ``"floor"`` or ``"ceil"``.

    Errors, in order: a negative input or ``c <= 0`` -> MathDomain; on the wide path
    ``c >= 10^29`` -> MathDomain; a result above 10^38 - 1 -> MathOverflow.
    """
    for name, v in (("a", a), ("b", b), ("c", c)):
        _check_atom(v, name)
    if a < 0 or b < 0 or c <= 0:
        raise _domain(op="mulDiv", a=str(a), b=str(b), c=str(c))
    up = rounding == "ceil"
    if fits_fast_path(a, b):
        p = a * b
        return ceil_div(p, c) if up else floor_div(p, c)
    if c >= WIDE_DIVISOR_BOUND:
        raise _domain(op="mulDiv", path="wide", c=str(c))
    q_limbs, rem = div_limbs(mul_limbs(to_limbs(a), to_limbs(b)), c)
    q = from_limbs(q_limbs)
    if q is None:
        raise _overflow(op="mulDiv", a=str(a), b=str(b), c=str(c))
    if up and rem > 0:
        if q >= MAX_ATOM:
            raise _overflow(op="mulDivCeil", a=str(a), b=str(b), c=str(c))
        return q + 1
    return q


def mul_div_floor(a: int, b: int, c: int) -> int:
    """``mulDivFloor`` (OpenZeppelin ``mulDiv`` with ``Rounding.Floor``)."""
    return mul_div("floor", a, b, c)


def mul_div_ceil(a: int, b: int, c: int) -> int:
    """``mulDivCeil`` (OpenZeppelin ``mulDiv`` with ``Rounding.Ceil``)."""
    return mul_div("ceil", a, b, c)


def mul_div_reduced(rounding: str, a: int, b: int, c: int) -> int:
    """``mulDiv`` after cancelling the power of ten common to ``b`` and ``c`` (exact).

    Used for the oracle scale. ``maxBorrow`` and the liquidation maths divide by
    ``ORACLE_SCALE = 10^36``; with 1,000 GPU-hours (10^21 atoms) times a price of 3.09e24 the
    product needs the wide path, whose divisor must stay below 10^29. Because
    ``price36 = answerAtoms * haircutBps * 10^12`` is always a multiple of 10^12, cancelling
    the common power of ten gives the same rational, hence the same floor and ceiling, with a
    divisor of 10^24. See the handoff note D-1 (the Daml pool must do the same).
    """
    while b and c % 10 == 0 and b % 10 == 0:
        b //= 10
        c //= 10
    return mul_div(rounding, a, b, c)


# --- small helpers ---------------------------------------------------------------------------
def sub_floor0(a: int, b: int) -> int:
    """``subFloor0 a b = max 0 (a - b)``."""
    return a - b if a > b else 0


def min_a(a: int, b: int) -> int:
    return a if a <= b else b


def max_a(a: int, b: int) -> int:
    return a if a >= b else b


def add_a(a: int, b: int) -> int:
    """Checked addition (``addA``): a sum above 10^38 - 1 is MathOverflow."""
    if b > 0 and a > MAX_ATOM - b:
        raise _overflow(op="add", a=str(a), b=str(b))
    return a + b


def sub_a(a: int, b: int) -> int:
    """Checked subtraction (``subA``): a negative result is NegativeState (a hard invariant)."""
    if b > a:
        raise LabsError("labs/NegativeState", {"op": "sub", "a": str(a), "b": str(b)})
    return a - b


# ============================================================================================
# Labs.Units: Decimal <-> atoms. ``shift`` in Daml is exact; ``cast`` raises on lost precision.
# ============================================================================================
def _dec(x) -> Decimal:
    return x if isinstance(x, Decimal) else Decimal(str(x))


def _scaled(x, scale: int, what: str) -> int:
    """Exact ``shift @0`` of a value with ``scale`` decimals; extra digits are OffGrid."""
    d = _dec(x)
    with localcontext() as ctx:
        ctx.prec = 80
        v = d.scaleb(scale)
        if v != v.to_integral_value():
            raise LabsError("labs/OffGrid", {"value": str(d), "scale": str(scale), "what": what})
        return int(v)


def _unscaled(a: int, scale: int) -> Decimal:
    with localcontext() as ctx:
        ctx.prec = 80
        return (Decimal(a).scaleb(-scale)).quantize(Decimal(1).scaleb(-scale)) if scale else Decimal(a)


def _quantize(x, exp: str, rounding: str) -> Decimal:
    """Quantize with 80 significant digits, so a full 38-digit Daml Numeric never trips the
    default 28-digit context of Python's ``decimal`` (InvalidOperation)."""
    with localcontext() as ctx:
        ctx.prec = 80
        return _dec(x).quantize(Decimal(exp), rounding=rounding)


def on_grid6(x) -> bool:
    """``onGrid6``: a Decimal (10 dp) whose digits beyond the 6th are zero."""
    d = _dec(x)
    return d == _quantize(d, "0.000001", ROUND_DOWN)


def usd_to_atoms(x) -> int:
    """``usdToAtoms``: USD Decimal -> 1e-6 atoms; off the 6-dp grid is ``labs/OffGrid``."""
    if not on_grid6(x):
        raise LabsError("labs/OffGrid", {"value": str(x), "scale": "6", "what": "usd"})
    return _scaled(x, 6, "usd")


def atoms_to_usd(a: int) -> Decimal:
    """``atomsToUsd``: exact, 6 decimals (``Decimal('995.000000')``)."""
    return _unscaled(a, 6)


def shares_to_atoms(x) -> int:
    """``sharesToAtoms``: Numeric 12 -> share atoms (1e-12)."""
    return _scaled(x, 12, "shares")


def atoms_to_shares(a: int) -> Decimal:
    return _unscaled(a, 12)


def hours_to_atoms(x) -> int:
    """``hoursToAtoms``: Numeric 18 GPU-hours -> hour atoms (1e18 per GPU-hour)."""
    return _scaled(x, 18, "hours")


def atoms_to_hours(a: int) -> Decimal:
    return _unscaled(a, 18)


def wad_to_atoms(x) -> int:
    return _scaled(x, 18, "wad")


def atoms_to_wad(a: int) -> Decimal:
    return _unscaled(a, 18)


def answer_to_atoms(x) -> int:
    """``answerToAtoms``: Numeric 8 oracle answer -> 1e-8 atoms (3.68 -> 368,000,000)."""
    return _scaled(x, 8, "answer")


def atoms_to_answer(a: int) -> Decimal:
    return _unscaled(a, 8)


def round_usd_down(x) -> Decimal:
    """``roundUsdDown``: floor to the 6-dp grid."""
    return _quantize(x, "0.000001", ROUND_FLOOR)


def round_usd_up(x) -> Decimal:
    """``roundUsdUp``: ceiling to the 6-dp grid."""
    return _quantize(x, "0.000001", ROUND_CEILING)


def view_amount(x, scale: int) -> Decimal:
    """``viewAmount18`` / ``viewAmount12``: truncate to a Decimal (10 dp) for the CIP-56
    ``HoldingView.amount``. Display only; never used in arithmetic or assertions."""
    return _quantize(x, "0.0000000001", ROUND_DOWN)


def view_amount18(x) -> Decimal:
    return view_amount(x, 18)


def view_amount12(x) -> Decimal:
    return view_amount(x, 12)


# ============================================================================================
# Reference vectors for T-MATH-01
# ============================================================================================
def _case(a: int, b: int, c: int) -> dict:
    out = {"a": str(a), "b": str(b), "c": str(c)}
    try:
        out["floor"] = str(mul_div_floor(a, b, c))
        out["ceil"] = str(mul_div_ceil(a, b, c))
    except LabsError as exc:
        out.pop("floor", None)
        out["error"] = exc.error_id
    return out


def gen_math_vectors(n: int = 500, seed: int = SEED) -> List[dict]:
    """Deterministic ``{a, b, c, floor, ceil}`` / ``{a, b, c, error}`` cases (decimal strings).

    Coverage: fixed boundaries (10^37, 10^38 - 1, the fast/wide border ``a * b`` = 10^38 - 1
    and 10^38, c = 10^29 - 1 and 10^29, c = WAD x OFF = 10^24, c = WAD x YEAR, c = 0, a negative
    input), then random fast-path, wide-path, domain and overflow cases from
    ``random.Random(seed)``. When the ceiling overflows but the floor does not, the whole case
    is an error, because Daml evaluates both and fails on either.
    """
    rng = random.Random(seed)
    m = MAX_ATOM
    fixed = [
        (10**37, 1, 1), (10**37, 9, 10), (m, 1, 1), (m, 1, 2), (m, 1, 3), (m, 1, m), (m, 2, 3),
        (10**19, 10**19 - 1, 7), (10**19, 10**19, 10**29 - 1), (10**19, 10**19, 10**29),
        (10**19 + 1, 10**19, 10**24), (10**20, 10**20, 10**24), (12 * 10**25, 31_536_000, WAD * YEAR),
        (10**21, 3_091_200 * 10**18, 10**24), (10**21, 3_091_200 * 10**18, 10**36),
        (10**30, 10**30, 10**22), (10**30, 10**30, 10**23), (m, m, 10**29 - 1),
        (5, 1, 2), (7, 1, 2), (5, 1, 0), (-1, 5, 3), (0, 0, 1), (0, m, 1), (m, 0, 1),
        (1, 1, 10**36), (2 * 10**19, 5 * 10**18, 10**29 - 1),
    ]
    cases = [_case(a, b, c) for a, b, c in fixed]

    def rnd(lo_digits: int, hi_digits: int) -> int:
        d = rng.randint(lo_digits, hi_digits)
        return rng.randrange(10 ** (d - 1) if d > 1 else 0, 10**d)

    kinds = ["fast"] * 40 + ["wide"] * 40 + ["domain"] * 8 + ["overflow"] * 8 + ["border"] * 4
    while len(cases) < n:
        kind = rng.choice(kinds)
        if kind == "fast":
            a = rnd(1, 30)
            b = rnd(1, max(1, 38 - len(str(a))))
            if b and a > m // b:
                continue
            c = rnd(1, 38)
        elif kind == "wide":
            a = rnd(10, 38)
            lo = m // a + 1
            if lo > m:
                continue
            b = rng.randrange(lo, min(m, lo * 10**rng.randint(0, 18)) + 1)
            need = (a * b) // m + 1        # smallest c whose quotient fits
            if need >= WIDE_DIVISOR_BOUND:
                continue
            c = rng.randrange(need, WIDE_DIVISOR_BOUND)
        elif kind == "domain":
            pick = rng.randint(0, 3)
            if pick == 0:
                a, b, c = rnd(1, 20), rnd(1, 20), 0
            elif pick == 1:
                a, b, c = -rnd(1, 20), rnd(1, 20), rnd(1, 20)
            elif pick == 2:
                a, b, c = rnd(1, 20), -rnd(1, 20), rnd(1, 20)
            else:   # wide path with a divisor >= 10^29
                a = rnd(20, 38)
                b = m // a + 1 + rnd(1, 5)
                c = rng.randrange(WIDE_DIVISOR_BOUND, 10**36)
        elif kind == "overflow":
            a = rnd(30, 38)
            b = m // a + 1 + rnd(1, 18)
            if b > m:
                continue
            c = rng.randrange(1, max(2, min((a * b) // m, WIDE_DIVISOR_BOUND - 1)))
        else:  # a * b straddling 10^38 - 1
            a = rnd(2, 37)
            b = m // a + rng.choice([0, 1])
            if b == 0 or b > m:
                continue
            c = rng.randrange(1, WIDE_DIVISOR_BOUND)
        cases.append(_case(a, b, c))
    return cases[:n]
