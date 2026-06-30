"""
Option Buyer Signal Composer — combines 5 intraday conditions into one signal.

CE BUY setup (all 5 must align):
  1. Spot > VWAP          → intraday bias bullish
  2. CVD rising + net > 0 → buy aggression dominant
  3. CE buy imbalances    → buyers hitting ask on CE strikes (footprint orange)
  4. CE OI increasing     → market maker call writing (momentum confirmation)
  5. Spot > POC           → above volume-weighted centre = bullish

PE BUY setup (all 5 must align):
  1. Spot < VWAP          → intraday bias bearish
  2. CVD falling + net < 0→ sell aggression dominant
  3. PE buy imbalances    → buyers hitting PE ask (bearish pressure)
  4. PE OI increasing     → put writing = put buyers have support
  5. Spot < POC           → below volume centre = bearish

Score ≥ 4 → HIGH confidence trade
Score = 3 → MEDIUM confidence (wait for one more confirmation)
Score ≤ 2 → WAIT — no edge

Exit rules (always show):
  • Book 50% at T1 (35% above entry)
  • Trail SL to entry after T1
  • Exit ALL by 2:30 PM (never hold into last 30 min)
  • Max 25% loss on premium (SL = entry × 0.75)
"""

from __future__ import annotations

import logging
from typing import Dict, List

logger = logging.getLogger(__name__)

INDEX_STEP = {"NIFTY": 50, "BANKNIFTY": 100, "SENSEX": 100}


def score_ce_buy(
    spot: float,
    vwap: float,
    poc: float,
    cvd: Dict,
    footprint: Dict,
    oi_flow: Dict,
) -> Dict:
    """
    Score CE buy conditions. Returns {score, conditions, max_score=5}
    """
    conditions: List[Dict] = []

    # 1. Spot vs VWAP
    if vwap and spot:
        above_vwap = spot > vwap
        conditions.append(
            {
                "name": "Price > VWAP",
                "met": above_vwap,
                "detail": f"Spot {spot:.0f} {'>' if above_vwap else '<'} VWAP {vwap:.0f}",
                "weight": 1,
            }
        )
    else:
        conditions.append(
            {
                "name": "Price > VWAP",
                "met": False,
                "detail": "VWAP not available (market closed)",
                "weight": 1,
            }
        )

    # 2. CVD rising
    cvd_ok = (
        cvd.get("has_data")
        and cvd.get("trend") == "RISING"
        and float(cvd.get("cvd_net", 0)) > 0
    )
    conditions.append(
        {
            "name": "CVD Rising + Net Positive",
            "met": cvd_ok,
            "detail": f"CVD {cvd.get('trend','—')} · Net Δ {cvd.get('cvd_net',0):+.0f} · Buy% {cvd.get('buy_pct',0)}%",
            "weight": 1,
        }
    )

    # 3. CE buy imbalances (footprint orange on ask side)
    fp_ok = (
        footprint.get("has_data") and len(footprint.get("ce_buy_imbalances", [])) > 0
    )
    fp_det = (
        f"{len(footprint.get('ce_buy_imbalances',[]))} CE buy imbalances near ATM"
        if footprint.get("has_data")
        else "Footprint: no data yet"
    )
    conditions.append(
        {
            "name": "CE Buy Imbalances (Footprint)",
            "met": bool(fp_ok),
            "detail": fp_det,
            "weight": 1,
        }
    )

    # 4. CE OI increasing (from oi_flow)
    ce_add = int(oi_flow.get("total_ce_add", 0))
    ce_shed = int(oi_flow.get("total_ce_shed", 0))
    oi_ok = ce_add > ce_shed and ce_add > 0
    conditions.append(
        {
            "name": "CE OI Building (Call Writers Active)",
            "met": oi_ok,
            "detail": f"CE OI add {ce_add:,} vs shed {ce_shed:,} — {'buildup ✓' if oi_ok else 'no buildup'}",
            "weight": 1,
        }
    )

    # 5. Spot > POC
    if poc and spot:
        above_poc = spot > poc
        conditions.append(
            {
                "name": "Price > POC (Volume Profile)",
                "met": above_poc,
                "detail": f"Spot {spot:.0f} {'>' if above_poc else '<'} POC {poc:.0f}",
                "weight": 1,
            }
        )
    else:
        conditions.append(
            {
                "name": "Price > POC (Volume Profile)",
                "met": False,
                "detail": "POC not available (market closed)",
                "weight": 1,
            }
        )

    score = sum(1 for c in conditions if c["met"])
    return {"score": score, "max_score": 5, "conditions": conditions}


def score_pe_buy(
    spot: float,
    vwap: float,
    poc: float,
    cvd: Dict,
    footprint: Dict,
    oi_flow: Dict,
) -> Dict:
    """Score PE buy conditions."""
    conditions: List[Dict] = []

    # 1. Spot < VWAP
    if vwap and spot:
        below_vwap = spot < vwap
        conditions.append(
            {
                "name": "Price < VWAP",
                "met": below_vwap,
                "detail": f"Spot {spot:.0f} {'<' if below_vwap else '>'} VWAP {vwap:.0f}",
                "weight": 1,
            }
        )
    else:
        conditions.append(
            {
                "name": "Price < VWAP",
                "met": False,
                "detail": "VWAP not available (market closed)",
                "weight": 1,
            }
        )

    # 2. CVD falling
    cvd_ok = (
        cvd.get("has_data")
        and cvd.get("trend") == "FALLING"
        and float(cvd.get("cvd_net", 0)) < 0
    )
    conditions.append(
        {
            "name": "CVD Falling + Net Negative",
            "met": cvd_ok,
            "detail": f"CVD {cvd.get('trend','—')} · Net Δ {cvd.get('cvd_net',0):+.0f} · Sell% {cvd.get('sell_pct',0)}%",
            "weight": 1,
        }
    )

    # 3. PE buy imbalances
    fp_ok = (
        footprint.get("has_data") and len(footprint.get("pe_buy_imbalances", [])) > 0
    )
    fp_det = (
        f"{len(footprint.get('pe_buy_imbalances',[]))} PE buy imbalances near ATM"
        if footprint.get("has_data")
        else "Footprint: no data yet"
    )
    conditions.append(
        {
            "name": "PE Buy Imbalances (Footprint)",
            "met": bool(fp_ok),
            "detail": fp_det,
            "weight": 1,
        }
    )

    # 4. PE OI increasing
    pe_add = int(oi_flow.get("total_pe_add", 0))
    pe_shed = int(oi_flow.get("total_pe_shed", 0))
    oi_ok = pe_add > pe_shed and pe_add > 0
    conditions.append(
        {
            "name": "PE OI Building (Put Writers Active)",
            "met": oi_ok,
            "detail": f"PE OI add {pe_add:,} vs shed {pe_shed:,} — {'buildup ✓' if oi_ok else 'no buildup'}",
            "weight": 1,
        }
    )

    # 5. Spot < POC
    if poc and spot:
        below_poc = spot < poc
        conditions.append(
            {
                "name": "Price < POC (Volume Profile)",
                "met": below_poc,
                "detail": f"Spot {spot:.0f} {'<' if below_poc else '>'} POC {poc:.0f}",
                "weight": 1,
            }
        )
    else:
        conditions.append(
            {
                "name": "Price < POC (Volume Profile)",
                "met": False,
                "detail": "POC not available (market closed)",
                "weight": 1,
            }
        )

    score = sum(1 for c in conditions if c["met"])
    return {"score": score, "max_score": 5, "conditions": conditions}


def get_trading_signal(index: str) -> Dict:
    """
    Master function: fetch all data, score both setups, return final signal.
    Called once per page load — all sub-calls are individually cached.
    """
    from optionchain import data_cache
    from .cvd_engine import get_cvd
    from .footprint import get_footprint
    from .oi_flow import get_oi_flow
    from .intraday_data import get_intraday_levels

    idx = index.upper()
    step = INDEX_STEP.get(idx, 50)

    cached = data_cache.get(idx)
    spot = float(cached.get("spot", 0)) if cached else 0
    atm = round(spot / step) * step if spot else 0
    vix = float(cached.get("vix", 15)) if cached else 15
    pcr = float(cached.get("pcr", 1.0)) if cached else 1.0

    # Gather all inputs
    try:
        intraday = get_intraday_levels(idx)
        cvd = get_cvd(idx, minutes=30)
        fp = get_footprint(idx, minutes=15)
        oi_flow = get_oi_flow(idx, lookback_minutes=10)
    except Exception as e:
        logger.warning("Signal composer data fetch failed: %s", e)
        intraday = {"vwap": 0, "poc": 0, "vah": 0, "val": 0, "has_data": False}
        cvd = {"has_data": False, "trend": "FLAT", "cvd_net": 0}
        fp = {"has_data": False}
        oi_flow = {}

    vwap = float(intraday.get("vwap", 0))
    poc = float(intraday.get("poc", 0))
    vah = float(intraday.get("vah", 0))
    val = float(intraday.get("val", 0))

    ce_result = score_ce_buy(spot, vwap, poc, cvd, fp, oi_flow)
    pe_result = score_pe_buy(spot, vwap, poc, cvd, fp, oi_flow)

    ce_score = ce_result["score"]
    pe_score = pe_result["score"]

    # Determine final signal
    if ce_score >= 4 and ce_score > pe_score:
        action = "BUY_CE"
        confidence = "HIGH" if ce_score == 5 else "MEDIUM"
        score = ce_score
        reason = f"{ce_score}/5 conditions met — strong bullish alignment"
    elif pe_score >= 4 and pe_score > ce_score:
        action = "BUY_PE"
        confidence = "HIGH" if pe_score == 5 else "MEDIUM"
        score = pe_score
        reason = f"{pe_score}/5 conditions met — strong bearish alignment"
    elif ce_score == 3 and ce_score > pe_score:
        action = "BUY_CE"
        confidence = "LOW"
        score = ce_score
        reason = f"{ce_score}/5 met — wait for one more confirmation before entering"
    elif pe_score == 3 and pe_score > ce_score:
        action = "BUY_PE"
        confidence = "LOW"
        score = pe_score
        reason = f"{pe_score}/5 met — wait for one more confirmation before entering"
    else:
        action = "WAIT"
        confidence = "NONE"
        score = max(ce_score, pe_score)
        reason = "Conditions not aligned — no edge. Stay flat."

    # ATM option price for entry zone
    atm_row = (cached.get("chain", {}) or {}).get(str(atm), {}) if cached else {}
    if not atm_row and cached:
        atm_row = (cached.get("chain", {}) or {}).get(atm, {})

    atm_ce_ltp = float(atm_row.get("ce", 0) or 0)
    atm_pe_ltp = float(atm_row.get("pe", 0) or 0)

    if action == "BUY_CE" and atm_ce_ltp:
        entry_lo = round(atm_ce_ltp * 0.97, 1)
        entry_hi = round(atm_ce_ltp * 1.03, 1)
        sl = round(atm_ce_ltp * 0.80, 1)  # 20% SL → R:R 2.0
        t1 = round(atm_ce_ltp * 1.40, 1)
        t2 = round(atm_ce_ltp * 1.80, 1)
        premium = atm_ce_ltp
    elif action == "BUY_PE" and atm_pe_ltp:
        entry_lo = round(atm_pe_ltp * 0.97, 1)
        entry_hi = round(atm_pe_ltp * 1.03, 1)
        sl = round(atm_pe_ltp * 0.80, 1)  # 20% SL → R:R 2.0
        t1 = round(atm_pe_ltp * 1.40, 1)
        t2 = round(atm_pe_ltp * 1.80, 1)
        premium = atm_pe_ltp
    else:
        entry_lo = entry_hi = t1 = t2 = sl = premium = 0

    return {
        "index": idx,
        "action": action,
        "confidence": confidence,
        "score": score,
        "reason": reason,
        "ce_result": ce_result,
        "pe_result": pe_result,
        # Market context
        "spot": spot,
        "atm": atm,
        "vwap": vwap,
        "poc": poc,
        "vah": vah,
        "val": val,
        "vix": vix,
        "pcr": pcr,
        # Entry plan
        "entry_lo": entry_lo,
        "entry_hi": entry_hi,
        "t1": t1,
        "t2": t2,
        "sl": sl,
        "premium": premium,
        "strike": atm,
        # Intraday context
        "vwap_bias": (
            "BULLISH" if spot > vwap else ("BEARISH" if spot < vwap else "NEUTRAL")
        ),
        "poc_bias": (
            "BULLISH" if spot > poc else ("BEARISH" if spot < poc else "NEUTRAL")
        ),
        "has_levels": intraday.get("has_data", False),
    }
