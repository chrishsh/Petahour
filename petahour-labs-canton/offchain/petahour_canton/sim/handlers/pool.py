"""``Labs.Pool.*`` (BUILD_SPEC b.9, b.10): config, ledger, positions, holdings, intents, batches.

Canton/Daml concept
-------------------
The pool is a **single-writer** design. All shared pool state lives in one hot contract,
``PoolLedger``, which only ``Batch_Apply`` (via the batcher's delegation) archives and
re-creates. Users never touch it: they create ``PoolIntent`` contracts through the
``IntentFactory`` (signed by the requester *and*, through the factory's authority, by
``labs-ops``), so users never contend with each other. A batch then:

1. fetches the config, the oracle quote, the intents, the positions;
2. runs the pure fold ``reference.pool.apply_batch`` (the Python twin of
   ``Labs.Pool.Logic``): every outcome is computed *inside* the transaction, so the batcher
   cannot fabricate results, and every confirming participant re-executes the same code;
3. applies the effects with the right authority (b.13): ``PoolIntent_Fill`` runs with the
   requester's and ops' signatures, so it may execute the requester's cash allocation,
   create the requester's ``TrancheHolding`` or ``LoanPosition`` and pledge receipts;
4. writes each touched position once and creates the successor ``PoolLedger``.

Simulator simplifications (recorded in the stage handoff): cash UTXOs are mirrored when the
cids are supplied but the end-of-batch reserve check is optional (``config.reserveCheck``);
``ItemBidFill`` is not batched (use ``StandingBid_Fill`` directly); eligibility is the
freeze list only (credential expiry is checked by ``ReceiptOffer_Accept`` / ``HoldingOffer_Accept``).
"""

from __future__ import annotations

from dataclasses import asdict
from decimal import Decimal
from typing import Dict, List, Optional, Tuple

from ...atoms import atoms_to_hours, atoms_to_usd, hours_to_atoms, usd_to_atoms
from ...config import PoolParams
from ...crypto.canonical import keyset_hash
from ...errors import LabsError, TransportError
from ...ledger import templates as T
from ...reference import oracle as RO
from ...reference import pool as P
from . import template
from ._util import dec, parties, secs, text6
from .core_stub import keyset_of, latest_of

# --- codecs: reference dataclasses <-> contract arguments (atoms as decimal text) ----------------

_MARKET = [f for f in P.MarketState.__dataclass_fields__]
_VAULT = [f for f in P.VaultState.__dataclass_fields__]


def _atoms(d: dict) -> dict:
    return {k: str(v) for k, v in d.items()}


def state_to_args(s: P.PoolState) -> dict:
    return {"market": _atoms(asdict(s.market)), "vault": _atoms(asdict(s.vault)),
            "book": {"senior": {o: str(v) for o, v in sorted(s.holdings.senior.items())},
                     "firstLoss": [[o, g, str(v)] for (o, g), v in sorted(s.holdings.first_loss.items())]}}


def args_to_state(a: dict, treasury: dict, batch_seq: int, last_batch_at: int) -> P.PoolState:
    m = P.MarketState(**{k: int(a["market"][k]) for k in _MARKET})
    v = P.VaultState(**{k: int(a["vault"][k]) for k in _VAULT})
    tr = P.TreasuryState(int(treasury.get("cash", 0)), int(treasury.get("licencePaid", 0)))
    book = a.get("book", {})
    h = P.Holdings({o: int(x) for o, x in book.get("senior", {}).items()},
                   {(o, int(g)): int(x) for o, g, x in book.get("firstLoss", [])})
    return P.PoolState(m, v, tr, h, batch_seq, last_batch_at)


def position_to_args(pos: P.PositionState) -> dict:
    return {"owner": pos.owner, "borrowShares": str(pos.borrowShares), "collateral": str(pos.collateral),
            "feePaidUpTo": str(pos.feePaidUpTo),
            "lots": [{"receiptId": l.receipt_id, "hours": str(l.hours), "expiry": l.expiry, "passportId": l.passport_id,
                      "sku": l.sku, "bailmentHash": l.bailment_hash} for l in pos.lots]}


def args_to_position(a: dict) -> P.PositionState:
    lots = [P.Lot(l["receiptId"], int(l["hours"]), secs(l["expiry"]), l.get("passportId", ""), l.get("sku", "B200"),
                  l.get("bailmentHash", "")) for l in a.get("lots", [])]
    return P.PositionState(a.get("owner", ""), int(a["borrowShares"]), int(a["collateral"]), int(a["feePaidUpTo"]), lots)


_PARAM_FIELDS = {"mode": "mode", "lltvWad": "lltv_wad", "aprWad": "apr_wad", "incentiveWad": "incentive_wad",
                 "originationFeeBps": "origination_fee_bps", "curatorFeeBps": "curator_fee_bps",
                 "seniorYieldBps": "senior_yield_bps", "licenceBps": "licence_bps", "haircutBps": "haircut_bps",
                 "maxStalenessS": "max_staleness", "maxDeviationBps": "max_deviation_bps",
                 "escapeGraceS": "escape_grace", "maxItems": "max_items", "maxPerRequester": "max_per_requester",
                 "flNoticeSeconds": "fl_notice_seconds", "minFirstLossBps": "min_first_loss_bps"}
_WAD_FIELDS = {"lltvWad", "aprWad", "incentiveWad"}


def config_data(p: PoolParams, *, curator: str, treasury: str, petahour: str, oracle_cfg_cid: str = "",
                snapshot_readers=(), **extra) -> dict:
    """``PoolConfigData`` JSON from ``PoolParams`` (WAD fields as Numeric 18 text)."""
    out = {"poolId": {"sku": p.sku, "bucket": p.bucket}, "maturity": p.maturity, "curator": curator,
           "treasury": treasury, "petahour": petahour, "oracleCfgCid": oracle_cfg_cid,
           "snapshotReaders": list(snapshot_readers), "paymentDates": list(p.payment_dates)}
    for js, py in _PARAM_FIELDS.items():
        v = getattr(p, py)
        out[js] = str(Decimal(v) / 10**18) if js in _WAD_FIELDS else v
    out.update(extra)
    return out


def params_from_config(cfg: dict) -> PoolParams:
    kw = {"sku": cfg["poolId"]["sku"], "bucket": cfg["poolId"]["bucket"], "maturity": secs(cfg["maturity"]),
          "payment_dates": tuple(cfg.get("paymentDates", []))}
    for js, py in _PARAM_FIELDS.items():
        if js in cfg and cfg[js] is not None:
            kw[py] = int(dec(cfg[js]) * 10**18) if js in _WAD_FIELDS else (cfg[js] if py == "mode" else int(cfg[js]))
    return PoolParams(**kw)


def zero_ledger_args(ops: str, config_cid: str, pool_id: dict, now: int) -> dict:
    """The initial ``PoolLedger`` (zero state, hurdleIndex = 1e18, lastAccrual = lastSettled = now)."""
    a = {"ops": ops, "poolId": pool_id, "configCid": config_cid, "batchSeq": 0, "lastBatchAt": now,
         "poolCashCids": []}
    a.update(state_to_args(P.new_pool(now)))
    return a


# --- PoolConfig / PoolLedger / TreasuryLedger ------------------------------------------------------

pool_config = template(T.POOL_CONFIG, lambda a: [a["ops"]])
pool_ledger = template(T.POOL_LEDGER, lambda a: [a["ops"]], ensure=lambda a: int(a["batchSeq"]) >= 0
                       and all(int(x) >= 0 for x in list(a["market"].values()) + list(a["vault"].values())))
treasury_ledger = template(T.TREASURY_LEDGER, lambda a: [a["ops"]], lambda a: [a["treasury"], a["petahour"]])


@treasury_ledger.choice("TreasuryLedger_Replace", lambda a, c: [a["ops"]])
def _treasury_replace(ctx, a, c):
    return ctx.create(T.TREASURY_LEDGER, dict(a, state=c["state'"], cashCids=c.get("cashCids'", a.get("cashCids", []))))


def _item_from_intent(intent: dict, ctx) -> P.Item:
    op_json = dict(intent["op"])
    tag = op_json.pop("tag")
    fields = {}
    for k, v in op_json.items():
        if k in ("receiptCids", "holdingCids"):
            continue
        if k == "receipts":
            v = [P.Receipt(r["receiptId"], r["owner"], dec(r["hours"]), secs(r["expiry"]), r.get("sku", "B200"),
                           r.get("passportId", ""), r.get("bailmentHash", "")) if isinstance(r, dict) else r for r in v]
        fields[k] = v
    if tag == "OpPostCollateral" and "receipts" not in fields and intent["op"].get("receiptCids"):
        rs = []
        for cid in intent["op"]["receiptCids"]:
            w = ctx.fetch(cid, T.WAREHOUSE_RECEIPT)
            rs.append(P.Receipt(w["receiptId"], w["owner"], dec(w["gpuHours"]), secs(w["expiry"]), w["sku"],
                                w["passportId"], w.get("bailmentHash", "")))
        fields["receipts"] = rs
    deadline = intent.get("deadline")
    return P.Item(intent["requester"], P.Op.make(tag, **fields), intent["intentId"], secs(intent["requestedAt"]),
                  secs(deadline) if deadline is not None else None)


def _env(ctx, cfg_args: dict, args: dict) -> Tuple[P.Env, PoolParams]:
    cfg = cfg_args["config"]
    p = params_from_config(cfg)
    quote = None
    if args.get("feedCid"):
        feed = ctx.fetch(args["feedCid"], T.TCPI_FEED)
        ocfg = RO.OracleConfig(p.haircut_bps, p.max_staleness)
        if cfg.get("oracleCfgCid"):
            oc = ctx.fetch(cfg["oracleCfgCid"], T.ORACLE_CONFIG)
            ocfg = RO.OracleConfig(int(oc.get("haircutBps", p.haircut_bps)), int(oc.get("maxStalenessS", p.max_staleness)),
                                   oc.get("expectedKeysetHash"))
        quote = RO.quote(ocfg, keyset_hash(keyset_of(feed["keyset"])), latest_of(feed), secs(args["batchTime"]))
    frozen = set()
    if args.get("freezeCid"):
        frozen = set(ctx.fetch(args["freezeCid"], T.FREEZE_LIST).get("frozen", []))
    env = P.Env(p, quote, lambda party: party not in frozen, cfg["curator"], cfg["treasury"], cfg["petahour"])
    return env, p


def _apply_batch(ctx, a: dict, c: dict, escape: bool = False) -> dict:
    """``PoolLedger_ApplyBatch`` / ``PoolLedger_Escape`` (b.9.10 algorithm)."""
    args = c["args"]
    batch_time = secs(args["batchTime"])
    cfg_args = ctx.fetch(a["configCid"], T.POOL_CONFIG)
    env, p = _env(ctx, cfg_args, args)
    ctx.require(abs(ctx.now - batch_time) <= 60, "labs/LedgerTimeSkew", batchTime=batch_time, ledgerTime=ctx.now)
    mode = "Strict" if escape else args.get("mode", "Strict")
    if escape:
        ctx.require(len(args["items"]) == 1, "labs/BatchTooLarge", items=len(args["items"]), max=1)

    treasury = ctx.fetch(args["treasuryCid"], T.TREASURY_LEDGER) if args.get("treasuryCid") else {"state": {}}
    state = args_to_state(a, treasury["state"], int(a["batchSeq"]), secs(a["lastBatchAt"]))

    items: List[P.Item] = []
    refs: List[dict] = []                         # per item: what the effects need
    positions: Dict[str, P.PositionState] = {}
    pos_cids: Dict[str, str] = {}
    pos_args: Dict[str, dict] = {}
    for it in args["items"]:
        tag = it.get("tag", "ItemIntent")
        if tag == "ItemHousekeeping":
            hk = it["hk"]
            items.append(P.Item("", P.Op.make(hk["tag"], **{k: v for k, v in hk.items() if k != "tag"})))
            refs.append({"kind": "hk"})
            continue
        if tag != "ItemIntent":
            raise TransportError("INVALID_ARGUMENT", 400, f"{tag} is not modelled in the simulator batch")
        intent = ctx.fetch(it["intentCid"], T.POOL_INTENT)
        ctx.require(intent["ops"] == a["ops"] and intent["poolId"] == a["poolId"], "labs/PoolMismatch")
        if escape:
            ctx.require(batch_time >= secs(intent["requestedAt"]) + p.escape_grace, "labs/EscapeNotOpen",
                        opensAt=secs(intent["requestedAt"]) + p.escape_grace)
        item = _item_from_intent(intent, ctx)
        pid = P.position_key(item)
        if pid and pid not in positions and it.get("positionCid"):
            pa = ctx.fetch(it["positionCid"], T.LOAN_POSITION)
            positions[pid], pos_cids[pid], pos_args[pid] = args_to_position(pa["state"]), it["positionCid"], pa
        items.append(item)
        refs.append({"kind": "intent", "cid": it["intentCid"], "intent": intent,
                     "preapproval": it.get("payoutPreapproval")})

    try:
        res = P.apply_batch(env, state, positions, items, batch_time, mode, int(args["expectedSeq"]))
    except LabsError:
        raise                                       # whole-batch failure: nothing commits

    cash = list(a.get("poolCashCids", []))
    pledges: Dict[str, Dict[str, str]] = {pid: dict(pa.get("pledges", {})) for pid, pa in pos_args.items()}
    created_here: set = set()
    last_touch = {}
    for i, (item, ref) in enumerate(zip(items, refs)):
        if ref["kind"] == "intent" and res.outcomes[i].filled and P.position_key(item):
            last_touch[P.position_key(item)] = i
    outcomes = []
    for i, (item, ref, out) in enumerate(zip(items, refs, res.outcomes)):
        if ref["kind"] == "hk":
            outcomes.append({"tag": "Filled" if out.filled else "Rejected", "ref": out.ref,
                             "outcome": out.fill.outcome_json() if out.fill else None})
            continue
        if not out.filled:
            ctx.exercise(ref["cid"], "PoolIntent_Reject", {"rejection": {"errorId": out.rejection.error_id,
                                                                          "meta": list(out.rejection.meta)},
                                                            "batchRef": args.get("batchRef", "")})
            outcomes.append({"tag": "Rejected", "ref": out.ref, "rejection": {"errorId": out.rejection.error_id,
                                                                              "meta": list(out.rejection.meta)}})
            continue
        fill = out.fill
        pid = P.position_key(item)
        plan = {"outcome": fill.outcome_json(), "tag": item.op.tag,
                "allocationCid": ref["intent"].get("allocationCid"),
                "holdingCids": ref["intent"]["op"].get("holdingCids", []),
                "receiptCids": ref["intent"]["op"].get("receiptCids", []) if item.op.tag == "OpPostCollateral" else [],
                "flGeneration": res.state.vault.flGeneration, "poolId": a["poolId"], "positionId": pid,
                "release": [], "pledges": dict(pledges.get(pid, {})) if pid else {}}
        if item.op.tag in ("OpWithdrawCollateral", "OpLiquidate") and pid:
            plan["release"] = [{"receiptId": l.receipt_id, "hours": str(atoms_to_hours(l.hours))} for l in fill.released]
        if pid and pid not in pos_cids and pid not in created_here and last_touch.get(pid) == i:
            plan["createPosition"] = position_to_args(res.positions[pid])
        result = ctx.exercise(ref["cid"], "PoolIntent_Fill", {"plan": plan, "batchRef": args.get("batchRef", "")})
        if pid:
            pledges[pid] = result.get("pledges", plan["pledges"])
            if result.get("positionCid"):
                pos_cids[pid] = result["positionCid"]
                created_here.add(pid)
        cash.extend(result.get("cashIn", []))
        cash = _payouts(ctx, cfg_args["config"], a["ops"], fill, ref.get("preapproval"), item.requester, cash)
        outcomes.append({"tag": "Filled", "ref": out.ref, "outcome": dict(fill.outcome_json(),
                         createdHoldings=result.get("createdHoldings", []),
                         createdReceipts=result.get("createdReceipts", []), positionCid=pos_cids.get(pid))})

    # 5. write each touched position once (positions created in this batch already hold their final state)
    for pid, cid in list(pos_cids.items()):
        if pid in created_here or pid not in res.positions:
            continue
        new_state = position_to_args(res.positions[pid])
        if new_state != pos_args[pid]["state"] or pledges.get(pid, {}) != pos_args[pid].get("pledges", {}):
            pos_cids[pid] = ctx.exercise(cid, "LoanPosition_Apply", {"next": new_state, "pledges": pledges.get(pid, {})})

    tr_state = {"cash": str(res.state.treasury.cash), "licencePaid": str(res.state.treasury.licencePaid)}
    treasury_cid = args.get("treasuryCid")
    if treasury_cid and tr_state != {"cash": str(treasury["state"].get("cash", "0")),
                                     "licencePaid": str(treasury["state"].get("licencePaid", "0"))}:
        treasury_cid = ctx.exercise(treasury_cid, "TreasuryLedger_Replace", {"state'": tr_state})

    if cfg_args["config"].get("reserveCheck") and cash:
        total = sum(usd_to_atoms(dec(ctx.fetch(cid, T.USDCX_HOLDING)["amount"])) for cid in cash)
        want = res.state.vault.idle + res.state.market.marketCash
        ctx.require(total == want, "labs/ReserveMismatch", holdings=total, claimed=want)

    settle_ran = any(o.filled and it.op.tag in ("OpSettle", "HkSettle") for it, o in zip(items, res.outcomes))
    if settle_ran and args.get("satellites"):
        _replace_satellites(ctx, args["satellites"], res.state, p, batch_time)

    nxt = dict(a, batchSeq=res.new_seq, lastBatchAt=args["batchTime"], poolCashCids=cash)
    nxt.update(state_to_args(res.state))
    ledger_cid = ctx.create(T.POOL_LEDGER, nxt)
    return {"ledgerCid": ledger_cid, "treasuryCid": treasury_cid, "newSeq": res.new_seq, "outcomes": outcomes,
            "positionCids": pos_cids}


def _payouts(ctx, cfg: dict, ops: str, fill: P.Fill, preapproval: Optional[str], requester: str,
             cash: List[str]) -> List[str]:
    """Pay the fill's payouts from the pool's cash cids by preapproved transfer, when both are available."""
    if not fill.payouts or not cash or not cfg.get("cashRegistryCid"):
        return cash
    for receiver, amount in fill.payouts:
        if amount <= 0 or receiver != requester or not preapproval:
            continue                                   # book entry only (no receiver preapproval supplied)
        res = ctx.exercise(cfg["cashRegistryCid"], "CashRegistry_TransferPreapproved",
                           {"sender": ops, "receiver": receiver, "amount": text6(atoms_to_usd(amount)), "inputs": cash,
                            "preapprovalCid": preapproval, "reference": "payout"}, T.CASH_REGISTRY)
        cash = list(res["senderChangeCids"])
    return cash


def _replace_satellites(ctx, sat: dict, s: P.PoolState, p: PoolParams, t: int) -> None:
    if sat.get("licenceCid"):
        lic = ctx.fetch(sat["licenceCid"], T.LICENCE_LEDGER)
        nxt = dict(lic, asOf=t, loanSeconds=str(P.loan_seconds_view(s.market, t)),
                   licenceAccrued=str(P.licence_accrued(s.market, p, t)), licencePaid=str(s.treasury.licencePaid),
                   licenceDue=str(P.licence_due(s.market, s.treasury, p, t)))
        sat["licenceCid"] = ctx.exercise(sat["licenceCid"], "Licence_Replace", {"next": nxt})
    if sat.get("curatorCid"):
        cur = ctx.fetch(sat["curatorCid"], T.CURATOR_FEE_LEDGER)
        nxt = dict(cur, asOf=t, curatorFeeShares=str(s.vault.curatorFeeShares),
                   feeSharesValue=str(P.curator_value(s, p, t)), highWater=str(s.vault.highWater))
        sat["curatorCid"] = ctx.exercise(sat["curatorCid"], "Curator_Replace", {"next": nxt})
    if sat.get("snapshotCid"):
        snap = ctx.fetch(sat["snapshotCid"], T.POOL_SNAPSHOT)
        nxt = dict(snap, asOf=t, batchSeq=s.batchSeq + 1, seniorPrice=str(P.senior_price(s, p, t)),
                   poolCash=str(atoms_to_usd(s.vault.idle + s.market.marketCash)))
        sat["snapshotCid"] = ctx.exercise(sat["snapshotCid"], "Snapshot_Replace", {"next": nxt})


@pool_ledger.choice("PoolLedger_ApplyBatch", lambda a, c: [a["ops"]])
def _ledger_apply(ctx, a, c):
    return _apply_batch(ctx, a, c)


@pool_ledger.choice("PoolLedger_Escape", lambda a, c: [a["ops"]])
def _ledger_escape(ctx, a, c):
    return _apply_batch(ctx, a, c, escape=True)


# --- LoanPosition ----------------------------------------------------------------------------------

loan_position = template(T.LOAN_POSITION, lambda a: [a["ops"], a["borrower"]],
                         ensure=lambda a: int(a["state"]["borrowShares"]) >= 0 and int(a["state"]["collateral"]) >= 0
                         and int(a["state"]["feePaidUpTo"]) >= 0)


@loan_position.choice("LoanPosition_Apply", lambda a, c: [a["ops"]])
def _position_apply(ctx, a, c):
    return ctx.create(T.LOAN_POSITION, dict(a, state=c["next"], version=int(a.get("version", 0)) + 1,
                                            pledges=c.get("pledges", a.get("pledges", {}))))


@loan_position.choice("LoanPosition_Close", lambda a, c: [a["ops"]])
def _position_close(ctx, a, c):
    s = a["state"]
    ctx.require(int(s["borrowShares"]) == 0 and int(s["collateral"]) == 0, "labs/StillHasValue",
                positionId=a["positionId"])
    return None


# --- TrancheHolding / HoldingTransferOffer ------------------------------------------------------------

def _holding_ok(a: dict) -> bool:
    return dec(a["shares"]) > 0 and (a["tranche"] == "FirstLoss" or int(a.get("generation", 0)) == 0)


tranche_holding = template(T.TRANCHE_HOLDING, lambda a: [a["ops"], a["owner"]], ensure=_holding_ok)


def _shares12(x) -> str:
    return str(dec(x).quantize(Decimal("0.000000000001")))


@tranche_holding.choice("Holding_Split", lambda a, c: [a["owner"]])
def _holding_split(ctx, a, c):
    part, have = dec(c["part"]), dec(a["shares"])
    ctx.require(0 < part < have, "labs/InsufficientShares", shares=have, part=part)
    return [ctx.create(T.TRANCHE_HOLDING, dict(a, shares=_shares12(part))),
            ctx.create(T.TRANCHE_HOLDING, dict(a, shares=_shares12(have - part)))]


@tranche_holding.choice("Holding_Merge", lambda a, c: [a["owner"]])
def _holding_merge(ctx, a, c):
    total = dec(a["shares"])
    for cid in c.get("others", []):
        h = ctx.fetch(cid, T.TRANCHE_HOLDING)
        ctx.require(all(h[k] == a[k] for k in ("owner", "poolId", "tranche", "generation")), "labs/CashInputMismatch",
                    owner=h["owner"])
        ctx.archive(cid, T.TRANCHE_HOLDING)
        total += dec(h["shares"])
    return ctx.create(T.TRANCHE_HOLDING, dict(a, shares=_shares12(total)))


@tranche_holding.choice("Holding_OfferTransfer", lambda a, c: [a["owner"]], consuming=False)
def _holding_offer(ctx, a, c):
    return ctx.create(T.HOLDING_TRANSFER_OFFER, {"holding": a, "holdingCid": ctx.self_cid, "newOwner": c["newOwner"]})


@tranche_holding.choice("TrancheHolding_Burn", lambda a, c: [a["ops"], a["owner"]])
def _holding_burn(ctx, a, c):
    return None


@tranche_holding.choice("TrancheHolding_BurnStale", lambda a, c: [a["ops"]])
def _holding_burn_stale(ctx, a, c):
    ctx.require(a["tranche"] == "FirstLoss" and int(a["generation"]) < int(c["currentGeneration"]),
                "labs/GenerationStale", generation=a["generation"])
    return None


holding_offer = template(T.HOLDING_TRANSFER_OFFER, lambda a: [a["holding"]["ops"], a["holding"]["owner"]],
                         lambda a: [a["newOwner"]])


def eligible_at(ctx, party: str, credential_cid: str, freeze_cid: str) -> bool:
    """``eligibleAt``: a live Labs credential for ``party`` and not frozen."""
    cred = ctx.fetch(credential_cid, T.LABS_MEMBER)
    frozen = ctx.fetch(freeze_cid, T.FREEZE_LIST).get("frozen", [])
    expiry = cred.get("kycExpiry")
    return cred["member"] == party and party not in frozen and (expiry is None or ctx.ledger_time_lt(expiry))


@holding_offer.choice("HoldingOffer_Accept", lambda a, c: [a["newOwner"]])
def _holding_accept(ctx, a, c):
    ctx.require(eligible_at(ctx, a["newOwner"], c["credentialCid"], c["freezeCid"]), "labs/NotEligible",
                who=a["newOwner"])
    ctx.archive(a["holdingCid"], T.TRANCHE_HOLDING)
    return ctx.create(T.TRANCHE_HOLDING, dict(a["holding"], owner=a["newOwner"]))


@holding_offer.choice("HoldingOffer_Withdraw", lambda a, c: [a["holding"]["owner"]])
def _holding_withdraw(ctx, a, c):
    return None


# --- IntentFactory / PoolIntent ----------------------------------------------------------------------

intent_factory = template(T.INTENT_FACTORY, lambda a: [a["ops"]], lambda a: a.get("observers", []))


@intent_factory.choice("IntentFactory_Submit", lambda a, c: [c["requester"]], consuming=False)
def _factory_submit(ctx, a, c):
    """The user's entry point: the factory's signatory (ops) co-signs the intent."""
    ctx.require(not a.get("paused", False), "labs/IntentsPaused")
    deadline = c.get("deadline")
    if deadline is not None:
        ctx.require(secs(deadline) > ctx.now and secs(deadline) - ctx.now <= int(a.get("maxTtlS", 86_400)),
                    "labs/BadDeadline", deadline=secs(deadline))
    return ctx.create(T.POOL_INTENT, {"ops": a["ops"], "requester": c["requester"], "poolId": a["poolId"],
                                      "intentId": c["intentId"], "op": c["op"],
                                      "allocationCid": c.get("allocationCid"), "requestedAt": ctx.now,
                                      "deadline": deadline})


pool_intent = template(T.POOL_INTENT, lambda a: [a["requester"], a["ops"]])


@pool_intent.choice("PoolIntent_Fill", lambda a, c: [a["ops"]])
def _intent_fill(ctx, a, c):
    """Requester-side effects, with the requester's and ops' authority (b.13)."""
    plan = c["plan"]
    out = plan["outcome"]
    req, ops = a["requester"], a["ops"]
    result = {"createdHoldings": [], "createdReceipts": [], "cashIn": [], "positionCid": None,
              "pledges": dict(plan.get("pledges", {}))}
    if a.get("allocationCid") and int(out["assetsIn"]) > 0:
        r = ctx.exercise(a["allocationCid"], "Allocation_ExecuteTransfer", {"extraArgs": {}}, T.ALLOCATION)
        result["cashIn"] = list(r["receiverHoldingCids"])
    tag = plan["tag"]
    if int(out["sharesMinted"]) > 0 and tag in ("OpSeniorDeposit", "OpFirstLossDeposit"):
        tranche = "Senior" if tag == "OpSeniorDeposit" else "FirstLoss"
        gen = plan.get("flGeneration", 0) if tranche == "FirstLoss" else 0
        result["createdHoldings"].append(ctx.create(T.TRANCHE_HOLDING, {
            "ops": ops, "owner": req, "poolId": a["poolId"], "tranche": tranche,
            "shares": _shares12(Decimal(int(out["sharesMinted"])) / 10**12), "generation": gen}))
    if int(out["sharesBurned"]) > 0 and plan.get("holdingCids"):
        burned = Decimal(int(out["sharesBurned"])) / 10**12
        total, first = Decimal(0), None
        for cid in plan["holdingCids"]:
            h = ctx.fetch(cid, T.TRANCHE_HOLDING)
            first = first or h
            total += dec(h["shares"])
            ctx.exercise(cid, "TrancheHolding_Burn", {}, T.TRANCHE_HOLDING)
        ctx.require(total >= burned, "labs/InsufficientShares", shares=total, burned=burned)
        if total > burned:
            result["createdHoldings"].append(ctx.create(T.TRANCHE_HOLDING, dict(first, shares=_shares12(total - burned))))
    for cid in plan.get("receiptCids", []):
        w = ctx.fetch(cid, T.WAREHOUSE_RECEIPT)
        ctx.archive(cid, T.WAREHOUSE_RECEIPT)
        result["pledges"][w["receiptId"]] = ctx.create(T.PLEDGED_RECEIPT, dict(
            {k: w[k] for k in ("registry", "owner", "custodian", "receiptId", "passportId", "sku", "gpuHours",
                               "expiry", "bailmentHash") if k in w},
            poolId=plan["poolId"], positionId=plan["positionId"]))
    for rel in plan.get("release", []):
        pcid = result["pledges"].get(rel["receiptId"])
        if pcid is None:
            continue                                   # lot pledged outside the simulator: book entry only
        lot, rest = ctx.exercise(pcid, "Pledged_Release", {"hours": rel["hours"]}, T.PLEDGED_RECEIPT)
        if rest:
            result["pledges"][rel["receiptId"]] = rest
        else:
            result["pledges"].pop(rel["receiptId"], None)
        result["createdReceipts"].append(ctx.create(T.WAREHOUSE_RECEIPT, {
            "registry": ops, "owner": req, "custodian": lot["custodian"], "receiptId": lot["receiptId"],
            "passportId": lot["passportId"], "sku": lot["sku"], "gpuHours": lot["hours"], "expiry": lot["expiry"],
            "bailmentHash": lot["bailmentHash"]}))
    if plan.get("createPosition") is not None:
        result["positionCid"] = ctx.create(T.LOAN_POSITION, {
            "ops": ops, "borrower": req, "poolId": a["poolId"], "positionId": plan["positionId"], "version": 0,
            "state": plan["createPosition"], "pledges": result["pledges"]})
    return result


@pool_intent.choice("PoolIntent_Reject", lambda a, c: [a["ops"]])
def _intent_reject(ctx, a, c):
    if a.get("allocationCid"):
        ctx.exercise(a["allocationCid"], "Allocation_Cancel", {"extraArgs": {}}, T.ALLOCATION)
    return None


@pool_intent.choice("PoolIntent_Cancel", lambda a, c: [a["requester"]])
def _intent_cancel(ctx, a, c):
    if a.get("allocationCid"):
        ctx.exercise(a["allocationCid"], "Allocation_Cancel", {"extraArgs": {}}, T.ALLOCATION)
    return None


@pool_intent.choice("PoolIntent_Escape", lambda a, c: [a["requester"]], consuming=False)
def _intent_escape(ctx, a, c):
    """The user's escape lane: after ``escapeGrace`` the requester may apply its own intent."""
    return ctx.exercise(c["ledgerCid"], "PoolLedger_Escape", {"args": c["args"]}, T.POOL_LEDGER)


def pool_parties(*groups) -> List[str]:
    return parties(*groups)
