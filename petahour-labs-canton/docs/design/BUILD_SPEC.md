# BUILD_SPEC: Petahour Labs on Canton (PoC, Phase 0)

Companion to `ADR.md`, ADR-001 "Citadel-GS". Status: frozen interface contract, dated 2026-12-07.

**Purpose.** Three engineers build in parallel without talking. The interface contract between them is:
- the package, module, template, choice and field names;
- the error ids;
- the JSON shapes in this file.

A name change needs an edit to this file first.

| Engineer | Owns | Consumes |
|---|---|---|
| **E1, Daml** | `daml/**`, `scripts/gen_vectors.py`, `scripts/gen_trace_module.py`, `tests/vectors/*` | Python reference numbers (section c), produced by E2's `reference.py` when it is ready; until then, the pins in this file |
| **E2, Python** | `offchain/petahour_canton/**`, `tests/test_*.py` | Daml names (section b), vector files from E1 |
| **E3, notebook and docs** | `notebooks/*`, `docs/**`, `Makefile`, `scripts/*.sh`, `scripts/check_diagrams.py`, `README.md` | E2's public API (section d), E1's DARs |

Phase 0 runs from 2026-12-07 to 2027-01-15. All work is local. No DevNet, TestNet or MainNet actions during the PV37 freeze (2026-12-11 14:00 UTC to 2026-12-12).

---

## 0. Global conventions

1. **Root:** `R` = the `petahour-labs-canton/` folder at the root of the compute_ex project (on the reference Mac it sits inside a Google Drive mirror).
2. **Build outside Drive.** Google Drive's file provider breaks `.daml/` caches. `make build` rsyncs `R/daml/` to `LOCAL_BUILD ?= $(HOME)/.cache/petahour-labs-canton/daml`, builds there, and copies the DARs back to `R/build/dars/`.
3. **Tools:**
   - `DPM ?= $(HOME)/.dpm/bin/dpm` (not on PATH);
   - SDK `3.7.5`, whose damlc 3.7.4 is x86_64 and needs Rosetta 2 on Apple Silicon (Rosetta was installed and checked on 2026-12-07);
   - JDK 21 recommended (25 works with warnings);
   - Python `/opt/anaconda3/bin/python3` (3.13).
4. **Python runtime dependencies (only):** stdlib, `requests`, `cryptography`, `pandas`, `matplotlib`.
   - Optional speed-up: `pycryptodome` for keccak, with a pure-Python fallback that is always tested.
   - Dev only: `pytest`, `nbclient`/`nbconvert`, `ipykernel`.
   - No `ecdsa` (not installed). No Docker. No FastAPI; the mock HTTP server is `http.server`.
5. **Template ids in JSON:** `#<package-name>:<Module.Path>:<Entity>`, for example `#petahour-labs-core:Labs.Pool.Ledger:PoolLedger`.
6. **Money and quantity scales.** Every quantity has one on-ledger type and one integer atom form. The kernel (b.3) computes only on atoms.

| Quantity | On-ledger type | Grid (enforced in `ensure`) | Atom (Numeric 0) | Atom unit |
|---|---|---|---|---|
| USD / USDCx amount | `Decimal` (= Numeric 10) | 6 dp | `usdAtoms` | 1e-6 USD (Solidity tUSD wei) |
| Senior / first-loss shares | `Numeric 12` | 12 dp (native) | `shareAtoms` | 1e-12 share (ERC-4626 offset 6 on 6-dp asset) |
| GPU-hours (receipt, collateral) | `Numeric 18` | 18 dp (native); whole hours at mint | `hourAtoms` | 1e-18 GPU-hour (wrapper's 1e18 per hour) |
| TCPI answer (USD per GPU-hour) | `Numeric 8` | 8 dp | `answerAtoms` | 1e-8 USD |
| Oracle price per GPU-hour (84%) | `Decimal` | exact (8 + 2 dp) | `price36` | Morpho scale: loan atoms x 1e36 per collateral atom |
| WAD rates, hurdle index, LLTV, incentive, APR | `Numeric 18` | 18 dp | `wad` | 1e-18 |
| bps parameters | `Int` | n/a | n/a | n/a |
| loanSeconds | `Numeric 0` | integer | itself | usd-atom x second |
| Time | `Time` | **whole seconds** for `batchTime`, `mintTime`, `asOf` (asserted) | seconds since the Unix epoch, as an Int | 1 s |

7. **Rounding rule (Solidity parity).**
   - Floor whenever a user is credited: shares minted on deposit, assets paid on redeem, maxBorrow, interest, fee, supply shares.
   - Ceil whenever a user is debited: shares burned on withdraw, borrow shares, debtOf, the liquidation repaid amount.
   - Each formula in b.9 names its direction.
8. **Error ids.** `labs/<Name>`, where `<Name>` is the Solidity custom error name when one exists. They are raised with `failWithStatus (FailureStatus errorId category message meta)`. `meta` carries numeric arguments as decimal text, for example `meta = fromList [("requested","81"),("available","80")]`. The category is `invalidArgument` for argument errors and `failedPrecondition` for state errors; see the table in b.4.
9. **Modes.**
   - `data Mode = Parity | Hardened`, set per pool in `PoolConfig`.
   - Parity reproduces Solidity exactly.
   - Hardened applies the documented fixes (H1 to H5 in b.9.12) and changes only the tests tagged `[hardened]`.

---

## (a) Folder layout

```
petahour-labs-canton/
  README.md                         quick start (Tier A in 3 commands), architecture summary, links to docs
  Makefile                          targets in (a.1)
  pyproject.toml                    name=petahour-canton, version=0.1.0, package-dir offchain/
  requirements.txt                  requests, cryptography, pandas, matplotlib  (+ optional: pycryptodome)
  .gitignore                        build/, .daml/, __pycache__/, *.executed.ipynb
  daml/
    multi-package.yaml              packages: ./iface ./core-stub ./mockcash ./labs ./test   (sdk-version: 3.7.5)
    iface/      daml.yaml  name: petahour-labs-iface      daml/Labs/Iface/{Types,Holding,Allocation,Transfer}.daml
    core-stub/  daml.yaml  name: petahour-core-stub       daml/Petahour/{Crypto,Oracle,Passport}.daml
    mockcash/   daml.yaml  name: petahour-labs-mockcash   daml/MockCash/Usdcx.daml
    labs/       daml.yaml  name: petahour-labs-core       daml/Labs/{Types,Errors,Math,Units,Time,Crypto}.daml
                                                          daml/Labs/{Governance,Membership,Oracle,Receipts,Reserve,Treasury}.daml
                                                          daml/Labs/Pool/{Config,State,Logic,Ledger,Position,Holding,Intent,Batch,Escape,Snapshot}.daml
                                                          daml/Labs/Liquidation.daml
    test/       daml.yaml  name: petahour-labs-test       daml/Test/{Setup,Vectors,Traces,Math,Oracle,Receipts,Lending,Fees,FirstLoss,
                                                                   Invariants,Batch,Escape,Hardened,Kyc,Attestation,Governance,Cash,S6,Mutants}.daml
  offchain/
    petahour_canton/                (section d)
  notebooks/
    petahour_labs_canton_poc.ipynb  (section e)
  tests/
    conftest.py, test_*.py          (section f)
    vectors/tcpi_vectors.json, attestation_vectors.json, eip712_vector.json, math_vectors.json, trace_*.json
  docs/                             (section g)
    diagrams/*.mmd *.puml *.drawio
  scripts/
    sandbox_up.sh  sandbox_down.sh  sandbox_status.sh  build_local.sh
    gen_vectors.py  gen_trace_module.py  run_notebook.sh  check_diagrams.py  evm_baseline.json (copied gas table)
  build/                            (generated) dars/, daml-junit.xml, daml-test-summary.json, coverage/, notebook outputs, sandbox/ports.json
```

Every `daml.yaml` has:
```yaml
sdk-version: 3.7.5
version: 0.1.0
source: daml
dependencies: [daml-prim, daml-stdlib]        # test adds daml-script
data-dependencies: [<relative paths to ../<pkg>/.daml/dist/<name>-0.1.0.dar>]
build-options: [--ghc-option=-Wunused-binds, --ghc-option=-Wunused-matches]
```
- Dependency order: iface, then core-stub, then mockcash (depends on iface), then labs (depends on iface and core-stub), then test (depends on all four plus daml-script).
- Interfaces live only in `iface`. This avoids the "not upgradeable" warning that comes from interfaces and templates sharing a package.

### a.1 Makefile targets (E3)
| Target | Action |
|---|---|
| `env` | Check python deps (import test), `$(DPM) version`, `java -version`, `arch -x86_64 /usr/bin/true` (Rosetta). Print a table and do not fail on optional items. |
| `build` | `scripts/build_local.sh`: rsync `daml/` to `$(LOCAL_BUILD)`, run `$(DPM) build --all` there, copy `*/.daml/dist/*.dar` to `build/dars/`, and write `build/dars/manifest.json` ({package-name: {file, packageId}} via `dpm damlc inspect-dar --json`). |
| `vectors` | `python3 scripts/gen_vectors.py`, which writes `tests/vectors/*.json` and `daml/test/daml/Test/Vectors.daml`. Deterministic, so re-running gives no diff. |
| `traces` | `python3 scripts/gen_trace_module.py`, which writes `daml/test/daml/Test/Traces.daml` from `tests/vectors/trace_*.json`. |
| `test-daml` | In `$(LOCAL_BUILD)/test`, run:<br>1. `$(DPM) test --junit ../../build/daml-junit.xml --show-coverage`<br>2. `$(DPM) script --dar build/dars/petahour-labs-test-0.1.0.dar --all --ide-ledger --static-time --json-test-summary build/daml-test-summary.json` |
| `test-py` | `python3 -m pytest -q tests` |
| `sandbox-up` / `sandbox-down` / `sandbox-status` | `scripts/sandbox_*.sh` (a.2) |
| `notebook` | `scripts/run_notebook.sh`: `jupyter nbconvert --to notebook --execute --ExecutePreprocessor.timeout=1200 notebooks/petahour_labs_canton_poc.ipynb --output ../build/petahour_labs_canton_poc.executed.ipynb` |
| `docs-check` | `python3 scripts/check_diagrams.py` (g.3) |
| `all` | env, build, vectors, traces, build, test-daml, test-py, notebook, docs-check. The second `build` picks up the generated Daml modules. |
| `clean` | Remove `build/` and `$(LOCAL_BUILD)`. |

### a.2 Sandbox scripts (E3)
`sandbox_up.sh`:
1. If `curl -sf localhost:7575/livez` succeeds, print "reusing" and exit 0.
2. Otherwise `export PATH=$HOME/.dpm/bin:$PATH` and start `dpm sandbox --multi-sync --json-api-port 7575 --canton-port-file build/sandbox/ports.json` from `$(LOCAL_BUILD)/test`, with nohup and the log in `build/sandbox/sandbox.log`.
3. Poll for up to 120 s for "Canton sandbox is ready." or `/livez` 200.
4. **Never pass `--dar` together with `--multi-sync`.**

`sandbox_down.sh` kills the PID written to `build/sandbox/pid`. `sandbox_status.sh` prints `/v2/version` and the connected synchronizers for ports 7575, 7864 and 8864.

---

## (b) Daml specification

### b.1 Package `petahour-labs-iface` (CIP-56-shaped shim)

The real `splice-api-token-*` DARs are not available offline. This package mirrors the CIP-56 V1 names and field names so that Phase 1 can swap to `splice-api-token-holding-v1` and `splice-api-token-allocation-v1` (data-dependencies) mechanically. Labs core depends **only** on this package for cash, never on MockCash.

`Labs.Iface.Types`
```haskell
data InstrumentId = InstrumentId with admin : Party; id : Text            deriving (Eq, Show)
data Lock = Lock with holders : [Party]; expiresAt : Optional Time; expiresAfter : Optional RelTime; context : Optional Text
data Metadata = Metadata with values : TextMap Text
emptyMetadata : Metadata
```
`Labs.Iface.Holding`
```haskell
data HoldingView = HoldingView with owner : Party; instrumentId : InstrumentId; amount : Decimal; lock : Optional Lock; meta : Metadata
interface Holding where viewtype HoldingView
```
`Labs.Iface.Allocation`
```haskell
data TransferLeg = TransferLeg with sender : Party; receiver : Party; amount : Decimal; instrumentId : InstrumentId; meta : Metadata
data SettlementInfo = SettlementInfo with executor : Party; settlementRef : Text; requestedAt : Time; allocateBefore : Time; settleBefore : Time; meta : Metadata
data AllocationSpecification = AllocationSpecification with settlement : SettlementInfo; transferLegId : Text; transferLeg : TransferLeg
data AllocationView = AllocationView with allocation : AllocationSpecification; holdingCids : [ContractId Holding]; meta : Metadata
data Allocation_ExecuteTransferResult = Allocation_ExecuteTransferResult with receiverHoldingCids : [ContractId Holding]; meta : Metadata
interface Allocation where
  viewtype AllocationView
  allocation_executeTransferImpl : ContractId Allocation -> Allocation_ExecuteTransfer -> Update Allocation_ExecuteTransferResult
  allocation_cancelImpl          : ContractId Allocation -> Allocation_Cancel -> Update ()
  allocation_withdrawImpl        : ContractId Allocation -> Allocation_Withdraw -> Update ()
  choice Allocation_ExecuteTransfer : Allocation_ExecuteTransferResult with extraArgs : Metadata
    controller (view this).allocation.settlement.executor, (view this).allocation.transferLeg.sender, (view this).allocation.transferLeg.receiver
    do allocation_executeTransferImpl this self arg
  choice Allocation_Cancel : () with extraArgs : Metadata
    controller (view this).allocation.settlement.executor, (view this).allocation.transferLeg.sender, (view this).allocation.transferLeg.receiver
    do allocation_cancelImpl this self arg
  choice Allocation_Withdraw : () with extraArgs : Metadata
    controller (view this).allocation.transferLeg.sender
    do allocation_withdrawImpl this self arg     -- implementations MUST refuse before settleBefore (lock)
```
`Labs.Iface.Transfer`. This is a preapproved one-step transfer. It is the Labs adapter point: the PoC implements it in MockUsdcx, and Phase 1 implements a USDCx adapter.
```haskell
data CashTransferResult = CashTransferResult with receiverHoldingCid : ContractId Holding; senderChangeCids : [ContractId Holding]
data CashRegistryView = CashRegistryView with admin : Party; instrumentId : InstrumentId
interface CashRegistry where
  viewtype CashRegistryView
  cashRegistry_transferPreapprovedImpl : ContractId CashRegistry -> CashRegistry_TransferPreapproved -> Update CashTransferResult
  nonconsuming choice CashRegistry_TransferPreapproved : CashTransferResult
    with sender : Party; receiver : Party; amount : Decimal; inputs : [ContractId Holding]; preapprovalCid : ContractId AnyPreapproval; reference : Text
    controller sender
    do cashRegistry_transferPreapprovedImpl this self arg
data PreapprovalView = PreapprovalView with admin : Party; receiver : Party; providers : [Party]
interface AnyPreapproval where viewtype PreapprovalView
```

### b.2 Package `petahour-core-stub` (Petahour core, read-only for Labs)

These are the sister entity's contracts. Labs never signs them. Labs reads them as an observer, or through explicit disclosure.

`Petahour.Crypto` (pure; also re-used by Labs through data-dependency)
```haskell
type HexText = Text
data Keyset = Keyset with keysetId : Text; keys : [HexText]; threshold : Int      -- keys: SPKI DER hex, lowercase
keysetHash : Keyset -> HexText
  -- DA.Crypto.Text.sha256 (toHex ("PETAHOUR-KEYSET-V1|" <> keysetId <> "|" <> intercalate "," keys <> "|t=" <> show threshold))
  -- DA.Crypto.Text.sha256 takes BytesHex and hashes the DECODED bytes, so this equals Python
  -- hashlib.sha256(text.encode("utf-8")).hexdigest(). Golden value in c.3.
quorumOk : HexText -> [(Int, HexText)] -> Keyset -> Bool
  -- msgHex, [(signerIndex, derSigHex)]; requires: indexes strictly ascending, each 0 <= i < length keys,
  -- count of (secp256k1 sig msgHex (keys !! i)) == True  >= threshold
quorumOkKeccak : HexText -> [(Int, HexText)] -> Keyset -> Bool    -- same, using secp256k1WithEcdsaOnly sig (keccak256 msgHex) pk
microsSinceEpoch : Time -> Int                                    -- convertRelTimeToMicroseconds (subTime t epoch)
```
- **Signature primitive.** `DA.Crypto.Text.secp256k1 : SignatureHex -> BytesHex -> PublicKeyHex -> Bool`. It hashes the message with SHA-256 and expects a DER signature and an SPKI DER public key.
- **Message encoding.** `toHex (t : Text)`, from the `HasToHex Text` instance in daml-stdlib 3.7.4 (LF 2.3), checked locally on 2026-12-07.
- **Python counterpart.** `ec.ECDSA(hashes.SHA256())` over the UTF-8 bytes, normalised to low-S. Keys come from `public_bytes(DER, SubjectPublicKeyInfo).hex()`.

**Canonical TCPI message.** ASCII, built with `show`:
```
"PETAHOUR-TCPI-V1|" <> universeId <> "|" <> indexId <> "|day=" <> show day
 <> "|asOf=" <> show (microsSinceEpoch asOf) <> "|answer=" <> show answer        -- Numeric 8 -> "3.68000000"
 <> "|vol=" <> show volumeGpuHours <> "|meth=" <> methodologyHash <> "|inputs=" <> inputsHash
 <> "|emergency=" <> (if emergency then "1" else "0") <> "|keyset=" <> keysetHash keyset
```
**Canonical attestation message.**
```
"PETAHOUR-ATTEST-V1|" <> universeId <> "|" <> passportId <> "|meas=" <> measurementHash <> "|eat=" <> eatHash
 <> "|nonce=" <> nonce <> "|issuedAt=" <> show (microsSinceEpoch issuedAt) <> "|validUntil=" <> show (microsSinceEpoch validUntil)
 <> "|keyset=" <> keysetHash keyset
```

`Petahour.Oracle`
```haskell
template TcpiRound
  with publisher : Party; readers : [Party]; keyset : Keyset; universeId : Text; indexId : Text
       roundId : Int; day : Int; asOf : Time; answer : Numeric 8; volumeGpuHours : Int
       methodologyHash : Text; inputsHash : Text; emergency : Bool; sigs : [(Int, Text)]
  where
    signatory publisher
    observer readers
    ensure answer > 0.0 && day > 0 && roundId > 0
        && quorumOk (toHex (tcpiMessage this)) sigs keyset         -- defence in depth (graft from P3)

template TcpiFeed
  with publisher : Party; readers : [Party]; indexId : Text; universeId : Text; keyset : Keyset
       maxDeviationBps : Int                                          -- 2500
       latest : Optional TcpiLatest                                   -- None before first round
  where
    signatory publisher
    observer readers
    choice TcpiFeed_Publish : (ContractId TcpiFeed, ContractId TcpiRound)
      with day : Int; asOf : Time; answer : Numeric 8; volumeGpuHours : Int
           methodologyHash : Text; inputsHash : Text; emergency : Bool; sigs : [(Int, Text)]
      controller publisher
      -- checks in order (error ids):
      --  1 answer <= 0                                 -> labs/NonPositive
      --  2 Some l: day <= l.day                        -> labs/DayNotIncreasing (meta last, got)
      --  3 Some l: asOf <= l.asOf                      -> labs/AsOfNotIncreasing
      --  4 not isLedgerTimeGE asOf                     -> labs/FutureAsOf
      --  5 isLedgerTimeGE (asOf + 1h)                  -> labs/StaleSubmission      (asOf must be within 1 h of ledger time)
      --  6 not emergency, Some l: bps > maxDeviationBps-> labs/DeviationTooLarge (meta bps)
      --       bps = floor(|answerAtoms - prevAtoms| * 10000 / prevAtoms)
      --  7 not (quorumOk msgHex sigs keyset)           -> labs/QuorumNotMet
      -- creates TcpiRound (roundId = prev+1) and successor feed with latest = Some TcpiLatest{roundCid, roundId, day, asOf, answer}
data TcpiLatest = TcpiLatest with roundCid : ContractId TcpiRound; roundId : Int; day : Int; asOf : Time; answer : Numeric 8
```
Solidity parity notes:
- `decimals = 8`.
- `updatedAt` is replaced by the signed `asOf`.
- `roundId` = previous + 1.
- Non-ascending or duplicate signer indexes are reported as `labs/QuorumNotMet`, as in Solidity, where order violations fail `verifyQuorum`.

`Petahour.Passport`
```haskell
template ComputePassport
  with registry : Party; readers : [Party]; passportId : Text; host : Party; sku : Text; gpuCount : Int
       suspended : Bool; teeKeyHex : Text
  where signatory registry; observer readers, host
        ensure gpuCount > 0
        choice Passport_SetSuspended : ContractId ComputePassport with flag : Bool controller registry
template AttestationState                                      -- one per passport, the allocator for monotonic issuedAt
  with registry : Party; readers : [Party]; passportId : Text; lastIssuedAt : Optional Time; keyset : Keyset; universeId : Text
  where signatory registry; observer readers
        choice Attestation_Record : (ContractId AttestationState, ContractId PodAttestation)
          with measurementHash : Text; eatHash : Text; nonce : Text; issuedAt : Time; validUntil : Time; sigs : [(Int, Text)]
          controller registry
          -- checks: issuedAt > lastIssuedAt (labs/AttestationReplay); validUntil > issuedAt (labs/BadValidity);
          --         isLedgerTimeGE issuedAt (labs/FutureAsOf); quorumOk (labs/QuorumNotMet)
template PodAttestation
  with registry : Party; readers : [Party]; passportId : Text; measurementHash : Text; eatHash : Text; nonce : Text
       issuedAt : Time; validUntil : Time; keyset : Keyset; universeId : Text; sigs : [(Int, Text)]
  where signatory registry; observer readers
        ensure quorumOk (toHex (attestationMessage this)) sigs keyset
```
`isAttested passport att t = att.passportId == passport.passportId && not passport.suspended && t <= att.validUntil`, which mirrors `validUntil >= now && !suspended`.

### b.3 Package `petahour-labs-mockcash`

`MockCash.Usdcx`. MockUsdcx is the PoC stand-in for USDCx, whose admin is `usdcx-admin`.
```haskell
template UsdcxRules with admin : Party; instrumentId : InstrumentId; readers : [Party]   -- id = "USDCx"
  where signatory admin
        observer readers      -- PoC: labs-ops and members. Production: explicit disclosure from the registry API.
        implements CashRegistry
        nonconsuming choice UsdcxRules_Mint : ContractId UsdcxHolding with owner : Party; amount : Decimal controller admin  -- test faucet / xReserve mint
        nonconsuming choice UsdcxRules_Allocate : ContractId UsdcxAllocation
          with sender : Party; inputs : [ContractId UsdcxHolding]; spec : AllocationSpecification controller sender
          -- archives inputs, creates a locked holding of exactly spec.transferLeg.amount (lock holders [executor], expiresAt settleBefore)
          -- plus change; creates UsdcxAllocation
        nonconsuming choice UsdcxRules_RequestPreapproval : ContractId UsdcxPreapproval
          with receiver : Party; providers : [Party] controller receiver
        nonconsuming choice UsdcxRules_LockForBid : ContractId UsdcxHolding
          with owner : Party; inputs : [ContractId UsdcxHolding]; amount : Decimal; lockHolder : Party; expiresAt : Time controller owner
        nonconsuming choice UsdcxRules_SpendLocked : (ContractId UsdcxHolding, Optional (ContractId UsdcxHolding))
          with owner : Party; lockHolder : Party; lockedCid : ContractId UsdcxHolding; amount : Decimal
               receiver : Party; preapprovalCid : ContractId UsdcxPreapproval
          controller owner, lockHolder   -- body asserts the fetched holding's owner/lock.holders match (labs/CashInputMismatch);
                                         -- returns (receiver holding, Some remaining locked holding | None). Used by StandingBid_Fill,
                                         -- where owner authority is chained from the bid's signatory.
template UsdcxHolding with admin : Party; owner : Party; amount : Decimal; lock : Optional Lock
  where signatory admin, owner
        ensure amount > 0.0 && onGrid6 amount
        implements Holding
        choice UsdcxHolding_Split, UsdcxHolding_Merge (controller owner; refuse when locked and not expired)
template UsdcxAllocation with admin : Party; spec : AllocationSpecification; lockedCid : ContractId UsdcxHolding
  where signatory admin, spec.transferLeg.sender
        observer spec.settlement.executor, spec.transferLeg.receiver
        implements Allocation   -- execute: archive locked holding, create holding (admin, receiver) of amount
                                -- cancel: unlock back to sender; withdraw: only when isLedgerTimeGE settleBefore (else labs/AllocationLocked)
template UsdcxPreapproval with admin : Party; receiver : Party; providers : [Party]
  where signatory admin, receiver
        observer providers
        implements AnyPreapproval
```
`cashRegistry_transferPreapprovedImpl`:
1. Sum the inputs, which must be owned by `sender`, unlocked, and on this instrument. Otherwise fail with `labs/CashInputMismatch`.
2. Require sum >= amount (`labs/InsufficientCash`).
3. Archive the inputs, using sender authority from the controller and admin authority from the rules signatory.
4. Exercise `UsdcxPreapproval_Receive with amount; reference` (controller `admin`; nonconsuming) on `preapprovalCid`. Its body runs with the preapproval's signatories `admin, receiver`, so it can create `UsdcxHolding admin receiver amount None`.
5. Create one change holding for `sender` if there is a remainder.

This is the 1-step preapproved shape: 4,448 B class against 8,554 B for propose/accept.

### b.4 Package `petahour-labs-core`: foundations

#### `Labs.Types`
```haskell
data Mode = Parity | Hardened                                        deriving (Eq, Show)
data PoolId = PoolId with sku : Text; bucket : Text                  deriving (Eq, Ord, Show)   -- e.g. PoolId "B200" "2027Q1"
data Tranche = Senior | FirstLoss                                    deriving (Eq, Show)
data MemberTier = Participant | Protocol | MarketMaker               deriving (Eq, Show)
data ScreeningDecision = Clear | Review | Deny                       deriving (Eq, Show)
data BatchMode = Strict | Lenient                                    deriving (Eq, Show)
data OpClass = ClsCure | ClsLiquidation | ClsDeposit | ClsRelease | ClsBorrow | ClsRedeem | ClsHousekeeping  deriving (Eq, Ord, Show, Enum)
```

#### `Labs.Errors`
```haskell
labsFail : Text -> FailureCategory -> [(Text, Text)] -> a     -- failWithStatus (FailureStatus ("labs/" <> name) cat name (TextMap.fromList meta))
data Rejection = Rejection with errorId : Text; meta : [(Text, Text)]   deriving (Eq, Show)
reject : Text -> [(Text,Text)] -> Either Rejection b                    -- soft form for Lenient batches
```
Error-id table: the Solidity map and the client retry map. "Category" is the `FailureCategory`. "Client" is the action of the Python client and orchestrator.

| errorId | Solidity origin | Category | Client |
|---|---|---|---|
| labs/NotEligible | NotEligible(who) | failedPrecondition | do not retry; surface to compliance |
| labs/ZeroAmount | ZeroAmount | invalidArgument | do not retry |
| labs/InsufficientLiquidity | InsufficientLiquidity | failedPrecondition | retry after liquidity changes; next batch |
| labs/InsufficientCollateral | InsufficientCollateral | failedPrecondition | do not retry |
| labs/PositionHealthy | PositionHealthy | failedPrecondition | drop the liquidation |
| labs/InvalidFee | InvalidFee | invalidArgument | config error |
| labs/InvalidYield | InvalidYield | invalidArgument | config error |
| labs/InvalidLicence | InvalidLicence | invalidArgument | config error |
| labs/LicenceUnpaid | LicenceUnpaid(due) | failedPrecondition | top up the treasury, then retry |
| labs/StillHasValue | StillHasValue | failedPrecondition | drop |
| labs/BadExpiry, labs/NotAttested, labs/SkuMismatch, labs/ExceedsPhysicalCapacity | GPUWarehouseReceipt | failedPrecondition | drop |
| labs/ReceiptExpired, labs/WrongSku | GPUReceiptWrapper | failedPrecondition | drop |
| labs/NonPositive, labs/DayNotIncreasing, labs/DeviationTooLarge, labs/QuorumNotMet | TCPIOracle | invalidArgument / failedPrecondition | publisher fixes the inputs |
| labs/BadPrice, labs/StalePrice | TCPIPriceAdapter | failedPrecondition | wait for a print; the emergency path applies |
| labs/ExceededMaxWithdraw, labs/ExceededMaxRedeem | OZ ERC4626ExceededMaxWithdraw/Redeem | failedPrecondition | drop |
| labs/InsufficientShares | OZ ERC20InsufficientBalance | failedPrecondition | drop |
| labs/InsufficientCollateralBalance, labs/InsufficientIdle, labs/FirstLossUnderflow, labs/InsufficientSupplyShares | Solidity arithmetic underflow (panic 0x11) | failedPrecondition | drop |
| labs/NotCurator, labs/NotTreasury | AccessControl | failedPrecondition | drop |
| labs/AsOfNotIncreasing, labs/FutureAsOf, labs/StaleSubmission, labs/KeysetMismatch, labs/AttestationReplay, labs/BadValidity, labs/AttestationStale, labs/BailmentMismatch, labs/BucketMismatch | Canton-new | mixed | drop |
| labs/ScreeningNotClear, labs/InstitutionalOnly, labs/FrozenParty | Canton-new (fixes edge 12) | failedPrecondition | drop |
| labs/SeqMismatch | Canton-new | failedPrecondition | batcher re-reads `batchSeq`; treat a committed duplicate as success |
| labs/LedgerTimeSkew, labs/TimeRegression | Canton-new | failedPrecondition | re-stamp `batchTime`, then resubmit |
| labs/BatchOrderViolation, labs/BatchTooLarge, labs/DelegationInactive, labs/PoolMismatch | Canton-new | invalidArgument | batcher bug; alert |
| labs/IntentExpired, labs/IntentQuotaExceeded, labs/IntentsPaused, labs/AllocationMismatch, labs/RequestedAtSkew, labs/BadDeadline, labs/SlippageExceeded, labs/AllocationLocked | Canton-new | failedPrecondition | user resubmits |
| labs/ReserveMismatch, labs/TrancheSumMismatch, labs/NegativeState | Canton-new invariants (**hard** in both modes) | failedPrecondition | page on-call; pause pool |
| labs/MathOverflow, labs/MathDomain, labs/OffGrid | kernel | invalidArgument | drop the item; alert if repeated |
| labs/EscapeNotOpen | Canton-new | failedPrecondition | wait for grace |
| labs/CashInputMismatch, labs/InsufficientCash, labs/InsufficientTreasuryCash | cash | failedPrecondition | drop |

Canton or transport errors (Python `ledger/errors.py`, retry map):

| Code | Action |
|---|---|
| `LOCAL_VERDICT_LOCKED_CONTRACTS`, `SEQUENCER_OVERLOADED`, `PARTICIPANT_BACKPRESSURE`, HTTP 429/503 | Exponential backoff: 250 ms base, factor 2, cap 8 s, full jitter, at most 8 tries |
| `CONTRACT_NOT_FOUND`, `LOCAL_VERDICT_INACTIVE_CONTRACTS` | Refresh the cids from the ACS. If an intent-owned cid is gone, drop that item. Otherwise bisect. |
| `DUPLICATE_COMMAND` / `SUBMISSION_ALREADY_IN_FLIGHT` | Wait, then read `batchSeq`. If advanced, success. |
| `LOCAL_VERDICT_LEDGER_TIME_OUT_OF_BOUND`, `INVALID_LEDGER_TIME` | Re-stamp `batchTime = floor(now)` and resubmit |
| `DISCLOSED_CONTRACTS_SYNCHRONIZER_ID_MISMATCH`, `PRESCRIBED_SYNCHRONIZER_ID_MISMATCH` | Refresh disclosures; pin `synchronizerId` to the pool's synchronizer |
| `DAML_INTERPRETATION_ERROR` with a `labs/*` id | Map through the table above |

#### `Labs.Math`: the exact atom kernel (E1). The Python twin is `atoms.py` (E2).
```haskell
type Atom = Numeric 0
maxAtom : Atom            -- 99999999999999999999999999999999999999.0  (10^38 - 1)
pow10 : Int -> Atom       -- table lookup 0..37, else labs/MathDomain
floorDiv : Atom -> Atom -> Atom      -- a >= 0, c > 0; q = a / c  (Numeric 0 '/' rounds half-even); if q * c > a then q - 1 else q
ceilDiv  : Atom -> Atom -> Atom      -- let q = floorDiv a c in if q * c < a then q + 1 else q
modA     : Atom -> Atom -> Atom      -- a - floorDiv a c * c
mulDivFloor, mulDivCeil : Atom -> Atom -> Atom -> Atom
  -- preconditions: a >= 0, b >= 0, c > 0 else labs/MathDomain
  -- fast path: b == 0 || a <= floorDiv maxAtom b  ->  floorDiv (a*b) c  (resp. ceilDiv)
  -- wide path: limbs base L = 10^9, little-endian [Atom]; toLimbs a, toLimbs b; schoolbook multiply with carry
  --            (each partial product < 10^18, column sums < 10^20); requires c < 10^29 else labs/MathDomain;
  --            long division from most significant limb: r < c, (r * L + limb) < 10^38 so it fits; quotient limbs;
  --            remainder r_final; result = fromLimbs q (> maxAtom -> labs/MathOverflow); ceil adds 1 iff r_final > 0
min', max' : Atom -> Atom -> Atom
subFloor0 : Atom -> Atom -> Atom     -- max 0 (a - b)
```
Reference vectors (`tests/vectors/math_vectors.json`, 500 cases, from Python `atoms.py` with `random.Random(20261207)`) cover:
- both paths and the boundaries 10^37, 10^38 - 1 and c = 10^29 - 1;
- c = 10^24 (`WAD x OFF`) and c = `WAD x YEAR`.

Each case has the form `{a, b, c, floor, ceil}`, or `{..., error: "labs/MathDomain"}` for expected failures.

#### `Labs.Units`
```haskell
onGrid6 : Decimal -> Bool                -- cast @10 (castAndRound @6 x) == x
usdToAtoms : Decimal -> Atom             -- if not onGrid6 x then labs/OffGrid else shift @0 (cast @6 x)
atomsToUsd : Atom -> Decimal             -- cast @10 (shift @6 a)
sharesToAtoms : Numeric 12 -> Atom       -- shift @0
atomsToShares : Atom -> Numeric 12       -- shift @12
hoursToAtoms : Numeric 18 -> Atom        -- shift @0
atomsToHours : Atom -> Numeric 18        -- shift @18
wadToAtoms : Numeric 18 -> Atom ; atomsToWad : Atom -> Numeric 18
answerToAtoms : Numeric 8 -> Atom        -- shift @0
roundUsdDown, roundUsdUp : Decimal -> Decimal   -- to the 6-dp grid (floor / ceil on atoms of x*1e10 / 1e4)
viewAmount18, viewAmount12 : Numeric n -> Decimal  -- truncating display conversion for CIP-56 HoldingView.amount (display only)
```
`shift : Numeric n1 -> Numeric n2` is exact ("does not overflow or underflow", per the stdlib source). `cast` raises on loss of precision.

#### `Labs.Time`
```haskell
epoch : Time                                   -- datetime 1970 Jan 1 0 0 0
toSeconds : Time -> Int                        -- floor (micros / 1_000_000); assert whole seconds where noted
secondsBetween : Time -> Time -> Int           -- t1 - t0 in whole seconds; negative -> labs/TimeRegression
assertWholeSeconds : Time -> Update ()         -- micros mod 10^6 == 0 else labs/LedgerTimeSkew
requireLedgerTimeNear : Time -> Update ()      -- ok <- isLedgerTimeGE t; ok2 <- isLedgerTimeLT (addRelTime t (seconds 60)); else labs/LedgerTimeSkew
year : Int = 31_536_000
```
**Ledger-time pattern.** Deterministic computations use an explicit `batchTime` or `mintTime` argument, bounded against ledger time with `isLedgerTimeGE` and `isLedgerTimeLT`. Contracts never call `getTime` inside a batch. Freshness predicates use `isLedgerTimeLE (asOf + maxStaleness)`, which is fail-closed.

### b.5 `Labs.Governance` (DSO pattern; labs-ops never submits)
```haskell
template OpsRules
  with ops : Party; members : [Party]; threshold : Int          -- members = [labs-m-labs, labs-m-trustee, labs-m-admin]; threshold 2
  where signatory ops; observer members
        ensure threshold >= 2 && threshold <= length members && unique members
        nonconsuming choice OpsRules_Propose : ContractId OpsVote
          with proposer : Party; action : OpsAction; expiresAt : Time
          controller proposer                     -- elem proposer members else labs/NotMember
        nonconsuming choice OpsRules_Execute : OpsResult
          with executor : Party; voteCid : ContractId OpsVote
          controller executor                     -- member; vote.approvals >= threshold (labs/VoteThreshold); isLedgerTimeLT vote.expiresAt (labs/VoteExpired)
                                                  -- archives the vote, performs `action` with ops authority
template OpsVote with ops : Party; members : [Party]; action : OpsAction; proposer : Party; approvals : [Party]; expiresAt : Time
  where signatory ops; observer members
        choice OpsVote_Approve : ContractId OpsVote with approver : Party controller approver   -- member, not yet approved
data OpsAction
  = CreatePool with config : PoolConfigData; batcher : Party; issuer : Party; snapshotReaders : [Party]
      -- validates InvalidFee (origination > 500 or curator > 5000), InvalidYield (0 or > 10000), InvalidLicence (> 100)
      -- creates PoolConfig, PoolLedger (zero state, hurdleIndex = 1e18 atoms, lastAccrual = lastSettled = now arg), TreasuryLedger,
      --         IntentFactory, BatcherDelegation, satellites
  | SetBatcherActive with delegationCid : ContractId BatcherDelegation; active : Bool
  | RotateBatcher with delegationCid : ContractId BatcherDelegation; newBatcher : Party
  | SetIntentsPaused with factoryCid : ContractId IntentFactory; paused : Bool
  | SetOracleConfig with cfgCid : ContractId OracleConfig; expectedKeysetHash : Text   -- key rotation of the federation
  | RegisterPassport with indexCid : ContractId PassportIndex; passportId : Text
  | CreateIssuerDelegation with issuer : Party; mode : Mode; universeId : Text
  | CreateMonitorDelegation with monitor : Party; poolId : PoolId
  | UpdatePoolOps with configCid : ContractId PoolConfig; maxItems : Int; maxPerRequester : Int; escapeGrace : RelTime
      -- non-economic only; economic params are immutable per pool (Solidity immutables)
template BatcherDelegation with ops : Party; batcher : Party; poolId : PoolId; active : Bool
  where signatory ops; observer batcher
        nonconsuming choice Batch_Apply : BatchResult with ledgerCid : ContractId PoolLedger; args : BatchArgs
          controller batcher
          do unless active (labsFail "DelegationInactive" ...)
             l <- fetch ledgerCid; unless (l.poolId == poolId) (labsFail "PoolMismatch" ...)
             exercise ledgerCid PoolLedger_ApplyBatch with args
template MonitorDelegation with ops; monitor; poolId; liquidators : [Party]
  where signatory ops; observer monitor
        nonconsuming choice Monitor_Flag : ContractId LiquidationOpportunity   -- see b.12
```
**PoC bootstrap.** In Daml Script and in the sandbox, `labs-ops` is single-hosted, so the setup script creates `OpsRules` and runs `CreatePool` through a vote, exactly as in production. Multi-hosting at threshold 2 is demonstrated only in the simulator; the sandbox JSON API cannot set hosting thresholds.

### b.6 `Labs.Membership`. KYC is mandatory (fixes edge 12).
```haskell
template ScreeningResult with provider : Party; compliance : Party; subject : Party; caseRef : Text   -- 16 hex, no PII
       decision : ScreeningDecision; investorClass : Text; country : Text; flags : [Text]; screenedAt : Time
  where signatory provider; observer compliance
template LabsMember with compliance : Party; ops : Party; member : Party; tier : MemberTier; caseRef : Text
       kycExpiry : Time; flags : [Text]; version : Int
  where signatory compliance; observer member, ops
template FreezeList with compliance : Party; ops : Party; frozen : Set Party; version : Int
  where signatory compliance; observer ops                -- exactly one active instance (archive-and-replace only)
template ComplianceDelegation with compliance : Party; officer : Party; ops : Party; members : [Party]; threshold : Int
  where signatory compliance; observer officer
        nonconsuming choice Compliance_Issue : ContractId LabsMember
          with screeningCid : ContractId ScreeningResult; tier : MemberTier; kycExpiry : Time controller officer
          -- decision /= Clear -> labs/ScreeningNotClear ; investorClass /= "institutional" -> labs/InstitutionalOnly
          -- country "TW" requires flag "LEGAL-REVIEW:TW-VASA" present in screening.flags (copied to credential)
          -- archives the ScreeningResult (single use)
        nonconsuming choice Compliance_Renew   : ContractId LabsMember with credentialCid; kycExpiry controller officer
        nonconsuming choice Compliance_Freeze  : ContractId FreezeList with freezeCid; party controller officer    -- immediate
        nonconsuming choice Compliance_Unfreeze : ContractId FreezeList with freezeCid; party; approvals : [Party] controller officer
          -- approvals must contain >= threshold of `members` (labs/VoteThreshold). In the PoC the approval parties
          -- co-submit (actAs approvals); production uses a ComplianceVote mirroring OpsVote.
```
- `eligibleAt (cred, freeze, p, t) = cred.member == p && t <= cred.kycExpiry && not (Set.member p freeze.frozen)`. This mirrors `tier != None && !frozen && kycExpiry >= now`.
- Protocol members (labs-treasury, labs-desk) get `tier = Protocol`.
- A Petahour-core credential (a different template and signatory) never satisfies Labs eligibility.

### b.7 `Labs.Oracle` (adapter)
```haskell
template OracleConfig with ops : Party; indexId : Text; feedPublisher : Party; universeId : Text
       expectedKeysetHash : Text; haircutBps : Int; maxStaleness : RelTime                -- 8400; days 2
  where signatory ops; ensure haircutBps > 0 && haircutBps <= 10000
data Quote = Quote with answer : Numeric 8; asOf : Time; roundId : Int; emergency : Bool
                        pricePerHour : Decimal         -- answer * haircutBps / 10000, exact (3.68 -> 3.0912)
                        price36 : Atom                 -- answerAtoms * haircutBps * 10^12  (== Solidity price(); 3.68 -> 3.0912e24)
quotePure : OracleConfig -> Keyset -> Optional TcpiLatest -> Time -> Either Rejection Quote
  -- order: keysetHash keyset /= expectedKeysetHash -> KeysetMismatch; latest None or answer <= 0 -> BadPrice;
  --        age = secondsBetween asOf now; age > maxStalenessSeconds -> StalePrice (meta age)
fetchQuote : ContractId TcpiFeed -> OracleConfig -> Time -> Update (Either Rejection Quote)
  -- fetch feed; feed.publisher == cfg.feedPublisher && feed.indexId == cfg.indexId (else KeysetMismatch);
  -- pure result; additionally fresh <- isLedgerTimeLE (addRelTime asOf maxStaleness); not fresh -> Left StalePrice
```
Check: 1e18 hour atoms x 3.0912e24 / 1e36 = **3,091,200** loan atoms. The stale boundary: age exactly 172,800 s is fresh; 172,801 s is `StalePrice` with `age = 172801`.

### b.8 `Labs.Receipts`: capacity registry and direct pledge (no wrapper)

**Wrapper vs direct: the decision is direct pledge.**
- The wrapper existed only because Morpho needs ERC-20 collateral.
- Its defects are listed as edge 3: units fungible across expiries, expired units still valued, and anyone with units can unwrap any receipt.
- In Daml, a position can hold heterogeneous liens directly. Pledged receipts keep passport, expiry and bailment provenance, partial seizure splits the lien with a clean title chain, and there is one fewer contract and transaction per operation, which means fewer bytes.
- Parity is preserved because collateral is counted in hour atoms (1e18 per GPU-hour), exactly like wrapped units.
- The wrapper's pins map as follows: 100 h receipt to 100e18 collateral atoms; wrapping an expired receipt maps to `labs/ReceiptExpired` at post.

```haskell
template PassportIndex with ops : Party; registered : Set Text
  where signatory ops
        choice PassportIndex_Register : (ContractId PassportIndex, ContractId CapacityRegistry) with passportId : Text controller ops
          -- member -> labs/AlreadyRegistered ; creates CapacityRegistry with encumberedHours = 0
template CapacityRegistry with ops : Party; passportId : Text; encumberedHours : Int; receiptsIssued : Int
  where signatory ops                                               -- encumbered is never released (Solidity parity, edge 1)
template BailmentRecord with custodian : Party; readers : [Party]; passportId : Text; host : Party
       gpuHours : Int; expiry : Time; bailmentHash : Text; location : Text
  where signatory custodian; observer readers
template ReceiptMintRequest with host : Party; ops : Party; requestId : Text; passportId : Text; sku : Text
       gpuHours : Int; expiry : Time; bailmentCid : ContractId BailmentRecord
  where signatory host; observer ops
        choice MintRequest_Cancel : () controller host
        choice MintRequest_Fill : ContractId WarehouseReceipt with receiptId : Text; custodian : Party; bailmentHash : Text controller ops
template IssuerDelegation with ops : Party; issuer : Party; active : Bool; mode : Mode; universeId : Text
  where signatory ops; observer issuer
        nonconsuming choice Issuer_ApproveMint : ContractId WarehouseReceipt
          with requestCid : ContractId ReceiptMintRequest; capacityCid : ContractId CapacityRegistry
               passportCid : ContractId ComputePassport; attestationCid : ContractId PodAttestation
               credentialCid : ContractId LabsMember; freezeCid : ContractId FreezeList; mintTime : Time; receiptId : Text
          controller issuer
```
`Issuer_ApproveMint` checks run in Solidity order:
0. `assertWholeSeconds mintTime`; `requireLedgerTimeNear mintTime`; `active`.
1. `expiry <= mintTime`: `labs/BadExpiry`.
2. If `not (isAttested passport att mintTime)`: `labs/NotAttested`. The attestation's passportId must match. **Hardened only:** if `mintTime - att.issuedAt > 3600 s`: `labs/AttestationStale`.
3. `passport.sku /= request.sku`: `labs/SkuMismatch`.
4. `physical = floor(gpuCount x (toSeconds expiry - toSeconds mintTime) / 3600)` and `available = max 0 (physical - encumberedHours)`. If `gpuHours > available`: `labs/ExceedsPhysicalCapacity` with meta requested and available.
5. Host eligibility (`eligibleAt`): `labs/NotEligible` with meta who. Solidity checks the recipient in `_mint`, after the capacity check.
6. Bailment: `passportId`, `host`, `gpuHours >= requested` and `expiry` must match. Otherwise `labs/BailmentMismatch`.

Effects:
- replace `CapacityRegistry` with `encumbered += gpuHours` and `receiptsIssued += 1`;
- exercise `MintRequest_Fill`, which creates the `WarehouseReceipt` with signatories `ops` and `host` (authority from the request's signatory plus the ops controller).

```haskell
template WarehouseReceipt with registry : Party; owner : Party; custodian : Party; receiptId : Text; passportId : Text
       sku : Text; gpuHours : Numeric 18; expiry : Time; bailmentHash : Text
  where signatory registry, owner; observer custodian
        ensure gpuHours > 0.0
        interface instance Holding for WarehouseReceipt where
          view = HoldingView owner (InstrumentId registry ("GWR-" <> sku)) (viewAmount18 gpuHours) None
                   (Metadata (fromList [("receiptId",receiptId),("expiry",show expiry),("passportId",passportId)]))
        choice Receipt_OfferTransfer : ContractId ReceiptTransferOffer with newOwner : Party controller owner
        choice Receipt_Split : (ContractId WarehouseReceipt, ContractId WarehouseReceipt) with hours : Numeric 18 controller owner
template ReceiptTransferOffer with receipt : WarehouseReceipt; receiptCid : ContractId WarehouseReceipt; newOwner : Party
  where signatory receipt.registry, receipt.owner; observer newOwner
        choice ReceiptOffer_Accept : ContractId WarehouseReceipt with credentialCid : ContractId LabsMember; freezeCid : ContractId FreezeList
          controller newOwner          -- eligibleAt else labs/NotEligible; archive receiptCid; create with owner = newOwner
        choice ReceiptOffer_Withdraw : () controller receipt.owner
template PledgedReceipt with registry : Party; owner : Party; custodian : Party; poolId : PoolId; positionId : Text
       receiptId : Text; passportId : Text; sku : Text; gpuHours : Numeric 18; expiry : Time; bailmentHash : Text
  where signatory registry, owner; observer custodian
        choice Pledged_Release : (PledgedLot, Optional (ContractId PledgedReceipt)) with hours : Numeric 18 controller registry
          -- 0 < hours <= gpuHours; returns released data; re-creates remainder (authority: registry+owner signatories)
data PledgedLot = PledgedLot with receiptId : Text; passportId : Text; sku : Text; hours : Numeric 18; expiry : Time; bailmentHash : Text; custodian : Party
```
The caller of `Pledged_Release` creates the recipient's `WarehouseReceipt` inside a context that has the recipient's authority: `PoolIntent_Fill` for withdrawals and liquidations, or `StandingBid_Fill`. A split receipt gets the id `receiptId <> "/" <> show n`.

### b.9 `Labs.Pool.*`: the exact port (the core of the spec)

#### b.9.1 Constants (atoms)
`VS = 1_000_000` (market virtual shares), `VA = 1`, `OFF = 1_000_000` (vault offset 10^6), `WAD = 10^18`, `BPS = 10_000`, `YEAR = 31_536_000`, `ORACLE_SCALE = 10^36`.

#### b.9.2 `Labs.Pool.Config`
```haskell
data PoolConfigData = PoolConfigData with poolId : PoolId; mode : Mode; maturity : Time
       cashInstrument : InstrumentId; cashRegistryCid : ContractId CashRegistry; opsPreapprovalCid : ContractId AnyPreapproval
       lltvWad : Numeric 18           -- 0.625
       aprWad : Numeric 18            -- 0.12
       incentiveWad : Numeric 18      -- 1.126760563380281690  (= 1/(0.3*0.625+0.7), Morpho formula, floor at 18 dp)
       originationFeeBps : Int        -- 50   (cap 500)
       curatorFeeBps : Int            -- 1000 (cap 5000)
       seniorYieldBps : Int           -- 800  (1..10000)
       licenceBps : Int               -- 10   (cap 100)
       curator : Party; treasury : Party; petahour : Party; oracleCfgCid : ContractId OracleConfig
       escapeGrace : RelTime          -- days 2
       maxItems : Int                 -- 100
       maxPerRequester : Int          -- 5
       flNoticeSeconds : Int          -- Hardened: 604800 (7 d); Parity: 0
       minFirstLossBps : Optional Int -- Hardened option (open decision #2); Parity: None
       paymentDates : [Time]          -- Hardened: voluntary-settle days; Parity: []
       snapshotReaders : [Party]
template PoolConfig with ops : Party; config : PoolConfigData
  where signatory ops                 -- immutable: never archived (hot-state minimisation: fetched, not rewritten)
```

#### b.9.3 `Labs.Pool.State`
```haskell
data MarketState = MarketState with
  tSA : Atom; tSS : Atom; tBA : Atom; tBS : Atom          -- totals (supply assets/shares, borrow assets/shares)
  lastAccrual : Time; loanSeconds : Atom; badDebtTotal : Atom
  marketCash : Atom                                       -- tokens the "market" holds; invariant marketCash >= tSA - tBA
data VaultState = VaultState with
  idle : Atom                                             -- vault idle cash
  seniorSupply : Atom                                     -- senior share atoms incl. curator fee shares
  curatorFeeShares : Atom                                 -- of which held in the treasury book
  firstLossCapital : Atom; highWater : Atom; hurdleIndex : Atom; lastSettled : Time
  badDebtBooked : Atom; badDebtCovered : Atom
  flSupply : Atom; flGeneration : Int
data TreasuryState = TreasuryState with cash : Atom; licencePaid : Atom
data PositionState = PositionState with borrowShares : Atom; collateral : Atom; feePaidUpTo : Atom; lots : [(ContractId PledgedReceipt, PledgedLot)]
data Waterfall = Waterfall with pool, absorbed, mark, fee, excess, firstLoss, senior : Atom
```
The vault is the **only** supplier (merged ledger). Its market supply shares equal `tSS`, which fixes issue #14 by construction.

#### b.9.4 Views. These are pure and never mutate; they mirror the Solidity `view` functions.
```
dt(t0,t)               = secondsBetween t0 t
interest(m,t)          = mulDivFloor m.tBA (aprWadAtoms * dt(m.lastAccrual,t)) (WAD * YEAR)
viewSA(m,t)            = m.tSA + interest(m,t)          viewBA(m,t) = m.tBA + interest(m,t)
loanSecondsView(m,t)   = m.loanSeconds + m.tBA * dt(m.lastAccrual,t)
vaultSupplyAssets(m,t) = mulDivFloor m.tSS (viewSA + VA) (m.tSS + VS)
debtOf(p,m,t)          = mulDivCeil p.borrowShares (viewBA + VA) (m.tBS + VS)
valuedCollateral(p,t)  = Parity: p.collateral ; Hardened: sum of lot hours (atoms) with expiry > t       -- H1
maxBorrow(p,q,t)       = mulDivFloor (mulDivFloor (valuedCollateral p t) q.price36 ORACLE_SCALE) lltvWadAtoms WAD
healthy(p,m,q,t)       = p.borrowShares == 0 || debtOf(p,m,t) <= maxBorrow(p,q,t)         -- price consulted only if shares > 0
hurdle(v,t)            = if v.seniorSupply == 0 then WAD
                         else v.hurdleIndex + mulDivFloor v.hurdleIndex (seniorYieldBps * dt(v.lastSettled,t)) (BPS * YEAR)
waterfall(s,t):
  pool         = v.idle + vaultSupplyAssets(m,t)
  capital0     = if v.flSupply == 0 then 0 else v.firstLossCapital
  newLoss      = m.badDebtTotal - v.badDebtBooked
  absorbed     = min newLoss capital0 ;  capital = capital0 - absorbed
  mark         = subFloor0 v.highWater absorbed
  fee          = if pool > mark then floorDiv ((pool - mark) * curatorFeeBps) BPS else 0
  beforeExcess = subFloor0 pool capital
  excess       = if capital /= 0 then (let cap = mulDivFloor (v.seniorSupply + OFF) (hurdle v t) (WAD * OFF) - 1 + fee
                                       in if beforeExcess > cap then beforeExcess - cap else 0) else 0
  firstLoss    = capital + excess ;  senior = beforeExcess - excess
feeShares(w,v)         = if w.fee == 0 then 0 else mulDivFloor w.fee (v.seniorSupply + OFF) (subFloor0 w.senior w.fee + 1)
toShares(a,w,v,r)      = mulDiv_r a (v.seniorSupply + feeShares w v + OFF) (w.senior + 1)
toAssets(s,w,v,r)      = mulDiv_r s (w.senior + 1) (v.seniorSupply + feeShares w v + OFF)
flToShares(a,w,v,r)    = mulDiv_r a (v.flSupply + OFF) (w.firstLoss + 1)
flToAssets(s,w,v,r)    = mulDiv_r s (w.firstLoss + 1) (v.flSupply + OFF)
licenceAccrued(m,t)    = mulDivFloor (loanSecondsView m t) licenceBps (BPS * YEAR)
licenceDue(m,tr,t)     = subFloor0 (licenceAccrued m t) tr.licencePaid
```

#### b.9.5 Mutators (pure; `Either Rejection`)
```
accrue(m,t)       : m{ loanSeconds = loanSecondsView m t, tSA = viewSA m t, tBA = viewBA m t, lastAccrual = t }
settle(s,t)       :                                                        -- ComputeCreditVault._settle
  w = waterfall s t ; fs = feeShares w v
  if m.badDebtTotal /= v.badDebtBooked then v.badDebtBooked := m.badDebtTotal ; v.badDebtCovered += w.absorbed
  v.firstLossCapital := w.firstLoss
  v.highWater        := if w.fee /= 0 then w.pool else w.mark
  v.hurdleIndex      := hurdle v t            -- evaluated with OLD seniorSupply and OLD lastSettled
  v.lastSettled      := t
  v.seniorSupply += fs ; v.curatorFeeShares += fs
  if w.firstLoss == 0 then let price = mulDivFloor (w.senior + 1) (WAD * OFF) (v.seniorSupply + OFF)   -- post-mint supply
                           in when (price > v.hurdleIndex) (v.hurdleIndex := price)
marketSupply(s,x,t)   : x == 0 -> ZeroAmount ; v.idle < x -> InsufficientIdle ; m := accrue m t
                        sh = mulDivFloor x (m.tSS + VS) (m.tSA + VA) ; tSS += sh ; tSA += x ; idle -= x ; marketCash += x
marketWithdraw(s,x,t) : x == 0 -> ZeroAmount ; m := accrue m t ; sh = mulDivCeil x (m.tSS + VS) (m.tSA + VA)
                        sh > m.tSS -> InsufficientSupplyShares ; tSS -= sh ; tSA -= x (x > tSA -> InsufficientLiquidity)
                        m.tBA > m.tSA -> InsufficientLiquidity ; marketCash -= x ; idle += x
raiseCash(s,a,t)      : if v.idle < a then marketWithdraw s (a - v.idle) t else s
```

#### b.9.6 Operations. These are exact ports. **Error precedence equals the Solidity modifier and body order.** "pre" means computed on the state before the embedded `settle`.

| Op | Algorithm |
|---|---|
| `OpSeniorDeposit a` (ERC4626.deposit, then `_deposit`) | eligible else NotEligible; a == 0 -> ZeroAmount (Canton guard; OZ would mint 0); `sh = toShares(a, w_pre, v, Floor)`; `settle`; pull a (idle += a); mint sh to requester (seniorSupply += sh); `highWater += a`. Fill: sharesMinted = sh. |
| `OpSeniorWithdraw a, holdings` | bal = sum of listed Senior holdings (owner = requester); `maxW = toAssets(bal, w_pre, Floor)`; a > maxW -> ExceededMaxWithdraw (meta max); `sh = toShares(a, w_pre, Ceil)`; `settle`; `raiseCash a`; sh > bal -> InsufficientShares; burn sh (change re-minted); idle -= a; pay a; `highWater -= min a highWater`. |
| `OpSeniorRedeem s, holdings` | s > bal -> ExceededMaxRedeem; `a = toAssets(s, w_pre, Floor)`; then as withdraw with (a, s). |
| `OpFirstLossDeposit a` | eligible; a == 0 -> ZeroAmount; `sh = flToShares(a, w_pre, Floor)`; `settle`; mint sh with generation = v.flGeneration (flSupply += sh); `fundFirstLoss`: firstLossCapital += a, highWater += a, idle += a. |
| `OpFirstLossWithdraw a, holdings` | Only current-generation holdings count, else GenerationStale. `maxW = flToAssets(bal, w_pre, Floor)`; a > maxW -> ExceededMaxWithdraw; `sh = flToShares(a, w_pre, Ceil)`; [Hardened H2: requestedAt + flNoticeSeconds > now -> FirstLossNotice; latest quote emergency and asOf within 7 d -> FirstLossLocked]; `releaseFirstLoss`: settle, then firstLossCapital -= a (a > capital -> FirstLossUnderflow), highWater -= min a highWater, raiseCash a, idle -= a; burn sh; pay a. |
| `OpFirstLossRedeem s, holdings` | s > bal -> ExceededMaxRedeem; `a = flToAssets(s, w_pre, Floor)`; then as FL withdraw. |
| `OpPostCollateral positionId, receipts` | eligible; empty list -> ZeroAmount; per receipt: owner == requester (CashInputMismatch), sku == pool sku (WrongSku), expiry > now (ReceiptExpired), expiry <= maturity (BucketMismatch); collateral += hours atoms; archive receipts and create PledgedReceipt lots. **No accrual** (Solidity `supplyCollateral` does not accrue). |
| `OpWithdrawCollateral positionId, hours` | x == 0 -> ZeroAmount; `accrue`; x > collateral -> InsufficientCollateralBalance; collateral -= x; not healthy -> InsufficientCollateral (or StalePrice / BadPrice if the quote is needed and absent); eligible else NotEligible (the receipt transfer in Solidity); release lots FIFO by expiry ascending, splitting the last; receipts to requester. |
| `OpBorrow positionId, a, maxFee` | eligible; a == 0 -> ZeroAmount; `accrue`; `sh = mulDivCeil a (tBS + VS) (tBA + VA)`; p.borrowShares += sh; tBS += sh; tBA += a; tBA > tSA -> InsufficientLiquidity; quote Left r -> r; not healthy -> InsufficientCollateral; fee: `bal = debtOf p` (post), if bal <= feePaidUpTo then 0 else { growth = bal - feePaidUpTo; feePaidUpTo := bal; fee = floorDiv (min growth a * originationFeeBps) BPS }; fee > usdToAtoms maxFee -> SlippageExceeded; [H4 option: firstLoss_after * BPS < minFirstLossBps * tBA -> FirstLossTooThin]; marketCash -= a; pay (a - fee) to requester; treasury.cash += fee. |
| `OpRepay positionId, a` | Position owner == requester. a == 0 -> ZeroAmount; `accrue`; debt = debtOf p; paid = min a debt; sh = if paid == debt then p.borrowShares else mulDivFloor paid (tBS + VS) (tBA + VA); p.borrowShares -= sh; tBS -= sh; tBA -= min paid tBA; pull the full allocation a; marketCash += paid; refund (a - paid). No eligibility and no price needed (a frozen borrower can repay). |
| `OpLiquidate borrower, positionId, seize, maxRepay` | eligible(liquidator); `accrue`; p.borrowShares == 0 -> PositionHealthy; quote Left r -> r; healthy -> PositionHealthy; debt = debtOf p; held = valued collateral (Parity: p.collateral); seized = min seize held; `repaid = mulDivCeil (mulDivCeil seized price36 ORACLE_SCALE) WAD incentiveWadAtoms`; if repaid > debt then repaid = debt; `needed = mulDivFloor (mulDivFloor debt incentiveWadAtoms WAD) ORACLE_SCALE price36`; seized = min needed held; repaid > maxRepay -> SlippageExceeded; collateral -= seized; remaining = debt - repaid; badDebt = 0; if collateral == 0 && remaining /= 0 then { badDebt = remaining; remaining = 0; tSA -= min badDebt tSA; badDebtTotal += badDebt }; old = p.borrowShares; new = if remaining == 0 then 0 else mulDivFloor old remaining debt; p.borrowShares = new; tBS -= old - new; tBA -= min (repaid + badDebt) tBA; marketCash += repaid; pull the allocation (maxRepay) and refund maxRepay - repaid; seized lots (FIFO by expiry) go to the liquidator as WarehouseReceipts. **The loss lands in this same transaction:** the next `waterfall` reads the new `badDebtTotal`. |
| `OpCuratorAllocate a` | requester == curator else NotCurator; `marketSupply a`. |
| `OpCuratorDeallocate a` | requester == curator else NotCurator; `marketWithdraw a`. |
| `OpCollectCuratorFees s` (anyone) | s > v.curatorFeeShares -> ExceededMaxRedeem; `a = toAssets(s, w_pre, Floor)`; settle; raiseCash a; curatorFeeShares -= s; seniorSupply -= s; idle -= a; treasury.cash += a; highWater -= min a highWater. |
| `OpPayLicence` (anyone; ForceSweep in escape) | due = licenceDue(m, tr, now); paid = min due tr.cash; paid == 0 -> no-op Fill; licencePaid += paid; tr.cash -= paid; pay `petahour`. |
| `OpSettle` (anyone) | [H3: now not on a paymentDates day -> SettleNotScheduled]; `settle`. |
| `OpClearWorthless` (anyone) | `settle`; waterfall(post).firstLoss /= 0 -> StillHasValue; flGeneration += 1; flSupply := 0. The `holders[]` argument is replaced by the generation, which is value-identical. Stale holdings can later be archived by `HkBurnStale`. |
| `OpTreasuryCoInvest a` | requester == treasury else NotTreasury; `clearLicence` (payLicence; due /= 0 -> LicenceUnpaid with meta due); tr.cash < a -> InsufficientTreasuryCash; tr.cash -= a; then as `OpFirstLossDeposit a`, with the holding owner `treasury` and cash from the treasury book instead of an allocation. |
| `OpTreasuryFund a` | requester == treasury else NotTreasury; a == 0 -> ZeroAmount; pull a (allocation); tr.cash += a. Funds the treasury book (Solidity: tUSD sent to LabsTreasury). |
| `OpTreasuryWithdraw a` | requester == treasury else NotTreasury; `clearLicence`; tr.cash < a -> InsufficientTreasuryCash; tr.cash -= a; pay treasury. |
| `OpTreasuryRedeemFirstLoss s, holdings` | requester == treasury; as `OpFirstLossRedeem`, but proceeds go to the treasury book (tr.cash += a). No licence check, as in Solidity `redeemFirstLoss`. |
| `OpDonate a` | a == 0 -> ZeroAmount; pull a; idle += a. This is the parity hook for tests that mint tUSD into the vault (edge 17). |
| `HkBurnStale cids` | each holding: FirstLoss && generation < flGeneration, else GenerationStale; archive. |

After every item, **hard** invariants run in both modes:
- every Atom field >= 0 (`NegativeState`);
- `w.senior + w.firstLoss == w.pool` (`TrancheSumMismatch`);
- `marketCash >= tSA - tBA` (`ReserveMismatch`).

#### b.9.7 `Labs.Pool.Ledger`
```haskell
template PoolLedger with ops : Party; poolId : PoolId; configCid : ContractId PoolConfig
       market : MarketState; vault : VaultState; poolCashCids : [ContractId Holding]          -- <= 4 after consolidation
       batchSeq : Int; lastBatchAt : Time
  where signatory ops
        ensure batchSeq >= 0 && allNonNegative market vault
        choice PoolLedger_ApplyBatch : BatchResult with args : BatchArgs controller ops      -- only from Batch_Apply
        choice PoolLedger_Escape : BatchResult with args : BatchArgs controller ops          -- only from PoolIntent_Escape
template TreasuryLedger with ops : Party; poolId : PoolId; treasury : Party; petahour : Party; state : TreasuryState
       cashCids : [ContractId Holding]
  where signatory ops; observer treasury, petahour
        choice TreasuryLedger_Replace : ContractId TreasuryLedger with state' : TreasuryState; cashCids' : [ContractId Holding] controller ops
```
**Hot-state minimisation note.**
- `PoolLedger` carries only aggregates: about 22 numeric fields, 3 timestamps and at most 4 cash cids, about 1.5 KB.
- Economic parameters live in the immutable `PoolConfig`, which is fetched rather than archived and re-created, so it is shipped once per batch, not twice.
- No per-user maps or sets sit on any hot contract. Positions and holdings are separate contracts, and duplicate positions per borrower are harmless (like separate addresses).
- `TreasuryLedger` is replaced only when an item touches treasury cash. The satellites are replaced only when a settle runs.
- `FreezeList`, `TcpiFeed` and `OracleConfig` are fetched only.
- Each touched `LoanPosition` is written once per batch, even when several items touch it.

#### b.9.8 `Labs.Pool.Position` and `Labs.Pool.Holding`
```haskell
template LoanPosition with ops : Party; borrower : Party; poolId : PoolId; positionId : Text
       borrowShares : Numeric 0; collateralHours : Numeric 18; feePaidUpTo : Numeric 0
       pledgedCids : [ContractId PledgedReceipt]; version : Int
  where signatory ops, borrower
        ensure borrowShares >= 0.0 && collateralHours >= 0.0 && feePaidUpTo >= 0.0
        choice LoanPosition_Apply : ContractId LoanPosition with next : PositionState controller ops   -- version + 1
        choice LoanPosition_Close : () controller ops                                                -- requires all zero
template TrancheHolding with ops : Party; owner : Party; poolId : PoolId; tranche : Tranche; shares : Numeric 12; generation : Int
  where signatory ops, owner
        ensure shares > 0.0 && (tranche == FirstLoss || generation == 0)
        interface instance Holding for TrancheHolding where
          view = HoldingView owner (InstrumentId ops ("PHL-" <> poolId.sku <> "-" <> poolId.bucket <> trancheSuffix tranche))
                   (viewAmount12 shares) None emptyMetadata           -- suffix "-SR" / "-JR"
        choice Holding_Split : (ContractId TrancheHolding, ContractId TrancheHolding) with part : Numeric 12 controller owner
        choice Holding_Merge : ContractId TrancheHolding with others : [ContractId TrancheHolding] controller owner
        choice Holding_OfferTransfer : ContractId HoldingTransferOffer with newOwner : Party controller owner
        choice TrancheHolding_Burn : () controller ops, owner                 -- only inside PoolIntent_Fill
        choice TrancheHolding_BurnStale : () with currentGeneration : Int controller ops
template HoldingTransferOffer with holding : TrancheHolding; holdingCid : ContractId TrancheHolding; newOwner : Party
  where signatory holding.ops, holding.owner; observer newOwner
        choice HoldingOffer_Accept : ContractId TrancheHolding with credentialCid; freezeCid controller newOwner  -- eligibleAt else NotEligible
        choice HoldingOffer_Withdraw : () controller holding.owner
```

#### b.9.9 `Labs.Pool.Intent`
```haskell
template IntentFactory with ops : Party; poolId : PoolId; configCid : ContractId PoolConfig; paused : Bool; maxTtl : RelTime
  where signatory ops            -- users reach it by explicit disclosure (Labs registry API); PoC: observer list allowed
        nonconsuming choice IntentFactory_Submit : ContractId PoolIntent
          with requester : Party; intentId : Text; op : IntentOp; allocationCid : Optional (ContractId Allocation)
               credentialCid : Optional (ContractId LabsMember); requestedAt : Time; deadline : Time
          controller requester
          -- paused -> IntentsPaused; assertWholeSeconds requestedAt; requireLedgerTimeNear requestedAt (RequestedAtSkew)
          -- deadline <= requestedAt || deadline > requestedAt + maxTtl -> BadDeadline
          -- static op checks: amounts > 0 (ZeroAmount), USD on 6-dp grid (OffGrid)
          -- ops needing eligibility (deposit, FL deposit, post, withdraw collateral, borrow, liquidate, co-invest):
          --     credential required, member == requester, isLedgerTimeLE kycExpiry  else NotEligible; eligibleUntil = Some kycExpiry
          -- inbound ops (deposits, treasury fund, repay, liquidate, donate) require allocation whose view has executor == ops, receiver == ops,
          --     sender == requester, instrument == cfg.cashInstrument, amount == op amount (repay/liquidate: == assets / maxRepay),
          --     settleBefore >= deadline  else AllocationMismatch
          -- curator ops: requester == cfg.curator (NotCurator); treasury ops: requester == cfg.treasury (NotTreasury)
template PoolIntent with ops : Party; requester : Party; poolId : PoolId; intentId : Text; op : IntentOp
       allocationCid : Optional (ContractId Allocation); eligibleUntil : Optional Time; requestedAt : Time; deadline : Time
  where signatory requester, ops
        choice PoolIntent_Fill : FillOutcome with plan : FillPlan; batchRef : Text controller ops
          -- performs ONLY requester-authorized effects described by `plan` (computed by Labs.Pool.Logic in the same tx):
          -- execute allocation (full amount) -> pool cash holding; refund via preapproval; mint TrancheHolding(s) to requester;
          -- burn listed holdings (TrancheHolding_Burn) and re-mint change; archive posted receipts -> PledgedReceipt;
          -- create WarehouseReceipts for requester from released lots; create/return position successor if first touch
        choice PoolIntent_Reject : () with rejection : Rejection; batchRef : Text controller ops
          -- Allocation_Cancel if allocation present (authority executor=ops, sender=requester, receiver=ops all in scope)
        choice PoolIntent_Cancel : () controller requester                -- any time; cancels/withdraws allocation
        nonconsuming choice PoolIntent_Escape : BatchResult with ledgerCid : ContractId PoolLedger; args : BatchArgs controller requester
          -- op must be risk-reducing: OpSettle, OpRepay, OpPayLicence (ForceSweep), OpSeniorWithdraw/Redeem,
          --   OpFirstLossWithdraw/Redeem, OpWithdrawCollateral, OpLiquidate  else EscapeNotOpen
          -- l <- fetch ledgerCid; open <- isLedgerTimeGT (addRelTime l.lastBatchAt cfg.escapeGrace); not open -> EscapeNotOpen
          -- args.items == [ItemIntent self ..], args.mode == Strict; exercise ledgerCid PoolLedger_Escape with args
data IntentOp = OpSeniorDeposit with assets : Decimal
  | OpSeniorWithdraw with assets : Decimal; holdingCids : [ContractId TrancheHolding]
  | OpSeniorRedeem with shares : Numeric 12; holdingCids : [ContractId TrancheHolding]
  | OpFirstLossDeposit with assets : Decimal
  | OpFirstLossWithdraw with assets : Decimal; holdingCids : [ContractId TrancheHolding]
  | OpFirstLossRedeem with shares : Numeric 12; holdingCids : [ContractId TrancheHolding]
  | OpPostCollateral with positionId : Text; receiptCids : [ContractId WarehouseReceipt]
  | OpWithdrawCollateral with positionId : Text; hours : Numeric 18
  | OpBorrow with positionId : Text; assets : Decimal; maxFee : Decimal
  | OpRepay with positionId : Text; assets : Decimal
  | OpLiquidate with borrower : Party; positionId : Text; seizeHours : Numeric 18; maxRepay : Decimal
  | OpCuratorAllocate with assets : Decimal | OpCuratorDeallocate with assets : Decimal
  | OpCollectCuratorFees with shares : Numeric 12 | OpPayLicence | OpSettle | OpClearWorthless
  | OpTreasuryCoInvest with assets : Decimal | OpTreasuryFund with assets : Decimal | OpTreasuryWithdraw with assets : Decimal
  | OpTreasuryRedeemFirstLoss with shares : Numeric 12; holdingCids : [ContractId TrancheHolding]
  | OpDonate with assets : Decimal
opClass : IntentOp -> OpClass
  -- Cure: OpRepay, OpPostCollateral | Liquidation: OpLiquidate | Deposit: OpSeniorDeposit, OpFirstLossDeposit, OpDonate,
  -- OpTreasuryCoInvest, OpTreasuryFund, OpCuratorAllocate | Release: OpWithdrawCollateral, OpCuratorDeallocate | Borrow: OpBorrow
  -- Redeem: OpSeniorWithdraw, OpSeniorRedeem, OpFirstLossWithdraw, OpFirstLossRedeem, OpTreasuryRedeemFirstLoss,
  --         OpTreasuryWithdraw, OpCollectCuratorFees | Housekeeping: OpSettle, OpPayLicence, OpClearWorthless
```

#### b.9.10 `Labs.Pool.Batch`
```haskell
data BatchItem = ItemIntent with intentCid : ContractId PoolIntent; positionCid : Optional (ContractId LoanPosition)
                                 payoutPreapproval : Optional (ContractId AnyPreapproval)
               | ItemBidFill with bidCid : ContractId StandingBid; borrower : Party; positionCid : ContractId LoanPosition; seizeHours : Numeric 18
               | ItemHousekeeping with hk : Housekeeping
data Housekeeping = HkSettle | HkPayLicence | HkClearWorthless | HkBurnStale with cids : [ContractId TrancheHolding]
data BatchArgs = BatchArgs with batchTime : Time; expectedSeq : Int; mode : BatchMode; items : [BatchItem]
       treasuryCid : ContractId TreasuryLedger; feedCid : ContractId TcpiFeed; freezeCid : ContractId FreezeList
       petahourPreapproval : ContractId AnyPreapproval; satellites : Optional SatelliteCids; batchRef : Text
data SatelliteCids = SatelliteCids with licenceCid : ContractId LicenceLedger; curatorCid : ContractId CuratorFeeLedger; snapshotCid : ContractId PoolSnapshot
data ItemOutcome = Filled with ref : Text; outcome : FillOutcome | Rejected with ref : Text; rejection : Rejection
data FillOutcome = FillOutcome with assetsIn, assetsOut, refund, sharesMinted, sharesBurned, fee, repaid, badDebt, seizedHourAtoms : Atom
       createdHoldings : [ContractId TrancheHolding]; createdReceipts : [ContractId WarehouseReceipt]; positionCid : Optional (ContractId LoanPosition)
data BatchResult = BatchResult with ledgerCid : ContractId PoolLedger; treasuryCid : ContractId TreasuryLedger; newSeq : Int; outcomes : [ItemOutcome]
```
**Algorithm for `PoolLedger_ApplyBatch`.** `PoolLedger_Escape` is identical, except that it forces Strict mode and allows exactly one item.
1. `cfg <- fetch configCid`. `assertWholeSeconds batchTime`. `requireLedgerTimeNear batchTime`. `batchTime >= lastBatchAt` else TimeRegression. `expectedSeq == batchSeq` else SeqMismatch. `length items <= cfg.maxItems` else BatchTooLarge.
2. **Order check.**
   - Key per item: `(opClass, requestedAt, intentId)`.
   - Bid fills use `(ClsLiquidation, bid.createdAt, "bid:" <> show cid)`.
   - Housekeeping uses `(ClsHousekeeping, batchTime, "~hk" <> show i)`.
   - The keys must be non-decreasing, else BatchOrderViolation (hard).
   - Items beyond `maxPerRequester` per requester are soft-rejected with IntentQuotaExceeded.
3. `quote <- fetchQuote` (an Either; only ops that need a price consult it). Fetch `freeze` and `treasury`; check poolId.
4. Fold over the items with state `(PoolState, treasury, posCache, poolCashCids, treasuryCashCids, outcomes, settleRan)`:
   - a. **Gather (Update).** Fetch the intent, which must match `poolId` and `ops`. If `deadline < batchTime`: soft IntentExpired. Fetch the position from the cache, the holdings, the receipts and the allocation view. Fetching an archived cid aborts the transaction; the batcher bisects.
   - b. **Pure step.** `Labs.Pool.Logic.step : StepCtx -> PoolState -> PositionState -> ItemInput -> Either Rejection (PoolState, PositionState, FillPlan)`.
   - c. **Hard invariants** (b.9.6).
   - d. On `Left r`: Strict mode runs `labsFail r`; Lenient mode runs `PoolIntent_Reject` and records the rejection.
   - e. On `Right`: exercise `PoolIntent_Fill plan` for requester effects. Payouts run as `CashRegistry_TransferPreapproved` from the pool or treasury cash cids, with sender `ops`, to the receiver's preapproval. The fee to the treasury book uses `cfg.opsPreapprovalCid`. Consolidate the cash cids.
5. Write each touched position once (`LoanPosition_Apply`). Replace `TreasuryLedger` if it changed.
6. **Reserve check (hard).**
   - Sum of `view` amounts of `poolCashCids` == `atomsToUsd (idle + marketCash)`.
   - Sum of treasury cash cids == `atomsToUsd tr.cash`.
   - Otherwise ReserveMismatch.
   - Merge either list if it has more than 4 cids.
7. If any settle ran and `satellites` is provided, replace `LicenceLedger`, `CuratorFeeLedger` and `PoolSnapshot`.
8. Create the successor `PoolLedger` with `batchSeq + 1` and `lastBatchAt = batchTime`. Return `BatchResult`.

**Batch equals sequential (property).** For every item list `L` in key order, `applyBatch L` must equal the sequential `fold applySingle L` at the same `batchTime`. This holds by construction (a single state thread) and is tested in T-BATCH-01 and pytest `test_batch_equals_sequential`.

#### b.9.11 `Labs.Pool.Snapshot`
```haskell
template LicenceLedger with ops; petahour; poolId; asOf : Time; loanSeconds, licenceAccrued, licencePaid, licenceDue : Numeric 0
  where signatory ops; observer petahour;  choice Licence_Replace : ContractId LicenceLedger with next : LicenceLedger controller ops
template CuratorFeeLedger with ops; curator; treasury; poolId; asOf : Time; curatorFeeShares, feeSharesValue, highWater : Numeric 0
  where signatory ops; observer curator, treasury;  choice Curator_Replace ... controller ops
template PoolSnapshot with ops; readers : [Party]; poolId; asOf : Time; batchSeq : Int
       pool, senior, firstLoss, seniorPriceWad, flPriceWad, tSA, tBA, utilisationBps, badDebtTotal, badDebtCovered, hurdleIndex : Numeric 0
       poolCash : Decimal
  where signatory ops; observer readers;  choice Snapshot_Replace ... controller ops
```
`seniorPriceWad = toAssets(10^12, Floor) x 10^6`, the price of one share in WAD. `flPriceWad` is analogous.

#### b.9.12 Hardened mode summary (`Mode = Hardened`)
| Id | Change | Parity behaviour kept when `Parity` |
|---|---|---|
| H1 | Expired pledged lots are valued at 0 in `maxBorrow` and `healthy` | Expired collateral still counts (edge 3) |
| H2 | First-loss exits need `flNoticeSeconds` (7 d) of notice and are locked for 7 d after an emergency print (FirstLossNotice / FirstLossLocked) | Exit any time if cash allows (issue #3) |
| H3 | Voluntary `OpSettle` / `HkSettle` only on `paymentDates` days (SettleNotScheduled). Embedded settles are unchanged. | Anyone, any time (issue #13) |
| H4 | Optional `minFirstLossBps` check on borrow (FirstLossTooThin) | None |
| H5 | Attestation freshness <= 1 h at mint (AttestationStale) | `validUntil` only |

### b.10 `Labs.Treasury`
This module has no separate logic. Treasury operations are pool ops (b.9.6) over `TreasuryLedger`, which keeps the licence path in the single-writer batch. The licence is paid only to `cfg.petahour`; Petahour holds no Labs role (parity with `feesCreateNoRoleBetweenTheEntities`). Constructor caps (InvalidLicence > 100 bps) are enforced in `OpsAction.CreatePool`.

### b.11 `Labs.Reserve`
```haskell
template ReserveAttestation with attestor : Party; ops : Party; asOf : Time; holdingsTotal : Decimal; claimedTotal : Decimal
       snapshotRefs : [Text]; matches : Bool
  where signatory attestor; observer ops
```
`MockUsdcx`'s admin (or the custodian) creates it daily. `holdingsTotal` is the sum of USDCx holdings owned by `labs-ops`. `claimedTotal` is the sum over pools of `PoolSnapshot.poolCash` plus treasury cash. `matches = holdingsTotal == claimedTotal`.

### b.12 `Labs.Liquidation`
```haskell
template LiquidationOpportunity with ops; monitor : Party; liquidators : [Party]; poolId; borrower : Party; positionId : Text
       positionCid : ContractId LoanPosition; debt : Numeric 0; collateralHours : Numeric 18; maxBorrow : Numeric 0; flaggedAt : Time; quoteRoundId : Int
  where signatory ops; observer monitor, liquidators
        choice Opportunity_Expire : () controller monitor      -- position healthy again or filled
-- Monitor_Flag (MonitorDelegation): fetch ledger, position, quote at flagTime (requireLedgerTimeNear); requires NOT healthy
--   (else PositionHealthy) -> verifiable on-ledger; two independent monitors (PQS-based, P-L and P-T) may flag; duplicates harmless
template StandingBid with liquidator : Party; ops : Party; poolId : PoolId; lockedCid : ContractId Holding
       maxRepayPerFill : Decimal; maxPricePerHour : Decimal; expiresAt : Time; createdAt : Time; credentialCid : ContractId LabsMember
       receiptsTo : Party
  where signatory liquidator; observer ops
        choice StandingBid_Fill : (Optional (ContractId StandingBid), FillOutcome) with plan : FillPlan; batchRef : Text controller ops
          -- repaid <= maxRepayPerFill and repaid / seizedHours <= maxPricePerHour else SlippageExceeded (checked in the pure step)
          -- UsdcxRules_SpendLocked (owner = liquidator via signatory authority, lockHolder = ops) repaid -> ops preapproval
          -- creates WarehouseReceipts for liquidator from released lots; re-creates bid with the remaining locked holding
        choice StandingBid_Cancel : () controller liquidator   -- the lock expires at expiresAt
```
Priority liquidation batches contain only `ItemBidFill` and `OpLiquidate` items (class Liquidation), with K up to 100. The **Labs desk backstop** is a `StandingBid` from the protocol member `labs-desk`, filled last.

### b.13 Authority map (why every effect is authorised)
| Effect | Needs | Comes from |
|---|---|---|
| Archive or create `PoolLedger`, `TreasuryLedger`, satellites, `CapacityRegistry` | ops | `Batch_Apply` / `Issuer_ApproveMint` / `OpsRules_Execute` (delegation signatory ops) |
| Execute a user's allocation | executor (ops), sender (user), receiver (ops) | `PoolIntent_Fill` body: signatories requester and ops |
| Create a `TrancheHolding` or `WarehouseReceipt` for the requester | ops, requester | `PoolIntent_Fill` body |
| Create a `WarehouseReceipt` for the liquidator from a bid | ops, liquidator | `StandingBid_Fill` body (signatory liquidator, controller ops) |
| Update a borrower's position during a third-party liquidation | ops, borrower | `LoanPosition_Apply` body (signatories ops and borrower; controller ops) |
| Re-create a remaining `PledgedReceipt` | registry (ops), owner | `Pledged_Release` body |
| Pay out cash | sender ops; receiver consent | `CashRegistry_TransferPreapproved` (controller ops) plus the receiver's preapproval (`UsdcxPreapproval_Receive`) |
| Spend a liquidator's locked cash | owner, lock holder | `StandingBid_Fill` (liquidator signatory) plus controller ops |

**Security consequence.** `labs-ops` cannot submit, because its hosting threshold is 2. Every action taken as labs-ops therefore runs one of the enumerated code paths above, and every `FillPlan` is computed by `Labs.Pool.Logic` inside the same transaction, which each stakeholder's participant re-executes. The batcher chooses only *which* intents, in a ledger-checked order, and when.

---

## (c) Daml Script test plan (E1)

**Source of truth.**
- Every Solidity-derived test reproduces the setup of its Solidity counterpart in `compute_ex/petahour-poc/test/labs/<File>.t.sol` and `test/invariant/VaultInvariant.t.sol`. E1 reads those files for setup amounts and timings.
- This section fixes the test ids, the modules, the assertions and the pinned values.
- Where a Solidity setup is ambiguous, the pinned value here wins. The Python reference (E2) must produce it too.

### c.0 Harness (`Test.Setup`)
- **Clock.** `start = time (date 2027 Jan 4) 0 0 0`. Run with `--static-time`. `advance : Int -> Script ()` calls `passTime (seconds n)`. Every batch uses `batchTime = current static time`.
- **`World`.** A record of parties and cids. Parties:
  - Labs: `ops, mLabs, mTrustee, mAdmin, batcher, issuer, curator, kycOfficer, compliance, treasury, desk, monitor`;
  - Petahour: `petahour, petahourOracle, petahourRegistry`;
  - infrastructure: `usdcxAdmin, custodian, kycProvider, host1`;
  - users: `senior1, senior2, junior1, borrower1, borrower2, liquidator1, anyone` (screened member);
  - negatives: `outsider` (never screened), `retail` (screened retail), `sanctioned` (country CN), `twSupplier` (TW, flagged).
- **`setupWorld : Mode -> PoolParams -> Script World`:**
  1. Allocate parties.
  2. Create `OpsRules`. `CreatePool` through a vote: mLabs proposes, mTrustee approves, mLabs executes.
  3. Create `UsdcxRules`. Mint the faucet: senior1 50,000; senior2 50,000; junior1 10,000; borrower1 5,000; borrower2 5,000; liquidator1 50,000; desk 50,000; anyone 1,000.
  4. Create one `UsdcxPreapproval` per receiver, including ops, with `providers = [ops]`.
  5. Screen and credential every user party (kycExpiry = start + 730 d), except `outsider`, `retail` and `sanctioned`.
  6. Create `FreezeList` (empty) and `PassportIndex`.
  7. Create `ComputePassport "P-1" host1 "B200" gpuCount 8`, plus `AttestationState` and one `PodAttestation` (issuedAt = start, validUntil = start + 30 d, signed by keys 0 and 2).
  8. Create `TcpiFeed` and publish day 1, answer 3.68000000, asOf = start, signed by keys 0 and 2.
- **`defaultParams`** (the `PoolConfigData` defaults in b.9.2):
  - lltv 0.625, apr 0.12, incentive 1.126760563380281690, origination 50, curator 1000, seniorYield 800, licence 10;
  - maturity = start + 400 d, poolId `PoolId "B200" "2028Q1"`, escapeGrace 2 d, maxItems 100, maxPerRequester 5, Parity.
- **Helpers:**
  - `single w requester op`: submits the intent, runs a 1-item Strict batch, then runs `checkReserve`.
  - `batch w mode items`.
  - `expectLabsError errorId act`: uses `trySubmit` and matches `FailureStatusError fs` with `fs.errorId == errorId`. Optional meta assertions via `expectLabsErrorMeta`.
  - `poolView w : Script PoolView` (all fields as atoms).
  - `assertAtoms label expected actual tol`.
  - `publish w answer emergency`.
  - `mintReceipt w host hours expirySeconds`.
  - `transferReceipt`.
- **Fixtures** (named after the Solidity `setUp`):
  - `F-LEND`: senior1 deposits 10,000; junior1 FL 2,000; curator allocates 12,000. host1 mints 1,000 h (expiry start + 30 d) and transfers it to borrower1, who posts it as position "p1".
  - `F-BOOK`: senior 8,700; FL 1,300; allocate 10,000. borrower1 posts 6,500 h (expiry start + 400 d) and borrows 10,000.
  - `F-S6`: section c.2 T-S6.
- `checkReserve` runs after **every** batch in every test (this is T-RES-01).

### c.1 Numeric tolerance statement
1. **Atom-exact by default.** All `Atom` state fields must equal the Python reference exactly after every step (T-PAR). Tolerances apply only where the Solidity test already had one, and they are the same tolerance:
   - curator one-year 10,108: ±2 atoms;
   - curator half-year redeem 12,397,906: ±5 atoms;
   - fuzz cases: ±3 atoms;
   - model balances: ±3 atoms, returns ±1 bp;
   - crash loss: ±0.2% relative;
   - licence 0.20/0.50: ±1 atom.
2. **Time is whole seconds.** `batchTime` and `mintTime` are whole seconds (asserted). Interest uses `dt` in seconds, exactly like `block.timestamp`.
3. **Display values are truncated.** `HoldingView.amount` (CIP-56) truncates. They are never used in arithmetic or assertions.
4. **`clearWorthless` clears the whole generation.** It does not take a holder list. Value parity is asserted, not holder-list parity.
5. **S6 is asserted at cent precision** (0.01 USD) against the 7 November Solidity run. Its Solidity timestamps are not reproduced to the second.
6. **The mini-PoC Python mirror is not a target** (bad debt 812.48, first-loss 2,187.52).
7. **Fuzz runs in Python** (5,000 cases per property). Daml runs a frozen sample of 20 cases per property from the vectors.

### c.2 Test catalogue

ID format `T-<FAM>-<nn>`. The Daml function name is `t_<fam>_<nn>_<camelName>`, for example `t_lend_01_borrowUpToLltv`. `[hardened]` means the test runs with `Mode = Hardened`; all other tests run Parity.

**T-ORA (`Test.Oracle`), TCPITest 8 + 6**

| ID | Name | Assertion |
|---|---|---|
| T-ORA-01 | feedMatchesChainlinkShape | latest = roundId 1, day 1, answer 3.68000000, asOf = start; round contract stores sigs and keyset |
| T-ORA-02 | publishNeedsQuorum | 1 sig -> QuorumNotMet; sigs [(2,_),(0,_)] (descending) -> QuorumNotMet; duplicate index -> QuorumNotMet; 2 or 3 valid -> ok |
| T-ORA-03 | inputsHashIsSignedAndStored | sign, then alter inputsHash -> QuorumNotMet; the stored round's inputsHash equals the signed one |
| T-ORA-04 | dayMustIncrease | publish day 1 again -> DayNotIncreasing (meta last=1, got=1) |
| T-ORA-05 | largeMoveBlockedUnlessEmergency | 3.68 -> 1.472 non-emergency -> DeviationTooLarge (meta bps=6000); same with emergency=True -> ok |
| T-ORA-06 | nonPositiveRejected | answer 0.0 -> NonPositive |
| T-ORA-07 | adapterPriceScaling | quote at 3.68: pricePerHour 3.0912, price36 3,091,200,000,000,000,000,000,000; value of 1e18 hour atoms = **3,091,200** loan atoms |
| T-ORA-08 | adapterFailsClosedWhenStale | at asOf + 172,800 s: ok; at +172,801 s: StalePrice (meta age=172801); a borrow fails with the same id |
| T-ORA-09 | asOfMustIncrease | same day+1 with asOf <= last -> AsOfNotIncreasing |
| T-ORA-10 | futureAsOfRejected | asOf = now + 1 s -> FutureAsOf |
| T-ORA-11 | staleSubmissionRejected | asOf = now - 3,600 s -> StaleSubmission (boundary: now - 3,599 s ok) |
| T-ORA-12 | keysetRotationFailsClosed | `SetOracleConfig` to a new keyset hash -> quotes against the old feed -> KeysetMismatch |
| T-ORA-13 | forgedRoundCannotExist | `createCmd TcpiRound` with one valid sig -> fails in `ensure` (template precondition) |
| T-ORA-14 | pythonSignedVectorsVerify | every case in `tcpi_vectors.json` gives the expected result in Daml (cross-language signature check) |

**T-RCP (`Test.Receipts`), ReceiptTest 10 + 5.** The capacity setup is a passport with `gpuCount 1` and `expiry = mintTime + 80 h`, so physical = 80.

| ID | Name | Assertion |
|---|---|---|
| T-RCP-01 | mintAndWrap -> mintAndPledge | 100 h receipt; post -> position collateral = 100,000,000,000,000,000,000 hour atoms (100e18); PledgedReceipt keeps receiptId, passportId, expiry |
| T-RCP-02 | unwrapReturnsReceipt | with zero debt, withdraw 100 h -> a WarehouseReceipt with the same receiptId and expiry, owned by the borrower |
| T-RCP-03 | mintToNonAllowlistedReverts | host without credential -> NotEligible (after the capacity checks; order per b.8) |
| T-RCP-04 | transferToNonAllowlistedReverts | `ReceiptOffer_Accept` by `outsider` -> NotEligible |
| T-RCP-05 | wrappedTokenStaysRestricted | a pledged lot has no owner-controlled choice: `Receipt_OfferTransfer` on the archived receipt cid fails (contract not active); `HoldingOffer_Accept` by `outsider` -> NotEligible |
| T-RCP-06 | coreMemberIsNotAutomaticallyLabsMember | a party with only `Test.Setup.CoreMember` (test template, signatory petahourRegistry) submits a deposit with `credentialCid = None` -> NotEligible |
| T-RCP-07 | cannotClaimMoreHoursThanPhysicallyExist | 81 h -> ExceedsPhysicalCapacity (meta requested=81, available=80) |
| T-RCP-08 | cumulativeReceiptsCannotExceedCapacity | 50 h ok; second 50 h -> ExceedsPhysicalCapacity (requested=50, available=30) |
| T-RCP-09 | cannotIssueAgainstSuspendedHost | `Passport_SetSuspended True` -> NotAttested |
| T-RCP-10 | cannotWrapExpiredReceipt | 30-day receipt posted after 31 days -> ReceiptExpired |
| T-RCP-11 | badExpiry | expiry == mintTime -> BadExpiry |
| T-RCP-12 | skuMismatch | request sku "H100" against a B200 passport -> SkuMismatch |
| T-RCP-13 | bailmentMismatch | bailment hours 40 < requested 50 -> BailmentMismatch; wrong expiry -> BailmentMismatch |
| T-RCP-14 | [hardened] attestationFreshness | attestation issuedAt = mintTime - 3,601 s -> AttestationStale; - 3,600 s ok (H5) |
| T-RCP-15 | postingChecks | expiry > maturity -> BucketMismatch; sku H100 receipt into the B200 pool -> WrongSku |

**T-LEND (`Test.Lending`), LendingTest 17 (fixture F-LEND)**

| ID | Name | Assertion |
|---|---|---|
| T-LEND-01 | borrowUpToLltv | borrow 1,932.000000 ok (maxBorrow = **1,932,000,000** atoms, inclusive); fee 9.66; borrower receives 1,922.34 |
| T-LEND-02 | cannotBorrowAboveLltv | 1,932.000001 -> InsufficientCollateral |
| T-LEND-03 | interestAccruesToSeniorVault | borrow 1,000; after 365 d debtOf = 1,120.000000; vault supply assets +120.000000 (exact) |
| T-LEND-04 | repayAndWithdrawCollateral | repay the full debt (shares to 0), withdraw 1,000 h -> receipt back; position all zero |
| T-LEND-05 | cannotWithdrawCollateralBackingDebt | debt 1,000; withdraw 600 h (remaining limit 772.80) -> InsufficientCollateral |
| T-LEND-06 | healthyPositionCannotBeLiquidated | -> PositionHealthy |
| T-LEND-07 | borrowFailsClosedOnStaleOracle | +2 d +1 s -> StalePrice |
| T-LEND-08 | nonAllowlistedCannotSupplyOrLiquidate | `outsider` deposit and liquidate -> NotEligible |
| T-LEND-09 | partialLiquidationRestoresSolvencyPath | emergency print makes p1 unhealthy; seize half; repaid = ceil(ceil(seized x price36 / 1e36) x 1e18 / incentive), equal to the reference; debt and collateral fall |
| T-LEND-10 | crash_firstLossProtectsSeniorDepositors | bad debt < FL: senior value unchanged, FL reduced by exactly the bad debt |
| T-LEND-11 | lossBeyondTrancheReachesSenior | bad debt > FL: FL 0, seniors bear the rest |
| T-LEND-12 | coverIsIdempotent | settle twice: `badDebtCovered` and `badDebtBooked` unchanged on the second |
| T-LEND-13 | vaultWithdrawPullsFromMarket | idle 0; senior withdraw 500 -> marketWithdraw 500 inside the same transaction |
| T-LEND-14 | theCuratorCanBringMoneyBackFromTheMarket | `OpCuratorDeallocate 1,000` -> idle +1,000 |
| T-LEND-15 | onlyTheCuratorMovesMoneyToAndFromTheMarket | allocate/deallocate by senior1 -> NotCurator |
| T-LEND-16 | vaultSharesAreRestricted | Senior `HoldingOffer_Accept` by `outsider` -> NotEligible; frozen party -> NotEligible |
| T-LEND-17 | onlyTheTrancheCanMoveFirstLossMoney | `PoolLedger_ApplyBatch` submitted directly by batcher (not via delegation) -> authorization failure; `Batch_Apply` by a non-batcher -> authorization failure |

**T-FEE (`Test.Fees`), LabsFeesTest 29**

| ID | Name | Assertion |
|---|---|---|
| T-FEE-01 | theBorrowerPaysOriginationOutOfTheAmountDrawn | borrow 1,000 -> borrower +995.00, treasury.cash +5.00 |
| T-FEE-02 | originationComesFromTheBorrowerNotTheLenders | debt 1,000.00; vault supply assets unchanged by the fee |
| T-FEE-03 | rollingALoanPaysNoSecondFee | same second: repay 1,000, borrow 1,000 -> fee 0 |
| T-FEE-04 | onlyGrowthInTheLoanPaysOrigination | 1,000 then +200 -> second fee 1.00 |
| T-FEE-05 | anOriginationFeeAboveTheCapIsRefused | CreatePool origination 501 -> InvalidFee |
| T-FEE-06 | theCuratorEarnsTenPercentOfInterest | 10,000 senior / 2,000 FL, 1,000 lent, 1 year: curator value **12.00**, lender **10,108** (±2 atoms) |
| T-FEE-07 | quotedPricesAreAlreadyNetOfTheFee | preview redeem (pending fee shares) == realised redeem after settle |
| T-FEE-08 | aDepositIsNotAGain | deposit raises highWater by the amount; fee 0 |
| T-FEE-09 | aNewDepositorNeitherPaysNorSharesPastInterest | late depositor's value right after deposit == amount (±1 atom); earlier holder keeps accrued interest |
| T-FEE-10 | aWithdrawalIsNotALoss | withdraw lowers highWater; next settle fee is interest-only |
| T-FEE-11 | theLastLenderOutCannotLeaveTheFeeBehind | last senior redeems all; curatorFeeShares value is still collectable |
| T-FEE-12 | aCoveredLossNeitherPaysNorCostsTheCurator | covered crash: fee == interest / 10 |
| T-FEE-13 | interestThatRefillsASeniorLossPaysNoFee | mark 10,000: the refill pays fee 0, then 10.00 on the next 100 of gain |
| T-FEE-14 | noFeeWhileTheVaultIsBelowItsMark | pool < mark -> fee 0; highWater unchanged |
| T-FEE-15 | aFeeRecipientOffTheAllowListCannotBlockDepositors | freeze `treasury`; deposits and settles still succeed |
| T-FEE-16 | aCuratorFeeAboveTheCapIsRefused | 5001 -> InvalidFee |
| T-FEE-17 | testFuzz_theCuratorTakesExactlyItsShare | 20 frozen cases from Python fuzz: within 3 atoms |
| T-FEE-18 | theLicenceIsTenBasisPointsOfAverageLoans | 1,000 for a year -> licence due **1.00** |
| T-FEE-19 | theLicenceFollowsTheBalanceOverTime | 73 d on 1,000, repaid, idle 73 d, 73 d on 1,500 -> **0.20**, then **0.50** (±1 atom) |
| T-FEE-20 | payingTheLicenceSendsCashToPetahour | `OpPayLicence` -> petahour receives USDCx; licencePaid += paid |
| T-FEE-21 | anyoneCanTriggerTheLicencePayment | `anyone` submits OpPayLicence; `HkPayLicence` by batcher; second call pays 0 |
| T-FEE-22 | theLicencePaysWhatCashAllowsAndTheRestStaysDue | due 6.00, cash 5.00 -> pays 5.00, due 1.00 |
| T-FEE-23 | labsCannotTakeMoneyOutAheadOfTheLicence | due 1.00, cash 0 after pay -> TreasuryWithdraw -> LicenceUnpaid (meta due=1000000) |
| T-FEE-24 | aWithdrawalPaysTheLicenceFirst | due 1.00, cash 5.00, withdraw 4.00 -> petahour +1.00 first, treasury receives 4.00 |
| T-FEE-25 | onlyLabsAdminCanWithdraw | TreasuryWithdraw by senior1 -> NotTreasury |
| T-FEE-26 | curatorSharesTurnIntoCashForTheTreasury | CollectCuratorFees(all) -> treasury.cash += value; curatorFeeShares 0 |
| T-FEE-27 | theTreasuryCanOnlyBeBoundOnce | after 10 batches exactly one `TreasuryLedger` for the pool; `PoolConfig.treasury` is immutable (no choice) |
| T-FEE-28 | aLicenceAboveTheCapIsRefused | 101 -> InvalidLicence |
| T-FEE-29 | feesCreateNoRoleBetweenTheEntities | petahour is never a signatory or controller of a Labs template (ACS scan: only observer on LicenceLedger, TreasuryLedger); Labs parties are only readers on core contracts |

**T-FLY (`Test.FirstLoss`), FirstLossYieldTest 39 (fixture F-BOOK unless noted)**

| ID | Name | Assertion |
|---|---|---|
| T-FLY-01 | theModelsBaseCase | loss 100 -> FL left 284; return **2,185 bps** (±1 bp); balances ±3 atoms |
| T-FLY-02 | theModelsBearCase | loss 300 -> 84; **646 bps** |
| T-FLY-03 | theModelsBullCase | loss 50 -> 334; **2,569 bps** |
| T-FLY-04 | theModelWithNoLossesAtAll | loss 0 -> 384 (2,953 bps) |
| T-FLY-05 | firstLossMoneyIsLentAndTheTrancheHoldsNone | FL deposit lands in `idle`, then the market; no separate tranche cash |
| T-FLY-06 | seniorsNeverOutrunTheirYield | senior value <= hurdle cap while FL > 0 |
| T-FLY-07 | firstLossEarnsNothingBelowTheHurdle | thin year: FL value == capital |
| T-FLY-08 | aThinYearIsMadeUpBeforeFirstLossEarns | half lent: 540 net against 696 -> FL **1,300**; year 2 seniors end at **8,700 x 1.1664 = 10,147.68** |
| T-FLY-09 | settledEarningsAreFinalAndUnsettledOnesAreNot | settle at 73 d: seniors 8,700 + **139.20**; then x1.016 compounding |
| T-FLY-10 | aLossLandsTheMomentTheMarketRecordsIt | in the liquidation batch's result, `PoolSnapshot`/view shows the loss without a separate settle |
| T-FLY-11 | firstLossCannotRunAheadOfALoss | same batch: liquidation (class 1) before an FL redeem (class 5); the redeem gets post-loss value |
| T-FLY-12 | nobodyCanBuySeniorSharesAtADiscountAfterALoss | deposit right after a loss mints at the post-loss price |
| T-FLY-13 | aLossBeyondFirstLossReachesSeniors | loss 500 -> FL 1,300 -> 800; loss 2,000 -> seniors **8,000**, badDebtCovered **1,300** |
| T-FLY-14 | newFirstLossMoneyDoesNotInheritAnOldLoss | wipe, clear, new FL 1,000 -> value 1,000 |
| T-FLY-15 | anyoneCanClearSharesThatAreWorthNothing | after wipe: `anyone` OpClearWorthless -> flGeneration 1, flSupply 0 |
| T-FLY-16 | sharesWithValueCannotBeCleared | FL > 0 -> StillHasValue |
| T-FLY-17 | clearingCannotMoveALossBackOntoSeniors | senior value identical before and after clear |
| T-FLY-18 | nothingForFirstLossUntilSeniorsRecoverALossTheyTook | after a senior loss, interest refills seniors first |
| T-FLY-19 | atTheModelsRatioAFortyPercentCrashIsAllButCovered | 40% fall, loans drawn to 98%: loss **13.06%** (±0.2% rel.), 5,282 GPU-h per 10,000 loan; senior loss 0.07% |
| T-FLY-20 | atTheModelsRatioASixtyPercentCrashReachesSeniors | 60% fall: loss ~42.0%; seniors -33.4% |
| T-FLY-21 | theIncentiveFollowsMorphosFormula | incentiveWad == 1.126760563380281690 == floor(1e36 / (1e18 - 0.3 x (1e18 - lltv))) <= 1.15 |
| T-FLY-22 | theAdvanceIsUnchangedByTheSplit | advance = 0.84 x 0.625 = 52.5% for any senior/FL split |
| T-FLY-23 | aLateFirstLossInvestorCannotCatchPastEarnings | late FL deposit value == amount (±1 atom) |
| T-FLY-24 | interestEarnedWithNoFirstLossStaysWithSeniors | no FL, 10,000 lent 1 year -> lender **11,080** |
| T-FLY-25 | whenFirstLossLeavesSeniorsKeepEverything | FL exits; later interest goes to seniors |
| T-FLY-26 | dustLeftByTheLastHolderCollectsNothing | last FL holder redeems; dust is not claimable by a new depositor |
| T-FLY-27 | firstLossWaitsForLiquidityLikeAnyLender | FL withdraw with no idle and full utilisation -> InsufficientLiquidity |
| T-FLY-28 | firstLossGetsItsEarningsOutOnceLoansAreRepaid | after repay: junior redeems **1,684**, lender **9,396** |
| T-FLY-29 | theNextSeniorAfterTheLastOneLeftStartsClean | supply 0 -> hurdle WAD; new senior starts at par |
| T-FLY-30 | testFuzz_settlingMovesNobodysMoney | 20 frozen cases: settle changes no holder's value (±3 atoms) |
| T-FLY-31 | testFuzz_theTranchesAlwaysAddUpToThePool | 20 frozen cases: senior + firstLoss == pool (exact) |
| T-FLY-32 | theTrancheCanOnlyBeBoundOnce | structural: merged ledger, no bind choice exists (compile-time); one PoolLedger per poolId after 10 batches |
| T-FLY-33 | onlyTheAdminCanBindTheTranche | CreatePool with 1 approval -> VoteThreshold; by a non-member -> NotMember |
| T-FLY-34 | aSeniorYieldOutsideTheRangeIsRefused | 0 and 10,001 -> InvalidYield |
| T-FLY-35 | labsEarnsItsShareOfTheFirstLossReturn | Labs 25% co-invest: **96 of 384**; junior 288 |
| T-FLY-36 | labsTakesItsShareOfALossToo | **100 of a 400 loss** |
| T-FLY-37 | labsCannotCoInvestAheadOfTheLicence | due > cash -> LicenceUnpaid |
| T-FLY-38 | onlyLabsCanMoveItsCoInvestment | redeem of treasury-owned holdings by junior1 -> CashInputMismatch; TreasuryCoInvest by junior1 -> NotTreasury |
| T-FLY-39 | coInvestedMoneyComesBackToTheTreasury | TreasuryRedeemFirstLoss -> treasury.cash += proceeds; no licence check; co-investor quarter of 284 = **71.00** |

**T-INV (`Test.Invariants`), VaultInvariant 7.** 8 frozen sequences of 64 actions each, from `trace_inv_{0..7}.json`. Each invariant is checked after every action.

| ID | Invariant |
|---|---|
| T-INV-01 | theTranchesAddUpToThePool: senior + firstLoss == pool |
| T-INV-02 | settlingMovesNoOnesMoney: every holder's value is unchanged by settle (±3 atoms) |
| T-INV-03 | seniorsAreProtectedWhileFirstLossLasts: senior value is not reduced by loss while firstLoss > 0 |
| T-INV-04 | seniorsStopAtTheirHurdle: senior price <= hurdle while FL > 0 |
| T-INV-05 | aWipedOutTrancheCanAlwaysRestart: after wipe and clear, an FL deposit succeeds at par |
| T-INV-06 | everyoneCanGetOut: at the end, after full repay, all holders redeem to zero shares |
| T-INV-07 | repeatedWipeOutsNeverBlockNewCapital (3 wipe/clear cycles; flGeneration == 3) |

**Other families**

| ID | Module | Assertion |
|---|---|---|
| T-PAR-* | `Test.Traces` (generated) | every trace in `tests/vectors/trace_*.json` replays with field-for-field equality (c.3) |
| T-BATCH-01 | `Test.Batch` | batch equals sequential: 12 mixed items as one batch == 12 single batches (same batchTime); all fields equal |
| T-BATCH-02 | | items out of class order -> BatchOrderViolation (whole transaction fails) |
| T-BATCH-03 | | expectedSeq stale -> SeqMismatch |
| T-BATCH-04 | | batchTime < lastBatchAt -> TimeRegression |
| T-BATCH-05 | | batchTime = now + 1 s -> LedgerTimeSkew; now - 60 s -> LedgerTimeSkew; now - 59 s ok; 0.5 s fraction -> LedgerTimeSkew |
| T-BATCH-06 | | 101 items -> BatchTooLarge |
| T-BATCH-07 | | Strict: one failing item aborts the batch; ledger unchanged (batchSeq same) |
| T-BATCH-08 | | Lenient: failing item -> `PoolIntent_Reject`, allocation cancelled (sender funds unlocked), others filled; outcome lists the Rejection |
| T-BATCH-09 | | deadline < batchTime -> soft IntentExpired |
| T-BATCH-10 | | 6 items from one requester -> 6th soft IntentQuotaExceeded |
| T-BATCH-11 | | `RotateBatcher`: old batcher -> authorization failure; `SetBatcherActive False` -> DelegationInactive |
| T-BATCH-12 | | borrow then repay on one position in one batch: one `LoanPosition` create, version + 1 |
| T-BATCH-13 | | allocation amount != op amount at submit -> AllocationMismatch; wrong receiver -> AllocationMismatch |
| T-BATCH-14 | | borrow with maxFee 4.99 on a 5.00 fee -> SlippageExceeded; liquidation maxRepay below repaid -> SlippageExceeded |
| T-ESC-01 | `Test.Escape` | escape before `lastBatchAt + 2 d` -> EscapeNotOpen |
| T-ESC-02 | | no batch for 2 d + 1 s: borrower repays via `PoolIntent_Escape`; batchSeq advances |
| T-ESC-03 | | settle via escape |
| T-ESC-04 | | petahour submits OpPayLicence and escapes (ForceSweep); licence paid |
| T-ESC-05 | | escape with OpBorrow -> EscapeNotOpen; `PoolIntent_Cancel` returns the allocation's funds |
| T-HARD-01 | `Test.Hardened` | [hardened] after receipt expiry, position value 0 -> liquidatable; same setup Parity -> PositionHealthy (H1) |
| T-HARD-02 | | [hardened] FL withdraw before 7 d notice -> FirstLossNotice; within 7 d of an emergency print -> FirstLossLocked (H2) |
| T-HARD-03 | | [hardened] OpSettle off a payment date -> SettleNotScheduled; embedded settles unaffected (H3) |
| T-HARD-04 | | [hardened] minFirstLossBps 1300; borrow that drops FL below 13% -> FirstLossTooThin (H4) |
| T-MATH-01 | `Test.Math` | all 500 `math_vectors.json` cases (floor, ceil, expected errors) |
| T-MATH-02 | | fast/wide boundary: a x b == 10^38 - 1 and 10^38 |
| T-MATH-03 | | result > 10^38 - 1 -> MathOverflow |
| T-MATH-04 | | c == 0, negative input, c >= 10^29 on the wide path -> MathDomain |
| T-MATH-05 | | floorDiv corrects half-even: 5/2 = 2, 7/2 = 3, ceilDiv 5/2 = 3 |
| T-MATH-06 | | usdToAtoms 1.0000001 -> OffGrid; shift round trips for all scales |
| T-MATH-07 | | price36(3.68) = 3.0912e24; value(1e18) = 3,091,200 |
| T-MATH-08 | | maxBorrow(1,000 h, 3.68) = 1,932,000,000 |
| T-MATH-09 | | interest(1,000, 1 year) = 120,000,000 |
| T-MATH-10 | | incentive constant equals the formula |
| T-TIME-01 | `Test.Math` | assertWholeSeconds rejects fractional micros |
| T-TIME-02 | | requireLedgerTimeNear bounds (see T-BATCH-05) for mintTime |
| T-TIME-03 | | stale boundary 172,800 / 172,801 s via isLedgerTimeLE |
| T-TIME-04 | | secondsBetween negative -> TimeRegression |
| T-KYC-01 | `Test.Kyc` | decision Deny (sanctioned, CN) -> ScreeningNotClear |
| T-KYC-02 | | retail -> InstitutionalOnly |
| T-KYC-03 | | TW without LEGAL-REVIEW flag -> ScreeningNotClear; with flag -> credential carries the flag |
| T-KYC-04 | | freeze borrower1 after intent submission -> batch soft-rejects NotEligible (eligibility rechecked at batchTime) |
| T-KYC-05 | | Unfreeze with 1 approval -> VoteThreshold; 2 -> ok |
| T-KYC-06 | | kycExpiry < batchTime -> NotEligible; Compliance_Renew restores |
| T-ATT-01 | `Test.Attestation` | issuedAt <= lastIssuedAt -> AttestationReplay |
| T-ATT-02 | | validUntil <= issuedAt -> BadValidity |
| T-ATT-03 | | issuedAt in the future -> FutureAsOf |
| T-ATT-04 | | 1 signature -> QuorumNotMet |
| T-ATT-05 | | Python-signed `attestation_vectors.json` verify |
| T-GOV-01 | `Test.Governance` | execute with 1 approval -> VoteThreshold |
| T-GOV-02 | | execute after expiresAt -> VoteExpired |
| T-GOV-03 | | non-member propose -> NotMember |
| T-GOV-04 | | SetIntentsPaused True -> IntentFactory_Submit -> IntentsPaused |
| T-GOV-05 | | UpdatePoolOps changes maxItems; economic params unchanged |
| T-RES-01 | `Test.Setup.checkReserve` | after every batch in every test: sum(USDCx owned by ops, unlocked) == sum over pools (idle + marketCash) + treasury cash; `ReserveAttestation.matches == True` at the end of each fixture |
| T-CASH-01 | `Test.Cash` | preapproved transfer creates the receiver holding; sender change correct |
| T-CASH-02 | | allocation withdraw before settleBefore -> AllocationLocked; after -> ok |
| T-CASH-03 | | rejected intent: allocation cancelled, funds unlocked to sender |
| T-CASH-04 | | SpendLocked with wrong lockHolder -> CashInputMismatch |
| T-CASH-05 | | transfer with insufficient inputs -> InsufficientCash; foreign input -> CashInputMismatch |
| T-S6 | `Test.S6` | below |

**T-S6, `Test.S6`.** This is the 7 November Solidity S6 at cent precision.
1. Answer 3.65342900. Deposits: senior1 20,000; FL 3,000 split as junior1 2,250 and treasury co-invest 750 (25%). Allocate 23,000.
2. borrower1: 1,000 h, 20-day receipt. Limit **1,918.05**. Borrows 98% = **1,879.69**, fee **9.40**.
3. borrower2: 10,000 h, 60-day receipt. Borrows **18,796.89**, so utilisation is 89.9%.
4. After one day and a settle:
   - interest **6.7979** and curator **0.6798**;
   - seniors **+4.3843** and FL **+1.7338**;
   - Labs share **+0.4335**;
   - licence accrued **0.0566**.
5. borrower2 repays. After a settle and a thin day, FL earns 0.
6. Prints:
   - a non-emergency print at 1.4614 fails with DeviationTooLarge, meta bps=6000;
   - the emergency print at **1.4614** succeeds.
7. liquidator1 liquidates all of p1:
   - repaid **1,089.45** and bad debt **791.47**, in the same transaction;
   - senior **20,004.94** before and after settle;
   - FL **3,001.73 -> 2,210.26**;
   - Labs share of the loss **197.87**.

### c.3 Cross-language vectors and traces (contract between E1 and E2)

**Golden values.** Both sides assert these literally.

| Item | Value |
|---|---|
| Signer i private scalar | `int(sha256("petahour-poc-signer-{i}"), 16) mod n` (secp256k1 order), i = 0, 1, 2 |
| Signer 0 SPKI DER hex | `3056301006072a8648ce3d020106052b8104000a0342000425025f73a613174ea36e637bf08a5303393a056b2bae7f6e9bab499e5825edc3d0b2cbcc8748d263ed5d2b4ee364bb6a503350673339fd7b3a1543f5c1a76e4a` |
| Signer 1 | `3056301006072a8648ce3d020106052b8104000a03420004763e300f4af824aaf37cfa27b1b3e34d293b6d5d5b74d0907328cb427d520e1e86bf0c35f32f08fbd479dd30cf02d3667e5d18ad70b1504e6d321c3adb870b6d` |
| Signer 2 | `3056301006072a8648ce3d020106052b8104000a034200044efaebd1124623e21e5e4a30c1b3f06399bb236069e2e7bbf92930737464731efdbd3420a59dd0340a3eedfde74e8c74d93fc69e61469475bccc6215221350ee` |
| keysetHash (keysetId `tcpi-fed-v1`, threshold 2) | `ac3bc567cb1f3f989cb4ff9bdf994a25cec7fba20d439cdc4363bc50a893d2a6` |
| methodologyHash = keccak256("TCPI-v0.2-PoC") | `ae129e381d17c91ea94102897eaa05619bd3df1a2c9b139044620bbc6390fb3d` |
| inputsHash of trades `[["t-0001",300.0,3.7],["t-0002",252.0,3.6]]` | `9263f94b88e4bd0224e7f9d0ff8fab7092c91a305e355e546c70e3dfd13db31e` |
| asOf 2027-01-04T00:00:00Z in micros | `1799020800000000` |
| TCPI message (universe `petahour-poc`, index `TCPI-B200`, day 1, 3.68, vol 936, not emergency) | `PETAHOUR-TCPI-V1\|petahour-poc\|TCPI-B200\|day=1\|asOf=1799020800000000\|answer=3.68000000\|vol=936\|meth=ae12...fb3d\|inputs=9263...b31e\|emergency=0\|keyset=ac3b...d2a6` (full hashes) |
| sha256 of that message | `06de0215eafd5cd74f88564a9d142336e74027f930434cc3ef9bd5fca2bd76f0` |
| keccak256("") / ("abc") | `c5d24601...5d85a470` / `4e03657a...a12d6c45` (full values in `test_crypto.py`) |
| incentiveWad atoms | `1126760563380281690` |

**`tests/vectors/tcpi_vectors.json`** (E2 writes it through `petahour_canton.crypto.vectors`):
```json
{"keyset": {"keysetId": "tcpi-fed-v1", "keys": ["<hex0>","<hex1>","<hex2>"], "threshold": 2},
 "keysetHash": "ac3b...",
 "cases": [{"name": "ok_0_2", "fields": {"universeId": "...", "indexId": "...", "day": 1, "asOfMicros": 1799020800000000,
            "answer": "3.68000000", "volumeGpuHours": 936, "methodologyHash": "...", "inputsHash": "...", "emergency": false},
            "message": "<canonical text>", "sigs": [[0, "<derHex>"], [2, "<derHex>"]], "expect": "ok"},
           {"name": "one_sig", "...": "...", "expect": "labs/QuorumNotMet"}]}
```
Required cases:
- ok_0_1, ok_0_2, ok_1_2, ok_all;
- one_sig, descending, duplicate, wrong_key (a 4th key not in the keyset);
- tampered_inputs;
- high_s: a valid signature with S replaced by n - S. Its `expect` is `"either"`. Whether Daml's `secp256k1` accepts high-S is not documented, so E1 records the observed result in `docs/07_test_plan.md`. Production and mock signers always emit low-S, so no other case depends on it.

`attestation_vectors.json` has the same shape with the attestation fields.

**`tests/vectors/trace_<name>.json`** (E2 writes it through `petahour_canton.reference.traces`; E1's `gen_trace_module.py` turns it into Daml):
```json
{"name": "lend_01", "mode": "Parity", "params": {"lltvWad": "625000000000000000", "...": "all PoolConfigData economics as atom strings"},
 "setup": {"answer": "3.68000000",
           "receipts": [{"owner": "borrower1", "hours": "1000", "expiryOffset": 2592000, "positionId": "p1", "post": true}]},
 "steps": [
   {"t": 0,     "kind": "intent", "requester": "senior1", "op": {"tag": "OpSeniorDeposit", "assets": "10000.000000"},
    "expect": {"ok": true, "fill": {"sharesMinted": "10000000000000000"}, "state": {"...": "..."}}},
   {"t": 86400, "kind": "publish", "answer": "1.47200000", "emergency": true, "expect": {"ok": true}},
   {"t": 86400, "kind": "batch", "mode": "Lenient", "items": [{"requester": "...", "op": {}}], "expect": {"outcomes": [], "state": {}}}]}
```
- `t` is seconds after `start`. Each `intent` step is a 1-item Strict batch at `start + t`.
- `state` lists every field of `MarketState`, `VaultState` and `TreasuryState` (b.9.3) as decimal atom strings; times are given as `t` offsets. It also has `positions: {positionId: {borrowShares, collateral, feePaidUpTo}}` and `holdings: {party: {Senior, FirstLoss}}` (share atoms).
- Party names are the `World` field names.
- Op tags and field names are exactly those of `IntentOp`. Amounts are Decimal text on their grid.

Required traces: lend_01..05, fee_01..06, fly_model_{base,bear,bull,noloss}, crash_{31,35,40,50,60}, inv_0..7, s6. That is at least 28 traces and at least 1,000 steps.

**`math_vectors.json`:** `[{"a": "...", "b": "...", "c": "...", "floor": "...", "ceil": "..."} | {..., "error": "labs/MathDomain"}]`. Integers are decimal strings.

**Generated Daml.**
- `Test.Vectors` defines `mathCases : [MathCase]` (Numeric 0 literals such as `1234.0`), `tcpiCases : [SigCase]` and `attCases : [SigCase]`.
- `Test.Traces` defines one `trace_<name> : Script ()` per file, each calling `Test.Setup.runTrace`.
- Generators are deterministic: sorted keys, LF line endings.

### c.4 Mutation witnesses (T-MUT)
The 41 Labs behaviours from the Solidity mutation run are the regression bar.
- Phase 0: `tests/test_mutants.py` applies each mutation to the Python reference and requires at least one listed test or pin to fail.
- `Test.Mutants` contains `mut_<nn>` scripts that call the witness tests, so the mapping is executable.
- Daml source mutation (a script that edits `Labs.Pool.Logic` and rebuilds) is gate G1, not Phase 0.

| # | Behaviour | Killed by |
|---|---|---|
| 1 | receipt transfer unrestricted | T-RCP-04, T-RCP-05 |
| 2 | bad debt charged repeatedly | T-LEND-12 |
| 3 | origination fee not taken from the loan | T-FEE-01, T-FEE-02 |
| 4 | rollovers pay origination again | T-FEE-03 |
| 5 | licence clock loses time | T-FEE-19 |
| 6 | a senior loss comes off the mark | T-FEE-13 |
| 7 | a covered loss stays on the mark | T-FEE-12 |
| 8 | the mark falls with the vault | T-FEE-14 |
| 9 | curator paid twice or double | T-FEE-06, T-FEE-17 |
| 10 | deposits counted as income | T-FEE-08 |
| 11 | withdrawals not taken off the mark | T-FEE-10 |
| 12 | quoted or deposit price ignores the fee | T-FEE-07, T-FEE-09 |
| 13 | last lender leaves the fee behind | T-FEE-11 |
| 14 | seniors earn without limit | T-FLY-06, T-INV-04 |
| 15 | the curator's fee comes out of the seniors' yield | T-FEE-06, T-FLY-01 |
| 16 | losses never reach first-loss | T-LEND-10, T-FLY-10 |
| 17 | the excess vanishes | T-INV-01, T-FLY-01 |
| 18 | senior value includes first-loss money | T-FLY-05, T-FLY-07 |
| 19 | the hurdle never rises | T-FLY-08, T-FLY-09 |
| 20 | settling loses the yield or counts days twice | T-FLY-09, T-INV-02 |
| 21 | dust stays owed to nobody | T-FLY-26 |
| 22 | the hurdle ignores interest kept by seniors | T-FLY-24 |
| 23 | the next senior inherits an old hurdle | T-FLY-29 |
| 24 | a deposit skips settlement | T-FEE-09, T-FLY-23 |
| 25 | a late investor catches past earnings | T-FLY-23 |
| 26 | anyone can draw or book first-loss capital | T-LEND-17, T-FLY-38 |
| 27 | first-loss exit not recorded, stays on the mark, or raises no cash | T-FLY-27, T-FLY-28 |
| 28 | first-loss can leave ahead of a loss | T-FLY-11 |
| 29 | a shortfall follows new first-loss money | T-FLY-14 |
| 30 | the tranche or treasury can be rebound | T-FEE-27, T-FLY-32 |
| 31 | anyone can lend or pull the pool | T-LEND-15 |
| 32 | anyone can burn valuable shares | T-FLY-16 |
| 33 | clearing moves a loss onto seniors | T-FLY-17 |
| 34 | any senior yield accepted | T-FLY-34 |
| 35 | fee recipient can block depositors | T-FEE-15 |
| 36 | licence paid repeatedly | T-FEE-21, T-FEE-22 |
| 37 | Labs withdraws or co-invests ahead of the licence | T-FEE-23, T-FLY-37 |
| 38 | anyone moves Labs' money | T-FEE-25, T-FLY-38 |
| 39 | healthy positions liquidatable | T-LEND-06 |
| 40 | stale prices accepted | T-LEND-07, T-ORA-08 |
| 41 | frozen wallets stay eligible | T-KYC-04, T-LEND-16 |

---

## (d) Python package `petahour_canton` (E2)

### d.1 Module layout (`offchain/petahour_canton/`)
| Module | Contents |
|---|---|
| `__init__.py` | `__version__ = "0.1.0"`; re-exports `World`, `detect_tier`, `LabsError`, `CantonSim`, `JsonLedgerClient` |
| `config.py` | `PoolParams` (b.9.2 defaults), `Ports(json=7575, pebble=7864, side=8864)`, `TRAFFIC_USD_PER_MB = 60.0`, `FREE_BYTES_PER_20MIN = 200_000`, `START = 2027-01-04T00:00:00Z`, seeds (`SEED = 20261207`) |
| `atoms.py` | Exact kernel twin of `Labs.Math` and `Labs.Units`: `floor_div, ceil_div, mul_div_floor, mul_div_ceil, sub_floor0`; `usd_to_atoms(Decimal)`, `atoms_to_usd(int) -> Decimal` (6 dp), shares (12), hours (18), wad (18), answer (8); `MAX_ATOM = 10**38 - 1` with the **same** MathOverflow/MathDomain rules (including c < 10^29 on the wide path); `gen_math_vectors(n=500, seed=SEED)` |
| `errors.py` | `LabsError(error_id: str, meta: dict)`; `TransportError(code, http_status, body)`; `RETRY` map (b.4 table) |
| `crypto/keccak.py` | `keccak256(data: bytes) -> str`: pycryptodome if importable, else pure-Python Keccak-f[1600] (always tested) |
| `crypto/secp.py` | `Signer(index)` from the c.3 scalar; `spki_hex()`; `sign(msg_text) -> der_hex` (ECDSA-SHA256 over UTF-8, **low-S normalised**); `verify(sig, msg_text, spki_hex)` |
| `crypto/canonical.py` | `keyset_hash(keyset)`, `tcpi_message(fields)`, `attestation_message(fields)`: byte-identical to b.2; `micros(dt)`; `show_numeric(Decimal, scale)` (Daml `show` format) |
| `crypto/vectors.py` | `write_tcpi_vectors(path)`, `write_attestation_vectors(path)` (c.3 cases) |
| `reference/pool.py` | Pure port of `Labs.Pool.Logic`: `@dataclass MarketState, VaultState, TreasuryState, PositionState, PoolState`; views (b.9.4), mutators (b.9.5), `step(ctx, state, position, item) -> Ok(state, position, plan) | Rejection` (b.9.6) with identical error precedence; `apply_batch(state, items, batch_time, mode)` (b.9.10 ordering and quotas) |
| `reference/receipts.py` | `approve_mint(...)` checks in b.8 order; capacity arithmetic |
| `reference/oracle.py` | `quote(cfg, keyset, latest, now)` (b.7) |
| `reference/model.py` | `first_loss_return(loss_frac)` = (12% - 1.2% - loss - 0.87 x 8%) / 0.13; `crash_table(falls=[.31,.35,.40,.50,.60])` built by **running** the reference pool (500 positions drawn to 98%); `solve_emergency_answer(target_loss)` (bisection on Numeric 8) |
| `reference/traces.py` | `TraceRecorder`; `write_all(dir)` produces every trace in c.3 |
| `ledger/api.py` | `LedgerApi` Protocol (d.2) and the command dataclasses |
| `ledger/json_api.py` | `JsonLedgerClient(LedgerApi)` over `requests` (d.3) |
| `ledger/values.py` | Daml-LF JSON codec (d.3) |
| `ledger/templates.py` | `tid(pkg, module, entity) -> "#pkg:Module:Entity"`; constants for every template in section (b) |
| `sim/canton.py` | `CantonSim(LedgerApi)` (d.4) |
| `sim/topology.py` | `Topology`, `SyncSpec`, `ParticipantSpec`, `PartyHosting`; presets |
| `sim/bft.py`, `sim/confirm.py`, `sim/privacy.py`, `sim/clock.py`, `sim/reassign.py`, `sim/traffic.py` | d.4 |
| `sim/handlers/*.py` | Executable Python models of every template and choice in section (b), dispatching to `reference/*` (d.4) |
| `mocks/*.py` | d.5 |
| `orchestrator/world.py` | `World` facade used by the notebook (d.6) |
| `orchestrator/batcher.py` | Off-ledger batcher (d.6) |
| `orchestrator/monitor.py` | Liquidation monitor that flags `LiquidationOpportunity` |
| `orchestrator/scenarios.py` | `s01_onboarding ... s17_evm_compare` (each returns `ScenarioResult`) |
| `reports/tables.py`, `reports/charts.py`, `reports/evm.py` | pandas and matplotlib helpers; EVM comparison reading `scripts/evm_baseline.json` |

### d.2 `LedgerApi` (one interface, two implementations)
```python
@dataclass(frozen=True) class CreateCommand:   template_id: str; args: dict
@dataclass(frozen=True) class ExerciseCommand: template_id: str; contract_id: str; choice: str; args: dict
@dataclass(frozen=True) class CreateAndExercise: template_id: str; args: dict; choice: str; choice_args: dict
@dataclass(frozen=True) class Disclosed: template_id: str; contract_id: str; created_event_blob: str; synchronizer_id: str | None
@dataclass class Submission:
    act_as: list[str]; commands: list; read_as: list[str] = []; command_id: str = uuid4().hex
    disclosed: list[Disclosed] = []; synchronizer_id: str | None = None; user_id: str = "petahour-labs-poc"
@dataclass class Event: kind: Literal["created","archived","exercised"]; contract_id: str; template_id: str
    args: dict | None; choice: str | None; result: Any | None; witnesses: list[str]
@dataclass class TxResult: update_id: str; offset: int; events: list[Event]; exercise_result: Any; bytes_estimate: int
class LedgerApi(Protocol):
    def version(self) -> dict
    def synchronizers(self) -> list[str]
    def allocate_party(self, hint: str, synchronizer_id: str | None = None) -> str
    def create_user(self, user_id: str, primary_party: str, act_as: list[str], read_as: list[str]) -> None
    def upload_dar(self, path: str, synchronizer_id: str | None = None) -> str            # main package id
    def submit(self, sub: Submission) -> TxResult                                         # raises LabsError / TransportError
    def active_contracts(self, parties: list[str], template_ids: list[str] | None = None,
                         at_offset: int | None = None) -> list[Event]
    def ledger_end(self) -> int
    def reassign(self, contract_id: str, source: str, target: str, submitter: str) -> dict  # {unassignMs, assignMs, counter}
```
Sim-only extras live on `CantonSim` and are never called by code that must also run live: `clock`, `inject`, `clear_faults`, `projection`, `traffic`.

### d.3 `JsonLedgerClient`
- `JsonLedgerClient(base_url="http://localhost:7575", token=None, timeout=30, session=None)`. Liveness: `GET /livez`. Version: `GET /v2/version`.

| Method | HTTP |
|---|---|
| `allocate_party` | `POST /v2/parties` `{"partyIdHint": hint, "identityProviderId": "", "synchronizerId": sid}`, called once per synchronizer (the second call for an existing hint is idempotent: treat ALREADY_EXISTS as success and look the party up via `GET /v2/parties`) |
| `create_user` | `POST /v2/users` `{"user": {"id": ..., "primaryParty": ..., "isDeactivated": false, "identityProviderId": ""}, "rights": [{"kind": {"CanActAs": {"value": {"party": p}}}}, ...]}` (Tier B uses one PoC user with rights for all PoC parties; production uses one user per app) |
| `upload_dar` | `POST /v2/dars?vetAllPackages=true&synchronizerId=<sid>`, body = DAR bytes, `Content-Type: application/octet-stream`; package id read from `build/dars/manifest.json` |
| `submit` | `POST /v2/commands/submit-and-wait-for-transaction` with `{"commands": {"commands": [...], "commandId", "userId", "actAs", "readAs", "disclosedContracts": [...], "synchronizerId"?}, "transactionFormat": {"eventFormat": {"filtersByParty": {p: {"cumulative": [{"identifierFilter": {"WildcardFilter": {"value": {"includeCreatedEventBlob": false}}}}]}}, "verbose": true}, "transactionShape": "TRANSACTION_SHAPE_LEDGER_EFFECTS"}}`. Commands: `{"CreateCommand": {"templateId", "createArguments"}}`, `{"ExerciseCommand": {"templateId", "contractId", "choice", "choiceArgument"}}`, `{"CreateAndExerciseCommand": {...}}` |
| `active_contracts` | `POST /v2/state/active-contracts` with `{"activeAtOffset": ledger_end(), "eventFormat": {"filtersByParty": {p: {"cumulative": [{"identifierFilter": {"TemplateFilter": {"value": {"templateId": tid, "includeCreatedEventBlob": true}}}}]}}, "verbose": false}}` (wildcard filter when `template_ids` is None) |
| `ledger_end` | `GET /v2/state/ledger-end` -> `{"offset": n}` |
| `synchronizers` | `GET /v2/state/connected-synchronizers` (fallback: `build/sandbox/ports.json` plus the config) |
| `reassign` | `POST /v2/commands/submit-and-wait-for-reassignment` with an `UnassignCommand`, then the `AssignCommand` using the returned `reassignmentId`; timing measured client-side |

**Errors.**
- HTTP 4xx/5xx body: `labs/[A-Za-z]+` is extracted by regex from the whole body, and meta is taken from `context` when present. That gives `LabsError`; anything else is `TransportError` with the Canton error code, if present.
- Retries follow b.4 (backoff from 250 ms, factor 2, cap 8 s, full jitter, at most 8 tries) for retryable codes only.

**Daml-LF JSON codec** (`ledger/values.py`; verified against the sandbox by `test_json_api_live.py`):

| Daml | JSON |
|---|---|
| Party, Text, ContractId | string |
| Int | string (decimal) |
| Numeric n / Decimal | string with exactly n decimals on output; accepts any on input |
| Bool | true/false |
| Time | `"2027-01-04T00:00:00Z"` (microsecond precision allowed) |
| RelTime | `{"microseconds": "172800000000"}` |
| Optional | `null` or the value; nested `Optional (Optional a)` uses `[]` / `[v]` |
| List | array |
| Record | object by field name |
| Variant | `{"tag": "Ctor", "value": ...}` |
| Enum (Mode, Tranche, MemberTier, ScreeningDecision, BatchMode, OpClass) | `"Ctor"` |
| `TextMap a` | object |
| `Map k v` | `[[k, v], ...]` |
| `Set a` (DA.Set) | `{"map": [[a, {}], ...]}` |
| Unit | `{}` |
| Tuple (a, b) | `{"_1": a, "_2": b}` |

### d.4 `CantonSim`: in-memory Canton with the same interface
**State.**
- Topology: synchronizers, participants and party hosting.
- Per-synchronizer contract store: cid, template id, args, signatories, observers, synchronizer, reassignment counter, created-at ledger time.
- One global offset.
- Per-participant event logs (projections).
- `SimClock` (microsecond virtual time; `advance(seconds)`).
- Traffic ledger per submitting participant.

**Template semantics.**
- `sim/handlers` registers, per template id: `signatories(args)`, `observers(args)`, `ensure(args)`, and per choice `controllers(args, choice_args)`, `consuming: bool`, `body(ctx, args, choice_args) -> result`.
- `ctx` gives `create`, `exercise`, `fetch`, `archive`, `ledger_time_ge/lt/le/gt`, the authorizers and `fail(errorId, meta)`.
- The authorization rules are Daml's:
  - a create needs all signatories within the authorizers;
  - an exercise needs all controllers;
  - the authorizers in a body are the signatories plus the controllers.
- Bodies of the Labs choices call `reference/*`, so the simulator and the reference cannot drift.

**Topology presets** (`sim/topology.py`):

| Preset | Synchronizers | Participants and hosting |
|---|---|---|
| `poc()` | `labs-sync-sim` (N=4, f=1), `global-sim` (N=13, f=4, quorum 9, 11 operators) | P-L, P-T, P-A (Labs), P-PH (Petahour), P-USDC (USDCx admin), P-U1..P-U4 (users). `labs-ops`: P-L/P-T/P-A Confirmation, threshold 2. `labs-compliance`: same, threshold 2. Local parties: Submission on P-L. |
| `labs_shadow()` | 4-node CantonBFT, f=1, mediator 1 | as poc |
| `labs_sync()` | N=7, f=2, quorum 5; mediators 5, threshold 3 | as poc |
| `global_sync()` | N=13, f=4, quorum 9 | as poc |

**Sequencing (`sim/bft.py`).**
- f = floor((N - 1) / 3), quorum = 2f + 1.
- A submission is ordered iff honest live nodes >= quorum. Otherwise the synchronizer **halts**: no ordering, no fork, and the submit raises `TransportError("SEQUENCER_UNAVAILABLE")`.
- Byzantine nodes (<= f) equivocate. The model detects it and records `byzantine_detected`; ordering continues.
- More than f byzantine nodes: the sim refuses to run (`UnsafeConfiguration`), because the protocol guarantees nothing beyond f.
- Latency model: `base 250 ms + 40 ms x log2(N)`, plus 1 extra round when crashed nodes are greater than 0. It is used only for relative plots.

**Two-phase confirmation (`sim/confirm.py`).**
1. Phase 1: the submitting participant interprets and builds views. Each informee participant receives its views.
2. Phase 2: each **confirming** party's hosting participants re-execute their views (with the same handlers) and vote approve or reject.
3. The mediator rule:
   - a party is satisfied when approvals >= its threshold;
   - it rejects when rejections > (hosting count - threshold);
   - otherwise the transaction times out after `confirmation_timeout = 30 s` of simulated time.
4. The transaction commits iff every confirming party is satisfied and the mediator group has at least its threshold alive.
5. Fault kinds:
   - `ParticipantDown(pid)`: no vote;
   - `ParticipantMalicious(pid, mode="reject_all" | "approve_all")`;
   - `SequencerCrash(sync, k)`;
   - `SequencerByzantine(sync, k)`;
   - `MediatorDown(sync, k)`;
   - `Latency(ms)`.
6. A malicious `approve_all` on an invalid transaction cannot commit when the honest re-executions reject and the threshold needs them.

**Privacy (`sim/privacy.py`).**
- Informees per node:
  - create: signatories and observers;
  - consuming exercise: stakeholders and actors (plus choice observers);
  - nonconsuming exercise: signatories and actors;
  - fetch: signatories and actors.
- A participant receives the subtree of each node where it hosts an informee (witnesses).
- `projection(participant)` and `visible_contracts(party)` back the privacy matrix.
- `active_contracts` in the sim returns only what the requested parties are stakeholders of, as on Canton.

**Ledger time (`sim/clock.py`).**
- Each submission gets `ledger_time = clock.now` (or a caller-provided `ledger_time`, which must be within `max_skew = 60 s` of the record time, else `TransportError("LOCAL_VERDICT_LEDGER_TIME_OUT_OF_BOUND")`).
- `isLedgerTime*` predicates evaluate against it.
- `clock.advance(seconds)` moves virtual time and never moves backwards.

**Reassignment (`sim/reassign.py`).**
- `unassign(cid, source, target)`: requires all stakeholders hosted on participants connected to both synchronizers (else `TransportError("REASSIGNMENT_NOT_POSSIBLE")`). The contract becomes in-flight: unusable on both synchronizers, and exercising it raises `CONTRACT_NOT_FOUND`.
- `assign(reassignment_id)`: activates it on the target and increments the counter.
- The two steps are **separate transactions**. If assign never happens, the stakeholders can assign later (no atomicity across synchronizers).
- Simulated latency: 0.71 s, the sandbox measurement.

**Traffic (`sim/traffic.py`).**
- `bytes(tx) = A + Σ_views (B + C x payload_bytes(view)) x (1 + D x (recipients(view) - 1))`, where `payload_bytes` is the length of the canonical JSON of the view's args and results.
- E2 fits A, B, C and D (non-negative) by least squares to three anchors, and freezes them in `config.py` with the fit date:
  - preapproved USDCx transfer **4,448 B**;
  - propose-and-accept **8,554 B**;
  - MainNet CC transfer **about 8.4 KB**.
- Cost is `bytes x 60 / 1e6` USD. The free tier, 200,000 B per 20 min per participant, is tracked but reported separately.
- `annual_cost(scenario)` reproduces ADR 9.3 exactly: L = US$30,940 (3.9 bp), H = US$219,625 (27 bp).

### d.5 Mock off-chain network (`mocks/`)
| Mock | Behaviour |
|---|---|
| `silicon_data.py` `SiliconDataFeed(seed)` | Tickers `SDB200RT` 6.44, `SDH100RT` 2.95, `SDA100RT` 1.80 (USD per GPU-hour, starting values); seeded random walk (daily sigma 2%, a scheduled -60% shock is available for the crash scenario); requires header `X-API-Key: petahour-poc-demo-key` over HTTP (401 otherwise). Used as the **reference band** for the TCPI engine's sanity check, not as the TCPI itself. |
| `tcpi_federation.py` `TcpiEngine`, `FederationSigner(i)`, `Federation(signers=[0,1,2], threshold=2)` | Trades `(trade_id, gpu_hours, price)`. Winsorize prices to ±10% of the volume-weighted median. VWAP rounded half-even to 8 dp. Sunset rule: a new print needs at least 500 GPU-h of trailing-30-day volume, otherwise carry forward the previous answer (flagged `carried=True`). Non-emergency prints that move more than 25% are refused locally (matching the ledger's DeviationTooLarge). inputs_hash per c.3. methodologyHash = keccak256("TCPI-v0.2-PoC"). `Federation.sign_round(fields, signers=[0,2])` returns the sigs. `publish(ledger, ...)` builds the `TcpiFeed_Publish` command. |
| `pod_nras.py` `MockNras`, `AttestationService` | NRAS issues an EAT as a JWS compact (ES384, P-384 key from seed, `kid = "mock-nras-es384-1"`) with claims `{passportId, measurement, nonce, iat, exp}`. The service verifies the JWS and expected measurement, derives `nonce = keccak256(teeKey ‖ issuedAtMicros ‖ random32)`, has the federation 2-of-3 sign the attestation message (b.2) and submits `Attestation_Record`. A replayed issuedAt is refused locally and on-ledger (AttestationReplay). |
| `kyc.py` `MockKyc` | `screen(name, party, country, investor_class) -> ScreeningResult` fields. EAR countries {CN, RU, IR, KP, SY, CU, BY, MM, VE} give Deny. `investor_class == "retail"` gives Clear but issuance then fails InstitutionalOnly. TW gives Clear with flag `LEGAL-REVIEW:TW-VASA`. `caseRef = sha256(name + "\|" + party)[:16]`. No PII is sent to the ledger: only caseRef, country code, class and flags. |
| `warehouse.py` `MockCustodian` | Creates `BailmentRecord` (bailmentHash = sha256 of the canonical JSON `{passportId, host, gpuHours, expiry, location}`), location "TPE-DC1" |
| `liquidator.py` `LiquidatorBot(party, budget)` | Reads only what its party can see: `LiquidationOpportunity` and its own holdings. For each opportunity it computes the seize amount (all collateral, or the minimum restoring health) and `maxRepay = reference repaid + 0.5%`, then submits `OpLiquidate` (normal mode) or tops up a `StandingBid` (crash mode). Never sees positions directly. |
| `http_server.py` `MockServer(port=0)` | `http.server` in a background thread. Endpoints: `GET /silicon-data/v1/prices?ticker=`, `POST /tcpi/v1/trades`, `GET /tcpi/v1/rounds/latest`, `POST /nras/v1/attest`, `POST /kyc/v1/screen`, `POST /warehouse/v1/bailments`. JSON only, bound to 127.0.0.1, `.start()` / `.stop()`. |

### d.6 Orchestrator, batcher and `World` (the notebook's only entry point)
```python
def detect_tier(base_url="http://localhost:7575", dars_dir="build/dars") -> Literal["A","B"]
    # env PETAHOUR_TIER in {"A","B"} wins; else B iff GET /livez == 200 within 1 s AND manifest.json exists
class World:
    @classmethod
    def offline(cls, mode="Parity", topology="poc", seed=SEED) -> "World"        # CantonSim + mocks + reference
    @classmethod
    def live(cls, base_url="http://localhost:7575", dars_dir="build/dars") -> "World"   # JsonLedgerClient + mocks
    ledger: LedgerApi; parties: dict[str, str]; mocks: Mocks; batcher: Batcher; tier: str
    def bootstrap(self) -> pd.DataFrame          # parties, DARs (live), OpsRules, CreatePool vote, faucet, preapprovals
    def onboard(self, name, country="CH", investor_class="institutional") -> dict   # screen + credential (or LabsError)
    def publish_tcpi(self, trades=None, answer=None, emergency=False, signers=(0, 2)) -> dict
    def register_passport(self, host, passport_id, sku, gpu_count) -> None ; def attest(self, passport_id) -> dict
    def mint_receipt(self, host, hours, expiry_seconds, passport_id="P-1", owner=None) -> str
    def deposit_senior(self, who, usd); def deposit_first_loss(self, who, usd)
    def treasury_fund(self, usd); def treasury_co_invest(self, usd); def treasury_withdraw(self, usd)
    def allocate(self, usd); def deallocate(self, usd)
    def post_collateral(self, who, receipt_ids, position_id); def withdraw_collateral(self, who, position_id, hours)
    def borrow(self, who, position_id, usd, max_fee=None); def repay(self, who, position_id, usd)
    def liquidate(self, who, borrower, position_id, seize_hours=None, max_repay=None)
    def settle(self); def pay_licence(self, who="anyone"); def collect_curator_fees(self, shares=None); def clear_worthless(self)
    def advance(self, seconds)                  # sim: clock; live: refuses > 300 s (NotSupportedLive)
    def fork(self) -> "World"                   # sim only: deep copy of ledger, clock and mocks for side demos
    def flush(self, mode="Strict") -> list      # run one batch of queued intents; deposit-style methods queue then flush
    def state(self) -> PoolState                 # atoms, read from the ledger (PoolLedger ACS) and decoded
    def snapshot(self) -> dict                   # PoolSnapshot fields as Decimal USD
    def privacy_matrix(self) -> pd.DataFrame     # parties x template counts (ACS per party)
    def traffic_report(self) -> pd.DataFrame     # per op: bytes, USD (sim exact model; live = JSON size proxy, labelled)
    def checks(self) -> pd.DataFrame             # accumulated Check(name, expected, actual, ok)
```
**Batcher.**
- Collects `PoolIntent`s through its user's `readAs labs-ops` right on P-L (the batcher party is not a stakeholder of intents), sorts them by `(opClass, requestedAt, intentId)`, applies quotas and K = adaptive (start 50, halve on bytes > 300 KB or a timeout, double on success, cap 100).
- Stamps `batchTime = floor(now)` and submits `Batch_Apply` with `commandId = sha256(poolId|batchSeq)`.
- On `CONTRACT_NOT_FOUND` it bisects. On `labs/SeqMismatch` it re-reads.
- Liquidation priority batches run first when `LiquidationOpportunity` exists.

**Monitor.** After every batch and every TCPI print, `monitor.py` reads positions through its user's `readAs labs-ops` right on P-L (the monitor party is not a stakeholder), computes health with `reference.pool`, and submits `Monitor_Flag` (`actAs monitor`, `readAs labs-ops`) for unhealthy positions. The ledger re-checks health inside the choice. The sim grants the same read rights.

**Live mode caveats** (documented in the notebook):
- no static time, so economic year-long results come from the sim;
- live runs replay the same intents at wall-clock time, and every `PoolLedger` field is compared with `reference.pool` evaluated at the ledger's actual `batchTime`s;
- `paidTrafficCost` is 0 on the sandbox, so bytes are a proxy.

---

## (e) Notebook plan: `notebooks/petahour_labs_canton_poc.ipynb` (E3)

**Rules.**
- The notebook runs top to bottom with *Restart and Run All*, in Tier A with no network beyond 127.0.0.1, in under 10 minutes on the reference Mac.
- Every code cell starts with a `# --- <id>: <purpose> ---` comment and has inline comments for each non-obvious line.
- Every pinned number is checked with `check(name, expected, actual, tol)`, which records it in `w.checks()` and raises at once on failure.
- Tier B cells call `if TIER != "B": skip("...")`. `skip` prints a one-line reason and returns, so the cell still succeeds.
- Side demos run on `w.fork()`, so the main S6 timeline is never disturbed.
- The notebook is committed **with outputs** from a Tier A run. `make notebook` re-executes it into `build/`.
- E3 may author it with `nbformat` from a script (`scripts/build_notebook.py`, optional).

| Cell | Type | Content | Shows and checks |
|---|---|---|---|
| **0. Front matter** | | | |
| N00 | md | Title, date, purpose. Tier A (offline simulator plus mocks plus exact reference) versus Tier B (adds the live `dpm sandbox`). How to run: `make env notebook`, or `make build sandbox-up notebook`. Demo keys only; mock data; what is simulated. | |
| N01 | code | Imports; add `ROOT/offchain` to `sys.path`; pandas and matplotlib settings; `SEED`; version table | python, pandas, matplotlib, `petahour_canton.__version__` |
| N02 | code | `TIER = detect_tier()`; `w = World.offline(mode="Parity", topology="poc")`; `live = World.live() if TIER == "B" else None` | Prints the tier and the reason |
| N03 | md | Architecture in one page: party table, synchronizers, the single-writer batch, links to `docs/01..05` diagrams | |
| N04 | code | `w.bootstrap()` | Parties table with hosting participants and thresholds; check labs-ops threshold 2 on P-L/P-T/P-A |
| **1. Onboarding (KYC and sanctions)** | | | |
| N05 | md | What goes on-ledger (caseRef, country, class, flags) and what never does (names, documents) | |
| N06 | code | Start `MockServer`. Onboard senior1, senior2, junior1, borrower1, borrower2, liquidator1, anyone, host1, twSupplier, sanctioned, retail through `POST /kyc/v1/screen` | Table name, decision, flags, result. Checks: sanctioned -> labs/ScreeningNotClear; retail -> labs/InstitutionalOnly; twSupplier flag LEGAL-REVIEW:TW-VASA |
| N07 | code | Freeze `anyone` (immediate); unfreeze with 1 approval, then 2 | VoteThreshold, then success |
| **2. Oracle (TCPI federation, adapter, staleness)** | | | |
| N08 | md | TCPI pipeline: trades, winsorize, VWAP, sunset, 2-of-3 signatures, on-ledger checks | |
| N09 | code | Silicon Data band via HTTP with `X-API-Key`; synthetic trades; engine dry run (not published) | Trades table with winsorized flags; VWAP; sunset rule demo (volume < 500 -> carried) |
| N10 | code | Publish day 1 = 3.68000000, signers 0 and 2; adapter quote | answer, 84%, `price36`; check **3,091,200** atoms per GPU-hour |
| N11 | code | On `fork()`: 1 signature; same day; 60% move non-emergency; +172,800 s, then +172,801 s | QuorumNotMet; DayNotIncreasing; DeviationTooLarge bps=6000; fresh, then StalePrice age=172801 |
| N12 | code | Publish day 2 = 3.65342900 (the S6 print), signers 0 and 1 | Any 2 of 3 work; latest round table |
| **3. Receipts (capacity, attestation)** | | | |
| N13 | md | Passport, PoD/NRAS attestation, capacity registry, direct pledge (why no wrapper) | |
| N14 | code | Register P-1 (host1, B200, 8 GPUs); NRAS EAT (kid `mock-nras-es384-1`), nonce, 2-of-3 attestation | EAT header and claims; attestation contract |
| N15 | code | On `fork()`: passport with 1 GPU and an 80 h window; mint 81, then 50, then 50; suspend, then mint | ExceedsPhysicalCapacity(81, 80); ok; ExceedsPhysicalCapacity(50, 30); NotAttested |
| N16 | code | S6 receipts: 1,000 h (20 d) for borrower1, 10,000 h (60 d) for borrower2; transfer offers accepted | Capacity used 11,000 of the window; custodian sees the receipts |
| **4. Deposits** | | | |
| N17 | code | Treasury funds 750; senior1 20,000; junior1 2,250; treasury co-invests 750 (25% of FL); one batch | Batch table (items, classes, outcomes); holdings per party |
| N18 | code | Curator allocates 23,000 | Pool state (idle, marketCash, tSA); check pool = 23,000.00 |
| **5. Borrow** | | | |
| N19 | code | borrower1 posts 1,000 h; limit; borrows 98% | Check limit **1,918.05**, borrow **1,879.69**, fee **9.40**; on `fork()` 1,918.06 -> InsufficientCollateral |
| N20 | code | borrower2 posts 10,000 h and borrows 18,796.89 | Check utilisation **89.9%** |
| **6. Accrual, settle, curator fee, licence** | | | |
| N21 | md | Lazy accrual; views versus state; why settle is a batch item | |
| N22 | code | `advance(86400)`; view, then settle | Checks: interest **6.7979**, curator **0.6798**, seniors **+4.3843**, FL **+1.7338**, Labs **+0.4335**, licence **0.0566** |
| N23 | code | Collect curator fees to the treasury; `anyone` pays the licence | Treasury cash; Petahour's view: only LicenceLedger and TreasuryLedger |
| N24 | code | borrower2 repays; settle; thin day | Check FL earns **0** |
| N25 | code | On `fork()`: licence timeline 73 d on 1,000, idle, 73 d on 1,500 | Check **0.20**, then **0.50**; line chart of licence against loan balance |
| **7. Economics: base, bear, bull** | | | |
| N26 | md | Model formula and the test book (8,700 / 1,300, 10,000 lent, 6,500 h) | |
| N27 | code | `scenarios.s09_model_cases()` on fresh simulators | Table loss, FL left, return; checks **2,185 / 646 / 2,569 bps** (±1); bar chart; closed-form comparison |
| N28 | code | Co-invest split | Checks Labs **96 of 384**, junior 288; quarter of 284 = **71.00** |
| **8. Crash: liquidation and loss landing** | | | |
| N29 | md | Emergency prints, monitor, standing bids, why the loss lands in the same transaction | |
| N30 | code | S6: 1.4614 non-emergency, then emergency; monitor flags p1; `LiquidatorBot` liquidates | Checks DeviationTooLarge(6000); repaid **1,089.45**; bad debt **791.47**; senior **20,004.94**; FL **3,001.73 -> 2,210.26**; Labs share **197.87**; the transaction's events show `badDebtTotal` rising in the liquidation transaction |
| N31 | code | Fresh simulator: 500 positions at 98% of limit, TCPI -40%, standing bids, priority batches K=100 | Batches, items, bytes, simulated minutes; check loss **13.06%** (±0.2% rel.) |
| N32 | code | `crash_table()` for 31/35/40/50/60% | Table and chart; checks 5.8%, 27.6% and 42.0% losses, seniors -16.7% and -33.4% |
| **9. clearWorthless restart** | | | |
| N33 | code | Fresh F-BOOK; 2,000 loss wipes FL; `anyone` clears; new junior deposits 1,000 | Checks seniors 8,000 and covered 1,300; `flGeneration` 1; new FL value 1,000.00; senior value unchanged by clear; stale holdings burned by `HkBurnStale` |
| **10. Canton properties** | | | |
| N34 | md | BFT model (N, f, quorum); confirmation thresholds; what "halt" means (safe, not live) | |
| N35 | code | Sequencer fault matrix for N = 4, 7, 13: crash k = 0..f+1; byzantine f | Predicted against observed (commit or halt); check all equal |
| N36 | code | Confirmation faults: P-T down; P-T and P-A down; P-T reject_all; P-T approve_all on an invalid transaction; mediators 2 and 3 of 5 down | Table; checks match the ADR B5 prediction table |
| N37 | code | Relative latency against N | Chart, labelled "model, not a measurement" |
| N38 | md | Privacy: who sees what, and why | |
| N39 | code | `w.privacy_matrix()` | Heat map of parties against templates; checks borrower2 sees 0 of borrower1's positions, petahour sees no positions, liquidator1 sees opportunities but not positions, usdcxAdmin sees all USDCx holdings (noted as a property of the registry), senior1 sees PoolSnapshot |
| N40 | code | Projection of the S6 liquidation transaction | Participants against views received |
| N41 | md | Non-atomic reassignment and the USDCx-on-GS rule | |
| N42 | code | Reassign a pool cash holding labs-sync-sim -> global-sim; use it in flight; assign; transfer to the redemption party on global-sim | Timings (0.71 s modelled); CONTRACT_NOT_FOUND while in flight; counter 1 |
| N43 | code | Tier B: the same on the sandbox (synchronizer-1 -> synchronizer-2) | Measured ms; skipped in Tier A |
| **11. Traffic cost and EVM comparison** | | | |
| N44 | code | Bytes and USD per S6 operation from the simulator | Table; calibration checks 4,448 B and 8,554 B (±10%) |
| N45 | code | Annual L and H | Checks **US$30,940 (3.9 bp)** and **US$219,625 (27 bp)** |
| N46 | code | Batch bytes against B = 10, 50, 100 and the 880 kbps budget | Chart; 50 items = 320 to 770 KB |
| N47 | code | EVM gas table from `scripts/evm_baseline.json`; parameters gas price and ETH/USD at the top of the cell | Side-by-side table; markdown caveats (privacy, finality, DvP, institutional controls) |
| **12. Tier B live replay** | | | |
| N48 | md | What runs live, and what cannot (time) | |
| N49 | code | Tier B: `live.bootstrap()`; S6 steps 1 to 5 live; compare every `PoolLedger` field with `reference.pool` at the ledger's `batchTime`s | Table field, live, reference, equal; check all equal |
| N50 | code | Tier B: per-party ACS counts via `/v2/state/active-contracts` | Check borrower2 sees 0 of borrower1's positions |
| **13. Summary** | | | |
| N51 | code | `pd.concat` of all checks; stop MockServer | Check `all(ok)`; count of checks (at least 60) |
| N52 | md | What the PoC proves and does not (simulator is not Canton; mocks; live time limits); next steps with links to the implementation plan | |

---

## (f) pytest list (E2, except `test_docs.py` and `test_notebook.py` by E3)

Markers are configured in `pyproject.toml`:
- default `addopts = -m "not heavy and not slow"`;
- `live` tests auto-skip unless `/livez` answers.

| File | Tests (each is one function unless noted) |
|---|---|
| `test_atoms.py` | `test_math_vectors` (500); `test_floor_ceil_identities` (random 10k); `test_overflow_and_domain`; `test_unit_round_trips`; `test_price36_and_value_pin` (3,091,200); `test_max_borrow_pin` (1,932,000,000); `test_incentive_constant` |
| `test_crypto.py` | `test_keccak_known` ("" and "abc"); `test_keccak_pure_matches_fast`; `test_signer_keys_golden`; `test_keyset_hash_golden`; `test_tcpi_message_golden` (c.3 string and sha256); `test_sign_verify_low_s`; `test_vectors_regenerate_identically` |
| `test_reference_lending.py` | One test per T-LEND-01..17 on `reference.pool` (same names) |
| `test_reference_fees.py` | One per T-FEE-01..29 |
| `test_reference_firstloss.py` | One per T-FLY-01..39 |
| `test_reference_receipts.py` | T-RCP-07, 08, 11, 12, 13 and the check order |
| `test_reference_batch.py` | `test_batch_equals_sequential` (property, 200 random lists); ordering key; quotas; Strict and Lenient |
| `test_model.py` | `test_model_cases` (2,185/646/2,569 bps and 384/284/84/334); `test_crash_table` (31/35/40/50/60%); `test_solve_emergency_answer` |
| `test_fuzz.py` | `test_curator_takes_exact_share` (5,000); `test_settle_moves_nobodys_money` (5,000); `test_tranches_add_up` (5,000) |
| `test_invariants.py` | `test_invariants_standard` (64 runs x 64 actions); `test_invariants_heavy` (`@heavy`, 200,000 actions); `test_repeated_wipeouts` |
| `test_mutants.py` | `test_mutant_killed[01..41]` (parametrised; each mutant must fail at least one witness) |
| `test_s6.py` | `test_s6_pins` (all c.2 T-S6 values at cents) |
| `test_traces.py` | `test_traces_written` (28+ files, at least 1,000 steps); `test_trace_replay_self_consistent` |
| `test_sim_auth.py` | Signatory, controller and authority-chaining rules; unauthorised create or exercise fails |
| `test_sim_bft.py` | f and quorum for N = 4, 7, 13; crash f live; crash f+1 halt with no fork; byzantine f detected and live; `UnsafeConfiguration` beyond f |
| `test_sim_confirmation.py` | Threshold 2 of 3: one down live; two down time out; reject_all minority live; approve_all on an invalid transaction does not commit; mediator thresholds |
| `test_sim_privacy.py` | Informee rules per node kind; `active_contracts` stakeholder filter; the N39 expected matrix |
| `test_sim_time.py` | Skew bound 60 s; `isLedgerTime*` predicates; the clock never moves backwards |
| `test_sim_reassign.py` | Unassign/assign; in-flight unusable; counter; hosting requirement; no atomicity |
| `test_sim_traffic.py` | Calibration anchors (±10%); US$60/MB; free tier tracking; `annual_cost` L and H exact |
| `test_sim_vs_reference.py` | The simulator with Labs handlers equals `reference.pool` field for field on every trace |
| `test_mocks_tcpi.py` | Winsorize ±10%; VWAP rounding; sunset at 500 GPU-h with carry-forward; 25% local limit; inputs_hash golden; any 2 of 3 |
| `test_mocks_attestation.py` | ES384 EAT verifies; tampered claim fails; nonce format; replay refused |
| `test_mocks_kyc.py` | EAR countries denied; retail; TW flag; caseRef = sha256(name\|party)[:16] |
| `test_mocks_http.py` | Endpoints; 401 without `X-API-Key`; binds 127.0.0.1 only |
| `test_json_api_shapes.py` | Golden request bodies for every `JsonLedgerClient` method (fake transport, no network); value codec round trips (d.3 table) |
| `test_json_api_live.py` (`@live`) | Party allocation on 2 synchronizers; DAR upload; create and exercise; ACS; ledger-end; reassignment; a `labs/*` error is parsed into `LabsError` |
| `test_batcher.py` | Ordering; quotas; adaptive K; bisect on CONTRACT_NOT_FOUND; SeqMismatch re-read; retry map backoff schedule |
| `test_monitor_liquidator.py` | Monitor flags only unhealthy positions; the liquidator never reads positions; standing bid fills |
| `test_world_scenarios.py` | Each `scenarios.sNN_*` runs offline and returns all checks ok |
| `test_evm_compare.py` | Reads `evm_baseline.json`; totals (714k gas lifecycle) |
| `test_notebook.py` (`@slow`, E3) | Executes the notebook with `nbclient`, `PETAHOUR_TIER=A`, timeout 1,200 s; no error outputs |
| `test_docs.py` (E3) | Runs `scripts/check_diagrams.py`; every T-ID in section (c) appears in `docs/07_test_plan.md` |

---

## (g) Documentation (E3): `docs/`

### g.1 Files
| File | Format | Required content |
|---|---|---|
| `README.md` | md | Index; reading order; one-paragraph decision summary |
| `design/ADR-001-citadel-gs.md`, `design/BUILD_SPEC.md` | md | Copies of the two design files (kept in sync by `make docs-check` hash comparison) |
| `01_functional_architecture.md` + `diagrams/functional.mmd` | Mermaid flowchart | Actors: senior LPs, first-loss LPs, borrowers (GPU hosts), curator, Labs treasury, Labs ops (2-of-3), Petahour (TCPI federation, passport registry, licence receiver), custodian, KYC provider, liquidators and desk, USDCx registry. Capabilities: onboard, attest, issue receipts, price, lend, accrue, settle, distribute, liquidate, pay the licence. The money flows and the information flows are drawn separately. |
| `02_technical_architecture.md` + `diagrams/deployment_prod.mmd`, `diagrams/deployment_prod.drawio`, `diagrams/deployment_poc.drawio`, `diagrams/components.mmd` | Mermaid and draw.io | Production: GS (13 nodes, 11 operators, f=4), labs-shadow (4, f=1), labs-sync (7, f=2; mediators 5/3; gated by G3); participants P-L/P-T/P-A with their KMS (AWS KMS, Securosys, GCP KMS); Petahour participant; USDCx admin participant; user participants; PQS; Labs registry API (disclosures) with standby; batcher; monitor; HSM co-signer for labs-treasury. PoC: Tier A components and Tier B ports 7575/7864/8864 with synchronizer-1 and synchronizer-2. Components: Python modules against Daml packages. |
| `03_uml.md` + `diagrams/class_labs.puml`, `diagrams/class_labs.mmd` | PlantUML and Mermaid classDiagram | Every template in section (b) with signatories and observers as stereotypes, key fields, choices with controllers; interfaces (Holding, Allocation, CashRegistry); package boundaries |
| `04_sequences.md` + `diagrams/seq_borrow.mmd`, `seq_liquidation.mmd`, `seq_settle_waterfall.mmd`, `seq_oracle_publish.mmd`, `seq_reassignment.mmd` | Mermaid sequenceDiagram | Borrow: intent, factory checks, batch, `PoolIntent_Fill`, preapproved payout, fee to the treasury book. Liquidation: emergency print, monitor flag, standing bid or intent, priority batch, seizure, bad debt in the same transaction, snapshot. Settle/waterfall: the b.9.4 formulas annotated. Oracle: trades, engine, 2-of-3 signing, `TcpiFeed_Publish` checks 1 to 7, adapter read. Reassignment: unassign, in flight, assign, USDCx on the GS. |
| `05_state_machines.md` + `diagrams/state_loan.mmd`, `state_intent.mmd`, `state_receipt.mmd` | Mermaid stateDiagram-v2 | Loan: Empty -> Collateralised -> Drawn <-> Unhealthy -> Flagged -> PartiallyLiquidated -> (Drawn \| Unhealthy) -> Liquidated \| BadDebtWrittenOff; Drawn -> Repaid -> Released -> Closed; Hardened: Expired -> Unhealthy. Intent: Submitted -> Filled \| Rejected \| Expired \| Cancelled \| Escaped. Receipt: Requested -> Minted -> Transferred -> Pledged -> (Released \| Seized \| Split). |
| `06_implementation_plan.md` + `diagrams/gantt.mmd` | md and Mermaid gantt | g.2 phases, dates, gates, LSU windows, owners, deliverables, exit criteria |
| `07_test_plan.md` | md | Levels (unit, Daml Script, property/fuzz, invariant, trace parity, simulator, live sandbox, notebook, benchmarks B1 to B6); environments; entry and exit criteria; **traceability matrix** (g.3) |
| `08_threat_model.md` | md | Trust boundaries (user to factory; batcher to ledger; federation; attestation; custodian; KMS and participant operators; USDCx registry admin; synchronizer operators; registry API; monitor and liquidators); STRIDE per boundary; each threat mapped to SC-01..25 and tests; residual risks (liquidator demand in a crash, registry admin visibility, operator collusion beyond thresholds) |
| `09_runbook.md` | md | PoC: start, stop, reset, troubleshoot. Production: batcher operations, pause intents, rotate the batcher, oracle key rotation, freeze/unfreeze, escape-lane monitoring, LSU procedure (freeze windows, pre-checks, package vetting, post-checks), incident playbooks (sequencer halt, participant down, ReserveMismatch page, stale oracle, emergency print/crash), KMS and backup procedures |
| `10_evm_to_canton_mapping.md` | md | Contract to template table (TCPIOracle, TCPIPriceAdapter, GPUWarehouseReceipt, GPUReceiptWrapper (removed), MemberRegistry, Morpho market, ComputeCreditVault, FirstLossTranche, LabsTreasury, roles); function-by-function table for every external function with its Canton op and error ids; concept table (msg.sender -> controller, block.timestamp -> batchTime plus ledger-time predicates, revert -> failWithStatus, events -> transaction tree/PQS, approve/transferFrom -> Allocation, ERC-20/4626 -> CIP-56 holdings, immutables -> PoolConfig) |
| `11_install_guide.md` | md | Apple Silicon: Rosetta 2, JDK 21, dpm at `~/.dpm/bin`, Python 3.13 (anaconda); `make env`; Tier A (Python only); Tier B (dpm sandbox, ports); troubleshooting (Drive and `.daml` caches, "bad CPU type", ports in use, never `--dar` with `--multi-sync`) |
| `12_cost_and_performance.md` | md | Traffic model and calibration; ADR 9.3 tables; contention strategy; benchmark plan B1 to B6 with gates; EVM comparison |

### g.2 Implementation plan content (dated from 2026-12-07)
| Phase | Dates | Scope | Exit |
|---|---|---|---|
| P0 PoC | 2026-12-07 to 2027-01-15 | This spec; local only | G0 (section h) on 2027-01-15 |
| P1 DevNet + labs-shadow | 2027-01-18 to 2027-03-12 | DevNet validator (Splice 0.11 reaches MainNet 2027-01-18); labs-shadow 4-node CantonBFT (Apache 3.8 bundle); B1, B2, B3, B4, B5; Daml mutation tooling | B1 and B2 within ±30%; B4 < 15 min |
| P2 TestNet | 2027-03-15 to 2027-06-30 | TestNet with Sepolia USDCx; external audit; legal; ops readiness (KMS, 3 operators, monitoring); B6 | G1 (audit and mutation bar, 2027-04), G2 (legal, 2027-04), G4 (ops, 2027-06) |
| P3 Limited MainNet | H2 2027 | One pool, capped book, allow-listed members, preapproved payouts only | Post-launch review |
| P4 labs-sync | Gated by G3, not before Q3 2027 | Dedicated N=7 synchronizer | G3: USDCx admin hosted natively, plus the volume trigger |

**LSU windows.**
- PV37: freeze 2026-12-11 14:00 UTC, LSU 2026-12-12. Phase 0 is local and unaffected. Re-check DevNet versions after it.
- PV38: freeze 2027-02-05, LSU 2027-02-06. No DevNet deployments from 2027-02-04 to 2027-02-09. B6 is rehearsed against the PV38 change on labs-shadow.

**P0 interface milestones** (the only synchronisation points between engineers):

| Date | Producer | Deliverable |
|---|---|---|
| 2026-12-11 | E2 | `atoms.py`, `crypto/*`, `math_vectors.json`, `tcpi_vectors.json`, `attestation_vectors.json` |
| 2026-12-11 | E3 | Makefile, scripts, empty notebook skeleton with section headers, docs skeleton |
| 2026-12-18 | E1 | DAR v0 (b.1 to b.8 plus governance); `manifest.json` |
| 2026-12-23 | E2 | `reference.pool` complete; traces v1; `World` API stub (d.6 signatures, offline) |
| 2027-01-08 | E1 | DAR v1 (all of section b); all T-* except T-PAR green |
| 2027-01-08 | E2 | Simulator and handlers complete; `World` frozen |
| 2027-01-13 | All | Code freeze; T-PAR green; notebook executed |
| 2027-01-15 | All | G0 review |

Holiday buffer: 2026-12-24 to 2027-01-01.

### g.3 Traceability seed (E3 expands it into the matrix)
| Requirement | Tests |
|---|---|
| R-F01 Membership, KYC, sanctions, freeze | T-KYC-*, T-LEND-08, T-LEND-16, T-RCP-03, T-RCP-04, test_mocks_kyc |
| R-F02 TCPI 2-of-3, monotonic, deviation, emergency | T-ORA-01..06, 09..14, test_mocks_tcpi |
| R-F03 Adapter 84% and 2-day fail-closed staleness | T-ORA-07, T-ORA-08, T-LEND-07, T-TIME-03 |
| R-F04 Receipts bounded by capacity and attestation | T-RCP-07..14, T-ATT-*, test_mocks_attestation |
| R-F05 Direct pledge and release | T-RCP-01, 02, 05, 10, 15, T-LEND-04, 05 |
| R-F06 Lending (LLTV 62.5%, APR 12%, repay) | T-LEND-01..05, T-MATH-07..09 |
| R-F07 Origination 50 bps on growth | T-FEE-01..05 |
| R-F08 Liquidation; bad debt in the same transaction | T-LEND-06, 09..12, T-FLY-10, 11, 19, 20, T-S6 |
| R-F09 Waterfall, hurdle, HWM curator fee | T-FEE-06..17, T-FLY-01..09, 12..13, 18, 21..31, T-INV-* |
| R-F10 First-loss clearing and restart | T-FLY-14..17, T-INV-05, 07 |
| R-F11 Licence 10 bps to Petahour | T-FEE-18..24, T-ESC-04 |
| R-F12 Treasury co-invest and licence-first withdrawals | T-FEE-23..27, T-FLY-35..39 |
| R-F13 Batching, ordering, quotas, escape | T-BATCH-*, T-ESC-*, test_batcher |
| R-F14 Governance 2-of-3 | T-GOV-*, T-FLY-33, T-KYC-05 |
| R-F15 Reserve identity | T-RES-01, T-CASH-* |
| R-F16 Cash leg (preapproval, allocation, locks) | T-CASH-*, T-BATCH-13 |
| R-F17 Hardened mode | T-HARD-*, T-RCP-14 |
| R-F18 Off-chain integration | test_mocks_*, test_world_scenarios, N06..N16 |
| R-N01 Solidity parity | T-PAR-*, T-S6, test_sim_vs_reference, test_mutants |
| R-N02 Per-party privacy | test_sim_privacy, N39, N50 |
| R-N03 BFT and confirmation fault tolerance | test_sim_bft, test_sim_confirmation, N35, N36, B5 |
| R-N04 Throughput and cost | test_sim_traffic, N44..N46, B1..B4 |
| R-N05 Ledger-time determinism | T-TIME-*, T-BATCH-05, test_sim_time |
| R-N06 Reassignment | test_sim_reassign, test_json_api_live, N42, N43 |
| SC-01..SC-25 | the "Test" column of ADR section 8, copied verbatim |

**`scripts/check_diagrams.py` rules** (no network; rendering optional):
1. Every `.mmd` file's first non-comment line starts with one of `flowchart`, `graph`, `sequenceDiagram`, `classDiagram`, `stateDiagram-v2`, `gantt`.
2. Every `.puml` file has balanced `@startuml` and `@enduml`.
3. Every `.drawio` file parses as XML with root `mxfile`, contains at least one `mxGraphModel`, and has at least 10 `mxCell`s.
4. Every diagram file is referenced by a doc. Every referenced file exists. A ```mermaid block embedded in a doc equals its `.mmd` source.
5. Every test id in `07_test_plan.md` exists in `daml/test/**` (`t_<fam>_<nn>_`) or `tests/` (`def test_`).
6. If `mmdc` or `plantuml` is on PATH, render to `build/diagrams/` and fail on render errors. Otherwise print "render skipped".

---

## (h) Acceptance checklist: G0, 2027-01-15

**Build and environment**
- [ ] `make clean all` succeeds from a fresh clone on the reference Mac (Apple Silicon, Rosetta 2, JDK 21, dpm 3.7.5) in under 30 minutes.
- [ ] `make env` reports every required tool. Tier A needs only Python and the four runtime dependencies.
- [ ] `build/dars/manifest.json` lists 5 packages. `labs-core` builds with no warnings other than those documented in `docs/11_install_guide.md`.

**Daml**
- [ ] Every test in section (c) exists with its id-derived name and passes: `build/daml-test-summary.json` shows 0 failures, and `build/daml-junit.xml` is present.
- [ ] Every errorId in the b.4 table is raised by at least one test (checked by grep plus the test summary).
- [ ] Template and choice coverage in `petahour-labs-core` is at least 90% (`--show-coverage`). Every choice of `PoolLedger`, `PoolIntent`, `IntentFactory`, `BatcherDelegation`, `Issuer_ApproveMint`, `TcpiFeed_Publish` and `StandingBid` is exercised.
- [ ] T-PAR: at least 28 traces and at least 1,000 steps replay with field-for-field equality.
- [ ] All pins hold in both Daml and Python: 3,091,200; 1,932.00; 12.00 / 10,108; 12,397,906; 0.20 / 0.50; 2,185 / 646 / 2,569 bps (21.8% / 6.5% / 25.7%); 13.06%; and the full S6 set.

**Python**
- [ ] `make test-py` passes. `pytest -m heavy` passes once and is recorded in `build/heavy.log`. `pytest -m live` passes with the sandbox up.
- [ ] 41 of 41 mutants killed (`test_mutants.py`).
- [ ] The simulator and the reference are identical on every trace (`test_sim_vs_reference.py`).
- [ ] The traffic model reproduces US$30,940 and US$219,625, and the calibration anchors are within ±10%.

**Notebook**
- [ ] Restart and Run All succeeds in Tier A with no network beyond 127.0.0.1, in under 10 minutes, with at least 60 checks all ok.
- [ ] With `make sandbox-up`, the Tier B cells (N43, N49, N50) run and pass; live and reference fields are equal.
- [ ] Committed with outputs. No cell depends on hidden state (verified by `test_notebook.py`).

**Documentation**
- [ ] Every file in g.1 is present. `make docs-check` passes, including the traceability completeness check.
- [ ] The threat model maps every SC-xx to at least one threat and one test.
- [ ] The implementation plan shows the PV37 and PV38 freeze and LSU windows, and gates G0 to G4 with owners.

**Hygiene and security**
- [ ] No real keys, tokens or personal data anywhere. The demo keys come from the public seeds in c.3 and are labelled "demo only". The mock API key is labelled.
- [ ] No absolute user paths in code; `ROOT` is derived from the file location. The Drive path appears only in documentation.
- [ ] The KYC mock never writes names to the ledger; only caseRef, country, class and flags (spot check in `test_mocks_kyc.py`).
- [ ] ADR open decisions are listed unchanged in `docs/README.md` with owner "project owner".

**Handover**
- [ ] `README.md` quick start is verified by someone other than its author: Tier A in 3 commands.
- [ ] Known limitations are stated in N52 and `docs/07_test_plan.md`: the simulator is a model of Canton, not Canton; no static time over JSON; `paidTrafficCost` is 0 on the sandbox; S6 is at cent precision only.
