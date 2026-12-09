"""The TCPI engine and the 2-of-3 signing federation (mock of the Petahour price oracle).

Canton/Daml concept
-------------------
On Canton the oracle is not a contract anybody can write to. ``petahour-oracle`` owns a
``TcpiFeed`` contract (BUILD_SPEC b.2) and publishes a round by exercising ``TcpiFeed_Publish``.
The choice body re-checks the economics (strictly later day and asOf, 25% move limit unless the
round is flagged emergency, asOf within an hour of ledger time) and verifies **2-of-3 secp256k1
signatures** over a canonical text message *during Daml interpretation*
(``DA.Crypto.Text.secp256k1``). So a compromised publisher key alone cannot move the price:
it also needs two of the three federation keys (ADR SC-04, SC-05).

This module is the off-ledger half of that design:

* :class:`TcpiEngine` turns physically settled trades into a daily print: prices are winsorized to
  +/-10% of the volume-weighted median (a wash trade at 3x cannot drag the print), then a VWAP
  rounded half-even to 8 decimals (``Numeric 8``). A print needs 500 GPU-hours of trailing 30-day
  volume, otherwise the previous answer is carried forward (``carried=True``); before any print
  exists the cost-model seed (US$3.68) is used. Non-emergency moves above 25% are refused
  locally with the same error id the ledger would give (``labs/DeviationTooLarge``).
* :class:`FederationSigner` and :class:`Federation` hold the three **demo** keys (derived from
  the public seeds of BUILD_SPEC c.3, demo only) and sign the canonical message of
  ``crypto.canonical``. Each signer independently recomputes the inputs hash from the trades
  before signing (a signer never signs numbers it cannot reproduce).
* :func:`publish` builds the ``TcpiFeed_Publish`` exercise and submits it through any
  ``LedgerApi`` (the simulator or the JSON Ledger API client).

Parity note: the EVM PoC's sunset is one-way (cost seed until the first 500 GPU-h window). Here
every print re-checks the trailing volume, as BUILD_SPEC d.5 says; below the threshold the last
answer is carried forward, so the index still never returns to the cost seed once it has left it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import ROUND_FLOOR, ROUND_HALF_EVEN, Decimal
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple, Union

from ..atoms import answer_to_atoms
from ..crypto.canonical import (Keyset, attestation_message, inputs_hash, keyset_hash, methodology_hash, micros,
                                quorum_ok, tcpi_message)
from ..crypto.secp import Signer
from ..errors import LabsError
from ..ledger import templates as T
from ..ledger.api import CreateCommand, ExerciseCommand, Submission, TxResult
from ..ledger.values import time_text
from ..reference.oracle import deviation_bps
from .silicon_data import SiliconDataFeed

METHODOLOGY = "TCPI-v0.2-PoC"
DEFAULT_UNIVERSE = "petahour-poc"
DEFAULT_INDEX = "TCPI-B200"
COST_SEED = Decimal("3.68")            # cost-model seed, USD per B200 GPU-hour (report, NT$31)
SUNSET_VOLUME = Decimal(500)           # GPU-hours of trailing 30-day volume needed for a fresh print
WINDOW_DAYS = 30
WINSOR_BAND = Decimal("0.10")
MAX_MOVE_BPS = 2_500
DEMO_NOTE = "demo only: federation keys derived from the public seeds of BUILD_SPEC c.3"

Q8 = Decimal("0.00000001")
TimeLike = Union[int, datetime]


# --- trades and the winsorized VWAP --------------------------------------------------------------

@dataclass(frozen=True)
class Trade:
    """One physically settled trade: ``gpu_hours`` delivered at ``price`` USD per GPU-hour."""

    trade_id: str
    gpu_hours: Decimal
    price: Decimal

    @staticmethod
    def of(x: Any) -> "Trade":
        """Accept a ``Trade``, a ``[tradeId, gpuHours, price]`` row or a dict with those keys."""
        if isinstance(x, Trade):
            return x
        if isinstance(x, Mapping):
            tid = x.get("tradeId", x.get("trade_id"))
            hours = x.get("gpuHours", x.get("gpu_hours"))
            return Trade(str(tid), Decimal(str(hours)), Decimal(str(x["price"])))
        tid, hours, price = x
        return Trade(str(tid), Decimal(str(hours)), Decimal(str(price)))

    def row(self) -> list:
        """The ``[tradeId, gpuHours, price]`` row hashed into ``inputsHash`` (c.3)."""
        return [self.trade_id, float(self.gpu_hours), float(self.price)]


def weighted_median(trades: Sequence[Trade]) -> Decimal:
    """The price at which half the volume traded below and half above.

    An exact half-volume split returns the midpoint of the two neighbouring prices (EVM parity).
    """
    if not trades:
        raise ValueError("no trades")
    ordered = sorted(trades, key=lambda t: (t.price, t.trade_id))
    half = sum((t.gpu_hours for t in ordered), Decimal(0)) / 2
    running = Decimal(0)
    for i, t in enumerate(ordered):
        running += t.gpu_hours
        if running == half and i + 1 < len(ordered):
            return (t.price + ordered[i + 1].price) / 2
        if running >= half:
            return t.price
    return ordered[-1].price


def winsorize(trades: Sequence[Trade], band: Decimal = WINSOR_BAND) -> List[Trade]:
    """Clamp each price to ``median x (1 +/- band)``. Volumes are kept: an outlier still counts
    as volume, it just cannot pull the price beyond the band."""
    med = weighted_median(trades)
    low, high = med * (1 - band), med * (1 + band)
    return [Trade(t.trade_id, t.gpu_hours, min(max(t.price, low), high)) for t in trades]


def vwap(trades: Sequence[Trade]) -> Decimal:
    """Volume-weighted average price, rounded half-even to 8 dp (a Daml ``Numeric 8``)."""
    volume = sum((t.gpu_hours for t in trades), Decimal(0))
    if volume <= 0:
        raise ValueError("no volume")
    total = sum((t.gpu_hours * t.price for t in trades), Decimal(0))
    return (total / volume).quantize(Q8, rounding=ROUND_HALF_EVEN)


def winsorized_vwap(trades: Sequence[Trade], band: Decimal = WINSOR_BAND) -> Decimal:
    return vwap(winsorize(trades, band))


# --- prints ----------------------------------------------------------------------------------------

@dataclass(frozen=True)
class TcpiPrint:
    """A candidate round, before signatures. ``fields()`` is the canonical-message input."""

    universe_id: str
    index_id: str
    day: int
    as_of_us: int
    answer: Decimal                     # 8 dp
    volume_gpu_hours: int               # whole GPU-hours behind this print (inputs)
    methodology_hash: str
    inputs_hash: str
    emergency: bool
    basis: str                          # VWAP | CARRIED-FORWARD | COST-MODEL-SEED | MANUAL
    carried: bool = False
    trades: Tuple[Trade, ...] = ()
    trailing_volume: Decimal = Decimal(0)
    sanity: Optional[dict] = None

    def fields(self) -> dict:
        return {"universeId": self.universe_id, "indexId": self.index_id, "day": self.day,
                "asOfMicros": self.as_of_us, "answer": format(self.answer.quantize(Q8), "f"),
                "volumeGpuHours": self.volume_gpu_hours, "methodologyHash": self.methodology_hash,
                "inputsHash": self.inputs_hash, "emergency": self.emergency}

    @property
    def answer_atoms(self) -> int:
        return answer_to_atoms(self.answer.quantize(Q8))


def _as_of_us(t: TimeLike) -> int:
    return micros(t)


class TcpiEngine:
    """Daily prints for one index (BUILD_SPEC d.5).

    Usage: ``add_trades(day, rows)`` as trades settle, then ``compute(day, as_of)`` gives a
    candidate :class:`TcpiPrint`. The engine only moves forward when a print is **committed**
    (``commit``), which :func:`publish` does after the ledger accepted the round: a round the
    ledger refused never becomes the base of the next 25% check.
    """

    def __init__(self, index_id: str = DEFAULT_INDEX, universe_id: str = DEFAULT_UNIVERSE, *,
                 seed_answer: Decimal = COST_SEED, sunset_volume: Decimal = SUNSET_VOLUME,
                 window_days: int = WINDOW_DAYS, max_move_bps: int = MAX_MOVE_BPS, band: Decimal = WINSOR_BAND,
                 methodology: str = METHODOLOGY, reference: Optional[SiliconDataFeed] = None):
        self.index_id = index_id
        self.universe_id = universe_id
        self.seed_answer = Decimal(seed_answer)
        self.sunset_volume = Decimal(sunset_volume)
        self.window_days = window_days
        self.max_move_bps = max_move_bps
        self.band = Decimal(band)
        self.methodology_hash = methodology_hash(methodology)
        self.reference = reference
        self.trades_by_day: Dict[int, List[Trade]] = {}
        self._ids: set = set()
        self.last: Optional[TcpiPrint] = None
        self.history: List[TcpiPrint] = []

    # -- inputs -------------------------------------------------------------------------------------
    def add_trades(self, day: int, rows: Iterable[Any]) -> int:
        """Record settled trades of ``day``. Duplicate trade ids and non-positive values are refused."""
        trades = [Trade.of(r) for r in rows]
        if len({t.trade_id for t in trades}) != len(trades):
            raise ValueError("duplicate trade id in one submission")
        for t in trades:
            if t.trade_id in self._ids:
                raise ValueError(f"duplicate trade id {t.trade_id}")
            if t.gpu_hours <= 0 or t.price <= 0:
                raise ValueError(f"trade {t.trade_id}: hours and price must be > 0")
        for t in trades:
            self._ids.add(t.trade_id)
        self.trades_by_day.setdefault(day, []).extend(trades)
        return len(trades)

    def trailing_volume(self, day: int) -> Decimal:
        """GPU-hours settled in the window ``(day - window_days, day]``."""
        return sum((t.gpu_hours for d, ts in self.trades_by_day.items()
                    if day - self.window_days < d <= day for t in ts), Decimal(0))

    def _since_last(self, day: int) -> List[Trade]:
        first = self.last.day + 1 if self.last else min(self.trades_by_day, default=day)
        first = max(first, day - self.window_days + 1)       # never older than the volume window
        return [t for d in sorted(self.trades_by_day) if first <= d <= day for t in self.trades_by_day[d]]

    # -- one print ----------------------------------------------------------------------------------
    def compute(self, day: int, as_of: TimeLike, *, emergency: bool = False,
                answer: Optional[Union[str, Decimal]] = None) -> TcpiPrint:
        """The candidate print for ``day`` (not committed).

        ``answer`` forces a value (scenario prints such as the S6 crash, basis MANUAL); the local
        checks still apply. Raises ``LabsError`` for the checks the ledger would also fail:
        ``DayNotIncreasing``, ``AsOfNotIncreasing``, ``NonPositive``, ``DeviationTooLarge``.
        """
        as_us = _as_of_us(as_of)
        last = self.last
        if last is not None and day <= last.day:
            raise LabsError("labs/DayNotIncreasing", {"last": last.day, "got": day})
        if last is not None and as_us <= last.as_of_us:
            raise LabsError("labs/AsOfNotIncreasing", {"last": last.as_of_us // 1_000_000, "got": as_us // 1_000_000})
        trailing = self.trailing_volume(day)
        inputs: List[Trade] = self._since_last(day)
        carried = False
        if answer is not None:
            value, basis = Decimal(str(answer)).quantize(Q8, rounding=ROUND_HALF_EVEN), "MANUAL"
        elif trailing < self.sunset_volume or not inputs:
            inputs = []
            if last is not None:
                value, basis, carried = last.answer, "CARRIED-FORWARD", True
            else:
                value, basis = self.seed_answer.quantize(Q8), "COST-MODEL-SEED"
        else:
            value, basis = winsorized_vwap(inputs, self.band), "VWAP"
        if value <= 0:
            raise LabsError("labs/NonPositive", {"answer": str(value)})
        if last is not None and not emergency:
            bps = deviation_bps(last.answer_atoms, answer_to_atoms(value))
            if bps > self.max_move_bps:
                raise LabsError("labs/DeviationTooLarge", {"bps": bps})
        volume = sum((t.gpu_hours for t in inputs), Decimal(0)).to_integral_value(rounding=ROUND_FLOOR)
        sanity = self.reference.sanity_check(self.index_id, value) if self.reference else None
        return TcpiPrint(self.universe_id, self.index_id, day, as_us, value, int(volume), self.methodology_hash,
                         inputs_hash([t.row() for t in inputs]), bool(emergency), basis, carried, tuple(inputs),
                         trailing, sanity)

    def commit(self, p: TcpiPrint) -> None:
        """Make ``p`` the base of the next print (call after the ledger accepted it)."""
        self.last = p
        self.history.append(p)


# --- the federation --------------------------------------------------------------------------------

class SignerRefusal(Exception):
    """A federation member refused to sign (it could not reproduce the round)."""


class FederationSigner:
    """One federation member: a demo secp256k1 key (``crypto.secp.Signer``, c.3 seed ``i``).

    In production each member is an independent organisation with its own key in its own KMS;
    here the three keys live in one process (documented PoC limitation).
    """

    def __init__(self, index: int, scalar: Optional[int] = None):
        self.index = index
        self._signer = Signer(index, scalar)

    def spki_hex(self) -> str:
        return self._signer.spki_hex()

    def sign_message(self, msg_text: str) -> str:
        """ECDSA-SHA256 over the UTF-8 message, DER, low-S (what ``DA.Crypto.Text.secp256k1`` checks)."""
        return self._signer.sign(msg_text)

    def check_round(self, fields: dict, trades: Optional[Iterable[Any]] = None,
                    methodology: str = METHODOLOGY) -> None:
        """Independent checks before signing: the methodology hash, and (when the trades are
        supplied) that ``inputsHash`` is the hash of exactly those trades."""
        if fields["methodologyHash"] != methodology_hash(methodology):
            raise SignerRefusal(f"signer {self.index}: unknown methodology hash")
        if trades is not None:
            rows = [Trade.of(t).row() for t in trades]
            if inputs_hash(rows) != fields["inputsHash"]:
                raise SignerRefusal(f"signer {self.index}: inputsHash does not match the trades")


@dataclass(frozen=True)
class SignedRound:
    """A print plus its federation signatures: everything ``TcpiFeed_Publish`` needs."""

    print: TcpiPrint
    message: str
    sigs: Tuple[Tuple[int, str], ...]

    @property
    def fields(self) -> dict:
        return self.print.fields()

    def to_json(self) -> dict:
        f = self.fields
        return {**f, "basis": self.print.basis, "carried": self.print.carried, "message": self.message,
                "sigs": [[i, s] for i, s in self.sigs], "sanity": self.print.sanity}


class Federation:
    """The 2-of-3 federation behind a ``Keyset`` (BUILD_SPEC b.2).

    ``signers`` are c.3 seed indexes; signature indexes in ``sigs`` are **positions in the keyset**
    (equal to the seed index for the default ``[0, 1, 2]``). ``sign_round`` returns the signatures
    in strictly ascending index order, as ``quorumOk`` requires.
    """

    def __init__(self, signers: Sequence[int] = (0, 1, 2), threshold: int = 2, keyset_id: str = "tcpi-fed-v1"):
        if not 1 <= threshold <= len(signers):
            raise ValueError("threshold must be between 1 and the number of signers")
        self.members = [FederationSigner(i) for i in signers]
        self.keyset = Keyset(keyset_id, tuple(m.spki_hex() for m in self.members), threshold)

    @classmethod
    def for_attestation(cls, signers: Sequence[int] = (0, 1, 2), threshold: int = 2) -> "Federation":
        """The same three keys under the attestation keyset id (``attest-fed-v1``, c.3 vectors)."""
        return cls(signers, threshold, "attest-fed-v1")

    @property
    def keyset_hash(self) -> str:
        return keyset_hash(self.keyset)

    @property
    def threshold(self) -> int:
        return self.keyset.threshold

    # -- messages -----------------------------------------------------------------------------------
    def tcpi_message(self, fields: dict) -> str:
        return tcpi_message(fields, self.keyset_hash)

    def attestation_message(self, fields: dict) -> str:
        return attestation_message(fields, self.keyset_hash)

    # -- signing ------------------------------------------------------------------------------------
    def _indexes(self, signers: Sequence[int]) -> List[int]:
        idx = sorted(int(i) for i in signers)
        if len(set(idx)) != len(idx):
            raise ValueError("duplicate signer index")
        for i in idx:
            if not 0 <= i < len(self.members):
                raise ValueError(f"signer index {i} not in the keyset")
        return idx

    def _sign(self, message: str, signers: Sequence[int]) -> List[Tuple[int, str]]:
        return [(i, self.members[i].sign_message(message)) for i in self._indexes(signers)]

    def sign_round(self, fields: dict, signers: Sequence[int] = (0, 2),
                   trades: Optional[Iterable[Any]] = None) -> List[Tuple[int, str]]:
        """Each chosen member checks the round, then signs the canonical TCPI message."""
        rows = list(trades) if trades is not None else None
        for i in self._indexes(signers):
            self.members[i].check_round(fields, rows)
        return self._sign(self.tcpi_message(fields), signers)

    def sign_attestation(self, fields: dict, signers: Sequence[int] = (0, 2)) -> List[Tuple[int, str]]:
        return self._sign(self.attestation_message(fields), signers)

    def sign_print(self, p: TcpiPrint, signers: Sequence[int] = (0, 2)) -> SignedRound:
        fields = p.fields()
        sigs = self.sign_round(fields, signers, trades=p.trades)
        return SignedRound(p, self.tcpi_message(fields), tuple(sigs))

    # -- verification (the Python twin of the on-ledger quorumOk) -----------------------------------
    def verify_round(self, fields: dict, sigs: Sequence[Sequence]) -> bool:
        return quorum_ok(self.tcpi_message(fields), [tuple(s) for s in sigs], self.keyset)

    def verify_attestation(self, fields: dict, sigs: Sequence[Sequence]) -> bool:
        return quorum_ok(self.attestation_message(fields), [tuple(s) for s in sigs], self.keyset)


# --- ledger commands -------------------------------------------------------------------------------

def _time(us: int) -> str:
    return time_text(datetime.fromtimestamp(us // 1_000_000, tz=timezone.utc).replace(microsecond=us % 1_000_000))


def create_feed_command(publisher: str, readers: Sequence[str], federation: Federation,
                        index_id: str = DEFAULT_INDEX, universe_id: str = DEFAULT_UNIVERSE,
                        max_deviation_bps: int = MAX_MOVE_BPS) -> CreateCommand:
    """Create a ``TcpiFeed`` (``latest = None``). Only the publisher signs it; ``readers``
    (Labs, liquidators) observe it and therefore see every round's successor feed."""
    return CreateCommand(T.TCPI_FEED, {"publisher": publisher, "readers": list(readers), "indexId": index_id,
                                       "universeId": universe_id, "keyset": federation.keyset.to_json(),
                                       "maxDeviationBps": max_deviation_bps, "latest": None})


def publish_command(feed_cid: str, signed: SignedRound) -> ExerciseCommand:
    """The ``TcpiFeed_Publish`` exercise for a signed round. Values are native Python types,
    encoded by ``ledger.values`` for the JSON API and read directly by the simulator."""
    p = signed.print
    return ExerciseCommand(T.TCPI_FEED, feed_cid, "TcpiFeed_Publish", {
        "day": p.day, "asOf": _time(p.as_of_us), "answer": p.answer.quantize(Q8),
        "volumeGpuHours": p.volume_gpu_hours, "methodologyHash": p.methodology_hash, "inputsHash": p.inputs_hash,
        "emergency": p.emergency, "sigs": [(i, s) for i, s in signed.sigs]})


@dataclass
class Published:
    """Result of :func:`publish`: the successor feed, the new round and the raw transaction."""

    feed_cid: str
    round_cid: str
    tx: TxResult
    signed: Optional[SignedRound] = field(repr=False, default=None)


def publish(ledger: Any, publisher: str, feed_cid: str, signed: SignedRound, *,
            engine: Optional[TcpiEngine] = None, command_id: Optional[str] = None) -> Published:
    """Submit ``TcpiFeed_Publish`` as ``publisher``; on success commit the print to ``engine``.

    A ``labs/*`` refusal (``LabsError``) propagates and the engine is left unchanged.
    """
    sub = Submission(act_as=[publisher], commands=[publish_command(feed_cid, signed)])
    if command_id:
        sub.command_id = command_id
    tx = ledger.submit(sub)
    if engine is not None:
        engine.commit(signed.print)
    return Published(tx.created_cid(T.TCPI_FEED), tx.created_cid(T.TCPI_ROUND), tx, signed)


class TcpiDesk:
    """Engine plus federation: closes a day into a signed round (used by ``World`` and the HTTP facade)."""

    def __init__(self, engine: Optional[TcpiEngine] = None, federation: Optional[Federation] = None,
                 signers: Sequence[int] = (0, 2)):
        self.engine = engine or TcpiEngine()
        self.federation = federation or Federation()
        self.signers = tuple(signers)
        self.rounds: List[SignedRound] = []

    def close_day(self, day: int, as_of: TimeLike, *, emergency: bool = False,
                  answer: Optional[Union[str, Decimal]] = None, signers: Optional[Sequence[int]] = None,
                  commit: bool = False) -> SignedRound:
        """Compute and sign the print of ``day``. ``commit=True`` also advances the engine (for
        callers without a ledger, such as the HTTP facade); otherwise :func:`publish` commits."""
        p = self.engine.compute(day, as_of, emergency=emergency, answer=answer)
        signed = self.federation.sign_print(p, signers or self.signers)
        if commit:
            self.engine.commit(p)
        self.rounds.append(signed)
        return signed

    @property
    def latest(self) -> Optional[SignedRound]:
        return self.rounds[-1] if self.rounds else None
