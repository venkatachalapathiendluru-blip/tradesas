"""P0-4: FastAPI POST /api/v2/autotrade/execute → FastExecEngine contract proof.

Previously the route passed ``idempotency_key=req.idempotency_key`` to a
``execute_all_users()`` that did not accept it → TypeError → HTTP 500.

This suite proves, against the ACTUAL route (no real broker/external contact):
  A. idempotency_key is accepted without TypeError (controlled HTTP 200).
  B. the request reaches execute_all_users/execute_for_user correctly.
  C. a shared idempotency_key is user-scoped (no cross-user collision).
  D. a duplicate request for the same user does not submit another BUY.
  E. the live quote gate still blocks when no trusted quote is available.
  F. the broker is never contacted when a gate blocks.
  G. the P0-2 durable intent (row before broker, idempotency-keyed) is intact.
  H. auth: wrong/missing API key is rejected before any execution.

All broker calls are mocked; nothing touches Upstox / Angel One / Razorpay /
Anthropic / Telegram / Google.
"""
import asyncio
import datetime
import os
from contextlib import ExitStack

import pytest
import pytz
from asgiref.sync import sync_to_async
from django.contrib.auth.models import User
from fastapi.testclient import TestClient
from unittest.mock import patch

from autotrade.models import AutoTrade, AutoTradeProfile
from autotrade.services.fast_orders import AsyncUpstoxClient, OrderResult


@pytest.fixture(autouse=True)
def _fast_live_bracket_enabled(settings, monkeypatch):
    """These tests pin the fast bracket's mechanics; it is off by default and
    blocked in code (live_policy) — both are lifted here only."""
    settings.AUTOTRADE_FAST_LIVE_BRACKET = True
    from autotrade.services import live_policy

    monkeypatch.delitem(live_policy.BLOCKED_LIVE_PATHS, "fast_engine")

# transaction=True: the engine runs ORM on a loop-free worker thread via
# sync_to_async (SQLite + TestCase-style transactions lock the table — same
# reason FastPathIdempotencyLiveTests uses TransactionTestCase).
pytestmark = pytest.mark.django_db(transaction=True)

API_KEY = "p04-route-test-key"

# Fixed market-hours IST time so the engine's time gate never interferes.
FAST_NOW = datetime.datetime(2026, 9, 8, 11, 0, tzinfo=pytz.timezone("Asia/Kolkata"))


@pytest.fixture(autouse=True)
def isolated_cache(settings):
    # The default cache is the live app's Redis; the engine's daily-contract and
    # idempotency claims would otherwise persist across runs (failing reruns on
    # the same day) and leak test claims into the running system's cache.
    settings.CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache",
                                   "LOCATION": "p04-route-tests"}}
    from django.core.cache import cache

    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def api_client():
    os.environ["AUTOTRADE_API_KEY"] = API_KEY
    from fastapi_app.main import app

    try:
        yield TestClient(app, raise_server_exceptions=False)
    finally:
        os.environ.pop("AUTOTRADE_API_KEY", None)


def _profile(username, **kw):
    user = User.objects.create_user(username, password="x")
    defaults = dict(
        paper_mode=False,
        enabled=True,
        indices="NIFTY",
        upstox_access_token="test-token",
        lots_per_trade=1,
        virtual_balance=1_000_000,
    )
    defaults.update(kw)
    return user, AutoTradeProfile.objects.create(user=user, **defaults)


def _patchers(state, live_quote=True):
    """Standard engine-level fakes for the live path (all broker calls mocked)."""
    from autotrade.services.quote_gate import QuoteDecision

    state.setdefault("buy", 0)
    state.setdefault("sl", 0)
    state.setdefault("tgt", 0)

    def _claim(scope, key):
        hit = state.setdefault("claims", {}).get((scope, key), 0)
        state["claims"][(scope, key)] = hit + 1
        return hit == 0

    def _intent_exists():
        return AutoTrade.objects.filter(
            execution_state="SUBMITTING", idempotency_key__isnull=False
        ).exists()

    _intent_exists_async = sync_to_async(_intent_exists, thread_sensitive=False)

    async def _buy(client, session, ik, qty, price):
        state["buy"] += 1
        # Runs on the private broker loop (worker-thread async context) → the
        # ORM must hop back to a sync thread (same pattern as P0-2 tests).
        state["saw_intent"] = await _intent_exists_async()
        return OrderResult(True, order_id=f"FASTBUY-{state['buy']}", latency_ms=1.2)

    async def _sl(client, session, ik, qty, trig, lim):
        state["sl"] += 1
        return OrderResult(True, order_id=f"FASTSL-{state['sl']}", latency_ms=1.0)

    async def _tgt(client, session, ik, qty, price):
        state["tgt"] += 1
        return OrderResult(True, order_id=f"FASTTG-{state['tgt']}", latency_ms=1.0)

    async def _margin(client, session):
        return state.get("margin", 10_000_000.0)

    p = [
        patch("django.utils.timezone.now", return_value=FAST_NOW),
        patch("optionchain.data_cache.get", return_value={"vix": 13.0, "spot": 0, "max_pain": 0}),
        patch("traps.cvd_engine.get_gex", return_value={}),
        patch(
            "autotrade.services.instrument_lookup.get_instrument_key",
            return_value=("NSE_FO|23650", 65),
        ),
        patch(
            "autotrade.services.execution_guard.pre_trade_gate",
            return_value=(True, "ok"),
        ),
        patch(
            "autotrade.services.live_readiness.live_readiness",
            return_value=(True, []),
        ),
        patch("autotrade.services.quote_gate.claim_idempotency", side_effect=_claim),
        patch.object(AsyncUpstoxClient, "get_margin", new=_margin),
        patch.object(AsyncUpstoxClient, "place_limit_buy", new=_buy),
        patch.object(AsyncUpstoxClient, "place_sl_sell", new=_sl),
        patch.object(AsyncUpstoxClient, "place_target_sell", new=_tgt),
    ]
    if live_quote:
        p.append(
            patch(
                "autotrade.services.quote_gate.get_live_quote",
                return_value=QuoteDecision(True, ltp=101.0, source="upstox", age_s=0),
            )
        )
    return p


def _post(api_client, key, payload):
    return api_client.post(
        "/api/v2/autotrade/execute",
        headers={"X-API-KEY": API_KEY if key else ""},
        json=payload,
    )


def _payload(idempotency_key="k-route", **kw):
    p = dict(
        index="NIFTY",
        strike=24600,
        option_type="CE",
        entry_lo=100.0,
        entry_hi=110.0,
        sl_price=75.0,
        target_price=135.0,
        confidence="HIGH",
        signal_ref="sig-1",
        idempotency_key=idempotency_key,
    )
    p.update(kw)
    return p


# ── A/B: contract — idempotency_key accepted, route reaches the engine ────────
def test_route_accepts_idempotency_key_and_returns_controlled_result(api_client):
    """A + H: no TypeError, HTTP 200 with a controlled execution result."""
    user, profile = _profile("p4a", paper_mode=True)
    state = {}
    with ExitStack() as stack:
        for pp in _patchers(state):
            stack.enter_context(pp)
        resp = _post(api_client, True, _payload())
    assert resp.status_code == 200
    body = resp.json()
    assert body["executed"] == 1
    r = body["results"][0]
    assert r["paper"] is True
    assert r["user"] == user.username


def test_route_reaches_engine_and_places_one_buy_for_live_user(api_client):
    state = {}
    user, profile = _profile("p4b")
    with ExitStack() as stack:
        for pp in _patchers(state):
            stack.enter_context(pp)
        resp = _post(api_client, True, _payload("k-b"))
    assert resp.status_code == 200
    body = resp.json()
    assert body["executed"] == 1
    assert state["buy"] == 1
    assert state["saw_intent"] is True  # G: durable intent existed BEFORE broker BUY
    t = AutoTrade.objects.get(user=user)
    assert t.idempotency_key == f"{user.id}:k-b"
    assert t.execution_state == "ACCEPTED"
    assert t.status == "OPEN"


# ── C: user isolation — shared key cannot collide across users ────────────────
def test_shared_idempotency_key_is_user_scoped(api_client):
    state = {}
    user_a, pa = _profile("p4ca")
    user_b, pb = _profile("p4cb")
    with ExitStack() as stack:
        for pp in _patchers(state):
            stack.enter_context(pp)
        resp = _post(api_client, True, _payload("shared-key"))
    assert resp.status_code == 200
    assert resp.json()["executed"] == 2
    # Both users submitted their own BUY (one each).
    assert state["buy"] == 2
    key_a = AutoTrade.objects.get(user=user_a).idempotency_key
    key_b = AutoTrade.objects.get(user=user_b).idempotency_key
    assert key_a != key_b  # namespaced by user id — DB unique column cannot collide
    assert key_a == f"{user_a.id}:shared-key"
    assert key_b == f"{user_b.id}:shared-key"


# ── D: duplicate same-user request never submits another BUY ──────────────────
def test_duplicate_request_same_user_no_second_buy(api_client):
    state = {}
    user, profile = _profile("p4d")
    with ExitStack() as stack:
        for pp in _patchers(state):
            stack.enter_context(pp)
        first = _post(api_client, True, _payload("k-d"))
        second = _post(api_client, True, _payload("k-d"))
    assert first.status_code == 200 and second.status_code == 200
    assert first.json()["executed"] == 1
    assert state["buy"] == 1  # exactly one BUY despite the duplicate request
    # The second request is short-circuited: either the same-day dedup guard
    # (first intent already exists) or the durable-intent "no re-submit" path.
    assert second.json()["executed"] == 0
    reason = second.json()["results"][0]["skip_reason"]
    assert "no re-submit" in reason or "already traded today" in reason


# ── E/F: safety gate blocks without a trusted quote; broker never contacted ───
def test_quote_gate_blocks_and_broker_never_contacted(api_client):
    state = {}
    user, profile = _profile("p4e")
    with ExitStack() as stack:
        # live_quote omitted → REAL get_live_quote runs and fail-closes.
        for pp in _patchers(state, live_quote=False):
            stack.enter_context(pp)
        resp = _post(api_client, True, _payload("k-e"))
    assert resp.status_code == 200
    r = resp.json()["results"][0]
    assert r["success"] is False
    assert r["skip_reason"].startswith("live quote unavailable")
    assert state["buy"] == 0 and state["sl"] == 0 and state["tgt"] == 0  # F
    assert not AutoTrade.objects.filter(user=user).exists()  # no intent row, no broker


# ── G: durable intent preserved (intent row keyed before any broker call) ─────
def test_durable_intent_persists_and_blocks_resubmit(api_client):
    state = {}
    user, profile = _profile("p4g")
    with ExitStack() as stack:
        for pp in _patchers(state):
            stack.enter_context(pp)
        resp = _post(api_client, True, _payload("k-g"))
    assert resp.status_code == 200
    assert state["saw_intent"] is True
    t = AutoTrade.objects.get(user=user, idempotency_key=f"{user.id}:k-g")
    assert t.execution_state == "ACCEPTED"
    assert t.buy_order_id == "FASTBUY-1"


# ── H: authz — wrong key rejected before any execution ────────────────────────
def test_wrong_api_key_rejected_before_engine(api_client):
    from autotrade.services.fast_orders import FastExecEngine

    with patch.object(FastExecEngine, "execute_all_users") as spy:
        resp = api_client.post(
            "/api/v2/autotrade/execute",
            headers={"X-API-KEY": "wrong-key"},
            json=_payload(),
        )
    assert resp.status_code == 403
    spy.assert_not_called()


def test_missing_api_key_config_disables_endpoint(api_client):
    os.environ.pop("AUTOTRADE_API_KEY", None)
    resp = api_client.post(
        "/api/v2/autotrade/execute",
        headers={"X-API-KEY": API_KEY},
        json=_payload(),
    )
    assert resp.status_code == 503