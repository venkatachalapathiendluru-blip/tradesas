"""
Night Holding Plan engine — v2 intelligence.

Replaces the old 10-signal voting system with a decision engine
built on top of the v2 signal engine's outputs:

  direction_bias       (BULLISH / BEARISH / SIDEWAYS / REVERSAL_FORMING)
  trade_permission     (BUY_CE / BUY_PE / WAIT / AVOID)
  trend_strength       (0–100)
  closing_pattern      (close_near_low / late_selloff / …)
  scenario             {bullish_prob, bearish_prob, sideways_prob}
  regime               (state-machine-aware)

Plus:
  • EOD structure analysis (intraday trend, closing strength,
    last-60-min momentum, smart money direction)
  • Weighted closing engine  (last 45 min weights > morning)
  • Hard bearish override    (close_near_low + trend → NEVER CE)
  • Trend transition phases  (bullish_to_sideways, …)
  • Historical validation    (similar days from PredictionSnapshot)
  • Confidence anti-inflation (WAIT/AVOID → conf < 50)
"""

import datetime
import logging
import random
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

_STEP = {"NIFTY": 50, "SENSEX": 100, "BANKNIFTY": 100}
def _lot(index: str) -> int:
    try:
        from marketdata.models import get_index_config
        return get_index_config(index.upper())["lot_size"]
    except Exception:
        return {"NIFTY": 65, "SENSEX": 20, "BANKNIFTY": 30}.get(index.upper(), 65)

# ── Transition-phase labels ──────────────────────────────────────────────────
TRANSITION_LABELS = {
    "WEAK_BULLISH__TRENDING_BULLISH": "bullish_acceleration",
    "TRENDING_BEARISH__WEAK_BEARISH": "bearish_fading",
    "WEAK_BULLISH__WEAK_BEARISH": "bullish_to_bearish",
    "WEAK_BEARISH__WEAK_BULLISH": "bearish_to_bullish",
    "TRENDING_BULLISH__SIDEWAYS": "bullish_to_sideways",
    "TRENDING_BEARISH__SIDEWAYS": "bearish_to_sideways",
    "SIDEWAYS__TRENDING_BEARISH": "sideways_to_bearish",
    "SIDEWAYS__TRENDING_BULLISH": "sideways_to_bullish",
    "STRONG_BEARISH__TRENDING_BEARISH": "bearish_acceleration",
    "STRONG_BULLISH__TRENDING_BULLISH": "bullish_acceleration",
    "TRENDING_BULLISH__REVERSAL_FORMING": "dead_cat_bounce",
    "STRONG_BEARISH__REVERSAL_FORMING": "short_covering_bounce",
}

# ── Helpers ──────────────────────────────────────────────────────────────────


def _ema(values: List[float], span: int) -> List[float]:
    if not values or span <= 0:
        return values
    k = 2 / (span + 1)
    ema = [values[0]]
    for v in values[1:]:
        ema.append(v * k + ema[-1] * (1 - k))
    return ema


def _rsi(closes: List[float], period: int = 14) -> float:
    if len(closes) < period + 1:
        return 50.0
    gains, losses = [], []
    for i in range(1, len(closes)):
        d = closes[i] - closes[i - 1]
        gains.append(max(d, 0))
        losses.append(max(-d, 0))
    avg_g = sum(gains[-period:]) / period
    avg_l = sum(losses[-period:]) / period
    if avg_l == 0:
        return 100.0
    return round(100 - 100 / (1 + avg_g / avg_l), 1)


def _macd(closes: List[float]) -> Dict:
    if len(closes) < 27:
        return {"macd": 0, "signal": 0, "hist": 0}
    ema12 = _ema(closes, 12)
    ema26 = _ema(closes, 26)
    macd_line = [m - e for m, e in zip(ema12, ema26)]
    signal_line = _ema(macd_line, 9)
    hist = macd_line[-1] - signal_line[-1]
    return {
        "macd": round(macd_line[-1], 2),
        "signal": round(signal_line[-1], 2),
        "hist": round(hist, 2),
    }


_UPSTOX_INDEX_KEYS = {
    "NIFTY": "NSE_INDEX|Nifty 50",
    "BANKNIFTY": "NSE_INDEX|Nifty Bank",
    "SENSEX": "BSE_INDEX|SENSEX",
}


def _upstox_daily_candles(index: str, days: int = 90) -> List[Dict]:
    """Daily index candles from Upstox (platform token), oldest first."""
    try:
        import datetime as _d
        from urllib.parse import quote

        import requests
        from django.core.cache import cache as _c

        key = _UPSTOX_INDEX_KEYS.get(index.upper())
        token = _c.get("upstox_access_token")
        if not key or not token:
            return []
        to = _d.date.today()
        frm = to - _d.timedelta(days=days)
        r = requests.get(
            f"https://api.upstox.com/v2/historical-candle/{quote(key, safe='')}/day/{to}/{frm}",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            timeout=10,
        )
        if r.status_code != 200:
            return []
        rows = sorted((r.json().get("data") or {}).get("candles") or [], key=lambda x: x[0])
        return [
            {"date": x[0][:10], "open": float(x[1]), "high": float(x[2]),
             "low": float(x[3]), "close": float(x[4]), "volume": int(x[5] or 0)}
            for x in rows if len(x) >= 6
        ]
    except Exception as exc:
        logger.warning("Upstox daily candles failed for %s: %s", index, exc)
        return []


def get_daily_candles(index: str) -> List[Dict]:
    """Daily candles for ``index`` (cached 30 min under nightplan:candles:<IDX>).

    Angel One first, Upstox as fallback — Angel One returns nothing for
    BANKNIFTY, and the cache was only filled when a Night Plan happened to be
    built, which left the secondary-engine trend guards silently disabled
    (no candles → no EMA20 → guard skipped) for most of the session."""
    from django.core.cache import cache as _c

    key = f"nightplan:candles:{index}"
    candles = _c.get(key)
    if candles:
        return candles
    candles = []
    try:
        from optionchain.angelone import fetch_historical_candles

        candles = fetch_historical_candles(index, "ONE_DAY", 60) or []
    except Exception as exc:
        logger.debug("Angel One daily candles failed for %s: %s", index, exc)
    if len(candles) < 20:
        candles = _upstox_daily_candles(index) or candles
    if candles:
        _c.set(key, candles, 1800)  # 30-min TTL
    return candles


def _compute_technicals(candles: List[Dict]) -> Dict:
    if not candles or len(candles) < 10:
        return {}
    closes = [c["close"] for c in candles]
    highs = [c["high"] for c in candles]
    lows = [c["low"] for c in candles]
    ema20_series = _ema(closes, 20)
    ema50_series = _ema(closes, 50)
    rsi = _rsi(closes)
    macd = _macd(closes)
    last = candles[-1]
    prev = candles[-2] if len(candles) >= 2 else last
    h, lo, c_prev = prev["high"], prev["low"], prev["close"]
    P = (h + lo + c_prev) / 3
    trs = [
        max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1]),
        )
        for i in range(1, len(closes))
    ]
    atr20 = round(sum(trs[-20:]) / min(len(trs), 20), 1)
    week_high = max(c["high"] for c in candles[-5:])
    week_low = min(c["low"] for c in candles[-5:])
    prev2 = candles[-2] if len(candles) >= 2 else last
    return {
        "close": round(last["close"], 2),
        "open": round(last["open"], 2),
        "high": round(last["high"], 2),
        "low": round(last["low"], 2),
        "prev_close": round(
            prev2["close"], 2
        ),  # yesterday's close — key for close-dir override
        "ema20": round(ema20_series[-1], 2) if len(ema20_series) > 0 else 0,
        "ema50": round(ema50_series[-1], 2) if len(ema50_series) > 0 else 0,
        "rsi": rsi,
        "macd": macd,
        "atr20": atr20,
        "pivot": round(P, 0),
        "r1": round(2 * P - lo, 0),
        "r2": round(P + (h - lo), 0),
        "s1": round(2 * P - h, 0),
        "s2": round(P - (h - lo), 0),
        "week_high": round(week_high, 0),
        "week_low": round(week_low, 0),
        "day_change_pct": round((last["close"] - last["open"]) / last["open"] * 100, 2),
        "candles": candles[-20:],
    }


# ── EOD structure analysis ──────────────────────────────────────────────────


def _analyze_eod_structure(
    closing_pattern: str,
    day_change_pct: float,
    range_pos: Optional[float],
    direction_bias: str,
    regime: str,
    trend_strength: float,
) -> Dict:
    """Analyse end-of-day market structure."""
    # Intraday trend
    if day_change_pct > 0.5:
        intraday_trend = "BULLISH"
    elif day_change_pct < -0.5:
        intraday_trend = "BEARISH"
    elif abs(day_change_pct) < 0.2:
        intraday_trend = "FLAT"
    else:
        intraday_trend = "MILD_" + ("BULLISH" if day_change_pct > 0 else "BEARISH")

    # Closing strength
    if closing_pattern in ("power_close", "close_near_high", "late_recovery"):
        closing_strength = "STRONG"
    elif closing_pattern in (
        "bearish_close_near_low",
        "close_near_low",
        "late_selloff",
    ):
        closing_strength = "WEAK"
    elif closing_pattern in ("short_covering", "reversal_close"):
        closing_strength = "REVERSAL"
    elif closing_pattern == "weak_close":
        closing_strength = "INDECISIVE"
    else:
        closing_strength = "NEUTRAL"

    # Last 60 min momentum (inferred from closing_pattern + range_pos)
    if closing_pattern == "late_selloff":
        last_60m = "AGGRESSIVE_SELLING"
    elif closing_pattern == "short_covering":
        last_60m = "SHORT_COVERING"
    elif closing_pattern == "late_recovery":
        last_60m = "BUYING_INTO_CLOSE"
    elif closing_pattern in ("close_near_low", "bearish_close_near_low"):
        last_60m = "SELLING_PRESSURE"
    elif closing_pattern == "reversal_close":
        last_60m = "REVERSAL"
    else:
        last_60m = "NEUTRAL"

    # Smart money direction (inferred from where we closed in the range)
    if range_pos is not None:
        if range_pos > 0.7:
            smart_money = "BULLISH"  # smart money accumulated, closed high
        elif range_pos < 0.3:
            smart_money = "BEARISH"  # smart money distributed, closed low
        elif 0.4 < range_pos < 0.6:
            smart_money = "NEUTRAL"
        else:
            smart_money = "MIXED"
    else:
        smart_money = direction_bias

    # Continuation probability (if closing strength matches direction bias)
    if intraday_trend == direction_bias and closing_strength in ("STRONG", "WEAK"):
        continuation_prob = min(85, 50 + trend_strength * 0.4)
    elif closing_strength == "REVERSAL":
        continuation_prob = max(20, 50 - trend_strength * 0.3)
    else:
        continuation_prob = 50

    # Transition phase
    transition_phase = _detect_transition_phase(regime, closing_pattern, intraday_trend)

    return {
        "intraday_trend": intraday_trend,
        "closing_strength": closing_strength,
        "last_60m_momentum": last_60m,
        "smart_money_direction": smart_money,
        "continuation_probability": round(continuation_prob, 1),
        "transition_phase": transition_phase,
    }


def _detect_transition_phase(
    regime: str, closing_pattern: str, intraday_trend: str
) -> str:
    """Detect trend transition phase from closing behaviour."""
    if regime in ("STRONG_BEARISH", "TRENDING_BEARISH") and closing_pattern in (
        "close_near_low",
        "bearish_close_near_low",
        "late_selloff",
    ):
        return "bearish_acceleration"
    if regime == "REVERSAL_FORMING" and closing_pattern in (
        "short_covering",
        "late_recovery",
    ):
        return "short_covering_bounce"
    if regime in ("STRONG_BULLISH", "TRENDING_BULLISH") and closing_pattern in (
        "bearish_close_near_low",
        "late_selloff",
    ):
        return "bullish_to_sideways"
    if (
        regime == "SIDEWAYS"
        and intraday_trend == "BEARISH"
        and closing_pattern in ("close_near_low", "bearish_close_near_low")
    ):
        return "sideways_to_bearish"
    if (
        regime == "SIDEWAYS"
        and intraday_trend == "BULLISH"
        and closing_pattern in ("close_near_high", "power_close")
    ):
        return "sideways_to_bullish"
    if (
        regime in ("TRENDING_BULLISH", "STRONG_BULLISH")
        and closing_pattern == "weak_close"
    ):
        return "bullish_fading"
    if (
        regime in ("TRENDING_BEARISH", "STRONG_BEARISH")
        and closing_pattern == "short_covering"
    ):
        return "dead_cat_bounce"
    return "no_transition"


# ── Hard bearish override ───────────────────────────────────────────────────


def _apply_hard_bearish_override(
    direction_bias: str,
    trade_permission: str,
    closing_pattern: str,
    scenario: Dict,
    eod: Dict,
    trend_strength: float,
    bear_score: float,
    bull_score: float,
) -> tuple:
    """Apply hard bearish override rules.

    Returns (updated_direction_bias, updated_trade_permission, wait_reason, confidence_cap).
    """
    bearish_closes = ("close_near_low", "bearish_close_near_low", "late_selloff")
    bear_bull_diff = bear_score - bull_score

    override_triggered = False
    wait_reason = ""
    confidence_cap = 100

    # Condition: close near low + bearish bias + bear_score > bull_score + EOD bearish
    if (
        closing_pattern in bearish_closes
        and direction_bias == "BEARISH"
        and bear_bull_diff > 5
        and eod.get("smart_money_direction") == "BEARISH"
    ):

        override_triggered = True
        # Scenario check: if bearish probability is dominant
        bear_prob = scenario.get("bearish_prob", 0)
        if bear_prob > 50 and trade_permission in ("BUY_CE", "BUY_PE"):
            # Force BUY PE if bearish profile
            trade_permission = "BUY_PE"
            direction_bias = "BEARISH"
            wait_reason = ""
            confidence_cap = 90
        elif trade_permission == "BUY_CE":
            # NEVER BUY CE in bearish close condition
            trade_permission = "AVOID" if trend_strength < 30 else "WAIT"
            wait_reason = "bearish_close_override_avoid_ce"
            confidence_cap = 35

    # Condition: late selloff detected
    if closing_pattern == "late_selloff" and trade_permission == "BUY_CE":
        trade_permission = "AVOID"
        wait_reason = "late_selloff_override_avoid_ce"
        confidence_cap = 30
        override_triggered = True

    # Condition: persistent put buildup
    if (
        eod.get("last_60m_momentum") == "AGGRESSIVE_SELLING"
        and trade_permission == "BUY_CE"
    ):
        trade_permission = "AVOID"
        wait_reason = "aggressive_selling_avoid_ce"
        confidence_cap = 25
        override_triggered = True

    if not override_triggered:
        confidence_cap = 100

    return direction_bias, trade_permission, wait_reason, confidence_cap


# ── Historical validation ───────────────────────────────────────────────────


def _query_historical_validation(
    index: str, closing_pattern: str, direction_bias: str, regime: str, dte: int
) -> Dict:
    """Query PredictionSnapshot for similar days and their outcomes."""
    from optionchain.models import PredictionSnapshot, SignalOutcome

    result = {
        "similar_days": 0,
        "next_day_bullish": 0,
        "next_day_bearish": 0,
        "accuracy": 0,
        "outcome_counts": {},
    }

    try:
        # Find similar patterns: same index, same closing_pattern, same regime
        similar = (
            PredictionSnapshot.objects.filter(
                index_name=index.upper(),
                closing_pattern=closing_pattern,
                market_regime=regime,
            )
            .select_related("outcome")
            .order_by("-timestamp")[:100]
        )

        similar_count = similar.count()
        if similar_count < 1:
            return result

        result["similar_days"] = similar_count

        # Count outcomes
        favorable = 0
        adverse = 0
        flat = 0
        for snap in similar:
            if hasattr(snap, "outcome") and snap.outcome:
                o = snap.outcome
                if o.result == "FAVORABLE":
                    favorable += 1
                elif o.result == "ADVERSE":
                    adverse += 1
                else:
                    flat += 1

        total_outcomes = favorable + adverse + flat
        if total_outcomes > 0:
            result["next_day_bullish"] = round(favorable / total_outcomes * 100, 1)
            result["next_day_bearish"] = round(adverse / total_outcomes * 100, 1)
            result["accuracy"] = round(favorable / total_outcomes * 100, 1)
            result["outcome_counts"] = {
                "favorable": favorable,
                "adverse": adverse,
                "flat": flat,
            }

    except Exception as e:
        logger.warning("Historical validation query failed: %s", e)

    return result


# ── Confidence anti-inflation ──────────────────────────────────────────────


def _compute_night_confidence(
    raw_confidence: float,
    trade_permission: str,
    direction_bias: str,
    trend_strength: float,
    scenario: Dict,
    eod: Dict,
    confidence_cap: float = 100,
) -> tuple:
    """Compute anti-inflated confidence for the night plan.

    Returns (confidence, confidence_label).
    """
    conf = raw_confidence

    # Apply confidence cap from overrides
    conf = min(conf, confidence_cap)

    # WAIT / AVOID states: confidence must stay below 50
    wait_states = (
        "WAIT",
        "WAIT_SIDEWAYS",
        "WAIT_VOLATILE",
        "WAIT_LATE_SESSION",
        "WAIT_WEAK_TREND",
        "AVOID",
    )
    trap_states = ("WAIT_EXPIRY_TRAP", "WAIT_REVERSAL_FORMING")

    if trade_permission in wait_states:
        conf = min(conf, 45)
    elif trade_permission in trap_states:
        conf = min(conf, 40)
    elif direction_bias == "NEUTRAL":
        conf = min(conf, 50)

    # Weak trend: confidence cap at 55
    if trend_strength < 20:
        conf = min(conf, 55)

    # Contradictory EOD: confidence cap at 60
    if eod.get("transition_phase") in (
        "bullish_to_sideways",
        "bullish_fading",
        "bearish_fading",
    ):
        conf = min(conf, 60)

    # Ensure confidence is an integer for display
    conf = max(0, min(100, int(round(conf))))

    # Label
    if conf >= 80:
        label = "HIGH"
    elif conf >= 65:
        label = "MEDIUM"
    elif conf >= 40:
        label = "LOW"
    else:
        label = "VERY_LOW"

    return conf, label


# ── Trade setup (overnight) ────────────────────────────────────────────────


def _build_trade_setup(
    trade_permission: str,
    atm: int,
    step: int,
    atm_ce: float,
    atm_pe: float,
    lot: int,
    dte: int,
) -> Optional[Dict]:
    """Build overnight trade recommendation."""
    if trade_permission not in ("BUY_CE", "BUY_PE"):
        return None

    option_side = trade_permission.replace("BUY_", "")
    side_str = "CE" if option_side == "CE" else "PE"
    prem = atm_ce if side_str == "CE" else atm_pe
    prem_est = False

    # Fallback: Black-Scholes ATM premium estimate when live data unavailable
    if (not prem or prem <= 0) and atm > 0 and dte >= 0:
        prem_est = True
        try:
            import math
            from marketdata.models_indicators import VIXIndicator

            vix_row = VIXIndicator.objects.order_by("-date").first()
            vix_val = float(vix_row.vix_value) if vix_row else 15.0
            days_use = max(dte, 1)
            prem = (atm * vix_val / 100 * math.sqrt(days_use / 365)) / 2.5
            prem = round(max(prem, 30), 1)
        except Exception:
            prem = 0

    if not prem or prem <= 0:
        return None

    strike = atm
    sl = round(prem * 0.75, 1)  # 25% SL — exit when option loses 25% of value
    t1 = round(prem * 1.35, 1)  # 35% target
    t2 = round(prem * 1.65, 1)  # 65% target
    t3 = round(prem * 2.50, 1)  # 150% moonshot
    entry_lo = round(prem * 0.97, 1)
    entry_hi = round(prem * 1.03, 1)
    be = round(strike + prem if side_str == "CE" else strike - prem, 1)
    rr = round((t1 - prem) / max(prem - sl, 1), 2) if prem > sl else 0

    return {
        "side": side_str,
        "strike": strike,
        "prem": round(prem, 2),
        "prem_est": prem_est,  # True = formula estimate, NOT a live LTP
        "entry_lo": entry_lo,
        "entry_hi": entry_hi,
        "sl": sl,
        "t1": t1,
        "t2": t2,
        "t3": t3,
        "breakeven": be,
        "rr": rr,
        "capital": round(prem * lot, 0),
        "lot": lot,
    }


# ── Risk rules ─────────────────────────────────────────────────────────────


def _risk_rules(
    direction_bias: str,
    trade_permission: str,
    dte: int,
    vix: float,
    conf: int,
    closing_pattern: str,
) -> List[str]:
    """Return overnight-specific risk management rules."""
    rules = []

    if trade_permission in (
        "WAIT",
        "AVOID",
        "WAIT_SIDEWAYS",
        "WAIT_VOLATILE",
        "WAIT_LATE_SESSION",
        "WAIT_WEAK_TREND",
        "WAIT_EXPIRY_TRAP",
        "WAIT_REVERSAL_FORMING",
    ):
        rules.append(
            f"Trade permission is {trade_permission} — no overnight position recommended."
        )
        rules.append("Monitor opening at 9:15 AM for fresh directional cues.")
        return rules

    if trade_permission in ("BUY_CE", "BUY_PE"):
        side = trade_permission.replace("BUY_", "")
        rules.append(
            f"Buy {side} only within the entry zone — avoid chasing above the top of the entry zone."
        )
        rules.append("Set hard stop-loss in your broker app — do NOT hold without SL.")

    rules.append(
        "SL at 25% of premium — exit immediately if premium drops 25% from your entry price."
    )

    if dte <= 1:
        rules.append(
            "EXPIRY tomorrow — theta destroys premium rapidly. Exit by 10:30 AM."
        )
    elif dte <= 3:
        rules.append(f"Expiry in {dte} days — exit by 10:30 AM if T1 not hit.")

    if vix > 20:
        rules.append(f"VIX {vix:.1f} is high — premiums are expensive. Use 1 lot only.")

    if closing_pattern in ("close_near_low", "bearish_close_near_low"):
        rules.append(
            "Today closed near the low — be prepared for a possible gap-down opening."
        )

    rules.append(
        "Check GIFT Nifty at 8:45 AM — adjust or exit if gap is opposite direction."
    )
    return rules


# ── Global cues ────────────────────────────────────────────────────────────


def _fetch_global_cues() -> List[Dict]:
    """Fetch US/SGX cues via yfinance (best effort). Cached 10min."""
    from django.core.cache import cache as _cache

    _key = "nightplan:global_cues"
    _hit = _cache.get(_key)
    if _hit is not None:
        return _hit

    cues = []
    try:
        import yfinance as yf

        tickers = {
            "Nifty 50 (NSE)": "^NSEI",
            "Dow Jones": "^DJI",
            "NASDAQ": "^IXIC",
            "S&P 500": "^GSPC",
            "Crude Oil": "CL=F",
            "USD/INR": "USDINR=X",
        }
        for name, sym in tickers.items():
            try:
                t = yf.Ticker(sym)
                info = t.fast_info
                price = getattr(info, "last_price", None) or 0
                prev = getattr(info, "previous_close", None) or price
                if price and prev:
                    chg_pct = round((price - prev) / prev * 100, 2)
                    cues.append(
                        {
                            "name": name,
                            "price": round(price, 2),
                            "chg_pct": chg_pct,
                            "bias": (
                                "BULLISH"
                                if chg_pct > 0.2
                                else ("BEARISH" if chg_pct < -0.2 else "NEUTRAL")
                            ),
                        }
                    )
            except Exception:
                pass
    except Exception:
        pass
    _cache.set(_key, cues, 600)  # 10-min TTL
    return cues


# ── Macro event checker ────────────────────────────────────────────────────


def _macro_event_check() -> Optional[Dict]:
    """
    Returns a high-impact macro event dict if one falls tonight/tomorrow,
    or None.  Covers Fed FOMC and RBI MPC.

    Returned dict:
        {
            "name":    "FOMC Rate Decision",
            "urgency": "danger" | "warning" | "info",
            "label":   "FED MEETING TONIGHT",
            "note":    "...",
            "days_to": 0 | 1,
        }
    """
    today = datetime.date.today()

    # ── FOMC 2026 statement dates (Day 2 of each 2-day meeting) ──
    _fomc_statement_dates = [
        datetime.date(2026, 1, 29),
        datetime.date(2026, 3, 19),
        datetime.date(2026, 4, 29),
        datetime.date(2026, 6, 18),  # ← statement tomorrow for Jun 17 hold
        datetime.date(2026, 7, 29),
        datetime.date(2026, 9, 16),
        datetime.date(2026, 10, 28),
        datetime.date(2026, 12, 9),
    ]

    # ── RBI MPC 2026 statement dates ──
    from accounts.market_events import event_dates

    _rbi_statement_dates = event_dates("RBI_MPC")

    # Check if holding tonight → statement lands overnight or next open
    for fd in sorted(_fomc_statement_dates):
        days_to = (fd - today).days
        if days_to == 1:
            # Overnight hold — Fed statement drops ~2 AM IST (US 2 PM EDT)
            return {
                "name": "Fed FOMC Rate Decision",
                "urgency": "danger",
                "label": "⚠ FED MEETING TONIGHT — EXTREME RISK",
                "note": (
                    "Fed rate decision releases tonight (~2 AM IST / US 2 PM EDT). "
                    "Markets can gap ±1-2% at open. "
                    "Avoid all overnight option positions tonight."
                ),
                "days_to": 1,
                "flag": "FOMC",
            }
        if days_to == 0:
            # Today is the statement day itself
            return {
                "name": "Fed FOMC Rate Decision",
                "urgency": "danger",
                "label": "⚠ FED STATEMENT DAY",
                "note": (
                    "Fed rate decision today. Indian markets may see sharp volatility "
                    "in early trade tomorrow due to US reaction overnight. "
                    "Reduce overnight exposure significantly."
                ),
                "days_to": 0,
                "flag": "FOMC",
            }

    for rd in sorted(_rbi_statement_dates):
        days_to = (rd - today).days
        if days_to == 1:
            return {
                "name": "RBI MPC Rate Decision",
                "urgency": "warning",
                "label": "⚠ RBI MPC DECISION TOMORROW",
                "note": (
                    "RBI rate decision tomorrow. Markets may gap on open. "
                    "Avoid overnight positions or reduce size to 50%."
                ),
                "days_to": 1,
                "flag": "RBI",
            }
        if days_to == 0:
            return {
                "name": "RBI MPC Rate Decision",
                "urgency": "danger",
                "label": "⚠ RBI MPC DECISION DAY",
                "note": (
                    "Rate decision today. Wait for post-announcement direction before entering. "
                    "Avoid carrying overnight positions."
                ),
                "days_to": 0,
                "flag": "RBI",
            }

    return None


# ── Risk level ─────────────────────────────────────────────────────────────


def _risk_level(
    vix: float,
    dte: int,
    closing_pattern: str,
    trade_permission: str,
    macro_event: Optional[Dict] = None,
) -> str:
    """Derive overall risk level."""
    if macro_event and macro_event.get("urgency") == "danger":
        return "EXTREME"
    if trade_permission in ("AVOID",):
        return "EXTREME"
    if vix > 22:
        return "HIGH"
    if trade_permission in ("WAIT_VOLATILE", "WAIT_EXPIRY_TRAP"):
        return "HIGH"
    if dte <= 1:
        return "HIGH"
    if macro_event and macro_event.get("urgency") == "warning":
        return "HIGH"
    if vix > 18:
        return "MODERATE"
    if trade_permission in ("BUY_CE", "BUY_PE") and dte > 3:
        return "LOW"
    return "MODERATE"


# ── Main entry point ───────────────────────────────────────────────────────


# Long enough to span weekends and holiday runs; the session tag, not the TTL,
# decides whether a frozen copy is still current.
FROZEN_PLAN_TTL = 60 * 60 * 24 * 6


def _freeze_state(now_ist):
    """(in_session, session_tag) for the overnight-plan freeze.

    in_session uses the exchange calendar, not the weekday: a holiday
    "session" recomputed on stale data and overwrote the good frozen plan.
    session_tag is the trading day whose plan is current — today while in
    session, else the last session that closed.
    """
    from marketdata.holidays import is_trading_day
    from marketdata.overnight_monitor import last_india_close

    mins = now_ist.hour * 60 + now_ist.minute
    in_session = is_trading_day(now_ist.date()) and 555 <= mins <= 935  # 9:15–15:35
    tag = now_ist.date() if in_session else last_india_close(now_ist).date()
    return in_session, tag.isoformat()


def _valid_frozen(frozen, session_tag):
    """The frozen plan if it belongs to ``session_tag`` (untagged legacy copies pass)."""
    if frozen and frozen.get("frozen_session", session_tag) == session_tag:
        return frozen
    return None


def compute_night_plan(index: str = "NIFTY", gift_nifty_pct: float = None) -> Dict:
    """
    Returns the complete overnight holding plan dict.

    Relies on:
      1. v2 signal engine output from data_cache (live, every 3s)
      2. Historical candles for technicals
      3. Historical outcome data
    """
    index = index.upper()
    step = _STEP.get(index, 50)
    lot = _lot(index)
    now = datetime.datetime.now()

    from django.core.cache import cache as _cache

    # ── Session freeze ───────────────────────────────────────────────────
    # The overnight plan is a 3 PM product. Recomputing it at 2 AM on a
    # closed market (stale chain + drifting global cues) flipped borderline
    # calls overnight (Jul 9: BUY CE at close → BUY PE by 2 AM) — the swing
    # brief and war-room card looked unstable and contradicted the last
    # real signal. Outside market hours, serve the plan frozen at the last
    # in-session computation; recompute only if no frozen copy exists
    # (cold cache after a restart).
    import pytz as _np_pytz

    _now_ist = datetime.datetime.now(_np_pytz.timezone("Asia/Kolkata"))
    _in_session, _session_tag = _freeze_state(_now_ist)
    _frozen_key = f"night_plan_frozen:{index}"
    if not _in_session:
        _frozen = _valid_frozen(_cache.get(_frozen_key), _session_tag)
        if _frozen:
            # Trade levels stay frozen at the session's plan; the event alert
            # is calendar-based, so refresh it (a frozen copy kept "RBI
            # decision TOMORROW" after the 2026-10-07 date fix).
            _frozen = dict(_frozen)
            _old_ev, _new_ev = _frozen.get("macro_event"), _macro_event_check()
            _rules = [r for r in (_frozen.get("risk_rules") or []) if not _old_ev or r != _old_ev.get("note")]
            if _new_ev:
                _rules.insert(0, _new_ev["note"])
            _frozen.update(macro_event=_new_ev, risk_rules=_rules)
            return _frozen

    # ── 1. Historical candles (cached 30min — daily candles change slowly) ──

    candles = get_daily_candles(index)
    tech = _compute_technicals(candles or [])

    # ── 2. v2 signal engine output (from data_cache) ────────────
    from optionchain import data_cache

    live = data_cache.get(index) or {}
    if not live.get("spot"):
        try:
            import redis as _redis, json as _json

            _r = _redis.Redis(host="localhost", port=6379, db=0, decode_responses=True)
            _raw = _r.get(f"oc:{index}") or _r.get(f"optionchain:{index}")
            if _raw:
                live = _json.loads(_raw)
        except Exception:
            pass
    if not live.get("spot"):
        try:
            import urllib.request as _ur, json as _json

            _url = (
                f"http://127.0.0.1:8002/marketdata/api/realtime/?index={index}&full=1"
            )
            with _ur.urlopen(_url, timeout=4) as resp:
                live = _json.loads(resp.read())
        except Exception:
            pass

    spot = float(live.get("spot") or tech.get("close") or 0)
    vix = float(live.get("vix") or 15.0)
    pcr = float(live.get("pcr") or 1.0)
    max_pain = float(live.get("max_pain") or 0)
    atm = int(round(spot / step) * step) if spot else int(live.get("atm") or 0)
    ce_wall = int(live.get("ce_wall") or atm + step * 5)
    pe_wall = int(live.get("pe_wall") or atm - step * 5)
    atm_ce = float(live.get("atm_ce") or live.get("atm_ce_ltp") or 0)
    atm_pe = float(live.get("atm_pe") or live.get("atm_pe_ltp") or 0)
    expiry = live.get("expiry", "")
    try:
        if expiry:
            exp_date = datetime.datetime.strptime(expiry, "%d-%b-%Y").date()
            dte = max((exp_date - now.date()).days, 0)
        else:
            dte = 0
    except Exception:
        dte = 0

    # ── 3. Extract v2 signal engine fields ─────────────────────
    d = live.get("signal") or live.get("v2_signal") or {}

    direction_bias = d.get("direction_bias", "NEUTRAL")
    trade_permission = d.get("trade_permission", "WAIT")
    trend_strength = float(d.get("trend_strength", 0))
    raw_confidence = float(d.get("confidence", 50))
    closing_pattern = d.get("closing_pattern", "unknown")
    scenario = d.get("scenario", {})
    market_regime = d.get("regime", "SIDEWAYS")
    regime_transitions = d.get("regime_transitions", [])
    wait_reason = d.get("wait_reason", "")
    bull_score = float(d.get("bull_score") or 0)
    bear_score = float(d.get("bear_score") or 0)
    signal_details = d.get("signal_details", [])
    signal_version = d.get("version", "v2.0")

    # Derive bull/bear scores from direction_score if the cache didn't supply them
    # (older cache entries pre-date the fix that added bull_score/bear_score to the output).
    if bull_score == 0 and bear_score == 0:
        direction_score = float(d.get("direction_score") or 0)
        if direction_score >= 0:
            bull_score = min(100, 50 + direction_score / 2)
            bear_score = max(0, 50 - direction_score / 2)
        else:
            bear_score = min(100, 50 - direction_score / 2)
            bull_score = max(0, 50 + direction_score / 2)

    # Recompute scenario only when we have real bull/bear scores.
    # Avoid overwriting the accurate cache scenario with a 50/50-default result.
    if bull_score != bear_score:
        try:
            from optionchain.signal_engine_v2 import compute_scenario_probs

            scenario = compute_scenario_probs(bull_score, bear_score, trend_strength)
        except Exception:
            pass  # keep cached scenario as fallback

    # Sync direction_bias with trade_permission — they can desync when
    # different cache update cycles produce contradictory fields.
    if trade_permission == "BUY_CE" and direction_bias in (
        "MILD_BEARISH",
        "BEARISH",
        "NEUTRAL",
    ):
        direction_bias = "MILD_BULLISH"
    elif trade_permission == "BUY_PE" and direction_bias in (
        "MILD_BULLISH",
        "BULLISH",
        "NEUTRAL",
    ):
        direction_bias = "MILD_BEARISH"

    # Fallback: compute from live data if v2 signal not available
    if not d or not d.get("direction_bias"):
        from optionchain.signal_engine_v2 import compute_signal_v2

        v2 = compute_signal_v2(
            spot=spot,
            atm=atm,
            pcr=pcr,
            vix=vix,
            step=step,
            chain_map={},
            max_pain=max_pain,
            expiry=expiry,
            index=index,
            atm_ce=atm_ce,
            atm_pe=atm_pe,
            ce_wall=ce_wall,
            pe_wall=pe_wall,
            day_open=tech.get("open"),
            day_high=tech.get("high"),
            day_low=tech.get("low"),
            prev_close=tech.get("close"),
            hour=now.hour,
            minute=now.minute,
        )
        direction_bias = v2.get("direction_bias", "NEUTRAL")
        trade_permission = v2.get("trade_permission", "WAIT")
        trend_strength = float(v2.get("trend_strength", 0))
        raw_confidence = float(v2.get("confidence", 50))
        closing_pattern = v2.get("closing_pattern", "unknown")
        scenario = v2.get("scenario", {})
        market_regime = v2.get("regime", "SIDEWAYS")
        regime_transitions = v2.get("regime_transitions", [])
        wait_reason = v2.get("wait_reason", "")
        bull_score = float(v2.get("bull_score", 50))
        bear_score = float(v2.get("bear_score", 50))
        signal_details = v2.get("signal_details", [])

    # ── 4. Expiry day detection & handling ────────────────────────
    # The live cache may have already rolled to next expiry. Detect expiry
    # day explicitly using the expiry calendar so we don't miss it.
    is_expiry_day = False
    try:
        from optionchain.services import _next_expiry as _ne

        _today_exp = _ne(index, 0)
        if _today_exp == now.date():
            is_expiry_day = True
    except Exception:
        pass

    # On expiry day the night plan ALWAYS uses next expiry — today's options
    # expire at 3:30 PM and cannot be held overnight regardless of the hour.
    if is_expiry_day or dte == 0:
        # Fallback: live cache had DTE=0 but expiry calendar didn't flag expiry day.
        # Switch to next expiry for overnight planning.
        try:
            from optionchain.services import _next_expiry

            exp_date = _next_expiry(index, 1)
            next_expiry_str = exp_date.strftime("%d-%b-%Y").upper()
            dte = max((exp_date - now.date()).days, 0)
            expiry = next_expiry_str
            # The generic services.fetch_option_chain ignores the requested
            # expiry on a chain miss and falls back to today's data_cache — on
            # expiry day that silently returns 0DTE premiums (e.g. ~₹10 for a
            # 41-pt OTM put) for a 7-DTE option, which priced the overnight
            # plan at impossible levels. Fetch the SPECIFIC next-week chain
            # from Upstox first (honours expiry_date), services as fallback.
            _opt_data = None
            try:
                from optionchain.upstox import fetch_option_chain as _ufc

                _ures = _ufc(index, expiry)
                if _ures:
                    _opt_data = _ures[0]
            except Exception:
                _opt_data = None
            if not _opt_data:
                from optionchain.services import fetch_option_chain as _sfc

                _sres = _sfc(index, expiry)
                if _sres:
                    _opt_data = _sres[0]
            if _opt_data:
                _next_atm = round(spot / step) * step if spot else 0
                _next_chain = {}
                for _row in _opt_data:
                    _k = int(_row["strikePrice"])
                    _next_chain[_k] = {
                        "ce": round(float(_row.get("call_ltp") or 0), 2),
                        "pe": round(float(_row.get("put_ltp") or 0), 2),
                    }
                _atm_row = _next_chain.get(_next_atm, {})
                if _atm_row.get("ce"):
                    atm_ce = _atm_row["ce"]
                if _atm_row.get("pe"):
                    atm_pe = _atm_row["pe"]
        except Exception:
            pass

    # ── 5. EOD structure analysis ──────────────────────────────
    day_h = tech.get("high") or spot
    day_l = tech.get("low") or spot
    day_range = day_h - day_l
    range_pos = (spot - day_l) / day_range if day_range > 0 else 0.5
    day_chg = tech.get("day_change_pct", 0)

    eod = _analyze_eod_structure(
        closing_pattern=closing_pattern,
        day_change_pct=day_chg,
        range_pos=range_pos,
        direction_bias=direction_bias,
        regime=market_regime,
        trend_strength=trend_strength,
    )

    # ── 6a. Weak trend gate — no trade if trend is too weak to be directional ──
    # trend_strength < 15 = essentially random walk; conf < 55 = coin flip.
    if (
        trade_permission in ("BUY_CE", "BUY_PE")
        and trend_strength < 15
        and raw_confidence < 55
    ):
        trade_permission = "WAIT_WEAK_TREND"
        direction_bias = "SIDEWAYS"
        wait_reason = f"Trend too weak ({trend_strength:.0f}/100) — no reliable direction for overnight hold."
        conf_cap = 45
    else:
        conf_cap = 100

    # ── 6b. Close-direction HARD override — runs LAST, always wins ────────
    # Backtest (90 days): negative close → PE wins 13/13; positive → CE wins 34/34.
    # Use actual close candle price (not live spot) for accuracy.
    # UNCONDITIONAL: overrides WAIT, WAIT_WEAK_TREND, and wrong-direction signals.
    _today_close = tech.get("close") or spot  # actual daily close candle
    _prev_close_p = tech.get("prev_close") or 0
    if _prev_close_p and _today_close:
        _close_chg = (_today_close - _prev_close_p) / _prev_close_p * 100
        if _close_chg < -0.10:
            trade_permission = "BUY_PE"
            direction_bias = "MILD_BEARISH"
            wait_reason = f"Close-dir rule: {_close_chg:+.2f}% (close {_today_close:.0f} < prev {_prev_close_p:.0f}) — PE overnight"
            conf_cap = max(conf_cap, 60)
        elif _close_chg > 0.10:
            trade_permission = "BUY_CE"
            direction_bias = "MILD_BULLISH"
            wait_reason = f"Close-dir rule: {_close_chg:+.2f}% (close {_today_close:.0f} > prev {_prev_close_p:.0f}) — CE overnight"
            conf_cap = max(conf_cap, 60)

    # ── 6. Apply hard bearish override ─────────────────────────
    direction_bias, trade_permission, override_reason, _new_cap = (
        _apply_hard_bearish_override(
            direction_bias,
            trade_permission,
            closing_pattern,
            scenario,
            eod,
            trend_strength,
            bear_score,
            bull_score,
        )
    )
    conf_cap = min(conf_cap, _new_cap)
    if override_reason:
        wait_reason = override_reason

    # ── 7. Historical validation ──────────────────────────────
    historical = _query_historical_validation(
        index,
        closing_pattern,
        direction_bias,
        market_regime,
        dte,
    )

    # ── 8. Confidence (anti-inflated) ──────────────────────────
    confidence, conf_label = _compute_night_confidence(
        raw_confidence,
        trade_permission,
        direction_bias,
        trend_strength,
        scenario,
        eod,
        conf_cap,
    )

    # ── 8b. GIFT Nifty confidence nudge ────────────────────────
    # Significant gap (>0.15%) aligned with trade direction boosts confidence;
    # opposition reduces it. Capped to avoid over-reliance on single signal.
    _gift_nifty_aligned = False
    _gift_nifty_opposed = False
    if gift_nifty_pct is not None and abs(gift_nifty_pct) > 0.15:
        if trade_permission == "BUY_CE" and gift_nifty_pct > 0:
            confidence = min(confidence + 5, 75)
            _gift_nifty_aligned = True
        elif trade_permission == "BUY_PE" and gift_nifty_pct < 0:
            confidence = min(confidence + 5, 75)
            _gift_nifty_aligned = True
        elif trade_permission in ("BUY_CE", "BUY_PE"):
            confidence = max(confidence - 5, 30)
            _gift_nifty_opposed = True
    confidence = int(round(confidence))

    # ── 8c. Macro event check (Fed/RBI) ────────────────────────
    macro_event = _macro_event_check()
    if macro_event and macro_event.get("urgency") == "danger":
        # Hard cap confidence at 40% when high-impact event is overnight
        confidence = min(confidence, 40)

    # ── 9. Trade setup ─────────────────────────────────────────
    trade = _build_trade_setup(trade_permission, atm, step, atm_ce, atm_pe, lot, dte)

    # ── 10. Risk level ────────────────────────────────────────
    risk = _risk_level(vix, dte, closing_pattern, trade_permission, macro_event)

    # ── 11. Key levels ────────────────────────────────────────
    key_levels = {
        "support_strong": tech.get("s2", 0),
        "support": tech.get("s1", 0),
        "pivot": tech.get("pivot", 0),
        "resistance": tech.get("r1", 0),
        "resistance_strong": tech.get("r2", 0),
        "week_high": tech.get("week_high", 0),
        "week_low": tech.get("week_low", 0),
        "ce_wall": ce_wall,
        "pe_wall": pe_wall,
        "max_pain": max_pain,
    }

    # ── 12. Risk rules ────────────────────────────────────────
    risk_rules = _risk_rules(
        direction_bias, trade_permission, dte, vix, confidence, closing_pattern
    )
    if macro_event:
        risk_rules.insert(0, macro_event["note"])
    if (
        gift_nifty_pct is not None
        and _gift_nifty_opposed
        and trade_permission in ("BUY_CE", "BUY_PE")
    ):
        _gn_side = "CE" if trade_permission == "BUY_CE" else "PE"
        risk_rules.insert(
            0,
            f"GIFT Nifty {gift_nifty_pct:+.2f}% opposes {_gn_side} direction — reduce size or wait for gap fill confirmation at 9:15 AM.",
        )

    # ── 13. Global cues ────────────────────────────────────────
    global_cues = _fetch_global_cues()

    # ── Next trading day (skip weekends) ─────────────────────────
    _next_td = now.date() + datetime.timedelta(days=1)
    while _next_td.weekday() >= 5:  # 5=Sat, 6=Sun
        _next_td += datetime.timedelta(days=1)
    _days_ahead = (_next_td - now.date()).days
    _weekend_hold = _days_ahead > 1
    _next_td_label = _next_td.strftime("%A, %d %b %Y")
    if _weekend_hold:
        _session_context = f"Weekend hold — positions open on {_next_td_label}"
    else:
        _session_context = f"Overnight hold — exits at open on {_next_td_label}"

    plan = {
        "index": index,
        "generated_at": now.strftime("%d %b %Y  %H:%M IST"),
        "ts": now.strftime("%H:%M:%S"),
        "plan_for_date": _next_td.strftime("%d %b %Y"),
        "plan_for_day": _next_td.strftime("%A"),
        "plan_for_label": _next_td_label,
        "session_context": _session_context,
        "is_weekend_hold": _weekend_hold,
        "days_to_open": _days_ahead,
        # Core decision
        "direction_bias": direction_bias,
        "trade_permission": trade_permission,
        "confidence": confidence,
        "confidence_label": conf_label,
        "trend_strength": round(trend_strength, 1),
        "closing_pattern": closing_pattern,
        "market_regime": market_regime,
        "regime_transitions": regime_transitions,
        "wait_reason": wait_reason,
        "risk_level": risk,
        "macro_event": macro_event,
        # EOD analysis
        "eod": eod,
        # Scenario probabilities
        "scenario": {
            "bullish_prob": scenario.get("bullish_prob", 0),
            "bearish_prob": scenario.get("bearish_prob", 0),
            "sideways_prob": scenario.get("sideways_prob", 0),
        },
        # Historical validation
        "historical": historical,
        # Trade
        "trade": trade,
        # Market data
        "spot": round(spot, 2),
        "atm": atm,
        "vix": vix,
        "pcr": round(pcr, 2),
        "max_pain": max_pain,
        "expiry": expiry,
        "dte": dte,
        "is_expiry_day": is_expiry_day,
        # True when on expiry day but plan uses NEXT expiry (overnight, not intraday)
        "expiry_day_next_expiry": is_expiry_day
        and expiry != now.date().strftime("%d-%b-%Y").upper(),
        "atm_ce": atm_ce,
        "atm_pe": atm_pe,
        "bull_score": round(bull_score, 1),
        "bear_score": round(bear_score, 1),
        # Technicals
        "tech": tech,
        "signal_details": signal_details,
        "signal_version": signal_version,
        # Context
        "key_levels": key_levels,
        "global_cues": global_cues,
        "risk_rules": risk_rules,
        # GIFT Nifty signal
        "gift_nifty_pct": gift_nifty_pct,
        "gift_nifty_aligned": _gift_nifty_aligned,
        "gift_nifty_opposed": _gift_nifty_opposed,
    }

    # In-session computes freeze themselves (last write before 15:35 wins) so
    # the overnight plan stays FIXED until the next session instead of
    # flip-flopping on stale data at night. The old 20h TTL expired on
    # Saturday, so weekend views recomputed from whichever chain source
    # answered (PCR 1.13 → 1.27, 2026-10-11). Now it lasts until the next
    # session (6 days covers long holiday runs; the session tag guards
    # staleness). A closed-market compute only gets here when no valid copy
    # exists (cold cache / older session), so it is frozen too — the plan
    # at least stops moving until the next session.
    plan["frozen_session"] = _session_tag
    _cache.set(_frozen_key, plan, FROZEN_PLAN_TTL)
    return plan
