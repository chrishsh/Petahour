# G0 acceptance: BUILD_SPEC section (h), item by item

Status of every item of the G0 checklist (`design/BUILD_SPEC.md`, section h), with the command
that shows it and the result that was observed. Observed on 2026-12-09 on the reference Mac
(Apple Silicon, Rosetta 2, dpm 3.7.5, JDK 25), with the shared multi-sync sandbox up (JSON API
7575 sandbox, 7864 pebblebox, 8864 sidebox; synchronizer-1 and synchronizer-2). Commands run
from the project root. "Met" means the command was run for this report and showed the result;
"partly met" and "not met" say what is missing.

**Summary:** 20 met, 2 partly met, 2 not met (of 24). The gaps are listed at the end.

## Build and environment

| # | Item | Status | Evidence (command: observed result) |
|---|---|---|---|
| 1 | `make clean all` succeeds from a fresh clone on the reference Mac (JDK 21) in under 30 minutes | **partly met** | `make clean all`: rc 0 in 520 s (8 min 40 s). `clean` removed `build/` and every build product in `LOCAL_BUILD` (it keeps only the running sandbox's `log/` and `canton-ports.json`), so the build, vectors, traces, Daml tests, pytest, notebook and docs-check all ran from scratch. Not shown: a run from a *fresh clone* (this was the working tree after `make clean`) and a run on JDK 21 (this Mac has JDK 25, which works with harmless `sun.misc.Unsafe` warnings). |
| 2 | `make env` reports every required tool; Tier A needs only Python and the four runtime dependencies | **met** | `make env` (first step of `make all`): Tier A python3 3.13.15, requests, cryptography 50.0.0 (secp256k1 signs), pandas, matplotlib all OK, "Tier A ready"; dev (pytest, nbformat, nbclient, nbconvert, ipykernel) OK; Tier B dpm 3.7.5, java, Rosetta 2 (damlc x86_64), curl, rsync, LOCAL_BUILD OK, sandbox :7575 up; optional pycryptodome OK; mmdc and plantuml absent (rendering skipped, optional). |
| 3 | `build/dars/manifest.json` lists 5 packages; `labs-core` builds with no warnings other than those documented in `docs/11_install_guide.md` | **met** | `make build`: manifest lists `petahour-core-stub`, `petahour-labs-core`, `petahour-labs-iface`, `petahour-labs-mockcash`, `petahour-labs-test`. Exactly 3 compiler warnings (`Severity: DsWarning`): iface "Defined but not used: data constructor 'Holding'" and "'AnyPreapproval'", test `template-interface-depends-on-daml-script`; all three are in the warnings table of `docs/11_install_guide.md`; `labs-core` has none. |

## Daml

| # | Item | Status | Evidence (command: observed result) |
|---|---|---|---|
| 4 | Every section (c) test exists with its id-derived name and passes: `build/daml-test-summary.json` 0 failures, `build/daml-junit.xml` present | **met** | `make test-daml`: `dpm test --all` 313 tests, 0 failures/errors (`build/daml-junit.xml`: 313 testcases, 0 failure, 0 error elements); `dpm script --all` 313 scripts, 0 failed (`build/daml-test-summary.json`). `make docs-check` X1: every one of the 182 section (c) test ids appears in `docs/07_test_plan.md`; rule 5: all 240 test ids named there exist in `daml/test` or `tests/`. |
| 5 | Every errorId of the b.4 table is raised by at least one test (grep plus the test summary) | **not met** | grep of the 68 ids of the b.4 table (bare name in quotes) over `daml/test` and `tests/`: 59 found. Never named by any test: `labs/ExceededMaxWithdraw`, `labs/FirstLossUnderflow`, `labs/InsufficientIdle`, `labs/InsufficientSupplyShares`, `labs/InsufficientTreasuryCash`, `labs/PoolMismatch`, `labs/RequestedAtSkew`, `labs/ReserveMismatch` (only in a comment of `Test/Setup.daml`), `labs/TrancheSumMismatch`. All 9 are raised in `daml/labs` (for example `Labs/Pool/Logic.daml`, `Labs/Pool/Ledger.daml`); `FirstLossUnderflow`, `ReserveMismatch` and `TrancheSumMismatch` are hard invariants that need a deliberately broken state to trigger. |
| 6 | labs-core template and choice coverage at least 90% (`--show-coverage`); every choice of `PoolLedger`, `PoolIntent`, `IntentFactory`, `BatcherDelegation`, `Issuer_ApproveMint`, `TcpiFeed_Publish`, `StandingBid` exercised | **partly met** | `build/coverage/daml-test-coverage.txt` (`dpm test --all --show-coverage`): labs-core templates 31 of 31 created (100%); explicit choices 40 of 41 exercised (97.6%; only `LoanPosition_Close` never); counting the implicit `Archive` choice of every template, as the tool does, 51 of 72 (70.8%): 20 `Archive` choices are never exercised directly (archives happen inside other choices). `PoolLedger`, `IntentFactory`, `BatcherDelegation`: every choice including `Archive`; `Issuer_ApproveMint`, `TcpiFeed_Publish`: exercised; `PoolIntent`, `StandingBid`: every choice except the implicit `Archive`. |
| 7 | T-PAR: at least 28 traces and 1,000 steps replay field for field | **met** | `make traces`: "python reference wrote 42 trace files", "Test/Traces.daml: 42 traces, 1040 steps". `dpm test`: `Test/Traces.daml` 46 tests passed (the 42 replays, the T-PAR-00 catalogue check and the T-PAR-01..03 tamper self-tests). |
| 8 | All pins hold in Daml and Python (3,091,200; 1,932.00; 12.00 / 10,108; 12,397,906; 0.20 / 0.50; 2,185 / 646 / 2,569 bps; 13.06%; the full S6 set) | **met** | Daml: the pin tests in `Test/Math`, `Test/Oracle`, `Test/Lending`, `Test/Fees`, `Test/FirstLoss`, `Test/Invariants` and `Test/S6` (full S6 set) are in the 313 passing tests. Python: `test_atoms`, `test_reference_oracle`, `test_reference_lending`, `test_reference_fees`, `test_reference_firstloss`, `test_model`, `test_world_scenarios` (S6) are in the 537 passing tests of `make test-py`. |

## Python

| # | Item | Status | Evidence (command: observed result) |
|---|---|---|---|
| 9 | `make test-py` passes; `pytest -m heavy` passes once and is recorded in `build/heavy.log`; `pytest -m live` passes with the sandbox up | **met** | `make test-py`: 537 passed, 1 skipped, 2 xfailed (strict, documented findings, see gaps), 4 deselected (heavy/slow), 145 s; it includes the live tests because the sandbox was up. `python3 -m pytest -m heavy tests`: 3 passed in 94 s, saved to `build/heavy.log` (local paths replaced by `<project root>` and `~`). `python3 -m pytest -m live tests`: 13 passed in 94 s (`test_json_api_live.py`, `test_world_live.py`, `test_world_scenarios.py`). |
| 10 | 41 of 41 mutants killed (`test_mutants.py`) | **met** | `python3 -m pytest tests/test_mutants.py ...`: all pass (41 behaviours in order, every variant killed by a listed witness). Daml side: `Test/Mutants.daml` 43 tests passed (`mut_00`..`mut_41`, `mut_x1`). |
| 11 | Simulator and reference identical on every trace (`test_sim_vs_reference.py`) | **met** | `test_sim_vs_reference.py`: enough traces (42), simulator equals reference on every trace, a tampered expectation is caught; all pass. |
| 12 | Traffic model reproduces US$30,940 and US$219,625; calibration anchors within +-10% | **met** | `test_traffic_model.py` (`test_annual_cost_reproduces_adr`, `test_calibration_anchors_within_ten_percent`, table totals, batch-bytes model) and `test_sim_traffic.py`: all pass. |

## Notebook

| # | Item | Status | Evidence (command: observed result) |
|---|---|---|---|
| 13 | Restart and Run All in Tier A: no network beyond 127.0.0.1, under 10 minutes, at least 60 checks all ok | **met** | `bash scripts/run_notebook.sh --inplace` (fresh kernel, Tier A): 29 s, 41 code cells, 0 error outputs, `SUMMARY checks=184 failed=0 all_ok=True tier=A`. Network: the same Tier A run under a loopback-only socket guard (a throw-away `sitecustomize` that refuses and logs any non-loopback connect or DNS lookup): 28 s, 13 connections, all to 127.0.0.1 (the mock HTTP server), 0 refused, same SUMMARY. |
| 14 | With the sandbox up, the Tier B cells N43, N49, N50 run and pass; live and reference fields equal | **met** | `make notebook` (tier auto = B, sandbox up) into `build/petahour_labs_canton_poc.executed.ipynb`: 1 min 48 s, 0 error outputs, `SUMMARY checks=195 failed=0 all_ok=True tier=B`. N43: 3 participants live, 25 DAR uploads (5 DARs x synchronizer x participant), parties per node, live reassignment (USDCx command on synchronizer-1 refused `INVALID_PRESCRIBED_SYNCHRONIZER_ID`, use in flight refused `UNKNOWN_CONTRACT_SYNCHRONIZERS`, counter 1, used on synchronizer-2). N49: S6 steps 1 to 5 live, 6 batches, 255 fields compared with `reference.pool` at the ledger's own batchTimes, 0 mismatches. N50: ACS per party on its own node; borrower2 sees 0 of borrower1's positions; traffic per node. Scope limits: see gaps. |
| 15 | Committed with outputs; no cell depends on hidden state (`test_notebook.py`) | **met** | `python3 -m pytest -m "slow or not slow" tests/test_notebook.py`: 9 passed, including `test_notebook_executes_in_a_fresh_kernel_tier_a` (outputs cleared, run in a new kernel), `test_committed_outputs_are_a_clean_tier_a_run`, `test_generator_matches_committed_sources`, `test_no_absolute_user_paths`. As section (e) requires, the committed outputs are from the Tier A run; the Tier B outputs are in the executed copy under `build/` (not committed). |

## Documentation

| # | Item | Status | Evidence (command: observed result) |
|---|---|---|---|
| 16 | Every g.1 file present; `make docs-check` passes, including the traceability completeness check | **met** | `make docs-check`: OK. Rules 1 to 5 PASS (13 Mermaid, 1 PlantUML, 2 draw.io files; 198 diagram references; 240 test ids), rule 6 PASS with 0 rendered (mmdc and plantuml not installed), X1 traceability PASS (182 ids), X2 design copies in sync, X3 all 31 g.1 files present. |
| 17 | The threat model maps every SC-xx to at least one threat and one test | **met** | `docs/08_threat_model.md` names 25 distinct SC ids, each in its table; the generated SC block of `docs/07_test_plan.md` (section 6) maps each SC id to tests, and docs-check rule 5 confirms every test id named there exists in code. |
| 18 | The implementation plan shows the PV37 and PV38 freeze and LSU windows, and gates G0 to G4 with owners | **met** | `docs/06_implementation_plan.md`: PV37 topology freeze and LSU 2026-12-11 to 2026-12-12; PV38 no-DevNet-deploy window 2027-02-04 to 2027-02-09; phases P0 to P3 with G0 to G4; owners table (project owner accountable for G0 to G4, E1/E2 responsible). |

## Hygiene and security

| # | Item | Status | Evidence (command: observed result) |
|---|---|---|---|
| 19 | No real keys, tokens or personal data; demo keys from the c.3 public seeds labelled "demo only"; the mock API key labelled | **met** | `grep -rIoE "[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}" .`: no e-mail address. grep for the owner's name and account names (text and binary files, including `build/`): none. Keys: `mocks/tcpi_federation.py` (`DEMO_NOTE`: "demo only: federation keys derived from the public seeds of BUILD_SPEC c.3"), `mocks/__init__.py` ("All keys are demo only"), `mocks/silicon_data.py` (the mock vendor's API key, "public, demo only"). DARs: `unzip -p` + grep for user paths and names: 0 hits in all 5. |
| 20 | No absolute user paths in code; `ROOT` from the file location; the Drive path only in documentation | **met** | `grep -rIn "/Users/\|/home/[a-z]\|CloudStorage\|GoogleDrive\|My Drive" .`: only `tests/test_reference_traces.py` (the assertion that traces contain no `/Users/`), `scripts/build_local.sh` (a warning pattern `*CloudStorage*`), a `Makefile` comment that the checkout may sit under "My Drive" (generic), and this report's own grep commands. `build/heavy.log` and the build logs have local paths replaced by `<project root>` and `~`. `test_no_absolute_user_paths` passes for the notebook and its generator. `ROOT` comes from `__file__` (`tests/conftest.py`, `orchestrator/world.py`, `ledger/json_api.py`, `reports/evm.py`) or the Makefile location. |
| 21 | The KYC mock never writes names to the ledger (spot check in `test_mocks_kyc.py`) | **met** | `test_mocks_kyc.py::test_no_pii_on_the_ledger` passes. On the live sandbox the `ScreeningResult` contracts are created from `ScreeningResult.ledger_args` (caseRef, country, investor class, flags, decision): N49 and `tests/test_world_live.py`. |
| 22 | ADR open decisions listed unchanged in `docs/README.md` with owner "project owner" | **met** | `docs/README.md` section 4 "Open decisions (owner: project owner)": the 8 decisions of ADR section 12, same subjects and recommendations, as a table with a "needed by" column. Note: the table adds a recommendation where the ADR has none (decisions 3, 5, 6, 7, 8, for example "Decide from benchmark B1 to B4"); the decisions themselves are unchanged. |

## Handover

| # | Item | Status | Evidence (command: observed result) |
|---|---|---|---|
| 23 | `README.md` quick start verified by someone other than its author: Tier A in 3 commands | **not met** | Needs a person other than the author. The three commands are in `README.md` ("Quick start, Tier A (offline, Python only) in 3 commands"); they were run for this report (see item 13), which cannot count as the independent check. |
| 24 | Known limitations stated in N52 and `docs/07_test_plan.md` (simulator is a model, no static time over JSON, `paidTrafficCost` 0, S6 at cent precision) | **met** | Notebook N52 "Known limitations" and `docs/07_test_plan.md` section 9 items 1 to 4 state all four; both also say what the live replay covers (S6 steps 1 to 5; `labs-ops` single-hosted at threshold 1). |

## Gaps and what closes them

1. **errorIds without a test (item 5).** 9 of the 68 b.4 ids are never named by a test. Close:
   add a Daml test per id in the matching `Test/*.daml` module (for example `RequestedAtSkew`
   in `Test/Batch.daml`, `PoolMismatch` and `InsufficientIdle` in `Test/Lending.daml`,
   `ExceededMaxWithdraw`, `InsufficientSupplyShares` and `InsufficientTreasuryCash` in
   `Test/FirstLoss.daml`), and for the three hard invariants (`FirstLossUnderflow`,
   `ReserveMismatch`, `TrancheSumMismatch`) a pure test that feeds `Labs.Pool.Logic` a
   deliberately inconsistent state.
2. **Coverage counting (item 6).** By the tool's own count (implicit `Archive` choices included)
   labs-core is at 70.8%; explicit choices are at 97.6%. Close: a test that exercises
   `LoanPosition_Close`, and either `Archive` tests for the 20 templates (at least `PoolIntent`
   and `StandingBid`, which the item names) or an agreed reading of the item that excludes the
   implicit `Archive` choices.
3. **Fresh clone and JDK 21 (item 1).** Run `make clean all` once from a fresh copy on JDK 21;
   this fits the independent check of item 23.
4. **Independent quick-start check (item 23).** Someone other than the author runs the three
   Tier A commands of `README.md` on a clean machine.
5. **Live replay scope (item 14, not a failing check).** The live World runs S6 steps 1 to 5 on
   wall-clock time, so it is compared with the reference at the ledger's own batchTimes, not with
   the S6 pins; `labs-ops` is single-hosted at threshold 1 on the sandbox participant (the 2-of-3
   hosting is shown by the simulator only); all live transactions are pinned to synchronizer-2
   (the GS stand-in), synchronizer-1 is used only by the reassignment demo.
6. **Two open findings kept as strict xfails (item 9).**
   `test_mocks_kyc.py::test_simulated_issue_refuses_deny_and_retail`: the simulator's
   `Compliance_Issue` checks only a status field and ignores decision, investor class and the TW
   flag (the Daml choice enforces them, see N49 refusals). `test_reference_invariants.py::
   test_everyone_can_get_out_after_first_loss_share_inflation`: first-loss share inflation can
   exceed the Numeric-0 wide-path bound (the heavy run also warns that 10 seeds reach the
   kernel bound).
7. **Diagram rendering (item 16).** `mmdc` and `plantuml` are not installed, so rule 6 rendered
   nothing; the syntax rules 1 to 3 passed.
