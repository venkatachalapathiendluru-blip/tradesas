from pathlib import Path
import os
import sys
import importlib.util
import logging
from dotenv import load_dotenv

# Load environment variables from .env file
load_dotenv()

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = os.getenv("SECRET_KEY", "dummy-secret-key-change-in-production")
DEBUG = os.getenv("DEBUG", "True") == "True"

# ── Production safety: crash loudly if config is missing ──
_PRODUCTION_REQUIRED = [
    "SECRET_KEY",
    "DATABASE_URL",
    "GOOGLE_CLIENT_ID",
    "GOOGLE_CLIENT_SECRET",
    "RAZORPAY_KEY_ID",
    "RAZORPAY_KEY_SECRET",
]
if not DEBUG:
    missing = [k for k in _PRODUCTION_REQUIRED if not os.getenv(k)]
    if missing:
        sys.stderr.write(f"FATAL: Missing required env vars in production: {missing}\n")
        sys.exit(1)

ALLOWED_HOSTS = os.getenv("ALLOWED_HOSTS", "").split(",") if os.getenv("ALLOWED_HOSTS") else (["*"] if DEBUG else [])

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

CSRF_TRUSTED_ORIGINS = os.getenv("CSRF_TRUSTED_ORIGINS", "").split(",") if os.getenv("CSRF_TRUSTED_ORIGINS") else [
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
USE_L10N = False
USE_THOUSAND_SEPARATOR = False
USE_X_FORWARDED_HOST = True
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
# Celery settings — uses Redis in production, memory:// locally if Redis is down
REDIS_URL = os.getenv("REDIS_URL", 'redis://localhost:6379/0')
CELERY_BROKER_URL = os.getenv("CELERY_BROKER_URL", REDIS_URL)
CELERY_RESULT_BACKEND = os.getenv("CELERY_RESULT_BACKEND", 'redis://localhost:6379/1')
CELERY_TIMEZONE = os.getenv("TIMEZONE", 'Asia/Kolkata')
CELERY_TASK_ALWAYS_EAGER = os.getenv("CELERY_TASK_ALWAYS_EAGER", "False") == "True"

# ── Redis cache backend (L2 — persists across restarts, shared across workers) ──
CACHES = {
    "default": {
        "BACKEND": "django_redis.cache.RedisCache",
        "LOCATION": os.getenv("REDIS_URL", "redis://localhost:6379/2"),
        "OPTIONS": {
            "CLIENT_CLASS": "django_redis.client.DefaultClient",
            "SOCKET_CONNECT_TIMEOUT": 2,
            "SOCKET_TIMEOUT": 2,
            "IGNORE_EXCEPTIONS": True,   # fall back to None on Redis errors, never crash views
            "COMPRESSOR": "django_redis.compressors.zlib.ZlibCompressor",
        },
        "KEY_PREFIX": "ta",
        "TIMEOUT": 300,   # 5 min default — individual cache.set() calls override this
    }
}
SESSION_ENGINE = "django.contrib.sessions.backends.cache"
SESSION_CACHE_ALIAS = "default"
SESSION_COOKIE_AGE = 86400          # 24 hours — stay logged in all trading day
SESSION_SAVE_EVERY_REQUEST = True   # refresh cookie on every request

CRONJOBS = [
    # generate daily plan at 09:05 AM Mon-Fri
    ("5 9 * * 1-5", "marketdata.views.generate_daily_plan"),
    # capture snapshot every 20 minutes Mon-Fri
    # django-crontab requires cron format with 5 fields, so use "*/20"
    ("*/20 * * * 1-5", "django.core.management.call_command('capture_market_snapshot')"),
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
    "option_reversal",
    "optionchain",
    "sniper",
    "trade_plans",  # Near-Expiry Trade Prediction System
    "accounts",     # SaaS auth + subscriptions + signals
    "autotrade",    # Automated order execution engine
    "strategy",     # Strategy builder + condition engine + webhooks
    "portfolio",    # Portfolio P&L analytics
    "traps",        # Smart Money & Trap Detection for option buyers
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
TRADE_PLANS_MAX_LOTS = 10
NEWS_API_KEY = os.getenv("NEWS_API_KEY", "")


MIDDLEWARE = [
    "trading_assistant.middleware.NgrokMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

X_FRAME_OPTIONS = "SAMEORIGIN"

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
            ],
        },
    },
]
ASGI_APPLICATION = "trading_assistant.asgi.application"

CHANNEL_LAYERS = {
    "default": {
        "BACKEND": "channels_redis.core.RedisChannelLayer",
        "CONFIG": {
            "hosts": [REDIS_URL] if REDIS_URL.startswith('redis://') else [("127.0.0.1", 6379)],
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
            conn_max_age=600,
            conn_health_checks=True,
        )
    }
    # Refuse SQLite in production
    if not DEBUG and "sqlite" in DATABASES["default"]["ENGINE"]:
        sys.stderr.write("FATAL: SQLite is not supported in production. Set DATABASE_URL to a PostgreSQL connection string.\n")
        sys.exit(1)
else:
    if not DEBUG:
        sys.stderr.write("FATAL: dj_database_url not installed and DEBUG=False. Cannot configure production database.\n")
        sys.exit(1)
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.sqlite3",
        }
    }

AUTH_PASSWORD_VALIDATORS = []

# ── SaaS credentials (MUST be set in .env or environment) ──────────────────
GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID")
GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET")
RAZORPAY_KEY_ID = os.getenv("RAZORPAY_KEY_ID")
RAZORPAY_KEY_SECRET = os.getenv("RAZORPAY_KEY_SECRET")
RAZORPAY_WEBHOOK_SECRET = os.getenv("RAZORPAY_WEBHOOK_SECRET")
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")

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
    # Signal generation — 9:20 & 9:40 for first hour, then :00/:20/:40 for 10-15h
    # First valid slot is 9:20 (market opens 9:15); 15:00 is last (15:10+ too close to close)
    "generate-trade-signals-morning": {
        "task": "accounts.generate_trade_signals",
        "schedule": crontab(minute="20,40", hour="9", day_of_week="1-5"),
    },
    "generate-trade-signals-daytime": {
        "task": "accounts.generate_trade_signals",
        "schedule": crontab(minute="0,20,40", hour="10,11,12,13,14", day_of_week="1-5"),
    },
    "generate-trade-signals-closing": {
        "task": "accounts.generate_trade_signals",
        "schedule": crontab(minute="0", hour="15", day_of_week="1-5"),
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
    # Outcome resolution — 3:35 PM IST (after market close + auction)
    "resolve-signal-outcomes": {
        "task": "accounts.resolve_signal_outcomes",
        "schedule": crontab(minute=35, hour=15, day_of_week="1-5"),
    },
    # Live intraday signal outcome tracking — every 5 min, 9:15 AM–3:30 PM, Mon–Fri
    "track-live-signal-outcomes": {
        "task": "accounts.track_live_signal_outcomes",
        "schedule": crontab(minute="*/5", hour="9,10,11,12,13,14,15", day_of_week="1-5"),
    },
    # Daily cleanup — 4:00 PM IST, Mon–Fri (keep last 7 days only)
    "cleanup-old-signals-daily": {
        "task": "accounts.cleanup_old_signals",
        "schedule": crontab(minute=0, hour=16, day_of_week="1-5"),
    },
    # Night holding plan alert — 3:00 PM IST, Mon–Fri
    "night-plan-alert-3pm": {
        "task": "accounts.night_plan_alert",
        "schedule": crontab(minute=0, hour=15, day_of_week="1-5"),
    },
    # NSE BHAV copy download — 4:30 PM IST, Mon–Fri (after market close + bhavcopy publish delay)
    "download-nse-bhav-daily": {
        "task": "marketdata.tasks.download_nse_bhav",
        "schedule": crontab(minute=30, hour=16, day_of_week="1-5"),
    },
    # Weekly backtest refresh — Sunday 6 AM (uses latest BHAV data)
    "weekly-backtest-refresh": {
        "task": "marketdata.tasks.run_all_backtests",
        "schedule": crontab(minute=0, hour=6, day_of_week="0"),
    },
    # End-of-day report — 3:45 PM IST, Mon–Fri
    "eod-daily-report": {
        "task": "accounts.eod_report",
        "schedule": crontab(minute=45, hour=15, day_of_week="1-5"),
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
    # EOD close all open positions at 3:28 PM
    "autotrade-eod-close": {
        "task": "autotrade.eod_close_all",
        "schedule": crontab(minute=28, hour=15, day_of_week="1-5"),
    },
    # Refresh Upstox instrument cache at 8:45 AM daily
    "autotrade-refresh-instruments": {
        "task": "autotrade.refresh_instruments",
        "schedule": crontab(minute=45, hour=8, day_of_week="1-5"),
    },
    # Auto-resume PAUSED deployments each morning at 9:10 AM
    "autotrade-auto-resume-paused": {
        "task": "autotrade.auto_resume_paused",
        "schedule": crontab(minute=10, hour=9, day_of_week="1-5"),
    },
    # Daily P&L snapshot at 3:45 PM (after resolve_signal_outcomes)
    "autotrade-daily-pnl-snapshot": {
        "task": "autotrade.daily_pnl_snapshot",
        "schedule": crontab(minute=45, hour=15, day_of_week="1-5"),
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
    # Traps tasks removed — SMC data embedded in Daily Setup via data_cache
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
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'verbose': {
            'format': '{levelname} {asctime} {module} {message}',
            'style': '{',
        },
    },
    'handlers': {
        'console': {
            'class': 'logging.StreamHandler',
            'formatter': 'verbose',
        },
    },
    'loggers': {
        'django': {
            'handlers': ['console'],
            'level': os.getenv('DJANGO_LOG_LEVEL', 'INFO'),
        },
        'marketdata': {
            'handlers': ['console'],
            'level': 'INFO',
        },
        'accounts': {
            'handlers': ['console'],
            'level': 'INFO',
        },
        'optionchain': {
            'handlers': ['console'],
            'level': 'INFO',
        },
        # Suppress yfinance verbose output
        'yfinance': {
            'handlers': ['console'],
            'level': 'CRITICAL',
            'propagate': False,
        },
        # Suppress DRF's "Unauthorized" log for our custom token endpoint
        'django.request': {
            'handlers': ['console'],
            'level': 'ERROR',
            'propagate': False,
        },
        # yfinance emits some noisy internals under these short logger names
        'base': {
            'handlers': ['console'],
            'level': 'CRITICAL',
            'propagate': False,
        },
        'history': {
            'handlers': ['console'],
            'level': 'CRITICAL',
            'propagate': False,
        },
    },
}

# ==========================================================
# REST Framework Settings (Option Buyer Safety System)
# ==========================================================
if importlib.util.find_spec("rest_framework") is not None:
    REST_FRAMEWORK = {
        'DEFAULT_PERMISSION_CLASSES': [
            'rest_framework.permissions.IsAuthenticated',
        ] if not DEBUG else [
            'rest_framework.permissions.AllowAny',
        ],
        'DEFAULT_AUTHENTICATION_CLASSES': [
            'rest_framework.authentication.SessionAuthentication',
            'rest_framework.authentication.BasicAuthentication',
            'accounts.auth.APIKeyAuthentication',
        ],
        'DEFAULT_PAGINATION_CLASS': 'rest_framework.pagination.PageNumberPagination',
        'PAGE_SIZE': 50,
        'DEFAULT_THROTTLE_CLASSES': [
            'rest_framework.throttling.AnonRateThrottle',
            'rest_framework.throttling.UserRateThrottle',
            'accounts.auth.APIKeyRateThrottle',
        ],
        'DEFAULT_THROTTLE_RATES': {
            'anon': '100/hour',
            'user': '1000/hour',
            'apikey': '2000/hour',
        }
    }
