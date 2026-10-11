"""Open Trades page: performance & lessons (autotrade/services/performance.py)
and TradeSignal refs labelled by their real engine."""
import datetime
from decimal import Decimal

import pytest
from django.contrib.auth.models import User
from django.utils import timezone

from accounts.models import TradeSignal
from autotrade.models import AutoTrade
from autotrade.services.performance import compute
from autotrade.signal_tracking import _TS_SOURCE_CACHE, engine_label_from_ref


def _sig(src):
    return TradeSignal.objects.create(
        index="NIFTY", direction="PE", confidence="HIGH", confidence_score=70, spot=22600, atm=22600,
        strike=22600, entry_lo=100, entry_hi=105, target1=120, target2=140, stop_loss=80, pcr=1, vix=13,
        outcome="LOSS", strategy_source=src)


def _trade(user, ref, entry, exit_, best, reason, hour=10):
    when = timezone.now().replace(hour=hour - 5, minute=30) - datetime.timedelta(days=1)  # IST hour
    t = AutoTrade.objects.create(
        user=user, index="NIFTY", strike=22600, option_type="PE", lots=1, lot_size=65, quantity=65,
        entry_price=Decimal(entry), exit_price=Decimal(exit_), sl_price=Decimal(entry * 0.75),
        target_price=Decimal(entry * 1.35), pnl=Decimal((exit_ - entry) * 65), net_pnl=Decimal((exit_ - entry) * 65),
        status="CLOSED", exit_reason=reason, paper_trade=True, signal_ref=ref,
        max_favorable_ltp=Decimal(best), max_adverse_ltp=Decimal(min(entry, exit_)))
    AutoTrade.objects.filter(pk=t.pk).update(created_at=when, closed_at=when + datetime.timedelta(minutes=40))
    return t


@pytest.mark.django_db
def test_tradesignal_ref_uses_the_signals_engine():
    _TS_SOURCE_CACHE.clear()
    s = _sig("VOLPROFILE")
    assert engine_label_from_ref(f"TradeSignal:{s.pk}") == "Volume Profile"


@pytest.mark.django_db
def test_performance_capture_and_lessons():
    u = User.objects.create_user("perf_user", password="x")
    ref = f"TradeSignal:{_sig('TREND').pk}"
    for _ in range(3):   # trailing stop gives most of the move back
        _trade(u, ref, 100, 104, 140, "TRAIL_SL")
    for _ in range(3):   # time-stop: was green, closed red
        _trade(u, ref, 100, 90, 115, "TIMESTOP", hour=9)
    p = compute(u, "7d")
    assert p["n"] == 6 and p["wins"] == 3
    rows = {r["code"]: r for r in p["capture"]["rows"]}
    assert rows["TRAIL_SL"]["pct"] == 10          # 4 of 40 points kept
    assert rows["TIMESTOP"]["got"] < 0 < rows["TIMESTOP"]["peak"]
    texts = " ".join(l["text"] for l in p["lessons"])
    assert "Trailing stop exits kept only 10%" in texts and "Time-stop exits: 3 trades" in texts


@pytest.mark.django_db
def test_open_trades_page_renders_results(client):
    u = User.objects.create_user("perf_user2", password="x", is_staff=True)
    _trade(u, "WAR_ROOM_TICKET:TREND", 100, 120, 130, "TARGET")
    client.force_login(u)
    html = client.get("/autotrade/open-trades/?period=30d").content.decode()
    assert "Your results" in html and "Profit captured" in html and "best +₹" in html
