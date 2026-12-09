"""Reusable simulator scenes: USDCx cash, the traffic calibration runs, the N39 privacy world.

Canton/Daml concept
-------------------
These helpers drive ``CantonSim`` only through ``submit`` (plus the sim-only ``rehost`` and
``add_participant`` topology changes), so every contract they create went through
interpretation, authorization, views, sequencing and confirmation like any other.

* ``cash_world`` sets up the USDCx registry: the admin's ``UsdcxRules``, one
  ``UsdcxPreapproval`` per user (the user's standing consent to receive), and minted funds.
  Users are not stakeholders of the rules contract, so they use it by **explicit
  disclosure** (a ``Disclosed`` built from the admin's create event), as on MainNet.
* ``calibration_runs`` replays the three traffic anchors of ADR 9.1 and returns the view
  shapes ``(payload_bytes, recipients)`` the traffic model is fitted to.
* ``n39_world`` builds the notebook N39 scene: two borrowers with loan positions, a senior
  LP, a liquidator, a monitor, Petahour and the USDCx admin; labs-ops is bootstrapped on a
  single node (ADR 7.3 step 1) and then rehosted on P-L/P-T/P-A at threshold 2 (step 3).
"""

from __future__ import annotations

from typing import Dict, List, Optional, Sequence, Tuple

from ..ledger import templates as T
from ..ledger.api import CreateCommand, ExerciseCommand, Submission
from .clock import iso
from .topology import CONFIRMATION, LABS_HOSTS, SUBMISSION

ViewShapes = List[Tuple[int, int]]


def _sub(act_as, commands, cmd_id: str, read_as=(), disclosed=()) -> Submission:
    return Submission(act_as=list(act_as), commands=list(commands), read_as=list(read_as),
                      command_id=cmd_id, disclosed=list(disclosed))


# --- USDCx cash -----------------------------------------------------------------------------------

def cash_world(sim, users: Sequence[str], *, mint: str = "1000.000000", admin: Optional[str] = None,
               prefix: str = "cash") -> Dict[str, object]:
    """Create the USDCx rules, a preapproval per user and ``mint`` USDCx per user.

    ``users`` are party ids. Returns ``{"admin", "rules", "preapprovals": {user: cid},
    "holdings": {user: cid}}``.
    """
    admin = admin or sim.allocate_party("usdcx-admin")
    instrument = {"admin": admin, "id": "USDCx"}
    rules = sim.submit(_sub([admin], [CreateCommand(T.USDCX_RULES, {"admin": admin, "instrumentId": instrument,
                                                                     "readers": []})],
                            f"{prefix}-rules")).created_cid(T.USDCX_RULES)
    out = {"admin": admin, "rules": rules, "preapprovals": {}, "holdings": {}}
    for i, user in enumerate(users):
        pa = sim.submit(_sub([user], [ExerciseCommand(T.USDCX_RULES, rules, "UsdcxRules_RequestPreapproval",
                                                      {"receiver": user, "providers": []})],
                             f"{prefix}-pa-{i}", disclosed=[sim.disclose(rules)])).created_cid(T.USDCX_PREAPPROVAL)
        out["preapprovals"][user] = pa
        if mint:
            res = sim.submit(_sub([admin], [ExerciseCommand(T.USDCX_RULES, rules, "UsdcxRules_Mint",
                                                            {"owner": user, "amount": mint, "preapprovalCid": pa})],
                                  f"{prefix}-mint-{i}"))
            out["holdings"][user] = res.exercise_result
    return out


def transfer_preapproved(sim, cash: dict, sender: str, receiver: str, amount: str, cmd_id: str):
    """CIP-56 one-step transfer: the sender pays into the receiver's preapproval (4,448 B class)."""
    rules, pa = cash["rules"], cash["preapprovals"][receiver]
    cmd = ExerciseCommand(T.CASH_REGISTRY, rules, "CashRegistry_TransferPreapproved",
                          {"sender": sender, "inputs": [cash["holdings"][sender]], "amount": amount,
                           "preapprovalCid": pa, "reference": "calibration"})
    return sim.submit(_sub([sender], [cmd], cmd_id, disclosed=[sim.disclose(rules), sim.disclose(pa)]))


# --- traffic calibration ----------------------------------------------------------------------------

def _shapes_of(sim, update_id: str) -> ViewShapes:
    return next(list(r.shapes) for r in sim.log if r.update_id == update_id)


def calibration_runs() -> Dict[str, List[ViewShapes]]:
    """The three ADR 9.1 anchors, each run in a fresh simulator; returns per-transaction view shapes.

    * ``preapproved``: alice (P-U1) pays bob (P-U2) through bob's preapproval; the admin is on P-USDC.
    * ``propose_accept``: alice allocates funds to a venue (executor and receiver), then the
      venue and alice execute it: two transactions. The venue is hosted on P-U2 and P-U1
      (Submission on both) so that the joint ``actAs [venue, alice]`` has one submitting node.
    * ``mainnet_cc``: the preapproved transfer again, but the registry admin is rehosted on 13
      super-validator participants at threshold 9, the MainNet shape of the DSO party.
    """
    from .canton import CantonSim
    out: Dict[str, List[ViewShapes]] = {}

    # 1. preapproved
    sim = CantonSim("poc")
    alice = sim.allocate_party("alice", participant="P-U1")
    bob = sim.allocate_party("bob", participant="P-U2")
    cash = cash_world(sim, [alice, bob])
    r = transfer_preapproved(sim, cash, alice, bob, "100.000000", "cal-preapproved")
    out["preapproved"] = [_shapes_of(sim, r.update_id)]

    # 2. propose and accept (allocation, then execution)
    sim = CantonSim("poc")
    alice = sim.allocate_party("alice", participant="P-U1")
    venue = sim.allocate_party("venue", hosts=[("P-U2", SUBMISSION), ("P-U1", SUBMISSION)], threshold=1)
    cash = cash_world(sim, [alice, venue])
    spec = {"transferLeg": {"sender": alice, "receiver": venue, "amount": "100.000000",
                            "instrumentId": {"admin": cash["admin"], "id": "USDCx"}},
            "settlement": {"executor": venue, "settleBefore": iso(sim.clock.now_us + 3600 * 10**6)}}
    r1 = sim.submit(_sub([alice], [ExerciseCommand(T.USDCX_RULES, cash["rules"], "UsdcxRules_Allocate",
                                                   {"sender": alice, "spec": spec,
                                                    "inputs": [cash["holdings"][alice]]})],
                         "cal-allocate", disclosed=[sim.disclose(cash["rules"])]))
    alloc = r1.exercise_result
    r2 = sim.submit(_sub([venue, alice], [ExerciseCommand(T.ALLOCATION, alloc, "Allocation_ExecuteTransfer",
                                                          {"extraArgs": {}})], "cal-execute"))
    out["propose_accept"] = [_shapes_of(sim, r1.update_id), _shapes_of(sim, r2.update_id)]

    # 3. MainNet shape: the registry party is hosted by 13 SV nodes
    sim = CantonSim("poc")
    alice = sim.allocate_party("alice", participant="P-U1")
    bob = sim.allocate_party("bob", participant="P-U2")
    cash = cash_world(sim, [alice, bob])
    svs = [f"P-SV{i:02d}" for i in range(1, 14)]
    for pid in svs:
        sim.add_participant(pid, f"super validator {pid[-2:]}")
    sim.rehost(cash["admin"], [(pid, CONFIRMATION) for pid in svs], threshold=9)
    r = transfer_preapproved(sim, cash, alice, bob, "100.000000", "cal-mainnet")
    out["mainnet_cc"] = [_shapes_of(sim, r.update_id)]
    return out


def calibration_bytes() -> Dict[str, int]:
    """Metered bytes of each anchor with the frozen ``traffic.FIT`` (sum over its transactions)."""
    from . import traffic as TR
    return {k: sum(TR.tx_bytes(tx) for tx in txs) for k, txs in calibration_runs().items()}


# --- the N39 privacy world ---------------------------------------------------------------------------

POOL_ID = {"sku": "B200", "bucket": "2027-Q1"}


def _position_state(owner: str, borrow_shares: int, collateral: int, now: int) -> dict:
    return {"owner": owner, "borrowShares": str(borrow_shares), "collateral": str(collateral),
            "feePaidUpTo": str(now), "lots": []}


def n39_world(sim, *, rehost_ops: bool = True) -> Dict[str, object]:
    """Build the N39 privacy scene through real submissions; returns party ids and contract ids.

    Flow (ADR 7.3 bootstrap): labs-ops starts single-hosted on P-L with Submission (threshold 1),
    creates the IntentFactory, fills the users' intents (creating their ``LoanPosition`` and
    ``TrancheHolding`` with the user's and ops' authority, b.13), publishes a ``PoolSnapshot``
    and a ``LiquidationOpportunity``; then it is rehosted on P-L/P-T/P-A with Confirmation at
    threshold 2, after which no single node can act for it.
    """
    p = {}
    p["ops"] = sim.allocate_party("labs-ops", hosts=[("P-L", SUBMISSION)], threshold=1)
    p["monitor"] = sim.allocate_party("labs-monitor")
    p["petahour"] = sim.allocate_party("petahour")
    p["borrower1"] = sim.allocate_party("borrower1", participant="P-U1")
    p["borrower2"] = sim.allocate_party("borrower2", participant="P-U2")
    p["senior1"] = sim.allocate_party("senior1", participant="P-U3")
    p["liquidator1"] = sim.allocate_party("liquidator1", participant="P-U4")
    ops, now = p["ops"], sim.clock.now
    users = [p["borrower1"], p["borrower2"], p["senior1"], p["liquidator1"]]
    cash = cash_world(sim, users, prefix="n39-cash")
    p["usdcx_admin"] = cash["admin"]

    c: Dict[str, object] = {"cash": cash}
    c["factory"] = sim.submit(_sub([ops], [CreateCommand(T.INTENT_FACTORY, {
        "ops": ops, "poolId": POOL_ID, "paused": False, "maxTtlS": 86_400,
        "observers": [p["borrower1"], p["borrower2"], p["senior1"]]})], "n39-factory")).created_cid(T.INTENT_FACTORY)

    def intent(user: str, tag: str, n: int) -> str:
        res = sim.submit(_sub([user], [ExerciseCommand(T.INTENT_FACTORY, c["factory"], "IntentFactory_Submit", {
            "requester": user, "intentId": f"n39-{n}", "op": {"tag": tag}})], f"n39-intent-{n}"))
        return res.created_cid(T.POOL_INTENT)

    def fill(icid: str, plan: dict, n: int) -> dict:
        return sim.submit(_sub([ops], [ExerciseCommand(T.POOL_INTENT, icid, "PoolIntent_Fill", {"plan": plan})],
                               f"n39-fill-{n}")).exercise_result

    zero = {"assetsIn": "0", "sharesMinted": "0", "sharesBurned": "0"}
    c["positions"] = {}
    for n, (who, shares, coll) in enumerate([("borrower1", 400 * 10**6, 1_000), ("borrower2", 250 * 10**6, 700)]):
        icid = intent(p[who], "OpBorrow", n)
        r = fill(icid, {"tag": "OpBorrow", "outcome": zero, "poolId": POOL_ID, "positionId": f"pos-{who}",
                        "createPosition": _position_state(p[who], shares, coll, now)}, n)
        c["positions"][who] = r["positionCid"]
    icid = intent(p["senior1"], "OpSeniorDeposit", 9)
    r = fill(icid, {"tag": "OpSeniorDeposit", "outcome": dict(zero, sharesMinted=str(5_000 * 10**12)),
                    "poolId": POOL_ID, "positionId": ""}, 9)
    c["senior_holding"] = r["createdHoldings"][0]
    c["snapshot"] = sim.submit(_sub([ops], [CreateCommand(T.POOL_SNAPSHOT, {
        "ops": ops, "poolId": POOL_ID, "asOf": now, "totalAssets": "0", "totalBorrow": "0",
        "readers": [p["senior1"], p["petahour"]]})], "n39-snapshot")).created_cid(T.POOL_SNAPSHOT)
    c["opportunity"] = sim.submit(_sub([ops], [CreateCommand(T.LIQUIDATION_OPPORTUNITY, {
        "ops": ops, "monitor": p["monitor"], "liquidators": [p["liquidator1"]], "poolId": POOL_ID,
        "positionId": "pos-borrower2", "seizeHours": "700", "maxRepay": "251.000000",
        "expiresAt": iso(sim.clock.now_us + 3600 * 10**6)})], "n39-opportunity")).created_cid(T.LIQUIDATION_OPPORTUNITY)
    if rehost_ops:
        sim.rehost(ops, [(pid, CONFIRMATION) for pid in LABS_HOSTS], threshold=2)
    return {"parties": p, "contracts": c}


#: The N39 expected matrix: rows are parties, columns templates, values the ACS counts.
N39_TEMPLATES = {"LoanPosition": T.LOAN_POSITION, "TrancheHolding": T.TRANCHE_HOLDING,
                 "PoolSnapshot": T.POOL_SNAPSHOT, "LiquidationOpportunity": T.LIQUIDATION_OPPORTUNITY,
                 "UsdcxHolding": T.USDCX_HOLDING}

N39_EXPECTED = {
    "borrower1":   {"LoanPosition": 1, "TrancheHolding": 0, "PoolSnapshot": 0, "LiquidationOpportunity": 0, "UsdcxHolding": 1},
    "borrower2":   {"LoanPosition": 1, "TrancheHolding": 0, "PoolSnapshot": 0, "LiquidationOpportunity": 0, "UsdcxHolding": 1},
    "senior1":     {"LoanPosition": 0, "TrancheHolding": 1, "PoolSnapshot": 1, "LiquidationOpportunity": 0, "UsdcxHolding": 1},
    "liquidator1": {"LoanPosition": 0, "TrancheHolding": 0, "PoolSnapshot": 0, "LiquidationOpportunity": 1, "UsdcxHolding": 1},
    "petahour":    {"LoanPosition": 0, "TrancheHolding": 0, "PoolSnapshot": 1, "LiquidationOpportunity": 0, "UsdcxHolding": 0},
    "usdcx_admin": {"LoanPosition": 0, "TrancheHolding": 0, "PoolSnapshot": 0, "LiquidationOpportunity": 0, "UsdcxHolding": 4},
    "monitor":     {"LoanPosition": 0, "TrancheHolding": 0, "PoolSnapshot": 0, "LiquidationOpportunity": 1, "UsdcxHolding": 0},
    "ops":         {"LoanPosition": 2, "TrancheHolding": 1, "PoolSnapshot": 1, "LiquidationOpportunity": 1, "UsdcxHolding": 0},
}
