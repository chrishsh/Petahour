"""A Silicon Data-style GPU rental price feed (mock, **schema ASSUMED**).

What is modelled
----------------
Silicon Data publishes GPU rental indices (USD per GPU-hour). Petahour does not use them as the
TCPI: the TCPI is computed by the Petahour federation from *physically settled* trades
(``tcpi_federation.py``). The vendor index is only a **reference band**: an independent market
number the TCPI engine compares its print against before the federation signs it, so that a
grossly wrong print is noticed off-ledger.

Everything about the wire format here is an **assumption** made for the PoC. It is *not* Silicon
Data's real API: every response carries ``"schema": ASSUMED_SCHEMA`` and ``"simulated": true``,
and the tickers and starting levels come from the research report (BUILD_SPEC d.5).

Behaviour
---------
* Tickers ``SDB200RT`` 6.44, ``SDH100RT`` 2.95, ``SDA100RT`` 1.80 (USD per GPU-hour on day 0).
* A seeded geometric random walk with a daily sigma of 2%: the same seed always gives the same
  path, so notebook runs are reproducible.
* An optional scheduled shock (for example -60% for the crash scenario) applied from a given day.
* HTTP access needs the header ``X-API-Key: petahour-poc-demo-key`` (demo value, public); the
  check lives here so the HTTP facade and direct callers share it.
"""

from __future__ import annotations

import hashlib
import math
import random
from dataclasses import dataclass, field
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Dict, List, Mapping, Optional, Tuple

from ..config import DAY, SEED, START

#: The demo API key of the mock vendor (public, demo only).
API_KEY = "petahour-poc-demo-key"
API_KEY_HEADER = "X-API-Key"

#: Label attached to every response: the schema is an assumption of the PoC.
ASSUMED_SCHEMA = "ASSUMED - mock of a Silicon Data-style index; not Silicon Data's real API"

#: Starting levels, USD per GPU-hour (BUILD_SPEC d.5).
TICKERS: Dict[str, Decimal] = {
    "SDB200RT": Decimal("6.44"),
    "SDH100RT": Decimal("2.95"),
    "SDA100RT": Decimal("1.80"),
}

#: Which vendor ticker serves as the reference band of which TCPI index.
REFERENCE_TICKER = {"TCPI-B200": "SDB200RT", "TCPI-H100": "SDH100RT", "TCPI-A100": "SDA100RT"}

DAILY_SIGMA = 0.02


class MockHttpError(Exception):
    """An HTTP-level refusal of a mock service (status code plus a short JSON-able reason)."""

    def __init__(self, status: int, reason: str):
        super().__init__(f"{status} {reason}")
        self.status = status
        self.reason = reason


def check_api_key(headers: Mapping[str, str]) -> None:
    """Raise ``MockHttpError(401)`` unless ``X-API-Key`` carries the demo key.

    Header names are case-insensitive in HTTP, so the lookup is too.
    """
    supplied = None
    for k, v in headers.items():
        if k.lower() == API_KEY_HEADER.lower():
            supplied = v
    if supplied != API_KEY:
        raise MockHttpError(401, "missing or invalid X-API-Key")


def _q4(x: float) -> Decimal:
    """Display rounding of the vendor: 4 decimals, half-even."""
    return Decimal(repr(x)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_EVEN)


@dataclass
class SiliconDataFeed:
    """Seeded random-walk index levels per ticker and per day.

    ``day`` 0 is ``config.START`` (2027-01-04). Levels are computed lazily and cached, so asking
    for day 400 walks 400 steps once. A shock scheduled with :meth:`schedule_shock` multiplies the
    level of that day and every later day by ``1 + pct`` (the walk continues from the shocked level).
    """

    seed: int = SEED
    sigma: float = DAILY_SIGMA
    day: int = 0                                     # the feed's "today" (advanced by the scenario)
    _paths: Dict[str, List[float]] = field(default_factory=dict, repr=False)
    _rngs: Dict[str, random.Random] = field(default_factory=dict, repr=False)
    _shocks: Dict[str, Dict[int, float]] = field(default_factory=dict, repr=False)

    # -- the walk ---------------------------------------------------------------------------------
    def _rng(self, ticker: str) -> random.Random:
        digest = hashlib.sha256(f"silicon-data|{self.seed}|{ticker}".encode()).hexdigest()
        return random.Random(int(digest, 16))

    def _path(self, ticker: str, upto: int) -> List[float]:
        if ticker not in TICKERS:
            raise KeyError(ticker)
        path = self._paths.get(ticker)
        if path is None:
            path = [float(TICKERS[ticker])]
            self._paths[ticker] = path
            self._rngs[ticker] = self._rng(ticker)
        rng = self._rngs[ticker]
        shocks = self._shocks.get(ticker, {})
        while len(path) <= upto:
            d = len(path)
            z = rng.gauss(0.0, 1.0)
            nxt = path[-1] * math.exp(self.sigma * z - 0.5 * self.sigma ** 2)
            if d in shocks:
                nxt *= 1.0 + shocks[d]
            path.append(nxt)
        return path

    def schedule_shock(self, day: int, pct: float = -0.60, ticker: Optional[str] = None) -> None:
        """Apply ``pct`` (for example -0.60) to the level of ``day`` and after, for one ticker or all.

        Must be scheduled before that day's level has been computed (the walk is append-only).
        """
        if day <= 0:
            raise ValueError("a shock applies from day 1")
        for t in ([ticker] if ticker else list(TICKERS)):
            if t in self._paths and len(self._paths[t]) > day:
                raise ValueError(f"day {day} of {t} was already computed; schedule shocks first")
            self._shocks.setdefault(t, {})[day] = pct

    def level(self, ticker: str, day: Optional[int] = None) -> Decimal:
        """Index level (USD per GPU-hour, 4 dp) of ``ticker`` on ``day`` (default: today)."""
        d = self.day if day is None else day
        if d < 0:
            raise ValueError("day must be >= 0")
        return _q4(self._path(ticker, d)[d])

    def advance_day(self, n: int = 1) -> int:
        self.day += n
        return self.day

    # -- responses (the assumed schema) -----------------------------------------------------------
    def latest(self, ticker: str) -> dict:
        """The JSON body of ``GET /silicon-data/v1/prices?ticker=`` (schema ASSUMED)."""
        lvl = self.level(ticker)
        return {
            "ticker": ticker,
            "price": str(lvl),
            "currency": "USD",
            "unit": "GPU-hour",
            "day": self.day,
            "asOf": START + self.day * DAY,
            "schema": ASSUMED_SCHEMA,
            "simulated": True,
        }

    def history(self, ticker: str, days: int = 30) -> List[Tuple[int, Decimal]]:
        """``(day, level)`` for the last ``days`` days up to today (oldest first)."""
        first = max(0, self.day - days + 1)
        return [(d, self.level(ticker, d)) for d in range(first, self.day + 1)]

    # -- the reference band used by the TCPI engine ---------------------------------------------
    def band(self, index_id: str, low_ratio: Decimal = Decimal("0.25"),
             high_ratio: Decimal = Decimal("1.50")) -> Tuple[Decimal, Decimal]:
        """Sanity band for a TCPI print: ``[low_ratio, high_ratio] x`` the vendor level.

        The TCPI (Taiwan settled trades, about 3.68 for B200) legitimately sits well below the
        global rental index (about 6.44), so the band is wide: it catches a decimal-place slip or
        a runaway feed, not ordinary basis.
        """
        lvl = self.level(REFERENCE_TICKER.get(index_id, "SDB200RT"))
        return lvl * low_ratio, lvl * high_ratio

    def sanity_check(self, index_id: str, answer: Decimal) -> dict:
        """Compare a TCPI answer with the band. Informational: never blocks a print by itself."""
        ticker = REFERENCE_TICKER.get(index_id, "SDB200RT")
        low, high = self.band(index_id)
        lvl = self.level(ticker)
        return {"ticker": ticker, "vendorLevel": str(lvl), "low": str(low), "high": str(high),
                "inBand": low <= Decimal(answer) <= high,
                "basis": str(Decimal(answer) - lvl), "schema": ASSUMED_SCHEMA}
