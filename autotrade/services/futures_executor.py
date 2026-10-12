"""
autotrade/services/futures_executor.py

Converts a strategy.base.SignalResult into a live or paper FuturesPosition.
This is the single authoritative connector between the strategy plugin layer
and the execution layer — no strategy plugin touches the DB directly.

Call path:
    strategy plugin → SignalResult
    → futures_runner.run_futures_strategies()
    → execute_futures_signal()
    → FuturesPosition.objects.create()

Risk gates applied (in order):
    1. kill_switch
    2. futures_enabled
    3. market hours
    4. daily loss limit
    5. max open positions
    6. duplicate guard (same instrument today)
    7. minimum confidence
    8. margin check (live only)
"""

from __future__ import annotations

import logging
from datetime import date
from typing import Optional, Tuple

from django.utils import timezone

logger = logging.getLogger(__name__)

# Minimum confidence required for a signal to be executed
MIN_CONFIDENCE = 45

# Max concurrent open futures positions per user
DEFAULT_MAX_OPEN = 3
MAX_ENTRY_DEVIATION = 0.05   # signal entry vs futures LTP


def execute_futures_signal(
    signal,
    user,
    profile,
    override_lots: Optional[int] = None,
    force_paper: bool = False,
    lot_size_override: Optional[int] = None,
    instrument_key_override: str = "",
    expiry_override=None,
) -> Tuple[bool, str, Optional[int]]:
    """
    Execute a futures signal for a single user.

    Args:
        signal: strategy.base.SignalResult instance
        user: Django User instance
        profile: autotrade.AutoTradeProfile instance
        override_lots: force specific lot count (else uses profile.futures_lots)
        force_paper: always simulate, whatever profile.futures_paper_mode says
            (Stock Scanner paper ticket). Paper needs no futures opt-in.
        lot_size_override / instrument_key_override: exchange lot size and
            contract key for stocks outside FUTURES_CONFIG (from the Upstox
            instrument master), so every F&O stock sizes correctly.

    Returns:
        (success: bool, message: str, position_id: Optional[int])
    """
    from marketdata.holidays import closed_day_reason

    _closed = closed_day_reason()
    if _closed:
        return False, _closed, None

    from autotrade.models import FuturesPosition
    from autotrade.futures_config import get_futures_config, compute_required_margin
    from autotrade.services.futures_orders import (
        get_futures_instrument_key,
        get_futures_ltp,
        place_futures_market_order,
        place_futures_sl_order,
    )

    # --- Gate 1: kill switch ---
    if getattr(profile, "kill_switch", False):
        return False, "kill switch active", None

    # --- Gate 2: futures enabled (live opt-in; forced paper needs none) ---
    if not profile.futures_enabled and not force_paper:
        return False, "futures not enabled for this user", None

    # --- Gate 3: market hours (instrument-aware: MCX until 11:30 PM, currency until 5 PM) ---
    instrument_for_hours = _resolve_instrument(signal)
    if not _is_market_hours(instrument_for_hours):
        return False, "outside market hours", None

    # --- Gate 4: minimum confidence ---
    if signal.confidence < MIN_CONFIDENCE:
        return False, f"confidence {signal.confidence} < minimum {MIN_CONFIDENCE}", None

    # --- Gate 5: direction must be actionable ---
    if signal.direction not in ("BUY", "SELL"):
        return False, f"non-actionable direction: {signal.direction}", None

    # Resolve instrument
    instrument = _resolve_instrument(signal)
    cfg = get_futures_config(instrument)
    lots = override_lots or getattr(profile, "futures_lots", 1)
    lot_size = int(lot_size_override or cfg["lot_size"])
    quantity = lots * lot_size
    paper = True if force_paper else profile.futures_paper_mode

    # --- Gate 6: daily loss limit ---
    profile.reset_daily_pnl_if_needed()
    daily_pnl = float(profile.daily_pnl or 0)
    loss_limit = float(getattr(profile, "daily_loss_limit", 3000))
    if daily_pnl <= -loss_limit:
        return False, f"daily loss limit ₹{loss_limit:,.0f} reached", None
    if callable(getattr(profile, "target_reached", None)) and profile.target_reached():
        return False, f"daily profit target ₹{profile.effective_daily_target():,.0f} reached", None

    # --- Gate 7: max open positions ---
    max_open = getattr(profile, "max_open_trades", DEFAULT_MAX_OPEN)
    open_count = FuturesPosition.objects.filter(user=user, status="OPEN").count()
    if open_count >= max_open:
        return False, f"max open positions ({max_open}) reached", None

    # --- Gate 8: duplicate guard (same instrument today) ---
    today = timezone.now().date()
    already_today = FuturesPosition.objects.filter(
        user=user,
        instrument=instrument,
        opened_at__date=today,
    ).exists()
    if already_today:
        return False, f"already traded {instrument} today", None

    # --- Resolve LTP and prices ---
    ikey = instrument_key_override or get_futures_instrument_key(instrument)
    ltp = get_futures_ltp(instrument, instrument_key=ikey or "")

    if not ltp or ltp <= 0:
        return False, f"could not get LTP for {instrument}", None

    # --- Gate 8b: the signal's price must be a FUTURES price ---
    # 9-12 Oct: Iron Condor deployments sent their net credit (₹54-131) here;
    # it was booked as a short-futures entry vs LTP 22,560 / 55,269, stopped
    # out in the same minute and logged -₹14-16 lakh paper losses that tripped
    # the daily loss limit. Anything >5% from the futures LTP is rejected.
    if signal.entry_price and signal.entry_price > 0 and abs(float(signal.entry_price) - ltp) / ltp > MAX_ENTRY_DEVIATION:
        logger.warning(
            "[FUTURES] rejected %s: signal price ₹%.2f is not a futures price (LTP ₹%.2f) — %s",
            instrument, float(signal.entry_price), ltp, getattr(signal, "strategy_name", "") or "",
        )
        return False, (f"signal price ₹{float(signal.entry_price):,.2f} is not a {instrument} price "
                       f"(LTP ₹{ltp:,.2f}) — option/spread strategy cannot run as futures"), None

    entry_price = float(signal.entry_price) if signal.entry_price > 0 else ltp
    sl_price = float(signal.stop_loss) if signal.stop_loss > 0 else _default_sl(entry_price, signal.direction)
    target_price = float(signal.primary_target) if signal.primary_target > 0 else _default_target(entry_price, signal.direction)

    # --- Gate 9: margin check (live only) ---
    if not paper:
        required_margin = compute_required_margin(instrument, lots, entry_price)
        avail = float(getattr(profile, "margin_available") or 0)
        if avail > 0 and avail < required_margin:
            return False, f"insufficient margin ₹{avail:,.0f} < ₹{required_margin:,.0f} required", None

    direction = "LONG" if signal.direction == "BUY" else "SHORT"

    # --- Place order ---
    buy_order_id = ""
    sl_order_id = ""

    if paper:
        buy_resp = place_futures_market_order(
            access_token="",
            instrument=instrument,
            direction="BUY" if direction == "LONG" else "SELL",
            lots=lots,
            paper=True,
        )
        buy_order_id = buy_resp.get("order_id", "PAPER")
    else:
        access_token = profile.upstox_access_token or ""
        if not access_token:
            return False, "no Upstox access token", None

        # ── Centralized execution safety gate (futures live path) ──────────────
        # Identical fail-closed boundary as every option execution path: the LTP
        # used to enter must be a genuine, fresh, provenance-tagged broker quote
        # for this exact instrument. Synthetic / stale / missing / foreign quotes
        # BLOCK the order before any broker submission. No real-money futures
        # order may bypass this gate.
        #   index futures  (NIFTY/SENSEX/BANKNIFTY) → valid index + liveprice quote
        #   other futures  (stock/MCX/currency)     → validate_execution_context
        #     rejects (invalid index) → BLOCK (fail-closed, safe default)
        _index_for_gate = instrument.replace("_FUT", "").upper()
        try:
            from autotrade.services.execution_guard import pre_trade_gate
            _g_ok, _g_reason = pre_trade_gate(_index_for_gate, paper_trade=False)
            if not _g_ok:
                return False, f"execution guard: {_g_reason}", None
        except Exception as _ge_exc:
            return False, f"execution guard error (fail-closed): {_ge_exc}", None

        try:
            from autotrade.services.live_readiness import (
                live_readiness, notify_not_ready,
            )
            _ready, _issues = live_readiness(user, profile)
            if not _ready:
                notify_not_ready(user, _issues, context="futures execution")
                return False, "live readiness: " + "; ".join(i["code"] for i in _issues), None
        except Exception as _lr_exc:
            return False, f"live readiness error (fail-closed): {_lr_exc}", None

        from autotrade.services.quote_gate import (
            claim_idempotency, get_live_quote, validate_execution_context,
        )
        _ctx_ok, _ctx_reason = validate_execution_context(
            ikey or "", _index_for_gate, 0, "FUT"
        )
        if not _ctx_ok:
            return False, f"execution context invalid: {_ctx_reason}", None
        try:
            _quote = get_live_quote(ikey or "", _index_for_gate)
        except Exception as _qe_exc:
            return False, f"quote gate error (fail-closed): {_qe_exc}", None
        if not _quote.allowed:
            return False, _quote.reason, None
        _req_key = f"FUT:{instrument}:{direction}:{timezone.now().date()}"
        if not claim_idempotency(str(user.id), _req_key):
            return False, "duplicate or pending futures execution request", None

        buy_resp = place_futures_market_order(
            access_token=access_token,
            instrument=instrument,
            direction="BUY" if direction == "LONG" else "SELL",
            lots=lots,
            paper=False,
        )
        if buy_resp.get("status") != "success":
            return False, f"order failed: {buy_resp.get('message', 'unknown')}", None

        buy_order_id = buy_resp.get("order_id", "")
        entry_price = float(buy_resp.get("price") or entry_price)

        sl_resp = place_futures_sl_order(
            access_token=access_token,
            instrument=instrument,
            direction="BUY" if direction == "LONG" else "SELL",
            lots=lots,
            sl_price=sl_price,
            paper=False,
        )
        sl_order_id = sl_resp.get("order_id", "")

    # --- Create FuturesPosition record ---
    from autotrade.futures_config import compute_required_margin as _cm
    margin_used = _cm(instrument, lots, entry_price)

    expiry_date = expiry_override or _get_near_expiry(instrument)

    pos = FuturesPosition.objects.create(
        user=user,
        strategy_name=signal.rationale[:100] if signal.rationale else "",
        instrument=instrument,
        instrument_key=ikey or "",
        expiry=expiry_date,
        direction=direction,
        lots=lots,
        lot_size=lot_size,
        quantity=quantity,
        entry_price=round(entry_price, 2),
        sl_price=round(sl_price, 2),
        target_price=round(target_price, 2),
        buy_order_id=buy_order_id,
        sl_order_id=sl_order_id,
        margin_used=round(margin_used, 2),
        status="OPEN",
        paper_trade=paper,
        notes=f"Signal conf={signal.confidence} | {signal.rationale[:200] if signal.rationale else ''}",
    )

    logger.info(
        "[FUTURES EXEC] %s %s %s @%.2f SL=%.2f T=%.2f lots=%d paper=%s pos_id=%d",
        user.username, direction, instrument, entry_price, sl_price, target_price,
        lots, paper, pos.id,
    )

    # Audit trail (PMS-compliant, non-blocking)
    try:
        from autotrade.services.futures_audit import write_audit_event
        write_audit_event(
            "OPENED", position=pos, price=entry_price,
            detail={"strategy": pos.strategy_name, "sl": sl_price,
                    "target": target_price, "paper": paper},
        )
    except Exception:
        pass

    # Copy position to marketplace subscribers (non-blocking — failures don't affect leader)
    deployment_id = (signal.meta or {}).get("deployment_id")
    if deployment_id:
        try:
            from autotrade.services.futures_copy import copy_to_subscribers
            n = copy_to_subscribers(pos, deployment_id=int(deployment_id))
            if n:
                logger.info("[FUTURES EXEC] Copied to %d subscribers for dep=%s", n, deployment_id)
        except Exception as _copy_exc:
            logger.warning("[FUTURES EXEC] Copy broadcast failed (non-fatal): %s", _copy_exc)

    mode = "paper" if paper else "LIVE"
    return True, f"{mode} {direction} {instrument} @{entry_price:.2f}", pos.id


def _resolve_instrument(signal) -> str:
    """Map a SignalResult to a futures instrument key."""
    # If signal has explicit futures instrument (set by futures strategies)
    meta = signal.meta or {}
    if meta.get("futures_instrument"):
        return meta["futures_instrument"]
    # Map from index
    index = (signal.index or "NIFTY").upper()
    return f"{index}_FUT"


def _default_sl(entry: float, direction: str, pct: float = 0.015) -> float:
    """Default SL: 1.5% from entry in opposing direction."""
    return round(entry * (1 - pct) if direction == "BUY" else entry * (1 + pct), 2)


def _default_target(entry: float, direction: str, pct: float = 0.025) -> float:
    """Default target: 2.5% from entry (R:R ≈ 1.67)."""
    return round(entry * (1 + pct) if direction == "BUY" else entry * (1 - pct), 2)


def _get_near_expiry(instrument: str):
    """Return the nearest expiry date from UpstoxInstrumentCache, or None."""
    try:
        from autotrade.models import UpstoxInstrumentCache
        base = instrument.replace("_FUT", "")
        rec = (
            UpstoxInstrumentCache.objects
            .filter(name=base, instrument_type="FUT", expiry__gte=date.today())
            .order_by("expiry")
            .first()
        )
        return rec.expiry if rec else None
    except Exception:
        return None


def _is_market_hours(instrument: str = "") -> bool:
    """Instrument-aware trading hours check.
    MCX trades until 11:30 PM; currency until 5 PM; equities/index until 3:30 PM.
    """
    if instrument:
        try:
            from autotrade.futures_config import is_instrument_trading_now
            return is_instrument_trading_now(instrument)
        except Exception:
            pass
    # Fallback: NSE hours
    import pytz
    now = timezone.now().astimezone(pytz.timezone("Asia/Kolkata"))
    if now.weekday() >= 5:
        return False
    h, m = now.hour, now.minute
    return (h == 9 and m >= 15) or (10 <= h <= 14) or (h == 15 and m <= 30)


def close_futures_position(pos, exit_reason: str = "MANUAL", exit_price: float = 0.0) -> bool:
    """
    Close a FuturesPosition at the given exit price (or live LTP if 0).
    Updates realized_pnl and profile daily_pnl.

    Returns True on success.
    """
    from autotrade.services.futures_orders import get_futures_ltp

    if pos.status != "OPEN":
        return False

    ltp = exit_price or get_futures_ltp(pos.instrument, instrument_key=pos.instrument_key)
    if not ltp:
        ltp = float(pos.entry_price)

    ltp = float(ltp)
    entry = float(pos.entry_price)
    diff = ltp - entry
    direction_mult = 1 if pos.direction == "LONG" else -1
    realized_pnl = round(diff * direction_mult * pos.quantity, 2)

    pos.exit_price = ltp
    pos.realized_pnl = realized_pnl
    pos.unrealized_pnl = 0
    pos.status = "CLOSED"
    pos.exit_reason = exit_reason
    pos.closed_at = timezone.now()
    pos.save(update_fields=[
        "exit_price", "realized_pnl", "unrealized_pnl",
        "status", "exit_reason", "closed_at"
    ])

    # Update profile daily P&L
    try:
        profile = pos.user.autotrade_profile
        profile.daily_pnl = float(profile.daily_pnl or 0) + realized_pnl
        profile.save(update_fields=["daily_pnl"])
    except Exception as exc:
        logger.warning("Could not update daily_pnl after futures close: %s", exc)

    logger.info(
        "[FUTURES CLOSE] pos=%d %s %s exit=%.2f pnl=%.2f reason=%s",
        pos.id, pos.user.username, pos.instrument, ltp, realized_pnl, exit_reason,
    )

    # Audit trail — CLOSED event
    try:
        from autotrade.services.futures_audit import write_audit_event
        write_audit_event(
            "CLOSED", position=pos, price=ltp,
            detail={"pnl": realized_pnl, "reason": exit_reason},
        )
    except Exception:
        pass

    # Sync-close all follower copy positions when leader closes
    if not pos.strategy_name.startswith("COPY:"):
        try:
            from autotrade.services.futures_copy import sync_copy_close
            sync_copy_close(pos)
        except Exception as _sync_exc:
            logger.warning("[FUTURES CLOSE] sync_copy_close failed (non-fatal): %s", _sync_exc)

    return True
