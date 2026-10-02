"""
Overnight Big-Move Forecaster — Phase A (pre-open structural read).

What it does
────────────
While the market is closed (evening → next morning), reads the LAST COMPLETED
session's full option chain from the stored OISnapshot captures plus prior-day
captures and daily candles, and produces a pre-open "big move" risk map for the
NEXT session:

  • OI walls (heaviest CE / PE OI strike)
  • Max-pain magnet distance
  • PCR level
  • CE-OI-above vs PE-OI-below band asymmetry (±3%)
  • Day-over-day OI build-up near the money (call wall / put floor growth)
  • Near-ATM IV skew (put IV premium over call IV = fear)
  • VIX level/trend
  • Trend stretch (close vs EMA21) and recent candle structure

It scores each into BULLISH / BEARISH / NEUTRAL using the EXACT SAME
`_sig(...)` shape the master signal engine uses, so the result plugs straight
into `compute_master_signal` as an extra sub-signal (key `overnight`) with no
new schema.

Why this exists
───────────────
On days like 2026-09-24 (NIFTY −1.7% after a 3-day run into the 23500 CE wall),
the live-only sub-signals had no memory of the evening chain that set up the
move. This module gives the signal engine that pre-load so the bias exists
from the open, and (via marketdata.storm_day) turns into a STRONG signal as
soon as the open confirms it.

Important honesty note: an evening chain only produces a *lean* (many prior big
falls show a structurally NEUTRAL evening — today included). The actual HIGH-
confidence signal is the live early-session confirmation in marketdata.storm_day.
"""

from __future__ import annotations

import logging
import math
from datetime import time as _time
from typing import Dict, List, Optional

from django.core.cache import cache
from django.db.models import Max

logger = logging.getLogger(__name__)

_INDICES = ("NIFTY", "SENSEX", "BANKNIFTY")
_BAND_PCT = 0.03          # ±3% near-the-money band for OI asymmetry
_IVSKEW_BAND_PCT = 0.015  # ±1.5% band for near-ATM IV skew
_CACHE_TTL = 6 * 3600     # forecast only changes at the day boundary

# Sub-signal weights (stays modest so the overnight lean tilts, not dominates)
_W_NEUTRAL = 8   # PCR / OI walls reuse master engine's own weights
_W_BAND = 6
_W_SKEW = 5
_W_BUILD = 4
_W_STRETCH = 5


# ─────────────────────────────────────────────────────────────────────
# Data access
# ─────────────────────────────────────────────────────────────────────


def _today():
    import pytz
    import datetime

    return datetime.datetime.now(pytz.timezone("Asia/Kolkata")).date()


def _ist_now():
    import pytz
    import datetime

    return datetime.datetime.now(pytz.timezone("Asia/Kolkata"))


def _group_snapshots(rows):
    """Group OISnapshot rows by capture minute → {minute_str: [rows]}."""
    from collections import defaultdict

    import pytz

    ist = pytz.timezone("Asia/Kolkata")
    snaps = defaultdict(list)
    for r in rows:
        snaps[r.timestamp.astimezone(ist).strftime("%H:%M")].append(r)
    return snaps


def latest_snapshot(index: str) -> Optional[dict]:
    """
    Return the best late-session snapshot of the last COMPLETED trading day.

    Returns {date, time_str, spot, max_pain, pcr, rows, expiries} or None.
    Picks the latest-minute capture on the most recent day (before today) that
    contains a full chain (≥ 15 strikes).
    """
    from traps.models import OISnapshot

    idx = index.upper()
    qs = OISnapshot.objects.filter(index=idx)
    last_dt = qs.exclude(timestamp__date=_today()).aggregate(m=Max("timestamp"))["m"]
    if not last_dt:
        return None
    day = last_dt.date()
    rows = list(qs.filter(timestamp__date=day).order_by("timestamp"))
    if not rows:
        return None
    snaps = _group_snapshots(rows)
    for minute in reversed(sorted(snaps)):
        group = snaps[minute]
        if len(group) >= 15:
            expires = sorted({r.expiry for r in group if r.expiry})
            return {
                "date": day,
                "time_str": minute,
                "spot": float(group[0].spot or 0),
                "max_pain": float(group[0].max_pain or 0),
                "pcr": float(group[0].pcr_overall or 1.0),
                "rows": group,
                "expiries": expires,
            }
    return None


def _snapshot_on(index: str, day) -> Optional[dict]:
    """Same as latest_snapshot but pinned to a specific date."""
    from traps.models import OISnapshot

    rows = list(
        OISnapshot.objects.filter(index=index.upper(), timestamp__date=day)
        .order_by("timestamp")
    )
    if not rows:
        return None
    snaps = _group_snapshots(rows)
    for minute in reversed(sorted(snaps)):
        group = snaps[minute]
        if len(group) >= 15:
            return {
                "date": day,
                "time_str": minute,
                "spot": float(group[0].spot or 0),
                "max_pain": float(group[0].max_pain or 0),
                "pcr": float(group[0].pcr_overall or 1.0),
                "rows": group,
            }
    return None


def _get_vix(index: str, day) -> Optional[float]:
    """VIX for a day: MarketRecord 1d → VIXIndicator → ATM call IV in chain."""
    try:
        from marketdata.models import MarketRecord

        row = (
            MarketRecord.objects.filter(index=index.upper(), interval="1d", date=day)
            .order_by("-date")
            .first()
        )
        if row and row.vix:
            return float(row.vix)
    except Exception:
        pass
    try:
        from marketdata.models_indicators import VIXIndicator

        v = VIXIndicator.objects.filter(date__lte=day).order_by("-date").first()
        if v and v.vix_value:
            return float(v.vix_value)
    except Exception:
        pass
    return None


def _daily_candles(index: str, days: int = 26) -> List[dict]:
    from marketdata.models import MarketRecord

    rows = list(
        MarketRecord.objects.filter(index=index.upper(), interval="1d")
        .order_by("-date")[:days]
        .values("date", "open", "high", "low", "close")
    )
    rows.reverse()
    return [
        {
            "date": r["date"],
            "open": float(r["open"]),
            "high": float(r["high"]),
            "low": float(r["low"]),
            "close": float(r["close"]),
            "range": float(r["high"]) - float(r["low"]),
        }
        for r in rows
    ]


def _ema(values, period: int) -> Optional[float]:
    if not values:
        return None
    k = 2 / (period + 1)
    e = values[0]
    for v in values[1:]:
        e = v * k + e * (1 - k)
    return e


# ─────────────────────────────────────────────────────────────────────
# Sub-signal builders (master-engine compatible `_sig` shape)
# ─────────────────────────────────────────────────────────────────────


def _sig(name, key, bias, value, reason, score):
    return {
        "name": name,
        "key": key,
        "bias": bias,
        "value": value,
        "reason": reason,
        "score": score,
        "weight": abs(score),
        "base_weight": abs(score),
    }


def _band_signal(call_above: float, put_below: float) -> Optional[dict]:
    """NEAR-money OI asymmetry: CE OI above spot vs PE OI below spot (±3%)."""
    if not (call_above > 0 and put_below > 0):
        return None
    if call_above > put_below * 1.20:
        return _sig(
            "Overnight OI Band",
            "overnight",
            "BEARISH",
            f"CE↑{call_above/1e6:.1f}M vs PE↓{put_below/1e6:.1f}M",
            "Call OI above spot clearly outweighs put OI below — supply sits right "
            "overhead, downside bias into the next session.",
            -_W_BAND,
        )
    if put_below > call_above * 1.20:
        return _sig(
            "Overnight OI Band",
            "overnight",
            "BULLISH",
            f"PE↓{put_below/1e6:.1f}M vs CE↑{call_above/1e6:.1f}M",
            "Put OI below spot clearly outweighs call OI above — a solid floor, "
            "upside bias into the next session.",
            _W_BAND,
        )
    return _sig(
        "Overnight OI Band",
        "overnight",
        "NEUTRAL",
        f"CE↑{call_above/1e6:.1f}M vs PE↓{put_below/1e6:.1f}M",
        "Near-money OI balanced above/below — no band edge.",
        0,
    )


def _skew_signal(skew: Optional[float]) -> Optional[dict]:
    if skew is None:
        return None
    if skew >= 0.10:
        return _sig(
            "IV Skew",
            "overnight",
            "BEARISH",
            f"{skew*100:.0f}%",
            "Put IV trades at a big premium to call IV near ATM — hedgers are "
            "buying protection, a classic fear/fade signal for the next session.",
            -_W_SKEW,
        )
    if skew <= -0.05:
        return _sig(
            "IV Skew",
            "overnight",
            "BULLISH",
            f"{skew*100:.0f}%",
            "Call IV unusually rich vs puts near ATM — bullish flow / squeeze "
            "demand loading into the next session.",
            _W_SKEW,
        )
    return _sig(
        "IV Skew",
        "overnight",
        "NEUTRAL",
        f"{skew*100:.0f}%",
        "Near-ATM IV balance — no fear premium either way.",
        0,
    )


def _oi_build_signal(call_build_pct, put_build_pct) -> Optional[dict]:
    """Day-over-day OI growth near the money (call wall / put floor)."""
    notes = []
    if call_build_pct is None and put_build_pct is None:
        return None
    if call_build_pct is not None:
        notes.append(f"CE-above {call_build_pct:+.0f}%")
    if put_build_pct is not None:
        notes.append(f"PE-below {put_build_pct:+.0f}%")
    val = " · ".join(notes)
    if (call_build_pct or 0) >= 8:
        return _sig(
            "OI Build (D/D)",
            "overnight",
            "BEARISH",
            val,
            "Call OI near the money surged overnight — fresh call-building into resistance hardens the ceiling above.",
            -_W_BUILD,
        )
    if (put_build_pct or 0) >= 8:
        return _sig(
            "OI Build (D/D)",
            "overnight",
            "BULLISH",
            val,
            "Put OI near the money surged overnight — a fresh floor being laid "
            "directly under price.",
            _W_BUILD,
        )
    return _sig(
        "OI Build (D/D)",
        "overnight",
        "NEUTRAL",
        val,
        "No meaningful near-money OI build between sessions.",
        0,
    )


def _stretch_signal(close: float, ema21: Optional[float], ema9: Optional[float]) -> Optional[dict]:
    if not (close and ema21):
        return None
    dist = (close - ema21) / ema21
    if dist >= 0.030:
        return _sig(
            "Trend Stretch",
            "overnight",
            "BEARISH",
            f"{dist*100:.1f}% vs EMA21",
            f"Close {dist*100:.1f}% above EMA21 ({ema21:,.0f}) — overextended after "
            "a run, mean-reversion risk into the next session.",
            -_W_STRETCH,
        )
    if dist <= -0.025:
        return _sig(
            "Trend Stretch",
            "overnight",
            "BULLISH",
            f"{dist*100:.1f}% vs EMA21",
            f"Close {abs(dist)*100:.1f}% below EMA21 ({ema21:,.0f}) — deeply sold, "
            "snap-back risk into the next session.",
            _W_STRETCH,
        )
    return _sig(
        "Trend Stretch",
        "overnight",
        "NEUTRAL",
        f"{dist*100:.1f}% vs EMA21",
        "Close in equilibrium with EMA21 — no overextension.",
        0,
    )


# ─────────────────────────────────────────────────────────────────────
# Core forecast
# ─────────────────────────────────────────────────────────────────────


def _aggregate(signals: List[Optional[dict]], spot: float) -> dict:
    sigs = [s for s in signals if s is not None]
    bull = sum(s["score"] for s in sigs if s["score"] > 0)
    bear = sum(-s["score"] for s in sigs if s["score"] < 0)
    net = bull - bear
    if net > 5:
        lean = "BULLISH"
    elif net < -6:
        lean = "BEARISH"
    else:
        lean = "NEUTRAL"
    total_abs = bull + bear or 1
    return {
        "signals": sigs,
        "net_score": net,
        "bull_score": round(bull / total_abs * 100),
        "bear_score": round(bear / total_abs * 100),
        "lean": lean,
        "active_bear": [s for s in sigs if s["score"] < 0],
        "active_bull": [s for s in sigs if s["score"] > 0],
    }


def _expected_move(spot: float, rows, band_pct: float = 0.025) -> Optional[dict]:
    """Expected next-session move from near-ATM straddle footprint."""
    if not spot:
        return None
    band = [r for r in rows if r.strike and spot * (1 - band_pct) <= r.strike <= spot * (1 + band_pct)]
    if not band:
        return None
    straddles = [
        (r.call_ltp or 0) + (r.put_ltp or 0)
        for r in band
        if (r.call_ltp or 0) > 0 and (r.put_ltp or 0) > 0
    ]
    if not straddles:
        return None
    b = sorted(straddles)[len(straddles) // 2]  # median
    return {
        "pts": round(b, 1),
        "pct": round(b / spot * 100, 2),
        "band_pct": int(band_pct * 100),
    }


def forecast(index: str, force_refresh: bool = False) -> Optional[dict]:
    """
    Phase A — compute & cache the overnight structural forecast for *index*.

    Returns a plain dict (safe for templates & JSON) or None when the stored
    chain is unavailable. Cached in Redis under `overnight:{index}`.
    """
    import pytz

    idx = index.upper()
    cache_key = f"overnight:{idx}"
    if not force_refresh:
        cached = cache.get(cache_key)
        if cached:
            return cached

    snap = latest_snapshot(idx)
    if not snap:
        return None
    spot = snap["spot"]
    if not spot:
        return None

    rows = snap["rows"]
    max_pain = snap["max_pain"]
    pcr = snap["pcr"]
    vix = _get_vix(idx, snap["date"])

    # top OI walls (whole board)
    def _top(rows, oi_key, n=3):
        return sorted(
            [(r.strike, float(r.call_oi or 0) if oi_key == "call_oi" else float(r.put_oi or 0)) for r in rows if (getattr(r, oi_key) or 0) > 0],
            key=lambda x: -x[1],
        )[:n]

    top_call_oi = [{"strike": s, "oi": o} for s, o in _top(rows, "call_oi")]
    top_put_oi = [{"strike": s, "oi": o} for s, o in _top(rows, "put_oi")]

    # near-money band asymmetry (±3%)
    above = [r for r in rows if r.strike and spot < r.strike <= spot * (1 + _BAND_PCT)]
    below = [r for r in rows if r.strike and spot * (1 - _BAND_PCT) <= r.strike < spot]
    call_above = sum(float(r.call_oi or 0) for r in above)
    put_below = sum(float(r.put_oi or 0) for r in below)

    # near-ATM IV skew (±1.5%)
    skew = None
    skew_vals = []
    for r in rows:
        if not r.strike:
            continue
        if spot * (1 - _IVSKEW_BAND_PCT) <= r.strike <= spot * (1 + _IVSKEW_BAND_PCT):
            if (r.call_iv or 0) > 0 and (r.put_iv or 0) > 0:
                skew_vals.append((r.put_iv - r.call_iv) / r.call_iv)
    if len(skew_vals) >= 3:
        skew = sum(skew_vals) / len(skew_vals)

    # day-over-day near-money OI build (±3% band vs the prior session)
    call_build_pct = put_build_pct = None
    prev = _prev_session_snap(idx, snap["date"])
    if prev:
        prev_above = [
            r
            for r in prev["rows"]
            if r.strike and spot * 0.97 <= r.strike <= spot * 1.03
        ]
        cur_above = [
            r for r in rows if r.strike and spot * 0.97 <= r.strike <= spot * 1.03
        ]
        s_prev_call = sum(float(r.call_oi or 0) for r in prev_above)
        s_prev_put = sum(float(r.put_oi or 0) for r in prev_above)
        s_cur_call = sum(float(r.call_oi or 0) for r in cur_above)
        s_cur_put = sum(float(r.put_oi or 0) for r in cur_above)
        if s_prev_call > 0:
            call_build_pct = (s_cur_call - s_prev_call) / s_prev_call * 100
        if s_prev_put > 0:
            put_build_pct = (s_cur_put - s_prev_put) / s_prev_put * 100

    # trend stretch from daily candles
    candles = _daily_candles(idx)
    closes = [c["close"] for c in candles]
    ema21 = _ema(closes, 21) if len(closes) >= 21 else None
    ema9 = _ema(closes, 9) if len(closes) >= 9 else None
    last_close = closes[-1] if closes else None

    # streak context (for UI detail only)
    dir_ = None
    streak = 0
    if len(candles) >= 2:
        for i in range(len(candles) - 1, 0, -1):
            chg = candles[i]["close"] - candles[i - 1]["close"]
            d = 1 if chg > 0 else (-1 if chg < 0 else 0)
            if dir_ is None:
                dir_ = d
            if d == dir_ and d != 0:
                streak += 1
            else:
                break

    # ── sub-signals (reuse master engine builders where possible) ──
    from marketdata.master_signal_engine import (
        _build_maxpain_signal,
        _build_oi_signal,
        _build_pcr_signal,
        _build_vix_signal,
    )

    signals: List[Optional[dict]] = [
        _build_pcr_signal(pcr),
        _build_oi_signal(top_call_oi, top_put_oi, spot),
        _build_maxpain_signal(max_pain, spot),
        _build_vix_signal(vix) if vix else None,
        _band_signal(call_above, put_below),
        _skew_signal(skew),
        _oi_build_signal(call_build_pct, put_build_pct),
        _stretch_signal(last_close, ema21, ema9),
    ]
    agg = _aggregate(signals, spot)

    # storm level (0..3) — count decisive confirmations on the dominant side
    decisive = [s for s in agg["active_bear"] if s["score"] <= -_W_SKEW]
    storm_level = min(len(decisive), 3)

    exp_move = _expected_move(spot, rows)

    # Pre-market kill gates: what to watch at the open to TURN the lean into
    # a tradeable storm day.
    ce_wall = top_call_oi[0]["strike"] if top_call_oi else None
    pe_wall = top_put_oi[0]["strike"] if top_put_oi else None
    gates = _open_gates(spot, max_pain, pcr, ce_wall, pe_wall, agg["lean"])

    result = {
        "index": idx,
        "as_of": f"{snap['date']} {snap['time_str']} IST",
        "source_date": str(snap["date"]),
        "lean": agg["lean"],
        "net_score": agg["net_score"],
        "bull_score": agg["bull_score"],
        "bear_score": agg["bear_score"],
        "storm_level": storm_level,
        "spot_close": round(spot, 1),
        "max_pain": int(max_pain) if max_pain else None,
        "pcr": round(pcr, 2) if pcr else None,
        "vix": round(vix, 2) if vix else None,
        "mp_spread_pct": round((1 - spot / max_pain) * 100, 2) if max_pain else None,
        "expected_move": exp_move,
        "ce_wall": ce_wall,
        "pe_wall": pe_wall,
        "call_above_oi": int(call_above),
        "put_below_oi": int(put_below),
        "iv_skew": round(skew, 3) if skew is not None else None,
        "call_build_pct": round(call_build_pct, 1) if call_build_pct is not None else None,
        "put_build_pct": round(put_build_pct, 1) if put_build_pct is not None else None,
        "trend": {
            "ema21": round(ema21, 1) if ema21 else None,
            "stretch_pct": round((last_close - ema21) / ema21 * 100, 2) if last_close and ema21 else None,
            "streak": streak,
            "streak_dir": ("UP" if dir_ == 1 else "DOWN") if dir_ else None,
        },
        "gates": gates,
        "signals": [{"label": s.get("name", s.get("label")), "key": s["key"], "bias": s["bias"], "score": s["score"], "reason": s["reason"]} for s in agg["signals"]],
    }
    cache.set(cache_key, result, _CACHE_TTL)
    return result


def _prev_session_snap(index: str, day) -> Optional[dict]:
    """Find the OISnapshot session strictly before `day` (a prior trading day)."""
    from traps.models import OISnapshot

    prev = (
        OISnapshot.objects.filter(index=index.upper(), timestamp__date__lt=day)
        .aggregate(m=Max("timestamp"))
        ["m"]
    )
    if not prev:
        return None
    return _snapshot_on(index, prev.date())


def _open_gates(spot, max_pain, pcr, ce_wall, pe_wall, lean) -> List[dict]:
    gates = [
        {
            "key": "GAP",
            "label": "Opening gap in lean direction",
            "met": None,
            "check": (
                "Price opens below yesterday close and stays there 15 min"
                if lean == "BEARISH"
                else "Price opens above yesterday close and holds"
            ),
        },
        {
            "key": "NO_RECLAIM",
            "label": "No reclaim of prior close",
            "met": None,
            "check": "Spot stays under prior close (bear) / above prior close (bull) mid-morning",
        },
        {
            "key": "DOUBLE_TRIGGER",
            "label": "Second trigger fires",
            "met": None,
            "check": "Break prior session low (bear) / high (bull) OR sustained directional velocity",
        },
    ]
    if max_pain:
        gates.append(
            {
                "key": "MAXPAIN",
                "label": "Max-pain alignment",
                "met": None,
                "check": f"Spot moves toward/through max pain {int(max_pain):,} opposite lean",
            }
        )
    if pcr:
        gates.append(
            {
                "key": "PCR",
                "label": "PCR goes with the move",
                "met": None,
                "check": "Live PCR collapses <0.85 (bear) / lifts >1.05 (bull)",
            }
        )
    return gates


def sub_signal(index: str) -> Optional[dict]:
    """
    Master-engine-compatible `_sig` for the overnight lean (weight ±6).
    Returns None when no evening-chain data exists. Pre-open / off-hours only
    opinion; during a confirmed storm it is superseded by storm_day.sub_signal().
    """
    fc = forecast(index)
    if not fc or fc["lean"] == "NEUTRAL":
        return None
    bias = fc["lean"]
    score = 6 if bias == "BULLISH" else -6
    return _sig(
        "Overnight OI",
        "overnight",
        bias,
        f"{fc['lean']} · net {fc['net_score']:+d}",
        f"Evening-chain pre-load: {len(fc['signals'])} signals, {fc['bull_score']}% bull / "
        f"{fc['bear_score']}% bear. Expected move {fc['expected_move']['pts'] if fc['expected_move'] else '--'} pts.",
        score,
    )