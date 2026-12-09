"""Ledger time and record time in the simulator (BUILD_SPEC d.4 "Ledger time", R-N05).

Daml code reads **ledger time** (chosen by the submitter, ``getTime``) only through the
``isLedgerTime*`` predicates. The sequencer stamps a **record time**; confirming participants
reject a transaction whose ledger time is more than 60 s away from its record time
(``LOCAL_VERDICT_LEDGER_TIME_OUT_OF_BOUND``). The simulator's clock is virtual and monotone.
"""

from __future__ import annotations

import datetime as dt

import pytest

from petahour_canton.config import START
from petahour_canton.errors import LabsError, TransportError
from petahour_canton.ledger import templates as T
from petahour_canton.ledger.api import ExerciseCommand, Submission
from petahour_canton.sim import CantonSim, ClockRegression, SimClock
from petahour_canton.sim import clock as C
from petahour_canton.sim.fixtures import cash_world


@pytest.fixture
def cash():
    sim = CantonSim("poc")
    alice = sim.allocate_party("alice", participant="P-U1")
    venue = sim.allocate_party("venue", participant="P-U2")
    w = cash_world(sim, [alice, venue])
    w.update(sim=sim, alice=alice, venue=venue)
    return w


def _preapproval(w, n, **kw):
    return Submission(act_as=[w["alice"]], command_id=f"time-{n}", disclosed=[w["sim"].disclose(w["rules"])],
                      commands=[ExerciseCommand(T.USDCX_RULES, w["rules"], "UsdcxRules_RequestPreapproval",
                                                {"receiver": w["alice"], "providers": []})])


def test_clock_starts_at_config_start_and_never_goes_back():
    clk = SimClock()
    assert clk.now == C.to_s(START)
    t = clk.advance(10)                               # returns whole seconds
    assert clk.now == t == C.to_s(START) + 10
    with pytest.raises(ClockRegression):
        clk.advance(-1)
    with pytest.raises(ClockRegression):
        clk.set(C.to_s(START))                        # ints are seconds throughout the sim API
    clk.set(clk.now)                                  # setting to now is allowed
    clk.advance(0.5)
    assert clk.now_us % C.US == C.US // 2             # microsecond resolution


def test_time_conversions_roundtrip():
    us = C.to_us("2027-01-04T00:00:00Z")
    assert C.to_us(dt.datetime(2027, 1, 4, tzinfo=dt.timezone.utc)) == us
    assert C.iso(us).startswith("2027-01-04T00:00:00")
    assert C.to_us(C.to_s("2027-01-04T00:00:00Z")) == us     # int means seconds
    assert C.to_us(1.5) == 1_500_000


def test_ledger_time_predicates():
    lt = C.to_us("2027-01-04T00:00:00Z")
    t = lt // C.US
    assert C.ledger_time_ge(lt, t) and C.ledger_time_le(lt, t)
    assert not C.ledger_time_gt(lt, t) and not C.ledger_time_lt(lt, t)
    assert C.ledger_time_lt(lt, t + 1) and C.ledger_time_gt(lt, t - 1)
    assert C.ledger_time_ge(lt, "2027-01-03T23:59:59Z")


@pytest.mark.parametrize("offset,ok", [(0, True), (59, True), (60, True), (-60, True), (61, False), (-61, False)])
def test_skew_bound_60s(cash, offset, ok):
    sim = cash["sim"]
    lt = sim.clock.now + offset                           # ledger_time: seconds, ISO text or datetime
    if ok:
        sim.submit(_preapproval(cash, offset), ledger_time=lt)
    else:
        end = sim.ledger_end()
        with pytest.raises(TransportError) as e:
            sim.submit(_preapproval(cash, offset), ledger_time=lt)
        assert e.value.code == "LOCAL_VERDICT_LEDGER_TIME_OUT_OF_BOUND"
        assert sim.ledger_end() == end
        assert sim.log[-1].ledger_time_us == lt * C.US    # it was sequenced (and paid) before being rejected


def test_record_time_is_the_clock(cash):
    sim = cash["sim"]
    sim.clock.advance(3600)
    r = sim.submit(_preapproval(cash, 1))
    assert C.to_us(r.record_time) == sim.clock.now_us


def _allocate(w, settle_in_s):
    sim = w["sim"]
    spec = {"transferLeg": {"sender": w["alice"], "receiver": w["venue"], "amount": "10.000000",
                            "instrumentId": {"admin": w["admin"], "id": "USDCx"}},
            "settlement": {"executor": w["venue"], "settleBefore": C.iso(sim.clock.now_us + settle_in_s * C.US)}}
    r = sim.submit(Submission(act_as=[w["alice"]], command_id="alloc", disclosed=[sim.disclose(w["rules"])],
                              commands=[ExerciseCommand(T.USDCX_RULES, w["rules"], "UsdcxRules_Allocate", {
                                  "sender": w["alice"], "spec": spec, "inputs": [w["holdings"][w["alice"]]]})]))
    return r.exercise_result


def test_is_ledger_time_ge_gates_withdraw(cash):
    """Allocation_Withdraw needs isLedgerTimeGE settleBefore: refused at T-1 s, accepted at T."""
    sim = cash["sim"]
    alloc = _allocate(cash, 3600)

    def withdraw(n, **kw):
        return sim.submit(Submission(act_as=[cash["alice"]], command_id=f"wd-{n}", commands=[ExerciseCommand(
            T.ALLOCATION, alloc, "Allocation_Withdraw", {"extraArgs": {}})]), **kw)

    sim.clock.advance(3599)
    with pytest.raises(LabsError) as e:
        withdraw(1)
    assert e.value.error_id == "labs/AllocationLocked"
    sim.clock.advance(1)
    withdraw(2)


def test_ledger_time_not_wall_clock_decides(cash):
    """The same command evaluated with a ledger time 30 s ahead passes before the clock gets there."""
    sim = cash["sim"]
    alloc = _allocate(cash, 30)
    sub = Submission(act_as=[cash["alice"]], command_id="wd-ahead", commands=[ExerciseCommand(
        T.ALLOCATION, alloc, "Allocation_Withdraw", {"extraArgs": {}})])
    sim.submit(sub, ledger_time=sim.clock.now + 30)       # within the 60 s skew bound
