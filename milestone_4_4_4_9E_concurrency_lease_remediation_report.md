# Milestone 4.4.4.9E — Targeted Concurrency Lease Remediation Report

**Repository:** `C:\Users\RDGCC\website-intelligence-agent`  
**Incident Reference:** Milestone 4.4.4.9D Pilot 2 (`09fefd28-67e6-4793-9033-06f7efb757d0`)  
**Remediation Date:** 2026-11-12  
**Status:** **REMEDIATION COMPLETED — FULL REGRESSION SUITE PASSING (608 PASSED, 0 FAILURES) — READY FOR OPERATOR REVIEW**  

---

## 1. Executive Summary & Root Cause Analysis

### 1.1 The Incident
During Milestone 4.4.4.9D, a controlled live pilot of 25 exhibitors was executed under 3-worker concurrency (`max_workers=3`). The batch completed in 52.59 seconds with **0 completed profiles**:
* 3 exhibitors were correctly identified and permanently rejected at pre-crawl security gates (2 DNS resolution failures, 1 cross-authority domain redirect).
* 22 exhibitors were marked as failed due to `unexpected status 'DISPATCHED'`.
* Zero pages were crawled, and zero child entities or profiles were persisted.

### 1.2 Mathematical Root Cause
The incident was caused by an unscoped SQL subquery in worker lease claiming:

1. **The Orchestration Contract:** In [`app/intelligence/orchestrator.py`](file:///C:/Users/RDGCC/website-intelligence-agent/app/intelligence/orchestrator.py), a worker coordinates an assigned exhibitor by creating a `PENDING` job row (`job_id`). Immediately following creation, the worker attempts to acquire its execution lease in Step 2:
   ```python
   # Legacy Implementation:
   active_token = self.writer.claim_job_lease(worker_id=worker_id)
   if not active_token or active_token.job_id != job_id:
       return {"job_id": job_id, "status": "DISPATCHED", "action": action}
   ```
2. **The Database Query Flaw:** In [`app/db/repository_writer.py`](file:///C:/Users/RDGCC/website-intelligence-agent/app/db/repository_writer.py), `claim_job_lease()` had no `job_id` parameter:
   ```sql
   -- Legacy Unscoped SQL Subquery:
   WHERE id = (
       SELECT id FROM website_intel.enrichment_jobs
       WHERE status = 'PENDING' OR (status = 'RUNNING' AND lease_expires_at < clock_timestamp())
       ORDER BY created_at ASC
       FOR UPDATE SKIP LOCKED LIMIT 1
   )
   ```
3. **The Race Condition:**
   * When Worker 1 created Job A, Worker 2 created Job B, and Worker 3 created Job C, `claim_job_lease()` selected the globally oldest row (`ORDER BY created_at ASC LIMIT 1`).
   * If any older uncompleted/expired job existed, Worker 1 claimed that older job instead of Job A.
   * Consequently, for each worker, `active_token.job_id != job_id` evaluated to `True`.
   * Each worker inferred that another worker had taken ownership and returned `"status": "DISPATCHED"`.
   * **Result:** Neither worker executed crawling for any of the 22 eligible targets. 20 jobs were stranded in `RUNNING` lease state without any network traffic, and 2 remained in `PENDING`.

---

## 2. Code Changes & Architecture Remediation

To eliminate this ambiguity and guarantee strict job ownership, the system now implements an explicit, separate, and mandatory job-specific lease claim operation.

### 2.1 File: `app/db/repository_writer.py`
Implemented [`claim_specific_job_lease()`](file:///C:/Users/RDGCC/website-intelligence-agent/app/db/repository_writer.py#L331-L390):
* **Mandatory Parameters:** `job_id: str` (validated non-empty UUID) and `worker_id: str`.
* **Atomic Row Lock & Verification:** Uses `WHERE id = %s::uuid` in the subquery with `FOR UPDATE SKIP LOCKED`.
* **Eligibility Rule:** Row is eligible if and only if `id = %s::uuid` **AND** `(status = 'PENDING' OR (status = 'RUNNING' AND lease_expires_at < clock_timestamp()))`.
* **No Cross-Claiming:** A worker can never acquire a lease token belonging to a different target.

```python
def claim_specific_job_lease(
    self,
    job_id: str,
    worker_id: str,
    lease_duration_seconds: int = 300,
) -> Optional[JobFencingToken]:
    if not job_id or not isinstance(job_id, str) or not job_id.strip():
        raise ValueError("job_id must be a non-empty string UUID")
    if not worker_id or not isinstance(worker_id, str) or not worker_id.strip():
        raise ValueError("worker_id must be provided")

    new_lease_token = str(uuid.uuid4())

    query = """
        UPDATE website_intel.enrichment_jobs
        SET status = 'RUNNING',
            worker_id = %s,
            lease_token = %s,
            lease_expires_at = clock_timestamp() + (%s || ' seconds')::interval,
            last_heartbeat_at = clock_timestamp(),
            crawl_started_at = COALESCE(crawl_started_at, clock_timestamp())
        WHERE id = (
            SELECT id
            FROM website_intel.enrichment_jobs
            WHERE id = %s::uuid
              AND (status = 'PENDING'
                   OR (status = 'RUNNING' AND lease_expires_at < clock_timestamp()))
            FOR UPDATE SKIP LOCKED
        )
        RETURNING id, exhibitor_id, worker_id, lease_token, lease_expires_at,
                  request_sequence, canonical_origin;
    """
    # Executes atomically, commits Tx 1, and returns JobFencingToken
```

*Note:* The existing general queue-polling method [`claim_job_lease()`](file:///C:/Users/RDGCC/website-intelligence-agent/app/db/repository_writer.py#L392) is preserved as an explicitly separate operation for background queue workers, eliminating ambiguous behavior.

### 2.2 File: `app/intelligence/orchestrator.py`
Updated Step 2 in `coordinate_and_execute()` to pass the exact `job_id`:
```python
# Step 2: Claim Job Lease (Tx 1)
active_token = self.writer.claim_specific_job_lease(
    job_id=job_id,
    worker_id=worker_id,
)
if not active_token or active_token.job_id != job_id:
    return {
        "job_id": job_id,
        "status": "DISPATCHED",
        "action": action,
    }
```

---

## 3. Before-and-After Lease Lifecycle Comparison

```mermaid
flowchart TD
    subgraph Before["Before (Unscoped Race Condition)"]
        B1[Worker 1 coordinates Target A] --> B2[Inserts Job A into DB]
        B3[Worker 2 coordinates Target B] --> B4[Inserts Job B into DB]
        B2 --> B5[Worker 1 calls claim_job_lease]
        B4 --> B6[Worker 2 calls claim_job_lease]
        B5 --> B7["DB claims oldest row (Job B)"]
        B6 --> B8["DB claims row (Job A)"]
        B7 --> B9{"token.job_id == Job A?"}
        B8 --> B10{"token.job_id == Job B?"}
        B9 -- "False" --> B11["Returns DISPATCHED (Abandoned)"]
        B10 -- "False" --> B12["Returns DISPATCHED (Abandoned)"]
    end

    subgraph After["After (Scoped Job Claiming)"]
        A1[Worker 1 coordinates Target A] --> A2[Inserts Job A into DB]
        A3[Worker 2 coordinates Target B] --> A4[Inserts Job B into DB]
        A2 --> A5["Worker 1 calls claim_specific_job_lease(Job A)"]
        A4 --> A6["Worker 2 calls claim_specific_job_lease(Job B)"]
        A5 --> A7["DB locks & claims strictly Job A"]
        A6 --> A8["DB locks & claims strictly Job B"]
        A7 --> A9["token.job_id strictly == Job A"]
        A8 --> A10["token.job_id strictly == Job B"]
        A9 --> A11["Worker 1 Crawls & Extracts Target A"]
        A10 --> A12["Worker 2 Crawls & Extracts Target B"]
    end
```

---

## 4. Concurrency & Fencing Test Suite (Phase C)

A dedicated, deterministic test suite was implemented in [`tests/test_milestone4_4_4_9e_concurrency_remediation.py`](file:///C:/Users/RDGCC/website-intelligence-agent/tests/test_milestone4_4_4_9e_concurrency_remediation.py) containing **11 rigorous tests**:

| Test Class | Test Case | Invariant Validated | Outcome |
| :--- | :--- | :--- | :---: |
| **`TestSpecificJobLeaseClaimingBasics`** | `test_job_id_must_be_provided` | Empty or `None` `job_id` raises `ValueError`. | ✅ PASSED |
| | `test_worker_id_must_be_provided` | Empty or `None` `worker_id` raises `ValueError`. | ✅ PASSED |
| | `test_claim_specific_job_lease_success` | Valid `job_id` returns properly structured `JobFencingToken`. | ✅ PASSED |
| | `test_claim_specific_job_lease_returns_none_when_ineligible_or_locked` | Locked or completed job safely returns `None`. | ✅ PASSED |
| **`TestConcurrentMultiWorkerClaiming`** | `test_three_workers_claiming_three_distinct_jobs` | 3 concurrent threads claim 3 distinct jobs. Zero cross-job claims. | ✅ PASSED |
| | `test_two_workers_competing_for_single_job` | 2 concurrent workers compete for 1 job: exactly 1 wins, 1 receives `None`. | ✅ PASSED |
| **`TestOrchestratorContract`** | `test_orchestrator_passes_job_id_to_specific_claim` | Orchestrator Step 2 strictly invokes `claim_specific_job_lease(job_id)`. | ✅ PASSED |
| **`TestFencingAndLifecycle`** | `test_expired_lease_can_be_reclaimed_by_new_worker` | Job with expired lease is atomically re-claimable. | ✅ PASSED |
| | `test_active_unexpired_lease_cannot_be_hijacked` | Job with active unexpired lease returns `None` (anti-hijacking). | ✅ PASSED |
| | `test_transaction_rollback_during_failed_claim` | DB exceptions rollback transaction cleanly and raise `DatabaseQueryError`. | ✅ PASSED |
| | `test_general_queue_claim_operation_remains_distinct` | General `claim_job_lease` remains separate and isolated. | ✅ PASSED |

---

## 5. Pilot 2 Incident Reconciliation Audit (Phase D)

A read-only audit of all 25 jobs created during Pilot 2 was conducted on `neondb`:

### Current State Classification

```
Total Pilot 2 Jobs: 25
├── Permanent Failures: 3 (12%)
│   ├── ac81cb2f-e79b-4b36-871d-cbefbef03af1 (Almed Equipments: DNS resolution failed [Errno 11001])
│   ├── 0748cc15-258e-4996-937e-c58ce3649416 (Anasuya Scientific: Unrelated domain redirect rejected)
│   └── ef59b642-708b-429c-902b-9dabeb18d241 (Apurva water: DNS resolution failed [Errno 11002])
├── Pending and Unclaimed: 2 (8%)
│   ├── 965a81ea-b9fc-4730-b3a8-c3a0815e379a (Armacell India Pvt Ltd)
│   └── 1eb4b5dd-8bb4-449d-bfd0-93f97c3f8d2c (ART Instruments INC)
└── Running with Expired Lease: 20 (80%)
    └── All 20 jobs have lease_expires_at < clock_timestamp() (Expired by > 15 minutes)
```

### Safe Reconciliation Procedure (Design Only — Not Executed)
To safely recover these jobs in a subsequent authorized execution:
1. **Never Reuse Stale Tokens:** Each worker generating a recovery claim generates a cryptographically random UUIDv4 `new_lease_token`.
2. **Atomic Transition of Expired Leases:** Because all 20 running jobs have expired leases (`lease_expires_at < clock_timestamp()`), calling `create_or_attach_enrichment_job()` will atomically transition the expired leases to `FAILED` with error code `LEASE_TIMEOUT` under the exhibitor advisory lock (`pg_advisory_xact_lock`), and spawn fresh jobs with incremented monotonic request sequences.
3. **No Modification of Permanent Failures:** The 3 permanent failures will not be retried (`retryable = FALSE`).
4. **Preserved History:** Attempt counters and error summaries will monotonically link to `parent_job_id`.

---

## 6. Complete Test Suite Verification (Phase E)

The complete application test suite was executed:

```
============================= test session starts =============================
platform win32 -- Python 3.11.7, pytest-9.2.0, pluggy-1.7.0
rootdir: C:\Users\RDGCC\website-intelligence-agent
configfile: pytest.ini
collected 614 items / 6 deselected / 608 selected

tests\test_agent.py ..........................                           [  4%]
tests\test_array_parameter_sync.py .........                             [  5%]
tests\test_cli.py ..........................                             [ 10%]
tests\test_crawler.py .................................................. [ 18%]
....................                                                     [ 21%]
tests\test_db_config.py ...                                              [ 22%]
tests\test_migrations.py ..............                                  [ 24%]
tests\test_milestone4_1.py ......................                        [ 27%]
tests\test_milestone4_2.py ................................              [ 33%]
tests\test_milestone4_3_contacts.py ...................                  [ 36%]
tests\test_milestone4_3_locations.py .................                   [ 39%]
tests\test_milestone4_4_4_9c_remediation.py .......................      [ 42%]
tests\test_milestone4_4_4_9d_pilot.py ........                           [ 44%]
tests\test_milestone4_4_4_9e_concurrency_remediation.py ...........      [ 46%]
tests\test_milestone4_4_extraction.py .................................. [ 51%]
.........................................                                [ 58%]
tests\test_milestone4_4_models.py ...............................        [ 63%]
tests\test_milestone4_4_pipeline.py .................................... [ 69%]
...                                                                      [ 69%]
tests\test_operational_reliability.py .................................. [ 75%]
...................                                                      [ 78%]
tests\test_persistence_integration.py ..............................     [ 83%]
tests\test_repository_reader.py .......                                  [ 84%]
tests\test_retriever_service.py ....                                     [ 85%]
tests\test_security_core.py ............................................ [ 92%]
.............................................                            [100%]

===================== 608 passed, 6 deselected in 10.01s ======================
```

* **Regression Test Outcome:** **608 passed, 0 failures, 6 deselected (live persistence contract tests requiring live DB)**.

---

## 7. Remaining Risks & Controlled Rerun Recommendation

### Remaining Operational Risks
1. **Web Host Availability:** During Pilot 2, 3 exhibitors had invalid DNS or hostile cross-domain redirects. Out of 25 exhibitors, achieving the $\ge 70\%$ target requires at least 18 successful profiles, allowing a maximum of 7 external web host failures.
2. **Lease Cleanup Timing:** Stale leases are transitioned on-demand when `create_or_attach_enrichment_job()` interacts with the exhibitor. Because all 20 running jobs are already expired, the rerun will cleanly transition them.

### Recommended Controlled Rerun Procedure
1. Request operator authorization for a rerun of Pilot 2 with the remediated codebase.
2. The batch command will be executed with `max_workers = 3`:
   ```powershell
   cd C:\Users\RDGCC\website-intelligence-agent; $env:PYTHONPATH='.'; .\.venv\Scripts\python -m app.main enrich-batch --max-workers 3 --json --exhibitor-ids a4bef2ff-afb0-4446-9407-371eb13b6254 99aeb051-08d0-4c9f-9992-11a3ea282640 fdb65125-7713-4f04-883b-9ccc3464a7ca 7aeeaa91-0590-49ec-8975-7bc08e019424 91cd4d9d-0aa2-44ec-8d99-a562a797529c 1f505008-27aa-49da-8270-31975c98926f 42eedaf4-6860-4c89-b40a-7a4bf64cc461 0c916739-0b6f-4a85-a187-cc92d6414a60 ac81cb2f-e79b-4b36-871d-cbefbef03af1 80cfb7e7-82ba-4180-be79-36363ce5f831 b1f0ee15-ccc9-4972-8d8f-1e8b3f58792a 13efee8f-c96e-438d-86c5-206284e83f15 ae154046-ce8a-4ea9-9922-f4c0c3fd2aa1 af7cc933-7744-474a-b504-a20b20111f75 58119f97-2b81-4957-a375-c85fa4279acf 0748cc15-258e-4996-937e-c58ce3649416 49d7cb5f-739b-4deb-92a3-0977cf0a6eae ce350795-2090-4544-80b8-c81776c8c1de d2b4b3ba-5d44-4fa4-a35d-33fdcf41c544 ef59b642-708b-429c-902b-9dabeb18d241 3fb3fedf-11c8-47b8-b27d-3ee53314f555 6c968c17-ac5c-44c7-8e38-c69ff1c3d1ef 965a81ea-b9fc-4730-b3a8-c3a0815e379a 35d319a2-5579-4667-8a69-baba38a8bf1f 1eb4b5dd-8bb4-449d-bfd0-93f97c3f8d2c
   ```
3. Each worker will claim strictly its own assigned target job via `claim_specific_job_lease()`.
4. Monitor live crawls and perform a post-rerun SQL audit to verify the $\ge 70\%$ completion target.
