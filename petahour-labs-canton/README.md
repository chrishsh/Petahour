# Petahour Labs on Canton

Proof of concept (Phase 0, 2026-12-07 to 2027-01-15) of **Petahour Labs on Canton**: the
Canton/Daml sister entity of the EVM build of Petahour Labs. Petahour Labs is a legally
separate GPU-hour credit entity next to the Petahour exchange. Borrowers (GPU hosts) pledge
attested GPU warehouse receipts, senior and first-loss LPs fund a pool in USDCx, prices come
from the TCPI index federation, and Petahour core is paid a 10 bp licence.

The EVM (Solidity) build stays the **parity reference**: every pinned number of its test
suite must reproduce here to the atom. The decision record is
[ADR-001 "Citadel-GS"](docs/design/ADR-001-citadel-gs.md) and the engineering contract is
[BUILD_SPEC](docs/design/BUILD_SPEC.md).

> Everything here is local and simulated. Keys are **demo only** (derived from public seeds),
> KYC, attestation and price services are mocks, and no DevNet, TestNet or MainNet action is
> taken in Phase 0.

## The decision in five bullets (ADR-001)

- **Security-maximal Daml port, anchored on the Global Synchronizer (GS).** The USDCx cash
  leg lives on the GS, so every atomic delivery-versus-payment (deposit, repay, liquidation,
  payout) runs there. A dedicated `labs-sync` synchronizer is deferred behind gate G3; a
  4-node `labs-shadow` synchronizer is used only for rehearsal and benchmarks.
- **No single Labs key, node or batcher can move value.** `labs-ops` is a decentralized
  2-of-3 party (Labs, an independent trustee, a fund administrator) hosted on three
  participants with three different KMS vendors. A party with confirmation threshold 2
  cannot submit, so it acts only through 2-of-3 `OpsRules` votes and narrow delegations.
- **Single-writer batching instead of a contended shared contract.** Users submit
  intents; the `labs-batcher` applies them in ledger-enforced order (cures, liquidations,
  deposits, releases, borrows, redeems, housekeeping). Outcomes are computed in Daml, escape
  lanes open if the batcher stalls, and standing pre-funded bids absorb liquidations.
- **Exact Solidity parity.** An integer-atom kernel (Numeric 0, floor/ceil `mulDiv`, a wide
  path above 10^38) and lazy accrual identical to Solidity. All pins (3,091,200;
  21.85 / 6.46 / 25.69 %; 13.06 %; the S6 crash set) and 41 mutation witnesses are the
  regression bar. `Hardened` mode applies documented fixes on top of `Parity` mode.
- **Fail-closed oracle and privacy by construction.** TCPI rounds carry 2-of-3 secp256k1
  signatures verified in the contract's `ensure` clause; the adapter counts 84 % of TCPI and
  refuses prices older than 2 days. Positions are per borrower and visible only to their
  stakeholders, KYC screening is mandatory, no names reach the ledger (an opaque case
  reference only), and receipts are pledged directly (no fungible wrapper).

Cost, from the ADR: about 100x the per-operation cost of an Ethereum L2, or US$30,940
(3.9 bp) to US$219,625 (27 bp) a year on a US$80M book. Open decisions are listed in
section 12 of the ADR (owner: project owner).

## Quick start, Tier A (offline, Python only) in 3 commands

From the folder that contains this README (quote the path if it has spaces):

```bash
make env        # 1. checks Python 3.10+ with requests, cryptography, pandas, matplotlib
make test-py    # 2. offline tests: exact reference model, Canton simulator, mocks
make notebook   # 3. runs the PoC notebook top to bottom into build/
```

Tier A needs no Daml tools, no network beyond 127.0.0.1 and no Docker. The notebook runs on
an in-memory Canton simulator, the mock off-chain services and the exact Python reference.
The executed copy is `build/petahour_labs_canton_poc.executed.ipynb`; the committed
[notebook](notebooks/petahour_labs_canton_poc.ipynb) keeps the outputs of a Tier A run.

## Tier B (live local Canton sandbox)

Tier B adds a real Canton 3.7.5 ledger: `dpm sandbox --multi-sync`, three participants on two
synchronizers, started without Docker.

1. `make env`: also reports dpm 3.7.5, Java (21 recommended, 25 works), Rosetta 2 on Apple
   Silicon (damlc is x86_64) and whether a sandbox already answers on port 7575.
2. `make build`: copies `daml/` to `LOCAL_BUILD` (outside Google Drive, whose file provider
   breaks the `.daml/` caches), runs `dpm build --all` there, and copies the five DARs plus
   `manifest.json` (package name to package id) into `build/dars/`.
3. `make test-daml`: Daml Script tests on the in-memory IDE ledger, with JUnit, coverage and
   a JSON summary in `build/`.
4. `make sandbox-up`: reuses a sandbox that already answers `/livez`, otherwise starts one
   and waits up to 120 s. State (pid, log, `ports.json`) goes to `build/sandbox/`.
5. `make sandbox-status`: version, connected synchronizers and uploaded packages for each
   participant.
6. `make notebook` (or `PETAHOUR_TIER=B make notebook`): the notebook picks Tier B when the
   sandbox answers and `build/dars/manifest.json` exists. The Python client uploads the DARs
   itself, once per synchronizer and participant. N43 bootstraps the live pool and moves a
   contract between the synchronizers, N49 replays S6 steps 1 to 5 and compares every batch
   with the reference, N50 shows each party's ACS. `python3 -m pytest -m live tests` runs the
   same on the sandbox (about 1.5 minutes; `tests/test_world_live.py`).
7. `make sandbox-down`: stops only a sandbox that this project started. A reused sandbox is
   left running.

| Participant | JSON API | Synchronizers | Role in the PoC |
|---|---|---|---|
| sandbox | 7575 | synchronizer-1, synchronizer-2 | Petahour Labs participant |
| pebblebox | 7864 | synchronizer-1, synchronizer-2 | Petahour core, TCPI federation, investors and borrowers |
| sidebox | 8864 | synchronizer-2 only | USDCx registry (GS-only stakeholder) |

synchronizer-2 stands in for the Global Synchronizer and synchronizer-1 for a dedicated Labs
synchronizer. **Never pass `--dar` together with `--multi-sync`**: the upload cannot pick a
synchronizer. DARs are uploaded with `POST /v2/dars?vetAllPackages=true&synchronizerId=<id>`.

`make all` runs everything in order (env, build, vectors, traces, build again, test-daml,
test-py, notebook, docs-check), and `make clean` removes `build/` and `LOCAL_BUILD`
(keeping only the runtime state of a sandbox this project started, which keeps running).
`make help` lists the targets. Tool paths are overridable: `make build DPM=... LOCAL_BUILD=...`
and `make env PY=...`.

## Canton in one minute (terms used throughout)

- **Party**: an identity that signs or observes contracts (an LP, a borrower, `labs-ops`).
- **Participant (validator)**: a node that hosts parties and stores their contracts. A
  party can be hosted on several participants with a confirmation threshold.
- **Synchronizer**: orders and delivers the encrypted messages of a transaction. It never
  sees contract contents. A transaction runs on exactly one synchronizer.
- **Template, contract, choice**: a template is a contract type written in Daml; a
  contract is an immutable instance; a choice is an action that archives or creates
  contracts, authorized by its controllers. Signatories must authorize creation.
- **DAR and package id**: a DAR is the compiled archive of a Daml package; the package id
  is its hash. `manifest.json` records which ids this build produced.
- **Reassignment**: moving a contract between synchronizers in two steps (unassign, then
  assign). It is not atomic, and the contract is unusable while in flight.

## Repository map

```text
petahour-labs-canton/
  README.md            this file
  Makefile             entry points (make help)
  daml/                five Daml packages, built with `dpm build --all` (multi-package.yaml)
    iface/             CIP-56-shaped interfaces (Holding, Allocation, Transfer)
    core-stub/         Petahour core contracts Labs only reads (TCPI feed, passports)
    mockcash/          MockUsdcx cash registry
    labs/              Petahour Labs logic: membership, oracle adapter, receipts, pool, liquidation
    test/              Daml Script tests (never uploaded to a ledger)
  offchain/            Python package petahour_canton: exact reference, Canton simulator,
                       JSON Ledger API client, mock services, batcher, World facade
  notebooks/           the commented PoC notebook (Tier A outputs committed)
  tests/               pytest suite and cross-language vectors (tests/vectors/)
  docs/                architecture, UML, sequences, state machines, plans, threat model,
                       runbook, EVM mapping, install guide, cost; diagrams/ holds the sources
  scripts/             build_local.sh, sandbox_up/down/status.sh, run_notebook.sh,
                       check_diagrams.py, vector and trace generators
  build/               generated, never committed: dars/, test reports, executed notebook,
                       docs-check report, sandbox/ (pid, log, ports.json)
```

## Documentation

- [docs/README.md](docs/README.md): index and reading order.
- Design: [ADR-001](docs/design/ADR-001-citadel-gs.md) and [BUILD_SPEC](docs/design/BUILD_SPEC.md).
- Architecture: [functional](docs/01_functional_architecture.md),
  [technical](docs/02_technical_architecture.md), [UML](docs/03_uml.md),
  [sequences](docs/04_sequences.md), [state machines](docs/05_state_machines.md).
- Delivery: [implementation plan](docs/06_implementation_plan.md),
  [test plan and traceability](docs/07_test_plan.md).
- Operations and risk: [threat model](docs/08_threat_model.md), [runbook](docs/09_runbook.md),
  [install guide](docs/11_install_guide.md), [cost and performance](docs/12_cost_and_performance.md).
- Porting: [EVM to Canton mapping](docs/10_evm_to_canton_mapping.md).

`make docs-check` validates the diagrams (syntax, references, embedded copies equal their
sources, optional rendering with `mmdc` or `plantuml`) and checks that every test id in the
test plan exists in code.

## Known limitations

- The Canton simulator is a model of Canton, not Canton. Byzantine and crash fault
  tolerance of sequencers and confirmation thresholds are shown only in the simulator; the
  local sandbox synchronizers use a single-node sequencer.
- The sandbox cannot advance ledger time over the JSON API (no static time). Time-dependent
  scenarios run in Daml Script and in the simulator; the live replay covers only steps that
  need no time travel.
- `paidTrafficCost` is 0 on the sandbox because traffic control is off. Traffic costs come
  from the bytes model calibrated to measured anchors (4,448 B and 8,554 B).
- The S6 crash scenario is pinned at cent precision only.
- Holdings use a CIP-56-shaped shim and a `MockUsdcx` registry, not the real
  `splice-api-token-*` packages (planned for Phase 1).
- KYC screening, NRAS attestation, the TCPI federation and the Silicon Data band are mocks
  served from 127.0.0.1. Signing keys are demo keys from public seeds.
- Daml builds must run outside Google Drive (`LOCAL_BUILD`), and damlc 3.7.4 needs Rosetta 2
  on Apple Silicon.
- Diagram rendering in `make docs-check` runs only when `mmdc` or `plantuml` is installed;
  otherwise it prints "render skipped".
