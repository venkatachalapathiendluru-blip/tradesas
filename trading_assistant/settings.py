from pathlib import Path
import os
import importlib.util
from dotenv import load_dotenv

# Load environment variables from .env file
load_dotenv()

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = os.getenv("SECRET_KEY", "dummy-secret-key-change-in-production")
DEBUG = os.getenv("DEBUG", "True") == "True"
ALLOWED_HOSTS = os.getenv("ALLOWED_HOSTS", "").split(",") if os.getenv("ALLOWED_HOSTS") else ["*"]

CSRF_TRUSTED_ORIGINS = [
    "https://*.ngrok-free.app",
    "https://*.ngrok-free.dev",
    "https://*.ngrok.io",
    "http://localhost:9000",
    "http://127.0.0.1:9000",
    # Vite dev server — allows login/forms from React proxy
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    # Django direct
    "http://localhost:8002",
    "http://127.0.0.1:8002",
]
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
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

X_FRAME_OPTIONS = "SAMEORIGIN"  # allow iframes from same origin (Vite proxy at :3000)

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
            conn_max_age=600
        )
    }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.sqlite3",
        }
    }

AUTH_PASSWORD_VALIDATORS = []

# ── SaaS credentials ───────────────────────────────────────────────────────
GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "your-google-client-id.apps.googleusercontent.com")
RAZORPAY_KEY_ID = os.getenv("RAZORPAY_KEY_ID", "your-razorpay-key-id")
RAZORPAY_KEY_SECRET = os.getenv("RAZORPAY_KEY_SECRET", "your-razorpay-key-secret")
RAZORPAY_WEBHOOK_SECRET = os.getenv("RAZORPAY_WEBHOOK_SECRET", "your-razorpay-webhook-secret")
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")

# ── Email (SMTP via Gmail) ──────────────────────────────────────────────────
EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
EMAIL_HOST = "smtp.gmail.com"
EMAIL_PORT = 587
EMAIL_USE_TLS = True
EMAIL_HOST_USER = os.getenv("SMTP_USER", "sivround.help@gmail.com")
EMAIL_HOST_PASSWORD = os.getenv("SMTP_PASSWORD", "uztkxtfiyanrifkx")
DEFAULT_FROM_EMAIL = EMAIL_HOST_USER

# ── Auth ────────────────────────────────────────────────────────────────────
LOGIN_URL = "/login/"
LOGIN_REDIRECT_URL = "/signals/"
LOGOUT_REDIRECT_URL = "/login/"

# ── Celery Beat schedule (signal engine) ────────────────────────────────────
from celery.schedules import crontab
CELERY_BEAT_SCHEDULE = {
    # Signal generation — every 20 min, Mon–Fri 9:30 AM–3:15 PM
    # (signal_engine._market_open() enforces exact 9:30 start internally)
    "generate-trade-signals-every-20min": {
        "task": "accounts.generate_trade_signals",
        "schedule": crontab(minute="*/20", hour="9-15", day_of_week="1-5"),
    },
    # Morning briefing — 9:00 AM IST (before market open)
    "morning-email-digest": {
        "task": "accounts.morning_email_digest",
        "schedule": crontab(minute=0, hour=9, day_of_week="1-5"),
    },
    # Outcome resolution — 3:35 PM IST (after market close + auction)
    "resolve-signal-outcomes": {
        "task": "accounts.resolve_signal_outcomes",
        "schedule": crontab(minute=35, hour=15, day_of_week="1-5"),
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
}

LANGUAGE_CODE = "en-us"
TIME_ZONE = os.getenv("TIMEZONE", "Asia/Kolkata")

USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_STORAGE = "whitenoise.storage.CompressedManifestStaticFilesStorage"

# React SPA assets: served by whitenoise at /assets/... during collectstatic
_REACT_DIST = BASE_DIR / "frontend" / "dist"
if _REACT_DIST.exists():
    STATICFILES_DIRS = [_REACT_DIST]

# React index.html template
TEMPLATES[0]["DIRS"] = [_REACT_DIST] if _REACT_DIST.exists() else []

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
            'rest_framework.permissions.AllowAny',
        ],
        'DEFAULT_PAGINATION_CLASS': 'rest_framework.pagination.PageNumberPagination',
        'PAGE_SIZE': 100
    }
