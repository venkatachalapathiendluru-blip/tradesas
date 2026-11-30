"""Paper fills that look like real fills — so paper P&L predicts live P&L.

Paper trading used to buy and sell at the last traded price (LTP). A real
market order buys at the ASK and sells at the BID, and a stop order triggered
at the SL fills below it. On 30 Sep-9 Oct paper stops already landed 0.5-7
points past the planned level; live would be worse, and the spread was never
charged at all.

  entry  : the ask when a sane quote exists, else LTP + half-spread
  exit   : the bid when a sane quote exists, else LTP - half-spread
  stops  : a further STOP_SLIP_PCT below (SL / TRAIL_SL / DRAWDOWN)

Live trades are untouched — they book the broker's actual fill.
Switch off with settings.PAPER_FILL_REALISM = False.
"""
from __future__ import annotations

from django.conf import settings

HALF_SPREAD_PCT = 0.5        # when no bid/ask is available
STOP_SLIP_PCT = 1.0          # stop-market fills below the trigger
MAX_QUOTE_DEVIATION = 0.05   # ignore a bid/ask more than 5% away from LTP (stale/odd quote)
STOP_REASONS = ("SL", "TRAIL_SL", "DRAWDOWN", "SL_FAIL")
# Reasons that are accounting entries, not market exits
NON_MARKET_REASONS = ("FULLY_EXITED",)


def enabled() -> bool:
    return bool(getattr(settings, "PAPER_FILL_REALISM", True))


def _f(v):
    try:
        v = float(v)
        return v if v > 0 else None
    except (TypeError, ValueError):
        return None


def entry_fill(ltp, meta=None) -> float:
    """Price a paper BUY would really pay."""
    ltp = _f(ltp)
    if ltp is None or not enabled():
        return ltp
    ask = _f((meta or {}).get("ask"))
    if ask is not None and ltp <= ask <= ltp * (1 + MAX_QUOTE_DEVIATION):
        return round(ask, 2)
    return round(ltp * (1 + HALF_SPREAD_PCT / 100), 2)


def exit_fill(ltp, meta=None, reason="") -> float:
    """Price a paper SELL would really get."""
    ltp = _f(ltp)
    if ltp is None or not enabled() or reason in NON_MARKET_REASONS:
        return ltp
    bid = _f((meta or {}).get("bid"))
    if bid is not None and ltp * (1 - MAX_QUOTE_DEVIATION) <= bid <= ltp:
        px = bid
    else:
        px = ltp * (1 - HALF_SPREAD_PCT / 100)
    if reason in STOP_REASONS:
        px *= 1 - STOP_SLIP_PCT / 100
    return round(px, 2)
