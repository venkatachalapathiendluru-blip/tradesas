"""
GET /api/v2/safety/
GET /api/v2/safety/{index}

Computes live safety score from option chain cache — no DB needed.
Same logic as marketdata.api_views._compute_live_safety() but in pure Python.
"""

import time
from datetime import datetime
from fastapi import APIRouter
from fastapi_app.deps import get_cache
from fastapi_app.schemas import SafetyResponse, SafetyScore
from optionchain import vix as _vixmod

router = APIRouter(prefix="/api/v2", tags=["safety"])

INDICES = ["NIFTY", "SENSEX", "BANKNIFTY"]


def _compute(index: str) -> SafetyScore | None:
    data = get_cache(index)
    if not data:
        return None

    vix = float(data.get("vix") or 0)
    _vix_status = _vixmod.status_of(data)      # score maths unchanged; only the TEXT depends on it
    pcr = float(data.get("pcr") or 1.0)
    sig = data.get("signal") or {}
    confidence = int(sig.get("confidence") or 0)
    direction = sig.get("direction", "WAIT")
    spot = float(data.get("spot") or 0)
    ce_wall = float(data.get("ce_wall") or (spot * 1.015))
    pe_wall = float(data.get("pe_wall") or (spot * 0.985))

    # VIX score — sweet spot 14-22
    if 14 <= vix <= 22:
        vix_score = 80
    elif 11 <= vix < 14:
        vix_score = 50  # IV crush risk
    elif 22 < vix <= 28:
        vix_score = 60
    elif vix > 28:
        vix_score = 30
    else:
        vix_score = 40

    # PCR score — balanced 0.8-1.3
    if 0.8 <= pcr <= 1.3:
        pcr_score = 75
    elif 0.6 <= pcr < 0.8:
        pcr_score = 55
    elif 1.3 < pcr <= 1.6:
        pcr_score = 55
    elif pcr > 1.6:
        pcr_score = 35
    else:
        pcr_score = 40

    # OI wall room score
    ce_dist = ((ce_wall - spot) / spot * 100) if spot else 1.5
    pe_dist = ((spot - pe_wall) / spot * 100) if spot else 1.5
    wall_room = min(ce_dist, pe_dist)
    oi_score = min(85, int(wall_room * 25))

    structure_score = confidence
    atr_score = min(85, int(vix * 4)) if vix > 10 else 30

    overall = int(
        atr_score * 0.20
        + vix_score * 0.25
        + pcr_score * 0.20
        + oi_score * 0.20
        + structure_score * 0.15
    )

    if overall >= 65 and direction in ("CE", "PE"):
        verdict = "SAFE_CALL" if direction == "CE" else "SAFE_PUT"
        suggested = (
            "BUY CALLS — conditions favorable"
            if direction == "CE"
            else "BUY PUTS — conditions favorable"
        )
    elif overall >= 50:
        verdict = "NEUTRAL"
        suggested = "WAIT — mixed signals, reduce size"
    else:
        verdict = "UNSAFE_RANGEBOUND"
        suggested = "AVOID — unfavorable conditions"

    positives, negatives = [], []
    if _vix_status != _vixmod.AVAILABLE:
        negatives.append(f"VIX {_vix_status} — not evaluated on a current reading")
    elif vix_score >= 70:
        positives.append(f"VIX {vix:.1f} in sweet spot (14-22)")
    else:
        negatives.append(f"VIX {vix:.1f} outside optimal range")
    if pcr_score >= 70:
        positives.append(f"PCR {pcr:.2f} balanced (0.8-1.3)")
    elif pcr_score < 50:
        negatives.append(f"PCR {pcr:.2f} extreme — caution")
    if wall_room >= 2:
        positives.append(f"OI walls give {wall_room:.1f}% breathing room")
    else:
        negatives.append(f"OI walls tight — only {wall_room:.1f}% room")
    if confidence >= 70:
        positives.append(f"Signal confidence HIGH ({confidence}%)")
    elif confidence < 50:
        negatives.append(f"Signal confidence LOW ({confidence}%)")

    return SafetyScore(
        index=index,
        overall_score=overall,
        atr_score=atr_score,
        vix_score=vix_score,
        oi_score=oi_score,
        iv_score=pcr_score,
        structure_score=structure_score,
        verdict=verdict,
        risk_level="LOW" if overall >= 65 else ("MEDIUM" if overall >= 50 else "HIGH"),
        suggested_side=suggested,
        reasoning=f"VIX={_vixmod.format_value(vix, _vix_status, 1)}, PCR={pcr:.2f}, Conf={confidence}%, Dir={direction}",
        positive_factors=positives,
        negative_factors=negatives,
    )


@router.get("/safety", response_model=SafetyResponse)
@router.get("/safety/", response_model=SafetyResponse)
async def all_safety():
    scores = [s for idx in INDICES if (s := _compute(idx)) is not None]
    return SafetyResponse(scores=scores, ts=datetime.now().strftime("%H:%M:%S"))


@router.get("/safety/{index}", response_model=SafetyScore)
async def index_safety(index: str):
    index = index.upper()
    score = _compute(index)
    if score is None:
        from fastapi import HTTPException

        raise HTTPException(404, f"No cache data for {index}")
    return score
