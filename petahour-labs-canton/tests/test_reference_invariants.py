"""The six vault invariants of the Solidity ``VaultInvariant`` suite, on the Python reference.

``reference.invariants.VaultHandler`` is a line-by-line port of the Foundry handler (12 fuzzed
actions with the same ``bound`` ranges); ``check_invariants`` evaluates, after every action:

1. theTranchesAddUpToThePool          senior + firstLoss == pool (exact)
2. settlingMovesNoOnesMoney           a settle (on a copy) moves no value (+-3 atoms)
3. seniorsAreProtectedWhileFirstLossLasts   no senior price drop while first-loss > 0
4. seniorsStopAtTheirHurdle           senior price <= hurdle while first-loss > 0
5. aWipedOutTrancheCanAlwaysRestart   clear + deposit 1,000 keeps its value
6. everyoneCanGetOut                  repay all, settle, every holder redeems to zero

Runs are seeded (``config.SEED``-derived), so a failure is reproducible. Coverage counters
prove the random sequences actually reached losses, senior losses, excess payments and exits;
an invariant suite that never crashes the price would pass vacuously.
"""

from __future__ import annotations

import warnings
from collections import Counter

import pytest

from petahour_canton.config import SEED
from petahour_canton.errors import LabsError
from petahour_canton.reference import invariants as I

RUNS, ACTIONS = 64, 64


def _campaign(seeds, actions=ACTIONS, oracle="settable", check_every=1):
    """Run seeded handlers. Returns counters, calls, genuine failures and the seeds that hit the
    Numeric-0 kernel bound (``I.KERNEL_BOUND``, reported separately: see the finding below)."""
    counters, calls, failures, bound = Counter(), Counter(), [], set()
    for seed in seeds:
        h, fails = I.run(seed, actions, oracle=oracle, check_every=check_every)
        counters += h.counters
        calls += h.calls
        final = [(actions, name) for name in I.check_invariants(h)]   # once more at the very end
        for call, name in list(fails) + final:
            if name == I.KERNEL_BOUND:
                bound.add(seed)
            else:
                failures.append((seed, call, name))
    if bound:
        warnings.warn(f"kernel bound (wide-path divisor >= 10^29) reached by seeds {sorted(bound)}")
    return counters, calls, failures, bound


def test_invariants_standard():
    """T-INV-01..06: 64 seeded runs x 64 actions, every invariant checked after every action."""
    counters, calls, failures, bound = _campaign(range(SEED, SEED + RUNS))
    assert failures == [], failures[:10]
    assert len(bound) <= 2, bound            # the known kernel-bound edge (see test below) stays rare
    assert sum(calls.values()) == RUNS * ACTIONS
    assert set(calls) == set(I.ACTIONS), "every handler action was exercised"
    # coverage: the sequences reach the interesting states, so the invariants are not vacuous
    for name, at_least in (("losses", 20), ("seniorLosses", 5), ("excessPaid", 5), ("seniorExits", 20),
                           ("firstLossExits", 20)):
        assert counters[name] >= at_least, (name, dict(counters))
    assert counters["seniorPriceDrops"] == 0


def test_invariants_with_the_tcpi_feed():
    """Same handler driven through real ``TcpiFeed`` emergency prints (the trace mode)."""
    counters, calls, failures, _ = _campaign(range(8), oracle="feed")
    assert failures == []
    assert counters["losses"] >= 1


def test_check_invariants_detects_a_broken_pool():
    """The checker is not a no-op: corrupt the handler and the matching invariants fire."""
    h, _ = I.run(SEED, 16, check_every=0)
    assert I.check_invariants(h) == []
    h.r.state.vault.seniorSupply += 10**12                 # senior shares that nobody holds
    h.counters["seniorPriceDrops"] += 1                    # as if a loss had reached seniors early
    failed = I.check_invariants(h)
    assert "everyoneCanGetOut" in failed and "seniorsAreProtectedWhileFirstLossLasts" in failed


def test_repeated_wipeouts():
    """T-INV-07: wipe-out / clear cycles never block new capital (flGeneration counts them)."""
    h = I.repeated_wipeouts(3)
    assert h.r.state.vault.flGeneration == 3 and h.r.state.vault.flSupply == 0
    assert h.restart()                                      # and a fourth tranche still starts at par


def test_repeated_wipeouts_kernel_bound():
    """Finding: Solidity runs 15 cycles. Each total wipe-out divides the market share price by
    roughly 20, so market supply shares grow geometrically; at the 14th cycle a mulDiv needs
    the wide path with a divisor >= 10^29 and the Numeric-0 kernel fails *closed* (MathDomain,
    whole batch rejected, no state change). 13 cycles pass; BUILD_SPEC T-INV-07 pins 3."""
    h = I.repeated_wipeouts(13)
    assert h.r.state.vault.flGeneration == 13
    with pytest.raises(LabsError) as e:
        I.repeated_wipeouts(15)
    assert e.value.error_id == "labs/MathDomain" and e.value.meta.get("path") == "wide"


@pytest.mark.xfail(strict=True, raises=AssertionError,
                   reason="FINDING (open): first-loss share inflation exceeds the Numeric-0 wide-path bound")
def test_everyone_can_get_out_after_first_loss_share_inflation():
    """Seed 20261263: a near-total first-loss wipe that is not cleared (the claim stays a few
    atoms above zero) lets later deposits mint ~10^32 tranche shares. ``fl_to_assets`` then
    divides by ``flSupply + 10^6 >= 10^29`` on the wide path and the redeem fails closed with
    MathDomain: about 487 USD of first-loss capital cannot leave. Solidity (uint256) lets it
    out. Fix needs a kernel change shared with Daml ``Labs.Math`` (a multi-limb divisor, i.e.
    Knuth algorithm D on base-10^9 limbs, lifting c < 10^29), so this test is strict-xfail
    until both kernels change together."""
    h, _ = I.run(20261263, ACTIONS, check_every=0)
    assert h.r.state.vault.flSupply >= 10**29
    assert I.check_invariants(h) == []


@pytest.mark.heavy
def test_invariants_heavy():
    """200,000 actions (3,125 runs x 64), invariants checked every 4th action."""
    counters, calls, failures, _ = _campaign(range(SEED + 1_000, SEED + 1_000 + 3_125), check_every=4)
    assert failures == []
    assert sum(calls.values()) == 200_000
