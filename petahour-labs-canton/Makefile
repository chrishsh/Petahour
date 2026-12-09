# Petahour Labs on Canton: developer entry points (BUILD_SPEC a.1).
#
#   make help          list the targets
#   make env           check tools; Tier A needs only Python and four packages
#   make test-py       Python tests (offline)
#   make notebook      execute the PoC notebook into build/
#
# Run make from this folder (or `make -C petahour-labs-canton <target>`).
#
# Why the build goes through a copy: Google Drive's file provider breaks the
# many small files Daml writes under each package's `.daml/` cache. So
# `make build` rsyncs daml/ to $(LOCAL_BUILD), which is outside Drive, builds
# there, and copies the DARs back to build/dars/ (BUILD_SPEC section 0.2).
#
# Portability notes:
# - GNU Make 3.81 (the macOS default) is enough: no .ONESHELL, no $(file ...).
# - Paths may contain spaces (the reference checkout sits under "My Drive"), so
#   recipes quote every path and never pass one through make word functions.
# - Every tool path is a `?=` variable, so `make build DPM=/path/to/dpm` works.

SHELL := /bin/bash
.DEFAULT_GOAL := help

# ROOT is the current directory. $(dir $(MAKEFILE_LIST)) is avoided on purpose
# because make splits words on spaces. The guard below catches `make -f` runs
# from another directory.
ROOT := $(CURDIR)
ifneq ($(shell test -f scripts/build_local.sh && echo yes),yes)
$(error Run make from the petahour-labs-canton folder, e.g. make -C petahour-labs-canton help)
endif

# Tools (overridable on the command line or in the environment).
DPM         ?= $(HOME)/.dpm/bin/dpm
LOCAL_BUILD ?= $(HOME)/.cache/petahour-labs-canton/daml
# PY defaults to the reference Mac's anaconda Python 3.13 and falls back to
# python3 on PATH elsewhere. Evaluated once (`:=`), only when not overridden.
ifeq ($(origin PY),undefined)
PY := $(shell test -x /opt/anaconda3/bin/python3 && echo /opt/anaconda3/bin/python3 || command -v python3)
endif

# Extra flags for individual targets.
PYTEST_FLAGS     ?= -q
DOCS_CHECK_FLAGS ?=

# dpm is not on PATH by default; its sub-commands expect to find each other.
DPM_BIN := $(patsubst %/,%,$(dir $(DPM)))
export PATH := $(DPM_BIN):$(PATH)
export DPM LOCAL_BUILD PY

TEST_DAR := build/dars/petahour-labs-test-0.1.0.dar
SUBMAKE  := $(MAKE) --no-print-directory

.PHONY: help env build vectors traces test-daml test-py sandbox-up sandbox-down \
        sandbox-status notebook docs-check all clean

help: ## List the targets
	@echo "Petahour Labs on Canton. Targets (run from the project root):"
	@grep -E '^[a-z][a-z-]*:.*## ' Makefile | sed -E 's/:.*## /\t/' | expand -t 17
	@echo
	@echo "Variables: DPM=$(DPM)"
	@echo "           LOCAL_BUILD=$(LOCAL_BUILD)"
	@echo "           PY=$(PY)"

# ---------------------------------------------------------------------------
# env: one table of what is installed. It fails only when a Tier A requirement
# is missing (Python >= 3.10 with requests, cryptography incl. secp256k1,
# pandas, matplotlib). Everything else is reported as optional.
# The checker is a Python program held in a make variable and exported to the
# recipe's environment. It avoids the characters make would interpret.
# ---------------------------------------------------------------------------
define PETAHOUR_ENV_CHECK
import importlib, os, platform, shutil, subprocess, sys, urllib.request
rows = []
missing = []
def add(group, item, status, detail=""):
    rows.append((group, item, status, str(detail)))
    if group.startswith("Tier A") and status != "OK":
        missing.append(item)
def run(cmd, timeout=180):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout + p.stderr).strip()
    except FileNotFoundError:
        return 127, "not found"
    except subprocess.TimeoutExpired:
        return 124, "timed out"
def mod(name):
    try:
        m = importlib.import_module(name)
        return True, getattr(m, "__version__", "")
    except Exception as e:
        return False, type(e).__name__
A = "Tier A (required)"
ok = sys.version_info >= (3, 10)
add(A, "python3", "OK" if ok else "MISSING", platform.python_version() + ("" if ok else " (need 3.10+)"))
for name in ("requests", "cryptography", "pandas", "matplotlib"):
    ok, ver = mod(name)
    add(A, name, "OK" if ok else "MISSING", ver)
try:
    from cryptography.hazmat.primitives.asymmetric import ec
    ec.generate_private_key(ec.SECP256K1())
    add(A, "secp256k1 via cryptography", "OK", "ec.SECP256K1 signs")
except Exception as e:
    add(A, "secp256k1 via cryptography", "MISSING", type(e).__name__)
O = "Optional"
ok, ver = mod("Crypto.Hash.keccak")
add(O, "pycryptodome keccak", "OK" if ok else "absent", "fast keccak" if ok else "pure-Python keccak fallback is used")
D = "Dev and notebook"
for name in ("pytest", "nbformat", "nbclient", "nbconvert", "ipykernel"):
    ok, ver = mod(name)
    add(D, name, "OK" if ok else "absent", ver if ok else "needed by make test-py / make notebook")
B = "Tier B and Daml build"
dpm = os.environ.get("DPM", "")
if dpm and os.access(dpm, os.X_OK):
    rc, out = run([dpm, "version"])
    add(B, "dpm", "OK" if rc == 0 else "WARN", " ".join(out.split()) or "rc=" + str(rc))
else:
    add(B, "dpm", "absent", "expected at DPM=" + dpm)
rc, out = run(["java", "-version"], timeout=60)
if rc == 0:
    first = out.splitlines()[0] if out else ""
    major = ""
    if '"' in first:
        v = first.split('"')[1]
        major = v.split(".")[1] if v.startswith("1.") else v.split(".")[0]
    note = "JDK 21 recommended; 25 works with warnings"
    status = "OK" if major.isdigit() and int(major) >= 17 else "WARN"
    add(B, "java", status, first + " (" + note + ")")
else:
    add(B, "java", "absent", "needed by dpm sandbox / dpm script")
if platform.system() == "Darwin" and platform.machine() == "arm64":
    rc, _ = run(["arch", "-x86_64", "/usr/bin/true"], timeout=30)
    add(B, "Rosetta 2", "OK" if rc == 0 else "absent", "damlc 3.7.4 is x86_64" if rc == 0 else "softwareupdate --install-rosetta")
else:
    add(B, "Rosetta 2", "n/a", platform.system() + " " + platform.machine())
for tool in ("curl", "rsync"):
    path = shutil.which(tool)
    add(B, tool, "OK" if path else "absent", "" if path else "needed by build / sandbox scripts")
lb = os.environ.get("LOCAL_BUILD", "")
add(B, "LOCAL_BUILD", "OK" if os.path.isdir(lb) else "info", "exists" if os.path.isdir(lb) else "created by make build")
mf = os.path.join("build", "dars", "manifest.json")
if os.path.exists(mf):
    import json
    with open(mf) as fh:
        n = len(json.load(fh))
    add(B, "build/dars/manifest.json", "OK" if n == 5 else "WARN", str(n) + " packages (5 expected)")
else:
    add(B, "build/dars/manifest.json", "info", "absent: run make build")
try:
    with urllib.request.urlopen("http://localhost:7575/livez", timeout=1) as r:
        up = r.status == 200
except Exception:
    up = False
add(B, "sandbox :7575/livez", "up" if up else "down", "Tier B possible" if up else "Tier A only (make sandbox-up)")
G = "Docs rendering"
for tool in ("mmdc", "plantuml"):
    path = shutil.which(tool)
    add(G, tool, "OK" if path else "absent", "renders in make docs-check" if path else "render skipped")
w = [max(len(r[i]) for r in rows) for i in range(3)]
print("Group".ljust(w[0]), "Item".ljust(w[1]), "Status".ljust(w[2]), "Detail")
print("-" * w[0], "-" * w[1], "-" * w[2], "-" * 30)
for r in rows:
    print(r[0].ljust(w[0]), r[1].ljust(w[1]), r[2].ljust(w[2]), r[3])
print()
if missing:
    print("Tier A NOT ready. Missing: " + ", ".join(missing))
    sys.exit(1)
print("Tier A ready. Tier B also needs dpm, java, Rosetta (Apple Silicon), make build and make sandbox-up.")
endef
export PETAHOUR_ENV_CHECK

# Reads build/daml-junit.xml and build/daml-test-summary.json and prints one
# line each. JUnit: `dpm test` puts the failure count only on the root
# <testsuites> element, so failures are counted from the <testcase> elements
# that carry a <failure> or <error> child. JSON: an entry counts as passed only
# when it holds a "result" and no "error" (the shape `dpm script
# --json-test-summary` writes; a failed script has {"error": "..."}).
define PETAHOUR_DAML_SUMMARY
import json, os, sys
import xml.etree.ElementTree as ET
bad = 0
junit, summary = sys.argv[1], sys.argv[2]
if os.path.exists(junit):
    root = ET.parse(junit).getroot()
    cases = list(root.iter("testcase"))
    failed_cases = [c for c in cases if c.find("failure") is not None or c.find("error") is not None]
    print("dpm test   : " + str(len(cases)) + " tests, " + str(len(failed_cases)) + " failures/errors (" + junit + ")")
    for case in failed_cases:
        print("  FAIL " + case.get("classname", "") + " " + case.get("name", ""))
    bad += len(failed_cases)
    if not cases:
        print("  (no test cases found)")
else:
    print("dpm test   : no JUnit file at " + junit)
    bad += 1
if os.path.exists(summary):
    with open(summary) as fh:
        data = json.load(fh)
    failed = [k for k, v in data.items() if not (isinstance(v, dict) and "result" in v and "error" not in v)]
    print("dpm script : " + str(len(data)) + " scripts, " + str(len(failed)) + " failed (" + summary + ")")
    for k in sorted(failed):
        print("  FAIL " + k)
    bad += len(failed)
else:
    print("dpm script : no JSON summary at " + summary)
    bad += 1
sys.exit(1 if bad else 0)
endef
export PETAHOUR_DAML_SUMMARY

env: ## Check Python deps, dpm, java, Rosetta; prints a table (fails only on Tier A needs)
	@command -v "$(PY)" >/dev/null 2>&1 || { echo "Python not found at PY=$(PY). Set PY=/path/to/python3."; exit 1; }
	@"$(PY)" -c "$$PETAHOUR_ENV_CHECK"

build: ## rsync daml/ to LOCAL_BUILD, dpm build --all, DARs + manifest.json -> build/dars/
	@bash scripts/build_local.sh

vectors: ## Regenerate tests/vectors/*.json and Test/Vectors.daml (deterministic)
	@test -f scripts/gen_vectors.py || { echo "scripts/gen_vectors.py is not present yet (Daml workstream E1)."; exit 1; }
	"$(PY)" scripts/gen_vectors.py

traces: ## Regenerate daml/test/daml/Test/Traces.daml from tests/vectors/trace_*.json
	@test -f scripts/gen_trace_module.py || { echo "scripts/gen_trace_module.py is not present yet (Daml workstream E1)."; exit 1; }
	"$(PY)" scripts/gen_trace_module.py

# Two runners, both on the in-memory IDE ledger (no sandbox needed):
#  1. `dpm test --all` compiles the test package and runs every Script, writing
#     JUnit and a template/choice coverage report (kept in build/coverage/).
#     `--all` makes the report count the templates and choices of the packages the
#     tests depend on (petahour-labs-core, mockcash, core-stub) under "Modules
#     external to this package"; without it they are not counted at all, and the
#     BUILD_SPEC h coverage gate for labs-core could not be read off the report.
#     The dependencies themselves contain no tests, so the test set is unchanged.
#  2. `dpm script --all --static-time` runs the scripts of the built test DAR
#     and writes a per-script JSON summary.
# The output paths are absolute so they land in build/ inside the project, not
# in the local build copy. Both runners always run; the target fails at the end
# if either reported a failure.
test-daml: ## Daml Script tests: dpm test (JUnit, coverage) + dpm script --all (JSON summary)
	@test -d "$(LOCAL_BUILD)/test" || { echo "No local build at LOCAL_BUILD/test. Run make build first."; exit 1; }
	@test -f "$(TEST_DAR)" || { echo "$(TEST_DAR) is missing. Run make build first."; exit 1; }
	@mkdir -p build/coverage
	@set -o pipefail; rc=0; \
	echo "== [1/2] dpm test --all --junit build/daml-junit.xml --show-coverage (in LOCAL_BUILD/test)"; \
	( cd "$(LOCAL_BUILD)/test" && "$(DPM)" test --all --junit "$(ROOT)/build/daml-junit.xml" --show-coverage ) 2>&1 \
	  | tee build/coverage/daml-test-coverage.txt || rc=1; \
	R="$(ROOT)" H="$$HOME" perl -pi -e 's/\Q$$ENV{R}\E/<project root>/g; s/\Q$$ENV{H}\E/~/g' \
	  build/coverage/daml-test-coverage.txt || true; \
	echo "== [2/2] dpm script --dar $(TEST_DAR) --all --ide-ledger --static-time --json-test-summary build/daml-test-summary.json"; \
	( cd "$(LOCAL_BUILD)/test" && "$(DPM)" script --dar "$(ROOT)/$(TEST_DAR)" --all --ide-ledger --static-time \
	    --json-test-summary "$(ROOT)/build/daml-test-summary.json" ) || rc=1; \
	echo "== summary"; \
	"$(PY)" -c "$$PETAHOUR_DAML_SUMMARY" build/daml-junit.xml build/daml-test-summary.json || rc=1; \
	exit $$rc

test-py: ## Python tests: pytest -q tests (markers heavy/slow/live per pyproject.toml)
	@test -d tests || { echo "tests/ is not present yet (Python workstream E2)."; exit 1; }
	"$(PY)" -m pytest $(PYTEST_FLAGS) tests

sandbox-up: ## Reuse a running multi-sync sandbox, or start one (state in build/sandbox/)
	@bash scripts/sandbox_up.sh

sandbox-down: ## Stop the sandbox this project started (never one it only reused)
	@bash scripts/sandbox_down.sh

sandbox-status: ## /v2/version and connected synchronizers on ports 7575, 7864, 8864
	@bash scripts/sandbox_status.sh

notebook: ## Execute notebooks/petahour_labs_canton_poc.ipynb into build/ (Tier A unless sandbox is up)
	@bash scripts/run_notebook.sh

docs-check: ## Diagram, link and traceability checks (BUILD_SPEC g.3); report in build/
	"$(PY)" scripts/check_diagrams.py --report build/docs-check.json $(DOCS_CHECK_FLAGS)

# `all` is a recipe, not a prerequisite list, because `build` must run twice:
# the second build picks up the Daml modules that vectors and traces generate.
all: ## env, build, vectors, traces, build, test-daml, test-py, notebook, docs-check
	$(SUBMAKE) env
	$(SUBMAKE) build
	$(SUBMAKE) vectors
	$(SUBMAKE) traces
	$(SUBMAKE) build
	$(SUBMAKE) test-daml
	$(SUBMAKE) test-py
	$(SUBMAKE) notebook
	$(SUBMAKE) docs-check

# clean never disturbs a running sandbox. A sandbox started by this project
# (pid in build/sandbox/pid) runs with LOCAL_BUILD/test as its working
# directory, writes log/ and canton-ports.json there and its stdout to
# build/sandbox/sandbox.log. While it is alive, clean keeps exactly that
# runtime state and removes every build product around it (all .daml/ caches,
# sources, DARs and reports), so `make clean all` still builds from scratch.
# Stop it first with `make sandbox-down` for a fully empty LOCAL_BUILD.
clean: ## Remove build/ and LOCAL_BUILD (keeps a running project sandbox's state)
	@case "$(LOCAL_BUILD)" in ""|/|"$(HOME)"|"$(HOME)/"|"$(ROOT)"*) \
	  echo "Refusing to delete LOCAL_BUILD=$(LOCAL_BUILD)"; exit 1;; esac
	@if [ -f build/sandbox/pid ] && kill -0 "$$(cat build/sandbox/pid)" 2>/dev/null; then \
	  echo "clean: sandbox pid $$(cat build/sandbox/pid) (started by this project) is running;"; \
	  echo "       keeping build/sandbox/ and LOCAL_BUILD/test/{log,canton-ports.json}, removing everything else."; \
	  find build -mindepth 1 -maxdepth 1 ! -name sandbox -exec rm -rf {} +; \
	  if [ -d "$(LOCAL_BUILD)" ]; then \
	    find "$(LOCAL_BUILD)" -mindepth 1 -maxdepth 1 ! -name test -exec rm -rf {} +; \
	    if [ -d "$(LOCAL_BUILD)/test" ]; then \
	      find "$(LOCAL_BUILD)/test" -mindepth 1 -maxdepth 1 ! -name log ! -name canton-ports.json -exec rm -rf {} +; \
	    fi; \
	  fi; \
	else \
	  echo "rm -rf build $(LOCAL_BUILD)"; rm -rf build "$(LOCAL_BUILD)"; \
	fi
