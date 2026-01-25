from pathlib import Path
import os
from dotenv import load_dotenv

# Load environment variables from .env file
load_dotenv()

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = os.getenv("SECRET_KEY", "dummy-secret-key-change-in-production")
DEBUG = os.getenv("DEBUG", "True") == "True"
ALLOWED_HOSTS = os.getenv("ALLOWED_HOSTS", "").split(",") if os.getenv("ALLOWED_HOSTS") else ["*"]
# Celery settings
REDIS_URL = os.getenv("REDIS_URL", 'redis://localhost:6379/0')
CELERY_BROKER_URL = os.getenv("CELERY_BROKER_URL", REDIS_URL)
CELERY_RESULT_BACKEND = os.getenv("CELERY_RESULT_BACKEND", 'django-db')
CELERY_TIMEZONE = os.getenv("TIMEZONE", 'Asia/Kolkata')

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
    "tradeapp",
    "option_reversal",
    "optionchain",
    "sniper",
    "trade_plans",  # Near-Expiry Trade Prediction System
    "django_celery_beat",
    "django_celery_results",
    "channels",
    "django_crontab",
    "rest_framework",  # Option Buyer Safety System API
]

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

ROOT_URLCONF = "trading_assistant.urls"

GROWW_API_KEY = os.getenv("GROWW_API_KEY", "")
USER_SECRET = os.getenv("USER_SECRET", "")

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

import dj_database_url

DATABASES = {
    "default": dj_database_url.config(
        default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}",
        conn_max_age=600
    )
}

AUTH_PASSWORD_VALIDATORS = []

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
        # Suppress yfinance verbose output
        'yfinance': {
            'handlers': ['console'],
            'level': 'ERROR',  # Only show errors, not warnings
            'propagate': False,
        },
    },
}

# ==========================================================
# REST Framework Settings (Option Buyer Safety System)
# ==========================================================
REST_FRAMEWORK = {
    'DEFAULT_PERMISSION_CLASSES': [
        'rest_framework.permissions.AllowAny',
    ],
    'DEFAULT_PAGINATION_CLASS': 'rest_framework.pagination.PageNumberPagination',
    'PAGE_SIZE': 100
}
