"""The integer kernel (``petahour_canton.atoms``): the Python twin of ``Labs.Math`` / ``Labs.Units``.

Daml has no 256-bit integers. The Canton pool keeps every amount as a ``Numeric 0`` "atom"
(USD 1e-6, shares 1e-12, GPU-hours 1e-18, answers 1e-8) and does ``mulDiv`` on a fast path
when ``a * b`` fits in 10^38 - 1, otherwise on a wide path of base-10^9 limbs whose divisor must
stay below 10^29. These tests pin that kernel against the vectors E1's Daml tests also read
(``tests/vectors/math_vectors.json``), plus the BUILD_SPEC c.2 math pins.
"""

from __future__ import annotations

import json
import random
from decimal import Decimal

import pytest

from petahour_canton import atoms as A
from petahour_canton.config import DEFAULT_PARAMS, INCENTIVE_WAD, SEED, START, WAD
from petahour_canton.errors import LabsError
from petahour_canton.reference import oracle as O
from petahour_canton.reference import pool as P
from petahour_canton.reference.harness import RefPool, U


def _err(fn, *args):
    with pytest.raises(LabsError) as exc:
        fn(*args)
    return exc.value


# ------------------------------------------------------------------------------------ vectors
def test_math_vectors(vectors_dir):
    """T-MATH-01: the 500 frozen cases replay exactly (floor, ceil or the error id)."""
    cases = json.loads((vectors_dir / "math_vectors.json").read_text())
    assert len(cases) == 500
    kinds = {"ok": 0, "labs/MathDomain": 0, "labs/MathOverflow": 0}
    wide = 0
    for case in cases:
        a, b, c = int(case["a"]), int(case["b"]), int(case["c"])
        if "error" in case:
            for fn in (A.mul_div_floor, A.mul_div_ceil):
                try:
                    fn(a, b, c)
                except LabsError as exc:
                    assert exc.error_id == case["error"], case
                    break
            else:
                pytest.fail(f"expected {case['error']} for {case}")
            kinds[case["error"]] += 1
        else:
            assert A.mul_div_floor(a, b, c) == int(case["floor"]), case
            assert A.mul_div_ceil(a, b, c) == int(case["ceil"]), case
            # exact rational check, independent of the kernel
            q, r = divmod(a * b, c)
            assert int(case["floor"]) == q and int(case["ceil"]) == q + (r > 0)
            kinds["ok"] += 1
            wide += not A.fits_fast_path(a, b)
    # the file covers every branch: fast, wide, domain and overflow
    assert kinds["ok"] > 300 and kinds["labs/MathDomain"] >= 10 and kinds["labs/MathOverflow"] >= 10
    assert wide >= 100


def test_math_vectors_regenerate_identically(vectors_dir):
    """The generator is deterministic: same seed, same 500 cases as the committed file."""
    assert A.gen_math_vectors(500, SEED) == json.loads((vectors_dir / "math_vectors.json").read_text())


# ------------------------------------------------------------------------------------ identities
def test_floor_ceil_identities():
    """10k random triples: floor/ceil equal exact rational floor/ceil on both paths; Daml's
    half-even-then-correct ``floorDiv`` equals Python ``//``."""
    rng = random.Random(SEED)
    for _ in range(10_000):
        a = rng.randrange(0, 10 ** rng.randint(1, 38))
        b = rng.randrange(0, 10 ** rng.randint(1, 38))
        c = rng.randrange(1, 10 ** rng.randint(1, 28))
        q, r = divmod(a * b, c)
        if q > A.MAX_ATOM or (r and q + 1 > A.MAX_ATOM):
            continue
        assert A.mul_div_floor(a, b, c) == q
        assert A.mul_div_ceil(a, b, c) == q + (1 if r else 0)
        assert A.floor_div_daml(a, c) == a // c == A.floor_div(a, c)
        assert A.ceil_div(a, c) == -(-a // c)
        assert A.sub_floor0(a, b) == max(0, a - b)
    # the edge the Daml formulation exists for: q * c would itself overflow
    assert A.floor_div_daml(A.MAX_ATOM, 2) == A.MAX_ATOM // 2


def test_mul_div_reduced_is_exact():
    """D-1: cancelling the common power of ten changes nothing but the path taken."""
    rng = random.Random(SEED + 1)
    for _ in range(2_000):
        a = rng.randrange(1, 10**22)
        b = rng.randrange(1, 10**13) * 10**12
        c = 10**36
        q, r = divmod(a * b, c)
        assert A.mul_div_reduced("floor", a, b, c) == q
        assert A.mul_div_reduced("ceil", a, b, c) == q + (r > 0)


# ------------------------------------------------------------------------------------ errors
def test_overflow_and_domain():
    """The same error ids, in the same order, as ``Labs.Math``."""
    m = A.MAX_ATOM
    assert _err(A.mul_div_floor, 5, 1, 0).error_id == "labs/MathDomain"          # c = 0
    assert _err(A.mul_div_floor, -1, 5, 3).error_id == "labs/MathDomain"         # negative input
    assert _err(A.mul_div_ceil, 1, -5, 3).error_id == "labs/MathDomain"
    assert _err(A.floor_div, 1, 0).error_id == "labs/MathDomain"
    assert _err(A.pow10, 38).error_id == "labs/MathDomain" and A.pow10(37) == 10**37
    # wide path: the divisor must stay below 10^29 ...
    assert A.mul_div_floor(10**19, 10**19, 10**29 - 1) == 10**38 // (10**29 - 1)
    e = _err(A.mul_div_floor, 10**19, 10**19, 10**29)
    assert e.error_id == "labs/MathDomain" and e.meta.get("path") == "wide"
    # ... and a quotient above 10^38 - 1 is MathOverflow
    assert _err(A.mul_div_floor, m, 2, 1).error_id == "labs/MathOverflow"
    assert _err(A.mul_div_floor, 10**30, 10**30, 10**21).error_id == "labs/MathOverflow"
    # the ceiling may overflow where the floor does not
    assert A.mul_div_floor(m, 2, 2) == m
    assert A.mul_div_ceil(m, 1, 1) == m
    # inputs Daml could not even hold
    assert _err(A.mul_div_floor, m + 1, 1, 1).error_id == "labs/MathOverflow"
    # checked add / sub
    assert _err(A.add_a, m, 1).error_id == "labs/MathOverflow"
    assert _err(A.sub_a, 1, 2).error_id == "labs/NegativeState"
    assert A.add_a(m - 1, 1) == m and A.sub_a(2, 2) == 0


# ------------------------------------------------------------------------------------ units
def test_unit_round_trips():
    """``Labs.Units``: exact shifts both ways; off-grid inputs are refused, never rounded."""
    rng = random.Random(SEED + 2)
    for scale, to_atoms, from_atoms in (
        (6, A.usd_to_atoms, A.atoms_to_usd), (12, A.shares_to_atoms, A.atoms_to_shares),
        (18, A.hours_to_atoms, A.atoms_to_hours), (18, A.wad_to_atoms, A.atoms_to_wad),
        (8, A.answer_to_atoms, A.atoms_to_answer),
    ):
        for _ in range(500):
            a = rng.randrange(0, 10**30)
            d = from_atoms(a)
            assert d.as_tuple().exponent == -scale        # always printed on its full grid
            assert to_atoms(d) == a
    assert A.usd_to_atoms(Decimal("995")) == 995_000_000
    assert str(A.atoms_to_usd(995_000_000)) == "995.000000"
    assert A.answer_to_atoms("3.68") == 368_000_000
    assert A.hours_to_atoms("1000") == 10**21
    assert _err(A.usd_to_atoms, Decimal("1.0000001")).error_id == "labs/OffGrid"
    assert _err(A.answer_to_atoms, "3.123456789").error_id == "labs/OffGrid"
    assert A.round_usd_down("1.2345678") == Decimal("1.234567")
    assert A.round_usd_up("1.2345671") == Decimal("1.234568")
    assert A.view_amount18(Decimal("1.23456789012345")) == Decimal("1.2345678901")   # display truncates


# ------------------------------------------------------------------------------------ pins
def test_price36_and_value_pin():
    """T-ORA-07 / T-MATH-07: price36(3.68) = 3.0912e24; 1e18 hour atoms are worth 3,091,200."""
    p36 = O.price36(A.answer_to_atoms("3.68"), DEFAULT_PARAMS.haircut_bps)
    assert p36 == 3_091_200 * 10**18 == 3_091_200_000_000_000_000_000_000
    assert O.price_per_hour("3.68") == Decimal("3.0912")
    assert P.oracle_value(10**18, p36) == 3_091_200
    assert A.mul_div_reduced("floor", 10**18, p36, 10**36) == 3_091_200
    # the unreduced product needs the wide path with c = 10^36 >= 10^29: MathDomain (D-1)
    assert _err(A.mul_div_floor, 10**18, p36, 10**36).error_id == "labs/MathDomain"


def test_max_borrow_pin():
    """T-LEND-01 / T-MATH-08: 1,000 GPU-hours at 3.68 and LLTV 62.5% -> 1,932,000,000 atoms."""
    r = RefPool()
    r.deposit_senior("senior1", U(10_000))
    r.allocate(U(10_000))
    r.post("borrower1", "p1", 1_000, START + 30 * 86_400)
    assert r.positions["p1"].collateral == 10**21
    assert r.max_borrow("p1") == 1_932_000_000
    # 1e21 x 3.0912e24 = 3.09e45 does not fit in 10^38: the reduced wide path is exercised
    assert not A.fits_fast_path(10**21, 3_091_200 * 10**18)


def test_incentive_constant():
    """T-FLY-21: Morpho's incentive at LLTV 0.625, floor(1e36 / (1e18 - 0.3 (1e18 - lltv)))."""
    lltv = DEFAULT_PARAMS.lltv_wad
    factor = 10**36 // (WAD - 3 * (WAD - lltv) // 10)
    assert factor == INCENTIVE_WAD == 1_126_760_563_380_281_690 == DEFAULT_PARAMS.incentive_wad
    assert factor <= 115 * 10**16
    # the Solidity form gives the same value
    assert 10**36 // (lltv * 3 // 10 + 7 * 10**17) == INCENTIVE_WAD
