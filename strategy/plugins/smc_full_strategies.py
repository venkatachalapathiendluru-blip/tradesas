"""
strategy/plugins/smc_full_strategies.py — Smart Money Concepts (SMC) Strategy Plugins (Category F).

8 SMC-based strategies for institutional order flow analysis.
SMC focuses on where institutions buy/sell by identifying:
  - Order Blocks (OB): last bearish/bullish candle before a BOS
  - Fair Value Gaps (FVG): 3-candle imbalance zones
  - Break of Structure (BOS): new high/low confirmation of trend
  - Change of Character (CHoCH): first counter-trend break → reversal
  - Liquidity levels: equal highs/lows where stops cluster
  - Premium/Discount zones: above or below equilibrium (50% of range)
"""
from __future__ import annotations

from strategy.base import StrategyPlugin, SignalResult, Condition, registry
from strategy.plugins.utils import (
    ema, rsi, atr, bs_atm, nearest_atm_strike, get_candles,
    extract_ohlcv, get_index_step
)

class _SMCPlugin(StrategyPlugin):
    """Base for Smart Money Concepts option strategy plugins."""
    category = "smart_money"
    SL_PCT   = 25.0
    T1_PCT   = 35.0
    T2_PCT   = 65.0


def _find_bos(highs, lows, closes, lookback=10):
    """Returns ('BULL', level) | ('BEAR', level) | (None, None)."""
    if len(closes) < lookback + 2:
        return None, None
    prev_high = max(highs[-lookback-1:-1])
    prev_low  = min(lows[-lookback-1:-1])
    if closes[-1] > prev_high:
        return "BULL", prev_high
    if closes[-1] < prev_low:
        return "BEAR", prev_low
    return None, None


def _find_order_block(opens, highs, lows, closes, direction, lookback=5):
    """Find the last candle before a BOS in the opposite direction."""
    if direction == "BULL":
        for i in range(-lookback, -1):
            if opens[i] > closes[i]:   # bearish candle
                return lows[i], highs[i]
    else:
        for i in range(-lookback, -1):
            if opens[i] < closes[i]:   # bullish candle
                return lows[i], highs[i]
    return 0, 0


def _find_fvg(opens, highs, lows, closes):
    """Return list of Fair Value Gaps: (low, high, direction)."""
    gaps = []
    for i in range(1, len(closes)-1):
        # Bullish FVG: candle[i-1].high < candle[i+1].low
        if highs[i-1] < lows[i+1]:
            gaps.append((highs[i-1], lows[i+1], "BULL"))
        # Bearish FVG: candle[i-1].low > candle[i+1].high
        elif lows[i-1] > highs[i+1]:
            gaps.append((highs[i+1], lows[i-1], "BEAR"))
    return gaps


# ─────────────────────────────────────────────────────────────────────────────
# 1. BOS Options — Break of Structure
# ─────────────────────────────────────────────────────────────────────────────
@registry.register
class BOSOptionsStrategy(_SMCPlugin):
    """
    BOS (Break of Structure): new high confirms bullish trend → BUY CE on first pullback.
    BOS to new low → BUY PE on first pullback. Pullback must hold above/below BOS level.
    """
    name = "BOS Options (SMC)"
    version = "2.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        spot  = float(market_data.get("spot") or 0)
        vix   = float(market_data.get("vix")  or 15)
        index = market_data.get("index", "NIFTY")
        candles = get_candles(market_data)

        if not spot or vix > 22 or len(candles) < 15:
            return SignalResult(rationale="BOS Options: insufficient data")

        opens, highs, lows, closes = extract_ohlcv(candles)
        bos_dir, bos_level = _find_bos(highs, lows, closes, 10)

        if not bos_dir:
            return SignalResult(rationale="BOS Options: no BOS detected")

        step   = get_index_step(index)
        strike = nearest_atm_strike(spot, step)
        prem   = bs_atm(spot, 5, vix)

        # Pullback to BOS level
        at_bos = abs(spot - bos_level) / bos_level < 0.005 if bos_level else False

        if bos_dir == "BULL" and at_bos and spot > bos_level:
            return SignalResult(
                direction="BUY", index=index, option_type="CE", strike=strike,
                entry_price=prem, stop_loss=prem * 0.72, targets=[prem * 1.45, prem * 1.90],
                confidence=73,
                rationale=f"BOS CE {index}@{strike}: pullback to BOS={bos_level:.0f}",
                meta={"strategy": "bos_options_smc", "bos_level": bos_level, "direction": "BULL"}
            )

        if bos_dir == "BEAR" and at_bos and spot < bos_level:
            return SignalResult(
                direction="BUY", index=index, option_type="PE", strike=strike,
                entry_price=prem, stop_loss=prem * 0.72, targets=[prem * 1.45, prem * 1.90],
                confidence=73,
                rationale=f"BOS PE {index}@{strike}: pullback to BOS={bos_level:.0f}",
                meta={"strategy": "bos_options_smc", "bos_level": bos_level, "direction": "BEAR"}
            )

        return SignalResult(rationale=f"BOS Options: BOS detected but not at pullback level (spot={spot:.0f} BOS={bos_level:.0f})")

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        return signal.is_actionable and self._in_time_window(9, 14)

    def get_exit_rules(self, position: dict) -> dict:
        pnl = (float(position.get("current_ltp", 0)) - float(position.get("entry_price", 1))) / float(position.get("entry_price", 1)) * 100
        if pnl <= -28: return {"exit_now": True, "exit_reason": "bos_sl"}
        if pnl >= 90:  return {"exit_now": True, "exit_reason": "bos_t2"}
        return {}

    def risk_params(self) -> dict:
        return {"sl_pct": 28, "t1_pct": 45, "t2_pct": 90, "rr": 1.8}

    def explain(self, signal, market_data):
        return ("Break of Structure (BOS) confirms the trend direction by breaking prior swing highs/lows. "
                "Smart money enters on the FIRST pullback to the BOS level (which now acts as support/resistance). "
                "This pullback provides a lower risk entry than chasing the breakout, "
                "with the BOS level as a natural stop loss reference.")


# ─────────────────────────────────────────────────────────────────────────────
# 2. CHoCH Reversal Options
# ─────────────────────────────────────────────────────────────────────────────
@registry.register
class CHoCHReversalOptionsStrategy(_SMCPlugin):
    """
    CHoCH (Change of Character): first break against the trend that signals reversal.
    In a downtrend (LH,LL), the first break above a prior Lower High = CHoCH → BUY CE.
    In an uptrend (HH,HL), the first break below a prior Higher Low = CHoCH → BUY PE.
    """
    name = "CHoCH Reversal Options (SMC)"
    version = "2.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        spot  = float(market_data.get("spot") or 0)
        vix   = float(market_data.get("vix")  or 15)
        index = market_data.get("index", "NIFTY")
        candles = get_candles(market_data)

        if not spot or vix > 24 or len(candles) < 20:
            return SignalResult(rationale="CHoCH: insufficient data")

        opens, highs, lows, closes = extract_ohlcv(candles)
        # Look for downtrend (prior swings making LH, LL)
        prior_highs = [max(highs[i:i+3]) for i in range(0, len(highs)-5, 3)]
        prior_lows  = [min(lows[i:i+3])  for i in range(0, len(lows)-5, 3)]

        downtrend = (len(prior_highs) >= 3 and
                     prior_highs[-1] < prior_highs[-2] < prior_highs[-3])
        uptrend   = (len(prior_lows) >= 3 and
                     prior_lows[-1] > prior_lows[-2] > prior_lows[-3])

        step   = get_index_step(index)
        strike = nearest_atm_strike(spot, step)
        prem   = bs_atm(spot, 5, vix)

        # CHoCH in downtrend: spot breaks above prior Lower High
        if downtrend and len(prior_highs) >= 2:
            last_lh = prior_highs[-1]
            if spot > last_lh:
                return SignalResult(
                    direction="BUY", index=index, option_type="CE", strike=strike,
                    entry_price=prem, stop_loss=prem * 0.70, targets=[prem * 1.50, prem * 2.00],
                    confidence=75,
                    rationale=f"CHoCH CE {index}@{strike}: broke downtrend LH={last_lh:.0f}",
                    meta={"strategy": "choch_reversal_smc", "lh_break": last_lh}
                )

        # CHoCH in uptrend: spot breaks below prior Higher Low
        if uptrend and len(prior_lows) >= 2:
            last_hl = prior_lows[-1]
            if spot < last_hl:
                return SignalResult(
                    direction="BUY", index=index, option_type="PE", strike=strike,
                    entry_price=prem, stop_loss=prem * 0.70, targets=[prem * 1.50, prem * 2.00],
                    confidence=75,
                    rationale=f"CHoCH PE {index}@{strike}: broke uptrend HL={last_hl:.0f}",
                    meta={"strategy": "choch_reversal_smc", "hl_break": last_hl}
                )

        return SignalResult(rationale=f"CHoCH: no character change (downtrend={downtrend} uptrend={uptrend})")

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        return signal.is_actionable

    def get_exit_rules(self, position: dict) -> dict:
        pnl = (float(position.get("current_ltp", 0)) - float(position.get("entry_price", 1))) / float(position.get("entry_price", 1)) * 100
        if pnl <= -30: return {"exit_now": True, "exit_reason": "choch_sl"}
        if pnl >= 100: return {"exit_now": True, "exit_reason": "choch_t2"}
        return {}

    def risk_params(self) -> dict:
        return {"sl_pct": 30, "t1_pct": 50, "t2_pct": 100, "rr": 2.0}

    def explain(self, signal, market_data):
        return ("Change of Character (CHoCH) is the single most important SMC signal — "
                "it marks the exact transition from one trend to another. In a downtrend, "
                "breaking a prior Lower High for the first time indicates sellers are exhausted. "
                "This gives the earliest possible reversal entry with maximum upside potential.")


# ─────────────────────────────────────────────────────────────────────────────
# 3. Order Block Bounce Options
# ─────────────────────────────────────────────────────────────────────────────
@registry.register
class OrderBlockBounceOptionsStrategy(_SMCPlugin):
    """
    Order Blocks are supply/demand zones where institutions placed large orders.
    Price returns to test these zones. BUY CE at demand OB (bull OB). BUY PE at supply OB.
    """
    name = "Order Block Bounce Options (SMC)"
    version = "2.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        spot  = float(market_data.get("spot") or 0)
        vix   = float(market_data.get("vix")  or 15)
        index = market_data.get("index", "NIFTY")
        candles = get_candles(market_data)

        if not spot or vix > 22 or len(candles) < 15:
            return SignalResult(rationale="OB Bounce: insufficient data")

        opens, highs, lows, closes = extract_ohlcv(candles)
        _atr = atr(highs, lows, closes, 14)
        bos_dir, _ = _find_bos(highs, lows, closes, 10)
        ob_low, ob_high = _find_order_block(opens, highs, lows, closes, bos_dir or "BULL")

        if not ob_low:
            return SignalResult(rationale="OB Bounce: no order block found")

        step   = get_index_step(index)
        strike = nearest_atm_strike(spot, step)
        prem   = bs_atm(spot, 5, vix)
        in_ob  = ob_low <= spot <= ob_high

        if bos_dir == "BULL" and in_ob:
            return SignalResult(
                direction="BUY", index=index, option_type="CE", strike=strike,
                entry_price=prem, stop_loss=prem * 0.72, targets=[prem * 1.45, prem * 1.90],
                confidence=72,
                rationale=f"OB Bounce CE {index}@{strike}: in demand OB {ob_low:.0f}-{ob_high:.0f}",
                meta={"strategy": "order_block_bounce_smc", "ob_low": ob_low, "ob_high": ob_high}
            )

        if bos_dir == "BEAR" and in_ob:
            return SignalResult(
                direction="BUY", index=index, option_type="PE", strike=strike,
                entry_price=prem, stop_loss=prem * 0.72, targets=[prem * 1.45, prem * 1.90],
                confidence=72,
                rationale=f"OB Bounce PE {index}@{strike}: in supply OB {ob_low:.0f}-{ob_high:.0f}",
                meta={"strategy": "order_block_bounce_smc", "ob_low": ob_low, "ob_high": ob_high}
            )

        return SignalResult(rationale=f"OB Bounce: spot {spot:.0f} not in OB ({ob_low:.0f}-{ob_high:.0f})")

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        return signal.is_actionable and self._in_time_window(9, 14)

    def get_exit_rules(self, position: dict) -> dict:
        pnl = (float(position.get("current_ltp", 0)) - float(position.get("entry_price", 1))) / float(position.get("entry_price", 1)) * 100
        if pnl <= -28: return {"exit_now": True, "exit_reason": "ob_bounce_sl"}
        if pnl >= 90:  return {"exit_now": True, "exit_reason": "ob_bounce_t2"}
        return {}

    def risk_params(self) -> dict:
        return {"sl_pct": 28, "t1_pct": 45, "t2_pct": 90, "rr": 1.8}

    def explain(self, signal, market_data):
        return ("Order Blocks are the candles immediately before a strong impulsive move — "
                "they represent where institutional orders were placed. When price returns to "
                "test these levels, institutions defend their original position. This creates "
                "high-probability reaction zones for option buyers.")


# ─────────────────────────────────────────────────────────────────────────────
# 4. Fair Value Gap Fill Options
# ─────────────────────────────────────────────────────────────────────────────
@registry.register
class FairValueGapOptionsStrategy(_SMCPlugin):
    """
    FVG (imbalance zone) tends to get filled by price returning to it.
    Price enters the FVG → expect reaction or fill through it.
    BUY CE when bullish FVG fills (price returns from above); BUY PE when bearish FVG fills.
    """
    name = "Fair Value Gap Options (SMC)"
    version = "2.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        spot  = float(market_data.get("spot") or 0)
        vix   = float(market_data.get("vix")  or 15)
        index = market_data.get("index", "NIFTY")
        candles = get_candles(market_data)

        if not spot or vix > 22 or len(candles) < 10:
            return SignalResult(rationale="FVG: insufficient data")

        opens, highs, lows, closes = extract_ohlcv(candles)
        gaps = _find_fvg(opens, highs, lows, closes)
        step  = get_index_step(index)
        strike = nearest_atm_strike(spot, step)
        prem   = bs_atm(spot, 5, vix)

        for gap_low, gap_high, gap_dir in reversed(gaps):
            in_gap = gap_low <= spot <= gap_high
            if in_gap:
                if gap_dir == "BULL":
                    return SignalResult(
                        direction="BUY", index=index, option_type="CE", strike=strike,
                        entry_price=prem, stop_loss=prem * 0.73, targets=[prem * 1.42, prem * 1.85],
                        confidence=68,
                        rationale=f"FVG CE {index}@{strike}: in bull FVG {gap_low:.0f}-{gap_high:.0f}",
                        meta={"strategy": "fvg_options_smc", "gap_low": gap_low, "gap_high": gap_high}
                    )
                else:
                    return SignalResult(
                        direction="BUY", index=index, option_type="PE", strike=strike,
                        entry_price=prem, stop_loss=prem * 0.73, targets=[prem * 1.42, prem * 1.85],
                        confidence=68,
                        rationale=f"FVG PE {index}@{strike}: in bear FVG {gap_low:.0f}-{gap_high:.0f}",
                        meta={"strategy": "fvg_options_smc", "gap_low": gap_low, "gap_high": gap_high}
                    )

        return SignalResult(rationale=f"FVG: spot {spot:.0f} not in any FVG ({len(gaps)} found)")

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        return signal.is_actionable

    def get_exit_rules(self, position: dict) -> dict:
        pnl = (float(position.get("current_ltp", 0)) - float(position.get("entry_price", 1))) / float(position.get("entry_price", 1)) * 100
        if pnl <= -27: return {"exit_now": True, "exit_reason": "fvg_sl"}
        if pnl >= 85:  return {"exit_now": True, "exit_reason": "fvg_t2"}
        return {}

    def risk_params(self) -> dict:
        return {"sl_pct": 27, "t1_pct": 42, "t2_pct": 85, "rr": 1.7}

    def explain(self, signal, market_data):
        return ("Fair Value Gaps (FVGs) are price imbalances where no two-way trading occurred. "
                "Markets seek efficiency — they return to fill these gaps. When price enters "
                "a bullish FVG (retracing downward), institutions buy to defend the imbalance. "
                "This creates a predictable reaction zone for option buyers.")


# ─────────────────────────────────────────────────────────────────────────────
# 5. Premium Discount Zone Options (SMC)
# ─────────────────────────────────────────────────────────────────────────────
@registry.register
class PremiumDiscountZoneOptionsStrategy(_SMCPlugin):
    """
    SMC zones: above 50% of prior swing (premium zone) → sell/PE bias.
    Below 50% of swing (discount zone) → buy/CE bias.
    Best entries: buy in discount, sell in premium.
    """
    name = "Premium Discount Zone Options (SMC)"
    version = "2.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        spot  = float(market_data.get("spot") or 0)
        vix   = float(market_data.get("vix")  or 15)
        index = market_data.get("index", "NIFTY")
        candles = get_candles(market_data)

        if not spot or vix > 22 or len(candles) < 20:
            return SignalResult(rationale="Premium/Discount: insufficient data")

        _, highs, lows, closes = extract_ohlcv(candles)
        swing_high = max(highs[-20:])
        swing_low  = min(lows[-20:])
        equilibrium = (swing_high + swing_low) / 2
        discount_zone = swing_low + (swing_high - swing_low) * 0.30  # bottom 30%
        premium_zone  = swing_high - (swing_high - swing_low) * 0.30  # top 30%

        step   = get_index_step(index)
        strike = nearest_atm_strike(spot, step)
        prem   = bs_atm(spot, 5, vix)
        r = rsi(closes, 14) if len(closes) >= 15 else 50

        if spot <= discount_zone and r < 45:
            return SignalResult(
                direction="BUY", index=index, option_type="CE", strike=strike,
                entry_price=prem, stop_loss=prem * 0.73, targets=[prem * 1.40, prem * 1.80],
                confidence=70,
                rationale=f"SMC Discount CE {index}@{strike}: in discount {swing_low:.0f}–{discount_zone:.0f} RSI={r:.1f}",
                meta={"strategy": "premium_discount_smc", "zone": "discount", "equilibrium": equilibrium}
            )

        if spot >= premium_zone and r > 55:
            return SignalResult(
                direction="BUY", index=index, option_type="PE", strike=strike,
                entry_price=prem, stop_loss=prem * 0.73, targets=[prem * 1.40, prem * 1.80],
                confidence=70,
                rationale=f"SMC Premium PE {index}@{strike}: in premium {premium_zone:.0f}–{swing_high:.0f} RSI={r:.1f}",
                meta={"strategy": "premium_discount_smc", "zone": "premium", "equilibrium": equilibrium}
            )

        return SignalResult(rationale=f"Premium/Discount: spot {spot:.0f} at equilibrium {equilibrium:.0f}")

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        return signal.is_actionable

    def get_exit_rules(self, position: dict) -> dict:
        pnl = (float(position.get("current_ltp", 0)) - float(position.get("entry_price", 1))) / float(position.get("entry_price", 1)) * 100
        if pnl <= -27: return {"exit_now": True, "exit_reason": "pd_sl"}
        if pnl >= 80:  return {"exit_now": True, "exit_reason": "pd_t2"}
        return {}

    def risk_params(self) -> dict:
        return {"sl_pct": 27, "t1_pct": 40, "t2_pct": 80, "rr": 1.6}

    def explain(self, signal, market_data):
        return ("SMC Premium/Discount theory: institutions always buy in discount zones "
                "(bottom 30% of range) and sell in premium zones (top 30% of range). "
                "When price is in a discount zone with weak RSI, it's positioned for "
                "institutional accumulation. Buying CE here aligns with smart money.")


# ─────────────────────────────────────────────────────────────────────────────
# 6. Liquidity Hunt Reversal Options (SMC)
# ─────────────────────────────────────────────────────────────────────────────
@registry.register
class LiquidityHuntReversalSMCOptionsStrategy(_SMCPlugin):
    """
    Institutions hunt for liquidity by running stops above equal highs or below equal lows.
    After the hunt (wick beyond equal H/L), price reverses sharply.
    CE after stop-hunt of equal lows; PE after stop-hunt of equal highs.
    """
    name = "Liquidity Hunt Reversal SMC Options"
    version = "2.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        spot  = float(market_data.get("spot") or 0)
        vix   = float(market_data.get("vix")  or 15)
        index = market_data.get("index", "NIFTY")
        candles = get_candles(market_data)

        if not spot or vix > 24 or len(candles) < 15:
            return SignalResult(rationale="LiqHunt: insufficient data")

        opens, highs, lows, closes = extract_ohlcv(candles)
        # Find equal highs (within 0.1% of each other over last 15 bars)
        eq_highs = []
        for i in range(len(highs)-1):
            for j in range(i+1, len(highs)):
                if abs(highs[i] - highs[j]) / max(highs[i], 0.01) < 0.001:
                    eq_highs.append(max(highs[i], highs[j]))
                    break

        eq_lows = []
        for i in range(len(lows)-1):
            for j in range(i+1, len(lows)):
                if abs(lows[i] - lows[j]) / max(lows[i], 0.01) < 0.001:
                    eq_lows.append(min(lows[i], lows[j]))
                    break

        step   = get_index_step(index)
        strike = nearest_atm_strike(spot, step)
        prem   = bs_atm(spot, 5, vix)
        last_h = highs[-1]
        last_l = lows[-1]
        last_c = closes[-1]

        # Hunt of equal highs: last bar spiked above, closed back inside
        if eq_highs:
            eq_high = max(eq_highs)
            swept   = last_h > eq_high * 1.001 and last_c < eq_high
            if swept:
                return SignalResult(
                    direction="BUY", index=index, option_type="PE", strike=strike,
                    entry_price=prem, stop_loss=prem * 0.70, targets=[prem * 1.50, prem * 2.00],
                    confidence=76,
                    rationale=f"LiqHunt PE {index}@{strike}: swept equal highs {eq_high:.0f}",
                    meta={"strategy": "liquidity_hunt_smc", "eq_high": eq_high}
                )

        # Hunt of equal lows: last bar spiked below, closed back above
        if eq_lows:
            eq_low = min(eq_lows)
            swept  = last_l < eq_low * 0.999 and last_c > eq_low
            if swept:
                return SignalResult(
                    direction="BUY", index=index, option_type="CE", strike=strike,
                    entry_price=prem, stop_loss=prem * 0.70, targets=[prem * 1.50, prem * 2.00],
                    confidence=76,
                    rationale=f"LiqHunt CE {index}@{strike}: swept equal lows {eq_low:.0f}",
                    meta={"strategy": "liquidity_hunt_smc", "eq_low": eq_low}
                )

        return SignalResult(rationale="LiqHunt: no stop-hunt detected")

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        return signal.is_actionable

    def get_exit_rules(self, position: dict) -> dict:
        pnl = (float(position.get("current_ltp", 0)) - float(position.get("entry_price", 1))) / float(position.get("entry_price", 1)) * 100
        if pnl <= -30: return {"exit_now": True, "exit_reason": "liqhunt_sl"}
        if pnl >= 100: return {"exit_now": True, "exit_reason": "liqhunt_t2"}
        return {}

    def risk_params(self) -> dict:
        return {"sl_pct": 30, "t1_pct": 50, "t2_pct": 100, "rr": 2.0}

    def explain(self, signal, market_data):
        return ("Liquidity hunts are deliberate price movements by institutions to trigger "
                "retail stop-loss orders clustered above equal highs or below equal lows. "
                "After the stop-hunt wick, price aggressively reverses. This provides the "
                "highest R:R entry (enters right at institutional turning point).")


# ─────────────────────────────────────────────────────────────────────────────
# 7. SMC Institutional Footprint Futures
# ─────────────────────────────────────────────────────────────────────────────
@registry.register
class SMCInstitutionalFootprintFuturesStrategy(_SMCPlugin):
    """
    Multi-confluence SMC for futures: BOS + CHoCH + OB + FVG + Premium/Discount.
    Requires 3+ conditions met. Highest-conviction SMC trade.
    """
    name = "SMC Institutional Footprint Futures"
    version = "2.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        spot  = float(market_data.get("spot") or 0)
        vix   = float(market_data.get("vix")  or 15)
        index = market_data.get("index", "NIFTY")
        candles = get_candles(market_data)

        if not spot or vix > 22 or len(candles) < 20:
            return SignalResult(rationale="SMC Footprint: insufficient data")

        opens, highs, lows, closes = extract_ohlcv(candles)
        _atr = atr(highs, lows, closes, 14)

        bos_dir, bos_level = _find_bos(highs, lows, closes, 10)
        ob_low, ob_high = _find_order_block(opens, highs, lows, closes, bos_dir or "BULL", 5)
        gaps = _find_fvg(opens, highs, lows, closes)
        in_fvg = any(g[0] <= spot <= g[1] for g in gaps)

        swing_high = max(highs[-20:])
        swing_low  = min(lows[-20:])
        equilibrium = (swing_high + swing_low) / 2
        in_discount = spot < equilibrium * 0.99
        in_premium  = spot > equilibrium * 1.01

        score_bull = 0
        score_bear = 0
        if bos_dir == "BULL":  score_bull += 2
        if bos_dir == "BEAR":  score_bear += 2
        if ob_low and ob_low <= spot <= ob_high:
            if bos_dir == "BULL": score_bull += 1
            else:                 score_bear += 1
        if in_fvg:
            if bos_dir == "BULL": score_bull += 1
            else:                 score_bear += 1
        if in_discount: score_bull += 1
        if in_premium:  score_bear += 1

        if score_bull >= 3:
            sl = spot - _atr * 1.5
            t1 = spot + _atr * 2.0
            t2 = spot + _atr * 3.5
            return SignalResult(
                direction="BUY", index=index, entry_price=spot,
                stop_loss=sl, targets=[t1, t2], confidence=75 + min(score_bull * 2, 10),
                rationale=f"SMC Footprint LONG {index}: score={score_bull} BOS={bos_dir}",
                meta={"strategy": "smc_institutional_footprint", "score": score_bull, "bos": bos_dir}
            )

        if score_bear >= 3:
            sl = spot + _atr * 1.5
            t1 = spot - _atr * 2.0
            t2 = spot - _atr * 3.5
            return SignalResult(
                direction="SELL", index=index, entry_price=spot,
                stop_loss=sl, targets=[t1, t2], confidence=75 + min(score_bear * 2, 10),
                rationale=f"SMC Footprint SHORT {index}: score={score_bear} BOS={bos_dir}",
                meta={"strategy": "smc_institutional_footprint", "score": score_bear, "bos": bos_dir}
            )

        return SignalResult(rationale=f"SMC Footprint: insufficient confluence (bull={score_bull} bear={score_bear})")

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        return signal.is_actionable

    def get_exit_rules(self, position: dict) -> dict:
        entry = float(position.get("entry_price", 0))
        ltp   = float(position.get("current_ltp", 0))
        if not entry: return {}
        pnl_pct = (ltp - entry) / entry * 100
        if pnl_pct <= -1.5: return {"exit_now": True, "exit_reason": "smc_footprint_sl"}
        if pnl_pct >= 3.5:  return {"exit_now": True, "exit_reason": "smc_footprint_t2"}
        return {}

    def risk_params(self) -> dict:
        return {"sl_pct": 1.5, "t1_pct": 2.0, "t2_pct": 3.5, "rr": 1.7}

    def explain(self, signal, market_data):
        return ("SMC Institutional Footprint requires 3+ SMC conditions to align: BOS direction, "
                "Order Block presence, FVG retest, and Premium/Discount zone. Each condition "
                "adds confidence that institutions are active at this level. With 4-5 conditions "
                "aligned, this becomes the highest-conviction trade possible.")


# ─────────────────────────────────────────────────────────────────────────────
# 8. SMC Optimal Trade Entry (OTE)
# ─────────────────────────────────────────────────────────────────────────────
@registry.register
class SMCOptimalTradeEntryStrategy(_SMCPlugin):
    """
    OTE (Optimal Trade Entry): the 61.8–79% Fibonacci retracement of a swing.
    After a BOS move, price returns to the 61.8-79% retracement = optimal entry zone.
    Options play: BUY CE in OTE after bullish BOS; BUY PE in OTE after bearish BOS.
    """
    name = "SMC Optimal Trade Entry (OTE)"
    version = "2.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        spot  = float(market_data.get("spot") or 0)
        vix   = float(market_data.get("vix")  or 15)
        index = market_data.get("index", "NIFTY")
        candles = get_candles(market_data)

        if not spot or vix > 22 or len(candles) < 20:
            return SignalResult(rationale="OTE: insufficient data")

        opens, highs, lows, closes = extract_ohlcv(candles)
        bos_dir, bos_level = _find_bos(highs, lows, closes, 10)

        if not bos_dir:
            return SignalResult(rationale="OTE: no BOS found")

        # Swing before BOS
        swing_start = min(lows[-15:]) if bos_dir == "BULL" else max(highs[-15:])
        swing_end   = bos_level
        swing_range = abs(swing_end - swing_start)

        if swing_range < spot * 0.003:
            return SignalResult(rationale=f"OTE: swing range too small ({swing_range:.0f})")

        # OTE zone: 61.8% - 79% retracement
        if bos_dir == "BULL":
            ote_high = swing_end - 0.618 * swing_range
            ote_low  = swing_end - 0.790 * swing_range
        else:
            ote_low  = swing_end + 0.618 * swing_range
            ote_high = swing_end + 0.790 * swing_range

        in_ote = ote_low <= spot <= ote_high
        step   = get_index_step(index)
        strike = nearest_atm_strike(spot, step)
        prem   = bs_atm(spot, 5, vix)

        if bos_dir == "BULL" and in_ote:
            return SignalResult(
                direction="BUY", index=index, option_type="CE", strike=strike,
                entry_price=prem, stop_loss=prem * 0.70, targets=[prem * 1.50, prem * 2.00],
                confidence=78,
                rationale=f"OTE CE {index}@{strike}: in OTE zone {ote_low:.0f}-{ote_high:.0f} BOS={bos_level:.0f}",
                meta={"strategy": "smc_ote", "ote_low": ote_low, "ote_high": ote_high}
            )

        if bos_dir == "BEAR" and in_ote:
            return SignalResult(
                direction="BUY", index=index, option_type="PE", strike=strike,
                entry_price=prem, stop_loss=prem * 0.70, targets=[prem * 1.50, prem * 2.00],
                confidence=78,
                rationale=f"OTE PE {index}@{strike}: in OTE zone {ote_low:.0f}-{ote_high:.0f} BOS={bos_level:.0f}",
                meta={"strategy": "smc_ote", "ote_low": ote_low, "ote_high": ote_high}
            )

        return SignalResult(rationale=f"OTE: spot {spot:.0f} not in OTE zone ({ote_low:.0f}-{ote_high:.0f})")

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        return signal.is_actionable

    def get_exit_rules(self, position: dict) -> dict:
        pnl = (float(position.get("current_ltp", 0)) - float(position.get("entry_price", 1))) / float(position.get("entry_price", 1)) * 100
        if pnl <= -30: return {"exit_now": True, "exit_reason": "ote_sl"}
        if pnl >= 100: return {"exit_now": True, "exit_reason": "ote_t2"}
        return {}

    def risk_params(self) -> dict:
        return {"sl_pct": 30, "t1_pct": 50, "t2_pct": 100, "rr": 2.0}

    def explain(self, signal, market_data):
        return ("OTE (Optimal Trade Entry) is the SMC version of Fibonacci entry. "
                "After a BOS move, price retraces to the 61.8-79% zone where institutional "
                "orders are resting. This is the precise zone where smart money adds to "
                "their position before the continuation move — maximum upside, minimum risk.")
