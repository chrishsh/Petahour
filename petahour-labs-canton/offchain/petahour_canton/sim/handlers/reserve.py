"""``Labs.Reserve`` (BUILD_SPEC b.11): the daily proof-of-reserve attestation.

Canton/Daml concept
-------------------
The registry admin (or the custodian) signs a ``ReserveAttestation`` comparing the USDCx
holdings owned by ``labs-ops`` with what the pools claim; ``labs-ops`` observes it. It has no
choices: it is an immutable, signed statement, archived only by its signatory.
"""

from __future__ import annotations

from ...ledger import templates as T
from . import template

reserve_attestation = template(T.RESERVE_ATTESTATION, lambda a: [a["attestor"]], lambda a: [a["ops"]])
