-- Proposed Migration 005: Website Discovery & Human Review Workflow
-- NOTE: Prepared for review; NOT executed automatically without approval.

CREATE TABLE IF NOT EXISTS website_intel.website_discoveries (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    exhibitor_id UUID NOT NULL REFERENCES exhibitor_scraper.exhibitors(id) ON DELETE RESTRICT,
    original_website TEXT,
    suggested_url TEXT,
    candidate_domain VARCHAR(256),
    confidence_score INTEGER NOT NULL DEFAULT 0 CHECK (confidence_score >= 0 AND confidence_score <= 100),
    confidence_band VARCHAR(16) NOT NULL DEFAULT 'NONE',
    discovery_status VARCHAR(32) NOT NULL DEFAULT 'PENDING_REVIEW',
    decision_reason TEXT NOT NULL DEFAULT '',
    evidence_signals JSONB NOT NULL DEFAULT '[]'::jsonb,
    candidates JSONB NOT NULL DEFAULT '[]'::jsonb,
    url_source VARCHAR(32) NOT NULL DEFAULT 'website_discovery',
    enrichment_job_id UUID REFERENCES website_intel.enrichment_jobs(id) ON DELETE SET NULL,
    retry_count INTEGER NOT NULL DEFAULT 0,
    reviewer_notes TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    reviewed_at TIMESTAMPTZ,
    CONSTRAINT uq_website_discoveries_exhibitor UNIQUE (exhibitor_id)
);

CREATE INDEX IF NOT EXISTS idx_website_discoveries_status
    ON website_intel.website_discoveries (discovery_status);

CREATE INDEX IF NOT EXISTS idx_website_discoveries_confidence
    ON website_intel.website_discoveries (confidence_score DESC);
