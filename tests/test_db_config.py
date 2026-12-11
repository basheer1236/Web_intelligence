"""
tests/test_db_config.py
Unit tests verifying database configuration and role isolation settings.
"""

from app.config import DatabaseRole, DatabaseSettings, FailurePolicy


def test_default_database_settings(monkeypatch):
    """Verifies default settings structure and safe defaults."""
    for var in [
        "POSTGRES_HOST", "POSTGRES_PORT", "POSTGRES_DB", "POSTGRES_USER",
        "POSTGRES_PASSWORD", "MIGRATION_POSTGRES_USER", "MIGRATION_POSTGRES_PASSWORD",
        "READONLY_EXHIBITOR_SCHEMA", "WEBSITE_INTEL_SCHEMA", "DATABASE_URL", "POSTGRES_URL"
    ]:
        monkeypatch.delenv(var, raising=False)

    settings = DatabaseSettings()
    assert settings.enabled is True
    assert settings.host == "localhost"
    assert settings.port == 5432
    assert settings.database == "exhibitor_db"
    assert settings.readonly_schema == "exhibitor_scraper"
    assert settings.website_intel_schema == "website_intel"


def test_role_based_conninfo_separation():
    """
    Verifies that runtime role and migration role generate distinct connection
    strings with separate credentials.
    """
    settings = DatabaseSettings(
        user="app_runner",
        password="app_password",
        migration_user="schema_migrator",
        migration_password="migration_password",
    )

    runtime_conninfo = settings.get_conninfo(DatabaseRole.RUNTIME)
    migration_conninfo = settings.get_conninfo(DatabaseRole.MIGRATION)

    assert "user=app_runner" in runtime_conninfo
    assert "password=app_password" in runtime_conninfo
    assert "schema_migrator" not in runtime_conninfo

    assert "user=schema_migrator" in migration_conninfo
    assert "password=migration_password" in migration_conninfo
    assert "app_runner" not in migration_conninfo


def test_failure_policy_parsing():
    """Verifies parsing of LENIENT and STRICT failure policies."""
    lenient = DatabaseSettings(failure_policy=FailurePolicy.LENIENT)
    assert lenient.failure_policy == FailurePolicy.LENIENT

    strict = DatabaseSettings(failure_policy=FailurePolicy.STRICT)
    assert strict.failure_policy == FailurePolicy.STRICT
