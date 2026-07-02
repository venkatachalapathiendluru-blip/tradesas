"""
autotrade/services/auto_journal.py

Auto-populated trade journal: every closed AutoTrade writes its own
TradeJournalEntry — entry context, exit narrative, P&L, hold time, and
machine-derived behaviour tags. The human only ever adds the optional
"lessons" line by editing the entry on /journal/.

Why: the journal shipped as a fully manual psychology diary and sat at
ZERO entries — on an automation platform nobody hand-writes "was this a
revenge trade?". Auto-populating turns it into a self-writing trade diary
with genuine review value, at zero user effort.

Fail-soft: journaling must never break a trade close. Dedupe via the
"[#trade <id>]" marker embedded in exit_reason.
"""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

# exit_reason code → behaviour tags the machine can honestly claim
_EXIT_TAGS = {
    "TARGET": ["followed_plan", "correct_thesis"],
    "SL": ["good_sl"],
    "TRAIL_SL": ["followed_plan", "good_sl"],
    "TIMESTOP": ["followed_plan"],   # theta discipline IS the plan
    "EOD": ["followed_plan"],
    "DRAWDOWN": ["good_sl"],
}

_EXIT_NARRATIVE = {
    "TARGET": "Target hit — full exit at profit.",
    "SL": "Stop loss hit — risk contained as planned.",
    "TRAIL_SL": "Trailing stop hit — locked in gains after the move.",
    "TIMESTOP": "Time-stop exit — premium stagnated, theta bleed cut short.",
    "EOD": "End-of-day square-off (intraday MIS).",
    "MANUAL": "Manual exit by user.",
    "DRAWDOWN": "Daily drawdown circuit breaker.",
    "SL_FAIL": "Broker SL placement failed — force-closed for safety.",
    "KILL": "Kill switch activated.",
}


def _strategy_label(signal_ref: str) -> str:
    ref = (signal_ref or "").upper()
    for key, label in (
        ("SCALP", "Quick Scalp"), ("VOLPROFILE", "Volume Profile"),
        ("SMARTMONEY", "Smart Money"), ("NIGHTPLAN", "Night Plan"),
        ("HARMONICS", "Harmonics"), ("TRADESIGNAL", "Trend Signal"),
        ("0DTE", "0DTE War Room"), ("TERMINAL", "Trade Terminal"),
        ("WAR_ROOM_AUTO", "Auto Paper"),
    ):
        if key in ref:
            return label
    return "Manual"


def journal_trade_close(trade) -> bool:
    """Write the auto journal entry for a just-closed AutoTrade. Never raises."""
    try:
        if trade.status != "CLOSED":
            return False

        from accounts.models import TradeJournalEntry

        marker = f"[#trade {trade.id}]"
        if TradeJournalEntry.objects.filter(
            user=trade.user, exit_reason__contains=marker
        ).exists():
            return False  # already journaled

        entry_px = float(trade.entry_price or 0)
        exit_px = float(trade.exit_price or 0)
        pnl = float(trade.pnl or 0)
        pnl_pct = round((exit_px / entry_px - 1) * 100, 1) if entry_px else 0
        mode = "PAPER" if trade.paper_trade else "LIVE"
        reason_code = (trade.exit_reason or "MANUAL").upper()
        held = ""
        if trade.closed_at and trade.created_at:
            mins = int((trade.closed_at - trade.created_at).total_seconds() // 60)
            held = f"{mins // 60}h {mins % 60}m" if mins >= 60 else f"{mins}m"

        entry_reason = (
            f"[AUTO] {mode} · {trade.index} {trade.strike} {trade.option_type} × "
            f"{trade.lots} lot(s) ({trade.product_type or 'MIS'}) @ ₹{entry_px:.2f} · "
            f"engine: {_strategy_label(trade.signal_ref)}"
            + (f" · SL ₹{float(trade.sl_price):.2f} / T ₹{float(trade.target_price):.2f}"
               if trade.sl_price and trade.target_price else "")
        )
        exit_reason = (
            f"{marker} {_EXIT_NARRATIVE.get(reason_code, reason_code)} "
            f"Exit @ ₹{exit_px:.2f} · P&L ₹{pnl:,.0f} ({pnl_pct:+.1f}%)"
            + (f" · held {held}" if held else "")
        )

        TradeJournalEntry.objects.create(
            user=trade.user,
            entry_reason=entry_reason,
            exit_reason=exit_reason,
            tags=_EXIT_TAGS.get(reason_code, []),
        )
        logger.info("[AUTO-JOURNAL] entry written for trade %d (%s)", trade.id, reason_code)
        return True
    except Exception as exc:
        logger.debug("Auto-journal failed for trade %s: %s", getattr(trade, "id", "?"), exc)
        return False
