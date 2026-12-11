# Milestone 4.4.4.4E — Agent 1 Schema Contract Audit

**Repository Under Audit:** `C:\universal_exhibitor_agent` (Agent 1 — STRICTLY READ-ONLY)  
**Consumer Repository:** `C:\Users\RDGCC\website-intelligence-agent` (Agent 2)  
**Target Database:** `neondb` (PostgreSQL 18.6 on Neon Cloud)  
**Host:** `ep-solitary-silence-bdscpfjq-pooler.c-8.us-east-2.aws.neon.tech`  
**Audit Timestamp:** 2026-11-10T16:38:45+05:30  
**Status:** **AUDIT COMPLETE — DISCREPANCIES IDENTIFIED & REMEDIATION SPECIFIED**  

---

## Executive Summary & Strict Restriction Affirmation

In compliance with Milestone 4.4.4.4E constraints:
1. **Agent 1 Invariance:** No files or objects in `C:\universal_exhibitor_agent` were modified.
2. **Zero Remote DDL / DML:** No SQL commands were executed against Neon to create, alter, insert, or delete database objects.
3. **No Migration Retries:** Agent 2 migrations were **NOT** re-run.
4. **Independent Verification:** Agent 1's actual schema definition in `app/db/schema.sql` was extracted and audited directly, without relying on external assumptions.

This audit establishes the exact root cause of the Gate 3 Migration 002 failure, presents a side-by-side contract comparison between Agent 1's canonical schema and the current Neon database, and provides the minimal remediation needed to restore schema contract harmony.

---

## 1. Original Agent 1 Migration & Schema Sources

Inspection of `C:\universal_exhibitor_agent` confirms that Agent 1 does **not** use numbered migration scripts (e.g. `001_...sql`). Instead, its persistence architecture relies on a single declarative schema specification:

- **Canonical Schema File:** [`C:\universal_exhibitor_agent\app\db\schema.sql`](file:///C:/universal_exhibitor_agent/app/db/schema.sql) (5,063 bytes, last modified 04-11-2026).
- **Execution Mechanism:** [`C:\universal_exhibitor_agent\app\db\connection.py:83-106`](file:///C:/universal_exhibitor_agent/app/db/connection.py#L83-L106) (`DatabaseManager.initialize_schema()`), which reads and executes `schema.sql` idempotently using `IF NOT EXISTS` constructs.

---

## 2. Complete Expected Agent 1 Schema Inventory

The canonical `schema.sql` specifies schema `exhibitor_scraper` containing **4 tables**, **1 unique constraint**, **5 foreign keys**, and **8 explicit B-tree indexes**:

### Table 1: `exhibitor_scraper.scrape_jobs`
Records each scraping run and its aggregate observability metrics:
- **Columns (18):**
  - `id` (UUID, PRIMARY KEY, DEFAULT `gen_random_uuid()`)
  - `source_url` (TEXT, NOT NULL)
  - `final_url` (TEXT, NULL)
  - `strategy` (VARCHAR(64), NULL)
  - `success` (BOOLEAN, NOT NULL DEFAULT FALSE)
  - `total_extracted` (INTEGER, NOT NULL DEFAULT 0)
  - `records_saved` (INTEGER, NOT NULL DEFAULT 0)
  - `records_rejected` (INTEGER, NOT NULL DEFAULT 0)
  - `pages_scraped` (INTEGER, NOT NULL DEFAULT 0)
  - `requests_made` (INTEGER, NOT NULL DEFAULT 0)
  - `duplicates_removed` (INTEGER, NOT NULL DEFAULT 0)
  - `duration_seconds` (NUMERIC(8,2), NOT NULL DEFAULT 0.0)
  - `quality_status` (VARCHAR(32), NULL)
  - `quality_score` (NUMERIC(4,2), NOT NULL DEFAULT 0.0)
  - `errors` (JSONB, NOT NULL DEFAULT `'[]'::jsonb`)
  - `observability` (JSONB, DEFAULT `'{}'::jsonb`)
  - `created_at` (TIMESTAMPTZ, NOT NULL DEFAULT NOW())
  - `finished_at` (TIMESTAMPTZ, NULL)
- **Indexes (2):**
  - `idx_scrape_jobs_created_at` ON (`created_at DESC`)
  - `idx_scrape_jobs_source_url` ON (`source_url`)

### Table 2: `exhibitor_scraper.exhibitors`
Master entity table storing stable exhibitor profiles across scraping runs:
- **Columns (26):**
  - `id` (UUID, PRIMARY KEY, DEFAULT `gen_random_uuid()`)
  - `identity_hash` (VARCHAR(64), UNIQUE NOT NULL) — Deterministic SHA-256 deduplication key
  - `company_name` (VARCHAR(512), NOT NULL)
  - `normalized_company_name` (VARCHAR(512), NOT NULL)
  - `description` (TEXT, NULL)
  - `website` (TEXT, NULL)
  - `normalized_website` (TEXT, NULL)
  - `email` (VARCHAR(256), NULL)
  - `emails` (JSONB, NOT NULL DEFAULT `'[]'::jsonb`)
  - `phone` (VARCHAR(64), NULL)
  - `phones` (JSONB, NOT NULL DEFAULT `'[]'::jsonb`)
  - `address` (TEXT, NULL)
  - `country` (VARCHAR(128), NULL)
  - `city` (VARCHAR(128), NULL)
  - `state` (VARCHAR(128), NULL)
  - `booth` (VARCHAR(64), NULL)
  - `hall` (VARCHAR(64), NULL)
  - `category` (JSONB, NOT NULL DEFAULT `'[]'::jsonb`)
  - `products` (JSONB, NOT NULL DEFAULT `'[]'::jsonb`)
  - `detail_url` (TEXT, NULL)
  - `source_url` (TEXT, NOT NULL)
  - `confidence` (NUMERIC(3,2), NOT NULL DEFAULT 1.0)
  - `first_seen_job_id` (UUID, REFERENCES `exhibitor_scraper.scrape_jobs(id) ON DELETE SET NULL`)
  - `last_seen_job_id` (UUID, REFERENCES `exhibitor_scraper.scrape_jobs(id) ON DELETE SET NULL`)
  - `created_at` (TIMESTAMPTZ, NOT NULL DEFAULT NOW())
  - `updated_at` (TIMESTAMPTZ, NOT NULL DEFAULT NOW())
- **Indexes (4):**
  - `idx_exhibitors_company_name` ON (`company_name`)
  - `idx_exhibitors_norm_name` ON (`normalized_company_name`)
  - `idx_exhibitors_website` ON (`normalized_website`)
  - `idx_exhibitors_first_seen` ON (`first_seen_job_id`)

### Table 3: `exhibitor_scraper.scrape_job_exhibitors`
Junction table preserving discovery history and event-level attributes per scraping job:
- **Columns (7):**
  - `id` (BIGSERIAL, PRIMARY KEY)
  - `job_id` (UUID, NOT NULL REFERENCES `exhibitor_scraper.scrape_jobs(id) ON DELETE CASCADE`)
  - `exhibitor_id` (UUID, NOT NULL REFERENCES `exhibitor_scraper.exhibitors(id) ON DELETE CASCADE`)
  - `booth_at_job` (VARCHAR(64), NULL)
  - `hall_at_job` (VARCHAR(64), NULL)
  - `detail_url_at_job` (TEXT, NULL)
  - `discovered_at` (TIMESTAMPTZ, NOT NULL DEFAULT NOW())
- **Constraints (1):**
  - `uq_job_exhibitor` UNIQUE (`job_id`, `exhibitor_id`)
- **Indexes (2):**
  - `idx_job_exhibitors_job_id` ON (`job_id`)
  - `idx_job_exhibitors_exhibitor_id` ON (`exhibitor_id`)

### Table 4: `exhibitor_scraper.rejected_exhibitors`
Audit trail storing rejected or malformed exhibitor records:
- **Columns (6):**
  - `id` (BIGSERIAL, PRIMARY KEY)
  - `job_id` (UUID, NOT NULL REFERENCES `exhibitor_scraper.scrape_jobs(id) ON DELETE CASCADE`)
  - `raw_record` (JSONB, NOT NULL)
  - `company_name` (TEXT, NULL)
  - `rejection_reasons` (JSONB, NOT NULL DEFAULT `'[]'::jsonb`)
  - `created_at` (TIMESTAMPTZ, NOT NULL DEFAULT NOW())
- **Indexes (1):**
  - `idx_rejected_exhibitors_job_id` ON (`job_id`)

---

## 3. Agent 1 Tables Referenced by Agent 2 Migrations

Inspection of all Agent 2 migration files (`001` through `004`) reveals the exact points of interaction:

| Agent 2 Migration File | Line | Agent 1 Object Referenced | Type of Reference | Policy / Privilege |
|:---|:---:|:---|:---|:---|
| `001_initial_website_intel_schema.sql` | 21 | `exhibitor_scraper.scrape_jobs(id)` | Foreign Key (`source_scrape_job_id`) | `ON DELETE RESTRICT` |
| `001_initial_website_intel_schema.sql` | 45 | `exhibitor_scraper.exhibitors(id)` | Foreign Key (`exhibitor_id`) | `ON DELETE RESTRICT` |
| `002_role_permissions.sql` | 18 | `exhibitor_scraper.exhibitors` | Role Grant | `SELECT, REFERENCES TO website_intel_migration` |
| `002_role_permissions.sql` | 19 | `exhibitor_scraper.scrape_jobs` | Role Grant | `SELECT, REFERENCES TO website_intel_migration` |
| `002_role_permissions.sql` | 20 | `exhibitor_scraper.scrape_job_exhibitors` | Role Grant | `SELECT, REFERENCES TO website_intel_migration` |
| `002_role_permissions.sql` | 41 | `exhibitor_scraper.exhibitors` | Role Grant | `SELECT TO website_intel_app` |
| `002_role_permissions.sql` | 42 | `exhibitor_scraper.scrape_jobs` | Role Grant | `SELECT TO website_intel_app` |
| `002_role_permissions.sql` | 43 | `exhibitor_scraper.scrape_job_exhibitors` | Role Grant | `SELECT TO website_intel_app` |
| `004_persistence_integrity_and_child_tables.sql` | 58 | `exhibitor_scraper.exhibitors(id)` | Foreign Key (`exhibitor_id`) | `ON DELETE RESTRICT` |

> [!IMPORTANT]
> Agent 2 Migration 002 explicitly grants privileges on **three** Agent 1 tables: `exhibitors`, `scrape_jobs`, and `scrape_job_exhibitors`.  
> It does **not** reference `rejected_exhibitors` directly by name.

---

## 4. Current Neon Schema State vs. Agent 1 Specification

A live read-only inspection of `neondb` on `ep-solitary-silence-...` was performed to capture the current state of schema `exhibitor_scraper`:

### Table-by-Table Comparison

| Table Name | Defined in Agent 1 `schema.sql` | Present on Neon | Column Defs Match | Primary Key Match | Indexes Match |
|:---|:---:|:---:|:---:|:---:|:---:|
| `exhibitors` | **YES** (26 cols) | **YES** (26 cols) | **YES (100%)** | **YES** (`exhibitors_pkey`) | **PARTIAL** (Missing 4 non-PK indexes) |
| `scrape_jobs` | **YES** (18 cols) | **YES** (18 cols) | **YES (100%)** | **YES** (`scrape_jobs_pkey`) | **PARTIAL** (Missing 2 non-PK indexes) |
| `scrape_job_exhibitors` | **YES** (7 cols) | **NO** | **MISSING** | **MISSING** | **MISSING** |
| `rejected_exhibitors` | **YES** (6 cols) | **NO** | **MISSING** | **MISSING** | **MISSING** |

---

## 5. Detailed Discrepancy Breakdown

### Discrepancy 1: Missing `exhibitor_scraper.scrape_job_exhibitors` (Critical Blocker)
- **Impact:** Migration 002 fails immediately on line 20 with `relation "exhibitor_scraper.scrape_job_exhibitors" does not exist`.
- **Reason:** During initial manual provisioning via Neon SQL Editor, only `scrape_jobs` and `exhibitors` were included in the setup snippet.

### Discrepancy 2: Missing `exhibitor_scraper.rejected_exhibitors` (Completeness Defect)
- **Impact:** While Agent 2 migrations do not reference `rejected_exhibitors` by name, Agent 1's upstream code (`repository.py:save_scrape_job_result()`) writes rejected records to this table. Omitting it leaves Agent 1 incompletely provisioned on Neon.

### Discrepancy 3: Missing Non-PK Secondary Indexes (Performance Defect)
- **`exhibitors`:** Missing `idx_exhibitors_company_name`, `idx_exhibitors_norm_name`, `idx_exhibitors_website`, `idx_exhibitors_first_seen`.
- **`scrape_jobs`:** Missing `idx_scrape_jobs_created_at`, `idx_scrape_jobs_source_url`.
- **Impact:** Does not block Migration 002 (as permissions apply to the table itself), but degrades upstream Agent 1 query throughput.

---

## 6. Minimal Recommended Remediation (Agent 1 Aligned)

To align the live Neon database with Agent 1's canonical schema definition without altering existing data or Agent 1 source code:

Execute the following DDL block directly in the **Neon SQL Editor** as database owner (`neondb_owner`):

```sql
-- ============================================================================
-- 1. COMPLETE AGENT 1 MISSING TABLES (from C:\universal_exhibitor_agent\app\db\schema.sql)
-- ============================================================================

-- Table 3: Job-Exhibitor Discovery Junction
CREATE TABLE IF NOT EXISTS exhibitor_scraper.scrape_job_exhibitors (
    id BIGSERIAL PRIMARY KEY,
    job_id UUID NOT NULL REFERENCES exhibitor_scraper.scrape_jobs(id) ON DELETE CASCADE,
    exhibitor_id UUID NOT NULL REFERENCES exhibitor_scraper.exhibitors(id) ON DELETE CASCADE,
    booth_at_job VARCHAR(64),
    hall_at_job VARCHAR(64),
    detail_url_at_job TEXT,
    discovered_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_job_exhibitor UNIQUE (job_id, exhibitor_id)
);

CREATE INDEX IF NOT EXISTS idx_job_exhibitors_job_id 
    ON exhibitor_scraper.scrape_job_exhibitors (job_id);
CREATE INDEX IF NOT EXISTS idx_job_exhibitors_exhibitor_id 
    ON exhibitor_scraper.scrape_job_exhibitors (exhibitor_id);

-- Table 4: Rejected Exhibitors Audit Table
CREATE TABLE IF NOT EXISTS exhibitor_scraper.rejected_exhibitors (
    id BIGSERIAL PRIMARY KEY,
    job_id UUID NOT NULL REFERENCES exhibitor_scraper.scrape_jobs(id) ON DELETE CASCADE,
    raw_record JSONB NOT NULL,
    company_name TEXT,
    rejection_reasons JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_rejected_exhibitors_job_id 
    ON exhibitor_scraper.rejected_exhibitors (job_id);

-- Secondary Indexes on Existing Tables (Canonical Agent 1 Specification)
CREATE INDEX IF NOT EXISTS idx_scrape_jobs_created_at 
    ON exhibitor_scraper.scrape_jobs (created_at DESC);
CREATE INDEX IF NOT EXISTS idx_scrape_jobs_source_url 
    ON exhibitor_scraper.scrape_jobs (source_url);

CREATE INDEX IF NOT EXISTS idx_exhibitors_company_name 
    ON exhibitor_scraper.exhibitors (company_name);
CREATE INDEX IF NOT EXISTS idx_exhibitors_norm_name 
    ON exhibitor_scraper.exhibitors (normalized_company_name);
CREATE INDEX IF NOT EXISTS idx_exhibitors_website 
    ON exhibitor_scraper.exhibitors (normalized_website);
CREATE INDEX IF NOT EXISTS idx_exhibitors_first_seen 
    ON exhibitor_scraper.exhibitors (first_seen_job_id);

-- ============================================================================
-- 2. RE-APPLY AGENT 2 ROLE GRANTS ON NEW TABLES
-- ============================================================================
GRANT USAGE ON SCHEMA exhibitor_scraper TO website_intel_migration, website_intel_app;
GRANT SELECT, REFERENCES ON ALL TABLES IN SCHEMA exhibitor_scraper TO website_intel_migration;
GRANT SELECT ON ALL TABLES IN SCHEMA exhibitor_scraper TO website_intel_app;
```

---

## 7. Confirmation & Stop Point

- **Zero Remote DDL Executed:** No SQL statements were executed against Neon during this audit.
- **Agent 1 Invariance:** `C:\universal_exhibitor_agent` remains 100% untouched.
- **Local Test Integrity:** Agent 2's test suite remains at 430 passing tests.

**EXECUTION IS STOPPED.** The audit is complete. Awaiting user review and execution of the remediation script in Neon SQL Editor before re-attempting Gate 3.
