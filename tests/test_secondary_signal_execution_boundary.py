"""Secondary signal evidence must not enter the execution pipeline."""

from unittest.mock import Mock, patch

import pytest
from django.utils import timezone

from accounts.models import TradeSignal
from accounts.tasks import generate_trade_signals
from marketdata.secondary_signal_tasks import _gated_create


def _create_args():
    return dict(
        index="NIFTY",
        side="CE",
        strike=23650,
        prem=150.0,
        entry_lo=148.0,
        entry_hi=152.0,
        sl=105.0,
        t1=210.0,
        t2=250.0,
        vix=15.0,
        pcr=0.9,
        spot=23650.0,
        atm=23650,
        confidence="HIGH",
        confidence_score=80,
        signal_type="SCALP",
        strategy_source="SCALP",
        label="Quick Scalp Signal",
        reason="test supporting evidence",
    )


def test_secondary_signal_persists_as_evidence_without_autotrade_dispatch():
    created = Mock()

    with (
        patch("marketdata.secondary_signal_tasks._tape_alignment_ok", return_value=True),
        patch(
            "marketdata.signal_quality_gate.confirm_signal_quality",
            return_value={"verdict": "APPROVE", "note": "", "used_llm": False},
        ),
        patch("accounts.models.TradeSignal.objects.create", created),
        patch("autotrade.tasks.execute_auto_trade") as execute_auto_trade,
    ):
        result = _gated_create(**_create_args())

    assert result is True
    created.assert_called_once()
    assert created.call_args.kwargs["strategy_source"] == "SCALP"
    execute_auto_trade.delay.assert_not_called()


def test_secondary_signal_does_not_reach_broker_intent():
    with (
        patch("marketdata.secondary_signal_tasks._tape_alignment_ok", return_value=True),
        patch(
            "marketdata.signal_quality_gate.confirm_signal_quality",
            return_value={"verdict": "APPROVE", "note": "", "used_llm": False},
        ),
        patch("accounts.models.TradeSignal.objects.create"),
        patch("autotrade.tasks.execute_auto_trade") as execute_auto_trade,
        patch("autotrade.services.fast_orders.FastExecEngine.execute_for_user") as broker_intent,
    ):
        assert _gated_create(**_create_args()) is True

    execute_auto_trade.delay.assert_not_called()
    broker_intent.assert_not_called()


@pytest.mark.django_db
def test_canonical_generation_fanout_ignores_recent_secondary_rows():
    trend = TradeSignal.objects.create(
        index="NIFTY",
        direction="CE",
        confidence="HIGH",
        confidence_score=80,
        spot=23650,
        atm=23650,
        strike=23650,
        entry_lo=148,
        entry_hi=152,
        target1=210,
        target2=250,
        stop_loss=105,
        pcr=0.9,
        vix=15,
        outcome="PENDING",
        strategy_source="TREND",
    )
    secondary = TradeSignal.objects.create(
        index="NIFTY",
        direction="CE",
        confidence="HIGH",
        confidence_score=80,
        spot=23650,
        atm=23650,
        strike=23650,
        entry_lo=148,
        entry_hi=152,
        target1=210,
        target2=250,
        stop_loss=105,
        pcr=0.9,
        vix=15,
        outcome="PENDING",
        signal_type="SCALP",
        strategy_source="SMARTMONEY",
    )
    now = timezone.now()
    TradeSignal.objects.filter(pk__in=[trend.pk, secondary.pk]).update(generated_at=now)

    with (
        patch("accounts.signal_engine.generate_signals_now", return_value=1),
        patch("accounts.tasks.send_telegram_alerts.delay"),
        patch("copytrade.tasks.copy_trade_signal.delay") as copy_delay,
        patch("accounts.tasks.fire_webhook_event") as webhook_event,
    ):
        generate_trade_signals()

    copy_delay.assert_called_once_with(trend.pk)
    assert webhook_event.call_count == 1
    assert webhook_event.call_args.args[1]["id"] == trend.pk
