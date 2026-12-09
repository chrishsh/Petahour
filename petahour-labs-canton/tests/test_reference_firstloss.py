"""T-FLY-01..39 on the Python reference pool (ports of the Solidity ``FirstLossYieldTest``).

The model: 87% senior capital earning a capped 8% (the hurdle), 13% first-loss capital that
takes losses first and keeps whatever is left of the 12% loan interest after the 10% curator
fee and the senior yield. On Canton the senior vault and the first-loss tranche are one merged
``PoolLedger`` (no ``bind`` step exists), and the waterfall is recomputed on every batch, so a
loss lands the moment the liquidation that causes it is applied.

Fixture F-BOOK (unless noted): senior1 8,700; junior1 1,300; allocate 10,000; borrower1 posts
6,500 GPU-h and borrows all 10,000. Tolerances are those of the Solidity test (BUILD_SPEC c.1).
"""

from __future__ import annotations

import copy
import dataclasses
import random

import pytest

from petahour_canton.atoms import atoms_to_hours, atoms_to_shares
from petahour_canton.config import DAY, DEFAULT_PARAMS, INCENTIVE_WAD, SEED, START, WAD, YEAR
from petahour_canton.errors import LabsError
from petahour_canton.reference import model as M
from petahour_canton.reference import pool as P
from petahour_canton.reference.harness import P0, RefPool, U
from petahour_canton.reference.traces import f_book, f_lend

SENIOR, FIRST_LOSS, LOANS, SENIOR_YIELD = M.SENIOR, M.FIRST_LOSS, M.LOANS, M.SENIOR_YIELD
CENT = U("0.01")


def book(**kw) -> RefPool:
    return f_book(RefPool(), **kw)


def lose(r: RefPool, loss: int, hours: int = M.BOOK_HOURS) -> P.Fill:
    """The Solidity ``_loseOnLiquidation`` (a new print needs a later ``asOf``, hence the 1 s)."""
    if r.feed.latest is not None and r.feed.latest.as_of >= r.now:
        r.skip(1)
    return M.lose_on_liquidation(r, loss, hours=hours)


def err(r: RefPool, who: str, tag: str, **args) -> LabsError:
    res = r.attempt(who, tag, **args)
    assert isinstance(res, LabsError), f"{tag} unexpectedly succeeded"
    return res


def lender(r: RefPool) -> int:
    return r.senior_value("senior1")


# ------------------------------------------------------------------------------ the model
def _check_model(loss_bps: int, return_bps: int, left_approx: int):
    c = M.model_case(loss_bps)
    assert abs(c.bad_debt - LOANS * loss_bps // 10_000) <= CENT, "the loss the case calls for"
    assert abs(c.curator - M.CURATOR) <= 3
    assert abs(c.senior - (SENIOR + SENIOR_YIELD)) <= 3
    assert abs(c.first_loss - c.expected_first_loss) <= 3
    assert abs(c.return_bps - return_bps) <= 1
    assert abs(c.left - left_approx) <= CENT
    return c


def test_T_FLY_01_theModelsBaseCase():
    _check_model(100, 2_185, U(284))


def test_T_FLY_02_theModelsBearCase():
    _check_model(300, 646, U(84))


def test_T_FLY_03_theModelsBullCase():
    _check_model(50, 2_569, U(334))


def test_T_FLY_04_theModelWithNoLossesAtAll():
    r = book()
    r.warp(START + YEAR)
    assert abs(lender(r) - (SENIOR + SENIOR_YIELD)) <= 3
    assert abs(r.fl_claim() - (FIRST_LOSS + U(384))) <= 3
    assert (U(384) * 10_000 // FIRST_LOSS) == 2_953


def test_T_FLY_05_firstLossMoneyIsLentAndTheTrancheHoldsNone():
    r = RefPool()
    r.deposit_senior("senior1", SENIOR)
    r.deposit_fl("junior1", FIRST_LOSS)
    assert r.state.vault.idle == SENIOR + FIRST_LOSS             # first-loss money lands in idle
    f_book_rest = r
    f_book_rest.allocate(LOANS)
    r.post("borrower1", "p1", M.BOOK_HOURS, START + 400 * DAY)
    r.borrow("borrower1", "p1", LOANS)
    m = r.state.market
    assert r.state.vault.idle == 0 and m.marketCash == 0 and m.tBA == LOANS
    assert not hasattr(r.state, "tranche")                       # no separate tranche cash exists


def test_T_FLY_06_seniorsNeverOutrunTheirYield():
    r = book()
    r.warp(START + 73 * DAY)
    assert abs(lender(r) - (SENIOR + SENIOR_YIELD // 5)) <= 3
    assert lender(r) <= r.senior_total() and r.senior_price() <= r.hurdle() + 1
    r.settle()
    r.warp(START + 146 * DAY)
    assert abs(lender(r) - (SENIOR + SENIOR_YIELD // 5) * 10_160 // 10_000) <= 3, "compounds at settlement"


def test_T_FLY_07_firstLossEarnsNothingBelowTheHurdle():
    r = f_lend(RefPool())
    r.borrow("borrower1", "p1", U(1_000))
    r.warp(START + YEAR)
    assert r.fl_claim() == U(2_000)
    assert abs(r.supply_assets() - r.fl_claim() - U(10_120)) <= 2


def test_T_FLY_08_aThinYearIsMadeUpBeforeFirstLossEarns():
    r = book(loan=U(5_000))                                     # half lent: 540 net against 696
    r.warp(START + YEAR)
    r.settle()
    assert r.fl_claim() == FIRST_LOSS, "year one: nothing for first-loss"
    r.publish(P0)
    r.borrow("borrower1", "p1", U(4_400))
    r.warp(START + YEAR + 30 * DAY)
    assert r.fl_claim() == FIRST_LOSS, "the shortfall comes first"
    r.warp(START + 2 * YEAR)
    assert r.fl_claim() > FIRST_LOSS
    assert abs(lender(r) - SENIOR * 11_664 // 10_000) <= 3      # 8,700 x 1.1664 = 10,147.68
    assert SENIOR * 11_664 // 10_000 == U("10147.68")


def test_T_FLY_09_settledEarningsAreFinalAndUnsettledOnesAreNot():
    r = book()
    r.warp(START + 30 * DAY)
    quoted = r.fl_claim()
    assert quoted > FIRST_LOSS
    r.repay_all("borrower1", "p1")
    twin = copy.deepcopy(r)
    twin.warp(START + 60 * DAY)                                 # nothing lent: seniors catch up
    assert twin.fl_claim() < quoted, "not yet final"
    r.settle()
    r.warp(START + 60 * DAY)
    assert abs(r.fl_claim() - quoted) <= 3, "final once settled"
    # the c.2 pin: a settle at 73 d books 8,700 + 139.20 for the seniors
    s = book()
    s.warp(START + 73 * DAY)
    s.settle()
    assert abs(lender(s) - (SENIOR + U("139.20"))) <= 3


# ------------------------------------------------------------------------------ losses
def test_T_FLY_10_aLossLandsTheMomentTheMarketRecordsIt():
    r = book()
    r.skip(1)          # Canton prints need a strictly later asOf; measure after that second
    before = lender(r)
    f = lose(r, U(500))
    # no settle in between: the view already shows it
    assert abs(lender(r) - before) <= 3, "seniors never see it"
    assert abs(r.fl_claim() - (FIRST_LOSS - U(500))) <= CENT
    assert f.badDebt == r.state.market.badDebtTotal


def test_T_FLY_11_firstLossCannotRunAheadOfALoss():
    """One batch: the liquidation (class 1) is applied before the first-loss redeem (class 5)."""
    r = book()
    r.skip(1)
    lender0 = lender(r)
    debt = r.debt("p1")
    answer = (debt - U(500)) * 100 * INCENTIVE_WAD // WAD * 10_000 // r.p.haircut_bps // M.BOOK_HOURS
    r.publish(M.answer_text(answer), emergency=True)
    pos = r.positions["p1"]
    liq = r.item("liquidator1", "OpLiquidate", borrower="borrower1", positionId="p1",
                 seizeHours=atoms_to_hours(pos.collateral), maxRepay=P.usd(debt))
    red = r.item("junior1", "OpFirstLossRedeem", shares=atoms_to_shares(r.fl_shares("junior1")))
    with pytest.raises(LabsError) as e:                         # out of class order: whole batch fails
        r.batch([red, liq])
    assert e.value.error_id == "labs/BatchOrderViolation"
    res = r.batch([liq, red])
    assert abs(res.outcomes[1].fill.assetsOut - (FIRST_LOSS - U(500))) <= CENT
    assert abs(lender(r) - lender0) <= 3, "and the seniors did not pay for the exit"


def test_T_FLY_12_nobodyCanBuySeniorSharesAtADiscountAfterALoss():
    r = book()
    lose(r, U(500))
    r.deposit_senior("senior2", U(1_000))
    r.settle()
    f = r.redeem_senior("senior2", r.senior_shares("senior2"))
    assert f.assetsOut <= U(1_000)


def test_T_FLY_13_aLossBeyondFirstLossReachesSeniors():
    r = book()
    lose(r, U(500))
    assert abs(r.fl_claim() - U(800)) <= CENT
    r = book()
    lose(r, U(2_000))
    assert r.fl_claim() == 0
    assert abs(lender(r) - U(8_000)) <= CENT
    r.settle()
    assert r.state.vault.badDebtCovered == FIRST_LOSS


def test_T_FLY_14_newFirstLossMoneyDoesNotInheritAnOldLoss():
    r = book()
    lose(r, U(2_000))
    r.deposit_fl("senior2", U(500))
    assert abs(r.fl_value("senior2") - U(500)) <= 1
    assert r.fl_value("junior1") == 0
    r2 = book()
    lose(r2, U(2_000))
    r2.clear_worthless()
    r2.deposit_fl("senior2", U(1_000))
    assert abs(r2.fl_value("senior2") - U(1_000)) <= 1


def test_T_FLY_15_anyoneCanClearSharesThatAreWorthNothing():
    r = book()
    lose(r, U(2_000))
    r.clear_worthless("anyone")
    v = r.state.vault
    assert v.flGeneration == 1 and v.flSupply == 0
    r.deposit_fl("senior2", U(500))
    assert r.fl_shares("senior2") == U(500) * 10**6           # new money starts at the launch price
    assert abs(r.fl_value("senior2") - U(500)) <= 1


def test_T_FLY_16_sharesWithValueCannotBeCleared():
    r = book()
    assert err(r, "anyone", "OpClearWorthless").error_id == "labs/StillHasValue"
    assert r.fl_shares("junior1") > 0


def test_T_FLY_17_clearingCannotMoveALossBackOntoSeniors():
    r = book()
    lose(r, U(2_000))
    before = lender(r)
    assert abs(before - (SENIOR - U(700))) <= CENT
    r.clear_worthless()                                         # nobody has settled yet
    assert abs(lender(r) - before) <= 3
    assert r.state.vault.badDebtCovered == FIRST_LOSS


def test_T_FLY_18_nothingForFirstLossUntilSeniorsRecoverALossTheyTook():
    r = book()
    lose(r, U(2_000))
    r.deposit_fl("senior2", U(500))
    r.donate("anyone", U(100))                                  # far short of the 700 lost
    assert abs(r.fl_claim() - U(500)) <= 1


def _crash_full_book(keep_pct: int):
    """Returns the pool and (lender, first-loss) just before the crash. The print needs a later
    asOf than the launch print, so one second of interest accrues first (Solidity has none):
    the Solidity identities are checked against the values of that second."""
    r = book(hours=M.CRASH_HOURS)
    r.skip(1)
    pre = (r.senior_total(), r.fl_claim())     # gross senior (lender + the curator's pending fee)
    r.publish(M.answer_text(M.P0_ATOMS * keep_pct // 100), emergency=True)
    r.liquidate("liquidator1", "borrower1", "p1")
    return r, pre


def test_T_FLY_19_atTheModelsRatioAFortyPercentCrashIsAllButCovered():
    r, (lender0, fl0) = _crash_full_book(60)
    loss = r.state.market.badDebtTotal
    assert abs(loss - LOANS * 1_306 // 10_000) <= LOANS * 1_306 // 10_000 * 2 // 1_000   # 13.06% +-0.2% rel
    assert r.fl_claim() == 0
    assert abs(lender(r) - (lender0 - (loss - fl0))) <= 3      # seniors lose only the last sliver
    assert SENIOR - lender(r) < SENIOR // 1_000                 # under 0.1% of senior capital


def test_T_FLY_20_atTheModelsRatioASixtyPercentCrashReachesSeniors():
    r, (lender0, fl0) = _crash_full_book(40)
    loss = r.state.market.badDebtTotal
    assert abs(loss - LOANS * 420 // 1_000) <= LOANS * 420 // 1_000 * 2 // 1_000
    assert r.fl_claim() == 0
    assert abs(lender(r) - (lender0 - (loss - fl0))) <= 3      # seniors lose the rest
    assert abs((SENIOR - lender(r)) * 1_000 // SENIOR - 334) <= 2  # seniors -33.4%


def test_T_FLY_21_theIncentiveFollowsMorphosFormula():
    lltv = DEFAULT_PARAMS.lltv_wad
    factor = 10**36 // (lltv * 3 // 10 + 7 * 10**17)
    assert INCENTIVE_WAD == min(factor, 115 * 10**16) == 1_126_760_563_380_281_690


def test_T_FLY_22_theAdvanceIsUnchangedByTheSplit():
    assert DEFAULT_PARAMS.haircut_bps * DEFAULT_PARAMS.lltv_wad // WAD == 5_250
    for senior, fl in ((U(8_700), U(1_300)), (U(5_000), U(5_000)), (U(10_000), 0)):
        r = RefPool()
        r.deposit_senior("senior1", senior)
        if fl:
            r.deposit_fl("junior1", fl)
        r.post("borrower1", "p1", 1_000, START + 30 * DAY)
        assert r.max_borrow("p1") == 1_932_000_000             # 1,000 x 3.68 x 52.5%


# ------------------------------------------------------------------------------ in and out
def test_T_FLY_23_aLateFirstLossInvestorCannotCatchPastEarnings():
    r = book()
    r.warp(START + 182 * DAY)
    earned = r.fl_value("junior1")
    assert earned > FIRST_LOSS
    r.deposit_fl("senior2", U(1_000))
    assert abs(r.fl_value("senior2") - U(1_000)) <= 2
    assert abs(r.fl_value("junior1") - earned) <= 2


def test_T_FLY_24_interestEarnedWithNoFirstLossStaysWithSeniors():
    r = RefPool()
    r.deposit_senior("senior1", LOANS)
    r.allocate(LOANS)
    r.post("borrower1", "p1", M.BOOK_HOURS, START + 400 * DAY)
    r.borrow("borrower1", "p1", LOANS)
    r.warp(START + YEAR)
    value = lender(r)
    assert abs(value - U(11_080)) <= 3
    r.deposit_fl("junior1", FIRST_LOSS)
    assert abs(lender(r) - value) <= 3
    assert abs(r.fl_value("junior1") - FIRST_LOSS) <= 2


def test_T_FLY_25_whenFirstLossLeavesSeniorsKeepEverything():
    r = f_lend(RefPool())
    r.redeem_fl("junior1", r.fl_shares("junior1"))
    r.settle()
    assert r.state.vault.firstLossCapital == 0 and r.fl_claim() == 0


def test_T_FLY_26_dustLeftByTheLastHolderCollectsNothing():
    r = book()
    r.warp(START + YEAR)
    r.repay_all("borrower1", "p1")
    r.settle()
    r.redeem_fl("junior1", r.fl_shares("junior1"))
    assert r.state.vault.firstLossCapital > 0, "rounding did leave dust"
    assert r.fl_claim() == 0, "but nobody is owed it"
    r.settle()
    assert r.state.vault.firstLossCapital == 0, "and it goes back to the seniors"


def test_T_FLY_27_firstLossWaitsForLiquidityLikeAnyLender():
    r = book()
    assert err(r, "junior1", "OpFirstLossWithdraw", assets="1.000000").error_id == "labs/InsufficientLiquidity"


def test_T_FLY_28_firstLossGetsItsEarningsOutOnceLoansAreRepaid():
    r = book()
    r.warp(START + YEAR)
    r.repay_all("borrower1", "p1")
    r.redeem_fl("junior1", r.fl_shares("junior1"))
    assert abs(r.wallet["junior1"] - U(1_684)) <= 3
    r.redeem_senior("senior1", r.senior_shares("senior1"))
    assert abs(r.wallet["senior1"] - U(9_396)) <= 3


def test_T_FLY_29_theNextSeniorAfterTheLastOneLeftStartsClean():
    r = book()
    r.warp(START + YEAR)
    r.repay_all("borrower1", "p1")
    r.redeem_senior("senior1", r.senior_shares("senior1"))
    r.collect_fees()
    assert r.state.vault.seniorSupply == 0
    claim = r.fl_claim()
    r.deposit_senior("senior2", U(1_000))
    assert abs(r.senior_value("senior2") - U(1_000)) <= 2
    assert abs(r.fl_claim() - claim) <= 2
    assert r.state.vault.hurdleIndex == WAD


# ------------------------------------------------------------------------------ fuzz (seeded)
def _fuzz_book(rng: random.Random):
    r = book(loan=rng.randint(U(1_000), LOANS))
    r.warp(START + rng.randint(3_600, 1_000 * DAY))
    r.publish(P0)
    loss = rng.randint(0, r.debt("p1") // 2)
    return r, loss


@pytest.mark.parametrize("n", [100])
def test_T_FLY_30_testFuzz_settlingMovesNobodysMoney(n):
    rng = random.Random(SEED + 30)
    for _ in range(n):
        r, loss = _fuzz_book(rng)
        if loss:
            lose(r, loss)
        lv, fl, sen = lender(r), r.fl_claim(), r.senior_total()
        r.settle()
        assert abs(lender(r) - lv) <= 3 and abs(r.fl_claim() - fl) <= 3 and abs(r.senior_total() - sen) <= 3
        r.settle()
        assert abs(r.fl_claim() - fl) <= 3


@pytest.mark.parametrize("n", [100])
def test_T_FLY_31_testFuzz_theTranchesAlwaysAddUpToThePool(n):
    rng = random.Random(SEED + 31)
    for _ in range(n):
        r, loss = _fuzz_book(rng)
        if rng.random() < 0.5:
            r.settle()
        if loss:
            lose(r, loss)
        w = r.w()
        assert w.senior + w.firstLoss == w.pool


@pytest.mark.heavy
def test_T_FLY_30_31_heavy_5000():
    test_T_FLY_30_testFuzz_settlingMovesNobodysMoney(5_000)
    test_T_FLY_31_testFuzz_theTranchesAlwaysAddUpToThePool(5_000)


# ------------------------------------------------------------------------------ set-up rules
def test_T_FLY_32_theTrancheCanOnlyBeBoundOnce():
    """Structural on Canton: the senior vault and the tranche are one merged ledger state, so
    there is nothing to bind and no op to rebind it."""
    r = book()
    assert {"market", "vault", "treasury"} <= {f.name for f in dataclasses.fields(r.state)}
    assert not any("bind" in tag.lower() for tag in P.OP_CLASS)


def test_T_FLY_33_onlyTheAdminCanBindTheTranche():
    pytest.skip("Daml-only: CreatePool approvals (VoteThreshold / NotMember) live in Labs.Governance; "
                "covered by Test.FirstLoss")


def test_T_FLY_34_aSeniorYieldOutsideTheRangeIsRefused():
    for bad in (0, 10_001):
        with pytest.raises(LabsError) as e:
            dataclasses.replace(DEFAULT_PARAMS, senior_yield_bps=bad).validate()
        assert e.value.error_id == "labs/InvalidYield"
    for ok in (1, 10_000):
        dataclasses.replace(DEFAULT_PARAMS, senior_yield_bps=ok).validate()


# ------------------------------------------------------------------------------ Labs co-investment
def _coinvest_book() -> RefPool:
    r = RefPool()
    r.deposit_senior("senior1", SENIOR)
    r.deposit_fl("junior1", FIRST_LOSS * 3 // 4)
    r.treasury_fund(FIRST_LOSS // 4)
    r.treasury_coinvest(FIRST_LOSS // 4)                       # the model's 25%
    r.allocate(LOANS)
    r.post("borrower1", "p1", M.BOOK_HOURS, START + 400 * DAY)
    r.borrow("borrower1", "p1", LOANS)
    return r


def test_T_FLY_35_labsEarnsItsShareOfTheFirstLossReturn():
    r = _coinvest_book()
    r.warp(START + YEAR)
    assert abs(r.fl_value("treasury") - (FIRST_LOSS // 4 + U(96))) <= 3
    assert abs(r.fl_value("junior1") - (FIRST_LOSS * 3 // 4 + U(288))) <= 3


def test_T_FLY_36_labsTakesItsShareOfALossToo():
    r = _coinvest_book()
    lose(r, U(400))
    assert abs(r.fl_value("treasury") - (FIRST_LOSS // 4 - U(100))) <= CENT


def test_T_FLY_37_labsCannotCoInvestAheadOfTheLicence():
    r = f_lend(RefPool())
    r.borrow("borrower1", "p1", U(1_000))
    r.treasury_withdraw(U(5))                                   # the origination fee was its only cash
    r.warp(START + YEAR)
    e = err(r, "treasury", "OpTreasuryCoInvest", assets="1.000000")
    assert e.error_id == "labs/LicenceUnpaid" and e.meta["due"] == str(U(1))


def test_T_FLY_38_onlyLabsCanMoveItsCoInvestment():
    r = _coinvest_book()
    assert err(r, "junior1", "OpFirstLossRedeem", shares="1.000000000000",
               holdingsOwner="treasury").error_id == "labs/CashInputMismatch"
    assert err(r, "junior1", "OpTreasuryCoInvest", assets="1.000000").error_id == "labs/NotTreasury"
    assert err(r, "junior1", "OpTreasuryRedeemFirstLoss", shares="1.000000000000").error_id == "labs/NotTreasury"


def test_T_FLY_39_coInvestedMoneyComesBackToTheTreasury():
    r = RefPool()
    r.deposit_senior("senior1", SENIOR)
    r.treasury_fund(U(1_000))
    r.treasury_coinvest(U(1_000))
    cash = r.state.treasury.cash
    r.treasury_redeem_fl(r.fl_shares("treasury"))
    assert abs(r.state.treasury.cash - (cash + U(1_000))) <= 1
    # the model's base year: Labs' quarter of the 284 first-loss earnings is 71.00
    r = _coinvest_book()
    r.warp(START + YEAR)
    lose(r, LOANS // 100)
    r.settle()
    cash = r.state.treasury.cash
    f = r.treasury_redeem_fl(r.fl_shares("treasury"))
    assert r.state.treasury.cash == cash + f.assetsOut          # no licence check on the way in
    assert abs(f.assetsOut - (FIRST_LOSS // 4 + U(71))) <= CENT
