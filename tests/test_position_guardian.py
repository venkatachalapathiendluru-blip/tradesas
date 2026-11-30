"""Position guardian (autotrade/services/position_guardian.py): read-only
Telegram warnings. Upstox and Telegram are mocked — no orders, no messages."""
import datetime as dt
from decimal import Decimal
from unittest.mock import patch

import pytest
import pytz
from django.contrib.auth.models import User
from django.core.cache import cache

from accounts.models import UserProfile
from autotrade.models import AutoTradeProfile
from autotrade.services import broker_account as ba
from autotrade.services import position_guardian as pg

IST = pytz.timezone("Asia/Kolkata")
NOW = IST.localize(dt.datetime(2026, 10, 22, 11, 0))      # Thursday, in session
KEY = "NSE_FO|51354"


def _pos(qty=260, avg=174.5, ltp=150.0, pnl=-6370.0, key=KEY):
    return {"symbol": "NIFTY26OCT23050CE", "qty": qty, "is_open": qty != 0, "avg_price": avg,
            "ltp": ltp, "pnl": pnl, "instrument_key": key}


def _positions(rows, day_pnl=None, ok=True):
    return {"ok": ok, "rows": rows,
            "day_pnl": sum(r["pnl"] for r in rows) if day_pnl is None else day_pnl}


def _stop(key=KEY, otype="SL", side="SELL", status="trigger pending"):
    return {"order_id": "SL1", "instrument_key": key, "side": side, "order_type": otype,
            "status": status, "qty": 260}


@pytest.fixture
def user(db):
    u = User.objects.create_user("pg_user", password="x", is_staff=True)   # staff ⇒ entitled
    prof, _ = UserProfile.objects.get_or_create(user=u)
    prof.telegram_chat_id = "555"
    prof.save()
    p, _ = AutoTradeProfile.objects.get_or_create(user=u)
    p.broker, p.upstox_access_token, p.daily_loss_limit = "upstox", "tok", Decimal("3000")
    p.save()
    cache.delete_many([f"broker_positions:{u.pk}", f"broker_orders:{u.pk}"])
    try:
        cache.delete_pattern("pos_guard:*")
    except Exception:
        pass
    return u


@pytest.fixture
def sent():
    msgs = []
    with patch("accounts.telegram_service.send", side_effect=lambda chat, text, *a, **k: msgs.append((chat, text)) or True):
        yield msgs


def _run(positions, orders):
    with patch.object(ba, "fetch_positions", return_value=positions), \
         patch.object(ba, "fetch_pending_orders", return_value=orders), \
         patch.object(ba, "_svc", side_effect=AssertionError("no direct Upstox call")):
        return pg.run(now=NOW)


def test_no_stop_alert_once_per_day(user, sent):
    out = _run(_positions([_pos(ltp=170.0, pnl=-1170.0)]), {"ok": True, "rows": []})
    assert out["alerts"] == 1 and len(sent) == 1
    chat, text = sent[0]
    assert chat == "555"
    assert "No stop-loss" in text and "NIFTY26OCT23050CE × 260" in text
    assert "/autotrade/open-trades/" in text and "Avg 174.5 → LTP 170" in text
    assert "−4.5 pts" in text and "-₹1,170" in text
    _run(_positions([_pos(ltp=170.0, pnl=-1170.0)]), {"ok": True, "rows": []})
    assert len(sent) == 1                                 # deduped


@pytest.mark.parametrize("order", [_stop(), _stop(otype="SL-M")])
def test_waiting_stop_means_no_alert(user, sent, order):
    _run(_positions([_pos(ltp=170.0, pnl=-1170.0)]), {"ok": True, "rows": [order]})
    assert sent == []


@pytest.mark.parametrize("order", [
    _stop(otype="LIMIT"),                       # a target, not a stop
    _stop(side="BUY"),
    _stop(key="NSE_FO|999"),                    # another contract
    _stop(status="cancelled"),
])
def test_orders_that_are_not_a_stop_still_alert(user, sent, order):
    _run(_positions([_pos(ltp=170.0, pnl=-1170.0)]), {"ok": True, "rows": [order]})
    assert len(sent) == 1 and "No stop-loss" in sent[0][1]


def test_unknown_order_book_never_claims_no_stop(user, sent):
    _run(_positions([_pos(ltp=170.0, pnl=-1170.0)]), {"ok": False, "rows": []})
    assert sent == []


def test_short_and_closed_positions_are_ignored(user, sent):
    _run(_positions([_pos(qty=-65, ltp=100, pnl=0), _pos(qty=0, ltp=10, pnl=0)], day_pnl=0),
         {"ok": True, "rows": []})
    assert sent == []


def test_drawdown_30_then_50_each_once(user, sent):
    stop = {"ok": True, "rows": [_stop()]}
    _run(_positions([_pos(avg=100, ltp=69, pnl=-100)]), stop)
    assert len(sent) == 1 and "down 31%" in sent[0][1] and "≥30%" in sent[0][1]
    _run(_positions([_pos(avg=100, ltp=65, pnl=-100)]), stop)
    assert len(sent) == 1                                 # 30% already sent
    _run(_positions([_pos(avg=100, ltp=49, pnl=-100)]), stop)
    assert len(sent) == 2 and "≥50%" in sent[1][1]
    _run(_positions([_pos(avg=100, ltp=40, pnl=-100)]), stop)
    assert len(sent) == 2


def test_straight_past_50_sends_only_the_50_warning(user, sent):
    stop = {"ok": True, "rows": [_stop()]}
    _run(_positions([_pos(avg=100, ltp=45, pnl=-100)]), stop)
    _run(_positions([_pos(avg=100, ltp=60, pnl=-100)]), stop)   # bounced back to −40%
    assert len(sent) == 1 and "≥50%" in sent[0][1]


def test_daily_loss_limit_once(user, sent):
    stop = {"ok": True, "rows": [_stop()]}
    _run(_positions([_pos(avg=100, ltp=90, pnl=-3200)]), stop)
    assert len(sent) == 1 and "Daily loss limit" in sent[0][1]
    assert "-₹3,200" in sent[0][1] and "₹3,000" in sent[0][1]
    _run(_positions([_pos(avg=100, ltp=90, pnl=-5000)]), stop)
    assert len(sent) == 1


def test_daily_loss_counts_closed_trades_too(user, sent):
    _run(_positions([_pos(qty=0, ltp=10, pnl=-3000)]), {"ok": True, "rows": []})
    assert len(sent) == 1 and "Daily loss limit" in sent[0][1]


def test_zero_loss_limit_is_skipped(user, sent):
    AutoTradeProfile.objects.filter(user=user).update(daily_loss_limit=0)
    _run(_positions([_pos(avg=100, ltp=90, pnl=-9000)]), {"ok": True, "rows": [_stop()]})
    assert sent == []


def test_failed_send_is_retried_next_minute(user):
    calls = []
    with patch("accounts.telegram_service.send", side_effect=lambda c, t, *a, **k: calls.append(t) and False):
        _run(_positions([_pos(ltp=170.0, pnl=-1170.0)]), {"ok": True, "rows": []})
        _run(_positions([_pos(ltp=170.0, pnl=-1170.0)]), {"ok": True, "rows": []})
    assert len(calls) == 2


@pytest.mark.parametrize("field,value", [
    ("telegram_chat_id", ""), ("notify_telegram", False), ("notify_order_alerts", False),
])
def test_alert_settings_are_respected(user, sent, field, value):
    UserProfile.objects.filter(user=user).update(**{field: value})
    out = _run(_positions([_pos(ltp=170.0, pnl=-5000)]), {"ok": True, "rows": []})
    assert out["users"] == 0 and sent == []


def test_no_active_plan_no_alert(user, sent):
    User.objects.filter(pk=user.pk).update(is_staff=False)
    out = _run(_positions([_pos(ltp=170.0, pnl=-5000)]), {"ok": True, "rows": []})
    assert out["users"] == 0 and sent == []


def test_blocked_chat_and_unconnected_profile_skip_upstox(user, sent):
    from accounts import telegram_access as acc

    acc.mark_blocked("555")
    try:
        with patch.object(ba, "fetch_positions", side_effect=AssertionError("must not fetch")):
            assert pg.run(now=NOW)["users"] == 0
    finally:
        cache.delete("tg_blocked:555")
    AutoTradeProfile.objects.filter(user=user).update(upstox_access_token="")
    with patch.object(ba, "fetch_positions", side_effect=AssertionError("must not fetch")):
        assert pg.run(now=NOW)["users"] == 0
    assert sent == []


@pytest.mark.parametrize("when", [
    IST.localize(dt.datetime(2026, 10, 22, 9, 14)),
    IST.localize(dt.datetime(2026, 10, 22, 15, 31)),
    IST.localize(dt.datetime(2026, 10, 24, 11, 0)),        # Saturday
])
def test_outside_market_hours_does_nothing(user, sent, when):
    with patch.object(ba, "fetch_positions", side_effect=AssertionError("must not fetch")):
        out = pg.run(now=when)
    assert out["skipped"] == "market closed" and sent == []


def test_exchange_holiday_does_nothing(user, sent):
    with patch("marketdata.holidays.is_trading_day", return_value=False), \
         patch.object(ba, "fetch_positions", side_effect=AssertionError("must not fetch")):
        assert pg.run(now=NOW)["skipped"] == "market closed"


def test_window_edges_are_open():
    with patch("marketdata.holidays.is_trading_day", return_value=True):
        assert pg.market_open(IST.localize(dt.datetime(2026, 10, 22, 9, 15)))
        assert pg.market_open(IST.localize(dt.datetime(2026, 10, 22, 15, 30)))


def test_one_failing_user_does_not_stop_the_task(user, sent):
    with patch.object(pg, "check_profile", side_effect=RuntimeError("boom")):
        out = pg.run(now=NOW)
    assert out["errors"] == 1 and out["users"] == 1


def test_never_raises_even_if_setup_fails(sent):
    with patch.object(pg, "market_open", side_effect=RuntimeError("boom")):
        assert pg.run(now=NOW)["errors"] == 1


def test_failed_position_fetch_sends_nothing(user, sent):
    _run({"ok": False, "rows": [], "code": "token_expired"}, {"ok": True, "rows": []})
    assert sent == []


def test_never_touches_order_endpoints(user, sent):
    """Read-only: no place / modify / cancel helper is ever reached."""
    from autotrade.services import broker_exit as bx

    with patch.object(bx, "_place", side_effect=AssertionError("place")), \
         patch.object(bx, "_modify", side_effect=AssertionError("modify")), \
         patch.object(bx, "_cancel_confirmed", side_effect=AssertionError("cancel")):
        _run(_positions([_pos(avg=100, ltp=40, pnl=-9000)]), {"ok": True, "rows": []})
    assert len(sent) == 3        # no stop + 50% + day loss


def test_dedupe_keys_expire_after_the_close():
    assert pg._ttl(IST.localize(dt.datetime(2026, 10, 22, 15, 30))) == 15 * 60
    assert pg._ttl(IST.localize(dt.datetime(2026, 10, 22, 9, 15))) == (6 * 60 + 30) * 60


def test_task_registered_and_scheduled_every_minute():
    from django.conf import settings

    from autotrade import tasks
    from trading_assistant.celery import app

    assert tasks.position_guardian.name == "autotrade.position_guardian"
    assert "autotrade.position_guardian" in app.tasks
    entry = settings.CELERY_BEAT_SCHEDULE["autotrade-position-guardian"]
    assert entry["task"] == "autotrade.position_guardian"
    sched = entry["schedule"]
    assert sched.minute == set(range(60)) and sched.hour == set(range(9, 16))
    assert sched.day_of_week == {1, 2, 3, 4, 5}
    assert "autotrade.position_guardian" not in (settings.CELERY_TASK_ROUTES or {})
