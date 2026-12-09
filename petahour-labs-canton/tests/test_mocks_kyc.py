"""KYC / sanctions screening mock (BUILD_SPEC d.5, f: test_mocks_kyc; ADR SC-08, SC-09).

EAR countries and denied parties are denied; retail is CLEAR but cannot be issued a credential
(``labs/InstitutionalOnly``); TW is CLEAR with ``LEGAL-REVIEW:TW-VASA``; ``caseRef`` is
``sha256(name|party)[:16]``; and nothing but caseRef, country, class and flags reaches the ledger.
"""

from __future__ import annotations

import hashlib
import json

import pytest

from petahour_canton.config import DAY, START
from petahour_canton.errors import LabsError
from petahour_canton.ledger import templates as T
from petahour_canton.ledger.api import CreateCommand, ExerciseCommand, Submission
from petahour_canton.mocks.kyc import (EAR_COUNTRIES, LEDGER_FIELDS, TW_FLAG, MockKyc, ScreeningResult, case_ref,
                                       issue_preflight)
from petahour_canton.sim.canton import CantonSim
from petahour_canton.sim.clock import iso

PARTY = "acme::1220aa"


def test_ear_countries_are_denied():
    kyc = MockKyc()
    assert EAR_COUNTRIES == {"CN", "RU", "IR", "KP", "SY", "CU", "BY", "MM", "VE"}
    for cc in sorted(EAR_COUNTRIES):
        r = kyc.screen("Example Compute Ltd", PARTY, cc.lower())
        assert r.decision == "Deny" and r.country == cc and f"EAR-COUNTRY:{cc}" in r.flags
        with pytest.raises(LabsError) as ex:
            issue_preflight(r)
        assert ex.value.error_id == "labs/ScreeningNotClear"
    for cc in ("CH", "SG", "US", "JP", "DE"):
        assert kyc.screen("Example Compute Ltd", PARTY, cc).decision == "Clear"


def test_denied_party_list():
    r = MockKyc().screen("Shadow Compute Trading Ltd", PARTY, "CH")
    assert r.decision == "Deny" and r.flags == ("DENIED-PARTY",)


def test_retail_is_clear_but_not_issuable():
    r = MockKyc().screen("Jo Example", PARTY, "CH", "retail")
    assert r.decision == "Clear" and r.investorClass == "retail"
    with pytest.raises(LabsError) as ex:
        issue_preflight(r)
    assert ex.value.error_id == "labs/InstitutionalOnly"


def test_taiwan_gets_the_legal_review_flag():
    r = MockKyc().screen("Formosa GPU Co", PARTY, "TW")
    assert r.decision == "Clear" and r.flags == (TW_FLAG,) and TW_FLAG == "LEGAL-REVIEW:TW-VASA"
    issue_preflight(r)                                                   # passes
    unflagged = ScreeningResult(r.subject, r.caseRef, "Clear", "institutional", "TW", (), r.screenedAt)
    with pytest.raises(LabsError, match="ScreeningNotClear"):
        issue_preflight(unflagged)
    assert MockKyc().screen("Formosa GPU Co", PARTY, "TW", "retail").flags == (TW_FLAG,)


def test_case_ref_is_sha256_prefix():
    name = "Example Compute Ltd"
    r = MockKyc().screen(name, PARTY, "CH")
    assert r.caseRef == hashlib.sha256(f"{name}|{PARTY}".encode()).hexdigest()[:16] == case_ref(name, PARTY)
    assert len(r.caseRef) == 16 and int(r.caseRef, 16) >= 0
    assert case_ref(name, "other::1220bb") != r.caseRef                   # bound to the party too


def test_no_pii_on_the_ledger():
    kyc = MockKyc(provider="kyc-provider::1220cc")
    name = "Example Compute Ltd"
    r = kyc.screen(name, PARTY, "SG")
    cmd = kyc.create_command(r, "labs-compliance::1220dd")
    assert cmd.template_id == T.SCREENING_RESULT
    assert tuple(cmd.args) == LEDGER_FIELDS
    text = json.dumps(cmd.args)
    assert name not in text and "Example" not in text
    assert kyc.case_file[r.caseRef]["name"] == name                      # PII stays in the provider's file
    assert cmd.args["decision"] == "Clear" and cmd.args["screenedAt"] == "2027-01-04T00:00:00Z"


def test_input_validation():
    kyc = MockKyc()
    with pytest.raises(ValueError):
        kyc.screen("X", PARTY, "TWN")
    with pytest.raises(ValueError):
        kyc.screen("X", PARTY, "CH", "whale")
    assert MockKyc(clock=lambda: START + 5).screen("X", PARTY, "CH").screenedAt == START + 5


@pytest.fixture
def compliance_world():
    sim = CantonSim("poc")
    p = {k: sim.allocate_party(f"{k}-kycmocktest", participant="P-U1") for k in ("provider", "compliance", "officer", "ops", "subject")}
    kyc = MockKyc(provider=p["provider"], clock=lambda: sim.clock.now)
    deleg = sim.submit(Submission(act_as=[p["compliance"]], commands=[CreateCommand(T.COMPLIANCE_DELEGATION, {
        "compliance": p["compliance"], "officer": p["officer"], "ops": p["ops"], "provider": p["provider"],
        "members": [p["compliance"]], "threshold": 1})])).created_cid(T.COMPLIANCE_DELEGATION)
    return {"sim": sim, "p": p, "kyc": kyc, "deleg": deleg}


def _issue(w, screening_cid):
    p, sim = w["p"], w["sim"]
    return sim.submit(Submission(act_as=[p["officer"]], read_as=[p["compliance"]], commands=[ExerciseCommand(
        T.COMPLIANCE_DELEGATION, w["deleg"], "Compliance_Issue",
        {"screeningCid": screening_cid, "tier": "Participant", "kycExpiry": iso((sim.clock.now + 365 * DAY) * 10**6)})]))


def test_screening_result_on_simulated_ledger(compliance_world):
    w = compliance_world
    p, sim, kyc = w["p"], w["sim"], w["kyc"]
    r = kyc.screen("Example Compute Ltd", p["subject"], "SG")
    cid = kyc.submit(sim, r, p["compliance"])
    seen = [e for e in sim.active_contracts([p["compliance"]], [T.SCREENING_RESULT]) if e.contract_id == cid]
    assert seen and seen[0].args["caseRef"] == r.caseRef and "Example" not in json.dumps(seen[0].args)
    assert not sim.active_contracts([p["subject"]], [T.SCREENING_RESULT])    # the subject is not a stakeholder
    cred = _issue(w, cid).created(T.LABS_MEMBER)
    assert len(cred) == 1 and cred[0].args["caseRef"] == r.caseRef and cred[0].args["member"] == p["subject"]


@pytest.mark.xfail(strict=True, raises=pytest.fail.Exception,
                   reason="sim Compliance_Issue (E2.2b, sim/handlers/membership.py) checks a 'status' field and "
                          "ignores decision / investorClass / TW flag of b.6; Labs.Membership refuses these")
def test_simulated_issue_refuses_deny_and_retail(compliance_world):
    w = compliance_world
    p, sim, kyc = w["p"], w["sim"], w["kyc"]
    denied = kyc.submit(sim, kyc.screen("Example Compute Ltd", p["subject"], "RU"), p["compliance"])
    with pytest.raises(LabsError, match="ScreeningNotClear"):
        _issue(w, denied)
    retail = kyc.submit(sim, kyc.screen("Jo Example", p["subject"], "CH", "retail"), p["compliance"])
    with pytest.raises(LabsError, match="InstitutionalOnly"):
        _issue(w, retail)
