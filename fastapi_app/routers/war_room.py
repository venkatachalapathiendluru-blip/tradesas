"""
GET /api/v2/war-room/{index}

Fast, React-ready payload for the main trading cockpit. This composes the
existing Redis live cache with small, bounded DB reads for recent signals and
position summary so the frontend does not need Django template/API stitching.
"""

from __future__ import annotations

import time

from fastapi import APIRouter, HTTPException

from fastapi_app.deps import get_age, get_cache
from fastapi_app.routers.realtime import _build_chain_slice, _signal_schema
from fastapi_app.routers.safety import _compute as _compute_safety
from fastapi_app.schemas import (
    PositionSummary,
    SignalSchema,
    SignalHistoryItem,
    WarRoomResponse,
)
from starlette.concurrency import run_in_threadpool
from optionchain import vix as _vixmod

router = APIRouter(prefix="/api/v2", tags=["war-room"])

_STEP = {"NIFTY": 50, "SENSEX": 100, "BANKNIFTY": 100}


def _recent_signals(index: str) -> list[SignalHistoryItem]:
    try:
        from accounts.models import TradeSignal
        from django.utils import timezone

        rows = (
            TradeSignal.objects.filter(index=index)
            .order_by("-generated_at")
            .only(
                "id",
                "generated_at",
                "index",
                "direction",
                "strike",
                "confidence",
                "confidence_score",
                "entry_lo",
                "entry_hi",
                "stop_loss",
                "target1",
                "target2",
                "outcome",
                "pnl_pct",
            )[:8]
        )
        current_tz = timezone.get_current_timezone()
        return [
            SignalHistoryItem(
                id=row.id,
                generated_at=timezone.localtime(row.generated_at, current_tz).strftime(
                    "%d %b %H:%M"
                )
                if row.generated_at
                else "",
                index=row.index,
                direction=row.direction,
                strike=int(row.strike or 0),
                confidence=row.confidence or "",
                confidence_score=float(row.confidence_score or 0),
                entry_lo=float(row.entry_lo or 0),
                entry_hi=float(row.entry_hi or 0),
                stop_loss=float(row.stop_loss or 0),
                target1=float(row.target1 or 0),
                target2=float(row.target2 or 0),
                outcome=row.outcome or "",
                pnl_pct=(None if row.pnl_pct is None else float(row.pnl_pct)),
            )
            for row in rows
        ]
    except Exception:
        return []


def _position_summary(index: str) -> PositionSummary:
    try:
        from autotrade.models import AutoTrade

        open_trades = AutoTrade.objects.filter(index=index, status="OPEN").only(
            "entry_price",
            "quantity",
            "pnl",
            "sl_price",
        )
        day_pnl = 0.0
        unrealized = 0.0
        risk_open = 0.0
        count = 0
        for trade in open_trades:
            count += 1
            entry = float(trade.entry_price or 0)
            qty = int(trade.quantity or 0)
            sl = float(trade.sl_price or 0)
            pnl = float(trade.pnl or 0)
            unrealized += pnl
            day_pnl += pnl
            if sl > 0 and entry > sl:
                risk_open += (entry - sl) * qty
        return PositionSummary(
            open_count=count,
            day_pnl=round(day_pnl, 2),
            unrealized_pnl=round(unrealized, 2),
            risk_open=round(risk_open, 2),
        )
    except Exception:
        return PositionSummary()


def _recommendations(signal, safety, position_summary: PositionSummary) -> list[str]:
    recs: list[str] = []
    if signal.direction in ("CE", "PE") and signal.confidence >= 65:
        recs.append(f"Trade only inside entry zone {signal.entry_lo:.0f}-{signal.entry_hi:.0f}.")
    elif signal.direction == "WAIT":
        recs.append("No clean edge. Keep capital idle until direction and safety align.")

    if safety and safety.overall_score < 50:
        recs.append("Safety score is weak. Reduce size or avoid fresh option buying.")
    if signal.safety_blockers:
        recs.append("Resolve safety blockers before enabling live execution.")
    if position_summary.open_count:
        recs.append("Manage open risk first; avoid stacking correlated positions.")
    if not recs:
        recs.append("Conditions are stable. Keep stops pre-defined and size normally.")
    return recs


@router.get("/war-room/{index}", response_model=WarRoomResponse)
async def war_room(index: str = "NIFTY"):
    t0 = time.perf_counter()
    index = index.upper()
    if index not in ("NIFTY", "SENSEX", "BANKNIFTY"):
        raise HTTPException(400, "index must be NIFTY, SENSEX or BANKNIFTY")

    data = get_cache(index)
    if not data:
        signal = SignalSchema()
        return WarRoomResponse(
            status="warming",
            index=index,
            spot=0,
            **_vixmod.api_fields(None),
            pcr=1.0,
            atm=0,
            signal=signal,
            ts="--:--:--",
            age_s=999,
            ms=round((time.perf_counter() - t0) * 1000, 1),
            recommendations=["Live cache is warming. Wait for the first market tick."],
        )

    sig_raw = data.get("signal") or {}
    signal = await run_in_threadpool(_signal_schema, index, sig_raw, data)
    atm = int(data.get("atm") or 0)
    step = _STEP.get(index, 50)
    safety = _compute_safety(index)
    positions = _position_summary(index)

    return WarRoomResponse(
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
        chain=_build_chain_slice(data.get("chain") or {}, atm, step),
        ts=str(data.get("ts", "")),
        age_s=get_age(index),
        ms=round((time.perf_counter() - t0) * 1000, 1),
        source=str(data.get("source") or data.get("data_source") or ""),
        safety=safety,
        recent_signals=_recent_signals(index),
        position_summary=positions,
        recommendations=_recommendations(signal, safety, positions),
    )
