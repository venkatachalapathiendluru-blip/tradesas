"""
autotrade/trade_memory_bridge — Phase 8 writer bridge (AutoTrade → TradeMemory).

This bridge sits on the *execution* side of the boundary: it converts the
authoritative AutoTrade broker-confirmed facts into a deterministic
``mbie.trade_memory`` record. It never raises — a trade-memory capture failure
must never break a trade close (same fail-soft contract as auto_journal).

Facts mapping (documented decisions):
  - gross_pnl   = AutoTrade.pnl (the engine's recorded gross P&L)
  - net_pnl     = AutoTrade.net_pnl_value() — the persisted net_pnl when
                  recorded, else gross − brokerage for LIVE and gross for
                  PAPER (paper is never charged)
  - symbol      = f"{index}{strike}{option_type}" — a *derived* identifier
                  (AutoTrade stores no broker-instrument symbol); never claimed
                  to be the broker's own symbol
  - paper       = data_source="SIMULATED", is_synthetic=True, data_quality="SYNTHETIC"
  - live        = data_source="UPSTOX",     is_synthetic=False, data_quality="FRESH"
  - final exit  = broker-confirmed only when exit_fill_verified / live; else None
                  → the downstream review reports it as UNKNOWN, never fabricated

Idempotency: trade_id = TradeMemory.generate_source_trade_id(user_id,
"autotrade", trade.pk) — stable per AutoTrade row, so worker retries can never
duplicate trade memory.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Optional, Tuple

from trading_assistant.signal_ref import canonical_signal_id

logger = logging.getLogger("autotrade.trade_memory_bridge")


def _decimal(value) -> Optional[Any]:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


# Implementation lives in trading_assistant.signal_ref: this module may not
# import engine modules, and autotrade.signal_tracking needs the same rule.
# Alias kept for existing importers.
_canonical_signal_id = canonical_signal_id


def _execution_data(trade) -> Dict[str, Any]:
    """Build the full execution_data dict from an AutoTrade row."""
    live = not trade.paper_trade
    entry_price_actual = None
    if trade.fill_verified and trade.fill_price_actual is not None:
        entry_price_actual = _decimal(trade.fill_price_actual)
    elif trade.paper_trade:
        entry_price_actual = _decimal(trade.entry_price) or 0.0

    entry_qty_actual = int(trade.fill_qty_actual or trade.quantity or 0)

    entry_cost = 0.0
    if entry_price_actual and entry_qty_actual:
        entry_cost = round(entry_price_actual * entry_qty_actual, 2)

    gross_pnl = _decimal(trade.pnl) or 0.0
    # net_pnl_value() is the single definition: persisted net_pnl when present,
    # else gross − brokerage for live and gross for paper (paper is never
    # charged). Reading the raw column here reported NULL for all history.
    net_pnl = trade.net_pnl_value()

    pnl_pct = 0.0
    if entry_cost:
        pnl_pct = round((gross_pnl / entry_cost) * 100.0, 4)

    exit_price_actual = None
    # AutoTrade records NO final-exit broker-confirmation field. trade.exit_price
    # is the engine's recorded close quote (from `_ltp_for_trade`), which is a
    # genuine deterministic record — but never a broker fill confirmation. So:
    #   - paper: exit_price_actual = recorded exit (simulated/synthetic)
    #   - live : recorded quote is surfaced on the memory, but exit_fill_verified
    #            stays False → the review reports it as UNKNOWN (honest gap).
    if trade.exit_price is not None:
        exit_price_actual = _decimal(trade.exit_price)

    residual_open_qty = None
    if trade.status == "CLOSED":
        # A CLOSED AutoTrade is fully flat (EOD square-off / manual / SL).
        # Pinned explicitly rather than inferred, so a CLOSED row can never be
        # mis-sized by a full broker-confirmed T1 fill.
        residual_open_qty = 0
    elif trade.status == "OPEN":
        residual_open_qty = int(trade.remaining_open_qty())

    return {
        "index": trade.index,
        "symbol": f"{trade.index}{trade.strike}{trade.option_type}",
        "trade_type": trade.option_type,
        "action": "BUY",
        "quantity": int(trade.quantity or 0),
        "lot_size": int(trade.lot_size or 65),
        "entry_price_requested": _decimal(trade.entry_price) or 0.0,
        "entry_qty_requested": int(trade.quantity or 0),
        "timestamp_requested": trade.created_at,
        "timestamp_executed": trade.created_at or trade.created_at,
        "order_type": "MARKET",
        "product_type": trade.product_type or "MIS",
        "validity": "DAY",
        "exchange": "NFO",
        "exchange_timestamp": trade.created_at or trade.created_at,
        "broker_order_id": trade.buy_order_id or "",
        "instrument_token": trade.instrument_token or "",
        "entry_price_actual": entry_price_actual,
        "entry_qty_actual": entry_qty_actual,
        "is_partial_fill": bool(trade.is_partial_fill),
        "sl_price_requested": _decimal(trade.sl_price),
        "sl_price_actual": _decimal(trade.sl_price),
        "target1_price_requested": _decimal(trade.t1_price),
        "target1_price_actual": _decimal(trade.t1_price),
        "target2_price_requested": _decimal(trade.target_price),
        "timestamp_sl_triggered": None,
        "timestamp_target1_triggered": trade.t1_exit_submitted_at,
        "timestamp_target2_triggered": None,
        "timestamp_closed": trade.closed_at,
        "entry_cost": entry_cost,
        "exit_value": _decimal(trade.exit_price),
        "gross_pnl": gross_pnl,
        "net_pnl": net_pnl,
        "pnl_pct": pnl_pct,
        "signal_id": _canonical_signal_id(trade),
        "trap_episode_ids": [],
        # Phase 8 fields
        "source_system": "autotrade",
        "source_trade_pk": trade.pk,
        "t1_exit_state": trade.t1_exit_state or "",
        "t1_exit_order_id": trade.t1_exit_order_id or "",
        "t1_exit_fill_qty_actual": trade.t1_exit_fill_qty_actual,
        "t1_exit_fill_price_actual": _decimal(trade.t1_exit_fill_price_actual),
        "t1_exit_verified": bool(trade.t1_exit_verified),
        "t1_exit_is_partial": bool(trade.t1_exit_is_partial),
        "exit_execution_state": getattr(trade, "exit_execution_state", "") or "",
        "exit_fill_verified": False,  # no final-exit broker-confirm field on AutoTrade (honest gap)
        "exit_price_actual": exit_price_actual,
        "exit_reason": (trade.exit_reason or "").upper(),
        "residual_reconciled": trade.status == "CLOSED",
        "residual_open_qty": residual_open_qty,
        "last_reconciled_at": trade.last_reconciled_at,
        # Data quality / provenance
        "data_source": "SIMULATED" if not live else "UPSTOX",
        "is_synthetic": not live,
        "data_quality": "SYNTHETIC" if not live else "FRESH",
        "provenance": "autotrade.trade_memory_bridge",
    }


def _confirmed_facts(trade) -> Dict[str, Any]:
    """Broker-confirmed delta facts for idempotent post-create updates."""
    exit_price_actual = None
    if trade.exit_price is not None:
        exit_price_actual = _decimal(trade.exit_price)

    return {
        "t1_exit_state": trade.t1_exit_state or "",
        "t1_exit_order_id": trade.t1_exit_order_id or "",
        "t1_exit_fill_qty_actual": trade.t1_exit_fill_qty_actual,
        "t1_exit_fill_price_actual": _decimal(trade.t1_exit_fill_price_actual),
        "t1_exit_verified": bool(trade.t1_exit_verified),
        "t1_exit_is_partial": bool(trade.t1_exit_is_partial),
        "exit_execution_state": getattr(trade, "exit_execution_state", "") or "",
        "exit_fill_verified": False,  # no final-exit broker-confirm field on AutoTrade (honest gap)
        "exit_price_actual": exit_price_actual,
        "exit_reason": (trade.exit_reason or "").upper(),
        "timestamp_closed": trade.closed_at,
        "residual_reconciled": trade.status == "CLOSED",
        "residual_open_qty": 0 if trade.status == "CLOSED" else None,
        "exit_value": _decimal(trade.exit_price),
        "gross_pnl": _decimal(trade.pnl),
        "net_pnl": trade.net_pnl_value(),
        "pnl_pct": None,  # pnl_pct is not a broker fact; left untouched.
    }


def capture_autotrade(trade) -> Tuple[Optional[str], bool]:
    """
    Capture an AutoTrade into TradeMemory. Never raises; fail-soft.

    Args:
        trade: AutoTrade instance (CLOSED or mid-flight with T1 facts).

    Returns:
        (trade_id, created) — (None, False) if capture was skipped/failed.
    """
    try:
        from mbie.trade_memory.models import TradeMemory
        from mbie.trade_memory.services import (
            apply_broker_confirmed_facts,
            create_trade_memory_from_execution,
        )

        trade_id = TradeMemory.generate_source_trade_id(
            trade.user_id, "autotrade", trade.pk
        )
        data = _execution_data(trade)
        _, created = create_trade_memory_from_execution(
            data, trade.user, skip_if_exists=True, trade_id_override=trade_id
        )
        apply_broker_confirmed_facts(trade_id, trade.user, _confirmed_facts(trade))
        return trade_id, created
    except Exception as exc:  # noqa: BLE001 - fail-soft contract
        logger.debug(
            "TradeMemory capture skipped for AutoTrade %s: %s",
            getattr(trade, "id", "?"), exc,
        )
        return None, False