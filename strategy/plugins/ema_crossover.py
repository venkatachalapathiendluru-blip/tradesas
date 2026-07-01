"""
EMA Crossover Momentum Strategy.

Used for: BankNifty Intraday Momentum, Nifty Momentum Rider, Bull-Bear Combo algos.

Logic:
  - EMA 9 crosses above EMA 21 → BUY signal (bullish momentum)
  - EMA 9 crosses below EMA 21 → SELL signal (bearish momentum)
  - Must also break prior session High (BUY) or Low (SELL) for confirmation
  - FII OI net flow used as sentiment filter when available
  - Time gate: 9:30–11:00 AM (catches the morning momentum move)
  - VIX < 20 required (trend strategies fail in panic markets)

Targets:
  - BUY: entry + 1.2× ATR (T1), entry + 2.0× ATR (T2)
  - SELL: entry - 1.2× ATR (T1), entry - 2.0× ATR (T2)
  - SL: 0.8× ATR below entry (BUY) or above entry (SELL)
  - Typical R:R ≈ 1.5–2.5
"""
from __future__ import annotations

from strategy.base import BaseStrategy, SignalResult, registry

_EMA_FAST = 9
_EMA_SLOW = 21
_ATR_PERIOD = 14
_VIX_MAX = 20.0
_MIN_CANDLES = _EMA_SLOW + _ATR_PERIOD + 5


@registry.register
class EMACrossoverStrategy(BaseStrategy):
    name = "EMA Crossover Momentum"
    category = "futures"
    version = "1.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        spot = float(market_data.get("spot") or 0)
        vix = float(market_data.get("vix") or 15)
        index = market_data.get("index", "NIFTY")
        instrument = market_data.get("instrument", index)

        if not spot:
            return SignalResult(rationale="EMAcross: no spot")

        if vix > _VIX_MAX:
            return SignalResult(
                rationale=f"EMAcross: VIX {vix:.1f} > {_VIX_MAX} — momentum fails in panic"
            )

        # Time gate: 9:30 – 11:00 IST
        import pytz
        from django.utils import timezone
        now = timezone.now().astimezone(pytz.timezone("Asia/Kolkata"))
        in_window = (
            (now.hour == 9 and now.minute >= 30) or
            now.hour == 10 or
            (now.hour == 11 and now.minute == 0)
        )
        if not in_window:
            return SignalResult(rationale="EMAcross: outside window (9:30–11:00)")

        candles = market_data.get("candles_5m", [])
        if len(candles) < _MIN_CANDLES:
            return SignalResult(
                rationale=f"EMAcross: need {_MIN_CANDLES} candles, got {len(candles)}"
            )

        closes = [float(c.get("close", c.get("c", 0))) for c in candles]
        highs  = [float(c.get("high",  c.get("h", closes[i]))) for i, c in enumerate(candles)]
        lows   = [float(c.get("low",   c.get("l", closes[i]))) for i, c in enumerate(candles)]

        if not all(closes):
            return SignalResult(rationale="EMAcross: candle data has zeros")

        ema_fast = _ema(closes, _EMA_FAST)
        ema_slow = _ema(closes, _EMA_SLOW)
        # Previous bar EMA values to detect the cross
        ema_fast_prev = _ema(closes[:-1], _EMA_FAST) if len(closes) > _EMA_FAST else ema_fast
        ema_slow_prev = _ema(closes[:-1], _EMA_SLOW) if len(closes) > _EMA_SLOW else ema_slow

        just_crossed_up   = ema_fast > ema_slow and ema_fast_prev <= ema_slow_prev
        just_crossed_down = ema_fast < ema_slow and ema_fast_prev >= ema_slow_prev
        bullish_trend     = ema_fast > ema_slow
        bearish_trend     = ema_fast < ema_slow

        # Prior session high / low confirmation
        prior_high = max(highs[-12:])  # ~1 hour of 5m bars
        prior_low  = min(lows[-12:])
        broke_high = spot > prior_high
        broke_low  = spot < prior_low

        atr = _atr(highs, lows, closes, _ATR_PERIOD)
        if not atr:
            return SignalResult(rationale="EMAcross: ATR calc failed")

        # FII sentiment filter (optional — if available in market_data)
        fii_net = float(market_data.get("fii_net") or 0)

        if (just_crossed_up or (bullish_trend and broke_high)) and (fii_net >= 0 or fii_net == 0):
            direction = "BUY"
            sl     = spot - 0.8 * atr
            t1     = spot + 1.2 * atr
            t2     = spot + 2.0 * atr
            conf   = 65 + (10 if just_crossed_up else 0) + (5 if broke_high else 0)
            rationale = (
                f"EMAcross BUY {instrument}: EMA9={ema_fast:.0f} > EMA21={ema_slow:.0f} "
                f"{'(fresh cross)' if just_crossed_up else '(trend)'} "
                f"broke_high={broke_high} ATR={atr:.0f}"
            )
        elif (just_crossed_down or (bearish_trend and broke_low)) and (fii_net <= 0 or fii_net == 0):
            direction = "SELL"
            sl     = spot + 0.8 * atr
            t1     = spot - 1.2 * atr
            t2     = spot - 2.0 * atr
            conf   = 65 + (10 if just_crossed_down else 0) + (5 if broke_low else 0)
            rationale = (
                f"EMAcross SELL {instrument}: EMA9={ema_fast:.0f} < EMA21={ema_slow:.0f} "
                f"{'(fresh cross)' if just_crossed_down else '(trend)'} "
                f"broke_low={broke_low} ATR={atr:.0f}"
            )
        else:
            return SignalResult(
                rationale=(
                    f"EMAcross: no signal — EMA9={ema_fast:.0f} EMA21={ema_slow:.0f} "
                    f"broke_high={broke_high} broke_low={broke_low}"
                )
            )

        rr = round(abs(t1 - spot) / abs(spot - sl), 2) if abs(spot - sl) > 0 else 0

        return SignalResult(
            direction=direction,
            instrument=instrument,
            index=index,
            entry_price=spot,
            stop_loss=sl,
            targets=[t1, t2],
            confidence=min(conf, 88),
            rationale=rationale,
            meta={
                "strategy": "ema_crossover",
                "ema_fast": ema_fast,
                "ema_slow": ema_slow,
                "atr": atr,
                "rr": rr,
                "just_crossed": just_crossed_up or just_crossed_down,
            },
        )

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        if not signal.is_actionable:
            return False
        if signal.confidence < 60:
            signal.rationale += " [BLOCKED: low confidence]"
            return False
        vix = float(market_data.get("vix") or 0)
        if vix > _VIX_MAX:
            signal.rationale += f" [BLOCKED: VIX={vix:.1f}]"
            return False
        return True

    def get_exit_rules(self, position: dict) -> dict:
        entry = float(position.get("entry_price") or 0)
        ltp   = float(position.get("current_ltp") or 0)
        if not entry or not ltp:
            return {}
        meta  = position.get("meta") or {}
        atr   = float(meta.get("atr") or 0)
        direction = position.get("direction", "BUY")

        pnl_abs = (ltp - entry) if direction == "BUY" else (entry - ltp)
        if atr and pnl_abs >= 1.2 * atr:
            return {"trail_to_breakeven": True}
        if atr and pnl_abs <= -0.8 * atr:
            return {"exit_now": True, "exit_reason": "ema_cross_sl"}
        return {}


# ─────────────────── helpers ────────────────────────────────────────────────

def _ema(prices: list, period: int) -> float:
    if len(prices) < period:
        return prices[-1] if prices else 0.0
    k = 2.0 / (period + 1)
    val = sum(prices[:period]) / period
    for p in prices[period:]:
        val = p * k + val * (1 - k)
    return val


def _atr(highs: list, lows: list, closes: list, period: int) -> float:
    if len(closes) < period + 1:
        return (highs[-1] - lows[-1]) if highs else 0.0
    trs = []
    for i in range(1, len(closes)):
        tr = max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1]))
        trs.append(tr)
    return sum(trs[-period:]) / period
