# 10 EVM to Canton mapping

Petahour Labs on Canton is an **exact-parity port** of the Solidity Labs PoC (`petahour-poc/contracts/labs/*.sol`, with `TCPIOracle` and `MemberRegistry` from `contracts/core/`). This document maps every Solidity contract, every **external or public function**, and every EVM concept to its Canton counterpart. It is the cross-reference for the parity tests (T-PAR, T-S6, `test_sim_vs_reference`) and for anyone reading the Solidity next to the Daml.

How to read the function tables:

- **Canton op** is the choice or pool operation that implements the function. `Op*` are items of a `PoolIntent` filled by the single-writer batch ([BUILD_SPEC b.9.6](design/BUILD_SPEC.md)). Views map to pure functions of `Labs.Pool.Logic` (b.9.4) that the Python `reference/pool.py` mirrors.
- **Controller** is who may exercise it (the replacement for `msg.sender` and `onlyRole`).
- **Error ids** are the Daml `labs/*` ids of [BUILD_SPEC b.4](design/BUILD_SPEC.md). Solidity custom errors map one to one where they exist. Order of checks equals the Solidity modifier and body order.
- "Canton guard" marks a check that Solidity does not have (see section 6).

## 1 Contract to template

| Solidity contract | Canton package and module | Templates and functions | Notes |
|---|---|---|---|
| `TCPIOracle` (core) | `petahour-core-stub`: `Petahour.Oracle` | `TcpiFeed` (choice `TcpiFeed_Publish`), `TcpiRound` | Chainlink-style feed. `latestRoundData` becomes `TcpiFeed.latest` and the `TcpiRound` contracts. Signatures verified in the choice **and** in `ensure` |
| `TCPIPriceAdapter` | `petahour-labs-core`: `Labs.Oracle` | `OracleConfig`, `Quote`, `fetchQuote`, `quotePure` | 84% haircut, 2-day fail-closed staleness, keyset pinned by hash |
| `GPUWarehouseReceipt` | `Labs.Receipts` | `ReceiptMintRequest`, `IssuerDelegation` (`Issuer_ApproveMint`), `CapacityRegistry`, `PassportIndex`, `BailmentRecord`, `WarehouseReceipt`, `ReceiptTransferOffer` | ERC-721 becomes a CIP-56 style `Holding`. Capacity is an allocator contract, not a map |
| `GPUReceiptWrapper` | **removed** | direct pledge: `PledgedReceipt` via `OpPostCollateral` | The wrapper existed only to turn an NFT into an ERC-20 collateral. Canton pledges the receipt directly as a lien that can be split |
| `MemberRegistry` (core) | `Labs.Membership` | `ScreeningResult`, `LabsMember`, `FreezeList`, `ComplianceDelegation` | Screening is mandatory (fixes edge 12). Credentials are signed by `labs-compliance` (2-of-3) |
| `IsolatedLendingMarket` (Morpho-style) | `Labs.Pool.*` | the market half of `PoolLedger` (`MarketState`), `LoanPosition`, `PledgedReceipt` | Market and vault are merged in one ledger contract, so the vault is the only supplier by construction (SC-13) |
| `ComputeCreditVault` (ERC-4626, senior) | `Labs.Pool.*` | the vault half of `PoolLedger` (`VaultState`), `TrancheHolding` (SR) | Shares are holdings, not an ERC-20 balance map |
| `FirstLossTranche` (ERC-4626, junior) | `Labs.Pool.*` | `VaultState` first-loss fields, `TrancheHolding` (JR, with `generation`) | `clearWorthless` is an O(1) generation counter |
| `LabsTreasury` | `Labs.Pool.Ledger`, `Labs.Pool.Snapshot` | `TreasuryLedger`, `LicenceLedger`, `CuratorFeeLedger` | The Labs book. Withdrawals gated by `LicenceUnpaid` |
| `AccessControl` roles (admin, curator, treasury, compliance, issuer, publisher) | `Labs.Governance` | `OpsRules` and `OpsVote` (2-of-3), `BatcherDelegation`, `IssuerDelegation`, `MonitorDelegation`, `ComplianceDelegation`, the `curator` and `treasury` fields of `PoolConfig` | Roles become parties and narrow delegations |
| tUSD (ERC-20 stablecoin) | `petahour-labs-mockcash` in the PoC, USDCx in production | `UsdcxHolding`, `UsdcxAllocation`, `UsdcxPreapproval`, `UsdcxRules` | Behind the `Holding`, `Allocation`, `CashRegistry` interfaces |
| Constructors | `OpsAction.CreatePool` | validates `InvalidFee`, `InvalidYield`, `InvalidLicence`; creates `PoolConfig`, `PoolLedger`, `TreasuryLedger`, `IntentFactory`, `BatcherDelegation`, satellites | A 2-of-3 vote |

## 2 Function by function: market and lending

`IsolatedLendingMarket`. In Solidity the vault is the only supplier, so `supply` and `withdraw` are the curator's allocate and deallocate.

| Solidity function | Access | Canton op | Controller | Error ids |
|---|---|---|---|---|
| `supply(assets)` | `onlyEligible`, `nonReentrant` | `OpCuratorAllocate a` (calls `marketSupply`) | the curator party (`labs-curator`) through a `PoolIntent` | `NotCurator`, `ZeroAmount`, `InsufficientIdle` |
| `withdraw(assets)` | `nonReentrant` | `OpCuratorDeallocate a` (calls `marketWithdraw`) | `labs-curator` | `NotCurator`, `ZeroAmount`, `InsufficientSupplyShares`, `InsufficientLiquidity` |
| `supplyAssetsOf(who)` | view | `vaultSupplyAssets(m, t)` (b.9.4) | n/a | none |
| `supplyCollateral(assets)` | `onlyEligible` | `OpPostCollateral positionId receipts` (direct pledge; **no accrual**, as in Solidity) | the borrower | `NotEligible`, `ZeroAmount`, `CashInputMismatch` (receipt not owned), `WrongSku`, `ReceiptExpired`, `BucketMismatch` |
| `withdrawCollateral(assets)` | `nonReentrant` | `OpWithdrawCollateral positionId hours` (releases lots FIFO by expiry, splitting the last) | the borrower | `ZeroAmount`, `InsufficientCollateralBalance`, `InsufficientCollateral`, `StalePrice`, `BadPrice`, `NotEligible` |
| `borrow(assets)` | `onlyEligible`, `nonReentrant` | `OpBorrow positionId a maxFee` | the borrower | `NotEligible`, `ZeroAmount`, `InsufficientLiquidity`, `InsufficientCollateral`, `StalePrice`, `BadPrice`, `SlippageExceeded` (Canton guard on `maxFee`) |
| `repay(assets)` | `nonReentrant` | `OpRepay positionId a` (needs no eligibility and no price) | the position owner | `ZeroAmount`, `InsufficientCash` / `CashInputMismatch` on the allocation |
| `debtOf(who)` | view | `debtOf(p, m, t)` | n/a | none |
| `loanSeconds()` | view | `loanSecondsView(m, t)` | n/a | none |
| `isHealthy(who)` | view | `healthy(p, m, q, t)` (price consulted only if shares > 0) | n/a | `StalePrice`, `BadPrice` (when the quote is needed) |
| `maxBorrow(who)` | view | `maxBorrow(p, q, t)` | n/a | `StalePrice`, `BadPrice` |
| `liquidate(borrower, seizeAssets)` | `onlyEligible`, `nonReentrant` | `OpLiquidate borrower positionId seize maxRepay` (intent), or `StandingBid_Fill` (standing bid), flagged by `Monitor_Flag` | the liquidator (intent), `labs-ops` for the bid fill | `NotEligible`, `PositionHealthy`, `StalePrice`, `BadPrice`, `SlippageExceeded` |
| `constructor(...)` | deploy | `OpsAction.CreatePool` | `OpsRules_Execute` (2-of-3) | `InvalidFee` (origination above 500 bp), `InvalidYield`, `InvalidLicence` |
| internal `_accrue`, `_accrued`, `_isHealthy`, `_originationFee` | private | `accrue`, `viewSA`/`viewBA`, `healthy`, the fee-on-growth rule inside `OpBorrow` | n/a | none |

Accrual is **lazy and identical to Solidity**: only market-mutating operations accrue (correction C18). Views use pending interest.

## 3 Function by function: vault, first-loss tranche and treasury

`ComputeCreditVault` (senior ERC-4626, symbol phSR) and `FirstLossTranche` (junior ERC-4626, phJR). The ERC-4626 `deposit`, `withdraw` and `redeem` are public entry points inherited from OpenZeppelin, so they appear here with the contract that exposes them.

### 3.1 Senior vault (`ComputeCreditVault`)

| Solidity function | Access | Canton op | Controller | Error ids |
|---|---|---|---|---|
| `deposit(assets, receiver)` | `onlyEligible` via `_deposit` | `OpSeniorDeposit a` (receiver is always the requester) | the depositor | `NotEligible`, `ZeroAmount` (Canton guard: OZ would mint 0 shares), allocation errors |
| `mint(shares, receiver)` | public | **no dedicated op**. Compute `a = toAssets(shares, Ceil)` and call `OpSeniorDeposit` | n/a | see section 6 |
| `withdraw(assets, receiver, owner)` | public | `OpSeniorWithdraw a holdings` (the requester owns the listed holdings; no third-party allowance) | the holder | `ExceededMaxWithdraw`, `InsufficientShares`, `InsufficientIdle`, `InsufficientLiquidity` |
| `redeem(shares, receiver, owner)` | public | `OpSeniorRedeem s holdings` | the holder | `ExceededMaxRedeem`, `InsufficientShares`, `InsufficientLiquidity` |
| `totalAssets()` | view | `pool = idle + vaultSupplyAssets(m, t)`, exposed in `PoolSnapshot` | n/a | none |
| `convertToShares`, `convertToAssets`, `previewDeposit`, `previewMint`, `previewWithdraw`, `previewRedeem` | view | `toShares`, `toAssets` with the matching rounding (`Floor` for credit, `Ceil` for debit), computed from `waterfall` | n/a | none |
| `maxDeposit`, `maxMint`, `maxWithdraw`, `maxRedeem` | view | `maxW = toAssets(balance, Floor)` and `maxR = balance`, used inside the ops. No on-ledger view | n/a | `ExceededMaxWithdraw`, `ExceededMaxRedeem` on violation |
| `asset()` | view | `PoolConfig.cashInstrument` | n/a | none |
| `waterfall()` | public view | `waterfall(s, t)` (b.9.4, annotated in [04](04_sequences.md)) | n/a | none |
| `hurdle()` | public view | `hurdle(v, t)` | n/a | none |
| `settle()` | public | `OpSettle` (anyone), embedded `settle` in every deposit and withdraw | anyone | `SettleNotScheduled` (Hardened H3 only), `TrancheSumMismatch` |
| `allocate(assets)` | `CURATOR_ROLE` | `OpCuratorAllocate a` | curator | `NotCurator`, `InsufficientIdle`, `ZeroAmount` |
| `deallocate(assets)` | `CURATOR_ROLE` | `OpCuratorDeallocate a` | curator | `NotCurator`, `ZeroAmount`, `InsufficientLiquidity` |
| `firstLossClaim()` | view | `waterfall(s, t).firstLoss` | n/a | none |
| `fundFirstLoss(assets)` | `onlyTranche`, `nonReentrant` | internal step of `OpFirstLossDeposit` (not separately callable) | n/a | none |
| `releaseFirstLoss(assets)` | `onlyTranche`, `nonReentrant` | internal step of `OpFirstLossWithdraw` and `OpFirstLossRedeem` | n/a | `FirstLossUnderflow` |
| `transfer`, `transferFrom`, `approve`, `allowance`, `balanceOf`, `totalSupply`, `name`, `symbol`, `decimals` | ERC-20 | `Holding_OfferTransfer` then `HoldingOffer_Accept` (new owner must be eligible), `Holding_Split`, `Holding_Merge`; `balanceOf` is the sum of listed holdings; `totalSupply` is `VaultState.seniorSupply` | the holder, then the new owner | `NotEligible` on accept |
| `_update` override (recipient must be eligible) | internal | `HoldingOffer_Accept` checks `eligibleAt` | new owner | `NotEligible` |

### 3.2 First-loss tranche (`FirstLossTranche`)

| Solidity function | Access | Canton op | Controller | Error ids |
|---|---|---|---|---|
| `bind(vault)` | `DEFAULT_ADMIN_ROLE`, once | not needed. The merged ledger needs no binding | n/a | `AlreadyBound` disappears |
| `deposit(assets, receiver)` | `onlyEligible` via `_deposit` | `OpFirstLossDeposit a` (holding gets `generation = flGeneration`) | the depositor | `NotEligible`, `ZeroAmount` |
| `mint(shares, receiver)` | public | no dedicated op (as for the senior vault) | n/a | see section 6 |
| `withdraw(assets, receiver, owner)` | public | `OpFirstLossWithdraw a holdings` (only current-generation holdings count) | the holder | `GenerationStale`, `ExceededMaxWithdraw`, `InsufficientShares`, `FirstLossUnderflow`; Hardened H2: `FirstLossNotice`, `FirstLossLocked` |
| `redeem(shares, receiver, owner)` | public | `OpFirstLossRedeem s holdings` | the holder | `ExceededMaxRedeem`, as above |
| `totalAssets()` | view | `waterfall(s, t).firstLoss` | n/a | none |
| `clearWorthless(holders[])` | public | `OpClearWorthless` (anyone): settle, require first-loss value 0, `flGeneration += 1`, `flSupply := 0`. Stale holdings are archived later by `HkBurnStale` | anyone | `StillHasValue` |
| ERC-20 and ERC-4626 views and transfers | public | as for the senior vault | | |

### 3.3 Treasury (`LabsTreasury`)

| Solidity function | Access | Canton op | Controller | Error ids |
|---|---|---|---|---|
| `bind(market, vault)` | `DEFAULT_ADMIN_ROLE`, once | `OpsAction.CreatePool` | `OpsRules_Execute` | `AlreadyBound` disappears |
| `licenceDue()` | view | `licenceDue(m, tr, t)` (b.9.4), published in `LicenceLedger` | n/a | none |
| `payLicence()` | public | `OpPayLicence` (anyone; `ForceSweep` escape lane when the batcher is stale) | anyone | none (a zero payment is a no-op fill) |
| `collectCuratorFees(shares)` | public | `OpCollectCuratorFees s` | anyone | `ExceededMaxRedeem` |
| `investFirstLoss(assets)` | `DEFAULT_ADMIN_ROLE` | `OpTreasuryCoInvest a` | `labs-treasury` (external party, 2-of-3 HSM) | `NotTreasury`, `LicenceUnpaid` (meta due), `InsufficientTreasuryCash`, `ZeroAmount` |
| `redeemFirstLoss(shares)` | `DEFAULT_ADMIN_ROLE` | `OpTreasuryRedeemFirstLoss s holdings` (no licence check, as in Solidity) | `labs-treasury` | `NotTreasury`, `ExceededMaxRedeem` |
| `withdraw(to, amount)` | `DEFAULT_ADMIN_ROLE` | `OpTreasuryWithdraw a` | `labs-treasury` | `NotTreasury`, `LicenceUnpaid`, `InsufficientTreasuryCash` |
| (funding by a plain tUSD transfer to the contract) | n/a | `OpTreasuryFund a` (Canton op: pull an allocation into the treasury book) | `labs-treasury` | `NotTreasury`, `ZeroAmount` |
| (tests mint tUSD into the vault) | n/a | `OpDonate a`, the parity hook (edge 17) | anyone | `ZeroAmount` |
| constructor `InvalidLicence` | deploy | `OpsAction.CreatePool` (licence above 100 bp rejected) | `OpsRules_Execute` | `InvalidLicence` |

## 4 Function by function: receipts, oracle and membership

### 4.1 Receipts

| Solidity function | Access | Canton op | Controller | Error ids |
|---|---|---|---|---|
| `GPUWarehouseReceipt.mintReceipt(to, receipt)` | `ISSUER_ROLE` | host creates `ReceiptMintRequest`; `Issuer_ApproveMint` (checks in order) then `MintRequest_Fill` | the host to request; `labs-issuer` through `IssuerDelegation`; `labs-ops` for the fill | `BadExpiry`, `NotAttested`, `AttestationStale` (Hardened), `SkuMismatch`, `ExceedsPhysicalCapacity` (meta requested, available), `NotEligible`, `BailmentMismatch` |
| `GPUWarehouseReceipt.getReceipt(id)` | view | fields of `WarehouseReceipt` (read through ACS or PQS) | n/a | none |
| `GPUWarehouseReceipt.supportsInterface` | view | the `Holding` interface instance | n/a | none |
| ERC-721 `transferFrom`, `safeTransferFrom`, `approve`, `setApprovalForAll`, `ownerOf`, `balanceOf` | ERC-721 | `Receipt_OfferTransfer` then `ReceiptOffer_Accept` (or `ReceiptOffer_Withdraw`), `Receipt_Split` | owner, then the new owner | `NotEligible` on accept |
| `GPUReceiptWrapper.wrap(receiptId)` | public | `OpPostCollateral` (no wrapper token) | borrower | `NotEligible`, `WrongSku`, `ReceiptExpired` (and `BucketMismatch`, Canton: past pool maturity) |
| `GPUReceiptWrapper.unwrap(receiptId)` | public | `OpWithdrawCollateral` (via `Pledged_Release`) | borrower | `NotWrapped` becomes `InsufficientCollateralBalance` |
| `GPUReceiptWrapper.onERC721Received` | pure | not needed | n/a | none |
| capacity bookkeeping (inside `mintReceipt`) | internal | `CapacityRegistry` (one per passport, `encumberedHours` never released, parity edge 1) and `PassportIndex_Register` (`OpsAction.RegisterPassport`) | `labs-ops` by vote | `AlreadyRegistered` |

### 4.2 Oracle

| Solidity function | Access | Canton op | Controller | Error ids |
|---|---|---|---|---|
| `TCPIOracle.publish(...)` | anyone, gated by a 2-of-3 signature set | `TcpiFeed_Publish` (checks 1 to 7) | `petahour-oracle` | `NonPositive`, `DayNotIncreasing`, `AsOfNotIncreasing`, `FutureAsOf`, `StaleSubmission`, `DeviationTooLarge`, `QuorumNotMet` |
| `TCPIOracle.setMaxDeviationBps(bps)` | `PARAM_ROLE` | **no choice**. `maxDeviationBps` (2500) is fixed in the `TcpiFeed` at creation. A change means a successor feed created by Petahour | n/a | see section 6 |
| `TCPIOracle.roundCount(indexId)` | view | `TcpiFeed.latest.roundId` (rounds are contracts, `roundId = previous + 1`) | n/a | none |
| `TCPIOracle.roundAt(indexId, i)` | view | the `TcpiRound` contract with that `roundId` (read through PQS) | n/a | none |
| `TCPIOracle.latest(indexId)` | view | `TcpiFeed.latest` (`TcpiLatest`) | n/a | `BadPrice` if none |
| `TCPIOracle.decimals()` | pure | constant 8 (`Numeric 8`) | n/a | none |
| `TCPIOracle.description()` | view | `indexId` and `universeId` fields | n/a | none |
| `TCPIOracle.version()` | pure | the package version | n/a | none |
| `TCPIOracle.getRoundData(roundId)`, `latestRoundData()` | view | `TcpiRound` by id, and `TcpiFeed.latest` | n/a | none |
| `TCPIPriceAdapter.price()` | view | `fetchQuote` (on-ledger) or `quotePure` (tests and the Python reference). Returns `Quote.price36 = answerAtoms x 8400 x 1e12` | n/a | `KeysetMismatch`, `BadPrice`, `StalePrice` (meta age) |
| key rotation of the federation | `Federation` governor | `OpsAction.SetOracleConfig` (new `expectedKeysetHash`) | `OpsRules_Execute` | none |

### 4.3 Membership

| Solidity function | Access | Canton op | Controller | Error ids |
|---|---|---|---|---|
| `MemberRegistry.enroll(who, tier, kycExpiry, caseRef)` | `COMPLIANCE_ROLE` | `Compliance_Issue` (against a CLEAR `ScreeningResult`, which is archived: single use) and `Compliance_Renew` | `labs-kyc-officer` through `ComplianceDelegation` | `ScreeningNotClear`, `InstitutionalOnly` |
| `MemberRegistry.freeze(who, reasonRef)` | `COMPLIANCE_ROLE` | `Compliance_Freeze` (immediate) | `labs-kyc-officer` | none |
| `MemberRegistry.unfreeze(who)` | `COMPLIANCE_ROLE` | `Compliance_Unfreeze` with approvals from at least the threshold of `members` | officer plus 2-of-3 approvals | `VoteThreshold` |
| `MemberRegistry.isEligible(who)` | view | `eligibleAt(credential, freezeList, t)`, re-checked at `batchTime` for every item | n/a | `NotEligible`, `FrozenParty` |

## 5 Petahour core dependencies (stubbed, read-only for Labs)

These are in `petahour-core-stub` because Labs only reads them. Their full EVM contracts are outside the Labs scope.

| Solidity function | Canton counterpart | Error ids |
|---|---|---|
| `ComputePassport.mintPassport(to, passport, sigs)` | the registry creates `ComputePassport` directly (PoC setup) | `QuorumNotMet` if signed data is used |
| `ComputePassport.suspend`, `reinstate` | `Passport_SetSuspended flag` (controller `petahour-registry`) | none |
| `ComputePassport.getPassport`, `ownerOf`, `renew`, `annualFee`, `setFee` | fields of the contract; renewal and fees are not modelled | none |
| `ProofOfDeliveryOracle.submitAttestation` | `Attestation_Record` (monotonic `issuedAt`, 2-of-3 signatures) | `AttestationReplay`, `BadValidity`, `FutureAsOf`, `QuorumNotMet` |
| `ProofOfDeliveryOracle.isAttested`, `attestedUntil` | `isAttested passport att t` (not suspended, `t <= validUntil`), `PodAttestation.validUntil` | `NotAttested` (in `Issuer_ApproveMint`) |
| `ProofOfDeliveryOracle.verifyTelemetrySeal` | not ported to Daml; the PoC mock `mocks/pod_nras.py` models the attestation inputs | none |
| `Federation.verifyQuorum`, `addSigner`, `removeSigner`, `setThreshold` | `quorumOk(msgHex, sigs, keyset)` and `keysetHash`; membership changes are a new `Keyset` plus `OpsAction.SetOracleConfig` | `QuorumNotMet`, `KeysetMismatch` |
| `CapacityPool`, `DvPEscrow`, `DefaultFund` | not part of Labs; not ported | n/a |

## 6 Intentional differences and gaps

| Item | Solidity | Canton | Reason |
|---|---|---|---|
| `mint(shares)` on both tranches | ERC-4626 public function | no op | Rarely used and replaceable by `OpSeniorDeposit` with `toAssets(shares, Ceil)`. Listed as a gap, not a parity defect |
| `setMaxDeviationBps` | role-gated setter | fixed at feed creation | The feed is a Petahour contract. A successor feed does the same job and avoids an unsigned parameter change |
| `ZeroAmount` on deposits | OZ allows a zero deposit | Canton guard | OZ would mint 0 shares |
| Third-party receivers and owners (`receiver`, `owner`, allowances) | allowed | receiver is the requester | Transfers use offers and preapprovals. Allowances are replaced by allocations |
| Reentrancy guards | `nonReentrant` | not needed | A Daml transaction is atomic and has no external calls |
| `clearWorthless(holders[])` | loops over holders | O(1) generation counter | Value-identical, removes defect 28 by construction |
| Screening | none (edge 12) | mandatory `ScreeningResult` | A fix. Parity tests keep the Solidity behaviour where it is observable |
| Oracle publisher | `publish` is permissionless, validity comes only from the signatures | `TcpiFeed_Publish` is controlled by the feed's publisher party (`petahour-oracle`), with the same signature checks | A Daml contract is signed by its publisher, so only the publisher can exercise it. Anyone can still relay signed data to `petahour-oracle` |
| Hardened mode | not present | `PoolConfig.mode = Hardened` adds H1 (expired lots valued 0), H2 (first-loss notice and lock), H3 (settle schedule), H4 option (minimum first-loss ratio) | Fixes for issues #3, #13 and edge 3. Parity mode mirrors Solidity. Default is an open decision (README) |
| `badDebt` booking | separate market and vault | in the same ledger and the same transaction | Fixes issue #14 (SC-13) |
| Reserve identity | none | `ReserveMismatch` hard invariant, daily `ReserveAttestation` | New on-ledger control (SC-22) |
| Batching, quotas, escape lanes | none | `IntentFactory`, `Batch_Apply`, `PoolIntent_Escape` | Canton contention model (SC-02, SC-03, SC-15) |

## 7 Solidity error to Canton error id

| Solidity error | Canton id |
|---|---|
| `NotEligible(who)` | `labs/NotEligible` (meta who) |
| `ZeroAmount` | `labs/ZeroAmount` |
| `InsufficientLiquidity` | `labs/InsufficientLiquidity` |
| `InsufficientCollateral` | `labs/InsufficientCollateral` |
| `PositionHealthy` | `labs/PositionHealthy` |
| `InvalidFee`, `InvalidYield`, `InvalidLicence` | `labs/InvalidFee`, `labs/InvalidYield`, `labs/InvalidLicence` |
| `LicenceUnpaid(due)` | `labs/LicenceUnpaid` (meta due) |
| `StillHasValue` | `labs/StillHasValue` |
| `BadExpiry`, `NotAttested`, `SkuMismatch`, `ExceedsPhysicalCapacity` | `labs/BadExpiry`, `labs/NotAttested`, `labs/SkuMismatch`, `labs/ExceedsPhysicalCapacity` |
| `ReceiptExpired`, `WrongSku` | `labs/ReceiptExpired`, `labs/WrongSku` |
| `NonPositive`, `DayNotIncreasing`, `DeviationTooLarge`, `QuorumNotMet` | same names under `labs/` |
| `BadPrice`, `StalePrice` | `labs/BadPrice`, `labs/StalePrice` |
| OZ `ERC4626ExceededMaxWithdraw`, `ERC4626ExceededMaxRedeem` | `labs/ExceededMaxWithdraw`, `labs/ExceededMaxRedeem` |
| OZ `ERC20InsufficientBalance` | `labs/InsufficientShares` |
| arithmetic panic 0x11 | `labs/InsufficientCollateralBalance`, `labs/InsufficientIdle`, `labs/FirstLossUnderflow`, `labs/InsufficientSupplyShares` |
| `AccessControlUnauthorizedAccount` | `labs/NotCurator`, `labs/NotTreasury`, or the missing controller authority on Canton |

Canton-new ids (no Solidity origin) include `labs/SeqMismatch`, `labs/LedgerTimeSkew`, `labs/TimeRegression`, `labs/BatchOrderViolation`, `labs/BatchTooLarge`, `labs/DelegationInactive`, `labs/PoolMismatch`, `labs/IntentExpired`, `labs/IntentQuotaExceeded`, `labs/IntentsPaused`, `labs/AllocationMismatch`, `labs/RequestedAtSkew`, `labs/BadDeadline`, `labs/SlippageExceeded`, `labs/AllocationLocked`, `labs/ReserveMismatch`, `labs/TrancheSumMismatch`, `labs/NegativeState`, `labs/MathOverflow`, `labs/MathDomain`, `labs/OffGrid`, `labs/EscapeNotOpen`, `labs/CashInputMismatch`, `labs/InsufficientCash`, `labs/InsufficientTreasuryCash`, `labs/ScreeningNotClear`, `labs/InstitutionalOnly`, `labs/FrozenParty`, `labs/AsOfNotIncreasing`, `labs/FutureAsOf`, `labs/StaleSubmission`, `labs/KeysetMismatch`, `labs/AttestationReplay`, `labs/BadValidity`, `labs/AttestationStale`, `labs/BailmentMismatch`, `labs/BucketMismatch`. The full table with categories and client actions is in [BUILD_SPEC b.4](design/BUILD_SPEC.md).

## 8 Concept table

| EVM concept | Canton concept | Where |
|---|---|---|
| `msg.sender` and `onlyRole` | a **controller** party of a choice, with authority chained from delegation signatories | b.13 authority map |
| `block.timestamp` | the `batchTime` argument, bounded by `isLedgerTimeGE batchTime` and `isLedgerTimeLT (batchTime + 60s)`, plus ledger-time predicates in oracle and receipt checks | `Labs.Time`, SC-25 |
| `revert CustomError(args)` | `failWithStatus` through `labsFail` (error id `labs/<Name>` plus metadata), or a soft `Rejection` in a Lenient batch | `Labs.Errors` |
| events (`emit`) | the **transaction tree** and PQS read models. There are no event logs | PQS, [02](02_technical_architecture.md) |
| `approve` and `transferFrom` | a CIP-56 **Allocation** locked by the sender and executed by the batch (inbound), or a **preapproved transfer** (outbound) | `Labs.Iface.Allocation` |
| ERC-20 and ERC-4626 shares | CIP-56 style **holdings** (`TrancheHolding`, `WarehouseReceipt`) behind the `Holding` interface | `Labs.Iface.Holding` |
| ERC-721 receipt | `WarehouseReceipt` and `PledgedReceipt` lien | `Labs.Receipts` |
| `immutable` constructor parameters | `PoolConfig` (immutable contract, fetched and never rewritten) | b.9.2 |
| storage mapping | one contract per fact (`LoanPosition` per borrower, `TrancheHolding` per holder), with the pool state in one `PoolLedger` | b.9.3 |
| `uint256` fixed-point (WAD, 1e6 shares offset) | `Numeric 0` **atoms** with `mulDivFloor` and `mulDivCeil`, and a wide path when `a x b >= 10^38` | `Labs.Math`, SC-10 |
| gas | **traffic bytes** at US$60 per MB on the GS. About 4,448 B for a preapproved transfer | ADR section 9 |
| `nonReentrant` | not needed | atomic transaction |
| Chainlink `AggregatorV3` interface | `TcpiFeed.latest` and `TcpiRound` | `Petahour.Oracle` |
| keccak256 and ecrecover | `secp256k1WithEcdsaOnly` over a canonical text message (SHA-256), plus a keccak EIP-712 digest for EVM mirrors | `Labs.Crypto`, `crypto/` |
| `onlyEligible` modifier | `eligibleAt(credential, freezeList, batchTime)` | `Labs.Membership` |
| reorg and finality | CantonBFT finality, plus the 13 to 15 minute Ethereum finality on USDCx mint | ADR section 7.5 |

The parity checks that bind these tables to code are the trace tests T-PAR (Daml replays Python traces), the S6 scenario (T-S6, notebook N19 to N30), and `test_sim_vs_reference` in Python.
