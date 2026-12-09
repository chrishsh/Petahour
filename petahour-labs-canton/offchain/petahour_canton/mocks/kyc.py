"""Mock KYC / sanctions screening that issues ledger-safe ``ScreeningResult`` contracts.

Canton/Daml concept
-------------------
Membership in Labs is **mandatory and credential-based** (BUILD_SPEC b.6, ADR SC-08). A screening
provider party creates a ``ScreeningResult`` (signatory: provider, observer: compliance). The
compliance officer then exercises ``Compliance_Issue``, which on-ledger refuses a result that is not
``Clear`` (``labs/ScreeningNotClear``), a non-institutional investor (``labs/InstitutionalOnly``),
and a Taiwan subject without the ``LEGAL-REVIEW:TW-VASA`` flag. The result is single use.

Privacy (ADR SC-09): a Canton contract is replicated to every stakeholder's participant and kept
for years, so **no personal data goes on the ledger**. The ledger sees only ``caseRef`` (the first
16 hex characters of ``sha256(name + "|" + party)``), the ISO country code, the investor class and
coded flags. The name stays in the provider's own case file (:attr:`MockKyc.case_file`).

Lists here are illustrative only: a fictional denied-party list and an illustrative subset of EAR
country groups. A real system consumes the official lists.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from ..config import START
from ..errors import LabsError
from ..ledger import templates as T
from ..ledger.api import CreateCommand, Submission
from ..ledger.values import time_text

#: Illustrative subset of EAR-restricted countries (demo only; not legal advice).
EAR_COUNTRIES = frozenset({"CN", "RU", "IR", "KP", "SY", "CU", "BY", "MM", "VE"})
#: Fictional entities, not real sanctions data.
DENIED_PARTIES = frozenset({"shadow compute trading ltd", "grey channel gpu brokers", "offshore relay hk ltd"})

TW_FLAG = "LEGAL-REVIEW:TW-VASA"
INSTITUTIONAL = "institutional"
INVESTOR_CLASSES = frozenset({"institutional", "professional", "retail"})

#: The exact field set of a ledger ``ScreeningResult`` (no name, no address, no documents).
LEDGER_FIELDS = ("provider", "compliance", "subject", "caseRef", "decision", "investorClass", "country",
                 "flags", "screenedAt")


def case_ref(name: str, party: str) -> str:
    """``sha256(name + "|" + party)[:16]``: an opaque reference the provider can resolve, nobody else."""
    return hashlib.sha256(f"{name}|{party}".encode("utf-8")).hexdigest()[:16]


@dataclass(frozen=True)
class ScreeningResult:
    """The ledger-safe outcome of one screening (the fields of the Daml ``ScreeningResult``)."""

    subject: str                 # the party id being screened
    caseRef: str
    decision: str                # "Clear" | "Review" | "Deny"
    investorClass: str
    country: str
    flags: Tuple[str, ...]
    screenedAt: int              # whole seconds

    def ledger_args(self, provider: str, compliance: str) -> dict:
        """Create arguments for ``Labs.Membership.ScreeningResult`` (exactly :data:`LEDGER_FIELDS`)."""
        return {"provider": provider, "compliance": compliance, "subject": self.subject, "caseRef": self.caseRef,
                "decision": self.decision, "investorClass": self.investorClass, "country": self.country,
                "flags": list(self.flags),
                "screenedAt": time_text(datetime.fromtimestamp(self.screenedAt, tz=timezone.utc))}

    def to_json(self) -> dict:
        return {"subject": self.subject, "caseRef": self.caseRef, "decision": self.decision,
                "investorClass": self.investorClass, "country": self.country, "flags": list(self.flags),
                "screenedAt": self.screenedAt}


def issue_preflight(result: ScreeningResult) -> None:
    """Python twin of the ``Compliance_Issue`` checks, in the Daml order.

    Raises ``labs/ScreeningNotClear`` (also for a TW subject without the review flag, as
    ``Labs.Membership`` does) or ``labs/InstitutionalOnly``.
    The ledger performs the same checks; this lets the caller fail fast without a round trip.
    """
    if result.decision != "Clear":
        raise LabsError("labs/ScreeningNotClear", {"decision": result.decision})
    if result.investorClass != INSTITUTIONAL:
        raise LabsError("labs/InstitutionalOnly", {"investorClass": result.investorClass})
    if result.country == "TW" and TW_FLAG not in result.flags:
        raise LabsError("labs/ScreeningNotClear", {"missingFlag": TW_FLAG})


@dataclass
class MockKyc:
    """The screening provider: ``screen`` decides, ``create_command`` puts the result on the ledger."""

    provider: Optional[str] = None                     # provider party id (for ledger commands)
    clock: Any = None                                  # optional callable -> now (seconds)
    case_file: Dict[str, dict] = field(default_factory=dict, repr=False)   # off-ledger PII, by caseRef

    def _now(self) -> int:
        return int(self.clock()) if callable(self.clock) else START

    def screen(self, name: str, party: str, country: str, investor_class: str = INSTITUTIONAL,
               screened_at: Optional[int] = None) -> ScreeningResult:
        """Screen one subject. Rules (BUILD_SPEC d.5):

        * EAR country or a denied-party name gives ``Deny`` (flags ``EAR-COUNTRY:<cc>`` /
          ``DENIED-PARTY``);
        * ``retail`` gives ``Clear`` (issuance then fails ``labs/InstitutionalOnly`` on-ledger);
        * ``TW`` gives ``Clear`` with flag ``LEGAL-REVIEW:TW-VASA``.
        """
        cc = (country or "").strip().upper()
        if len(cc) != 2 or not cc.isalpha():
            raise ValueError("country must be an ISO 3166-1 alpha-2 code")
        klass = (investor_class or "").strip().lower()
        if klass not in INVESTOR_CLASSES:
            raise ValueError(f"investor class must be one of {sorted(INVESTOR_CLASSES)}")
        flags: List[str] = []
        if name.strip().lower() in DENIED_PARTIES:
            flags.append("DENIED-PARTY")
        if cc in EAR_COUNTRIES:
            flags.append(f"EAR-COUNTRY:{cc}")
        decision = "Deny" if flags else "Clear"
        if decision == "Clear" and cc == "TW":
            flags.append(TW_FLAG)
        ref = case_ref(name, party)
        at = self._now() if screened_at is None else int(screened_at)
        self.case_file[ref] = {"name": name, "party": party, "country": cc, "investorClass": klass,
                               "decision": decision, "flags": list(flags), "screenedAt": at}
        return ScreeningResult(party, ref, decision, klass, cc, tuple(flags), at)

    def create_command(self, result: ScreeningResult, compliance: str,
                       provider: Optional[str] = None) -> CreateCommand:
        prov = provider or self.provider
        if not prov:
            raise ValueError("provider party required")
        return CreateCommand(T.SCREENING_RESULT, result.ledger_args(prov, compliance))

    def submit(self, ledger: Any, result: ScreeningResult, compliance: str,
               provider: Optional[str] = None) -> str:
        """Create the ``ScreeningResult`` as the provider; returns its contract id."""
        prov = provider or self.provider
        cmd = self.create_command(result, compliance, prov)
        tx = ledger.submit(Submission(act_as=[prov], commands=[cmd]))
        return tx.created_cid(T.SCREENING_RESULT)
