# AGENT 2 — PHASE 3.1.1: BACKUP AND ROLLBACK HARDENING REPORT

**Repository:** `C:\Users\RDGCC\website-intelligence-agent`  
**Date:** 2026-12-11  
**Execution Mode:** Preparation-only (no production writes, no re-enrichment, no migrations, no Agent 1 changes)

---

## 1. Actual Backup Scope & Integrity Verification

A restorable, read-only JSON backup for all **8 target exhibitor UUIDs** was created and independently verified against live PostgreSQL:

- **Backup File:** `C:\Users\RDGCC\website-intelligence-agent\evaluation\phase3_1_backup\phase3_1_targets_backup_20261211_051159.json`
- **File SHA-256:** `4d0bed50f064afd504d962f7ec6b17b4fc8e390a3888da691839cabe1f3de898`
- **Target Exhibitor UUIDs (8):**
  - `7d1ca067-0e87-4e9b-9c58-2778588e5e97` (Birchall Tea Imporient (U.K.) Ltd)
  - `38a36e88-50e0-4523-a774-60ddfb113b40` (Boulevard 154, Boulevard 154l)
  - `0aed0777-efdc-421c-846d-e97ebe6a9498` (Closma Architectural Hardware)
  - `cc209de7-4469-4da1-9f7e-dc184157b35f` (Confexhall B030 C039)
  - `be949424-168c-4682-8f32-0e9f3f6074d8` (Dorfix International)
  - `97278d1b-1ebc-4d9a-89a4-395802e400db` (Mehta Hitech Industries)
  - `02f2192e-3426-4a1d-904d-6e2529d5d0c8` (Raj Glass Machines — backup included, excluded from auto-re-enrichment)
  - `acc1b778-88e3-4e62-9560-3781cb868dd8` (True Colors Solutions & Technologies India)

| Table (`website_intel.*`) | Backed-Up Rows | Table SHA-256 |
|---|---:|---|
| `company_profiles` | 8 | `b3a620e1061b76dd79be6f2a58ee310e0dfe615630b1da311677cb28026ba7f6` |
| `enrichment_jobs` | 8 | `7f9e7c5712ce25eb56b75df957baa6c966ce160c166efe9c8e479e8f7cfb247c` |
| `crawled_pages` | 113 | `52c5d707792f88f69cc96340548f3378109e786fa3cc0cadc644a245a28d69c9` |
| `company_contacts` | 84 | `7e0b1da187a9a77de1e2f7289637f0d994f9e8693d6b05c15039db5fd2ce75ca` |
| `company_industries` | 17 | `edd8b7e85838a9ac164b36b07289e07b1b68b36760560755680900d7bf42814d` |
| `company_products` | 178 | `a723dfc36067eefb8fe81d12acc36e5051898a4491c616bd40f416d458699766` |
| `company_locations` | 2 | `8dd872af42d417ca058031637d877ef9a4bb089afbd497d149ae9fb6bcfacc37` |
| `technology_stacks` | 28 | `57d54ba6021e3ea1e03cbbcc092d7d56c6e6361369ff80fed1ac702f70efc1ed` |
| **Total** | **438** | Verified (`verified_match: true`) |

---

## 2. Database Relationship Mapping (`pg_constraint`)

Verified directly from `pg_constraint` on `website_intel`:
- `enrichment_jobs`: `exhibitor_id -> exhibitor_scraper.exhibitors(id) ON DELETE RESTRICT`; `source_scrape_job_id -> exhibitor_scraper.scrape_jobs(id) ON DELETE RESTRICT`; `parent_job_id -> enrichment_jobs(id) ON DELETE SET NULL`.
- `company_profiles`: `exhibitor_id -> exhibitor_scraper.exhibitors(id) ON DELETE RESTRICT`; `job_id -> enrichment_jobs(id) ON DELETE RESTRICT`.
- `crawled_pages`: `job_id -> enrichment_jobs(id) ON DELETE CASCADE`; `profile_id -> company_profiles(id) ON DELETE CASCADE`.
- `company_contacts`, `company_industries`, `company_locations`, `company_products`, `technology_stacks`: `profile_id -> company_profiles(id) ON DELETE CASCADE`.
- `enrichment_errors`, `enrichment_subscribers`: `job_id -> enrichment_jobs(id) ON DELETE CASCADE`.

---

## 3. Hardened Rollback Procedure

Resetting `is_latest` alone is **insufficient** when a partial batch, bad profile promotion, or child-record anomaly occurs. Full transactional restore order inside `BEGIN; ... COMMIT;`:

1. **Crawl fails / Process stops mid-batch:** Prior `company_profiles` (`is_latest = TRUE`) and child tables remain untouched by `repository_writer.py`. Any partial `enrichment_jobs` rows can be left as `FAILED` for audit or cleaned up by `job_id`.
2. **Incorrect profile promotion / Missing or duplicated child records / Incorrect people changes:**
   - Identify new `profile_id`s created for `target_exhibitor_ids` that are **not** in `manifest.target_profile_ids`.
   - Delete child rows referencing new `profile_id`s (`crawled_pages`, `company_contacts`, `company_industries`, `company_products`, `company_locations`, `technology_stacks` — or rely on `ON DELETE CASCADE` when deleting the bad `company_profiles` rows).
   - Delete the bad `company_profiles` rows (`ON DELETE RESTRICT` requires deleting `company_profiles` **before** deleting any newly created `enrichment_jobs`).
   - Re-insert/restore exact backed-up `company_profiles` (`is_latest = TRUE`, `business_overview`, scores) and child rows from `phase3_1_targets_backup_20261211_051159.json`.
   - Recompute per-table SHA-256 checksums and verify exact match against `manifest.table_sha256`.

---

## 4. Leadership Carry-Forward & Shared-Domain Protection

- **Carry-Forward Protection (`repository_writer.py:1635-1691`, `assessor.py`, `service.py`):**
  - Unreconfirmed legacy people retain their original `source_url` and `evidence_history` and are tagged `carried_forward = True`, `reconfirmed_in_latest_crawl = False`, `verification_state = "CARRIED_FORWARD"`, `team_verification_reason = "CARRIED_FORWARD_NOT_RECONFIRMED"`.
  - `DataQualityAssessor` classifies leadership as `CARRIED_FORWARD` (never `VERIFIED`), and `CompanyProfileResponse` exposes `team_verification_status`, `team_verification_reason`, `data_quality`, and `manual_review_reasons`.
- **Shared-Domain Protection:** `Raj Glass Machines` (`02f2192e-3426-4a1d-904d-6e2529d5d0c8`) shares `https://mehtaindia.com` with `Mehta Hitech Industries` and is **explicitly excluded** from the `RE_ENRICH` batch so Mehta Hitech leadership cannot be misattributed to Raj Glass Machines.

---

## 5. Isolated Recovery Test Results

- **`tests/test_phase3_1_1_recovery_hardening.py` + `tests/test_architecture_refactor_integrity.py` + `tests/test_phase2_dq_remediation.py` + `tests/test_phase2_3_freshness_correction.py`:** **26 passed, 0 failed** (`0.75s`) — covering successful re-enrichment, failed re-enrichment, partial batch completion, bad profile promotion, atomic child-record failure rollback, full backup checksum restoration, carry-forward provenance, and `Raj Glass Machines` exclusion.
- **Persistence & Live Contract (`tests/test_persistence_integration.py`, `tests/test_live_persistence_contract.py`):** **36 passed, 0 failed** (verified prior to adding `test_phase3_1_1_recovery_hardening.py`; zero application code changed).

---

## 6. Remaining Risks

1. **Legacy False-Positive Names Retained as `CARRIED_FORWARD`:** If a `RE_ENRICH` target has no public team page, carry-forward protection preserves the old false-positive names with `verification_state = "CARRIED_FORWARD"` (unverified) rather than deleting them; Agent 3 must filter out `CARRIED_FORWARD` when listing confirmed leaders.
2. **External Website Availability:** Live websites for the 7 `RE_ENRICH` targets may rate-limit or block crawls at execution time (mitigated by `SafeSession`, bounded retries, and non-destructive failure handling).

---

## 7. Proposed Production Execution Commands (For Later Approval)

```powershell
Set-Location C:\Users\RDGCC\website-intelligence-agent
.\.venv\Scripts\python.exe -m app.main enrich-batch `
  --exhibitor-ids `
    7d1ca067-0e87-4e9b-9c58-2778588e5e97 `
    38a36e88-50e0-4523-a774-60ddfb113b40 `
    0aed0777-efdc-421c-846d-e97ebe6a9498 `
    cc209de7-4469-4da1-9f7e-dc184157b35f `
    be949424-168c-4682-8f32-0e9f3f6074d8 `
    97278d1b-1ebc-4d9a-89a4-395802e400db `
    acc1b778-88e3-4e62-9560-3781cb868dd8
```

*(Note: `02f2192e-3426-4a1d-904d-6e2529d5d0c8` — `Raj Glass Machines` — is intentionally omitted.)*

---

**READY_FOR_PRODUCTION_APPROVAL**
