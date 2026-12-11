-- Migration 003: Deduplicate and enforce unique constraint on crawled_pages (profile_id, url)
-- Database: PostgreSQL 14+ compatible
-- Applies to: website_intel.crawled_pages

-- ---------------------------------------------------------------------------
-- 1. Deduplication Strategy (ROW_NUMBER CTE)
-- ---------------------------------------------------------------------------
-- Retains the earliest crawled record (ordered by crawled_at ASC, id ASC)
-- and safely deletes any redundant duplicate records sharing the same (profile_id, url).
-- Safe across all ID types (BIGSERIAL, BIGINT, UUID).
WITH ranked_duplicates AS (
    SELECT id,
           ROW_NUMBER() OVER (
               PARTITION BY profile_id, url
               ORDER BY crawled_at ASC, id ASC
           ) AS rnum
    FROM website_intel.crawled_pages
)
DELETE FROM website_intel.crawled_pages
WHERE id IN (
    SELECT id
    FROM ranked_duplicates
    WHERE rnum > 1
);

-- ---------------------------------------------------------------------------
-- 2. Add Unique Constraint on (profile_id, url)
-- ---------------------------------------------------------------------------
-- Strictly scoped to schema 'website_intel', table 'crawled_pages', and constraint 'uq_crawled_pages_profile_url'.
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint c
        JOIN pg_namespace n ON n.oid = c.connamespace
        JOIN pg_class t ON t.oid = c.conrelid
        WHERE n.nspname = 'website_intel'
          AND t.relname = 'crawled_pages'
          AND c.conname = 'uq_crawled_pages_profile_url'
    ) THEN
        ALTER TABLE website_intel.crawled_pages
            ADD CONSTRAINT uq_crawled_pages_profile_url UNIQUE (profile_id, url);
    END IF;
END
$$;

