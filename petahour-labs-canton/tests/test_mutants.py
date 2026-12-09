"""Mutation witnesses T-MUT (BUILD_SPEC c.4): the 41 Labs behaviours, re-expressed in Python.

What this file proves
---------------------
The Solidity proof of concept was mutation-tested: each of its Labs mutants (a deliberately
broken line in a contract) had to make at least one test fail. BUILD_SPEC c.4 groups those
mutants into **41 behaviours** and names the witness tests that must catch each one. Phase 0
of the Canton port asks the same of the Python reference (``reference/pool.py``, the twin of
the Daml module ``Labs.Pool.Logic``): break the behaviour, run the witnesses, require a failure.

How a mutation is applied (in-process, no files touched)
--------------------------------------------------------
1. Take the target function's source (``inspect.getsource``), replace one exact snippet
   (the snippet must occur exactly once, so a refactor that moves it fails loudly here instead
   of silently testing nothing).
2. Compile it with the module's own globals and rebind it **everywhere** the original object is
   referenced (``from .oracle import quote`` in the harness is a second reference, for example).
   Dict targets (``OP_CLASS``) are patched in place. Class methods are swapped on the class.
3. Run the witnesses. The mutant is *killed* if at least one raises; ``finally`` restores the
   original objects, so the rest of the suite always sees unmutated code.

Each c.4 behaviour can hold several variants (one per EVM mutant it groups); every variant must
be killed by the c.4 witnesses or by the behaviour's ``pins``: other tests of this suite that catch
it where the Python tests are split differently from the Solidity ones (variants 18a, 18b, 20b,
24, 25, 27c, 27d and 28 are caught only by a pin; 26b only by the supplementary witness
``witness_donation_is_not_first_loss_capital`` below). ``EVM_RUN`` maps the 56 Labs entries of the 7 November 2026 Solidity mutation run
(55 Labs contracts + ``MemberRegistry``) onto these variants; one entry ("anyone can bind the
tranche") has no Python twin because the kernel has no bind operation at all: binding is a
Daml controller rule, witnessed by ``Test.FirstLoss`` (T-FLY-33 skips here).
"""

from __future__ import annotations

import __future__
import contextlib
import importlib
import inspect
import sys
import textwrap
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple

import pytest

from petahour_canton.errors import LabsError

MODULES = {
    "pool": "petahour_canton.reference.pool",
    "oracle": "petahour_canton.reference.oracle",
    "config": "petahour_canton.config",
    "world": "petahour_canton.orchestrator.world",
}
WITNESS_MODULES = {
    "lending": "test_reference_lending",
    "fees": "test_reference_fees",
    "firstloss": "test_reference_firstloss",
    "invariants": "test_reference_invariants",
    "oracle": "test_reference_oracle",
}


class MutationNotApplied(AssertionError):
    """The snippet to mutate was not found exactly once (the source moved on)."""


@dataclass(frozen=True)
class Variant:
    """One concrete mutation: replace ``old`` by ``new`` in ``target`` (or add dict keys)."""

    label: str
    target: str                       # "pool._apply", "config.PoolParams.validate", "pool.OP_CLASS"
    old: Optional[str]
    new: object
    evm: Tuple[str, ...] = ()         # the EVM mutants this variant re-expresses


@dataclass(frozen=True)
class Behaviour:
    number: int
    name: str
    variants: Tuple[Variant, ...]
    witnesses: Tuple[str, ...]          # the c.4 "Killed by" column, in Python names
    pins: Tuple[str, ...] = ()          # extra tests of this suite where the Python split differs


# ------------------------------------------------------------------------------ the engine
def _resolve(target: str):
    mod_key, _, attr = target.partition(".")
    mod = importlib.import_module(MODULES[mod_key])
    if "." in attr:
        cls_name, name = attr.split(".", 1)
        return mod, getattr(mod, cls_name), name
    return mod, mod, attr


@contextlib.contextmanager
def applied(v: Variant):
    """Apply ``v`` for the duration of the block (see the module docstring)."""
    mod, owner, name = _resolve(v.target)
    orig = owner.__dict__[name] if isinstance(owner, type) else getattr(owner, name)
    if isinstance(orig, dict):                                 # e.g. OP_CLASS: add keys in place
        added = [k for k in v.new if k not in orig]
        if not added:
            raise MutationNotApplied(f"{v.label}: keys already present")
        orig.update(v.new)
        try:
            yield
        finally:
            for k in added:
                del orig[k]
        return
    src = textwrap.dedent(inspect.getsource(orig))
    if src.count(v.old) != 1:
        raise MutationNotApplied(f"{v.label}: snippet found {src.count(v.old)} times in {v.target}")
    code = compile(src.replace(v.old, v.new), f"<mutant {v.label}>", "exec",
                   flags=__future__.annotations.compiler_flag, dont_inherit=True)
    ns: dict = {}
    exec(code, mod.__dict__, ns)                               # module globals: late-bound calls see patches
    mutant = ns[name]
    undo: List[Callable[[], None]] = []
    if isinstance(owner, type):
        setattr(owner, name, mutant)
        undo.append(lambda: setattr(owner, name, orig))
    else:
        for m in list(sys.modules.values()):
            mname = getattr(m, "__name__", "") or ""
            if not (mname.startswith("petahour_canton") or mname.startswith("test_")):
                continue
            d = getattr(m, "__dict__", None) or {}
            for k, val in list(d.items()):
                if val is orig:
                    d[k] = mutant
                    undo.append(lambda d=d, k=k: d.__setitem__(k, orig))
    try:
        yield
    finally:
        for f in undo:
            f()


def _witness(spec: str) -> Callable[[], None]:
    """``"fees:T_FEE_17"`` -> the test function (called with its declared parameter)."""
    kind, _, key = spec.partition(":")
    if kind == "local":
        return globals()[f"witness_{key}"]
    mod = importlib.import_module(WITNESS_MODULES[kind])
    names = [n for n in dir(mod) if n.startswith("test_") and (n.startswith(f"test_{key}_") or n == f"test_{key}")
             and "heavy" not in n]
    if len(names) != 1:
        raise LookupError(f"witness {spec}: {names}")
    fn = getattr(mod, names[0])
    kwargs = {}
    for mark in getattr(fn, "pytestmark", []):
        if mark.name in ("xfail", "skip", "skipif"):          # an expected failure kills nothing
            raise LookupError(f"witness {spec} is marked {mark.name}")
        if mark.name == "parametrize":
            kwargs[mark.args[0]] = list(mark.args[1])[0]
    return lambda: fn(**kwargs)


def killed_by(v: Variant, witnesses, *, first: bool = True) -> List[str]:
    """Witnesses that fail under ``v`` (empty = the mutant survived); stops at the first by default."""
    out = []
    with applied(v):
        for spec in witnesses:
            if first and out:
                break
            try:
                _witness(spec)()
            except (Exception, pytest.fail.Exception) as exc:  # AssertionError, LabsError, pytest.raises' Failed
                out.append(f"{spec}: {type(exc).__name__}")     # (a skip is not a kill: it propagates)
    return out


# ------------------------------------------------------------------------------ local witnesses
def witness_receipt_owner_must_be_eligible():
    """T-RCP-04/05 twin on the World: a receipt is never issued to an ineligible owner."""
    from petahour_canton.orchestrator import World

    w = World.offline()
    w.bootstrap()
    w.onboard("host1")
    w.register_passport("host1", "P-1", "B200", 8)
    w.attest("P-1")
    with pytest.raises(LabsError) as e:
        w.mint_receipt("host1", 10, 30 * 86_400, owner="sanctioned")
    assert e.value.error_id == "labs/NotEligible"


def witness_donation_is_not_first_loss_capital():
    """Supplementary (26b): ``OpDonate`` adds idle cash to the pool; it books no first-loss capital
    (in Solidity only the tranche can call ``fundFirstLoss``)."""
    from petahour_canton.reference.harness import RefPool, U
    from petahour_canton.reference.traces import f_book

    r = f_book(RefPool())
    cap, idle = r.state.vault.firstLossCapital, r.state.vault.idle
    r.donate("anyone", U(100))
    assert r.state.vault.firstLossCapital == cap and r.state.vault.idle == idle + U(100)


# ------------------------------------------------------------------------------ c.4 table
def V(label, target, old, new, *evm):
    return Variant(label, target, old, new, tuple(evm))


_DEP_SETTLE = "settle(s, p, t)\n        v.idle += a\n        v.seniorSupply += sh"
_COINVEST = 'elif tag == "OpTreasuryCoInvest":\n        if req != ctx.env.treasury:\n            raise _fail("NotTreasury", who=req)\n        _clear_licence(ctx, s, fill)'
_TWITHDRAW = 'elif tag == "OpTreasuryWithdraw":\n        if req != ctx.env.treasury:\n            raise _fail("NotTreasury", who=req)\n        _clear_licence(ctx, s, fill)'

BEHAVIOURS: Tuple[Behaviour, ...] = (
    Behaviour(1, "receipt transfer unrestricted", (
        V("01", "world.World.mint_receipt", "if new_owner != host_id and not self.eligible(new_owner):", "if False:",
          "receipt transfer unrestricted"),), ("local:receipt_owner_must_be_eligible",)),
    Behaviour(2, "bad debt charged repeatedly", (
        V("02", "pool.settle", "v.badDebtBooked = m.badDebtTotal", "pass", "bad debt charged repeatedly"),),
        ("lending:T_LEND_12",)),
    Behaviour(3, "origination fee not taken from the loan", (
        V("03", "pool._apply", "m.marketCash -= a\n        s.treasury.cash += fee\n        fill.assetsOut, fill.fee = a - fee, fee\n        fill.payouts.append((req, a - fee))",
          "m.marketCash -= a + fee\n        s.treasury.cash += fee\n        fill.assetsOut, fill.fee = a, fee\n        fill.payouts.append((req, a))",
          "origination fee not taken from the loan"),), ("fees:T_FEE_01", "fees:T_FEE_02")),
    Behaviour(4, "rollovers pay origination again", (
        V("04", "pool._apply", "pos.feePaidUpTo = bal", "pass", "rollovers pay origination again"),), ("fees:T_FEE_03",)),
    Behaviour(5, "licence clock loses time", (
        V("05", "pool.accrue", "m.loanSeconds, m.tSA, m.tBA, m.lastAccrual = ls, sa, ba, t",
          "m.tSA, m.tBA, m.lastAccrual = sa, ba, t", "licence clock loses time"),), ("fees:T_FEE_19",)),
    Behaviour(6, "a senior loss comes off the mark", (
        V("06", "pool.waterfall", "mark = sub_floor0(v.highWater, absorbed)", "mark = sub_floor0(v.highWater, new_loss)",
          "a senior loss comes off the mark"),), ("fees:T_FEE_13",)),
    Behaviour(7, "a covered loss stays on the mark", (
        V("07", "pool.waterfall", "mark = sub_floor0(v.highWater, absorbed)", "mark = v.highWater",
          "a covered loss stays on the mark"),), ("fees:T_FEE_12",)),
    Behaviour(8, "the mark falls with the vault", (
        V("08", "pool.settle", "v.highWater = w.pool if w.fee != 0 else w.mark", "v.highWater = w.pool",
          "the mark falls with the vault"),), ("fees:T_FEE_14",)),
    Behaviour(9, "curator paid twice or double", (
        V("09a", "pool.settle", "v.highWater = w.pool if w.fee != 0 else w.mark", "v.highWater = w.mark",
          "the curator is paid twice for one gain"),
        V("09b", "pool.waterfall", "(pool - mark) * p.curator_fee_bps // BPS", "(pool - mark) * 2 * p.curator_fee_bps // BPS",
          "curator paid double")), ("fees:T_FEE_06", "fees:T_FEE_17")),
    Behaviour(10, "deposits counted as income", (
        V("10", "pool._apply", "v.highWater += a\n        fill.assetsIn, fill.sharesMinted = a, sh",
          "fill.assetsIn, fill.sharesMinted = a, sh", "deposits counted as income"),), ("fees:T_FEE_08",)),
    Behaviour(11, "withdrawals not taken off the mark", (
        V("11", "pool._senior_exit", "v.highWater -= min(a, v.highWater)", "pass", "withdrawals not taken off the mark"),),
        ("fees:T_FEE_10",)),
    Behaviour(12, "quoted or deposit price ignores the fee", (
        V("12a", "pool.to_assets", "v.seniorSupply + fee_shares(w, v) + OFF", "v.seniorSupply + OFF",
          "quoted value ignores the fee"),
        V("12b", "pool.to_shares", "v.seniorSupply + fee_shares(w, v) + OFF", "v.seniorSupply + OFF",
          "deposit price ignores the fee")), ("fees:T_FEE_07", "fees:T_FEE_09")),
    Behaviour(13, "last lender leaves the fee behind", (
        V("13", "pool._senior_exit", "settle(s, p, t)", "pass", "last lender leaves the fee behind"),), ("fees:T_FEE_11",)),
    Behaviour(14, "seniors earn without limit", (
        V("14", "pool.waterfall", "if before_excess > cap:", "if False:", "seniors earn without limit"),),
        ("firstloss:T_FLY_06", "invariants:invariants_standard")),
    Behaviour(15, "the curator's fee comes out of the seniors' yield", (
        V("15", "pool.waterfall", "WAD * OFF) - 1 + fee", "WAD * OFF) - 1",
          "the curator's fee comes out of the seniors' yield"),), ("fees:T_FEE_06", "firstloss:T_FLY_01")),
    Behaviour(16, "losses never reach first-loss", (
        V("16", "pool.waterfall", "absorbed = min(new_loss, capital0)", "absorbed = 0",
          "losses never reach first-loss capital"),), ("lending:T_LEND_10", "firstloss:T_FLY_10")),
    Behaviour(17, "the excess vanishes", (
        V("17", "pool.waterfall", "capital + excess, before_excess - excess)", "capital, before_excess - excess)",
          "the excess vanishes"),), ("invariants:invariants_standard", "firstloss:T_FLY_01")),
    Behaviour(18, "senior value includes first-loss money", (
        V("18a", "pool.to_assets", "sh, w.senior + 1,", "sh, w.pool + 1,", "senior value includes first-loss money"),
        V("18b", "pool.to_shares", "w.senior + 1)", "w.pool + 1)", "senior value includes first-loss money")),
        ("firstloss:T_FLY_05", "firstloss:T_FLY_07"), ("fees:T_FEE_09", "firstloss:T_FLY_01")),
    Behaviour(19, "the hurdle never rises", (
        V("19", "pool.hurdle", "return v.hurdleIndex + mul_div_floor(v.hurdleIndex, p.senior_yield_bps * dt(v.lastSettled, t), BPS * YEAR)",
          "return v.hurdleIndex", "the yield hurdle never rises"),), ("firstloss:T_FLY_08", "firstloss:T_FLY_09")),
    Behaviour(20, "settling loses the yield or counts days twice", (
        V("20a", "pool.settle", "v.hurdleIndex = hurdle(v, p, t)", "pass", "settling loses the yield earned so far"),
        V("20b", "pool.settle", "v.lastSettled = t", "pass", "settling counts the same days twice")),
        ("firstloss:T_FLY_09", "invariants:invariants_standard"), ("firstloss:T_FLY_06", "firstloss:T_FLY_08")),
    Behaviour(21, "dust stays owed to nobody", (
        V("21", "pool.waterfall", "capital0 = 0 if v.flSupply == 0 else v.firstLossCapital", "capital0 = v.firstLossCapital",
          "dust stays owed to nobody"),), ("firstloss:T_FLY_26",)),
    Behaviour(22, "the hurdle ignores interest kept by seniors", (
        V("22", "pool.settle", "if price > v.hurdleIndex:", "if False:", "the hurdle ignores interest kept by seniors"),),
        ("firstloss:T_FLY_24",)),
    Behaviour(23, "the next senior inherits an old hurdle", (
        V("23", "pool.hurdle", "if v.seniorSupply == 0:", "if False:", "the next senior inherits an old hurdle"),),
        ("firstloss:T_FLY_29",)),
    Behaviour(24, "a deposit skips settlement", (
        V("24", "pool._apply", _DEP_SETTLE, _DEP_SETTLE.replace("settle(s, p, t)\n        ", ""),
          "a deposit skips settlement"),), ("fees:T_FEE_09", "firstloss:T_FLY_23"),
        ("firstloss:T_FLY_29",)),
    Behaviour(25, "a late investor catches past earnings", (
        V("25", "pool._fl_deposit", "settle(s, p, t)", "pass", "a late investor catches past earnings"),),
        ("firstloss:T_FLY_23",), ("firstloss:T_FLY_14", "firstloss:T_FLY_24")),
    Behaviour(26, "anyone can draw or book first-loss capital", (
        V("26a", "pool._apply", "_owner_check(op, req)\n        bal = s.holdings.fl(req, v.flGeneration)",
          "req = op.get(\"holdingsOwner\") or req\n        bal = s.holdings.fl(req, v.flGeneration)",
          "anyone can draw first-loss money"),
        V("26b", "pool._apply", "v.idle += a\n        fill.assetsIn = a\n\n    elif tag == \"HkBurnStale\":",
          "v.idle += a\n        v.firstLossCapital += a\n        fill.assetsIn = a\n\n    elif tag == \"HkBurnStale\":",
          "anyone can book first-loss capital")),
        ("lending:T_LEND_17", "firstloss:T_FLY_38"), ("local:donation_is_not_first_loss_capital",)),
    Behaviour(27, "first-loss exit not recorded, stays on the mark, or raises no cash", (
        V("27a", "pool._fl_deposit", "v.firstLossCapital += a", "pass", "first-loss capital not recorded"),
        V("27b", "pool._fl_deposit", "v.highWater += a", "pass", "first-loss money counted as income"),
        V("27c", "pool._fl_exit", "v.firstLossCapital -= a", "pass", "first-loss exit not recorded"),
        V("27d", "pool._fl_exit", "v.highWater -= min(a, v.highWater)", "pass", "first-loss exit stays on the mark"),
        V("27e", "pool._fl_exit", "raise_cash(s, p, a, t)", "pass", "first-loss exit raises no cash")),
        ("firstloss:T_FLY_27", "firstloss:T_FLY_28"), ("fees:T_FEE_08", "fees:T_FEE_13", "invariants:invariants_standard")),
    Behaviour(28, "first-loss can leave ahead of a loss", (
        V("28", "pool._fl_exit", "settle(s, p, t)", "pass", "first-loss can leave ahead of a loss"),),
        ("firstloss:T_FLY_11",), ("firstloss:T_FLY_28",)),
    Behaviour(29, "a shortfall follows new first-loss money", (
        V("29", "pool.settle", "v.badDebtBooked = m.badDebtTotal", "v.badDebtBooked += w.absorbed",
          "a shortfall follows new first-loss money"),), ("firstloss:T_FLY_14",)),
    Behaviour(30, "the tranche or treasury can be rebound", (
        V("30a", "pool.OP_CLASS", None, {"OpBindTranche": 6}, "the tranche can be rebound"),
        V("30b", "pool.OP_CLASS", None, {"OpSetTreasury": 6}, "treasury can be rebound")),
        ("firstloss:T_FLY_32", "fees:T_FEE_27")),
    Behaviour(31, "anyone can lend or pull the pool", (
        V("31a", "pool._apply", "if req != ctx.env.curator:", 'if req != ctx.env.curator and tag != "OpCuratorAllocate":',
          "anyone can lend the pool"),
        V("31b", "pool._apply", "if req != ctx.env.curator:", 'if req != ctx.env.curator and tag != "OpCuratorDeallocate":',
          "anyone can pull the pool from the market")), ("lending:T_LEND_15",)),
    Behaviour(32, "anyone can burn valuable shares", (
        V("32", "pool._apply", "if waterfall(s, p, t).firstLoss != 0:", "if False:",
          "anyone can burn valuable first-loss shares"),), ("firstloss:T_FLY_16",)),
    Behaviour(33, "clearing moves a loss onto seniors", (
        V("33", "pool._apply", "settle(s, p, t)\n        if waterfall(s, p, t).firstLoss != 0:",
          "if waterfall(s, p, t).firstLoss != 0:", "clearing shares moves a loss onto seniors"),),
        ("firstloss:T_FLY_17",)),
    Behaviour(34, "any senior yield accepted", (
        V("34", "config.PoolParams.validate", "if self.senior_yield_bps == 0 or self.senior_yield_bps > BPS:", "if False:",
          "any senior yield accepted"),), ("firstloss:T_FLY_34",)),
    Behaviour(35, "fee recipient can block depositors", (
        V("35", "pool._apply", "op, req, tag = item.op, item.requester, item.op.tag\n",
          "op, req, tag = item.op, item.requester, item.op.tag\n"
          "    if fee_shares(waterfall(s, p, t), v):           # minting the fee needs an eligible recipient\n"
          "        _eligible(ctx, ctx.env.treasury)\n",
          "fee recipient can block depositors"),), ("fees:T_FEE_15",)),
    Behaviour(36, "licence paid repeatedly", (
        V("36", "pool._pay_licence", "tr.licencePaid += paid", "pass", "licence paid repeatedly"),),
        ("fees:T_FEE_21", "fees:T_FEE_22")),
    Behaviour(37, "Labs withdraws or co-invests ahead of the licence", (
        V("37a", "pool._clear_licence", "if due != 0:", "if False:", "Labs can withdraw ahead of the licence"),
        V("37b", "pool._apply", _TWITHDRAW, _TWITHDRAW.replace("\n        _clear_licence(ctx, s, fill)", ""),
          "withdrawal skips the licence"),
        V("37c", "pool._apply", _COINVEST, _COINVEST.replace("\n        _clear_licence(ctx, s, fill)", ""),
          "Labs co-invests ahead of the licence")),
        ("fees:T_FEE_23", "fees:T_FEE_24", "firstloss:T_FLY_37")),
    Behaviour(38, "anyone moves Labs' money", (
        V("38a", "pool._apply", _COINVEST, _COINVEST.replace("if req != ctx.env.treasury:", "if False:"),
          "anyone can co-invest Labs' money"),
        V("38b", "pool._apply", "if treasury_op and req != ctx.env.treasury:", "if False:",
          "anyone can pull Labs' co-investment"),
        V("38c", "pool._apply", _TWITHDRAW, _TWITHDRAW.replace("if req != ctx.env.treasury:", "if False:"),
          "anyone can withdraw Labs' money")),
        ("fees:T_FEE_25", "firstloss:T_FLY_38", "lending:T_LEND_17")),
    Behaviour(39, "healthy positions liquidatable", (
        V("39", "pool._apply", "if healthy(pos, m, ctx.env, t):\n            raise _fail(\"PositionHealthy\")",
          "if False:\n            raise _fail(\"PositionHealthy\")", "healthy positions liquidatable"),),
        ("lending:T_LEND_06",)),
    Behaviour(40, "stale prices accepted", (
        V("40", "oracle.quote", "if age > cfg.max_staleness:", "if False:", "stale prices accepted"),),
        ("lending:T_LEND_07", "oracle:stale_boundary_is_inclusive")),
    Behaviour(41, "frozen wallets stay eligible", (
        V("41", "pool._eligible", "if not ctx.env.eligible(who):", "if False:", "frozen wallets stay eligible"),),
        ("lending:T_LEND_16", "lending:T_LEND_08")),
)

#: The Labs entries of the Solidity mutation run (7 November 2026): 55 in labs/ + MemberRegistry.
EVM_RUN: Tuple[str, ...] = (
    "stale prices accepted", "receipt transfer unrestricted", "bad debt charged repeatedly",
    "origination fee not taken from the loan", "rollovers pay origination again", "licence clock loses time",
    "a senior loss comes off the mark", "a covered loss stays on the mark", "the mark falls with the vault",
    "the curator is paid twice for one gain", "curator paid double", "deposits counted as income",
    "withdrawals not taken off the mark", "quoted value ignores the fee", "deposit price ignores the fee",
    "last lender leaves the fee behind", "seniors earn without limit",
    "the curator's fee comes out of the seniors' yield", "losses never reach first-loss capital",
    "the excess vanishes", "senior value includes first-loss money", "the yield hurdle never rises",
    "settling loses the yield earned so far", "settling counts the same days twice", "dust stays owed to nobody",
    "the hurdle ignores interest kept by seniors", "the next senior inherits an old hurdle",
    "a deposit skips settlement", "a late investor catches past earnings", "anyone can draw first-loss money",
    "anyone can book first-loss capital", "first-loss capital not recorded", "first-loss money counted as income",
    "first-loss exit not recorded", "first-loss exit stays on the mark", "first-loss can leave ahead of a loss",
    "first-loss exit raises no cash", "a shortfall follows new first-loss money", "the tranche can be rebound",
    "anyone can bind the tranche", "anyone can lend the pool", "anyone can pull the pool from the market",
    "anyone can burn valuable first-loss shares", "clearing shares moves a loss onto seniors",
    "any senior yield accepted", "fee recipient can block depositors", "licence paid repeatedly",
    "Labs can withdraw ahead of the licence", "withdrawal skips the licence", "Labs co-invests ahead of the licence",
    "anyone can co-invest Labs' money", "anyone can pull Labs' co-investment", "anyone can withdraw Labs' money",
    "treasury can be rebound", "healthy positions liquidatable", "frozen wallets stay eligible",
)
#: EVM mutants with no Python twin, and where they are witnessed instead.
DAML_ONLY = {"anyone can bind the tranche": "Daml controller rule; Test.FirstLoss (T-FLY-33)"}


def coverage() -> Dict[str, List[str]]:
    """EVM mutant name -> the Python variant labels that re-express it."""
    out: Dict[str, List[str]] = {name: [] for name in EVM_RUN}
    for b in BEHAVIOURS:
        for v in b.variants:
            for name in v.evm:
                out.setdefault(name, []).append(v.label)
    return out


# ------------------------------------------------------------------------------ the tests
def test_table_has_41_behaviours_in_order():
    assert [b.number for b in BEHAVIOURS] == list(range(1, 42))


def test_every_evm_labs_mutant_is_mapped():
    """All 56 Labs entries of the EVM run map to a Python variant, except the Daml-only one."""
    assert len(EVM_RUN) == 56 and len(set(EVM_RUN)) == 56
    cov = coverage()
    assert set(cov) == set(EVM_RUN)                            # no variant names an unknown mutant
    missing = sorted(n for n, labels in cov.items() if not labels)
    assert missing == sorted(DAML_ONLY)


def test_witnesses_pass_unmutated():
    """Sanity: every witness passes on the real code (else a 'kill' would mean nothing)."""
    for spec in sorted({w for b in BEHAVIOURS for w in b.witnesses + b.pins}):
        _witness(spec)()


@pytest.mark.parametrize("behaviour", BEHAVIOURS, ids=[f"{b.number:02d}" for b in BEHAVIOURS])
def test_mutant_killed(behaviour: Behaviour):
    survivors = []
    for v in behaviour.variants:
        if not killed_by(v, behaviour.witnesses + behaviour.pins):
            survivors.append(v.label)
    assert not survivors, f"c.4 #{behaviour.number} ({behaviour.name}): survived {survivors}"


def test_mutations_are_undone():
    """After a mutation the original objects are back (the rest of the suite sees real code)."""
    from petahour_canton.reference import pool as P
    from petahour_canton.reference import harness as H
    from petahour_canton.reference import oracle as O

    before = (P.waterfall, P._apply, O.quote, H.quote, dict(P.OP_CLASS))
    for b in (BEHAVIOURS[5], BEHAVIOURS[29], BEHAVIOURS[39]):
        for v in b.variants:
            with applied(v):
                pass
    assert (P.waterfall, P._apply, O.quote, H.quote, dict(P.OP_CLASS)) == before


def test_a_moved_snippet_fails_loudly():
    bogus = Variant("xx", "pool.waterfall", "this text is not in waterfall", "pass")
    with pytest.raises(MutationNotApplied):
        with applied(bogus):
            pass
