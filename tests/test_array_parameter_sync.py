"""
tests/test_array_parameter_sync.py

Milestone 4.4.4.6C: Unit tests verifying PostgreSQL array parameter correction
in IntelRepositoryWriter._sync_company_industries and _sync_company_locations.

Covers:
- Empty incoming arrays ([]).
- Single incoming value.
- Multiple incoming values.
- Existing values retained correctly.
- Stale values deleted correctly via NOT (column = ANY(%s)).
- No duplicate records after repeated synchronization (ON CONFLICT DO UPDATE).
- Scoped contracts: None preserves existing, [] clears snapshot.
- Psycopg array adaptation verification (ListDumper generates valid array format).
"""

import json
from unittest.mock import MagicMock, call
import uuid
from datetime import datetime, timezone, timedelta
import pytest
from psycopg.types.array import ListDumper

from app.db.contracts import (
    IndustryItem,
    LocationItem,
    OfferingItem,
    ProfileFinalizationRequest,
)
from app.db.repository_writer import IntelRepositoryWriter


class TestPostgreSQLArrayParameterCorrection:
    """Verifies that company_industries and company_locations synchronization uses ANY(%s) with Python lists."""

    @pytest.fixture
    def writer_and_mock(self):
        mock_db = MagicMock()
        mock_conn = MagicMock()
        mock_cur = MagicMock()
        mock_conn.cursor.return_value.__enter__.return_value = mock_cur
        mock_db.connection.return_value.__enter__.return_value = mock_conn
        writer = IntelRepositoryWriter(db_manager=mock_db)
        return writer, mock_cur, mock_conn

    def test_psycopg_adapts_python_list_to_postgres_array(self):
        """Verifies psycopg ListDumper adapts Python list of strings into Postgres array format."""
        dumper = ListDumper(list)

        # Single value
        single = dumper.dump(["V_SYNTH_HEALTH"])
        assert single == b"{V_SYNTH_HEALTH}"

        # Multiple values
        multiple = dumper.dump(["V_SYNTH_HEALTH", "V_SYNTH_CLOUD"])
        assert multiple == b"{V_SYNTH_HEALTH,V_SYNTH_CLOUD}"

        # Values containing spaces, commas, quotes (properly escaped by psycopg)
        addresses = dumper.dump(["100 Main St, Suite 400", "500 Tech Blvd"])
        assert addresses == b'{"100 Main St, Suite 400","500 Tech Blvd"}'

    def test_sync_industries_empty_list_clears_snapshot(self, writer_and_mock):
        """When industries=[], all industry records for profile are deleted unconditionally."""
        writer, mock_cur, _ = writer_and_mock
        profile_id = str(uuid.uuid4())

        writer._sync_company_industries(mock_cur, profile_id, [])

        assert mock_cur.execute.call_count == 1
        query, params = mock_cur.execute.call_args[0]
        assert "DELETE FROM website_intel.company_industries WHERE profile_id = %s;" in query
        assert params == (profile_id,)

    def test_sync_industries_single_value_uses_any_array_parameter(self, writer_and_mock):
        """When industries has 1 item, executes DELETE with NOT (vertical_id = ANY(%s)) passing list."""
        writer, mock_cur, _ = writer_and_mock
        profile_id = str(uuid.uuid4())
        item = IndustryItem(
            vertical_id="V_HEALTH",
            vertical_name="Healthcare",
            classification_type="PRIMARY",
            is_primary=True,
            confidence_score=0.95,
            evidence_history=[{"source": "test"}],
        )

        writer._sync_company_industries(mock_cur, profile_id, [item])

        # Call 1: Scoped delete of stale records
        del_query, del_params = mock_cur.execute.call_args_list[0][0]
        assert "NOT (vertical_id = ANY(%s))" in del_query
        assert "NOT IN" not in del_query
        assert del_params == (profile_id, ["V_HEALTH"])
        assert isinstance(del_params[1], list)  # MUST be a list for psycopg array adaptation

        # Call 2: Upsert with ON CONFLICT
        upsert_query, upsert_params = mock_cur.execute.call_args_list[1][0]
        assert "INSERT INTO website_intel.company_industries" in upsert_query
        assert "ON CONFLICT (profile_id, vertical_id) DO UPDATE" in upsert_query
        assert upsert_params[0] == profile_id
        assert upsert_params[1] == "V_HEALTH"

    def test_sync_industries_multiple_values_retains_and_upserts(self, writer_and_mock):
        """When industries has multiple items, passes full list to ANY(%s) and upserts each item."""
        writer, mock_cur, _ = writer_and_mock
        profile_id = str(uuid.uuid4())
        items = [
            IndustryItem(vertical_id="V_HEALTH", vertical_name="Health", classification_type="PRIMARY", is_primary=True),
            IndustryItem(vertical_id="V_CLOUD", vertical_name="Cloud", classification_type="SECONDARY", is_primary=False),
            IndustryItem(vertical_id="V_AI", vertical_name="Artificial Intelligence", classification_type="SECONDARY", is_primary=False),
        ]

        writer._sync_company_industries(mock_cur, profile_id, items)

        del_query, del_params = mock_cur.execute.call_args_list[0][0]
        assert "NOT (vertical_id = ANY(%s))" in del_query
        assert del_params == (profile_id, ["V_HEALTH", "V_CLOUD", "V_AI"])

        # 1 delete + 3 upserts = 4 execute calls
        assert mock_cur.execute.call_count == 4
        for i in range(1, 4):
            q, p = mock_cur.execute.call_args_list[i][0]
            assert "INSERT INTO website_intel.company_industries" in q
            assert "ON CONFLICT (profile_id, vertical_id) DO UPDATE" in q
            assert p[0] == profile_id
            assert p[1] in ["V_HEALTH", "V_CLOUD", "V_AI"]

    def test_sync_locations_empty_list_clears_snapshot(self, writer_and_mock):
        """When locations=[], all location records for profile are deleted unconditionally."""
        writer, mock_cur, _ = writer_and_mock
        profile_id = str(uuid.uuid4())

        writer._sync_company_locations(mock_cur, profile_id, [])

        assert mock_cur.execute.call_count == 1
        query, params = mock_cur.execute.call_args[0]
        assert "DELETE FROM website_intel.company_locations WHERE profile_id = %s;" in query
        assert params == (profile_id,)

    def test_sync_locations_single_value_uses_any_array_parameter(self, writer_and_mock):
        """When locations has 1 item, executes DELETE with NOT (raw_address = ANY(%s)) passing list."""
        writer, mock_cur, _ = writer_and_mock
        profile_id = str(uuid.uuid4())
        item = LocationItem(
            location_type="HEADQUARTERS",
            raw_address="100 Synthetic Way, Silicon Forest, CA 94000",
            street_address="100 Synthetic Way",
            city="Silicon Forest",
            region="CA",
            postal_code="94000",
            country="US",
            confidence_score=0.92,
        )

        writer._sync_company_locations(mock_cur, profile_id, [item])

        del_query, del_params = mock_cur.execute.call_args_list[0][0]
        assert "NOT (raw_address = ANY(%s))" in del_query
        assert "NOT IN" not in del_query
        assert del_params == (profile_id, ["100 Synthetic Way, Silicon Forest, CA 94000"])
        assert isinstance(del_params[1], list)  # MUST be a list for psycopg array adaptation

        upsert_query, upsert_params = mock_cur.execute.call_args_list[1][0]
        assert "INSERT INTO website_intel.company_locations" in upsert_query
        assert "ON CONFLICT (profile_id, raw_address) DO UPDATE" in upsert_query
        assert upsert_params[0] == profile_id
        assert upsert_params[2] == "100 Synthetic Way, Silicon Forest, CA 94000"

    def test_sync_locations_multiple_values_retains_and_upserts(self, writer_and_mock):
        """When locations has multiple items, passes full list to ANY(%s) and upserts each item."""
        writer, mock_cur, _ = writer_and_mock
        profile_id = str(uuid.uuid4())
        items = [
            LocationItem(location_type="HEADQUARTERS", raw_address="100 Main St"),
            LocationItem(location_type="BRANCH", raw_address="200 Broadway Ave"),
        ]

        writer._sync_company_locations(mock_cur, profile_id, items)

        del_query, del_params = mock_cur.execute.call_args_list[0][0]
        assert "NOT (raw_address = ANY(%s))" in del_query
        assert del_params == (profile_id, ["100 Main St", "200 Broadway Ave"])

        assert mock_cur.execute.call_count == 3
        for i in range(1, 3):
            q, p = mock_cur.execute.call_args_list[i][0]
            assert "INSERT INTO website_intel.company_locations" in q
            assert "ON CONFLICT (profile_id, raw_address) DO UPDATE" in q
            assert p[0] == profile_id
            assert p[2] in ["100 Main St", "200 Broadway Ave"]

    def test_repeated_synchronization_is_idempotent_no_duplicate_records(self, writer_and_mock):
        """Repeatedly calling synchronization with the same items performs upsert without duplicate errors."""
        writer, mock_cur, _ = writer_and_mock
        profile_id = str(uuid.uuid4())
        ind_items = [
            IndustryItem(vertical_id="V_HEALTH", vertical_name="Health", classification_type="PRIMARY", is_primary=True),
        ]
        loc_items = [
            LocationItem(location_type="OFFICE", raw_address="100 Main St"),
        ]

        # Call once
        writer._sync_company_industries(mock_cur, profile_id, ind_items)
        writer._sync_company_locations(mock_cur, profile_id, loc_items)

        # Call twice (repeat)
        writer._sync_company_industries(mock_cur, profile_id, ind_items)
        writer._sync_company_locations(mock_cur, profile_id, loc_items)

        # All INSERT statements include ON CONFLICT DO UPDATE
        for call_item in mock_cur.execute.call_args_list:
            q = call_item[0][0]
            if "INSERT INTO website_intel.company_industries" in q:
                assert "ON CONFLICT (profile_id, vertical_id) DO UPDATE" in q
            elif "INSERT INTO website_intel.company_locations" in q:
                assert "ON CONFLICT (profile_id, raw_address) DO UPDATE" in q

    def test_end_to_end_finalization_preserves_none_and_applies_array_sync(self, writer_and_mock):
        """Verifies finalize_and_promote_profile correctly skips when None, clears when [], and syncs when non-empty."""
        writer, mock_cur, mock_conn = writer_and_mock
        job_id = str(uuid.uuid4())
        exhibitor_id = str(uuid.uuid4())
        lease_token = str(uuid.uuid4())
        profile_id = str(uuid.uuid4())
        seq = 10

        # Mock cursor for lease check, sequence fencing, and profile insert
        mock_cur.fetchone.side_effect = [
            # Job row
            {
                "id": job_id,
                "exhibitor_id": exhibitor_id,
                "worker_id": "worker-1",
                "lease_token": lease_token,
                "status": "RUNNING",
                "lease_expires_at": datetime.now(timezone.utc) + timedelta(seconds=200),
                "request_sequence": seq,
                "canonical_origin": "https://example.com",
                "crawl_started_at": datetime.now(timezone.utc),
            },
            {"now_clock": datetime.now(timezone.utc)},
            # Existing profile
            {"id": profile_id, "exhibitor_id": exhibitor_id, "job_id": job_id, "request_sequence": seq},
            {"id": profile_id, "exhibitor_id": exhibitor_id, "job_id": job_id, "request_sequence": seq, "is_latest": True},
            {"max_seq": seq},
            {"id": profile_id, "request_sequence": seq},
            {"next_ver": 2},
            {"evidence_history": [], "confidence": 0.85},
        ]
        mock_cur.fetchall.return_value = []

        req = ProfileFinalizationRequest(
            job_id=job_id,
            exhibitor_id=exhibitor_id,
            worker_id="worker-1",
            lease_token=lease_token,
            profile_id=profile_id,
            canonical_origin="https://example.com",
            final_website_url="https://example.com",
            company_name="Acme Corp",
            industries=[
                IndustryItem(vertical_id="V_HEALTH", vertical_name="Health", classification_type="PRIMARY", is_primary=True),
            ],
            locations=[
                LocationItem(location_type="HQ", raw_address="100 Main St"),
            ],
            products=None,  # MUST PRESERVE: no queries touching company_products
            contacts=[],    # MUST CLEAR: unconditional delete
        )

        writer.finalize_and_promote_profile(req)
        assert mock_conn.commit.called

        executed_sqls = [call[0][0] for call in mock_cur.execute.call_args_list]

        # 1. products was None -> NO company_products queries
        assert not any("website_intel.company_products" in sql for sql in executed_sqls)

        # 2. contacts was [] -> unconditional clear
        assert any("DELETE FROM website_intel.company_contacts WHERE profile_id = %s;" in sql for sql in executed_sqls)

        # 3. industries had items -> scoped delete via ANY(%s) + upsert
        assert any("NOT (vertical_id = ANY(%s))" in sql for sql in executed_sqls)
        assert any("INSERT INTO website_intel.company_industries" in sql for sql in executed_sqls)

        # 4. locations had items -> scoped delete via ANY(%s) + upsert
        assert any("NOT (raw_address = ANY(%s))" in sql for sql in executed_sqls)
        assert any("INSERT INTO website_intel.company_locations" in sql for sql in executed_sqls)
