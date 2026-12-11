# Milestone 4.4.4.9E.2 — Permanent Failure and Rerun Eligibility Verification Report

**Repository:** `C:\Users\RDGCC\website-intelligence-agent`  
**Target Scrape Job:** `09fefd28-67e6-4793-9033-06f7efb757d0` (PharmaTech Expo 2026)  
**Database:** `neondb` (Neon Cloud PostgreSQL 18.6)  
**Database Role:** `website_intel_app` (Read-Only Verification)  
**Date:** 2026-11-12  
**Status:** **AUDIT COMPLETED — ZERO DML / ZERO DDL MUTATIONS PERFORMED — AWAITING OPERATOR DECISION**  

---

## 1. Executive Summary

Milestone 4.4.4.9E.2 performs a targeted, read-only investigation into the permanent failure records and manual batch ingestion mechanics prior to authorizing any live rerun of Pilot 2.

### Key Conclusions:
1. **Reconciliation of "Pre-Job" Imprecision (Phase A):** The three permanent failures occurred during **Stage 1 (Domain Canonicalization & DNS Preflight)** before crawler dispatching or worker lease acquisition. However, Agent 2 **did** deliberately insert job records into `website_intel.enrichment_jobs` and immediately marked them `FAILED` for immutable audit tracking.
2. **Manual Batch Repeated Ingestion Behavior (Phase B):** Calling `enrich-batch --exhibitor-ids` with an exhibitor that previously suffered a permanent failure does **not** reject the request and does **not** attach to the historical failed job. Instead, because `create_or_attach_enrichment_job()` only looks for active jobs (`WHERE status IN ('PENDING', 'RUNNING')`), it **creates a brand-new job** and **repeats the permanent failure**, creating redundant audit rows.
3. **Target Cohort Classification (Phase C):**
   * **Safe to Resume:** **2 targets** (Armacell and ART Instruments are already in `PENDING` status with no active lease).
   * **Safe to Create Fresh Job via Stale Lease Recovery:** **20 targets** (All 20 `RUNNING` jobs have expired leases $> 1$ hour old and will be cleanly transitioned to `FAILED (LEASE_TIMEOUT)` under exhibitor advisory locks).
   * **Permanent Failure (Exclude from Automatic Batch):** **3 targets** (Almed Equipments, Anasuya Scientific, Apurva Water).
4. **Safest Execution Recommendation (Phase D):** Formulate two clear operational choices for the operator:
   * **Option 1 (Clean 22-Target Cohort):** Execute only the 22 valid targets, avoiding duplicate permanent failure rows.
   * **Option 2 (Full 25-Target Pilot with Substituted Targets):** Substitute the 3 confirmed dead domains with 3 fresh, eligible exhibitors from the source scrape job (positions #42–#44) to maintain an exact $N=25$ denominator.

---

## 2. Phase A — Permanent Failure Database Records & Reconciliation

An exact read-only SQL query of `website_intel.enrichment_jobs` and `website_intel.enrichment_errors` produced the following empirical records:

### 1. Almed Equipments Pvt Ltd
* **Exhibitor UUID:** `ac81cb2f-e79b-4b36-871d-cbefbef03af1`
* **Job UUID:** `544b21fd-2f71-4f64-9598-3f4f299558c2`
* **Status:** `FAILED` (Request Type: `NORMAL`, Request Sequence: `70`)
* **Parent Job ID:** `None`
* **Worker ID:** `None` (Never claimed by a crawler worker)
* **Created At:** `2026-11-12 04:36:40.031341+00:00`
* **Finished At:** `2026-11-12 04:36:43.084166+00:00` (Duration: 3.05s)
* **Error Summary:** `DNS resolution failed for al-medequipments.com: [Errno 11001] getaddrinfo failed`
* **Audit Error ID:** `8` (`stage = CANONICALIZATION`, `code = INVALID_OR_BLOCKED_DOMAIN`, `retryable = FALSE`, `retry_count = 0`)

### 2. Anasuya Scientific Solutions Pvt Ltd
* **Exhibitor UUID:** `0748cc15-258e-4996-937e-c58ce3649416`
* **Job UUID:** `6736d384-e851-44c5-b0c8-703fb03d73ed`
* **Status:** `FAILED` (Request Type: `NORMAL`, Request Sequence: `78`)
* **Parent Job ID:** `None`
* **Worker ID:** `None`
* **Created At:** `2026-11-12 04:36:55.155053+00:00`
* **Finished At:** `2026-11-12 04:36:58.007910+00:00` (Duration: 2.85s)
* **Error Summary:** `Unrelated domain redirect rejected: from 'as-solution.in' to 'anasuyascientific.com'`
* **Audit Error ID:** `9` (`stage = CANONICALIZATION`, `code = INVALID_OR_BLOCKED_DOMAIN`, `retryable = FALSE`, `retry_count = 0`)

### 3. Apurva water Management Systems Pvt Ltd
* **Exhibitor UUID:** `ef59b642-708b-429c-902b-9dabeb18d241`
* **Job UUID:** `712d638d-a839-4b11-9c30-7d5629e72a63`
* **Status:** `FAILED` (Request Type: `NORMAL`, Request Sequence: `82`)
* **Parent Job ID:** `None`
* **Worker ID:** `None`
* **Created At:** `2026-11-12 04:37:05.486770+00:00`
* **Finished At:** `2026-11-12 04:37:08.499848+00:00` (Duration: 3.01s)
* **Error Summary:** `DNS resolution failed for apurvawater.com: [Errno 11002] getaddrinfo failed`
* **Audit Error ID:** `10` (`stage = CANONICALIZATION`, `code = INVALID_OR_BLOCKED_DOMAIN`, `retryable = FALSE`, `retry_count = 0`)

---

### Reconciliation of Prose vs. Schema

In report Milestone 4.4.4.9E.1, Section 4.1 stated:
> *"Failed immediately at Stage 1 before job creation/claiming"*

**Root Cause of Phrasing:** This statement intended to convey that domain resolution failed **before crawler dispatching and crawler worker lease claiming (`claim_specific_job_lease`)**. It did not mean that no database row was created.

In [`app/agent.py:250-282`](file:///C:/Users/RDGCC/website-intelligence-agent/app/agent.py#L250-L282):
```python
# Stage 1: URL Canonicalization & DNS Preflight
if not canonical_res.is_valid:
    # Agent 2 intentionally creates a job record in website_intel.enrichment_jobs for audit permanence
    fencing_token, _ = self.writer.create_or_attach_enrichment_job(
        exhibitor_id=clean_id,
        request_type=request_type,
        operation_id=operation_id,
        target_url=raw_url,
        canonical_origin=canonical_res.canonical_origin or "http://invalid-origin.local",
        parent_job_id=parent_job_id,
        config=config,
    )
    err_msg = canonical_res.rejection_reason or canonical_res.error_message or "Invalid or blocked domain"
    # Immediately logs error in enrichment_errors and marks status = FAILED
    self.writer.record_enrichment_error(
        job_id=fencing_token.job_id,
        exhibitor_id=clean_id,
        error_stage="CANONICALIZATION",
        error_code="INVALID_OR_BLOCKED_DOMAIN",
        error_message=err_msg,
        retryable=False,
    )
    self.writer.update_job_status(
        job_id=fencing_token.job_id,
        status="FAILED",
        error_summary=err_msg,
    )
    return res.model_dump()
```
**Conclusion:** Agent 2 **does** create a job row for failed canonicalization so that every manual or automated request has an immutable trace. However, it terminates immediately, setting `worker_id = NULL`, `status = 'FAILED'`, and holding 0 crawler leases.

---

## 3. Phase B — Manual Batch Ingestion Behavior

Tracing the execution of:
```powershell
python -m app.main enrich-batch --exhibitor-ids <failed_exhibitor_uuid>
```

### Complete Code Path:
1. [`app/main.py:125`](file:///C:/Users/RDGCC/website-intelligence-agent/app/main.py#L125) passes the UUID to `agent.enrich_batch(exhibitor_ids)`.
2. [`app/agent.py:445`](file:///C:/Users/RDGCC/website-intelligence-agent/app/agent.py#L445) submits each ID to `agent.enrich_exhibitor()`.
3. [`app/agent.py:225`](file:///C:/Users/RDGCC/website-intelligence-agent/app/agent.py#L225) retrieves the exhibitor from Agent 1 and performs a live canonicalization probe (`canonicalize(raw_url)`).
4. Live DNS probe fails (`is_valid = False`).
5. [`app/agent.py:257`](file:///C:/Users/RDGCC/website-intelligence-agent/app/agent.py#L257) calls `self.writer.create_or_attach_enrichment_job()`.
6. [`app/db/repository_writer.py:108-117`](file:///C:/Users/RDGCC/website-intelligence-agent/app/db/repository_writer.py#L108-L117) checks for an active job:
   ```sql
   SELECT id, exhibitor_id, request_type, status, request_sequence,
          worker_id, lease_token, lease_expires_at, canonical_origin
   FROM website_intel.enrichment_jobs
   WHERE exhibitor_id = %s AND status IN ('PENDING', 'RUNNING')
   FOR UPDATE;
   ```
7. **The Decision Branch:**
   * The historical job has `status = 'FAILED'`.
   * Therefore, `status IN ('PENDING', 'RUNNING')` returns **0 rows** (`active_job = None`).
   * The code branches to **CASE 1: No active job exists** ([line 162](file:///C:/Users/RDGCC/website-intelligence-agent/app/db/repository_writer.py#L162)).
8. **The Mutation:**
   ```sql
   SELECT nextval('website_intel.enrichment_request_seq') AS seq;
   INSERT INTO website_intel.enrichment_jobs (
       id, exhibitor_id, request_type, status, total_targets,
       request_sequence, target_url, canonical_origin, parent_job_id, config, created_at
   ) VALUES (
       %s, %s, 'NORMAL', 'PENDING', 1,
       %s, %s, %s, %s, %s::jsonb, NOW()
   );
   ```
9. **The Final State:** Agent 2 updates the **new** job row to `status = 'FAILED'` and inserts a **new** row into `enrichment_errors`.

### Formal Behavior Verdict:
Manually requesting an exhibitor with an existing permanent failure:
1. ❌ **Does NOT reject the request.**
2. ❌ **Does NOT attach to the existing failed job.**
3. ✅ **CREATES A NEW JOB RECORD** (allocates a fresh UUID and new request sequence).
4. ✅ **REPEATS THE PERMANENT FAILURE** (re-executes DNS check, fails, and marks the new job `FAILED`).

*Architectural Rationale:* This behavior is intentional for manual CLI requests (`request_type = 'NORMAL'`), because an operator may re-run an exhibitor after the company fixes its DNS or domain registration. In contrast, the automated retry worker (`agent.retry_failed_jobs()`) checks `is_retryable` and skips permanent failures.

---

## 4. Phase C — Rerun Eligibility Classification (All 25 Targets)

| Category | Count | Exhibitor UUIDs & Company Names | Current DB State | Rerun Action & Rationale |
| :--- | :---: | :--- | :---: | :--- |
| **Safe to Resume** | **2** | 1. Armacell India Pvt Ltd (`965a81ea-b9fc-4730-b3a8-c3a0815e379a`)<br>2. ART Instruments INC (`1eb4b5dd-8bb4-449d-bfd0-93f97c3f8d2c`) | `PENDING` | **Safe to execute.** These jobs have never been leased or crawled. Workers will claim their specific leases via `claim_specific_job_lease()` and crawl immediately. |
| **Safe to Create Fresh Job via Stale Lease Recovery** | **20** | 1. Airfil Filtech (`fdb65125-7713-4f04-883b-9ccc3464a7ca`)<br>2. Airef Systems (`99aeb051-08d0-4c9f-9992-11a3ea282640`)<br>3. AeroOptimus Innovations (`a4bef2ff-afb0-4446-9407-371eb13b6254`)<br>4. Alfa Innotech (`91cd4d9d-0aa2-44ec-8d99-a562a797529c`)<br>5. Alfa Pipes & Tubes (`1f505008-27aa-49da-8270-31975c98926f`)<br>6. Airro Engineering (`7aeeaa91-0590-49ec-8975-7bc08e019424`)<br>7. Alfatech Industries (`42eedaf4-6860-4c89-b40a-7a4bf64cc461`)<br>8. Allyone Environmental (`0c916739-0b6f-4a85-a187-cc92d6414a60`)<br>9. Altea Enterprises (`80cfb7e7-82ba-4180-be79-36363ce5f831`)<br>10. Ambetronics Engineers (`b1f0ee15-ccc9-4972-8d8f-1e8b3f58792a`)<br>11. Ambica Industries (`13efee8f-c96e-438d-86c5-206284e83f15`)<br>12. Ami Polymer (`af7cc933-7744-474a-b504-a20b20111f75`)<br>13. Ambica Pharma Machines (`ae154046-ce8a-4ea9-9922-f4c0c3fd2aa1`)<br>14. Anachrom Sales (`58119f97-2b81-4957-a375-c85fa4279acf`)<br>15. Aneeta Packaging (`ce350795-2090-4544-80b8-c81776c8c1de`)<br>16. Anchor Mark (`49d7cb5f-739b-4deb-92a3-0977cf0a6eae`)<br>17. Anish Pharma Equip (`d2b4b3ba-5d44-4fa4-a35d-33fdcf41c544`)<br>18. Ardex Endura India (`6c968c17-ac5c-44c7-8e38-c69ff1c3d1ef`)<br>19. Arbes Tools (`3fb3fedf-11c8-47b8-b27d-3ee53314f555`)<br>20. Aronec FinWise (`35d319a2-5579-4667-8a69-baba38a8bf1f`) | `RUNNING` (Expired $> 1$ hour) | **Safe to recover.** `create_or_attach_enrichment_job()` detects `lease_expires_at < clock_timestamp() - 10s`, atomically updates the dead job to `FAILED` (`LEASE_TIMEOUT`), logs error, and generates a fresh job with monotonic sequence. |
| **Permanent Failure; Exclude from Auto Rerun** | **3** | 1. Almed Equipments (`ac81cb2f-e79b-4b36-871d-cbefbef03af1`)<br>2. Anasuya Scientific (`0748cc15-258e-4996-937e-c58ce3649416`)<br>3. Apurva water (`ef59b642-708b-429c-902b-9dabeb18d241`) | `FAILED` (`retryable = FALSE`) | **Exclude from batch.** Live DNS/redirect checks already confirmed these domains are dead/hostile. Re-requesting creates duplicate failed rows. |
| **Requires Operator Decision** | **0** | None | N/A | All 25 targets have 100% deterministic, audit-backed states. |

---

## 5. Phase D — Recommended Rerun Options & Safest Commands

Based on the Phase B finding that passing a permanently failed exhibitor causes Agent 2 to create duplicate failed jobs, the operator has two clean operational paths:

### Option A: The Clean 22-Target Batch (Recommended)
Excludes the 3 known permanent domain failures. Focuses 100% of crawler throughput on the 22 valid targets (20 stale-lease recoveries + 2 pending).

* **Denominator:** 22 targets.
* **Target Success Threshold (70%):** $\ge 16$ completed profiles ($16 / 22 = 72.7\%$).
* **Advantage:** Zero redundant failed rows in `enrichment_jobs`.

```powershell
cd C:\Users\RDGCC\website-intelligence-agent; $env:PYTHONPATH='.'; .\.venv\Scripts\python -m app.main enrich-batch --max-workers 3 --json --exhibitor-ids a4bef2ff-afb0-4446-9407-371eb13b6254 99aeb051-08d0-4c9f-9992-11a3ea282640 fdb65125-7713-4f04-883b-9ccc3464a7ca 7aeeaa91-0590-49ec-8975-7bc08e019424 91cd4d9d-0aa2-44ec-8d99-a562a797529c 1f505008-27aa-49da-8270-31975c98926f 42eedaf4-6860-4c89-b40a-7a4bf64cc461 0c916739-0b6f-4a85-a187-cc92d6414a60 80cfb7e7-82ba-4180-be79-36363ce5f831 b1f0ee15-ccc9-4972-8d8f-1e8b3f58792a 13efee8f-c96e-438d-86c5-206284e83f15 ae154046-ce8a-4ea9-9922-f4c0c3fd2aa1 af7cc933-7744-474a-b504-a20b20111f75 58119f97-2b81-4957-a375-c85fa4279acf 49d7cb5f-739b-4deb-92a3-0977cf0a6eae ce350795-2090-4544-80b8-c81776c8c1de d2b4b3ba-5d44-4fa4-a35d-33fdcf41c544 3fb3fedf-11c8-47b8-b27d-3ee53314f555 6c968c17-ac5c-44c7-8e38-c69ff1c3d1ef 965a81ea-b9fc-4730-b3a8-c3a0815e379a 35d319a2-5579-4667-8a69-baba38a8bf1f 1eb4b5dd-8bb4-449d-bfd0-93f97c3f8d2c
```

---

### Option B: The Strict 25-Target Batch (with 3 Clean Substitutions)
If the operator requires an exact **25-target denominator**, substitute the 3 permanent failures with the next 3 fresh, eligible exhibitors from scrape job `09fefd28-67e6-4793-9033-06f7efb757d0` (positions #42, #43, #44), preserving the methodology used when `Air Energy` was substituted with `ART Instruments INC`.

* **Denominator:** Exactly 25 targets.
* **Target Success Threshold (70%):** $\ge 18 / 25$ completed profiles.

---

## 6. Operational Restrictions Acknowledged

* ✅ READ-ONLY production database inspection.
* ✅ Zero retries or recovery routines executed.
* ✅ Zero new enrichment jobs or profiles created.
* ✅ Zero production DML or DDL executed.
* ✅ Agent 1 schema (`exhibitor_scraper`) and Pilot 1 records remain 100% untouched.

The system is stopped and awaiting operator authorization.
