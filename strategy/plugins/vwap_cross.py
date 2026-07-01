"""
VWAP Cross Strategy.

Logic:
  - BUY: price crosses above VWAP with momentum confirmation (RSI > 55)
  - SELL: price crosses below VWAP with momentum confirmation (RSI < 45)
  - SL: 0.5% below/above VWAP at entry
  - T1: VWAP + 1SD, T2: VWAP + 2SD
  - Requires VPIE data (vwap, std_dev) from market_data
"""
from __future__ import annotations

from strategy.base import BaseStrategy, SignalResult, registry


@registry.register
class VWAPCrossStrategy(BaseStrategy):
    name = "VWAP Cross"
    category = "futures"
    version = "1.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        vpie = market_data.get("vpie", {})
        vwap = float(vpie.get("vwap") or 0)
        std_dev = float(vpie.get("std_dev") or 0)
        spot = float(market_data.get("spot") or 0)
        index = market_data.get("index", "NIFTY")
        atm = int(market_data.get("atm") or spot)

        if not vwap or spot <= 0:
            return SignalResult(rationale="VWAP: no VWAP data available")

        # RSI from recent candles
        candles = market_data.get("candles_5m", [])
        rsi = self._calc_rsi(candles) if len(candles) >= 15 else 50

        deviation_pct = ((spot - vwap) / vwap * 100) if vwap > 0 else 0

        if spot > vwap and deviation_pct < 0.5 and rsi > 55:
            # Fresh cross above VWAP
            sl = vwap * 0.995
            t1 = vwap + std_dev if std_dev else vwap * 1.005
            t2 = vwap + std_dev * 2 if std_dev else vwap * 1.010
            return SignalResult(
                direction="BUY",
                index=index,
                option_type="CE",
                strike=atm,
                entry_price=0,
                stop_loss=sl,
                targets=[t1, t2],
                confidence=65,
                rationale=f"VWAP cross UP: spot={spot:.0f} VWAP={vwap:.0f} RSI={rsi:.0f}",
                meta={"vwap": vwap, "std_dev": std_dev, "rsi": rsi},
            )

        if spot < vwap and deviation_pct > -0.5 and rsi < 45:
            # Fresh cross below VWAP
            sl = vwap * 1.005
            t1 = vwap - std_dev if std_dev else vwap * 0.995
            t2 = vwap - std_dev * 2 if std_dev else vwap * 0.990
            return SignalResult(
                direction="SELL",
                index=index,
                option_type="PE",
                strike=atm,
                entry_price=0,
                stop_loss=sl,
                targets=[t1, t2],
                confidence=65,
                rationale=f"VWAP cross DOWN: spot={spot:.0f} VWAP={vwap:.0f} RSI={rsi:.0f}",
                meta={"vwap": vwap, "std_dev": std_dev, "rsi": rsi},
            )

        return SignalResult(rationale=f"VWAP: no cross (spot={spot:.0f} VWAP={vwap:.0f} dev={deviation_pct:+.2f}%)")

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        if not signal.is_actionable:
            return False
        vix = float(market_data.get("vix") or 0)
        # Avoid VWAP strategies in very high volatility
        if vix > 22:
            signal.rationale += f" [BLOCKED: VIX={vix:.1f} > 22]"
            return False
        return True

    def get_exit_rules(self, position: dict) -> dict:
        vpie = position.get("vpie", {})
        vwap = float(vpie.get("vwap") or 0)
        ltp = float(position.get("current_ltp") or 0)
        direction = position.get("option_type", "CE")
        if vwap and ltp:
            if direction == "CE" and ltp < vwap:
                return {"exit_now": True, "exit_reason": "price_below_vwap"}
            if direction == "PE" and ltp > vwap:
                return {"exit_now": True, "exit_reason": "price_above_vwap"}
        return {}

    @staticmethod
    def _calc_rsi(candles: list, period: int = 14) -> float:
        if len(candles) < period + 1:
            return 50.0
        closes = [float(c.get("close") or c.get("c") or 0) for c in candles[-(period + 1):]]
        gains, losses = [], []
        for i in range(1, len(closes)):
            diff = closes[i] - closes[i - 1]
            gains.append(max(diff, 0))
            losses.append(max(-diff, 0))
        avg_gain = sum(gains) / period
        avg_loss = sum(losses) / period
        if avg_loss == 0:
            return 100.0
        rs = avg_gain / avg_loss
        return round(100 - (100 / (1 + rs)), 1)
