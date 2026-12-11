# Milestone 4.4.4.7C — Gate 7: End-to-End Live Orchestration Smoke Test Report

**Project:** Universal Exhibitor Intelligence Platform  
**Subsystem:** Agent 2 — Website Intelligence Agent  
**Execution Date:** 2026-11-11  
**Target Database:** Neon PostgreSQL (`neondb`)  
**Overall Result:** **BLOCKED (Outbound HTTPS TLS Verification Defect in `SafeDNSAdapter`)**  
**Database Persistence & Safety Result:** **PASS (Controlled Error Lifecycle Executed, 100% Cleanup Restoration)**

---

## 1. Executive Summary

Milestone 4.4.4.7C executed a live, controlled end-to-end integration test of the newly implemented `WebsiteIntelligenceAgent.enrich_exhibitor()` against the live Neon PostgreSQL database (`neondb`), using exclusively the pre-existing synthetic exhibitor fixture `00000000-0000-4000-a000-000000000001` (`__SYNTHETIC_TEST_EXHIBITOR__`).

### Primary Findings:
1. **Preflight Verification (PASS):**
   - Connected to Neon PostgreSQL via SSL (`conn.pgconn.ssl_in_use: True`, `sslmode=require`).
   - Authenticated exclusively as runtime role `website_intel_app`.
   - Verified the dedicated synthetic exhibitor fixture in `exhibitor_scraper.exhibitors`.
   - Verified that all 12 business tables in `website_intel` started at an exact baseline of **0 rows**.
2. **Top-Level Orchestration Execution (BLOCKED on Outbound HTTPS):**
   - `WebsiteIntelligenceAgent.enrich_exhibitor()` successfully read the synthetic exhibitor from Agent 1.
   - When probing `https://example.com`, the underlying socket-pinning adapter [`SafeDNSAdapter`](file:///C:/Users/RDGCC/website-intelligence-agent/app/core/security/safe_adapter.py) encountered an SSL verification error:
     `[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: unable to get local issuer certificate (_ssl.c:1006)`.
   - **Root Cause Identified:** In [`app/core/security/safe_adapter.py`](file:///C:/Users/RDGCC/website-intelligence-agent/app/core/security/safe_adapter.py#L332-L340), when `verify is True`, `SafeDNSAdapter.send()` sets `pool_kwargs["cert_reqs"] = ssl.CERT_REQUIRED`, but omits setting `pool_kwargs["ca_certs"] = certifi.where()`. On Windows, Python's OpenSSL cannot locate a default system CA directory, causing outbound HTTPS connections to fail certificate verification unless `certifi` CA certs are explicitly supplied to urllib3 pool kwargs.
3. **Controlled Error Lifecycle & Persistence (PASS):**
   - In accordance with the Phase 4 error-handling contract, the orchestrator did not crash or silently swallow the error.
   - It created a live enrichment job (`1bb84c11-8cf9-4829-b183-943dfbeef228`, sequence 46).
   - It recorded a structured error record in `website_intel.enrichment_errors` (`id = 5`, stage `CANONICALIZATION`, code `INVALID_OR_BLOCKED_DOMAIN`).
   - It updated the job status in `website_intel.enrichment_jobs` to `FAILED`.
   - It returned a structured dictionary with `status="FAILED"`.
4. **Controlled Cleanup and Baseline Restoration (PASS):**
   - Using the approved migration-role cleanup path, all test-generated records were deleted.
   - All 12 `website_intel` business tables were re-queried and confirmed restored to **0 rows**.
   - Agent 1 synthetic fixture was re-queried and confirmed **100% intact**.
5. **Safety Boundary Adherence:**
   - In strict compliance with Section 6 of the prompt ("If a code defect prevents the test from running, do not silently modify code. Stop, document the failure, and recommend a separate local implementation milestone"), no source code changes were made during this test.

---

## 2. Synthetic Test Fixture Identity

| Attribute | Expected Value | Verified Live Value | Integrity Status |
|---|---|---|---|
| **Exhibitor UUID** | `00000000-0000-4000-a000-000000000001` | `00000000-0000-4000-a000-000000000001` | **MATCH** |
| **Company Name** | `__SYNTHETIC_TEST_EXHIBITOR__` | `__SYNTHETIC_TEST_EXHIBITOR__` | **MATCH** |
| **Normalized Name** | `synthetic test exhibitor` | `synthetic test exhibitor` | **MATCH** |
| **Website URL** | `https://example.com` | `https://example.com` | **MATCH** |
| **Table** | `exhibitor_scraper.exhibitors` | `exhibitor_scraper.exhibitors` | **MATCH** |

---

## 3. Preflight & Connection Verification

- **PostgreSQL Version:** `PostgreSQL 18.6 (ac70818) on aarch64-unknown-linux`
- **Database:** `neondb`
- **Application User:** `website_intel_app` (confirmed via `SELECT current_user, session_user;`)
- **Connection SSL Status:** `conn.pgconn.ssl_in_use: True` (`POSTGRES_SSLMODE=require`)
- **Agent 1 Access Mode:** Verified read-only access (SELECT-only on `exhibitor_scraper` schema).

---

## 4. Orchestrator Execution Details

```python
agent = WebsiteIntelligenceAgent(max_workers=1)
result = agent.enrich_exhibitor("00000000-0000-4000-a000-000000000001")
```

### Returned Result:
```json
{
  "exhibitor_id": "00000000-0000-4000-a000-000000000001",
  "company_name": "__SYNTHETIC_TEST_EXHIBITOR__",
  "website_url": "https://example.com",
  "canonical_origin": null,
  "status": "FAILED",
  "job_id": "1bb84c11-8cf9-4829-b183-943dfbeef228",
  "profile_id": null,
  "pages_crawled": 0,
  "completeness_score": null,
  "confidence_score": null,
  "error": "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: unable to get local issuer certificate (_ssl.c:1006)",
  "action": null,
  "profile": null
}
```

---

## 5. Live Database Evidence of Controlled Failure Handling

Before cleanup, independent read-back queries verified that the orchestrator followed the canonical error recording lifecycle:

### 5.1 Enrichment Job Record (`website_intel.enrichment_jobs`)
```sql
SELECT id, exhibitor_id, status, request_sequence, total_targets, error_summary, created_at, finished_at
FROM website_intel.enrichment_jobs
WHERE id = '1bb84c11-8cf9-4829-b183-943dfbeef228';
```
**Row returned:**
- `id`: `1bb84c11-8cf9-4829-b183-943dfbeef228`
- `exhibitor_id`: `00000000-0000-4000-a000-000000000001`
- `status`: `FAILED`
- `request_sequence`: `46`
- `total_targets`: `1`
- `error_summary`: `[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: unable to get local issuer certificate (_ssl.c:1006)`
- `created_at`: `2026-11-11 04:47:23.822359+00`
- `finished_at`: `2026-11-11 04:47:27.066270+00`

### 5.2 Enrichment Error Record (`website_intel.enrichment_errors`)
```sql
SELECT id, job_id, exhibitor_id, error_stage, error_code, error_message, retryable, created_at
FROM website_intel.enrichment_errors
WHERE job_id = '1bb84c11-8cf9-4829-b183-943dfbeef228';
```
**Row returned:**
- `id`: `5`
- `job_id`: `1bb84c11-8cf9-4829-b183-943dfbeef228`
- `exhibitor_id`: `00000000-0000-4000-a000-000000000001`
- `error_stage`: `CANONICALIZATION`
- `error_code`: `INVALID_OR_BLOCKED_DOMAIN`
- `error_message`: `[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: unable to get local issuer certificate (_ssl.c:1006)`
- `retryable`: `False`
- `created_at`: `2026-11-11 04:47:26.242249+00`

---

## 6. Detailed Root Cause Analysis

### Investigation
In Python on Windows, `requests.get("https://example.com")` succeeds because `requests` automatically passes `certifi.where()` as the default CA bundle to urllib3 pool managers.

However, Agent 2 uses a custom socket-pinning adapter [`SafeDNSAdapter`](file:///C:/Users/RDGCC/website-intelligence-agent/app/core/security/safe_adapter.py) that bypasses standard urllib3 pool construction to enforce physical IP pinning:

```python
# app/core/security/safe_adapter.py, lines 332-340:
pool_kwargs = {}
if scheme == "https":
    if isinstance(verify, str):
        pool_kwargs["ca_certs"] = verify
        pool_kwargs["cert_reqs"] = ssl.CERT_REQUIRED
    elif verify is True:
        pool_kwargs["cert_reqs"] = ssl.CERT_REQUIRED
        # BUG: Does NOT set pool_kwargs["ca_certs"] = certifi.where()!
    elif verify is False:
        pool_kwargs["cert_reqs"] = ssl.CERT_NONE
```

When `verify is True`, urllib3 creates `PinnedHTTPSConnectionPool` without `ca_certs`. On Windows, OpenSSL cannot locate a system CA directory, leading directly to `[SSL: CERTIFICATE_VERIFY_FAILED]`.

When tested with explicit `certifi.where()`:
```python
session = SafeSession()
# verify=True -> FAILS with SSL: CERTIFICATE_VERIFY_FAILED
# verify=certifi.where() -> SUCCEEDS with HTTP 200 OK
```

---

## 7. Before-and-After Row Counts (All 12 Business Tables)

| Table Name | Preflight Baseline | Peak Count During Test | Post-Cleanup Count | Restoration Status |
|---|:---:|:---:|:---:|:---:|
| `website_intel.enrichment_jobs` | 0 | 1 | **0** | **MATCHES BASELINE** |
| `website_intel.company_profiles` | 0 | 0 | **0** | **MATCHES BASELINE** |
| `website_intel.company_products` | 0 | 0 | **0** | **MATCHES BASELINE** |
| `website_intel.company_industries` | 0 | 0 | **0** | **MATCHES BASELINE** |
| `website_intel.company_locations` | 0 | 0 | **0** | **MATCHES BASELINE** |
| `website_intel.company_contacts` | 0 | 0 | **0** | **MATCHES BASELINE** |
| `website_intel.technology_stacks` | 0 | 0 | **0** | **MATCHES BASELINE** |
| `website_intel.crawled_pages` | 0 | 0 | **0** | **MATCHES BASELINE** |
| `website_intel.enrichment_errors` | 0 | 1 | **0** | **MATCHES BASELINE** |
| `website_intel.enrichment_subscribers` | 0 | 0 | **0** | **MATCHES BASELINE** |
| `website_intel.technology_stacks_historical_archive` | 0 | 0 | **0** | **MATCHES BASELINE** |
| `website_intel.crawled_pages_historical_archive` | 0 | 0 | **0** | **MATCHES BASELINE** |

---

## 8. Agent 1 Fixture Verification Post-Test

Executed query via fresh connection:
```sql
SELECT id, company_name, website FROM exhibitor_scraper.exhibitors WHERE id = '00000000-0000-4000-a000-000000000001';
```
**Result:**
- `id`: `00000000-0000-4000-a000-000000000001`
- `company_name`: `__SYNTHETIC_TEST_EXHIBITOR__`
- `website`: `https://example.com`
- **Status:** **100% INTACT & UNMODIFIED**.

---

## 9. Conclusion & Recommended Next Milestone

### Summary
The Gate 7 smoke test successfully confirmed:
1. Agent 1 retrieval via `website_intel_app` works cleanly against live Neon PostgreSQL.
2. The orchestrator's error-handling, job lifecycle, and error-auditing paths work end-to-end against live PostgreSQL.
3. The database was 100% restored to its clean 0-row baseline, and the synthetic fixture was preserved.
4. An isolated code defect in `SafeDNSAdapter` prevents outbound HTTPS certificate resolution on Windows.

In strict compliance with the milestone boundaries, the defect was NOT silently patched in place.

### Recommended Next Milestone:
**Milestone 4.4.4.7D — SafeDNSAdapter Default CA Bundle Resolution & Gate 7 Re-execution**
1. Update [`app/core/security/safe_adapter.py`](file:///C:/Users/RDGCC/website-intelligence-agent/app/core/security/safe_adapter.py) to set `pool_kwargs["ca_certs"] = certifi.where()` when `verify is True` and no explicit CA bundle is provided.
2. Add a focused unit test in `tests/test_security_core.py` verifying default CA bundle propagation.
3. Re-run Gate 7 to verify end-to-end live crawling, extraction, persistence, and profile read-back of `__SYNTHETIC_TEST_EXHIBITOR__` against Neon PostgreSQL.
