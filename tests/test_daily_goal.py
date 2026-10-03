"""
Per-user daily profit goal + loss limit (Trader Profile → Daily Goal & Loss Limit).

Own goal stops new entries for the rest of the day, "reset" falls back to the
platform default, and one user's goal never touches another's.
"""
import datetime
from decimal import Decimal

import pytest
from django.contrib.auth.models import User
from django.test import override_settings
from django.utils import timezone

from autotrade.models import AutoTradeProfile


def _mk(name):
    u = User.objects.create_user(name, email=f"{name}@example.com", password="pw123456")
    p, _ = AutoTradeProfile.objects.get_or_create(user=u)
    p.paper_mode = True
    p.save()
    return u, p


@pytest.fixture
def two(db):
    return _mk("goal_a"), _mk("goal_b")


def _set_pnl(p, v):
    p.pnl_reset_date = timezone.now().date()
    p.daily_pnl = Decimal(str(v))
    p.save(update_fields=["pnl_reset_date", "daily_pnl"])


@override_settings(AUTOTRADE_DEFAULT_DAILY_TARGET=4500)
def test_system_default_applies_until_user_sets_own(two):
    (_, a), _ = two
    assert a.daily_profit_target is None and not a.target_is_custom
    assert a.effective_daily_target() == 4500
    _set_pnl(a, 4499)
    assert a.can_trade()[0] is True
    _set_pnl(a, 4500)
    ok, why = a.can_trade()
    assert not ok and "profit target" in why


def test_own_goal_stops_only_that_user(two):
    (_, a), (_, b) = two
    a.daily_profit_target = Decimal("500")
    a.save()
    _set_pnl(a, 520)
    _set_pnl(b, 520)
    assert a.can_trade()[0] is False
    assert b.can_trade()[0] is True          # default 4500 — b keeps trading


def test_goal_is_latched_for_the_day(two):
    (_, a), _ = two
    a.daily_profit_target = Decimal("500")
    a.save()
    _set_pnl(a, 600)
    assert a.can_trade()[0] is False
    _set_pnl(a, 100)                          # a late loss pulls P&L back under
    assert a.can_trade()[0] is False          # still stopped


def test_latch_does_not_carry_to_next_day(two):
    (_, a), _ = two
    a.daily_profit_target = Decimal("500")
    a.target_reached_on = timezone.now().date() - datetime.timedelta(days=1)
    a.pnl_reset_date = a.target_reached_on
    a.daily_pnl = Decimal("900")
    a.save()
    assert a.can_trade()[0] is True           # new day → counters reset


@override_settings(AUTOTRADE_DEFAULT_DAILY_TARGET=0)
def test_zero_system_target_means_no_goal(two):
    (_, a), _ = two
    _set_pnl(a, 99999)
    assert a.can_trade()[0] is True


def test_loss_limit_still_enforced(two):
    (_, a), _ = two
    _set_pnl(a, -3000)
    ok, why = a.can_trade()
    assert not ok and "loss limit" in why


def test_record_trade_result_latches(two):
    (_, a), _ = two
    a.daily_profit_target = Decimal("300")
    a.save()
    a.record_trade_result(350.0)
    a.refresh_from_db()
    assert a.target_reached_on == timezone.now().date()


def test_paper_fanout_respects_goal(two):
    from autotrade.services.signal_sources import paper_skip_reason

    (_, a), (_, b) = two
    a.daily_profit_target = Decimal("500")
    a.save()
    _set_pnl(a, 700)
    assert "profit target" in paper_skip_reason(a, "NIFTY", "HIGH")
    assert paper_skip_reason(b, "NIFTY", "HIGH") == ""


# ── view ─────────────────────────────────────────────────────────────────────

def test_save_validates_and_scopes_to_caller(client, two):
    (ua, a), (_, b) = two
    client.force_login(ua)
    url = "/autotrade/trader-profile/daily-goal/"
    client.post(url, {"daily_target": "500", "daily_loss": "1500"})
    a.refresh_from_db(); b.refresh_from_db()
    assert a.daily_profit_target == Decimal("500") and a.daily_loss_limit == Decimal("1500")
    assert b.daily_profit_target is None and b.daily_loss_limit == Decimal("3000")

    for bad in ({"daily_target": "50", "daily_loss": "1500"}, {"daily_target": "500", "daily_loss": "100"},
                {"daily_target": "abc", "daily_loss": "1500"}, {"daily_target": "", "daily_loss": ""}):
        client.post(url, bad)
    a.refresh_from_db()
    assert a.daily_profit_target == Decimal("500") and a.daily_loss_limit == Decimal("1500")


@override_settings(AUTOTRADE_DEFAULT_DAILY_TARGET=4500, AUTOTRADE_DEFAULT_DAILY_LOSS=3000)
def test_reset_returns_to_system_defaults(client, two):
    (ua, a), _ = two
    a.daily_profit_target = Decimal("500")
    a.daily_loss_limit = Decimal("1000")
    a.save()
    client.force_login(ua)
    client.post("/autotrade/trader-profile/daily-goal/", {"action": "reset"})
    a.refresh_from_db()
    assert a.daily_profit_target is None and a.daily_loss_limit == Decimal("3000")
    assert a.effective_daily_target() == 4500


def test_raising_goal_unlatches_lowering_keeps(client, two):
    (ua, a), _ = two
    a.daily_profit_target = Decimal("500")
    a.save()
    _set_pnl(a, 600)
    assert a.can_trade()[0] is False
    client.force_login(ua)
    client.post("/autotrade/trader-profile/daily-goal/", {"daily_target": "400", "daily_loss": "3000"})
    a.refresh_from_db()
    assert a.target_reached_on == timezone.now().date()      # lower goal: still stopped
    client.post("/autotrade/trader-profile/daily-goal/", {"daily_target": "1000", "daily_loss": "3000"})
    a.refresh_from_db()
    assert a.target_reached_on is None and a.can_trade()[0] is True


def test_endpoint_is_post_only_and_login_only(client, two):
    (ua, _), _ = two
    assert client.post("/autotrade/trader-profile/daily-goal/", {"action": "reset"}).status_code in (302, 401, 403)
    client.force_login(ua)
    assert client.get("/autotrade/trader-profile/daily-goal/").status_code == 405


def test_page_shows_calculator(client, two):
    (ua, _), _ = two
    client.force_login(ua)
    r = client.get("/autotrade/trader-profile/")
    assert r.status_code == 200
    assert b'id="goalForm"' in r.content and b'id="gl-calc"' in r.content


def test_blank_goal_saves_as_system_default_and_unit_default_is_no_cap(client, two):
    from django.conf import settings

    assert settings.AUTOTRADE_DEFAULT_DAILY_TARGET == 0
    (ua, a), _ = two
    a.daily_profit_target = Decimal("500")
    a.save()
    client.force_login(ua)
    client.post("/autotrade/trader-profile/daily-goal/", {"daily_target": "", "daily_loss": "2000"})
    a.refresh_from_db()
    assert a.daily_profit_target is None and a.daily_loss_limit == Decimal("2000")
    _set_pnl(a, 99999)
    assert a.can_trade()[0] is True          # no cap: signal targets govern
