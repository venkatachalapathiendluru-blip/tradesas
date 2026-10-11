"""
Trader-profile features exercised from different user perspectives:

  * new free user        — signs up with a phone, reaches the page, the
                           Pro-only risk form stays gated, prefs still save
  * Google user          — no phone yet → page prompts for one
  * pro PAPER user       — opts into SMARTMONEY, gets SMARTMONEY paper trades
                           but never OCCHAIN / other unticked engines
  * pro LIVE user        — page warns when non-TREND engines are ticked
  * capital-mode users   — small capital skips, large capital sizes up
  * muted / unmuted user — Telegram broadcasts + order alerts honour toggles,
                           critical alerts always go through
  * admin vs non-admin   — phones visible to admins only
"""
import datetime
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.contrib.auth.models import User


# ── helpers ───────────────────────────────────────────────────────────────────


def _user(username, *, pro=False, paper=True, enabled=False, sources="TREND",
          sizing="FIXED", capital=0, lots=1, chat_id=None, **notify):
    from accounts.models import Subscription, UserProfile
    from autotrade.models import AutoTradeProfile
    from django.utils import timezone

    u = User.objects.create_user(username, email=f"{username}@ex.com", password="pw123456")
    p, _ = AutoTradeProfile.objects.get_or_create(user=u)
    p.paper_mode, p.enabled, p.signal_sources = paper, enabled, sources
    p.sizing_mode, p.trading_capital, p.lots_per_trade = sizing, Decimal(capital), lots
    p.virtual_balance = Decimal("1000000")
    p.save()
    up, _ = UserProfile.objects.get_or_create(user=u)
    up.telegram_chat_id = chat_id
    for k, v in notify.items():
        setattr(up, k, v)
    up.save()
    if pro:
        Subscription.objects.update_or_create(
            user=u,
            defaults={"plan": "monthly", "status": "active",
                      "active_until": timezone.now() + datetime.timedelta(days=30)},
        )
    return u


def _signal(source):
    from accounts.models import TradeSignal

    return TradeSignal.objects.create(
        index="NIFTY", direction="PE", confidence="HIGH", confidence_score=70,
        spot=22500, atm=22500, strike=22500, entry_lo=110, entry_hi=115,
        target1=135, target2=160, stop_loss=95, pcr=0.9, vix=14,
        outcome="PENDING", signal_type="SCALP", strategy_source=source,
        expiry=datetime.date.today() + datetime.timedelta(days=3),
        instrument_key="NSE_FO|12345", lot_size=65,
    )


def _run_paper_fanout(sig, ltp=112.0):
    from autotrade import tasks

    with patch.object(tasks, "_quote_from_paper_cache",
                      return_value=(ltp, {"identity_verified": True})), patch(
        "autotrade.services.engine_weights.get_engine_weight",
        return_value={"weight": 1.0, "reason": "test"},
    ):
        tasks.paper_trade_signal.run(
            index="NIFTY", strike=22500, option_type="PE", entry_price=110,
            sl_price=95, target_price=160, target1_price=135,
            signal_ref=f"TradeSignal:{sig.pk}", expiry=sig.expiry.isoformat(),
            instrument_key=sig.instrument_key, lot_size=65,
        )


def _trades(u):
    from autotrade.models import AutoTrade

    return list(AutoTrade.objects.filter(user=u))


# ── new free user ─────────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestFreeUser:
    def test_signup_page_and_prefs(self, client):
        from accounts.models import UserProfile
        from autotrade.models import AutoTradeProfile

        client.post("/register/", {
            "full_name": "Free Trader", "username": "freebie", "email": "f@ex.com",
            "password": "secret123", "password2": "secret123", "phone": "98765 43210",
        })
        u = User.objects.get(username="freebie")
        assert UserProfile.objects.get(user=u).phone == "9876543210"

        r = client.get("/autotrade/trader-profile/")
        assert r.status_code == 200
        assert b"9876543210" in r.content

        # New sign-ups get a 7-day trial = Pro access → risk settings save
        from accounts.models import Subscription

        assert Subscription.objects.get(user=u).status == "trial"
        client.post("/autotrade/broker-setup/", {"lots": "2", "paper_mode": "1",
                                                 "return_to": "my_account"})
        assert AutoTradeProfile.objects.get(user=u).lots_per_trade == 2

        # Trial over → Pro-only risk form is gated, nothing changes, paper stays ON
        Subscription.objects.filter(user=u).update(status="expired")
        client.post("/autotrade/broker-setup/", {"lots": "5", "paper_mode": "0"})
        p = AutoTradeProfile.objects.get(user=u)
        assert p.paper_mode is True and p.lots_per_trade == 2

        # Signal / sizing prefs and notifications are open to every user
        client.post("/autotrade/trader-profile/trading-prefs/",
                    {"signal_sources": ["TREND", "SCALP"], "sizing_mode": "FIXED"})
        assert AutoTradeProfile.objects.get(user=u).signal_sources == "TREND,SCALP"
        client.post("/autotrade/trader-profile/notifications/", {"notify_signals": "1"})
        up = UserProfile.objects.get(user=u)
        assert (up.notify_signals, up.notify_telegram, up.notify_morning_digest,
                up.notify_order_alerts) == (True, False, False, False)


@pytest.mark.django_db
def test_google_user_without_phone_is_prompted(client):
    u = _user("googler")
    client.force_login(u)
    r = client.get("/autotrade/trader-profile/")
    assert b"Add your mobile" in r.content
    assert b"Telegram is not linked" in r.content


# ── pro paper / live users and signal sources ────────────────────────────────


@pytest.mark.django_db
class TestSignalSourcePersonas:
    def test_each_user_only_gets_engines_they_ticked(self):
        trend_only = _user("trendonly")
        smc_fan = _user("smcfan", sources="TREND,SMARTMONEY")
        everything = _user("allin", sources="TREND,SMARTMONEY,VOLPROFILE,SCALP,OCCHAIN,NIGHTPLAN")

        _run_paper_fanout(_signal("SMARTMONEY"))
        assert len(_trades(trend_only)) == 0
        assert len(_trades(smc_fan)) == 1
        assert len(_trades(everything)) == 1

        _run_paper_fanout(_signal("OCCHAIN"))
        assert len(_trades(smc_fan)) == 1          # OCCHAIN not ticked
        assert len(_trades(everything)) == 1       # same contract already traded today — dedupe

    def test_trend_still_reaches_default_users(self):
        u = _user("defaultuser")
        _run_paper_fanout(_signal("TREND"))
        assert len(_trades(u)) == 1

    def test_live_user_sees_warning_hook(self, client):
        u = _user("liveguy", pro=True, paper=False, sources="TREND,SMARTMONEY")
        client.force_login(u)
        r = client.get("/autotrade/trader-profile/")
        assert b'id="liveSrcWarn"' in r.content

    def test_paper_user_has_no_live_warning(self, client):
        u = _user("paperguy", pro=True, sources="TREND,SMARTMONEY")
        client.force_login(u)
        assert b'id="liveSrcWarn"' not in client.get("/autotrade/trader-profile/").content


# ── capital-based sizing users ───────────────────────────────────────────────


@pytest.mark.django_db
class TestCapitalPersonas:
    def test_small_capital_is_skipped(self):
        u = _user("small", sizing="CAPITAL", capital=5000)
        _run_paper_fanout(_signal("TREND"))
        assert _trades(u) == []

    def test_large_capital_sizes_by_risk(self):
        # ₹5L × 2% = ₹10,000; risk/lot (112 − 95.0 rescaled) × 65 → several lots
        u = _user("big", sizing="CAPITAL", capital=500000)
        _run_paper_fanout(_signal("TREND"))
        (t,) = _trades(u)
        risk_per_lot = (float(t.entry_price) - float(t.sl_price)) * 65
        assert t.lots == min(int(10000 // risk_per_lot), int(500000 / 2 // (112 * 65 * 1.25)), 20)
        assert t.lots > 1

    def test_fixed_user_unchanged(self):
        u = _user("fixed", lots=3, sizing="FIXED", capital=5000)
        _run_paper_fanout(_signal("TREND"))
        (t,) = _trades(u)
        assert t.lots == 3


# ── notification personas ────────────────────────────────────────────────────


@pytest.mark.django_db
class TestNotificationPersonas:
    @pytest.fixture(autouse=True)
    def _clear_mute_cache(self):
        from django.core.cache import cache
        from accounts.telegram_service import MUTED_CACHE_KEY

        cache.delete(MUTED_CACHE_KEY)
        yield
        cache.delete(MUTED_CACHE_KEY)

    def test_broadcast_skips_muted_users(self, monkeypatch):
        from accounts import telegram_service as ts

        monkeypatch.delenv("TELEGRAM_OWNER_CHAT_ID", raising=False)   # not the real owner from .env
        # alerts only go to users with an active plan, so all three have one;
        # the mute switches are what is being tested.
        _user("loud", pro=True, chat_id="111")
        _user("nosignals", pro=True, chat_id="222", notify_signals=False)
        _user("notelegram", pro=True, chat_id="333", notify_telegram=False)
        with ts._prefs_lock:
            ts._chat_prefs.clear()
            ts._chat_prefs.update({"111": {"NIFTY"}, "222": {"NIFTY"}, "333": {"NIFTY"}})
        with patch.object(ts, "send") as send, patch.object(ts, "_prefs_loaded", True):
            ts.broadcast_to_index("NIFTY", "hello")
        assert [c.args[0] for c in send.call_args_list] == ["111"]
        with ts._prefs_lock:
            ts._chat_prefs.clear()

    def test_order_alert_respects_toggles(self):
        from accounts import telegram_service as ts

        on = _user("alerts_on", chat_id="444")
        off = _user("alerts_off", chat_id="555", notify_order_alerts=False)
        muted = _user("tg_off", chat_id="666", notify_telegram=False)
        no_tg = _user("no_tg")
        with patch.object(ts, "send", return_value=True) as send:
            assert ts.notify_user(on, "x") is True
            assert ts.notify_user(off, "x") is False
            assert ts.notify_user(muted, "x") is False
            assert ts.notify_user(no_tg, "x") is False
            # critical alerts ignore preferences
            assert ts.notify_user(muted, "x", kind="critical") is True
        assert [c.args[0] for c in send.call_args_list] == ["444", "666"]

    def test_trade_open_and_close_alert_task(self):
        from accounts import telegram_service as ts
        from autotrade import tasks

        u = _user("trader_alerts", chat_id="777")
        _run_paper_fanout(_signal("TREND"))
        (t,) = _trades(u)
        from django.core.cache import cache

        cache.delete_many([f"trade_notified:{t.id}:OPEN", f"trade_notified:{t.id}:CLOSED"])
        with patch.object(ts, "send", return_value=True) as send:
            assert tasks.notify_trade_event.run(t.id, "OPEN") == "sent"
            assert tasks.notify_trade_event.run(t.id, "OPEN") == "duplicate"
            t.status, t.exit_price, t.exit_reason, t.pnl = "CLOSED", Decimal("130"), "TARGET", Decimal("1170")
            t.save()
            assert tasks.notify_trade_event.run(t.id, "CLOSED") == "sent"
        texts = [c.args[1] for c in send.call_args_list]
        assert "trade opened" in texts[0] and "trade closed" in texts[1]

    def test_receiver_queues_only_on_status_change(self):
        from django.db.models.signals import post_save

        import autotrade.signals as sigmod

        try:
            u = _user("rcv")
            _run_paper_fanout(_signal("TREND"))
            (t,) = _trades(u)
            with patch("django.db.transaction.on_commit") as on_commit:
                sigmod.queue_trade_order_alert(sender=None, instance=t, created=True)
                sigmod.queue_trade_order_alert(sender=None, instance=t, created=False,
                                               update_fields={"notes"})
            assert on_commit.call_count == 1
        finally:
            for fn in (sigmod.create_default_autotrade_profile,
                       sigmod.enable_futures_execution_on_deploy,
                       sigmod.dispatch_opted_in_signal_sources,
                       sigmod.queue_trade_order_alert):
                post_save.disconnect(fn)
            from autotrade.models import AutoTrade, StrategyDeployment
            from accounts.models import TradeSignal
            post_save.disconnect(sigmod.create_default_autotrade_profile, sender=User)
            post_save.disconnect(sigmod.enable_futures_execution_on_deploy, sender=StrategyDeployment)
            post_save.disconnect(sigmod.dispatch_opted_in_signal_sources, sender=TradeSignal)
            post_save.disconnect(sigmod.queue_trade_order_alert, sender=AutoTrade)

    def test_morning_digest_skips_opted_out(self):
        from accounts.tasks import morning_email_digest

        a = _user("digest_on", pro=True)
        b = _user("digest_off", pro=True, notify_morning_digest=False)
        _signal("TREND")
        with patch("django.core.mail.send_mail") as sm:
            morning_email_digest.run()
        sent_to = {c.kwargs["recipient_list"][0] for c in sm.call_args_list}
        assert a.email in sent_to and b.email not in sent_to


# ── admin vs non-admin ───────────────────────────────────────────────────────


@pytest.mark.django_db
def test_admin_sees_phones_regular_user_does_not(client):
    from accounts.models import UserProfile

    target = _user("withphone")
    UserProfile.objects.filter(user=target).update(phone="9123456780", phone_verified=True)

    regular = _user("regular")
    client.force_login(regular)
    r = client.get("/admin-panel/users/")
    assert b"9123456780" not in r.content

    admin = User.objects.create_superuser("boss", "boss@ex.com", "pw123456")
    client.force_login(admin)
    from django.urls import reverse
    r = client.get(reverse("accounts:admin_users"))
    assert r.status_code == 200
    assert b"9123456780" in r.content
    r = client.get(reverse("accounts:admin_users") + "?q=91234")
    assert b"withphone" in r.content


@pytest.mark.django_db
def test_welcome_email_renders(settings):
    """Welcome HTML used str.format over inline CSS → KeyError('margin')."""
    from accounts import welcome_email

    u = User.objects.create_user("welcomed", email="w@ex.com", password="pw123456",
                                 first_name="Asha")
    with patch("django.core.mail.send_mail") as sm, patch(
        "accounts.welcome_email.threading.Thread"
    ) as th:
        welcome_email.send_welcome_email(u)
        th.call_args.kwargs["target"]()
    html = sm.call_args.kwargs["html_message"]
    assert "Welcome, Asha!" in html and "{first_name}" not in html
