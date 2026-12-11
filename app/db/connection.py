"""
app/db/connection.py
Thread-safe PostgreSQL connection management and pooling using psycopg v3.
Supports separate connection pools for runtime application role vs. migration role.
"""

import logging
from contextlib import contextmanager
from typing import Generator, Optional, Tuple

import psycopg
from psycopg import Connection
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app.config import DatabaseRole, DatabaseSettings, get_db_settings
from app.core.exceptions import DatabaseConnectionError

logger = logging.getLogger(__name__)


class DatabaseManager:
    """Manages separate connection pools for runtime and migration operations."""

    def __init__(self, settings: Optional[DatabaseSettings] = None):
        self.settings = settings or get_db_settings()
        self._runtime_pool: Optional[ConnectionPool] = None
        self._migration_pool: Optional[ConnectionPool] = None
        self._admin_pool: Optional[ConnectionPool] = None

    def get_pool(self, role: DatabaseRole = DatabaseRole.RUNTIME) -> ConnectionPool:
        """Returns or initializes the connection pool for the specified role."""
        if not self.settings.enabled:
            raise DatabaseConnectionError("Database persistence is disabled in settings")

        if role == DatabaseRole.ADMIN:
            if self._admin_pool is None:
                conninfo = self.settings.get_conninfo(DatabaseRole.ADMIN)
                logger.info("Initializing admin connection pool")
                self._admin_pool = ConnectionPool(
                    conninfo=conninfo,
                    min_size=1,
                    max_size=3,
                    timeout=self.settings.connect_timeout,
                    max_idle=300.0,
                    check=ConnectionPool.check_connection,
                    open=True,
                    kwargs={"row_factory": dict_row},
                )
            return self._admin_pool

        if role == DatabaseRole.MIGRATION:
            if self._migration_pool is None:
                conninfo = self.settings.get_conninfo(DatabaseRole.MIGRATION)
                logger.info("Initializing migration connection pool (user: %s)", self.settings.migration_user)
                self._migration_pool = ConnectionPool(
                    conninfo=conninfo,
                    min_size=1,
                    max_size=3,
                    timeout=self.settings.connect_timeout,
                    max_idle=300.0,
                    check=ConnectionPool.check_connection,
                    open=True,
                    kwargs={"row_factory": dict_row},
                )
            return self._migration_pool

        # Runtime pool (default)
        if self._runtime_pool is None:
            conninfo = self.settings.get_conninfo(DatabaseRole.RUNTIME)
            logger.info("Initializing runtime connection pool (user: %s)", self.settings.user)
            self._runtime_pool = ConnectionPool(
                conninfo=conninfo,
                min_size=self.settings.min_pool_size,
                max_size=self.settings.max_pool_size,
                timeout=self.settings.connect_timeout,
                max_idle=300.0,
                check=ConnectionPool.check_connection,
                open=True,
                kwargs={"row_factory": dict_row},
            )
        return self._runtime_pool

    def close(self) -> None:
        """Closes all active connection pools."""
        for pool_attr in ("_runtime_pool", "_migration_pool", "_admin_pool"):
            pool = getattr(self, pool_attr)
            if pool is not None:
                try:
                    pool.close()
                except Exception as exc:
                    logger.debug("Error closing connection pool: %s", exc)
                setattr(self, pool_attr, None)

    def ping(self, role: DatabaseRole = DatabaseRole.RUNTIME) -> Tuple[bool, str]:
        """Performs a fast connectivity check."""
        if not self.settings.enabled:
            return False, "Database persistence is disabled in settings"
        try:
            with self.connection(role) as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT 1 AS alive;")
                    row = cur.fetchone()
                    if row and row.get("alive") == 1:
                        return True, "Connected"
            return False, "No response from database"
        except Exception as exc:
            return False, str(exc)

    @contextmanager
    def connection(self, role: DatabaseRole = DatabaseRole.RUNTIME) -> Generator[Connection, None, None]:
        """Context manager yielding a pooled connection for the specified role."""
        pool = self.get_pool(role)
        with pool.connection() as conn:
            yield conn


_default_db_manager: Optional[DatabaseManager] = None


def get_db_manager() -> DatabaseManager:
    """Returns singleton DatabaseManager instance."""
    global _default_db_manager
    if _default_db_manager is None:
        _default_db_manager = DatabaseManager()
    return _default_db_manager
