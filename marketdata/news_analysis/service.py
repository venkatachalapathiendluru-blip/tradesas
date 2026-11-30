"""Pure helpers and isolated persistence for shadow-only news analysis.

This module deliberately does not import news_engine, signal engines, option
execution or broker code. The only supported live calculations here are exact
hashing and timestamp-age measurement. Unsupported inferences stay unavailable.
"""

import hashlib
import json
import re
from datetime import datetime
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from django.db import transaction
from django.utils import timezone

from .config import (
    CLUSTER_VERSION,
    CONFIG_VERSION,
    EXTRACTION_SCHEMA_VERSION,
    MAPPING_VERSION,
    OPTION_SUPPORT,
    SCORING_VERSION,
    SUPPORTED_INDICES,
    configuration_template,
)
from .schemas import ExtractionValidationError, validate_extraction


def exact_sha256(value):
    """SHA-256 of exact UTF-8 content; this is not a similarity measure."""
    if value is None or value == "":
        return ""
    return hashlib.sha256(str(value).encode("utf-8")).hexdigest()


def calculate_freshness(published_at, now=None):
    """Bucket measured article age using legacy engine's documented age bands.

    Boundaries come from news_engine._impact_article (3/8/20 hours). This is a
    display classification, not a decay multiplier or an impact calculation.
    """
    now = now or timezone.now()
    if not isinstance(published_at, datetime) or not isinstance(now, datetime):
        return {"status": "UNKNOWN", "age_seconds": None, "reason": "TIMESTAMP_MISSING"}
    if timezone.is_naive(published_at) or timezone.is_naive(now):
        return {"status": "UNKNOWN", "age_seconds": None, "reason": "TIMEZONE_UNRESOLVED"}
    age = int((now - published_at).total_seconds())
    if age < 0:
        return {"status": "UNKNOWN", "age_seconds": None, "reason": "PUBLISHED_IN_FUTURE"}
    if age < 3 * 3600:
        bucket = "VERY_FRESH"
    elif age < 8 * 3600:
        bucket = "FRESH"
    elif age < 20 * 3600:
        bucket = "AGING"
    else:
        bucket = "STALE"
    return {
        "status": bucket,
        "age_seconds": age,
        "reason": "LEGACY_NEWS_ENGINE_AGE_BANDS; DISPLAY_ONLY_NO_DECAY",
    }


def calculate_importance(*, evidence=None, config=None):
    """Preserve components for later calibration without emitting a score."""
    evidence = evidence or {}
    return {
        "status": "UNCALIBRATED",
        "label": "UNKNOWN",
        "score": None,
        "basis": ["IMPORTANCE_COMPONENTS_RECORDED_NO_CALIBRATED_WEIGHTS"],
        "components": evidence,
        "configuration_version": (config or {}).get("config_version", CONFIG_VERSION),
    }


def calculate_confidence(*, evidence=None, config=None):
    """Return a qualitative evidence grade, never a probability.

    HIGH requires independent-source and timestamp-aligned market confirmation
    evidence, which this stage does not have. MEDIUM requires an unambiguous
    event, an established source class and a measured fresh/aging timestamp.
    Other cases are LOW or UNKNOWN, with the exact basis retained.
    """
    evidence = evidence or {}
    basis = list(evidence.get("basis", []))
    event_clear = bool(evidence.get("event_clear"))
    source_class = evidence.get("source_class", "UNKNOWN")
    freshness = evidence.get("freshness", "UNKNOWN")
    if not event_clear:
        level = "LOW" if basis else "UNKNOWN"
        basis.append("EVENT_CLASSIFICATION_AMBIGUOUS")
    elif source_class in {"ESTABLISHED_FINANCIAL", "ESTABLISHED_NEWS", "PRIMARY"} and freshness in {"VERY_FRESH", "FRESH", "AGING"}:
        level = "MEDIUM"
        basis.extend(["SOURCE_CLASS_IDENTIFIED", "PUBLISHED_TIMESTAMP_MEASURED"])
    else:
        level = "LOW"
        if source_class == "UNKNOWN":
            basis.append("SOURCE_CLASS_UNKNOWN")
        if freshness == "UNKNOWN":
            basis.append("PUBLISHED_TIMESTAMP_UNRESOLVED")
    if evidence.get("independent_sources") and evidence.get("market_confirmation"):
        # These are currently not produced by this pipeline. Keep the high
        # branch explicit for future evidence without approximating it now.
        level = "HIGH"
        basis.extend(["INDEPENDENT_SOURCES_AVAILABLE", "MARKET_CONFIRMATION_AVAILABLE"])
    return {
        "status": "AVAILABLE",
        "level": level,
        "value": None,
        "basis": sorted(set(basis)),
        "interpretation": "QUALITATIVE_EVIDENCE_GRADE_NOT_STATISTICAL_PROBABILITY",
        "configuration_version": (config or {}).get("config_version", CONFIG_VERSION),
    }


def map_event_to_indices(*, event_category="UNKNOWN", sectors=None, config=None):
    """Map only explicit index mentions and evidence-backed transmission candidates.

    No direction or magnitude is inferred from article tone. Candidate
    transmission is deliberately not upgraded to validated relevance.
    """
    version = (config or {}).get("mapping_version", MAPPING_VERSION)
    context = config or {}
    mentioned = set(context.get("mentioned_indices", []))
    mechanisms = context.get("transmission_mechanisms", [])
    relevant_candidate = event_category in context.get("market_categories", [])
    return {
        index: {
            "status": "AVAILABLE" if index in mentioned else "UNKNOWN",
            "relevance": "DIRECT" if index in mentioned else "INDIRECT_CANDIDATE" if relevant_candidate else "NONE_EVIDENCE",
            "direction": context.get("explicit_index_directions", {}).get(index, "UNKNOWN"),
            "impact": "UNKNOWN",
            "impact_score": None,
            "relevance_score": None,
            "evidence": ([f"EXPLICIT_INDEX_MENTION:{index}"] if index in mentioned else []),
            "transmission_mechanisms": mechanisms if relevant_candidate else [],
            "confidence": None,
            "confidence_basis": ["INDEX_MAPPING_TBD"],
            "mapping_version": version,
        }
        for index in SUPPORTED_INDICES
    }


def determine_market_reaction(*, event_at=None, observations=None):
    """Market data alignment/reaction inference is not implemented yet."""
    return {
        "state": "UNKNOWN",
        "status": "UNAVAILABLE",
        "basis": ["TIMESTAMP_ALIGNED_MARKET_OBSERVATIONS_UNAVAILABLE"],
    }


def determine_option_support(*, index_impact=None, market_reaction=None, config=None):
    """Require calibrated impact and market reaction before directional support."""
    impacts = index_impact or {}
    actionable = any(
        row.get("status") == "AVAILABLE"
        and row.get("direction") in {"BULLISH", "BEARISH"}
        and row.get("impact") not in {None, "UNKNOWN"}
        and row.get("relevance") == "DIRECT"
        for row in impacts.values()
    )
    if not actionable or (market_reaction or {}).get("state") == "UNKNOWN":
        value = "HIGH_UNCERTAINTY" if any(row.get("relevance") in {"DIRECT", "INDIRECT_CANDIDATE"} for row in impacts.values()) else "NO_ACTIONABLE_IMPACT"
        return {
            "status": "AVAILABLE", "value": value,
            "allowed_values": list(OPTION_SUPPORT),
            "basis": ["DIRECTIONAL_IMPACT_REQUIRES_CALIBRATED_IMPORTANCE_AND_MARKET_REACTION"],
            "configuration_version": (config or {}).get("config_version", CONFIG_VERSION),
        }
    return {
        "status": "UNAVAILABLE",
        "value": None,
        "allowed_values": list(OPTION_SUPPORT),
        "basis": ["OPTION_SUPPORT_ELIGIBILITY_TBD"],
        "configuration_version": (config or {}).get("config_version", CONFIG_VERSION),
    }


def get_shadow_configuration():
    """Read the newest explicitly approved configuration, else return TBD.

    Approval alone does not make unsupported calculations executable; current
    service behavior still returns UNKNOWN/UNAVAILABLE for those dimensions.
    This function only selects and versions the document.
    """
    try:
        from marketdata.models import NewsAnalysisConfiguration

        row = (
            NewsAnalysisConfiguration.objects.filter(status="APPROVED")
            .order_by("-approved_at", "-created_at")
            .first()
        )
    except Exception:
        row = None
    if row is None:
        return configuration_template()
    document = dict(row.values or {})
    document.update({
        "status": row.status,
        "config_version": row.config_version,
        "scoring_version": row.scoring_version,
        "mapping_version": row.mapping_version,
        "cluster_version": row.cluster_version,
        "extraction_schema_version": row.extraction_schema_version,
    })
    return document


COMPARISON_STATUS_VALUES = {
    "AGREEMENT", "DIRECTION_DISAGREEMENT", "IMPACT_DISAGREEMENT",
    "SHADOW_UNAVAILABLE", "LEGACY_UNAVAILABLE", "INSUFFICIENT_EVIDENCE",
}

_TONE_VALUES = {"BULLISH", "BEARISH", "NEUTRAL"}


def compute_comparison_status(old_snapshot, new_result):
    """Classify one legacy-vs-shadow comparison.

    Shadow importance is UNCALIBRATED by design (no weights/scoring yet), so
    only article tone is logically comparable today; tone agreement whenever
    both sides are measurable is AGREEMENT, and every non-comparable state is
    reported as unavailable rather than forced into a direction. Observations
    only — neither side is labelled correct.
    """
    old = dict(old_snapshot or {})
    new = dict(new_result or {})
    old_sent = str(old.get("sentiment") or "").upper()
    new_tone = str(new.get("article_tone") or "UNKNOWN").upper()
    legacy_present = bool(str(old.get("sentiment") or "").strip())
    old_known = old_sent in _TONE_VALUES
    new_known = new_tone in _TONE_VALUES
    if not legacy_present and not new_known:
        return "INSUFFICIENT_EVIDENCE"
    if not legacy_present:
        return "LEGACY_UNAVAILABLE"
    if not old_known:
        return "LEGACY_UNAVAILABLE"
    if not new_known:
        return "SHADOW_UNAVAILABLE"
    if old_sent != new_tone:
        return "DIRECTION_DISAGREEMENT"
    # Impact is a separate axis and shadow importance is not yet calibrated;
    # impact disagreements are recorded only once importance is scored, so
    # matching tones (the only comparable signal today) are plain agreement.
    return "AGREEMENT"


def build_shadow_comparison(old_snapshot, new_result):
    """Return side-by-side evidence; compare only semantically aligned fields."""
    old = dict(old_snapshot or {})
    new = dict(new_result or {})
    disagreements = []
    old_sent = str(old.get("sentiment") or "").upper()
    new_tone = str(new.get("article_tone") or "UNKNOWN").upper()
    if old_sent and old_sent in {"BULLISH", "BEARISH", "NEUTRAL"} and new_tone in {
        "BULLISH", "BEARISH", "NEUTRAL"
    } and old_sent != new_tone:
        disagreements.append("ARTICLE_TONE_DISAGREEMENT")
    # Impact (numeric legacy score) and importance (categorical potential
    # severity) are different dimensions, so they are displayed, not compared.
    return {
        "comparison_status": compute_comparison_status(old_snapshot, new_result),
        "legacy": {
            "sentiment": old.get("sentiment"),
            "impact": old.get("impact"),
            "aggregate_direction": old.get("aggregate_direction"),
            "option_verdict": old.get("option_verdict"),
            "is_high_impact": old.get("is_high_impact"),
        },
        "shadow": {
            "article_tone": new.get("article_tone", "UNKNOWN"),
            "importance": new.get("importance", "UNKNOWN"),
            "index_directions": new.get("indices", {}),
            "option_support": new.get("option_support", {}),
        },
        "disagreements": disagreements,
    }


def _source_payload(article):
    if hasattr(article, "items"):
        data = dict(article)
    else:
        raise TypeError("article must be a mapping")
    title = str(data.get("title") or "").strip()
    if not title:
        raise ValueError("article title is required")
    url = str(data.get("url") or data.get("link") or "").strip()
    summary = str(data.get("summary") or "")
    content = str(data.get("content") or "")
    provider = str(data.get("provider") or data.get("source") or "UNKNOWN")[:80]
    source = str(data.get("source") or provider)[:200]
    published_at = data.get("published_at")
    timestamp_status = "MISSING"
    published_timezone = ""
    if published_at is not None:
        if not isinstance(published_at, datetime):
            published_at = None
            timestamp_status = "INVALID"
        elif timezone.is_naive(published_at):
            published_at = None
            timestamp_status = "INVALID"
        else:
            timestamp_status = "PROVIDER_REPORTED"
            published_timezone = str(published_at.tzinfo)[:64]

    canonical_url = _canonical_url(url)
    url_hash = exact_sha256(canonical_url)
    content_hash = exact_sha256(content if content else summary)
    title_hash = exact_sha256(" ".join(title.lower().split()))
    identity_hash = url_hash or content_hash or None
    identity_basis = "URL" if url_hash else "CONTENT" if content_hash else ""
    allowed_raw = {
        "feed_id", "provider_article_id", "author", "language", "categories",
        "raw_tags", "published_raw", "updated_raw", "ingestion_method",
        "trusted_provider_event_id", "content_type",
    }
    raw_provenance = {key: data[key] for key in allowed_raw if key in data}
    # Validate JSON serializability before persistence; avoid silently stringifying.
    json.dumps(raw_provenance, ensure_ascii=False)
    ingestion_method = str(data.get("ingestion_method") or "UNKNOWN").strip().upper()
    if ingestion_method not in {"RSS", "API", "MANUAL", "LEGACY_DB", "UNKNOWN"}:
        ingestion_method = "UNKNOWN"
    ingestion_method = ingestion_method[:12]
    return {
        "provider": provider,
        "provider_article_id": str(data.get("provider_article_id") or "")[:255],
        "provider_event_id": str(data.get("provider_event_id") or "")[:255],
        "source": source,
        "url": url[:1000],
        "title": title[:1000],
        "content": content,
        "summary": summary,
        "published_at": published_at,
        "published_timezone": published_timezone,
        "timestamp_status": timestamp_status,
        "ingestion_method": ingestion_method,
        "url_hash": url_hash,
        "content_hash": content_hash,
        "title_hash": title_hash,
        "identity_hash": identity_hash,
        "identity_basis": identity_basis,
        "raw_provenance": raw_provenance,
    }


def _canonical_url(value):
    """Normalize URL identity without semantic or title-based matching."""
    if not value:
        return ""
    try:
        parts = urlsplit(str(value).strip())
        scheme = (parts.scheme or "https").lower()
        host = (parts.hostname or "").lower()
        if not host:
            return str(value).strip()
        if host.startswith("www."):
            host = host[4:]
        port = f":{parts.port}" if parts.port and parts.port not in {80, 443} else ""
        path = re.sub(r"/{2,}", "/", parts.path or "/").rstrip("/") or "/"
        tracking = {"fbclid", "gclid", "mc_cid", "mc_eid", "ref", "source"}
        query = urlencode(sorted(
            (key, val) for key, val in parse_qsl(parts.query, keep_blank_values=True)
            if not key.lower().startswith("utm_") and key.lower() not in tracking
        ))
        return urlunsplit((scheme, host + port, path, query, ""))
    except (TypeError, ValueError):
        return str(value).strip()


# Canonical taxonomy aliases are traceable to news_engine.CATEGORY_PATTERNS.
LEGACY_EVENT_CATEGORY_MAP = {
    "RBI_POLICY": "RBI", "FED_POLICY": "FED", "US_MARKETS": "US_MARKET",
    "GLOBAL_CUES": "GLOBAL_MARKET", "FII_FLOW": "FII",
    "DOMESTIC_MACRO": "MACROECONOMIC", "TRADE_WAR": "TARIFFS_TRADE_POLICY",
    "CRUDE_OIL": "CRUDE_OIL", "USD_INR": "USD_INR", "EARNINGS": "EARNINGS",
    "BANKING": "BANKING",
    "MONSOON": "MACROECONOMIC", "BUDGET": "GOVERNMENT_POLICY",
    "GOLD": "COMMODITIES", "LIQUIDITY": "UNKNOWN",
}
EXISTING_MARKET_CATEGORIES = {
    "RBI", "FED", "US_MARKET", "GLOBAL_MARKET", "FII", "DII",
    "MACROECONOMIC", "TARIFFS_TRADE_POLICY", "CRUDE_OIL", "USD_INR",
    "EARNINGS", "BANKING", "IT", "PHARMA", "AUTO", "METALS",
}
TRANSMISSION_MECHANISMS = {
    "US_TREASURY_YIELDS": "US Treasury yields → global rates → foreign flows/valuation → Indian equities (sign requires observed context).",
    "CRUDE_OIL": "Crude → India's import cost → inflation/current account → INR/rates/margins → Indian equities (cause and sign unresolved).",
    "USD_INR": "USD strength/INR weakness → imported inflation/foreign-flow conditions → Indian equities (sign requires observed context).",
    "US_MARKET": "US market movement → global risk sentiment/flows → Indian equities (transmission is a candidate, not confirmation).",
    "GLOBAL_MARKET": "Global market movement → regional risk sentiment/flows → Indian equities (transmission is a candidate, not confirmation).",
    "IT": "US technology demand/news → Indian IT exposure → sector earnings expectations → index constituents (company exposure not resolved here).",
    "GEOPOLITICAL": "Geopolitical event → crude/shipping/risk sentiment → India transmission (specific channel must be evidenced).",
    "TARIFFS_TRADE_POLICY": "Trade policy → export/import costs and demand → affected Indian sectors (company/country exposure must be evidenced).",
    "FED": "Federal Reserve policy → global rates/USD/foreign flows → Indian equities (direction needs surprise and market evidence).",
    "RBI": "RBI policy → domestic rates/liquidity/INR → Indian equities; index and sector direction not assumed.",
    "FII": "Foreign institutional flows → Indian market demand/supply; article must establish flow direction and period.",
    "DII": "Domestic institutional flows → Indian market demand/supply; article must establish flow direction and period.",
}


def classify_source(article):
    """Categorical provenance only; no source reliability weight is assigned."""
    source = str(article.get("source") or article.get("provider") or "").strip().lower()
    url = str(article.get("url") or "").lower()
    host = urlsplit(url).hostname or ""
    primary_domains = ("rbi.org.in", "nseindia.com", "bseindia.com", "mospi.gov.in", "pib.gov.in", "sebi.gov.in")
    if any(host == domain or host.endswith("." + domain) for domain in primary_domains):
        return "PRIMARY", ["OFFICIAL_DOMAIN_MATCH"]
    if source in {"economic times markets", "moneycontrol", "livemint", "business standard", "financial express", "ndtv profit", "cnbc tv18", "cnbc tv18 economy"}:
        return "ESTABLISHED_FINANCIAL", ["MATCHED_EXISTING_RSS_PROVIDER_REGISTRY"]
    if source in {"the hindu", "the hindu business"}:
        return "ESTABLISHED_NEWS", ["MATCHED_EXISTING_RSS_PROVIDER_REGISTRY"]
    return "UNKNOWN", ["SOURCE_NOT_IN_EXPLICIT_REGISTRY"]


def classify_event(title, summary=""):
    """Reuse existing category and sector matchers, preserving ambiguity."""
    from marketdata.news_engine import _categories, _sectors

    legacy = _categories(title, summary)
    text = f"{title} {summary}".lower()
    additional = (
        ("BOND_YIELD", r"(?:us\s*)?(?:10[ -]?year|10y|treasury|government) bond yields?"),
        ("INTEREST_RATE", r"repo rate|policy rate|interest rates?|rate hikes?|rate cuts?"),
        ("TARIFF", r"\btariffs?\b"),
        ("DII", r"\bdii\b|domestic institutional investors?"),
        ("ENERGY", r"energy prices?|power supply|energy sector"),
    )
    for category, pattern in additional:
        if re.search(pattern, text):
            legacy.append(category)
    mapped = [LEGACY_EVENT_CATEGORY_MAP.get(value, value) for value in legacy]
    unique = list(dict.fromkeys(mapped))
    event_type = unique[0] if len(unique) == 1 else "UNKNOWN"
    basis = [f"LEGACY_CATEGORY_PATTERN:{value}" for value in legacy]
    if len(unique) > 1:
        basis.append("MULTIPLE_EVENT_CATEGORIES_AMBIGUOUS")
    if not unique:
        basis.append("NO_SUPPORTED_EVENT_CATEGORY_MATCH")
    sectors = _sectors(title, summary)
    sectors = ["BANKING" if value == "FINANCIAL_SERVICES" else value for value in sectors]
    return event_type, unique, sectors, basis


def _explicit_index_evidence(text):
    """Only record direction when the named index is described as moving."""
    text = (text or "").lower()
    patterns = {
        "NIFTY": r"\bnifty(?:\s*50)?\b",
        "SENSEX": r"\bsensex\b",
        "BANKNIFTY": r"\bbank\s*nifty\b|\bbanknifty\b",
    }
    up = r"(?:rall(?:y|ies|ied)|gain(?:s|ed)?|rise(?:s|n)?|climb(?:s|ed)?|advance(?:s|d)?|higher|up\b|surge[sd]?)"
    down = r"(?:fall(?:s|en)?|drop(?:s|ped)?|decline[sd]?|slid|slump(?:s|ed)?|lower|down\b|loss(?:es)?|sell.?off)"
    found = {}
    for index, name_pattern in patterns.items():
        direction = set()
        for match in re.finditer(name_pattern, text):
            context = text[max(0, match.start() - 50):match.end() + 80]
            if re.search(up, context):
                direction.add("BULLISH")
            if re.search(down, context):
                direction.add("BEARISH")
        if len(direction) == 1:
            found[index] = direction.pop()
        elif len(direction) > 1:
            found[index] = "MIXED"
    return found


def analyze_article(article, *, extraction=None, model_metadata=None, config=None, persist=True):
    """Create one isolated shadow analysis; never calls legacy/trading code.

    Deterministic tone/category/source/freshness components are recorded; any
    unsupported market-impact dimensions remain unknown. `persist=False` is a
    pure payload path.
    Exact identity is URL hash, otherwise exact content hash; title similarity
    is deliberately not used as duplicate/event evidence.
    """
    from marketdata.models import (
        NewsAnalysis,
        NewsAnalysisConfiguration,
        NewsArticle,
        NewsEvent,
        NewsEventArticle,
        NewsEvidence,
        NewsIndexImpact,
    )

    source = _source_payload(article)
    freshness = calculate_freshness(source["published_at"])
    config = dict(config) if config is not None else (
        get_shadow_configuration() if persist else configuration_template()
    )
    config_version = config.get("config_version") or CONFIG_VERSION
    scoring_version = config.get("scoring_version") or SCORING_VERSION
    mapping_version = config.get("mapping_version") or MAPPING_VERSION
    cluster_version = config.get("cluster_version") or CLUSTER_VERSION
    extraction_version = config.get("extraction_schema_version") or EXTRACTION_SCHEMA_VERSION
    validated = None
    failure_code = ""
    if extraction is not None:
        try:
            validated = validate_extraction(extraction, source)
        except (ExtractionValidationError, TypeError, ValueError):
            failure_code = "MALFORMED_EXTRACTION"

    from marketdata.news_engine import _score

    tone, tone_score, tone_reasons = _score(source["title"], source["summary"])
    event_type, event_candidates, detected_sectors, event_basis = classify_event(
        source["title"], source["summary"] or source["content"]
    )
    combined_text = " ".join((source["title"], source["summary"], source["content"]))
    explicit_directions = _explicit_index_evidence(combined_text)
    mentioned_indices = []
    for key, pattern in {
        "NIFTY": r"\bnifty(?:\s*50)?\b",
        "SENSEX": r"\bsensex\b",
        "BANKNIFTY": r"\bbank\s*nifty\b|\bbanknifty\b",
    }.items():
        if re.search(pattern, combined_text, re.I):
            mentioned_indices.append(key)
    if validated:
        tone = validated["article_tone"]
        event_type = validated["event_type"]
        detected_sectors = validated["affected_sectors"] or detected_sectors
        mentioned_indices = list(dict.fromkeys([*mentioned_indices, *validated["affected_indices"]]))
        event_basis = ["SCHEMA_VALIDATED_LLM_EXTRACTION", *event_basis]
    if failure_code:
        method = "RULES_FALLBACK"
    elif validated:
        method = "LLM"
    else:
        method = "RULES"

    source_class, source_basis = classify_source(source)
    transmission = [TRANSMISSION_MECHANISMS[category]
                    for category in event_candidates if category in TRANSMISSION_MECHANISMS]
    magnitude = re.findall(
        r"\b(?:\d+(?:\.\d+)?\s?%|\d+(?:\.\d+)?\s?(?:basis points?|bps|crore|cr|lakh|million|billion)\b)",
        combined_text, re.I,
    )
    importance_components = {
        "event_type": event_type,
        "event_type_candidates": event_candidates,
        "economic_area": detected_sectors,
        "india_or_index_mention": bool(re.search(r"\b(?:india|indian|nifty|sensex|banknifty|bank nifty|rupee|rbi|nse|bse)\b", combined_text, re.I)),
        "explicit_index_mentions": mentioned_indices,
        "explicit_magnitude_phrases": magnitude,
        "novelty": "UNKNOWN",
        "ongoing_state": "UNKNOWN",
        "scheduled_or_high_profile": "UNKNOWN",
    }
    conf = calculate_confidence(evidence={
        "basis": source_basis,
        "event_clear": event_type != "UNKNOWN",
        "source_class": source_class,
        "freshness": freshness["status"],
        "independent_sources": False,
        "market_confirmation": False,
    }, config=config)
    indices = map_event_to_indices(
        event_category=event_type,
        sectors=detected_sectors,
        config={
            **config,
            "mentioned_indices": mentioned_indices,
            "explicit_index_directions": explicit_directions,
            "transmission_mechanisms": transmission,
            "market_categories": EXISTING_MARKET_CATEGORIES,
        },
    )
    market_reaction = determine_market_reaction()
    option_support = determine_option_support(index_impact=indices, market_reaction=market_reaction, config=config)
    importance_result = calculate_importance(evidence=importance_components, config=config)
    tone_basis = [{"method": "LEGACY_NEWS_ENGINE_TONE_RULE", "raw_score": tone_score,
                   "matched_terms": [item[1:] for item in tone_reasons.split(", ") if item]}]
    payload = {
        "status": "SHADOW",
        "article_tone": tone,
        "tone_basis": tone_basis,
        "direction": "UNKNOWN",
        "importance": "UNKNOWN",
        "importance_status": importance_result["status"],
        "importance_score": None,
        "importance_components": importance_components,
        "importance_basis": importance_result["basis"],
        "relevance_score": None,
        "relevance_basis": ["CATEGORICAL_ONLY_NO_NUMERIC_INDEX_RELEVANCE"],
        "freshness_status": freshness["status"],
        "freshness_age_seconds": freshness["age_seconds"],
        "source_class": source_class,
        "novelty": "UNKNOWN",
        "confidence": None,
        "confidence_level": conf["level"],
        "confidence_basis": conf["basis"],
        "duration": "UNKNOWN",
        "option_support": option_support["value"],
        "market_reaction": "UNKNOWN",
        "analysis_method": method,
        "event_classification_basis": event_basis,
        "sector_impacts": {sector: {"status": "TOPIC_DETECTED_DIRECTION_UNVALIDATED", "article_tone": tone,
                                    "index_mapping": "UNAVAILABLE"} for sector in detected_sectors},
        "failure_code": failure_code or ("ANALYSIS_RULES_TBD" if not validated else ""),
        "extraction_schema_version": extraction_version,
        "scoring_version": scoring_version,
        "mapping_version": mapping_version,
        "cluster_version": cluster_version,
        "config_version": config_version,
        "freshness": freshness,
        "importance_result": importance_result,
        "confidence_result": conf,
        "indices": indices,
        "market_reaction_result": market_reaction,
        "option_support_result": option_support,
        "event_candidates": event_candidates,
        "affected_sectors": detected_sectors,
        "transmission_mechanisms": transmission,
        "legacy_tone_score_for_trace": tone_score,
        "legacy_tone_matches": tone_reasons,
    }
    metadata = model_metadata or {}
    if validated:
        payload["raw_extraction"] = validated
        payload["event_category"] = event_type
        payload["affected_sectors"] = detected_sectors
        payload["affected_indices"] = validated["affected_indices"]
        payload["model_confidence_unvalidated"] = validated.get("model_confidence")
    else:
        payload["raw_extraction"] = None
        payload["event_category"] = event_type
        payload["affected_sectors"] = detected_sectors
        payload["affected_indices"] = []
        payload["model_confidence_unvalidated"] = None

    if not persist:
        return payload

    with transaction.atomic():
        config_obj, _ = NewsAnalysisConfiguration.objects.get_or_create(
            config_version=config_version,
            defaults={
                "scoring_version": scoring_version,
                "mapping_version": mapping_version,
                "cluster_version": cluster_version,
                "extraction_schema_version": extraction_version,
                "status": config.get("status", "TBD"),
                "values": config,
                "notes": "Shadow analysis configuration; unresolved values remain unavailable.",
            },
        )
        if source["url_hash"]:
            stored_article = NewsArticle.objects.filter(url_hash=source["url_hash"]).first()
            article_created = stored_article is None
        else:
            stored_article = None
            article_created = True
        if stored_article is None and source["identity_hash"]:
            stored_article = NewsArticle.objects.filter(
                provider=source["provider"], identity_hash=source["identity_hash"]
            ).first()
            article_created = stored_article is None
        if stored_article is None:
            stored_article = NewsArticle.objects.create(**source)
        else:
            # Preserve the first article as the identity row while retaining
            # the independent source provenance of exact duplicates.
            provenance = dict(stored_article.raw_provenance or {})
            sources = provenance.setdefault("alternate_sources", [])
            source_record = {"provider": source["provider"], "source": source["source"], "url": source["url"]}
            if source_record not in sources:
                sources.append(source_record)
                stored_article.raw_provenance = provenance
                stored_article.save(update_fields=["raw_provenance"])

        previous = stored_article.analyses.order_by("-created_at").first()
        if previous:
            event = previous.event
            # Exact duplicate: return existing analysis and do not inflate event counts.
            payload.update({
                "novelty": "DUPLICATE_ARTICLE",
                "article_id": stored_article.pk,
                "event_id": str(event.event_id),
                "analysis_id": previous.pk,
                "deduplicated": True,
                "persisted": True,
            })
            return payload

        trusted_event_id = source["provider_event_id"] and source["raw_provenance"].get("trusted_provider_event_id") is True
        prior_event = None
        if trusted_event_id:
            prior_membership = NewsEventArticle.objects.filter(
                article__provider=source["provider"],
                article__provider_event_id=source["provider_event_id"],
                article__raw_provenance__trusted_provider_event_id=True,
            ).select_related("event").first()
            prior_event = prior_membership.event if prior_membership else None
        if prior_event:
            event = prior_event
            event.last_updated_at = timezone.now()
            event.save(update_fields=["last_updated_at"])
            membership_method = "PROVIDER_EVENT_ID"
            payload["novelty"] = "UPDATE_TO_EXISTING_EVENT"
        else:
            event = NewsEvent.objects.create(
                canonical_title=stored_article.title,
                event_category=payload["event_category"],
                event_status="UNCLUSTERED",
                event_timestamp_quality="UNKNOWN",
                duration=payload["duration"],
                cluster_version=cluster_version,
                metadata={"cluster_state": "SINGLETON_UNCLUSTERED", "config_version": config_version},
            )
            membership_method = "PROVIDER_EVENT_ID" if trusted_event_id else "UNCLUSTERED_SINGLETON"
            if trusted_event_id:
                payload["novelty"] = "NEW_EVENT"
        NewsEventArticle.objects.create(
            event=event, article=stored_article, membership_method=membership_method,
            relationship_metadata={"provider_event_id": source["provider_event_id"]} if trusted_event_id else {},
            analysis_version=scoring_version,
        )
        analysis = NewsAnalysis.objects.create(
            article=stored_article,
            event=event,
            configuration=config_obj,
            status=payload["status"],
            article_tone=payload["article_tone"],
            tone_basis=payload["tone_basis"],
            event_classification_basis=payload["event_classification_basis"],
            direction=payload["direction"],
            importance=payload["importance"],
            importance_status=payload["importance_status"],
            importance_score=payload["importance_score"],
            importance_components=payload["importance_components"],
            importance_basis=payload["importance_basis"],
            relevance_score=payload["relevance_score"],
            relevance_basis=payload["relevance_basis"],
            freshness_status=payload["freshness_status"],
            freshness_age_seconds=payload["freshness_age_seconds"],
            source_class=payload["source_class"],
            novelty=payload["novelty"],
            confidence=payload["confidence"],
            confidence_level=payload["confidence_level"],
            confidence_basis=payload["confidence_basis"],
            duration=payload["duration"],
            option_support=payload["option_support"],
            sector_impacts=payload["sector_impacts"],
            market_reaction=payload["market_reaction"],
            analysis_method=payload["analysis_method"],
            provider=str(metadata.get("provider") or "")[:80],
            model=str(metadata.get("model") or "")[:160],
            model_version=str(metadata.get("model_version") or "")[:80],
            prompt_version=str(metadata.get("prompt_version") or "")[:80],
            extraction_schema_version=extraction_version,
            scoring_version=scoring_version,
            mapping_version=mapping_version,
            cluster_version=cluster_version,
            config_version=config_version,
            raw_extraction=payload["raw_extraction"],
            failure_code=payload["failure_code"],
        )
        for index, impact_data in payload["indices"].items():
            NewsIndexImpact.objects.create(
                analysis=analysis,
                index=index,
                status=impact_data["status"],
                relevance=impact_data["relevance"],
                direction=impact_data["direction"],
                impact=impact_data["impact"],
                impact_score=impact_data["impact_score"],
                relevance_score=impact_data["relevance_score"],
                evidence=impact_data["evidence"],
                transmission_mechanisms=impact_data["transmission_mechanisms"],
                confidence=impact_data["confidence"],
                confidence_basis=impact_data["confidence_basis"],
                option_support=None,
                mapping_version=mapping_version,
            )
        # A tone reason is persisted only when its matched phrase can be
        # located verbatim in the title/summary supplied to the legacy matcher.
        tone_text = stored_article.title + " " + stored_article.summary
        for marked in [part.strip() for part in tone_reasons.split(",") if part.strip()]:
            term = marked[1:] if marked[:1] in {"+", "-"} else marked
            match = re.search(re.escape(term), tone_text, re.I)
            if not match:
                continue
            source_field = "TITLE" if match.start() < len(stored_article.title) else "SUMMARY"
            local_start = match.start() if source_field == "TITLE" else match.start() - len(stored_article.title) - 1
            evidence = NewsEvidence(
                analysis=analysis, article=stored_article, source_field=source_field,
                evidence_type="DIRECTIONAL_CLAIM", evidence_text=match.group(0),
                start_offset=local_start, end_offset=local_start + len(match.group(0)),
                extraction_method="RULES", extraction_version=extraction_version,
            )
            evidence.full_clean()
            evidence.save()
        if validated:
            article_sources = {
                "TITLE": stored_article.title,
                "SUMMARY": stored_article.summary,
                "CONTENT": stored_article.content,
            }
            for item in validated["evidence"]:
                source_text = article_sources[item["source_field"]]
                start = source_text.find(item["text"])
                evidence = NewsEvidence(
                    analysis=analysis,
                    article=stored_article,
                    source_field=item["source_field"],
                    evidence_type=item["evidence_type"],
                    evidence_text=item["text"],
                    start_offset=start,
                    end_offset=start + len(item["text"]),
                    extraction_method="LLM",
                    extraction_version=extraction_version,
                )
                evidence.full_clean()
                evidence.save()

    payload.update({
        "article_id": stored_article.pk,
        "event_id": str(event.event_id),
        "analysis_id": analysis.pk,
        "deduplicated": not article_created,
        "persisted": True,
    })
    return payload


def new_news_analysis(article, **kwargs):
    """Named shadow entry point; intentionally not called by legacy consumers."""
    return analyze_article(article, **kwargs)


def persist_shadow_comparison(*, article_id, event_id, analysis_id, old_snapshot, new_result):
    """Persist an explicit side-by-side record without changing either result."""
    from marketdata.models import NewsAnalysisComparison

    comparison = build_shadow_comparison(old_snapshot, new_result)
    old = comparison["legacy"]
    shadow = comparison["shadow"]
    status = comparison["comparison_status"]
    if status not in NewsAnalysisComparison.COMPARISON_STATUS_CHOICES and status not in {
        choice[0] for choice in NewsAnalysisComparison.COMPARISON_STATUS_CHOICES
    }:
        status = "INSUFFICIENT_EVIDENCE"
    row = NewsAnalysisComparison.objects.create(
        article_id=article_id,
        event_id=event_id,
        analysis_id=analysis_id,
        comparison_status=status,
        legacy_sentiment=str(old.get("sentiment") or "")[:16],
        legacy_impact=old.get("impact"),
        legacy_aggregate_direction=str(old.get("aggregate_direction") or "")[:16],
        legacy_option_verdict=str(old.get("option_verdict") or "")[:24],
        shadow_article_tone=shadow["article_tone"],
        shadow_importance=shadow["importance"],
        shadow_index_directions=shadow["index_directions"],
        shadow_option_support=shadow["option_support"],
        disagreements=comparison["disagreements"],
    )
    comparison["comparison_id"] = row.pk
    return comparison
