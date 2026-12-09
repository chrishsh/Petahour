# 03 UML: Daml templates, choices, interfaces and package boundaries

This document is the class-level view of the Daml model. It covers **every template of BUILD_SPEC section (b)**, with signatories and observers shown as stereotypes, the key fields, the choices and their controllers, the interfaces, and the package boundaries. The behaviour (algorithms, error order) is in the spec itself; this is the structural picture.

Two diagrams carry the same model:

| File | Kind | Use |
|---|---|---|
| [diagrams/class_labs.puml](diagrams/class_labs.puml) | PlantUML class diagram | The complete model. Render with `plantuml -tsvg docs/diagrams/class_labs.puml` or the PlantUML VS Code extension. Packages are drawn as rectangles; stereotypes `<<sig: ...>>` and `<<obs: ...>>` give signatories and observers |
| [diagrams/class_labs.mmd](diagrams/class_labs.mmd) | Mermaid classDiagram | The same model in compact form, embedded in section 5 so that it renders in GitHub and most markdown viewers |

## 1 How to read the model

| Daml concept | In the diagram | Why it matters here |
|---|---|---|
| Template | `class X <<template>>` | One kind of contract. A contract is created once and consumed once, which is why the pool is a single `PoolLedger` written by one batch |
| Signatory | `<<sig: ...>>` | Parties that must authorise creation and archival. Every registry contract is signed by `labs-ops`, which can authorise only through code paths listed in BUILD_SPEC b.13 |
| Observer | `<<obs: ...>>` | Parties that can see the contract but need not sign. Observers are kept minimal for privacy (SC-09) |
| Choice | `Name(args) : Result [controller]` | An action on a contract. `nc` means nonconsuming (the contract stays). Controllers are the parties who may exercise it |
| `ensure` | `ensure ...` line | A creation-time invariant checked by every participant |
| Interface | `interface X <<interface>>` | CIP-56 shaped contract views: `Holding`, `Allocation`, `CashRegistry`. They live alone in `petahour-labs-iface` |
| Pure module | `<<pure>>`, `<<data>>` | Functions and data types with no contracts (the atom kernel, the pool logic) |

No Daml contract keys are used. Allocator contracts (`CapacityRegistry`, `AttestationState`, `PassportIndex`) take their place, because keys are not available in the Canton 3.x line as a base for this design (ADR section 6).

## 2 Package boundaries

Five Daml packages (SDK 3.7.5), built in dependency order. Arrows read "depends on".

| Package | Contents | Depends on | Why it is separate |
|---|---|---|---|
| `petahour-labs-iface` | `Labs.Iface.{Types, Holding, Allocation, Transfer}`: interfaces and the data they use | `daml-prim`, `daml-stdlib` | Interfaces and templates must not share a package, otherwise the package is not upgradeable. In production this package is replaced by the real `splice-api-token-*` DARs |
| `petahour-core-stub` | `Petahour.{Crypto, Oracle, Passport}`: keyset and signature checks, `TcpiRound`, `TcpiFeed`, `ComputePassport`, `AttestationState`, `PodAttestation` | stdlib | Models the Petahour core entity. Labs reads it but never signs it. Replaced by the real Petahour packages |
| `petahour-labs-mockcash` | `MockCash.Usdcx`: `UsdcxRules`, `UsdcxHolding`, `UsdcxAllocation`, `UsdcxPreapproval` | iface | The PoC stand-in for the USDCx registry. Implements the interfaces |
| `petahour-labs-core` | `Labs.*`: Types, Errors, Math, Units, Time, Crypto, Governance, Membership, Oracle, Receipts, Reserve, Treasury, `Pool.{Config, State, Logic, Ledger, Position, Holding, Intent, Batch, Escape, Snapshot}`, Liquidation | iface, core-stub | The product. Depends on cash only through the interfaces |
| `petahour-labs-test` | `Test.*`: setup, generated vectors and traces, every T-* family, S6, mutants | all four plus `daml-script` | Tests are kept out of the shipped DAR |

## 3 Interfaces

| Interface | View or methods | Implemented by | Used for |
|---|---|---|---|
| `Holding` | owner, instrument id, amount, optional lock, metadata | `UsdcxHolding`, `WarehouseReceipt`, `TrancheHolding` | One shape for cash, receipts and tranche shares (CIP-56 style) |
| `Allocation` | spec (transfer leg, settle-before), executor, `Allocation_ExecuteTransfer`, `Allocation_Cancel` | `UsdcxAllocation` | Inbound cash: the user locks, the batch executes (replaces `approve` and `transferFrom`) |
| `CashRegistry` | allocate, request preapproval, `TransferPreapproved`, `SpendLocked` | `UsdcxRules` | Registry operations. The PoC mock and the real USDCx registry both sit behind it |
| `AnyPreapproval` | receiver, provider | `UsdcxPreapproval` | Outbound cash: a one-step transfer to a receiver that pre-consented |

## 4 Templates by package

The tables below are generated from [diagrams/class_labs.puml](diagrams/class_labs.puml) so they cannot drift from the model. `sig` are signatories, `obs` are observers, and each choice shows its controller in brackets.

### petahour-core-stub (Petahour core; Labs only reads)

| Template | sig | obs | Key fields | Choices [controller] |
|---|---|---|---|---|
| `TcpiRound` | publisher | readers | keyset : Keyset; universeId, indexId : Text; roundId, day : Int; asOf : Time; ... | none |
| `TcpiFeed` | publisher | readers | indexId, universeId : Text; keyset : Keyset; maxDeviationBps : Int = 2500; latest : Optional TcpiLatest | `TcpiFeed_Publish` [publisher] returns `(TcpiFeed, TcpiRound)` |
| `ComputePassport` | registry | readers, host | passportId : Text; host : Party; sku : Text; gpuCount : Int; ... | `Passport_SetSuspended` [registry] returns `ContractId ComputePassport` |
| `AttestationState` | registry | readers | passportId : Text; lastIssuedAt : Optional Time; keyset : Keyset | `Attestation_Record` [registry] returns `(AttestationState, PodAttestation)` |
| `PodAttestation` | registry | readers | passportId : Text; measurementHash, eatHash, nonce : Text; issuedAt, validUntil : Time; sigs : [(Int, Text)] | none |

### petahour-labs-mockcash (PoC stand-in for USDCx)

| Template | sig | obs | Key fields | Choices [controller] |
|---|---|---|---|---|
| `UsdcxRules` | admin | readers | instrumentId : InstrumentId = USDCx | nc `UsdcxRules_Mint` [admin] returns `ContractId UsdcxHolding`<br>nc `UsdcxRules_Allocate` [sender] returns `ContractId UsdcxAllocation`<br>nc `UsdcxRules_RequestPreapproval` [receiver] returns `ContractId UsdcxPreapproval`<br>nc `UsdcxRules_LockForBid` [owner] returns `ContractId UsdcxHolding`<br>nc `UsdcxRules_SpendLocked` [owner, lockHolder] returns `(UsdcxHolding, Optional UsdcxHolding)` |
| `UsdcxHolding` | admin, owner | - | amount : Decimal (6-dp grid); lock : Optional Lock | `UsdcxHolding_Split` [owner]<br>`UsdcxHolding_Merge` [owner] |
| `UsdcxAllocation` | admin, spec.transferLeg.sender | executor, receiver | spec : AllocationSpecification; lockedCid : ContractId UsdcxHolding | none |
| `UsdcxPreapproval` | admin, receiver | providers | providers : [Party] | nc `UsdcxPreapproval_Receive` [admin] returns `ContractId UsdcxHolding` |

### Labs.Governance

| Template | sig | obs | Key fields | Choices [controller] |
|---|---|---|---|---|
| `OpsRules` | ops | members | members : [Party] = m-labs, m-trustee, m-admin; threshold : Int = 2 | nc `OpsRules_Propose` [proposer] returns `ContractId OpsVote`<br>nc `OpsRules_Execute` [executor] returns `OpsResult` |
| `OpsVote` | ops | members | action : OpsAction; proposer : Party; approvals : [Party]; expiresAt : Time | `OpsVote_Approve` [approver] returns `ContractId OpsVote` |
| `BatcherDelegation` | ops | batcher | batcher : Party; poolId : PoolId; active : Bool | nc `Batch_Apply` [batcher] returns `BatchResult` |
| `MonitorDelegation` | ops | monitor | monitor : Party; poolId : PoolId; liquidators : [Party] | nc `Monitor_Flag` [monitor] returns `ContractId LiquidationOpportunity` |

### Labs.Membership

| Template | sig | obs | Key fields | Choices [controller] |
|---|---|---|---|---|
| `ScreeningResult` | provider | compliance | subject : Party; caseRef : Text (16 hex, no PII); decision : Clear / Review / Deny; investorClass, country : Text; ... | none |
| `LabsMember` | compliance | member, ops | member : Party; tier : MemberTier; caseRef : Text; kycExpiry : Time; ... | none |
| `FreezeList` | compliance | ops | frozen : Set Party; version : Int | none |
| `ComplianceDelegation` | compliance | officer | officer : Party; members : [Party]; threshold : Int = 2 | nc `Compliance_Issue` [officer] returns `ContractId LabsMember`<br>nc `Compliance_Renew` [officer] returns `ContractId LabsMember`<br>nc `Compliance_Freeze` [officer] returns `ContractId FreezeList`<br>nc `Compliance_Unfreeze` [officer + 2 approvals] returns `ContractId FreezeList` |

### Labs.Oracle

| Template | sig | obs | Key fields | Choices [controller] |
|---|---|---|---|---|
| `OracleConfig` | ops | - | indexId : Text; feedPublisher : Party; expectedKeysetHash : Text; haircutBps : Int = 8400; ... | none |

### Labs.Receipts

| Template | sig | obs | Key fields | Choices [controller] |
|---|---|---|---|---|
| `PassportIndex` | ops | - | registered : Set Text | `PassportIndex_Register` [ops] returns `(PassportIndex, CapacityRegistry)` |
| `CapacityRegistry` | ops | - | passportId : Text; encumberedHours : Int (never released); receiptsIssued : Int | none |
| `BailmentRecord` | custodian | readers | passportId : Text; host : Party; gpuHours : Int; expiry : Time; ... | none |
| `ReceiptMintRequest` | host | ops | requestId, passportId, sku : Text; gpuHours : Int; expiry : Time; bailmentCid : ContractId BailmentRecord | `MintRequest_Cancel` [host] returns `()`<br>`MintRequest_Fill` [ops] returns `ContractId WarehouseReceipt` |
| `IssuerDelegation` | ops | issuer | issuer : Party; active : Bool; mode : Mode | nc `Issuer_ApproveMint` [issuer] returns `ContractId WarehouseReceipt` |
| `WarehouseReceipt` | registry, owner | custodian | receiptId, passportId, sku : Text; gpuHours : Numeric 18; expiry : Time; bailmentHash : Text | `Receipt_OfferTransfer` [owner] returns `ContractId ReceiptTransferOffer`<br>`Receipt_Split` [owner] returns `(WarehouseReceipt, WarehouseReceipt)` |
| `ReceiptTransferOffer` | receipt.registry, receipt.owner | newOwner | receipt : WarehouseReceipt; newOwner : Party | `ReceiptOffer_Accept` [newOwner] returns `ContractId WarehouseReceipt`<br>`ReceiptOffer_Withdraw` [receipt.owner] returns `()` |
| `PledgedReceipt` | registry, owner | custodian | poolId : PoolId; positionId, receiptId, passportId : Text; gpuHours : Numeric 18; expiry : Time | `Pledged_Release` [registry] returns `(PledgedLot, Optional PledgedReceipt)` |

### Labs.Pool.Config, State, Logic, Batch

| Template | sig | obs | Key fields | Choices [controller] |
|---|---|---|---|---|
| `PoolConfig` | ops | - | config : PoolConfigData (immutable, fetched only) | none |

### Labs.Pool.Ledger

| Template | sig | obs | Key fields | Choices [controller] |
|---|---|---|---|---|
| `PoolLedger` | ops | - | poolId : PoolId; configCid : ContractId PoolConfig; market : MarketState; vault : VaultState; ... | `PoolLedger_ApplyBatch` [ops, only via Batch_Apply] returns `BatchResult`<br>`PoolLedger_Escape` [ops, only via PoolIntent_Escape] returns `BatchResult` |
| `TreasuryLedger` | ops | treasury, petahour | poolId : PoolId; state : TreasuryState; cashCids : [ContractId Holding] | `TreasuryLedger_Replace` [ops] returns `ContractId TreasuryLedger` |

### Labs.Pool.Position, Holding

| Template | sig | obs | Key fields | Choices [controller] |
|---|---|---|---|---|
| `LoanPosition` | ops, borrower | - | positionId : Text; borrowShares : Numeric 0; collateralHours : Numeric 18; feePaidUpTo : Numeric 0; ... | `LoanPosition_Apply` [ops] returns `ContractId LoanPosition`<br>`LoanPosition_Close` [ops] returns `()` |
| `TrancheHolding` | ops, owner | - | poolId : PoolId; tranche : Senior / FirstLoss; shares : Numeric 12; generation : Int | `Holding_Split` [owner]<br>`Holding_Merge` [owner]<br>`Holding_OfferTransfer` [owner]<br>`TrancheHolding_Burn` [ops, owner]<br>`TrancheHolding_BurnStale` [ops] |
| `HoldingTransferOffer` | holding.ops, holding.owner | newOwner | holding : TrancheHolding; newOwner : Party | `HoldingOffer_Accept` [newOwner] returns `ContractId TrancheHolding`<br>`HoldingOffer_Withdraw` [holding.owner] returns `()` |

### Labs.Pool.Intent, Escape

| Template | sig | obs | Key fields | Choices [controller] |
|---|---|---|---|---|
| `IntentFactory` | ops | - | poolId : PoolId; configCid : ContractId PoolConfig; paused : Bool; maxTtl : RelTime | nc `IntentFactory_Submit` [requester] returns `ContractId PoolIntent` |
| `PoolIntent` | requester, ops | - | intentId : Text; op : IntentOp; allocationCid : Optional (ContractId Allocation); eligibleUntil : Optional Time; ... | `PoolIntent_Fill` [ops] returns `FillOutcome`<br>`PoolIntent_Reject` [ops] returns `()`<br>`PoolIntent_Cancel` [requester] returns `()`<br>nc `PoolIntent_Escape` [requester] returns `BatchResult` |

### Labs.Pool.Snapshot

| Template | sig | obs | Key fields | Choices [controller] |
|---|---|---|---|---|
| `LicenceLedger` | ops | petahour | asOf : Time; loanSeconds, licenceAccrued, licencePaid, licenceDue : Numeric 0 | `Licence_Replace` [ops] returns `ContractId LicenceLedger` |
| `CuratorFeeLedger` | ops | curator, treasury | asOf : Time; curatorFeeShares, feeSharesValue, highWater : Numeric 0 | `Curator_Replace` [ops] returns `ContractId CuratorFeeLedger` |
| `PoolSnapshot` | ops | readers | asOf : Time; batchSeq : Int; pool, senior, firstLoss, seniorPriceWad, flPriceWad : Numeric 0; utilisationBps, badDebtTotal, badDebtCovered, hurdleIndex : Numeric 0; ... | `Snapshot_Replace` [ops] returns `ContractId PoolSnapshot` |

### Labs.Reserve, Labs.Treasury

| Template | sig | obs | Key fields | Choices [controller] |
|---|---|---|---|---|
| `ReserveAttestation` | attestor | ops | asOf : Time; holdingsTotal, claimedTotal : Decimal; snapshotRefs : [Text]; matches : Bool | none |

### Labs.Liquidation

| Template | sig | obs | Key fields | Choices [controller] |
|---|---|---|---|---|
| `LiquidationOpportunity` | ops | monitor, liquidators | borrower : Party; positionId : Text; positionCid : ContractId LoanPosition; debt, maxBorrow : Numeric 0; ... | `Opportunity_Expire` [monitor] returns `()` |
| `StandingBid` | liquidator | ops | poolId : PoolId; lockedCid : ContractId Holding; maxRepayPerFill, maxPricePerHour : Decimal; expiresAt, createdAt : Time; ... | `StandingBid_Fill` [ops] returns `(Optional StandingBid, FillOutcome)`<br>`StandingBid_Cancel` [liquidator] returns `()` |


## 5 Mermaid class diagram

Source: [diagrams/class_labs.mmd](diagrams/class_labs.mmd).

```mermaid
%% Petahour Labs on Canton - Daml template model as a Mermaid classDiagram (embedded in docs/03_uml.md).
%% Same model as diagrams/class_labs.puml, in compact form. Source of truth: BUILD_SPEC section (b).
%% Annotation: "template sig A, obs B" = signatories A, observers B. A namespace is a Daml package.
%% Method lines are Daml choices: Name(args) Result [nc = nonconsuming, ctl = controller].
%% Fields are the key fields (Daml contract keys are not used: allocator contracts instead, ADR section 6).
classDiagram
  direction LR
  namespace petahour_labs_iface {
    class Holding {
      <<interface>>
      +Party owner
      +InstrumentId instrumentId
      +Decimal amount
      +Optional~Lock~ lock
    }
    class Allocation {
      <<interface>>
      +AllocationSpecification allocation
      +List~ContractId Holding~ holdingCids
      +Allocation_ExecuteTransfer(extraArgs) Result [ctl executor, sender, receiver]
      +Allocation_Cancel(extraArgs) Unit [ctl executor, sender, receiver]
      +Allocation_Withdraw(extraArgs) Unit [ctl sender, only after settleBefore]
    }
    class CashRegistry {
      <<interface>>
      +Party admin
      +InstrumentId instrumentId
      +CashRegistry_TransferPreapproved(sender, receiver, amount, inputs, preapprovalCid, reference) CashTransferResult [nc, ctl sender]
    }
    class AnyPreapproval {
      <<interface>>
      +Party admin
      +Party receiver
      +List~Party~ providers
    }
  }
  namespace petahour_core_stub {
    class TcpiFeed {
      <<template sig publisher, obs readers>>
      +Text indexId
      +Keyset keyset
      +Int maxDeviationBps
      +Optional~TcpiLatest~ latest
      +TcpiFeed_Publish(day, asOf, answer, volume, hashes, emergency, sigs) FeedAndRound [ctl publisher]
    }
    class TcpiRound {
      <<template sig publisher, obs readers>>
      +Int roundId
      +Int day
      +Time asOf
      +Numeric8 answer
      +Bool emergency
      +List~Sig~ sigs
    }
    class ComputePassport {
      <<template sig registry, obs readers, host>>
      +Text passportId
      +Text sku
      +Int gpuCount
      +Bool suspended
      +Passport_SetSuspended(flag) ContractId ComputePassport [ctl registry]
    }
    class AttestationState {
      <<template sig registry, obs readers>>
      +Text passportId
      +Optional~Time~ lastIssuedAt
      +Attestation_Record(measurementHash, eatHash, nonce, issuedAt, validUntil, sigs) StateAndAttestation [ctl registry]
    }
    class PodAttestation {
      <<template sig registry, obs readers>>
      +Text passportId
      +Time issuedAt
      +Time validUntil
      +List~Sig~ sigs
    }
  }
  namespace petahour_labs_mockcash {
    class UsdcxRules {
      <<template sig admin, obs readers>>
      +InstrumentId instrumentId
      +UsdcxRules_Mint(owner, amount) ContractId UsdcxHolding [nc, ctl admin]
      +UsdcxRules_Allocate(sender, inputs, spec) ContractId UsdcxAllocation [nc, ctl sender]
      +UsdcxRules_RequestPreapproval(receiver, providers) ContractId UsdcxPreapproval [nc, ctl receiver]
      +UsdcxRules_LockForBid(owner, inputs, amount, lockHolder, expiresAt) ContractId UsdcxHolding [nc, ctl owner]
      +UsdcxRules_SpendLocked(owner, lockHolder, lockedCid, amount, receiver, preapprovalCid) HoldingPair [nc, ctl owner, lockHolder]
    }
    class UsdcxHolding {
      <<template sig admin, owner>>
      +Decimal amount
      +Optional~Lock~ lock
      +UsdcxHolding_Split(amounts) Holdings [ctl owner]
      +UsdcxHolding_Merge(others) ContractId UsdcxHolding [ctl owner]
    }
    class UsdcxAllocation {
      <<template sig admin, sender, obs executor, receiver>>
      +AllocationSpecification spec
      +ContractId UsdcxHolding lockedCid
    }
    class UsdcxPreapproval {
      <<template sig admin, receiver, obs providers>>
      +List~Party~ providers
      +UsdcxPreapproval_Receive(amount, reference) ContractId UsdcxHolding [nc, ctl admin]
    }
  }
  namespace petahour_labs_core {
    class OpsRules {
      <<template sig ops, obs members>>
      +List~Party~ members
      +Int threshold
      +OpsRules_Propose(proposer, action, expiresAt) ContractId OpsVote [nc, ctl proposer]
      +OpsRules_Execute(executor, voteCid) OpsResult [nc, ctl executor]
    }
    class OpsVote {
      <<template sig ops, obs members>>
      +OpsAction action
      +List~Party~ approvals
      +Time expiresAt
      +OpsVote_Approve(approver) ContractId OpsVote [ctl approver]
    }
    class BatcherDelegation {
      <<template sig ops, obs batcher>>
      +Party batcher
      +PoolId poolId
      +Bool active
      +Batch_Apply(ledgerCid, args) BatchResult [nc, ctl batcher]
    }
    class MonitorDelegation {
      <<template sig ops, obs monitor>>
      +Party monitor
      +PoolId poolId
      +List~Party~ liquidators
      +Monitor_Flag(ledgerCid, positionCid, feedCid, flagTime) ContractId LiquidationOpportunity [nc, ctl monitor]
    }
    class ScreeningResult {
      <<template sig provider, obs compliance>>
      +Party subject
      +Text caseRef
      +ScreeningDecision decision
      +Text investorClass
      +Text country
      +List~Text~ flags
    }
    class LabsMember {
      <<template sig compliance, obs member, ops>>
      +Party member
      +MemberTier tier
      +Time kycExpiry
      +List~Text~ flags
    }
    class FreezeList {
      <<template sig compliance, obs ops>>
      +Set~Party~ frozen
      +Int version
    }
    class ComplianceDelegation {
      <<template sig compliance, obs officer>>
      +Party officer
      +List~Party~ members
      +Int threshold
      +Compliance_Issue(screeningCid, tier, kycExpiry) ContractId LabsMember [nc, ctl officer]
      +Compliance_Renew(credentialCid, kycExpiry) ContractId LabsMember [nc, ctl officer]
      +Compliance_Freeze(freezeCid, party) ContractId FreezeList [nc, ctl officer]
      +Compliance_Unfreeze(freezeCid, party, approvals) ContractId FreezeList [nc, ctl officer plus 2 of 3]
    }
    class OracleConfig {
      <<template sig ops>>
      +Party feedPublisher
      +Text expectedKeysetHash
      +Int haircutBps
      +RelTime maxStaleness
    }
    class PassportIndex {
      <<template sig ops>>
      +Set~Text~ registered
      +PassportIndex_Register(passportId) IndexAndRegistry [ctl ops]
    }
    class CapacityRegistry {
      <<template sig ops>>
      +Text passportId
      +Int encumberedHours
      +Int receiptsIssued
    }
    class BailmentRecord {
      <<template sig custodian, obs readers>>
      +Text passportId
      +Party host
      +Int gpuHours
      +Time expiry
      +Text bailmentHash
    }
    class ReceiptMintRequest {
      <<template sig host, obs ops>>
      +Text requestId
      +Text passportId
      +Int gpuHours
      +Time expiry
      +MintRequest_Cancel() Unit [ctl host]
      +MintRequest_Fill(receiptId, custodian, bailmentHash) ContractId WarehouseReceipt [ctl ops]
    }
    class IssuerDelegation {
      <<template sig ops, obs issuer>>
      +Party issuer
      +Bool active
      +Mode mode
      +Issuer_ApproveMint(requestCid, capacityCid, passportCid, attestationCid, credentialCid, freezeCid, mintTime, receiptId) ContractId WarehouseReceipt [nc, ctl issuer]
    }
    class WarehouseReceipt {
      <<template sig registry, owner, obs custodian>>
      +Text receiptId
      +Text sku
      +Numeric18 gpuHours
      +Time expiry
      +Receipt_OfferTransfer(newOwner) ContractId ReceiptTransferOffer [ctl owner]
      +Receipt_Split(hours) ReceiptPair [ctl owner]
    }
    class ReceiptTransferOffer {
      <<template sig registry, owner, obs newOwner>>
      +Party newOwner
      +ReceiptOffer_Accept(credentialCid, freezeCid) ContractId WarehouseReceipt [ctl newOwner]
      +ReceiptOffer_Withdraw() Unit [ctl owner]
    }
    class PledgedReceipt {
      <<template sig registry, owner, obs custodian>>
      +PoolId poolId
      +Text positionId
      +Numeric18 gpuHours
      +Time expiry
      +Pledged_Release(hours) LotAndRemainder [ctl registry]
    }
    class PoolConfig {
      <<template sig ops>>
      +PoolConfigData config
    }
    class PoolLedger {
      <<template sig ops>>
      +PoolId poolId
      +MarketState market
      +VaultState vault
      +List~ContractId Holding~ poolCashCids
      +Int batchSeq
      +Time lastBatchAt
      +PoolLedger_ApplyBatch(args) BatchResult [ctl ops, via Batch_Apply]
      +PoolLedger_Escape(args) BatchResult [ctl ops, via PoolIntent_Escape]
    }
    class TreasuryLedger {
      <<template sig ops, obs treasury, petahour>>
      +TreasuryState state
      +List~ContractId Holding~ cashCids
      +TreasuryLedger_Replace(state, cashCids) ContractId TreasuryLedger [ctl ops]
    }
    class LoanPosition {
      <<template sig ops, borrower>>
      +Text positionId
      +Numeric0 borrowShares
      +Numeric18 collateralHours
      +Numeric0 feePaidUpTo
      +Int version
      +LoanPosition_Apply(next) ContractId LoanPosition [ctl ops]
      +LoanPosition_Close() Unit [ctl ops]
    }
    class TrancheHolding {
      <<template sig ops, owner>>
      +Tranche tranche
      +Numeric12 shares
      +Int generation
      +Holding_Split(part) HoldingPair [ctl owner]
      +Holding_Merge(others) ContractId TrancheHolding [ctl owner]
      +Holding_OfferTransfer(newOwner) ContractId HoldingTransferOffer [ctl owner]
      +TrancheHolding_Burn() Unit [ctl ops, owner]
      +TrancheHolding_BurnStale(currentGeneration) Unit [ctl ops]
    }
    class HoldingTransferOffer {
      <<template sig ops, owner, obs newOwner>>
      +Party newOwner
      +HoldingOffer_Accept(credentialCid, freezeCid) ContractId TrancheHolding [ctl newOwner]
      +HoldingOffer_Withdraw() Unit [ctl owner]
    }
    class IntentFactory {
      <<template sig ops>>
      +PoolId poolId
      +Bool paused
      +RelTime maxTtl
      +IntentFactory_Submit(requester, intentId, op, allocationCid, credentialCid, requestedAt, deadline) ContractId PoolIntent [nc, ctl requester]
    }
    class PoolIntent {
      <<template sig requester, ops>>
      +Text intentId
      +IntentOp op
      +Optional~ContractId Allocation~ allocationCid
      +Time requestedAt
      +Time deadline
      +PoolIntent_Fill(plan, batchRef) FillOutcome [ctl ops]
      +PoolIntent_Reject(rejection, batchRef) Unit [ctl ops]
      +PoolIntent_Cancel() Unit [ctl requester]
      +PoolIntent_Escape(ledgerCid, args) BatchResult [nc, ctl requester]
    }
    class LicenceLedger {
      <<template sig ops, obs petahour>>
      +Numeric0 loanSeconds
      +Numeric0 licenceDue
      +Licence_Replace(next) ContractId LicenceLedger [ctl ops]
    }
    class CuratorFeeLedger {
      <<template sig ops, obs curator, treasury>>
      +Numeric0 curatorFeeShares
      +Numeric0 highWater
      +Curator_Replace(next) ContractId CuratorFeeLedger [ctl ops]
    }
    class PoolSnapshot {
      <<template sig ops, obs readers>>
      +Int batchSeq
      +Numeric0 senior
      +Numeric0 firstLoss
      +Decimal poolCash
      +Snapshot_Replace(next) ContractId PoolSnapshot [ctl ops]
    }
    class ReserveAttestation {
      <<template sig attestor, obs ops>>
      +Decimal holdingsTotal
      +Decimal claimedTotal
      +Bool matches
    }
    class LiquidationOpportunity {
      <<template sig ops, obs monitor, liquidators>>
      +Party borrower
      +Numeric0 debt
      +Numeric0 maxBorrow
      +Int quoteRoundId
      +Opportunity_Expire() Unit [ctl monitor]
    }
    class StandingBid {
      <<template sig liquidator, obs ops>>
      +ContractId Holding lockedCid
      +Decimal maxRepayPerFill
      +Decimal maxPricePerHour
      +Time expiresAt
      +StandingBid_Fill(plan, batchRef) BidAndOutcome [ctl ops]
      +StandingBid_Cancel() Unit [ctl liquidator]
    }
  }
  UsdcxHolding ..|> Holding : implements
  UsdcxAllocation ..|> Allocation : implements
  UsdcxRules ..|> CashRegistry : implements
  UsdcxPreapproval ..|> AnyPreapproval : implements
  WarehouseReceipt ..|> Holding : implements
  TrancheHolding ..|> Holding : implements
  TcpiFeed --> TcpiRound : Publish creates
  AttestationState --> PodAttestation : Record creates
  OpsRules --> OpsVote : Propose
  OpsRules --> PoolConfig : CreatePool
  OpsRules --> PoolLedger : CreatePool
  OpsRules --> IntentFactory : CreatePool, SetIntentsPaused
  OpsRules --> BatcherDelegation : CreatePool, RotateBatcher
  OpsRules --> IssuerDelegation : CreateIssuerDelegation
  OpsRules --> MonitorDelegation : CreateMonitorDelegation
  OpsRules --> OracleConfig : SetOracleConfig
  OpsRules --> PassportIndex : RegisterPassport
  ComplianceDelegation --> LabsMember : Issue, Renew
  ComplianceDelegation --> FreezeList : Freeze, Unfreeze
  ComplianceDelegation ..> ScreeningResult : consumes
  PassportIndex --> CapacityRegistry : Register
  IssuerDelegation --> CapacityRegistry : encumber
  IssuerDelegation --> ReceiptMintRequest : Fill
  IssuerDelegation ..> ComputePassport : fetch
  IssuerDelegation ..> PodAttestation : fetch
  ReceiptMintRequest --> WarehouseReceipt : creates
  ReceiptMintRequest ..> BailmentRecord : bailmentCid
  WarehouseReceipt --> ReceiptTransferOffer : OfferTransfer
  BatcherDelegation --> PoolLedger : ApplyBatch
  MonitorDelegation --> LiquidationOpportunity : Flag
  OracleConfig ..> TcpiFeed : quote
  PoolLedger ..> PoolConfig : fetch
  PoolLedger ..> FreezeList : fetch
  PoolLedger --> PoolIntent : Fill, Reject
  PoolLedger --> LoanPosition : Apply
  PoolLedger --> TreasuryLedger : Replace
  PoolLedger --> StandingBid : Fill
  PoolLedger --> PoolSnapshot : at settle
  PoolLedger --> LicenceLedger : at settle
  PoolLedger --> CuratorFeeLedger : at settle
  PoolLedger --> CashRegistry : payouts
  IntentFactory --> PoolIntent : Submit
  PoolIntent --> Allocation : execute, cancel
  PoolIntent --> TrancheHolding : mint, burn
  PoolIntent --> PledgedReceipt : post
  PoolIntent --> PoolLedger : Escape
  LoanPosition o-- PledgedReceipt : pledgedCids
  TrancheHolding --> HoldingTransferOffer : OfferTransfer
  LiquidationOpportunity ..> LoanPosition : positionCid
  StandingBid ..> Holding : lockedCid
  ReserveAttestation ..> PoolSnapshot : snapshotRefs
```

## 6 Relationships worth knowing

- `OpsRules` is the only way to create or change configuration. `CreatePool` creates `PoolConfig`, `PoolLedger`, `TreasuryLedger`, `IntentFactory`, `BatcherDelegation` and the satellite ledgers in one vote.
- `BatcherDelegation.Batch_Apply` is the **only** path that exercises `PoolLedger_ApplyBatch`. That narrowness is the control behind SC-02.
- `IntentFactory_Submit` creates a `PoolIntent` signed by the requester and `labs-ops`. The batch fills, rejects or escapes it. Users never touch the `PoolLedger`.
- `WarehouseReceipt` and `PledgedReceipt` are separate templates. Pledging archives the receipt and creates a lien, and a partial release or seizure splits the last lot.
- `TrancheHolding` carries a `generation`. A first-loss wipe-out raises the pool's generation by one in O(1), instead of burning every listed holder's shares one by one.
- `LiquidationOpportunity` has `ops` as signatory and the monitor and liquidators as observers, and it contains no position data beyond the amounts needed to act.

The matching sequences are in [04](04_sequences.md) and the lifecycles in [05](05_state_machines.md).
