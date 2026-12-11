"""
app/discovery/repository.py
Persistence repository for Phase 7 Website Discovery records.
Uses website_intel.website_discoveries when migration 005 is applied;
otherwise falls back safely to a thread-safe local JSON store so no
unauthorized DDL migrations are executed.
"""

from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import threading
from typing import Dict, List, Optional, Tuple

from app.config import DatabaseRole, get_db_settings
from app.db.connection import DatabaseManager, get_db_manager
from app.discovery.models import DiscoveryRecord, DiscoveryStatus

logger = logging.getLogger(__name__)

DEFAULT_STORE_PATH = Path(__file__).resolve().parent.parent.parent / "data" / "website_discoveries.json"


class WebsiteDiscoveryRepository:
    """Thread-safe persistence layer for discovery results and human review states."""

    _PATH_LOCKS_GUARD = threading.Lock()
    _PATH_LOCKS: Dict[str, threading.Lock] = {}

    @classmethod
    def _lock_for_path(cls, path: Path) -> threading.Lock:
        key = str(path.resolve())
        with cls._PATH_LOCKS_GUARD:
            if key not in cls._PATH_LOCKS:
                cls._PATH_LOCKS[key] = threading.Lock()
            return cls._PATH_LOCKS[key]

    def __init__(
        self,
        db_manager: Optional[DatabaseManager] = None,
        fallback_path: Optional[Path] = None,
        use_postgres: Optional[bool] = None,
    ):
        self.settings = get_db_settings()
        self.db_manager = db_manager or get_db_manager()
        self.fallback_path = Path(fallback_path) if fallback_path else DEFAULT_STORE_PATH
        self._lock = self._lock_for_path(self.fallback_path)
        self._use_pg = use_postgres
        self._pg_synced = False

    def _has_pg_table(self) -> bool:
        if self._use_pg is not None:
            return self._use_pg
        if not self.settings.enabled:
            self._use_pg = False
            return False
        try:
            with self.db_manager.connection(DatabaseRole.RUNTIME) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        f"SELECT to_regclass('{self.settings.website_intel_schema}.website_discoveries') AS tbl;"
                    )
                    row = cur.fetchone()
                    self._use_pg = bool(row and row.get("tbl"))
                    if self._use_pg and not self._pg_synced and self.fallback_path.exists():
                        self._pg_synced = True
                        self._sync_json_to_pg()
                    return self._use_pg
        except Exception as exc:
            logger.debug("Discovery PG table check failed, using local store: %s", exc)
            self._use_pg = False
            return False

    def _sync_json_to_pg(self) -> None:
        """Imports any pre-existing JSON fallback records into PostgreSQL so none are hidden."""
        with self._lock:
            store = self._load_json_store()
        if not store:
            return
        imported = 0
        for item in store.values():
            try:
                rec = DiscoveryRecord(**item)
                self.upsert_record(rec)
                imported += 1
            except Exception as exc:
                logger.warning("Failed syncing discovery record %s to PG: %s", item.get("exhibitor_id"), exc)
        if imported:
            logger.info("Synced %d discovery record(s) from %s to PostgreSQL.", imported, self.fallback_path)

    def _load_json_store(self) -> Dict[str, dict]:
        if not self.fallback_path.exists():
            return {}
        try:
            raw = self.fallback_path.read_text(encoding="utf-8")
            data = json.loads(raw) if raw.strip() else {}
            return data if isinstance(data, dict) else {}
        except Exception as exc:
            logger.warning("Failed reading discovery store %s: %s", self.fallback_path, exc)
            return {}

    def _save_json_store(self, data: Dict[str, dict]) -> None:
        self.fallback_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.fallback_path.with_name(f"{self.fallback_path.name}.{threading.get_ident()}.tmp")
        try:
            tmp.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")
            tmp.replace(self.fallback_path)
        except Exception as exc:
            logger.error("Failed persisting discovery store %s: %s", self.fallback_path, exc, exc_info=True)
            raise

    def upsert_record(self, record: DiscoveryRecord) -> DiscoveryRecord:
        record.updated_at = datetime.now(timezone.utc)
        if self._has_pg_table():
            with self.db_manager.connection(DatabaseRole.RUNTIME) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        f"""
                        INSERT INTO {self.settings.website_intel_schema}.website_discoveries (
                            id, exhibitor_id, original_website, suggested_url, candidate_domain,
                            confidence_score, confidence_band, discovery_status, decision_reason,
                            evidence_signals, candidates, url_source, enrichment_job_id,
                            retry_count, reviewer_notes, created_at, updated_at, reviewed_at
                        ) VALUES (
                            %s::uuid, %s::uuid, %s, %s, %s,
                            %s, %s, %s, %s,
                            %s::jsonb, %s::jsonb, %s, %s::uuid,
                            %s, %s, %s, %s, %s
                        )
                        ON CONFLICT (exhibitor_id) DO UPDATE SET
                            original_website = EXCLUDED.original_website,
                            suggested_url = EXCLUDED.suggested_url,
                            candidate_domain = EXCLUDED.candidate_domain,
                            confidence_score = EXCLUDED.confidence_score,
                            confidence_band = EXCLUDED.confidence_band,
                            discovery_status = EXCLUDED.discovery_status,
                            decision_reason = EXCLUDED.decision_reason,
                            evidence_signals = EXCLUDED.evidence_signals,
                            candidates = EXCLUDED.candidates,
                            url_source = EXCLUDED.url_source,
                            enrichment_job_id = COALESCE(EXCLUDED.enrichment_job_id, website_discoveries.enrichment_job_id),
                            retry_count = EXCLUDED.retry_count,
                            reviewer_notes = EXCLUDED.reviewer_notes,
                            updated_at = EXCLUDED.updated_at,
                            reviewed_at = EXCLUDED.reviewed_at
                        RETURNING id::text AS id;
                        """,
                        (
                            record.id,
                            record.exhibitor_id,
                            record.original_website,
                            record.suggested_url,
                            record.candidate_domain,
                            record.confidence_score,
                            record.confidence_band.value,
                            record.discovery_status.value,
                            record.decision_reason,
                            json.dumps([s.model_dump(mode="json") for s in record.evidence_signals]),
                            json.dumps([c.model_dump(mode="json") for c in record.candidates]),
                            record.url_source,
                            record.enrichment_job_id,
                            record.retry_count,
                            record.reviewer_notes,
                            record.created_at,
                            record.updated_at,
                            record.reviewed_at,
                        ),
                    )
                    row = cur.fetchone()
                    if row:
                        record.id = row["id"]
                conn.commit()
            return record

        with self._lock:
            store = self._load_json_store()
            existing = store.get(record.exhibitor_id)
            if existing and existing.get("id"):
                record.id = existing["id"]
            store[record.exhibitor_id] = record.model_dump(mode="json")
            self._save_json_store(store)
        return record

    def get_by_id(self, discovery_id: str) -> Optional[DiscoveryRecord]:
        if self._has_pg_table():
            with self.db_manager.connection(DatabaseRole.RUNTIME) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        f"""
                        SELECT d.*, e.company_name
                        FROM {self.settings.website_intel_schema}.website_discoveries d
                        JOIN {self.settings.readonly_schema}.exhibitors e ON e.id = d.exhibitor_id
                        WHERE d.id = %s::uuid;
                        """,
                        (discovery_id,),
                    )
                    row = cur.fetchone()
                    return DiscoveryRecord(**row) if row else None

        with self._lock:
            store = self._load_json_store()
            for item in store.values():
                if item.get("id") == discovery_id:
                    return DiscoveryRecord(**item)
        return None

    def get_by_exhibitor_id(self, exhibitor_id: str) -> Optional[DiscoveryRecord]:
        if self._has_pg_table():
            with self.db_manager.connection(DatabaseRole.RUNTIME) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        f"""
                        SELECT d.*, e.company_name
                        FROM {self.settings.website_intel_schema}.website_discoveries d
                        JOIN {self.settings.readonly_schema}.exhibitors e ON e.id = d.exhibitor_id
                        WHERE d.exhibitor_id = %s::uuid;
                        """,
                        (exhibitor_id,),
                    )
                    row = cur.fetchone()
                    return DiscoveryRecord(**row) if row else None

        with self._lock:
            store = self._load_json_store()
            item = store.get(exhibitor_id)
            return DiscoveryRecord(**item) if item else None

    def list_records(
        self,
        status: Optional[str] = None,
        page: int = 1,
        page_size: int = 20,
    ) -> Tuple[List[DiscoveryRecord], int]:
        if self._has_pg_table():
            where = ""
            params: list = []
            if status and status.upper() != "ALL":
                where = "WHERE d.discovery_status = %s"
                params.append(status.upper())
            offset = (max(1, page) - 1) * page_size
            with self.db_manager.connection(DatabaseRole.RUNTIME) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        f"SELECT count(*) AS cnt FROM {self.settings.website_intel_schema}.website_discoveries d {where};",
                        tuple(params),
                    )
                    total = cur.fetchone()["cnt"]
                    cur.execute(
                        f"""
                        SELECT d.*, e.company_name
                        FROM {self.settings.website_intel_schema}.website_discoveries d
                        JOIN {self.settings.readonly_schema}.exhibitors e ON e.id = d.exhibitor_id
                        {where}
                        ORDER BY d.updated_at DESC
                        LIMIT %s OFFSET %s;
                        """,
                        tuple(params) + (page_size, offset),
                    )
                    items = [DiscoveryRecord(**r) for r in cur.fetchall()]
            return items, total

        with self._lock:
            store = self._load_json_store()
            records = [DiscoveryRecord(**v) for v in store.values()]
        if status and status.upper() != "ALL":
            records = [r for r in records if r.discovery_status.value == status.upper()]
        records.sort(key=lambda r: r.updated_at, reverse=True)
        total = len(records)
        start = (max(1, page) - 1) * page_size
        return records[start : start + page_size], total
