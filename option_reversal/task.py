from celery import shared_task
from django.utils import timezone


@shared_task(name="option_reversal.detect_reversals")
def detect_option_reversals_task():
    """
    Detect new PRI reversals for all major indices.

    NOTE: not on the beat schedule — the system crontab's daily_auto_update
    (premarket + intraday modes) is the production path for this. Kept as a
    manually-triggerable fallback. The previous version imported
    detect_option_reversals from .analysis (it lives in .views) and passed a
    days= kwarg that doesn't exist — it had never been runnable.
    """
    from option_reversal.views import detect_option_reversals

    total_detected = 0
    for idx in ["NIFTY", "SENSEX"]:
        reversals = detect_option_reversals(index=idx, interval="1d")
        total_detected += len(reversals or [])
    return f"[{timezone.now()}] Detected {total_detected} new reversals."
