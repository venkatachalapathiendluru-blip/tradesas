import sys
from django.apps import AppConfig

# Management commands that must NOT start the background thread
import os

_NO_FEED_CMDS = {
    "migrate",
    "makemigrations",
    "check",
    "shell",
    "dbshell",
    "test",
    "collectstatic",
    "showmigrations",
    "inspectdb",
    "createsuperuser",
    "changepassword",
    "flush",
    "loaddata",
    "dumpdata",
    "sqlmigrate",
}
# Also inhibit when pytest is running (sys.argv differs from manage.py test)
_PYTEST_RUNNING = os.getenv("PYTEST_CURRENT_TEST") is not None or any(
    "pytest" in arg for arg in sys.argv
)


class OptionchainConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "optionchain"

    def ready(self):
        # Start the live-data feed only when serving HTTP — not during
        # management commands (migrate, check, shell, test, etc.)
        if os.getenv("FASTAPI_DISABLE_DJANGO_READY_SIDE_EFFECTS") == "1":
            return
        if _PYTEST_RUNNING or any(cmd in sys.argv for cmd in _NO_FEED_CMDS):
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
