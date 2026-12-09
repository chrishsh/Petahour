"""Mock warehouse custodian: records GPU time held in bailment (``BailmentRecord``).

What is modelled
----------------
A warehouse receipt is only as good as the custodian standing behind it. Before Labs issues a
receipt for a host's GPU-hours, an independent custodian (here at data centre ``TPE-DC1``) records
that the capacity is held **in bailment** for the receipt's life (BUILD_SPEC b.8).

Canton/Daml concept
-------------------
``BailmentRecord`` is signed by the custodian alone; the host and Labs ops only observe it
(``readers``). Because the record carries the custodian's signature, ``Issuer_ApproveMint`` can
trust its passport, host, hours and expiry (``labs/BailmentMismatch`` otherwise) without asking the
custodian again. The ``bailmentHash`` (sha256 of the canonical JSON of the bailment terms) is copied
into every receipt and pledged lot, so any later holder can match a receipt to the custodian's
off-ledger file.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, List, Optional, Sequence, Union

from ..ledger import templates as T
from ..ledger.api import CreateCommand, Submission
from ..ledger.values import time_text

DEFAULT_LOCATION = "TPE-DC1"
TimeLike = Union[int, datetime]


def _time_text(t: TimeLike) -> str:
    if isinstance(t, datetime):
        return time_text(t)
    return time_text(datetime.fromtimestamp(int(t), tz=timezone.utc))


def canonical_bailment_json(passport_id: str, host: str, gpu_hours: int, expiry: TimeLike, location: str) -> str:
    """Sorted keys, no spaces, UTF-8; ``expiry`` as the Daml ``Time`` text (UTC, ``Z``)."""
    doc = {"passportId": passport_id, "host": host, "gpuHours": int(gpu_hours), "expiry": _time_text(expiry),
           "location": location}
    return json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def bailment_hash(passport_id: str, host: str, gpu_hours: int, expiry: TimeLike, location: str = DEFAULT_LOCATION) -> str:
    return hashlib.sha256(canonical_bailment_json(passport_id, host, gpu_hours, expiry, location)
                          .encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Bailment:
    """The custodian's terms for one block of GPU time."""

    passport_id: str
    host: str
    gpu_hours: int
    expiry: str                      # Daml Time text
    location: str
    bailment_hash: str

    def ledger_args(self, custodian: str, readers: Sequence[str]) -> dict:
        return {"custodian": custodian, "readers": list(readers), "passportId": self.passport_id, "host": self.host,
                "gpuHours": self.gpu_hours, "expiry": self.expiry, "bailmentHash": self.bailment_hash,
                "location": self.location}

    def to_json(self) -> dict:
        return {"passportId": self.passport_id, "host": self.host, "gpuHours": self.gpu_hours, "expiry": self.expiry,
                "location": self.location, "bailmentHash": self.bailment_hash}


@dataclass
class MockCustodian:
    """Creates ``BailmentRecord`` contracts for a custodian party (location ``TPE-DC1``)."""

    party: Optional[str] = None
    location: str = DEFAULT_LOCATION
    book: List[Bailment] = field(default_factory=list, repr=False)     # the custodian's own register

    def bail(self, passport_id: str, host: str, gpu_hours: int, expiry: TimeLike,
             now: Optional[int] = None) -> Bailment:
        """Record a bailment. ``gpu_hours`` must be a positive whole number; ``expiry`` after ``now``."""
        if int(gpu_hours) != gpu_hours or int(gpu_hours) <= 0:
            raise ValueError("gpuHours must be a positive whole number")
        if now is not None and not isinstance(expiry, datetime) and int(expiry) <= now:
            raise ValueError("expiry must be in the future")
        b = Bailment(passport_id, host, int(gpu_hours), _time_text(expiry), self.location,
                     bailment_hash(passport_id, host, int(gpu_hours), expiry, self.location))
        self.book.append(b)
        return b

    def create_command(self, bailment: Bailment, readers: Sequence[str], custodian: Optional[str] = None) -> CreateCommand:
        who = custodian or self.party
        if not who:
            raise ValueError("custodian party required")
        return CreateCommand(T.BAILMENT_RECORD, bailment.ledger_args(who, readers))

    def submit(self, ledger: Any, bailment: Bailment, readers: Sequence[str], custodian: Optional[str] = None) -> str:
        """Create the ``BailmentRecord`` as the custodian; returns its contract id."""
        who = custodian or self.party
        tx = ledger.submit(Submission(act_as=[who], commands=[self.create_command(bailment, readers, who)]))
        return tx.created_cid(T.BAILMENT_RECORD)
