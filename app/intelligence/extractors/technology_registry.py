"""
app/intelligence/extractors/technology_registry.py
Deterministic technology fingerprint registry for Milestone 4.2.
Separates detection signatures and rules from the extraction engine.
Provides unambiguous category classification and strict false-positive guards.
"""

from dataclasses import dataclass, field
import re
from typing import List, Optional, Pattern

from app.intelligence.models import ExtractionMethod, TechnologyCategory


@dataclass(frozen=True)
class DetectionRule:
    """A deterministic detection rule matching a specific signal type."""
    signal_type: str  # "header", "meta", "script", "dom"
    target_key: Optional[str]  # e.g., "server", "generator", None for script/dom
    pattern: Pattern[str]  # Compiled regex pattern to match
    version_group: Optional[int] = None  # Regex capture group index for version
    confidence: float = 0.90  # Heuristic evidence weight on [0.0, 1.0]
    extraction_method: ExtractionMethod = ExtractionMethod.DETERMINISTIC_HEURISTIC
    is_directly_observed: bool = True
    description: str = ""


@dataclass(frozen=True)
class TechnologySignature:
    """Complete signature definition for a web technology."""
    name: str
    category: TechnologyCategory
    rules: List[DetectionRule] = field(default_factory=list)
    implied_technologies: List[str] = field(default_factory=list)
    # Explicit exclusions or guards
    disallowed_categories: List[TechnologyCategory] = field(default_factory=list)


def _rule(
    signal_type: str,
    pattern: str,
    target_key: Optional[str] = None,
    version_group: Optional[int] = None,
    confidence: float = 0.90,
    method: ExtractionMethod = ExtractionMethod.DETERMINISTIC_HEURISTIC,
    is_directly_observed: bool = True,
    description: str = "",
) -> DetectionRule:
    return DetectionRule(
        signal_type=signal_type,
        target_key=target_key.lower() if target_key else None,
        pattern=re.compile(pattern, re.IGNORECASE),
        version_group=version_group,
        confidence=confidence,
        extraction_method=method,
        is_directly_observed=is_directly_observed,
        description=description,
    )


# ============================================================================
# DETERMINISTIC TECHNOLOGY FINGERPRINT REGISTRY
# ============================================================================

TECHNOLOGY_REGISTRY: List[TechnologySignature] = [
    # ------------------------------------------------------------------------
    # CMS
    # ------------------------------------------------------------------------
    TechnologySignature(
        name="WordPress",
        category=TechnologyCategory.CMS,
        rules=[
            _rule(
                "meta",
                r"^WordPress(?:\s+([0-9.]+))?",
                target_key="generator",
                version_group=1,
                confidence=0.95,
                method=ExtractionMethod.META_TAG,
                is_directly_observed=True,
                description="Meta generator WordPress declaration",
            ),
            _rule(
                "header",
                r"WordPress",
                target_key="x-powered-by",
                confidence=0.90,
                method=ExtractionMethod.HTTP_HEADER,
                is_directly_observed=True,
                description="X-Powered-By WordPress header",
            ),
            _rule(
                "script",
                r"/wp-content/|/wp-includes/",
                confidence=0.85,
                method=ExtractionMethod.SCRIPT_SIGNATURE,
                is_directly_observed=True,
                description="WordPress script assets path (/wp-content/ or /wp-includes/)",
            ),
            _rule(
                "dom",
                r"^(?:wp-content|wp-includes|wp-id|wp-class)",
                confidence=0.75,
                method=ExtractionMethod.DOM_MARKER,
                is_directly_observed=True,
                description="WordPress DOM class or id marker",
            ),
        ],
    ),
    TechnologySignature(
        name="Drupal",
        category=TechnologyCategory.CMS,
        rules=[
            _rule(
                "meta",
                r"^Drupal(?:\s+([0-9.]+))?",
                target_key="generator",
                version_group=1,
                confidence=0.95,
                method=ExtractionMethod.META_TAG,
                is_directly_observed=True,
                description="Meta generator Drupal declaration",
            ),
            _rule(
                "header",
                r"^Drupal(?:\s+([0-9.]+))?",
                target_key="x-generator",
                version_group=1,
                confidence=0.95,
                method=ExtractionMethod.HTTP_HEADER,
                is_directly_observed=True,
                description="X-Generator Drupal header",
            ),
            _rule(
                "header",
                r".+",
                target_key="x-drupal-cache",
                confidence=0.90,
                method=ExtractionMethod.HTTP_HEADER,
                is_directly_observed=True,
                description="X-Drupal-Cache response header",
            ),
            _rule(
                "script",
                r"/core/misc/drupal\.js",
                confidence=0.90,
                method=ExtractionMethod.SCRIPT_SIGNATURE,
                is_directly_observed=True,
                description="Drupal core script asset",
            ),
            _rule(
                "dom",
                r"^data-drupal-",
                confidence=0.85,
                method=ExtractionMethod.DOM_MARKER,
                is_directly_observed=True,
                description="Drupal DOM data attribute marker",
            ),
        ],
    ),
    TechnologySignature(
        name="Joomla",
        category=TechnologyCategory.CMS,
        rules=[
            _rule(
                "meta",
                r"^Joomla!?\s*(?:-\s*Open\s+Source\s+Content\s+Management)?(?:\s+([0-9.]+))?",
                target_key="generator",
                version_group=1,
                confidence=0.95,
                method=ExtractionMethod.META_TAG,
                is_directly_observed=True,
                description="Meta generator Joomla declaration",
            ),
            _rule(
                "script",
                r"/media/(?:jui|system)/js/",
                confidence=0.85,
                method=ExtractionMethod.SCRIPT_SIGNATURE,
                is_directly_observed=True,
                description="Joomla core media script path",
            ),
        ],
    ),
    TechnologySignature(
        name="Webflow",
        category=TechnologyCategory.CMS,
        rules=[
            _rule(
                "meta",
                r"^Webflow",
                target_key="generator",
                confidence=0.95,
                method=ExtractionMethod.META_TAG,
                is_directly_observed=True,
                description="Meta generator Webflow declaration",
            ),
            _rule(
                "dom",
                r"^(?:data-wf-page|data-wf-site)",
                confidence=0.90,
                method=ExtractionMethod.DOM_MARKER,
                is_directly_observed=True,
                description="Webflow designer page or site ID attribute marker",
            ),
            _rule(
                "dom",
                r"^(?:w-nav|w-slider|w-dropdown)",
                confidence=0.70,
                method=ExtractionMethod.DOM_MARKER,
                is_directly_observed=True,
                description="Webflow utility class marker",
            ),
            _rule(
                "script",
                r"website-files\.com|d3e54v103j8qbb\.cloudfront\.net",
                confidence=0.90,
                method=ExtractionMethod.SCRIPT_SIGNATURE,
                is_directly_observed=True,
                description="Webflow CDN asset script URL",
            ),
        ],
    ),

    # ------------------------------------------------------------------------
    # E-commerce
    # ------------------------------------------------------------------------
    TechnologySignature(
        name="Shopify",
        category=TechnologyCategory.ECOMMERCE,
        rules=[
            _rule(
                "script",
                r"cdn\.shopify\.com|shopify-buy|shopify\.js",
                confidence=0.95,
                method=ExtractionMethod.SCRIPT_SIGNATURE,
                is_directly_observed=True,
                description="Shopify CDN script asset",
            ),
            _rule(
                "dom",
                r"^(?:data-shopify|shopify-section)",
                confidence=0.85,
                method=ExtractionMethod.DOM_MARKER,
                is_directly_observed=True,
                description="Shopify DOM attribute or section id",
            ),
            _rule(
                "meta",
                r".+",
                target_key="shopify-digital-wallet",
                confidence=0.90,
                method=ExtractionMethod.META_TAG,
                is_directly_observed=True,
                description="Shopify digital wallet meta tag",
            ),
        ],
    ),
    TechnologySignature(
        name="WooCommerce",
        category=TechnologyCategory.ECOMMERCE,
        implied_technologies=["WordPress"],
        rules=[
            _rule(
                "meta",
                r"^WooCommerce(?:\s+([0-9.]+))?",
                target_key="generator",
                version_group=1,
                confidence=0.95,
                method=ExtractionMethod.META_TAG,
                is_directly_observed=True,
                description="Meta generator WooCommerce declaration",
            ),
            _rule(
                "script",
                r"/plugins/woocommerce/",
                confidence=0.90,
                method=ExtractionMethod.SCRIPT_SIGNATURE,
                is_directly_observed=True,
                description="WooCommerce plugin script path",
            ),
            _rule(
                "dom",
                r"^woocommerce",
                confidence=0.75,
                method=ExtractionMethod.DOM_MARKER,
                is_directly_observed=True,
                description="WooCommerce DOM class marker",
            ),
        ],
    ),
    TechnologySignature(
        name="Magento",
        category=TechnologyCategory.ECOMMERCE,
        rules=[
            _rule(
                "script",
                r"/static/frontend/Magento/|/mage/cookies\.js",
                confidence=0.90,
                method=ExtractionMethod.SCRIPT_SIGNATURE,
                is_directly_observed=True,
                description="Magento frontend asset or cookie script",
            ),
            _rule(
                "header",
                r".+",
                target_key="x-magento-tags",
                confidence=0.95,
                method=ExtractionMethod.HTTP_HEADER,
                is_directly_observed=True,
                description="X-Magento-Tags HTTP response header",
            ),
            _rule(
                "dom",
                r"^text/x-magento-init",
                confidence=0.90,
                method=ExtractionMethod.DOM_MARKER,
                is_directly_observed=True,
                description="Magento initialization script tag type",
            ),
        ],
    ),

    # ------------------------------------------------------------------------
    # Frontend Frameworks
    # ------------------------------------------------------------------------
    TechnologySignature(
        name="React",
        category=TechnologyCategory.FRONTEND_FRAMEWORK,
        rules=[
            _rule(
                "dom",
                r"^data-reactroot",
                confidence=0.85,
                method=ExtractionMethod.DOM_MARKER,
                is_directly_observed=True,
                description="React SSR root attribute marker (data-reactroot)",
            ),
            _rule(
                "script",
                r"react(?:\.production\.min)?\.js|react-dom",
                confidence=0.85,
                method=ExtractionMethod.SCRIPT_SIGNATURE,
                is_directly_observed=True,
                description="React or ReactDOM script source",
            ),
            _rule(
                "script",
                r"/react@([0-9.]+)/",
                version_group=1,
                confidence=0.90,
                method=ExtractionMethod.SCRIPT_SIGNATURE,
                is_directly_observed=True,
                description="Versioned React CDN bundle script source",
            ),
        ],
    ),
    TechnologySignature(
        name="Next.js",
        category=TechnologyCategory.FRONTEND_FRAMEWORK,
        implied_technologies=["React"],
        rules=[
            _rule(
                "header",
                r"Next\.?js",
                target_key="x-powered-by",
                confidence=0.95,
                method=ExtractionMethod.HTTP_HEADER,
                is_directly_observed=True,
                description="X-Powered-By Next.js header",
            ),
            _rule(
                "dom",
                r"^__NEXT_DATA__",
                confidence=0.90,
                method=ExtractionMethod.DOM_MARKER,
                is_directly_observed=True,
                description="Next.js hydration data script id (__NEXT_DATA__)",
            ),
            _rule(
                "dom",
                r"^__next$",
                confidence=0.85,
                method=ExtractionMethod.DOM_MARKER,
                is_directly_observed=True,
                description="Next.js root container id (__next)",
            ),
            _rule(
                "script",
                r"/_next/static/",
                confidence=0.90,
                method=ExtractionMethod.SCRIPT_SIGNATURE,
                is_directly_observed=True,
                description="Next.js static bundle script path (/_next/static/)",
            ),
        ],
    ),
    TechnologySignature(
        name="Vue.js",
        category=TechnologyCategory.FRONTEND_FRAMEWORK,
        rules=[
            _rule(
                "dom",
                r"^data-v-",
                confidence=0.80,
                method=ExtractionMethod.DOM_MARKER,
                is_directly_observed=True,
                description="Vue scoped CSS attribute marker (data-v-*)",
            ),
            _rule(
                "script",
                r"vue(?:\.runtime|\.global)?(?:\.min)?\.js",
                confidence=0.90,
                method=ExtractionMethod.SCRIPT_SIGNATURE,
                is_directly_observed=True,
                description="Vue.js library script URL",
            ),
            _rule(
                "script",
                r"/vue@([0-9.]+)/",
                version_group=1,
                confidence=0.90,
                method=ExtractionMethod.SCRIPT_SIGNATURE,
                is_directly_observed=True,
                description="Versioned Vue CDN script URL",
            ),
        ],
    ),
    TechnologySignature(
        name="Angular",
        category=TechnologyCategory.FRONTEND_FRAMEWORK,
        rules=[
            _rule(
                "dom",
                r"^ng-version(?:=([0-9.]+))?",
                version_group=1,
                confidence=0.95,
                method=ExtractionMethod.DOM_MARKER,
                is_directly_observed=True,
                description="Angular ng-version attribute marker",
            ),
            _rule(
                "dom",
                r"^(?:ng-app|ng-controller)",
                confidence=0.90,
                method=ExtractionMethod.DOM_MARKER,
                is_directly_observed=True,
                description="AngularJS ng-app or ng-controller attribute",
            ),
            _rule(
                "script",
                r"angular(?:\.min)?\.js|@angular",
                confidence=0.90,
                method=ExtractionMethod.SCRIPT_SIGNATURE,
                is_directly_observed=True,
                description="Angular framework script URL",
            ),
        ],
    ),

    # ------------------------------------------------------------------------
    # Analytics & Tag Management
    # Strict separation: GTM is TAG_MANAGER; GA is ANALYTICS
    # ------------------------------------------------------------------------
    TechnologySignature(
        name="Google Analytics",
        category=TechnologyCategory.ANALYTICS,
        rules=[
            _rule(
                "script",
                r"google-analytics\.com/(?:analytics|ga)\.js",
                confidence=0.95,
                method=ExtractionMethod.SCRIPT_SIGNATURE,
                is_directly_observed=True,
                description="Universal Analytics (analytics.js) or legacy GA (ga.js)",
            ),
            _rule(
                "script",
                r"googletagmanager\.com/gtag/js\?id=UA-",
                confidence=0.95,
                method=ExtractionMethod.SCRIPT_SIGNATURE,
                is_directly_observed=True,
                description="Universal Analytics gtag.js tracking script (UA-*)",
            ),
        ],
    ),
    TechnologySignature(
        name="Google Tag Manager",
        category=TechnologyCategory.TAG_MANAGER,
        rules=[
            _rule(
                "script",
                r"googletagmanager\.com/gtm\.js",
                confidence=0.95,
                method=ExtractionMethod.SCRIPT_SIGNATURE,
                is_directly_observed=True,
                description="Google Tag Manager container script (gtm.js)",
            ),
            _rule(
                "dom",
                r"googletagmanager\.com/ns\.html|gtm",
                confidence=0.90,
                method=ExtractionMethod.DOM_MARKER,
                is_directly_observed=True,
                description="Google Tag Manager noscript or container marker",
            ),
        ],
    ),
    TechnologySignature(
        name="Matomo",
        category=TechnologyCategory.ANALYTICS,
        rules=[
            _rule(
                "script",
                r"matomo\.js|piwik\.js",
                confidence=0.95,
                method=ExtractionMethod.SCRIPT_SIGNATURE,
                is_directly_observed=True,
                description="Matomo / Piwik analytics tracking script",
            ),
            _rule(
                "meta",
                r"^Matomo",
                target_key="generator",
                confidence=0.95,
                method=ExtractionMethod.META_TAG,
                is_directly_observed=True,
                description="Meta generator Matomo declaration",
            ),
        ],
    ),

    # ------------------------------------------------------------------------
    # Marketing Automation
    # ------------------------------------------------------------------------
    TechnologySignature(
        name="HubSpot",
        category=TechnologyCategory.MARKETING_AUTOMATION,
        rules=[
            _rule(
                "script",
                r"js\.hs-scripts\.com|js\.hsforms\.net|js\.hs-analytics\.net",
                confidence=0.95,
                method=ExtractionMethod.SCRIPT_SIGNATURE,
                is_directly_observed=True,
                description="HubSpot tracking, forms, or analytics script",
            ),
            _rule(
                "dom",
                r"^hs-script-loader",
                confidence=0.90,
                method=ExtractionMethod.DOM_MARKER,
                is_directly_observed=True,
                description="HubSpot script loader DOM marker",
            ),
        ],
    ),

    # ------------------------------------------------------------------------
    # Web Servers & Infrastructure
    # Server headers determine software, NOT hosting provider
    # ------------------------------------------------------------------------
    TechnologySignature(
        name="Nginx",
        category=TechnologyCategory.WEB_SERVER,
        disallowed_categories=[TechnologyCategory.HOSTING],
        rules=[
            _rule(
                "header",
                r"^nginx(?:/([0-9.]+))?",
                target_key="server",
                version_group=1,
                confidence=0.95,
                method=ExtractionMethod.HTTP_HEADER,
                is_directly_observed=True,
                description="Server header Nginx declaration",
            ),
        ],
    ),
    TechnologySignature(
        name="Apache",
        category=TechnologyCategory.WEB_SERVER,
        disallowed_categories=[TechnologyCategory.HOSTING],
        rules=[
            _rule(
                "header",
                r"^Apache(?:/([0-9.]+))?",
                target_key="server",
                version_group=1,
                confidence=0.95,
                method=ExtractionMethod.HTTP_HEADER,
                is_directly_observed=True,
                description="Server header Apache HTTP Server declaration",
            ),
        ],
    ),
    TechnologySignature(
        name="Cloudflare",
        category=TechnologyCategory.CDN,
        disallowed_categories=[TechnologyCategory.HOSTING],
        rules=[
            _rule(
                "header",
                r"^cloudflare",
                target_key="server",
                confidence=0.95,
                method=ExtractionMethod.HTTP_HEADER,
                is_directly_observed=True,
                description="Server header Cloudflare edge proxy",
            ),
            _rule(
                "header",
                r".+",
                target_key="cf-ray",
                confidence=0.95,
                method=ExtractionMethod.HTTP_HEADER,
                is_directly_observed=True,
                description="CF-Ray Cloudflare edge routing header",
            ),
            _rule(
                "header",
                r".+",
                target_key="cf-cache-status",
                confidence=0.90,
                method=ExtractionMethod.HTTP_HEADER,
                is_directly_observed=True,
                description="CF-Cache-Status edge cache header",
            ),
            _rule(
                "script",
                r"static\.cloudflareinsights\.com/beacon\.min\.js",
                confidence=0.90,
                method=ExtractionMethod.SCRIPT_SIGNATURE,
                is_directly_observed=True,
                description="Cloudflare Insights beacon script",
            ),
        ],
    ),

    # ------------------------------------------------------------------------
    # ADDITIONAL FRONTEND FRAMEWORKS (Nuxt)
    # ------------------------------------------------------------------------
    TechnologySignature(
        name="Nuxt",
        category=TechnologyCategory.FRONTEND_FRAMEWORK,
        implied_technologies=["Vue.js"],
        rules=[
            _rule(
                "script",
                r"/_nuxt/",
                confidence=0.90,
                method=ExtractionMethod.SCRIPT_SIGNATURE,
                is_directly_observed=True,
                description="Nuxt asset bundle path (/_nuxt/)",
            ),
            _rule(
                "stylesheet",
                r"/_nuxt/",
                confidence=0.85,
                method=ExtractionMethod.STYLESHEET_SIGNATURE,
                is_directly_observed=True,
                description="Nuxt stylesheet asset path (/_nuxt/)",
            ),
            _rule(
                "dom",
                r"^(?:__nuxt|data-nuxt|data-n-head|data-server-rendered)",
                confidence=0.85,
                method=ExtractionMethod.DOM_MARKER,
                is_directly_observed=True,
                description="Nuxt root/SSR DOM marker",
            ),
            _rule(
                "inline_script",
                r"window\.__NUXT__",
                confidence=0.90,
                method=ExtractionMethod.INLINE_SCRIPT,
                is_directly_observed=True,
                description="Nuxt hydration state (window.__NUXT__)",
            ),
        ],
    ),

    # ------------------------------------------------------------------------
    # BACKEND TECHNOLOGIES (Strictly header/runtime signatures — never body text)
    # ------------------------------------------------------------------------
    TechnologySignature(
        name="PHP",
        category=TechnologyCategory.BACKEND_TECHNOLOGY,
        rules=[
            _rule(
                "header",
                r"\bPHP(?:/([0-9.]+))?",
                target_key="x-powered-by",
                version_group=1,
                confidence=0.95,
                method=ExtractionMethod.HTTP_HEADER,
                is_directly_observed=True,
                description="X-Powered-By PHP header",
            ),
            _rule(
                "header",
                r"\bPHP(?:/([0-9.]+))?",
                target_key="server",
                version_group=1,
                confidence=0.90,
                method=ExtractionMethod.HTTP_HEADER,
                is_directly_observed=True,
                description="Server header PHP runtime",
            ),
        ],
    ),
    TechnologySignature(
        name="Node.js",
        category=TechnologyCategory.BACKEND_TECHNOLOGY,
        rules=[
            _rule(
                "header",
                r"\bExpress\b",
                target_key="x-powered-by",
                confidence=0.90,
                method=ExtractionMethod.HTTP_HEADER,
                is_directly_observed=True,
                description="X-Powered-By Express (Node.js) header",
            ),
            _rule(
                "header",
                r"\bnode\.?js\b",
                target_key="x-powered-by",
                confidence=0.90,
                method=ExtractionMethod.HTTP_HEADER,
                is_directly_observed=True,
                description="X-Powered-By Node.js header",
            ),
        ],
    ),
    TechnologySignature(
        name="Python",
        category=TechnologyCategory.BACKEND_TECHNOLOGY,
        rules=[
            _rule(
                "header",
                r"\b(?:Werkzeug|Gunicorn|uvicorn|Waitress|mod_wsgi|Python)(?:/([0-9.]+))?",
                target_key="server",
                version_group=1,
                confidence=0.90,
                method=ExtractionMethod.HTTP_HEADER,
                is_directly_observed=True,
                description="Server header Python WSGI/ASGI runtime",
            ),
            _rule(
                "header",
                r"\b(?:Django|Flask|FastAPI|Python)\b",
                target_key="x-powered-by",
                confidence=0.90,
                method=ExtractionMethod.HTTP_HEADER,
                is_directly_observed=True,
                description="X-Powered-By Python framework header",
            ),
        ],
    ),

    # ------------------------------------------------------------------------
    # ANALYTICS & MARKETING TRACKING (GA4, Meta Pixel, LinkedIn Insight Tag)
    # ------------------------------------------------------------------------
    TechnologySignature(
        name="Google Analytics 4",
        category=TechnologyCategory.ANALYTICS,
        rules=[
            _rule(
                "script",
                r"googletagmanager\.com/gtag/js\?id=G-[A-Z0-9]+",
                confidence=0.95,
                method=ExtractionMethod.SCRIPT_SIGNATURE,
                is_directly_observed=True,
                description="Google Analytics 4 gtag.js measurement ID (G-*)",
            ),
            _rule(
                "inline_script",
                r"gtag\(\s*['\"]config['\"]\s*,\s*['\"]G-[A-Z0-9]+['\"]",
                confidence=0.90,
                method=ExtractionMethod.INLINE_SCRIPT,
                is_directly_observed=True,
                description="Google Analytics 4 inline gtag config (G-*)",
            ),
        ],
    ),
    TechnologySignature(
        name="Meta Pixel",
        category=TechnologyCategory.MARKETING_AUTOMATION,
        rules=[
            _rule(
                "script",
                r"connect\.facebook\.net/.*/fbevents\.js",
                confidence=0.95,
                method=ExtractionMethod.SCRIPT_SIGNATURE,
                is_directly_observed=True,
                description="Meta Pixel fbevents.js loader script",
            ),
            _rule(
                "inline_script",
                r"fbq\(\s*['\"]init['\"]\s*,",
                confidence=0.90,
                method=ExtractionMethod.INLINE_SCRIPT,
                is_directly_observed=True,
                description="Meta Pixel inline fbq('init', ...) call",
            ),
        ],
    ),
    TechnologySignature(
        name="LinkedIn Insight Tag",
        category=TechnologyCategory.MARKETING_AUTOMATION,
        rules=[
            _rule(
                "script",
                r"snap\.licdn\.com/li\.lms-analytics/insight\.min\.js",
                confidence=0.95,
                method=ExtractionMethod.SCRIPT_SIGNATURE,
                is_directly_observed=True,
                description="LinkedIn Insight Tag insight.min.js script",
            ),
            _rule(
                "inline_script",
                r"_linkedin_partner_id\s*=",
                confidence=0.90,
                method=ExtractionMethod.INLINE_SCRIPT,
                is_directly_observed=True,
                description="LinkedIn Insight Tag inline _linkedin_partner_id configuration",
            ),
        ],
    ),

    # ------------------------------------------------------------------------
    # CLOUD & INFRASTRUCTURE (AWS, Microsoft Azure)
    # ------------------------------------------------------------------------
    TechnologySignature(
        name="AWS",
        category=TechnologyCategory.CLOUD_INFRASTRUCTURE,
        rules=[
            _rule(
                "header",
                r".+",
                target_key="x-amz-cf-id",
                confidence=0.95,
                method=ExtractionMethod.HTTP_HEADER,
                is_directly_observed=True,
                description="AWS CloudFront distribution header (x-amz-cf-id)",
            ),
            _rule(
                "header",
                r".+",
                target_key="x-amz-request-id",
                confidence=0.90,
                method=ExtractionMethod.HTTP_HEADER,
                is_directly_observed=True,
                description="AWS request tracing header (x-amz-request-id)",
            ),
            _rule(
                "header",
                r"CloudFront",
                target_key="via",
                confidence=0.90,
                method=ExtractionMethod.HTTP_HEADER,
                is_directly_observed=True,
                description="AWS CloudFront Via proxy header",
            ),
            _rule(
                "header",
                r"^(?:AmazonS3|awselb)",
                target_key="server",
                confidence=0.90,
                method=ExtractionMethod.HTTP_HEADER,
                is_directly_observed=True,
                description="AWS S3 / ELB Server header",
            ),
            _rule(
                "script",
                r"\.cloudfront\.net/|\.s3(?:[.-][a-z0-9-]+)?\.amazonaws\.com/",
                confidence=0.85,
                method=ExtractionMethod.SCRIPT_SIGNATURE,
                is_directly_observed=True,
                description="AWS CloudFront/S3 script asset URL",
            ),
            _rule(
                "stylesheet",
                r"\.cloudfront\.net/|\.s3(?:[.-][a-z0-9-]+)?\.amazonaws\.com/",
                confidence=0.80,
                method=ExtractionMethod.STYLESHEET_SIGNATURE,
                is_directly_observed=True,
                description="AWS CloudFront/S3 stylesheet asset URL",
            ),
        ],
    ),
    TechnologySignature(
        name="Microsoft Azure",
        category=TechnologyCategory.CLOUD_INFRASTRUCTURE,
        rules=[
            _rule(
                "header",
                r".+",
                target_key="x-azure-ref",
                confidence=0.95,
                method=ExtractionMethod.HTTP_HEADER,
                is_directly_observed=True,
                description="Microsoft Azure Front Door header (x-azure-ref)",
            ),
            _rule(
                "header",
                r".+",
                target_key="x-azure-fdid",
                confidence=0.95,
                method=ExtractionMethod.HTTP_HEADER,
                is_directly_observed=True,
                description="Microsoft Azure Front Door ID header (x-azure-fdid)",
            ),
            _rule(
                "header",
                r"Microsoft-Azure|Azure",
                target_key="server",
                confidence=0.90,
                method=ExtractionMethod.HTTP_HEADER,
                is_directly_observed=True,
                description="Microsoft Azure Server header",
            ),
            _rule(
                "script",
                r"\.azureedge\.net/|\.blob\.core\.windows\.net/",
                confidence=0.85,
                method=ExtractionMethod.SCRIPT_SIGNATURE,
                is_directly_observed=True,
                description="Microsoft Azure CDN/Blob script asset URL",
            ),
            _rule(
                "stylesheet",
                r"\.azureedge\.net/|\.blob\.core\.windows\.net/",
                confidence=0.80,
                method=ExtractionMethod.STYLESHEET_SIGNATURE,
                is_directly_observed=True,
                description="Microsoft Azure CDN/Blob stylesheet asset URL",
            ),
        ],
    ),
    TechnologySignature(
        name="Svelte",
        category=TechnologyCategory.FRONTEND_FRAMEWORK,
        rules=[
            _rule("script", r"svelte|/_app/immutable/", confidence=0.90, method=ExtractionMethod.SCRIPT_SIGNATURE, description="Svelte / SvelteKit bundle path"),
            _rule("dom", r"svelte-[a-z0-9]{5,}", confidence=0.85, method=ExtractionMethod.DOM_MARKER, description="Svelte scoped CSS class marker"),
        ],
    ),
    TechnologySignature(
        name="Bootstrap",
        category=TechnologyCategory.FRONTEND_FRAMEWORK,
        rules=[
            _rule("stylesheet", r"bootstrap(?:\.min)?\.css|cdn\.jsdelivr\.net/npm/bootstrap|stackpath\.bootstrapcdn\.com/bootstrap", confidence=0.92, method=ExtractionMethod.STYLESHEET_SIGNATURE, description="Bootstrap CSS asset"),
            _rule("script", r"bootstrap(?:\.bundle)?(?:\.min)?\.js", confidence=0.90, method=ExtractionMethod.SCRIPT_SIGNATURE, description="Bootstrap JS bundle"),
        ],
    ),
    TechnologySignature(
        name="Tailwind CSS",
        category=TechnologyCategory.FRONTEND_FRAMEWORK,
        rules=[
            _rule("script", r"cdn\.tailwindcss\.com", confidence=0.95, method=ExtractionMethod.SCRIPT_SIGNATURE, description="Tailwind CSS Play CDN"),
            _rule("stylesheet", r"tailwind(?:\.min)?\.css", confidence=0.92, method=ExtractionMethod.STYLESHEET_SIGNATURE, description="Tailwind CSS stylesheet"),
        ],
    ),
    TechnologySignature(
        name="jQuery",
        category=TechnologyCategory.JAVASCRIPT_LIBRARY,
        rules=[
            _rule("script", r"jquery(?:-[0-9]+\.[0-9]+(?:\.[0-9]+)?)?(?:\.min)?\.js|code\.jquery\.com/jquery", confidence=0.95, method=ExtractionMethod.SCRIPT_SIGNATURE, description="jQuery library script"),
        ],
    ),
    TechnologySignature(
        name="Express",
        category=TechnologyCategory.BACKEND_TECHNOLOGY,
        implied_technologies=["Node.js"],
        rules=[
            _rule("header", r"^Express$", target_key="x-powered-by", confidence=0.95, method=ExtractionMethod.HTTP_HEADER, description="Express X-Powered-By header"),
        ],
    ),
    TechnologySignature(
        name="Django",
        category=TechnologyCategory.BACKEND_TECHNOLOGY,
        implied_technologies=["Python"],
        rules=[
            _rule("dom", r"csrfmiddlewaretoken", confidence=0.90, method=ExtractionMethod.DOM_MARKER, description="Django CSRF middleware form token"),
            _rule("header", r"csrftoken=", target_key="set-cookie", confidence=0.85, method=ExtractionMethod.HTTP_HEADER, description="Django csrftoken cookie header"),
        ],
    ),
    TechnologySignature(
        name="Flask",
        category=TechnologyCategory.BACKEND_TECHNOLOGY,
        implied_technologies=["Python"],
        rules=[
            _rule("header", r"Werkzeug(?:/([0-9]+\.[0-9]+(?:\.[0-9]+)?))?", target_key="server", version_group=1, confidence=0.92, method=ExtractionMethod.HTTP_HEADER, description="Werkzeug/Flask Server header"),
        ],
    ),
    TechnologySignature(
        name="FastAPI",
        category=TechnologyCategory.BACKEND_TECHNOLOGY,
        implied_technologies=["Python"],
        rules=[
            _rule("header", r"uvicorn", target_key="server", confidence=0.75, method=ExtractionMethod.HTTP_HEADER, description="Uvicorn ASGI server header"),
            _rule("dom", r"swagger-ui.*openapi\.json|/openapi\.json", confidence=0.85, method=ExtractionMethod.DOM_MARKER, description="FastAPI OpenAPI/Swagger UI marker"),
        ],
    ),
    TechnologySignature(
        name="Laravel",
        category=TechnologyCategory.BACKEND_TECHNOLOGY,
        implied_technologies=["PHP"],
        rules=[
            _rule("header", r"laravel_session=|XSRF-TOKEN=", target_key="set-cookie", confidence=0.92, method=ExtractionMethod.HTTP_HEADER, description="Laravel session cookie"),
            _rule("meta", r"csrf-token", target_key="name", confidence=0.65, method=ExtractionMethod.META_TAG, description="Laravel CSRF meta tag"),
        ],
    ),
    TechnologySignature(
        name="ASP.NET",
        category=TechnologyCategory.BACKEND_TECHNOLOGY,
        rules=[
            _rule("header", r"ASP\.NET", target_key="x-powered-by", confidence=0.96, method=ExtractionMethod.HTTP_HEADER, description="ASP.NET X-Powered-By header"),
            _rule("header", r"Microsoft-IIS", target_key="server", confidence=0.85, method=ExtractionMethod.HTTP_HEADER, description="Microsoft IIS Server header"),
            _rule("dom", r"__VIEWSTATE|__EVENTVALIDATION", confidence=0.92, method=ExtractionMethod.DOM_MARKER, description="ASP.NET WebForms hidden state fields"),
        ],
    ),
    TechnologySignature(
        name="Spring Boot",
        category=TechnologyCategory.BACKEND_TECHNOLOGY,
        rules=[
            _rule("header", r".+", target_key="x-application-context", confidence=0.92, method=ExtractionMethod.HTTP_HEADER, description="Spring Boot X-Application-Context header"),
        ],
    ),
    TechnologySignature(
        name="Wix",
        category=TechnologyCategory.CMS,
        rules=[
            _rule("meta", r"Wix\.com Website Builder", target_key="generator", confidence=0.98, method=ExtractionMethod.META_TAG, description="Wix generator meta tag"),
            _rule("script", r"static\.wixstatic\.com/|parastorage\.com/", confidence=0.95, method=ExtractionMethod.SCRIPT_SIGNATURE, description="Wix static asset CDN"),
            _rule("header", r".+", target_key="x-wix-request-id", confidence=0.96, method=ExtractionMethod.HTTP_HEADER, description="Wix request ID header"),
        ],
    ),
    TechnologySignature(
        name="Squarespace",
        category=TechnologyCategory.CMS,
        rules=[
            _rule("script", r"static1\.squarespace\.com/|squarespace\.com/universal/", confidence=0.95, method=ExtractionMethod.SCRIPT_SIGNATURE, description="Squarespace static CDN"),
            _rule("header", r"Squarespace", target_key="server", confidence=0.95, method=ExtractionMethod.HTTP_HEADER, description="Squarespace Server header"),
        ],
    ),
    TechnologySignature(
        name="Google Cloud",
        category=TechnologyCategory.CLOUD_INFRASTRUCTURE,
        rules=[
            _rule("header", r"Google Frontend|gws", target_key="server", confidence=0.92, method=ExtractionMethod.HTTP_HEADER, description="Google Cloud Frontend server header"),
            _rule("script", r"storage\.googleapis\.com/", confidence=0.85, method=ExtractionMethod.SCRIPT_SIGNATURE, description="Google Cloud Storage script asset"),
        ],
    ),
    TechnologySignature(
        name="Vercel",
        category=TechnologyCategory.HOSTING,
        rules=[
            _rule("header", r".+", target_key="x-vercel-id", confidence=0.98, method=ExtractionMethod.HTTP_HEADER, description="Vercel deployment header (x-vercel-id)"),
            _rule("header", r"^Vercel$", target_key="server", confidence=0.98, method=ExtractionMethod.HTTP_HEADER, description="Vercel Server header"),
        ],
    ),
    TechnologySignature(
        name="Netlify",
        category=TechnologyCategory.HOSTING,
        rules=[
            _rule("header", r".+", target_key="x-nf-request-id", confidence=0.98, method=ExtractionMethod.HTTP_HEADER, description="Netlify request ID header"),
            _rule("header", r"^Netlify$", target_key="server", confidence=0.98, method=ExtractionMethod.HTTP_HEADER, description="Netlify Server header"),
        ],
    ),
    TechnologySignature(
        name="Hotjar",
        category=TechnologyCategory.ANALYTICS,
        rules=[
            _rule("script", r"static\.hotjar\.com/c/hotjar-", confidence=0.96, method=ExtractionMethod.SCRIPT_SIGNATURE, description="Hotjar tracking script"),
            _rule("inline_script", r"hjid\s*:|hotjar\.com", confidence=0.90, method=ExtractionMethod.INLINE_SCRIPT, description="Hotjar inline initialization snippet"),
        ],
    ),
]
