import logging
from django import forms
from django.shortcuts import render, redirect
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from accounts.decorators import pro_required, preview_for_non_pro
from django.db.models import Avg, Sum, Count, Q
from django.utils import timezone
from datetime import date, timedelta, datetime
from functools import lru_cache

try:
    import pandas as pd
except Exception:
    pd = None
import holidays
import json

logger = logging.getLogger(__name__)

from marketdata.models import MarketRecord
from .models import OptionReversal, OptionTrade
from .calculators import (
    calculate_strikes,
    calculate_entry_exit,
    calculate_risk_reward,
    recommend_expiry,
    estimate_greeks,
    calculate_confidence_score,
    calculate_win_rate,
    calculate_position_size,
)
from .trade_planner import (
    detect_market_trap,
    analyze_historical_performance,
    predict_future_expectation,
    generate_trade_plan,
    calculate_lots_for_capital,
    get_pivot_levels_dict,
)
from .option_utils import (
    get_next_expiry_dates,
    get_nearest_expiry,
    calculate_entry_target_sl_with_expiry,
    format_expiry_for_display,
)
from .expiry_helper import (
    get_auto_expiry_for_view,
    get_next_n_expiries as get_next_expiries_new,
)


# ==========================================================
# 1️⃣ Filter Form
# ==========================================================
class ReversalFilterForm(forms.Form):
    index = forms.ChoiceField(
        choices=[("", "All")] + OptionReversal.INDEX_CHOICES,
        required=False,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    interval = forms.ChoiceField(
        choices=[("", "All"), ("1d", "Daily"), ("1h", "Hourly"), ("30m", "30-Minute")],
        required=False,
        widget=forms.Select(attrs={"class": "form-select"}),
    )
    date_from = forms.DateField(
        required=False, widget=forms.DateInput(attrs={"type": "date"})
    )
    date_to = forms.DateField(
        required=False, widget=forms.DateInput(attrs={"type": "date"})
    )
    momentum_bias = forms.ChoiceField(
        choices=[
            ("", "All"),
            ("BUY_CE", "Call Bias (Bullish)"),
            ("BUY_PE", "Put Bias (Bearish)"),
            ("NEUTRAL", "Neutral"),
        ],
        required=False,
        widget=forms.Select(attrs={"class": "form-select"}),
    )


# ==========================================================
# 2️⃣ Utility Helpers
# ==========================================================
# ==========================================================


@lru_cache(maxsize=1)
def get_india_holidays():
    this_year = date.today().year
    return holidays.India(years=[this_year - 1, this_year, this_year + 1])


def calculate_pivot_levels_with_hint(high, low, close):
    P = (high + low + close) / 3
    R1, S1 = (2 * P) - low, (2 * P) - high
    R2, S2 = P + (high - low), P - (high - low)
    R3, S3 = high + 2 * (P - low), low - 2 * (high - P)

    if close > R3:
        sentiment, hint = "Strong Bullish", "🚀 Above R3 — strong breakout."
    elif R2 < close <= R3:
        sentiment, hint = "Bullish", "📈 Between R2–R3 — strong upward momentum."
    elif R1 < close <= R2:
        sentiment, hint = "Moderate Bullish", "🟢 Above Pivot — positive bias."
    elif S1 < close <= P:
        sentiment, hint = "Neutral", "⚪ Near Pivot — sideways consolidation."
    elif S2 < close <= S1:
        sentiment, hint = "Reversal Chance", "🟠 Testing S1–S2 — possible rebound."
    elif S3 < close <= S2:
        sentiment, hint = "Bearish", "🔻 Between S2–S3 — bearish continuation."
    else:
        sentiment, hint = "Strong Bearish", "⚫ Below S3 — heavy selling pressure."

    return {
        "P": round(P, 2),
        "R1": round(R1, 2),
        "R2": round(R2, 2),
        "R3": round(R3, 2),
        "S1": round(S1, 2),
        "S2": round(S2, 2),
        "S3": round(S3, 2),
        "sentiment": sentiment,
        "hint": hint,
    }


def generate_confluence_signal(reversal_trend, pivot_sentiment):
    if not reversal_trend or not pivot_sentiment:
        return {
            "label": "⚪ No Data",
            "color": "gray",
            "desc": "Insufficient data for confluence.",
            "plan": "No trade — waiting for clear market bias.",
        }

    r, p = reversal_trend.lower(), pivot_sentiment.lower()

    if "bullish" in r and "bullish" in p:
        return {
            "label": "🟢 Bullish Confluence",
            "color": "green",
            "desc": "Momentum and pivot align bullishly.",
            "plan": "💹 Suggested: BUY_CE or go LONG.",
        }
    if "bearish" in r and "bearish" in p:
        return {
            "label": "🔴 Bearish Confluence",
            "color": "red",
            "desc": "Momentum and pivot confirm bearishness.",
            "plan": "📉 Suggested: BUY_PE or SHORT futures.",
        }
    if ("bullish" in r and "bearish" in p) or ("bearish" in r and "bullish" in p):
        return {
            "label": "⚫ Conflict",
            "color": "gray",
            "desc": "Momentum vs pivot conflict.",
            "plan": "⛔ Avoid entry.",
        }
    return {
        "label": "⚪ Neutral",
        "color": "gray",
        "desc": "No strong directional bias.",
        "plan": "🕒 Wait for breakout.",
    }


# ==========================================================
# 3️⃣ Enhanced Dashboard View with Calculators
# ==========================================================
@preview_for_non_pro
def reversal_list(request):
    from django.core.cache import cache as _cache

    # OptionReversal.objects.all().delete()
    form = ReversalFilterForm(request.GET or None)
    qs = OptionReversal.objects.all()

    # Get capital from request (default 30000)
    try:
        user_capital = float(request.GET.get("capital", 30000))
        user_capital = max(1000, min(user_capital, 10000000))  # Between 1K to 1Cr
    except (ValueError, TypeError):
        user_capital = 30000

    # Get expiry from request (or use nearest expiry)
    # Note: We'll determine the index first, then get expiries

    if form.is_valid():
        data = form.cleaned_data
        if data.get("index"):
            qs = qs.filter(index__iexact=data["index"])
        if data.get("interval"):
            qs = qs.filter(interval=data["interval"])
        if data.get("momentum_bias"):
            qs = qs.filter(momentum_bias=data["momentum_bias"])
        if data.get("date_from"):
            qs = qs.filter(reversal_date__gte=data["date_from"])
        if data.get("date_to"):
            qs = qs.filter(reversal_date__lte=data["date_to"])
    else:
        data = {}

    qs = qs.order_by("-reversal_date")

    # Default to NIFTY if no index specified
    index = data.get("index") if data.get("index") else "NIFTY"

    # Get index from URL parameter (takes priority)
    url_index = request.GET.get("index", "").upper()
    if url_index in ["NIFTY", "SENSEX"]:
        index = url_index

    # Filter by default index if no filters applied
    if not any(
        [
            data.get("index"),
            data.get("interval"),
            data.get("momentum_bias"),
            data.get("date_from"),
            data.get("date_to"),
        ]
    ):
        qs = qs.filter(index=index)

    # Get available expiries for selected index
    available_expiries = get_next_expiry_dates(index, count=6)

    # Auto-detect expiry from URL or use the canonical index calendar
    selected_expiry_str = request.GET.get("expiry", "")
    selected_expiry, selected_expiry_formatted = get_auto_expiry_for_view(
        selected_expiry_str, index
    )

    # Format expiries for template
    expiries_with_labels = [
        {
            "date": exp,
            "value": exp.strftime("%Y-%m-%d"),
            "label": format_expiry_for_display(exp),
            "is_selected": exp == selected_expiry,
        }
        for exp in available_expiries
    ]

    # Lot sizes from IndexConfig (dynamic, admin-editable)
    def _lot_sz(idx):
        try:
            from marketdata.models import get_index_config
            return get_index_config(idx)["lot_size"]
        except Exception:
            return {"NIFTY": 65, "SENSEX": 20, "BANKNIFTY": 30}.get(idx, 65)
    LOT_SIZES = {idx: _lot_sz(idx) for idx in ("NIFTY", "SENSEX", "BANKNIFTY")}

    # === ENRICH REVERSALS WITH CALCULATOR DATA ===
    # Pre-fetch shared data to avoid N+1 queries inside the loop
    _rev_ids = list(qs[:50].values_list("id", flat=True))
    _rev_qs = OptionReversal.objects.filter(id__in=_rev_ids)
    # Cache latest market per index
    _market_cache = {}
    for _idx in set(_rev_qs.values_list("index", flat=True)):
        _market_cache[_idx] = (
            MarketRecord.objects.filter(index=_idx, interval="1d")
            .order_by("-date")
            .first()
        )
    # Cache recent reversals per index (shared within the loop)
    _recent_rev_cache = {}
    for _idx in _market_cache:
        _recent_rev_cache[_idx] = list(
            OptionReversal.objects.filter(index=_idx).order_by("-reversal_date")[:10]
        )
    # Cache all trades per index
    _trades_cache = {}
    for _idx in _market_cache:
        _trades_cache[_idx] = list(OptionTrade.objects.filter(reversal__index=_idx))

    enriched_reversals = []
    for reversal in _rev_qs[:50]:  # Limit to 50 for performance
        latest_market = _market_cache.get(reversal.index)

        if latest_market:
            # Always use current spot for live entry/target/SL pricing
            spot = float(latest_market.close)

            # Only recalculate strikes if not already stored in DB
            if not reversal.spot_price:
                strikes = calculate_strikes(
                    spot, reversal.momentum_bias, reversal.index
                )
                reversal.spot_price = strikes["spot_price"]
                reversal.atm_strike = strikes["atm_strike"]
                reversal.itm_strike = strikes["itm_strike"]
                reversal.otm_strike = strikes["otm_strike"]
                reversal.deep_otm_strike = strikes["deep_otm_strike"]

            # Always compute entry/target/SL with current spot and expiry
            # Determine option type based on trend
            if reversal.to_trend == "Bullish":
                option_type = "CE"
                recommended_strike = reversal.otm_strike or reversal.atm_strike
            else:
                option_type = "PE"
                recommended_strike = reversal.otm_strike or reversal.atm_strike

            # Get entry, targets, SL based on expiry
            expiry_based_prices = calculate_entry_target_sl_with_expiry(
                index=reversal.index,
                expiry_date=selected_expiry,
                strike=recommended_strike,
                option_type=option_type,
                spot_price=spot,
                trend=reversal.to_trend,
            )

            reversal.entry_price_min = expiry_based_prices["entry_min"]
            reversal.entry_price_max = expiry_based_prices["entry_max"]
            reversal.target_1 = expiry_based_prices["target_1"]
            reversal.target_2 = expiry_based_prices["target_2"]
            reversal.target_3 = expiry_based_prices["target_3"]
            reversal.stop_loss = expiry_based_prices["stop_loss"]
            reversal.current_premium = expiry_based_prices["current_premium"]

            # Calculate risk/reward
            if reversal.entry_price_min and reversal.stop_loss:
                avg_entry = (
                    float(reversal.entry_price_min) + float(reversal.entry_price_max)
                ) / 2
                rr = calculate_risk_reward(
                    avg_entry,
                    reversal.stop_loss,
                    [reversal.target_1, reversal.target_2, reversal.target_3],
                )
                reversal.risk_amount = rr["risk_amount"]
                reversal.reward_amount = rr["reward_t2"]  # Use T2 as primary reward
                reversal.risk_reward_ratio = rr["ratio_t2"]

            # Calculate confidence score
            reversal_data = {
                "new_streak_days": reversal.new_streak_days,
                "new_change": reversal.new_change,
                "momentum_bias": reversal.momentum_bias,
                "to_trend": reversal.to_trend,
            }
            reversal.confidence_score = calculate_confidence_score(reversal_data)

            # Recommend expiry
            signal_strength = (
                "STRONG"
                if reversal.confidence_score >= 80
                else "MODERATE" if reversal.confidence_score >= 50 else "WEAK"
            )
            exp_date, days = recommend_expiry(signal_strength, index=index)
            reversal.recommended_expiry = exp_date
            reversal.days_to_expiry = days

            # Estimate Greeks
            if reversal.otm_strike and reversal.days_to_expiry:
                option_type = "CE" if reversal.momentum_bias == "BUY_CE" else "PE"
                greeks = estimate_greeks(
                    reversal.otm_strike, spot, reversal.days_to_expiry, option_type
                )
                reversal.delta = greeks["delta"]
                reversal.theta = greeks["theta"]
                reversal.vega = greeks["vega"]
                reversal.gamma = greeks["gamma"]

            # Calculate and store pivot levels
            if not reversal.pivot:
                high = float(latest_market.high)
                low = float(latest_market.low)
                close = float(latest_market.close)
                P = (high + low + close) / 3
                reversal.pivot = P
                reversal.resistance_1 = (2 * P) - low
                reversal.resistance_2 = P + (high - low)
                reversal.support_1 = (2 * P) - high
                reversal.support_2 = P - (high - low)

            # Save the enriched data (optional - can be expensive)
            # reversal.save()

        # === GENERATE COMPREHENSIVE TRADE PLAN ===
        lot_size = LOT_SIZES.get(reversal.index, 50)

        # Use pre-fetched data (avoids N+1 DB queries)
        recent_reversals = _recent_rev_cache.get(reversal.index, [])

        # Market trap detection
        trap_analysis = detect_market_trap(reversal, recent_reversals, None)
        reversal.trap_analysis = trap_analysis

        # Historical analysis — filter pre-fetched lists in Python
        all_trades = _trades_cache.get(reversal.index, [])
        similar_reversals = [
            r
            for r in _recent_rev_cache.get(reversal.index, [])
            if r.to_trend == reversal.to_trend and r.id != reversal.id
        ][:20]
        historical_analysis = analyze_historical_performance(
            reversal, all_trades, similar_reversals
        )
        reversal.historical_analysis = historical_analysis

        # Store pivot levels in reversal if available
        if reversal.pivot and reversal.resistance_1 and reversal.support_1:
            pivot_dict = {
                "P": float(reversal.pivot) if reversal.pivot else None,
                "R1": float(reversal.resistance_1) if reversal.resistance_1 else None,
                "R2": float(reversal.resistance_2) if reversal.resistance_2 else None,
                "S1": float(reversal.support_1) if reversal.support_1 else None,
                "S2": float(reversal.support_2) if reversal.support_2 else None,
            }
        else:
            pivot_dict = {}

        # Future prediction
        future_prediction = predict_future_expectation(
            reversal, historical_analysis, pivot_dict
        )
        reversal.future_prediction = future_prediction

        # Complete trade plan
        if reversal.entry_price_max and reversal.stop_loss and reversal.entry_price_min:
            try:
                trade_plan = generate_trade_plan(
                    reversal,
                    user_capital,
                    lot_size,
                    historical_analysis,
                    trap_analysis,
                    future_prediction,
                )
                reversal.trade_plan = trade_plan
            except Exception as e:
                # If trade plan generation fails, set to None and continue
                reversal.trade_plan = None
                logger.warning(
                    "Trade plan generation failed for %s: %s", reversal.id, e
                )
        else:
            reversal.trade_plan = None

        enriched_reversals.append(reversal)

    # === Pivot Levels ===
    pivot_daily = pivot_weekly = pivot_hourly = None
    last_rec = (
        MarketRecord.objects.filter(index=index, interval="1d")
        .order_by("-date")
        .first()
    )
    if last_rec:
        pivot_daily = calculate_pivot_levels_with_hint(
            float(last_rec.high), float(last_rec.low), float(last_rec.close)
        )

        # Weekly (last 5 daily candles)
        recent5 = MarketRecord.objects.filter(index=index, interval="1d").order_by(
            "-date"
        )[:5]
        if recent5.exists():
            highs = [float(r.high) for r in recent5]
            lows = [float(r.low) for r in recent5]
            closes = [float(r.close) for r in recent5]
            pivot_weekly = calculate_pivot_levels_with_hint(
                max(highs), min(lows), sum(closes) / len(closes)
            )

        # Hourly (for today)
        today_data = MarketRecord.objects.filter(index=index, interval="1h").order_by(
            "-date"
        )[:8]
        if today_data.exists():
            highs = [float(r.high) for r in today_data]
            lows = [float(r.low) for r in today_data]
            closes = [float(r.close) for r in today_data]
            pivot_hourly = calculate_pivot_levels_with_hint(
                max(highs), min(lows), sum(closes) / len(closes)
            )

    # === Confidence Heatmap ===
    conf_dates, conf_values, conf_colors = [], [], []
    for r in OptionReversal.objects.filter(index=index).order_by("reversal_date"):
        conf_dates.append(r.reversal_date.strftime("%d-%b"))
        conf_values.append(3 if r.to_trend == "Bullish" else -3)
        conf_colors.append(
            "rgba(34,197,94,0.9)" if r.to_trend == "Bullish" else "rgba(239,68,68,0.9)"
        )

    # === Confluence ===
    pivot_sentiment = pivot_daily["sentiment"] if pivot_daily else None
    latest_reversal = qs.first().to_trend if qs.exists() else None
    confluence_signal = generate_confluence_signal(latest_reversal, pivot_sentiment)

    # === Enhanced Summary with Trading Stats ===
    all_trades = OptionTrade.objects.filter(reversal__index=index)
    win_rate_stats = calculate_win_rate(all_trades)

    # Active signals (recent reversals)
    active_signals = qs.filter(
        reversal_date__gte=date.today() - timedelta(days=7)
    ).count()

    summary = {
        "total": qs.count(),
        "bullish": qs.filter(to_trend="Bullish").count(),
        "bearish": qs.filter(to_trend="Bearish").count(),
        "avg_days": round(qs.aggregate(avg=Avg("new_streak_days"))["avg"] or 0, 2),
        "total_change": round(
            float(qs.aggregate(sum=Sum("new_change"))["sum"] or 0), 2
        ),
        # NEW: Trading performance
        "active_signals": active_signals,
        "total_trades": win_rate_stats.get("total_trades", 0),
        "win_rate": win_rate_stats.get("win_rate", 0),
        "wins": win_rate_stats.get("wins", 0),
        "losses": win_rate_stats.get("losses", 0),
        "avg_profit": win_rate_stats.get("avg_profit", 0),
        "avg_loss": win_rate_stats.get("avg_loss", 0),
        "profit_factor": win_rate_stats.get("profit_factor", 0),
        # NEW: High confidence signals
        "high_conf_count": len(
            [
                r
                for r in enriched_reversals
                if r.confidence_score and r.confidence_score >= 80
            ]
        ),
    }

    # === JSON Safe ===
    def j(obj):
        return json.dumps(obj, default=float) if obj else "null"

    conf_dates, conf_values, conf_colors, conf_labels = [], [], [], []
    for r in OptionReversal.objects.filter(index=index).order_by("reversal_date"):
        conf_dates.append(r.reversal_date.strftime("%d-%b"))
        conf_values.append(3 if r.to_trend == "Bullish" else -3)
        conf_colors.append(
            "rgba(34,197,94,0.9)" if r.to_trend == "Bullish" else "rgba(239,68,68,0.9)"
        )
        conf_labels.append(f"{r.from_trend} → {r.to_trend}")

    # === Recent Trades ===
    recent_trades = OptionTrade.objects.filter(reversal__index=index).order_by(
        "-created_at"
    )[:10]

    # Separate signals by recommendation
    tradeable_signals = [
        r
        for r in enriched_reversals
        if r.trade_plan and r.trade_plan["recommendation"] == "TAKE"
    ]
    skip_signals = [
        r
        for r in enriched_reversals
        if r.trade_plan and r.trade_plan["recommendation"] == "SKIP"
    ]

    # Calculate average PRI for active signals
    signals_with_pri = [
        r
        for r in enriched_reversals
        if hasattr(r, "prediction_reliability") and r.prediction_reliability is not None
    ]
    if signals_with_pri:
        avg_reliability = sum(
            float(r.prediction_reliability) for r in signals_with_pri
        ) / len(signals_with_pri)
        summary["avg_reliability"] = round(avg_reliability, 1)
    else:
        summary["avg_reliability"] = None

    # === Generate Market Expectation Snippets ===
    def get_expectation_snippet(signal):
        """Generate AI-like natural language market outlook"""
        pri = float(signal.prediction_reliability or 50)
        bias = signal.momentum_bias.upper()
        conf = float(signal.confidence_score or 50)

        # Estimate IV (use 8% default if not available)
        iv = 8.0  # Default moderate volatility

        tone = "Sideways"
        outlook_today = outlook_tomorrow = ""

        if "CE" in bias:  # Bullish bias
            if pri >= 70:
                tone = "Bullish"
                outlook_today = "Strong upside momentum expected"
                outlook_tomorrow = "Continuation likely if support holds"
            elif pri >= 50:
                tone = "Cautious Bullish"
                outlook_today = "Mild upside possible with consolidation"
                outlook_tomorrow = "Watch for resistance rejection"
            else:
                tone = "Weak Bullish"
                outlook_today = "Limited upside, range-bound likely"
                outlook_tomorrow = "May reverse if key support breaks"

        elif "PE" in bias:  # Bearish bias
            if pri >= 70:
                tone = "Bearish"
                outlook_today = "Strong downside pressure expected"
                outlook_tomorrow = "Selling may continue unless support tested"
            elif pri >= 50:
                tone = "Cautious Bearish"
                outlook_today = "Mild downside with potential bounce"
                outlook_tomorrow = "Support zone critical for reversal"
            else:
                tone = "Weak Bearish"
                outlook_today = "Limited downside, consolidation likely"
                outlook_tomorrow = "May reverse if resistance breaks"
        else:
            tone = "Sideways"
            outlook_today = "Range-bound movement expected"
            outlook_tomorrow = "Breakout possible on volume surge"

        # Add volatility context
        if iv > 10:
            outlook_today += " (High volatility environment)"
        elif iv < 7:
            outlook_today += " (Low volatility zone)"
        else:
            outlook_today += " (Moderate volatility)"

        # Add confidence qualifier
        if conf >= 80:
            outlook_tomorrow += " • High confidence"
        elif conf >= 60:
            outlook_tomorrow += " • Moderate confidence"
        else:
            outlook_tomorrow += " • Watch for confirmation"

        return {
            "tone": tone,
            "today": outlook_today,
            "tomorrow": outlook_tomorrow,
            "sentiment_emoji": (
                "🟢" if "Bullish" in tone else "🔴" if "Bearish" in tone else "🟡"
            ),
        }

    # Attach expectations to all tradeable signals
    for signal in tradeable_signals:
        signal.expectation = get_expectation_snippet(signal)

    # === Calculate Trend Summary ===
    rising_count = len(
        [
            s
            for s in tradeable_signals
            if hasattr(s, "prediction_reliability")
            and s.prediction_reliability
            and float(s.prediction_reliability) >= 65
        ]
    )
    declining_count = len(
        [
            s
            for s in tradeable_signals
            if hasattr(s, "prediction_reliability")
            and s.prediction_reliability
            and float(s.prediction_reliability) < 50
        ]
    )

    bullish_signals = len([s for s in tradeable_signals if "CE" in s.momentum_bias])
    bearish_signals = len([s for s in tradeable_signals if "PE" in s.momentum_bias])

    # Determine overall trend
    if bullish_signals > bearish_signals:
        overall_trend = "Bullish 📈"
        trend_class = "bullish"
    elif bearish_signals > bullish_signals:
        overall_trend = "Bearish 📉"
        trend_class = "bearish"
    else:
        overall_trend = "Sideways ➡️"
        trend_class = "sideways"

    # Calculate expected move (based on avg PRI change)
    pri_change = 0.0
    if signals_with_pri:
        # Estimate based on rising vs declining
        if rising_count > declining_count:
            pri_change = 0.5
        elif declining_count > rising_count:
            pri_change = -0.3

    expected_move = f"{'+' if pri_change > 0 else ''}{pri_change:.2f}%"

    # Volatility label (default to Moderate)
    avg_iv = 8.0  # Default
    volatility_label = (
        "Moderate" if 7 <= avg_iv <= 10 else "High" if avg_iv > 10 else "Low"
    )

    # Daily commentary
    if trend_class == "sideways":
        daily_commentary = "Market likely to remain range-bound today. Watch for breakout signals tomorrow."
    elif trend_class == "bullish":
        if rising_count > declining_count:
            daily_commentary = "Strong bullish momentum building. Expect continuation if key resistance breaks."
        else:
            daily_commentary = "Bullish bias present but consolidation possible. Watch for pullback opportunities."
    else:  # bearish
        if declining_count > rising_count:
            daily_commentary = "Bearish pressure increasing. Support zones will be critical for reversal."
        else:
            daily_commentary = (
                "Bearish bias exists but support may hold. Look for bounce signals."
            )

    # Add to summary
    summary["overall_trend"] = overall_trend
    summary["trend_class"] = trend_class
    summary["expected_move"] = expected_move
    summary["volatility_label"] = volatility_label
    summary["daily_commentary"] = daily_commentary
    summary["rising_count"] = rising_count
    summary["declining_count"] = declining_count

    # ── Momentum Timeline (last 60 trading days grouped into streaks) ───────
    momentum_days = []
    streak_history = []
    current_streak = None
    try:
        _recs = list(
            MarketRecord.objects.filter(index=index, interval="1d")
            .order_by("date")
            .values("date", "open", "high", "low", "close")
        )
        # Remove duplicates, keep last per date
        _seen = {}
        for r in _recs:
            _seen[r["date"]] = r
        _recs = sorted(_seen.values(), key=lambda x: x["date"])
        _recs = _recs[-60:]  # Last 60 trading days

        _streak_id = 0
        _streak_dir = None
        _streak_days_list = []

        for i, r in enumerate(_recs):
            _close = float(r["close"])
            _open = float(r["open"])
            _prev_close = float(_recs[i - 1]["close"]) if i > 0 else _close
            _chg = _close - _prev_close
            _chg_pct = round((_chg / _prev_close * 100) if _prev_close else 0, 2)
            _dir = "bull" if _chg > 0 else ("bear" if _chg < 0 else "flat")

            if _dir != _streak_dir and _dir != "flat":
                # Flush previous streak
                if _streak_days_list:
                    _sd = "bull" if _streak_dir == "bull" else "bear"
                    _tc = sum(d["chg_pct"] for d in _streak_days_list)
                    streak_history.append(
                        {
                            "direction": _sd,
                            "days": len(_streak_days_list),
                            "total_chg": round(_tc, 2),
                            "start": _streak_days_list[0]["date"],
                            "end": _streak_days_list[-1]["date"],
                            "streak_id": _streak_id,
                        }
                    )
                    _streak_id += 1
                _streak_dir = _dir
                _streak_days_list = []

            _day = {
                "date": r["date"].strftime("%d %b"),
                "date_raw": r["date"].isoformat(),
                "close": round(_close, 2),
                "chg_pct": _chg_pct,
                "direction": _dir,
                "streak_id": _streak_id,
                "is_reversal": (
                    (
                        i > 0
                        and _dir != momentum_days[-1]["direction"]
                        and _dir != "flat"
                    )
                    if momentum_days
                    else False
                ),
            }
            momentum_days.append(_day)
            _streak_days_list.append(_day)

        # Flush last streak
        if _streak_days_list and _streak_dir:
            _sd = "bull" if _streak_dir == "bull" else "bear"
            _tc = sum(d["chg_pct"] for d in _streak_days_list)
            streak_history.append(
                {
                    "direction": _sd,
                    "days": len(_streak_days_list),
                    "total_chg": round(_tc, 2),
                    "start": _streak_days_list[0]["date"],
                    "end": _streak_days_list[-1]["date"],
                    "streak_id": _streak_id,
                }
            )

        # Mark each day with its streak position (day N of M in this streak)
        _sid_count = {}
        for d in momentum_days:
            _sid_count[d["streak_id"]] = _sid_count.get(d["streak_id"], 0) + 1
        _sid_pos = {}
        for d in momentum_days:
            _sid_pos[d["streak_id"]] = _sid_pos.get(d["streak_id"], 0) + 1
            d["streak_day"] = _sid_pos[d["streak_id"]]
            d["streak_total"] = _sid_count[d["streak_id"]]
            d["is_last"] = d["streak_day"] == d["streak_total"]

        current_streak = streak_history[-1] if streak_history else None
        streak_history = list(reversed(streak_history))  # most recent first
    except Exception as _e:
        logger.warning("Momentum timeline error: %s", _e)

    context = {
        "conf_dates": json.dumps(conf_dates),
        "conf_values": json.dumps(conf_values),
        "conf_colors": json.dumps(conf_colors),
        "conf_labels": json.dumps(conf_labels),
        "form": form,
        "reversals": enriched_reversals,
        "tradeable_signals": tradeable_signals,
        "skip_signals": skip_signals,
        "index": index,
        "pivot_daily": j(pivot_daily),
        "pivot_weekly": j(pivot_weekly),
        "pivot_hourly": j(pivot_hourly),
        "confluence_signal": confluence_signal,
        "summary": summary,
        "recent_trades": recent_trades,
        "user_capital": user_capital,
        "lot_sizes": LOT_SIZES,
        "current_lot_size": LOT_SIZES.get(index, 50),
        "available_expiries": expiries_with_labels,
        "selected_expiry": selected_expiry,
        "selected_expiry_formatted": selected_expiry_formatted,
        "trade_dashboard_url": "/marketdata/war-room/",
        "now": datetime.now(),
        # Momentum shift timeline
        "momentum_days": momentum_days,
        "momentum_days_json": json.dumps(momentum_days, default=str),
        "streak_history": streak_history,
        "current_streak": current_streak,
    }

    context["active_nav"] = "reversals"
    return render(request, "option_reversal/buyer_terminal.html", context)


# ==========================================================
# Signal Performance Dashboard
# ==========================================================
@preview_for_non_pro
def signal_performance_view(request):
    """Historical performance of all reversal signals vs actual market outcomes."""
    from django.db.models import Count, Avg, Q
    from datetime import date, timedelta

    index = request.GET.get("index", "NIFTY").upper()
    if index not in ("NIFTY", "SENSEX"):
        index = "NIFTY"
    period = int(request.GET.get("days", 90))
    cutoff = date.today() - timedelta(days=period)

    base_qs = OptionReversal.objects.filter(
        index=index,
        direction_correct__isnull=False,
        reversal_date__gte=cutoff,
    ).order_by("-reversal_date")

    total = base_qs.count()
    correct = base_qs.filter(direction_correct=True).count()
    wrong = base_qs.filter(direction_correct=False).count()
    accuracy = round(correct / total * 100, 1) if total else 0

    ce_qs = base_qs.filter(momentum_bias="BUY_CE")
    pe_qs = base_qs.filter(momentum_bias="BUY_PE")
    ce_acc = (
        round(ce_qs.filter(direction_correct=True).count() / ce_qs.count() * 100, 1)
        if ce_qs.count()
        else 0
    )
    pe_acc = (
        round(pe_qs.filter(direction_correct=True).count() / pe_qs.count() * 100, 1)
        if pe_qs.count()
        else 0
    )

    avg_gain = (
        base_qs.filter(direction_correct=True).aggregate(a=Avg("actual_change_pct"))[
            "a"
        ]
        or 0
    )
    avg_loss = (
        base_qs.filter(direction_correct=False).aggregate(a=Avg("actual_change_pct"))[
            "a"
        ]
        or 0
    )

    # Month-by-month breakdown
    monthly = {}
    for r in base_qs:
        key = r.reversal_date.strftime("%b %Y")
        if key not in monthly:
            monthly[key] = {"correct": 0, "wrong": 0}
        if r.direction_correct:
            monthly[key]["correct"] += 1
        else:
            monthly[key]["wrong"] += 1
    for k, v in monthly.items():
        t = v["correct"] + v["wrong"]
        v["accuracy"] = round(v["correct"] / t * 100) if t else 0
        v["total"] = t

    # All signals with outcomes for table
    signals = list(
        base_qs.values(
            "reversal_date",
            "from_trend",
            "to_trend",
            "momentum_bias",
            "spot_price",
            "atm_strike",
            "otm_strike",
            "actual_next_close",
            "actual_change_pct",
            "direction_correct",
            "outcome_date",
            "result",
            "profit_pct",
            "prev_streak_days",
            "new_streak_days",
        )[:200]
    )

    ctx = {
        "index": index,
        "period": period,
        "total": total,
        "correct": correct,
        "wrong": wrong,
        "accuracy": accuracy,
        "ce_accuracy": ce_acc,
        "pe_accuracy": pe_acc,
        "avg_gain_pct": round(avg_gain, 2),
        "avg_loss_pct": round(avg_loss, 2),
        "monthly": monthly,
        "signals": signals,
    }
    ctx["active_nav"] = "signal_performance"
    return render(request, "option_reversal/signal_performance.html", ctx)


# Live Market Data API for Ticker
# ==========================================================
from django.http import JsonResponse


def market_ticker_api(request):
    """
    API endpoint to provide live market data for ticker bar
    Returns latest prices and changes for NIFTY, SENSEX
    """
    try:
        ticker_data = {}

        for index_name in ["NIFTY", "SENSEX"]:
            # Get latest two records to calculate change
            latest_records = MarketRecord.objects.filter(
                index=index_name, interval="1d"
            ).order_by("-date", "-hour")[:2]

            if latest_records and len(latest_records) >= 1:
                current = latest_records[0]
                price = float(current.close)

                # Calculate change
                if len(latest_records) >= 2:
                    previous = latest_records[1]
                    prev_price = float(previous.close)
                    change = price - prev_price
                    change_percent = (
                        (change / prev_price) * 100 if prev_price != 0 else 0
                    )
                else:
                    # Use open to close change if only one record
                    change = float(current.close) - float(current.open)
                    change_percent = (
                        (change / float(current.open)) * 100
                        if float(current.open) != 0
                        else 0
                    )

                ticker_data[index_name.lower()] = {
                    "price": price,
                    "change": change,
                    "changePercent": change_percent,
                    "timestamp": current.date.isoformat(),
                }

        return JsonResponse(ticker_data)

    except Exception as e:
        return JsonResponse({"error": str(e)}, status=500)


# ==========================================================
# Performance Analytics API for Backtest Results
# ==========================================================
def performance_analytics_api(request):
    """
    API endpoint to provide performance analytics from backtest results

    Query Parameters:
        - index: Filter by index (NIFTY, SENSEX)
        - days: Number of days to look back (default: 30)

    Returns:
        JSON with performance metrics, success ratios, and insights
    """
    try:
        # Get query parameters
        index = request.GET.get("index", "").upper()
        days = int(request.GET.get("days", 30))

        # Build base query
        query = OptionReversal.objects.filter(backtest_status="COMPLETED")

        # Filter by index if specified
        if index in ["NIFTY", "SENSEX"]:
            query = query.filter(index=index)

        # Filter by date range
        cutoff_date = date.today() - timedelta(days=days)
        query = query.filter(reversal_date__gte=cutoff_date)

        # Calculate overall metrics
        total_signals = query.count()
        pass_count = query.filter(result="PASS").count()
        fail_count = query.filter(result="FAIL").count()
        hold_count = query.filter(result="HOLD").count()
        expired_count = query.filter(result="EXPIRED").count()

        total_resolved = pass_count + fail_count
        success_ratio = (pass_count / total_resolved * 100) if total_resolved > 0 else 0

        # Performance by signal type (CE vs PE)
        ce_signals = query.filter(momentum_bias="BUY_CE")
        pe_signals = query.filter(momentum_bias="BUY_PE")

        ce_total = ce_signals.count()
        ce_pass = ce_signals.filter(result="PASS").count()
        ce_success = (ce_pass / ce_total * 100) if ce_total > 0 else 0

        pe_total = pe_signals.count()
        pe_pass = pe_signals.filter(result="PASS").count()
        pe_success = (pe_pass / pe_total * 100) if pe_total > 0 else 0

        # Find best performing confidence range
        confidence_ranges = [
            (0, 50, "Low (<50%)"),
            (50, 70, "Medium (50-70%)"),
            (70, 85, "High (70-85%)"),
            (85, 100, "Very High (85%+)"),
        ]

        best_range = None
        best_success = 0

        for min_conf, max_conf, label in confidence_ranges:
            range_query = query.filter(
                confidence_score__gte=min_conf, confidence_score__lt=max_conf
            )
            range_total = range_query.count()
            range_pass = range_query.filter(result="PASS").count()
            range_success = (range_pass / range_total * 100) if range_total > 0 else 0

            if range_success > best_success and range_total >= 3:  # Minimum 3 samples
                best_success = range_success
                best_range = label

        # Most failed category
        worst_type = None
        worst_success = 100

        if ce_success < worst_success and ce_total >= 3:
            worst_success = ce_success
            worst_type = "BUY_CE"

        if pe_success < worst_success and pe_total >= 3:
            worst_success = pe_success
            worst_type = "BUY_PE"

        # Average metrics
        avg_profit = (
            query.filter(result="PASS").aggregate(Avg("profit_pct"))["profit_pct__avg"]
            or 0
        )
        avg_drawdown = query.aggregate(Avg("drawdown_pct"))["drawdown_pct__avg"] or 0

        # Build response
        analytics = {
            "total_signals": total_signals,
            "pass": pass_count,
            "fail": fail_count,
            "hold": hold_count,
            "expired": expired_count,
            "success_ratio": round(success_ratio, 2),
            "resolution_rate": round(
                (total_resolved / total_signals * 100) if total_signals > 0 else 0, 2
            ),
            # By signal type
            "by_signal_type": {
                "buy_ce": {
                    "total": ce_total,
                    "passed": ce_pass,
                    "success_rate": round(ce_success, 2),
                },
                "buy_pe": {
                    "total": pe_total,
                    "passed": pe_pass,
                    "success_rate": round(pe_success, 2),
                },
                "best_performing": "BUY_CE" if ce_success > pe_success else "BUY_PE",
            },
            # Confidence insights
            "best_confidence_range": best_range or "Insufficient data",
            "best_confidence_success": round(best_success, 2),
            # Performance insights
            "most_failed_type": worst_type or "None",
            "worst_success_rate": round(worst_success, 2),
            # Average metrics
            "avg_profit_pct": round(float(avg_profit), 2),
            "avg_drawdown_pct": round(float(avg_drawdown), 2),
            # Meta
            "last_backtest": (
                query.order_by("-backtest_date").first().backtest_date.isoformat()
                if query.exists()
                else None
            ),
            "date_range": f"Last {days} days",
            "index": index if index else "All Indices",
        }

        return JsonResponse(analytics)

    except Exception as e:
        return JsonResponse({"error": str(e)}, status=500)


# ==========================================================
# Prediction Reliability Index (PRI) API
# ==========================================================
def reliability_summary_api(request):
    """
    API endpoint for Prediction Reliability Index (PRI) summary

    Query Parameters:
        - index: Filter by index (NIFTY, SENSEX)
        - days: Number of days to look back (default: 30)

    Returns:
        JSON with reliability metrics and summary
    """
    try:
        from option_reversal.reliability_engine import get_reliability_summary

        # Get query parameters
        index = request.GET.get("index", "").upper()
        days = int(request.GET.get("days", 30))

        # Validate index
        if index and index not in ["NIFTY", "SENSEX"]:
            index = None

        # Get summary
        summary = get_reliability_summary(index=index, days=days)

        return JsonResponse(summary)

    except Exception as e:
        return JsonResponse({"error": str(e)}, status=500)


def reliability_evolution_api(request, signal_id):
    """
    API endpoint for PRI evolution timeline

    Returns historical PRI snapshots for a specific signal
    Endpoint: /option-reversals/api/reliability/evolution/<signal_id>/

    Query params:
    - hours: Hours to look back (default: 24)
    """
    from option_reversal.models import ReliabilityHistory

    try:
        # Get signal
        signal = OptionReversal.objects.get(id=signal_id)

        # Get hours parameter
        hours = int(request.GET.get("hours", 24))
        cutoff_time = timezone.now() - timedelta(hours=hours)

        # Get history
        history = ReliabilityHistory.objects.filter(
            signal=signal, timestamp__gte=cutoff_time
        ).order_by("timestamp")

        # Build timeline
        timeline = []
        for snapshot in history:
            timeline.append(
                {
                    "t": snapshot.timestamp.isoformat(),
                    "pri": float(snapshot.pri),
                    "ltp": float(snapshot.ltp),
                    "iv": float(snapshot.iv) if snapshot.iv else None,
                    "dd": float(snapshot.drawdown),
                    "conf": (
                        float(snapshot.confidence_score)
                        if snapshot.confidence_score
                        else None
                    ),
                    "hist": (
                        float(snapshot.historical_success)
                        if snapshot.historical_success
                        else None
                    ),
                    "spot": float(snapshot.spot_price) if snapshot.spot_price else None,
                    "pri_change": (
                        float(snapshot.pri_change) if snapshot.pri_change else None
                    ),
                    "ltp_change": (
                        float(snapshot.ltp_change_pct)
                        if snapshot.ltp_change_pct
                        else None
                    ),
                    "trend": snapshot.pri_trend,
                    "trend_emoji": snapshot.trend_emoji,
                }
            )

        # Calculate summary stats
        if timeline:
            pri_values = [t["pri"] for t in timeline]
            ltp_values = [t["ltp"] for t in timeline]

            summary = {
                "min_pri": round(min(pri_values), 2),
                "max_pri": round(max(pri_values), 2),
                "avg_pri": round(sum(pri_values) / len(pri_values), 2),
                "current_pri": pri_values[-1],
                "pri_range": round(max(pri_values) - min(pri_values), 2),
                "snapshots_count": len(timeline),
                "ltp_range": round(max(ltp_values) - min(ltp_values), 2),
                "volatility": (
                    "HIGH" if (max(pri_values) - min(pri_values)) > 10 else "LOW"
                ),
            }
        else:
            summary = {
                "min_pri": 0,
                "max_pri": 0,
                "avg_pri": 0,
                "current_pri": 0,
                "pri_range": 0,
                "snapshots_count": 0,
                "ltp_range": 0,
                "volatility": "UNKNOWN",
            }

        return JsonResponse(
            {
                "signal_id": signal_id,
                "signal_info": {
                    "index": signal.index,
                    "type": signal.momentum_bias,
                    "strike": signal.otm_strike or signal.atm_strike,
                    "date": signal.reversal_date.isoformat(),
                    "confidence": (
                        float(signal.confidence_score)
                        if signal.confidence_score
                        else None
                    ),
                },
                "timeline": timeline,
                "summary": summary,
                "hours_back": hours,
            }
        )

    except OptionReversal.DoesNotExist:
        return JsonResponse({"error": "Signal not found"}, status=404)
    except Exception as e:
        return JsonResponse({"error": str(e)}, status=500)


def live_reliability_trends_api(request):
    """
    API endpoint for live PRI trends

    Returns aggregated trends across all signals
    Endpoint: /option-reversals/api/reliability/trends/

    Query params:
    - index: Filter by index (NIFTY, SENSEX)
    - hours: Hours to look back (default: 24)
    """
    from option_reversal.live_reliability_engine import get_reliability_trends

    try:
        index = request.GET.get("index", "").upper()
        if index and index not in ["NIFTY", "SENSEX"]:
            index = None

        hours = int(request.GET.get("hours", 24))

        trends = get_reliability_trends(index=index, hours_back=hours)

        return JsonResponse(trends)

    except Exception as e:
        return JsonResponse({"error": str(e)}, status=500)


def safe_floatify(obj):
    """Convert Decimal/NaN types to float-safe dicts."""
    if isinstance(obj, dict):
        result = {}
        for k, v in obj.items():
            try:
                result[k] = float(v)
            except Exception:
                result[k] = v
        return result
    return obj


# ==========================================================
# 4️⃣ Update Trigger
# ==========================================================
def update_reversals(request):
    if request.method == "POST":
        total_new = 0
        for idx in ["NIFTY", "SENSEX"]:
            results = detect_option_reversals(index=idx, interval="1d")
            total_new += len(results)
        messages.success(
            request, f"✅ Updated successfully — {total_new} new reversals added."
        )
    return redirect("option_reversal_list")


# ==========================================================
# 3️⃣ Detect Option Reversals
# ==========================================================
def detect_option_reversals(index, interval="1d", min_confirmation_bars=2):
    """
    Detect confirmed trend reversals from MarketRecord data.

    A reversal is only signalled once the new streak has lasted
    min_confirmation_bars days — this filters out single-day noise
    and meaningfully improves directional accuracy.
    The signal date is set to the CONFIRMATION day (day N of the new
    streak), not day 1, so traders act on confirmed momentum.
    Spot price and strikes are persisted at creation time so the
    reversals page always shows actionable levels.
    """
    qs = MarketRecord.objects.filter(index=index, interval=interval).order_by(
        "date", "hour"
    )
    if not qs.exists():
        logger.warning("No MarketRecord found for %s", index)
        return []

    india_holidays = get_india_holidays()
    df = pd.DataFrame(
        [{"date": r.date, "hour": r.hour, "close": float(r.close)} for r in qs]
    )
    df["weekday"] = df["date"].apply(lambda d: d.weekday())
    df = df[(df["weekday"] < 5) & (~df["date"].isin(india_holidays.keys()))]
    df = df.drop_duplicates(subset=["date"]).sort_values("date").reset_index(drop=True)

    df["change"] = df["close"].diff()
    df["direction"] = df["change"].apply(lambda x: 1 if x > 0 else (-1 if x < 0 else 0))
    df["streak_id"] = (df["direction"] != df["direction"].shift()).cumsum()

    streaks = (
        df.groupby("streak_id")
        .agg(
            start_date=("date", "first"),
            end_date=("date", "last"),
            direction=("direction", "first"),
            bars=("date", "count"),
            total_change=("change", "sum"),
        )
        .reset_index(drop=True)
    )

    # Build a date→close lookup for spot price at confirmation day
    date_close = dict(zip(df["date"], df["close"]))

    reversals = []
    for i in range(1, len(streaks)):
        prev_dir = streaks.loc[i - 1, "direction"]
        curr_dir = streaks.loc[i, "direction"]
        curr_bars = int(streaks.loc[i, "bars"])

        # Must be a real direction change and new streak must be confirmed
        if prev_dir == curr_dir or curr_dir == 0:
            continue
        if curr_bars < min_confirmation_bars:
            continue

        # Signal date = the confirmation day (start_date + min_confirmation_bars - 1)
        streak_dates = sorted(
            [
                d
                for d in date_close.keys()
                if streaks.loc[i, "start_date"] <= d <= streaks.loc[i, "end_date"]
            ]
        )
        if len(streak_dates) < min_confirmation_bars:
            continue
        reversal_date = streak_dates[min_confirmation_bars - 1]

        if reversal_date.weekday() >= 5 or reversal_date in india_holidays:
            continue
        if OptionReversal.objects.filter(
            index=index, interval=interval, reversal_date=reversal_date
        ).exists():
            continue

        to_trend = "Bullish" if curr_dir == 1 else "Bearish"
        signal = "BUY_CE" if to_trend == "Bullish" else "BUY_PE"
        prev_trend = "Bullish" if prev_dir == 1 else "Bearish"

        # Spot price on confirmation day
        spot = float(date_close.get(reversal_date, 0))

        # Calculate strikes immediately so they're never NULL
        strikes = calculate_strikes(spot, signal, index) if spot else {}
        atm_s = strikes.get("atm_strike")
        itm_s = strikes.get("itm_strike")
        otm_s = strikes.get("otm_strike")
        dotm_s = strikes.get("deep_otm_strike")

        # Confidence: longer prev streak + bigger move = stronger signal
        prev_change_abs = abs(float(streaks.loc[i - 1, "total_change"]))
        new_change_abs = abs(float(streaks.loc[i, "total_change"]))
        conf_score = min(95, 40 + int(streaks.loc[i - 1, "bars"]) * 5 + curr_bars * 8)

        signal_strength = (
            "STRONG" if conf_score >= 75 else "MODERATE" if conf_score >= 50 else "WEAK"
        )

        OptionReversal.objects.create(
            index=index,
            interval=interval,
            reversal_date=reversal_date,
            from_trend=prev_trend,
            to_trend=to_trend,
            prev_streak_days=int(streaks.loc[i - 1, "bars"]),
            new_streak_days=curr_bars,
            prev_change=round(float(streaks.loc[i - 1, "total_change"]), 2),
            new_change=round(float(streaks.loc[i, "total_change"]), 2),
            momentum_bias=signal,
            spot_price=round(spot, 2) if spot else None,
            atm_strike=atm_s,
            itm_strike=itm_s,
            otm_strike=otm_s,
            deep_otm_strike=dotm_s,
            remarks=(
                f"{signal_strength} reversal — {prev_trend}→{to_trend} confirmed after "
                f"{curr_bars}d | prev streak {int(streaks.loc[i-1,'bars'])}d | "
                f"Option Bias: {signal}"
            ),
        )
        reversals.append(reversal_date)

    logger.info("%s: %d confirmed reversals detected.", index, len(reversals))
    return reversals
