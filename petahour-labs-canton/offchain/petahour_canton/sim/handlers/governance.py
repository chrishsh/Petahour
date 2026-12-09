"""``Labs.Governance`` (BUILD_SPEC b.5): 2-of-3 votes and the delegations of ``labs-ops``.

Canton/Daml concept
-------------------
``labs-ops`` is a *decentralized* party: hosted on three participants at threshold 2, it
cannot submit anything itself. Its power is exactly the set of choices reachable from the
contracts it signed:

* ``OpsRules``: a member proposes an ``OpsAction``; a second member approves; any member
  executes once the approvals reach the threshold and before the vote expires. The action
  runs with ops' authority (OpsRules' signatory) plus the executing member's;
* ``BatcherDelegation``: lets ``labs-batcher`` run ``Batch_Apply`` and nothing else;
* ``MonitorDelegation``: lets a monitor flag an unhealthy position (``Monitor_Flag``).
"""

from __future__ import annotations

from ...config import DEFAULT_PARAMS
from ...ledger import templates as T
from ...reference import pool as P
from . import template
from ._util import secs
from .pool import config_data, params_from_config, zero_ledger_args

ops_rules = template(T.OPS_RULES, lambda a: [a["ops"]], lambda a: a["members"],
                     ensure=lambda a: 2 <= int(a["threshold"]) <= len(a["members"])
                     and len(set(a["members"])) == len(a["members"]))


@ops_rules.choice("OpsRules_Propose", lambda a, c: [c["proposer"]], consuming=False)
def _propose(ctx, a, c):
    ctx.require(c["proposer"] in a["members"], "labs/NotMember", who=c["proposer"])
    return ctx.create(T.OPS_VOTE, {"ops": a["ops"], "members": a["members"], "action": c["action"],
                                   "proposer": c["proposer"], "approvals": [c["proposer"]],
                                   "expiresAt": c["expiresAt"]})


@ops_rules.choice("OpsRules_Execute", lambda a, c: [c["executor"]], consuming=False)
def _execute(ctx, a, c):
    ctx.require(c["executor"] in a["members"], "labs/NotMember", who=c["executor"])
    vote = ctx.fetch(c["voteCid"], T.OPS_VOTE)
    ctx.require(len(set(vote["approvals"])) >= int(a["threshold"]), "labs/VoteThreshold",
                approvals=len(set(vote["approvals"])), threshold=a["threshold"])
    ctx.require(ctx.ledger_time_lt(vote["expiresAt"]), "labs/VoteExpired", expiresAt=secs(vote["expiresAt"]))
    ctx.archive(c["voteCid"], T.OPS_VOTE)
    return run_action(ctx, a["ops"], vote["action"])


def run_action(ctx, ops: str, action: dict) -> dict:
    """Execute one ``OpsAction`` with ops' authority; returns an ``OpsResult`` record."""
    tag = action["tag"]
    if tag == "CreatePool":
        cfg = dict(action["config"])
        p = params_from_config(cfg).validate()          # InvalidFee / InvalidYield / InvalidLicence
        pool_id = cfg["poolId"]
        config_cid = ctx.create(T.POOL_CONFIG, {"ops": ops, "config": cfg})
        ledger_cid = ctx.create(T.POOL_LEDGER, zero_ledger_args(ops, config_cid, pool_id, ctx.now))
        treasury_cid = ctx.create(T.TREASURY_LEDGER, {"ops": ops, "poolId": pool_id, "treasury": cfg["treasury"],
                                                      "petahour": cfg["petahour"],
                                                      "state": {"cash": "0", "licencePaid": "0"}, "cashCids": []})
        factory_cid = ctx.create(T.INTENT_FACTORY, {"ops": ops, "poolId": pool_id, "configCid": config_cid,
                                                    "paused": False, "maxTtlS": 86_400,
                                                    "observers": list(action.get("factoryObservers", []))})
        delegation_cid = ctx.create(T.BATCHER_DELEGATION, {"ops": ops, "batcher": action["batcher"],
                                                           "poolId": pool_id, "active": True})
        readers = list(action.get("snapshotReaders", []))
        licence_cid = ctx.create(T.LICENCE_LEDGER, {"ops": ops, "petahour": cfg["petahour"], "poolId": pool_id,
                                                    "asOf": ctx.now, "loanSeconds": "0", "licenceAccrued": "0",
                                                    "licencePaid": "0", "licenceDue": "0"})
        curator_cid = ctx.create(T.CURATOR_FEE_LEDGER, {"ops": ops, "curator": cfg["curator"],
                                                        "treasury": cfg["treasury"], "poolId": pool_id,
                                                        "asOf": ctx.now, "curatorFeeShares": "0",
                                                        "feeSharesValue": "0", "highWater": "0"})
        snapshot_cid = ctx.create(T.POOL_SNAPSHOT, {"ops": ops, "readers": readers, "poolId": pool_id,
                                                    "asOf": ctx.now, "batchSeq": 0, "seniorPrice": "1",
                                                    "poolCash": "0"})
        return {"tag": "PoolCreated", "configCid": config_cid, "ledgerCid": ledger_cid, "treasuryCid": treasury_cid,
                "factoryCid": factory_cid, "delegationCid": delegation_cid,
                "satellites": {"licenceCid": licence_cid, "curatorCid": curator_cid, "snapshotCid": snapshot_cid}}
    if tag == "SetBatcherActive":
        d = ctx.fetch(action["delegationCid"], T.BATCHER_DELEGATION)
        ctx.archive(action["delegationCid"], T.BATCHER_DELEGATION)
        return {"tag": "DelegationUpdated", "cid": ctx.create(T.BATCHER_DELEGATION, dict(d, active=bool(action["active"])))}
    if tag == "RotateBatcher":
        d = ctx.fetch(action["delegationCid"], T.BATCHER_DELEGATION)
        ctx.archive(action["delegationCid"], T.BATCHER_DELEGATION)
        return {"tag": "DelegationUpdated", "cid": ctx.create(T.BATCHER_DELEGATION, dict(d, batcher=action["newBatcher"]))}
    if tag == "SetIntentsPaused":
        f = ctx.fetch(action["factoryCid"], T.INTENT_FACTORY)
        ctx.archive(action["factoryCid"], T.INTENT_FACTORY)
        return {"tag": "FactoryUpdated", "cid": ctx.create(T.INTENT_FACTORY, dict(f, paused=bool(action["paused"])))}
    if tag == "SetOracleConfig":
        o = ctx.fetch(action["cfgCid"], T.ORACLE_CONFIG)
        ctx.archive(action["cfgCid"], T.ORACLE_CONFIG)
        return {"tag": "OracleConfigUpdated",
                "cid": ctx.create(T.ORACLE_CONFIG, dict(o, expectedKeysetHash=action["expectedKeysetHash"]))}
    if tag == "RegisterPassport":
        index_cid, cap_cid = ctx.exercise(action["indexCid"], "PassportIndex_Register",
                                          {"passportId": action["passportId"]}, T.PASSPORT_INDEX)
        return {"tag": "PassportRegistered", "indexCid": index_cid, "capacityCid": cap_cid}
    if tag == "CreateIssuerDelegation":
        return {"tag": "DelegationCreated", "cid": ctx.create(T.ISSUER_DELEGATION, {
            "ops": ops, "issuer": action["issuer"], "active": True, "mode": action.get("mode", "Parity"),
            "universeId": action.get("universeId", "")})}
    if tag == "CreateMonitorDelegation":
        return {"tag": "DelegationCreated", "cid": ctx.create(T.MONITOR_DELEGATION, {
            "ops": ops, "monitor": action["monitor"], "poolId": action["poolId"],
            "liquidators": list(action.get("liquidators", []))})}
    if tag == "UpdatePoolOps":
        # Economic parameters are immutable per pool (Solidity immutables): only the non-economic
        # fields change, through a new PoolConfig that the ledger then points to.
        old = ctx.fetch(action["configCid"], T.POOL_CONFIG)
        cfg = dict(old["config"], maxItems=int(action["maxItems"]), maxPerRequester=int(action["maxPerRequester"]),
                   escapeGraceS=int(action["escapeGraceS"]))
        return {"tag": "ConfigCreated", "cid": ctx.create(T.POOL_CONFIG, {"ops": ops, "config": cfg})}
    ctx.fail("labs/UnknownAction", tag=tag)


ops_vote = template(T.OPS_VOTE, lambda a: [a["ops"]], lambda a: a["members"])


@ops_vote.choice("OpsVote_Approve", lambda a, c: [c["approver"]])
def _approve(ctx, a, c):
    ctx.require(c["approver"] in a["members"], "labs/NotMember", who=c["approver"])
    ctx.require(c["approver"] not in a["approvals"], "labs/AlreadyApproved", who=c["approver"])
    return ctx.create(T.OPS_VOTE, dict(a, approvals=list(a["approvals"]) + [c["approver"]]))


batcher_delegation = template(T.BATCHER_DELEGATION, lambda a: [a["ops"]], lambda a: [a["batcher"]])


@batcher_delegation.choice("Batch_Apply", lambda a, c: [a["batcher"]], consuming=False)
def _batch_apply(ctx, a, c):
    """The batcher's only power: apply a batch, whose outcomes Daml computes."""
    ctx.require(bool(a["active"]), "labs/DelegationInactive", batcher=a["batcher"])
    return ctx.exercise(c["ledgerCid"], "PoolLedger_ApplyBatch", {"args": c["args"]}, T.POOL_LEDGER)


monitor_delegation = template(T.MONITOR_DELEGATION, lambda a: [a["ops"]], lambda a: [a["monitor"]])


@monitor_delegation.choice("Monitor_Flag", lambda a, c: [a["monitor"]], consuming=False)
def _monitor_flag(ctx, a, c):
    """Fetch ledger, position and quote at flag time; only an unhealthy position may be flagged."""
    from .pool import _env, args_to_position, args_to_state
    flag_time = secs(c.get("flagTime", ctx.now))
    ctx.require(abs(ctx.now - flag_time) <= 60, "labs/LedgerTimeSkew", flagTime=flag_time, ledgerTime=ctx.now)
    ledger = ctx.fetch(c["ledgerCid"], T.POOL_LEDGER)
    pos_args = ctx.fetch(c["positionCid"], T.LOAN_POSITION)
    cfg_args = ctx.fetch(ledger["configCid"], T.POOL_CONFIG)
    env, p = _env(ctx, cfg_args, {"feedCid": c["feedCid"], "batchTime": flag_time})
    state = args_to_state(ledger, {}, int(ledger["batchSeq"]), secs(ledger["lastBatchAt"]))
    pos = args_to_position(pos_args["state"])
    ctx.require(not P.healthy(pos, state.market, env, flag_time), "labs/PositionHealthy",
                positionId=pos_args["positionId"])
    q = env.quote
    return ctx.create(T.LIQUIDATION_OPPORTUNITY, {
        "ops": a["ops"], "monitor": a["monitor"], "liquidators": a.get("liquidators", []), "poolId": a["poolId"],
        "borrower": pos_args["borrower"], "positionId": pos_args["positionId"], "positionCid": c["positionCid"],
        "debt": str(P.debt_of(pos, state.market, p, flag_time)), "collateralHours": str(pos.collateral),
        "maxBorrow": str(P.max_borrow(pos, q, p, flag_time)), "flaggedAt": flag_time,
        "quoteRoundId": getattr(q, "round_id", 0)})


def default_config(curator: str, treasury: str, petahour: str, **extra) -> dict:
    """``PoolConfigData`` with the b.9.2 defaults (convenience for fixtures and tests)."""
    return config_data(DEFAULT_PARAMS, curator=curator, treasury=treasury, petahour=petahour, **extra)
