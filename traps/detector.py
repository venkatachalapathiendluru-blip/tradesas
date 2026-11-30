"""
Candle-based trap detector.
Detects: Buyer Trap, Seller Trap, Fake Breakout, Fake Breakdown, Liquidity Sweeps.
Works on daily OHLCV from MarketRecord + live OI data.
"""

from __future__ import annotations

import logging
import math
from datetime import timedelta, date
from typing import Dict, List, Optional, Tuple

from django.utils import timezone

logger = logging.getLogger(__name__)

INDEX_STEP = {"NIFTY": 50, "BANKNIFTY": 100, "SENSEX": 100}
INDEX_LOT = {"NIFTY": 65, "BANKNIFTY": 30, "SENSEX": 20}


# ── Candle analysis helpers ──────────────────────────────────────────────────


def _candle_metrics(o: float, h: float, l: float, c: float) -> Dict:
    rng = h - l
    body = abs(c - o)
    upper_wick = h - max(o, c)
    lower_wick = min(o, c) - l
    if rng == 0:
        return {
            "range": 0,
            "body": 0,
            "upper_wick": 0,
            "lower_wick": 0,
            "upper_ratio": 0,
            "lower_ratio": 0,
            "body_ratio": 0,
            "is_bullish": c >= o,
        }
    return {
        "range": rng,
        "body": body,
        "upper_wick": upper_wick,
        "lower_wick": lower_wick,
        "upper_ratio": upper_wick / rng,
        "lower_ratio": lower_wick / rng,
        "body_ratio": body / rng,
        "is_bullish": c >= o,
        "trend_efficiency": body / rng * 100,
    }


def _get_recent_candles(index: str, n: int = 20) -> List[Dict]:
    """Fetch last N daily candles from MarketRecord."""
    from marketdata.models import MarketRecord

    qs = (
        MarketRecord.objects.filter(index=index.upper())
        .order_by("-date")[:n]
        .values("date", "open", "high", "low", "close", "points")
    )
    candles = []
    for r in qs:
        o = float(r["open"])
        h = float(r["high"])
        l = float(r["low"])
        c = float(r["close"])
        candles.append(
            {
                "date": r["date"],
                "open": o,
                "high": h,
                "low": l,
                "close": c,
                "points": float(r["points"]),
                **_candle_metrics(o, h, l, c),
            }
        )
    return candles  # newest first


def _compute_sr_levels(candles: List[Dict]) -> Dict:
    """Compute key S/R levels from recent candles."""
    if not candles:
        return {}
    closes = [c["close"] for c in candles]
    highs = [c["high"] for c in candles]
    lows = [c["low"] for c in candles]

    prev = candles[0]  # most recent day
    week_candles = candles[:5]
    month_candles = candles[:20]

    return {
        "prev_high": prev["high"],
        "prev_low": prev["low"],
        "prev_close": prev["close"],
        "week_high": max(c["high"] for c in week_candles),
        "week_low": min(c["low"] for c in week_candles),
        "month_high": max(highs),
        "month_low": min(lows),
        "avg_range": sum(c["range"] for c in candles[:10]) / min(10, len(candles)),
        "avg_body": sum(c["body"] for c in candles[:10]) / min(10, len(candles)),
    }


def _near_level(price: float, level: float, tolerance_pct: float = 0.3) -> bool:
    """Check if price is within tolerance% of a key level."""
    if level == 0:
        return False
    return abs(price - level) / level * 100 <= tolerance_pct


def _estimate_option_price(
    spot: float, strike: int, vix: float, dte: int, side: str
) -> Tuple[float, float]:
    """Rough ATM premium estimate. Returns (mid, sl_price)."""
    days = max(dte, 1)
    prem = (spot * vix / 100 * math.sqrt(days / 365)) / 2.5
    mid = max(round(prem, 0), 30)
    return mid, round(mid * 0.55, 0)  # entry mid, SL at 45% loss


# ── Main trap detector ──────────────────────────────────────────────────────


def detect_all_traps(index: str) -> List[Dict]:
    """
    Run all trap detectors for a given index.
    Returns list of raw signal dicts (not yet saved to DB).
    """
    from .oi_flow import get_oi_flow, get_pcr_signal
    from optionchain import data_cache

    idx = index.upper()
    signals: List[Dict] = []

    # ── Live market data ───────────────────────────────────────────────
    cached = data_cache.get(idx)
    if not cached:
        return []

    spot = float(cached.get("spot", 0) or 0)
    pcr = float(cached.get("pcr", 1.0) or 1.0)
    max_pain = float(cached.get("max_pain", 0) or 0)
    vix = float(cached.get("vix", 15) or 15)
    step = INDEX_STEP.get(idx, 50)
    atm = round(spot / step) * step

    if spot <= 0:
        return []

    # ── Historical candles ─────────────────────────────────────────────
    candles = _get_recent_candles(idx, 20)
    if len(candles) < 3:
        return []
    sr = _compute_sr_levels(candles)

    # ── OI flow ────────────────────────────────────────────────────────
    flow = get_oi_flow(idx, lookback_minutes=10)
    oi_score = flow.get("oi_flow_score", 0)

    # ── DTE estimate (days to next expiry) ─────────────────────────────
    from marketdata.expiry_calendar import next_expiry

    try:
        exp_date = next_expiry(idx)
        dte = max((exp_date - date.today()).days, 0)
    except Exception:
        dte = 3

    # ═══════════════════════════════════════════════════════════════════
    # 1. BUYER TRAP — breakout above resistance that fails (→ BUY PE)
    # ═══════════════════════════════════════════════════════════════════
    today = candles[0]
    resistance_levels = [sr["prev_high"], sr["week_high"]]

    for res in resistance_levels:
        if res <= 0:
            continue
        broke_above = today["high"] > res
        closed_below = (
            today["close"] < res * 1.002
        )  # closed below or just at resistance
        upper_wick_big = today["upper_ratio"] > 0.50

        if broke_above and (closed_below or upper_wick_big):
            score = 0
            reasons = []
            missed = []

            # Wick rejection
            if today["upper_ratio"] >= 0.70:
                score += 30
                reasons.append(
                    f"Strong upper wick ({today['upper_ratio']*100:.0f}% of range) — rejection"
                )
            elif today["upper_ratio"] >= 0.50:
                score += 18
                reasons.append(
                    f"Upper wick {today['upper_ratio']*100:.0f}% — possible rejection"
                )
            else:
                missed.append("Wick not dominant enough")

            # Closed below resistance
            if closed_below:
                score += 20
                reasons.append(f"Broke {res:.0f} but closed below — fake breakout")
            # PCR signal
            pcr_sig = get_pcr_signal(pcr)
            if pcr_sig["contrarian"] == "BUY_PE":
                score += pcr_sig["strength"] // 4
                reasons.append(f"PCR {pcr:.2f} — {pcr_sig['reason']}")
            # OI flow bearish
            if oi_score < -15:
                score += 15
                reasons.append(f"OI flow bearish (score {oi_score})")
            elif oi_score < 0:
                score += 7

            if score >= 40:
                strike_pe = atm if spot <= atm else atm + step
                mid, sl = _estimate_option_price(spot, strike_pe, vix, dte, "PE")
                signals.append(
                    {
                        "trap_type": "BUYER_TRAP",
                        "action": "BUY_PE",
                        "confidence": min(score + 20, 88),
                        "trigger_reasons": reasons,
                        "missed_reasons": missed,
                        "spot": spot,
                        "strike": strike_pe,
                        "key_level": res,
                        "entry_lo": mid * 0.9,
                        "entry_hi": mid * 1.1,
                        "target1": round(mid * 1.45, 0),
                        "target2": round(mid * 2.0, 0),
                        "stop_loss": sl,
                        "pcr": pcr,
                        "vix": vix,
                        "max_pain": max_pain,
                        "oi_flow_score": oi_score,
                    }
                )

    # ═══════════════════════════════════════════════════════════════════
    # 2. SELLER TRAP — breakdown below support that recovers (→ BUY CE)
    # ═══════════════════════════════════════════════════════════════════
    support_levels = [sr["prev_low"], sr["week_low"]]

    for sup in support_levels:
        if sup <= 0:
            continue
        broke_below = today["low"] < sup
        closed_above = today["close"] > sup * 0.998
        lower_wick_big = today["lower_ratio"] > 0.50

        if broke_below and (closed_above or lower_wick_big):
            score = 0
            reasons = []
            missed = []

            if today["lower_ratio"] >= 0.70:
                score += 30
                reasons.append(
                    f"Strong lower wick ({today['lower_ratio']*100:.0f}% of range) — absorption"
                )
            elif today["lower_ratio"] >= 0.50:
                score += 18
                reasons.append(
                    f"Lower wick {today['lower_ratio']*100:.0f}% — support held"
                )
            else:
                missed.append("Wick not large enough")

            if closed_above:
                score += 20
                reasons.append(
                    f"Pierced {sup:.0f} but recovered above — fake breakdown"
                )

            pcr_sig = get_pcr_signal(pcr)
            if pcr_sig["contrarian"] == "BUY_CE":
                score += pcr_sig["strength"] // 4
                reasons.append(f"PCR {pcr:.2f} — {pcr_sig['reason']}")

            if oi_score > 15:
                score += 15
                reasons.append(f"OI flow bullish (score +{oi_score})")
            elif oi_score > 0:
                score += 7

            if score >= 40:
                strike_ce = atm if spot >= atm else atm - step
                mid, sl = _estimate_option_price(spot, strike_ce, vix, dte, "CE")
                signals.append(
                    {
                        "trap_type": "SELLER_TRAP",
                        "action": "BUY_CE",
                        "confidence": min(score + 20, 88),
                        "trigger_reasons": reasons,
                        "missed_reasons": missed,
                        "spot": spot,
                        "strike": strike_ce,
                        "key_level": sup,
                        "entry_lo": mid * 0.9,
                        "entry_hi": mid * 1.1,
                        "target1": round(mid * 1.45, 0),
                        "target2": round(mid * 2.0, 0),
                        "stop_loss": sl,
                        "pcr": pcr,
                        "vix": vix,
                        "max_pain": max_pain,
                        "oi_flow_score": oi_score,
                    }
                )

    # ═══════════════════════════════════════════════════════════════════
    # 3. FAKE CANDLE — shooting star / hammer / pin bar
    # ═══════════════════════════════════════════════════════════════════
    if today["upper_ratio"] > 0.60 and today["body_ratio"] < 0.25:
        # Shooting star — bearish
        score = 55 + int(today["upper_ratio"] * 30)
        reasons = [
            f"Shooting star: upper wick {today['upper_ratio']*100:.0f}%, tiny body",
            "Classic institutional sell / fake breakout candle",
        ]
        if not today["is_bullish"]:
            score += 8
            reasons.append("Bearish close confirms")
        strike_pe = atm if spot <= atm else atm + step
        mid, sl = _estimate_option_price(spot, strike_pe, vix, dte, "PE")
        signals.append(
            {
                "trap_type": "FAKE_BREAKOUT",
                "action": "BUY_PE",
                "confidence": min(score, 82),
                "trigger_reasons": reasons,
                "missed_reasons": [],
                "spot": spot,
                "strike": strike_pe,
                "key_level": today["high"],
                "entry_lo": mid * 0.9,
                "entry_hi": mid * 1.1,
                "target1": round(mid * 1.4, 0),
                "target2": round(mid * 1.85, 0),
                "stop_loss": sl,
                "pcr": pcr,
                "vix": vix,
                "max_pain": max_pain,
                "oi_flow_score": oi_score,
            }
        )

    if today["lower_ratio"] > 0.60 and today["body_ratio"] < 0.25:
        # Hammer — bullish
        score = 55 + int(today["lower_ratio"] * 30)
        reasons = [
            f"Hammer / Pin bar: lower wick {today['lower_ratio']*100:.0f}%, tiny body",
            "Classic institutional buy / fake breakdown candle",
        ]
        if today["is_bullish"]:
            score += 8
            reasons.append("Bullish close confirms")
        strike_ce = atm if spot >= atm else atm - step
        mid, sl = _estimate_option_price(spot, strike_ce, vix, dte, "CE")
        signals.append(
            {
                "trap_type": "FAKE_BREAKDOWN",
                "action": "BUY_CE",
                "confidence": min(score, 82),
                "trigger_reasons": reasons,
                "missed_reasons": [],
                "spot": spot,
                "strike": strike_ce,
                "key_level": today["low"],
                "entry_lo": mid * 0.9,
                "entry_hi": mid * 1.1,
                "target1": round(mid * 1.4, 0),
                "target2": round(mid * 1.85, 0),
                "stop_loss": sl,
                "pcr": pcr,
                "vix": vix,
                "max_pain": max_pain,
                "oi_flow_score": oi_score,
            }
        )

    # ═══════════════════════════════════════════════════════════════════
    # 4. LIQUIDITY SWEEP — equal highs/lows swept then reversed
    # ═══════════════════════════════════════════════════════════════════
    if len(candles) >= 5:
        prev_candles = candles[1:6]  # 5 candles before today
        equal_high_tolerance = sr["avg_range"] * 0.15

        # Equal highs sweep (liquidity above — bearish after sweep)
        recent_highs = [c["high"] for c in prev_candles]
        max_h = max(recent_highs)
        eq_highs = [h for h in recent_highs if abs(h - max_h) < equal_high_tolerance]
        if len(eq_highs) >= 2 and today["high"] > max_h and today["close"] < max_h:
            score = 68
            signals.append(
                {
                    "trap_type": "LIQUIDITY_SWEEP_HIGH",
                    "action": "BUY_PE",
                    "confidence": score,
                    "trigger_reasons": [
                        f"Equal highs at {max_h:.0f} swept — liquidity grab",
                        f"Closed back below {max_h:.0f} after sweeping — bearish",
                        "Institutional pattern: sweep stops → reverse",
                    ],
                    "missed_reasons": [],
                    "spot": spot,
                    "strike": atm + step,
                    "key_level": max_h,
                    "entry_lo": 0,
                    "entry_hi": 0,
                    "target1": 0,
                    "target2": 0,
                    "stop_loss": 0,
                    "pcr": pcr,
                    "vix": vix,
                    "max_pain": max_pain,
                    "oi_flow_score": oi_score,
                }
            )

        # Equal lows sweep (liquidity below — bullish after sweep)
        recent_lows = [c["low"] for c in prev_candles]
        min_l = min(recent_lows)
        eq_lows = [l for l in recent_lows if abs(l - min_l) < equal_high_tolerance]
        if len(eq_lows) >= 2 and today["low"] < min_l and today["close"] > min_l:
            score = 68
            signals.append(
                {
                    "trap_type": "LIQUIDITY_SWEEP_LOW",
                    "action": "BUY_CE",
                    "confidence": score,
                    "trigger_reasons": [
                        f"Equal lows at {min_l:.0f} swept — stop-hunt complete",
                        f"Recovered above {min_l:.0f} — institutional buy",
                        "Smart money pattern: sweep lows → long entry",
                    ],
                    "missed_reasons": [],
                    "spot": spot,
                    "strike": atm - step,
                    "key_level": min_l,
                    "entry_lo": 0,
                    "entry_hi": 0,
                    "target1": 0,
                    "target2": 0,
                    "stop_loss": 0,
                    "pcr": pcr,
                    "vix": vix,
                    "max_pain": max_pain,
                    "oi_flow_score": oi_score,
                }
            )

    # Deduplicate: keep highest confidence per action
    seen: Dict[str, Dict] = {}
    for sig in signals:
        key = sig["action"]
        if key not in seen or sig["confidence"] > seen[key]["confidence"]:
            seen[key] = sig
    return list(seen.values())


def save_signals(index: str, raw_signals: List[Dict]):
    """Persist detected signals to TrapSignal, expiring old ones first."""
    from .models import TrapSignal

    if not raw_signals:
        return

    # Page views (War Room, Run Now) also call this. Off-session the candles
    # are the last session's, so a "trap" saved now is a stale BUY shown as
    # ACTIVE on a weekend/holiday (18 Oct 2026, Sunday). Save only in session.
    try:
        from marketdata.holidays import entry_block_reason

        if entry_block_reason():
            return
    except Exception:
        pass

    now = timezone.now()

    # Expire signals older than 45 min
    TrapSignal.objects.filter(
        index=index.upper(),
        status="ACTIVE",
        created_at__lt=now - timedelta(minutes=45),
    ).update(status="EXPIRED")

    # Avoid duplicates within 30 min
    for sig in raw_signals:
        recent = TrapSignal.objects.filter(
            index=index.upper(),
            trap_type=sig["trap_type"],
            action=sig["action"],
            status="ACTIVE",
            created_at__gte=now - timedelta(minutes=30),
        ).exists()
        if recent:
            continue

        TrapSignal.objects.create(
            index=index.upper(),
            trap_type=sig["trap_type"],
            action=sig["action"],
            confidence=sig["confidence"],
            spot=sig["spot"],
            strike=sig["strike"],
            key_level=sig.get("key_level", 0),
            entry_lo=sig.get("entry_lo", 0),
            entry_hi=sig.get("entry_hi", 0),
            target1=sig.get("target1", 0),
            target2=sig.get("target2", 0),
            stop_loss=sig.get("stop_loss", 0),
            pcr_at_signal=sig.get("pcr", 1.0),
            vix_at_signal=sig.get("vix", 0),
            max_pain=sig.get("max_pain", 0),
            trigger_reasons=sig.get("trigger_reasons", []),
            missed_reasons=sig.get("missed_reasons", []),
            oi_flow_score=sig.get("oi_flow_score", 0),
            expires_at=now + timedelta(minutes=45),
        )
