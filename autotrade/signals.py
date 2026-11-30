"""
autotrade/signals.py

Default AutoTradeProfile on user creation, and opted-in signal-source
dispatch. (The StrategyDeployment → futures_enabled receiver was removed
with futures trading, 20 Oct 2026.)
"""

import logging

from django.db.models.signals import post_save
from django.dispatch import receiver
from django.contrib.auth import get_user_model

logger = logging.getLogger(__name__)


@receiver(post_save, sender=get_user_model())
def create_default_autotrade_profile(sender, instance, created, **kwargs):
    """Provision the safe-default profile required by signal paper fan-out."""
    if not created:
        return
    try:
        from autotrade.models import AutoTradeProfile

        AutoTradeProfile.objects.get_or_create(user=instance)
    except Exception as e:
        logger.warning(
            "Could not create AutoTradeProfile for new user %s: %s",
            instance.pk,
            e,
        )


@receiver(post_save, sender="accounts.TradeSignal")
def dispatch_opted_in_signal_sources(sender, instance, created, **kwargs):
    """Non-TREND engines reach AutoTrade only for users who ticked them
    (AutoTradeProfile.signal_sources) — see services/signal_sources.py."""
    if not created:
        return
    try:
        from django.db import transaction

        from autotrade.services.signal_sources import dispatch_opted_in_signal

        transaction.on_commit(lambda: dispatch_opted_in_signal(instance))
    except Exception as e:
        logger.warning("signal-source dispatch failed for %s: %s", instance.pk, e)


@receiver(post_save, sender="autotrade.AutoTrade")
def queue_trade_order_alert(sender, instance, created, **kwargs):
    """Queue a Telegram order alert when a trade opens or closes."""
    fields = kwargs.get("update_fields")
    if not (created or fields is None or "status" in fields):
        return  # e.g. notes / extremes updates — status untouched
    event = {"OPEN": "OPEN", "CLOSED": "CLOSED"}.get(instance.status)
    if not event:
        return
    try:
        from django.db import transaction

        from autotrade.tasks import notify_trade_event

        transaction.on_commit(lambda: notify_trade_event.delay(instance.pk, event))
    except Exception as e:
        logger.warning("order alert queue failed for trade %s: %s", instance.pk, e)
