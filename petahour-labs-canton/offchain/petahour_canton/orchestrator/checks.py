"""Checks and scenario results: how the PoC proves its pinned numbers.

Every pinned figure in BUILD_SPEC (c.2) that the notebook shows is recorded as a
:class:`Check` ``(name, expected, actual, ok)``. A failed check raises at once
(:class:`CheckFailed`), so a notebook cell or a scenario can never "show" a wrong number
quietly; ``World.checks()`` returns every check recorded so far as a table.

Tolerances follow BUILD_SPEC c.1:

* ``tol`` is an absolute tolerance in the unit of the values (Decimal USD, atoms, bps ...);
* ``rel`` is a relative tolerance (``0.002`` = 0.2 %);
* non-numeric values (error ids, strings, booleans, tuples) must be equal.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Callable, Dict, List, Optional

__all__ = ["Check", "CheckFailed", "CheckLog", "ScenarioResult", "close"]


class CheckFailed(AssertionError):
    """A pinned value did not match; carries the failing :class:`Check`."""

    def __init__(self, check: "Check"):
        super().__init__(f"check {check.name!r} failed: expected {check.expected!r}, got {check.actual!r}"
                         + (f" (tol {check.tol})" if check.tol else ""))
        self.check = check


def _num(x: Any) -> Optional[Decimal]:
    if isinstance(x, bool) or x is None:
        return None
    if isinstance(x, (int, Decimal)):
        return Decimal(x)
    if isinstance(x, float):
        return Decimal(repr(x))
    if isinstance(x, str):
        try:
            return Decimal(x.replace(",", ""))
        except Exception:                      # noqa: BLE001 - not a number: compare as text
            return None
    return None


def close(expected: Any, actual: Any, tol: Any = 0, rel: Any = 0) -> bool:
    """Equality with an absolute and/or relative tolerance for numbers; plain ``==`` otherwise."""
    e, a = _num(expected), _num(actual)
    if e is None or a is None:
        return expected == actual
    bound = max(Decimal(str(tol or 0)), abs(e) * Decimal(str(rel or 0)))
    return abs(a - e) <= bound


@dataclass
class Check:
    """One verified claim: ``ok`` is computed when the check is recorded."""

    name: str
    expected: Any
    actual: Any
    ok: bool
    tol: Any = 0
    note: str = ""
    scenario: str = ""

    def row(self) -> dict:
        return {"scenario": self.scenario, "name": self.name, "expected": str(self.expected),
                "actual": str(self.actual), "tol": str(self.tol or ""), "ok": self.ok, "note": self.note}


@dataclass
class CheckLog:
    """An append-only list of checks; ``check`` raises :class:`CheckFailed` on a mismatch."""

    items: List[Check] = field(default_factory=list)
    scenario: str = ""
    raise_on_fail: bool = True

    def check(self, name: str, expected: Any, actual: Any, tol: Any = 0, *, rel: Any = 0,
              note: str = "") -> Check:
        c = Check(name, expected, actual, close(expected, actual, tol, rel), tol or (f"{rel} rel" if rel else 0),
                  note, self.scenario)
        self.items.append(c)
        if not c.ok and self.raise_on_fail:
            raise CheckFailed(c)
        return c

    def expect_error(self, name: str, error_id: str, fn: Callable[[], Any], **meta: Any) -> Check:
        """Run ``fn`` and check that it raises ``LabsError(error_id)`` (and the given meta values)."""
        from ..errors import LabsError

        try:
            fn()
        except LabsError as exc:
            got = exc.error_id
            ok_meta = all(str(exc.meta.get(k)) == str(v) for k, v in meta.items())
            actual = got if ok_meta else f"{got} {dict(exc.meta)}"
            return self.check(name, error_id, actual, note=str(dict(exc.meta)))
        return self.check(name, error_id, "no error")

    @property
    def ok(self) -> bool:
        return all(c.ok for c in self.items)

    def frame(self):
        import pandas as pd

        return pd.DataFrame([c.row() for c in self.items],
                            columns=["scenario", "name", "expected", "actual", "tol", "ok", "note"])


@dataclass
class ScenarioResult:
    """What every ``scenarios.sNN_*`` function returns.

    ``checks`` are the pinned claims of the scenario (all must be ``ok``), ``tables`` the pandas
    frames the notebook displays, ``data`` any raw values a chart or a later scenario needs, and
    ``world`` the :class:`World` the scenario ran on (so the notebook can keep using it).
    """

    name: str
    checks: List[Check] = field(default_factory=list)
    tables: Dict[str, Any] = field(default_factory=dict)
    data: Dict[str, Any] = field(default_factory=dict)
    world: Any = field(default=None, repr=False)
    notes: List[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return bool(self.checks) and all(c.ok for c in self.checks)

    def failed(self) -> List[Check]:
        return [c for c in self.checks if not c.ok]

    def frame(self):
        import pandas as pd

        return pd.DataFrame([c.row() for c in self.checks],
                            columns=["scenario", "name", "expected", "actual", "tol", "ok", "note"])
