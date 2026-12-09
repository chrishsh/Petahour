# 11 Install guide (Apple Silicon Mac)

| Field | Value |
|---|---|
| Contract | `design/BUILD_SPEC.md` sections a.1 (Makefile), a.2 (sandbox) and g.1 (this file) |
| Written | 2026-12-08, from what was observed on the reference Mac on 2026-12-07 and 2026-12-08 |
| Reference machine | Apple Silicon Mac, SDK 3.7.5, JDK 25.0.3, Python 3.13.15 (Anaconda), Rosetta 2 installed |
| Related | `09_runbook.md` (operating the sandbox), `07_test_plan.md` (what each command proves), the project `README.md` (quick start) |

There are two ways to run the PoC. You can stop after Tier A and still see everything except the live sandbox.

| Tier | What you need | What you get | Time to first result |
|---|---|---|---|
| **A: Python only** | Python 3.10 or newer (3.13 is the reference) with a few libraries | The exact Python reference of the pool, the Canton simulator (BFT, confirmation, privacy, reassignment, traffic), the mocks (KYC, attestation, TCPI engine, USDCx), the tests and the notebook | Minutes |
| **B: Daml and the live sandbox** | Tier A, plus Rosetta 2, a JDK, and `dpm` (the Daml SDK manager) at SDK 3.7.5 | The Daml packages built and tested, and a real local Canton 3.7.5 network with three participants and two synchronizers | About 15 minutes the first time |

Everything runs offline after installation. No Docker is used. Nothing listens beyond `127.0.0.1`.

---

## 1. What is on the Mac and where

| Item | Reference value | Notes |
|---|---|---|
| Project | The folder that holds `Makefile` (any location) | May be inside Google Drive. **Daml is never built there** (section 8). |
| `dpm` | `~/.dpm/bin/dpm` | Add `~/.dpm/bin` to `PATH` |
| Daml SDK | 3.7.5 | The network pins are 3.7.1 (TestNet and MainNet) and 3.7.3 (DevNet); SDK 3.7.5 was the latest installer on 2026-12-07 |
| `damlc` (the Daml compiler) | 3.7.4, an **x86_64** binary | Runs on Apple Silicon through Rosetta 2 |
| Java | JDK 21 is recommended; JDK 25 works with harmless warnings | `dpm sandbox` and `dpm script` need a JVM |
| Python | 3.13 (Anaconda at `/opt/anaconda3/bin/python3`) | `make` accepts 3.10 or newer and uses the Anaconda Python if that path exists, otherwise `python3` on `PATH`. Override with `make PY=/path/to/python3 ...` |
| Local build directory | `~/.cache/petahour-labs-canton/daml` | Outside Drive. Set `LOCAL_BUILD=...` to change it |
| Build outputs | `build/` in the project | DARs in `build/dars/`, reports, the executed notebook |

---

## 2. Step 1: Rosetta 2

`damlc` 3.7.4 is built for Intel Macs. On Apple Silicon it runs through Rosetta 2.

Check:
```
arch -x86_64 /usr/bin/true && echo "Rosetta is installed"
```
If that prints an error, install it once:
```
softwareupdate --install-rosetta --agree-to-license
```
Without Rosetta the build fails with `Bad CPU type in executable` (section 7).

## 3. Step 2: Java

Install a JDK with your preferred method. **JDK 21 is the recommended version.** JDK 25 works on the reference Mac but prints warnings when the sandbox starts; they are harmless. Check:
```
java -version
```
`make env` reports the version it finds.

## 4. Step 3: `dpm` and the SDK

`dpm` is the Digital Asset package manager. It installs the SDK components and runs `dpm build`, `dpm test`, `dpm script` and `dpm sandbox`. Install it from the official Digital Asset instructions (check the current documentation for the install command), so that the binary is at `~/.dpm/bin/dpm`. Then:

```
export PATH="$HOME/.dpm/bin:$PATH"     # add this line to ~/.zshrc as well
dpm version                            # the project is tested with SDK 3.7.5
```

The `Makefile` finds `dpm` at `~/.dpm/bin/dpm` by itself, so the `PATH` line is only for running `dpm` by hand.

## 5. Step 4: Python and libraries

Use Python 3.13 (3.10 or newer works). Install the libraries once:
```
python3 -m pip install -r requirements.txt
python3 -m pip install nbformat nbclient nbconvert ipykernel     # only for the notebook
```
`requirements.txt` lists `requests`, `cryptography`, `pandas`, `matplotlib`, `pytest`, and the optional `pycryptodome` (fast Keccak-256). Without `pycryptodome` the package uses its pure-Python Keccak, which is slower but gives identical results and is tested. `ecdsa` is not needed: secp256k1 signatures use `cryptography` (`ec.SECP256K1`). Anaconda already includes most of these.

## 6. Step 5: `make env`

From the project folder (quote the path if it contains spaces):
```
make env
```
It prints a table in four groups and fails only if a Tier A need is missing:

| Group | Items | Missing item means |
|---|---|---|
| Tier A (required) | `python3`, `requests`, `cryptography`, `pandas`, `matplotlib`, secp256k1 signing | Tier A cannot run: install the library |
| Optional | `pycryptodome` keccak | The pure-Python Keccak is used |
| Dev and notebook | `pytest`, `nbformat`, `nbclient`, `nbconvert`, `ipykernel` | `make test-py` or `make notebook` needs it |
| Tier B and Daml build | `dpm`, `java`, Rosetta 2, the local build directory, a sandbox on port 7575 | Tier B cannot run until fixed |

Observed on the reference Mac on 2026-12-07: Python 3.13.15, requests 2.34.2, cryptography 50.0.0, pandas 3.0.6, matplotlib 3.11.2, `dpm` 3.7.5, Java 25.0.3, Rosetta 2 present, and a sandbox already answering on port 7575. `mmdc` (Mermaid CLI) and `plantuml` were absent, so `make docs-check` prints "render skipped" for them; this is expected.

---

## 7. Tier A: Python only

```
make env
make test-py        # offline tests: exact reference, simulator, mocks
make notebook       # the PoC notebook, top to bottom, in Tier A
```
- `make test-py` runs `python3 -m pytest -q tests`. Heavy and slow tests are excluded by default (`addopts = -m "not heavy and not slow"`). For the long invariant run: `python3 -m pytest -m heavy tests`. Tests that need the sandbox skip themselves when `/livez` does not answer.
- `make notebook` executes `notebooks/petahour_labs_canton_poc.ipynb` into `build/petahour_labs_canton_poc.executed.ipynb`. Tier B cells skip themselves in Tier A. It should take under 10 minutes.
- Output lands in the terminal and in `build/`. Nothing is written outside the project except the Python caches.

## 8. Tier B: Daml build and the live sandbox

```
make build            # copies daml/ outside Drive, runs dpm build --all, copies 5 DARs to build/dars/
make vectors traces build
make test-daml        # dpm test (JUnit, coverage) and dpm script --all
make sandbox-up       # starts or reuses dpm sandbox --multi-sync
make sandbox-status   # versions and connected synchronizers
python3 -m pytest -m live tests
make notebook         # now also runs the Tier B cells
make sandbox-down     # stops only a sandbox that this project started
```

**Why Daml is built outside Drive.** Google Drive's file provider rewrites and locks files while Daml writes its `.daml/` cache, which produces random compile or "file changed" failures. `make build` therefore copies `daml/` to `~/.cache/petahour-labs-canton/daml` with `rsync -a --delete --exclude .daml`, builds there, and copies the DARs back. **Edit Daml only under the project's `daml/` folder.** The copy in the cache is overwritten by every build.

**The sandbox.** `dpm sandbox --multi-sync` starts three participants and two synchronizers in one process (30 to 60 s). Ports (observed 2026-12-07):

| Participant | JSON API | Ledger gRPC | Admin | Synchronizers |
|---|---|---|---|---|
| `sandbox` | 7575 | 6865 | 6866 | synchronizer-1, synchronizer-2 |
| `pebblebox` | 7864 | 7865 | 7866 | synchronizer-1, synchronizer-2 |
| `sidebox` | 8864 | 8865 | 8866 | synchronizer-2 only |

**Never pass `--dar` together with `--multi-sync`.** The start fails or the upload fails with `PACKAGE_SERVICE_CANNOT_AUTODETECT_SYNCHRONIZER`. DARs are uploaded afterwards, once per synchronizer and participant, with `POST /v2/dars?vetAllPackages=true&synchronizerId=<id>`. The Python client does this for you.

**Expected durations on the reference Mac (observed):** a clean `dpm build --all` of the five packages took 69 s on 2026-12-08 (62 s of CPU). `make test-daml` and the notebook take longer; the plan's target for `make clean all` is under 30 minutes.

More operating detail, and what to do when a command fails, is in `09_runbook.md` sections 2 to 4.

---

## 9. Expected build warnings

A clean `dpm build --all` of the five packages on 2026-12-08 (SDK 3.7.5, damlc 3.7.4) printed **three warnings and no errors**. These are expected and are the only ones that `07_test_plan.md` allows:

| Package | Warning | Why it is expected |
|---|---|---|
| `petahour-labs-iface` (`Labs/Iface/Holding.daml`) | `Defined but not used: data constructor 'Holding'` | The interface module defines a constructor that only other packages use |
| `petahour-labs-iface` (`Labs/Iface/Transfer.daml`) | `Defined but not used: data constructor 'AnyPreapproval'` | Same reason |
| `petahour-labs-test` | `template-interface-depends-on-daml-script`: the package defines templates and depends on `daml-script`, so uploading it to a ledger also uploads daml-script | The test package holds test-only templates (such as `Test.Setup.CoreMember`) and scripts together. It is **never uploaded to a production ledger**; production uses the other four DARs. |

Any other warning is a defect to look at, and any error stops the build. If the warnings change, update this table in the same commit.

---

## 10. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| `Bad CPU type in executable` | Rosetta 2 is missing and `damlc` is x86_64 | `softwareupdate --install-rosetta --agree-to-license`, then `make env` |
| Random "file changed" or cache errors during a Daml build | Building inside Google Drive | Use `make build` (it builds in `~/.cache/petahour-labs-canton/daml`). If the cache is corrupt, remove the `.daml` folders inside that directory, then `make build` |
| `Address already in use` or `make sandbox-up` times out | Another sandbox or program holds 7575, 7864 or 8864 | `lsof -nP -iTCP:7575 -sTCP:LISTEN`. If it is a sandbox, reuse it (`make sandbox-up` does this). Otherwise stop the program, or start on another JSON port with `SANDBOX_JSON_PORT=7599 make sandbox-up` |
| `PACKAGE_SERVICE_CANNOT_AUTODETECT_SYNCHRONIZER` | `--dar` used with `--multi-sync` | Never use `--dar` with `--multi-sync`; upload per synchronizer |
| `PACKAGE_NAMES_NOT_FOUND` | DAR not uploaded to that participant and synchronizer | Upload it, then retry |
| `INVALID_FIELD` on an event filter | A package id was used | Use `#package-name:Module:Entity` |
| Java warnings at start | JDK 25 | Harmless. Install JDK 21 to remove them |
| `make env` reports `java` WARN | Java older than 17 | Install JDK 21 |
| `ModuleNotFoundError` for a library | Missing Python dependency | `python3 -m pip install -r requirements.txt`; for the notebook also `nbformat nbclient nbconvert ipykernel` |
| `python3` is the wrong Python | `make` picked a different interpreter | `make PY=/opt/anaconda3/bin/python3 env` (or the path of your Python) |
| The notebook stops at a Tier B cell | The sandbox is not up, or the tier was forced | Run `make sandbox-up`, or ignore: Tier B cells skip themselves in Tier A |
| A matplotlib window or backend error | No display in a headless run | `make notebook` sets `MPLBACKEND=Agg`; set it yourself for scripts |
| `make clean` refuses to run | `LOCAL_BUILD` points somewhere unsafe (empty, `/`, `$HOME` or inside the project) | Keep `LOCAL_BUILD` outside the project and not equal to `$HOME`. (A project-started sandbox does not block it: `make clean` keeps that sandbox's state, `build/sandbox/` and `LOCAL_BUILD/test/{log,canton-ports.json}`, and removes everything else; run `make sandbox-down` first for a fully empty `LOCAL_BUILD`.) |
| The project path has spaces or an `@` | Common in Google Drive paths | Quote the path in every shell command; the Makefile and scripts are written for this |
| `make docs-check` fails on test ids | The plan lists a test that is not yet in code | See `07_test_plan.md` section 6 |

If the sandbox is already running (someone started it, or you started it yesterday), **leave it running**. It carries leftover test parties and contracts, so always use unique party hints.

---

## 11. Uninstall and clean-up

| What | How |
|---|---|
| Stop the sandbox | `make sandbox-down` (only if the project started it) |
| Remove build outputs and the local build copy | `make clean` |
| Remove `dpm` and the SDK | Delete `~/.dpm` |
| Python libraries | Remove them with `pip uninstall`, or delete the Anaconda environment |
