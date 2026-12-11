"""
app/intelligence/extractors/technology_extractor.py
Deterministic technology fingerprinting engine for Phase 4 Milestone 4.2.
Processes in-memory PageArtifact objects using the deterministic technology registry.
Guarantees strict category boundaries, evidence provenance, and multi-page aggregation.
Does not issue network requests or mutate database records.
"""

from datetime import datetime, timezone
import logging
from typing import Dict, List, Optional, Set, Tuple

from app.intelligence.extractors.technology_registry import (
    DetectionRule,
    TECHNOLOGY_REGISTRY,
    TechnologySignature,
)
from app.intelligence.models import (
    EvidenceTuple,
    ExtractedTechnology,
    ExtractedTechnologyResult,
    ExtractionMethod,
    PageArtifact,
    TechnologyCategory,
)

logger = logging.getLogger(__name__)


class TechnologyExtractor:
    """
    Deterministic technology extraction engine.
    Extracts web technologies from PageArtifact objects strictly using in-memory data
    without external network requests or non-deterministic heuristics.
    """

    @classmethod
    def extract_from_artifact(cls, artifact: PageArtifact) -> ExtractedTechnologyResult:
        """
        Extracts all matching technologies from a single PageArtifact.
        Returns ExtractedTechnologyResult containing verified findings with evidence.
        """
        result = ExtractedTechnologyResult()
        source_url = artifact.final_url or artifact.requested_url

        # Track detected technologies on this artifact: name -> (signature, List[EvidenceTuple], Optional[str])
        detected_map: Dict[str, Tuple[TechnologySignature, List[EvidenceTuple], Optional[str]]] = {}

        for sig in TECHNOLOGY_REGISTRY:
            evidence_list: List[EvidenceTuple] = []
            extracted_version: Optional[str] = None
            highest_version_conf = -1.0

            for rule in sig.rules:
                matches, val, ver = cls._evaluate_rule(rule, artifact)
                if matches and val:
                    # Construct evidence tuple
                    ev = EvidenceTuple(
                        source_url=source_url,
                        supporting_text=val[:1500],
                        extraction_method=rule.extraction_method,
                        heuristic_score=round(rule.confidence, 2),
                        is_directly_observed=rule.is_directly_observed,
                        extracted_at=datetime.now(timezone.utc),
                    )
                    evidence_list.append(ev)

                    # Update version if captured with higher or equal rule confidence
                    if ver and rule.confidence > highest_version_conf:
                        extracted_version = ver
                        highest_version_conf = rule.confidence

            if evidence_list:
                detected_map[sig.name] = (sig, evidence_list, extracted_version)

        # Handle implied technologies (e.g. Next.js implies React, WooCommerce implies WordPress)
        cls._apply_implications(detected_map, source_url)

        # Build ExtractedTechnology models
        for name, (sig, evidence_list, version) in detected_map.items():
            confidence = cls._calculate_confidence(evidence_list)
            is_inferred = all(not ev.is_directly_observed for ev in evidence_list)
            tech = ExtractedTechnology(
                name=sig.name,
                category=sig.category,
                version=version,
                is_inferred=is_inferred,
                evidence=evidence_list,
                confidence=confidence,
                detected_at=datetime.now(timezone.utc),
            )
            result.technologies.append(tech)

        result.total_technologies_detected = len(result.technologies)
        return result

    @classmethod
    def extract_from_artifacts(
        cls, artifacts: List[PageArtifact]
    ) -> ExtractedTechnologyResult:
        """
        Aggregates and deduplicates technology findings across multiple PageArtifacts
        representing a complete company crawl.
        Conservatively resolves conflicting versions and prevents certainty inflation
        from repeated weak signals.
        """
        combined = ExtractedTechnologyResult()
        # Aggregation map: canonical name lower -> dict of aggregated data
        tech_map: Dict[str, Dict] = {}

        for art in artifacts:
            single_result = cls.extract_from_artifact(art)
            for tech in single_result.technologies:
                norm_name = tech.name.lower()
                if norm_name not in tech_map:
                    tech_map[norm_name] = {
                        "name": tech.name,
                        "category": tech.category,
                        "evidence": [],
                        "versions": {},  # version -> list of (confidence, crawl_depth)
                        "seen_evidence_keys": set(),
                    }

                entry = tech_map[norm_name]

                # Deduplicate and append evidence items
                for ev in tech.evidence:
                    key = (ev.source_url, ev.supporting_text, ev.extraction_method)
                    if key not in entry["seen_evidence_keys"]:
                        entry["seen_evidence_keys"].add(key)
                        entry["evidence"].append(ev)

                # Record version if present
                if tech.version:
                    v_clean = tech.version.strip()
                    if v_clean:
                        if v_clean not in entry["versions"]:
                            entry["versions"][v_clean] = []
                        entry["versions"][v_clean].append((tech.confidence, art.crawl_depth))

        # Reconcile final findings
        for norm_name, data in tech_map.items():
            evidence_list = data["evidence"]
            resolved_version = cls._resolve_versions(data["versions"])
            confidence = cls._calculate_confidence(evidence_list)
            is_inferred = all(not ev.is_directly_observed for ev in evidence_list)

            final_tech = ExtractedTechnology(
                name=data["name"],
                category=data["category"],
                version=resolved_version,
                is_inferred=is_inferred,
                evidence=evidence_list,
                confidence=confidence,
                detected_at=datetime.now(timezone.utc),
            )
            combined.technologies.append(final_tech)

        combined.total_technologies_detected = len(combined.technologies)
        return combined

    @classmethod
    def _evaluate_rule(
        cls, rule: DetectionRule, artifact: PageArtifact
    ) -> Tuple[bool, Optional[str], Optional[str]]:
        """
        Evaluates a single DetectionRule against a PageArtifact.
        Returns: (matched: bool, supporting_text: Optional[str], version: Optional[str])
        """
        # 1. Header rule
        if rule.signal_type == "header":
            if not rule.target_key:
                return False, None, None
            header_val = artifact.headers.get(rule.target_key.lower())
            if header_val:
                match = rule.pattern.search(header_val)
                if match:
                    version = None
                    if rule.version_group is not None and rule.version_group <= len(match.groups()):
                        version = match.group(rule.version_group)
                    supporting = f"HTTP Header {rule.target_key}: {header_val}"
                    return True, supporting, version

        # 2. Meta tag rule
        elif rule.signal_type == "meta":
            if not rule.target_key:
                return False, None, None
            meta_val = artifact.meta_tags.get(rule.target_key.lower())
            if meta_val:
                match = rule.pattern.search(meta_val)
                if match:
                    version = None
                    if rule.version_group is not None and rule.version_group <= len(match.groups()):
                        version = match.group(rule.version_group)
                    supporting = f'<meta name="{rule.target_key}" content="{meta_val}">'
                    return True, supporting, version

        # 3. Script source rule
        elif rule.signal_type == "script":
            for script_url in artifact.script_sources:
                match = rule.pattern.search(script_url)
                if match:
                    version = None
                    if rule.version_group is not None and rule.version_group <= len(match.groups()):
                        version = match.group(rule.version_group)
                    supporting = f'<script src="{script_url}">'
                    return True, supporting, version

        # 4. DOM marker rule
        elif rule.signal_type == "dom":
            for marker in artifact.dom_markers:
                match = rule.pattern.search(marker)
                if match:
                    version = None
                    if rule.version_group is not None and rule.version_group <= len(match.groups()):
                        version = match.group(rule.version_group)
                    supporting = f"DOM Marker: {marker}"
                    return True, supporting, version

        # 5. Stylesheet URL rule
        elif rule.signal_type == "stylesheet":
            for css_url in artifact.stylesheet_urls:
                match = rule.pattern.search(css_url)
                if match:
                    version = None
                    if rule.version_group is not None and rule.version_group <= len(match.groups()):
                        version = match.group(rule.version_group)
                    supporting = f'<link rel="stylesheet" href="{css_url}">'
                    return True, supporting, version

        # 6. Inline script snippet rule
        elif rule.signal_type == "inline_script":
            for snippet in artifact.inline_script_snippets:
                match = rule.pattern.search(snippet)
                if match:
                    version = None
                    if rule.version_group is not None and rule.version_group <= len(match.groups()):
                        version = match.group(rule.version_group)
                    matched_text = match.group(0)[:200]
                    supporting = f"Inline script signature: {matched_text}"
                    return True, supporting, version

        # 7. HTML comment rule
        elif rule.signal_type == "comment":
            for comment in artifact.html_comments:
                match = rule.pattern.search(comment)
                if match:
                    version = None
                    if rule.version_group is not None and rule.version_group <= len(match.groups()):
                        version = match.group(rule.version_group)
                    supporting = f"HTML comment: <!-- {comment[:200]} -->"
                    return True, supporting, version

        return False, None, None

    @classmethod
    def _apply_implications(
        cls,
        detected_map: Dict[str, Tuple[TechnologySignature, List[EvidenceTuple], Optional[str]]],
        source_url: str,
    ) -> None:
        """
        Adds implied technologies where technically justified (e.g. Next.js implies React).
        Implied technologies are strictly flagged with is_directly_observed=False and
        DETERMINISTIC_HEURISTIC method.
        """
        sig_lookup = {s.name: s for s in TECHNOLOGY_REGISTRY}
        to_add: Dict[str, Tuple[TechnologySignature, List[EvidenceTuple], Optional[str]]] = {}

        for name, (sig, evidence_list, _) in detected_map.items():
            for implied_name in sig.implied_technologies:
                if implied_name not in detected_map and implied_name not in to_add:
                    implied_sig = sig_lookup.get(implied_name)
                    if implied_sig:
                        implied_evidence = EvidenceTuple(
                            source_url=source_url,
                            supporting_text=f"Inferred presence from observed {sig.name} ({sig.category.value})",
                            extraction_method=ExtractionMethod.DETERMINISTIC_HEURISTIC,
                            heuristic_score=0.80,
                            is_directly_observed=False,
                            extracted_at=datetime.now(timezone.utc),
                        )
                        to_add[implied_name] = (implied_sig, [implied_evidence], None)

        detected_map.update(to_add)

    @classmethod
    def _calculate_confidence(cls, evidence_list: List[EvidenceTuple]) -> float:
        """
        Calculates deterministic heuristic confidence score on [0.0, 1.0].
        Base score is the maximum confidence among all valid evidence signals.
        If multiple distinct DIRECT extraction methods corroborate the finding, a modest boost (+0.05)
        is awarded up to 1.0.
        Derived/inferred evidence (is_directly_observed=False or DETERMINISTIC_HEURISTIC) cannot count
        as independent corroboration for boosting confidence.
        Repetition of the identical method does NOT inflate confidence.
        """
        if not evidence_list:
            return 0.0

        max_conf = max(ev.heuristic_score for ev in evidence_list)
        # Only direct observed methods count toward multi-method corroboration
        direct_methods = {
            ev.extraction_method
            for ev in evidence_list
            if ev.is_directly_observed and ev.extraction_method != ExtractionMethod.DETERMINISTIC_HEURISTIC
        }

        # Corroboration boost strictly requires >= 2 distinct direct extraction methods
        if len(direct_methods) >= 2:
            return min(1.0, round(max_conf + 0.05, 2))

        return round(max_conf, 2)

    @classmethod
    def _resolve_versions(cls, versions_map: Dict[str, List[Tuple[float, int]]]) -> Optional[str]:
        """
        Conservatively resolves conflicting versions across pages.
        Returns the single most reliable version based on evidence confidence and crawl depth.
        If conflicting versions have equal evidence priority, the finding is inconclusive;
        returns None to avoid falsely claiming an unverified version while preserving all evidence.
        If no versions were detected, returns None.
        """
        if not versions_map:
            return None

        if len(versions_map) == 1:
            return next(iter(versions_map.keys()))

        def version_priority(v_str: str) -> Tuple[float, int, int]:
            occurrences = versions_map[v_str]
            max_c = max(c for c, _ in occurrences)
            min_depth = min(d for _, d in occurrences)
            count = len(occurrences)
            return (round(max_c, 2), -min_depth, count)

        # Sort candidate versions in descending order of priority
        sorted_candidates = sorted(versions_map.keys(), key=version_priority, reverse=True)
        top_version = sorted_candidates[0]
        second_version = sorted_candidates[1]

        top_priority = version_priority(top_version)
        second_priority = version_priority(second_version)

        # Inconclusive conflict: if top two versions have identical confidence, depth, and occurrences
        if top_priority == second_priority:
            logger.info(
                "Conflicting versions %s and %s have equal evidence strength %s; reporting version as None.",
                top_version, second_version, top_priority
            )
            return None

        return top_version
