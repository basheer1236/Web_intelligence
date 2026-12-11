-- Migration 002: Role definitions and permission matrix
-- Database: PostgreSQL 14+ compatible
-- Applies to: exhibitor_db roles

-- ---------------------------------------------------------------------------
-- 1. Create Migration Role (DDL Owner)
-- ---------------------------------------------------------------------------
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'website_intel_migration') THEN
        CREATE ROLE website_intel_migration WITH LOGIN PASSWORD 'website_intel_migration_password';
    END IF;
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO website_intel_migration;', current_database());
END
$$;
GRANT USAGE ON SCHEMA exhibitor_scraper TO website_intel_migration;
GRANT SELECT, REFERENCES ON exhibitor_scraper.exhibitors TO website_intel_migration;
GRANT SELECT, REFERENCES ON exhibitor_scraper.scrape_jobs TO website_intel_migration;
GRANT SELECT, REFERENCES ON exhibitor_scraper.scrape_job_exhibitors TO website_intel_migration;

GRANT ALL PRIVILEGES ON SCHEMA website_intel TO website_intel_migration;
GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA website_intel TO website_intel_migration;
GRANT ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA website_intel TO website_intel_migration;

-- ---------------------------------------------------------------------------
-- 2. Create Runtime Application Role (Least-Privilege)
-- ---------------------------------------------------------------------------
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'website_intel_app') THEN
        CREATE ROLE website_intel_app WITH LOGIN PASSWORD 'website_intel_app_password';
    END IF;
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO website_intel_app;', current_database());
END
$$;

-- Read-only on Agent 1 schema (NO INSERT, UPDATE, DELETE, TRUNCATE, ALTER)
GRANT USAGE ON SCHEMA exhibitor_scraper TO website_intel_app;
GRANT SELECT ON exhibitor_scraper.exhibitors TO website_intel_app;
GRANT SELECT ON exhibitor_scraper.scrape_jobs TO website_intel_app;
GRANT SELECT ON exhibitor_scraper.scrape_job_exhibitors TO website_intel_app;

-- Revoke all modifications on exhibitor_scraper explicitly
REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON ALL TABLES IN SCHEMA exhibitor_scraper FROM website_intel_app;

-- Operational DML on Agent 2 schema
GRANT USAGE ON SCHEMA website_intel TO website_intel_app;
GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA website_intel TO website_intel_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA website_intel TO website_intel_app;

-- Ensure future tables inherit runtime permissions
ALTER DEFAULT PRIVILEGES FOR ROLE website_intel_migration IN SCHEMA website_intel
    GRANT SELECT, INSERT, UPDATE ON TABLES TO website_intel_app;
ALTER DEFAULT PRIVILEGES FOR ROLE website_intel_migration IN SCHEMA website_intel
    GRANT USAGE, SELECT ON SEQUENCES TO website_intel_app;
