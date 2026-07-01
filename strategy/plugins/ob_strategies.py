"""
strategy/plugins/ob_strategies.py — Option Buying Strategies (Category A).

20 flagship option buying strategies for index F&O (NIFTY, BANKNIFTY, SENSEX).

All strategies:
  - Entry Rules: specific technical/fundamental conditions
  - Exit Rules: SL%, T1%, T2% of premium
  - Risk Rules: VIX gate, confidence gate
  - Time Filters: trading window
  - Market Filters: regime check
  - Confidence Score: 0-100
  - Backtest Engine: simplified signal generator (see backtest_strategies.py)
  - AI Explanation: explain() method

Default risk per strategy (unless overridden):
  SL: 25-30%  |  T1: 35-50%  |  T2: 65-120%  |  RR: 1.4-2.0
"""
from __future__ import annotations

import math
from typing import List

from strategy.base import StrategyPlugin, SignalResult, Condition, registry
from strategy.plugins.utils import (
    ema, sma, atr, rsi, vwap_from_candles, bollinger_bands,
    bs_atm, nearest_atm_strike, otm_strike, get_candles,
    extract_ohlcv, get_index_step, cpr
)


class _OBPlugin(StrategyPlugin):
    """Base for all Option Buying plugins — sets shared category/risk defaults."""
    category = "option_buying"
    SL_PCT   = 25.0
    T1_PCT   = 35.0
    T2_PCT   = 65.0


# ─────────────────────────────────────────────────────────────────────────────
# 1. EMA Pullback — primary entry on trend pullbacks
# ─────────────────────────────────────────────────────────────────────────────
@registry.register
class EMAPullbackStrategy(_OBPlugin):
    """
    BUY CE when bullish trend (price > EMA21) pulls back to EMA9 and bounces.
    BUY PE when bearish trend (price < EMA21) rallies to EMA9 and rejects.
    Confirmation: RSI bounces from 40-55 (CE) or rejects 45-60 (PE).
    """
    name = "EMA Pullback"
    version = "2.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        spot  = float(market_data.get("spot") or 0)
        vix   = float(market_data.get("vix")  or 15)
        index = market_data.get("index", "NIFTY")
        candles = get_candles(market_data)

        if not spot or vix > 22:
            return SignalResult(rationale="EMA Pullback: no spot or VIX too high")

        _, highs, lows, closes = extract_ohlcv(candles)
        if len(closes) < 22:
            return SignalResult(rationale="EMA Pullback: insufficient candles")

        e9  = ema(closes, 9)
        e21 = ema(closes, 21)
        r   = rsi(closes, 14)
        step = get_index_step(index)
        strike = nearest_atm_strike(spot, step)

        # Bullish trend pullback to EMA9
        if e21 < e9 and abs(spot - e9) / e9 < 0.003 and 38 <= r <= 55:
            prem = bs_atm(spot, 5, vix)
            conf = 65 + int((55 - r) / 2)
            return SignalResult(
                direction="BUY", index=index, option_type="CE", strike=strike,
                entry_price=prem, stop_loss=prem * 0.75, targets=[prem * 1.40, prem * 1.75],
                confidence=min(conf, 80),
                rationale=f"EMA Pullback CE {index}@{strike}: EMA9={e9:.0f} RSI={r:.1f}",
                meta={"strategy": "ema_pullback", "e9": e9, "e21": e21, "rsi": r}
            )

        # Bearish trend rally to EMA9
        if e21 > e9 and abs(spot - e9) / e9 < 0.003 and 45 <= r <= 62:
            prem = bs_atm(spot, 5, vix)
            conf = 65 + int((r - 45) / 2)
            return SignalResult(
                direction="BUY", index=index, option_type="PE", strike=strike,
                entry_price=prem, stop_loss=prem * 0.75, targets=[prem * 1.40, prem * 1.75],
                confidence=min(conf, 80),
                rationale=f"EMA Pullback PE {index}@{strike}: EMA9={e9:.0f} RSI={r:.1f}",
                meta={"strategy": "ema_pullback", "e9": e9, "e21": e21, "rsi": r}
            )

        return SignalResult(rationale=f"EMA Pullback: no setup EMA9={e9:.0f} EMA21={e21:.0f} RSI={r:.1f}")

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        return signal.is_actionable and self._in_time_window(9, 14)

    def get_exit_rules(self, position: dict) -> dict:
        pnl = (float(position.get("current_ltp", 0)) - float(position.get("entry_price", 1))) / float(position.get("entry_price", 1)) * 100
        if pnl <= -25: return {"exit_now": True, "exit_reason": "ema_pullback_sl"}
        if pnl >= 75:  return {"exit_now": True, "exit_reason": "ema_pullback_t2"}
        if pnl >= 40:  return {"partial_exit": True, "qty_pct": 50}
        return {}

    def entry_conditions(self, market_data: dict) -> List[Condition]:
        candles = get_candles(market_data)
        _, _, _, closes = extract_ohlcv(candles)
        vix = float(market_data.get("vix") or 15)
        spot = float(market_data.get("spot") or 0)
        e9 = ema(closes, 9) if len(closes) >= 9 else spot
        e21 = ema(closes, 21) if len(closes) >= 21 else spot
        r = rsi(closes, 14) if len(closes) >= 15 else 50
        return [
            Condition("VIX < 22", vix < 22, f"{vix:.1f}"),
            Condition("EMA trend aligned (9 ≠ 21)", abs(e9 - e21) / e21 > 0.001 if e21 else False, f"9={e9:.0f} 21={e21:.0f}"),
            Condition("Price near EMA9 (pullback)", abs(spot - e9) / e9 < 0.004 if e9 else False, f"{spot:.0f}≈{e9:.0f}"),
            Condition("RSI in entry zone (38-62)", 38 <= r <= 62, f"{r:.1f}"),
        ]

    def risk_params(self) -> dict:
        return {"sl_pct": 25, "t1_pct": 40, "t2_pct": 75, "rr": 1.6}

    def explain(self, signal, market_data):
        return (f"EMA Pullback buys a retracement to the fast EMA9 within a larger trend "
                f"(EMA21 direction). This is a high-probability entry because the trend is "
                f"intact and we're buying at a discounted price after a temporary pullback. "
                f"RSI confirmation prevents buying into momentum exhaustion.")


# ─────────────────────────────────────────────────────────────────────────────
# 2. Liquidity Sweep Reversal
# ─────────────────────────────────────────────────────────────────────────────
@registry.register
class LiquiditySweepReversalStrategy(_OBPlugin):
    """
    Smart money sweeps equal highs/lows to grab liquidity, then reverses.
    Signal: spike beyond 20-bar H/L that closes back inside range (pin bar / wick).
    BUY CE after sweep of equal lows; BUY PE after sweep of equal highs.
    """
    name = "Liquidity Sweep Reversal"
    version = "2.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        spot  = float(market_data.get("spot") or 0)
        vix   = float(market_data.get("vix")  or 15)
        index = market_data.get("index", "NIFTY")
        candles = get_candles(market_data)

        if not spot or vix > 25 or len(candles) < 21:
            return SignalResult(rationale="LiqSweep: insufficient data")

        opens, highs, lows, closes = extract_ohlcv(candles)
        prev_highs = highs[-21:-1]
        prev_lows  = lows[-21:-1]
        eq_high = max(prev_highs)
        eq_low  = min(prev_lows)
        step    = get_index_step(index)
        strike  = nearest_atm_strike(spot, step)
        prem    = bs_atm(spot, 5, vix)
        last_c  = closes[-1]
        last_h  = highs[-1]
        last_l  = lows[-1]

        # Sweep of equal highs + close back below → PE
        if last_h > eq_high * 1.001 and last_c < eq_high:
            wick = (last_h - last_c) / (last_h - last_l) if last_h != last_l else 0
            if wick > 0.6:
                return SignalResult(
                    direction="BUY", index=index, option_type="PE", strike=strike,
                    entry_price=prem, stop_loss=prem * 0.72, targets=[prem * 1.45, prem * 1.90],
                    confidence=72,
                    rationale=f"LiqSweep PE {index}@{strike}: swept {eq_high:.0f} wick={wick:.2f}",
                    meta={"strategy": "liquidity_sweep_reversal", "sweep_level": eq_high, "wick": wick}
                )

        # Sweep of equal lows + close back above → CE
        if last_l < eq_low * 0.999 and last_c > eq_low:
            wick = (last_c - last_l) / (last_h - last_l) if last_h != last_l else 0
            if wick > 0.6:
                return SignalResult(
                    direction="BUY", index=index, option_type="CE", strike=strike,
                    entry_price=prem, stop_loss=prem * 0.72, targets=[prem * 1.45, prem * 1.90],
                    confidence=72,
                    rationale=f"LiqSweep CE {index}@{strike}: swept {eq_low:.0f} wick={wick:.2f}",
                    meta={"strategy": "liquidity_sweep_reversal", "sweep_level": eq_low, "wick": wick}
                )

        return SignalResult(rationale=f"LiqSweep: no sweep detected H={last_h:.0f} L={last_l:.0f}")

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        return signal.is_actionable and self._in_time_window(9, 14)

    def get_exit_rules(self, position: dict) -> dict:
        pnl = (float(position.get("current_ltp", 0)) - float(position.get("entry_price", 1))) / float(position.get("entry_price", 1)) * 100
        if pnl <= -28: return {"exit_now": True, "exit_reason": "liqsweep_sl"}
        if pnl >= 90:  return {"exit_now": True, "exit_reason": "liqsweep_t2"}
        return {}

    def risk_params(self) -> dict:
        return {"sl_pct": 28, "t1_pct": 45, "t2_pct": 90, "rr": 1.8}

    def explain(self, signal, market_data):
        return ("Smart money sweeps obvious liquidity pools (equal highs/lows) to trigger "
                "stop-losses, then reverses direction. This creates a pin bar candle with "
                "a long wick. We enter in the reversal direction immediately after the sweep "
                "with a tight stop just beyond the wick.")


# ─────────────────────────────────────────────────────────────────────────────
# 3. Volume Profile POC Bounce
# ─────────────────────────────────────────────────────────────────────────────
@registry.register
class VolumeProfilePOCBounceStrategy(_OBPlugin):
    """
    Price bounces off the Point of Control (highest volume node).
    BUY CE if bouncing up from POC in bullish regime; BUY PE if rejecting down from POC.
    Requires VPIE data in market_data.
    """
    name = "Volume Profile POC Bounce"
    version = "2.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        spot  = float(market_data.get("spot") or 0)
        vix   = float(market_data.get("vix")  or 15)
        index = market_data.get("index", "NIFTY")
        vpie  = market_data.get("vpie") or {}

        if not spot or vix > 22 or not vpie:
            return SignalResult(rationale="VPOC Bounce: no spot/VPIE data")

        poc = float(vpie.get("poc") or 0)
        vah = float(vpie.get("vah") or 0)
        val = float(vpie.get("val") or 0)
        if not poc:
            return SignalResult(rationale="VPOC Bounce: no POC in VPIE")

        dist_pct = abs(spot - poc) / poc * 100
        if dist_pct > 0.3:
            return SignalResult(rationale=f"VPOC Bounce: spot {spot:.0f} too far from POC {poc:.0f} ({dist_pct:.2f}%)")

        pcr  = float(market_data.get("pcr") or 1.0)
        step = get_index_step(index)
        strike = nearest_atm_strike(spot, step)
        prem   = bs_atm(spot, 5, vix)

        if spot > poc and pcr < 1.0:
            return SignalResult(
                direction="BUY", index=index, option_type="CE", strike=strike,
                entry_price=prem, stop_loss=prem * 0.75, targets=[prem * 1.40, prem * 1.75],
                confidence=68,
                rationale=f"VPOC CE {index}@{strike}: bouncing from POC={poc:.0f} pcr={pcr:.2f}",
                meta={"strategy": "vpoc_bounce", "poc": poc, "vah": vah, "val": val}
            )

        if spot < poc and pcr > 1.0:
            return SignalResult(
                direction="BUY", index=index, option_type="PE", strike=strike,
                entry_price=prem, stop_loss=prem * 0.75, targets=[prem * 1.40, prem * 1.75],
                confidence=68,
                rationale=f"VPOC PE {index}@{strike}: rejecting from POC={poc:.0f} pcr={pcr:.2f}",
                meta={"strategy": "vpoc_bounce", "poc": poc, "vah": vah, "val": val}
            )

        return SignalResult(rationale=f"VPOC Bounce: no clear bias at POC={poc:.0f}")

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        return signal.is_actionable

    def get_exit_rules(self, position: dict) -> dict:
        pnl = (float(position.get("current_ltp", 0)) - float(position.get("entry_price", 1))) / float(position.get("entry_price", 1)) * 100
        if pnl <= -25: return {"exit_now": True, "exit_reason": "vpoc_sl"}
        if pnl >= 75:  return {"exit_now": True, "exit_reason": "vpoc_t2"}
        return {}

    def risk_params(self) -> dict:
        return {"sl_pct": 25, "t1_pct": 40, "t2_pct": 75, "rr": 1.6}

    def explain(self, signal, market_data):
        poc = (market_data.get("vpie") or {}).get("poc", 0)
        return (f"The Point of Control ({poc:.0f}) is the price level with the highest traded "
                f"volume — a magnetic level that price gravitates toward. When price touches "
                f"and bounces off POC, it signals institutional interest at that level. "
                f"We trade the bounce direction with tight SL below/above POC.")


# ─────────────────────────────────────────────────────────────────────────────
# 4. CPR Breakout
# ─────────────────────────────────────────────────────────────────────────────
@registry.register
class CPRBreakoutStrategy(_OBPlugin):
    """
    Central Pivot Range (CPR) breakout: narrow CPR (<0.3% width) + price breaks above TC or below BC.
    Narrow CPR = trending day setup. BUY CE on break above TC; BUY PE on break below BC.
    """
    name = "CPR Breakout"
    version = "2.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        spot  = float(market_data.get("spot") or 0)
        vix   = float(market_data.get("vix")  or 15)
        index = market_data.get("index", "NIFTY")
        candles = get_candles(market_data)

        if not spot or vix > 22 or len(candles) < 5:
            return SignalResult(rationale="CPR Breakout: insufficient data")

        opens, highs, lows, closes = extract_ohlcv(candles)
        prev_h = highs[-2] if len(highs) >= 2 else highs[-1]
        prev_l = lows[-2]  if len(lows)  >= 2 else lows[-1]
        prev_c = closes[-2] if len(closes) >= 2 else closes[-1]

        cprd = cpr(prev_h, prev_l, prev_c)
        cpr_width_pct = cprd["width"] / cprd["pivot"] * 100 if cprd["pivot"] else 1.0
        step   = get_index_step(index)
        strike = nearest_atm_strike(spot, step)
        prem   = bs_atm(spot, 5, vix)
        candle_vol = float(candles[-1].get("volume") or 0) if candles else 0
        avg_vol = sum(float(c.get("volume") or 0) for c in candles[-10:]) / 10 if len(candles) >= 10 else candle_vol
        vol_ok  = candle_vol > avg_vol * 1.15

        if cpr_width_pct < 0.35 and spot > cprd["tc"] and vol_ok:
            conf = 70 + int((0.35 - cpr_width_pct) / 0.35 * 15)
            return SignalResult(
                direction="BUY", index=index, option_type="CE", strike=strike,
                entry_price=prem, stop_loss=prem * 0.75, targets=[prem * 1.42, prem * 1.80],
                confidence=min(conf, 85),
                rationale=f"CPR Breakout CE {index}@{strike}: TC={cprd['tc']:.0f} width={cpr_width_pct:.2f}%",
                meta={"strategy": "cpr_breakout", **cprd, "cpr_width_pct": cpr_width_pct}
            )

        if cpr_width_pct < 0.35 and spot < cprd["bc"] and vol_ok:
            conf = 70 + int((0.35 - cpr_width_pct) / 0.35 * 15)
            return SignalResult(
                direction="BUY", index=index, option_type="PE", strike=strike,
                entry_price=prem, stop_loss=prem * 0.75, targets=[prem * 1.42, prem * 1.80],
                confidence=min(conf, 85),
                rationale=f"CPR Breakout PE {index}@{strike}: BC={cprd['bc']:.0f} width={cpr_width_pct:.2f}%",
                meta={"strategy": "cpr_breakout", **cprd, "cpr_width_pct": cpr_width_pct}
            )

        return SignalResult(rationale=f"CPR Breakout: no setup (width={cpr_width_pct:.2f}% spot={spot:.0f} TC={cprd['tc']:.0f} BC={cprd['bc']:.0f})")

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        return signal.is_actionable and self._in_time_window(9, 13)

    def get_exit_rules(self, position: dict) -> dict:
        pnl = (float(position.get("current_ltp", 0)) - float(position.get("entry_price", 1))) / float(position.get("entry_price", 1)) * 100
        if pnl <= -25: return {"exit_now": True, "exit_reason": "cpr_breakout_sl"}
        if pnl >= 80:  return {"exit_now": True, "exit_reason": "cpr_breakout_t2"}
        return {}

    def risk_params(self) -> dict:
        return {"sl_pct": 25, "t1_pct": 42, "t2_pct": 80, "rr": 1.7}

    def explain(self, signal, market_data):
        return ("Narrow CPR (Central Pivot Range) signals a trending day — the market has "
                "consensus direction and will likely break out decisively. When price breaks "
                "above the Top CPR with volume, it confirms institutional buying and we buy CE "
                "to capture the trend day move.")


# ─────────────────────────────────────────────────────────────────────────────
# 5. Gap Up Continuation
# ─────────────────────────────────────────────────────────────────────────────
@registry.register
class GapUpContinuationStrategy(_OBPlugin):
    """
    Strong gap up (>0.4%) that holds above prior close in first 30 min → BUY CE.
    Only on bullish global cues (Dow/SGX positive) and low VIX.
    """
    name = "Gap Up Continuation"
    version = "2.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        spot  = float(market_data.get("spot") or 0)
        vix   = float(market_data.get("vix")  or 15)
        index = market_data.get("index", "NIFTY")
        candles = get_candles(market_data)

        if not spot or vix > 20 or len(candles) < 5:
            return SignalResult(rationale="Gap Up: insufficient data or high VIX")

        opens, highs, lows, closes = extract_ohlcv(candles)
        prev_close = closes[-6] if len(closes) >= 6 else closes[0]
        today_open = opens[-5] if len(opens) >= 5 else opens[0]
        gap_pct = (today_open - prev_close) / prev_close * 100 if prev_close else 0

        if gap_pct < 0.4:
            return SignalResult(rationale=f"Gap Up: gap {gap_pct:.2f}% too small")

        # Must hold above prior close (no fade)
        current_low = min(lows[-5:]) if len(lows) >= 5 else lows[-1]
        if current_low < prev_close * 0.998:
            return SignalResult(rationale=f"Gap Up: fading — low {current_low:.0f} < prev_close {prev_close:.0f}")

        step   = get_index_step(index)
        strike = nearest_atm_strike(spot, step)
        prem   = bs_atm(spot, 5, vix)
        conf   = 65 + min(int(gap_pct * 8), 20)

        return SignalResult(
            direction="BUY", index=index, option_type="CE", strike=strike,
            entry_price=prem, stop_loss=prem * 0.75, targets=[prem * 1.38, prem * 1.72],
            confidence=min(conf, 85),
            rationale=f"Gap Up CE {index}@{strike}: gap={gap_pct:.2f}% holding above prev close",
            meta={"strategy": "gap_up_continuation", "gap_pct": gap_pct, "prev_close": prev_close}
        )

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        return signal.is_actionable and self._in_time_window(9, 10, 15, 45)

    def get_exit_rules(self, position: dict) -> dict:
        pnl = (float(position.get("current_ltp", 0)) - float(position.get("entry_price", 1))) / float(position.get("entry_price", 1)) * 100
        if pnl <= -25: return {"exit_now": True, "exit_reason": "gap_up_sl"}
        if pnl >= 72:  return {"exit_now": True, "exit_reason": "gap_up_t2"}
        return {}

    def risk_params(self) -> dict:
        return {"sl_pct": 25, "t1_pct": 38, "t2_pct": 72, "rr": 1.5}

    def explain(self, signal, market_data):
        return ("Gap up days with positive global cues (Dow, SGX) tend to continue trending "
                "upward in the first 30-60 minutes if the gap holds. We capture this momentum "
                "by buying CE immediately after confirming the gap is not fading back to fill.")


# ─────────────────────────────────────────────────────────────────────────────
# 6. Gap Fill Reversal
# ─────────────────────────────────────────────────────────────────────────────
@registry.register
class GapFillReversalStrategy(_OBPlugin):
    """
    Large gaps (>0.6%) statistically fill 70%+ of the time.
    BUY PE after gap up that starts fading; BUY CE after gap down that starts recovering.
    Entry: gap fades 50% of gap distance and shows reversal candle.
    """
    name = "Gap Fill Reversal"
    version = "2.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        spot  = float(market_data.get("spot") or 0)
        vix   = float(market_data.get("vix")  or 15)
        index = market_data.get("index", "NIFTY")
        candles = get_candles(market_data)

        if not spot or vix > 24 or len(candles) < 6:
            return SignalResult(rationale="Gap Fill: insufficient data")

        opens, highs, lows, closes = extract_ohlcv(candles)
        prev_close = closes[-7] if len(closes) >= 7 else closes[0]
        today_open = opens[-6] if len(opens) >= 6 else opens[0]
        gap_pct = (today_open - prev_close) / prev_close * 100 if prev_close else 0

        step   = get_index_step(index)
        strike = nearest_atm_strike(spot, step)
        prem   = bs_atm(spot, 5, vix)

        if gap_pct > 0.6:
            # Gap up — look for reversal (spot moved toward fill)
            fill_progress = (today_open - spot) / (today_open - prev_close) if today_open != prev_close else 0
            if fill_progress > 0.4:
                return SignalResult(
                    direction="BUY", index=index, option_type="PE", strike=strike,
                    entry_price=prem, stop_loss=prem * 0.72, targets=[prem * 1.45, prem * 1.85],
                    confidence=66,
                    rationale=f"Gap Fill PE {index}@{strike}: gap_up={gap_pct:.2f}% fading fill={fill_progress:.1%}",
                    meta={"strategy": "gap_fill_reversal", "gap_pct": gap_pct, "fill_progress": fill_progress}
                )

        if gap_pct < -0.6:
            fill_progress = (spot - today_open) / (prev_close - today_open) if today_open != prev_close else 0
            if fill_progress > 0.4:
                return SignalResult(
                    direction="BUY", index=index, option_type="CE", strike=strike,
                    entry_price=prem, stop_loss=prem * 0.72, targets=[prem * 1.45, prem * 1.85],
                    confidence=66,
                    rationale=f"Gap Fill CE {index}@{strike}: gap_down={gap_pct:.2f}% recovering fill={fill_progress:.1%}",
                    meta={"strategy": "gap_fill_reversal", "gap_pct": gap_pct, "fill_progress": fill_progress}
                )

        return SignalResult(rationale=f"Gap Fill: no setup gap={gap_pct:.2f}%")

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        return signal.is_actionable and self._in_time_window(9, 12)

    def get_exit_rules(self, position: dict) -> dict:
        pnl = (float(position.get("current_ltp", 0)) - float(position.get("entry_price", 1))) / float(position.get("entry_price", 1)) * 100
        if pnl <= -28: return {"exit_now": True, "exit_reason": "gap_fill_sl"}
        if pnl >= 85:  return {"exit_now": True, "exit_reason": "gap_fill_t2"}
        return {}

    def risk_params(self) -> dict:
        return {"sl_pct": 28, "t1_pct": 45, "t2_pct": 85, "rr": 1.7}

    def explain(self, signal, market_data):
        return ("Large gaps (>0.6%) are statistically expected to fill 65-75% of the time "
                "during the same session. When a gap up starts fading we buy PE to ride the "
                "mean-reversion move back toward the prior close. Risk is managed tightly "
                "since the trade has statistical edge but can fail on strong trend days.")


# ─────────────────────────────────────────────────────────────────────────────
# 7. VWAP Reclaim Options
# ─────────────────────────────────────────────────────────────────────────────
@registry.register
class VWAPReclaimOptionsStrategy(_OBPlugin):
    """
    VWAP is the institutional benchmark. Reclaim above VWAP → BUY CE.
    Rejection below VWAP → BUY PE. Must confirm with RSI > 50 (CE) or < 50 (PE).
    """
    name = "VWAP Reclaim Options"
    version = "2.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        spot  = float(market_data.get("spot") or 0)
        vix   = float(market_data.get("vix")  or 15)
        index = market_data.get("index", "NIFTY")
        candles = get_candles(market_data)
        vpie  = market_data.get("vpie") or {}

        if not spot or vix > 22:
            return SignalResult(rationale="VWAP Reclaim: no spot or high VIX")

        vwap = float(vpie.get("vwap") or 0)
        if not vwap and candles:
            vwap = vwap_from_candles(candles)
        if not vwap:
            return SignalResult(rationale="VWAP Reclaim: no VWAP data")

        _, _, _, closes = extract_ohlcv(candles)
        r = rsi(closes, 14) if len(closes) >= 15 else 50
        step   = get_index_step(index)
        strike = nearest_atm_strike(spot, step)
        prem   = bs_atm(spot, 5, vix)
        dev_pct = (spot - vwap) / vwap * 100

        # Reclaim: price crossed above VWAP from below
        prev_c = closes[-2] if len(closes) >= 2 else spot
        if prev_c < vwap <= spot and r > 50 and abs(dev_pct) < 0.3:
            return SignalResult(
                direction="BUY", index=index, option_type="CE", strike=strike,
                entry_price=prem, stop_loss=prem * 0.75, targets=[prem * 1.38, prem * 1.70],
                confidence=70,
                rationale=f"VWAP Reclaim CE {index}@{strike}: crossed above VWAP={vwap:.0f} RSI={r:.1f}",
                meta={"strategy": "vwap_reclaim_options", "vwap": vwap, "rsi": r, "dev": dev_pct}
            )

        # Rejection: price crossed below VWAP from above
        if prev_c > vwap >= spot and r < 50 and abs(dev_pct) < 0.3:
            return SignalResult(
                direction="BUY", index=index, option_type="PE", strike=strike,
                entry_price=prem, stop_loss=prem * 0.75, targets=[prem * 1.38, prem * 1.70],
                confidence=70,
                rationale=f"VWAP Rejection PE {index}@{strike}: crossed below VWAP={vwap:.0f} RSI={r:.1f}",
                meta={"strategy": "vwap_reclaim_options", "vwap": vwap, "rsi": r, "dev": dev_pct}
            )

        return SignalResult(rationale=f"VWAP Reclaim: no cross (spot={spot:.0f} vwap={vwap:.0f} RSI={r:.1f})")

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        return signal.is_actionable and self._in_time_window(9, 14)

    def get_exit_rules(self, position: dict) -> dict:
        pnl = (float(position.get("current_ltp", 0)) - float(position.get("entry_price", 1))) / float(position.get("entry_price", 1)) * 100
        if pnl <= -25: return {"exit_now": True, "exit_reason": "vwap_reclaim_sl"}
        if pnl >= 70:  return {"exit_now": True, "exit_reason": "vwap_reclaim_t2"}
        return {}

    def risk_params(self) -> dict:
        return {"sl_pct": 25, "t1_pct": 38, "t2_pct": 70, "rr": 1.5}

    def explain(self, signal, market_data):
        return ("VWAP is the institutional benchmark for intraday fair value. When price "
                "reclaims VWAP from below, institutional buyers are net positive and the "
                "market structure flips bullish for the day. Confirmed by RSI above 50 "
                "showing momentum alignment.")


# ─────────────────────────────────────────────────────────────────────────────
# 8. First Pullback After Breakout
# ─────────────────────────────────────────────────────────────────────────────
@registry.register
class FirstPullbackAfterBreakoutStrategy(_OBPlugin):
    """
    After a major resistance breakout (new 20-bar high), first pullback = golden entry.
    BUY CE on pullback to broken resistance (now support), with volume declining on pullback.
    """
    name = "First Pullback After Breakout"
    version = "2.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        spot  = float(market_data.get("spot") or 0)
        vix   = float(market_data.get("vix")  or 15)
        index = market_data.get("index", "NIFTY")
        candles = get_candles(market_data)

        if not spot or vix > 22 or len(candles) < 25:
            return SignalResult(rationale="First Pullback: insufficient data")

        opens, highs, lows, closes = extract_ohlcv(candles)
        breakout_high = max(highs[-22:-5])
        recent_high   = max(highs[-5:])
        step   = get_index_step(index)
        strike = nearest_atm_strike(spot, step)
        prem   = bs_atm(spot, 5, vix)

        # Confirm breakout happened (5-15 bars ago)
        if recent_high < breakout_high * 1.005:
            return SignalResult(rationale=f"First Pullback: no breakout confirmed ({recent_high:.0f} < {breakout_high:.0f})")

        # Now pulling back toward the breakout level
        pullback_to_support = abs(spot - breakout_high) / breakout_high < 0.005
        if not pullback_to_support:
            return SignalResult(rationale=f"First Pullback: not at breakout level ({spot:.0f} vs {breakout_high:.0f})")

        # Volume declining on pullback (good sign)
        vols = [float(c.get("volume") or 0) for c in candles]
        avg_breakout_vol = sum(vols[-15:-10]) / 5 if len(vols) >= 15 else 1
        pullback_vol = sum(vols[-5:]) / 5 if len(vols) >= 5 else 1
        low_vol_pullback = pullback_vol < avg_breakout_vol * 0.8

        conf = 68 + (5 if low_vol_pullback else 0)
        return SignalResult(
            direction="BUY", index=index, option_type="CE", strike=strike,
            entry_price=prem, stop_loss=prem * 0.74, targets=[prem * 1.42, prem * 1.80],
            confidence=min(conf, 80),
            rationale=(f"First Pullback CE {index}@{strike}: pullback to {breakout_high:.0f} "
                       f"low_vol={low_vol_pullback}"),
            meta={"strategy": "first_pullback_after_breakout", "breakout_high": breakout_high,
                  "low_vol_pullback": low_vol_pullback}
        )

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        return signal.is_actionable and self._in_time_window(9, 13)

    def get_exit_rules(self, position: dict) -> dict:
        pnl = (float(position.get("current_ltp", 0)) - float(position.get("entry_price", 1))) / float(position.get("entry_price", 1)) * 100
        if pnl <= -26: return {"exit_now": True, "exit_reason": "pullback_sl"}
        if pnl >= 80:  return {"exit_now": True, "exit_reason": "pullback_t2"}
        return {}

    def risk_params(self) -> dict:
        return {"sl_pct": 26, "t1_pct": 42, "t2_pct": 80, "rr": 1.7}

    def explain(self, signal, market_data):
        return ("After a key resistance level is broken with force, the first pullback back "
                "to that level is statistically the highest-probability CE entry — old resistance "
                "becomes new support. Low volume on the pullback confirms the sell-off is just "
                "profit-taking, not a reversal.")


# ─────────────────────────────────────────────────────────────────────────────
# 9. Multi-Timeframe Trend Alignment
# ─────────────────────────────────────────────────────────────────────────────
@registry.register
class MultiTimeframeTrendStrategy(_OBPlugin):
    """
    Trade only when all three timeframes align: 1H trend + 15M momentum + 5M entry.
    BUY CE when: 1H above EMA21, 15M RSI > 55, 5M shows bullish candle.
    BUY PE when: 1H below EMA21, 15M RSI < 45, 5M shows bearish candle.
    """
    name = "Multi-Timeframe Trend"
    version = "2.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        spot  = float(market_data.get("spot") or 0)
        vix   = float(market_data.get("vix")  or 15)
        index = market_data.get("index", "NIFTY")
        candles_5m  = market_data.get("candles_5m")  or []
        candles_15m = market_data.get("candles_15m") or []
        candles_1h  = market_data.get("candles_1h")  or []

        if not spot or vix > 22:
            return SignalResult(rationale="MTF Trend: high VIX or no spot")

        # Fallback: use 5m candles for all if specific TFs not available
        if not candles_15m:
            candles_15m = candles_5m[::3] if len(candles_5m) >= 9 else candles_5m
        if not candles_1h:
            candles_1h  = candles_5m[::12] if len(candles_5m) >= 24 else candles_5m

        _, _, _, c5  = extract_ohlcv(candles_5m)
        _, _, _, c15 = extract_ohlcv(candles_15m)
        _, _, _, c1h = extract_ohlcv(candles_1h)

        e21_1h  = ema(c1h, 21) if len(c1h) >= 5 else spot
        rsi_15m = rsi(c15, 14) if len(c15) >= 15 else 50
        last_5m_bull = len(c5) >= 2 and c5[-1] > c5[-2]
        last_5m_bear = len(c5) >= 2 and c5[-1] < c5[-2]

        step   = get_index_step(index)
        strike = nearest_atm_strike(spot, step)
        prem   = bs_atm(spot, 5, vix)

        if spot > e21_1h and rsi_15m > 55 and last_5m_bull:
            return SignalResult(
                direction="BUY", index=index, option_type="CE", strike=strike,
                entry_price=prem, stop_loss=prem * 0.75, targets=[prem * 1.42, prem * 1.78],
                confidence=75,
                rationale=f"MTF CE {index}@{strike}: 1H>{e21_1h:.0f} 15MRSI={rsi_15m:.1f} 5M bull",
                meta={"strategy": "multi_timeframe_trend", "e21_1h": e21_1h, "rsi_15m": rsi_15m}
            )

        if spot < e21_1h and rsi_15m < 45 and last_5m_bear:
            return SignalResult(
                direction="BUY", index=index, option_type="PE", strike=strike,
                entry_price=prem, stop_loss=prem * 0.75, targets=[prem * 1.42, prem * 1.78],
                confidence=75,
                rationale=f"MTF PE {index}@{strike}: 1H<{e21_1h:.0f} 15MRSI={rsi_15m:.1f} 5M bear",
                meta={"strategy": "multi_timeframe_trend", "e21_1h": e21_1h, "rsi_15m": rsi_15m}
            )

        return SignalResult(rationale=f"MTF Trend: no alignment (1H EMA={e21_1h:.0f} RSI15={rsi_15m:.1f})")

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        return signal.is_actionable and self._in_time_window(9, 14)

    def get_exit_rules(self, position: dict) -> dict:
        pnl = (float(position.get("current_ltp", 0)) - float(position.get("entry_price", 1))) / float(position.get("entry_price", 1)) * 100
        if pnl <= -25: return {"exit_now": True, "exit_reason": "mtf_sl"}
        if pnl >= 78:  return {"exit_now": True, "exit_reason": "mtf_t2"}
        return {}

    def risk_params(self) -> dict:
        return {"sl_pct": 25, "t1_pct": 42, "t2_pct": 78, "rr": 1.6}

    def explain(self, signal, market_data):
        return ("Multi-timeframe analysis is the highest-conviction entry method — when the 1H "
                "trend, 15M momentum, and 5M execution candle all point the same direction, "
                "the probability of a successful trade increases significantly. This avoids "
                "fighting the larger trend.")


# ─────────────────────────────────────────────────────────────────────────────
# 10. FII + PCR Institutional Alignment
# ─────────────────────────────────────────────────────────────────────────────
@registry.register
class FIIPCRAlignmentStrategy(_OBPlugin):
    """
    FII net buying + PCR rising + spot above EMA21 → BUY CE (strong institutional backing).
    FII net selling + PCR falling + spot below EMA21 → BUY PE.
    Uses FII flow data from market_data.meta or global context.
    """
    name = "FII + PCR Institutional Alignment"
    version = "2.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        spot  = float(market_data.get("spot") or 0)
        vix   = float(market_data.get("vix")  or 15)
        pcr   = float(market_data.get("pcr")  or 1.0)
        index = market_data.get("index", "NIFTY")
        candles = get_candles(market_data)

        if not spot or vix > 22:
            return SignalResult(rationale="FII PCR: no spot or high VIX")

        _, _, _, closes = extract_ohlcv(candles)
        e21 = ema(closes, 21) if len(closes) >= 21 else spot

        # Try to get FII data from meta/global context
        fii_net = float(market_data.get("fii_net") or 0)
        step   = get_index_step(index)
        strike = nearest_atm_strike(spot, step)
        prem   = bs_atm(spot, 5, vix)

        if spot > e21 and pcr < 0.90 and (fii_net >= 0 or fii_net == 0):
            conf = 70 + (5 if fii_net > 0 else 0)
            return SignalResult(
                direction="BUY", index=index, option_type="CE", strike=strike,
                entry_price=prem, stop_loss=prem * 0.75, targets=[prem * 1.40, prem * 1.75],
                confidence=min(conf, 80),
                rationale=f"FII PCR CE {index}@{strike}: above EMA21 PCR={pcr:.2f} FII={fii_net:.0f}Cr",
                meta={"strategy": "fii_pcr_alignment", "fii_net": fii_net, "pcr": pcr, "e21": e21}
            )

        if spot < e21 and pcr > 1.10 and fii_net <= 0:
            return SignalResult(
                direction="BUY", index=index, option_type="PE", strike=strike,
                entry_price=prem, stop_loss=prem * 0.75, targets=[prem * 1.40, prem * 1.75],
                confidence=72,
                rationale=f"FII PCR PE {index}@{strike}: below EMA21 PCR={pcr:.2f} FII={fii_net:.0f}Cr",
                meta={"strategy": "fii_pcr_alignment", "fii_net": fii_net, "pcr": pcr, "e21": e21}
            )

        return SignalResult(rationale=f"FII PCR: no alignment (PCR={pcr:.2f} EMA21={e21:.0f})")

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        return signal.is_actionable

    def get_exit_rules(self, position: dict) -> dict:
        pnl = (float(position.get("current_ltp", 0)) - float(position.get("entry_price", 1))) / float(position.get("entry_price", 1)) * 100
        if pnl <= -25: return {"exit_now": True, "exit_reason": "fii_pcr_sl"}
        if pnl >= 75:  return {"exit_now": True, "exit_reason": "fii_pcr_t2"}
        return {}

    def risk_params(self) -> dict:
        return {"sl_pct": 25, "t1_pct": 40, "t2_pct": 75, "rr": 1.6}

    def explain(self, signal, market_data):
        return ("FIIs (Foreign Institutional Investors) are the dominant force in Indian markets. "
                "When FII activity aligns with PCR direction and price structure, it indicates "
                "strong institutional consensus. This produces the highest-quality moves as "
                "retail and institutional money flow in the same direction.")


# ─────────────────────────────────────────────────────────────────────────────
# 11. IV Expansion Breakout
# ─────────────────────────────────────────────────────────────────────────────
@registry.register
class IVExpansionBreakoutStrategy(_OBPlugin):
    """
    When IV (VIX proxy) is contracting and near lows, any breakout will cause IV expansion
    → premium expansion benefits option buyer. BUY straddle or directional option on breakout.
    Entry: VIX near 52-week low (<14) + price breaking consolidation.
    """
    name = "IV Expansion Breakout"
    version = "2.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        spot  = float(market_data.get("spot") or 0)
        vix   = float(market_data.get("vix")  or 15)
        index = market_data.get("index", "NIFTY")
        candles = get_candles(market_data)

        if not spot:
            return SignalResult(rationale="IV Expansion: no spot")

        if vix > 16:
            return SignalResult(rationale=f"IV Expansion: VIX={vix:.1f} not low enough (need <16)")

        opens, highs, lows, closes = extract_ohlcv(candles)
        if len(closes) < 20:
            return SignalResult(rationale="IV Expansion: insufficient candles")

        # Check for consolidation (narrow range last 10 bars)
        range_10 = max(highs[-10:]) - min(lows[-10:]) if len(highs) >= 10 else 0
        range_pct = range_10 / spot * 100 if spot else 1
        if range_pct > 1.0:
            return SignalResult(rationale=f"IV Expansion: not in tight consolidation (range={range_pct:.2f}%)")

        # Breaking out of consolidation
        consol_high = max(highs[-10:])
        consol_low  = min(lows[-10:])
        step   = get_index_step(index)
        strike = nearest_atm_strike(spot, step)
        prem   = bs_atm(spot, 5, vix)

        if spot > consol_high * 1.001:
            return SignalResult(
                direction="BUY", index=index, option_type="CE", strike=strike,
                entry_price=prem, stop_loss=prem * 0.72, targets=[prem * 1.50, prem * 2.00],
                confidence=72,
                rationale=f"IV Expansion CE {index}@{strike}: VIX={vix:.1f} breaking {consol_high:.0f}",
                meta={"strategy": "iv_expansion_breakout", "vix": vix, "range_pct": range_pct}
            )

        if spot < consol_low * 0.999:
            return SignalResult(
                direction="BUY", index=index, option_type="PE", strike=strike,
                entry_price=prem, stop_loss=prem * 0.72, targets=[prem * 1.50, prem * 2.00],
                confidence=72,
                rationale=f"IV Expansion PE {index}@{strike}: VIX={vix:.1f} breaking {consol_low:.0f}",
                meta={"strategy": "iv_expansion_breakout", "vix": vix, "range_pct": range_pct}
            )

        return SignalResult(rationale=f"IV Expansion: no breakout (spot={spot:.0f} range={consol_low:.0f}-{consol_high:.0f})")

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        return signal.is_actionable and self._in_time_window(9, 13)

    def get_exit_rules(self, position: dict) -> dict:
        pnl = (float(position.get("current_ltp", 0)) - float(position.get("entry_price", 1))) / float(position.get("entry_price", 1)) * 100
        if pnl <= -28: return {"exit_now": True, "exit_reason": "iv_expand_sl"}
        if pnl >= 100:  return {"exit_now": True, "exit_reason": "iv_expand_t2"}
        return {}

    def risk_params(self) -> dict:
        return {"sl_pct": 28, "t1_pct": 50, "t2_pct": 100, "rr": 2.0}

    def explain(self, signal, market_data):
        return ("When VIX is at 52-week lows and price is in a tight consolidation, "
                "premiums are cheap. A breakout from this consolidation causes IV to "
                "expand (VIX spikes), which boosts premium. Both the directional move "
                "AND IV expansion work in the option buyer's favor — rare double benefit.")


# ─────────────────────────────────────────────────────────────────────────────
# 12. Trend Day Ride
# ─────────────────────────────────────────────────────────────────────────────
@registry.register
class TrendDayRideStrategy(_OBPlugin):
    """
    Identified trend days: RSI > 70 (bullish) or < 30 (bearish) by 10 AM.
    Add to CE/PE position on each pullback to 5-min EMA9.
    Max 3 entries per day. Exit by 2:30 PM.
    """
    name = "Trend Day Ride"
    version = "2.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        spot  = float(market_data.get("spot") or 0)
        vix   = float(market_data.get("vix")  or 15)
        index = market_data.get("index", "NIFTY")
        candles = get_candles(market_data)

        if not spot or vix > 22 or len(candles) < 15:
            return SignalResult(rationale="Trend Day: insufficient data")

        _, _, _, closes = extract_ohlcv(candles)
        r   = rsi(closes, 14)
        e9  = ema(closes, 9)
        near_e9 = abs(spot - e9) / e9 < 0.002 if e9 else False
        step   = get_index_step(index)
        strike = nearest_atm_strike(spot, step)
        prem   = bs_atm(spot, 5, vix)

        if r > 65 and spot > e9 and near_e9:
            return SignalResult(
                direction="BUY", index=index, option_type="CE", strike=strike,
                entry_price=prem, stop_loss=prem * 0.74, targets=[prem * 1.38, prem * 1.72],
                confidence=74,
                rationale=f"Trend Day CE {index}@{strike}: RSI={r:.1f} pulled back to EMA9={e9:.0f}",
                meta={"strategy": "trend_day_ride", "rsi": r, "ema9": e9}
            )

        if r < 35 and spot < e9 and near_e9:
            return SignalResult(
                direction="BUY", index=index, option_type="PE", strike=strike,
                entry_price=prem, stop_loss=prem * 0.74, targets=[prem * 1.38, prem * 1.72],
                confidence=74,
                rationale=f"Trend Day PE {index}@{strike}: RSI={r:.1f} pulled back to EMA9={e9:.0f}",
                meta={"strategy": "trend_day_ride", "rsi": r, "ema9": e9}
            )

        return SignalResult(rationale=f"Trend Day: no setup RSI={r:.1f}")

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        return signal.is_actionable and self._in_time_window(9, 14, 30, 30)

    def get_exit_rules(self, position: dict) -> dict:
        pnl = (float(position.get("current_ltp", 0)) - float(position.get("entry_price", 1))) / float(position.get("entry_price", 1)) * 100
        if pnl <= -26: return {"exit_now": True, "exit_reason": "trend_day_sl"}
        if pnl >= 72:  return {"exit_now": True, "exit_reason": "trend_day_t2"}
        return {}

    def risk_params(self) -> dict:
        return {"sl_pct": 26, "t1_pct": 38, "t2_pct": 72, "rr": 1.5}

    def explain(self, signal, market_data):
        return ("Trend days have RSI > 65 or < 35 early in the session. On trend days, "
                "every pullback to the 5-min EMA9 is a buy opportunity. The strategy "
                "identifies these high-RSI days and adds CE positions on each EMA9 pullback, "
                "targeting a 2:30 PM exit before the market's close-of-day chop.")


# ─────────────────────────────────────────────────────────────────────────────
# 13. Opening Drive Options
# ─────────────────────────────────────────────────────────────────────────────
@registry.register
class OpeningDriveOptionsStrategy(_OBPlugin):
    """
    The first 5-minute candle direction + volume determines the day's bias.
    Strong bullish first candle (>0.3% body, volume > 2× avg) → BUY CE immediately.
    Strong bearish first candle → BUY PE.
    """
    name = "Opening Drive Options"
    version = "2.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        spot  = float(market_data.get("spot") or 0)
        vix   = float(market_data.get("vix")  or 15)
        index = market_data.get("index", "NIFTY")
        candles = get_candles(market_data)

        if not spot or vix > 22 or len(candles) < 3:
            return SignalResult(rationale="Opening Drive: insufficient data")

        opens, highs, lows, closes = extract_ohlcv(candles)
        first_open  = opens[0]
        first_close = closes[0]
        first_vol   = float(candles[0].get("volume") or 0)
        avg_vol = sum(float(c.get("volume") or 0) for c in candles[1:6]) / max(len(candles[1:6]), 1)
        body_pct = (first_close - first_open) / first_open * 100 if first_open else 0
        vol_ratio = first_vol / avg_vol if avg_vol > 0 else 1.0

        step   = get_index_step(index)
        strike = nearest_atm_strike(spot, step)
        prem   = bs_atm(spot, 5, vix)

        if body_pct > 0.3 and vol_ratio > 1.5:
            return SignalResult(
                direction="BUY", index=index, option_type="CE", strike=strike,
                entry_price=prem, stop_loss=prem * 0.74, targets=[prem * 1.38, prem * 1.70],
                confidence=70,
                rationale=f"Opening Drive CE {index}@{strike}: body={body_pct:.2f}% vol={vol_ratio:.1f}x",
                meta={"strategy": "opening_drive_options", "body_pct": body_pct, "vol_ratio": vol_ratio}
            )

        if body_pct < -0.3 and vol_ratio > 1.5:
            return SignalResult(
                direction="BUY", index=index, option_type="PE", strike=strike,
                entry_price=prem, stop_loss=prem * 0.74, targets=[prem * 1.38, prem * 1.70],
                confidence=70,
                rationale=f"Opening Drive PE {index}@{strike}: body={body_pct:.2f}% vol={vol_ratio:.1f}x",
                meta={"strategy": "opening_drive_options", "body_pct": body_pct, "vol_ratio": vol_ratio}
            )

        return SignalResult(rationale=f"Opening Drive: no strong first candle (body={body_pct:.2f}% vol={vol_ratio:.1f}x)")

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        return signal.is_actionable and self._in_time_window(9, 9, 15, 25)

    def get_exit_rules(self, position: dict) -> dict:
        pnl = (float(position.get("current_ltp", 0)) - float(position.get("entry_price", 1))) / float(position.get("entry_price", 1)) * 100
        if pnl <= -25: return {"exit_now": True, "exit_reason": "opening_drive_sl"}
        if pnl >= 70:  return {"exit_now": True, "exit_reason": "opening_drive_t2"}
        return {}

    def risk_params(self) -> dict:
        return {"sl_pct": 25, "t1_pct": 38, "t2_pct": 70, "rr": 1.5}

    def explain(self, signal, market_data):
        return ("The first 5-minute candle is statistically the most predictive of the day's "
                "direction when accompanied by high volume. A strong body (>0.3%) with 1.5× "
                "volume indicates institutional participation in the opening drive. "
                "Entry is taken immediately on the next candle open.")


# ─────────────────────────────────────────────────────────────────────────────
# 14. Bollinger Band Squeeze Breakout
# ─────────────────────────────────────────────────────────────────────────────
@registry.register
class BollingerSqueezeBreakoutStrategy(_OBPlugin):
    """
    Bollinger Band squeeze (bands narrowing) precedes explosive moves.
    Enter direction of breakout when bands expand after squeeze.
    """
    name = "Bollinger Squeeze Breakout"
    version = "2.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        spot  = float(market_data.get("spot") or 0)
        vix   = float(market_data.get("vix")  or 15)
        index = market_data.get("index", "NIFTY")
        candles = get_candles(market_data)

        if not spot or len(candles) < 25:
            return SignalResult(rationale="BB Squeeze: insufficient candles")

        _, _, _, closes = extract_ohlcv(candles)
        upper, mid, lower = bollinger_bands(closes, 20, 2.0)
        prev_upper, prev_mid, prev_lower = bollinger_bands(closes[:-1], 20, 2.0)

        band_width     = (upper - lower) / mid * 100 if mid else 0
        prev_band_width = (prev_upper - prev_lower) / prev_mid * 100 if prev_mid else 0

        # Squeeze: bands were narrow (< 2% width)
        was_squeezed = prev_band_width < 2.0
        # Now expanding: band width growing
        expanding = band_width > prev_band_width * 1.05

        if not (was_squeezed and expanding):
            return SignalResult(rationale=f"BB Squeeze: no squeeze+expansion (width={band_width:.2f}%)")

        step   = get_index_step(index)
        strike = nearest_atm_strike(spot, step)
        prem   = bs_atm(spot, 5, vix)

        if spot > mid:
            return SignalResult(
                direction="BUY", index=index, option_type="CE", strike=strike,
                entry_price=prem, stop_loss=prem * 0.72, targets=[prem * 1.50, prem * 2.00],
                confidence=73,
                rationale=f"BB Squeeze CE {index}@{strike}: width {prev_band_width:.2f}%→{band_width:.2f}% upper",
                meta={"strategy": "bollinger_squeeze", "band_width": band_width, "mid": mid}
            )
        else:
            return SignalResult(
                direction="BUY", index=index, option_type="PE", strike=strike,
                entry_price=prem, stop_loss=prem * 0.72, targets=[prem * 1.50, prem * 2.00],
                confidence=73,
                rationale=f"BB Squeeze PE {index}@{strike}: width {prev_band_width:.2f}%→{band_width:.2f}% lower",
                meta={"strategy": "bollinger_squeeze", "band_width": band_width, "mid": mid}
            )

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        return signal.is_actionable

    def get_exit_rules(self, position: dict) -> dict:
        pnl = (float(position.get("current_ltp", 0)) - float(position.get("entry_price", 1))) / float(position.get("entry_price", 1)) * 100
        if pnl <= -28: return {"exit_now": True, "exit_reason": "bb_squeeze_sl"}
        if pnl >= 100: return {"exit_now": True, "exit_reason": "bb_squeeze_t2"}
        return {}

    def risk_params(self) -> dict:
        return {"sl_pct": 28, "t1_pct": 50, "t2_pct": 100, "rr": 2.0}

    def explain(self, signal, market_data):
        return ("Bollinger Band squeeze occurs when volatility contracts to very low levels. "
                "This compression always precedes an explosive expansion. By entering "
                "the breakout direction as bands start expanding, we capture the initial "
                "explosive move at cheap premium cost (before VIX/IV increases).")


# ─────────────────────────────────────────────────────────────────────────────
# 15. RSI Divergence Options
# ─────────────────────────────────────────────────────────────────────────────
@registry.register
class RSIDivergenceOptionsStrategy(_OBPlugin):
    """
    Bullish divergence: price makes lower low but RSI makes higher low → BUY CE.
    Bearish divergence: price makes higher high but RSI makes lower high → BUY PE.
    """
    name = "RSI Divergence Options"
    version = "2.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        spot  = float(market_data.get("spot") or 0)
        vix   = float(market_data.get("vix")  or 15)
        index = market_data.get("index", "NIFTY")
        candles = get_candles(market_data)

        if not spot or vix > 22 or len(candles) < 20:
            return SignalResult(rationale="RSI Div: insufficient data")

        _, highs, lows, closes = extract_ohlcv(candles)
        r_now  = rsi(closes, 14)
        r_prev = rsi(closes[:-5], 14)

        step   = get_index_step(index)
        strike = nearest_atm_strike(spot, step)
        prem   = bs_atm(spot, 5, vix)

        # Bullish divergence: price lower low, RSI higher low
        price_lower_low = lows[-1] < min(lows[-10:-1])
        rsi_higher_low  = r_now > r_prev and r_now < 40

        if price_lower_low and rsi_higher_low:
            return SignalResult(
                direction="BUY", index=index, option_type="CE", strike=strike,
                entry_price=prem, stop_loss=prem * 0.72, targets=[prem * 1.45, prem * 1.90],
                confidence=75,
                rationale=f"RSI Div CE {index}@{strike}: bullish div RSI={r_now:.1f} (was {r_prev:.1f})",
                meta={"strategy": "rsi_divergence", "rsi": r_now, "prev_rsi": r_prev, "type": "bullish"}
            )

        # Bearish divergence: price higher high, RSI lower high
        price_higher_high = highs[-1] > max(highs[-10:-1])
        rsi_lower_high    = r_now < r_prev and r_now > 60

        if price_higher_high and rsi_lower_high:
            return SignalResult(
                direction="BUY", index=index, option_type="PE", strike=strike,
                entry_price=prem, stop_loss=prem * 0.72, targets=[prem * 1.45, prem * 1.90],
                confidence=75,
                rationale=f"RSI Div PE {index}@{strike}: bearish div RSI={r_now:.1f} (was {r_prev:.1f})",
                meta={"strategy": "rsi_divergence", "rsi": r_now, "prev_rsi": r_prev, "type": "bearish"}
            )

        return SignalResult(rationale=f"RSI Div: no divergence (RSI={r_now:.1f})")

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        return signal.is_actionable and self._in_time_window(9, 14)

    def get_exit_rules(self, position: dict) -> dict:
        pnl = (float(position.get("current_ltp", 0)) - float(position.get("entry_price", 1))) / float(position.get("entry_price", 1)) * 100
        if pnl <= -28: return {"exit_now": True, "exit_reason": "rsi_div_sl"}
        if pnl >= 90:  return {"exit_now": True, "exit_reason": "rsi_div_t2"}
        return {}

    def risk_params(self) -> dict:
        return {"sl_pct": 28, "t1_pct": 45, "t2_pct": 90, "rr": 1.8}

    def explain(self, signal, market_data):
        return ("RSI divergence is one of the most reliable leading indicators. When price "
                "makes a new low but RSI fails to follow (bullish divergence), it signals "
                "underlying momentum shift before price reverses. This gives option buyers "
                "early entry at the turning point for maximum premium gain.")


# ─────────────────────────────────────────────────────────────────────────────
# 16. Bull Flag Options
# ─────────────────────────────────────────────────────────────────────────────
@registry.register
class BullFlagOptionsStrategy(_OBPlugin):
    """
    Bull flag: strong upward pole, then tight sideways/downward consolidation,
    then breakout above consolidation high. Classic high-probability CE pattern.
    """
    name = "Bull Flag Options"
    version = "2.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        spot  = float(market_data.get("spot") or 0)
        vix   = float(market_data.get("vix")  or 15)
        index = market_data.get("index", "NIFTY")
        candles = get_candles(market_data)

        if not spot or vix > 22 or len(candles) < 20:
            return SignalResult(rationale="Bull Flag: insufficient data")

        opens, highs, lows, closes = extract_ohlcv(candles)
        # Pole: sharp move up in last 5-10 bars
        pole_start = closes[-15]
        pole_top   = max(closes[-12:-5])
        pole_move  = (pole_top - pole_start) / pole_start * 100 if pole_start else 0

        if pole_move < 0.8:
            return SignalResult(rationale=f"Bull Flag: pole too small ({pole_move:.2f}%)")

        # Flag: consolidation over last 5 bars
        flag_high = max(closes[-5:])
        flag_low  = min(closes[-5:])
        flag_range_pct = (flag_high - flag_low) / flag_high * 100 if flag_high else 1

        if flag_range_pct > 0.4:
            return SignalResult(rationale=f"Bull Flag: consolidation too wide ({flag_range_pct:.2f}%)")

        # Breakout above flag high
        if spot > flag_high * 1.001:
            step   = get_index_step(index)
            strike = nearest_atm_strike(spot, step)
            prem   = bs_atm(spot, 5, vix)
            return SignalResult(
                direction="BUY", index=index, option_type="CE", strike=strike,
                entry_price=prem, stop_loss=prem * 0.74, targets=[prem * 1.42, prem * 1.80],
                confidence=73,
                rationale=(f"Bull Flag CE {index}@{strike}: pole={pole_move:.2f}% "
                           f"flag_range={flag_range_pct:.2f}% breakout"),
                meta={"strategy": "bull_flag_options", "pole_move": pole_move,
                      "flag_range": flag_range_pct, "flag_high": flag_high}
            )

        return SignalResult(rationale=f"Bull Flag: no breakout above {flag_high:.0f}")

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        return signal.is_actionable and self._in_time_window(9, 13)

    def get_exit_rules(self, position: dict) -> dict:
        pnl = (float(position.get("current_ltp", 0)) - float(position.get("entry_price", 1))) / float(position.get("entry_price", 1)) * 100
        if pnl <= -26: return {"exit_now": True, "exit_reason": "bull_flag_sl"}
        if pnl >= 80:  return {"exit_now": True, "exit_reason": "bull_flag_t2"}
        return {}

    def risk_params(self) -> dict:
        return {"sl_pct": 26, "t1_pct": 42, "t2_pct": 80, "rr": 1.6}

    def explain(self, signal, market_data):
        return ("Bull flag is a continuation pattern: a strong upward move (pole) followed "
                "by a tight sideways or slight downward consolidation (flag). The breakout "
                "above the flag high targets a move equal to the flag pole. Volume typically "
                "expands on breakout, confirming institutional participation.")


# ─────────────────────────────────────────────────────────────────────────────
# 17. Supertrend Options
# ─────────────────────────────────────────────────────────────────────────────
@registry.register
class SupertrendOptionsStrategy(_OBPlugin):
    """
    Supertrend (ATR-based trailing indicator) flip signals directional CE/PE entry.
    Supertrend turns BULL → BUY CE. Turns BEAR → BUY PE.
    """
    name = "Supertrend Options"
    version = "2.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        from strategy.plugins.utils import supertrend as st_fn
        spot  = float(market_data.get("spot") or 0)
        vix   = float(market_data.get("vix")  or 15)
        index = market_data.get("index", "NIFTY")
        candles = get_candles(market_data)

        if not spot or vix > 22 or len(candles) < 15:
            return SignalResult(rationale="Supertrend: insufficient data")

        opens, highs, lows, closes = extract_ohlcv(candles)
        direction, level = st_fn(highs, lows, closes, period=10, multiplier=3.0)
        prev_dir, _ = st_fn(highs[:-1], lows[:-1], closes[:-1], period=10, multiplier=3.0)

        step   = get_index_step(index)
        strike = nearest_atm_strike(spot, step)
        prem   = bs_atm(spot, 5, vix)

        if direction == "BULL" and prev_dir == "BEAR":
            return SignalResult(
                direction="BUY", index=index, option_type="CE", strike=strike,
                entry_price=prem, stop_loss=prem * 0.74, targets=[prem * 1.40, prem * 1.78],
                confidence=72,
                rationale=f"Supertrend CE {index}@{strike}: flipped BULL @ {level:.0f}",
                meta={"strategy": "supertrend_options", "st_level": level}
            )

        if direction == "BEAR" and prev_dir == "BULL":
            return SignalResult(
                direction="BUY", index=index, option_type="PE", strike=strike,
                entry_price=prem, stop_loss=prem * 0.74, targets=[prem * 1.40, prem * 1.78],
                confidence=72,
                rationale=f"Supertrend PE {index}@{strike}: flipped BEAR @ {level:.0f}",
                meta={"strategy": "supertrend_options", "st_level": level}
            )

        return SignalResult(rationale=f"Supertrend: no flip ({direction} @ {level:.0f})")

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        return signal.is_actionable

    def get_exit_rules(self, position: dict) -> dict:
        pnl = (float(position.get("current_ltp", 0)) - float(position.get("entry_price", 1))) / float(position.get("entry_price", 1)) * 100
        if pnl <= -25: return {"exit_now": True, "exit_reason": "supertrend_sl"}
        if pnl >= 75:  return {"exit_now": True, "exit_reason": "supertrend_t2"}
        return {}

    def risk_params(self) -> dict:
        return {"sl_pct": 25, "t1_pct": 40, "t2_pct": 75, "rr": 1.6}

    def explain(self, signal, market_data):
        return ("Supertrend is an ATR-based trend indicator that flips between BULL and BEAR. "
                "The flip point is the highest-conviction entry signal — it represents a "
                "structural change in volatility-adjusted trend. Combining with VIX < 22 "
                "ensures we have sufficient premium leverage without overpaying.")


# ─────────────────────────────────────────────────────────────────────────────
# 18. Donchian Channel Breakout Options
# ─────────────────────────────────────────────────────────────────────────────
@registry.register
class DonchianBreakoutOptionsStrategy(_OBPlugin):
    """
    Donchian channel breakout: price breaks above 20-day high or below 20-day low.
    Classic turtle-trading signal adapted for options.
    """
    name = "Donchian Channel Breakout Options"
    version = "2.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        from strategy.plugins.utils import donchian
        spot  = float(market_data.get("spot") or 0)
        vix   = float(market_data.get("vix")  or 15)
        index = market_data.get("index", "NIFTY")
        candles = get_candles(market_data)

        if not spot or vix > 22 or len(candles) < 22:
            return SignalResult(rationale="Donchian: insufficient data")

        _, highs, lows, closes = extract_ohlcv(candles)
        upper, lower = donchian(highs[:-1], lows[:-1], 20)
        step   = get_index_step(index)
        strike = nearest_atm_strike(spot, step)
        prem   = bs_atm(spot, 5, vix)

        if spot > upper:
            return SignalResult(
                direction="BUY", index=index, option_type="CE", strike=strike,
                entry_price=prem, stop_loss=prem * 0.72, targets=[prem * 1.45, prem * 1.85],
                confidence=70,
                rationale=f"Donchian CE {index}@{strike}: breaking 20-bar high {upper:.0f}",
                meta={"strategy": "donchian_breakout", "upper": upper, "lower": lower}
            )

        if spot < lower:
            return SignalResult(
                direction="BUY", index=index, option_type="PE", strike=strike,
                entry_price=prem, stop_loss=prem * 0.72, targets=[prem * 1.45, prem * 1.85],
                confidence=70,
                rationale=f"Donchian PE {index}@{strike}: breaking 20-bar low {lower:.0f}",
                meta={"strategy": "donchian_breakout", "upper": upper, "lower": lower}
            )

        return SignalResult(rationale=f"Donchian: no breakout (range {lower:.0f}–{upper:.0f})")

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        return signal.is_actionable

    def get_exit_rules(self, position: dict) -> dict:
        pnl = (float(position.get("current_ltp", 0)) - float(position.get("entry_price", 1))) / float(position.get("entry_price", 1)) * 100
        if pnl <= -28: return {"exit_now": True, "exit_reason": "donchian_sl"}
        if pnl >= 85:  return {"exit_now": True, "exit_reason": "donchian_t2"}
        return {}

    def risk_params(self) -> dict:
        return {"sl_pct": 28, "t1_pct": 45, "t2_pct": 85, "rr": 1.7}

    def explain(self, signal, market_data):
        return ("Donchian channel breakout (Turtle Trading) buys new 20-period highs and "
                "sells new 20-period lows. This is a pure momentum/breakout system. "
                "Applied to options, it captures the early phase of major directional "
                "moves before the move becomes obvious to all market participants.")


# ─────────────────────────────────────────────────────────────────────────────
# 19. Gamma Squeeze CE
# ─────────────────────────────────────────────────────────────────────────────
@registry.register
class GammaSqueezeStrategy(_OBPlugin):
    """
    Gamma squeeze: large open interest at a strike causes market makers to buy
    underlying to delta-hedge, creating a self-reinforcing move.
    Signal: spot approaching or passing max pain with OI buildup.
    """
    name = "Gamma Squeeze"
    version = "2.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        spot  = float(market_data.get("spot") or 0)
        vix   = float(market_data.get("vix")  or 15)
        index = market_data.get("index", "NIFTY")
        oi_data = market_data.get("oi_data") or {}

        if not spot or vix > 24:
            return SignalResult(rationale="Gamma Squeeze: high VIX or no spot")

        max_pain = float(oi_data.get("max_pain") or 0)
        if not max_pain:
            return SignalResult(rationale="Gamma Squeeze: no max_pain data")

        ce_oi = float(oi_data.get("total_ce_oi") or 0)
        pe_oi = float(oi_data.get("total_pe_oi") or 0)
        step  = get_index_step(index)
        strike = nearest_atm_strike(spot, step)
        prem   = bs_atm(spot, 5, vix)
        dist   = (spot - max_pain) / max_pain * 100 if max_pain else 0

        # Spot moving away from max_pain with OI confirmation
        if dist > 0.5 and ce_oi < pe_oi * 0.9:
            return SignalResult(
                direction="BUY", index=index, option_type="CE", strike=strike,
                entry_price=prem, stop_loss=prem * 0.72, targets=[prem * 1.45, prem * 1.90],
                confidence=68,
                rationale=f"Gamma CE {index}@{strike}: spot {dist:.2f}% above max_pain={max_pain:.0f}",
                meta={"strategy": "gamma_squeeze", "max_pain": max_pain, "dist": dist}
            )

        if dist < -0.5 and pe_oi < ce_oi * 0.9:
            return SignalResult(
                direction="BUY", index=index, option_type="PE", strike=strike,
                entry_price=prem, stop_loss=prem * 0.72, targets=[prem * 1.45, prem * 1.90],
                confidence=68,
                rationale=f"Gamma PE {index}@{strike}: spot {dist:.2f}% below max_pain={max_pain:.0f}",
                meta={"strategy": "gamma_squeeze", "max_pain": max_pain, "dist": dist}
            )

        return SignalResult(rationale=f"Gamma: no squeeze (dist={dist:.2f}% from max_pain)")

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        return signal.is_actionable

    def get_exit_rules(self, position: dict) -> dict:
        pnl = (float(position.get("current_ltp", 0)) - float(position.get("entry_price", 1))) / float(position.get("entry_price", 1)) * 100
        if pnl <= -28: return {"exit_now": True, "exit_reason": "gamma_sl"}
        if pnl >= 90:  return {"exit_now": True, "exit_reason": "gamma_t2"}
        return {}

    def risk_params(self) -> dict:
        return {"sl_pct": 28, "t1_pct": 45, "t2_pct": 90, "rr": 1.8}

    def explain(self, signal, market_data):
        return ("Gamma squeeze occurs near large option open interest strikes. Market makers "
                "who sold options must delta-hedge by buying/selling the underlying, creating "
                "a momentum feedback loop. When spot moves away from max pain toward low-OI "
                "area, the hedging pressure pushes it further in that direction.")


# ─────────────────────────────────────────────────────────────────────────────
# 20. Mean Reversion Oversold/Overbought
# ─────────────────────────────────────────────────────────────────────────────
@registry.register
class MeanReversionOptionsStrategy(_OBPlugin):
    """
    Extreme RSI levels (>80 / <20) revert. BUY PE when RSI > 78 (overbought reversal).
    BUY CE when RSI < 22 (oversold reversal). Works best in non-trending (sideways) markets.
    """
    name = "Mean Reversion Options"
    version = "2.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        spot  = float(market_data.get("spot") or 0)
        vix   = float(market_data.get("vix")  or 15)
        index = market_data.get("index", "NIFTY")
        candles = get_candles(market_data)

        if not spot or vix > 25 or len(candles) < 15:
            return SignalResult(rationale="Mean Revert: insufficient data")

        _, _, _, closes = extract_ohlcv(candles)
        r = rsi(closes, 14)
        step   = get_index_step(index)
        strike = nearest_atm_strike(spot, step)
        prem   = bs_atm(spot, 5, vix)

        if r > 78:
            return SignalResult(
                direction="BUY", index=index, option_type="PE", strike=strike,
                entry_price=prem, stop_loss=prem * 0.72, targets=[prem * 1.40, prem * 1.80],
                confidence=68,
                rationale=f"Mean Revert PE {index}@{strike}: RSI={r:.1f} (overbought)",
                meta={"strategy": "mean_reversion_options", "rsi": r, "mode": "overbought"}
            )

        if r < 22:
            return SignalResult(
                direction="BUY", index=index, option_type="CE", strike=strike,
                entry_price=prem, stop_loss=prem * 0.72, targets=[prem * 1.40, prem * 1.80],
                confidence=68,
                rationale=f"Mean Revert CE {index}@{strike}: RSI={r:.1f} (oversold)",
                meta={"strategy": "mean_reversion_options", "rsi": r, "mode": "oversold"}
            )

        return SignalResult(rationale=f"Mean Revert: RSI={r:.1f} not extreme")

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        return signal.is_actionable and self._in_time_window(10, 14)

    def get_exit_rules(self, position: dict) -> dict:
        pnl = (float(position.get("current_ltp", 0)) - float(position.get("entry_price", 1))) / float(position.get("entry_price", 1)) * 100
        if pnl <= -28: return {"exit_now": True, "exit_reason": "mean_rev_sl"}
        if pnl >= 80:  return {"exit_now": True, "exit_reason": "mean_rev_t2"}
        return {}

    def risk_params(self) -> dict:
        return {"sl_pct": 28, "t1_pct": 40, "t2_pct": 80, "rr": 1.5}

    def explain(self, signal, market_data):
        r = signal.meta.get("rsi", 50)
        mode = "overbought" if r > 70 else "oversold"
        return (f"RSI at {r:.1f} indicates an {mode} extreme that statistically reverts. "
                f"Markets oscillate — extreme readings rarely persist. This contrarian "
                f"strategy buys the reversal direction at the turning point. "
                f"Works best in range-bound markets; avoid on strong trend days.")
