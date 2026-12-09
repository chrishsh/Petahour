# 05 State machines

Three lifecycles matter for correctness and for the tests: the **loan position**, the **pool intent** and the **warehouse receipt**. Each is a Mermaid `stateDiagram-v2` embedded verbatim from `docs/diagrams/`.

An important point for Daml readers: **no state enum is stored on the ledger** for the loan. A position's state is derived from `LoanPosition` fields, the `PoolLedger` and the latest `Quote`, exactly as in the Solidity market where `isHealthy` is computed on demand. Intents and receipts, by contrast, are separate contracts, so their states are contract existence (created, archived, replaced).

## 1 Loan position

Source: [diagrams/state_loan.mmd](diagrams/state_loan.mmd).

```mermaid
%% Petahour Labs on Canton - loan position lifecycle (embedded in docs/05_state_machines.md).
%% Source: BUILD_SPEC b.9.6 (ops), b.9.8 (LoanPosition), b.12 (LiquidationOpportunity), b.9.12 (H1).
%% The states are derived from LoanPosition fields, the PoolLedger and the latest Quote. No enum is stored on ledger.
stateDiagram-v2
  direction LR
  state "Expired (Hardened only)" as Expired
  [*] --> Empty : first PoolIntent_Fill for a new positionId creates the LoanPosition
  Empty --> Collateralised : OpPostCollateral, receipts become PledgedReceipt liens
  Collateralised --> Collateralised : more OpPostCollateral or a partial OpWithdrawCollateral
  Collateralised --> Released : OpWithdrawCollateral of every lot before any borrow
  Collateralised --> Drawn : OpBorrow, healthy after the draw, fee on growth only
  Drawn --> Drawn : further OpBorrow, partial OpRepay, lazy accrual
  Drawn --> Unhealthy : price falls or interest accrues until debtOf exceeds maxBorrow
  Unhealthy --> Drawn : cure by OpRepay or OpPostCollateral, or a higher print
  Unhealthy --> Flagged : Monitor_Flag creates a LiquidationOpportunity
  Flagged --> Drawn : cured before any fill, Opportunity_Expire
  Flagged --> PartiallyLiquidated : OpLiquidate or StandingBid fill with collateral left
  PartiallyLiquidated --> Drawn : healthy again
  PartiallyLiquidated --> Unhealthy : still unhealthy, the monitor flags again
  Flagged --> Liquidated : the seizure repays the whole debt
  Flagged --> BadDebtWrittenOff : collateral reaches 0 with debt left, badDebtTotal rises in the same transaction
  Drawn --> Repaid : OpRepay of the full debt, borrowShares become 0
  Repaid --> Released : OpWithdrawCollateral of every lot
  Liquidated --> Released : withdraw any collateral left
  Released --> Closed : LoanPosition_Close, every field is zero
  BadDebtWrittenOff --> Closed : LoanPosition_Close
  Closed --> [*]
  Drawn --> Expired : a pledged lot passes its expiry, H1 values it at 0
  Expired --> Unhealthy : the valued collateral no longer covers debtOf
  note right of Expired
    Parity mode keeps valuing expired lots (edge 3),
    so this path exists only when PoolConfig.mode is Hardened.
  end note
  note left of Flagged
    Flagging is verifiable: Monitor_Flag re-checks
    health on ledger and fails with labs/PositionHealthy.
  end note
```

| State | How it is derived | Entered by | Left by |
|---|---|---|---|
| Empty | `LoanPosition` just created, no collateral, no shares | first `PoolIntent_Fill` for a new `positionId` | `OpPostCollateral` |
| Collateralised | `collateralHours > 0`, `borrowShares == 0` | `OpPostCollateral` (receipts become `PledgedReceipt` liens, no accrual) | `OpBorrow`, or `OpWithdrawCollateral` of every lot |
| Drawn | `borrowShares > 0` and `debtOf <= maxBorrow` | `OpBorrow`, healthy after the draw; origination fee on growth only | price fall or interest, `OpRepay`, `OpLiquidate` |
| Unhealthy | `debtOf > maxBorrow` at the latest quote | price falls or interest accrues | cure by `OpRepay`, `OpPostCollateral` or a higher print; or `Monitor_Flag` |
| Flagged | an open `LiquidationOpportunity` | `Monitor_Flag` (verifiable on-ledger, `labs/PositionHealthy` if healthy) | cured (`Opportunity_Expire`), partial or full seizure |
| PartiallyLiquidated | collateral left after a fill | `OpLiquidate` or `StandingBid_Fill` | healthy again (Drawn) or flagged again |
| Liquidated | the seizure repaid the whole debt | a fill that clears `borrowShares` | withdraw remaining collateral |
| BadDebtWrittenOff | collateral is 0 with debt left | the same transaction raises `badDebtTotal` | `LoanPosition_Close` |
| Repaid | `borrowShares == 0` after a full `OpRepay` | `OpRepay` of the full debt (excess refunded) | `OpWithdrawCollateral` |
| Released | no pledged lots left | `OpWithdrawCollateral` of every lot | `LoanPosition_Close` |
| Closed | every field zero, contract archived | `LoanPosition_Close` (controller `labs-ops`) | terminal |
| Expired (Hardened only) | a pledged lot is past its expiry and valued at 0 (H1) | the lot's expiry | Unhealthy if the valued collateral no longer covers the debt |

Rules to remember:

- **Parity mode keeps valuing expired lots** (edge 3 of the EVM review), so the Expired path exists only when `PoolConfig.mode` is Hardened (SC-14).
- **A frozen borrower can still repay.** `OpRepay` needs no eligibility and no price. Withdrawal and liquidation by others need eligibility and a fresh price.
- **Bad debt is written in the same transaction** as the seizure, so the next waterfall already charges first-loss.
- **Error ids on the edges**: `InsufficientCollateral`, `InsufficientLiquidity`, `StalePrice`, `BadPrice`, `PositionHealthy`, `SlippageExceeded`, `InsufficientCollateralBalance`. Tests: T-LEND, T-HARD, T-S6, T-FLY.

## 2 Pool intent

Source: [diagrams/state_intent.mmd](diagrams/state_intent.mmd).

```mermaid
%% Petahour Labs on Canton - PoolIntent lifecycle (embedded in docs/05_state_machines.md).
%% Source: BUILD_SPEC b.9.9 (IntentFactory_Submit, PoolIntent choices), b.9.10 (batch algorithm), ADR SC-03 (escape lanes).
stateDiagram-v2
  direction LR
  [*] --> Submitted : IntentFactory_Submit passes the factory checks
  state Submitted {
    direction TB
    [*] --> Queued
    Queued --> InBatch : the batcher picks it in key order (opClass, requestedAt, intentId)
    InBatch --> Queued : a Strict batch aborted on another item, the batcher bisects
  }
  Submitted --> Filled : PoolIntent_Fill, the pure step returned Right
  Submitted --> Rejected : PoolIntent_Reject in a Lenient batch, labs error from the step or IntentQuotaExceeded
  Submitted --> Expired : deadline before batchTime, PoolIntent_Reject with labs/IntentExpired
  Submitted --> Cancelled : PoolIntent_Cancel by the requester, at any time
  Submitted --> Escaped : PoolIntent_Escape after lastBatchAt + escapeGrace, risk-reducing ops only
  Filled --> [*]
  Rejected --> [*]
  Expired --> [*]
  Cancelled --> [*]
  Escaped --> [*]
  note right of Filled
    Allocation executed in full, refund by preapproval,
    holdings or receipts created for the requester.
  end note
  note right of Rejected
    Allocation_Cancel returns the locked cash.
    The rejection carries the on-ledger error id.
  end note
  note right of Escaped
    PoolLedger_Escape runs exactly one Strict item and
    fills it, so the intent is archived by PoolIntent_Fill.
  end note
```

| Terminal state | Trigger | Effect on the user's cash or assets |
|---|---|---|
| Filled | `PoolIntent_Fill`: the pure step returned `Right` | Allocation executed in full, refund by preapproval, holdings or receipts created for the requester |
| Rejected | `PoolIntent_Reject` in a Lenient batch (a `labs/*` error from the step, or `IntentQuotaExceeded`) | `Allocation_Cancel` returns the locked cash. The rejection carries the on-ledger error id |
| Expired | the deadline is before `batchTime` | `PoolIntent_Reject` with `labs/IntentExpired` |
| Cancelled | `PoolIntent_Cancel` by the requester, at any time | Allocation released |
| Escaped | `PoolIntent_Escape` after `lastBatchAt + escapeGrace`, risk-reducing operations only | `PoolLedger_Escape` runs exactly one Strict item and fills it |

Inside Submitted there is a small loop: the batcher picks intents in key order `(opClass, requestedAt, intentId)`, and a Strict batch that aborts on another item sends the intent back to the queue while the batcher bisects. **Censorship resistance (SC-03)**: if the batcher stalls beyond the grace period, the user can still repay, cancel, settle (`HkSettle`) or force the licence sweep without it. Tests: T-BATCH, T-ESC.

## 3 Warehouse receipt

Source: [diagrams/state_receipt.mmd](diagrams/state_receipt.mmd).

```mermaid
%% Petahour Labs on Canton - GPU warehouse receipt lifecycle (embedded in docs/05_state_machines.md).
%% Source: BUILD_SPEC b.8 (ReceiptMintRequest, Issuer_ApproveMint, WarehouseReceipt, PledgedReceipt), b.9.6 (post, withdraw, liquidate), b.12 (StandingBid_Fill).
stateDiagram-v2
  direction LR
  [*] --> Requested : the host creates a ReceiptMintRequest against a custodian BailmentRecord
  Requested --> [*] : MintRequest_Cancel by the host
  Requested --> Minted : Issuer_ApproveMint checks 0 to 6, then MintRequest_Fill
  Minted --> Minted : Receipt_Split by the owner
  Minted --> Transferred : Receipt_OfferTransfer, then ReceiptOffer_Accept by an eligible new owner
  Transferred --> Transferred : another offer and accept
  Minted --> Pledged : OpPostCollateral, direct pledge without a wrapper
  Transferred --> Pledged : OpPostCollateral
  Pledged --> Released : Pledged_Release inside OpWithdrawCollateral
  Pledged --> Seized : Pledged_Release inside OpLiquidate or StandingBid_Fill
  Pledged --> Split : partial release or seizure of the last lot
  Split --> Pledged : the remainder PledgedReceipt keeps the lien, id receiptId/n
  Split --> Released : the released part
  Split --> Seized : the seized part
  Released --> [*] : a new WarehouseReceipt owned by the borrower
  Seized --> [*] : a new WarehouseReceipt owned by the liquidator
  note right of Minted
    CapacityRegistry.encumberedHours grows by gpuHours
    and is never released (Solidity parity, edge 1).
  end note
  note left of Pledged
    Post refuses a receipt that is expired (labs/ReceiptExpired),
    of another SKU (labs/WrongSku) or past the pool maturity (labs/BucketMismatch).
  end note
```

| State | Contract | Notes |
|---|---|---|
| Requested | `ReceiptMintRequest` (sig host, obs ops) | Created against a custodian `BailmentRecord`. `MintRequest_Cancel` by the host abandons it |
| Minted | `WarehouseReceipt` (sig registry and owner) | Created by `Issuer_ApproveMint` checks 0 to 6, then `MintRequest_Fill`. `CapacityRegistry.encumberedHours` grows by `gpuHours` and is **never released** (Solidity parity, edge 1) |
| Transferred | new `WarehouseReceipt` for the new owner | `Receipt_OfferTransfer`, then `ReceiptOffer_Accept` by an eligible new owner (`labs/NotEligible` otherwise). Replaces ERC-721 `transferFrom` |
| Pledged | `PledgedReceipt` lien | `OpPostCollateral`: direct pledge, no wrapper. Refused if expired (`ReceiptExpired`), another SKU (`WrongSku`) or past the pool maturity (`BucketMismatch`) |
| Split | two lots | `Receipt_Split` by the owner, or a partial release or seizure of the last lot (id `receiptId/n`) |
| Released | new `WarehouseReceipt` owned by the borrower | `Pledged_Release` inside `OpWithdrawCollateral` |
| Seized | new `WarehouseReceipt` owned by the liquidator | `Pledged_Release` inside `OpLiquidate` or `StandingBid_Fill` |

The mint checks, in order: expiry in the future (`BadExpiry`), attestation valid and for this passport (`NotAttested`, plus `AttestationStale` in hardened mode when older than one hour), SKU match (`SkuMismatch`), capacity (`ExceedsPhysicalCapacity`: `floor(gpuCount x secondsLeft / 3600) - encumbered`), host eligibility (`NotEligible`), bailment match (`BailmentMismatch`). Tests: T-RCP, T-ATT.

Related: sequences in [04](04_sequences.md), templates in [03](03_uml.md).
