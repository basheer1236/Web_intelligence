# Milestone 4.4.4.6B — Gate 5 Resumed Live Persistence Integration Smoke Test

**Execution Date:** 2026-11-10  
**Target Environment:** Neon PostgreSQL 18.6 (`neondb` on AWS `us-east-2`)  
**Target Fixture:** Dedicated Agent 1 Synthetic Exhibitor UUID `00000000-0000-4000-a000-000000000001` (`__SYNTHETIC_TEST_EXHIBITOR__`)  
**Execution Status:** **HALTED SAFELY (PostgreSQL Parameterized Syntax Error Identified)**

---

## 1. Executive Summary

Milestone 4.4.4.6B was executed to resume Gate 5 (Live Persistence Integration Smoke Test) against live Neon PostgreSQL (`neondb`) following the code-to-schema alignment performed in Milestone 4.4.4.6A.

- **Phase 0 (Preflight & Safety Checks):** **PASSED (100%)**
  - Confirmed connected to `neondb` with SSL active.
  - Confirmed authenticated runtime role is `website_intel_app` (least privilege, non-migration).
  - Confirmed all 4 Agent 1 tables exist in `exhibitor_scraper`.
  - Confirmed dedicated synthetic fixture `00000000-0000-4000-a000-000000000001` exists and is the only exhibitor in `exhibitor_scraper.exhibitors`.
  - Confirmed initial baseline row count across all 12 `website_intel` business tables is **0**.

- **Phase 1 (Job Creation and Lifecycle):** **PASSED (100%)**
  - Successfully created synthetic enrichment job `45503426-202b-468f-bed7-bac0070d6561` with sequence 41.
  - Verified `PENDING` state via fresh runtime connection.
  - Successfully claimed job lease via `worker-smoke-a64ee81a` with lease duration of 300s.
  - Verified `RUNNING` state and lease expiration timestamp via fresh runtime connection.

- **Phase 2, 3 & 4 (Profile, Child Snapshots & Technology Persistence):** **HALTED ON SQL SYNTAX ERROR**
  - `finalize_and_promote_profile()` raised `DatabaseQueryError` caused by `psycopg.errors.SyntaxError: syntax error at or near "$2"` inside `_sync_company_industries()`.

In accordance with strict safety constraints (*"If another code/schema discrepancy appears, STOP immediately. Do not patch code during live execution"*), execution was immediately halted.

- **Post-Halt Cleanup & State Verification:**
  - The single uncommitted test job `45503426-202b-468f-bed7-bac0070d6561` was deleted using the migration role.
  - All 12 business tables in `website_intel` are confirmed restored to **0 rows**.
  - Agent 1 synthetic fixture `00000000-0000-4000-a000-000000000001` remains **100% intact**.

---

## 2. Root Cause Analysis

### Error Trace
```text
Traceback (most recent call last):
  File "C:\Users\RDGCC\website-intelligence-agent\app\db\repository_writer.py", line 713, in finalize_and_promote_profile
    self._sync_company_industries(cur, target_profile_id, req.industries)
  File "C:\Users\RDGCC\website-intelligence-agent\app\db\repository_writer.py", line 760, in _sync_company_industries
    cur.execute(
  File "C:\Users\RDGCC\website-intelligence-agent\.venv\Lib\site-packages\psycopg\cursor.py", line 117, in execute
    raise ex.with_traceback(None)
psycopg.errors.SyntaxError: syntax error at or near "$2"
LINE 1: ..._industries WHERE profile_id = $1 AND vertical_id NOT IN $2;
                                                                    ^
```

### Technical Detail
In `app/db/repository_writer.py`:
```python
# Lines 758-763:
incoming_vids = [ind.vertical_id for ind in industries]
if incoming_vids:
    cur.execute(
        "DELETE FROM website_intel.company_industries WHERE profile_id = %s AND vertical_id NOT IN %s;",
        (profile_id, tuple(incoming_vids)),
    )
```
and
```python
# Lines 877-881:
incoming_addrs = [loc.raw_address for loc in locations]
if incoming_addrs:
    cur.execute(
        "DELETE FROM website_intel.company_locations WHERE profile_id = %s AND raw_address NOT IN %s;",
        (profile_id, tuple(incoming_addrs)),
    )
```

In PostgreSQL, parameterizing an `IN` or `NOT IN` clause with a tuple/list via psycopg generates `... NOT IN $2`. In PostgreSQL syntax, `$2` is treated as a single parameter or record, which is a syntax error because PostgreSQL expects `NOT IN ($2, $3...)` or the standard array containment operator `NOT (vertical_id = ANY($2))` or `vertical_id != ALL($2)`.

Notice that `_sync_company_products` and `_sync_company_contacts` avoid this issue by querying existing records first and deleting only the diff keys:
```python
incoming_keys = [(p.product_name, p.offering_type) for p in products]
if incoming_keys:
    cur.execute("SELECT product_name, offering_type FROM website_intel.company_products WHERE profile_id = %s;", (profile_id,))
    existing = [(r["product_name"], r["offering_type"]) for r in cur.fetchall()]
    for name, otype in existing:
        if (name, otype) not in incoming_keys:
            cur.execute(
                "DELETE FROM website_intel.company_products WHERE profile_id = %s AND product_name = %s AND offering_type = %s;",
                (profile_id, name, otype),
            )
```

Alternatively, PostgreSQL natively supports array containment with psycopg 3:
```python
cur.execute(
    "DELETE FROM website_intel.company_industries WHERE profile_id = %s AND NOT (vertical_id = ANY(%s));",
    (profile_id, incoming_vids),
)
```

---

## 3. Post-Execution Database Verification

| Database Object | Target / Expectation | Verified Post-Halt State | Status |
| :--- | :--- | :--- | :--- |
| `website_intel.enrichment_jobs` | 0 rows | **0 rows** | **RESTORED** |
| `website_intel.company_profiles` | 0 rows | **0 rows** | **RESTORED** |
| `website_intel.company_products` | 0 rows | **0 rows** | **RESTORED** |
| `website_intel.company_industries` | 0 rows | **0 rows** | **RESTORED** |
| `website_intel.company_locations` | 0 rows | **0 rows** | **RESTORED** |
| `website_intel.company_contacts` | 0 rows | **0 rows** | **RESTORED** |
| `website_intel.technology_stacks` | 0 rows | **0 rows** | **RESTORED** |
| `website_intel.crawled_pages` | 0 rows | **0 rows** | **RESTORED** |
| `website_intel.enrichment_errors` | 0 rows | **0 rows** | **RESTORED** |
| `website_intel.enrichment_subscribers` | 0 rows | **0 rows** | **RESTORED** |
| `website_intel.technology_stacks_historical_archive` | 0 rows | **0 rows** | **RESTORED** |
| `website_intel.crawled_pages_historical_archive` | 0 rows | **0 rows** | **RESTORED** |
| `exhibitor_scraper.exhibitors` | 1 row (`00000000-0000-4000-a000-000000000001`) | **1 row** (`__SYNTHETIC_TEST_EXHIBITOR__`) | **INTACT** |

---

## 4. Remediation Plan

To enable Gate 5 to complete smoothly across all 8 phases:

1. **Update `_sync_company_industries()` in `app/db/repository_writer.py`:**
   Replace:
   ```python
   cur.execute(
       "DELETE FROM website_intel.company_industries WHERE profile_id = %s AND vertical_id NOT IN %s;",
       (profile_id, tuple(incoming_vids)),
   )
   ```
   With standard PostgreSQL array matching:
   ```python
   cur.execute(
       "DELETE FROM website_intel.company_industries WHERE profile_id = %s AND NOT (vertical_id = ANY(%s));",
       (profile_id, incoming_vids),
   )
   ```

2. **Update `_sync_company_locations()` in `app/db/repository_writer.py`:**
   Replace:
   ```python
   cur.execute(
       "DELETE FROM website_intel.company_locations WHERE profile_id = %s AND raw_address NOT IN %s;",
       (profile_id, tuple(incoming_addrs)),
   )
   ```
   With standard PostgreSQL array matching:
   ```python
   cur.execute(
       "DELETE FROM website_intel.company_locations WHERE profile_id = %s AND NOT (raw_address = ANY(%s));",
       (profile_id, incoming_addrs),
   )
   ```

3. **Verify via Integration Test:**
   Add test coverage for non-empty `industries` and `locations` in `tests/test_live_persistence_contract.py`.
