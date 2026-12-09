"""``Petahour.Oracle`` and ``Petahour.Passport`` (BUILD_SPEC b.2): the Petahour core stub.

Canton/Daml concept
-------------------
These contracts belong to the sister entity: ``petahour-oracle`` publishes TCPI rounds and
``petahour-registry`` keeps compute passports and attestations. Labs only *reads* them
(it is an observer through ``readers``). A price cannot be forged by the publisher alone:
every round carries 2-of-3 federation signatures over a canonical message, checked in the
publish choice and again in the round's ``ensure`` (defence in depth). The publish checks
run in ``reference.oracle.TcpiFeed.publish``, the same code the reference pool uses.
"""

from __future__ import annotations

from decimal import Decimal

from ...crypto.canonical import Keyset, attestation_message, keyset_hash, micros, quorum_ok, tcpi_message
from ...ledger import templates as T
from ...reference.oracle import TcpiFeed, TcpiLatest
from .. import clock as C
from . import template
from ._util import dec, secs


def keyset_of(k: dict) -> Keyset:
    return Keyset(k.get("keysetId", ""), tuple(k.get("keys", [])), int(k.get("threshold", 0)))


def _answer_text(x) -> str:
    return str(dec(x).quantize(Decimal("0.00000001")))


def _tcpi_quorum(a: dict, round_fields: dict) -> bool:
    ks = keyset_of(a["keyset"])
    msg = tcpi_message({"universeId": a["universeId"], "indexId": a["indexId"], "day": round_fields["day"],
                        "asOfMicros": C.to_us(round_fields["asOf"]), "answer": _answer_text(round_fields["answer"]),
                        "volumeGpuHours": round_fields["volumeGpuHours"],
                        "methodologyHash": round_fields["methodologyHash"], "inputsHash": round_fields["inputsHash"],
                        "emergency": round_fields["emergency"]}, keyset_hash(ks))
    return quorum_ok(msg, [tuple(s) for s in round_fields.get("sigs", [])], ks)


# --- TcpiRound / TcpiFeed ----------------------------------------------------------------------

tcpi_round = template(T.TCPI_ROUND, lambda a: [a["publisher"]], lambda a: a.get("readers", []),
                      ensure=lambda a: dec(a["answer"]) > 0 and a["day"] > 0 and a["roundId"] > 0
                      and _tcpi_quorum(a, a))

tcpi_feed = template(T.TCPI_FEED, lambda a: [a["publisher"]], lambda a: a.get("readers", []))


def latest_of(feed_args: dict):
    """The feed's ``latest`` as a ``reference.oracle.TcpiLatest`` (None before the first round)."""
    l = feed_args.get("latest")
    if not l:
        return None
    return TcpiLatest(int(l["roundId"]), int(l["day"]), secs(l["asOf"]), int(dec(l["answer"]) * 10**8),
                      bool(l.get("emergency", False)))


@tcpi_feed.choice("TcpiFeed_Publish", lambda a, c: [a["publisher"]])
def _publish(ctx, a, c):
    """Checks 1-7 of b.2 in order (via ``reference.oracle``), then the round and the successor feed."""
    feed = TcpiFeed(int(a.get("maxDeviationBps", 2_500)), latest_of(a))
    quorum = _tcpi_quorum(a, c)
    latest = feed.publish(int(c["day"]), secs(c["asOf"]), _answer_text(c["answer"]), bool(c["emergency"]), ctx.now,
                          quorum=quorum)
    round_args = {"publisher": a["publisher"], "readers": a.get("readers", []), "keyset": a["keyset"],
                  "universeId": a["universeId"], "indexId": a["indexId"], "roundId": latest.round_id,
                  "day": int(c["day"]), "asOf": c["asOf"], "answer": _answer_text(c["answer"]),
                  "volumeGpuHours": int(c["volumeGpuHours"]), "methodologyHash": c["methodologyHash"],
                  "inputsHash": c["inputsHash"], "emergency": bool(c["emergency"]), "sigs": c.get("sigs", [])}
    round_cid = ctx.create(T.TCPI_ROUND, round_args)
    nxt = dict(a)
    nxt["latest"] = {"roundCid": round_cid, "roundId": latest.round_id, "day": latest.day, "asOf": c["asOf"],
                     "answer": _answer_text(c["answer"]), "emergency": bool(c["emergency"])}
    return [ctx.create(T.TCPI_FEED, nxt), round_cid]


# --- ComputePassport / AttestationState / PodAttestation -----------------------------------------

passport = template(T.COMPUTE_PASSPORT, lambda a: [a["registry"]], lambda a: list(a.get("readers", [])) + [a["host"]],
                    ensure=lambda a: int(a["gpuCount"]) > 0)


@passport.choice("Passport_SetSuspended", lambda a, c: [a["registry"]])
def _set_suspended(ctx, a, c):
    return ctx.create(T.COMPUTE_PASSPORT, dict(a, suspended=bool(c["flag"])))


attestation_state = template(T.ATTESTATION_STATE, lambda a: [a["registry"]], lambda a: a.get("readers", []))


def _att_quorum(state: dict, c: dict) -> bool:
    ks = keyset_of(state["keyset"])
    msg = attestation_message({"universeId": state["universeId"], "passportId": state["passportId"],
                               "measurementHash": c["measurementHash"], "eatHash": c["eatHash"], "nonce": c["nonce"],
                               "issuedAtMicros": C.to_us(c["issuedAt"]), "validUntilMicros": C.to_us(c["validUntil"])},
                              keyset_hash(ks))
    return quorum_ok(msg, [tuple(s) for s in c.get("sigs", [])], ks)


@attestation_state.choice("Attestation_Record", lambda a, c: [a["registry"]])
def _record(ctx, a, c):
    issued, valid = secs(c["issuedAt"]), secs(c["validUntil"])
    last = a.get("lastIssuedAt")
    ctx.require(last is None or issued > secs(last), "labs/AttestationReplay", issuedAt=issued)
    ctx.require(valid > issued, "labs/BadValidity", validUntil=valid)
    ctx.require(ctx.ledger_time_ge(c["issuedAt"]), "labs/FutureAsOf", asOf=issued)
    ctx.require(_att_quorum(a, c), "labs/QuorumNotMet")
    state = ctx.create(T.ATTESTATION_STATE, dict(a, lastIssuedAt=c["issuedAt"]))
    pod = ctx.create(T.POD_ATTESTATION, {
        "registry": a["registry"], "readers": a.get("readers", []), "passportId": a["passportId"],
        "measurementHash": c["measurementHash"], "eatHash": c["eatHash"], "nonce": c["nonce"],
        "issuedAt": c["issuedAt"], "validUntil": c["validUntil"], "keyset": a["keyset"],
        "universeId": a["universeId"], "sigs": c.get("sigs", [])})
    return [state, pod]


pod_attestation = template(T.POD_ATTESTATION, lambda a: [a["registry"]], lambda a: a.get("readers", []))

# ``micros`` is re-exported for callers building messages by hand.
__all__ = ["keyset_of", "latest_of", "micros"]
