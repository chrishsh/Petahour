"""``Labs.Oracle`` (BUILD_SPEC b.7): which feed Labs trusts, and with which haircut.

Canton/Daml concept
-------------------
``OracleConfig`` is read-mostly shared data: batches *fetch* it (never archive it), so it
causes no contention. The quote itself is computed by ``reference.oracle.quote`` from the
``TcpiFeed``'s latest round (see ``pool._env``); a rotated federation keyset is pinned here
through ``expectedKeysetHash`` (``OpsAction.SetOracleConfig``).
"""

from __future__ import annotations

from ...ledger import templates as T
from . import template

oracle_config = template(T.ORACLE_CONFIG, lambda a: [a["ops"]],
                         ensure=lambda a: 0 < int(a.get("haircutBps", 8_400)) <= 10_000)
