"""
Trade Readiness Engine — orchestrator.

Reads from VPIE, MSE, and IDE (all already cached) and passes raw values
to the pure scoring functions in trade_readiness_scoring.py.

Result dict keys:
  index, score, category, direction, risk_level,
  explanation, drivers, component_details,
  entry_zone (dict|None), invalidation_price (float|None),
  vix, pcr, oi_buildup, momentum_pct,
  mse_structure, mse_mss, mse_trs, mse_ibs,
  vpie_vah, vpie_poc, vpie_val,
  ide_score, current_price,
  category_color, error, cached_at
"""

from __future__ import annotations

import logging
import time
from typing import Dict, Optional, Tuple

logger = logging.getLogger(__name__)

_TRE_RESULT_TTL = 2 * 60  # 2-minute cache
_TRE_CACHE: Dict[str, Tuple[float, Dict]] = {}

_VALID_INDICES = ("NIFTY", "BANKNIFTY", "SENSEX")

_EMPTY_RESULT = {
    "score": 50,
    "category": "Watch",
    "direction": "RANGE",
    "risk_level": "High",
    "explanation": "Engine error — data unavailable.",
    "drivers": [],
    "component_details": [],
    "entry_zone": None,
    "invalidation_price": None,
    "vix": 0.0,
    "pcr": 0.0,
    "oi_buildup": "UNCHANGED",
    "momentum_pct": 0.0,
    "mse_structure": "RANGE",
    "mse_mss": 50,
    "mse_trs": 50,
    "mse_ibs": 50,
    "vpie_vah": None,
    "vpie_poc": None,
    "vpie_val": None,
    "ide_score": 50,
    "current_price": 0.0,
    "category_color": "#6366F1",
    "error": None,
}


# ─────────────────────────────────────────────────────────────────────────────
# Data readers (all fail-open)
# ─────────────────────────────────────────────────────────────────────────────


def _read_vix() -> float:
    try:
        from marketdata.models_indicators import VIXIndicator

        row = VIXIndicator.objects.order_by("-date").first()
        return float(row.vix_value) if row else 0.0
    except Exception:
        return 0.0


def _read_mse(index: str) -> dict:
    try:
        from marketdata.services.market_structure_engine import get_mse_result

        return get_mse_result(index)
    except Exception as e:
        logger.debug("TRE: MSE read failed for %s: %s", index, e)
        return {}


def _read_vpie(index: str) -> dict:
    try:
        from marketdata.services.volume_profile_engine import get_vpie_result

        return get_vpie_result(index)
    except Exception as e:
        logger.debug("TRE: VPIE read failed for %s: %s", index, e)
        return {}


def _read_ide(index: str) -> dict:
    try:
        from marketdata.services.institutional_data_engine import get_ide_result

        return get_ide_result(index)
    except Exception as e:
        logger.debug("TRE: IDE read failed for %s: %s", index, e)
        return {}


# ─────────────────────────────────────────────────────────────────────────────
# Core engine
# ─────────────────────────────────────────────────────────────────────────────


def run_tre(index: str) -> dict:
    """
    Compute the Trade Readiness Score for the given index.
    Never raises — returns a safe default on any exception.
    """
    from marketdata.services.trade_readiness_scoring import (
        determine_direction,
        compute_trade_readiness,
        compute_entry_zone,
        compute_invalidation_level,
        build_explanation,
        get_category_color,
    )

    try:
        index = index.upper()

        # ── Read from each sub-engine ──────────────────────────────────────
        vix = _read_vix()
        mse = _read_mse(index)
        vpie = _read_vpie(index)
        ide = _read_ide(index)

        # ── Extract MSE fields ─────────────────────────────────────────────
        mse_structure = mse.get("structure_type", "RANGE")
        mse_mss = int(mse.get("market_structure_score", 50))
        mse_trs = int(mse.get("trade_readiness_score", 50))
        mse_ibs = int(mse.get("institutional_bias_score", 50))
        has_bos = bool(mse.get("bos"))
        has_choch = bool(mse.get("choch"))
        bull_trap = bool(mse.get("bull_trap", False))
        bear_trap = bool(mse.get("bear_trap", False))
        current_price = float(mse.get("current_price") or 0)
        prev_close = float(mse.get("prev_day_close") or 0)
        prev_high = mse.get("prev_day_high")
        prev_low = mse.get("prev_day_low")
        swing_high = mse.get("last_swing_high")
        swing_low = mse.get("last_swing_low")

        # ── Extract VPIE fields ────────────────────────────────────────────
        vpie_vah = vpie.get("vah") or None
        vpie_poc = vpie.get("poc") or None
        vpie_val = vpie.get("val") or None

        # Fill current_price from VPIE if MSE didn't provide it
        if current_price <= 0 and vpie.get("current_price"):
            current_price = float(vpie["current_price"])

        # ── Extract IDE fields ─────────────────────────────────────────────
        ide_score = int(ide.get("score", 50))
        oi_buildup = ide.get("oi_buildup", "UNCHANGED")
        pcr = float((ide.get("pcr") or {}).get("weekly") or 0)

        # ── Momentum from prev close ───────────────────────────────────────
        momentum_pct = 0.0
        if prev_close > 0 and current_price > 0:
            momentum_pct = (current_price - prev_close) / prev_close * 100

        # ── Active trap flag (either direction blocks entry) ───────────────
        has_trap = bull_trap or bear_trap

        # ── Determine dominant direction ───────────────────────────────────
        direction = determine_direction(mse_structure, mse_ibs, ide_score)

        # ── Score all pillars ──────────────────────────────────────────────
        score, category, risk_level, _, drivers, component_details = (
            compute_trade_readiness(
                vix=vix,
                pcr=pcr,
                oi_buildup=oi_buildup,
                mss=mse_mss,
                trs=mse_trs,
                ibs=mse_ibs,
                has_bos=has_bos,
                has_choch=has_choch,
                has_trap=has_trap,
                current_price=current_price,
                vah=vpie_vah,
                poc=vpie_poc,
                val=vpie_val,
                ide_score=ide_score,
                price_change_pct=momentum_pct,
                direction=direction,
            )
        )

        # ── Structural levels ──────────────────────────────────────────────
        entry_zone = compute_entry_zone(
            direction=direction,
            current_price=current_price,
            vah=vpie_vah,
            poc=vpie_poc,
            val=vpie_val,
            last_swing_high=swing_high,
            last_swing_low=swing_low,
        )

        invalidation_price = compute_invalidation_level(
            direction=direction,
            current_price=current_price,
            last_swing_high=swing_high,
            last_swing_low=swing_low,
            prev_day_high=prev_high,
            prev_day_low=prev_low,
            vah=vpie_vah,
            val=vpie_val,
        )

        # ── Explanation ────────────────────────────────────────────────────
        explanation = build_explanation(
            score=score,
            category=category,
            direction=direction,
            risk_level=risk_level,
            component_details=component_details,
            invalidation_price=invalidation_price,
            entry_zone=entry_zone,
            current_price=current_price,
        )

        entry_zone_dict = None
        if entry_zone:
            entry_zone_dict = {
                "low": entry_zone[0],
                "high": entry_zone[1],
                "label": (
                    f"Buy CE when spot in [{entry_zone[0]:,.0f} – {entry_zone[1]:,.0f}]"
                    if direction == "BULLISH"
                    else (
                        f"Buy PE when spot in [{entry_zone[0]:,.0f} – {entry_zone[1]:,.0f}]"
                        if direction == "BEARISH"
                        else f"Spot range [{entry_zone[0]:,.0f} – {entry_zone[1]:,.0f}]"
                    )
                ),
            }

        category_color = get_category_color(category)

        # Convert component_details to JSON-serialisable form
        comp_list = [
            {"pillar": n, "score": s, "max": mx, "detail": d}
            for n, s, mx, d in component_details
        ]

        return {
            "index": index,
            "score": score,
            "category": category,
            "direction": direction,
            "risk_level": risk_level,
            "explanation": explanation,
            "drivers": drivers,
            "component_details": comp_list,
            "entry_zone": entry_zone_dict,
            "invalidation_price": invalidation_price,
            "vix": vix,
            "pcr": pcr,
            "oi_buildup": oi_buildup,
            "momentum_pct": round(momentum_pct, 2),
            "mse_structure": mse_structure,
            "mse_mss": mse_mss,
            "mse_trs": mse_trs,
            "mse_ibs": mse_ibs,
            "vpie_vah": vpie_vah,
            "vpie_poc": vpie_poc,
            "vpie_val": vpie_val,
            "ide_score": ide_score,
            "current_price": current_price,
            "category_color": category_color,
            "error": None,
            "cached_at": time.time(),
        }

    except Exception as exc:
        logger.warning("TRE run_tre(%s) failed: %s", index, exc)
        result = dict(_EMPTY_RESULT)
        result["index"] = index
        result["error"] = str(exc)
        return result


def get_tre_result(index: str) -> dict:
    """Cached wrapper — 2-minute TTL."""
    idx = index.upper()
    now = time.time()
    if idx in _TRE_CACHE:
        ts, cached = _TRE_CACHE[idx]
        if now - ts < _TRE_RESULT_TTL:
            return cached
    result = run_tre(idx)
    _TRE_CACHE[idx] = (now, result)
    return result


def invalidate_cache(index: Optional[str] = None) -> None:
    if index:
        _TRE_CACHE.pop(index.upper(), None)
    else:
        _TRE_CACHE.clear()
