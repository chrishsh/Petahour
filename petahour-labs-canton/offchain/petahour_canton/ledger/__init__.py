"""Ledger access layer: one ``LedgerApi`` interface, a JSON Ledger API v2 client and a value codec.

* ``api``: the ``LedgerApi`` protocol, command dataclasses and result types (BUILD_SPEC d.2);
* ``json_api``: ``JsonLedgerClient``, the protocol over a live participant's HTTP+JSON API (d.3);
* ``values``: the Daml-LF JSON value codec (Numeric as strings, Optional, variants, ...);
* ``templates``: ``#package-name:Module:Entity`` ids of every template of section (b).

``json_api`` imports ``requests``; it is loaded lazily so that the simulator tier can use the
protocol and the codec without it.
"""

from __future__ import annotations

from .api import (CreateAndExercise, CreateCommand, Disclosed, Event, ExerciseCommand, LedgerApi, Submission,
                  TxResult)
from .templates import tid

__all__ = ["CreateAndExercise", "CreateCommand", "Disclosed", "Event", "ExerciseCommand", "LedgerApi",
           "Submission", "TxResult", "tid", "JsonLedgerClient"]


def __getattr__(name: str):
    if name == "JsonLedgerClient":
        from .json_api import JsonLedgerClient

        return JsonLedgerClient
    raise AttributeError(name)
