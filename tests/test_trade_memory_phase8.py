"""
Phase 8 — Trade Intelligence / Trade Memory test suite.

Covers the evidence-grounded trade-memory layer:
  * deterministic creation + idempotency (worker-retry safe via source-linked IDs)
  * tenant isolation (cross-user memory never returns; services and API both 404)
  * broker-confirmed facts updater (never overwrites genuine facts with None)
  * timeline / summary determinism
  * outcome classification semantics (WIN / DIRECTION_WIN_LOSS / LOSS / UNKNOWN;
    the "direction wrong but net positive" edge stays UNKNOWN, never invented)
  * review separation (FACT / EVIDENCE / INTERPRETATION / UNKNOWN) + genuine-only
    market context, historical context, MFE/MAE, trap association (never causation)
  * learning reflections (deterministic, auto_applied=False) + journal integration
    (writes an accounts.TradeJournalEntry only; never mutates strategy/profile)
  * AI trade review through the AI Gateway boundary (fakes only) with clean
    fallback on any failure; AI never alters facts/evidence
  * FastAPI retrieval API auth (X-API-Key → APIToken) + tenant scoping
  * execution-side writer bridges (AutoTrade / CopiedTrade) fail-soft + idempotent
  * static AST isolation proofs: mbie.trade_memory never imports execution/broker
    modules; trade-memory hook points exist only in task modules (not per-tick)

No real broker, AI provider, or network is contacted — everything is mocked.
"""
import ast
import datetime
import json
from pathlib import Path

import pytest
from unittest.mock import patch

from django.contrib.auth.models import User
from django.utils import timezone

BASE = Path(__file__).resolve().parents[1]


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────


def _make_user(name="user1"):
    return User.objects.create_user(name, password="x")


def _base_execution_data(**over):
    now = timezone.now()
    data = {
        "index": "NIFTY",
        "symbol": "NIFTY26SEP24400CE",
        "trade_type": "CE",
        "action": "BUY",
        "quantity": 65,
        "lot_size": 65,
        "entry_price_requested": 100.0,
        "entry_qty_requested": 65,
        "timestamp_requested": now,
        "timestamp_executed": now,
        "order_type": "LIMIT",
        "product_type": "MIS",
        "validity": "DAY",
        "exchange": "NFO",
        "exchange_timestamp": now,
        "entry_price_actual": 100.0,
        "entry_cost": 6500.0,
        "timestamp_closed": now + datetime.timedelta(minutes=5),
        "gross_pnl": 1050.0,
        "net_pnl": 1000.0,
        "exit_value": 7550.0,
        "pnl_pct": 15.3,
    }
    data.update(over)
    return data


def _make_memory(user, **over):
    from mbie.trade_memory.services import create_trade_memory_from_execution

    mem, created = create_trade_memory_from_execution(
        _base_execution_data(**over), user
    )
    assert created
    return mem


def _make_state(index, ts, spot, synthetic=False):
    from mbie.models import HistoricalMarketState

    return HistoricalMarketState.objects.create(
        index=index,
        timestamp=ts,
        state_json={
            "identity": {
                "index": index,
                "timestamp": ts.isoformat(),
                "trading_date": ts.strftime("%Y-%m-%d"),
            },
            "price": {
                "ltp": {
                    "value": spot,
                    "source": "test",
                    "observed_at": ts.isoformat(),
                    "freshness": "SYNTHETIC" if synthetic else "FRESH",
                    "is_synthetic": synthetic,
                    "detail": "",
                }
            },
        },
    )


def _make_trap(index="NIFTY", detection_timestamp=None):
    from mbie.traps.models import TrapEpisode
    from traps.models import TrapSignal

    ts = detection_timestamp or (timezone.now() - datetime.timedelta(minutes=30))
    signal = TrapSignal.objects.create(
        index=index,
        trap_type="BUYER_TRAP",
        action="BUY_CE",
        confidence=80,
        status="ACTIVE",
    )
    return TrapEpisode.objects.create(
        trap_signal=signal,
        episode_id=TrapEpisode.generate_episode_id(signal),
        index=index,
        trap_type=signal.trap_type,
        action=signal.action,
        confidence=signal.confidence,
        detection_timestamp=ts,
        spot=100.0,
        strike=24400,
        entry_lo=90.0,
        entry_hi=110.0,
        target1=150.0,
        target2=190.0,
        stop_loss=78.0,
        lifecycle_status="DETECTED",
        data_quality="FRESH",
        is_synthetic=False,
    )


def _make_autotrade(user, **over):
    from autotrade.models import AutoTrade

    defaults = {
        "user": user,
        "index": "NIFTY",
        "strike": 24400,
        "option_type": "CE",
        "lots": 1,
        "lot_size": 65,
        "quantity": 65,
        "entry_price": 100.0,
        "sl_price": 78.0,
        "target_price": 150.0,
        "exit_price": 105.0,
        "pnl": 325.0,
        "brokerage": 20.0,
        "net_pnl": 305.0,
        "status": "CLOSED",
        "paper_trade": True,
        "created_at": timezone.now() - datetime.timedelta(hours=1),
        "closed_at": timezone.now(),
        "exit_reason": "TARGET",
    }
    defaults.update(over)
    return AutoTrade.objects.create(**defaults)


def _make_copied_trade(subscription, **over):
    from copytrade.models import CopiedTrade

    defaults = {
        "subscription": subscription,
        "index": "NIFTY",
        "direction": "CE",
        "strike": 24400,
        "lots": 1,
        "entry_price": 100.0,
        "exit_price": 105.0,
        "pnl": 7.69,
        "pnl_pct": 7.69,
        "status": "CLOSED",
        "paper_trade": True,
        "exit_execution_state": "FILLED",
        "created_at": timezone.now() - datetime.timedelta(hours=1),
        "closed_at": timezone.now(),
    }
    defaults.update(over)
    return CopiedTrade.objects.create(**defaults)


def _iter_py(path):
    return sorted(Path(path).rglob("*.py"))


# ─────────────────────────────────────────────────────────────────────────────
# 1. Deterministic creation + idempotency
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.django_db
def test_create_persists_required_facts():
    from mbie.trade_memory.models import TradeMemory

    user = _make_user()
    mem = _make_memory(user)
    assert mem.index == "NIFTY"
    assert mem.action == "BUY"
    assert mem.quantity == 65
    assert mem.gross_pnl == 1050.0
    assert mem.timestamp_closed is not None
    assert TradeMemory.objects.filter(trade_id=mem.trade_id).count() == 1


@pytest.mark.django_db
def test_idempotent_recreate_returns_existing():
    from mbie.trade_memory.services import create_trade_memory_from_execution

    user = _make_user()
    data = _base_execution_data()
    mem1, created1 = create_trade_memory_from_execution(data, user)
    mem2, created2 = create_trade_memory_from_execution(data, user)
    assert created1 is True and created2 is False
    assert mem1.trade_id == mem2.trade_id
    assert mem1.pk == mem2.pk


@pytest.mark.django_db
def test_trade_id_override_used_verbatim():
    from mbie.trade_memory.services import create_trade_memory_from_execution

    user = _make_user()
    data = _base_execution_data()
    mem, created = create_trade_memory_from_execution(
        data, user, trade_id_override="MY_STABLE_ID"
    )
    assert created and mem.trade_id == "MY_STABLE_ID"


@pytest.mark.django_db
def test_missing_required_field_raises_valueerror():
    from mbie.trade_memory.services import create_trade_memory_from_execution

    user = _make_user()
    data = _base_execution_data()
    del data["lot_size"]
    with pytest.raises(ValueError):
        create_trade_memory_from_execution(data, user)


@pytest.mark.django_db
def test_generate_trade_id_is_stable():
    from mbie.trade_memory.models import TradeMemory

    user = _make_user()
    ts = timezone.now()
    a = TradeMemory.generate_trade_id(user.id, "NIFTY", "SYM", ts)
    b = TradeMemory.generate_trade_id(user.id, "NIFTY", "SYM", ts)
    assert a == b
    c = TradeMemory.generate_trade_id(user.id, "NIFTY", "SYM", ts + datetime.timedelta(seconds=1))
    assert a != c


@pytest.mark.django_db
def test_generate_source_trade_id_stable_and_distinct():
    from mbie.trade_memory.models import TradeMemory

    user = _make_user()
    a = TradeMemory.generate_source_trade_id(user.id, "autotrade", 7)
    b = TradeMemory.generate_source_trade_id(user.id, "autotrade", 7)
    assert a == b
    other = TradeMemory.generate_source_trade_id(user.id, "autotrade", 8)
    another_user_id = user.id + 1000
    cross = TradeMemory.generate_source_trade_id(another_user_id, "autotrade", 7)
    assert a != other and a != cross


@pytest.mark.django_db
def test_source_linked_capture_is_worker_retry_idempotent():
    from autotrade.trade_memory_bridge import capture_autotrade
    from mbie.trade_memory.models import TradeMemory

    user = _make_user()
    trade = _make_autotrade(user)
    t1, created1 = capture_autotrade(trade)
    t2, created2 = capture_autotrade(trade)
    assert created1 is True and created2 is False and t1 == t2
    assert TradeMemory.objects.filter(trade_id=t1).count() == 1


# ─────────────────────────────────────────────────────────────────────────────
# 2. Execution facts preservation (honest separation)
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.django_db
def test_live_unverified_entry_is_not_fabricated():
    user = _make_user()
    trade = _make_autotrade(user, paper_trade=False)
    trade.fill_verified = False
    trade.fill_price_actual = None
    trade.save()

    from autotrade.trade_memory_bridge import capture_autotrade
    from mbie.trade_memory.services import get_trade_memory_by_id

    t_id, _ = capture_autotrade(trade)
    mem = get_trade_memory_by_id(t_id, user)
    assert mem.entry_price_actual is None
    assert mem.entry_price_requested is not None


@pytest.mark.django_db
def test_paper_capture_sets_synthetic_flags():
    user = _make_user()
    trade = _make_autotrade(user, paper_trade=True)
    from autotrade.trade_memory_bridge import capture_autotrade
    from mbie.trade_memory.services import get_trade_memory_by_id

    t_id, _ = capture_autotrade(trade)
    mem = get_trade_memory_by_id(t_id, user)
    assert mem.is_synthetic is True
    assert mem.data_source == "SIMULATED"
    assert mem.data_quality == "SYNTHETIC"


@pytest.mark.django_db
def test_paper_capture_surfaces_simulated_exit_price():
    user = _make_user()
    trade = _make_autotrade(user, paper_trade=True, exit_price=105.0)
    from autotrade.trade_memory_bridge import capture_autotrade
    from mbie.trade_memory.services import get_trade_memory_by_id

    t_id, _ = capture_autotrade(trade)
    mem = get_trade_memory_by_id(t_id, user)
    assert mem.exit_price_actual == 105.0
    assert mem.exit_fill_verified is False


@pytest.mark.django_db
def test_live_capture_uses_upstox_provenance():
    user = _make_user()
    trade = _make_autotrade(user, paper_trade=False, fill_verified=True, fill_price_actual=100.25)
    from autotrade.trade_memory_bridge import capture_autotrade
    from mbie.trade_memory.services import get_trade_memory_by_id

    t_id, _ = capture_autotrade(trade)
    mem = get_trade_memory_by_id(t_id, user)
    assert mem.data_source == "UPSTOX"
    assert mem.data_quality == "FRESH"
    assert mem.is_synthetic is False
    assert mem.entry_price_actual == 100.25


@pytest.mark.django_db
def test_closed_autotrade_residual_open_qty_zero():
    user = _make_user()
    trade = _make_autotrade(user, paper_trade=False, fill_verified=True, fill_price_actual=100.25)
    from autotrade.trade_memory_bridge import capture_autotrade
    from mbie.trade_memory.services import get_trade_memory_by_id

    t_id, _ = capture_autotrade(trade)
    mem = get_trade_memory_by_id(t_id, user)
    assert mem.residual_open_qty == 0
    assert mem.residual_reconciled is True


@pytest.mark.django_db
def test_open_with_t1_fill_residual_is_known_remainder():
    user = _make_user()
    trade = _make_autotrade(
        user,
        paper_trade=False,
        status="OPEN",
        fill_verified=True,
        fill_price_actual=100.25,
        quantity=65,
        t1_exit_fill_qty_actual=30,
        half_exited=True,
    )
    from autotrade.trade_memory_bridge import capture_autotrade
    from mbie.trade_memory.services import get_trade_memory_by_id

    t_id, _ = capture_autotrade(trade)
    mem = get_trade_memory_by_id(t_id, user)
    assert mem.residual_open_qty == 35


@pytest.mark.django_db
def test_capture_does_not_mutate_autotrade_row():
    from autotrade.trade_memory_bridge import capture_autotrade

    user = _make_user()
    trade = _make_autotrade(user)
    before = (trade.pnl, trade.status, trade.exit_price, trade.net_pnl)
    capture_autotrade(trade)
    trade.refresh_from_db()
    assert (trade.pnl, trade.status, trade.exit_price, trade.net_pnl) == before


# ─────────────────────────────────────────────────────────────────────────────
# 3. apply_broker_confirmed_facts safety
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.django_db
def test_apply_facts_updates_t1_and_exit():
    from mbie.trade_memory.services import apply_broker_confirmed_facts

    user = _make_user()
    mem = _make_memory(user)
    updated = apply_broker_confirmed_facts(
        mem.trade_id,
        user,
        {
            "t1_exit_fill_qty_actual": 32,
            "t1_exit_fill_price_actual": 150.0,
            "t1_exit_verified": True,
            "exit_fill_verified": True,
            "exit_price_actual": 105.0,
            "exit_reason": "TARGET",
        },
    )
    mem.refresh_from_db()
    assert mem.t1_exit_fill_qty_actual == 32
    assert mem.t1_exit_verified is True
    assert mem.exit_fill_verified is True
    assert mem.exit_reason == "TARGET"


@pytest.mark.django_db
def test_apply_facts_never_overwrites_genuine_with_none():
    from mbie.trade_memory.services import apply_broker_confirmed_facts

    user = _make_user()
    mem = _make_memory(user)
    apply_broker_confirmed_facts(
        mem.trade_id, user, {"t1_exit_fill_qty_actual": 32, "t1_exit_verified": True}
    )
    apply_broker_confirmed_facts(
        mem.trade_id, user, {"t1_exit_fill_qty_actual": None, "t1_exit_verified": False}
    )
    mem.refresh_from_db()
    assert mem.t1_exit_fill_qty_actual == 32
    assert mem.t1_exit_verified is True


@pytest.mark.django_db
def test_apply_facts_ignores_non_broker_fields():
    from mbie.trade_memory.services import apply_broker_confirmed_facts

    user = _make_user()
    mem = _make_memory(user)
    apply_broker_confirmed_facts(mem.trade_id, user, {"net_pnl": 999999, "entry_price_actual": 1.0})
    mem.refresh_from_db()
    assert mem.net_pnl != 999999
    assert mem.entry_price_actual != 1.0


@pytest.mark.django_db
def test_apply_facts_create_if_missing_supplied():
    from mbie.trade_memory.services import (
        apply_broker_confirmed_facts,
        get_trade_memory_by_id,
    )

    user = _make_user()
    target_id = "TRADE_FACT_TEST_123"
    updated = apply_broker_confirmed_facts(
        target_id,
        user,
        {
            "exit_fill_verified": True,
            "exit_price_actual": 99.0,
            "_create": _base_execution_data(net_pnl=10.0),
        },
    )
    assert updated is not None
    mem = get_trade_memory_by_id(target_id, user)
    assert mem is not None
    assert mem.exit_price_actual == 99.0


@pytest.mark.django_db
def test_apply_facts_missing_row_without_create_returns_none():
    from mbie.trade_memory.services import apply_broker_confirmed_facts

    user = _make_user()
    assert apply_broker_confirmed_facts("NOPE", user, {"exit_fill_verified": True}) is None


# ─────────────────────────────────────────────────────────────────────────────
# 4. Timeline / summary determinism
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.django_db
def test_timeline_contains_requested_and_executed_events():
    from mbie.trade_memory.timeline import build_trade_timeline

    user = _make_user()
    mem = _make_memory(user)
    tl = build_trade_timeline(mem)
    types = [e["event_type"] for e in tl["events"]]
    assert "ORDER_REQUESTED" in types and "ORDER_EXECUTED" in types


@pytest.mark.django_db
def test_timeline_contains_close_event_and_phase8():
    from mbie.trade_memory.timeline import build_trade_timeline

    user = _make_user()
    mem = _make_memory(user, exit_reason="TARGET", timestamp_closed=timezone.now())
    tl = build_trade_timeline(mem)
    types = [e["event_type"] for e in tl["events"]]
    assert "TRADE_CLOSED" in types
    from mbie.trade_memory.timeline import build_trade_timeline_summary
    summary = build_trade_timeline_summary(mem)
    assert "phase8" in summary


@pytest.mark.django_db
def test_timeline_has_t1_event_when_t1_recorded():
    from mbie.trade_memory.timeline import build_trade_timeline

    user = _make_user()
    mem = _make_memory(
        user,
        t1_exit_state="FILLED",
        t1_exit_fill_qty_actual=32,
        t1_exit_verified=True,
        timestamp_target1_triggered=timezone.now(),
    )
    tl = build_trade_timeline(mem)
    types = [e["event_type"] for e in tl["events"]]
    assert any("TARGET1" in t for t in types)


# ─────────────────────────────────────────────────────────────────────────────
# 5. Outcome classification
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.django_db
def test_outcome_win_ce_direction_up_net_positive():
    from mbie.trade_memory.outcomes import classify_trade_outcome

    user = _make_user()
    now = timezone.now()
    executed = now - datetime.timedelta(minutes=10)
    closed = now - datetime.timedelta(minutes=1)
    _make_state("NIFTY", executed - datetime.timedelta(seconds=5), 24000.0)
    _make_state("NIFTY", closed - datetime.timedelta(seconds=5), 24100.0)
    mem = _make_memory(
        user,
        index="NIFTY",
        trade_type="CE",
        timestamp_executed=executed,
        timestamp_closed=closed,
        net_pnl=500.0,
    )
    result = classify_trade_outcome(mem)
    assert result["outcome"] == "WIN"
    assert result["direction_correct"] is True


@pytest.mark.django_db
def test_outcome_loss_ce_direction_down_net_negative():
    from mbie.trade_memory.outcomes import classify_trade_outcome

    user = _make_user()
    now = timezone.now()
    executed = now - datetime.timedelta(minutes=10)
    closed = now - datetime.timedelta(minutes=1)
    _make_state("NIFTY", executed - datetime.timedelta(seconds=5), 24000.0)
    _make_state("NIFTY", closed - datetime.timedelta(seconds=5), 23900.0)
    mem = _make_memory(
        user,
        index="NIFTY",
        trade_type="CE",
        timestamp_executed=executed,
        timestamp_closed=closed,
        net_pnl=-500.0,
    )
    result = classify_trade_outcome(mem)
    assert result["outcome"] == "LOSS"
    assert result["direction_correct"] is False


@pytest.mark.django_db
def test_outcome_direction_win_loss_ce_direction_up_net_negative():
    from mbie.trade_memory.outcomes import classify_trade_outcome

    user = _make_user()
    now = timezone.now()
    executed = now - datetime.timedelta(minutes=10)
    closed = now - datetime.timedelta(minutes=1)
    _make_state("NIFTY", executed - datetime.timedelta(seconds=5), 24000.0)
    _make_state("NIFTY", closed - datetime.timedelta(seconds=5), 24010.0)
    mem = _make_memory(
        user,
        index="NIFTY",
        trade_type="CE",
        timestamp_executed=executed,
        timestamp_closed=closed,
        net_pnl=-50.0,
    )
    result = classify_trade_outcome(mem)
    assert result["outcome"] == "DIRECTION_WIN_LOSS"


@pytest.mark.django_db
def test_outcome_unknown_direction_wrong_but_net_positive():
    """Documented decision: direction wrong + profit is NOT a clean label."""
    from mbie.trade_memory.outcomes import classify_trade_outcome

    user = _make_user()
    now = timezone.now()
    executed = now - datetime.timedelta(minutes=10)
    closed = now - datetime.timedelta(minutes=1)
    _make_state("NIFTY", executed - datetime.timedelta(seconds=5), 24000.0)
    _make_state("NIFTY", closed - datetime.timedelta(seconds=5), 23950.0)
    mem = _make_memory(
        user,
        index="NIFTY",
        trade_type="CE",
        timestamp_executed=executed,
        timestamp_closed=closed,
        net_pnl=200.0,
    )
    result = classify_trade_outcome(mem)
    assert result["outcome"] == "UNKNOWN"


@pytest.mark.django_db
def test_outcome_unknown_when_no_spot_states():
    from mbie.trade_memory.outcomes import classify_trade_outcome

    user = _make_user()
    mem = _make_memory(user, net_pnl=500.0)
    result = classify_trade_outcome(mem)
    assert result["outcome"] == "UNKNOWN"
    assert result["unknowns"]


@pytest.mark.django_db
def test_outcome_unknown_for_synthetic_memory():
    from mbie.trade_memory.outcomes import classify_trade_outcome

    user = _make_user()
    mem = _make_memory(user, is_synthetic=True, data_quality="SYNTHETIC")
    result = classify_trade_outcome(mem)
    assert result["outcome"] == "UNKNOWN"


@pytest.mark.django_db
def test_outcome_unknown_when_net_pnl_missing():
    from mbie.trade_memory.outcomes import classify_trade_outcome

    user = _make_user()
    now = timezone.now()
    executed = now - datetime.timedelta(minutes=10)
    closed = now - datetime.timedelta(minutes=1)
    _make_state("NIFTY", executed - datetime.timedelta(seconds=5), 24000.0)
    _make_state("NIFTY", closed - datetime.timedelta(seconds=5), 24100.0)
    mem = _make_memory(
        user,
        index="NIFTY",
        trade_type="CE",
        timestamp_executed=executed,
        timestamp_closed=closed,
        net_pnl=None,
    )
    result = classify_trade_outcome(mem)
    assert result["outcome"] == "UNKNOWN"


# ─────────────────────────────────────────────────────────────────────────────
# 6. Review: separation + genuine-only evidence
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.django_db
def test_review_has_separated_sections():
    from mbie.trade_memory.review import create_trade_review

    user = _make_user()
    mem = _make_memory(user)
    review = create_trade_review(mem)
    sec = review["separation"]
    assert {"fact", "evidence", "interpretation", "unknown"} <= set(sec)


@pytest.mark.django_db
def test_review_metadata_has_outcome():
    from mbie.trade_memory.review import create_trade_review

    user = _make_user()
    mem = _make_memory(user)
    review = create_trade_review(mem)
    assert "outcome" in review["metadata"]


@pytest.mark.django_db
def test_review_market_context_genuine_when_states_present():
    from mbie.trade_memory.review import create_trade_review

    user = _make_user()
    now = timezone.now()
    executed = now - datetime.timedelta(minutes=10)
    _make_state("NIFTY", executed - datetime.timedelta(seconds=30), 24000.0)
    mem = _make_memory(user, index="NIFTY", timestamp_executed=executed)
    review = create_trade_review(mem)
    ctx = review["separation"]["evidence"]["market_context"]
    assert ctx["index_value_genuine"] is True
    assert ctx["index_value_at_execution"] == 24000.0


@pytest.mark.django_db
def test_review_market_context_unknown_when_synthetic_only():
    from mbie.trade_memory.review import create_trade_review

    user = _make_user()
    now = timezone.now()
    executed = now - datetime.timedelta(minutes=10)
    _make_state("NIFTY", executed - datetime.timedelta(seconds=30), 24000.0, synthetic=True)
    mem = _make_memory(user, index="NIFTY", timestamp_executed=executed)
    review = create_trade_review(mem)
    ctx = review["separation"]["evidence"]["market_context"]
    assert ctx["index_value_genuine"] is False


@pytest.mark.django_db
def test_review_mfe_of_genuine_series():
    from mbie.trade_memory.review import create_trade_review

    user = _make_user()
    now = timezone.now()
    executed = now - datetime.timedelta(minutes=10)
    closed = now - datetime.timedelta(minutes=1)
    _make_state("NIFTY", executed + datetime.timedelta(seconds=5), 24000.0)
    _make_state("NIFTY", executed + datetime.timedelta(minutes=2), 24200.0)
    _make_state("NIFTY", executed + datetime.timedelta(minutes=5), 24100.0)
    _make_state("NIFTY", closed - datetime.timedelta(seconds=5), 24150.0)
    mem = _make_memory(
        user,
        index="NIFTY",
        trade_type="CE",
        timestamp_executed=executed,
        timestamp_closed=closed,
    )
    review = create_trade_review(mem)
    mfe = review["separation"]["interpretation"]["mfe_mae"]
    assert mfe["max_favorable_excursion"] == 200.0
    assert mfe["max_adverse_excursion"] == 0.0


@pytest.mark.django_db
def test_review_mae_of_pe_trade():
    from mbie.trade_memory.review import create_trade_review

    user = _make_user()
    now = timezone.now()
    executed = now - datetime.timedelta(minutes=10)
    closed = now - datetime.timedelta(minutes=1)
    _make_state("NIFTY", executed + datetime.timedelta(seconds=5), 24000.0)
    _make_state("NIFTY", executed + datetime.timedelta(minutes=2), 23800.0)
    mem = _make_memory(
        user,
        index="NIFTY",
        trade_type="PE",
        timestamp_executed=executed,
        timestamp_closed=closed,
    )
    review = create_trade_review(mem)
    mfe = review["separation"]["interpretation"]["mfe_mae"]
    assert mfe["max_favorable_excursion"] == 200.0


@pytest.mark.django_db
def test_review_mfe_not_available_with_single_observation():
    from mbie.trade_memory.review import create_trade_review

    user = _make_user()
    now = timezone.now()
    executed = now - datetime.timedelta(minutes=10)
    closed = now - datetime.timedelta(minutes=1)
    _make_state("NIFTY", executed + datetime.timedelta(seconds=5), 24000.0)
    mem = _make_memory(
        user,
        index="NIFTY",
        trade_type="CE",
        timestamp_executed=executed,
        timestamp_closed=closed,
    )
    review = create_trade_review(mem)
    mfe = review["separation"]["interpretation"]["mfe_mae"]
    assert mfe["max_favorable_excursion"] is None


@pytest.mark.django_db
def test_review_synthetic_states_excluded_from_series():
    from mbie.trade_memory.review import create_trade_review

    user = _make_user()
    now = timezone.now()
    executed = now - datetime.timedelta(minutes=10)
    closed = now - datetime.timedelta(minutes=1)
    _make_state("NIFTY", executed + datetime.timedelta(seconds=5), 24000.0)
    _make_state("NIFTY", executed + datetime.timedelta(minutes=2), 99999.0, synthetic=True)
    _make_state("NIFTY", executed + datetime.timedelta(minutes=4), 24100.0)
    mem = _make_memory(
        user,
        index="NIFTY",
        trade_type="CE",
        timestamp_executed=executed,
        timestamp_closed=closed,
    )
    review = create_trade_review(mem)
    mfe = review["separation"]["interpretation"]["mfe_mae"]
    assert mfe["max_favorable_excursion"] == 100.0


@pytest.mark.django_db
def test_review_historical_context_observable_ranges_no_fabrication():
    from mbie.trade_memory.review import create_trade_review

    user = _make_user()
    now = timezone.now()
    executed = now - datetime.timedelta(minutes=10)
    _make_state("NIFTY", executed - datetime.timedelta(minutes=5), 23900.0)
    _make_state("NIFTY", executed - datetime.timedelta(minutes=2), 24050.0)
    mem = _make_memory(user, index="NIFTY", timestamp_executed=executed)
    review = create_trade_review(mem)
    hist = review["separation"]["evidence"]["historical_context"]
    assert hist["genuine_observations"] >= 2
    assert hist["summary"]["min_spot"] == 23900.0
    assert hist["summary"]["max_spot"] == 24050.0
    assert hist["fabricated"] is False


@pytest.mark.django_db
def test_review_historical_context_empty_safe():
    from mbie.trade_memory.review import create_trade_review

    user = _make_user()
    mem = _make_memory(user, timestamp_executed=timezone.now())
    review = create_trade_review(mem)
    hist = review["separation"]["evidence"]["historical_context"]
    assert hist["available"] is False
    assert "note" in hist


@pytest.mark.django_db
def test_review_trap_evidence_never_claims_causation():
    from mbie.trade_memory.review import create_trade_review

    user = _make_user()
    now = timezone.now()
    executed = now - datetime.timedelta(minutes=10)
    trap = _make_trap(detection_timestamp=executed - datetime.timedelta(minutes=20))
    mem = _make_memory(user, index="NIFTY", timestamp_executed=executed)
    review = create_trade_review(mem)
    trap_evidence = review["separation"]["evidence"]["trap_evidence"]
    assert trap_evidence["causation"] is False
    found = (
        trap.episode_id
        in [t["episode_id"] for t in trap_evidence.get("temporally_overlapping", [])]
    )
    assert found


@pytest.mark.django_db
def test_review_trap_no_association_when_none():
    from mbie.trade_memory.review import create_trade_review

    user = _make_user()
    now = timezone.now()
    executed = now - datetime.timedelta(days=20)
    mem = _make_memory(user, index="NIFTY", timestamp_executed=executed)
    review = create_trade_review(mem)
    trap_evidence = review["separation"]["evidence"]["trap_evidence"]
    assert trap_evidence["association"] == "NONE"
    assert trap_evidence["traps"] == []


@pytest.mark.django_db
def test_review_unknowns_include_exit_not_verified():
    from mbie.trade_memory.review import create_trade_review

    user = _make_user()
    mem = _make_memory(user, timestamp_closed=timezone.now(), exit_fill_verified=False)
    review = create_trade_review(mem)
    unknown = "\n".join(review["separation"]["unknown"])
    assert " broker-confirmed" in unknown


@pytest.mark.django_db
def test_review_unknowns_include_mfe_unavailable():
    from mbie.trade_memory.review import create_trade_review

    user = _make_user()
    now = timezone.now()
    executed = now - datetime.timedelta(minutes=10)
    closed = now - datetime.timedelta(minutes=1)
    _make_state("NIFTY", executed + datetime.timedelta(seconds=5), 24000.0)
    mem = _make_memory(
        user,
        index="NIFTY",
        trade_type="CE",
        timestamp_executed=executed,
        timestamp_closed=closed,
    )
    review = create_trade_review(mem)
    assert any("MFE/MAE" in u for u in review["separation"]["unknown"])


@pytest.mark.django_db
def test_review_unknowns_include_temporal_not_persisted():
    from mbie.trade_memory.review import create_trade_review

    user = _make_user()
    mem = _make_memory(user)
    review = create_trade_review(mem)
    assert any("Temporal-order" in u for u in review["separation"]["unknown"])


# ─────────────────────────────────────────────────────────────────────────────
# 7. Learning + journal integration (never mutates strategy)
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.django_db
def test_learning_reflections_are_deterministic():
    from mbie.trade_memory.learning import generate_learning_reflections

    user = _make_user()
    mem = _make_memory(user, net_pnl=500.0)
    a = generate_learning_reflections(mem)
    b = generate_learning_reflections(mem)
    assert a["reflections"] == b["reflections"]


@pytest.mark.django_db
def test_learning_auto_applied_false():
    from mbie.trade_memory.learning import generate_learning_reflections

    user = _make_user()
    mem = _make_memory(user, net_pnl=500.0)
    result = generate_learning_reflections(mem)
    assert result["auto_applied"] is False
    assert "net_pnl" in result["evidence_sources"]


@pytest.mark.django_db
def test_learning_flags_unprofitable_trade():
    from mbie.trade_memory.learning import generate_learning_reflections

    user = _make_user()
    mem = _make_memory(user, net_pnl=-200.0)
    result = generate_learning_reflections(mem)
    joined = " ".join(result["reflections"])
    assert "at or below cost" in joined


@pytest.mark.django_db
def test_learning_never_prescriptive_about_rules():
    from mbie.trade_memory.learning import generate_learning_reflections

    user = _make_user()
    mem = _make_memory(user, net_pnl=500.0)
    result = generate_learning_reflections(mem)
    assert "can never modify" in result["note"]


@pytest.mark.django_db
def test_journal_context_returns_user_entries_readonly():
    from accounts.models import TradeJournalEntry
    from mbie.trade_memory.learning import get_journal_context

    user = _make_user()
    mem = _make_memory(user)
    TradeJournalEntry.objects.create(
        user=user, lessons="Learned something", mood="calm", tags=["good_sl"]
    )
    ctx = get_journal_context(user, mem)
    assert len(ctx["journal_entries"]) == 1
    assert ctx["journal_entries"][0]["lessons"] == "Learned something"


@pytest.mark.django_db
def test_record_learning_note_creates_journal_only():
    from accounts.models import TradeJournalEntry
    from autotrade.models import AutoTradeProfile
    from mbie.trade_memory.learning import record_learning_note

    user = _make_user()
    profile, _ = AutoTradeProfile.objects.get_or_create(user=user)
    before_pnl = profile.daily_pnl
    mem = _make_memory(user)
    result = record_learning_note(user, mem, lessons="Lesson", mood="calm", tags=["good_sl"])
    assert result["created"] is True
    entry = TradeJournalEntry.objects.get(id=result["entry_id"])
    assert entry.user_id == user.id
    assert "TRADE MEMORY" in entry.entry_reason
    profile.refresh_from_db()
    assert profile.daily_pnl == before_pnl


@pytest.mark.django_db
def test_record_learning_note_invalid_mood_raises():
    from mbie.trade_memory.learning import record_learning_note

    user = _make_user()
    mem = _make_memory(user)
    with pytest.raises(ValueError):
        record_learning_note(user, mem, lessons="x", mood="not_a_mood")


# ─────────────────────────────────────────────────────────────────────────────
# 8. AI trade review via gateway (fakes only) + clean fallback
# ─────────────────────────────────────────────────────────────────────────────


class _FakeGateway:
    def __init__(self, response):
        self._response = response
        self.requests = []

    def generate(self, request):
        self.requests.append(request)
        return self._response


def _fake_response(text="", success=True, provider="fake", model="t", rid="r1",
                   structured_output_valid=True, error_detail=""):
    from mbie.ai.contracts import AIResponse

    return AIResponse(
        text=text,
        provider=provider,
        model=model,
        request_id=rid,
        latency_ms=1.0,
        success=success,
        structured_output_valid=structured_output_valid,
        error_detail=error_detail,
    )


@pytest.mark.django_db
def test_ai_review_parses_gateway_json():
    from mbie.trade_memory.ai_review import create_ai_trade_review

    user = _make_user()
    mem = _make_memory(user)
    payload = json.dumps(
        {"analysis": {"tone": "neutral"}, "observations": ["net_pnl > 0"], "limitations": []}
    )
    gateway = _FakeGateway(_fake_response(text=payload))
    with patch("mbie.ai.get_gateway", return_value=gateway):
        review = create_ai_trade_review(mem)

    ai_block = review["separation"]["interpretation"]["ai_generated"]
    assert ai_block["success"] is True
    assert ai_block["interpretation"]["observations"] == ["net_pnl > 0"]
    assert gateway.requests[0].temperature == 0.2
    assert gateway.requests[0].structured_output.response_format == "json_object"


@pytest.mark.django_db
def test_ai_review_falls_back_on_failed_gateway():
    from mbie.trade_memory.ai_review import create_ai_trade_review

    user = _make_user()
    mem = _make_memory(user)
    gateway = _FakeGateway(_fake_response(success=False, error_detail="boom"))
    with patch("mbie.ai.get_gateway", return_value=gateway):
        review = create_ai_trade_review(mem)

    ai_block = review["separation"]["interpretation"]["ai_generated"]
    assert ai_block["fallback_used"] is True
    assert ai_block["interpretation"] is None


@pytest.mark.django_db
def test_ai_review_falls_back_on_malformed_json():
    from mbie.trade_memory.ai_review import create_ai_trade_review

    user = _make_user()
    mem = _make_memory(user)
    gateway = _FakeGateway(_fake_response(text="not json at all"))
    with patch("mbie.ai.get_gateway", return_value=gateway):
        review = create_ai_trade_review(mem)

    ai_block = review["separation"]["interpretation"]["ai_generated"]
    assert ai_block["fallback_used"] is True


@pytest.mark.django_db
def test_ai_review_never_alters_facts_or_evidence():
    from mbie.trade_memory.ai_review import create_ai_trade_review
    from mbie.trade_memory.review import create_trade_review

    user = _make_user()
    mem = _make_memory(user)
    base = create_trade_review(mem)
    gateway = _FakeGateway(_fake_response(text=json.dumps(
        {"analysis": {}, "observations": [], "limitations": ["poor data"]}
    )))
    with patch("mbie.ai.get_gateway", return_value=gateway):
        ai = create_ai_trade_review(mem)

    assert ai["separation"]["fact"] == base["separation"]["fact"]
    assert ai["separation"]["evidence"] == base["separation"]["evidence"]


@pytest.mark.django_db
def test_ai_review_payload_contains_only_facts_and_evidence():
    from mbie.trade_memory.ai_review import _prepare_ai_request
    from mbie.trade_memory.review import create_trade_review

    user = _make_user()
    mem = _make_memory(user)
    review = create_trade_review(mem)
    user_input, spec = _prepare_ai_request(review)
    payload = json.loads(user_input)
    assert "trade_facts" in payload and "trade_evidence" in payload
    assert "interpretation" not in payload


# ─────────────────────────────────────────────────────────────────────────────
# 9. FastAPI retrieval API — auth + tenant isolation
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.django_db
def test_api_token_lookup_returns_user():
    from accounts.models import APIToken
    from fastapi_app.routers.trade_intelligence import _get_api_user

    user = _make_user()
    token = APIToken.objects.create(user=user)
    assert _get_api_user(token.key) == user


@pytest.mark.django_db
def test_api_invalid_key_raises_401():
    from fastapi import HTTPException
    from fastapi_app.routers.trade_intelligence import _get_api_user

    with pytest.raises(HTTPException) as exc:
        _get_api_user("nope")
    assert exc.value.status_code == 401


@pytest.mark.django_db
def test_api_empty_key_raises_401():
    from fastapi import HTTPException
    from fastapi_app.routers.trade_intelligence import _get_api_user

    with pytest.raises(HTTPException) as exc:
        _get_api_user("")
    assert exc.value.status_code == 401


@pytest.mark.django_db
def test_api_inactive_token_raises_401():
    from accounts.models import APIToken
    from fastapi import HTTPException
    from fastapi_app.routers.trade_intelligence import _get_api_user

    user = _make_user()
    token = APIToken.objects.create(user=user, is_active=False)
    with pytest.raises(HTTPException) as exc:
        _get_api_user(token.key)
    assert exc.value.status_code == 401


@pytest.mark.django_db
def test_api_expired_token_raises_403():
    from accounts.models import APIToken
    from fastapi import HTTPException
    from fastapi_app.routers.trade_intelligence import _get_api_user

    user = _make_user()
    token = APIToken.objects.create(
        user=user,
        expires_at=timezone.now() - datetime.timedelta(days=1),
    )
    with pytest.raises(HTTPException) as exc:
        _get_api_user(token.key)
    assert exc.value.status_code == 403


@pytest.mark.django_db
def test_api_get_memory_returns_memory_dict():
    from fastapi_app.routers.trade_intelligence import get_memory

    user = _make_user()
    mem = _make_memory(user)
    resp = get_memory(mem.trade_id, user=user)
    assert resp["trade_id"] == mem.trade_id
    assert resp["source_system"] == "autotrade"
    assert "token" not in json.dumps(resp).lower()


@pytest.mark.django_db
def test_api_cross_user_memory_404():
    from fastapi import HTTPException
    from fastapi_app.routers.trade_intelligence import get_memory

    owner = _make_user("owner")
    other = _make_user("other")
    mem = _make_memory(owner)
    with pytest.raises(HTTPException) as exc:
        get_memory(mem.trade_id, user=other)
    assert exc.value.status_code == 404


@pytest.mark.django_db
def test_api_list_memories_is_tenant_scoped():
    from fastapi_app.routers.trade_intelligence import list_memories

    owner = _make_user("owner")
    other = _make_user("other")
    _make_memory(owner)
    _make_memory(
        owner,
        symbol="NIFTY26SEP24450CE",
        timestamp_requested=timezone.now() - datetime.timedelta(minutes=20),
        timestamp_executed=timezone.now() - datetime.timedelta(minutes=20),
        timestamp_closed=timezone.now() - datetime.timedelta(minutes=15),
    )
    _make_memory(other)
    resp = list_memories(user=owner, index="", limit=50)
    assert resp["count"] == 2
    assert all(m["source_system"] == "autotrade" for m in resp["memories"])
    assert len(resp["memories"]) == 2


@pytest.mark.django_db
def test_api_timeline_endpoint():
    from fastapi_app.routers.trade_intelligence import get_timeline

    user = _make_user()
    mem = _make_memory(user)
    resp = get_timeline(mem.trade_id, user=user)
    assert resp["trade_id"] == mem.trade_id
    assert resp["timeline"]["timeline_events"] >= 2
    assert "key_timestamps" in resp["timeline"]


@pytest.mark.django_db
def test_api_summary_endpoint_has_outcome_and_learning():
    from fastapi_app.routers.trade_intelligence import get_summary

    user = _make_user()
    mem = _make_memory(user)
    resp = get_summary(mem.trade_id, user=user)
    assert resp["outcome"]["outcome"]
    assert resp["learning"]["auto_applied"] is False


@pytest.mark.django_db
def test_api_review_endpoint_deterministic_without_ai():
    from fastapi_app.routers.trade_intelligence import get_review

    user = _make_user()
    mem = _make_memory(user)
    resp = get_review(mem.trade_id, with_ai=False, user=user)
    assert "fact" in resp["separation"]
    assert "ai_generated" not in resp["separation"]["interpretation"]


@pytest.mark.django_db
def test_api_review_with_ai_uses_gateway():
    from fastapi_app.routers.trade_intelligence import get_review

    user = _make_user()
    mem = _make_memory(user)
    gateway = _FakeGateway(_fake_response(
        text=json.dumps({"analysis": {}, "observations": ["o"], "limitations": []})
    ))
    with patch("mbie.ai.get_gateway", return_value=gateway):
        resp = get_review(mem.trade_id, with_ai=True, user=user)
    ai_block = resp["separation"]["interpretation"]["ai_generated"]
    assert ai_block["success"] is True


# ─────────────────────────────────────────────────────────────────────────────
# 10. Copytrade bridge (P&L is a percentage — reconstructed in rupees)
# ─────────────────────────────────────────────────────────────────────────────


def _make_copy_subscription(user, leader_user=None):
    from autotrade.models import AutoTradeProfile
    from copytrade.models import CopySubscription, TraderProfile

    leader_user = leader_user or _make_user("leader")
    trader = TraderProfile.objects.create(
        user=leader_user, display_name="Leader", is_public=True
    )
    AutoTradeProfile.objects.get_or_create(user=user)
    return CopySubscription.objects.create(
        leader=trader, follower=user
    )


@pytest.mark.django_db
def test_copytrade_capture_reconstructs_rupee_pnl():
    from copytrade.trade_memory_bridge import capture_copytrade
    from mbie.trade_memory.services import get_trade_memory_by_id

    user = _make_user()
    sub = _make_copy_subscription(user)
    trade = _make_copied_trade(sub, entry_price=100.0, exit_price=105.0, pnl=7.69)
    t_id, created = capture_copytrade(trade)
    assert created is True
    mem = get_trade_memory_by_id(t_id, user)
    assert float(mem.pnl_pct) == 7.69
    assert mem.gross_pnl == 5.0 * 65  # (exit-entry) * lots * lot_size
    assert mem.source_system == "copytrade"


@pytest.mark.django_db
def test_copytrade_capture_idempotent():
    from copytrade.trade_memory_bridge import capture_copytrade
    from mbie.trade_memory.models import TradeMemory

    user = _make_user()
    sub = _make_copy_subscription(user)
    trade = _make_copied_trade(sub)
    t1, c1 = capture_copytrade(trade)
    t2, c2 = capture_copytrade(trade)
    assert c1 is True and c2 is False and t1 == t2
    assert TradeMemory.objects.filter(trade_id=t1).count() == 1


@pytest.mark.django_db
def test_copytrade_live_entry_not_fabricated_no_exit_reason():
    from copytrade.trade_memory_bridge import capture_copytrade
    from mbie.trade_memory.services import get_trade_memory_by_id

    user = _make_user()
    sub = _make_copy_subscription(user)
    trade = _make_copied_trade(sub, paper_trade=False)
    t_id, _ = capture_copytrade(trade)
    mem = get_trade_memory_by_id(t_id, user)
    assert mem.entry_price_actual is None
    assert mem.exit_reason == ""
    assert mem.data_source == "UPSTOX"


@pytest.mark.django_db
def test_copytrade_paper_synthetic_flags():
    from copytrade.trade_memory_bridge import capture_copytrade
    from mbie.trade_memory.services import get_trade_memory_by_id

    user = _make_user()
    sub = _make_copy_subscription(user)
    trade = _make_copied_trade(sub, paper_trade=True)
    t_id, _ = capture_copytrade(trade)
    mem = get_trade_memory_by_id(t_id, user)
    assert mem.is_synthetic is True
    assert mem.data_quality == "SYNTHETIC"


@pytest.mark.django_db
def test_copytrade_bridge_never_raises_on_bad_data():
    from copytrade.trade_memory_bridge import capture_copytrade

    class BadTrade:
        paper_trade = True
        index = "NIFTY"
        lots = "not-a-number"
        entry_price = None
        exit_price = None
        status = "CLOSED"
        subscription = None

    t_id, created = capture_copytrade(BadTrade())
    assert (t_id, created) == (None, False)


# ─────────────────────────────────────────────────────────────────────────────
# 11. AutoTrade bridge fail-soft
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.django_db
def test_autotrade_bridge_never_raises_on_bad_data():
    from autotrade.trade_memory_bridge import capture_autotrade

    class BadTrade:
        id = 1
        user_id = 1
        user = None
        pk = 1
        paper_trade = True
        index = None
        strike = None
        option_type = None
        status = "CLOSED"

    t_id, created = capture_autotrade(BadTrade())
    assert (t_id, created) == (None, False)


@pytest.mark.django_db
def test_autotrade_live_net_pnl_defaults_to_gross_minus_brokerage():
    from autotrade.trade_memory_bridge import capture_autotrade
    from mbie.trade_memory.services import get_trade_memory_by_id

    user = _make_user()
    trade = _make_autotrade(
        user, paper_trade=False, fill_verified=True, fill_price_actual=100.25,
        pnl=500.0, net_pnl=None, brokerage=20.0,
    )
    t_id, _ = capture_autotrade(trade)
    mem = get_trade_memory_by_id(t_id, user)
    assert mem.gross_pnl == 500.0
    assert mem.net_pnl == 480.0


@pytest.mark.django_db
def test_autotrade_t1_facts_propagate_to_memory():
    from autotrade.trade_memory_bridge import capture_autotrade
    from mbie.trade_memory.services import get_trade_memory_by_id

    user = _make_user()
    t1_at = timezone.now()
    trade = _make_autotrade(
        user,
        paper_trade=False,
        fill_verified=True,
        fill_price_actual=100.25,
        t1_exit_state="FILLED",
        t1_exit_order_id="ORD_T1",
        t1_exit_fill_qty_actual=32,
        t1_exit_fill_price_actual=150.0,
        t1_exit_verified=True,
        t1_exit_submitted_at=t1_at,
        status="OPEN",
    )
    t_id, _ = capture_autotrade(trade)
    mem = get_trade_memory_by_id(t_id, user)
    assert mem.t1_exit_verified is True
    assert mem.t1_exit_fill_qty_actual == 32
    assert mem.timestamp_target1_triggered == t1_at


# ─────────────────────────────────────────────────────────────────────────────
# 12. Static isolation proofs (AST)
# ─────────────────────────────────────────────────────────────────────────────


def _imported_module_names(path):
    tree = ast.parse(path.read_text())
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                names.add(node.module.split(".")[0])
    return names


def test_trade_memory_modules_never_import_execution_or_broker():
    src = BASE / "mbie" / "trade_memory"
    for py in _iter_py(src):
        names = _imported_module_names(py)
        assert "autotrade" not in names, f"{py}: imports autotrade"
        assert "copytrade" not in names, f"{py}: imports copytrade"
        assert "broker" not in names, f"{py}: imports broker"
        assert "upstox" not in names, f"{py}: imports upstox"
        assert "signal_engine" not in names, f"{py}: imports signal_engine"


def test_ai_review_no_provider_imports():
    src = BASE / "mbie" / "trade_memory" / "ai_review.py"
    names = _imported_module_names(src)
    assert "providers" not in names
    assert "openai" not in names and "anthropic" not in names
    assert "langchain" not in names


def test_hooks_present_only_in_task_modules():
    autotrade_tasks = (BASE / "autotrade" / "tasks.py").read_text()
    copytrade_tasks = (BASE / "copytrade" / "tasks.py").read_text()
    assert "trade_memory_bridge" in autotrade_tasks
    assert "trade_memory_bridge" in copytrade_tasks


def test_no_trade_memory_reference_outside_execution_modules():
    # TradeMemory may be referenced only from bridges, task hooks, and the API
    # router — never from per-tick / quote-cache modules.
    import subprocess

    result = subprocess.run(
        [
            "rtk" if False else "rg",
            "-l", "trade_memory",
            "autotrade", "copytrade", "optionchain", "marketdata",
        ],
        cwd=BASE,
        capture_output=True,
        text=True,
    )
    hits = [l for l in result.stdout.splitlines() if l]
    allowed = {
        "autotrade/tasks.py",
        "autotrade/trade_memory_bridge.py",
        "copytrade/tasks.py",
        "copytrade/trade_memory_bridge.py",
    }
    unexpected = [h for h in hits if h not in allowed]
    assert unexpected == [], f"trade_memory referenced outside allowed modules: {unexpected}"


def test_bridges_import_only_models_and_services():
    for relative in ("autotrade/trade_memory_bridge.py", "copytrade/trade_memory_bridge.py"):
        py = BASE / relative
        names = _imported_module_names(py)
        assert "mbie" in names
        engine_imports = names & {"autotrade", "copytrade", "broker", "upstox"}
        assert engine_imports == set(), f"{relative} leaks engine imports: {engine_imports}"


@pytest.mark.django_db
def test_close_trade_invokes_capture_autotrade_hook():
    """Regression: closing a trade must attempt trade-memory capture (fail-soft)."""
    import autotrade.tasks as tasks

    user = _make_user()
    trade = _make_autotrade(user, status="OPEN", paper_trade=True)
    called = []

    from autotrade import trade_memory_bridge as bridge

    orig = bridge.capture_autotrade

    def fake(t):
        called.append(t)
        return orig(t)

    with patch("autotrade.trade_memory_bridge.capture_autotrade", side_effect=fake):
        tasks._close_trade(trade, 105.0, "TARGET")

    assert len(called) == 1
    assert called[0].id == trade.id


@pytest.mark.django_db
def test_close_trade_capture_failure_never_breaks_close():
    """The capture hook is fail-soft: a memory failure must not raise."""
    import autotrade.tasks as tasks
    from mbie.trade_memory.models import TradeMemory

    user = _make_user()
    trade = _make_autotrade(user, status="OPEN", paper_trade=True)
    with patch(
        "autotrade.trade_memory_bridge.capture_autotrade",
        side_effect=RuntimeError("memory boom"),
    ):
        tasks._close_trade(trade, 105.0, "TARGET")

    trade.refresh_from_db()
    assert trade.status == "CLOSED"
    assert TradeMemory.objects.count() == 0


# ─────────────────────────────────────────────────────────────────────────────
# 13. Phase-8 fields & API safety
# ─────────────────────────────────────────────────────────────────────────────


@pytest.mark.django_db
def test_memory_has_all_phase8_fields():
    from mbie.trade_memory.models import TradeMemory

    user = _make_user()
    mem = _make_memory(user)
    for field in (
        "source_system", "source_trade_pk", "t1_exit_state", "t1_exit_order_id",
        "t1_exit_fill_qty_actual", "t1_exit_fill_price_actual", "t1_exit_verified",
        "t1_exit_is_partial", "exit_execution_state", "exit_fill_verified",
        "exit_price_actual", "exit_reason", "residual_reconciled",
        "residual_open_qty", "last_reconciled_at",
    ):
        assert hasattr(TradeMemory, field)


@pytest.mark.django_db
def test_services_list_is_tenant_scoped():
    from mbie.trade_memory.services import get_trade_memories_for_user

    owner = _make_user("owner")
    other = _make_user("other")
    _make_memory(owner)
    _make_memory(
        owner,
        symbol="NIFTY26SEP24450CE",
        timestamp_requested=timezone.now() - datetime.timedelta(minutes=30),
        timestamp_executed=timezone.now() - datetime.timedelta(minutes=30),
        timestamp_closed=timezone.now() - datetime.timedelta(minutes=25),
    )
    _make_memory(other)
    assert len(get_trade_memories_for_user(owner)) == 2
    assert len(get_trade_memories_for_user(other)) == 1


@pytest.mark.django_db
def test_get_by_id_cross_user_returns_none():
    from mbie.trade_memory.services import get_trade_memory_by_id

    owner = _make_user("owner")
    other = _make_user("other")
    mem = _make_memory(owner)
    assert get_trade_memory_by_id(mem.trade_id, other) is None
    assert get_trade_memory_by_id(mem.trade_id, owner) is not None


@pytest.mark.django_db
def test_get_by_id_unconditional_internal_consumer():
    from mbie.trade_memory.services import get_trade_memory_by_id

    owner = _make_user("owner")
    mem = _make_memory(owner)
    assert get_trade_memory_by_id(mem.trade_id, None) is not None


@pytest.mark.django_db
def test_cleanup_retention_policy():
    from mbie.trade_memory.models import TradeMemory
    from mbie.trade_memory.services import cleanup_old_trade_memories

    user = _make_user()
    old = timezone.now() - datetime.timedelta(days=400)
    mem = _make_memory(user, timestamp_executed=old, timestamp_requested=old)
    newer = _make_memory(user, timestamp_executed=timezone.now())
    deleted = cleanup_old_trade_memories(user, days_to_keep=365)
    assert deleted == 1
    assert TradeMemory.objects.filter(pk=newer.pk).exists()