"""Points captured — "entry 100 → target 155 = +55 pts" — on every buyer surface
(20 Oct 2026). Same entry as the P&L %: range midpoint for signals, the fill
for trades."""
import datetime as dt
from types import SimpleNamespace

import pytest
from django.template import Context, Template
from django.utils import timezone

from accounts.signal_pnl import fmt_points, points, signal_points


def test_points_arithmetic_and_format():
    assert points(100, 155) == 55 and fmt_points(points(100, 155)) == "+55 pts"
    assert fmt_points(points(100, 80)) == "−20 pts"           # true minus sign
    assert signal_points(95, 105, 112.5) == 12.5               # midpoint 100
    assert fmt_points(12.25) == "+12.25 pts" and fmt_points(0) == "0 pts"
    assert points(None, 10) is None and points(0, 10) is None and fmt_points(None) == ""


def test_template_tags():
    html = Template("{% load points_tags %}{% pts 100 155 %}|{% sig_pts 95 105 80 %}|{{ v|points_text }}").render(
        Context({"v": -7.5}))
    assert "+55 pts" in html and "#22c55e" in html
    assert "−20 pts" in html and "#ef4444" in html
    assert html.endswith("−7.5 pts")


def _signal(**kw):
    from accounts.models import TradeSignal

    base = dict(index="NIFTY", direction="CE", strategy_source="TREND", confidence="HIGH", confidence_score=70,
                spot=23150, atm=23150, strike=23150, entry_lo=95, entry_hi=105, stop_loss=75, target1=135,
                target2=165, pcr=1.0, vix=14, valid_until=timezone.now() + dt.timedelta(hours=1))
    base.update(kw)
    s = TradeSignal.objects.create(**base)
    # 10:30 IST on the last TRADING day — "yesterday" broke on 21 Oct 2026
    # because 20 Oct was an exchange holiday (holiday rows are excluded).
    from marketdata.expiry_calendar import prev_trading_day

    day = prev_trading_day(timezone.localdate() - dt.timedelta(days=1), max_lookback=10)
    TradeSignal.objects.filter(pk=s.pk).update(
        generated_at=timezone.make_aware(dt.datetime.combine(day, dt.time(10, 30))))
    s.refresh_from_db()
    return s


@pytest.mark.django_db
def test_signal_log_shows_captured_and_planned_points(admin_client):
    sig = _signal(outcome="WIN_T1", exit_price=155, pnl_pct=55.0, resolved_at=timezone.now())
    r = admin_client.get("/signal-log/?calls=all&range=7d")
    assert r.status_code == 200
    html = r.content.decode()
    assert "+55 pts" in html          # captured: exit 155 − entry 100
    assert "CE points" in html and "PE points" in html   # side split (CE +55, PE 0)
    assert "+35 pts" in html          # planned to T1 (135)
    # planned to the stop as STORED (the model caps stops, e.g. 75 → 88)
    assert fmt_points(signal_points(95, 105, sig.stop_loss)) in html


def test_trade_table_shows_points():
    from django.template.loader import render_to_string

    t = dict(entry_time="10:05", contract="NIFTY 23150", contract_base="NIFTY 23150", option_type="CE", paper=True,
             strategy="", qty=65, entry_price=100.0, exit_time="11:00", exit_price=155.0, is_open=False,
             spent=6500, received=10075, pnl=3575, pnl_pct=55.0, peak_pnl=None, status_label="T1", legs=None)
    html = render_to_string("autotrade/_trade_table.html", {"tt_groups": [{"label": "", "pnl": None, "trades": [t]}]})
    assert "+55 pts" in html


def test_telegram_entry_and_target_alerts_show_points():
    from accounts.telegram_service import fmt_entry_signal, fmt_target_hit

    alert = SimpleNamespace(index="NIFTY", direction="CE", strike=23150, entry_lo=95, entry_hi=105, target1=135,
                            target2=165, stop_loss=75, confidence=70, vix_at_signal=14, rr_ratio=1.4, target=135)
    msg = fmt_entry_signal(alert)
    assert "+35 pts" in msg and "+65 pts" in msg and "−25 pts" in msg
    hit = fmt_target_hit(alert, "TARGET1", 140)
    assert "+35 pts" in hit           # 140 − entry_hi 105, same base as its % line


@pytest.mark.django_db
def test_public_track_record_totals_points(monkeypatch):
    from accounts import track_record

    monkeypatch.setattr(track_record, "tracking_start", lambda: dt.date(2020, 1, 1))
    _signal(outcome="WIN_T1", exit_price=155, pnl_pct=55.0, resolved_at=timezone.now())
    with monkeypatch.context() as m:
        m.setattr("accounts.official_call._callable_engines", lambda: {"TREND"})
        data = track_record.build()
    assert data["points_total"] == 55 and data["recent"][0]["points"] == 55
