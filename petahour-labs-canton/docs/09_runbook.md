# 09 Runbook

| Field | Value |
|---|---|
| Decision | `design/ADR-001-citadel-gs.md`, sections 7.3 (parties), 7.6 (LSUs and upgrades), 8 (SC-01 to SC-25), 9.4 (retry map) |
| Contract | `design/BUILD_SPEC.md` section g.1 (this file) and section a.2 (sandbox) |
| Written | 2026-12-08 |
| Audience | Part A (sections 2 to 4): anyone running the PoC on a Mac. Part B (sections 5 to 9): the Labs operations team in production (Phase 1 onward). |
| Related | `11_install_guide.md` (setup), `08_threat_model.md` (why each procedure exists), `12_cost_and_performance.md` (traffic), `07_test_plan.md` (tests that back the controls) |

**Status of Part B.** Production does not exist yet. Part B is the procedure the plan commits to, written now so that it can be rehearsed on labs-shadow in Phase 1 (drills in section 10) and used on TestNet in Phase 2. Numbers marked *initial* are starting values to be tuned from benchmarks B3 and B5.

---

## 1. Conventions

**Roles** (the names of people are held in the on-call sheet, not in this repository):

| Role | Responsibility |
|---|---|
| Labs ops lead | Owns this runbook, the batcher, monitoring and LSU execution |
| On-call engineer | First responder; follows section 8 |
| Trustee operator | Runs P-T (independent trustee); one of three `labs-ops` votes |
| Administrator operator | Runs P-A (fund administrator); one of three `labs-ops` votes |
| Compliance officer | Runs `labs-kyc-officer`; freeze and unfreeze |
| Oracle lead (Petahour) | Runs the TCPI engine and the federation signers |
| Project owner | Decides on pause, parity or hardened mode, and incident communication |

**Rules that never bend.**
1. **Never turn off logging of our own actions** (SC-24). Participant audit logs and PQS history are kept 7 years.
2. **No single person changes the rules.** Package upgrades, oracle configuration, unfreeze, batcher rotation and pause need a 2-of-3 `OpsRules` vote (SC-01, SC-17).
3. **Never use `--dar` with `--multi-sync`** on the local sandbox (section 4).
4. **No topology changes, party hosting changes or DAR vetting inside a topology freeze** (section 7).
5. **A hard error stops the line.** `labs/ReserveMismatch`, `labs/TrancheSumMismatch` and `labs/NegativeState` are never retried. Stop the batcher and follow section 8.

**Severity.** *Sev 1*: funds at risk or the pool is halted. *Sev 2*: a control is degraded or a deadline is at risk. *Sev 3*: a warning with no user effect. Sev 1 pages the on-call engineer immediately and the Labs ops lead within 15 minutes.

---

# Part A. PoC on a Mac (Phase 0)

The PoC has two tiers (`11_install_guide.md`): **Tier A** is Python only (simulator, mocks and the exact reference pool). **Tier B** adds the live multi-synchronizer sandbox. All commands run from the project root.

## 2. Start

### 2.1 Tier A

```
make env            # checks Python 3.13, libraries, dpm, java, Rosetta; fails only on Tier A needs
make test-py        # offline tests; no network beyond 127.0.0.1
make notebook       # executes the notebook in Tier A; output goes to build/
```

### 2.2 Daml build and tests (outside Google Drive)

```
make build          # rsync daml/ to ~/.cache/petahour-labs-canton/daml, dpm build --all, DARs to build/dars/
make vectors traces build
make test-daml      # dpm test (JUnit and coverage) and dpm script --all
```

Edit Daml only under `daml/` in the project. The copy under `~/.cache/petahour-labs-canton/daml` is overwritten by every build.

### 2.3 Tier B (live sandbox)

```
make sandbox-up       # reuses a running sandbox, or starts one (state in build/sandbox/)
make sandbox-status   # versions and the synchronizers each participant is connected to
python3 -m pytest -m live tests
make notebook         # Tier B cells run when the sandbox is up
```

What `sandbox-up` does:
1. If `http://localhost:7575/livez` answers, it prints "reusing", writes `build/sandbox/ports.json` and `reused.json`, and changes nothing else. No pid file is written, so `make sandbox-down` will never stop that sandbox.
2. Otherwise it starts `dpm sandbox --multi-sync --json-api-port 7575 --canton-port-file ...` in the background and waits up to 120 s for "Canton sandbox is ready." Start-up takes 30 to 60 s.

The sandbox on a reference Mac (SDK 3.7.5, observed 2026-12-07):

| Participant | JSON API | Ledger gRPC | Admin | Synchronizers | Role in the PoC |
|---|---|---|---|---|---|
| `sandbox` | 7575 | 6865 | 6866 | synchronizer-1, synchronizer-2 | Labs participant |
| `pebblebox` | 7864 | 7865 | 7866 | synchronizer-1, synchronizer-2 | Petahour core and federation |
| `sidebox` | 8864 | 8865 | 8866 | synchronizer-2 only | USDCx registry (shows that GS-only stakeholders force settlement on the GS) |

synchronizer-1 stands in for a dedicated Labs synchronizer and synchronizer-2 for the Global Synchronizer (USDCx lives there). The sandbox uses a single-node sequencer, not CantonBFT: BFT behaviour is shown only in the Python simulator.

**Uploading DARs by hand.** The Python client does this for you (`World.live()`). To do it manually, once per synchronizer and per participant that hosts a stakeholder (7575 and 7864 for both synchronizers; 8864 for synchronizer-2 only):

```
curl -s -X POST "http://localhost:7575/v2/dars?vetAllPackages=true&synchronizerId=<synchronizer-id>" \
     -H "Content-Type: application/octet-stream" --data-binary @build/dars/<file>.dar
```

Read the synchronizer ids from `GET /v2/state/connected-synchronizers` (or from `make sandbox-status`).

**Parties.** Allocate with `POST /v2/parties` and `{"partyIdHint": "<hint>", "identityProviderId": "", "synchronizerId": "<id>"}`. Call it once per synchronizer with the **same** hint to host the party on both. **Always use a unique hint** (for example a run id suffix): the shared sandbox keeps parties and contracts from earlier runs.

## 3. Stop and reset

| Goal | Command | Notes |
|---|---|---|
| Stop the sandbox this project started | `make sandbox-down` | Stops only the process recorded in `build/sandbox/pid`, and only if its command line is `dpm sandbox --multi-sync`. SIGTERM first, SIGKILL after 30 s. A reused sandbox is left running. |
| Reset Tier A | Nothing to reset | Every `World.offline()` builds a fresh simulator. `World.fork()` makes a copy for side demos. |
| Reset Tier B state | Stop and start a sandbox that this project started, then upload the DARs again | A running ledger cannot be wiped in place. For a sandbox that someone else started, do not restart it; use new party hints. |
| Rebuild from scratch | `make clean all` | Removes `build/` and the local build directory (`~/.cache/petahour-labs-canton/daml`), then runs everything. While a project-started sandbox is alive, `make clean` keeps only that sandbox's runtime state (`build/sandbox/`, `LOCAL_BUILD/test/log` and `canton-ports.json`) and removes every build product, so the sandbox keeps running. |
| Clear a corrupt Daml cache | `rm -rf ~/.cache/petahour-labs-canton/daml/.daml` and `.daml` folders inside it, then `make build` | Never do this in the project tree under Google Drive: the build does not run there. |

## 4. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `Bad CPU type in executable` when running `damlc` | `damlc` 3.7.4 is an x86_64 binary; Rosetta 2 is missing | `softwareupdate --install-rosetta --agree-to-license` (once); then `make env` |
| `PACKAGE_SERVICE_CANNOT_AUTODETECT_SYNCHRONIZER` on upload | `--dar` was used with `--multi-sync` | **Never pass `--dar` with `--multi-sync`.** Start without it and upload per synchronizer through `POST /v2/dars?vetAllPackages=true&synchronizerId=<id>` |
| `PACKAGE_NAMES_NOT_FOUND` on a query | The DAR is not uploaded to that participant and synchronizer yet | Upload it (section 2.3) and retry |
| `INVALID_FIELD` on an event filter | A package-id form was used | Use the package-name form `#pkg-name:Module:Entity` |
| `make sandbox-up` times out | JVM start-up is slow, or the port is taken | Read `build/sandbox/sandbox.log`; raise `SANDBOX_WAIT_SECS`; check the next row |
| Port 7575, 7864 or 8864 already in use | Another sandbox (often a reused one) or another program | `lsof -nP -iTCP:7575 -sTCP:LISTEN`. If it is a sandbox, reuse it. If not, stop that program or start on another port with `SANDBOX_JSON_PORT=<port> make sandbox-up`. |
| Build fails with odd errors from `.daml/` or "file changed" in Google Drive | The Drive file provider breaks Daml's cache files | Build only through `make build` (it copies to `~/.cache/petahour-labs-canton/daml`). Do not run `dpm build` in the Drive folder. |
| `make test-daml` says the test DAR is missing | `make build` has not run or failed | Run `make build`; read `build/daml-build.log` |
| Java warnings on start | JDK 25 prints warnings; JDK 21 is the recommended version | Harmless. See `11_install_guide.md` section 9 |
| A time-dependent test cannot run live | The sandbox has no static time over the JSON API (`/v2/version` reports `staticTime: {"supported": false}`) | Run that case in Daml Script (`dpm test`, `setTime` and `passTime`) or in the simulator. This is documented in `07_test_plan.md` section 9. |
| `paidTrafficCost` is 0 | Traffic control is off on the sandbox | Expected. Use the model (`12_cost_and_performance.md`); B2 measures it on DevNet |
| `CONTRACT_NOT_FOUND` right after a reassignment | The contract is in flight (unassigned, not yet assigned) | Wait for the assign; this is the intended behaviour (N42, N43) |
| A party hint already exists | A leftover from an earlier run | Choose a new hint; the sandbox is shared |
| `ModuleNotFoundError: petahour_canton` | The notebook or script runs without `offchain/` on the path | Use `make notebook` (it exports `PYTHONPATH` and `PETAHOUR_ROOT`) or `pytest` from the project root |
| `make docs-check` fails on ids not found in code | A test id is listed in `07_test_plan.md` but not yet in `daml/test` or `tests/` | Add the test or correct the plan; the rule exists to keep them in step |

**Security note for the PoC (SDK 3.7.5).** The sandbox binds to localhost only and has no authentication; any `userId` works. Keep it that way: never expose ports 7575, 7864, 8864 or the gRPC ports. The Splice 0.10.5 urgent security patch (GS upgrade scheduled 2026-12-07) is not part of the local SDK sandbox, and a public disclosure of the fixed vulnerability is planned for 2026-12-17 (forum notice read 2026-12-06). Read it on that day and record in section 11 whether it affects SDK 3.7.5.

---

# Part B. Production operations (from Phase 1)

## 5. Batcher operations

The **batcher** is the one party (`labs-batcher`, hosted on P-L) that applies ordered batches of user intents to a pool through the single choice `BatcherDelegation.Batch_Apply`. Outcomes are computed by Daml, so a wrong batcher can delay but not fabricate (SC-02).

### 5.1 Daily start of day

1. Check each of the three participants answers its health endpoint and reports the expected SDK version.
2. Check `labs-ops` hosting and threshold: three hosts, confirmation threshold 2 (RB-04 command set).
3. Check the traffic balance covers at least 3 days of use (section 9.4).
4. Check the latest `TcpiFeed` round is under 24 h old and the latest `ReserveAttestation` matches.
5. Check there is no open hard error from yesterday.
6. Start the batcher. It reads `batchSeq` and `expectedSeq` first; it never starts from a cached value.

### 5.2 Normal operation

- Batches run back to back. Size K starts at 50 items, halves on bytes above the cap (300 KB default) or a timeout, doubles on success, and is capped at 100.
- Liquidations use priority batches (class 1 only, K about 100).
- Failures follow the retry map in `12_cost_and_performance.md` section 7. A hard error id stops the batcher and pages (rule 5).
- Per batch, the batcher logs `batchSeq`, items by class, bytes, commit latency, retry count and error ids.

**Metrics and thresholds** (*initial* values):

| Metric | Warn | Page |
|---|---|---|
| Oldest pending intent | 15 min | 1 h |
| Age of `lastBatchAt` with intents pending | 1 h | 12 h |
| Age of `lastBatchAt` (any) | 24 h | 40 h (escape lanes open at 48 h) |
| Batch commit latency p99 | 3 times the p50 | 6 times the p50 |
| Locked-contract rejection rate | Above 1% of batches | Above 5% |
| Traffic balance | Under 3 days of use | Under 1 day |
| Oracle age | 24 h | 40 h (a price older than 48 h fails closed) |

### 5.3 Pause new intents

Use when something is wrong but the ledger is safe (an upstream incident, a compliance hold, preparing for an LSU).
1. A member proposes `SetIntentsPaused True` through `OpsRules`; a second member approves (2-of-3).
2. Check: `IntentFactory_Submit` now fails with `labs/IntentsPaused` (T-GOV-04).
3. Let the batcher drain items already queued. Escape lanes (settle, repay, ForceSweep, cancel) still work.
4. To resume, repeat with `False`, then run the smoke batch (section 7.4).

### 5.4 Rotate the batcher

Use when the batcher key or host is suspect, or for planned maintenance.
1. Stop the current batcher. Let in-flight commands finish or time out.
2. Vote `RotateBatcher` (new batcher party) through `OpsRules`. For an emergency, the standby `labs-batcher-standby` hosted on P-T is enabled by the same vote.
3. Check the old batcher can no longer act (authorisation failure) and that `SetBatcherActive False` yields `labs/DelegationInactive` (T-BATCH-11).
4. Start the new batcher; it reads `batchSeq` from the ledger.
5. Run a 1-item smoke batch. Record the rotation, the vote ids and the time.

---

## 6. Oracle, compliance and monitoring operations

### 6.1 Daily TCPI publish
The Petahour engine produces the daily print. Two of three federation signers sign the domain-separated message (universe, index, day, signed `asOf`, emergency flag, keyset). `petahour-oracle` submits `TcpiFeed_Publish`. Check after each publish: the round exists, the adapter quote is fresh, and no `labs/` error appeared. Rejections have exact ids: `QuorumNotMet`, `DayNotIncreasing`, `AsOfNotIncreasing`, `FutureAsOf`, `StaleSubmission`, `DeviationTooLarge`, `NonPositive`, `KeysetMismatch`.

### 6.2 Oracle key rotation
Rotation changes the pinned `keysetHash`. Until the feed carries the new keyset, quotes against the old feed fail closed with `KeysetMismatch` (T-ORA-12), so rotate in a quiet window and in this order:
1. Generate the new signer key(s) in the federation's HSM; record the new keyset and its hash. Test sign and verify offline (the Python vectors give the expected message format).
2. Agree the time with the Oracle lead. Pause new intents if borrows could fail in the gap (section 5.3).
3. Vote `SetOracleConfig` (new keyset hash) through `OpsRules` (2-of-3).
4. Publish the first round with the new keyset and a higher day. Check the adapter returns a quote.
5. Unpause. Retire the old keys after one clean week; archive their public keys.
6. If a key is suspected stolen, do steps 3 and 4 first; accept the short fail-closed period.

### 6.3 Freeze and unfreeze
- **Freeze** is immediate: the compliance officer adds the party to `FreezeList`. The next batch rechecks eligibility at `batchTime` and soft-rejects the party's intents with `labs/NotEligible` (T-KYC-04).
- **Unfreeze** needs a 2-of-3 vote of `labs-compliance` (Labs compliance, Trustee, Administrator): one approval gives `VoteThreshold`, two succeed (T-KYC-05).
- **Renew** an expired credential through `Compliance_Renew` only after a new CLEAR `ScreeningResult` (T-KYC-06).

### 6.4 Escape-lane monitoring
If the batcher stops, users must still be able to get out. The escape lanes (settle, direct repay, ForceSweep for the licence, cancel) open when `lastBatchAt + 2 days < now` (T-ESC-01..05).
1. Alert thresholds are in section 5.2.
2. When `lastBatchAt` is older than 40 h with no batcher incident open, treat as Sev 2: prepare a user notice that the escape lanes open in 8 h and how to use them.
3. After the lanes open, check that at least one escape transaction can be built from the registry API's disclosure data (this is the test that proves the lane is usable, not only open).
4. Petahour's `PayLicence` may be submitted through the lane (`T-ESC-04`).

---

## 7. LSU procedure and package upgrades

**Logical Synchronizer Upgrades (LSUs)** move the Global Synchronizer to a new protocol version. Each is preceded by a **topology freeze**: party allocation, hosting changes, DAR uploads and node onboarding fail during the freeze. A Labs batcher that runs through it would fail confusingly, so we stop it first.

### 7.1 Calendar (UTC; sources and dates in `06_implementation_plan.md` section 4)

| Date | Event | Labs action |
|---|---|---|
| 2026-12-07 | GS upgrade to Splice 0.10.5 (Canton 3.7.6, urgent security patch) | No MainNet footprint yet. Track. |
| 2026-12-11 14:00 to after the LSU on 2026-12-12 | **PV37** topology freeze and LSU; removes EnableMultiSynchronizer | No topology change, hosting or DAR vetting on DevNet or TestNet. PoC is local only and unaffected. |
| 2027-01-18 | Splice 0.11 on MainNet | Re-run DevNet smoke tests; check CIP-56 DAR versions. |
| 2027-02-05 to 2027-02-06 | **PV38** freeze and LSU | Stop the batcher 2 h before the freeze. No DevNet deployments from 2027-02-04 to 2027-02-09. Rehearse the change on labs-shadow first (B6). |

Dates after the first two are forward schedules; confirm with the Super Validator calendar one week before.

### 7.2 Pre-checks (T-7 days to T-2 h)
1. Confirm the freeze time and the target Splice and Canton versions with the SV announcement.
2. Run the rehearsal (RB-06) on labs-shadow if the protocol version is new.
3. Check that the DARs in production are vetted by all three participants and that the new SDK accepts them (`POST /v2/dars/validate`).
4. Announce the maintenance window to members.
5. Check the traffic balance covers the window plus 3 days.

### 7.3 Procedure (from ADR 7.6)
1. **Pause new intents** (section 5.3), at least 2 h before the freeze.
2. **Drain** the queue: wait until no intent is pending, or let deadlines pass.
3. **Stop the batcher.**
4. **Snapshot the PQS** and record `batchSeq` for every pool.
5. **Verify `labs-ops` hosting threshold and keys**: three hosts, threshold 2, KMS access working from each operator.
6. Wait for the LSU to complete. Do not touch topology.
7. After the LSU, **validate packages**: `POST /v2/dars/validate`, and list package vetting on each participant (all three must show every Labs package vetted).
8. Run a **1-item smoke batch** (for example a settle on a test pool, or a 0-amount licence sweep, per the pool's smoke definition).
9. **Unpause**, restart the batcher, check `batchSeq` continues without a gap.
10. Post-check: oracle publish succeeds, `ReserveAttestation` matches, no hard errors; record the downtime. The B6 target is under 2 hours with no lost intents.

**No-go.** If step 7 or 8 fails, stay paused, escalate to Sev 1, and follow the package or sequencer playbook (section 8).

### 7.4 Package upgrades (outside LSUs)
1. Build the new DAR; run `dpm upgrade-check` against the deployed version.
2. Run `POST /v2/dars/validate` on each participant.
3. A member proposes the upgrade through `OpsRules`; a second approves (2-of-3) after reading the audit diff (SC-17).
4. Each of the three operators vets the package **independently** on its own participant. Do not copy a vetting decision between operators.
5. Run the smoke batch. Keep the old package vetted until the new one has run a full day.
6. Record the package ids and the vote.

---

## 8. Incident playbooks

Each playbook: **Detect**, **Contain**, **Recover**, **After**. Always record the time, who acted, and every vote.

### 8.1 Sequencer halt (SC-16)
- **Detect:** submissions time out across all participants; GS status page or SV channel reports an incident; B5-style symptoms.
- **Contain:** pause new intents; stop the batcher so it does not retry blindly. Funds are safe: a halt is a loss of liveness, not of safety.
- **Recover:** wait for the operators. Check `batchSeq` against the PQS before restarting; a duplicate command means the batch already committed, so read the sequence and continue. Run the smoke batch.
- **After:** if the halt lasted longer than 24 h, the escape lanes may open: follow 6.4. Review the oracle age and the liquidation backlog.

### 8.2 Participant down (SC-01)
- **Detect:** health check fails on P-L, P-T or P-A.
- **Contain:** one participant down leaves `labs-ops` live (threshold 2). Do not take a second participant down for maintenance. If P-L is the one down, the batcher is down: enable the standby on P-T (5.4).
- **Recover:** restart the node from its backup (section 9.3). Check it catches up and re-vets packages. Two participants down halts confirmation (safe): treat as Sev 1.
- **After:** check the KMS access of the recovered node and that no key was exposed.

### 8.3 `ReserveMismatch` page (SC-22)
- **Detect:** the batcher reports `labs/ReserveMismatch` (a hard error), or the daily `ReserveAttestation` does not match.
- **Contain:** **stop the batcher and pause intents.** Do not retry. Do not edit anything to make numbers match.
- **Recover:** read the ACS of `labs-ops` for USDCx holdings and compare with `PoolLedger` idle plus market cash and the treasury cash. Check for a registry-side action (freeze, burn), a wrong cash input (`CashInputMismatch`), or a code defect. Involve the registry admin and the custodian. Resolve by a 2-of-3 vote only after the cause is understood.
- **After:** add a regression test (identity case) and update `08_threat_model.md` (TH-44).

### 8.4 Stale oracle (SC-19, SC-04)
- **Detect:** oracle age warning at 24 h; a quote fails with `StalePrice` at 48 h.
- **Contain:** past 48 h borrows and liquidations fail closed. Pause new intents.
- **Recover:** ask the Oracle lead for the cause (engine, signers, data source). Publish a normal round if the move is within the 25% limit; otherwise follow 8.5. Check the adapter quote, unpause.
- **After:** review whether the monitor alert at 24 h arrived in time.

### 8.5 Emergency print and crash (SC-19)
- **Detect:** the TCPI engine proposes a move of more than 25% in a day; the monitor shows many positions near their limit.
- **Contain:** the Oracle lead and Labs ops lead agree the print. Two of three federation signers sign with the emergency flag; without it the publish fails with `DeviationTooLarge`.
- **Recover:** publish. The monitor flags unhealthy positions; the desk's backstop bid and the standing bids fill; priority batches (class 1, K about 100) liquidate. Bad debt is booked in the same transactions. Watch oracle age, utilisation and first-loss.
- **After:** compare with the B4 timeline. If liquidations take more than 15 minutes, review K, the monitor and the bid size. Consider hardened-mode rules if running in parity (ADR 12 item 1).

### 8.6 USDCx registry unreachable
- **Detect:** allocations fail to execute; cash transfers fail.
- **Contain:** pause new intents; Strict batches abort with no state change; Lenient batches soft-reject and cancel allocations (funds unlocked, T-BATCH-08, T-CASH-03).
- **Recover:** contact the registry operator; users can cancel intents (`PoolIntent_Cancel`, T-ESC-05). Check allocations have `settleBefore` and will expire.
- **After:** review exposure to a single registry (RR-2).

### 8.7 Traffic exhausted (SC-18)
- **Detect:** submissions fail for lack of traffic; the balance alert did not fire or was ignored.
- **Contain:** pause intents; the batcher stops itself.
- **Recover:** buy traffic (minimum top-up 200,000 B = US$12; size by 3 days of use plus the largest planned batch); confirm `paidTrafficCost` returns; resume.
- **After:** raise the alert margin; investigate a `paidTrafficCost` anomaly (RB-02).

### 8.8 Batcher compromise or misbehaviour (SC-02)
- **Detect:** unexpected batches, or intents ignored; the monitor shows order or class violations (these are refused by the ledger, so this is rare).
- **Contain:** rotate the batcher (5.4) immediately, then revoke the old delegation.
- **Recover:** compare the ledger's batch history with the intent list; every outcome is computed in Daml, so no fabricated outcome exists; look for censorship and information leakage (the batcher sees intents).
- **After:** rotate the keys of the old batcher host; review RR-5.

### 8.9 One Labs key suspected stolen (SC-01)
- **Detect:** KMS alert; an unexpected topology proposal; an operator's report.
- **Contain:** the other two operators check that no topology change was authorised; do not vote on anything proposed by the suspect key. Revoke the key in the KMS.
- **Recover:** rotate the participant signing key (topology transaction signed at threshold), rehost if needed. The key alone cannot act: `labs-ops` needs 2 of 3.
- **After:** if two keys are suspect, escalate to Sev 1 and pause (RR-3).

### 8.10 Reassignment stall (SC-23)
- **Detect:** a contract is unassigned and not assigned on the target synchronizer for more than 5 minutes (*initial*).
- **Contain:** use rule R1: no pool value contract is ever in flight except in a planned procedure, so this should affect only non-pooled artefacts.
- **Recover:** any stakeholder may submit the assign step. Use the reassignment id from the unassign result and submit the assign (`submit-and-wait-for-reassignment`, `AssignCommand`).
- **After:** note the delay; the simulator has a stall scenario for practice.

### 8.11 Suspected oracle forgery
- **Detect:** a round that does not match the engine's output.
- **Contain:** impossible to commit without 2 of 3 valid signatures, so the only case is two stolen federation keys. Pause intents, vote `SetOracleConfig` to a new keyset (6.2) to fail closed.
- **Recover:** rotate the federation keys; republish.
- **After:** review RR-3 and RR-4.

---

## 9. Keys, KMS and backup

### 9.1 Key inventory

| Key | Held in | Held by | Rotation | Loss impact |
|---|---|---|---|---|
| Namespace root keys (`labs-ops`, `labs-compliance`) | Offline, split by operator | Labs, Trustee, Administrator | On personnel change; ceremony | Cannot change topology; recoverable only with 2 of 3 |
| P-L signing key | AWS KMS | Labs | *Initial* 12 months, or on suspicion | One of three confirmations |
| P-T signing key | Securosys HSM (Canton KMS Driver) | Trustee | Same | Same |
| P-A signing key | GCP KMS | Administrator | Same | Same |
| `labs-treasury` keys (PartyToKeyMapping threshold 2) | 3 HSM keys | Three separate custodians | On personnel change | Treasury outflow blocked until quorum restored |
| Federation signer keys (3) | Federation HSMs | Petahour | Per 6.2 | New prints blocked |
| Batcher key | P-L KMS | Labs | On rotation (5.4) | Batching stops; standby takes over |

Each participant uses a **different KMS vendor** so one vendor or cloud failure cannot take two of three hosts (ADR 7.2).

### 9.2 Key ceremony and access
- Namespace roots are created and rotated in a witnessed ceremony; the record is signed by the three operators.
- Access to KMS keys is by role, with no standing access for developers; every use is logged (SC-24).
- Bootstrap of `labs-ops` follows ADR 7.3: create on P-L at threshold 1, create the configuration contracts, rehost on P-T and P-A, then raise the threshold to 2. Record each step in the change log below.

### 9.3 Backups
- **Participant databases:** daily full, with continuous log shipping where supported; encrypted; stored in a different region from the node.
- **PQS and audit logs:** retained 7 years (SC-24); write-once storage; access reviewed quarterly.
- **Topology snapshot:** export after every topology change and before every LSU.
- **Restore test:** once a quarter, restore one participant from backup on labs-shadow and check it syncs and validates (RB-04 includes the check).
- **Never** disable or truncate logs of our own actions.

### 9.4 Traffic
- Hold a pre-funded balance of at least 3 days of expected use. Alert at 3 days; page at 1 day (section 5.2).
- Alert on a `paidTrafficCost` anomaly: more than 2 times the 7-day median per operation class (*initial*).

---

## 10. Drills

The ADR verifies SC-17, SC-18 and SC-24 by drill, and SC-01 by a "runbook check". The other drills give operational evidence for controls that tests cover in code. Drills run on labs-shadow in Phase 1 and on TestNet in Phase 2 (evidence for gate G4). Results are filed with the date and the participants.

| ID | Controls | Scenario | Frequency | Pass criteria |
|---|---|---|---|---|
| RB-01 | SC-17 | Package upgrade: `dpm upgrade-check`, validate, 2-of-3 vote, independent vetting on all three participants, smoke batch. Include a malicious-package attempt that is refused. | Each release; at least once per quarter | All three vet independently; the smoke batch passes; the attempt without a vote fails |
| RB-02 | SC-18 | Traffic: let the balance fall below 3 days; the alert fires; top up; simulate a `paidTrafficCost` anomaly | Quarterly | Alerts within 5 min; top-up applied before 1 day of balance remains |
| RB-03 | SC-24 | Audit trail: show that participant logs and PQS history are retained and complete for a chosen day; try to find a way to disable logging of our own actions (there must be none) | Quarterly | Log complete; logging cannot be disabled by a single operator |
| RB-04 | SC-01 | `labs-ops` check: list hosting and threshold on all three participants; confirm KMS vendors differ; take one participant down and confirm batches still commit; take two down and confirm it halts safely; restore a participant from backup | Quarterly | Matches the simulator (`test_sim_confirmation.py`, N36) and B5 |
| RB-05 | SC-23 | Reassignment stall: unassign a non-pooled test contract, do not assign, then repair from another stakeholder | Twice a year | Assign completes; no pool value was in flight |
| RB-06 | SC-17, SC-02 | LSU rehearsal (B6): follow section 7.3 on labs-shadow for a PV37 or PV38 style change | Before each real LSU | Downtime under 2 h; no lost intents |
| RB-07 | SC-02 | Rotate the batcher to the standby and back | Twice a year | Old batcher refused; new batcher commits within 15 min |
| RB-08 | SC-19 | Stale oracle: stop publishing; alert at 24 h; fail closed at 48 h; emergency print restores | Twice a year | Alerts fire; liquidation path works after the print |
| RB-09 | SC-22 | Reserve mismatch: create a mismatch in a test pool (a registry-side hold); the batcher stops and pages | Twice a year | Hard error seen; no state change; recovery documented |
| RB-10 | SC-16 | Sequencer fault injection on labs-shadow: 1 of 4 down (live), 2 down (halt, safe), recover | Twice a year | Matches `test_sim_bft.py`, N35 and B5 |
| RB-11 | SC-04 | Oracle key rotation per 6.2 on labs-shadow | Yearly | Fail-closed gap under 15 min; adapter fresh after the first new round |
| RB-12 | SC-03 | Escape lane: stop the batcher on labs-shadow, wait for the grace period (shortened by configuration in the test pool), and exit through the lane | Twice a year | A user repays and a licence is swept without the batcher |

---

## 11. Facts and change log

| Date | Fact or change | Source |
|---|---|---|
| 2026-12-07 | Local sandbox facts: ports 7575, 7864, 8864; `--dar` fails with `--multi-sync`; static time unsupported; reassignment measured at 0.71 s | Local probe, SDK 3.7.5 |
| 2026-12-06 | PV37 freeze 2026-12-11 14:00 UTC, LSU 2026-12-12; PV38 freeze 2027-02-05, LSU 2027-02-06; Splice 0.11 on MainNet 2027-01-18 | SV announcements, verified 2026-12-06 |
| 2026-12-06 | Splice 0.10.5 (Canton 3.7.6) security patch; public disclosure planned for 2026-12-17 | Forum notice |
| 2026-12-08 | First version of this runbook | |
| (to fill) 2026-12-17 | Effect of the disclosed vulnerability on the local sandbox: not yet read | |
