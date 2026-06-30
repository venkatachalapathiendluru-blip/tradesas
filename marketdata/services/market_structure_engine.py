"""
Market Structure Engine (MSE)

Institutional-grade intraday structure analysis for NIFTY / BANKNIFTY / SENSEX.

Data sources:
  - yfinance 5-min candles with 3-min module-level cache
  - MarketRecord (DB) → Previous Day High / Low / Close
  - Redis mse:or:{index}:{date} → Opening Range (9:15-9:30 AM IST)
  - VPIE (get_vpie_result) → POC / VAH / VAL / HVN
  - Django cache oc:{index} → Current spot price

Scores produced:
  market_structure_score    (0-100) — trend clarity
  institutional_bias_score  (0-100) — smart money directional conviction
  trade_readiness_score     (0-100) — entry quality

Output:
  structure_type  ∈ {BULLISH, BEARISH, RANGE, REVERSAL}
  confidence      ∈ 0-100

Feature flag: settings.MSE_ENABLED (default True)
Zero impact on existing signal engine, CE/PE logic, or API contracts.
"""

from __future__ import annotations

import json
import logging
import time
from datetime import date
from typing import Dict, List, Optional, Tuple

import pytz
from django.conf import settings

from .swing_detector import (
    classify_structure_events,
    compute_institutional_bias_score,
    compute_market_structure_score,
    compute_opening_range,
    compute_trade_readiness_score,
    detect_bear_trap,
    detect_bos,
    detect_bull_trap,
    detect_choch,
    detect_displacement,
    detect_liquidity_sweep,
    detect_swings,
    determine_output,
)

logger = logging.getLogger(__name__)

_IST = pytz.timezone("Asia/Kolkata")

# ─────────────────────────────────────────────────────────────────────────────
# Constants
# ─────────────────────────────────────────────────────────────────────────────

_TICKER_MAP = {
    "NIFTY": "^NSEI",
    "BANKNIFTY": "^NSEBANK",
    "SENSEX": "^BSESN",
}

_CANDLE_TTL = 3 * 60  # 3 minutes between yfinance fetches
_MSE_RESULT_TTL = 3 * 60  # cache full MSE result 3 minutes
_OR_KEY = "mse:or:{index}:{date}"  # Redis key for opening range

# Module-level caches
_CANDLE_CACHE: Dict[str, Tuple[float, object]] = {}
_MSE_CACHE: Dict[str, Tuple[float, Dict]] = {}


def _is_enabled() -> bool:
    return getattr(settings, "MSE_ENABLED", True)


# ─────────────────────────────────────────────────────────────────────────────
# Data fetching helpers
# ─────────────────────────────────────────────────────────────────────────────


def _fetch_intraday_candles(index: str):
    """
    Fetch 5-min OHLCV candles for the given index with a module-level TTL cache.
    Returns a pandas DataFrame or None on failure.
    """
    cache_key = index.upper()
    now = time.time()
    cached = _CANDLE_CACHE.get(cache_key)
    if cached and (now - cached[0]) < _CANDLE_TTL:
        return cached[1]

    ticker = _TICKER_MAP.get(index.upper())
    if not ticker:
        return None

    try:
        import yfinance as yf

        df = yf.download(
            ticker,
            period="1d",
            interval="5m",
            progress=False,
            auto_adjust=True,
            timeout=8,
        )
        if df is None or df.empty:
            return None

        # Flatten possible MultiIndex columns
        if hasattr(df.columns, "nlevels") and df.columns.nlevels > 1:
            try:
                df.columns = df.columns.droplevel(1)
            except Exception:
                pass

        # Normalise column names
        df.columns = [c.lower() for c in df.columns]
        _CANDLE_CACHE[cache_key] = (now, df)
        return df
    except Exception as exc:
        logger.debug("MSE candle fetch failed for %s: %s", index, exc)
        return None


def _get_prev_day_levels(index: str) -> Dict[str, Optional[float]]:
    """PDH, PDL, PDC from the most recent MarketRecord entry."""
    result: Dict[str, Optional[float]] = {"pdh": None, "pdl": None, "pdc": None}
    try:
        from marketdata.models import MarketRecord

        rec = MarketRecord.objects.filter(index__iexact=index).order_by("-date").first()
        if rec:
            result["pdh"] = float(rec.high) if rec.high else None
            result["pdl"] = float(rec.low) if rec.low else None
            result["pdc"] = float(rec.close) if rec.close else None
    except Exception as exc:
        logger.debug("MSE prev-day fetch failed for %s: %s", index, exc)
    return result


def _redis():
    """Return raw Redis connection or None."""
    try:
        from django_redis import get_redis_connection

        return get_redis_connection("default")
    except Exception:
        return None


def get_or_levels(index: str) -> Tuple[Optional[float], Optional[float]]:
    """Retrieve today's opening range (H, L) from Redis."""
    r = _redis()
    if not r:
        return None, None
    try:
        key = _OR_KEY.format(index=index.upper(), date=date.today().isoformat())
        raw = r.get(key)
        if not raw:
            return None, None
        data = json.loads(raw)
        return data.get("high"), data.get("low")
    except Exception:
        return None, None


def store_or_levels(index: str, orh: float, orl: float) -> None:
    """Store today's opening range in Redis (expire 24 h)."""
    r = _redis()
    if not r:
        return
    try:
        key = _OR_KEY.format(index=index.upper(), date=date.today().isoformat())
        data = json.dumps({"high": round(orh, 2), "low": round(orl, 2)})
        r.set(key, data, ex=86_400)
    except Exception as exc:
        logger.debug("MSE OR store failed for %s: %s", index, exc)


def _get_current_spot(index: str) -> Optional[float]:
    """Read current spot price from Django cache (oc:{index} set by optionchain)."""
    try:
        from django.core.cache import cache

        data = cache.get(f"oc:{index.upper()}")
        if data:
            spot = data.get("spot") or data.get("spot_price")
            return float(spot) if spot else None
    except Exception:
        pass
    return None


def _get_vpie_context(index: str) -> Dict:
    """Read VPIE result for POC / VAH / VAL / bias."""
    empty: Dict = {
        "poc": None,
        "vah": None,
        "val": None,
        "hvn": [],
        "lvn": [],
        "bias": "NEUTRAL",
    }
    try:
        if not getattr(settings, "VPIE_ENABLED", True):
            return empty
        from .volume_profile_engine import get_vpie_result

        result = get_vpie_result(index)
        if not result:
            return empty
        return {
            "poc": result.get("poc"),
            "vah": result.get("vah"),
            "val": result.get("val"),
            "hvn": result.get("hvn", []),
            "lvn": result.get("lvn", []),
            "bias": result.get("bias", "NEUTRAL"),
        }
    except Exception as exc:
        logger.debug("MSE VPIE context failed for %s: %s", index, exc)
        return empty


# ─────────────────────────────────────────────────────────────────────────────
# Opening Range capture (called by Celery task during 9:15-9:30 AM)
# ─────────────────────────────────────────────────────────────────────────────


def capture_and_store_opening_range(index: str) -> Optional[Tuple[float, float]]:
    """
    Compute opening range from today's 5-min candles and store in Redis.
    Called by mse_capture_opening_range Celery task every 5 min during 9:15-9:30 AM.
    Returns (orh, orl) or None.
    """
    df = _fetch_intraday_candles(index)
    if df is None or df.empty:
        return None

    import pandas as pd

    highs = df["high"].tolist()
    lows = df["low"].tolist()
    times = [ts.astimezone(_IST) for ts in df.index]

    orh, orl = compute_opening_range(highs, lows, times)
    if orh is None or orl is None:
        return None

    store_or_levels(index, orh, orl)
    return orh, orl


# ─────────────────────────────────────────────────────────────────────────────
# Main engine
# ─────────────────────────────────────────────────────────────────────────────


def run_mse(index: str) -> Dict:
    """
    Run the full Market Structure Engine for one index.
    Returns a dict (never raises — errors produce RANGE/0 fallback).
    """
    idx = index.upper()
    _empty = _empty_result(idx)

    try:
        # ── Candle data ───────────────────────────────────────────────────────
        df = _fetch_intraday_candles(idx)
        if df is None or len(df) < 8:
            return _empty

        opens = [float(v) for v in df["open"].tolist()]
        highs = [float(v) for v in df["high"].tolist()]
        lows = [float(v) for v in df["low"].tolist()]
        closes = [float(v) for v in df["close"].tolist()]
        times = [ts.astimezone(_IST) for ts in df.index]

        current_close = closes[-1]

        # ── Previous day levels ────────────────────────────────────────────────
        pdl_data = _get_prev_day_levels(idx)
        pdh = pdl_data["pdh"]
        pdl = pdl_data["pdl"]
        pdc = pdl_data["pdc"]

        # ── Opening range ─────────────────────────────────────────────────────
        orh, orl = get_or_levels(idx)
        if orh is None:  # not stored yet → compute inline
            orh, orl = compute_opening_range(highs, lows, times)
            if orh:
                store_or_levels(idx, orh, orl)

        orb = bool(orh and current_close > orh)
        orbd = bool(orl and current_close < orl)

        # ── Current spot ──────────────────────────────────────────────────────
        spot = _get_current_spot(idx) or current_close

        # ── VPIE ──────────────────────────────────────────────────────────────
        vpie = _get_vpie_context(idx)

        # ── Swing detection ───────────────────────────────────────────────────
        swing_highs, swing_lows = detect_swings(highs, lows, lookback=3)
        events = classify_structure_events(swing_highs, swing_lows)

        # ── Pattern detection ─────────────────────────────────────────────────
        bos = detect_bos(current_close, swing_highs, swing_lows)
        choch = detect_choch(events, min_trend_swings=2)
        sweep = detect_liquidity_sweep(highs, lows, closes, swing_highs, swing_lows)
        displacement = detect_displacement(opens, highs, lows, closes)
        bull_trap = detect_bull_trap(closes, highs, swing_highs, pdh, orh)
        bear_trap = detect_bear_trap(closes, lows, swing_lows, pdl, orl)

        # ── Scores ────────────────────────────────────────────────────────────
        mss = compute_market_structure_score(
            events, bos, choch, displacement, bull_trap, bear_trap
        )
        ibs = compute_institutional_bias_score(
            events, bos, choch, sweep, displacement, spot, vpie, pdh, pdl
        )
        structure_type, confidence = determine_output(events, bos, choch, mss, ibs)
        trs = compute_trade_readiness_score(
            mss,
            ibs,
            structure_type,
            bos,
            choch,
            bull_trap,
            bear_trap,
            orb,
            orbd,
            vpie,
            spot,
            orh,
            orl,
        )

        # ── Recent events for UI ──────────────────────────────────────────────
        meaningful_events = [e for e in events if e["kind"] not in ("SH", "SL")]
        recent_events = meaningful_events[-8:]

        # ── Swing summary ─────────────────────────────────────────────────────
        last_sh = swing_highs[-1][1] if swing_highs else None
        last_sl = swing_lows[-1][1] if swing_lows else None

        # ── Narrative ─────────────────────────────────────────────────────────
        narrative, drivers = _build_narrative(
            structure_type,
            confidence,
            mss,
            ibs,
            trs,
            bos,
            choch,
            sweep,
            displacement,
            bull_trap,
            bear_trap,
            orb,
            orbd,
            vpie,
            spot,
            pdh,
            pdl,
            pdc,
        )

        return {
            "index": idx,
            "structure_type": structure_type,
            "confidence": confidence,
            # Scores
            "market_structure_score": mss,
            "institutional_bias_score": ibs,
            "trade_readiness_score": trs,
            # Events
            "recent_events": recent_events,
            "total_events": len(meaningful_events),
            # Active patterns
            "bos": bos,
            "choch": choch,
            "liquidity_sweep": sweep,
            "displacement": displacement,
            "bull_trap": bull_trap,
            "bear_trap": bear_trap,
            # Key levels
            "prev_day_high": pdh,
            "prev_day_low": pdl,
            "prev_day_close": pdc,
            "opening_range_high": orh,
            "opening_range_low": orl,
            "orb": orb,
            "orbd": orbd,
            # Swings
            "last_swing_high": last_sh,
            "last_swing_low": last_sl,
            "current_price": round(spot, 2),
            # VPIE
            "vpie": vpie,
            # Narrative
            "narrative": narrative,
            "drivers": drivers,
            # Meta
            "candle_count": len(closes),
            "error": None,
        }

    except Exception as exc:
        logger.warning("MSE run_mse(%s) failed: %s", index, exc, exc_info=True)
        result = _empty.copy()
        result["error"] = str(exc)
        return result


def get_mse_result(index: str) -> Dict:
    """Cached wrapper around run_mse — re-computes every _MSE_RESULT_TTL seconds."""
    if not _is_enabled():
        return _empty_result(index.upper())

    idx = index.upper()
    now = time.time()
    cached = _MSE_CACHE.get(idx)
    if cached and (now - cached[0]) < _MSE_RESULT_TTL:
        return cached[1]

    result = run_mse(idx)
    _MSE_CACHE[idx] = (now, result)
    return result


def invalidate_cache(index: str | None = None) -> None:
    """Clear the in-memory MSE result cache (used by tasks to force refresh)."""
    if index:
        _MSE_CACHE.pop(index.upper(), None)
    else:
        _MSE_CACHE.clear()


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────


def _empty_result(index: str) -> Dict:
    return {
        "index": index,
        "structure_type": "RANGE",
        "confidence": 0,
        "market_structure_score": 0,
        "institutional_bias_score": 50,
        "trade_readiness_score": 0,
        "recent_events": [],
        "total_events": 0,
        "bos": None,
        "choch": None,
        "liquidity_sweep": None,
        "displacement": None,
        "bull_trap": False,
        "bear_trap": False,
        "prev_day_high": None,
        "prev_day_low": None,
        "prev_day_close": None,
        "opening_range_high": None,
        "opening_range_low": None,
        "orb": False,
        "orbd": False,
        "last_swing_high": None,
        "last_swing_low": None,
        "current_price": None,
        "vpie": {
            "poc": None,
            "vah": None,
            "val": None,
            "hvn": [],
            "lvn": [],
            "bias": "NEUTRAL",
        },
        "narrative": "Insufficient data for structure analysis.",
        "drivers": [],
        "candle_count": 0,
        "error": None,
    }


def _build_narrative(
    structure_type,
    confidence,
    mss,
    ibs,
    trs,
    bos,
    choch,
    sweep,
    displacement,
    bull_trap,
    bear_trap,
    orb,
    orbd,
    vpie,
    spot,
    pdh,
    pdl,
    pdc,
) -> Tuple[str, List[str]]:
    drivers: List[str] = []

    # Structure
    if structure_type == "BULLISH":
        narrative = f"Bullish market structure ({confidence}% confidence). Higher highs and higher lows forming."
    elif structure_type == "BEARISH":
        narrative = f"Bearish market structure ({confidence}% confidence). Lower highs and lower lows forming."
    elif structure_type == "REVERSAL":
        direction = choch["direction"] if choch else "UNKNOWN"
        narrative = f"Potential {direction} reversal in progress ({confidence}% confidence). Change of Character detected."
    else:
        narrative = f"Ranging / consolidating ({confidence}% confidence). Await directional resolution."

    # Drivers list
    if bos:
        drivers.append(f"BOS {bos['direction']} at {bos['level']:.0f}")
    if choch:
        drivers.append(f"CHOCH {choch['direction']} — {choch['detail']}")
    if sweep:
        drivers.append(
            f"Liquidity sweep ({sweep['direction']}) at {sweep['swept_level']:.0f} → {sweep['interpretation']}"
        )
    if displacement:
        drivers.append(
            f"Displacement candle ({displacement['direction']}, {displacement['magnitude']}× avg size)"
        )
    if bull_trap:
        drivers.append("Bull trap active — false breakout above resistance")
    if bear_trap:
        drivers.append("Bear trap active — false breakdown below support")
    if orb:
        drivers.append("Opening Range Breakout confirmed (bullish)")
    if orbd:
        drivers.append("Opening Range Breakdown confirmed (bearish)")

    vpie_poc = vpie.get("poc")
    vpie_vah = vpie.get("vah")
    vpie_val = vpie.get("val")
    if vpie_poc and vpie_vah and vpie_val and spot:
        if spot > vpie_vah:
            drivers.append(
                f"Spot {spot:.0f} above VAH {vpie_vah:.0f} (VPIE bullish zone)"
            )
        elif spot < vpie_val:
            drivers.append(
                f"Spot {spot:.0f} below VAL {vpie_val:.0f} (VPIE bearish zone)"
            )
        else:
            drivers.append(
                f"Spot {spot:.0f} inside Value Area ({vpie_val:.0f}–{vpie_vah:.0f})"
            )

    if pdh and spot:
        dist_pct = abs(spot - pdh) / pdh * 100
        if dist_pct <= 0.3:
            drivers.append(f"Approaching PDH {pdh:.0f} (major resistance)")
    if pdl and spot:
        dist_pct = abs(spot - pdl) / pdl * 100
        if dist_pct <= 0.3:
            drivers.append(f"Approaching PDL {pdl:.0f} (major support)")

    return narrative, drivers
