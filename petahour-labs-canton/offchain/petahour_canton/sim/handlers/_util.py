"""Small helpers shared by the handler modules (Decimal amounts, grids, times)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Iterable, List, Optional

from .. import clock as C


def dec(x: Any) -> Decimal:
    """Daml ``Decimal`` / ``Numeric n`` values arrive as text, ints or Decimals."""
    if isinstance(x, Decimal):
        return x
    if isinstance(x, float):
        raise TypeError("floats are refused: pass Decimal text")
    return Decimal(str(x))


def on_grid(x: Decimal, places: int) -> bool:
    return x == x.quantize(Decimal(1).scaleb(-places))


def text6(x: Decimal) -> str:
    """A USD amount as text with 6 decimals (the MockUsdcx grid)."""
    return str(x.quantize(Decimal("0.000001")))


def require_amount(ctx, amount: Any, places: int = 6) -> Decimal:
    """``requireAmount``: positive and on the grid (labs/ZeroAmount, labs/OffGrid)."""
    a = dec(amount)
    ctx.require(a > 0, "labs/ZeroAmount", amount=a)
    ctx.require(on_grid(a, places), "labs/OffGrid", amount=a, places=places)
    return a


def secs(t: Any) -> int:
    """A Daml ``Time`` (ISO text or whole seconds) in whole seconds."""
    return C.to_s(t)


def parties(*groups: Iterable[str]) -> List[str]:
    out: List[str] = []
    for g in groups:
        for p in g or ():
            if p and p not in out:
                out.append(p)
    return out


def opt(x: Optional[Any]) -> Optional[Any]:
    """Daml ``Optional``: None or the value (the JSON API encodes None as null)."""
    return x
