"""
GET /api/v2/optionchain/{index}
Full ATM ±10 option chain with meta (spot, ATM, signal, walls, expiry).
"""
import time
from fastapi import APIRouter, HTTPException
from fastapi_app.deps import get_cache, get_age
from fastapi_app.schemas import OptionChainResponse, OptionChainMeta, ChainStrike, SignalSchema

router = APIRouter(prefix="/api/v2", tags=["optionchain"])

_STEP = {"NIFTY": 50, "BANKNIFTY": 100, "SENSEX": 100}


@router.get("/optionchain/{index}", response_model=OptionChainResponse)
async def option_chain(index: str, width: int = 10):
    """
    width: number of strikes on each side of ATM (default 10 = ATM±10).
    """
    t0 = time.perf_counter()
    index = index.upper()
    if index not in ("NIFTY", "BANKNIFTY", "SENSEX"):
        raise HTTPException(400, "index must be NIFTY, BANKNIFTY, or SENSEX")

    data = get_cache(index)
    if not data:
        raise HTTPException(503, f"{index} cache warming — retry in a few seconds")

    step = _STEP.get(index, 50)
    atm = int(data.get("atm") or 0)
    spot = float(data.get("spot") or 0)
    chain_map = data.get("chain") or {}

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
        ce_wall=int(data.get("ce_wall") or 0),
        pe_wall=int(data.get("pe_wall") or 0),
    )

    meta = OptionChainMeta(
        index=index,
        spot=spot,
        atm=atm,
        vix=float(data.get("vix") or 0),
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

    return OptionChainResponse(
        meta=meta,
        strikes=strikes,
        ms=round((time.perf_counter() - t0) * 1000, 1),
    )
