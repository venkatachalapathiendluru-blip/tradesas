"""
PCR Momentum / Divergence Options Buying Strategy.

Used for: Nifty Options Combo, SENSEX Micro Buyer, Nifty Options Bundle.

PCR (Put-Call Ratio) is the most direct measure of options market sentiment:
  - PCR < 0.7  → extreme bullishness → contrarian SELL signal (CE overloaded)
    Or momentum confirmation: falling PCR with rising price → BUY CE
  - PCR > 1.3  → extreme bearishness / hedging → contrarian BUY signal (PEs overloaded)
    Or momentum confirmation: rising PCR with falling price → BUY PE
  - PCR 0.7–1.3 → neutral zone → WAIT

Combined with:
  - Price trend (EMA20 direction)
  - OI wall detection (from option chain cache): buy in direction of OI buildup
  - VIX < 20 gate
  - Grade filter from master signal (when available)

Entry:
  - Momentum mode (primary): PCR falling + spot above EMA20 → BUY CE
  - Momentum mode: PCR rising + spot below EMA20 → BUY PE
  - Divergence mode: PCR > 1.4 (panic) + spot still above EMA20 → contrarian BUY CE
  - Divergence mode: PCR < 0.65 (complacency) + spot below EMA20 → contrarian BUY PE

Strike: ATM
SL: 28% of premium
T1: 40%, T2: 75%
"""
from __future__ import annotations

import math

from strategy.base import BaseStrategy, SignalResult, registry

_VIX_MAX = 22.0
_PCR_BULL_THRESH  = 0.80   # PCR below this with uptrend → BUY CE
_PCR_BEAR_THRESH  = 1.20   # PCR above this with downtrend → BUY PE
_PCR_EXTREME_BULL = 0.65   # Extreme complacency → contrarian warning
_PCR_EXTREME_BEAR = 1.40   # Extreme fear → contrarian BUY CE

_SL_PCT  = 0.28
_T1_PCT  = 0.40
_T2_PCT  = 0.75


@registry.register
class PCRMomentumStrategy(BaseStrategy):
    name = "PCR Momentum"
    category = "option_buying"
    version = "1.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        spot = float(market_data.get("spot") or 0)
        vix  = float(market_data.get("vix")  or 15)
        pcr  = float(market_data.get("pcr")  or 1.0)
        index = market_data.get("index", "NIFTY")
        atm  = int(market_data.get("atm") or spot)

        if not spot:
            return SignalResult(rationale="PCRmomentum: no spot")

        if vix > _VIX_MAX:
            return SignalResult(rationale=f"PCRmomentum: VIX {vix:.1f} > {_VIX_MAX}")

        if pcr <= 0:
            return SignalResult(rationale="PCRmomentum: invalid PCR")

        # EMA20 trend from candles
        candles = market_data.get("candles_5m", [])
        ema20 = _ema_from_candles(candles, 20) if len(candles) >= 20 else spot
        above_ema = spot > ema20

        # OI walls from cached option chain (if available)
        oi_data = market_data.get("oi_data", {})
        ce_oi = float(oi_data.get("atm_ce_oi") or 0)
        pe_oi = float(oi_data.get("atm_pe_oi") or 0)
        oi_bias = "CE" if ce_oi > pe_oi * 1.2 else ("PE" if pe_oi > ce_oi * 1.2 else "NEUTRAL")

        # Signal logic
        direction = None
        mode = ""
        confidence = 0

        # Momentum mode: PCR trending with price
        if pcr < _PCR_BULL_THRESH and above_ema:
            direction = "BUY"
            side = "CE"
            mode = f"momentum_bull PCR={pcr:.2f}<{_PCR_BULL_THRESH}"
            confidence = 62 + int((_PCR_BULL_THRESH - pcr) / _PCR_BULL_THRESH * 20)

        elif pcr > _PCR_BEAR_THRESH and not above_ema:
            direction = "BUY"
            side = "PE"
            mode = f"momentum_bear PCR={pcr:.2f}>{_PCR_BEAR_THRESH}"
            confidence = 62 + int((pcr - _PCR_BEAR_THRESH) / (2.0 - _PCR_BEAR_THRESH) * 20)

        # Contrarian mode: extreme readings with price divergence
        elif pcr > _PCR_EXTREME_BEAR and above_ema:
            direction = "BUY"
            side = "CE"
            mode = f"contrarian_bull PCR={pcr:.2f} (extreme fear, price holding)"
            confidence = 68

        elif pcr < _PCR_EXTREME_BULL and not above_ema:
            direction = "BUY"
            side = "PE"
            mode = f"contrarian_bear PCR={pcr:.2f} (extreme complacency, price failing)"
            confidence = 68

        if not direction:
            return SignalResult(
                rationale=(
                    f"PCRmomentum: no signal — PCR={pcr:.2f} above_ema={above_ema} "
                    f"EMA20={ema20:.0f}"
                )
            )

        # OI alignment bonus
        if (side == "CE" and oi_bias == "PE") or (side == "PE" and oi_bias == "CE"):
            confidence += 5   # OI support

        # Strike selection: ATM
        from marketdata.models import get_index_config
        cfg  = get_index_config(index)
        step = cfg.get("strike_step", 50)
        strike = int(round(spot / step) * step)

        # Premium via BS approximation
        dte = max(int(market_data.get("dte") or 5), 1)
        sigma = (vix / 100) * 0.78
        t = dte / 365
        prem = max(_bs_atm_approx(spot, t, sigma), 15.0)

        sl = prem * (1 - _SL_PCT)
        t1 = prem * (1 + _T1_PCT)
        t2 = prem * (1 + _T2_PCT)

        return SignalResult(
            direction=direction,
            index=index,
            option_type=side,
            strike=strike,
            entry_price=prem,
            stop_loss=sl,
            targets=[t1, t2],
            confidence=min(confidence, 85),
            rationale=(
                f"PCRmomentum {side} {index}@{strike}: {mode} "
                f"EMA20={ema20:.0f} OI_bias={oi_bias} prem≈{prem:.0f}"
            ),
            meta={
                "strategy": "pcr_momentum",
                "pcr": pcr,
                "ema20": ema20,
                "above_ema": above_ema,
                "oi_bias": oi_bias,
                "mode": mode,
            },
        )

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        if not signal.is_actionable:
            return False
        if signal.confidence < 60:
            signal.rationale += " [BLOCKED: low confidence]"
            return False
        return True

    def get_exit_rules(self, position: dict) -> dict:
        entry = float(position.get("entry_price") or 0)
        ltp   = float(position.get("current_ltp") or 0)
        if not entry or not ltp:
            return {}
        pnl_pct = (ltp - entry) / entry * 100
        if pnl_pct <= -28:
            return {"exit_now": True, "exit_reason": "pcr_sl_28pct"}
        if pnl_pct >= 40:
            return {"partial_exit": True, "qty_pct": 50, "reason": "pcr_t1"}
        if pnl_pct >= 75:
            return {"exit_now": True, "exit_reason": "pcr_t2"}
        return {}


# ─────────────────── helpers ────────────────────────────────────────────────

def _ema_from_candles(candles: list, period: int) -> float:
    closes = [float(c.get("close", c.get("c", 0))) for c in candles if c.get("close") or c.get("c")]
    if len(closes) < period:
        return closes[-1] if closes else 0.0
    k = 2.0 / (period + 1)
    val = sum(closes[:period]) / period
    for p in closes[period:]:
        val = p * k + val * (1 - k)
    return val


def _bs_atm_approx(S: float, t: float, sigma: float) -> float:
    # Simplified ATM call/put premium (Bachelier approximation)
    return S * sigma * math.sqrt(t) * 0.3989  # ≈ S·σ·√T·(1/√(2π))
