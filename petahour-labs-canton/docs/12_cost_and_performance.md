# 12 Cost and performance

| Field | Value |
|---|---|
| Decision | `design/ADR-001-citadel-gs.md`, section 9 (cost model), sections 7.5 and 10 (facts) |
| Contract | `design/BUILD_SPEC.md` section g.1 (this file), section d.4 (traffic model), section (e) cells N44 to N47 |
| Written | 2026-12-08 |
| Code | `offchain/petahour_canton/sim/traffic.py` (byte model and annual cost), `scripts/evm_baseline.json` (EVM gas), tests `tests/test_sim_traffic.py` and `tests/test_traffic_model.py` |
| Related | `06_implementation_plan.md` (when the benchmarks run), `07_test_plan.md` section 7.8 (gates), `09_runbook.md` (traffic top-ups, SC-18) |

---

## 1. Read this first: what is known and what is assumed

**No official Canton TPS or latency benchmark exists** for the Global Synchronizer (GS) or for a small CantonBFT synchronizer. This was checked on 2026-12-07 during the research phase and again when this document was written. What does exist is:

- **Documented limits** of the GS: 50 TPS global, 20 TPS per client, 2,000 kbps global, 880 kbps per client (GS documentation, 2026; a 100 TPS "TM2" step is still open).
- **A secondary-source load figure**: about 26 TPS on average in Q2 2026. We treat it as indicative only.
- **A handful of measured transaction sizes** (4,448 B and 8,554 B for the two USDCx transfer shapes; MainNet transaction size p50 35.5 KB and p99 57.5 KB). These come from research notes dated 2026-12-06 and are the only calibration data in this project.

Everything else in this document is **an assumption to be measured**. That includes the per-item size inside a batch, the commit latency of a batch, the number of operations per year, and the dollar cost per year. The model is deliberately simple so that it can be re-fitted when the benchmarks B1 to B6 (section 8) produce real numbers. The Python simulator in this project meters bytes with the same model; it is a teaching and planning tool, not a measurement of Canton.

Three words used throughout:

- **Traffic**: the unit the sequencer charges for. Every message a participant submits to the sequencer consumes bytes of traffic, bought in advance. On the GS the price is US$60 per MB (US$0.06 per KB).
- **Batch**: one Daml transaction in which the batcher applies up to 100 user intents to the pool in a fixed order. One batch means one commit, one envelope and one `PoolLedger` update (single writer, ADR 9.4).
- **Free tier**: each participant gets 200,000 B of traffic per 20-minute window at no charge on MainNet and TestNet (DevNet showed 400,000 B on 2026-12-06). It does not accumulate. It covers an occasional user action but not a batcher.

---

## 2. Anchors (measured or documented)

| Quantity | Value | Source and date |
|---|---|---|
| Preapproved Canton Coin or USDCx transfer | 4,448 B | Research verified 2026-12-06 |
| Propose-and-accept transfer | 8,554 B (+92%) | Same |
| MainNet-shaped CC transfer (registry party hosted by 13 nodes) | about 8.4 KB | Same |
| MainNet transaction size p50 and p99 | 35.5 KB and 57.5 KB | Same |
| Traffic price | US$60/MB = US$0.06/KB | GS documentation, 2026 |
| Free tier | 200,000 B per 20 minutes on MainNet and TestNet | Same |
| Minimum top-up | 200,000 B = US$12 | Same |
| Read-versus-write factor | 4 bp per recipient | Same |
| Confirmation responses | Free since 2026-03-02 | Same |
| GS caps | 50 TPS global, 20 TPS per client; 2,000 kbps global, 880 kbps per client | Same |
| Observed GS load | about 26 TPS average, Q2 2026 (secondary source) | Same |
| Dedicated synchronizer pricing | CIP-0129 (approved 2026-10-23) and CIP-0132 (approved 2026-11-24): dedicated synchronizers burn at list price from about Q1 2027 ("an ambitious estimate"), through a RegisteredSynchronizer with a paymaster; "no free traffic on a dedicated synchronizer" is low confidence | CIP texts |

The two measured transfer sizes matter because the whole model is calibrated on them: **one preapproved transfer costs about half a propose-and-accept transfer**, so the design uses preapproval for every outbound payment (ADR 7.5).

---

## 3. The byte model

### 3.1 Per transaction (simulator, BUILD_SPEC d.4)

```
bytes(tx) = A + sum over views of (B + C * payload_bytes(view)) * (1 + D * (recipients(view) - 1))
```

A Canton transaction is split into **views** (sub-transactions), and each view is encrypted separately for the participants that may see it (its informees). The model therefore has an envelope cost A per transaction, a fixed cost B per view, a cost C per byte of view payload (serialisation plus encryption), and an extra fraction D for each further recipient.

The four coefficients were fitted on 2026-12-08 to the three anchors (4,448 B, 8,554 B, 8.4 KB), with no free parameters left over:

| Coefficient | Value | Meaning |
|---|---|---|
| A | 575.8087 B | Envelope per transaction |
| B | 114.6374 B | Fixed bytes per view |
| C | 1.554 | Bytes per byte of payload |
| D | 0.096 | Extra fraction per additional recipient |

`test_sim_traffic.py` checks that the three anchors are reproduced within 10% and that the fit constants are those above. An exact fit to three points with four parameters says little about accuracy elsewhere. That is the main reason for benchmark B1.

### 3.2 Per batch (ADR 9.2)

```
bytes(batch) = F + B_items * v
```

- **F** is about 20 KB: archive and create of the lean `PoolLedger`, the delegation exercise, fetches of the feed and configuration contracts, and the envelope.
- **v** is 6 to 15 KB per item: the intent archive, the position or holding update, the allocation execution (with the registry admin as an informee), and the payout.

| Items in the batch | Bytes | Seconds of the 880 kbps (110 KB/s) per-client budget | Traffic cost at US$60/MB |
|---|---|---|---|
| 10 | 80 to 170 KB | 0.7 to 1.5 | US$4.80 to US$10.20 |
| 50 | **320 to 770 KB** | 2.9 to 7.0 | US$19.20 to US$46.20 |
| 100 | 620 KB to 1.5 MB | 5.6 to 13.8 | US$37.20 to US$91.20 |

(`tests/test_traffic_model.py::test_batch_bytes_model` checks the first columns; the cost column is the product with US$0.06/KB.)

Because the per-client **bandwidth** cap, not the TPS cap, bounds a batch, the batcher's default byte cap is 300 KB and adapts (section 7). At 50 items the model's upper figure of 770 KB is above the 300 KB default, so in practice the adaptive size will settle at roughly 18 to 46 items ((300 - 20) KB divided by 15 or 6 KB per item) until B1 shows the real per-item size.

### 3.3 What the simulator reports for the S6 scenario (model output, not a measurement)

The notebook cell N44 prints bytes and dollars per operation of the S6 run. The figures below are what the simulator returned on 2026-12-08 (`tables.per_op_table`, source "sim exact model"). They are the model applied to the simulator's own transactions.

| Operation | Calls | Bytes per call | USD per call |
|---|---|---|---|
| settle (batch with settlement) | 4 | 23,542 | 1.41 |
| borrow (batch) | 2 | 20,516 | 1.23 |
| post collateral (batch) | 2 | 18,144 | 1.09 |
| liquidate (bot) | 1 | 18,605 | 1.12 |
| repay | 1 | 18,598 | 1.12 |
| publish TCPI | 3 | 9,569 | 0.57 |
| attest passport | 1 | 8,534 | 0.51 |
| mint receipt | 2 | 2,327 | 0.14 |
| onboard (credential) | 1 each | about 2,450 | 0.29 |
| deposit senior or first-loss | 1 each | about 2,590 | 0.16 |

Single-operation batches of one item carry the fixed part F, so they are expensive per item; the cost model works because production batches carry many items.

---

## 4. Calibration plan

| Step | When | What | Effect on the model |
|---|---|---|---|
| C0 | Done (2026-12-08) | Fit A, B, C, D to the three anchors | Constants frozen in `traffic.py` with the fit date |
| C1 | P1, benchmark B2 | Measure `paidTrafficCost` per operation class on DevNet (SDK 3.7.3). Subtract the DevNet free tier of 400,000 B per 20 minutes explicitly. | Re-fit if any class is outside ±30% |
| C2 | P1, benchmark B1 | Measure serialised bytes per item class and per batch size on labs-shadow | Re-fit F and v; replace the 6 to 15 KB range with measured p50 and p99 |
| C3 | P2 | Compare TestNet bytes with C1 and C2 after the CIP-56 swap and audit fixes | Final constants for G4 |

If the measured bytes are more than 30% off the model, the model is re-fitted **before** P2 starts and the annual scenarios in section 5 are recomputed. This is a gate, not a courtesy (G1, `06_implementation_plan.md`).

---

## 5. Annual cost at the 2031 book (about US$80M of loans)

The 2031 book is the scale at which the ADR's economics are compared. It is not a forecast of the 2027 limited MainNet launch, which is capped and far smaller.

**Scenarios.**
- **L (lean):** preapproved payouts, batches of about 50 items, a daily settle.
- **H (heavy):** propose-and-accept payouts, batches of about 10 items, hourly settles and twice the rolls.

| Operation class | L ops/yr | L bytes/op | H ops/yr | H bytes/op |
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
| **Total** | **32,045 ops, 516 MB** (16.1 KB average) | | **172,880 ops, 3.66 GB** (21.2 KB average) | |
| **Cost at US$60/MB** | **US$30,940 = 3.9 bp** of the book | | **US$219,625 = 27 bp** | |

`annual_cost("L")` and `annual_cost("H")` in `traffic.py` reproduce these totals exactly, and `test_sim_traffic.py` and `test_traffic_model.py` check them (notebook cell N45).

**How to read it.**
- **L is affordable.** 3.9 bp a year is below the 10 bp licence that Labs pays Petahour.
- **H is material.** 27 bp a year exceeds that licence (concern C11 in the ADR). The levers that keep Labs near L are, in order of effect: preapproved payouts (about half the bytes of propose-and-accept), batching, the lean hot state of `PoolLedger`, daily rather than hourly settles, and monthly rather than weekly rolls.
- **Cost scales linearly** with the price and with bytes: `cost in bp = bytes per year x US$60/MB / book size`. A price change after CIP-0129 and CIP-0132 take effect moves both rows by the same factor. A book at one quarter of the 2031 size, with the same operation counts per loan, costs four times as many basis points. The table is therefore a statement about the 2031 book, not about the launch book.
- **Free tier.** 200,000 B per 20 minutes covers about 12 lean operations of 16.1 KB per window per participant (200,000 / 16,091 = 12.4). The ADR text says "about 13 lean ops an hour"; the arithmetic gives a per-window figure, so this document uses it. The batcher exceeds the free tier within seconds and pays from pre-funded traffic.
- **Top-ups.** Minimum top-up is 200,000 B (US$12). The runbook rule is to top up when the balance falls below three days of usage (SC-18; `09_runbook.md`).

---

## 6. Throughput and capacity

| Quantity | L | H | Cap or reference |
|---|---|---|---|
| Operations per second, yearly average | 0.0010 | 0.0055 | Orders of magnitude below 20 TPS per client |
| Bytes per second, yearly average | 16 B/s | 116 B/s | 110,000 B/s per client (0.015% and 0.11%) |
| Largest planned burst | One crash: 500 liquidations in priority batches of up to 100 | Same | Bandwidth: see below |

The yearly averages are tiny. **Bursts, not averages, are the design driver**: a crash concentrates liquidations, and one pool has one writer.

**Crash arithmetic (benchmark B4 scenario, model only).** 500 positions in 5 priority batches of 100 items each is 3.1 to 7.6 MB, so 28 to 69 seconds of the 880 kbps budget and US$186 to US$456 of traffic. Bandwidth is therefore not the binding limit; commit latency, contention and the monitor-to-bid path are, which is why the gate is "all liquidations committed in under 15 minutes" and not a throughput number.

**TPS headroom.** At 0.001 to 0.006 operations per second, Labs uses a negligible share of the GS's 20 TPS per-client cap. At a book where batches run back to back (one commit per few seconds), Labs would use well below 1 TPS. The ADR's trigger for a dedicated synchronizer (above 5 TPS for 7 days, G3) is an order of magnitude above anything in the L and H scenarios.

**GS-wide load.** The GS caps (50 TPS global) and the secondary-source average of about 26 TPS mean that the GS is already half used by others. A congestion event is a risk for the stale-price and liquidation paths (SC-19) and is covered by priority batches and the emergency print path.

---

## 7. Contention strategy (ADR 9.4)

Canton has no global mempool. A command that touches a contract that another command is using at the same moment is rejected, not queued. For a lending pool this would turn every busy second into failed transactions, so the design avoids contention by construction:

1. **Single writer per pool.** Only `Batch_Apply` and the escape lanes archive `PoolLedger`, `TreasuryLedger` and the satellite contracts. There is one batcher per pool.
2. **Per-user state is separate.** One `LoanPosition` per borrower position and one `TrancheHolding` per holding (a UTXO-style model). Users write only their own intents, so users never contend with each other.
3. **Read-mostly shared data is fetched, not archived:** `TcpiFeed`, `OracleConfig`, `PoolConfig`, `FreezeList`. A feed publish between preparation and commit of a batch causes one retry a day at most.
4. **Batches run back to back with an adaptive size K.** Start at 50. Halve on bytes above the cap or on a timeout. Double on success. Cap at 100.
5. **Priority batches for liquidations:** class 1 only, K about 100, driven by standing bids.
6. **Pool sharding** by (SKU, expiry bucket) parallelises batchers if one pool's commit latency becomes the limit.

**Retry map** (the batcher implements this; `test_batcher.py` checks the schedule):

| Failure | Action |
|---|---|
| `LOCAL_VERDICT_LOCKED_CONTRACTS`, `SEQUENCER_OVERLOADED`, `PARTICIPANT_BACKPRESSURE` | Exponential backoff from 250 ms, factor 2, capped at 8 s, with jitter |
| `CONTRACT_NOT_FOUND` or an inactive contract | Drop the stale reference, bisect the batch, quarantine the offender |
| Duplicate command | The batch already committed: read `batchSeq` and continue |
| Ledger time out of bounds | Re-stamp `batchTime` and resubmit |
| A disclosed contract on the wrong synchronizer | Refresh the disclosure |
| `labs/SeqMismatch` | Re-read `batchSeq` and rebuild the batch |

**Per-requester quota (SC-15).** At most five items per requester per batch are accepted; the excess is soft-rejected on the ledger with `labs/IntentQuotaExceeded`. Off-ledger, the Labs registry API and the batcher apply a per-party rate limit, with no hot on-ledger counter. Tests: T-BATCH-10, `test_batcher.py`.

**Duplicate submission (SC-20).** `commandId = sha256(poolId | batchSeq)` plus `expectedSeq` checked in Daml, so a retry after a timeout cannot apply a batch twice (T-BATCH-03).

---

## 8. Benchmark plan B1 to B6

All benchmarks start in Phase 1. Gates are copied from ADR 9.5 and `07_test_plan.md` section 7.8. Each benchmark records raw data (CSV per run, environment description, commit hash of the Daml packages) so that a result can be reproduced; a figure without raw data does not count toward a gate.

| ID | Where | What is measured | Method | Gate (pass) | If it fails |
|---|---|---|---|---|---|
| **B1** | labs-shadow: 4-node CantonBFT from the Apache-2.0 Canton 3.8 bundle, three participants (P-L, P-T, P-A) | Batch commit latency p50 and p99 for B = 1, 10, 50, 100; serialised bytes per item class (borrow, repay, deposit, settle, liquidate) | Replay the S6 and crash traces through the real batcher on the real ledger; 30 repetitions per size; read transaction sizes from the participant | Bytes within **±30%** of the model calibrated on the 4,448 B anchor | Re-fit A, B, C, D and F, v before Phase 2; rerun section 5 |
| **B2** | DevNet (SDK 3.7.3) | `paidTrafficCost` per operation class against the model | One of each class, 20 repetitions; subtract the free tier explicitly | Within **±30%** | Re-fit; report the gap in the G1 pack |
| **B3** | labs-shadow | 200 concurrent users, 10,000 intents: intent-to-commit p50 and p99; rate of locked-contract rejections | Load generator with the Python mocks; one batcher | Locked-contract rate about 0 with one batcher; p99 under 3 times p50 | Lower K, shard the pool, or add the Python-side queue; investigate any contention source |
| **B4** | labs-shadow | 40% price crash, 500 positions at 98% of limit, standing bids, K = 100 | Scenario s11 on the live ledger; the monitor flags, priority batches liquidate | All liquidations committed in **under 15 minutes**; bad debt lands in the same transactions | Raise K, tune the monitor, add a backstop bid; this is the SC-19 evidence |
| **B5** | labs-shadow | Fault injection: 1 of 4 sequencers down (live); 2 down (halt, safe); P-T down (live at threshold 2); P-T malicious plus P-A down (halt, safe) | Stop or isolate nodes; submit batches; compare with the simulator's prediction | Matches `test_sim_bft.py`, `test_sim_confirmation.py`, N35 and N36 | Fix the topology or the simulator, whichever is wrong |
| **B6** | labs-shadow, then DevNet | LSU rehearsal in the style of PV37 and PV38; package vetting; resume | Follow `09_runbook.md` section 7 on labs-shadow ahead of the PV38 window, then on DevNet | Downtime under **2 hours**; no lost intents | Amend the runbook; repeat before the next real LSU |

**What the benchmarks cannot show.** labs-shadow has four sequencers and no outside load. Its latency is not the GS's latency, and the GS carries other applications' traffic. B1 to B5 therefore bound the Labs-specific parts (bytes, contention, fault behaviour). They do not predict GS latency under load. TestNet and the first MainNet weeks supply that evidence; the plan's post-launch review (P3) records it.

**Instrumentation.** Record per batch: `batchSeq`, items by class, bytes, submit time, commit time, retry count, error ids. Record per participant: traffic balance and `paidTrafficCost`. The same record format feeds the monitor in production (dashboards for SC-18).

---

## 9. Comparison with the EVM version

The Solidity version of the Labs contracts ran the same S6 scenario on a local Anvil chain on 2026-11-07. Gas numbers are from that run (`scripts/evm_baseline.json`; execution gas only, with no L1 data fee).

| Step | Gas |
|---|---|
| Mint warehouse receipt | 228,123 |
| Wrap receipt (no equivalent on Canton: receipts are pledged directly) | 130,238 |
| Post collateral | 76,400 |
| Borrow | 204,428 |
| Repay | 74,866 |
| **One loan lifecycle** | **714,055** |

At illustrative parameters of 0.01 gwei and US$3,000 per ETH (the notebook lets you change them), 714,055 gas is about US$0.02. The ADR quotes "a few US cents" on Arbitrum once an L1 data fee is included. On Canton the model gives about 60 to 90 KB per loan lifecycle (mint, post, borrow, repay), so **US$3.6 to US$5.4**.

| Measure | EVM (L2, illustrative) | Canton (GS, model) |
|---|---|---|
| Cost of one loan lifecycle | US$0.02 execution only; a few cents with L1 data | US$3.6 to US$5.4 |
| Ratio | 1 | about 100 times at the ADR's "few cents"; up to about 250 times against execution gas alone |
| Payment settlement | Token transfer, not atomic with delivery of the receipt unless the contract does it | DvP in one transaction with USDCx (CIP-56 allocation) |
| Finality | Probabilistic on L2, then L1 finality | Deterministic after commit |
| Privacy | All state public | Per-party views; the borrower sees only their position |
| Institutional controls | Contract-level allow-lists | Namespace 2-of-3 governance, party-level identity, freeze list, hosting thresholds |

The ratio is a property of the choice of venue, not a defect of the design. ADR 12 decision 6 asks the project owner whether to accept it or to limit on-ledger operations (for example, monthly rolls only). Sections 5 and 10 give the numbers for that decision. The comparison is a demonstration only: gas price and ETH price are parameters, not quotes, and neither the L1 data component nor any L2 sequencer fee is included in the 714,055 figure.

---

## 10. Levers and open decisions

| Lever | Effect on cost | Cost to Labs | Owner |
|---|---|---|---|
| Preapproved payouts (CIP-56 `TransferPreapproval`) | About half the bytes of a payout | The receiver must create a preapproval once | Labs engineering lead |
| Larger batches (up to the byte cap) | Spreads the fixed part F over more items | Latency for the first item in the batch | Labs engineering lead |
| Daily instead of hourly settle | Removes about 8,400 settles a year (section 5, L and H) | Display values lag by up to a day; economics unchanged because accrual is lazy | Project owner |
| Monthly rolls | Cuts the borrow/repay/roll class, the largest line | Product decision | Project owner |
| Buy traffic directly or through a validator's paymaster (ADR 12 item 7) | Possible volume discount; adds a counterparty | Operational | Project owner |
| Dedicated synchronizer (P4, G3) | Removes GS contention; price after CIP-0129 and CIP-0132 is low confidence | Seven nodes to run; USDCx must be hosted natively | Project owner |

**Decisions needed before P3:** ADR 12 items 6 and 7 (accept about 100 times the per-operation cost of an L2, or limit operations; direct traffic purchase or paymaster). Both are cheap to decide once B2 has produced measured per-operation cost.

---

## 11. Sources and dates

| Fact | Source | As of |
|---|---|---|
| Transfer sizes 4,448 B, 8,554 B, MainNet p50 35.5 KB and p99 57.5 KB | Measurements cited in the research notes | 2026-12-06 |
| US$60/MB, free tier 200,000 B per 20 min, minimum top-up 200,000 B, 4 bp per recipient, free confirmations since 2026-03-02 | GS documentation | 2026 |
| GS caps 50 TPS, 20 TPS per client, 2,000 and 880 kbps | GS documentation | 2026 |
| About 26 TPS average load | Secondary source | Q2 2026 |
| CIP-0129 and CIP-0132 (dedicated synchronizer burn) | CIP texts | Approved 2026-10-23 and 2026-11-24 |
| GS CantonBFT quorum floor(2N/3)+1: N = 13 gives f = 4; N = 7 gives f = 2; N = 4 gives f = 1 | Protocol documentation | 2026-12 |
| Solidity S6 gas | `petahour-poc` end-to-end report | 2026-11-07 |
| No official TPS or latency benchmark for the GS or a small CantonBFT synchronizer | Research verification | 2026-12-07 |
