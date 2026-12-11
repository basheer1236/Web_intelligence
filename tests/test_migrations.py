"""
tests/test_migrations.py
Unit tests verifying database migration scripts, DDL constraints, and role permissions.
"""

from pathlib import Path
import re
from unittest.mock import MagicMock, patch
import pytest

from app.core.exceptions import MigrationError
from app.db.migrator import SchemaMigrator, MIGRATIONS_DIR


def test_migration_files_exist_and_ordered():
    """Verifies that migration files exist and are numbered sequentially."""
    migrator = SchemaMigrator(db_manager=None)
    files = migrator.get_migration_files()
    assert len(files) == 4

    stems = [f.stem for f in files]
    assert stems[0] == "001_initial_website_intel_schema"
    assert stems[1] == "002_role_permissions"
    assert stems[2] == "003_crawled_pages_unique_constraint"
    assert stems[3] == "004_persistence_integrity_and_child_tables"


def test_migration_004_safety_and_structure():
    """Verifies that Migration 004 defines archive tables, child tables, and constraints."""
    migration_4 = (MIGRATIONS_DIR / "004_persistence_integrity_and_child_tables.sql").read_text(encoding="utf-8")
    assert "fn_uuid_to_lock_key" in migration_4
    assert "uq_active_normal_job_per_exhibitor" in migration_4
    assert "uq_queued_forced_job_per_exhibitor" in migration_4
    assert "crawled_pages_historical_archive" in migration_4
    assert "technology_stacks_historical_archive" in migration_4
    assert "company_industries" in migration_4
    assert "company_products" in migration_4
    assert "company_contacts" in migration_4
    assert "company_locations" in migration_4
    assert "uq_company_profiles_exhibitor_sequence" in migration_4
    assert "uq_crawled_pages_job_url" in migration_4



def test_migration_003_deduplication_and_unique_constraint():
    """
    Verifies that 003_crawled_pages_unique_constraint.sql implements:
    1. Safe ROW_NUMBER() window function deduplication retaining one record per (profile_id, url).
    2. Scope-safe UNIQUE constraint existence check against website_intel schema and crawled_pages table.
    """
    migration_3 = (MIGRATIONS_DIR / "003_crawled_pages_unique_constraint.sql").read_text(encoding="utf-8")
    assert "ROW_NUMBER() OVER" in migration_3
    assert "PARTITION BY profile_id, url" in migration_3
    assert "ORDER BY crawled_at ASC, id ASC" in migration_3
    assert "WHERE rnum > 1" in migration_3
    assert "uq_crawled_pages_profile_url UNIQUE (profile_id, url)" in migration_3
    # Verify strict catalog scoping to website_intel.crawled_pages
    assert "n.nspname = 'website_intel'" in migration_3
    assert "t.relname = 'crawled_pages'" in migration_3
    assert "c.conname = 'uq_crawled_pages_profile_url'" in migration_3


def test_crawled_pages_table_id_type():
    """
    Verifies that 001_initial_website_intel_schema.sql defines crawled_pages.id
    as BIGSERIAL PRIMARY KEY (64-bit integer), confirming integer comparability.
    """
    migration_1 = (MIGRATIONS_DIR / "001_initial_website_intel_schema.sql").read_text(encoding="utf-8")
    assert "id BIGSERIAL PRIMARY KEY" in migration_1




def test_foreign_key_delete_restrict_policy():
    """
    Verifies that foreign key references from company_profiles use ON DELETE RESTRICT:
    - Reference to exhibitor_scraper.exhibitors(id) must be ON DELETE RESTRICT.
    - Reference to website_intel.enrichment_jobs(id) must be ON DELETE RESTRICT.
    """
    migration_1 = (MIGRATIONS_DIR / "001_initial_website_intel_schema.sql").read_text(encoding="utf-8")

    # 1. Check exhibitor_id RESTRICT
    assert "exhibitor_id UUID NOT NULL REFERENCES exhibitor_scraper.exhibitors(id) ON DELETE RESTRICT" in migration_1, (
        "company_profiles.exhibitor_id must strictly enforce ON DELETE RESTRICT"
    )

    # 2. Check job_id RESTRICT (per User Correction 1)
    assert "job_id UUID NOT NULL REFERENCES website_intel.enrichment_jobs(id) ON DELETE RESTRICT" in migration_1, (
        "company_profiles.job_id must strictly enforce ON DELETE RESTRICT to protect historical profiles"
    )

    # 3. Check partial unique index for concurrency-safe latest profiles
    assert "CREATE UNIQUE INDEX IF NOT EXISTS uq_company_profiles_latest" in migration_1
    assert "WHERE is_latest = TRUE" in migration_1


def test_role_permissions_matrix():
    """
    Verifies that 002_role_permissions.sql enforces least privilege:
    - website_intel_app only gets SELECT on exhibitor_scraper.
    - website_intel_app has explicit REVOKE of mutations on exhibitor_scraper.
    - website_intel_app gets DML only on website_intel.
    """
    migration_2 = (MIGRATIONS_DIR / "002_role_permissions.sql").read_text(encoding="utf-8")

    # Check read-only grants on exhibitor_scraper
    assert "GRANT SELECT ON exhibitor_scraper.exhibitors TO website_intel_app" in migration_2
    assert "GRANT SELECT ON exhibitor_scraper.scrape_jobs TO website_intel_app" in migration_2
    assert "GRANT SELECT ON exhibitor_scraper.scrape_job_exhibitors TO website_intel_app" in migration_2

    # Check explicit REVOKE of mutations
    assert "REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON ALL TABLES IN SCHEMA exhibitor_scraper FROM website_intel_app" in migration_2

    # Check operational DML on website_intel
    assert "GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA website_intel TO website_intel_app" in migration_2


# ============================================================================
# MILESTONE 4.4.4.3A: VERIFIED MIGRATION 004 SAFETY & INTEGRITY TESTS
# ============================================================================

def test_migration_004_child_table_delete_permissions():
    """Verifies that Migration 004 explicitly grants scoped DELETE on child tables to website_intel_app."""
    migration_4 = (MIGRATIONS_DIR / "004_persistence_integrity_and_child_tables.sql").read_text(encoding="utf-8")

    # Scoped DELETE must be granted on all four snapshot child tables
    assert "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE" in migration_4
    assert "website_intel.company_industries" in migration_4
    assert "website_intel.company_products" in migration_4
    assert "website_intel.company_contacts" in migration_4
    assert "website_intel.company_locations" in migration_4
    assert "TO website_intel_app;" in migration_4

    # Verify least-privilege: DELETE must NOT be granted broadly on master or archive tables
    assert "DELETE ON TABLE website_intel.company_profiles" not in migration_4
    assert "DELETE ON TABLE website_intel.enrichment_jobs" not in migration_4
    assert "DELETE ON TABLE website_intel.crawled_pages" not in migration_4
    assert "DELETE ON TABLE website_intel.technology_stacks" not in migration_4
    assert "DELETE ON TABLE website_intel.crawled_pages_historical_archive" not in migration_4
    assert "DELETE ON TABLE website_intel.technology_stacks_historical_archive" not in migration_4


def test_migration_004_subscriber_and_sequence_permissions():
    """Verifies that Migration 004 grants required operational permissions on subscribers and sequences."""
    migration_4 = (MIGRATIONS_DIR / "004_persistence_integrity_and_child_tables.sql").read_text(encoding="utf-8")

    # Subscriber operational grants
    assert "GRANT SELECT, INSERT, UPDATE ON TABLE" in migration_4
    assert "website_intel.enrichment_subscribers" in migration_4

    # Sequence usage on exact verified sequence name
    assert "GRANT USAGE, SELECT ON SEQUENCE" in migration_4
    assert "website_intel.enrichment_request_seq" in migration_4

    # Execution grant on UUID lock key function
    assert "GRANT EXECUTE ON FUNCTION" in migration_4
    assert "website_intel.fn_uuid_to_lock_key(UUID)" in migration_4


def test_migration_files_have_no_conflicting_transaction_statements():
    """Verifies that no migration SQL file contains explicit BEGIN; or COMMIT; statements."""
    migrator = SchemaMigrator(db_manager=None)
    files = migrator.get_migration_files()

    tx_pattern = re.compile(r"^\s*(BEGIN|COMMIT)\s*;", re.IGNORECASE | re.MULTILINE)
    for f in files:
        content = f.read_text(encoding="utf-8")
        matches = tx_pattern.findall(content)
        assert len(matches) == 0, f"Migration {f.name} contains explicit transaction statement: {matches}"


def test_schema_migrator_atomic_transaction_execution():
    """Verifies that SchemaMigrator wraps migration DDL and tracking entry in the same transaction block."""
    mock_db = MagicMock()
    mock_conn = MagicMock()
    mock_cur = MagicMock()
    mock_tx = MagicMock()

    mock_conn.transaction.return_value = mock_tx
    mock_conn.cursor.return_value.__enter__.return_value = mock_cur
    mock_db.connection.return_value.__enter__.return_value = mock_conn

    # Mock get_applied_migrations to simulate empty schema_migrations table
    mock_cur.fetchone.return_value = {"exists": True}
    mock_cur.fetchall.return_value = []

    migrator = SchemaMigrator(db_manager=mock_db)
    count, applied = migrator.apply_migrations()

    assert count == 4
    assert len(applied) == 4
    # Verify that conn.transaction was entered and exited exactly once per migration
    assert mock_tx.__enter__.call_count == 4
    assert mock_tx.__exit__.call_count == 4

    # Verify that schema_migrations was inserted for each version
    insert_calls = [
        call for call in mock_cur.execute.call_args_list 
        if "INSERT INTO website_intel.schema_migrations" in str(call[0][0])
    ]
    assert len(insert_calls) == 4


def test_schema_migrator_rollback_on_failure():
    """Verifies that an error during migration DDL aborts and does not record the migration as applied."""
    mock_db = MagicMock()
    mock_conn = MagicMock()
    mock_cur = MagicMock()
    mock_tx = MagicMock()

    mock_conn.transaction.return_value = mock_tx
    mock_conn.cursor.return_value.__enter__.return_value = mock_cur
    mock_db.connection.return_value.__enter__.return_value = mock_conn

    mock_cur.fetchone.return_value = {"exists": True}
    mock_cur.fetchall.return_value = []

    # Fail execution on the first migration SQL execution
    def fail_on_migration_execute(*args, **kwargs):
        sql = args[0]
        if "CREATE SCHEMA IF NOT EXISTS website_intel" in sql:
            raise RuntimeError("Simulated syntax or lock error")
        return None

    mock_cur.execute.side_effect = fail_on_migration_execute

    migrator = SchemaMigrator(db_manager=mock_db)
    with pytest.raises(MigrationError, match="Failed executing migrations"):
        migrator.apply_migrations()

    # The transaction must exit with exception information (triggering rollback)
    assert mock_tx.__exit__.called
    exc_type = mock_tx.__exit__.call_args[0][0]
    assert exc_type is not None


def test_single_canonical_latest_profile_index():
    """Verifies that Migration 004 consolidates redundant indexes and ensures single canonical uq_company_profiles_latest."""
    migration_1 = (MIGRATIONS_DIR / "001_initial_website_intel_schema.sql").read_text(encoding="utf-8")
    migration_4 = (MIGRATIONS_DIR / "004_persistence_integrity_and_child_tables.sql").read_text(encoding="utf-8")

    # Migration 001 defines canonical index
    assert "CREATE UNIQUE INDEX IF NOT EXISTS uq_company_profiles_latest" in migration_1

    # Migration 004 drops redundant duplicate index name and ensures canonical index
    assert "DROP INDEX IF EXISTS website_intel.uq_company_profiles_one_latest_per_exhibitor;" in migration_4
    assert "CREATE UNIQUE INDEX IF NOT EXISTS uq_company_profiles_latest" in migration_4

    # Ensure uq_company_profiles_one_latest_per_exhibitor is NOT created
    assert "CREATE UNIQUE INDEX IF NOT EXISTS uq_company_profiles_one_latest_per_exhibitor" not in migration_4


def test_agent1_schema_remains_strictly_readonly_across_all_migrations():
    """Verifies that no migration file contains mutation operations against exhibitor_scraper."""
    migrator = SchemaMigrator(db_manager=None)
    files = migrator.get_migration_files()

    mutation_patterns = [
        re.compile(r"INSERT\s+INTO\s+exhibitor_scraper\.", re.IGNORECASE),
        re.compile(r"UPDATE\s+exhibitor_scraper\.", re.IGNORECASE),
        re.compile(r"DELETE\s+FROM\s+exhibitor_scraper\.", re.IGNORECASE),
        re.compile(r"DROP\s+TABLE\s+exhibitor_scraper\.", re.IGNORECASE),
        re.compile(r"ALTER\s+TABLE\s+exhibitor_scraper\.", re.IGNORECASE),
        re.compile(r"TRUNCATE\s+(TABLE\s+)?exhibitor_scraper\.", re.IGNORECASE),
    ]

    for f in files:
        content = f.read_text(encoding="utf-8")
        for pat in mutation_patterns:
            matches = pat.findall(content)
            assert len(matches) == 0, f"Forbidden mutation pattern '{pat.pattern}' found in {f.name}"


def test_migration_idempotency_when_already_applied():
    """Verifies that SchemaMigrator skips already applied migrations cleanly."""
    mock_db = MagicMock()
    mock_conn = MagicMock()
    mock_cur = MagicMock()

    mock_conn.cursor.return_value.__enter__.return_value = mock_cur
    mock_db.connection.return_value.__enter__.return_value = mock_conn

    # Simulate all 4 migrations already in schema_migrations
    mock_cur.fetchone.return_value = {"exists": True}
    mock_cur.fetchall.return_value = [
        {"version": "001_initial_website_intel_schema"},
        {"version": "002_role_permissions"},
        {"version": "003_crawled_pages_unique_constraint"},
        {"version": "004_persistence_integrity_and_child_tables"},
    ]

    migrator = SchemaMigrator(db_manager=mock_db)
    count, applied = migrator.apply_migrations()

    assert count == 0
    assert applied == []
    # No transaction block or execute should have been called for migration files
    assert not mock_conn.transaction.called

