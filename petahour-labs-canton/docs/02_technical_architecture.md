# 02 Technical architecture

This document describes **where things run**: the production topology (synchronizers, validators, KMS, services), the PoC deployment on one Mac (Tier A and Tier B), and the PoC software components. Source of truth: [ADR-001 section 7](design/ADR-001-citadel-gs.md) and [BUILD_SPEC sections (a) and (d)](design/BUILD_SPEC.md).

Diagrams in this document:

| File | Kind | Shows |
|---|---|---|
| [diagrams/deployment_prod.mmd](diagrams/deployment_prod.mmd) | Mermaid flowchart | Production synchronizers, validators, services (embedded below) |
| [diagrams/deployment_prod.drawio](diagrams/deployment_prod.drawio) | draw.io | The same, with trust zones, KMS vendors, ports and data flows. Open in diagrams.net or the VS Code draw.io extension |
| [diagrams/deployment_poc.drawio](diagrams/deployment_poc.drawio) | draw.io | PoC Tier A and Tier B on one Mac, ports 7575, 7864, 8864 |
| [diagrams/components.mmd](diagrams/components.mmd) | Mermaid flowchart | Python modules against Daml packages (embedded below) |

## 1 Production topology

### 1.1 Synchronizers

Quorum is floor(2N/3)+1. A synchronizer tolerates f faulty sequencers with N >= 3f+1.

| Synchronizer | Phase | Sequencers | Quorum | Mediators | Operators | Role |
|---|---|---|---|---|---|---|
| **Global Synchronizer (GS), MainNet** | 1 to 3 | N = 13, f = 4 | 9 | SV-run group | 13 nodes run by **11 operators** (Digital Asset and Cumberland run 2 each, so faults can correlate by operator) | All Labs value contracts and USDCx DvP. PV36, Splice 0.10.x, Canton 3.7.x |
| GS TestNet and DevNet | 1 to 2 | per network | per network | per network | SVs | Integration testing, Sepolia USDCx |
| **labs-shadow** | 1 onward | N = 4, f = 1 | 3 | 3, threshold 2 | Labs, Trustee, Administrator, one independent | Benchmarks B1 to B6, DR and LSU rehearsal. No production value. Canton 3.8 open-source bundle |
| **labs-sync** (gated by G3) | 4 | N = 7, f = 2 | 5 | 5, threshold 3 | Labs, Trustee, Administrator, custodian, three independents. Petahour core runs none | Only when the USDCx admin is hosted natively on it **and** a measured trigger fires (more than 5 TPS for 7 days, privacy demand, Phase-2 traffic price, or GS SLA breaches) |

Rule R1: a pool's value-bearing contracts (ledger, positions, holdings, pledged receipts, cash) live on **one** synchronizer. Reassignment (unassign, in flight, assign) moves only non-pooled artefacts, and a contract is inactive while in flight (correction C6). The GS runs 3.7.x while labs-shadow runs 3.8, and 3.8-only features are not assumed on the GS (C7, C10).

### 1.2 Participants and KMS

Each Labs participant uses a **different KMS vendor** so that one vendor or cloud failure cannot take two of the three hosts. Namespace root keys are offline.

| Node | Operator | KMS | Hosts |
|---|---|---|---|
| P-L | Petahour Labs | AWS KMS | `labs-ops` (Confirmation), `labs-batcher` (Submission), `labs-issuer`, `labs-curator`, `labs-m-labs`, `labs-kyc-officer`, `labs-compliance` co-host |
| P-T | Independent trustee | Securosys HSM through the Canton KMS Driver | `labs-ops` (Confirmation), `labs-m-trustee`, `labs-batcher-standby` (inactive delegation), `labs-compliance` co-host |
| P-A | Fund administrator | GCP KMS | `labs-ops` (Confirmation), `labs-m-admin`, `labs-compliance` co-host |
| Petahour core participant | Petahour (sister entity) | its own | `petahour-oracle` (TcpiFeed), `petahour-registry` (passports, attestations), `petahour-treasury` |
| USDCx admin participant | USDCx registry operator | its own | `decentralized-usdc-interchain-rep::12208115...`, utility-bridge-v0 0.1.6 |
| Custodian participant | Warehouse bailee | its own | `BailmentRecord`, `ReserveAttestation` |
| KYC provider | Screening provider | its own | `ScreeningResult` (case reference only) |
| User participants | Each LP, borrower, liquidator (own or custodian-hosted) | their own | their parties. Labs nodes host them at most as Observation |

### 1.3 Authority: why one compromised node is not enough

- `labs-ops` is a **decentralized namespace** owned by Labs, Trustee and Administrator, hosted on P-L, P-T and P-A with a **confirmation threshold of 2**. A party with a threshold above 1 cannot submit (correction C2), so it acts only through `OpsRules` votes (2 of 3 member parties) or through narrow delegations (`BatcherDelegation`, `IssuerDelegation`, `ComplianceDelegation`, `MonitorDelegation`).
- At threshold 2 of 3, **safety holds but liveness does not** if two hosts are lost (C13). The runbook covers this.
- `labs-treasury` is an **external party** with three HSM keys and a `PartyToKeyMapping` threshold of 2. A co-signer policy engine (amount and recipient allow-lists, licence-cleared check, velocity limits) gates only transactions submitted as that party. It does **not** gate batches (C3).
- Batch correctness does not rely on the batcher. Outcomes are computed in Daml (`Labs.Pool.Logic`) inside the same transaction, which every stakeholder participant re-executes. The batcher chooses only which intents and when.

### 1.4 Off-ledger services

| Service | Runs on | Purpose |
|---|---|---|
| Labs registry API (primary and standby) | Labs infrastructure | Serves **explicit disclosures** (`IntentFactory`, `PoolConfig`, `UsdcxRules`) to user validators. Per-party quotas and rate limits (SC-15) |
| Batcher | P-L as `labs-batcher` | Single writer per pool. Adaptive K between 50 and 100, 300 KB cap, `commandId = sha256(poolId \| batchSeq)`, backoff and bisection |
| Standby batcher | P-T | Enabled only by a 2-of-3 `OpsRules` vote (`SetBatcherActive`, `RotateBatcher`) |
| Liquidation monitors (two) | P-L and P-T | Read through PQS, submit a verifiable `Monitor_Flag` as `MonitorDelegation` |
| PQS | P-L and P-T | Read models and 7-year audit retention (SC-24) |
| HSM co-signer policy engine | Labs infrastructure | Interactive submission for `labs-treasury`: prepare, sign with 2 of 3 HSM keys, execute |

### 1.5 Cash path

USDCx on the GS is minted and burned through Circle xReserve (13 to 15 minutes of Ethereum finality before a mint). Inbound cash is a CIP-56 `Allocation` with a mandatory `settleBefore`, executed inside the batch. Outbound cash is a one-step preapproved transfer. On TestNet the Canton domain id is 10001 and the Sepolia xReserve and USDC addresses are in ADR section 7.5 (correction C15).

### 1.6 Production diagram (Mermaid)

Source: [diagrams/deployment_prod.mmd](diagrams/deployment_prod.mmd). A richer draw.io version with trust zones and KMS boxes is [diagrams/deployment_prod.drawio](diagrams/deployment_prod.drawio).

```mermaid
%% Petahour Labs on Canton - production deployment (embedded in docs/02_technical_architecture.md).
%% Source: ADR-001 section 7. Solid = live path, dashed = rehearsal or gated path.
flowchart LR
  subgraph EXT["External systems"]
    direction TB
    eth["Ethereum + Circle xReserve<br/>USDC lock / release<br/>13-15 min finality"]
    nras["NVIDIA NRAS<br/>ES384 EAT tokens"]
  end

  subgraph GS["Global Synchronizer (MainNet) - all Labs value contracts and USDCx DvP (Phases 1-3)"]
    direction TB
    gs_seq["CantonBFT ordering: 13 sequencer nodes run by 11 operators<br/>DA x2, Cumberland x2, 9 other SV operators<br/>N=13, f=4, quorum 9 (faults can correlate by operator)"]
    gs_med["SV-run mediator group"]
    gs_cfg["PV36, Splice 0.10.x, Canton 3.7.x<br/>traffic US$60/MB, ledgerTimeRecordTimeTolerance 60 s<br/>caps 20 TPS and 880 kbps per client"]
  end

  subgraph SHADOW["labs-shadow (Phase 1 onward) - no production value"]
    direction TB
    sh_seq["CantonBFT, Canton 3.8 open-source bundle<br/>N=4 sequencers, f=1, quorum 3<br/>Labs, Trustee, Administrator, 1 independent"]
    sh_med["3 mediators, threshold 2"]
    sh_use["Benchmarks B1-B6, DR and LSU rehearsal"]
  end

  subgraph LSYNC["labs-sync (Phase 4, gated by G3)"]
    direction TB
    ls_seq["N=7 sequencers, f=2, quorum 5<br/>Labs, Trustee, Administrator, custodian,<br/>3 independent (Petahour core runs none)"]
    ls_med["5 mediators, threshold 3"]
    ls_cfg["Only once USDCx admin is hosted natively AND a trigger fires<br/>CIP-0132 RegisteredSynchronizer with paymaster, 30-day pruning"]
  end

  subgraph LABS["Petahour Labs validators - labs-ops decentralized namespace 2-of-3, confirmation threshold 2"]
    direction TB
    PL["P-L Petahour Labs - KMS: AWS KMS<br/>labs-ops (Confirmation), labs-batcher (Submission),<br/>labs-issuer, labs-curator, labs-m-labs, labs-kyc-officer,<br/>labs-compliance co-host"]
    PT["P-T Independent trustee - KMS: Securosys HSM (Canton KMS Driver)<br/>labs-ops (Confirmation), labs-m-trustee,<br/>labs-batcher-standby (inactive delegation), labs-compliance co-host"]
    PA["P-A Fund administrator - KMS: GCP KMS<br/>labs-ops (Confirmation), labs-m-admin,<br/>labs-compliance co-host"]
  end

  subgraph SVC["Labs off-ledger services"]
    direction TB
    api["Labs registry API + standby<br/>explicit disclosures (IntentFactory, PoolConfig,<br/>UsdcxRules), per-party quotas and rate limits"]
    bat["Batcher (labs-batcher, P-L)<br/>adaptive K 50 to 100, 300 KB cap,<br/>commandId = sha256(poolId | batchSeq)"]
    sbat["Standby batcher (P-T)<br/>enabled by a 2-of-3 OpsRules vote"]
    mon["Liquidation monitors x2<br/>(P-L and P-T), Monitor_Flag"]
    pqs["PQS on P-L and P-T<br/>read models, 7-year audit retention"]
    cos["HSM co-signer policy engine<br/>labs-treasury external party,<br/>3 HSM keys, PartyToKeyMapping threshold 2"]
  end

  subgraph OTHERS["Other validators"]
    direction TB
    PH["Petahour core participant<br/>petahour-oracle (TcpiFeed), petahour-registry<br/>(passports, attestations), petahour-treasury"]
    PU["USDCx admin participant<br/>decentralized-usdc-interchain-rep::12208115...<br/>utility-bridge-v0 0.1.6"]
    PC["Custodian participant<br/>BailmentRecord, ReserveAttestation"]
    PK["KYC provider party host<br/>ScreeningResult (caseRef only)"]
    PUSR["LP, borrower, liquidator validators<br/>own or custodian-hosted<br/>(Labs nodes at most Observation)"]
  end

  PL ==>|"submit + confirm"| GS
  PT ==>|"confirm (2 of 3 needed)"| GS
  PA ==>|"confirm (2 of 3 needed)"| GS
  PH ==> GS
  PU ==> GS
  PC ==> GS
  PK ==> GS
  PUSR ==>|"intents, allocations, preapprovals"| GS
  PL -.->|"rehearsal"| SHADOW
  PT -.->|"rehearsal"| SHADOW
  PA -.->|"rehearsal"| SHADOW
  PL -.->|"only after G3"| LSYNC
  PT -.->|"only after G3"| LSYNC
  PA -.->|"only after G3"| LSYNC
  bat -->|"Batch_Apply via JSON Ledger API v2"| PL
  sbat -.->|"failover"| PT
  mon -->|"Monitor_Flag (actAs monitor, readAs labs-ops)"| PL
  pqs --> mon
  PL --> pqs
  PT --> pqs
  api -->|"disclosed contracts"| PUSR
  cos -->|"interactive submission: prepare, 2-of-3 sign, execute"| PL
  PU <-->|"mint / burn"| eth
  nras -->|"EAT verified by the federation"| PH
```

### 1.7 Operations that touch the topology

| Date (UTC) | Event | Labs action |
|---|---|---|
| 2026-12-11 14:00 to 2026-12-12 | PV37 topology freeze and LSU | No topology, hosting or DAR-vetting changes on DevNet or TestNet. PoC work is local only |
| 2027-01-18 | Splice 0.11 on MainNet | Re-run DevNet smoke tests, check CIP-56 DAR versions |
| 2027-02-05 to 2027-02-06 | PV38 freeze and LSU | Drain intents, stop the batcher 2 h before, then verify package vetting and run a smoke batch after |

Package upgrades go through `dpm upgrade-check` and a 2-of-3 `OpsRules` vote, and each of the three participants vets independently (SC-17).

## 2 PoC deployment (Phase 0, local only)

The PoC runs on one Apple Silicon Mac. Daml is built outside Google Drive, in `~/.cache/petahour-labs-canton/daml`, from the sources under `daml/`. The draw.io picture is [diagrams/deployment_poc.drawio](diagrams/deployment_poc.drawio).

| Tier | What runs | Used for | Start |
|---|---|---|---|
| **Tier A** | Python only. `CantonSim` (in-memory model of Canton: topology, BFT, confirmation, privacy, clock, reassignment, traffic) plus the exact reference port and the mock HTTP server on 127.0.0.1 | Default of the notebook, pytest, BFT and privacy scenarios, traffic and cost model | `make test-py`, `make notebook` |
| **Daml Script** | `dpm test` and `dpm script --ide-ledger --all --static-time` over the five DARs | The Daml test catalogue (T-*), time travel | `make test-daml` |
| **Tier B** | `dpm sandbox --multi-sync`, three participants, two synchronizers, driven over the JSON Ledger API v2 by `JsonLedgerClient` | Live smoke: DAR upload per synchronizer, party hosting on both, a real borrow and repay, a real reassignment | `make sandbox-up` |

### 2.1 Tier B ports and roles

| Participant | JSON API | Ledger gRPC | Admin | Synchronizers | PoC role |
|---|---|---|---|---|---|
| sandbox | **7575** | 6865 | 6866 | synchronizer-1, synchronizer-2 | Petahour Labs participant |
| pebblebox | **7864** | 7865 | 7866 | synchronizer-1, synchronizer-2 | Petahour core and federation participant |
| sidebox | **8864** | 8865 | 8866 | synchronizer-2 only | USDCx registry stand-in (GS-only participant) |

| Synchronizer | Stand-in for | Contents |
|---|---|---|
| synchronizer-1 | A Labs dedicated synchronizer (labs-shadow or labs-sync) | Used for the reassignment demonstration |
| synchronizer-2 | The Global Synchronizer | `MockUsdcx` and every pool DvP. The sidebox is connected only here, so cash stakeholders force settlement on the GS |

Facts that shape the PoC (verified 2026-12-07 on this Mac, SDK 3.7.5):

- **Never pass `--dar` with `--multi-sync`.** Upload with `POST /v2/dars?vetAllPackages=true&synchronizerId=<id>` once per synchronizer and participant.
- The sandbox synchronizers are single-node sequencers. **BFT fault tolerance is shown only in the Tier A simulator.**
- Static time is not supported over the JSON API on the sandbox, so time travel runs only in Daml Script and the simulator.
- No authentication: any `userId` works. Parties are hosted on both synchronizers by calling `POST /v2/parties` once per synchronizer with the same hint.
- `paidTrafficCost` is 0 on the sandbox. The simulator meters bytes at US$60 per MB.
- A reassignment is two calls (unassign, then assign). Measured 0.71 s locally, with the contract inactive in between.

`detect_tier()` picks Tier B only if `build/dars/` holds the DARs and `localhost:7575/livez` answers, otherwise Tier A.

## 3 PoC software components

Python modules sit above the Daml packages. The `LedgerApi` protocol has two implementations: `CantonSim` (Tier A) and `JsonLedgerClient` (Tier B). A scenario written against `World` therefore runs on either tier.

Source: [diagrams/components.mmd](diagrams/components.mmd).

```mermaid
%% Petahour Labs on Canton - PoC components: Python modules against Daml packages
%% (embedded in docs/02_technical_architecture.md). Arrows read "uses" / "depends on".
flowchart LR
  nb["notebooks/petahour_labs_canton_poc.ipynb<br/>cells N00-N52"]

  subgraph PY["offchain/petahour_canton - Python 3.13, runtime deps: requests, cryptography, pandas, matplotlib"]
    direction TB
    subgraph ORCH["orchestrator/"]
      world["world.py - World facade<br/>offline() Tier A / live() Tier B"]
      batcher["batcher.py - single-writer batcher<br/>order, quotas, adaptive K, bisect"]
      monitor["monitor.py - health monitor<br/>submits Monitor_Flag"]
      scen["scenarios.py - s01 to s17"]
    end
    subgraph LEDGER["ledger/ - one LedgerApi, two implementations"]
      api["api.py - LedgerApi protocol<br/>Submission, TxResult, Event"]
      jclient["json_api.py - JsonLedgerClient<br/>JSON Ledger API v2 over requests"]
      values["values.py - Daml-LF JSON codec"]
      tmpl["templates.py - package-name template ids"]
    end
    errors["errors.py - LabsError, TransportError,<br/>retry map (b.4)"]
    subgraph SIM["sim/ - CantonSim, an in-memory model of Canton"]
      simc["canton.py - CantonSim(LedgerApi)"]
      simx["topology, bft, confirm, privacy,<br/>clock, reassign, traffic"]
      handlers["handlers/* - executable model<br/>of every Daml template and choice"]
    end
    subgraph REF["reference/ - exact Python port"]
      pool["pool.py - views, mutators, step, apply_batch"]
      refx["receipts.py, oracle.py, model.py, traces.py"]
    end
    atoms["atoms.py - atom kernel twin<br/>of Labs.Math and Labs.Units"]
    crypto["crypto/ - keccak (pure + fast),<br/>secp256k1 low-S, canonical messages"]
    mocks["mocks/ - Silicon Data, TCPI federation, NRAS,<br/>KYC, custodian, liquidator bot, MockServer 127.0.0.1"]
    reports["reports/ - tables, charts, EVM comparison"]
  end

  subgraph DAML["daml/ - SDK 3.7.5, five packages, built outside Drive"]
    direction TB
    iface["petahour-labs-iface<br/>Labs.Iface: Types, Holding, Allocation, Transfer"]
    corestub["petahour-core-stub<br/>Petahour: Crypto, Oracle, Passport"]
    mockcash["petahour-labs-mockcash<br/>MockCash.Usdcx"]
    labscore["petahour-labs-core<br/>Labs: Types, Errors, Math, Units, Time, Crypto,<br/>Governance, Membership, Oracle, Receipts, Reserve,<br/>Treasury, Pool.*, Liquidation"]
    testpkg["petahour-labs-test<br/>Test: Setup, Vectors, Traces, ... S6, Mutants"]
  end

  subgraph RUN["Runtimes"]
    direction TB
    ide["dpm test / dpm script --ide-ledger<br/>--static-time (time travel allowed)"]
    sbx["dpm sandbox --multi-sync<br/>JSON API 7575, 7864, 8864"]
  end

  vec["tests/vectors/*.json<br/>math, tcpi, attestation, eip712, trace_*"]

  nb --> world
  world --> batcher
  world --> monitor
  world --> scen
  world --> mocks
  world --> reports
  batcher --> api
  monitor --> api
  monitor --> pool
  api -->|"implemented by"| jclient
  api -->|"implemented by"| simc
  jclient --> values
  jclient --> tmpl
  jclient --> errors
  simc --> simx
  simc --> handlers
  handlers --> pool
  handlers --> refx
  pool --> atoms
  refx --> crypto
  mocks --> crypto
  atoms -->|"math_vectors"| vec
  crypto -->|"tcpi and attestation vectors"| vec
  refx -->|"trace_*.json"| vec
  vec -->|"gen_vectors.py, gen_trace_module.py"| testpkg
  mockcash --> iface
  labscore --> iface
  labscore --> corestub
  testpkg --> labscore
  testpkg --> mockcash
  testpkg --> corestub
  testpkg --> ide
  labscore -->|"DARs uploaded per synchronizer"| sbx
  mockcash -->|"DAR"| sbx
  corestub -->|"DAR"| sbx
  jclient -->|"HTTP, Tier B only"| sbx
  tmpl -.->|"names must match"| labscore
  atoms -.->|"atom-exact twin"| labscore
  handlers -.->|"same signatories, controllers, ensure"| labscore
```

| Layer | Package or module | Responsibility |
|---|---|---|
| Daml | `petahour-labs-iface` | CIP-56 shaped interfaces: `Holding`, `Allocation`, `CashRegistry`. Interfaces live alone in a package so templates stay upgradeable |
| Daml | `petahour-core-stub` | Petahour core: signature checks, `TcpiFeed`, `TcpiRound`, `ComputePassport`, `PodAttestation` |
| Daml | `petahour-labs-mockcash` | `MockCash.Usdcx`, the PoC stand-in for the USDCx registry |
| Daml | `petahour-labs-core` | All Labs templates: math kernel, governance, membership, oracle, receipts, reserve, pool, liquidation |
| Daml | `petahour-labs-test` | Setup, generated vectors and traces, T-* tests, the S6 scenario, mutants |
| Python | `atoms.py`, `crypto/` | Exact twin of the Daml kernel and the canonical-message crypto (keccak with a pure-Python fallback, secp256k1 low-S) |
| Python | `reference/` | Pure port of `Labs.Pool.Logic`; produces the trace vectors that Daml replays (trace parity T-PAR) |
| Python | `sim/` | `CantonSim` and the executable model of every template and choice |
| Python | `ledger/` | `LedgerApi`, `JsonLedgerClient`, the Daml-LF JSON codec, template ids |
| Python | `mocks/` | Silicon Data, TCPI federation, NRAS, KYC, custodian, liquidator bot, `MockServer` |
| Python | `orchestrator/` | `World`, batcher, monitor, scenarios s01 to s17 |
| Test data | `tests/vectors/*.json` | The contract between Python and Daml: math, tcpi, attestation, eip712, trace_* |

Build and test commands are in the `Makefile` (BUILD_SPEC a.1): `make build`, `make vectors`, `make traces`, `make test-daml`, `make test-py`, `make notebook`, `make docs-check`.

## 4 Security controls by layer

| Layer | Controls (ADR section 8) |
|---|---|
| Topology and KMS | SC-01 two-of-three namespace and three KMS vendors, SC-16 sequencer faults, SC-17 package vetting, SC-18 traffic, SC-23 reassignment stall, SC-24 audit trail |
| Daml | SC-02 narrow batcher delegation, SC-03 escape lanes, SC-04 and SC-05 oracle checks, SC-06 attestation, SC-07 capacity, SC-08 eligibility, SC-10 exact maths, SC-13 vault only supplier, SC-20 duplicate batch, SC-22 reserve identity, SC-25 bounded `batchTime` |
| Mode flag (hardened) | SC-11 first-loss exit lock, SC-12 settle schedule, SC-14 expired collateral valued at 0 |
| Off-ledger | SC-15 quotas and rate limits, SC-19 stale-price monitor and desk backstop, SC-21 policy engine for the treasury |
| Data model | SC-09 per-party privacy |

## 5 Open items for the technical architecture

The production choices that depend on decisions of the project owner are listed in [README, section 4](README.md#4-open-decisions-owner-project-owner): trustee and administrator identity and their KMS vendors, whether Petahour core runs a labs-sync node, and whether GS traffic is bought directly or through a paymaster.
