"""Tier B: the Labs pool on the real local Canton sandbox (BUILD_SPEC d.6 ``World.live``, e N43/N49/N50).

The simulator (Tier A) models Canton; this module drives the *real* thing: the
``dpm sandbox --multi-sync`` network that runs on this machine, through the JSON Ledger API v2.
It is a faithful Python port of the Daml test harness (``daml/test/daml/Test/Setup.daml``:
``setupBase``, ``setupLabs``, ``setupPoolIn``, ``tryMint``, ``tryIntent``, ``batchArgsIn``), so
every check runs **in the Daml contracts on the ledger**, not in Python.

Canton concepts made concrete here
----------------------------------
* **Participants and hosting.** A party lives on a participant node; only that node can submit
  for it, and only that node stores the contracts the party is a stakeholder of. The sandbox has
  three participants (LIVE_SANDBOX_FACTS):

  ======================  ============  ===========================  ==========================
  participant             JSON API      synchronizers                PoC role (ADR 7.2 stand-in)
  ======================  ============  ===========================  ==========================
  ``sandbox``             7575          synchronizer-1, -2           P-L: every ``labs-*`` party
  ``pebblebox``           7864          synchronizer-1, -2           Petahour core node and the
                                                                     counterparties' validators
  ``sidebox``             8864          synchronizer-2 only          the USDCx registry node
  ======================  ============  ===========================  ==========================

* **Synchronizers.** ``synchronizer-2`` stands in for the Global Synchronizer (GS). The USDCx
  admin is hosted only on ``sidebox``, which is connected only to ``synchronizer-2``, so every
  transaction that touches cash *must* run there: the "USDCx-on-GS" rule. The PoC pins every
  submission to synchronizer-2 (ADR 3: the pool is anchored on the GS); ``synchronizer-1``
  (the dedicated-synchronizer stand-in) is used by :meth:`LiveLabs.reassignment_demo`.
* **DAR upload and vetting.** A participant can only process a transaction whose packages it has
  *vetted* on that synchronizer, so each DAR is uploaded once per synchronizer per participant
  (``POST /v2/dars?vetAllPackages=true&synchronizerId=...``). ``--dar`` cannot be used with
  ``--multi-sync``.
* **Read rights instead of stakeholding.** The batcher, the issuer, the members and the officer
  read ``labs-ops`` / ``labs-compliance`` contracts with ``readAs``; that only works because they
  are hosted on the same participant as ``labs-ops``.
* **Explicit disclosure.** Users on another participant never see the pool's ``IntentFactory``,
  ``PoolConfig`` or ``FreezeList``; they attach them to their command as *disclosed contracts*
  (the created-event blob that ``labs-ops`` / ``labs-compliance`` hands out off-ledger).
* **Cross-participant two-phase commit.** A batch written by the batcher on ``sandbox`` creates
  holdings for users on ``pebblebox`` and moves USDCx whose admin is on ``sidebox``: all three
  participants confirm one atomic transaction.

What cannot be done over the JSON API (recorded deviations, see the I2b handoff)
--------------------------------------------------------------------------------
* ``labs-ops`` stays **single-hosted** on ``sandbox`` at threshold 1. Re-hosting it on P-T/P-A at
  threshold 2 needs namespace topology transactions through the admin API; the 2-of-3 hosting
  and its fault behaviour are shown by the simulator (N04, N35, N36).
* No static time: ledger time is the wall clock, so the live replay compares the ledger with the
  exact reference **evaluated at the ledger's own batch times** instead of the S6 calendar.
* ``paidTrafficCost`` is 0 on the sandbox; byte counts below are JSON payload sizes (a proxy).
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import time as _time
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import urlparse

from ..atoms import atoms_to_usd, atoms_to_wad, hours_to_atoms, shares_to_atoms
from ..config import DAY, PoolParams
from ..errors import LabsError, TransportError
from ..ledger import templates as T
from ..ledger import values as V
from ..ledger.api import CreateCommand, ExerciseCommand, Submission, TxResult
from ..reference import oracle as RO
from ..reference import pool as P
from ..reference import traces as TR

# --------------------------------------------------------------------------------------------
# The live cast: World name -> (party-id hint, participant)
# --------------------------------------------------------------------------------------------
SANDBOX, PEBBLEBOX, SIDEBOX = "sandbox", "pebblebox", "sidebox"
DEFAULT_PORTS = {SANDBOX: 7575, PEBBLEBOX: 7864, SIDEBOX: 8864}

#: Labs' own parties: all on the Labs participant (ADR 7.2 P-L).
LABS_LIVE = {
    "ops": "labs-ops", "m_labs": "labs-m-labs", "m_trustee": "labs-m-trustee", "m_admin": "labs-m-admin",
    "batcher": "labs-batcher", "issuer": "labs-issuer", "curator": "labs-curator", "officer": "labs-kyc-officer",
    "compliance": "labs-compliance", "treasury": "labs-treasury", "desk": "labs-desk", "monitor": "labs-monitor",
}
#: Petahour core (the sister entity) and everyone outside Labs: on pebblebox.
OUTSIDE_LIVE = {
    "petahour": "petahour", "oracle": "petahour-oracle", "registry": "petahour-registry",
    "custodian": "custodian-tpe", "kyc": "kyc-provider", "host1": "host1",
    "senior1": "senior1", "senior2": "senior2", "junior1": "junior1", "borrower1": "borrower1",
    "borrower2": "borrower2", "liquidator1": "liquidator1", "anyone": "anyone",
    "retail": "retail", "sanctioned": "sanctioned", "twSupplier": "tw-supplier",
}
#: The USDCx registry: GS-only node.
REGISTRY_LIVE = {"usdcx_admin": "usdcx-admin"}

#: Labs-side readers of Petahour core contracts (Test.Setup ``labsReaders``).
LABS_READERS = ("ops", "batcher", "issuer", "curator", "treasury", "desk", "monitor", "compliance")
#: Receivers of USDCx (one preapproval each, providers = [ops]).
CASH_RECEIVERS = ("ops", "treasury", "desk", "curator", "petahour", "senior1", "senior2", "junior1",
                  "borrower1", "borrower2", "liquidator1", "anyone")
#: Faucet (Test.Setup ``faucet``, plus 1,000 for the treasury, which funds its co-investment).
FAUCET = {"senior1": "50000", "senior2": "50000", "junior1": "10000", "borrower1": "5000", "borrower2": "5000",
          "liquidator1": "50000", "desk": "50000", "anyone": "1000", "treasury": "1000"}
#: Screened and credentialed at bootstrap: (name, tier, country). Members trade; Protocol = Labs desks.
CREDENTIALED = [("senior1", "Participant", "US"), ("senior2", "Participant", "US"), ("junior1", "Participant", "US"),
                ("borrower1", "Participant", "US"), ("borrower2", "Participant", "US"),
                ("liquidator1", "Participant", "US"), ("anyone", "Participant", "US"), ("host1", "Participant", "US"),
                ("treasury", "Protocol", "US"), ("desk", "Protocol", "US"), ("twSupplier", "Participant", "TW")]
#: Fictional legal names the KYC mock screens (only caseRef reaches the ledger).
LEGAL_NAMES = {"sanctioned": "Shadow Compute Trading Ltd"}
SNAPSHOT_READERS = ("petahour", "senior1", "senior2", "junior1")

DAR_ORDER = ("petahour-labs-iface", "petahour-core-stub", "petahour-labs-mockcash", "petahour-labs-core",
             "petahour-labs-test")
USER_ID = "petahour-labs-poc"
POOL_BUCKET = "2028Q1"
ATOM_PARTS = P.ATOM_FIELDS


def _iso(t: int) -> str:
    """Whole seconds -> Daml ``Time`` JSON text."""
    from ..sim.clock import iso
    return iso(int(t) * 1_000_000)


def _secs(t: Any) -> int:
    from ..sim.clock import to_s
    return to_s(t)


def _atom(x: Any) -> int:
    """A Daml ``Numeric 0`` (atoms) from JSON text."""
    return int(Decimal(str(x)))


def _reltime(seconds: int) -> dict:
    return {"microseconds": str(int(seconds) * 1_000_000)}


def _opt(x: Any) -> Any:
    """A Daml ``Optional`` read back from JSON: None, the value, or (nested) a list."""
    if isinstance(x, list):
        return x[0] if x else None
    return x


def _variant(v: Any) -> Tuple[str, Any]:
    return (v.get("tag"), v.get("value")) if isinstance(v, dict) else (str(v), None)


# --------------------------------------------------------------------------------------------
# The network: one JSON client per participant, hosting, pinned synchronizer, metering
# --------------------------------------------------------------------------------------------
# The Atom fields of a Daml ``FillOutcome`` (the rest of the record is contract ids).
FILL_ATOMS = ("assetsIn", "assetsOut", "refund", "sharesMinted", "sharesBurned", "fee", "repaid", "badDebt",
              "seizedHourAtoms")


@dataclass
class Metered:
    label: str
    participant: str
    ms: float
    bytes: int
    paid_traffic_cost: int
    offset: int


class LiveNet:
    """The three sandbox participants, where each party is hosted, and a metered ``submit``."""

    def __init__(self, base_url: str = "http://localhost:7575", *, ports: Optional[Dict[str, int]] = None,
                 timeout: float = 60):
        from ..ledger.json_api import JsonLedgerClient

        u = urlparse(base_url)
        host = u.hostname or "localhost"
        if host not in ("localhost", "127.0.0.1", "::1"):
            raise ValueError("the live tier only talks to a local sandbox")
        ports = dict(DEFAULT_PORTS, **(ports or {}))
        if u.port:
            ports[SANDBOX] = u.port
        self.urls = {name: f"{u.scheme or 'http'}://{host}:{port}" for name, port in ports.items()}
        self.clients = {name: JsonLedgerClient(url, timeout=timeout, user_id=USER_ID) for name, url in self.urls.items()}
        self.host_of: Dict[str, str] = {}
        self.log: List[Metered] = []
        self._aliases: Optional[Dict[str, str]] = None

    # -- synchronizers -----------------------------------------------------------------------
    @property
    def aliases(self) -> Dict[str, str]:
        if self._aliases is None:
            self._aliases = self.clients[SANDBOX].synchronizer_aliases()
        return self._aliases

    @property
    def gs(self) -> str:
        """synchronizer-2: the Global Synchronizer stand-in (USDCx lives here)."""
        return self.aliases["synchronizer-2"]

    @property
    def labs_sync(self) -> str:
        """synchronizer-1: the dedicated labs-sync stand-in (ADR 7.1, gated G3)."""
        return self.aliases["synchronizer-1"]

    def topology(self) -> List[dict]:
        """participant, URL, connected synchronizer aliases, liveness."""
        rows = []
        for name, c in self.clients.items():
            try:
                al = sorted(c.synchronizer_aliases(refresh=True))
                ok = c.livez()
            except Exception as exc:                      # a node may be down; report it, do not fail
                al, ok = [f"error: {type(exc).__name__}"], False
            rows.append({"participant": name, "url": self.urls[name], "synchronizers": ", ".join(al), "livez": ok})
        return rows

    # -- packages -----------------------------------------------------------------------------
    def upload_dars(self, dars_dir: Path) -> List[dict]:
        """Upload and vet the 5 DARs once per synchronizer per participant (idempotent)."""
        manifest = json.loads((dars_dir / "manifest.json").read_text())
        rows = []
        for pname, c in self.clients.items():
            for sid in c.synchronizers():
                alias = next((a for a, s in c.synchronizer_aliases().items() if s == sid), sid)
                for name in DAR_ORDER:
                    entry = manifest[name]
                    t0 = _time.perf_counter()
                    pkg = c.upload_dar(str(dars_dir / entry["file"]), sid)
                    rows.append({"participant": pname, "synchronizer": alias, "package": name,
                                 "packageId": pkg[:12] + "...", "ms": round((_time.perf_counter() - t0) * 1000, 1),
                                 "matchesManifest": pkg == entry["packageId"]})
        return rows

    # -- parties and users --------------------------------------------------------------------
    def allocate(self, hint: str, participant: str) -> str:
        """Allocate ``hint`` on ``participant`` (on every synchronizer it is connected to)."""
        pid = self.clients[participant].allocate_party(hint)
        self.host_of[pid] = participant
        return pid

    def grant_users(self, read_as: Dict[str, Sequence[str]]) -> None:
        """One PoC user per participant with ``CanActAs`` for every party hosted there (BUILD_SPEC
        d.3: Tier B uses one PoC user) and ``CanReadAs`` for the listed parties."""
        for pname, c in self.clients.items():
            mine = [p for p, h in self.host_of.items() if h == pname]
            if mine:
                c.create_user(USER_ID, mine[0], mine, list(read_as.get(pname, ())))

    # -- commands -----------------------------------------------------------------------------
    def client_for(self, party: str):
        return self.clients[self.host_of[party]]

    def submit(self, label: str, act_as: Sequence[str], commands: Sequence[Any], *, read_as: Sequence[str] = (),
               disclosed: Sequence[Any] = (), command_id: Optional[str] = None,
               synchronizer: Optional[str] = None) -> TxResult:
        """Submit on the participant hosting ``act_as[0]``, pinned to the GS stand-in by default.

        Every actAs / readAs party must be hosted on that participant: Canton only lets a node
        submit for (and read the contracts of) the parties it hosts.
        """
        node = self.host_of[act_as[0]]
        for p in list(act_as) + list(read_as):
            if self.host_of.get(p) != node:
                raise ValueError(f"{label}: {p} is not hosted on {node}; use disclosure instead of readAs")
        sub = Submission(act_as=list(act_as), commands=list(commands), read_as=list(read_as),
                         disclosed=list(disclosed), synchronizer_id=synchronizer or self.gs, user_id=USER_ID)
        if command_id:
            sub.command_id = command_id
        t0 = _time.perf_counter()
        tx = self.clients[node].submit(sub)
        self.log.append(Metered(label, node, round((_time.perf_counter() - t0) * 1000, 1), tx.bytes_estimate,
                                tx.paid_traffic_cost, tx.offset))
        return tx

    def acs(self, party: str, template_ids: Optional[Sequence[str]] = None) -> list:
        """The active contracts ``party`` sees, read from the participant hosting it."""
        return self.client_for(party).active_contracts([party], list(template_ids) if template_ids else None)


# --------------------------------------------------------------------------------------------
# The live pool: bootstrap (c.0 steps), S6 steps 1 to 5, reference comparison
# --------------------------------------------------------------------------------------------
@dataclass
class LiveBatch:
    """One live batch: what was applied, the ledger's verdict and the reference comparison."""

    step: str
    batch_time: int
    seq: int
    intents: List[str]
    outcomes: List[dict]
    mismatches: List[str] = field(default_factory=list)
    fields: int = 0


class LiveLabs:
    """The Labs pool on the sandbox. Created by :meth:`World.bootstrap` on a live ``World``."""

    def __init__(self, world: Any, base_url: str = "http://localhost:7575", dars_dir: Optional[Path] = None):
        self.w = world
        self.net = LiveNet(base_url)
        self.dars_dir = dars_dir
        self.suffix = world.hint_suffix
        self.mocks = world.mocks
        self.parties: Dict[str, str] = {}
        self.names: Dict[str, str] = {}
        self.c: Dict[str, Any] = {}                 # contract ids of singletons
        self.preapprovals: Dict[str, str] = {}      # name -> UsdcxPreapproval cid
        self.credentials: Dict[str, str] = {}       # name -> LabsMember cid
        self.screenings: List[dict] = []
        self.receipts: Dict[str, dict] = {}         # receiptId -> {cid, owner, hours, expiry, ...}
        self.prints: List[dict] = []
        self.batches: List[LiveBatch] = []
        self.uploads: List[dict] = []
        self.ref_state: Optional[P.PoolState] = None
        self.ref_positions: Dict[str, P.PositionState] = {}
        self.params: Optional[PoolParams] = None
        self._seq = 0
        self._last_t = 0
        self.timings: Dict[str, float] = {}

    # -- small helpers ------------------------------------------------------------------------
    def p(self, name: str) -> str:
        return self.parties.get(name, name)

    def now(self) -> int:
        """Whole seconds of wall-clock (= ledger) time, strictly increasing between calls that need it."""
        t = int(_time.time())
        if t <= self._last_t:
            _time.sleep(self._last_t + 1 - _time.time())
            t = int(_time.time())
        self._last_t = t
        return t

    def sub(self, label: str, who: str, cmd: Any, **kw) -> TxResult:
        return self.net.submit(label, [self.p(who)], [cmd], **kw)

    def acs(self, who: str, template_id: str) -> list:
        return self.net.acs(self.p(who), [template_id])

    def one(self, who: str, template_id: str, pred=lambda a: True):
        xs = [e for e in self.acs(who, template_id) if pred(e.args)]
        if len(xs) != 1:
            raise RuntimeError(f"expected one {template_id.split(':')[-1]} for {who}, found {len(xs)}")
        return xs[0]

    def _vote(self, action: V.Variant, label: str) -> Tuple[str, Any]:
        """Test.Setup ``opsVote``: m_labs proposes, m_trustee approves, m_labs executes (readAs ops)."""
        exp = _iso(self.now() + DAY)
        v1 = self.sub(f"vote:{label}:propose", "m_labs", ExerciseCommand(T.OPS_RULES, self.c["rules"], "OpsRules_Propose", {
            "proposer": self.p("m_labs"), "action": action, "expiresAt": exp})).created_cid(T.OPS_VOTE)
        v2 = self.sub(f"vote:{label}:approve", "m_trustee", ExerciseCommand(T.OPS_VOTE, v1, "OpsVote_Approve", {
            "approver": self.p("m_trustee")})).created_cid(T.OPS_VOTE)
        res = self.net.submit(f"vote:{label}:execute", [self.p("m_labs")], [ExerciseCommand(
            T.OPS_RULES, self.c["rules"], "OpsRules_Execute", {"executor": self.p("m_labs"), "voteCid": v2})],
            read_as=[self.p("ops")]).exercise_result
        return _variant(res)

    # =========================================================================================
    # Bootstrap: Test.Setup setupBase + setupLabs + setupPoolIn, on three participants
    # =========================================================================================
    def bootstrap(self, params: PoolParams) -> None:
        t_start = _time.perf_counter()
        # 0. DARs on every participant and synchronizer
        if self.dars_dir is not None:
            self.uploads = self.net.upload_dars(self.dars_dir)
        self.timings["dars"] = _time.perf_counter() - t_start

        # 1. parties (hints get a unique suffix: the sandbox is shared and long-lived)
        for table, node in ((LABS_LIVE, SANDBOX), (OUTSIDE_LIVE, PEBBLEBOX), (REGISTRY_LIVE, SIDEBOX)):
            for name, hint in table.items():
                pid = self.net.allocate(f"phl-{hint}{self.suffix}", node)
                self.parties[name], self.names[pid] = pid, name
        p = self.p
        self.net.grant_users({SANDBOX: [p("ops"), p("compliance")]})
        self.timings["parties"] = _time.perf_counter() - t_start
        labs_r = [p(n) for n in LABS_READERS]

        # 2. USDCx registry rules on the GS (admin on sidebox), preapprovals, faucet
        admin = p("usdcx_admin")
        self.usdcx = {"admin": admin, "id": "USDCx"}
        receivers = [p(n) for n in CASH_RECEIVERS]
        self.c["usdcx_rules"] = self.sub("usdcx:rules", "usdcx_admin", CreateCommand(T.USDCX_RULES, {
            "admin": admin, "instrumentId": self.usdcx, "readers": list(dict.fromkeys(labs_r + receivers))})
        ).created_cid(T.USDCX_RULES)
        for n in CASH_RECEIVERS:
            self.preapprovals[n] = self.sub(f"usdcx:preapproval:{n}", n, ExerciseCommand(
                T.USDCX_RULES, self.c["usdcx_rules"], "UsdcxRules_RequestPreapproval",
                {"receiver": p(n), "providers": [p("ops")]})).exercise_result
        for n, amt in FAUCET.items():
            self.sub(f"usdcx:mint:{n}", "usdcx_admin", ExerciseCommand(T.USDCX_RULES, self.c["usdcx_rules"], "UsdcxRules_Mint", {
                "owner": p(n), "amount": Decimal(amt), "preapprovalCid": self.preapprovals[n]}))

        # 3. the TCPI feed (Petahour's oracle; Labs and the liquidator read it)
        from ..mocks.tcpi_federation import DEFAULT_INDEX, DEFAULT_UNIVERSE, create_feed_command

        fed = self.mocks.federation
        self.c["feed"] = self.sub("tcpi:feed", "oracle", create_feed_command(
            p("oracle"), labs_r + [p("liquidator1")], fed, max_deviation_bps=params.max_deviation_bps)
        ).created_cid(T.TCPI_FEED)

        # 4. L1: labs-ops' singletons, while it is still allowed to submit (bootstrap only)
        ops, comp = p("ops"), p("compliance")
        members = [p("m_labs"), p("m_trustee"), p("m_admin")]
        self.c["rules"] = self.sub("ops:rules", "ops", CreateCommand(T.OPS_RULES, {
            "ops": ops, "members": members, "threshold": 2})).created_cid(T.OPS_RULES)
        self.c["index"] = self.sub("ops:index", "ops", CreateCommand(T.PASSPORT_INDEX, {
            "ops": ops, "registered": V.DamlSet(())})).created_cid(T.PASSPORT_INDEX)
        self.c["oracle_cfg"] = self.sub("ops:oracle-config", "ops", CreateCommand(T.ORACLE_CONFIG, {
            "ops": ops, "indexId": DEFAULT_INDEX, "feedPublisher": p("oracle"), "universeId": DEFAULT_UNIVERSE,
            "expectedKeysetHash": fed.keyset_hash, "haircutBps": params.haircut_bps,
            "maxStaleness": _reltime(params.max_staleness)})).created_cid(T.ORACLE_CONFIG)
        # L2: compliance's delegation to the KYC officer and the empty freeze list
        self.c["compliance"] = self.sub("compliance:delegation", "compliance", CreateCommand(T.COMPLIANCE_DELEGATION, {
            "compliance": comp, "officer": p("officer"), "ops": ops, "provider": p("kyc"), "members": members,
            "threshold": 2})).created_cid(T.COMPLIANCE_DELEGATION)
        self.c["freeze"] = self.sub("compliance:freeze-list", "compliance", CreateCommand(T.FREEZE_LIST, {
            "compliance": comp, "ops": ops, "frozen": V.DamlSet(()), "version": 1})).created_cid(T.FREEZE_LIST)
        self.timings["bootstrap"] = _time.perf_counter() - t_start
        self.params = params

    def create_pool(self, params: PoolParams) -> dict:
        """L4 + setupPoolIn: the Parity issuer delegation and the pool, each by a 2-of-3 vote."""
        p = self.p
        kind, res = self._vote(V.Variant("CreateIssuerDelegation", {
            "issuer": p("issuer"), "mode": params.mode, "universeId": self.mocks.attestation.universe_id,
            "compliance": p("compliance"), "passportRegistry": p("registry")}), "issuer-delegation")
        self.c["issuer_delegation"] = res["issuerDelegationCid"]
        launch = self.now()
        maturity = launch + 400 * DAY
        self.params = params = dataclasses.replace(params, maturity=maturity, bucket=POOL_BUCKET)
        self.pool_id = {"sku": params.sku, "bucket": params.bucket}
        cfg = {
            "poolId": self.pool_id, "mode": params.mode, "maturity": _iso(maturity),
            "cashInstrument": self.usdcx, "cashRegistryCid": self.c["usdcx_rules"],
            "opsPreapprovalCid": self.preapprovals["ops"],
            "lltvWad": atoms_to_wad(params.lltv_wad), "aprWad": atoms_to_wad(params.apr_wad),
            "incentiveWad": atoms_to_wad(params.incentive_wad),
            "originationFeeBps": params.origination_fee_bps, "curatorFeeBps": params.curator_fee_bps,
            "seniorYieldBps": params.senior_yield_bps, "licenceBps": params.licence_bps,
            "curator": p("curator"), "treasury": p("treasury"), "petahour": p("petahour"),
            "oracleCfgCid": self.c["oracle_cfg"], "escapeGrace": _reltime(params.escape_grace),
            "maxItems": params.max_items, "maxPerRequester": params.max_per_requester,
            "flNoticeSeconds": params.fl_notice_seconds, "minFirstLossBps": params.min_first_loss_bps,
            "paymentDates": [_iso(d * DAY) for d in params.payment_dates], "snapshotReaders": [],
        }
        kind, res = self._vote(V.Variant("CreatePool", {
            "config": cfg, "batcher": p("batcher"), "issuer": p("issuer"),
            "snapshotReaders": [p(n) for n in SNAPSHOT_READERS], "compliance": p("compliance"),
            "launchTime": _iso(launch)}), "create-pool")
        self.c.update(config=res["configCid"], ledger=res["ledgerCid"], treasury=res["treasuryCid"],
                      factory=res["factoryCid"], delegation=res["batcherDelegationCid"],
                      satellites=res["satellites"])
        self.launch = launch
        self.ref_state = P.new_pool(launch)
        self.ref_positions = {}
        return {"launchTime": launch, "maturity": maturity, **{k: res[k] for k in ("ledgerCid", "factoryCid")}}

    # =========================================================================================
    # S6 step 1: onboarding (KYC screening -> credential), checked by Daml on the ledger
    # =========================================================================================
    def onboard(self, name: str, tier: str = "Participant", country: str = "US",
                investor_class: str = "institutional") -> dict:
        """The provider screens (only caseRef, country, class and flags reach the ledger), then the
        officer exercises ``Compliance_Issue`` (readAs labs-compliance). Raises the ledger's LabsError."""
        p = self.p
        result = self.mocks.kyc.screen(LEGAL_NAMES.get(name, name), p(name), country, investor_class,
                                       screened_at=self.now())
        row = {"name": name, "participant": self.net.host_of[p(name)], "decision": result.decision,
               "country": result.country, "class": result.investorClass, "flags": ",".join(result.flags),
               "caseRef": result.caseRef}
        scr = self.sub(f"kyc:screen:{name}", "kyc", CreateCommand(T.SCREENING_RESULT, result.ledger_args(
            p("kyc"), p("compliance")))).created_cid(T.SCREENING_RESULT)
        try:
            tx = self.net.submit(f"kyc:issue:{name}", [p("officer")], [ExerciseCommand(
                T.COMPLIANCE_DELEGATION, self.c["compliance"], "Compliance_Issue", {
                    "screeningCid": scr, "tier": tier, "kycExpiry": _iso(self.now() + 365 * DAY)})],
                read_as=[p("compliance")])
        except LabsError as exc:
            row.update(result=exc.error_id)
            self.screenings.append(row)
            raise
        self.credentials[name] = tx.created_cid(T.LABS_MEMBER)
        row.update(result="credential")
        self.screenings.append(row)
        return row

    def onboard_all(self) -> List[dict]:
        out = []
        for name, tier, cc in CREDENTIALED:
            out.append(self.onboard(name, tier, cc))
        return out

    # =========================================================================================
    # S6 step 2: TCPI prints (2-of-3 secp256k1 signatures verified inside the Daml choice)
    # =========================================================================================
    def publish_tcpi(self, answer: str, signers: Sequence[int] = (0, 2), emergency: bool = False) -> dict:
        from ..mocks.tcpi_federation import publish_command

        eng = self.mocks.tcpi.engine
        day = eng.last.day + 1 if eng.last is not None else 1
        now = self.now()
        pr = eng.compute(day, now, emergency=emergency, answer=answer)
        signed = self.mocks.federation.sign_print(pr, signers)
        tx = self.sub(f"tcpi:publish:day{day}", "oracle", publish_command(self.c["feed"], signed))
        eng.commit(signed.print)
        self.c["feed"] = tx.created_cid(T.TCPI_FEED)
        row = {"day": day, "asOf": now, "answer": pr.answer, "signers": tuple(signers), "emergency": emergency,
               "roundCid": tx.created_cid(T.TCPI_ROUND)[:16] + "..."}
        self.prints.append(row)
        return row

    def latest(self):
        from ..sim.handlers.core_stub import latest_of
        return latest_of(self.one("ops", T.TCPI_FEED).args)

    def quote(self, t: Optional[int] = None):
        return RO.quote(RO.OracleConfig(self.params.haircut_bps, self.params.max_staleness), None, self.latest(),
                        int(t if t is not None else _time.time()))

    # =========================================================================================
    # S6 step 3: passport, attestation, receipts (Issuer_ApproveMint runs every check on-ledger)
    # =========================================================================================
    def register_passport(self, host: str = "host1", passport_id: str = "P-1", sku: str = "B200",
                          gpu_count: int = 8) -> dict:
        from ..mocks import TeeHost

        p, svc = self.p, self.mocks.attestation
        tee = TeeHost(passport_id, sku, gpu_count)
        readers = [p(n) for n in LABS_READERS]
        pcid = self.sub(f"passport:create:{passport_id}", "registry", svc.passport_create_command(
            p("registry"), readers, p(host), tee)).created_cid(T.COMPUTE_PASSPORT)
        scid = self.sub(f"passport:state:{passport_id}", "registry", svc.state_create_command(
            p("registry"), readers, passport_id)).created_cid(T.ATTESTATION_STATE)
        rec = svc.attest(tee, self.now())
        tx = self.sub(f"passport:attest:{passport_id}", "registry", svc.record_command(scid, rec))
        pod = tx.created_cid(T.POD_ATTESTATION)
        kind, res = self._vote(V.Variant("RegisterPassport", {"indexCid": self.c["index"], "passportId": passport_id}),
                               "register-passport")
        self.c["index"] = res["newIndexCid"]
        self.c[f"capacity:{passport_id}"] = res["capacityCid"]
        self.c[f"passport:{passport_id}"], self.c[f"pod:{passport_id}"] = pcid, pod
        return {"passportId": passport_id, "host": host, "sku": sku, "gpuCount": gpu_count,
                "attestationSigners": [i for i, _ in rec.sigs], "kid": "mock-nras-es384-1"}

    def mint_receipt(self, hours: int, expiry_seconds: int, *, host: str = "host1", owner: Optional[str] = None,
                     passport_id: str = "P-1") -> str:
        """Test.Setup ``tryMint`` + ``transferReceipt``: bailment (custodian), request (host),
        ``Issuer_ApproveMint`` (issuer, readAs ops), then offer and accept (FreezeList disclosed)."""
        p = self.p
        mint_time = self.now()
        expiry = mint_time + int(expiry_seconds)
        b = self.mocks.custodian.bail(passport_id, p(host), int(hours), expiry, now=mint_time)
        bcid = self.sub("receipt:bailment", "custodian", self.mocks.custodian.create_command(
            b, [p("ops"), p("issuer")], p("custodian"))).created_cid(T.BAILMENT_RECORD)
        cap = self.one("ops", T.CAPACITY_REGISTRY, lambda a: a["passportId"] == passport_id)
        rid = f"{passport_id}#{int(cap.args['receiptsIssued']) + 1}"
        req = self.sub("receipt:request", host, CreateCommand(T.RECEIPT_MINT_REQUEST, {
            "host": p(host), "ops": p("ops"), "requestId": "req-" + rid, "passportId": passport_id, "sku": "B200",
            "gpuHours": int(hours), "expiry": _iso(expiry), "bailmentCid": bcid})).created_cid(T.RECEIPT_MINT_REQUEST)
        tx = self.net.submit("receipt:approve-mint", [p("issuer")], [ExerciseCommand(
            T.ISSUER_DELEGATION, self.c["issuer_delegation"], "Issuer_ApproveMint", {
                "requestCid": req, "capacityCid": cap.contract_id, "passportCid": self.c[f"passport:{passport_id}"],
                "attestationCid": self.c[f"pod:{passport_id}"], "credentialCid": self.credentials[host],
                "freezeCid": self.c["freeze"], "mintTime": _iso(mint_time), "receiptId": rid})],
            read_as=[p("ops")])
        rcid = tx.exercise_result
        holder = host
        if owner and owner != host:
            offer = self.sub("receipt:offer", host, ExerciseCommand(T.WAREHOUSE_RECEIPT, rcid, "Receipt_OfferTransfer",
                                                                   {"newOwner": p(owner)})).exercise_result
            fd = self.one("compliance", T.FREEZE_LIST).disclosed()
            rcid = self.sub("receipt:accept", owner, ExerciseCommand(T.RECEIPT_TRANSFER_OFFER, offer, "ReceiptOffer_Accept", {
                "credentialCid": self.credentials[owner], "freezeCid": self.c["freeze"]}), disclosed=[fd]).exercise_result
            holder = owner
        self.receipts[rid] = {"receiptId": rid, "cid": rcid, "owner": holder, "hours": int(hours), "expiry": expiry,
                              "sku": "B200", "passportId": passport_id, "bailmentHash": b.bailment_hash}
        return rid

    def capacity(self, passport_id: str = "P-1") -> dict:
        a = self.one("ops", T.CAPACITY_REGISTRY, lambda a: a["passportId"] == passport_id).args
        return {"encumberedHours": int(a["encumberedHours"]), "receiptsIssued": int(a["receiptsIssued"])}

    # =========================================================================================
    # Intents and the single-writer batch (S6 steps 4 and 5)
    # =========================================================================================
    def _unlocked(self, who: str) -> List[str]:
        return [e.contract_id for e in self.acs(who, T.USDCX_HOLDING)
                if e.args.get("owner") == self.p(who) and _opt(e.args.get("lock")) is None]

    def intent(self, who: str, tag: str, value: Any, ref_args: Dict[str, Any], inbound: Optional[Decimal] = None) -> dict:
        """``IntentFactory_Submit`` as ``who`` (Test.Setup ``tryIntent``). Cash-in ops first lock the
        amount in a USDCx ``Allocation`` to labs-ops; the factory and config are disclosed."""
        p = self.p
        self._seq += 1
        iid = f"i{self._seq:06d}"
        now = self.now()
        deadline = now + DAY
        alloc = None
        if inbound is not None:
            spec = {"settlement": {"executor": p("ops"), "settlementRef": iid, "requestedAt": _iso(now),
                                   "allocateBefore": _iso(deadline), "settleBefore": _iso(deadline),
                                   "meta": {"values": {}}},
                    "transferLegId": "leg-0",
                    "transferLeg": {"sender": p(who), "receiver": p("ops"), "amount": inbound,
                                    "instrumentId": self.usdcx, "meta": {"values": {}}}}
            alloc = self.sub(f"intent:allocate:{iid}", who, ExerciseCommand(
                T.USDCX_RULES, self.c["usdcx_rules"], "UsdcxRules_Allocate",
                {"sender": p(who), "inputs": self._unlocked(who), "spec": spec})).exercise_result
        fac = self.one("ops", T.INTENT_FACTORY)
        cfg = next(e for e in self.acs("ops", T.POOL_CONFIG) if e.contract_id == fac.args["configCid"])
        self.sub(f"intent:submit:{tag}", who, ExerciseCommand(T.INTENT_FACTORY, fac.contract_id, "IntentFactory_Submit", {
            "requester": p(who), "intentId": iid, "op": V.Variant(tag, value), "allocationCid": alloc,
            "credentialCid": self.credentials.get(who), "requestedAt": _iso(now), "deadline": _iso(deadline)}),
            disclosed=[fac.disclosed(), cfg.disclosed()])
        return {"intentId": iid, "who": who, "tag": tag, "requestedAt": now, "deadline": deadline, "ref": ref_args}

    def batch(self, step: str, queued: List[dict], mode: str = "Strict") -> LiveBatch:
        """Fold the queued intents into one ``Batch_Apply`` (actAs batcher, readAs ops), then apply
        the same items to the exact reference at the ledger's batchTime and compare every field."""
        p = self.p
        by_id = {q["intentId"]: q for q in queued}
        intents = [e for e in self.acs("ops", T.POOL_INTENT) if e.args["intentId"] in by_id]
        positions = {(e.args["borrower"], e.args["positionId"]): e.contract_id for e in self.acs("ops", T.LOAN_POSITION)}
        rows = []
        for e in intents:
            q = by_id[e.args["intentId"]]
            tag, val = _variant(e.args["op"])
            pos_ref = None
            if isinstance(val, dict) and "positionId" in val:
                pos_ref = positions.get((val.get("borrower", e.args["requester"]), val["positionId"]))
            item = V.Variant("ItemIntent", {"intentCid": e.contract_id, "positionCid": pos_ref,
                                            "payoutPreapproval": self.preapprovals.get(q["who"])})
            rows.append(((P.OP_CLASS[tag], q["requestedAt"], q["intentId"]), item, q))
        rows.sort(key=lambda r: r[0])
        ledger = self.one("ops", T.POOL_LEDGER)
        seq = int(ledger.args["batchSeq"])
        bt = self.now()
        sat = self.c["satellites"]
        args = {"batchTime": _iso(bt), "expectedSeq": seq, "mode": mode, "items": [r[1] for r in rows],
                "treasuryCid": self.one("ops", T.TREASURY_LEDGER).contract_id, "feedCid": self.c["feed"],
                "freezeCid": self.c["freeze"], "petahourPreapproval": self.preapprovals["petahour"],
                "satellites": sat, "batchRef": f"{self.pool_id['sku']}-{self.pool_id['bucket']}#{seq}"}
        cmd_id = hashlib.sha256(f"{self.pool_id['sku']}-{self.pool_id['bucket']}{self.suffix}|{seq}".encode()).hexdigest()
        tx = self.net.submit(f"batch:{step}", [p("batcher")], [ExerciseCommand(
            T.BATCHER_DELEGATION, self.c["delegation"], "Batch_Apply", {"ledgerCid": ledger.contract_id, "args": args})],
            read_as=[p("ops")], command_id=cmd_id)
        res = tx.exercise_result
        if res.get("satellites"):
            self.c["satellites"] = _opt(res["satellites"])
        outcomes = []
        for o in res["outcomes"]:
            tag, val = _variant(o)
            if tag == "Filled":      # FillOutcome: nine Atom fields, then contract-id bookkeeping
                fo = val["outcome"]
                outcomes.append({"ref": val["ref"], "tag": tag, **{k: _atom(fo[k]) for k in FILL_ATOMS},
                                 "positionCid": _opt(fo.get("positionCid"))})
            else:
                outcomes.append({"ref": val["ref"], "tag": tag, "rejection": val["rejection"]})
        lb = LiveBatch(step, bt, seq, [r[2]["intentId"] for r in rows], outcomes)
        self._compare(lb, [r[2] for r in rows])
        self.batches.append(lb)
        return lb

    # -- the exact reference at the ledger's batchTime ----------------------------------------
    def _ref_item(self, q: dict) -> P.Item:
        a = dict(q["ref"])
        if q["tag"] == "OpPostCollateral":
            a["receipts"] = [P.Receipt(r["receiptId"], self.p(r["owner"]), Decimal(r["hours"]), r["expiry"], r["sku"],
                                       r["passportId"], r["bailmentHash"]) for r in a.pop("receipts")]
        return P.Item(self.p(q["who"]), P.Op.make(q["tag"], **a), q["intentId"], q["requestedAt"], q["deadline"])

    def _compare(self, lb: LiveBatch, queued: List[dict]) -> None:
        env = P.Env(self.params, self.quote(lb.batch_time), lambda party: True,
                    curator=self.p("curator"), treasury=self.p("treasury"), petahour=self.p("petahour"))
        res = P.apply_batch(env, self.ref_state, self.ref_positions, [self._ref_item(q) for q in queued],
                            lb.batch_time, "Strict", expected_seq=lb.seq)
        self.ref_state, self.ref_positions = res.state, res.positions
        live, ref = self.live_fields(), self.ref_fields()
        for o, ro in zip(lb.outcomes, res.outcomes):
            for k in FILL_ATOMS:
                live[f"fill.{o['ref']}.{k}"] = str(o.get(k, "-"))
                ref[f"fill.{ro.ref}.{k}"] = str(getattr(ro.fill, k)) if ro.filled else "-"
        lb.fields = len(set(live) | set(ref))
        lb.mismatches = [f"{k}: live {live.get(k)} != reference {ref.get(k)}"
                         for k in sorted(set(live) | set(ref)) if live.get(k) != ref.get(k)]
        self._last_compare = (live, ref)

    def live_fields(self) -> Dict[str, str]:
        """Every PoolLedger / TreasuryLedger atom, the clocks, positions and holdings, as text."""
        lg = self.one("ops", T.POOL_LEDGER).args
        tr = self.one("ops", T.TREASURY_LEDGER).args["state"]
        out: Dict[str, str] = {}
        for part, src in (("market", lg["market"]), ("vault", lg["vault"]), ("treasury", tr)):
            for k in ATOM_PARTS[part]:
                out[f"{part}.{k}"] = str(_atom(src[k]))
        out["market.lastAccrual"] = str(_secs(lg["market"]["lastAccrual"]))
        out["vault.lastSettled"] = str(_secs(lg["vault"]["lastSettled"]))
        out["vault.flGeneration"] = str(int(lg["vault"]["flGeneration"]))
        out["batchSeq"] = str(int(lg["batchSeq"]))
        out["lastBatchAt"] = str(_secs(lg["lastBatchAt"]))
        for e in self.acs("ops", T.LOAN_POSITION):
            a, pid = e.args, e.args["positionId"]
            out[f"position.{pid}.borrowShares"] = str(_atom(a["borrowShares"]))
            out[f"position.{pid}.collateral"] = str(hours_to_atoms(a["collateralHours"]))
            out[f"position.{pid}.feePaidUpTo"] = str(_atom(a["feePaidUpTo"]))
        gen = int(lg["vault"]["flGeneration"])
        held: Dict[str, int] = {}
        for e in self.acs("ops", T.TRANCHE_HOLDING):
            a = e.args
            tranche = a["tranche"]
            if tranche == "FirstLoss" and int(a["generation"]) != gen:
                continue
            key = f"holding.{self.names.get(a['owner'], a['owner'])}.{tranche}"
            held[key] = held.get(key, 0) + shares_to_atoms(a["shares"])
        out.update({k: str(v) for k, v in held.items()})
        return out

    def ref_fields(self) -> Dict[str, str]:
        s = self.ref_state
        out: Dict[str, str] = {}
        for part in ("market", "vault", "treasury"):
            for k in ATOM_PARTS[part]:
                out[f"{part}.{k}"] = str(getattr(getattr(s, part), k))
        out["market.lastAccrual"] = str(s.market.lastAccrual)
        out["vault.lastSettled"] = str(s.vault.lastSettled)
        out["vault.flGeneration"] = str(s.vault.flGeneration)
        out["batchSeq"] = str(s.batchSeq)
        out["lastBatchAt"] = str(s.lastBatchAt)
        for pid, ps in self.ref_positions.items():
            out[f"position.{pid}.borrowShares"] = str(ps.borrowShares)
            out[f"position.{pid}.collateral"] = str(ps.collateral)
            out[f"position.{pid}.feePaidUpTo"] = str(ps.feePaidUpTo)
        for owner, sh in s.holdings.senior.items():
            if sh:
                out[f"holding.{self.names.get(owner, owner)}.Senior"] = str(sh)
        for (owner, gen), sh in s.holdings.first_loss.items():
            if sh and gen == s.vault.flGeneration:
                out[f"holding.{self.names.get(owner, owner)}.FirstLoss"] = str(sh)
        return out

    def comparison_table(self):
        """field, live, reference, equal (after the last batch)."""
        import pandas as pd

        live, ref = self._last_compare
        return pd.DataFrame([{"field": k, "live": live.get(k), "reference": ref.get(k), "equal": live.get(k) == ref.get(k)}
                             for k in sorted(set(live) | set(ref))])

    # -- typed pool actions (amounts in USD / hours / shares, as Daml Decimal text) ------------
    def deposit_senior(self, who: str, usd: str) -> dict:
        return self.intent(who, "OpSeniorDeposit", {"assets": Decimal(usd)}, {"assets": Decimal(usd)}, Decimal(usd))

    def deposit_first_loss(self, who: str, usd: str) -> dict:
        return self.intent(who, "OpFirstLossDeposit", {"assets": Decimal(usd)}, {"assets": Decimal(usd)}, Decimal(usd))

    def treasury_fund(self, usd: str) -> dict:
        return self.intent("treasury", "OpTreasuryFund", {"assets": Decimal(usd)}, {"assets": Decimal(usd)}, Decimal(usd))

    def treasury_co_invest(self, usd: str) -> dict:
        return self.intent("treasury", "OpTreasuryCoInvest", {"assets": Decimal(usd)}, {"assets": Decimal(usd)})

    def allocate(self, usd: str) -> dict:
        return self.intent("curator", "OpCuratorAllocate", {"assets": Decimal(usd)}, {"assets": Decimal(usd)})

    def post_collateral(self, who: str, receipt_ids: Sequence[str], position_id: str) -> dict:
        rs = [self.receipts[r] for r in receipt_ids]
        return self.intent(who, "OpPostCollateral", {"positionId": position_id, "receiptCids": [r["cid"] for r in rs]},
                           {"positionId": position_id, "receipts": rs})

    def borrow(self, who: str, position_id: str, usd: Decimal) -> dict:
        v = {"positionId": position_id, "assets": usd, "maxFee": usd}
        return self.intent(who, "OpBorrow", v, dict(v))

    def max_borrow(self, position_id: str) -> int:
        """The borrow limit at now, from the live position and the live feed (reference maths)."""
        q = self.quote()
        if isinstance(q, P.Rejection):
            raise LabsError(q.error_id, q.meta_dict)
        return P.max_borrow(self.ref_positions[position_id], q, self.params, int(_time.time()))

    def fill(self, intent_id: str) -> dict:
        for b in self.batches:
            for o in b.outcomes:
                if o["ref"] == intent_id:
                    return o
        raise KeyError(intent_id)

    # =========================================================================================
    # Privacy (N50) and reassignment (N43)
    # =========================================================================================
    def privacy_table(self, names: Sequence[str] = ("ops", "batcher", "petahour", "senior1", "junior1", "borrower1",
                                                     "borrower2", "liquidator1", "usdcx_admin")):
        """Per-party ACS counts, read through ``/v2/state/active-contracts`` on each party's own node."""
        import pandas as pd

        tpls = {"LoanPosition": T.LOAN_POSITION, "TrancheHolding": T.TRANCHE_HOLDING, "PoolLedger": T.POOL_LEDGER,
                "PoolSnapshot": T.POOL_SNAPSHOT, "UsdcxHolding": T.USDCX_HOLDING, "WarehouseReceipt": T.WAREHOUSE_RECEIPT,
                "PledgedReceipt": T.PLEDGED_RECEIPT, "LabsMember": T.LABS_MEMBER}
        rows = []
        for n in names:
            evs = self.net.acs(self.p(n), list(tpls.values()))
            row = {"party": n, "participant": self.net.host_of[self.p(n)]}
            for short, tid in tpls.items():
                row[short] = sum(1 for e in evs if T.same_template(e.template_id, tid))
            row["borrower1 positions"] = sum(1 for e in evs if T.same_template(e.template_id, T.LOAN_POSITION)
                                             and e.args.get("borrower") == self.p("borrower1"))
            rows.append(row)
        return pd.DataFrame(rows)

    def reassignment_demo(self) -> dict:
        """N43 live: the non-atomic two-step reassignment synchronizer-1 -> synchronizer-2.

        A cash registry stand-in whose admin is on the Labs node is created on synchronizer-1
        (USDCx itself cannot be: its admin's node is GS-only, which is the point of the rule).
        It is unassigned, used while in flight (refused), assigned on the GS, then used there.
        """
        c = self.net.clients[SANDBOX]
        admin = self.net.allocate(f"phl-labs-sync-cash{self.suffix}", SANDBOX)
        rules = self.net.submit("reassign:create", [admin], [CreateCommand(T.USDCX_RULES, {
            "admin": admin, "instrumentId": {"admin": admin, "id": "USDCx-labs-sync"}, "readers": []})],
            synchronizer=self.net.labs_sync).created_cid(T.USDCX_RULES)
        # the USDCx-on-GS rule: a USDCx command pinned to synchronizer-1 is refused (sidebox not there)
        try:
            self.net.submit("reassign:usdcx-on-sync1", [self.p("ops")], [ExerciseCommand(
                T.USDCX_RULES, self.c["usdcx_rules"], "UsdcxRules_RequestPreapproval",
                {"receiver": self.p("ops"), "providers": []})], synchronizer=self.net.labs_sync)
            gs_rule = "accepted (unexpected)"
        except (TransportError, LabsError) as exc:
            gs_rule = getattr(exc, "code", None) or getattr(exc, "error_id", type(exc).__name__)
        t0 = _time.perf_counter()
        un = c._reassignment(admin, {"UnassignCommand": {"value": {
            "contractId": rules, "source": self.net.labs_sync, "target": self.net.gs}}})
        t_un = (_time.perf_counter() - t0) * 1000
        unassigned = un["events"][0].get("JsUnassignedEvent") or {}     # _reassignment returns the reassignment
        rid = unassigned.get("value", unassigned).get("reassignmentId")
        try:                                           # in flight: on neither synchronizer
            self.net.submit("reassign:use-in-flight", [admin], [ExerciseCommand(
                T.USDCX_RULES, rules, "UsdcxRules_RequestPreapproval", {"receiver": admin, "providers": []})])
            in_flight = "accepted (unexpected)"
        except (TransportError, LabsError) as exc:
            in_flight = getattr(exc, "code", None) or type(exc).__name__
        t1 = _time.perf_counter()
        c._reassignment(admin, {"AssignCommand": {"value": {
            "reassignmentId": rid, "source": self.net.labs_sync, "target": self.net.gs}}})
        t_as = (_time.perf_counter() - t1) * 1000
        entry = {e.contract_id: e for e in c.active_contracts([admin], [T.USDCX_RULES])}[rules]
        used = self.net.submit("reassign:use-on-gs", [admin], [ExerciseCommand(
            T.USDCX_RULES, rules, "UsdcxRules_RequestPreapproval", {"receiver": admin, "providers": []})])
        return {"usdcxOnSync1": gs_rule, "inFlight": in_flight, "unassignMs": round(t_un, 1),
                "assignMs": round(t_as, 1), "counter": entry.reassignment_counter,
                "nowOn": "synchronizer-2" if entry.synchronizer_id == self.net.gs else entry.synchronizer_id,
                "usedOn": "synchronizer-2" if used.synchronizer_id == self.net.gs else used.synchronizer_id}

    def traffic_table(self):
        import pandas as pd
        return pd.DataFrame([m.__dict__ for m in self.net.log])

    def batch_table(self):
        import pandas as pd
        return pd.DataFrame([{"step": b.step, "batchSeq": b.seq, "batchTime": b.batch_time, "items": len(b.intents),
                              "filled": sum(o["tag"] == "Filled" for o in b.outcomes), "fields": b.fields,
                              "mismatches": len(b.mismatches)} for b in self.batches])


# --------------------------------------------------------------------------------------------
# S6 steps 1 to 5, live
# --------------------------------------------------------------------------------------------
def run_s6_live(lab: LiveLabs, upto: int = 5) -> Dict[str, Any]:
    """S6 steps 1..``upto`` on the sandbox. Returns the figures the notebook checks.

    1. onboarding (credentials; a denied and a retail party are refused by Daml);
    2. TCPI day 1 = 3.68 (signers 0, 2) and day 2 = 3.65342900 (signers 0, 1);
    3. passport P-1, attestation, the two S6 receipts (1,000 h -> borrower1, 10,000 h -> borrower2);
    4. one deposit batch (treasury 750, senior1 20,000, junior1 2,250, co-invest 750), then the
       curator allocates 23,000;
    5. borrower1 and borrower2 post their receipts and borrow 98% of their limits.
    After every batch every field is compared with ``reference.pool`` at the ledger's batchTime.
    """
    out: Dict[str, Any] = {}
    # 1
    out["screenings"] = lab.onboard_all()
    refused = {}
    for name, kw in (("sanctioned", {"country": "CN"}), ("retail", {"investor_class": "retail"})):
        try:
            lab.onboard(name, **kw)
            refused[name] = "credential"
        except LabsError as exc:
            refused[name] = exc.error_id
    out["refused"] = refused
    if upto < 2:
        return out
    # 2
    out["prints"] = [lab.publish_tcpi("3.68000000", (0, 2)), lab.publish_tcpi(TR.S6_ANSWER, (0, 1))]
    out["pool"] = lab.create_pool(lab.params)
    if upto < 3:
        return out
    # 3
    out["passport"] = lab.register_passport()
    r1 = lab.mint_receipt(1_000, 20 * DAY, owner="borrower1")
    r2 = lab.mint_receipt(10_000, 60 * DAY, owner="borrower2")
    out["receipts"] = (r1, r2)
    out["capacity"] = lab.capacity()
    if upto < 4:
        return out
    # 4
    q = [lab.treasury_fund("750"), lab.deposit_senior("senior1", "20000"), lab.deposit_first_loss("junior1", "2250"),
         lab.treasury_co_invest("750")]
    out["deposit_batch"] = lab.batch("deposits", q)
    out["allocate_batch"] = lab.batch("allocate", [lab.allocate("23000")])
    if upto < 5:
        return out
    # 5
    lab.batch("post p1", [lab.post_collateral("borrower1", [r1], "p1")])
    lim1 = lab.max_borrow("p1")
    b1 = lab.borrow("borrower1", "p1", atoms_to_usd(TR.s6_amount(lim1)))
    lab.batch("borrow p1", [b1])
    lab.batch("post p2", [lab.post_collateral("borrower2", [r2], "p2")])
    lim2 = lab.max_borrow("p2")
    b2 = lab.borrow("borrower2", "p2", atoms_to_usd(TR.s6_amount(lim2)))
    lab.batch("borrow p2", [b2])
    out.update(limit1=lim1, limit2=lim2, fill1=lab.fill(b1["intentId"]), fill2=lab.fill(b2["intentId"]))
    s = lab.ref_state
    out["utilisation"] = Decimal(s.market.tBA) / Decimal(s.market.tSA) if s.market.tSA else Decimal(0)
    return out
