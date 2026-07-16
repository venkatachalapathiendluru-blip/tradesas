"""
Market Analyst AI — orchestrator.

Flow:
  1. Collect data from MSE, IDE, VPIE, TRE (all pre-cached)
  2. Build structured context string
  3. Call Claude API (claude-haiku-4-5-20251001) → parse JSON response
  4. On any failure → rule-based fallback (build_fallback_analysis)
  5. Cache result for ANALYST_CACHE_TTL seconds

Result dict keys:
  index, generated_at, used_llm,
  bull_case, bear_case, most_likely_scenario,
  risk_factors, analyst_verdict, confidence,
  direction, tre_score, tre_category, risk_level,
  data_snapshot (raw numbers), error
"""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime
from typing import Dict, Optional, Tuple

import pytz

logger = logging.getLogger(__name__)

_IST = pytz.timezone("Asia/Kolkata")
_ANALYST_CACHE_TTL = 10 * 60  # 10-minute cache (LLM is expensive)
_ANALYST_CACHE: Dict[str, Tuple[float, Dict]] = {}

_VALID_INDICES = ("NIFTY", "BANKNIFTY", "SENSEX")
_DEFAULT_MODEL = "claude-haiku-4-5-20251001"

_EMPTY: Dict = {
    "index": "NIFTY",
    "generated_at": "",
    "used_llm": False,
    "bull_case": "Insufficient data for analysis.",
    "bear_case": "Insufficient data for analysis.",
    "most_likely_scenario": "Data unavailable — retry later.",
    "risk_factors": ["Data collection error — check server logs."],
    "analyst_verdict": "Analysis unavailable.",
    "confidence": "Low",
    "direction": "RANGE",
    "tre_score": 50,
    "tre_category": "Watch",
    "risk_level": "High",
    "data_snapshot": {},
    "error": None,
}


# ─────────────────────────────────────────────────────────────────────────────
# Data Collection
# ─────────────────────────────────────────────────────────────────────────────


def _collect(index: str) -> dict:
    """
    Read MSE, IDE, VPIE, TRE results (all cached, no heavy computation here)
    and flatten into a single data dict for the prompt builder.
    """
    from marketdata.services.market_structure_engine import get_mse_result
    from marketdata.services.institutional_data_engine import get_ide_result
    from marketdata.services.volume_profile_engine import get_vpie_result
    from marketdata.tre_engine import get_tre_result
    from marketdata.models_indicators import VIXIndicator

    mse = {}
    ide = {}
    vpie = {}
    tre = {}
    try:
        mse = get_mse_result(index)
    except Exception as e:
        logger.debug("analyst: MSE failed %s", e)
    try:
        ide = get_ide_result(index)
    except Exception as e:
        logger.debug("analyst: IDE failed %s", e)
    try:
        vpie = get_vpie_result(index)
    except Exception as e:
        logger.debug("analyst: VPIE failed %s", e)
    try:
        tre = get_tre_result(index)
    except Exception as e:
        logger.debug("analyst: TRE failed %s", e)

    vix = 0.0
    try:
        row = VIXIndicator.objects.order_by("-date").first()
        if row:
            vix = float(row.vix_value)
    except Exception:
        pass

    # FII participant breakdown
    fii_net = 0
    fii_r = None
    participants = ide.get("participant_table") or []
    for row in participants:
        if row.get("participant") == "FII":
            fii_net = row.get("net", 0)
            try:
                l = row.get("fut_idx_long", 0)
                s = row.get("fut_idx_short", 1)
                fii_r = round(l / max(s, 1), 2)
            except Exception:
                pass
            break

    # MSE structural events
    bos = mse.get("bos")
    choch = mse.get("choch")
    sweep = mse.get("liquidity_sweep")
    disp = mse.get("displacement")

    # OI buildup label from IDE
    oi_buildup = ide.get("oi_buildup", "UNCHANGED")
    from marketdata.services.institutional_scoring import OI_BUILDUP_LABELS

    oi_lbl = OI_BUILDUP_LABELS.get(oi_buildup, oi_buildup.replace("_", " ").title())

    current_price = float(mse.get("current_price") or vpie.get("current_price") or 0)
    prev_close = float(mse.get("prev_day_close") or 0)
    momentum_pct = 0.0
    if prev_close > 0 and current_price > 0:
        momentum_pct = round((current_price - prev_close) / prev_close * 100, 2)

    ide_drivers = ide.get("drivers") or []
    entry_zone = tre.get("entry_zone")
    if isinstance(entry_zone, dict):
        pass  # keep as-is
    elif entry_zone is None:
        entry_zone = None

    return {
        "index": index,
        "current_price": current_price,
        "pdc": prev_close,
        "momentum_pct": momentum_pct,
        "vix": vix,
        "pcr": float((ide.get("pcr") or {}).get("weekly") or 0),
        "oi_buildup": oi_buildup,
        "oi_buildup_label": oi_lbl,
        # MSE
        "mse_structure": mse.get("structure_type", "RANGE"),
        "mse_confidence": mse.get("confidence", 50),
        "mse_mss": mse.get("market_structure_score", 50),
        "mse_trs": mse.get("trade_readiness_score", 50),
        "mse_ibs": mse.get("institutional_bias_score", 50),
        "has_bos": bool(bos),
        "bos_direction": (bos or {}).get("direction", ""),
        "has_choch": bool(choch),
        "has_sweep": bool(sweep),
        "sweep_direction": (sweep or {}).get("direction", ""),
        "has_displacement": bool(disp),
        "displacement_direction": (disp or {}).get("direction", ""),
        "bull_trap": bool(mse.get("bull_trap", False)),
        "bear_trap": bool(mse.get("bear_trap", False)),
        "orb": bool(mse.get("orb", False)),
        "orbd": bool(mse.get("orbd", False)),
        "pdh": mse.get("prev_day_high"),
        "pdl": mse.get("prev_day_low"),
        "orh": mse.get("opening_range_high"),
        "orl": mse.get("opening_range_low"),
        "swing_high": mse.get("last_swing_high"),
        "swing_low": mse.get("last_swing_low"),
        # VPIE
        "vpie_vah": vpie.get("vah"),
        "vpie_poc": vpie.get("poc"),
        "vpie_val": vpie.get("val"),
        # IDE
        "ide_sentiment": ide.get("sentiment", "Neutral"),
        "ide_score": int(ide.get("score") or 50),
        "fii_long_short_ratio": fii_r,
        "fii_net": fii_net,
        "ide_drivers": ide_drivers,
        # TRE
        "tre_score": int(tre.get("score") or 50),
        "tre_category": tre.get("category", "Watch"),
        "direction": tre.get("direction", "RANGE"),
        "risk_level": tre.get("risk_level", "High"),
        "entry_zone": entry_zone,
        "invalidation_price": tre.get("invalidation_price"),
    }


# ─────────────────────────────────────────────────────────────────────────────
# LLM Call
# ─────────────────────────────────────────────────────────────────────────────


def _call_llm(system: str, user: str) -> dict:
    """
    Call the Claude API and parse JSON response.
    Raises on any failure so caller can fall back gracefully.
    """
    from django.conf import settings as dj_settings
    from marketdata.services.market_analyst_prompts import parse_llm_response

    api_key = getattr(dj_settings, "ANTHROPIC_API_KEY", "") or ""
    if not api_key:
        raise RuntimeError("ANTHROPIC_API_KEY not configured")

    try:
        import anthropic
    except ImportError:
        raise RuntimeError("anthropic package not installed (pip install anthropic)")

    model = getattr(dj_settings, "ANALYST_MODEL", _DEFAULT_MODEL)
    client = anthropic.Anthropic(api_key=api_key, timeout=15.0)

    message = client.messages.create(
        model=model,
        max_tokens=600,
        system=system,
        messages=[{"role": "user", "content": user}],
    )
    raw_text = message.content[0].text if message.content else ""
    return parse_llm_response(raw_text)


# ─────────────────────────────────────────────────────────────────────────────
# Core Engine
# ─────────────────────────────────────────────────────────────────────────────


def run_analyst(index: str) -> dict:
    """
    Run the Market Analyst AI for the given index.
    Never raises — falls back to rule-based analysis on any error.
    """
    from marketdata.services.market_analyst_prompts import (
        build_system_prompt,
        build_market_context,
        build_user_prompt,
        build_fallback_analysis,
    )

    try:
        index = index.upper()
        data = _collect(index)

        context = build_market_context(data)
        system_msg = build_system_prompt()
        user_msg = build_user_prompt(context, index)

        used_llm = False
        llm_error = None
        try:
            analysis = _call_llm(system_msg, user_msg)
            used_llm = True
        except Exception as e:
            llm_error = str(e)
            logger.debug("analyst: LLM call failed (%s), using fallback", e)
            analysis = build_fallback_analysis(data)

        now_ist = datetime.now(_IST).strftime("%Y-%m-%d %H:%M IST")

        return {
            "index": index,
            "generated_at": now_ist,
            "used_llm": used_llm,
            "bull_case": analysis["bull_case"],
            "bear_case": analysis["bear_case"],
            "most_likely_scenario": analysis["most_likely_scenario"],
            "risk_factors": analysis["risk_factors"],
            "analyst_verdict": analysis["analyst_verdict"],
            "confidence": analysis["confidence"],
            # TRE summary for card display
            "direction": data["direction"],
            "tre_score": data["tre_score"],
            "tre_category": data["tre_category"],
            "risk_level": data["risk_level"],
            "entry_zone": data.get("entry_zone"),
            "invalidation_price": data.get("invalidation_price"),
            "data_snapshot": {
                "price": data.get("current_price"),
                "vix": data.get("vix"),
                "pcr": data.get("pcr"),
                "oi_buildup": data.get("oi_buildup_label"),
                "ide_sentiment": data.get("ide_sentiment"),
                "mse_structure": data.get("mse_structure"),
                "context_text": context,
            },
            "error": llm_error if not used_llm else None,
        }

    except Exception as exc:
        logger.warning("analyst: run_analyst(%s) failed: %s", index, exc)
        result = dict(_EMPTY)
        result.update({"index": index, "error": str(exc)})
        return result


def get_analyst_result(index: str, force_refresh: bool = False) -> dict:
    """10-minute cached wrapper."""
    idx = index.upper()
    now = time.time()
    if not force_refresh and idx in _ANALYST_CACHE:
        ts, cached = _ANALYST_CACHE[idx]
        if now - ts < _ANALYST_CACHE_TTL:
            return cached
    result = run_analyst(idx)
    _ANALYST_CACHE[idx] = (now, result)
    return result


def invalidate_cache(index: Optional[str] = None) -> None:
    if index:
        _ANALYST_CACHE.pop(index.upper(), None)
    else:
        _ANALYST_CACHE.clear()
