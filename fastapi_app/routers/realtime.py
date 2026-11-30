"""
GET /api/v2/realtime/{index}
Same data as Django's /marketdata/api/realtime/ but served by FastAPI.
Reads from Redis raw:{INDEX} — written by optionchain.data_cache._store().
"""

import time
from fastapi import APIRouter, HTTPException
from fastapi_app.deps import get_cache, get_age
from fastapi_app.schemas import RealtimeResponse, SignalSchema, ChainStrike
from fastapi_app.signal_helpers import (
    canonical_dte,
    phase2_unavailable_payload,
    stability_score01,
)
from starlette.concurrency import run_in_threadpool
from optionchain import vix as _vixmod

router = APIRouter(prefix="/api/v2", tags=["realtime"])

_STEP = {"NIFTY": 50, "SENSEX": 100, "BANKNIFTY": 100}


def _empty_signal() -> SignalSchema:
    return SignalSchema()


def _phase2_payload(index: str, data: dict, sig_raw: dict) -> dict:
    try:
        from marketdata.execution_engine import (
            LiveContext,
            build_entry_plan,
            compute_smart_money_snapshot,
            detect_news_impact,
            multi_timeframe_confirmation,
            safety_filters,
        )

        ctx = LiveContext(
            index=index,
            spot=float(data.get("spot") or 0),
            atm=int(data.get("atm") or 0),
            vix=float(data.get("vix") or 0),
            pcr=float(data.get("pcr") or 1),
            dte=canonical_dte(index, data),
            chain=data.get("chain") or {},
            signal=sig_raw,
        )
        direction = sig_raw.get("direction") or "WAIT"
        smart_money = compute_smart_money_snapshot(ctx, persist=False)
        news = detect_news_impact(index, ctx, persist=False)
        mtf = (
            multi_timeframe_confirmation(index, direction)
            if direction in ("CE", "PE")
            else {"score": 0, "frames": {}}
        )
        blockers = (
            safety_filters(ctx, direction, smart_money, news)
            if direction in ("CE", "PE")
            else []
        )
        confidence = int(sig_raw.get("confidence") or 0)
        entry_state = "WATCHING"
        trigger = {}
        if direction in ("CE", "PE"):
            trigger = build_entry_plan(ctx, direction, confidence)
            if not blockers and confidence >= 65:
                entry_state = trigger.get("status") or "READY"
            else:
                entry_state = "FORMING"
        return {
            "entry_state": entry_state,
            "entry_trigger": trigger,
            "smart_money": smart_money,
            "news_impact": news,
            "multi_timeframe": mtf,
            "safety_blockers": blockers,
        }
    except Exception as exc:
        import logging

        logging.getLogger("uvicorn.error").exception(
            "Phase2 payload failed index=%s direction=%s: %s",
            index,
            sig_raw.get("direction"),
            exc,
        )
        return phase2_unavailable_payload()


def _signal_schema(index: str, sig_raw: dict, data: dict) -> SignalSchema:
    scenario = sig_raw.get("scenario") or {}
    phase2 = _phase2_payload(index, data, sig_raw)
    dte = canonical_dte(index, data)
    unified = data.get("signal_unified") or {}
    quality_grade = unified.get("quality_grade") or sig_raw.get("quality_grade") or ""
    entry_trigger = phase2.get("entry_trigger") or {}
    entry_lo = (
        unified.get("entry_lo")
        or sig_raw.get("entry_lo")
        or entry_trigger.get("entry_lo")
        or 0
    )
    entry_hi = (
        unified.get("entry_hi")
        or sig_raw.get("entry_hi")
        or entry_trigger.get("entry_hi")
        or 0
    )
    return SignalSchema(
        direction=sig_raw.get("direction") or "WAIT",
        confidence=int(sig_raw.get("confidence") or 0),
        confidence_label=sig_raw.get("confidence_label") or "LOW",
        quality_grade=quality_grade,
        premium=float(sig_raw.get("premium") or 0),
        entry_lo=float(entry_lo or 0),
        entry_hi=float(entry_hi or 0),
        entry_window=unified.get("entry_window") or sig_raw.get("entry_window") or "",
        sl=float(sig_raw.get("sl") or 0),
        t1=float(sig_raw.get("t1") or 0),
        t2=float(sig_raw.get("t2") or 0),
        dte=dte,
        straddle=float(sig_raw.get("straddle") or 0),
        iv=float(sig_raw.get("iv") or 0),
        iv_state=sig_raw.get("iv_state") or "",
        breakeven=float(sig_raw.get("breakeven") or 0),
        ce_wall=int(sig_raw.get("ce_wall") or data.get("ce_wall") or 0),
        pe_wall=int(sig_raw.get("pe_wall") or data.get("pe_wall") or 0),
        direction_bias=sig_raw.get("direction_bias")
        or sig_raw.get("bias")
        or "SIDEWAYS",
        trend_strength=float(sig_raw.get("trend_strength") or 0),
        trade_permission=sig_raw.get("trade_permission") or "WAIT",
        action_code=sig_raw.get("action_code") or "WAIT",
        action_message=sig_raw.get("action_message") or "No clear directional bias",
        market_regime=sig_raw.get("market_regime")
        or sig_raw.get("regime")
        or "SIDEWAYS",
        regime_label=sig_raw.get("regime_label") or "Sideways / Range-Bound",
        continuation_probability=float(
            max(
                scenario.get("bullish_prob") or 0,
                scenario.get("bearish_prob") or 0,
            )
        ),
        risk_level=sig_raw.get("risk_level") or "MODERATE",
        explanation=sig_raw.get("explanation") or "",
        scenario=scenario,
        confidence_decomposed=sig_raw.get("confidence_decomposed") or {},
        historical_analog=sig_raw.get("historical_analog") or {},
        entry_state=phase2.get("entry_state") or "WATCHING",
        entry_trigger=entry_trigger,
        smart_money=phase2.get("smart_money") or {},
        news_impact=phase2.get("news_impact") or {},
        multi_timeframe=phase2.get("multi_timeframe") or {},
        safety_blockers=phase2.get("safety_blockers") or [],
        phase2_unavailable=bool(phase2.get("phase2_unavailable")),
        stability_index=stability_score01(data, sig_raw, index),
    )


def _build_chain_slice(chain_map: dict, atm: int, step: int) -> list[ChainStrike]:
    """Return ATM ±5 strikes sorted ascending."""
    strikes = []
    for i in range(-5, 6):
        k = atm + i * step
        row = chain_map.get(str(k), chain_map.get(k, {}))
        strikes.append(
            ChainStrike(
                strike=k,
                ce=float(row.get("ce") or 0),
                pe=float(row.get("pe") or 0),
                ce_oi=int(row.get("ce_oi") or 0),
                pe_oi=int(row.get("pe_oi") or 0),
                ce_chg_oi=int(row.get("ce_chg_oi") or 0),
                pe_chg_oi=int(row.get("pe_chg_oi") or 0),
                ce_iv=float(row.get("ce_iv") or 0),
                pe_iv=float(row.get("put_iv") or row.get("pe_iv") or 0),
                ce_theta=float(row.get("ce_theta") or 0),
                pe_theta=float(row.get("pe_theta") or 0),
            )
        )
    return strikes


@router.get("/realtime/{index}", response_model=RealtimeResponse)
def realtime(index: str = "NIFTY"):
    t0 = time.perf_counter()
    index = index.upper()
    if index not in ("NIFTY", "SENSEX", "BANKNIFTY"):
        raise HTTPException(400, "index must be NIFTY, SENSEX or BANKNIFTY")

    data = get_cache(index)
    ms = round((time.perf_counter() - t0) * 1000, 1)

    if not data:
        return RealtimeResponse(
            status="warming",
            index=index,
            spot=0,
            **_vixmod.api_fields(None),
            pcr=1.0,
            atm=0,
            signal=_empty_signal(),
            ts="--:--:--",
            age_s=999,
            ms=ms,
        )

    sig_raw = data.get("signal") or {}
    signal = _signal_schema(index, sig_raw, data)

    atm = int(data.get("atm") or 0)
    step = _STEP.get(index, 50)
    chain_map = data.get("chain") or {}
    chain_slice = _build_chain_slice(chain_map, atm, step)

    return RealtimeResponse(
        status=str(data.get("status") or "live"),
        index=index,
        spot=float(data.get("spot") or 0),
        change=float(data.get("change") or 0),
        change_pct=float(data.get("change_pct") or 0),
        **_vixmod.api_fields(data),
        pcr=float(data.get("pcr") or 0),
        atm=atm,
        expiry=data.get("expiry", ""),
        max_pain=int(data.get("max_pain") or 0),
        ce_wall=int(data.get("ce_wall") or 0),
        pe_wall=int(data.get("pe_wall") or 0),
        signal=signal,
        chain=chain_slice,
        ts=str(data.get("ts", "")),
        age_s=get_age(index),
        ms=ms,
        source=str(data.get("source") or data.get("data_source") or ""),
    )
