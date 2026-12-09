"""The vault invariant handler (a port of the Solidity ``VaultHandler`` in ``VaultInvariant.t.sol``).

What it does
------------
Foundry's invariant fuzzer calls random handler functions (deposit, redeem, lend, borrow,
repay, let time pass, crash the price, settle, collect fees, clear a wiped-out tranche) and
checks, after every call, that the six vault invariants still hold:

1. ``theTranchesAddUpToThePool``: ``senior + firstLoss == pool`` (exact);
2. ``settlingMovesNoOnesMoney``: a settle moves no tranche value (+-3 atoms);
3. ``seniorsAreProtectedWhileFirstLossLasts``: the senior price never falls while
   first-loss capital survives (counted in ``seniorPriceDrops``, must stay 0);
4. ``seniorsStopAtTheirHurdle``: senior price <= hurdle while first-loss capital exists;
5. ``aWipedOutTrancheCanAlwaysRestart``: clear + a 1,000 deposit keeps its value;
6. ``everyoneCanGetOut``: after a full repay every holder redeems to zero shares.

``VaultHandler`` drives a ``RefPool`` the same way, with a seeded ``random.Random`` in place of
Foundry's fuzzer, and keeps the same coverage counters (losses, senior losses, excess paid,
exits) plus a count of every action so a test can prove the run exercised each path.

Canton/Daml concept
-------------------
Every handler call becomes one or two ``PoolIntent`` items applied as one-item Strict batches,
so the property is checked against the exact algorithm of ``PoolLedger_ApplyBatch``. Checks
that "try something and roll back" (Foundry ``vm.snapshotState``) are done on a deep copy,
which is what a Daml ``trySubmit`` of a doomed transaction amounts to: the ledger is unchanged.

The Solidity handler uses a ``SettableOracle`` (one collateral atom buys one loan atom,
``price = 1e36``). Two oracle modes reproduce it:

* ``"settable"`` (property tests): ``RefPool.set_price36`` overrides the quote, exactly as
  the Solidity mock does, and never goes stale.
* ``"feed"`` (Daml traces ``inv_0..7``): a real TCPI feed with ``haircutBps = 10000``, where an
  answer of 1,000,000,000,000.00000000 gives ``price36 = 10^36``. A fresh emergency print is
  published before any action that needs a price (Canton has no settable oracle).
"""

from __future__ import annotations

import copy
import dataclasses
import random
from collections import Counter
from decimal import Decimal
from typing import Dict, List, Optional

from ..atoms import atoms_to_hours, atoms_to_shares, atoms_to_usd
from ..config import DAY, DEFAULT_PARAMS, START, PoolParams
from ..errors import LabsError
from . import pool as P
from .harness import RefPool, U

PRICE_ONE = 10**36                       # SettableOracle default
FEED_ONE = 10**20                        # Numeric 8 answer atoms giving price36 = 1e36 at haircut 10000
SENIORS = ("senior1", "senior2")
JUNIORS = ("junior1", "junior2")
ACTIONS = ("seniorIn", "seniorOut", "firstLossIn", "firstLossOut", "lend", "borrow", "repay", "pass",
           "crash", "settle", "collectFees", "clearWorthless")


def handler_params(base: PoolParams = DEFAULT_PARAMS, feed: bool = False) -> PoolParams:
    """Receipts never expire inside a run (maturity 100 years out); the feed mode counts the
    full TCPI (haircut 10000) so a print can express ``price36 = 10^36``."""
    p = dataclasses.replace(base, maturity=START + 36_500 * DAY)
    if feed:
        p = dataclasses.replace(p, haircut_bps=10_000)
    return p


def _answer(atoms: int) -> str:
    return f"{atoms // 10**8}.{atoms % 10**8:08d}"


class VaultHandler:
    """The Solidity ``VaultHandler`` over the reference pool."""

    def __init__(self, oracle: str = "settable", recorder=None, params: Optional[PoolParams] = None):
        self.oracle = oracle
        self.p = params or handler_params(feed=oracle == "feed")
        if oracle == "feed":
            self.r = RefPool(self.p, answer=_answer(FEED_ONE))
        else:
            self.r = RefPool(self.p, answer=None)
            self.r.set_price36(PRICE_ONE)
        self.r.recorder = recorder
        self.counters: Counter = Counter()
        self.calls: Counter = Counter()
        self._receipt = 0

    # ------------------------------------------------------------------ oracle
    def _price(self, keep_bps: int = 10_000) -> None:
        if self.oracle == "settable":
            self.r.set_price36(PRICE_ONE * keep_bps // 10_000)
            return
        want = FEED_ONE * keep_bps // 10_000
        latest = self.r.feed.latest
        if latest is not None and latest.answer == want and latest.as_of == self.r.now:
            return
        if latest is not None and latest.as_of >= self.r.now:
            self.r.skip(1)
        self.r.publish(_answer(want), emergency=True)

    # ------------------------------------------------------------------ probes
    def senior_price(self) -> int:
        return self.r.senior_price()

    def fl_claim(self) -> int:
        return self.r.fl_claim()

    def total_supply(self) -> int:
        return self.r.state.vault.seniorSupply

    def _watched(self, fn, *args) -> None:
        before = self.senior_price()
        held = self.total_supply()
        if self.r.w().excess != 0:
            self.counters["excessPaid"] += 1
        fn(*args)
        after = self.senior_price()
        stayed = min(held, self.total_supply())
        if after < before and self.fl_claim() != 0 and (before - after) * stayed // 10**24 > 2:
            self.counters["seniorPriceDrops"] += 1

    def _try(self, who: str, tag: str, **args) -> bool:
        res = self.r.attempt(who, tag, **args)
        return not isinstance(res, LabsError)

    # ------------------------------------------------------------------ handler functions
    def seniorIn(self, who: int, assets: int) -> None:
        self.r.deposit_senior(SENIORS[who % 2], assets)

    def seniorOut(self, who: int, bps: int) -> None:
        a = SENIORS[who % 2]
        shares = self.r.senior_shares(a) * bps // 10_000
        if shares == 0:
            return
        if self._try(a, "OpSeniorRedeem", shares=atoms_to_shares(shares)):
            self.counters["seniorExits"] += 1

    def firstLossIn(self, who: int, assets: int) -> None:
        self._try(JUNIORS[who % 2], "OpFirstLossDeposit", assets=atoms_to_usd(assets))

    def firstLossOut(self, who: int, bps: int) -> None:
        a = JUNIORS[who % 2]
        shares = self.r.fl_shares(a) * bps // 10_000
        if shares == 0:
            return
        if self._try(a, "OpFirstLossRedeem", shares=atoms_to_shares(shares)):
            self.counters["firstLossExits"] += 1

    def lend(self, bps: int) -> None:
        idle = self.r.state.vault.idle * bps // 10_000
        if idle == 0:
            return
        self.r.allocate(idle)

    def borrow(self, bps: int) -> None:
        m = self.r.state.market
        assets = (m.tSA - m.tBA) * bps // 10_000
        if assets == 0:
            return
        self._receipt += 1
        self.r.post("borrower1", "p1", atoms_to_hours(assets * 2), self.p.maturity, receipt_id=f"inv-r{self._receipt}")
        self._price()
        self._try("borrower1", "OpBorrow", positionId="p1", assets=atoms_to_usd(assets), maxFee=atoms_to_usd(assets))

    def repay(self, bps: int) -> None:
        assets = self.r.debt("p1") * bps // 10_000
        if assets == 0:
            return
        self.r.repay("borrower1", "p1", assets)

    def pass_(self, elapsed: int) -> None:
        self.r.skip(elapsed)

    def crash(self, keep_bps: int) -> None:
        pos = self.r.positions.get("p1")
        if pos is None or pos.collateral == 0 or self.r.debt("p1") == 0:
            return
        self._price(keep_bps)
        if self.r.healthy("p1"):
            self._price()
            return
        self.r.liquidate("liquidator1", "borrower1", "p1")
        self._price()
        self.counters["losses"] += 1
        if self.fl_claim() == 0:
            self.counters["seniorLosses"] += 1

    def settle(self) -> None:
        self.r.settle()

    def collectFees(self, bps: int) -> None:
        shares = self.r.state.vault.curatorFeeShares * bps // 10_000
        if shares == 0:
            return
        self._try("anyone", "OpCollectCuratorFees", shares=atoms_to_shares(shares))

    def clearWorthless(self) -> None:
        if self.fl_claim() != 0:
            return
        self.r.clear_worthless()

    # ------------------------------------------------------------------ dispatcher
    def call(self, name: str, rng: random.Random) -> None:
        """One fuzzed call with Foundry ``bound`` ranges."""
        self.calls[name] += 1
        who = rng.randrange(2)
        bps = rng.randint(1, 10_000)
        fn = {
            "seniorIn": lambda: self.seniorIn(who, rng.randint(U(1), U(5_000))),
            "seniorOut": lambda: self.seniorOut(who, bps),
            "firstLossIn": lambda: self.firstLossIn(who, rng.randint(U(1), U(1_000))),
            "firstLossOut": lambda: self.firstLossOut(who, bps),
            "lend": lambda: self.lend(bps),
            "borrow": lambda: self.borrow(bps),
            "repay": lambda: self.repay(bps),
            "pass": lambda: self.pass_(rng.randint(3_600, 120 * DAY)),
            "crash": lambda: self.crash(rng.randint(500, 9_000)),
            "settle": self.settle,
            "collectFees": lambda: self.collectFees(bps),
            "clearWorthless": self.clearWorthless,
        }[name]
        self._watched(fn)

    # ------------------------------------------------------------------ checks on a copy
    def clone(self) -> "VaultHandler":
        rec, self.r.recorder = self.r.recorder, None
        try:
            twin = copy.deepcopy(self)
        finally:
            self.r.recorder = rec
        return twin

    def restart(self) -> bool:
        """``restart()``: clear a wiped-out tranche and deposit 1,000; must keep its value."""
        if self.fl_claim() != 0:
            return True
        self.r.clear_worthless()
        self.r.deposit_fl(JUNIORS[0], U(1_000))
        return self.r.fl_value(JUNIORS[0]) + 2 >= U(1_000)

    def unwind(self) -> None:
        """``unwind()``: repay everything, settle, every holder redeems, fees are collected."""
        debt = self.r.debt("p1")
        if debt:
            self.r.repay("borrower1", "p1", debt)
        self.r.settle()
        for i in range(2):
            sh = self.r.senior_shares(SENIORS[i])
            if sh:
                self.r.redeem_senior(SENIORS[i], sh)
            sh = self.r.fl_shares(JUNIORS[i])
            if sh:
                self.r.redeem_fl(JUNIORS[i], sh)
        fees = self.r.state.vault.curatorFeeShares
        if fees:
            self.r.collect_fees(fees)


KERNEL_BOUND = "everyoneCanGetOut:kernelBound"


def check_invariants(h: VaultHandler) -> List[str]:
    """The six invariants; returns the names of any that fail (empty list = all hold)."""
    failed = []
    r = h.r
    w = r.w()
    if w.senior + w.firstLoss != w.pool:
        failed.append("theTranchesAddUpToThePool")
    twin = h.clone()
    senior, fl, price = w.senior, w.firstLoss, h.senior_price()
    twin.r.settle()
    w2 = twin.r.w()
    moved = abs(twin.senior_price() - price)
    if abs(w2.senior - senior) > 3 or abs(w2.firstLoss - fl) > 3 or moved * twin.total_supply() // 10**24 > 3:
        failed.append("settlingMovesNoOnesMoney")
    if h.counters["seniorPriceDrops"] != 0:
        failed.append("seniorsAreProtectedWhileFirstLossLasts")
    if h.fl_claim() != 0 and h.total_supply() != 0:
        price, hurdle = h.senior_price(), r.hurdle()
        if price > hurdle and (price - hurdle) * h.total_supply() // 10**24 > 2:
            failed.append("seniorsStopAtTheirHurdle")
    if not h.clone().restart():
        failed.append("aWipedOutTrancheCanAlwaysRestart")
    twin = h.clone()
    try:
        twin.unwind()
        if twin.r.state.vault.seniorSupply != 0 or twin.r.state.vault.flSupply != 0:
            failed.append("everyoneCanGetOut")
    except LabsError as exc:
        # A wide-path MathDomain is the Numeric-0 kernel bound (divisor >= 10^29), reached when
        # repeated wipe-outs inflate the market's supply shares. It is tagged separately so a
        # campaign can tell this known kernel limit from a genuine accounting failure.
        if exc.error_id == "labs/MathDomain" and exc.meta.get("path") == "wide":
            failed.append(KERNEL_BOUND)
        else:
            failed.append("everyoneCanGetOut")
    return failed


def run(seed: int, actions: int = 64, oracle: str = "settable", recorder=None, check_every: int = 1,
        effective: bool = False):
    """One seeded run; returns ``(handler, failures)`` where failures lists ``(call, name)``.

    With ``effective=True`` (trace mode) only calls that reach the ledger count towards
    ``actions``: a handler call that returns early (a redeem of zero shares, a crash with no
    debt) produces no Daml step, so the trace still holds ``actions`` ledger actions."""
    rng = random.Random(seed)
    h = VaultHandler(oracle, recorder)
    failures = []
    done = calls = 0
    while done < actions and calls < actions * 50:
        before = len(recorder.steps) if (effective and recorder is not None) else None
        h.call(rng.choice(ACTIONS), rng)
        calls += 1
        if before is None or len(recorder.steps) > before:
            done += 1
        if check_every and calls % check_every == 0:
            failures.extend((calls - 1, name) for name in check_invariants(h))
    return h, failures


def repeated_wipeouts(cycles: int = 15, oracle: str = "settable", recorder=None) -> VaultHandler:
    """``test_repeatedWipeOutsNeverBlockNewCapital``: deposit, lend, borrow, crash to 5%,
    repay, clear; ``cycles`` times. Asserts as it goes (raises AssertionError)."""
    h = VaultHandler(oracle, recorder)
    h.seniorIn(0, U(5_000))
    for _ in range(cycles):
        h.firstLossIn(0, U(1_000))
        h.lend(10_000)
        h.borrow(10_000)
        h.crash(500)
        h.repay(10_000)
        assert h.fl_claim() == 0, "wiped out"
        h.clearWorthless()
        assert h.r.state.vault.flSupply == 0, "and cleared"
    return h
