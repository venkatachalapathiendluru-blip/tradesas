"""Version identifiers and explicit, unresolved shadow configuration.

No numeric market-impact, source-reliability, decay, clustering, confidence,
or option-support defaults belong here until supported and approved.
"""

SCORING_VERSION = "news-shadow-score-v1"
MAPPING_VERSION = "news-index-map-tbd-v1"
CLUSTER_VERSION = "news-cluster-tbd-v1"
EXTRACTION_SCHEMA_VERSION = "news-extraction-v1"
CONFIG_VERSION = "news-config-tbd-v1"

SUPPORTED_INDICES = ("NIFTY", "SENSEX", "BANKNIFTY")

EVENT_CATEGORIES = (
    "UNKNOWN",
    "RBI",
    "FED",
    "US_CPI",
    "US_JOBS",
    "US_TREASURY_YIELDS",
    "CRUDE_OIL",
    "USD_INR",
    "INFLATION",
    "GEOPOLITICAL",
    "WAR_CONFLICT",
    "TARIFFS_TRADE_POLICY",
    "CHINA",
    "EARNINGS",
    "CORPORATE",
    "BANKING",
    "IT",
    "PHARMA",
    "AUTO",
    "METALS",
    "FII_DII",
    "DERIVATIVES_POSITIONING",
    "GOVERNMENT_POLICY",
    "REGULATORY",
    "ELECTIONS_POLITICS",
    "GLOBAL_INDICES",
    "CENTRAL_BANK",
    "BOND_MARKET",
    "COMMODITIES",
    # Canonical names backed by the existing news_engine category patterns.
    "INTEREST_RATE",
    "BOND_YIELD",
    "TARIFF",
    "ENERGY",
    "US_MARKET",
    "GLOBAL_MARKET",
    "FII",
    "DII",
    "MACROECONOMIC",
)

SECTORS = (
    "UNKNOWN",
    "BANKING",
    "IT",
    "PHARMA",
    "AUTO",
    "METALS",
    "OIL_GAS",
    "FMCG",
    "POWER",
    "TELECOM",
    "REALTY",
    "MEDIA",
    "CONSUMER_DURABLES",
    "AVIATION",
)

ARTICLE_TONES = ("BULLISH", "BEARISH", "NEUTRAL", "UNKNOWN")
DIRECTIONS = ("BULLISH", "BEARISH", "NEUTRAL", "MIXED", "UNKNOWN")
OPTION_SUPPORT = (
    "CALL_SUPPORTIVE",
    "PUT_SUPPORTIVE",
    "NEUTRAL",
    "HIGH_UNCERTAINTY",
    "NO_ACTIONABLE_IMPACT",
)
MARKET_REACTIONS = (
    "CONFIRMED",
    "CONTRADICTED",
    "NOT_YET_REACTED",
    "ALREADY_PRICED",
    "UNKNOWN",
)

# None is intentional. It means the value has not been supported or approved.
# Consumers must preserve TBD/unknown rather than substituting a threshold.
CONFIGURATION_TEMPLATE = {
    "config_version": CONFIG_VERSION,
    "status": "TBD",
    "event_categories": list(EVENT_CATEGORIES),
    "indices": list(SUPPORTED_INDICES),
    "index_mappings": None,
    "source_classes": [
        "PRIMARY_OFFICIAL",
        "ESTABLISHED_PUBLISHER",
        "SECONDARY",
        "OPINION",
        "SOCIAL",
        "UNKNOWN",
    ],
    "source_classification": "categorical only; no reliability weights",
    "source_reliability_values": None,
    "decay": None,
    "importance": None,
    "option_support_eligibility": None,
    "confidence_calculation": None,
    "clustering_thresholds": None,
    "freshness_boundaries_seconds": {
        "VERY_FRESH_LT": 10800,
        "FRESH_LT": 28800,
        "AGING_LT": 72000,
        "STALE_GTE": 72000,
        "source": "legacy news_engine._impact_article age boundaries (3h/8h/20h); descriptive buckets only",
    },
    "unresolved": [
        "index_mapping_values",
        "source_reliability_method_and_values",
        "event_decay_curves",
        "importance_weights_and_thresholds",
        "option_support_eligibility",
        "confidence_calibration",
        "event_clustering_method_and_thresholds",
    ],
}


def configuration_template():
    """Return a fresh JSON-serializable TBD configuration document."""
    import copy

    return copy.deepcopy(CONFIGURATION_TEMPLATE)
