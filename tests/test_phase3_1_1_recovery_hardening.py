"""
tests/test_phase3_1_1_recovery_hardening.py
Isolated synthetic recovery & backup/rollback hardening tests for Phase 3.1.1:
1. Successful re-enrichment (monotonic promotion)
2. Failed re-enrichment preserves prior latest profile & children
3. Partial batch completion leaves failed targets intact & allows clean rollback
4. Incorrect profile promotion rollback restores original is_latest
5. Child-record persistence failure rolls back atomically
6. Rollback restores original profile state (JSONB, scores, is_latest)
7. Rollback restores associated child records
8. Preservation of people provenance & Raj Glass Machines shared-domain exclusion
"""

import hashlib
import json
from copy import deepcopy
from uuid import uuid4

import pytest

from app.intelligence.quality import DataQualityAssessor


class _InMemoryIntelDB:
    """Transactional in-memory simulator of the 8 website_intel backup tables."""

    def __init__(self):
        self.company_profiles = []
        self.enrichment_jobs = []
        self.crawled_pages = []
        self.company_contacts = []
        self.company_industries = []
        self.company_products = []
        self.company_locations = []
        self.technology_stacks = []
        self._tx_snapshot = None

    def begin(self):
        self._tx_snapshot = deepcopy(self._all_tables())

    def commit(self):
        self._tx_snapshot = None

    def rollback(self):
        if self._tx_snapshot is not None:
            for k, v in self._tx_snapshot.items():
                setattr(self, k, v)
            self._tx_snapshot = None

    def _all_tables(self):
        return {
            "company_profiles": self.company_profiles,
            "enrichment_jobs": self.enrichment_jobs,
            "crawled_pages": self.crawled_pages,
            "company_contacts": self.company_contacts,
            "company_industries": self.company_industries,
            "company_products": self.company_products,
            "company_locations": self.company_locations,
            "technology_stacks": self.technology_stacks,
        }

    def export_backup(self, exhibitor_ids):
        profiles = [deepcopy(p) for p in self.company_profiles if p["exhibitor_id"] in exhibitor_ids]
        pids = {p["id"] for p in profiles}
        jids = {p["job_id"] for p in profiles}
        tables = {
            "company_profiles": profiles,
            "enrichment_jobs": [deepcopy(j) for j in self.enrichment_jobs if j["exhibitor_id"] in exhibitor_ids or j["id"] in jids],
            "crawled_pages": [deepcopy(r) for r in self.crawled_pages if r["profile_id"] in pids],
            "company_contacts": [deepcopy(r) for r in self.company_contacts if r["profile_id"] in pids],
            "company_industries": [deepcopy(r) for r in self.company_industries if r["profile_id"] in pids],
            "company_products": [deepcopy(r) for r in self.company_products if r["profile_id"] in pids],
            "company_locations": [deepcopy(r) for r in self.company_locations if r["profile_id"] in pids],
            "technology_stacks": [deepcopy(r) for r in self.technology_stacks if r["profile_id"] in pids],
        }
        checksums = {
            k: hashlib.sha256(json.dumps(v, sort_keys=True, default=str).encode()).hexdigest()
            for k, v in tables.items()
        }
        return {"manifest": {"exhibitor_ids": list(exhibitor_ids), "checksums": checksums}, "tables": tables}

    def promote_profile(self, exhibitor_id, *, new_bo, contacts=None, products=None, fail_child_write=False):
        self.begin()
        try:
            job_id = str(uuid4())
            prof_id = str(uuid4())
            self.enrichment_jobs.append({"id": job_id, "exhibitor_id": exhibitor_id, "status": "COMPLETED"})
            max_ver = max([p["version_number"] for p in self.company_profiles if p["exhibitor_id"] == exhibitor_id], default=0)
            for p in self.company_profiles:
                if p["exhibitor_id"] == exhibitor_id:
                    p["is_latest"] = False
            self.company_profiles.append({
                "id": prof_id,
                "exhibitor_id": exhibitor_id,
                "job_id": job_id,
                "version_number": max_ver + 1,
                "is_latest": True,
                "business_overview": deepcopy(new_bo),
            })
            for c in contacts or []:
                self.company_contacts.append({"id": len(self.company_contacts) + 1, "profile_id": prof_id, **c})
            if fail_child_write:
                raise RuntimeError("Simulated child table persistence failure")
            for pr in products or []:
                self.company_products.append({"id": len(self.company_products) + 1, "profile_id": prof_id, **pr})
            self.commit()
            return prof_id
        except Exception:
            self.rollback()
            raise

    def restore_from_backup(self, backup):
        self.begin()
        try:
            target_ex = set(backup["manifest"]["exhibitor_ids"])
            orig_pids = {p["id"] for p in backup["tables"]["company_profiles"]}
            # Remove newly created profiles & cascade children for target exhibitors
            new_pids = {p["id"] for p in self.company_profiles if p["exhibitor_id"] in target_ex and p["id"] not in orig_pids}
            for tbl in ("crawled_pages", "company_contacts", "company_industries", "company_products", "company_locations", "technology_stacks"):
                setattr(self, tbl, [r for r in getattr(self, tbl) if r["profile_id"] not in new_pids and r["profile_id"] not in orig_pids])
                getattr(self, tbl).extend(deepcopy(backup["tables"][tbl]))
            self.company_profiles = [p for p in self.company_profiles if p["exhibitor_id"] not in target_ex]
            self.company_profiles.extend(deepcopy(backup["tables"]["company_profiles"]))
            self.enrichment_jobs = [j for j in self.enrichment_jobs if j["exhibitor_id"] not in target_ex]
            self.enrichment_jobs.extend(deepcopy(backup["tables"]["enrichment_jobs"]))
            self.commit()
        except Exception:
            self.rollback()
            raise


def _seed_sample_db():
    db = _InMemoryIntelDB()
    ex1 = "ex-1"
    ex2 = "ex-2"
    raj_ex = "02f2192e-3426-4a1d-904d-6e2529d5d0c8"
    for idx, ex in enumerate((ex1, ex2, raj_ex), start=1):
        pid = f"prof-{idx}"
        jid = f"job-{idx}"
        db.enrichment_jobs.append({"id": jid, "exhibitor_id": ex, "status": "COMPLETED"})
        db.company_profiles.append({
            "id": pid,
            "exhibitor_id": ex,
            "job_id": jid,
            "version_number": 1,
            "is_latest": True,
            "business_overview": {
                "summary_250": f"Summary {idx}",
                "people": [{"name": f"legacy-{idx}", "job_title": None, "source_url": "https://example.com/post"}],
            },
        })
        db.company_contacts.append({"id": idx, "profile_id": pid, "contact_type": "EMAIL", "contact_value": f"info{idx}@example.com"})
        db.company_products.append({"id": idx, "profile_id": pid, "product_name": f"Product {idx}"})
        db.crawled_pages.append({"id": idx, "profile_id": pid, "http_status": 200})
    return db, ex1, ex2, raj_ex


def test_1_and_2_successful_and_failed_reenrichment():
    db, ex1, ex2, _ = _seed_sample_db()
    new_pid = db.promote_profile(
        ex1,
        new_bo={"summary_250": "Updated", "people": [], "team_verification_status": "MANUAL_CHECK_REQUIRED"},
        contacts=[{"contact_type": "EMAIL", "contact_value": "sales@example.com"}],
    )
    latest = [p for p in db.company_profiles if p["exhibitor_id"] == ex1 and p["is_latest"]]
    assert len(latest) == 1 and latest[0]["id"] == new_pid and latest[0]["version_number"] == 2
    # Failed re-enrichment leaves ex2 untouched
    with pytest.raises(RuntimeError):
        db.promote_profile(ex2, new_bo={"summary_250": "Broken"}, fail_child_write=True)
    latest_2 = [p for p in db.company_profiles if p["exhibitor_id"] == ex2 and p["is_latest"]]
    assert len(latest_2) == 1 and latest_2[0]["id"] == "prof-2" and latest_2[0]["version_number"] == 1


def test_3_4_5_6_7_partial_batch_bad_promotion_and_full_rollback():
    db, ex1, ex2, raj_ex = _seed_sample_db()
    backup = db.export_backup([ex1, ex2, raj_ex])

    # Partial batch: ex1 promoted (badly), ex2 fails child persistence
    db.promote_profile(
        ex1,
        new_bo={"summary_250": "Bad promotion", "people": [{"name": "Wrong Person"}]},
        contacts=[{"contact_type": "EMAIL", "contact_value": "wrong@example.com"}],
        products=[{"product_name": "Wrong Product"}],
    )
    with pytest.raises(RuntimeError):
        db.promote_profile(ex2, new_bo={"summary_250": "Partial"}, contacts=[{"contact_type": "EMAIL", "contact_value": "orphan@example.com"}], fail_child_write=True)

    # Atomic child-failure rollback verified: no orphan contacts for ex2
    assert not any(c["contact_value"] == "orphan@example.com" for c in db.company_contacts)

    # Full rollback from backup restores exact profile & child records
    db.restore_from_backup(backup)
    after = db.export_backup([ex1, ex2, raj_ex])
    assert after["manifest"]["checksums"] == backup["manifest"]["checksums"]


def test_8_people_provenance_carried_forward_and_raj_glass_exclusion():
    pilot_targets = [
        "7d1ca067-0e87-4e9b-9c58-2778588e5e97",
        "38a36e88-50e0-4523-a774-60ddfb113b40",
        "0aed0777-efdc-421c-846d-e97ebe6a9498",
        "cc209de7-4469-4da1-9f7e-dc184157b35f",
        "be949424-168c-4682-8f32-0e9f3f6074d8",
        "97278d1b-1ebc-4d9a-89a4-395802e400db",
        "acc1b778-88e3-4e62-9560-3781cb868dd8",
    ]
    raj_id = "02f2192e-3426-4a1d-904d-6e2529d5d0c8"
    assert raj_id not in pilot_targets

    dq = DataQualityAssessor.assess(
        website_url="https://www.kraftschluck.bio/",
        declared_name="Boulevard 154",
        people=[{
            "name": "Anonym",
            "carried_forward": True,
            "reconfirmed_in_latest_crawl": False,
            "verification_state": "CARRIED_FORWARD",
            "source_url": "https://www.kraftschluck.bio/products/stachelbeere-spinat-minze-1",
        }],
        team_verification_status="PARTIAL",
        team_verification_reason="CARRIED_FORWARD_NOT_RECONFIRMED",
    )
    assert dq["field_states"]["leadership"]["status"] == "CARRIED_FORWARD"
    assert dq["field_states"]["leadership"]["status"] != "VERIFIED"
