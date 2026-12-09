"""``Labs.Liquidation`` (BUILD_SPEC b.12): opportunities and standing bids.

Canton/Daml concept
-------------------
Liquidators never see positions. A monitor (reading as labs-ops) flags an unhealthy position
with ``Monitor_Flag``, which re-checks health on-ledger and creates a
``LiquidationOpportunity`` that only ops, the monitor and the listed liquidators observe: the
figures a bidder needs, not the borrower's contract. Liquidators post ``StandingBid``s backed
by cash locked to ops (``UsdcxRules_LockForBid``). ``StandingBid_Fill`` (controller ops,
signatory liquidator) can therefore spend the locked cash with the liquidator's authority and
hand the released GPU-hour lots to the liquidator as new ``WarehouseReceipt``s.
"""

from __future__ import annotations

from decimal import Decimal

from ...ledger import templates as T
from . import template
from ._util import dec, secs, text6

opportunity = template(T.LIQUIDATION_OPPORTUNITY, lambda a: [a["ops"]],
                       lambda a: [a["monitor"]] + list(a.get("liquidators", [])))


@opportunity.choice("Opportunity_Expire", lambda a, c: [a["monitor"]])
def _expire(ctx, a, c):
    return None


standing_bid = template(T.STANDING_BID, lambda a: [a["liquidator"]], lambda a: [a["ops"]])


@standing_bid.choice("StandingBid_Fill", lambda a, c: [a["ops"]])
def _fill(ctx, a, c):
    """Spend ``repaid`` of the locked cash to ops, give the seized lots to ``receiptsTo``, re-post the rest.

    ``plan``: ``repaid`` (USD text), ``seizedHours`` (Numeric 18 text), ``rulesCid``,
    ``opsPreapprovalCid``, ``releases`` (lots from ``Pledged_Release``, already released by the batch).
    """
    plan = c["plan"]
    repaid, seized = dec(plan["repaid"]), dec(plan.get("seizedHours", "0"))
    ctx.require(ctx.ledger_time_lt(a["expiresAt"]), "labs/IntentExpired", deadline=secs(a["expiresAt"]))
    ctx.require(repaid <= dec(a["maxRepayPerFill"]), "labs/SlippageExceeded", repaid=repaid,
                max=a["maxRepayPerFill"])
    if seized > 0:
        ctx.require(repaid / seized <= dec(a["maxPricePerHour"]), "labs/SlippageExceeded",
                    pricePerHour=repaid / seized, max=a["maxPricePerHour"])
    paid, rest = ctx.exercise(plan["rulesCid"], "UsdcxRules_SpendLocked", {
        "owner": a["liquidator"], "lockHolder": a["ops"], "lockedCid": a["lockedCid"], "amount": text6(repaid),
        "receiver": a["ops"], "preapprovalCid": plan["opsPreapprovalCid"]}, T.USDCX_RULES)
    receipts = []
    for lot in plan.get("releases", []):
        receipts.append(ctx.create(T.WAREHOUSE_RECEIPT, {
            "registry": a["ops"], "owner": a["receiptsTo"], "custodian": lot["custodian"],
            "receiptId": lot["receiptId"], "passportId": lot["passportId"], "sku": lot["sku"],
            "gpuHours": lot["hours"], "expiry": lot["expiry"], "bailmentHash": lot["bailmentHash"]}))
    nxt = ctx.create(T.STANDING_BID, dict(a, lockedCid=rest)) if rest else None
    outcome = {"repaid": text6(repaid), "seizedHourAtoms": str(int(seized * Decimal(10) ** 18)), "paidCid": paid,
               "createdReceipts": receipts}
    return [nxt, outcome]


@standing_bid.choice("StandingBid_Cancel", lambda a, c: [a["liquidator"]])
def _cancel(ctx, a, c):
    return None
