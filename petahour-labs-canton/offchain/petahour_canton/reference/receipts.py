"""Warehouse receipts: the capacity registry and ``Issuer_ApproveMint`` (BUILD_SPEC b.8).

Canton/Daml concept
-------------------
A GPU warehouse receipt is a claim on hours of a specific, attested machine. On EVM it is an
NFT that must be wrapped into an ERC-20 because Morpho only takes ERC-20 collateral. On
Canton a loan position can hold the receipts themselves (``PledgedReceipt``), so passport,
expiry and bailment provenance travel with the collateral and partial seizure splits a lien.

Minting is a *propose/accept* workflow: the host signs a ``ReceiptMintRequest``, the issuer
approves it through its ``IssuerDelegation``, and the resulting ``WarehouseReceipt`` is signed
by both registry and owner. The capacity registry makes over-issuance impossible: a passport
with N GPUs cannot back more GPU-hours than N x (expiry - now) / 3600, ever (encumbered hours
are never released, as in Solidity).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Optional, Tuple

from ..errors import LabsError


@dataclass(frozen=True)
class Passport:
    passport_id: str
    host: str
    sku: str
    gpu_count: int
    suspended: bool = False


@dataclass(frozen=True)
class Attestation:
    passport_id: str
    issued_at: int
    valid_until: int


@dataclass(frozen=True)
class CapacityRegistry:
    passport_id: str
    encumbered_hours: int = 0
    receipts_issued: int = 0


@dataclass(frozen=True)
class Bailment:
    passport_id: str
    host: str
    gpu_hours: int
    expiry: int
    bailment_hash: str = "bailment-001"


@dataclass(frozen=True)
class MintRequest:
    host: str
    request_id: str
    passport_id: str
    sku: str
    gpu_hours: int
    expiry: int


@dataclass(frozen=True)
class MintedReceipt:
    receipt_id: str
    owner: str
    passport_id: str
    sku: str
    gpu_hours: int
    expiry: int
    bailment_hash: str


def is_attested(passport: Passport, att: Attestation, t: int) -> bool:
    """``isAttested``: same passport, not suspended, and ``t <= validUntil``."""
    return att.passport_id == passport.passport_id and not passport.suspended and t <= att.valid_until


def physical_hours(gpu_count: int, mint_time: int, expiry: int) -> int:
    """``floor(gpuCount * (expiry - mintTime) / 3600)``."""
    return gpu_count * (expiry - mint_time) // 3_600


def approve_mint(request: MintRequest, passport: Passport, att: Attestation, capacity: CapacityRegistry,
                 bailment: Bailment, host_eligible: bool, mint_time: int, receipt_id: str,
                 mode: str = "Parity") -> Tuple[CapacityRegistry, MintedReceipt]:
    """The checks of ``Issuer_ApproveMint`` in Solidity order; raises ``LabsError``.

    1 BadExpiry, 2 NotAttested (Hardened: AttestationStale beyond 1 h), 3 SkuMismatch,
    4 ExceedsPhysicalCapacity (meta requested, available), 5 NotEligible (host),
    6 BailmentMismatch.
    """
    if request.expiry <= mint_time:
        raise LabsError("labs/BadExpiry", {"expiry": str(request.expiry)})
    if not is_attested(passport, att, mint_time):
        raise LabsError("labs/NotAttested", {"passportId": passport.passport_id})
    if mode == "Hardened" and mint_time - att.issued_at > 3_600:
        raise LabsError("labs/AttestationStale", {"age": str(mint_time - att.issued_at)})
    if passport.sku != request.sku:
        raise LabsError("labs/SkuMismatch", {"passport": passport.sku, "request": request.sku})
    physical = physical_hours(passport.gpu_count, mint_time, request.expiry)
    available = max(0, physical - capacity.encumbered_hours)
    if request.gpu_hours > available:
        raise LabsError("labs/ExceedsPhysicalCapacity",
                        {"requested": str(request.gpu_hours), "available": str(available)})
    if not host_eligible:
        raise LabsError("labs/NotEligible", {"who": request.host})
    if (bailment.passport_id != request.passport_id or bailment.host != request.host
            or bailment.gpu_hours < request.gpu_hours or bailment.expiry != request.expiry):
        raise LabsError("labs/BailmentMismatch", {"requestId": request.request_id})
    new_cap = replace(capacity, encumbered_hours=capacity.encumbered_hours + request.gpu_hours,
                      receipts_issued=capacity.receipts_issued + 1)
    receipt = MintedReceipt(receipt_id, request.host, request.passport_id, request.sku, request.gpu_hours,
                            request.expiry, bailment.bailment_hash)
    return new_cap, receipt
