"""
strategy/futures_runner.py

Strategy Plugin Runner for OPTION bots (module name kept for imports).

Bridges BaseStrategy plugins (ORB, VWAP, Wyckoff, SmartMoney) and option
execution. Called every 5 minutes by run_algo_engine. Futures trading was
removed on 20 Oct 2026 (option-buyer platform): FUTURES_L/S and CUSTOM
deployments are no longer evaluated and nothing here opens a futures position.

Execution flow:
    1. Load StrategyDeployment records with an option strategy_type
       (CE_BUY, PE_BUY; STRADDLE/STRANGLE signal-only) in WAITING/RUNNING.
    2. For each deployment, resolve the assigned strategy plugin from
       the strategy_plugin field (e.g. "orb", "vwap_cross", "wyckoff").
    3. Build market_data dict: spot, VIX, PCR, VPIE, MSE, 5m candles.
    4. Call plugin.generate_signal(market_data) → SignalResult.
    5. If actionable: buy the option (_execute_option_signal).
    6. Exits are owned by monitor_positions (AutoTrade SL/target/EOD).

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
        import strategy.plugins.orb              # noqa: F401
        import strategy.plugins.vwap_cross       # noqa: F401
        import strategy.plugins.wyckoff          # noqa: F401
        import strategy.plugins.smart_money      # noqa: F401
        import strategy.plugins.option_buying    # noqa: F401
        import strategy.plugins.short_straddle    # noqa: F401
        import strategy.plugins.momentum_stock    # noqa: F401
        import strategy.plugins.earnings_breakout # noqa: F401
        import strategy.plugins.ema_crossover     # noqa: F401
        import strategy.plugins.iron_condor       # noqa: F401
        import strategy.plugins.pcr_momentum      # noqa: F401
        # New comprehensive strategy libraries
        import strategy.plugins.ob_strategies     # noqa: F401
        import strategy.plugins.fut_strategies    # noqa: F401
        import strategy.plugins.smc_full_strategies  # noqa: F401

        from strategy.base import registry

        # Build cache keyed by full name-slug (e.g. "opening_range_breakout")
        raw_cache: dict = {}
        for name, cls in registry._strategies.items():
            inst = cls()
            key = name.lower().replace(" ", "_")
            raw_cache[key] = inst

        # Also register short alias slugs used in PreBuiltAlgo.strategy_plugin
        _ALIASES = {
            "option_buying":    "option_buying_(master_engine)",
            "short_straddle":   "short_straddle_/_strangle",
            "momentum_stock":   "momentum_stock_futures",
            "earnings_breakout":"earnings_&_breakout_options",
            "smart_money":      "smart_money_(smc)",
            "orb":              "opening_range_breakout",
            "ema_crossover":    "ema_crossover_momentum",
            "iron_condor":      "iron_condor",
            "pcr_momentum":     "pcr_momentum",
            # New OB strategies
            "ema_pullback":            "ema_pullback",
            "liquidity_sweep":         "liquidity_sweep_reversal",
            "vpoc_bounce":             "volume_profile_poc_bounce",
            "cpr_breakout":            "cpr_breakout",
            "gap_up":                  "gap_up_continuation",
            "gap_fill":                "gap_fill_reversal",
            "vwap_reclaim":            "vwap_reclaim_options",
            "first_pullback":          "first_pullback_after_breakout",
            "multi_timeframe":         "multi-timeframe_trend",
            "fii_pcr":                 "fii_+_pcr_institutional_alignment",
            "iv_expansion":            "iv_expansion_breakout",
            "trend_day":               "trend_day_ride",
            "opening_drive":           "opening_drive_options",
            "bollinger_squeeze":       "bollinger_squeeze_breakout",
            "rsi_divergence":          "rsi_divergence_options",
            "bull_flag":               "bull_flag_options",
            "supertrend_options":      "supertrend_options",
            "donchian_options":        "donchian_channel_breakout_options",
            "gamma_squeeze":           "gamma_squeeze",
            "mean_reversion":          "mean_reversion_options",
            # Futures strategies
            "breakout_retest":         "breakout_retest_futures",
            "triple_screen":           "triple_screen_futures",
            "momentum_continuation":   "momentum_continuation_futures",
            "session_hl":              "session_high_low_break_futures",
            "atr_expansion":           "atr_volatility_expansion_futures",
            "macd_cross":              "macd_signal_cross_futures",
            "range_fade":              "range_bound_fade_futures",
            "scalper_5m":              "scalper_5m_futures",
            "donchian_turtle":         "donchian_turtle_futures",
            "engulfing":               "price_action_engulfing_futures",
            "fibonacci":               "fibonacci_retracement_futures",
            "oi_directional":          "oi-based_futures_directional",
            # SMC strategies
            "bos_options":             "bos_options_(smc)",
            "choch_options":           "choch_reversal_options_(smc)",
            "order_block":             "order_block_bounce_options_(smc)",
            "fvg_options":             "fair_value_gap_options_(smc)",
            "premium_discount":        "premium_discount_zone_options_(smc)",
            "liq_hunt_smc":            "liquidity_hunt_reversal_smc_options",
            "smc_footprint":           "smc_institutional_footprint_futures",
            "smc_ote":                 "smc_optimal_trade_entry_(ote)",
        }
        for alias, canonical in _ALIASES.items():
            if canonical in raw_cache and alias not in raw_cache:
                raw_cache[alias] = raw_cache[canonical]

        _PLUGIN_CACHE = raw_cache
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
            strategy_type__in=["CE_BUY", "PE_BUY", "STRADDLE", "STRANGLE"],
            state__in=["WAITING", "RUNNING"],
        ).select_related("user__autotrade_profile")
    )

    if not deployments:
        return "no active option bot deployments"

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

    return f"option bots: {executed} executed, {skipped} skipped"


def _record_dep_status(dep, plugin_name: str, actionable: bool, rationale: str):
    """Cache the last evaluation so the UI can show WHY a bot is waiting."""
    try:
        import datetime as _dt

        import pytz as _pytz
        from django.core.cache import cache as _c

        _c.set(
            f"dep_status:{dep.id}",
            {
                "ts": _dt.datetime.now(_pytz.timezone("Asia/Kolkata")).strftime("%H:%M"),
                "plugin": plugin_name,
                "actionable": actionable,
                "rationale": str(rationale)[:160],
            },
            7200,
        )
    except Exception:
        pass


def _process_deployment(dep, plugins: dict) -> bool:
    """Process a single StrategyDeployment. Returns True if a trade was placed."""
    from autotrade.models import AutoTradeProfile

    user = dep.user
    try:
        profile = user.autotrade_profile
    except AutoTradeProfile.DoesNotExist:
        return False

    # CE_BUY / PE_BUY deployments buy options; their trades live in AutoTrade
    # (monitored by monitor_positions). STRADDLE/STRANGLE are signal-only.
    is_option_bot = dep.strategy_type in ("CE_BUY", "PE_BUY")

    if is_option_bot:
        from autotrade.models import AutoTrade
        from django.utils import timezone as _tzb

        if AutoTrade.objects.filter(deployment=dep, status="OPEN").exists():
            return False  # monitor_positions owns SL/target/EOD exits
        if AutoTrade.objects.filter(
            deployment=dep, created_at__date=_tzb.localdate()
        ).exists():
            # Position closed → back to WAITING for tomorrow (max 1 trade/day)
            if dep.state == "RUNNING":
                dep.state = "WAITING"
                dep.save(update_fields=["state"])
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
    from autotrade.futures_config import ALL_INSTRUMENTS

    if instrument not in ALL_INSTRUMENTS:
        # A basket "index" (MULTI, STOCKS, IT STOCKS, NIFTY MIDCAP) has no
        # contract; get_futures_config used to swap in NIFTY_FUT defaults
        # (16 Oct: 76 warnings every 5 min from 19 such paper deployments).
        _record_dep_status(dep, plugin_name, False,
                           f"no tradable contract for '{index}' — pick a single index for this bot")
        return False
    market_data = _build_market_data(index, instrument)
    if not market_data.get("spot"):
        return False

    # Run the strategy plugin
    try:
        signal = plugin.generate_signal(market_data)
    except Exception as exc:
        logger.error("[FUTURES RUNNER] Plugin %s error: %s", plugin_name, exc)
        _record_dep_status(dep, plugin_name, False, f"plugin error: {str(exc)[:80]}")
        return False

    # Persist WHY for the UI — a bot silently sitting in WAITING for days is
    # indistinguishable from a broken one unless the last evaluation is shown.
    _record_dep_status(
        dep, plugin_name, bool(signal.is_actionable),
        getattr(signal, "rationale", "") or "no rationale",
    )

    if not signal.is_actionable:
        return False

    # Validate entry
    try:
        if not plugin.validate_entry(signal, market_data):
            return False
    except Exception:
        pass  # validate_entry is optional

    # Event protection (shared gate; fails closed) — option and futures bots
    from autotrade.services.buyer_protection import event_entry_gate

    _ev_ok, _ev_reason = event_entry_gate()
    if not _ev_ok:
        _record_dep_status(dep, plugin_name, False, _ev_reason)
        return False

    # Option-SELLING bots (straddle / strangle / iron condor) have no executor:
    # they used to fall through to the futures executor and book a SHORT
    # NIFTY_FUT "entered" at the condor credit (₹54.13) and exited at ~22,500
    # (FuturesPosition #1–#4). Keep evaluating and showing the signal; never
    # open a position until a real multi-leg paper executor exists.
    if dep.strategy_type in ("STRADDLE", "STRANGLE"):
        _record_dep_status(dep, plugin_name, False,
                           "signal only — option-selling (straddle/condor) bots are not executed yet "
                           f"(multi-leg execution not implemented): {getattr(signal, 'rationale', '')}"[:160])
        return False

    # Option bots execute as ATM option buys, not futures positions
    if is_option_bot:
        return _execute_option_signal(dep, signal, market_data, profile, plugin_name)

    # No other executor: futures trading was removed (20 Oct 2026).
    _record_dep_status(dep, plugin_name, False, "not executed — only option bots run on this platform")
    return False


def _execute_option_signal(dep, signal, market_data, profile, plugin_name) -> bool:
    """
    Place the signal's exact option BUY for a CE_BUY/PE_BUY deployment.

    Paper: creates the AutoTrade directly (deployment FK set, so P&L
    attribution and vault live-stats finally see bot trades) and debits the
    virtual balance like quick_execute does. Live option-bot execution stays
    disabled until a user-scoped executor can preserve the deployment identity.
    """
    from autotrade.models import AutoTrade, AutoTradeProfile

    index = dep.index or "NIFTY"
    from marketdata.holidays import closed_day_reason

    _closed = closed_day_reason()
    if _closed:
        _record_dep_status(dep, plugin_name, False, _closed)
        return False
    if str(getattr(signal, "direction", "") or "").upper() != "BUY":
        _record_dep_status(dep, plugin_name, False, "option bots only accept BUY signals")
        return False
    deployment_side = "PE" if dep.strategy_type == "PE_BUY" else "CE"
    signal_side = str(getattr(signal, "option_type", "") or "").upper()
    if signal_side and signal_side not in ("CE", "PE"):
        _record_dep_status(dep, plugin_name, False, "invalid signal option side")
        return False
    if signal_side and signal_side != deployment_side:
        _record_dep_status(
            dep,
            plugin_name,
            False,
            f"side conflict: deployment {deployment_side}, signal {signal_side}",
        )
        return False
    side = signal_side or deployment_side

    import pytz

    now_ist = timezone.now().astimezone(pytz.timezone("Asia/Kolkata"))
    entry_clock = (now_ist.hour, now_ist.minute)
    if now_ist.weekday() >= 5 or entry_clock < (9, 20) or entry_clock > (14, 30):
        _record_dep_status(
            dep, plugin_name, False, "entry skipped outside the 09:20-14:30 window"
        )
        return False
    if not dep.paper_mode:
        _record_dep_status(
            dep, plugin_name, False, "live option-bot execution is disabled pending scoped execution"
        )
        return False

    try:
        from marketdata.models import get_index_config

        cfg = get_index_config(index)
        step, lot = cfg.get("strike_step", 50), cfg.get("lot_size", 65)
    except Exception:
        step, lot = 50, 65

    spot = float(market_data.get("spot") or 0)
    strike = int(
        getattr(signal, "strike", 0)
        or market_data.get("atm")
        or (round(spot / step) * step if spot > 0 else 0)
    )
    if strike <= 0:
        _record_dep_status(dep, plugin_name, False, "signal has no executable strike")
        return False

    from optionchain.data_cache import cache_expiry_date

    signal_meta = getattr(signal, "meta", None) or {}
    signal_expiry = cache_expiry_date(signal_meta.get("expiry"))
    instrument_key = str(signal_meta.get("instrument_key") or "").strip()
    if not signal_expiry or not instrument_key:
        _record_dep_status(dep, plugin_name, False, "signal contract identity unavailable")
        return False

    from autotrade.services.instrument_lookup import get_instrument_key
    from autotrade.tasks import _quote_from_paper_cache

    resolved_key, key_lot = get_instrument_key(index, strike, side)
    if not resolved_key or str(resolved_key).strip() != instrument_key:
        _record_dep_status(dep, plugin_name, False, "signal contract is no longer available")
        return False
    if key_lot:
        lot = int(key_lot)
    prem, quote_meta = _quote_from_paper_cache(
        index, strike, side, instrument_key=instrument_key
    )
    quote_meta = quote_meta or {}
    quote_key = str(quote_meta.get("instrument_key") or "").strip()
    if not prem or not quote_key:
        reason = quote_meta.get("reason") or "fresh quote unavailable"
        _record_dep_status(
            dep, plugin_name, False, f"signal fired but {reason} — entry skipped"
        )
        return False
    if quote_key != str(instrument_key).strip():
        _record_dep_status(dep, plugin_name, False, "quote instrument key mismatch")
        return False
    quote_sources = {
        str(quote_meta.get("data_source") or "").strip().lower(),
        str(quote_meta.get("source") or "").strip().lower(),
    } - {""}
    if (
        "synthetic" in quote_sources
        or len(quote_sources) != 1
        or not quote_sources.issubset({"upstox", "angelone", "broker"})
        or quote_meta.get("provenance") not in {"REAL_LIVE", "FRESH_CACHE"}
        or quote_meta.get("identity_verified") is not True
    ):
        _record_dep_status(dep, plugin_name, False, "quote provenance is not trusted")
        return False
    prem = float(prem)

    entry_lo = float(signal_meta.get("entry_lo") or 0)
    entry_hi = float(signal_meta.get("entry_hi") or 0)
    if (entry_lo > 0 or entry_hi > 0) and not 0 < entry_lo <= entry_hi:
        _record_dep_status(dep, plugin_name, False, "invalid signal entry zone")
        return False
    if entry_lo > 0 and not entry_lo <= prem <= entry_hi:
        _record_dep_status(
            dep,
            plugin_name,
            False,
            f"fresh premium ₹{prem:.1f} outside signal entry zone {entry_lo:.1f}-{entry_hi:.1f}",
        )
        return False

    from autotrade.services.target_levels import resolve_target_levels
    from autotrade.tasks import _rescale_levels_if_incoherent

    signal_targets = list(getattr(signal, "targets", []) or [])
    signal_entry = float(getattr(signal, "entry_price", 0) or prem)
    signal_sl = float(getattr(signal, "stop_loss", 0) or prem * 0.75)
    signal_t2 = float(signal_targets[-1] if signal_targets else prem * 1.35)
    sl_price, target_price, _ = _rescale_levels_if_incoherent(
        prem, signal_entry, signal_sl, signal_t2
    )
    signal_t1 = float(signal_targets[0]) if signal_targets else 0
    try:
        t1_price, target_price = resolve_target_levels(
            entry_price=prem,
            target2_price=target_price,
            target1_price=signal_t1,
            entry_lo=entry_lo or None,
            entry_hi=entry_hi or None,
        )
    except (TypeError, ValueError) as exc:
        _record_dep_status(
            dep, plugin_name, False, f"invalid signal levels for live quote: {exc}"
        )
        return False
    if not 0 < sl_price < prem < t1_price < target_price:
        _record_dep_status(
            dep, plugin_name, False, "incoherent SL or targets for live quote"
        )
        return False

    quote_expiry = cache_expiry_date(quote_meta.get("expiry"))
    if not quote_expiry:
        from autotrade.models import UpstoxInstrumentCache

        instrument_expiry = (
            UpstoxInstrumentCache.objects.filter(instrument_key=instrument_key)
            .values_list("expiry", flat=True)
            .first()
        )
        quote_expiry = cache_expiry_date(instrument_expiry)
    if not quote_expiry or quote_expiry != signal_expiry:
        _record_dep_status(dep, plugin_name, False, "quote expiry does not match signal")
        return False
    expiry = signal_expiry
    lots = max(int(dep.multiplier or 1), 1)
    qty = lots * lot
    cost = round(prem * qty, 2)
    ref = f"BOT:{dep.id}:{plugin_name}"[:64]
    observed_at = quote_meta.get("received_at") or None
    quote_age = quote_meta.get("age_s")
    quote_source = quote_meta.get("data_source") or quote_meta.get("source") or ""
    quote_provenance = quote_meta.get("provenance") or ""

    allowed, reason = profile.can_trade()
    if not allowed:
        _record_dep_status(dep, plugin_name, False, f"risk gate: {reason}")
        return False
    open_count = AutoTrade.objects.filter(
        user=dep.user, status__in=("OPEN", "PENDING")
    ).count()
    if open_count >= int(profile.max_open_trades or 1):
        _record_dep_status(dep, plugin_name, False, "max open trades limit reached")
        return False

    from django.db import IntegrityError, OperationalError, transaction
    from django.db.models import F

    from autotrade.services.quote_gate import claim_daily_contract

    if not claim_daily_contract(dep.user.id, index, strike, side):
        _record_dep_status(dep, plugin_name, False, "daily contract already claimed")
        return False

    try:
        with transaction.atomic():
            if AutoTrade.objects.filter(
                user=dep.user,
                deployment=dep,
                created_at__date=timezone.localdate(),
            ).exists():
                raise ValueError("deployment already traded today")
            updated = AutoTradeProfile.objects.filter(
                pk=profile.pk,
                virtual_balance__gte=cost,
            ).update(virtual_balance=F("virtual_balance") - cost)
            if not updated:
                raise ValueError(
                    f"virtual balance is below cost ₹{cost:,.0f}"
                )
            AutoTrade.objects.create(
                user=dep.user,
                index=index,
                strike=strike,
                option_type=side,
                instrument_token=instrument_key,
                expiry=expiry,
                lots=lots,
                lot_size=lot,
                quantity=qty,
                product_type="MIS",
                entry_price=round(prem, 2),
                sl_price=round(sl_price, 2),
                t1_price=round(t1_price, 2),
                target_price=round(target_price, 2),
                status="OPEN",
                paper_trade=True,
                deployment=dep,
                signal_ref=ref,
                entry_quote_observed_at=observed_at,
                entry_quote_age_s=float(quote_age) if quote_age is not None else None,
                entry_quote_source=str(quote_source),
                entry_quote_provenance=str(quote_provenance),
                notes=f"bot dep:{dep.id} {plugin_name}: {(signal.rationale or '')[:80]}",
            )
    except (IntegrityError, OperationalError, ValueError) as exc:
        _record_dep_status(dep, plugin_name, False, f"paper execution rejected: {exc}")
        return False

    dep.state = "RUNNING"
    dep.total_trades = (dep.total_trades or 0) + 1
    dep.save(update_fields=["state", "total_trades"])
    logger.info(
        "[FUTURES RUNNER] OPTION BOT dep=%d %s %s %d x%d @ ₹%.1f (%s)",
        dep.id, index, side, strike, qty, prem, "paper" if dep.paper_mode else "LIVE",
    )
    return True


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
    known = (
        "orb", "opening_range_breakout", "vwap_cross", "wyckoff",
        "smart_money", "option_buying", "short_straddle",
        "momentum_stock", "earnings_breakout",
    )
    if name in known:
        return name

    # 3. Default by strategy type
    _type_defaults = {
        "CE_BUY": "option_buying",
        "PE_BUY": "option_buying",
        "OPTION_BUY": "option_buying",  # legacy value
        "STRADDLE": "short_straddle",
        "STRANGLE": "short_straddle",
        "FUTURES_L": "opening_range_breakout",
        "FUTURES_S": "smart_money",
    }
    return _type_defaults.get(dep.strategy_type, "opening_range_breakout")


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

    # Other instruments (stock futures / MCX / currency) get no spot: only
    # index option bots run since futures trading was removed (20 Oct 2026).

    # VIX always from Redis (useful context for all instruments)
    try:
        vix = cache.get("vix_value")
        if vix:
            data["vix"] = float(vix)
    except Exception:
        pass

    # 5m candles — instrument-aware
    data["candles_5m"] = _get_5m_candles(index, instrument)

    if category == "index":
        _fill_live_context(data, index)

    return data


def _fill_live_context(data: dict, index: str) -> None:
    """Real inputs the plugins expect but never received (16 Oct 2026): nothing
    wrote ``vpie:/mse:/wyckoff:<INDEX>`` or ``vix_value``, so VWAP/volume-profile
    bots could never fire and every bot saw VIX 15.0."""
    # Volume profile (POC/VAH/VAL) from the VPIE engine itself.
    if not data.get("vpie"):
        try:
            from marketdata.services.volume_profile_engine import get_vpie_result

            v = get_vpie_result(index)
            if v and v.get("has_data"):
                data["vpie"] = dict(v)
        except Exception as exc:
            logger.debug("[FUTURES RUNNER] VPIE unavailable for %s: %s", index, exc)
    # VWAP from the futures contract's volume, shifted by the current basis so
    # spot-denominated plugins compare like with like (index spot has no volume).
    try:
        vp = dict(data.get("vpie") or {})
        if not vp.get("vwap"):
            vw = _basis_adjusted_vwap(data.get("candles_5m") or [], float(data.get("spot") or 0))
            if vw:
                vp.update(vw)
                data["vpie"] = vp
    except Exception as exc:
        logger.debug("[FUTURES RUNNER] VWAP unavailable for %s: %s", index, exc)
    # Opening range (09:15–09:30) for ORB — it read mse["or_high"/"or_low"],
    # which nothing wrote, so ORB bots could never fire.
    try:
        mse = dict(data.get("mse") or {})
        if not mse.get("or_high"):
            orng = _opening_range(data.get("candles_5m") or [], float(data.get("spot") or 0))
            if orng:
                mse.update(orng)
                data["mse"] = mse
    except Exception as exc:
        logger.debug("[FUTURES RUNNER] opening range unavailable for %s: %s", index, exc)
    # VIX: the chain's current reading only; otherwise keep the default and say so.
    try:
        from optionchain import data_cache as _dc
        from optionchain import vix as _vixmod

        v, st = _vixmod.for_decision(_dc.get(index), float(data.get("vix") or 15.0))
        data["vix"] = v
        data["vix_available"] = st == _vixmod.AVAILABLE
    except Exception:
        data["vix_available"] = False


def _opening_range(candles: list, spot: float) -> dict:
    """{"or_high", "or_low"} of the three 5m bars 09:15/09:20/09:25, in spot
    terms (minus the latest futures−spot basis). {} until all three exist."""
    first = [c for c in candles if any(f"{t}:00" in str(c.get("time", "")) for t in ("09:15", "09:20", "09:25"))]
    if len(first) < 3 or spot <= 0 or not candles:
        return {}
    basis = float(candles[-1]["close"]) - spot
    return {"or_high": round(max(float(c["high"]) for c in first) - basis, 2),
            "or_low": round(min(float(c["low"]) for c in first) - basis, 2),
            "or_source": "futures_5m_basis_adjusted"}


def _basis_adjusted_vwap(candles: list, spot: float) -> dict:
    """{"vwap", "std_dev", "vwap_source"} from volume-bearing 5m futures bars,
    expressed in spot terms (minus the latest futures−spot basis). {} if the
    candles carry no volume or there is no spot."""
    import math

    from strategy.plugins.utils import vwap_from_candles

    bars = [c for c in candles if float(c.get("volume") or 0) > 0]
    if not bars or spot <= 0:
        return {}
    vwap = vwap_from_candles(bars)
    if not vwap:
        return {}
    num = den = 0.0
    for c in bars:
        tp = (float(c["high"]) + float(c["low"]) + float(c["close"])) / 3
        vol = float(c["volume"])
        num += vol * (tp - vwap) ** 2
        den += vol
    basis = float(bars[-1]["close"]) - spot
    return {"vwap": round(vwap - basis, 2), "std_dev": round(math.sqrt(num / den), 2) if den else 0.0,
            "vwap_source": "futures_5m_basis_adjusted"}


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
