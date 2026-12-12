"""Manual scale gate (#9/#16): synthetic corpus + p95 measurement.

Skipped unless RUN_SEARCH_SCALE=1 (never in the default CI path). Set
SEARCH_SCALE_COUNT (default 50000) and SEARCH_SCALE_REPS (default 5).
On the VPS this is the ticket-#16 evidence run; the SLO asserted here is
the spec gate: facets/pagination p95 < 300ms at the generated scale.
"""

import os

import pytest
from sqlalchemy import Engine

from nagame.search_bench import generate_synthetic, measure

pytestmark = pytest.mark.slow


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
