# trading_assistant/celery.py

import logging
import os

from celery import Celery
from celery.signals import task_failure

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
    if task_name in _CRITICAL_TASKS:
        _alert_owner(task_name, task_id, exception)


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
