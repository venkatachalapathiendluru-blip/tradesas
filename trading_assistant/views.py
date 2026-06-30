import json
from django.http import JsonResponse
from django.views.decorators.http import require_GET
from django.views.decorators.cache import never_cache


@require_GET
@never_cache
def health_check(request):
    """
    Lightweight health probe for load balancers and uptime monitors.
    Checks DB and Redis connectivity. Returns 200 on healthy, 503 on degraded.
    """
    status = {"status": "ok", "db": "ok", "redis": "ok"}
    http_status = 200

    try:
        from django.db import connection
        connection.ensure_connection()
    except Exception:
        status["db"] = "error"
        status["status"] = "degraded"
        http_status = 503

    try:
        from django.core.cache import cache
        cache.set("_health_ping", "1", timeout=5)
        if cache.get("_health_ping") != "1":
            raise RuntimeError("cache miss")
    except Exception:
        status["redis"] = "error"
        status["status"] = "degraded"
        http_status = 503

    return JsonResponse(status, status=http_status)
