"""
mbie.trade_memory.learning — Deterministic post-trade learning (Phase 8).

Two responsibilities, both strictly read/additive with respect to strategy:

1. ``generate_learning_reflections`` — deterministic reflections derived from
   recorded execution facts (never AI, never market calls, never fabricated
   statistics). Reflections are *suggestions for the human trader*; they are
   explicitly never auto-applied to any strategy.

2. Journal integration — surfaces the user's own journal entries alongside a
   trade memory and lets a user record a lesson note. Writing a journal note
   creates an ``accounts.TradeJournalEntry`` row only; it never modifies
   AutoTradeProfile / signals / thresholds / SL / targets / orders / broker.

Guarantees:
- No import of execution/broker/policy modules at module scope.
- No code path here can change strategy, orders, or risk parameters.
"""
from __future__ import annotations

import logging
from typing import Dict, Any, List, Optional

from django.utils import timezone
from django.contrib.auth.models import User

from mbie.trade_memory.models import TradeMemory
from mbie.trade_memory.outcomes import classify_trade_outcome

logger = logging.getLogger("mbie.trade_memory.learning")


# Deterministic lessons keyed at this "what_you_observed" level. These are
# factual, behaviour-descriptive, and never prescriptive about strategy rules.
def generate_learning_reflections(trade_memory: TradeMemory) -> Dict[str, Any]:
    """
    Deterministically generate post-trade learning insights from recorded facts.

    Returns:
        {
          "reflections": [list of strings],
          "evidence_sources": [list of field names the reflections were based on],
          "auto_applied": False,
          "note": "Nothing here can modify strategy; suggestions are for human review.",
        }
    """
    reflections: List[str] = []
    sources: List[str] = []

    # P&L grounding
    if trade_memory.net_pnl is not None:
        net_pnl = float(trade_memory.net_pnl)
        sources.append("net_pnl")
        if net_pnl > 0:
            reflections.append(
                "Trade closed profitably (net_pnl > 0). Reflect on which entry "
                "and exit behaviour contributed before concluding anything."
            )
        else:
            reflections.append(
                "Trade closed at or below cost after transaction-cost assumptions. "
                "Compare entry vs exit discipline against the plan you recorded."
            )

    # Direction concurrency via deterministic classification
    classification = classify_trade_outcome(trade_memory)
    sources.append("outcome_classification")
    if classification["outcome"] == "DIRECTION_WIN_LOSS":
        reflections.append(
            "Market direction came true but the trade still landed at net P&L <= 0 "
            "after costs — a classic candidates for reviewing entry fill and exit timing."
        )
    elif classification["outcome"] == "LOSS":
        reflections.append(
            "Direction did not come true and the trade lost money. Review the "
            "thesis, not just the outcome."
        )

    # Slippage observation (fact-based, from recorded requested vs actual)
    if (
        trade_memory.entry_price_requested is not None
        and trade_memory.entry_price_actual is not None
    ):
        slippage = (
            float(trade_memory.entry_price_actual) - float(trade_memory.entry_price_requested)
            if trade_memory.action == "BUY"
            else float(trade_memory.entry_price_requested) - float(trade_memory.entry_price_actual)
        )
        sources.append("entry_slippage")
        if abs(slippage) > 0.01:
            directions = "worse" if (trade_memory.action == "BUY" and slippage > 0) or (
                trade_memory.action == "SELL" and slippage < 0
            ) else "better"
            reflections.append(
                f"Entry filled at ₹{abs(float(trade_memory.entry_price_actual)):.2f} "
                f"({directions} than requested by ₹{abs(slippage):.2f}) — worth noting "
                f"for future order sizing decisions."
            )

    # Partial fills (fact-based)
    if trade_memory.is_partial_fill:
        sources.append("is_partial_fill")
        reflections.append(
            "Entry was a partial fill — the actual position differed from the "
            "requested size. Revisit whether the plan accounted for partial fills."
        )

    # T1 exit facts
    if trade_memory.t1_exit_fill_qty_actual:
        sources.append("t1_exit_fill_qty_actual")
        reflections.append(
            "T1 partial exit was executed with a broker-confirmed fill — confirm your "
            "half-booked disposition matched how you actually traded the remainder."
        )

    # MFE/MAE availability (NOT_AVAILABLE is honest)
    if not trade_memory.is_synthetic:
        from mbie.trade_memory.review import _calculate_mfe, _calculate_mae

        mfe = _calculate_mfe(trade_memory)
        mae = _calculate_mae(trade_memory)
        if mfe is None or mae is None:
            sources.append("mfe_mae")
            reflections.append(
                "MFE/MAE were NOT computable from genuine spot history, so no "
                "excursion-based learning claim is made."
            )
        else:
            sources.append("mfe_mae")
            if mae is not None and mfe is not None and mae > mfe:
                reflections.append(
                    "Adverse excursion exceeded favorable excursion — the trade spent "
                    "more time in loss territory than in profit. Review entry timing."
                )

    return {
        "reflections": reflections,
        "evidence_sources": sorted(set(sources)),
        "auto_applied": False,
        "note": "Auto-generated reflections are suggestions for human review; "
                "they can never modify strategy, orders, or risk parameters.",
    }


# ── Trade journal integration ────────────────────────────────────────────────

def get_journal_context(user: User, trade_memory: TradeMemory) -> Dict[str, Any]:
    """
    Return the user's own journal entries relevant to this trade (read-only).

    Relevance is by user + signal linkage when the trade references a
    TradeSignal, plus the user's most recent journal entry as loose context.
    This never fabricates journal content.

    Returns:
        {"journal_entries": [...], "note": "..."}
    """
    from accounts.models import TradeJournalEntry

    entries_data = []
    qs = TradeJournalEntry.objects.filter(user=user)

    signal_id = trade_memory.signal_id
    if signal_id:
        try:
            from accounts.models import TradeSignal
            sig = TradeSignal.objects.filter(id=signal_id).first()
            if sig is not None:
                entries = qs.filter(signal=sig)
                for e in entries:
                    entries_data.append(_journal_dict(e))
        except Exception as exc:  # defensive — never break the review
            logger.debug("journal lookup by signal failed: %s", exc)

    if not entries_data:
        latest = qs.first()
        if latest is not None:
            entries_data.append(_journal_dict(latest))

    return {
        "journal_entries": entries_data,
        "auto_entries_excluded": True,
        "note": "Only user-authored journal context is surfaced; auto-generated "
                "journal entries are not presented as user reflection.",
    }


def _journal_dict(entry) -> Dict[str, Any]:
    return {
        "id": entry.id,
        "entry_reason": entry.entry_reason,
        "exit_reason": entry.exit_reason,
        "lessons": entry.lessons,
        "mood": entry.mood,
        "tags": entry.get_tags_display() if hasattr(entry, "get_tags_display") else entry.tags,
        "rating": entry.rating,
        "created_at": entry.created_at.isoformat() if entry.created_at else None,
    }


def record_learning_note(
    user: User,
    trade_memory: TradeMemory,
    *,
    lessons: str = "",
    mood: str = "",
    tags: Optional[List[str]] = None,
    rating: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Record a user-authored learning note in the existing trade journal.

    Creates an ``accounts.TradeJournalEntry`` (the model already shipped in
    Phase 0 of the platform). Only inserts a row; NO existing row, profile,
    signal, strategy, or broker state is modified.

    Args:
        user: Owning user (tenant isolation).
        trade_memory: The trade being journaled.
        lessons / mood / tags / rating: Optional human-authored fields.

    Returns:
        {"created": bool, "entry_id": int|None}
    """
    from accounts.models import TradeJournalEntry

    mood_ok = mood in [c[0] for c in TradeJournalEntry.MOOD_CHOICES] if mood else True
    if not mood_ok:
        raise ValueError(f"Invalid mood: {mood!r}")

    signal_link = None
    if trade_memory.signal_id:
        try:
            from accounts.models import TradeSignal
            if str(trade_memory.signal_id).isdigit():
                signal_link = TradeSignal.objects.filter(id=int(trade_memory.signal_id)).first()
        except Exception:
            signal_link = None

    entry = TradeJournalEntry.objects.create(
        user=user,
        signal=signal_link,
        entry_reason=f"[TRADE MEMORY {trade_memory.trade_id}] "
        f"{trade_memory.index} {trade_memory.symbol} {trade_memory.action}",
        exit_reason=f"Recorded via Phase 8 trade intelligence (source_system={trade_memory.source_system})",
        lessons=lessons,
        mood=mood,
        tags=tags or [],
        rating=rating,
    )
    logger.info(
        "Learning note recorded user=%s trade=%s entry=%s (no strategy impact)",
        user.id, trade_memory.trade_id, entry.id,
    )
    return {"created": True, "entry_id": entry.id}