"""Pure port of ``Labs.Pool.Logic``: the lending market, the senior vault, the first-loss tranche
and the Labs treasury, in exact integer atoms (BUILD_SPEC b.9).

Canton/Daml concept
-------------------
On EVM these are four contracts calling each other. On Canton they are one *merged ledger*:
a single ``PoolLedger`` contract (signatory ``ops``) holds the aggregate market and vault state,
a ``TreasuryLedger`` holds Labs' cash book, and users' positions and tranche holdings are
separate small contracts. Users never write the ledger directly. They submit ``PoolIntent``
contracts; an off-ledger batcher orders them and one ``PoolLedger_ApplyBatch`` exercise
applies them in sequence, all inside one atomic Daml transaction (single writer, no
contention). The economics of every item are computed by a *pure* function,
``Labs.Pool.Logic.step``, and this module is that function in Python.

Because the Daml code and this module implement the same pure function over the same
integers, every trace in ``tests/vectors/trace_*.json`` must replay field-for-field in Daml
(T-PAR). Rounding directions, the error precedence and even the "virtual shares" offsets are
those of the Solidity contracts (IsolatedLendingMarket, ComputeCreditVault, FirstLossTranche,
LabsTreasury), which in turn follow Morpho Blue and OpenZeppelin ERC-4626.

Units: USD atoms 1e-6, share atoms 1e-12, hour atoms 1e-18, WAD 1e18; times are whole seconds.
"""

from __future__ import annotations

import copy
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from typing import Callable, Dict, List, Optional, Tuple, Union

from ..atoms import (atoms_to_usd, hours_to_atoms, mul_div, mul_div_ceil, mul_div_floor, mul_div_reduced, shares_to_atoms,
                     sub_floor0, usd_to_atoms)
from ..config import BPS, DAY, OFF, ORACLE_SCALE, VA, VS, WAD, YEAR, PoolParams
from ..errors import HARD_ERRORS, LabsError

FLOOR, CEIL = "floor", "ceil"

# ============================================================================================
# State (b.9.3)
# ============================================================================================


@dataclass
class MarketState:
    """The isolated lending market (Morpho Blue style). The vault is its only supplier."""

    tSA: int = 0            # total supply assets
    tSS: int = 0            # total supply shares (== the vault's shares: merged ledger)
    tBA: int = 0            # total borrow assets
    tBS: int = 0            # total borrow shares
    lastAccrual: int = 0
    loanSeconds: int = 0    # loan balance x seconds since launch (licence base)
    badDebtTotal: int = 0
    marketCash: int = 0     # tokens the market holds; invariant marketCash >= tSA - tBA


@dataclass
class VaultState:
    """The senior vault (ComputeCreditVault) and the first-loss tranche's book."""

    idle: int = 0
    seniorSupply: int = 0       # senior share atoms, curator fee shares included
    curatorFeeShares: int = 0   # of which held in the treasury book
    firstLossCapital: int = 0
    highWater: int = 0
    hurdleIndex: int = WAD
    lastSettled: int = 0
    badDebtBooked: int = 0
    badDebtCovered: int = 0
    flSupply: int = 0
    flGeneration: int = 0


@dataclass
class TreasuryState:
    """LabsTreasury: origination fees, collected curator fees, co-investment cash."""

    cash: int = 0
    licencePaid: int = 0


@dataclass
class Lot:
    """A pledged receipt (``PledgedLot``): provenance travels with the collateral."""

    receipt_id: str
    hours: int                  # hour atoms (1e18 per GPU-hour)
    expiry: int
    passport_id: str = ""
    sku: str = "B200"
    bailment_hash: str = ""


@dataclass
class PositionState:
    """A ``LoanPosition`` (one per borrower and positionId)."""

    owner: str = ""
    borrowShares: int = 0
    collateral: int = 0         # hour atoms
    feePaidUpTo: int = 0
    lots: List[Lot] = field(default_factory=list)


@dataclass
class Holdings:
    """The ``TrancheHolding`` contracts, aggregated: senior shares per owner and first-loss
    shares per (owner, generation). A generation is bumped by ``OpClearWorthless``."""

    senior: Dict[str, int] = field(default_factory=dict)
    first_loss: Dict[Tuple[str, int], int] = field(default_factory=dict)

    def fl(self, owner: str, generation: int) -> int:
        return self.first_loss.get((owner, generation), 0)


@dataclass
class PoolState:
    market: MarketState
    vault: VaultState
    treasury: TreasuryState
    holdings: Holdings = field(default_factory=Holdings)
    batchSeq: int = 0
    lastBatchAt: int = 0


def new_pool(start: int) -> PoolState:
    """A freshly created pool: hurdle index at WAD, clocks at ``start``."""
    return PoolState(MarketState(lastAccrual=start), VaultState(lastSettled=start), TreasuryState(), Holdings(), 0, start)


@dataclass(frozen=True)
class Waterfall:
    pool: int
    absorbed: int
    mark: int
    fee: int
    excess: int
    firstLoss: int
    senior: int


@dataclass(frozen=True)
class Quote:
    """``Labs.Oracle.Quote``: ``price36 = answerAtoms * haircutBps * 10^12`` (Solidity ``price()``)."""

    answer: int                 # 1e-8 atoms
    as_of: int
    price36: int
    emergency: bool = False
    round_id: int = 0


@dataclass(frozen=True)
class Rejection:
    """Soft failure of one item (``Labs.Errors.Rejection``)."""

    error_id: str
    meta: Tuple[Tuple[str, str], ...] = ()

    @property
    def meta_dict(self) -> Dict[str, str]:
        return dict(self.meta)

    @staticmethod
    def of(exc: LabsError) -> "Rejection":
        return Rejection(exc.error_id, tuple(sorted(exc.meta.items())))

    @property
    def hard(self) -> bool:
        return self.error_id in HARD_ERRORS


# ============================================================================================
# Intents (b.9.9)
# ============================================================================================

OP_CLASS = {
    "OpRepay": 0, "OpPostCollateral": 0,
    "OpLiquidate": 1,
    "OpSeniorDeposit": 2, "OpFirstLossDeposit": 2, "OpDonate": 2, "OpTreasuryCoInvest": 2, "OpTreasuryFund": 2,
    "OpCuratorAllocate": 2,
    "OpWithdrawCollateral": 3, "OpCuratorDeallocate": 3,
    "OpBorrow": 4,
    "OpSeniorWithdraw": 5, "OpSeniorRedeem": 5, "OpFirstLossWithdraw": 5, "OpFirstLossRedeem": 5,
    "OpTreasuryRedeemFirstLoss": 5, "OpTreasuryWithdraw": 5, "OpCollectCuratorFees": 5,
    "OpSettle": 6, "OpPayLicence": 6, "OpClearWorthless": 6,
    "HkSettle": 6, "HkPayLicence": 6, "HkClearWorthless": 6, "HkBurnStale": 6,
}
CLASS_NAMES = ["ClsCure", "ClsLiquidation", "ClsDeposit", "ClsRelease", "ClsBorrow", "ClsRedeem", "ClsHousekeeping"]


@dataclass(frozen=True)
class Op:
    """An ``IntentOp`` (or a ``Housekeeping`` value): the constructor tag and its fields, with
    amounts as Decimal text on their grid exactly as in Daml (USD 6 dp, shares 12, hours 18)."""

    tag: str
    args: Tuple[Tuple[str, object], ...] = ()

    @staticmethod
    def make(tag: str, **args) -> "Op":
        return Op(tag, tuple(sorted(args.items())))

    def get(self, key: str, default=None):
        return dict(self.args).get(key, default)

    def to_json(self) -> dict:
        out = {"tag": self.tag}
        for k, v in self.args:
            if isinstance(v, list):
                out[k] = [x.to_json() if hasattr(x, "to_json") else x for x in v]
            else:
                out[k] = str(v) if isinstance(v, (Decimal, int)) and not isinstance(v, bool) else v
        return out


@dataclass(frozen=True)
class Receipt:
    """A ``WarehouseReceipt`` handed to ``OpPostCollateral`` (the gathered contract data)."""

    receipt_id: str
    owner: str
    hours: Decimal
    expiry: int
    sku: str = "B200"
    passport_id: str = "pp-0001"
    bailment_hash: str = ""

    def to_json(self) -> dict:
        return {"receiptId": self.receipt_id, "owner": self.owner, "hours": str(self.hours), "expiry": self.expiry,
                "sku": self.sku, "passportId": self.passport_id}


@dataclass(frozen=True)
class Item:
    """One batch item. ``requester`` is empty for housekeeping."""

    requester: str
    op: Op
    intent_id: str = ""
    requested_at: Optional[int] = None
    deadline: Optional[int] = None

    @property
    def housekeeping(self) -> bool:
        return self.op.tag.startswith("Hk")


@dataclass
class Fill:
    """``FillOutcome`` plus the effects the Daml ``PoolIntent_Fill`` would perform (the plan)."""

    assetsIn: int = 0
    assetsOut: int = 0
    refund: int = 0
    sharesMinted: int = 0
    sharesBurned: int = 0
    fee: int = 0
    repaid: int = 0
    badDebt: int = 0
    seizedHourAtoms: int = 0
    payouts: List[Tuple[str, int]] = field(default_factory=list)
    released: List[Lot] = field(default_factory=list)

    def outcome_json(self) -> dict:
        keys = ["assetsIn", "assetsOut", "refund", "sharesMinted", "sharesBurned", "fee", "repaid", "badDebt",
                "seizedHourAtoms"]
        return {k: str(getattr(self, k)) for k in keys}


@dataclass
class Env:
    """What a batch fetches once (b.9.10 step 3): config, quote, eligibility, the named parties."""

    params: PoolParams
    quote: Union[Quote, Rejection, None] = None
    eligible: Callable[[str], bool] = lambda party: True
    curator: str = "curator"
    treasury: str = "treasury"
    petahour: str = "petahour"


@dataclass
class StepCtx:
    env: Env
    now: int
    requested_at: int

    @property
    def p(self) -> PoolParams:
        return self.env.params


@dataclass
class Ok:
    state: PoolState
    position: Optional[PositionState]
    plan: Fill


StepResult = Union[Ok, Rejection]


def _fail(name: str, **meta) -> LabsError:
    return LabsError("labs/" + name, {k: str(v) for k, v in meta.items()})


# ============================================================================================
# Views (b.9.4): pure, never mutate
# ============================================================================================


def dt(t0: int, t: int) -> int:
    """``secondsBetween``; time never runs backwards (TimeRegression)."""
    if t < t0:
        raise _fail("TimeRegression", t0=t0, t=t)
    return t - t0


def interest(m: MarketState, p: PoolParams, t: int) -> int:
    return mul_div_floor(m.tBA, p.apr_wad * dt(m.lastAccrual, t), WAD * YEAR)


def view_sa(m: MarketState, p: PoolParams, t: int) -> int:
    return m.tSA + interest(m, p, t)


def view_ba(m: MarketState, p: PoolParams, t: int) -> int:
    return m.tBA + interest(m, p, t)


def loan_seconds_view(m: MarketState, t: int) -> int:
    return m.loanSeconds + m.tBA * dt(m.lastAccrual, t)


def vault_supply_assets(m: MarketState, p: PoolParams, t: int) -> int:
    """The vault's market position (``supplyAssetsOf(vault)``), interest included."""
    return mul_div_floor(m.tSS, view_sa(m, p, t) + VA, m.tSS + VS)


def debt_of(pos: PositionState, m: MarketState, p: PoolParams, t: int) -> int:
    return mul_div_ceil(pos.borrowShares, view_ba(m, p, t) + VA, m.tBS + VS)


def valued_collateral(pos: PositionState, p: PoolParams, t: int) -> int:
    """Parity: all collateral counts, expired or not (edge 3). Hardened H1: expired lots are 0."""
    if p.mode == "Hardened":
        return sum(l.hours for l in pos.lots if l.expiry > t)
    return pos.collateral


def oracle_value(hour_atoms: int, price36: int, rounding: str = FLOOR) -> int:
    """``mulDiv hourAtoms price36 ORACLE_SCALE`` computed exactly (see ``atoms.mul_div_reduced``)."""
    return mul_div_reduced(rounding, hour_atoms, price36, ORACLE_SCALE)


def max_borrow(pos: PositionState, q: Quote, p: PoolParams, t: int) -> int:
    return mul_div_floor(oracle_value(valued_collateral(pos, p, t), q.price36), p.lltv_wad, WAD)


def _need_quote(env: Env) -> Quote:
    q = env.quote
    if isinstance(q, Rejection):
        raise LabsError(q.error_id, q.meta_dict)
    if q is None:
        raise _fail("BadPrice")
    return q


def healthy(pos: PositionState, m: MarketState, env: Env, t: int) -> bool:
    """Shares == 0 is healthy without consulting the price (Solidity ``_isHealthy``)."""
    if pos.borrowShares == 0:
        return True
    q = _need_quote(env)
    return debt_of(pos, m, env.params, t) <= max_borrow(pos, q, env.params, t)


def hurdle(v: VaultState, p: PoolParams, t: int) -> int:
    if v.seniorSupply == 0:
        return WAD
    return v.hurdleIndex + mul_div_floor(v.hurdleIndex, p.senior_yield_bps * dt(v.lastSettled, t), BPS * YEAR)


def waterfall(s: PoolState, p: PoolParams, t: int) -> Waterfall:
    """The whole split, fresh on every read (ComputeCreditVault.waterfall)."""
    m, v = s.market, s.vault
    pool = v.idle + vault_supply_assets(m, p, t)
    capital0 = 0 if v.flSupply == 0 else v.firstLossCapital
    new_loss = m.badDebtTotal - v.badDebtBooked
    absorbed = min(new_loss, capital0)
    capital = capital0 - absorbed
    mark = sub_floor0(v.highWater, absorbed)
    fee = (pool - mark) * p.curator_fee_bps // BPS if pool > mark else 0
    before_excess = sub_floor0(pool, capital)
    excess = 0
    if capital != 0:
        cap = mul_div_floor(v.seniorSupply + OFF, hurdle(v, p, t), WAD * OFF) - 1 + fee
        if before_excess > cap:
            excess = before_excess - cap
    return Waterfall(pool, absorbed, mark, fee, excess, capital + excess, before_excess - excess)


def fee_shares(w: Waterfall, v: VaultState) -> int:
    if w.fee == 0:
        return 0
    return mul_div_floor(w.fee, v.seniorSupply + OFF, sub_floor0(w.senior, w.fee) + 1)


def to_shares(a: int, w: Waterfall, v: VaultState, r: str) -> int:
    return mul_div(r, a, v.seniorSupply + fee_shares(w, v) + OFF, w.senior + 1)


def to_assets(sh: int, w: Waterfall, v: VaultState, r: str) -> int:
    return mul_div(r, sh, w.senior + 1, v.seniorSupply + fee_shares(w, v) + OFF)


def fl_to_shares(a: int, w: Waterfall, v: VaultState, r: str) -> int:
    return mul_div(r, a, v.flSupply + OFF, w.firstLoss + 1)


def fl_to_assets(sh: int, w: Waterfall, v: VaultState, r: str) -> int:
    return mul_div(r, sh, w.firstLoss + 1, v.flSupply + OFF)


def licence_accrued(m: MarketState, p: PoolParams, t: int) -> int:
    return mul_div_floor(loan_seconds_view(m, t), p.licence_bps, BPS * YEAR)


def licence_due(m: MarketState, tr: TreasuryState, p: PoolParams, t: int) -> int:
    return sub_floor0(licence_accrued(m, p, t), tr.licencePaid)


# Convenience views used by tests, traces and the simulator (ERC-4626 convertToAssets).
def senior_value(s: PoolState, p: PoolParams, t: int, owner: str) -> int:
    w = waterfall(s, p, t)
    return to_assets(s.holdings.senior.get(owner, 0), w, s.vault, FLOOR)


def curator_value(s: PoolState, p: PoolParams, t: int) -> int:
    w = waterfall(s, p, t)
    return to_assets(s.vault.curatorFeeShares, w, s.vault, FLOOR)


def first_loss_value(s: PoolState, p: PoolParams, t: int, owner: str) -> int:
    w = waterfall(s, p, t)
    return fl_to_assets(s.holdings.fl(owner, s.vault.flGeneration), w, s.vault, FLOOR)


def senior_price(s: PoolState, p: PoolParams, t: int) -> int:
    """``convertToAssets(1e24)``: the value of 10^24 share atoms (the invariant handler's probe)."""
    return to_assets(10**24, waterfall(s, p, t), s.vault, FLOOR)


# ============================================================================================
# Mutators (b.9.5). They mutate the working copy that ``step`` owns.
# ============================================================================================


def accrue(m: MarketState, p: PoolParams, t: int) -> None:
    ls, sa, ba = loan_seconds_view(m, t), view_sa(m, p, t), view_ba(m, p, t)
    m.loanSeconds, m.tSA, m.tBA, m.lastAccrual = ls, sa, ba, t


def settle(s: PoolState, p: PoolParams, t: int) -> Waterfall:
    """``ComputeCreditVault._settle``: book bad debt, store the split, mint the curator fee."""
    m, v = s.market, s.vault
    w = waterfall(s, p, t)
    fs = fee_shares(w, v)
    if m.badDebtTotal != v.badDebtBooked:
        v.badDebtBooked = m.badDebtTotal          # a shortfall stays with the seniors
        v.badDebtCovered += w.absorbed
    v.firstLossCapital = w.firstLoss
    v.highWater = w.pool if w.fee != 0 else w.mark
    v.hurdleIndex = hurdle(v, p, t)             # OLD seniorSupply and OLD lastSettled
    v.lastSettled = t
    v.seniorSupply += fs
    v.curatorFeeShares += fs
    if w.firstLoss == 0:                          # nobody to pay the excess: hurdle restarts at the price
        price = mul_div_floor(w.senior + 1, WAD * OFF, v.seniorSupply + OFF)
        if price > v.hurdleIndex:
            v.hurdleIndex = price
    return w


def market_supply(s: PoolState, p: PoolParams, x: int, t: int) -> None:
    m, v = s.market, s.vault
    if x == 0:
        raise _fail("ZeroAmount")
    if v.idle < x:
        raise _fail("InsufficientIdle", idle=v.idle, x=x)
    accrue(m, p, t)
    sh = mul_div_floor(x, m.tSS + VS, m.tSA + VA)
    m.tSS += sh
    m.tSA += x
    v.idle -= x
    m.marketCash += x


def market_withdraw(s: PoolState, p: PoolParams, x: int, t: int) -> None:
    m, v = s.market, s.vault
    if x == 0:
        raise _fail("ZeroAmount")
    accrue(m, p, t)
    sh = mul_div_ceil(x, m.tSS + VS, m.tSA + VA)
    if sh > m.tSS:
        raise _fail("InsufficientSupplyShares", shares=sh, held=m.tSS)
    m.tSS -= sh
    if x > m.tSA:
        raise _fail("InsufficientLiquidity")
    m.tSA -= x
    if m.tBA > m.tSA:
        raise _fail("InsufficientLiquidity")
    if x > m.marketCash:
        raise _fail("NegativeState", field="marketCash")
    m.marketCash -= x
    v.idle += x


def raise_cash(s: PoolState, p: PoolParams, a: int, t: int) -> None:
    if s.vault.idle < a:
        market_withdraw(s, p, a - s.vault.idle, t)


# ============================================================================================
# Operations (b.9.6)
# ============================================================================================


def _eligible(ctx: StepCtx, who: str) -> None:
    if not ctx.env.eligible(who):
        raise _fail("NotEligible", who=who)


def _usd(op: Op, key: str = "assets") -> int:
    return usd_to_atoms(op.get(key))


def _hk_settle_allowed(ctx: StepCtx) -> None:
    """Hardened H3: voluntary settles only on payment dates (embedded settles are unaffected)."""
    if ctx.p.mode == "Hardened" and ctx.p.payment_dates and (ctx.now // DAY) not in ctx.p.payment_dates:
        raise _fail("SettleNotScheduled", day=ctx.now // DAY)


def _owner_check(op: Op, requester: str, key: str = "holdingsOwner") -> None:
    owner = op.get(key)
    if owner is not None and owner != requester:
        raise _fail("CashInputMismatch", owner=owner, requester=requester)


def _senior_exit(ctx, s, item, fill, a, sh, bal, owner) -> None:
    """The shared tail of senior withdraw/redeem (ComputeCreditVault._withdraw)."""
    p, v, t = ctx.p, s.vault, ctx.now
    settle(s, p, t)
    raise_cash(s, p, a, t)
    if sh > bal:
        raise _fail("InsufficientShares", shares=sh, balance=bal)
    v.seniorSupply -= sh
    s.holdings.senior[owner] = bal - sh
    if s.holdings.senior[owner] == 0:
        del s.holdings.senior[owner]
    v.idle -= a
    v.highWater -= min(a, v.highWater)
    fill.assetsOut, fill.sharesBurned = a, sh
    fill.payouts.append((owner, a))


def _fl_exit(ctx, s, item, fill, a, sh, bal, owner, to_treasury: bool = False) -> None:
    """FirstLossTranche._withdraw: vault.releaseFirstLoss, then burn and pay."""
    p, v, t = ctx.p, s.vault, ctx.now
    if p.mode == "Hardened":                                   # H2
        if ctx.requested_at + p.fl_notice_seconds > t:
            raise _fail("FirstLossNotice", requestedAt=ctx.requested_at, now=t)
        q = ctx.env.quote
        if isinstance(q, Quote) and q.emergency and t - q.as_of < 7 * DAY:
            raise _fail("FirstLossLocked", asOf=q.as_of)
    settle(s, p, t)
    if a > v.firstLossCapital:
        raise _fail("FirstLossUnderflow", assets=a, capital=v.firstLossCapital)
    v.firstLossCapital -= a
    v.highWater -= min(a, v.highWater)
    raise_cash(s, p, a, t)
    v.idle -= a
    if sh > bal:
        raise _fail("InsufficientShares", shares=sh, balance=bal)
    key = (owner, v.flGeneration)
    s.holdings.first_loss[key] = bal - sh
    if s.holdings.first_loss[key] == 0:
        del s.holdings.first_loss[key]
    v.flSupply -= sh
    fill.assetsOut, fill.sharesBurned = a, sh
    if to_treasury:
        s.treasury.cash += a
    else:
        fill.payouts.append((owner, a))


def _fl_deposit(ctx, s, fill, a, owner) -> None:
    """ERC4626.deposit on the tranche: shares at the pre-settle price, then settle, mint, fund."""
    p, v, t = ctx.p, s.vault, ctx.now
    _eligible(ctx, owner)
    if a == 0:
        raise _fail("ZeroAmount")
    sh = fl_to_shares(a, waterfall(s, p, t), v, FLOOR)
    settle(s, p, t)
    v.flSupply += sh
    if sh:
        key = (owner, v.flGeneration)
        s.holdings.first_loss[key] = s.holdings.first_loss.get(key, 0) + sh
    v.firstLossCapital += a                                   # fundFirstLoss
    v.highWater += a
    v.idle += a
    fill.assetsIn, fill.sharesMinted = a, sh


def _clear_licence(ctx, s, fill) -> None:
    """LabsTreasury._clearLicence: pay what cash allows, then refuse if anything is still due."""
    _pay_licence(ctx, s, fill)
    due = licence_due(s.market, s.treasury, ctx.p, ctx.now)
    if due != 0:
        raise _fail("LicenceUnpaid", due=due)


def _pay_licence(ctx, s, fill) -> int:
    tr = s.treasury
    due = licence_due(s.market, tr, ctx.p, ctx.now)
    paid = min(due, tr.cash)
    if paid == 0:
        return 0
    tr.licencePaid += paid
    tr.cash -= paid
    fill.payouts.append((ctx.env.petahour, paid))
    return paid


def _release_lots(pos: PositionState, amount: int) -> List[Lot]:
    """Take ``amount`` hour atoms of lots, FIFO by expiry ascending, splitting the last one."""
    out: List[Lot] = []
    lots = sorted(pos.lots, key=lambda l: (l.expiry, l.receipt_id))
    remaining = amount
    keep: List[Lot] = []
    n_split = 0
    for lot in lots:
        if remaining == 0:
            keep.append(lot)
        elif lot.hours <= remaining:
            out.append(lot)
            remaining -= lot.hours
        else:
            n_split += 1
            out.append(Lot(lot.receipt_id + "/" + str(n_split), remaining, lot.expiry, lot.passport_id, lot.sku,
                           lot.bailment_hash))
            keep.append(Lot(lot.receipt_id, lot.hours - remaining, lot.expiry, lot.passport_id, lot.sku, lot.bailment_hash))
            remaining = 0
    pos.lots = keep
    return out


def _position(position: Optional[PositionState], owner: str) -> PositionState:
    return position if position is not None else PositionState(owner=owner)


def _apply(ctx: StepCtx, s: PoolState, pos: Optional[PositionState], item: Item, fill: Fill) -> Optional[PositionState]:
    """Dispatch one item. Raises ``LabsError``; ``step`` turns that into a ``Rejection``."""
    p, m, v, t = ctx.p, s.market, s.vault, ctx.now
    op, req, tag = item.op, item.requester, item.op.tag

    if tag == "OpSeniorDeposit":
        _eligible(ctx, req)
        a = _usd(op)
        if a == 0:
            raise _fail("ZeroAmount")
        sh = to_shares(a, waterfall(s, p, t), v, FLOOR)
        settle(s, p, t)
        v.idle += a
        v.seniorSupply += sh
        if sh:
            s.holdings.senior[req] = s.holdings.senior.get(req, 0) + sh
        v.highWater += a
        fill.assetsIn, fill.sharesMinted = a, sh

    elif tag in ("OpSeniorWithdraw", "OpSeniorRedeem"):
        _owner_check(op, req)
        bal = s.holdings.senior.get(req, 0)
        w = waterfall(s, p, t)
        if tag == "OpSeniorWithdraw":
            a = _usd(op)
            max_w = to_assets(bal, w, v, FLOOR)
            if a > max_w:
                raise _fail("ExceededMaxWithdraw", max=max_w)
            sh = to_shares(a, w, v, CEIL)
        else:
            sh = shares_to_atoms(op.get("shares"))
            if sh > bal:
                raise _fail("ExceededMaxRedeem", max=bal)
            a = to_assets(sh, w, v, FLOOR)
        _senior_exit(ctx, s, item, fill, a, sh, bal, req)

    elif tag == "OpFirstLossDeposit":
        _fl_deposit(ctx, s, fill, _usd(op), req)

    elif tag in ("OpFirstLossWithdraw", "OpFirstLossRedeem", "OpTreasuryRedeemFirstLoss"):
        treasury_op = tag == "OpTreasuryRedeemFirstLoss"
        if treasury_op and req != ctx.env.treasury:
            raise _fail("NotTreasury", who=req)
        _owner_check(op, req)
        bal = s.holdings.fl(req, v.flGeneration)
        w = waterfall(s, p, t)
        if tag == "OpFirstLossWithdraw":
            a = _usd(op)
            max_w = fl_to_assets(bal, w, v, FLOOR)
            if a > max_w:
                raise _fail("ExceededMaxWithdraw", max=max_w)
            sh = fl_to_shares(a, w, v, CEIL)
        else:
            sh = shares_to_atoms(op.get("shares"))
            if sh > bal:
                raise _fail("ExceededMaxRedeem", max=bal)
            a = fl_to_assets(sh, w, v, FLOOR)
        _fl_exit(ctx, s, item, fill, a, sh, bal, req, to_treasury=treasury_op)

    elif tag == "OpPostCollateral":
        _eligible(ctx, req)
        receipts: List[Receipt] = list(op.get("receipts") or [])
        if not receipts:
            raise _fail("ZeroAmount")
        pos = _position(pos, req)
        if pos.owner != req:
            raise _fail("CashInputMismatch", owner=pos.owner, requester=req)
        for r in receipts:
            if r.owner != req:
                raise _fail("CashInputMismatch", receipt=r.receipt_id)
            if r.sku != p.sku:
                raise _fail("WrongSku", sku=r.sku)
            if r.expiry <= t:
                raise _fail("ReceiptExpired", receipt=r.receipt_id)
            if r.expiry > p.maturity:
                raise _fail("BucketMismatch", expiry=r.expiry, maturity=p.maturity)
            h = hours_to_atoms(r.hours)
            pos.collateral += h
            pos.lots.append(Lot(r.receipt_id, h, r.expiry, r.passport_id, r.sku, r.bailment_hash))
            fill.seizedHourAtoms += 0
        # No accrual: Solidity supplyCollateral does not accrue.

    elif tag == "OpWithdrawCollateral":
        x = hours_to_atoms(op.get("hours"))
        pos = _position(pos, req)
        if pos.owner != req:
            raise _fail("CashInputMismatch", owner=pos.owner, requester=req)
        if x == 0:
            raise _fail("ZeroAmount")
        accrue(m, p, t)
        if x > pos.collateral:
            raise _fail("InsufficientCollateralBalance", requested=x, held=pos.collateral)
        pos.collateral -= x
        released = _release_lots(pos, x)
        if not healthy(pos, m, ctx.env, t):
            raise _fail("InsufficientCollateral")
        _eligible(ctx, req)
        fill.released = released
        fill.seizedHourAtoms = 0

    elif tag == "OpBorrow":
        _eligible(ctx, req)
        a = _usd(op)
        if a == 0:
            raise _fail("ZeroAmount")
        pos = _position(pos, req)
        if pos.owner != req:
            raise _fail("CashInputMismatch", owner=pos.owner, requester=req)
        accrue(m, p, t)
        sh = mul_div_ceil(a, m.tBS + VS, m.tBA + VA)
        pos.borrowShares += sh
        m.tBS += sh
        m.tBA += a
        if m.tBA > m.tSA:
            raise _fail("InsufficientLiquidity")
        if not healthy(pos, m, ctx.env, t):
            raise _fail("InsufficientCollateral")
        bal = debt_of(pos, m, p, t)
        fee = 0
        if bal > pos.feePaidUpTo:
            growth = bal - pos.feePaidUpTo
            pos.feePaidUpTo = bal
            fee = min(growth, a) * p.origination_fee_bps // BPS
        max_fee = op.get("maxFee")
        if max_fee is not None and fee > usd_to_atoms(max_fee):
            raise _fail("SlippageExceeded", fee=fee)
        if p.min_first_loss_bps is not None:                    # H4
            w = waterfall(s, p, t)
            if w.firstLoss * BPS < p.min_first_loss_bps * m.tBA:
                raise _fail("FirstLossTooThin", firstLoss=w.firstLoss, borrowed=m.tBA)
        if a > m.marketCash:
            raise _fail("NegativeState", field="marketCash")
        m.marketCash -= a
        s.treasury.cash += fee
        fill.assetsOut, fill.fee = a - fee, fee
        fill.payouts.append((req, a - fee))

    elif tag == "OpRepay":
        a = _usd(op)
        pos = _position(pos, req)
        if pos.owner != req:
            raise _fail("CashInputMismatch", owner=pos.owner, requester=req)
        if a == 0:
            raise _fail("ZeroAmount")
        accrue(m, p, t)
        debt = debt_of(pos, m, p, t)
        paid = min(a, debt)
        sh = pos.borrowShares if paid == debt else mul_div_floor(paid, m.tBS + VS, m.tBA + VA)
        pos.borrowShares -= sh
        m.tBS -= sh
        m.tBA -= min(paid, m.tBA)
        m.marketCash += paid
        fill.assetsIn, fill.repaid, fill.refund = a, paid, a - paid

    elif tag == "OpLiquidate":
        _eligible(ctx, req)
        borrower = op.get("borrower")
        pos = _position(pos, borrower)
        if pos.owner != borrower:
            raise _fail("PoolMismatch", owner=pos.owner, borrower=borrower)
        max_repay = _usd(op, "maxRepay")
        accrue(m, p, t)
        if pos.borrowShares == 0:
            raise _fail("PositionHealthy")
        q = _need_quote(ctx.env)
        if healthy(pos, m, ctx.env, t):
            raise _fail("PositionHealthy")
        debt = debt_of(pos, m, p, t)
        held = valued_collateral(pos, p, t)
        seized = min(hours_to_atoms(op.get("seizeHours")), held)
        repaid = mul_div_ceil(oracle_value(seized, q.price36, CEIL), WAD, p.incentive_wad)
        if repaid > debt:
            repaid = debt
            # D-1: the divisor is the price, so cancel the common power of ten first (exact).
            needed = mul_div_reduced(FLOOR, mul_div_floor(debt, p.incentive_wad, WAD), ORACLE_SCALE, q.price36)
            seized = min(needed, held)
        if repaid > max_repay:
            raise _fail("SlippageExceeded", repaid=repaid, maxRepay=max_repay)
        pos.collateral -= seized
        remaining = debt - repaid
        bad = 0
        if pos.collateral == 0 and remaining != 0:
            bad, remaining = remaining, 0
            m.tSA -= min(bad, m.tSA)
            m.badDebtTotal += bad
        old = pos.borrowShares
        new = 0 if remaining == 0 else mul_div_floor(old, remaining, debt)
        pos.borrowShares = new
        m.tBS -= old - new
        m.tBA -= min(repaid + bad, m.tBA)
        m.marketCash += repaid
        fill.released = _release_lots(pos, seized)
        fill.assetsIn, fill.repaid, fill.badDebt = max_repay, repaid, bad
        fill.refund, fill.seizedHourAtoms = max_repay - repaid, seized

    elif tag in ("OpCuratorAllocate", "OpCuratorDeallocate"):
        if req != ctx.env.curator:
            raise _fail("NotCurator", who=req)
        a = _usd(op)
        (market_supply if tag == "OpCuratorAllocate" else market_withdraw)(s, p, a, t)

    elif tag == "OpCollectCuratorFees":
        sh = shares_to_atoms(op.get("shares"))
        if sh > v.curatorFeeShares:
            raise _fail("ExceededMaxRedeem", max=v.curatorFeeShares)
        a = to_assets(sh, waterfall(s, p, t), v, FLOOR)
        settle(s, p, t)
        raise_cash(s, p, a, t)
        v.curatorFeeShares -= sh
        v.seniorSupply -= sh
        v.idle -= a
        s.treasury.cash += a
        v.highWater -= min(a, v.highWater)
        fill.assetsOut, fill.sharesBurned = a, sh

    elif tag in ("OpPayLicence", "HkPayLicence"):
        fill.assetsOut = _pay_licence(ctx, s, fill)

    elif tag in ("OpSettle", "HkSettle"):
        _hk_settle_allowed(ctx)
        settle(s, p, t)

    elif tag in ("OpClearWorthless", "HkClearWorthless"):
        settle(s, p, t)
        if waterfall(s, p, t).firstLoss != 0:
            raise _fail("StillHasValue")
        v.flGeneration += 1
        v.flSupply = 0

    elif tag == "OpTreasuryCoInvest":
        if req != ctx.env.treasury:
            raise _fail("NotTreasury", who=req)
        _clear_licence(ctx, s, fill)
        a = _usd(op)
        if s.treasury.cash < a:
            raise _fail("InsufficientTreasuryCash", cash=s.treasury.cash, assets=a)
        s.treasury.cash -= a
        _fl_deposit(ctx, s, fill, a, req)

    elif tag == "OpTreasuryFund":
        if req != ctx.env.treasury:
            raise _fail("NotTreasury", who=req)
        a = _usd(op)
        if a == 0:
            raise _fail("ZeroAmount")
        s.treasury.cash += a
        fill.assetsIn = a

    elif tag == "OpTreasuryWithdraw":
        if req != ctx.env.treasury:
            raise _fail("NotTreasury", who=req)
        _clear_licence(ctx, s, fill)
        a = _usd(op)
        if s.treasury.cash < a:
            raise _fail("InsufficientTreasuryCash", cash=s.treasury.cash, assets=a)
        s.treasury.cash -= a
        fill.assetsOut = a
        fill.payouts.append((req, a))

    elif tag == "OpDonate":
        a = _usd(op)
        if a == 0:
            raise _fail("ZeroAmount")
        v.idle += a
        fill.assetsIn = a

    elif tag == "HkBurnStale":
        for owner, gen in op.get("holdings") or []:
            if gen >= v.flGeneration:
                raise _fail("GenerationStale", owner=owner, generation=gen)
            s.holdings.first_loss.pop((owner, gen), None)

    else:
        raise _fail("PoolMismatch", op=tag)
    return pos


ATOM_FIELDS = {
    "market": ["tSA", "tSS", "tBA", "tBS", "loanSeconds", "badDebtTotal", "marketCash"],
    "vault": ["idle", "seniorSupply", "curatorFeeShares", "firstLossCapital", "highWater", "hurdleIndex",
              "badDebtBooked", "badDebtCovered", "flSupply"],
    "treasury": ["cash", "licencePaid"],
}


def check_invariants(s: PoolState, p: PoolParams, t: int, pos: Optional[PositionState] = None) -> None:
    """The hard invariants of b.9.6, run after every item in both modes."""
    for part, names in ATOM_FIELDS.items():
        obj = getattr(s, part)
        for n in names:
            if getattr(obj, n) < 0:
                raise _fail("NegativeState", field=f"{part}.{n}")
    if pos is not None and (pos.borrowShares < 0 or pos.collateral < 0 or pos.feePaidUpTo < 0):
        raise _fail("NegativeState", field="position")
    w = waterfall(s, p, t)
    if w.senior + w.firstLoss != w.pool:
        raise _fail("TrancheSumMismatch", senior=w.senior, firstLoss=w.firstLoss, pool=w.pool)
    m = s.market
    if m.marketCash < m.tSA - m.tBA:
        raise _fail("ReserveMismatch", marketCash=m.marketCash, free=m.tSA - m.tBA)


def step(ctx: StepCtx, state: PoolState, position: Optional[PositionState], item: Item) -> StepResult:
    """``Labs.Pool.Logic.step``: one item, pure. Returns ``Ok(state', position', plan)`` or a
    ``Rejection`` (whose ``hard`` flag marks invariant failures that abort any batch)."""
    s = copy.deepcopy(state)
    pos = copy.deepcopy(position)
    fill = Fill()
    try:
        pos = _apply(ctx, s, pos, item, fill)
        check_invariants(s, ctx.p, ctx.now, pos)
    except LabsError as exc:
        return Rejection.of(exc)
    return Ok(s, pos, fill)


# ============================================================================================
# Batches (b.9.10)
# ============================================================================================


@dataclass
class ItemOutcome:
    ref: str
    filled: bool
    fill: Optional[Fill] = None
    rejection: Optional[Rejection] = None


@dataclass
class BatchResult:
    state: PoolState
    positions: Dict[str, PositionState]
    outcomes: List[ItemOutcome]
    new_seq: int


def position_key(item: Item) -> Optional[str]:
    """The positionId an item touches (``None`` for pool-level ops)."""
    return item.op.get("positionId")


def order_key(item: Item, index: int, batch_time: int) -> tuple:
    """``(opClass, requestedAt, intentId)``; housekeeping sorts last at ``batchTime``."""
    cls = OP_CLASS[item.op.tag]
    if item.housekeeping:
        return (cls, batch_time, "~hk" + str(index))
    return (cls, item.requested_at if item.requested_at is not None else batch_time, item.intent_id)


def apply_batch(env: Env, state: PoolState, positions: Dict[str, PositionState], items: List[Item], batch_time: int,
                mode: str = "Strict", expected_seq: Optional[int] = None) -> BatchResult:
    """``PoolLedger_ApplyBatch``: checks, ordering, quotas, then a fold of ``step``.

    Raises ``LabsError`` for whole-batch failures (SeqMismatch, TimeRegression, BatchTooLarge,
    BatchOrderViolation, hard invariants, and any item failure in Strict mode). The input
    ``state`` is never modified, matching Daml's all-or-nothing transaction.
    """
    p = env.params
    if batch_time < state.lastBatchAt:
        raise _fail("TimeRegression", lastBatchAt=state.lastBatchAt, batchTime=batch_time)
    if expected_seq is not None and expected_seq != state.batchSeq:
        raise _fail("SeqMismatch", expected=expected_seq, actual=state.batchSeq)
    if len(items) > p.max_items:
        raise _fail("BatchTooLarge", items=len(items), max=p.max_items)
    keys = [order_key(it, i, batch_time) for i, it in enumerate(items)]
    for i in range(1, len(keys)):
        if keys[i] < keys[i - 1]:
            raise _fail("BatchOrderViolation", index=i)

    s = copy.deepcopy(state)
    pos_book = copy.deepcopy(positions)
    outcomes: List[ItemOutcome] = []
    per_requester: Dict[str, int] = {}
    for i, it in enumerate(items):
        ref = it.intent_id or f"~hk{i}"
        rej: Optional[Rejection] = None
        if not it.housekeeping:
            per_requester[it.requester] = per_requester.get(it.requester, 0) + 1
            if per_requester[it.requester] > p.max_per_requester:
                # meta as Labs.Pool.Ledger.runIntent reports it (cross-language trace parity)
                rej = Rejection("labs/IntentQuotaExceeded", (("requester", it.requester),
                                                             ("max", str(p.max_per_requester))))
            elif it.deadline is not None and it.deadline < batch_time:
                # Daml times are microseconds: deadline and batchTime as `show (microsOf t)`
                rej = Rejection("labs/IntentExpired", (("deadline", str(it.deadline * 1_000_000)),
                                                       ("batchTime", str(batch_time * 1_000_000))))
        if rej is None:
            pk = position_key(it)
            ctx = StepCtx(env, batch_time, it.requested_at if it.requested_at is not None else batch_time)
            res = step(ctx, s, pos_book.get(pk) if pk else None, it)
            if isinstance(res, Ok):
                s = res.state
                if pk and res.position is not None:
                    pos_book[pk] = res.position
                outcomes.append(ItemOutcome(ref, True, fill=res.plan))
                continue
            rej = res
        if rej.hard or mode == "Strict":
            raise LabsError(rej.error_id, rej.meta_dict)
        outcomes.append(ItemOutcome(ref, False, rejection=rej))
    s.batchSeq = state.batchSeq + 1
    s.lastBatchAt = batch_time
    return BatchResult(s, pos_book, outcomes, s.batchSeq)


# ============================================================================================
# Serialisation for traces (decimal atom strings; times as offsets from ``start``)
# ============================================================================================


def state_json(s: PoolState, positions: Dict[str, PositionState], start: int) -> dict:
    m, v, tr = s.market, s.vault, s.treasury
    out = {"market": {k: str(getattr(m, k)) for k in ATOM_FIELDS["market"]},
           "vault": {k: str(getattr(v, k)) for k in ATOM_FIELDS["vault"]},
           "treasury": {k: str(getattr(tr, k)) for k in ATOM_FIELDS["treasury"]}}
    out["market"]["lastAccrual"] = m.lastAccrual - start
    out["vault"]["lastSettled"] = v.lastSettled - start
    out["vault"]["flGeneration"] = v.flGeneration
    out["positions"] = {pid: {"borrowShares": str(ps.borrowShares), "collateral": str(ps.collateral),
                              "feePaidUpTo": str(ps.feePaidUpTo)} for pid, ps in sorted(positions.items())}
    holders: Dict[str, Dict[str, str]] = {}
    for owner, sh in s.holdings.senior.items():
        holders.setdefault(owner, {"Senior": "0", "FirstLoss": "0"})["Senior"] = str(sh)
    for (owner, gen), sh in s.holdings.first_loss.items():
        if gen == v.flGeneration:
            holders.setdefault(owner, {"Senior": "0", "FirstLoss": "0"})["FirstLoss"] = str(sh)
    out["holdings"] = dict(sorted(holders.items()))
    return out


def usd(a: int) -> Decimal:
    """Atoms -> USD Decimal text (6 dp), for ops."""
    return atoms_to_usd(a)
