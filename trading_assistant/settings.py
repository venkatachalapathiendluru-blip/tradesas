from pathlib import Path
import os
import sys
import importlib.util
import logging
from dotenv import load_dotenv

# Load environment variables from .env file
load_dotenv()

BASE_DIR = Path(__file__).resolve().parent.parent

DEBUG = os.getenv("DEBUG", "False").lower() in ("true", "1", "yes")

# ── Production safety: crash loudly if config is missing ──
_PRODUCTION_LIKE = os.getenv("PRODUCTION_LIKE", "false").lower() == "true"

_SECRET_KEY = os.getenv("SECRET_KEY", "")
# Production (DEBUG off, or an explicit production-like deploy) must NEVER fall
# back to the known dummy key — a missing SECRET_KEY is a hard startup failure.
# The dummy key is ONLY for local development (DEBUG on AND not PRODUCTION_LIKE).
if not _SECRET_KEY and (not DEBUG or _PRODUCTION_LIKE):
    sys.stderr.write("FATAL: SECRET_KEY is required in production\n")
    sys.exit(1)
SECRET_KEY = _SECRET_KEY or "dummy-dev-only-key-not-for-production"
_PRODUCTION_REQUIRED = [
    "SECRET_KEY",
    "DATABASE_URL",
    "GOOGLE_CLIENT_ID",
    "GOOGLE_CLIENT_SECRET",
    "RAZORPAY_KEY_ID",
    "RAZORPAY_KEY_SECRET",
]
if not DEBUG and not _PRODUCTION_LIKE:
    missing = [k for k in _PRODUCTION_REQUIRED if not os.getenv(k)]
    if missing:
        sys.stderr.write(f"FATAL: Missing required env vars in production: {missing}\n")
        sys.exit(1)

ALLOWED_HOSTS = (
    os.getenv("ALLOWED_HOSTS", "").split(",")
    if os.getenv("ALLOWED_HOSTS")
    else (["localhost", "127.0.0.1"] if DEBUG else [])
)

# ── Sentry (production error tracking) ──
SENTRY_DSN = os.getenv("SENTRY_DSN", "")
if SENTRY_DSN:
    try:
        import sentry_sdk
        from sentry_sdk.integrations.django import DjangoIntegration
        from sentry_sdk.integrations.celery import CeleryIntegration
        from sentry_sdk.integrations.redis import RedisIntegration

        sentry_sdk.init(
            dsn=SENTRY_DSN,
            integrations=[
                DjangoIntegration(),
                CeleryIntegration(),
                RedisIntegration(),
            ],
            traces_sample_rate=float(os.getenv("SENTRY_TRACES_SAMPLE_RATE", "0.1")),
            send_default_pii=False,
            environment="production" if not DEBUG else "development",
        )
    except ImportError:
        pass

CSRF_TRUSTED_ORIGINS = (
    os.getenv("CSRF_TRUSTED_ORIGINS", "").split(",")
    if os.getenv("CSRF_TRUSTED_ORIGINS")
    else [
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:8002",
        "http://127.0.0.1:8002",
        "https://*.ngrok-free.app",
        "https://*.ngrok-free.dev",
        "https://*.ngrok.io",
        "https://*.trycloudflare.com",
        "https://app.sivround.com",
        "https://sivround.com",
    ]
)

# Render assigns a *.onrender.com hostname at deploy time and exposes it via
# RENDER_EXTERNAL_HOSTNAME — auto-trust it so a fresh deploy works without
# manually setting ALLOWED_HOSTS/CSRF_TRUSTED_ORIGINS first.
_RENDER_HOST = os.getenv("RENDER_EXTERNAL_HOSTNAME", "")
if _RENDER_HOST:
    ALLOWED_HOSTS.append(_RENDER_HOST)
    CSRF_TRUSTED_ORIGINS.append(f"https://{_RENDER_HOST}")

USE_L10N = False
USE_THOUSAND_SEPARATOR = False
USE_X_FORWARDED_HOST = True
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
# Celery settings — uses Redis in production, memory:// locally if Redis is down
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
CELERY_BROKER_URL = os.getenv("CELERY_BROKER_URL", REDIS_URL)
CELERY_RESULT_BACKEND = os.getenv("CELERY_RESULT_BACKEND", "redis://localhost:6379/1")
CELERY_TIMEZONE = os.getenv("TIMEZONE", "Asia/Kolkata")
CELERY_TASK_ALWAYS_EAGER = os.getenv("CELERY_TASK_ALWAYS_EAGER", "False") == "True"
# Exit tasks on their own queue + worker when CELERY_DEDICATED_EXIT_QUEUE=1 (C-4)
from trading_assistant.celery_routing import exit_task_routes as _exit_task_routes

CELERY_TASK_ROUTES = _exit_task_routes()

# ── Redis cache backend (L2 — persists across restarts, shared across workers) ──
CACHES = {
    "default": {
        "BACKEND": "django_redis.cache.RedisCache",
        "LOCATION": os.getenv("REDIS_URL", "redis://localhost:6379/2"),
        "OPTIONS": {
            "CLIENT_CLASS": "django_redis.client.DefaultClient",
            "SOCKET_CONNECT_TIMEOUT": 2,
            "SOCKET_TIMEOUT": 2,
            "IGNORE_EXCEPTIONS": True,  # fall back to None on Redis errors, never crash views
            "COMPRESSOR": "django_redis.compressors.zlib.ZlibCompressor",
        },
        "KEY_PREFIX": "ta",
        "TIMEOUT": 300,  # 5 min default — individual cache.set() calls override this
    }
}
# ── Market Data Provider config (broker-independent failover) ─────────────────
# The provider layer (optionchain.provider.py) selects which broker feed
# produces the canonical live ticks + option chain. These are INFRASTRUCTURE
# switches, not trading rules; changing them never changes signal/execution
# logic. Default order preserves legacy behaviour (Upstox first). Set
# MARKET_DATA_PRIMARY=ANGEL after Angel-side live validation to make Angel the
# primary feed. Values: "UPSTOX" | "ANGEL".
MARKET_DATA_PRIMARY = os.getenv("MARKET_DATA_PRIMARY", "UPSTOX").strip().upper()
MARKET_DATA_SECONDARY = os.getenv("MARKET_DATA_SECONDARY", "ANGEL").strip().upper()
# Health thresholds for provider failover/recovery (infrastructure tuning).
MARKET_DATA_STALE_TICK_SECONDS = int(os.getenv("MARKET_DATA_STALE_TICK_SECONDS", "30"))
MARKET_DATA_DEGRADE_AFTER_FAILS = int(os.getenv("MARKET_DATA_DEGRADE_AFTER_FAILS", "2"))
MARKET_DATA_FAIL_AFTER_FAILS = int(os.getenv("MARKET_DATA_FAIL_AFTER_FAILS", "3"))
MARKET_DATA_SWITCH_COOLDOWN_SECONDS = int(
    os.getenv("MARKET_DATA_SWITCH_COOLDOWN_SECONDS", "60")
)
MARKET_DATA_RECOVERY_WAIT_SECONDS = int(
    os.getenv("MARKET_DATA_RECOVERY_WAIT_SECONDS", "300")
)
# ── Option tape capture (CAI data-collection foundation) ─────────────────────
# The 1-minute option tape (traps.OISnapshot + traps.OrderFlowBar) is historical
# market memory governed by DATA_RETENTION_POLICY_2026-09-11 ("retained while
# required for historical-analysis functionality"). These knobs only tune how
# long the tape is kept and how stale a producer can be before the consumer
# declines to write — infrastructure switches, never signal/execution logic.
# RETAIN_OPTION_TAPE_DAYS replaces the old hardcoded 3-day cleanup cutoff. The
# CAI research window needs 10-20 sessions; 45 calendar days preserves far more
# while keeping the SQLite dev DB bounded.
RETAIN_OPTION_TAPE_DAYS = int(os.getenv("RETAIN_OPTION_TAPE_DAYS", "45"))
# TradeSignal history (accounts.cleanup_old_signals). Was a hardcoded 7 days:
# backtests, "30-day" signal stats and AutoTrade.signal_ref links all lost
# their source after a week (15 Oct 2026: 64 signals left, paper trades
# pointing at deleted ids). ~10 platform-wide signals a day — keep a year.
# 0 = never delete.
RETAIN_SIGNALS_DAYS = int(os.getenv("RETAIN_SIGNALS_DAYS", "365"))
# Producer freshness ceiling for tape consumers. The data_cache feed refreshes
# every ~15 s; a 180 s gap means the producer (Daphne) is down/stalled and any
# rows written from that stale cache would be fabricated market memory.
OPTION_TAPE_MAX_FEED_AGE_SECONDS = int(
    os.getenv("OPTION_TAPE_MAX_FEED_AGE_SECONDS", "180")
)
# cached_db: reads served from Redis, but sessions persist in the DB — a Redis
# restart/eviction no longer logs every user out (pure "cache" backend did).
SESSION_ENGINE = "django.contrib.sessions.backends.cached_db"
SESSION_CACHE_ALIAS = "default"
SESSION_COOKIE_AGE = 7 * 86400  # 7 days — shortened for trading platform security
SESSION_COOKIE_HTTPONLY = True  # Prevent JavaScript access to session cookie
SESSION_COOKIE_SECURE = not DEBUG  # Only transmit over HTTPS in production
CSRF_COOKIE_SECURE = not DEBUG  # Only transmit CSRF cookie over HTTPS in production
# Off: with cached_db this would write SQLite on every request; the 7-day
# absolute window makes sliding refresh unnecessary.
SESSION_SAVE_EVERY_REQUEST = False
# A cookie's Domain attribute must match the host actually serving the
# response, or browsers silently refuse to store it — session AND csrftoken
# both, so every login/register/PIN POST fails with "CSRF cookie not set"
# and there's no server-side error to point at it. The .sivround.com
# default only makes sense when we're actually serving that domain; a bare
# Render deploy (*.onrender.com, no custom domain attached) must fall back
# to a host-only cookie (None) instead.
SESSION_COOKIE_DOMAIN = (
    os.getenv("COOKIE_DOMAIN")
    or (None if DEBUG or _RENDER_HOST else ".sivround.com")
)
CSRF_COOKIE_DOMAIN = SESSION_COOKIE_DOMAIN
SESSION_COOKIE_SAMESITE = (
    "Lax"  # required for OAuth redirects: cookie sent on top-level GET
)

# ── HTTPS enforcement (production only) ─────────────────────────────────────
if not DEBUG:
    SECURE_SSL_REDIRECT = True
    SECURE_HSTS_SECONDS = 31536000  # 1 year
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True
    SECURE_CONTENT_TYPE_NOSNIFF = True
    SECURE_BROWSER_XSS_FILTER = True
    X_FRAME_OPTIONS = "DENY"  # Prevent clickjacking

CRONJOBS = [
    # generate daily plan at 09:05 AM Mon-Fri
    ("5 9 * * 1-5", "marketdata.views.generate_daily_plan"),
    # capture snapshot every 20 minutes Mon-Fri
    # django-crontab requires cron format with 5 fields, so use "*/20"
    (
        "*/20 * * * 1-5",
        "django.core.management.call_command('capture_market_snapshot')",
    ),
]


INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
    "dashboard",
    "marketdata",
    "optionchain",
    "sniper",
    "accounts",  # SaaS auth + subscriptions + signals
    "autotrade",  # Automated order execution engine
    "strategy",  # Strategy builder + condition engine + webhooks
    "portfolio",  # Portfolio P&L analytics
    "traps",  # Smart Money & Trap Detection for option buyers
    "copytrade",  # Copy Trading — follow verified traders
    "publicapi",  # Public REST API v1
    "mbie",  # Market Behavior & Intelligence Engine (Phases 1-6)
    "knowledge",  # Knowledge RAG (Phase 5)
    "cai",  # Continuous AI Improvement (CAI) — NVIDIA NIM + Ollama learning loop
    "jarvis",  # JARVIS operator interface (text) over deterministic CAI/TradeAssist tools
]

if importlib.util.find_spec("rest_framework") is not None:
    INSTALLED_APPS.append("rest_framework")
if importlib.util.find_spec("django_crontab") is not None:
    INSTALLED_APPS.append("django_crontab")
if importlib.util.find_spec("django_celery_beat") is not None:
    INSTALLED_APPS.append("django_celery_beat")
if importlib.util.find_spec("django_celery_results") is not None:
    INSTALLED_APPS.append("django_celery_results")
if importlib.util.find_spec("channels") is not None:
    INSTALLED_APPS.append("channels")

# ==========================================================
# Trade Plans Settings
# ==========================================================
TRADE_PLANS_ENABLED = True

# ==========================================================
# Volume Profile Intelligence Engine (VPIE)
# Independent module — set False to disable with zero impact
# on signals, CE/PE logic, or any existing functionality.
# ==========================================================
VPIE_ENABLED = True
TRADE_PLANS_MAX_LOTS = 10

# ==========================================================
# Institutional Execution Guard
# Set False to disable all execution safety tasks with zero
# impact on signal engine or paper-trade functionality.
# ==========================================================
EXECUTION_GUARD_ENABLED = True

# ==========================================================
# Institutional Market Structure Engine
# Set False to disable MSE endpoints and tasks with zero
# impact on existing signals, CE/PE logic, or APIs.
# ==========================================================
MSE_ENABLED = True

# ==========================================================
# Institutional Data Engine
# Set False to disable IDE endpoints and daily NSE participant
# download with zero impact on existing signals or CE/PE logic.
# ==========================================================
IDE_ENABLED = True

# ==========================================================
# Trade Readiness Engine
# Aggregates VPIE + MSE + IDE + VIX + PCR + OI + Momentum.
# Set False to disable TRE endpoints with zero impact on
# existing signal engine or CE/PE logic.
# ==========================================================
TRE_ENABLED = True

# ==========================================================
# Market Analyst AI
# Reads VPIE + MSE + IDE + TRE and calls Claude API (optional)
# for Bull Case / Bear Case / Most Likely Scenario.
# Set False to disable analyst endpoints entirely.
# If ANTHROPIC_API_KEY is blank, falls back to rule-based
# analysis automatically — no code change needed.
# ==========================================================
ANALYST_ENABLED = True
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
ANALYST_MODEL = "claude-haiku-4-5-20251001"

# AI provider chain: "nvidia" | "claude" | "gemini" | "openai" | "deepseek" | "rules".
# NVIDIA NIM is the default (OpenAI-compatible, build.nvidia.com — free key).
# Set GEMINI_API_KEY (or GOOGLE_AI_API_KEY) to enable the Gemini provider;
# the news/AI-studio endpoints fall back to rule-based analysis when no
# provider key is valid, so the UI keeps working without any key.
AI_PROVIDER = os.getenv("AI_PROVIDER", "nvidia")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", os.getenv("GOOGLE_AI_API_KEY", ""))
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.0-flash")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY", "")

# NVIDIA NIM (OpenAI-compatible endpoint at build.nvidia.com)
NVIDIA_API_KEY = os.getenv("NVIDIA_API_KEY", "")
NVIDIA_MODEL = os.getenv("NVIDIA_MODEL", "nvidia/nemotron-3-ultra-550b-a55b")
NVIDIA_BASE_URL = os.getenv("NVIDIA_BASE_URL", "https://integrate.api.nvidia.com/v1")

# ==========================================================
# AI Trading Analyst routing (intent-aware chat)
# Simple/definitional questions use the FAST model; analytical
# questions use the heavy model (NVIDIA Nemotron by default).
# If AI_FAST_PROVIDER is empty, glossary/greeting questions are
# answered deterministically (zero model calls) and other light
# questions reuse the main provider with a reduced context.
# ==========================================================
AI_FAST_PROVIDER = os.getenv("AI_FAST_PROVIDER", "")
AI_FAST_MODEL = os.getenv("AI_FAST_MODEL", "meta/llama-3.1-8b-instruct")
# Optional local lightweight model (OpenAI-compatible OLLAMA server).
OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434/v1")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "llama3.1:8b")
# Per-request model timeout (seconds). Streaming keeps going per-chunk.
AI_TIMEOUT = int(os.getenv("AI_TIMEOUT", "50"))
# SSE token streaming to the chat page (only used when the provider
# supports it; everything falls back to a single JSON reply).
AI_STREAM_ENABLED = os.getenv("AI_STREAM_ENABLED", "true").lower() == "true"

# ==========================================================
# Continuous AI Improvement (CAI) Platform
# Reads canonical trading facts, audits outcomes, detects missed
# opportunities, discovers recurring patterns, and converts them into
# findings -> action items -> backtests -> human-approved changes.
# Set CAI_ENABLED=False to disable ALL cai tasks/endpoints with zero
# impact on signals, execution, or any existing functionality.
# ==========================================================
CAI_ENABLED = os.getenv("CAI_ENABLED", "true").lower() == "true"

# Exit v2 (tighter post-T1 trail + protect-winner, autotrade/services/trailing_sl.py)
# runs on PAPER trades always; LIVE trades only when this is switched on.
EXIT_V2_LIVE = os.getenv("EXIT_V2_LIVE", "false").lower() == "true"
# Cross-engine pause after a loss (marketdata.secondary_signal_tasks.loss_cooldown_blocks):
# no new intraday signal on an index+side for LOSS_COOLDOWN_MIN after ANY engine's
# signal there lost. "shadow" only logs [LOSS-COOLDOWN] would-block lines; "on"
# blocks; "off" skips it. Shadow by default — 18 Oct review: 8 signals, too few.
LOSS_COOLDOWN_MODE = os.getenv("LOSS_COOLDOWN_MODE", "shadow").strip().lower()
LOSS_COOLDOWN_MIN = int(os.getenv("LOSS_COOLDOWN_MIN", "30"))
# Day-direction guard (marketdata.secondary_signal_tasks.day_direction_blocks):
# no intraday CE while spot is DAY_DIRECTION_GUARD_PCT % below today's open, no PE
# while that far above it. "on" blocks, "shadow" only logs, "off" skips.
# 20 Oct review: 10 counter-day signals 8–19 Oct → 0 wins, −106%.
DAY_DIRECTION_GUARD_MODE = os.getenv("DAY_DIRECTION_GUARD_MODE", "on").strip().lower()
DAY_DIRECTION_GUARD_PCT = float(os.getenv("DAY_DIRECTION_GUARD_PCT", "0.15"))
# Primary reasoning engine. "nvidia" (NIM) is default; "local" (Ollama)
# and "rules" (deterministic fallback) are supported.
CAI_PRIMARY_PROVIDER = os.getenv("CAI_PRIMARY_PROVIDER", "nvidia")
# Provider for the per-signal context shadow (marketdata.signal_context), which
# runs on the main Celery queue during market hours. "rules" skips the AI call.
# 20 Oct 2026: NVIDIA 38/72 calls succeeded (~57 s each, failures held 30 s),
# and its observations graded no more useful than the rules fallback.
SIGNAL_CONTEXT_PROVIDER = os.getenv("SIGNAL_CONTEXT_PROVIDER", "") or CAI_PRIMARY_PROVIDER
# NVIDIA headline triage (marketdata.news_llm). Off by default since NVIDIA was
# removed on 21 Oct 2026 (model 404, rate limits, worker-slot holds).
NEWS_LLM_ENABLED = os.getenv("NEWS_LLM_ENABLED", "false").lower() in ("true", "1", "yes")
# When the primary provider fails, "local" is tried, then rule-based.
CAI_ALLOW_LOCAL_FALLBACK = os.getenv("CAI_ALLOW_LOCAL_FALLBACK", "true").lower() == "true"
# Max findings a single audit run may auto-create (safety cap).
CAI_MAX_FINDINGS_PER_RUN = int(os.getenv("CAI_MAX_FINDINGS_PER_RUN", "10"))
# Timeout for AI reasoning calls (seconds). Generous — big model over big evidence.
# Measured 2026-10-01: ~31k-token audit prompt takes 59-65s on nemotron-3-ultra
# and needs >3000 output tokens; 90s timed out under load. Audits run in the
# background (16:10 beat / queued "Run now"), so nobody waits on this.
CAI_AI_TIMEOUT = int(os.getenv("CAI_AI_TIMEOUT", "180"))
CAI_AI_MAX_TOKENS = int(os.getenv("CAI_AI_MAX_TOKENS", "6000"))
# Deterministic backtest-validation tuning (validation bridge).
# Default window (days) used when a finding carries no explicit window.
CAI_VALIDATION_WINDOW_DAYS = int(os.getenv("CAI_VALIDATION_WINDOW_DAYS", "90"))
# Minimum backtest trade sample before an engine metrics verdict is trusted.
# Below this the comparison is "INCONCLUSIVE" — still handed to a human.
CAI_VALIDATION_MIN_TRADES = int(os.getenv("CAI_VALIDATION_MIN_TRADES", "10"))

# ==========================================================
# Live AI Shadow Intelligence (NVIDIA → Ollama → rules)
# SHADOW / ADVISORY ONLY — never part of execution authority.
#
# The live shadow observes market events (rapid moves, signal validity,
# position context) DURING market hours, analyses them with NVIDIA NIM
# (fallback: local Ollama, fallback: deterministic rules) and persists a
# LiveAIObservation row for the CAI post-market evaluation loop.
#
# It NEVER:
#   - places / cancels / modifies orders
#   - alters SL / target / TradeDecision / RiskBoundary
#   - activates or mutates AutoTrade
#   - reads broker tokens or secrets (those never enter evidence/prompts)
#
# Default is OFF (safe).  Trading, signals, execution and market data all
# work identically with the flag off.  Licensed under the SHADOW mode only.
# ==========================================================
LIVE_AI_SHADOW_ENABLED = os.getenv("LIVE_AI_SHADOW_ENABLED", "false").lower() == "true"
# Per-call AI timeout for shadow observations (seconds).
LIVE_AI_SHADOW_TIMEOUT = int(os.getenv("LIVE_AI_SHADOW_TIMEOUT", "30"))
# Maximum serialized bytes of the canonical evidence bundle sent to the LLM
# (cost control — we never push a raw option chain).
LIVE_AI_SHADOW_EVIDENCE_MAX_BYTES = int(os.getenv("LIVE_AI_SHADOW_EVIDENCE_MAX_BYTES", "14000"))
# Maximum shadow observations persisted per index per hour (blast-radius cap).
LIVE_AI_SHADOW_MAX_PER_INDEX_HOUR = int(os.getenv("LIVE_AI_SHADOW_MAX_PER_INDEX_HOUR", "12"))

# ==========================================================
# SIGNAL CONTEXT INTELLIGENCE (SHADOW)
# ==========================================================
# Evidence-driven evaluation of whether current market context supports a
# candidate TradeSignal.  SHADOW-ONLY: it records what it WOULD classify and
# a policy_result, but it NEVER gates, blocks, accelerates, or mutates any
# signal, decision, or execution.  Trading, signals, AutoTrade and market
# data work identically with the flag on or off.  Requires the signal-context
# module to be reachable; the deterministic rules fallback is always present.
SIGNAL_CONTEXT_SHADOW_ENABLED = os.getenv("SIGNAL_CONTEXT_SHADOW_ENABLED", "false").lower() == "true"
# FastExec LIMIT-BUY bracket for REAL money (WS zone-touch / FastAPI / algos).
# Off: it places full-qty SL + target SELLs before the BUY fills (net-short risk).
# Per-user risk defaults. A user's own daily profit goal / loss limit overrides
# these; "Reset to system" on the Trader Profile page restores them.
# Default daily goal is 0 = none: trades simply exit at each signal's own
# T1/T2 and stop loss. A user's own goal adds a rupee cap on top of that.
AUTOTRADE_DEFAULT_DAILY_TARGET = int(os.getenv("AUTOTRADE_DEFAULT_DAILY_TARGET", "0"))
AUTOTRADE_DEFAULT_DAILY_LOSS = int(os.getenv("AUTOTRADE_DEFAULT_DAILY_LOSS", "3000"))
AUTOTRADE_FAST_LIVE_BRACKET = os.getenv("AUTOTRADE_FAST_LIVE_BRACKET", "false").lower() == "true"
# :doc-only: no canonical signal-gating policy is installed yet.  Until one is
# deliberately designed and validated, every signal-context evaluation reports
# policy_result=NO_DECISION and records the evidence for future validation.
SIGNAL_CONTEXT_POLICY_REQUIRED = True

# ==========================================================
# News AI Intelligence (INFORMATIONAL ONLY)
# Reads a stored English news article, asks the NVIDIA NIM model for a
# short plain-language summary, a controlled category / market-relevance /
# market-impact classification and a "why it matters" explanation, and
# renders it on the existing News page.
#
# It is an EXPLANATION layer, NOT a signal engine.  It:
#   - never creates or mutates a TradeSignal
#   - never touches AutoTrade, broker execution, SmartAlert or copy trading
#   - never reads a broker token or any credential
#   - never returns a trade instruction (buy/sell/entry/stop/target)
#
# When NVIDIA is unreachable the news pipeline is completely unaffected:
# analysis is simply marked FAILED and the article still lists normally.
# ==========================================================
# Global kill switch.  False = the layer is a complete no-op (no dispatch,
# no provider call, no writes) and the News page shows "AI analysis unavailable".
NEWS_AI_ENABLED = os.getenv("NEWS_AI_ENABLED", "true").lower() == "true"
# Provider adapter: "nvidia" uses the shared mbie.ai gateway (NVIDIA NIM).
NEWS_AI_PROVIDER = os.getenv("NEWS_AI_PROVIDER", "nvidia")
# Model id. Overridable without touching business logic; the fast Nemotron
# model is the default because the default NVIDIA_MODEL is a very slow
# reasoning model that times out on short article batches.
NEWS_AI_MODEL = os.getenv("NEWS_AI_MODEL", "nvidia/nemotron-3-super-120b-a12b")
# Per-call provider timeout (seconds).
# Measured 2026-10-01: nemotron-3-super answers in 9-17s but its slow tail
# crossed 45s — 381 FAILED briefings in two days, zero completed.
NEWS_AI_TIMEOUT = int(os.getenv("NEWS_AI_TIMEOUT", "90"))
# Reasoning model spends ~580-680 tokens thinking before the JSON; 700 cut
# the answer off ("no parsable JSON object in response").
NEWS_AI_MAX_TOKENS = int(os.getenv("NEWS_AI_MAX_TOKENS", "1500"))
# Articles analysed per background run (cost / rate-limit cap).
NEWS_AI_BATCH_SIZE = int(os.getenv("NEWS_AI_BATCH_SIZE", "6"))
# Only articles seen within this many hours are analysed.
NEWS_AI_LOOKBACK_H = int(os.getenv("NEWS_AI_LOOKBACK_H", "72"))
# Bounded retry: an article is attempted at most this many times before it is
# parked as SKIPPED. Prevents infinite retry loops when NVIDIA is misconfigured.
NEWS_AI_MAX_ATTEMPTS = int(os.getenv("NEWS_AI_MAX_ATTEMPTS", "3"))

NEWS_API_KEY = os.getenv("NEWS_API_KEY", "")


MIDDLEWARE = [
    "trading_assistant.middleware.NgrokMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "accounts.middleware.SingleSessionMiddleware",
    "accounts.middleware.DemoUserMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

X_FRAME_OPTIONS = "DENY"  # Prevent clickjacking

ROOT_URLCONF = "trading_assistant.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "marketdata.context_processors.market_session",
                "marketdata.context_processors.upstox_status",
                "marketdata.context_processors.risk_agreement",
                "marketdata.context_processors.live_ai_shadow",
                "marketdata.context_processors.header_ticker",
                "marketdata.context_processors.header_global",
                "marketdata.context_processors.news_counts",
                "marketdata.context_processors.demo_user",
                "accounts.context_processors.site_prices",
                "accounts.context_processors.account_trade_mode",
            ],
        },
    },
]
ASGI_APPLICATION = "trading_assistant.asgi.application"

CHANNEL_LAYERS = {
    "default": {
        "BACKEND": "channels_redis.core.RedisChannelLayer",
        "CONFIG": {
            "hosts": (
                [REDIS_URL]
                if REDIS_URL.startswith("redis://")
                else [("127.0.0.1", 6379)]
            ),
        },
    },
}
WSGI_APPLICATION = "trading_assistant.wsgi.application"

try:
    import dj_database_url
except Exception:
    dj_database_url = None

if dj_database_url:
    DATABASES = {
        "default": dj_database_url.config(
            default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}",
            # 0 = close at the end of each request. Under Daphne (ASGI) every
            # request runs in a fresh thread, so a persistent connection is
            # never reused and lingers until GC: a burst exhausted PostgreSQL
            # (prod, 24 Oct 18:01 IST; reproduced locally — peak 99 vs 29 with
            # 0 plus asgi_limits; Django ticket #33497).
            conn_max_age=int(os.getenv("DB_CONN_MAX_AGE", "0")),
            conn_health_checks=True,
        )
    }
    # Refuse SQLite in production (skip when PRODUCTION_LIKE simulates production locally)
    if not DEBUG and not _PRODUCTION_LIKE and "sqlite" in DATABASES["default"]["ENGINE"]:
        sys.stderr.write(
            "FATAL: SQLite is not supported in production. Set DATABASE_URL to a PostgreSQL connection string.\n"
        )
        sys.exit(1)
else:
    if not DEBUG:
        sys.stderr.write(
            "FATAL: dj_database_url not installed and DEBUG=False. Cannot configure production database.\n"
        )
        sys.exit(1)
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.sqlite3",
        }
    }

# SQLite WAL mode + busy timeout — fixes "database is locked" under concurrent Celery + Daphne
if "sqlite" in DATABASES["default"].get("ENGINE", ""):
    DATABASES["default"].setdefault("OPTIONS", {})["timeout"] = 30

from django.db.backends.signals import connection_created


def _set_sqlite_wal(sender, connection, **kwargs):
    if connection.vendor == "sqlite":
        connection.cursor().execute("PRAGMA journal_mode=WAL;")
        connection.cursor().execute("PRAGMA synchronous=NORMAL;")
        connection.cursor().execute("PRAGMA busy_timeout=30000;")


connection_created.connect(_set_sqlite_wal)

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 8}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# ── SaaS credentials (MUST be set in .env or environment) ──────────────────
GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID")
GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET")
SITE_URL = os.getenv("SITE_URL", "https://sivround.com")
# Google's OAuth redirect must exactly match what's registered in Google
# Console. Production intentionally funnels every host (sivround.com,
# ngrok, mobile in-app browsers) through one canonical registered callback
# — app.sivround.com — rather than needing every environment registered
# separately (see accounts/views.py google_login_redirect). A standalone
# deploy that isn't sivround.com (e.g. Render) needs its own callback
# instead, since it'll never receive Google's redirect to that domain.
GOOGLE_OAUTH_REDIRECT_URI = os.getenv("GOOGLE_OAUTH_REDIRECT_URI") or (
    f"https://{_RENDER_HOST}/auth/google/callback"
    if _RENDER_HOST
    else "https://app.sivround.com/auth/google/callback"
)
RAZORPAY_KEY_ID = os.getenv("RAZORPAY_KEY_ID")
RAZORPAY_KEY_SECRET = os.getenv("RAZORPAY_KEY_SECRET")
RAZORPAY_WEBHOOK_SECRET = os.getenv("RAZORPAY_WEBHOOK_SECRET")
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")

# django-ratelimit: use the default Redis cache for rate-limit counters
RATELIMIT_USE_CACHE = "default"
RATELIMIT_FAIL_OPEN = True  # if Redis is down, let requests through (don't block trading)


# ── Email (SMTP) ────────────────────────────────────────────────────────────
EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
EMAIL_HOST = os.getenv("SMTP_HOST", "smtp.gmail.com")
EMAIL_PORT = int(os.getenv("SMTP_PORT", "587"))
EMAIL_USE_TLS = os.getenv("SMTP_USE_TLS", "True") == "True"
EMAIL_HOST_USER = os.getenv("SMTP_USER")
EMAIL_HOST_PASSWORD = os.getenv("SMTP_PASSWORD")
DEFAULT_FROM_EMAIL = EMAIL_HOST_USER or "noreply@tradeassist.app"

# ── Auth ────────────────────────────────────────────────────────────────────
LOGIN_URL = "/login/"
LOGIN_REDIRECT_URL = "/signals/"
LOGOUT_REDIRECT_URL = "/login/"

# ── Celery Beat schedule (signal engine) ────────────────────────────────────
from celery.schedules import crontab

CELERY_BEAT_SCHEDULE = {
    # News intelligence prewarm — every 3 min (news cache TTL is 4 min), so
    # /marketdata/news/ page loads always hit warm cache (RSS fetch is ~12s,
    # ten feeds fetched concurrently).
    # India VIX daily close → VIXIndicator (risk checks, night plan, safety
    # score read it; it was empty until 2026-10-16).
    "sync-vix-closes": {
        "task": "marketdata.sync_vix_closes",
        "schedule": crontab(hour=15, minute=50, day_of_week="mon-fri"),
    },
    "refresh-news-engine": {
        "task": "marketdata.refresh_news_engine",
        "schedule": crontab(minute="*/3"),
    },
    # Store Telugu (NEWS_AI_PRETRANSLATE_LANGS) for relevant stories whose
    # on-arrival translation failed — every 10 min, capped per run.
    "pretranslate-news-sweep": {
        "task": "marketdata.pretranslate_news_sweep",
        "schedule": crontab(minute="*/10"),
    },
    # Signal generation — every 5 min during market hours Mon–Fri
    # 9:30–9:55 AM: match the signal engine's 9:30 hard gate and allow the
    # opening range to settle before using live premiums.
    "generate-trade-signals-morning": {
        "task": "accounts.generate_trade_signals",
        "schedule": crontab(
            minute="30,35,40,45,50,55", hour="9", day_of_week="1-5"
        ),
    },
    # 10:00 AM – 2:55 PM: every 5 min
    "generate-trade-signals-daytime": {
        "task": "accounts.generate_trade_signals",
        "schedule": crontab(minute="*/5", hour="10,11,12,13,14", day_of_week="1-5"),
    },
    # 3:00–3:25 PM: last few slots before 3:30 PM close
    "generate-trade-signals-closing": {
        "task": "accounts.generate_trade_signals",
        "schedule": crontab(minute="0,5,10,15,20,25", hour="15", day_of_week="1-5"),
    },
    # Morning briefing — 9:00 AM IST (before market open)
    "morning-email-digest": {
        "task": "accounts.morning_email_digest",
        "schedule": crontab(minute=0, hour=9, day_of_week="1-5"),
    },
    # Upstox auth check — 9:00 AM IST, Telegram alert if not connected
    "check-upstox-auth-morning": {
        "task": "accounts.check_upstox_auth",
        "schedule": crontab(minute=0, hour=9, day_of_week="1-5"),
    },
    # Second check at 9:10 AM in case user missed first alert
    "check-upstox-auth-followup": {
        "task": "accounts.check_upstox_auth",
        "schedule": crontab(minute=10, hour=9, day_of_week="1-5"),
    },
    # Big-move watchdog — every minute during market hours. Detects sharp
    # index moves (≥0.35% in ≤15 min) between the 5-min signal beats and
    # fires generate_trade_signals(rapid=True). Jul 8's -1.56% slide produced
    # zero signals because nothing watched the tape between beats.
    "big-move-watchdog": {
        "task": "marketdata.big_move_watchdog",
        "schedule": crontab(minute="*", hour="9-15", day_of_week="1-5"),
    },
    # Outcome resolution — 3:35 PM IST (after market close + auction)
    "resolve-signal-outcomes": {
        "task": "accounts.resolve_signal_outcomes",
        "schedule": crontab(minute=45, hour=15, day_of_week="1-5"),
    },
    # Copy trade resolution — 3:37 PM IST (2 min after signal resolution)
    "resolve-copied-trades": {
        "task": "copytrade.resolve_copied_trades",
        "schedule": crontab(minute=47, hour=15, day_of_week="1-5"),
    },
    # Live intraday signal outcome tracking — every 5 min, 9:15 AM–3:30 PM, Mon–Fri
    "track-live-signal-outcomes": {
        "task": "accounts.track_live_signal_outcomes",
        "schedule": crontab(
            minute="*/5", hour="9,10,11,12,13,14,15", day_of_week="1-5"
        ),
    },
    # Daily cleanup — 4:00 PM IST, Mon–Fri (keep RETAIN_SIGNALS_DAYS, default 365)
    "cleanup-old-signals-daily": {
        "task": "accounts.cleanup_old_signals",
        "schedule": crontab(minute=0, hour=16, day_of_week="1-5"),
    },
    # Night holding plan alert — 3:00 PM IST, Mon–Fri
    "night-plan-alert-3pm": {
        "task": "accounts.night_plan_alert",
        "schedule": crontab(minute=0, hour=15, day_of_week="1-5"),
    },
    # Night plan outcome resolution — 5:00 PM IST Mon–Fri (yfinance daily data
    # for today is available by then; keeps NightPlanLog track record fresh)
    # Telugu market digest (NVIDIA) — once per slot, never regenerated
    "news-digest-pre-market": {
        "task": "marketdata.generate_news_digest",
        "schedule": crontab(minute=45, hour=8, day_of_week="1-5"),
    },
    "news-digest-midday": {
        "task": "marketdata.generate_news_digest",
        "schedule": crontab(minute=30, hour=12, day_of_week="1-5"),
    },
    "news-digest-post-market": {
        "task": "marketdata.generate_news_digest",
        "schedule": crontab(minute=0, hour=16, day_of_week="1-5"),
    },
    "resolve-night-plans": {
        "task": "marketdata.resolve_night_plans",
        "schedule": crontab(minute=0, hour=17, day_of_week="1-5"),
    },
    # FII/DII data refresh — 4:15 PM IST, Mon–Fri (after market close, data available by ~4 PM)
    "refresh-fii-dii-daily": {
        "task": "marketdata.tasks.refresh_fii_dii",
        "schedule": crontab(minute=15, hour=16, day_of_week="1-5"),
    },
    # Morning catch-up before the open (idempotent update_or_create): the 4:15
    # PM run missed 7 & 8 Oct 2026, leaving the War Room "FII+DII flow" check
    # on 6 Oct data (+2128 Cr) while FIIs sold 12,943 Cr on 8 Oct.
    # One-month paper test of all pre-built algos (PAPER_ALGO_TEST below):
    # stops them after the close on the end date; no-op before that.
    "end-paper-algo-test": {
        "task": "autotrade.end_paper_algo_test",
        "schedule": crontab(minute=0, hour=16, day_of_week="1-5"),
    },
    "refresh-fii-dii-morning": {
        "task": "marketdata.tasks.refresh_fii_dii",
        "schedule": crontab(minute=40, hour=8, day_of_week="1-5"),
    },
    # NSE BHAV copy download — 4:30 PM IST, Mon–Fri (after market close + bhavcopy publish delay)
    # Price-action SHADOW test: records what the engine would signal, trades nothing.
    "price-action-shadow-scan": {
        "task": "marketdata.price_action_shadow_scan",
        "schedule": crontab(minute="*/5", hour="9-14", day_of_week="1-5"),
    },
    "price-action-shadow-resolve": {
        "task": "marketdata.price_action_shadow_resolve",
        "schedule": crontab(minute=50, hour=15, day_of_week="1-5"),
    },
    "price-action-shadow-resolve-morning": {
        "task": "marketdata.price_action_shadow_resolve",
        "schedule": crontab(minute=20, hour=8, day_of_week="1-5"),
    },
    # Official exchange holiday calendar (Upstox) — before the 08:45 jobs
    "refresh-market-holidays": {
        "task": "marketdata.refresh_market_holidays",
        "schedule": crontab(minute=15, hour=8),
    },
    "download-nse-bhav-daily": {
        "task": "marketdata.tasks.download_nse_bhav",
        "schedule": crontab(minute=30, hour=16, day_of_week="1-5"),
    },
    # Liveness key for the external cron health check (deploy/healthcheck.sh)
    "beat-heartbeat": {
        "task": "marketdata.beat_heartbeat",
        "schedule": crontab(minute="*"),
    },
    # News page open-outlook track record: log the pre-open call, grade it after the open
    "open-outlook-log": {
        "task": "marketdata.open_outlook_log",
        "schedule": crontab(minute=10, hour=9, day_of_week="1-5"),
    },
    "open-outlook-grade": {
        "task": "marketdata.open_outlook_grade",
        "schedule": crontab(minute=20, hour=10, day_of_week="1-5"),
    },
    # Weekly signal quality report — Sunday 7 AM (read-only, logs/signal_quality/)
    "weekly-signal-quality-report": {
        "task": "accounts.signal_quality_report_weekly",
        "schedule": crontab(minute=0, hour=7, day_of_week="0"),
    },
    # Weekly backtest refresh — Sunday 6 AM (uses latest BHAV data)
    "weekly-backtest-refresh": {
        "task": "marketdata.tasks.run_all_backtests",
        "schedule": crontab(minute=0, hour=6, day_of_week="0"),
    },
    # End-of-day report — 3:45 PM IST, Mon–Fri
    # Account-sharing watch: flags paid accounts used by several people (owner Telegram)
    "sharing-watch-daily": {
        "task": "accounts.sharing_watch",
        "schedule": crontab(minute=30, hour=20),
    },
    "eod-daily-report": {
        "task": "accounts.eod_report",
        "schedule": crontab(minute=50, hour=15, day_of_week="1-5"),
    },
    # AI EOD narrative summary — 3:50 PM IST, Mon–Fri (Pro subscribers only)
    "ai-eod-summary": {
        "task": "accounts.ai_eod_summary",
        "schedule": crontab(minute=55, hour=15, day_of_week="1-5"),
    },
    # Alert monitoring — every 2 min, Mon–Fri 9:15 AM–3:30 PM
    "monitor-alerts-every-2min": {
        "task": "accounts.monitor_trade_alerts",
        "schedule": crontab(minute="*/2", hour="9-15", day_of_week="1-5"),
    },
    # ── AutoTrade tasks ──────────────────────────────────────────────────────
    # Position monitor — every 60s during market hours (SL/target check)
    "autotrade-monitor-positions": {
        "task": "autotrade.monitor_positions",
        "schedule": crontab(minute="*", hour="9-15", day_of_week="1-5"),
    },
    # Fast SL / target / trail check — every 1 s (task exits outside market hours)
    "autotrade-fast-exit-check": {
        "task": "autotrade.fast_exit_check",
        "schedule": 1.0,
        "options": {"expires": 2},
    },
    # Position guardian — read-only Telegram warnings for Upstox positions
    # (no stop-loss / premium −30%/−50% / day loss limit). Exact 09:15–15:30
    # window + NSE holidays checked inside the task. Never places orders.
    "autotrade-position-guardian": {
        "task": "autotrade.position_guardian",
        "schedule": crontab(minute="*", hour="9-15", day_of_week="1-5"),
        "options": {"expires": 50},
    },
    # ── Realtime AI plane (Phase 7) ──────────────────────────────────────────
    # Humanized realtime insight — every 60s during market hours. The task
    # re-uses the Phase 2 material-change assessment as its ONLY generation
    # trigger, so a bare price tick never reaches the LLM. Intelligence plane
    # only — never touches ticks/WS/signals/execution.
    "mbie-realtime-ai-sweep": {
        "task": "mbie.realtime_ai_sweep",
        "schedule": crontab(minute="*", hour="9-15", day_of_week="1-5"),
    },
    # MBIE trap-episode writer — every 15 min. Converts any TrapSignal that has
    # no TrapEpisode into a deterministic episode. This is the production writer
    # the reader at langgraph_orchestration/graph.py::retrieve_trap_evidence
    # depends on; without it the trap surface is always empty. Idempotent,
    # derived-data only, never touches execution.
    "mbie-build-trap-episodes": {
        "task": "mbie.build_trap_episodes",
        "schedule": crontab(minute="*/15", hour="9-16", day_of_week="1-5"),
    },
    # MBIE research shadow sweep is intentionally NOT scheduled here.  Research and
    # shadow processing must not run automatically: the task
    # ``mbie.research_shadow_sweep`` exists and is fully functional, but it is
    # operator-invoked only, so no surprise DB writes and no surprise compute
    # cost during market hours.  Run it deliberately with:
    #     manage.py shell -c "from mbie.tasks import research_shadow_sweep_task; \
    #         research_shadow_sweep_task.apply().get()"
    # It remains double-gated: market hours plus MBIE_RESEARCH_SHADOW_ENABLED, and
    # it is evidence-only (status=PENDING, no outcome, no order path).
    # Live AI Shadow scan — every 60s during market hours. Detects meaningful
    # market events (rapid moves, signal-validity change, position-context)
    # deterministically and analyses ONLY those via NVIDIA → Ollama → rules.
    # SHADOW/ADVISORY ONLY. No-ops unless LIVE_AI_SHADOW_ENABLED=true and the
    # page/trading path never waits on it (task is async, isolated).
    "live-ai-shadow-scan": {
        "task": "marketdata.live_ai_shadow_scan",
        "schedule": crontab(minute="*", hour="9-15", day_of_week="1-5"),
    },
    # Sniper levels feed the signal engine's confidence score (up to 25/100
    # pts) — computed on schedule so the algo never depends on someone
    # opening /sniper/dashboard/ to populate today's row.
    "sniper-compute-levels": {
        "task": "sniper.compute_levels",
        "schedule": crontab(minute="*/15", hour="9-15", day_of_week="1-5"),
    },
    # Intraday Sniper — captures the reference just after the 09:20 first-5-min
    # candle closes (idempotent), then advances the focus/confirm state machine
    # every minute so the signal fires even with no viewer. No new signal after
    # 14:30 (spec). Signal-only — never places orders.
    "intraday-sniper-refresh": {
        "task": "sniper.intraday_refresh",
        "schedule": crontab(minute="*", hour="9-14", day_of_week="1-5"),
    },
    # Secondary signal engines (SCALP/VP/SM/NIGHTPLAN/HARMONICS) — persisted
    # on schedule so signals exist even when nobody has the war room open.
    "generate-secondary-signals": {
        "task": "marketdata.generate_secondary_signals",
        "schedule": crontab(minute="*/5", hour="9-15", day_of_week="1-5"),
    },
    # Pipeline health watchdog — Telegram-alerts the owner when the feed,
    # Upstox token, monitor/secondary tasks or system cron silently die.
    "pipeline-watchdog": {
        "task": "marketdata.pipeline_watchdog",
        "schedule": crontab(minute="*/10", hour="9-15", day_of_week="1-5"),
    },
    # 8:50 AM: verify every LIVE user can actually trade today (tokens die
    # nightly; subscriptions lapse) — notify them BEFORE the open.
    "check-live-readiness": {
        "task": "autotrade.check_live_readiness",
        "schedule": crontab(minute=50, hour=8, day_of_week="1-5"),
    },
    # Vault performance from real closed live trades only (fakes purged
    # 2026-07-03; stats publish at >= 10 samples per algo)
    "refresh-vault-live-stats": {
        "task": "autotrade.refresh_vault_live_stats",
        "schedule": crontab(minute=10, hour=16, day_of_week="1-5"),
    },
    # EOD close all open positions at 3:24 PM — strictly before Upstox's
    # ~3:25 PM F&O auto square-off (a hard safety invariant; running at 3:25
    # would fail tests/test_live_safety_gates.py and risk a naked short).
    # Users with carry_forward on, or who cancelled the 10-second close popup
    # (3:23:50), are skipped; an expiring NRML option is still force-closed.
    "autotrade-eod-close": {
        "task": "autotrade.eod_close_all",
        "schedule": crontab(minute=24, hour=15, day_of_week="1-5"),
    },
    # Phase 5: ML feature weight retraining — every Sunday at 7 AM
    "autotrade-retrain-ml-weights": {
        "task": "autotrade.retrain_ml_weights",
        "schedule": crontab(minute=0, hour=7, day_of_week="0"),
    },
    # Phase 6: Portfolio risk snapshot — every 30 min during market hours + EOD
    "autotrade-risk-snapshot": {
        "task": "autotrade.refresh_risk_snapshot",
        "schedule": crontab(minute="*/30", hour="9-16", day_of_week="1-5"),
    },
    # Phase 7: Multi-instrument scalp scanner — every 5 min during market hours
    "autotrade-scalp-scan": {
        "task": "autotrade.run_scalp_scan",
        "schedule": crontab(minute="*/5", hour="9-15", day_of_week="1-5"),
    },
    # Phase 7: Smart alert engine — every 2 min during market hours
    "autotrade-smart-alerts": {
        "task": "autotrade.check_smart_alerts",
        "schedule": crontab(minute="*/2", hour="9-15", day_of_week="1-5"),
    },
    # Phase 7: Reset API key daily quotas at midnight
    "autotrade-reset-api-quotas": {
        "task": "autotrade.reset_api_key_quotas",
        "schedule": crontab(minute=1, hour=0),
    },
    # Refresh Upstox instrument cache at 8:45 AM daily
    "autotrade-refresh-instruments": {
        "task": "autotrade.refresh_instruments",
        "schedule": crontab(minute=45, hour=8, day_of_week="1-5"),
    },
    # Push live P&L position updates via WebSocket — every 30s during market hours
    "autotrade-push-position-updates": {
        "task": "autotrade.push_position_updates",
        "schedule": crontab(minute="*", hour="9-15", day_of_week="1-5"),
    },
    # Auto-resume PAUSED deployments each morning at 9:10 AM
    "autotrade-auto-resume-paused": {
        "task": "autotrade.auto_resume_paused",
        "schedule": crontab(minute=10, hour=9, day_of_week="1-5"),
    },
    # Daily P&L snapshot at 3:45 PM (after resolve_signal_outcomes)
    "autotrade-daily-pnl-snapshot": {
        "task": "autotrade.daily_pnl_snapshot",
        "schedule": crontab(minute=50, hour=15, day_of_week="1-5"),
    },
    # Refresh live margins every 30 min during market hours
    "autotrade-refresh-live-margins": {
        "task": "autotrade.refresh_live_margins",
        "schedule": crontab(minute="*/30", hour="9-15", day_of_week="1-5"),
    },
    # Signal orchestrator — every 2 min (handles live confidence, health, WS broadcast)
    "signal-orchestrator-every-2min": {
        "task": "accounts.signal_orchestrator",
        "schedule": crontab(minute="*/2", hour="9-15", day_of_week="1-5"),
    },
    # ── Pre-Built Algo Engine ────────────────────────────────────────────────
    # Check deployed algos for entry/exit — every 5 min during market hours
    "algo-engine-every-5min": {
        "task": "strategy.run_algo_engine",
        "schedule": crontab(minute="*/5", hour="9-15", day_of_week="1-5"),
    },
    # Reset today_pnl for all deployments at 9:00 AM
    "algo-reset-today-pnl": {
        "task": "strategy.reset_algo_today_pnl",
        "schedule": crontab(minute=0, hour=9, day_of_week="1-5"),
    },
    # ── News Intelligence ────────────────────────────────────────────────────
    # Fetch market news from RSS feeds — every 3 min during market hours + premarket,
    # offset by 1 min from the prewarm so the two force-fetches never overlap.
    "fetch-market-news-every-5min": {
        "task": "marketdata.tasks.fetch_market_news",
        "schedule": crontab(minute="1-58/3", hour="8-16", day_of_week="1-5"),
    },
    # Evening news fetch (post-market, global events) — every 30 min 4-8 PM
    "fetch-market-news-evening": {
        "task": "marketdata.tasks.fetch_market_news",
        "schedule": crontab(minute="0,30", hour="16,17,18,19,20", day_of_week="1-5"),
    },
    # ── Stock F&O Screener ───────────────────────────────────────────────────
    # Scan 50 F&O stocks for signals — every 30 min during market hours
    "stock-screener-scan-market-hours": {
        "task": "marketdata.tasks.run_stock_screener_scan",
        "schedule": crontab(
            minute="0,30", hour="9,10,11,12,13,14,15", day_of_week="1-5"
        ),
    },
    # Pre-market scan — 9:00 AM (overnight gap setup)
    "stock-screener-premarket": {
        "task": "marketdata.tasks.run_stock_screener_scan",
        "schedule": crontab(minute=0, hour=9, day_of_week="1-5"),
    },
    # EOD stock signal outcome resolution — 4:00 PM
    "stock-signal-resolve-eod": {
        "task": "marketdata.tasks.resolve_stock_signal_outcomes",
        "schedule": crontab(minute=0, hour=16, day_of_week="1-5"),
    },
    # ── Execution Guard tasks (feature-flag-gated at runtime inside each task) ─
    # Verify broker fills for every unconfirmed live order
    "autotrade-verify-fills": {
        "task": "autotrade.verify_pending_fills",
        "schedule": crontab(minute="*/1", hour="9-15", day_of_week="1-5"),
    },
    # Reconcile broker positions vs DB every 2 min
    "autotrade-reconcile-positions": {
        "task": "autotrade.reconcile_positions",
        "schedule": crontab(minute="*/2", hour="9-15", day_of_week="1-5"),
    },
    # Verify + recreate SL orders every 2 min
    "autotrade-protect-sl": {
        "task": "autotrade.protect_sl_orders",
        "schedule": crontab(minute="*/2", hour="9-15", day_of_week="1-5"),
    },
    # Health probes + circuit breaker management every 1 min
    "autotrade-circuit-breakers": {
        "task": "autotrade.check_circuit_breakers",
        "schedule": crontab(minute="*/1", hour="8-16", day_of_week="1-5"),
    },
    # ── VPIE tasks (feature-flag-gated at runtime inside each task) ─────────
    # Reset Redis accumulators at market open
    "vpie-reset-session-morning": {
        "task": "marketdata.vpie_reset_session",
        "schedule": crontab(minute=15, hour=9, day_of_week="1-5"),
    },
    # Safety-net prune of rolling-window ZSET entries (every 5 min)
    "vpie-cleanup-ticks": {
        "task": "marketdata.vpie_cleanup_ticks",
        "schedule": crontab(minute="*/5", hour="9-16", day_of_week="1-5"),
    },
    # ── MSE tasks (feature-flag-gated at runtime inside each task) ────────
    # Capture opening range from first 15 min candles (9:15-9:30 AM)
    "mse-capture-opening-range": {
        "task": "marketdata.mse_capture_opening_range",
        "schedule": crontab(minute="15,20,25,30", hour="9", day_of_week="1-5"),
    },
    # Keep MSE result cache warm every 3 minutes during market hours
    "mse-warmup-cache": {
        "task": "marketdata.mse_warmup_cache",
        "schedule": crontab(minute="*/3", hour="9-15", day_of_week="1-5"),
    },
    # ── IDE tasks (feature-flag-gated at runtime inside each task) ────────
    # Download NSE participant OI CSV at 5:30 PM (NSE publishes ~5:00 PM)
    "ide-download-participant-data": {
        "task": "marketdata.ide_download_participant_data",
        "schedule": crontab(minute="30", hour="17", day_of_week="1-5"),
    },
    # Keep IDE result cache warm every 5 minutes during market hours
    "ide-warmup-cache": {
        "task": "marketdata.ide_warmup_cache",
        "schedule": crontab(minute="*/5", hour="9-15", day_of_week="1-5"),
    },
    # ── TRE tasks (feature-flag-gated at runtime inside each task) ────────
    # Trade Readiness Engine aggregates VPIE + MSE + IDE (all already cached)
    # Very lightweight — just calls get_*_result() on 3 cached engines
    "tre-warmup-cache": {
        "task": "marketdata.tre_warmup_cache",
        "schedule": crontab(minute="*/2", hour="9-15", day_of_week="1-5"),
    },
    # ── Market Analyst AI tasks ───────────────────────────────────────────
    # Morning brief at 9:20 AM — first analysis once price action is visible
    "analyst-morning-brief": {
        "task": "marketdata.analyst_morning_brief",
        "schedule": crontab(minute="20", hour="9", day_of_week="1-5"),
    },
    # Refresh analyst cache every 10 minutes during market hours
    "analyst-warmup-cache": {
        "task": "marketdata.analyst_warmup_cache",
        "schedule": crontab(minute="*/10", hour="9-15", day_of_week="1-5"),
    },
    # DB backup — 11 PM IST daily (after EOD, before next trading day)
    "db-backup-nightly": {
        "task": "accounts.db_backup",
        "schedule": crontab(minute=0, hour=23),
    },
    # ── Traps / SMC data capture (CVD, OI flow, footprint, detectors) ──
    # These tasks were implemented but never registered in this schedule, so the
    # entire CVD / OI-flow / Smart-Money / Option-Buyer-Cockpit module sat dry.
    # capture_orderflow + snapshot_oi_flow populate the rows every live session.
    "traps-capture-orderflow": {
        "task": "traps.capture_orderflow",
        "schedule": crontab(minute="*", hour="9-15", day_of_week="1-5"),
    },
    "traps-snapshot-oi-flow": {
        "task": "traps.snapshot_oi_flow",
        "schedule": crontab(minute="*/5", hour="9-15", day_of_week="1-5"),
    },
    "traps-fetch-intraday-candles": {
        "task": "traps.fetch_intraday_candles",
        "schedule": crontab(minute="*/2", hour="9-15", day_of_week="1-5"),
    },
    "traps-detect-traps": {
        "task": "traps.detect_traps",
        "schedule": crontab(minute="*/2", hour="9-15", day_of_week="1-5"),
    },
    "traps-compute-daily-levels": {
        "task": "traps.compute_daily_levels",
        "schedule": crontab(minute=45, hour=8, day_of_week="1-5"),
    },
    # EOD session-coverage ledger — records expected vs observed tape minutes
    # per (index, session_date) after close, so silent capture holes are
    # detectable instead of looking like normal days.
    "traps-record-session-coverage": {
        "task": "traps.record_session_coverage",
        "schedule": crontab(minute=40, hour=15, day_of_week="1-5"),
    },
    "traps-cleanup-old-snapshots": {
        "task": "traps.cleanup_old_snapshots",
        "schedule": crontab(minute=30, hour=1),
    },
    # Post-market CAI grading of the day's live AI shadow observations —
    # 15:55 IST Mon–Fri (after EOD 15:45 + session coverage 15:40; input rows
    # are live-shadow LiveAIObservation rows only). Deterministic learning-loop
    # ledger pass; never touches trading state.
    "cai-evaluate-live-observations": {
        "task": "cai.evaluate_live_observations",
        "schedule": crontab(minute=55, hour=15, day_of_week="1-5"),
    },
    # ── CAI: Continuous AI Improvement loop ──────────────────────────────────
    # Session audit — 16:10 IST Mon–Fri (after outcome resolution 15:35 + EOD
    # 15:45; evidence is finalised by then). Every audit run also triggers
    # AutoTrade revenue/behaviour readouts stored in AIAuditRun -> findings.
    "cai-session-audit": {
        "task": "cai.run_session_audit",
        "schedule": crontab(minute=10, hour=16, day_of_week="1-5"),
    },
    # Weekly recurring-pattern research — Sunday 06:30 IST (off-hours, quiet)
    "cai-pattern-discovery": {
        "task": "cai.discover_patterns",
        "schedule": crontab(minute=30, hour=6, day_of_week="0"),
    },
    # Finding lifecycle monitor — 16:30 IST Mon–Fri (advances stale findings,
    # stale-outs patterns that stopped recurring, bumps occurrence counters)
    "cai-monitor-findings": {
        "task": "cai.monitor_findings",
        "schedule": crontab(minute=30, hour=16, day_of_week="1-5"),
    },
    # Automated learning loop — 16:45 IST Mon–Fri (after the session audit and
    # finding monitor). Closed episodes → patterns → candidates → offline
    # counterfactual validation → shadow monitoring. Idempotent; never trades.
    "cai-learning-cycle": {
        "task": "cai.learning_cycle",
        "schedule": crontab(minute=45, hour=16, day_of_week="1-5"),
    },
    # Backtest-validation queue drain — nightly 20:05 IST (off-hours; runs the
    # deterministic baseline-vs-variant backtests and parks results at
    # HUMAN_REVIEW; never auto-applies anything).
    "cai-run-backtest-validations": {
        "task": "cai.run_backtest_validations",
        "schedule": crontab(minute=5, hour=20),
    },
}

# Buyer focus (20 Oct 2026): the platform is for index OPTION BUYERS. The
# copy-trading job is switched off and Fund Manager is hidden from the menu
# (base_trading.html); BUYER_FOCUS=false in .env brings them back. Futures
# trading itself was deleted the same day (CLAUDE.md "Option buyers only").
BUYER_FOCUS = os.getenv("BUYER_FOCUS", "true").lower() in ("true", "1", "yes")
NON_BUYER_BEAT_TASKS = {
    "copytrade.resolve_copied_trades",
}
if BUYER_FOCUS:
    CELERY_BEAT_SCHEDULE = {
        k: v for k, v in CELERY_BEAT_SCHEDULE.items() if v.get("task") not in NON_BUYER_BEAT_TASKS
    }

LANGUAGE_CODE = "en-us"
TIME_ZONE = os.getenv("TIMEZONE", "Asia/Kolkata")

USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_STORAGE = "whitenoise.storage.CompressedManifestStaticFilesStorage"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# ==========================================================
# Logging Configuration
# ==========================================================
# logs/ only holds *.log files (gitignored) — git never creates empty dirs,
# so a fresh checkout (e.g. Render's build) has no logs/ at all and the
# file handler below fails with FileNotFoundError before Django even
# finishes booting.
os.makedirs(BASE_DIR / "logs", exist_ok=True)

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "verbose": {
            "format": "{levelname} {asctime} {module} {message}",
            "style": "{",
        },
        # Structured JSON formatter for production log aggregators (Datadog, Loki, CloudWatch)
        # In DEBUG mode we keep the human-readable "verbose" formatter.
        "json": {
            "()": "logging.Formatter",
            "format": '{"time":"%(asctime)s","level":"%(levelname)s","logger":"%(name)s","module":"%(module)s","message":"%(message)s"}',
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            # Use JSON in production, verbose in development
            "formatter": "verbose" if DEBUG else "json",
        },
        # WatchedFileHandler, not RotatingFileHandler: Daphne, every Celery
        # worker and FastAPI all write this file, and RotatingFileHandler is not
        # multi-process safe — each process rotated on its own, cascading 7
        # rotations in 3 minutes (2026-10-09) and overwriting the backups with
        # fragments. Rotation is done externally by logrotate
        # (deploy/logrotate.conf); WatchedFileHandler reopens the new file.
        "file": {
            "class": "logging.handlers.WatchedFileHandler",
            "filename": os.path.join(BASE_DIR, "logs", "django.log"),
            "formatter": "verbose" if DEBUG else "json",
        },
    },
    "loggers": {
        "django": {
            "handlers": ["console", "file"],
            "level": os.getenv("DJANGO_LOG_LEVEL", "INFO"),
        },
        "marketdata": {
            "handlers": ["console", "file"],
            "level": "INFO",
        },
        "accounts": {
            "handlers": ["console", "file"],
            "level": "INFO",
        },
        "autotrade": {
            "handlers": ["console", "file"],
            "level": "INFO",
        },
        "optionchain": {
            "handlers": ["console", "file"],
            "level": "INFO",
        },
        "traps": {
            "handlers": ["console", "file"],
            "level": "INFO",
        },
        "strategy": {
            "handlers": ["console", "file"],
            "level": "INFO",
        },
        # Suppress yfinance verbose output
        "yfinance": {
            "handlers": ["console"],
            "level": "CRITICAL",
            "propagate": False,
        },
        # Suppress DRF's "Unauthorized" log for our custom token endpoint
        "django.request": {
            "handlers": ["console"],
            "level": "ERROR",
            "propagate": False,
        },
        # yfinance emits some noisy internals under these short logger names
        "base": {
            "handlers": ["console"],
            "level": "CRITICAL",
            "propagate": False,
        },
        "history": {
            "handlers": ["console"],
            "level": "CRITICAL",
            "propagate": False,
        },
    },
}

# ==========================================================
# REST Framework Settings (Option Buyer Safety System)
# ==========================================================
if importlib.util.find_spec("rest_framework") is not None:
    REST_FRAMEWORK = {
        "DEFAULT_PERMISSION_CLASSES": (
            [
                "rest_framework.permissions.IsAuthenticated",
            ]
            if not DEBUG
            else [
                "rest_framework.permissions.AllowAny",
            ]
        ),
        "DEFAULT_AUTHENTICATION_CLASSES": [
            "rest_framework.authentication.SessionAuthentication",
            "rest_framework.authentication.BasicAuthentication",
            "accounts.auth.APIKeyAuthentication",
        ],
        "DEFAULT_PAGINATION_CLASS": "rest_framework.pagination.PageNumberPagination",
        "PAGE_SIZE": 50,
        "DEFAULT_THROTTLE_CLASSES": [
            "rest_framework.throttling.AnonRateThrottle",
            "rest_framework.throttling.UserRateThrottle",
            "accounts.auth.APIKeyRateThrottle",
        ],
        "DEFAULT_THROTTLE_RATES": {
            "anon": "100/hour",
            "user": "1000/hour",
            "apikey": "2000/hour",
        },
    }

# One-month paper test of every pre-built algo, started 2026-10-09 at the
# user's request. autotrade.end_paper_algo_test stops these PAPER deployments
# on/after `end`. Remove this block (and the beat entry) once reviewed.
PAPER_ALGO_TEST = {"user": "venkat", "start": "2026-10-09", "end": "2026-11-09"}

# Paper trades fill at bid/ask + stop slippage (autotrade/services/paper_fill.py)
PAPER_FILL_REALISM = os.getenv("PAPER_FILL_REALISM", "1") != "0"

# Engine stages (autotrade/services/engine_stage.py). Real money needs an engine
# in LIVE stage; until its paper record meets the go-live rules, the owner can
# unlock named engines here — a deliberate, visible switch, empty by default:
#   ENGINE_LIVE=TREND            (comma-separated; only these may place live orders)
ENGINE_STAGE_OVERRIDES = {
    e.strip().upper(): "LIVE"
    for e in os.getenv("ENGINE_LIVE", "").split(",") if e.strip()
}
TRACKING_START = os.getenv("TRACKING_START", "2026-10-20")  # public track record + success ratio baseline (trial data erased 20 Oct 2026)

# Legal / contact details and plan prices: Django Admin → Site settings
# (accounts.SiteSettings) — no longer .env (20 Oct 2026).

# Upstox API orders must come from a registered static IP (SEBI retail-algo
# rules). Set to an HTTP proxy on a static-IP server, e.g.
# http://user:pass@<static-ip>:8888 — only ORDER calls use it. Empty = direct.
UPSTOX_ORDER_PROXY = os.getenv("UPSTOX_ORDER_PROXY", "")
# The public IP the owner REGISTERED in the Upstox app. Not proof by itself:
# in production a live entry also needs a fresh `manage.py upstox_ip_check
# --record` showing the order route really leaves from this IP
# (live_policy.order_egress_block).
UPSTOX_ORDER_EGRESS_IP = os.getenv("UPSTOX_ORDER_EGRESS_IP", "").strip()
# Same rule as SECRET_KEY above: production unless DEBUG on and not PRODUCTION_LIKE.
IS_PRODUCTION = (not DEBUG) or _PRODUCTION_LIKE
# service_health checks FastAPI (port 8003) only where it is deployed; the
# hosted compose stack runs none, so set SERVICE_HEALTH_FASTAPI=false there.
SERVICE_HEALTH_FASTAPI = os.getenv("SERVICE_HEALTH_FASTAPI", "true").lower() in ("true", "1", "yes")
