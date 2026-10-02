"""
Algo Engine — Celery task that runs every 5 min during market hours.
Checks all active DeployedAlgo records, evaluates entry conditions,
places orders via fast_orders, and monitors open trades for exit.
"""

import logging
import math
from celery import shared_task
from django.utils import timezone

logger = logging.getLogger(__name__)


def _is_market_hours() -> bool:
    import pytz

    now = timezone.now().astimezone(pytz.timezone("Asia/Kolkata"))
    if now.weekday() >= 5:
        return False
    h, m = now.hour, now.minute
    return (h == 9 and m >= 15) or (10 <= h <= 14) or (h == 15 and m <= 30)


def _now_ist():
    import pytz

    return timezone.now().astimezone(pytz.timezone("Asia/Kolkata"))


@shared_task(name="strategy.reset_algo_today_pnl")
def reset_algo_today_pnl():
    """Reset today_pnl to 0 at 9 AM each trading day."""
    from strategy.models import DeployedAlgo
    from django.utils import timezone

    updated = DeployedAlgo.objects.filter(status__in=["active", "paused"]).update(
        today_pnl=0, pnl_reset_date=timezone.now().date()
    )
    logger.info("[ALGO ENGINE] Reset today_pnl for %d deployments", updated)
    return updated


@shared_task(name="strategy.run_algo_engine", bind=True, max_retries=0)
def run_algo_engine(self):
    if not _is_market_hours():
        return "outside market hours"

    # Redis lock to prevent concurrent execution (Celery restart / overlap)
    from django.core.cache import cache
    LOCK_KEY = "lock:strategy:run_algo_engine"
    LOCK_TTL = 240  # 4 min — task runs every 5 min
    if cache.get(LOCK_KEY):
        logger.warning("[ALGO ENGINE] Lock held — previous run still executing, skipping")
        return "lock held, skipped"
    cache.set(LOCK_KEY, "1", LOCK_TTL)
    try:
        from strategy.models import DeployedAlgo

        active = list(
            DeployedAlgo.objects.filter(status="active").select_related("algo", "user")
        )
        processed = 0
        for deployment in active:
            try:
                _process_deployment(deployment)
                processed += 1
            except Exception as e:
                logger.error("[ALGO ENGINE] Error for %s: %s", deployment, e)

        # Also process user-built Strategy deployments (options)
        try:
            from strategy.deployment_engine import process_strategy_deployments
            strategy_count = process_strategy_deployments()
            processed += strategy_count
        except Exception as e:
            logger.error("[ALGO ENGINE] Strategy deployment error: %s", e)

        # Run futures strategy plugins (ORB, VWAP, Wyckoff, SmartMoney)
        futures_result = "futures runner: skipped"
        try:
            from strategy.futures_runner import run_all_futures_strategies
            futures_result = run_all_futures_strategies()
        except Exception as e:
            logger.error("[ALGO ENGINE] Futures runner error: %s", e)
        logger.info("[ALGO ENGINE] %s", futures_result)

        return f"processed {processed} deployments | {futures_result}"
    finally:
        cache.delete(LOCK_KEY)


def _process_deployment(deployment):
    from strategy.models import AlgoTrade

    today = timezone.now().date()

    # Check for existing open trade
    open_trade = AlgoTrade.objects.filter(
        deployed_algo=deployment, status="OPEN"
    ).first()
    if open_trade:
        _check_exit(open_trade, deployment)
        return

    # Max 1 trade per day per deployment
    if AlgoTrade.objects.filter(
        deployed_algo=deployment, entry_time__date=today
    ).exists():
        return

    signal = _get_entry_signal(deployment.algo)
    if not signal:
        logger.info(
            "[ALGO ENGINE] Skip %s (%s) — no entry signal (direction=None)",
            deployment.algo.slug if deployment.algo else "?",
            deployment.user.username,
        )
        return

    _place_algo_trade(deployment, signal)


def _get_cached_data(index: str) -> dict:
    try:
        from optionchain.data_cache import get as dc_get

        data = dc_get(index)
        if data:
            return data
    except Exception:
        pass
    try:
        from django.core.cache import cache

        data = cache.get(f"oc:{index.upper()}")
        if data:
            return data
    except Exception:
        pass
    return {}


def _get_entry_signal(algo) -> dict:
    index = algo.index
    cached = _get_cached_data(index)
    spot = float(cached.get("spot") or 0)
    vix = float(cached.get("vix") or 15.0)

    if spot < 100:
        return None

    step = {"NIFTY": 50, "SENSEX": 100}.get(index, 50)
    atm = int(round(spot / step) * step)
    dte = 3
    premium = max(30.0, (atm * vix / 100 * math.sqrt(dte / 365)) / 2.5)

    config = algo.config or {}
    sl_pct = config.get("sl_pct", 25) / 100
    tgt_pct = config.get("target_pct", 50) / 100
    sl = round(premium * (1 - sl_pct), 2)
    target = round(premium * (1 + tgt_pct), 2)

    if algo.algo_type == "combo":
        option_type = _combo_direction(cached, spot)
    elif algo.algo_type == "orb":
        option_type = _orb_direction(spot, cached)
    elif algo.algo_type == "signal":
        option_type = _signal_direction(index)
    elif algo.algo_type == "trend":
        option_type = _trend_direction(cached, spot)
    else:
        option_type = _combo_direction(cached, spot)

    if not option_type:
        return None

    return {
        "option_type": option_type,
        "spot": spot,
        "atm": atm,
        "premium": premium,
        "sl": sl,
        "target": target,
        "vix": vix,
    }


def _combo_direction(cached: dict, spot: float):
    pcr = float(cached.get("pcr") or 1.0)
    prev_close = float(cached.get("prev_close") or spot)
    pct_chg = (spot - prev_close) / prev_close * 100 if prev_close else 0
    if pct_chg > 0.2 and pcr < 0.95:
        return "CE"
    if pct_chg < -0.2 and pcr > 1.05:
        return "PE"
    return None


def _orb_direction(spot: float, cached: dict):
    now_ist = _now_ist()
    # Only fire ORB signal between 9:30 and 10:00
    if not (now_ist.hour == 9 and now_ist.minute >= 30) and not (
        now_ist.hour == 10 and now_ist.minute < 0
    ):
        if not (now_ist.hour == 9 and 30 <= now_ist.minute <= 59):
            return None
    prev_close = float(cached.get("prev_close") or spot)
    gap_pct = (spot - prev_close) / prev_close * 100 if prev_close else 0
    if gap_pct > 0.3:
        return "CE"
    if gap_pct < -0.3:
        return "PE"
    return None


def _signal_direction(index: str):
    try:
        from accounts.models import TradeSignal

        # IST trading day: ``__date`` is evaluated in TIME_ZONE, so the UTC
        # date would miss today's signals between 00:00 and 05:30 IST.
        today = timezone.localdate()
        sig = (
            TradeSignal.objects.filter(
                index=index,
                generated_at__date=today,
                direction__in=["CE", "PE"],
                confidence="HIGH",
                # Execution-adjacent: primary (TREND) source only; secondary
                # engines incl. NEWS are evidence, not execution authority.
                strategy_source="TREND",
            )
            .order_by("-generated_at")
            .first()
        )
        return sig.direction if sig else None
    except Exception:
        return None


def _trend_direction(cached: dict, spot: float):
    # Simple: use VIX + spot vs prev_close
    prev_close = float(cached.get("prev_close") or spot)
    vix = float(cached.get("vix") or 15.0)
    pct_chg = (spot - prev_close) / prev_close * 100 if prev_close else 0
    if vix < 18 and pct_chg > 0.3:
        return "CE"
    if vix < 18 and pct_chg < -0.3:
        return "PE"
    return None


def _place_algo_trade(deployment, signal: dict):
    from strategy.models import AlgoTrade
    from autotrade.services.instrument_lookup import get_instrument_key

    algo = deployment.algo
    lot_size = algo.lot_size
    lots = deployment.lots
    qty = lots * lot_size

    instrument_key, _ = get_instrument_key(
        algo.index, signal["atm"], signal["option_type"]
    )

    trade = AlgoTrade.objects.create(
        deployed_algo=deployment,
        index=algo.index,
        strike=signal["atm"],
        option_type=signal["option_type"],
        entry_price=signal["premium"],
        sl_price=signal["sl"],
        target_price=signal["target"],
        lots=lots,
        lot_size=lot_size,
        quantity=qty,
        paper_trade=(deployment.mode == "paper"),
        status="OPEN",
        notes=f"algo_engine | spot={signal['spot']} vix={signal['vix']}",
    )

    logger.info(
        "[ALGO ENGINE] %s %s %s %sCE/PE prem=%.2f sl=%.2f tgt=%.2f [%s]",
        deployment.user.username,
        algo.index,
        signal["atm"],
        signal["option_type"],
        signal["premium"],
        signal["sl"],
        signal["target"],
        deployment.mode,
    )

    if deployment.mode == "live" and instrument_key:
        try:
            from autotrade.models import AutoTradeProfile
            from autotrade.services.fast_orders import FastExecEngine
            import asyncio

            profile = AutoTradeProfile.objects.filter(user=deployment.user).first()
            if profile and profile.upstox_access_token:
                engine = FastExecEngine()
                result = asyncio.run(
                    engine.execute_for_user(
                        profile=profile,
                        instrument_key=instrument_key,
                        lot_size=lot_size,
                        index=algo.index,
                        strike=signal["atm"],
                        option_type=signal["option_type"],
                        entry_lo=signal["premium"],
                        sl_price=signal["sl"],
                        target_price=signal["target"],
                        confidence="HIGH",
                        signal_ref=f"algo:{algo.slug}",
                    )
                )
                if result and result.success:
                    trade.upstox_order_id = "submitted"
                    trade.save(update_fields=["upstox_order_id"])
                else:
                    logger.warning(
                        "[ALGO ENGINE] Live order rejected for %s: %s",
                        deployment.user.username,
                        result.skip_reason if result else "unknown",
                    )
            else:
                logger.warning(
                    "[ALGO ENGINE] No profile/token for %s, cannot place live order",
                    deployment.user.username,
                )
        except Exception as e:
            logger.error("[ALGO ENGINE] Live order failed: %s", e)


def _check_exit(trade, deployment):
    from strategy.models import AlgoTrade, AlgoDailyPnL

    now_ist = _now_ist()
    eod = now_ist.hour == 15 and now_ist.minute >= 28

    # Get current premium from cached option chain (actual LTP, not theoretical)
    cached = _get_cached_data(trade.index)
    spot = float(cached.get("spot") or 0)
    curr_prem = None
    chain = cached.get("chain") or {}
    strike_key = int(trade.strike)
    opt_type = str(trade.option_type).lower()
    if strike_key in chain:
        raw = chain[strike_key].get(opt_type, 0) or 0
        curr_prem = float(raw)
    if not curr_prem or curr_prem < 1.0:
        vix = float(cached.get("vix") or 15.0)
        step = {"NIFTY": 50, "SENSEX": 100}.get(trade.index, 50)
        atm = int(round(spot / step) * step) if spot > 100 else int(trade.strike)
        dte = max(0.5, 2)
        curr_prem = max(5.0, (atm * vix / 100 * math.sqrt(dte / 365)) / 2.5)

    entry = float(trade.entry_price)
    sl = float(trade.sl_price)
    tgt = float(trade.target_price)

    exit_reason = None
    exit_price = curr_prem

    if curr_prem <= sl:
        exit_reason = "SL"
        exit_price = sl
    elif curr_prem >= tgt:
        exit_reason = "TARGET"
        exit_price = tgt
    elif eod:
        exit_reason = "EOD"

    if not exit_reason:
        return

    pnl = round((exit_price - entry) * trade.quantity, 2)
    pnl_pct = round((exit_price - entry) / entry * 100, 2) if entry else 0

    trade.exit_price = exit_price
    trade.exit_time = timezone.now()
    trade.exit_reason = exit_reason
    trade.pnl = pnl
    trade.pnl_pct = pnl_pct
    trade.status = "CLOSED"
    trade.save()

    # Update deployment aggregates
    deployment.total_pnl = float(deployment.total_pnl) + pnl
    deployment.today_pnl = float(deployment.today_pnl) + pnl
    deployment.total_trades += 1
    if pnl > 0:
        deployment.wins += 1
    else:
        deployment.losses += 1
    deployment.save(
        update_fields=["total_pnl", "today_pnl", "total_trades", "wins", "losses"]
    )

    # Daily P&L record for calendar
    today = timezone.now().date()
    rec, _ = AlgoDailyPnL.objects.get_or_create(
        deployed_algo=deployment,
        date=today,
        defaults={"pnl": 0, "trades_count": 0, "win_count": 0, "loss_count": 0},
    )
    rec.pnl = float(rec.pnl) + pnl
    rec.trades_count += 1
    if pnl > 0:
        rec.win_count += 1
    else:
        rec.loss_count += 1
    rec.save()

    logger.info(
        "[ALGO ENGINE] Trade closed: %s %s%s pnl=%.2f (%s) [%s]",
        trade.index,
        trade.strike,
        trade.option_type,
        pnl,
        exit_reason,
        deployment.user.username,
    )
