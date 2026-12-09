"""``MockCash.Usdcx`` (BUILD_SPEC b.3), implementing the ``Labs.Iface`` interfaces (b.1).

Canton/Daml concept
-------------------
USDCx is a token **registry**: the registry admin co-signs every holding, so a holding can
only change through the registry's choices. Two transfer shapes exist (CIP-56):

* **preapproved one-step transfer** (``CashRegistry_TransferPreapproved``): the receiver
  has signed a standing ``UsdcxPreapproval`` once; afterwards a sender can pay them in a
  single transaction. The receiver's authority comes from the preapproval's signatories
  (``admin, receiver``) when its ``UsdcxPreapproval_Receive`` choice creates the holding.
  This is the 4,448 B traffic class.
* **allocation (propose and accept)**: the sender locks funds in a ``UsdcxAllocation`` for an
  executor; the executor later runs ``Allocation_ExecuteTransfer`` with the sender's and
  the receiver's authority. Two transactions, 8,554 B in total.

Amounts are Decimal text on the 6-decimal grid.
"""

from __future__ import annotations

from decimal import Decimal

from ...ledger import templates as T
from . import template
from ._util import dec, on_grid, parties, require_amount, secs, text6


def _lock_holders(a: dict):
    lock = a.get("lock")
    return list(lock.get("holders", [])) if lock else []


# --- UsdcxRules --------------------------------------------------------------------------------

rules = template(T.USDCX_RULES, lambda a: [a["admin"]], lambda a: a.get("readers", []),
                 ensure=lambda a: a.get("instrumentId", {}).get("admin") == a["admin"],
                 interfaces=(T.CASH_REGISTRY,))


def _holding(admin: str, owner: str, amount: Decimal, lock=None) -> dict:
    return {"admin": admin, "owner": owner, "amount": text6(amount), "lock": lock}


def _spend_inputs(ctx, a: dict, owner: str, inputs, amount: Decimal) -> Decimal:
    """Check and archive input holdings; returns their sum (labs/CashInputMismatch, labs/InsufficientCash)."""
    total = Decimal(0)
    for cid in inputs:
        h = ctx.fetch(cid, T.USDCX_HOLDING)
        locked = h.get("lock") is not None and not ctx.ledger_time_ge(h["lock"]["expiresAt"])
        ctx.require(h["owner"] == owner and h["admin"] == a["admin"] and not locked, "labs/CashInputMismatch",
                    owner=h["owner"], expected=owner)
        total += dec(h["amount"])
    ctx.require(total >= amount, "labs/InsufficientCash", available=total, needed=amount)
    for cid in inputs:
        ctx.archive(cid, T.USDCX_HOLDING)
    return total


@rules.choice("UsdcxRules_Mint", lambda a, c: [a["admin"]], consuming=False)
def _mint(ctx, a, c):
    """Test faucet / xReserve mint: the owner's consent comes from its preapproval."""
    amount = require_amount(ctx, c["amount"])
    pa = ctx.fetch(c["preapprovalCid"], T.USDCX_PREAPPROVAL)
    ctx.require(pa["receiver"] == c["owner"] and pa["admin"] == a["admin"], "labs/CashInputMismatch",
                receiver=pa["receiver"], owner=c["owner"])
    return ctx.exercise(c["preapprovalCid"], "UsdcxPreapproval_Receive", {"amount": text6(amount), "reference": "mint"})


@rules.choice("UsdcxRules_Allocate", lambda a, c: [c["sender"]], consuming=False)
def _allocate(ctx, a, c):
    spec = c["spec"]
    leg = spec["transferLeg"]
    ctx.require(leg["sender"] == c["sender"] and leg["instrumentId"] == a["instrumentId"], "labs/CashInputMismatch",
                legSender=leg["sender"], instrument=leg["instrumentId"].get("id"))
    amount = require_amount(ctx, leg["amount"])
    total = _spend_inputs(ctx, a, c["sender"], c["inputs"], amount)
    lock = {"holders": [spec["settlement"]["executor"]], "expiresAt": spec["settlement"]["settleBefore"]}
    locked = ctx.create(T.USDCX_HOLDING, _holding(a["admin"], c["sender"], amount, lock))
    if total > amount:
        ctx.create(T.USDCX_HOLDING, _holding(a["admin"], c["sender"], total - amount))
    return ctx.create(T.USDCX_ALLOCATION, {"admin": a["admin"], "spec": spec, "lockedCid": locked})


@rules.choice("UsdcxRules_RequestPreapproval", lambda a, c: [c["receiver"]], consuming=False)
def _request_preapproval(ctx, a, c):
    return ctx.create(T.USDCX_PREAPPROVAL, {"admin": a["admin"], "receiver": c["receiver"],
                                            "providers": list(c.get("providers", []))})


@rules.choice("UsdcxRules_LockForBid", lambda a, c: [c["owner"]], consuming=False)
def _lock_for_bid(ctx, a, c):
    amount = require_amount(ctx, c["amount"])
    total = _spend_inputs(ctx, a, c["owner"], c["inputs"], amount)
    lock = {"holders": [c["lockHolder"]], "expiresAt": c["expiresAt"]}
    cid = ctx.create(T.USDCX_HOLDING, _holding(a["admin"], c["owner"], amount, lock))
    if total > amount:
        ctx.create(T.USDCX_HOLDING, _holding(a["admin"], c["owner"], total - amount))
    return cid


@rules.choice("UsdcxRules_SpendLocked", lambda a, c: [c["owner"], c["lockHolder"]], consuming=False)
def _spend_locked(ctx, a, c):
    amount = require_amount(ctx, c["amount"])
    h = ctx.fetch(c["lockedCid"], T.USDCX_HOLDING)
    lock = h.get("lock")
    ctx.require(h["owner"] == c["owner"] and lock is not None and c["lockHolder"] in lock["holders"],
                "labs/CashInputMismatch", owner=h["owner"])
    have = dec(h["amount"])
    ctx.require(have >= amount, "labs/InsufficientCash", available=have, needed=amount)
    ctx.archive(c["lockedCid"], T.USDCX_HOLDING)
    paid = ctx.exercise(c["preapprovalCid"], "UsdcxPreapproval_Receive", {"amount": text6(amount),
                                                                          "reference": "spend-locked"})
    rest = ctx.create(T.USDCX_HOLDING, _holding(a["admin"], c["owner"], have - amount, lock)) if have > amount else None
    return [paid, rest]


@rules.choice("CashRegistry_TransferPreapproved", lambda a, c: [c["sender"]], consuming=False,
              interface=T.CASH_REGISTRY)
def _transfer_preapproved(ctx, a, c):
    """The 1-step preapproved transfer (b.3 steps 1-5)."""
    amount = require_amount(ctx, c["amount"])
    total = _spend_inputs(ctx, a, c["sender"], c["inputs"], amount)
    recv = ctx.exercise(c["preapprovalCid"], "UsdcxPreapproval_Receive",
                        {"amount": text6(amount), "reference": c.get("reference", "")})
    change = []
    if total > amount:
        change.append(ctx.create(T.USDCX_HOLDING, _holding(a["admin"], c["sender"], total - amount)))
    return {"receiverHoldingCid": recv, "senderChangeCids": change}


# --- UsdcxHolding ------------------------------------------------------------------------------

holding = template(T.USDCX_HOLDING, lambda a: [a["admin"], a["owner"]], _lock_holders,
                   ensure=lambda a: dec(a["amount"]) > 0 and on_grid(dec(a["amount"]), 6),
                   interfaces=(T.HOLDING,))


def _unlocked(ctx, a) -> None:
    lock = a.get("lock")
    ctx.require(lock is None or ctx.ledger_time_ge(lock["expiresAt"]), "labs/AllocationLocked",
                expiresAt=lock["expiresAt"] if lock else "")


@holding.choice("UsdcxHolding_Split", lambda a, c: [a["owner"]])
def _split(ctx, a, c):
    _unlocked(ctx, a)
    part = require_amount(ctx, c["splitAmount"])
    have = dec(a["amount"])
    ctx.require(part < have, "labs/InsufficientCash", available=have, needed=part)
    first = ctx.create(T.USDCX_HOLDING, _holding(a["admin"], a["owner"], part))
    second = ctx.create(T.USDCX_HOLDING, _holding(a["admin"], a["owner"], have - part))
    return [first, second]


@holding.choice("UsdcxHolding_Merge", lambda a, c: [a["owner"]])
def _merge(ctx, a, c):
    _unlocked(ctx, a)
    total = dec(a["amount"])
    for cid in c.get("otherCids", []):
        h = ctx.fetch(cid, T.USDCX_HOLDING)
        ctx.require(h["owner"] == a["owner"] and h["admin"] == a["admin"] and h.get("lock") is None,
                    "labs/CashInputMismatch", owner=h["owner"])
        ctx.archive(cid, T.USDCX_HOLDING)
        total += dec(h["amount"])
    return ctx.create(T.USDCX_HOLDING, _holding(a["admin"], a["owner"], total))


# --- UsdcxAllocation (implements Allocation) ----------------------------------------------------

def _alloc_controllers(a, c):
    s = a["spec"]
    return parties([s["settlement"]["executor"], s["transferLeg"]["sender"], s["transferLeg"]["receiver"]])


allocation = template(T.USDCX_ALLOCATION, lambda a: [a["admin"], a["spec"]["transferLeg"]["sender"]],
                      lambda a: [a["spec"]["settlement"]["executor"], a["spec"]["transferLeg"]["receiver"]],
                      interfaces=(T.ALLOCATION,))


def _unlock_back(ctx, a) -> str:
    leg = a["spec"]["transferLeg"]
    ctx.archive(a["lockedCid"], T.USDCX_HOLDING)
    return ctx.create(T.USDCX_HOLDING, _holding(a["admin"], leg["sender"], dec(leg["amount"])))


@allocation.choice("Allocation_ExecuteTransfer", _alloc_controllers, interface=T.ALLOCATION)
def _execute(ctx, a, c):
    leg = a["spec"]["transferLeg"]
    ctx.archive(a["lockedCid"], T.USDCX_HOLDING)
    recv = ctx.create(T.USDCX_HOLDING, _holding(a["admin"], leg["receiver"], dec(leg["amount"])))
    return {"receiverHoldingCids": [recv], "meta": {}}


@allocation.choice("Allocation_Cancel", _alloc_controllers, interface=T.ALLOCATION)
def _cancel(ctx, a, c):
    _unlock_back(ctx, a)
    return None


@allocation.choice("Allocation_Withdraw", lambda a, c: [a["spec"]["transferLeg"]["sender"]], interface=T.ALLOCATION)
def _withdraw(ctx, a, c):
    settle_before = a["spec"]["settlement"]["settleBefore"]
    ctx.require(ctx.ledger_time_ge(settle_before), "labs/AllocationLocked", settleBefore=secs(settle_before))
    _unlock_back(ctx, a)
    return None


# --- UsdcxPreapproval (implements AnyPreapproval) -----------------------------------------------

preapproval = template(T.USDCX_PREAPPROVAL, lambda a: [a["admin"], a["receiver"]], lambda a: a.get("providers", []),
                       interfaces=(T.ANY_PREAPPROVAL,))


@preapproval.choice("UsdcxPreapproval_Receive", lambda a, c: [a["admin"]], consuming=False)
def _receive(ctx, a, c):
    """Runs with the preapproval's signatories (admin, receiver): may create the receiver's holding."""
    amount = require_amount(ctx, c["amount"])
    return ctx.create(T.USDCX_HOLDING, _holding(a["admin"], a["receiver"], amount))


@preapproval.choice("UsdcxPreapproval_Cancel", lambda a, c: [a["receiver"]])
def _cancel_preapproval(ctx, a, c):
    return None


def instrument(admin: str) -> dict:
    """``usdcxInstrumentId admin``."""
    return {"admin": admin, "id": "USDCx"}
