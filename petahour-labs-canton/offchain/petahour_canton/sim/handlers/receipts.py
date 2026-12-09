"""``Labs.Receipts`` (BUILD_SPEC b.8): GPU-hour warehouse receipts, capacity and pledges.

Canton/Daml concept
-------------------
A ``WarehouseReceipt`` is a *two-signatory* contract (registry ``labs-ops`` and the owner):
neither side can create, move or destroy it alone. Minting is a propose/approve flow:

1. the host creates a ``ReceiptMintRequest`` (its own signature);
2. the issuer, through ``IssuerDelegation`` (signed by ops), runs ``Issuer_ApproveMint``:
   the checks of ``reference.receipts.approve_mint`` (expiry, attestation, SKU, physical
   capacity, eligibility, bailment) and the ``CapacityRegistry`` update;
3. ``MintRequest_Fill`` creates the receipt: the host's authority comes from the request's
   signatory, ops' from the controller.

Pledging turns a receipt into a ``PledgedReceipt`` lien held for a loan position;
``Pledged_Release`` splits off the released hours and re-creates the remainder.
"""

from __future__ import annotations

from decimal import Decimal

from ...atoms import hours_to_atoms
from ...ledger import templates as T
from ...reference import receipts as RR
from . import template
from ._util import dec, secs
from .pool import eligible_at


def _hours18(x) -> str:
    return str(dec(x).quantize(Decimal("0.000000000000000001")))


passport_index = template(T.PASSPORT_INDEX, lambda a: [a["ops"]])


@passport_index.choice("PassportIndex_Register", lambda a, c: [a["ops"]])
def _register(ctx, a, c):
    pid = c["passportId"]
    ctx.require(pid not in a.get("registered", []), "labs/AlreadyRegistered", passportId=pid)
    index = ctx.create(T.PASSPORT_INDEX, dict(a, registered=sorted(set(a.get("registered", [])) | {pid})))
    cap = ctx.create(T.CAPACITY_REGISTRY, {"ops": a["ops"], "passportId": pid, "encumberedHours": "0",
                                           "receiptsIssued": 0})
    return [index, cap]


capacity_registry = template(T.CAPACITY_REGISTRY, lambda a: [a["ops"]])
bailment_record = template(T.BAILMENT_RECORD, lambda a: [a["custodian"]], lambda a: a.get("readers", []))
mint_request = template(T.RECEIPT_MINT_REQUEST, lambda a: [a["host"]], lambda a: [a["ops"]])


@mint_request.choice("MintRequest_Cancel", lambda a, c: [a["host"]])
def _cancel_request(ctx, a, c):
    return None


@mint_request.choice("MintRequest_Fill", lambda a, c: [a["ops"]])
def _fill_request(ctx, a, c):
    return ctx.create(T.WAREHOUSE_RECEIPT, {
        "registry": a["ops"], "owner": a["host"], "custodian": c["custodian"], "receiptId": c["receiptId"],
        "passportId": a["passportId"], "sku": a["sku"], "gpuHours": _hours18(a["gpuHours"]), "expiry": a["expiry"],
        "bailmentHash": c["bailmentHash"]})


issuer_delegation = template(T.ISSUER_DELEGATION, lambda a: [a["ops"]], lambda a: [a["issuer"]])


@issuer_delegation.choice("Issuer_ApproveMint", lambda a, c: [a["issuer"]], consuming=False)
def _approve_mint(ctx, a, c):
    ctx.require(bool(a.get("active", True)), "labs/DelegationInactive", issuer=a["issuer"])
    req = ctx.fetch(c["requestCid"], T.RECEIPT_MINT_REQUEST)
    cap = ctx.fetch(c["capacityCid"], T.CAPACITY_REGISTRY)
    pp = ctx.fetch(c["passportCid"], T.COMPUTE_PASSPORT)
    att = ctx.fetch(c["attestationCid"], T.POD_ATTESTATION)
    bail = ctx.fetch(c["bailmentCid"], T.BAILMENT_RECORD)
    host_ok = True
    if c.get("credentialCid") and c.get("freezeCid"):
        host_ok = eligible_at(ctx, req["host"], c["credentialCid"], c["freezeCid"])
    request = RR.MintRequest(req["host"], req["requestId"], req["passportId"], req["sku"],
                             hours_to_atoms(dec(req["gpuHours"])), secs(req["expiry"]))
    new_cap, minted = RR.approve_mint(
        request, RR.Passport(pp["passportId"], pp["host"], pp["sku"], int(pp["gpuCount"]), bool(pp.get("suspended"))),
        RR.Attestation(att["passportId"], secs(att["issuedAt"]), secs(att["validUntil"])),
        RR.CapacityRegistry(cap["passportId"], hours_to_atoms(dec(cap["encumberedHours"])), int(cap["receiptsIssued"])),
        RR.Bailment(bail["passportId"], bail["host"], hours_to_atoms(dec(bail["gpuHours"])), secs(bail["expiry"]),
                    bail.get("bailmentHash", "")),
        host_ok, ctx.now, c["receiptId"], a.get("mode", "Parity"))
    ctx.archive(c["capacityCid"], T.CAPACITY_REGISTRY)
    ctx.create(T.CAPACITY_REGISTRY, dict(cap, encumberedHours=_hours18(Decimal(new_cap.encumbered_hours) / 10**18),
                                         receiptsIssued=new_cap.receipts_issued))
    return ctx.exercise(c["requestCid"], "MintRequest_Fill", {"receiptId": c["receiptId"],
                                                              "custodian": bail["custodian"],
                                                              "bailmentHash": minted.bailment_hash},
                        T.RECEIPT_MINT_REQUEST)


warehouse_receipt = template(T.WAREHOUSE_RECEIPT, lambda a: [a["registry"], a["owner"]], lambda a: [a["custodian"]],
                             ensure=lambda a: dec(a["gpuHours"]) > 0)


@warehouse_receipt.choice("Receipt_OfferTransfer", lambda a, c: [a["owner"]], consuming=False)
def _offer(ctx, a, c):
    return ctx.create(T.RECEIPT_TRANSFER_OFFER, {"receipt": a, "receiptCid": ctx.self_cid, "newOwner": c["newOwner"]})


@warehouse_receipt.choice("Receipt_Split", lambda a, c: [a["owner"]])
def _split(ctx, a, c):
    part, have = dec(c["hours"]), dec(a["gpuHours"])
    ctx.require(0 < part < have, "labs/InsufficientCollateralBalance", hours=part, available=have)
    first = ctx.create(T.WAREHOUSE_RECEIPT, dict(a, receiptId=a["receiptId"] + "/1", gpuHours=_hours18(part)))
    second = ctx.create(T.WAREHOUSE_RECEIPT, dict(a, receiptId=a["receiptId"] + "/2", gpuHours=_hours18(have - part)))
    return [first, second]


receipt_offer = template(T.RECEIPT_TRANSFER_OFFER, lambda a: [a["receipt"]["registry"], a["receipt"]["owner"]],
                         lambda a: [a["newOwner"]])


@receipt_offer.choice("ReceiptOffer_Accept", lambda a, c: [a["newOwner"]])
def _accept(ctx, a, c):
    ctx.require(eligible_at(ctx, a["newOwner"], c["credentialCid"], c["freezeCid"]), "labs/NotEligible",
                who=a["newOwner"])
    ctx.archive(a["receiptCid"], T.WAREHOUSE_RECEIPT)
    return ctx.create(T.WAREHOUSE_RECEIPT, dict(a["receipt"], owner=a["newOwner"]))


@receipt_offer.choice("ReceiptOffer_Withdraw", lambda a, c: [a["receipt"]["owner"]])
def _withdraw(ctx, a, c):
    return None


pledged_receipt = template(T.PLEDGED_RECEIPT, lambda a: [a["registry"], a["owner"]], lambda a: [a["custodian"]])


@pledged_receipt.choice("Pledged_Release", lambda a, c: [a["registry"]])
def _release(ctx, a, c):
    hours, have = dec(c["hours"]), dec(a["gpuHours"])
    ctx.require(0 < hours <= have, "labs/InsufficientCollateralBalance", hours=hours, available=have)
    lot = {k: a[k] for k in ("receiptId", "passportId", "sku", "expiry", "bailmentHash", "custodian")}
    lot["hours"] = _hours18(hours)
    rest = ctx.create(T.PLEDGED_RECEIPT, dict(a, gpuHours=_hours18(have - hours))) if hours < have else None
    return [lot, rest]
