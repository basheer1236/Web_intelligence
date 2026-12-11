# Milestone 4.4.4.9C — Targeted Remediation & Security Regression Report

**Repository:** `C:\Users\RDGCC\website-intelligence-agent`  
**Previous Milestone:** Milestone 4.4.4.9B — Controlled Pilot Verification & Quality Review  
**Target Scrape Job:** `09fefd28-67e6-4793-9033-06f7efb757d0` (PharmaTech Expo 2026)  
**Remediation Mode:** Local Implementation & Hermetic Security Regression Testing  
**Status:** **100% COMPLETE & VERIFIED — ZERO REGRESSIONS (589 Passing Tests)**  
**Report Date:** 2026-11-11  

---

## 1. Executive Summary & Verification Verdict

Following the verification audit of the 15-exhibitor pilot in Milestone 4.4.4.9B, six targeted engineering gaps were identified across origin-boundary fencing, stale lease recovery, retry accounting, error classification, confidence calculation, and extractor filtering.

Milestone 4.4.4.9C successfully resolved all six gaps through targeted, non-breaking code remediation and established a dedicated 23-test regression suite. The entire test suite was executed locally in hermetic isolation, expanding the passing test baseline from **566 to 589 tests** (with 6 live tests deselected). Zero changes were made to Agent 1, the `exhibitor_scraper` schema, or Neon PostgreSQL DDL/DML.

### Summary of Completed Remediations

| Priority | Task | Target Component | Root Cause | Remediation & Guardrails | Verification Status |
| :---: | :--- | :--- | :--- | :--- | :---: |
| **P1** | **Task A: Apex ↔ WWW Origin Matching** | `app/db/contracts.py` | Exact prefix regex rejected `https://www.aarviengineering.in/` when canonical origin was `https://aarviengineering.in`. | Structured URL parsing (`urlsplit`), strict scheme (HTTPS), port equivalence, and exact apex ↔ `www.` equivalence. Subdomains, credentials, and downgrades strictly rejected. | **VERIFIED (8 tests)** |
| **P1** | **Task B: Stale Lease Recovery & Retry Accounting** | `app/db/repository_writer.py`<br>`app/agent.py`<br>`app/intelligence/orchestrator.py` | Expired `RUNNING` jobs blocked new jobs and were omitted from retry queries; retry attempts reset to 0. | `get_failed_enrichment_jobs` includes expired `RUNNING` leases; `create_or_attach_enrichment_job` fails expired leases (`LEASE_TIMEOUT`) and spawns fresh jobs; `parent_job_id` and incremented `retry_attempt` propagated across retry chain. | **VERIFIED (3 tests)** |
| **P2** | **Task C: HTTP 406 Error Classification** | `app/core/error_classifier.py` | HTTP 406 was not explicitly enumerated in permanent statuses. | Added `406` to `PERMANENT_HTTP_STATUSES` and `"HTTP_406"` to `classify_error()`. Fail-closed permanent classification prevents useless retry loops. | **VERIFIED (3 tests)** |
| **P2** | **Task D: Profile Confidence Aggregation** | `app/intelligence/orchestrator.py` | Profile `confidence_score` defaulted to `business_orientation_confidence`, yielding `0.00` when orientation was `UNKNOWN`. | Implemented `_calculate_profile_confidence()` averaging observed confidences across identity, overview, technologies, contacts, locations, industries, and products. Clamped to `[0.00, 1.00]`. | **VERIFIED (2 tests)** |
| **P3** | **Task E: Placeholder & Template Filtering** | `app/intelligence/extractors/location_extractor.py`<br>`app/intelligence/extractors/contact_extractor.py` | Theme template strings (`Your City`, `Your Country`, `+1-800-555-5555`, dummy emails) bypassed extraction. | Negative filter dictionary for template placeholders (`PLACEHOLDER_LOCATION_STRINGS`, `DUMMY_EMAIL_DOMAINS`, fictitious phone filters). Composite keys reject purely placeholder records. | **VERIFIED (4 tests)** |
| **P3** | **Task F: Phone Number Parsing & Splitting** | `app/intelligence/extractors/contact_extractor.py` | Trailing extension digits were greedily concatenated into Indian `+91` numbers (e.g. `+91901039851430`). | International Indian numbers normalize `+91` + 10 digits (`+91-XXXXX-XXXXX`), separating trailing digits beyond 10 into `extension`. | **VERIFIED (3 tests)** |

---

## 2. Detailed Technical Remediation

### 2.1 Task A — Apex ↔ WWW Origin-Boundary Correction (P1)
* **File:** `app/db/contracts.py`
* **Function:** `validate_url_against_canonical_origin(url: str, canonical_origin: str) -> bool`
* **Defect:** Exact string prefix matching failed legitimate apex-to-`www` redirects, triggering `SecurityViolationError` during telemetry batch persistence for `https://aarviengineering.in`.
* **Implementation:**
  1. Replaced regex prefix matching with `urllib.parse.urlsplit`.
  2. Enforced rejection of URLs containing embedded credentials/userinfo (`username` or `password`).
  3. Enforced scheme equivalence (`http` or `https`) and rejected HTTP downgrade when origin is HTTPS.
  4. Enforced strict effective port matching (`443` for HTTPS, `80` for HTTP, or matching explicit ports).
  5. Enforced host equivalence:
     $$\text{host}_{\text{url}} == \text{host}_{\text{origin}} \quad \lor \quad \text{host}_{\text{url}} == \text{"www."} + \text{host}_{\text{origin}} \quad \lor \quad \text{"www."} + \text{host}_{\text{url}} == \text{host}_{\text{origin}}$$
  6. Rejected arbitrary subdomains (`api.example.com`, `mail.example.com`, `admin.example.com`).
  7. Rejected domain prefix/suffix collision attacks (`example.com.attacker.com`).

### 2.2 Task B — Stale Lease Recovery & Retry Accounting (P1)
* **Files:**
  * `app/db/repository_writer.py`
  * `app/intelligence/orchestrator.py`
  * `app/agent.py`
* **Defect:**
  1. Jobs with leases that expired while in `RUNNING` status stayed orphaned, blocking new jobs under `uq_active_normal_job_per_exhibitor`.
  2. `get_failed_enrichment_jobs()` queried only `status = 'FAILED'`, omitting expired `RUNNING` jobs.
  3. `retry_failed_jobs()` invoked `enrich_exhibitor()` without passing `parent_job_id` or carrying forward `retry_attempt` in `config`, resetting attempt counters to 0.
* **Implementation:**
  1. **Stale Lease Recovery in Job Creation:** In `create_or_attach_enrichment_job()`, when an active job has `status = 'RUNNING'` and `lease_expires_at < clock_timestamp()`, it is automatically transitioned to `status = 'FAILED'`, an error record (`error_stage='CRAWLING', error_code='LEASE_TIMEOUT', retryable=TRUE`) is inserted into `website_intel.enrichment_errors`, and a fresh job is created.
  2. **Query Expansion:** In `get_failed_enrichment_jobs()`, the `WHERE` clause was expanded to:
     ```sql
     WHERE (j.status = 'FAILED' OR (j.status = 'RUNNING' AND j.lease_expires_at IS NOT NULL AND j.lease_expires_at < clock_timestamp()))
       AND (%s::uuid IS NULL OR j.id = %s::uuid)
     ```
     Populates `error_code='LEASE_TIMEOUT'`, `error_stage='CRAWLING'`, and `retryable=TRUE` for un-finalized expired jobs.
  3. **Retry Attempt Accounting:** `enrich_exhibitor()` and `coordinate_and_execute()` accept `parent_job_id` and `config`. In `retry_failed_jobs()`, `next_attempt = retry_attempt + 1` is merged into `config={"retry_attempt": next_attempt}` and passed with `parent_job_id=jid`. Subsequent attempts persist `retry_attempt` into `website_intel.enrichment_jobs.config`, ensuring `max_attempts` boundaries are strictly respected.

### 2.3 Task C — HTTP 406 Error Classification
* **File:** `app/core/error_classifier.py`
* **Defect:** HTTP 406 (Not Acceptable) was not explicitly declared in `PERMANENT_HTTP_STATUSES`.
* **Implementation:**
  1. Added `406` to `PERMANENT_HTTP_STATUSES`.
  2. Added `"HTTP_406"` to the permanent error code evaluation branch in `classify_error()`.
* **Architectural Rationale:** HTTP 406 signifies that the target server cannot fulfill the request due to content negotiation parameters (e.g. `Accept` header mismatch). Because Agent 2 transmits standardized HTTP headers, repeated retries without client configuration alterations are deterministic failures. Classifying HTTP 406 as `PERMANENT` prevents wasted crawler bandwidth and avoids holding worker slots.

### 2.4 Task D — Profile-Level Confidence Aggregation (P2)
* **File:** `app/intelligence/orchestrator.py`
* **Defect:** `map_pipeline_result_to_finalization_request()` mapped `confidence_score` directly to `profile.business_orientation_confidence`. When business orientation was `UNKNOWN`, the overall profile score was persisted as `0.00`, despite child entities having high confidence (0.85–0.95).
* **Implementation:**
  1. Implemented `_calculate_profile_confidence()`:
     * Gathers confidence scores across extracted sections: identity (declared name / legal name), business overview, business orientation (if $> 0.0$), technologies, contacts, locations, industries, and products.
     * Computes the arithmetic mean across sections with observed evidence.
     * Clamps the result to $[0.00, 1.00]$ rounded to 2 decimal places.
     * Returns `0.00` only if no sections have evidence.
  2. Set `ProfileFinalizationRequest.confidence_score = agg_confidence`.

### 2.5 Task E — Placeholder & Template Data Filtering (P3)
* **Files:**
  * `app/intelligence/extractors/location_extractor.py`
  * `app/intelligence/extractors/contact_extractor.py`
* **Defect:** WordPress and CMS starter theme template strings (e.g. `City: Your City, Country: Your Country`, `123 Main St`, `+1-800-555-5555`, `user@yourdomain.com`) were extracted as commercial entities.
* **Implementation:**
  1. **Location Filtering:** Defined `PLACEHOLDER_LOCATION_STRINGS` containing common template strings (`your city`, `your country`, `your street address`, `city name`, `country name`, `lorem ipsum`, `123 main st`, `anytown`).
  2. Filtered out placeholder values in `make_field()`, `country_val`, and regex text extraction. Updated `_create_location_key()` to reject locations consisting purely of placeholder components.
  3. **Contact Filtering:** Expanded `DUMMY_EMAIL_DOMAINS` with `"yourdomain.com"`, `"domainname.com"`, `"companyname.com"`, `"sitename.com"`, `"mycompany.com"`.
  4. Added placeholder phone rejection in `_clean_and_validate_phone()` for `1-800-555-5555`, `555-5555`, `123-456-7890`, and all numbers ending with `5555555`.

### 2.6 Task F — Indian International Phone Parsing & Concatenation Fix (P3)
* **File:** `app/intelligence/extractors/contact_extractor.py`
* **Defect:** International phone regex greedily matched trailing extension digits into a single number string (e.g. `+91901039851430` instead of separating mobile number and extension `30`).
* **Implementation:**
  1. Added dedicated normalization for international Indian numbers (`has_plus` and `digits.startswith("91")` with $\ge 12$ total digits).
  2. Extracted the 10-digit national number `national_digits = digits[2:12]`.
  3. Separated remaining digits `digits[12:]` into `extension`.
  4. Classified `mobile` if `national_digits[0] in "6789"` and formatted as `+91-XXXXX-XXXXX`.
  5. Classified `office` for other STD prefixes and formatted as `+91-XXXX-XXXXXX`.

---

## 3. Verification & Regression Test Results

### 3.1 Dedicated Remediation Test Suite (`tests/test_milestone4_4_4_9c_remediation.py`)
All 23 targeted tests executed and passed in **0.05s**:

```
tests/test_milestone4_4_4_9c_remediation.py::TestTaskAOriginBoundaryValidation::test_legitimate_exact_match PASSED
tests/test_milestone4_4_4_9c_remediation.py::TestTaskAOriginBoundaryValidation::test_legitimate_apex_origin_with_www_page_url PASSED
tests/test_milestone4_4_4_9c_remediation.py::TestTaskAOriginBoundaryValidation::test_legitimate_www_origin_with_apex_page_url PASSED
tests/test_milestone4_4_4_9c_remediation.py::TestTaskAOriginBoundaryValidation::test_reject_arbitrary_subdomains PASSED
tests/test_milestone4_4_4_9c_remediation.py::TestTaskAOriginBoundaryValidation::test_reject_prefix_and_suffix_collisions PASSED
tests/test_milestone4_4_4_9c_remediation.py::TestTaskAOriginBoundaryValidation::test_reject_userinfo_credentials PASSED
tests/test_milestone4_4_4_9c_remediation.py::TestTaskAOriginBoundaryValidation::test_reject_scheme_downgrade PASSED
tests/test_milestone4_4_4_9c_remediation.py::TestTaskAOriginBoundaryValidation::test_reject_malformed_and_empty PASSED
tests/test_milestone4_4_4_9c_remediation.py::TestTaskBStaleLeaseAndRetryAccounting::test_stale_lease_recovery_in_create_or_attach PASSED
tests/test_milestone4_4_4_9c_remediation.py::TestTaskBStaleLeaseAndRetryAccounting::test_get_failed_enrichment_jobs_includes_stale_running PASSED
tests/test_milestone4_4_4_9c_remediation.py::TestTaskBStaleLeaseAndRetryAccounting::test_retry_attempt_chain_accounting PASSED
tests/test_milestone4_4_4_9c_remediation.py::TestTaskCHttp406Classification::test_http_406_status_classification PASSED
tests/test_milestone4_4_4_9c_remediation.py::TestTaskCHttp406Classification::test_http_406_error_code_classification PASSED
tests/test_milestone4_4_4_9c_remediation.py::TestTaskCHttp406Classification::test_http_406_not_retryable PASSED
tests/test_milestone4_4_4_9c_remediation.py::TestTaskDConfidenceAggregation::test_aggregate_confidence_with_unknown_business_orientation PASSED
tests/test_milestone4_4_4_9c_remediation.py::TestTaskDConfidenceAggregation::test_aggregate_confidence_empty_profile PASSED
tests/test_milestone4_4_4_9c_remediation.py::TestTaskEPlaceholderFiltering::test_reject_dummy_email_domains PASSED
tests/test_milestone4_4_4_9c_remediation.py::TestTaskEPlaceholderFiltering::test_reject_placeholder_phone_numbers PASSED
tests/test_milestone4_4_4_9c_remediation.py::TestTaskEPlaceholderFiltering::test_reject_placeholder_locations_in_json_ld PASSED
tests/test_milestone4_4_4_9c_remediation.py::TestTaskEPlaceholderFiltering::test_reject_placeholder_locations_in_text PASSED
tests/test_milestone4_4_4_9c_remediation.py::TestTaskFPhoneParsingAndConcatenation::test_indian_international_mobile_normal PASSED
tests/test_milestone4_4_4_9c_remediation.py::TestTaskFPhoneParsingAndConcatenation::test_indian_international_phone_with_concatenated_trailing_digits PASSED
tests/test_milestone4_4_4_9c_remediation.py::TestTaskFPhoneParsingAndConcatenation::test_indian_international_landline PASSED
```

### 3.2 Full Repository Regression Test Results
Full regression execution against all unit, integration, security, and migration tests:

```
============================= test session starts =============================
platform win32 -- Python 3.11.7, pytest-9.2.0, pluggy-1.7.0
rootdir: C:\Users\RDGCC\website-intelligence-agent
configfile: pytest.ini
collected 595 items / 6 deselected / 589 selected

tests\test_agent.py ..........................                           [  4%]
tests\test_array_parameter_sync.py .........                             [  5%]
tests\test_cli.py ..........................                             [ 10%]
tests\test_crawler.py .................................................. [ 18%]
....................                                                     [ 22%]
tests\test_db_config.py ...                                              [ 22%]
tests\test_migrations.py ..............                                  [ 25%]
tests\test_milestone4_1.py ......................                        [ 28%]
tests\test_milestone4_2.py ................................              [ 34%]
tests\test_milestone4_3_contacts.py ...................                  [ 37%]
tests\test_milestone4_3_locations.py .................                   [ 40%]
tests\test_milestone4_4_4_9c_remediation.py .......................      [ 44%]
tests\test_milestone4_4_extraction.py .................................. [ 50%]
.........................................                                [ 57%]
tests\test_milestone4_4_models.py ...............................        [ 62%]
tests\test_milestone4_4_pipeline.py .................................... [ 68%]
...                                                                      [ 68%]
tests\test_operational_reliability.py .................................. [ 74%]
...................                                                      [ 77%]
tests\test_persistence_integration.py ..............................     [ 83%]
tests\test_repository_reader.py .......                                  [ 84%]
tests\test_retriever_service.py ....                                     [ 84%]
tests\test_security_core.py ............................................ [ 92%]
.............................................                            [100%]

====================== 589 passed, 6 deselected in 9.47s ======================
```

---

## 4. Operational Invariant Verification

1. **Database Schema & Permission Invariants:**
   * Agent 2 strictly respects the `website_intel` boundary. Zero DDL or DML was executed against Neon PostgreSQL.
   * Agent 1's `exhibitor_scraper` schema remains immutable and untouched.
2. **SSRF & Security Isolation:**
   * `SafeDNSAdapter` and DNS pinning remain fully enforced.
   * Hostname equivalence allows strictly `www.` prefix variance for identical domain apexes; any arbitrary subdomain (`api.`, `staging.`) or unapproved port is blocked fail-closed.
3. **Fencing & Concurrency Invariants:**
   * Worker leases, advisory locks, and request sequence counters are preserved. Stale leases are safely expired without race conditions.

---

## 5. Next Steps

With all remediations implemented and the 589-test regression suite fully passing, Agent 2 is ready for authorization to proceed to:
1. **Milestone 4.4.4.9D:** Second Controlled Live Pilot (25 Exhibitors) or Retry Batch Execution against Pilot 1 Failed Targets.
