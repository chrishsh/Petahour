"""The TCPI feed and the Labs oracle adapter (BUILD_SPEC b.2 ``TcpiFeed_Publish`` and b.7).

Canton/Daml concept
-------------------
Petahour core publishes the TCPI on its own ``TcpiFeed`` contract; Labs is only a *reader*
(an observer, or a party the contract is explicitly disclosed to). A Labs batch fetches the
feed and turns it into a ``Quote`` with ``quotePure``. Freshness is judged against ledger
time with ``isLedgerTimeLE (asOf + maxStaleness)``, a predicate the participant can prove
without exposing the exact time, so a stale price fails closed (``labs/StalePrice``).

``price36`` reproduces the Solidity ``TCPIPriceAdapter.price()``: the 8-decimal answer times
the 84% haircut, scaled to Morpho's 1e36 oracle base for 1e18-unit collateral.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Optional, Union

from ..atoms import answer_to_atoms
from ..config import BPS, PoolParams
from ..errors import LabsError
from .pool import Quote, Rejection


@dataclass(frozen=True)
class TcpiLatest:
    """``TcpiLatest``: the last accepted round."""

    round_id: int
    day: int
    as_of: int          # whole seconds
    answer: int         # 1e-8 atoms
    emergency: bool = False


@dataclass(frozen=True)
class OracleConfig:
    """``Labs.Oracle.OracleConfig`` (economic part)."""

    haircut_bps: int = 8_400
    max_staleness: int = 172_800
    expected_keyset_hash: Optional[str] = None

    @staticmethod
    def from_params(p: PoolParams, keyset_hash: Optional[str] = None) -> "OracleConfig":
        return OracleConfig(p.haircut_bps, p.max_staleness, keyset_hash)


def price36(answer_atoms: int, haircut_bps: int = 8_400) -> int:
    """``answerAtoms * haircutBps * 10^12`` (3.68 -> 3.0912e24)."""
    return answer_atoms * haircut_bps * 10**12


def price_per_hour(answer: Union[str, Decimal], haircut_bps: int = 8_400) -> Decimal:
    """``answer * haircutBps / 10000``, exact (3.68 -> 3.0912)."""
    return Decimal(str(answer)) * haircut_bps / BPS


def quote(cfg: OracleConfig, keyset_hash: Optional[str], latest: Optional[TcpiLatest], now: int) -> Union[Quote, Rejection]:
    """``quotePure``. Order: KeysetMismatch, BadPrice, StalePrice (meta age).
    The boundary ``age == maxStaleness`` is fresh (``isLedgerTimeLE`` is inclusive)."""
    if cfg.expected_keyset_hash is not None and keyset_hash != cfg.expected_keyset_hash:
        return Rejection("labs/KeysetMismatch", (("expected", cfg.expected_keyset_hash), ("got", str(keyset_hash))))
    if latest is None or latest.answer <= 0:
        return Rejection("labs/BadPrice")
    age = now - latest.as_of
    if age > cfg.max_staleness:
        return Rejection("labs/StalePrice", (("age", str(age)),))
    return Quote(latest.answer, latest.as_of, price36(latest.answer, cfg.haircut_bps), latest.emergency, latest.round_id)


def deviation_bps(prev_atoms: int, new_atoms: int) -> int:
    """``floor(|new - prev| * 10000 / prev)``."""
    return abs(new_atoms - prev_atoms) * BPS // prev_atoms


@dataclass
class TcpiFeed:
    """A ``TcpiFeed`` in memory: the checks of ``TcpiFeed_Publish`` in Daml order."""

    max_deviation_bps: int = 2_500
    latest: Optional[TcpiLatest] = None

    def publish(self, day: int, as_of: int, answer: Union[str, Decimal, int], emergency: bool, ledger_now: int,
                quorum: bool = True) -> TcpiLatest:
        """Apply one print or raise ``LabsError``. ``answer`` is Numeric 8 text or atoms (int).
        ``quorum`` is the result of the signature check (``crypto.canonical.quorum_ok``)."""
        a = answer if isinstance(answer, int) else answer_to_atoms(answer)
        l = self.latest
        if a <= 0:
            raise LabsError("labs/NonPositive", {"answer": str(a)})
        if l is not None and day <= l.day:
            raise LabsError("labs/DayNotIncreasing", {"last": str(l.day), "got": str(day)})
        if l is not None and as_of <= l.as_of:
            raise LabsError("labs/AsOfNotIncreasing", {"last": str(l.as_of), "got": str(as_of)})
        if as_of > ledger_now:
            raise LabsError("labs/FutureAsOf", {"asOf": str(as_of)})
        if ledger_now >= as_of + 3_600:
            raise LabsError("labs/StaleSubmission", {"asOf": str(as_of)})
        if not emergency and l is not None:
            bps = deviation_bps(l.answer, a)
            if bps > self.max_deviation_bps:
                raise LabsError("labs/DeviationTooLarge", {"bps": str(bps)})
        if not quorum:
            raise LabsError("labs/QuorumNotMet", {})
        self.latest = TcpiLatest((l.round_id + 1) if l else 1, day, as_of, a, emergency)
        return self.latest
