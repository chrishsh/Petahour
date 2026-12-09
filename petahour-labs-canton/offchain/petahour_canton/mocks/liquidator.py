"""A liquidator bot that works only from what its own party can see.

Canton/Daml concept
-------------------
On a public EVM chain a liquidator scans every borrower's position. On Canton it **cannot**: a
``LoanPosition`` is visible only to its stakeholders (the borrower and Labs ops), and a participant
node only ever receives the contracts its hosted parties are stakeholders of (sub-transaction
privacy, ADR SC-09). Instead, a monitor reading as labs-ops flags an unhealthy position with
``Monitor_Flag``; the ledger re-checks health and creates a ``LiquidationOpportunity`` whose
observers are the registered liquidators (BUILD_SPEC b.12). The opportunity carries exactly the
figures a bidder needs (debt, collateral hours, max borrow at flag time), not the position.

This bot therefore reads **only** two kinds of contracts through ``LedgerApi.active_contracts``
with its own party: ``LiquidationOpportunity`` and its own holdings (USDCx cash, receipts, its
standing bid). The read path enforces that (:data:`ALLOWED_TEMPLATES`), and the tests check it.

For each opportunity it computes the seize amount, either all the collateral (default, what the
S6 crash scenario uses) or the minimum that restores health, and offers
``maxRepay = reference repaid + 0.5%``: the pool computes the actual repaid amount on-ledger
(``Labs.Pool.Logic``, mirrored by ``reference.pool``), refunds the difference, and refuses with
``labs/SlippageExceeded`` if the price moved against the liquidator by more than the buffer.
In normal mode it submits ``OpLiquidate`` intents; in crash mode it tops up a ``StandingBid`` so
the priority liquidation batch can fill many positions without a round trip per position.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import ROUND_CEILING, Decimal
from typing import Any, Dict, Iterable, List, Optional, Protocol, Union

from ..atoms import answer_to_atoms, atoms_to_hours, atoms_to_usd, hours_to_atoms, usd_to_atoms
from ..config import BPS, DEFAULT_PARAMS, ORACLE_SCALE, WAD, PoolParams
from ..ledger import templates as T
from ..ledger.api import Event
from ..ledger.values import Variant
from ..reference.oracle import price36 as price36_of

#: The only templates the bot may read (its own party's view).
ALLOWED_TEMPLATES = frozenset({T.LIQUIDATION_OPPORTUNITY, T.USDCX_HOLDING, T.WAREHOUSE_RECEIPT, T.STANDING_BID})
SLIPPAGE_BPS = 50                  # +0.5% on top of the reference repaid amount


def _ceil_div(a: int, b: int) -> int:
    return -((-a) // b)


def _num(x: Any) -> Decimal:
    if isinstance(x, Decimal):
        return x
    return Decimal(str(x))


@dataclass(frozen=True)
class Opportunity:
    """A ``LiquidationOpportunity`` as the bot sees it (amounts in atoms)."""

    contract_id: str
    borrower: str
    position_id: str
    debt_atoms: int                 # USD atoms (1e-6), the Daml ``debt : Numeric 0``
    collateral_hour_atoms: int      # hour atoms (1e-18), from ``collateralHours : Numeric 18`` (hours)
    max_borrow_atoms: int           # USD atoms, at flag time
    flagged_at: Any
    quote_round_id: int
    liquidators: tuple

    @staticmethod
    def from_event(e: Event) -> "Opportunity":
        a = e.args or {}
        return Opportunity(e.contract_id, a["borrower"], a["positionId"], int(_num(a["debt"])),
                           hours_to_atoms(_num(a["collateralHours"])), int(_num(a["maxBorrow"])),
                           a.get("flaggedAt"), int(_num(a.get("quoteRoundId", 0))), tuple(a.get("liquidators", [])))


@dataclass(frozen=True)
class LiquidationPlan:
    opportunity: Opportunity
    seize_hour_atoms: int
    expected_repaid_atoms: int
    max_repay_atoms: int
    restores_health: bool

    @property
    def seize_hours(self) -> Decimal:
        return atoms_to_hours(self.seize_hour_atoms)

    @property
    def max_repay(self) -> Decimal:
        return atoms_to_usd(self.max_repay_atoms)

    @property
    def expected_repaid(self) -> Decimal:
        return atoms_to_usd(self.expected_repaid_atoms)

    @property
    def price_per_hour(self) -> Decimal:
        """Expected USD paid per GPU-hour seized (the ``StandingBid.maxPricePerHour`` basis)."""
        if self.seize_hour_atoms == 0:
            return Decimal(0)
        return Decimal(self.expected_repaid_atoms) / Decimal(10**6) / self.seize_hours

    def op(self) -> dict:
        """The intent op in trace form (BUILD_SPEC c.3: IntentOp tag and field names, Decimal text)."""
        o = self.opportunity
        return {"tag": "OpLiquidate", "borrower": o.borrower, "positionId": o.position_id,
                "seizeHours": format(self.seize_hours, "f"), "maxRepay": format(self.max_repay, "f")}

    def ledger_op(self) -> Variant:
        """The same op as a Daml-LF variant value (``IntentFactory_Submit.op``)."""
        o = self.opportunity
        return Variant("OpLiquidate", {"borrower": o.borrower, "positionId": o.position_id,
                                       "seizeHours": self.seize_hours, "maxRepay": self.max_repay})


class LiquidationSubmitter(Protocol):
    """How the bot's decisions reach the ledger (wired by ``World``: intents plus cash allocations)."""

    def submit_liquidation(self, liquidator: str, op: dict) -> Any: ...

    def top_up_bid(self, liquidator: str, amount: Decimal, max_repay_per_fill: Decimal,
                   max_price_per_hour: Decimal) -> Any: ...


class _Math:
    """The pool's liquidation arithmetic on plain Python integers (``reference.pool`` OpLiquidate)."""

    def __init__(self, opp: Opportunity, price36: int, params: PoolParams):
        self.o, self.p36, self.p = opp, price36, params

    def value(self, hour_atoms: int, up: bool) -> int:
        n = hour_atoms * self.p36
        return _ceil_div(n, ORACLE_SCALE) if up else n // ORACLE_SCALE

    def repaid(self, seize: int) -> int:
        r = _ceil_div(self.value(seize, True) * WAD, self.p.incentive_wad)
        return min(r, self.o.debt_atoms)

    def max_borrow_after(self, seize: int) -> int:
        return self.value(self.o.collateral_hour_atoms - seize, False) * self.p.lltv_wad // WAD

    def healthy_after(self, seize: int) -> bool:
        return self.o.debt_atoms - self.repaid(seize) <= self.max_borrow_after(seize)


def implied_price36(opp: Opportunity, params: PoolParams) -> int:
    """The oracle price (``price36``) implied by the opportunity's ``maxBorrow`` and collateral.

    ``maxBorrow = floor(floor(hours x price36 / 1e36) x lltv / 1e18)``; inverting it gives the price
    to within one atom of value, far inside the 0.5% buffer.
    """
    if opp.collateral_hour_atoms <= 0:
        return 0
    value = _ceil_div(opp.max_borrow_atoms * WAD, params.lltv_wad)
    return _ceil_div(value * ORACLE_SCALE, opp.collateral_hour_atoms)


@dataclass
class LiquidatorBot:
    """``LiquidatorBot(party, budget)``: budget in USD (Decimal); strategy ``"all"`` or ``"min_health"``."""

    party: str
    budget: Union[Decimal, str, int]
    params: PoolParams = DEFAULT_PARAMS
    strategy: str = "all"
    slippage_bps: int = SLIPPAGE_BPS
    limit_to_cash: bool = True            # never offer more than the unlocked USDCx it holds
    handled: Dict[str, LiquidationPlan] = field(default_factory=dict)
    reads: List[tuple] = field(default_factory=list, repr=False)   # audit of every ACS query

    def __post_init__(self):
        if self.strategy not in ("all", "min_health"):
            raise ValueError("strategy must be 'all' or 'min_health'")
        self.remaining_atoms = usd_to_atoms(_num(self.budget))

    # -- the only read path ---------------------------------------------------------------------------
    def _acs(self, ledger: Any, template_id: str) -> List[Event]:
        if template_id not in ALLOWED_TEMPLATES:
            raise PermissionError(f"liquidator bot may not read {template_id}")
        self.reads.append((self.party, template_id))
        return list(ledger.active_contracts([self.party], [template_id]))

    def scan(self, ledger: Any) -> List[Opportunity]:
        """Open opportunities naming this liquidator, oldest flag first."""
        opps = [Opportunity.from_event(e) for e in self._acs(ledger, T.LIQUIDATION_OPPORTUNITY)]
        opps = [o for o in opps if not o.liquidators or self.party in o.liquidators]
        return sorted(opps, key=lambda o: (str(o.flagged_at), o.contract_id))

    def cash_on_hand(self, ledger: Any) -> Decimal:
        """Unlocked USDCx owned by this party (a lock means the cash backs a bid)."""
        total = Decimal(0)
        for e in self._acs(ledger, T.USDCX_HOLDING):
            a = e.args or {}
            if a.get("owner") == self.party and not a.get("lock"):
                total += _num(a.get("amount", 0))
        return total

    # -- planning -------------------------------------------------------------------------------------
    def price36(self, opp: Opportunity, answer: Optional[Union[str, Decimal]] = None) -> int:
        if answer is not None:
            return price36_of(answer_to_atoms(_num(answer)), self.params.haircut_bps)
        return implied_price36(opp, self.params)

    def _with_buffer(self, repaid: int) -> int:
        return _ceil_div(repaid * (BPS + self.slippage_bps), BPS)

    def plan(self, opp: Opportunity, available_atoms: Optional[int] = None,
             answer: Optional[Union[str, Decimal]] = None) -> Optional[LiquidationPlan]:
        """Seize amount and ``maxRepay`` for one opportunity, within ``available_atoms`` of cash.

        Returns None when nothing can be seized (no collateral, no price or no budget).
        """
        C = opp.collateral_hour_atoms
        p36 = self.price36(opp, answer)
        if C <= 0 or p36 <= 0 or opp.debt_atoms <= 0:
            return None
        m = _Math(opp, p36, self.params)
        if self.strategy == "min_health" and m.healthy_after(C):
            lo, hi = 0, C                       # smallest seize that restores health (monotone)
            while lo < hi:
                mid = (lo + hi) // 2
                if m.healthy_after(mid):
                    hi = mid
                else:
                    lo = mid + 1
            seize = lo
        else:
            seize = C                           # all collateral (cannot restore health, or by choice)
        budget = self.remaining_atoms if available_atoms is None else available_atoms
        if self._with_buffer(m.repaid(seize)) > budget:
            lo, hi = 0, seize                   # the largest seize the budget can cover
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if self._with_buffer(m.repaid(mid)) <= budget:
                    lo = mid
                else:
                    hi = mid - 1
            seize = lo
        if seize <= 0:
            return None
        repaid = m.repaid(seize)
        if repaid <= 0:
            return None
        return LiquidationPlan(opp, seize, repaid, self._with_buffer(repaid), m.healthy_after(seize))

    # -- acting ---------------------------------------------------------------------------------------
    def run(self, ledger: Any, submitter: LiquidationSubmitter, *, crash_mode: bool = False,
            answer: Optional[Union[str, Decimal]] = None) -> List[LiquidationPlan]:
        """Scan, plan and submit. Each opportunity is acted on once (tracked in ``handled``)."""
        available = self.remaining_atoms
        if self.limit_to_cash:
            available = min(available, usd_to_atoms(self.cash_on_hand(ledger)))
        plans: List[LiquidationPlan] = []
        for opp in self.scan(ledger):
            if opp.contract_id in self.handled:
                continue
            plan = self.plan(opp, available, answer)
            if plan is None:
                continue
            plans.append(plan)
            available -= plan.max_repay_atoms
        if not plans:
            return []
        if crash_mode:
            per_fill = max(p.max_repay_atoms for p in plans)
            price = max(p.price_per_hour for p in plans) * (BPS + self.slippage_bps) / BPS
            submitter.top_up_bid(self.party, atoms_to_usd(sum(p.max_repay_atoms for p in plans)),
                                 atoms_to_usd(per_fill), price.quantize(Decimal("0.000001"), rounding=ROUND_CEILING))
        else:
            for p in plans:
                submitter.submit_liquidation(self.party, p.op())
        for p in plans:
            self.handled[p.opportunity.contract_id] = p
            self.remaining_atoms -= p.max_repay_atoms
        return plans

    def refund(self, amount: Union[Decimal, str]) -> None:
        """Credit back the unused part of a ``maxRepay`` (the pool refunds ``maxRepay - repaid``)."""
        self.remaining_atoms += usd_to_atoms(_num(amount))


def plans_total(plans: Iterable[LiquidationPlan]) -> Decimal:
    return atoms_to_usd(sum(p.max_repay_atoms for p in plans))


__all__ = ["ALLOWED_TEMPLATES", "LiquidationPlan", "LiquidationSubmitter", "LiquidatorBot", "Opportunity",
           "implied_price36", "plans_total"]
