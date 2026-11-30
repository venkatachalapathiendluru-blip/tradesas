"""Controlled vocabularies and tunable limits for the News AI Intelligence layer.

INFORMATIONAL ONLY.  This module (and every module in ``marketdata.news_ai``)
contains no trading rules, no thresholds, no scores and no execution code.  It
exists to explain a news article in plain language; it never produces a signal.
"""

# Bump when the prompt text or the output contract changes, so a later
# re-analysis is distinguishable from today's result. Stored on every briefing.
NEWS_AI_PROMPT_VERSION = "news-ai-v1"

# Same fast Nemotron model already used by the news triage path: short
# JSON-shaped answers, and quick enough for a background batch. Overridable
# with the NEWS_AI_MODEL environment variable / Django setting.
DEFAULT_MODEL = "nvidia/nemotron-3-super-120b-a12b"

# ── Controlled enums (the model may only answer with these values) ───────────
CATEGORIES = (
    "GEOPOLITICAL",
    "MACROECONOMIC",
    "CENTRAL_BANK",
    "INFLATION",
    "INTEREST_RATES",
    "CRUDE_OIL",
    "GOLD",
    "CURRENCY",
    "EQUITY",
    "SECTOR",
    "COMPANY",
    "REGULATORY",
    "POLITICAL",
    "WEATHER",
    "GENERAL",
    "OTHER",
)

MARKET_RELEVANCE = ("HIGH", "MEDIUM", "LOW", "NONE", "UNKNOWN")

MARKET_IMPACT = ("BULLISH", "BEARISH", "MIXED", "NEUTRAL", "UNKNOWN")

# Qualitative only — never a probability, percentage or calibrated score.
CONFIDENCE_LEVELS = ("HIGH", "MEDIUM", "LOW", "UNKNOWN")

STATUSES = ("PENDING", "COMPLETED", "FAILED", "SKIPPED")

# ── Languages ─────────────────────────────────────────────────────────────────
# Codes match the pre-translated MarketNews columns (title_te / title_ta / ...)
# and the existing session-based ``set_language`` view, so no second language
# framework is introduced.
LANGUAGES = {
    "en": "English",
    "te": "Telugu",
    "ta": "Tamil",
    "hi": "Hindi",
    "kn": "Kannada",
    "ml": "Malayalam",
}
# Native names, so the selector is readable to the person using it.
LANGUAGES_NATIVE = {
    "en": "English",
    "te": "తెలుగు",
    "ta": "தமிழ்",
    "hi": "हिन्दी",
    "kn": "ಕನ್ನಡ",
    "ml": "മലയാളം",
}
DEFAULT_LANGUAGE = "en"


def normalise_language(value) -> str:
    """Return a supported language code, or ``"en"``. Never raises."""
    code = str(value or "").strip().lower()[:5]
    return code if code in LANGUAGES else DEFAULT_LANGUAGE


# ── Bounds (cost control + hard protection against oversized model output) ───
ARTICLE_EXCERPT_CHARS = 1800
SUMMARY_MAX_CHARS = 420
WHY_MAX_CHARS = 420
TITLE_MAX_CHARS = 400
MAX_AFFECTED_ASSETS = 8
MAX_AFFECTED_ASSET_CHARS = 32

# ── Background-run limits ─────────────────────────────────────────────────────
# Only articles first seen within this window are ever analysed.
DEFAULT_LOOKBACK_H = 72
# Bounded retry. After this many failed attempts an article is parked as
# SKIPPED so a misconfigured provider can never cause an infinite loop.
MAX_ATTEMPTS = 3

# Bounded retry for TRANSLATION (same protection, separate budget). After this
# many failed localisations a (briefing, language) pair is skipped by
# ``pretranslate_sweep`` for LOCALIZE_RETRY_COOLDOWN_MIN so a permanently
# untranslatable story (provider keeps returning the wrong script, or the free
# NVIDIA tier is rate limited) cannot be re-queued every 10 minutes forever.
LOCALIZE_MAX_FAILURES = 3
LOCALIZE_RETRY_COOLDOWN_MIN = 360
# Hard stop: after this many failures the pair is given up for good (English
# is shown). Without it a story the model keeps mixing German/French into was
# retried every cooldown — ~3k rejected NVIDIA calls/day for Telugu (2026-10).
LOCALIZE_GIVE_UP_FAILURES = 6
