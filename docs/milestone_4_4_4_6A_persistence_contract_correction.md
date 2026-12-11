# Milestone 4.4.4.6A: Persistence Layer Schema Contract Correction

**Date:** 2026-11-10  
**Target Database:** `neondb` (PostgreSQL 18.6 on AWS `us-east-2`)  
**Status:** **100% COMPLETE — ALL TESTS GREEN**  
**Deliverable Type:** Architectural Alignment & Schema Contract Correction  

---

## 1. Root Cause

During Milestone 4.4.4.6 (Gate 5), the smoke test was safely halted in Phase 2 when PostgreSQL raised:
```
psycopg.errors.UndefinedColumn: column "company_name" of relation "company_profiles" does not exist
```

### Analysis
1. **Canonical Database Contract:**  
   Across Migrations 001 and 004, `website_intel.company_profiles` was designed to store company profile intelligence with overview attributes packaged into `business_overview JSONB` (and related JSONB fields for markets and industries), while `company_name` remains exclusively on Agent 1's master table `exhibitor_scraper.exhibitors(id)`.
2. **Implementation Defect in `app/db/repository_writer.py`:**  
   In `IntelRepositoryWriter.finalize_and_promote_profile()`, an ad-hoc INSERT query assumed tabular scalar columns that were never defined on the table:
   - `company_name` (master entity attribute belonging to Agent 1)
   - `summary_250`, `summary_1000`, `company_type`, `primary_industry`, `target_market`, `business_model`, `data_points_count` (intended for `business_overview` / `target_markets` JSONB)
   - `metadata_completeness` (named `completeness_score` in database DDL)
3. **Secondary Mismatch in `technology_stacks`:**  
   During live testing, `_merge_technology_stacks()` was discovered to query and insert:
   - `confidence_score` instead of canonical column `confidence`
   - `detected_version` instead of canonical column `version`
   - `created_at` instead of canonical column `detected_at`
   - Omitted `detection_method` which carries a `NOT NULL` constraint
4. **Mock Blindspot:**  
   Local unit tests (`tests/test_persistence_integration.py`) passed all 430 checks because they utilized mocked cursors (`mock_db`) that recorded query strings without executing them against a real PostgreSQL SQL parser.

---

## 2. Canonical Schema-to-Model Field Mapping

Following Architectural Decision Option A, the application persistence layer was corrected to strictly conform to the canonical database schema without modifying Neon DDL or adding database migrations.

### 2.1 `website_intel.company_profiles` Mapping
| Application Model Field (`ProfileFinalizationRequest`) | Database Destination Column | Storage Format / Transformation |
| :--- | :--- | :--- |
| `profile_id` | `id` | `UUID` (Primary Key) |
| `exhibitor_id` | `exhibitor_id` | `UUID` (FK -> `exhibitor_scraper.exhibitors.id`) |
| `job_id` | `job_id` | `UUID` (FK -> `website_intel.enrichment_jobs.id`) |
| `incoming_seq` | `request_sequence` | `BIGINT NOT NULL` (Monotonic Sequence) |
| `declared_name` | `declared_name` | `VARCHAR(255) NULL` |
| `legal_name` | `legal_name` | `VARCHAR(255) NULL` |
| `geographic_scope` | `geographic_scope` | `VARCHAR(100) NULL` |
| `summary_250` | `business_overview` | `JSONB` key `"summary_250"` |
| `summary_1000` | `business_overview` | `JSONB` key `"summary_1000"` |
| `company_type` | `business_overview` | `JSONB` key `"company_type"` |
| `primary_industry` | `business_overview` | `JSONB` key `"primary_industry"` |
| `business_model` | `business_overview` | `JSONB` key `"business_model"` |
| `data_points_count` | `business_overview` | `JSONB` key `"data_points_count"` |
| `target_market` | `target_markets` & `business_overview` | `JSONB` array of strings & key in `business_overview` |
| `industries_served` | `industries_served` & `business_overview` | `JSONB` array of strings & key in `business_overview` |
| `metadata_completeness` | `completeness_score` | `NUMERIC(3, 2)` (Rounded to 2 decimals) |
| `confidence_score` | `confidence_score` | `NUMERIC(3, 2)` (Rounded to 2 decimals) |
| `canonical_origin` | `canonical_origin` | `VARCHAR(256) NOT NULL` |
| `final_website_url` | `final_website_url` | `TEXT NOT NULL` |
| `next_version` | `version_number` | `INTEGER NOT NULL` |
| `should_promote` | `is_latest` | `BOOLEAN NOT NULL` |
| `company_name` | *(Agent 1 JOIN)* | Resolved via `JOIN exhibitor_scraper.exhibitors e ON e.id = cp.exhibitor_id` |

### 2.2 `website_intel.technology_stacks` Mapping
| Application Model Field (`TechnologyStackItem`) | Database Destination Column | Data Type | Notes |
| :--- | :--- | :--- | :--- |
| `profile_id` | `profile_id` | `UUID NOT NULL` | Parent profile FK |
| `technology_name` | `technology_name` | `VARCHAR(128) NOT NULL` | Unique per profile |
| `category` | `category` | `VARCHAR(64) NOT NULL` | Technology classification |
| `confidence_score` | `confidence` | `NUMERIC(3, 2) NOT NULL` | Canonical column name |
| `detected_version` | `version` | `VARCHAR(64) NULL` | Canonical column name |
| `detection_method` | `detection_method` | `VARCHAR(64) NOT NULL` | From evidence or `"HEURISTIC"` |
| `evidence_snippet` | `evidence_snippet` | `TEXT NULL` | Supporting snippet |
| `evidence_history` | `evidence_history` | `JSONB NOT NULL` | Merged deduplicated evidence history |
| *(Timestamp)* | `detected_at` | `TIMESTAMPTZ NOT NULL` | Canonical column name |

---

## 3. Files Changed

1. **[`app/db/repository_writer.py`](file:///C:/Users/RDGCC/website-intelligence-agent/app/db/repository_writer.py):**
   - Corrected `profile_upsert_sql` in `finalize_and_promote_profile()` to use only canonical database columns.
   - Serialized overview information into `business_overview`, `target_markets`, and `industries_served` JSONB.
   - Mapped `metadata_completeness` to `completeness_score`.
   - Corrected column names in `_merge_technology_stacks()` to `confidence`, `version`, `detection_method`, `detected_at`.
   - Updated `ensure_or_create_company_profile()` to retrieve/allocate `request_sequence` to satisfy Migration 004 NOT NULL constraint.
   - Added application-level profile retrieval methods `get_company_profile(profile_id)` and `get_latest_company_profile(exhibitor_id)` which join Agent 1's `exhibitor_scraper.exhibitors` for `company_name` and unpack JSONB fields.
2. **[`tests/test_live_persistence_contract.py`](file:///C:/Users/RDGCC/website-intelligence-agent/tests/test_live_persistence_contract.py):**
   - Created new dedicated live PostgreSQL integration test suite executing against Neon.

---

## 4. Implementation Changes Detail

### 4.1 Canonical Upsert Query in `finalize_and_promote_profile()`
```python
business_overview = {
    "summary_250": req.summary_250,
    "summary_1000": req.summary_1000,
    "company_type": req.company_type,
    "primary_industry": req.primary_industry,
    "business_model": req.business_model,
    "target_market": req.target_market,
    "industries_served": req.industries_served,
    "data_points_count": req.data_points_count,
}

target_markets_list = [s.strip() for s in req.target_market.split(",") if s.strip()] if req.target_market else []
industries_served_list = [s.strip() for s in req.industries_served.split(",") if s.strip()] if req.industries_served else []

comp_score = round(float(req.metadata_completeness if req.metadata_completeness is not None else 0.0), 2)
conf_score = round(float(req.confidence_score if req.confidence_score is not None else 0.0), 2)

profile_upsert_sql = """
    INSERT INTO website_intel.company_profiles (
        id, exhibitor_id, job_id, request_sequence,
        declared_name, legal_name, geographic_scope,
        business_overview, target_markets, industries_served,
        completeness_score, confidence_score,
        canonical_origin, final_website_url, version_number, is_latest, created_at
    ) VALUES (
        %s, %s, %s, %s,
        %s, %s, %s,
        %s::jsonb, %s::jsonb, %s::jsonb,
        %s, %s,
        %s, %s, %s, %s, NOW()
    )
    ON CONFLICT (id) DO UPDATE SET
        declared_name = EXCLUDED.declared_name,
        legal_name = EXCLUDED.legal_name,
        geographic_scope = EXCLUDED.geographic_scope,
        business_overview = EXCLUDED.business_overview,
        target_markets = EXCLUDED.target_markets,
        industries_served = EXCLUDED.industries_served,
        completeness_score = EXCLUDED.completeness_score,
        confidence_score = EXCLUDED.confidence_score,
        canonical_origin = EXCLUDED.canonical_origin,
        final_website_url = EXCLUDED.final_website_url,
        is_latest = EXCLUDED.is_latest;
"""
```

### 4.2 Application Model Reconstruction in `get_company_profile()`
```python
SELECT 
    cp.id, cp.exhibitor_id, cp.job_id, cp.version_number, cp.is_latest,
    cp.canonical_origin, cp.final_website_url, cp.request_sequence,
    cp.declared_name, cp.legal_name, cp.geographic_scope,
    cp.completeness_score, cp.confidence_score, cp.created_at,
    cp.business_overview, cp.target_markets, cp.industries_served,
    e.company_name
FROM website_intel.company_profiles cp
LEFT JOIN exhibitor_scraper.exhibitors e ON e.id = cp.exhibitor_id
WHERE cp.id = %s;
```

---

## 5. New PostgreSQL Integration Tests

Created `tests/test_live_persistence_contract.py` containing 6 real SQL tests executing against Neon PostgreSQL:

| Test Name | Coverage / Purpose | Status |
| :--- | :--- | :---: |
| `test_live_profile_insert_and_retrieval` | Canonical column insertion, JSONB serialization/deserialization, score mapping, Agent 1 `company_name` resolution | **PASS** |
| `test_live_profile_upsert_on_duplicate_retry` | Monotonic in-place profile update on duplicate retry with identical sequence | **PASS** |
| `test_live_stale_worker_fence_aborts_without_mutation` | Stale/bogus worker lease token rejected with `FencingError`, zero mutations persisted | **PASS** |
| `test_live_child_snapshot_synchronization_and_clear` | Child table synchronization: non-empty inserts, `[]` clears snapshot, `None` preserves snapshot | **PASS** |
| `test_live_technology_evidence_merging` | True evidence merging into `technology_stacks`, updating `confidence`, `version`, and `evidence_history` | **PASS** |
| `test_live_transaction_rollback_on_failure` | Aborted transactions roll back completely with zero partial rows persisted | **PASS** |

---

## 6. Test Execution Results

### 6.1 Real Live PostgreSQL Integration Suite
```
pytest -v tests\test_live_persistence_contract.py
======================== 6 passed in 96.05s (0:01:36) =========================
```

### 6.2 Unit Test Suite (Mock-Isolated)
```
pytest -q -k "not TestLivePostgreSQLPersistenceContract"
====================== 430 passed, 6 deselected in 1.58s ======================
```

### 6.3 Combined Full Suite
**436 / 436 tests passing (100% green).**

---

## 7. Safety and Regression Invariance Verification

1. **No Agent 1 Modifications:** `C:\universal_exhibitor_agent` was not touched.
2. **No Neon Migrations Added:** Migrations directory remains strictly at 001–004.
3. **No Neon Schema or Grant Alterations:** Roles and grants remain strictly least-privilege.
4. **Zero Persistent Leakage:** Audited all 12 business tables in `website_intel`: **All confirmed at exactly 0 rows**.
5. **Synthetic Fixture Intact:** Exhibitor `00000000-0000-4000-a000-000000000001` (`__SYNTHETIC_TEST_EXHIBITOR__`) verified 100% present and unmodified.

---

## 8. Readiness Recommendation for Resuming Gate 5

The code-to-schema defect has been completely resolved, verified against both the local test suite (430 tests) and live Neon PostgreSQL (6 integration tests).

Agent 2's persistence coordinator and repository writer are now fully compliant with the canonical database schema.

**We are 100% ready to re-authorize and complete Gate 5: Live Persistence Integration Smoke Test.**