"""
app/intelligence/quality/assessor.py
Centralized Data Quality Engine (Architectural Layer 5) for Agent 2.
Assesses field-level availability, provenance, completeness vs verification confidence,
structured data gaps, and technical issues for downstream Agent 3 consumption.
"""

import copy
from datetime import datetime, timedelta, timezone
import logging
import os
from typing import Any, Dict, List, Optional, Union

logger = logging.getLogger(__name__)

DEFAULT_FRESHNESS_TTL_DAYS = 90


def get_freshness_ttl_days(override: Optional[int] = None) -> int:
    """
    Returns a strictly positive freshness TTL in days (default 90).
    Rejects non-integer, zero, or negative values with a warning log and safe fallback.
    """
    if override is not None:
        if isinstance(override, int) and not isinstance(override, bool) and override > 0:
            return override
        logger.warning("Invalid freshness_ttl_days override %r; falling back to %d days.", override, DEFAULT_FRESHNESS_TTL_DAYS)
        return DEFAULT_FRESHNESS_TTL_DAYS

    raw = os.getenv("AGENT2_FRESHNESS_TTL_DAYS")
    if raw is None or not raw.strip():
        return DEFAULT_FRESHNESS_TTL_DAYS
    try:
        val = int(raw.strip())
    except ValueError:
        logger.warning("Invalid AGENT2_FRESHNESS_TTL_DAYS=%r; falling back to %d days.", raw, DEFAULT_FRESHNESS_TTL_DAYS)
        return DEFAULT_FRESHNESS_TTL_DAYS
    if val <= 0:
        logger.warning("Non-positive AGENT2_FRESHNESS_TTL_DAYS=%r; falling back to %d days.", raw, DEFAULT_FRESHNESS_TTL_DAYS)
        return DEFAULT_FRESHNESS_TTL_DAYS
    return val

FIELD_STATES = frozenset({
    "VERIFIED",
    "PARTIAL",
    "SOURCE_ONLY",
    "UNVERIFIED",
    "MISSING",
    "UNAVAILABLE",
    "NOT_ATTEMPTED",
    "NOT_APPLICABLE",
    "STALE",
    "CARRIED_FORWARD",
})

DATA_GAP_CODES = frozenset({
    "MISSING_COMPANY_DESCRIPTION",
    "MISSING_INDUSTRY",
    "MISSING_PRODUCTS",
    "MISSING_SERVICES",
    "MISSING_EMAIL",
    "MISSING_PHONE",
    "MISSING_LOCATION",
    "MISSING_WEBSITE",
    "SOURCE_ONLY_EMAIL",
    "SOURCE_ONLY_PHONE",
    "SOURCE_ONLY_LOCATION",
    "LEADERSHIP_NOT_FOUND",
    "LEADERSHIP_UNVERIFIED",
    "AMBIGUOUS_PERSON_ROLE",
    "COMPANY_IDENTITY_MISMATCH",
    "INSUFFICIENT_EVIDENCE",
    "STALE_INFORMATION",
})

TECHNICAL_ERROR_CODES = frozenset({
    "SSL_ERROR",
    "DNS_ERROR",
    "TIMEOUT",
    "ROBOTS_BLOCKED",
    "HTTP_401",
    "HTTP_403",
    "HTTP_404",
    "HTTP_429",
    "HTTP_5XX",
    "CAPTCHA_DETECTED",
    "ANTI_BOT_DETECTED",
    "LOGIN_REQUIRED",
    "INVALID_URL",
    "RENDERING_FAILURE",
    "UNKNOWN_FAILURE",
})


class DataQualityAssessor:
    """Deterministic field-level and company-level data quality evaluator."""

    @staticmethod
    def _is_source_only_record(item: Dict[str, Any]) -> bool:
        """Returns True when a contact or location came solely from Agent 1 source data."""
        rid = str(item.get("id") or "")
        src = str(item.get("source") or "").strip().lower()
        return rid.startswith("src_") or src == "agent1_source" or bool(item.get("source_only"))

    @classmethod
    def _evaluate_sourced_field(
        cls,
        *,
        website_items: List[Dict[str, Any]],
        source_items: List[Dict[str, Any]],
        has_source_flag: bool,
        verified_reason: str,
        missing_state: Dict[str, Any],
    ) -> Dict[str, Any]:
        has_web = bool(website_items)
        has_src = bool(source_items) or bool(has_source_flag)
        if has_web:
            return {
                "status": "VERIFIED",
                "reason": verified_reason,
                "provenance": "COMBINED" if has_src else "WEBSITE_EXTRACTED",
            }
        if has_src:
            return {
                "status": "SOURCE_ONLY",
                "reason": "AGENT1_SOURCE_ONLY",
                "provenance": "AGENT1_SOURCE_ONLY",
            }
        return missing_state

    @classmethod
    def assess(
        cls,
        *,
        website_url: Optional[str] = None,
        declared_name: Optional[str] = None,
        summary_250: Optional[str] = None,
        industries: Optional[List[Dict[str, Any]]] = None,
        products: Optional[List[Dict[str, Any]]] = None,
        contacts: Optional[List[Dict[str, Any]]] = None,
        locations: Optional[List[Dict[str, Any]]] = None,
        technologies: Optional[List[Dict[str, Any]]] = None,
        people: Optional[List[Dict[str, Any]]] = None,
        team_verification_status: str = "MANUAL_CHECK_REQUIRED",
        team_verification_reason: Optional[str] = None,
        technical_issues: Optional[List[Dict[str, Any]]] = None,
        crawl_failed: bool = False,
        last_crawled_at: Optional[Union[str, datetime]] = None,
        freshness_ttl_days: Optional[int] = None,
    ) -> Dict[str, Any]:
        industries = list(industries or [])
        products = list(products or [])
        contacts = list(contacts or [])
        locations = list(locations or [])
        technologies = list(technologies or [])
        people = list(people or [])
        technical_issues = list(technical_issues or [])

        has_site = bool((website_url or "").strip())
        site_blocked = crawl_failed or any(
            (ti.get("code") in ("SSL_ERROR", "DNS_ERROR", "ROBOTS_BLOCKED", "CAPTCHA_DETECTED", "ANTI_BOT_DETECTED", "LOGIN_REQUIRED"))
            for ti in technical_issues
        )

        def _missing_or_unavailable(gap_code: str) -> Dict[str, Any]:
            if not has_site:
                return {"status": "NOT_ATTEMPTED", "reason": "MISSING_WEBSITE"}
            if site_blocked:
                return {"status": "UNAVAILABLE", "reason": gap_code}
            return {"status": "MISSING", "reason": gap_code}

        emails = [c for c in contacts if (c.get("contact_type") or "").upper() == "EMAIL"]
        web_emails = [c for c in emails if not cls._is_source_only_record(c)]
        src_emails = [c for c in emails if cls._is_source_only_record(c)]
        phones = [c for c in contacts if (c.get("contact_type") or "").upper() == "PHONE"]
        web_phones = [c for c in phones if not cls._is_source_only_record(c)]
        src_phones = [c for c in phones if cls._is_source_only_record(c)]
        web_locations = [loc for loc in locations if not cls._is_source_only_record(loc)]
        src_locations = [loc for loc in locations if cls._is_source_only_record(loc)]
        prod_items = [p for p in products if (p.get("offering_type") or "PRODUCT").upper() == "PRODUCT"]
        svc_items = [p for p in products if (p.get("offering_type") or "").upper() == "SERVICE"]

        field_states: Dict[str, Dict[str, Any]] = {}
        field_states["company_identity"] = (
            {"status": "VERIFIED", "reason": "CANONICAL_IDENTITY_PRESENT"}
            if (declared_name or "").strip()
            else {"status": "MISSING", "reason": "COMPANY_IDENTITY_MISMATCH"}
        )
        field_states["description"] = (
            {"status": "VERIFIED", "reason": "DESCRIPTION_EXTRACTED"}
            if (summary_250 or "").strip()
            else _missing_or_unavailable("MISSING_COMPANY_DESCRIPTION")
        )
        field_states["industry"] = (
            {"status": "PARTIAL" if len(industries) == 1 else "VERIFIED", "reason": "INDUSTRY_CLASSIFIED"}
            if industries
            else _missing_or_unavailable("MISSING_INDUSTRY")
        )
        field_states["products"] = (
            {"status": "VERIFIED", "reason": "PRODUCTS_EXTRACTED"}
            if prod_items
            else _missing_or_unavailable("MISSING_PRODUCTS")
        )
        field_states["services"] = (
            {"status": "VERIFIED", "reason": "SERVICES_EXTRACTED"}
            if svc_items
            else _missing_or_unavailable("MISSING_SERVICES")
        )
        field_states["email"] = cls._evaluate_sourced_field(
            website_items=web_emails,
            source_items=src_emails,
            has_source_flag=False,
            verified_reason="EMAIL_EXTRACTED",
            missing_state=_missing_or_unavailable("MISSING_EMAIL"),
        )
        field_states["phone"] = cls._evaluate_sourced_field(
            website_items=web_phones,
            source_items=src_phones,
            has_source_flag=False,
            verified_reason="PHONE_EXTRACTED",
            missing_state=_missing_or_unavailable("MISSING_PHONE"),
        )
        field_states["location"] = cls._evaluate_sourced_field(
            website_items=web_locations,
            source_items=src_locations,
            has_source_flag=False,
            verified_reason="LOCATION_EXTRACTED",
            missing_state=_missing_or_unavailable("MISSING_LOCATION"),
        )
        field_states["technology_stack"] = (
            {"status": "PARTIAL" if len(technologies) < 2 else "VERIFIED", "reason": "TECH_DETECTED"}
            if technologies
            else ({"status": "NOT_APPLICABLE", "reason": "MISSING_WEBSITE"} if not has_site else _missing_or_unavailable("INSUFFICIENT_EVIDENCE"))
        )

        # Leadership state respects CARRIED_FORWARD vs VERIFIED vs PARTIAL vs UNVERIFIED vs MISSING
        tv_upper = (team_verification_status or "MANUAL_CHECK_REQUIRED").upper()
        any_carried = any(bool(p.get("carried_forward")) for p in people)
        any_reconfirmed = any(bool(p.get("reconfirmed_in_latest_crawl", True)) and not p.get("carried_forward") for p in people)
        if tv_upper == "VERIFIED" and people:
            lead_state = {"status": "VERIFIED", "reason": team_verification_reason or "VERIFIED_LEADERSHIP_PRESENT"}
        elif people and any_carried and not any_reconfirmed:
            lead_state = {"status": "CARRIED_FORWARD", "reason": team_verification_reason or "CARRIED_FORWARD_NOT_RECONFIRMED"}
        elif tv_upper == "PARTIAL" or (people and any_carried):
            lead_state = {"status": "PARTIAL", "reason": team_verification_reason or "LEADERSHIP_UNVERIFIED"}
        elif people:
            lead_state = {"status": "UNVERIFIED", "reason": "LEADERSHIP_UNVERIFIED"}
        elif site_blocked or team_verification_reason == "RELEVANT_PAGE_UNAVAILABLE":
            lead_state = {"status": "UNAVAILABLE", "reason": team_verification_reason or "RELEVANT_PAGE_UNAVAILABLE"}
        elif team_verification_reason == "AMBIGUOUS_PERSON_ROLE":
            lead_state = {"status": "UNVERIFIED", "reason": "AMBIGUOUS_PERSON_ROLE"}
        else:
            lead_state = {"status": "MISSING", "reason": "LEADERSHIP_NOT_FOUND"}
        field_states["leadership"] = lead_state

        # Freshness / STALE evaluation (delegated to shared apply_freshness helper)
        base_dq = {
            "profile_status": "MANUAL_REVIEW_REQUIRED",
            "completeness_score": 0.0,
            "verification_confidence": 0.0,
            "field_states": field_states,
            "missing_fields": [],
            "verification_required": [],
            "data_gaps": [],
            "manual_review_reasons": [],
            "_has_site": has_site,
            "_site_blocked": site_blocked,
            "_has_people": bool(people),
            "_technical_issues": technical_issues,
        }
        return cls.apply_freshness(
            base_dq,
            last_crawled_at=last_crawled_at,
            freshness_ttl_days=freshness_ttl_days,
        )

    @classmethod
    def reconcile_source_provenance(
        cls,
        dq: Dict[str, Any],
        *,
        contacts: Optional[List[Dict[str, Any]]] = None,
        locations: Optional[List[Dict[str, Any]]] = None,
        has_source_email: bool = False,
        has_source_phone: bool = False,
        has_source_location: bool = False,
    ) -> Dict[str, Any]:
        """
        Reconciles persisted website-only DataQuality states with merged Agent 1 source
        records without marking Agent 1 source-only data as website VERIFIED or MISSING.
        """
        out = copy.deepcopy(dq or {})
        field_states = dict(out.get("field_states") or {})
        contacts = list(contacts or [])
        locations = list(locations or [])

        emails = [c for c in contacts if (c.get("contact_type") or "").upper() == "EMAIL"]
        web_emails = [c for c in emails if not cls._is_source_only_record(c)]
        src_emails = [c for c in emails if cls._is_source_only_record(c)]
        phones = [c for c in contacts if (c.get("contact_type") or "").upper() == "PHONE"]
        web_phones = [c for c in phones if not cls._is_source_only_record(c)]
        src_phones = [c for c in phones if cls._is_source_only_record(c)]
        web_locs = [loc for loc in locations if not cls._is_source_only_record(loc)]
        src_locs = [loc for loc in locations if cls._is_source_only_record(loc)]

        email_cur = dict(field_states.get("email") or {"status": "MISSING", "reason": "MISSING_EMAIL"})
        if email_cur.get("status") in ("MISSING", "UNAVAILABLE", "NOT_ATTEMPTED") or web_emails or src_emails or has_source_email:
            if email_cur.get("status") != "STALE":
                field_states["email"] = cls._evaluate_sourced_field(
                    website_items=web_emails,
                    source_items=src_emails,
                    has_source_flag=has_source_email,
                    verified_reason=email_cur.get("reason") or "EMAIL_EXTRACTED",
                    missing_state=email_cur if email_cur.get("status") in ("MISSING", "UNAVAILABLE", "NOT_ATTEMPTED") else {"status": "MISSING", "reason": "MISSING_EMAIL"},
                )

        phone_cur = dict(field_states.get("phone") or {"status": "MISSING", "reason": "MISSING_PHONE"})
        if phone_cur.get("status") in ("MISSING", "UNAVAILABLE", "NOT_ATTEMPTED") or web_phones or src_phones or has_source_phone:
            if phone_cur.get("status") != "STALE":
                field_states["phone"] = cls._evaluate_sourced_field(
                    website_items=web_phones,
                    source_items=src_phones,
                    has_source_flag=has_source_phone,
                    verified_reason=phone_cur.get("reason") or "PHONE_EXTRACTED",
                    missing_state=phone_cur if phone_cur.get("status") in ("MISSING", "UNAVAILABLE", "NOT_ATTEMPTED") else {"status": "MISSING", "reason": "MISSING_PHONE"},
                )

        loc_cur = dict(field_states.get("location") or {"status": "MISSING", "reason": "MISSING_LOCATION"})
        if loc_cur.get("status") in ("MISSING", "UNAVAILABLE", "NOT_ATTEMPTED") or web_locs or src_locs or has_source_location:
            if loc_cur.get("status") != "STALE":
                field_states["location"] = cls._evaluate_sourced_field(
                    website_items=web_locs,
                    source_items=src_locs,
                    has_source_flag=has_source_location,
                    verified_reason=loc_cur.get("reason") or "LOCATION_EXTRACTED",
                    missing_state=loc_cur if loc_cur.get("status") in ("MISSING", "UNAVAILABLE", "NOT_ATTEMPTED") else {"status": "MISSING", "reason": "MISSING_LOCATION"},
                )

        out["field_states"] = field_states
        return out

    @classmethod
    def apply_freshness(
        cls,
        dq: Dict[str, Any],
        *,
        last_crawled_at: Optional[Union[str, datetime]] = None,
        freshness_ttl_days: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Re-evaluates freshness on a DataQuality dictionary without mutating the input
        or overwriting persisted historical snapshots. Never turns MISSING, UNAVAILABLE,
        NOT_ATTEMPTED, NOT_APPLICABLE, or CARRIED_FORWARD into STALE.
        """
        out = copy.deepcopy(dq or {})
        field_states = dict(out.get("field_states") or {})
        has_site = bool(out.pop("_has_site", True))
        site_blocked = bool(out.pop("_site_blocked", False))
        has_people = bool(out.pop("_has_people", field_states.get("leadership", {}).get("status") not in ("MISSING", "UNAVAILABLE", None)))
        technical_issues = list(out.pop("_technical_issues", []))

        ttl_days = get_freshness_ttl_days(freshness_ttl_days)
        parsed_ts: Optional[datetime] = None
        if isinstance(last_crawled_at, datetime):
            parsed_ts = last_crawled_at if last_crawled_at.tzinfo else last_crawled_at.replace(tzinfo=timezone.utc)
        elif isinstance(last_crawled_at, str) and last_crawled_at.strip():
            try:
                raw_s = last_crawled_at.strip().replace("Z", "+00:00")
                dt_val = datetime.fromisoformat(raw_s)
                parsed_ts = dt_val if dt_val.tzinfo else dt_val.replace(tzinfo=timezone.utc)
            except ValueError:
                parsed_ts = None

        is_stale = bool(
            parsed_ts is not None
            and (datetime.now(timezone.utc) - parsed_ts) > timedelta(days=ttl_days)
        )
        if is_stale:
            for fk, fv in field_states.items():
                if isinstance(fv, dict) and fv.get("status") in ("VERIFIED", "PARTIAL", "UNVERIFIED"):
                    field_states[fk] = {"status": "STALE", "reason": "STALE_INFORMATION"}

        missing_fields = [k for k, v in field_states.items() if v.get("status") in ("MISSING", "UNAVAILABLE", "NOT_ATTEMPTED")]
        verification_required = [
            k for k, v in field_states.items()
            if v.get("status") in ("PARTIAL", "UNVERIFIED", "UNAVAILABLE", "CARRIED_FORWARD", "MISSING", "STALE")
            and k in ("leadership", "company_identity", "industry")
        ]
        data_gaps: List[str] = []
        for k, v in field_states.items():
            if v.get("status") in ("MISSING", "UNAVAILABLE", "UNVERIFIED", "CARRIED_FORWARD", "NOT_ATTEMPTED", "STALE"):
                code = v.get("reason")
                if code in DATA_GAP_CODES and code not in data_gaps:
                    data_gaps.append(code)
                elif k == "leadership" and "LEADERSHIP_NOT_FOUND" not in data_gaps and not has_people:
                    data_gaps.append("LEADERSHIP_NOT_FOUND")

        if not has_site and "MISSING_WEBSITE" not in data_gaps:
            data_gaps.append("MISSING_WEBSITE")

        manual_review_reasons = list(data_gaps)
        for existing_r in out.get("manual_review_reasons") or []:
            if existing_r in TECHNICAL_ERROR_CODES and existing_r not in manual_review_reasons:
                manual_review_reasons.append(existing_r)
        for ti in technical_issues:
            code = ti.get("code")
            if code and code not in manual_review_reasons:
                manual_review_reasons.append(code)

        verified_count = sum(1 for v in field_states.values() if v.get("status") == "VERIFIED")
        partial_count = sum(1 for v in field_states.values() if v.get("status") in ("PARTIAL", "CARRIED_FORWARD", "SOURCE_ONLY"))
        total_fields = max(1, len(field_states))
        completeness_score = round((verified_count + 0.5 * partial_count) / total_fields, 2)
        verification_confidence = round(verified_count / total_fields, 2)

        if verified_count == total_fields:
            profile_status = "VERIFIED"
        elif site_blocked and verified_count <= 1:
            profile_status = "UNAVAILABLE"
        elif verified_count > 0 or partial_count > 0:
            profile_status = "PARTIAL"
        else:
            profile_status = "MANUAL_REVIEW_REQUIRED"

        return {
            "profile_status": profile_status,
            "completeness_score": completeness_score,
            "verification_confidence": verification_confidence,
            "last_crawled_at": parsed_ts.isoformat() if parsed_ts else None,
            "field_states": field_states,
            "missing_fields": missing_fields,
            "verification_required": verification_required,
            "data_gaps": data_gaps,
            "manual_review_reasons": manual_review_reasons,
        }
