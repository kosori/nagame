"""CLI bench for the search scale gate (#16): generate + measure, print JSON.

Usage (from apps/api):
  uv run python bench/search_bench.py --count 50000 --reps 5

Refuses to run against a database whose name lacks test/bench unless
--force is given (generation truncates the projection tables).
"""

import argparse
import json
import os
import sys
from urllib.parse import urlparse

from sqlalchemy import create_engine

from nagame.search_bench import generate_synthetic, measure


def main() -> int:
    """Generate the synthetic corpus and print p95 timings as JSON."""
    parser = argparse.ArgumentParser(description="nagame search scale bench")
    parser.add_argument("--count", type=int, default=50000)
    parser.add_argument("--seed", type=int, default=9)
    parser.add_argument("--reps", type=int, default=5)
    parser.add_argument("--warmup", type=int, default=2)
    parser.add_argument(
        "--database-url",
        default=os.environ.get("DATABASE_URL") or os.environ.get("TEST_DATABASE_URL") or "",
    )
    parser.add_argument("--force", action="store_true", help="run on a non-test database")
    args = parser.parse_args()
    if not args.database_url:
        parser.error("--database-url (or DATABASE_URL/TEST_DATABASE_URL) is required")
    db_name = urlparse(args.database_url).path.lstrip("/")
    if not args.force and "test" not in db_name and "bench" not in db_name:
        parser.error(
            f"refusing to truncate database {db_name!r}: name must contain test/bench (or --force)"
        )
    engine = create_engine(args.database_url)
    try:
        stats = generate_synthetic(engine, args.count, seed=args.seed)
        results = measure(engine, stats, reps=args.reps, warmup=args.warmup)
    finally:
        engine.dispose()
    print(
        json.dumps(
            {"generated": {k: v for k, v in stats.items() if k != "roots"}, **results}, indent=2
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
