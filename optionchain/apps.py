import sys
from django.apps import AppConfig

# Management commands that must NOT start the background thread
import os

from startup_context import realtime_services_allowed


class OptionchainConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "optionchain"

    def ready(self):
        # Always (every process type): never let a broker SDK write
        # credentials to disk in its error logs.
        from optionchain.log_redaction import install as _install_redaction

        _install_redaction()

        # Start the live-data feed only when serving HTTP — not during
        # management commands (migrate, check, shell, test), Celery
        # workers/beat, pytest, or the FastAPI REST process.  The single
        # source of truth is startup_context.realtime_services_allowed().
        if not realtime_services_allowed():
            return
        from optionchain.data_cache import start_background_feed

        start_background_feed()

        # Start Upstox WebSocket for real-time tick data (bid/ask/volume on every trade)
        # Falls back gracefully when Upstox token not yet authenticated
        from optionchain.upstox_ws import start_feed

        start_feed()

        # Register VPIE tick listener (feature-flag-gated; silently skips if disabled)
        try:
            from django.conf import settings as _s

            if getattr(_s, "VPIE_ENABLED", True):
                from marketdata.services.volume_profile_engine import (
                    register_listener_on_ws,
                )

                register_listener_on_ws()
        except Exception as _e:
            import logging as _l

            _l.getLogger(__name__).warning("VPIE listener startup failed: %s", _e)