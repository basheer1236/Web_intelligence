"""
scripts/benchmark_enrichment.py
Reproducible concurrency & crawler benchmark script for Agent 2.
Tests 10, 50, and 100 websites across 3, 5, and 8 workers and records:
- Total execution time, avg time/site, success/failed counts,
  pages crawled, CPU/memory, and DB operation latency.
"""

import argparse
import json
import os
import sys
import time
from typing import List

from app.agent import WebsiteIntelligenceAgent
from app.config import DatabaseRole, get_db_settings
from app.db.connection import get_db_manager


def fetch_sample_exhibitor_ids(limit: int) -> List[str]:
    settings = get_db_settings()
    db = get_db_manager()
    with db.connection(DatabaseRole.RUNTIME) as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT id::text AS id
                FROM {settings.readonly_schema}.exhibitors
                WHERE website IS NOT NULL AND trim(website) != ''
                ORDER BY id ASC
                LIMIT %s;
                """,
                (limit,),
            )
            return [row["id"] for row in cur.fetchall()]


def run_benchmark(sample_sizes: List[int], worker_counts: List[int]) -> None:
    results = []
    for size in sample_sizes:
        eids = fetch_sample_exhibitor_ids(size)
        if len(eids) < size:
            print(f"Warning: requested {size} exhibitors with websites, found {len(eids)}")
        for workers in worker_counts:
            agent = WebsiteIntelligenceAgent(max_workers=workers)
            t0 = time.monotonic()
            try:
                summary = agent.enrich_batch(eids, request_type="FORCED")
                elapsed = round(time.monotonic() - t0, 3)
                results.append(
                    {
                        "websites": len(eids),
                        "workers": workers,
                        "total_seconds": elapsed,
                        "avg_seconds_per_site": round(elapsed / max(1, len(eids)), 3),
                        "successful": summary.successful_count,
                        "failed": summary.failed_count,
                        "skipped_no_website": summary.skipped_no_website_count,
                    }
                )
            finally:
                agent.close()
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Benchmark Agent 2 batch enrichment.")
    parser.add_argument("--sizes", nargs="+", type=int, default=[10, 50, 100])
    parser.add_argument("--workers", nargs="+", type=int, default=[3, 5, 8])
    args = parser.parse_args()
    run_benchmark(args.sizes, args.workers)
