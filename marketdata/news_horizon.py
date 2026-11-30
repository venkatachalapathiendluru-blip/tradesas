"""How long does a news story keep affecting the index?  (display/analysis only)

HONEST STATUS: the per-category horizons below are HEURISTIC defaults chosen
from market-structure reasoning (scheduled data prints fade in a day or two,
policy/geopolitical themes persist for days).  Only ~2 weeks of news history is
stored, so they cannot yet be validated empirically; ``NewsFlowItem`` accumulates
the history needed to do that.  When the NVIDIA model returns its own horizon
for an article, that value replaces the heuristic (``horizon_basis="LLM"``).
Nothing here feeds signal generation or execution.
"""
from __future__ import annotations

from datetime import timedelta

# Expected days a story in this category keeps moving the market.
CATEGORY_HORIZON_DAYS = {
    "FED_POLICY": 3.0, "RBI_POLICY": 3.0, "BUDGET": 5.0,
    "GEOPOLITICAL": 3.0, "TRADE_WAR": 3.0,
    "FII_FLOW": 2.0, "DOMESTIC_MACRO": 2.0, "CRUDE_OIL": 2.0, "USD_INR": 2.0,
    "US_MARKETS": 1.0, "GLOBAL_CUES": 1.0,
    "BANKING": 1.5, "EARNINGS": 1.0, "LIQUIDITY": 1.0,
    "MONSOON": 4.0, "GOLD": 1.0,
}
DEFAULT_HORIZON_DAYS = 1.0

# Rolling windows shown on the page: (label, hours)
WINDOWS = (("1h", 1), ("6h", 6), ("24h", 24), ("3d", 72), ("7d", 168))


def heuristic_horizon_days(categories) -> float:
    """Longest horizon among the story's categories (macro themes dominate)."""
    vals = [CATEGORY_HORIZON_DAYS[c] for c in (categories or []) if c in CATEGORY_HORIZON_DAYS]
    return max(vals) if vals else DEFAULT_HORIZON_DAYS


def horizon_label(days: float) -> str:
    if days <= 0.5:
        return "hours"
    if days <= 1.0:
        return "~1 day"
    return f"~{days:g} days"


def age_hours(item, now) -> float:
    ref = item.published_at or item.first_seen
    return max((now - ref).total_seconds() / 3600.0, 0.0)


def remaining_fraction(item, now) -> float:
    """1.0 = brand new, 0.0 = past its effect horizon (linear fade)."""
    h = (item.llm_horizon_days if item.llm_horizon_days else item.horizon_days) or DEFAULT_HORIZON_DAYS
    return max(0.0, 1.0 - age_hours(item, now) / (h * 24.0))


def effective_relevant(item) -> bool:
    """LLM verdict overrides the keyword filter when present."""
    return item.llm_relevant if item.llm_relevant is not None else item.is_market_relevant


def effective_direction(item) -> str:
    return item.llm_direction or item.sentiment
