# trading_assistant/celery.py

import logging
import os

from celery import Celery
from celery.signals import task_failure, task_prerun, task_revoked

from trading_assistant.celery_routing import EXIT_TASKS

logger = logging.getLogger(__name__)

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "trading_assistant.settings")

app = Celery("trading_assistant")
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()

# Critical tasks that warrant a Telegram alert when they fail after all retries
_CRITICAL_TASKS = {
    "accounts.generate_trade_signals",
    "accounts.resolve_signal_outcomes",
    "autotrade.execute_auto_trade",
    "autotrade.monitor_positions",
    "autotrade.eod_close_all",
}


@task_failure.connect
def on_task_failure(sender, task_id, exception, args, kwargs, traceback, einfo, **kw):
    """Log all task failures; send Telegram alert for critical tasks."""
    task_name = sender.name if hasattr(sender, "name") else str(sender)
    logger.error(
        "Celery task failed: %s [%s] — %s: %s",
        task_name, task_id, type(exception).__name__, exception,
    )
    if task_name in EXIT_TASKS:
        _obs_incr(task_name, "failed")
    if task_name in _CRITICAL_TASKS:
        _alert_owner(task_name, task_id, exception)


# ── Exit-task observability (C-4) ────────────────────────────────────────────
# A beat message for fast_exit_check that waits past its `expires` is dropped
# by the worker with no log line, so a starved exit checker looked healthy.
# Count drops, failures and scheduling delay per day in the Django cache
# (`celery_obs:<task>:<metric>:<YYYYMMDD>`); `manage.py service_health` reads
# them. Observability only — never changes what a task does, never raises.
EXIT_DELAY_WARN_SECS = 2.0
OBS_TTL_SECS = 3 * 86400
FAST_EXIT_TASK = "autotrade.fast_exit_check"


def obs_key(task_name: str, metric: str, day: str | None = None) -> str:
    import datetime

    day = day or datetime.date.today().strftime("%Y%m%d")
    return f"celery_obs:{task_name}:{metric}:{day}"


def _obs_incr(task_name: str, metric: str) -> None:
    try:
        from django.core.cache import cache

        key = obs_key(task_name, metric)
        cache.add(key, 0, OBS_TTL_SECS)
        cache.incr(key)
    except Exception:
        pass


@task_revoked.connect
def on_task_revoked(sender=None, request=None, terminated=None, signum=None, expired=None, **kw):
    task_name = getattr(sender, "name", None) or getattr(request, "task", None)
    if task_name not in EXIT_TASKS:
        return
    if expired:
        if not _exit_window_open():
            # Off-hours the exit checks return "outside market hours" anyway; the
            # ones queued across a worker restart expire unused. Counting them
            # made service_health FAIL every morning (16 Oct: 83 by 07:15).
            logger.info("Exit task expired outside market hours (harmless): %s", task_name)
            return
        logger.warning("Exit task expired before it ran (dropped): %s", task_name)
        _obs_incr(task_name, "expired")
    else:
        logger.warning("Exit task revoked: %s terminated=%s", task_name, terminated)
        _obs_incr(task_name, "revoked")


def _exit_window_open() -> bool:
    """Exit monitoring hours (autotrade.tasks._is_market_hours). If that can't
    be evaluated, count the drop — never hide a real one."""
    try:
        from autotrade.tasks import _is_market_hours

        return bool(_is_market_hours())
    except Exception:
        return True


def _fast_exit_expires_secs() -> float | None:
    try:
        from django.conf import settings

        for entry in settings.CELERY_BEAT_SCHEDULE.values():
            if entry.get("task") == FAST_EXIT_TASK:
                return float(entry.get("options", {}).get("expires"))
    except Exception:
        pass
    return None


def scheduling_delay_secs(expires, expires_after_secs, now=None) -> float | None:
    """Seconds between publish and start, derived from the message expiry.

    Beat publishes fast_exit_check with `expires=<N>` (relative), which Celery
    turns into an absolute time `publish + N` — so publish = expires - N.
    """
    import datetime

    if expires is None or expires_after_secs is None:
        return None
    try:
        if isinstance(expires, str):
            expires = datetime.datetime.fromisoformat(expires)
        now = now or datetime.datetime.now(expires.tzinfo)
        published = expires - datetime.timedelta(seconds=expires_after_secs)
        return (now - published).total_seconds()
    except Exception:
        return None


@task_prerun.connect
def on_task_prerun(sender=None, task_id=None, task=None, **kw):
    task = task or sender
    if getattr(task, "name", None) != FAST_EXIT_TASK:
        return
    try:
        delay = scheduling_delay_secs(getattr(task.request, "expires", None), _fast_exit_expires_secs())
        if delay is None:
            return
        from django.core.cache import cache

        ms = int(delay * 1000)
        cache.set(obs_key(FAST_EXIT_TASK, "last_delay_ms"), ms, OBS_TTL_SECS)
        max_key = obs_key(FAST_EXIT_TASK, "max_delay_ms")
        if ms > (cache.get(max_key) or 0):
            cache.set(max_key, ms, OBS_TTL_SECS)
        if delay > EXIT_DELAY_WARN_SECS:
            logger.warning("fast_exit_check started %.2fs after it was scheduled", delay)
            _obs_incr(FAST_EXIT_TASK, "late")
    except Exception:
        pass


def _alert_owner(task_name: str, task_id: str, exc: Exception) -> None:
    try:
        import requests
        from django.conf import settings

        token = getattr(settings, "TELEGRAM_BOT_TOKEN", "")
        chat_id = getattr(settings, "TELEGRAM_OWNER_CHAT_ID", "")
        if not token or not chat_id:
            return
        text = (
            f"⚠️ *TradeAssist Task Failure*\n"
            f"Task: `{task_name}`\n"
            f"Error: `{type(exc).__name__}: {str(exc)[:200]}`\n"
            f"Task ID: `{task_id[:12]}...`"
        )
        requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": text, "parse_mode": "Markdown"},
            timeout=5,
        )
    except Exception as e:
        logger.warning("Could not send task-failure alert: %s", e)
