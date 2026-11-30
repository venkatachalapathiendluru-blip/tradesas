"""
Trader-profile page (/autotrade/trader-profile/) + contact-number capture.

Regression for 2026-10-02 audit:
  - the risk form posted field names settings_view never read, so a save
    reset lots/limits to defaults and flipped paper_mode OFF (live trading);
  - the phone typed on the profile page and at registration was dropped.
"""
from decimal import Decimal

import pytest


@pytest.fixture
def user(db):
    from django.contrib.auth.models import User
    from autotrade.models import AutoTradeProfile

    u = User.objects.create_user("tp_user", email="tp@example.com", password="pw123456")
    p, _ = AutoTradeProfile.objects.get_or_create(user=u)
    p.paper_mode = True
    p.lots_per_trade = 2
    p.max_open_trades = 1
    p.save()
    from accounts.models import Subscription
    from django.utils import timezone
    import datetime

    Subscription.objects.update_or_create(
        user=u,
        defaults={
            "plan": "monthly",
            "status": "active",
            "active_until": timezone.now() + datetime.timedelta(days=30),
        },
    )
    return u


@pytest.fixture
def client_in(client, user):
    client.force_login(user)
    return client


def test_page_renders(client_in):
    r = client_in.get("/autotrade/trader-profile/")
    assert r.status_code == 200
    assert b'name="max_trades"' in r.content
    assert b'name="return_to"' in r.content


def test_risk_form_saves_and_keeps_paper_mode(client_in, user):
    from autotrade.models import AutoTradeProfile

    r = client_in.post(
        "/autotrade/broker-setup/",
        {
            "return_to": "my_account",
            "lots": "3",
            "max_trades": "2",
            "loss_limit": "4000",
            "max_trades_per_day": "6",
            "max_consecutive_losses": "4",
            "confidence": "MEDIUM",
            "indices": ["NIFTY", "SENSEX"],
            "paper_mode": "1",
        },
    )
    assert r.status_code == 302
    assert r["Location"].endswith("/autotrade/trader-profile/")
    p = AutoTradeProfile.objects.get(user=user)
    assert p.paper_mode is True
    assert (p.lots_per_trade, p.max_open_trades, p.max_trades_per_day) == (3, 2, 6)
    assert p.max_consecutive_losses == 4
    assert p.daily_loss_limit == Decimal("4000")
    assert p.min_confidence == "MEDIUM"
    assert p.indices == "NIFTY,SENSEX"


def test_profile_phone_saved_normalized(client_in, user):
    from accounts.models import UserProfile

    client_in.post(
        "/autotrade/trader-profile/update/",
        {"first_name": "A", "last_name": "B", "phone": "+91 98765-43210"},
    )
    assert UserProfile.objects.get(user=user).phone == "9876543210"


def test_profile_invalid_phone_rejected(client_in, user):
    from accounts.models import UserProfile

    client_in.post("/autotrade/trader-profile/update/", {"phone": "12345"})
    up = UserProfile.objects.filter(user=user).first()
    assert up is None or not up.phone


@pytest.mark.django_db
def test_register_stores_phone(client):
    from accounts.models import UserProfile

    client.post(
        "/register/",
        {
            "full_name": "New Trader",
            "username": "newtrader",
            "email": "new@example.com",
            "password": "secret123",
            "password2": "secret123",
            "phone": "9876543210",
        },
    )
    assert UserProfile.objects.get(user__username="newtrader").phone == "9876543210"


@pytest.mark.django_db
def test_register_rejects_bad_phone(client):
    from django.contrib.auth.models import User

    client.post(
        "/register/",
        {
            "username": "badphone",
            "email": "bad@example.com",
            "password": "secret123",
            "password2": "secret123",
            "phone": "12345",
        },
    )
    assert not User.objects.filter(username="badphone").exists()


def test_normalize_in_phone():
    from accounts.views import _normalize_in_phone

    assert _normalize_in_phone("09876543210") == "9876543210"
    assert _normalize_in_phone("919876543210") == "9876543210"
    assert _normalize_in_phone("5876543210") == ""
    assert _normalize_in_phone("") == ""


# ── Signal sources + capital sizing ──────────────────────────────────────────


def test_page_shows_sources_and_recommendation(client_in):
    r = client_in.get("/autotrade/trader-profile/?capital=50000")
    assert r.status_code == 200
    assert b'value="SMARTMONEY"' in r.content
    assert b"Recommended" in r.content


def test_prefs_save(client_in, user):
    from autotrade.models import AutoTradeProfile

    r = client_in.post(
        "/autotrade/trader-profile/trading-prefs/",
        {
            "signal_sources": ["TREND", "SMARTMONEY", "BOGUS"],
            "sizing_mode": "CAPITAL",
            "trading_capital": "100000",
            "risk_per_trade_pct": "9",  # clamped to 5
        },
    )
    assert r.status_code == 302
    p = AutoTradeProfile.objects.get(user=user)
    assert p.signal_sources == "TREND,SMARTMONEY"
    assert p.sizing_mode == "CAPITAL"
    assert p.trading_capital == Decimal("100000")
    assert p.risk_per_trade_pct == Decimal("5")


def test_prefs_require_a_source(client_in, user):
    from autotrade.models import AutoTradeProfile

    client_in.post("/autotrade/trader-profile/trading-prefs/", {"sizing_mode": "FIXED"})
    assert AutoTradeProfile.objects.get(user=user).signal_sources == "TREND"


def test_recommend_lots_math():
    from autotrade.services.buyer_protection import recommend_lots

    # ₹1L, 2% risk = ₹2,000; NIFTY ₹100 × 65 → risk/lot ₹1,625 → 1 by risk
    # cash: 1L / 2 slots / (6,500 × 1.25) = 6
    r = recommend_lots(100000, 2, 2, 100, 65, 25)
    assert (r["by_risk"], r["by_cash"], r["lots"]) == (1, 6, 1)
    # too small to fund one lot
    assert recommend_lots(5000, 2, 1, 100, 65, 25)["lots"] == 0


def test_configured_lots_modes(user):
    from autotrade.models import AutoTradeProfile
    from autotrade.services.buyer_protection import configured_lots

    p = AutoTradeProfile.objects.get(user=user)
    assert configured_lots(p, 100, 75, 65) == 2  # FIXED → lots_per_trade
    p.sizing_mode, p.trading_capital, p.risk_per_trade_pct = "CAPITAL", Decimal("500000"), Decimal("2")
    # risk ₹10,000 / (25 × 65 = 1,625) = 6; cash 5L / 1 / 8,125 = 61 → 6
    assert configured_lots(p, 100, 75, 65) == 6
    p.trading_capital = Decimal("4000")
    assert configured_lots(p, 100, 75, 65) == 0


def _make_signal(source="SMARTMONEY", **kw):
    import datetime

    from accounts.models import TradeSignal

    return TradeSignal.objects.create(
        index="NIFTY", direction="PE", confidence="HIGH", confidence_score=70,
        spot=22500, atm=22500, strike=22500, entry_lo=110, entry_hi=115,
        target1=135, target2=160, stop_loss=90, pcr=0.9, vix=14,
        outcome="PENDING", signal_type="SCALP", strategy_source=source,
        expiry=datetime.date.today() + datetime.timedelta(days=3),
        instrument_key="NSE_FO|12345", lot_size=65, **kw,
    )


def test_source_filter(user):
    from autotrade.models import AutoTradeProfile
    from autotrade.services.signal_sources import profile_wants, source_for_signal_ref

    p = AutoTradeProfile.objects.get(user=user)
    sig = _make_signal()
    src = source_for_signal_ref(f"TradeSignal:{sig.pk}")
    assert src == "SMARTMONEY"
    assert profile_wants(p, src) is False           # default TREND only
    assert profile_wants(p, None) is True           # manual / non-canonical refs
    p.signal_sources = "TREND,SMARTMONEY"
    assert profile_wants(p, src) is True


def test_dispatch_only_when_someone_opted_in(user):
    from unittest.mock import patch

    from autotrade.models import AutoTradeProfile
    from autotrade.services.signal_sources import dispatch_opted_in_signal

    sig = _make_signal()
    with patch("autotrade.tasks.paper_trade_signal") as paper, patch(
        "autotrade.tasks.execute_auto_trade"
    ) as auto:
        assert dispatch_opted_in_signal(sig) is False
        paper.delay.assert_not_called()
        auto.delay.assert_not_called()

        AutoTradeProfile.objects.filter(user=user).update(signal_sources="TREND,SMARTMONEY")
        assert dispatch_opted_in_signal(sig) is True
        assert paper.delay.call_args.kwargs["signal_ref"] == f"TradeSignal:{sig.pk}"
        assert auto.delay.call_args.kwargs["strategy_source"] == "SMARTMONEY"

        # TREND is the master engine's own dispatch — never re-sent here
        assert dispatch_opted_in_signal(_make_signal(source="TREND")) is False


@pytest.mark.parametrize("sources,expected", [("TREND", 0), ("TREND,SMARTMONEY", 1)])
def test_paper_fanout_respects_signal_sources(user, sources, expected):
    from unittest.mock import patch

    from autotrade import tasks
    from autotrade.models import AutoTrade, AutoTradeProfile

    AutoTradeProfile.objects.filter(user=user).update(signal_sources=sources)
    sig = _make_signal()
    with patch.object(
        tasks, "_quote_from_paper_cache",
        return_value=(112.0, {"identity_verified": True, "provenance": "REAL_LIVE"}),
    ), patch(
        "autotrade.services.engine_weights.get_engine_weight",
        return_value={"weight": 1.0, "reason": "test"},
    ):
        tasks.paper_trade_signal.run(
            index="NIFTY", strike=22500, option_type="PE", entry_price=110,
            sl_price=90, target_price=160, target1_price=135,
            signal_ref=f"TradeSignal:{sig.pk}", expiry=sig.expiry.isoformat(),
            instrument_key=sig.instrument_key, lot_size=65,
        )
    assert AutoTrade.objects.filter(user=user).count() == expected
