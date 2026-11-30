import os
from django.apps import AppConfig

from startup_context import realtime_services_allowed


class AccountsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "accounts"

    def ready(self):
        from django.db.models.signals import post_migrate

        post_migrate.connect(_seed_events_after_migrate, sender=self)

        # Entitlement list (who has an active plan) is cached for 60 s; refresh it the
        # moment a subscription or a staff flag changes so a new subscriber is
        # unlocked immediately and a cancelled one is locked at once.
        from django.db.models.signals import post_delete, post_save

        def _drop_entitlement_cache(sender, **kwargs):
            try:
                from accounts.telegram_access import drop_entitlement_cache

                drop_entitlement_cache()
            except Exception:
                pass

        from django.contrib.auth.models import User as _User

        from accounts.models import Subscription as _Sub

        for _model in (_Sub, _User):
            post_save.connect(_drop_entitlement_cache, sender=_model, dispatch_uid=f"drop_entitlement_{_model.__name__}_save")
            post_delete.connect(_drop_entitlement_cache, sender=_model, dispatch_uid=f"drop_entitlement_{_model.__name__}_del")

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