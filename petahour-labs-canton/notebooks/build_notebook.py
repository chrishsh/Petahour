"""Generate ``notebooks/petahour_labs_canton_poc.ipynb`` from source (BUILD_SPEC section e).

Why a generator: the notebook is long and its cells follow a fixed plan (N00 .. N52). Keeping the
cells here as plain Python strings makes edits cheap and reviewable, and the notebook is rebuilt
in one step. The generated file has **no outputs**; execute it afterwards:

    python3 notebooks/build_notebook.py                  # write the empty notebook
    bash scripts/run_notebook.sh --inplace               # Tier A run that commits the outputs
    bash scripts/run_notebook.sh --tier A                # executed copy in build/

Rules the cells follow (BUILD_SPEC e):

* every code cell starts with ``# --- <id>: <purpose> ---`` and is preceded by a markdown cell
  that says which Canton/Daml concept it shows, what to look for and how it maps to the EVM Labs
  build;
* every pinned number goes through ``check(name, expected, actual, tol)`` which records it in
  ``w.checks()`` and raises at once on a mismatch;
* Tier B cells call ``skip(reason)`` when the live sandbox is not in use, so they still succeed;
* side demos run on ``w.fork()`` or on fresh simulated worlds, never on the main S6 timeline.
"""

from __future__ import annotations

import sys
import textwrap
from pathlib import Path

import nbformat
from nbformat.v4 import new_code_cell, new_markdown_cell, new_notebook

HERE = Path(__file__).resolve().parent
OUT = HERE / "petahour_labs_canton_poc.ipynb"

CELLS: list = []


def md(cell_id: str, text: str) -> None:
    """A markdown cell; ``cell_id`` becomes the nbformat cell id (stable diffs)."""
    CELLS.append(new_markdown_cell(textwrap.dedent(text).strip("\n"), id=cell_id.lower().replace(".", "-")))


def code(cell_id: str, text: str) -> None:
    """A code cell; its first line must be the ``# --- Nxx: ... ---`` header."""
    src = textwrap.dedent(text).strip("\n")
    first = src.splitlines()[0]
    if not first.startswith(f"# --- {cell_id}:"):
        raise ValueError(f"{cell_id}: code cell must start with '# --- {cell_id}: ...'")
    CELLS.append(new_code_cell(src, id=cell_id.lower()))


# =====================================================================================================
# 0. Front matter
# =====================================================================================================
md("N00", """
# Petahour Labs on Canton: proof-of-concept notebook

*Decision ADR-001 "Citadel-GS". Notebook plan: BUILD_SPEC section (e). Built December 2026.*

**What this is.** Petahour Labs lends US dollars against **GPU-hour warehouse receipts**, priced
by the **TCPI** compute-price index. The EVM build (Solidity, `petahour-poc/contracts/labs`) is the
reference; this notebook walks the **Canton/Daml port** through the same S6 story with exact
numeric parity: onboarding, oracle prints, receipts, deposits, two loans, interest, a crash and a
liquidation. Then it looks at what Canton adds: decentralized parties, BFT ordering, confirmation
thresholds, sub-transaction privacy, reassignment between synchronizers and per-byte traffic cost.

**Two tiers.**

| Tier | What runs | When |
|---|---|---|
| **A** (default) | `CantonSim` (a Python model of a Canton network) + mock services + the exact Python reference of the Daml pool maths | always; no network beyond 127.0.0.1 |
| **B** | adds the live `dpm sandbox --multi-sync` (JSON Ledger API v2 on localhost:7575) | only when the sandbox answers and the DARs are built |

The committed outputs come from a **Tier A** run. Tier B cells print a one-line reason and skip
when the sandbox is not in use.

**How to run.** From the project root: `make env notebook` (Tier A), or
`make build sandbox-up notebook` (Tier B when the sandbox is up). `make notebook` re-executes this
notebook into `build/`; `bash scripts/run_notebook.sh --inplace` refreshes the committed outputs.

**What is real and what is not.** Every key is a **demo key** derived from a public seed
(BUILD_SPEC c.3): demo only, never for value. Market data, KYC results, NVIDIA-style attestation
tokens and custodian records come from **mocks**. In Tier A the ledger is a **simulator**: it runs
the same contract logic and the same Canton rules this PoC needs (authorization, privacy,
confirmation, sequencing, reassignment, traffic bytes), but it is a model of Canton, not Canton.
The Daml packages themselves are built and tested separately (`make build test-daml`).
""")

md("N01.md", """
### N01 · Imports and settings
**Concept:** the notebook talks to the PoC only through the `World` facade (the orchestrator) and
the `reports` package; a few cells also use the mocks' public helpers to *show* wire formats.
**Look for:** the version table. **EVM Labs:** plays the role of the Foundry scripts and the
Python mocks of `petahour-poc/petahour/`.
""")

code("N01", """
# --- N01: imports, project paths, display settings and the version table ---
%matplotlib inline
import copy
import os
import platform
import sys
from decimal import Decimal
from pathlib import Path

# The project root: run_notebook.sh exports PETAHOUR_ROOT; otherwise we assume the kernel started
# in notebooks/ (Jupyter's default) and go one level up.
ROOT = Path(os.environ.get("PETAHOUR_ROOT") or Path.cwd().parent).resolve()
if not (ROOT / "offchain").is_dir():                 # started from the project root instead
    ROOT = Path.cwd().resolve()
if str(ROOT / "offchain") not in sys.path:
    sys.path.insert(0, str(ROOT / "offchain"))        # makes `import petahour_canton` work

import matplotlib
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
import requests
from IPython.display import Markdown, display

import petahour_canton as pc
from petahour_canton import NotSupportedLive, World, detect_tier
from petahour_canton.atoms import atoms_to_usd, hours_to_atoms
from petahour_canton.config import DAY, SEED, START
from petahour_canton.orchestrator import scenarios
from petahour_canton.reference import pool as REF      # exact Python port of the Daml pool maths
from petahour_canton.reports import charts as CH
from petahour_canton.reports import evm as EVM
from petahour_canton.reports import tables as RT

pd.set_option("display.width", 160)
pd.set_option("display.max_columns", 30)
pd.set_option("display.max_colwidth", 70)
plt.rcParams.update({"figure.dpi": 100, "font.size": 9})

CENT = Decimal("0.005")       # "at cents": half a cent either way (S6 pins are given in cents)


def usd(atoms) -> Decimal:
    \"\"\"Integer USD atoms (10^-6 USD, Daml's Labs.Units) -> Decimal USD.\"\"\"
    return atoms_to_usd(int(atoms))


def show(fig) -> None:
    \"\"\"Embed a matplotlib figure once, then close it (avoids a second copy at cell end).\"\"\"
    display(fig)
    plt.close(fig)


versions = pd.DataFrame([
    {"component": "python", "version": platform.python_version()},
    {"component": "pandas", "version": pd.__version__},
    {"component": "numpy", "version": np.__version__},
    {"component": "matplotlib", "version": matplotlib.__version__},
    {"component": "petahour_canton", "version": pc.__version__},
    {"component": "simulation seed", "version": str(SEED)},
])
display(versions)
""")

md("N02.md", """
### N02 · Pick the tier and create the main World
**Concept:** `detect_tier()` returns **B** only if `GET localhost:7575/livez` answers within 1 s
*and* `build/dars/manifest.json` exists; `PETAHOUR_TIER=A|B` overrides it. `World.offline()`
builds a simulated Canton network (participants, two synchronizers, sequencers, mediators) plus
the mocks. **Look for:** the tier and the reason. **EVM Labs:** `anvil` + `forge script` vs. a
Canton network of several nodes.

Two helpers are defined here and used everywhere below:
`check(name, expected, actual, tol)` records a pinned claim in `w.checks()` and raises at once if
it fails; `expect_error(name, error_id, fn)` runs `fn` and checks that it fails with that Labs
error id (the Daml `failWithStatus` error id, e.g. `labs/StalePrice`).
""")

code("N02", """
# --- N02: detect the tier, build the main simulated World and the check helpers ---
TIER, TIER_REASON = detect_tier(explain=True)          # "A" or "B", and why
print(f"tier {TIER}: {TIER_REASON}")

# The main S6 timeline always runs on the simulator (Tier A), so the economics are exact and
# time can be moved forward at will. Side demos use w.fork() or fresh worlds.
w = World.offline(mode="Parity", topology="poc")
w.checklog.scenario = "notebook"                      # label the checks this notebook records

# Tier B adds a second World on the live sandbox (JSON Ledger API v2): N43 bootstraps it (DARs,
# parties on three participants), N49 replays S6 steps 1 to 5 on it, N50 reads its ACS per party.
live = World.live() if TIER == "B" else None
if live is not None:
    print("live sandbox version:", live.ledger.version().get("version"))

SIDE = []                                             # results of side studies (own worlds)


def check(name, expected, actual, tol=0, **kw):
    \"\"\"Record one pinned claim in w.checks(); raises CheckFailed at once on a mismatch.\"\"\"
    w.check(name, expected, actual, tol, **kw)         # returns nothing, so cells stay quiet


def cents(name, pin, atoms):
    \"\"\"Check a USD amount held in atoms against a pin given in cents (+- half a cent).\"\"\"
    check(name, Decimal(str(pin)), usd(atoms), CENT)


def expect_error(name, error_id, fn, **meta):
    \"\"\"Run fn and check it raises LabsError(error_id) with the given metadata values.\"\"\"
    w.checklog.expect_error(name, error_id, fn, **meta)


def skip(reason):
    \"\"\"Tier B cells: print a one-line reason and carry on (the cell still succeeds).\"\"\"
    print(f"SKIP (tier {TIER}): {reason}")
""")

md("N03", """
## Architecture in one page

**Parties** (Daml's unit of identity and authorization; a party is *hosted* on one or more
participant nodes):

| Party | Role | Hosting |
|---|---|---|
| `labs-ops` | signatory of the pool (`PoolLedger`, positions, holdings) | **decentralized**: P-L (Labs), P-T (trustee), P-A (auditor), confirmation threshold **2** |
| `labs-compliance` | signs credentials (`LabsMember`) | decentralized like `labs-ops` |
| `labs-batcher` | the only writer of the hot `PoolLedger`, through a `BatcherDelegation` | P-L, submission rights only |
| officer, KYC provider, registry, custodian, TCPI federation, monitor | operators and evidence providers | their own nodes |
| `petahour` | licensor of the TCPI data (paid a licence) | its own node; sees only licence and treasury data |
| users (`senior1`, `junior1`, `borrower1`, ...) | lenders, borrowers, liquidators | user nodes P-U1 .. P-U4 |
| `usdcx-admin` | registry of the USDCx stablecoin | the Global Synchronizer side |

**Synchronizers** (Canton's ordering-and-confirmation layer; a transaction runs on exactly one):
`labs-sync-sim` (the private Labs synchronizer) and `global-sim` (a stand-in for the Global
Synchronizer, where USDCx settles).

**The single-writer batch.** Users never write the shared pool contract. Each user creates a
`PoolIntent` (their own signature, their own data); the batcher folds the queue into one
`Batch_Apply` transaction that archives and re-creates `PoolLedger` once. This avoids contention on
the hot contract, which is the Canton equivalent of every EVM user calling `Vault.deposit()`
directly.

Diagrams and details: [functional architecture](../docs/01_functional_architecture.md),
[technical architecture](../docs/02_technical_architecture.md), [UML](../docs/03_uml.md),
[sequences](../docs/04_sequences.md), [state machines](../docs/05_state_machines.md).
""")

md("N04.md", """
### N04 · Bootstrap the network
**Concept:** a *decentralized party* is hosted on several participants with a **confirmation
threshold**: `labs-ops` needs 2 of P-L/P-T/P-A to confirm every transaction it is involved in, so
no single operator can move pool funds. Bootstrap also creates `OpsRules` (2-of-3 governance
votes), the freeze list, the compliance delegation, the TCPI feed, a USDCx faucet with transfer
preapprovals, and the pool itself through a `CreatePool` vote. **Look for:** threshold 2 and three
hosts for `ops`. **EVM Labs:** the deployer EOA and a Safe multisig owner.
""")

code("N04", """
# --- N04: bootstrap parties, governance, feed, faucet and the pool (CreatePool vote) ---
parties = w.bootstrap()
display(parties[["name", "hosts", "threshold"]])        # party ids are long; shown in the docs

ops = parties.set_index("name").loc["ops"]
check("labs-ops confirmation threshold", 2, int(ops["threshold"]))
check("labs-ops hosted on P-L, P-T and P-A", "P-A,P-L,P-T",
      ",".join(sorted(h.split(":")[0] for h in ops["hosts"].split(", "))))
""")

# =====================================================================================================
# 1. Onboarding
# =====================================================================================================
md("N05", """
## 1. Onboarding: KYC and sanctions

Every lender, borrower and liquidator needs a `LabsMember` credential before the pool accepts its
intents. Screening happens **off-ledger** at a KYC provider; only a ledger-safe summary goes
on-ledger:

| On-ledger (`ScreeningResult`, `LabsMember`) | Never on-ledger |
|---|---|
| `caseRef` (a hash prefix), country, investor class, flags such as `LEGAL-REVIEW:TW-VASA`, expiry | names, documents, addresses, screening evidence |

The compliance officer exercises `Compliance_Issue` on a `ComplianceDelegation`; the choice
re-checks the decision (`Deny` gives `labs/ScreeningNotClear`) and the investor class (retail gives
`labs/InstitutionalOnly`). In the EVM build this is `MemberRegistry` with an allow-list set by an
admin key; on Canton the credential is a contract signed by the decentralized compliance party.
""")

md("N06.md", """
### N06 · Screen and credential eleven applicants
**Concept:** the KYC provider's HTTP API (`POST /kyc/v1/screen`, a local mock) returns the same
decision the ledger flow uses. **Look for:** `sanctioned` refused with `labs/ScreeningNotClear`,
`retail` refused with `labs/InstitutionalOnly`, and the Taiwan supplier credentialed but flagged
`LEGAL-REVIEW:TW-VASA`. All names are fictional.
""")

code("N06", """
# --- N06: start the mock services, screen eleven applicants over HTTP and on the ledger ---
from petahour_canton.mocks.http_server import MockServer

# One HTTP server on 127.0.0.1 (random free port) in front of the *same* mock objects the World
# uses, so what the API returns is exactly what the ledger flow sees.
srv = MockServer(feed=w.mocks.feed, desk=w.mocks.tcpi, nras=w.mocks.nras, kyc=w.mocks.kyc,
                 clock=lambda: w.now).start()
print("mock services listening on", srv.url)

APPLICANTS = [  # (name, country, investor class)
    ("senior1", "CH", "institutional"), ("senior2", "CH", "institutional"),
    ("junior1", "CH", "institutional"), ("borrower1", "CH", "institutional"),
    ("borrower2", "CH", "institutional"), ("liquidator1", "CH", "institutional"),
    ("anyone", "CH", "institutional"), ("host1", "CH", "institutional"),
    ("twSupplier", "TW", "institutional"), ("sanctioned", "CH", "institutional"),
    ("retail", "CH", "retail")]
LEGAL_NAME = {"sanctioned": "Shadow Compute Trading Ltd"}   # fictional entry on the mock denied list

rows = []
for name, country, klass in APPLICANTS:
    # The ledger flow: screen, ScreeningResult contract, Compliance_Issue (or a Labs error).
    led = w.try_onboard(name, country=country, investor_class=klass)
    # The provider's wire API for the same applicant (what a real integration would call).
    wire = requests.post(srv.url + "/kyc/v1/screen", timeout=5, json={
        "name": LEGAL_NAME.get(name, name), "party": w.party(name),
        "country": country, "investorClass": klass}).json()
    rows.append({"name": name, "country": country, "class": klass, "decision": led["decision"],
                 "flags": led["flags"], "caseRef": led["caseRef"], "ledger result": led["result"],
                 "HTTP decision": wire["decision"]})
onboarding = pd.DataFrame(rows)
display(onboarding)

res = onboarding.set_index("name")
for n in scenarios.MAIN_USERS:
    check(f"{n} receives a LabsMember credential", "credential", res.loc[n, "ledger result"])
check("sanctioned -> labs/ScreeningNotClear", "labs/ScreeningNotClear", res.loc["sanctioned", "ledger result"])
check("retail -> labs/InstitutionalOnly", "labs/InstitutionalOnly", res.loc["retail", "ledger result"])
check("twSupplier is credentialed", "credential", res.loc["twSupplier", "ledger result"])
check("twSupplier carries LEGAL-REVIEW:TW-VASA", True, "LEGAL-REVIEW:TW-VASA" in res.loc["twSupplier", "flags"])
check("the HTTP API and the ledger flow agree on every decision", True,
      bool((onboarding["decision"] == onboarding["HTTP decision"]).all()))
""")

md("N07.md", """
### N07 · Freeze at once, unfreeze by vote
**Concept:** asymmetric governance. The compliance officer can **freeze** a party immediately (a
safety action), but **unfreezing** is an `OpsRules` vote that needs 2 of the 3 members (Labs,
trustee, auditor). **Look for:** one approval gives `labs/VoteThreshold`; two succeed.
**EVM Labs:** `MemberRegistry.freeze` by a guardian role, `unfreeze` through the multisig.
""")

code("N07", """
# --- N07: freeze 'anyone' at once; unfreeze needs 2 of 3 approvals ---
w.freeze("anyone")
check("a frozen party is not eligible", False, w.eligible("anyone"))
expect_error("unfreeze with one approval", "labs/VoteThreshold",
             lambda: w.unfreeze("anyone", approvals=("m_labs",)))
w.unfreeze("anyone")                                   # default approvals: m_labs and m_trustee
check("unfreeze with two approvals restores eligibility", True, w.eligible("anyone"))
print("frozen now:", w.frozen() or "nobody")
""")

# =====================================================================================================
# 2. Oracle
# =====================================================================================================
md("N08", """
## 2. Oracle: the TCPI federation, the adapter and staleness

The TCPI (Taiwan Compute Price Index) is computed off-ledger from delivered GPU-hour trades:

1. collect the day's trades; 2. **winsorize** prices to +-10% of the reference band (the Silicon
Data vendor level); 3. take the volume-weighted average (**VWAP**); 4. **sunset rule**: with fewer
than 500 GPU-hours traded, carry yesterday's answer forward; 5. three federation members sign a
canonical message with **secp256k1**; any **2 of 3** signatures publish a round.

On-ledger, `Tcpi_Publish` verifies the signatures inside Daml (`DA.Crypto.Text.secp256k1`), checks
that the day increases, that `asOf` is not in the future and that a move above 50% carries the
emergency flag. Labs reads the price through an adapter that applies the **84% haircut** and fails
closed when the round is older than **172,800 s** (2 days). EVM Labs uses a Chainlink-shaped
`TcpiOracle` with the same answer, decimals and staleness rule.
""")

md("N09.md", """
### N09 · A dry run of the index engine
**Concept:** off-ledger computation, on-ledger verification. **Look for:** the vendor API refuses a
request without `X-API-Key` (the key is a *demo* key); two outlier trades are clamped to the band;
the answer equals the VWAP of the clamped trades. Nothing is published here (a copy of the engine).
""")

code("N09", """
# --- N09: vendor band over HTTP (demo API key), synthetic trades, winsorize and VWAP (dry run) ---
from petahour_canton.mocks.silicon_data import API_KEY, API_KEY_HEADER, REFERENCE_TICKER
from petahour_canton.mocks.tcpi_federation import winsorize, winsorized_vwap

ticker = REFERENCE_TICKER["TCPI-B200"]                 # vendor ticker used as the reference band
url = srv.url + "/silicon-data/v1/prices"
no_key = requests.get(url, params={"ticker": ticker}, timeout=5)
band = requests.get(url, params={"ticker": ticker}, headers={API_KEY_HEADER: API_KEY}, timeout=5)  # demo key
check("vendor API refuses a request without X-API-Key", 401, no_key.status_code)
check("vendor API answers with the demo key", 200, band.status_code)
display(pd.DataFrame([band.json()]))

engine = copy.deepcopy(w.mocks.tcpi.engine)            # a copy: the dry run publishes nothing
trades = scenarios.synthetic_trades()                  # ten demo trades, two of them outliers
day = engine.last.day + 1 if engine.last is not None else 1
engine.add_trades(day, trades)
dry = engine.compute(day, w.now * 1_000_000)           # timestamps in microseconds
clamped = winsorize(trades, engine.band)
trade_table = pd.DataFrame([{"tradeId": t.trade_id, "gpuHours": t.gpu_hours, "price": t.price,
                             "winsorizedPrice": c.price, "clipped": c.price != t.price}
                            for t, c in zip(trades, clamped)])
display(trade_table)
print(f"band {engine.band} -> basis {dry.basis}, answer {dry.answer}")
check("dry run: basis is the winsorized VWAP", "VWAP", dry.basis)
check("dry run: answer = VWAP of the clamped trades",
      winsorized_vwap(trades, engine.band).quantize(Decimal("0.00000001")), dry.answer)
check("two outliers are clamped to the +-10% band", 2, int(trade_table["clipped"].sum()))
""")

md("N10.md", """
### N10 · Publish day 1 and read it through the adapter
**Concept:** the signed round becomes a `TcpiRound` contract; Labs *fetches* the feed inside its
own choices, so a price can never be "pushed" into a loan. **Look for:** answer 3.68, the 84%
haircut and **3,091,200 atoms** (US$3.0912) of borrowing value per GPU-hour. The cell ends with the
**sunset rule**: a day with only 305 GPU-hours carries 3.68 forward.
""")

code("N10", """
# --- N10: publish day 1 = 3.68000000 with signers 0 and 2; adapter quote; sunset rule ---
d1 = w.publish_tcpi(answer="3.68000000", signers=(0, 2))
q = w.quote()                                          # the adapter's view: answer, asOf, price36
display(pd.DataFrame([{k: v for k, v in d1.items() if k != "roundCid"}]))
check("day 1 answer", Decimal("3.68"), Decimal(str(d1["answer"])))
check("haircut: the oracle counts 84%", 8_400, w.params.haircut_bps)
# price36 = answer x haircut in 36-decimal fixed point; the value of one GPU-hour in USD atoms:
check("value of one GPU-hour (atoms)", 3_091_200, REF.oracle_value(hours_to_atoms(1), q.price36))

# Sunset rule (dry run): fewer than 500 GPU-hours on a day carries the last answer forward.
sun = copy.deepcopy(w.mocks.tcpi.engine)
sun.add_trades(d1["day"] + 1, trades[:4])              # 80 + 60 + 75 + 90 = 305 GPU-hours
carried = sun.compute(d1["day"] + 1, (w.now + 1) * 1_000_000)
print("thin day:", carried.basis, carried.answer)
check("sunset: < 500 GPU-h carries the last answer forward", ("CARRIED-FORWARD", Decimal("3.68")),
      (carried.basis, carried.answer))
""")

md("N11.md", """
### N11 · What the ledger refuses (on forks)
**Concept:** the checks live in the Daml choice, not in the publisher. Each case runs on
`w.fork()`, a deep copy of the simulated network, so the main timeline is untouched.
**Look for:** `QuorumNotMet` (one signature), `DayNotIncreasing`, `DeviationTooLarge` with
`bps=6000` for a 60% move without the emergency flag, and **fail-closed staleness**: fresh at
exactly 172,800 s, `StalePrice age=172801` one second later.
""")

code("N11", """
# --- N11: quorum, day order, deviation and staleness, each on a fork ---
f = w.fork()
expect_error("one signature is not a quorum", "labs/QuorumNotMet",
             lambda: f.publish_tcpi(answer="3.70000000", signers=(1,)))
f = w.fork()
expect_error("the same day twice", "labs/DayNotIncreasing",
             lambda: f.publish_tcpi(answer="3.70000000", day=d1["day"]))
f = w.fork()
# local_checks=False skips the publisher's own pre-check so the *ledger* refusal is shown
expect_error("a 60% move without the emergency flag", "labs/DeviationTooLarge",
             lambda: f.publish_tcpi(answer="1.47200000", local_checks=False), bps="6000")

g = w.fork()
g.advance(w.params.max_staleness - (g.now - d1["asOf"]))   # exactly 172,800 s after asOf
check("fresh at exactly 172,800 s (the boundary is inclusive)", True, isinstance(g.quote(), REF.Quote))
g.advance(1)
stale = g.quote()                                      # the adapter returns the error, it never guesses
check("stale one second later", "labs/StalePrice", getattr(stale, "error_id", None))
check("stale age", "172801", stale.meta_dict.get("age"))
""")

md("N12.md", """
### N12 · Day 2: the S6 print
**Concept:** *any* two of the three federation keys form a quorum. **Look for:** day 2 =
3.65342900 signed by 0 and 1, and the table of rounds published so far.
""")

code("N12", """
# --- N12: publish day 2 = 3.65342900 (the S6 print) with signers 0 and 1 ---
S6_ANSWER = "3.65342900"
d2 = w.publish_tcpi(answer=S6_ANSWER, signers=(0, 1))
check("day 2 answer (signers 0 and 1)", Decimal(S6_ANSWER), Decimal(str(d2["answer"])))
display(pd.DataFrame(w.prints).drop(columns=["roundCid"]))
""")

# =====================================================================================================
# 3. Receipts
# =====================================================================================================
md("N13", """
## 3. Receipts: passport, attestation and physical capacity

A **GPU passport** registers a host's GPUs (SKU, count). An **attestation** proves the GPUs are
genuine and the TEE key belongs to them: the host's TEE produces an NVIDIA-NRAS-style **EAT**
(an ES384-signed JWT; mocked here, key id `mock-nras-es384-1`); an attestation federation checks it
off-ledger and 2 of 3 members sign a canonical message that the Daml choice verifies before writing
a `PodAttestation`.

A **warehouse receipt** is a claim on GPU-hours. The **capacity registry** makes sure receipts can
never exceed what the GPUs can physically deliver before expiry: `GPUs x hours until expiry`,
cumulative, never released. The custodian keeps a `BailmentRecord` as the warehouse evidence.

**Why no wrapper token.** In the EVM build the receipt NFT is wrapped into an ERC-20-like
collateral token before it can be posted. On Canton the receipt contract itself is *pledged* into
the loan position (`PledgedReceipt`), so there is no second representation to keep in sync.
""")

md("N14.md", """
### N14 · Passport P-1 and its attestation
**Look for:** the EAT header (`alg` ES384, `kid` mock-nras-es384-1), that it verifies against the
mock NRAS JWKS, and one `PodAttestation` signed by members 0 and 2.
""")

code("N14", """
# --- N14: register passport P-1 (host1, B200, 8 GPUs); NRAS-style EAT; 2-of-3 attestation ---
from petahour_canton.ledger import templates as T
from petahour_canton.mocks.pod_nras import decode_jws, verify_eat

w.register_passport("host1", "P-1", "B200", 8)
att = w.attest("P-1")                                  # EAT from the mock NRAS, then the federation
header, claims, _sig, _signing_input = decode_jws(att["token"])
print("EAT header:", header)
display(pd.DataFrame([{"claim": k, "value": str(v)[:70]} for k, v in claims.items()]))
check("EAT signing key id", "mock-nras-es384-1", header.get("kid"))
check("EAT algorithm", "ES384", header.get("alg"))
check("EAT verifies against the NRAS JWKS", True, bool(verify_eat(att["token"], w.mocks.nras.jwks(), now=w.now)))
check("attestation signed by 2 of 3 (signers 0 and 2)", [0, 2], att["signers"])
pods = w.ledger.active_contracts([w.parties["registry"]], [T.POD_ATTESTATION])   # registry's ACS
check("a PodAttestation is on the ledger", 1, len(pods))
""")

md("N15.md", """
### N15 · The physical capacity cap (on a fork)
**Concept:** a 1-GPU passport with an 80-hour window can back at most 80 GPU-hours, ever.
**Look for:** 81 h refused with `ExceedsPhysicalCapacity(81, 80)`; 50 h accepted; another 50 h
refused with `(50, 30)`; a receipt to an ineligible owner refused; a suspended passport refused
with `NotAttested`. **EVM Labs:** `CapacityRegistry` with the same rule.
""")

code("N15", """
# --- N15: capacity cap on a 1-GPU passport with an 80 h window ---
f = w.fork()
f.register_passport("host1", "P-2", "B200", 1)
f.attest("P-2")
window = 80 * 3600                                     # expiry 80 hours from now
expect_error("81 h on an 80 h window", "labs/ExceedsPhysicalCapacity",
             lambda: f.mint_receipt("host1", 81, window, passport_id="P-2"), requested="81", available="80")
f.mint_receipt("host1", 50, window, passport_id="P-2")
check("50 h fits", 50, f.capacity("P-2")["encumberedHours"])
expect_error("another 50 h exceeds the 30 h left", "labs/ExceedsPhysicalCapacity",
             lambda: f.mint_receipt("host1", 50, window, passport_id="P-2"), requested="50", available="30")
expect_error("a receipt cannot go to an ineligible owner", "labs/NotEligible",
             lambda: f.mint_receipt("host1", 10, window, passport_id="P-2", owner="sanctioned"))
f.suspend_passport("P-2")                               # e.g. a failed re-attestation
expect_error("a suspended passport cannot mint", "labs/NotAttested",
             lambda: f.mint_receipt("host1", 10, window, passport_id="P-2"))
display(pd.DataFrame([f.capacity("P-2")]))
""")

md("N16.md", """
### N16 · The two S6 receipts
**Look for:** 1,000 h (20 days) for borrower1 and 10,000 h (60 days) for borrower2, transferred to
them (a transfer offer they accept); 11,000 GPU-hours of P-1's window used; the custodian sees its
two bailment records.
""")

code("N16", """
# --- N16: S6 receipts: 1,000 h (20 d) for borrower1, 10,000 h (60 d) for borrower2 ---
r1 = w.mint_receipt("host1", 1_000, 20 * DAY, owner="borrower1")    # minted to host1, then offered
r2 = w.mint_receipt("host1", 10_000, 60 * DAY, owner="borrower2")
cap = w.capacity("P-1")
check("capacity used on P-1 (GPU-hours)", 11_000, cap["encumberedHours"])
check("receipts issued on P-1", 2, cap["receiptsIssued"])
bails = w.ledger.active_contracts([w.parties["custodian"]], [T.BAILMENT_RECORD])
check("the custodian sees its bailment records", 2, len(bails))
check("borrower1 owns the 1,000 h receipt", w.party("borrower1"), w.receipts[r1]["owner"])
receipts = pd.DataFrame(list(w.receipts.values()))
receipts["owner"] = receipts["owner"].map(w.name)      # party id -> readable name
display(receipts.drop(columns=["bailmentHash"]))
""")

# =====================================================================================================
# 4. Deposits
# =====================================================================================================
md("N17.md", """
## 4. Deposits: senior, first-loss and the Labs co-investment

### N17 · Four intents, one batch
**Concept:** the **intent / batch** pattern. Each deposit is a `PoolIntent` signed by its
requester; the batcher applies them in one `Batch_Apply` ordered by `(opClass, requestedAt,
intentId)`. The pool has two tranches: **senior** (paid a share of interest first) and
**first-loss** (junior capital that absorbs losses first). Labs' treasury funds 750 and
co-invests it as 25% of first-loss. **Look for:** one batch, four filled items; senior1 20,000,
first-loss 3,000, Labs 750. **EVM Labs:** four separate `deposit()` transactions on two ERC-4626
vaults.
""")

code("N17", """
# --- N17: treasury funds 750; senior1 20,000; junior1 2,250; treasury co-invests 750; one batch ---
n0 = len(w.batcher.reports)
with w.batch():                                        # queue the intents, flush once at the end
    w.treasury_fund(750)
    w.deposit_senior("senior1", 20_000)
    w.deposit_first_loss("junior1", 2_250)
    w.treasury_co_invest(750)
reports = w.batcher.reports[n0:]
display(pd.DataFrame([r.row() for r in reports]))
check("one batch", 1, len(reports))
check("four intents filled", (4, 4), (reports[0].items, reports[0].filled))
cents("senior1 value", "20000.00", w.senior_value("senior1"))
cents("first-loss claim", "3000.00", w.fl_claim())
cents("Labs' co-investment (25% of first-loss)", "750.00", w.first_loss_value("treasury"))
st = w.state()
holdings = pd.DataFrame([{"party": w.name(k), "tranche": "senior", "shares": v, "generation": ""}
                         for k, v in st.holdings.senior.items()]
                        + [{"party": w.name(k[0]), "tranche": "first-loss", "shares": v, "generation": k[1]}
                           for k, v in st.holdings.first_loss.items()])
display(holdings)
""")

md("N18.md", """
### N18 · The curator allocates to the lending market
**Concept:** the pool is a vault on top of a lending market (Morpho-style): idle cash is
*allocated* to the market, where borrowers draw it. **Look for:** `totalSupplyAssets` 23,000 and
no idle cash.
""")

code("N18", """
# --- N18: the curator allocates 23,000 to the market ---
w.allocate(23_000)
st = w.state()
cents("pool lent to the market (totalSupplyAssets)", "23000.00", st.market.tSA)
check("idle cash after allocation", 0, st.vault.idle)
snap = w.snapshot()                                    # PoolSnapshot fields as Decimal USD
display(pd.DataFrame([{k: snap[k] for k in ("idle", "marketCash", "totalSupplyAssets", "totalBorrowAssets")}]))
""")

# =====================================================================================================
# 5. Borrow
# =====================================================================================================
md("N19.md", """
## 5. Borrow

### N19 · borrower1 pledges 1,000 h and borrows 98% of its limit
**Concept:** the receipt is pledged *into* the `LoanPosition`; the health check runs inside the
batch with the fetched TCPI price: limit = hours x price x 84% x LLTV. A **0.5% origination fee**
is charged **on growth only**: on the part of the debt above the highest balance already charged
(`feePaidUpTo`). **Look for:** limit **1,918.05**, borrow **1,879.69**, fee **9.40**; 1,918.06 is
refused. A fork then repays 500 and re-borrows 500 (no fee: no growth) and borrows 30 more (fee
0.15). **EVM Labs:** `LabsVault.borrow` with the same rounding.
""")

code("N19", """
# --- N19: borrower1 posts 1,000 h; limit 1,918.05; borrows 98% = 1,879.69; fee on growth only ---
w.post_collateral("borrower1", [r1], "p1")
limit1 = w.max_borrow("p1")
cents("borrower1 limit", "1918.05", limit1)
f = w.fork()
expect_error("borrowing 1,918.06 is refused", "labs/InsufficientCollateral",
             lambda: f.borrow("borrower1", "p1", "1918.06"))

b1 = w.borrow("borrower1", "p1", "1879.69")            # 98% of the limit, rounded to cents
check("borrower1 borrows 1,879.69", Decimal("1879.69"), usd(int(b1["assetsOut"]) + int(b1["fee"])))
cents("origination fee (0.5%)", "9.40", b1["fee"])

# Origination on growth, on a fork: repaying and re-borrowing the same amount pays nothing.
f = w.fork()
f.repay("borrower1", "p1", 500)
again = f.borrow("borrower1", "p1", 500)
more = f.borrow("borrower1", "p1", 30)
check("re-borrowing repaid principal pays no fee", 0, int(again["fee"]), 1)
cents("30 of new growth pays 0.15", "0.15", more["fee"])
display(pd.DataFrame([{"step": "borrow 1,879.69", "fee": usd(b1["fee"])},
                      {"step": "fork: repay 500, borrow 500", "fee": usd(again["fee"])},
                      {"step": "fork: borrow 30 more", "fee": usd(more["fee"])}]))
""")

md("N20.md", """
### N20 · borrower2 pledges 10,000 h
**Look for:** 18,796.89 borrowed (98% of its limit) and pool utilisation **89.9%**.
""")

code("N20", """
# --- N20: borrower2 posts 10,000 h and borrows 18,796.89; utilisation 89.9% ---
w.post_collateral("borrower2", [r2], "p2")
b2 = w.borrow("borrower2", "p2", "18796.89")
check("borrower2 borrows 18,796.89", Decimal("18796.89"), usd(int(b2["assetsOut"]) + int(b2["fee"])))
snap = w.snapshot()
check("utilisation 89.9%", Decimal("89.9"), round(snap["utilisation"] * 100, 1))
display(pd.DataFrame([{k: snap[k] for k in ("totalSupplyAssets", "totalBorrowAssets", "utilisation",
                                             "seniorClaim", "firstLossClaim", "treasuryCash")}]))
""")

# =====================================================================================================
# 6. Accrual, settle, curator fee, licence
# =====================================================================================================
md("N21", """
## 6. Accrual, settle, curator fee and licence

**Lazy accrual.** Interest is not written every second. The ledger stores the market state as of
the last batch; *views* (`view_sa`, `debtOf`) compute what it would be now; a **settle** writes it
into the state and runs the **waterfall**: 10% curator fee, then the seniors' share, then
first-loss, with Labs' quarter of first-loss. Because the batcher is the only writer, a settle is
just another batch item that anyone may request (`OpSettle`). The **data licence** (10 bp a year
of the average loan balance) accrues on `loanSeconds`, the integral of the loan balance over ledger
time, so it is exact whatever the batch cadence. EVM Labs does the same in `_accrue()` on every
call.
""")

md("N22.md", """
### N22 · One day of interest
**Look for:** the *view* moves before the settle; then interest **6.7979**, curator **0.6798**,
seniors **+4.3843**, first-loss **+1.7338**, Labs **+0.4335**, licence **0.0566**.
""")

code("N22", """
# --- N22: advance one day; the view moves first, then settle writes it (the waterfall) ---
st0 = w.state()
base = dict(senior=w.senior_value("senior1"), fl=w.fl_claim(), cur=w.curator_value(),
            labs=w.first_loss_value("treasury"), tsa=st0.market.tSA)
w.advance(DAY)
view = REF.view_sa(w.state().market, w.params, w.now)  # what the market is worth *now* (a view)
stored = w.state().market.tSA                          # what the ledger stores (last batch)
interest = view - base["tsa"]
w.settle()                                             # OpSettle: one batch item
display(pd.DataFrame([{"stored tSA before settle": usd(stored), "view tSA": usd(view),
                       "stored tSA after settle": usd(w.state().market.tSA)}]))
cents("one day of interest", "6.7979", interest)
cents("curator fee (10%)", "0.6798", w.curator_value() - base["cur"])
cents("seniors", "4.3843", w.senior_value("senior1") - base["senior"])
cents("first-loss", "1.7338", w.fl_claim() - base["fl"])
cents("Labs' quarter of first-loss", "0.4335", w.first_loss_value("treasury") - base["labs"])
cents("licence accrued (10 bp a year)", "0.0566", w.licence_accrued())
""")

md("N23.md", """
### N23 · Curator fees to the treasury; anyone pays the licence
**Concept:** sub-transaction privacy. The licensor `petahour` is paid, but its node only stores
the licence and treasury ledgers: no positions, holdings, intents or pool ledger. **Look for:** the
treasury receives exactly the collected fees; the licence is paid up; the set of templates
`petahour` can see.
""")

code("N23", """
# --- N23: collect curator fees into the treasury; 'anyone' pays the licence; petahour's view ---
cash0 = w.state().treasury.cash
cf = w.collect_curator_fees()
check("curator fees arrive in the treasury", int(cf["assetsOut"]), w.state().treasury.cash - cash0)
w.pay_licence("anyone")
check("the licence is paid up", w.licence_accrued(), w.state().treasury.licencePaid)
seen = sorted({e.template_id.split(":")[-1] for e in w.ledger.active_contracts([w.parties["petahour"]])})
print("templates petahour's node stores:", ", ".join(seen))
check("Petahour sees no positions, holdings, intents or pool ledger", set(),
      set(seen) & {"LoanPosition", "TrancheHolding", "PoolLedger", "PoolIntent"})
""")

md("N24.md", """
### N24 · borrower2 repays; a thin day
**Concept:** the waterfall pays seniors their target first; when utilisation is low, the interest
does not cover it and **first-loss earns 0**. **Look for:** a first-loss gain of exactly 0.
""")

code("N24", """
# --- N24: borrower2 repays everything; settle; a thin day pays first-loss nothing ---
w.repay_all("borrower2", "p2")
w.settle()
fl_before = w.fl_claim()
w.advance(DAY)
w.settle()
check("a thin day: first-loss earns 0", 0, w.fl_claim() - fl_before)
print("utilisation now:", w.snapshot()["utilisation"])
""")

md("N24a", """
### N24a · The escape lane: liveness without the batcher (on a fork)

The single-writer batch has an obvious risk: if the batcher stops, nobody can exit. Daml's answer
is the **escape lane**. When no batch has run for `escapeGrace` (2 days), the requester of an
intent may apply **that one intent** themselves, with `PoolIntent_Escape` /
`PoolLedger_Escape`: one item, forced Strict mode, the same checks as a batch. Only
**risk-reducing** operations use the lane:

| Escape lane open | Never through the lane |
|---|---|
| `OpRepay`, `OpSettle`, `OpPayLicence` (force sweep), senior and first-loss withdraw/redeem, `OpWithdrawCollateral`, `OpLiquidate` | `OpBorrow`, deposits, allocations (they add risk) |

`World` has no method for this (users would call it from their own wallet), so the next cell
builds the one-item command by hand. **Look for:** `EscapeNotOpen` before the grace period; after
2 days + 1 s the repay applies and `batchSeq` advances. The simulator measures the grace from the
intent's `requestedAt` and does not model the lane table; the Daml package enforces both
(`lastBatchAt + escapeGrace`, risk-reducing ops only) and tests them in `Test.Escape`
(T-ESC-01..05). **EVM Labs:** no equivalent is needed there, because users call the vault directly.
""")

code("N24b", """
# --- N24b: escape lane on a fork: the batcher is "down", borrower1 applies its own repay ---
from petahour_canton.ledger.api import ExerciseCommand, Submission


class BatcherDown(Exception):
    \"\"\"Raised inside `with f.batch()` so the queued intent is never flushed (batcher outage).\"\"\"


f = w.fork()
debt0 = f.debt("p1")
try:
    with f.batch():
        f.repay("borrower1", "p1", 100)                # creates the PoolIntent and queues it
        raise BatcherDown                              # ... and the batch never runs
except BatcherDown:
    pass
queued = f.batcher.pending()
check("one intent is waiting for a batcher", 1, len(queued))


def escape(world, intent):
    \"\"\"PoolIntent_Escape as the requester: a one-item, Strict BatchArgs for its own intent.\"\"\"
    h = world.batcher.handles()                        # PoolLedger, feed, treasury, positions ...
    args = world.batcher._args(h, [intent], "Strict", world.now, "escape")   # same fields as Batch_Apply
    cmd = ExerciseCommand(T.POOL_INTENT, intent.cid, "PoolIntent_Escape", {"ledgerCid": h.ledger_cid, "args": args})
    # borrower1's node does not store the pool's contracts (it is not a stakeholder), so the
    # contracts the choice fetches are handed over by *explicit disclosure*: their created-event
    # blobs, read by a party that can see them (labs-ops publishes them for exactly this purpose).
    needed = {h.ledger_cid, h.config_cid, h.feed_cid, h.treasury_cid, h.freeze_cid, *h.satellites.values()}
    visible = world.ledger.active_contracts([world.parties["ops"]])
    disclosed = [e.disclosed() for e in visible if e.contract_id in needed]
    return world.ledger.submit(Submission(act_as=[world.party("borrower1")], commands=[cmd], disclosed=disclosed))


expect_error("escape before the 2-day grace", "labs/EscapeNotOpen", lambda: escape(f, queued[0]))
seq0 = f.batcher.handles().seq
f.advance(w.params.escape_grace + 1)                   # two days and one second without a batch
escape(f, queued[0])
check("escape applied: batchSeq advances by one", seq0 + 1, f.batcher.handles().seq)
check("the escaped intent is consumed", 0, len(f.batcher.pending()))
check("borrower1's debt went down", True, f.debt("p1") < debt0)
display(pd.DataFrame([{"debt before": usd(debt0), "debt after escape": usd(f.debt("p1")),
                       "batchSeq before": seq0, "batchSeq after": f.batcher.handles().seq}]))
""")

md("N25.md", """
### N25 · The licence clock (a fresh simulated pool)
**Concept:** `loanSeconds`. **Look for:** 73 days on 1,000 gives **0.20**; an idle month adds
nothing; 73 more days on 1,500 gives **0.50** in total. The chart shows the licence rising only
while money is lent.
""")

code("N25", """
# --- N25: licence timeline on a fresh pool: 73 d on 1,000, idle, 73 d on 1,500 ---
r08 = scenarios.s08_licence()                          # its checks: 0.20, idle adds 0, then 0.50
SIDE.append(r08)
lic = r08.tables["licence"]
print(lic.groupby("phase", sort=False)["licence"].agg(["first", "last"]))
show(CH.licence_line(lic))
check("licence after both loan periods (US$)", Decimal("0.50"), Decimal(str(lic["licence"].iloc[-1])), CENT)
""")

# =====================================================================================================
# 7. Economics
# =====================================================================================================
md("N26", """
## 7. Economics: base, bear and bull

The **test book** (F-BOOK): 8,700 senior and 1,300 first-loss (13%), 10,000 lent for a year on
6,500 GPU-hours at a 12% borrow rate. The first-loss return has a closed form:

$$ r_{FL} = \\frac{12\\% - 1.2\\% - \\text{loss} - 0.87 \\times 8\\%}{0.13} $$

(12% interest, minus the 10% curator fee, minus the loss, minus the seniors' 8% on 87% of the
book, over the 13% first-loss slice). Base 1% loss gives **2,185 bps**, bear 3% **646 bps**, bull
0.5% **2,569 bps**. Each case runs for a year on its own fork of a fresh simulated pool, with the
loss realised by an emergency print and a liquidation, and is compared with the exact reference
and the closed form.
""")

md("N27.md", """
### N27 · The model cases on the simulator
**Look for:** simulator = reference = closed form, within 1 bp.
""")

code("N27", """
# --- N27: base / bear / bull (and no-loss) on fresh simulators, against reference and closed form ---
r09 = scenarios.s09_model_cases()
SIDE.append(r09)
cases = r09.tables["cases"]
display(cases)
pins = {"base": 2_185, "bear": 646, "bull": 2_569}
for name, pin in pins.items():
    got = int(cases.set_index("case").loc[name, "returnBps"])
    check(f"{name}: first-loss return {pin} bps (+-1)", pin, got, 1)
show(CH.model_cases_bar(cases))
""")

md("N28.md", """
### N28 · Who earns what inside first-loss
**Concept:** Labs co-invests 25% of first-loss, so it earns (and loses) a quarter of the slice.
**Look for:** with no loss Labs earns **96 of 384** and the junior 288; in the base case a quarter
of 284 is **71.00**.
""")

code("N28", """
# --- N28: the co-invest split of the first-loss result ---
split = r09.tables["coinvest"]
display(split)
check("no loss: Labs earns 96 of 384", Decimal("96"), split.iloc[0]["labs"], Decimal("0.01"))
check("base case: Labs earns a quarter of 284 = 71.00", Decimal("71.00"), split.iloc[1]["labs"], Decimal("0.01"))
""")

# =====================================================================================================
# 8. Crash
# =====================================================================================================
md("N29", """
## 8. Crash: liquidation, and the loss landing in the same transaction

A crash print (TCPI down 60% in one step) is refused unless it carries the **emergency flag**: the
federation must deliberately attest an extreme move. Once published, the **monitor** (a party with
`readAs labs-ops`, not a stakeholder) recomputes health and submits `Monitor_Flag`; the ledger
re-checks health inside the choice and creates a `LiquidationOpportunity`. **Liquidators see only
opportunities, never positions.** The **liquidator bot** submits `OpLiquidate`, which runs in a
**priority batch**: it seizes collateral at the liquidation incentive, repays debt, and books any
**bad debt in the same transaction**, where first-loss absorbs it before seniors. EVM Labs does the
same inside `liquidate()`; Canton keeps that atomicity because the whole waterfall is one
`Batch_Apply`.
""")

md("N30.md", """
### N30 · The S6 crash on the main timeline
**Look for:** `DeviationTooLarge(6000)` without the flag; the monitor flags p1; one liquidation
repays **1,089.45** with **791.47** of bad debt; senior1 stays at **20,004.94**; first-loss drops
from **3,001.73** to **2,210.26**; Labs loses **197.87**. The last table reads the liquidation
transaction's own events: `badDebtTotal` rises inside it.
""")

code("N30", """
# --- N30: crash print refused, then emergency; monitor flags p1; the bot liquidates ---
CRASH = "1.46137160"                                   # the S6 crash answer: 40% of 3.65342900 (-60%)
expect_error("a 60% move is refused without the emergency flag", "labs/DeviationTooLarge",
             lambda: w.publish_tcpi(answer=CRASH, local_checks=False), bps="6000")
w.publish_tcpi(answer=CRASH, emergency=True)
check("the monitor flags p1", True, any(fl.position_id == "p1" and not fl.healthy for fl in w.monitor.history))
before = dict(senior=w.senior_value("senior1"), fl=w.fl_claim(), labs=w.first_loss_value("treasury"))
n0 = len(w.batcher.reports)
plans = w.run_liquidators()                            # the LiquidatorBot reads opportunities and acts
check("the liquidator bot acts once", 1, len(plans))
fills = [o for o in w.outcomes.values() if o.get("op") == "OpLiquidate" and o.get("status") == "filled"]
check("one liquidation filled", 1, len(fills))
liq = fills[-1]
cents("repaid", "1089.45", liq["repaid"])
cents("bad debt", "791.47", liq["badDebt"])
check("bad debt is booked in the liquidation transaction", int(liq["badDebt"]), w.state().market.badDebtTotal)
check("it ran as a priority batch", True, any(r.priority for r in w.batcher.reports[n0:]))
cents("senior1 before", "20004.94", before["senior"])
cents("first-loss before", "3001.73", before["fl"])
w.settle()
cents("senior1 after (the loss stops at first-loss)", "20004.94", w.senior_value("senior1"))
cents("first-loss after", "2210.26", w.fl_claim())
cents("Labs' share of the loss", "197.87", before["labs"] - w.first_loss_value("treasury"))
display(pd.DataFrame(w.monitor.rows(w.monitor.history)).tail(4))

# The liquidation transaction itself, as the Labs node P-L stored it: the PoolLedger it archived
# and the one it created. badDebtTotal changes *inside* this one transaction.
uid = [r for r in w.ledger.rows if r["ok"] and r["label"].startswith("Batch_Apply")
       and r["action"] == "bot_liquidate"][-1]["update_id"]
events = w.sim.projections["P-L"]
created = [e for e in events if e.kind == "created" and e.template_id.endswith("PoolLedger")]
after_ev = [e for e in created if e.update_id == uid][-1]
before_ev = [e for e in created if e.offset < after_ev.offset][-1]
tx_rows = pd.DataFrame([
    {"PoolLedger": "archived by the liquidation", "batchSeq": before_ev.args["batchSeq"],
     "badDebtTotal": usd(before_ev.args["market"]["badDebtTotal"])},
    {"PoolLedger": "created by the liquidation", "batchSeq": after_ev.args["batchSeq"],
     "badDebtTotal": usd(after_ev.args["market"]["badDebtTotal"])}])
display(tx_rows)
check("badDebtTotal rises in the liquidation transaction", usd(liq["badDebt"]),
      tx_rows["badDebtTotal"].iloc[1] - tx_rows["badDebtTotal"].iloc[0], CENT)
""")

md("N31.md", """
### N31 · 500 positions, a 40% fall, priority batches
**Concept:** throughput on Canton is bounded by **bytes** (the per-client traffic budget), not by
TPS; liquidations are class-1 items that jump the queue, in batches of up to K = 100.
**Look for:** every position flagged and liquidated, no batch above 100 items, and a loss of
**13.06%** of the loans (+-0.2% relative). The book uses a simulator-only bulk receipt path, so
the 500 receipts skip the capacity and attestation checks shown above.
""")

code("N31", """
# --- N31: fresh simulator, 500 positions at 98% of limit, TCPI -40%, priority batches K <= 100 ---
r11 = scenarios.s11_crash_book(positions=500, fall="0.40")
SIDE.append(r11)
d = r11.data
display(pd.DataFrame([{"batches": d["batches"], "positions": 500, "bytes": d["bytes"],
                       "simulated minutes": round(d["simulated_minutes"], 2),
                       "loss (US$)": usd(d["loss"]), "loss / loans": f"{float(d['loss_frac']):.2%}"}]))
display(r11.tables["batches"][["seq", "priority", "items", "filled", "bytes", "K"]].head(8))
check("crash book loss 13.06% of loans (+-0.2% rel.)", Decimal("0.1306"), Decimal(d["loss_frac"]), rel="0.002")
""")

md("N32.md", """
### N32 · The crash table
**Look for:** a 31% fall is absorbed by first-loss; 35% loses 5.8%, 50% 27.6%, 60% 42.0% of the
loans; seniors lose 16.7% at 50% and 33.4% at 60%. (Checked inside the scenario; the chart shows
where the loss crosses from first-loss into the senior tranche.)
""")

code("N32", """
# --- N32: the reference crash table for 31 / 35 / 40 / 50 / 60% falls (500 positions each) ---
crash = r11.tables["crash_table"]
display(crash)
by = crash.set_index(crash["fall"].astype(str))
check("60% fall: seniors -33.4%", Decimal("-0.334"), round(Decimal(str(by.loc["0.60", "seniorChange"])), 3), Decimal("0.001"))
show(CH.crash_chart(crash))
""")

# =====================================================================================================
# 9. clearWorthless
# =====================================================================================================
md("N33.md", """
## 9. Wipe-out and restart: `clearWorthless`

### N33 · A 2,000 loss on the test book
**Concept:** first-loss holdings are UTXO-style `TrancheHolding` contracts tagged with a
**generation**. When first-loss is wiped out, *anyone* may call `clearWorthless`: the pool bumps
`flGeneration` instead of touching every holder's contract (stale holdings are burned lazily by a
housekeeping item, `HkBurnStale`). New first-loss money then starts at a clean price. **Look
for:** seniors keep 8,000, first-loss covered 1,300, generation 1, a new junior's 1,000 worth
1,000.00 and the senior value unchanged. **EVM Labs:** `FirstLossVault.clearWorthless()`.
""")

code("N33", """
# --- N33: F-BOOK, a 2,000 loss wipes first-loss; anyone clears; a new junior deposits 1,000 ---
r12 = scenarios.s12_wipeout()
SIDE.append(r12)
display(r12.frame()[["name", "expected", "actual", "ok"]])
fw = r12.world
check("first-loss generation after clearWorthless", 1, fw.state().vault.flGeneration)
""")

# =====================================================================================================
# 10. Canton properties
# =====================================================================================================
md("N34", """
## 10. Canton properties: BFT ordering, confirmation, privacy, reassignment

**BFT ordering.** A synchronizer's sequencers order transactions with a BFT protocol: with N
sequencers it tolerates `f = floor((N-1)/3)` faulty ones and needs a quorum of `2f+1`. With more
than f crashed it **halts**: no new transactions (not *live*), but nothing wrong is ever committed
and the history never forks (*safe*). Byzantine sequencers up to f are detected and outvoted.

**Confirmation.** Each transaction is confirmed by the participants hosting its informee parties,
via a mediator group. `labs-ops` needs 2 of P-L/P-T/P-A: one node down still commits; two down
**time out**; a node that rejects everything cannot block (the other two confirm); a node that
approves an invalid transaction cannot push it through (the honest nodes reject). The mediators
also have a threshold.

| Fault (labs synchronizer) | Predicted |
|---|---|
| P-T down | commit |
| P-T and P-A down | timeout |
| P-T rejects everything | commit |
| P-T approves an invalid transaction | reject |
| mediators down: up to N - threshold | commit; beyond: timeout |
""")

md("N35.md", """
### N35 · Sequencer fault matrix for N = 4, 7, 13
**Look for:** predicted = observed in every row, `forkFree` always true, byzantine f detected.
""")

code("N35", """
# --- N35: crash k = 0 .. f+1 and byzantine f sequencers, for N = 4, 7 and 13 ---
r13 = scenarios.s13_bft()
SIDE.append(r13)
seq = r13.tables["sequencers"]
display(seq)
check("every sequencer case: predicted = observed", True,
      all(o.startswith(p) for p, o in zip(seq["predicted"], seq["observed"])))
""")

md("N36.md", """
### N36 · Confirmation faults
**Look for:** each observed outcome equal to the ADR prediction (table above).
""")

code("N36", """
# --- N36: participant and mediator faults on a labs-ops transaction ---
conf = r13.tables["confirmation"]
display(conf)
check("every confirmation case: predicted = observed", True, bool((conf["predicted"] == conf["observed"]).all()))
""")

md("N37.md", """
### N37 · Relative latency against N
A **model, not a measurement**: 250 ms + 40 ms x log2 N. It shows the shape (more sequencers,
slightly slower ordering), not a number to quote.
""")

code("N37", """
# --- N37: modelled confirmation latency by sequencer group size (a model, not a measurement) ---
lat = r13.tables["latency"]
display(lat)
show(CH.latency(lat))
""")

md("N38", """
### Privacy: who sees what, and why

There is no global state on Canton. A participant stores only the contracts its hosted parties
are **stakeholders** of (signatories and observers) and the parts of transactions they are
**informees** of (sub-transaction privacy). So borrower2's node never learns borrower1's position;
liquidators see `LiquidationOpportunity` contracts but not the positions behind them; the
licensor sees only licence and treasury data; senior lenders see the published `PoolSnapshot`.
One property belongs to the token, not to Labs: the **USDCx registry admin** is an informee of
every USDCx holding (as with any CIP-56 token registry). On EVM every node sees everything.
""")

md("N39.md", """
### N39 · The per-party privacy matrix (main timeline)
**Look for:** borrower2 sees none of borrower1's positions; petahour and liquidator1 see no
positions; liquidator1 sees every opportunity; senior1 sees the `PoolSnapshot`.
""")

code("N39", """
# --- N39: active contracts per party and template, as each party's node stores them ---
matrix = w.privacy_matrix()
display(matrix)
r14 = scenarios.s14_privacy(w)                         # its checks are recorded in w.checks()
show(CH.privacy_heatmap(matrix))
check("petahour stores no LoanPosition", 0, int(matrix.loc["petahour", "LoanPosition"]))
""")

md("N40.md", """
### N40 · The projection of the S6 liquidation transaction
**Concept:** each participant receives only the *views* of a transaction its parties are
informees of. **Look for:** the Labs nodes see the liquidation; borrower2's node P-U2 sees
nothing of it.
""")

code("N40", """
# --- N40: participants against the views of the liquidation transaction they received ---
proj = r14.tables["projection"]
display(proj)
check("P-U2 (borrower2's node) receives no view of the liquidation", 0,
      int(proj.set_index("participant").loc["P-U2", "events"]))
""")

md("N41", """
### Reassignment, and why USDCx payouts settle on the Global Synchronizer

A transaction runs on **one** synchronizer, so all its input contracts must be there. Moving a
contract between synchronizers is a **reassignment**: two transactions, *unassign* on the source
and *assign* on the target. In between, the contract is **in flight** and usable on neither side;
each reassignment bumps a counter. It is **not atomic** with anything else. Hence the ADR rule:
pool cash that is paid out in USDCx is reassigned to the Global Synchronizer (here `global-sim`),
together with the token rules and the receiver's transfer preapproval, and the payout runs there.
""")

md("N42.md", """
### N42 · A pool cash holding moves labs-sync-sim -> global-sim
**Look for:** `CONTRACT_NOT_FOUND` on both sides while in flight; counter 1 after assign; the
payout refused while the rules and preapproval are still on the labs side, then accepted on
global-sim; the modelled reassignment time (0.71 s).
""")

code("N42", """
# --- N42: reassign a USDCx holding, try to use it in flight, assign, pay out on global-sim ---
r15 = scenarios.s15_reassignment()
SIDE.append(r15)
display(r15.frame()[["name", "expected", "actual", "ok"]])
timings = r15.tables["timings"]
display(timings)
check("modelled reassignment time 0.71 s", 710, int(timings["ms"].sum()))
""")

md("N43.md", """
### N43 · Tier B: the same on the live sandbox
On the multi-sync sandbox the two synchronizers are `synchronizer-1` (the labs-sync stand-in) and
`synchronizer-2` (the Global Synchronizer stand-in). This cell first bootstraps the live World:
the 5 DARs are uploaded and vetted **per synchronizer per participant**, the parties are allocated
(Labs on `sandbox`, Petahour and the users on `pebblebox`, the USDCx admin on `sidebox`, which is
connected to synchronizer-2 only), then the USDCx registry, the TCPI feed and labs-ops' and
labs-compliance's singletons are created. The reassignment is then done for real: a contract is
created on synchronizer-1, unassigned, refused while in flight, assigned on synchronizer-2 and
used there. **Look for:** 25 DAR uploads that all match the built package ids, counter 1, and a
USDCx command pinned to synchronizer-1 refused (its admin's node is not there).
""")

code("N43", """
# --- N43: Tier B: live reassignment synchronizer-1 -> synchronizer-2 (skipped in Tier A) ---
if TIER != "B":
    skip(f"no live sandbox in use ({TIER_REASON}); the simulator result above stands")
else:
    print("live synchronizers:", live.ledger.synchronizer_aliases())
    live_parties = live.bootstrap()             # DARs, parties, users, registry, feed, singletons
    lab = live.live_lab                          # the live driver (orchestrator/live.py)
    display(pd.DataFrame(lab.net.topology()))
    uploads = pd.DataFrame(lab.uploads)
    display(uploads.groupby(["participant", "synchronizer"])["matchesManifest"].agg(["count", "all"]))
    display(live_parties[["name", "hosts"]].groupby("hosts")["name"].apply(", ".join).to_frame("parties"))
    r_live = lab.reassignment_demo()
    display(pd.Series(r_live).to_frame("live reassignment"))
    check("live: 25 DAR uploads match the built package ids", 25, int(uploads["matchesManifest"].sum()))
    check("live: reassignment counter after synchronizer-1 -> synchronizer-2", 1, r_live["counter"])
    check("live: a contract in flight cannot be used", True, r_live["inFlight"] != "accepted (unexpected)")
    check("live: a USDCx command pinned to synchronizer-1 is refused", True,
          r_live["usdcxOnSync1"] != "accepted (unexpected)")
""")

# =====================================================================================================
# 11. Traffic cost and EVM comparison
# =====================================================================================================
md("N44.md", """
## 11. Traffic cost and the EVM comparison

### N44 · Bytes and US$ per operation
**Concept:** on the Global Synchronizer a validator pays for the bytes its submissions put on the
sequencer (**US$60 per MB**). A transaction costs roughly an envelope plus its views times their
recipients. The simulator's byte model is calibrated against three public anchors: a preapproved
transfer **4,448 B**, propose-and-accept **8,554 B** and a MainNet CC transfer **8,400 B** (+-10%).
**Look for:** the per-operation table of the S6 timeline and the calibration checks.
""")

code("N44", """
# --- N44: bytes and US$ per World call of the S6 timeline (simulator's exact byte model) ---
r16 = scenarios.s16_traffic(w)                          # its checks are recorded in w.checks()
per_op = r16.tables["per_op"]
display(per_op.head(20))
for c in r16.checks:
    if c.name.startswith("calibration"):
        print(f"{c.name}: expected {c.expected}, measured {c.actual}, ok={c.ok}")
""")

md("N45.md", """
### N45 · Annual traffic cost, low and high volume (ADR 9.3)
**Look for:** L = **US$30,940 a year (3.9 bp** of the book) and H = **US$219,625 (27 bp)**.
""")

code("N45", """
# --- N45: annual cost for the L and H activity profiles ---
annual = r16.tables["annual"]
display(annual)
got = {c.name: c.actual for c in r16.checks}
check("annual cost L = US$30,940", 30_940, got["annual cost L (US$)"])
check("annual cost H = US$219,625", 219_625, got["annual cost H (US$)"])
""")

md("N46.md", """
### N46 · Batch bytes and the 880 kbps budget
**Concept:** a batch costs `F + B x v` bytes (F about 20 KB fixed; v 6 to 15 KB per item, which
includes the USDCx legs). 50 items = **320 to 770 KB**, i.e. a few seconds of one client's 880 kbps
budget. The simulator's measured batches sit below the band because pool cash is a book entry
there (no token legs).
""")

code("N46", """
# --- N46: the ADR batch-byte model for B = 10, 50, 100 against the simulator's measured batches ---
model, measured = r16.tables["batch_model"], r16.tables["batch_measured"]
display(model)
display(measured.head(10))
show(CH.batch_bytes(model, measured))
for note in r16.notes:
    print("note:", note)
""")

md("N47.md", """
### N47 · EVM gas next to Canton traffic
The EVM numbers are the Solidity Labs gas baseline (`scripts/evm_baseline.json`, from the EVM
build's Foundry gas report). **Gas price and ETH/USD are parameters at the top of the cell**, not
quotes. What the Canton premium buys: **privacy** (no public state), **deterministic finality**
(no reorgs), **atomic delivery-versus-payment** with USDCx on the Global Synchronizer, and
**institutional controls** (decentralized operator parties, confirmation thresholds,
credential-gated parties). What it costs: roughly two orders of magnitude more per operation than
an L2 at low gas prices.
""")

code("N47", """
# --- N47: EVM gas and US$ per operation beside Canton bytes and US$ for the same step ---
GAS_PRICE_GWEI = 0.01        # illustrative L2 execution gas price (parameter, not a quote)
ETH_USD = 3_000.0            # illustrative ETH price (parameter, not a quote)

r17 = scenarios.s17_evm_compare(w, gas_price_gwei=GAS_PRICE_GWEI, eth_usd=ETH_USD)
display(r17.tables["compare"])
display(r17.tables["lifecycle"])
check("EVM lifecycle gas 714,055", 714_055, EVM.lifecycle_gas(EVM.load_baseline()))
for note in r17.notes:
    print("note:", note)
""")

# =====================================================================================================
# 12. Tier B live replay
# =====================================================================================================
md("N48", """
## 12. Tier B: what runs live and what cannot

The JSON Ledger API v2 has **no static time**: ledger time is wall-clock time, so a year of
interest cannot be fast-forwarded on the sandbox. The economics above therefore come from the
simulator (Tier A) and are exact against the reference. A live replay runs the same intents at
wall-clock time and compares every `PoolLedger` field with the reference evaluated at the ledger's
actual `batchTime`s. The sandbox also reports `paidTrafficCost = 0`, so live byte counts are a JSON
size proxy, labelled as such.

The live World (`orchestrator/live.py`, a Python port of `Test.Setup`) runs every transaction on
`synchronizer-2`, the Global Synchronizer stand-in, because USDCx's admin is hosted only there.
Each submission is sent to the participant that hosts its acting parties; contracts a party cannot
see on its own node (the pool's factory and config, the freeze list) are passed as explicit
disclosures. One deviation from the ADR: `labs-ops` is hosted on one participant with threshold 1,
because multi-hosting a party needs the admin topology API, which the PoC does not drive. In Tier A
the three cells below print SKIP and the notebook still passes.
""")

md("N49.md", """
### N49 · Tier B: S6 steps 1 to 5 live, compared with the reference
Onboarding (with the sanctioned and retail refusals), two TCPI prints, the pool by a 2-of-3 vote,
the passport and two receipts, the deposits, the allocation, then post-and-borrow for both
borrowers at 98% of the live limit. After **every** batch the live `PoolLedger`,
`TreasuryLedger`, positions, holdings and fills are compared with `reference.pool.apply_batch`
evaluated at that batch's own `batchTime`. **Look for:** zero mismatches in every row.
""")

code("N49", """
# --- N49: Tier B: bootstrap live, replay S6 steps 1 to 5, compare PoolLedger with the reference ---
if TIER != "B":
    skip(f"no live sandbox in use ({TIER_REASON})")
else:
    s6_live = live.live_s6(5)                    # bootstraps first if N43 did not
    lab = live.live_lab
    display(lab.batch_table())
    cmp_live = lab.comparison_table()            # after the last batch
    with pd.option_context("display.max_rows", 100):
        display(cmp_live)
    print("refused:", s6_live["refused"])
    print("live limits (atoms):", s6_live["limit1"], s6_live["limit2"],
          "| borrowed:", s6_live["fill1"]["assetsOut"], s6_live["fill2"]["assetsOut"])
    check("live: refusals of the sanctioned and the retail applicant", 2, len(s6_live["refused"]))
    check("live: batches replayed", 6, len(lab.batches))
    check("live: mismatches with the reference over all batches", 0, sum(len(b.mismatches) for b in lab.batches))
    check("live: every field equal after the last batch", True, bool(cmp_live["equal"].all()))
""")

md("N50.md", """
### N50 · Tier B: per-party ACS counts on the sandbox
`/v2/state/active-contracts` for each party, asked on the participant that hosts it: the same
privacy property as N39, now from real Canton. **Look for:** `borrower2` sees none of
`borrower1`'s positions; the batcher sees no pool state of its own (it acts with `readAs ops`).
The metered submissions show `paidTrafficCost = 0` on the sandbox (traffic control is off).
""")

code("N50", """
# --- N50: Tier B: per-party active-contract counts via /v2/state/active-contracts ---
if TIER != "B":
    skip(f"no live sandbox in use ({TIER_REASON})")
else:
    lab = live.live_lab
    acs_live = lab.privacy_table()
    display(acs_live)
    by_party = acs_live.set_index("party")
    check("live: borrower1 sees its own position", 1, int(by_party.loc["borrower1", "borrower1 positions"]))
    check("live: borrower2 sees none of borrower1's positions", 0,
          int(by_party.loc["borrower2", "borrower1 positions"]))
    traffic_live = lab.traffic_table()
    display(traffic_live.groupby("participant")[["ms", "bytes", "paid_traffic_cost"]]
            .agg(["count", "sum"]).round(1))
    check("live: paidTrafficCost on the sandbox", 0, int(traffic_live["paid_traffic_cost"].sum()))
""")

# =====================================================================================================
# 13. Summary
# =====================================================================================================
md("N51.md", """
## 13. Summary

### N51 · Every check in one table
**Look for:** `all ok` and at least 60 checks. The table lists the notebook's own checks plus the
checks of each side study (their own worlds) and of the scenarios run on the main World.
""")

code("N51", """
# --- N51: all checks (notebook + scenarios), the per-scenario summary; stop the mock server ---
own_world = [r for r in SIDE if r.world is not w]       # side studies with their own worlds
all_checks = RT.checks_table([w.checklog, *own_world])
summary = all_checks.groupby("scenario", sort=False)["ok"].agg(checks="count", passed="sum").reset_index()
display(summary)
with pd.option_context("display.max_rows", 500, "display.max_colwidth", 60):
    display(all_checks[["scenario", "name", "expected", "actual", "tol", "ok"]])
n_checks = len(all_checks)
n_failed = sum(1 for ok in all_checks["ok"] if not bool(ok))
print(f"SUMMARY checks={n_checks} failed={n_failed} all_ok={n_failed == 0} tier={TIER}")
check("every check passed", 0, n_failed)
check("at least 60 checks", True, n_checks >= 60)
srv.stop()
CH.close_all()
""")

md("N52", """
### N52 · What this PoC proves, what it does not, and what comes next

**Proves (Tier A).** The Daml design ports the EVM Labs economics with exact parity: every S6
number above matches the pinned EVM figure at cent precision, and the model cases match the exact
reference and the closed form. The Canton-specific mechanisms behave as designed in the model:
2-of-3 decentralized operator parties, the single-writer batch with priority liquidations, the
escape lane, fail-closed staleness, physical capacity caps, sub-transaction privacy, non-atomic
reassignment, BFT safety without liveness beyond f faults, and the per-byte cost model.

**Known limitations.**

- **The simulator is a model of Canton, not Canton.** `CantonSim` re-implements the contract
  logic and the Canton rules this PoC needs. The Daml packages are built and tested separately
  (`make build test-daml`). The live tier (N43, N49, N50) bootstraps on the sandbox and replays
  S6 steps 1 to 5 only, with `labs-ops` hosted on one participant (threshold 1).
- **No static time over the JSON Ledger API.** Live ledgers run on wall-clock time, so
  year-long economics come from the simulator; a live replay can only compare at the ledger's own
  `batchTime`s.
- **`paidTrafficCost` is 0 on the sandbox**, so live byte counts are a size proxy; the US$ figures
  come from the simulator's calibrated byte model (anchors 4,448 / 8,554 / 8,400 B).
- **S6 cent precision.** The S6 pins are given in cents; checks use +-half a cent on 6-decimal
  atom arithmetic, and a few EVM figures (wei, 18 decimals) round differently below a cent.
- **Simplifications in the simulator.** The escape lane is measured from the intent's
  `requestedAt` and the lane table is not modelled (Daml enforces both); the 500-position crash
  book uses a bulk receipt path that skips capacity and attestation checks; simulated batches carry
  no USDCx legs, so measured bytes per item sit below the ADR band.
- **Mocks.** KYC, sanctions lists, NRAS attestation, Silicon Data prices and custodian records are
  mocks with fictional data; all keys are demo keys from public seeds.
- **EVM comparison.** Gas price and ETH/USD are illustrative parameters; L1 data fees are excluded.

**Next steps.** Multi-participant hosting of `labs-ops` (2-of-3 confirmation) through the admin
topology API, the live replay of the later S6 steps that need no time travel, then DevNet with
real USDCx. See the [implementation plan](../docs/06_implementation_plan.md), the
[test plan](../docs/07_test_plan.md), the [threat model](../docs/08_threat_model.md) and the
[cost and performance note](../docs/12_cost_and_performance.md).
""")


def build() -> nbformat.NotebookNode:
    nb = new_notebook(cells=CELLS)
    nb.metadata["kernelspec"] = {"display_name": "Python 3", "language": "python", "name": "python3"}
    nb.metadata["language_info"] = {"name": "python"}
    nb.metadata["petahour"] = {"plan": "BUILD_SPEC section (e)", "generator": "notebooks/build_notebook.py"}
    nbformat.validate(nb)
    return nb


def main(argv=None) -> int:
    out = Path((argv or sys.argv[1:] or [str(OUT)])[0])
    nb = build()
    nbformat.write(nb, str(out))
    n_code = sum(c.cell_type == "code" for c in nb.cells)
    print(f"wrote {out.name}: {len(nb.cells)} cells ({n_code} code)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
