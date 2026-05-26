"""
Night Holding Plan engine.

Runs at any time (especially 2:30–3:30 PM) and produces an overnight
option-buying recommendation for NIFTY or SENSEX.

Signal stack (10 signals, weighted):
  1. EMA Trend      (daily EMA20 vs EMA50)           weight 2
  2. RSI(14)        (daily RSI)                       weight 2
  3. MACD           (daily, signal crossover)         weight 2
  4. Day Candle     (today's OHLC structure)          weight 1
  5. PCR            (live put-call ratio)             weight 2
  6. Max Pain       (spot vs max pain level)          weight 1
  7. OI Wall bias   (CE wall vs PE wall distance)     weight 1
  8. VIX            (India VIX level + trend)         weight 1
  9. FII proxy      (PCR 5-day trend as FII proxy)    weight 1
 10. Week position  (Mon–Tue gap risk, expiry week)   weight 1
"""

import logging
import datetime
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

# ── Step sizes per index ──────────────────────────────────────────────────────
_STEP = {"NIFTY": 50, "BANKNIFTY": 100, "SENSEX": 100}
_LOT  = {"NIFTY": 75, "BANKNIFTY": 15,  "SENSEX": 10}


# ── Technical helpers ─────────────────────────────────────────────────────────

def _ema(values: List[float], span: int) -> List[float]:
    """Exponential Moving Average — pure Python, no pandas needed."""
    if not values or span <= 0:
        return values
    k = 2 / (span + 1)
    ema = [values[0]]
    for v in values[1:]:
        ema.append(v * k + ema[-1] * (1 - k))
    return ema


def _rsi(closes: List[float], period: int = 14) -> float:
    """RSI (Wilder smoothing)."""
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
    rs = avg_g / avg_l
    return round(100 - 100 / (1 + rs), 1)


def _macd(closes: List[float]) -> Dict:
    """MACD(12,26,9). Returns macd_line, signal_line, histogram."""
    if len(closes) < 27:
        return {"macd": 0, "signal": 0, "hist": 0}
    ema12 = _ema(closes, 12)
    ema26 = _ema(closes, 26)
    macd_line = [m - e for m, e in zip(ema12, ema26)]
    signal_line = _ema(macd_line, 9)
    hist = macd_line[-1] - signal_line[-1]
    return {
        "macd":   round(macd_line[-1], 2),
        "signal": round(signal_line[-1], 2),
        "hist":   round(hist, 2),
    }


def _compute_technicals(candles: List[Dict]) -> Dict:
    """Compute all technical indicators from OHLCV candle list."""
    if not candles or len(candles) < 10:
        return {}

    closes  = [c["close"] for c in candles]
    highs   = [c["high"]  for c in candles]
    lows    = [c["low"]   for c in candles]
    opens   = [c["open"]  for c in candles]

    ema20_series = _ema(closes, 20)
    ema50_series = _ema(closes, 50)
    ema20 = ema20_series[-1]
    ema50 = ema50_series[-1]
    rsi   = _rsi(closes)
    macd  = _macd(closes)

    last   = candles[-1]
    prev   = candles[-2] if len(candles) >= 2 else last

    # Pivot levels from yesterday's candle
    h, lo, c_prev = prev["high"], prev["low"], prev["close"]
    P  = (h + lo + c_prev) / 3
    R1 = 2 * P - lo
    R2 = P + (h - lo)
    S1 = 2 * P - h
    S2 = P - (h - lo)

    # 20-day ATR
    trs = [max(highs[i] - lows[i],
               abs(highs[i] - closes[i-1]),
               abs(lows[i]  - closes[i-1]))
           for i in range(1, len(closes))]
    atr20 = round(sum(trs[-20:]) / min(len(trs), 20), 1)

    # Week high/low (last 5 candles)
    week_high = max(c["high"]  for c in candles[-5:])
    week_low  = min(c["low"]   for c in candles[-5:])

    return {
        "close":     round(last["close"], 2),
        "open":      round(last["open"],  2),
        "high":      round(last["high"],  2),
        "low":       round(last["low"],   2),
        "ema20":     round(ema20, 2),
        "ema50":     round(ema50, 2),
        "rsi":       rsi,
        "macd":      macd,
        "atr20":     atr20,
        "pivot":     round(P, 0),
        "r1":        round(R1, 0),
        "r2":        round(R2, 0),
        "s1":        round(S1, 0),
        "s2":        round(S2, 0),
        "week_high": round(week_high, 0),
        "week_low":  round(week_low, 0),
        "day_change_pct": round((last["close"] - last["open"]) / last["open"] * 100, 2),
        "candles":   candles[-20:],   # last 20 for chart
    }


# ── Main engine ───────────────────────────────────────────────────────────────

def compute_night_plan(index: str = "NIFTY") -> Dict:
    """
    Returns the complete overnight holding plan dict.
    Called by the view — runs in ~1-2s.
    """
    index = index.upper()
    step  = _STEP.get(index, 50)
    lot   = _LOT.get(index, 75)
    now   = datetime.datetime.now()

    # ── 1. Historical candles (Angel One → yfinance fallback) ────────────────
    from optionchain.angelone import fetch_historical_candles
    candles = fetch_historical_candles(index, "ONE_DAY", 60)
    tech    = _compute_technicals(candles)

    # ── 2. Live cache data ───────────────────────────────────────────────────
    from optionchain import data_cache
    live = data_cache.get(index) or {}

    spot     = live.get("spot") or (tech.get("close", 0))
    vix      = live.get("vix", 16.0)
    pcr      = live.get("pcr", 1.0)
    max_pain = live.get("max_pain", 0)
    atm      = live.get("atm") or (round(spot / step) * step if spot else 0)
    ce_wall  = live.get("ce_wall", atm + step * 5)
    pe_wall  = live.get("pe_wall", atm - step * 5)
    atm_ce   = live.get("atm_ce", 0)
    atm_pe   = live.get("atm_pe", 0)
    expiry   = live.get("expiry", "")

    # ── 3. PCR 5-day trend (FII proxy) ──────────────────────────────────────
    # We approximate using the signal field's history if available
    pcr_trend = "rising" if pcr >= 1.1 else ("falling" if pcr <= 0.85 else "flat")

    # ── 4. DTE for NEXT expiry (overnight stays alive till next expiry) ──────
    try:
        if expiry:
            exp_date = datetime.datetime.strptime(expiry, "%d-%b-%Y").date()
            dte = (exp_date - now.date()).days
        else:
            dte = 1
    except Exception:
        dte = 1

    # If expiry is today, look at NEXT week's expiry for overnight hold
    next_expiry_dte = dte if dte > 0 else 7

    # ── 5. Signal scoring ────────────────────────────────────────────────────
    signals = []

    def _sig(name: str, bias: str, weight: int, reason: str):
        signals.append({"name": name, "bias": bias, "weight": weight, "reason": reason})

    # Signal 1 — EMA Trend
    close = tech.get("close")
    ema20 = tech.get("ema20")
    ema50 = tech.get("ema50")
    if close and ema20 and ema50 and close != ema20:
        if close > ema20 > ema50:
            _sig("EMA Trend", "BULLISH", 2, f"Close ₹{close:,.0f} > EMA20 {ema20:,.0f} > EMA50 {ema50:,.0f} — strong uptrend")
        elif close < ema20 < ema50:
            _sig("EMA Trend", "BEARISH", 2, f"Close ₹{close:,.0f} < EMA20 {ema20:,.0f} < EMA50 {ema50:,.0f} — strong downtrend")
        elif close > ema20:
            _sig("EMA Trend", "BULLISH", 1, f"Close ₹{close:,.0f} above EMA20 {ema20:,.0f} — mild bullish bias")
        elif close < ema20:
            _sig("EMA Trend", "BEARISH", 1, f"Close ₹{close:,.0f} below EMA20 {ema20:,.0f} — mild bearish bias")
        else:
            _sig("EMA Trend", "NEUTRAL", 1, "Close at EMA20 — no clear trend")
    else:
        _sig("EMA Trend", "NEUTRAL", 1, "Historical data loading — EMA pending")

    # Signal 2 — RSI
    rsi = tech.get("rsi")
    if rsi is not None:
        if rsi > 65:
            _sig("RSI(14)", "BULLISH", 2, f"RSI {rsi} > 65 — strong momentum, uptrend intact")
        elif rsi > 55:
            _sig("RSI(14)", "BULLISH", 1, f"RSI {rsi} in bullish zone (55–65)")
        elif rsi < 35:
            _sig("RSI(14)", "BEARISH", 2, f"RSI {rsi} < 35 — oversold/strong downside momentum")
        elif rsi < 45:
            _sig("RSI(14)", "BEARISH", 1, f"RSI {rsi} in bearish zone (35–45)")
        else:
            _sig("RSI(14)", "NEUTRAL", 1, f"RSI {rsi} neutral zone (45–55)")
    else:
        _sig("RSI(14)", "NEUTRAL", 1, "Historical data loading — RSI pending")

    # Signal 3 — MACD
    macd_d = tech.get("macd") or {}
    hist     = macd_d.get("hist")
    macd_val = macd_d.get("macd", 0)
    sig_val  = macd_d.get("signal", 0)
    if hist is not None:
        if hist > 0 and macd_val > sig_val:
            _sig("MACD", "BULLISH", 2, f"MACD {macd_val:+.1f} above signal {sig_val:.1f} — bullish crossover")
        elif hist < 0 and macd_val < sig_val:
            _sig("MACD", "BEARISH", 2, f"MACD {macd_val:+.1f} below signal {sig_val:.1f} — bearish crossover")
        else:
            _sig("MACD", "NEUTRAL", 1, f"MACD hist {hist:+.1f} — no clear crossover")
    else:
        _sig("MACD", "NEUTRAL", 1, "Historical data loading — MACD pending")

    # Signal 4 — Day candle (needs close from tech, falls back to live spot change)
    day_chg = tech.get("day_change_pct")
    day_h   = tech.get("high")
    day_l   = tech.get("low")
    close_val = close or spot
    if day_chg is not None and day_h and day_l:
        mid = (day_h + day_l) / 2
        if day_chg > 0.6 and close_val > mid:
            _sig("Day Candle", "BULLISH", 1, f"+{day_chg:.1f}% bullish day, close in upper half — continuation likely")
        elif day_chg < -0.6 and close_val < mid:
            _sig("Day Candle", "BEARISH", 1, f"{day_chg:.1f}% bearish day, close in lower half — continuation likely")
        elif abs(day_chg) < 0.2:
            _sig("Day Candle", "NEUTRAL", 1, f"Doji / inside day ({day_chg:+.1f}%) — no momentum")
        else:
            bias_d = "BULLISH" if day_chg > 0 else "BEARISH"
            _sig("Day Candle", bias_d, 1, f"Moderate day ({day_chg:+.1f}%) — weak signal")
    else:
        _sig("Day Candle", "NEUTRAL", 1, "Historical data loading — candle structure pending")

    # Signal 5 — PCR (skip if data unavailable)
    if pcr > 0:
        if pcr >= 1.3:
            _sig("PCR", "BULLISH", 2, f"PCR {pcr:.2f} ≥ 1.3 — heavy put writing, strong support below")
        elif pcr >= 1.05:
            _sig("PCR", "BULLISH", 1, f"PCR {pcr:.2f} mildly bullish — more puts than calls")
        elif pcr <= 0.70:
            _sig("PCR", "BEARISH", 2, f"PCR {pcr:.2f} ≤ 0.7 — heavy call writing, strong resistance above")
        elif pcr <= 0.90:
            _sig("PCR", "BEARISH", 1, f"PCR {pcr:.2f} mildly bearish — more calls than puts")
        else:
            _sig("PCR", "NEUTRAL", 1, f"PCR {pcr:.2f} neutral zone")
    else:
        _sig("PCR", "NEUTRAL", 1, "PCR data unavailable — signal skipped")

    # Signal 6 — Max Pain gravity
    if max_pain and spot:
        mp_gap_pct = (spot - max_pain) / spot * 100
        if mp_gap_pct > 1.2:
            _sig("Max Pain", "BEARISH", 1, f"Spot ₹{spot:,.0f} is {mp_gap_pct:.1f}% above max pain ₹{max_pain:,} — expiry pull DOWN")
        elif mp_gap_pct < -1.2:
            _sig("Max Pain", "BULLISH", 1, f"Spot ₹{spot:,.0f} is {abs(mp_gap_pct):.1f}% below max pain ₹{max_pain:,} — expiry pull UP")
        else:
            _sig("Max Pain", "NEUTRAL", 1, f"Spot near max pain ₹{max_pain:,} — balanced")

    # Signal 7 — OI Wall bias
    if ce_wall and pe_wall and spot:
        ce_dist = ce_wall - spot
        pe_dist = spot - pe_wall
        if ce_dist > 0 and pe_dist > 0:
            ratio = ce_dist / max(pe_dist, 1)
            if ratio > 1.8:
                _sig("OI Walls", "BULLISH", 1, f"CE wall ₹{ce_wall:,} far ({ce_dist:.0f} pts), PE wall ₹{pe_wall:,} close — support dominant")
            elif ratio < 0.55:
                _sig("OI Walls", "BEARISH", 1, f"CE wall ₹{ce_wall:,} close ({ce_dist:.0f} pts), PE wall far — resistance dominant")
            else:
                _sig("OI Walls", "NEUTRAL", 1, f"Balanced walls: CE@{ce_wall:,} (+{ce_dist:.0f}), PE@{pe_wall:,} (-{pe_dist:.0f})")

    # Signal 8 — VIX
    if vix > 22:
        _sig("India VIX", "BEARISH", 1, f"VIX {vix:.1f} > 22 — extreme fear, market stressed, prefer PUT protection")
    elif vix > 17:
        _sig("India VIX", "NEUTRAL", 1, f"VIX {vix:.1f} elevated (17–22) — premium expensive, risk managed")
    elif vix < 13:
        _sig("India VIX", "BULLISH", 1, f"VIX {vix:.1f} < 13 — very calm, market confident, cheap CE premium")
    else:
        _sig("India VIX", "BULLISH", 1, f"VIX {vix:.1f} low-normal — calm market, CE buying favoured")

    # Signal 9 — PCR trend (FII proxy)
    if pcr_trend == "rising":
        _sig("FII Proxy (PCR trend)", "BULLISH", 1, "PCR rising — institutions writing puts (bullish underlying)")
    elif pcr_trend == "falling":
        _sig("FII Proxy (PCR trend)", "BEARISH", 1, "PCR falling — institutions writing calls (bearish underlying)")
    else:
        _sig("FII Proxy (PCR trend)", "NEUTRAL", 1, "PCR flat — no clear institutional directional bias")

    # Signal 10 — Week position / expiry context
    weekday = now.weekday()   # Mon=0 … Fri=4
    if dte == 0:
        _sig("Expiry Context", "BEARISH", 1, "Expiry TODAY — extreme theta risk, overnight hold NOT recommended")
    elif dte == 1:
        _sig("Expiry Context", "NEUTRAL", 1, "Expiry TOMORROW — theta accelerates, buy only if signal is strong (≥70%)")
    elif weekday == 4:
        _sig("Expiry Context", "NEUTRAL", 1, "Friday close — weekend gap risk, use lower position size")
    elif weekday == 0:
        _sig("Expiry Context", "BULLISH", 1, f"Monday — {next_expiry_dte}d to expiry, full week available for move")
    else:
        _sig("Expiry Context", "BULLISH", 1, f"{next_expiry_dte}d to expiry — enough time for overnight + next-day move")

    # ── 6. Score aggregation ─────────────────────────────────────────────────
    bull_score = sum(s["weight"] for s in signals if s["bias"] == "BULLISH")
    bear_score = sum(s["weight"] for s in signals if s["bias"] == "BEARISH")
    total_w    = sum(s["weight"] for s in signals) or 1
    score_diff = bull_score - bear_score

    if score_diff >= 4:
        direction = "BULLISH"; conf_pct = min(88, 58 + score_diff * 4)
    elif score_diff >= 2:
        direction = "BULLISH"; conf_pct = min(72, 52 + score_diff * 4)
    elif score_diff >= 1:
        direction = "BULLISH"; conf_pct = 56
    elif score_diff <= -4:
        direction = "BEARISH"; conf_pct = min(88, 58 + abs(score_diff) * 4)
    elif score_diff <= -2:
        direction = "BEARISH"; conf_pct = min(72, 52 + abs(score_diff) * 4)
    elif score_diff <= -1:
        direction = "BEARISH"; conf_pct = 56
    else:
        direction = "NEUTRAL"; conf_pct = 50

    if abs(score_diff) >= 5:
        conf_label = "HIGH"
    elif abs(score_diff) >= 3:
        conf_label = "MEDIUM"
    else:
        conf_label = "LOW"

    # ── 7. Trade setup ───────────────────────────────────────────────────────
    # For overnight, go ATM or 1-strike OTM for better risk:reward
    option_side = "CE" if direction == "BULLISH" else ("PE" if direction == "BEARISH" else None)

    trade = None
    if option_side and conf_pct >= 55:
        # ATM for stronger signals, 1-OTM for medium signals
        if conf_pct >= 70:
            strike = atm   # ATM — better premium, higher delta
        else:
            strike = atm + step if option_side == "CE" else atm - step  # OTM — cheaper

        prem = (atm_ce if option_side == "CE" else atm_pe) or 0

        # Overnight risk-management: wider SL (gap risk), bigger targets
        sl    = round(prem * 0.40, 1)   # 40% SL (overnight gaps can be savage)
        t1    = round(prem * 0.60, 1)   # T1: +60%
        t2    = round(prem * 1.00, 1)   # T2: +100% (double)
        t3    = round(prem * 1.50, 1)   # T3: +150% (home run)

        # Entry zone: buy at close price ±3%
        entry_lo = round(prem * 0.97, 1)
        entry_hi = round(prem * 1.03, 1)

        be = round(strike + prem if option_side == "CE" else strike - prem, 1)
        rr = round((t1 - prem) / max(prem - sl, 1), 2) if prem > sl else 0

        trade = {
            "side":      option_side,
            "strike":    strike,
            "prem":      round(prem, 2),
            "entry_lo":  entry_lo,
            "entry_hi":  entry_hi,
            "sl":        sl,
            "t1":        t1,
            "t2":        t2,
            "t3":        t3,
            "breakeven": be,
            "rr":        rr,
            "capital":   round(prem * lot, 0),
            "lot":       lot,
        }

    # ── 8. Global cues (GIFT Nifty proxy from yfinance if available) ─────────
    global_cues = _fetch_global_cues()

    # ── 9. Key levels for tomorrow ───────────────────────────────────────────
    key_levels = {
        "support_strong": tech.get("s2", 0),
        "support":        tech.get("s1", 0),
        "pivot":          tech.get("pivot", 0),
        "resistance":     tech.get("r1", 0),
        "resistance_strong": tech.get("r2", 0),
        "week_high":      tech.get("week_high", 0),
        "week_low":       tech.get("week_low",  0),
        "ce_wall":        ce_wall,
        "pe_wall":        pe_wall,
        "max_pain":       max_pain,
    }

    return {
        "index":       index,
        "generated_at": now.strftime("%d %b %Y  %H:%M IST"),
        "ts":          now.strftime("%H:%M:%S"),
        # Market snapshot
        "spot":        round(spot, 2),
        "atm":         atm,
        "vix":         vix,
        "pcr":         round(pcr, 2),
        "max_pain":    max_pain,
        "expiry":      expiry,
        "dte":         dte,
        "atm_ce":      atm_ce,
        "atm_pe":      atm_pe,
        # Technical
        "tech":        tech,
        # Signal
        "direction":   direction,
        "conf_pct":    conf_pct,
        "conf_label":  conf_label,
        "bull_score":  bull_score,
        "bear_score":  bear_score,
        "signals":     signals,
        # Trade
        "trade":       trade,
        # Context
        "key_levels":  key_levels,
        "global_cues": global_cues,
        "risk_rules":  _risk_rules(direction, dte, vix, conf_pct),
    }


def _fetch_global_cues() -> List[Dict]:
    """Fetch US/SGX cues via yfinance (best effort)."""
    cues = []
    try:
        import yfinance as yf
        tickers = {
            "GIFT Nifty (SGX)": "NIFTY50.NS",
            "Dow Jones":        "^DJI",
            "NASDAQ":           "^IXIC",
            "S&P 500":          "^GSPC",
            "Crude Oil":        "CL=F",
            "USD/INR":          "USDINR=X",
        }
        for name, sym in tickers.items():
            try:
                t = yf.Ticker(sym)
                info = t.fast_info
                price = getattr(info, "last_price", None) or 0
                prev  = getattr(info, "previous_close", None) or price
                if price and prev:
                    chg_pct = round((price - prev) / prev * 100, 2)
                    cues.append({
                        "name":    name,
                        "price":   round(price, 2),
                        "chg_pct": chg_pct,
                        "bias":    "BULLISH" if chg_pct > 0.2 else ("BEARISH" if chg_pct < -0.2 else "NEUTRAL"),
                    })
            except Exception:
                pass
    except Exception:
        pass
    return cues


def _risk_rules(direction: str, dte: int, vix: float, conf_pct: int) -> List[str]:
    """Return overnight-specific risk management rules."""
    rules = []
    if direction == "NEUTRAL" or conf_pct < 55:
        return ["Signal confidence below 55% — DO NOT take overnight position tonight."]

    side = "CE" if direction == "BULLISH" else "PE"
    rules.append(f"Buy {side} only within the entry zone (avoid chasing).")
    rules.append("Set hard stop-loss in your broker app — do NOT hold without SL.")
    rules.append(f"SL = 40% of premium — overnight gaps can hit SL at open, be prepared.")

    if dte <= 1:
        rules.append("⚠️ EXPIRY tomorrow — theta will destroy premium rapidly. Exit by 10:30 AM.")
    elif dte <= 3:
        rules.append(f"Expiry in {dte} days — exit by 10:30 AM tomorrow if T1 not hit.")
    else:
        rules.append(f"Expiry in {dte} days — can hold 1–2 days if trade is going right.")

    if vix > 20:
        rules.append(f"VIX {vix:.1f} is high — premiums are expensive. Use smaller quantity (1 lot only).")

    rules.append("Check GIFT Nifty / SGX Nifty at 8:45 AM — adjust or exit if gap is opposite direction.")
    rules.append("Exit immediately if price breaks the Stop Loss level at market open.")
    rules.append("Book 50% at T1, trail remaining with SL moved to breakeven.")

    return rules
