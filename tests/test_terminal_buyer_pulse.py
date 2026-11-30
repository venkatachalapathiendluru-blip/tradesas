"""Trade terminal: buyer pulse panel + main-engine marker filter."""
import pytest
from django.contrib.auth.models import User
from django.utils import timezone

from accounts.models import TradeSignal


@pytest.mark.django_db
def test_signal_chart_markers_carry_engine_source(client):
    client.force_login(User.objects.create_user("bp_user", password="x"))
    for src in ("TREND", "SCALP"):
        TradeSignal.objects.create(
            index="NIFTY", direction="CE", confidence="HIGH", confidence_score=70,
            spot=22600, atm=22600, strike=22600, entry_lo=100, entry_hi=105,
            target1=120, target2=140, stop_loss=80, pcr=1, vix=13,
            outcome="PENDING", strategy_source=src, generated_at=timezone.now(),
        )
    data = client.get("/marketdata/api/signal-chart/?index=NIFTY&interval=5").json()
    assert {m["source"] for m in data["markers"]} >= {"TREND", "SCALP"}


@pytest.mark.django_db
def test_terminal_renders_buyer_pulse(client):
    client.force_login(User.objects.create_user("bp_user2", password="x"))
    html = client.get("/marketdata/trade-terminal/?index=NIFTY").content.decode()
    assert 'id="bp-sec"' in html and "toggleTrendOnly" in html
