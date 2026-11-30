"""
Strategy Deployment Engine — evaluates user-built Strategy conditions
and places trades through the same AlgoTrade / fast_orders pipeline.
Wired into strategy.run_algo_engine Celery task (~5 min market hours).
"""

import math
import logging
import json
from datetime import timedelta
from django.utils import timezone
from django.db.models import Q

logger = logging.getLogger(__name__)

try:
    from strategy.condition_engine import ConditionEngine
except ImportError:
    ConditionEngine = None


def _now_ist():
    import pytz
    return timezone.now().astimezone(pytz.timezone("Asia/Kolkata"))


def _estimate_premium(index: str, atm_strike: int) -> float:
    from django.core.cache import cache
    vix = cache.get("vix_value") or 15.0
    if isinstance(vix, str):
        vix = float(vix)
    dte = 3
    prem = max(30.0, (atm_strike * vix / 100 * math.sqrt(dte / 365)) / 2.5)
    return round(prem, 2)


def _get_option_chain(index: str) -> dict:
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


def _instrument_key(index: str, strike: int, opt_type: str):
    try:
        from autotrade.services.instrument_lookup import get_instrument_key
        return get_instrument_key(index, strike, opt_type)
    except Exception:
        return None, None


def process_strategy_deployments():
    """Called by run_algo_engine every 5 min during market hours."""
    from autotrade.models import StrategyDeployment
    from strategy.models import AlgoTrade

    deployments = StrategyDeployment.objects.filter(
        strategy__isnull=False,
        state__in=["WAITING", "RUNNING"],
    ).select_related("strategy", "user")

    processed = 0
    for dep in deployments:
        try:
            _process_one(dep)
            processed += 1
        except Exception as e:
            logger.error("[DEPLOY ENGINE] Error for %s: %s", dep, e)
            import traceback
            logger.error(traceback.format_exc())
    return processed


def _process_one(dep):
    from strategy.models import AlgoTrade, AlgoDailyPnL
    from autotrade.models import AutoTrade

    strategy = dep.strategy
    if not strategy:
        return

    today = timezone.now().date()
    index = dep.index or strategy.index_name

    # 1. Check for open AlgoTrade linked to this deployment
    existing_algo_trade = AlgoTrade.objects.filter(
        deployed_algo__isnull=True,
        notes__startswith=f"strategy:{dep.id}:",
        status="OPEN",
    ).first()

    # 2. Check for open AutoTrade linked to this strategy
    existing_auto_trade = AutoTrade.objects.filter(
        user=dep.user,
        status="OPEN",
        notes__contains=f"strategy:{strategy.id}",
    ).first()

    if existing_algo_trade or existing_auto_trade:
        # Check exit conditions
        _check_strategy_exit(dep, strategy, existing_algo_trade or existing_auto_trade)
        return

    # No NEW entry on a weekend / exchange holiday (exits above still run).
    from marketdata.holidays import closed_day_reason

    if closed_day_reason():
        return

    # 3. Max 1 trade per day per deployment
    trade_exists = (
        AlgoTrade.objects.filter(
            notes__startswith=f"strategy:{dep.id}:",
            entry_time__date=today,
        ).exists()
        or AutoTrade.objects.filter(
            user=dep.user,
            notes__contains=f"strategy:{strategy.id}",
            created_at__date=today,
        ).exists()
    )
    if trade_exists:
        return

    # 4. Check daily loss limit
    from autotrade.models import AutoTradeProfile
    profile = AutoTradeProfile.objects.filter(user=dep.user).first()
    if profile:
        daily_loss_limit = abs(float(profile.daily_loss_limit)) if profile.daily_loss_limit else 0
        if daily_loss_limit > 0 and float(profile.daily_pnl) <= -daily_loss_limit:
            logger.info("[DEPLOY ENGINE] %s daily loss limit hit", dep.user.username)
            return

    # 5. Evaluate entry conditions via ConditionEngine
    if not strategy.entry_conditions:
        logger.info("[DEPLOY ENGINE] %s has no entry conditions, skipping", strategy.name)
        return

    conditions = strategy.entry_conditions
    if isinstance(conditions, str):
        try:
            conditions = json.loads(conditions)
        except (json.JSONDecodeError, TypeError):
            conditions = []

    if not conditions:
        return

    if ConditionEngine is None:
        logger.warning("[DEPLOY ENGINE] ConditionEngine not available")
        return

    try:
        ce = ConditionEngine(index=index, timeframe=strategy.timeframe)
        passed, details = ce.evaluate_all(conditions)
    except Exception as e:
        logger.error("[DEPLOY ENGINE] ConditionEngine error for %s: %s", strategy.name, e)
        return

    if not passed:
        logger.debug("[DEPLOY ENGINE] Conditions NOT met for %s", strategy.name)
        return

    # 6. Compute trade parameters
    chain = _get_option_chain(index)
    spot = float(chain.get("spot") or 0)
    if spot < 100:
        spot = float(chain.get("ltp") or chain.get("underlying_price") or 0)
    if spot < 100:
        logger.warning("[DEPLOY ENGINE] No spot price for %s", index)
        return

    step = {"NIFTY": 50, "SENSEX": 100, "BANKNIFTY": 100}.get(index, 50)
    atm = int(round(spot / step) * step)

    option_type = "CE"
    # Determine direction from conditions
    pe_score = 0
    ce_score = 0
    for cond in conditions:
        if isinstance(cond, dict):
            s = json.dumps(cond).lower()
            if '"pe"' in s or '"put"' in s:
                pe_score += 2
            if '"bearish"' in s or '"bear"' in s or '"overbought"' in s:
                pe_score += 1
            if '"ce"' in s or '"call"' in s or '"bullish"' in s:
                ce_score += 2
            if '"oversold"' in s:
                ce_score += 1
    if pe_score > ce_score:
        option_type = "PE"

    premium = _estimate_premium(index, atm)

    sl_val = float(strategy.sl_value)
    if strategy.sl_type == "pct":
        sl_price = round(premium * (1 - sl_val / 100), 2)
    elif strategy.sl_type == "points":
        sl_price = max(5, premium - sl_val)
    else:
        sl_price = round(premium * 0.75, 2)

    target_rr = float(strategy.target_rr)
    target_price = round(premium + (premium - sl_price) * target_rr, 2)

    lots = max(1, strategy.lots or dep.multiplier or 1)
    try:
        from marketdata.models import get_index_config
        lot_size = get_index_config(index)["lot_size"]
    except Exception:
        lot_size = {"NIFTY": 65, "SENSEX": 20, "BANKNIFTY": 30}.get(index, 65)
    qty = lots * lot_size

    instrument_key, _ = _instrument_key(index, atm, option_type)

    # Event protection (shared gate; fails closed) — before any record or order
    from autotrade.services.buyer_protection import event_entry_gate

    _ev_ok, _ev_reason = event_entry_gate()
    if not _ev_ok:
        logger.warning("[DEPLOY ENGINE] %s entry blocked: %s", dep.user.username, _ev_reason)
        return

    # 7. Create AlgoTrade record
    notes = f"strategy:{dep.id}:{strategy.id}"
    trade = AlgoTrade.objects.create(
        index=index,
        strike=atm,
        option_type=option_type,
        entry_price=premium,
        sl_price=sl_price,
        target_price=target_price,
        lots=lots,
        lot_size=lot_size,
        quantity=qty,
        paper_trade=dep.paper_mode,
        status="OPEN",
        notes=notes,
    )

    logger.info(
        "[DEPLOY ENGINE] %s %s %s %s prem=%.2f sl=%.2f tgt=%.2f [%s]",
        dep.user.username,
        index,
        atm,
        option_type,
        premium,
        sl_price,
        target_price,
        "PAPER" if dep.paper_mode else "LIVE",
    )

    # 8. Live order via fast_orders (per-user, not all users)
    if not dep.paper_mode and instrument_key:
        try:
            from autotrade.services.fast_orders import FastExecEngine
            import asyncio

            profile = AutoTradeProfile.objects.filter(user=dep.user).first()

            # Same live-readiness gate as every other execution path
            # (subscription active, risk agreement, broker token, kill
            # switch) — FastExec has trading gates but not this one.
            if profile:
                from autotrade.services.live_readiness import (
                    live_readiness, notify_not_ready,
                )

                _ready, _issues = live_readiness(dep.user, profile)
                if not _ready:
                    notify_not_ready(dep.user, _issues, context="strategy deployment")
                    logger.info(
                        "[DEPLOY ENGINE] live order blocked for %s: %s",
                        dep.user.username, "; ".join(i["code"] for i in _issues),
                    )
                    profile = None  # falls through to the skip branch below

            if profile and profile.upstox_access_token:
                engine = FastExecEngine()
                result = asyncio.run(
                    engine.execute_for_user(
                        profile=profile,
                        instrument_key=instrument_key,
                        lot_size=lot_size,
                        index=index,
                        strike=atm,
                        option_type=option_type,
                        entry_lo=premium,
                        sl_price=sl_price,
                        target_price=target_price,
                        confidence="HIGH",
                        signal_ref=f"strategy:{strategy.id}",
                    )
                )
                if result and result.success:
                    trade.upstox_order_id = "submitted"
                    trade.save(update_fields=["upstox_order_id"])
                else:
                    logger.warning(
                        "[DEPLOY ENGINE] Live order rejected for %s: %s",
                        dep.user.username,
                        result.skip_reason if result else "unknown",
                    )
            else:
                logger.warning(
                    "[DEPLOY ENGINE] No profile/token for %s, skipping live order",
                    dep.user.username,
                )
        except Exception as e:
            logger.error("[DEPLOY ENGINE] Live order failed: %s", e)

    # 9. Also create an AutoTrade paper record for simulator visibility
    try:
        AutoTrade.objects.create(
            user=dep.user,
            index=index,
            strike=atm,
            option_type=option_type,
            lots=lots,
            lot_size=lot_size,
            quantity=qty,
            entry_price=premium,
            sl_price=sl_price,
            target_price=target_price,
            paper_trade=True,
            status="OPEN",
            notes=f"strategy:{strategy.id} | deployed auto",
        )
    except Exception:
        pass


def _check_strategy_exit(dep, strategy, trade):
    """Check exit conditions for an open strategy trade."""
    from strategy.models import AlgoTrade

    now_ist = _now_ist()
    eod = now_ist.hour == 15 and now_ist.minute >= 28

    # Get live premium from option chain; fall back to BS estimate
    chain = _get_option_chain(dep.index)
    chain_data = chain.get("chain") or {}
    strike_key = int(trade.strike)
    opt_type = str(trade.option_type).lower() if hasattr(trade, 'option_type') else "ce"
    curr_prem = None
    if strike_key in chain_data:
        raw = chain_data[strike_key].get(opt_type, 0) or 0
        curr_prem = float(raw)
    premium = curr_prem if (curr_prem and curr_prem >= 1.0) else _estimate_premium(dep.index, trade.strike)
    entry = float(trade.entry_price)
    sl = float(trade.sl_price)
    tgt = float(trade.target_price)

    exit_reason = None
    exit_price = premium

    if premium <= sl:
        exit_reason = "SL"
        exit_price = sl
    elif premium >= tgt:
        exit_reason = "TARGET"
        exit_price = tgt
    elif eod:
        exit_reason = "EOD"

    # Also check exit_conditions if defined
    if not exit_reason and strategy.exit_conditions and ConditionEngine:
        try:
            conditions = strategy.exit_conditions
            if isinstance(conditions, str):
                conditions = json.loads(conditions)
            ce = ConditionEngine(index=dep.index, timeframe=strategy.timeframe)
            passed, _ = ce.evaluate_all(conditions)
            if passed:
                exit_reason = "CONDITION"
        except Exception:
            pass

    if not exit_reason:
        return

    pnl = round((exit_price - entry) * trade.quantity, 2)
    pnl_pct = round((exit_price - entry) / entry * 100, 2) if entry else 0

    # Close AlgoTrade
    if isinstance(trade, AlgoTrade):
        trade.exit_price = exit_price
        trade.exit_time = timezone.now()
        trade.exit_reason = exit_reason
        trade.pnl = pnl
        trade.pnl_pct = pnl_pct
        trade.status = "CLOSED"
        trade.save()

    # Close AutoTrade if exists
    from autotrade.models import AutoTrade
    auto_trade = AutoTrade.objects.filter(
        user=dep.user,
        status="OPEN",
        notes__contains=f"strategy:{strategy.id}",
    ).first()
    if auto_trade:
        auto_trade.exit_price = exit_price
        auto_trade.pnl = pnl
        auto_trade.status = "CLOSED"
        auto_trade.exit_reason = exit_reason
        auto_trade.closed_at = timezone.now()
        auto_trade.apply_net_pnl()
        auto_trade.save()

    logger.info(
        "[DEPLOY ENGINE] Trade closed: %s %s%s pnl=%.2f (%s) [%s]",
        trade.index,
        trade.strike,
        trade.option_type,
        pnl,
        exit_reason,
        dep.user.username,
    )
