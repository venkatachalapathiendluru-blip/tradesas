"""
Short Straddle / Strangle Strategy (options selling).

Used for INDEX_OPTIONS_SELL algos: Short Straddle, Strangle, Credit Spread.

Short Straddle:
  - Sell ATM CE + ATM PE simultaneously (delta-neutral at entry)
  - Profit from theta decay when spot stays range-bound
  - Entry: IVR >= 40 (elevated IV — better premium collected)
  - SL: combined premium rises 50% above credit collected
  - Target: 30% of credit collected (lock in theta decay)
  - Valid only if VIX 12–22 (too low = thin premium; too high = gap risk)

Short Strangle (lower risk variant):
  - Sell 1% OTM CE + 1% OTM PE
  - Same entry/exit rules, wider profit zone

Returned SignalResult.direction = "SELL" with meta["legs"] describing both legs.
Execution converts to two separate orders (CE sell + PE sell).
"""
from __future__ import annotations

from strategy.base import BaseStrategy, SignalResult, registry


@registry.register
class ShortStraddleStrategy(BaseStrategy):
    name = "Short Straddle / Strangle"
    category = "option_selling"
    version = "1.0"

    # OTM offset as % of spot (0 = straddle, 1 = ~1% OTM strangle)
    OTM_PCT: float = 0.0
    MIN_IVR: float = 40.0
    MAX_IVR: float = 80.0
    VIX_MIN: float = 12.0
    VIX_MAX: float = 22.0

    def generate_signal(self, market_data: dict) -> SignalResult:
        spot = float(market_data.get("spot") or 0)
        vix = float(market_data.get("vix") or 15)
        index = market_data.get("index", "NIFTY")
        atm = int(market_data.get("atm") or spot)
        pcr = float(market_data.get("pcr") or 1.0)

        if not spot:
            return SignalResult(rationale="Straddle: no spot price")

        # Gate 1: VIX range
        if not (self.VIX_MIN <= vix <= self.VIX_MAX):
            return SignalResult(
                rationale=f"Straddle: VIX {vix:.1f} outside safe range {self.VIX_MIN}–{self.VIX_MAX}"
            )

        # Gate 2: IV rank check (via vpie or safety calc; fallback to VIX proxy)
        ivr = self._get_ivr(market_data, vix)
        if ivr < self.MIN_IVR:
            return SignalResult(
                rationale=f"Straddle: IVR {ivr:.0f} too low (need >= {self.MIN_IVR}) — insufficient premium"
            )
        if ivr > self.MAX_IVR:
            return SignalResult(
                rationale=f"Straddle: IVR {ivr:.0f} too high (>= {self.MAX_IVR}) — gap risk"
            )

        # Gate 3: range-bound market (PCR close to 1 → neutral)
        if abs(pcr - 1.0) > 0.4:
            return SignalResult(
                rationale=f"Straddle: PCR {pcr:.2f} shows strong directional bias — avoid straddle"
            )

        # Gate 4: Time window (avoid first 15 min and last 30 min)
        import pytz
        from django.utils import timezone
        now = timezone.now().astimezone(pytz.timezone("Asia/Kolkata"))
        if not ((now.hour == 9 and now.minute >= 30) or (10 <= now.hour < 15)):
            return SignalResult(rationale="Straddle: outside time window (9:30–15:00)")

        # Compute strikes
        from marketdata.models import get_index_config
        cfg = get_index_config(index)
        step = cfg.get("strike_step", 50)

        ce_strike = atm + int(spot * self.OTM_PCT / step + 0.5) * step
        pe_strike = atm - int(spot * self.OTM_PCT / step + 0.5) * step

        # Approximate premium using ATM IV (VIX proxy, 7 DTE assumption)
        import math
        dte = 7
        sigma = (vix / 100) * 0.78
        atm_prem = (spot * sigma * math.sqrt(dte / 365)) / 2.5
        atm_prem = max(atm_prem, 30)

        total_credit = atm_prem * 2  # CE + PE premium roughly equal at ATM
        sl_combined = total_credit * 1.50   # exit if credit doubles to 50% above collected
        target_combined = total_credit * 0.70  # lock in 30% decay

        confidence = 55 + min(int((ivr - self.MIN_IVR) / 4), 25)  # 55–80

        return SignalResult(
            direction="SELL",
            index=index,
            option_type="CE",  # primary leg (CE sell is the reference instrument)
            strike=ce_strike,
            entry_price=atm_prem,
            stop_loss=sl_combined,
            targets=[target_combined],
            confidence=confidence,
            rationale=(
                f"Straddle SELL ATM: CE@{ce_strike} + PE@{pe_strike} "
                f"credit≈{total_credit:.0f} IVR={ivr:.0f} VIX={vix:.1f}"
            ),
            meta={
                "strategy": "short_straddle",
                "ce_strike": ce_strike,
                "pe_strike": pe_strike,
                "total_credit": total_credit,
                "ivr": ivr,
                "legs": [
                    {"type": "CE", "strike": ce_strike, "action": "SELL", "premium": atm_prem},
                    {"type": "PE", "strike": pe_strike, "action": "SELL", "premium": atm_prem},
                ],
            },
        )

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        if not signal.is_actionable:
            return False
        vix = float(market_data.get("vix") or 0)
        if vix > self.VIX_MAX:
            signal.rationale += f" [BLOCKED: VIX={vix:.1f} too high for selling]"
            return False
        return True

    def get_exit_rules(self, position: dict) -> dict:
        entry = float(position.get("entry_price") or 0)
        ltp = float(position.get("current_ltp") or 0)
        if not entry:
            return {}
        # For short options, profit when LTP falls below entry
        pnl_pct = ((entry - ltp) / entry * 100) if entry > 0 else 0
        if pnl_pct >= 30:
            return {"exit_now": True, "exit_reason": "theta_target_30pct"}
        if pnl_pct <= -50:
            return {"exit_now": True, "exit_reason": "short_straddle_sl_50pct"}
        return {}

    @staticmethod
    def _get_ivr(market_data: dict, vix: float) -> float:
        """Get IV rank from market data or approximate from VIX."""
        # From safety_engine if available
        try:
            safety = market_data.get("safety", {})
            if safety and "iv_rank" in safety:
                return float(safety["iv_rank"])
        except Exception:
            pass
        # VIX-based proxy: VIX 12=low(20), VIX 17=avg(50), VIX 25=high(85)
        return max(0, min(100, (vix - 12) / 13 * 65 + 20))
