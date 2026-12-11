-- Migration 004: Persistence Integrity, Fencing, Monotonic Profiles, and Child Tables
-- Database: PostgreSQL 14+ compatible
-- Applies to: website_intel schema

SET lock_timeout = '15s';

-- ============================================================================
-- 1. DETERMINISTIC TABLE LOCKING (Deadlock Prevention Hierarchy)
-- ============================================================================
LOCK TABLE website_intel.enrichment_jobs IN SHARE ROW EXCLUSIVE MODE;
LOCK TABLE website_intel.company_profiles IN SHARE ROW EXCLUSIVE MODE;
LOCK TABLE website_intel.crawled_pages IN ACCESS EXCLUSIVE MODE;
LOCK TABLE website_intel.technology_stacks IN ACCESS EXCLUSIVE MODE;

-- ============================================================================
-- 2. PREFLIGHT ASSERTIONS
-- ============================================================================
DO $$
BEGIN
    IF current_setting('server_version_num')::INT < 140000 THEN
        RAISE EXCEPTION 'MIGRATION_PRECONDITION_FAILED: PostgreSQL 14+ required';
    END IF;

    -- Preflight check for unknown job statuses
    IF EXISTS (
        SELECT 1 FROM website_intel.enrichment_jobs 
        WHERE status NOT IN ('PENDING', 'RUNNING', 'QUEUED_FORCED', 'COMPLETED', 'FAILED')
    ) THEN
        RAISE EXCEPTION 'MIGRATION_PRECONDITION_FAILED: enrichment_jobs contains invalid status values';
    END IF;
END $$;

-- ============================================================================
-- 3. UTILITY FUNCTIONS: 128-BIT UUID FOLDING TO SIGNED 64-BIT INTEGER
-- ============================================================================
CREATE OR REPLACE FUNCTION website_intel.fn_uuid_to_lock_key(p_uuid UUID) 
RETURNS BIGINT AS $$
DECLARE
    v_hex TEXT;
BEGIN
    IF p_uuid IS NULL THEN
        RAISE EXCEPTION 'LOCK_KEY_ERROR: UUID cannot be null' USING ERRCODE = '22023';
    END IF;
    v_hex := replace(p_uuid::TEXT, '-', '');
    RETURN (
        ('x' || substr(v_hex, 1, 16))::bit(64) # 
        ('x' || substr(v_hex, 17, 16))::bit(64)
    )::bigint;
END;
$$ LANGUAGE plpgsql IMMUTABLE STRICT;

-- ============================================================================
-- 4. SEQUENCES AND ENRICHMENT_JOBS EVOLUTION
-- ============================================================================
CREATE SEQUENCE IF NOT EXISTS website_intel.enrichment_request_seq START WITH 1 INCREMENT BY 1;

ALTER TABLE website_intel.enrichment_jobs
    ADD COLUMN IF NOT EXISTS exhibitor_id UUID NULL REFERENCES exhibitor_scraper.exhibitors(id) ON DELETE RESTRICT,
    ADD COLUMN IF NOT EXISTS request_type VARCHAR(20) NOT NULL DEFAULT 'NORMAL' CHECK (request_type IN ('NORMAL', 'FORCED')),
    ADD COLUMN IF NOT EXISTS target_url TEXT NULL,
    ADD COLUMN IF NOT EXISTS canonical_origin TEXT NULL,
    ADD COLUMN IF NOT EXISTS request_sequence BIGINT NULL,
    ADD COLUMN IF NOT EXISTS parent_job_id UUID NULL REFERENCES website_intel.enrichment_jobs(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS worker_id VARCHAR(100) NULL,
    ADD COLUMN IF NOT EXISTS lease_token UUID NULL,
    ADD COLUMN IF NOT EXISTS lease_expires_at TIMESTAMPTZ NULL,
    ADD COLUMN IF NOT EXISTS last_heartbeat_at TIMESTAMPTZ NULL,
    ADD COLUMN IF NOT EXISTS crawl_started_at TIMESTAMPTZ NULL;

-- Backfill exhibitor_id on single-target historical jobs from company_profiles
UPDATE website_intel.enrichment_jobs ej
SET exhibitor_id = cp.exhibitor_id
FROM website_intel.company_profiles cp
WHERE ej.id = cp.job_id AND ej.total_targets = 1 AND ej.exhibitor_id IS NULL;

-- Backfill request_sequence for historical jobs
UPDATE website_intel.enrichment_jobs
SET request_sequence = nextval('website_intel.enrichment_request_seq')
WHERE request_sequence IS NULL;

ALTER TABLE website_intel.enrichment_jobs
    ALTER COLUMN request_sequence SET NOT NULL,
    ALTER COLUMN request_sequence SET DEFAULT nextval('website_intel.enrichment_request_seq');

-- Check constraint on single-target ownership
ALTER TABLE website_intel.enrichment_jobs
    DROP CONSTRAINT IF EXISTS chk_job_target_ownership;
ALTER TABLE website_intel.enrichment_jobs
    ADD CONSTRAINT chk_job_target_ownership CHECK (
        (total_targets = 1 AND exhibitor_id IS NOT NULL) OR
        (total_targets <> 1 AND exhibitor_id IS NULL)
    );

-- Check constraint on status domain
ALTER TABLE website_intel.enrichment_jobs
    DROP CONSTRAINT IF EXISTS chk_enrichment_jobs_status;
ALTER TABLE website_intel.enrichment_jobs
    ADD CONSTRAINT chk_enrichment_jobs_status 
    CHECK (status IN ('PENDING', 'RUNNING', 'QUEUED_FORCED', 'COMPLETED', 'FAILED'));

-- Generated is_forced column
ALTER TABLE website_intel.enrichment_jobs
    ADD COLUMN IF NOT EXISTS is_forced BOOLEAN GENERATED ALWAYS AS (request_type = 'FORCED') STORED;

-- Active Job Lifecycle Partial Unique Indexes
CREATE UNIQUE INDEX IF NOT EXISTS uq_active_normal_job_per_exhibitor 
    ON website_intel.enrichment_jobs (exhibitor_id) 
    WHERE exhibitor_id IS NOT NULL AND status IN ('PENDING', 'RUNNING');

CREATE UNIQUE INDEX IF NOT EXISTS uq_queued_forced_job_per_exhibitor 
    ON website_intel.enrichment_jobs (exhibitor_id) 
    WHERE exhibitor_id IS NOT NULL AND status = 'QUEUED_FORCED';

-- Subscriber Tracking Table
CREATE TABLE IF NOT EXISTS website_intel.enrichment_subscribers (
    id BIGSERIAL PRIMARY KEY,
    job_id UUID NOT NULL REFERENCES website_intel.enrichment_jobs(id) ON DELETE CASCADE,
    operation_id VARCHAR(100) NOT NULL,
    request_type VARCHAR(20) NOT NULL DEFAULT 'NORMAL' CHECK (request_type IN ('NORMAL', 'FORCED')),
    subscribed_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT uq_subscriber_job_operation UNIQUE (job_id, operation_id)
);

CREATE INDEX IF NOT EXISTS ix_enrichment_subscribers_job_id 
    ON website_intel.enrichment_subscribers(job_id);

-- ============================================================================
-- 5. EXACT ARCHIVE TABLES (Exact Source Match)
-- ============================================================================
CREATE TABLE IF NOT EXISTS website_intel.crawled_pages_historical_archive (
    archive_id BIGSERIAL PRIMARY KEY,
    migration_batch_id UUID NOT NULL,
    original_id BIGINT NOT NULL,
    job_id UUID NULL,
    profile_id UUID NULL,
    url TEXT NOT NULL,
    page_type VARCHAR(64) NULL,
    http_status INT NULL,
    crawl_depth INT NOT NULL DEFAULT 0,
    content_hash VARCHAR(64) NULL,
    raw_content_length_bytes BIGINT NULL,
    extracted_text_snippet TEXT NULL,
    response_time_ms INT NULL,
    crawled_at TIMESTAMPTZ NOT NULL,
    archived_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    archive_reason VARCHAR(100) NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_crawled_pages_archive_batch 
    ON website_intel.crawled_pages_historical_archive(migration_batch_id, original_id);

CREATE TABLE IF NOT EXISTS website_intel.technology_stacks_historical_archive (
    archive_id BIGSERIAL PRIMARY KEY,
    migration_batch_id UUID NOT NULL,
    original_id BIGINT NOT NULL,
    profile_id UUID NOT NULL,
    technology_name VARCHAR(128) NOT NULL,
    category VARCHAR(64) NOT NULL,
    version VARCHAR(64) NULL,
    detection_method VARCHAR(64) NULL,
    evidence_snippet TEXT NULL,
    confidence NUMERIC(3, 2) NOT NULL DEFAULT 1.0,
    evidence_history JSONB NOT NULL DEFAULT '[]'::jsonb,
    detected_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    archived_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    archive_reason VARCHAR(100) NOT NULL
);

CREATE INDEX IF NOT EXISTS ix_tech_stacks_archive_batch 
    ON website_intel.technology_stacks_historical_archive(migration_batch_id, original_id);

-- ============================================================================
-- 6. CRAWLED_PAGES RECONCILIATION & SAFE ARCHIVE DEDUPLICATION
-- ============================================================================
-- Step 0: Ensure job_id column exists before backfilling
ALTER TABLE website_intel.crawled_pages 
    ADD COLUMN IF NOT EXISTS job_id UUID NULL REFERENCES website_intel.enrichment_jobs(id) ON DELETE CASCADE;

-- Step A: Backfill job_id from profiles
UPDATE website_intel.crawled_pages cp
SET job_id = p.job_id
FROM website_intel.company_profiles p
WHERE cp.profile_id = p.id AND cp.job_id IS NULL;

-- Step B: Archive and purge legacy orphans lacking job_id
DO $$
DECLARE
    v_orphan_batch UUID := gen_random_uuid();
    v_orphan_count INT;
BEGIN
    CREATE TEMP TABLE tmp_orphans ON COMMIT DROP AS
    SELECT id FROM website_intel.crawled_pages WHERE job_id IS NULL;

    SELECT COUNT(*) INTO v_orphan_count FROM tmp_orphans;
    IF v_orphan_count > 0 THEN
        INSERT INTO website_intel.crawled_pages_historical_archive (
            migration_batch_id, original_id, job_id, profile_id, url, page_type,
            http_status, crawl_depth, content_hash, raw_content_length_bytes,
            extracted_text_snippet, response_time_ms, crawled_at, archive_reason
        )
        SELECT 
            v_orphan_batch, cp.id, cp.job_id, cp.profile_id, cp.url, cp.page_type,
            cp.http_status, cp.crawl_depth, cp.content_hash, cp.raw_content_length_bytes,
            cp.extracted_text_snippet, cp.response_time_ms, cp.crawled_at, 'MIGRATION_004_ORPHAN_ARCHIVE'
        FROM website_intel.crawled_pages cp
        JOIN tmp_orphans o ON cp.id = o.id;

        IF (SELECT COUNT(*) FROM website_intel.crawled_pages_historical_archive WHERE migration_batch_id = v_orphan_batch) <> v_orphan_count THEN
            RAISE EXCEPTION 'MIGRATION_ARCHIVE_ERROR: Orphan archive count mismatch';
        END IF;

        DELETE FROM website_intel.crawled_pages cp USING tmp_orphans o WHERE cp.id = o.id;
    END IF;
END $$;

-- Enforce job_id NOT NULL and profile_id NULLABLE
ALTER TABLE website_intel.crawled_pages 
    ALTER COLUMN profile_id DROP NOT NULL,
    ALTER COLUMN job_id SET NOT NULL;

-- Step C: Deduplicate historical (job_id, url) duplicates into archive
DO $$
DECLARE
    v_dedup_batch UUID := gen_random_uuid();
    v_cand_count INT;
BEGIN
    CREATE TEMP TABLE tmp_page_dups ON COMMIT DROP AS
    SELECT id FROM (
        SELECT id, ROW_NUMBER() OVER (
            PARTITION BY job_id, url 
            ORDER BY crawled_at DESC, id DESC
        ) AS rn
        FROM website_intel.crawled_pages
    ) r WHERE r.rn > 1;

    SELECT COUNT(*) INTO v_cand_count FROM tmp_page_dups;

    IF v_cand_count > 0 THEN
        IF EXISTS (
            SELECT 1 
            FROM tmp_page_dups d
            JOIN website_intel.crawled_pages cp ON d.id = cp.id
            JOIN website_intel.crawled_pages_historical_archive a ON cp.id = a.original_id
            WHERE cp.job_id IS DISTINCT FROM a.job_id
               OR cp.profile_id IS DISTINCT FROM a.profile_id
               OR cp.url IS DISTINCT FROM a.url
               OR cp.http_status IS DISTINCT FROM a.http_status
               OR cp.content_hash IS DISTINCT FROM a.content_hash
               OR cp.crawled_at IS DISTINCT FROM a.crawled_at
        ) THEN
            RAISE EXCEPTION 'MIGRATION_ARCHIVE_CONFLICT: Page duplicate conflicts with existing archive';
        END IF;

        INSERT INTO website_intel.crawled_pages_historical_archive (
            migration_batch_id, original_id, job_id, profile_id, url, page_type,
            http_status, crawl_depth, content_hash, raw_content_length_bytes,
            extracted_text_snippet, response_time_ms, crawled_at, archive_reason
        )
        SELECT 
            v_dedup_batch, cp.id, cp.job_id, cp.profile_id, cp.url, cp.page_type,
            cp.http_status, cp.crawl_depth, cp.content_hash, cp.raw_content_length_bytes,
            cp.extracted_text_snippet, cp.response_time_ms, cp.crawled_at, 'MIGRATION_004_JOB_URL_DEDUP'
        FROM website_intel.crawled_pages cp
        JOIN tmp_page_dups d ON cp.id = d.id;

        IF EXISTS (
            (SELECT id FROM tmp_page_dups EXCEPT SELECT original_id FROM website_intel.crawled_pages_historical_archive WHERE migration_batch_id = v_dedup_batch)
            UNION ALL
            (SELECT original_id FROM website_intel.crawled_pages_historical_archive WHERE migration_batch_id = v_dedup_batch EXCEPT SELECT id FROM tmp_page_dups)
        ) THEN
            RAISE EXCEPTION 'MIGRATION_ARCHIVE_SET_ERROR: Page duplicates ID set mismatch';
        END IF;

        DELETE FROM website_intel.crawled_pages cp USING tmp_page_dups d WHERE cp.id = d.id;
    END IF;
END $$;

ALTER TABLE website_intel.crawled_pages DROP CONSTRAINT IF EXISTS uq_crawled_pages_profile_url;
ALTER TABLE website_intel.crawled_pages ADD CONSTRAINT uq_crawled_pages_job_url UNIQUE (job_id, url);

-- ============================================================================
-- 7. COMPANY_PROFILES EVOLUTION
-- ============================================================================
ALTER TABLE website_intel.company_profiles
    ADD COLUMN IF NOT EXISTS request_sequence BIGINT NULL,
    ADD COLUMN IF NOT EXISTS declared_name VARCHAR(255) NULL,
    ADD COLUMN IF NOT EXISTS legal_name VARCHAR(255) NULL,
    ADD COLUMN IF NOT EXISTS geographic_scope VARCHAR(100) NULL;

UPDATE website_intel.company_profiles cp
SET request_sequence = ej.request_sequence
FROM website_intel.enrichment_jobs ej
WHERE cp.job_id = ej.id AND cp.request_sequence IS NULL;

UPDATE website_intel.company_profiles
SET request_sequence = nextval('website_intel.enrichment_request_seq')
WHERE request_sequence IS NULL;

ALTER TABLE website_intel.company_profiles
    ALTER COLUMN request_sequence SET NOT NULL;

-- Enforce (exhibitor_id, request_sequence) uniqueness
ALTER TABLE website_intel.company_profiles
    DROP CONSTRAINT IF EXISTS uq_company_profiles_exhibitor_sequence;
ALTER TABLE website_intel.company_profiles
    ADD CONSTRAINT uq_company_profiles_exhibitor_sequence 
    UNIQUE (exhibitor_id, request_sequence);

-- Consolidate latest profile partial unique index (retaining canonical uq_company_profiles_latest from Migration 001)
DROP INDEX IF EXISTS website_intel.uq_company_profiles_one_latest_per_exhibitor;
CREATE UNIQUE INDEX IF NOT EXISTS uq_company_profiles_latest 
    ON website_intel.company_profiles (exhibitor_id) 
    WHERE is_latest = true;

-- ============================================================================
-- 8. TECHNOLOGY_STACKS EVOLUTION & DEDUPLICATION
-- ============================================================================
ALTER TABLE website_intel.technology_stacks
    ADD COLUMN IF NOT EXISTS evidence_history JSONB NOT NULL DEFAULT '[]'::jsonb;

DO $$
DECLARE
    v_tech_batch UUID := gen_random_uuid();
    v_cand_count INT;
BEGIN
    CREATE TEMP TABLE tmp_tech_dups ON COMMIT DROP AS
    SELECT id FROM (
        SELECT id, ROW_NUMBER() OVER (
            PARTITION BY profile_id, technology_name 
            ORDER BY confidence DESC, detected_at DESC, id DESC
        ) AS rn
        FROM website_intel.technology_stacks
    ) r WHERE r.rn > 1;

    SELECT COUNT(*) INTO v_cand_count FROM tmp_tech_dups;

    IF v_cand_count > 0 THEN
        INSERT INTO website_intel.technology_stacks_historical_archive (
            migration_batch_id, original_id, profile_id, technology_name, category,
            version, detection_method, evidence_snippet, confidence, evidence_history,
            detected_at, archive_reason
        )
        SELECT 
            v_tech_batch, ts.id, ts.profile_id, ts.technology_name, ts.category,
            ts.version, ts.detection_method, ts.evidence_snippet, ts.confidence, ts.evidence_history,
            ts.detected_at, 'MIGRATION_004_PROFILE_TECH_DEDUP'
        FROM website_intel.technology_stacks ts
        JOIN tmp_tech_dups d ON ts.id = d.id;

        IF EXISTS (
            (SELECT id FROM tmp_tech_dups EXCEPT SELECT original_id FROM website_intel.technology_stacks_historical_archive WHERE migration_batch_id = v_tech_batch)
            UNION ALL
            (SELECT original_id FROM website_intel.technology_stacks_historical_archive WHERE migration_batch_id = v_tech_batch EXCEPT SELECT id FROM tmp_tech_dups)
        ) THEN
            RAISE EXCEPTION 'MIGRATION_ARCHIVE_SET_ERROR: Tech duplicates ID set mismatch';
        END IF;

        DELETE FROM website_intel.technology_stacks ts USING tmp_tech_dups d WHERE ts.id = d.id;
    END IF;
END $$;

ALTER TABLE website_intel.technology_stacks DROP CONSTRAINT IF EXISTS uq_technology_stacks_profile_tech;
ALTER TABLE website_intel.technology_stacks ADD CONSTRAINT uq_technology_stacks_profile_tech UNIQUE (profile_id, technology_name);

-- ============================================================================
-- 9. CHILD TABLES CREATION
-- ============================================================================
CREATE TABLE IF NOT EXISTS website_intel.company_industries (
    id BIGSERIAL PRIMARY KEY,
    profile_id UUID NOT NULL REFERENCES website_intel.company_profiles(id) ON DELETE CASCADE,
    vertical_id VARCHAR(20) NOT NULL,
    vertical_name VARCHAR(150) NOT NULL,
    classification_type VARCHAR(20) NOT NULL CHECK (classification_type IN ('PRIMARY', 'SECONDARY')),
    is_primary BOOLEAN NOT NULL,
    confidence_score NUMERIC(3,2) NOT NULL,
    evidence_history JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT uq_company_industries_profile_vertical UNIQUE (profile_id, vertical_id)
);

CREATE INDEX IF NOT EXISTS ix_company_industries_profile_id ON website_intel.company_industries(profile_id);

CREATE TABLE IF NOT EXISTS website_intel.company_products (
    id BIGSERIAL PRIMARY KEY,
    profile_id UUID NOT NULL REFERENCES website_intel.company_profiles(id) ON DELETE CASCADE,
    product_name VARCHAR(255) NOT NULL,
    offering_type VARCHAR(20) NOT NULL CHECK (offering_type IN ('PRODUCT', 'SERVICE', 'SOLUTION', 'UNCLASSIFIED')),
    ownership VARCHAR(30) NOT NULL DEFAULT 'AMBIGUOUS_OWNERSHIP',
    description TEXT NULL,
    category VARCHAR(200) NULL,
    sku VARCHAR(100) NULL,
    confidence_score NUMERIC(3,2) NOT NULL DEFAULT 0.80,
    evidence_history JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT uq_company_products_profile_name_type UNIQUE (profile_id, product_name, offering_type)
);

CREATE INDEX IF NOT EXISTS ix_company_products_profile_id ON website_intel.company_products(profile_id);

CREATE TABLE IF NOT EXISTS website_intel.company_contacts (
    id BIGSERIAL PRIMARY KEY,
    profile_id UUID NOT NULL REFERENCES website_intel.company_profiles(id) ON DELETE CASCADE,
    contact_type VARCHAR(20) NOT NULL CHECK (contact_type IN ('EMAIL', 'PHONE', 'SOCIAL')),
    contact_value VARCHAR(500) NOT NULL,
    sub_type VARCHAR(50) NULL,
    confidence_score NUMERIC(3,2) NOT NULL DEFAULT 0.80,
    is_contact_page BOOLEAN NOT NULL DEFAULT FALSE,
    evidence_history JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT uq_company_contacts_profile_type_val UNIQUE (profile_id, contact_type, contact_value)
);

CREATE INDEX IF NOT EXISTS ix_company_contacts_profile_id ON website_intel.company_contacts(profile_id);

CREATE TABLE IF NOT EXISTS website_intel.company_locations (
    id BIGSERIAL PRIMARY KEY,
    profile_id UUID NOT NULL REFERENCES website_intel.company_profiles(id) ON DELETE CASCADE,
    location_type VARCHAR(50) NOT NULL DEFAULT 'OFFICE',
    raw_address TEXT NOT NULL,
    street_address TEXT NULL,
    city VARCHAR(100) NULL,
    region VARCHAR(100) NULL,
    postal_code VARCHAR(50) NULL,
    country VARCHAR(100) NULL,
    confidence_score NUMERIC(3,2) NOT NULL DEFAULT 0.80,
    evidence_history JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    CONSTRAINT uq_company_locations_profile_address UNIQUE (profile_id, raw_address)
);

CREATE INDEX IF NOT EXISTS ix_company_locations_profile_id ON website_intel.company_locations(profile_id);

-- ============================================================================
-- 10. RUNTIME APPLICATION ROLE GRANTS (Least Privilege)
-- ============================================================================
-- Scoped DELETE privilege granted strictly on child snapshot tables for synchronization
GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE 
    website_intel.company_industries,
    website_intel.company_products,
    website_intel.company_contacts,
    website_intel.company_locations
TO website_intel_app;

-- Operational permissions on subscriber tracking
GRANT SELECT, INSERT, UPDATE ON TABLE 
    website_intel.enrichment_subscribers
TO website_intel_app;

-- Runtime sequence usage for request sequencing
GRANT USAGE, SELECT ON SEQUENCE 
    website_intel.enrichment_request_seq
TO website_intel_app;

-- Execution privilege on lock folding utility
GRANT EXECUTE ON FUNCTION 
    website_intel.fn_uuid_to_lock_key(UUID)
TO website_intel_app;

