"""
mbie.trade_memory.timeline — Building trade timelines from execution facts.

Implements functions to:
- Construct detailed timelines of trade execution from deterministic facts
- Identify key events in trade lifecycle (order placement, execution, triggers,
  T1 partial exit, residual reconciliation, closure)
- Present trade execution in chronological order for analysis and review

Phase 8 guarantees:
- Every timeline event carries a ``kind`` (always FACT for timeline events —
  they are built exclusively from broker-confirmed / recorded execution facts)
  and a ``source`` identifying which system recorded the fact. Timeline events
  are never AI interpretation and never fabrication.
- The timeline is derived deterministically; the same TradeMemory always
  yields the same timeline.
"""
from __future__ import annotations

from datetime import datetime
from typing import List, Dict, Any, Optional

from mbie.trade_memory.models import TradeMemory


def _event(
    event_type: str,
    timestamp: datetime,
    description: str,
    data: Dict[str, Any],
    *,
    source: str,
    execution_state: Optional[str] = None,
) -> Dict[str, Any]:
    """Build a FACT-kind timeline event with provenance."""
    event = {
        "event_type": event_type,
        "kind": "FACT",
        "timestamp": timestamp,
        "description": description,
        "source": source,
        "data": data,
    }
    if execution_state:
        event["execution_state"] = execution_state
    return event


def build_trade_timeline(trade_memory: TradeMemory) -> Dict[str, Any]:
    """
    Construct detailed timeline of trade execution from deterministic facts.

    Args:
        trade_memory: TradeMemory instance

    Returns:
        Dictionary containing trade timeline with timestamps and events
    """
    source = trade_memory.provenance or "mbie.trade_memory"

    timeline = {
        "trade_id": trade_memory.trade_id,
        "index": trade_memory.index,
        "symbol": trade_memory.symbol,
        "trade_type": trade_memory.trade_type,
        "action": trade_memory.action,
        "quantity": trade_memory.quantity,
        "lot_size": trade_memory.lot_size,
        "events": []
    }

    # Order requested
    timeline["events"].append(_event(
        "ORDER_REQUESTED",
        trade_memory.timestamp_requested,
        f"Requested {trade_memory.action} {trade_memory.quantity} lots of {trade_memory.symbol} at ₹{trade_memory.entry_price_requested}",
        {
            "price_requested": float(trade_memory.entry_price_requested),
            "quantity_requested": trade_memory.entry_qty_requested,
            "order_type": trade_memory.order_type,
        },
        source=source,
        execution_state="REQUESTED",
    ))

    # Order executed
    if trade_memory.timestamp_executed:
        actual_state = (
            "PARTIALLY_FILLED" if trade_memory.is_partial_fill else "FILLED"
        )
        timeline["events"].append(_event(
            "ORDER_EXECUTED",
            trade_memory.timestamp_executed,
            f"Filled {trade_memory.entry_qty_actual} lots at ₹{trade_memory.entry_price_actual}",
            {
                "price_actual": float(trade_memory.entry_price_actual) if trade_memory.entry_price_actual else None,
                "quantity_actual": trade_memory.entry_qty_actual,
                "is_partial_fill": trade_memory.is_partial_fill,
                "broker_order_id": trade_memory.broker_order_id,
                "broker_execution_id": trade_memory.broker_execution_id,
            },
            source=source,
            execution_state=actual_state,
        ))

    # T1 partial exit (broker-confirmed facts only when verified / filled)
    if trade_memory.t1_exit_state or trade_memory.t1_exit_fill_qty_actual:
        timeline["events"].append(_event(
            "T1_EXIT",
            trade_memory.timestamp_target1_triggered or trade_memory.timestamp_closed,
            (
                f"T1 partial exit filled {trade_memory.t1_exit_fill_qty_actual} "
                f"units at ₹{trade_memory.t1_exit_fill_price_actual}"
                if trade_memory.t1_exit_fill_qty_actual
                else f"T1 exit order state: {trade_memory.t1_exit_state or 'RECORDED'}"
            ),
            {
                "state": trade_memory.t1_exit_state,
                "verified": trade_memory.t1_exit_verified,
                "fill_qty_actual": trade_memory.t1_exit_fill_qty_actual,
                "fill_price_actual": float(trade_memory.t1_exit_fill_price_actual) if trade_memory.t1_exit_fill_price_actual else None,
                "is_partial": trade_memory.t1_exit_is_partial,
                "broker_order_id": trade_memory.t1_exit_order_id,
            },
            source=source,
            execution_state=trade_memory.t1_exit_state or None,
        ))

    # SL triggered
    if trade_memory.timestamp_sl_triggered:
        timeline["events"].append(_event(
            "SL_TRIGGERED",
            trade_memory.timestamp_sl_triggered,
            f"Stop loss triggered at ₹{trade_memory.sl_price_actual}",
            {
                "price": float(trade_memory.sl_price_actual) if trade_memory.sl_price_actual else None,
                "broker_order_id": getattr(trade_memory, 'sl_order_id', None),
            },
            source=source,
        ))

    # Targets triggered
    if trade_memory.timestamp_target1_triggered:
        timeline["events"].append(_event(
            "TARGET1_TRIGGERED",
            trade_memory.timestamp_target1_triggered,
            f"Target 1 achieved at ₹{trade_memory.target1_price_actual}",
            {
                "price": float(trade_memory.target1_price_actual) if trade_memory.target1_price_actual else None
            },
            source=source,
        ))

    if trade_memory.timestamp_target2_triggered:
        timeline["events"].append(_event(
            "TARGET2_TRIGGERED",
            trade_memory.timestamp_target2_triggered,
            f"Target 2 achieved at ₹{trade_memory.target2_price_actual}",
            {
                "price": float(trade_memory.target2_price_actual) if trade_memory.target2_price_actual else None
            },
            source=source,
        ))

    # Final close
    if trade_memory.timestamp_closed and trade_memory.exit_value:
        pnl = float(trade_memory.net_pnl)
        pnl_pct = float(trade_memory.pnl_pct)
        timeline["events"].append(_event(
            "TRADE_CLOSED",
            trade_memory.timestamp_closed,
            f"Trade closed with P&L of ₹{pnl:,.2f} ({pnl_pct:+.2f}%)",
            {
                "exit_value": float(trade_memory.exit_value) if trade_memory.exit_value else None,
                "gross_pnl": float(trade_memory.gross_pnl),
                "net_pnl": pnl,
                "pnl_pct": pnl_pct,
                "exit_reason": trade_memory.exit_reason or _determine_exit_reason(trade_memory),
                "exit_price_actual": float(trade_memory.exit_price_actual) if trade_memory.exit_price_actual else None,
                "exit_fill_verified": trade_memory.exit_fill_verified,
            },
            source=source,
            execution_state=trade_memory.exit_execution_state or None,
        ))

    # Residual position reconciliation
    if trade_memory.residual_reconciled:
        timeline["events"].append(_event(
            "RESIDUAL_RECONCILED",
            trade_memory.last_reconciled_at or trade_memory.timestamp_closed,
            f"Residual position reconciled — open qty {trade_memory.residual_open_qty}",
            {
                "residual_open_qty": trade_memory.residual_open_qty,
                "reconciled_at": trade_memory.last_reconciled_at.isoformat() if trade_memory.last_reconciled_at else None,
            },
            source=source,
        ))

    # Sort events by timestamp (stable: preserves document order for ties)
    timeline["events"].sort(key=lambda x: x["timestamp"])

    return timeline


def _determine_exit_reason(trade_memory: TradeMemory) -> str:
    """
    Deterministically determine exit reason from execution facts.

    Args:
        trade_memory: TradeMemory instance

    Returns:
        String representing the exit reason
    """
    # Prefer the recorded (authoritative) exit reason from the origin system.
    if trade_memory.exit_reason:
        return trade_memory.exit_reason
    # Check in order of priority: TARGET2, TARGET1, SL, MANUAL/EXPIRY
    if trade_memory.timestamp_target2_triggered and not trade_memory.timestamp_target1_triggered:
        return "TARGET2"
    elif trade_memory.timestamp_target1_triggered:
        return "TARGET1"
    elif trade_memory.timestamp_sl_triggered:
        return "STOP_LOSS"
    else:
        return "MANUAL_OR_EXPIRY"


def build_trade_timeline_summary(trade_memory: TradeMemory) -> Dict[str, Any]:
    """
    Build a summary view of the trade timeline for quick overview.

    Args:
        trade_memory: TradeMemory instance

    Returns:
        Dictionary with key timeline points and duration metrics
    """
    timeline = build_trade_timeline(trade_memory)

    # Calculate duration metrics
    duration_seconds = None
    if trade_memory.timestamp_executed and trade_memory.timestamp_closed:
        duration = trade_memory.timestamp_closed - trade_memory.timestamp_executed
        duration_seconds = duration.total_seconds()

    # Find key event timestamps
    order_requested_time = trade_memory.timestamp_requested
    order_executed_time = trade_memory.timestamp_executed
    trade_closed_time = trade_memory.timestamp_closed

    sl_triggered_time = trade_memory.timestamp_sl_triggered
    target1_triggered_time = trade_memory.timestamp_target1_triggered
    target2_triggered_time = trade_memory.timestamp_target2_triggered

    return {
        "trade_id": trade_memory.trade_id,
        "symbol": f"{trade_memory.index}{trade_memory.symbol}",
        "action": f"{trade_memory.action} {trade_memory.trade_type}",
        "quantity": trade_memory.quantity,
        "lot_size": trade_memory.lot_size,
        "timeline_events": len(timeline["events"]),
        "key_timestamps": {
            "order_requested": order_requested_time.isoformat() if order_requested_time else None,
            "order_executed": order_executed_time.isoformat() if order_executed_time else None,
            "trade_closed": trade_closed_time.isoformat() if trade_closed_time else None,
            "sl_triggered": sl_triggered_time.isoformat() if sl_triggered_time else None,
            "target1_triggered": target1_triggered_time.isoformat() if target1_triggered_time else None,
            "target2_triggered": target2_triggered_time.isoformat() if target2_triggered_time else None,
        },
        "duration_seconds": duration_seconds,
        "execution_price": {
            "requested": float(trade_memory.entry_price_requested),
            "actual": float(trade_memory.entry_price_actual) if trade_memory.entry_price_actual else None,
            "sl_requested": float(trade_memory.sl_price_requested) if trade_memory.sl_price_requested else None,
            "sl_actual": float(trade_memory.sl_price_actual) if trade_memory.sl_price_actual else None,
            "target1_requested": float(trade_memory.target1_price_requested) if trade_memory.target1_price_requested else None,
            "target1_actual": float(trade_memory.target1_price_actual) if trade_memory.target1_price_actual else None,
            "target2_requested": float(trade_memory.target2_price_requested) if trade_memory.target2_price_requested else None,
            "target2_actual": float(trade_memory.target2_price_actual) if trade_memory.target2_price_actual else None,
        },
        "financials": {
            "entry_cost": float(trade_memory.entry_cost),
            "exit_value": float(trade_memory.exit_value) if trade_memory.exit_value else None,
            "gross_pnl": float(trade_memory.gross_pnl),
            "net_pnl": float(trade_memory.net_pnl),
            "pnl_pct": float(trade_memory.pnl_pct),
        },
        "phase8": {
            "source_system": trade_memory.source_system,
            "source_trade_pk": trade_memory.source_trade_pk,
            "t1_exit_state": trade_memory.t1_exit_state,
            "t1_exit_verified": trade_memory.t1_exit_verified,
            "t1_exit_fill_qty_actual": trade_memory.t1_exit_fill_qty_actual,
            "exit_execution_state": trade_memory.exit_execution_state,
            "exit_fill_verified": trade_memory.exit_fill_verified,
            "residual_reconciled": trade_memory.residual_reconciled,
            "residual_open_qty": trade_memory.residual_open_qty,
        },
    }