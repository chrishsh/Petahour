"""The PoC scenarios ``s01`` .. ``s17`` (BUILD_SPEC d.1 and the notebook plan, section e).

Every scenario is a function that returns a :class:`~.checks.ScenarioResult`: the pinned claims it
checked (``checks``, each one raises at once when it fails), the tables the notebook shows
(``tables``), raw values for charts (``data``) and the :class:`~.world.World` it ran on.

Two kinds of scenario
---------------------
* **The main S6 timeline** (``s01`` -> ``s07``, then ``s10``): one simulated Canton network that
  the notebook walks through cell by cell -- onboarding, oracle prints, a GPU passport and its
  attestation, warehouse receipts, deposits, two loans, a day of interest, the crash print and a
  liquidation. Each of these takes the ``World`` of the previous step; called with no argument it
  builds that World by replaying the earlier steps (:func:`main_world`).
* **Side studies** on fresh simulators or forks (``s08``, ``s09``, ``s11`` .. ``s17``): the
  licence clock, the first-loss model book, the 500-position crash, a first-loss wipe-out, BFT
  and confirmation faults, privacy, reassignment, traffic cost and the EVM comparison. Side demos
  never disturb the main timeline (``World.fork`` is a deep copy of the simulated network).

Units: amounts are Decimal USD at the API and integer "atoms" (10^-6 USD) inside, exactly as in
Daml's ``Labs.Units``. "At cents" means within half a cent (5,000 atoms).
"""

from __future__ import annotations

import copy
import dataclasses
import math
from decimal import Decimal
from typing import Callable, Dict, List, Optional, Sequence

from ..atoms import atoms_to_usd, hours_to_atoms, usd_to_atoms
from ..config import DAY, DEFAULT_PARAMS, INCENTIVE_WAD, START, WAD
from ..errors import LabsError, TransportError
from ..ledger import templates as T
from ..reference import model as M
from ..reference import pool as P
from ..reference import traces as TR
from .checks import CheckLog, ScenarioResult
from .world import World

CENT = Decimal("0.005")                 # "at cents": half a cent either way
YEAR = 365 * DAY

#: The users of the main timeline (each gets a ``LabsMember`` credential in s01).
MAIN_USERS = ("senior1", "senior2", "junior1", "borrower1", "borrower2", "liquidator1", "anyone", "host1")
#: The order of the main S6 timeline.
TIMELINE = ("s01_onboarding", "s02_tcpi", "s03_attestation", "s04_receipts", "s05_deposits", "s06_borrow",
            "s07_settle", "s10_liquidation")


def usd(atoms) -> Decimal:
    """USD atoms (int, or the decimal text of a fill field) -> Decimal USD (6 dp)."""
    return atoms_to_usd(int(atoms))


# ==================================================================================================
# Plumbing
# ==================================================================================================
class _Run:
    """Collects one scenario's checks (also into the World's log, so ``w.checks()`` sees them)."""

    def __init__(self, name: str, w: Optional[World] = None):
        self.log = CheckLog(scenario=name)
        self.res = ScenarioResult(name, world=w)

    @property
    def w(self) -> Optional[World]:
        return self.res.world

    def _keep(self, c):
        if self.w is not None and c not in self.w.checklog.items:
            self.w.checklog.items.append(c)
        return c

    def check(self, name, expected, actual, tol=0, **kw):
        try:
            return self._keep(self.log.check(name, expected, actual, tol, **kw))
        except AssertionError:
            self._keep(self.log.items[-1])
            raise

    def cents(self, name, pin, atoms):
        """Check a USD amount (atoms) against a pin at cent precision."""
        return self.check(name, Decimal(str(pin)), usd(atoms), CENT)

    def expect_error(self, name, error_id, fn: Callable, **meta):
        try:
            return self._keep(self.log.expect_error(name, error_id, fn, **meta))
        except AssertionError:
            self._keep(self.log.items[-1])
            raise

    def table(self, key: str, df) -> None:
        self.res.tables[key] = df

    def note(self, text: str) -> None:
        self.res.notes.append(text)

    def done(self) -> ScenarioResult:
        self.res.checks = list(self.log.items)
        return self.res


def main_world(upto: Optional[str] = None, *, results: Optional[list] = None) -> World:
    """A fresh simulated World advanced through the main timeline up to (not including) ``upto``."""
    w = World.offline(mode="Parity", topology="poc")
    for name in TIMELINE:
        if name == upto:
            break
        r = SCENARIOS[name](w)
        if results is not None:
            results.append(r)
    return w


def _fill(w: World, iid: str) -> dict:
    return w.outcomes[iid]


def _receipt_of(w: World, owner: str, hours: int) -> str:
    """The id of ``owner``'s (unpledged) receipt of ``hours`` GPU-hours."""
    pid = w.party(owner)
    for rid, r in w.receipts.items():
        if r["owner"] == pid and int(r["hours"]) == hours and rid not in w.pledged:
            return rid
    raise KeyError(f"no {hours} h receipt for {owner}")


# ==================================================================================================
# s01 .. s07, s10: the main S6 timeline
# ==================================================================================================
def s01_onboarding(w: Optional[World] = None) -> ScenarioResult:
    """N04-N07. Bootstrap the network; KYC-screen and credential the users; freeze and unfreeze.

    Canton concept: ``labs-ops`` is a *decentralized party*, hosted on three participants (P-L,
    P-T, P-A) with confirmation threshold 2, so no single operator can act for it. Compliance
    data stays off-ledger: only ``caseRef``, country, class and flags reach the ledger.
    """
    import pandas as pd

    from ..mocks.kyc import TW_FLAG

    w = w or World.offline(mode="Parity", topology="poc")
    run = _Run("s01_onboarding", w)
    parties = w.bootstrap()
    run.table("parties", parties)
    ops = parties.set_index("name").loc["ops"]
    run.check("labs-ops confirmation threshold", 2, int(ops["threshold"]))
    run.check("labs-ops hosted on P-L, P-T and P-A", "P-A,P-L,P-T",
              ",".join(sorted(h.split(":")[0] for h in ops["hosts"].split(", "))))
    for n in MAIN_USERS:
        run.check(f"{n} receives a LabsMember credential", "credential", w.onboard(n)["result"])
    tw = w.onboard("twSupplier", country="TW")
    run.check("a Taiwan supplier is credentialed with the legal-review flag", True, TW_FLAG in tw["flags"])
    run.expect_error("a denied party is refused (screening Deny)", "labs/ScreeningNotClear",
                     lambda: w.onboard("sanctioned"))
    run.expect_error("a retail investor is refused", "labs/InstitutionalOnly",
                     lambda: w.onboard("retail", investor_class="retail"))
    run.table("screenings", pd.DataFrame(w.screenings))
    # N07: the officer freezes at once; unfreezing needs 2 of the 3 members
    w.freeze("anyone")
    run.check("a frozen party is not eligible", False, w.eligible("anyone"))
    run.expect_error("unfreeze with one approval", "labs/VoteThreshold",
                     lambda: w.unfreeze("anyone", approvals=("m_labs",)))
    w.unfreeze("anyone")
    run.check("unfreeze with two approvals restores eligibility", True, w.eligible("anyone"))
    return run.done()


def synthetic_trades(center: Decimal = Decimal("3.70")) -> list:
    """Ten delivered trades around ``center`` with two outliers (demo data, not market data)."""
    from ..mocks import Trade

    spread = ["-0.04", "0.02", "-0.01", "0.05", "0.00", "0.03", "-0.02", "0.01", "0.95", "-0.85"]
    hours = [80, 60, 75, 90, 70, 65, 85, 55, 40, 35]
    return [Trade(f"t{i + 1:02d}", Decimal(h), (center + Decimal(s)).quantize(Decimal("0.01")))
            for i, (h, s) in enumerate(zip(hours, spread))]


def s02_tcpi(w: Optional[World] = None) -> ScenarioResult:
    """N09-N12. The TCPI pipeline: trades, winsorize, VWAP, sunset; 2-of-3 signed prints.

    Canton concept: the price is a contract (``TcpiFeed``) that Labs *fetches*; its signatures are
    checked inside the Daml choice with ``secp256k1`` over a canonical message, so any 2 of the 3
    federation keys work and 1 is refused. Staleness is checked with ledger time.
    """
    import pandas as pd

    from ..mocks.tcpi_federation import winsorize, winsorized_vwap

    w = w or main_world("s02_tcpi")
    run = _Run("s02_tcpi", w)
    eng0 = w.mocks.tcpi.engine
    # N09: a dry run on a copy of the engine (nothing is published)
    trades = synthetic_trades()
    dry = copy.deepcopy(eng0)
    day = dry.last.day + 1 if dry.last is not None else 1
    dry.add_trades(day, trades)
    pr = dry.compute(day, w.now * 1_000_000)
    clipped = winsorize(trades, dry.band)
    run.table("trades", pd.DataFrame([{"tradeId": t.trade_id, "gpuHours": t.gpu_hours, "price": t.price,
                                       "winsorizedPrice": c.price, "clipped": c.price != t.price}
                                      for t, c in zip(trades, clipped)]))
    run.check("dry run: basis is the winsorized VWAP", "VWAP", pr.basis)
    run.check("dry run: answer = VWAP of the clamped trades", winsorized_vwap(trades, dry.band).quantize(
        Decimal("0.00000001")), pr.answer)
    run.check("two outliers are clamped to the +-10% band", 2, sum(c.price != t.price for t, c in zip(trades, clipped)))
    # N10: day 1 = 3.68, signers 0 and 2
    d1 = w.publish_tcpi(answer="3.68000000", signers=(0, 2))
    q = w.quote()
    run.check("day 1 answer", Decimal("3.68"), Decimal(str(d1["answer"])))
    run.check("haircut: the oracle counts 84%", 8_400, w.params.haircut_bps)
    run.check("value of one GPU-hour (atoms)", 3_091_200, P.oracle_value(hours_to_atoms(1), q.price36))
    # N11: on forks -- quorum, day order, deviation, staleness
    f = w.fork()
    run.expect_error("one signature is not a quorum", "labs/QuorumNotMet",
                     lambda: f.publish_tcpi(answer="3.70000000", signers=(1,)))
    f = w.fork()
    run.expect_error("the same day twice", "labs/DayNotIncreasing",
                     lambda: f.publish_tcpi(answer="3.70000000", day=d1["day"]))
    f = w.fork()
    run.expect_error("a 60% move without the emergency flag", "labs/DeviationTooLarge",
                     lambda: f.publish_tcpi(answer="1.47200000", local_checks=False), bps="6000")
    g = w.fork()
    g.advance(w.params.max_staleness - (g.now - d1["asOf"]))
    run.check("fresh at exactly 172,800 s (the boundary is inclusive)", True, isinstance(g.quote(), P.Quote))
    g.advance(1)
    stale = g.quote()
    run.check("stale one second later", "labs/StalePrice", getattr(stale, "error_id", None))
    run.check("stale age", "172801", stale.meta_dict.get("age"))
    # sunset: a day with < 500 GPU-h of trades carries the last answer forward (dry run)
    sun = copy.deepcopy(eng0)
    sun.add_trades(d1["day"] + 1, trades[:4])                 # 305 GPU-h
    pr2 = sun.compute(d1["day"] + 1, (w.now + 1) * 1_000_000)
    run.check("sunset: < 500 GPU-h carries the last answer forward", ("CARRIED-FORWARD", Decimal("3.68")),
              (pr2.basis, pr2.answer))
    # N12: day 2 = the S6 print, signed by 0 and 1 (any 2 of 3)
    d2 = w.publish_tcpi(answer=TR.S6_ANSWER, signers=(0, 1))
    run.check("day 2 answer (signers 0 and 1)", Decimal(TR.S6_ANSWER), Decimal(str(d2["answer"])))
    run.table("prints", pd.DataFrame(w.prints))
    return run.done()


def s03_attestation(w: Optional[World] = None) -> ScenarioResult:
    """N14. Register passport P-1 (host1, B200, 8 GPUs); NRAS-style EAT; 2-of-3 attestation record.

    Canton concept: off-ledger evidence (an ES384-signed EAT from the GPU's TEE) is turned into an
    on-ledger fact by a federation that signs a canonical message; the Daml choice verifies the
    signatures and that the nonce binds the TEE key, then writes a ``PodAttestation``.
    """
    from ..mocks.pod_nras import decode_jws, verify_eat

    w = w or main_world("s03_attestation")
    run = _Run("s03_attestation", w)
    w.register_passport("host1", "P-1", "B200", 8)
    att = w.attest("P-1")
    header, claims, _sig, _inp = decode_jws(att["token"])
    run.check("EAT signing key id", "mock-nras-es384-1", header.get("kid"))
    run.check("EAT algorithm", "ES384", header.get("alg"))
    verified = verify_eat(att["token"], w.mocks.nras.jwks(), now=w.now)
    run.check("EAT verifies against the NRAS JWKS", True, bool(verified))
    run.check("attestation signed by 2 of 3 (signers 0 and 2)", [0, 2], att["signers"])
    pods = w.ledger.active_contracts([w.parties["registry"]], [T.POD_ATTESTATION])
    run.check("a PodAttestation is on the ledger", 1, len(pods))
    run.res.data.update(attestation={k: v for k, v in att.items() if k != "token"}, eat_header=header,
                        eat_claims=claims)
    return run.done()


def s04_receipts(w: Optional[World] = None) -> ScenarioResult:
    """N15-N16. Physical capacity limits on receipts; the two S6 receipts.

    Canton concept: a receipt can never exceed what the passport's GPUs can physically deliver
    before expiry (GPUs x hours, cumulative, never released), and a receipt only moves to an
    eligible owner. The custodian's ``BailmentRecord`` is the warehouse evidence.
    """
    import pandas as pd

    w = w or main_world("s04_receipts")
    run = _Run("s04_receipts", w)
    # N15 on a fork: a 1-GPU passport with an 80 h window
    f = w.fork()
    f.register_passport("host1", "P-2", "B200", 1)
    f.attest("P-2")
    window = 80 * 3600
    run.expect_error("81 h on an 80 h window", "labs/ExceedsPhysicalCapacity",
                     lambda: f.mint_receipt("host1", 81, window, passport_id="P-2"), requested="81", available="80")
    f.mint_receipt("host1", 50, window, passport_id="P-2")
    run.check("50 h fits", 50, f.capacity("P-2")["encumberedHours"])
    run.expect_error("another 50 h exceeds the 30 h left", "labs/ExceedsPhysicalCapacity",
                     lambda: f.mint_receipt("host1", 50, window, passport_id="P-2"), requested="50", available="30")
    run.expect_error("a receipt cannot go to an ineligible owner (T-RCP-04/05 twin)", "labs/NotEligible",
                     lambda: f.mint_receipt("host1", 10, window, passport_id="P-2", owner="sanctioned"))
    f.suspend_passport("P-2")
    run.expect_error("a suspended passport cannot mint", "labs/NotAttested",
                     lambda: f.mint_receipt("host1", 10, window, passport_id="P-2"))
    # N16: the S6 receipts on the main timeline
    r1 = w.mint_receipt("host1", 1_000, 20 * DAY, owner="borrower1")
    r2 = w.mint_receipt("host1", 10_000, 60 * DAY, owner="borrower2")
    cap = w.capacity("P-1")
    run.check("capacity used on P-1 (GPU-hours)", 11_000, cap["encumberedHours"])
    run.check("receipts issued on P-1", 2, cap["receiptsIssued"])
    bails = w.ledger.active_contracts([w.parties["custodian"]], [T.BAILMENT_RECORD])
    run.check("the custodian sees its bailment records", 2, len(bails))
    run.check("borrower1 owns the 1,000 h receipt", w.party("borrower1"), w.receipts[r1]["owner"])
    run.table("receipts", pd.DataFrame(list(w.receipts.values())))
    run.res.data.update(r1=r1, r2=r2)
    return run.done()


def s05_deposits(w: Optional[World] = None) -> ScenarioResult:
    """N17-N18. Treasury funds 750; senior1 20,000; junior1 2,250; Labs co-invests 750 -- one batch;
    then the curator allocates 23,000 to the market.

    Canton concept: users never write the hot ``PoolLedger``; each creates a ``PoolIntent`` and the
    batcher folds the queue into one ``Batch_Apply`` (single writer, no contention).
    """
    import pandas as pd

    w = w or main_world("s05_deposits")
    run = _Run("s05_deposits", w)
    n0 = len(w.batcher.reports)
    with w.batch():
        w.treasury_fund(750)
        w.deposit_senior("senior1", 20_000)
        w.deposit_first_loss("junior1", 2_250)
        w.treasury_co_invest(750)
    reps = w.batcher.reports[n0:]
    run.check("one batch", 1, len(reps))
    run.check("four intents filled", (4, 4), (reps[0].items, reps[0].filled))
    run.table("batch", pd.DataFrame([r.row() for r in reps]))
    run.cents("senior1 value", "20000.00", w.senior_value("senior1"))
    run.cents("first-loss claim", "3000.00", w.fl_claim())
    run.cents("Labs' co-investment (25% of first-loss)", "750.00", w.first_loss_value("treasury"))
    w.allocate(23_000)
    s = w.state()
    run.cents("pool lent to the market (totalSupplyAssets)", "23000.00", s.market.tSA)
    run.check("idle cash after allocation", 0, s.vault.idle)
    run.table("holdings", pd.DataFrame([{"party": w.name(k), "seniorShares": v} for k, v in s.holdings.senior.items()]
                                       + [{"party": w.name(k[0]), "firstLossShares": v, "generation": k[1]}
                                          for k, v in s.holdings.first_loss.items()]))
    return run.done()


def s06_borrow(w: Optional[World] = None) -> ScenarioResult:
    """N19-N20. borrower1 posts 1,000 h and borrows 98% of its limit; borrower2 posts 10,000 h.

    Canton concept: the receipts are pledged directly into the ``LoanPosition`` (no wrapper token);
    the health check runs inside the batch with the fetched ``TcpiFeed`` price.
    """
    w = w or main_world("s06_borrow")
    run = _Run("s06_borrow", w)
    w.post_collateral("borrower1", [_receipt_of(w, "borrower1", 1_000)], "p1")
    lim = w.max_borrow("p1")
    run.cents("borrower1 limit", "1918.05", lim)
    f = w.fork()
    run.expect_error("borrowing 1,918.06 is refused", "labs/InsufficientCollateral",
                     lambda: f.borrow("borrower1", "p1", "1918.06"))
    b1 = w.borrow("borrower1", "p1", usd(TR.s6_amount(lim)))
    run.check("borrower1 borrows 1,879.69", Decimal("1879.69"), usd(int(b1["assetsOut"]) + int(b1["fee"])))
    run.cents("origination fee", "9.40", b1["fee"])
    w.post_collateral("borrower2", [_receipt_of(w, "borrower2", 10_000)], "p2")
    b2 = w.borrow("borrower2", "p2", usd(TR.s6_amount(w.max_borrow("p2"))))
    run.check("borrower2 borrows 18,796.89", Decimal("18796.89"), usd(int(b2["assetsOut"]) + int(b2["fee"])))
    util = w.snapshot()["utilisation"]
    run.check("utilisation 89.9%", Decimal("89.9"), round(util * 100, 1))
    run.res.data.update(limit1=usd(lim), fill1=b1, fill2=b2, utilisation=util)
    return run.done()


def s07_settle(w: Optional[World] = None) -> ScenarioResult:
    """N22-N24. One day of interest, then settle; curator fees and the licence; a thin day.

    Canton concept: interest accrues lazily (views read it, state stores it only when a batch
    settles), so the settle is just another batch item that anyone may request.
    """
    w = w or main_world("s07_settle")
    run = _Run("s07_settle", w)
    s0 = w.state()
    base = dict(senior=w.senior_value("senior1"), fl=w.fl_claim(), cur=w.curator_value(),
                labs=w.first_loss_value("treasury"), tsa=s0.market.tSA)
    w.advance(DAY)
    interest = P.view_sa(w.state().market, w.params, w.now) - base["tsa"]
    w.settle()
    run.cents("one day of interest", "6.7979", interest)
    run.cents("curator fee (10%)", "0.6798", w.curator_value() - base["cur"])
    run.cents("seniors", "4.3843", w.senior_value("senior1") - base["senior"])
    run.cents("first-loss", "1.7338", w.fl_claim() - base["fl"])
    run.cents("Labs' quarter of first-loss", "0.4335", w.first_loss_value("treasury") - base["labs"])
    run.cents("licence accrued (10 bp a year)", "0.0566", w.licence_accrued())
    # N23: curator fees to the treasury; anyone pays the licence
    cash0 = w.state().treasury.cash
    cf = w.collect_curator_fees()
    run.check("curator fees arrive in the treasury", int(cf["assetsOut"]), w.state().treasury.cash - cash0)
    w.pay_licence("anyone")
    s1 = w.state()
    run.check("the licence is paid up", w.licence_accrued(), s1.treasury.licencePaid)
    seen = {e.template_id.split(":")[-1] for e in w.ledger.active_contracts([w.parties["petahour"]])}
    run.check("Petahour sees no positions, holdings or pool ledger", set(),
              seen & {"LoanPosition", "TrancheHolding", "PoolLedger", "PoolIntent"})
    run.res.data["petahour_sees"] = sorted(seen)
    # N24: borrower2 repays; settle; a thin day pays first-loss nothing
    w.repay_all("borrower2", "p2")
    w.settle()
    fl1 = w.fl_claim()
    w.advance(DAY)
    w.settle()
    run.check("a thin day: first-loss earns 0", 0, w.fl_claim() - fl1)
    return run.done()


def s10_liquidation(w: Optional[World] = None) -> ScenarioResult:
    """N30. The S6 crash: a 40% fall refused without the emergency flag, then published as an
    emergency print; the monitor flags p1 and the liquidator bot liquidates it.

    Canton concept: the loss lands in the *same* transaction as the liquidation (bad debt is
    booked by ``Batch_Apply``), and the liquidator only ever sees a ``LiquidationOpportunity``,
    never the borrower's position.
    """
    import pandas as pd

    w = w or main_world("s10_liquidation")
    run = _Run("s10_liquidation", w)
    run.expect_error("a 60% move is refused without the emergency flag", "labs/DeviationTooLarge",
                     lambda: w.publish_tcpi(answer=TR.S6_CRASH_ANSWER, local_checks=False), bps="6000")
    w.publish_tcpi(answer=TR.S6_CRASH_ANSWER, emergency=True)
    flagged = [f for f in w.monitor.history if f.position_id == "p1" and not f.healthy]
    run.check("the monitor flags p1", True, bool(flagged))
    before = dict(senior=w.senior_value("senior1"), fl=w.fl_claim(), labs=w.first_loss_value("treasury"))
    n0 = len(w.batcher.reports)
    plans = w.run_liquidators()
    run.check("the liquidator bot acts once", 1, len(plans))
    fills = [o for o in w.outcomes.values() if o.get("op") == "OpLiquidate" and o.get("status") == "filled"]
    run.check("one liquidation filled", 1, len(fills))
    fill = fills[-1]
    run.cents("repaid", "1089.45", fill["repaid"])
    run.cents("bad debt", "791.47", fill["badDebt"])
    run.check("bad debt is booked in the liquidation transaction", int(fill["badDebt"]),
              w.state().market.badDebtTotal)
    prio = [r for r in w.batcher.reports[n0:] if r.priority]
    run.check("it ran as a priority batch", True, bool(prio))
    run.cents("senior1 before", "20004.94", before["senior"])
    run.cents("first-loss before", "3001.73", before["fl"])
    w.settle()
    run.cents("senior1 after (the loss stops at first-loss)", "20004.94", w.senior_value("senior1"))
    run.cents("first-loss after", "2210.26", w.fl_claim())
    run.cents("Labs' share of the loss", "197.87", before["labs"] - w.first_loss_value("treasury"))
    rows = [r for r in w.ledger.rows if r["ok"] and r["label"].startswith("Batch_Apply") and r["action"] ==
            "bot_liquidate"]
    run.res.data.update(liquidation_update_id=rows[-1]["update_id"] if rows else None, fill=fill,
                        plans=[dataclasses.asdict(p) if dataclasses.is_dataclass(p) else p for p in plans])
    run.table("monitor", pd.DataFrame(w.monitor.rows(w.monitor.history)))
    return run.done()


# ==================================================================================================
# s08, s09, s11, s12: economics on side worlds
# ==================================================================================================
def _small_world(users: Sequence[str], params=DEFAULT_PARAMS, answer: str = "3.68000000",
                 passport_hours: bool = True) -> World:
    """A fresh simulated World: bootstrap, credentials for ``users``, a day-1 print, passport P-1."""
    w = World.offline(params=params)
    w.bootstrap()
    for n in users:
        w.onboard(n)
    w.publish_tcpi(answer=answer)
    if passport_hours:
        w.register_passport("host1", "P-1", "B200", 8)
        w.attest("P-1")
    return w


def s08_licence(w: Optional[World] = None) -> ScenarioResult:
    """N25. The data licence (10 bp a year of the average loan balance) on a fresh pool:
    73 days on 1,000, an idle stretch, then 73 days on 1,500 -> 0.20, then 0.50.

    Canton concept: the licence clock is ``loanSeconds`` -- the integral of the loan balance over
    ledger time -- kept in the pool state, so it is exact whatever the batch cadence.
    """
    import pandas as pd

    run = _Run("s08_licence", None)
    w = _small_world(("senior1", "borrower1", "host1"))
    run.res.world = w
    w.deposit_senior("senior1", 10_000)
    w.allocate(10_000)
    rid = w.mint_receipt("host1", 2_000, 300 * DAY, owner="borrower1")
    w.post_collateral("borrower1", [rid], "p1")
    series = []

    def sample(label):
        series.append({"day": (w.now - START) / DAY, "licence": usd(w.licence_accrued()),
                       "loan": usd(w.state().market.tBA), "phase": label})

    w.borrow("borrower1", "p1", "1000")
    sample("borrow 1,000")
    for _ in range(73):
        w.advance(DAY)
        sample("1,000 out")
    w.repay_all("borrower1", "p1")
    run.cents("73 days on 1,000", "0.20", w.licence_accrued())
    for _ in range(30):
        w.advance(DAY)
        sample("idle")
    run.cents("an idle stretch adds nothing", "0.20", w.licence_accrued())
    w.publish_tcpi(answer="3.68000000")                     # a fresh price for the new borrow
    w.borrow("borrower1", "p1", "1500")
    for _ in range(73):
        w.advance(DAY)
        sample("1,500 out")
    run.cents("then 73 days on 1,500", "0.50", w.licence_accrued())
    run.table("licence", pd.DataFrame(series))
    run.res.data["series"] = series
    return run.done()


def _fbook(users=("senior1", "junior1", "junior2", "borrower1", "liquidator1", "anyone", "host1"),
           params=DEFAULT_PARAMS) -> World:
    """F-BOOK on the simulator: 8,700 senior / 1,300 first-loss, 10,000 lent on 6,500 GPU-h."""
    w = _small_world(users, params)
    with w.batch():
        w.deposit_senior("senior1", atoms_to_usd(M.SENIOR))
        w.deposit_first_loss("junior1", atoms_to_usd(M.FIRST_LOSS))
    w.allocate(atoms_to_usd(M.LOANS))
    rid = w.mint_receipt("host1", M.BOOK_HOURS, START + 400 * DAY - w.now, owner="borrower1")
    w.post_collateral("borrower1", [rid], "p1")
    w.borrow("borrower1", "p1", atoms_to_usd(M.LOANS))
    return w


def _lose_on_liquidation(w: World, loss: int, pid: str = "p1", hours: int = M.BOOK_HOURS) -> dict:
    """``reference.model.lose_on_liquidation`` on the ledger: the emergency answer at which seizing
    all collateral repays ``debt - loss``, then a full liquidation by liquidator1."""
    debt = w.debt(pid)
    answer = (debt - loss) * 100 * INCENTIVE_WAD // WAD * 10_000 // w.params.haircut_bps // hours
    w.publish_tcpi(answer=M.answer_text(answer), emergency=True)
    return w.liquidate("liquidator1", "borrower1", pid)


def s09_model_cases(cases: Sequence[str] = ("base", "bear", "bull", "noloss")) -> ScenarioResult:
    """N27-N28. The first-loss model book run for a year on fresh simulators.

    Returns 2,185 / 646 / 2,569 bps (base 1%, bear 3%, bull 0.5% loss), equal to the exact
    reference and to the closed form ``(12% - 1.2% - loss - 0.87 x 8%) / 0.13``. The co-invest
    split (Labs holds 25% of first-loss) comes from the reference pool.
    """
    import pandas as pd

    run = _Run("s09_model_cases", None)
    pins = {"base": (100, 2_185), "bear": (300, 646), "bull": (50, 2_569), "noloss": (0, 2_953)}
    book = _fbook()
    run.res.world = book
    rows = []
    for name in cases:
        loss_bps, pin = pins[name]
        w = book.fork()
        w.advance(START + YEAR - w.now)
        if loss_bps:
            _lose_on_liquidation(w, M.LOANS * loss_bps // 10_000)
        bad = w.state().market.badDebtTotal
        w.settle()
        fl = w.fl_claim()
        ret = (fl - M.FIRST_LOSS) * 10_000 // M.FIRST_LOSS
        ref = M.model_case(loss_bps)
        closed = int(M.first_loss_return(Decimal(bad) / M.LOANS) * 10_000)
        run.check(f"{name}: first-loss return (bps)", pin, ret, 1)
        run.check(f"{name}: simulator = reference (first-loss claim, atoms)", ref.first_loss, fl, 5_000)
        run.check(f"{name}: simulator = closed form (bps)", closed, ret, 1)
        rows.append({"case": name, "loss": usd(bad), "firstLossLeft": usd(fl - M.FIRST_LOSS), "returnBps": ret,
                     "referenceBps": ref.return_bps, "closedFormBps": closed,
                     "senior": usd(w.senior_value("senior1")), "curator": usd(w.curator_value())})
    run.table("cases", pd.DataFrame(rows))
    # N28: the co-invest split (reference pool): Labs 96 of 384; a quarter of 284 is 71.00
    split = []
    for loss_bps in (0, 100):
        r = M.RefPool()
        r.deposit_senior("senior1", M.SENIOR)
        r.deposit_fl("junior1", M.FIRST_LOSS * 3 // 4)
        r.treasury_fund(M.FIRST_LOSS // 4)
        r.treasury_coinvest(M.FIRST_LOSS // 4)            # Labs holds the model's 25% of first-loss
        r.allocate(M.LOANS)
        r.post("borrower1", "p1", M.BOOK_HOURS, START + 400 * DAY)
        r.borrow("borrower1", "p1", M.LOANS)
        r.warp(START + YEAR)
        if loss_bps:
            M.lose_on_liquidation(r, M.LOANS * loss_bps // 10_000)
        r.settle()
        split.append({"lossBps": loss_bps, "labs": usd(r.fl_value("treasury") - M.FIRST_LOSS // 4),
                      "junior": usd(r.fl_value("junior1") - M.FIRST_LOSS * 3 // 4)})
    run.check("no loss: Labs earns 96 of 384", Decimal("96"), split[0]["labs"], Decimal("0.01"))
    run.check("no loss: the junior earns 288", Decimal("288"), split[0]["junior"], Decimal("0.01"))
    run.check("base case: a quarter of 284 is 71.00", Decimal("71.00"), split[1]["labs"], Decimal("0.01"))
    run.table("coinvest", pd.DataFrame(split))
    run.res.data.update(rows=rows, split=split)
    return run.done()


def s11_crash_book(positions: int = 500, fall: str = "0.40", *, table: bool = True) -> ScenarioResult:
    """N31-N32. A fresh simulator: ``positions`` loans drawn to 98% of their limit, the TCPI falls
    40%, and one liquidator clears the book in priority batches of up to K = 100 items.

    Canton concept: liquidations are class-1 items and run in *priority batches* ahead of
    everything else; the per-client traffic budget, not TPS, bounds the batch size.
    Then the reference ``crash_table`` for 31/35/40/50/60% falls (500 positions each).
    """
    import pandas as pd

    run = _Run("s11_crash_book", None)
    p = dataclasses.replace(DEFAULT_PARAMS, max_per_requester=DEFAULT_PARAMS.max_items)
    w = _small_world(("senior1", "junior1", "borrower1", "liquidator1"), p, passport_hours=False)
    run.res.world = w
    with w.batch():
        w.deposit_senior("senior1", atoms_to_usd(M.SENIOR))
        w.deposit_first_loss("junior1", atoms_to_usd(M.FIRST_LOSS))
    w.allocate(atoms_to_usd(M.LOANS))
    each_loan = M.LOANS // positions
    each_hours = Decimal(M.CRASH_HOURS) / positions
    pids = [f"p-{i:03d}" for i in range(positions)]
    rids = [w.register_receipt("borrower1", each_hours, START + 400 * DAY) for _ in pids]
    with w.batch():
        for rid, pid in zip(rids, pids):
            w.post_collateral("borrower1", rid, pid)
    with w.batch():
        for pid in pids:
            w.borrow("borrower1", pid, usd(each_loan), max_fee=usd(each_loan))
    answer = int(M.P0_ATOMS * (1 - Decimal(fall)))
    w.publish_tcpi(answer=M.answer_text(answer), emergency=True)
    flagged = {f.position_id for f in w.monitor.history if not f.healthy}
    run.check("the monitor flags every position", positions, len(flagged))
    n0, rows0 = len(w.batcher.reports), len(w.sim.log)
    with w.batch():
        for pid in pids:
            w.liquidate("liquidator1", "borrower1", pid)
    reps = w.batcher.reports[n0:]
    loss = w.state().market.badDebtTotal
    lat_ms = sum(r.latency_ms for r in w.sim.log[rows0:] if r.outcome == "commit")
    run.check("every batch is a priority batch", True, all(r.priority for r in reps))
    run.check("items liquidated", positions, sum(r.filled for r in reps))
    run.check("no batch above K = 100", True, max(r.items for r in reps) <= 100)
    if Decimal(fall) == Decimal("0.40"):
        pin = M.LOANS * 1_306 // 10_000
        run.check("loss at a 40% fall: 13.06% of the loans (+-0.2% rel.)", pin, loss, pin * 2 // 1_000)
    ref = M.crash(M.crash_book(positions), answer).state.market.badDebtTotal
    run.check("simulator = reference crash book (loss, atoms; seconds of interest apart)", ref, loss, 1_000)
    run.table("batches", pd.DataFrame([r.row() for r in reps]))
    run.res.data.update(loss=loss, loss_frac=Decimal(loss) / M.LOANS, batches=len(reps),
                        bytes=sum(r.bytes for r in reps), simulated_minutes=lat_ms / 60_000)
    if table:
        rows = M.crash_table()
        by = {str(r.fall): r for r in rows}
        run.check("31% fall: first-loss absorbs it, seniors untouched", True,
                  by["0.31"].loss < M.FIRST_LOSS and by["0.31"].senior_change >= 0)
        run.check("35% fall: loss 5.8%", Decimal("0.058"), round(by["0.35"].loss_frac, 3), Decimal("0.001"))
        run.check("50% fall: loss 27.6%", Decimal("0.276"), round(by["0.50"].loss_frac, 3), Decimal("0.001"))
        run.check("60% fall: loss 42.0%", Decimal("0.420"), round(by["0.60"].loss_frac, 3), Decimal("0.001"))
        run.check("50% fall: seniors -16.7%", Decimal("-0.167"), round(by["0.50"].senior_change, 3), Decimal("0.001"))
        run.check("60% fall: seniors -33.4%", Decimal("-0.334"), round(by["0.60"].senior_change, 3), Decimal("0.001"))
        run.table("crash_table", pd.DataFrame([{"fall": r.fall, "answer": r.answer, "loss": usd(r.loss),
                                                "lossFrac": r.loss_frac, "firstLossLeft": usd(r.first_loss_left),
                                                "seniorChange": r.senior_change} for r in rows]))
    return run.done()


def s12_wipeout() -> ScenarioResult:
    """N33. F-BOOK; a 2,000 loss wipes out first-loss; anyone clears the worthless shares; a new
    junior deposits 1,000 into generation 1.

    Canton concept: first-loss holdings are UTXO-style ``TrancheHolding`` contracts tagged with a
    generation; clearing bumps the generation instead of touching every holder's contract.
    """
    run = _Run("s12_wipeout", None)
    w = _fbook()
    run.res.world = w
    _lose_on_liquidation(w, 2_000 * 10**6)
    w.settle()
    s = w.state()
    run.cents("seniors keep 8,000", "8000.00", w.senior_value("senior1"))
    run.cents("first-loss covered 1,300", "1300.00", s.vault.badDebtCovered)
    run.check("first-loss is worth nothing", 0, w.fl_claim())
    w.clear_worthless()
    run.check("anyone clears: generation 1", 1, w.state().vault.flGeneration)
    senior = w.senior_value("senior1")
    w.deposit_first_loss("junior2", 1_000)
    run.cents("the new junior's first-loss value", "1000.00", w.first_loss_value("junior2"))
    run.check("senior value unchanged by the new money", senior, w.senior_value("senior1"), 1)
    run.check("the old junior's holding is generation 0 and worthless", 0, w.first_loss_value("junior1"))
    return run.done()


# ==================================================================================================
# s13 .. s15: Canton properties (BFT, confirmation, privacy, reassignment)
# ==================================================================================================
def s13_bft() -> ScenarioResult:
    """N35-N37. Sequencer fault matrix (N = 4, 7, 13), confirmation faults, relative latency.

    Canton concept: a synchronizer's sequencers run BFT ordering (f = floor((N-1)/3) faults,
    quorum 2f+1). Beyond f crashed nodes it *halts* -- safe, not live -- and never forks. A
    decentralized party's confirmation threshold (2 of 3 for labs-ops) is the trust assumption.
    """
    import pandas as pd

    from ..ledger.api import ExerciseCommand, Submission
    from ..sim import CantonSim, MediatorDown, ParticipantDown, ParticipantMalicious
    from ..sim.bft import SequencerGroup
    from ..sim.fixtures import n39_world
    from ..sim.topology import SyncSpec, bft_f, bft_quorum

    run = _Run("s13_bft", None)
    rows = []
    for n in (4, 7, 13):
        f, q = bft_f(n), bft_quorum(n)
        for k in range(f + 2):
            g = SequencerGroup(SyncSpec(f"s{n}", n))
            g.set_faults(crashed=k, byzantine=0)
            try:
                g.order("u", "P-L", ("P-L",), 1, 100, 0)
                observed = "commit"
            except TransportError:
                observed = "halt"
            rows.append({"N": n, "f": f, "quorum": q, "fault": f"crash {k}", "predicted":
                         "commit" if n - k >= q else "halt", "observed": observed, "forkFree": g.fork_free(),
                         "latencyMs": g.latency_ms()})
        g = SequencerGroup(SyncSpec(f"s{n}", n))
        g.set_faults(crashed=0, byzantine=f)
        g.order("u", "P-L", ("P-L",), 1, 100, 0)
        rows.append({"N": n, "f": f, "quorum": q, "fault": f"byzantine {f}", "predicted": "commit",
                     "observed": "commit (detected)" if g.byzantine_detected else "commit", "forkFree": g.fork_free(),
                     "latencyMs": g.latency_ms()})
    seq = pd.DataFrame(rows)
    run.check("sequencer faults: predicted = observed", True,
              all(r["observed"].startswith(r["predicted"]) for r in rows))
    run.check("never a fork", True, bool(seq["forkFree"].all()))
    run.check("byzantine f is detected", True, all("detected" in r["observed"] for r in rows
                                                     if r["fault"].startswith("byzantine")))
    run.table("sequencers", seq)

    # N36: confirmation faults on the labs synchronizer (labs-ops: P-L/P-T/P-A, threshold 2)
    def attempt(n, faults, forge=False):
        sim = CantonSim("poc")
        nw = n39_world(sim)
        for fault in faults:
            sim.inject(fault)
        p = nw["parties"]
        sub = Submission(act_as=[p["borrower1"]], command_id=f"s13-{n}", commands=[ExerciseCommand(
            T.INTENT_FACTORY, nw["contracts"]["factory"], "IntentFactory_Submit",
            {"requester": p["borrower1"], "intentId": f"s13-{n}", "op": {"tag": "OpBorrow", "amount": "100"}})])

        def forged(tx):
            for node in tx.nodes:
                if node.kind == "create" and node.template_id.endswith("PoolIntent"):
                    node.contract_args = copy.deepcopy(node.contract_args)
                    node.contract_args["op"]["amount"] = "1000000"
        try:
            sim.submit(sub, **({"forge": forged} if forge else {}))
            return "commit"
        except TransportError as exc:
            return "timeout" if "TIMED_OUT" in exc.code else "reject"

    spec = CantonSim("poc").topology.sync("labs-sync-sim")
    cases = [("all up", [], False, "commit"), ("P-T down", [ParticipantDown("P-T")], False, "commit"),
             ("P-T and P-A down", [ParticipantDown("P-T"), ParticipantDown("P-A")], False, "timeout"),
             ("P-T reject_all", [ParticipantMalicious("P-T", "reject_all")], False, "commit"),
             ("P-T approve_all, invalid transaction", [ParticipantMalicious("P-T", "approve_all")], True, "reject")]
    for k in range(1, spec.mediators + 1):
        cases.append((f"{k} of {spec.mediators} mediators down", [MediatorDown("labs-sync-sim", k)], False,
                      "commit" if spec.mediators - k >= spec.mediator_threshold else "timeout"))
    conf = [{"case": c, "predicted": want, "observed": attempt(i, faults, forge)}
            for i, (c, faults, forge, want) in enumerate(cases)]
    for r in conf:
        run.check(f"confirmation: {r['case']}", r["predicted"], r["observed"])
    run.table("confirmation", pd.DataFrame(conf))
    run.table("latency", seq[seq["fault"] == "crash 0"][["N", "latencyMs"]].reset_index(drop=True))
    run.note("Latency is a relative model (250 ms + 40 ms x log2 N), not a measurement.")
    return run.done()


def s14_privacy(w: Optional[World] = None) -> ScenarioResult:
    """N39-N40. Who sees what: per-party ACS counts, and the projection of the S6 liquidation.

    Canton concept: there is no global state. A participant stores only the contracts and
    transaction views its hosted parties are stakeholders or informees of (sub-transaction privacy).
    """
    import pandas as pd

    if w is None:
        w = main_world()
    run = _Run("s14_privacy", w)
    m = w.privacy_matrix()
    run.table("matrix", m)
    b2_sees = w.ledger.active_contracts([w.parties["borrower2"]], [T.LOAN_POSITION])
    run.check("borrower2 sees none of borrower1's positions", 0,
              sum(1 for e in b2_sees if e.args.get("state", {}).get("owner", e.args.get("owner")) ==
                  w.parties["borrower1"] or e.args.get("positionId") == "p1"))
    run.check("Petahour sees no positions", 0, int(m.loc["petahour", "LoanPosition"]))
    run.check("liquidator1 sees no positions", 0, int(m.loc["liquidator1", "LoanPosition"]))
    run.check("liquidator1 sees every opportunity the ops party has", int(m.loc["ops", "LiquidationOpportunity"]),
              int(m.loc["liquidator1", "LiquidationOpportunity"]))
    admin = {e.contract_id for e in w.ledger.active_contracts([w.parties["usdcx_admin"]], [T.USDCX_HOLDING])}
    users = set()
    for n in MAIN_USERS:
        users |= {e.contract_id for e in w.ledger.active_contracts([w.parties[n]], [T.USDCX_HOLDING])}
    run.check("the USDCx admin sees every USDCx holding (a property of the registry)", True, users <= admin)
    run.check("senior1 sees the PoolSnapshot", 1, int(m.loc["senior1", "PoolSnapshot"]))
    # N40: projection of the S6 liquidation transaction (when this World ran s10)
    uid = next((r["update_id"] for r in reversed(w.ledger.rows) if r.get("action") == "bot_liquidate"
                and r["ok"] and r["label"].startswith("Batch_Apply")), None)
    if uid is not None and w.sim is not None:
        proj = []
        for pid, evs in sorted(w.sim.projections.items()):
            mine = [e for e in evs if e.update_id == uid]
            proj.append({"participant": pid, "events": len(mine),
                         "templates": ", ".join(sorted({e.template_id.split(':')[-1] for e in mine}))})
        pj = pd.DataFrame(proj)
        run.table("projection", pj)
        run.check("borrower2's node (P-U2) learns nothing of the liquidation", 0,
                  int(pj.set_index("participant").loc["P-U2", "events"]))
        run.check("the labs nodes see it", True, int(pj.set_index("participant").loc["P-L", "events"]) > 0)
    return run.done()


def s15_reassignment() -> ScenarioResult:
    """N42. Non-atomic reassignment of a USDCx holding labs-sync-sim -> global-sim.

    Canton concept: moving a contract between synchronizers is two transactions (unassign, then
    assign). In between it is *in flight* and usable on neither side; the reassignment counter
    goes up by one. Payouts in USDCx therefore settle on the global synchronizer.
    """
    import pandas as pd

    from ..ledger.api import ExerciseCommand, Submission
    from ..sim import CantonSim
    from ..sim.fixtures import cash_world, transfer_preapproved
    from ..sim.reassign import REASSIGN_LATENCY_S

    run = _Run("s15_reassignment", None)
    src, dst = "labs-sync-sim", "global-sim"
    sim = CantonSim("poc")
    pool = sim.allocate_party("pool-cash", participant="P-U1")
    redeem = sim.allocate_party("redemption", participant="P-U2")
    cash = cash_world(sim, [pool, redeem])
    cid = cash["holdings"][pool]
    run.check("the holding starts on the labs synchronizer", src, sim.contract(cid).synchronizer)
    rid = sim.unassign(cid, src, dst, pool)

    def use(n, sync):
        sub = Submission(act_as=[pool], command_id=f"s15-split-{n}", commands=[ExerciseCommand(
            T.USDCX_HOLDING, cid, "UsdcxHolding_Split", {"splitAmount": "1.000000"})])
        sub.synchronizer_id = sync
        return sim.submit(sub)

    for i, sync in enumerate((src, dst)):
        try:
            use(i, sync)
            code = "ok"
        except TransportError as exc:
            code = exc.code
        run.check(f"in flight: unusable on {sync}", "CONTRACT_NOT_FOUND", code)
    out = sim.assign(rid)
    run.check("assigned: counter 1", 1, out["counter"])
    run.check("now on the global synchronizer", dst, sim.contract(cid).synchronizer)
    # A transaction runs on ONE synchronizer, so every input must be there: the payout also needs
    # the USDCx rules (admin) and the receiver's preapproval, which still sit on the labs side.
    try:
        transfer_preapproved(sim, cash, pool, redeem, "100.000000", "s15-redeem-early")
        code = "ok"
    except TransportError as exc:
        code = exc.code
    run.check("payout refused while the rules and preapproval are still on labs-sync-sim",
              "CONTRACT_NOT_FOUND", code)
    sim.reassign(cash["rules"], src, dst, cash["admin"])
    sim.reassign(cash["preapprovals"][redeem], src, dst, redeem)
    transfer_preapproved(sim, cash, pool, redeem, "100.000000", "s15-redeem")
    run.check("the payout to the redemption party runs on global-sim", dst, sim.log[-1].synchronizer)
    back = sim.reassign(cash["holdings"][redeem], src, dst, redeem)
    run.check("modelled reassignment time (ms)", round(REASSIGN_LATENCY_S * 1000), back["unassignMs"] + back["assignMs"])
    run.table("timings", pd.DataFrame([{"step": "unassign", "ms": back["unassignMs"]},
                                       {"step": "assign", "ms": back["assignMs"]}]))
    run.res.data["sim"] = sim
    return run.done()


# ==================================================================================================
# s16, s17: cost
# ==================================================================================================
def s16_traffic(w: Optional[World] = None) -> ScenarioResult:
    """N44-N46. Bytes and USD per operation (simulator), the ADR 9.3 annual cost, batch bytes.

    Canton concept: Global Synchronizer traffic is paid per byte (US$60/MB); a transaction costs
    roughly a fixed envelope plus its views times their recipients.
    """
    from ..reports import tables as RT
    from ..sim import traffic as TF
    from ..sim.fixtures import calibration_bytes

    if w is None:
        w = main_world()
    run = _Run("s16_traffic", w)
    per_op = w.traffic_report(by="action")
    run.table("per_op", per_op)
    cal = calibration_bytes()
    run.check("calibration: preapproved transfer 4,448 B (+-10%)", TF.ANCHOR_PREAPPROVED, cal["preapproved"],
              TF.ANCHOR_PREAPPROVED // 10)
    run.check("calibration: propose and accept 8,554 B (+-10%)", TF.ANCHOR_PROPOSE_ACCEPT, cal["propose_accept"],
              TF.ANCHOR_PROPOSE_ACCEPT // 10)
    if "mainnet_cc" in cal:
        run.check("calibration: MainNet CC transfer 8,400 B (+-10%)", TF.ANCHOR_MAINNET_CC, cal["mainnet_cc"],
                  TF.ANCHOR_MAINNET_CC // 10)
    lo, hi = TF.annual_cost("L"), TF.annual_cost("H")
    run.check("annual cost L (US$)", 30_940, lo["cost_usd"])
    run.check("annual cost L (bp of the book)", Decimal("3.9"), round(Decimal(str(lo["bp"])), 1))
    run.check("annual cost H (US$)", 219_625, hi["cost_usd"])
    run.check("annual cost H (bp of the book)", 27, round(hi["bp"]))
    run.table("annual", RT.annual_cost_table())
    model = RT.batch_bytes_model()
    b50 = model.set_index("items").loc[50]
    run.check("50 items = 320 to 770 KB", (320, 770), (int(b50["kb_low"]), int(b50["kb_high"])))
    run.table("batch_model", model)
    run.table("batch_measured", RT.batch_bytes_measured(w))
    run.note("Simulator batches carry no token legs (pool cash is a book entry), so measured bytes per "
             "item sit below the ADR's 6-15 KB, which includes the USDCx allocation and payout views.")
    return run.done()


def s17_evm_compare(w: Optional[World] = None, gas_price_gwei: float = 0.01, eth_usd: float = 3_000.0
                    ) -> ScenarioResult:
    """N47. The EVM gas baseline (Solidity Labs on Anvil, 7 Nov) next to Canton traffic per op.

    Canton buys sub-transaction privacy, deterministic finality, atomic DvP with USDCx and
    institutional controls at roughly two orders of magnitude more per operation.
    """
    from ..reports import evm as EVM

    if w is None:
        w = main_world()
    run = _Run("s17_evm_compare", w)
    base = EVM.load_baseline()
    run.check("EVM loan lifecycle gas (mint + wrap + post + borrow + repay)", 714_055, EVM.lifecycle_gas(base))
    cmp = EVM.compare(base, w.traffic_report(by="action"), gas_price_gwei=gas_price_gwei, eth_usd=eth_usd)
    run.table("compare", cmp)
    life = EVM.lifecycle_summary(base, cmp, gas_price_gwei=gas_price_gwei, eth_usd=eth_usd)
    run.table("lifecycle", life)
    evm_usd = float(life.loc[life["ledger"] == "EVM (Arbitrum-style L2)", "usd"].iloc[0])
    run.check("EVM lifecycle costs a few US cents at the given gas price", True, evm_usd < 0.10)
    canton = life.loc[life["ledger"] == "Canton (simulator)", "bytes"].iloc[0]
    run.check("Canton lifecycle bytes are of the ADR's order (30 to 150 KB)", True, 30_000 <= canton <= 150_000)
    run.res.data.update(gas_price_gwei=gas_price_gwei, eth_usd=eth_usd)
    run.note("Gas price and ETH/USD are illustrative parameters, not quotes; L1 data fees are excluded.")
    return run.done()


# ==================================================================================================
# Registry
# ==================================================================================================
SCENARIOS: Dict[str, Callable[..., ScenarioResult]] = {
    "s01_onboarding": s01_onboarding, "s02_tcpi": s02_tcpi, "s03_attestation": s03_attestation,
    "s04_receipts": s04_receipts, "s05_deposits": s05_deposits, "s06_borrow": s06_borrow,
    "s07_settle": s07_settle, "s08_licence": s08_licence, "s09_model_cases": s09_model_cases,
    "s10_liquidation": s10_liquidation, "s11_crash_book": s11_crash_book, "s12_wipeout": s12_wipeout,
    "s13_bft": s13_bft, "s14_privacy": s14_privacy, "s15_reassignment": s15_reassignment,
    "s16_traffic": s16_traffic, "s17_evm_compare": s17_evm_compare,
}


def run_all() -> List[ScenarioResult]:
    """Every scenario once, offline: the main timeline on one World, then the side studies."""
    out: List[ScenarioResult] = []
    w = main_world(results=out)
    for name in ("s08_licence", "s09_model_cases", "s11_crash_book", "s12_wipeout", "s13_bft"):
        out.append(SCENARIOS[name]())
    out.append(s14_privacy(w))
    out.append(s15_reassignment())
    out.append(s16_traffic(w))
    out.append(s17_evm_compare(w))
    return out
