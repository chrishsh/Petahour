"""``RefPool``: a small driver around the pure reference, used by tests, the model and the traces.

Canton/Daml concept
-------------------
In the real system each user action is a ``PoolIntent`` that a batcher applies inside one
``PoolLedger_ApplyBatch`` transaction at an explicit ``batchTime``. ``RefPool.submit`` does
exactly that with a one-item Strict batch (the trace convention of BUILD_SPEC c.3: "each
``intent`` step is a 1-item Strict batch at ``start + t``"), so a test written against
``RefPool`` reads like the Solidity test it ports while running the Canton algorithm.

Amounts in this API are atoms (USD 1e-6, shares 1e-12); the ops it builds carry Decimal
text, exactly as the Daml ``IntentOp`` does.
"""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
from typing import Dict, List, Optional, Union

from ..atoms import atoms_to_hours, atoms_to_shares, atoms_to_usd
from ..config import DAY, DEFAULT_PARAMS, START, PoolParams
from ..errors import LabsError
from . import pool as P
from .oracle import OracleConfig, TcpiFeed, quote

P0 = "3.68000000"


def U(x: Union[int, str, Decimal]) -> int:
    """USD -> atoms: ``U(1000) == 1_000_000_000``; ``U('0.01') == 10_000``."""
    return int(Decimal(str(x)) * 10**6)


class RefPool:
    """One pool, its positions and its oracle feed, driven one intent at a time."""

    def __init__(self, params: PoolParams = DEFAULT_PARAMS, start: int = START, answer: Optional[str] = P0,
                 recorder=None, curator: str = "curator", treasury: str = "treasury", petahour: str = "petahour"):
        self.p = params.validate()
        self.start = start
        self.now = start
        self.state = P.new_pool(start)
        self.positions: Dict[str, P.PositionState] = {}
        self.feed = TcpiFeed(params.max_deviation_bps)
        self.day = 0
        self.price_override: Optional[int] = None
        self.ineligible: set = set()
        self.wallet: Dict[str, int] = defaultdict(int)
        self.receipts_out: Dict[str, List[P.Lot]] = defaultdict(list)
        self.recorder = recorder
        self.curator, self.treasury, self.petahour = curator, treasury, petahour
        self._seq = 0
        if answer is not None:
            self.publish(answer)

    # ------------------------------------------------------------------ clock and oracle
    def warp(self, t: int) -> None:
        if t < self.now:
            raise LabsError("labs/TimeRegression", {"now": str(self.now), "t": str(t)})
        self.now = t

    def skip(self, seconds: int) -> None:
        self.warp(self.now + seconds)

    def publish(self, answer: Union[str, Decimal, int], emergency: bool = False, day: Optional[int] = None):
        """Publish a TCPI print stamped ``asOf = now`` (raises like ``TcpiFeed_Publish``)."""
        d = self.day + 1 if day is None else day
        rec = dict(t=self.now - self.start, kind="publish", answer=str(answer), emergency=emergency)
        try:
            latest = self.feed.publish(d, self.now, answer, emergency, self.now)
        except LabsError as exc:
            if self.recorder:
                self.recorder.record(dict(rec, expect={"ok": False, "error": exc.error_id, "meta": exc.meta}))
            raise
        self.day = d
        if self.recorder:
            self.recorder.record(dict(rec, expect={"ok": True}))
        return latest

    def set_price36(self, price36: Optional[int]) -> None:
        """A settable oracle (the Solidity invariant handler's ``SettableOracle``)."""
        self.price_override = price36

    def quote(self):
        if self.price_override is not None:
            return P.Quote(0, self.now, self.price_override)
        return quote(OracleConfig.from_params(self.p), None, self.feed.latest, self.now)

    def env(self) -> P.Env:
        return P.Env(self.p, self.quote(), lambda who: who not in self.ineligible, self.curator, self.treasury,
                     self.petahour)

    # ------------------------------------------------------------------ submission
    def _record(self, items: List[P.Item], mode: str, result=None, error: Optional[LabsError] = None) -> None:
        if not self.recorder:
            return
        if len(items) == 1 and mode == "Strict":
            it = items[0]
            step = {"t": self.now - self.start, "kind": "intent" if not it.housekeeping else "housekeeping",
                    "requester": it.requester, "op": it.op.to_json()}
            if error is not None:
                step["expect"] = {"ok": False, "error": error.error_id, "meta": error.meta}
            else:
                step["expect"] = {"ok": True, "fill": result.outcomes[0].fill.outcome_json(),
                                  "state": P.state_json(self.state, self.positions, self.start)}
        else:
            step = {"t": self.now - self.start, "kind": "batch", "mode": mode,
                    "items": [{"requester": it.requester, "op": it.op.to_json(), "intentId": it.intent_id,
                               "requestedAt": (it.requested_at - self.start) if it.requested_at is not None else None,
                               "deadline": (it.deadline - self.start) if it.deadline is not None else None}
                              for it in items]}
            if error is not None:
                step["expect"] = {"ok": False, "error": error.error_id, "meta": error.meta}
            else:
                step["expect"] = {"ok": True, "outcomes": [
                    {"ref": o.ref, "filled": o.filled,
                     **({"fill": o.fill.outcome_json()} if o.filled else
                        {"error": o.rejection.error_id, "meta": o.rejection.meta_dict})}
                    for o in result.outcomes], "state": P.state_json(self.state, self.positions, self.start)}
        self.recorder.record(step)

    def batch(self, items: List[P.Item], mode: str = "Strict") -> P.BatchResult:
        """Apply a batch at ``now``; on success the pool advances, on failure nothing changes."""
        try:
            res = P.apply_batch(self.env(), self.state, self.positions, items, self.now, mode, self.state.batchSeq)
        except LabsError as exc:
            self._record(items, mode, error=exc)
            raise
        self.state, self.positions = res.state, res.positions
        for o in res.outcomes:
            if o.filled:
                for who, amount in o.fill.payouts:
                    self.wallet[who] += amount
        for it, o in zip(items, res.outcomes):
            if o.filled and o.fill.released:
                self.receipts_out[it.requester].extend(o.fill.released)
        self._record(items, mode, result=res)
        return res

    def item(self, requester: str, tag: str, **args) -> P.Item:
        self._seq += 1
        return P.Item(requester, P.Op.make(tag, **args), f"i{self._seq:05d}", self.now, None)

    def submit(self, requester: str, tag: str, **args) -> P.Fill:
        """One intent as a one-item Strict batch; returns the fill or raises ``LabsError``."""
        res = self.batch([self.item(requester, tag, **args)], "Strict")
        return res.outcomes[0].fill

    def attempt(self, requester: str, tag: str, **args) -> Union[P.Fill, LabsError]:
        """Like ``submit`` but returns the error instead of raising it."""
        try:
            return self.submit(requester, tag, **args)
        except LabsError as exc:
            return exc

    # ------------------------------------------------------------------ actions (atoms in)
    def deposit_senior(self, who: str, a: int) -> P.Fill:
        return self.submit(who, "OpSeniorDeposit", assets=atoms_to_usd(a))

    def withdraw_senior(self, who: str, a: int) -> P.Fill:
        return self.submit(who, "OpSeniorWithdraw", assets=atoms_to_usd(a))

    def redeem_senior(self, who: str, shares: int) -> P.Fill:
        return self.submit(who, "OpSeniorRedeem", shares=atoms_to_shares(shares))

    def deposit_fl(self, who: str, a: int) -> P.Fill:
        return self.submit(who, "OpFirstLossDeposit", assets=atoms_to_usd(a))

    def withdraw_fl(self, who: str, a: int) -> P.Fill:
        return self.submit(who, "OpFirstLossWithdraw", assets=atoms_to_usd(a))

    def redeem_fl(self, who: str, shares: int) -> P.Fill:
        return self.submit(who, "OpFirstLossRedeem", shares=atoms_to_shares(shares))

    def allocate(self, a: int) -> P.Fill:
        return self.submit(self.curator, "OpCuratorAllocate", assets=atoms_to_usd(a))

    def deallocate(self, a: int) -> P.Fill:
        return self.submit(self.curator, "OpCuratorDeallocate", assets=atoms_to_usd(a))

    def post(self, who: str, pid: str, hours: Union[int, str, Decimal], expiry: int, receipt_id: Optional[str] = None,
             sku: Optional[str] = None) -> P.Fill:
        self._seq += 1
        r = P.Receipt(receipt_id or f"r{self._seq:05d}", who, Decimal(str(hours)), expiry, sku or self.p.sku)
        return self.submit(who, "OpPostCollateral", positionId=pid, receipts=[r])

    def withdraw_collateral(self, who: str, pid: str, hour_atoms: int) -> P.Fill:
        return self.submit(who, "OpWithdrawCollateral", positionId=pid, hours=atoms_to_hours(hour_atoms))

    def borrow(self, who: str, pid: str, a: int, max_fee: Optional[int] = None) -> P.Fill:
        return self.submit(who, "OpBorrow", positionId=pid, assets=atoms_to_usd(a),
                           maxFee=atoms_to_usd(a if max_fee is None else max_fee))

    def repay(self, who: str, pid: str, a: int) -> P.Fill:
        return self.submit(who, "OpRepay", positionId=pid, assets=atoms_to_usd(a))

    def repay_all(self, who: str, pid: str) -> P.Fill:
        return self.repay(who, pid, self.debt(pid))

    def liquidate(self, liquidator: str, borrower: str, pid: str, hour_atoms: Optional[int] = None,
                  max_repay: Optional[int] = None) -> P.Fill:
        pos = self.positions[pid]
        seize = pos.collateral if hour_atoms is None else hour_atoms
        cap = self.debt(pid) if max_repay is None else max_repay
        return self.submit(liquidator, "OpLiquidate", borrower=borrower, positionId=pid,
                           seizeHours=atoms_to_hours(seize), maxRepay=atoms_to_usd(cap))

    def settle(self, who: str = "anyone") -> P.Fill:
        return self.submit(who, "OpSettle")

    def collect_fees(self, shares: Optional[int] = None) -> P.Fill:
        sh = self.state.vault.curatorFeeShares if shares is None else shares
        return self.submit("anyone", "OpCollectCuratorFees", shares=atoms_to_shares(sh))

    def pay_licence(self, who: str = "anyone") -> P.Fill:
        return self.submit(who, "OpPayLicence")

    def clear_worthless(self, who: str = "anyone") -> P.Fill:
        return self.submit(who, "OpClearWorthless")

    def treasury_fund(self, a: int) -> P.Fill:
        return self.submit(self.treasury, "OpTreasuryFund", assets=atoms_to_usd(a))

    def treasury_coinvest(self, a: int) -> P.Fill:
        return self.submit(self.treasury, "OpTreasuryCoInvest", assets=atoms_to_usd(a))

    def treasury_withdraw(self, a: int) -> P.Fill:
        return self.submit(self.treasury, "OpTreasuryWithdraw", assets=atoms_to_usd(a))

    def treasury_redeem_fl(self, shares: int) -> P.Fill:
        return self.submit(self.treasury, "OpTreasuryRedeemFirstLoss", shares=atoms_to_shares(shares))

    def donate(self, who: str, a: int) -> P.Fill:
        return self.submit(who, "OpDonate", assets=atoms_to_usd(a))

    # ------------------------------------------------------------------ views (atoms out)
    def w(self) -> P.Waterfall:
        return P.waterfall(self.state, self.p, self.now)

    def senior_shares(self, who: str) -> int:
        return self.state.holdings.senior.get(who, 0)

    def fl_shares(self, who: str) -> int:
        return self.state.holdings.fl(who, self.state.vault.flGeneration)

    def senior_value(self, who: str) -> int:
        return P.senior_value(self.state, self.p, self.now, who)

    def curator_value(self) -> int:
        return P.curator_value(self.state, self.p, self.now)

    def fl_value(self, who: str) -> int:
        return P.first_loss_value(self.state, self.p, self.now, who)

    def senior_total(self) -> int:
        return self.w().senior

    def fl_claim(self) -> int:
        return self.w().firstLoss

    def senior_price(self) -> int:
        return P.senior_price(self.state, self.p, self.now)

    def hurdle(self) -> int:
        return P.hurdle(self.state.vault, self.p, self.now)

    def debt(self, pid: str) -> int:
        pos = self.positions.get(pid)
        return 0 if pos is None else P.debt_of(pos, self.state.market, self.p, self.now)

    def max_borrow(self, pid: str) -> int:
        q = self.quote()
        if isinstance(q, P.Rejection):
            raise LabsError(q.error_id, q.meta_dict)
        return P.max_borrow(self.positions[pid], q, self.p, self.now)

    def healthy(self, pid: str) -> bool:
        return P.healthy(self.positions[pid], self.state.market, self.env(), self.now)

    def licence_due(self) -> int:
        return P.licence_due(self.state.market, self.state.treasury, self.p, self.now)

    def licence_accrued(self) -> int:
        return P.licence_accrued(self.state.market, self.p, self.now)

    def supply_assets(self) -> int:
        return P.vault_supply_assets(self.state.market, self.p, self.now)
