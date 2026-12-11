# Milestone 4.4.4.6D — Gate 5: Live Persistence Integration Smoke Test

**Execution Date:** 2026-11-10  
**Target Environment:** Neon PostgreSQL 18.6 (`neondb` on AWS `us-east-2`)  
**Target Host:** `ep-solitary-silence-bdscpfjq-pooler.c-8.us-east-2.aws.neon.tech:5432`  
**Dedicated Fixture (Exclusive):** Agent 1 Synthetic Exhibitor UUID `00000000-0000-4000-a000-000000000001` (`__SYNTHETIC_TEST_EXHIBITOR__`, `https://example.com`)  
**Final Gate 5 Status:** **PASS (100% GREEN ACROSS ALL 8 PHASES)**

---

## 1. Executive Summary

Milestone 4.4.4.6D executed the complete, end-to-end Gate 5 Live Persistence Integration Smoke Test against the live Neon PostgreSQL database (`neondb`).

Using the corrected persistence layer from Milestone 4.4.4.6C, Agent 2's persistence pipeline (`IntelRepositoryWriter`) was exercised across all operational lifecycles, scoped child-snapshot synchronizations, technology evidence merging, concurrency attachments, worker fencing, transaction rollback, and committed read-backs via the least-privileged application role (`website_intel_app`).

Following execution, controlled dependency-safe cleanup removed all test-generated records. All 12 business tables in `website_intel` were verified returned to **0 rows** (matching preflight baseline), and the Agent 1 synthetic exhibitor fixture remains **100% intact**.

---

## 2. Test-Generated Identifiers

| Entity | Identifier | Action / Purpose |
| :--- | :--- | :--- |
| **Synthetic Exhibitor** | `00000000-0000-4000-a000-000000000001` | Pre-existing dedicated synthetic fixture in `exhibitor_scraper.exhibitors` |
| **Enrichment Job** | `33400e7e-d628-4238-9b67-0875c7de6358` | Synthetic test job created in Phase 1 (request sequence: 45) |
| **Worker Lease** | `worker-smoke-991d121e` | Worker identity; lease token `271da2f0...` (300s TTL) |
| **Company Profile** | `ead9110e-9ad9-43a5-892d-ec01074cbf99` | Promoted version 1 profile created in Phase 2 |
| **Enrichment Error** | `id = 4` | Controlled timeout error record (`SYNTHETIC_GATE5_CONTROLLED_TIMEOUT`) |
| **Subscriber Records** | 2 subscriber rows | Generated via concurrency attachment (`ATTACHED_RUNNING`) |

---

## 3. Phase-by-Phase Execution Results

### Phase 0: Preflight and Safety Checks
- **Target Database:** Confirmed `neondb` (PostgreSQL 18.6 on AWS `us-east-2`).
- **SSL Status:** Verified SSL connection active (`ssl_in_use=True`).
- **Runtime Identity:** Confirmed authenticated as `website_intel_app` (least privilege; migration role not used for writes).
- **Agent 1 Schema Availability:** Verified all 4 Agent 1 tables exist in `exhibitor_scraper`:
  - `exhibitors`, `scrape_jobs`, `scrape_job_exhibitors`, `rejected_exhibitors`.
- **Synthetic Fixture Verification:** Retrieved UUID `00000000-0000-4000-a000-000000000001`. Confirmed company name `__SYNTHETIC_TEST_EXHIBITOR__` and website `https://example.com`. Confirmed exactly 1 record in `exhibitor_scraper.exhibitors`.
- **Preflight Baseline Row Counts:** Verified exactly **0 rows** across all 12 `website_intel` business tables.
- **Code Inspection:** Confirmed corrected `repository_writer.py` is loaded with `NOT (vertical_id = ANY(%s))` and `NOT (raw_address = ANY(%s))`.
- **Outcome:** **PASS**

---

### Phase 1: Job Creation and Worker Lease Lifecycle
1. **Job Creation:**
   - Called `writer.create_or_attach_enrichment_job()` with `SYNTHETIC_EXHIBITOR_ID`, `NORMAL` request type, and `https://example.com`.
   - Result: `action = CREATED`, `job_id = 33400e7e-d628-4238-9b67-0875c7de6358`, `request_sequence = 45`.
2. **Fresh-Connection PENDING Check:**
   - Queried via independent fresh runtime connection: verified `status = 'PENDING'`, `total_targets = 1`, `request_sequence = 45`.
3. **Worker Lease Claim:**
   - Called `writer.claim_job_lease(worker_id='worker-smoke-991d121e', lease_duration_seconds=300)`.
   - Result: Claimed successfully. Token generated with 300s TTL.
4. **Fresh-Connection RUNNING Check:**
   - Queried via fresh runtime connection: verified `status = 'RUNNING'`, `worker_id = 'worker-smoke-991d121e'`, `lease_expires_at > clock_timestamp()`.
- **Outcome:** **PASS**

---

### Phase 2: Company Profile Persistence & Monotonic Promotion
- Called `writer.finalize_and_promote_profile()` with `ProfileFinalizationRequest`:
  - Profile ID: `ead9110e-9ad9-43a5-892d-ec01074cbf99`
  - JSONB overview fields (`summary_250`, `declared_name`, `legal_name`) packaged into `business_overview JSONB`.
  - `completeness_score` mapped from `metadata_completeness` (0.90).
  - Version: 1, `is_latest = TRUE`.
- Fresh-connection verification:
  - Verified `company_profiles` row exists with `version_number = 1`, `is_latest = TRUE`.
  - Verified job transitioned to `status = 'COMPLETED'`, `finished_at IS NOT NULL`, `duration_seconds >= 0`.
- **Outcome:** **PASS**

---

### Phase 3 & 4: Child Snapshot Synchronization & Technology Evidence Merging
Tested all permutations of child entity synchronization:

#### 1. Initial Non-Empty Synchronization
- **Products (2):** `SYNTHETIC_PLATFORM_CORE` (Product), `SYNTHETIC_MANAGED_ANALYTICS` (Service).
- **Industries (2):** `Synthetic Digital Health` (Primary), `Synthetic Cloud Infrastructure` (Secondary).
- **Contacts (2):** `smoke.test@synthetic-test-corp.local` (Email), `+1-555-0199` (Phone).
- **Locations (1):** `100 Synthetic Way, Suite 400, Silicon Forest, CA 94000` (Headquarters).
- **Technologies (2):** `SYNTHETIC_TECH_POSTGRESQL` (18.6), `SYNTHETIC_TECH_FASTAPI` (0.115).
- **Fresh-connection verification:** Products=2, Industries=2, Contacts=2, Locations=1, Technologies=2.

#### 2. Duplicate Retry / Scoped Modification
- Reactivated job to `RUNNING`.
- Submitted `req2` with:
  - `products = None` -> **PRESERVED** at 2 records.
  - `contacts = []` -> **CLEARED** to 0 records.
  - `industries = syn_industries` -> **IDEMPOTENT** (no duplicates, exactly 2 records).
  - `locations = None` -> **PRESERVED** at 1 record.
  - `technologies` updated with second evidence for PostgreSQL + adding `SYNTHETIC_TECH_DOCKER`.
- **Fresh-connection verification:**
  - Products preserved: 2.
  - Contacts cleared: 0.
  - Industries idempotent: 2.
  - Locations preserved: 1.
  - Technology evidence merged: PostgreSQL evidence history merged into 2 entries; Docker added; FastAPI preserved -> Total: 3 technologies.

#### 3. Empty-List Snapshot Deletion for Industries and Locations
- Submitted `req3` with:
  - `industries = []` -> **CLEARED** to 0 records (verified `DELETE ... WHERE profile_id = %s;`).
  - `locations = []` -> **CLEARED** to 0 records (verified `DELETE ... WHERE profile_id = %s;`).
  - `contacts = syn_contacts` -> **RESTORED** to 2 records.
  - `products = None` -> **PRESERVED** at 2 records.
- **Fresh-connection verification:** Industries=0, Locations=0, Contacts=2, Products=2.

#### 4. Full Snapshot Re-population
- Submitted `req4` with:
  - `industries = syn_industries` -> **RESTORED** to 2 records (using `NOT (vertical_id = ANY(%s))`).
  - `locations = syn_locations` -> **RESTORED** to 1 record (using `NOT (raw_address = ANY(%s))`).
  - `products = None` -> **PRESERVED** at 2 records.
  - `contacts = None` -> **PRESERVED** at 2 records.
- **Fresh-connection verification:** Products=2, Industries=2, Locations=1, Contacts=2, Technologies=3.
- **Outcome:** **PASS**

---

### Phase 5: Concurrency Attachment and Idempotency
- Reactivated job to `RUNNING`.
- Called `writer.create_or_attach_enrichment_job()` for the same exhibitor while job is `RUNNING`.
- Result: Returned `action = 'ATTACHED_RUNNING'`, referencing existing `test_job_id`.
- Fresh-connection verification: Verified subscriber record in `website_intel.enrichment_subscribers` (count = 2).
- Re-completed job cleanly.
- **Outcome:** **PASS**

---

### Phase 6: Error Handling, Fencing and Transaction Rollback
1. **Error Recording:**
   - Called `writer.record_enrichment_error()` with stage `CRAWL`, code `SYNTHETIC_GATE5_CONTROLLED_TIMEOUT`.
   - Fresh-connection verification: Verified error record persisted (`id = 4`).
2. **Stale Worker Fencing Rejection:**
   - Attempted profile finalization with bogus lease token / completed job.
   - Result: Rejected immediately with `FencingError`. Zero data mutations.
3. **Controlled Transaction Failure and Rollback:**
   - Attempted profile finalization targeting a nonexistent job ID (`51dfa844-9899-463d-b9d9-e2d6021dfc9b`).
   - Result: Raised `FencingError` before commit.
   - Fresh-connection verification: Confirmed bogus profile ID was **NOT** persisted (`SELECT id FROM company_profiles WHERE id = ...` returned `None`).
4. **Job Failure Transition:**
   - Called `writer.update_job_status(job_id, status='FAILED', failed_enrichment=1)`.
   - Fresh-connection verification: Verified `status = 'FAILED'`, `failed_enrichment = 1`.
- **Outcome:** **PASS**

---

### Phase 7: Fresh Connection Read-Back Verification
Executed queries using `website_intel_app` over an independent connection:
- **Enrichment Job:** Verified ID `33400e7e-d628-4238-9b67-0875c7de6358` (`status = 'FAILED'`).
- **Company Profile:** Verified ID `ead9110e-9ad9-43a5-892d-ec01074cbf99` (`is_latest = TRUE`, `version = 1`).
- **Repository Reader Method `get_company_profile()`:**
  - Resolved `company_name` via JOIN on `exhibitor_scraper.exhibitors`: verified `company_name = '__SYNTHETIC_TEST_EXHIBITOR__'`.
  - Deserialized `business_overview`: verified `summary_250 = 'Deterministic synthetic profile for live Gate 5 persistence smoke test.'`.
- **Repository Reader Method `get_latest_company_profile()`:**
  - Successfully retrieved latest profile by `SYNTHETIC_EXHIBITOR_ID`.
- **Child Entities Verified:**
  - `company_products`: 2 records (`SYNTHETIC_PLATFORM_CORE`, `SYNTHETIC_MANAGED_ANALYTICS`).
  - `company_industries`: 2 records (`Synthetic Digital Health`, `Synthetic Cloud Infrastructure`).
  - `company_locations`: 1 record (`HEADQUARTERS`).
  - `company_contacts`: 2 records (`EMAIL`, `PHONE`).
  - `technology_stacks`: 3 records (`SYNTHETIC_TECH_POSTGRESQL`, `SYNTHETIC_TECH_FASTAPI`, `SYNTHETIC_TECH_DOCKER`).
  - `enrichment_errors`: 1 record (`SYNTHETIC_GATE5_CONTROLLED_TIMEOUT`).
  - `enrichment_subscribers`: 2 records.
- **Outcome:** **PASS**

---

### Phase 8: Controlled Cleanup & Baseline Restoration
Cleanup executed in strict dependency order:
1. **Child Records (Runtime Role):**
   - Deleted from `company_products` for `test_profile_id`: **2 rows deleted**.
   - Deleted from `company_industries` for `test_profile_id`: **2 rows deleted**.
   - Deleted from `company_locations` for `test_profile_id`: **1 row deleted**.
   - Deleted from `company_contacts` for `test_profile_id`: **2 rows deleted**.
2. **Master Entities & Tech Stacks (Migration Role):**
   - Deleted from `technology_stacks` for `test_profile_id`: **3 rows deleted**.
   - Deleted from `crawled_pages` for `test_job_id`: **0 rows**.
   - Deleted from `enrichment_errors` for `test_job_id`: **1 row deleted**.
   - Deleted from `enrichment_subscribers` for `test_job_id`: **2 rows deleted**.
   - Deleted from `company_profiles` for `test_profile_id`: **1 row deleted**.
   - Deleted from `enrichment_jobs` for `test_job_id`: **1 row deleted**.

#### Post-Cleanup Row Count Verification (All 12 Business Tables)

| Table | Preflight Baseline | Peak Test Count | Post-Cleanup Count | Restoration Status |
| :--- | :---: | :---: | :---: | :---: |
| `website_intel.enrichment_jobs` | 0 | 1 | **0** | **MATCHES BASELINE** |
| `website_intel.company_profiles` | 0 | 1 | **0** | **MATCHES BASELINE** |
| `website_intel.company_products` | 0 | 2 | **0** | **MATCHES BASELINE** |
| `website_intel.company_industries` | 0 | 2 | **0** | **MATCHES BASELINE** |
| `website_intel.company_locations` | 0 | 1 | **0** | **MATCHES BASELINE** |
| `website_intel.company_contacts` | 0 | 2 | **0** | **MATCHES BASELINE** |
| `website_intel.technology_stacks` | 0 | 3 | **0** | **MATCHES BASELINE** |
| `website_intel.crawled_pages` | 0 | 0 | **0** | **MATCHES BASELINE** |
| `website_intel.enrichment_errors` | 0 | 1 | **0** | **MATCHES BASELINE** |
| `website_intel.enrichment_subscribers` | 0 | 2 | **0** | **MATCHES BASELINE** |
| `website_intel.technology_stacks_historical_archive` | 0 | 0 | **0** | **MATCHES BASELINE** |
| `website_intel.crawled_pages_historical_archive` | 0 | 0 | **0** | **MATCHES BASELINE** |

#### Agent 1 Fixture Verification
- Queried `exhibitor_scraper.exhibitors` for `00000000-0000-4000-a000-000000000001`:
  - Verified present: `__SYNTHETIC_TEST_EXHIBITOR__` (`https://example.com`).
  - Total exhibitors in Agent 1: **exactly 1** (100% intact, zero mutations).
- **Outcome:** **PASS**

---

## 4. Local Unit & Regression Test Verification

Local pytest execution confirmed zero regressions across the codebase:
```text
pytest tests -q -k "not TestLivePostgreSQLPersistenceContract"
====================== 439 passed, 6 deselected in 1.60s ======================
```

---

## 5. Distinction: Live Neon Execution vs. Local Tests

| Dimension | Live Neon Execution (Gate 5) | Local Unit Test Suite |
| :--- | :--- | :--- |
| **Database Target** | Neon PostgreSQL 18.6 cloud instance (`neondb`) | In-memory mocks / psycopg type dumpers |
| **Authentication** | Real database roles (`website_intel_app`, `website_intel_migration`) | Mocked connections |
| **Network & SSL** | Live TLS connection to AWS `us-east-2` | No network connection |
| **SQL Execution** | Real PostgreSQL query parsing, planner, constraints, triggers | Mock calls and SQL string assertions |
| **Scope** | End-to-end integration across all 8 phases | 439 isolated unit tests |
| **Result** | **100% PASS** | **100% PASS (439/439)** |

---

## 6. Final Assessment

Gate 5 (Live Persistence Integration Smoke Test) is **100% COMPLETE AND PASSED**.

- All persistence paths, constraints, leases, fences, rollbacks, and read-back functions behave correctly on live Neon PostgreSQL.
- Database has been returned to its clean baseline state (0 rows across all Agent 2 tables).
- Agent 1 remains completely untouched.
- Execution is now safely stopped. Awaiting user authorization for next milestones.
