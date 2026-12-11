# AGENT 2 — COMPREHENSIVE READ-ONLY PRODUCTION & DATA FOUNDATION AUDIT

**Project:** Website Intelligence Agent (Agent 2)  
**Repository:** `C:\Users\RDGCC\website-intelligence-agent`  
**Git Status:** `NOT A GIT REPOSITORY` (`git status` exited with `fatal: not a git repository` — **VERIFIED**)  
**Audit Mode:** STRICT READ-ONLY (zero code edits, zero config edits, zero DB mutations, zero bulk crawls)  
**Audit Date:** 2026-12-10

---

## Section 1 — Executive Summary

Agent 2 (`Website Intelligence Agent`) is a deterministic, local-first, HTTP-first website enrichment service built on FastAPI, PostgreSQL (`website_intel` schema), Scrapling/BeautifulSoup HTML parsing, and selective per-page Playwright fallback. It reads master exhibitor records strictly read-only from Agent 1 (`exhibitor_scraper`) and persists versioned company intelligence profiles in `website_intel`.

### Overall Readiness Verdict for Agent 3 Integration
- **Status:** **READY WITH LIMITATIONS**
- **Strengths (VERIFIED):**
  - Strong SSRF, DNS-pinning (`SafeSession`), redirect-validation, robots.txt, rate-limiting, and loopback (`127.0.0.1`) security posture.
  - Strict read-only Agent 1 boundary (`ExhibitorReaderRepository._assert_read_only`) keyed by canonical `exhibitor_id` UUID.
  - Versioned `company_profiles` persistence with advisory locks, lease fencing, and stale `RUNNING` job recovery.
  - Context-aware JSON-LD + HTML leadership extraction with `VERIFIED` / `PARTIAL` / `MANUAL_CHECK_REQUIRED` verification status and 0 false positives in Phase 14.3/14.4.1 validation.
  - **791 / 791** automated tests passing (last observed run `pytest tests -q` in `139.29s`).
- **Critical & High-Priority Blockers Before Full Agent 3 Production Integration:**
  1. **P0 — Re-enrichment `people` overwrite on `is_latest=true` (Phase 14.4.2 confirmed):** `IntelRepositoryWriter.finalize_and_promote_profile()` (`app/db/repository_writer.py:796`) writes `"people": list(req.people or [])` onto the newly promoted `is_latest=true` row. When a subsequent crawl returns `people=[]`, the latest profile loses previously verified people (historical versions remain, but `is_latest=true` shows `0`).
  2. **P1 — `CompanyProfileResponse` omits `team_verification_*` fields:** `app/api/service.py:824-826` populates `team_verification_status`, `team_verification_reason`, and `team_verification_notes`, but `CompanyProfileResponse` (`app/api/schemas.py:114-159`) does not declare them, so FastAPI strips them from the top-level JSON response (they only exist nested inside `business_overview`).
  3. **P1 — No explicit CAPTCHA / WAF / anti-bot classifier or structured login-wall flag on `CompanyProfileResponse`:** HTTP 401/403/429 and Cloudflare/Turnstile/reCAPTCHA challenge pages are not surfaced as a dedicated structured `technical_block_reason` / `manual_review_reasons` array for Agent 3.
  4. **P1 — Historical production backlog:** In live PostgreSQL (`website_intel.company_profiles`), only `8 / 1,102` latest profiles have `people` and `0 / 1,102` have `team_verification_status` persisted in `business_overview` (older profiles predate Phase 14.4).

---

## Section 2 — Current Implementation Inventory

| Component | File(s) | Key Class / Function | Status | Evidence |
|---|---|---|---|---|
| CLI Entrypoint | `app/main.py` | `handle_enrich_single`, `sanitize_output`, `validate_uuid` | IMPLEMENTED | **VERIFIED** (`app/main.py:44-100`) |
| Agent Orchestrator | `app/agent.py` | `WebsiteIntelligenceAgent`, `ExhibitorEnrichmentResult`, `BatchEnrichmentSummary` | IMPLEMENTED | **VERIFIED** (`app/agent.py:42-100`) |
| FastAPI App & Lifespan | `app/api/app.py` | `create_app`, `lifespan`, `health_check` | IMPLEMENTED | **VERIFIED** (`app/api/app.py:27-90`) |
| REST API Routes | `app/api/routes.py` | 23 endpoints (`/dashboard/metrics`, `/exhibitors`, `/enrichments`, `/exports`, `/discoveries`) | IMPLEMENTED | **VERIFIED** (`app/api/routes.py:65-551`) |
| API Schemas | `app/api/schemas.py` | `CompanyProfileResponse`, `BatchProgressResponse`, `AnalyzeUrlResponse` | PARTIALLY_IMPLEMENTED | **VERIFIED** (`team_verification_*` missing from `CompanyProfileResponse:114-159`) |
| Dashboard Service | `app/api/service.py` | `DashboardService.get_exhibitor_profile`, `stream_export` | IMPLEMENTED | **VERIFIED** (`app/api/service.py:810-826`) |
| Agent 1 Reader | `app/db/repository_reader.py` | `ExhibitorReaderRepository`, `_assert_read_only`, `get_exhibitor_by_id` | IMPLEMENTED | **VERIFIED** (`app/db/repository_reader.py:32-168`) |
| Agent 2 Writer | `app/db/repository_writer.py` | `IntelRepositoryWriter.finalize_and_promote_profile`, `get_latest_company_profile` | PARTIALLY_IMPLEMENTED | **VERIFIED** (`:796` overwrites `people` on `is_latest` re-enrichment) |
| HTTP Security & SSRF | `app/core/security/safe_session.py`, `url_guardrails.py`, `domain_canonicalizer.py` | `SafeSession`, `SafeDNSAdapter`, `DomainCanonicalizer` | IMPLEMENTED | **VERIFIED** (`safe_session.py:40-380`, `url_guardrails.py:60-74`) |
| Error Classifier | `app/core/error_classifier.py` | `ErrorClassification`, `RETRYABLE_HTTP_STATUSES`, `classify_http_status` | IMPLEMENTED | **VERIFIED** (`app/core/error_classifier.py:42-100`) |
| Bounded Crawler | `app/crawler/crawler.py`, `url_frontier.py`, `classifier.py`, `robots.py`, `sitemap.py` | `BoundedWebsiteCrawler`, `URLFrontier`, `DeterministicPageClassifier` | IMPLEMENTED | **VERIFIED** (`crawler.py:405-666`, 18 page categories, 3-tier frontier) |
| Playwright Fallback | `app/crawler/playwright_renderer.py` | `PlaywrightRenderer`, `evaluate_http_extraction_quality`, `is_excluded_fallback_route` | IMPLEMENTED | **VERIFIED** (`playwright_renderer.py:133-386`) |
| Business Profile Pipeline | `app/intelligence/pipeline.py` | `BusinessProfilePipeline.run`, `VERTICAL_TAXONOMY` | IMPLEMENTED | **VERIFIED** (`pipeline.py:70-263`) |
| Contact & Normalizer | `app/intelligence/extractors/contact_extractor.py`, `contact_normalizer.py` | `ContactExtractor.extract_from_artifacts` | IMPLEMENTED | **VERIFIED** (`contact_extractor.py:155-315`) |
| Leadership Extractor | `app/intelligence/extractors/leadership_extractor.py` | `extract_people_from_json_ld`, `extract_people_from_html_artifact`, `evaluate_team_verification` | IMPLEMENTED | **VERIFIED** (`leadership_extractor.py:111-520`) |
| Internal Discovery | `app/discovery/engine.py`, `internal_sources.py`, `validator.py`, `repository.py` | Internal Agent 1 URL/email/sibling discovery | IMPLEMENTED | **HISTORICAL / VERIFIED** (Phase 7.2.2) |
| Frontend Dashboard | `app/static/index.html`, `app/static/js/app.js` | `renderDossier`, `People & Leadership` verification banner | IMPLEMENTED | **VERIFIED** (`app.js:1715-1820` & Phase 14.4.1 Chromium) |

---

## Section 3 — Agent 1 Integration

- **Source Schema & Tables (VERIFIED):** `ExhibitorReaderRepository` (`app/db/repository_reader.py:119-149`) queries `{self.settings.readonly_schema}.exhibitors` and `{self.settings.readonly_schema}.scrape_job_exhibitors` (Agent 1 `exhibitor_scraper`).
- **Read-Only Guardrail (VERIFIED):** `_assert_read_only()` (`app/db/repository_reader.py:46-60`) permits only `SELECT` / `WITH` and raises `PermissionViolationError` on any `INSERT|UPDATE|DELETE|DROP|ALTER|TRUNCATE|CREATE|GRANT|REVOKE` keyword.
- **Canonical UUID Identity (VERIFIED):** `get_exhibitor_by_id(exhibitor_id)` (`:111-150`) retrieves by primary key `e.id` (UUID), maps `source_job_ids` from `scrape_job_exhibitors`, and stores `exhibitor_id` (UUID) as the canonical foreign/identity key across `website_intel.company_profiles`, `enrichment_jobs`, and `enrichment_errors`. No persistence or API lookup relies on `company_name` as primary identity key.
- **Defensive Source Field Handling (VERIFIED):** `_row_to_model()` (`:62-109`) safely normalizes `emails` lists and `category` (converting `list` categories to comma-joined strings, preventing Pydantic `ValidationError`).

---

## Section 4 — Database Audit (`website_intel` Schema)

Read-only inspection of PostgreSQL `information_schema` and `pg_indexes` (**OBSERVED**):

- **Tables (13):** `company_profiles` (1,174 rows; `1,102` `is_latest=true`), `company_contacts` (8,389), `company_industries` (232), `company_locations` (247), `company_products` (1,352), `technology_stacks` (1,809), `crawled_pages` (12,236), `enrichment_jobs` (1,532: `1,223 COMPLETED`, `309 FAILED`), `enrichment_errors` (309), `enrichment_subscribers` (2,294), `schema_migrations` (4), `crawled_pages_historical_archive` (0), `technology_stacks_historical_archive` (0).
- **Concurrency & Duplicate Prevention (VERIFIED):**
  - Partial unique indexes on `enrichment_jobs`: `uq_active_normal_job_per_exhibitor` (`WHERE status IN ('PENDING', 'RUNNING')`) and `uq_queued_forced_job_per_exhibitor` (`WHERE status = 'QUEUED_FORCED'`).
  - Unique constraints on `company_profiles (exhibitor_id, version_number)`, `crawled_pages (job_id, url)`, `technology_stacks (profile_id, technology_name)`, and `enrichment_subscribers (job_id, operation_id)`.
- **Live Data Telemetry (OBSERVED):**
  - `latest_profiles`: `1,102`
  - `latest_with_people`: `8` (`0.73%`)
  - `latest_with_tv_status`: `0` (existing production rows predate Phase 14.4; `service.py:824` defaults missing status to `MANUAL_CHECK_REQUIRED`).

---

## Section 5 — Critical Data Integrity Issues (Phase 14.4.2 Verification)

- **CONFIRMED P0 — Re-enrichment overwrites `business_overview.people` on `is_latest=true` (`VERIFIED`):**
  - **Code Evidence:** In `app/db/repository_writer.py:782-796` (`finalize_and_promote_profile`), a new versioned row is inserted with `is_latest=true` (demoting the prior latest row at `:768-772`), and sets `"people": list(req.people or [])`.
  - **PostgreSQL Round-Trip Evidence (Phase 14.4.1):** When synthetic exhibitor `00000000-0000-4000-a000-000000000001` was finalized at v1 with `Dr. CV Harish` (`people_count=1`) and then re-enriched at v2 with `people=[]`:
    - Historical row `version_number=3` (`is_latest=False`) retained `ppl_len=1`.
    - Newly promoted `version_number=4` (`is_latest=True`) had `ppl_len=0` (`get_latest_company_profile` returned `latest people_count: 0`).
  - **Impact for Agent 3:** A transient crawl failure or partial re-crawl that yields `people=[]` erases previously verified leaders from the active `is_latest=true` API/export view, and does not distinguish carried-forward vs unconfirmed historical people.
- **Company-Person UUID Isolation (`VERIFIED`):** `people` is stored inside `company_profiles.business_overview` JSONB tied to `exhibitor_id` (UUID), so people cannot leak across different `exhibitor_id` rows.

---

## Section 6 — Crawling and Technical Failure Diagnostics

| Failure Scenario | Detection & Function | Retry & Persistence | API / Dashboard Visibility | Gap for Agent 3 |
|---|---|---|---|---|
| **SSL certificate error** | `domain_canonicalizer.py:45-103` (`ssl`/`tls`/`cert` inspection) + `SafeSession` | Permanent/failed fetch recorded in `enrichment_errors` / `error_summary` | Visible as `FAILED` job `error_summary` | No structured `error_code="SSL_ERROR"` enum |
| **Robots.txt restriction** | `RobotsTxtManager.is_allowed()` (`crawler.py:415`, `robots.py:146-274`) | Skipped (`BLOCKED_BY_ROBOTS` if landing blocked) | `outcome` on `CrawlJobSummary` | Not surfaced as dedicated field on `CompanyProfileResponse` |
| **HTTP 401 / 403** | `robots.py:212` (denies on 401/403); `crawler.py` records `http_status` | Not retried (`error_classifier.py:94-100`) | Stored in `crawled_pages.http_status`; `evaluate_team_verification` flags `RELEVANT_PAGE_UNAVAILABLE` | No dedicated `http_401`/`http_403` block flag on profile |
| **HTTP 404** | `crawler.py` records `http_status=404` on `CrawledPageResult` | Not retried | Stored in `crawled_pages.http_status` | Handled properly |
| **HTTP 429 / 500 / 502 / 503 / 504** | `RETRYABLE_HTTP_STATUSES` (`error_classifier.py:94-100`) | Bounded retry with exponential backoff (`max_request_retries=2`) | Stored in `crawled_pages` / `enrichment_errors` | Handled properly |
| **DNS failure / Timeout** | `DNSResolutionError`, `HTTPTimeoutError` (`error_classifier.py:79-80`) | Bounded retry; crawl budget enforced (`max_crawl_duration_seconds=35.0`) | Recorded in `enrichment_errors` | Handled properly |
| **CAPTCHA / Anti-bot** | **NOT IMPLEMENTED** (`Select-String` across `app/crawler/*.py` found 0 CAPTCHA/Cloudflare/anti-bot detectors) | Treated as normal HTTP 200/403/503 HTML | No structured CAPTCHA/anti-bot flag | **P1 Gap:** Cannot route CAPTCHA-blocked sites to manual review explicitly |
| **JavaScript-heavy site** | `crawler.py` JS shell indicators + `evaluate_http_extraction_quality()` (`playwright_renderer.py`) | Per-page Playwright fallback (`max_pages=2..3`) | `js_rendering_suspected`, `extraction_source`, `fallback_*` on `CompanyProfileResponse` | Handled properly |
| **Login redirect** | `is_excluded_fallback_route()` (`playwright_renderer.py`) + `crawler.py:666` | Excluded from fallback; tagged `fallback_reason="redirected_to_auth_route"` | Recorded on `CrawledPageResult` | Not surfaced at top-level `CompanyProfileResponse` |
| **Redirect loop / Invalid URL** | `TooManyRedirectsError` (`safe_session.py:246`, `max_redirects=5`), `InvalidURLError` | Permanent (`PERMANENT_EXCEPTION_TYPES`, never retried) | Recorded in `enrichment_errors` | Handled properly |
| **Missing sitemap** | `robots.py` / `sitemap.py` permissive fallback to BFS frontier | Continues HTTP crawl from homepage links | Logged | Handled properly |

---

## Section 7 — Business Information Extraction

- **Company Name & Identity:** Reconciled via `BusinessProfilePipeline._reconcile_identity` & `legal_name_normalizer.py` (`VERIFIED`). Historical overlap: `84%` (**HISTORICAL**).
- **Company Description (`summary_250`, `summary_1000`):** Deterministic metadata hierarchy (Schema.org -> Open Graph -> Meta -> Homepage/About body paragraphs) (`pipeline.py:639-705`, **VERIFIED**). Historical coverage: `58%` (**HISTORICAL**, Phase 11.2 improved paragraph fallback).
- **Industry (`company_industries`):** `VERTICAL_TAXONOMY` keyword classifier (`pipeline.py:70-150, 768`, **VERIFIED**). Historical coverage: `10%` (**HISTORICAL** — frequently missing on sparse or non-English sites).
- **Products & Services (`company_products`):** `OfferingExtractor` (`offering_extractor.py`, **VERIFIED**). Historical coverage: `10.6%` (**HISTORICAL**).
- **Contacts & Locations (`company_contacts`, `company_locations`):** `ContactExtractor` + `contact_normalizer.py` (URL-decode, E.164/country-context phone dedup, email categorization) + `LocationExtractor` (**VERIFIED**).
- **Technology Stack (`technology_stacks`):** `TechnologyExtractor` + `technology_registry.py` (**VERIFIED**). Historical coverage: `84%` (**HISTORICAL**).

---

## Section 8 — Leadership Intelligence

- **Extraction (`leadership_extractor.py`):**
  - Context-aware JSON-LD traversal excludes `Review.author`, `Product.review.author`, `Article.author`, `BlogPosting.author`, `NewsArticle.author`, CMS handles (`admin`, `*-admin`, `anonym`), domain names, and brand strings (`VERIFIED`).
  - HTML extraction supports delimited cards, adjacent lines, role-first (`Founder: Name`), narrative biographies (`Name is the CEO`, `Founded by Name`), and inline honorific pairs (`Mr. Vaibhav Yadav Managing Director`) (`VERIFIED`).
- **Verification Status (`evaluate_team_verification`):** Produces `VERIFIED`, `PARTIAL`, or `MANUAL_CHECK_REQUIRED` with deterministic reason codes (`RELEVANT_PAGE_UNAVAILABLE`, `AMBIGUOUS_PERSON_ROLE`, `NO_VERIFIABLE_LEADERSHIP`, `INSUFFICIENT_EVIDENCE`, `NO_PUBLIC_TEAM_INFORMATION`) (`VERIFIED`).
- **Real-World Validation (Phase 14.3 & 14.4.1 — OBSERVED):**
  - Phase 14.3 (15 websites): `100.0%` precision (`2/2` extracted), `0` false positives (down from `19` in 14.1).
  - Phase 14.4.1 (8 websites): `Able Glass India` (`VERIFIED`, 2 Managing Directors), `Balkrishna Boilers` (`VERIFIED`, `Mr. Popatbhai Patel`), `K-Bond Polymers` (`PARTIAL`, `Dr. CV Harish`), `Machinfabrik`/`Hazelnut`/`Kraftschluck`/`Dorfix` (`MANUAL_CHECK_REQUIRED`, `NO_PUBLIC_TEAM_INFORMATION`), `Glass-i` (`MANUAL_CHECK_REQUIRED`, `RELEVANT_PAGE_UNAVAILABLE`).
- **Gap:** Does not distinguish carried-forward vs currently re-verified people on re-enrichment (see Section 5).

---

## Section 9 — API and Agent 3 Integration Readiness

- **Available Read Endpoints (`app/api/routes.py`):**
  - `GET /health` (`app/api/app.py:79`)
  - `GET /api/dashboard/metrics`
  - `GET /api/exhibitors` & `GET /api/exhibitors/{exhibitor_id}`
  - `GET /api/exhibitors/{exhibitor_id}/profile` (`CompanyProfileResponse`)
  - `GET /api/exhibitors/{exhibitor_id}/enrichment-history`
  - `GET /api/exports` (keyset-paginated streaming JSON/CSV)
- **Confirmed API Schema Gap (`P1` — VERIFIED):** `CompanyProfileResponse` (`app/api/schemas.py:114-159`) includes `people`, `technologies`, `contacts`, `locations`, `products`, `industries`, `crawled_pages`, `js_rendering_suspected`, `extraction_source`, `fallback_*`, and `business_overview`, **but omits `team_verification_status`, `team_verification_reason`, and `team_verification_notes` as top-level fields**.
- **Recommended Read-Only Agent 3 Contract:** Agent 3 should consume `GET /api/exhibitors/{exhibitor_id}/profile` and `GET /api/exports?format=json` (keyset-streamed, read-only, loopback `127.0.0.1`) once `team_verification_*` and structured `manual_review_reasons` are exposed on `CompanyProfileResponse`.

---

## Section 10 — Manual Review Readiness

| Gap Category | Currently Detected? | Structured Status / Reason? | Exposed on Top-Level Profile API? | Agent 3 Ready? |
|---|---|---|---|---|
| **Leadership gaps** (`NO_PUBLIC_TEAM_INFORMATION`, `RELEVANT_PAGE_UNAVAILABLE`, `AMBIGUOUS_PERSON_ROLE`, `INSUFFICIENT_EVIDENCE`) | Yes (`evaluate_team_verification`) | Yes (`VERIFIED`/`PARTIAL`/`MANUAL_CHECK_REQUIRED`) | **Partial** (inside `business_overview` only, stripped from top-level `CompanyProfileResponse`) | Fix `schemas.py` first |
| **Website missing** | Yes (`SKIPPED_NO_WEBSITE` + Phase 7.2 discovery) | Yes | Via `/exhibitors` status | Yes |
| **CAPTCHA / Anti-bot block** | **No** | **No** | **No** | **No (P1)** |
| **Login-protected / auth-redirected site** | Yes (`redirected_to_auth_route` on page) | Page-level only | Only in `crawled_pages` / `fallback_reason` | Needs top-level flag |
| **Missing business fields** (summary/industry/products/email/phone) | Implicit (null / empty arrays + `completeness_score`) | No explicit `missing_fields` list | Implicit | Partial |
| **Previously verified people not reconfirmed** | **No** (overwritten by `[]` on `is_latest`) | **No** | **No** | **No (P0)** |

---

## Section 11 — Security Audit

- **SSRF & DNS Rebinding (`VERIFIED`):** `url_guardrails.py` blocks loopback, RFC1918, link-local (`169.254.0.0/16`), IPv6 `::1`/`fe80::/10`, and metadata IPs; `SafeSession` + `SafeDNSAdapter` pins resolved public IPs and validates every redirect (`max_redirects=5`).
- **Playwright SSRF (`VERIFIED`):** `PlaywrightRenderer` intercepts `**/*` via `validate_browser_request_url()` on main doc, redirects, XHR, scripts, and frames.
- **Thread-Local Session Isolation (`VERIFIED`):** `SafeSession` is thread-local per worker.
- **SQL & Secret Hygiene (`VERIFIED`):** Parameterized psycopg queries; `ExhibitorReaderRepository._assert_read_only` blocks mutations; `sanitize_output()` masks passwords/tokens in CLI output; local-only loopback binding (`127.0.0.1`, no external auth/CORS exposure).

---

## Section 12 — Test and Validation Results

- **Test Suite Inventory:** 43 test files (`tests/test_*.py`), covering unit, security, crawler, extraction, persistence, API, discovery, and Playwright fallback tests.
- **Latest Observed Full Regression Run (VERIFIED, prior Phase 14.4 completion):** **791 collected, 791 passed, 0 failed, 0 skipped** in `139.29s` (`0:02:19`).
- **Real-World Controlled Validation Evidence (OBSERVED):**
  - Phase 14.3 (15 real sites): `2/2` leadership precision (`100.0%`), `0` false positives, `2` missed inline leaders on `ableglassindia.com` (subsequently fixed in Phase 14.4).
  - Phase 14.4.1 (8 real sites + live PostgreSQL synthetic round-trip + headless Chromium UI): Verified `Able Glass India`, `Balkrishna Boilers`, `K-Bond Polymers`, `Machinfabrik`, `Hazelnut`, `Glass-i`, `Kraftschluck`, `Dorfix Hardware`, and captured 3 UI screenshots.

---

## Section 13 — Performance and Scalability

- **Worker & Browser Concurrency (`app/config.py:129-162`, VERIFIED):** `batch_max_workers=3` (configurable `1..16`), `dashboard_max_workers=4`, `browser_max_concurrency=2` (`1..4` semaphore).
- **Crawl Bounds (`VERIFIED`):** `max_pages=15`, `max_depth=2`, `max_crawl_duration_seconds=35.0`, `polite_delay_seconds=0.5`, `max_page_body_bytes=5MB`.
- **Export Scalability (`VERIFIED`):** `DashboardService.stream_export` uses keyset pagination over `(company_name, id)` in `app/api/service.py` (fixed earlier O(N²) offset overhead).
- **Stale Job Recovery (`VERIFIED`):** `app/api/app.py:46` calls `recover_expired_running_jobs()` at startup.

---

## Section 14 — Remaining Work (Prioritized)

- **P0 — Critical Data Integrity:**
  1. **Phase 14.4.2 People Carry-Forward:** Prevent `finalize_and_promote_profile()` (`app/db/repository_writer.py:796`) from erasing previously verified `people` on `is_latest=true` when a re-crawl returns `people=[]`; label carried-forward vs newly confirmed people.
- **P1 — Required Before Agent 3 Integration:**
  2. **Expose `team_verification_status`, `team_verification_reason`, `team_verification_notes` on `CompanyProfileResponse`** (`app/api/schemas.py:114-159`).
  3. **Add Deterministic CAPTCHA / Anti-Bot / Login-Wall Detection** (`app/crawler/crawler.py`, `error_classifier.py`) and surface `manual_review_reasons` on `CompanyProfileResponse`.
  4. **Backfill `team_verification_status` for existing `1,102` `is_latest` profiles** (or run controlled re-enrichment after P0 is fixed).
- **P2 — Quality & Reliability Improvements:**
  5. Improve industry (`10%` historical) and product/offering (`10.6%` historical) extraction recall on sparse/non-English sites.
  6. Surface structured `error_code` (`SSL_ERROR`, `DNS_ERROR`, `ROBOTS_BLOCKED`, `HTTP_401`, `HTTP_403`) on `enrichment_errors` and `CompanyProfileResponse`.
- **P3 — Optional Future Enhancements:**
  7. Initialize Git repository tracking for `C:\Users\RDGCC\website-intelligence-agent` for change traceability.

---

## Section 15 — Agent 2 Readiness Assessment

| Dimension | Classification | Justification |
|---|---|---|
| **Data Integrity Readiness** | **READY WITH LIMITATIONS** | Versioned snapshots & fencing work, but P0 re-enrichment `people=[]` overwrite on `is_latest` must be fixed. |
| **Website Crawling Readiness** | **READY WITH LIMITATIONS** | HTTP-first + per-page Playwright + SSRF/robots solid; lacks CAPTCHA/anti-bot structured detection. |
| **Business Extraction Readiness** | **READY WITH LIMITATIONS** | Contacts/tech/identity strong; industry (`10%`) and offerings (`10.6%`) coverage remain low on sparse sites. |
| **Leadership Extraction Readiness** | **READY** | 100% precision on Phase 14.3/14.4.1 samples, 0 false positives, `VERIFIED`/`PARTIAL`/`MANUAL_CHECK_REQUIRED` working. |
| **Manual Review Readiness** | **READY WITH LIMITATIONS** | Team verification reasons work; missing CAPTCHA/SSL/login-wall structured flags for Agent 3. |
| **API Integration Readiness** | **READY WITH LIMITATIONS** | Stable UUID-keyed API & keyset export, but `CompanyProfileResponse` strips top-level `team_verification_*` fields. |
| **Security Readiness** | **READY** | SSRF, DNS pinning, Playwright request interception, read-only Agent 1 guardrails, and `127.0.0.1` loopback verified. |
| **Overall Agent 3 Dependency Readiness** | **READY WITH LIMITATIONS** | Fix P0 (people carry-forward) and P1 (`CompanyProfileResponse` + CAPTCHA/block flags) before Agent 3 production cutover. |

---

## Section 16 — Recommended Development Roadmap

1. **Task 1 (P0): People Carry-Forward & Provenance on Re-Enrichment**
   - *Problem:* `repository_writer.py:796` overwrites `business_overview.people` with `[]` on `is_latest=true`.
   - *Evidence:* Phase 14.4.1 PG round-trip (`v3 ppl_len=1` -> `v4 is_latest=True ppl_len=0`).
   - *Required Change:* In `finalize_and_promote_profile()` (`app/db/repository_writer.py`), if `req.people` is empty and prior `is_latest` had verified people, carry forward prior verified people tagged `reconfirmed=False` / `carried_forward=True` and set `team_verification_status="PARTIAL"` / `CARRIED_FORWARD`.
   - *Files:* `app/db/repository_writer.py`, `app/api/service.py`.
   - *Tests:* Live PG re-enrichment preservation test in `tests/test_live_persistence_contract.py`.
   - *Risk:* Low (backward-compatible JSONB).
2. **Task 2 (P1): Expose `team_verification_*` & `manual_review_reasons` on `CompanyProfileResponse`**
   - *Problem:* `app/api/schemas.py:114-159` strips `team_verification_status`, `team_verification_reason`, `team_verification_notes`.
   - *Required Change:* Add fields to `CompanyProfileResponse` and `DashboardService.stream_export`.
   - *Files:* `app/api/schemas.py`, `app/api/service.py`.
   - *Tests:* `tests/test_api.py` schema assertion.
   - *Risk:* Low.
3. **Task 3 (P1): Structured CAPTCHA / Anti-Bot / Auth-Block Detection**
   - *Problem:* No deterministic CAPTCHA/Cloudflare/WAF detector in `app/crawler/crawler.py`.
   - *Required Change:* Add read-only marker detection (`cf-challenge`, `g-recaptcha`, `hcaptcha`, `turnstile`, HTTP 401/403/429) into `CrawlJobSummary` and `CompanyProfileResponse` without bypassing blocks.
   - *Files:* `app/crawler/crawler.py`, `app/crawler/models.py`, `app/api/schemas.py`.
   - *Tests:* Simulated challenge HTML tests in `tests/test_crawler.py`.
   - *Risk:* Low.
4. **Task 4 (P2): Structured `error_code` on `enrichment_errors`**
   - *Problem:* SSL, DNS, and timeout errors share free-text `error_summary`.
   - *Required Change:* Persist deterministic `error_code` (`SSL_ERROR`, `DNS_ERROR`, `TIMEOUT`, `ROBOTS_BLOCKED`, `HTTP_BLOCKED`) in `enrichment_errors` / `business_overview`.
   - *Files:* `app/core/error_classifier.py`, `app/agent.py`, `app/api/schemas.py`.
   - *Tests:* `tests/test_operational_reliability.py`.
   - *Risk:* Low.
5. **Task 5 (P2): Controlled Backfill / Re-Enrichment of Existing `1,102` Profiles**
   - *Problem:* `0 / 1,102` existing `is_latest` profiles have `team_verification_status` persisted.
   - *Dependencies:* Tasks 1–3 complete.
   - *Required Change:* Run controlled batch re-enrichment or metadata backfill script under operator supervision.
   - *Risk:* Medium (network/crawl time; run in bounded batches).
