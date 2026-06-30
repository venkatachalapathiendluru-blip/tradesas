"""
Big Move Setup Scanner — 6 setup types for option buyers.
Identifies when a large directional move is likely loading.
"""

from __future__ import annotations

import logging
import math
from typing import Dict, List

logger = logging.getLogger(__name__)

INDEX_STEP = {"NIFTY": 50, "BANKNIFTY": 100, "SENSEX": 100}


def _get_candles(index: str, n: int = 20) -> List[Dict]:
    from marketdata.models import MarketRecord

    qs = (
        MarketRecord.objects.filter(index=index.upper())
        .order_by("-date")[:n]
        .values("date", "open", "high", "low", "close", "points")
    )
    result = []
    for r in qs:
        o = float(r["open"])
        h = float(r["high"])
        l = float(r["low"])
        c = float(r["close"])
        result.append(
            {
                "date": r["date"],
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "points": float(r["points"]),
                "range": h - l,
                "body": abs(c - o),
            }
        )
    return result


def scan(index: str) -> List[Dict]:
    """
    Run all big-move setup detectors.
    Returns list of setup dicts with: type, title, action, confidence, description, checklist.
    """
    from optionchain import data_cache
    from .oi_flow import get_pcr_signal

    idx = index.upper()
    cached = data_cache.get(idx)
    candles = _get_candles(idx, 20)

    if not candles or not cached:
        return []

    spot = float(cached.get("spot", 0) or 0)
    pcr = float(cached.get("pcr", 1.0) or 1.0)
    max_pain = float(cached.get("max_pain", 0) or 0)
    vix = float(cached.get("vix", 15) or 15)
    step = INDEX_STEP.get(idx, 50)
    atm = round(spot / step) * step

    setups: List[Dict] = []

    # ── 1. COMPRESSION EXPLOSIVE ─────────────────────────────────────────────
    if len(candles) >= 10:
        today = candles[0]
        avg_range_10 = sum(c["range"] for c in candles[1:11]) / 10
        compression_ratio = today["range"] / avg_range_10 if avg_range_10 else 1.0
        inside_day = (
            today["high"] < candles[1]["high"] and today["low"] > candles[1]["low"]
        )
        checklist = []

        score = 0
        if compression_ratio < 0.50:
            score += 35
            checklist.append(
                {
                    "ok": True,
                    "text": f"Today's range {today['range']:.0f}pts = {compression_ratio*100:.0f}% of 10-day avg — extreme compression",
                }
            )
        elif compression_ratio < 0.65:
            score += 20
            checklist.append(
                {
                    "ok": True,
                    "text": f"Compression: range {compression_ratio*100:.0f}% of 10-day avg",
                }
            )
        else:
            checklist.append(
                {
                    "ok": False,
                    "text": f"Range not compressed enough ({compression_ratio*100:.0f}%)",
                }
            )

        if inside_day:
            score += 25
            checklist.append(
                {"ok": True, "text": "Inside day — coiling within prior day's range"}
            )
        else:
            checklist.append({"ok": False, "text": "Not an inside day"})

        if vix > 16:
            score += 20
            checklist.append(
                {"ok": True, "text": f"VIX at {vix:.1f} — elevated, big move expected"}
            )
        else:
            checklist.append(
                {"ok": False, "text": f"VIX {vix:.1f} — low, may not expand"}
            )

        # Two or more consecutive compression days
        compressed_streak = sum(
            1 for c in candles[:4] if c["range"] < avg_range_10 * 0.70
        )
        if compressed_streak >= 2:
            score += 15
            checklist.append(
                {
                    "ok": True,
                    "text": f"{compressed_streak} consecutive compressed days — energy coiling",
                }
            )
        else:
            checklist.append(
                {"ok": False, "text": "Need 2+ compressed days for maximum setup"}
            )

        if score >= 30:
            setups.append(
                {
                    "type": "COMPRESSION",
                    "title": "Compression → Explosive Move",
                    "action": "STRADDLE",
                    "confidence": min(score + 10, 90),
                    "description": "Range tightening = energy coiling. Big directional move imminent. Buy ATM straddle before breakout.",
                    "checklist": checklist,
                    "trade_note": f"Buy {atm} CE + {atm} PE straddle. Exit one leg when direction confirmed.",
                    "urgency": "HIGH" if score >= 70 else "MEDIUM",
                }
            )

    # ── 2. PCR EXTREME CONTRARIAN ────────────────────────────────────────────
    pcr_sig = get_pcr_signal(pcr)
    if pcr_sig["strength"] >= 65:
        action = pcr_sig["contrarian"]
        strike = (atm + step) if action == "BUY_PE" else (atm - step)
        checklist = [
            {"ok": True, "text": f"PCR at {pcr:.2f} — {pcr_sig['label']}"},
            {"ok": True, "text": pcr_sig["reason"]},
            {
                "ok": pcr < 0.60 or pcr > 1.55,
                "text": (
                    "PCR in extreme zone (>1.55 or <0.60)"
                    if pcr < 0.60 or pcr > 1.55
                    else "PCR not yet at extreme level"
                ),
            },
        ]
        setups.append(
            {
                "type": "PCR_EXTREME",
                "title": f"PCR Extreme — {pcr_sig['label']}",
                "action": action,
                "confidence": pcr_sig["strength"],
                "description": f"PCR {pcr:.2f} shows market is too one-sided. Mean reversion favors {action.replace('_', ' ')}.",
                "checklist": checklist,
                "trade_note": f"Buy {strike} {'CE' if action == 'BUY_CE' else 'PE'}. PCR historically mean-reverts from extremes.",
                "urgency": "HIGH" if pcr_sig["strength"] >= 85 else "MEDIUM",
            }
        )

    # ── 3. MAX PAIN MAGNET ───────────────────────────────────────────────────
    if max_pain > 0 and spot > 0:
        deviation_pct = (max_pain - spot) / spot * 100
        if abs(deviation_pct) >= 0.5:
            action = "BUY_CE" if deviation_pct > 0 else "BUY_PE"
            dist_pts = abs(max_pain - spot)
            checklist = [
                {"ok": True, "text": f"Max Pain at {max_pain:.0f}, Spot at {spot:.0f}"},
                {
                    "ok": True,
                    "text": f"Deviation: {abs(deviation_pct):.2f}% = {dist_pts:.0f} pts",
                },
                {
                    "ok": abs(deviation_pct) >= 1.0,
                    "text": f"{'Strong' if abs(deviation_pct) >= 1.0 else 'Moderate'} deviation from max pain",
                },
                {
                    "ok": True,
                    "text": "Options writers (institutions) incentivised to push price toward max pain by expiry",
                },
            ]
            conf = min(int(abs(deviation_pct) * 50 + 40), 82)
            setups.append(
                {
                    "type": "MAX_PAIN_MAGNET",
                    "title": f"Max Pain Magnet @ {max_pain:.0f}",
                    "action": action,
                    "confidence": conf,
                    "description": f"Spot ({spot:.0f}) is {abs(deviation_pct):.1f}% from Max Pain ({max_pain:.0f}). Options writers push price toward max pain by expiry.",
                    "checklist": checklist,
                    "trade_note": f"Best used Wednesday–Thursday. Buy {'CE' if action == 'BUY_CE' else 'PE'} at ATM.",
                    "urgency": "HIGH" if abs(deviation_pct) >= 1.2 else "MEDIUM",
                }
            )

    # ── 4. VIX EXPANSION SETUP ──────────────────────────────────────────────
    try:
        from marketdata.models_indicators import VIXIndicator

        vix_rows = VIXIndicator.objects.order_by("-date")[:20].values_list(
            "vix_value", flat=True
        )
        vix_list = [float(v) for v in vix_rows]
        if len(vix_list) >= 5:
            avg_vix = sum(vix_list[1:11]) / min(10, len(vix_list) - 1)
            vix_today = vix_list[0]
            vix_change = vix_today - vix_list[1] if len(vix_list) > 1 else 0
            checklist = []
            score = 0

            if vix_today > avg_vix * 1.15:
                score += 30
                checklist.append(
                    {
                        "ok": True,
                        "text": f"VIX {vix_today:.1f} above 15-day avg ({avg_vix:.1f}) — volatility expanding",
                    }
                )
            else:
                checklist.append(
                    {
                        "ok": False,
                        "text": f"VIX {vix_today:.1f} not elevated enough vs avg {avg_vix:.1f}",
                    }
                )

            if vix_change > 1.5:
                score += 25
                checklist.append(
                    {
                        "ok": True,
                        "text": f"VIX spike: +{vix_change:.1f} today — fear entering market",
                    }
                )
            else:
                checklist.append(
                    {
                        "ok": False,
                        "text": f"VIX change today: {vix_change:+.1f} (need >+1.5)",
                    }
                )

            if vix_today > 18:
                score += 20
                checklist.append(
                    {
                        "ok": True,
                        "text": f"VIX {vix_today:.1f} > 18 — high vol regime, option premiums cheap vs moves",
                    }
                )

            if score >= 40:
                setups.append(
                    {
                        "type": "VIX_EXPANSION",
                        "title": f"VIX Expansion — Big Move Loading",
                        "action": "STRADDLE",
                        "confidence": min(score + 15, 85),
                        "description": f"VIX at {vix_today:.1f} and rising. High VIX = big price moves. Option buyers benefit from gamma.",
                        "checklist": checklist,
                        "trade_note": f"ATM straddle or directional based on OI flow. VIX {vix_today:.1f} → expect {vix_today * 0.3:.0f}+ pt move.",
                        "urgency": "HIGH" if score >= 65 else "MEDIUM",
                    }
                )
    except Exception:
        pass

    # ── 5. GAP AND CONTINUATION ─────────────────────────────────────────────
    if len(candles) >= 2:
        today = candles[0]
        prev = candles[1]
        gap_pts = today["open"] - prev["close"]
        gap_pct = gap_pts / prev["close"] * 100 if prev["close"] else 0

        checklist = []
        if abs(gap_pct) >= 0.4:
            direction = "up" if gap_pts > 0 else "down"
            action = "BUY_CE" if direction == "up" else "BUY_PE"
            # Confirm: today's candle should not fill the gap fully
            gap_filled = (direction == "up" and today["low"] <= prev["close"]) or (
                direction == "down" and today["high"] >= prev["close"]
            )

            checklist.append(
                {
                    "ok": True,
                    "text": f"Gap {direction}: {abs(gap_pts):.0f} pts ({abs(gap_pct):.2f}%)",
                }
            )
            checklist.append(
                {
                    "ok": abs(gap_pct) >= 0.7,
                    "text": (
                        "Large gap (>0.7%) — strong momentum"
                        if abs(gap_pct) >= 0.7
                        else "Moderate gap (0.4–0.7%)"
                    ),
                }
            )
            checklist.append(
                {
                    "ok": not gap_filled,
                    "text": (
                        "Gap not filled — momentum intact"
                        if not gap_filled
                        else "Gap partially filled — momentum weakening"
                    ),
                }
            )

            if (
                today["is_bullish" if direction == "up" else False]
                if "is_bullish" in today
                else (today["close"] > today["open"])
            ):
                checklist.append(
                    {"ok": True, "text": "Confirming candle in gap direction"}
                )

            conf = min(int(abs(gap_pct) * 40 + 35), 78)
            if gap_filled:
                conf -= 15
            if conf >= 35:
                setups.append(
                    {
                        "type": "GAP_CONTINUATION",
                        "title": f"Gap {direction.title()} + Continuation",
                        "action": action,
                        "confidence": max(conf, 35),
                        "description": f"Market gapped {direction} by {abs(gap_pts):.0f} pts. Gap direction bias holds until gap fills.",
                        "checklist": checklist,
                        "trade_note": f"Buy {atm} {'CE' if action=='BUY_CE' else 'PE'}. SL: gap fills. Target: 1.5× gap size.",
                        "urgency": (
                            "HIGH"
                            if abs(gap_pct) >= 0.7 and not gap_filled
                            else "MEDIUM"
                        ),
                    }
                )

    # ── 6. OI UNWIND CASCADE ────────────────────────────────────────────────
    try:
        from .models import OISnapshot
        from django.utils import timezone
        from datetime import timedelta

        now = timezone.now()
        # Check if total market OI has dropped significantly in last 30 min
        snap_now = OISnapshot.objects.filter(
            index=idx, timestamp__gte=now - timedelta(minutes=5)
        ).first()
        snap_past = OISnapshot.objects.filter(
            index=idx,
            timestamp__range=(now - timedelta(minutes=35), now - timedelta(minutes=25)),
        ).first()

        if snap_now and snap_past and snap_past.call_oi > 0:
            ce_change_pct = (
                (snap_now.call_oi - snap_past.call_oi) / snap_past.call_oi * 100
            )
            pe_change_pct = (
                (snap_now.put_oi - snap_past.put_oi) / snap_past.put_oi * 100
                if snap_past.put_oi
                else 0
            )
            checklist = []
            score = 0

            if abs(ce_change_pct) >= 5:
                action = "BUY_CE" if ce_change_pct < 0 else "BUY_PE"
                score += 35
                checklist.append(
                    {
                        "ok": True,
                        "text": f"CE OI changed {ce_change_pct:+.1f}% in 30 min — {'short covering (bullish)' if ce_change_pct < 0 else 'new shorts (bearish)'}",
                    }
                )
            if abs(pe_change_pct) >= 5:
                score += 25
                checklist.append(
                    {
                        "ok": True,
                        "text": f"PE OI changed {pe_change_pct:+.1f}% in 30 min — {'long exit (bearish)' if pe_change_pct < 0 else 'new longs (bearish pressure)'}",
                    }
                )

            if score >= 35:
                act = "BUY_CE" if ce_change_pct < 0 else "BUY_PE"
                setups.append(
                    {
                        "type": "OI_UNWIND",
                        "title": "OI Unwind Cascade",
                        "action": act,
                        "confidence": min(score + 20, 80),
                        "description": "Large OI changes = institutional repositioning. Follow the smart money.",
                        "checklist": checklist,
                        "trade_note": f"Institutional-grade signal. {'Short covering → BUY CE' if act=='BUY_CE' else 'Long liquidation → BUY PE'}.",
                        "urgency": "HIGH",
                    }
                )
    except Exception:
        pass

    return sorted(setups, key=lambda x: x["confidence"], reverse=True)
