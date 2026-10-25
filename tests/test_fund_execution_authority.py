"""Fund-manager live execution must be fail-closed and signal-identified.

Regression tests for the F2.1 authority escape:
GET /autotrade/fund-manager/ self-provisioned an execution-capable profile and
POST /autotrade/api/fund/execute/ then used an arbitrary latest TradeSignal
(possibly NEWS) as the stop-loss authority.  No real broker is ever contacted:
every broker adapter is a fake, and the tests fail if a real one is requested.
"""
import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from django.contrib.auth import get_user_model
from django.utils import timezone

from accounts.models import TradeSignal
from autotrade.models import AutoTradeProfile, FundManagerProfile, ManagedClient

User = get_user_model()
URL = "/autotrade/api/fund/execute/"


def _signal(source="TREND", sl=100.0, **over):
    kw = dict(
        index="NIFTY", direction="CE", confidence="HIGH", confidence_score=80,
        spot=23650.0, atm=23650, strike=23650,
        entry_lo=145.0, entry_hi=155.0, target1=200.0, target2=240.0,
        stop_loss=sl, strategy_source=source, outcome="PENDING",
        valid_until=timezone.now() + datetime.timedelta(hours=1),
        instrument_key="NSE_FO|12345", lot_size=65,
    )
    kw.update(over)
    return TradeSignal.objects.create(**kw)


@pytest.fixture
def manager(db):
    u = User.objects.create_user("mgr", "mgr@example.com", "pw")
    fm = FundManagerProfile.objects.create(user=u, display_name="Mgr")
    return u, fm


@pytest.fixture
def client_with_profile(manager):
    _, fm = manager
    cu = User.objects.create_user("cli", "cli@example.com", "pw")
    AutoTradeProfile.objects.create(user=cu, enabled=True, paper_mode=False)
    return ManagedClient.objects.create(
        fund_manager=fm, client_user=cu, client_name="Client", status="active"
    )


@pytest.fixture
def no_real_broker():
    """Any attempt to build a real broker adapter fails the test."""
    with patch(
        "autotrade.services.broker_adapter.get_broker_adapter",
        side_effect=AssertionError("real broker adapter requested"),
    ) as m:
        yield m


def _post(user, **data):
    from django.test import Client

    c = Client()
    c.force_login(user)
    return c.post(URL, data)


# ── authorization ────────────────────────────────────────────────────────────

def test_dashboard_get_does_not_self_provision_profile(db):
    from django.test import Client

    u = User.objects.create_user("visitor", "v@example.com", "pw")
    c = Client()
    c.force_login(u)
    c.get("/autotrade/fund-manager/")
    assert not FundManagerProfile.objects.filter(user=u).exists()


def test_user_without_profile_cannot_execute(db, no_real_broker):
    u = User.objects.create_user("plain", "p@example.com", "pw")
    sig = _signal()
    r = _post(u, signal_id=sig.pk, lots=1)
    assert r.status_code == 403
    no_real_broker.assert_not_called()


def test_profile_holder_is_not_authorized_by_default(manager, client_with_profile, no_real_broker):
    """Existing profile row / is_active=True is NOT an approval."""
    u, _ = manager
    sig = _signal()
    r = _post(u, signal_id=sig.pk, lots=1)
    assert r.status_code == 403
    assert "not approved" in r.json()["error"]
    no_real_broker.assert_not_called()


def test_add_client_never_stores_manager_supplied_broker_token(manager):
    from django.test import Client

    u, fm = manager
    c = Client()
    c.force_login(u)
    c.post("/autotrade/fund-manager/", {
        "action": "add_client", "client_name": "X", "broker_token": "SECRET",
        "broker_client_id": "abc", "capital": "100000",
    })
    mc = ManagedClient.objects.get(fund_manager=fm)
    assert mc.broker_access_token == "" and mc.broker_client_id == ""


# ── hardened body (authorization patched ON to exercise the guards) ─────────

@pytest.fixture
def authorized(manager, monkeypatch):
    # The body is also blocked in code until client positions get per-client
    # trade records (live_policy); lifted here only to exercise its guards.
    from autotrade.services import live_policy

    monkeypatch.delitem(live_policy.BLOCKED_LIVE_PATHS, "fund_manager")
    with patch(
        "autotrade.services.fund_authorization.fund_live_execution_authorized",
        return_value=(True, ""),
    ):
        yield manager[0]


def test_approved_manager_is_still_blocked_by_live_policy(manager, client_with_profile, guards_pass):
    """Approval alone doesn't reach a broker: client orders have no per-client
    trade record, so live fund execution stays blocked (409, nothing sent)."""
    trend = _signal(source="TREND", sl=135.0)
    with patch(
        "autotrade.services.fund_authorization.fund_live_execution_authorized",
        return_value=(True, ""),
    ):
        r = _post(manager[0], signal_id=trend.pk, lots=1)
    assert r.status_code == 409
    assert "fund-manager execution is blocked" in r.json()["error"]
    guards_pass.place_market_buy.assert_not_called()
    guards_pass.place_sl_sell.assert_not_called()


@pytest.fixture
def guards_pass():
    """Everything downstream of signal validation is mocked to PASS."""
    adapter = MagicMock()
    adapter.place_market_buy.return_value = "ORD1"
    with (
        patch("autotrade.api_views._entries_allowed_now", return_value=(True, "")),
        patch("autotrade.services.execution_guard.pre_trade_gate", return_value=(True, "")),
        patch("autotrade.services.buyer_protection.pre_trade_checks", return_value=(True, "")),
        patch("autotrade.services.live_readiness.live_readiness", return_value=(True, [])),
        patch("autotrade.services.quote_gate.claim_idempotency", return_value=True),
        patch(
            "autotrade.services.quote_gate.get_live_quote",
            return_value=SimpleNamespace(allowed=True, ltp=150.0),
        ),
        patch("autotrade.services.broker_adapter.get_broker_adapter", return_value=adapter),
    ):
        yield adapter


def test_requires_explicit_signal_id_no_latest_lookup(authorized, client_with_profile, guards_pass):
    _signal()  # a matching latest signal exists, but must NOT be selected
    r = _post(authorized, index="NIFTY", direction="CE", strike=23650, lots=1)
    assert r.status_code == 400
    guards_pass.place_market_buy.assert_not_called()


def test_news_signal_cannot_authorize_or_supply_stop_loss(authorized, client_with_profile, guards_pass):
    news = _signal(source="NEWS", sl=1.0, signal_type="NEWS")
    r = _post(authorized, signal_id=news.pk, lots=1)
    assert r.status_code == 403
    guards_pass.place_market_buy.assert_not_called()
    guards_pass.place_sl_sell.assert_not_called()


def test_stale_resolved_or_expired_signal_rejected(authorized, client_with_profile, guards_pass):
    resolved = _signal(outcome="LOSS")
    expired = _signal(valid_until=timezone.now() - datetime.timedelta(minutes=1))
    for sig in (resolved, expired):
        r = _post(authorized, signal_id=sig.pk, lots=1)
        assert r.status_code == 409
    guards_pass.place_market_buy.assert_not_called()


def test_valid_trend_signal_orders_with_stop_from_same_signal(authorized, client_with_profile, guards_pass):
    trend = _signal(source="TREND", sl=135.0)        # within the 12% intraday cap (mid 150 → ≥132)
    # A newer NEWS row for the same contract with a different SL must be ignored.
    _signal(source="NEWS", sl=7.0, signal_type="NEWS")
    r = _post(authorized, signal_id=trend.pk, lots=1)
    assert r.status_code == 200, r.content
    assert r.json()["filled"] == 1
    guards_pass.place_market_buy.assert_called_once()
    args = guards_pass.place_sl_sell.call_args.args
    assert args[2] == 135.0  # trigger from the authorizing TREND signal


def test_client_without_own_broker_profile_is_skipped(authorized, manager, guards_pass):
    _, fm = manager
    ManagedClient.objects.create(fund_manager=fm, client_name="NoUser", status="active")
    trend = _signal()
    r = _post(authorized, signal_id=trend.pk, lots=1)
    assert r.json()["filled"] == 0
    guards_pass.place_market_buy.assert_not_called()


def test_duplicate_request_blocked_by_idempotency(authorized, client_with_profile, guards_pass):
    trend = _signal()
    with patch("autotrade.services.quote_gate.claim_idempotency", return_value=False):
        r = _post(authorized, signal_id=trend.pk, lots=1)
    assert r.json()["filled"] == 0
    guards_pass.place_market_buy.assert_not_called()


def test_readiness_failure_blocks_order(authorized, client_with_profile, guards_pass):
    trend = _signal()
    with patch(
        "autotrade.services.live_readiness.live_readiness",
        return_value=(False, [{"msg": "no subscription", "step": "sub", "code": "x"}]),
    ):
        r = _post(authorized, signal_id=trend.pk, lots=1)
    assert r.json()["filled"] == 0
    guards_pass.place_market_buy.assert_not_called()


# ── copy trading stays fail-closed ───────────────────────────────────────────

def test_copy_trade_live_routing_is_disabled_and_stays_paper(db):
    from copytrade import tasks as ct
    from copytrade.models import CopiedTrade, CopySubscription, TraderProfile

    assert ct.COPY_LIVE_EXECUTION_ENABLED is False
    leader_u = User.objects.create_user("lead", "l@example.com", "pw")
    leader = TraderProfile.objects.create(user=leader_u, display_name="L")
    follower = User.objects.create_user("fol", "f@example.com", "pw")
    AutoTradeProfile.objects.create(user=follower, enabled=True, paper_mode=False)
    CopySubscription.objects.create(follower=follower, leader=leader, status="active", paper_mode=False)
    sig = _signal()
    with patch(
        "autotrade.services.broker_adapter.get_broker_adapter",
        side_effect=AssertionError("live copy must not build a broker adapter"),
    ):
        ct.copy_trade_signal.apply(args=[sig.pk])
    trades = CopiedTrade.objects.all()
    assert trades.count() == 1
    assert trades[0].paper_trade is True and trades[0].order_id == ""


def test_copy_trade_stays_paper_even_if_live_flag_flipped(db, monkeypatch):
    """rev3: an unclear follower BUY has no reconciler, so live copy trading
    is blocked in code (live_policy) — flipping the module flag isn't enough."""
    from copytrade import tasks as ct
    from copytrade.models import CopiedTrade, CopySubscription, TraderProfile

    monkeypatch.setattr(ct, "COPY_LIVE_EXECUTION_ENABLED", True)
    leader_u = User.objects.create_user("lead2", "l2@example.com", "pw")
    leader = TraderProfile.objects.create(user=leader_u, display_name="L2")
    follower = User.objects.create_user("fol2", "f2@example.com", "pw")
    AutoTradeProfile.objects.create(user=follower, enabled=True, paper_mode=False)
    CopySubscription.objects.create(follower=follower, leader=leader, status="active", paper_mode=False)
    sig = _signal()
    with patch(
        "autotrade.services.broker_adapter.get_broker_adapter",
        side_effect=AssertionError("live copy must not build a broker adapter"),
    ):
        ct.copy_trade_signal.apply(args=[sig.pk])
    (trade,) = CopiedTrade.objects.all()
    assert trade.paper_trade is True and trade.order_id == ""
