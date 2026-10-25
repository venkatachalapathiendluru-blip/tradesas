"""One NSE calendar everywhere (2026-10-16).

accounts.signal_engine._india_holidays used holidays.India(state="MH") —
Maharashtra public holidays. It put Dussehra on Thu 15 Oct 2026 (NSE trading
holiday: Tue 20 Oct), so on 15 Oct the main engine logged "Market closed /
holiday — skipping signal generation" all session and the Signal Log filed the
day's signals as non-trading "demo" rows. Trade Now used the national list.
All now read marketdata.holidays (the calendar the order gates use).
"""
import datetime as dt
from unittest import mock

import pytest
import pytz

IST = pytz.timezone("Asia/Kolkata")
THU_15 = dt.date(2026, 10, 15)
TUE_20 = dt.date(2026, 10, 20)


def _frozen(module, when):
    """Patch ``module.datetime`` (imported as ``from datetime import datetime``)."""
    class _DT(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return when.astimezone(tz) if tz else when.replace(tzinfo=None)

    return mock.patch.object(module, "datetime", _DT)


def test_signal_engine_calendar_is_the_nse_calendar():
    from accounts.signal_engine import _india_holidays
    from marketdata.holidays import get_holidays

    h = _india_holidays()
    assert h == get_holidays()
    assert THU_15 not in h
    assert TUE_20 in h          # NSE Dussehra (name may be generic in a fresh cache)


def test_main_engine_market_open_on_15_oct():
    from accounts import signal_engine as se

    with _frozen(se, IST.localize(dt.datetime(2026, 10, 15, 10, 30))):
        assert se._market_open() is True


def test_main_engine_closed_on_nse_dussehra():
    from accounts import signal_engine as se

    with _frozen(se, IST.localize(dt.datetime(2026, 10, 20, 10, 30))):
        assert se._market_open() is False
        assert se.get_india_market_status()["status"] == "HOLIDAY"


def test_trade_now_session_uses_nse_calendar():
    from dashboard import trade_now_view as tn

    with _frozen(tn, IST.localize(dt.datetime(2026, 10, 15, 11, 0))):
        assert tn.get_market_session()["session"] != "HOLIDAY"
    with _frozen(tn, IST.localize(dt.datetime(2026, 10, 20, 11, 0))):
        assert tn.get_market_session()["session"] == "HOLIDAY"


@pytest.mark.django_db
def test_signal_log_lists_15_oct_signals_in_history(client, django_user_model):
    from accounts.models import TradeSignal

    s = TradeSignal.objects.create(
        index="NIFTY", direction="CE", strategy_source="SCALP", signal_type="SCALP", confidence="HIGH",
        confidence_score=80, spot=22850, atm=22850, strike=22850, entry_lo=134.9, entry_hi=137.7,
        target1=149.9, target2=164.0, stop_loss=125.4, pcr=1.0, vix=14.7, outcome="WIN_T2")
    TradeSignal.objects.filter(pk=s.pk).update(generated_at=IST.localize(dt.datetime(2026, 10, 15, 10, 5)))

    u = django_user_model.objects.create_user("siglog_cal", password="x", is_staff=True)  # staff = Pro
    client.force_login(u)
    resp = client.get("/signal-log/?index=ALL&window=ALL")
    assert resp.status_code == 200
    ctx = resp.context
    assert s.pk in [r["id"] for r in ctx["history_rows"]]
    assert s.pk not in [r["id"] for r in ctx["demo_rows"]]
