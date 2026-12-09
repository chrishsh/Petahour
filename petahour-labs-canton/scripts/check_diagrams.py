#!/usr/bin/env python3
"""Documentation checks for Petahour Labs on Canton (BUILD_SPEC g.3, `make docs-check`).

The six rules of BUILD_SPEC g.3, in order:

1. Every ``.mmd`` file's first non-comment line starts with one of ``flowchart``,
   ``graph``, ``sequenceDiagram``, ``classDiagram``, ``stateDiagram-v2``, ``gantt``.
   Blank lines and Mermaid comments/directives (lines starting with ``%%``) are
   skipped.
2. Every ``.puml`` file has balanced ``@startuml`` and ``@enduml`` (at least one
   block, never nested, never left open).
3. Every ``.drawio`` file parses as XML with root ``mxfile``, contains at least one
   ``mxGraphModel`` and at least 10 ``mxCell`` elements. Compressed draw.io pages
   (base64 + raw deflate + URL-encoding inside ``<diagram>``) are decoded first.
4. Every diagram file is referenced by a doc; every referenced file exists; and a
   fenced ```` ```mermaid ```` block embedded in a doc equals its ``.mmd`` source.
   "Docs" are ``README.md`` and ``docs/**/*.md`` except the verbatim design copies
   in ``docs/design/``. Relative Markdown links are checked too; links into the
   generated ``build/`` folder are noted, not checked.
5. Every test id in ``docs/07_test_plan.md`` exists in ``daml/test/**`` (as
   ``t_<fam>_<nn>_...``) or in ``tests/`` (as ``def test_...`` or a
   ``test_*.py`` module; a pytest node id ``test_x.py::test_y`` requires
   ``def test_y`` inside ``tests/**/test_x.py``).
6. If ``mmdc`` or ``plantuml`` is on PATH, render to ``build/diagrams/`` and fail
   on render errors; otherwise print "render skipped".

Extra checks (labelled X1..X3; the acceptance list in BUILD_SPEC h asks docs-check
to include the traceability check):

X1. Traceability completeness: every test id of BUILD_SPEC section (c) (read from
    the copy ``docs/design/BUILD_SPEC.md``) appears in ``07_test_plan.md``, either
    literally or inside an explicit range or list (``T-ORA-01..06``,
    ``T-RCP-01, 02, 05``). A family wildcard (``T-KYC-*``) does not count.
X2. The design copies in ``docs/design/`` are in sync: their SHA-256 must match
    ``docs/design/SHA256SUMS`` when that file exists, and the originals in
    ``$PETAHOUR_DESIGN_SRC`` (``ADR.md``, ``BUILD_SPEC.md``) when that variable is
    set. ``--write-design-hashes`` (re)writes SHA256SUMS.
X3. Presence of the files listed in BUILD_SPEC g.1 (warnings only).

Conventions for doc authors (so rule 4 can pair an embedded block with its file):

- put ``%% source: diagrams/<name>.mmd`` as a line inside the embedded block, or
- mention the ``.mmd`` path in the prose just above the block (the last ``.mmd``
  reference since the previous code block is used), or
- make the block identical (modulo trailing spaces and blank edge lines) to some
  ``.mmd`` file. ``%% source:`` lines are ignored when comparing.

Test id syntax understood by rule 5 and X1: ``T-<FAM>-<nn>``; ranges
``T-<FAM>-<nn>..<mm>`` (also with an en dash); lists ``T-<FAM>-<nn>, <nn>, <nn>..<mm>``
(two-digit continuation numbers only); wildcards ``T-<FAM>-*``; and the
id-less forms ``T-S6``, ``T-PAR-*``, ``T-MUT``. Python tests are named by their
function (``test_s6_pins``), module (``test_mocks_kyc``, ``test_docs.py``),
parametrised name (``test_mutant_killed[01..41]``) or a glob (``test_mocks_*``).
Special Daml mappings: ``T-PAR-*`` -> any ``trace_<name>`` in daml/test;
``T-S6`` -> ``t_s6...`` or a ``Test/S6.daml`` module; ``T-RES-01`` -> ``t_res_01_``
or ``checkReserve``; ``T-MUT-<nn>`` -> ``mut_<nn>``. An id that exists only as a
Python test (``def test_..._lend_01...``) passes and is listed in the notes.

No network access. Standard library only. Exit status: 0 when every rule
passes (warnings allowed), 1 when any rule fails, 2 on usage errors.

Usage:
    python3 scripts/check_diagrams.py [--root DIR] [--report FILE] [-v]
                                      [--allow-pending] [--no-render] [--print-ids]
``--allow-pending`` downgrades "not written yet" findings (rule 5 ids that have
no test yet, a missing 07_test_plan.md, X1 gaps) to warnings, for use while the
build is in progress. ``make docs-check`` runs strictly by default; pass
``DOCS_CHECK_FLAGS=--allow-pending`` for an interim run.

From Python (for example ``tests/test_docs.py``)::

    ok, rules = run_checks(root, allow_pending=False, render=False)
"""

from __future__ import annotations

import argparse
import base64
import difflib
import fnmatch
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.parse
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path

DEFAULT_ROOT = Path(__file__).resolve().parents[1]

MERMAID_KINDS = ("flowchart", "graph", "sequenceDiagram", "classDiagram", "stateDiagram-v2", "gantt")
MERMAID_HEAD = re.compile(r"^(?:%s)(?:\s|;|$)" % "|".join(re.escape(k) for k in MERMAID_KINDS))
DIAGRAM_SUFFIXES = (".mmd", ".puml", ".drawio")

# Test id families of BUILD_SPEC section (c). Tokens such as "T-ID" in prose are ignored.
KNOWN_FAMILIES = {
    "ORA", "RCP", "LEND", "FEE", "FLY", "INV", "PAR", "BATCH", "ESC", "HARD", "MATH",
    "TIME", "KYC", "ATT", "GOV", "RES", "CASH", "S6", "MUT",
}
IGNORED_TOKENS = {"ID", "IDS"}

# Files required by BUILD_SPEC g.1 (relative to docs/), checked by X3.
G1_FILES = [
    "README.md", "design/ADR-001-citadel-gs.md", "design/BUILD_SPEC.md",
    "01_functional_architecture.md", "diagrams/functional.mmd",
    "02_technical_architecture.md", "diagrams/deployment_prod.mmd", "diagrams/deployment_prod.drawio",
    "diagrams/deployment_poc.drawio", "diagrams/components.mmd",
    "03_uml.md", "diagrams/class_labs.puml", "diagrams/class_labs.mmd",
    "04_sequences.md", "diagrams/seq_borrow.mmd", "diagrams/seq_liquidation.mmd",
    "diagrams/seq_settle_waterfall.mmd", "diagrams/seq_oracle_publish.mmd", "diagrams/seq_reassignment.mmd",
    "05_state_machines.md", "diagrams/state_loan.mmd", "diagrams/state_intent.mmd", "diagrams/state_receipt.mmd",
    "06_implementation_plan.md", "diagrams/gantt.mmd",
    "07_test_plan.md", "08_threat_model.md", "09_runbook.md", "10_evm_to_canton_mapping.md",
    "11_install_guide.md", "12_cost_and_performance.md",
]
# docs/design copy -> accepted names of the original in $PETAHOUR_DESIGN_SRC
DESIGN_COPIES = {"ADR-001-citadel-gs.md": ("ADR.md", "ADR-001-citadel-gs.md"), "BUILD_SPEC.md": ("BUILD_SPEC.md",)}


# ---------------------------------------------------------------------------
# Result bookkeeping
# ---------------------------------------------------------------------------
class Rule:
    """Outcome of one rule: errors fail the run, warnings and notes do not.

    A plain class rather than a dataclass on purpose: with postponed
    annotations a dataclass needs its module registered in sys.modules, which
    breaks loading this file through importlib.util.spec_from_file_location
    (as a test may do).
    """

    def __init__(self, rid: str, title: str):
        self.rid = rid
        self.title = title
        self.checked = 0
        self.errors: list = []
        self.warnings: list = []
        self.notes: list = []

    @property
    def status(self) -> str:
        if self.errors:
            return "FAIL"
        return "WARN" if self.warnings else "PASS"

    def to_json(self) -> dict:
        return {"id": self.rid, "title": self.title, "status": self.status, "checked": self.checked,
                "errors": self.errors, "warnings": self.warnings, "notes": self.notes}


def sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


class Checker:
    """Runs the rules against one project root. Messages use root-relative paths only."""

    FENCE_OPEN = re.compile(r"^(\s*)(`{3,}|~{3,})\s*([\w+-]*)")
    DIAGRAM_REF = re.compile(r"(?<![\w*.:/-])((?:\.{1,2}/)*[\w./-]*?[\w-]+\.(?:mmd|puml|drawio))(?!\w)")
    MD_LINK = re.compile(r"!?\[[^\]]*\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
    SOURCE_LINE = re.compile(r"^\s*%%\s*source:\s*(\S+)\s*$", re.I)

    TID = re.compile(r"(?<![A-Za-z0-9])T-([A-Z][A-Z0-9]*)(?:-(\d{2,3}|\*))?(?![A-Za-z0-9])")
    RANGE = re.compile(r"\s*(?:\.\.|–|—)\s*(\d{2})(?!\d)")
    LIST_ITEM = re.compile(r"\s*,\s*(\d{2})(?!\d)(?:\s*(?:\.\.|–)\s*(\d{2})(?!\d))?")
    PYID = re.compile(r"(?<![\w.-])(test_[a-z0-9_]*\*?)(\[[^\]]*\])?(?:\.py)?(?!\w)")
    # pytest node id "test_file.py::test_function": the function must be defined in that file.
    PYPAIR = re.compile(r"(?<![\w.-])(test_[a-z0-9_]+)\.py::(test_[a-z0-9_]+)")

    def __init__(self, root: Path, allow_pending: bool = False, render: bool = True):
        self.root = Path(root).resolve()
        self.docs = self.root / "docs"
        self.allow_pending = allow_pending
        self.render = render
        self.rules: list[Rule] = []

    # -- helpers ------------------------------------------------------------
    def rel(self, p: Path) -> str:
        try:
            return str(Path(os.path.normpath(p)).relative_to(self.root))
        except ValueError:
            return Path(p).name  # never print absolute paths outside the project

    def new_rule(self, rid: str, title: str) -> Rule:
        r = Rule(rid, title)
        self.rules.append(r)
        return r

    def pending(self, rule: Rule, msg: str) -> None:
        """A 'not written yet' finding: an error by default, a warning with --allow-pending."""
        (rule.warnings if self.allow_pending else rule.errors).append(msg)

    def diagram_files(self) -> list:
        if not self.docs.is_dir():
            return []
        return sorted(p for p in self.docs.rglob("*") if p.is_file() and p.suffix in DIAGRAM_SUFFIXES)

    def doc_files(self) -> list:
        """README.md plus docs/**/*.md, without the verbatim design copies."""
        docs = []
        if self.docs.is_dir():
            design = self.docs / "design"
            docs = sorted(p for p in self.docs.rglob("*.md") if design not in p.parents)
        readme = self.root / "README.md"
        return ([readme] if readme.exists() else []) + docs

    @staticmethod
    def read(p: Path) -> str:
        return Path(p).read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")

    # -- rule 1 ---------------------------------------------------------------
    def rule1(self) -> None:
        r = self.new_rule("1", "Mermaid files start with a known diagram type")
        if not self.docs.is_dir():
            r.warnings.append("docs/ not found: nothing to check")
        for f in (p for p in self.diagram_files() if p.suffix == ".mmd"):
            r.checked += 1
            first = next((ln.strip() for ln in self.read(f).splitlines()
                          if ln.strip() and not ln.strip().startswith("%%")), None)
            if first is None:
                r.errors.append(f"{self.rel(f)}: empty (no diagram line)")
            elif not MERMAID_HEAD.match(first):
                r.errors.append(f"{self.rel(f)}: first line {first[:60]!r} does not start with "
                                f"one of {', '.join(MERMAID_KINDS)}")

    # -- rule 2 ---------------------------------------------------------------
    def rule2(self) -> None:
        r = self.new_rule("2", "PlantUML files have balanced @startuml/@enduml")
        for f in (p for p in self.diagram_files() if p.suffix == ".puml"):
            r.checked += 1
            open_at, blocks, errs = None, 0, []
            for i, ln in enumerate(self.read(f).splitlines(), 1):
                s = ln.strip()
                if s.startswith("@startuml"):
                    if open_at is not None:
                        errs.append(f"line {i}: @startuml while the block opened at line {open_at} is open")
                    open_at = i
                elif s.startswith("@enduml"):
                    if open_at is None:
                        errs.append(f"line {i}: @enduml without @startuml")
                    else:
                        blocks += 1
                        open_at = None
            if open_at is not None:
                errs.append(f"@startuml at line {open_at} is never closed")
            if not blocks and not errs:
                errs.append("no @startuml ... @enduml block")
            r.errors += [f"{self.rel(f)}: {e}" for e in errs]

    # -- rule 3 ---------------------------------------------------------------
    @staticmethod
    def _inflate_drawio(text: str):
        """Decode a compressed draw.io page: base64 -> raw deflate -> URL-decoding -> XML."""
        raw = zlib.decompress(base64.b64decode(text), -15).decode("utf-8")
        return ET.fromstring(urllib.parse.unquote(raw))

    def rule3(self) -> None:
        r = self.new_rule("3", "draw.io files: <mxfile>, >=1 mxGraphModel, >=10 mxCell")
        for f in (p for p in self.diagram_files() if p.suffix == ".drawio"):
            r.checked += 1
            try:
                root = ET.parse(f).getroot()
            except ET.ParseError as e:
                r.errors.append(f"{self.rel(f)}: not well-formed XML ({e})")
                continue
            if root.tag != "mxfile":
                r.errors.append(f"{self.rel(f)}: root element is <{root.tag}>, expected <mxfile>")
                continue
            models = len(list(root.iter("mxGraphModel")))
            cells = len(list(root.iter("mxCell")))
            for page in root.iter("diagram"):
                if len(page) == 0 and (page.text or "").strip():
                    try:
                        inner = self._inflate_drawio(page.text.strip())
                    except Exception as e:  # noqa: BLE001 - report any decoding failure
                        r.errors.append(f"{self.rel(f)}: compressed page {page.get('name', '?')!r} "
                                        f"cannot be decoded ({type(e).__name__})")
                        continue
                    models += len(list(inner.iter("mxGraphModel")))  # iter() includes the root
                    cells += len(list(inner.iter("mxCell")))
                    r.notes.append(f"{self.rel(f)}: decoded compressed page {page.get('name', '?')!r}")
            if models < 1:
                r.errors.append(f"{self.rel(f)}: no mxGraphModel")
            if cells < 10:
                r.errors.append(f"{self.rel(f)}: {cells} mxCell elements (at least 10 required)")

    # -- rule 4 ---------------------------------------------------------------
    def split_fences(self, text: str):
        """Split Markdown into prose and fenced code blocks.

        Returns (prose_lines, blocks). Prose keeps the line numbering (code lines
        are blanked). Each block is (lang, start_line, end_line, content_lines,
        text_before), where text_before runs from the previous block's end.
        """
        lines = text.split("\n")
        prose, blocks = list(lines), []
        i, last_end = 0, 0
        while i < len(lines):
            m = self.FENCE_OPEN.match(lines[i])
            if not m:
                i += 1
                continue
            fence, lang = m.group(2), m.group(3).lower()
            j = i + 1
            while j < len(lines) and not lines[j].strip().startswith(fence[0] * len(fence)):
                j += 1
            blocks.append((lang, i + 1, j + 1, lines[i + 1:j], "\n".join(lines[last_end:i])))
            for k in range(i, min(j + 1, len(lines))):
                prose[k] = ""
            last_end = j + 1
            i = j + 1
        return prose, blocks

    def resolve(self, token: str, doc: Path, by_name: dict | None = None):
        """Resolve a referenced path: relative to the doc, then docs/, then the root.
        A bare file name (no '/') may also match a diagram file anywhere in docs/."""
        token = urllib.parse.unquote(token.split("#", 1)[0].split("?", 1)[0])
        if not token:
            return None
        for base in (doc.parent, self.docs, self.root):
            cand = Path(os.path.normpath(base / token))
            if cand.exists():
                return cand
        if by_name and "/" not in token and len(by_name.get(token, [])) == 1:
            return by_name[token][0]
        return None

    @classmethod
    def norm_mermaid(cls, lines) -> list:
        out = [ln.rstrip() for ln in lines if not cls.SOURCE_LINE.match(ln)]
        while out and not out[0].strip():
            out.pop(0)
        while out and not out[-1].strip():
            out.pop()
        return out

    def rule4(self) -> None:
        r = self.new_rule("4", "Diagrams referenced, references resolve, embedded Mermaid equals its .mmd")
        if not self.docs.is_dir():
            r.warnings.append("docs/ not found: nothing to check")
        diagrams = self.diagram_files()
        by_name: dict = {}
        for p in diagrams:
            by_name.setdefault(p.name, []).append(p)
        mmd_norm = {p.resolve(): self.norm_mermaid(self.read(p).split("\n")) for p in diagrams if p.suffix == ".mmd"}
        referenced: set = set()
        for doc in self.doc_files():
            prose_lines, blocks = self.split_fences(self.read(doc))
            prose = "\n".join(prose_lines)
            # (a) diagram-file references anywhere in the prose
            for m in self.DIAGRAM_REF.finditer(prose):
                r.checked += 1
                hit = self.resolve(m.group(1), doc, by_name)
                if hit is None:
                    line = prose.count("\n", 0, m.start()) + 1
                    r.errors.append(f"{self.rel(doc)}:{line}: references missing file {m.group(1)}")
                else:
                    referenced.add(hit.resolve())
            # (b) every relative Markdown link target exists (generated build/ outputs excepted)
            for m in self.MD_LINK.finditer(prose):
                target = m.group(1)
                if re.match(r"^(?:[a-z][a-z0-9+.-]*:|#)", target, re.I):
                    continue  # URL, mailto:, in-page anchor
                r.checked += 1
                if self.resolve(target, doc) is None:
                    line = prose.count("\n", 0, m.start()) + 1
                    rel_target = os.path.normpath(os.path.join(os.path.dirname(self.rel(doc)), target))
                    if rel_target.split(os.sep)[0] == "build":
                        r.notes.append(f"{self.rel(doc)}:{line}: link to generated {rel_target} not checked")
                    else:
                        r.errors.append(f"{self.rel(doc)}:{line}: broken link {target}")
            # (c) embedded ```mermaid blocks equal their .mmd source
            for lang, start, _end, content, before in blocks:
                if lang != "mermaid":
                    continue
                r.checked += 1
                where = f"{self.rel(doc)}:{start}"
                block = self.norm_mermaid(content)
                explicit = next((self.SOURCE_LINE.match(ln).group(1) for ln in content
                                 if self.SOURCE_LINE.match(ln)), None)
                prior = [m.group(1) for m in self.DIAGRAM_REF.finditer(before) if m.group(1).endswith(".mmd")]
                named = explicit or (prior[-1] if prior else None)
                same = [p for p, body in mmd_norm.items() if body == block]
                if named:
                    src = self.resolve(named, doc, by_name)
                    if src is None or src.suffix != ".mmd":
                        r.errors.append(f"{where}: embedded block names {named}, which does not exist")
                        continue
                    src = src.resolve()
                    referenced.add(src)
                    want = mmd_norm.get(src) or self.norm_mermaid(self.read(src).split("\n"))
                    if want == block:
                        continue
                    if not explicit and same:
                        r.warnings.append(f"{where}: block follows a reference to {named} but equals "
                                          f"{self.rel(same[0])}; add '%% source: ...' to make it explicit")
                        continue
                    diff = list(difflib.unified_diff(want, block, self.rel(src), where, lineterm="", n=1))[:12]
                    r.errors.append(f"{where}: embedded mermaid differs from {self.rel(src)}:\n         "
                                    + "\n         ".join(diff))
                elif same:
                    referenced.add(same[0])
                else:
                    r.errors.append(f"{where}: embedded mermaid block matches no .mmd file and names no "
                                    f"source (add '%% source: diagrams/<name>.mmd')")
        for f in diagrams:
            if f.resolve() not in referenced:
                r.errors.append(f"{self.rel(f)}: not referenced by any doc")

    # -- test id parsing (rule 5 and X1) ---------------------------------------
    @classmethod
    def parse_test_ids(cls, text: str) -> dict:
        """Expand the test ids written in a document.

        Returns {"ids": set of "T-FAM-nn", "families": set of wildcard or bare
        families, "unknown": set of unrecognised T-tokens, "python": set of
        Python test names or globs, "pairs": set of "module::function" pytest
        node ids}.
        """
        ids, fams, unknown = set(), set(), set()
        for m in cls.TID.finditer(text):
            fam, num = m.group(1), m.group(2)
            if fam in IGNORED_TOKENS:
                continue
            if fam not in KNOWN_FAMILIES:
                unknown.add(m.group(0))
                continue
            if num is None or num == "*":
                fams.add(fam)
                continue
            width = len(num)
            nums = [int(num)]
            pos = m.end()
            rm = cls.RANGE.match(text, pos)
            if rm:
                nums = list(range(int(num), int(rm.group(1)) + 1))
                pos = rm.end()
            while True:
                lm = cls.LIST_ITEM.match(text, pos)
                if not lm:
                    break
                lo = int(lm.group(1))
                hi = int(lm.group(2)) if lm.group(2) else lo
                nums += list(range(lo, hi + 1))
                pos = lm.end()
            ids.update(f"T-{fam}-{n:0{width}d}" for n in nums)
        python = {m.group(1) for m in cls.PYID.finditer(text) if m.group(1) != "test_"}
        pairs = {f"{m.group(1)}::{m.group(2)}" for m in cls.PYPAIR.finditer(text)}
        return {"ids": ids, "families": fams, "unknown": unknown, "python": python, "pairs": pairs}

    def corpora(self):
        """Identifiers available in daml/test/** and tests/**."""
        test_dir = self.root / "daml" / "test"
        daml_files = sorted(test_dir.rglob("*.daml")) if test_dir.is_dir() else []
        daml_files = [p for p in daml_files if ".daml" not in p.relative_to(test_dir).parts[:-1]]
        daml_text = "\n".join(self.read(p) for p in daml_files)
        daml = {
            "prefixes": set(re.findall(r"\b(t_[a-z0-9]+_\d{2,3})_", daml_text)),
            "s6": bool(re.search(r"\bt_s6\w*", daml_text)) or any(p.name == "S6.daml" for p in daml_files),
            "traces": set(re.findall(r"^(trace_\w+)\s*:", daml_text, re.M)),
            "mut": set(re.findall(r"\b(mut_\d{2})\b", daml_text)),
            "checkReserve": "checkReserve" in daml_text,
            "files": len(daml_files),
        }
        py_defs, py_mods = set(), set()
        self.py_defs_by_module: dict = {}
        tests = self.root / "tests"
        if tests.is_dir():
            for p in sorted(tests.rglob("*.py")):
                if "__pycache__" in p.parts:
                    continue
                py_mods.add(p.stem)
                defs = set(re.findall(r"^\s*(?:async\s+)?def\s+(test_\w+)", self.read(p), re.M))
                self.py_defs_by_module.setdefault(p.stem, set()).update(defs)
                py_defs.update(defs)
        return daml, py_defs, py_mods

    @staticmethod
    def lookup_tid(tid: str, daml: dict, py_defs: set):
        """Where does one expanded id 'T-FAM-nn' live: 'daml', 'python' or None."""
        _, fam, num = tid.split("-", 2)
        f = fam.lower()
        if fam == "RES" and (f"t_res_{num}" in daml["prefixes"] or daml["checkReserve"]):
            return "daml"
        if fam == "MUT" and f"mut_{num}" in daml["mut"]:
            return "daml"
        if f"t_{f}_{num}" in daml["prefixes"]:
            return "daml"
        if any(f"{f}_{num}" in d for d in py_defs):
            return "python"
        return None

    @staticmethod
    def lookup_family(fam: str, daml: dict, py_defs: set):
        """Where does a wildcard or bare family (T-KYC-*, T-S6, T-PAR-*) live."""
        f = fam.lower()
        if fam == "PAR":
            return "daml" if daml["traces"] else ("python" if any("trace" in d for d in py_defs) else None)
        if fam == "S6":
            return "daml" if daml["s6"] else ("python" if any("s6" in d for d in py_defs) else None)
        if fam == "MUT":
            return "daml" if daml["mut"] else ("python" if any("mutant" in d for d in py_defs) else None)
        if fam == "RES" and daml["checkReserve"]:
            return "daml"
        if any(p.startswith(f"t_{f}_") for p in daml["prefixes"]):
            return "daml"
        if any(f"_{f}_" in d or d.startswith(f"test_{f}") for d in py_defs):
            return "python"
        return None

    # -- rule 5 ---------------------------------------------------------------
    def rule5(self) -> dict:
        r = self.new_rule("5", "Test ids in 07_test_plan.md exist in daml/test or tests/")
        plan = self.docs / "07_test_plan.md"
        if not plan.exists():
            self.pending(r, "docs/07_test_plan.md not found")
            return {}
        parsed = self.parse_test_ids(self.read(plan))
        daml, py_defs, py_mods = self.corpora()
        if not daml["files"]:
            r.notes.append("daml/test/** has no .daml files yet")
        missing, python_only = [], []
        for tid in sorted(parsed["ids"]):
            r.checked += 1
            where = self.lookup_tid(tid, daml, py_defs)
            if where is None:
                missing.append(tid)
            elif where == "python":
                python_only.append(tid)
        for fam in sorted(parsed["families"]):
            r.checked += 1
            where = self.lookup_family(fam, daml, py_defs)
            label = {"S6": "T-S6", "MUT": "T-MUT"}.get(fam, f"T-{fam}-*")
            if where is None:
                missing.append(label)
            elif where == "python":
                python_only.append(label)
        for name in sorted(parsed["python"]):
            r.checked += 1
            if name.endswith("*"):
                found = any(fnmatch.fnmatch(x, name) for x in py_defs | py_mods)
            else:
                found = name in py_defs or name in py_mods
            if not found:
                missing.append(name)
        for pair in sorted(parsed["pairs"]):
            r.checked += 1
            mod, func = pair.split("::", 1)
            if func not in self.py_defs_by_module.get(mod, set()):
                missing.append(f"{mod}.py::{func}")
        for tok in sorted(parsed["unknown"]):
            r.warnings.append(f"unrecognised test id family: {tok}")
        if python_only:
            r.notes.append("found only as Python tests: " + ", ".join(python_only))
        if missing:
            self.pending(r, f"{len(missing)} test id(s) not found: " + ", ".join(missing))
        return parsed

    # -- rule 6 ---------------------------------------------------------------
    def rule6(self) -> None:
        r = self.new_rule("6", "Render with mmdc / plantuml when available")
        out = self.root / "build" / "diagrams"
        if not self.render:
            r.notes.append("render skipped (--no-render)")
            print("   render skipped (--no-render)")
            return
        files = self.diagram_files()
        for suffix, name in ((".mmd", "mmdc"), (".puml", "plantuml")):
            tool = shutil.which(name)
            todo = [f for f in files if f.suffix == suffix]
            if not tool:
                r.notes.append(f"render skipped ({name} not on PATH; {len(todo)} {suffix} file(s))")
                print(f"   render skipped ({name} not on PATH)")
                continue
            out.mkdir(parents=True, exist_ok=True)
            for f in todo:
                r.checked += 1
                target = out / (self.rel(f).replace(os.sep, "__").rsplit(".", 1)[0] + ".svg")
                cmd = ([tool, "-i", str(f), "-o", str(target)] if suffix == ".mmd"
                       else [tool, "-tsvg", "-o", str(out), str(f)])
                try:
                    p = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
                    failed, detail = p.returncode != 0, (p.stderr or p.stdout).strip()[-300:]
                except subprocess.TimeoutExpired:
                    failed, detail = True, "timed out after 180 s"
                if failed:
                    r.errors.append(f"{self.rel(f)}: {name} failed: {detail}")
            if todo:
                r.notes.append(f"rendered {len(todo)} {suffix} file(s) to build/diagrams/")

    # -- extras -----------------------------------------------------------------
    def design_spec_text(self):
        copy = self.docs / "design" / "BUILD_SPEC.md"
        if copy.exists():
            return self.read(copy), "docs/design/BUILD_SPEC.md"
        src = os.environ.get("PETAHOUR_DESIGN_SRC")
        if src and (Path(src) / "BUILD_SPEC.md").exists():
            return self.read(Path(src) / "BUILD_SPEC.md"), "$PETAHOUR_DESIGN_SRC/BUILD_SPEC.md"
        return None, None

    @staticmethod
    def section_c_ids(spec: str) -> tuple:
        """Test ids defined by BUILD_SPEC section (c): the first column of its tables."""
        start = spec.find("## (c)")
        end = spec.find("## (d)", start + 1) if start >= 0 else -1
        sec = spec[start:end if end > 0 else None] if start >= 0 else ""
        ids, specials = set(), set()
        for m in re.finditer(r"^\|\s*(T-[A-Z][A-Z0-9]*(?:-\d{2}|-\*)?)\s*\|", sec, re.M):
            tok = m.group(1)
            (specials if tok.endswith("*") or tok.count("-") == 1 else ids).add(tok)
        return ids, specials

    def extra_traceability(self, parsed: dict) -> None:
        r = self.new_rule("X1", "Traceability: every section (c) test id appears in 07_test_plan.md")
        spec, label = self.design_spec_text()
        if spec is None:
            r.warnings.append("no BUILD_SPEC copy (docs/design/BUILD_SPEC.md or $PETAHOUR_DESIGN_SRC): skipped")
            return
        plan = self.docs / "07_test_plan.md"
        if not plan.exists():
            self.pending(r, "docs/07_test_plan.md not found")
            return
        plan_text = self.read(plan)
        ids, specials = self.section_c_ids(spec)
        r.notes.append(f"{len(ids)} ids + {len(specials)} special ids from {label}")
        listed = parsed.get("ids", set())
        missing = sorted(t for t in ids if t not in listed)
        for sp in sorted(specials):
            stem = sp.rstrip("*").rstrip("-")
            if not re.search(r"(?<![A-Za-z0-9])" + re.escape(stem) + r"(?![A-Za-z0-9])", plan_text):
                missing.append(sp)
        r.checked = len(ids) + len(specials)
        if missing:
            self.pending(r, f"{len(missing)} id(s) of section (c) not listed: " + ", ".join(missing))

    def extra_design_sync(self) -> None:
        r = self.new_rule("X2", "docs/design copies in sync (SHA-256)")
        ddir = self.docs / "design"
        sums_file = ddir / "SHA256SUMS"
        src = os.environ.get("PETAHOUR_DESIGN_SRC")
        compared = False
        if sums_file.exists():
            for ln in self.read(sums_file).splitlines():
                parts = ln.split()
                if len(parts) != 2:
                    continue
                want, name = parts[0].lower(), parts[1].lstrip("*")
                f = ddir / name
                r.checked += 1
                compared = True
                if not f.exists():
                    r.errors.append(f"docs/design/{name}: listed in SHA256SUMS but missing")
                elif sha256(f) != want:
                    r.errors.append(f"docs/design/{name}: SHA-256 differs from SHA256SUMS")
        if src:
            for copy, originals in DESIGN_COPIES.items():
                orig = next((Path(src) / o for o in originals if (Path(src) / o).exists()), None)
                f = ddir / copy
                if orig is None:
                    r.warnings.append(f"$PETAHOUR_DESIGN_SRC has no {originals[0]}")
                    continue
                r.checked += 1
                compared = True
                if not f.exists():
                    r.errors.append(f"docs/design/{copy}: missing (original present in $PETAHOUR_DESIGN_SRC)")
                elif sha256(f) != sha256(orig):
                    r.errors.append(f"docs/design/{copy}: differs from $PETAHOUR_DESIGN_SRC/{orig.name}")
        if not compared:
            present = [c for c in DESIGN_COPIES if (ddir / c).exists()]
            r.warnings.append("no hash reference (docs/design/SHA256SUMS or $PETAHOUR_DESIGN_SRC); "
                              f"copies present: {', '.join(present) or 'none'}")

    def extra_g1(self) -> None:
        r = self.new_rule("X3", "BUILD_SPEC g.1 files present (warnings only)")
        for rel in G1_FILES:
            r.checked += 1
            if not (self.docs / rel).exists():
                r.warnings.append(f"docs/{rel} missing")

    # -- driver -----------------------------------------------------------------
    def run(self) -> bool:
        self.rule1()
        self.rule2()
        self.rule3()
        self.rule4()
        parsed = self.rule5()
        self.rule6()
        self.extra_traceability(parsed or {})
        self.extra_design_sync()
        self.extra_g1()
        return not any(r.errors for r in self.rules)


def run_checks(root=DEFAULT_ROOT, allow_pending: bool = False, render: bool = False):
    """Library entry point: returns (ok, [rule dicts])."""
    chk = Checker(Path(root), allow_pending=allow_pending, render=render)
    ok = chk.run()
    return ok, [r.to_json() for r in chk.rules]


def write_design_hashes(root: Path) -> int:
    ddir = root / "docs" / "design"
    files = [ddir / c for c in DESIGN_COPIES if (ddir / c).exists()]
    if not files:
        print("no design copies in docs/design/ to hash", file=sys.stderr)
        return 1
    (ddir / "SHA256SUMS").write_text("".join(f"{sha256(f)}  {f.name}\n" for f in files))
    print(f"wrote docs/design/SHA256SUMS for {', '.join(f.name for f in files)}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", type=Path, default=DEFAULT_ROOT, help="project root (default: parent of scripts/)")
    ap.add_argument("--report", type=Path, help="write a JSON report here (relative paths are under the root)")
    ap.add_argument("--allow-pending", action="store_true",
                    help="downgrade not-yet-written tests and plan entries to warnings")
    ap.add_argument("--no-render", action="store_true", help="never call mmdc/plantuml")
    ap.add_argument("--print-ids", action="store_true",
                    help="print the test ids parsed from docs/07_test_plan.md as JSON and exit")
    ap.add_argument("--write-design-hashes", action="store_true",
                    help="write docs/design/SHA256SUMS from the current copies and exit")
    ap.add_argument("-v", "--verbose", action="store_true", help="also print notes")
    args = ap.parse_args(argv)

    root = args.root.resolve()
    if not root.is_dir():
        print(f"check_diagrams.py: no such directory: {args.root}", file=sys.stderr)
        return 2
    if args.write_design_hashes:
        return write_design_hashes(root)
    if args.print_ids:
        plan = root / "docs" / "07_test_plan.md"
        if not plan.exists():
            print("docs/07_test_plan.md not found", file=sys.stderr)
            return 1
        parsed = Checker.parse_test_ids(Checker.read(plan))
        print(json.dumps({k: sorted(v) for k, v in parsed.items()}, indent=2))
        return 0

    chk = Checker(root, allow_pending=args.allow_pending, render=not args.no_render)
    print("docs-check (BUILD_SPEC g.3)" + ("  [--allow-pending]" if args.allow_pending else ""))
    ok = chk.run()
    for r in chk.rules:
        print(f"[{r.status}] {r.rid:>2}  {r.title}  ({r.checked} checked)")
        for e in r.errors:
            print(f"       ERROR {e}")
        for w in r.warnings:
            print(f"       warn  {w}")
        if args.verbose:
            for n in r.notes:
                print(f"       note  {n}")
    failed = [r.rid for r in chk.rules if r.errors]
    print("docs-check: " + ("OK" if ok else "FAILED (rules " + ", ".join(failed) + ")"))
    if args.report:
        report = args.report if args.report.is_absolute() else root / args.report
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(json.dumps({"ok": ok, "allowPending": args.allow_pending,
                                      "rules": [r.to_json() for r in chk.rules]}, indent=2) + "\n")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
