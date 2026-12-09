#!/usr/bin/env python3
"""Generate the Daml trace-parity module ``Test.Traces`` (BUILD_SPEC c.3, tests T-PAR-*).

What it does
------------
1. (default run, ``make traces``) asks the Python reference to record every scenario:
   ``petahour_canton.reference.traces.write_all("tests/vectors")`` writes
   ``tests/vectors/trace_<name>.json`` (deterministic: sorted keys, LF line endings).
2. Turns every ``trace_<name>.json`` into Daml data plus one test script
   ``trace_<name> : Script ()`` in ``daml/test/daml/Test/Traces.daml``. Each script calls
   ``runTrace``, which replays the same steps (TCPI prints, one-item Strict intents,
   multi-item batches) through the Daml pool kernel ``Labs.Pool.Logic.step`` and asserts,
   after EVERY step, field-for-field equality with what the Python reference recorded:
     * every atom of MarketState, VaultState and TreasuryState (b.9.3),
     * every position (borrowShares, collateral, feePaidUpTo),
     * every holder's Senior and current-generation FirstLoss share atoms,
     * the fill (the nine FillOutcome atoms) or the rejection (error id; every meta key
       the Python side reports must be present in Daml with the same value).
3. ``--check`` regenerates nothing on disk: it reports whether Test/Traces.daml is up to
   date with the JSON files (exit 1 if it would change).

Canton/Daml concept
-------------------
The Daml kernel is pure: ``step ctx state position op`` returns the next state or a
``Rejection``. A Daml Script can therefore replay 1,000+ steps without a ledger round trip
per step, which is what makes an atom-exact cross-language check cheap. The ledger layer
(``Labs.Pool.Ledger``) wraps the same ``step``; its own tests live in Test.Batch,
Test.Invariants (ledger section) and Test.Escape.

Run:  python3 scripts/gen_trace_module.py [--no-python] [--check]
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VECTORS_DIR = ROOT / "tests" / "vectors"
DAML_OUT = ROOT / "daml" / "test" / "daml" / "Test" / "Traces.daml"

REQUIRED = (["lend_0%d" % i for i in range(1, 6)] + ["fee_0%d" % i for i in range(1, 7)]
            + ["fly_model_%s" % k for k in ("base", "bear", "bull", "noloss")]
            + ["crash_%d" % k for k in (31, 35, 40, 50, 60)] + ["inv_%d" % i for i in range(8)] + ["s6"])
MIN_TRACES, MIN_STEPS = 28, 1000

# The IntentOp constructors (Labs.Pool.IntentOp), field by field, in declaration order.
# kind: num (Decimal / Numeric 12 / Numeric 18 literal), text, party, cids (always []).
OPS = {
    "OpSeniorDeposit": [("assets", "num")],
    "OpSeniorWithdraw": [("assets", "num"), ("holdingCids", "cids")],
    "OpSeniorRedeem": [("shares", "num"), ("holdingCids", "cids")],
    "OpFirstLossDeposit": [("assets", "num")],
    "OpFirstLossWithdraw": [("assets", "num"), ("holdingCids", "cids")],
    "OpFirstLossRedeem": [("shares", "num"), ("holdingCids", "cids")],
    "OpPostCollateral": [("positionId", "text"), ("receiptCids", "cids")],
    "OpWithdrawCollateral": [("positionId", "text"), ("hours", "num")],
    "OpBorrow": [("positionId", "text"), ("assets", "num"), ("maxFee", "num")],
    "OpRepay": [("positionId", "text"), ("assets", "num")],
    "OpLiquidate": [("borrower", "party"), ("positionId", "text"), ("seizeHours", "num"), ("maxRepay", "num")],
    "OpCuratorAllocate": [("assets", "num")],
    "OpCuratorDeallocate": [("assets", "num")],
    "OpCollectCuratorFees": [("shares", "num")],
    "OpPayLicence": [],
    "OpSettle": [],
    "OpClearWorthless": [],
    "OpTreasuryCoInvest": [("assets", "num")],
    "OpTreasuryFund": [("assets", "num")],
    "OpTreasuryWithdraw": [("assets", "num")],
    "OpTreasuryRedeemFirstLoss": [("shares", "num"), ("holdingCids", "cids")],
    "OpDonate": [("assets", "num")],
}

MARKET = ["tSA", "tSS", "tBA", "tBS", "lastAccrual", "loanSeconds", "badDebtTotal", "marketCash"]
VAULT = ["idle", "seniorSupply", "curatorFeeShares", "firstLossCapital", "highWater", "hurdleIndex",
         "lastSettled", "badDebtBooked", "badDebtCovered", "flSupply", "flGeneration"]
TREASURY = ["cash", "licencePaid"]
FILL = ["assetsIn", "assetsOut", "refund", "sharesMinted", "sharesBurned", "fee", "repaid", "badDebt",
        "seizedHourAtoms"]
POSITION = ["borrowShares", "collateral", "feePaidUpTo"]
ALWAYS_PARTIES = ["anyone", "curator", "petahour", "treasury"]


# ---------------------------------------------------------------------------------- literals
def dq(s: str) -> str:
    """A Daml Text literal."""
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


def num(s) -> str:
    """A Numeric literal (Daml needs a decimal point; integers become `n.0`)."""
    s = str(s)
    if s.startswith("-"):
        return "(negate " + num(s[1:]) + ")"
    return s if "." in s else s + ".0"


def atoms(vals) -> str:
    """Integers as one space-separated Text (parsed by `parseAtoms` at run time)."""
    out = []
    for v in vals:
        t = str(v)
        if not t.lstrip("-").isdigit():
            raise ValueError(f"not an integer atom: {v!r}")
        out.append(t)
    return dq(" ".join(out))


def opt_int(v) -> str:
    return "None" if v is None else f"(Some {v})" if v >= 0 else f"(Some ({v}))"


def meta(m: dict) -> str:
    return "[" + ", ".join(f"({dq(k)}, {dq(v)})" for k, v in sorted(m.items())) + "]"


# ---------------------------------------------------------------------------------- pieces
def op_lit(op: dict) -> str:
    tag = op["tag"]
    if tag not in OPS:
        raise ValueError(f"unknown op tag {tag!r} (housekeeping-only ops are not IntentOps)")
    allowed = {f for f, k in OPS[tag] if k != "cids"} | {"tag"} | ({"receipts"} if tag == "OpPostCollateral" else set())
    extra = set(op) - allowed
    if extra:
        raise ValueError(f"{tag}: unexpected keys {sorted(extra)}")
    fields = []
    for f, kind in OPS[tag]:
        if kind == "cids":
            fields.append(f"{f} = []")
            continue
        v = op.get(f)
        if v is None:
            raise ValueError(f"{tag}: missing {f}")
        fields.append(f"{f} = " + {"num": num, "text": dq, "party": lambda x: f"pt {dq(x)}"}[kind](v))
    return "(" + tag + (" with " + "; ".join(fields) if fields else "") + ")"


def receipts_lit(op: dict) -> str:
    rs = op.get("receipts") or []
    return "[" + ", ".join(
        "(TReceipt with receiptId = {}; owner = {}; hours = {}; expiryOffset = {}; sku = {}; passportId = {})".format(
            dq(r["receiptId"]), dq(r["owner"]), num(r["hours"]), r["expiryOffset"], dq(r["sku"]),
            dq(r.get("passportId", "pp-0001"))) for r in rs) + "]"


def state_lit(s: dict) -> str:
    m, v, tr = s["market"], s["vault"], s["treasury"]
    pool = [m[k] for k in MARKET] + [v[k] for k in VAULT] + [tr[k] for k in TREASURY]
    pos = "[" + ", ".join(f"({dq(pid)}, {atoms([p[k] for k in POSITION])})"
                          for pid, p in sorted(s["positions"].items())) + "]"
    hold = "[" + ", ".join(f"({dq(who)}, {atoms([h['Senior'], h['FirstLoss']])})"
                           for who, h in sorted(s["holdings"].items())) + "]"
    return f"(st {atoms(pool)}\n          {pos}\n          {hold})"


def fill_text(f: dict) -> str:
    return atoms([f[k] for k in FILL])


def result_lit(exp: dict, batch: bool) -> str:
    if not exp["ok"]:
        return f"(err {dq(exp['error'])} {meta(exp.get('meta') or {})})"
    if batch:
        outs = []
        for o in exp["outcomes"]:
            if o["filled"]:
                outs.append(f"filled {dq(o['ref'])} {fill_text(o['fill'])}")
            else:
                outs.append(f"rejected {dq(o['ref'])} {dq(o['error'])} {meta(o.get('meta') or {})}")
        return "(okBatch [" + "\n            , ".join(outs) + "]\n        " + state_lit(exp["state"]) + ")"
    return f"(ok {fill_text(exp['fill'])}\n        {state_lit(exp['state'])})"


def step_lit(st: dict) -> str:
    t, kind, exp = st["t"], st["kind"], st["expect"]
    if kind == "publish":
        em = 'True' if st['emergency'] else 'False'
        if not exp["ok"]:
            return f"publishFails {t} {num(st['answer'])} {em} {dq(exp['error'])} {meta(exp.get('meta') or {})}"
        return f"publish {t} {num(st['answer'])} {em}"
    if kind == "intent":
        return (f"intent {t} {dq(st['requester'])} {op_lit(st['op'])} {receipts_lit(st['op'])}\n"
                f"      {result_lit(exp, False)}")
    if kind == "batch":
        items = []
        for it in st["items"]:
            items.append(f"bitem {dq(it['intentId'])} {dq(it['requester'])} {opt_int(it['requestedAt'])} "
                         f"{opt_int(it['deadline'])} {op_lit(it['op'])} {receipts_lit(it['op'])}")
        return (f"batch {t} {st['mode']}\n      [ " + "\n      , ".join(items) + "\n      ]\n"
                f"      {result_lit(exp, True)}")
    raise ValueError(f"unsupported step kind {kind!r}")


def params_lit(p: dict) -> str:
    if p["minFirstLossBps"] is None:
        mfl = "None"
    else:
        mfl = f"(Some {p['minFirstLossBps']})"
    dates = "[" + ", ".join(f"dayTime {d}" for d in p["paymentDates"]) + "]"
    return ("PoolParams with\n"
            f"        sku = {dq(p['sku'])}; mode = {p['mode']}; maturity = atT {p['maturityOffset']}\n"
            f"        lltvWad = {num(p['lltvWad'])}; aprWad = {num(p['aprWad'])}; incentiveWad = {num(p['incentiveWad'])}\n"
            f"        originationFeeBps = {p['originationFeeBps']}; curatorFeeBps = {p['curatorFeeBps']}\n"
            f"        seniorYieldBps = {p['seniorYieldBps']}; licenceBps = {p['licenceBps']}\n"
            f"        flNoticeSeconds = {p['flNoticeSeconds']}; minFirstLossBps = {mfl}; paymentDates = {dates}")


def cfg_lit(p: dict) -> str:
    return (f"TCfg with haircutBps = {p['haircutBps']}; maxStalenessSeconds = {p['maxStalenessSeconds']}; "
            f"maxDeviationBps = {p['maxDeviationBps']}; maxItems = {p['maxItems']}; "
            f"maxPerRequester = {p['maxPerRequester']}")


def ident(name: str) -> str:
    if not name.replace("_", "").isalnum() or not name[0].isalpha():
        raise ValueError(f"trace name {name!r} is not a Daml identifier fragment")
    return name


def parties_of(tr: dict) -> set:
    names = set(ALWAYS_PARTIES) | set(tr["setup"].get("ineligible", []))
    names |= {r["owner"] for r in tr["setup"]["receipts"]}

    def from_op(op):
        if op and op.get("borrower"):
            names.add(op["borrower"])
        for r in (op or {}).get("receipts", []):
            names.add(r["owner"])

    for st in tr["steps"]:
        if "requester" in st:
            names.add(st["requester"])
        from_op(st.get("op"))
        for it in st.get("items", []):
            names.add(it["requester"])
            from_op(it["op"])
        s = st["expect"].get("state")
        if s:
            names |= set(s["holdings"])
    return names


def trace_block(tr: dict) -> str:
    name = ident(tr["name"])
    p = tr["params"]
    if tr["mode"] != p["mode"]:
        raise ValueError(f"{name}: mode {tr['mode']} differs from params.mode {p['mode']}")
    answer = tr["setup"]["answer"]
    steps = "\n  , ".join(step_lit(s) for s in tr["steps"])
    return f"""
-- ---------------------------------------------------------------------------------------
-- trace_{name}: {len(tr['steps'])} steps (tests/vectors/trace_{name}.json)
-- ---------------------------------------------------------------------------------------

spec_{name} : TraceSpec
spec_{name} = TraceSpec with
    name = {dq(name)}
    params = {params_lit(p)}
    cfg = {cfg_lit(p)}
    answer = {"None" if answer is None else "Some " + num(answer)}
    ineligible = [{", ".join(dq(x) for x in tr['setup'].get('ineligible', []))}]
    steps = steps_{name}

steps_{name} : (Text -> Party) -> [TStep]
steps_{name} {"pt" if 'pt "' in steps else "_"} =
  [ {steps}
  ]

-- | T-PAR-{name}
trace_{name} : Script ()
trace_{name} = runTrace spec_{name}
"""


# ---------------------------------------------------------------------------------- module
HEADER = '''-- GENERATED by scripts/gen_trace_module.py from tests/vectors/trace_*.json -- DO NOT EDIT.
-- Regenerate with `make traces` (Python reference -> JSON -> this module).
--
-- | T-PAR (BUILD_SPEC c.3): cross-language trace parity between the Python reference
-- (`petahour_canton.reference`, itself an exact port of the Solidity contracts) and the
-- Daml pool kernel (`Labs.Pool.Logic`).
--
-- Each trace is a scenario the Python reference recorded step by step: TCPI prints, intents
-- (a one-item Strict batch at `start + t`) and multi-item batches (b.9.10 order, quotas,
-- Strict/Lenient). `runTrace` replays the same steps through the Daml kernel and, after
-- EVERY step, asserts field-for-field equality with the recorded result:
--   * every atom of MarketState, VaultState and TreasuryState (times as offsets from start);
--   * every loan position (borrowShares, collateral, feePaidUpTo);
--   * every holder's Senior and current-generation FirstLoss share atoms;
--   * the fill (the nine FillOutcome atoms) or the rejection: the same error id, and every
--     meta key the Python side reports present in Daml with the same value (Daml may add
--     keys; party ids are compared by their World name).
-- Tolerance: none. c.1 rule 1 ("atom-exact by default").
--
-- Canton/Daml concept: the kernel is a pure function (`step ctx state position op`), the
-- same one `PoolLedger_ApplyBatch` folds over a batch on the ledger. Replaying it in a Daml
-- Script needs no ledger round trip per step; only the parties are allocated (on the IDE
-- ledger) because the kernel's roles and holdings are keyed by `Party`.
--
-- What is NOT exercised here (and where it is): contract creation and authorisation, the
-- cash allocations, receipts as contracts and the batch's own ordering checks on ledger
-- (Test.Batch, Test.Receipts, Test.Invariants ledger section, Test.Escape).
module Test.Traces where

import Daml.Script
import DA.Action (foldlA, unless, when)
import DA.List (dedup)
import DA.Optional (fromOptional, fromSomeNote)
import qualified DA.Text as T
import DA.Time (addRelTime, seconds)

import Labs.Errors (Rejection(..), labsId)
import Labs.Math (Atom, floorDiv, intToAtom)
import Labs.Oracle (Quote(..))
import Labs.Pool.Config (PoolParams(..))
import Labs.Pool.IntentOp (IntentOp(..), opClass, opPositionId, toPureOp)
import Labs.Pool.Logic
import Labs.Pool.State
import Labs.Receipts (PledgedLot(..))
import Labs.Time (fromSeconds, microsOf, toSeconds)
import Labs.Types
import Labs.Units (answerToAtoms, atomsToUsd)
import Petahour.Oracle (deviationBps)
import Test.Setup (start)

-- =======================================================================================
-- Trace vocabulary (the JSON of c.3, typed)
-- =======================================================================================

-- | A receipt the trace mints before the run and a posting step offers as collateral.
-- On the ledger it is a `WarehouseReceipt` contract; here it is the lot it becomes.
data TReceipt = TReceipt with
    receiptId : Text
    owner : Text
    hours : Numeric 18
    expiryOffset : Int
    sku : Text
    passportId : Text
  deriving (Eq, Show)

-- | One batch item: the requester's World name, the intent id and times (offsets from
-- `start`), the `IntentOp` exactly as a user would sign it (contract-id lists empty: the
-- runner lists the requester's holdings itself, as the batcher would) and its receipts.
data TItem = TItem with
    requester : Text
    intentId : Text
    requestedAt : Optional Int
    deadline : Optional Int
    op : IntentOp
    receipts : [TReceipt]
  deriving (Eq, Show)

-- | One expected batch outcome (atoms as space-separated integers, `fillNames` order).
data TOutcome
  = TFilled with ref : Text; fill : Text
  | TRejected with ref : Text; errorId : Text; meta : [(Text, Text)]
  deriving (Eq, Show)

-- | The expected pool after a step: `pool` holds the 21 atoms of `poolNames`;
-- positions and holdings are keyed by position id and World name.
data TState = TState with
    pool : Text
    positions : [(Text, Text)]
    holdings : [(Text, Text)]
  deriving (Eq, Show)

-- | What the Python reference observed for a step.
data TResult
  = TOk with fill : Optional Text; outcomes : [TOutcome]; state : TState
  | TErr with errorId : Text; meta : [(Text, Text)]
  deriving (Eq, Show)

-- | A step. A print may be expected to fail (error id and meta), e.g. DeviationTooLarge.
data TStep
  = TPublish with t : Int; answer : Numeric 8; emergency : Bool; failure : Optional (Text, [(Text, Text)])
  | TIntent with t : Int; item : TItem; result : TResult
  | TBatch with t : Int; mode : BatchMode; items : [TItem]; result : TResult
  deriving (Eq, Show)

-- | Oracle and batch settings of the trace's `PoolConfigData` that the kernel's
-- `PoolParams` does not carry (they live in `OracleConfig` and the batch checks).
data TCfg = TCfg with
    haircutBps : Int
    maxStalenessSeconds : Int
    maxDeviationBps : Int
    maxItems : Int
    maxPerRequester : Int
  deriving (Eq, Show)

-- | A whole trace. `steps` takes the party lookup so that `OpLiquidate.borrower` can be
-- a real `Party`.
data TraceSpec = TraceSpec with
    name : Text
    params : PoolParams
    cfg : TCfg
    answer : Optional (Numeric 8)
    ineligible : [Text]
    steps : (Text -> Party) -> [TStep]

-- Small constructors that keep the generated data readable.
publish : Int -> Numeric 8 -> Bool -> TStep
publish t answer emergency = TPublish with t; answer; emergency; failure = None

publishFails : Int -> Numeric 8 -> Bool -> Text -> [(Text, Text)] -> TStep
publishFails t answer emergency errorId meta = TPublish with t; answer; emergency; failure = Some (errorId, meta)

intent : Int -> Text -> IntentOp -> [TReceipt] -> TResult -> TStep
intent t requester op receipts result =
  TIntent with t; item = TItem with requester; intentId = ""; requestedAt = None; deadline = None; op; receipts
               result

batch : Int -> BatchMode -> [TItem] -> TResult -> TStep
batch t mode items result = TBatch with t; mode; items; result

bitem : Text -> Text -> Optional Int -> Optional Int -> IntentOp -> [TReceipt] -> TItem
bitem intentId requester requestedAt deadline op receipts = TItem with ..

ok : Text -> TState -> TResult
ok fill state = TOk with fill = Some fill; outcomes = []; state

okBatch : [TOutcome] -> TState -> TResult
okBatch outcomes state = TOk with fill = None; outcomes; state

err : Text -> [(Text, Text)] -> TResult
err errorId meta = TErr with errorId; meta

filled : Text -> Text -> TOutcome
filled ref fill = TFilled with ref; fill

rejected : Text -> Text -> [(Text, Text)] -> TOutcome
rejected ref errorId meta = TRejected with ref; errorId; meta

st : Text -> [(Text, Text)] -> [(Text, Text)] -> TState
st pool positions holdings = TState with pool; positions; holdings

-- | `start + n` seconds.
atT : Int -> Time
atT n = addRelTime start (seconds n)

-- | Midnight of day `d` since the epoch (Hardened H3 payment dates are day numbers).
dayTime : Int -> Time
dayTime d = fromSeconds (d * 86400)

-- | Seconds after `start`.
offsetOf : Time -> Int
offsetOf t = toSeconds t - toSeconds start

-- =======================================================================================
-- The replay machine
-- =======================================================================================

-- | The pool as the trace sees it: kernel state, positions by id, tranche balances (what
-- the `TrancheHolding` contracts would hold) and the latest TCPI print.
data TSim = TSim with
    now : Time
    state : PoolState
    positions : [(Text, PositionState)]
    senior : [(Party, Atom)]
    firstLoss : [((Party, Int), Atom)]
    lastPrint : Optional (Numeric 8, Time, Bool)

data TEnv = TEnv with
    spec : TraceSpec
    party : Text -> Party
    names : [(Party, Text)]
    partyTexts : [(Text, Text)]          -- ^ partyToText p -> World name (for meta)
    curator : Party
    treasury : Party

-- | One item outcome of a replayed batch.
data TOut = TOut with
    ref : Text
    res : Either Rejection FillPlan

lookupOr : Eq k => v -> k -> [(k, v)] -> v
lookupOr d k kvs = fromOptional d (lookup k kvs)

setKey : Eq k => k -> v -> [(k, v)] -> [(k, v)]
setKey k v kvs = (k, v) :: filter (\\(k', _) -> k' /= k) kvs

addKey : Eq k => k -> Atom -> [(k, Atom)] -> [(k, Atom)]
addKey k x kvs = setKey k (lookupOr 0.0 k kvs + x) kvs

-- | The quote at the sim's clock (`Labs.Oracle.quotePure` + `mkQuote` with the trace's
-- haircut and staleness; the Python twin is `reference.oracle.quote`).
quoteAt : TCfg -> TSim -> Either Rejection Quote
quoteAt cfg sim = case sim.lastPrint of
  None -> Left (Rejection (labsId "BadPrice") [("reason", "noPrint")])
  Some (answer, asOf, emergency)
    | answer <= 0.0 -> Left (Rejection (labsId "BadPrice") [("answer", show answer)])
    | otherwise ->
        let age = toSeconds sim.now - toSeconds asOf
        in if age > cfg.maxStalenessSeconds
             then Left (Rejection (labsId "StalePrice")
                          [("age", show age), ("maxStaleness", show cfg.maxStalenessSeconds)])
             else
               let a = answerToAtoms answer
                   b = intToAtom cfg.haircutBps
               in Right Quote with
                    answer; asOf; roundId = 1; emergency
                    pricePerHour = atomsToUsd (floorDiv (a * b) 1000000.0)
                    price36 = a * b * 1000000000000.0

-- | A TCPI print stamped `asOf = now`, with the `TcpiFeed_Publish` checks a print at the
-- sim's clock can fail (Python `TcpiFeed.publish`; the day always advances by one and the
-- signatures are valid, so checks 2, 4, 5 and 7 cannot fire here):
--   1 answer <= 0 -> NonPositive; 3 asOf <= latest.asOf -> AsOfNotIncreasing;
--   6 not emergency and the move > maxDeviationBps -> DeviationTooLarge (meta bps).
publishPrint : TCfg -> TSim -> Numeric 8 -> Bool -> Either Rejection TSim
publishPrint cfg sim answer emergency = do
  when (answer <= 0.0) $ Left (Rejection (labsId "NonPositive") [("answer", show answer)])
  case sim.lastPrint of
    Some (_, asOf, _) | sim.now <= asOf ->
      Left (Rejection (labsId "AsOfNotIncreasing") [("last", show (toSeconds asOf)), ("got", show (toSeconds sim.now))])
    _ -> pure ()
  case sim.lastPrint of
    Some (prev, _, _) | not emergency ->
      let bps = deviationBps prev answer
      in when (bps > cfg.maxDeviationBps) $ Left (Rejection (labsId "DeviationTooLarge") [("bps", show bps)])
    _ -> pure ()
  pure sim with lastPrint = Some (answer, sim.now, emergency)

-- | The holdings a batcher lists for an exit: all of the requester's senior shares, or
-- all of its first-loss shares of the CURRENT generation.
listedHoldings : TSim -> Party -> IntentOp -> [HoldingIn]
listedHoldings sim who op =
  let g = sim.state.vault.flGeneration
      sb = lookupOr 0.0 who sim.senior
      fb = lookupOr 0.0 (who, g) sim.firstLoss
      sen = [ HoldingIn who Senior 0 sb | sb > 0.0 ]
      fl = [ HoldingIn who FirstLoss g fb | fb > 0.0 ]
  in case op of
       OpSeniorWithdraw {} -> sen
       OpSeniorRedeem {} -> sen
       OpFirstLossWithdraw {} -> fl
       OpFirstLossRedeem {} -> fl
       OpTreasuryRedeemFirstLoss {} -> fl
       _ -> []

-- | A receipt as the pledged lot it becomes (demo provenance; the pool's curator stands
-- in for custodian and compliance, which the kernel does not read).
receiptIn : TEnv -> TReceipt -> ReceiptIn
receiptIn env r = ReceiptIn with
  owner = env.party r.owner
  lot = PledgedLot with
    receiptId = r.receiptId
    passportId = r.passportId
    sku = r.sku
    hours = r.hours
    expiry = atT r.expiryOffset
    bailmentHash = "demo-bailment"
    custodian = env.curator
    compliance = env.curator

-- | Run one item through the kernel (`Labs.Pool.Logic.step`) and apply its plan to the
-- positions and tranche balances, as `PoolIntent_Fill` does on the ledger.
stepItem : TEnv -> TSim -> TItem -> Either Rejection (TSim, FillPlan)
stepItem env sim it = do
  let who = env.party it.requester
      ctx = StepCtx with
        params = env.spec.params
        now = sim.now
        requester = Some who
        requesterEligible = it.requester `notElem` env.spec.ineligible
        requestedAt = optional sim.now atT it.requestedAt
        quote = quoteAt env.spec.cfg sim
        curator = env.curator
        treasury = env.treasury
      pk = opPositionId it.op
      pos0 = case pk of
        Some k -> lookupOr emptyPosition k sim.positions
        None -> emptyPosition
      pop = toPureOp it.op (listedHoldings sim who it.op) (map (receiptIn env) it.receipts)
      gen0 = sim.state.vault.flGeneration
  (s1, pos1, plan) <- step ctx sim.state pos0 pop
  let senior1 = case pop of
        PSeniorDeposit {} -> addKey who plan.sharesMinted sim.senior
        PSeniorWithdraw {} -> setKey who plan.shareChange sim.senior
        PSeniorRedeem {} -> setKey who plan.shareChange sim.senior
        _ -> sim.senior
      fl1 = case pop of
        PFirstLossDeposit {} -> addKey (who, plan.mintGeneration) plan.sharesMinted sim.firstLoss
        PTreasuryCoInvest {} -> addKey (who, plan.mintGeneration) plan.sharesMinted sim.firstLoss
        PFirstLossWithdraw {} -> setKey (who, gen0) plan.shareChange sim.firstLoss
        PFirstLossRedeem {} -> setKey (who, gen0) plan.shareChange sim.firstLoss
        PTreasuryRedeemFirstLoss {} -> setKey (who, gen0) plan.shareChange sim.firstLoss
        _ -> sim.firstLoss
      positions1 = case pk of
        Some k -> setKey k pos1 sim.positions
        None -> sim.positions
      sim' = sim with state = s1; positions = positions1; senior = senior1; firstLoss = fl1
  pure (sim', plan)

-- | The b.9.10 order key: class, then requestedAt (FIFO), then intent id.
orderKey : TSim -> TItem -> (Int, Int, Text)
orderKey sim it = (fromEnum (opClass it.op), fromOptional (offsetOf sim.now) it.requestedAt, it.intentId)

-- | `PoolLedger_ApplyBatch` on pure state (Python `apply_batch`): size and order checks,
-- then a fold of `stepItem` with the per-requester quota and deadlines. A hard rejection
-- (or any rejection in Strict mode) fails the whole batch; nothing changes.
runBatch : TEnv -> TSim -> BatchMode -> [TItem] -> Either Rejection (TSim, [TOut])
runBatch env sim mode items = do
  let cfg = env.spec.cfg
      n = length items
      keys = map (orderKey sim) items
      disorder = [ i | (i, k0, k1) <- zip3 [1 .. n] keys (drop 1 keys), k1 < k0 ]
  when (n > cfg.maxItems) $
    Left (Rejection (labsId "BatchTooLarge") [("items", show n), ("max", show cfg.maxItems)])
  case disorder of
    i :: _ -> Left (Rejection (labsId "BatchOrderViolation") [("index", show i)])
    [] -> pure ()
  let go (s, outs, counts) it = do
        let c = lookupOr 0 it.requester counts + 1
            counts' = setKey it.requester c counts
            expired = case it.deadline of
              Some d -> atT d < s.now
              None -> False
            -- ids and meta as Labs.Pool.Ledger.runIntent (times in microseconds)
            r | c > cfg.maxPerRequester =
                  Left (Rejection (labsId "IntentQuotaExceeded")
                          [("requester", partyToText (env.party it.requester)), ("max", show cfg.maxPerRequester)])
              | expired =
                  Left (Rejection (labsId "IntentExpired")
                          [ ("deadline", show (microsOf (atT (fromOptional 0 it.deadline))))
                          , ("batchTime", show (microsOf s.now)) ])
              | otherwise = stepItem env s it
        case r of
          Right (s', plan) -> Right (s', TOut it.intentId (Right plan) :: outs, counts')
          Left rej
            | isHardRejection rej || mode == Strict -> Left rej
            | otherwise -> Right (s, TOut it.intentId (Left rej) :: outs, counts')
  (simN, outsRev, _) <- foldlA go (sim, [], []) items
  pure (simN, reverse outsRev)

-- =======================================================================================
-- Comparison
-- =======================================================================================

poolNames : [Text]
poolNames =
  map ("market." <>) ["tSA", "tSS", "tBA", "tBS", "lastAccrual", "loanSeconds", "badDebtTotal", "marketCash"]
  ++ map ("vault." <>) [ "idle", "seniorSupply", "curatorFeeShares", "firstLossCapital", "highWater"
                       , "hurdleIndex", "lastSettled", "badDebtBooked", "badDebtCovered", "flSupply"
                       , "flGeneration" ]
  ++ map ("treasury." <>) ["cash", "licencePaid"]

fillNames : [Text]
fillNames = [ "assetsIn", "assetsOut", "refund", "sharesMinted", "sharesBurned", "fee", "repaid"
            , "badDebt", "seizedHourAtoms" ]

positionNames : [Text]
positionNames = ["borrowShares", "collateral", "feePaidUpTo"]

poolAtoms : TSim -> [Atom]
poolAtoms sim =
  let m = sim.state.market
      v = sim.state.vault
      tr = sim.state.treasury
  in [ m.tSA, m.tSS, m.tBA, m.tBS, intToAtom (offsetOf m.lastAccrual), m.loanSeconds, m.badDebtTotal
     , m.marketCash
     , v.idle, v.seniorSupply, v.curatorFeeShares, v.firstLossCapital, v.highWater, v.hurdleIndex
     , intToAtom (offsetOf v.lastSettled), v.badDebtBooked, v.badDebtCovered, v.flSupply
     , intToAtom v.flGeneration
     , tr.cash, tr.licencePaid ]

fillAtoms : FillPlan -> [Atom]
fillAtoms p = [ p.assetsIn, p.assetsOut, p.refund, p.sharesMinted, p.sharesBurned, p.fee, p.repaid
              , p.badDebt, p.seizedHourAtoms ]

parseAtom : Text -> Atom
parseAtom t = fromSomeNote ("Test.Traces: not an atom: " <> t) (T.parseNumeric t)

parseAtoms : Text -> [Atom]
parseAtoms = map parseAtom . T.words

-- | Named differences between expected (Python) and actual (Daml) atoms.
diffAtoms : Text -> [Text] -> [Atom] -> [Atom] -> [Text]
diffAtoms prefix names want got
  | length want /= length names || length got /= length names =
      [prefix <> ": expected " <> show (length names) <> " atoms, got " <> show (length want) <> "/" <> show (length got)]
  | otherwise =
      [ prefix <> n <> ": Daml " <> atomText g <> " /= Python " <> atomText w
      | (n, w, g) <- zip3 names want got, w /= g ]

stateDiff : TEnv -> TSim -> TState -> [Text]
stateDiff env sim x =
  let g = sim.state.vault.flGeneration
      wantIds = map fst x.positions
      gotIds = map fst sim.positions
      posKeys = [ "position " <> k <> ": missing in Daml" | k <- wantIds, k `notElem` gotIds ]
             ++ [ "position " <> k <> ": only in Daml" | k <- gotIds, k `notElem` wantIds ]
      posFields = concatMap (\\(k, w) -> case lookup k sim.positions of
                      Some p -> diffAtoms ("position " <> k <> ".") positionNames (parseAtoms w)
                                  [p.borrowShares, p.collateral, p.feePaidUpTo]
                      None -> []) x.positions
      held n = let p = env.party n in [lookupOr 0.0 p sim.senior, lookupOr 0.0 (p, g) sim.firstLoss]
      nonzero = [ n | (_, n) <- env.names, any (/= 0.0) (held n) ]
      holders = dedup (map fst x.holdings ++ nonzero)
      holdFields = concatMap (\\n ->
                      diffAtoms ("holdings " <> n <> ".") ["Senior", "FirstLoss"]
                        (optional [0.0, 0.0] parseAtoms (lookup n x.holdings)) (held n)) holders
  in diffAtoms "" poolNames (parseAtoms x.pool) (poolAtoms sim) ++ posKeys ++ posFields ++ holdFields

-- | Every Python meta key must be in the Daml meta with the same value (party ids are
-- shown by their World name).
metaDiff : TEnv -> Text -> [(Text, Text)] -> [(Text, Text)] -> [Text]
metaDiff env prefix want got =
  let norm v = fromOptional v (lookup v env.partyTexts)
  in concatMap (\\(k, w) -> case lookup k got of
       None -> [prefix <> "meta." <> k <> ": missing in Daml (Python " <> w <> ")"]
       Some v | norm v == w -> []
              | otherwise -> [prefix <> "meta." <> k <> ": Daml " <> norm v <> " /= Python " <> w]) want

outcomeDiff : TEnv -> TOutcome -> TOut -> [Text]
outcomeDiff env want got =
  let here = "outcome " <> got.ref <> ": "
  in case (want, got.res) of
       (TFilled {ref, fill}, Right plan) ->
         [ here <> "ref Daml " <> got.ref <> " /= Python " <> ref | ref /= got.ref ]
         ++ diffAtoms (here <> "fill.") fillNames (parseAtoms fill) (fillAtoms plan)
       (TRejected {ref, errorId, meta}, Left rej) ->
         [ here <> "ref Daml " <> got.ref <> " /= Python " <> ref | ref /= got.ref ]
         ++ [ here <> "error Daml " <> rej.errorId <> " /= Python " <> errorId | rej.errorId /= errorId ]
         ++ metaDiff env here meta rej.meta
       (TFilled {}, Left rej) -> [here <> "Daml rejected (" <> rej.errorId <> " " <> show rej.meta <> "), Python filled"]
       (TRejected {errorId}, Right _) -> [here <> "Daml filled, Python rejected (" <> errorId <> ")"]

-- | Compare one replayed step with the recorded result. `Left` carries every difference
-- (pure, so that the tamper self-tests below can check that a divergence IS reported).
verify : TEnv -> Text -> TSim -> Either Rejection (TSim, [TOut]) -> TResult -> Either Text TSim
verify env here sim got want = case (got, want) of
  (Left rej, TErr {errorId, meta}) -> do
    failOn here ([ "error: Daml " <> rej.errorId <> " /= Python " <> errorId | rej.errorId /= errorId ]
                 ++ metaDiff env "" meta rej.meta)
    pure sim
  (Left rej, TOk {}) ->
    Left ("T-PAR " <> here <> ": Daml rejected (" <> rej.errorId <> " " <> show rej.meta <> "), Python filled")
  (Right _, TErr {errorId}) ->
    Left ("T-PAR " <> here <> ": Daml filled, Python rejected (" <> errorId <> ")")
  (Right (sim', outs), TOk {fill, outcomes, state}) -> do
    let fd = case fill of
          Some f -> case outs of
            [TOut _ (Right plan)] -> diffAtoms "fill." fillNames (parseAtoms f) (fillAtoms plan)
            _ -> ["fill: expected one filled item"]
          None
            | length outcomes /= length outs ->
                ["outcomes: Daml " <> show (length outs) <> " /= Python " <> show (length outcomes)]
            | otherwise -> concat (zipWith (outcomeDiff env) outcomes outs)
    failOn here (fd ++ stateDiff env sim' state)
    pure sim'

failOn : Text -> [Text] -> Either Text ()
failOn here diffs
  | null diffs = Right ()
  | otherwise = Left ("T-PAR " <> here <> ": " <> show (length diffs) <> " difference(s): " <> T.intercalate "; " diffs)

stepTime : TStep -> Int
stepTime s = case s of
  TPublish {t} -> t
  TIntent {t} -> t
  TBatch {t} -> t

-- | Replay step `i`: move the clock (never backwards), then publish, run a one-item
-- Strict batch (an intent) or a batch, and compare.
runStep : TEnv -> TSim -> (Int, TStep) -> Either Text TSim
runStep env sim0 (i, s) = do
  let target = atT (stepTime s)
      sim = if target > sim0.now then sim0 with now = target else sim0
      here = env.spec.name <> " step " <> show i
  case s of
    TPublish {answer, emergency, failure} -> case (publishPrint env.spec.cfg sim answer emergency, failure) of
      (Right sim', None) -> pure sim'
      (Left rej, Some (errorId, meta)) -> do
        failOn here ([ "error: Daml " <> rej.errorId <> " /= Python " <> errorId | rej.errorId /= errorId ]
                     ++ metaDiff env "" meta rej.meta)
        pure sim
      (Left rej, None) ->
        Left ("T-PAR " <> here <> ": Daml refused the print (" <> rej.errorId <> " " <> show rej.meta <> "), Python accepted it")
      (Right _, Some (errorId, _)) ->
        Left ("T-PAR " <> here <> ": Daml accepted the print, Python refused it (" <> errorId <> ")")
    TIntent {item, result} -> do
      let it = item with intentId = "x" <> show i
      verify env here sim (runBatch env sim Strict [it]) result
    TBatch {mode, items, result} -> verify env here sim (runBatch env sim mode items) result

-- | Allocate the trace's parties (unique hints per trace: the IDE ledger may be shared by
-- several scripts) and build the replay environment.
traceEnv : TraceSpec -> Script TEnv
traceEnv spec = do
  parties <- forA traceParties \\n -> do
    p <- allocateParty (T.replace "_" "-" (n <> "-" <> spec.name))
    pure (n, p)
  let party n = fromSomeNote ("Test.Traces: unknown party " <> n) (lookup n parties)
  pure TEnv with
    spec
    party
    names = map (\\(n, p) -> (p, n)) parties
    partyTexts = map (\\(n, p) -> (partyToText p, n)) parties
    curator = party "curator"
    treasury = party "treasury"

-- | Replay every step of the environment's trace (pure). `Right n` = n steps replayed
-- with field-for-field equality; `Left` = the first diverging step and its differences.
replay : TEnv -> Either Text Int
replay env = do
  let sim0 = TSim with
        now = start
        state = newPoolState start
        positions = []
        senior = []
        firstLoss = []
        lastPrint = fmap (\\a -> (a, start, False)) env.spec.answer
      steps = env.spec.steps env.party
  _ <- foldlA (runStep env) sim0 (zip [0 .. length steps - 1] steps)
  pure (length steps)

-- | Replay a whole trace (T-PAR-<name>); abort on the first divergence.
runTrace : TraceSpec -> Script ()
runTrace spec = do
  env <- traceEnv spec
  case replay env of
    Left msg -> abort msg
    Right n -> debug (spec.name <> ": " <> show n <> " steps replayed, field-for-field equal")

-- =======================================================================================
-- Self-tests: a one-atom tamper of the Python expectations must be reported
-- =======================================================================================

-- | Rewrite step `i` of a trace's expectations.
tamperStep : Int -> (TStep -> TStep) -> TraceSpec -> TraceSpec
tamperStep i f spec = spec with
  steps = \\pt -> let xs = spec.steps pt
                 in zipWith (\\j s -> if j == i then f s else s) [0 .. length xs - 1] xs

-- | Add one atom to the first number of an atom text.
bumpFirst : Text -> Text
bumpFirst t = case T.words t of
  w :: ws -> T.intercalate " " (atomText (parseAtom w + 1.0) :: ws)
  [] -> t

-- | The replay must FAIL and its report must mention `needle`.
expectDivergence : Text -> Text -> TraceSpec -> Script ()
expectDivergence label needle spec = do
  env <- traceEnv spec
  case replay env of
    Right _ -> abort (label <> ": a tampered trace replayed without a difference")
    Left msg -> unless (needle `T.isInfixOf` msg) $
      abort (label <> ": divergence reported, but not about " <> needle <> ": " <> msg)
'''


def generate(traces: list) -> str:
    names = sorted(t["name"] for t in traces)
    parties = sorted(set().union(*(parties_of(t) for t in traces)))
    total = sum(len(t["steps"]) for t in traces)
    cat = ",\n    ".join(f"({dq(t['name'])}, {len(t['steps'])})" for t in sorted(traces, key=lambda x: x["name"]))
    out = [HEADER, f"""
-- | Every World name a trace uses (allocated per trace with a unique hint).
traceParties : [Text]
traceParties = [{", ".join(dq(p) for p in parties)}]

-- | (trace, steps) for every generated trace: {len(traces)} traces, {total} steps.
traceCatalogue : [(Text, Int)]
traceCatalogue =
  [ {cat}
  ]

-- | T-PAR-00: the catalogue meets c.3 (>= {MIN_TRACES} traces, >= {MIN_STEPS} steps, the required names).
t_par_00_catalogue : Script ()
t_par_00_catalogue = do
  let required = [{", ".join(dq(r) for r in REQUIRED)}]
      steps = sum (map snd traceCatalogue)
      missing = filter (`notElem` map fst traceCatalogue) required
  unless (length traceCatalogue >= {MIN_TRACES}) $ abort ("too few traces: " <> show (length traceCatalogue))
  unless (steps >= {MIN_STEPS}) $ abort ("too few steps: " <> show steps)
  unless (null missing) $ abort ("missing traces: " <> show missing)
  debug ("T-PAR: " <> show (length traceCatalogue) <> " traces, " <> show steps <> " steps")

-- | T-PAR-01: one atom of an expected STATE changed (market.tSA after lend_01's first step).
t_par_01_tamperedStateIsDetected : Script ()
t_par_01_tamperedStateIsDetected =
  expectDivergence "T-PAR-01" "market.tSA" $ tamperStep 2 (\\s -> case s of
    TIntent {{t, item, result = TOk {{fill, outcomes, state}}}} ->
      TIntent with t; item; result = TOk with fill; outcomes; state = state with pool = bumpFirst state.pool
    _ -> s) spec_lend_01

-- | T-PAR-02: one atom of an expected FILL changed (lend_01's first deposit).
t_par_02_tamperedFillIsDetected : Script ()
t_par_02_tamperedFillIsDetected =
  expectDivergence "T-PAR-02" "fill.assetsIn" $ tamperStep 0 (\\s -> case s of
    TIntent {{t, item, result = TOk {{fill, outcomes, state}}}} ->
      TIntent with t; item; result = TOk with fill = fmap bumpFirst fill; outcomes; state
    _ -> s) spec_lend_01

-- | T-PAR-03: an expected REJECTION changed (lend_01 step 4 is InsufficientCollateral).
t_par_03_tamperedErrorIsDetected : Script ()
t_par_03_tamperedErrorIsDetected =
  expectDivergence "T-PAR-03" "InsufficientCollateral" $ tamperStep 4 (\\s -> case s of
    TIntent {{t, item, result = TErr {{meta}}}} ->
      TIntent with t; item; result = TErr with errorId = "labs/InsufficientLiquidity"; meta
    _ -> s) spec_lend_01
"""]
    for t in sorted(traces, key=lambda x: x["name"]):
        out.append(trace_block(t))
    text = "".join(out)
    return text.rstrip("\n") + "\n"


def load_traces() -> list:
    files = sorted(glob.glob(str(VECTORS_DIR / "trace_*.json")))
    if not files:
        raise SystemExit("no tests/vectors/trace_*.json (run without --no-python, or `make traces`)")
    traces = []
    for f in files:
        with open(f, encoding="utf-8") as fh:
            tr = json.load(fh)
        if f"trace_{tr['name']}.json" != os.path.basename(f):
            raise SystemExit(f"{f}: name field {tr['name']!r} does not match the file name")
        traces.append(tr)
    return traces


def write_python_traces() -> list:
    """Have the Python reference (re)write tests/vectors/trace_*.json."""
    sys.path.insert(0, str(ROOT / "offchain"))
    from petahour_canton.reference import traces as pytraces
    return pytraces.write_all(str(VECTORS_DIR))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--no-python", action="store_true", help="use the trace JSON on disk as is")
    ap.add_argument("--check", action="store_true", help="exit 1 if Test/Traces.daml would change")
    args = ap.parse_args(argv)
    if not (args.check or args.no_python):
        paths = write_python_traces()
        print(f"python reference wrote {len(paths)} trace files to tests/vectors/")
    traces = load_traces()
    text = generate(traces)
    steps = sum(len(t["steps"]) for t in traces)
    if args.check:
        same = DAML_OUT.exists() and DAML_OUT.read_text(encoding="utf-8") == text
        print("Test/Traces.daml up to date" if same else "Test/Traces.daml would change")
        return 0 if same else 1
    with open(DAML_OUT, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    print(f"wrote {DAML_OUT.relative_to(ROOT)}: {len(traces)} traces, {steps} steps")
    return 0


if __name__ == "__main__":
    sys.exit(main())
