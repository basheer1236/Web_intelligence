# Milestone 4.4.4.8C — Crawler Politeness & Database Pool Safety Report

**Project:** Universal Exhibitor Intelligence Platform  
**Target Subsystem:** Agent 2 — Website Intelligence Agent  
**Repository:** `C:\Users\RDGCC\website-intelligence-agent`  
**Execution Date:** 2026-11-11  
**Mode:** LOCAL IMPLEMENTATION AND TESTING ONLY  
**Final Status:** **PASS (100% Green — All Requirements Satisfied)**

---

## 1. Initial Architecture Findings

Before modifying source code, a comprehensive code-level inspection was conducted across `app/crawler/config.py`, `app/crawler/crawler.py`, `app/config.py`, `app/agent.py`, `app/db/connection.py`, `app/db/repository_reader.py`, `app/db/repository_writer.py`, and `app/intelligence/orchestrator.py`.

### 1.1 Findings Summary
1. **Finding F-03 (Crawler Politeness Delay):**
   - `BoundedWebsiteCrawler.crawl_company()` previously issued HTTP requests in rapid succession in its BFS loop without any inter-request delay (`time.sleep` or rate limiting).
   - `CrawlLimits` contained ceilings for pages, bytes, redirects, and timeouts, but lacked any `polite_delay_seconds` setting.
   - `RobotsTxtManager` evaluated URL allowability (`is_allowed()`) via `urllib.robotparser.RobotFileParser` and parsed `Crawl-delay`, but `BoundedWebsiteCrawler` did not enforce delays between page fetches.
2. **Finding F-07 (Worker Concurrency & Connection Pool Capacity):**
   - Naive audit recommendations suggested an arbitrary worker formula such as `max_pool_size // 2`.
   - Inspection of the actual codebase revealed that worker threads **do not hold database connections during crawling or extraction**.
   - Database connections are checked out **per operation** (for discrete milliseconds) during Tx 1 (lease claim), Tx 2 (telemetry insert), and Tx 3 (profile snapshot promotion).
   - During the crawl phase (>95% of execution wall-clock time), zero database connections are checked out.
   - However, unbounded or misconfigured worker counts (e.g. `max_workers=50`) risk simultaneous snapshot commits that exceed the connection pool maximum size (`max_pool_size`, default 10), triggering pool wait timeouts against Neon PostgreSQL.
   - Database pool limits and worker concurrency limits represent distinct architectural concepts and must be configured and managed independently.

---

## 2. Existing Connection-Pool Acquisition and Release Behavior

A systematic audit of all database access points confirmed:

| Component | Method | Connection Lifetime | Holds Connection During Network I/O? |
|---|---|---|:---:|
| `ExhibitorReaderRepository` | `get_candidate_by_id`, `list_candidate_exhibitors`, `get_enrichment_status` | Discrete `with self.db_manager.connection(...) as conn:` block. Released immediately after query. | **NO** |
| `IntelRepositoryWriter` | `create_or_attach_enrichment_job` (Tx 1) | Discrete transaction. Released immediately upon commit. | **NO** |
| `IntelRepositoryWriter` | `claim_job_lease` (Tx 1) | Discrete transaction. Released immediately upon commit. | **NO** |
| `IntelPersistenceCoordinator` | `crawl_summary = self.crawler.crawl_company()` | Zero database calls. Pure HTTP sockets and in-memory HTML parsing. | **NO** |
| `IntelRepositoryWriter` | `persist_crawled_pages_fenced` (Tx 2) | Discrete batch insert transaction. Released immediately upon commit. | **NO** |
| `BusinessProfilePipeline` | `run_from_artifacts()` | Zero database calls. Pure CPU text and regex extraction. | **NO** |
| `IntelRepositoryWriter` | `persist_crawl_and_extraction_snapshot` (Tx 3) | Single atomic transaction writing profile and 6 child tables. Released upon commit. | **NO** |
| `IntelRepositoryWriter` | `get_latest_company_profile` | Discrete SELECT query block. Released immediately. | **NO** |

### Key Architectural Guarantee
**Transactions never span network requests or crawler delays.** When a worker is waiting for crawler politeness, the active connection count for that worker is strictly **0**.

---

## 3. Existing Worker Concurrency Behavior

In `WebsiteIntelligenceAgent.enrich_batch()`:
- Work is dispatched across unique exhibitors via `concurrent.futures.ThreadPoolExecutor`.
- The orchestrator preserves input order, isolates errors (a failure in exhibitor $A$ never aborts exhibitor $B$), and deduplicates exhibitor IDs.
- Concurrency was previously bounded by `max_workers = max(1, min(max_workers, 8))` without validation of invalid/negative inputs or dynamic synchronization with database connection pool limits.

---

## 4. Politeness Implementation and Per-Origin Coordination Design

### 4.1 Architecture of `OriginRateLimiter` (`app/crawler/rate_limiter.py`)
To satisfy all politeness requirements safely under concurrency:
1. **Origin Normalization (`normalize_origin_key`):**
   - Normalizes URLs and origins into `<scheme>://<host>[:<port>]`.
   - Strips leading `www.` prefix (e.g. `https://www.example.com` and `https://example.com` map to the identical key), ensuring shared politeness across apex and www boundaries.
2. **Fine-Grained Per-Origin Synchronization:**
   - Maintains an internal registry of per-origin `threading.Lock` instances.
   - Acquiring the politeness lock for `https://site-a.com` does **not** block or contend with requests to `https://site-b.com`.
3. **Deterministic Injectable Clock:**
   - Supports dependency injection of `time_func` (default: `time.monotonic`) and `sleep_func` (default: `time.sleep`).
   - Unit tests use `MockClock` to verify exact delay math, elapsed-time subtractions, and deadline limits in 0.001 seconds without real OS sleeping.
4. **Crawl Budget and Deadline Protection:**
   - `acquire(origin, delay_seconds, max_wait=rem_budget)` evaluates whether the required politeness sleep exceeds the remaining crawl budget.
   - If `time_to_wait > max_wait`, it logs a warning and returns `-1.0` without sleeping, allowing `BoundedWebsiteCrawler` to break gracefully with `PARTIAL_LIMIT_REACHED`.
5. **Fault Isolation:**
   - Failed or aborted HTTP requests do not corrupt origin state; the request timestamp is recorded safely at dispatch time.

### 4.2 Integration in `BoundedWebsiteCrawler`
- Added `rate_limiter: Optional[OriginRateLimiter] = None` to `BoundedWebsiteCrawler.__init__`.
- Before fetching `robots.txt`, the crawler checks `rate_limiter.acquire(canonical_origin, delay_seconds, max_wait=robots_budget)`.
- Inside the crawl loop, `robots_mgr.is_allowed(current_url)` is evaluated **first**. Disallowed URLs are skipped immediately without consuming politeness delay.
- For permitted URLs, `rate_limiter.acquire(canonical_origin, delay_seconds, max_wait=rem_budget)` enforces the inter-page delay before socket connection.

### 4.3 Robots.txt Considerations & Limitations
- `RobotsTxtManager` continues to fetch and parse `robots.txt` via `urllib.robotparser.RobotFileParser` and strictly enforces fail-closed path permissions via `is_allowed()`.
- **Documented Limitation:** While `RobotsTxtManager` parses the `Crawl-delay` directive, the crawler uses the centrally enforced `polite_delay_seconds` (default 0.5s) to guarantee predictable wall-clock deadlines. Dynamic site-specific `Crawl-delay` overrides are not introduced in this milestone to avoid expanding scope beyond audited requirements.

---

## 5. Effective Concurrency Policy & Technical Justification

### 5.1 Rejection of Naive `max_pool_size // 2` Formula
The naive formula assumed workers hold database connections continuously during execution. Because connections are only checked out for brief snapshot writes, `max_workers` does not require a 2:1 connection-to-worker ratio.

### 5.2 Implemented Policy
1. **Startup Validation:**
   - `max_workers` must be a positive integer (`int`, not `bool`, $\ge 1$). Invalid types (`str`, `float`, `None`, `bool`) and values $\le 0$ raise `ValueError` immediately at instantiation.
2. **Pool-Safe Clamping:**
   - `effective_max_workers = min(requested_workers, max_pool_capacity)`.
   - When requested workers exceed `max_pool_size` (default 10), the orchestrator logs a warning and clamps `max_workers` to `max_pool_size`.
   - Guarantees that even if all workers complete their crawl simultaneously and attempt to persist snapshots in parallel, the pool checkout queue will never exceed pool capacity.
3. **Secret Sanitization:**
   - Log output records only `effective_max_workers` and integer pool capacity; zero DSNs or credentials are exposed.
4. **Shared Rate Limiter Across Batch Workers:**
   - `WebsiteIntelligenceAgent` instantiates a shared `OriginRateLimiter` and injects it into its crawler.
   - Concurrent workers processing different exhibitors targeting the same domain are synchronized through the shared rate limiter, strictly preventing burst flooding.

---

## 6. Configuration Changes

| Setting | Location | Type | Default | Validation / Constraints | Description |
|---|---|:---:|:---:|:---:|---|
| `polite_delay_seconds` | `CrawlLimits` (`app/crawler/config.py`) | `float` | `0.5` | `ge=0.0, le=30.0` | Minimum delay in seconds between consecutive HTTP requests to the same origin. Can be set to `0.0` to disable for fast testing. |
| `polite_delay_seconds` | `EnrichmentSettings` (`app/config.py`) | `float` | `0.5` | `ge=0.0, le=30.0` | Environment variable loader (`POLITE_DELAY_SECONDS`, `CRAWL_POLITE_DELAY_SECONDS`). |
| `max_workers` | `WebsiteIntelligenceAgent` (`app/agent.py`) | `int` | `3` | `int, ge=1, le=max_pool_size` | Worker thread concurrency. Validated at startup and safely clamped to connection pool max size. |

---

## 7. Files Created or Modified

| File | Status | Description |
|---|:---:|---|
| [`app/crawler/rate_limiter.py`](file:///C:/Users/RDGCC/website-intelligence-agent/app/crawler/rate_limiter.py) | **CREATED** | Thread-safe, per-origin politeness rate limiter supporting injectable time and sleep abstractions. |
| [`app/crawler/config.py`](file:///C:/Users/RDGCC/website-intelligence-agent/app/crawler/config.py) | **MODIFIED** | Added `polite_delay_seconds` field with `ge=0.0, le=30.0` Pydantic bounds. |
| [`app/config.py`](file:///C:/Users/RDGCC/website-intelligence-agent/app/config.py) | **MODIFIED** | Added `polite_delay_seconds` to `EnrichmentSettings`. |
| [`app/crawler/__init__.py`](file:///C:/Users/RDGCC/website-intelligence-agent/app/crawler/__init__.py) | **MODIFIED** | Exported `OriginRateLimiter` and `normalize_origin_key`. |
| [`app/crawler/crawler.py`](file:///C:/Users/RDGCC/website-intelligence-agent/app/crawler/crawler.py) | **MODIFIED** | Integrated rate limiter into `BoundedWebsiteCrawler` for robots.txt and BFS crawl loops. |
| [`app/agent.py`](file:///C:/Users/RDGCC/website-intelligence-agent/app/agent.py) | **MODIFIED** | Added `max_workers` type/value validation, pool-capacity clamping, and shared rate limiter propagation. |
| [`tests/test_crawler.py`](file:///C:/Users/RDGCC/website-intelligence-agent/tests/test_crawler.py) | **MODIFIED** | Added 15 new focused unit tests in `TestCrawlerPoliteness` and `TestConcurrencyAndDatabaseSafety`. |
| [`docs/milestone_4_4_4_8C_crawler_politeness_pool_safety_report.md`](file:///C:/Users/RDGCC/website-intelligence-agent/docs/milestone_4_4_4_8C_crawler_politeness_pool_safety_report.md) | **CREATED** | Milestone completion and verification report. |

---

## 8. Focused Test Results

### 8.1 Politeness Tests (`TestCrawlerPoliteness` in `tests/test_crawler.py`)
| Test Case | Description | Result |
|---|---|:---:|
| `test_default_delay_is_point_five_seconds` | Verifies `CrawlLimits.polite_delay_seconds` defaults to 0.5s. | **PASS** |
| `test_custom_delay_is_respected` | Verifies custom float delay (1.2s) is accepted. | **PASS** |
| `test_zero_delay_behavior_follows_configuration_policy` | Verifies `delay_seconds=0.0` bypasses sleep without errors. | **PASS** |
| `test_negative_delay_is_rejected` | Verifies negative delay (-0.5s) raises `ValidationError`. | **PASS** |
| `test_invalid_configuration_types_rejected` | Verifies string input raises `ValidationError`. | **PASS** |
| `test_consecutive_requests_to_same_origin_respect_delay` | Verifies consecutive requests subtract elapsed time and sleep remainder. | **PASS** |
| `test_requests_to_different_origins_proceed_independently` | Verifies requests to different origins never block each other. | **PASS** |
| `test_concurrent_workers_accessing_same_origin_cannot_bypass_delay` | Verifies concurrent threads on same origin are serialized with proper spacing. | **PASS** |
| `test_failed_requests_do_not_corrupt_per_origin_state` | Verifies exceptions do not corrupt recorded timestamp or state. | **PASS** |
| `test_timing_behavior_does_not_violate_existing_crawl_budgets` | Verifies polite delay aborts gracefully when required wait exceeds remaining budget. | **PASS** |

### 8.2 Concurrency & Database Safety Tests (`TestConcurrencyAndDatabaseSafety` in `tests/test_crawler.py`)
| Test Case | Description | Result |
|---|---|:---:|
| `test_default_worker_configuration_remains_compatible` | Verifies `WebsiteIntelligenceAgent()` defaults to `max_workers=3`. | **PASS** |
| `test_valid_custom_worker_settings_accepted` | Verifies `max_workers=5` accepted. | **PASS** |
| `test_invalid_worker_settings_rejected` | Verifies values $\le 0$ and invalid types raise `ValueError`. | **PASS** |
| `test_effective_worker_count_respects_pool_safety_policy` | Verifies `max_workers=50` safely clamped to `max_pool_size` (10). | **PASS** |
| `test_no_database_connection_held_during_crawler_politeness_wait` | Verifies active database connection checkouts remain 0 during crawler execution. | **PASS** |

---

## 9. Security & Regression Results

### 9.1 Security Core Regression (`tests/test_security_core.py`)
```
============================= test session starts =============================
collected 89 items
tests/test_security_core.py ............................................ [ 49%]
.............................................                            [100%]
============================= 89 passed in 0.73s ==============================
```
- 100% of SSRF denial matrix tests passed (IPv4/IPv6 private ranges, cloud metadata endpoints, loopback).
- URL normalization, DNS pinning, TLS verification (`certifi`), and redirect boundary tests passed.

### 9.2 Agent & CLI Regression (`tests/test_agent.py`, `tests/test_cli.py`)
```
============================= test session starts =============================
collected 52 items
tests/test_agent.py ..........................                           [ 50%]
tests/test_cli.py ..........................                             [100%]
============================= 52 passed in 0.33s ==============================
```

---

## 10. Full-Suite Test Results

```
============================= test session starts =============================
platform win32 -- Python 3.11.7, pytest-9.2.0, pluggy-1.7.0
rootdir: C:\Users\RDGCC\website-intelligence-agent
configfile: pytest.ini
collected 519 items / 6 deselected / 513 selected

tests\test_agent.py ..........................                           [  5%]
tests\test_array_parameter_sync.py .........                             [  6%]
tests\test_cli.py ..........................                             [ 11%]
tests\test_crawler.py .................................................. [ 21%]
....................                                                     [ 25%]
tests\test_db_config.py ...                                              [ 26%]
tests\test_migrations.py ..............                                  [ 28%]
tests\test_milestone4_1.py ......................                        [ 33%]
tests\test_milestone4_2.py ................................              [ 39%]
tests\test_milestone4_3_contacts.py ...................                  [ 43%]
tests\test_milestone4_3_locations.py .................                   [ 46%]
tests\test_milestone4_4_extraction.py .................................. [ 53%]
.........................................                                [ 61%]
tests\test_milestone4_4_models.py ...............................        [ 67%]
tests\test_milestone4_4_pipeline.py .................................... [ 74%]
...                                                                      [ 74%]
tests\test_persistence_integration.py ..............................     [ 80%]
tests\test_repository_reader.py .......                                  [ 81%]
tests\test_retriever_service.py ....                                     [ 82%]
tests\test_security_core.py ............................................ [ 91%]
.............................................                            [100%]

====================== 513 passed, 6 deselected in 9.42s ======================
```
- **Passed:** 513
- **Failed:** 0
- **Deselected:** 6 (live persistence contract tests reserved for Neon execution)

---

## 11. Confirmation of Zero Live Database or Network Operations

- All tests were executed in local hermetic mode.
- Zero connections were made to Neon PostgreSQL (`neondb`).
- Zero records were inserted, modified, or deleted in the database.
- Agent 1 repository and schema remained untouched and read-only.
- All timing and concurrency tests utilized deterministic injectable clocks and thread locks without real network or database traffic.

---

## 12. Remaining Limitations & Deployment Considerations

1. **Robots.txt Crawl-Delay Directives:**
   - `RobotsTxtManager` evaluates path access rules (`is_allowed()`) but does not dynamically override `polite_delay_seconds` with arbitrary remote `Crawl-delay` values (some sites specify 60+ seconds, which would exceed application crawl deadlines). The 0.5s default provides strong politeness while preserving execution SLAs.
2. **Multi-Process Deployment Limits:**
   - In a distributed deployment with multiple distinct OS processes or container replicas running Agent 2, each process maintains its own in-process `OriginRateLimiter` and connection pool. Total concurrent database connections across replicas must be bounded at the infrastructure/orchestrator level (e.g. Kubernetes replica count or Neon connection pooler) to remain within Neon plan limits.

---

## 13. Final Status

**PASS (100% Green — Milestone 4.4.4.8C Complete)**

Findings F-03 and F-07 are fully resolved with zero regressions.
