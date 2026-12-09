"""Configuration shared by the reference pool, the simulator and the client.

Canton/Daml concept
-------------------
On the ledger the economic parameters of a pool live in one immutable ``PoolConfig``
contract (BUILD_SPEC b.9.2). It is *fetched* by every batch, never archived and re-created,
which keeps the hot ``PoolLedger`` contract small (fewer bytes per transaction, so less
Canton traffic). ``PoolParams`` is the Python twin of its economic fields, in atoms.

All amounts are integer "atoms" (see ``atoms.py``): USD 1e-6, shares 1e-12, GPU-hours
1e-18, oracle answers 1e-8, WAD 1e-18. Times are whole seconds since the Unix epoch,
because Daml ``batchTime`` is asserted to be whole seconds, exactly like ``block.timestamp``.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Optional

# --- ports of the local Canton sandbox (never started or stopped by this package) -----------
@dataclass(frozen=True)
class Ports:
    """JSON Ledger API port and the admin/public ports of the two synchronizers."""

    json: int = 7575
    pebble: int = 7864
    side: int = 8864


PORTS = Ports()

# --- traffic model (BUILD_SPEC d.4) ----------------------------------------------------------
TRAFFIC_USD_PER_MB = 60.0          # Canton Network traffic price used by the PoC cost model
FREE_BYTES_PER_20MIN = 200_000     # free-tier allowance per 20-minute window

# --- clock and seeds -------------------------------------------------------------------------
START_DT = datetime(2027, 1, 4, 0, 0, 0, tzinfo=timezone.utc)
START = int(START_DT.timestamp())  # 1_799_020_800: every scenario and trace starts here
SEED = 20261207                    # one seed for vectors, fuzz and invariant runs

DAY = 86_400
YEAR_SECONDS = 31_536_000

# --- the pool constants of BUILD_SPEC b.9.1 (atoms) ------------------------------------------
VS = 1_000_000          # market virtual shares (Morpho VIRTUAL_SHARES)
VA = 1                  # market virtual assets
OFF = 1_000_000         # ERC-4626 decimals offset 10^6 of both tranches
WAD = 10**18
BPS = 10_000
YEAR = YEAR_SECONDS
ORACLE_SCALE = 10**36

# Morpho's liquidation incentive at LLTV 0.625: floor(1e36 / (1e18 - 0.3 * (1e18 - lltv))).
INCENTIVE_WAD = 1_126_760_563_380_281_690


@dataclass(frozen=True)
class PoolParams:
    """Economic parameters of one pool (the ``PoolConfigData`` fields that matter to the maths).

    Defaults are the b.9.2 values, which are also the Solidity deployment values.
    ``mode`` is ``"Parity"`` (bit-for-bit Solidity behaviour) or ``"Hardened"`` (H1-H5).
    """

    sku: str = "B200"
    bucket: str = "2027Q1"
    mode: str = "Parity"
    maturity: int = START + 2_000 * DAY          # receipts may not expire after this
    lltv_wad: int = 625 * 10**15                 # 0.625
    apr_wad: int = 12 * 10**16                   # 0.12
    incentive_wad: int = INCENTIVE_WAD
    origination_fee_bps: int = 50                # cap 500
    curator_fee_bps: int = 1_000                 # cap 5000
    senior_yield_bps: int = 800                  # 1..10000
    licence_bps: int = 10                        # cap 100
    haircut_bps: int = 8_400                     # oracle counts 84% of the TCPI
    max_staleness: int = 2 * DAY                 # 172,800 s; the boundary itself is fresh
    max_deviation_bps: int = 2_500
    escape_grace: int = 2 * DAY
    max_items: int = 100
    max_per_requester: int = 5
    fl_notice_seconds: int = 0                   # Hardened: 604,800 (7 d)
    min_first_loss_bps: Optional[int] = None     # Hardened option H4
    payment_dates: tuple = field(default_factory=tuple)  # Hardened H3: day numbers (t // DAY)

    def validate(self) -> "PoolParams":
        """Constructor caps, exactly as the Solidity constructors (and ``OpsAction.CreatePool``)."""
        from .errors import LabsError

        if self.origination_fee_bps > 500 or self.curator_fee_bps > 5_000:
            raise LabsError("labs/InvalidFee", {})
        if self.senior_yield_bps == 0 or self.senior_yield_bps > BPS:
            raise LabsError("labs/InvalidYield", {})
        if self.licence_bps > 100:
            raise LabsError("labs/InvalidLicence", {})
        if not 0 < self.haircut_bps <= BPS:
            raise LabsError("labs/InvalidFee", {"haircutBps": str(self.haircut_bps)})
        return self

    def hardened(self, **overrides) -> "PoolParams":
        """The Hardened-mode variant (7-day first-loss notice), with optional overrides."""
        base = dict(mode="Hardened", fl_notice_seconds=7 * DAY)
        base.update(overrides)
        return replace(self, **base)


DEFAULT_PARAMS = PoolParams()


def iso(t: int) -> str:
    """Seconds since the epoch as an ISO-8601 UTC string (for reports and traces)."""
    return datetime.fromtimestamp(t, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
