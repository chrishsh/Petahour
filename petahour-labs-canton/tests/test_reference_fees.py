"""T-FEE-01..29 on the Python reference pool (ports of the Solidity ``LabsFeesTest``).

The three fee streams of Petahour Labs, all computed inside the pool's single
``PoolLedger_ApplyBatch`` transaction on Canton:

* origination: 50 bps of loan *growth*, paid by the borrower out of the amount drawn, into the
  Labs ``TreasuryLedger`` cash;
* curator fee: 10% of senior gains above a high-water mark, minted as senior shares to the
  treasury book when the vault settles;
* licence: 10 bps a year of the average loan balance (``loanSeconds``), owed to Petahour and
  paid from treasury cash before Labs can take anything out.

Tolerances are the Solidity test's own (BUILD_SPEC c.1); everything else is atom-exact.
"""

from __future__ import annotations

import dataclasses
import random

import pytest

from petahour_canton.config import DAY, DEFAULT_PARAMS, SEED, START, YEAR
from petahour_canton.errors import LabsError
from petahour_canton.reference import pool as P
from petahour_canton.reference.harness import P0, RefPool, U
from petahour_canton.reference.traces import f_lend

LOAN = U(1_000)


def fixture(**kw) -> RefPool:
    return f_lend(RefPool(**kw))


def err(r: RefPool, who: str, tag: str, **args) -> LabsError:
    res = r.attempt(who, tag, **args)
    assert isinstance(res, LabsError), f"{tag} unexpectedly succeeded"
    return res


def lender(r: RefPool) -> int:
    return r.senior_value("senior1")


def crash(r: RefPool) -> P.Fill:
    """The Solidity ``_crash``: an emergency print at 40% of P0, then seize everything."""
    if r.feed.latest is not None and r.feed.latest.as_of >= r.now:
        r.skip(1)
    r.publish("1.47200000", emergency=True)
    return r.liquidate("liquidator1", "borrower1", "p1")


# ------------------------------------------------------------------------------ origination
def test_T_FEE_01_theBorrowerPaysOriginationOutOfTheAmountDrawn():
    r = fixture()
    r.borrow("borrower1", "p1", LOAN)
    assert r.wallet["borrower1"] == U(995) and r.state.treasury.cash == U(5)


def test_T_FEE_02_originationComesFromTheBorrowerNotTheLenders():
    r = fixture()
    before = r.supply_assets()
    r.borrow("borrower1", "p1", LOAN)
    assert r.debt("p1") == U(1_000)
    assert r.supply_assets() == before


def test_T_FEE_03_rollingALoanPaysNoSecondFee():
    r = fixture()
    r.borrow("borrower1", "p1", LOAN)
    r.repay_all("borrower1", "p1")
    f = r.borrow("borrower1", "p1", LOAN)
    assert f.fee == 0 and r.state.treasury.cash == U(5)


def test_T_FEE_04_onlyGrowthInTheLoanPaysOrigination():
    r = fixture()
    r.borrow("borrower1", "p1", LOAN)
    r.repay_all("borrower1", "p1")
    f = r.borrow("borrower1", "p1", LOAN + U(200))
    assert abs(f.fee - U(1)) <= 1 and abs(r.state.treasury.cash - U(6)) <= 1


def test_T_FEE_05_anOriginationFeeAboveTheCapIsRefused():
    dataclasses.replace(DEFAULT_PARAMS, origination_fee_bps=500).validate()
    with pytest.raises(LabsError) as e:
        dataclasses.replace(DEFAULT_PARAMS, origination_fee_bps=501).validate()
    assert e.value.error_id == "labs/InvalidFee"


# ------------------------------------------------------------------------------ curator fee
def test_T_FEE_06_theCuratorEarnsTenPercentOfInterest():
    r = fixture()
    r.borrow("borrower1", "p1", LOAN)
    r.warp(START + YEAR)
    r.settle()
    assert abs(r.curator_value() - U(12)) <= 2
    assert abs(lender(r) - U(10_108)) <= 2


def test_T_FEE_07_quotedPricesAreAlreadyNetOfTheFee():
    r = fixture()
    r.borrow("borrower1", "p1", LOAN)
    r.warp(START + YEAR)
    quoted = lender(r)
    shares = r.senior_shares("senior1")
    preview = P.to_assets(shares, r.w(), r.state.vault, P.FLOOR)
    r.settle()
    assert abs(quoted - lender(r)) <= 1 and abs(quoted - U(10_108)) <= 2
    f = r.redeem_senior("senior1", shares // 2)
    assert abs(f.assetsOut - preview // 2) <= 1


def test_T_FEE_08_aDepositIsNotAGain():
    r = fixture()
    hw = r.state.vault.highWater
    r.deposit_senior("junior1", U(5_000))
    assert r.state.vault.highWater == hw + U(5_000)
    r.settle()
    assert r.state.vault.curatorFeeShares == 0


def test_T_FEE_09_aNewDepositorNeitherPaysNorSharesPastInterest():
    r = fixture()
    r.borrow("borrower1", "p1", LOAN)
    r.warp(START + YEAR)
    r.deposit_senior("senior2", U(1_000))
    assert abs(r.senior_value("senior2") - U(1_000)) <= 2
    assert abs(lender(r) - U(10_108)) <= 3


def test_T_FEE_10_aWithdrawalIsNotALoss():
    """The 12,397,906 pin: 6.00 before, 6.36 of new fee and 0.0379 earned by the first fee shares."""
    r = fixture()
    r.borrow("borrower1", "p1", LOAN)
    r.warp(START + YEAR // 2)
    hw = r.state.vault.highWater
    r.withdraw_senior("senior1", U(1_000))
    assert r.state.vault.highWater < hw
    assert abs(r.curator_value() - U(6)) <= 3
    r.warp(START + YEAR)
    r.settle()
    assert abs(r.curator_value() - 12_397_906) <= 5


def test_T_FEE_11_theLastLenderOutCannotLeaveTheFeeBehind():
    r = fixture()
    r.borrow("borrower1", "p1", LOAN)
    r.warp(START + YEAR)
    r.repay_all("borrower1", "p1")
    r.redeem_senior("senior1", r.senior_shares("senior1"))
    assert abs(r.curator_value() - U(12)) <= 3
    assert abs(r.wallet["senior1"] - U(10_108)) <= 3
    cash = r.state.treasury.cash
    f = r.collect_fees()
    assert r.state.treasury.cash == cash + f.assetsOut and abs(f.assetsOut - U(12)) <= 3


def test_T_FEE_12_aCoveredLossNeitherPaysNorCostsTheCurator():
    r = fixture()
    r.borrow("borrower1", "p1", U(1_932))
    r.warp(START + 30 * DAY)
    gain = r.supply_assets() - U(12_000)       # below the hurdle all interest is senior gain
    crash(r)
    r.settle()
    assert r.state.vault.badDebtCovered > U(100)
    assert abs(r.curator_value() - gain // 10) <= 3
    assert abs(lender(r) - (U(10_000) + gain - gain // 10)) <= 3


def _refill_setup():
    r = fixture()
    r.borrow("borrower1", "p1", U(1_932))
    r.redeem_fl("junior1", r.fl_shares("junior1"))
    crash(r)
    r.settle()
    return r


def test_T_FEE_13_interestThatRefillsASeniorLossPaysNoFee():
    r = _refill_setup()
    mark = r.state.vault.highWater
    assert mark == U(10_000)
    shortfall = mark - r.senior_total()
    r.donate("anyone", shortfall // 2)
    r.settle()
    assert r.state.vault.curatorFeeShares == 0
    r.donate("anyone", shortfall // 2 + U(100))
    r.settle()
    assert abs(r.curator_value() - U(10)) <= 3


def test_T_FEE_14_noFeeWhileTheVaultIsBelowItsMark():
    r = _refill_setup()
    hw = r.state.vault.highWater
    assert r.senior_total() < hw
    r.settle()
    assert r.state.vault.curatorFeeShares == 0 and r.state.vault.highWater == hw


def test_T_FEE_15_aFeeRecipientOffTheAllowListCannotBlockDepositors():
    r = fixture()
    r.ineligible = {"treasury"}
    r.borrow("borrower1", "p1", LOAN)
    r.warp(START + YEAR)
    r.withdraw_senior("senior1", U(100))
    r.deposit_senior("senior2", U(100))
    r.settle()
    assert r.state.vault.curatorFeeShares > 0


def test_T_FEE_16_aCuratorFeeAboveTheCapIsRefused():
    dataclasses.replace(DEFAULT_PARAMS, curator_fee_bps=5_000).validate()
    with pytest.raises(LabsError) as e:
        dataclasses.replace(DEFAULT_PARAMS, curator_fee_bps=5_001).validate()
    assert e.value.error_id == "labs/InvalidFee"


def curator_fuzz_case(rng: random.Random):
    """``testFuzz_theCuratorTakesExactlyItsShare``: loan in [1, 1,900], elapsed in [1 h, 730 d]."""
    r = fixture()
    loan = rng.randint(U(1), U(1_900))
    elapsed = rng.randint(3_600, 730 * DAY)
    r.borrow("borrower1", "p1", loan)
    r.skip(elapsed)
    gain = r.supply_assets() - U(12_000)
    r.settle()
    return r, gain


@pytest.mark.parametrize("n", [200])
def test_T_FEE_17_testFuzz_theCuratorTakesExactlyItsShare(n):
    """Seeded cases (5,000 in the heavy run). Interest is below the senior hurdle for these
    loans, so all of it is senior gain: the curator gets gain / 10 within 3 atoms, and the
    tranches still add up to the pool."""
    rng = random.Random(SEED + 17)
    for _ in range(n):
        r, gain = curator_fuzz_case(rng)
        assert abs(r.curator_value() - gain // 10) <= 3
        w = r.w()
        assert w.senior + w.firstLoss == w.pool
        assert abs(r.curator_value() + lender(r) - (w.senior)) <= 3


@pytest.mark.heavy
def test_T_FEE_17_heavy_5000():
    test_T_FEE_17_testFuzz_theCuratorTakesExactlyItsShare(5_000)


# ------------------------------------------------------------------------------ licence
def test_T_FEE_18_theLicenceIsTenBasisPointsOfAverageLoans():
    r = fixture()
    r.borrow("borrower1", "p1", LOAN)
    r.warp(START + YEAR)
    assert r.licence_due() == U(1)


def test_T_FEE_19_theLicenceFollowsTheBalanceOverTime():
    r = fixture()
    r.borrow("borrower1", "p1", LOAN)
    r.warp(START + 73 * DAY)
    r.repay_all("borrower1", "p1")
    r.warp(START + 146 * DAY)
    assert r.licence_due() == 200_000                    # 0.20 exactly
    r.publish(P0)                                        # the oracle went stale meanwhile
    r.borrow("borrower1", "p1", LOAN * 3 // 2)
    r.warp(START + 219 * DAY)
    assert abs(r.licence_due() - 500_000) <= 1           # 0.50 (+-1 atom)


def test_T_FEE_20_payingTheLicenceSendsCashToPetahour():
    r = fixture()
    r.borrow("borrower1", "p1", LOAN)
    r.warp(START + YEAR)
    f = r.pay_licence()
    assert f.assetsOut == U(1) and r.wallet["petahour"] == U(1)
    assert r.state.treasury.licencePaid == U(1) and r.licence_due() == 0


def test_T_FEE_21_anyoneCanTriggerTheLicencePayment():
    r = fixture()
    r.borrow("borrower1", "p1", LOAN)
    r.warp(START + YEAR)
    r.pay_licence("anyone")
    assert r.wallet["petahour"] == U(1)
    res = r.batch([P.Item("", P.Op.make("HkPayLicence"))])  # the batcher's housekeeping form
    assert res.outcomes[0].fill.assetsOut == 0 and r.wallet["petahour"] == U(1)   # second call pays 0


def _six_years():
    r = fixture()
    r.borrow("borrower1", "p1", LOAN)
    r.warp(START + 6 * YEAR)
    return r


def test_T_FEE_22_theLicencePaysWhatCashAllowsAndTheRestStaysDue():
    r = _six_years()
    assert r.licence_due() == U(6) and r.state.treasury.cash == U(5)
    f = r.pay_licence()
    assert f.assetsOut == U(5) and r.licence_due() == U(1) and r.state.treasury.cash == 0


def test_T_FEE_23_labsCannotTakeMoneyOutAheadOfTheLicence():
    r = _six_years()
    r.pay_licence()
    e = err(r, "treasury", "OpTreasuryWithdraw", assets="0.000001")
    assert e.error_id == "labs/LicenceUnpaid" and e.meta["due"] == "1000000"


def test_T_FEE_24_aWithdrawalPaysTheLicenceFirst():
    r = fixture()
    r.borrow("borrower1", "p1", LOAN)
    r.warp(START + YEAR)
    assert r.licence_due() == U(1) and r.state.treasury.cash == U(5)
    r.treasury_withdraw(U(4))
    assert r.wallet["petahour"] == U(1) and r.wallet["treasury"] == U(4)
    assert r.state.treasury.cash == 0 and r.licence_due() == 0


def test_T_FEE_25_onlyLabsAdminCanWithdraw():
    r = fixture()
    assert err(r, "senior1", "OpTreasuryWithdraw", assets="1.000000").error_id == "labs/NotTreasury"


def test_T_FEE_26_curatorSharesTurnIntoCashForTheTreasury():
    r = fixture()
    r.borrow("borrower1", "p1", LOAN)
    r.warp(START + YEAR)
    r.settle()
    r.repay_all("borrower1", "p1")
    value, cash = r.curator_value(), r.state.treasury.cash
    f = r.collect_fees()
    assert r.state.vault.curatorFeeShares == 0
    assert f.assetsOut == value and r.state.treasury.cash == cash + value


def test_T_FEE_27_theTreasuryCanOnlyBeBoundOnce():
    """Kernel half: there is one treasury book per pool state, threaded through every batch,
    and its identity is a config field (no rebind op exists in ``IntentOp``)."""
    r = fixture()
    for _ in range(10):
        r.settle()
    assert isinstance(r.state.treasury, P.TreasuryState)
    assert not any(tag.lower().startswith(("opbind", "opsettreasury")) for tag in P.OP_CLASS)


def test_T_FEE_28_aLicenceAboveTheCapIsRefused():
    dataclasses.replace(DEFAULT_PARAMS, licence_bps=100).validate()
    with pytest.raises(LabsError) as e:
        dataclasses.replace(DEFAULT_PARAMS, licence_bps=101).validate()
    assert e.value.error_id == "labs/InvalidLicence"


def test_T_FEE_29_feesCreateNoRoleBetweenTheEntities():
    """Kernel half: Petahour only ever *receives* (licence payouts); no op is accepted from it."""
    r = fixture()
    r.borrow("borrower1", "p1", LOAN)
    r.warp(START + YEAR)
    for tag, args in (("OpTreasuryWithdraw", {"assets": "1.000000"}), ("OpCuratorAllocate", {"assets": "1.000000"})):
        e = err(r, "petahour", tag, **args)
        assert e.error_id in ("labs/NotTreasury", "labs/NotCurator")
    r.pay_licence()
    assert r.wallet["petahour"] == U(1)
