"""
autotrade/signals.py

Ensures a user's AutoTradeProfile.futures_enabled flag flips on automatically
the moment they deploy their first strategy — this flag is a hard gate in
strategy/futures_runner.py:_process_deployment() (it silently `return False`s
for every deployment otherwise), but none of the three StrategyDeployment
creation paths in autotrade/views.py ever set it. Without this, an activated
"bot" sits in the WAITING state forever and the Celery run_algo_engine task
logs it as skipped on every 5-minute tick, with no visible error anywhere.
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


@receiver(post_save, sender="autotrade.StrategyDeployment")
def enable_futures_execution_on_deploy(sender, instance, created, **kwargs):
    if not created:
        return
    try:
        from autotrade.models import AutoTradeProfile

        profile, _ = AutoTradeProfile.objects.get_or_create(user=instance.user)
        # Never override a kill switch: RMS deliberately sets
        # futures_enabled=False when the user (or a circuit breaker) kills
        # trading — a new deployment must not silently re-arm execution.
        # The user has to clear the kill switch explicitly first; the
        # deployment stays WAITING until then, which is the correct state.
        if profile.kill_switch:
            logger.info(
                "Deployment %d created for %s but kill switch is active — "
                "NOT auto-enabling futures_enabled",
                instance.id, instance.user.username,
            )
            return
        if not profile.futures_enabled:
            profile.futures_enabled = True
            profile.save(update_fields=["futures_enabled"])
            logger.info(
                "Enabled futures_enabled on AutoTradeProfile for %s (triggered by deployment %d)",
                instance.user.username, instance.id,
            )
    except Exception as e:
        logger.warning("Could not auto-enable futures_enabled for deployment %d: %s", instance.id, e)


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
