"""
tests/conftest.py
Shared test fixtures and mock PostgreSQL infrastructure for Agent 2.
"""

import sys
from unittest.mock import MagicMock

# Graceful hermetic test fallback if libpq binary is blocked by Windows Code Integrity policy
try:
    import psycopg
except ImportError:
    mock_pq = MagicMock()
    mock_pq.__impl__ = "python"
    mock_pq.version = MagicMock(return_value=150000)
    mock_pq.PGconn = MagicMock
    mock_pq.PGresult = MagicMock
    mock_pq.Conninfo = MagicMock
    mock_pq.Escaping = MagicMock
    mock_pq.PGcancel = MagicMock
    mock_pq.PGcancelConn = MagicMock
    mock_pq.__build_version__ = 150000
    mock_pq.ConnStatus = MagicMock()
    mock_pq.PipelineStatus = MagicMock()
    mock_pq.PollingStatus = MagicMock()
    mock_pq.TransactionStatus = MagicMock()
    sys.modules["psycopg.pq"] = mock_pq
    sys.modules["psycopg_binary"] = MagicMock()
    sys.modules["psycopg_binary.pq"] = mock_pq

import pytest

from app.config import DatabaseRole, DatabaseSettings, FailurePolicy
from app.db.connection import DatabaseManager


@pytest.fixture
def test_settings():
    """Provides isolated test database settings."""
    return DatabaseSettings(
        enabled=True,
        host="localhost",
        port=5432,
        database="exhibitor_db",
        user="website_intel_app",
        password="website_intel_app_password",
        migration_user="website_intel_migration",
        migration_password="website_intel_migration_password",
        readonly_schema="exhibitor_scraper",
        website_intel_schema="website_intel",
        failure_policy=FailurePolicy.LENIENT,
    )


@pytest.fixture
def strict_settings(test_settings):
    """Provides test database settings with STRICT failure policy."""
    settings = test_settings.model_copy()
    settings.failure_policy = FailurePolicy.STRICT
    return settings


@pytest.fixture
def mock_db_manager(test_settings):
    """Creates a mock DatabaseManager with configurable cursor and rows."""
    manager = MagicMock(spec=DatabaseManager)
    manager.settings = test_settings

    mock_conn = MagicMock()
    mock_cursor = MagicMock()

    mock_conn.cursor.return_value.__enter__.return_value = mock_cursor
    mock_conn.cursor.return_value.__exit__.return_value = None

    manager.connection.return_value.__enter__.return_value = mock_conn
    manager.connection.return_value.__exit__.return_value = None

    manager._mock_conn = mock_conn
    manager._mock_cursor = mock_cursor
    return manager
