"""
GET /api/v2/optionchain/{index}
Full ATM ±10 option chain with meta (spot, ATM, signal, walls, expiry).
"""

import time
from fastapi import APIRouter, HTTPException
from fastapi_app.deps import get_cache, get_age
from fastapi_app.schemas import (
    OptionChainResponse,
    OptionChainMeta,
    ChainStrike,
    SignalSchema,
)
from fastapi_app.signal_helpers import (
    canonical_dte,
    phase2_unavailable_payload,
    stability_score01,
)
from starlette.concurrency import run_in_threadpool
from optionchain import vix as _vixmod

router = APIRouter(prefix="/api/v2", tags=["optionchain"])

_STEP = {"NIFTY": 50, "SENSEX": 100, "BANKNIFTY": 100}


def _phase2_payload(index: str, data: dict, sig_raw: dict) -> dict:
    try:
        from marketdata.execution_engine import (
            LiveContext,
            build_entry_plan,
            compute_smart_money_snapshot,
            detect_news_impact,
            multi_timeframe_confirmation,
            safety_filters,
            session_phase,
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
        if direction in ("CE", "PE") and confidence >= 65 and not blockers:
            trigger = build_entry_plan(ctx, direction, confidence)
            entry_state = trigger.get("status") or "READY"
        elif direction in ("CE", "PE"):
            entry_state = "FORMING"
        return {
            "entry_state": entry_state,
            "entry_trigger": trigger,
            "smart_money": smart_money,
            "news_impact": news,
            "multi_timeframe": mtf,
            "safety_blockers": blockers,
            "session": session_phase(dte=ctx.dte),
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
    direction = sig_raw.get("direction") or "WAIT"
    phase2 = _phase2_payload(index, data, sig_raw)
    dte = canonical_dte(index, data)
    unified = data.get("signal_unified") or {}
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
        direction=direction,
        confidence=int(sig_raw.get("confidence") or 0),
        confidence_label=sig_raw.get("confidence_label") or "LOW",
        quality_grade=unified.get("quality_grade") or sig_raw.get("quality_grade") or "",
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


@router.get("/optionchain/{index}", response_model=OptionChainResponse)
async def option_chain(index: str, width: int = 10):
    """
    width: number of strikes on each side of ATM (default 10 = ATM±10).
    """
    t0 = time.perf_counter()
    index = index.upper()
    if index not in ("NIFTY", "SENSEX", "BANKNIFTY"):
        raise HTTPException(400, "index must be NIFTY, SENSEX or BANKNIFTY")

    data = get_cache(index)
    if not data:
        raise HTTPException(503, f"{index} cache warming — retry in a few seconds")

    step = _STEP.get(index, 50)
    atm = int(data.get("atm") or 0)
    spot = float(data.get("spot") or 0)
    chain_map = data.get("chain") or {}

    sig_raw = data.get("signal") or {}
    signal = await run_in_threadpool(_signal_schema, index, sig_raw, data)

    meta = OptionChainMeta(
        index=index,
        spot=spot,
        atm=atm,
        **_vixmod.api_fields(data),
        pcr=float(data.get("pcr") or 0),
        expiry=data.get("expiry", ""),
        max_pain=int(data.get("max_pain") or 0),
        ce_wall=int(data.get("ce_wall") or 0),
        pe_wall=int(data.get("pe_wall") or 0),
        signal=signal,
    )

    # Build ATM ± width strikes
    strikes = []
    for i in range(-width, width + 1):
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

    return OptionChainResponse(
        meta=meta,
        strikes=strikes,
        ms=round((time.perf_counter() - t0) * 1000, 1),
    )
