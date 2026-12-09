"""Virtual time: the simulator clock, ledger time and the skew bound (BUILD_SPEC d.4 "Ledger time").

Canton/Daml concept
-------------------
Canton has two clocks per transaction:

* **Record time**: assigned by the sequencer when it orders the transaction. It is the
  authoritative "when did this happen" and is monotonic per synchronizer.
* **Ledger time**: chosen by the *submitting* participant before interpretation. Daml code
  can only observe it through bounds: ``isLedgerTimeLT t`` / ``LE`` / ``GT`` / ``GE``
  (Daml 3.x prefers these predicates over a raw ``getTime``). Confirming participants accept
  the transaction only if ledger time is within ``ledgerTimeRecordTimeTolerance`` (60 s in
  the PoC) of the record time; otherwise they reject with
  ``LOCAL_VERDICT_LEDGER_TIME_OUT_OF_BOUND`` and the client re-stamps and resubmits.

The simulator keeps one virtual clock in microseconds. It only moves forward
(``advance``), so record times are monotonic, as Canton guarantees.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Union

from ..config import START
from ..errors import TransportError

US = 1_000_000
MAX_SKEW_S = 60

TimeLike = Union[int, float, str, datetime]


class ClockRegression(ValueError):
    """Raised when a caller tries to move the virtual clock backwards."""


def to_us(t: TimeLike) -> int:
    """Seconds (int/float), ISO-8601 text or a datetime -> microseconds since the epoch."""
    if isinstance(t, bool):
        raise TypeError("not a time")
    if isinstance(t, int):
        return t * US
    if isinstance(t, float):
        return int(round(t * US))
    if isinstance(t, datetime):
        dt = t if t.tzinfo else t.replace(tzinfo=timezone.utc)
        return int(round(dt.timestamp() * US))
    if isinstance(t, str):
        s = t.strip().replace("Z", "+00:00")
        return to_us(datetime.fromisoformat(s))
    raise TypeError(f"not a time: {t!r}")


def to_s(t: TimeLike) -> int:
    """Whole seconds (floor), the unit of the reference pool and of ``batchTime``."""
    return to_us(t) // US


def iso(us: int) -> str:
    """Microseconds -> the ISO-8601 text Daml-LF JSON uses for ``Time`` (UTC, ``Z``)."""
    dt = datetime.fromtimestamp(us // US, tz=timezone.utc).replace(microsecond=us % US)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class SimClock:
    """Microsecond virtual time that never moves backwards."""

    def __init__(self, start: TimeLike = START):
        self._us = to_us(start)

    @property
    def now_us(self) -> int:
        return self._us

    @property
    def now(self) -> int:
        """Whole seconds (the reference pool's time unit)."""
        return self._us // US

    def iso(self) -> str:
        return iso(self._us)

    def advance(self, seconds: Union[int, float]) -> int:
        """Move forward by ``seconds`` (>= 0); returns the new time in whole seconds."""
        if seconds < 0:
            raise ClockRegression(f"cannot advance by {seconds} s: virtual time never moves backwards")
        self._us += int(round(seconds * US))
        return self.now

    def set(self, t: TimeLike) -> int:
        """Jump to ``t``; refuses a time before now."""
        target = to_us(t)
        if target < self._us:
            raise ClockRegression(f"cannot set the clock back from {iso(self._us)} to {iso(target)}")
        self._us = target
        return self.now


def check_skew(ledger_time_us: int, record_time_us: int, max_skew_s: int = MAX_SKEW_S) -> None:
    """The confirming participants' ledger-time check (ledgerTimeRecordTimeTolerance)."""
    if abs(ledger_time_us - record_time_us) > max_skew_s * US:
        raise TransportError("LOCAL_VERDICT_LEDGER_TIME_OUT_OF_BOUND", 400,
                             f"ledger time {iso(ledger_time_us)} is more than {max_skew_s} s from record time "
                             f"{iso(record_time_us)}")


# --- the Daml isLedgerTime* predicates, evaluated against the transaction's ledger time ---------

def ledger_time_lt(ledger_time_us: int, t: TimeLike) -> bool:
    return ledger_time_us < to_us(t)


def ledger_time_le(ledger_time_us: int, t: TimeLike) -> bool:
    return ledger_time_us <= to_us(t)


def ledger_time_gt(ledger_time_us: int, t: TimeLike) -> bool:
    return ledger_time_us > to_us(t)


def ledger_time_ge(ledger_time_us: int, t: TimeLike) -> bool:
    return ledger_time_us >= to_us(t)
