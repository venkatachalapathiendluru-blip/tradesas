"""hermetic-night-AUTH-FINAL — the ONLY harness that renders night-plan as a
logged-in user without touching prod DB: django.test.Client + test database
(sqlite :memory:, auto-rolled-back) + force_login → middleware attaches the
real request.user/session that @login_required needs. storm_state patched at
its true home (marketdata.storm_day) so the nightly storm_watch card fills.

Assert wins/losses via assertContains — no DB, no net, no clock deps.
"""
from unittest import mock
from django.test import TestCase
from django.contrib.auth import get_user_model
from marketdata.storm_day import storm_state as _real


def _quiet():
    return {
        "index": "NIFTY", "as_of": "2026-09-25T09:15:00+05:30", "market_open": True,
        "confirmed": False, "side": None, "strength": "QUIET",
        "headline": None, "active": False, "gates": [],
        "gates_total": 6, "gates_met": 0,
    }


def _confirmed():
    return {
        "index": "NIFTY", "as_of": "2026-09-25T09:15:00+05:30", "market_open": True,
        "confirmed": True, "side": "PE", "strength": "STRONG",
        "headline": "Storm confirmed — strong PE lean", "active": True,
        "gates": [
            {"key": "GAP", "label": "Gap", "met": True},
            {"key": "PCR", "label": "PCR", "met": True},
            {"key": "VEL", "label": "Velocity", "met": True},
            {"key": "BRK", "label": "Break", "met": True},
            {"key": "BO", "label": "Breakout", "met": True},
            {"key": "MAX", "label": "Max", "met": True},
        ],
        "gates_total": 6, "gates_met": 6,
    }


class NightStormHermeticAuthTest(TestCase):
    databases = {"default"}

    def setUp(self):
        User = get_user_model()
        self.u = User.objects.create_user("night_probe_user", password="x")
        # The night-plan page is behind preview_for_non_pro, so a plain free
        # user gets marketdata/preview_locked.html instead of night_plan.html.
        # Both assertions below were therefore being made against the paywall
        # page: the "confirmed storm" case never saw a storm card, because no
        # card was rendered at all. Real paid plan (not is_staff) so the
        # harness exercises the same gate a subscriber passes.
        from accounts.models import Subscription
        sub = Subscription.objects.create(
            user=self.u, plan=Subscription.PLAN_MONTHLY, status="active"
        )
        sub.activate(Subscription.PLAN_MONTHLY, days=30)
        self.client.force_login(self.u)

    def test_quiet_day_hides_banner(self):
        with mock.patch("marketdata.storm_day.storm_state", return_value=_quiet()):
            r = self.client.get("/marketdata/swing-brief/?index=NIFTY")
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, "Storm-Day", status_code=200)

    def test_confirmed_storm_shows_banner_and_card(self):
        with mock.patch("marketdata.storm_day.storm_state", return_value=_confirmed()):
            r = self.client.get("/marketdata/swing-brief/?index=NIFTY")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Storm-Day", status_code=200)
        self.assertContains(r, "PE", status_code=200)
        print("night-auth-final: OK quiet-hide + confirmed-show")
        print("night-auth-final-done")
