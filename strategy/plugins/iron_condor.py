"""
Iron Condor Strategy (4-leg premium selling).

Used for: Nifty Iron Condor, BankNifty Iron Condor, Iron Condor Bundle algos.

Structure (all options on same expiry):
  Leg 1: SELL OTM Call  @ spot × 1.01  (collect premium)
  Leg 2: BUY  OTM Call  @ spot × 1.015 (limit loss cap)
  Leg 3: SELL OTM Put   @ spot × 0.99  (collect premium)
  Leg 4: BUY  OTM Put   @ spot × 0.985 (limit loss cap)

Net credit = (CE_sell - CE_buy) + (PE_sell - PE_buy)
Max profit  = net_credit  (if spot stays between sold strikes at expiry)
Max loss    = wing_width - net_credit  (if spot moves far out of range)

Entry conditions:
  - IVR 35–70 (need some IV to collect meaningful premium; not too high = gap risk)
  - VIX 12–20
  - PCR near 1.0 (range-bound sentiment; |PCR - 1.0| < 0.35)
  - Time: 10:00–12:00 (after morning volatility settles)
  - DTE 3–14 (not too close to expiry for gamma risk)

Exit:
  - Take profit at 40% of max credit
  - Stop loss if position value exceeds 1.5× credit (net credit becomes debit)
  - Force close 1 day before expiry
"""
from __future__ import annotations

import math

from strategy.base import BaseStrategy, SignalResult, registry

_VIX_MIN = 12.0
_VIX_MAX = 20.0
_IVR_MIN = 35.0
_IVR_MAX = 70.0
_PCR_RANGE = 0.35       # |PCR - 1.0| must be < this
_CE_SELL_OTM = 0.010    # 1.0% OTM call sell
_CE_BUY_OTM  = 0.015    # 1.5% OTM call buy (wing)
_PE_SELL_OTM = 0.010    # 1.0% OTM put sell
_PE_BUY_OTM  = 0.015    # 1.5% OTM put buy (wing)
_DTE_MIN = 3
_DTE_MAX = 14


@registry.register
class IronCondorStrategy(BaseStrategy):
    name = "Iron Condor"
    category = "option_selling"
    version = "1.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        spot = float(market_data.get("spot") or 0)
        vix  = float(market_data.get("vix")  or 15)
        index = market_data.get("index", "NIFTY")
        atm  = int(market_data.get("atm") or spot)
        pcr  = float(market_data.get("pcr") or 1.0)
        dte  = int(market_data.get("dte") or 7)

        if not spot:
            return SignalResult(rationale="IronCondor: no spot")

        # Gate 1: VIX range
        if not (_VIX_MIN <= vix <= _VIX_MAX):
            return SignalResult(
                rationale=f"IronCondor: VIX {vix:.1f} outside [{_VIX_MIN},{_VIX_MAX}]"
            )

        # Gate 2: IVR check
        ivr = _vix_to_ivr(vix)
        if not (_IVR_MIN <= ivr <= _IVR_MAX):
            return SignalResult(
                rationale=f"IronCondor: IVR {ivr:.0f} outside [{_IVR_MIN},{_IVR_MAX}]"
            )

        # Gate 3: PCR range-bound
        if abs(pcr - 1.0) > _PCR_RANGE:
            return SignalResult(
                rationale=f"IronCondor: PCR {pcr:.2f} shows directional bias — avoid condor"
            )

        # Gate 4: DTE
        if not (_DTE_MIN <= dte <= _DTE_MAX):
            return SignalResult(
                rationale=f"IronCondor: DTE {dte} outside ideal [{_DTE_MIN},{_DTE_MAX}] window"
            )

        # Gate 5: Time (after 10 AM)
        import pytz
        from django.utils import timezone
        now = timezone.now().astimezone(pytz.timezone("Asia/Kolkata"))
        if not (10 <= now.hour < 12):
            return SignalResult(rationale="IronCondor: outside time window (10:00–12:00)")

        # Compute strikes (rounded to nearest step)
        from marketdata.models import get_index_config
        cfg  = get_index_config(index)
        step = cfg.get("strike_step", 50)

        ce_sell_strike = _round_step(spot * (1 + _CE_SELL_OTM), step)
        ce_buy_strike  = _round_step(spot * (1 + _CE_BUY_OTM),  step)
        pe_sell_strike = _round_step(spot * (1 - _PE_SELL_OTM), step)
        pe_buy_strike  = _round_step(spot * (1 - _PE_BUY_OTM),  step)

        # BS premium for each leg
        sigma = (vix / 100) * 0.78
        t = dte / 365

        ce_sell_prem = max(_bs_call(spot, ce_sell_strike, t, sigma), 5.0)
        ce_buy_prem  = max(_bs_call(spot, ce_buy_strike,  t, sigma), 1.0)
        pe_sell_prem = max(_bs_put( spot, pe_sell_strike, t, sigma), 5.0)
        pe_buy_prem  = max(_bs_put( spot, pe_buy_strike,  t, sigma), 1.0)

        net_credit   = (ce_sell_prem - ce_buy_prem) + (pe_sell_prem - pe_buy_prem)
        wing_width   = (ce_buy_strike - ce_sell_strike)  # same for both sides
        max_loss     = wing_width - net_credit
        take_profit  = net_credit * 0.60   # keep 60% of credit
        sl_credit    = net_credit * 1.50   # exit if position loses 50% of credit (net debit)

        if net_credit <= 0:
            return SignalResult(rationale="IronCondor: negative net credit — skip")

        confidence = 55 + min(int((ivr - _IVR_MIN) / 3), 20)  # 55–75

        return SignalResult(
            direction="SELL",     # net premium SELL position
            index=index,
            option_type="CE",     # primary leg reference
            strike=ce_sell_strike,
            entry_price=net_credit,
            stop_loss=sl_credit,
            targets=[take_profit],
            confidence=confidence,
            rationale=(
                f"Iron Condor {index}: "
                f"CE {ce_sell_strike}/{ce_buy_strike} | PE {pe_sell_strike}/{pe_buy_strike} | "
                f"credit={net_credit:.1f} max_loss={max_loss:.1f} IVR={ivr:.0f} VIX={vix:.1f}"
            ),
            meta={
                "strategy": "iron_condor",
                "ce_sell": ce_sell_strike, "ce_buy": ce_buy_strike,
                "pe_sell": pe_sell_strike, "pe_buy": pe_buy_strike,
                "net_credit": net_credit,
                "max_loss": max_loss,
                "wing_width": wing_width,
                "ivr": ivr,
                "dte": dte,
                "legs": [
                    {"type": "CE", "strike": ce_sell_strike, "action": "SELL", "premium": ce_sell_prem},
                    {"type": "CE", "strike": ce_buy_strike,  "action": "BUY",  "premium": ce_buy_prem},
                    {"type": "PE", "strike": pe_sell_strike, "action": "SELL", "premium": pe_sell_prem},
                    {"type": "PE", "strike": pe_buy_strike,  "action": "BUY",  "premium": pe_buy_prem},
                ],
            },
        )

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        if not signal.is_actionable:
            return False
        vix = float(market_data.get("vix") or 0)
        if vix > _VIX_MAX:
            signal.rationale += f" [BLOCKED: VIX={vix:.1f} too high]"
            return False
        return True

    def get_exit_rules(self, position: dict) -> dict:
        entry = float(position.get("entry_price") or 0)
        ltp   = float(position.get("current_ltp") or 0)
        if not entry or not ltp:
            return {}
        # For short premium: profit when current_ltp (remaining credit) < target
        remaining_credit = ltp
        target = entry * 0.40   # exit when 60% of credit decayed
        sl_val = entry * 1.50
        if remaining_credit <= target:
            return {"exit_now": True, "exit_reason": "condor_profit_60pct"}
        if remaining_credit >= sl_val:
            return {"exit_now": True, "exit_reason": "condor_sl_loss"}
        return {}


# ─────────────────── helpers ────────────────────────────────────────────────

def _bs_call(S: float, K: float, t: float, sigma: float) -> float:
    if t <= 0:
        return max(S - K, 0)
    d1 = (math.log(S / K) + 0.5 * sigma ** 2 * t) / (sigma * math.sqrt(t))
    d2 = d1 - sigma * math.sqrt(t)
    return S * _N(d1) - K * _N(d2)


def _bs_put(S: float, K: float, t: float, sigma: float) -> float:
    if t <= 0:
        return max(K - S, 0)
    d1 = (math.log(S / K) + 0.5 * sigma ** 2 * t) / (sigma * math.sqrt(t))
    d2 = d1 - sigma * math.sqrt(t)
    return K * _N(-d2) - S * _N(-d1)


def _N(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def _vix_to_ivr(vix: float) -> float:
    return max(0.0, min(100.0, (vix - 12) / 13 * 65 + 20))


def _round_step(price: float, step: int) -> int:
    return int(round(price / step) * step)
