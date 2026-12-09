"""``Labs.Membership`` (BUILD_SPEC b.6): KYC screening results, credentials and the freeze list.

Canton/Daml concept
-------------------
Eligibility is an on-ledger fact: a ``LabsMember`` credential signed by ``labs-compliance``
(a decentralized 2-of-3 party) and the absence of the party from the single ``FreezeList``.
The compliance officer acts through ``ComplianceDelegation``: it may issue a credential only
against a provider's ``ScreeningResult`` that is CLEAR, freeze immediately, and unfreeze only
with a 2-of-3 approval. No personal data is on the ledger: ``caseRef`` is a hash prefix.
"""

from __future__ import annotations

from ...ledger import templates as T
from . import template

screening = template(T.SCREENING_RESULT, lambda a: [a["provider"]], lambda a: [a["compliance"]])
member = template(T.LABS_MEMBER, lambda a: [a["compliance"]], lambda a: [a["member"], a["ops"]])
freeze_list = template(T.FREEZE_LIST, lambda a: [a["compliance"]], lambda a: [a["ops"]])
delegation = template(T.COMPLIANCE_DELEGATION, lambda a: [a["compliance"]], lambda a: [a["officer"]])


@delegation.choice("Compliance_Issue", lambda a, c: [a["officer"]], consuming=False)
def _issue(ctx, a, c):
    s = ctx.fetch(c["screeningCid"], T.SCREENING_RESULT)
    ctx.require(s.get("status", "CLEAR") == "CLEAR", "labs/ScreeningNotClear", status=s.get("status"))
    ctx.require(s["compliance"] == a["compliance"], "labs/ScreeningNotClear", status="wrong compliance party")
    return ctx.create(T.LABS_MEMBER, {"compliance": a["compliance"], "ops": a["ops"], "member": s["subject"],
                                      "tier": c["tier"], "caseRef": s["caseRef"], "kycExpiry": c["kycExpiry"]})


@delegation.choice("Compliance_Renew", lambda a, c: [a["officer"]], consuming=False)
def _renew(ctx, a, c):
    cred = ctx.fetch(c["credentialCid"], T.LABS_MEMBER)
    ctx.archive(c["credentialCid"], T.LABS_MEMBER)
    return ctx.create(T.LABS_MEMBER, dict(cred, kycExpiry=c["kycExpiry"]))


@delegation.choice("Compliance_Freeze", lambda a, c: [a["officer"]], consuming=False)
def _freeze(ctx, a, c):
    fl = ctx.fetch(c["freezeCid"], T.FREEZE_LIST)
    ctx.archive(c["freezeCid"], T.FREEZE_LIST)
    frozen = sorted(set(fl.get("frozen", [])) | {c["party"]})
    return ctx.create(T.FREEZE_LIST, dict(fl, frozen=frozen, version=int(fl["version"]) + 1))


@delegation.choice("Compliance_Unfreeze", lambda a, c: [a["officer"]], consuming=False)
def _unfreeze(ctx, a, c):
    approvals = set(c.get("approvals", []))
    ctx.require(approvals <= set(a["members"]) and len(approvals) >= int(a["threshold"]), "labs/VoteThreshold",
                approvals=len(approvals), threshold=a["threshold"])
    fl = ctx.fetch(c["freezeCid"], T.FREEZE_LIST)
    ctx.archive(c["freezeCid"], T.FREEZE_LIST)
    frozen = sorted(set(fl.get("frozen", [])) - {c["party"]})
    return ctx.create(T.FREEZE_LIST, dict(fl, frozen=frozen, version=int(fl["version"]) + 1))
