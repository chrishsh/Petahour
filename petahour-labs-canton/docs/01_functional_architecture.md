# 01 Functional architecture

This document says **who does what** in Petahour Labs on Canton, and which flows carry money and which carry only information. It is the first of the architecture set (see [README](README.md) for the reading order). The technical view is in [02](02_technical_architecture.md).

Petahour Labs is the lending sister entity of the Petahour compute exchange. Lenders put USDCx into a pool. Borrowers (GPU hosts) pledge warehouse receipts for GPU-hours and borrow against them at a 62.5% loan-to-value and a 12% APR. The pool is split into a senior tranche and a first-loss tranche. A curator earns a performance fee above a high-water mark, and Petahour earns a licence of 10 bp a year on loan-seconds. The behaviour is an exact port of the Solidity PoC (`petahour-poc/contracts/labs`), to the atom, and is mapped function by function in [10](10_evm_to_canton_mapping.md).

## Two planes, drawn separately

The diagram has two subgraphs on purpose.

- **Plane A, money.** Thick arrows. Only two kinds of value move: **USDCx cash** and **pledged GPU-hour collateral** (a `PledgedReceipt` lien per position). Every arrow is a transfer that changes who owns a holding or a receipt. Cash always moves by a CIP-56 style `Allocation` inbound (the user locks, the batch executes) or a **preapproved transfer** outbound (one step, 4,448 B instead of 8,554 B for propose and accept).
- **Plane B, information.** Dotted arrows. Credentials, screening results, attestations, prices and read models. Nothing in this plane moves value. It decides **whether** a money arrow is allowed (eligibility, capacity, price, freshness) and tells outsiders what happened (snapshots, opportunities).

The two planes meet in one place: the single-writer batch (`PoolLedger_ApplyBatch`). It reads the information plane (credentials at `batchTime`, the oracle quote, the freeze list) and writes the money plane (cash, collateral, shares) in one atomic Daml transaction. Money never moves because of an off-ledger message alone.

Mermaid source: [diagrams/functional.mmd](diagrams/functional.mmd) (embedded verbatim below). Render with any Mermaid 10+ viewer; the GitHub markdown preview renders it directly.

```mermaid
%% Petahour Labs on Canton - functional architecture (embedded in docs/01_functional_architecture.md).
%% Two planes are drawn separately: A = money (thick arrows), B = information (dotted arrows).
%% Edge tags C1..C10 refer to the capability list in the legend and in the doc.
flowchart TB
  subgraph LEGEND["Capabilities"]
    direction LR
    cap["C1 onboard | C2 attest | C3 issue receipts | C4 price | C5 lend<br/>C6 accrue | C7 settle | C8 distribute | C9 liquidate | C10 pay the licence<br/>thick arrow = value moves (USDCx or GPU-hour collateral), dotted arrow = data only"]
  end

  subgraph MONEY["A. MONEY PLANE - USDCx cash and pledged GPU-hour collateral, all on the Global Synchronizer"]
    direction LR
    m_slp["Senior LPs<br/>(TrancheHolding SR)"]
    m_flp["First-loss LPs<br/>(TrancheHolding JR)"]
    m_bor["Borrowers<br/>(GPU hosts)"]
    m_liq["Liquidators and<br/>Labs desk backstop"]
    m_cur["Curator<br/>(labs-curator)"]
    m_lt["Labs treasury<br/>(external party, HSM 2-of-3)"]
    m_ph["Petahour treasury<br/>(licence receiver)"]
    m_usdc["USDCx registry<br/>(usdcx-admin)"]
    m_xr["Circle xReserve<br/>(USDC on Ethereum)"]
    subgraph m_labs["Petahour Labs pool - owned by labs-ops (2-of-3), written only by the single-writer batch"]
      direction TB
      m_pool["PoolLedger cash<br/>vault idle + market cash"]
      m_col["Pledged receipts<br/>(PledgedReceipt liens per position)"]
      m_tre["TreasuryLedger<br/>(Labs treasury book)"]
    end
    m_slp ==>|"C5 deposit (CIP-56 Allocation)"| m_pool
    m_pool ==>|"C8 withdraw / redeem (preapproved transfer)"| m_slp
    m_flp ==>|"C5 first-loss deposit (Allocation)"| m_pool
    m_pool ==>|"C8 first-loss withdraw / redeem"| m_flp
    m_bor ==>|"C5 post receipts (direct pledge, no wrapper)"| m_col
    m_col ==>|"C5 release on withdraw-collateral"| m_bor
    m_pool ==>|"C5 borrow proceeds minus fee (preapproved)"| m_bor
    m_bor ==>|"C5 repay (Allocation, refund of excess)"| m_pool
    m_pool ==>|"C5 origination 0.5% on growth"| m_tre
    m_pool ==>|"C7 curator fee 10% above HWM (shares, then cash)"| m_tre
    m_cur ==>|"C5 allocate / deallocate: idle to market and back"| m_pool
    m_liq ==>|"C9 repay at discount (Allocation or StandingBid lock)"| m_pool
    m_col ==>|"C9 seized receipts (FIFO by expiry)"| m_liq
    m_tre ==>|"C8 co-invest 25% of first-loss"| m_pool
    m_pool ==>|"C8 redeem co-investment"| m_tre
    m_lt ==>|"fund the treasury book"| m_tre
    m_tre ==>|"withdraw, licence cleared first"| m_lt
    m_tre ==>|"C10 licence 10 bp a year on loan-seconds"| m_ph
    m_xr ==>|"mint USDCx after 13-15 min Ethereum finality"| m_usdc
    m_usdc ==>|"burn and release USDC"| m_xr
    m_usdc ==>|"admin co-signs every USDCx holding"| m_pool
  end

  subgraph INFO["B. INFORMATION PLANE - credentials, attestations, prices and read models (no value moves)"]
    direction LR
    i_users["LPs, borrowers,<br/>liquidators"]
    i_kyc["KYC / sanctions<br/>provider"]
    i_comp["labs-compliance 2-of-3<br/>and labs-kyc-officer"]
    i_nras["NVIDIA NRAS<br/>(ES384 EAT)"]
    i_fed["TCPI federation 2-of-3<br/>fed_petahour, fed_nchc, fed_odm"]
    i_reg["petahour-registry<br/>passports and PodAttestations"]
    i_ora["petahour-oracle<br/>TcpiFeed and TcpiRound"]
    i_cust["Custodian<br/>(warehouse bailee)"]
    i_iss["labs-issuer<br/>(IssuerDelegation)"]
    i_mon["Monitors on P-L and P-T<br/>(PQS read models)"]
    i_ph["Petahour<br/>(licence receiver)"]
    i_aud["Auditors and<br/>snapshot readers"]
    subgraph i_labs["Petahour Labs ledger state (signatory labs-ops)"]
      direction TB
      i_cred["LabsMember credentials<br/>and FreezeList"]
      i_cfg["OracleConfig<br/>84% haircut, 2-day fail-closed"]
      i_cap["CapacityRegistry and<br/>WarehouseReceipts"]
      i_book["PoolLedger, LoanPositions,<br/>TrancheHoldings, PoolIntents"]
      i_snap["PoolSnapshot, LicenceLedger,<br/>CuratorFeeLedger"]
    end
    i_users -.->|"C1 screening request (names stay off-ledger)"| i_kyc
    i_kyc -.->|"C1 ScreeningResult: caseRef, country, class, flags"| i_comp
    i_comp -.->|"C1 issue, renew, freeze, unfreeze (2-of-3)"| i_cred
    i_nras -.->|"C2 EAT verified off-ledger"| i_fed
    i_fed -.->|"C2 2-of-3 signed attestation"| i_reg
    i_fed -.->|"C4 2-of-3 signed TCPI print"| i_ora
    i_reg -.->|"C3 passport and attestation (read only)"| i_iss
    i_cust -.->|"C3 BailmentRecord (UCC Art. 7 hash)"| i_iss
    i_iss -.->|"C3 approve mint: capacity, attestation, KYC, bailment"| i_cap
    i_ora -.->|"C4 feed read by the adapter"| i_cfg
    i_cfg -.->|"C4 quote: price36, 3,091,200 atoms per GPU-hour at 3.68"| i_book
    i_cred -.->|"C1 eligibility re-checked at batchTime"| i_book
    i_users -.->|"C5 intents via IntentFactory_Submit"| i_book
    i_book -.->|"C6 lazy accrual on market-mutating items"| i_book
    i_book -.->|"C7 settle refreshes satellites"| i_snap
    i_book -.->|"C9 positions via readAs labs-ops"| i_mon
    i_mon -.->|"C9 LiquidationOpportunity (no position data)"| i_users
    i_snap -.->|"C10 LicenceLedger (observer)"| i_ph
    i_snap -.->|"PoolSnapshot (observer)"| i_aud
    i_cust -.->|"daily ReserveAttestation"| i_aud
  end

  LEGEND ~~~ MONEY
  MONEY ~~~ INFO
```

## Actors

| Actor | Party or system | Role | Plane |
|---|---|---|---|
| Senior LPs | member parties, `TrancheHolding` SR | Deposit USDCx for senior shares; the senior hurdle is 8% a year, and the market pays 12% APR to the pool | A (cash), B (credential) |
| First-loss LPs | member parties, `TrancheHolding` JR | Take the first losses and the excess above the senior hurdle; exit only by generation-safe withdraw | A, B |
| Borrowers (GPU hosts) | member parties, `LoanPosition` | Mint receipts against attested capacity, pledge them directly, borrow USDCx, repay | A, B |
| Curator | `labs-curator` | Allocates and deallocates between vault idle cash and the lending market; earns 10% above the high-water mark | A |
| Labs treasury | `labs-treasury`, external party with 2-of-3 HSM keys | Holds Labs' own book (`TreasuryLedger`), co-invests 25% of first-loss, withdraws only after the licence is cleared | A |
| Labs ops (2-of-3) | `labs-ops`, decentralized namespace of Labs, Trustee, Administrator | Signatory of every registry contract. Acts only through `OpsRules` votes or narrow delegations. Never submits directly (threshold 2) | A, B |
| Petahour | `petahour-oracle`, `petahour-registry`, `petahour-treasury` | Publishes the TCPI index, keeps passports and attestations, receives the licence. Holds no Labs role | A (licence), B |
| TCPI federation | three signers (`fed_petahour`, `fed_nchc`, `fed_odm`) | 2-of-3 secp256k1 signatures on prices and attestations, verified on-ledger | B |
| Custodian | warehouse bailee node | Signs `BailmentRecord` (UCC Art. 7 hash) and the daily `ReserveAttestation` | B |
| KYC provider | screening party | Issues a `ScreeningResult` with a case reference only, never names | B |
| Compliance | `labs-compliance` (2-of-3), `labs-kyc-officer` | Issues, renews and freezes `LabsMember` credentials; unfreeze needs a 2-of-3 vote | B |
| Liquidators and the Labs desk | member parties, `labs-desk` | Repay debt at the liquidation incentive and receive receipts; the desk keeps a backstop standing bid that fills last | A, B |
| USDCx registry | `usdcx-admin` (MockUsdcx in the PoC) | Co-signs every cash holding; mints and burns against Circle xReserve | A |
| Monitors | two PQS-based monitors on P-L and P-T | Read positions, flag unhealthy ones with a verifiable `Monitor_Flag` | B |
| Auditors | snapshot readers | Read `PoolSnapshot` and `ReserveAttestation` only | B |

## Capabilities

| Id | Capability | What happens | Money-plane arrows | Information-plane arrows | Main errors |
|---|---|---|---|---|---|
| C1 | Onboard | Screening, credential issue, renewal, freeze. A credential is created only for a CLEAR institutional result. The freeze list is checked in every batch | none | request to the provider, `ScreeningResult`, `Compliance_Issue`, eligibility re-check at `batchTime` | `labs/ScreeningNotClear`, `labs/InstitutionalOnly`, `labs/FrozenParty`, `labs/NotEligible` |
| C2 | Attest | NRAS EAT is verified off-ledger by the federation, which signs a `PodAttestation` 2-of-3. `issuedAt` is strictly increasing per passport | none | NRAS to federation to registry | `labs/AttestationReplay`, `labs/BadValidity`, `labs/QuorumNotMet` |
| C3 | Issue receipts | The host requests a mint; the issuer delegation approves it after capacity, attestation, KYC and bailment checks; a `WarehouseReceipt` is created | none (a receipt is created, not transferred) | passport, attestation, bailment into `Issuer_ApproveMint` | `labs/BadExpiry`, `labs/NotAttested`, `labs/SkuMismatch`, `labs/ExceedsPhysicalCapacity`, `labs/BailmentMismatch` |
| C4 | Price | Federation signs the daily TCPI; `petahour-oracle` publishes; the adapter applies the 84% haircut and a 2-day fail-closed staleness bound | none | print to `OracleConfig` to quote (3.68 gives 3.0912 per GPU-hour) | `labs/DeviationTooLarge`, `labs/StalePrice`, `labs/BadPrice`, `labs/KeysetMismatch` |
| C5 | Lend | Deposit, post collateral, borrow, repay, withdraw collateral, curator allocate | cash in by Allocation, cash out by preapproval, receipts into liens | intents through `IntentFactory_Submit` | `labs/InsufficientLiquidity`, `labs/InsufficientCollateral`, `labs/SlippageExceeded` |
| C6 | Accrue | Interest accrues lazily, only on market-mutating items, exactly as in Solidity. Views use pending interest | none | `PoolLedger` self-update | none |
| C7 | Settle | Waterfall: bad debt first-loss absorption, hurdle, curator fee above the high-water mark. Satellite ledgers are refreshed | fee shares to the treasury book | satellites `LicenceLedger`, `CuratorFeeLedger`, `PoolSnapshot` | `labs/SettleNotScheduled` (hardened) |
| C8 | Distribute | Senior and first-loss withdraw and redeem; curator fee collection; treasury co-invest and redemption | cash to LPs and treasury | none | `labs/ExceededMaxWithdraw`, `labs/ExceededMaxRedeem`, `labs/InsufficientShares` |
| C9 | Liquidate | Monitor flags, a liquidator repays at the incentive, receipts are seized FIFO by expiry, bad debt is written off in the same transaction | cash in, receipts out | `LiquidationOpportunity` to liquidators | `labs/PositionHealthy`, `labs/SlippageExceeded` |
| C10 | Pay the licence | 10 bp a year on loan-seconds goes to `petahour-treasury`; treasury withdrawals and co-investment require it cleared first | cash from the treasury book to Petahour | `LicenceLedger` observed by Petahour | `labs/LicenceUnpaid` |

## Design rules that follow from the flows

1. **One writer per pool.** All pool state lives in one `PoolLedger` contract written only by the batch. This avoids contention on Canton (a contract can be consumed once) and preserves the exact Solidity ordering. Users write only intents.
2. **No wrapper in the money plane.** Receipts are pledged directly as liens, so the `GPUReceiptWrapper` of the EVM design disappears.
3. **Cash custody is explicit.** Pool cash and the Labs treasury book are USDCx holdings owned by `labs-ops`. Spending needs a labs-ops code path, and the end-of-batch reserve check (`labs/ReserveMismatch`) compares the holdings to the tracked cash.
4. **Privacy follows the planes.** Each borrower sees only its `LoanPosition`, each LP only its `TrancheHolding`. Monitors see positions through PQS but publish only a `LiquidationOpportunity` without position data. No personal data is on-ledger (`caseRef` is a hash prefix).
5. **Petahour holds no Labs role.** The licence flows to Petahour as an ordinary preapproved payment; Petahour cannot act on the pool (parity with the EVM separation test).

## Where each capability lives in the code

| Capability | Daml module | Python |
|---|---|---|
| C1 | `Labs.Membership` | `mocks/kyc.py` |
| C2 | `Petahour.Passport`, `Labs.Receipts` | `mocks/pod_nras.py`, `mocks/tcpi_federation.py` |
| C3 | `Labs.Receipts` | `mocks/warehouse.py` |
| C4 | `Petahour.Oracle`, `Labs.Oracle` | `mocks/silicon_data.py`, `mocks/tcpi_federation.py` |
| C5, C6, C7, C8, C10 | `Labs.Pool.*` | `reference/pool.py`, `orchestrator/batcher.py` |
| C9 | `Labs.Liquidation`, `Labs.Pool.Logic` | `orchestrator/monitor.py`, `mocks/liquidator.py` |

The component picture is in [02](02_technical_architecture.md); the lifecycles are in [05](05_state_machines.md).
