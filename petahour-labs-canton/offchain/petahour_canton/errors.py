"""Error vocabulary shared by the Daml contracts, the reference pool and the client.

Canton/Daml concept
-------------------
A Daml choice aborts with ``failWithStatus (FailureStatus errorId category message meta)``.
The participant returns that as a gRPC/JSON error carrying the ``errorId`` (``labs/...``),
a ``FailureCategory`` and a text map of metadata. The whole transaction is rolled back:
nothing partial is ever committed, which is why a Strict batch either applies every item or
none. ``LabsError`` is the Python image of such a failure; ``Rejection`` (in
``reference.pool``) is its soft form, used by Lenient batches to reject one item and go on.

Transport failures (contention, back-pressure, stale contract ids) are *not* business
errors: they come from Canton itself. ``RETRY`` maps each code to the client's action, per
the second table of BUILD_SPEC b.4.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Optional


class LabsError(Exception):
    """A ``labs/*`` failure (the Python image of a Daml ``failWithStatus``)."""

    def __init__(self, error_id: str, meta: Optional[Dict[str, str]] = None):
        if not error_id.startswith("labs/"):
            error_id = "labs/" + error_id
        self.error_id = error_id
        self.meta = {k: str(v) for k, v in (meta or {}).items()}
        super().__init__(f"{error_id} {self.meta}" if self.meta else error_id)

    @property
    def name(self) -> str:
        return self.error_id.split("/", 1)[1]

    @property
    def category(self) -> str:
        return CATEGORY.get(self.error_id, "failedPrecondition")

    @property
    def client_action(self) -> str:
        return CLIENT_ACTION.get(self.error_id, "drop")


class TransportError(Exception):
    """A Canton or HTTP-level failure: not a business rule, often retryable."""

    def __init__(self, code: str, http_status: Optional[int] = None, body: Optional[str] = None):
        self.code = code
        self.http_status = http_status
        self.body = body
        super().__init__(f"{code} (HTTP {http_status})")

    @property
    def action(self) -> "RetryRule":
        return retry_rule(self.code, self.http_status)


# --- labs/* table of BUILD_SPEC b.4: category (Daml FailureCategory) and client action -------
_INV, _PRE = "invalidArgument", "failedPrecondition"

_TABLE = [
    (["NotEligible"], _PRE, "do not retry; surface to compliance"),
    (["ZeroAmount"], _INV, "do not retry"),
    (["InsufficientLiquidity"], _PRE, "retry after liquidity changes; next batch"),
    (["InsufficientCollateral"], _PRE, "do not retry"),
    (["PositionHealthy"], _PRE, "drop the liquidation"),
    (["InvalidFee", "InvalidYield", "InvalidLicence"], _INV, "config error"),
    (["LicenceUnpaid"], _PRE, "top up the treasury, then retry"),
    (["StillHasValue"], _PRE, "drop"),
    (["BadExpiry", "NotAttested", "SkuMismatch", "ExceedsPhysicalCapacity"], _PRE, "drop"),
    (["ReceiptExpired", "WrongSku"], _PRE, "drop"),
    (["NonPositive", "DeviationTooLarge"], _INV, "publisher fixes the inputs"),
    (["DayNotIncreasing", "QuorumNotMet"], _PRE, "publisher fixes the inputs"),
    (["BadPrice", "StalePrice"], _PRE, "wait for a print; the emergency path applies"),
    (["ExceededMaxWithdraw", "ExceededMaxRedeem"], _PRE, "drop"),
    (["InsufficientShares"], _PRE, "drop"),
    (["InsufficientCollateralBalance", "InsufficientIdle", "FirstLossUnderflow", "InsufficientSupplyShares"], _PRE, "drop"),
    (["NotCurator", "NotTreasury"], _PRE, "drop"),
    (["AsOfNotIncreasing", "FutureAsOf", "StaleSubmission", "KeysetMismatch", "AttestationReplay", "BadValidity",
      "AttestationStale", "BailmentMismatch", "BucketMismatch", "GenerationStale", "FirstLossNotice", "FirstLossLocked",
      "SettleNotScheduled", "FirstLossTooThin", "AlreadyRegistered"], _PRE, "drop"),
    (["ScreeningNotClear", "InstitutionalOnly", "FrozenParty"], _PRE, "drop"),
    (["SeqMismatch"], _PRE, "batcher re-reads batchSeq; treat a committed duplicate as success"),
    (["LedgerTimeSkew", "TimeRegression"], _PRE, "re-stamp batchTime, then resubmit"),
    (["BatchOrderViolation", "BatchTooLarge", "DelegationInactive", "PoolMismatch"], _INV, "batcher bug; alert"),
    (["IntentExpired", "IntentQuotaExceeded", "IntentsPaused", "AllocationMismatch", "RequestedAtSkew", "BadDeadline",
      "SlippageExceeded", "AllocationLocked"], _PRE, "user resubmits"),
    (["ReserveMismatch", "TrancheSumMismatch", "NegativeState"], _PRE, "page on-call; pause pool"),
    (["MathOverflow", "MathDomain", "OffGrid"], _INV, "drop the item; alert if repeated"),
    (["EscapeNotOpen"], _PRE, "wait for grace"),
    (["CashInputMismatch", "InsufficientCash", "InsufficientTreasuryCash"], _PRE, "drop"),
]

CATEGORY: Dict[str, str] = {}
CLIENT_ACTION: Dict[str, str] = {}
for _names, _cat, _action in _TABLE:
    for _n in _names:
        CATEGORY["labs/" + _n] = _cat
        CLIENT_ACTION["labs/" + _n] = _action

# Invariant failures are hard in both modes: they abort the whole batch even when Lenient.
HARD_ERRORS = frozenset({"labs/ReserveMismatch", "labs/TrancheSumMismatch", "labs/NegativeState",
                         "labs/BatchOrderViolation", "labs/SeqMismatch", "labs/TimeRegression",
                         "labs/BatchTooLarge", "labs/LedgerTimeSkew"})


# --- Canton / transport retry map (BUILD_SPEC b.4, second table) -----------------------------
@dataclass(frozen=True)
class RetryRule:
    """What the client does with a transport error."""

    action: str                    # "backoff" | "refresh_bisect" | "read_seq" | "restamp" | "refresh_disclosures" | "map_labs" | "fail"
    base_ms: int = 250
    factor: int = 2
    cap_ms: int = 8_000
    max_tries: int = 8
    jitter: str = "full"
    note: str = ""

    def delays_ms(self) -> list:
        """The un-jittered backoff ceilings: 250, 500, ... capped at 8 s, one per retry."""
        if self.action != "backoff":
            return []
        return [min(self.cap_ms, self.base_ms * self.factor**i) for i in range(self.max_tries - 1)]


_BACKOFF = RetryRule("backoff", note="exponential backoff, full jitter")

RETRY: Dict[str, RetryRule] = {
    "LOCAL_VERDICT_LOCKED_CONTRACTS": _BACKOFF,
    "SEQUENCER_OVERLOADED": _BACKOFF,
    "PARTICIPANT_BACKPRESSURE": _BACKOFF,
    "HTTP_429": _BACKOFF,
    "HTTP_503": _BACKOFF,
    "CONTRACT_NOT_FOUND": RetryRule("refresh_bisect", note="refresh cids from the ACS; drop an item whose own cid is gone, else bisect"),
    "LOCAL_VERDICT_INACTIVE_CONTRACTS": RetryRule("refresh_bisect", note="as CONTRACT_NOT_FOUND"),
    "DUPLICATE_COMMAND": RetryRule("read_seq", note="wait, then read batchSeq; if advanced, success"),
    "SUBMISSION_ALREADY_IN_FLIGHT": RetryRule("read_seq", note="as DUPLICATE_COMMAND"),
    "LOCAL_VERDICT_LEDGER_TIME_OUT_OF_BOUND": RetryRule("restamp", note="re-stamp batchTime = floor(now) and resubmit"),
    "INVALID_LEDGER_TIME": RetryRule("restamp", note="as LOCAL_VERDICT_LEDGER_TIME_OUT_OF_BOUND"),
    "DISCLOSED_CONTRACTS_SYNCHRONIZER_ID_MISMATCH": RetryRule("refresh_disclosures", note="pin synchronizerId to the pool's synchronizer"),
    "PRESCRIBED_SYNCHRONIZER_ID_MISMATCH": RetryRule("refresh_disclosures", note="as above"),
    "DAML_INTERPRETATION_ERROR": RetryRule("map_labs", note="map the labs/* id through CATEGORY / CLIENT_ACTION"),
}


def retry_rule(code: str, http_status: Optional[int] = None) -> RetryRule:
    """The rule for a code; HTTP 429/503 back off even without a Canton code."""
    if code in RETRY:
        return RETRY[code]
    if code.endswith("_SYNCHRONIZER_ID_MISMATCH"):
        return RETRY["PRESCRIBED_SYNCHRONIZER_ID_MISMATCH"]
    if http_status in (429, 503):
        return RETRY[f"HTTP_{http_status}"]
    return RetryRule("fail", note="not retryable")
