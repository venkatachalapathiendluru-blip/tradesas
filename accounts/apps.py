import os
from django.apps import AppConfig

from startup_context import realtime_services_allowed


class AccountsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "accounts"

    def ready(self):
        from django.db.models.signals import post_migrate

        post_migrate.connect(_seed_events_after_migrate, sender=self)

        # Single-session enforcement
        from django.contrib.auth.signals import user_logged_in

        user_logged_in.connect(_on_user_logged_in)

        # Start Telegram bot polling only when serving HTTP (Daphne is the
        # long-lived Django process).  Management commands, Celery
        # workers/beat, pytest, and the FastAPI process must not start the
        # bot — polling there only burns network calls and spawns stray
        # threads on every `manage.py check`.
        if realtime_services_allowed():
            try:
                from accounts.telegram_service import start_polling

                start_polling()
            except Exception:
                pass


def _on_user_logged_in(sender, request, user, **kwargs):
    """Store the new session key; old session on another device will be kicked."""
    if user.is_superuser:
        return
    try:
        profile = user.profile
        new_key = request.session.session_key
        if new_key and profile.session_key != new_key:
            # Attempt to delete the old session so it can't be reused
            if profile.session_key:
                try:
                    from django.contrib.sessions.backends.db import SessionStore

                    old = SessionStore(profile.session_key)
                    old.delete()
                except Exception:
                    pass
            profile.session_key = new_key
            profile.save(update_fields=["session_key"])
    except Exception:
        pass


def _seed_events_after_migrate(sender, **kwargs):
    """Auto-seed market events table after each migrate run (idempotent)."""
    try:
        from accounts.market_events import seed_2026_events

        seed_2026_events()
    except Exception:
        pass  # DB may not be ready on initial makemigrations run