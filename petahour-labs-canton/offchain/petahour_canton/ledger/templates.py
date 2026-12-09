"""Template and interface identifiers of every Petahour Labs package (BUILD_SPEC section b).

Canton/Daml concept
-------------------
A Daml template is identified by ``(package, module, entity)``. The JSON Ledger API v2
accepts two spellings of the package part:

* the **package id**, a SHA-256 of the compiled DALF (``9005ec09...:MockCash.Usdcx:UsdcxRules``).
  It changes whenever the code changes, so hard-coding it breaks on every rebuild;
* the **package-name reference** ``#<package-name>`` (``#petahour-labs-mockcash:MockCash.Usdcx:UsdcxRules``).
  The participant resolves it to the highest *vetted* version of that package. This is the
  form the PoC uses for commands and filters (BUILD_SPEC convention 5).

The ledger always *answers* with the package-id form plus a separate ``packageName`` field.
``normalize`` turns such an answer back into the ``#name`` form, so Python code can compare
an event's template with the constants below.

The constants cover every template and interface named in BUILD_SPEC section (b), including
those whose Daml modules a later build stage adds; a constant is only a name, so referring to
a template the participant does not know yet fails at submission time, not at import.
"""

from __future__ import annotations

from typing import Dict, Optional, Tuple


def tid(pkg: str, module: str, entity: str) -> str:
    """The package-name template id ``#pkg:Module:Entity``."""
    pkg = pkg[1:] if pkg.startswith("#") else pkg
    return f"#{pkg}:{module}:{entity}"


def parse_tid(template_id: str) -> Tuple[str, str, str]:
    """Split ``pkg:Module:Entity`` (either spelling) into its three parts.

    The package part never contains ``:``, the module path uses dots, so splitting on the
    first and last colon is unambiguous.
    """
    first, last = template_id.find(":"), template_id.rfind(":")
    if first <= 0 or last == first:
        raise ValueError(f"not a template id: {template_id!r}")
    return template_id[:first], template_id[first + 1:last], template_id[last + 1:]


def normalize(template_id: str, package_name: Optional[str] = None) -> str:
    """Map a ledger answer (package-id form) to the ``#package-name`` form.

    ``package_name`` comes from the event's ``packageName`` field. Without it the id is
    returned unchanged (a ``#name`` id is already normal).
    """
    if template_id.startswith("#") or not package_name:
        return template_id
    _, module, entity = parse_tid(template_id)
    return tid(package_name, module, entity)


def qualified_name(template_id: str) -> str:
    """``Module:Entity`` without the package part: equal for both spellings."""
    _, module, entity = parse_tid(template_id)
    return f"{module}:{entity}"


def same_template(a: str, b: str) -> bool:
    """True when two ids name the same template, ignoring how the package is spelled.

    Package ids and package names are not comparable without the participant, so this
    compares ``Module:Entity`` plus the package part only when both use the same spelling.
    """
    pa, pb = parse_tid(a)[0], parse_tid(b)[0]
    if pa.startswith("#") == pb.startswith("#") and pa != pb:
        return False
    return qualified_name(a) == qualified_name(b)


# --- package names (daml.yaml `name:`) --------------------------------------------------------
PKG_IFACE = "petahour-labs-iface"        # b.1 CIP-56-shaped interfaces
PKG_CORE_STUB = "petahour-core-stub"     # b.2 Petahour core (oracle, passports), read-only for Labs
PKG_MOCKCASH = "petahour-labs-mockcash"  # b.3 USDCx stand-in registry
PKG_LABS = "petahour-labs-core"          # b.4 to b.12 the Labs contracts
PKG_TEST = "petahour-labs-test"          # Daml Script tests (never uploaded by the PoC)

# --- b.1 interfaces (petahour-labs-iface) -----------------------------------------------------
HOLDING = tid(PKG_IFACE, "Labs.Iface.Holding", "Holding")
ALLOCATION = tid(PKG_IFACE, "Labs.Iface.Allocation", "Allocation")
CASH_REGISTRY = tid(PKG_IFACE, "Labs.Iface.Transfer", "CashRegistry")
ANY_PREAPPROVAL = tid(PKG_IFACE, "Labs.Iface.Transfer", "AnyPreapproval")

# --- b.2 Petahour core stub -------------------------------------------------------------------
TCPI_ROUND = tid(PKG_CORE_STUB, "Petahour.Oracle", "TcpiRound")
TCPI_FEED = tid(PKG_CORE_STUB, "Petahour.Oracle", "TcpiFeed")
COMPUTE_PASSPORT = tid(PKG_CORE_STUB, "Petahour.Passport", "ComputePassport")
ATTESTATION_STATE = tid(PKG_CORE_STUB, "Petahour.Passport", "AttestationState")
POD_ATTESTATION = tid(PKG_CORE_STUB, "Petahour.Passport", "PodAttestation")

# --- b.3 MockCash (USDCx) ---------------------------------------------------------------------
USDCX_RULES = tid(PKG_MOCKCASH, "MockCash.Usdcx", "UsdcxRules")
USDCX_HOLDING = tid(PKG_MOCKCASH, "MockCash.Usdcx", "UsdcxHolding")
USDCX_ALLOCATION = tid(PKG_MOCKCASH, "MockCash.Usdcx", "UsdcxAllocation")
USDCX_PREAPPROVAL = tid(PKG_MOCKCASH, "MockCash.Usdcx", "UsdcxPreapproval")

# --- b.5 Labs.Governance ----------------------------------------------------------------------
OPS_RULES = tid(PKG_LABS, "Labs.Governance", "OpsRules")
OPS_VOTE = tid(PKG_LABS, "Labs.Governance", "OpsVote")
BATCHER_DELEGATION = tid(PKG_LABS, "Labs.Governance", "BatcherDelegation")
MONITOR_DELEGATION = tid(PKG_LABS, "Labs.Governance", "MonitorDelegation")

# --- b.6 Labs.Membership ----------------------------------------------------------------------
SCREENING_RESULT = tid(PKG_LABS, "Labs.Membership", "ScreeningResult")
LABS_MEMBER = tid(PKG_LABS, "Labs.Membership", "LabsMember")
FREEZE_LIST = tid(PKG_LABS, "Labs.Membership", "FreezeList")
COMPLIANCE_DELEGATION = tid(PKG_LABS, "Labs.Membership", "ComplianceDelegation")

# --- b.7 Labs.Oracle --------------------------------------------------------------------------
ORACLE_CONFIG = tid(PKG_LABS, "Labs.Oracle", "OracleConfig")

# --- b.8 Labs.Receipts ------------------------------------------------------------------------
PASSPORT_INDEX = tid(PKG_LABS, "Labs.Receipts", "PassportIndex")
CAPACITY_REGISTRY = tid(PKG_LABS, "Labs.Receipts", "CapacityRegistry")
BAILMENT_RECORD = tid(PKG_LABS, "Labs.Receipts", "BailmentRecord")
RECEIPT_MINT_REQUEST = tid(PKG_LABS, "Labs.Receipts", "ReceiptMintRequest")
ISSUER_DELEGATION = tid(PKG_LABS, "Labs.Receipts", "IssuerDelegation")
WAREHOUSE_RECEIPT = tid(PKG_LABS, "Labs.Receipts", "WarehouseReceipt")
RECEIPT_TRANSFER_OFFER = tid(PKG_LABS, "Labs.Receipts", "ReceiptTransferOffer")
PLEDGED_RECEIPT = tid(PKG_LABS, "Labs.Receipts", "PledgedReceipt")

# --- b.9 Labs.Pool.* --------------------------------------------------------------------------
POOL_CONFIG = tid(PKG_LABS, "Labs.Pool.Config", "PoolConfig")
POOL_LEDGER = tid(PKG_LABS, "Labs.Pool.Ledger", "PoolLedger")
TREASURY_LEDGER = tid(PKG_LABS, "Labs.Pool.Ledger", "TreasuryLedger")
LOAN_POSITION = tid(PKG_LABS, "Labs.Pool.Position", "LoanPosition")
TRANCHE_HOLDING = tid(PKG_LABS, "Labs.Pool.Holding", "TrancheHolding")
HOLDING_TRANSFER_OFFER = tid(PKG_LABS, "Labs.Pool.Holding", "HoldingTransferOffer")
INTENT_FACTORY = tid(PKG_LABS, "Labs.Pool.Intent", "IntentFactory")
POOL_INTENT = tid(PKG_LABS, "Labs.Pool.Intent", "PoolIntent")
LICENCE_LEDGER = tid(PKG_LABS, "Labs.Pool.Snapshot", "LicenceLedger")
CURATOR_FEE_LEDGER = tid(PKG_LABS, "Labs.Pool.Snapshot", "CuratorFeeLedger")
POOL_SNAPSHOT = tid(PKG_LABS, "Labs.Pool.Snapshot", "PoolSnapshot")

# --- b.11 Labs.Reserve, b.12 Labs.Liquidation -------------------------------------------------
RESERVE_ATTESTATION = tid(PKG_LABS, "Labs.Reserve", "ReserveAttestation")
LIQUIDATION_OPPORTUNITY = tid(PKG_LABS, "Labs.Liquidation", "LiquidationOpportunity")
STANDING_BID = tid(PKG_LABS, "Labs.Liquidation", "StandingBid")

#: Every interface of section (b), by entity name.
INTERFACES: Dict[str, str] = {parse_tid(t)[2]: t for t in (HOLDING, ALLOCATION, CASH_REGISTRY, ANY_PREAPPROVAL)}

#: Every template of section (b), by entity name (b.10 Labs.Treasury has no template of its own).
TEMPLATES: Dict[str, str] = {
    parse_tid(v)[2]: v
    for k, v in dict(globals()).items()
    if k.isupper() and isinstance(v, str) and v.startswith("#") and v not in INTERFACES.values()
}

#: Package that must be uploaded (and vetted) before a template of it can be used, in
#: dependency order: iface and core-stub first, then mockcash and core.
UPLOAD_ORDER = (PKG_IFACE, PKG_CORE_STUB, PKG_MOCKCASH, PKG_LABS)
