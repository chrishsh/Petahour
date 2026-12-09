"""Daml-LF JSON value codec of the JSON Ledger API v2 (BUILD_SPEC d.3 table).

Canton/Daml concept
-------------------
Daml values travel as JSON. The encoding is *type-directed*: the JSON alone does not say
whether ``"12"`` is an Int, a Text or a Numeric 0. The rules that matter for this PoC:

==========================  =================================================================
Daml type                   JSON
==========================  =================================================================
Party, Text, ContractId     string
Int (64-bit)                string of decimal digits (``"42"``), so no precision is lost
Numeric n / Decimal         string; the ledger answers with exactly n decimals
                            (``"100.0000000000"`` for a Decimal = Numeric 10)
Bool                        ``true`` / ``false``
Time                        ``"2027-01-04T00:00:00Z"`` (microsecond precision allowed)
RelTime                     ``{"microseconds": "172800000000"}``
Optional a                  ``null`` or the value; nested ``Optional (Optional a)`` uses
                            ``[]`` for ``Some None`` and ``[v]`` for ``Some (Some v)``
List                        array
Record                      object keyed by field name
Variant                     ``{"tag": "Ctor", "value": ...}``
Enum                        ``"Ctor"``
TextMap a                   object
Map k v (DA.Map)            ``[[k, v], ...]``
Set a (DA.Set)              ``{"map": [[a, {}], ...]}``
Unit                        ``{}``
Tuple (a, b)                ``{"_1": a, "_2": b}``
==========================  =================================================================

Two entry points:

* ``encode(value, ty=None)``: Python to JSON. Without a type it maps by Python type
  (``Decimal`` to a plain string, ``int`` to a string, ``datetime`` to Time, ``tuple`` to a
  Daml tuple, the wrapper classes below for Variant, Map, Set, Unit and nested Optional).
  With a type, a Numeric is written with exactly its scale and an off-grid value is refused.
* ``decode(json, ty)``: JSON to Python, directed by a small type language (``Numeric(10)``,
  ``Opt(INT)``, ``Record({...})``, ...). ``Numeric`` decodes to ``Decimal``, never ``float``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, localcontext
from typing import Any, Dict, Mapping, Optional, Sequence, Tuple


# --- Python wrappers for Daml values without a natural Python twin ------------------------------
class _Unit:
    """Daml ``()``; encodes to ``{}``."""

    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "UNIT"


UNIT = _Unit()


@dataclass(frozen=True)
class Variant:
    """A Daml variant value ``Ctor value`` (a constructor without payload carries UNIT)."""

    tag: str
    value: Any = UNIT


@dataclass(frozen=True)
class Some:
    """The outer ``Some`` of a *nested* optional ``Optional (Optional a)``.

    A plain ``Optional a`` needs no wrapper (None or the value). Only when the payload type
    is itself Optional must ``Some None`` be told apart from ``None``: ``Some(None)`` encodes
    to ``[]`` and ``Some(v)`` to ``[encode(v)]``.
    """

    value: Any


@dataclass(frozen=True)
class DamlMap:
    """A ``DA.Map.Map k v`` (keys need not be text); ``pairs`` keeps the given order."""

    pairs: Tuple[Tuple[Any, Any], ...]

    @classmethod
    def of(cls, d: Mapping) -> "DamlMap":
        return cls(tuple(d.items()))


@dataclass(frozen=True)
class DamlSet:
    """A ``DA.Set.Set a``."""

    items: Tuple[Any, ...]


# --- type language for typed encode / decode ----------------------------------------------------
class Ty:
    """Base class of the type descriptors."""


@dataclass(frozen=True)
class Prim(Ty):
    name: str  # Int | Text | Party | ContractId | Bool | Time | RelTime | Date | Unit


@dataclass(frozen=True)
class Numeric(Ty):
    scale: int = 10


@dataclass(frozen=True)
class Opt(Ty):
    of: Ty


@dataclass(frozen=True)
class ListT(Ty):
    of: Ty


@dataclass(frozen=True)
class Record(Ty):
    fields: Mapping[str, Ty]


@dataclass(frozen=True)
class VariantT(Ty):
    ctors: Mapping[str, Ty]


@dataclass(frozen=True)
class EnumT(Ty):
    ctors: Tuple[str, ...]


@dataclass(frozen=True)
class TextMapT(Ty):
    of: Ty


@dataclass(frozen=True)
class MapT(Ty):
    key: Ty
    value: Ty


@dataclass(frozen=True)
class SetT(Ty):
    of: Ty


@dataclass(frozen=True)
class TupleT(Ty):
    items: Tuple[Ty, ...]


INT, TEXT, PARTY, CID, BOOL = Prim("Int"), Prim("Text"), Prim("Party"), Prim("ContractId"), Prim("Bool")
TIME, RELTIME, DATE, UNIT_T = Prim("Time"), Prim("RelTime"), Prim("Date"), Prim("Unit")
DECIMAL = Numeric(10)

INT64_MIN, INT64_MAX = -(2**63), 2**63 - 1


class CodecError(ValueError):
    """A value does not fit the Daml-LF JSON encoding of its type."""


# --- scalars ------------------------------------------------------------------------------------
def numeric_text(value: Any, scale: Optional[int] = None) -> str:
    """A Numeric as JSON text: plain digits (never exponent form).

    With ``scale`` the text has exactly ``scale`` decimals and a value with more significant
    decimals is refused (the ledger would reject it, Daml never rounds silently).
    """
    try:
        d = value if isinstance(value, Decimal) else Decimal(str(value))
    except InvalidOperation as e:
        raise CodecError(f"not a number: {value!r}") from e
    if not d.is_finite():
        raise CodecError(f"not finite: {value!r}")
    if d.is_zero():
        d = d.copy_abs()                  # no "-0" on the wire
    if scale is not None:
        with localcontext() as ctx:       # Daml Numeric has up to 38 digits; default context has 28
            ctx.prec = 80
            q = d.quantize(Decimal(1).scaleb(-scale))
        if q != d:
            raise CodecError(f"{value!r} has more than {scale} decimals")
        d = q
    return format(d, "f")


def time_text(t: datetime) -> str:
    """A Daml Time: UTC, ``Z`` suffix, microseconds only when non-zero."""
    if t.tzinfo is None:
        t = t.replace(tzinfo=timezone.utc)
    t = t.astimezone(timezone.utc)
    base = t.strftime("%Y-%m-%dT%H:%M:%S")
    return base + (f".{t.microsecond:06d}" if t.microsecond else "") + "Z"


_TIME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(?:\.(\d{1,9}))?(Z|[+-]\d{2}:\d{2})$")


def parse_time(text: str) -> datetime:
    """Parse a ledger Time (``Z`` or offset suffix, up to 9 fractional digits; Daml keeps 6)."""
    m = _TIME_RE.match(text)
    if not m:
        raise CodecError(f"not a Daml Time: {text!r}")
    whole, frac, zone = m.groups()
    t = datetime.strptime(whole, "%Y-%m-%dT%H:%M:%S")
    micros = int((frac or "0").ljust(6, "0")[:6])
    tz = timezone.utc if zone == "Z" else datetime.strptime(zone, "%z").tzinfo
    return t.replace(microsecond=micros, tzinfo=tz).astimezone(timezone.utc)


def reltime_json(d: timedelta) -> dict:
    micros = (d.days * 86_400 + d.seconds) * 1_000_000 + d.microseconds
    return {"microseconds": str(micros)}


def int_text(v: int) -> str:
    if not (INT64_MIN <= v <= INT64_MAX):
        raise CodecError(f"Int out of 64-bit range: {v}")
    return str(v)


# --- encode -------------------------------------------------------------------------------------
def encode(value: Any, ty: Optional[Ty] = None) -> Any:
    """Python value to Daml-LF JSON (see the module table)."""
    if ty is not None:
        return _encode_typed(value, ty)
    if value is None:
        return None
    if value is UNIT:
        return {}
    if isinstance(value, bool):          # before int: bool is a subclass of int
        return value
    if isinstance(value, int):
        return int_text(value)
    if isinstance(value, Decimal):
        return numeric_text(value)
    if isinstance(value, float):
        raise CodecError("float is not allowed for Daml numbers; use Decimal or str")
    if isinstance(value, str):
        return value
    if isinstance(value, datetime):
        return time_text(value)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, timedelta):
        return reltime_json(value)
    if isinstance(value, Variant):
        return {"tag": value.tag, "value": encode(value.value)}
    if isinstance(value, Some):
        return [] if value.value is None else [encode(value.value)]
    if isinstance(value, DamlMap):
        return [[encode(k), encode(v)] for k, v in value.pairs]
    if isinstance(value, DamlSet):
        return {"map": [[encode(a), {}] for a in value.items]}
    if isinstance(value, tuple):
        return {f"_{i + 1}": encode(v) for i, v in enumerate(value)}
    if isinstance(value, Mapping):
        return {str(k): encode(v) for k, v in value.items()}
    if isinstance(value, (list, set, frozenset)):
        return [encode(v) for v in value]
    raise CodecError(f"cannot encode {type(value).__name__}: {value!r}")


def _encode_typed(value: Any, ty: Ty) -> Any:
    if isinstance(ty, Numeric):
        return numeric_text(value, ty.scale)
    if isinstance(ty, Prim):
        if ty.name == "Int":
            if isinstance(value, bool) or not isinstance(value, (int, str)):
                raise CodecError(f"Int expects int, got {value!r}")
            return int_text(int(value))
        if ty.name == "Bool":
            if not isinstance(value, bool):
                raise CodecError(f"Bool expects bool, got {value!r}")
            return value
        if ty.name == "Time":
            return time_text(value) if isinstance(value, datetime) else time_text(parse_time(value))
        if ty.name == "RelTime":
            return reltime_json(value)
        if ty.name == "Date":
            return value.isoformat() if isinstance(value, date) else str(value)
        if ty.name == "Unit":
            return {}
        if not isinstance(value, str):
            raise CodecError(f"{ty.name} expects str, got {value!r}")
        return value
    if isinstance(ty, Opt):
        if value is None:
            return None
        if isinstance(ty.of, Opt):
            inner = value.value if isinstance(value, Some) else value
            return [] if inner is None else [_encode_typed(inner, ty.of)]
        return _encode_typed(value, ty.of)
    if isinstance(ty, ListT):
        return [_encode_typed(v, ty.of) for v in value]
    if isinstance(ty, Record):
        missing = set(ty.fields) - set(value)
        if missing:
            raise CodecError(f"record misses fields {sorted(missing)}")
        return {k: _encode_typed(value[k], t) for k, t in ty.fields.items()}
    if isinstance(ty, VariantT):
        if value.tag not in ty.ctors:
            raise CodecError(f"unknown constructor {value.tag!r}")
        return {"tag": value.tag, "value": _encode_typed(value.value, ty.ctors[value.tag])}
    if isinstance(ty, EnumT):
        if value not in ty.ctors:
            raise CodecError(f"unknown enum constructor {value!r}")
        return value
    if isinstance(ty, TextMapT):
        return {str(k): _encode_typed(v, ty.of) for k, v in value.items()}
    if isinstance(ty, MapT):
        pairs = value.pairs if isinstance(value, DamlMap) else tuple(value.items())
        return [[_encode_typed(k, ty.key), _encode_typed(v, ty.value)] for k, v in pairs]
    if isinstance(ty, SetT):
        items = value.items if isinstance(value, DamlSet) else tuple(value)
        return {"map": [[_encode_typed(a, ty.of), {}] for a in items]}
    if isinstance(ty, TupleT):
        return {f"_{i + 1}": _encode_typed(v, t) for i, (v, t) in enumerate(zip(value, ty.items))}
    raise CodecError(f"unknown type descriptor {ty!r}")


# --- decode -------------------------------------------------------------------------------------
def decode(value: Any, ty: Ty) -> Any:
    """Daml-LF JSON to Python, directed by ``ty``."""
    if isinstance(ty, Numeric):
        try:
            return Decimal(str(value))
        except InvalidOperation as e:
            raise CodecError(f"not a Numeric: {value!r}") from e
    if isinstance(ty, Prim):
        if ty.name == "Int":
            return int(value)
        if ty.name == "Bool":
            if not isinstance(value, bool):
                raise CodecError(f"not a Bool: {value!r}")
            return value
        if ty.name == "Time":
            return parse_time(value)
        if ty.name == "RelTime":
            return timedelta(microseconds=int(value["microseconds"]))
        if ty.name == "Date":
            return date.fromisoformat(value)
        if ty.name == "Unit":
            return UNIT
        return value
    if isinstance(ty, Opt):
        if value is None:
            return None
        if isinstance(ty.of, Opt):
            if not isinstance(value, list) or len(value) > 1:
                raise CodecError(f"nested Optional expects [] or [v], got {value!r}")
            return Some(None) if not value else Some(decode(value[0], ty.of))
        return decode(value, ty.of)
    if isinstance(ty, ListT):
        return [decode(v, ty.of) for v in value]
    if isinstance(ty, Record):
        return {k: decode(value.get(k), t) for k, t in ty.fields.items()}
    if isinstance(ty, VariantT):
        tag = value["tag"]
        if tag not in ty.ctors:
            raise CodecError(f"unknown constructor {tag!r}")
        return Variant(tag, decode(value.get("value", {}), ty.ctors[tag]))
    if isinstance(ty, EnumT):
        if value not in ty.ctors:
            raise CodecError(f"unknown enum constructor {value!r}")
        return value
    if isinstance(ty, TextMapT):
        return {k: decode(v, ty.of) for k, v in value.items()}
    if isinstance(ty, MapT):
        return DamlMap(tuple((decode(k, ty.key), decode(v, ty.value)) for k, v in value))
    if isinstance(ty, SetT):
        return DamlSet(tuple(decode(a, ty.of) for a, _ in value["map"]))
    if isinstance(ty, TupleT):
        return tuple(decode(value[f"_{i + 1}"], t) for i, t in enumerate(ty.items))
    raise CodecError(f"unknown type descriptor {ty!r}")


def tuple2(value: Mapping) -> Tuple[Any, Any]:
    """The raw ``(_1, _2)`` of a Daml pair, for example a split choice's result."""
    return value["_1"], value["_2"]


def encode_record(fields: Mapping[str, Any], types: Optional[Mapping[str, Ty]] = None) -> Dict[str, Any]:
    """Encode a record, using a type for the fields named in ``types`` and inference for the rest."""
    types = types or {}
    return {k: encode(v, types.get(k)) for k, v in fields.items()}


def numeric_equal(a: Any, b: Any) -> bool:
    """Compare two Numeric texts or values by value (``"100.0000000000" == "100"``)."""
    return Decimal(str(a)) == Decimal(str(b))


__all__: Sequence[str] = [
    "UNIT", "Variant", "Some", "DamlMap", "DamlSet", "Ty", "Prim", "Numeric", "Opt", "ListT", "Record",
    "VariantT", "EnumT", "TextMapT", "MapT", "SetT", "TupleT", "INT", "TEXT", "PARTY", "CID", "BOOL", "TIME",
    "RELTIME", "DATE", "UNIT_T", "DECIMAL", "CodecError", "encode", "decode", "numeric_text", "time_text",
    "parse_time", "reltime_json", "tuple2", "encode_record", "numeric_equal",
]
