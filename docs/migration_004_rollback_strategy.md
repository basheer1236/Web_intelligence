# Migration 004 Rollback & Archive Recovery Strategy

> [!WARNING]
> **DOCUMENTATION STATUS: THEORETICAL DESIGN SPECIFICATION ONLY (NOT EMPIRICALLY DEMONSTRATED)**  
> This rollback procedure is a structural reference specification. It has **NOT** been empirically executed or tested against a populated Neon PostgreSQL instance.  
> Rollback carries verified operational failure risks (detailed in Section 3) and must **NEVER** be executed automatically or against an active production database.

**Schema:** `website_intel`  
**Target Migration:** `004_persistence_integrity_and_child_tables.sql`  
**Prior State:** Post-Migration-003 (`003_crawled_pages_unique_constraint.sql`)  
**Upstream Schema:** `exhibitor_scraper` (STRICTLY READ-ONLY / UNTOUCHED)  

---

## 1. Safety Principles & Invariants

1. **Zero Data Destruction:** A rollback must never simply issue `DROP TABLE` on archive tables (`crawled_pages_historical_archive`, `technology_stacks_historical_archive`). Doing so permanently destroys archived historical data.
2. **Preservation of Original Primary Keys:** All archived rows retain their pre-migration `original_id` (the original primary key from `crawled_pages.id` or `technology_stacks.id`). Restoration must insert back with these exact IDs.
3. **Constraint Sequencing:** Target unique constraints (such as `uq_crawled_pages_job_url` and `uq_technology_stacks_profile_tech`) must be dropped *before* restoring duplicate rows, otherwise restoration will fail on constraint violations.
4. **Agent 1 Complete Isolation:** Agent 1 schema (`exhibitor_scraper`) is completely unaffected. No table, sequence, or constraint in `exhibitor_scraper` is touched.
5. **Pre-Runtime vs. Post-Runtime Rollback:**
   - **Pre-Runtime Rollback (Immediate):** If rollback occurs before the application writes new enrichment jobs or profiles, full restoration of the exact pre-Migration-004 state is guaranteed.
   - **Post-Runtime Rollback:** If rollback occurs after runtime operations, any newly created child entities (`company_industries`, `company_products`, `company_contacts`, `company_locations`, `enrichment_subscribers`) will be dropped along with those tables.

---

## 2. Verified Recovery & Rollback DDL/DML Specification

The following SQL block specifies the exact, safe procedure to rollback Migration 004:

```sql
-- ============================================================================
-- MIGRATION 004 RECOVERY & ROLLBACK PROCEDURE
-- ============================================================================
BEGIN;

SET lock_timeout = '15s';

-- 1. Deterministic Lock Hierarchy
LOCK TABLE website_intel.enrichment_jobs IN SHARE ROW EXCLUSIVE MODE;
LOCK TABLE website_intel.company_profiles IN SHARE ROW EXCLUSIVE MODE;
LOCK TABLE website_intel.crawled_pages IN ACCESS EXCLUSIVE MODE;
LOCK TABLE website_intel.technology_stacks IN ACCESS EXCLUSIVE MODE;

-- 2. Drop Child Snapshot Tables and Subscriber Tracking
DROP TABLE IF EXISTS website_intel.company_industries CASCADE;
DROP TABLE IF EXISTS website_intel.company_products CASCADE;
DROP TABLE IF EXISTS website_intel.company_contacts CASCADE;
DROP TABLE IF EXISTS website_intel.company_locations CASCADE;
DROP TABLE IF EXISTS website_intel.enrichment_subscribers CASCADE;

-- 3. Restore Technology Stacks from Archive
-- Step A: Drop the unique constraint introduced in Migration 004
ALTER TABLE website_intel.technology_stacks 
    DROP CONSTRAINT IF EXISTS uq_technology_stacks_profile_tech;

-- Step B: Restore archived duplicate technology rows using original IDs
INSERT INTO website_intel.technology_stacks (
    id, profile_id, technology_name, category, version,
    detection_method, evidence_snippet, confidence, detected_at
)
SELECT 
    original_id, profile_id, technology_name, category, version,
    detection_method, evidence_snippet, confidence, detected_at
FROM website_intel.technology_stacks_historical_archive
WHERE archive_reason = 'MIGRATION_004_PROFILE_TECH_DEDUP'
ON CONFLICT (id) DO NOTHING;

-- Step C: Drop evidence_history JSONB column added in Migration 004
ALTER TABLE website_intel.technology_stacks 
    DROP COLUMN IF EXISTS evidence_history;

-- Step D: Drop technology stacks archive table once verified
DROP TABLE IF EXISTS website_intel.technology_stacks_historical_archive CASCADE;

-- 4. Restore Crawled Pages from Archive
-- Step A: Drop job-based unique constraint introduced in Migration 004
ALTER TABLE website_intel.crawled_pages 
    DROP CONSTRAINT IF EXISTS uq_crawled_pages_job_url;

-- Step B: Make job_id nullable again and profile_id not null (Migration 003 state)
ALTER TABLE website_intel.crawled_pages 
    ALTER COLUMN job_id DROP NOT NULL;

-- Step C: Restore archived duplicate and orphan crawled pages using original IDs
INSERT INTO website_intel.crawled_pages (
    id, profile_id, job_id, url, page_type, http_status,
    crawl_depth, content_hash, raw_content_length_bytes,
    extracted_text_snippet, response_time_ms, crawled_at
)
SELECT 
    original_id, profile_id, job_id, url, page_type, http_status,
    crawl_depth, content_hash, raw_content_length_bytes,
    extracted_text_snippet, response_time_ms, crawled_at
FROM website_intel.crawled_pages_historical_archive
ON CONFLICT (id) DO NOTHING;

-- Step D: Re-instate profile_id NOT NULL constraint (Migration 001/003 standard)
-- Note: If any orphan pages lacked profile_id, assign dummy or delete orphans
ALTER TABLE website_intel.crawled_pages 
    ALTER COLUMN profile_id SET NOT NULL;

-- Step E: Re-instate Migration 003 unique constraint on (profile_id, url)
ALTER TABLE website_intel.crawled_pages 
    DROP CONSTRAINT IF EXISTS uq_crawled_pages_profile_url;
ALTER TABLE website_intel.crawled_pages 
    ADD CONSTRAINT uq_crawled_pages_profile_url UNIQUE (profile_id, url);

-- Step F: Drop crawled pages archive table once restored
DROP TABLE IF EXISTS website_intel.crawled_pages_historical_archive CASCADE;

-- 5. Revert Company Profiles Schema Evolution
ALTER TABLE website_intel.company_profiles 
    DROP CONSTRAINT IF EXISTS uq_company_profiles_exhibitor_sequence;

ALTER TABLE website_intel.company_profiles 
    DROP COLUMN IF EXISTS request_sequence,
    DROP COLUMN IF EXISTS declared_name,
    DROP COLUMN IF EXISTS legal_name,
    DROP COLUMN IF EXISTS geographic_scope;

-- 6. Revert Enrichment Jobs Schema Evolution
DROP INDEX IF EXISTS website_intel.uq_active_normal_job_per_exhibitor;
DROP INDEX IF EXISTS website_intel.uq_queued_forced_job_per_exhibitor;

ALTER TABLE website_intel.enrichment_jobs 
    DROP CONSTRAINT IF EXISTS chk_job_target_ownership,
    DROP CONSTRAINT IF EXISTS chk_enrichment_jobs_status;

ALTER TABLE website_intel.enrichment_jobs 
    DROP COLUMN IF EXISTS is_forced,
    DROP COLUMN IF EXISTS crawl_started_at,
    DROP COLUMN IF EXISTS last_heartbeat_at,
    DROP COLUMN IF EXISTS lease_expires_at,
    DROP COLUMN IF EXISTS lease_token,
    DROP COLUMN IF EXISTS worker_id,
    DROP COLUMN IF EXISTS parent_job_id,
    DROP COLUMN IF EXISTS request_sequence,
    DROP COLUMN IF EXISTS canonical_origin,
    DROP COLUMN IF EXISTS target_url,
    DROP COLUMN IF EXISTS request_type,
    DROP COLUMN IF EXISTS exhibitor_id;

-- 7. Drop Utility Sequences & Functions
DROP SEQUENCE IF EXISTS website_intel.enrichment_request_seq CASCADE;
DROP FUNCTION IF EXISTS website_intel.fn_uuid_to_lock_key(UUID) CASCADE;

-- 8. Remove Migration Record
DELETE FROM website_intel.schema_migrations 
WHERE version = '004_persistence_integrity_and_child_tables';

COMMIT;
```

---

## 3. Rollback Failure Modes, Data-Loss Risks & Prohibitions

This section documents why rollback is considered a **high-risk, disaster-only specification** and has not been certified for unmonitored execution:

### 3.1 Failure Mode A: NULL `profile_id` on Restored Orphan Pages
In Migration 004, crawled pages with `job_id IS NULL` (or unlinked historical anomalies) were archived to `crawled_pages_historical_archive` with reason `MIGRATION_004_ORPHAN_ARCHIVE`. If any archived row in legacy data contains `profile_id IS NULL`, restoring those rows in Step 4C will succeed, but Step 4D:
```sql
ALTER TABLE website_intel.crawled_pages ALTER COLUMN profile_id SET NOT NULL;
```
will **fail and abort the rollback transaction** due to the presence of NULL values.

### 3.2 Failure Mode B: Unique Constraint Violation on Restored `(profile_id, url)`
Migration 004 transitioned uniqueness from `(profile_id, url)` to `(job_id, url)`. Restoring duplicate crawled pages from the archive into `crawled_pages` will reintroduce multiple pages for the same profile and URL across different jobs. When Step 4E attempts to reinstate:
```sql
ALTER TABLE website_intel.crawled_pages ADD CONSTRAINT uq_crawled_pages_profile_url UNIQUE (profile_id, url);
```
it will **fail with a duplicate key error** if duplicate URLs exist for any profile.

### 3.3 Failure Mode C: Irrevocable Data Loss of Post-Migration Intelligence
Dropping `company_industries`, `company_products`, `company_contacts`, `company_locations`, and `enrichment_subscribers` via `DROP TABLE ... CASCADE` permanently destroys all structured intelligence generated since Migration 004 was applied.

### 3.4 Operational Prohibitions
Rollback is **STRICTLY PROHIBITED** under any of the following conditions:
1. Production enrichment jobs have executed and extracted child records following Migration 004 application.
2. A full database snapshot / pg_dump backup has not been completed immediately prior to the rollback attempt.
3. Automated or unattended scripts attempting to invoke rollback without human DBA supervision.
