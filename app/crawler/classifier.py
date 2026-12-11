"""
app/crawler/classifier.py
Deterministic, multi-signal page classifier without LLMs or probabilistic hallucination.
Accurately categorizes web pages across 13 business intelligence categories using
URL paths, HTML titles, meta descriptions, headings, and anchor text evidence.
"""

import re
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import urlsplit

from app.crawler.models import PageClassification

# Allowed classification categories
CATEGORIES: Tuple[str, ...] = (
    "homepage",
    "about",
    "company",
    "services",
    "products",
    "solutions",
    "contact",
    "team",
    "leadership",
    "board",
    "management",
    "locations",
    "technology",
    "industry",
    "news",
    "blog",
    "resources",
    "other",
)

# Rule dictionary: category -> (url_slug_regex, title_heading_keywords)
CLASSIFICATION_RULES: Dict[str, Dict[str, Any]] = {
    "about": {
        "slugs": (r"\babout\b", r"\babout-us\b", r"\bwho-we-are\b", r"\bour-story\b", r"\bhistory\b", r"\bmission\b"),
        "keywords": ("about us", "who we are", "our story", "our mission", "company overview", "about our company"),
        "weight_path": 0.45,
        "weight_content": 0.55,
    },
    "company": {
        "slugs": (r"\bcompany\b", r"\bcorporate\b", r"\bour-company\b", r"\babout-company\b"),
        "keywords": ("company profile", "corporate overview", "about the company", "our company"),
        "weight_path": 0.40,
        "weight_content": 0.60,
    },
    "services": {
        "slugs": (r"\bservices\b", r"\bour-services\b", r"\bcapabilities\b", r"\bwhat-we-do\b", r"\bconsulting\b"),
        "keywords": ("our services", "what we do", "capabilities", "professional services", "service offerings"),
        "weight_path": 0.45,
        "weight_content": 0.55,
    },
    "products": {
        "slugs": (r"\bproducts\b", r"\bproduct-catalog\b", r"\bcatalog\b", r"\bour-products\b", r"\bequipment\b", r"\bshop\b"),
        "keywords": ("our products", "product catalog", "product line", "equipment", "parts", "products and solutions"),
        "weight_path": 0.45,
        "weight_content": 0.55,
    },
    "solutions": {
        "slugs": (r"\bsolutions\b", r"\bindustry-solutions\b", r"\bapplications\b", r"\buse-cases\b"),
        "keywords": ("solutions", "industry solutions", "integrated solutions", "enterprise solutions", "applications"),
        "weight_path": 0.45,
        "weight_content": 0.55,
    },
    "contact": {
        "slugs": (r"\bcontact\b", r"\bcontact-us\b", r"\bget-in-touch\b", r"\breach-us\b", r"\blocations\b"),
        "keywords": ("contact us", "get in touch", "contact information", "reach us", "contact our team", "headquarters"),
        "weight_path": 0.50,
        "weight_content": 0.50,
    },
    "team": {
        "slugs": (r"\bteam\b", r"\bour-team\b", r"\bpeople\b", r"\bstaff\b", r"\bmeet-the-team\b"),
        "keywords": ("our team", "meet our team", "our people", "meet the team", "management and staff"),
        "weight_path": 0.45,
        "weight_content": 0.55,
    },
    "leadership": {
        "slugs": (r"\bleadership\b", r"\bexecutives\b", r"\bexecutive\b", r"\bfounders\b", r"\bfounder\b", r"\bkey-management\b", r"\bgovernance\b"),
        "keywords": ("leadership team", "executive leadership", "executive officers", "our founders", "corporate governance"),
        "weight_path": 0.45,
        "weight_content": 0.55,
    },
    "board": {
        "slugs": (r"\bboard-of-directors\b", r"\bboard\b", r"\bdirectors\b"),
        "keywords": ("board of directors", "independent directors", "board members", "board governance"),
        "weight_path": 0.45,
        "weight_content": 0.55,
    },
    "management": {
        "slugs": (r"\bmanagement\b", r"\bexecutive-team\b", r"\bsenior-management\b"),
        "keywords": ("management team", "key management", "senior management", "executive management"),
        "weight_path": 0.45,
        "weight_content": 0.55,
    },
    "locations": {
        "slugs": (r"\blocations\b", r"\boffice\b", r"\boffices\b", r"\bbranches\b"),
        "keywords": ("our locations", "branch offices", "regional offices", "global offices"),
        "weight_path": 0.45,
        "weight_content": 0.55,
    },
    "technology": {
        "slugs": (r"\btechnology\b", r"\btechnologies\b", r"\bplatform\b", r"\btech-stack\b"),
        "keywords": ("our technology", "technology platform", "core technology", "innovation"),
        "weight_path": 0.45,
        "weight_content": 0.55,
    },
    "industry": {
        "slugs": (r"\bindustries\b", r"\bindustry\b", r"\bsectors\b"),
        "keywords": ("industries served", "industry sectors", "verticals we serve"),
        "weight_path": 0.45,
        "weight_content": 0.55,
    },
    "news": {
        "slugs": (r"\bnews\b", r"\bpress\b", r"\bpress-releases\b", r"\bmedia\b", r"\bnewsroom\b"),
        "keywords": ("latest news", "press releases", "news and events", "in the news", "media center", "company news"),
        "weight_path": 0.45,
        "weight_content": 0.55,
    },
    "blog": {
        "slugs": (r"\bblog\b", r"\barticles\b", r"\binsights\b", r"\bposts\b"),
        "keywords": ("blog", "latest articles", "company blog", "insights and articles", "recent posts"),
        "weight_path": 0.45,
        "weight_content": 0.55,
    },
    "resources": {
        "slugs": (r"\bresources\b", r"\bwhitepapers\b", r"\bcase-studies\b", r"\bdownloads\b", r"\bknowledge-base\b", r"\bfaq\b"),
        "keywords": ("resources", "case studies", "white papers", "downloads", "documentation", "resource library"),
        "weight_path": 0.45,
        "weight_content": 0.55,
    },
}


class DeterministicPageClassifier:
    """
    Classifies web pages using deterministic rule evaluation across multi-signal evidence.
    Assigns 'other' when evidence does not decisively meet confidence thresholds.
    """

    CONFIDENCE_THRESHOLD = 0.45

    @classmethod
    def is_homepage_url(cls, url: str) -> bool:
        """Determines if a URL represents the homepage."""
        parsed = urlsplit(url)
        path = (parsed.path or "").strip()
        return path in ("", "/", "/index.html", "/index.htm", "/index.php", "/home", "/default.aspx")

    @classmethod
    def classify(
        cls,
        url: str,
        title: Optional[str] = None,
        meta_description: Optional[str] = None,
        headings: Optional[List[str]] = None,
        inbound_anchor_text: Optional[str] = None,
    ) -> PageClassification:
        """
        Classifies page into one of the 13 supported categories based on evidence.
        """
        evidence: Dict[str, Any] = {}

        # 1. Deterministic Homepage Check
        if cls.is_homepage_url(url):
            return PageClassification(
                category="homepage",
                confidence=1.0,
                evidence={"rule": "root_or_index_path", "url": url},
                classification_method="deterministic_rules_v1",
            )

        parsed = urlsplit(url)
        path_str = parsed.path.lower().replace("-", " ").replace("_", " ").replace("/", " ")
        raw_path = parsed.path.lower()

        title_str = (title or "").lower()
        desc_str = (meta_description or "").lower()
        headings_str = " ".join(headings or []).lower()
        anchor_str = (inbound_anchor_text or "").lower()

        content_blob = f"{title_str} {desc_str} {headings_str} {anchor_str}"

        scores: Dict[str, float] = {cat: 0.0 for cat in CATEGORIES if cat not in ("homepage", "other")}
        matched_evidence: Dict[str, Dict[str, List[str]]] = {cat: {"slug": [], "content": []} for cat in scores}

        # 2. Evaluate Categories
        for cat, rule in CLASSIFICATION_RULES.items():
            slug_score = 0.0
            content_score = 0.0

            # Check URL slugs
            for slug_pat in rule["slugs"]:
                if re.search(slug_pat, raw_path, re.IGNORECASE):
                    slug_score = 1.0
                    matched_evidence[cat]["slug"].append(slug_pat.strip(r"\b"))
                    break

            # Check textual keywords (Title, Description, Headings)
            for kw in rule["keywords"]:
                if kw in title_str:
                    content_score += 0.50
                    matched_evidence[cat]["content"].append(f"title:{kw}")
                if kw in headings_str:
                    content_score += 0.35
                    matched_evidence[cat]["content"].append(f"heading:{kw}")
                if kw in desc_str:
                    content_score += 0.25
                    matched_evidence[cat]["content"].append(f"desc:{kw}")
                if kw in anchor_str:
                    content_score += 0.20
                    matched_evidence[cat]["content"].append(f"anchor:{kw}")

            content_score = min(1.0, content_score)

            # Combined weighted score
            total_score = (slug_score * rule["weight_path"]) + (content_score * rule["weight_content"])
            scores[cat] = round(total_score, 2)

        # 3. Find Best Category
        sorted_categories = sorted(scores.items(), key=lambda item: item[1], reverse=True)
        top_cat, top_score = sorted_categories[0]

        # Distinction rule: leadership takes precedence over team if leadership keywords match
        if top_cat == "team" and scores.get("leadership", 0.0) >= 0.40:
            top_cat = "leadership"
            top_score = scores["leadership"]

        if top_score >= cls.CONFIDENCE_THRESHOLD:
            return PageClassification(
                category=top_cat,
                confidence=min(0.98, top_score),
                evidence={
                    "score_type": "heuristic_evidence_score",
                    "matched_slugs": matched_evidence[top_cat]["slug"],
                    "matched_content": matched_evidence[top_cat]["content"],
                    "all_scores": {k: v for k, v in scores.items() if v > 0},
                },
                classification_method="deterministic_rules_v1",
            )

        # Insufficient evidence -> classify as 'other'
        # Heuristic confidence honestly reflects the weak match strength (top_score < CONFIDENCE_THRESHOLD)
        # without misleadingly inverting to an artificially high number.
        return PageClassification(
            category="other",
            confidence=round(top_score, 2),
            evidence={
                "score_type": "heuristic_evidence_score",
                "reason": "no_dominant_signal_above_threshold",
                "top_candidate": top_cat,
                "top_score": top_score,
                "top_candidate_score": top_score,
                "threshold": cls.CONFIDENCE_THRESHOLD,
                "all_scores": {k: v for k, v in scores.items() if v > 0},
            },
            classification_method="deterministic_rules_v1",
        )
