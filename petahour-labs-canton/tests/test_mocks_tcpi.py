"""TCPI engine and federation mock (BUILD_SPEC d.5, f: test_mocks_tcpi).

Covers the winsorized VWAP, half-even rounding to 8 dp, the 500 GPU-h sunset with carry-forward,
the local 25% limit, the golden hashes and message of c.3, any-2-of-3 signing checked with
``crypto.canonical.quorum_ok`` / ``crypto.secp.verify``, and publication through the simulator,
whose ``TcpiFeed_Publish`` re-verifies the signatures (the Daml check, executed in Python).
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from decimal import Decimal
from itertools import combinations

import pytest

from petahour_canton.config import DAY, START
from petahour_canton.crypto import canonical as C
from petahour_canton.crypto import secp as S
from petahour_canton.errors import LabsError
from petahour_canton.ledger import templates as T
from petahour_canton.ledger.api import Submission
from petahour_canton.mocks import tcpi_federation as TF
from petahour_canton.mocks.silicon_data import SiliconDataFeed
from petahour_canton.mocks.tcpi_federation import (Federation, SignerRefusal, TcpiDesk, TcpiEngine, TcpiPrint, Trade,
                                                   create_feed_command, publish, vwap, weighted_median,
                                                   winsorize, winsorized_vwap)
from petahour_canton.reference.oracle import deviation_bps
from petahour_canton.sim.canton import CantonSim

GOLDEN_TRADES = [["t-0001", 300.0, 3.7], ["t-0002", 252.0, 3.6]]
GOLDEN_INPUTS = "9263f94b88e4bd0224e7f9d0ff8fab7092c91a305e355e546c70e3dfd13db31e"
GOLDEN_METH = "ae129e381d17c91ea94102897eaa05619bd3df1a2c9b139044620bbc6390fb3d"
GOLDEN_KEYSET = "ac3bc567cb1f3f989cb4ff9bdf994a25cec7fba20d439cdc4363bc50a893d2a6"
GOLDEN_MSG_SHA = "06de0215eafd5cd74f88564a9d142336e74027f930434cc3ef9bd5fca2bd76f0"


def _t(rows):
    return [Trade.of(r) for r in rows]


def _golden_print(**over) -> TcpiPrint:
    p = TcpiPrint("petahour-poc", "TCPI-B200", 1, 1_799_020_800_000_000, Decimal("3.68"), 936, GOLDEN_METH,
                  GOLDEN_INPUTS, False, "MANUAL")
    return dataclasses.replace(p, **over)


# --- the VWAP ----------------------------------------------------------------------------------------

def test_weighted_median_and_exact_split_midpoint():
    assert weighted_median(_t([["a", 100, 3.0], ["b", 300, 4.0], ["c", 100, 5.0]])) == Decimal("4.0")
    # 100 + 100 is exactly half of 400: the midpoint of 3.0 and 4.0
    assert weighted_median(_t([["a", 100, 3.0], ["b", 100, 3.5], ["c", 200, 4.5]])) == Decimal("4.0")


def test_winsorize_clamps_to_ten_percent_and_keeps_volume():
    honest = [["h1", 400, 3.70], ["h2", 300, 3.72], ["h3", 300, 3.75]]
    wash = ["w1", 300, 11.16]                               # a wash trade at 3x
    trades = _t(honest + [wash])
    med = weighted_median(trades)
    clamped = winsorize(trades)
    assert [t.gpu_hours for t in clamped] == [t.gpu_hours for t in trades]          # volume kept
    assert max(t.price for t in clamped) == med * Decimal("1.10")
    assert min(t.price for t in clamped) >= med * Decimal("0.90")
    plain, robust = vwap(trades), winsorized_vwap(trades)
    assert plain > Decimal("5.4")                           # the wash trade drags a plain VWAP far up
    assert abs(robust - Decimal("3.75")) < Decimal("0.15")  # the winsorized print stays near fair value
    # a low outlier is clamped the same way
    low = winsorize(_t(honest + [["w2", 300, 0.37]]))
    assert min(t.price for t in low) == weighted_median(_t(honest + [["w2", 300, 0.37]])) * Decimal("0.90")


def test_vwap_rounds_half_even_to_8dp():
    assert vwap(_t([["a", 1, "1.000000005"]])) == Decimal("1.00000000")      # tie -> even
    assert vwap(_t([["a", 1, "1.000000015"]])) == Decimal("1.00000002")      # tie -> even
    assert vwap(_t([["a", 1, "1.0000000051"]])) == Decimal("1.00000001")
    # 300 x 3.7 + 252 x 3.6 = 2017.2 over 552 h = 3.654347826... -> 3.65434783
    assert vwap(_t(GOLDEN_TRADES)) == Decimal("3.65434783")
    assert vwap(_t(GOLDEN_TRADES)).as_tuple().exponent == -8


# --- sunset, carry-forward, local limit ----------------------------------------------------------------

def test_sunset_at_500_gpu_hours_with_carry_forward():
    e = TcpiEngine()
    e.add_trades(1, [["a", 200, 3.70]])                     # 200 h < 500: the cost seed
    p1 = e.compute(1, START + 60)
    assert (p1.basis, p1.answer, p1.carried, p1.volume_gpu_hours) == ("COST-MODEL-SEED", Decimal("3.68"), False, 0)
    e.commit(p1)
    e.add_trades(2, [["b", 299, 3.90]])                     # 499 h trailing: still below, carry forward
    p2 = e.compute(2, START + DAY + 60)
    assert (p2.basis, p2.answer, p2.carried) == ("CARRIED-FORWARD", Decimal("3.68"), True)
    assert p2.inputs_hash == C.inputs_hash([])
    e.commit(p2)
    e.add_trades(3, [["c", 1, 3.90]])                       # exactly 500 h: a fresh VWAP print
    p3 = e.compute(3, START + 2 * DAY + 60)
    assert p3.trailing_volume == Decimal(500) and p3.basis == "VWAP" and not p3.carried
    assert p3.answer == Decimal("3.90000000") and p3.volume_gpu_hours == 1
    e.commit(p3)
    p4 = e.compute(4, START + 3 * DAY + 60)                 # a quiet day: carry forward
    assert (p4.basis, p4.answer, p4.carried) == ("CARRIED-FORWARD", Decimal("3.90000000"), True)
    e.commit(p4)
    e.add_trades(40, [["d", 10, 3.95]])                     # the 30-day window rolled: 10 h only
    p5 = e.compute(40, START + 39 * DAY + 60)
    assert p5.trailing_volume == Decimal(10) and p5.carried and p5.answer == Decimal("3.90000000")


def test_local_25pct_limit_matches_ledger_rule():
    e = TcpiEngine()
    e.commit(e.compute(1, START + 60, answer="3.68"))
    # bps = floor(|new - prev| x 10000 / prev); 2,500 is allowed, 2,501 is not (the ledger uses >)
    for ok in ("4.60", "2.76", "4.60036799"):
        assert e.compute(2, START + DAY, answer=ok).answer == Decimal(ok)
    assert deviation_bps(368_000_000, 460_036_799) == 2_500
    with pytest.raises(LabsError) as ex:
        e.compute(2, START + DAY, answer="4.60036800")
    assert ex.value.error_id == "labs/DeviationTooLarge" and ex.value.meta["bps"] == "2501"
    with pytest.raises(LabsError) as ex:
        e.compute(2, START + DAY, answer="1.4614")          # the S6 crash print without the flag
    assert ex.value.error_id == "labs/DeviationTooLarge"
    assert ex.value.meta["bps"] == str(deviation_bps(368_000_000, 146_140_000))
    p = e.compute(2, START + DAY, answer="1.4614", emergency=True)   # a signed emergency print passes
    assert p.emergency and p.answer == Decimal("1.46140000")
    # trades that would move the VWAP > 25% are refused the same way
    e.add_trades(2, [["x", 600, 5.00]])
    with pytest.raises(LabsError, match="DeviationTooLarge"):
        e.compute(2, START + DAY)


def test_day_and_asof_must_increase_locally():
    e = TcpiEngine()
    e.commit(e.compute(5, START + 100))
    with pytest.raises(LabsError, match="DayNotIncreasing"):
        e.compute(5, START + 200)
    with pytest.raises(LabsError, match="AsOfNotIncreasing"):
        e.compute(6, START + 100)
    with pytest.raises(ValueError):
        e.add_trades(6, [["dup", 1, 3.7], ["dup", 1, 3.7]])


def test_reference_band_is_informational():
    feed = SiliconDataFeed()
    e = TcpiEngine(reference=feed)
    p = e.compute(1, START + 60)
    assert p.sanity["inBand"] and p.sanity["ticker"] == "SDB200RT" and "ASSUMED" in p.sanity["schema"]
    q = e.compute(1, START + 60, answer="0.0368")           # a decimal slip: flagged, not blocked here
    assert q.sanity["inBand"] is False


# --- golden values of c.3 ------------------------------------------------------------------------------

def test_inputs_hash_and_methodology_golden():
    e = TcpiEngine()
    e.add_trades(1, GOLDEN_TRADES)
    p = e.compute(1, START + 60)
    assert p.inputs_hash == GOLDEN_INPUTS
    assert p.methodology_hash == GOLDEN_METH == C.methodology_hash("TCPI-v0.2-PoC")
    assert p.volume_gpu_hours == 552


def test_canonical_message_golden():
    fed = Federation()
    assert fed.keyset_hash == GOLDEN_KEYSET
    msg = fed.tcpi_message(_golden_print().fields())
    assert msg.startswith("PETAHOUR-TCPI-V1|petahour-poc|TCPI-B200|day=1|asOf=1799020800000000|answer=3.68000000|vol=936|")
    assert msg.endswith(f"|emergency=0|keyset={GOLDEN_KEYSET}")
    assert hashlib.sha256(msg.encode("utf-8")).hexdigest() == GOLDEN_MSG_SHA
    assert C.to_hex(msg) == msg.encode("utf-8").hex()       # the bytes Daml's toHex feeds to secp256k1


def test_signatures_equal_the_vector_file(vectors_dir):
    """RFC 6979 signing is deterministic, so the federation reproduces the c.3 vectors byte for byte."""
    data = json.loads((vectors_dir / "tcpi_vectors.json").read_text())
    fed = Federation()
    assert data["keyset"]["keys"] == list(fed.keyset.keys) and data["keysetHash"] == fed.keyset_hash
    for case in data["cases"]:
        if case["expect"] != "ok":
            continue
        assert fed.tcpi_message(case["fields"]) == case["message"]
        signers = [i for i, _ in case["sigs"]]
        assert [list(s) for s in fed.sign_round(case["fields"], signers)] == case["sigs"]


# --- 2-of-3 ----------------------------------------------------------------------------------------------

def test_any_two_of_three_verify_against_crypto():
    fed = Federation()
    fields = _golden_print().fields()
    msg = fed.tcpi_message(fields)
    for k in (2, 3):
        for signers in combinations(range(3), k):
            sigs = fed.sign_round(fields, signers)
            assert [i for i, _ in sigs] == list(signers)
            assert fed.verify_round(fields, sigs) and C.quorum_ok(msg, sigs, fed.keyset)
            for i, der in sigs:                             # each signature checks with crypto/ alone
                assert S.verify(der, msg, fed.keyset.keys[i]) and S.is_low_s(der)
    assert fed.sign_round(fields, (2, 0)) == fed.sign_round(fields, (0, 2))    # always ascending


def test_quorum_failures():
    fed = Federation()
    fields = _golden_print().fields()
    s = dict(fed.sign_round(fields, (0, 1, 2)))
    assert not fed.verify_round(fields, [(0, s[0])])                          # one signature
    assert not fed.verify_round(fields, [(2, s[2]), (0, s[0])])               # descending
    assert not fed.verify_round(fields, [(0, s[0]), (0, s[0])])               # duplicate
    assert not fed.verify_round(fields, [(0, s[0]), (1, s[2])])               # signature under the wrong key
    outsider = S.Signer(3).sign(fed.tcpi_message(fields))
    assert not fed.verify_round(fields, [(0, s[0]), (1, outsider)])           # a key not in the keyset
    tampered = dict(fields, answer="3.69000000")
    assert not fed.verify_round(tampered, [(0, s[0]), (2, s[2])])             # signed numbers changed
    with pytest.raises(ValueError):
        fed.sign_round(fields, (0, 0))
    with pytest.raises(ValueError):
        fed.sign_round(fields, (0, 3))


def test_signers_refuse_rounds_they_cannot_reproduce():
    e = TcpiEngine()
    e.add_trades(1, GOLDEN_TRADES)
    p = e.compute(1, START + 60)
    fed = Federation()
    good = fed.sign_print(p)
    assert fed.verify_round(good.fields, good.sigs)
    forged = dataclasses.replace(p, trades=tuple(_t([["t-0001", 300.0, 3.7], ["t-0002", 252.0, 4.6]])))
    with pytest.raises(SignerRefusal):
        fed.sign_print(forged)
    with pytest.raises(SignerRefusal):
        fed.sign_round(dict(p.fields(), methodologyHash="00" * 32), (0, 2))


# --- publication through the simulator -----------------------------------------------------------------

@pytest.fixture
def oracle():
    sim = CantonSim("poc")
    publisher = sim.allocate_party("petahour-oracle-mocktest")
    reader = sim.allocate_party("labs-reader-mocktest")
    desk = TcpiDesk()
    tx = sim.submit(Submission(act_as=[publisher], commands=[create_feed_command(publisher, [reader], desk.federation)]))
    return {"sim": sim, "publisher": publisher, "reader": reader, "desk": desk, "feed": tx.created_cid(T.TCPI_FEED)}


def test_publish_on_simulated_ledger(oracle):
    sim, desk = oracle["sim"], oracle["desk"]
    sim.clock.advance(60)
    desk.engine.add_trades(1, GOLDEN_TRADES)
    signed = desk.close_day(1, sim.clock.now)
    out = publish(sim, oracle["publisher"], oracle["feed"], signed, engine=desk.engine)
    assert desk.engine.last is signed.print
    rnd = [e for e in sim.active_contracts([oracle["reader"]], [T.TCPI_ROUND]) if e.contract_id == out.round_cid][0]
    assert rnd.args["roundId"] == 1 and rnd.args["inputsHash"] == GOLDEN_INPUTS
    assert [tuple(s) for s in rnd.args["sigs"]] == list(signed.sigs)
    # next day with signers 1 and 2: any two of three are accepted on-ledger
    sim.clock.advance(DAY)
    desk.engine.add_trades(2, [["t-0003", 300, 3.66]])
    signed2 = desk.close_day(2, sim.clock.now, signers=(1, 2))
    out2 = publish(sim, oracle["publisher"], out.feed_cid, signed2, engine=desk.engine)
    feed = [e for e in sim.active_contracts([oracle["reader"]], [T.TCPI_FEED]) if e.contract_id == out2.feed_cid][0]
    assert feed.args["latest"]["roundId"] == 2


def test_ledger_refuses_what_the_mock_refuses(oracle):
    sim, desk = oracle["sim"], oracle["desk"]
    sim.clock.advance(60)
    out = publish(sim, oracle["publisher"], oracle["feed"], desk.close_day(1, sim.clock.now), engine=desk.engine)
    sim.clock.advance(DAY)
    # one signature only: QuorumNotMet on-ledger, engine unchanged
    p = desk.engine.compute(2, sim.clock.now)
    one = TF.SignedRound(p, desk.federation.tcpi_message(p.fields()), tuple(desk.federation.sign_round(p.fields(), (1,))))
    with pytest.raises(LabsError) as ex:
        publish(sim, oracle["publisher"], out.feed_cid, one, engine=desk.engine)
    assert ex.value.error_id == "labs/QuorumNotMet" and desk.engine.last.day == 1
    # a > 25% move that bypasses the local check is refused by the ledger with the same id
    crash = dataclasses.replace(p, answer=Decimal("1.4614"))
    signed = desk.federation.sign_print(crash)
    with pytest.raises(LabsError) as ex:
        publish(sim, oracle["publisher"], out.feed_cid, signed)
    assert ex.value.error_id == "labs/DeviationTooLarge"
    assert ex.value.meta["bps"] == str(deviation_bps(368_000_000, 146_140_000))
    # flagged emergency (and signed as such) it is accepted
    emergency = desk.close_day(2, sim.clock.now, answer="1.4614", emergency=True)
    assert "|emergency=1|" in emergency.message
    publish(sim, oracle["publisher"], out.feed_cid, emergency, engine=desk.engine)
    assert desk.engine.last.answer == Decimal("1.46140000")
