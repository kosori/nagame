"""Manual scale gate (#9/#16): synthetic corpus + p95 measurement.

Skipped unless RUN_SEARCH_SCALE=1 (never in the default CI path). Set
SEARCH_SCALE_COUNT (default 50000) and SEARCH_SCALE_REPS (default 5).
On the VPS this is the ticket-#16 evidence run; the SLO asserted here is
the spec gate: facets/pagination p95 < 300ms at the generated scale.

Steady-state semantics (#21): `measure()` runs 2 untimed warmup reps per
query kind before the timed reps, so the asserted p95 is steady-state.
Cold first-run values are not hidden — they are recorded per query as
`warmup_ms` in the result (printed below), just excluded from the p95.
"""

import os

import pytest
from sqlalchemy import Engine

from nagame.search_bench import _time_runs, generate_synthetic, measure

pytestmark = pytest.mark.slow


def test_time_runs_warmup_reps_recorded_but_excluded_from_aggregates() -> None:
    """Warmup reps run first per query kind; recorded, not in steady-state runs."""
    calls = 0

    def fn() -> None:
        """Count invocations."""
        nonlocal calls
        calls += 1

    result = _time_runs(fn, reps=3, warmup=2)
    assert calls == 5
    assert len(result["runs_ms"]) == 3
    assert len(result["warmup_ms"]) == 2
    assert result["warmup_ms"] and all(v >= 0 for v in result["warmup_ms"])

    zero = _time_runs(fn, reps=1, warmup=0)
    assert zero["warmup_ms"] == []
    assert len(zero["runs_ms"]) == 1


@pytest.fixture()
def scale_enabled() -> None:
    """Skip the scale gate unless explicitly armed."""
    if os.environ.get("RUN_SEARCH_SCALE") != "1":
        pytest.skip("RUN_SEARCH_SCALE=1 required for the manual scale gate")


def test_search_scale_p95(migrated_engine: Engine, scale_enabled: None) -> None:
    _ = scale_enabled
    count = int(os.environ.get("SEARCH_SCALE_COUNT", "50000"))
    reps = int(os.environ.get("SEARCH_SCALE_REPS", "5"))
    stats = generate_synthetic(migrated_engine, count)
    results = measure(migrated_engine, stats, reps=reps)
    print(f"\nscale results: {results}")
    for name, timing in results["queries"].items():
        assert timing["p95_ms"] < 300, f"{name} p95 {timing['p95_ms']}ms exceeds 300ms SLO"
