import json
import datetime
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


@require_GET
def tasks_health(request):
    """
    Celery task health endpoint — /health/tasks/
    Checks that the Celery worker is reachable and reports recent task failures
    from the django-celery-results backend.
    Only accessible to staff users in production.
    Cached for 15s to avoid hammering Celery inspect on repeated polls.
    """
    from django.utils import timezone
    from django.core.cache import cache

    # Allow unauthenticated access only in DEBUG; require staff in prod
    from django.conf import settings
    if not settings.DEBUG and not (request.user.is_authenticated and request.user.is_staff):
        return JsonResponse({"error": "forbidden"}, status=403)

    # Return cached response if fresh enough (15s TTL)
    _cache_key = "health:tasks:v1"
    cached = cache.get(_cache_key)
    if cached:
        return JsonResponse(cached)

    result = {"celery": "unknown", "recent_failures": [], "timestamp": timezone.now().isoformat()}

    # Ping the Celery worker via Redis (reduced timeout from 2s → 1s)
    try:
        from trading_assistant.celery import app as celery_app
        inspect = celery_app.control.inspect(timeout=1)
        ping = inspect.ping()
        result["celery"] = "ok" if ping else "no_workers"
        if ping:
            result["workers"] = list(ping.keys())
    except Exception as e:
        result["celery"] = f"error: {e}"

    # Recent task failures from celery-results backend (last 24h)
    try:
        from django_celery_results.models import TaskResult
        cutoff = timezone.now() - datetime.timedelta(hours=24)
        failures = TaskResult.objects.filter(
            status="FAILURE",
            date_done__gte=cutoff,
        ).order_by("-date_done").values("task_name", "status", "result", "date_done")[:20]
        result["recent_failures"] = [
            {
                "task": f["task_name"],
                "error": str(f["result"])[:200],
                "at": f["date_done"].isoformat() if f["date_done"] else None,
            }
            for f in failures
        ]
    except Exception as e:
        result["results_backend"] = f"unavailable: {e}"

    # Celery beat last run (check celery-beat heartbeat key in Redis)
    try:
        beat_ts = cache.get("celery_beat_last_tick")
        result["beat_last_tick"] = beat_ts.isoformat() if beat_ts else "unknown"
    except Exception:
        result["beat_last_tick"] = "unknown"

    cache.set(_cache_key, result, 15)
    return JsonResponse(result)
