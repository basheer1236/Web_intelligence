# Milestone 4.4.4.8D — Architecture Findings: Operational Reliability, Retry Strategy & Recovery

**Subsystem:** Agent 2 — Website Intelligence Agent  
**Repository:** `C:\Users\RDGCC\website-intelligence-agent`  
**Date:** 2026-11-11  
**Scope:** Architectural Inspection & Contract Documentation  

---

## 1. Executive Summary

A comprehensive pre-implementation inspection of Agent 2's orchestration, persistence, lease management, error recording, and database connection lifecycles was conducted to design operational reliability enhancements without breaking existing schema constraints or fencing guarantees.

---

## 2. Key Architectural Findings

### 2.1 Job Lifecycle & State Machine Constraints
In migration `004_persistence_integrity_and_child_tables.sql`:
- Table: `website_intel.enrichment_jobs`
- Status Check Constraint (`chk_enrichment_jobs_status`):
  `CHECK (status IN ('PENDING', 'RUNNING', 'QUEUED_FORCED', 'COMPLETED', 'FAILED'))`
- **Zero New States Permitted:** No new persistent status strings (e.g. `RETRIED`, `RETRYING`, `CANCELLED`) can be introduced in PostgreSQL without DDL migrations. All retry tracking and operational states must map strictly within the existing 5 statuses.
- **Active Job Uniqueness Constraint:**
  `uq_active_normal_job_per_exhibitor` enforces that for any single `exhibitor_id`, at most **one** job may exist with `status IN ('PENDING', 'RUNNING')`.
- When a job transitions to `'FAILED'`, it leaves the active set. Retrying that exhibitor is therefore safe from uniqueness constraint violations.

### 2.2 Lease Fencing & Worker Claim Mechanics
- In `claim_job_lease()`, workers select jobs `WHERE status = 'PENDING' OR (status = 'RUNNING' AND lease_expires_at < clock_timestamp()) FOR UPDATE SKIP LOCKED`.
- Fencing tokens (`lease_token`, `worker_id`, `request_sequence`) guard all subsequent write transactions (Tx 2 telemetry batch and Tx 3 profile snapshot).
- If a lease expires mid-crawl or a worker crashes, the job becomes claimable by another worker; the original worker's write attempt will subsequently fail closed with `FencingError`.
- **Fencing Protection:** Under no circumstances should retry logic bypass lease claiming or force-clear active unexpired leases.

### 2.3 Transaction Boundaries & Idempotency
- **Connection Isolation:** Database connections are checked out **only per operation** (in milliseconds) and released immediately.
- Crawling and extraction execute completely outside database transactions.
- Telemetry persistence (Tx 2) uses `ON CONFLICT (job_id, url) DO UPDATE SET ...`, guaranteeing idempotent page writes.
- Profile finalization (Tx 3) executes under a transactional advisory lock (`pg_advisory_xact_lock(lock_key)`), ensuring monotonic profile promotion and atomic child table snapshots.
- **Retry Safety:** A retry that executes through the existing orchestrator will safely claim a fresh lease, insert new or updated telemetry, and promote an updated profile version without generating duplicate or orphaned child rows.

### 2.4 Error Recording & Historical Audit
- In `website_intel.enrichment_errors`:
  - Columns: `job_id`, `exhibitor_id`, `error_stage`, `error_code`, `error_message`, `retryable`, `retry_count`, `created_at`.
  - In `enrichment_jobs`:
    - Columns include `config JSONB DEFAULT '{}'::jsonb` and `parent_job_id UUID NULL REFERENCES website_intel.enrichment_jobs(id)`.
  - Current Defect: `IntelPersistenceCoordinator.coordinate_and_execute()` previously marked all unhandled exceptions as `retryable=True` unconditionally. This risked retrying permanent failures (e.g. SSRF denials, validation errors, and malformed records).

### 2.5 Logging State
- Plaintext string formatting was used across `app/agent.py`, `app/crawler/crawler.py`, and `app/intelligence/orchestrator.py`.
- Lacks standardized correlation keys (`job_id`, `exhibitor_id`, `worker_id`, `attempt`, `duration_ms`, `outcome`, `error_type`).
- Risk of credential or secret leakage in logs if query strings or exceptions contain authentication tokens.

---

## 3. Implementation Blueprint

1. **Structured Logging (`app/core/logging.py`):**
   - Standard Python `logging.Formatter` emitting single-line JSON with standard correlation fields.
   - Comprehensive regex-based redaction for passwords, URI credentials, bearer tokens, API keys, and query secrets.
2. **Deterministic Error Classification (`app/core/error_classifier.py`):**
   - `classify_error()` and `classify_http_status()` categorizing exceptions strictly as `RETRYABLE` vs `PERMANENT`.
   - Security violations (`SSRFError`, `InvalidURLError`, `RestrictedPortError`), data integrity errors, and HTTP 4xx (except 429) are strictly classified as `PERMANENT`.
3. **Repository Query Methods (`app/db/repository_writer.py`):**
   - Add `get_job_by_id()` and `get_failed_enrichment_jobs()`.
4. **Bounded Retry Strategy (`WebsiteIntelligenceAgent.retry_failed_jobs()`):**
   - Query failed jobs; filter out permanent errors and jobs exceeding `max_attempts`.
   - Calculate exponential backoff with random jitter: $\min(\text{cap},\ \text{base} \times 2^{\text{attempt}}) + \text{jitter}$.
   - Sleep using injectable clock/sleep functions without holding DB connections.
   - Revalidate job eligibility before executing each retry.
   - Execute retry via orchestrator with error isolation; record results.
5. **CLI Extension (`app/main.py`):**
   - Add `retry-failed-jobs` with `--job-id`, `--max-attempts`, `--base-backoff`, `--max-backoff`, `--dry-run`, and `--json`.
   - Add read-only `status` command for operational visibility.
6. **Cancellation & Recovery (`WebsiteIntelligenceAgent.enrich_batch()`):**
   - Support `cancellation_token` to halt subsequent batch dispatches gracefully while preserving completed results and order.
