# 06 Implementation plan

| Field | Value |
|---|---|
| Decision | ADR-001 "Citadel-GS" (`design/ADR-001-citadel-gs.md`), sections 7 to 12 |
| Contract | `design/BUILD_SPEC.md`, sections g.1 to g.3 and the G0 checklist in section h |
| Plan start | Monday 2026-12-07 |
| Accountable for every gate | Project owner (role) |
| Diagram | [`diagrams/gantt.mmd`](diagrams/gantt.mmd), embedded verbatim in section 5 |
| Status | Phase 0 in progress. Every date after 2027-01-15 is a plan, not a commitment. |

This plan turns the ADR decision into dated phases, gates and deliverables. It also lists the network calendar that constrains the dates: the Canton Global Synchronizer (GS) is upgraded through **Logical Synchronizer Upgrades (LSUs)**, and each LSU is preceded by a **topology freeze**, during which party allocation, DAR uploads and node onboarding fail. The plan keeps every topology action out of those windows.

---

## 1. Summary

| Phase | Dates | Where | Exit |
|---|---|---|---|
| **P0 PoC** | 2026-12-07 to 2027-01-15 | Local only: Daml IDE ledger, Python simulator, `dpm sandbox --multi-sync` | **G0** on 2027-01-15 (BUILD_SPEC h) |
| **P1 DevNet + labs-shadow** | 2027-01-18 to 2027-03-12 | DevNet validator; labs-shadow, a 4-node CantonBFT synchronizer from the Apache-2.0 Canton 3.8 bundle | B1 and B2 within ±30% of the bytes model; B4 under 15 min |
| **P2 TestNet** | 2027-03-15 to 2027-06-30 | TestNet with Sepolia-backed USDCx | **G1** (audit and mutation bar, earliest 2027-04), **G2** (legal, earliest 2027-04), **G4** (ops readiness, earliest 2027-06) |
| **P3 Limited MainNet** | H2 2027 | GS MainNet: one pool, capped book, allow-listed members, preapproved payouts only | Post-launch review |
| **P4 labs-sync** | Gated by **G3**, not before Q3 2027 | A dedicated 7-sequencer synchronizer | G3: the USDCx admin is hosted natively on labs-sync **and** one volume, privacy, price or SLA trigger fires |

Two rules drive the shape of the plan:
1. **The cash leg forces the GS.** USDCx lives on the GS, and a Canton transaction runs on one synchronizer only. Every phase that touches real cash therefore runs on the GS (DevNet, TestNet, MainNet). The dedicated synchronizer `labs-shadow` carries no production value; it exists for benchmarks, fault drills and LSU rehearsals (ADR 3, 7.1).
2. **Measure before claiming.** No official TPS or latency benchmark exists for the GS or for small CantonBFT synchronizers (verified 2026-12-07; see `12_cost_and_performance.md`). P1 exists mainly to replace the assumptions in the cost and latency model with measurements.

---

## 2. Roles

Owners are roles. The project owner fills them before the phase that needs them (open decision 5 in ADR 12 covers the trustee and administrator).

| Role | Responsibility in this plan | Gates |
|---|---|---|
| **Project owner** | Decision owner. Accepts or rejects each gate and closes the ADR 12 open decisions. | Accountable for G0 to G4 |
| **E1, Daml engineer** | `daml/**`, vector and trace generators (BUILD_SPEC header table) | Responsible for the Daml part of G0; Daml mutation tooling for G1 |
| **E2, Python engineer** | `offchain/petahour_canton/**`, `tests/test_*.py` | Responsible for the Python part of G0 |
| **E3, notebook and docs engineer** | `notebooks/*`, `docs/**`, `Makefile`, `scripts/*.sh`, `scripts/check_diagrams.py`, `README.md` | Responsible for the notebook and documentation part of G0 |
| **Labs engineering lead** | Owns the code base from P1: audit remediation, mutation bar, benchmark harness | Responsible for G1 |
| **Labs ops lead** | Runs participant P-L, the batcher, the monitor and the on-call rota; tracks the LSU calendar weekly | Responsible for G3 evidence and G4 |
| **Trustee operator (P-T)** | Runs the second Labs participant (HSM via the Canton KMS Driver) and the standby batcher | Co-responsible for G4 |
| **Fund administrator operator (P-A)** | Runs the third Labs participant (GCP KMS) and co-hosts `labs-compliance` | Co-responsible for G4 |
| **Labs compliance officer** | Operates `labs-kyc-officer`: screening, credentials, freeze list | Evidence for G2 (KYC process) |
| **Labs legal counsel (external)** | Entity jurisdiction, Taiwan VASA opinion, UCC Art. 7 bailment template | Responsible for G2 |
| **External Daml auditor** | Independent review of `petahour-labs-core` and the cash adapter | Evidence for G1 |
| **Petahour core liaison** | Sister entity's TCPI federation and passport registry; never holds a Labs role (separation) | Supplies oracle keys and feeds; no gate ownership |

External dependencies that are not Labs roles: the **USDCx registry operator** (needed for G3), the **custodian** (bailment records, reserve attestation), and the **sponsoring Super Validator** for network onboarding.

---

## 3. Phase table

| Phase | Scope | Main deliverables | Entry criteria | Exit criteria |
|---|---|---|---|---|
| **P0** 2026-12-07 to 2027-01-15 | BUILD_SPEC in full. Local only. | 5 DARs plus `manifest.json`; the full Daml Script catalogue (section c); the Python package (reference, simulator, mocks, JSON client, orchestrator); the executed notebook; docs 01 to 12 and their diagrams; `make all` | ADR accepted (2026-12-07); toolchain checked on the reference Mac (2026-12-07) | Every G0 box ticked (section 6.6) |
| **P1** 2027-01-18 to 2027-03-12 | DevNet validator (Splice 0.11 reaches MainNet 2027-01-18); labs-shadow; benchmarks B1 to B5; Daml mutation tooling; the swap from the CIP-56-shaped shim to the real `splice-api-token-*` DARs (ADR 3.1 item 4) | Benchmark reports B1 to B5 with raw data; a re-fitted bytes model if B1 is outside ±30%; a Daml source-mutation script; the DevNet smoke batch; a B6 rehearsal report against PV38 on labs-shadow | G0 passed; DevNet onboarding approved (sponsor and IP allow-list); trustee and administrator identities known for labs-shadow (or stand-in operators) | B1 and B2 within ±30%; B4 under 15 min; B3 locked-contract rate about 0 and p99 < 3x p50; B5 matches the simulator's predictions |
| **P2** 2027-03-15 to 2027-06-30 | TestNet with Sepolia USDCx (xReserve `0x008888878f94C0d87defdf0B07f46B93C1934442`, USDC `0x1c7D4B196Cb0C7B01d743Fbc6116a902379C7238`); external audit; legal; ops readiness (KMS, 3 operators, monitoring, on-call); B6 | Closed audit report; mutation report (41 of 41 killed by Daml source mutation); legal opinions; 3 participants on 3 KMS vendors; runbook drills (B5, B6); monitoring and paging | P1 exit met; TestNet onboarding approved; audit firm engaged | G1, G2 and G4 passed |
| **P3** H2 2027 | Limited MainNet: one pool, a capped book (cap set by the project owner), allow-listed members, preapproved payouts only | MainNet participants; `labs-ops` re-hosted to threshold 2 (bootstrap in ADR 7.3); traffic pre-funded; the first live pool | G1, G2 and G4 passed; ADR 12 decisions 1, 2, 3, 5, 6, 7 and 8 closed; MainNet onboarding approved (includes Tokenomics Committee approval) | Post-launch review accepted by the project owner |
| **P4** not before Q3 2027 | Dedicated synchronizer `labs-sync`: N = 7, f = 2, quorum 5; mediators 5, threshold 3; registered as a CIP-0132 RegisteredSynchronizer with a paymaster | labs-sync live; pools moved only where rule R1 allows (no pool's value split across synchronizers) | G3 passed | Defined at G3 |

Notes on the phase dates:
- P1 starts on the Monday after G0 and on the day Splice 0.11 reaches MainNet. The DevNet deploy work is front-loaded so that it finishes before the PV38 no-deploy window (2027-02-04 to 2027-02-09).
- **B6 runs twice.** A rehearsal on labs-shadow against the PV38-style upgrade in P1 (BUILD_SPEC g.2: "B6 is rehearsed against the PV38 change on labs-shadow"), then the gate run in P2 (labs-shadow, then DevNet), as g.2 places B6 in P2.
- P3 and P4 carry placeholder end dates (2027-12-31) because the spec gives only "H2 2027" and "not before Q3 2027".

---

## 4. Calendar constraints (network events, with sources)

| Date (UTC) | Event | Source and as-of | Plan impact |
|---|---|---|---|
| Mon 2026-12-07 | GS scheduled upgrade to Splice 0.10.5 (Canton 3.7.6, urgent security patch including the contract-key fix); minimum validator version becomes 0.10.5 | SV calendar, read 2026-12-06; most MainNet nodes were already upgraded on 2026-12-04 | None for P0 (no MainNet footprint). Track it. |
| Fri 2026-12-11 14:00 to Sat 2026-12-12 | **PV37 topology freeze, then LSU** (adopts protocol version 37; multi-synchronizer no longer needs the `EnableMultiSynchronizer` flag). Blockdaemon shows the freeze ending 2026-12-12 14:00 UTC. | SV calendar (09:00 US Eastern = 14:00 UTC), verified 2026-12-06 | P0 is local and unaffected. **No topology changes, party hosting or DAR vetting on DevNet or TestNet.** Re-check DevNet versions after the LSU. |
| Thu 2026-12-17 | Planned public disclosure of the vulnerability fixed in Splice 0.10.5 | Forum notice, read 2026-12-06 | Read the advisory; note any impact on the local SDK 3.7.5 sandbox in `09_runbook.md`. |
| Thu 2026-12-24 to Fri 2027-01-01 | **Holiday buffer** | BUILD_SPEC g.2 | Slack only; no interface milestone falls inside it (section 6.4). |
| Wed 2027-01-13 / Fri 2027-01-15 | Code freeze / **G0 review** | BUILD_SPEC g.2 | |
| Mon 2027-01-18 | Splice 0.11 on MainNet | SV calendar, "Confirmed" as of 2026-12-06 | P1 starts. Re-run the DevNet smoke tests; check the CIP-56 DAR versions. |
| Thu 2027-02-04 to Tue 2027-02-09 | **No DevNet deployments** (Labs rule around PV38) | BUILD_SPEC g.2 | DevNet DARs must be in place by 2027-02-03. |
| Fri 2027-02-05 14:00 to Sat 2027-02-06 | **PV38 topology freeze, then LSU** (Splice 0.11 required) | SV calendar, verified 2026-12-06 (medium confidence: a forward schedule) | Drain intents and stop any batcher 2 h before the freeze; no topology changes; after the LSU run the post-checks in `09_runbook.md` section 8. |

**Caveats.**
- These are scheduled events, not completed ones. Earlier LSUs were cancelled and rescheduled (for example the September 2026 MainNet LSU). The Labs ops lead re-reads the SV calendar (`sv-cal.canton.foundation`) every Monday and updates this table.
- Canton 3.8.0 (2026-12-02) removes the reference and database sequencers. The SDK 3.7.5 sandbox still uses the reference sequencer, so an SDK 3.8 release may change sandbox defaults. **P0 pins SDK 3.7.5** and does not upgrade before G0.
- Transactions prepared for external signing before an LSU must be re-prepared and re-signed after it (relevant to `labs-treasury` from P2).

---

## 5. Gantt chart

The chart below is the verbatim content of [`diagrams/gantt.mmd`](diagrams/gantt.mmd). Gate milestones are plotted at their **earliest** dates (month-end where the ADR gives only a month). Red (`crit`) bars are the freeze and no-deploy windows plus the gates.

```mermaid
%% Petahour Labs on Canton - implementation plan, phases P0 to P4, gates G0 to G4, LSU windows (dated from 2026-12-07).
%% Embedded verbatim in docs/06_implementation_plan.md; make docs-check requires the two to be identical.
%% Durations are calendar days ("5d" from a Monday ends on the Friday). Gate bars are the EARLIEST dates, not commitments.
%% Task titles avoid colons, hashes and semicolons because the Mermaid gantt grammar reserves them.
gantt
    title Petahour Labs on Canton - phases, gates and LSU windows (from 2026-12-07)
    dateFormat YYYY-MM-DD
    axisFormat %Y-%m

    section Calendar constraints
    GS upgrade to Splice 0.10.5 (min validator version) :milestone, c0, 2026-12-07, 0d
    PV37 freeze from 1400 UTC, LSU on 12-12             :crit, c1, 2026-12-11, 2d
    Holiday buffer (slack, not a stop)                  :c2, 2026-12-24, 9d
    Splice 0.11 on MainNet                              :milestone, c3, 2027-01-18, 0d
    No DevNet deployments (PV38 window)                 :crit, c4, 2027-02-04, 6d
    PV38 freeze from 1400 UTC, LSU on 02-06             :crit, c5, 2027-02-05, 2d

    section P0 PoC (local only)
    E2 atoms, crypto and vectors                        :p0a, 2026-12-07, 5d
    E3 Makefile, scripts and skeletons                  :p0b, 2026-12-07, 5d
    E1 DAR v0 (b.1 to b.8 plus governance)              :p0c, 2026-12-07, 12d
    E2 reference pool, traces v1, World stub            :p0d, 2026-12-11, 13d
    E3 notebook and docs                                :p0e, 2026-12-11, 34d
    E1 DAR v1 (all of section b)                        :p0f, 2026-12-19, 21d
    E2 simulator, handlers, World frozen                :p0g, 2026-12-24, 16d
    Integration, trace parity, notebook run             :p0h, 2027-01-08, 6d
    Interface vectors and skeletons                     :milestone, m1, 2026-12-11, 0d
    DAR v0 and manifest                                 :milestone, m2, 2026-12-18, 0d
    Reference pool complete                             :milestone, m3, 2026-12-23, 0d
    DAR v1 and World frozen                             :milestone, m4, 2027-01-08, 0d
    Code freeze                                         :milestone, m5, 2027-01-13, 0d

    section P1 DevNet and labs-shadow
    DevNet validator and Labs DARs                      :p1a, 2027-01-18, 17d
    labs-shadow 4-node CantonBFT (3.8 bundle)           :p1b, 2027-01-18, 19d
    Daml source-mutation tooling                        :p1c, 2027-01-25, 40d
    B6 rehearsal against PV38 on labs-shadow            :p1d, 2027-02-01, 12d
    B1 and B3 on labs-shadow                            :p1e, 2027-02-08, 19d
    B2 on DevNet                                        :p1f, 2027-02-10, 17d
    B4 and B5 on labs-shadow                            :p1g, 2027-02-22, 17d
    P1 exit (B1 and B2 within 30 pct, B4 under 15 min)  :milestone, m6, 2027-03-12, 0d

    section P2 TestNet
    TestNet with Sepolia USDCx                          :p2a, 2027-03-15, 33d
    External Daml audit                                 :p2b, 2027-03-15, 47d
    Legal (entity, Taiwan VASA, bailment template)      :p2c, 2027-03-15, 47d
    Ops readiness (3 validators, 3 KMS, on-call)        :p2d, 2027-03-15, 108d
    B6 LSU drill (gate run)                             :p2e, 2027-05-03, 26d

    section P3 Limited MainNet
    One pool, capped book, preapproved payouts only     :p3a, 2027-07-01, 184d
    Post-launch review (placeholder date)               :milestone, m7, 2027-12-31, 0d

    section P4 labs-sync (gated)
    labs-sync with 7 sequencers (only if G3 passes)     :p4a, 2027-07-01, 184d

    section Gates (earliest)
    G0 PoC acceptance                                   :crit, milestone, g0, 2027-01-15, 0d
    G1 audit, mutation bar, B1 and B2                   :crit, milestone, g1, 2027-04-30, 0d
    G2 legal                                            :crit, milestone, g2, 2027-04-30, 0d
    G4 ops readiness                                    :crit, milestone, g4, 2027-06-30, 0d
    G3 labs-sync trigger (not before Q3 2027)           :crit, milestone, g3, 2027-07-01, 0d
```

---

## 6. Phase 0 in detail (2026-12-07 to 2027-01-15)

### 6.1 Scope and rules
- Everything in BUILD_SPEC sections a to h. All work is local: the Daml IDE ledger (`dpm test`, `dpm script --ide-ledger --static-time`), the Python simulator `CantonSim`, and the already-running `dpm sandbox --multi-sync` (participants on JSON API ports 7575, 7864 and 8864; `synchronizer-1` and `synchronizer-2`).
- No DevNet, TestNet or MainNet actions at all in P0, which also keeps P0 clear of the PV37 freeze.
- Daml is built **outside Google Drive** (`$(HOME)/.cache/petahour-labs-canton/daml`), because Drive's file provider breaks `.daml/` caches (`11_install_guide.md`).

### 6.2 Interface milestones (BUILD_SPEC g.2; the only synchronisation points between engineers)

| Date | Producer | Deliverable | Consumed by |
|---|---|---|---|
| Fri 2026-12-11 | E2 | `atoms.py`, `crypto/*`, `math_vectors.json`, `tcpi_vectors.json`, `attestation_vectors.json` | E1 (`Test.Vectors`, `Test.Math`, `Test.Oracle`) |
| Fri 2026-12-11 | E3 | Makefile, scripts, empty notebook skeleton with section headers, docs skeleton | E1, E2 (build and test targets) |
| Fri 2026-12-18 | E1 | DAR v0 (b.1 to b.8 plus governance); `manifest.json` | E2 (template ids, Tier B), E3 (notebook N04 to N16) |
| Wed 2026-12-23 | E2 | `reference.pool` complete; traces v1; `World` API stub (d.6 signatures, offline) | E1 (`Test.Traces`), E3 (notebook cells) |
| Fri 2027-01-08 | E1 | DAR v1 (all of section b); every T-* except T-PAR green | E2 (live tests), E3 (Tier B cells) |
| Fri 2027-01-08 | E2 | Simulator and handlers complete; `World` frozen | E3 (notebook execution) |
| Wed 2027-01-13 | All | Code freeze; T-PAR green; notebook executed | G0 |
| Fri 2027-01-15 | All | **G0 review** | Project owner |

### 6.3 Workstreams and deliverables

| Engineer | Weeks 1 to 2 (to 2026-12-18) | Weeks 3 to 4 (to 2027-01-01, includes the buffer) | Week 5 (to 2027-01-08) | Week 6 (to 2027-01-15) |
|---|---|---|---|---|
| E1 Daml | iface, core-stub, mockcash; `Labs.Math`, `Labs.Units`, `Labs.Time`; governance, membership, oracle, receipts; T-MATH, T-ORA, T-RCP, T-KYC, T-ATT, T-GOV | `Labs.Pool.*`, treasury, reserve, liquidation; T-LEND, T-FEE, T-FLY, T-INV, T-BATCH, T-ESC, T-HARD, T-CASH | DAR v1; T-S6; T-RES-01 after every batch | T-PAR traces; `Test.Mutants`; coverage of at least 90% |
| E2 Python | atoms, crypto, vectors; `reference/pool.py` started | Reference pool complete; traces v1; `World` stub; mocks | Simulator (`sim/*`) and handlers; batcher; monitor; `World` frozen | `test_sim_vs_reference.py`; `pytest -m heavy` log; `pytest -m live` |
| E3 notebook and docs | Makefile, scripts, notebook and docs skeletons | Docs 01 to 12 and diagrams; notebook sections 0 to 9 against the stub | Notebook sections 10 to 13; Tier B cells | `make all` on a fresh clone; `make docs-check`; README quick start verified by a second person |

### 6.4 Holiday buffer
2026-12-24 to 2027-01-01 is slack. No interface milestone falls inside it: the 2026-12-23 milestone lands the day before, and the next one is 2027-01-08. If a milestone slips, it consumes the buffer first. If it would push the 2027-01-13 code freeze, the project owner decides between cutting scope (Tier B cells first, since Tier A alone satisfies the notebook rule) and moving G0.

### 6.5 Change control
BUILD_SPEC is the frozen interface contract: package, module, template, choice and field names, error ids and JSON shapes. **A name change needs an edit to BUILD_SPEC first.** Deviations forced by Daml 3.7.5 or the installed tools keep public names stable and are recorded in each stage's handoff note and in `07_test_plan.md`.

### 6.6 Exit: G0 checklist (BUILD_SPEC h), with evidence

| Area | Condition | Evidence file or command |
|---|---|---|
| Build | `make clean all` on the reference Mac in under 30 min; `make env` reports every required tool; 5 packages in `build/dars/manifest.json`; no unexpected warnings | build log; `build/dars/manifest.json`; `11_install_guide.md` section 9 lists the expected warnings |
| Daml | Every section (c) test exists and passes; every b.4 error id is raised by a test; coverage at least 90%; T-PAR at least 28 traces and 1,000 steps; all pins hold | `build/daml-test-summary.json`, `build/daml-junit.xml`, coverage output |
| Python | `make test-py`; `pytest -m heavy` once (`build/heavy.log`); `pytest -m live` with the sandbox up; 41 of 41 mutants killed; simulator equals reference on every trace; traffic model reproduces US$30,940 and US$219,625 | pytest output and logs |
| Notebook | Restart and Run All in Tier A, under 10 min, at least 60 checks ok; Tier B cells N43, N49, N50 pass with the sandbox; committed with outputs | `build/petahour_labs_canton_poc.executed.ipynb`; `tests/test_notebook.py` |
| Docs | Every g.1 file present; `make docs-check` passes (including traceability completeness); every SC-xx maps to a threat and a test; this plan shows the PV37/PV38 windows and G0 to G4 with owners | `scripts/check_diagrams.py` output; `08_threat_model.md` section 6 |
| Hygiene | Demo keys only (public seeds, labelled); no absolute user paths; no PII on ledger; ADR open decisions listed unchanged in `docs/README.md` | grep checks; `tests/test_mocks_kyc.py` |
| Handover | README Tier A quick start verified by someone other than its author; known limitations stated in N52 and `07_test_plan.md` | sign-off note |

---

## 7. Phases 1 to 4 in detail

### 7.1 P1 DevNet and labs-shadow (2027-01-18 to 2027-03-12)
- **Onboarding lead time.** Network onboarding needs a sponsoring Super Validator (about 2 to 4 weeks) and egress IP allow-listing (about 2 to 7 days), according to the docs as of December 2026. The request is paperwork, not a topology action, so it can be filed in the first week of January 2027.
- **DevNet SDK pin.** The Version Compatibility Dashboard (updated 2026-12-04) pins Daml SDK 3.7.3 on DevNet and 3.7.1 on TestNet and MainNet, and tells new projects to use the DevNet versions. P1 re-checks the dashboard and builds the DevNet DARs with the DevNet-pinned SDK, or confirms that the 3.7.5 DARs are accepted there.
- **DevNet free tier differs.** DevNet still had a 400,000 B free tier on 2026-12-06, while MainNet and TestNet had 200,000 B. B2 must subtract the free tier explicitly when comparing `paidTrafficCost` with the model.
- **labs-shadow.** 4 CantonBFT sequencer nodes (f = 1, quorum 3), 3 mediators (threshold 2), operated by Labs, the trustee, the administrator and one independent party. It runs the Apache-2.0 Canton 3.8 bundle and carries no production value.
- **Benchmarks B1 to B5** (definitions in `12_cost_and_performance.md` section 8). If B1 bytes fall outside ±30% of the model, the model is re-fitted before P2.
- **Daml source mutation** (gate G1 material): a script edits `Labs.Pool.Logic` for each of the 41 behaviours, rebuilds, and requires a witness test to fail.
- **CIP-56 swap.** Replace the `petahour-labs-iface` shim with `splice-api-token-holding-v1` and `splice-api-token-allocation-v1` as data-dependencies (the shim mirrors their names so the swap is mechanical).

### 7.2 P2 TestNet (2027-03-15 to 2027-06-30)
- TestNet USDCx is minted from Sepolia through Circle xReserve. The Canton-side domain ID is 10001 (not Sepolia's). Ethereum finality takes 13 to 15 minutes before a mint. Minting and burning need the `utility-bridge-v0` DAR (0.1.6) and a BridgeUserAgreement.
- External audit, legal and ops readiness run in parallel from 2027-03-15. G1 and G2 are possible from April 2027, G4 from June 2027.
- `labs-treasury` becomes a real external party with 2-of-3 HSM keys behind the co-signer policy engine.
- The B6 gate run (labs-shadow, then DevNet) must show downtime under 2 h and no lost intents.

### 7.3 P3 Limited MainNet (H2 2027)
- One pool, a capped book, allow-listed members only, preapproved payouts only (the cheapest payout shape: 4,448 B against 8,554 B for propose/accept).
- Bootstrap exactly as ADR 7.3: create `labs-ops` single-hosted at threshold 1, create the rules and configuration contracts, re-host on P-T and P-A, then raise the threshold to 2. Record each step in `09_runbook.md`.
- Pre-fund traffic and alert when the balance drops below 3 days of usage (SC-18).

### 7.4 P4 labs-sync (gated by G3, not before Q3 2027)
- G3 needs **both**: the USDCx admin hosted natively on labs-sync (today undocumented), **and** one trigger: more than 5 TPS sustained for 7 days, demonstrated privacy demand, a CIP Phase-2 traffic price, or GS SLA breaches.
- Under CIP-0129 (approved 2026-10-23) and CIP-0132 (approved 2026-11-24), dedicated-synchronizer traffic burns at the GS list price from about Q1 2027 (the CIP calls this an "ambitious estimate"), paid after the fact by a registered paymaster. A dedicated synchronizer is therefore not automatically cheaper.

---

## 8. Gates

| Gate | Condition (ADR 11) | Earliest | Accountable | Responsible | Evidence |
|---|---|---|---|---|---|
| **G0** | PoC acceptance checklist (BUILD_SPEC h) green | 2027-01-15 | Project owner | E1, E2, E3 | Section 6.6 |
| **G1** | External Daml audit closed; mutation bar met (41 of 41, by Daml source mutation); B1 and B2 within ±30% | 2027-04 | Project owner | Labs engineering lead, with the external Daml auditor | Audit closure letter; mutation report; B1 and B2 reports |
| **G2** | Legal: entity jurisdiction (Switzerland, or Cayman/BVI with a Delaware SPV); Taiwan VASA opinion (in force Q1 2027 at the earliest); UCC Art. 7 bailment template | 2027-04 | Project owner | Labs legal counsel | Signed opinions and templates |
| **G3** | USDCx admin hosted natively on labs-sync **and** one trigger (> 5 TPS for 7 days, privacy demand, Phase-2 price, or GS SLA breach) | not before Q3 2027 | Project owner | Labs ops lead and Labs engineering lead; external dependency on the USDCx registry operator | Trigger dashboard; written confirmation of native USDCx hosting |
| **G4** | Ops readiness: 3 validators, 3 KMS vendors, runbook drills (B5, B6), on-call | 2027-06 | Project owner | Labs ops lead, with the trustee (P-T) and administrator (P-A) operators | Drill reports; KMS inventory; on-call rota |

A gate is passed only by a written decision of the project owner. A failed gate keeps the current phase open; it does not cancel later phases automatically.

---

## 9. Open decisions (ADR 12) and when they are needed

The decisions are listed unchanged in ADR 12; the owner is the project owner. The "needed by" column is this plan's proposal.

| # | Decision | Needed by | Why then |
|---|---|---|---|
| 1 | Parity or hardened mode as the production default (recommendation: hardened) | G1 | The audit scope depends on it |
| 2 | Minimum first-loss ratio (recommendation: enforce 13% at borrow time in hardened mode) | G1 | Changes `PoolConfig` and test expectations |
| 3 | Fixed payment dates for settle: monthly or quarterly | P2 start | Hardened H3 needs `paymentDates` on TestNet |
| 4 | Whether Petahour core runs a labs-sync node (recommendation: no) | G3 | Only matters for P4 |
| 5 | Trustee and administrator identities and their KMS vendors | P1 start (labs-shadow), at the latest P2 start | labs-shadow and G4 need real operators |
| 6 | Accept about 100x the L2 per-op cost, or limit on-ledger operations | P3 start | Sets the scenario (L or H) and the cap |
| 7 | Buy GS traffic directly or through a validator's paymaster | P2 start | TestNet ops rehearse the chosen path |
| 8 | Separate cap table or subsidiary for Labs | G2 | Legal structure |

---

## 10. Plan risks

| Risk | Effect | Mitigation | Owner |
|---|---|---|---|
| An LSU date moves | Freeze windows shift into planned deploy weeks | Weekly calendar check; deploy work front-loaded before freezes; labs-shadow work does not depend on GS dates | Labs ops lead |
| SDK 3.8 ships during P0 with changed sandbox defaults | Tier B breaks | Pin SDK 3.7.5 until G0; `make env` prints the version | E3 |
| Onboarding sponsor delayed | P1 DevNet work starts late | File requests in early January; labs-shadow benchmarks (B1, B3, B4, B5) do not need DevNet | Labs ops lead |
| B1 or B2 outside ±30% | G1 blocked | Re-fit the model in P1 (budgeted); the cost scenarios L and H are re-run | Labs engineering lead |
| No native USDCx hosting on a dedicated synchronizer | P4 never starts | Accepted: the design is GS-anchored by default; P4 is optional | Project owner |
| Audit findings require interface changes | P2 slips | Audit starts the day P2 starts; BUILD_SPEC change control applies | Labs engineering lead |
| Taiwan VASA regime not in force before Q1 2027 | G2 waits | Institutional-only onboarding; Taiwan members flagged `LEGAL-REVIEW:TW-VASA` until the opinion lands | Labs legal counsel |

---

## 11. Related documents
- `07_test_plan.md`: test levels, environments and the traceability matrix.
- `08_threat_model.md`: trust boundaries, STRIDE, SC-01 to SC-25.
- `09_runbook.md`: PoC operations and the production LSU procedure.
- `11_install_guide.md`: the reference Mac setup.
- `12_cost_and_performance.md`: the bytes model, ADR 9.3 tables and the benchmark plan.
