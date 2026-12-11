# AGENT 2 — PHASE 2.3: FRESHNESS TIMESTAMP CORRECTION REPORT

**Repository:** `C:\Users\RDGCC\website-intelligence-agent`  
**Date:** 2026-12-10  
**Status:** Completed and verified (`814 passed, 0 failed, 0 skipped`)

---

## 1. Executive Summary

Phase 2.3 resolved all three confirmed freshness defects identified in Phase 2.2 without modifying Agent 1 (`exhibitor_scraper`), running database migrations, or mutating production records:

1. **Removed `company_profiles.created_at` substitution:** `DashboardService.get_company_profile()` no longer passes `profile.get("created_at")` as `last_crawled_at`. It now derives `last_ok_crawl_ts` strictly from successful HTTP page fetches (`200 <= http_status < 400`) in `website_intel.crawled_pages` scoped to that `exhibitor_id`, or `None` when no valid crawl timestamp exists.
2. **Dynamic freshness re-evaluation on API read:** When `business_overview.data_quality` was already persisted, `DashboardService.get_company_profile()` now dynamically calls `DataQualityAssessor.apply_freshness(dq, last_crawled_at=last_ok_crawl_ts)` on read without mutating historical snapshots or converting `MISSING`, `UNAVAILABLE`, `NOT_ATTEMPTED`, `NOT_APPLICABLE`, or `CARRIED_FORWARD` states into `STALE`.
3. **Defensive `AGENT2_FRESHNESS_TTL_DAYS` configuration validation:** `get_freshness_ttl_days(override=None)` defaults to `90` days, accepts positive integers, and logs a warning while falling back to `90` for `0`, negative values, empty strings, or non-integer values instead of raising an unhandled `ValueError`.

---

## 2. Implemented Changes

### 2.1 `app/intelligence/quality/assessor.py`
- Added `DEFAULT_FRESHNESS_TTL_DAYS = 90`.
- Added `get_freshness_ttl_days(override: Optional[int] = None) -> int` with defensive validation for `AGENT2_FRESHNESS_TTL_DAYS`.
- Extracted `DataQualityAssessor.apply_freshness(dq, *, last_crawled_at=..., freshness_ttl_days=...)` so both `DataQualityAssessor.assess()` (write/enrichment time) and `DashboardService.get_company_profile()` (API read time) share identical freshness evaluation logic.

### 2.2 `app/api/service.py`
- In `DashboardService.get_company_profile()`, added an exhibitor-scoped correlated subquery for `last_ok_crawl` inside the `company_profiles` SELECT queries:
  - Filters `pg.http_status >= 200 AND pg.http_status < 400`.
  - Joins `website_intel.company_profiles cp2 ON cp2.id = pg.profile_id` and scopes `cp2.exhibitor_id = p.exhibitor_id` (zero extra `cur.execute()` / `cur.fetchone()` round-trips, preserving existing mock compatibility).
- Computes `last_ok_crawl_ts` from `profile.get("crawled_pages")` (filtering `200 <= http_status < 400`), falling back to `profile.get("last_ok_crawl")` when needed, and never falling back to `created_at` or `datetime.now()`.
- Re-evaluates freshness on persisted `data_quality` snapshots via `DataQualityAssessor.apply_freshness(dq, last_crawled_at=last_ok_crawl_ts)`.

### 2.3 `app/intelligence/orchestrator.py`
- Updated `_build_finalization_request()` to derive `last_crawled_at` from `telemetry_pages` with `200 <= http_status < 400` and pass it into `DataQualityAssessor.assess()`.

---

## 3. Regression Testing

### 3.1 New Synthetic Tests (`tests/test_phase2_3_freshness_correction.py`)
Added 8 test functions covering all 12 synthetic scenarios:
- `test_1_created_180d_ago_crawled_yesterday_is_fresh`
- `test_2_created_yesterday_crawled_180d_ago_is_stale`
- `test_3_no_crawl_timestamp_does_not_fabricate_stale`
- `test_4_and_5_exact_90d_boundary_vs_91d`
- `test_6_failed_crawl_after_successful_crawl_10d_ago`
- `test_7_and_8_persisted_dq_snapshot_recalculated_preserves_missing_and_carried_forward`
- `test_9_and_10_env_config_validation`
- `test_11_and_12_multiple_pages_latest_selected_and_exhibitor_scoped`

### 3.2 Verification Results (After Final Edit)
- **Focused verification** (`tests/test_phase2_3_freshness_correction.py`, `tests/test_contact_deduplication.py`, `tests/test_phase11_2_intelligence_improvements.py`, `tests/test_phase8_persistence_completion.py`):
  - **43 passed, 0 failed** in `0.61s`
- **Full regression suite** (`pytest tests -q`):
  - **814 passed, 0 failed, 0 skipped, 1 warning** in `143.50s` (`0:02:23`)

---

## 4. Safety & Constraint Compliance

- **Agent 1 (`exhibitor_scraper`):** Untouched; strictly read-only.
- **Database schema & migrations:** No migrations executed; no tables or columns modified.
- **Production data:** No production records modified; no bulk crawls or re-enrichment jobs triggered.
- **Security & deployment controls:** Existing SSRF, DNS pinning, redirect validation, robots compliance, and loopback-only (`127.0.0.1`) controls preserved.
