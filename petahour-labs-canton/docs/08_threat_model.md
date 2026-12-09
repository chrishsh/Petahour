# 08 Threat model

| Field | Value |
|---|---|
| Decision | `design/ADR-001-citadel-gs.md`, section 8 (security controls SC-01 to SC-25), section 7 (topology), section 10 (facts) |
| Contract | `design/BUILD_SPEC.md` section g.1 (this file) |
| Written | 2026-12-08 |
| Method | Trust boundaries, then STRIDE per boundary, then a mapping of every threat to controls and tests, then residual risks |
| Related | `07_test_plan.md` (test ids and the drills), `09_runbook.md` (procedures and drills RB-01 to RB-12), `02_technical_architecture.md` (topology) |
| Status | A design-stage model. Phase 0 tests exercise the Daml rules and the simulator; most operational controls are verified by drills in Phase 1 and 2. |

---

## 1. How to read this document

**STRIDE** is a checklist of six kinds of threat: **S**poofing (pretending to be someone), **T**ampering (changing data), **R**epudiation (denying an action), **I**nformation disclosure, **D**enial of service, and **E**levation of privilege. For each trust boundary below we ask which of the six apply.

A **trust boundary** is a place where data or commands cross from one party's control to another's. In Canton terms most boundaries are between *parties* (identities with keys) and *participant nodes* (the servers that host parties and validate transactions). Canton's ledger model already blocks many attacks by construction: a transaction needs the authorisation of every signatory and controller, and each participant only receives the parts of a transaction it is an informee of. This document therefore concentrates on what that model does **not** give for free.

Each threat has an id `TH-nn`, the controls that answer it (`SC-nn`, from ADR section 8), the evidence that the control works (test ids from `07_test_plan.md`, benchmarks `B1` to `B6`, notebook cells `N..`, runbook drills `RB-nn`), and the residual risk that remains.

**Rating scale for residual risk.** *Low*: needs several independent failures, or the impact is bounded and recoverable. *Medium*: one realistic failure with a bounded loss, or a delay of the service. *High*: one realistic failure with an unbounded loss or a loss that needs outside help to recover. No residual risk is rated High after the controls; those rated Medium are listed in section 6 with an owner.

---

## 2. Assets

| Asset | Why it matters | Where it lives |
|---|---|---|
| Pool cash (USDCx) and Labs treasury cash | The money of lenders and Labs | USDCx holdings owned by `labs-ops`; tracked by `PoolLedger` and `TreasuryLedger` |
| GPU warehouse receipts and pledged liens | The collateral | `WarehouseReceipt`, `PledgedReceipt` (signed by `labs-ops` and the owner) |
| Tranche shares | Claims of senior and first-loss lenders | `TrancheHolding` per holder |
| TCPI price feed | Drives borrowing limits and liquidation | `TcpiFeed`, `TcpiRound` contracts, `OracleConfig` |
| Member credentials and the freeze list | Who may take part | `LabsMember`, `FreezeList` |
| Keys: namespace roots, KMS keys, treasury HSM keys, federation signer keys | Control of everything above | AWS KMS, Securosys HSM, GCP KMS, offline roots; federation keys with the oracle federation |
| Audit logs and PQS history | Evidence for disputes and regulators | Participant logs, PQS, retained 7 years (SC-24) |
| Availability of the liquidation path | Prevents bad debt | Batcher, monitor, oracle, liquidators |

---

## 3. Actors and trust assumptions

| Actor | Trusted for | Not trusted for |
|---|---|---|
| Members (lenders, borrowers, liquidators, hosts) | Their own intents and positions | Anything else; may be malicious or sanctioned |
| Labs ops (3 nodes, 3 operators: Labs, an independent trustee, a fund administrator) | Acting together at threshold 2 | Any single operator acting alone |
| Batcher (`labs-batcher`) | Ordering and submitting intents | Computing outcomes (Daml does) and timing (bounded on the ledger) |
| Oracle federation (2-of-3 signers) | Signing true prices | A single signer |
| Petahour core (oracle, registry, treasury) | Publishing signed rounds, registering passports | Controlling Labs: Petahour holds no signatory or controller role at Labs (`T-FEE-29`) |
| Custodian | Truthful bailment records | The on-ledger capacity count |
| USDCx registry admin | Issuing and holding USDCx honestly | Hiding nothing: it is an informee of all USDCx holdings |
| Synchronizer operators | Ordering messages, up to f faulty | Seeing transaction contents (encrypted per view) |
| KYC provider | Screening results | Anything beyond a signed `ScreeningResult` |

**Out of scope.** Legal characterisation of the receipts and entities (gate G2), the internal security of Circle's xReserve, and Global Synchronizer governance. These appear under residual risks in section 6.

**PoC caveat.** In Phase 0 the KYC provider, the NRAS attestation service, the TCPI engine and USDCx are **mocks**, the sandbox has a single-node sequencer, and the keys are public demo keys. The PoC demonstrates the on-ledger controls and models the rest. It does not validate the production key management or the real providers.

---

## 4. Trust boundaries

| # | Boundary | From to | Crossing mechanism |
|---|---|---|---|
| TB0 | Daml logic | Code to the ledger state it can reach | Templates, choices, `ensure` clauses |
| TB1 | User to factory | Member party to `IntentFactory` | `IntentFactory_Submit` on the member's own participant |
| TB2 | Batcher to ledger | `labs-batcher` to `PoolLedger` | `BatcherDelegation.Batch_Apply` |
| TB3 | Federation | Oracle signers to `petahour-oracle` to `TcpiFeed` | Signatures verified in `TcpiFeed_Publish` and `ensure` |
| TB4 | Attestation | Host TEE and NRAS to `petahour-registry` to receipt minting | `PodAttestation` with 2-of-3 signatures |
| TB5 | Custodian | Warehouse to `BailmentRecord` and `ReserveAttestation` | Custodian-signed contracts |
| TB6 | KMS and participant operators | Operators to participant nodes and keys | Topology transactions, KMS API, node admin |
| TB7 | USDCx registry admin | Pool to the cash registry | CIP-56 allocation and preapproved transfer |
| TB8 | Synchronizer operators | Participants to sequencers and mediators | Sequencer messages, traffic |
| TB9 | Registry API | Members and the batcher to the Labs registry API | HTTPS API, disclosures, read models |
| TB10 | Monitor and liquidators | Monitor, desk and external liquidators to liquidation | `LiquidationOpportunity`, standing bids, priority batches |

---

## 5. STRIDE by boundary

Columns: **Controls** are ADR 8 ids. **Evidence** lists tests and drills (ids as in `07_test_plan.md`). **Res.** is the residual rating after the controls.

### TB0 Daml logic

| ID | STRIDE | Threat | Controls | Evidence | Res. |
|---|---|---|---|---|---|
| TH-01 | T | Rounding or overflow exploited to extract value (floor or ceil in the wrong direction, 128-bit overflow, negative inputs) | SC-10 | `T-MATH-01..10`, `test_atoms.py`, fuzz cases `T-FEE-17`, `T-FLY-30`, `T-FLY-31` | Low |
| TH-02 | E | First-loss capital exits ahead of a known loss (EVM issue 3) | SC-11 | `T-HARD-02`; parity mode keeps the Solidity behaviour on purpose | Medium (parity) / Low (hardened) |
| TH-03 | T | Voluntary settle timed to capture yield (EVM issue 13) | SC-12 | `T-HARD-03` | Medium (parity) / Low (hardened) |
| TH-04 | T | The vault is charged for bad debt created by other suppliers (EVM issue 14) | SC-13 | `T-LEND-10`, `T-LEND-11`, `T-FLY-13`, `T-PAR-*` | Low |
| TH-05 | T | Expired receipt still counted as collateral (EVM edge 3) | SC-14 | `T-HARD-01`; per-expiry pools | Medium (parity) / Low (hardened) |
| TH-06 | T | A bug breaks accounting identities (tranches do not add up, negative state) | SC-10, SC-13 | `T-INV-01..07`, `T-PAR-*`, `test_reference_invariants.py`; hard error ids `labs/TrancheSumMismatch`, `labs/NegativeState` end the transaction | Low |
| TH-07 | E | Package or key-uniqueness assumptions: Daml LF 2.3 contract keys are non-unique and negative lookups are not validated | SC-13, SC-17 | The design avoids relying on key uniqueness: one `PoolLedger` per pool id (`T-FLY-32`), identity by contract id | Low |

### TB1 User to factory

| ID | STRIDE | Threat | Controls | Evidence | Res. |
|---|---|---|---|---|---|
| TH-08 | S | A user submits an intent as another party | Canton authorisation (a submitter needs the party's key on a hosting participant); SC-08 | `test_sim_auth.py`; `T-LEND-08` | Low |
| TH-09 | T | A user changes amounts or fees after submission, or submits an allocation that does not match the operation | SC-02 | `T-BATCH-13` (AllocationMismatch), `T-BATCH-14` (SlippageExceeded) | Low |
| TH-10 | R | A user denies an action | SC-24 | The intent is a signed contract; participant logs and PQS history kept 7 years; RB-03 | Low |
| TH-11 | I | A user learns another user's position or holding | SC-09 | `test_sim_privacy.py`, N39 (simulator), N50 (live ACS) | Low |
| TH-12 | D | A user floods the factory with intents to crowd out others | SC-15 | `T-BATCH-06` (101 items), `T-BATCH-10` (6th item), `test_batcher.py`; off-ledger per-party rate limit; quarantine; compliance freeze | Low |
| TH-13 | E | A frozen, expired or sanctioned member keeps using the pool | SC-08 | `T-KYC-04` (eligibility rechecked at `batchTime`), `T-KYC-06`, `T-LEND-16`, `T-RCP-03`, `T-RCP-04` | Low |
| TH-14 | E | A restricted receipt or share is moved to an outsider | SC-08 | `T-RCP-04`, `T-RCP-05`, `T-LEND-16` | Low |

### TB2 Batcher to ledger

| ID | STRIDE | Threat | Controls | Evidence | Res. |
|---|---|---|---|---|---|
| TH-15 | S, E | A compromised or buggy batcher fabricates outcomes or applies items it was not given | SC-02 | `BatcherDelegation` has one choice; outcomes are computed in Daml; `T-LEND-17`, `T-BATCH-02` (class order enforced), `T-BATCH-07`, `T-BATCH-08`; RB-07 | Low |
| TH-16 | T | The batcher chooses a convenient `batchTime` | SC-25 | `T-BATCH-04`, `T-BATCH-05`, `T-TIME-01..04`; ledger-time tolerance 60 s | Low |
| TH-17 | R, T | A batch is submitted twice, or an old batch is replayed | SC-20 | `T-BATCH-03` (SeqMismatch); `commandId = sha256(poolId \| batchSeq)`; `test_batcher.py` | Low |
| TH-18 | D | The batcher stops, or censors an item by omission | SC-03, SC-02 | `T-ESC-01..05` (escape lanes open after `lastBatchAt` plus 2 days), intent deadlines `T-BATCH-09`, standby batcher on P-T `T-BATCH-11`; RB-07, RB-12 | Medium |
| TH-19 | I | The batcher sees the content of all intents | SC-09 | Accepted: the batcher is an informee of intents. It does not see positions that are not part of a batch. | Medium |
| TH-20 | E | The batcher exercises choices other than `Batch_Apply` | SC-02 | `labs-ops` is the signatory; the delegation grants one choice; `T-GOV-01..05`, `test_sim_auth.py` | Low |

### TB3 Federation to oracle

| ID | STRIDE | Threat | Controls | Evidence | Res. |
|---|---|---|---|---|---|
| TH-21 | S, T | A forged or manipulated price print (one key compromised, wrong keyset, forged round) | SC-04 | 2-of-3 secp256k1 signatures verified on-ledger; keyset hash pinned in `OracleConfig`; domain-separated message; `T-ORA-01..14` (including `T-ORA-12` keyset rotation fails closed and `T-ORA-13` forged round cannot exist) | Low |
| TH-22 | T | A large fake move without an emergency flag | SC-04 | `T-ORA-05` (25% deviation limit unless a signed emergency flag) | Low |
| TH-23 | R | Replay of an old signed print | SC-05 | Domain separation plus a strictly increasing day and `asOf`, strictly ascending signer indices: `T-ORA-02`, `T-ORA-04`, `T-ORA-09`, `T-ORA-10`, `T-ORA-11` | Low |
| TH-24 | T | Signature malleability: Daml's `secp256k1` accepts the high-S twin of a valid signature | SC-04, SC-05 | Observed 2026-12-07 (`07_test_plan.md` section 8.1); `T-ORA-14` pins it. A twin cannot be a second signer (indices ascend), a second round (day must increase) or a different message (bound to the keyset and message). | Low |
| TH-25 | T | Poisoned inputs: the federation signs a price built from manipulated trades | SC-04 (on-ledger part only) | Off-ledger: winsorizing at ±10%, a 25% local limit, a sunset rule below 500 GPU-hours with carry-forward (`test_mocks_tcpi.py`). On-ledger only the deviation limit applies. | Medium |
| TH-26 | D | No fresh price: the federation is down or stale prices block liquidations | SC-19, SC-04 | Fail-closed staleness at 2 days (`T-ORA-08`); emergency print path (`T-ORA-05`, `T-S6`); desk backstop bid; monitor alert at 24 h; N30, N31, B4; RB-08 | Medium |
| TH-27 | E | The publisher party exceeds its role | SC-04 | `petahour-oracle` can only exercise `TcpiFeed_Publish`; the choice and `ensure` verify the signatures; `OracleConfig` changes need a 2-of-3 vote | Low |

### TB4 Attestation to receipts

| ID | STRIDE | Threat | Controls | Evidence | Res. |
|---|---|---|---|---|---|
| TH-28 | S | A forged GPU attestation (fake hardware or a fake NRAS token) | SC-06 | `PodAttestation` with 2-of-3 signatures; nonce = keccak(teeKey \|\| issuedAt \|\| random); `T-ATT-01..05`, `test_mocks_attestation.py` | Low (PoC: mock NRAS) |
| TH-29 | R | Replay of an old attestation | SC-06 | `issuedAt` strictly increasing per passport (`T-ATT-01`); hardened mode requires freshness within 1 h (`T-RCP-14`) | Low |
| TH-30 | T | The same physical hours are pledged twice (over-pledging) | SC-07 | `CapacityRegistry` per passport: available = GPU count x seconds left / 3600 minus encumbered. `T-RCP-07`, `T-RCP-08`, `T-RCP-09`, `T-RCP-11..13` | Low |
| TH-31 | E | A suspended host keeps minting | SC-07 | `T-RCP-09` (NotAttested) | Low |

### TB5 Custodian

| ID | STRIDE | Threat | Controls | Evidence | Res. |
|---|---|---|---|---|---|
| TH-32 | S, T | The custodian (or a host in collusion) records a bailment that does not exist | SC-07 | The bailment hash is tied to a custodian-signed `BailmentRecord` (`T-RCP-13`). The physical world is outside the ledger. | Medium |
| TH-33 | R | The custodian later denies the bailment | SC-24 | The custodian-signed record is on the ledger and in the logs | Low |
| TH-34 | D | The custodian stops attesting reserves | SC-22 | The end-of-batch identity does not need the custodian; the daily `ReserveAttestation` goes stale and pages (RB-09) | Low |
| TH-35 | I | The custodian sees receipts it should not | SC-09 | The custodian is an observer of receipts only, not of positions (`test_sim_privacy.py`) | Low |

### TB6 KMS and participant operators

| ID | STRIDE | Threat | Controls | Evidence | Res. |
|---|---|---|---|---|---|
| TH-36 | S, E | One Labs key or node is compromised | SC-01 | `labs-ops` is a 2-of-3 decentralised namespace with confirmation threshold 2 and three KMS vendors (AWS KMS, Securosys HSM, GCP KMS); `test_sim_confirmation.py`, N36, B5, RB-04 | Low |
| TH-37 | T, E | Two operators collude, or two keys are stolen | SC-01 | Not stopped by design: beyond the threshold. Mitigated by independent operators, different vendors, offline namespace roots, monitoring of topology changes | Medium |
| TH-38 | E | A malicious package upgrade changes the rules | SC-17 | Each of the three participants vets independently; `dpm upgrade-check`; `POST /v2/dars/validate`; a 2-of-3 `OpsRules` vote; RB-01, RB-06 | Low |
| TH-39 | R | Audit trail lost or switched off | SC-24 | Participant audit logs and PQS kept 7 years; logging of our own actions is never disabled; RB-03 | Low |
| TH-40 | D | One participant is down | SC-01, SC-16 | Live at threshold 2; two down halts safely; `test_sim_confirmation.py`, N36, B5 | Low |
| TH-41 | E | Treasury money is moved by one key, or ahead of the licence | SC-21 | `labs-treasury` is an external party with 2-of-3 HSM keys behind a policy engine; `LicenceUnpaid(due)` precondition on co-invest and withdraw: `T-FEE-23`, `T-FEE-24`, `T-FLY-37` | Low |
| TH-42 | I | Operators read contract data on their node | SC-09, SC-01 | Accepted: P-L, P-T and P-A host `labs-ops` and so see everything `labs-ops` signs. Members' positions are visible to the ops parties. | Medium |

### TB7 USDCx registry admin

| ID | STRIDE | Threat | Controls | Evidence | Res. |
|---|---|---|---|---|---|
| TH-43 | I | The registry admin sees every USDCx holding and transfer | SC-09 (limits the Labs side only) | N39 records it as a property of the registry. Labs cannot hide a holding from the party that issues it. | Medium |
| TH-44 | T, D | The admin freezes, claws back or fails to honour holdings; the pool's cash no longer equals its books | SC-22 | End-of-batch reserve identity (`T-RES-01` after every batch), hard error `labs/ReserveMismatch`, daily `ReserveAttestation`; RB-09 | Medium |
| TH-45 | S | Wrong or foreign cash inputs are presented | SC-22 | `T-CASH-04` (CashInputMismatch), `T-CASH-05`, `T-BATCH-13` | Low |
| TH-46 | D | An allocation is locked for ever | SC-22 | `settleBefore` is mandatory (CIP-56 V2 committed allocations with no deadline can never be withdrawn); `T-CASH-02`, `T-CASH-03`, `T-ESC-05` | Low |
| TH-47 | D | The registry node is down | SC-03, SC-16 | Strict or lenient batch handling; `PoolIntent_Cancel` returns allocations; runbook playbook "USDCx registry unreachable" (`09_runbook.md` section 8) | Medium |

### TB8 Synchronizer operators

| ID | STRIDE | Threat | Controls | Evidence | Res. |
|---|---|---|---|---|---|
| TH-48 | T, D | Sequencers fail or collude | SC-16 | GS: f = 4 of 13 (quorum 9), 11 operators, correlated; labs-shadow f = 1; labs-sync f = 2. `test_sim_bft.py`, N35, B5 | Medium (GS operators are not chosen by Labs) |
| TH-49 | T | Ledger time is manipulated | SC-25 | `isLedgerTimeGE batchTime && isLedgerTimeLT (batchTime + 60 s)`, `batchTime >= lastBatchAt`, tolerance 60 s: `T-TIME-01..04`, `T-BATCH-04`, `T-BATCH-05`, `test_sim_time.py` | Low |
| TH-50 | D | Traffic runs out and submissions stop | SC-18 | Pre-funded traffic, top-up when the balance is below 3 days of use, alerts on `paidTrafficCost` anomalies; RB-02; cost model in `12_cost_and_performance.md` | Low |
| TH-51 | D | A reassignment stalls mid-flight | SC-23 | Rule R1 (no value split across synchronizers); `test_sim_reassign.py`, N42, N43; repair procedure RB-05 | Low |
| TH-52 | D | A topology freeze or LSU breaks vetting or loses intents | SC-17, SC-16 | Pause, drain, snapshot, check, resume (`09_runbook.md` section 7); B6; RB-06 | Low |
| TH-53 | I | Operators see traffic metadata (who talks to whom, sizes) | SC-09 | Contents are encrypted per view; metadata is not hidden. Accepted. | Medium |

### TB9 Registry API

| ID | STRIDE | Threat | Controls | Evidence | Res. |
|---|---|---|---|---|---|
| TH-54 | S | Unauthenticated access to the API, or a forged disclosure | SC-08, SC-09 | The API authenticates the caller to a party; disclosures are validated by the participant, so a forged one is rejected. PoC: `test_mocks_http.py` (401 without `X-API-Key`, loopback only). The production API is built in P1. | Medium (until built) |
| TH-55 | D | Flooding of the API | SC-15 | Off-ledger per-party quota and rate limit; standby API; `test_batcher.py` for the batcher side | Low |
| TH-56 | I | A shared read model leaks one party's data to another | SC-09 | Read models per party; `test_sim_privacy.py`, N39, N50 | Low |
| TH-57 | T, D | A stale or poisoned disclosure causes failing transactions | SC-02, SC-20 | The ledger validates disclosures; a wrong synchronizer is refreshed (retry map in `12_cost_and_performance.md` section 7). The effect is delay only. | Low |

### TB10 Monitor and liquidators

| ID | STRIDE | Threat | Controls | Evidence | Res. |
|---|---|---|---|---|---|
| TH-58 | D | Nobody bids in a crash, so bad debt grows | SC-19 | Standing bids, a Labs desk backstop bid, priority batches (`T-LEND-09..12`, `T-S6`), `test_mocks_liquidator.py`, N30, N31, B4 | Medium |
| TH-59 | S | A false flag or a front-run liquidation of a healthy position | SC-02 | The flag only creates a `LiquidationOpportunity`; health is re-checked on the ledger at execution (`T-LEND-06`, `T-HARD-01`); `maxRepay` slippage (`T-BATCH-14`) | Low |
| TH-60 | I | A liquidator learns positions it should not | SC-09 | Liquidators see opportunities, not positions (`test_mocks_liquidator.py::test_reads_only_opportunities_and_own_holdings`, N39) | Low |
| TH-61 | E | An outsider supplies or liquidates | SC-08 | `T-LEND-08` (NotEligible) | Low |
| TH-62 | T | A liquidation moves a loss onto the wrong tranche, or bad debt is booked late | SC-13, SC-19 | Bad debt lands in the same transaction as the seizure (`T-LEND-10`, `T-LEND-12`, `T-S6`, N30) | Low |

---

## 6. Residual risks

Risks rated Medium after controls. Each has an owner (a role) and a trigger to look again.

| # | Residual risk | Why it remains | Mitigation in the plan | Owner | Review trigger |
|---|---|---|---|---|---|
| RR-1 | **Liquidator demand in a crash** (TH-58, TH-26) | The design can make liquidation fast (priority batches, standing bids) but cannot create buyers. In a 40% crash with 500 positions the pool depends on bids and the Labs desk backstop. If the oracle is also stale, the pool fails closed and the loss grows. | B4 gate (all liquidations in under 15 min); a funded backstop bid sized in P2; an emergency print path; the crash table in notebook N32 (31%, 35%, 40%, 50%, 60%) | Labs ops lead; project owner for desk funding | B4 result; any month with utilisation above 90% |
| RR-2 | **Registry admin visibility** (TH-43, TH-44) | The USDCx admin is an informee of every holding and can freeze or burn holdings under the issuer's rules. Labs cannot hide balances from it or insure against an issuer action. | Reserve identity checked after every batch; daily reserve attestation; disclosed to members; legal review of issuer risk (G2) | Labs legal counsel | Change to the USDCx terms or registry; a freeze event |
| RR-3 | **Operator collusion beyond thresholds** (TH-37, TH-48) | Two of three Labs operators, or more than f sequencer operators (4 of 13 on the GS), can act against the design. Canton's guarantees end there. | Independent operators, three KMS vendors, offline roots, topology-change alerts; on the GS, Labs does not choose the operators. A dedicated synchronizer (G3) is a response only if justified. | Project owner | Change of a trustee, administrator or KMS vendor; GS operator changes |
| RR-4 | **Oracle input quality** (TH-25) | Signatures prove who signed, not that the trades were honest. | Federation of three; winsorizing and sunset in the off-ledger engine; deviation limit on-ledger; monitor | Petahour oracle lead (outside Labs) | Any print that moves more than 10% in a day |
| RR-5 | **Batcher censorship and visibility** (TH-18, TH-19) | The batcher chooses what goes into each batch. Escape lanes open only for settle, repay, force sweep and cancel, after the 2-day grace. A borrow can be delayed until its deadline. | Intent deadlines, the standby batcher, monitoring of intent age (RB-12) | Labs ops lead | Median intent-to-commit above the B3 gate |
| RR-6 | **Physical collateral** (TH-32) | The receipt is a legal and physical claim. The ledger counts hours; it cannot see the warehouse. | Custodian-signed bailment, attestation, a UCC Article 7 bailment template (G2) | Labs legal counsel | G2 opinion; any host dispute |
| RR-7 | **Parity mode defaults** (TH-02, TH-03, TH-05) | Parity mode reproduces the Solidity weaknesses (EVM issues 3, 13, and edge 3) on purpose, for regression. | ADR 12 decision 1: recommend hardened as the production default; tests exist for both modes | Project owner | Decision on ADR 12 item 1 (needed before P2) |
| RR-8 | **Operator visibility and metadata** (TH-42, TH-53) | The ops parties see every contract they sign; sequencers see traffic patterns. | Documented to members; minimal observers; no PII on-ledger (caseRef is a hash prefix) | Labs ops lead | Any change to observers |
| RR-9 | **Production API not built yet** (TH-54) | Only a mock exists in Phase 0. | Threat model re-run when the API design is fixed in P1 | Labs engineering lead | API design review |
| RR-10 | **Mocks in Phase 0** (section 3) | KYC, NRAS, TCPI engine and USDCx are mocks; keys are public demo keys. | Real providers in P1 and P2; Phase 0 claims are limited to the ledger rules and the models | Labs engineering lead | G1 evidence pack |
| RR-11 | **GS-wide congestion or an LSU problem** (TH-52) | Labs shares the GS with others (about 26 TPS average load against a 50 TPS cap, Q2 2026). | Pre-funded traffic, priority batches, LSU runbook and rehearsal (B6) | Labs ops lead | Any GS incident; each LSU |

**What the model does not claim.** It does not claim that the code is free of defects: an external Daml audit (G1) and the 41-behaviour mutation bar come first. It does not claim that a threat is impossible where the rating is Medium. It does not model nation-state attackers against the HSM vendors.

---

## 7. Every control, and the threats it answers

| Control | Short name | Threats |
|---|---|---|
| SC-01 | Labs key or node compromise | TH-36, TH-37, TH-40, TH-42 |
| SC-02 | Batcher compromise or bug | TH-09, TH-15, TH-18, TH-20, TH-57, TH-59 |
| SC-03 | Censorship by omission | TH-18, TH-47 |
| SC-04 | Oracle manipulation, forged print | TH-21, TH-22, TH-24, TH-25, TH-26, TH-27 |
| SC-05 | Signature replay | TH-23, TH-24 |
| SC-06 | Forged or stale attestation | TH-28, TH-29 |
| SC-07 | Over-pledged capacity | TH-30, TH-31, TH-32 |
| SC-08 | Sanctioned or retail participant | TH-08, TH-13, TH-14, TH-54, TH-61 |
| SC-09 | Privacy leakage | TH-11, TH-19, TH-35, TH-42, TH-43, TH-53, TH-54, TH-56, TH-60 |
| SC-10 | Rounding and overflow | TH-01, TH-06 |
| SC-11 | First-loss exit ahead of a known loss | TH-02 |
| SC-12 | Settle-timing gaming | TH-03 |
| SC-13 | Vault charged for others' bad debt | TH-04, TH-06, TH-07, TH-62 |
| SC-14 | Expired collateral counted | TH-05 |
| SC-15 | Intent spam | TH-12, TH-55 |
| SC-16 | Sequencer faults | TH-40, TH-47, TH-48, TH-52 |
| SC-17 | Malicious package upgrade | TH-07, TH-38, TH-52 |
| SC-18 | Traffic exhaustion | TH-50 |
| SC-19 | Stale price blocks liquidations | TH-26, TH-58, TH-62 |
| SC-20 | Duplicate batch | TH-17, TH-57 |
| SC-21 | Treasury outflow ahead of the licence | TH-41 |
| SC-22 | Reserve shortfall | TH-34, TH-44, TH-45, TH-46 |
| SC-23 | Reassignment stall | TH-51 |
| SC-24 | Audit-trail loss | TH-10, TH-33, TH-39 |
| SC-25 | Ledger-time manipulation | TH-16, TH-49 |

The test ids that verify each control are in `07_test_plan.md` section 7.2 (ADR 8 "Verified by", expanded). The three controls that are operational (SC-17, SC-18, SC-24) are verified by drills (`09_runbook.md` section 10).

---

## 8. Keeping this model current

Update this document when: a template, choice or error id changes in BUILD_SPEC b; a party, hosting arrangement or threshold changes (ADR 7); a new external integration is added (a real KYC provider, the real registry API, a new custodian); a new synchronizer is added (labs-sync, G3); the ADR security table changes; or any incident (`09_runbook.md` section 8) shows a threat not listed here. The change is recorded with its date and the incident or decision that caused it.

| Date | Change |
|---|---|
| 2026-12-08 | First version, from ADR-001 sections 7 to 10, with the high-S observation of 2026-12-07 |
