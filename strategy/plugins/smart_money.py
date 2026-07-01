"""
Smart Money Concept (SMC) Strategy.

Uses signals from:
  - Market Structure Engine (BOS, CHoCH, HH/HL/LH/LL)
  - Advanced SMC (Order Blocks, FVG, Premium/Discount zones)
  - Wyckoff Engine (Spring, SOS, UTAD)

BUY signal: bullish BOS/CHoCH + demand OB in discount zone + Spring/SOS
SELL signal: bearish BOS/CHoCH + supply OB in premium zone + UTAD/UT

Confidence is built from the count of confluences (1–5 factors).
"""
from __future__ import annotations

from strategy.base import BaseStrategy, SignalResult, registry


@registry.register
class SmartMoneyStrategy(BaseStrategy):
    name = "Smart Money (SMC)"
    category = "smart_money"
    version = "1.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        mse = market_data.get("mse", {})
        smc = market_data.get("smc", {})
        wyckoff = market_data.get("wyckoff", {})
        spot = float(market_data.get("spot") or 0)
        index = market_data.get("index", "NIFTY")
        atm = int(market_data.get("atm") or spot)

        if not spot:
            return SignalResult(rationale="SMC: no spot price")

        bias = mse.get("bias", "NEUTRAL")
        bos = mse.get("latest_bos")
        choch = mse.get("latest_choch")
        pd_zone = smc.get("premium_discount", {})
        demand_obs = smc.get("demand_zones", [])
        supply_obs = smc.get("supply_zones", [])
        wyckoff_phase = wyckoff.get("phase", "")
        wyckoff_signal = wyckoff.get("signal", "")

        # Count bullish confluences
        bull_score = 0
        bear_score = 0
        rationale_parts = []

        if bias == "BULLISH":
            bull_score += 1
            rationale_parts.append("bullish MSB")
        elif bias == "BEARISH":
            bear_score += 1
            rationale_parts.append("bearish MSB")

        if bos and bos.get("direction") == "BULLISH":
            bull_score += 1
            rationale_parts.append("BOS UP")
        elif bos and bos.get("direction") == "BEARISH":
            bear_score += 1
            rationale_parts.append("BOS DOWN")

        if choch and choch.get("direction") == "BULLISH":
            bull_score += 2
            rationale_parts.append("CHoCH bullish")
        elif choch and choch.get("direction") == "BEARISH":
            bear_score += 2
            rationale_parts.append("CHoCH bearish")

        # Check if spot is in discount (bullish) or premium (bearish) zone
        in_discount = pd_zone.get("zone") == "discount"
        in_premium = pd_zone.get("zone") == "premium"
        if in_discount:
            bull_score += 1
            rationale_parts.append("discount zone")
        if in_premium:
            bear_score += 1
            rationale_parts.append("premium zone")

        # Wyckoff Spring/SOS is bullish; UTAD/UT is bearish
        if wyckoff_signal in ("Spring", "SOS", "LPS"):
            bull_score += 1
            rationale_parts.append(f"Wyckoff {wyckoff_signal}")
        if wyckoff_signal in ("UTAD", "UT", "SOW"):
            bear_score += 1
            rationale_parts.append(f"Wyckoff {wyckoff_signal}")

        max_score = 5
        rationale = " | ".join(rationale_parts) if rationale_parts else "no confluences"

        if bull_score >= 3 and bull_score > bear_score:
            confidence = min(40 + bull_score * 12, 90)
            nearest_demand = min(demand_obs, key=lambda z: abs(z.get("bottom", spot) - spot), default=None)
            sl = nearest_demand["bottom"] * 0.998 if nearest_demand else spot * 0.992
            t1 = spot * 1.012
            t2 = spot * 1.025
            return SignalResult(
                direction="BUY",
                index=index,
                option_type="CE",
                strike=atm,
                stop_loss=sl,
                targets=[t1, t2],
                confidence=confidence,
                rationale=f"SMC BUY ({bull_score}/{max_score}): {rationale}",
                meta={"bull_score": bull_score, "bear_score": bear_score, "wyckoff_phase": wyckoff_phase},
            )

        if bear_score >= 3 and bear_score > bull_score:
            confidence = min(40 + bear_score * 12, 90)
            nearest_supply = min(supply_obs, key=lambda z: abs(z.get("top", spot) - spot), default=None)
            sl = nearest_supply["top"] * 1.002 if nearest_supply else spot * 1.008
            t1 = spot * 0.988
            t2 = spot * 0.975
            return SignalResult(
                direction="SELL",
                index=index,
                option_type="PE",
                strike=atm,
                stop_loss=sl,
                targets=[t1, t2],
                confidence=confidence,
                rationale=f"SMC SELL ({bear_score}/{max_score}): {rationale}",
                meta={"bull_score": bull_score, "bear_score": bear_score, "wyckoff_phase": wyckoff_phase},
            )

        return SignalResult(
            confidence=max(bull_score, bear_score) * 10,
            rationale=f"SMC WAIT (bull={bull_score} bear={bear_score}): {rationale}",
        )

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        if not signal.is_actionable:
            return False
        # Require at least 3 of 5 SMC confluences
        bull = signal.meta.get("bull_score", 0)
        bear = signal.meta.get("bear_score", 0)
        score = bull if signal.direction == "BUY" else bear
        if score < 3:
            signal.rationale += f" [BLOCKED: only {score}/5 confluences]"
            return False
        return True

    def get_exit_rules(self, position: dict) -> dict:
        entry = float(position.get("entry_price") or 0)
        ltp = float(position.get("current_ltp") or 0)
        if not entry:
            return {}
        pnl_pct = (ltp - entry) / entry * 100
        if pnl_pct >= 30 and not position.get("half_exited"):
            return {"sl_price": entry * 1.05, "exit_reason": "smc_trail_cost"}
        return {}
