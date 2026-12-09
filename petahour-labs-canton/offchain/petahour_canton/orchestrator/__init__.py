"""The orchestrator: one ``World`` object over the simulator or a live Canton ledger (BUILD_SPEC d.6).

* ``world``     -- ``World``, ``detect_tier``, ``NotSupportedLive``, the metered ledger.
* ``batcher``   -- the single-writer ``Batch_Apply`` loop (adaptive K, commandId dedup, bisection).
* ``monitor``   -- the readAs health monitor that flags under-collateralised positions.
* ``checks``    -- ``CheckLog`` and ``ScenarioResult``.
* ``scenarios`` -- s01 to s17, each returning a ``ScenarioResult``.
* ``replay``    -- replays the reference traces on a ``World`` (simulator vs reference parity).
"""

from .checks import CheckFailed, CheckLog, ScenarioResult
from .world import NotSupportedLive, World, detect_tier

__all__ = ["CheckFailed", "CheckLog", "ScenarioResult", "NotSupportedLive", "World", "detect_tier"]
