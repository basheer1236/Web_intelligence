# AGENT 2 — ARCHITECTURE REFACTOR & DATA FOUNDATION IMPLEMENTATION REPORT

**Project:** Universal Website Intelligence Agent (Agent 2)  
**Repository:** `C:\Users\RDGCC\website-intelligence-agent`  
**Date:** 2026-12-10

---

## 1. Previous Architecture
- HTTP-first crawler (`BoundedWebsiteCrawler`) + selective per-page Playwright fallback (`PlaywrightRenderer`) feeding `BusinessProfilePipeline` -> `IntelPersistenceCoordinator` -> `IntelRepositoryWriter` (`website_intel` PostgreSQL schema) -> `DashboardService` -> FastAPI (`app/api/routes.py`) & UI (`app/static/js/app.js`).
- **Confirmed Gaps Prior to Refactor:**
  1. `IntelRepositoryWriter.finalize_and_promote_profile()` overwrote `business_overview.people` with `[]` on empty re-enrichment (`repository_writer.py:796`).
  2. `CompanyProfileResponse` (`app/api/schemas.py`) omitted `team_verification_status`, `team_verification_reason`, and `team_verification_notes`.
  3. No centralized `DataQualityAssessor` distinguishing `MISSING` vs `UNAVAILABLE` vs `CARRIED_FORWARD` vs `NOT_ATTEMPTED`.
  4. No deterministic CAPTCHA / WAF / anti-bot / standardized technical error codes on `CrawlJobSummary` or `CompanyProfileResponse`.

## 2. New Logical Architecture
```text
Agent 1 (exhibitor_scraper, Read-Only UUID)
  -> ExhibitorReaderRepository -> BoundedWebsiteCrawler (+ detect_access_challenge & PlaywrightRenderer)
  -> CrawlJobSummary (technical_issues) -> BusinessProfilePipeline -> DataQualityAssessor
  -> IntelPersistenceCoordinator -> IntelRepositoryWriter (_merge_people_for_promotion, FOR UPDATE)
  -> CompanyProfileResponse (people + team_verification_* + data_quality + technical_issues + manual_review_reasons)
  -> Agent 3 (Read-Only Consumer)
```

## 3. Components Reused
- `ExhibitorReaderRepository` (`app/db/repository_reader.py`), `SafeSession` / `SafeDNSAdapter` / `url_guardrails.py`, `URLFrontier`, `DeterministicPageClassifier`, `PlaywrightRenderer`, `BusinessProfilePipeline`, `ContactExtractor`, `LeadershipExtractor`, `DashboardService.stream_export` (keyset pagination).

## 4. Components Refactored
- `IntelRepositoryWriter` (`app/db/repository_writer.py`): Added `_merge_people_for_promotion` and carried-forward provenance inside `finalize_and_promote_profile()`.
- `ErrorClassifier` (`app/core/error_classifier.py`) & `BoundedWebsiteCrawler` (`app/crawler/crawler.py`): Added `detect_access_challenge()` and `classify_technical_error_code()` collecting `technical_issues` without bypassing any security control.
- `IntelPersistenceCoordinator` (`app/intelligence/orchestrator.py`): Wired `DataQualityAssessor` and `technical_issues` into `ProfileFinalizationRequest`.
- `CompanyProfileResponse` (`app/api/schemas.py`) & `DashboardService` (`app/api/service.py`): Exposed top-level `team_verification_*`, `data_quality`, `technical_issues`, and `manual_review_reasons`.

## 5. New Modules
- `app/intelligence/quality/__init__.py`
- `app/intelligence/quality/assessor.py` (`DataQualityAssessor`, `FIELD_STATES`, `DATA_GAP_CODES`, `TECHNICAL_ERROR_CODES`)
- `tests/test_architecture_refactor_integrity.py` (5 unit/integration tests)

## 6. Modified Files (Why, What, Requirement, Tests)
1. `app/intelligence/models.py`: Added `verification_state`, `reconfirmed_in_latest_crawl`, `carried_forward`, `last_verified_at`, `original_source_url` to `ExtractedContactPerson` (Stage 1 provenance; `test_architecture_refactor_integrity.py`).
2. `app/intelligence/orchestrator.py`: Serialized provenance fields and computed `DataQualityAssessor.assess()` in `_build_finalization_request()` (Stage 1–2; `test_phase8_persistence_completion.py`, `test_milestone4_4_5_1_resilience.py`).
3. `app/db/repository_writer.py`: Added `_merge_people_for_promotion()` and persisted `data_quality` + `technical_issues` in `business_overview` JSONB (Stage 1 & 4; `test_architecture_refactor_integrity.py` + live PG round-trip).
4. `app/db/contracts.py`: Added `data_quality` and `technical_issues` to `ProfileFinalizationRequest`.
5. `app/core/error_classifier.py`: Added `detect_access_challenge()` and `classify_technical_error_code()` (Stage 3; `test_detect_access_challenge_and_technical_error_codes`).
6. `app/crawler/models.py` & `app/crawler/crawler.py`: Added `technical_issues` to `CrawlJobSummary` and recorded `CAPTCHA_DETECTED`, `ANTI_BOT_DETECTED`, `HTTP_401/403/404/429/5XX`, `ROBOTS_BLOCKED`, `LOGIN_REQUIRED`, `SSL_ERROR`, `DNS_ERROR`, `TIMEOUT`, `REDIRECT_FAILURE`.
7. `app/api/schemas.py` & `app/api/service.py`: Exposed top-level `team_verification_status`, `team_verification_reason`, `team_verification_notes`, `data_quality`, `technical_issues`, and `manual_review_reasons` with legacy fallback (`test_company_profile_response_exposes_top_level_agent3_fields`).
8. `app/static/js/app.js`: Added `Carried Forward (Not Reconfirmed)` badge on carried-forward person cards.

## 7. Database Changes & Normalized People Evaluation
- **Executed Migrations:** **Zero** (additive JSONB keys inside `company_profiles.business_overview` preserve 100% backward compatibility with zero schema risk).
- **Normalized People Tables Evaluation (Section 9.2):** JSONB with `person_id` + `carried_forward` provenance satisfies current Agent 3 read requirements; if future cross-exhibition person analytics or reviewer-edit tables are needed, an additive migration adding `website_intel.company_people`, `website_intel.person_evidence`, and `website_intel.person_observations` (keyed by `exhibitor_id UUID`) should be reviewed and approved separately.

## 8. API Changes & Agent 3 Read-Only Contract
- `GET /api/exhibitors/{exhibitor_id}/profile` (`CompanyProfileResponse`) now exposes top-level `team_verification_status`, `team_verification_reason`, `team_verification_notes`, `data_quality`, `technical_issues`, and `manual_review_reasons` alongside `exhibitor_id`, `people`, `contacts`, `locations`, `products`, `industries`, `technologies`, and `crawled_pages` over loopback `127.0.0.1`.

## 9. Data Migration Details
- No destructive migrations or automatic bulk backfills were executed. Legacy profiles lacking `data_quality` are assessed dynamically on read by `DashboardService.get_exhibitor_profile()`.

## 10. People Preservation Behavior
- Verified in both unit tests and live PostgreSQL (`00000000-0000-4000-a000-000000000001`):
  - Empty re-enrichment carries forward prior verified people for the **exact same `exhibitor_id`** with `carried_forward=True`, `reconfirmed_in_latest_crawl=False`, `verification_state="CARRIED_FORWARD"`, and `team_verification_status="PARTIAL"` (`CARRIED_FORWARD_NOT_RECONFIRMED`).
  - Partial re-enrichment merges newly verified (`VERIFIED`) and carried-forward (`CARRIED_FORWARD`) records without overwriting.

## 11. Provenance Implementation
- Every person carries `source_url`, `source_urls`, `original_source_url`, `last_verified_at`, `extraction_source`, `verification_state`, `reconfirmed_in_latest_crawl`, `carried_forward`, and `evidence_history`.

## 12. Data Quality Implementation
- `DataQualityAssessor.assess()` computes `profile_status`, `completeness_score` vs `verification_confidence`, `field_states` across 10 domains, `missing_fields`, `verification_required`, `data_gaps`, and `manual_review_reasons`.

## 13. Technical Failure Classification
- `detect_access_challenge()` & `classify_technical_error_code()` cover all 15 standardized error codes (`SSL_ERROR`, `DNS_ERROR`, `TIMEOUT`, `ROBOTS_BLOCKED`, `HTTP_401`, `HTTP_403`, `HTTP_404`, `HTTP_429`, `HTTP_5XX`, `CAPTCHA_DETECTED`, `ANTI_BOT_DETECTED`, `LOGIN_REQUIRED`, `INVALID_URL`, `RENDERING_FAILURE`, `UNKNOWN_FAILURE`).

## 14. Security Verification
- All existing SSRF (`url_guardrails.py`), DNS pinning (`SafeDNSAdapter`), Playwright request interception (`validate_browser_request_url`), `robots.txt` compliance, Agent 1 `_assert_read_only`, and loopback `127.0.0.1` bindings remain intact (`test_security_core.py` passed 100%).

## 15. Test Results
- **Full Regression Suite (`pytest tests -q` after final edit):** **796 collected, 796 passed, 0 failed, 0 skipped** in `132.61s` (`0:02:12`).
- **Live PostgreSQL Carry-Forward Check (`validate_phase14_4_1_pg.py`):** V2 empty re-enrichment preserved `Dr. CV Harish` (`latest people_count=1`, `team_verification_status=PARTIAL`, `team_verification_reason=CARRIED_FORWARD_NOT_RECONFIRMED`).

## 16. Known Limitations
- Existing `1,102` historical production `is_latest` profiles in PostgreSQL have not been backfilled in-place (read-time fallback computes `data_quality` dynamically).
- Directory `C:\Users\RDGCC\website-intelligence-agent` is not a Git repository.

## 17. Remaining Work (Requires Separate Operator Approval)
1. Optional controlled backfill / re-enrichment of existing `1,102` profiles.
2. Optional additive normalized `company_people` / `person_evidence` / `person_observations` tables if Agent 3 requires relational SQL joins on people.
3. Optional Git repository initialization for `C:\Users\RDGCC\website-intelligence-agent`.

## 18. Agent 3 Integration Readiness
- **READY** for read-only Agent 3 integration via `GET /api/exhibitors/{exhibitor_id}/profile` and `GET /api/exports`.
