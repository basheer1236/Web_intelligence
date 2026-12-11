-- Migration 001: Initial website_intel schema definition
-- Database: PostgreSQL 14+ compatible
-- Applies to: website_intel schema

CREATE SCHEMA IF NOT EXISTS website_intel;

-- ---------------------------------------------------------------------------
-- Schema Migrations Tracking Table
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS website_intel.schema_migrations (
    version VARCHAR(128) PRIMARY KEY,
    name VARCHAR(256) NOT NULL,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- ---------------------------------------------------------------------------
-- 1. Enrichment Jobs: Tracks operator-triggered runs
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS website_intel.enrichment_jobs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    source_scrape_job_id UUID REFERENCES exhibitor_scraper.scrape_jobs(id) ON DELETE RESTRICT,
    trigger_source VARCHAR(64) NOT NULL DEFAULT 'OPERATOR_CLI',
    total_targets INTEGER NOT NULL DEFAULT 0,
    successfully_enriched INTEGER NOT NULL DEFAULT 0,
    failed_enrichment INTEGER NOT NULL DEFAULT 0,
    duration_seconds NUMERIC(8, 2) NOT NULL DEFAULT 0.0,
    status VARCHAR(32) NOT NULL DEFAULT 'PENDING',
    config JSONB NOT NULL DEFAULT '{}'::jsonb,
    error_summary TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_enrichment_jobs_created_at 
    ON website_intel.enrichment_jobs (created_at DESC);
CREATE INDEX IF NOT EXISTS idx_enrichment_jobs_status 
    ON website_intel.enrichment_jobs (status);

-- ---------------------------------------------------------------------------
-- 2. Company Profiles: Master intelligence snapshot with historical versioning
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS website_intel.company_profiles (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    -- RESTRICT prevents Agent 1 records from being deleted while enrichment data exists
    exhibitor_id UUID NOT NULL REFERENCES exhibitor_scraper.exhibitors(id) ON DELETE RESTRICT,
    -- RESTRICT prevents historical profiles from being accidentally deleted if an enrichment job is removed
    job_id UUID NOT NULL REFERENCES website_intel.enrichment_jobs(id) ON DELETE RESTRICT,
    version_number INTEGER NOT NULL DEFAULT 1,
    is_latest BOOLEAN NOT NULL DEFAULT TRUE,
    canonical_origin VARCHAR(256) NOT NULL,
    final_website_url TEXT NOT NULL,
    business_overview JSONB,
    business_activities JSONB NOT NULL DEFAULT '[]'::jsonb,
    products_services JSONB NOT NULL DEFAULT '[]'::jsonb,
    industries_served JSONB NOT NULL DEFAULT '[]'::jsonb,
    target_markets JSONB NOT NULL DEFAULT '[]'::jsonb,
    corporate_emails JSONB NOT NULL DEFAULT '[]'::jsonb,
    corporate_phones JSONB NOT NULL DEFAULT '[]'::jsonb,
    social_links JSONB NOT NULL DEFAULT '[]'::jsonb,
    locations JSONB NOT NULL DEFAULT '[]'::jsonb,
    completeness_score NUMERIC(3, 2) NOT NULL DEFAULT 0.0,
    confidence_score NUMERIC(3, 2) NOT NULL DEFAULT 0.0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_profile_version UNIQUE (exhibitor_id, version_number)
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_company_profiles_latest 
    ON website_intel.company_profiles (exhibitor_id) 
    WHERE is_latest = TRUE;

CREATE INDEX IF NOT EXISTS idx_company_profiles_exhibitor_id 
    ON website_intel.company_profiles (exhibitor_id);
CREATE INDEX IF NOT EXISTS idx_company_profiles_origin 
    ON website_intel.company_profiles (canonical_origin);
CREATE INDEX IF NOT EXISTS idx_company_profiles_job_id 
    ON website_intel.company_profiles (job_id);

-- ---------------------------------------------------------------------------
-- 3. Crawled Pages: Bounded audit log (hashes + lead snippets, NO full HTML)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS website_intel.crawled_pages (
    id BIGSERIAL PRIMARY KEY,
    profile_id UUID NOT NULL REFERENCES website_intel.company_profiles(id) ON DELETE CASCADE,
    url TEXT NOT NULL,
    page_type VARCHAR(64) NOT NULL DEFAULT 'UNKNOWN',
    http_status INTEGER NOT NULL,
    crawl_depth INTEGER NOT NULL DEFAULT 0,
    content_hash VARCHAR(64) NOT NULL,
    raw_content_length_bytes INTEGER NOT NULL,
    extracted_text_snippet TEXT,
    response_time_ms INTEGER,
    crawled_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_crawled_pages_profile_id 
    ON website_intel.crawled_pages (profile_id);
CREATE INDEX IF NOT EXISTS idx_crawled_pages_content_hash 
    ON website_intel.crawled_pages (content_hash);

-- ---------------------------------------------------------------------------
-- 4. Technology Stacks: Deterministic signatures & detection evidence
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS website_intel.technology_stacks (
    id BIGSERIAL PRIMARY KEY,
    profile_id UUID NOT NULL REFERENCES website_intel.company_profiles(id) ON DELETE CASCADE,
    technology_name VARCHAR(128) NOT NULL,
    category VARCHAR(64) NOT NULL,
    version VARCHAR(64),
    detection_method VARCHAR(64) NOT NULL,
    evidence_snippet TEXT,
    confidence NUMERIC(3, 2) NOT NULL DEFAULT 1.0,
    detected_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_tech_stacks_profile_id 
    ON website_intel.technology_stacks (profile_id);
CREATE INDEX IF NOT EXISTS idx_tech_stacks_name 
    ON website_intel.technology_stacks (technology_name);

-- ---------------------------------------------------------------------------
-- 5. Enrichment Errors: Detailed error audit trail
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS website_intel.enrichment_errors (
    id BIGSERIAL PRIMARY KEY,
    job_id UUID NOT NULL REFERENCES website_intel.enrichment_jobs(id) ON DELETE CASCADE,
    exhibitor_id UUID NOT NULL REFERENCES exhibitor_scraper.exhibitors(id) ON DELETE RESTRICT,
    error_stage VARCHAR(64) NOT NULL,
    error_code VARCHAR(64) NOT NULL,
    error_message TEXT NOT NULL,
    retryable BOOLEAN NOT NULL DEFAULT FALSE,
    retry_count INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_enrichment_errors_job_id 
    ON website_intel.enrichment_errors (job_id);
CREATE INDEX IF NOT EXISTS idx_enrichment_errors_exhibitor_id 
    ON website_intel.enrichment_errors (exhibitor_id);
