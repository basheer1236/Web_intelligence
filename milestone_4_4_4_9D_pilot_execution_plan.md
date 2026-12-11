# Milestone 4.4.4.9D — Second Controlled Live Pilot Execution Plan (25 Exhibitors)

**Repository:** `C:\Users\RDGCC\website-intelligence-agent`  
**Target Scrape Job:** `09fefd28-67e6-4793-9033-06f7efb757d0` (PharmaTech Expo 2026)  
**Database:** `neondb` (Neon Cloud PostgreSQL 18.6)  
**Execution Mode:** **CONTROLLED PRODUCTION-READINESS VALIDATION**  
**Status:** **OPERATIONAL GATE COMPLETE — AWAITING OPERATOR AUTHORIZATION**  
**Date:** 2026-11-11  

---

## 1. Executive Summary & Review Objectives

Milestone 4.4.4.9D executes a second controlled live pilot involving **exactly 25 verified exhibitors** to validate Agent 2 following the six targeted remediations implemented and tested in Milestone 4.4.4.9C.

This execution plan documents:
1. Target cohort resolution: exclusion of generic email placeholder `Air Energy` and replacement with verified corporate manufacturer `ART Instruments INC`.
2. Evidence-based verification of lease recovery mechanisms, concurrency boundaries, and connection pool safeguards.
3. Strict definitions of success, partial extraction, and failure.
4. Deterministic rollback and crash recovery procedures.

**Strict Governance Rule:** Zero live enrichment calls, zero production database writes, and zero batch dispatches will be initiated until explicit operator authorization is granted.

---

## 2. Cohort Review & Exclusion Evidence

### 2.1 Investigation of Candidate Exhibitor: Air Energy
* **Exhibitor UUID:** `baefcbe8-4074-4eb6-a0f4-7892a996d4de`
* **Company Name:** Air Energy
* **Declared Website in Source Data:** `https://gmail.com`
* **Address in Source Data:** `GF, A-12, Adalaj Trade Center, Adalaj Step Well Road, Adalaj Circle, Gandhinagar, Gujarat, India. Pincode - 382421`
* **Investigation Findings:**
  1. The declared URL `https://gmail.com` is a generic public webmail service, not an established company domain.
  2. Inspection of the source data in `exhibitor_scraper.exhibitors` revealed no alternate corporate domain in descriptions or metadata.
  3. Commercial verification established that Air Energy is an authorized channel partner of Anest Iwata Motherson operating out of Gandhinagar; the business maintains trade portal listings (TradeIndia / IndiaMART) but does not operate an independent corporate web domain. The trade show registration entered `gmail.com` as an email placeholder.
  4. Platform architectural boundaries strictly prohibit Agent 2 from executing DDL or DML against `exhibitor_scraper` to mutate the source record.
* **Exclusion Decision:** **EXCLUDED from live enrichment.** The original source record in `exhibitor_scraper.exhibitors` remains 100% untouched.

### 2.2 Replacement Selection: ART Instruments INC
* **Replacement Candidate:** Position #41 from scrape job `09fefd28-67e6-4793-9033-06f7efb757d0`
* **Exhibitor UUID:** `1eb4b5dd-8bb4-449d-bfd0-93f97c3f8d2c`
* **Company Name:** ART Instruments INC
* **Declared Website:** `https://www.artinstruments.in`
* **Category:** Pharma Machinery, Lab & Analytical Equipment, Clean Room
* **Verification Status:** Legitimate corporate manufacturer and distributor of pharmaceutical laboratory test equipment with active HTTPS web presence. 100% fresh in `website_intel` (0 pre-existing jobs or profiles).

---

## 3. Final Approved Target Cohort (Exactly 25 Exhibitors)

| # | Exhibitor UUID | Company Name | Declared Website URL | Target Status |
|:---:|:---|:---|:---|:---:|
| 1 | `a4bef2ff-afb0-4446-9407-371eb13b6254` | AeroOptimus Innovations Pvt Ltd | `https://www.aerooptimus.com` | **FRESH (Eligible)** |
| 2 | `99aeb051-08d0-4c9f-9992-11a3ea282640` | Airef Systems Pvt Ltd | `https://www.airef.co` | **FRESH (Eligible)** |
| 3 | `fdb65125-7713-4f04-883b-9ccc3464a7ca` | Airfil Filtech Pvt Ltd | `https://www.airfil.in` | **FRESH (Eligible)** |
| 4 | `7aeeaa91-0590-49ec-8975-7bc08e019424` | Airro Engineering Co | `https://www.airroengg.com` | **FRESH (Eligible)** |
| 5 | `91cd4d9d-0aa2-44ec-8d99-a562a797529c` | Alfa Innotech | `https://www.alfapumpindia.com` | **FRESH (Eligible)** |
| 6 | `1f505008-27aa-49da-8270-31975c98926f` | Alfa Pipes & Tubes | `https://alfapipesandtubes.com` | **FRESH (Eligible)** |
| 7 | `42eedaf4-6860-4c89-b40a-7a4bf64cc461` | Alfatech Industries (India) Pvt Ltd | `https://www.alfatechindustries.com` | **FRESH (Eligible)** |
| 8 | `0c916739-0b6f-4a85-a187-cc92d6414a60` | Allyone Environmental Technologies | `https://www.allyone.co.in` | **FRESH (Eligible)** |
| 9 | `ac81cb2f-e79b-4b36-871d-cbefbef03af1` | Almed Equipments Pvt Ltd | `https://www.al-medequipments.com` | **FRESH (Eligible)** |
| 10 | `80cfb7e7-82ba-4180-be79-36363ce5f831` | Altea Enterprises Pvt Ltd | `https://www.salvoindia.com` | **FRESH (Eligible)** |
| 11 | `b1f0ee15-ccc9-4972-8d8f-1e8b3f58792a` | Ambetronics Engineers Pvt Ltd | `https://www.ambetronics.com` | **FRESH (Eligible)** |
| 12 | `13efee8f-c96e-438d-86c5-206284e83f15` | Ambica Industries | `https://www.eshinehardware.com` | **FRESH (Eligible)** |
| 13 | `ae154046-ce8a-4ea9-9922-f4c0c3fd2aa1` | Ambica Pharma Machines Pvt Ltd | `https://www.ambica.co.in` | **FRESH (Eligible)** |
| 14 | `af7cc933-7744-474a-b504-a20b20111f75` | Ami Polymer Pvt Ltd | `https://www.amipolymer.com` | **FRESH (Eligible)** |
| 15 | `58119f97-2b81-4957-a375-c85fa4279acf` | Anachrom Sales & Services | `https://www.anachrom.in` | **FRESH (Eligible)** |
| 16 | `0748cc15-258e-4996-937e-c58ce3649416` | Anasuya Scientific Solutions Pvt Ltd | `https://www.as-solution.in` | **FRESH (Eligible)** |
| 17 | `49d7cb5f-739b-4deb-92a3-0977cf0a6eae` | Anchor Mark Pvt Ltd | `https://www.anchormark.com` | **FRESH (Eligible)** |
| 18 | `ce350795-2090-4544-80b8-c81776c8c1de` | Aneeta Packaging Pvt Ltd | `https://www.aneetaindia.com` | **FRESH (Eligible)** |
| 19 | `d2b4b3ba-5d44-4fa4-a35d-33fdcf41c544` | Anish Pharma Equip Pvt Ltd | `https://www.anishpharma.com` | **FRESH (Eligible)** |
| 20 | `ef59b642-708b-429c-902b-9dabeb18d241` | Apurva water Management System | `https://www.apurvawater.com` | **FRESH (Eligible)** |
| 21 | `3fb3fedf-11c8-47b8-b27d-3ee53314f555` | Arbes Tools Pvt Ltd | `https://www.softgelencapsulation.com` | **FRESH (Eligible)** |
| 22 | `6c968c17-ac5c-44c7-8e38-c69ff1c3d1ef` | Ardex Endura India Pvt Ltd | `https://www.ardexendura.com` | **FRESH (Eligible)** |
| 23 | `965a81ea-b9fc-4730-b3a8-c3a0815e379a` | Armacell India Pvt Ltd | `https://www.armacell.com/en-IN` | **FRESH (Eligible)** |
| 24 | `35d319a2-5579-4667-8a69-baba38a8bf1f` | Aronec FinWise Pvt Ltd | `https://www.aronec.in` | **FRESH (Eligible)** |
| 25 | `1eb4b5dd-8bb4-449d-bfd0-93f97c3f8d2c` | ART Instruments INC | `https://www.artinstruments.in` | **FRESH (Replacement for Air Energy)** |

---

## 4. Operational Invariant & Code Path Verification

### 4.1 Lease Recovery Code Path & Trigger Mechanism
* **Exact Code Location:** [`app/db/repository_writer.py:create_or_attach_enrichment_job()`](file:///C:/Users/RDGCC/website-intelligence-agent/app/db/repository_writer.py#L120-L146)
* **Trigger Mechanism:**
  * **Not an autonomous background cron/reaper process.** PostgreSQL and Neon do not run a daemon to mutate rows while idle.
  * **On-Demand Transition:** When a worker or batch runner attempts to process or retry an exhibitor:
    1. The runner calls `create_or_attach_enrichment_job(exhibitor_id)`.
    2. It acquires a transaction-level advisory lock on the exhibitor UUID (`SELECT pg_advisory_xact_lock(%s)`).
    3. It locks the active job row (`SELECT ... FOR UPDATE WHERE status IN ('PENDING', 'RUNNING')`).
    4. If the active job is `RUNNING` and `lease_expires_at < (clock_timestamp() - 10s)`, it executes:
       ```sql
       UPDATE website_intel.enrichment_jobs
       SET status = 'FAILED',
           error_summary = 'Job lease expired while in RUNNING state without completion',
           finished_at = NOW()
       WHERE id = %s;
       
       INSERT INTO website_intel.enrichment_errors (
           job_id, exhibitor_id, error_stage, error_code, error_message, retryable, created_at
       ) VALUES (%s, %s, 'CRAWLING', 'LEASE_TIMEOUT', 'Job lease expired while in RUNNING state without completion', TRUE, NOW());
       ```
    5. The stale active job is cleared (`active_job = None`), and a fresh job is immediately created.
* **Secondary Query Path:** In `get_failed_enrichment_jobs()`, expired `RUNNING` jobs (`lease_expires_at < clock_timestamp()`) are dynamically included with `error_code='LEASE_TIMEOUT'` and `retryable=TRUE`, allowing operator retries to target them directly.
* **Expected Timing:** Status transition occurs on the **next interaction** with that exhibitor once the 300-second lease window (plus 10s grace window) has expired.

### 4.2 Concurrency and Connection Safety
* **Connection Pool Architecture:** `psycopg_pool.ConnectionPool` with `min_size = 1`, `max_size = 10`, `timeout = 10s` (from `app/config.py`).
* **Connection Acquisition & Pool Exhaustion:**
  * If all 10 connections are checked out, callers wait up to `connect_timeout` (10s).
  * If no connection becomes available within 10s, `psycopg_pool.PoolTimeout` is raised.
  * In `app/core/error_classifier.py`, `PoolTimeout` is classified as `ErrorClassification.RETRYABLE`.
* **Guaranteed Connection Release:**
  * All database operations use `with self.db_manager.connection(role) as conn:` context managers.
  * Python context manager semantics guarantee `conn.rollback()` on exceptions and return `conn` to the pool inside the `__exit__` block under all failure paths.
* **Operational Concurrency Safeguards:**
  * Batch worker concurrency is bounded to `max_workers = 3`.
  * Each worker acquires a database connection **only** during discrete, short-lived transaction blocks:
    * Tx 1: Job creation & lease claim ($\sim 5\text{ms}$).
    * Tx 2: Crawl telemetry persistence ($\sim 15\text{ms}$).
    * Tx 3: Monotonic profile finalization ($\sim 25\text{ms}$).
  * Workers hold **zero database connections** during network crawling, politeness sleeps (0.5s), and text extraction.
  * Under nominal 3-worker concurrency, peak simultaneous connection demand is $\le 3$ out of 10 connections (30% pool utilization), providing substantial buffer against pool starvation.
* **Worker Exception Isolation:** In [`app/agent.py:enrich_batch()`](file:///C:/Users/RDGCC/website-intelligence-agent/app/agent.py#L464-L474), each worker thread future is encapsulated in an isolated `try ... except Exception as fut_exc:` block. A network failure, timeout, or unexpected exception in Worker 1 records a structured `FAILED` result for that exhibitor and cannot terminate or impact adjacent workers.

### 4.3 Pilot Execution Boundaries
- **Target Limitation:** Exactly the 25 approved exhibitor UUIDs. No automatic expansion.
- **Concurrency:** `max_workers = 3`.
- **No Automatic Retries:** `agent.retry_failed_jobs()` will **not** be invoked during this pilot. Outcomes will reflect single-pass execution.
- **Database Scope:** Confined strictly to `website_intel`. Zero writes, zero DDL, zero modifications to `exhibitor_scraper` or Agent 1 source code.
- **Security Guardrails:** Full enforcement of `SafeDNSAdapter`, DNS pinning, HTTPS validation, origin boundary checks, and advisory locks.

---

## 5. Expected Database Mutations

All mutations are strictly confined to the `website_intel` schema:

| Table | Operation | Expected Row Count | Notes |
| :--- | :---: | :---: | :--- |
| `website_intel.enrichment_jobs` | `INSERT` | **Exactly 25** | One job row per requested exhibitor. |
| `website_intel.enrichment_subscribers` | `INSERT` | **Exactly 25** | One subscriber record per job. |
| `website_intel.crawled_pages` | `INSERT / UPSERT` | **100 – 200** | Telemetry pages (budget: up to 10 pages per site). Unique on `(job_id, url)`. |
| `website_intel.company_profiles` | `INSERT` | **18 – 22** | Master profiles for completed targets (`is_latest = TRUE`). |
| `website_intel.company_contacts` | `INSERT` | **40 – 80** | Deduplicated emails, phones, and social links. |
| `website_intel.company_locations` | `INSERT` | **5 – 15** | Commercial physical offices (filtered of template strings). |
| `website_intel.technology_stacks` | `INSERT` | **15 – 35** | Detected web technologies with evidence history. |
| `website_intel.company_industries` | `INSERT` | **20 – 40** | Operational industrial verticals. |
| `website_intel.company_offerings` | `INSERT` | **20 – 50** | Extracted products and services. |
| `website_intel.enrichment_errors` | `INSERT` | **0 – 7** | Audit records for any unreachable or blocked targets. |
| `exhibitor_scraper.*` | **NONE** | **0** | **Read-only boundary strictly enforced.** |

---

## 6. Success and Failure Definitions

| Outcome Status | Definition | Criteria |
| :--- | :--- | :--- |
| **COMPLETED (Success)** | Full enrichment achieved. | Profile persisted in `company_profiles` with `is_latest = TRUE`, completeness score $\ge 0.70$, confidence score $> 0.0$, pages crawled $\ge 1$. |
| **PARTIAL (Success with Gaps)** | Website crawled but sparse entities extracted. | Profile persisted, 0 contacts or technologies detected due to minimal site content, confidence score reflecting observed sections. |
| **INACCESSIBLE (Target Failure)** | Remote server down, DNS nxdomain, or connection timeout. | Recorded as `FAILED` in `enrichment_jobs` and `enrichment_errors`. Classified as `RETRYABLE` (transient) or `PERMANENT` based on error code. |
| **BLOCKED (Security Guardrail)** | SSRF attempt, private IP, untrusted TLS, or origin boundary breach. | Rejected fail-closed. Recorded as `FAILED` with `retryable = FALSE`. Zero telemetry or profile persisted. |
| **CRITICAL INVARIANT BREACH** | Defect in platform integrity. | Any DDL/DML mutation against `exhibitor_scraper`, pool deadlock, or duplicate page constraint violation. Triggers immediate batch halt. |

---

## 7. Execution Parameters & Configuration

```python
# Execution Command Shape:
summary = agent.enrich_batch(
    exhibitor_ids=APPROVED_25_EXHIBITOR_IDS,
    request_type="NORMAL",
    worker_id="pilot2-worker",
)
```
- **Concurrency:** `max_workers = 3`
- **Crawler Politeness:** `polite_delay_seconds = 0.5` per origin
- **HTTP Timeouts:** 15s connect timeout, 30s read timeout
- **Max Crawl Budget:** 10 pages per exhibitor, depth limit 2
- **Worker Lease Window:** 300s with advisory locking (`pg_advisory_xact_lock`)

---

## 8. Rollback and Recovery Procedures

1. **Abrupt Process Termination / Disconnect:**
   - Uncommitted transactions are automatically rolled back by Neon.
   - Session-level advisory locks (`pg_advisory_xact_lock`) release immediately upon connection closure.
   - Any job left in `RUNNING` status will be safely detected and transitioned to `FAILED` with `LEASE_TIMEOUT` upon the next interaction after 300 seconds.
2. **Partial Pilot Failure:**
   - Completed profiles remain valid and queryable with `is_latest = TRUE`.
   - Incomplete or failed jobs remain auditable in `website_intel.enrichment_errors`.
   - Because mutations are append-only/upsert in `website_intel`, no manual table rollbacks or truncations are necessary.

---

## 9. Operational Checkpoint & Confirmation

**Explicit Confirmation:**
- **Zero live enrichment jobs have been created.**
- **Zero live HTTP crawler requests have been dispatched.**
- **Zero writes have occurred against the Neon PostgreSQL database.**
- **Repository state remains at 589 passing unit/integration tests with 0 regressions.**

Execution is **STOPPED**. Awaiting explicit operator authorization to proceed with Phase D.
