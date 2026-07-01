"""
Momentum Stock Futures Strategy.

Used for STOCK_FUTURES algos: Large Cap Momentum, Sector Rotation, Bull Block Burst.

Logic:
  - Relative-strength ranking: compare stock vs NIFTY over 20 candles
  - BUY if stock momentum > NIFTY by 0.5% AND above EMA20 AND volume surge
  - SELL if stock underperforms by 0.5% AND below EMA20
  - VIX < 22 required (trending market, not options-selling VIX)
  - Valid from 9:45 AM onward (avoids open-range noise)
  - SL: 0.7% below entry
  - T1: +1.5% (R:R ≈ 2), T2: +2.5% (R:R ≈ 3.6)
"""
from __future__ import annotations

from strategy.base import BaseStrategy, SignalResult, registry

_EMA_PERIOD = 20
_MOMENTUM_WINDOW = 10
_STOCK_OUTPERFORM_PCT = 0.40   # stock must outperform NIFTY by this much
_VOLUME_SURGE_RATIO = 1.15     # last volume >= 1.15x avg
_SL_PCT = 0.007                # 0.7% stop-loss
_T1_PCT = 0.015                # 1.5% T1
_T2_PCT = 0.025                # 2.5% T2
_VIX_MAX = 22.0


@registry.register
class MomentumStockStrategy(BaseStrategy):
    name = "Momentum Stock Futures"
    category = "futures"
    version = "1.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        spot = float(market_data.get("spot") or 0)
        vix = float(market_data.get("vix") or 15)
        instrument = market_data.get("instrument", "")
        index = market_data.get("index", "NIFTY")

        if not spot:
            return SignalResult(rationale="MomentumStock: no spot price")

        # Gate 1: VIX check — need trending conditions
        if vix > _VIX_MAX:
            return SignalResult(
                rationale=f"MomentumStock: VIX {vix:.1f} > {_VIX_MAX} — too volatile for momentum"
            )

        # Gate 2: Time window (avoid first 30 min)
        import pytz
        from django.utils import timezone
        now = timezone.now().astimezone(pytz.timezone("Asia/Kolkata"))
        if not ((now.hour == 9 and now.minute >= 45) or (10 <= now.hour < 15)):
            return SignalResult(rationale="MomentumStock: outside time window (9:45–15:00)")

        # Gate 3: 5m candles needed for momentum calculation
        candles = market_data.get("candles_5m", [])
        if len(candles) < _MOMENTUM_WINDOW + _EMA_PERIOD:
            return SignalResult(rationale="MomentumStock: insufficient candle history")

        closes = [float(c.get("close", c.get("c", 0))) for c in candles]
        volumes = [float(c.get("volume", c.get("v", 0))) for c in candles]

        if not closes or closes[-1] == 0:
            return SignalResult(rationale="MomentumStock: empty candle data")

        # EMA20 position
        ema20 = _ema(closes, _EMA_PERIOD)
        above_ema = spot > ema20

        # Momentum: current price vs price _MOMENTUM_WINDOW bars ago
        stock_pct = (closes[-1] - closes[-_MOMENTUM_WINDOW]) / closes[-_MOMENTUM_WINDOW] * 100

        # NIFTY reference momentum (via market_data if available)
        nifty_pct = float(market_data.get("nifty_change_pct") or 0)
        relative_str = stock_pct - nifty_pct

        # Volume: last bar vs avg of prior N bars
        avg_vol = sum(volumes[-(2 + _MOMENTUM_WINDOW):-2]) / _MOMENTUM_WINDOW if _MOMENTUM_WINDOW <= len(volumes) - 2 else 0
        last_vol = volumes[-1]
        vol_surge = avg_vol > 0 and (last_vol >= avg_vol * _VOLUME_SURGE_RATIO)

        # Signal logic
        if above_ema and relative_str >= _STOCK_OUTPERFORM_PCT and vol_surge:
            direction = "BUY"
            sl = spot * (1 - _SL_PCT)
            t1 = spot * (1 + _T1_PCT)
            t2 = spot * (1 + _T2_PCT)
            confidence = 60 + min(int(relative_str * 5), 25)
            rationale = (
                f"MomentumStock LONG {instrument}: RS={relative_str:+.2f}% vs NIFTY "
                f"EMA20={ema20:.0f} VolumeOK={vol_surge}"
            )
        elif not above_ema and relative_str <= -_STOCK_OUTPERFORM_PCT and vol_surge:
            direction = "SELL"
            sl = spot * (1 + _SL_PCT)
            t1 = spot * (1 - _T1_PCT)
            t2 = spot * (1 - _T2_PCT)
            confidence = 60 + min(int(abs(relative_str) * 5), 25)
            rationale = (
                f"MomentumStock SHORT {instrument}: RS={relative_str:+.2f}% vs NIFTY "
                f"EMA20={ema20:.0f} BelowEMA=True"
            )
        else:
            return SignalResult(
                rationale=(
                    f"MomentumStock: no signal — RS={relative_str:+.2f}% "
                    f"above_ema={above_ema} vol_surge={vol_surge}"
                )
            )

        return SignalResult(
            direction=direction,
            instrument=instrument,
            index=index,
            entry_price=spot,
            stop_loss=sl,
            targets=[t1, t2],
            confidence=confidence,
            rationale=rationale,
            meta={
                "strategy": "momentum_stock",
                "relative_strength": relative_str,
                "ema20": ema20,
                "vol_surge": vol_surge,
                "nifty_pct": nifty_pct,
                "stock_pct": stock_pct,
            },
        )

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        if not signal.is_actionable:
            return False
        if signal.confidence < 55:
            signal.rationale += " [BLOCKED: confidence too low]"
            return False
        return True

    def get_exit_rules(self, position: dict) -> dict:
        entry = float(position.get("entry_price") or 0)
        ltp = float(position.get("current_ltp") or 0)
        if not entry or not ltp:
            return {}
        direction = position.get("direction", "BUY")
        pnl_pct = ((ltp - entry) / entry * 100) if direction == "BUY" else ((entry - ltp) / entry * 100)
        if pnl_pct >= _T1_PCT * 100:
            # Trail to breakeven after T1
            return {"trail_to_breakeven": True}
        if pnl_pct <= -(_SL_PCT * 100):
            return {"exit_now": True, "exit_reason": "momentum_sl_hit"}
        return {}


def _ema(prices: list, period: int) -> float:
    if len(prices) < period:
        return prices[-1] if prices else 0.0
    k = 2.0 / (period + 1)
    result = sum(prices[:period]) / period
    for p in prices[period:]:
        result = p * k + result * (1 - k)
    return result
