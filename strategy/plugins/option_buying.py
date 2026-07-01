"""
Option Buying Strategy — wraps the existing master signal engine.

This plugin makes the platform's primary signal engine (accounts/signal_engine_v2
→ master_signal_engine) available as a first-class BaseStrategy plugin so the
algo engine can call it through the unified interface.

It does NOT duplicate the engine — it delegates entirely to the existing
`run_master_engine()` call and translates the result into a SignalResult.
"""
from __future__ import annotations

from strategy.base import BaseStrategy, SignalResult, registry


@registry.register
class OptionBuyingStrategy(BaseStrategy):
    name = "Option Buying (Master Engine)"
    category = "option_buying"
    version = "2.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        index = market_data.get("index", "NIFTY")
        # Use the cached signal from Redis rather than re-running the engine
        try:
            from django.core.cache import cache
            data = cache.get(f"signal_unified_{index}") or {}
        except Exception:
            data = {}

        signal = data.get("signal") or {}
        direction = signal.get("direction", "WAIT")
        confidence = int(signal.get("confidence_score") or 0)
        grade = signal.get("quality_grade", "D")
        strike = int(signal.get("strike") or 0)
        entry_lo = float(signal.get("entry_lo") or 0)
        entry_hi = float(signal.get("entry_hi") or 0)
        stop_loss = float(signal.get("stop_loss") or 0)
        target1 = float(signal.get("target1") or 0)
        target2 = float(signal.get("target2") or 0)

        if direction == "WAIT" or confidence < 40:
            return SignalResult(
                rationale=f"Master engine: {direction} (conf={confidence}, grade={grade})"
            )

        opt_type = "CE" if direction == "CE" else "PE"
        buy_dir = "BUY"
        entry_mid = (entry_lo + entry_hi) / 2 if entry_lo and entry_hi else entry_lo

        targets = [t for t in [target1, target2] if t > 0]
        return SignalResult(
            direction=buy_dir,
            index=index,
            option_type=opt_type,
            strike=strike,
            entry_price=entry_mid,
            stop_loss=stop_loss,
            targets=targets,
            confidence=confidence,
            rationale=f"Master engine: {direction} grade={grade} conf={confidence}",
            meta={"grade": grade, "entry_lo": entry_lo, "entry_hi": entry_hi},
        )

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        if not signal.is_actionable:
            return False
        grade = signal.meta.get("grade", "D")
        # Require at least grade C for live execution
        if grade not in ("A+", "A", "B", "C"):
            signal.rationale += f" [BLOCKED: grade {grade} < C]"
            return False
        return True

    def get_exit_rules(self, position: dict) -> dict:
        entry = float(position.get("entry_price") or 0)
        ltp = float(position.get("current_ltp") or 0)
        if entry <= 0:
            return {}
        pnl_pct = (ltp - entry) / entry * 100
        # Trail to cost after 35% gain (T1)
        if pnl_pct >= 35 and not position.get("half_exited"):
            return {"sl_price": entry * 1.05, "exit_reason": "trail_to_cost_after_t1"}
        # Hard stop at -25%
        if pnl_pct <= -25:
            return {"exit_now": True, "exit_reason": "hard_sl_25pct"}
        return {}
