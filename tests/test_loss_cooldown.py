"""Cross-engine pause after a loss (marketdata.secondary_signal_tasks.loss_cooldown_blocks)."""
import datetime

import pytest
from django.utils import timezone

from accounts.models import TradeSignal
from marketdata import secondary_signal_tasks as sst


def _signal(source="SCALP", side="CE", outcome="LOSS", pnl=-10.0, mins_ago=10):
    return TradeSignal.objects.create(
        index="SENSEX", direction=side, strike=73100, strategy_source=source,
        spot=73100, atm=73100, pcr=1.0, vix=14.0, confidence="HIGH",
        entry_lo=280, entry_hi=290, target1=320, target2=350, stop_loss=260,
        outcome=outcome, pnl_pct=pnl,
        resolved_at=timezone.now() - datetime.timedelta(minutes=mins_ago),
    )


@pytest.mark.django_db
@pytest.mark.parametrize("mode,blocked", [("on", True), ("shadow", False), ("off", False)])
def test_other_engines_loss_pauses_the_side(settings, mode, blocked):
    """14 Oct: SCALP lost SENSEX CE at 12:25, TREND bought it again at 12:45."""
    settings.LOSS_COOLDOWN_MODE = mode
    _signal(source="SCALP")
    assert sst.loss_cooldown_blocks("SENSEX", "CE", "TREND") is blocked


@pytest.mark.django_db
@pytest.mark.parametrize("kw", [
    {"mins_ago": 45},                         # outside the 30-min pause
    {"side": "PE"},                           # other side
    {"outcome": "WIN_T1", "pnl": 12.0},       # a win
    {"outcome": "EXPIRED", "pnl": 3.0},       # time exit in profit
    {"source": "NIGHTPLAN"},                  # overnight thesis, not intraday
])
def test_pause_only_follows_a_recent_intraday_loss_on_that_side(settings, kw):
    settings.LOSS_COOLDOWN_MODE = "on"
    _signal(**kw)
    assert sst.loss_cooldown_blocks("SENSEX", "CE", "TREND") is False


@pytest.mark.django_db
def test_losing_time_exit_counts_as_a_loss(settings):
    settings.LOSS_COOLDOWN_MODE = "on"
    _signal(outcome="EXPIRED", pnl=-4.0)
    assert sst.loss_cooldown_blocks("SENSEX", "CE", "SCALP") is True


@pytest.mark.django_db
def test_window_follows_setting(settings):
    settings.LOSS_COOLDOWN_MODE = "on"
    settings.LOSS_COOLDOWN_MIN = 60
    _signal(mins_ago=45)
    assert sst.loss_cooldown_blocks("SENSEX", "CE", "TREND") is True


@pytest.mark.django_db
def test_replay_split_uses_the_live_rule():
    """backtesting.signal_replay.loss_cooldown_split pauses exactly what the gate would."""
    from backtesting import signal_replay as sr

    _signal(source="SCALP", mins_ago=20)
    again = _signal(source="TREND", outcome="LOSS", mins_ago=-60)   # generated after the loss
    again.generated_at = timezone.now() - datetime.timedelta(minutes=10)
    again.save(update_fields=["generated_at"])
    first = TradeSignal.objects.exclude(id=again.id).get()
    first.generated_at = timezone.now() - datetime.timedelta(minutes=40)
    first.save(update_fields=["generated_at"])
    kept, paused = sr.loss_cooldown_split([{"signal_id": first.id}, {"signal_id": again.id}], 30)
    assert [t["signal_id"] for t in paused] == [again.id]
    assert [t["signal_id"] for t in kept] == [first.id]


@pytest.mark.django_db
def test_gate_checks_the_pause_last(settings, monkeypatch):
    """A shadow 'would block' line must mean every other guard passed."""
    settings.LOSS_COOLDOWN_MODE = "on"
    _signal(source="SCALP")
    monkeypatch.setattr(sst, "_tape_alignment_ok", lambda *a: False)
    called = []
    monkeypatch.setattr(sst, "loss_cooldown_blocks", lambda *a: called.append(a) or True)
    assert sst.gate_allows_signal("SENSEX", "CE", "SCALP") is False
    assert called == []
