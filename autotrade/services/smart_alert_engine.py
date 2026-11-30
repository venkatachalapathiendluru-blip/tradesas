"""
Smart Alert Engine — user-defined multi-condition alerts with multi-channel delivery.

Checked by `check_smart_alerts` Celery task every 2 minutes during market hours.

Condition types and their data source:
    SPOT_CROSS_ABOVE/BELOW  → data_cache spot price
    IV_RANK_ABOVE/BELOW     → marketdata IV rank API
    PCR_ABOVE/BELOW         → data_cache PCR
    VIX_ABOVE/BELOW         → data_cache VIX
    SCAN_SIGNAL             → latest ScanResult for instrument
    SIGNAL_DIRECTION        → latest eligible (non-WAIT) TradeSignal for index,
                              any strategy_source. The firing signal's source is
                              always reported in the message and in every
                              delivery payload, so a recipient can tell a News
                              signal from a technical one.

Delivery:
    notify_telegram → telegram_service.send_alert_message()
    notify_email    → Django email (async task)
    notify_webhook  → OutboundWebhook rows for the user
"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Optional

logger = logging.getLogger(__name__)


def check_all_active(user=None) -> int:
    """
    Check all active SmartAlert rows. Returns number of alerts fired.
    Pass user=None to check all users (called from Celery).
    """
    from autotrade.models import SmartAlert
    from django.utils import timezone

    qs = SmartAlert.objects.filter(status="active").select_related("user")
    if user is not None:
        qs = qs.filter(user=user)

    fired = 0
    for alert in qs:
        try:
            # Check expiry
            if alert.expires_at and timezone.now() > alert.expires_at:
                alert.status = "expired"
                alert.save(update_fields=["status"])
                continue

            # Respect cooldown for repeating alerts
            if alert.repeat and alert.last_fired_at:
                cooldown_end = alert.last_fired_at + timedelta(minutes=alert.cooldown_minutes)
                if timezone.now() < cooldown_end:
                    continue

            value = _read_live_value(alert)
            if value is None:
                continue

            triggered, message = _evaluate(alert, value)
            if triggered:
                _fire_alert(alert, value, message)
                fired += 1
        except Exception as exc:
            logger.warning("[SMART ALERT] Error checking alert %d: %s", alert.id, exc)

    return fired


def _read_live_value(alert) -> Optional[float]:
    """Get the current value for this alert's condition."""
    from optionchain import data_cache

    ctype = alert.condition_type
    instrument = alert.instrument.upper()

    try:
        if ctype in ("SPOT_CROSS_ABOVE", "SPOT_CROSS_BELOW"):
            dc = data_cache.get(instrument)
            return float(dc["spot"]) if dc and dc.get("spot") else None

        if ctype in ("PCR_ABOVE", "PCR_BELOW"):
            dc = data_cache.get(instrument)
            return float(dc["pcr"]) if dc and dc.get("pcr") else None

        if ctype in ("VIX_ABOVE", "VIX_BELOW"):
            dc = data_cache.get(instrument)
            if dc and dc.get("vix"):
                return float(dc["vix"])
            # Fallback to VIXIndicator
            from marketdata.models_indicators import VIXIndicator
            row = VIXIndicator.objects.order_by("-date").first()
            return float(row.vix_value) if row else None

        if ctype in ("IV_RANK_ABOVE", "IV_RANK_BELOW"):
            from marketdata.safety_calculations import compute_safety_score
            data = compute_safety_score(instrument)
            return float(data.get("iv_rank", 50))

        if ctype == "SCAN_SIGNAL":
            from autotrade.models import ScanResult
            latest = ScanResult.objects.filter(instrument=instrument).order_by("-scanned_at").first()
            if latest and latest.direction in ("LONG", "SHORT"):
                return float(latest.score)
            return None

        if ctype == "SIGNAL_DIRECTION":
            from accounts.models import TradeSignal
            latest = (
                TradeSignal.objects.filter(index=instrument)
                .exclude(direction="WAIT")
                .order_by("-generated_at")
                .first()
            )
            if not latest:
                return None
            # Return 1.0 for CE, -1.0 for PE so we can do threshold comparison in _evaluate
            if alert.direction_filter and latest.direction != alert.direction_filter:
                return None
            # Provenance for the message and delivery payloads. SIGNAL_DIRECTION is
            # all-source by contract, so the recipient must be told *which* engine
            # fired. Read straight off the row we already fetched — no extra query.
            # Transient instance state, deliberately not persisted (no migration).
            alert._signal_source = latest.strategy_source
            alert._signal_id = latest.pk
            alert._signal_confidence = latest.confidence
            return 1.0

    except Exception as exc:
        logger.debug("[SMART ALERT] _read_live_value failed for alert %d: %s", alert.id, exc)

    return None


def _evaluate(alert, value: float) -> tuple[bool, str]:
    """Return (triggered, human-readable message)."""
    ctype = alert.condition_type
    thresh = alert.threshold_value or 0
    instrument = alert.instrument

    # Cross conditions need prev-value tracking
    if ctype == "SPOT_CROSS_ABOVE":
        prev = alert._prev_value
        triggered = (prev is not None and prev <= thresh and value > thresh)
        _update_prev(alert, value)
        return triggered, f"🚀 {instrument} spot crossed ABOVE {thresh:,.0f} — now {value:,.0f}"

    if ctype == "SPOT_CROSS_BELOW":
        prev = alert._prev_value
        triggered = (prev is not None and prev >= thresh and value < thresh)
        _update_prev(alert, value)
        return triggered, f"🔻 {instrument} spot crossed BELOW {thresh:,.0f} — now {value:,.0f}"

    if ctype == "IV_RANK_ABOVE":
        return value > thresh, f"📈 {instrument} IV Rank {value:.0f} crossed above {thresh:.0f}"

    if ctype == "IV_RANK_BELOW":
        return value < thresh, f"📉 {instrument} IV Rank {value:.0f} crossed below {thresh:.0f}"

    if ctype == "PCR_ABOVE":
        return value > thresh, f"📊 {instrument} PCR {value:.2f} is above {thresh:.2f} (bearish)"

    if ctype == "PCR_BELOW":
        return value < thresh, f"📊 {instrument} PCR {value:.2f} is below {thresh:.2f} (bullish)"

    if ctype == "VIX_ABOVE":
        return value > thresh, f"⚠️ VIX {value:.1f} is above {thresh:.1f} — high fear"

    if ctype == "VIX_BELOW":
        return value < thresh, f"✅ VIX {value:.1f} is below {thresh:.1f} — low fear"

    if ctype == "SCAN_SIGNAL":
        return value >= thresh, f"🔍 Scanner signal on {instrument} (score {value:.0f})"

    if ctype == "SIGNAL_DIRECTION":
        from autotrade.signal_tracking import source_label
        direction_label = alert.direction_filter or "CE/PE"
        # Existing wording preserved; source appended in brackets.
        return True, (
            f"📡 Signal engine fired {direction_label} on {instrument} "
            f"({source_label(getattr(alert, '_signal_source', None))})"
        )

    return False, ""


def _update_prev(alert, value: float):
    """Update _prev_value for cross-detection without triggering save overhead."""
    try:
        type(alert).objects.filter(pk=alert.pk).update(_prev_value=value)
    except Exception:
        pass


def _fire_alert(alert, value: float, message: str):
    """Deliver the alert and update status."""
    from django.utils import timezone

    logger.info("[SMART ALERT] Firing alert %d '%s': %s", alert.id, alert.name, message)

    # Provenance of the signal that satisfied SIGNAL_DIRECTION. Set by
    # _read_live_value; absent for every other condition type.
    _src = getattr(alert, "_signal_source", None)
    _sig_id = getattr(alert, "_signal_id", None)
    _conf = getattr(alert, "_signal_confidence", None)

    # Telegram
    if alert.notify_telegram:
        try:
            from accounts.telegram_service import send_message_to_user
            full_msg = (
                f"🔔 *StrykeX Alert: {alert.name}*\n"
                f"{message}\n"
                + (f"_Source: {_src}_\n" if _src else "")
                + f"_Alert ID #{alert.id}_"
            )
            send_message_to_user(alert.user, full_msg)
        except Exception as exc:
            logger.debug("[SMART ALERT] Telegram delivery failed: %s", exc)

    # Email
    if alert.notify_email:
        try:
            from django.core.mail import send_mail
            body = message if not _src else f"{message}\n\nSource: {_src}"
            send_mail(
                subject=f"[StrykeX Alert] {alert.name}",
                message=body,
                from_email="alerts@strykex.ai",
                recipient_list=[alert.user.email],
                fail_silently=True,
            )
        except Exception as exc:
            logger.debug("[SMART ALERT] Email delivery failed: %s", exc)

    # Outbound webhook
    if alert.notify_webhook:
        try:
            from accounts.models import OutboundWebhook
            import json
            payload = {
                "event": "smart_alert",
                "alert_id": alert.id,
                "alert_name": alert.name,
                "instrument": alert.instrument,
                "condition": alert.condition_type,
                "value": value,
                "message": message,
            }
            if _src:
                payload["strategy_source"] = _src
                if _sig_id is not None:
                    payload["signal_id"] = _sig_id
                if _conf:
                    payload["confidence"] = _conf
            for wh in OutboundWebhook.objects.filter(user=alert.user, is_active=True):
                try:
                    import requests as _req
                    _req.post(wh.url, json=payload, timeout=5, headers={"Content-Type": "application/json"})
                except Exception:
                    pass
        except Exception as exc:
            logger.debug("[SMART ALERT] Webhook delivery failed: %s", exc)

    # Update alert state
    now = timezone.now()
    alert.fired_count += 1
    alert.last_fired_at = now

    if alert.repeat:
        alert.save(update_fields=["fired_count", "last_fired_at"])
    else:
        alert.status = "fired"
        alert.save(update_fields=["fired_count", "last_fired_at", "status"])
