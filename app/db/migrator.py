"""
app/db/migrator.py
Database migration runner for website_intel schema.
Applies ordered SQL migrations idempotently using the migration role.
"""

import logging
from pathlib import Path
from typing import List, Tuple

from app.config import DatabaseRole, DatabaseSettings, get_db_settings
from app.core.exceptions import MigrationError
from app.db.connection import DatabaseManager, get_db_manager

logger = logging.getLogger(__name__)

MIGRATIONS_DIR = Path(__file__).parent / "migrations"


class SchemaMigrator:
    """Manages version-controlled schema migrations for website_intel."""

    def __init__(self, db_manager: DatabaseManager, settings: DatabaseSettings = None):
        self.db_manager = db_manager
        self.settings = settings or get_db_settings()

    def get_migration_files(self) -> List[Path]:
        """Returns ordered list of migration SQL files."""
        if not MIGRATIONS_DIR.exists():
            return []
        return sorted(MIGRATIONS_DIR.glob("*.sql"))

    def get_applied_migrations(self, conn) -> List[str]:
        """Queries website_intel.schema_migrations for already applied versions."""
        with conn.cursor() as cur:
            # Check if schema and table exist
            cur.execute(
                """
                SELECT EXISTS (
                    SELECT 1 FROM information_schema.tables 
                    WHERE table_schema = 'website_intel' 
                    AND table_name = 'schema_migrations'
                );
                """
            )
            exists = cur.fetchone()["exists"]
            if not exists:
                return []
            cur.execute("SELECT version FROM website_intel.schema_migrations ORDER BY version ASC;")
            return [row["version"] for row in cur.fetchall()]

    def apply_migrations(self) -> Tuple[int, List[str]]:
        """
        Applies all pending migrations using the migration role.
        Returns (applied_count, applied_version_names).
        """
        migration_files = self.get_migration_files()
        if not migration_files:
            return 0, []

        applied_versions = []
        try:
            with self.db_manager.connection(DatabaseRole.MIGRATION) as conn:
                already_applied = set(self.get_applied_migrations(conn))

                for file_path in migration_files:
                    version = file_path.stem
                    if version in already_applied:
                        continue

                    logger.info("Applying migration: %s", version)
                    sql_content = file_path.read_text(encoding="utf-8")

                    with conn.transaction():
                        with conn.cursor() as cur:
                            cur.execute(sql_content)
                            # Record applied version if schema_migrations table is now present
                            cur.execute(
                                """
                                INSERT INTO website_intel.schema_migrations (version, name, applied_at)
                                VALUES (%s, %s, NOW())
                                ON CONFLICT (version) DO NOTHING;
                                """,
                                (version, file_path.name),
                            )

                    applied_versions.append(version)
                    logger.info("Successfully applied migration: %s", version)

            return len(applied_versions), applied_versions
        except Exception as exc:
            err_msg = f"Failed executing migrations: {exc}"
            logger.error(err_msg, exc_info=True)
            raise MigrationError(err_msg) from exc
