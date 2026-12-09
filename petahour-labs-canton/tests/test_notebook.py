"""Tests for the PoC notebook ``notebooks/petahour_labs_canton_poc.ipynb`` (BUILD_SPEC e, f and h).

Two kinds of test:

* **Fast structural tests** (run by default) read the *committed* notebook: every cell of the
  plan N00 .. N52 is present, every code cell starts with its ``# --- Nxx: ... ---`` header and
  follows a markdown explanation, the Tier B cells skip cleanly, the committed outputs come from a
  Tier A run with at least 60 checks all ok, no project file leaks an absolute user path, and the
  generator ``notebooks/build_notebook.py`` still produces exactly the committed cell sources.
* **The execution test** (``@slow``, run with ``pytest -m slow tests/test_notebook.py``) executes
  the notebook top to bottom in a *fresh* kernel with ``nbclient`` (``PETAHOUR_TIER=A``, timeout
  1,200 s per cell), which is "Restart and Run All": no cell may depend on hidden state, no cell may
  raise, and the summary cell must report every check ok.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
NB_DIR = ROOT / "notebooks"
NB = NB_DIR / "petahour_labs_canton_poc.ipynb"
GENERATOR = NB_DIR / "build_notebook.py"

#: The plan of BUILD_SPEC (e): which cells are code and which are markdown.
PLAN_CODE = ["N01", "N02", "N04", "N06", "N07", "N09", "N10", "N11", "N12", "N14", "N15", "N16", "N17",
             "N18", "N19", "N20", "N22", "N23", "N24", "N25", "N27", "N28", "N30", "N31", "N32", "N33",
             "N35", "N36", "N37", "N39", "N40", "N42", "N43", "N44", "N45", "N46", "N47", "N49", "N50", "N51"]
PLAN_MD = ["N00", "N03", "N05", "N08", "N13", "N21", "N26", "N29", "N34", "N38", "N41", "N48", "N52"]
TIER_B_CELLS = ["N43", "N49", "N50"]
SUMMARY_RE = re.compile(r"SUMMARY checks=(\d+) failed=(\d+) all_ok=(True|False) tier=([AB])")
ANSI = re.compile(r"\x1b\[[0-9;]*m")


def _load(path: Path = NB) -> dict:
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _src(cell: dict) -> str:
    s = cell.get("source", "")
    return "".join(s) if isinstance(s, list) else s


def _text_outputs(cell: dict) -> str:
    out = []
    for o in cell.get("outputs", []):
        if o.get("output_type") == "stream":
            t = o.get("text", "")
            out.append("".join(t) if isinstance(t, list) else t)
    return "".join(out)


def _summary(nb: dict):
    """The parsed ``SUMMARY ...`` line printed by N51, or None."""
    for cell in nb["cells"]:
        if cell.get("id") == "n51":
            m = SUMMARY_RE.search(_text_outputs(cell))
            if m:
                return int(m.group(1)), int(m.group(2)), m.group(3) == "True", m.group(4)
    return None


def _errors(nb: dict) -> list:
    return [(c.get("id"), o.get("ename"), ANSI.sub("", o.get("evalue", ""))[:300])
            for c in nb["cells"] if c["cell_type"] == "code"
            for o in c.get("outputs", []) if o.get("output_type") == "error"]


# =====================================================================================================
# Structure of the committed notebook
# =====================================================================================================
def test_notebook_and_generator_exist():
    assert NB.is_file(), "run: python3 notebooks/build_notebook.py && bash scripts/run_notebook.sh --inplace"
    assert GENERATOR.is_file()


def test_every_plan_cell_is_present():
    nb = _load()
    code_ids = {c["id"] for c in nb["cells"] if c["cell_type"] == "code"}
    md_ids = {c["id"] for c in nb["cells"] if c["cell_type"] == "markdown"}
    assert {i.lower() for i in PLAN_CODE} <= code_ids, sorted({i.lower() for i in PLAN_CODE} - code_ids)
    assert {i.lower() for i in PLAN_MD} <= md_ids, sorted({i.lower() for i in PLAN_MD} - md_ids)


def test_code_cells_have_header_and_markdown_before():
    cells = _load()["cells"]
    for i, c in enumerate(cells):
        if c["cell_type"] != "code":
            continue
        first = _src(c).splitlines()[0]
        assert re.match(r"# --- N\d\d[a-z]?: .+ ---$", first), f"{c['id']}: header line is {first!r}"
        assert first.lower().startswith(f"# --- {c['id']}:"), f"{c['id']}: header id does not match the cell id"
        assert i > 0 and cells[i - 1]["cell_type"] == "markdown", f"{c['id']}: no markdown explanation before it"


def test_tier_b_cells_skip_cleanly():
    cells = {c["id"]: _src(c) for c in _load()["cells"] if c["cell_type"] == "code"}
    for cid in TIER_B_CELLS:
        src = cells[cid.lower()]
        assert 'if TIER != "B":' in src and "skip(" in src, cid
        # with the sandbox up the cell drives it and records its live claims as checks
        assert "check(" in src.split("else:")[-1], cid


def test_committed_outputs_are_a_clean_tier_a_run():
    nb = _load()
    assert not _errors(nb), _errors(nb)
    summary = _summary(nb)
    assert summary is not None, "the committed notebook has no outputs: run scripts/run_notebook.sh --inplace"
    n_checks, n_failed, all_ok, tier = summary
    assert tier == "A", "the committed outputs must come from a Tier A run"
    assert n_failed == 0 and all_ok
    assert n_checks >= 60
    images = sum(1 for c in nb["cells"] for o in c.get("outputs", [])
                 if o.get("output_type") in ("display_data", "execute_result") and "image/png" in o.get("data", {}))
    assert images >= 6, f"expected the six charts, found {images}"


@pytest.mark.parametrize("path", [NB, GENERATOR], ids=["notebook", "generator"])
def test_no_absolute_user_paths(path):
    text = path.read_text(encoding="utf-8")
    # Built by concatenation so that hygiene greps over the project do not flag this test itself.
    needles = ("/" + "Users/", "/" + "home/", "Google" + "Drive", "@" + "gmail", "Cloud" + "Storage")
    for needle in needles:
        assert needle not in text, f"{path.name} contains {needle!r}"


def test_generator_matches_committed_sources():
    spec = importlib.util.spec_from_file_location("build_notebook", GENERATOR)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    fresh = mod.build()
    committed = _load()["cells"]
    assert [(c.cell_type, c.id, c.source) for c in fresh.cells] == \
        [(c["cell_type"], c["id"], _src(c)) for c in committed], \
        "notebook and generator drifted: rebuild with notebooks/build_notebook.py and re-execute"


# =====================================================================================================
# Restart and Run All (slow)
# =====================================================================================================
@pytest.mark.slow
def test_notebook_executes_in_a_fresh_kernel_tier_a(monkeypatch):
    nbformat = pytest.importorskip("nbformat")
    nbclient = pytest.importorskip("nbclient")
    pytest.importorskip("ipykernel")

    # The kernel inherits this environment (same variables as scripts/run_notebook.sh).
    monkeypatch.setenv("PETAHOUR_TIER", "A")
    monkeypatch.setenv("PETAHOUR_ROOT", str(ROOT))
    monkeypatch.setenv("PYTHONPATH", str(ROOT / "offchain") + os.pathsep + os.environ.get("PYTHONPATH", ""))
    monkeypatch.setenv("MPLBACKEND", "Agg")

    nb = nbformat.read(str(NB), as_version=4)
    for cell in nb.cells:                        # start from a clean slate: no committed outputs
        if cell.cell_type == "code":
            cell.outputs, cell.execution_count = [], None
    client = nbclient.NotebookClient(nb, timeout=1200, kernel_name="python3",
                                     resources={"metadata": {"path": str(NB_DIR)}})
    client.execute()                             # raises CellExecutionError on the first failing cell

    executed = json.loads(nbformat.writes(nb))
    assert not _errors(executed), _errors(executed)
    summary = _summary(executed)
    assert summary is not None, "N51 printed no SUMMARY line"
    n_checks, n_failed, all_ok, tier = summary
    assert tier == "A"
    assert n_failed == 0 and all_ok, f"{n_failed} checks failed"
    assert n_checks >= 60
