from django.apps import AppConfig

from startup_context import realtime_services_allowed


class AutotradeConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "autotrade"
    verbose_name = "AutoTrade Engine"

    def ready(self):
        import os
        import sys

        if os.environ.get("FASTAPI_DISABLE_DJANGO_READY_SIDE_EFFECTS") == "1":
            return

        if "pytest" in sys.modules:
            return

        # Auto-enable futures_enabled on the user's profile the moment they
        # deploy a strategy — see autotrade/signals.py for why this is needed.
        # Signal wiring must happen in ANY Django-configured process
        # (Daphne AND Celery workers), so it is not gated by the realtime
        # startup policy — only pytest / FastAPI skip it.
        try:
            import autotrade.signals  # noqa: F401
        except Exception as e:
            import logging

            logging.getLogger(__name__).warning(
                "autotrade.signals import failed (non-critical): %s", e
            )

        # Register WS heartbeat listener for execution guard freshness checks.
        # Purely additive — uses same tick registry as VPIE, no existing code changed.
        # Only meaningful in a serving process (Daphne) — Celery/beat and
        # management commands never see WS ticks, so skip registration there.
        if not realtime_services_allowed():
            return
        try:
            from django.conf import settings

            if not getattr(settings, "EXECUTION_GUARD_ENABLED", True):
                return
            from .services.execution_guard import register_heartbeat_on_ws

            register_heartbeat_on_ws()
        except Exception as e:
            import logging

            logging.getLogger(__name__).warning(
                "ExecutionGuard heartbeat startup failed (non-critical): %s", e
            )