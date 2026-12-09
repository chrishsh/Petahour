"""The liquidation monitor (BUILD_SPEC d.6): flags unhealthy positions as opportunities.

Canton/Daml concept
-------------------
On an EVM chain anyone can read every position and call ``liquidate``. On Canton a
``LoanPosition`` is visible only to its stakeholders (labs-ops and the borrower), so a
liquidator cannot even *see* that a position is unhealthy. The monitor bridges that gap
without breaking privacy:

* it reads positions through its user's ``readAs labs-ops`` right on P-L (the monitor party
  itself is not a stakeholder);
* it computes health with ``reference.pool`` (the twin of ``Labs.Pool.Logic``) at the
  current time and the current TCPI quote;
* for each unhealthy position it submits ``Monitor_Flag`` (``actAs monitor``, ``readAs
  labs-ops``) through its ``MonitorDelegation``. The choice **re-checks health on-ledger**
  (``labs/PositionHealthy`` otherwise), so a buggy or malicious monitor cannot flag a
  healthy borrower;
* the result is a ``LiquidationOpportunity`` whose observers are the registered liquidators:
  they learn the debt, the collateral and the limit of that one position, nothing else.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional

from ..errors import LabsError
from ..ledger import templates as T
from ..ledger.api import ExerciseCommand, Submission
from ..reference import oracle as RO
from ..reference import pool as P
from ..sim.handlers._util import secs
from ..sim.handlers.core_stub import latest_of
from ..sim.handlers.pool import args_to_position, args_to_state, params_from_config

__all__ = ["Monitor", "Flag"]


@dataclass
class Flag:
    """One monitor decision (flagged or skipped) for the notebook's monitor table."""

    position_id: str
    borrower: str
    healthy: bool
    debt: int
    max_borrow: int
    flagged: bool
    opportunity_cid: Optional[str] = None
    reason: str = ""


@dataclass
class Monitor:
    """Reads positions as labs-ops, flags the unhealthy ones through ``Monitor_Flag``."""

    ledger: Any
    party: str
    ops: str
    clock: Callable[[], int]
    time_arg: Callable[[int], Any] = field(default=lambda t: t)
    history: List[Flag] = field(default_factory=list)

    def _acs(self, template_id: str) -> list:
        return self.ledger.active_contracts([self.party, self.ops], [template_id])

    def _delegation(self) -> Optional[str]:
        return next((e.contract_id for e in self._acs(T.MONITOR_DELEGATION) if e.args.get("monitor") == self.party),
                    None)

    def assess(self) -> List[Flag]:
        """Health of every open position at ``now`` (no ledger writes)."""
        now = int(self.clock())
        ledgers = [e for e in self._acs(T.POOL_LEDGER) if e.args.get("ops") == self.ops]
        if not ledgers:
            return []
        lg = ledgers[0].args
        cfg = next(e.args for e in self._acs(T.POOL_CONFIG) if e.contract_id == lg["configCid"])["config"]
        p = params_from_config(cfg)
        feeds = self._acs(T.TCPI_FEED)
        quote = None
        if feeds:
            try:
                quote = RO.quote(RO.OracleConfig(p.haircut_bps, p.max_staleness), None, latest_of(feeds[-1].args), now)
            except LabsError:
                quote = None
            if isinstance(quote, P.Rejection):                 # stale or bad feed: nothing can be flagged
                quote = None
        state = args_to_state(lg, {}, int(lg["batchSeq"]), secs(lg["lastBatchAt"]))
        env = P.Env(p, quote, lambda _: True, cfg["curator"], cfg["treasury"], cfg["petahour"])
        out = []
        for e in self._acs(T.LOAN_POSITION):
            pos = args_to_position(e.args["state"])
            if pos.borrowShares == 0:
                continue
            debt = P.debt_of(pos, state.market, p, now)
            mb = P.max_borrow(pos, quote, p, now) if quote is not None else 0
            ok = P.healthy(pos, state.market, env, now) if quote is not None else True
            out.append(Flag(e.args["positionId"], e.args["borrower"], ok, debt, mb, False))
        return out

    def scan(self) -> List[Flag]:
        """Assess, then flag every unhealthy position that has no open opportunity yet."""
        delegation = self._delegation()
        open_ids = {e.args.get("positionId") for e in self._acs(T.LIQUIDATION_OPPORTUNITY)}
        positions = {e.args["positionId"]: e.contract_id for e in self._acs(T.LOAN_POSITION)}
        ledger_cid = next(e.contract_id for e in self._acs(T.POOL_LEDGER) if e.args.get("ops") == self.ops)
        feeds = self._acs(T.TCPI_FEED)
        flags = self.assess()
        for f in flags:
            if f.healthy:
                f.reason = "healthy"
                continue
            if f.position_id in open_ids:
                f.reason = "already flagged"
                continue
            if delegation is None or not feeds:
                f.reason = "no MonitorDelegation or feed"
                continue
            cmd = ExerciseCommand(T.MONITOR_DELEGATION, delegation, "Monitor_Flag", {
                "ledgerCid": ledger_cid, "positionCid": positions[f.position_id],
                "feedCid": feeds[-1].contract_id, "flagTime": self.time_arg(int(self.clock()))})
            tx = self.ledger.submit(Submission(act_as=[self.party], read_as=[self.ops], commands=[cmd]))
            f.flagged, f.opportunity_cid, f.reason = True, tx.created_cid(T.LIQUIDATION_OPPORTUNITY), "flagged"
        self.history.extend(flags)
        return flags

    @staticmethod
    def rows(flags: List[Flag]) -> List[Dict[str, Any]]:
        return [{"positionId": f.position_id, "healthy": f.healthy, "debt": P.usd(f.debt),
                 "maxBorrow": P.usd(f.max_borrow), "flagged": f.flagged, "reason": f.reason} for f in flags]
