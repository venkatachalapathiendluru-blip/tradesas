"""
strategy/futures_runner.py

Futures Strategy Plugin Runner.

Bridges the gap between BaseStrategy plugins (ORB, VWAP, Wyckoff, SmartMoney)
and the FuturesExecutor. Called every 5 minutes by run_algo_engine.

Execution flow:
    1. Load all StrategyDeployment records with strategy_type in
       (FUTURES_L, FUTURES_S, CUSTOM) and state in (WAITING, RUNNING).
    2. For each deployment, resolve the assigned strategy plugin from
       the strategy_plugin field (e.g. "orb", "vwap_cross", "wyckoff").
    3. Build market_data dict: spot, VIX, PCR, VPIE, MSE, 5m candles.
    4. Call plugin.generate_signal(market_data) → SignalResult.
    5. If actionable: call futures_executor.execute_futures_signal().
    6. Update deployment state: WAITING → RUNNING (position opened),
       RUNNING → check open position for exit.

Design:
    - No strategy plugin imports Django models.
    - Runner owns all DB I/O.
    - Plugins are pure computation (market_data in → SignalResult out).
"""

from __future__ import annotations

import logging
from typing import Optional

from django.utils import timezone

logger = logging.getLogger(__name__)

# Map of plugin_name → BaseStrategy class
# Populated lazily from strategy.base.registry on first call
_PLUGIN_CACHE: dict = {}


def _load_plugins() -> dict:
    """Load and cache all registered BaseStrategy plugins."""
    global _PLUGIN_CACHE
    if _PLUGIN_CACHE:
        return _PLUGIN_CACHE

    try:
        # Force plugin auto-discovery by importing the plugins package
        import strategy.plugins.orb          # noqa: F401
        import strategy.plugins.vwap_cross   # noqa: F401
        import strategy.plugins.wyckoff      # noqa: F401
        import strategy.plugins.smart_money  # noqa: F401
        import strategy.plugins.option_buying  # noqa: F401

        from strategy.base import registry
        _PLUGIN_CACHE = {
            name.lower().replace(" ", "_"): cls()
            for name, cls in registry._strategies.items()
        }
        logger.info("[FUTURES RUNNER] Loaded plugins: %s", list(_PLUGIN_CACHE.keys()))
    except Exception as exc:
        logger.error("[FUTURES RUNNER] Plugin load failed: %s", exc)

    return _PLUGIN_CACHE


def run_all_futures_strategies() -> str:
    """
    Entry point called by strategy.run_algo_engine every 5 min.
    Returns status string.
    """
    from autotrade.models import StrategyDeployment

    plugins = _load_plugins()
    if not plugins:
        return "no strategy plugins loaded"

    deployments = list(
        StrategyDeployment.objects.filter(
            strategy_type__in=["FUTURES_L", "FUTURES_S", "CUSTOM"],
            state__in=["WAITING", "RUNNING"],
        ).select_related("user__autotrade_profile")
    )

    if not deployments:
        return "no active futures strategy deployments"

    executed = 0
    skipped = 0

    for dep in deployments:
        try:
            result = _process_deployment(dep, plugins)
            if result:
                executed += 1
            else:
                skipped += 1
        except Exception as exc:
            logger.error("[FUTURES RUNNER] Error for deployment %d: %s", dep.id, exc)

    return f"futures strategies: {executed} executed, {skipped} skipped"


def _process_deployment(dep, plugins: dict) -> bool:
    """Process a single StrategyDeployment. Returns True if a trade was placed."""
    from autotrade.models import FuturesPosition, AutoTradeProfile

    user = dep.user
    try:
        profile = user.autotrade_profile
    except AutoTradeProfile.DoesNotExist:
        return False

    if not profile.futures_enabled:
        return False

    # Check if there's already an open position for this deployment
    open_pos = FuturesPosition.objects.filter(
        user=user, status="OPEN",
        strategy_name__startswith=f"dep:{dep.id}:"
    ).first()

    if open_pos:
        # Position is open — check if it should be closed by strategy exit rules
        _check_strategy_exit(dep, open_pos, plugins)
        return False

    # Resolve plugin
    plugin_name = _resolve_plugin_name(dep)
    plugin = plugins.get(plugin_name)
    if not plugin:
        logger.debug(
            "[FUTURES RUNNER] Plugin '%s' not found for deployment %d (available: %s)",
            plugin_name, dep.id, list(plugins.keys())
        )
        return False

    # Build market data
    index = dep.index or "NIFTY"
    instrument = getattr(dep, "futures_instrument", None) or f"{index}_FUT"
    market_data = _build_market_data(index, instrument)
    if not market_data.get("spot"):
        return False

    # Run the strategy plugin
    try:
        signal = plugin.generate_signal(market_data)
    except Exception as exc:
        logger.error("[FUTURES RUNNER] Plugin %s error: %s", plugin_name, exc)
        return False

    if not signal.is_actionable:
        return False

    # Validate entry
    try:
        if not plugin.validate_entry(signal, market_data):
            return False
    except Exception:
        pass  # validate_entry is optional

    # Override signal index with deployment index
    signal.index = index
    signal.meta = signal.meta or {}
    signal.meta["futures_instrument"] = instrument
    signal.meta["deployment_id"] = dep.id

    # Inject deployment ID into strategy_name for tracking
    original_rationale = signal.rationale or plugin_name
    signal.rationale = f"dep:{dep.id}:{original_rationale}"[:100]

    # Execute via futures executor
    from autotrade.services.futures_executor import execute_futures_signal
    lots = getattr(dep, "futures_lots", None) or profile.futures_lots or dep.multiplier or 1

    success, msg, pos_id = execute_futures_signal(signal, user, profile, override_lots=lots)

    if success:
        dep.state = "RUNNING"
        dep.save(update_fields=["state"])
        logger.info(
            "[FUTURES RUNNER] dep=%d plugin=%s → pos=%s msg=%s",
            dep.id, plugin_name, pos_id, msg,
        )
        return True

    logger.debug("[FUTURES RUNNER] dep=%d not executed: %s", dep.id, msg)
    return False


def _check_strategy_exit(dep, pos, plugins: dict) -> None:
    """Ask the plugin if the open position should be exited."""
    from autotrade.services.futures_orders import get_futures_ltp
    from autotrade.services.futures_executor import close_futures_position

    plugin_name = _resolve_plugin_name(dep)
    plugin = plugins.get(plugin_name)
    if not plugin:
        return

    ltp = get_futures_ltp(pos.instrument, instrument_key=pos.instrument_key or "")
    if not ltp:
        return

    position_dict = {
        "instrument": pos.instrument,
        "direction": pos.direction,
        "entry_price": float(pos.entry_price),
        "current_ltp": ltp,
        "unrealized_pnl": float(pos.unrealized_pnl),
        "vpie": _get_vpie(dep.index or "NIFTY"),
    }

    try:
        exit_rules = plugin.get_exit_rules(position_dict)
    except Exception:
        return

    if exit_rules.get("exit_now"):
        reason = exit_rules.get("exit_reason", "STRATEGY_EXIT")
        close_futures_position(pos, exit_reason=reason[:16], exit_price=float(ltp))
        dep.state = "WAITING"
        dep.save(update_fields=["state"])
        logger.info("[FUTURES RUNNER] Strategy exit dep=%d pos=%d reason=%s", dep.id, pos.id, reason)


def _resolve_plugin_name(dep) -> str:
    """
    Determine which plugin to use for a deployment.

    Priority:
    1. dep.strategy_plugin field (explicit)
    2. dep.name prefix (e.g. "ORB|NIFTY_FUT" → "orb")
    3. dep.strategy_type: FUTURES_L → "opening_range_breakout" (default long plugin)
                          FUTURES_S → "smart_money" (default short plugin)
    """
    # 1. Explicit plugin field
    plugin = getattr(dep, "strategy_plugin", "") or ""
    if plugin:
        return plugin.lower().replace(" ", "_")

    # 2. Name prefix
    name = (dep.name or "").split("|")[0].strip().lower().replace(" ", "_")
    if name in ("orb", "opening_range_breakout", "vwap_cross", "wyckoff", "smart_money"):
        return name

    # 3. Default by strategy type
    if dep.strategy_type == "FUTURES_S":
        return "smart_money"
    return "opening_range_breakout"  # safe default for FUTURES_L, CUSTOM


def _build_market_data(index: str, instrument: str) -> dict:
    """
    Assemble the market_data dict that strategy plugins expect.

    For index instruments (NIFTY_FUT, BANKNIFTY_FUT, SENSEX_FUT):
        spot/pcr/OI from option chain cache
    For stock futures, MCX, currency:
        spot from Upstox market-quotes LTP; pcr/OI skipped (not available)

    Keys returned:
        spot, atm, index, instrument, vix, pcr,
        candles_5m, mse, vpie, wyckoff, oi_data,
        category (index/stock/commodity/currency)
    """
    from django.core.cache import cache
    from autotrade.futures_config import get_futures_config

    cfg = get_futures_config(instrument)
    category = cfg.get("category", "index")

    data: dict = {
        "index": index,
        "instrument": instrument,
        "category": category,
        "spot": 0.0,
        "atm": 0,
        "vix": 15.0,
        "pcr": 1.0,
        "candles_5m": [],
        "mse": {},
        "vpie": {},
        "wyckoff": {},
        "oi_data": {},
    }

    if category == "index":
        # Option chain cache — richest data source for index instruments
        try:
            from optionchain.data_cache import get as dc_get
            oc = dc_get(index) or {}
            data["spot"] = float(oc.get("spot") or 0)
            data["atm"] = int(oc.get("atm") or data["spot"])
            data["pcr"] = float(oc.get("pcr") or 1.0)
            data["oi_data"] = oc.get("oi_data") or {}
        except Exception:
            pass

        try:
            mse = cache.get(f"mse:{index.upper()}")
            if mse:
                data["mse"] = mse
        except Exception:
            pass

        try:
            vpie = cache.get(f"vpie:{index.upper()}")
            if vpie:
                data["vpie"] = vpie
        except Exception:
            pass

        try:
            wyckoff = cache.get(f"wyckoff:{index.upper()}")
            if wyckoff:
                data["wyckoff"] = wyckoff
        except Exception:
            pass

    else:
        # Stock futures / MCX / Currency — get LTP from Upstox market-quotes
        try:
            from autotrade.services.futures_orders import get_futures_ltp
            ltp = get_futures_ltp(instrument, instrument_key="")
            if ltp:
                data["spot"] = float(ltp)
                data["atm"] = int(ltp)
        except Exception as exc:
            logger.debug("[FUTURES RUNNER] LTP fetch failed for %s: %s", instrument, exc)

    # VIX always from Redis (useful context for all instruments)
    try:
        vix = cache.get("vix_value")
        if vix:
            data["vix"] = float(vix)
    except Exception:
        pass

    # 5m candles — instrument-aware
    data["candles_5m"] = _get_5m_candles(index, instrument)

    return data


def _get_5m_candles(index: str, instrument: str = "") -> list:
    """
    Fetch recent 5-minute OHLCV candles for strategy indicators.

    Priority:
        1. candle_service (Upstox API via instrument_key from cache)  ← Phase 2 primary
        2. Redis cache key candles_5m:{INDEX}
        3. MarketRecord DB (5m interval rows)
        4. Empty list
    """
    from django.core.cache import cache

    # 1. Upstox candle service (works for all instrument types)
    if instrument:
        try:
            from autotrade.services.candle_service import (
                get_candles_5m,
                get_instrument_key_for_futures,
            )
            ikey = get_instrument_key_for_futures(instrument)
            if ikey:
                candles = get_candles_5m(ikey)
                if candles:
                    return candles
        except Exception as exc:
            logger.debug("[FUTURES RUNNER] Candle service failed for %s: %s", instrument, exc)

    # 2. Redis cache for index instruments
    cache_key = f"candles_5m:{index.upper()}"
    cached = cache.get(cache_key)
    if cached:
        return cached

    # 3. MarketRecord DB fallback
    try:
        from marketdata.models import MarketRecord
        from django.utils import timezone as tz
        import pytz

        today = tz.now().astimezone(pytz.timezone("Asia/Kolkata")).date()
        rows = list(
            MarketRecord.objects.filter(
                index=index.upper(), date=today, interval="5m"
            ).order_by("hour").values("open", "high", "low", "close", "volume", "hour")
        )
        if rows:
            candles = [
                {
                    "open": float(r["open"]),
                    "high": float(r["high"]),
                    "low": float(r["low"]),
                    "close": float(r["close"]),
                    "volume": r.get("volume") or 0,
                    "time": str(r["hour"]),
                }
                for r in rows
            ]
            cache.set(cache_key, candles, 120)
            return candles
    except Exception as exc:
        logger.debug("[FUTURES RUNNER] MarketRecord candle fallback failed %s: %s", index, exc)

    return []


def _get_vpie(index: str) -> dict:
    """Fetch VPIE data from cache."""
    try:
        from django.core.cache import cache
        return cache.get(f"vpie:{index.upper()}") or {}
    except Exception:
        return {}
