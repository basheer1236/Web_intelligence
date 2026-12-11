# AGENT 2 — PHASE 3.1: LEGACY LEADERSHIP DATA REMEDIATION PILOT PLAN

**Repository:** `C:\Users\RDGCC\website-intelligence-agent`  
**Date:** 2026-12-11  
**Status:** **`AWAITING PRODUCTION APPROVAL`**  
**Execution Mode:** Read-only assessment, code review, isolated test validation, and backup/rollback planning only. **Zero production records were modified.**

---

## 1. Verification Scope Separation

| Layer | Status | Evidence |
|---|---|---|
| **Code-Level Verification** | `PASS` | Inspected `leadership_extractor.py`, `assessor.py`, `orchestrator.py`, `repository_writer.py`, `service.py`, `schemas.py` |
| **Isolated Test Validation** | `PASS` | `70 / 70` targeted scenario tests passed (`3.60s`); `36 / 36` persistence tests & `814 / 814` full suite passed after final code edits |
| **Read-Only Production Inspection** | `PASS` | Queried live `website_intel.company_profiles` (`is_latest = TRUE`), confirming exact `8` profiles and `16` legacy `people` records |
| **Actual Production Remediation** | `AWAITING PRODUCTION APPROVAL` | Not executed; waiting for explicit user approval of backup, target actions, and rollback plan |

---

## 2. Phase 1 — Exact Target Records (Read-Only Live DB)

All `8` latest profiles in `website_intel.company_profiles` (`is_latest = TRUE`) with non-empty `business_overview->'people'` were verified on `2026-12-11`. None have been re-enriched since Phase 2.4 (`profile_version_count = 1`, `team_verification_status = NULL` on all `8`).

| # | Company Name | `exhibitor_id` | `profile_id` | `canonical_origin` | Legacy `people` (16 total, all `job_title = NULL`, `STRUCTURED_JSON_LD`) | Last `200..399` Crawl |
|---|---|---|---|---|---|---|
| 1 | Birchall Tea Imporient (U.K.) Ltd | `7d1ca067-0e87-4e9b-9c58-2778588e5e97` | `35e76c4a-b256-40c0-8530-fa32574ee293` | `https://birchalltea.co.uk` | `Birchall Marketing` (`https://birchalltea.co.uk/`) | `2026-12-09T10:56:28Z` |
| 2 | Boulevard 154, Boulevard 154l | `38a36e88-50e0-4523-a774-60ddfb113b40` | `7b2d43ab-ba47-4b1c-a7a3-48d786efc9c1` | `https://www.kraftschluck.bio` | `Anonym`, `kornelia peesel`, `Daniel O.`, `Walter Brem`, `Birgit Seidel`, `Elvira Kemmet`, `Tanja König` (`.../products/stachelbeere-spinat-minze-1`) | `2026-12-09T10:54:33Z` |
| 3 | Closma Architectural Hardware | `0aed0777-efdc-421c-846d-e97ebe6a9498` | `625532e6-821f-492a-8cec-46ea1c5d3d53` | `https://closma.com` | `admin` (`https://closma.com/wardrobe-solutions-india/`) | `2026-12-09T11:49:31Z` |
| 4 | Confexhall B030 C039 | `cc209de7-4469-4da1-9f7e-dc184157b35f` | `20aea88f-c3d2-4672-ad20-33bff1fc6404` | `https://antesco.com` | `antesco-admin` (`https://antesco.com/en/antesco-companys-my-an-factory-departmental-union-congress`) | `2026-12-09T10:58:48Z` |
| 5 | Dorfix International | `be949424-168c-4682-8f32-0e9f3f6074d8` | `29aa6b7a-1690-47e8-bd5d-81de0a0023aa` | `https://www.dorfixhardware.com` | `Paul` (`.../post/how-dorfix-is-leading...`), `Pallav Khurana` (`.../post/why-dorfix-floor-springs...`) | `2026-12-09T11:54:00Z` |
| 6 | Mehta Hitech Industries | `97278d1b-1ebc-4d9a-89a4-395802e400db` | `5f87f9cc-14f8-4ed2-9262-53f7b9679d3f` | `https://mehtaindia.com` | `mehta` (`https://mehtaindia.com/mehta-hitech-industries-limited-draws-attention-at-corru-pack-print-india-2024/`) | `2026-12-09T11:52:27Z` |
| 7 | Raj Glass Machines | `02f2192e-3426-4a1d-904d-6e2529d5d0c8` | `4f32906d-e563-48e4-8d17-84a1a02a4a2d` | `https://mehtaindia.com` | `mehta` (`https://mehtaindia.com/mehta-hitech-industries-limited-draws-attention-at-corru-pack-print-india-2024/`) | `2026-12-09T11:49:10Z` |
| 8 | True Colors Solutions & Technologies India | `acc1b778-88e3-4e62-9560-3781cb868dd8` | `40558583-87d2-424b-b663-417182d6f706` | `https://indiaprinters.in` | `indiaprinters.in`, `True Colors` (`https://indiaprinters.in/`) | `2026-12-09T11:53:31Z` |

---

## 3. Phase 2 — Implementation Review & Identified Gaps

1. **Extraction & Exclusion (`leadership_extractor.py`):** Context-aware JSON-LD and HTML extraction excludes `Review.author`, `Article.author`, `BlogPosting.author`, handles (`admin`, `antesco-admin`), and domain/brand names (`indiaprinters.in`, `True Colors`), requiring verifiable name + role + source URL + evidence snippet.
2. **Verification & Quality (`orchestrator.py`, `assessor.py`):** Persists `team_verification_status`, `team_verification_reason`, `team_verification_notes`, and `data_quality` in `business_overview`. Non-empty unverified `people` with `MANUAL_CHECK_REQUIRED` classify as `PARTIAL` / `CARRIED_FORWARD`, never `VERIFIED`.
3. **Carry-Forward Behavior (`repository_writer.py:1635-1691`):**
   - When re-enrichment runs and finds **0** valid people, `repository_writer.py` preserves prior `people` in `business_overview->'people'` with `carried_forward = True`, `reconfirmed_in_latest_crawl = False`, `verification_state = "CARRIED_FORWARD"`, and `team_verification_reason = "CARRIED_FORWARD_NOT_RECONFIRMED"`.
   - **Important Nuance / Gap:** Because the `16` legacy records were pre-Phase 14.2 false positives (not genuine executives), re-enriching a site that has no public team page will **retain** the old false-positive names in `people[]` marked `CARRIED_FORWARD` (unverified) rather than deleting them. This preserves audit history and prevents them from ever being treated as `VERIFIED`, though Agent 3 must filter out `verification_state == "CARRIED_FORWARD"` when displaying confirmed executives.
4. **Shared Domain Gap:** `Raj Glass Machines` and `Mehta Hitech Industries` both resolve to `https://mehtaindia.com`. Re-enriching `Raj Glass Machines` automatically risks attributing Mehta Hitech's leadership to Raj Glass Machines.

---

## 4. Phase 3 — Per-Profile Remediation Plan

| # | `exhibitor_id` | Company | Recommended Action | Crawl Needed? | Expected Post-Remediation State & DB Changes | Overwrite Risk |
|---|---|---|---|---|---|---|
| 1 | `7d1ca067-0e87-4e9b-9c58-2778588e5e97` | Birchall Tea Imporient (U.K.) Ltd | **`RE_ENRICH`** | Yes | New `company_profiles` version (`is_latest=TRUE`, old row `is_latest=FALSE`); `Birchall Marketing` rejected by Phase 14.2; any real UK directors extracted as `VERIFIED`, or `Birchall Marketing` downgraded to `CARRIED_FORWARD` + `team_verification_status` persisted. | Low (monotonic versioning preserves old row) |
| 2 | `38a36e88-50e0-4523-a774-60ddfb113b40` | Boulevard 154, Boulevard 154l | **`RE_ENRICH`** | Yes | New `company_profiles` version; 7 `kraftschluck.bio` product reviewers excluded; Impressum/About checked; `team_verification_status` persisted (`CARRIED_FORWARD` on legacy reviewers if 0 leaders found). | Low |
| 3 | `0aed0777-efdc-421c-846d-e97ebe6a9498` | Closma Architectural Hardware | **`RE_ENRICH`** | Yes | New `company_profiles` version; `admin` excluded; About/Team checked; `team_verification_status` persisted. | Low |
| 4 | `cc209de7-4469-4da1-9f7e-dc184157b35f` | Confexhall B030 C039 | **`RE_ENRICH`** + identity check | Yes | New `company_profiles` version; `antesco-admin` excluded; `team_verification_status` persisted. Booth-like `company_name` flagged for Agent 3 identity review. | Low |
| 5 | `be949424-168c-4682-8f32-0e9f3f6074d8` | Dorfix International | **`RE_ENRICH`** | Yes | New `company_profiles` version; blog authors `Paul` and `Pallav Khurana` excluded; About/Leadership checked; `team_verification_status` persisted. | Low |
| 6 | `97278d1b-1ebc-4d9a-89a4-395802e400db` | Mehta Hitech Industries | **`RE_ENRICH`** | Yes | New `company_profiles` version; `mehta` blog author excluded; About/Management checked; `team_verification_status` persisted. | Low |
| 7 | `02f2192e-3426-4a1d-904d-6e2529d5d0c8` | Raj Glass Machines | **`MANUAL_REVIEW`** (`FLAG_UNVERIFIED`) | **No** | **Do not auto-crawl `mehtaindia.com` for Raj Glass Machines.** Keep `is_latest` intact or flag `team_verification_status = "MANUAL_CHECK_REQUIRED"` (`SHARED_DOMAIN_IDENTITY_CONFLICT`) in a targeted review note. | High if auto-crawled (would misattribute Mehta Hitech leaders) |
| 8 | `acc1b778-88e3-4e62-9560-3781cb868dd8` | True Colors Solutions & Technologies India | **`RE_ENRICH`** | Yes | New `company_profiles` version; `indiaprinters.in` and `True Colors` brand/domain entities excluded; About/Team checked; `team_verification_status` persisted. | Low |

---

## 5. Phase 4 — Backup and Rollback Design

### 5.1 Pre-Execution Targeted Backup
Before any write, export the exact `8` `company_profiles` rows and their `enrichment_jobs` / child rows into a timestamped JSON/SQL snapshot in `evaluation/phase3_1_backup_<timestamp>.json` (read-only `SELECT` dump of `company_profiles` for the 8 `exhibitor_id`s).

### 5.2 Transaction & Execution Strategy
- **For the 7 `RE_ENRICH` targets:** Execute via `WebsiteIntelligenceAgent.enrich_batch(exhibitor_ids=[...7 UUIDs...])` so standard lease fencing, advisory locks, and monotonic `is_latest` promotion create **new** `company_profiles` rows while retaining the original `8` rows with `is_latest = FALSE`.
- **For `Raj Glass Machines` (`02f2192e-3426-4a1d-904d-6e2529d5d0c8`):** Hold for `MANUAL_REVIEW` (no crawl); optionally annotate `business_overview` inside a single `BEGIN ... COMMIT` transaction only if explicitly approved.
- **Fields that can change:** New rows in `enrichment_jobs`, `company_profiles` (`is_latest = TRUE`, `business_overview`, `completeness_score`, `confidence_score`), `crawled_pages`, `company_contacts`, `company_industries`, `company_products`, `company_locations`, `technology_stacks`; prior `company_profiles` rows transition `is_latest: TRUE -> FALSE`. **Agent 1 (`exhibitor_scraper`) is never touched.**

### 5.3 Rollback Procedure
Because `RE_ENRICH` creates new `company_profiles` versions rather than deleting old ones:
1. Restore original `is_latest = TRUE` on the 7 backed-up `profile_id`s inside a single transaction (`BEGIN; UPDATE website_intel.company_profiles SET is_latest = FALSE WHERE exhibitor_id IN (...) AND id NOT IN (...); UPDATE website_intel.company_profiles SET is_latest = TRUE WHERE id IN (...); COMMIT;`).
2. Restore exact `business_overview` JSONB from `evaluation/phase3_1_backup_<timestamp>.json` if `Raj Glass Machines` was annotated.

### 5.4 Before-and-After SQL Verification Queries
```sql
SELECT p.exhibitor_id::text, p.id::text AS profile_id, p.is_latest,
       p.business_overview->>'team_verification_status' AS team_status,
       p.business_overview->>'team_verification_reason' AS team_reason,
       jsonb_array_length(COALESCE(p.business_overview->'people', '[]'::jsonb)) AS people_count
FROM website_intel.company_profiles p
WHERE p.exhibitor_id IN (
  '7d1ca067-0e87-4e9b-9c58-2778588e5e97','38a36e88-50e0-4523-a774-60ddfb113b40',
  '0aed0777-efdc-421c-846d-e97ebe6a9498','cc209de7-4469-4da1-9f7e-dc184157b35f',
  'be949424-168c-4682-8f32-0e9f3f6074d8','97278d1b-1ebc-4d9a-89a4-395802e400db',
  '02f2192e-3426-4a1d-904d-6e2529d5d0c8','acc1b778-88e3-4e62-9560-3781cb868dd8'
)
ORDER BY p.exhibitor_id, p.created_at DESC;
```

---

## 6. Phase 5 — Isolated Test Validation Results

All 10 Phase 5 scenarios were validated using isolated synthetic fixtures (zero production records touched):

- **Targeted Leadership, DQ, Architecture, Freshness & API Suite:** **70 passed, 0 failed** in `3.60s` (`test_phase14_2_remediation.py`, `test_phase14_4_team_verification.py`, `test_phase14_multipage_leadership.py`, `test_architecture_refactor_integrity.py`, `test_phase2_dq_remediation.py`, `test_phase2_3_freshness_correction.py`, `test_api.py`).
- **Persistence & Live PostgreSQL Contract (`test_persistence_integration.py`, `test_live_persistence_contract.py`):** **36 passed, 0 failed** (`114.90s`).
- **Complete Regression Suite (`pytest tests -q`):** **814 passed, 0 failed, 0 skipped** (`143.50s`).

---

## 7. Approval Gate

**Status:** **`AWAITING PRODUCTION APPROVAL`**

Please confirm if you approve executing:
1. Read-only JSON backup of the `8` target `company_profiles` rows.
2. Controlled `RE_ENRICH` on the **7** non-conflicting targets (`Birchall Tea`, `Boulevard 154`, `Closma`, `Confexhall B030 C039`, `Dorfix`, `Mehta Hitech`, `True Colors`) while holding `Raj Glass Machines` (`02f2192e-3426-4a1d-904d-6e2529d5d0c8`) in `MANUAL_REVIEW`.
3. Running the before/after verification query and reporting exact post-pilot outcomes.
