"""
autotrade/services/rollover.py

Futures contract rollover manager.

Runs at 3:00 PM on the day before expiry (or 2 days before if configured).
For each OPEN FuturesPosition approaching expiry:
  1. Close the near-month contract at current LTP.
  2. Open an equivalent far-month contract (same direction, same lots).
  3. Record the basis difference (roll cost) in position notes.

Rollover trigger: expiry ≤ DAYS_BEFORE_EXPIRY trading days from today.

Celery task: autotrade.check_futures_rollover (3:00 PM, Mon–Fri).
"""

from __future__ import annotations

import logging
from datetime import date, timedelta
from typing import Optional

from django.utils import timezone

logger = logging.getLogger(__name__)

DAYS_BEFORE_EXPIRY = 2   # roll 2 days before expiry


def check_and_rollover() -> str:
    """
    Entry point for Celery task.
    Returns summary string for logging.
    """
    from autotrade.models import FuturesPosition

    today = date.today()
    roll_cutoff = today + timedelta(days=DAYS_BEFORE_EXPIRY)

    positions_to_roll = list(
        FuturesPosition.objects.filter(
            status="OPEN",
            expiry__lte=roll_cutoff,
            expiry__gte=today,
        ).select_related("user__autotrade_profile")
    )

    if not positions_to_roll:
        return "no positions approaching expiry"

    rolled = 0
    failed = 0
    for pos in positions_to_roll:
        try:
            result = _rollover_position(pos)
            if result:
                rolled += 1
            else:
                failed += 1
        except Exception as exc:
            logger.error("[ROLLOVER] Failed for pos %d: %s", pos.id, exc)
            failed += 1

    return f"rollover: {rolled} rolled, {failed} failed"


def _rollover_position(pos) -> bool:
    """
    Roll a single position to the next contract.

    Returns True on success, False on failure.
    """
    from marketdata.holidays import closed_day_reason

    if closed_day_reason():
        return False  # exchange closed — roll on the next trading day

    from autotrade.services.futures_orders import (
        get_futures_instrument_key,
        get_futures_ltp,
        place_futures_market_order,
        place_futures_sl_order,
    )
    from autotrade.models import FuturesPosition

    instrument = pos.instrument
    user = pos.user
    profile = user.autotrade_profile
    paper = pos.paper_trade

    # Get current near-month LTP (close price)
    near_ltp = get_futures_ltp(instrument, instrument_key=pos.instrument_key)
    if not near_ltp:
        logger.warning("[ROLLOVER] No LTP for %s pos %d — skipping", instrument, pos.id)
        return False

    near_ltp = float(near_ltp)

    # Get far-month instrument key
    far_key = get_futures_instrument_key(instrument, expiry="far")
    if not far_key and not paper:
        logger.warning("[ROLLOVER] No far-month instrument key for %s — skipping", instrument)
        return False

    # Get far-month LTP to compute roll basis
    far_ltp = _get_far_ltp(instrument, far_key) if far_key else near_ltp
    roll_basis = round(far_ltp - near_ltp, 2)

    # Close near-month
    pos.exit_price = near_ltp
    entry = float(pos.entry_price)
    diff = near_ltp - entry
    direction_mult = 1 if pos.direction == "LONG" else -1
    realized_pnl = round(diff * direction_mult * pos.quantity, 2)

    pos.realized_pnl = realized_pnl
    pos.unrealized_pnl = 0
    pos.status = "ROLLED"
    pos.exit_reason = "ROLLOVER"
    pos.closed_at = timezone.now()
    pos.notes = (pos.notes or "") + f" | ROLLED @{near_ltp:.2f} basis={roll_basis:+.2f}"
    pos.save(update_fields=[
        "exit_price", "realized_pnl", "unrealized_pnl",
        "status", "exit_reason", "closed_at", "notes"
    ])

    # Open far-month
    direction = pos.direction  # "LONG" or "SHORT"
    lots = pos.lots

    buy_order_id = ""
    sl_order_id = ""

    if paper:
        buy_order_id = f"PAPER_ROLL_{instrument}_{timezone.now().strftime('%H%M%S')}"
    else:
        access_token = profile.upstox_access_token or ""
        if not access_token:
            logger.warning("[ROLLOVER] No token for user %s", user.username)
            return False

        # Centralized execution safety gate — a real-money rollover order must
        # satisfy the same fail-closed boundary as every other live order.
        index_for_gate = instrument.replace("_FUT", "").upper()
        far_key_local = far_key or ""
        try:
            from autotrade.services.execution_guard import pre_trade_gate
            _g_ok, _g_reason = pre_trade_gate(index_for_gate, paper_trade=False)
            if not _g_ok:
                logger.error("[ROLLOVER] gate blocked %s: %s", instrument, _g_reason)
                return False
        except Exception as _ge_exc:
            logger.error("[ROLLOVER] gate error (fail-closed) %s: %s", instrument, _ge_exc)
            return False
        try:
            from autotrade.services.live_readiness import (
                live_readiness, notify_not_ready,
            )
            _ready, _issues = live_readiness(user, profile)
            if not _ready:
                notify_not_ready(user, _issues, context="futures rollover")
                logger.error("[ROLLOVER] readiness blocked %s: %s", instrument,
                             "; ".join(i["code"] for i in _issues))
                return False
        except Exception as _lr_exc:
            logger.error("[ROLLOVER] readiness error (fail-closed) %s: %s", instrument, _lr_exc)
            return False
        from autotrade.services.quote_gate import (
            claim_idempotency, get_live_quote, validate_execution_context,
        )
        _ctx_ok, _ctx_reason = validate_execution_context(
            far_key_local, index_for_gate, 0, "FUT"
        )
        if not _ctx_ok:
            logger.error("[ROLLOVER] context invalid %s: %s", instrument, _ctx_reason)
            return False
        _quote = get_live_quote(far_key_local, index_for_gate)
        if not _quote.allowed:
            logger.error("[ROLLOVER] quote blocked %s: %s", instrument, _quote.reason)
            return False
        _req_key = f"FUT_ROLL:{instrument}:{lots}:{timezone.now().date()}"
        if not claim_idempotency(str(user.id), _req_key):
            logger.error("[ROLLOVER] duplicate request %s", instrument)
            return False

        buy_resp = place_futures_market_order(
            access_token=access_token,
            instrument=instrument,
            direction="BUY" if direction == "LONG" else "SELL",
            lots=lots,
            paper=False,
        )
        if buy_resp.get("status") != "success":
            logger.error("[ROLLOVER] Far-month order failed: %s", buy_resp)
            return False

        buy_order_id = buy_resp.get("order_id", "")
        far_ltp = float(buy_resp.get("price") or far_ltp)

        # Re-compute SL proportionally: same risk % from new entry
        original_sl_pct = abs(float(pos.sl_price) - entry) / entry
        new_sl = round(
            far_ltp * (1 - original_sl_pct) if direction == "LONG"
            else far_ltp * (1 + original_sl_pct),
            2,
        )

        sl_resp = place_futures_sl_order(
            access_token=access_token,
            instrument=instrument,
            direction="BUY" if direction == "LONG" else "SELL",
            lots=lots,
            sl_price=new_sl,
            paper=False,
        )
        sl_order_id = sl_resp.get("order_id", "")

    # Compute new SL and target for far-month position
    original_sl_pct = abs(float(pos.sl_price) - entry) / entry if entry else 0.015
    original_tgt_pct = abs(float(pos.target_price) - entry) / entry if entry else 0.025
    direction_mult = 1 if direction == "LONG" else -1

    new_sl = round(far_ltp * (1 - original_sl_pct) if direction == "LONG"
                   else far_ltp * (1 + original_sl_pct), 2)
    new_tgt = round(far_ltp * (1 + original_tgt_pct) if direction == "LONG"
                    else far_ltp * (1 - original_tgt_pct), 2)

    far_expiry = _get_far_expiry(instrument)
    from autotrade.futures_config import compute_required_margin
    margin_used = compute_required_margin(instrument, lots, far_ltp)

    FuturesPosition.objects.create(
        user=user,
        strategy_name=pos.strategy_name,
        instrument=instrument,
        instrument_key=far_key or "",
        expiry=far_expiry,
        direction=direction,
        lots=lots,
        lot_size=pos.lot_size,
        quantity=pos.quantity,
        entry_price=round(far_ltp, 2),
        sl_price=new_sl,
        target_price=new_tgt,
        buy_order_id=buy_order_id,
        sl_order_id=sl_order_id,
        margin_used=round(margin_used, 2),
        status="OPEN",
        paper_trade=paper,
        notes=f"Rolled from pos#{pos.id} near@{near_ltp:.2f} far@{far_ltp:.2f} basis={roll_basis:+.2f}",
    )

    logger.info(
        "[ROLLOVER] %s pos=%d → new far-month @%.2f basis=%+.2f pnl=%.2f",
        user.username, pos.id, far_ltp, roll_basis, realized_pnl,
    )

    # Update profile daily P&L for the closed near-month
    try:
        profile.daily_pnl = float(profile.daily_pnl or 0) + realized_pnl
        profile.save(update_fields=["daily_pnl"])
    except Exception:
        pass

    return True


def _get_far_ltp(instrument: str, instrument_key: str) -> float:
    """Fetch far-month LTP from Upstox or fall back to near-month proxy."""
    try:
        from django.core.cache import cache
        import requests
        access_token = cache.get("upstox_access_token")
        if access_token and instrument_key:
            resp = requests.get(
                "https://api.upstox.com/v2/market-quote/quotes",
                params={"instrument_key": instrument_key},
                headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
                timeout=3,
            )
            if resp.status_code == 200:
                data = resp.json().get("data", {})
                key = list(data.keys())[0] if data else None
                if key:
                    return float(data[key].get("last_price") or 0)
    except Exception:
        pass

    from autotrade.services.futures_orders import get_futures_ltp
    return get_futures_ltp(instrument)


def _get_far_expiry(instrument: str) -> Optional[date]:
    """Return the second-nearest expiry date from UpstoxInstrumentCache."""
    try:
        from autotrade.models import UpstoxInstrumentCache
        base = instrument.replace("_FUT", "")
        recs = list(
            UpstoxInstrumentCache.objects
            .filter(name=base, instrument_type="FUT", expiry__gt=date.today())
            .order_by("expiry")[:2]
        )
        return recs[1].expiry if len(recs) > 1 else (recs[0].expiry if recs else None)
    except Exception:
        return None
