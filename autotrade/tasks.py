"""
AutoTrade Celery tasks.

execute_auto_trade   — called by signal engine; fans out to all enabled users
monitor_positions    — runs every 60s; checks SL/target for paper + live trades
refresh_instruments  — runs daily at 8:45 AM; refreshes Upstox instrument cache
eod_close_all        — runs at 3:28 PM; closes any open positions before market close
"""
import logging
from celery import shared_task
from django.utils import timezone

logger = logging.getLogger(__name__)


# ── Market hours guard ────────────────────────────────────────────────────────

def _is_market_hours() -> bool:
    import pytz
    now = timezone.now().astimezone(pytz.timezone("Asia/Kolkata"))
    if now.weekday() >= 5:
        return False
    h, m = now.hour, now.minute
    return (h == 9 and m >= 15) or (10 <= h <= 14) or (h == 15 and m <= 30)


# ── Signal fan-out ────────────────────────────────────────────────────────────

@shared_task(name="autotrade.execute_auto_trade", bind=True, max_retries=0)
def execute_auto_trade(self, index: str, strike: int, option_type: str,
                       entry_price: float, sl_price: float, target_price: float,
                       confidence: str = "HIGH", signal_ref: str = "",
                       entry_lo: float = None, entry_hi: float = None):
    """
    Called by the signal engine whenever a new signal fires.
    Uses fast async engine (aiohttp, parallel fan-out) instead of blocking requests.
    Also arms the WebSocket price trigger for instant entry on zone touch.
    """
    import time
    t0 = time.perf_counter()

    _entry_lo = entry_lo or entry_price
    _entry_hi = entry_hi or round(entry_price * 1.03, 2)

    # ── Fast async execution path ─────────────────────────────────────────────
    try:
        from .services.fast_orders import run_fast_execute
        results = run_fast_execute(
            index=index,
            strike=strike,
            option_type=option_type,
            entry_lo=_entry_lo,
            sl_price=sl_price,
            target_price=target_price,
            confidence=confidence,
            signal_ref=signal_ref,
        )
        executed = sum(1 for r in results if r.success)
        skipped  = [r.skip_reason for r in results if r.skip_reason]
        ms = (time.perf_counter() - t0) * 1000
        logger.info("[FAST] %s %s%s fan-out → %d executed, %d skipped in %.1fms",
                    index, strike, option_type, executed, len(skipped), ms)
        if skipped:
            logger.debug("[FAST] Skip reasons: %s", skipped)
    except Exception as exc:
        logger.error("Fast execute failed, falling back to legacy: %s", exc)
        _legacy_execute(index, strike, option_type, entry_price, sl_price,
                        target_price, confidence, signal_ref)
        executed = -1

    # ── Arm WebSocket trigger for zone-touch entry ────────────────────────────
    try:
        from .services.instrument_lookup import get_instrument_key
        instrument_key, _ = get_instrument_key(index, strike, option_type)
        if instrument_key:
            from .services.ws_trigger import arm_trigger
            armed = arm_trigger(
                index=index, strike=strike, option_type=option_type,
                instrument_key=instrument_key,
                entry_lo=_entry_lo, entry_hi=_entry_hi,
                sl_price=sl_price, target_price=target_price,
                confidence=confidence, signal_ref=signal_ref,
            )
            if armed:
                logger.info("[WS-TRIGGER] Armed for %s %s%s zone %.2f-%.2f",
                            index, strike, option_type, _entry_lo, _entry_hi)
    except Exception as e:
        logger.warning("WS trigger arm failed (non-critical): %s", e)

    return executed


def _legacy_execute(index, strike, option_type, entry_price, sl_price,
                    target_price, confidence, signal_ref):
    """Fallback to original blocking execution if fast engine fails."""
    from .models import AutoTradeProfile
    from .services.instrument_lookup import get_instrument_key

    instrument_key, lot_size = get_instrument_key(index, strike, option_type)
    if not instrument_key:
        from .services.instrument_lookup import refresh_instruments
        refresh_instruments()
        instrument_key, lot_size = get_instrument_key(index, strike, option_type)

    for profile in AutoTradeProfile.objects.filter(enabled=True).select_related("user"):
        try:
            _execute_for_user(profile, instrument_key, lot_size, index, strike,
                              option_type, entry_price, sl_price, target_price,
                              confidence, signal_ref)
        except Exception as exc:
            logger.error("Legacy execute failed for %s: %s", profile.user.username, exc)


def _execute_for_user(profile, instrument_key, lot_size,
                      index, strike, option_type,
                      entry_price, sl_price, target_price,
                      confidence, signal_ref):
    from .models import AutoTrade
    from django.utils import timezone

    user = profile.user

    # ── Risk checks ──────────────────────────────────────────────────────────
    if not profile.within_loss_limit():
        logger.info("%s: daily loss limit hit, skip", user.username)
        return

    open_count = AutoTrade.objects.filter(user=user, status="OPEN").count()
    if open_count >= profile.max_open_trades:
        logger.info("%s: max open trades (%d) reached", user.username, profile.max_open_trades)
        return

    if index.upper() not in profile.index_list():
        return

    if profile.min_confidence == "HIGH" and confidence.upper() != "HIGH":
        return

    qty = profile.lots_per_trade * lot_size
    is_paper = profile.paper_mode

    # ── Paper trade (no real orders) ─────────────────────────────────────────
    if is_paper:
        cost = round(float(entry_price) * qty, 2)
        vbal = float(profile.virtual_balance)
        if vbal < cost:
            logger.info("%s: insufficient virtual balance (%.0f < %.0f), skip", user.username, vbal, cost)
            return
        AutoTrade.objects.create(
            user=user, index=index, strike=strike, option_type=option_type,
            instrument_token=instrument_key or "",
            lots=profile.lots_per_trade, lot_size=lot_size, quantity=qty,
            entry_price=entry_price, sl_price=sl_price, target_price=target_price,
            status="OPEN", paper_trade=True, signal_ref=signal_ref,
            notes="Paper trade — simulated, no real order placed",
        )
        profile.virtual_balance = round(vbal - cost, 2)
        profile.save(update_fields=["virtual_balance"])
        logger.info("%s: PAPER trade opened %s %s %s — virtual balance ₹%.0f", user.username, index, strike, option_type, float(profile.virtual_balance))
        return

    # ── Live trade ───────────────────────────────────────────────────────────
    if not instrument_key:
        AutoTrade.objects.create(
            user=user, index=index, strike=strike, option_type=option_type,
            lots=profile.lots_per_trade, lot_size=lot_size, quantity=qty,
            entry_price=entry_price, sl_price=sl_price, target_price=target_price,
            status="FAILED", paper_trade=False,
            notes="No Upstox instrument key found for this strike/expiry",
        )
        return

    if not profile.upstox_access_token:
        logger.warning("%s: no Upstox token — cannot place live order", user.username)
        return

    from .services.upstox_orders import UpstoxOrderService
    svc = UpstoxOrderService(profile.upstox_access_token)

    # Margin check
    available = svc.get_available_margin()
    required  = float(entry_price) * qty * 1.25
    if available < required:
        AutoTrade.objects.create(
            user=user, index=index, strike=strike, option_type=option_type,
            lots=profile.lots_per_trade, lot_size=lot_size, quantity=qty,
            entry_price=entry_price, sl_price=sl_price, target_price=target_price,
            status="FAILED", paper_trade=False,
            notes=f"Insufficient margin: available ₹{available:.0f}, need ₹{required:.0f}",
        )
        return

    # Place BUY order
    buy_result = svc.place_market_buy(instrument_key, qty)
    if buy_result.get("status") != "success":
        err = buy_result.get("errors") or buy_result.get("message", "Unknown error")
        AutoTrade.objects.create(
            user=user, index=index, strike=strike, option_type=option_type,
            lots=profile.lots_per_trade, lot_size=lot_size, quantity=qty,
            entry_price=entry_price, sl_price=sl_price, target_price=target_price,
            status="FAILED", paper_trade=False, notes=str(err)[:500],
        )
        return

    buy_order_id = buy_result["data"]["order_id"]
    # t1_price = midpoint between entry and target (50% R:R point for partial booking)
    _t1 = round((float(entry_price) + float(target_price)) / 2, 2)
    trade = AutoTrade.objects.create(
        user=user, index=index, strike=strike, option_type=option_type,
        instrument_token=instrument_key,
        lots=profile.lots_per_trade, lot_size=lot_size, quantity=qty,
        buy_order_id=buy_order_id,
        entry_price=entry_price, sl_price=sl_price, target_price=target_price,
        t1_price=_t1,
        status="OPEN", paper_trade=False, signal_ref=signal_ref,
    )

    # Place SL order (limit = 3% below trigger so it fills)
    sl_limit = round(float(sl_price) * 0.97, 2)
    sl_result = svc.place_sl_sell(instrument_key, qty, float(sl_price), sl_limit)
    if sl_result.get("status") == "success":
        trade.sl_order_id = sl_result["data"]["order_id"]
        trade.save(update_fields=["sl_order_id"])
    else:
        trade.notes = f"SL order failed: {sl_result.get('message','')}"
        trade.save(update_fields=["notes"])

    logger.info("%s: LIVE trade opened %s %s %s, order=%s", user.username, index, strike, option_type, buy_order_id)


# ── Position monitor (every 60s) ─────────────────────────────────────────────

@shared_task(name="autotrade.monitor_positions")
def monitor_positions():
    """
    Checks open paper trades against LTP from option chain cache.
    For live trades, Upstox SL order handles SL; we only monitor target.
    """
    if not _is_market_hours():
        return "outside market hours"

    from .models import AutoTrade
    open_trades = AutoTrade.objects.filter(status="OPEN").select_related("user__autotrade_profile")

    closed = 0
    for trade in open_trades:
        try:
            _check_trade(trade)
            closed += 1 if trade.status == "CLOSED" else 0
        except Exception as exc:
            logger.error("Monitor error trade %d: %s", trade.id, exc)

    return f"checked {open_trades.count()} trades, closed {closed}"


def _check_trade(trade):
    ltp = None

    if trade.paper_trade:
        ltp = _ltp_from_cache(trade.index, trade.strike, trade.option_type)
    else:
        try:
            profile = trade.user.autotrade_profile
            if not profile.upstox_access_token:
                return
            from .services.upstox_orders import UpstoxOrderService
            svc = UpstoxOrderService(profile.upstox_access_token)
            ltp = svc.get_ltp(trade.instrument_token)
        except Exception:
            return

    if not ltp:
        return

    ltp   = float(ltp)
    sl    = float(trade.trailing_sl_price or trade.sl_price)
    tgt   = float(trade.target_price)
    entry = float(trade.entry_price)
    t1    = float(trade.t1_price or tgt)  # T1 = first target; tgt is T2

    # ── Partial booking at T1 (50% exit, SL trails to cost) ──────────
    if not trade.half_exited and ltp >= t1:
        half_qty = trade.quantity // 2
        if half_qty > 0:
            trade.half_exited = True
            # Trail SL to cost + 5% buffer so the second half is risk-free
            trail_sl = round(entry * 1.05, 2)
            trade.trailing_sl_price = trail_sl
            trade.pnl = round(float(trade.pnl) + (ltp - entry) * half_qty, 2)
            trade.notes = (trade.notes or "") + f" | T1 HIT @{ltp:.1f}: booked {half_qty} lots, trail SL→{trail_sl:.1f}"
            trade.save(update_fields=["half_exited", "trailing_sl_price", "pnl", "notes"])
            logger.info("Trade %d — T1 partial exit: %d lots at ₹%.1f, trail SL→%.1f",
                        trade.id, half_qty, ltp, trail_sl)

        # Check if remaining half hits T2
        if ltp >= tgt:
            _close_trade(trade, ltp, "TARGET")
        return

    # ── T2 full exit ──────────────────────────────────────────────────
    if ltp >= tgt:
        _close_trade(trade, ltp, "TARGET")
        return

    # ── SL / trailing SL ─────────────────────────────────────────────
    # For paper trades check SL directly; for live trades Upstox SL order handles it
    # but we also enforce trailing SL (which is updated above, not on Upstox)
    active_sl = float(trade.trailing_sl_price or trade.sl_price)
    if trade.paper_trade and ltp <= active_sl:
        reason = "TRAIL_SL" if trade.trailing_sl_price else "SL"
        _close_trade(trade, ltp, reason)
    elif not trade.paper_trade and trade.trailing_sl_price and ltp <= float(trade.trailing_sl_price):
        # Live trade: trailing SL breached — place market sell
        try:
            profile = trade.user.autotrade_profile
            from .services.upstox_orders import UpstoxOrderService
            svc = UpstoxOrderService(profile.upstox_access_token)
            if trade.sl_order_id:
                svc.cancel_order(trade.sl_order_id)
            svc.place_market_sell(trade.instrument_token, trade.quantity // 2 if trade.half_exited else trade.quantity)
            _close_trade(trade, ltp, "TRAIL_SL")
        except Exception as exc:
            logger.error("Trail SL live exit failed for trade %d: %s", trade.id, exc)


def _close_trade(trade, exit_price: float, reason: str):
    pnl = round((exit_price - float(trade.entry_price)) * trade.quantity, 2)
    trade.status      = "CLOSED"
    trade.exit_price  = exit_price
    trade.exit_reason = reason
    trade.pnl         = pnl
    trade.closed_at   = timezone.now()
    trade.save()

    try:
        profile = trade.user.autotrade_profile
        profile.daily_pnl = float(profile.daily_pnl) + pnl
        if trade.paper_trade:
            # Return original capital + P&L to virtual balance
            cost = float(trade.entry_price) * trade.quantity
            profile.virtual_balance = round(float(profile.virtual_balance) + cost + pnl, 2)
            profile.save(update_fields=["daily_pnl", "virtual_balance"])
        else:
            profile.save(update_fields=["daily_pnl"])
    except Exception:
        pass

    logger.info("Trade %d closed: %s exit=%.2f pnl=%.2f", trade.id, reason, exit_price, pnl)


def _ltp_from_cache(index: str, strike: int, option_type: str):
    try:
        from django.core.cache import cache
        cached = cache.get(f"oc:{index.upper()}")
        if not cached:
            return None
        chain = cached.get("chain") or []
        if isinstance(chain, list):
            for row in chain:
                if row.get("strikePrice") == strike:
                    opt = row.get(option_type) or {}
                    return opt.get("lastPrice") or opt.get("last")
    except Exception:
        pass
    return None


# ── EOD close all open paper trades ──────────────────────────────────────────

@shared_task(name="autotrade.eod_close_all")
def eod_close_all():
    from .models import AutoTrade
    open_trades = AutoTrade.objects.filter(status="OPEN", paper_trade=True)
    closed = 0
    for trade in open_trades:
        ltp = _ltp_from_cache(trade.index, trade.strike, trade.option_type)
        if ltp:
            _close_trade(trade, float(ltp), "EOD")
            closed += 1
        else:
            trade.status     = "CANCELLED"
            trade.notes      = "EOD close — no LTP available"
            trade.closed_at  = timezone.now()
            trade.save()

    # Close live positions via Upstox market sell
    live_trades = AutoTrade.objects.filter(status="OPEN", paper_trade=False)
    for trade in live_trades:
        try:
            profile = trade.user.autotrade_profile
            from .services.upstox_orders import UpstoxOrderService
            svc = UpstoxOrderService(profile.upstox_access_token)
            if trade.sl_order_id:
                svc.cancel_order(trade.sl_order_id)
            ltp_data = svc.place_market_sell(trade.instrument_token, trade.quantity)
            ltp = svc.get_ltp(trade.instrument_token) or float(trade.entry_price)
            _close_trade(trade, ltp, "EOD")
        except Exception as exc:
            logger.error("EOD close live trade %d: %s", trade.id, exc)

    return f"EOD closed {closed} paper + {live_trades.count()} live trades"


# ── Daily instrument refresh ──────────────────────────────────────────────────

@shared_task(name="autotrade.refresh_instruments")
def refresh_instruments():
    from .services.instrument_lookup import refresh_instruments as _refresh
    count = _refresh()
    return f"Instrument cache refreshed: {count} records"


# ── Strategy deployment respect (PAUSED/STOPPED gate) ─────────────────────────
# fast_orders.py checks AutoTradeProfile.enabled — we also need to gate on
# StrategyDeployment.state so PAUSED/STOPPED strategies skip execution.
# This helper is called inside fast_orders.run_fast_execute per-user gate.

def deployment_allows_trade(user_id, index):
    """Return True if at least one RUNNING/WAITING deployment exists for this user+index."""
    try:
        from .models import StrategyDeployment
        return StrategyDeployment.objects.filter(
            user_id=user_id, index__iexact=index, state__in=['RUNNING', 'WAITING']
        ).exists()
    except Exception:
        return True  # if no deployments at all, let legacy behaviour decide


# ── Auto-resume PAUSED deployments when paused_until date passes ───────────────

@shared_task(name="autotrade.auto_resume_paused")
def auto_resume_paused():
    from .models import StrategyDeployment
    from django.utils import timezone
    today = timezone.now().date()
    resumed = 0
    for dep in StrategyDeployment.objects.filter(state='PAUSED'):
        if dep.paused_until and dep.paused_until <= today:
            dep.state = 'WAITING'
            dep.paused_at = None
            dep.paused_until = None
            dep.save(update_fields=['state', 'paused_at', 'paused_until'])
            resumed += 1
    return f"Auto-resumed {resumed} deployments"


# ── Daily P&L snapshot for all users ──────────────────────────────────────────

@shared_task(name="autotrade.daily_pnl_snapshot")
def daily_pnl_snapshot():
    from django.contrib.auth.models import User
    from .analytics import compute_daily_snapshot
    from django.utils import timezone
    today = timezone.now().date()
    count = 0
    for user in User.objects.filter(auto_trades__isnull=False).distinct():
        for paper_mode in [True, False]:
            compute_daily_snapshot(user, date=today, paper_mode=paper_mode)
            count += 1
    return f"Daily P&L snapshots written for {count} user/mode combos"


# ── Refresh live margin for all connected LIVE profiles ───────────────────────

@shared_task(name="autotrade.refresh_live_margins")
def refresh_live_margins():
    from .models import AutoTradeProfile
    from django.utils import timezone
    updated = 0
    for profile in AutoTradeProfile.objects.filter(paper_mode=False, enabled=True).exclude(upstox_access_token=''):
        try:
            from .services.upstox_orders import UpstoxOrderService
            svc = UpstoxOrderService(profile.upstox_access_token)
            margin = svc.get_available_margin()
            if margin is not None:
                profile.margin_available    = margin
                profile.margin_refreshed_at = timezone.now()
                profile.save(update_fields=['margin_available', 'margin_refreshed_at'])
                updated += 1
        except Exception as exc:
            logger.warning("Margin refresh failed for %s: %s", profile.user.username, exc)
    return f"Margin refreshed for {updated} live profiles"
