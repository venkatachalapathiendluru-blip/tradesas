"""
Per-user separation, subscription entitlement and the trade money view
(2026-10-02).

  * paper_trade_signal honours EACH user's indices / min confidence /
    can_trade() — it used to give every user every index's paper trade;
  * entitled_user_ids(): paid + trial + admins (raw status/plan filters
    dropped trial, lifetime, daily, institutional and admins);
  * live_readiness lets an admin through without a Subscription row;
  * order-history rows carry IST entry/exit times, spent and received;
  * signal coverage explains why fired signals were not traded.
"""
import datetime as dt
from decimal import Decimal
from unittest.mock import patch

import pytest
from django.contrib.auth.models import User
from django.utils import timezone


def _user(name, *, indices="NIFTY,SENSEX", min_conf="HIGH", max_open=2, **flags):
    from autotrade.models import AutoTradeProfile

    u = User.objects.create_user(name, email=f"{name}@ex.com", password="pw123456", **flags)
    p, _ = AutoTradeProfile.objects.get_or_create(user=u)
    p.indices, p.min_confidence, p.max_open_trades = indices, min_conf, max_open
    p.virtual_balance = Decimal("1000000")
    p.save()
    return u


def _signal(index="BANKNIFTY", confidence="HIGH"):
    from accounts.models import TradeSignal

    return TradeSignal.objects.create(
        index=index, direction="PE", confidence=confidence, confidence_score=70,
        spot=54500, atm=54500, strike=54500, entry_lo=700, entry_hi=720,
        target1=820, target2=900, stop_loss=630, pcr=0.9, vix=14,
        outcome="PENDING", signal_type="MAIN", strategy_source="TREND",
        expiry=timezone.localdate() + dt.timedelta(days=5),
        instrument_key="NSE_FO|54500", lot_size=30,
    )


def _fanout(sig):
    from autotrade import tasks

    with patch.object(tasks, "_quote_from_paper_cache",
                      return_value=(710.0, {"identity_verified": True, "provenance": "REAL_LIVE"})), \
            patch("autotrade.services.engine_weights.get_engine_weight",
                  return_value={"weight": 1.0, "reason": "t"}):
        tasks.paper_trade_signal.run(
            index=sig.index, strike=sig.strike, option_type="PE", entry_price=700,
            sl_price=630, target_price=900, target1_price=820,
            signal_ref=f"TradeSignal:{sig.pk}", expiry=sig.expiry.isoformat(),
            instrument_key=sig.instrument_key, lot_size=30,
        )


def _n(u):
    from autotrade.models import AutoTrade

    return AutoTrade.objects.filter(user=u).count()


@pytest.mark.django_db
class TestPaperFanoutPerUser:
    def test_only_users_who_selected_the_index_get_it(self):
        nifty_only = _user("niftyonly", indices="NIFTY")
        bank_fan = _user("bankfan", indices="NIFTY,BANKNIFTY")
        _fanout(_signal("BANKNIFTY"))
        assert _n(nifty_only) == 0
        assert _n(bank_fan) == 1

    def test_min_confidence_is_respected(self):
        strict = _user("strict", indices="BANKNIFTY", min_conf="HIGH")
        relaxed = _user("relaxed", indices="BANKNIFTY", min_conf="MEDIUM")
        _fanout(_signal("BANKNIFTY", confidence="MEDIUM"))
        assert _n(strict) == 0 and _n(relaxed) == 1

    def test_kill_switch_user_is_skipped(self):
        from autotrade.models import AutoTradeProfile

        stopped = _user("stopped", indices="BANKNIFTY")
        AutoTradeProfile.objects.filter(user=stopped).update(kill_switch=True)
        active = _user("active1", indices="BANKNIFTY")
        _fanout(_signal("BANKNIFTY"))
        assert _n(stopped) == 0 and _n(active) == 1


@pytest.mark.django_db
def test_entitled_user_ids_cover_trial_paid_and_admins():
    from accounts.models import Subscription, entitled_user_ids

    now = timezone.now()
    trial = User.objects.create_user("trialist")
    Subscription.objects.create(user=trial, plan="free", status="trial",
                                active_until=now + dt.timedelta(days=3))
    lifetime = User.objects.create_user("lifer")
    Subscription.objects.create(user=lifetime, plan="lifetime", status="active",
                                active_until=None)
    expired = User.objects.create_user("lapsed")
    Subscription.objects.create(user=expired, plan="monthly", status="expired",
                                active_until=now - dt.timedelta(days=1))
    admin = User.objects.create_superuser("adm", "adm@ex.com", "pw123456")  # no sub row
    ids = entitled_user_ids()
    assert {trial.id, admin.id} <= ids
    assert expired.id not in ids
    assert (lifetime.id in ids) == Subscription.objects.get(user=lifetime).is_active


@pytest.mark.django_db
def test_live_readiness_admin_without_subscription_row():
    from autotrade.models import AutoTradeProfile
    from autotrade.services.live_readiness import live_readiness

    admin = User.objects.create_superuser("adm2", "adm2@ex.com", "pw123456")
    plain = User.objects.create_user("plain2")
    for u in (admin, plain):
        AutoTradeProfile.objects.get_or_create(user=u)
    _, admin_issues = live_readiness(admin, AutoTradeProfile.objects.get(user=admin))
    _, plain_issues = live_readiness(plain, AutoTradeProfile.objects.get(user=plain))
    assert "subscription" not in {i["code"] for i in admin_issues}
    assert "subscription" in {i["code"] for i in plain_issues}


@pytest.mark.django_db
def test_order_history_shows_times_spent_received(client):
    from autotrade.models import AutoTrade

    u = _user("booker")
    t = AutoTrade.objects.create(
        user=u, index="NIFTY", strike=22500, option_type="PE", lots=1, lot_size=65,
        quantity=65, entry_price=Decimal("117"), sl_price=Decimal("101.7"),
        target_price=Decimal("154.5"), exit_price=Decimal("162.7"), pnl=Decimal("2231.30"),
        paper_trade=True, status="CLOSED", exit_reason="TARGET",
    )
    entry = dt.datetime(2026, 10, 1, 6, 50, tzinfo=dt.timezone.utc)   # 12:20 IST
    exit_ = dt.datetime(2026, 10, 1, 7, 15, tzinfo=dt.timezone.utc)   # 12:45 IST
    AutoTrade.objects.filter(pk=t.pk).update(created_at=entry, closed_at=exit_)
    other = _user("someoneelse")
    AutoTrade.objects.create(user=other, index="NIFTY", strike=22500, option_type="CE",
                             lots=1, lot_size=65, quantity=65, entry_price=Decimal("100"),
                             sl_price=Decimal("90"), target_price=Decimal("130"),
                             paper_trade=True, status="OPEN")
    client.force_login(u)
    rows = client.get("/autotrade/api/order-history/").json()["rows"]
    assert len(rows) == 1                     # never another user's trades
    r = rows[0]
    assert r["entry_time"] == "01 Oct 12:20" and r["exit_time"] == "01 Oct 12:45"
    assert r["created_time"] == "12:20 PM"    # IST, not UTC
    assert r["spent"] == 7605.0               # 117 × 65
    assert r["received"] == 9836.3            # spent + realised P&L (incl. T1 half)


@pytest.mark.django_db
def test_skip_reasons_explain_untraded_signals():
    from accounts.models import TradeSignal
    from autotrade.signal_tracking import (
        SKIP_CONFIDENCE, SKIP_ENGINE, SKIP_MARKET_GATE, get_signal_coverage,
    )

    u = _user("explainer", indices="NIFTY")
    base = dict(index="NIFTY", direction="CE", confidence_score=60, spot=22500,
                atm=22500, strike=22500, entry_lo=100, entry_hi=105, target1=120,
                target2=140, stop_loss=90, pcr=1, vix=14, outcome="LOSS")
    TradeSignal.objects.create(confidence="HIGH", strategy_source="SMARTMONEY",
                               signal_type="SCALP", **base)
    TradeSignal.objects.create(confidence="MEDIUM", strategy_source="TREND",
                               signal_type="MAIN", **base)
    TradeSignal.objects.create(confidence="HIGH", strategy_source="TREND",
                               signal_type="MAIN", **base)
    reasons = {r["reason"]: r["count"] for r in
               get_signal_coverage(u, paper_mode=True, days=30, indices="NIFTY")["skip_reasons"]}
    assert reasons == {SKIP_ENGINE: 1, SKIP_CONFIDENCE: 1, SKIP_MARKET_GATE: 1}


def _closed_trade(u, **kw):
    from autotrade.models import AutoTrade

    t = AutoTrade.objects.create(
        user=u, index="NIFTY", strike=22500, option_type="PE", lots=1, lot_size=65,
        quantity=65, entry_price=Decimal("117"), sl_price=Decimal("101.7"),
        target_price=Decimal("154.5"), exit_price=Decimal("162.7"), pnl=Decimal("2231.30"),
        paper_trade=True, status="CLOSED", exit_reason="TARGET", **kw,
    )
    AutoTrade.objects.filter(pk=t.pk).update(
        created_at=dt.datetime(2026, 10, 1, 6, 50, tzinfo=dt.timezone.utc),
        closed_at=dt.datetime(2026, 10, 1, 7, 15, tzinfo=dt.timezone.utc),
    )
    return t


@pytest.mark.django_db
def test_orders_page_shows_amounts_and_trade_totals(client):
    u = _user("ordersviewer")
    _closed_trade(u)
    client.force_login(u)
    r = client.get("/autotrade/orders/")
    assert r.status_code == 200
    html = r.content.decode()
    # shared trade table: same columns as the P&L Book
    for col in (">Opened<", ">Closed<", ">Spent<", ">Received<", ">P&amp;L<"):
        assert col in html
    assert "₹7,605" in html and "₹9,836" in html          # spent / received
    assert "01 Oct 12:20" in html and "01 Oct 12:45" in html
    # each trade expands to its order legs with signed cash flow
    (g,) = r.context["trade_groups"]
    (t,) = g["trades"]
    assert [leg["kind"] for leg in t["legs"]] == ["ENTRY", "EXIT"]
    assert "−₹7,605" in html                                # BUY leg paid 117 × 65


@pytest.mark.django_db
def test_open_trades_history_shows_times_spent_received(client):
    u = _user("historyviewer")
    _closed_trade(u)
    client.force_login(u)
    html = client.get("/autotrade/open-trades/").content.decode()
    for col in (">Opened<", ">Closed<", ">Spent<", ">Received<"):
        assert col in html
    assert "₹7,605" in html and "₹9,836" in html
    assert "01 Oct 12:20" in html and "01 Oct 12:45" in html


@pytest.mark.django_db
def test_live_positions_api_carries_lot_size(client):
    from autotrade.models import AutoTrade

    u = _user("liveposviewer")
    AutoTrade.objects.create(user=u, index="NIFTY", strike=22500, option_type="CE",
                             lots=2, lot_size=65, quantity=130, entry_price=Decimal("100"),
                             sl_price=Decimal("90"), target_price=Decimal("130"),
                             paper_trade=True, status="OPEN")
    client.force_login(u)
    pos = client.get("/autotrade/api/live-positions/").json()["positions"]
    assert pos and pos[0]["lot_size"] == 65


def test_rupees_filter_indian_grouping():
    from autotrade.templatetags.pnl_tags import rupees

    assert rupees(129252.75) == "₹1,29,253"
    assert rupees(999) == "₹999"
    assert rupees(None) == "—"


@pytest.mark.django_db
def test_signal_performance_uses_linked_signal_engine_and_money():
    from accounts.models import TradeSignal
    from autotrade.signal_tracking import get_signal_performance

    u = _user("perfviewer")
    sig = TradeSignal.objects.create(
        index="NIFTY", direction="PE", confidence="HIGH", confidence_score=70,
        spot=22500, atm=22500, strike=22500, entry_lo=110, entry_hi=120, target1=139,
        target2=154, stop_loss=101, pcr=1, vix=14, outcome="WIN_T1", pnl_pct=28.3,
        signal_type="SCALP", strategy_source="VOLPROFILE",
    )
    _closed_trade(u, signal_ref=f"TradeSignal:{sig.pk}")
    p = get_signal_performance(u, paper_mode=True, days=60)
    assert p["totals"] == {"trades": 1, "invested": 7605.0, "received": 9836.3,
                           "pnl": 2231.3, "return_pct": 29.3}
    (e,) = p["engines"]
    assert e["engine"] == "Volume Profile"        # from the signal, not the ref prefix
    assert p["rows"][0]["signal_result"] == "T1 Hit"


@pytest.mark.django_db
def test_orders_t1_leg_never_shows_entry_time_when_unrecorded(client):
    u = _user("t1viewer")
    _closed_trade(u, half_exited=True)
    client.force_login(u)
    r = client.get("/autotrade/orders/")
    t1 = [o for o in r.context["orders"] if o["kind"] == "EXIT_T1"]
    assert t1 and t1[0]["time_unknown"] is True
    assert "−₹7,605" in r.content.decode()           # BUY leg, grouped + signed


@pytest.mark.django_db
def test_paper_t1_booking_records_its_time():
    from unittest.mock import patch as _p

    from autotrade import tasks
    from autotrade.models import AutoTrade

    u = _user("t1timer")
    t = AutoTrade.objects.create(user=u, index="NIFTY", strike=22500, option_type="PE",
                                 lots=1, lot_size=65, quantity=65, entry_price=Decimal("100"),
                                 sl_price=Decimal("90"), target_price=Decimal("150"),
                                 t1_price=Decimal("120"), paper_trade=True, status="OPEN",
                                 product_type="MIS")
    with _p.object(tasks, "_ltp_and_quote", return_value=(125.0, {})), \
            _p.object(tasks, "_mtf_tape", return_value=None):
        tasks._check_trade(t)
    t.refresh_from_db()
    assert t.half_exited and t.t1_exit_submitted_at is not None
