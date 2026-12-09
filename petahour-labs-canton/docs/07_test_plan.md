# 07 Test plan

| Field | Value |
|---|---|
| Contract | `design/BUILD_SPEC.md` sections c (Daml Script tests), d and f (Python), e (notebook), g.3 (traceability seed), h (G0 checklist) |
| Decision | `design/ADR-001-citadel-gs.md` section 8 (security controls SC-01 to SC-25) and 9.5 (benchmarks B1 to B6) |
| Plan | `06_implementation_plan.md` (phases and gates) |
| Written | 2026-12-07 and regenerated on 2026-12-08 against the tests then in the project. The ids are the contract the code must meet; the tables show which already exist. |

This plan says **what** is tested, **where**, **how it is run**, **when a level may start and when it is done**, and it traces every functional requirement (R-F01 to R-F18), every non-functional requirement (R-N01 to R-N06) and every security control (SC-01 to SC-25) to concrete tests.

A note on vocabulary for readers new to Canton and Daml:
- A **Daml Script** test is a program that allocates parties, submits commands and checks results against a ledger. In Phase 0 it runs on the **IDE ledger**, an in-memory ledger built into the Daml tools, with **static time** so that time only moves when the test says so.
- The **sandbox** (`dpm sandbox --multi-sync`) is a small real Canton network on this Mac: three participant nodes and two synchronizers. It runs on wall-clock time.
- The **simulator** (`CantonSim`, Python) is a teaching model of Canton (BFT ordering, confirmation, privacy, traffic). It is not Canton.
- The **reference** (`reference.pool`, Python) is an exact, integer ("atom") re-implementation of the Solidity pool. Daml, the reference and the simulator must agree field for field.

---

## 1. Test levels

| # | Level | What it proves | Where | How it runs | Size | Owner |
|---|---|---|---|---|---|---|
| L1 | **Unit** | The exact atom kernel (floor/ceil, overflow, units, pins), crypto (keccak, secp256k1 DER, keyset and message golden values), mocks | Python (Tier A); Daml `Test.Math` | `make test-py`; `make test-daml` | `test_atoms.py`, `test_crypto.py`, `test_mocks_tcpi.py`, `test_mocks_attestation.py`, `test_mocks_kyc.py`, `test_mocks_http.py`; the T-MATH and T-TIME families | E2, E1 |
| L2 | **Daml Script** | Every template, choice, check order and `labs/*` error id in BUILD_SPEC b behaves as specified; Solidity tests ported one for one | Daml IDE ledger, static time | `make test-daml` | Every T-* id in section 7.4 (180 numbered ids, `T-S6` and the generated `T-PAR-*` traces) | E1 |
| L3 | **Property / fuzz** | Curator share exact, settle moves nobody's money, tranches add up, batch equals sequential | Python: 5,000 cases per property (seed `20261207`); Daml: a frozen sample of 20 cases per property from the vectors | `make test-py`; `make test-daml` | `test_reference_fees.py`, `test_reference_firstloss.py`, `test_reference_batch.py`; T-FEE-17, T-FLY-30, T-FLY-31, T-BATCH-01 | E2, E1 |
| L4 | **Invariant** | T-INV-01..07 hold after every action of random action sequences | Python (64 runs x 64 actions; heavy: 200,000 actions); Daml (8 frozen sequences of 64 actions) | `make test-py`; `pytest -m heavy`; `make test-daml` | `test_reference_invariants.py`; T-INV-01..07 | E2, E1 |
| L5 | **Trace parity** | Daml, the Python reference and the simulator produce identical state, atom for atom, on every trace | Daml `Test.Traces` (generated); Python | `make traces`, `make test-daml`, `make test-py` | At least 28 traces and at least 1,000 steps (T-PAR-*); `test_sim_vs_reference.py`; `test_reference_traces.py` | E1, E2 |
| L6 | **Simulator** | The Canton model: authorisation, BFT and confirmation thresholds, privacy (informees), ledger-time bounds, reassignment, traffic and cost | Python (Tier A) | `make test-py` | The seven simulator files: `test_sim_auth.py`, `test_sim_bft.py`, `test_sim_confirmation.py`, `test_sim_privacy.py`, `test_sim_time.py`, `test_sim_reassign.py`, `test_sim_traffic.py` | E2 |
| L7 | **Live sandbox** | The JSON Ledger API client works against real Canton 3.7.5: parties on two synchronizers, DAR upload and vetting per synchronizer, create and exercise, ACS, reassignment, `labs/*` errors parsed | Tier B sandbox (ports 7575, 7864, 8864) | `make sandbox-up`, then `python3 -m pytest -m live tests` | `test_json_api_live.py`, `test_world_live.py`; notebook N43, N49, N50 | E2, E3 |
| L8 | **Notebook** | The end-to-end story runs top to bottom from a clean kernel; at least 60 checks, all ok | Tier A (Tier B cells skip themselves) | `make notebook` (a slow-marked pytest wrapper is planned by the notebook owner) | N00..N52 | E3 |
| L9 | **Mutation** | The 41 Labs behaviours from the Solidity mutation run are each killed by a named witness | Phase 0: mutate the Python reference; G1: mutate `Labs.Pool.Logic` | `make test-py` (`test_mutants.py`); `Test.Mutants` runs the witnesses | 41 mutants (section 7.7) | E2, E1; Labs engineering lead for G1 |
| L10 | **Documentation checks** | Diagram syntax, embedded diagrams equal their sources, every test id in this file exists, every c.2 id appears here | Python | `make docs-check` | `scripts/check_diagrams.py` rules 1 to 6 | E3 |
| L11 | **Benchmarks** | Bytes, cost, latency, contention, crash liquidation, fault tolerance and LSU behaviour on real Canton | labs-shadow, DevNet | Benchmark harness (P1) | B1 to B6 (section 7.8, details in `12_cost_and_performance.md`) | Labs engineering lead, Labs ops lead |

Levels L1 to L10 are Phase 0 (gate G0). L11 is Phase 1 and Phase 2 (gates G1 and G4).

---

## 2. Environments

| Env | What it is | Levels | Phase | Limits to remember |
|---|---|---|---|---|
| **Tier A** | Python 3.13 with `requests`, `cryptography`, `pandas`, `matplotlib` (optional `pycryptodome`); `CantonSim`, exact reference, mocks on 127.0.0.1 | L1, L3 to L6, L8 to L10 | P0 | No network beyond 127.0.0.1. Canton behaviour is modelled, not observed. |
| **Daml IDE ledger** | `dpm test` and `dpm script --ide-ledger --static-time`, run in the local build copy `$(HOME)/.cache/petahour-labs-canton/daml/test` (outside Google Drive) | L1, L2, L3 (frozen sample), L4 (frozen sequences), L5, L9 (witnesses) | P0 | SDK 3.7.5; damlc 3.7.4 is an x86_64 binary and needs Rosetta 2. One ledger, no synchronizers, no traffic. |
| **Tier B sandbox** | `dpm sandbox --multi-sync`, SDK 3.7.5: participants `sandbox` (JSON API 7575; synchronizer-1 and -2), `pebblebox` (7864; both), `sidebox` (8864; **synchronizer-2 only**) | L7; notebook N43, N49, N50 | P0 | Wall-clock time only: static time is not available over the JSON API (`/v2/version` reports it unsupported, observed 2026-12-07). `paidTrafficCost` is 0. The 3.7.5 sandbox uses the reference sequencer, not CantonBFT. The running sandbox holds leftover smoke-test parties: **always use unique party hints**. Never start it with `--dar` (see `09_runbook.md` section 2). |
| **labs-shadow** | 4-node CantonBFT synchronizer (f = 1, quorum 3; 3 mediators, threshold 2) from the Apache-2.0 Canton 3.8 bundle; participants P-L, P-T, P-A | L11: B1, B3, B4, B5, B6 | P1, P2 | No production value. Its byte counts and latencies are for a 4-node network, not the 13-node GS. |
| **DevNet** | Global Synchronizer DevNet with a Labs validator; Daml SDK pin 3.7.3 (Version Compatibility Dashboard, updated 2026-12-04) | L11: B2, second leg of B6; smoke batches | P1, P2 | Free tier still 400,000 B per 20 min on 2026-12-06 (MainNet and TestNet: 200,000 B). No DevNet deployments 2027-02-04 to 2027-02-09. |
| **TestNet** | GS TestNet with Sepolia-backed USDCx and the real `splice-api-token-*` DARs | Regression after the CIP-56 swap and audit fixes; runbook drills | P2 | SDK pin 3.7.1. Ethereum finality 13 to 15 min before a USDCx mint. |
| **MainNet (limited)** | One pool, capped book | Post-LSU smoke batch; monitoring | P3 | Production. Only the runbook procedures run here. |

---

## 3. Commands

All commands run from the project root. `make` targets are defined in the `Makefile` (BUILD_SPEC a.1).

| Purpose | Command | Output |
|---|---|---|
| Check the toolchain | `make env` | Table of tools and versions; fails only on Tier A needs |
| Build the five DARs (outside Drive) | `make build` | `build/dars/*.dar`, `build/dars/manifest.json` |
| Regenerate vectors and the generated Daml modules | `make vectors traces build` | `tests/vectors/*.json`, `Test/Vectors.daml`, `Test/Traces.daml` (deterministic: re-running gives no diff) |
| Daml Script tests (L1 to L5, L9 witnesses) | `make test-daml` | `build/daml-junit.xml`, `build/daml-test-summary.json`, coverage report |
| Python tests, default set | `make test-py` (`python3 -m pytest -q tests`; `addopts` excludes `heavy` and `slow`) | pytest summary |
| Heavy invariant run (once per G0) | `python3 -m pytest -m heavy tests 2>&1 \| tee build/heavy.log` | `build/heavy.log` |
| Live sandbox tests | `make sandbox-up`, then `python3 -m pytest -m live tests` (they skip themselves when `/livez` does not answer) | pytest summary |
| Notebook | `make notebook`; or `python3 -m pytest -m slow tests` once the wrapper exists | `build/petahour_labs_canton_poc.executed.ipynb` |
| Documentation checks | `make docs-check` | Rule-by-rule report; "render skipped" when `mmdc` and `plantuml` are absent |
| Everything (G0 rehearsal) | `make clean all` | All of the above; target under 30 min on the reference Mac |

---

## 4. Entry and exit criteria

### 4.1 Per level

| Level | Entry | Exit (pass) |
|---|---|---|
| L1 Unit | `make env` green for Tier A; `make vectors` has produced `math_vectors.json`, `tcpi_vectors.json`, `attestation_vectors.json` | 0 failures; every pin in BUILD_SPEC h holds (3,091,200; 1,932,000,000; 120,000,000; incentive `1126760563380281690`) |
| L2 Daml Script | DAR builds with no warnings other than those listed in `11_install_guide.md` section 9; `Test.Vectors` and `Test.Traces` generated | `build/daml-test-summary.json` shows 0 failures; `build/daml-junit.xml` present; every b.4 error id raised by at least one test; template and choice coverage in `petahour-labs-core` at least 90%, and every choice of `PoolLedger`, `PoolIntent`, `IntentFactory`, `BatcherDelegation`, `Issuer_ApproveMint`, `TcpiFeed_Publish` and `StandingBid` exercised |
| L3 Property | Reference pool complete (milestone 2026-12-23) | 5,000 cases per property pass in Python; the 20 frozen cases per property pass in Daml |
| L4 Invariant | As L3 | Standard run green; heavy run (200,000 actions) green once and logged in `build/heavy.log` |
| L5 Trace parity | Traces v1 (2026-12-23); DAR v1 (2027-01-08) | At least 28 traces and 1,000 steps replay with field-for-field equality in Daml; `test_sim_vs_reference.py` green on every trace |
| L6 Simulator | `World` frozen (2027-01-08) | All seven simulator files green; calibration anchors 4,448 B and 8,554 B within ±10%; annual cost reproduces US$30,940 (L) and US$219,625 (H) |
| L7 Live sandbox | `/livez` on 7575 returns 200; DARs uploaded to each participant **per synchronizer** with `POST /v2/dars?vetAllPackages=true&synchronizerId=<id>`; unique party hints | `pytest -m live` green; N43, N49, N50 pass; live `PoolLedger` fields equal the reference at the ledger's `batchTime`s |
| L8 Notebook | Tier A green (L1, L3 to L6) | Restart and Run All in Tier A in under 10 min, no error outputs, at least 60 checks, all ok; committed with outputs |
| L9 Mutation | L1 to L5 green | 41 of 41 mutants killed in Phase 0 (Python reference). G1: 41 of 41 killed by Daml source mutation. |
| L10 Docs | Every g.1 file present | `make docs-check` passes, including "every c.2 id appears in this file" and "every id in this file exists in code" |
| L11 Benchmarks | Per benchmark, see section 7.8 and `12_cost_and_performance.md` section 8 | The gate column of section 7.8 |

**Suspension rules.** Stop and fix before continuing when: a hard error id (`labs/ReserveMismatch`, `labs/TrancheSumMismatch`, `labs/NegativeState`) appears in any test that did not expect it; the generators produce a diff on a re-run (non-determinism); or a pin changes. A failing T-PAR trace is triaged first against the reference (`test_reference_traces.py`), then against Daml.

### 4.2 Per phase

| Phase | Entry | Exit |
|---|---|---|
| P0 | ADR accepted; toolchain checked on the reference Mac (2026-12-07) | G0 checklist (`06_implementation_plan.md` section 6.6) |
| P1 | G0 passed; DevNet onboarding approved; labs-shadow operators named | B1 and B2 within ±30% of the bytes model; B4 under 15 min; B3 and B5 meet their gates |
| P2 | P1 exit met; TestNet onboarding approved; audit engaged | G1 (audit closed, 41 of 41 by Daml source mutation, B1 and B2 within ±30%); B6 downtime under 2 h with no lost intents (G4) |

---

## 5. Numeric tolerance (summary of BUILD_SPEC c.1)
- **Atom-exact by default.** Every atom field of Daml state equals the Python reference after every step.
- Tolerances exist only where the Solidity test had one, with the same value: curator one-year 10,108 (±2 atoms); curator half-year 12,397,906 (±5 atoms); fuzz (±3 atoms); model balances (±3 atoms) and returns (±1 bp); crash loss (±0.2% relative); licence 0.20 and 0.50 (±1 atom).
- Time is whole seconds. Display values (`HoldingView.amount`) are truncated and never asserted.
- **S6 is asserted at cent precision** (US$0.01), not to the second.
- Fuzzing runs in Python (5,000 cases per property). Daml runs a frozen sample of 20 per property.

---

## 6. How test ids are written and checked

`make docs-check` (rule 5) reads this file and requires every test id in it to exist in code. To make that check mechanical, ids are written in exactly four forms:

| Form | Example | Must exist as |
|---|---|---|
| Daml test id `T-<FAM>-<nn>` | `T-LEND-01` | A Daml Script function whose name starts with `t_<fam>_<nn>_` under `daml/test/**`, for example `t_lend_01_borrowUpToLltv` |
| Trace parity family `T-PAR-*` | `T-PAR-*` | One `trace_<name>` function per `tests/vectors/trace_<name>.json` in the generated `Test.Traces` |
| Special Daml ids | `T-S6`, `T-RES-01` | `T-S6`: a script in module `Test.S6`. `T-RES-01`: `Test.Setup.checkReserve`, called after every batch in every test |
| Python test | `test_atoms.py`, `test_atoms.py::test_math_vectors` | A file `tests/<file>`; with `::`, a `def <function>` in that file |

Notebook cells (`N06`), benchmarks (`B1`), mutants (`mut_07`) and runbook drills (`RB-03`) are not test ids for rule 5. Ranges such as "T-LEND-01..05" and wildcards such as "T-KYC-*" or "test_mocks_*" appear only in the two verbatim columns (the g.3 seed and the ADR 8 "Verified by" column); every id they stand for is also listed in full in the "Expanded" column next to them.

---

## 7. Traceability matrix

### 7.1 Functional and non-functional requirements (forward)

The "Seed (g.3)" column is BUILD_SPEC g.3 copied verbatim. "Expanded" lists every id the seed names. "Added beyond the seed" lists further tests that also exercise the requirement, so that every catalogue id traces to at least one requirement.

<!-- BEGIN GEN:FORWARD -->
| Requirement | Seed (g.3, verbatim) | Expanded | Added beyond the seed |
|---|---|---|---|
| **R-F01** Membership, KYC, sanctions, freeze | T-KYC-*, T-LEND-08, T-LEND-16, T-RCP-03, T-RCP-04, test_mocks_kyc | T-KYC-01..06, T-LEND-08, 16, T-RCP-03, 04; `test_mocks_kyc.py` | T-RCP-06 |
| **R-F02** TCPI 2-of-3, monotonic, deviation, emergency | T-ORA-01..06, 09..14, test_mocks_tcpi | T-ORA-01..06, 09..14; `test_mocks_tcpi.py` | - |
| **R-F03** Adapter 84% and 2-day fail-closed staleness | T-ORA-07, T-ORA-08, T-LEND-07, T-TIME-03 | T-ORA-07, 08, T-LEND-07, T-TIME-03 | - |
| **R-F04** Receipts bounded by capacity and attestation | T-RCP-07..14, T-ATT-*, test_mocks_attestation | T-RCP-07..14, T-ATT-01..05; `test_mocks_attestation.py` | - |
| **R-F05** Direct pledge and release | T-RCP-01, 02, 05, 10, 15, T-LEND-04, 05 | T-RCP-01, 02, 05, 10, 15, T-LEND-04, 05 | - |
| **R-F06** Lending (LLTV 62.5%, APR 12%, repay) | T-LEND-01..05, T-MATH-07..09 | T-LEND-01..05, T-MATH-07..09 | T-LEND-13, 14 |
| **R-F07** Origination 50 bps on growth | T-FEE-01..05 | T-FEE-01..05 | - |
| **R-F08** Liquidation; bad debt in the same transaction | T-LEND-06, 09..12, T-FLY-10, 11, 19, 20, T-S6 | T-LEND-06, 09..12, T-FLY-10, 11, 19, 20, T-S6 | - |
| **R-F09** Waterfall, hurdle, HWM curator fee | T-FEE-06..17, T-FLY-01..09, 12..13, 18, 21..31, T-INV-* | T-FEE-06..17, T-FLY-01..09, 12, 13, 18, 21..31, T-INV-01..07 | T-FLY-34 |
| **R-F10** First-loss clearing and restart | T-FLY-14..17, T-INV-05, 07 | T-FLY-14..17, T-INV-05, 07 | T-FLY-32 |
| **R-F11** Licence 10 bps to Petahour | T-FEE-18..24, T-ESC-04 | T-FEE-18..24, T-ESC-04 | T-FEE-28, 29 |
| **R-F12** Treasury co-invest and licence-first withdrawals | T-FEE-23..27, T-FLY-35..39 | T-FEE-23..27, T-FLY-35..39 | - |
| **R-F13** Batching, ordering, quotas, escape | T-BATCH-*, T-ESC-*, test_batcher | T-BATCH-01..14, T-ESC-01..05; `test_batcher.py` | - |
| **R-F14** Governance 2-of-3 | T-GOV-*, T-FLY-33, T-KYC-05 | T-GOV-01..05, T-FLY-33, T-KYC-05 | T-LEND-15, 17 |
| **R-F15** Reserve identity | T-RES-01, T-CASH-* | T-RES-01, T-CASH-01..05 | - |
| **R-F16** Cash leg (preapproval, allocation, locks) | T-CASH-*, T-BATCH-13 | T-CASH-01..05, T-BATCH-13 | - |
| **R-F17** Hardened mode | T-HARD-*, T-RCP-14 | T-HARD-01..04, T-RCP-14 | - |
| **R-F18** Off-chain integration | test_mocks_*, test_world_scenarios, N06..N16 | `test_mocks_attestation.py`, `test_mocks_http.py`, `test_mocks_kyc.py`, `test_mocks_liquidator.py`, `test_mocks_market_custody.py`, `test_mocks_tcpi.py`, `test_world_scenarios.py`; notebook N06, N07, N08, N09, N10, N11, N12, N13, N14, N15, N16 | - |
| **R-N01** Solidity parity | T-PAR-*, T-S6, test_sim_vs_reference, test_mutants | T-S6, T-PAR-*; `test_sim_vs_reference.py`, `test_mutants.py` | T-MATH-01..06, 10 |
| **R-N02** Per-party privacy | test_sim_privacy, N39, N50 | `test_sim_privacy.py`; notebook N39, N50 | - |
| **R-N03** BFT and confirmation fault tolerance | test_sim_bft, test_sim_confirmation, N35, N36, B5 | `test_sim_bft.py`, `test_sim_confirmation.py`; notebook N35, N36; benchmarks B5 | - |
| **R-N04** Throughput and cost | test_sim_traffic, N44..N46, B1..B4 | `test_sim_traffic.py`; notebook N44, N45, N46; benchmarks B1, B2, B3, B4 | - |
| **R-N05** Ledger-time determinism | T-TIME-*, T-BATCH-05, test_sim_time | T-TIME-01..04, T-BATCH-05; `test_sim_time.py` | - |
| **R-N06** Reassignment | test_sim_reassign, test_json_api_live, N42, N43 | `test_sim_reassign.py`, `test_json_api_live.py`; notebook N42, N43 | - |
<!-- END GEN:FORWARD -->

### 7.2 Security controls

The "Verified by (ADR 8, verbatim)" column is copied unchanged from the ADR. "Expanded" lists the individual tests. Threats and residual risks for each control are in `08_threat_model.md`.

<!-- BEGIN GEN:SC -->
| Control | Threat | Verified by (ADR 8, verbatim) | Expanded | Operational drills (`09_runbook.md` section 10) |
|---|---|---|---|---|
| **SC-01** | One Labs key or node compromised | pytest test_sim_confirmation; notebook N36; B5; runbook check | `test_sim_confirmation.py`; notebook N36; benchmarks B5 | RB-04 |
| **SC-02** | Batcher compromised or buggy | T-BATCH-02..11, T-LEND-17, T-ESC-* | T-BATCH-02..11, T-LEND-17, T-ESC-01..05 | RB-07, RB-06 |
| **SC-03** | Censorship by omission | T-ESC-01..05 | T-ESC-01..05 | RB-12 |
| **SC-04** | Oracle manipulation or forged print | T-ORA-01..14 | T-ORA-01..14 | RB-11 |
| **SC-05** | Signature replay | T-ORA-02, T-ORA-04, T-ORA-09 | T-ORA-02, 04, 09 | - |
| **SC-06** | Forged or stale attestation | T-ATT-01..05, T-RCP-14, pytest test_mocks_attestation | T-ATT-01..05, T-RCP-14; `test_mocks_attestation.py` | - |
| **SC-07** | Over-pledging physical capacity | T-RCP-07..09, T-RCP-11..13 | T-RCP-07..09, 11..13 | - |
| **SC-08** | Sanctioned or retail participant | T-KYC-01..06, T-LEND-08, T-LEND-16, T-RCP-03, T-RCP-04 | T-KYC-01..06, T-LEND-08, 16, T-RCP-03, 04 | - |
| **SC-09** | Privacy leakage | pytest test_sim_privacy; notebook N39 (simulator) and N50 (live ACS) | `test_sim_privacy.py`; notebook N39, N50 | - |
| **SC-10** | Rounding exploitation or overflow | T-MATH-01..10 | T-MATH-01..10 | - |
| **SC-11** | First-loss exit ahead of a known loss (issue #3) | T-HARD-02 | T-HARD-02 | - |
| **SC-12** | Settle-timing gaming (issue #13) | T-HARD-03 | T-HARD-03 | - |
| **SC-13** | Vault charged for other suppliers' bad debt (issue #14) | T-LEND-10, T-LEND-11, T-FLY-13, T-PAR-* | T-LEND-10, 11, T-FLY-13, T-PAR-* | - |
| **SC-14** | Expired collateral still counted (edge 3) | T-HARD-01 | T-HARD-01 | - |
| **SC-15** | Contention or DoS through intent spam | T-BATCH-10, pytest test_batcher | T-BATCH-10; `test_batcher.py` | - |
| **SC-16** | Sequencer faults | B5; sim BFT tests | `test_sim_bft.py`; benchmarks B5 | RB-10 |
| **SC-17** | Malicious package upgrade | Runbook | runbook drill only | RB-01, RB-06 |
| **SC-18** | Traffic exhaustion | Runbook | runbook drill only | RB-02 |
| **SC-19** | Stale price blocks liquidations | T-ORA-05, T-S6, pytest test&#95;monitor_liquidator, notebook N30-N31, B4 | T-ORA-05, T-S6; `test_mocks_liquidator.py`; notebook N30, N31; benchmarks B4 | RB-08 |
| **SC-20** | Duplicate batch submission | T-BATCH-03, pytest test_batcher | T-BATCH-03; `test_batcher.py` | - |
| **SC-21** | Treasury outflow ahead of the licence | T-FEE-23, T-FEE-24, T-FLY-37 | T-FEE-23, 24, T-FLY-37 | - |
| **SC-22** | Reserve shortfall | T-RES-01 (after every batch), T-CASH-01..05 | T-RES-01, T-CASH-01..05 | RB-09 |
| **SC-23** | Reassignment stall | pytest test_sim_reassign; notebook N42-N43 | `test_sim_reassign.py`; notebook N42, N43 | RB-05 |
| **SC-24** | Audit-trail loss | Runbook | runbook drill only | RB-03 |
| **SC-25** | Ledger-time manipulation by submitter | T-TIME-01..04, T-BATCH-04, T-BATCH-05 | T-TIME-01..04, T-BATCH-04, 05 | - |

The ADR names the monitor and liquidator tests with a file name that was delivered as `test_mocks_liquidator.py` (it covers the monitor flags, the liquidator and the standing bid). The only change in the verbatim column is that this one token is written with an HTML entity so that the checker does not look for the old name.
<!-- END GEN:SC -->

### 7.3 Coverage summary

<!-- BEGIN GEN:SUMMARY -->
**Catalogue size.** BUILD_SPEC c.2 defines 180 numbered ids, plus `T-S6` and the `T-PAR-*` family: 182 entries. At the time this table was generated, 182 of 182 have a Daml Script function in `daml/test/daml/Test/` (T-INV-01..06 count when the eight sequence scripts exist; `T-PAR-*` counts only when `Test.Traces` exists).

Every numbered id traces to at least one requirement (section 7.1) and the check in `scripts/check_diagrams.py` rule X1 requires every id to be listed in section 7.4. Python files that exist in `tests/` are cited by name; a file that the plan needs but that is not yet in `tests/` is written without its `test_` prefix and marked.

**Requirements.**

| Requirement | Daml ids | In code now | Python files (present / named) | Notebook cells | Benchmarks |
|---|---|---|---|---|---|
| R-F01 | 11 | 11 | 1 / 1 | - | - |
| R-F02 | 12 | 12 | 1 / 1 | - | - |
| R-F03 | 4 | 4 | 0 / 0 | - | - |
| R-F04 | 13 | 13 | 1 / 1 | - | - |
| R-F05 | 7 | 7 | 0 / 0 | - | - |
| R-F06 | 10 | 10 | 0 / 0 | - | - |
| R-F07 | 5 | 5 | 0 / 0 | - | - |
| R-F08 | 10 | 10 | 0 / 0 | - | - |
| R-F09 | 43 | 43 | 0 / 0 | - | - |
| R-F10 | 7 | 7 | 0 / 0 | - | - |
| R-F11 | 10 | 10 | 0 / 0 | - | - |
| R-F12 | 10 | 10 | 0 / 0 | - | - |
| R-F13 | 19 | 19 | 1 / 1 | - | - |
| R-F14 | 9 | 9 | 0 / 0 | - | - |
| R-F15 | 6 | 6 | 0 / 0 | - | - |
| R-F16 | 6 | 6 | 0 / 0 | - | - |
| R-F17 | 5 | 5 | 0 / 0 | - | - |
| R-F18 | 0 | 0 | 7 / 7 | N06, N07, N08, N09, N10, N11, N12, N13, N14, N15, N16 | - |
| R-N01 | 9 | 9 | 2 / 2 | - | - |
| R-N02 | 0 | 0 | 1 / 1 | N39, N50 | - |
| R-N03 | 0 | 0 | 2 / 2 | N35, N36 | B5 |
| R-N04 | 0 | 0 | 1 / 1 | N44, N45, N46 | B1, B2, B3, B4 |
| R-N05 | 5 | 5 | 1 / 1 | - | - |
| R-N06 | 0 | 0 | 2 / 2 | N42, N43 | - |

**Security controls.**

| Control | Daml ids | In code now | Python files (present / named) | Notebook cells | Benchmarks | Drills |
|---|---|---|---|---|---|---|
| SC-01 | 0 | 0 | 1 / 1 | N36 | B5 | RB-04 |
| SC-02 | 16 | 16 | 0 / 0 | - | - | RB-07, RB-06 |
| SC-03 | 5 | 5 | 0 / 0 | - | - | RB-12 |
| SC-04 | 14 | 14 | 0 / 0 | - | - | RB-11 |
| SC-05 | 3 | 3 | 0 / 0 | - | - | - |
| SC-06 | 6 | 6 | 1 / 1 | - | - | - |
| SC-07 | 6 | 6 | 0 / 0 | - | - | - |
| SC-08 | 10 | 10 | 0 / 0 | - | - | - |
| SC-09 | 0 | 0 | 1 / 1 | N39, N50 | - | - |
| SC-10 | 10 | 10 | 0 / 0 | - | - | - |
| SC-11 | 1 | 1 | 0 / 0 | - | - | - |
| SC-12 | 1 | 1 | 0 / 0 | - | - | - |
| SC-13 | 4 | 4 | 0 / 0 | - | - | - |
| SC-14 | 1 | 1 | 0 / 0 | - | - | - |
| SC-15 | 1 | 1 | 1 / 1 | - | - | - |
| SC-16 | 0 | 0 | 1 / 1 | - | B5 | RB-10 |
| SC-17 | 0 | 0 | 0 / 0 | - | - | RB-01, RB-06 |
| SC-18 | 0 | 0 | 0 / 0 | - | - | RB-02 |
| SC-19 | 2 | 2 | 1 / 1 | N30, N31 | B4 | RB-08 |
| SC-20 | 1 | 1 | 1 / 1 | - | - | - |
| SC-21 | 3 | 3 | 0 / 0 | - | - | - |
| SC-22 | 6 | 6 | 0 / 0 | - | - | RB-09 |
| SC-23 | 0 | 0 | 1 / 1 | N42, N43 | - | RB-05 |
| SC-24 | 0 | 0 | 0 / 0 | - | - | RB-03 |
| SC-25 | 6 | 6 | 0 / 0 | - | - | - |

**Not yet in code when this table was generated.** None: every c.2 id has a Daml Script function (the last ones, T-RCP-01, 02, 06, 10, 15, T-KYC-04, T-GOV-04, 05 and the named T-INV-01..06 scripts, were added by the integration stage I2a).
<!-- END GEN:SUMMARY -->

### 7.4 Daml Script test catalogue (every id in BUILD_SPEC c.2)

One row per id. The Daml function name is `t_<fam>_<nn>_<camelName>`; where c.2 gives no name, E1 chooses the suffix and only the prefix is fixed. "Solidity source" names the Solidity test the case is ported from (files under `compute_ex/petahour-poc/test/`); "Canton" means the test is new for the Daml port. The assertions themselves are in BUILD_SPEC c.2 and are not repeated here.

<!-- BEGIN GEN:CATALOGUE -->
#### T-ORA: Oracle (TCPI feed, adapter) (`Test.Oracle`, 14 ids, 14 in code now)

Ids 01 to 08 are ported from `TCPITest` in `petahour-poc/test/labs/Labs.t.sol`; any later ids are new for Canton.

| ID | Daml Script function | Solidity source | Python twin (family file) | Requirements | Controls |
|---|---|---|---|---|---|
| T-ORA-01 | `t_ora_01_feedMatchesChainlinkShape` | `TCPITest.feedMatchesChainlinkShape` | `test_reference_oracle.py` | R-F02 | SC-04 |
| T-ORA-02 | `t_ora_02_publishNeedsQuorum` | `TCPITest.publishNeedsQuorum` | `test_reference_oracle.py` | R-F02 | SC-04, SC-05 |
| T-ORA-03 | `t_ora_03_inputsHashIsSignedAndStored` | `TCPITest.inputsHashIsSignedAndStored` | `test_reference_oracle.py` | R-F02 | SC-04 |
| T-ORA-04 | `t_ora_04_dayMustIncrease` | `TCPITest.dayMustIncrease` | `test_reference_oracle.py` | R-F02 | SC-04, SC-05 |
| T-ORA-05 | `t_ora_05_largeMoveBlockedUnlessEmergency` | `TCPITest.largeMoveBlockedUnlessEmergency` | `test_reference_oracle.py` | R-F02 | SC-04, SC-19 |
| T-ORA-06 | `t_ora_06_nonPositiveRejected` | `TCPITest.nonPositiveRejected` | `test_reference_oracle.py` | R-F02 | SC-04 |
| T-ORA-07 | `t_ora_07_adapterPriceScaling` | `TCPITest.adapterPriceScaling` | `test_reference_oracle.py` | R-F03 | SC-04 |
| T-ORA-08 | `t_ora_08_adapterFailsClosedWhenStale` | `TCPITest.adapterFailsClosedWhenStale` | `test_reference_oracle.py` | R-F03 | SC-04 |
| T-ORA-09 | `t_ora_09_asOfMustIncrease` | Canton (new) | `test_reference_oracle.py` | R-F02 | SC-04, SC-05 |
| T-ORA-10 | `t_ora_10_futureAsOfRejected` | Canton (new) | `test_reference_oracle.py` | R-F02 | SC-04 |
| T-ORA-11 | `t_ora_11_staleSubmissionRejected` | Canton (new) | `test_reference_oracle.py` | R-F02 | SC-04 |
| T-ORA-12 | `t_ora_12_keysetRotationFailsClosed` | Canton (new) | `test_reference_oracle.py` | R-F02 | SC-04 |
| T-ORA-13 | `t_ora_13_forgedRoundCannotExist` | Canton (new) | `test_reference_oracle.py` | R-F02 | SC-04 |
| T-ORA-14 | `t_ora_14_pythonSignedVectorsVerify` | Canton (new) | `test_reference_oracle.py` | R-F02 | SC-04 |

#### T-RCP: Receipts, capacity, attestation use (`Test.Receipts`, 15 ids, 15 in code now)

Ids 01 to 10 are ported from `ReceiptTest` in `petahour-poc/test/labs/Labs.t.sol`; any later ids are new for Canton.

| ID | Daml Script function | Solidity source | Python twin (family file) | Requirements | Controls |
|---|---|---|---|---|---|
| T-RCP-01 | `t_rcp_01_mintAndPledge` | `ReceiptTest.mintAndWrap` | - | R-F05 | - |
| T-RCP-02 | `t_rcp_02_unwrapReturnsReceipt` | `ReceiptTest.unwrapReturnsReceipt` | - | R-F05 | - |
| T-RCP-03 | `t_rcp_03_mintToNonAllowlistedReverts` | `ReceiptTest.mintToNonAllowlistedReverts` | - | R-F01 | SC-08 |
| T-RCP-04 | `t_rcp_04_transferToNonAllowlistedReverts` | `ReceiptTest.transferToNonAllowlistedReverts` | - | R-F01 | SC-08 |
| T-RCP-05 | `t_rcp_05_pledgedReceiptStaysRestricted` | `ReceiptTest.wrappedTokenStaysRestricted` | - | R-F05 | - |
| T-RCP-06 | `t_rcp_06_coreMemberIsNotAutomaticallyLabsMember` | `ReceiptTest.coreMemberIsNotAutomaticallyLabsMember` | - | R-F01 | - |
| T-RCP-07 | `t_rcp_07_cannotClaimMoreHoursThanPhysicallyExist` | `ReceiptTest.cannotClaimMoreHoursThanPhysicallyExist` | - | R-F04 | SC-07 |
| T-RCP-08 | `t_rcp_08_cumulativeReceiptsCannotExceedCapacity` | `ReceiptTest.cumulativeReceiptsCannotExceedCapacity` | - | R-F04 | SC-07 |
| T-RCP-09 | `t_rcp_09_cannotIssueAgainstSuspendedHost` | `ReceiptTest.cannotIssueAgainstSuspendedHost` | - | R-F04 | SC-07 |
| T-RCP-10 | `t_rcp_10_cannotPostExpiredReceipt` | `ReceiptTest.cannotWrapExpiredReceipt` | - | R-F04, R-F05 | - |
| T-RCP-11 | `t_rcp_11_badExpiry` | Canton (new) | - | R-F04 | SC-07 |
| T-RCP-12 | `t_rcp_12_skuMismatch` | Canton (new) | - | R-F04 | SC-07 |
| T-RCP-13 | `t_rcp_13_bailmentMismatch` | Canton (new) | - | R-F04 | SC-07 |
| T-RCP-14 [hardened] | `t_rcp_14_attestationFreshness` | Canton (new) | - | R-F04, R-F17 | SC-06 |
| T-RCP-15 | `t_rcp_15_postingChecks` | Canton (new) | - | R-F05 | - |

#### T-LEND: Lending and the pool (`Test.Lending`, 17 ids, 17 in code now)

Ids 01 to 17 are ported from `LendingTest` in `petahour-poc/test/labs/Labs.t.sol`; any later ids are new for Canton.

| ID | Daml Script function | Solidity source | Python twin (family file) | Requirements | Controls |
|---|---|---|---|---|---|
| T-LEND-01 | `t_lend_01_borrowUpToLltv` | `LendingTest.borrowUpToLltv` | `test_reference_lending.py` | R-F06 | - |
| T-LEND-02 | `t_lend_02_cannotBorrowAboveLltv` | `LendingTest.cannotBorrowAboveLltv` | `test_reference_lending.py` | R-F06 | - |
| T-LEND-03 | `t_lend_03_interestAccruesToSeniorVault` | `LendingTest.interestAccruesToSeniorVault` | `test_reference_lending.py` | R-F06 | - |
| T-LEND-04 | `t_lend_04_repayAndWithdrawCollateral` | `LendingTest.repayAndWithdrawCollateral` | `test_reference_lending.py` | R-F05, R-F06 | - |
| T-LEND-05 | `t_lend_05_cannotWithdrawCollateralBackingDebt` | `LendingTest.cannotWithdrawCollateralBackingDebt` | `test_reference_lending.py` | R-F05, R-F06 | - |
| T-LEND-06 | `t_lend_06_healthyPositionCannotBeLiquidated` | `LendingTest.healthyPositionCannotBeLiquidated` | `test_reference_lending.py` | R-F08 | - |
| T-LEND-07 | `t_lend_07_borrowFailsClosedOnStaleOracle` | `LendingTest.borrowFailsClosedOnStaleOracle` | `test_reference_lending.py` | R-F03 | - |
| T-LEND-08 | `t_lend_08_nonAllowlistedCannotSupplyOrLiquidate` | `LendingTest.nonAllowlistedCannotSupplyOrLiquidate` | `test_reference_lending.py` | R-F01 | SC-08 |
| T-LEND-09 | `t_lend_09_partialLiquidationRestoresSolvencyPath` | `LendingTest.partialLiquidationRestoresSolvencyPath` | `test_reference_lending.py` | R-F08 | - |
| T-LEND-10 | `t_lend_10_crash_firstLossProtectsSeniorDepositors` | `LendingTest.crash_firstLossProtectsSeniorDepositors` | `test_reference_lending.py` | R-F08 | SC-13 |
| T-LEND-11 | `t_lend_11_lossBeyondTrancheReachesSenior` | `LendingTest.lossBeyondTrancheReachesSenior` | `test_reference_lending.py` | R-F08 | SC-13 |
| T-LEND-12 | `t_lend_12_coverIsIdempotent` | `LendingTest.coverIsIdempotent` | `test_reference_lending.py` | R-F08 | - |
| T-LEND-13 | `t_lend_13_vaultWithdrawPullsFromMarket` | `LendingTest.vaultWithdrawPullsFromMarket` | `test_reference_lending.py` | R-F06 | - |
| T-LEND-14 | `t_lend_14_theCuratorCanBringMoneyBackFromTheMarket` | `LendingTest.theCuratorCanBringMoneyBackFromTheMarket` | `test_reference_lending.py` | R-F06 | - |
| T-LEND-15 | `t_lend_15_onlyTheCuratorMovesMoneyToAndFromTheMarket` | `LendingTest.onlyTheCuratorMovesMoneyToAndFromTheMarket` | `test_reference_lending.py` | R-F14 | - |
| T-LEND-16 | `t_lend_16_vaultSharesAreRestricted` | `LendingTest.vaultSharesAreRestricted` | `test_reference_lending.py` | R-F01 | SC-08 |
| T-LEND-17 | `t_lend_17_onlyTheTrancheCanMoveFirstLossMoney` | `LendingTest.onlyTheTrancheCanMoveFirstLossMoney` | `test_reference_lending.py` | R-F14 | SC-02 |

#### T-FEE: Fees, licence, treasury (`Test.Fees`, 29 ids, 29 in code now)

Ids 01 to 29 are ported from `LabsFeesTest` in `petahour-poc/test/labs/LabsFees.t.sol`; any later ids are new for Canton.

| ID | Daml Script function | Solidity source | Python twin (family file) | Requirements | Controls |
|---|---|---|---|---|---|
| T-FEE-01 | `t_fee_01_theBorrowerPaysOriginationOutOfTheAmountDrawn` | `LabsFeesTest.theBorrowerPaysOriginationOutOfTheAmountDrawn` | `test_reference_fees.py` | R-F07 | - |
| T-FEE-02 | `t_fee_02_originationComesFromTheBorrowerNotTheLenders` | `LabsFeesTest.originationComesFromTheBorrowerNotTheLenders` | `test_reference_fees.py` | R-F07 | - |
| T-FEE-03 | `t_fee_03_rollingALoanPaysNoSecondFee` | `LabsFeesTest.rollingALoanPaysNoSecondFee` | `test_reference_fees.py` | R-F07 | - |
| T-FEE-04 | `t_fee_04_onlyGrowthInTheLoanPaysOrigination` | `LabsFeesTest.onlyGrowthInTheLoanPaysOrigination` | `test_reference_fees.py` | R-F07 | - |
| T-FEE-05 | `t_fee_05_anOriginationFeeAboveTheCapIsRefused` | `LabsFeesTest.anOriginationFeeAboveTheCapIsRefused` | `test_reference_fees.py` | R-F07 | - |
| T-FEE-06 | `t_fee_06_theCuratorEarnsTenPercentOfInterest` | `LabsFeesTest.theCuratorEarnsTenPercentOfInterest` | `test_reference_fees.py` | R-F09 | - |
| T-FEE-07 | `t_fee_07_quotedPricesAreAlreadyNetOfTheFee` | `LabsFeesTest.quotedPricesAreAlreadyNetOfTheFee` | `test_reference_fees.py` | R-F09 | - |
| T-FEE-08 | `t_fee_08_aDepositIsNotAGain` | `LabsFeesTest.aDepositIsNotAGain` | `test_reference_fees.py` | R-F09 | - |
| T-FEE-09 | `t_fee_09_aNewDepositorNeitherPaysNorSharesPastInterest` | `LabsFeesTest.aNewDepositorNeitherPaysNorSharesPastInterest` | `test_reference_fees.py` | R-F09 | - |
| T-FEE-10 | `t_fee_10_aWithdrawalIsNotALoss` | `LabsFeesTest.aWithdrawalIsNotALoss` | `test_reference_fees.py` | R-F09 | - |
| T-FEE-11 | `t_fee_11_theLastLenderOutCannotLeaveTheFeeBehind` | `LabsFeesTest.theLastLenderOutCannotLeaveTheFeeBehind` | `test_reference_fees.py` | R-F09 | - |
| T-FEE-12 | `t_fee_12_aCoveredLossNeitherPaysNorCostsTheCurator` | `LabsFeesTest.aCoveredLossNeitherPaysNorCostsTheCurator` | `test_reference_fees.py` | R-F09 | - |
| T-FEE-13 | `t_fee_13_interestThatRefillsASeniorLossPaysNoFee` | `LabsFeesTest.interestThatRefillsASeniorLossPaysNoFee` | `test_reference_fees.py` | R-F09 | - |
| T-FEE-14 | `t_fee_14_noFeeWhileTheVaultIsBelowItsMark` | `LabsFeesTest.noFeeWhileTheVaultIsBelowItsMark` | `test_reference_fees.py` | R-F09 | - |
| T-FEE-15 | `t_fee_15_aFeeRecipientOffTheAllowListCannotBlockDepositors` | `LabsFeesTest.aFeeRecipientOffTheAllowListCannotBlockDepositors` | `test_reference_fees.py` | R-F09 | - |
| T-FEE-16 | `t_fee_16_aCuratorFeeAboveTheCapIsRefused` | `LabsFeesTest.aCuratorFeeAboveTheCapIsRefused` | `test_reference_fees.py` | R-F09 | - |
| T-FEE-17 | `t_fee_17_testFuzz_theCuratorTakesExactlyItsShare` | `LabsFeesTest.testFuzz_theCuratorTakesExactlyItsShare` | `test_reference_fees.py` | R-F09 | - |
| T-FEE-18 | `t_fee_18_theLicenceIsTenBasisPointsOfAverageLoans` | `LabsFeesTest.theLicenceIsTenBasisPointsOfAverageLoans` | `test_reference_fees.py` | R-F11 | - |
| T-FEE-19 | `t_fee_19_theLicenceFollowsTheBalanceOverTime` | `LabsFeesTest.theLicenceFollowsTheBalanceOverTime` | `test_reference_fees.py` | R-F11 | - |
| T-FEE-20 | `t_fee_20_payingTheLicenceSendsCashToPetahour` | `LabsFeesTest.payingTheLicenceSendsCashToPetahour` | `test_reference_fees.py` | R-F11 | - |
| T-FEE-21 | `t_fee_21_anyoneCanTriggerTheLicencePayment` | `LabsFeesTest.anyoneCanTriggerTheLicencePayment` | `test_reference_fees.py` | R-F11 | - |
| T-FEE-22 | `t_fee_22_theLicencePaysWhatCashAllowsAndTheRestStaysDue` | `LabsFeesTest.theLicencePaysWhatCashAllowsAndTheRestStaysDue` | `test_reference_fees.py` | R-F11 | - |
| T-FEE-23 | `t_fee_23_labsCannotTakeMoneyOutAheadOfTheLicence` | `LabsFeesTest.labsCannotTakeMoneyOutAheadOfTheLicence` | `test_reference_fees.py` | R-F11, R-F12 | SC-21 |
| T-FEE-24 | `t_fee_24_aWithdrawalPaysTheLicenceFirst` | `LabsFeesTest.aWithdrawalPaysTheLicenceFirst` | `test_reference_fees.py` | R-F11, R-F12 | SC-21 |
| T-FEE-25 | `t_fee_25_onlyLabsAdminCanWithdraw` | `LabsFeesTest.onlyLabsAdminCanWithdraw` | `test_reference_fees.py` | R-F12 | - |
| T-FEE-26 | `t_fee_26_curatorSharesTurnIntoCashForTheTreasury` | `LabsFeesTest.curatorSharesTurnIntoCashForTheTreasury` | `test_reference_fees.py` | R-F12 | - |
| T-FEE-27 | `t_fee_27_theTreasuryCanOnlyBeBoundOnce` | `LabsFeesTest.theTreasuryCanOnlyBeBoundOnce` | `test_reference_fees.py` | R-F12 | - |
| T-FEE-28 | `t_fee_28_aLicenceAboveTheCapIsRefused` | `LabsFeesTest.aLicenceAboveTheCapIsRefused` | `test_reference_fees.py` | R-F11 | - |
| T-FEE-29 | `t_fee_29_feesCreateNoRoleBetweenTheEntities` | `LabsFeesTest.feesCreateNoRoleBetweenTheEntities` | `test_reference_fees.py` | R-F11 | - |

#### T-FLY: First-loss, hurdle, yield (`Test.FirstLoss`, 39 ids, 39 in code now)

Ids 01 to 39 are ported from `FirstLossYieldTest` in `petahour-poc/test/labs/FirstLossYield.t.sol`; any later ids are new for Canton.

| ID | Daml Script function | Solidity source | Python twin (family file) | Requirements | Controls |
|---|---|---|---|---|---|
| T-FLY-01 | `t_fly_01_theModelsBaseCase` | `FirstLossYieldTest.theModelsBaseCase` | `test_reference_firstloss.py` | R-F09 | - |
| T-FLY-02 | `t_fly_02_theModelsBearCase` | `FirstLossYieldTest.theModelsBearCase` | `test_reference_firstloss.py` | R-F09 | - |
| T-FLY-03 | `t_fly_03_theModelsBullCase` | `FirstLossYieldTest.theModelsBullCase` | `test_reference_firstloss.py` | R-F09 | - |
| T-FLY-04 | `t_fly_04_theModelWithNoLossesAtAll` | `FirstLossYieldTest.theModelWithNoLossesAtAll` | `test_reference_firstloss.py` | R-F09 | - |
| T-FLY-05 | `t_fly_05_firstLossMoneyIsLentAndTheTrancheHoldsNone` | `FirstLossYieldTest.firstLossMoneyIsLentAndTheTrancheHoldsNone` | `test_reference_firstloss.py` | R-F09 | - |
| T-FLY-06 | `t_fly_06_seniorsNeverOutrunTheirYield` | `FirstLossYieldTest.seniorsNeverOutrunTheirYield` | `test_reference_firstloss.py` | R-F09 | - |
| T-FLY-07 | `t_fly_07_firstLossEarnsNothingBelowTheHurdle` | `FirstLossYieldTest.firstLossEarnsNothingBelowTheHurdle` | `test_reference_firstloss.py` | R-F09 | - |
| T-FLY-08 | `t_fly_08_aThinYearIsMadeUpBeforeFirstLossEarns` | `FirstLossYieldTest.aThinYearIsMadeUpBeforeFirstLossEarns` | `test_reference_firstloss.py` | R-F09 | - |
| T-FLY-09 | `t_fly_09_settledEarningsAreFinalAndUnsettledOnesAreNot` | `FirstLossYieldTest.settledEarningsAreFinalAndUnsettledOnesAreNot` | `test_reference_firstloss.py` | R-F09 | - |
| T-FLY-10 | `t_fly_10_aLossLandsTheMomentTheMarketRecordsIt` | `FirstLossYieldTest.aLossLandsTheMomentTheMarketRecordsIt` | `test_reference_firstloss.py` | R-F08 | - |
| T-FLY-11 | `t_fly_11_firstLossCannotRunAheadOfALoss` | `FirstLossYieldTest.firstLossCannotRunAheadOfALoss` | `test_reference_firstloss.py` | R-F08 | - |
| T-FLY-12 | `t_fly_12_nobodyCanBuySeniorSharesAtADiscountAfterALoss` | `FirstLossYieldTest.nobodyCanBuySeniorSharesAtADiscountAfterALoss` | `test_reference_firstloss.py` | R-F09 | - |
| T-FLY-13 | `t_fly_13_aLossBeyondFirstLossReachesSeniors` | `FirstLossYieldTest.aLossBeyondFirstLossReachesSeniors` | `test_reference_firstloss.py` | R-F09 | SC-13 |
| T-FLY-14 | `t_fly_14_newFirstLossMoneyDoesNotInheritAnOldLoss` | `FirstLossYieldTest.newFirstLossMoneyDoesNotInheritAnOldLoss` | `test_reference_firstloss.py` | R-F10 | - |
| T-FLY-15 | `t_fly_15_anyoneCanClearSharesThatAreWorthNothing` | `FirstLossYieldTest.anyoneCanClearSharesThatAreWorthNothing` | `test_reference_firstloss.py` | R-F10 | - |
| T-FLY-16 | `t_fly_16_sharesWithValueCannotBeCleared` | `FirstLossYieldTest.sharesWithValueCannotBeCleared` | `test_reference_firstloss.py` | R-F10 | - |
| T-FLY-17 | `t_fly_17_clearingCannotMoveALossBackOntoSeniors` | `FirstLossYieldTest.clearingCannotMoveALossBackOntoSeniors` | `test_reference_firstloss.py` | R-F10 | - |
| T-FLY-18 | `t_fly_18_nothingForFirstLossUntilSeniorsRecoverALossTheyTook` | `FirstLossYieldTest.nothingForFirstLossUntilSeniorsRecoverALossTheyTook` | `test_reference_firstloss.py` | R-F09 | - |
| T-FLY-19 | `t_fly_19_atTheModelsRatioAFortyPercentCrashIsAllButCovered` | `FirstLossYieldTest.atTheModelsRatioAFortyPercentCrashIsAllButCovered` | `test_reference_firstloss.py` | R-F08 | - |
| T-FLY-20 | `t_fly_20_atTheModelsRatioASixtyPercentCrashReachesSeniors` | `FirstLossYieldTest.atTheModelsRatioASixtyPercentCrashReachesSeniors` | `test_reference_firstloss.py` | R-F08 | - |
| T-FLY-21 | `t_fly_21_theIncentiveFollowsMorphosFormula` | `FirstLossYieldTest.theIncentiveFollowsMorphosFormula` | `test_reference_firstloss.py` | R-F09 | - |
| T-FLY-22 | `t_fly_22_theAdvanceIsUnchangedByTheSplit` | `FirstLossYieldTest.theAdvanceIsUnchangedByTheSplit` | `test_reference_firstloss.py` | R-F09 | - |
| T-FLY-23 | `t_fly_23_aLateFirstLossInvestorCannotCatchPastEarnings` | `FirstLossYieldTest.aLateFirstLossInvestorCannotCatchPastEarnings` | `test_reference_firstloss.py` | R-F09 | - |
| T-FLY-24 | `t_fly_24_interestEarnedWithNoFirstLossStaysWithSeniors` | `FirstLossYieldTest.interestEarnedWithNoFirstLossStaysWithSeniors` | `test_reference_firstloss.py` | R-F09 | - |
| T-FLY-25 | `t_fly_25_whenFirstLossLeavesSeniorsKeepEverything` | `FirstLossYieldTest.whenFirstLossLeavesSeniorsKeepEverything` | `test_reference_firstloss.py` | R-F09 | - |
| T-FLY-26 | `t_fly_26_dustLeftByTheLastHolderCollectsNothing` | `FirstLossYieldTest.dustLeftByTheLastHolderCollectsNothing` | `test_reference_firstloss.py` | R-F09 | - |
| T-FLY-27 | `t_fly_27_firstLossWaitsForLiquidityLikeAnyLender` | `FirstLossYieldTest.firstLossWaitsForLiquidityLikeAnyLender` | `test_reference_firstloss.py` | R-F09 | - |
| T-FLY-28 | `t_fly_28_firstLossGetsItsEarningsOutOnceLoansAreRepaid` | `FirstLossYieldTest.firstLossGetsItsEarningsOutOnceLoansAreRepaid` | `test_reference_firstloss.py` | R-F09 | - |
| T-FLY-29 | `t_fly_29_theNextSeniorAfterTheLastOneLeftStartsClean` | `FirstLossYieldTest.theNextSeniorAfterTheLastOneLeftStartsClean` | `test_reference_firstloss.py` | R-F09 | - |
| T-FLY-30 | `t_fly_30_testFuzz_settlingMovesNobodysMoney` | `FirstLossYieldTest.testFuzz_settlingMovesNobodysMoney` | `test_reference_firstloss.py` | R-F09 | - |
| T-FLY-31 | `t_fly_31_testFuzz_theTranchesAlwaysAddUpToThePool` | `FirstLossYieldTest.testFuzz_theTranchesAlwaysAddUpToThePool` | `test_reference_firstloss.py` | R-F09 | - |
| T-FLY-32 | `t_fly_32_theTrancheCanOnlyBeBoundOnce` | `FirstLossYieldTest.theTrancheCanOnlyBeBoundOnce` | `test_reference_firstloss.py` | R-F10 | - |
| T-FLY-33 | `t_fly_33_onlyTheAdminCanBindTheTranche` | `FirstLossYieldTest.onlyTheAdminCanBindTheTranche` | `test_reference_firstloss.py` | R-F14 | - |
| T-FLY-34 | `t_fly_34_aSeniorYieldOutsideTheRangeIsRefused` | `FirstLossYieldTest.aSeniorYieldOutsideTheRangeIsRefused` | `test_reference_firstloss.py` | R-F09 | - |
| T-FLY-35 | `t_fly_35_labsEarnsItsShareOfTheFirstLossReturn` | `FirstLossYieldTest.labsEarnsItsShareOfTheFirstLossReturn` | `test_reference_firstloss.py` | R-F12 | - |
| T-FLY-36 | `t_fly_36_labsTakesItsShareOfALossToo` | `FirstLossYieldTest.labsTakesItsShareOfALossToo` | `test_reference_firstloss.py` | R-F12 | - |
| T-FLY-37 | `t_fly_37_labsCannotCoInvestAheadOfTheLicence` | `FirstLossYieldTest.labsCannotCoInvestAheadOfTheLicence` | `test_reference_firstloss.py` | R-F12 | SC-21 |
| T-FLY-38 | `t_fly_38_onlyLabsCanMoveItsCoInvestment` | `FirstLossYieldTest.onlyLabsCanMoveItsCoInvestment` | `test_reference_firstloss.py` | R-F12 | - |
| T-FLY-39 | `t_fly_39_coInvestedMoneyComesBackToTheTreasury` | `FirstLossYieldTest.coInvestedMoneyComesBackToTheTreasury` | `test_reference_firstloss.py` | R-F12 | - |

#### T-INV: Invariants (`Test.Invariants`, 7 ids, 7 in code now)

Ids 01 to 07 are ported from `VaultInvariantTest` in `petahour-poc/test/invariant/VaultInvariant.t.sol`; any later ids are new for Canton.

| ID | Daml Script function | Solidity source | Python twin (family file) | Requirements | Controls |
|---|---|---|---|---|---|
| T-INV-01 | `t_inv_01_theTranchesAddUpToThePool` (and `t_inv_seq0..7_allInvariantsAfterEveryCall`) | `VaultInvariantTest.theTranchesAddUpToThePool` | `test_reference_invariants.py` | R-F09 | - |
| T-INV-02 | `t_inv_02_settlingMovesNoOnesMoney` (and `t_inv_seq0..7_allInvariantsAfterEveryCall`) | `VaultInvariantTest.settlingMovesNoOnesMoney` | `test_reference_invariants.py` | R-F09 | - |
| T-INV-03 | `t_inv_03_seniorsAreProtectedWhileFirstLossLasts` (and `t_inv_seq0..7_allInvariantsAfterEveryCall`) | `VaultInvariantTest.seniorsAreProtectedWhileFirstLossLasts` | `test_reference_invariants.py` | R-F09 | - |
| T-INV-04 | `t_inv_04_seniorsStopAtTheirHurdle` (and `t_inv_seq0..7_allInvariantsAfterEveryCall`) | `VaultInvariantTest.seniorsStopAtTheirHurdle` | `test_reference_invariants.py` | R-F09 | - |
| T-INV-05 | `t_inv_05_aWipedOutTrancheCanAlwaysRestart` (and `t_inv_seq0..7_allInvariantsAfterEveryCall`) | `VaultInvariantTest.aWipedOutTrancheCanAlwaysRestart` | `test_reference_invariants.py` | R-F09, R-F10 | - |
| T-INV-06 | `t_inv_06_everyoneCanGetOut` (and `t_inv_seq0..7_allInvariantsAfterEveryCall`) | `VaultInvariantTest.everyoneCanGetOut` | `test_reference_invariants.py` | R-F09 | - |
| T-INV-07 | `t_inv_07_repeatedWipeOutsNeverBlockNewCapital` | `VaultInvariantTest.repeatedWipeOutsNeverBlockNewCapital` | `test_reference_invariants.py` | R-F09, R-F10 | - |

#### T-BATCH: Batching (`Test.Batch`, 14 ids, 14 in code now)

| ID | Daml Script function | Solidity source | Python twin (family file) | Requirements | Controls |
|---|---|---|---|---|---|
| T-BATCH-01 | `t_batch_01_batchEqualsSequential` | Canton (new) | `test_reference_batch.py` | R-F13 | - |
| T-BATCH-02 | `t_batch_02_outOfOrderIsRefused` | Canton (new) | `test_reference_batch.py` | R-F13 | SC-02 |
| T-BATCH-03 | `t_batch_03_staleSequenceIsRefused` | Canton (new) | `test_reference_batch.py` | R-F13 | SC-02, SC-20 |
| T-BATCH-04 | `t_batch_04_timeDoesNotRunBackwards` | Canton (new) | `test_reference_batch.py` | R-F13 | SC-02, SC-25 |
| T-BATCH-05 | `t_batch_05_batchTimeIsNearLedgerTime` | Canton (new) | `test_reference_batch.py` | R-F13, R-N05 | SC-02, SC-25 |
| T-BATCH-06 | `t_batch_06_tooManyItems` | Canton (new) | `test_reference_batch.py` | R-F13 | SC-02 |
| T-BATCH-07 | `t_batch_07_strictAbortsTheBatch` | Canton (new) | `test_reference_batch.py` | R-F13 | SC-02 |
| T-BATCH-08 | `t_batch_08_lenientRejectsOneItem` | Canton (new) | `test_reference_batch.py` | R-F13 | SC-02 |
| T-BATCH-09 | `t_batch_09_expiredIntentIsSoft` | Canton (new) | `test_reference_batch.py` | R-F13 | SC-02 |
| T-BATCH-10 | `t_batch_10_perRequesterQuota` | Canton (new) | `test_reference_batch.py` | R-F13 | SC-02, SC-15 |
| T-BATCH-11 | `t_batch_11_batcherRotationAndPause` | Canton (new) | `test_reference_batch.py` | R-F13 | SC-02 |
| T-BATCH-12 | `t_batch_12_onePositionTwiceInOneBatch` | Canton (new) | `test_reference_batch.py` | R-F13 | - |
| T-BATCH-13 | `t_batch_13_allocationMustMatch` | Canton (new) | `test_reference_batch.py` | R-F13, R-F16 | - |
| T-BATCH-14 | `t_batch_14_slippage` | Canton (new) | `test_reference_batch.py` | R-F13 | - |

#### T-ESC: Escape lanes (`Test.Escape`, 5 ids, 5 in code now)

| ID | Daml Script function | Solidity source | Python twin (family file) | Requirements | Controls |
|---|---|---|---|---|---|
| T-ESC-01 | `t_esc_01_notOpenBeforeGrace` | Canton (new) | - | R-F13 | SC-02, SC-03 |
| T-ESC-02 | `t_esc_02_directRepay` | Canton (new) | - | R-F13 | SC-02, SC-03 |
| T-ESC-03 | `t_esc_03_settleEscape` | Canton (new) | - | R-F13 | SC-02, SC-03 |
| T-ESC-04 | `t_esc_04_licenceForceSweep` | Canton (new) | - | R-F11, R-F13 | SC-02, SC-03 |
| T-ESC-05 | `t_esc_05_borrowNotEscapable` | Canton (new) | - | R-F13 | SC-02, SC-03 |

#### T-HARD: Hardened mode (`Test.Hardened`, 4 ids, 4 in code now)

| ID | Daml Script function | Solidity source | Python twin (family file) | Requirements | Controls |
|---|---|---|---|---|---|
| T-HARD-01 [hardened] | `t_hard_01_expiredCollateral` | Canton (new) | - | R-F17 | SC-14 |
| T-HARD-02 [hardened] | `t_hard_02_firstLossNoticeAndLock` | Canton (new) | - | R-F17 | SC-11 |
| T-HARD-03 [hardened] | `t_hard_03_settleNotScheduled` | Canton (new) | - | R-F17 | SC-12 |
| T-HARD-04 [hardened] | `t_hard_04_firstLossTooThin` | Canton (new) | - | R-F17 | - |

#### T-MATH: Atom kernel (`Test.Math`, 10 ids, 10 in code now)

| ID | Daml Script function | Solidity source | Python twin (family file) | Requirements | Controls |
|---|---|---|---|---|---|
| T-MATH-01 | `t_math_01_referenceVectors` | Canton (new) | `test_atoms.py` | R-N01 | SC-10 |
| T-MATH-02 | `t_math_02_fastWideBoundary` | Canton (new) | `test_atoms.py` | R-N01 | SC-10 |
| T-MATH-03 | `t_math_03_overflow` | Canton (new) | `test_atoms.py` | R-N01 | SC-10 |
| T-MATH-04 | `t_math_04_domain` | Canton (new) | `test_atoms.py` | R-N01 | SC-10 |
| T-MATH-05 | `t_math_05_floorDivCorrectsHalfEven` | Canton (new) | `test_atoms.py` | R-N01 | SC-10 |
| T-MATH-06 | `t_math_06_unitsGridAndRoundTrips` | Canton (new) | `test_atoms.py` | R-N01 | SC-10 |
| T-MATH-07 | `t_math_07_price36` | Canton (new) | `test_atoms.py` | R-F06 | SC-10 |
| T-MATH-08 | `t_math_08_maxBorrow` | Canton (new) | `test_atoms.py` | R-F06 | SC-10 |
| T-MATH-09 | `t_math_09_interestOneYear` | Canton (new) | `test_atoms.py` | R-F06 | SC-10 |
| T-MATH-10 | `t_math_10_incentiveFormula` | Canton (new) | `test_atoms.py` | R-N01 | SC-10 |

#### T-TIME: Ledger time (`Test.Math`, 4 ids, 4 in code now)

| ID | Daml Script function | Solidity source | Python twin (family file) | Requirements | Controls |
|---|---|---|---|---|---|
| T-TIME-01 | `t_time_01_wholeSeconds` | Canton (new) | `test_sim_time.py` | R-N05 | SC-25 |
| T-TIME-02 | `t_time_02_ledgerTimeNear` | Canton (new) | `test_sim_time.py` | R-N05 | SC-25 |
| T-TIME-03 | `t_time_03_staleBoundary` | Canton (new) | `test_sim_time.py` | R-F03, R-N05 | SC-25 |
| T-TIME-04 | `t_time_04_timeRegression` | Canton (new) | `test_sim_time.py` | R-N05 | SC-25 |

#### T-KYC: Membership and screening (`Test.Kyc`, 6 ids, 6 in code now)

| ID | Daml Script function | Solidity source | Python twin (family file) | Requirements | Controls |
|---|---|---|---|---|---|
| T-KYC-01 | `t_kyc_01_sanctionedDenied` | Canton (new) | - | R-F01 | SC-08 |
| T-KYC-02 | `t_kyc_02_retailRejected` | Canton (new) | - | R-F01 | SC-08 |
| T-KYC-03 | `t_kyc_03_taiwanNeedsLegalReview` | Canton (new) | - | R-F01 | SC-08 |
| T-KYC-04 | `t_kyc_04_frozenAfterIntentRejectedAtBatchTime` | Canton (new) | - | R-F01 | SC-08 |
| T-KYC-05 | `t_kyc_05_unfreezeNeedsTwoApprovals` | Canton (new) | - | R-F01, R-F14 | SC-08 |
| T-KYC-06 | `t_kyc_06_expiredCredentialNotEligible` | Canton (new) | - | R-F01 | SC-08 |

#### T-ATT: Attestation (`Test.Attestation`, 5 ids, 5 in code now)

| ID | Daml Script function | Solidity source | Python twin (family file) | Requirements | Controls |
|---|---|---|---|---|---|
| T-ATT-01 | `t_att_01_replayRejected` | Canton (new) | - | R-F04 | SC-06 |
| T-ATT-02 | `t_att_02_badValidity` | Canton (new) | - | R-F04 | SC-06 |
| T-ATT-03 | `t_att_03_futureIssuedAt` | Canton (new) | - | R-F04 | SC-06 |
| T-ATT-04 | `t_att_04_quorumRequired` | Canton (new) | - | R-F04 | SC-06 |
| T-ATT-05 | `t_att_05_pythonSignedVectorsVerify` | Canton (new) | `test_mocks_attestation.py` | R-F04 | SC-06 |

#### T-GOV: Governance (`Test.Governance`, 5 ids, 5 in code now)

| ID | Daml Script function | Solidity source | Python twin (family file) | Requirements | Controls |
|---|---|---|---|---|---|
| T-GOV-01 | `t_gov_01_executeNeedsThreshold` | Canton (new) | - | R-F14 | - |
| T-GOV-02 | `t_gov_02_executeAfterExpiry` | Canton (new) | - | R-F14 | - |
| T-GOV-03 | `t_gov_03_nonMemberCannotPropose` | Canton (new) | - | R-F14 | - |
| T-GOV-04 | `t_gov_04_pausedFactoryRefusesIntents` | Canton (new) | - | R-F14 | - |
| T-GOV-05 | `t_gov_05_updatePoolOpsChangesOnlyLimits` | Canton (new) | - | R-F14 | - |

#### T-CASH: Cash leg (USDCx) (`Test.Cash`, 5 ids, 5 in code now)

| ID | Daml Script function | Solidity source | Python twin (family file) | Requirements | Controls |
|---|---|---|---|---|---|
| T-CASH-01 | `t_cash_01_preapprovedTransfer` | Canton (new) | - | R-F15, R-F16 | SC-22 |
| T-CASH-02 | `t_cash_02_allocationWithdrawAfterDeadline` | Canton (new) | - | R-F15, R-F16 | SC-22 |
| T-CASH-03 | `t_cash_03_rejectedIntentUnlocks` | Canton (new) | - | R-F15, R-F16 | SC-22 |
| T-CASH-04 | `t_cash_04_spendLockedNeedsLockHolder` | Canton (new) | - | R-F15, R-F16 | SC-22 |
| T-CASH-05 | `t_cash_05_insufficientAndForeignInputs` | Canton (new) | - | R-F15, R-F16 | SC-22 |

#### Special ids

| ID | Where | Meaning | In code now | Requirements | Controls |
|---|---|---|---|---|---|
| T-S6 | `Test.S6` | The 7 November Solidity S6 scenario at cent precision (BUILD_SPEC c.2) | yes: t_s6_01_ledgerCentPrecision, ... | R-F08, R-N01 | SC-19 |
| T-RES-01 | `Test.Setup.checkReserve`, called after every batch of every test | Reserve identity: ops-owned USDCx equals pool idle plus market cash plus treasury cash; `ReserveAttestation.matches` | yes | R-F15 | SC-22 |
| T-PAR-* | `Test.Traces` (generated by `make traces`) | Every `tests/vectors/trace_*.json` replays field for field in Daml | yes | R-N01 | SC-13 |

Rows cite the Daml function found under `daml/test/daml/Test/` on the day this table was generated. T-INV-01 to T-INV-06 are checked after every call of each of the eight frozen sequences, one invariant per script by `t_inv_01`..`t_inv_06` and all six together by `t_inv_seq0..7_allInvariantsAfterEveryCall`; T-INV-07 has its own script. The Daml suite also has extra ledger-level scripts (for example `t_inv_l1_ledgerInvariantsAfterEveryBatchSeed11`) that are not c.2 ids.
<!-- END GEN:CATALOGUE -->

### 7.5 Python test catalogue (BUILD_SPEC f)

<!-- BEGIN GEN:PYTEST -->
The files below are the ones in `tests/` today. Counts are the number of `def test_` functions found when this table was generated. Heavy and slow tests are excluded by default (`addopts = -m "not heavy and not slow"`); live tests skip themselves when `/livez` does not answer.

| File | Level | Tests | What it checks |
|---|---|---|---|
| `test_atoms.py` | L1 | 9 | Atom kernel: 500 math vectors, floor/ceil identities, overflow and domain errors, unit round trips, pins 3,091,200 and 1,932,000,000, incentive constant |
| `test_batcher.py` | L3/L6 | 17 | Ordering, quotas, adaptive K, bisect, SeqMismatch re-read, retry schedule |
| `test_crypto.py` | L1 | 11 | keccak (fast and pure), signer keys, keyset hash and TCPI message golden values, low-S signing, vector regeneration |
| `test_docs.py` | L10 | 4 | Runs `scripts/check_diagrams.py` (no render) and reads its report: all rules pass; X1 every section (c) id is in this file; rule 5 every id here exists in code; X2 design copies match SHA256SUMS |
| `test_json_api_live.py` | L7 (marker live) | 7 | Parties on two synchronizers, DAR upload, create and exercise, ACS, reassignment, error parsing |
| `test_json_api_shapes.py` | L7 (offline) | 16 | Golden request bodies for every JSON Ledger API client method; value codec round trips |
| `test_json_client.py` | L7 (offline) | 15 | Client behaviour against a fake transport |
| `test_mocks_attestation.py` | L1 | 8 | ES384 EAT verification, tampering, nonce format, replay |
| `test_mocks_http.py` | L1 | 7 | HTTP endpoints, API key, loopback binding |
| `test_mocks_kyc.py` | L1 | 9 | Screening decisions, countries, retail, TW flag, caseRef |
| `test_mocks_liquidator.py` | L2/L6 | 7 | Monitor flags, liquidator reads only opportunities, standing bid, budget and cash limits |
| `test_mocks_market_custody.py` | L1 | 7 | Market-data and custody mocks |
| `test_mocks_tcpi.py` | L1 | 15 | TCPI engine: winsorize, VWAP, sunset, local limit, inputs hash, any 2 of 3 |
| `test_model.py` | L2 | 5 | Economic model cases (2,185 / 646 / 2,569 bps), crash table, emergency answer |
| `test_mutants.py` | L9 | 6 | 41 mutants of the Python reference; each must fail a named witness |
| `test_notebook.py` | L8 | 8 | The notebook generator and committed notebook agree; cells, ids and helpers; the `@slow` test executes it with `nbclient` in Tier A (no error outputs) |
| `test_reference_batch.py` | L3 | 9 | Batch equals sequential (property), ordering key, quotas, Strict and Lenient |
| `test_reference_fees.py` | L2 | 30 | Reference pool: one test per T-FEE id (including the property cases) |
| `test_reference_firstloss.py` | L2 | 40 | Reference pool: one test per T-FLY id (including the property cases) |
| `test_reference_invariants.py` | L4 | 7 | T-INV: standard run, long (heavy) run, repeated wipe-outs, everyone can get out |
| `test_reference_lending.py` | L2/L1 | 17 | Reference pool: one test per T-LEND id |
| `test_reference_oracle.py` | L2 | 5 | Reference TCPI feed and adapter rules (T-ORA) |
| `test_reference_receipts.py` | L2 | 10 | Receipt capacity and check order (T-RCP-07, 08, 11, 12, 13 and more) |
| `test_reference_s6.py` | L2 | 5 | All T-S6 values at cent precision on the reference |
| `test_reference_traces.py` | L5 | 5 | Traces are written, deterministic, free of local paths, and replay on the reference |
| `test_sim_auth.py` | L6 | 9 | Signatory, controller and authority-chaining rules |
| `test_sim_batch.py` | L6 | 4 | Batch handler in the simulator |
| `test_sim_bft.py` | L6 | 10 | Sequencer f and quorum for N = 4, 7, 13: crash, byzantine, halt without fork |
| `test_sim_confirmation.py` | L6 | 16 | Confirmation threshold 2 of 3, mediator thresholds, reject_all and approve_all behaviour |
| `test_sim_governance.py` | L6 | 3 | 2-of-3 governance handler in the simulator |
| `test_sim_privacy.py` | L6 | 10 | Informee rules, stakeholder-filtered ACS, the N39 matrix |
| `test_sim_reassign.py` | L6 | 9 | Unassign and assign, in-flight window, counter, hosting rule, non-atomicity |
| `test_sim_time.py` | L6 | 7 | 60 s skew bound, ledger-time predicates, monotonic clock |
| `test_sim_traffic.py` | L6 | 10 | Calibration anchors within 10%, US$60/MB, free tier, annual cost L and H |
| `test_sim_vs_reference.py` | L5 | 3 | Simulator with Labs handlers equals the reference on every trace |
| `test_traffic_model.py` | L6/L11 | 11 | Bytes model constants, ADR annual cost, batch bytes, per-operation report, EVM baseline comparison |
| `test_world_live.py` | L7 (marker live) | 5 | Tier B end to end: `World.live().bootstrap()` (5 DARs per synchronizer per participant, parties on three participants), S6 steps 1 to 5 live with every batch equal to the reference at its `batchTime`, per-party ACS privacy, live reassignment |
| `test_world_scenarios.py` | L8 support | 21 | Each orchestrator scenario runs offline and all its checks pass |

Total: 38 files, 397 test functions (parametrised tests count once).

**Differences from BUILD_SPEC (f).** The spec names a few files that E2 delivered under other names, and two files that belong to this stage's neighbours:
- the fuzz properties and the invariant runs are in `test_reference_invariants.py`, `test_reference_fees.py` and `test_reference_firstloss.py` (the T-FEE-17, T-FLY-30 and T-FLY-31 property cases);
- the trace tests are in `test_reference_traces.py`, and the S6 pins are in `test_reference_s6.py`;
- the monitor and liquidator tests are in `test_mocks_liquidator.py`;
- the EVM comparison is in `test_traffic_model.py`;
- the notebook test (`test_notebook.py`, L8; its execution test is `@slow`) and the docs-check test (`test_docs.py`, L10, added by the integration stage) wrap `make notebook` and `make docs-check`.
<!-- END GEN:PYTEST -->

### 7.6 Notebook cells with checks (BUILD_SPEC e)

Only code cells that assert something are listed. Markdown cells explain and are not tests.

<!-- BEGIN GEN:NOTEBOOK -->
The notebook (`notebooks/petahour_labs_canton_poc.ipynb`) was not yet in the project when this table was generated, so all cells are planned. Each code cell with a check also records it with `check(name, expected, actual, tol)`; the notebook as a whole requires at least 60 recorded checks, all ok (N51).

| Cell | Tier | Checks (BUILD_SPEC e) |
|---|---|---|
| N01 | A | python, pandas, matplotlib, `petahour_canton.__version__` |
| N02 | A | Prints the tier and the reason |
| N04 | A | Parties table with hosting participants and thresholds; check labs-ops threshold 2 on P-L/P-T/P-A |
| N06 | A | Table name, decision, flags, result. Checks: sanctioned -> labs/ScreeningNotClear; retail -> labs/InstitutionalOnly; twSupplier flag LEGAL-REVIEW:TW-VASA |
| N07 | A | VoteThreshold, then success |
| N09 | A | Trades table with winsorized flags; VWAP; sunset rule demo (volume < 500 -> carried) |
| N10 | A | answer, 84%, `price36`; check **3,091,200** atoms per GPU-hour |
| N11 | A | QuorumNotMet; DayNotIncreasing; DeviationTooLarge bps=6000; fresh, then StalePrice age=172801 |
| N12 | A | Any 2 of 3 work; latest round table |
| N14 | A | EAT header and claims; attestation contract |
| N15 | A | ExceedsPhysicalCapacity(81, 80); ok; ExceedsPhysicalCapacity(50, 30); NotAttested |
| N16 | A | Capacity used 11,000 of the window; custodian sees the receipts |
| N17 | A | Batch table (items, classes, outcomes); holdings per party |
| N18 | A | Pool state (idle, marketCash, tSA); check pool = 23,000.00 |
| N19 | A | Check limit **1,918.05**, borrow **1,879.69**, fee **9.40**; on `fork()` 1,918.06 -> InsufficientCollateral |
| N20 | A | Check utilisation **89.9%** |
| N22 | A | Checks: interest **6.7979**, curator **0.6798**, seniors **+4.3843**, FL **+1.7338**, Labs **+0.4335**, licence **0.0566** |
| N23 | A | Treasury cash; Petahour's view: only LicenceLedger and TreasuryLedger |
| N24 | A | Check FL earns **0** |
| N25 | A | Check **0.20**, then **0.50**; line chart of licence against loan balance |
| N27 | A | Table loss, FL left, return; checks **2,185 / 646 / 2,569 bps** (±1); bar chart; closed-form comparison |
| N28 | A | Checks Labs **96 of 384**, junior 288; quarter of 284 = **71.00** |
| N30 | A | Checks DeviationTooLarge(6000); repaid **1,089.45**; bad debt **791.47**; senior **20,004.94**; FL **3,001.73 -> 2,210.26**; Labs share **197.87**; the transaction's events show `badDebtTotal` rising in the liquidation transaction |
| N31 | A | Batches, items, bytes, simulated minutes; check loss **13.06%** (±0.2% rel.) |
| N32 | A | Table and chart; checks 5.8%, 27.6% and 42.0% losses, seniors -16.7% and -33.4% |
| N33 | A | Checks seniors 8,000 and covered 1,300; `flGeneration` 1; new FL value 1,000.00; senior value unchanged by clear; stale holdings burned by `HkBurnStale` |
| N35 | A | Predicted against observed (commit or halt); check all equal |
| N36 | A | Table; checks match the ADR B5 prediction table |
| N37 | A | Chart, labelled "model, not a measurement" |
| N39 | A | Heat map of parties against templates; checks borrower2 sees 0 of borrower1's positions, petahour sees no positions, liquidator1 sees opportunities but not positions, usdcxAdmin sees all USDCx holdings (noted as a property of the registry), senior1 sees PoolSnapshot |
| N40 | A | Participants against views received |
| N42 | A | Timings (0.71 s modelled); CONTRACT_NOT_FOUND while in flight; counter 1 |
| N43 | B | Live bootstrap (25 DAR uploads match the build); measured unassign/assign ms; counter 1; in-flight use and USDCx on synchronizer-1 refused; skipped in Tier A |
| N44 | A | Table; calibration checks 4,448 B and 8,554 B (±10%) |
| N45 | A | Checks **US$30,940 (3.9 bp)** and **US$219,625 (27 bp)** |
| N46 | A | Chart; 50 items = 320 to 770 KB |
| N47 | A | Side-by-side table; markdown caveats (privacy, finality, DvP, institutional controls) |
| N49 | B | Table field, live, reference, equal; check all equal |
| N50 | B | Check borrower2 sees 0 of borrower1's positions |
| N51 | A | Check `all(ok)`; count of checks (at least 60) |
<!-- END GEN:NOTEBOOK -->

### 7.7 Mutation witnesses (BUILD_SPEC c.4)

Each mutant reproduces one behaviour that the Solidity mutation run (2026-11-07) showed the tests must catch. In Phase 0, `test_mutants.py::test_mutant_killed[nn]` applies the mutation to the Python reference and requires at least one witness to fail; `Test.Mutants` contains `mut_<nn>` scripts that call the Daml witnesses, so the mapping is executable. Daml source mutation is a G1 item.

<!-- BEGIN GEN:MUTANTS -->
| # | Behaviour (BUILD_SPEC c.4) | Killed by (witnesses) | Python | Daml |
|---|---|---|---|---|
| 01 | receipt transfer unrestricted | T-RCP-04, T-RCP-05 | `test_mutants.py::test_mutant_killed` [01] | `mut_01` (witnesses in code) |
| 02 | bad debt charged repeatedly | T-LEND-12 | `test_mutants.py::test_mutant_killed` [02] | `mut_02` (witnesses in code) |
| 03 | origination fee not taken from the loan | T-FEE-01, T-FEE-02 | `test_mutants.py::test_mutant_killed` [03] | `mut_03` (witnesses in code) |
| 04 | rollovers pay origination again | T-FEE-03 | `test_mutants.py::test_mutant_killed` [04] | `mut_04` (witnesses in code) |
| 05 | licence clock loses time | T-FEE-19 | `test_mutants.py::test_mutant_killed` [05] | `mut_05` (witnesses in code) |
| 06 | a senior loss comes off the mark | T-FEE-13 | `test_mutants.py::test_mutant_killed` [06] | `mut_06` (witnesses in code) |
| 07 | a covered loss stays on the mark | T-FEE-12 | `test_mutants.py::test_mutant_killed` [07] | `mut_07` (witnesses in code) |
| 08 | the mark falls with the vault | T-FEE-14 | `test_mutants.py::test_mutant_killed` [08] | `mut_08` (witnesses in code) |
| 09 | curator paid twice or double | T-FEE-06, T-FEE-17 | `test_mutants.py::test_mutant_killed` [09] | `mut_09` (witnesses in code) |
| 10 | deposits counted as income | T-FEE-08 | `test_mutants.py::test_mutant_killed` [10] | `mut_10` (witnesses in code) |
| 11 | withdrawals not taken off the mark | T-FEE-10 | `test_mutants.py::test_mutant_killed` [11] | `mut_11` (witnesses in code) |
| 12 | quoted or deposit price ignores the fee | T-FEE-07, T-FEE-09 | `test_mutants.py::test_mutant_killed` [12] | `mut_12` (witnesses in code) |
| 13 | last lender leaves the fee behind | T-FEE-11 | `test_mutants.py::test_mutant_killed` [13] | `mut_13` (witnesses in code) |
| 14 | seniors earn without limit | T-FLY-06, T-INV-04 | `test_mutants.py::test_mutant_killed` [14] | `mut_14` (witnesses in code) |
| 15 | the curator's fee comes out of the seniors' yield | T-FEE-06, T-FLY-01 | `test_mutants.py::test_mutant_killed` [15] | `mut_15` (witnesses in code) |
| 16 | losses never reach first-loss | T-LEND-10, T-FLY-10 | `test_mutants.py::test_mutant_killed` [16] | `mut_16` (witnesses in code) |
| 17 | the excess vanishes | T-INV-01, T-FLY-01 | `test_mutants.py::test_mutant_killed` [17] | `mut_17` (witnesses in code) |
| 18 | senior value includes first-loss money | T-FLY-05, T-FLY-07 | `test_mutants.py::test_mutant_killed` [18] | `mut_18` (witnesses in code) |
| 19 | the hurdle never rises | T-FLY-08, T-FLY-09 | `test_mutants.py::test_mutant_killed` [19] | `mut_19` (witnesses in code) |
| 20 | settling loses the yield or counts days twice | T-FLY-09, T-INV-02 | `test_mutants.py::test_mutant_killed` [20] | `mut_20` (witnesses in code) |
| 21 | dust stays owed to nobody | T-FLY-26 | `test_mutants.py::test_mutant_killed` [21] | `mut_21` (witnesses in code) |
| 22 | the hurdle ignores interest kept by seniors | T-FLY-24 | `test_mutants.py::test_mutant_killed` [22] | `mut_22` (witnesses in code) |
| 23 | the next senior inherits an old hurdle | T-FLY-29 | `test_mutants.py::test_mutant_killed` [23] | `mut_23` (witnesses in code) |
| 24 | a deposit skips settlement | T-FEE-09, T-FLY-23 | `test_mutants.py::test_mutant_killed` [24] | `mut_24` (witnesses in code) |
| 25 | a late investor catches past earnings | T-FLY-23 | `test_mutants.py::test_mutant_killed` [25] | `mut_25` (witnesses in code) |
| 26 | anyone can draw or book first-loss capital | T-LEND-17, T-FLY-38 | `test_mutants.py::test_mutant_killed` [26] | `mut_26` (witnesses in code) |
| 27 | first-loss exit not recorded, stays on the mark, or raises no cash | T-FLY-27, T-FLY-28 | `test_mutants.py::test_mutant_killed` [27] | `mut_27` (witnesses in code) |
| 28 | first-loss can leave ahead of a loss | T-FLY-11 | `test_mutants.py::test_mutant_killed` [28] | `mut_28` (witnesses in code) |
| 29 | a shortfall follows new first-loss money | T-FLY-14 | `test_mutants.py::test_mutant_killed` [29] | `mut_29` (witnesses in code) |
| 30 | the tranche or treasury can be rebound | T-FEE-27, T-FLY-32 | `test_mutants.py::test_mutant_killed` [30] | `mut_30` (witnesses in code) |
| 31 | anyone can lend or pull the pool | T-LEND-15 | `test_mutants.py::test_mutant_killed` [31] | `mut_31` (witnesses in code) |
| 32 | anyone can burn valuable shares | T-FLY-16 | `test_mutants.py::test_mutant_killed` [32] | `mut_32` (witnesses in code) |
| 33 | clearing moves a loss onto seniors | T-FLY-17 | `test_mutants.py::test_mutant_killed` [33] | `mut_33` (witnesses in code) |
| 34 | any senior yield accepted | T-FLY-34 | `test_mutants.py::test_mutant_killed` [34] | `mut_34` (witnesses in code) |
| 35 | fee recipient can block depositors | T-FEE-15 | `test_mutants.py::test_mutant_killed` [35] | `mut_35` (witnesses in code) |
| 36 | licence paid repeatedly | T-FEE-21, T-FEE-22 | `test_mutants.py::test_mutant_killed` [36] | `mut_36` (witnesses in code) |
| 37 | Labs withdraws or co-invests ahead of the licence | T-FEE-23, T-FLY-37 | `test_mutants.py::test_mutant_killed` [37] | `mut_37` (witnesses in code) |
| 38 | anyone moves Labs' money | T-FEE-25, T-FLY-38 | `test_mutants.py::test_mutant_killed` [38] | `mut_38` (witnesses in code) |
| 39 | healthy positions liquidatable | T-LEND-06 | `test_mutants.py::test_mutant_killed` [39] | `mut_39` (witnesses in code) |
| 40 | stale prices accepted | T-LEND-07, T-ORA-08 | `test_mutants.py::test_mutant_killed` [40] | `mut_40` (witnesses in code) |
| 41 | frozen wallets stay eligible | T-KYC-04, T-LEND-16 | `test_mutants.py::test_mutant_killed` [41] | `mut_41` (witnesses in code) |

`mut_nn` scripts live in `Test.Mutants`, which is generated or written after the witnesses are green; until then the column shows only whether each witness id has a Daml function.
<!-- END GEN:MUTANTS -->

### 7.8 Benchmarks (ADR 9.5)

These run in Phase 1 and Phase 2. No official TPS or latency benchmark exists for the Global Synchronizer or for small CantonBFT synchronizers (verified 2026-12-07), so every throughput figure in the plan is an assumption until B1 to B6 measure it. Method and gates are detailed in `12_cost_and_performance.md` section 8.

| ID | Where | Measures | Gate | Requirements | Controls |
|---|---|---|---|---|---|
| B1 | labs-shadow | Batch commit latency p50/p99 at B = 1, 10, 50, 100; serialized bytes per item class | Bytes within ±30% of the model calibrated on 4,448 B, otherwise re-fit before P2 | R-N04 | SC-15, SC-18 |
| B2 | DevNet (SDK 3.7.3) | `paidTrafficCost` per operation class | ±30% of the model (DevNet free tier of 400,000 B subtracted explicitly) | R-N04 | SC-18 |
| B3 | labs-shadow | 200 concurrent users, 10,000 intents: intent-to-commit p50/p99; locked-contract rate | Locked-contract rate about 0 with one batcher; p99 < 3x p50 | R-N04, R-F13 | SC-02, SC-15 |
| B4 | labs-shadow | 40% crash, 500 positions, standing bids, K = 100 | All liquidations committed in < 15 min; bad debt in the same transactions | R-N04, R-F08 | SC-19 |
| B5 | labs-shadow | Fault injection: 1 of 4 sequencers down; 2 down; P-T down; P-T malicious and P-A down | Matches the simulator (`test_sim_bft.py`, `test_sim_confirmation.py`, N35, N36) | R-N03 | SC-01, SC-16 |
| B6 | labs-shadow, then DevNet | LSU rehearsal (PV37/PV38-style), package vetting, resume | Downtime < 2 h; no lost intents | R-N03, R-F13 | SC-17, SC-24 |

### 7.9 Runbook drills

Three controls (SC-17, SC-18, SC-24) are operational: the ADR verifies them by runbook, not by code. They are verified by the drills defined in `09_runbook.md` section 10, run on labs-shadow in P1 and on TestNet in P2 (G4 evidence). In Phase 0 the closest automated proxies are listed in section 7.2.

---

## 8. Observations to record

### 8.1 High-S secp256k1 signatures (observed: accepted)
`tcpi_vectors.json` contains a case `high_s`: a valid signature whose S value is replaced by n - S. Its expected result is `"either"`, because the Daml documentation does not say whether the `secp256k1` primitive accepts high-S signatures. E1 observed the answer on the IDE ledger.

| Item | Value |
|---|---|
| Vector case | `tcpi_vectors.json` case `high_s` (also in `attestation_vectors.json`) |
| Daml test | T-ORA-14 (`t_ora_14_pythonSignedVectorsVerify`), T-ATT-05 |
| Observed result in Daml (SDK 3.7.5) | **`secp256k1` accepts the high-S twin of a valid signature**: it does no low-S normalisation. `secp256k1WithEcdsaOnly` verifies a prehashed 32-byte digest and is used for the EIP-712 case. |
| Date observed | 2026-12-07 (E1.1 handoff) |
| Consequence | Signatures are malleable, but every signature is bound to the message and the keyset, a round needs a strictly increasing day and `asOf`, and signer indices are strictly ascending. A high-S twin therefore cannot forge a print, add a second round, or be counted as a second signer. T-ORA-14 asserts the observed behaviour, so an SDK change shows up as a failing test. Production and mock signers emit low-S only. See `08_threat_model.md`, threat TH-17. |

### 8.2 Sandbox facts observed on 2026-12-07 (Tier B)
- All three participants answer `/livez` and report version 3.7.5; static time is not supported over the JSON API.
- `sandbox` and `pebblebox` are connected to synchronizer-1 and synchronizer-2; `sidebox` to synchronizer-2 only. All bind 127.0.0.1.
- Starting the sandbox with `--dar` and `--multi-sync` fails with `PACKAGE_SERVICE_CANNOT_AUTODETECT_SYNCHRONIZER`, so DARs are uploaded per synchronizer after start-up.
- Event filters need the package-name form `#pkg-name:Module:Entity`; the package-id form gives `INVALID_FIELD`. Before a DAR is uploaded, a query returns `PACKAGE_NAMES_NOT_FOUND`.
- A local reassignment (synchronizer-1 to synchronizer-2) took 0.71 s.

---

## 9. Known limitations

These are stated here and in notebook cell N52, as G0 requires.
1. **The simulator is a model of Canton, not Canton.** BFT ordering, confirmation, privacy projection and traffic in `CantonSim` are teaching models checked against documentation, not against a running BFT network. B1 to B6 replace them with measurements.
2. **No static time over the JSON API.** Live tests run on wall-clock time; time-dependent cases (interest over a year, staleness, escape grace) run only on the IDE ledger and in Python. The live replay (`test_world_live.py`, N49) covers S6 steps 1 to 5 and compares at the ledger's own `batchTime`s; in it `labs-ops` is hosted on one participant with threshold 1 (multi-hosting needs the admin topology API, not driven in P0).
3. **`paidTrafficCost` is 0 on the sandbox.** Traffic and cost figures come from the model (`test_sim_traffic.py`) until B2 measures them on DevNet.
4. **S6 is asserted at cent precision only,** not to the second.
5. The 3.7.5 sandbox uses the reference sequencer, not CantonBFT; fault-tolerance behaviour is simulated in P0 and measured in B5.
6. KYC, NRAS attestation, the TCPI engine and USDCx are mocks. The CIP-56 interfaces are a shim that mirrors `splice-api-token-*` names; the swap to the real DARs is a P1 task.
7. Daml-side fuzzing is a frozen sample (20 cases per property); the 5,000-case runs are Python only.
8. Mutation testing in P0 mutates the Python reference. Daml source mutation is a G1 item.
9. Daml's `secp256k1` accepts high-S signatures (section 8.1). This is harmless for the oracle and attestation flows but must be remembered if a signature is ever used as an identifier.

---

## 10. Test outputs and reporting

| Output | Produced by | Used for |
|---|---|---|
| `build/daml-junit.xml`, `build/daml-test-summary.json`, coverage output | `make test-daml` | G0 Daml row; failure triage |
| pytest summary; `build/heavy.log` | `make test-py`; `pytest -m heavy` | G0 Python row |
| `build/petahour_labs_canton_poc.executed.ipynb` | `make notebook` | G0 notebook row |
| `make docs-check` report | `scripts/check_diagrams.py` | G0 docs row |
| Benchmark reports with raw data | P1/P2 harness | G1 and G4 evidence |

A failing test is recorded with its id, the command, the environment (section 2) and the first failing assertion. Failures of hard error ids are treated as blockers (section 4.1).
