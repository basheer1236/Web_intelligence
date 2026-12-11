"""
app/intelligence/extractors/legal_name_normalizer.py
Deterministic legal entity name normalization and identity reconciliation (Anchor C).
Implements Unicode NFKC normalization, case folding, positional prefix/suffix stripping,
and identity reconciliation safeguards preserving the Agent 1 master exhibitor name.
"""

import re
import unicodedata
from typing import List, Optional, Set, Tuple

from app.intelligence.models import (
    CompanyIdentity,
    ExtractedValue,
    IdentityReconciliationState,
)

# ============================================================================
# VERSION 1.0 JURISDICTIONAL LEGAL FORM DICTIONARY
# Suffixes are pre-normalized (lowercase, punctuation replaced by space, collapsed).
# Sorted strictly by token count then character length descending.
# ============================================================================

# Slavic / Cyrillic legal prefixes permitted ONLY at position 0 (start of string)
LEADING_LEGAL_PREFIXES: Tuple[str, ...] = (
    "ооо",      # Общество с ограниченной ответственностью (LLC)
    "зао",      # Закрытое акционерное общество (CJSC)
    "пао",      # Публичное акционерное общество (PJSC)
    "ао",       # Акционерное общество (JSC)
    "ип",       # Индивидуальный предприниматель (Sole Proprietor)
)

# Trailing legal suffixes permitted ONLY at the very end of the string
# Multi-token compound entries must precede single-token entries
TRAILING_LEGAL_SUFFIXES: Tuple[str, ...] = (
    # 4-token and 3-token compounds
    "gmbh co kgaa",
    "gmbh co kg",
    "ag co kg",
    "sp z o o",       # Spółka z o.o. (Poland)
    "sp z o",
    # 2-token compounds
    "gmbh co",
    "pvt ltd",        # Private Limited (Commonwealth/India)
    "pty ltd",        # Proprietary Limited (Australia/South Africa)
    "d o o",          # Društvo s ograničenom odgovornošću (Balkans)
    "s a r l",        # Société à responsabilité limitée (France/Luxembourg)
    "s a s",
    "s r l",
    "l l c",          # L.L.C. (United States)
    "l l p",          # L.L.P. (United States / UK)
    "b v",            # B.V. (Netherlands)
    "n v",            # N.V. (Netherlands/Belgium)
    "co kg",
    "co ltd",
    "limited liability company",
    "public limited company",
    "private limited",
    "proprietary limited",
    # Single-token standard forms
    "aktiengesellschaft",
    "incorporation",
    "incorporated",
    "corporation",
    "kgaa",
    "gmbh",
    "sarl",
    "pllc",
    "corp",
    "bvba",
    "sprl",
    "sppa",
    "llc",
    "llp",
    "ltd",
    "plc",
    "cie",
    "inc",
    "ag",
    "sa",
    "se",             # Societas Europaea
    "ug",             # Unternehmergesellschaft
    "bv",
    "nv",
    "oy",             # Osakeyhtiö (Finland)
    "ab",             # Aktiebolag (Sweden)
    "as",             # Aksjeselskap (Norway/Denmark)
    "co",
    "company",
    "limited",
)


def _pre_normalize_string(text: str) -> str:
    """
    Applies Unicode NFKC normalization, case folding, punctuation replacement,
    and whitespace collapsing.
    Preserves alphanumeric Unicode characters (Cyrillic, Latin with diacritics, CJK).
    """
    if not text or not isinstance(text, str):
        return ""

    # 1. Unicode NFKC normalization and case folding
    normalized = unicodedata.normalize("NFKC", text).casefold()

    # 2. Punctuation and symbols replaced with single whitespace
    # Retain \w (alphanumerics from all Unicode scripts) and spaces
    no_punct = re.sub(r"[^\w\s]", " ", normalized)

    # 3. Collapse multiple whitespace and strip
    return re.sub(r"\s+", " ", no_punct).strip()


def normalize_legal_name(raw_name: str) -> str:
    """
    Deterministically extracts the canonical company stem from a legal entity name.

    Applies:
    1. Unicode NFKC normalization and case folding.
    2. Punctuation conversion to whitespace.
    3. Positional leading Cyrillic prefix stripping (only at token index 0).
    4. Positional trailing legal suffix stripping (only at final token position).
    5. Preserves legitimate middle words (e.g. 'Company', 'Limited', 'Incorporated').

    Returns a clean canonical entity stem for deterministic comparison.
    """
    clean_stem = _pre_normalize_string(raw_name)
    if not clean_stem:
        return ""

    # 1. Check and strip leading Cyrillic prefixes at position 0
    tokens = clean_stem.split()
    if tokens and tokens[0] in LEADING_LEGAL_PREFIXES:
        tokens = tokens[1:]
        clean_stem = " ".join(tokens)

    # 2. Iteratively strip trailing legal suffixes from the end
    # Suffixes are ordered from longest compound to shortest single-token
    modified = True
    while modified and clean_stem:
        modified = False
        for suffix in TRAILING_LEGAL_SUFFIXES:
            suffix_tokens = suffix.split()
            current_tokens = clean_stem.split()
            num_suffix_tokens = len(suffix_tokens)

            # Check if current tokens end with the suffix tokens
            if len(current_tokens) > num_suffix_tokens:
                if current_tokens[-num_suffix_tokens:] == suffix_tokens:
                    clean_stem = " ".join(current_tokens[:-num_suffix_tokens])
                    modified = True
                    break  # Re-evaluate from top (longest) suffix
            elif len(current_tokens) == num_suffix_tokens and current_tokens == suffix_tokens:
                # Do not strip if the entire company name consists ONLY of the suffix token
                # (e.g. preserves a company named simply "Company" or "Limited")
                break

    return clean_stem.strip()


def reconcile_company_identity(
    master_exhibitor_name: str,
    website_declared_name: Optional[ExtractedValue[str]] = None,
    legal_name: Optional[ExtractedValue[str]] = None,
    trading_names: Optional[List[ExtractedValue[str]]] = None,
) -> CompanyIdentity:
    """
    Reconciles website-discovered company names with the immutable Agent 1 Master Exhibitor Name.

    Guarantees:
    - Never overwrites or mutates master_exhibitor_name.
    - Compares canonical stems using normalize_legal_name.
    - In DISAGREEMENT, records conflicting name in unreconciled_display_name with diagnostics.
    - In UNCERTAIN, flags ambiguous short acronyms or subsidiary divergence.
    """
    if not master_exhibitor_name or not master_exhibitor_name.strip():
        raise ValueError("master_exhibitor_name must be non-empty")

    cleaned_master = master_exhibitor_name.strip()
    canonical_master = normalize_legal_name(cleaned_master)
    trading_list = trading_names or []
    diagnostics: List[str] = []

    # If neither declared nor legal name was discovered on website
    if not website_declared_name and not legal_name and not trading_list:
        return CompanyIdentity(
            master_exhibitor_name=cleaned_master,
            reconciliation_state=IdentityReconciliationState.STANDALONE,
            confidence=1.0,
            diagnostics=["STANDALONE: Preserving Agent 1 master exhibitor identity; no website declared name"],
        )

    # Candidates for comparison
    candidates: List[Tuple[str, str]] = []
    if website_declared_name and website_declared_name.value:
        candidates.append(("website_declared_name", website_declared_name.value))
    if legal_name and legal_name.value:
        candidates.append(("legal_name", legal_name.value))
    for idx, tn in enumerate(trading_list):
        if tn and tn.value:
            candidates.append((f"trading_name_{idx}", tn.value))

    # Evaluate matches against master stem
    matched = False
    divergent_name: Optional[str] = None

    for source_field, raw_val in candidates:
        candidate_stem = normalize_legal_name(raw_val)

        # Exact canonical stem equality
        if candidate_stem and candidate_stem == canonical_master:
            matched = True
            break

        # Check trading name / DBA aliases
        for tn in trading_list:
            if tn and tn.value and normalize_legal_name(tn.value) == candidate_stem:
                matched = True
                break
        if matched:
            break

        # Check acronym matching safeguard
        # If candidate is short acronym (<= 4 chars), requires exact equality or verified alias
        if len(candidate_stem) <= 4 and candidate_stem != canonical_master:
            diagnostics.append(
                f"UNCERTAIN_ACRONYM: Short acronym '{candidate_stem}' differs from master stem '{canonical_master}'"
            )

        if not divergent_name:
            divergent_name = raw_val

    if matched:
        return CompanyIdentity(
            master_exhibitor_name=cleaned_master,
            website_declared_name=website_declared_name,
            legal_name=legal_name,
            trading_names=trading_list,
            reconciliation_state=IdentityReconciliationState.MATCH,
            confidence=0.95,
            diagnostics=["MATCH: Website declared/legal identity matches master exhibitor stem"],
        )

    # If divergent candidates exist without a match
    if any("UNCERTAIN" in d for d in diagnostics):
        rec_state = IdentityReconciliationState.UNCERTAIN
    else:
        rec_state = IdentityReconciliationState.DISAGREEMENT

    diag_msg = (
        f"IDENTITY_STEM_MISMATCH: Master '{canonical_master}' != Declared '{normalize_legal_name(divergent_name or '')}'"
    )
    diagnostics.append(diag_msg)

    return CompanyIdentity(
        master_exhibitor_name=cleaned_master,
        website_declared_name=website_declared_name,
        legal_name=legal_name,
        trading_names=trading_list,
        reconciliation_state=rec_state,
        unreconciled_display_name=divergent_name or "Unknown Declared Entity",
        confidence=0.40 if rec_state == IdentityReconciliationState.DISAGREEMENT else 0.60,
        diagnostics=diagnostics,
    )
