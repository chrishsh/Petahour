"""Documentation checks as pytest tests (BUILD_SPEC f ``test_docs.py``, g.3 and h).

``scripts/check_diagrams.py`` is the single implementation of the documentation rules:

* rules 1 to 3: Mermaid, PlantUML and draw.io files are well formed;
* rule 4: every diagram is referenced, every reference resolves, and every Mermaid block
  embedded in a document equals its ``.mmd`` source;
* rule 5: every test id written in ``docs/07_test_plan.md`` exists in code (a Daml Script
  function under ``daml/test`` or a Python test under ``tests``);
* X1: every BUILD_SPEC section (c) id appears in ``docs/07_test_plan.md`` (traceability
  completeness, acceptance item h);
* X2: the copies in ``docs/design/`` match ``docs/design/SHA256SUMS``;
* X3: every g.1 document exists.

These tests run the script exactly as ``make docs-check`` does, except that rendering with
``mmdc`` / ``plantuml`` (optional tools) is skipped, and read its JSON report so that a
failure names the rule and its findings. Standard library only, no network; about a second.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_diagrams.py"

#: BUILD_SPEC c.2 numbered ids (180) plus ``T-S6`` and the ``T-PAR-*`` family.
SECTION_C_ENTRIES = 182


@pytest.fixture(scope="module")
def docs_report(tmp_path_factory):
    """Run check_diagrams.py once; return (completed process, parsed JSON report)."""
    out = tmp_path_factory.mktemp("docs_check") / "docs-check.json"
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--root", str(ROOT), "--no-render", "--report", str(out)],
        capture_output=True, text=True, timeout=300, check=False,
    )
    assert out.exists(), f"no report written; exit {proc.returncode}\n{proc.stdout[-3000:]}{proc.stderr[-2000:]}"
    return proc, json.loads(out.read_text(encoding="utf-8"))


def _rule(report: dict, rule_id: str) -> dict:
    for r in report["rules"]:
        if r["id"] == rule_id:
            return r
    raise AssertionError(f"rule {rule_id} missing from the docs-check report")


def test_docs_check_passes(docs_report):
    """``make docs-check`` equivalent: every rule passes (warnings allowed), exit status 0."""
    proc, report = docs_report
    failed = {r["id"]: r["errors"] for r in report["rules"] if r["status"] == "FAIL"}
    assert proc.returncode == 0 and report["ok"] and not failed, (failed, proc.stdout[-3000:])
    assert not report["allowPending"], "the strict run must not use --allow-pending"


def test_every_section_c_id_is_in_the_test_plan(docs_report):
    """X1: all 182 section (c) entries are listed in docs/07_test_plan.md."""
    _, report = docs_report
    x1 = _rule(report, "X1")
    assert x1["status"] == "PASS", x1["errors"]
    assert x1["checked"] >= SECTION_C_ENTRIES


def test_every_test_plan_id_exists_in_code(docs_report):
    """Rule 5: no test id in the plan is missing from daml/test or tests/."""
    _, report = docs_report
    r5 = _rule(report, "5")
    assert r5["status"] == "PASS", r5["errors"]
    assert r5["checked"] >= SECTION_C_ENTRIES


def test_design_copies_match_their_hashes(docs_report):
    """X2: docs/design/ADR and BUILD_SPEC copies are byte-identical to the recorded SHA-256."""
    _, report = docs_report
    x2 = _rule(report, "X2")
    assert x2["status"] == "PASS", (x2["errors"], x2["warnings"])
    assert x2["checked"] >= 2
