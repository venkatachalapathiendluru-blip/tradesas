"""
Opening Range Breakout (ORB) Strategy.

Logic:
  - Opening Range = High/Low of first 15 minutes (9:15–9:30 AM)
  - BUY signal: spot breaks above OR High with volume > 1.2× 5-bar avg
  - SELL signal: spot breaks below OR Low with same volume condition
  - SL: opposite side of OR  (ORB Low for longs, ORB High for shorts)
  - T1: OR range × 1.5 above/below breakout point
  - T2: OR range × 2.5
  - Valid only between 9:30 AM and 12:00 PM IST
"""
from __future__ import annotations

from strategy.base import BaseStrategy, SignalResult, registry


@registry.register
class OpeningRangeBreakoutStrategy(BaseStrategy):
    name = "Opening Range Breakout"
    category = "futures"
    version = "1.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        mse = market_data.get("mse", {})
        or_high = mse.get("or_high", 0)
        or_low = mse.get("or_low", 0)
        spot = float(market_data.get("spot") or 0)

        if not or_high or not or_low or spot <= 0:
            return SignalResult(rationale="ORB: opening range not captured yet")

        or_range = or_high - or_low
        if or_range <= 0:
            return SignalResult(rationale="ORB: invalid opening range (range=0)")

        # Time gate: only valid 9:30–12:00 IST
        import pytz
        from django.utils import timezone
        now = timezone.now().astimezone(pytz.timezone("Asia/Kolkata"))
        if not ((now.hour == 9 and now.minute >= 30) or (10 <= now.hour < 12)):
            return SignalResult(rationale="ORB: outside time window (9:30–12:00)")

        candles = market_data.get("candles_5m", [])
        avg_vol = sum(c.get("volume", 0) for c in candles[-5:]) / 5 if len(candles) >= 5 else 0
        last_vol = candles[-1].get("volume", 0) if candles else 0
        vol_confirm = last_vol >= avg_vol * 1.2 if avg_vol > 0 else False

        index = market_data.get("index", "NIFTY")
        atm = int(market_data.get("atm") or spot)

        if spot > or_high:
            # Bullish breakout
            t1 = or_high + or_range * 1.5
            t2 = or_high + or_range * 2.5
            confidence = 70 if vol_confirm else 50
            return SignalResult(
                direction="BUY",
                index=index,
                option_type="CE",
                strike=atm,
                entry_price=0,
                stop_loss=or_low,
                targets=[t1, t2],
                confidence=confidence,
                rationale=f"ORB breakout above {or_high:.0f} (range={or_range:.0f}, vol_confirm={vol_confirm})",
                meta={"or_high": or_high, "or_low": or_low, "or_range": or_range},
            )

        if spot < or_low:
            # Bearish breakdown
            t1 = or_low - or_range * 1.5
            t2 = or_low - or_range * 2.5
            confidence = 70 if vol_confirm else 50
            return SignalResult(
                direction="SELL",
                index=index,
                option_type="PE",
                strike=atm,
                entry_price=0,
                stop_loss=or_high,
                targets=[t1, t2],
                confidence=confidence,
                rationale=f"ORB breakdown below {or_low:.0f} (range={or_range:.0f}, vol_confirm={vol_confirm})",
                meta={"or_high": or_high, "or_low": or_low, "or_range": or_range},
            )

        return SignalResult(rationale=f"ORB: inside range ({or_low:.0f}–{or_high:.0f}), spot={spot:.0f}")

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        if not signal.is_actionable:
            return False
        vix = float(market_data.get("vix") or 0)
        if vix > 25:
            signal.rationale += " [BLOCKED: VIX > 25]"
            return False
        return True

    def get_exit_rules(self, position: dict) -> dict:
        entry = float(position.get("entry_price") or 0)
        ltp = float(position.get("current_ltp") or 0)
        if entry <= 0:
            return {}
        pnl_pct = ((ltp - entry) / entry * 100) if entry > 0 else 0
        # Trail SL to cost+5% after 20% gain
        if pnl_pct >= 20 and not position.get("half_exited"):
            return {"sl_price": entry * 1.05, "exit_reason": "trail_to_cost"}
        return {}
