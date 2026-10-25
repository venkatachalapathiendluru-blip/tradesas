"""
P&L / loss-accounting correctness tests for /autotrade/pnl-book/.

Every case here is a real defect found in the portfolio accounting path
(audit 2026-09-28) and is now locked in as a regression test:

  1. net_pnl was NEVER written on any close path — every closed row had
     net_pnl=NULL, so all "net" surfaces reported gross.
  2. eod_close_all CANCELLED a no-quote position with pnl=0, deleting a
     real loss from every stat (it must now close at the last mark we
     genuinely observed, and say so in the provenance fields).
  3. Manual close credited `exit_price × quantity` and wrote daily_pnl
     directly, bypassing record_trade_result() — diverging from
     tasks._close_trade once a T1 half had been booked, and skipping the
     day reset / loss streak / daily-loss circuit.
  4. Running P&L multiplied the FULL quantity for half-exited (T1) open
     positions, counting the already-booked half a second time.
  5. Open positions with no quote rendered live_pnl=0.0 — a fabricated
     "flat" P&L on a position that may be deeply underwater.

No broker APIs are touched (paper only). Django test DB, rolled back.
"""
import datetime
from decimal import Decimal
from unittest.mock import patch

import pytest


def _make_trade(user, *, entry="129.15", quantity=65, **kw):
    from autotrade.models import AutoTrade

    return AutoTrade.objects.create(
        user=user,
        index=kw.pop("index", "NIFTY"),
        strike=kw.pop("strike", 23300),
        option_type=kw.pop("option_type", "PE"),
        lots=quantity // 65,
        lot_size=65,
        quantity=quantity,
        entry_price=Decimal(entry),
        sl_price=Decimal(kw.pop("sl", "116.24")),
        target_price=Decimal(kw.pop("target", "142.07")),
        paper_trade=kw.pop("paper_trade", True),
        status=kw.pop("status", "OPEN"),
        product_type=kw.pop("product_type", "MIS"),
        **kw,
    )


@pytest.fixture
def user_and_profile():
    from django.contrib.auth.models import User
    from autotrade.models import AutoTradeProfile

    user = User.objects.create_user("pnl_acc_user", password="testpass")
    profile, _ = AutoTradeProfile.objects.get_or_create(user=user)
    profile.paper_mode = True
    profile.enabled = False
    profile.virtual_balance = Decimal("100000.00")
    profile.virtual_balance_initial = Decimal("100000.00")
    profile.save()
    return user, profile


# ── 1. net_pnl ────────────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestNetPnl:
    def test_close_persists_net_pnl_for_paper(self, user_and_profile):
        """Paper close writes net_pnl (== gross; paper is never charged)."""
        from autotrade import tasks

        user, _ = user_and_profile
        trade = _make_trade(user)
        tasks._close_trade(trade, 100.0, "SL")
        trade.refresh_from_db()
        expected = round((100.0 - 129.15) * 65, 2)
        assert abs(float(trade.pnl) - expected) < 0.01
        assert trade.net_pnl is not None, "closed trade must carry its own net_pnl"
        assert float(trade.net_pnl) == pytest.approx(expected, abs=0.01)

    def test_close_persists_net_pnl_for_live_subtracts_charges(self, user_and_profile):
        """Live close subtracts brokerage + taxes from gross."""
        from autotrade import tasks

        user, _ = user_and_profile
        trade = _make_trade(
            user, paper_trade=False, brokerage=Decimal("40.00"), taxes=Decimal("6.50")
        )
        tasks._close_trade(trade, 100.0, "SL")
        trade.refresh_from_db()
        assert float(trade.net_pnl) == pytest.approx(float(trade.pnl) - 46.50, abs=0.01)

    def test_derivation_fallback_for_history(self, user_and_profile):
        """Rows with NULL net_pnl (all pre-fix history) still report a real net."""
        user, _ = user_and_profile
        t = _make_trade(user, brokerage=Decimal("20.00"))
        t.pnl = Decimal("500.00")
        t.net_pnl = None
        assert t.net_pnl_value() == pytest.approx(500.0)  # paper → gross
        t.paper_trade = False
        assert t.net_pnl_value() == pytest.approx(480.0)  # live → gross − brokerage

    def test_calendar_net_column_is_not_gross_in_disguise(self, user_and_profile):
        """A live trade's calendar net must be below its gross."""
        from autotrade.analytics import get_pnl_calendar
        from django.utils import timezone

        user, _ = user_and_profile
        trade = _make_trade(
            user, paper_trade=False, brokerage=Decimal("20.00"), exit_price=Decimal("150.00"),
            pnl=Decimal("1357.50"), status="CLOSED", closed_at=timezone.now(),
        )
        trade.apply_net_pnl()
        trade.save()
        cal = get_pnl_calendar(user, paper_mode=False)
        today = timezone.localdate()
        assert today in cal, "today must be present in the calendar"
        assert cal[today]["net"] == pytest.approx(1357.50 - 20.0, abs=0.01)
        assert cal[today]["gross"] == pytest.approx(1357.50, abs=0.01)


# ── 2. EOD close with no quote ───────────────────────────────────────────────


@pytest.mark.django_db
class TestEodNoQuote:
    def test_eod_closes_at_last_observed_mark_not_zero(self, user_and_profile):
        """No live quote at 3:28 PM → close at the last real mark, not ₹0."""
        from autotrade import tasks

        user, _ = user_and_profile
        trade = _make_trade(user)
        trade.max_adverse_ltp = Decimal("95.00")
        trade.save(update_fields=["max_adverse_ltp"])

        with patch.object(tasks, "_ltp_for_trade", return_value=None):
            tasks.eod_close_all()

        trade.refresh_from_db()
        assert trade.status == "CLOSED", "a position that is gone must not stay OPEN"
        expected = round((95.0 - 129.15) * 65, 2)
        assert float(trade.pnl) == pytest.approx(expected, abs=0.01)
        assert float(trade.pnl) < 0, "the loss must survive the EOD close"
        assert float(trade.net_pnl) == pytest.approx(expected, abs=0.01)
        assert trade.exit_trigger_provenance == "STALE_MARK"
        assert "stale mark" in (trade.notes or "")

    def test_eod_prefers_last_trigger_quote_over_worst_mark(self, user_and_profile):
        """exit_trigger_ltp is closer to 'last seen' than the worst mark."""
        from autotrade import tasks

        user, _ = user_and_profile
        trade = _make_trade(user)
        trade.exit_trigger_ltp = Decimal("110.00")
        trade.max_adverse_ltp = Decimal("95.00")
        trade.save(update_fields=["exit_trigger_ltp", "max_adverse_ltp"])

        with patch.object(tasks, "_ltp_for_trade", return_value=None):
            tasks.eod_close_all()

        trade.refresh_from_db()
        assert float(trade.exit_price) == 110.00
        assert trade.exit_trigger_source == "stale_trigger_quote"

    def test_eod_with_no_quote_and_no_mark_does_not_book_a_fake_flat(self, user_and_profile):
        """Nothing to price with → CANCELLED + loud, never a ₹0 'close'."""
        from autotrade import tasks

        user, _ = user_and_profile
        trade = _make_trade(user)

        with patch.object(tasks, "_ltp_for_trade", return_value=None):
            tasks.eod_close_all()

        trade.refresh_from_db()
        assert trade.status == "CANCELLED"
        assert float(trade.pnl) == 0.0
        assert "needs reconciliation" in (trade.notes or "")

    def test_eod_uses_live_quote_when_available(self, user_and_profile):
        from autotrade import tasks

        user, _ = user_and_profile
        trade = _make_trade(user)
        with patch.object(tasks, "_ltp_for_trade", return_value=120.0):
            tasks.eod_close_all()
        trade.refresh_from_db()
        assert float(trade.exit_price) == 120.00
        assert float(trade.pnl) == pytest.approx(round((120.0 - 129.15) * 65, 2), abs=0.01)


# ── 3. manual close accounting ───────────────────────────────────────────────


@pytest.mark.django_db
class TestManualCloseAccounting:
    def _close(self, trade, ltp, entry_price=Decimal("129.15"), **kw):
        from autotrade import api_views

        with patch("autotrade.tasks._ltp_from_cache", return_value=ltp), patch(
            "autotrade.services.auto_journal.journal_trade_close"
        ):
            return api_views._close_trade_locally(trade, **kw)

    def test_manual_close_refund_matches_tasks_close(self, user_and_profile):
        """Virtual balance credit must equal `cost + pnl` (same as tasks)."""
        user, profile = user_and_profile
        trade = _make_trade(user)
        before = float(profile.virtual_balance)

        pnl = self._close(trade, 100.0)
        profile.refresh_from_db()
        trade.refresh_from_db()

        expected_pnl = round((100.0 - 129.15) * 65, 2)
        assert pnl == pytest.approx(expected_pnl, abs=0.01)
        assert float(trade.pnl) == pytest.approx(expected_pnl, abs=0.01)
        assert float(profile.virtual_balance) == pytest.approx(
            before + 129.15 * 65 + expected_pnl, abs=0.01
        )

    def test_manual_close_uses_record_trade_result(self, user_and_profile):
        """daily_pnl, trades_today and the loss streak must all move."""
        user, profile = user_and_profile
        trade = _make_trade(user)
        profile.daily_pnl = Decimal("0.00")
        profile.trades_today = 0
        profile.consecutive_losses = 0
        profile.trades_today_date = None
        profile.save()

        self._close(trade, 100.0)
        profile.refresh_from_db()
        assert float(profile.daily_pnl) == pytest.approx(
            round((100.0 - 129.15) * 65, 2), abs=0.01
        )
        assert profile.trades_today == 1
        assert profile.consecutive_losses == 1, "a losing manual close must feed the streak"
        assert profile.trades_today_date is not None

    def test_manual_close_after_t1_half_does_not_double_credit(self, user_and_profile):
        """With a T1 half already booked, only the booked pnl + cost+pnl is credited."""
        user, profile = user_and_profile
        trade = _make_trade(user)
        trade.half_exited = True
        t1_pnl = round((150.0 - 129.15) * 32, 2)
        trade.pnl = Decimal(str(t1_pnl))
        trade.save(update_fields=["half_exited", "pnl"])
        before = float(profile.virtual_balance)

        pnl = self._close(trade, 110.0)
        profile.refresh_from_db()
        assert trade.remaining_open_qty() == 33
        assert pnl == pytest.approx(t1_pnl + round((110.0 - 129.15) * 33, 2), abs=0.01)
        assert float(profile.virtual_balance) == pytest.approx(
            before + 129.15 * 65 + pnl, abs=0.01
        )

    def test_manual_close_without_any_price_refuses(self, user_and_profile):
        """No quote AND no mark → refuse, leave the position OPEN."""
        user, profile = user_and_profile
        trade = _make_trade(user)
        before = float(profile.virtual_balance)
        with pytest.raises(ValueError):
            self._close(trade, None)
        trade.refresh_from_db()
        profile.refresh_from_db()
        assert trade.status == "OPEN"
        assert float(trade.pnl) == 0.0
        assert float(profile.virtual_balance) == before

    def test_manual_close_falls_back_to_stale_mark(self, user_and_profile):
        user, _ = user_and_profile
        trade = _make_trade(user)
        trade.max_adverse_ltp = Decimal("98.00")
        trade.save(update_fields=["max_adverse_ltp"])

        pnl = self._close(trade, None)
        trade.refresh_from_db()
        assert float(trade.exit_price) == 98.00
        assert pnl == pytest.approx(round((98.0 - 129.15) * 65, 2), abs=0.01)
        assert trade.exit_trigger_provenance == "STALE_MARK"


# ── 4. running P&L on half-exited positions ──────────────────────────────────


@pytest.mark.django_db
class TestRunningPnl:
    def test_summary_marks_only_the_open_quantity(self, user_and_profile):
        """A T1 half-exited position must not show ~2x its real open P&L."""
        from autotrade.analytics import get_portfolio_summary

        user, _ = user_and_profile
        trade = _make_trade(user)
        trade.half_exited = True
        trade.pnl = Decimal("0.00")
        trade.save(update_fields=["half_exited", "pnl"])

        with patch("autotrade.tasks._ltp_from_cache", return_value=150.0):
            s = get_portfolio_summary(user, paper_mode=True)

        expected = round((150.0 - 129.15) * 33, 2)  # 33 qty still open
        assert s["running_pnl"] == pytest.approx(expected, abs=0.01)
        full = round((150.0 - 129.15) * 65, 2)
        assert s["running_pnl"] < full, "full-qty marking would double-book the T1 half"

    def test_unhalf_exited_position_uses_full_quantity(self, user_and_profile):
        from autotrade.analytics import get_portfolio_summary

        user, _ = user_and_profile
        _make_trade(user)
        with patch("autotrade.tasks._ltp_from_cache", return_value=150.0):
            s = get_portfolio_summary(user, paper_mode=True)
        assert s["running_pnl"] == pytest.approx(round((150.0 - 129.15) * 65, 2), abs=0.01)


@pytest.mark.django_db
def test_position_count_is_open_positions_not_deployments(user_and_profile, monkeypatch):
    """The badge must count open trades, not deployment config rows."""
    from accounts.models import Subscription
    from autotrade import views as at_views
    from autotrade.models import StrategyDeployment
    from django.test import RequestFactory

    user, _ = user_and_profile
    sub = Subscription.objects.create(
        user=user, plan=Subscription.PLAN_MONTHLY, status="active"
    )
    sub.activate(Subscription.PLAN_MONTHLY, days=30)
    StrategyDeployment.objects.create(user=user, name="Idle", paper_mode=True)
    _make_trade(user)                      # 1 standalone open trade
    _make_trade(user, status="CLOSED")     # closed → not an open position

    captured = {}
    monkeypatch.setattr(
        at_views, "render",
        lambda req, t, ctx: (captured.update(ctx), "ok")[1],
    )
    rf = RequestFactory()
    request = rf.get("/autotrade/pnl-book/")
    request.user = user
    request.session = {}
    at_views.portfolio_page(request)

    assert captured["position_count"] == 1, "1 deployment + 1 closed trade = 1 open position"


# ── 5. no-quote open position must not render as flat ────────────────────────


@pytest.mark.django_db
class TestNoQuoteOpenPosition:
    def test_view_reports_unknown_not_zero(self, user_and_profile, monkeypatch):
        """With no quote the page must show 'unknown', never a fabricated ₹0."""
        from autotrade import views as at_views
        from accounts.models import Subscription
        from django.test import RequestFactory

        user, _ = user_and_profile
        sub = Subscription.objects.create(
            user=user, plan=Subscription.PLAN_MONTHLY, status="active"
        )
        sub.activate(Subscription.PLAN_MONTHLY, days=30)
        _make_trade(user)

        rf = RequestFactory()
        request = rf.get("/autotrade/pnl-book/")
        request.user = user
        request.session = {}

        captured = {}

        def fake_render(req, template, ctx):
            captured.update(ctx)
            return "ok"

        monkeypatch.setattr(at_views, "render", fake_render)
        with patch("autotrade.tasks._ltp_from_cache", return_value=None):
            at_views.portfolio_page(request)

        assert "standalone_open" in captured, "view must render with the trade attached"
        trade = captured["standalone_open"][0]
        assert trade.live_ltp is None
        assert trade.live_pnl is None, "unknown P&L must be None, not 0.0"
        assert trade.live_pnl_pct is None


# ── rupee sign formatting ──────────────────────────────────────────────────
# The page rendered losses as "₹-1384" because the "+" guard sat in front of
# the currency mark. One filter now decides the format.

@pytest.mark.parametrize(
    "value,expected",
    [
        (18522, "+\u20b918,522"),
        (0, "+\u20b90"),
        (-666, "\u2212\u20b9666"),
        (-1384.4, "\u2212\u20b91,384"),
        (1234.5, "+\u20b91,234"),
        (None, "\u2014"),
        ("", "\u2014"),
    ],
)
def test_inr_filter_keeps_the_sign_in_front(value, expected):
    from autotrade.templatetags.pnl_tags import inr

    assert inr(value) == expected


def test_inr_filter_places_can_be_overridden():
    from autotrade.templatetags.pnl_tags import inr

    assert inr(1234.567, 2) == "+\u20b91,234.57"


@pytest.mark.django_db
def test_day_by_day_shows_money_invested_and_return(user_and_profile, monkeypatch):
    """Owner, 21 Oct 2026: "show day-wise profit or loss and how much money
    invested". Invested = entry × qty summed over the day's closed trades
    (same base as Signal performance); received = invested + net P&L."""
    import datetime as dt

    from django.test import RequestFactory
    from django.utils import timezone

    from accounts.models import Subscription
    from autotrade import views as at_views

    user, _ = user_and_profile
    Subscription.objects.create(user=user, plan=Subscription.PLAN_MONTHLY, status="active").activate(
        Subscription.PLAN_MONTHLY, days=30)
    now = timezone.now()
    _make_trade(user, entry="100", status="CLOSED", net_pnl=Decimal("650"), closed_at=now)
    _make_trade(user, entry="200", status="CLOSED", net_pnl=Decimal("-1300"), closed_at=now)
    _make_trade(user, entry="50", status="CLOSED", net_pnl=Decimal("325"), closed_at=now - dt.timedelta(days=2))

    captured = {}
    monkeypatch.setattr(at_views, "render", lambda req, t, ctx: (captured.update(ctx), "ok")[1])
    request = RequestFactory().get("/autotrade/pnl-book/")
    request.user = user
    request.session = {}
    at_views.portfolio_page(request)

    today, earlier = captured["daily_ledger"][0], captured["daily_ledger"][1]
    assert today["invested"] == 19500 and today["pnl"] == -650 and today["received"] == 18850
    assert today["return_pct"] == pytest.approx(-3.3, abs=0.05)
    assert earlier["invested"] == 3250 and earlier["return_pct"] == 10.0
    t = captured["daily_ledger_totals"]
    assert (t["days"], t["trades"], t["invested"], t["pnl"], t["green_days"]) == (2, 3, 22750, -325, 1)
    assert t["received"] == 22425
