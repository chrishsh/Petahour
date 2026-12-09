"""The financial model, checked by *running* the reference pool (``reference.model``).

* ``first_loss_return``: the spreadsheet line (12% - 1.2% - loss - 0.87 x 8%) / 0.13.
* ``model_cases``: the four F-BOOK years (T-FLY-01..04) simulated batch by batch.
* ``crash_table``: 500 positions drawn to 98% of their limits, then a TCPI fall of 31..60%,
  liquidated 100 items per batch, exactly as the Canton batcher would (T-FLY-19/20, N31).
* ``solve_emergency_answer``: the inverse problem by bisection on Numeric 8 answers.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from petahour_canton.reference import model as M
from petahour_canton.reference.harness import U

CENT = U("0.01")


def test_first_loss_return_closed_form():
    # 284 / 1,300 = 21.846%: the pins mix rounding (2,185 rounds, 2,953 floors), hence +-1 bp
    assert M.first_loss_return("0.01") == Decimal(284) / Decimal(1_300)
    for loss, bps in (("0.01", 2_185), ("0.03", 646), ("0.005", 2_569), ("0", 2_953)):
        assert abs(M.first_loss_return(loss) * 10_000 - bps) <= 1


def test_model_cases():
    """2,185 / 646 / 2,569 bps (+-1) and first-loss left 284 / 84 / 334 / 384 (losses +-0.01)."""
    cases = M.model_cases()
    want = {"base": (100, 2_185, 284), "bear": (300, 646, 84), "bull": (50, 2_569, 334), "noloss": (0, 2_953, 384)}
    for name, (loss_bps, ret, left) in want.items():
        c = cases[name]
        assert abs(c.bad_debt - M.LOANS * loss_bps // 10_000) <= CENT, name
        assert abs(c.return_bps - ret) <= 1, name
        assert abs(c.left - U(left)) <= CENT, name
        assert abs(c.curator - M.CURATOR) <= 3, name
        assert abs(c.senior - (M.SENIOR + M.SENIOR_YIELD)) <= 3, name
        assert abs(c.first_loss - c.expected_first_loss) <= 3, name
        # the simulation agrees with the closed form to the basis point
        closed = int(M.first_loss_return(Decimal(c.bad_debt) / M.LOANS) * 10_000)
        assert abs(c.return_bps - closed) <= 1, name


@pytest.fixture(scope="module")
def crash_rows():
    return {str(r.fall): r for r in M.crash_table()}


def test_crash_table(crash_rows):
    rows = crash_rows
    assert list(rows) == ["0.31", "0.35", "0.40", "0.50", "0.60"]
    losses = [rows[k].loss for k in rows]
    assert losses == sorted(losses) and len(set(losses)) == 5, "loss grows with the fall"
    for r in rows.values():
        assert r.positions == 500
    # 40%: 13.06% of the loans (+-0.2% relative), first-loss used up, seniors lose < 0.1%
    r40 = rows["0.40"]
    pin = M.LOANS * 1_306 // 10_000
    assert abs(r40.loss - pin) <= pin * 2 // 1_000
    assert r40.first_loss_left == 0 and -Decimal("0.001") < r40.senior_change < 0
    # 60%: about 42.0%; seniors -33.4%
    r60 = rows["0.60"]
    pin = M.LOANS * 420 // 1_000
    assert abs(r60.loss - pin) <= pin * 2 // 1_000
    assert abs(r60.senior_change + Decimal("0.334")) < Decimal("0.001")
    # 31% and 35%: first-loss absorbs everything, seniors are untouched
    for k in ("0.31", "0.35"):
        r = rows[k]
        assert r.loss < M.FIRST_LOSS and r.senior_change >= 0
        # first-loss left + loss = capital + the one second of first-loss interest before the print
        assert 0 <= r.first_loss_left + r.loss - M.FIRST_LOSS <= 20
    assert rows["0.31"].loss < U(10)            # 31% is about where the 98% book starts to lose
    assert abs(rows["0.50"].loss_frac - Decimal("0.2755")) < Decimal("0.001")


def test_crash_table_matches_one_big_position(crash_rows):
    """Splitting the book into 500 positions changes the loss only by rounding (< 0.001%)."""
    single = M.loss_at(int(Decimal(M.P0_ATOMS) * Decimal("0.6")))
    assert abs(crash_rows["0.40"].loss - single) * 100_000 < M.LOANS


def test_solve_emergency_answer():
    """The largest answer losing at least 13.06% is just below 60% of P0, and it is tight:
    one Numeric 8 atom higher loses less than the target."""
    target = Decimal("0.1306")
    text = M.solve_emergency_answer(target)
    atoms = int(text.replace(".", ""))
    want = int(target * M.LOANS)
    assert M.loss_at(atoms) >= want > M.loss_at(atoms + 1)
    assert abs(atoms - M.P0_ATOMS * 60 // 100) < M.P0_ATOMS // 1_000          # within 0.1% of 2.208
    assert M.solve_emergency_answer(0) == M.answer_text(M.P0_ATOMS)           # no loss needs no fall
    with pytest.raises(ValueError):
        M.solve_emergency_answer("1.5")              # more than was lent
