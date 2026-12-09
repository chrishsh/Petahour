"""``Labs.Pool.Snapshot`` (BUILD_SPEC b.9.11): read models outside the hot ``PoolLedger``.

Canton/Daml concept
-------------------
Privacy is per contract: whoever is a stakeholder of ``PoolLedger`` sees the whole hot state.
So the figures other parties need live in small *satellite* contracts with their own
observers: Petahour sees the ``LicenceLedger`` (what it is owed) and nothing else; the
curator and treasury see the ``CuratorFeeLedger``; lenders listed in ``snapshotReaders`` see
the ``PoolSnapshot``. Batches replace them after a settle (archive and re-create).
"""

from __future__ import annotations

from ...ledger import templates as T
from . import template

licence_ledger = template(T.LICENCE_LEDGER, lambda a: [a["ops"]], lambda a: [a["petahour"]])
curator_fee_ledger = template(T.CURATOR_FEE_LEDGER, lambda a: [a["ops"]], lambda a: [a["curator"], a["treasury"]])
pool_snapshot = template(T.POOL_SNAPSHOT, lambda a: [a["ops"]], lambda a: a.get("readers", []))


def _replace(template_id):
    def body(ctx, a, c):
        nxt = dict(c["next"])
        ctx.require(nxt.get("ops") == a["ops"] and nxt.get("poolId") == a["poolId"], "labs/PoolMismatch")
        return ctx.create(template_id, nxt)
    return body


licence_ledger.choice("Licence_Replace", lambda a, c: [a["ops"]])(_replace(T.LICENCE_LEDGER))
curator_fee_ledger.choice("Curator_Replace", lambda a, c: [a["ops"]])(_replace(T.CURATOR_FEE_LEDGER))
pool_snapshot.choice("Snapshot_Replace", lambda a, c: [a["ops"]])(_replace(T.POOL_SNAPSHOT))
