"""In-app trade alerts: the caller's own trades only, OPEN/CLOSE events, cursor, preference, wiring."""
import datetime
from decimal import Decimal

import pytest
from django.contrib.auth.models import User
from django.utils import timezone

URL = "/autotrade/api/trade-alerts/"


def _user(name):
    from autotrade.models import AutoTradeProfile

    u = User.objects.create_user(name, password="x")
    AutoTradeProfile.objects.get_or_create(user=u)
    return u


def _trade(user, minutes_ago=2, closed=False, pnl="0", reason="", paper=True):
    from autotrade.models import AutoTrade

    now = timezone.now()
    t = AutoTrade.objects.create(
        user=user, index="NIFTY", strike=24200, option_type="CE", lots=1, lot_size=65, quantity=65,
        entry_price=Decimal("108"), sl_price=Decimal("81"), target_price=Decimal("135"), paper_trade=paper,
        status="CLOSED" if closed else "OPEN", exit_price=Decimal("121") if closed else None, pnl=Decimal(pnl),
        exit_reason=reason, signal_ref="TradeSignal:1",
    )
    AutoTrade.objects.filter(pk=t.pk).update(
        created_at=now - datetime.timedelta(minutes=minutes_ago + 5),
        closed_at=(now - datetime.timedelta(minutes=minutes_ago)) if closed else None,
    )
    return t


@pytest.fixture
def two(db):
    return _user("ta_a"), _user("ta_b")


def test_requires_login(client, db):
    assert client.get(URL).status_code in (302, 401, 403)


def test_open_trade_becomes_an_open_event_for_its_owner_only(client, two):
    a, b = two
    t = _trade(a, minutes_ago=-3)                       # created ~2 min ago, still open
    client.force_login(a)
    ev = client.get(URL).json()["events"]
    assert [e["id"] for e in ev] == [f"{t.id}:OPEN"]
    assert "Paper trade opened" in ev[0]["title"] and "₹108.00" in ev[0]["detail"] and ev[0]["url"] == "/autotrade/open-trades/"
    client.force_login(b)
    assert client.get(URL).json()["events"] == []        # another user never sees it


def test_close_event_has_pnl_tone_and_reason(client, two):
    a, _ = two
    w = _trade(a, minutes_ago=1, closed=True, pnl="1340", reason="TARGET")
    l = _trade(a, minutes_ago=1, closed=True, pnl="-1820", reason="SL")
    client.force_login(a)
    ev = {e["id"]: e for e in client.get(URL).json()["events"]}
    assert ev[f"{w.id}:CLOSE"]["tone"] == "win" and "+₹1,340" in ev[f"{w.id}:CLOSE"]["detail"] and "TARGET" in ev[f"{w.id}:CLOSE"]["detail"]
    assert ev[f"{l.id}:CLOSE"]["tone"] == "loss" and "-₹1,820" in ev[f"{l.id}:CLOSE"]["detail"]


def test_cursor_returns_only_newer_events(client, two):
    a, _ = two
    old = _trade(a, minutes_ago=20, closed=True, pnl="10", reason="EOD")
    client.force_login(a)
    first = client.get(URL).json()
    assert any(e["id"] == f"{old.id}:CLOSE" for e in first["events"])
    assert client.get(f"{URL}?after={first['now']}").json()["events"] == []     # nothing new since
    new = _trade(a, minutes_ago=-10)                                             # a fresh one arrives
    after = client.get(f"{URL}?after={first['now']}").json()["events"]
    assert [e["id"] for e in after] == [f"{new.id}:OPEN"]


def test_old_events_are_never_replayed_and_bad_cursor_is_safe(client, two):
    a, _ = two
    _trade(a, minutes_ago=60 * 14, closed=True, pnl="5", reason="EOD")            # 14h old
    client.force_login(a)
    assert client.get(URL).json()["events"] == []
    assert client.get(f"{URL}?after=garbage").status_code == 200


def test_preference_off_silences_alerts(client, two):
    from accounts.models import UserProfile

    a, _ = two
    _trade(a, minutes_ago=-3)
    up, _ = UserProfile.objects.get_or_create(user=a)
    up.notify_order_alerts = False
    up.save()
    client.force_login(a)
    body = client.get(URL).json()
    assert body["events"] == [] and body["enabled"] is False


def test_toast_is_wired_into_pages_for_logged_in_users_only(client, two):
    a, _ = two
    anon = client.get("/login/")
    assert b"taTradeToasts" not in anon.content
    client.force_login(a)
    r = client.get("/autotrade/trader-profile/")
    assert r.status_code == 200 and b"taTradeToasts" in r.content and b"/autotrade/api/trade-alerts/" in r.content
