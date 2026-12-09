# 04 Sequences

Five sequence diagrams cover the paths where authority, privacy or arithmetic is easiest to get wrong. Each is a Mermaid `sequenceDiagram` embedded verbatim from `docs/diagrams/`, followed by notes on what to look for. Error ids are the `labs/*` ids of [BUILD_SPEC b.4](design/BUILD_SPEC.md) and [10](10_evm_to_canton_mapping.md). Amounts are the S6 pins used by the Daml test T-S6 and by notebook cells N19 and N30, so the figures can be re-derived.

Reading conventions: `actor` is a person or an off-ledger system, `participant` is a contract or a module. "sig" lists signatories. `labs-ops` never submits, so every labs-ops effect in the diagrams is reached through a delegation or an intent body (BUILD_SPEC b.13).

| Sequence | File | Covers |
|---|---|---|
| 1 Borrow | [diagrams/seq_borrow.mmd](diagrams/seq_borrow.mmd) | Intent, factory checks, batch checks, `PoolIntent_Fill`, preapproved payout, fee to the treasury book |
| 2 Liquidation | [diagrams/seq_liquidation.mmd](diagrams/seq_liquidation.mmd) | Emergency print, monitor flag, standing bid or intent, priority batch, seizure, bad debt in the same transaction, snapshot |
| 3 Settle and waterfall | [diagrams/seq_settle_waterfall.mmd](diagrams/seq_settle_waterfall.mmd) | The b.9.4 formulas, annotated, then fee and licence distribution |
| 4 Oracle publish | [diagrams/seq_oracle_publish.mmd](diagrams/seq_oracle_publish.mmd) | Trades, engine, 2-of-3 signing, `TcpiFeed_Publish` checks 1 to 7, adapter read |
| 5 Reassignment | [diagrams/seq_reassignment.mmd](diagrams/seq_reassignment.mmd) | Unassign, in flight, assign, USDCx on the GS |

## 1 Borrow

Source: [diagrams/seq_borrow.mmd](diagrams/seq_borrow.mmd).

```mermaid
%% Petahour Labs on Canton - borrow sequence (embedded in docs/04_sequences.md).
%% Source: BUILD_SPEC b.9.6 (OpBorrow), b.9.9 (IntentFactory_Submit, PoolIntent_Fill), b.9.10 (PoolLedger_ApplyBatch), b.13 (authority).
%% Error ids are the labs/* ids of BUILD_SPEC b.4. Amounts are the S6 borrower1 pins (T-S6, notebook N19).
sequenceDiagram
  autonumber
  actor BOR as borrower1 (GPU host, own validator)
  participant API as Labs registry API
  participant FAC as IntentFactory (sig labs-ops)
  participant INT as PoolIntent (sig borrower1 and labs-ops)
  participant BAT as labs-batcher (off-ledger loop on P-L)
  participant DEL as BatcherDelegation (sig labs-ops)
  participant LED as PoolLedger (sig labs-ops, single writer)
  participant LOG as Labs.Pool.Logic (pure step)
  participant ORA as TcpiFeed and OracleConfig (fetched only)
  participant POS as LoanPosition (sig labs-ops and borrower1)
  participant CASH as UsdcxRules (CashRegistry, sig usdcx-admin)
  participant TRE as TreasuryLedger (sig labs-ops)

  Note over BOR,TRE: Preconditions: LabsMember credential for borrower1, a LoanPosition with pledged receipts (OpPostCollateral),<br/>a UsdcxPreapproval with receiver borrower1 and provider labs-ops. S6 pins: limit 1,918.05, borrow 1,879.69 (98%), fee 9.40
  BOR->>API: request explicit disclosures (IntentFactory, PoolConfig, UsdcxRules)
  API-->>BOR: created-event blobs and the pool synchronizer id (GS)
  BOR->>FAC: IntentFactory_Submit(requester, intentId, OpBorrow positionId assets 1879.69 maxFee, credentialCid, requestedAt, deadline)
  Note right of FAC: actAs borrower1 with the disclosed factory.<br/>Authority: borrower1 (controller) plus labs-ops (factory signatory)
  alt a factory check fails (the command is rejected, nothing is created)
    FAC-->>BOR: labs/IntentsPaused, labs/RequestedAtSkew, labs/BadDeadline, labs/ZeroAmount, labs/OffGrid or labs/NotEligible
  else every check passes
    FAC->>INT: create PoolIntent(op OpBorrow, eligibleUntil = kycExpiry, requestedAt, deadline)
    FAC-->>BOR: ContractId PoolIntent
  end

  BAT->>BAT: read intents via readAs labs-ops, sort by (opClass, requestedAt, intentId), quota 5 per requester, adaptive K 50 to 100
  BAT->>DEL: Batch_Apply(ledgerCid, BatchArgs batchTime = floor(now), expectedSeq, mode, items), commandId = sha256(poolId, batchSeq)
  DEL->>DEL: active else labs/DelegationInactive, ledger poolId matches else labs/PoolMismatch
  DEL->>LED: PoolLedger_ApplyBatch(args), authority chained from the delegation signatory labs-ops
  LED->>LED: fetch PoolConfig, batchTime whole seconds and near ledger time (labs/LedgerTimeSkew), batchTime at or after lastBatchAt (labs/TimeRegression)
  LED->>LED: expectedSeq equals batchSeq (labs/SeqMismatch), items at most maxItems (labs/BatchTooLarge), keys non-decreasing (labs/BatchOrderViolation)
  LED->>ORA: fetchQuote(feedCid, OracleConfig, batchTime)
  ORA-->>LED: Right Quote(price36 = answerAtoms x 8400 x 1e12) or Left labs/KeysetMismatch, labs/BadPrice, labs/StalePrice
  LED->>INT: fetch intent (pool and ops match, deadline at or after batchTime else soft labs/IntentExpired)
  LED->>POS: fetch LoanPosition (cached for the whole batch)
  LED->>LOG: step(ctx, state, position, OpBorrow)
  Note over LOG: eligibleAt(batchTime) and not frozen, else NotEligible<br/>assets == 0 gives ZeroAmount<br/>accrue: interest = mulDivFloor(tBA, aprWad x dt, WAD x YEAR)<br/>sh = mulDivCeil(a, tBS + 1e6, tBA + 1), tBA > tSA gives InsufficientLiquidity<br/>quote Left r gives r, debtOf > maxBorrow gives InsufficientCollateral<br/>fee = floorDiv(min(growth, a) x 50, 10000), growth above feePaidUpTo only<br/>fee > maxFee gives SlippageExceeded
  alt step returns Left rejection
    alt Strict batch
      LED-->>BAT: the whole transaction aborts with failWithStatus (the batcher bisects and quarantines)
    else Lenient batch
      LED->>INT: PoolIntent_Reject(rejection, batchRef), the rejection is recorded in the outcomes
    end
  else step returns Right (state, position, FillPlan)
    LED->>LED: hard invariants: atoms >= 0 (labs/NegativeState), senior + firstLoss == pool (labs/TrancheSumMismatch), marketCash >= tSA - tBA (labs/ReserveMismatch)
    LED->>INT: PoolIntent_Fill(plan, batchRef), controller labs-ops, body has borrower1 and labs-ops authority
    INT-->>LED: FillOutcome(assetsOut 1879.69, fee 9.40)
    LED->>CASH: CashRegistry_TransferPreapproved(sender labs-ops, receiver borrower1, 1870.29, inputs poolCashCids, borrower1 preapproval)
    CASH->>BOR: UsdcxPreapproval_Receive creates UsdcxHolding(usdcx-admin, borrower1, 1870.29)
    CASH-->>LED: change holding for labs-ops (pool cash)
    LED->>CASH: CashRegistry_TransferPreapproved(sender labs-ops, receiver labs-ops, 9.40, cfg.opsPreapprovalCid)
    CASH-->>LED: fee holding joins the treasury cash cids
  end
  LED->>POS: LoanPosition_Apply(next), once per batch: borrowShares, feePaidUpTo, version + 1
  LED->>TRE: TreasuryLedger_Replace(cash + 9.40), only because the item touched treasury cash
  LED->>LED: reserve check: pool holdings == idle + marketCash, treasury holdings == treasury cash, else labs/ReserveMismatch. Merge above 4 cids
  LED->>LED: create successor PoolLedger(batchSeq + 1, lastBatchAt = batchTime)
  LED-->>BAT: BatchResult(ledgerCid, treasuryCid, newSeq, outcomes)
  Note over BAT,TRE: Confirmation: P-L, P-T and P-A re-execute their views and labs-ops needs 2 of 3 approvals.<br/>borrower1's validator confirms for borrower1, the USDCx admin's validator for usdcx-admin
```

What to look for:

- **Two transactions, two authorities.** The user's `IntentFactory_Submit` is authorised by the user (controller) and `labs-ops` (factory signatory, reached by explicit disclosure). The batcher's `Batch_Apply` is authorised by the batcher, and the delegation's signatory `labs-ops` is chained into `PoolLedger_ApplyBatch`.
- **Factory checks reject the command**, so nothing is created and no batch is wasted. They cover `IntentsPaused`, `RequestedAtSkew`, `BadDeadline`, `ZeroAmount`, `OffGrid`, `NotEligible`.
- **Batch checks come first and in a fixed order**: delegation active, pool match, `batchTime` is whole seconds and near ledger time, `batchTime >= lastBatchAt`, `expectedSeq == batchSeq`, item count, key order. A duplicate submission fails on `SeqMismatch` and on the `commandId` dedup (SC-20).
- **Strict and Lenient.** A rejection inside a Strict batch aborts the whole transaction and the batcher bisects. In a Lenient batch the intent is rejected on-ledger with the computed error id, and the user's allocation is cancelled.
- **The pure step is the Solidity port.** `eligibleAt`, accrual, `mulDivCeil` for borrow shares, `InsufficientLiquidity`, the health check, the origination fee on growth only (50 bp, `feePaidUpTo`), then `SlippageExceeded` against `maxFee`.
- **Payout is a one-step preapproved transfer** to the borrower, and the fee moves to the treasury book through the ops preapproval. No second user signature is needed (4,448 B against 8,554 B for propose and accept).
- **The end-of-batch reserve check** ties pool holdings to tracked cash (`ReserveMismatch`).
- **Confirmation**: P-L, P-T and P-A re-execute; `labs-ops` needs two of three approvals. The borrower's and the USDCx admin's validators confirm for their own parties.

## 2 Liquidation

Source: [diagrams/seq_liquidation.mmd](diagrams/seq_liquidation.mmd).

```mermaid
%% Petahour Labs on Canton - liquidation sequence (embedded in docs/04_sequences.md).
%% Source: BUILD_SPEC b.2 (TcpiFeed_Publish), b.12 (Monitor_Flag, StandingBid), b.9.6 (OpLiquidate), b.9.10 (priority batches), b.13 (authority).
%% Amounts are the S6 crash pins (T-S6, notebook N30).
sequenceDiagram
  autonumber
  participant FED as TCPI federation (2 of 3 signers)
  participant FEED as TcpiFeed (sig petahour-oracle)
  participant MON as liquidation monitor (P-L, readAs labs-ops)
  participant MD as MonitorDelegation (sig labs-ops)
  participant OPP as LiquidationOpportunity (sig labs-ops, obs monitor and liquidators)
  actor LIQ as liquidator1 or labs-desk
  participant CASH as UsdcxRules (sig usdcx-admin)
  participant BID as StandingBid (sig liquidator)
  participant INT as IntentFactory and PoolIntent
  participant BAT as labs-batcher
  participant LED as PoolLedger (single writer)
  participant POS as LoanPosition (sig labs-ops and borrower1)
  participant PLG as PledgedReceipt liens
  participant SAT as PoolSnapshot, LicenceLedger, CuratorFeeLedger

  FED->>FEED: TcpiFeed_Publish(next day, answer 1.4614, emergency 0, sigs)
  FEED-->>FED: rejected with labs/DeviationTooLarge (bps 6000, limit 2500)
  FED->>FEED: TcpiFeed_Publish(next day, answer 1.4614, emergency 1, 2-of-3 sigs that cover the emergency flag)
  FEED-->>FED: new TcpiRound (emergency) and successor TcpiFeed
  MON->>MON: read PoolLedger and LoanPositions from PQS, compute health with reference.pool at the new quote
  MON->>MD: Monitor_Flag(ledgerCid, positionCid, feedCid, flagTime), actAs monitor, readAs labs-ops
  MD->>MD: requireLedgerTimeNear flagTime, fetch ledger, position and quote, require NOT healthy else labs/PositionHealthy
  MD->>OPP: create LiquidationOpportunity(borrower, positionId, debt, collateralHours, maxBorrow, flaggedAt, quoteRoundId)
  OPP-->>LIQ: liquidators see the opportunity, never the LoanPosition itself
  alt normal mode: liquidation intent
    LIQ->>CASH: UsdcxRules_Allocate(executor labs-ops, sender liquidator, receiver labs-ops, amount maxRepay, settleBefore at or after the deadline)
    CASH-->>LIQ: UsdcxAllocation over a locked holding
    LIQ->>INT: IntentFactory_Submit(OpLiquidate borrower positionId seizeHours maxRepay, allocationCid, credentialCid)
    INT-->>LIQ: PoolIntent in class Liquidation
  else crash mode: standing pre-funded bid
    LIQ->>CASH: UsdcxRules_LockForBid(owner liquidator, amount, lockHolder labs-ops, expiresAt)
    LIQ->>BID: create StandingBid(lockedCid, maxRepayPerFill, maxPricePerHour, expiresAt, createdAt, receiptsTo)
    Note over BID: labs-desk, a protocol member, keeps a backstop bid that is filled last
  end
  BAT->>LED: priority batch via Batch_Apply: class Liquidation items only (ItemBidFill and OpLiquidate), K up to 100
  LED->>LED: the batch checks of the borrow sequence, then fetchQuote (the emergency round is fresh)
  LED->>POS: fetch LoanPosition of borrower1
  Note over LED: OpLiquidate step: liquidator eligible, accrue, borrowShares == 0 or healthy gives PositionHealthy<br/>seized = min(seizeHours atoms, held)<br/>repaid = mulDivCeil(mulDivCeil(seized, price36, 1e36), WAD, incentiveWad)<br/>if repaid > debt then repaid = debt and seized = min(mulDivFloor(mulDivFloor(debt, incentiveWad, WAD), 1e36, price36), held)<br/>repaid > maxRepay gives SlippageExceeded<br/>collateral -= seized. If collateral == 0 and debt remains then badDebt = remaining, tSA -= badDebt, badDebtTotal += badDebt
  alt the item is a PoolIntent
    LED->>INT: PoolIntent_Fill(plan): Allocation_ExecuteTransfer of maxRepay into pool cash, refund of maxRepay - repaid by preapproval
  else the item is a StandingBid fill
    LED->>BID: StandingBid_Fill(plan): repaid at most maxRepayPerFill and price at most maxPricePerHour, else SlippageExceeded
    BID->>CASH: UsdcxRules_SpendLocked(owner liquidator, lockHolder labs-ops, repaid to the labs-ops preapproval)
    BID-->>LED: successor bid over the remaining locked holding
  end
  LED->>PLG: Pledged_Release(hours) on lots FIFO by expiry, the last lot is split
  PLG-->>LIQ: new WarehouseReceipts for the liquidator (or receiptsTo)
  LED->>POS: LoanPosition_Apply(next), authority from the signatories labs-ops and borrower1
  LED->>LED: the PoolLedger successor carries the new badDebtTotal, so the next waterfall read charges first-loss in this same transaction
  LED->>SAT: HkSettle sorts last (class Housekeeping): Licence_Replace, Curator_Replace, Snapshot_Replace
  LED-->>BAT: BatchResult with FillOutcome(repaid, badDebt, seizedHourAtoms)
  MON->>OPP: Opportunity_Expire once the position is filled or healthy again
  Note over FED,SAT: S6 pins: repaid 1,089.45, bad debt 791.47, first-loss 3,001.73 to 2,210.26, senior 20,004.94, Labs share 197.87
```

What to look for:

- **The price falls before anyone liquidates.** A 60% move exceeds the 25% deviation limit (`labs/DeviationTooLarge`), so the federation signs an **emergency** print, which skips only the deviation check. All other checks and the 2-of-3 quorum stay.
- **Flagging is verifiable.** `Monitor_Flag` re-checks health on-ledger and fails with `labs/PositionHealthy` if the position is fine, so a wrong or malicious monitor cannot create an opportunity. Two monitors (P-L and P-T) may flag, and duplicates are harmless.
- **Privacy.** Liquidators see a `LiquidationOpportunity` (amounts needed to act), never the `LoanPosition`.
- **Two ways to pay.** In normal mode the liquidator locks cash in an `Allocation` and submits an `OpLiquidate` intent. In a crash, a **standing pre-funded bid** over a locked holding is filled by the batch with no user action. The Labs desk backstop is a standing bid that fills last.
- **Priority batch.** Only class Liquidation items (`ItemBidFill`, `OpLiquidate`) are in it, with K up to 100.
- **Bad debt in the same transaction.** The ledger successor carries the new `badDebtTotal`, so the next waterfall read charges the first-loss tranche immediately.
- **Seizure.** `Pledged_Release` releases lots FIFO by expiry and splits the last lot. The liquidator receives new `WarehouseReceipt`s.

## 3 Settle and waterfall

Source: [diagrams/seq_settle_waterfall.mmd](diagrams/seq_settle_waterfall.mmd).

```mermaid
%% Petahour Labs on Canton - settle and waterfall sequence (embedded in docs/04_sequences.md).
%% Source: BUILD_SPEC b.9.4 (views), b.9.5 (settle), b.9.6 (OpSettle, OpCollectCuratorFees, OpPayLicence), b.9.11 (satellites).
%% Every quantity is a Numeric 0 atom. VS = OFF = 1e6, VA = 1, WAD = 1e18, BPS = 10000, YEAR = 31536000 s.
sequenceDiagram
  autonumber
  actor ANY as anyone (a member) or the batcher
  participant FAC as IntentFactory
  participant BAT as labs-batcher
  participant LED as PoolLedger (market, vault and treasury book)
  participant LOG as Labs.Pool.Logic (pure views)
  participant SAT as LicenceLedger, CuratorFeeLedger, PoolSnapshot
  participant CASH as CashRegistry (USDCx)
  actor PH as petahour-treasury
  actor RD as curator, labs-treasury, LPs, auditors

  ANY->>FAC: IntentFactory_Submit(OpSettle), or the batcher appends HkSettle
  Note right of FAC: Hardened H3: voluntary settles only on paymentDates (labs/SettleNotScheduled).<br/>Settles embedded in deposits and withdrawals always run (parity)
  BAT->>LED: Batch_Apply, housekeeping items sort last (ClsHousekeeping)
  LED->>LOG: waterfall(state, t = batchTime)
  Note over LOG: dtM = t - lastAccrual (market), dtV = t - lastSettled (vault)<br/>interest = mulDivFloor(tBA, aprWad x dtM, WAD x YEAR), a view: settle never accrues the market<br/>pool = idle + mulDivFloor(tSS, tSA + interest + VA, tSS + VS)<br/>capital0 = 0 if flSupply == 0, else firstLossCapital<br/>absorbed = min(badDebtTotal - badDebtBooked, capital0), capital = capital0 - absorbed<br/>mark = max(0, highWater - absorbed)<br/>fee = floorDiv((pool - mark) x curatorFeeBps, BPS) if pool > mark, else 0
  Note over LOG: beforeExcess = max(0, pool - capital)<br/>hurdle = hurdleIndex + mulDivFloor(hurdleIndex, seniorYieldBps x dtV, BPS x YEAR), WAD if no seniors<br/>cap = mulDivFloor(seniorSupply + OFF, hurdle, WAD x OFF) - 1 + fee<br/>excess = beforeExcess - cap if capital > 0 and beforeExcess > cap, else 0<br/>firstLoss = capital + excess, senior = beforeExcess - excess<br/>feeShares = mulDivFloor(fee, seniorSupply + OFF, max(0, senior - fee) + 1), 0 if no fee
  LOG-->>LED: Waterfall(pool, absorbed, mark, fee, excess, firstLoss, senior)
  LED->>LED: settle: badDebtBooked = badDebtTotal, badDebtCovered += absorbed, firstLossCapital = firstLoss, highWater = pool if fee > 0 else mark
  LED->>LED: hurdleIndex = hurdle (old seniorSupply, old lastSettled), lastSettled = t, seniorSupply += feeShares, curatorFeeShares += feeShares
  LED->>LED: if firstLoss == 0 then hurdleIndex = max(hurdleIndex, mulDivFloor(senior + 1, WAD x OFF, seniorSupply + OFF))
  LED->>LED: hard invariant senior + firstLoss == pool, else labs/TrancheSumMismatch
  LED->>LOG: licenceDue = max(0, mulDivFloor(loanSecondsView, licenceBps, BPS x YEAR) - licencePaid)
  LED->>SAT: Licence_Replace, Curator_Replace, Snapshot_Replace (only when a settle ran and satellites are passed)
  SAT-->>PH: LicenceLedger (observer petahour): loanSeconds, licenceAccrued, licencePaid, licenceDue
  SAT-->>RD: CuratorFeeLedger (curator, treasury) and PoolSnapshot (readers): tranche values, prices, utilisation, bad debt
  opt distribution, same or a later batch
    ANY->>FAC: OpCollectCuratorFees(shares), anyone may submit
    LED->>LED: a = toAssets(shares, Floor), settle, raiseCash a, curatorFeeShares -= shares, seniorSupply -= shares, treasury cash += a
    ANY->>FAC: OpPayLicence, anyone may submit (ForceSweep escape lane when the batcher is stale)
    LED->>CASH: CashRegistry_TransferPreapproved(sender labs-ops, receiver petahour, min(due, treasury cash), petahourPreapproval)
    CASH-->>PH: USDCx holding for petahour-treasury, licencePaid rises
  end
  Note over ANY,RD: S6 day-1 pins: interest 6.7979, curator fee 0.6798, seniors +4.3843, first-loss +1.7338, Labs share +0.4335, licence 0.0566
```

The waterfall of BUILD_SPEC b.9.4, with every quantity a `Numeric 0` atom (`VS = OFF = 1e6`, `VA = 1`, `WAD = 1e18`, `BPS = 10000`, `YEAR = 31536000 s`):

| Step | Formula | Meaning |
|---|---|---|
| Pool value | `pool = idle + vaultSupplyAssets(m, t)` | Vault cash plus its market supply including pending interest. The market is **not** accrued by settle (it is a view) |
| First-loss capital | `capital0 = firstLossCapital` if `flSupply > 0` else 0 | A wiped-out tranche (generation raised) carries no capital |
| New loss | `newLoss = badDebtTotal - badDebtBooked`; `absorbed = min(newLoss, capital0)` | Bad debt is charged to first-loss first |
| High-water mark | `mark = max(0, highWater - absorbed)` | Losses lower the mark, so the curator earns no fee on recovering them |
| Curator fee | `fee = (pool - mark) x curatorFeeBps / BPS` if `pool > mark` | 10% above the high-water mark |
| Hurdle | `hurdle = hurdleIndex + hurdleIndex x seniorYieldBps x dt / (BPS x YEAR)` | Senior target yield, 8% a year, compounded at settle only |
| Excess | `cap = (seniorSupply + OFF) x hurdle / (WAD x OFF) - 1 + fee`; `excess = max(0, beforeExcess - cap)` | Value above the senior hurdle moves to first-loss |
| Tranches | `firstLoss = capital + excess`; `senior = beforeExcess - excess` | Hard invariant `senior + firstLoss == pool` (`TrancheSumMismatch`) |
| Fee shares | `feeShares = fee x (seniorSupply + OFF) / (senior - fee + 1)` | Fee is paid in senior shares into the treasury book, redeemable by anyone (`OpCollectCuratorFees`) |
| Licence | `licenceDue = max(0, loanSeconds x licenceBps / (BPS x YEAR) - licencePaid)` | 10 bp a year on loan-seconds, paid to Petahour only |

Order matters for parity: `hurdleIndex` is advanced with the **old** senior supply and **old** `lastSettled`, then the fee shares are minted, then the zero-first-loss price floor is applied against the post-mint supply. The Daml tests T-FEE and T-FLY and the trace parity tests T-PAR check each line against the Python reference.

## 4 Oracle publish

Source: [diagrams/seq_oracle_publish.mmd](diagrams/seq_oracle_publish.mmd).

```mermaid
%% Petahour Labs on Canton - TCPI publication and adapter read (embedded in docs/04_sequences.md).
%% Source: BUILD_SPEC b.2 (canonical message, TcpiFeed_Publish checks 1 to 7), b.7 (OracleConfig, fetchQuote), d.5 (TcpiEngine, Federation).
sequenceDiagram
  autonumber
  participant TR as Petahour exchange (settled trades)
  participant SD as Silicon Data band (HTTP, X-API-Key)
  participant ENG as TcpiEngine (Petahour core, off-ledger)
  participant S0 as fed_petahour (signer 0)
  participant S1 as fed_nchc (signer 1)
  participant S2 as fed_odm (signer 2)
  participant PUB as petahour-oracle (Petahour core node)
  participant FEED as TcpiFeed (sig petahour-oracle, obs readers)
  participant RND as TcpiRound (sig petahour-oracle)
  participant CFG as OracleConfig (sig labs-ops)
  participant LED as PoolLedger batch (adapter read)

  TR->>ENG: trades of day d (trade_id, gpu_hours, price)
  ENG->>ENG: winsorize to 10% either side of the volume-weighted median, VWAP rounded half-even to 8 dp
  ENG->>ENG: sunset rule: under 500 GPU-h of trailing 30-day volume carries the previous answer forward
  ENG->>SD: sanity check against the reference band (the band is not the index)
  ENG->>ENG: local 25% limit (same rule as labs/DeviationTooLarge), inputsHash over the trades, methodologyHash = keccak256 of TCPI-v0.2-PoC
  ENG->>ENG: canonical text PETAHOUR-TCPI-V1, universe, index, day, asOf micros, answer, vol, meth, inputs, emergency, keysetHash
  par any 2 of 3 sign
    ENG->>S0: sign(message)
    S0-->>ENG: DER ECDSA secp256k1 over SHA-256 of the UTF-8 bytes, low-S
  and
    ENG->>S2: sign(message)
    S2-->>ENG: DER ECDSA signature
  end
  Note over S1: the third signer may be offline. Any 2 of 3 reach the threshold
  ENG->>PUB: publish request with sigs [(0, sig0), (2, sig2)], indexes strictly ascending
  PUB->>FEED: TcpiFeed_Publish(day, asOf, answer, volumeGpuHours, methodologyHash, inputsHash, emergency, sigs)
  Note over FEED: checks in order:<br/>1 answer <= 0 gives labs/NonPositive<br/>2 day <= latest.day gives labs/DayNotIncreasing<br/>3 asOf <= latest.asOf gives labs/AsOfNotIncreasing<br/>4 not isLedgerTimeGE asOf gives labs/FutureAsOf<br/>5 isLedgerTimeGE (asOf + 1 h) gives labs/StaleSubmission<br/>6 not emergency and bps > 2500 gives labs/DeviationTooLarge(bps)<br/>7 not quorumOk(msgHex, sigs, keyset) gives labs/QuorumNotMet
  FEED->>RND: create TcpiRound(roundId = previous + 1), its ensure clause re-verifies quorumOk
  FEED->>FEED: successor TcpiFeed with latest = TcpiLatest(roundCid, roundId, day, asOf, answer)
  Note over FEED,CFG: labs-ops is a feed reader, so P-L, P-T and P-A receive it. Labs never signs a Petahour contract
  LED->>FEED: fetch TcpiFeed (read-mostly data is fetched, never rewritten by Labs)
  LED->>CFG: fetch OracleConfig (haircutBps 8400, maxStaleness 2 days, expectedKeysetHash)
  LED->>LED: quotePure: keysetHash(keyset) == expectedKeysetHash else labs/KeysetMismatch, answer > 0 else labs/BadPrice, age at most 172800 s else labs/StalePrice(age)
  LED->>LED: isLedgerTimeLE (asOf + maxStaleness) else labs/StalePrice, fail-closed against ledger time
  Note over LED: Quote: pricePerHour = answer x 8400 / 10000 (3.68 gives 3.0912)<br/>price36 = answerAtoms x 8400 x 1e12 = 3.0912e24<br/>1e18 hour atoms x price36 / 1e36 = 3,091,200 loan atoms per GPU-hour<br/>age 172,800 s is fresh, 172,801 s is labs/StalePrice
```

What to look for:

- **Signatures are verified on-ledger twice**: in the `TcpiFeed_Publish` choice (checks 1 to 7) and again in the `ensure` of `TcpiRound` (defence in depth).
- **The signed message is domain-separated** (`PETAHOUR-TCPI-V1`) and contains the universe, index, day, **`asOf` in microseconds**, answer, volume, methodology and inputs hashes, emergency flag and the keyset hash (correction C4). Replays fail on the monotonic day and `asOf`.
- **Signer indexes must be strictly ascending**, so duplicates are impossible. Any two of the three signers suffice, and one may be offline.
- **Check order** (error ids): 1 `NonPositive`, 2 `DayNotIncreasing`, 3 `AsOfNotIncreasing`, 4 `FutureAsOf`, 5 `StaleSubmission` (asOf within 1 hour of ledger time), 6 `DeviationTooLarge` (skipped when `emergency`), 7 `QuorumNotMet`.
- **The adapter fails closed.** `quotePure` checks the keyset hash against `OracleConfig.expectedKeysetHash` (`KeysetMismatch`), a positive answer (`BadPrice`), and age at most 172,800 s (`StalePrice`). The 84% haircut gives `price36 = answerAtoms x 8400 x 1e12`, so 3.68 becomes 3.0912 and 1e18 hour atoms are worth 3,091,200 loan atoms.
- **Labs never signs a Petahour contract.** `labs-ops` is only a reader of the feed, so P-L, P-T and P-A receive it.

## 5 Reassignment

Source: [diagrams/seq_reassignment.mmd](diagrams/seq_reassignment.mmd).

```mermaid
%% Petahour Labs on Canton - reassignment between synchronizers (embedded in docs/04_sequences.md).
%% Source: ADR 7.5 and correction C6, design LIVE_SANDBOX_FACTS (Tier B), BUILD_SPEC d.3 reassign, d.4 sim/reassign.py (Tier A), notebook N41 to N43.
sequenceDiagram
  autonumber
  participant CL as Python client (JsonLedgerClient.reassign)
  participant P1 as sandbox participant (JSON 7575, sync-1 and sync-2)
  participant S1 as synchronizer-1 (Labs dedicated stand-in)
  participant S2 as synchronizer-2 (Global Synchronizer stand-in)
  participant P3 as sidebox participant (JSON 8864, sync-2 only)
  actor RED as redemption party (hosted on sidebox)

  Note over CL,RED: Rule R1: a pool's value-bearing contracts never span two synchronizers. Only non-pooled artefacts move.<br/>USDCx lives on the GS, so every DvP with USDCx runs there
  CL->>P1: POST /v2/commands/submit-and-wait-for-reassignment with UnassignCommand(contractId, source sync-1, target sync-2)
  P1->>S1: unassignment request. Every stakeholder must be hosted on a participant connected to both synchronizers
  S1-->>P1: unassignment committed by the signatories' participants
  P1-->>CL: JsUnassignedEvent(reassignmentId)
  rect rgb(255, 235, 235)
    Note over S1,S2: IN FLIGHT: the contract is inactive on both synchronizers. Using it fails with CONTRACT_NOT_FOUND.<br/>Unassign and assign are two transactions: there is no atomicity across synchronizers
  end
  CL->>P1: POST the same endpoint with AssignCommand(reassignmentId, source sync-1, target sync-2)
  P1->>S2: assignment request
  S2-->>P1: assigned, reassignment counter 1
  P1-->>CL: JsAssignmentEvent. Unassign plus assign measured at 0.71 s on the local sandbox
  CL->>P1: submit the transfer to the redemption party with synchronizerId = synchronizer-2
  P1->>S2: the transaction runs on exactly one synchronizer, here the GS stand-in
  S2->>P3: views for the stakeholders hosted on sidebox
  P3-->>RED: the holding is now visible to the redemption party
  alt a stakeholder is not hosted on the target synchronizer
    P1-->>CL: REASSIGNMENT_NOT_POSSIBLE (simulator) or a command rejection (sandbox)
  else the assign is never submitted (stall)
    Note over P1,P3: any stakeholder may submit the assign later. Runbook repair procedure for SC-23
  end
  Note over CL,RED: A disclosed contract carries a prescriptive synchronizer id. A mismatch gives DISCLOSED_CONTRACTS_SYNCHRONIZER_ID_MISMATCH:<br/>the client refreshes the disclosures and pins synchronizerId to the pool's synchronizer
```

What to look for:

- **Reassignment is two transactions, not one.** After the unassign and before the assign, the contract is inactive on both synchronizers, and using it fails with `CONTRACT_NOT_FOUND` (correction C6). The measured time on the local sandbox is 0.71 s.
- **Rule R1.** A pool's value-bearing contracts never span two synchronizers, so a stalled move cannot freeze pool value. Only non-pooled artefacts are moved. Because USDCx lives on the GS, every cash DvP runs on the GS.
- **Any stakeholder may submit the assign** after a stall. The repair procedure for SC-23 is in the runbook (`09_runbook.md`).
- **A disclosed contract carries a synchronizer id.** A mismatch gives `DISCLOSED_CONTRACTS_SYNCHRONIZER_ID_MISMATCH`, and the client refreshes the disclosure and pins `synchronizerId`.
- In the PoC the diagram is exercised live by notebook cells N41 to N43 on synchronizer-1 to synchronizer-2, and by the simulator including the stall scenario (`test_sim_reassign`).

Related: lifecycles in [05](05_state_machines.md), contracts in [03](03_uml.md), deployment in [02](02_technical_architecture.md).
