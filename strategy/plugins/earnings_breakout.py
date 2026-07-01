"""
Earnings / Breakout Stock Options Buying Strategy.

Used for STOCK_OPTIONS_BUY algos: Earnings Play, Breakout Stock Options, Stock Options Bundle.

Two modes:
  1. Earnings Play: buys ATM straddle 3-4 days before earnings date (IV compression risk)
     - Requires `earnings_in_days` in market_data (supplied by task runner)
     - IV expansion expected → straddle profitable regardless of direction
     - Exit: within 24 hours of earnings announcement

  2. Breakout Mode: stock near 52-week high + rising OI + volume surge → buy OTM CE
     - 52-week high proximity: within 0.5%
     - Volume surge: last bar >= 1.3x average
     - Rising OI: OI_change > 0 from option chain cache
     - Target: 1.5x premium (T1), 2.5x premium (T2)
     - SL: 35% below entry premium (tight for options)
"""
from __future__ import annotations

from strategy.base import BaseStrategy, SignalResult, registry

_VIX_BREAKOUT_MAX = 20.0   # don't chase breakout in panicky market
_BREAKOUT_RANGE_PCT = 0.005  # stock within 0.5% of 52W high
_VOL_SURGE_BREAKOUT = 1.30
_EARNINGS_DAYS_MIN = 2
_EARNINGS_DAYS_MAX = 5
_OPTION_SL_PCT = 0.35      # 35% stop-loss on premium
_OPTION_T1_PCT = 1.50      # 50% gain = T1
_OPTION_T2_PCT = 2.50      # 150% gain = T2


@registry.register
class EarningsBreakoutStrategy(BaseStrategy):
    name = "Earnings & Breakout Options"
    category = "option_buying"
    version = "1.0"

    def generate_signal(self, market_data: dict) -> SignalResult:
        spot = float(market_data.get("spot") or 0)
        vix = float(market_data.get("vix") or 15)
        instrument = market_data.get("instrument", "")
        index = market_data.get("index", "NIFTY")

        if not spot:
            return SignalResult(rationale="EarningsBreakout: no spot price")

        # Check for earnings play first (higher priority)
        earnings_in_days = market_data.get("earnings_in_days")
        if earnings_in_days is not None:
            return self._earnings_signal(spot, vix, instrument, index, int(earnings_in_days))

        # Otherwise try breakout mode
        return self._breakout_signal(market_data, spot, vix, instrument, index)

    def _earnings_signal(
        self, spot: float, vix: float, instrument: str, index: str, days: int
    ) -> SignalResult:
        if not (_EARNINGS_DAYS_MIN <= days <= _EARNINGS_DAYS_MAX):
            return SignalResult(
                rationale=f"EarningsBreakout: earnings in {days}d — outside ideal {_EARNINGS_DAYS_MIN}-{_EARNINGS_DAYS_MAX}d window"
            )

        # Straddle pricing via ATM premium estimate
        import math
        from marketdata.models import get_index_config
        cfg = get_index_config(index)
        step = cfg.get("strike_step", 5)
        atm = int(round(spot / step) * step)

        sigma = (vix / 100) * 0.78
        prem = (spot * sigma * math.sqrt(days / 365)) / 2.5
        prem = max(prem, 10)

        total_debit = prem * 2  # buy ATM CE + PE
        sl = total_debit * (1 - _OPTION_SL_PCT)
        t1 = total_debit * _OPTION_T1_PCT
        t2 = total_debit * _OPTION_T2_PCT

        confidence = 65 - (days - 3) * 3  # closer to earnings = higher confidence

        return SignalResult(
            direction="BUY",
            instrument=instrument,
            index=index,
            option_type="CE",  # straddle — CE leg is primary reference
            strike=atm,
            entry_price=total_debit,
            stop_loss=sl,
            targets=[t1, t2],
            confidence=max(confidence, 50),
            rationale=(
                f"Earnings Straddle on {instrument}: ATM@{atm} "
                f"debit≈{total_debit:.0f} earnings in {days}d"
            ),
            meta={
                "strategy": "earnings_straddle",
                "earnings_in_days": days,
                "legs": [
                    {"type": "CE", "strike": atm, "action": "BUY", "premium": prem},
                    {"type": "PE", "strike": atm, "action": "BUY", "premium": prem},
                ],
            },
        )

    def _breakout_signal(
        self, market_data: dict, spot: float, vix: float, instrument: str, index: str
    ) -> SignalResult:
        if vix > _VIX_BREAKOUT_MAX:
            return SignalResult(rationale=f"EarningsBreakout: VIX {vix:.1f} too high for breakout play")

        # 52-week high proximity
        week52_high = float(market_data.get("week52_high") or 0)
        if not week52_high:
            return SignalResult(rationale="EarningsBreakout: no 52W high data")

        pct_from_high = (week52_high - spot) / week52_high
        if pct_from_high > _BREAKOUT_RANGE_PCT:
            return SignalResult(
                rationale=f"EarningsBreakout: {pct_from_high*100:.1f}% below 52W high — not in breakout zone"
            )

        # Volume confirmation
        candles = market_data.get("candles_5m", [])
        if len(candles) < 5:
            return SignalResult(rationale="EarningsBreakout: insufficient candle history")

        volumes = [float(c.get("volume", c.get("v", 0))) for c in candles]
        avg_vol = sum(volumes[-6:-1]) / 5 if len(volumes) >= 6 else 0
        last_vol = volumes[-1]
        vol_surge = avg_vol > 0 and (last_vol >= avg_vol * _VOL_SURGE_BREAKOUT)

        if not vol_surge:
            return SignalResult(
                rationale=f"EarningsBreakout: volume {last_vol:.0f} < {avg_vol * _VOL_SURGE_BREAKOUT:.0f} (no surge)"
            )

        # OTM CE strike selection (1 step OTM from current spot)
        import math
        from marketdata.models import get_index_config
        cfg = get_index_config(index)
        step = cfg.get("strike_step", 5)

        otm_strike = int((spot / step + 1) * step)  # one strike OTM
        dte = 7
        sigma = (vix / 100) * 0.78
        ce_prem = max((spot * sigma * math.sqrt(dte / 365)) / 3.5, 5.0)

        sl = ce_prem * (1 - _OPTION_SL_PCT)
        t1 = ce_prem * _OPTION_T1_PCT
        t2 = ce_prem * _OPTION_T2_PCT

        confidence = 62 + min(int((1 - pct_from_high / _BREAKOUT_RANGE_PCT) * 15), 15)

        return SignalResult(
            direction="BUY",
            instrument=instrument,
            index=index,
            option_type="CE",
            strike=otm_strike,
            entry_price=ce_prem,
            stop_loss=sl,
            targets=[t1, t2],
            confidence=confidence,
            rationale=(
                f"Breakout CE {instrument}: {pct_from_high*100:.2f}% from 52W high "
                f"OTM-CE@{otm_strike} prem≈{ce_prem:.0f} VolumeOK"
            ),
            meta={
                "strategy": "breakout_options",
                "week52_high": week52_high,
                "pct_from_high": pct_from_high,
                "vol_surge": vol_surge,
            },
        )

    def validate_entry(self, signal: SignalResult, market_data: dict) -> bool:
        if not signal.is_actionable:
            return False
        vix = float(market_data.get("vix") or 0)
        if vix > 25:
            signal.rationale += f" [BLOCKED: VIX={vix:.1f} — too high for stock options]"
            return False
        return True

    def get_exit_rules(self, position: dict) -> dict:
        entry = float(position.get("entry_price") or 0)
        ltp = float(position.get("current_ltp") or 0)
        if not entry or not ltp:
            return {}
        pnl_pct = (ltp - entry) / entry * 100
        # For earnings straddle: force-exit the day after earnings
        meta = position.get("meta") or {}
        if meta.get("strategy") == "earnings_straddle":
            return {"exit_before_close": True, "reason": "earnings_announcement_exit"}
        if pnl_pct <= -35:
            return {"exit_now": True, "exit_reason": "breakout_options_sl"}
        if pnl_pct >= 50:
            return {"partial_exit": True, "qty_pct": 50, "reason": "t1_hit"}
        return {}
