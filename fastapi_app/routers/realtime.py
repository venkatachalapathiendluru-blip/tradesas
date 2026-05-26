"""
GET /api/v2/realtime/{index}
Same data as Django's /marketdata/api/realtime/ but served by FastAPI.
Reads from Redis raw:{INDEX} — written by optionchain.data_cache._store().
"""
import time
from fastapi import APIRouter
from fastapi_app.deps import get_cache, get_age
from fastapi_app.schemas import RealtimeResponse, SignalSchema, ChainStrike

router = APIRouter(prefix="/api/v2", tags=["realtime"])

_STEP = {"NIFTY": 50, "BANKNIFTY": 100, "SENSEX": 100}


def _empty_signal() -> SignalSchema:
    return SignalSchema()


def _build_chain_slice(chain_map: dict, atm: int, step: int) -> list[ChainStrike]:
    """Return ATM ±5 strikes sorted ascending."""
    strikes = []
    for i in range(-5, 6):
        k = atm + i * step
        row = chain_map.get(str(k), chain_map.get(k, {}))
        strikes.append(ChainStrike(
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
        ))
    return strikes


@router.get("/realtime/{index}", response_model=RealtimeResponse)
async def realtime(index: str = "NIFTY"):
    t0 = time.perf_counter()
    index = index.upper()
    if index not in ("NIFTY", "BANKNIFTY", "SENSEX"):
        index = "NIFTY"

    data = get_cache(index)
    ms = round((time.perf_counter() - t0) * 1000, 1)

    if not data:
        return RealtimeResponse(
            status="warming", index=index, spot=0, vix=17.0, pcr=1.0,
            atm=0, signal=_empty_signal(), ts="--:--:--", age_s=999, ms=ms,
        )

    sig_raw = data.get("signal") or {}
    signal = SignalSchema(
        direction=sig_raw.get("direction", "WAIT"),
        confidence=int(sig_raw.get("confidence") or 50),
        confidence_label=sig_raw.get("confidence_label", "LOW"),
        premium=float(sig_raw.get("premium") or 0),
        sl=float(sig_raw.get("sl") or 0),
        t1=float(sig_raw.get("t1") or 0),
        t2=float(sig_raw.get("t2") or 0),
        straddle=float(sig_raw.get("straddle") or 0),
        iv=float(sig_raw.get("iv") or 0),
        iv_state=sig_raw.get("iv_state", ""),
        bull_score=int(sig_raw.get("bull_score") or 0),
        bear_score=int(sig_raw.get("bear_score") or 0),
        breakeven=float(sig_raw.get("breakeven") or 0),
        ce_wall=int(sig_raw.get("ce_wall") or data.get("ce_wall") or 0),
        pe_wall=int(sig_raw.get("pe_wall") or data.get("pe_wall") or 0),
    )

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
        vix=float(data.get("vix") or 0),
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
    )
