"""T-LEND-01..17 on the Python reference pool (ports of the Solidity ``LendingTest``).

Canton/Daml concept: on Canton every action is a ``PoolIntent`` applied by the batcher inside
``PoolLedger_ApplyBatch``. ``RefPool.submit`` runs exactly that algorithm with a one-item Strict
batch, so each test below reads like the Solidity test it ports but exercises the Canton code
path (``reference.pool.apply_batch`` -> ``step``). Tests that are about Daml authorisation
(who may exercise which choice) are pinned here at the level the pure kernel can see them
(eligibility, owner and role checks); the Daml-only half lives in ``Test.Lending``.

Fixture F-LEND: senior1 10,000; junior1 2,000; allocate 12,000; borrower1 posts 1,000 GPU-h
(30-day receipt) as position p1. TCPI 3.68, haircut 84%, LLTV 62.5%.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from petahour_canton.atoms import hours_to_atoms, mul_div_ceil
from petahour_canton.config import DAY, START, WAD, YEAR
from petahour_canton.errors import LabsError
from petahour_canton.reference import pool as P
from petahour_canton.reference.harness import RefPool, U
from petahour_canton.reference.oracle import price36
from petahour_canton.reference.traces import f_lend


def fixture(**kw) -> RefPool:
    return f_lend(RefPool(**kw))


def err(r: RefPool, who: str, tag: str, **args) -> LabsError:
    res = r.attempt(who, tag, **args)
    assert isinstance(res, LabsError), f"{tag} unexpectedly succeeded"
    return res


def test_T_LEND_01_borrowUpToLltv():
    r = fixture()
    assert r.max_borrow("p1") == 1_932_000_000
    f = r.borrow("borrower1", "p1", U(1_932))
    assert f.fee == U("9.66") and f.assetsOut == U("1922.34")
    assert r.wallet["borrower1"] == U("1922.34") and r.state.treasury.cash == U("9.66")


def test_T_LEND_02_cannotBorrowAboveLltv():
    r = fixture()
    seq = r.state.batchSeq
    e = err(r, "borrower1", "OpBorrow", positionId="p1", assets="1932.000001", maxFee="1932.000001")
    assert e.error_id == "labs/InsufficientCollateral"
    assert r.state.batchSeq == seq                     # Strict: nothing changed


def test_T_LEND_03_interestAccruesToSeniorVault():
    r = fixture()
    r.borrow("borrower1", "p1", U(1_000))
    tsa0 = P.view_sa(r.state.market, r.p, r.now)
    r.warp(START + YEAR)
    assert r.debt("p1") == U("1120.000000")
    assert P.view_sa(r.state.market, r.p, r.now) - tsa0 == U(120)          # market supply: exact
    assert abs(r.supply_assets() - U(12_120)) <= 2                         # vault's shares: Solidity's +-2


def test_T_LEND_04_repayAndWithdrawCollateral():
    r = fixture()
    r.borrow("borrower1", "p1", U(1_000))
    r.warp(START + YEAR)
    r.repay_all("borrower1", "p1")
    pos = r.positions["p1"]
    assert pos.borrowShares == 0 and r.debt("p1") == 0
    r.withdraw_collateral("borrower1", "p1", pos.collateral)
    pos = r.positions["p1"]
    assert pos.collateral == 0 and pos.borrowShares == 0 and pos.lots == []
    (lot,) = r.receipts_out["borrower1"]
    assert lot.receipt_id == "rc-p1" and lot.hours == 10**21 and lot.expiry == START + 30 * DAY


def test_T_LEND_05_cannotWithdrawCollateralBackingDebt():
    r = fixture()
    r.borrow("borrower1", "p1", U(1_000))
    # 400 h left would support 400 x 3.0912 x 0.625 = 772.80 < 1,000
    assert P.oracle_value(hours_to_atoms(400), price36(368_000_000)) * 625 // 1000 == U("772.80")
    assert err(r, "borrower1", "OpWithdrawCollateral", positionId="p1", hours="600").error_id == \
        "labs/InsufficientCollateral"


def test_T_LEND_06_healthyPositionCannotBeLiquidated():
    r = fixture()
    r.borrow("borrower1", "p1", U(1_000))
    e = err(r, "liquidator1", "OpLiquidate", borrower="borrower1", positionId="p1", seizeHours="1000",
            maxRepay="2000.000000")
    assert e.error_id == "labs/PositionHealthy"


def test_T_LEND_07_borrowFailsClosedOnStaleOracle():
    r = fixture()
    r.skip(2 * DAY)                                     # age exactly 172,800 s: still fresh
    r.borrow("borrower1", "p1", U(10))
    r.skip(1)
    e = err(r, "borrower1", "OpBorrow", positionId="p1", assets="10.000000", maxFee="10.000000")
    assert e.error_id == "labs/StalePrice" and e.meta["age"] == "172801"


def test_T_LEND_08_nonAllowlistedCannotSupplyOrLiquidate():
    r = fixture()
    r.ineligible = {"outsider"}
    r.borrow("borrower1", "p1", U(1_932))
    r.skip(1)
    r.publish("1.47200000", emergency=True)
    assert err(r, "outsider", "OpSeniorDeposit", assets="100.000000").error_id == "labs/NotEligible"
    assert err(r, "outsider", "OpLiquidate", borrower="borrower1", positionId="p1", seizeHours="10",
               maxRepay="100.000000").error_id == "labs/NotEligible"


def test_T_LEND_09_partialLiquidationRestoresSolvencyPath():
    r = fixture()
    r.borrow("borrower1", "p1", U(1_932))
    r.skip(DAY)
    r.publish("2.94400000", emergency=True)             # -20%: unhealthy
    assert not r.healthy("p1")
    debt0, coll0 = r.debt("p1"), r.positions["p1"].collateral
    seized = coll0 // 2
    f = r.liquidate("liquidator1", "borrower1", "p1", hour_atoms=seized)
    p36 = price36(294_400_000)
    expect = mul_div_ceil(-(-seized * p36 // 10**36), WAD, r.p.incentive_wad)
    assert f.repaid == expect and f.seizedHourAtoms == seized and f.badDebt == 0
    assert r.debt("p1") < debt0 and r.positions["p1"].collateral == coll0 - seized
    assert r.debt("p1") == debt0 - expect


def _crash_after_full_borrow(r: RefPool, answer: str):
    r.borrow("borrower1", "p1", U(1_932))
    r.skip(1)
    r.publish(answer, emergency=True)


def test_T_LEND_10_crash_firstLossProtectsSeniorDepositors():
    r = fixture()
    _crash_after_full_borrow(r, "1.47200000")          # 40% of P0
    senior0, fl0 = r.senior_value("senior1"), r.fl_claim()
    f = r.liquidate("liquidator1", "borrower1", "p1")
    assert 0 < f.badDebt < fl0
    assert abs(r.senior_value("senior1") - senior0) <= 2                 # Solidity tolerance +-2
    assert abs((fl0 - r.fl_claim()) - f.badDebt) <= 2


def test_T_LEND_11_lossBeyondTrancheReachesSenior():
    r = fixture()
    r.withdraw_fl("junior1", U(1_900))                  # first-loss 100 left
    _crash_after_full_borrow(r, "0.36800000")          # 10% of P0
    senior0, fl0 = r.senior_total(), r.fl_claim()
    f = r.liquidate("liquidator1", "borrower1", "p1")
    r.settle()
    assert f.badDebt > fl0 and r.fl_claim() == 0
    assert abs((senior0 - r.senior_total()) - (f.badDebt - fl0)) <= 2


def test_T_LEND_12_coverIsIdempotent():
    r = fixture()
    _crash_after_full_borrow(r, "1.47200000")
    r.liquidate("liquidator1", "borrower1", "p1")
    r.settle()
    v = r.state.vault
    covered, booked = v.badDebtCovered, v.badDebtBooked
    assert booked == r.state.market.badDebtTotal > 0
    r.settle()
    assert (r.state.vault.badDebtCovered, r.state.vault.badDebtBooked) == (covered, booked)


def test_T_LEND_13_vaultWithdrawPullsFromMarket():
    r = fixture()
    assert r.state.vault.idle == 0
    tsa = r.state.market.tSA
    f = r.withdraw_senior("senior1", U(500))
    assert f.assetsOut == U(500) and r.wallet["senior1"] == U(500)
    assert r.state.vault.idle == 0 and r.state.market.tSA == tsa - U(500)


def test_T_LEND_14_theCuratorCanBringMoneyBackFromTheMarket():
    r = fixture()
    idle = r.state.vault.idle
    r.deallocate(U(1_000))
    assert r.state.vault.idle == idle + U(1_000)


def test_T_LEND_15_onlyTheCuratorMovesMoneyToAndFromTheMarket():
    r = fixture()
    for tag in ("OpCuratorAllocate", "OpCuratorDeallocate"):
        assert err(r, "senior1", tag, assets="1.000000").error_id == "labs/NotCurator"


def test_T_LEND_16_vaultSharesAreRestricted():
    """Kernel half: a frozen party can neither deposit nor borrow; nobody can spend another
    holder's shares (the Daml half, ``HoldingOffer_Accept`` by an outsider, is in Test.Lending)."""
    r = fixture()
    r.ineligible = {"senior1"}
    assert err(r, "senior1", "OpSeniorDeposit", assets="1.000000").error_id == "labs/NotEligible"
    r.ineligible = set()
    sh = r.senior_shares("senior1")
    e = err(r, "senior2", "OpSeniorRedeem", shares=str(Decimal(sh) / 10**12), holdingsOwner="senior1")
    assert e.error_id == "labs/CashInputMismatch"
    assert err(r, "senior2", "OpSeniorRedeem", shares="1.000000000000").error_id == "labs/ExceededMaxRedeem"


def test_T_LEND_17_onlyTheTrancheCanMoveFirstLossMoney():
    """Kernel half: first-loss shares move only for their owner, and Labs' co-investment only for
    the treasury (``PoolLedger_ApplyBatch`` controller rules are Daml-only, Test.Lending)."""
    r = fixture()
    sh = r.fl_shares("junior1")
    assert err(r, "senior1", "OpFirstLossRedeem", shares="1.000000000000",
               holdingsOwner="junior1").error_id == "labs/CashInputMismatch"
    assert err(r, "junior1", "OpTreasuryRedeemFirstLoss", shares="1.000000000000").error_id == "labs/NotTreasury"
    assert r.fl_shares("junior1") == sh
