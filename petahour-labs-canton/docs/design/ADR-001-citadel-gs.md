# ADR-001: Petahour Labs on Canton ("Citadel-GS")

| Field | Value |
|---|---|
| Status | Accepted for the PoC build (Phase 0). Production gates G1 to G4 stay open (section 11). |
| Date | 2026-12-07 |
| Decision owner | Project owner. Open items are listed in section 12. |
| Supersedes | The Arbitrum/EVM Solidity deployment of Petahour Labs (`petahour-poc/contracts/labs/*`) as the target for the sister entity. The EVM build stays the parity reference. |
| Companion | `BUILD_SPEC.md` (same folder). It is the engineering contract for three parallel builders. |

---

## 1. Context

### 1.1 What Petahour Labs is

Petahour Labs is a legally separate GPU-hour credit entity next to the Petahour exchange. The Solidity PoC (214/214 tests, 61/61 S6 checks, 2026-11-07/08) has six parts.

1. **Collateral.** An allow-listed GPU warehouse receipt (UCC Art. 7 bailment hash) is minted against an attested, non-suspended passport. A physical-capacity cap applies: `gpuCount x (expiry - now) / 3600`. Encumbered hours are never released.
2. **Oracle.** TCPI is published by a 2-of-3 federation (fed_petahour, fed_nchc, fed_odm). Days must strictly increase, a move above 25% is refused unless the print carries a signed emergency flag, and the inputs hash is signed. The adapter counts **84%** of TCPI and fails closed after **2 days** of staleness. US$3.68 gives 3,091,200 loan atoms per GPU-hour.
3. **Market.** A Morpho-Blue-shaped isolated market:
   - LLTV **62.5%**;
   - **12%** fixed, simple accrual that compounds only when the market is touched;
   - liquidation incentive **12.68%** (1 / (0.3 x 0.625 + 0.7));
   - **0.5%** origination charged only on growth above each borrower's fee-paid peak;
   - bad debt socialised only when a position's collateral reaches zero.
4. **Vault.** One pool split by a waterfall into a senior tranche (8% cumulative hurdle) and a first-loss tranche (13% sizing, not enforced). The curator takes 10% above a high-water mark. Losses land in the same transaction. Anyone may call `settle` and `clearWorthless`.
5. **Treasury.** Petahour is owed a licence of 10 bp a year on the time-weighted loan balance. Anyone may trigger payment, and Labs cannot withdraw or co-invest while any licence is unpaid. Labs co-invests 25% of first-loss.
6. **Separation.** Labs has its own allow-list and admin keys and reads only three things from core: passport, attestation and the TCPI feed. The licence is the only money flow between the two entities.

### 1.2 The request

Recreate the sister entity on the Canton Network, choosing the most secure and the most volume- and speed-optimised approach. The deliverable includes integration with mocked off-chain services, an executable commented Jupyter PoC, and full documentation.

### 1.3 Forces

| Force | Implication |
|---|---|
| The cash leg is USDCx, which lives on the Global Synchronizer (GS). Its MainNet admin is `decentralized-usdc-interchain-rep::12208115...`. Hosting on any dedicated synchronizer is **undocumented** (critic gap 1). | A transaction runs on one synchronizer. Any atomic DvP with USDCx must run on the GS. |
| Privacy and institutional regulation (KYC, VASA review for Taiwan users) | Use sub-transaction privacy, per-borrower contracts, no PII on ledger (opaque caseRef only), and institutional-only onboarding with mandatory screening. |
| UTXO contention: one transaction archives a contract once | A single shared mutable state (pool totals) has to be written by a single writer. Users express intents. |
| Traffic is priced at US$60/MB, with a free tier of 200,000 B per 20 min | Bytes per operation drive the cost model. Prefer preapproved one-step transfers to propose/accept. |
| Daml numerics: Numeric n carries 38 digits and Int is 64-bit | Exact Solidity parity needs an integer-atom kernel with a wide multiply. |
| LSU calendar: PV37 on 2026-12-12 (freeze from 2026-12-11 14:00 UTC); Splice 0.11 on MainNet 2027-01-18; PV38 on 2027-02-06 (freeze 2027-02-05) | Avoid topology changes and deployments in those windows. Do not depend on EnableMultiSynchronizer, which PV37 removes. |
| Canton 3.8.0 (2026-12-02) open-source bundle, while the GS runs 3.7.x | Benchmarks on 3.8 do not transfer 1:1 to the GS. Pin which features exist where. |

---

## 2. Options considered

Three proposals were scored by three independent judges, out of 60 per judge, so 180 in total.

| Option | Summary | J1 | J2 | J3 | Total |
|---|---|---|---|---|---|
| **A. Citadel (security-maximal)** | Daml-native port. A decentralized 2-of-3 Labs operator party, ensure-clause invariants, per-borrower positions, and a direct-pledge receipt (no wrapper). Fail-closed oracle and staged synchronizer topology. | 55 | 56 | 56 | **167** |
| B. P3 (GS-anchored, delivery and interop) | Whole book on the GS next to USDCx. CIP-56 holdings with a registry API, a multi-sync sandbox tier, a cross-ledger EIP-712 vector, measured scale-out triggers and error-id mapping. | 54 | 57 | 54 | 165 |
| C. PLC (batch-netted Labs Clearing Service) | A dedicated LCS synchronizer from day one, batch netting with exact integer maths, escape lanes, standing liquidator bids, proof of reserve, and a calibrated bytes model. | 44 | 42 | 41 | 127 |

Main judge findings:
- **A** scored highest on security and correctness, and lower on delivery detail.
- **B** scored highest on buildability and interop, but its co-signing control did not gate batches.
- **C** had the best throughput mechanics, but its topology runs LCS on 3.8 while the GS runs 3.7.x and USDCx is on the GS, so DvP is non-atomic. It also had a reserve sign error and gave no real metadata privacy.

---

## 3. Decision

**Adopt A (Citadel) as the base, anchored on the GS as in B.** Graft the judges' recommended mechanisms from B and C, and correct every factual error the judges found.

### 3.1 Grafted from P3 (B)
1. A `dpm sandbox --multi-sync` live tier. The GS stand-in is **synchronizer-2**, because the sidebox participant (USDCx-registry stand-in) is connected only there. The launcher reuses a running sandbox and writes `--canton-port-file`. Build from a local copy outside Google Drive, as in the petahour-poc rule.
2. `dpm script --ide-ledger --all --static-time --json-test-summary` evidence, plus `dpm test --junit`. Both flags were checked against the local dpm on 2026-12-07.
3. secp256k1 signature verification **inside `ensure`** of the oracle round, against a `keysetHash` pinned in Labs' own oracle configuration.
4. CIP-56-shaped holdings (Holding, Allocation) for receipts, tranche shares and cash, behind a Labs registry API. A `MockUsdcx` registry is used in the PoC. Phase 1 swaps in the real `splice-api-token-*` DARs.
5. Counterparties are hosted on their own or a custodian's validator. Labs nodes are at most additional observers.
6. A co-signer policy engine for **labs-treasury only**. It gates only transactions submitted as that external party; see the correction in 3.3.
7. Measured scale-out triggers for a dedicated synchronizer. Any one is enough:
   - more than 5 TPS sustained for 7 days;
   - demonstrated privacy demand;
   - CIP Phase-2 traffic price;
   - GS SLA breaches.
8. A cross-ledger EIP-712 test vector, verified on Daml with `secp256k1WithEcdsaOnly` over `keccak256`. Dual-signing (SHA-256 and keccak) is the fallback.
9. A Solidity-error to Daml `errorId` map, plus a client retry map.
10. An "open decisions" list (section 12).

### 3.2 Grafted from PLC (C)
1. **Exact integer-atom maths.** It uses Numeric 0 atoms, `mulDiv` floor and ceil with remainder correction, and a wide (base 10^9 limb) path when `a x b >= 10^38`. Results match Solidity to the atom.
2. **Single-writer batch** per pool, with intents, back-to-back batches, adaptive K capped by bytes, and **ledger-enforced ordering**: cures, liquidations, deposits, releases, borrows, redeems, then housekeeping, FIFO within each class.
3. **Escape lanes** when the batcher is stale beyond a grace period: settle escape, direct repay, licence ForceSweep, and cancel after deadline.
4. **Standing pre-funded liquidator bids** with priority batches of K about 100. A Labs desk backstop sits behind them.
5. **Retry discipline:**
   - dedup `commandId = sha256(poolId | batchSeq)`;
   - backoff on `LOCAL_VERDICT_LOCKED_CONTRACTS`, `SEQUENCER_OVERLOADED` and `PARTICIPANT_BACKPRESSURE`;
   - bisection and quarantine of a failing item.
6. **Proof of reserve.** A daily `ReserveAttestation`, plus an on-ledger reserve check at the end of every batch.
7. A **bytes model** calibrated to the measured 4,448 B transfer anchor with a plus or minus 30% gate. A **B1 run** on a 4-node CantonBFT synchronizer from the canton-open-source 3.8 bundle.
8. A **property test**: a batch equals the same operations applied one by one.
9. **Attestation freshness** at mint, checked as `isLedgerTimeLT (issuedAt + 1h)` in hardened mode.
10. An **O(1) first-loss generation counter** instead of burning listed holders' shares. This is value-identical to `clearWorthless` and removes defect 28 by construction.
11. **Lazy accrual**, mirroring exactly where the Solidity market accrues. Satellite read contracts (`LicenceLedger`, `CuratorFeeLedger`, `PoolSnapshot`) are refreshed at settle.

### 3.3 Corrections applied (judges' findings)
| # | Was (in a proposal) | Now (in this ADR) |
|---|---|---|
| C1 | "Propose/accept is about 48% more expensive than a preapproved transfer" | Measured: preapproved 4,448 B against propose+accept 8,554 B. Propose/accept costs **92% more**, so preapproval **saves about 48%**. |
| C2 | labs-ops (threshold 2-of-3) submits batches | **A party with confirmation threshold above 1 cannot submit.** labs-ops acts only through `OpsRules` 2-of-3 votes, as in the DSO pattern, or through `BatcherDelegation` to the local `labs-batcher` party. |
| C3 | P3: co-signing by labsVault gates batches | It does not. Batch authority comes by **chaining** from delegation signatories. The real gates are the narrow delegation choices, which are the only code paths reachable as labs-ops, and confirmation by 2 of 3 Labs participants. |
| C4 | TCPI `asOf` unsigned | `asOf` (microseconds) is **inside the signed canonical message**. Staleness uses the signed `asOf`. |
| C5 | "13 SV sequencers = 13 operators" | **13 sequencer nodes run by 11 distinct operators.** Digital Asset and Cumberland run 2 each. f = 4 still holds (quorum 9), but faults can be correlated by operator. |
| C6 | Reassignment treated as atomic | Unassign then assign. **The contract is inactive while in flight.** A stalled move may need a topology fix or a repair. Rule R1: no pool's value is split across synchronizers. |
| C7 | LCS on 3.8 next to GS on 3.7.x treated as one platform | The mismatch is explicit. 3.8-only features (for example `SEQUENCER_UNREACHABLE_TRUST_THRESHOLD`, BFT-only sequencing) are not assumed on the GS. |
| C8 | Sub-second BFT latency | **No source supports sub-second.** The docs say "several seconds". The model uses 2 to 6 s per batch as an assumption to be measured in B1/B3. |
| C9 | Citadel's Numeric 28 budget | It overflows at its boundary: Numeric 28 holds \|v\| < 10^10. Replaced by the Numeric 0 atom kernel with a wide path (C2.1). |
| C10 | `SEQUENCER_UNREACHABLE_TRUST_THRESHOLD` on the GS | Exists only from Canton 3.8. |
| C11 | Cost "immaterial" | US$31k a year on an US$80M book is **3.9 bp**, which is fine. US$219k is **27 bp**, which exceeds the 10 bp licence and is **material**. |
| C12 | The free tier helps the batcher | Negligible. One 50-item batch is **310 to 770 KB**, while the tier is 200,000 B per 20 min. |
| C13 | Citadel: "one malicious plus one offline host is tolerated" | At confirmation threshold 2-of-3, **safety holds but liveness does not.** One honest host left cannot reach threshold 2. |
| C14 | A fixed 30 to 60 s cadence gives metadata privacy | False, because intents are sequenced individually. **The cadence is dropped. Batches run back to back.** |
| C15 | xReserve domain 10001 = Sepolia | **10001 is Canton's domain ID.** The Sepolia xReserve is `0x008888878f94C0d87defdf0B07f46B93C1934442` and Sepolia USDC is `0x1c7D4B196Cb0C7B01d743Fbc6116a902379C7238`. |
| C16 | PLC reserve: `reserve' = reserve - inbound` | Sign error. Inbound cash is **added**. The identity is pool cash >= vault idle + (tSA - tBA), with the tracked dust surplus >= 0 (rounding favours the pool). |
| C17 | Multi-sync: `--dar` at sandbox start | `--dar` cannot be combined with `--multi-sync`. Upload with `POST /v2/dars?vetAllPackages=true&synchronizerId=` once per synchronizer and participant. |
| C18 | Accrue once per batch | Accrual is **lazy and identical to Solidity**: only market-mutating operations accrue. Views use pending interest. Accruing at other points would compound differently and break atom parity. |

---

## 4. Rationale

1. **Security first, then measured performance.** Citadel's controls survive scrutiny once C2, C3 and C13 are applied:
   - a 2-of-3 operator, so no single Labs key or node can move value;
   - fail-closed oracle;
   - per-borrower privacy;
   - invariants in Daml;
   - no wrapper.

   PLC's batching is how Daml reaches high volume on a shared pool without contention failures. It brings the order and censorship-resistance rules, and it does not weaken security, because each batch is still validated by all stakeholder participants.
2. **GS anchoring is forced by the cash leg.** USDCx lives on the GS, and its admin's hosting elsewhere is undocumented. Atomic DvP (deposit, repay, liquidation repay, payouts) therefore has to run on the GS. A dedicated synchronizer is deferred to a measured gate (G3) and kept as `labs-shadow` for rehearsal and benchmarks.
3. **Exact parity is the regression bar.** All pinned Solidity values reproduce to the atom, including 3,091,200, 1,932e6 inclusive, 10,108 and 12.00, 12,397,906, 0.20 and 0.50, 21.85/6.46/25.69%, 13.06%, and the S6 numbers at cent precision. Divergences are allowed only where the Solidity tests already allow a tolerance (BUILD_SPEC c.1). All 41 Labs mutants named in the regression list must be killed: against the Python reference in Phase 0, and by Daml source mutation at gate G1 (BUILD_SPEC c.4).
4. **Volume and speed honesty.** The binding constraints are contention, which batching solves, and bytes, which preapproval and lean hot state solve. Raw TPS is not binding: Labs needs about 0.001 to 0.006 ops/s on average and 0.14 ops/s at a liquidation peak, against GS caps of 20 TPS and 880 kbps per client.

## 5. Consequences

**Positive**
- No single compromised Labs node, key or batcher can move value or censor without trace. Every batch item is either filled, rejected with an on-ledger-computed reason, or left to its deadline, after which the user's escape lanes open.
- Positions, tranche holdings and KYC credentials are visible only to their stakeholders. Auditors use `PoolSnapshot` and PQS.
- Exact numeric parity with the audited EVM logic, including rounding direction and virtual shares (1e6).
- Losses land in the same transaction as the liquidation, as in Solidity.
- Structural fixes for open issues and edge cases:
  - #14: one supplier by construction, because market and vault are merged;
  - edge 3: no fungible wrapper, and per-expiry pools;
  - edge 12: screening is mandatory at onboarding;
  - edge 13: TCPI day and `asOf` are signed and monotonic;
  - defect 28: the generation counter.

**Negative**
- Traffic cost per operation is about 100x the Arbitrum gas cost:
  - US$0.27 for a 4.4 KB transfer up to about US$1.40 for a 23 KB batch item, against a few US cents per lifecycle on L2;
  - affordable at 3.9 bp, and material at 27 bp in the heavy scenario.
- Batch-level failure modes: one bad item aborts a Strict batch. This is mitigated by Lenient mode, off-ledger pre-validation, bisection and quarantine.
- Operational load: 3 Labs validators, 3 KMS vendors, LSU freeze discipline.
- Throughput is bounded by commit latency ("several seconds"), not sub-second.
- PoC holdings use a CIP-56-shaped shim, not the real `splice-api-token-*` DARs. The swap is planned for Phase 1.

**Neutral**
- The Solidity build remains the reference oracle for parity tests. The Python reference model mirrors both.

## 6. Rejected alternatives

| Alternative | Why rejected |
|---|---|
| PLC as base: own LCS synchronizer from day one | USDCx is on the GS, so a split-synchronizer DvP is non-atomic (C6). It also has the 3.8 vs 3.7.x mismatch (C7), the reserve sign error (C16), and no metadata privacy from its cadence (C14). It scored 127. |
| P3 as base | Close second (165). Most of its delivery ideas are grafted. Its security model relied on co-signing that does not gate batches (C3). |
| Wrapper token (EVM-style fungible collateral) | It exists only because Morpho takes ERC-20. It is fungible across expiries, expired units count, and anyone with units can unwrap any receipt (edge 3). Direct pledge of receipts as liens, with per-expiry pools, keeps provenance and partial seizure. Collateral atoms (1e18 per GPU-hour) are preserved, so numbers do not change. |
| Contract keys for capacity or uniqueness | LF 2.3 keys are non-unique, negative lookups are not validated, and Canton 3.7.6 fixed a critical key bug. Use allocator contracts instead (`PassportIndex` plus `CapacityRegistry`). |
| Daml Finance | Not actively developed, and no LF 2.x support statement. CIP-56 is the interop standard. |
| One shared market contract written directly by every user | Contention: every user transaction archives the same contract, causing `LOCAL_VERDICT_LOCKED_CONTRACTS` storms. |
| Fixed 30 to 60 s batch cadence | No privacy benefit (C14), and it adds latency. |
| Reliance on `EnableMultiSynchronizer` or other PV-gated flags | PV37 removes the flag (2026-12-12). |
| BigNumeric for the waterfall | Not stable or serializable for contract fields. The limb kernel is explicit and testable. |
| Docker-based local network | Not available on this Mac. `dpm sandbox --multi-sync` covers the live tier. |

---

## 7. Production topology

### 7.1 Synchronizers

| Synchronizer | Phase | Sequencers (N, f, quorum) | Mediators | Operators | Role |
|---|---|---|---|---|---|
| **Global Synchronizer (MainNet)** | 1 to 3 | N = 13, f = 4, quorum 9 (CantonBFT since the 2026-10-10 LSU) | SV-run mediator group | 13 nodes run by **11 operators** (DA and Cumberland run 2 each) | All Labs value contracts and USDCx DvP. PV36 since 2026-11-07; Splice 0.10.x / Canton 3.7.x. |
| GS TestNet / DevNet | 1 to 2 | per network | per network | SVs | Integration. SDK pins: TestNet and MainNet 3.7.1, DevNet 3.7.3. |
| **labs-shadow** | 1 onward | N = 4, f = 1, quorum 3 (CantonBFT, Apache-2.0, 3.8 bundle) | 3, threshold 2 | Labs, Trustee, Administrator, plus 1 independent | No production value. Benchmarks B1 to B6, DR and LSU rehearsal. |
| **labs-sync** (gated, G3) | 4 | N = 7, f = 2, quorum 5 | 5, threshold 3 | Labs, Trustee, Administrator, custodian, 3 independent (for example two LP-nominated nodes and one auditor-nominated node). Petahour core runs none, to keep separation. | Only once the USDCx admin is hosted natively on it **and** a trigger fires. Parameters: preparation tolerance 1 h, mediatorDeduplicationTimeout 2 h (>= 2x), ledgerTimeRecordTimeTolerance 60 s, confirmationResponseTimeout 10 s, 30-day pruning, and registration as a CIP-0132 RegisteredSynchronizer with a paymaster. |

Quorum is floor(2N/3)+1. CantonBFT has been GA for dedicated synchronizers since 3.5.15 (2026-08-27). Canton 3.8.0 (2026-12-02) makes BFT the only sequencer.

### 7.2 Participants (validators)

| Node | Operator | KMS | Hosts |
|---|---|---|---|
| P-L | Petahour Labs | AWS KMS | labs-ops (Confirmation), labs-batcher (Submission), labs-issuer, labs-curator, labs-m-labs, labs-kyc-officer |
| P-T | Independent trustee | Securosys HSM via Canton KMS Driver | labs-ops (Confirmation), labs-m-trustee, labs-batcher-standby (inactive delegation) |
| P-A | Fund administrator | GCP KMS | labs-ops (Confirmation), labs-m-admin, labs-compliance co-host |
| Counterparty nodes | Each LP, borrower, liquidator or custodian (own validator or custodian-hosted) | their own | their parties. Labs nodes host them at most as Observation. |
| Petahour core node | Petahour (sister entity) | its own | petahour-oracle (TCPI publisher), petahour-registry (passports, attestations), petahour-treasury |

Namespace root keys are kept offline. Each participant uses a different KMS vendor, so one vendor or cloud failure cannot take two of the three hosts.

### 7.3 Parties, hosting and thresholds

| Party | Kind | Hosting / threshold | Acts via | Powers |
|---|---|---|---|---|
| `labs-ops` | Decentralized namespace, owners Labs, Trustee and Administrator (2-of-3) | Confirmation on P-L, P-T, P-A; **threshold 2** | `OpsRules` votes (2-of-3 member parties) or `BatcherDelegation` / `IssuerDelegation` / `ComplianceDelegation` | Signatory of every Labs registry contract (pool, positions, holdings, receipts, configs). **Cannot submit.** Its power is exactly the union of choices reachable from those delegations and `OpsRules`. |
| `labs-batcher` | Local | P-L (Submission); standby on P-T is enabled by a 2-of-3 vote | `BatcherDelegation.Batch_Apply` | Apply ordered batches of user intents. Cannot fabricate outcomes, because they are computed in Daml. |
| `labs-issuer` | Local | P-L | `IssuerDelegation` | Approve receipt mint requests. Capacity, attestation, KYC and bailment checks run on-ledger. |
| `labs-curator` | Local | P-L | Signs `PoolIntent` curator ops | Allocate and deallocate between vault idle and market (CURATOR_ROLE parity). |
| `labs-compliance` | Decentralized 2-of-3 (Labs compliance, Trustee, Administrator) | P-L, P-T, P-A, threshold 2 | `ComplianceDelegation` to `labs-kyc-officer`; unfreeze needs a 2-of-3 vote | Issue and renew `LabsMember` credentials only against a provider `ScreeningResult` that is CLEAR. Maintain `FreezeList`. |
| `labs-treasury` | **External party**, 2-of-3 HSM keys (PartyToKeyMapping threshold 2) | Signs via interactive submission | Co-signer policy engine (amount and recipient allow-lists, licence-cleared check, velocity limits) | Signs Treasury intents: co-invest, withdraw, redeem co-invest. The policy gates only transactions submitted as this party. |
| `petahour-oracle` | Petahour core | Petahour node | `TcpiFeed_Publish` | Publishes rounds carrying 2-of-3 federation signatures. **Cannot forge prices**, because signatures are verified in the choice and in `ensure`. |
| `petahour-treasury` | Petahour core | Petahour node | `PoolIntent` PayLicence, or `ForceSweep` escape | Collect the licence. Holds **no** role at Labs (separation as in `test_feesCreateNoRoleBetweenTheEntities`). |
| Members (LP, borrower, liquidator, host) | Local or external | Own or custodian validator | `IntentFactory_Submit`, receipt and holding choices | Their own positions and holdings only. |
| `custodian` | Warehouse bailee | Own node | `BailmentRecord`, `ReserveAttestation` | Attests bailment and reserves. |
| `usdcx-admin` | Cash registry (MockUsdcx in PoC; `decentralized-usdc-interchain-rep::12208115...` on MainNet) | Registry node (sidebox in sandbox) | Registry choices | Mint and burn via xReserve (utility-bridge-v0 0.1.6). |

**Bootstrap.**
1. Create `labs-ops` single-hosted on P-L at threshold 1.
2. Create `OpsRules`, the delegations, `PassportIndex`, `FreezeList` and the configuration contracts.
3. Re-host `labs-ops` on P-T and P-A and raise the threshold to 2 through 2-of-3 namespace topology transactions. Record this in the runbook.
4. From then on, no single node can act as labs-ops.

### 7.4 Custody

| Asset | Custody model |
|---|---|
| Cash: pool, Labs treasury book | USDCx holdings owned by `labs-ops`, so spending needs a labs-ops code path. The pool's tracked total is checked against the holdings at the end of each batch. A daily `ReserveAttestation` comes from the registry or custodian. |
| GPU receipts | `WarehouseReceipt` signed by `labs-ops` (registry) and the owner. The custodian is an observer, and the bailment hash is tied to a custodian-signed `BailmentRecord`. Pledged receipts become `PledgedReceipt` liens, splittable for partial seizure. |
| Tranche shares | `TrancheHolding` signed by `labs-ops` and the holder. Curator fee shares are a book entry inside the pool (treasury book), redeemable by anyone (parity with `collectCuratorFees`). |
| Labs' own money | `TreasuryLedger` cash, withdrawable only by `labs-treasury` after the licence is cleared (`LicenceUnpaid`). |

### 7.5 Cash leg and interop

- **MainNet:** USDCx on the GS. Mint and burn go through Circle xReserve. Ethereum finality takes 13 to 15 minutes before a mint.
- **TestNet:** Sepolia xReserve `0x008888878f94C0d87defdf0B07f46B93C1934442`, Sepolia USDC `0x1c7D4B196Cb0C7B01d743Fbc6116a902379C7238`. The Canton-side domain ID is 10001 (C15). The TestNet USDCx admin is `::122049e2...`.
- **Inbound** (deposit, repay, liquidation repay, donate) uses a CIP-56 **Allocation** with mandatory `settleBefore`, executed inside the batch with authority chained from the user's intent. Any remainder (repay-all, liquidation) is refunded by a preapproved transfer.
- **Outbound** (borrow proceeds, redemptions, licence, treasury withdrawal) uses a one-step **preapproved transfer** to the receiver's `TransferPreapproval`: 4,448 B against 8,554 B for propose/accept.
- **Reassignment** is used only to move non-pooled artefacts. The PoC demonstrates it on synchronizer-1 to synchronizer-2: unassign, an in-flight inactive window, then assign; measured 0.71 s locally. **R1:** a pool's value-bearing contracts (ledger, positions, holdings, pledged receipts, cash) live on one synchronizer.
- **Cross-ledger signatures:** a TCPI round can carry an EIP-712-digest signature set (keccak), verified with `secp256k1WithEcdsaOnly`, so EVM mirrors can reuse prints. The fallback is dual-signing.

### 7.6 Operations around LSUs and upgrades

| Date (UTC) | Event | Labs action |
|---|---|---|
| 2026-12-07 | GS scheduled upgrade to Splice 0.10.5 (Canton 3.7.6, urgent security patch including the key bug fix) | No MainNet footprint yet. Track it. |
| 2026-12-11 14:00 to after LSU on 2026-12-12 | **PV37 topology freeze and LSU.** Removes EnableMultiSynchronizer. | No topology changes, party hosting or DAR vetting on DevNet/TestNet. PoC work is local only. |
| 2027-01-18 | Splice 0.11 on MainNet | Re-run DevNet smoke tests. Check CIP-56 DAR versions. |
| 2027-02-05 to 2027-02-06 | **PV38 freeze and LSU** | Drain intents and stop the batcher 2 h before the freeze. No topology changes. After the LSU: check package vetting, run the smoke batch, then resume. |

The runbook procedure is in BUILD_SPEC (g). In order:
1. Pause new intents (`OpsRules` vote sets `IntentFactory.paused`).
2. Drain the queue.
3. Stop the batcher.
4. Snapshot the PQS.
5. Verify `labs-ops` hosting threshold and keys.
6. After the LSU, run `POST /v2/dars/validate` and the package-vetting listing.
7. Run a 1-item smoke batch.
8. Unpause.

Package upgrades go through `dpm upgrade-check` and a 2-of-3 `OpsRules` vote. Each of the three participants vets independently.

---

## 8. Security controls

| ID | Threat | Control | Enforced in | Verified by |
|---|---|---|---|---|
| SC-01 | One Labs key or node compromised | `labs-ops` decentralized namespace 2-of-3, confirmation threshold 2, 3 KMS vendors | Topology and KMS | pytest test_sim_confirmation; notebook N36; B5; runbook check |
| SC-02 | Batcher compromised or buggy | Narrow `BatcherDelegation` (one choice). Outcomes computed in Daml. Ledger-enforced order. Rejections carry on-ledger-computed error ids. Delegation revocable by a 2-of-3 vote; standby batcher on P-T. | Daml | T-BATCH-02..11, T-LEND-17, T-ESC-* |
| SC-03 | Censorship by omission | Intent deadlines. Escape lanes (settle, direct repay, ForceSweep, cancel) open when `lastBatchAt + grace < now`. | Daml | T-ESC-01..05 |
| SC-04 | Oracle manipulation or forged print | Checks in the publish choice and in `ensure`:<br>- 2-of-3 secp256k1 DER signatures, verified on-ledger;<br>- `keysetHash` pinned in `OracleConfig`;<br>- domain-separated message (universe, index, day, signed asOf, emergency, keyset);<br>- 25% deviation limit unless a signed emergency flag;<br>- strictly increasing day and asOf;<br>- staleness 2 d, fail-closed via `isLedgerTimeLE (asOf + 2d)`. | Daml | T-ORA-01..14 |
| SC-05 | Signature replay | Domain separation plus a monotonic day and asOf per feed. Signer indexes strictly ascending, so there are no duplicates. | Daml | T-ORA-02, T-ORA-04, T-ORA-09 |
| SC-06 | Forged or stale attestation | `PodAttestation` 2-of-3 signed. Nonce = keccak(teeKey \|\| issuedAt \|\| random). `issuedAt` strictly increasing per passport. Hardened mode requires freshness <= 1 h at mint. | Daml and mock NRAS | T-ATT-01..05, T-RCP-14, pytest test_mocks_attestation |
| SC-07 | Over-pledging physical capacity | `CapacityRegistry` per passport (allocator, not keys): available = gpuCount x secondsLeft / 3600 - encumbered. | Daml | T-RCP-07..09, T-RCP-11..13 |
| SC-08 | Sanctioned or retail participant | Mandatory screening (fixes edge 12). Credential only after a CLEAR `ScreeningResult`. `FreezeList` is checked in every batch. Eligibility is required for deposit, borrow, post, withdraw-collateral, liquidate and receipt or holding transfers. | Daml and mock KYC | T-KYC-01..06, T-LEND-08, T-LEND-16, T-RCP-03, T-RCP-04 |
| SC-09 | Privacy leakage | Per-borrower `LoanPosition`, per-holder `TrancheHolding`, minimal observers, no PII (caseRef = sha256 prefix), read models per party | Daml data model | pytest test_sim_privacy; notebook N39 (simulator) and N50 (live ACS) |
| SC-10 | Rounding exploitation or overflow | Exact atom kernel. Floor for user credit, ceil for user debit (Solidity parity). Virtual shares 1e6. Explicit `MathOverflow` / `MathDomain`. | Daml `Labs.Math` | T-MATH-01..10 |
| SC-11 | First-loss exit ahead of a known loss (issue #3) | Hardened mode: FL redemptions are refused while any `LiquidationOpportunity` is open or a price is in emergency. Parity mode mirrors Solidity. | Daml (mode flag) | T-HARD-02 |
| SC-12 | Settle-timing gaming (issue #13) | Hardened mode: `SettleSchedule` limits voluntary settles to payment dates. Settles embedded in deposits and withdrawals still run (parity). | Daml (mode flag) | T-HARD-03 |
| SC-13 | Vault charged for other suppliers' bad debt (issue #14) | Market and vault merged in `PoolLedger`, so the vault is the only supplier by construction | Daml | T-LEND-10, T-LEND-11, T-FLY-13, T-PAR-* |
| SC-14 | Expired collateral still counted (edge 3) | Hardened mode values expired pledged receipts at 0. Per-expiry pools. | Daml (mode flag) | T-HARD-01 |
| SC-15 | Contention or DoS through intent spam | Per batch, at most `maxPerRequester` (5) items per requester; the excess is soft-rejected with `labs/IntentQuotaExceeded` (Daml, ledger-checked). Off-ledger per-party quota and rate limit at the Labs registry API and batcher (no hot on-ledger counter). Batch capped by items (100) and bytes. Repeat offenders quarantined by the batcher and can be frozen by compliance. | Daml and batcher | T-BATCH-10, pytest test_batcher |
| SC-16 | Sequencer faults | GS f = 4 of 13 (11 operators; correlated). labs-shadow f = 1 and labs-sync f = 2, rehearsed in B5. | Synchronizer | B5; sim BFT tests |
| SC-17 | Malicious package upgrade | Vetting by each of the 3 participants. `dpm upgrade-check`. `POST /v2/dars/validate`. 2-of-3 `OpsRules` vote. | Ops and topology | Runbook |
| SC-18 | Traffic exhaustion | Pre-funded traffic. Top-up when balance < 3 days of usage. Alerts on `paidTrafficCost` anomalies. | Ops | Runbook |
| SC-19 | Stale price blocks liquidations | Emergency print path (2-of-3 signed). Labs desk backstop bid. A monitor alerts at 24 h of age. | Daml and ops | T-ORA-05, T-S6, pytest test_monitor_liquidator, notebook N30-N31, B4 |
| SC-20 | Duplicate batch submission | `commandId = sha256(poolId \| batchSeq)` plus an `expectedSeq` check in Daml | Daml and client | T-BATCH-03, pytest test_batcher |
| SC-21 | Treasury outflow ahead of the licence | `LicenceUnpaid(due)` precondition on co-invest and withdraw. External-party policy engine. | Daml and policy | T-FEE-23, T-FEE-24, T-FLY-37 |
| SC-22 | Reserve shortfall | End-of-batch check that holdings equal tracked pool cash. Pool cash >= idle + tSA - tBA. Daily `ReserveAttestation`. | Daml | T-RES-01 (after every batch), T-CASH-01..05 |
| SC-23 | Reassignment stall | R1 (no value split). Runbook for repair. Simulator stall scenario. | Ops | pytest test_sim_reassign; notebook N42-N43 |
| SC-24 | Audit-trail loss | Participant audit logs and PQS retained 7 years. **Never disable logging of our own actions.** | Ops | Runbook |
| SC-25 | Ledger-time manipulation by submitter | `batchTime` argument bounded by `isLedgerTimeGE batchTime && isLedgerTimeLT (batchTime + 60s)`, with `batchTime >= lastBatchAt`. ledgerTimeRecordTimeTolerance 60 s. | Daml and synchronizer | T-TIME-01..04, T-BATCH-04, T-BATCH-05 |

---

## 9. Throughput and cost model

### 9.1 Anchors (measured or documented)

| Quantity | Value | Source date |
|---|---|---|
| Preapproved CC transfer | 4,448 B | research verified 2026-12-06 |
| Propose + accept transfer | 8,554 B (+92%) | same |
| MainNet-shaped CC transfer | about 8.4 KB | same |
| MainNet transaction size p50 / p99 | 35.5 KB / 57.5 KB | same |
| Traffic price | US$60/MB, i.e. US$0.06/KB | GS docs, 2026 |
| Free tier | 200,000 B per 20 min (not 400k) | same |
| Minimum top-up | 200,000 B = US$12 | same |
| Read-vs-write factor | 4 bp per recipient | same |
| Confirmation responses | free since 2026-03-02 | same |
| GS caps | 50 TPS global, 20 TPS per client; 2,000 kbps global, 880 kbps per client. TM2 (100 TPS) still open. | same |
| Observed GS load | about 26 TPS average, Q2 2026 (secondary source) | same |

### 9.2 Model

`bytes(batch) = F + B x v`, where:
- F is about 20 KB: the PoolLedger archive and create (lean hot state), the delegation exercise, the feed and config fetches, and the envelope;
- v is 6 to 15 KB per item: the intent archive, position or holding update, allocation execution with the registry admin as informee, and the payout.

| B (items) | Batch bytes | Seconds of the 880 kbps per-client budget |
|---|---|---|
| 10 | 80 to 170 KB | 0.7 to 1.5 |
| 50 | **320 to 770 KB** | 2.9 to 7.0 |
| 100 | 620 KB to 1.5 MB | 5.6 to 13.8 |

The batch cap is 300 KB by default, set adaptively. The per-client bandwidth cap, not the TPS cap, bounds batch size.

### 9.3 Annual cost at the 2031 book (about US$80M of loans)

Assumptions: Scenario L ("lean") uses preapproved payouts, B about 50 and a daily settle. Scenario H ("heavy") uses propose/accept payouts, B about 10, hourly settles and twice the rolls.

| Operation class | L count/yr | L bytes/op | H count/yr | H bytes/op |
|---|---|---|---|---|
| TCPI publish (2-of-3 signatures) | 365 | 6,000 | 1,460 | 9,000 |
| Settle and licence sweep | 365 | 9,000 | 8,760 | 12,000 |
| Borrow / repay / roll | 24,000 | 17,000 | 120,000 | 23,000 |
| Collateral post / withdraw | 4,000 | 15,000 | 20,000 | 22,000 |
| Receipt mint (request and approve) | 2,000 | 14,000 | 10,000 | 20,000 |
| LP deposit / redeem | 600 | 15,000 | 2,400 | 24,000 |
| KYC credential issue / renew | 300 | 8,554 | 1,000 | 12,000 |
| Liquidation (standing bid) | 50 | 20,000 | 500 | 40,000 |
| Proof-of-reserve attestation | 365 | 4,448 | 8,760 | 6,000 |
| **Total** | **32,045 ops, 516 MB** | 16.1 KB avg | **172,880 ops, 3.66 GB** | 21.2 KB avg |
| **Cost** | **US$30,940 = 3.9 bp** | | **US$219,625 = 27 bp** | |

How to read this:
- L is affordable.
- H exceeds the 10 bp licence, so it is **material** (C11). The levers that keep Labs in L are preapproval, batching, the lean hot state and daily settles.
- At around 0.001 to 0.006 ops/s, the free tier (200 KB per 20 min) covers about 13 lean ops an hour for the users, not for the batcher (C12).
- EVM comparison (S6 gas):
  - Arbitrum: mint 228,123 + wrap 130,238 + post 76,400 + borrow 204,428 + repay 74,866 is about 714k gas for one loan lifecycle, a few US cents.
  - Canton: about 60 to 90 KB per lifecycle, US$3.6 to US$5.4.

  Canton buys privacy, deterministic finality, atomic DvP with USDCx and institutional controls at about 100x the per-op cost.

### 9.4 Contention strategy

1. **Single writer per pool.** Only `Batch_Apply` and the escape lanes archive `PoolLedger`, `TreasuryLedger` and the satellites.
2. **Per-user state is separate.** One `LoanPosition` per borrower position and one `TrancheHolding` per holding (UTXO). Users write their own intents, so users never contend.
3. **Read-mostly shared data is fetched, not archived:** `TcpiFeed`, `OracleConfig`, `PoolConfig`, `FreezeList`. A publish between preparation and commit causes one retry a day.
4. **Batches run back to back,** with adaptive K: start at 50, halve on bytes above the cap or a timeout, double on success, and cap at 100.
5. **Priority batches for liquidations:** class 1 only, K about 100, standing bids.
6. **Retry map:**
   - `LOCAL_VERDICT_LOCKED_CONTRACTS`, `SEQUENCER_OVERLOADED`, `PARTICIPANT_BACKPRESSURE`: exponential backoff from 250 ms, factor 2, capped at 8 s, with jitter;
   - `CONTRACT_NOT_FOUND` / inactive: drop the stale reference, bisect, quarantine the offender;
   - a duplicate command means the batch already committed: read `batchSeq`;
   - ledger time out of bounds: re-stamp `batchTime`;
   - a disclosed contract on the wrong synchronizer: refresh the disclosure.
7. **Pool sharding** by (SKU, expiry bucket) parallelises batchers when one pool's commit latency binds.

### 9.5 Benchmark plan

| ID | Where | What | Gate |
|---|---|---|---|
| B1 | labs-shadow: 4-node CantonBFT from the canton-open-source 3.8 bundle, 3 participants | Batch commit latency p50/p99 for B = 1, 10, 50, 100, and serialized bytes per item class | Bytes within **±30%** of the model calibrated on the 4,448 B anchor, otherwise re-fit the model before Phase 2 |
| B2 | DevNet (3.7.3) | `paidTrafficCost` per op class against the model | ±30% |
| B3 | labs-shadow | 200 concurrent users, 10k intents: intent-to-commit p50/p99, locked-contract rate | Locked-contract rate about 0 with a single batcher; p99 < 3x p50 |
| B4 | labs-shadow | 40% crash, 500 positions, standing bids, K = 100 | All liquidations committed in < 15 min; bad debt lands in the same transactions |
| B5 | labs-shadow | Fault injection: 1 of 4 sequencers down (live); 2 down (halt, safe); P-T down (live at threshold 2); P-T malicious plus P-A down (halt, safe) | Matches the simulator's predictions |
| B6 | labs-shadow, then DevNet | LSU rehearsal for PV37/PV38-style upgrades, package vetting, resume | Downtime < 2 h; no lost intents |

---

## 10. Research facts relied on (with dates)

| Fact | Date or as-of |
|---|---|
| GS on PV36 since the 2026-11-07 LSU; Splice 0.10.x, Canton 3.7.x. Splice 0.10.5 = Canton 3.7.6 (urgent security patch, includes the critical key bug fix). GS upgrade scheduled for 2026-12-07. | verified 2026-12-06 |
| PV37 LSU on 2026-12-12; topology freeze from 2026-12-11 09:00 ET (14:00 UTC); removes EnableMultiSynchronizer | announced; verified 2026-12-06 |
| Splice 0.11 on MainNet 2027-01-18; PV38 LSU 2027-02-06 with freeze on 2027-02-05 | same |
| Canton 3.8.0 released 2026-12-02; BFT is the only sequencer | release notes |
| CantonBFT on the GS since the 2026-10-10 LSU; GA for dedicated synchronizers since 3.5.15 (2026-08-27), Apache-2.0 | release notes |
| BFT quorum floor(2N/3)+1: N = 13 gives f = 4, q = 9; N = 7 gives f = 2, q = 5; N = 4 gives f = 1, q = 3 | protocol docs |
| 13 GS sequencer nodes, 11 distinct operators | SV list as of 2026-12 |
| Traffic US$60/MB; free 200,000 B per 20 min; minTopup 200,000 B; 4 bp per recipient; confirmations free since 2026-03-02 | GS docs, 2026 |
| 4,448 B preapproved and 8,554 B propose/accept transfers; MainNet p50 35.5 KB, p99 57.5 KB | measurements cited in research, 2026-12 |
| CIP-0129 approved 2026-10-23 and CIP-0132 approved 2026-11-24: dedicated synchronizers burn at list price from about Q1 2027 (described as an "ambitious estimate") via a RegisteredSynchronizer with a paymaster; Phase 2 about Q3 2027 needs another CIP. "No free traffic on a dSync" is low confidence. | CIP texts |
| LF 2.3 is the default from 3.6.1; keys are non-unique and negative lookups are not validated; LF 2.4 external calls need PV36+ | Daml docs |
| `DA.Crypto.Text` provides sha256, keccak256, secp256k1, secp256k1WithEcdsaOnly, secp256k1WithValidation, and `toHex` for Text (checked in daml-stdlib 3.7.4, LF 2.3, on 2026-12-07). DER signatures, SPKI keys. No P-384. | local stdlib source |
| Numeric: 38 digits; `*` and `/` round half-even; `cast` fails on precision loss; `shift` moves the decimal point exactly; Int is 64-bit | local stdlib source 2026-12-07 |
| `isLedgerTimeLT/LE/GT/GE`, `assertWithinDeadline` in DA.Time / DA.Assert (LF 2.3) | local stdlib source 2026-12-07 |
| ledgerTimeRecordTimeTolerance 60 s; preparationTimeRecordTimeTolerance 24 h; mediatorDeduplicationTimeout 48 h (>= 2x) | synchronizer parameter docs |
| CIP-56: Allocation_ExecuteTransfer controllers are executor, sender and receiver; a V2 committed allocation with no settlementDeadline can never be withdrawn; CC maxTTL 90 days | CIP-56, Splice docs |
| A transaction runs on one synchronizer; a disclosed contract's synchronizer_id is prescriptive | Ledger API docs |
| USDCx: MainNet admin `decentralized-usdc-interchain-rep::12208115...`, TestNet `::122049e2...`; utility-bridge-v0 0.1.6; Sepolia xReserve and USDC addresses as above; Ethereum finality 13 to 15 min | Circle / Canton docs, 2026 |
| SDK 3.7.5 is the latest installer; networks pin 3.7.1 (TestNet, MainNet) and 3.7.3 (DevNet); JSON API v2 on 6864 by default; template ids `#pkg:Mod:Ent`; JDK 21 recommended (JDK 25 works with warnings); damlc 3.7.4 is x86_64 and needs Rosetta on Apple Silicon | local probe 2026-12-07 |
| Local `dpm sandbox --multi-sync`: participants sandbox (7575; sync 1 and 2), pebblebox (7864; 1 and 2), sidebox (8864; **sync 2 only**); no static time over JSON; reassignment measured at 0.71 s | local probe 2026-12-07 |
| Solidity pins (3,091,200; 1,932e6; 10,108 and 12.00; 12,397,906; 0.20 and 0.50; 2,185/646/2,569 bps; 13.06%; S6) | PoC files 2026-11-07/08 |
| Mutation regression list: 82 mutants in total. 56 are Labs-related: ComputeCreditVault 41, LabsTreasury 8, IsolatedLendingMarket 4, TCPIPriceAdapter 1, GPUWarehouseReceipt 1, plus MemberRegistry "frozen wallets stay eligible". 10 core mutants also apply. The 41 named Labs behaviours form the Daml gate; pin the exact list from `docs/sample-output/mutation_results.json` before enforcing. | test report 2026-11-07 |

## 11. Gates

| Gate | Condition | Earliest |
|---|---|---|
| G0 | PoC acceptance checklist (BUILD_SPEC h) green | 2027-01-15 |
| G1 | External Daml audit closed; mutation bar met; B1 and B2 within ±30% | 2027-04 |
| G2 | Legal: entity jurisdiction (Switzerland or Cayman/BVI with a Delaware SPV); Taiwan VASA opinion (in force Q1 2027 at the earliest); UCC Art. 7 bailment template | 2027-04 |
| G3 | USDCx admin hosted natively on labs-sync **and** one trigger: > 5 TPS for 7 days, privacy demand, Phase-2 price, or GS SLA breach | not before Q3 2027 |
| G4 | Ops readiness: 3 validators, 3 KMS vendors, runbook drills (B5, B6), on-call | 2027-06 |

## 12. Open decisions (owner: project owner)

1. Parity mode or hardened mode as the production default. The recommendation is hardened, with parity kept for regression only.
2. Minimum first-loss ratio. Not enforced in Solidity (issue #3); the recommendation is to enforce 13% at borrow time in hardened mode.
3. Fixed payment dates for settle (issue #13): monthly or quarterly.
4. Whether Petahour core runs a labs-sync node. The recommendation is no, for separation.
5. Trustee and Administrator identities (P-T, P-A operators) and their KMS vendors.
6. Accept the about 100x per-op cost against L2, or limit on-ledger operations (for example monthly rolls only).
7. Whether to buy GS traffic directly or through a validator's paymaster.
8. Separate cap table or subsidiary for Labs. Code must not contradict either.
