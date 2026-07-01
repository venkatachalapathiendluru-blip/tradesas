"""
Wyckoff Strategy Plugin.

Reads cached output from `marketdata/services/wyckoff_engine.py` (Redis key
`wyckoff:{INDEX}`, TTL 15 min) and translates it into a `SignalResult`.

Signal logic:
  BUY  — Phase C/D ACCUMULATION + latest event is Spring | SOS | LPS
          AND confidence >= 60
  SELL — Phase C/D DISTRIBUTION + latest event is UT | UTAD | SOW
          AND confidence >= 60
  WAIT — everything else

SL: 1.5% below spot (accumulation) or above spot (distribution)
T1: 1.2× SL distance, T2: 2.5× SL distance (Wyckoff targets wide)
"""
from __future__ import annotations

from strategy.base import BaseStrategy, SignalResult, registry

_BUY_EVENTS  = {"spring", "sos", "lps"}
_SELL_EVENTS = {"ut", "utad", "sow"}
_MIN_CONFIDENCE = 60


@registry.register
class WyckoffStrategy(BaseStrategy):
    name = "Wyckoff"
    category = "wyckoff"
    version = "1.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        index = market_data.get("index", "NIFTY")
        spot  = float(market_data.get("spot") or 0)
        atm   = int(market_data.get("atm") or spot)

        # Use pre-cached result; fall back to fresh compute only if necessary
        wyckoff = market_data.get("wyckoff") or {}
        if not wyckoff:
            try:
                from marketdata.services.wyckoff_engine import get_wyckoff_cached
                wyckoff = get_wyckoff_cached(index)
            except Exception:
                return SignalResult(rationale="Wyckoff: engine unavailable")

        phase      = wyckoff.get("phase", "UNKNOWN")
        bias       = wyckoff.get("bias", "NEUTRAL")
        confidence = int(wyckoff.get("confidence") or 0)
        latest_ev  = wyckoff.get("latest_event") or {}
        event_type = (latest_ev.get("type") or "").lower()
        notes      = wyckoff.get("notes") or []

        if not spot:
            return SignalResult(rationale="Wyckoff: no spot price")

        rationale_base = (
            f"Phase={phase} bias={bias} conf={confidence} "
            f"latest={event_type or 'none'}"
        )

        # BUY signal: accumulation phase, bullish event
        if (
            bias == "ACCUMULATION"
            and phase in ("C", "D", "E")
            and event_type in _BUY_EVENTS
            and confidence >= _MIN_CONFIDENCE
        ):
            sl    = spot * 0.985               # 1.5% below
            range_ = spot - sl
            t1    = spot + range_ * 1.2
            t2    = spot + range_ * 2.5
            return SignalResult(
                direction="BUY",
                index=index,
                option_type="CE",
                strike=atm,
                stop_loss=sl,
                targets=[t1, t2],
                confidence=min(confidence, 90),
                rationale=f"Wyckoff BUY: {rationale_base}",
                meta={"phase": phase, "bias": bias, "event": event_type, "notes": notes},
            )

        # SELL signal: distribution phase, bearish event
        if (
            bias == "DISTRIBUTION"
            and phase in ("C", "D", "E")
            and event_type in _SELL_EVENTS
            and confidence >= _MIN_CONFIDENCE
        ):
            sl    = spot * 1.015               # 1.5% above
            range_ = sl - spot
            t1    = spot - range_ * 1.2
            t2    = spot - range_ * 2.5
            return SignalResult(
                direction="SELL",
                index=index,
                option_type="PE",
                strike=atm,
                stop_loss=sl,
                targets=[t1, t2],
                confidence=min(confidence, 90),
                rationale=f"Wyckoff SELL: {rationale_base}",
                meta={"phase": phase, "bias": bias, "event": event_type, "notes": notes},
            )

        return SignalResult(
            confidence=confidence // 2,
            rationale=f"Wyckoff WAIT: {rationale_base}",
            meta={"phase": phase, "bias": bias},
        )

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        if not signal.is_actionable:
            return False
        vix = float(market_data.get("vix") or 0)
        if vix > 28:
            signal.rationale += f" [BLOCKED: VIX={vix:.1f} > 28 — Wyckoff unreliable in panic]"
            return False
        return True

    def get_exit_rules(self, position: dict) -> dict:
        entry = float(position.get("entry_price") or 0)
        ltp   = float(position.get("current_ltp") or 0)
        if not entry:
            return {}
        pnl_pct = (ltp - entry) / entry * 100
        # Wyckoff targets are wide; trail to cost+5% after 25% gain
        if pnl_pct >= 25 and not position.get("half_exited"):
            return {"sl_price": entry * 1.05, "exit_reason": "wyckoff_trail_cost"}
        return {}
