# AGENT 2 — PHASE 2.2: FRESHNESS TIMESTAMP SEMANTICS VERIFICATION

**Repository:** `C:\Users\RDGCC\website-intelligence-agent`  
**Verification Mode:** STRICT READ-ONLY (zero code edits, zero DB writes, zero migrations)  
**Final Status:** **PARTIAL**

---

## 1. Timestamp Data-Flow & Callers of `DataQualityAssessor.assess()`

Only **two** callers invoke `DataQualityAssessor.assess()` across `app/`:

1. **`app/intelligence/orchestrator.py:684-697` (`_build_finalization_request`):**
   - Calls `DataQualityAssessor.assess(...)` **without** passing `last_crawled_at`.
   - Therefore, at write time `last_crawled_at=None` and `is_stale=False`. The resulting `data_quality` dict is persisted statically inside `company_profiles.business_overview->'data_quality'`.
2. **`app/api/service.py:829-845` (`DashboardService.get_exhibitor_profile`):**
   - On read, if `business_overview.data_quality` already exists (`dq is not None`), `service.py:829` returns the static write-time snapshot without re-evaluating staleness against current wall-clock time.
   - Only when `dq is None` (legacy profiles) does `service.py:831-845` invoke `DataQualityAssessor.assess(...)`, and **it passes `last_crawled_at=profile.get("created_at")` (`service.py:844`)** — even though `service.py:800-805` already queried `crawled_pages.crawled_at` for `profile["job_id"]`!

```text
crawled_pages.crawled_at (actual crawl)  ──(ignored at service.py:844)
company_profiles.created_at (row insert) ──> service.py:844 (last_crawled_at) ──> assessor.py:177-197
orchestrator.py:684 (last_crawled_at=None) ──> static JSONB snapshot (never re-evaluated on read)
```

---

## 2. Actual Database Timestamp Semantics (`website_intel`)

Inspected via read-only `information_schema.columns`:
- `company_profiles`: `created_at` (`timestamp with time zone`) — **profile row insertion time**, NOT necessarily when the website was crawled (e.g., if data was carried forward or backfilled).
- `crawled_pages`: `crawled_at` (`timestamp with time zone`) — **actual page fetch timestamp** for `job_id`.
- `enrichment_jobs`: `created_at`, `crawl_started_at`, `finished_at`, `lease_expires_at`, `last_heartbeat_at` (`timestamp with time zone`).

---

## 3. Synthetic Freshness Behavior Results (Task 3)

| Scenario | Timestamp Passed | Observed `description` State | Finding |
|---|---|---|---|
| 1. Created 180d ago, crawled yesterday | True crawl ts (`-1d`) vs `created_at` (`-180d`) | `VERIFIED` (true ts) vs **`STALE`** (with `service.py:844` substitution) | **Incorrect substitution confirmed** |
| 2. Created yesterday, crawled 180d ago | True crawl ts (`-180d`) | `STALE` (`STALE_INFORMATION`) | Correct when true crawl ts is passed |
| 3. No last crawl timestamp | `None` | `VERIFIED` (no fabricated ts) | Correct |
| 4. Exactly 90 days old | `now - timedelta(days=90)` | `VERIFIED` (`>` strict boundary) | Correct |
| 5. 91 days old | `now - timedelta(days=91)` | `STALE` (`STALE_INFORMATION`) | Correct |
| 6. Failed crawl after recent crawl (10d) | `-10d` + `TIMEOUT` issue | `VERIFIED` + `TIMEOUT` in `manual_review_reasons` | Correct |

---

## 4. `AGENT2_FRESHNESS_TTL_DAYS` Configuration Behavior (Task 4)

- **Default (unset):** `90` days (`89d` -> `VERIFIED`).
- **Valid override (`"30"`):** `31d` -> `STALE`.
- **Zero (`"0"`):** `5s` ago -> `STALE` (`> 0 days`).
- **Negative (`"-5"`):** `200d` ago -> `VERIFIED` (`ttl_days >= 0` disables staleness check).
- **Invalid (`"not-an-int"`):** **Raises unhandled `ValueError`** (`int(os.getenv("AGENT2_FRESHNESS_TTL_DAYS", "90"))` at `assessor.py:177`). Intended handling should fall back to default `90` (with a warning log) or validate at config startup.

---

## 5. Verdict & Proposed Correction (Not Implemented)

- **Is `created_at` incorrectly substituted for `last_crawled_at`?** **YES** — `app/api/service.py:844` passes `profile.get("created_at")` instead of the latest `crawled_pages.crawled_at` (already fetched at `service.py:800-805`). Additionally, `service.py:829` does not re-evaluate `STALE` on read when `bo["data_quality"]` is already stored.
- **Proposed Corrections (for separate approval):**
  1. In `app/api/service.py`: Derive `effective_last_crawled_at` from `max(p["crawled_at"] for p in profile["crawled_pages"])` (falling back to `None`, NOT `profile["created_at"]`, if no crawled pages exist), and re-evaluate freshness on read even when `bo["data_quality"]` was persisted at write time.
  2. In `app/intelligence/orchestrator.py:684`: Pass `last_crawled_at` (latest `crawled_at` or `datetime.now(timezone.utc)`) into `DataQualityAssessor.assess()`.
  3. In `app/intelligence/quality/assessor.py:177`: Parse `AGENT2_FRESHNESS_TTL_DAYS` defensively (fallback to `90` on `ValueError`, clamp or reject negative values).

**Final Status:** **PARTIAL** (`DataQualityAssessor` boundary and missing-timestamp logic are sound, but `service.py:844` substitutes `created_at`, persisted `data_quality` snapshots are not re-evaluated on read, and invalid env strings raise `ValueError`).
