"""``World``: the notebook's only entry point (BUILD_SPEC d.6).

A ``World`` is one Labs pool with everyone around it: the decentralized ``labs-ops`` party and
its 2-of-3 members, the batcher, the monitor, the curator and treasury, the Petahour oracle and
passport registry, a KYC provider, a warehouse custodian, the USDCx faucet and a dozen users.

Two tiers, one API
------------------
* ``World.offline()`` (Tier A): an in-memory :class:`~petahour_canton.sim.CantonSim` (static
  virtual time, exact traffic model, fault injection) plus the mocks and the exact reference.
* ``World.live()`` (Tier B): the same calls against the local JSON Ledger API
  (:class:`~petahour_canton.ledger.json_api.JsonLedgerClient`). Wall-clock time only, so
  ``advance`` refuses more than 300 s (:class:`NotSupportedLive`) and economic results that
  need a year come from the simulator. On a live World ``bootstrap()`` and ``live_s6()`` are
  driven by :mod:`.live` (a port of ``Test.Setup``): DARs per synchronizer per participant,
  parties on sandbox / pebblebox / sidebox, and every batch compared with the reference at the
  ledger's own batchTime. ``labs-ops`` stays single-hosted there (threshold 1).

Canton/Daml concepts the facade makes visible
---------------------------------------------
* **Intents and the single writer.** A user never touches the hot ``PoolLedger``; a method such
  as :meth:`World.deposit_senior` creates a ``PoolIntent`` (``IntentFactory_Submit``, acting as
  the user) and then :meth:`World.flush` lets the :class:`~.batcher.Batcher` fold the queue into
  one ``Batch_Apply``. Inside ``with w.batch():`` intents queue and flush together at the end.
* **Decentralized operator.** ``labs-ops`` is bootstrapped single-hosted on P-L, creates its
  singletons, and is then re-hosted on P-L/P-T/P-A at threshold 2 (ADR 7.3). From then on every
  ops action is an ``OpsRules`` vote: one member proposes, a second approves, a member executes.
* **Read rights instead of stakeholding.** The batcher and the monitor are not stakeholders of
  the pool's contracts; they read them with ``readAs labs-ops`` on P-L.
* **Metering.** Every submission goes through :class:`MeteredLedger`, which records its traffic
  bytes (the simulator's exact model, or the JSON payload size on live, labelled as a proxy).

Simulator workarounds (recorded in the E2.3b handoff, not silently hidden)
--------------------------------------------------------------------------
1. ``Issuer_ApproveMint`` on the simulator mixes hour atoms with plain hours and always fails
   ``ExceedsPhysicalCapacity``. ``mint_receipt`` therefore runs ``reference.receipts.approve_mint``
   in Python (same checks, same order) and keeps an off-ledger receipt register; the
   ``BailmentRecord``, passport, attestation state and ``PodAttestation`` are still on-ledger, and
   ``post_collateral`` hands the receipt data inline to ``OpPostCollateral``.
2. ``Monitor_Flag`` on the simulator writes ``collateralHours`` in hour atoms; the liquidator
   bots read opportunities through a small view that converts it to hours (the Daml unit).
3. ``Compliance_Issue`` on the simulator only checks the screening status; ``onboard`` runs the
   Python twin of the Daml checks (``mocks.kyc.issue_preflight``) first, so the notebook sees
   the same ``labs/*`` refusals as on Daml.
4. Pool cash is a book entry (no ``cashRegistryCid``): USDCx is minted to users by the faucet,
   but deposits and payouts are not moved as tokens in the simulator.
"""

from __future__ import annotations

import contextlib
import copy
import dataclasses
import json
import os
import time as _time
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple, Union

from ..atoms import atoms_to_hours, atoms_to_shares, atoms_to_usd, hours_to_atoms, usd_to_atoms
from ..config import DAY, DEFAULT_PARAMS, SEED, START, TRAFFIC_USD_PER_MB, PoolParams
from ..errors import LabsError, TransportError
from ..ledger import templates as T
from ..ledger.api import CreateCommand, ExerciseCommand, Submission
from ..mocks import LiquidatorBot, Mocks, TeeHost, issue_preflight
from ..reference import oracle as RO
from ..reference import pool as P
from ..reference import receipts as RC
from .batcher import Batcher, BatchReport
from .checks import CheckLog
from .monitor import Monitor

ROOT = Path(__file__).resolve().parents[3]            # the project root (offchain/petahour_canton/orchestrator/..)

Number = Union[int, str, Decimal]


class NotSupportedLive(RuntimeError):
    """An operation that only the simulator can do (long time jumps, forks, fault injection)."""


# =====================================================================================================
# Tier detection
# =====================================================================================================
_LAST_TIER_REASON = ""


def detect_tier(base_url: str = "http://localhost:7575", dars_dir: str = "build/dars", *, explain: bool = False):
    """``"A"`` (offline) or ``"B"`` (live sandbox reachable and DARs built).

    ``PETAHOUR_TIER`` in {"A", "B"} wins. Otherwise B iff ``GET /livez`` answers 200 within 1 s
    **and** ``<dars_dir>/manifest.json`` exists. Only localhost URLs are probed (the PoC makes no
    other network calls). ``explain=True`` returns ``(tier, reason)``.
    """
    global _LAST_TIER_REASON
    env = os.environ.get("PETAHOUR_TIER", "").strip().upper()
    if env in ("A", "B"):
        tier, reason = env, f"PETAHOUR_TIER={env}"
    else:
        dars = Path(dars_dir)
        if not dars.is_absolute():
            dars = ROOT / dars
        tier, reason = "A", ""
        if not (dars / "manifest.json").exists():
            reason = f"no {dars_dir}/manifest.json (run make build)"
        else:
            from urllib.parse import urlparse

            host = (urlparse(base_url).hostname or "").lower()
            if host not in ("localhost", "127.0.0.1", "::1"):
                reason = f"{host} is not localhost; only the local sandbox is probed"
            else:
                import urllib.request

                try:
                    with urllib.request.urlopen(base_url.rstrip("/") + "/livez", timeout=1) as r:
                        ok = r.status == 200
                except Exception as exc:                       # connection refused, timeout, HTTP error
                    ok, reason = False, f"/livez not answering ({type(exc).__name__})"
                if ok:
                    tier, reason = "B", f"/livez 200 and {dars_dir}/manifest.json present"
    _LAST_TIER_REASON = reason
    return (tier, reason) if explain else tier


# =====================================================================================================
# Metering
# =====================================================================================================
def _label_of(sub: Submission) -> str:
    """A short label for a submission: ``Choice[:op tag]`` or ``create:Template``."""
    cmd = sub.commands[0] if sub.commands else None
    if isinstance(cmd, ExerciseCommand):
        label = cmd.choice
        op = cmd.args.get("op") if isinstance(cmd.args, dict) else None
        tag = op.get("tag") if isinstance(op, dict) else getattr(op, "tag", None)
        if tag:
            label += ":" + tag
        if cmd.choice == "Batch_Apply":
            label += f"[{len(cmd.args['args']['items'])}]"
        return label
    if isinstance(cmd, CreateCommand):
        return "create:" + cmd.template_id.split(":")[-1]
    return type(cmd).__name__


class MeteredLedger:
    """Wraps a ``LedgerApi``: forwards everything, and meters every ``submit``.

    Rows: ``{n, label, action, ok, bytes, usd, error}``. ``bytes`` is the simulator's exact
    traffic model (``TxResult.bytes_estimate``; for a mediator rejection the bytes the
    sequencer already charged) or, on live, the JSON payload size as a labelled proxy.
    """

    def __init__(self, inner: Any, proxy_bytes: bool = False):
        self._inner = inner
        self.proxy_bytes = proxy_bytes
        self.rows: List[dict] = []
        self.call = 0                          # one id per World call, so per-op bytes can be averaged
        self._action = ""

    @property
    def action(self) -> str:
        """The World method currently running (set by World); each new non-empty value is a new call."""
        return self._action

    @action.setter
    def action(self, value: str) -> None:
        if value and value != self._action:
            self.call += 1
        self._action = value

    def __getattr__(self, name: str) -> Any:
        # Only reached for names not found normally. Refuse dunders and the case where ``_inner``
        # is not set yet (``copy.deepcopy`` probes ``__setstate__`` on a bare instance), else
        # the lookup of ``self._inner`` would recurse forever.
        if name.startswith("__") or "_inner" not in self.__dict__:
            raise AttributeError(name)
        return getattr(self._inner, name)

    def _payload_bytes(self, sub: Submission) -> int:
        def enc(o):
            return dataclasses.asdict(o) if dataclasses.is_dataclass(o) else str(o)
        return len(json.dumps([dataclasses.asdict(c) if dataclasses.is_dataclass(c) else c for c in sub.commands],
                              default=enc))

    def submit(self, sub: Submission, **kw) -> Any:
        label = _label_of(sub)
        row = {"n": len(self.rows) + 1, "label": label, "action": self.action or "other", "call": self.call,
               "ok": False, "bytes": 0, "usd": 0.0, "error": "", "update_id": None}
        try:
            tx = self._inner.submit(sub, **kw)
        except (LabsError, TransportError) as exc:
            row["error"] = getattr(exc, "error_id", None) or getattr(exc, "code", type(exc).__name__)
            log = getattr(self._inner, "log", None)
            if log and getattr(log[-1], "command_id", None) == sub.command_id and log[-1].outcome != "commit":
                row["bytes"] = int(log[-1].bytes)     # sequenced, then rejected: still paid
            row["usd"] = row["bytes"] / 1e6 * TRAFFIC_USD_PER_MB
            self.rows.append(row)
            raise
        nbytes = int(getattr(tx, "bytes_estimate", 0) or 0)
        if self.proxy_bytes or not nbytes:
            nbytes = self._payload_bytes(sub)
        row.update(ok=True, bytes=nbytes, usd=nbytes / 1e6 * TRAFFIC_USD_PER_MB,
                   update_id=getattr(tx, "update_id", None))
        self.rows.append(row)
        return tx


class _OpportunityUnitsView:
    """Read-only ledger view for the liquidator bots (simulator workaround 2).

    The simulator's ``Monitor_Flag`` stores ``collateralHours`` in hour atoms; Daml stores hours
    (``Numeric 18``). This view converts integer atom text back to hours before the bot parses it.
    """

    def __init__(self, ledger: Any):
        self._ledger = ledger

    def active_contracts(self, parties, template_ids=None, *a, **kw):
        evs = self._ledger.active_contracts(parties, template_ids, *a, **kw)
        if template_ids and T.LIQUIDATION_OPPORTUNITY in template_ids:
            out = []
            for e in evs:
                v = str((e.args or {}).get("collateralHours", ""))
                if v and "." not in v and e.template_id == T.LIQUIDATION_OPPORTUNITY:
                    e = dataclasses.replace(e, args=dict(e.args, collateralHours=str(atoms_to_hours(int(v)))))
                out.append(e)
            return out
        return evs


# =====================================================================================================
# The cast
# =====================================================================================================
# name -> (hint, participant). participant None = the topology's hosting rule for the hint.
LABS_PARTIES = {
    "ops": ("labs-ops", None), "compliance": ("labs-compliance", None), "batcher": ("labs-batcher", None),
    "curator": ("labs-curator", None), "treasury": ("labs-treasury", None), "monitor": ("labs-monitor", None),
    "officer": ("labs-kyc-officer", None), "issuer": ("labs-issuer", None), "m_labs": ("labs-m-labs", None),
    "m_trustee": ("labs-m-trustee", None), "m_admin": ("labs-m-admin", None),
}
CORE_PARTIES = {"petahour": ("petahour", None), "oracle": ("petahour-oracle", None),
                "registry": ("petahour-registry", None)}
# Service providers outside Labs. Hosting is an assumption of the PoC: the custodian (TPE-DC1) on
# Petahour's node, the screening provider on the outside-world node P-U4.
PROVIDER_PARTIES = {"custodian": ("custodian-tpe", "P-PH"), "kyc": ("kyc-provider", "P-U4")}
USER_PARTIES = {
    "senior1": "P-U3", "senior2": "P-U4", "junior1": "P-U3", "junior2": "P-U4", "borrower1": "P-U1",
    "borrower2": "P-U2", "liquidator1": "P-U4", "anyone": "P-U4", "host1": "P-U1", "twSupplier": "P-U2",
    "sanctioned": "P-U2", "retail": "P-U3", "outsider": "P-U1",
}
# Off-ledger "legal names" the KYC mock screens (fictional). Only caseRef reaches the ledger.
LEGAL_NAMES = {"sanctioned": "Shadow Compute Trading Ltd"}
SNAPSHOT_READERS = ("petahour", "senior1", "senior2", "junior1", "junior2")
LIQUIDATOR_BUDGET = Decimal("10000")


def _usd_text(x: Number) -> str:
    return format(Decimal(str(x)).quantize(Decimal("0.000001")), "f")


def _hours_text(x: Number) -> str:
    return format(Decimal(str(x)), "f")


def _shares_text(x: Number) -> str:
    return format(Decimal(str(x)).quantize(Decimal("0.000000000001")), "f")


# =====================================================================================================
# World
# =====================================================================================================
class World:
    """One pool on a ledger (simulated or live), with every party and mock around it."""

    tier: str

    # ------------------------------------------------------------------ construction
    def __init__(self, ledger: Any, *, sim: Any = None, mocks: Optional[Mocks] = None, tier: str = "A",
                 params: PoolParams = DEFAULT_PARAMS, topology: str = "poc", seed: int = SEED,
                 hint_suffix: str = "", dars_dir: Optional[Path] = None):
        self.sim = sim
        self.ledger = MeteredLedger(ledger, proxy_bytes=sim is None)
        self.tier = tier
        self.params = params
        self.mode = params.mode
        self.topology = topology
        self.seed = seed
        self.hint_suffix = hint_suffix
        self.dars_dir = dars_dir
        self.mocks = mocks or Mocks.default(seed)
        self.mocks.kyc.clock = self._now
        self.parties: Dict[str, str] = {}
        self.names: Dict[str, str] = {}
        self.c: Dict[str, Any] = {}                    # contract ids of the singletons
        self.batcher: Optional[Batcher] = None
        self.monitor: Optional[Monitor] = None
        self.checklog = CheckLog(raise_on_fail=True)
        self.booted = False
        self.credentials: Dict[str, str] = {}          # party id -> LabsMember cid
        self.screenings: List[dict] = []
        self.passports: Dict[str, dict] = {}
        self.receipts: Dict[str, dict] = {}            # receiptId -> receipt data (off-ledger register)
        self.pledged: Dict[str, str] = {}              # receiptId -> positionId
        self.outcomes: Dict[str, dict] = {}            # intentId -> outcome row
        self.prints: List[dict] = []
        self.auto_advance = True                       # publish_tcpi moves 1 s forward when asOf would repeat
        self._deferred = 0
        self._seq = 0
        self._rid = 0

    @classmethod
    def offline(cls, mode: str = "Parity", topology: str = "poc", seed: int = SEED, *,
                params: Optional[PoolParams] = None, start: int = START) -> "World":
        """Tier A: ``CantonSim`` + mocks + the exact reference (virtual time starts at ``start``)."""
        from ..sim import CantonSim

        p = params or DEFAULT_PARAMS
        if p.mode != mode and params is None:
            p = dataclasses.replace(p, mode=mode)
        sim = CantonSim(topology, start=start, seed=seed)
        return cls(sim, sim=sim, tier="A", params=p.validate(), topology=topology, seed=seed)

    @classmethod
    def live(cls, base_url: str = "http://localhost:7575", dars_dir: str = "build/dars", *,
             params: Optional[PoolParams] = None) -> "World":
        """Tier B: the JSON Ledger API on localhost. Party hints get a unique suffix (shared sandbox)."""
        from urllib.parse import urlparse

        from ..ledger.json_api import JsonLedgerClient

        if (urlparse(base_url).hostname or "") not in ("localhost", "127.0.0.1", "::1"):
            raise NotSupportedLive("World.live only talks to a local sandbox")
        d = Path(dars_dir)
        d = d if d.is_absolute() else ROOT / d
        suffix = "-" + format(int(_time.time() * 1000) % 0xFFFFFF, "06x")
        w = cls(JsonLedgerClient(base_url), sim=None, tier="B", params=(params or DEFAULT_PARAMS).validate(),
                topology="sandbox", hint_suffix=suffix, dars_dir=d)
        w.base_url = base_url
        return w

    # ------------------------------------------------------------------ time
    def _now(self) -> int:
        """Ledger time in whole seconds (virtual on the simulator, wall clock on live)."""
        return self.sim.clock.now if self.sim is not None else int(_time.time())

    @property
    def now(self) -> int:
        return self._now()

    def _t(self, t: int) -> Any:
        """A ``Time`` argument: seconds for the simulator, ISO text for the JSON API."""
        if self.sim is not None:
            return int(t)
        from ..sim.clock import iso
        return iso(int(t) * 1_000_000)

    def _iso(self, t: int) -> str:
        from ..sim.clock import iso
        return iso(int(t) * 1_000_000)

    def _sleep(self, seconds: float) -> None:
        """Retry back-off: virtual time on the simulator (deterministic), real time on live."""
        if self.sim is not None:
            self.sim.clock.advance(seconds)
        else:
            _time.sleep(seconds)

    def advance(self, seconds: int) -> int:
        """Move ledger time forward. Live refuses jumps over 300 s (no static time there)."""
        if seconds < 0:
            raise ValueError("time only moves forward")
        if self.sim is None:
            if seconds > 300:
                raise NotSupportedLive(f"cannot advance a live ledger by {seconds} s (max 300)")
            _time.sleep(seconds)
            return self._now()
        return self.sim.clock.advance(seconds)

    def fork(self) -> "World":
        """A deep copy of ledger, clock, mocks and orchestrator (simulator only), for side demos."""
        if self.sim is None:
            raise NotSupportedLive("fork() needs the simulator")
        return copy.deepcopy(self)

    # ------------------------------------------------------------------ low-level submit helpers
    def _submit(self, act_as: Sequence[str], cmd: Any, *, read_as: Sequence[str] = (), disclosed=(),
                ledger_time: Optional[int] = None) -> Any:
        kw = {"ledger_time": ledger_time} if ledger_time is not None and self.sim is not None else {}
        return self.ledger.submit(Submission(act_as=list(act_as), commands=[cmd], read_as=list(read_as),
                                             disclosed=list(disclosed)), **kw)

    def _create(self, who: str, template_id: str, args: dict) -> str:
        return self._submit([who], CreateCommand(template_id, args)).created_cid(template_id)

    def _ops_action(self, action: dict, *, proposer: str = "m_labs", approver: str = "m_trustee",
                    executor: str = "m_labs") -> dict:
        """An ``OpsRules`` vote: propose, approve, execute (2 of 3 members). Returns the OpsResult."""
        p = self.parties
        exp = self._iso(self._now() + 10 * DAY)
        vote = self._submit([p[proposer]], ExerciseCommand(T.OPS_RULES, self.c["rules"], "OpsRules_Propose", {
            "proposer": p[proposer], "action": action, "expiresAt": exp})).created_cid(T.OPS_VOTE)
        if approver:
            vote = self._submit([p[approver]], ExerciseCommand(T.OPS_VOTE, vote, "OpsVote_Approve", {
                "approver": p[approver]})).created_cid(T.OPS_VOTE)
        # The executing member reads ops' contracts (e.g. the PassportIndex) through its user's
        # readAs labs-ops right: every member's node hosts labs-ops, so it knows those contracts.
        return self._submit([p[executor]], ExerciseCommand(T.OPS_RULES, self.c["rules"], "OpsRules_Execute", {
            "executor": p[executor], "voteCid": vote}), read_as=[p["ops"]]).exercise_result

    def party(self, name_or_id: str) -> str:
        """A party id from a World name (``senior1``) or an id."""
        return self.parties.get(name_or_id, name_or_id)

    def name(self, party_id: str) -> str:
        return self.names.get(party_id, party_id)

    def _alloc(self, name: str, hint: str, participant: Optional[str] = None, **kw) -> str:
        h = hint + self.hint_suffix
        if self.sim is not None:
            pid = self.sim.allocate_party(h, participant=participant, **kw)
        else:
            pid = self.ledger.allocate_party(h)
        self.parties[name] = pid
        self.names[pid] = name
        return pid

    # ------------------------------------------------------------------ bootstrap
    def bootstrap(self):
        """Parties, (live) DARs, OpsRules, freeze list, compliance, feed, faucet, decentralization,
        the ``CreatePool`` vote and the delegations. Returns the parties table."""
        import pandas as pd

        if self.booted:
            return self.parties_table()
        if self.sim is None:
            return self._live_bootstrap()
        from ..sim.fixtures import cash_world
        from ..sim.topology import CONFIRMATION, LABS_HOSTS, SUBMISSION

        self.ledger.action = "bootstrap"
        for name, (hint, part) in LABS_PARTIES.items():
            if name in ("ops", "compliance"):          # ADR 7.3: single-hosted first, decentralized below
                self._alloc(name, hint, hosts=[("P-L", SUBMISSION)], threshold=1)
            else:
                self._alloc(name, hint, part)
        for table in (CORE_PARTIES, PROVIDER_PARTIES):
            for name, (hint, part) in table.items():
                self._alloc(name, hint, part)
        for name, part in USER_PARTIES.items():
            self._alloc(name, name, part)
        p = self.parties
        ops, comp = p["ops"], p["compliance"]
        self.mocks.kyc.provider = p["kyc"]
        self.mocks.custodian.party = p["custodian"]
        members = [p["m_labs"], p["m_trustee"], p["m_admin"]]
        users = [p[n] for n in USER_PARTIES]

        # 1. labs-ops' and labs-compliance's own singletons (while still single-hosted)
        self.c["rules"] = self._create(ops, T.OPS_RULES, {"ops": ops, "members": members, "threshold": 2})
        self.c["freeze"] = self._create(comp, T.FREEZE_LIST, {"compliance": comp, "ops": ops, "frozen": [],
                                                              "version": 0})
        self.c["compliance"] = self._create(comp, T.COMPLIANCE_DELEGATION, {
            "compliance": comp, "officer": p["officer"], "ops": ops, "members": members, "threshold": 2})
        self.c["index"] = self._create(ops, T.PASSPORT_INDEX, {"ops": ops, "registered": []})

        # 2. the TCPI feed (Petahour's oracle publisher; Labs and liquidators read it)
        from ..mocks import create_feed_command

        feed_cmd = create_feed_command(p["oracle"], [ops, p["monitor"], p["petahour"], p["liquidator1"]],
                                       self.mocks.federation, max_deviation_bps=self.params.max_deviation_bps)
        self.c["feed"] = self._submit([p["oracle"]], feed_cmd).created_cid(T.TCPI_FEED)

        # 3. USDCx faucet: rules, a preapproval and 1,000 USDCx per user; the liquidator gets more
        self.c["cash"] = cash_world(self.sim, users, prefix="faucet")
        cash = self.c["cash"]
        p["usdcx_admin"] = cash["admin"]
        self.names[cash["admin"]] = "usdcx_admin"
        self._submit([cash["admin"]], ExerciseCommand(T.USDCX_RULES, cash["rules"], "UsdcxRules_Mint", {
            "owner": p["liquidator1"], "amount": "10000.000000",
            "preapprovalCid": cash["preapprovals"][p["liquidator1"]]}))

        # 4. decentralize: re-host labs-ops and labs-compliance on P-L/P-T/P-A at threshold 2
        for party in (ops, comp):
            self.sim.rehost(party, [(pid, CONFIRMATION) for pid in LABS_HOSTS], threshold=2)

        # 5. the pool itself, by a 2-of-3 vote
        from ..sim.handlers.pool import config_data

        cfg = config_data(self.params, curator=p["curator"], treasury=p["treasury"], petahour=p["petahour"])
        observers = users + [p["curator"], p["treasury"]]
        res = self._ops_action({"tag": "CreatePool", "config": cfg, "batcher": p["batcher"],
                                "factoryObservers": observers,
                                "snapshotReaders": [p[n] for n in SNAPSHOT_READERS]})
        self.c.update(config=res["configCid"], ledger=res["ledgerCid"], treasury=res["treasuryCid"],
                      factory=res["factoryCid"], delegation=res["delegationCid"], **res["satellites"])
        self.pool_id = cfg["poolId"]
        self.c["monitor_delegation"] = self._ops_action({
            "tag": "CreateMonitorDelegation", "monitor": p["monitor"], "poolId": self.pool_id,
            "liquidators": [p["liquidator1"]]})["cid"]
        self.c["issuer_delegation"] = self._ops_action({
            "tag": "CreateIssuerDelegation", "issuer": p["issuer"], "mode": self.mode,
            "universeId": self.mocks.attestation.universe_id})["cid"]

        # 6. the off-ledger workers
        self.batcher = Batcher(self.ledger, ops=ops, batcher=p["batcher"], clock=self._now, params=self.params,
                               sleep=self._sleep, time_arg=self._t)
        self.monitor = Monitor(self.ledger, p["monitor"], ops, self._now, self._t)
        self.mocks.liquidators[p["liquidator1"]] = LiquidatorBot(p["liquidator1"], LIQUIDATOR_BUDGET, self.params)
        self.booted = True
        self.ledger.action = ""
        return self.parties_table()

    # ------------------------------------------------------------------ Tier B (live sandbox)
    def _live_bootstrap(self):
        """Live bootstrap (``orchestrator.live``): the 5 DARs uploaded and vetted per synchronizer
        per participant, the parties allocated on sandbox / pebblebox / sidebox, the USDCx
        registry on the GS stand-in, the feed, labs-ops' and labs-compliance's singletons."""
        from .live import LiveLabs

        self.live_lab = LiveLabs(self, getattr(self, "base_url", "http://localhost:7575"), self.dars_dir)
        self.live_lab.bootstrap(self.params)
        self.parties.update(self.live_lab.parties)
        self.names.update(self.live_lab.names)
        self.booted = True
        return self.parties_table()

    def live_s6(self, upto: int = 5) -> dict:
        """Tier B: S6 steps 1..``upto`` on the sandbox, every batch compared with the reference at
        the ledger's batchTime (``orchestrator.live.run_s6_live``)."""
        if self.sim is not None:
            raise NotSupportedLive("live_s6 needs World.live()")
        from .live import run_s6_live

        self._boot()
        return run_s6_live(self.live_lab, upto)

    def _boot(self) -> None:
        if not self.booted:
            self.bootstrap()

    def parties_table(self):
        """Name, party id, hosting participants with permission, and the confirmation threshold."""
        import pandas as pd

        rows = []
        for name, pid in self.parties.items():
            row = {"name": name, "party": pid}
            if self.sim is not None:
                h = self.sim.hosting(pid)
                row["hosts"] = ", ".join(f"{part}:{perm}" for part, perm in h.hosts)
                row["threshold"] = h.threshold
            elif getattr(self, "live_lab", None) is not None:
                row["hosts"] = self.live_lab.net.host_of.get(pid, "?")   # one node each on the sandbox
                row["threshold"] = 1
            rows.append(row)
        return pd.DataFrame(rows)

    # ------------------------------------------------------------------ onboarding and compliance
    def onboard(self, name: str, country: str = "CH", investor_class: str = "institutional") -> dict:
        """Screen ``name`` with the KYC mock and issue a ``LabsMember`` credential (or raise LabsError).

        The provider puts only ``caseRef``, country, class and flags on-ledger (a ``ScreeningResult``);
        the officer then exercises ``Compliance_Issue`` on the ``ComplianceDelegation``.
        """
        self._boot()
        self.ledger.action = f"onboard:{name}"
        if name not in self.parties:
            self._alloc(name, name, "P-U4")
        party, p = self.parties[name], self.parties
        result = self.mocks.kyc.screen(LEGAL_NAMES.get(name, name), party, country, investor_class)
        row = {"name": name, "decision": result.decision, "country": result.country,
               "investorClass": result.investorClass, "flags": ",".join(result.flags), "caseRef": result.caseRef}
        scr = self.mocks.kyc.submit(self.ledger, result, p["compliance"], p["kyc"])
        try:
            issue_preflight(result)                    # simulator workaround 3: Daml's checks, in Daml's order
            tx = self._submit([p["officer"]], ExerciseCommand(T.COMPLIANCE_DELEGATION, self.c["compliance"],
                                                              "Compliance_Issue", {
                "screeningCid": scr, "tier": "Institutional", "kycExpiry": self._t(self._now() + 365 * DAY)}),
                read_as=[p["compliance"]])
        except LabsError as exc:
            row.update(result=exc.error_id, credentialCid=None)
            self.screenings.append(row)
            self.ledger.action = ""
            raise
        cid = tx.created_cid(T.LABS_MEMBER)
        self.credentials[party] = cid
        row.update(result="credential", credentialCid=cid)
        self.screenings.append(row)
        self.ledger.action = ""
        return row

    def try_onboard(self, name: str, **kw) -> dict:
        """``onboard`` that returns the refusal in the row instead of raising (for tables)."""
        try:
            return self.onboard(name, **kw)
        except LabsError:
            return self.screenings[-1]

    def freeze(self, name: str) -> str:
        """The officer freezes a party at once (``Compliance_Freeze``); returns the new FreezeList cid."""
        self._boot()
        p = self.parties
        self.c["freeze"] = self._submit([p["officer"]], ExerciseCommand(T.COMPLIANCE_DELEGATION, self.c["compliance"],
                                                                        "Compliance_Freeze", {
            "freezeCid": self.c["freeze"], "party": self.party(name)}), read_as=[p["compliance"]]).created_cid(
            T.FREEZE_LIST)
        return self.c["freeze"]

    def unfreeze(self, name: str, approvals: Sequence[str] = ("m_labs", "m_trustee")) -> str:
        """Unfreezing needs 2 of the 3 members' approvals (``labs/VoteThreshold`` otherwise)."""
        self._boot()
        p = self.parties
        self.c["freeze"] = self._submit([p["officer"]], ExerciseCommand(T.COMPLIANCE_DELEGATION, self.c["compliance"],
                                                                        "Compliance_Unfreeze", {
            "freezeCid": self.c["freeze"], "party": self.party(name), "approvals": [self.party(a) for a in approvals]}),
            read_as=[p["compliance"]]).created_cid(T.FREEZE_LIST)
        return self.c["freeze"]

    def frozen(self) -> List[str]:
        fl = next(e for e in self.ledger.active_contracts([self.parties["compliance"]], [T.FREEZE_LIST]))
        return [self.name(x) for x in fl.args.get("frozen", [])]

    def eligible(self, name: str) -> bool:
        """Credentialed and not frozen (the ``eligible_at`` rule of b.6)."""
        party = self.party(name)
        return party in self.credentials and self.name(party) not in self.frozen()

    # ------------------------------------------------------------------ oracle
    def _engine(self):
        return self.mocks.tcpi.engine

    def publish_tcpi(self, trades: Optional[Iterable[Any]] = None, answer: Optional[Number] = None,
                     emergency: bool = False, signers: Sequence[int] = (0, 2), *, local_checks: bool = True,
                     day: Optional[int] = None) -> dict:
        """Close the next TCPI day and publish it (``TcpiFeed_Publish``, 2-of-3 secp256k1 signatures).

        ``trades`` feed the engine's winsorized VWAP; ``answer`` forces a value (scenario prints).
        With ``local_checks=False`` the engine's own move limit is skipped so that the **ledger**
        refuses the print (the notebook's ``DeviationTooLarge`` demo). The monitor scans afterwards.
        """
        self._boot()
        self.ledger.action = "publish_tcpi"
        eng = self._engine()
        now = self._now()
        if self.auto_advance and eng.last is not None and now <= eng.last.as_of_us // 1_000_000 and self.sim:
            self.advance(eng.last.as_of_us // 1_000_000 - now + 1)
            now = self._now()
        d = day if day is not None else (eng.last.day + 1 if eng.last is not None else 1)
        if trades:
            eng.add_trades(d, trades)
        try:
            pr = eng.compute(d, now, emergency=emergency, answer=answer)
        except LabsError as exc:
            if local_checks or exc.error_id != "labs/DeviationTooLarge":
                raise
            pr = dataclasses.replace(eng.compute(d, now, emergency=True, answer=answer), emergency=emergency)
        signed = self.mocks.federation.sign_print(pr, signers)
        from ..mocks import publish

        pub = publish(self.ledger, self.parties["oracle"], self.c["feed"], signed, engine=eng)
        self.c["feed"] = pub.feed_cid
        q = RO.quote(RO.OracleConfig(self.params.haircut_bps, self.params.max_staleness), None,
                     self._latest(), self._now())
        row = {"day": d, "asOf": now, "answer": pr.answer, "emergency": pr.emergency, "basis": pr.basis,
               "volumeGpuHours": pr.volume_gpu_hours, "signers": tuple(signers), "roundCid": pub.round_cid,
               "price36": getattr(q, "price36", None)}
        self.prints.append(row)
        self.ledger.action = ""
        self._after_change()
        return row

    def _latest(self):
        from ..sim.handlers.core_stub import latest_of

        feed = next(e for e in self.ledger.active_contracts([self.parties["ops"]], [T.TCPI_FEED]))
        return latest_of(feed.args)

    def quote(self):
        """The adapter quote at ``now`` (``reference.oracle.quote``): answer, price36, or a Rejection."""
        return RO.quote(RO.OracleConfig(self.params.haircut_bps, self.params.max_staleness), None, self._latest(),
                        self._now())

    # ------------------------------------------------------------------ receipts
    def register_passport(self, host: str, passport_id: str, sku: str = "B200", gpu_count: int = 8) -> None:
        """The registry creates the ``ComputePassport`` and its ``AttestationState``; Labs registers it
        (``RegisterPassport`` vote, which also opens the passport's ``CapacityRegistry``)."""
        self._boot()
        self.ledger.action = f"register_passport:{passport_id}"
        p, svc = self.parties, self.mocks.attestation
        tee = TeeHost(passport_id, sku, gpu_count)
        readers = [p["ops"], p["issuer"], p["custodian"]]
        pcid = self._submit([p["registry"]], svc.passport_create_command(p["registry"], readers, self.party(host),
                                                                        tee)).created_cid(T.COMPUTE_PASSPORT)
        scid = self._submit([p["registry"]], svc.state_create_command(p["registry"], readers, passport_id)
                            ).created_cid(T.ATTESTATION_STATE)
        res = self._ops_action({"tag": "RegisterPassport", "indexCid": self.c["index"], "passportId": passport_id})
        self.c["index"] = res["indexCid"]
        self.passports[passport_id] = {
            "tee": tee, "host": self.party(host), "cid": pcid, "state_cid": scid, "capacity_cid": res["capacityCid"],
            "passport": RC.Passport(passport_id, self.party(host), sku, gpu_count),
            "att": RC.Attestation(passport_id, 0, 0), "capacity": RC.CapacityRegistry(passport_id), "pod": None}
        self.ledger.action = ""

    def attest(self, passport_id: str, signers: Optional[Sequence[int]] = None) -> dict:
        """NRAS-style EAT, TEE-bound nonce, 2-of-3 federation record (``Attestation_Record``)."""
        self._boot()
        self.ledger.action = f"attest:{passport_id}"
        pp = self.passports[passport_id]
        rec = self.mocks.attestation.attest(pp["tee"], self._now(), signers=signers)
        scid, pod, _tx = self.mocks.attestation.submit(self.ledger, self.parties["registry"], pp["state_cid"], rec)
        pp["state_cid"], pp["pod"] = scid, pod
        f = rec.fields
        pp["att"] = RC.Attestation(passport_id, f["issuedAtMicros"] // 1_000_000, f["validUntilMicros"] // 1_000_000)
        self.ledger.action = ""
        return {"passportId": passport_id, "podCid": pod, "eatHash": f["eatHash"], "nonce": f["nonce"],
                "issuedAt": f["issuedAtMicros"] // 1_000_000, "validUntil": f["validUntilMicros"] // 1_000_000,
                "token": rec.token, "signers": [i for i, _ in rec.sigs]}

    def suspend_passport(self, passport_id: str, flag: bool = True) -> None:
        """The registry suspends (or reinstates) a passport; minting then fails ``NotAttested``."""
        pp = self.passports[passport_id]
        pp["cid"] = self._submit([self.parties["registry"]], ExerciseCommand(
            T.COMPUTE_PASSPORT, pp["cid"], "Passport_SetSuspended", {"flag": flag})).created_cid(T.COMPUTE_PASSPORT)
        pp["passport"] = dataclasses.replace(pp["passport"], suspended=flag)

    def mint_receipt(self, host: str, hours: int, expiry_seconds: int, passport_id: str = "P-1",
                     owner: Optional[str] = None) -> str:
        """Mint a warehouse receipt for ``hours`` GPU-hours expiring ``expiry_seconds`` from now.

        The custodian records the bailment on-ledger; the mint checks are
        ``reference.receipts.approve_mint`` (simulator workaround 1). ``owner`` (an eligible party)
        receives the receipt by transfer. Returns the receipt id.
        """
        self._boot()
        self.ledger.action = f"mint_receipt:{passport_id}"
        now, host_id = self._now(), self.party(host)
        pp = self.passports[passport_id]
        expiry = now + int(expiry_seconds)
        bail = self.mocks.custodian.bail(passport_id, host_id, int(hours), expiry, now=now)
        self.mocks.custodian.submit(self.ledger, bail, [self.parties["ops"], self.parties["issuer"], host_id])
        self._rid += 1
        rid = f"rc-{passport_id}-{self._rid:04d}"
        req = RC.MintRequest(host_id, f"mr-{self._rid:04d}", passport_id, pp["passport"].sku, int(hours), expiry)
        cap, minted = RC.approve_mint(req, pp["passport"], pp["att"], pp["capacity"],
                                      RC.Bailment(passport_id, host_id, int(hours), expiry, bail.bailment_hash),
                                      self.eligible(host_id), now, rid, self.mode)
        pp["capacity"] = cap
        new_owner = self.party(owner) if owner else host_id
        if new_owner != host_id and not self.eligible(new_owner):
            raise LabsError("labs/NotEligible", {"who": new_owner})
        self.receipts[rid] = {"receiptId": rid, "owner": new_owner, "hours": Decimal(int(hours)), "expiry": expiry,
                              "sku": minted.sku, "passportId": passport_id, "bailmentHash": minted.bailment_hash}
        self.ledger.action = ""
        return rid

    def register_receipt(self, owner: str, hours: Number, expiry: int, passport_id: str = "P-1") -> str:
        """Put a receipt straight into the off-ledger register (simulator only).

        For bulk books (the 500-position crash, N31) where the mint path is not the subject: the
        receipt carries fractional hours, as the reference crash book does. Normal receipts go
        through :meth:`mint_receipt` (custodian bailment + the ``approve_mint`` checks)."""
        if self.sim is None:
            raise NotSupportedLive("register_receipt is a simulator shortcut")
        self._rid += 1
        rid = f"rc-bulk-{self._rid:05d}"
        self.receipts[rid] = {"receiptId": rid, "owner": self.party(owner), "hours": Decimal(str(hours)),
                              "expiry": int(expiry), "sku": self.params.sku, "passportId": passport_id,
                              "bailmentHash": ""}
        return rid

    def capacity(self, passport_id: str = "P-1") -> dict:
        pp = self.passports[passport_id]
        return {"passportId": passport_id, "encumberedHours": pp["capacity"].encumbered_hours,
                "receiptsIssued": pp["capacity"].receipts_issued}

    # ------------------------------------------------------------------ intents
    def _intent(self, requester: str, op: dict, *, deadline: Optional[int] = None,
                ledger_time: Optional[int] = None) -> str:
        """``IntentFactory_Submit`` as the requester; returns the intent id.

        ``ledger_time`` (simulator only, within the 60 s skew bound) back-dates the submission,
        e.g. an intent sent before its ``deadline`` that expires while it waits in the queue."""
        self._boot()
        self._seq += 1
        iid = f"i{self._seq:06d}"
        who = self.party(requester)
        args = {"requester": who, "intentId": iid, "op": op}
        if deadline is not None:
            args["deadline"] = self._t(deadline)
        self._submit([who], ExerciseCommand(T.INTENT_FACTORY, self.c["factory"], "IntentFactory_Submit", args),
                     ledger_time=ledger_time)
        self.outcomes[iid] = {"intentId": iid, "requester": self.name(who), "op": op["tag"], "status": "queued"}
        return iid

    def _act(self, action: str, requester: str, op: dict, mode: str = "Strict") -> dict:
        self.ledger.action = action
        try:
            iid = self._intent(requester, op)
            if self._deferred:
                return self.outcomes[iid]
            self.flush(mode)
            return self.outcomes[iid]
        finally:
            self.ledger.action = ""

    @contextlib.contextmanager
    def batch(self, mode: str = "Strict"):
        """Queue every intent created inside the block, then flush them together."""
        self._deferred += 1
        try:
            yield self
        finally:
            self._deferred -= 1
        if not self._deferred:
            self.flush(mode)

    def flush(self, mode: str = "Strict") -> List[BatchReport]:
        """Run batches until no intent is pending (liquidations first when flagged); then the
        monitor scans. A Strict refusal raises ``LabsError`` after cancelling that batch's intents."""
        self._boot()
        prev = self.ledger.action
        self.ledger.action = prev or "flush"
        try:
            reports = self.batcher.flush(mode)
        except LabsError as exc:
            for iid, row in self.outcomes.items():
                if row["status"] == "queued":
                    row.update(status="failed", error=exc.error_id)
            raise
        finally:
            self.ledger.action = prev
        for rep in reports:
            for o in rep.outcomes:
                row = self.outcomes.get(o.get("ref"))
                if row is None:
                    continue
                if o["tag"] == "Filled":
                    row.update(status="filled", batch=rep.batch_ref, **(o.get("outcome") or {}))
                else:
                    rej = o.get("rejection") or {}
                    row.update(status="rejected", batch=rep.batch_ref, error=rej.get("errorId"),
                               meta=dict(tuple(m) for m in rej.get("meta", [])))
        self._after_change()
        return reports

    def _after_change(self) -> None:
        if self.monitor is not None and self.booted:
            self.monitor.scan()

    def batch_table(self):
        import pandas as pd
        return pd.DataFrame([r.row() for r in self.batcher.reports]) if self.batcher else pd.DataFrame()

    # ------------------------------------------------------------------ pool actions (USD in)
    def deposit_senior(self, who: str, usd: Number) -> dict:
        return self._act("deposit_senior", who, {"tag": "OpSeniorDeposit", "assets": _usd_text(usd)})

    def withdraw_senior(self, who: str, usd: Number) -> dict:
        return self._act("withdraw_senior", who, {"tag": "OpSeniorWithdraw", "assets": _usd_text(usd)})

    def redeem_senior(self, who: str, shares: Number) -> dict:
        return self._act("redeem_senior", who, {"tag": "OpSeniorRedeem", "shares": _shares_text(shares)})

    def deposit_first_loss(self, who: str, usd: Number) -> dict:
        return self._act("deposit_first_loss", who, {"tag": "OpFirstLossDeposit", "assets": _usd_text(usd)})

    def withdraw_first_loss(self, who: str, usd: Number) -> dict:
        return self._act("withdraw_first_loss", who, {"tag": "OpFirstLossWithdraw", "assets": _usd_text(usd)})

    def redeem_first_loss(self, who: str, shares: Number) -> dict:
        return self._act("redeem_first_loss", who, {"tag": "OpFirstLossRedeem", "shares": _shares_text(shares)})

    def donate(self, who: str, usd: Number) -> dict:
        return self._act("donate", who, {"tag": "OpDonate", "assets": _usd_text(usd)})

    def treasury_fund(self, usd: Number) -> dict:
        return self._act("treasury_fund", "treasury", {"tag": "OpTreasuryFund", "assets": _usd_text(usd)})

    def treasury_co_invest(self, usd: Number) -> dict:
        return self._act("treasury_co_invest", "treasury", {"tag": "OpTreasuryCoInvest", "assets": _usd_text(usd)})

    def treasury_withdraw(self, usd: Number) -> dict:
        return self._act("treasury_withdraw", "treasury", {"tag": "OpTreasuryWithdraw", "assets": _usd_text(usd)})

    def treasury_redeem_first_loss(self, shares: Number) -> dict:
        return self._act("treasury_redeem_first_loss", "treasury",
                         {"tag": "OpTreasuryRedeemFirstLoss", "shares": _shares_text(shares)})

    def allocate(self, usd: Number) -> dict:
        return self._act("allocate", "curator", {"tag": "OpCuratorAllocate", "assets": _usd_text(usd)})

    def deallocate(self, usd: Number) -> dict:
        return self._act("deallocate", "curator", {"tag": "OpCuratorDeallocate", "assets": _usd_text(usd)})

    def post_collateral(self, who: str, receipt_ids: Union[str, Sequence[str]], position_id: str) -> dict:
        """Pledge receipts to a position (``OpPostCollateral``; receipts handed inline, workaround 1)."""
        ids = [receipt_ids] if isinstance(receipt_ids, str) else list(receipt_ids)
        owner = self.party(who)
        rs = []
        for rid in ids:
            r = self.receipts[rid]
            if r["owner"] != owner:
                raise LabsError("labs/NotOwner", {"receiptId": rid})
            if rid in self.pledged:
                raise LabsError("labs/AlreadyPledged", {"receiptId": rid})
            rs.append({"receiptId": rid, "owner": owner, "hours": _hours_text(r["hours"]), "expiry": r["expiry"],
                       "sku": r["sku"], "passportId": r["passportId"], "bailmentHash": r["bailmentHash"]})
        out = self._act("post_collateral", who, {"tag": "OpPostCollateral", "positionId": position_id, "receipts": rs})
        if out.get("status") == "filled":
            for rid in ids:
                self.pledged[rid] = position_id
        return out

    def withdraw_collateral(self, who: str, position_id: str, hours: Number) -> dict:
        return self._act("withdraw_collateral", who, {"tag": "OpWithdrawCollateral", "positionId": position_id,
                                                      "hours": _hours_text(hours)})

    def borrow(self, who: str, position_id: str, usd: Number, max_fee: Optional[Number] = None) -> dict:
        return self._act("borrow", who, {"tag": "OpBorrow", "positionId": position_id, "assets": _usd_text(usd),
                                         "maxFee": _usd_text(usd if max_fee is None else max_fee)})

    def repay(self, who: str, position_id: str, usd: Number) -> dict:
        return self._act("repay", who, {"tag": "OpRepay", "positionId": position_id, "assets": _usd_text(usd)})

    def repay_all(self, who: str, position_id: str) -> dict:
        return self.repay(who, position_id, atoms_to_usd(self.debt(position_id)))

    def liquidate(self, who: str, borrower: str, position_id: str, seize_hours: Optional[Number] = None,
                  max_repay: Optional[Number] = None) -> dict:
        """``OpLiquidate``: seize ``seize_hours`` (default all collateral) repaying at most ``max_repay``
        (default the whole debt at ``now``)."""
        pos = self.positions()[position_id]
        seize = atoms_to_hours(pos.collateral) if seize_hours is None else Decimal(str(seize_hours))
        cap = atoms_to_usd(self.debt(position_id)) if max_repay is None else Decimal(str(max_repay))
        return self._act("liquidate", who, {"tag": "OpLiquidate", "borrower": self.party(borrower),
                                            "positionId": position_id, "seizeHours": _hours_text(seize),
                                            "maxRepay": _usd_text(cap)})

    def settle(self, who: str = "anyone") -> dict:
        return self._act("settle", who, {"tag": "OpSettle"})

    def pay_licence(self, who: str = "anyone") -> dict:
        return self._act("pay_licence", who, {"tag": "OpPayLicence"})

    def collect_curator_fees(self, shares: Optional[Number] = None) -> dict:
        sh = atoms_to_shares(self.state().vault.curatorFeeShares) if shares is None else shares
        return self._act("collect_curator_fees", "anyone", {"tag": "OpCollectCuratorFees",
                                                            "shares": _shares_text(sh)})

    def clear_worthless(self) -> dict:
        return self._act("clear_worthless", "anyone", {"tag": "OpClearWorthless"})

    # ------------------------------------------------------------------ liquidators (LiquidationSubmitter)
    def submit_liquidation(self, liquidator: str, op: dict) -> dict:
        """The bots' path to the ledger: an ``OpLiquidate`` intent, flushed (priority batch)."""
        return self._act("bot_liquidate", liquidator, dict(op))

    def top_up_bid(self, liquidator: str, amount: Decimal, max_repay_per_fill: Decimal,
                   max_price_per_hour: Decimal) -> dict:
        """Crash mode would lock USDCx into a ``StandingBid``; not wired in this PoC (recorded no-op)."""
        row = {"liquidator": self.name(liquidator), "amount": amount, "maxRepayPerFill": max_repay_per_fill,
               "maxPricePerHour": max_price_per_hour, "status": "not wired (gap: StandingBid top-up)"}
        self.outcomes[f"bid-{len(self.outcomes) + 1}"] = row
        return row

    def run_liquidators(self, *, crash_mode: bool = False) -> list:
        """Let every liquidator bot scan its opportunities and act on them."""
        view = _OpportunityUnitsView(self.ledger) if self.sim is not None else self.ledger
        plans = []
        for bot in self.mocks.liquidators.values():
            plans.extend(bot.run(view, self, crash_mode=crash_mode))
        return plans

    # ------------------------------------------------------------------ reads
    def _acs_ops(self, template_id: str) -> list:
        return self.ledger.active_contracts([self.parties["ops"]], [template_id])

    def state(self) -> P.PoolState:
        """The pool state in atoms, read from the ``PoolLedger`` and ``TreasuryLedger`` and decoded."""
        from ..sim.handlers._util import secs
        from ..sim.handlers.pool import args_to_state

        self._boot()
        lg = next(e.args for e in self._acs_ops(T.POOL_LEDGER))
        tr = next((e.args["state"] for e in self._acs_ops(T.TREASURY_LEDGER)), {})
        return args_to_state(lg, tr, int(lg["batchSeq"]), secs(lg["lastBatchAt"]))

    def positions(self) -> Dict[str, P.PositionState]:
        from ..sim.handlers.pool import args_to_position

        return {e.args["positionId"]: args_to_position(e.args["state"]) for e in self._acs_ops(T.LOAN_POSITION)}

    def state_json(self, start: int = START, *, names: bool = True) -> dict:
        """``reference.pool.state_json`` of the ledger state (party ids mapped back to names)."""
        js = P.state_json(self.state(), self.positions(), start)
        if names:
            js["holdings"] = dict(sorted((self.name(k), v) for k, v in js["holdings"].items()))
        return js

    def _w(self) -> P.Waterfall:
        return P.waterfall(self.state(), self.params, self._now())

    def senior_value(self, who: str) -> int:
        return P.senior_value(self.state(), self.params, self._now(), self.party(who))

    def first_loss_value(self, who: str) -> int:
        return P.first_loss_value(self.state(), self.params, self._now(), self.party(who))

    def curator_value(self) -> int:
        return P.curator_value(self.state(), self.params, self._now())

    def fl_claim(self) -> int:
        return self._w().firstLoss

    def licence_accrued(self) -> int:
        return P.licence_accrued(self.state().market, self.params, self._now())

    def debt(self, position_id: str) -> int:
        pos = self.positions().get(position_id)
        return 0 if pos is None else P.debt_of(pos, self.state().market, self.params, self._now())

    def max_borrow(self, position_id: str) -> int:
        q = self.quote()
        if isinstance(q, P.Rejection):
            raise LabsError(q.error_id, q.meta_dict)
        return P.max_borrow(self.positions()[position_id], q, self.params, self._now())

    def snapshot(self) -> dict:
        """``PoolSnapshot`` fields and the derived pool figures, as Decimal USD (computed at ``now``)."""
        s, t, p = self.state(), self._now(), self.params
        w = P.waterfall(s, p, t)
        snap = next((e.args for e in self._acs_ops(T.POOL_SNAPSHOT)), {})
        sa = P.view_sa(s.market, p, t)
        return {"asOf": t, "batchSeq": s.batchSeq, "snapshotAsOf": snap.get("asOf"),
                "seniorPrice": Decimal(str(snap.get("seniorPrice", "1"))), "poolCash": Decimal(str(snap.get("poolCash", "0"))),
                "idle": atoms_to_usd(s.vault.idle), "marketCash": atoms_to_usd(s.market.marketCash),
                "totalSupplyAssets": atoms_to_usd(sa), "totalBorrowAssets": atoms_to_usd(s.market.tBA),
                "utilisation": (Decimal(s.market.tBA) / Decimal(sa)) if sa else Decimal(0),
                "seniorClaim": atoms_to_usd(w.senior), "firstLossClaim": atoms_to_usd(w.firstLoss),
                "curatorValue": atoms_to_usd(P.curator_value(s, p, t)),
                "licenceAccrued": atoms_to_usd(P.licence_accrued(s.market, p, t)),
                "licencePaid": atoms_to_usd(s.treasury.licencePaid), "treasuryCash": atoms_to_usd(s.treasury.cash),
                "badDebtTotal": atoms_to_usd(s.market.badDebtTotal)}

    def privacy_matrix(self, parties: Optional[Sequence[str]] = None, templates: Optional[Dict[str, str]] = None):
        """Parties x templates: how many active contracts each party's own ACS returns (N39)."""
        import pandas as pd
        from ..sim.fixtures import N39_TEMPLATES

        names = parties or ["borrower1", "borrower2", "senior1", "liquidator1", "petahour", "usdcx_admin",
                            "monitor", "ops"]
        tmpl = templates or N39_TEMPLATES
        m = {n: {t: len(self.ledger.active_contracts([self.parties[n]], [tid])) for t, tid in tmpl.items()}
             for n in names}
        return pd.DataFrame(m).T

    def traffic_report(self, *, by: str = "label"):
        """Per operation: count, bytes (total and mean), USD at US$60/MB. ``by='action'`` groups by
        World method. Simulator bytes are the exact model; live bytes are a JSON-size proxy."""
        import pandas as pd

        df = pd.DataFrame(self.ledger.rows)
        if df.empty:
            return df
        g = df[df.ok].groupby(by).agg(n=("bytes", "size"), calls=("call", "nunique"), bytes=("bytes", "sum"),
                                      mean_bytes=("bytes", "mean"), usd=("usd", "sum")).reset_index()
        g["mean_bytes"] = g["mean_bytes"].round(0).astype(int)
        # bytes of one World call (all its transactions: intent, batch, votes ...); the per-op figure
        # the ADR 9.3 table and the EVM comparison use when grouped by action
        g["bytes_per_call"] = (g["bytes"] / g["calls"]).round(0).astype(int)
        g["source"] = "sim exact model" if self.sim is not None else "live JSON-size proxy"
        return g.sort_values("bytes", ascending=False).reset_index(drop=True)

    def check(self, name: str, expected: Any, actual: Any, tol: Any = 0, **kw):
        """Record (and assert) one pinned number; see :class:`~.checks.CheckLog`."""
        return self.checklog.check(name, expected, actual, tol, **kw)

    def checks(self):
        return self.checklog.frame()
