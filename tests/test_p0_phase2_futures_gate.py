"""
P0 Phase-2 closure: futures executor, rollover, and copy-trading real-money
paths now route through the SAME centralized execution safety gate as options.

Every blocked scenario must never reach the broker (0 broker calls). A genuine
fresh quote reaches the broker exactly once. Profile state (enabled/paper) is
not consulted as a safety mechanism — the gate alone decides, and the tests
construct enabled/live-like profiles to prove the gate is what blocks.

No real broker API calls: all broker adapters / order services are mocked.
"""

from __future__ import annotations

import datetime as _dt
from types import SimpleNamespace

import pytest

from autotrade.services import quote_gate as qg
from autotrade.services import execution_guard as eg
from autotrade.services import live_readiness as lr

_UTC = _dt.timezone.utc
_FIXED_NOW = _dt.datetime(2026, 9, 8, 5, 30, 0, tzinfo=_UTC)  # 11:00 IST Tue


def _quote(**over):
    q = qg.QuoteDecision(True, ltp=18000.0, source="upstox",
                         broker_timestamp=None, received_at="", age_s=0.1)
    return q.__class__(**{**q.__dict__, **over})


class Profile:
    """An enabled, live-like futures profile — proving the gate (not state) blocks."""
    paper_mode = False
    futures_enabled = True
    futures_paper_mode = False
    futures_lots = 1
    lots_per_trade = 1
    upstox_access_token = "live-token"
    daily_pnl = 0
    daily_loss_limit = 3000
    max_open_trades = 3
    margin_available = 1_000_000
    kill_switch = False
    broker = "upstox"
    user = SimpleNamespace(username="liveuser", id=1)

    def __init__(self, **kw):
        self.__dict__.update(kw)

    def reset_daily_pnl_if_needed(self):
        pass

    def is_connected(self):
        return bool(self.upstox_access_token)

    @property
    def enabled(self):
        return True


def _signal(**kw):
    defaults = dict(
        direction="BUY",
        index="NIFTY",
        confidence=80,
        entry_price=0.0,
        stop_loss=0.0,
        primary_target=0.0,
        rationale="TEST",
        meta={},
    )
    defaults.update(kw)
    return SimpleNamespace(**defaults)


class FutObjects:
    """Counts broker calls and captures FuturesPosition creates."""

    def __init__(self):
        self.created = []
        self.open_count = 0
        self.dup_exists = False

    def filter(self, *_a, **_k):
        return self

    def count(self):
        return self.open_count

    def exists(self):
        return self.dup_exists

    def create(self, **kw):
        self.created.append(kw)
        return SimpleNamespace(id=len(self.created), **kw)


@pytest.fixture
def fut(monkeypatch):
    monkeypatch.setattr("django.utils.timezone.now", lambda: _FIXED_NOW)
    from autotrade.services import futures_orders as fo

    # Gate deps default to ALLOW; each test overrides what it wants to prove.
    monkeypatch.setattr(eg, "pre_trade_gate", lambda _i, paper_trade=False: (True, ""))
    monkeypatch.setattr(lr, "live_readiness", lambda _u, _p: (True, []))
    monkeypatch.setattr(qg, "validate_execution_context",
                        lambda ik, i, s, o: (True, ""))
    monkeypatch.setattr(qg, "get_live_quote", lambda ik, i: _quote())
    monkeypatch.setattr(qg, "claim_idempotency", lambda *a, **k: True)

    monkeypatch.setattr(fo, "get_futures_instrument_key",
                        lambda inst, expiry="near": "NSE_FO|12345")
    monkeypatch.setattr(fo, "get_futures_ltp",
                        lambda inst, instrument_key="": 18000.0)
    import autotrade.futures_config as fc
    monkeypatch.setattr(fc, "get_futures_config",
                        lambda inst: {"category": "index", "lot_size": 65, "margin_blow": 0})
    monkeypatch.setattr(fc, "is_instrument_trading_now", lambda *a, **k: True)

    broker = {"market_order": 0, "sl_order": 0}

    def _place_market(access_token, instrument, direction, lots, paper=True):
        broker["market_order"] += 1
        return {"status": "success", "order_id": "FUT_B1", "price": 18001.0, "qty": 65}

    def _place_sl(access_token, instrument, direction, lots, sl_price, paper=True):
        broker["sl_order"] += 1
        return {"status": "success", "order_id": "FUT_SL1", "price": 17800.0}

    monkeypatch.setattr(fo, "place_futures_market_order", _place_market)
    monkeypatch.setattr(fo, "place_futures_sl_order", _place_sl)

    objs = FutObjects()
    monkeypatch.setattr("autotrade.models.FuturesPosition",
                        SimpleNamespace(objects=objs))
    monkeypatch.setattr("autotrade.futures_config.compute_required_margin",
                        lambda *a, **k: 90000)
    monkeypatch.setattr("autotrade.futures_config.get_futures_config",
                        lambda inst: {"category": "index", "lot_size": 65})

    from autotrade.services.futures_executor import execute_futures_signal

    def exec_signal(**kw):
        return execute_futures_signal(
            _signal(**kw.pop("signal_kw", {})),
            SimpleNamespace(id=1, username="liveuser", autotrade_profile=Profile()),
            Profile(),
        )

    return SimpleNamespace(broker=broker, objs=objs, exec_signal=exec_signal)


# ── Futures executor: blocked scenarios never reach broker ──────────────────


def test_futures_genuine_quote_reaches_broker_once(monkeypatch, fut):
    monkeypatch.setattr(qg, "get_live_quote", lambda ik, i: _quote())
    ok, msg, pos_id = fut.exec_signal()
    assert ok is True
    assert fut.broker["market_order"] == 1 and fut.broker["sl_order"] == 1
    assert fut.objs.created and fut.objs.created[0]["paper_trade"] is False


def test_futures_missing_quote_blocked(monkeypatch, fut):
    monkeypatch.setattr(qg, "get_live_quote",
                        lambda ik, i: _quote(allowed=False, reason="live quote unavailable"))
    ok, msg, pos_id = fut.exec_signal()
    assert ok is False
    assert fut.broker["market_order"] == 0 and fut.broker["sl_order"] == 0
    assert fut.objs.created == []


def test_futures_synthetic_quote_blocked(monkeypatch, fut):
    monkeypatch.setattr(qg, "get_live_quote",
                        lambda ik, i: _quote(allowed=False, reason="quote provenance unavailable"))
    ok, msg, _ = fut.exec_signal()
    assert ok is False and fut.broker["market_order"] == 0


def test_futures_stale_quote_blocked(monkeypatch, fut):
    monkeypatch.setattr(qg, "get_live_quote",
                        lambda ik, i: _quote(allowed=False, reason="live quote is stale"))
    ok, msg, _ = fut.exec_signal()
    assert ok is False and fut.broker["market_order"] == 0


def test_futures_redis_failure_blocked(monkeypatch, fut):
    def boom(*a, **k):
        raise RuntimeError("redis down")

    monkeypatch.setattr(qg, "get_live_quote", boom)
    ok, msg, _ = fut.exec_signal()
    assert ok is False and fut.broker["market_order"] == 0


def test_futures_guard_exception_blocked(monkeypatch, fut):
    def boom(*a, **k):
        raise RuntimeError("guard exploded")

    monkeypatch.setattr(eg, "pre_trade_gate", boom)
    ok, msg, _ = fut.exec_signal()
    assert ok is False and fut.broker["market_order"] == 0


def test_futures_readiness_failure_blocked(monkeypatch, fut):
    monkeypatch.setattr(lr, "live_readiness",
                        lambda _u, _p: (False, [{"code": "subscription", "msg": "inactive"}]))
    ok, msg, _ = fut.exec_signal()
    assert ok is False and fut.broker["market_order"] == 0


def test_futures_guard_deny_blocked(monkeypatch, fut):
    monkeypatch.setattr(eg, "pre_trade_gate",
                        lambda _i, paper_trade=False: (False, "WS stale"))
    ok, msg, _ = fut.exec_signal()
    assert ok is False and "WS stale" in msg and fut.broker["market_order"] == 0


def test_futures_context_invalid_blocked(monkeypatch, fut):
    monkeypatch.setattr(qg, "validate_execution_context",
                        lambda ik, i, s, o: (False, "invalid index"))
    ok, msg, _ = fut.exec_signal()
    assert ok is False and fut.broker["market_order"] == 0


def test_futures_idempotency_deny_blocked(monkeypatch, fut):
    monkeypatch.setattr(qg, "claim_idempotency", lambda *a, **k: False)
    ok, msg, _ = fut.exec_signal()
    assert ok is False and "duplicate" in msg and fut.broker["market_order"] == 0


def test_futures_duplicate_request_no_second_order(monkeypatch, fut):
    flags = {"claimed": False}

    def claim(scope, key):
        if flags["claimed"]:
            return False
        flags["claimed"] = True
        return True

    monkeypatch.setattr(qg, "claim_idempotency", claim)
    ok1, msg1, _ = fut.exec_signal()
    assert ok1 is True and fut.broker["market_order"] == 1
    ok2, msg2, _ = fut.exec_signal()
    assert ok2 is False and "duplicate" in msg2 and fut.broker["market_order"] == 1


def test_futures_no_token_blocked_even_with_genuine_quote(monkeypatch, fut):
    monkeypatch.setattr(qg, "get_live_quote", lambda ik, i: _quote())

    def no_token_signal(**kw):
        from autotrade.services.futures_executor import execute_futures_signal
        prof = Profile(upstox_access_token="")
        return execute_futures_signal(
            _signal(), SimpleNamespace(id=1, username="u"), prof)

    ok, msg, _ = no_token_signal()
    assert ok is False and fut.broker["market_order"] == 0


def test_futures_live_like_profile_still_blocked_without_genuine_quote(monkeypatch, fut):
    monkeypatch.setattr(qg, "get_live_quote",
                        lambda ik, i: _quote(allowed=False, reason="quote provenance unavailable"))
    ok, msg, _ = fut.exec_signal()
    assert ok is False and fut.broker["market_order"] == 0


# ── Copytrade: real order path routes through the centralized gate ──────────


class _SubQS(list):
    def select_related(self, *_a, **_k):
        return self


class _CopiedTradeSink:
    def __init__(self):
        self.rows = []
        self.objects = self

    def filter(self, *_a, **_k):
        return self

    def create(self, **kw):
        self.rows.append(kw)
        return SimpleNamespace(**kw)


def _follower_profile(**kw):
    p = Profile(upstox_access_token="tok")
    p.paper_mode = kw.pop("paper", False)
    p.futures_paper_mode = False
    return p


def _copy_sub(**kw):
    paper = kw.pop("paper", False)
    connected = kw.pop("connected", True)
    prof = _follower_profile(paper=paper)
    prof.is_connected = connected  # override property via instance attr (read in loop)
    sub = SimpleNamespace(
        id=1,
        paper_mode=paper,
        risk_multiplier=1,
        max_capital=None,
        follower=SimpleNamespace(
            id=9, username="follower", autotrade_profile=prof),
    )
    return sub


@pytest.fixture
def cp(monkeypatch):
    monkeypatch.setattr("django.utils.timezone.now", lambda: _FIXED_NOW)
    monkeypatch.setattr(eg, "pre_trade_gate", lambda _i, paper_trade=False: (True, ""))
    monkeypatch.setattr(lr, "live_readiness", lambda _u, _p: (True, []))
    monkeypatch.setattr(qg, "validate_execution_context",
                        lambda ik, i, s, o: (True, ""))
    monkeypatch.setattr(qg, "get_live_quote", lambda ik, i: _quote(ltp=102.0))
    monkeypatch.setattr(qg, "claim_idempotency", lambda *a, **k: True)

    class Adapter:
        def __init__(self):
            self.buy_calls = 0
            self.sl_calls = 0

        def place_market_buy(self, ik, qty):
            self.buy_calls += 1
            return "COPY_OB1"

        def place_sl_sell(self, ik, qty, trig, lim):
            self.sl_calls += 1
            return "COPY_SL1"

    adapter = Adapter()
    from autotrade.services import broker_adapter as ba
    monkeypatch.setattr(ba, "get_broker_adapter", lambda *a, **k: adapter)
    from autotrade.services import instrument_lookup as il
    monkeypatch.setattr(il, "get_instrument_key",
                        lambda idx, strike, side, expiry: "NSE_FO|900")
    monkeypatch.setattr("marketdata.models.get_index_config",
                        lambda idx: {"lot_size": 65})

    sink = _CopiedTradeSink()

    signal = SimpleNamespace(id=1, index="NIFTY", direction="CE", strike=23500,
                             entry_lo=100.0, stop_loss=75.0, target1=135.0,
                             valid_until=None)

    monkeypatch.setattr("copytrade.models.CopySubscription",
                        SimpleNamespace(objects=SimpleNamespace(filter=lambda **k: _SubQS())))
    monkeypatch.setattr("copytrade.models.CopiedTrade",
                        SimpleNamespace(objects=sink))
    monkeypatch.setattr("accounts.models.TradeSignal",
                        SimpleNamespace(objects=SimpleNamespace(get=lambda id: signal)))

    from copytrade import tasks as copy_tasks
    from copytrade.tasks import copy_trade_signal

    # Live copy routing is disabled in production (COPY_LIVE_EXECUTION_ENABLED
    # = False, owner decision pending). These tests exercise the quote/guard
    # gates that sit behind that switch, so enable it here only; the adapter is
    # a fake and no real broker is reachable.
    monkeypatch.setattr(copy_tasks, "COPY_LIVE_EXECUTION_ENABLED", True)

    def drive(subs):
        # Temporarily replace the CopySubscription.objects.filter result.
        monkeypatch.setattr(
            "copytrade.models.CopySubscription",
            SimpleNamespace(objects=SimpleNamespace(
                filter=lambda **k: _SubQS(subs))),
        )
        copy_trade_signal(1)
        return sink, adapter

    return SimpleNamespace(adapter=adapter, drive=drive)


def test_copytrade_genuine_quote_reaches_broker_once(cp):
    sink, adapter = cp.drive([_copy_sub(paper=False, connected=True)])
    assert adapter.buy_calls == 1 and adapter.sl_calls == 1
    assert sink.rows and sink.rows[0]["paper_trade"] is False


def test_copytrade_synthetic_quote_blocked(monkeypatch, cp):
    monkeypatch.setattr(qg, "get_live_quote",
                        lambda ik, i: _quote(allowed=False, reason="quote provenance unavailable"))
    sink, adapter = cp.drive([_copy_sub(paper=False, connected=True)])
    assert adapter.buy_calls == 0 and adapter.sl_calls == 0


def test_copytrade_missing_quote_blocked(monkeypatch, cp):
    monkeypatch.setattr(qg, "get_live_quote",
                        lambda ik, i: _quote(allowed=False, reason="live quote unavailable"))
    _, adapter = cp.drive([_copy_sub(paper=False, connected=True)])
    assert adapter.buy_calls == 0 and adapter.sl_calls == 0


def test_copytrade_guard_deny_blocked(monkeypatch, cp):
    monkeypatch.setattr(eg, "pre_trade_gate",
                        lambda _i, paper_trade=False: (False, "WS stale"))
    _, adapter = cp.drive([_copy_sub(paper=False, connected=True)])
    assert adapter.buy_calls == 0 and adapter.sl_calls == 0


def test_copytrade_guard_exception_blocked(monkeypatch, cp):
    def boom(*a, **k):
        raise RuntimeError("guard exploded")

    monkeypatch.setattr(eg, "pre_trade_gate", boom)
    _, adapter = cp.drive([_copy_sub(paper=False, connected=True)])
    assert adapter.buy_calls == 0 and adapter.sl_calls == 0


def test_option_spread_credit_is_not_a_futures_price(monkeypatch, fut):
    """12 Oct: an Iron Condor's net credit (₹54) was booked as a short-futures
    entry vs LTP ~18,000 and logged a -₹14 lakh paper loss. Rejected now."""
    ok, msg, pos_id = fut.exec_signal(signal_kw={"direction": "SELL", "entry_price": 54.17,
                                                 "stop_loss": 81.26, "primary_target": 32.5})
    assert ok is False and "not a" in msg and pos_id is None
    assert fut.broker["market_order"] == 0 and not fut.objs.created


def test_futures_price_within_band_still_trades(monkeypatch, fut):
    ok, msg, _ = fut.exec_signal(signal_kw={"entry_price": 18050.0})
    assert ok is True and fut.broker["market_order"] == 1
