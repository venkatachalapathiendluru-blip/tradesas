"""
autotrade/services/buyer_protection.py

Option-buyer capital protection for the AUTO execution path. Three concerns,
all signal-level or sizing-level — none of these place or cancel orders:

1. entry_chase_guard   — never buy after the premium has run past the entry
                         zone (the legacy execution path fires MARKET orders,
                         so without this a signal computed at ₹100 could fill
                         at ₹130 while SL/targets still assume ₹100). Also
                         rejects a premium that has already collapsed toward
                         the SL, and illiquid strikes when bid/ask depth is
                         available.
2. iv_event_entry_gate — block fresh buys when IV rank is extreme (premium
                         rich → IV-crush risk even if direction is right) or
                         on HIGH-severity scheduled event days (RBI/Fed/CPI,
                         from the seeded MarketEvent calendar).
3. risk_based_lots     — size lots from a rupee risk budget instead of a
                         fixed lot count, so risk-per-trade is comparable
                         across a ₹80 NIFTY premium and a ₹300 BANKNIFTY one.

Used by autotrade/tasks.py (_legacy_execute / _execute_for_user) — the path
Celery actually takes in production. The fast async path (fast_orders.py)
already has its own gates and uses limit orders.

All guards fail-open on data errors: a missing feed must never silently halt
the whole pipeline — only an affirmative "this is a bad entry" blocks.
"""

from __future__ import annotations

import logging
from typing import Optional, Tuple

logger = logging.getLogger(__name__)

# Entry chase guard: block if LTP has risen above entry_hi by more than this
# factor (1.0 = any breach of the zone top blocks).
CHASE_TOLERANCE = 1.0
# Block if premium already collapsed below this fraction of the signal price
# before we even entered — the setup is invalidated, not "a discount".
COLLAPSE_FLOOR_PCT = 0.85
# Max acceptable bid-ask spread as a fraction of mid (3%). Only enforced when
# real depth data is present in the chain rows.
MAX_SPREAD_PCT = 0.03

# IV rank above which fresh option BUYING is blocked (premium too rich).
IV_RANK_BLOCK = 80
# Same VIX→rank normalisation as marketdata.master_signal_engine
# _build_iv_rank_signal (52-week India VIX low/high band).
_VIX_LOW, _VIX_HIGH = 9.1, 27.9

# Risk budget per trade = daily_loss_limit / this divisor ("three shots a
# day"): three consecutive full-SL hits ≈ the daily loss limit, which is also
# the default max_consecutive_losses.
RISK_BUDGET_DIVISOR = 3.0


def get_iv_rank(vix: float) -> int:
    """VIX mapped onto a 0-100 rank inside its 52-week band."""
    try:
        return int(round(max(0.0, min(100.0, (float(vix) - _VIX_LOW) / (_VIX_HIGH - _VIX_LOW) * 100))))
    except Exception:
        return 50


def _latest_vix() -> float:
    try:
        from marketdata.models_indicators import VIXIndicator

        row = VIXIndicator.objects.order_by("-date").first()
        if row and row.vix_value:
            return float(row.vix_value)
    except Exception:
        pass
    return 15.0


def _live_quote(index: str, strike: int, option_type: str) -> Tuple[Optional[float], Optional[float], Optional[float]]:
    """Returns (ltp, bid, ask) for one strike; Nones where unavailable."""
    try:
        from optionchain.services import fetch_option_chain

        result = fetch_option_chain(index=index)
        if not result:
            return None, None, None
        rows = [r for r in result[0] if r.get("strikePrice") == strike]
        if not rows:
            return None, None, None
        row = rows[0]
        prefix = "call" if option_type == "CE" else "put"
        ltp = float(row.get(f"{prefix}_ltp", 0) or 0) or None
        bid = float(row.get(f"{prefix}_bid", 0) or 0) or None
        ask = float(row.get(f"{prefix}_ask", 0) or 0) or None
        return ltp, bid, ask
    except Exception as exc:
        logger.debug("Live quote fetch failed for %s %s%s: %s", index, strike, option_type, exc)
        return None, None, None


def entry_chase_guard(
    index: str,
    strike: int,
    option_type: str,
    entry_price: float,
    entry_hi: float = None,
) -> Tuple[bool, str]:
    """
    (ok, reason). Blocks when the live premium is above the entry zone
    (chasing), has collapsed toward SL, or the strike's bid-ask spread is
    too wide. No live quote available → fail-open (paper path re-checks LTP
    at fill anyway; live path keeps existing behaviour).
    """
    entry_price = float(entry_price or 0)
    if entry_price <= 0:
        return True, ""
    zone_top = float(entry_hi) if entry_hi else round(entry_price * 1.08, 2)

    ltp, bid, ask = _live_quote(index, strike, option_type)
    if not ltp:
        return True, ""

    if ltp > zone_top * CHASE_TOLERANCE:
        return False, (
            f"chase guard: LTP ₹{ltp:.1f} above entry zone top ₹{zone_top:.1f} "
            f"(signal ₹{entry_price:.1f}) — R:R no longer valid"
        )
    if ltp < entry_price * COLLAPSE_FLOOR_PCT:
        return False, (
            f"chase guard: LTP ₹{ltp:.1f} collapsed {(1 - ltp / entry_price) * 100:.0f}% "
            f"below signal price ₹{entry_price:.1f} — setup invalidated"
        )

    if bid and ask and ask > bid:
        mid = (bid + ask) / 2
        spread_pct = (ask - bid) / mid
        if spread_pct > MAX_SPREAD_PCT:
            return False, (
                f"liquidity guard: bid-ask spread {spread_pct * 100:.1f}% "
                f"(₹{bid:.1f}/₹{ask:.1f}) exceeds {MAX_SPREAD_PCT * 100:.0f}% — slippage too costly"
            )
    return True, ""


def iv_event_entry_gate() -> Tuple[bool, str]:
    """
    (ok, reason). Blocks fresh option buys when IV rank is extreme or a
    HIGH-severity scheduled event lands today. Manual execution stays
    possible — this only gates the automated path.
    """
    vix = _latest_vix()
    iv_rank = get_iv_rank(vix)
    if iv_rank >= IV_RANK_BLOCK:
        return False, (
            f"IV gate: IV rank {iv_rank} (VIX {vix:.1f}) — premium overpriced, "
            f"IV-crush risk for buyers. Consider a debit spread instead."
        )

    try:
        from accounts.market_events import get_today_event_risk

        risk = get_today_event_risk()
        if risk.get("has_event") and risk.get("severity") == "HIGH":
            return False, (
                f"event blackout: {risk.get('title') or risk.get('label')} today — "
                f"no fresh auto entries on HIGH-impact event days"
            )
    except Exception as exc:
        logger.debug("Event risk check failed (fail-open): %s", exc)

    return True, ""


def pre_trade_checks(index: str, strike: int, option_type: str, entry_price: float, entry_hi: float = None) -> Tuple[bool, str]:
    """Signal-level gate bundle — run ONCE per signal, before the per-user loop."""
    ok, reason = iv_event_entry_gate()
    if not ok:
        return False, reason
    return entry_chase_guard(index, strike, option_type, entry_price, entry_hi)


def risk_based_lots(profile, entry_price: float, sl_price: float, lot_size: int) -> int:
    """
    Lots sized so one full SL hit costs at most daily_loss_limit / 3,
    capped at the user's configured lots_per_trade (never sizes UP beyond
    what the user asked for), floored at 1 lot so a small account still
    trades its minimum unit.
    """
    try:
        max_lots = max(int(profile.lots_per_trade or 1), 1)
        entry_price = float(entry_price or 0)
        sl_price = float(sl_price or 0)
        lot_size = int(lot_size or 0)
        risk_per_lot = (entry_price - sl_price) * lot_size
        if risk_per_lot <= 0 or lot_size <= 0:
            return max_lots
        budget = float(profile.daily_loss_limit or 3000) / RISK_BUDGET_DIVISOR
        sized = int(budget // risk_per_lot)
        return max(1, min(max_lots, sized))
    except Exception:
        return max(int(getattr(profile, "lots_per_trade", 1) or 1), 1)
