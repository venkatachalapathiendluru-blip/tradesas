from django.apps import AppConfig


class AutotradeConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "autotrade"
    verbose_name = "AutoTrade Engine"

    def ready(self):
        # Register WS heartbeat listener for execution guard freshness checks.
        # Purely additive — uses same tick registry as VPIE, no existing code changed.
        import sys

        if "pytest" in sys.modules:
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
