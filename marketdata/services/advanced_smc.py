"""
Advanced Smart Money Concepts (SMC) Detection

Extends the existing Market Structure Engine with:
  - Breaker Blocks (Order Block that failed → flipped to opposite polarity)
  - Mitigation Blocks (unfilled imbalance zones that price returns to)
  - Fair Value Gaps / Inverse Fair Value Gaps (IFVG)
  - Supply & Demand Zones (volume-confirmed)
  - Premium / Discount Zones (relative to range equilibrium)

Usage:
    from marketdata.services.advanced_smc import run_advanced_smc
    result = run_advanced_smc("NIFTY", candles_df)

    from marketdata.services.advanced_smc import get_advanced_smc_cached
    result = get_advanced_smc_cached("NIFTY")   # Redis-backed, 10-min TTL
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field, asdict
from typing import List, Optional

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

_MIN_BARS = 20


# ── Data classes ──────────────────────────────────────────────────────────────

@dataclass
class Zone:
    """A rectangular price zone with metadata."""
    type: str           # "BULLISH_OB" | "BEARISH_OB" | "BREAKER_BULL" | "BREAKER_BEAR" | "MITIGATION" | "FVG" | "IFVG" | "SUPPLY" | "DEMAND"
    top: float
    bottom: float
    date: str           # date of formation
    strength: int       # 1–3 (3 = strongest)
    mitigated: bool = False
    description: str = ""

    @property
    def midpoint(self) -> float:
        return (self.top + self.bottom) / 2

    @property
    def height(self) -> float:
        return self.top - self.bottom


@dataclass
class SMCResult:
    breaker_blocks: List[Zone] = field(default_factory=list)
    mitigation_blocks: List[Zone] = field(default_factory=list)
    fvg_zones: List[Zone] = field(default_factory=list)
    ifvg_zones: List[Zone] = field(default_factory=list)
    supply_zones: List[Zone] = field(default_factory=list)
    demand_zones: List[Zone] = field(default_factory=list)
    premium_zone: Optional[dict] = None
    discount_zone: Optional[dict] = None
    equilibrium: float = 0.0
    nearest_demand: Optional[Zone] = None
    nearest_supply: Optional[Zone] = None
    bias: str = "NEUTRAL"        # BULLISH | BEARISH | NEUTRAL
    confidence: int = 0
    trading_signal: str = "WAIT"
    notes: List[str] = field(default_factory=list)


# ── Helpers ───────────────────────────────────────────────────────────────────

def _date_str(idx) -> str:
    try:
        return str(idx.date()) if hasattr(idx, "date") else str(idx)
    except Exception:
        return str(idx)


def _atr_series(df: pd.DataFrame, period: int = 14) -> pd.Series:
    hl = df["high"] - df["low"]
    hc = (df["high"] - df["close"].shift()).abs()
    lc = (df["low"] - df["close"].shift()).abs()
    return pd.concat([hl, hc, lc], axis=1).max(axis=1).rolling(period).mean()


# ── Order Block detection ─────────────────────────────────────────────────────

def _detect_order_blocks(df: pd.DataFrame, lookback: int = 50) -> List[Zone]:
    """
    Detect bullish and bearish order blocks.

    Bullish OB: last bearish candle before a strong bullish impulse
    Bearish OB: last bullish candle before a strong bearish impulse
    """
    zones: List[Zone] = []
    atr = _atr_series(df, 14)
    df = df.iloc[-lookback:]

    for i in range(2, len(df) - 1):
        cur = df.iloc[i]
        nxt = df.iloc[i + 1]
        prev = df.iloc[i - 1]
        cur_atr = atr.iloc[df.index.get_loc(cur.name)] if cur.name in atr.index else atr.mean()

        # Bullish OB: bearish candle followed by strong up-move
        if cur["close"] < cur["open"]:  # bearish candle
            impulse_up = nxt["close"] - cur["open"]
            if impulse_up > cur_atr * 1.0:
                zones.append(Zone(
                    type="BULLISH_OB",
                    top=cur["open"],
                    bottom=cur["low"],
                    date=_date_str(cur.name),
                    strength=min(3, int(impulse_up / cur_atr)),
                    description="Bullish Order Block — institutional buying area",
                ))

        # Bearish OB: bullish candle followed by strong down-move
        if cur["close"] > cur["open"]:  # bullish candle
            impulse_dn = cur["open"] - nxt["close"]
            if impulse_dn > cur_atr * 1.0:
                zones.append(Zone(
                    type="BEARISH_OB",
                    top=cur["high"],
                    bottom=cur["close"],
                    date=_date_str(cur.name),
                    strength=min(3, int(impulse_dn / cur_atr)),
                    description="Bearish Order Block — institutional selling area",
                ))

    return zones


# ── Breaker Blocks ────────────────────────────────────────────────────────────

def _detect_breaker_blocks(df: pd.DataFrame, order_blocks: List[Zone]) -> List[Zone]:
    """
    Breaker Block: Order Block that price has passed THROUGH (failed OB).
    When price mitigates and passes through the OB zone, it flips polarity.
    A failed Bullish OB becomes a Bearish Breaker, and vice versa.
    """
    breakers: List[Zone] = []
    last_close = df["close"].iloc[-1]

    for ob in order_blocks:
        top, bot = ob.top, ob.bottom

        if ob.type == "BULLISH_OB":
            # Price traded down through the bullish OB = it failed = now bearish breaker
            lows_through_ob = df["low"]
            if (lows_through_ob < bot).any():
                breakers.append(Zone(
                    type="BREAKER_BEAR",
                    top=top,
                    bottom=bot,
                    date=ob.date,
                    strength=ob.strength,
                    description="Bearish Breaker Block (failed Bullish OB) — expect resistance",
                ))

        elif ob.type == "BEARISH_OB":
            # Price traded up through the bearish OB = it failed = now bullish breaker
            highs_through_ob = df["high"]
            if (highs_through_ob > top).any():
                breakers.append(Zone(
                    type="BREAKER_BULL",
                    top=top,
                    bottom=bot,
                    date=ob.date,
                    strength=ob.strength,
                    description="Bullish Breaker Block (failed Bearish OB) — expect support",
                ))

    return breakers


# ── Mitigation Blocks ─────────────────────────────────────────────────────────

def _detect_mitigation_blocks(df: pd.DataFrame) -> List[Zone]:
    """
    Mitigation Block: an imbalance zone created by a strong candle that price
    hasn't returned to fill yet. When price returns to it, order flow gets mitigated.
    Similar to FVG but specifically tied to a strong directional candle.
    """
    zones: List[Zone] = []
    atr = _atr_series(df, 14)

    for i in range(1, len(df) - 1):
        cur = df.iloc[i]
        prev = df.iloc[i - 1]
        nxt = df.iloc[i + 1]
        cur_atr = atr.iloc[i] if i < len(atr) else atr.mean()
        if pd.isna(cur_atr) or cur_atr == 0:
            continue

        bar_range = cur["high"] - cur["low"]
        is_strong = bar_range > cur_atr * 1.5

        if is_strong and cur["close"] > cur["open"]:
            # Bullish mitigation block: the body of this strong up candle
            zones.append(Zone(
                type="MITIGATION",
                top=cur["close"],
                bottom=cur["open"],
                date=_date_str(cur.name),
                strength=min(3, int(bar_range / cur_atr)),
                description="Bullish Mitigation Block — strong demand candle body",
            ))
        elif is_strong and cur["close"] < cur["open"]:
            # Bearish mitigation block
            zones.append(Zone(
                type="MITIGATION",
                top=cur["open"],
                bottom=cur["close"],
                date=_date_str(cur.name),
                strength=min(3, int(bar_range / cur_atr)),
                description="Bearish Mitigation Block — strong supply candle body",
            ))

    # Mark zones price has already revisited
    for zone in zones:
        zone_candles_after = df[df.index > zone.date]
        if zone_candles_after.empty:
            continue
        revisited = (
            (zone_candles_after["low"] <= zone.top) &
            (zone_candles_after["high"] >= zone.bottom)
        ).any()
        zone.mitigated = revisited

    return [z for z in zones if not z.mitigated]


# ── Fair Value Gaps ───────────────────────────────────────────────────────────

def _detect_fvg(df: pd.DataFrame, min_size_atr_mult: float = 0.3) -> List[Zone]:
    """
    Fair Value Gap (FVG): 3-candle pattern where candle i+2's high is below
    candle i's low (bearish) or candle i+2's low is above candle i's high (bullish).
    Price tends to 'fill the gap' when it returns.
    """
    zones: List[Zone] = []
    atr = _atr_series(df, 14)

    for i in range(len(df) - 2):
        c1 = df.iloc[i]
        c3 = df.iloc[i + 2]
        cur_atr = atr.iloc[i + 1] if (i + 1) < len(atr) else atr.mean()
        if pd.isna(cur_atr) or cur_atr == 0:
            continue

        # Bullish FVG: gap between C1's high and C3's low
        if c3["low"] > c1["high"]:
            gap = c3["low"] - c1["high"]
            if gap >= cur_atr * min_size_atr_mult:
                zones.append(Zone(
                    type="FVG",
                    top=c3["low"],
                    bottom=c1["high"],
                    date=_date_str(df.index[i]),
                    strength=min(3, int(gap / cur_atr * 2)),
                    description=f"Bullish FVG — gap ₹{gap:.0f}; expect fill",
                ))

        # Bearish FVG: gap between C3's high and C1's low
        if c1["low"] > c3["high"]:
            gap = c1["low"] - c3["high"]
            if gap >= cur_atr * min_size_atr_mult:
                zones.append(Zone(
                    type="FVG",
                    top=c1["low"],
                    bottom=c3["high"],
                    date=_date_str(df.index[i]),
                    strength=min(3, int(gap / cur_atr * 2)),
                    description=f"Bearish FVG — gap ₹{gap:.0f}; expect fill",
                ))

    # Remove already-filled gaps
    result = []
    for zone in zones:
        later = df[df.index > zone.date]
        if later.empty:
            result.append(zone)
            continue
        filled = ((later["low"] <= zone.top) & (later["high"] >= zone.bottom)).any()
        if not filled:
            result.append(zone)

    return result


def _detect_ifvg(df: pd.DataFrame, fvg_zones: List[Zone]) -> List[Zone]:
    """
    Inverse Fair Value Gap (IFVG): when price fills a FVG and the filled zone
    then becomes a zone of the opposite type (support becomes resistance or vice versa).
    """
    ifvg_zones: List[Zone] = []
    last_close = df["close"].iloc[-1] if len(df) > 0 else 0

    for fvg in fvg_zones:
        # An IFVG forms when price interacts with the FVG zone
        # We find all FVGs that were originally gaps but got tested
        later = df[df.index > fvg.date]
        if later.empty:
            continue
        tested = ((later["low"] <= fvg.top) & (later["high"] >= fvg.bottom)).any()
        if tested:
            # FVG was tested — it may flip to IFVG
            # If original FVG was bullish (gap up), tested IFVG becomes bearish resistance
            new_type = "IFVG"
            ifvg_zones.append(Zone(
                type=new_type,
                top=fvg.top,
                bottom=fvg.bottom,
                date=fvg.date,
                strength=max(1, fvg.strength - 1),
                description=f"Inverse FVG — previously filled gap, now acts as opposing zone",
            ))

    return ifvg_zones


# ── Supply & Demand Zones ─────────────────────────────────────────────────────

def _detect_supply_demand(df: pd.DataFrame, lookback: int = 60) -> tuple:
    """
    Supply Zone: area where price dropped sharply after consolidation (sellers dominated).
    Demand Zone: area where price rallied sharply after consolidation (buyers dominated).
    Uses volume confirmation — high-volume origin = stronger zone.
    """
    supply: List[Zone] = []
    demand: List[Zone] = []
    df = df.iloc[-lookback:]
    atr = _atr_series(df, 14)
    avg_vol = df["volume"].rolling(20).mean()

    for i in range(3, len(df) - 2):
        cur = df.iloc[i]
        nxt = df.iloc[i + 1]
        cur_atr = atr.iloc[i] if i < len(atr) else atr.mean()
        vol_avg = avg_vol.iloc[i] if i < len(avg_vol) else df["volume"].mean()
        if pd.isna(cur_atr) or cur_atr == 0:
            continue

        # Look for a base (consolidation) followed by a strong impulse
        base = df.iloc[max(0, i-3):i]
        base_range = base["high"].max() - base["low"].min()

        # Demand zone: base + strong up-impulse
        if nxt["close"] - nxt["open"] > cur_atr * 1.2 and base_range < cur_atr * 0.8:
            vol_strength = min(3, int(cur["volume"] / (vol_avg + 1e-9)))
            demand.append(Zone(
                type="DEMAND",
                top=base["high"].max(),
                bottom=base["low"].min(),
                date=_date_str(cur.name),
                strength=max(1, vol_strength),
                description="Demand Zone — institutional buying base",
            ))

        # Supply zone: base + strong down-impulse
        if nxt["open"] - nxt["close"] > cur_atr * 1.2 and base_range < cur_atr * 0.8:
            vol_strength = min(3, int(cur["volume"] / (vol_avg + 1e-9)))
            supply.append(Zone(
                type="SUPPLY",
                top=base["high"].max(),
                bottom=base["low"].min(),
                date=_date_str(cur.name),
                strength=max(1, vol_strength),
                description="Supply Zone — institutional selling base",
            ))

    # Keep only unmitigated zones (price hasn't fully traded through them)
    last_close = df["close"].iloc[-1]

    def unmitigated(zones, side):
        result = []
        for z in zones:
            later = df[df.index > z.date]
            if later.empty:
                result.append(z)
                continue
            if side == "demand":
                # Mitigated if price traded below bottom
                mitigated = (later["close"] < z.bottom).any()
            else:
                mitigated = (later["close"] > z.top).any()
            if not mitigated:
                result.append(z)
        return result

    return unmitigated(supply, "supply"), unmitigated(demand, "demand")


# ── Premium / Discount ────────────────────────────────────────────────────────

def _compute_premium_discount(df: pd.DataFrame, lookback: int = 60) -> dict:
    """
    Premium = above 50% of the most recent significant swing range.
    Discount = below 50%.
    Equilibrium = the 50% level itself (best area to enter in Discount for longs).
    """
    recent = df.iloc[-lookback:]
    swing_high = recent["high"].max()
    swing_low = recent["low"].min()
    equilibrium = (swing_high + swing_low) / 2
    last_close = df["close"].iloc[-1]
    range_size = swing_high - swing_low

    pct_from_eq = (last_close - equilibrium) / (range_size / 2 + 1e-9) * 100

    return {
        "swing_high": round(swing_high, 2),
        "swing_low": round(swing_low, 2),
        "equilibrium": round(equilibrium, 2),
        "premium_start": round(equilibrium, 2),
        "discount_end": round(equilibrium, 2),
        "current_close": round(last_close, 2),
        "pct_from_equilibrium": round(pct_from_eq, 1),
        "zone": "PREMIUM" if last_close > equilibrium else "DISCOUNT",
        "ideal_ce_entry": last_close < equilibrium,   # buy CE in Discount
        "ideal_pe_entry": last_close > equilibrium,   # buy PE in Premium
    }


# ── Public API ────────────────────────────────────────────────────────────────

def run_advanced_smc(index: str, df: pd.DataFrame) -> SMCResult:
    """
    Run the full advanced SMC detection pipeline.

    Parameters:
        index: "NIFTY" | "SENSEX" | "BANKNIFTY"
        df:    DataFrame with [open, high, low, close, volume], DatetimeIndex

    Returns: SMCResult dataclass
    """
    result = SMCResult()

    if df is None or len(df) < _MIN_BARS:
        result.notes.append(f"Need ≥{_MIN_BARS} bars for SMC analysis")
        return result

    try:
        df = df.copy()
        for col in ["open", "high", "low", "close", "volume"]:
            df[col] = pd.to_numeric(df[col], errors="coerce")
        df = df.dropna(subset=["open", "high", "low", "close", "volume"])

        # 1. Detect raw order blocks
        obs = _detect_order_blocks(df)

        # 2. Breaker blocks (failed OBs)
        result.breaker_blocks = _detect_breaker_blocks(df, obs)

        # 3. Mitigation blocks
        result.mitigation_blocks = _detect_mitigation_blocks(df)

        # 4. FVG and IFVG
        result.fvg_zones = _detect_fvg(df)
        result.ifvg_zones = _detect_ifvg(df, result.fvg_zones)

        # 5. Supply & Demand
        result.supply_zones, result.demand_zones = _detect_supply_demand(df)

        # 6. Premium / Discount
        pd_info = _compute_premium_discount(df)
        result.premium_zone = {"top": pd_info["swing_high"], "bottom": pd_info["equilibrium"]}
        result.discount_zone = {"top": pd_info["equilibrium"], "bottom": pd_info["swing_low"]}
        result.equilibrium = pd_info["equilibrium"]

        # 7. Nearest zones to current price
        last_close = df["close"].iloc[-1]

        demand_above_discount = [z for z in result.demand_zones if z.top < last_close]
        supply_above_price = [z for z in result.supply_zones if z.bottom > last_close]

        if demand_above_discount:
            result.nearest_demand = min(demand_above_discount, key=lambda z: abs(z.midpoint - last_close))
        if supply_above_price:
            result.nearest_supply = min(supply_above_price, key=lambda z: abs(z.midpoint - last_close))

        # 8. Bias & signal
        bull_signals = len([b for b in result.breaker_blocks if b.type == "BREAKER_BULL"])
        bear_signals = len([b for b in result.breaker_blocks if b.type == "BREAKER_BEAR"])
        bull_signals += len(result.demand_zones)
        bear_signals += len(result.supply_zones)

        if pd_info["ideal_ce_entry"] and bull_signals > bear_signals:
            result.bias = "BULLISH"
            result.trading_signal = "BUY_CALL"
            result.confidence = min(40 + bull_signals * 8, 80)
        elif pd_info["ideal_pe_entry"] and bear_signals > bull_signals:
            result.bias = "BEARISH"
            result.trading_signal = "BUY_PUT"
            result.confidence = min(40 + bear_signals * 8, 80)
        else:
            result.bias = "NEUTRAL"
            result.trading_signal = "WAIT"
            result.confidence = 40

        # 9. Notes
        if result.nearest_demand:
            result.notes.append(
                f"Nearest Demand Zone: ₹{result.nearest_demand.bottom:.0f}–{result.nearest_demand.top:.0f} "
                f"(strength {result.nearest_demand.strength}/3)"
            )
        if result.nearest_supply:
            result.notes.append(
                f"Nearest Supply Zone: ₹{result.nearest_supply.bottom:.0f}–{result.nearest_supply.top:.0f} "
                f"(strength {result.nearest_supply.strength}/3)"
            )
        result.notes.append(
            f"Price in {pd_info['zone']} — "
            f"{'ideal for CE entry' if pd_info['ideal_ce_entry'] else 'ideal for PE entry'} "
            f"(equilibrium: ₹{result.equilibrium:.0f})"
        )
        if result.breaker_blocks:
            result.notes.append(f"{len(result.breaker_blocks)} Breaker Block(s) active")
        if result.fvg_zones:
            result.notes.append(f"{len(result.fvg_zones)} unfilled FVG(s)")

    except Exception as e:
        logger.warning("Advanced SMC error for %s: %s", index, e)
        result.notes.append(f"Detection error: {e}")

    return result


def get_advanced_smc_cached(index: str) -> dict:
    """Return cached SMC result or compute fresh (10-min TTL)."""
    from django.core.cache import cache
    cache_key = f"adv_smc:{index.upper()}"
    cached = cache.get(cache_key)
    if cached:
        return cached

    try:
        import yfinance as yf
        ticker_map = {"NIFTY": "^NSEI", "SENSEX": "^BSESN", "BANKNIFTY": "^NSEBANK"}
        ticker = ticker_map.get(index.upper(), "^NSEI")
        df = yf.download(ticker, period="3mo", interval="1d", progress=False, auto_adjust=True)
        if df.empty:
            return {}
        df.columns = [c.lower() for c in df.columns]
        df = df.rename(columns={"adj close": "close"})
        df = df[["open", "high", "low", "close", "volume"]]
        smc = run_advanced_smc(index, df)
        # Convert dataclasses to dict for JSON serialization
        result = {
            "breaker_blocks": [asdict(z) for z in smc.breaker_blocks],
            "mitigation_blocks": [asdict(z) for z in smc.mitigation_blocks],
            "fvg_zones": [asdict(z) for z in smc.fvg_zones],
            "ifvg_zones": [asdict(z) for z in smc.ifvg_zones],
            "supply_zones": [asdict(z) for z in smc.supply_zones],
            "demand_zones": [asdict(z) for z in smc.demand_zones],
            "premium_zone": smc.premium_zone,
            "discount_zone": smc.discount_zone,
            "equilibrium": smc.equilibrium,
            "nearest_demand": asdict(smc.nearest_demand) if smc.nearest_demand else None,
            "nearest_supply": asdict(smc.nearest_supply) if smc.nearest_supply else None,
            "bias": smc.bias,
            "confidence": smc.confidence,
            "trading_signal": smc.trading_signal,
            "notes": smc.notes,
        }
        cache.set(cache_key, result, timeout=600)
        return result
    except Exception as e:
        logger.warning("Advanced SMC cache fetch error: %s", e)
        return {}
