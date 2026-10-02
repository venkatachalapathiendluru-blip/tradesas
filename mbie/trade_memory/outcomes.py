"""
mbie.trade_memory.outcomes — Deterministic trade outcome classification (Phase 8).

Reuses the existing project outcome semantics as the single source of truth:

    WIN               — direction came true AND net P&L > 0
    DIRECTION_WIN_LOSS— direction came true but net P&L <= 0 after
                        transaction-cost assumptions
    LOSS              — direction did not come true and the trade lost money
    UNKNOWN           — direction or net P&L cannot be determined from
                        recorded facts (never fabricated)

The nuance vs. the signal engine's WIN_T1/WIN_T2/LOSS/EXPIRED taxonomy: that
taxonomy describes signal-premium outcomes; this classifier describes the
outcome of an executed trade and intentionally distinguishes
DIRECTION_WIN_LOSS (the market moved your way but you still lost money).

Pure function of recorded facts — no AI, no market calls, no broker calls.
"""
from __future__ import annotations

import logging
from datetime import datetime
from decimal import Decimal
from typing import Dict, Any, Optional, Tuple

from mbie.trade_memory.models import TradeMemory

logger = logging.getLogger("mbie.trade_memory.outcomes")

#: Canonical option-leg type → underlying direction.  ``CE``/``PE`` are the only
#: leg types with defined direction semantics.  Matching is exact and
#: case-sensitive: an unrecognised, empty or padded code is NOT normalised into a
#: side, because guessing a side would manufacture a direction the record does
#: not contain.
_OPTION_TYPE_DIRECTION: Dict[str, str] = {"CE": "UP", "PE": "DOWN"}


def option_type_direction(trade_type: Optional[str]) -> Optional[str]:
    """Direction of the underlying that ``trade_type`` bets on, or ``None``.

    Single source of truth for the leg-type → direction mapping.  ``"CE"`` → UP
    (a long call profits from a rising underlying), ``"PE"`` → DOWN.  Every other
    value — ``None``, ``""``, a future leg such as ``"FUT"``, or any
    unrecognised code — returns ``None``, meaning direction semantics are
    UNDEFINED.  Callers must report UNKNOWN for an undefined direction and must
    never fall back to "assume it is a put", which is how an unsupported leg
    silently becomes a fabricated DIVERGENCE.

    Used by :func:`_direction_was_correct` (so the outcome classifier and the
    Phase 2A episode engine share one mapping) and by ``cai.episode``.
    """
    if not isinstance(trade_type, str):
        return None
    return _OPTION_TYPE_DIRECTION.get(trade_type)


def _spot_for_timestamp(index: str, timestamp: datetime) -> Tuple[Optional[float], bool]:
    """
    Return (spot, genuine) for ``index`` at/before ``timestamp`` using only
    genuine HistoricalMarketState rows.

    ``genuine`` is False when the only available state is synthetic or absent,
    in which case the caller must treat the spot as UNKNOWN (never use a
    synthetic price as a genuine fact).

    Returns:
        (spot_value_or_None, is_genuine: bool)
    """
    from mbie.models import HistoricalMarketState

    row = HistoricalMarketState.get_latest_before(index, timestamp)
    if row is None:
        return None, False
    state = row.get_market_state() if hasattr(row, "get_market_state") else None
    if state is None or getattr(state, "price", None) is None:
        return None, False
    ltp = state.price.ltp
    value = getattr(ltp, "value", None)
    synthetic = getattr(ltp, "is_synthetic", False)
    freshness = getattr(ltp, "freshness", None)
    if synthetic or freshness == "SYNTHETIC":
        return None, False
    if value is None:
        return None, False
    return float(value), True


def _direction_was_correct(trade_memory: TradeMemory) -> Tuple[Optional[bool], bool]:
    """
    Determine whether the traded direction came true.

    CE is direction-correct when index spot rises between entry and close;
    PE is direction-correct when index spot falls.

    Returns:
        (correct_or_None, is_genuine)  — is_genuine False when spot data is
        missing/synthetic, in which case the direction is UNKNOWN.
    """
    if not trade_memory.timestamp_executed or not trade_memory.timestamp_closed:
        return None, False

    entry_spot, genuine = _spot_for_timestamp(trade_memory.index, trade_memory.timestamp_executed)
    if not genuine:
        return None, False
    close_spot, genuine = _spot_for_timestamp(trade_memory.index, trade_memory.timestamp_closed)
    if not genuine:
        return None, False

    drift = close_spot - entry_spot
    direction = option_type_direction(trade_memory.trade_type)
    if direction == "UP":
        return drift > 0, True
    if direction == "DOWN":
        return drift < 0, True
    # Undefined direction (unsupported/empty leg type) — never guessed.
    return None, False


def classify_trade_outcome(trade_memory: TradeMemory) -> Dict[str, Any]:
    """
    Classify the deterministic outcome of a completed trade.

    Semantics (existing project definitions):
      - WIN               : direction correct AND net P&L > 0
      - DIRECTION_WIN_LOSS: direction correct BUT net P&L <= 0
      - LOSS              : direction NOT correct AND net P&L < 0
      - UNKNOWN           : either axis cannot be established from facts
                            (missing entry/close spot, missing P&L, synthetic
                            data, or the ambiguous "direction wrong + profit"
                            edge which is left UNKNOWN rather than invented)

    Returns:
        {
            "outcome": "WIN" | "DIRECTION_WIN_LOSS" | "LOSS" | "UNKNOWN",
            "net_pnl_lte_after_costs": bool|None,
            "direction_correct": bool|None,
            "basis": [list of strings explaining the classification],
            "unknowns": [list of strings describing missing/ambiguous data],
        }
    """
    direction_correct, genuine_direction = _direction_was_correct(trade_memory)

    net_pnl = trade_memory.net_pnl
    net_pnl_known = net_pnl is not None
    net_positive = (
        net_pnl > 0 if net_pnl is not None else None
    )

    basis: list[str] = []
    unknowns: list[str] = []

    if not genuine_direction:
        unknowns.append("Index spot at entry/close unavailable or synthetic — direction not determinable")

    md = trade_memory.is_synthetic
    if md:
        unknowns.append("Trade memory records synthetic/simulated data — outcome is not broker-grounded")

    if not net_pnl_known:
        unknowns.append("Net P&L not recorded — outcome cannot be definitively classified")

    if option_type_direction(trade_memory.trade_type) is None:
        unknowns.append(f"Unsupported option type {trade_memory.trade_type!r} — direction semantics undefined")

    # ── Deterministic classification ────────────────────────────────────────
    if not genuine_direction or not net_pnl_known:
        outcome = "UNKNOWN"
        basis.append("Insufficient genuine facts to classify outcome")
    elif net_positive:
        if direction_correct:
            outcome = "WIN"
            basis.append("Direction came true AND net P&L > 0")
        else:
            # Ambiguous edge: direction wrong but profit. Do not invent a new
            # label — keep UNKNOWN and say why.
            outcome = "UNKNOWN"
            basis.append(
                "Direction did not come true but net P&L > 0 — existing outcome semantics "
                "do not cover this edge; left UNKNOWN rather than fabricated"
            )
    else:
        if direction_correct:
            outcome = "DIRECTION_WIN_LOSS"
            basis.append("Direction came true but net P&L <= 0 after transaction-cost assumptions")
        else:
            outcome = "LOSS"
            basis.append("Direction did not come true and net P&L < 0")

    return {
        "outcome": outcome,
        "net_pnl_lte_after_costs": None if not net_pnl_known else not net_positive,
        "direction_correct": direction_correct,
        "basis": basis,
        "unknowns": unknowns,
    }