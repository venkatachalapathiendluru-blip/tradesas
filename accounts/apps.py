import os
from django.apps import AppConfig


class AccountsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "accounts"

    def ready(self):
        from django.db.models.signals import post_migrate
        post_migrate.connect(_seed_events_after_migrate, sender=self)

        # Start Telegram bot polling in background
        if os.environ.get("RUN_MAIN") == "true" or not os.environ.get("RUN_MAIN"):
            try:
                from accounts.telegram_service import start_polling
                start_polling()
            except Exception:
                pass


def _seed_events_after_migrate(sender, **kwargs):
    """Auto-seed market events table after each migrate run (idempotent)."""
    try:
        from accounts.market_events import seed_2026_events
        seed_2026_events()
    except Exception:
        pass   # DB may not be ready on initial makemigrations run
