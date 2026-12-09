# Petahour Labs on Canton: documentation

Petahour Labs on Canton is a proof of concept (PoC) that rebuilds the GPU-hour credit entity **Petahour Labs** on the Canton Network. The Solidity PoC on EVM (`petahour-poc`) is the behavioural reference, and the Canton version matches it to the atom. This folder holds the architecture, test and operations documents. The code is under `daml/`, `offchain/`, `tests/` and the notebook under `notebooks/`. The quick start is in the project `README.md` at the root.

## 1 Decision summary

The chosen architecture is **ADR-001 "Citadel-GS"** ([design/ADR-001-citadel-gs.md](design/ADR-001-citadel-gs.md)). Labs value contracts and the USDCx cash leg run on the **Global Synchronizer** (13 sequencer nodes run by 11 operators, f = 4), because a Canton transaction runs on one synchronizer and USDCx lives on the GS. Governance is the decentralized party `labs-ops`, hosted on three validators run by Labs, an independent trustee and a fund administrator (confirmation threshold 2 of 3, three different KMS vendors), which acts only through `OpsRules` votes and narrow delegations. Each pool has **one writer**: users submit intents, a batcher applies ordered batches to a single `PoolLedger`, and every outcome is computed in Daml (`Labs.Pool.Logic`) and re-executed by every stakeholder's participant, so a faulty batcher can choose only which intents and when. Maths use exact integer atoms with floor and ceil rounding for Solidity parity. Cash moves by CIP-56 style allocations in and preapproved transfers out. Receipts are pledged directly as liens (the wrapper disappears). A dedicated synchronizer (`labs-sync`, 7 nodes, f = 2) is gated behind G3 and used only if the USDCx admin can be hosted there and a measured trigger fires, with a 4-node `labs-shadow` (f = 1) for benchmarks and rehearsals. The PoC runs locally in two tiers: a Python simulator (Tier A) and a live `dpm sandbox --multi-sync` (Tier B, ports 7575, 7864, 8864).

## 2 Reading order

| # | Document | Read it to learn |
|---|---|---|
| 1 | this README | Scope, decision, open decisions |
| 2 | [01_functional_architecture.md](01_functional_architecture.md) | Actors and capabilities; money flows separate from information flows |
| 3 | [02_technical_architecture.md](02_technical_architecture.md) | Production topology (GS, labs-shadow, labs-sync, participants, KMS, services), PoC deployment, software components |
| 4 | [03_uml.md](03_uml.md) | Every Daml template with signatories, observers, choices, interfaces and package boundaries |
| 5 | [04_sequences.md](04_sequences.md) | Borrow, liquidation, settle and waterfall, oracle publish, reassignment |
| 6 | [05_state_machines.md](05_state_machines.md) | Loan, intent and receipt lifecycles |
| 7 | [10_evm_to_canton_mapping.md](10_evm_to_canton_mapping.md) | Every external Solidity function with its Canton op and error ids |
| 8 | [06_implementation_plan.md](06_implementation_plan.md) | Phases, dates, gates, LSU windows |
| 9 | [07_test_plan.md](07_test_plan.md) | Test levels, environments, traceability matrix |
| 10 | `08_threat_model.md`, `09_runbook.md`, `11_install_guide.md`, `12_cost_and_performance.md` | Threats and controls, operations, setup, cost model and benchmarks |
| 11 | [design/ADR-001-citadel-gs.md](design/ADR-001-citadel-gs.md) and [design/BUILD_SPEC.md](design/BUILD_SPEC.md) | The decision record and the frozen interface contract |

Suggested paths: a business reader needs 1, 01 and the open decisions below. A Daml engineer reads 03, 04, 05, 10 and then the BUILD_SPEC section (b). An operator reads 02, `09_runbook.md` and `11_install_guide.md`.

## 3 Diagram index

Every diagram is a file under `diagrams/` and is embedded in the document that explains it. `make docs-check` verifies that each file is referenced, that each embedded Mermaid block equals its source, and that the draw.io files are well-formed.

| Diagram | File | Document |
|---|---|---|
| Functional architecture (money and information planes) | [functional.mmd](diagrams/functional.mmd) | 01 |
| Production deployment | [deployment_prod.mmd](diagrams/deployment_prod.mmd), [deployment_prod.drawio](diagrams/deployment_prod.drawio) | 02 |
| PoC deployment (Tier A, Tier B) | [deployment_poc.drawio](diagrams/deployment_poc.drawio) | 02 |
| Components (Python against Daml) | [components.mmd](diagrams/components.mmd) | 02 |
| Class model | [class_labs.puml](diagrams/class_labs.puml), [class_labs.mmd](diagrams/class_labs.mmd) | 03 |
| Sequences | [seq_borrow.mmd](diagrams/seq_borrow.mmd), [seq_liquidation.mmd](diagrams/seq_liquidation.mmd), [seq_settle_waterfall.mmd](diagrams/seq_settle_waterfall.mmd), [seq_oracle_publish.mmd](diagrams/seq_oracle_publish.mmd), [seq_reassignment.mmd](diagrams/seq_reassignment.mmd) | 04 |
| State machines | [state_loan.mmd](diagrams/state_loan.mmd), [state_intent.mmd](diagrams/state_intent.mmd), [state_receipt.mmd](diagrams/state_receipt.mmd) | 05 |
| Implementation plan | [gantt.mmd](diagrams/gantt.mmd) | 06 |

How to view: Mermaid renders in GitHub, VS Code (Markdown preview) and the Mermaid CLI (`mmdc`). PlantUML renders with `plantuml -tsvg`. The `.drawio` files open in diagrams.net or the VS Code draw.io extension, and are stored uncompressed so that they diff well.

## 4 Open decisions (owner: project owner)

These are the open decisions of ADR section 12. Each is owned by the project owner and none blocks the PoC (G0). The code does not contradict either answer.

| # | Decision | Recommendation in the ADR | Needed by |
|---|---|---|---|
| 1 | Parity mode or hardened mode as the production default | Hardened, with parity kept for regression only | Before G1 (audit scope) |
| 2 | Minimum first-loss ratio. Not enforced in Solidity (issue #3) | Enforce 13% at borrow time in hardened mode | Before G1 |
| 3 | Fixed payment dates for settle (issue #13): monthly or quarterly | Decide with the curator and legal | Before G1 |
| 4 | Whether Petahour core runs a labs-sync node | No, for separation | Before G3 |
| 5 | Trustee and Administrator identities (P-T and P-A operators) and their KMS vendors | Three different vendors | Before G4 (ops readiness, 2027-06) |
| 6 | Accept about 100 times the per-operation cost of an L2, or limit on-ledger operations (for example monthly rolls only) | Decide from benchmark B1 to B4 | Before P3 |
| 7 | Buy GS traffic directly or through a validator's paymaster | Decide from B6 and the traffic price at the time | Before P3 |
| 8 | Separate cap table or subsidiary for Labs. The code must not contradict either | Legal decision (G2) | Before G2 (2027-04) |

## 5 Gates

| Gate | Condition | Earliest |
|---|---|---|
| G0 | PoC acceptance checklist (BUILD_SPEC section h) is green; status item by item in [ACCEPTANCE.md](ACCEPTANCE.md) | 2027-01-15 |
| G1 | External Daml audit closed, mutation bar met, B1 and B2 within +/-30% | 2027-04 |
| G2 | Legal: entity jurisdiction, Taiwan VASA opinion, UCC Art. 7 bailment template | 2027-04 |
| G3 | USDCx admin hosted natively on labs-sync **and** one measured volume or privacy trigger | not before Q3 2027 |
| G4 | Operations readiness: 3 validators, 3 KMS vendors, runbook drills, on-call | 2027-06 |

## 6 Conventions used in these documents

- **Atoms.** All amounts in the Daml core are integers scaled to a unit (USD 6 decimals, shares 12, hours 18, WAD 18, TCPI answer 8). Amounts quoted in prose are the human-readable decimals.
- **Error ids.** `labs/<Name>`, defined in BUILD_SPEC b.4. The same ids appear in Daml, the Python reference and the simulator.
- **Parties.** `labs-ops` (decentralized, 2-of-3), `labs-batcher`, `labs-issuer`, `labs-curator`, `labs-compliance`, `labs-kyc-officer`, `labs-treasury` (external), `petahour-oracle`, `petahour-registry`, `petahour-treasury`, `usdcx-admin`, `custodian`. Table in ADR section 7.3.
- **Demo keys.** Any key or API key in the PoC comes from the public seeds of BUILD_SPEC c.3 and is for demonstration only.
- **Terminology.** "Owner" means the project owner. No personal names or paths appear in the project files.
- **Design copies.** `design/ADR-001-citadel-gs.md` and `design/BUILD_SPEC.md` are verbatim copies of the design inputs. They are checked by hash in `make docs-check`. Edit the originals and re-copy, never these files.
