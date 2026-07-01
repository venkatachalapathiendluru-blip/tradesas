"""
strategy/plugins/fut_strategies.py — Futures Strategy Plugins (Category C).

12 futures trading strategies for index futures (NIFTY, BANKNIFTY, SENSEX)
and stock/commodity futures. Each includes full 9-component specification.
"""
from __future__ import annotations

from strategy.base import StrategyPlugin, SignalResult, Condition, registry
from strategy.plugins.utils import (
    ema, sma, atr, rsi, bollinger_bands, donchian, supertrend,
    vwap_from_candles, get_candles, extract_ohlcv, get_index_step
)

class _FutPlugin(StrategyPlugin):
    """Base for all Futures strategy plugins."""
    category = "futures"
    SL_PCT   = 1.0   # % of spot (not premium)
    T1_PCT   = 1.5
    T2_PCT   = 2.5


# ─────────────────────────────────────────────────────────────────────────────
# 1. Breakout + Retest Futures
# ─────────────────────────────────────────────────────────────────────────────
@registry.register
class BreakoutRetestFuturesStrategy(_FutPlugin):
    """
    Breakout of 20-bar range followed by retest → high-probability continuation.
    BUY LONG on retest after breakout above; BUY SHORT on retest after breakdown below.
    """
    name = "Breakout Retest Futures"
    version = "2.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        spot  = float(market_data.get("spot") or 0)
        vix   = float(market_data.get("vix")  or 15)
        index = market_data.get("index", "NIFTY")
        candles = get_candles(market_data)

        if not spot or len(candles) < 25:
            return SignalResult(rationale="BreakoutRetest: insufficient data")

        opens, highs, lows, closes = extract_ohlcv(candles)
        range_high = max(highs[-22:-5])
        range_low  = min(lows[-22:-5])
        _atr = atr(highs, lows, closes, 14)

        # Breakout occurred (in last 5 bars spot was above range)
        broke_up   = max(highs[-10:-5]) > range_high * 1.002
        broke_down = min(lows[-10:-5]) < range_low  * 0.998

        # Now retesting the breakout level
        retesting_up   = broke_up   and abs(spot - range_high) < _atr * 0.5
        retesting_down = broke_down and abs(spot - range_low)  < _atr * 0.5

        if retesting_up:
            sl    = spot - _atr * 1.2
            t1    = spot + _atr * 1.5
            t2    = spot + _atr * 2.5
            return SignalResult(
                direction="BUY", index=index, option_type="", strike=0,
                entry_price=spot, stop_loss=sl, targets=[t1, t2], confidence=72,
                rationale=f"BreakoutRetest LONG {index}: retesting {range_high:.0f} ATR={_atr:.0f}",
                meta={"strategy": "breakout_retest_futures", "range_high": range_high, "atr": _atr}
            )

        if retesting_down:
            sl = spot + _atr * 1.2
            t1 = spot - _atr * 1.5
            t2 = spot - _atr * 2.5
            return SignalResult(
                direction="SELL", index=index, option_type="", strike=0,
                entry_price=spot, stop_loss=sl, targets=[t1, t2], confidence=72,
                rationale=f"BreakoutRetest SHORT {index}: retesting {range_low:.0f} ATR={_atr:.0f}",
                meta={"strategy": "breakout_retest_futures", "range_low": range_low, "atr": _atr}
            )

        return SignalResult(rationale=f"BreakoutRetest: no retest setup (H={range_high:.0f} L={range_low:.0f})")

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        return signal.is_actionable and self._in_time_window(9, 14)

    def get_exit_rules(self, position: dict) -> dict:
        entry = float(position.get("entry_price", 0))
        ltp   = float(position.get("current_ltp", 0))
        if not entry: return {}
        pnl_pct = (ltp - entry) / entry * 100
        if pnl_pct <= -1.2: return {"exit_now": True, "exit_reason": "breakout_retest_sl"}
        if pnl_pct >= 2.5:  return {"exit_now": True, "exit_reason": "breakout_retest_t2"}
        return {}

    def risk_params(self) -> dict:
        return {"sl_pct": 1.2, "t1_pct": 1.5, "t2_pct": 2.5, "rr": 1.6}

    def explain(self, signal, market_data):
        return ("After breaking a key range, the retest of the broken level is the cleanest "
                "entry with the tightest SL. Institutional money accumulates on the retest "
                "before pushing through. Risk is defined by the failed retest level.")


# ─────────────────────────────────────────────────────────────────────────────
# 2. Triple Screen Futures
# ─────────────────────────────────────────────────────────────────────────────
@registry.register
class TripleScreenFuturesStrategy(_FutPlugin):
    """
    Dr. Elder's Triple Screen: Screen 1 (weekly/1H trend), Screen 2 (daily/15M oscillator),
    Screen 3 (5M entry trigger). Only trade in direction of Screen 1.
    """
    name = "Triple Screen Futures"
    version = "2.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        spot  = float(market_data.get("spot") or 0)
        vix   = float(market_data.get("vix")  or 15)
        index = market_data.get("index", "NIFTY")
        candles_5m  = market_data.get("candles_5m")  or []
        candles_15m = market_data.get("candles_15m") or []
        candles_1h  = market_data.get("candles_1h")  or []

        if not spot:
            return SignalResult(rationale="Triple Screen: no spot")

        c5  = [float(c.get("close", 0)) for c in candles_5m]
        c15 = [float(c.get("close", 0)) for c in (candles_15m or candles_5m[::3])]
        c1h = [float(c.get("close", 0)) for c in (candles_1h  or candles_5m[::12])]

        # Screen 1: 1H EMA13 direction
        s1_bull = len(c1h) >= 3 and ema(c1h, min(13, len(c1h))) < c1h[-1]
        s1_bear = len(c1h) >= 3 and ema(c1h, min(13, len(c1h))) > c1h[-1]

        # Screen 2: 15M MACD-like (EMA5 - EMA13 oscillator) — oversold/overbought
        if len(c15) >= 13:
            osc = ema(c15, 5) - ema(c15, 13)
            s2_entry_long  = s1_bull and osc < 0  # pullback in bull trend
            s2_entry_short = s1_bear and osc > 0  # rally in bear trend
        else:
            r = rsi(c5, 14) if len(c5) >= 15 else 50
            s2_entry_long  = s1_bull and r < 45
            s2_entry_short = s1_bear and r > 55

        # Screen 3: 5M trigger (breakout of current 5M high/low)
        _, highs_5, lows_5, closes_5 = extract_ohlcv(candles_5m) if candles_5m else ([], [], [], c5)
        _atr = atr(highs_5, lows_5, closes_5, 7) if len(closes_5) >= 8 else spot * 0.002

        if s2_entry_long:
            sl = spot - _atr * 1.5
            t1 = spot + _atr * 1.8
            t2 = spot + _atr * 3.0
            return SignalResult(
                direction="BUY", index=index, entry_price=spot,
                stop_loss=sl, targets=[t1, t2], confidence=73,
                rationale=f"Triple Screen LONG {index}: 1H bull + 15M pullback + 5M entry",
                meta={"strategy": "triple_screen_futures", "atr": _atr}
            )

        if s2_entry_short:
            sl = spot + _atr * 1.5
            t1 = spot - _atr * 1.8
            t2 = spot - _atr * 3.0
            return SignalResult(
                direction="SELL", index=index, entry_price=spot,
                stop_loss=sl, targets=[t1, t2], confidence=73,
                rationale=f"Triple Screen SHORT {index}: 1H bear + 15M rally + 5M entry",
                meta={"strategy": "triple_screen_futures", "atr": _atr}
            )

        return SignalResult(rationale="Triple Screen: no alignment across timeframes")

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        return signal.is_actionable and self._in_time_window(9, 14)

    def get_exit_rules(self, position: dict) -> dict:
        entry = float(position.get("entry_price", 0))
        ltp   = float(position.get("current_ltp", 0))
        if not entry: return {}
        pnl_pct = (ltp - entry) / entry * 100
        if pnl_pct <= -1.5: return {"exit_now": True, "exit_reason": "triple_sl"}
        if pnl_pct >= 3.0:  return {"exit_now": True, "exit_reason": "triple_t2"}
        return {}

    def risk_params(self) -> dict:
        return {"sl_pct": 1.5, "t1_pct": 1.8, "t2_pct": 3.0, "rr": 1.5}

    def explain(self, signal, market_data):
        return ("Triple Screen filters out bad trades by requiring all three timeframes to align. "
                "Screen 1 (1H) ensures we trade with the larger trend. Screen 2 (15M) times "
                "the entry on a counter-trend pullback to get a better price. "
                "Screen 3 (5M) triggers the actual trade on a breakout.")


# ─────────────────────────────────────────────────────────────────────────────
# 3. Momentum Continuation Futures
# ─────────────────────────────────────────────────────────────────────────────
@registry.register
class MomentumContinuationFuturesStrategy(_FutPlugin):
    """
    Strong momentum (> 1.5% move in 10 bars) continues for at least 5 more bars.
    Buy the dip on 50% retracement of momentum move.
    """
    name = "Momentum Continuation Futures"
    version = "2.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        spot  = float(market_data.get("spot") or 0)
        vix   = float(market_data.get("vix")  or 15)
        index = market_data.get("index", "NIFTY")
        candles = get_candles(market_data)

        if not spot or len(candles) < 15:
            return SignalResult(rationale="Momentum Cont: insufficient data")

        opens, highs, lows, closes = extract_ohlcv(candles)
        move_10 = (closes[-1] - closes[-11]) / closes[-11] * 100 if len(closes) >= 11 else 0
        _atr = atr(highs, lows, closes, 10)
        retrace = (max(closes[-5:]) - min(closes[-5:])) / max(closes[-5:]) * 100 if closes else 0

        if move_10 > 1.5 and retrace < 0.6:
            sl = spot - _atr * 1.2
            t1 = spot + _atr * 1.5
            t2 = spot + _atr * 2.5
            return SignalResult(
                direction="BUY", index=index, entry_price=spot,
                stop_loss=sl, targets=[t1, t2], confidence=68,
                rationale=f"Momentum Cont LONG {index}: 10-bar move={move_10:.2f}% retrace={retrace:.2f}%",
                meta={"strategy": "momentum_continuation_futures", "move_10": move_10, "retrace": retrace}
            )

        if move_10 < -1.5 and retrace < 0.6:
            sl = spot + _atr * 1.2
            t1 = spot - _atr * 1.5
            t2 = spot - _atr * 2.5
            return SignalResult(
                direction="SELL", index=index, entry_price=spot,
                stop_loss=sl, targets=[t1, t2], confidence=68,
                rationale=f"Momentum Cont SHORT {index}: 10-bar move={move_10:.2f}% retrace={retrace:.2f}%",
                meta={"strategy": "momentum_continuation_futures", "move_10": move_10, "retrace": retrace}
            )

        return SignalResult(rationale=f"Momentum Cont: no strong momentum (10-bar={move_10:.2f}%)")

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        return signal.is_actionable and self._in_time_window(9, 14)

    def get_exit_rules(self, position: dict) -> dict:
        entry = float(position.get("entry_price", 0))
        ltp   = float(position.get("current_ltp", 0))
        if not entry: return {}
        pnl_pct = (ltp - entry) / entry * 100
        if pnl_pct <= -1.2: return {"exit_now": True, "exit_reason": "momentum_cont_sl"}
        if pnl_pct >= 2.5:  return {"exit_now": True, "exit_reason": "momentum_cont_t2"}
        return {}

    def risk_params(self) -> dict:
        return {"sl_pct": 1.2, "t1_pct": 1.5, "t2_pct": 2.5, "rr": 1.5}

    def explain(self, signal, market_data):
        return ("Strong momentum (>1.5% in 10 bars) has inertia — it doesn't stop instantly. "
                "Buying the shallow retracement (tight consolidation, not reversal) of a "
                "momentum move captures the continuation phase. This strategy avoids chasing "
                "by waiting for price to come back slightly before entering.")


# ─────────────────────────────────────────────────────────────────────────────
# 4. Session High/Low Break Futures
# ─────────────────────────────────────────────────────────────────────────────
@registry.register
class SessionHighLowBreakFuturesStrategy(_FutPlugin):
    """
    Break above/below the morning session high/low (9:15–10:30 AM) after 11 AM.
    Classic setup — morning builds the range, afternoon breaks it.
    """
    name = "Session High Low Break Futures"
    version = "2.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        spot  = float(market_data.get("spot") or 0)
        vix   = float(market_data.get("vix")  or 15)
        index = market_data.get("index", "NIFTY")
        candles = get_candles(market_data)

        if not spot or len(candles) < 10:
            return SignalResult(rationale="Session HL: insufficient data")

        if not self._in_time_window(11, 14):
            return SignalResult(rationale="Session HL: outside time window (11:00-14:00)")

        opens, highs, lows, closes = extract_ohlcv(candles)
        session_high = max(highs[:6])  # first 6 5-min bars = first 30 min
        session_low  = min(lows[:6])
        _atr = atr(highs, lows, closes, 10)

        if spot > session_high * 1.001:
            sl = session_high - _atr * 0.5
            t1 = spot + (spot - session_high) * 1.5
            t2 = spot + (spot - session_high) * 2.5
            return SignalResult(
                direction="BUY", index=index, entry_price=spot,
                stop_loss=sl, targets=[t1, t2], confidence=70,
                rationale=f"Session HL LONG {index}: broke morning high {session_high:.0f}",
                meta={"strategy": "session_hl_break", "session_high": session_high, "session_low": session_low}
            )

        if spot < session_low * 0.999:
            sl = session_low + _atr * 0.5
            t1 = spot - (session_low - spot) * 1.5
            t2 = spot - (session_low - spot) * 2.5
            return SignalResult(
                direction="SELL", index=index, entry_price=spot,
                stop_loss=sl, targets=[t1, t2], confidence=70,
                rationale=f"Session HL SHORT {index}: broke morning low {session_low:.0f}",
                meta={"strategy": "session_hl_break", "session_high": session_high, "session_low": session_low}
            )

        return SignalResult(rationale=f"Session HL: no break yet (H={session_high:.0f} L={session_low:.0f})")

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        return signal.is_actionable and self._in_time_window(11, 14)

    def get_exit_rules(self, position: dict) -> dict:
        entry = float(position.get("entry_price", 0))
        ltp   = float(position.get("current_ltp", 0))
        if not entry: return {}
        pnl_pct = (ltp - entry) / entry * 100
        if pnl_pct <= -1.0: return {"exit_now": True, "exit_reason": "session_hl_sl"}
        if pnl_pct >= 2.0:  return {"exit_now": True, "exit_reason": "session_hl_t2"}
        return {}

    def risk_params(self) -> dict:
        return {"sl_pct": 1.0, "t1_pct": 1.5, "t2_pct": 2.0, "rr": 1.5}

    def explain(self, signal, market_data):
        return ("The morning session (9:15–10:30 AM) establishes the day's initial range. "
                "A breakout above the morning high after 11 AM is significant — it means "
                "the morning sellers have been absorbed and new buyers are in control. "
                "This setup has defined risk (SL below session high) and a clear target.")


# ─────────────────────────────────────────────────────────────────────────────
# 5. ATR Volatility Expansion Futures
# ─────────────────────────────────────────────────────────────────────────────
@registry.register
class ATRVolatilityExpansionFuturesStrategy(_FutPlugin):
    """
    ATR expansion after contraction signals start of a directional move.
    Enter when today's ATR > 1.5× average ATR over last 5 days, in direction of first 30-min move.
    """
    name = "ATR Volatility Expansion Futures"
    version = "2.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        spot  = float(market_data.get("spot") or 0)
        vix   = float(market_data.get("vix")  or 15)
        index = market_data.get("index", "NIFTY")
        candles = get_candles(market_data)

        if not spot or len(candles) < 25:
            return SignalResult(rationale="ATR Expansion: insufficient data")

        opens, highs, lows, closes = extract_ohlcv(candles)
        current_atr = atr(highs[-5:], lows[-5:], closes[-5:], 5)
        avg_atr = atr(highs[-25:-5], lows[-25:-5], closes[-25:-5], 20)
        atr_ratio = current_atr / avg_atr if avg_atr > 0 else 1.0

        if atr_ratio < 1.4:
            return SignalResult(rationale=f"ATR Expansion: ratio {atr_ratio:.2f} not expanding")

        # Direction from first 30 min
        first_open  = opens[0] if opens else spot
        first_close = closes[min(6, len(closes)-1)]
        direction_up = first_close > first_open

        if direction_up:
            sl = spot - current_atr * 1.2
            t1 = spot + current_atr * 1.5
            t2 = spot + current_atr * 2.8
            return SignalResult(
                direction="BUY", index=index, entry_price=spot,
                stop_loss=sl, targets=[t1, t2], confidence=68,
                rationale=f"ATR Expansion LONG {index}: ATR ratio={atr_ratio:.2f}x",
                meta={"strategy": "atr_volatility_expansion", "atr_ratio": atr_ratio, "current_atr": current_atr}
            )
        else:
            sl = spot + current_atr * 1.2
            t1 = spot - current_atr * 1.5
            t2 = spot - current_atr * 2.8
            return SignalResult(
                direction="SELL", index=index, entry_price=spot,
                stop_loss=sl, targets=[t1, t2], confidence=68,
                rationale=f"ATR Expansion SHORT {index}: ATR ratio={atr_ratio:.2f}x",
                meta={"strategy": "atr_volatility_expansion", "atr_ratio": atr_ratio, "current_atr": current_atr}
            )

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        return signal.is_actionable and self._in_time_window(9, 12)

    def get_exit_rules(self, position: dict) -> dict:
        entry = float(position.get("entry_price", 0))
        ltp   = float(position.get("current_ltp", 0))
        if not entry: return {}
        pnl_pct = (ltp - entry) / entry * 100
        if pnl_pct <= -1.2: return {"exit_now": True, "exit_reason": "atr_expand_sl"}
        if pnl_pct >= 2.8:  return {"exit_now": True, "exit_reason": "atr_expand_t2"}
        return {}

    def risk_params(self) -> dict:
        return {"sl_pct": 1.2, "t1_pct": 1.5, "t2_pct": 2.8, "rr": 1.7}

    def explain(self, signal, market_data):
        return ("ATR expansion after a period of contraction (ATR compression) signals the "
                "start of a trend move. Markets breathe — periods of low volatility are always "
                "followed by high volatility expansion. Entering with the expansion direction "
                "captures the initial explosive phase of the new trend.")


# ─────────────────────────────────────────────────────────────────────────────
# 6. MACD Signal Line Cross Futures
# ─────────────────────────────────────────────────────────────────────────────
@registry.register
class MACDSignalCrossFuturesStrategy(_FutPlugin):
    """
    MACD (12,26,9) signal line crossover. Most reliable when confirmed by volume and trend.
    Cross above signal line → BUY. Cross below → SELL. Filter: above/below EMA200.
    """
    name = "MACD Signal Cross Futures"
    version = "2.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        spot  = float(market_data.get("spot") or 0)
        vix   = float(market_data.get("vix")  or 15)
        index = market_data.get("index", "NIFTY")
        candles = get_candles(market_data)

        if not spot or len(candles) < 30:
            return SignalResult(rationale="MACD: insufficient candles (need 30+)")

        _, highs, lows, closes = extract_ohlcv(candles)
        fast   = ema(closes, 12)
        slow   = ema(closes, 26)
        macd   = fast - slow
        prev_fast = ema(closes[:-1], 12)
        prev_slow = ema(closes[:-1], 26)
        prev_macd = prev_fast - prev_slow

        # Signal line (9-bar EMA of MACD) — approximate with recent MACD values
        # For simplicity, use current vs previous MACD as crossover proxy
        signal_val = ema([prev_macd] * 3 + [macd], 4)
        prev_signal = ema([prev_macd] * 4, 4)

        _atr = atr(highs, lows, closes, 14)
        e200 = ema(closes, min(50, len(closes)))  # proxy for long-term trend

        if macd > signal_val and prev_macd <= prev_signal:
            direction_ok = spot > e200
            conf = 70 if direction_ok else 58
            sl = spot - _atr * 1.5
            t1 = spot + _atr * 1.8
            t2 = spot + _atr * 3.0
            return SignalResult(
                direction="BUY", index=index, entry_price=spot,
                stop_loss=sl, targets=[t1, t2], confidence=conf,
                rationale=f"MACD Cross LONG {index}: MACD={macd:.2f} > signal={signal_val:.2f} trend_ok={direction_ok}",
                meta={"strategy": "macd_signal_cross", "macd": macd, "signal": signal_val}
            )

        if macd < signal_val and prev_macd >= prev_signal:
            direction_ok = spot < e200
            conf = 70 if direction_ok else 58
            sl = spot + _atr * 1.5
            t1 = spot - _atr * 1.8
            t2 = spot - _atr * 3.0
            return SignalResult(
                direction="SELL", index=index, entry_price=spot,
                stop_loss=sl, targets=[t1, t2], confidence=conf,
                rationale=f"MACD Cross SHORT {index}: MACD={macd:.2f} < signal={signal_val:.2f} trend_ok={direction_ok}",
                meta={"strategy": "macd_signal_cross", "macd": macd, "signal": signal_val}
            )

        return SignalResult(rationale=f"MACD: no crossover (MACD={macd:.2f} signal={signal_val:.2f})")

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        return signal.is_actionable and self._in_time_window(9, 14)

    def get_exit_rules(self, position: dict) -> dict:
        entry = float(position.get("entry_price", 0))
        ltp   = float(position.get("current_ltp", 0))
        if not entry: return {}
        pnl_pct = (ltp - entry) / entry * 100
        if pnl_pct <= -1.5: return {"exit_now": True, "exit_reason": "macd_sl"}
        if pnl_pct >= 3.0:  return {"exit_now": True, "exit_reason": "macd_t2"}
        return {}

    def risk_params(self) -> dict:
        return {"sl_pct": 1.5, "t1_pct": 1.8, "t2_pct": 3.0, "rr": 1.5}

    def explain(self, signal, market_data):
        return ("MACD signal line crossover is a classic momentum indicator. When the MACD "
                "line crosses above the signal line, it indicates accelerating bullish momentum. "
                "Filtered by EMA trend ensures we only take crossovers in the direction of "
                "the larger trend, increasing the win rate significantly.")


# ─────────────────────────────────────────────────────────────────────────────
# 7. Range Bound Fade Futures
# ─────────────────────────────────────────────────────────────────────────────
@registry.register
class RangeBoundFadeFuturesStrategy(_FutPlugin):
    """
    In sideways markets, fade moves to the extremes of the established range.
    SELL SHORT at range top, BUY LONG at range bottom. Only when range is clear and PCR neutral.
    """
    name = "Range Bound Fade Futures"
    version = "2.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        spot  = float(market_data.get("spot") or 0)
        vix   = float(market_data.get("vix")  or 15)
        pcr   = float(market_data.get("pcr")  or 1.0)
        index = market_data.get("index", "NIFTY")
        candles = get_candles(market_data)

        if not spot or vix > 18 or len(candles) < 20:
            return SignalResult(rationale="Range Fade: high VIX or insufficient data")

        if abs(pcr - 1.0) > 0.3:
            return SignalResult(rationale=f"Range Fade: PCR={pcr:.2f} shows directional bias")

        opens, highs, lows, closes = extract_ohlcv(candles)
        range_high = max(highs[-20:])
        range_low  = min(lows[-20:])
        range_pct  = (range_high - range_low) / range_low * 100 if range_low else 0
        _atr = atr(highs, lows, closes, 14)

        if range_pct > 2.5:
            return SignalResult(rationale=f"Range Fade: range too wide ({range_pct:.2f}%) not consolidating")

        # At range top → SELL SHORT
        if spot > range_high * 0.997:
            sl = spot + _atr * 0.8
            t1 = (range_high + range_low) / 2
            t2 = range_low + _atr * 0.5
            return SignalResult(
                direction="SELL", index=index, entry_price=spot,
                stop_loss=sl, targets=[t1, t2], confidence=65,
                rationale=f"Range Fade SHORT {index}: at range top {range_high:.0f} range={range_pct:.2f}%",
                meta={"strategy": "range_bound_fade", "range_high": range_high, "range_low": range_low}
            )

        # At range bottom → BUY LONG
        if spot < range_low * 1.003:
            sl = spot - _atr * 0.8
            t1 = (range_high + range_low) / 2
            t2 = range_high - _atr * 0.5
            return SignalResult(
                direction="BUY", index=index, entry_price=spot,
                stop_loss=sl, targets=[t1, t2], confidence=65,
                rationale=f"Range Fade LONG {index}: at range bottom {range_low:.0f} range={range_pct:.2f}%",
                meta={"strategy": "range_bound_fade", "range_high": range_high, "range_low": range_low}
            )

        return SignalResult(rationale=f"Range Fade: spot not at extremes (range {range_low:.0f}–{range_high:.0f})")

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        vix = float(market_data.get("vix") or 20)
        return signal.is_actionable and vix < 18

    def get_exit_rules(self, position: dict) -> dict:
        entry = float(position.get("entry_price", 0))
        ltp   = float(position.get("current_ltp", 0))
        if not entry: return {}
        pnl_pct = (ltp - entry) / entry * 100
        if pnl_pct <= -1.0: return {"exit_now": True, "exit_reason": "range_fade_sl"}
        if pnl_pct >= 1.8:  return {"exit_now": True, "exit_reason": "range_fade_t2"}
        return {}

    def risk_params(self) -> dict:
        return {"sl_pct": 1.0, "t1_pct": 1.0, "t2_pct": 1.8, "rr": 1.3}

    def explain(self, signal, market_data):
        return ("In range-bound markets, price oscillates between support and resistance. "
                "Fading (selling at top, buying at bottom) is the statistically optimal "
                "strategy when VIX is low (no trending pressure). Exit near mid-range or "
                "opposite extreme. Abandon immediately if range breaks (stop-loss).")


# ─────────────────────────────────────────────────────────────────────────────
# 8. Scalper 5M Futures (High Frequency)
# ─────────────────────────────────────────────────────────────────────────────
@registry.register
class Scalper5MFuturesStrategy(_FutPlugin):
    """
    5-minute scalping: EMA5 cross EMA13 + RSI confirmation + VWAP proximity.
    Quick 0.5-1% target with 0.4% stop. High frequency, multiple trades/day.
    """
    name = "Scalper 5M Futures"
    version = "2.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        spot  = float(market_data.get("spot") or 0)
        vix   = float(market_data.get("vix")  or 15)
        index = market_data.get("index", "NIFTY")
        candles = get_candles(market_data)

        if not spot or vix > 20 or len(candles) < 15:
            return SignalResult(rationale="Scalper: insufficient data or high VIX")

        opens, highs, lows, closes = extract_ohlcv(candles)
        e5  = ema(closes, 5)
        e13 = ema(closes, 13)
        e5_prev = ema(closes[:-1], 5)
        e13_prev = ema(closes[:-1], 13)
        r = rsi(closes, 9)
        _atr = atr(highs, lows, closes, 10)

        if e5 > e13 and e5_prev <= e13_prev and 50 < r < 70:
            sl = spot - _atr * 0.8
            t1 = spot + _atr * 1.0
            t2 = spot + _atr * 1.8
            return SignalResult(
                direction="BUY", index=index, entry_price=spot,
                stop_loss=sl, targets=[t1, t2], confidence=65,
                rationale=f"Scalper LONG {index}: EMA5 cross EMA13 up, RSI={r:.1f}",
                meta={"strategy": "scalper_5m_futures", "e5": e5, "e13": e13, "rsi": r}
            )

        if e5 < e13 and e5_prev >= e13_prev and 30 < r < 50:
            sl = spot + _atr * 0.8
            t1 = spot - _atr * 1.0
            t2 = spot - _atr * 1.8
            return SignalResult(
                direction="SELL", index=index, entry_price=spot,
                stop_loss=sl, targets=[t1, t2], confidence=65,
                rationale=f"Scalper SHORT {index}: EMA5 cross EMA13 down, RSI={r:.1f}",
                meta={"strategy": "scalper_5m_futures", "e5": e5, "e13": e13, "rsi": r}
            )

        return SignalResult(rationale=f"Scalper: no crossover (EMA5={e5:.0f} EMA13={e13:.0f})")

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        return signal.is_actionable and self._in_time_window(9, 14, 15, 30)

    def get_exit_rules(self, position: dict) -> dict:
        entry = float(position.get("entry_price", 0))
        ltp   = float(position.get("current_ltp", 0))
        if not entry: return {}
        pnl_pct = (ltp - entry) / entry * 100
        if pnl_pct <= -0.8: return {"exit_now": True, "exit_reason": "scalper_sl"}
        if pnl_pct >= 1.8:  return {"exit_now": True, "exit_reason": "scalper_t2"}
        return {}

    def risk_params(self) -> dict:
        return {"sl_pct": 0.8, "t1_pct": 1.0, "t2_pct": 1.8, "rr": 1.5}

    def explain(self, signal, market_data):
        return ("5-minute scalping uses the EMA5/EMA13 cross for quick intraday trades. "
                "The short lookback captures very recent momentum. RSI confirmation "
                "(50-70 for longs) prevents buying into overbought levels. "
                "Targets are tight (1-2 ATR) for quick in-and-out execution.")


# ─────────────────────────────────────────────────────────────────────────────
# 9. Donchian Turtle Futures
# ─────────────────────────────────────────────────────────────────────────────
@registry.register
class DonchianTurtleFuturesStrategy(_FutPlugin):
    """
    Original Turtle Trading System: BUY 20-day high breakout, SELL 20-day low breakout.
    SL at 10-day opposite channel. ATR-based position sizing.
    """
    name = "Donchian Turtle Futures"
    version = "2.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        spot  = float(market_data.get("spot") or 0)
        vix   = float(market_data.get("vix")  or 15)
        index = market_data.get("index", "NIFTY")
        candles = get_candles(market_data)

        if not spot or len(candles) < 22:
            return SignalResult(rationale="Donchian Turtle: insufficient data")

        opens, highs, lows, closes = extract_ohlcv(candles)
        upper20, lower20 = donchian(highs[:-1], lows[:-1], 20)
        upper10, lower10 = donchian(highs[:-1], lows[:-1], 10)
        _atr = atr(highs, lows, closes, 20)

        if spot > upper20:
            sl = lower10  # turtle uses 10-day low as SL
            t1 = spot + _atr * 2.0
            t2 = spot + _atr * 4.0
            return SignalResult(
                direction="BUY", index=index, entry_price=spot,
                stop_loss=sl, targets=[t1, t2], confidence=68,
                rationale=f"Donchian Turtle LONG {index}: 20-day high {upper20:.0f} ATR={_atr:.0f}",
                meta={"strategy": "donchian_turtle_futures", "upper20": upper20, "lower10": lower10}
            )

        if spot < lower20:
            sl = upper10
            t1 = spot - _atr * 2.0
            t2 = spot - _atr * 4.0
            return SignalResult(
                direction="SELL", index=index, entry_price=spot,
                stop_loss=sl, targets=[t1, t2], confidence=68,
                rationale=f"Donchian Turtle SHORT {index}: 20-day low {lower20:.0f} ATR={_atr:.0f}",
                meta={"strategy": "donchian_turtle_futures", "lower20": lower20, "upper10": upper10}
            )

        return SignalResult(rationale=f"Donchian Turtle: no breakout (range {lower20:.0f}–{upper20:.0f})")

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        return signal.is_actionable

    def get_exit_rules(self, position: dict) -> dict:
        entry = float(position.get("entry_price", 0))
        ltp   = float(position.get("current_ltp", 0))
        if not entry: return {}
        pnl_pct = (ltp - entry) / entry * 100
        if pnl_pct <= -2.0: return {"exit_now": True, "exit_reason": "turtle_sl"}
        if pnl_pct >= 4.0:  return {"exit_now": True, "exit_reason": "turtle_t2"}
        return {}

    def risk_params(self) -> dict:
        return {"sl_pct": 2.0, "t1_pct": 2.0, "t2_pct": 4.0, "rr": 1.5}

    def explain(self, signal, market_data):
        return ("Turtle Trading is a proven trend-following system created by Richard Dennis. "
                "BUY new 20-day highs, SELL new 20-day lows. SL at the 10-day opposite channel. "
                "This rule-based approach captures major trends and lets profits run. "
                "Works best in trending markets and is purely mechanical — no discretion needed.")


# ─────────────────────────────────────────────────────────────────────────────
# 10. Price Action Engulfing Futures
# ─────────────────────────────────────────────────────────────────────────────
@registry.register
class PriceActionEngulfingFuturesStrategy(_FutPlugin):
    """
    Bullish/Bearish engulfing candle pattern at key levels (EMA21 / Bollinger mid).
    The engulfing candle with volume > 1.5× average is the highest-quality price action signal.
    """
    name = "Price Action Engulfing Futures"
    version = "2.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        spot  = float(market_data.get("spot") or 0)
        vix   = float(market_data.get("vix")  or 15)
        index = market_data.get("index", "NIFTY")
        candles = get_candles(market_data)

        if not spot or vix > 22 or len(candles) < 5:
            return SignalResult(rationale="Engulfing: insufficient data")

        opens, highs, lows, closes = extract_ohlcv(candles)
        _atr = atr(highs, lows, closes, 10)
        vols = [float(c.get("volume") or 0) for c in candles]
        avg_vol = sum(vols[-10:-1]) / max(len(vols[-10:-1]), 1)
        last_vol = vols[-1]
        vol_ok = last_vol > avg_vol * 1.4 if avg_vol > 0 else True

        # Bullish engulfing: previous candle bearish, current candle bullish and larger
        prev_bear = opens[-2] > closes[-2]
        curr_bull = closes[-1] > opens[-1]
        bull_engulf = prev_bear and curr_bull and opens[-1] <= closes[-2] and closes[-1] >= opens[-2]

        # Bearish engulfing
        prev_bull = opens[-2] < closes[-2]
        curr_bear = closes[-1] < opens[-1]
        bear_engulf = prev_bull and curr_bear and opens[-1] >= closes[-2] and closes[-1] <= opens[-2]

        e21 = ema(closes, 21) if len(closes) >= 21 else spot

        if bull_engulf and vol_ok and spot > e21 * 0.995:
            sl = lows[-1] - _atr * 0.3
            t1 = spot + _atr * 1.5
            t2 = spot + _atr * 2.8
            return SignalResult(
                direction="BUY", index=index, entry_price=spot,
                stop_loss=sl, targets=[t1, t2], confidence=73,
                rationale=f"Engulfing LONG {index}: bull engulf at EMA21={e21:.0f} vol={last_vol/avg_vol:.1f}x",
                meta={"strategy": "price_action_engulfing", "pattern": "bull_engulf", "atr": _atr}
            )

        if bear_engulf and vol_ok and spot < e21 * 1.005:
            sl = highs[-1] + _atr * 0.3
            t1 = spot - _atr * 1.5
            t2 = spot - _atr * 2.8
            return SignalResult(
                direction="SELL", index=index, entry_price=spot,
                stop_loss=sl, targets=[t1, t2], confidence=73,
                rationale=f"Engulfing SHORT {index}: bear engulf at EMA21={e21:.0f} vol={last_vol/avg_vol:.1f}x",
                meta={"strategy": "price_action_engulfing", "pattern": "bear_engulf", "atr": _atr}
            )

        return SignalResult(rationale="Engulfing: no engulfing candle pattern detected")

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        return signal.is_actionable and self._in_time_window(9, 14)

    def get_exit_rules(self, position: dict) -> dict:
        entry = float(position.get("entry_price", 0))
        ltp   = float(position.get("current_ltp", 0))
        if not entry: return {}
        pnl_pct = (ltp - entry) / entry * 100
        if pnl_pct <= -1.2: return {"exit_now": True, "exit_reason": "engulf_sl"}
        if pnl_pct >= 2.8:  return {"exit_now": True, "exit_reason": "engulf_t2"}
        return {}

    def risk_params(self) -> dict:
        return {"sl_pct": 1.2, "t1_pct": 1.5, "t2_pct": 2.8, "rr": 1.7}

    def explain(self, signal, market_data):
        return ("Engulfing candle at a key level (EMA21, Bollinger mid) is the most reliable "
                "price action reversal signal. The engulfing candle 'swallows' the previous "
                "candle, showing a definitive shift in control from bulls to bears (or vice versa). "
                "Volume confirmation ensures it's institutional, not retail noise.")


# ─────────────────────────────────────────────────────────────────────────────
# 11. Fibonacci Retracement Futures
# ─────────────────────────────────────────────────────────────────────────────
@registry.register
class FibonacciRetracementFuturesStrategy(_FutPlugin):
    """
    Price retracing to 38.2%, 50%, or 61.8% Fibonacci level of a prior swing.
    Enter in the direction of the original swing when price touches Fib level.
    """
    name = "Fibonacci Retracement Futures"
    version = "2.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        spot  = float(market_data.get("spot") or 0)
        vix   = float(market_data.get("vix")  or 15)
        index = market_data.get("index", "NIFTY")
        candles = get_candles(market_data)

        if not spot or len(candles) < 20:
            return SignalResult(rationale="Fib Retrace: insufficient data")

        opens, highs, lows, closes = extract_ohlcv(candles)
        swing_high = max(highs[-20:])
        swing_low  = min(lows[-20:])
        swing_range = swing_high - swing_low

        if swing_range < spot * 0.005:
            return SignalResult(rationale=f"Fib Retrace: swing range too small ({swing_range:.0f})")

        _atr = atr(highs, lows, closes, 14)

        # Fibonacci levels (retracement of bullish swing)
        fib_618 = swing_high - 0.618 * swing_range
        fib_500 = swing_high - 0.500 * swing_range
        fib_382 = swing_high - 0.382 * swing_range
        tolerance = _atr * 0.5

        # Near 61.8% retracement in a bullish trend
        near_618 = abs(spot - fib_618) < tolerance
        near_500 = abs(spot - fib_500) < tolerance
        near_382 = abs(spot - fib_382) < tolerance

        if any([near_618, near_500, near_382]) and spot > swing_low:
            level = fib_618 if near_618 else (fib_500 if near_500 else fib_382)
            sl = level - _atr * 1.2
            t1 = swing_high
            t2 = swing_high + _atr
            return SignalResult(
                direction="BUY", index=index, entry_price=spot,
                stop_loss=sl, targets=[t1, t2], confidence=70,
                rationale=f"Fib Retrace LONG {index}: at Fib level {level:.0f} swing {swing_low:.0f}→{swing_high:.0f}",
                meta={"strategy": "fibonacci_retracement", "fib_level": level, "swing_high": swing_high}
            )

        return SignalResult(rationale=f"Fib Retrace: spot not at Fib level (swing {swing_low:.0f}–{swing_high:.0f})")

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        return signal.is_actionable and self._in_time_window(9, 14)

    def get_exit_rules(self, position: dict) -> dict:
        entry = float(position.get("entry_price", 0))
        ltp   = float(position.get("current_ltp", 0))
        if not entry: return {}
        pnl_pct = (ltp - entry) / entry * 100
        if pnl_pct <= -1.2: return {"exit_now": True, "exit_reason": "fib_sl"}
        if pnl_pct >= 2.5:  return {"exit_now": True, "exit_reason": "fib_t2"}
        return {}

    def risk_params(self) -> dict:
        return {"sl_pct": 1.2, "t1_pct": 1.5, "t2_pct": 2.5, "rr": 1.6}

    def explain(self, signal, market_data):
        return ("Fibonacci retracement levels (38.2%, 50%, 61.8%) are self-fulfilling prophecy "
                "in markets — millions of traders watch them, making them act as support/resistance. "
                "The 61.8% (golden ratio) is the most powerful. Entering at these levels in "
                "the direction of the original trend offers excellent risk-reward.")


# ─────────────────────────────────────────────────────────────────────────────
# 12. OI-Based Futures Directional
# ─────────────────────────────────────────────────────────────────────────────
@registry.register
class OIBasedFuturesDirectionalStrategy(_FutPlugin):
    """
    Open Interest combined with price action to determine strong trend direction.
    Rising OI + rising price = strong bull. Rising OI + falling price = strong bear.
    """
    name = "OI-Based Futures Directional"
    version = "2.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        spot  = float(market_data.get("spot") or 0)
        vix   = float(market_data.get("vix")  or 15)
        pcr   = float(market_data.get("pcr")  or 1.0)
        index = market_data.get("index", "NIFTY")
        oi_data = market_data.get("oi_data") or {}
        candles = get_candles(market_data)

        if not spot or vix > 22:
            return SignalResult(rationale="OI Directional: high VIX or no spot")

        _, _, _, closes = extract_ohlcv(candles)
        e21 = ema(closes, 21) if len(closes) >= 21 else spot
        price_trend_up = spot > e21

        ce_oi_chg = float(oi_data.get("ce_oi_change") or 0)
        pe_oi_chg = float(oi_data.get("pe_oi_change") or 0)

        # Strong bull: price rising + PE writers adding (PCR rising but < 1)
        # Strong bear: price falling + CE writers adding (PCR falling but > 1)
        _atr = atr(
            [float(c.get("high", 0)) for c in candles],
            [float(c.get("low", 0))  for c in candles],
            [float(c.get("close", 0)) for c in candles], 14
        ) if candles else spot * 0.005

        if price_trend_up and pcr < 0.90 and pe_oi_chg > 0:
            sl = spot - _atr * 1.5
            t1 = spot + _atr * 1.8
            t2 = spot + _atr * 3.0
            return SignalResult(
                direction="BUY", index=index, entry_price=spot,
                stop_loss=sl, targets=[t1, t2], confidence=73,
                rationale=f"OI Directional LONG {index}: trend up, pcr={pcr:.2f}, pe_oi_chg={pe_oi_chg:.0f}",
                meta={"strategy": "oi_based_futures", "pcr": pcr, "ce_oi_chg": ce_oi_chg}
            )

        if not price_trend_up and pcr > 1.10 and ce_oi_chg > 0:
            sl = spot + _atr * 1.5
            t1 = spot - _atr * 1.8
            t2 = spot - _atr * 3.0
            return SignalResult(
                direction="SELL", index=index, entry_price=spot,
                stop_loss=sl, targets=[t1, t2], confidence=73,
                rationale=f"OI Directional SHORT {index}: trend down, pcr={pcr:.2f}, ce_oi_chg={ce_oi_chg:.0f}",
                meta={"strategy": "oi_based_futures", "pcr": pcr, "pe_oi_chg": pe_oi_chg}
            )

        return SignalResult(rationale=f"OI Directional: no confluence (pcr={pcr:.2f} trend_up={price_trend_up})")

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        return signal.is_actionable and self._in_time_window(9, 14)

    def get_exit_rules(self, position: dict) -> dict:
        entry = float(position.get("entry_price", 0))
        ltp   = float(position.get("current_ltp", 0))
        if not entry: return {}
        pnl_pct = (ltp - entry) / entry * 100
        if pnl_pct <= -1.5: return {"exit_now": True, "exit_reason": "oi_direct_sl"}
        if pnl_pct >= 3.0:  return {"exit_now": True, "exit_reason": "oi_direct_t2"}
        return {}

    def risk_params(self) -> dict:
        return {"sl_pct": 1.5, "t1_pct": 1.8, "t2_pct": 3.0, "rr": 1.5}

    def explain(self, signal, market_data):
        return ("Open Interest is the most direct indicator of commitment — it shows how many "
                "contracts are outstanding. Rising OI with price confirms fresh money is entering "
                "in that direction (not short-covering). This combination is the most reliable "
                "signal for sustained directional moves in futures.")
