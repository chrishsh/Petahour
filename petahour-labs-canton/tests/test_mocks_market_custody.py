"""Silicon Data-style feed and warehouse custodian mocks (BUILD_SPEC d.5).

The vendor feed starts at the report levels, walks deterministically per seed with a 2% daily
sigma, applies a scheduled -60% shock, labels its schema ASSUMED and enforces the demo API key.
The custodian's ``bailmentHash`` is sha256 of the canonical JSON of the bailment terms, and the
``BailmentRecord`` it creates is visible to its readers on the simulated ledger.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import statistics
from decimal import Decimal

import pytest

from petahour_canton.config import DAY, START
from petahour_canton.ledger import templates as T
from petahour_canton.mocks import Mocks
from petahour_canton.mocks.silicon_data import (API_KEY, ASSUMED_SCHEMA, TICKERS, MockHttpError, SiliconDataFeed,
                                                check_api_key)
from petahour_canton.mocks.warehouse import MockCustodian, bailment_hash, canonical_bailment_json
from petahour_canton.sim.canton import CantonSim


# --- the vendor feed ---------------------------------------------------------------------------------

def test_starting_levels_and_assumed_schema():
    f = SiliconDataFeed()
    assert {t: f.level(t, 0) for t in TICKERS} == {"SDB200RT": Decimal("6.4400"), "SDH100RT": Decimal("2.9500"),
                                                   "SDA100RT": Decimal("1.8000")}
    body = f.latest("SDB200RT")
    assert body["schema"] == ASSUMED_SCHEMA and "ASSUMED" in body["schema"] and body["simulated"] is True
    assert body["price"] == "6.4400" and body["asOf"] == START and body["unit"] == "GPU-hour"
    with pytest.raises(KeyError):
        f.level("NOPE", 0)


def test_seeded_walk_is_reproducible_with_two_percent_sigma():
    a, b, c = SiliconDataFeed(seed=1), SiliconDataFeed(seed=1), SiliconDataFeed(seed=2)
    assert [a.level("SDB200RT", d) for d in range(50)] == [b.level("SDB200RT", d) for d in range(50)]
    assert [a.level("SDB200RT", d) for d in range(1, 50)] != [c.level("SDB200RT", d) for d in range(1, 50)]
    path = a._path("SDB200RT", 2_000)
    rets = [math.log(path[i + 1] / path[i]) for i in range(2_000)]
    assert 0.018 < statistics.pstdev(rets) < 0.022
    fork = copy.deepcopy(a)                                   # forks (World.fork) continue identically
    assert fork.level("SDH100RT", 77) == a.level("SDH100RT", 77)


def test_scheduled_crash_shock():
    base, shocked = SiliconDataFeed(), SiliconDataFeed()
    shocked.schedule_shock(10, -0.60, "SDB200RT")
    for d in range(10):
        assert shocked.level("SDB200RT", d) == base.level("SDB200RT", d)
    ratio = float(shocked.level("SDB200RT", 10)) / float(base.level("SDB200RT", 10))
    assert abs(ratio - 0.40) < 0.001
    assert shocked.level("SDH100RT", 10) == base.level("SDH100RT", 10)          # other tickers untouched
    with pytest.raises(ValueError):
        shocked.schedule_shock(5, -0.5, "SDB200RT")                              # already computed
    shocked.advance_day(10)
    assert shocked.latest("SDB200RT")["day"] == 10 and len(shocked.history("SDB200RT", 5)) == 5


def test_api_key_required():
    check_api_key({"X-API-Key": API_KEY})
    check_api_key({"x-api-key": API_KEY})                                         # header names are case-insensitive
    for headers in ({}, {"X-API-Key": "wrong"}, {"Authorization": API_KEY}):
        with pytest.raises(MockHttpError) as ex:
            check_api_key(headers)
        assert ex.value.status == 401


# --- the custodian -------------------------------------------------------------------------------------

def test_bailment_hash_is_sha256_of_canonical_json():
    expiry = START + 30 * DAY
    text = canonical_bailment_json("pp-0001", "host1::1220", 720, expiry, "TPE-DC1")
    assert json.loads(text) == {"passportId": "pp-0001", "host": "host1::1220", "gpuHours": 720,
                                "expiry": "2027-02-03T00:00:00Z", "location": "TPE-DC1"}
    assert text == json.dumps(json.loads(text), sort_keys=True, separators=(",", ":"))
    b = MockCustodian(party="custodian::1220").bail("pp-0001", "host1::1220", 720, expiry, now=START)
    assert b.bailment_hash == hashlib.sha256(text.encode()).hexdigest() == bailment_hash("pp-0001", "host1::1220", 720, expiry)
    assert b.location == "TPE-DC1" and b.expiry == "2027-02-03T00:00:00Z"
    assert bailment_hash("pp-0001", "host1::1220", 721, expiry) != b.bailment_hash
    with pytest.raises(ValueError):
        MockCustodian().bail("pp-0001", "h", 0, expiry)
    with pytest.raises(ValueError):
        MockCustodian().bail("pp-0001", "h", 10, START - 1, now=START)


def test_bailment_record_on_simulated_ledger():
    sim = CantonSim("poc")
    custodian = sim.allocate_party("custodian-whmocktest")
    host = sim.allocate_party("host1-whmocktest")
    ops = sim.allocate_party("ops-whmocktest")
    cust = MockCustodian(party=custodian)
    b = cust.bail("pp-0001", host, 720, sim.clock.now + 30 * DAY, now=sim.clock.now)
    cid = cust.submit(sim, b, [host, ops])
    for reader in (host, ops):
        seen = [e for e in sim.active_contracts([reader], [T.BAILMENT_RECORD]) if e.contract_id == cid]
        assert seen and seen[0].args["bailmentHash"] == b.bailment_hash and seen[0].args["location"] == "TPE-DC1"
    stranger = sim.allocate_party("stranger-whmocktest")
    assert not sim.active_contracts([stranger], [T.BAILMENT_RECORD])


def test_mocks_bundle_wires_everything():
    m = Mocks.default()
    assert m.tcpi.engine.reference is m.feed and m.federation.keyset.keyset_id == "tcpi-fed-v1"
    assert m.attestation.federation.keyset.keyset_id == "attest-fed-v1" and m.nras is m.attestation.nras
    assert m.custodian.location == "TPE-DC1"
    fork = copy.deepcopy(m)
    assert fork.feed.level("SDB200RT", 3) == m.feed.level("SDB200RT", 3)
