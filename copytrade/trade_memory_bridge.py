"""
copytrade/trade_memory_bridge — Phase 8 writer bridge (CopiedTrade → TradeMemory).

Mirrors autotrade/trade_memory_bridge.py for the copy-trading engine's
CopiedTrade rows. Fail-soft (never raises) and idempotent via the stable
source-linked trade ID ``TradeMemory.generate_source_trade_id(user_id,
"copytrade", trade.pk)``.

Facts mapping (documented decisions):
  - CopiedTrade stores no broker instrument symbol → ``symbol`` is derived as
    f"{index}{strike}{direction}" and is never claimed to be the broker symbol.
  - CopiedTrade stores a single ``pnl`` float with no net-of-charges split.
    For LIVE trades we do NOT subtract an invented brokerage — the engine's
    copied-trade P&L semantics are ambiguous, so net_pnl = gross_pnl = trade.pnl
    is recorded as-is (no fabricated cost assumption).
  - Lot size: resolved from ``marketdata.IndexConfig.get_index_config`` at
    capture time (the single source of truth), hardcoded fallback for safety.
  - Final exit facts: broker-confirmed when ``exit_fill_verified``; otherwise
    None → downstream review reports UNKNOWN rather than fabricating.
  - CopiedTrade has no exit_reason field → exit_reason stays "" (UNKNOWN).
"""
from __future__ import annotations

import logging
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger("copytrade.trade_memory_bridge")

_LOT_FALLBACK = {"NIFTY": 65, "SENSEX": 10, "BANKNIFTY": 15}


def _lot_size(index: str) -> int:
    try:
        from marketdata.models import get_index_config
        cfg = get_index_config(index)
        lot = int(cfg["lot_size"])
        if lot > 0:
            return lot
    except Exception:
        pass
    return int(_LOT_FALLBACK.get(index.upper(), 65))


def _decimal(value) -> Optional[Any]:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _execution_data(trade) -> Dict[str, Any]:
    """Build the full execution_data dict from a CopiedTrade row."""
    live = not trade.paper_trade
    lot_size = _lot_size(trade.index)
    quantity = max(int(trade.lots or 1), 1) * lot_size

    entry_price = _decimal(trade.entry_price) or 0.0
    entry_cost = round(entry_price * quantity, 2)

    # CopiedTrade.pnl stores a PERCENTAGE (see resolve_copied_trades:
    # "ct.pnl = pnl_pct"), not rupee P&L. Rupee P&L is reconstructed here from
    # the recorded prices × quantity; pnl_pct is the recorded percentage.
    exit_px = _decimal(trade.exit_price)
    gross_pnl = 0.0
    if exit_px is not None and entry_cost:
        gross_pnl = round((exit_px - entry_price) * quantity, 2)
    pnl_pct = _decimal(trade.pnl) or 0.0

    exit_price_actual = None
    exit_fill_verified = False
    if trade.exit_fill_verified and trade.exit_fill_price_actual is not None:
        exit_price_actual = _decimal(trade.exit_fill_price_actual)
        exit_fill_verified = True
    elif trade.paper_trade and trade.exit_price is not None:
        exit_price_actual = _decimal(trade.exit_price)

    return {
        "index": trade.index,
        "symbol": f"{trade.index}{trade.strike}{trade.direction}",
        "trade_type": trade.direction,
        "action": "BUY",
        "quantity": quantity,
        "lot_size": lot_size,
        "entry_price_requested": entry_price,
        "entry_qty_requested": quantity,
        "timestamp_requested": trade.created_at,
        "timestamp_executed": trade.created_at or trade.created_at,
        "order_type": "LIMIT",
        "product_type": "MIS",
        "validity": "DAY",
        "exchange": "NFO",
        "exchange_timestamp": trade.created_at or trade.created_at,
        "broker_order_id": trade.order_id or "",
        "instrument_token": "",
        "entry_price_actual": entry_price if trade.paper_trade else None,
        "entry_qty_actual": quantity,
        "is_partial_fill": False,
        "sl_price_requested": _decimal(trade.sl_price),
        "sl_price_actual": None,
        "target1_price_requested": _decimal(trade.target_price),
        "target1_price_actual": None,
        "target2_price_requested": None,
        "timestamp_sl_triggered": None,
        "timestamp_target1_triggered": None,
        "timestamp_target2_triggered": None,
        "timestamp_closed": trade.closed_at,
        "entry_cost": entry_cost,
        "exit_value": exit_px,
        "gross_pnl": gross_pnl,
        "net_pnl": gross_pnl,
        "pnl_pct": pnl_pct,
        "signal_id": str(trade.original_signal_id) if trade.original_signal_id else None,
        "trap_episode_ids": [],
        # Phase 8 fields
        "source_system": "copytrade",
        "source_trade_pk": trade.pk,
        "t1_exit_state": "",
        "t1_exit_order_id": "",
        "t1_exit_fill_qty_actual": None,
        "t1_exit_fill_price_actual": None,
        "t1_exit_verified": False,
        "t1_exit_is_partial": False,
        "exit_execution_state": trade.exit_execution_state or "",
        "exit_fill_verified": exit_fill_verified,
        "exit_price_actual": exit_price_actual,
        "exit_reason": "",  # CopiedTrade has no exit_reason — left UNKNOWN.
        "residual_reconciled": trade.status == "CLOSED",
        "residual_open_qty": None,
        "last_reconciled_at": None,
        # Data quality / provenance
        "data_source": "SIMULATED" if not live else "UPSTOX",
        "is_synthetic": not live,
        "data_quality": "SYNTHETIC" if not live else "FRESH",
        "provenance": "copytrade.trade_memory_bridge",
    }


def _confirmed_facts(trade) -> Dict[str, Any]:
    """Broker-confirmed delta facts for idempotent post-create updates."""
    exit_price_actual = None
    if trade.exit_fill_verified and trade.exit_fill_price_actual is not None:
        exit_price_actual = _decimal(trade.exit_fill_price_actual)
    elif trade.paper_trade and trade.exit_price is not None:
        exit_price_actual = _decimal(trade.exit_price)

    # Reconstruct rupee P&L from recorded prices × qty (pnl field is a %).
    gross_pnl = None
    lot_size = _lot_size(trade.index)
    entry = _decimal(trade.entry_price) or 0.0
    if exit_price_actual is not None and entry:
        qty = max(int(trade.lots or 1), 1) * lot_size
        gross_pnl = round((exit_price_actual - entry) * qty, 2)

    return {
        "exit_execution_state": trade.exit_execution_state or "",
        "exit_fill_verified": bool(trade.exit_fill_verified),
        "exit_price_actual": exit_price_actual,
        "timestamp_closed": trade.closed_at,
        "residual_reconciled": trade.status == "CLOSED",
        "exit_value": _decimal(trade.exit_price),
        "gross_pnl": gross_pnl,
        "net_pnl": gross_pnl,
    }


def capture_copytrade(trade) -> Tuple[Optional[str], bool]:
    """
    Capture a CopiedTrade into TradeMemory. Never raises; fail-soft.

    Args:
        trade: CopiedTrade instance.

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
            trade.subscription.follower_id, "copytrade", trade.pk
        )
        data = _execution_data(trade)
        _, created = create_trade_memory_from_execution(
            data, trade.subscription.follower, skip_if_exists=True,
            trade_id_override=trade_id,
        )
        apply_broker_confirmed_facts(
            trade_id, trade.subscription.follower, _confirmed_facts(trade)
        )
        return trade_id, created
    except Exception as exc:  # noqa: BLE001 - fail-soft contract
        logger.debug(
            "TradeMemory capture skipped for CopiedTrade %s: %s",
            getattr(trade, "id", "?"), exc,
        )
        return None, False