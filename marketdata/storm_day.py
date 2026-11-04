"""
Storm-Day confirmation engine — Phase B (live intra-session).

Turns the Phase A overnight lean (marketdata.overnight_engine) into a loose
STORM confirmation during the session by watching 6 live gates:

  GAP        opening gap in the lean direction
  NO_RECLAIM price fails to reclaim the prior close after the gap
  VELOCITY   sharp recent move from the big-move-watchdog tick history
  BREAK      prior session low (bear) / high (bull) taken out
  PCR        live PCR goes with the move (<0.85 bear / >1.05 bull)
  MAXPAIN    price pushed past max pain into the lean direction

When a bear gate set confirms (NO_RECLAIM + one of GAP/VELOCITY/BREAK), the
engine emits a STRONG PE sub-signal (weight ±12) straight into
`compute_master_signal` — so the master engine's own confidence math upgrades
the recommendation and the Daily Setup shows a Storm Watch banner. This is what
missed on 2026-09-24: nothing watched the evening chain + open together.
"""

from __future__ import annotations

import logging
from typing import Dict, List, Optional

from django.core.cache import cache

logger = logging.getLogger(__name__)

_GAP_PCT = 0.25            # % opening gap needed
_VELOCITY_PCT = 0.30       # % move in ≤15 min (same as big_move_watchdog)
_PCR_BEAR = 0.85
_PCR_BULL = 1.05
_MP_GAP_PCT = 0.5          # % past max pain needed
_CONFIRMED_W = 12          # storm sub-signal weight (master uses 4-10 others)
_MAX_CACHE_AGE_S = 180     # data freshness to evaluate live gates
_STATE_CACHE_S = 30        # storm_state is called by every master-signal compute


def _ist_now():
    import pytz
    import datetime

    return datetime.datetime.now(pytz.timezone("Asia/Kolkata"))


def _market_open(now_ist=None) -> bool:
    n = now_ist or _ist_now()
    mins = n.hour * 60 + n.minute
    return n.weekday() < 5 and 555 <= mins <= 930  # 9:15–15:30 IST


def _prev_session(index: str) -> Optional[dict]:
    """Last COMPLETED sessions's daily candle (date strictly before today)."""
    from marketdata.models import MarketRecord

    row = (
        MarketRecord.objects.filter(
            index=index.upper(), interval="1d", date__lt=_ist_now().date()
        )
        .order_by("-date")
        .first()
    )
    if not row:
        return None
    return {
        "date": row.date,
        "open": float(row.open),
        "high": float(row.high),
        "low": float(row.low),
        "close": float(row.close),
    }


def _live(index: str) -> dict:
    from optionchain import data_cache

    dc = data_cache.get(index.upper()) or {}
    return {
        "spot": float(dc.get("spot") or 0),
        "day_open": float(dc.get("day_open") or 0),
        "day_high": float(dc.get("day_high") or 0),
        "day_low": float(dc.get("day_low") or 0),
        "prev_close": float(dc.get("prev_close") or 0),
        "change_pct": float(dc.get("change_pct") or 0),
        "pcr": float(dc.get("pcr")) if dc.get("pcr") is not None else None,
        "max_pain": float(dc.get("max_pain") or 0),
        "age_s": float(data_cache.get_age(index.upper()) or 999),
        "status": dc.get("status"),
    }


def _velocity(index: str, window: int = 900, min_age: int = 480) -> Optional[dict]:
    """
    Best recent index move from the big-move-watchdog 15-min rolling history
    (Redis key bmw:hist:{index}). Returns {pct, mins, spot, base} or None.
    """
    import time

    key = f"bmw:hist:{index.upper()}"
    now = time.time()
    hist = [
        (t, s) for (t, s) in (cache.get(key) or []) if now - t <= window
    ]
    if not hist:
        return None
    best = None
    for t, s in hist:
        if now - t >= 300:  # at least 5 min apart
            for t2, s2 in hist:
                if 0 < (t2 - t) <= 900:
                    pct = (s2 - s) / s * 100
                    if best is None or abs(pct) > best["abs"]:
                        best = {
                            "pct": pct,
                            "abs": abs(pct),
                            "mins": (t2 - t) / 60,
                            "spot": s2,
                            "base": s,
                        }
    return best


def _gate(kind, label, met, value, detail):
    return {"key": kind, "label": label, "met": met, "value": value, "detail": detail}


def storm_state(index: str) -> dict:
    """
    Evaluate live storm gates. Always returns a full dict (registry + UI safe).

    If the market is closed or the data feed is stale, gates are left `None`
    and `confirmed` is False — no fabricated confirmations off-market.
    """
    idx = index.upper()
    _cache_key = f"storm:state:{idx}"
    _cached = cache.get(_cache_key)
    if _cached:
        return _cached
    now = _ist_now()
    open_now = _market_open(now)
    live = _live(idx)
    prev = _prev_session(idx)
    velo = _velocity(idx)

    spot = live["spot"]
    gates: List[dict] = []
    side = None
    confirmed = False
    fresh = open_now and live["age_s"] <= _MAX_CACHE_AGE_S and prev is not None and spot > 0

    if fresh:
        prev_close = live["prev_close"]
        gap_pct = (live["day_open"] - prev_close) / prev_close * 100 if prev_close else 0
        gap_down = gap_pct <= -_GAP_PCT
        gap_up = gap_pct >= _GAP_PCT
        no_reclaim_bear = spot < prev_close and spot < live["day_open"]
        no_reclaim_bull = spot > prev_close and spot > live["day_open"]
        vel_pct = velo["pct"] if velo else None
        vel_bear = vel_pct is not None and vel_pct <= -_VELOCITY_PCT
        vel_bull = vel_pct is not None and vel_pct >= _VELOCITY_PCT
        low_break = spot < prev["low"]
        high_break = spot > prev["high"]
        pcr_bear = live["pcr"] is not None and live["pcr"] <= _PCR_BEAR
        pcr_bull = live["pcr"] is not None and live["pcr"] >= _PCR_BULL
        mp_pull = bool(
            live["max_pain"]
            and abs(spot - live["max_pain"]) / live["max_pain"] * 100 >= _MP_GAP_PCT
        )

        gates = [
            _gate(
                "GAP",
                "Opening gap",
                gap_down or gap_up,
                f"{gap_pct:+.2f}%",
                "Gapped down — supply at open" if gap_down else ("Gapped up — demand at open" if gap_up else "No significant gap"),
            ),
            _gate(
                "NO_RECLAIM",
                "Price rejects prior close",
                no_reclaim_bear or no_reclaim_bull,
                f"spot {spot:,.0f} vs close {prev_close:,.0f}",
                "Selling into bounces below close" if no_reclaim_bear else ("Strong bids above close" if no_reclaim_bull else "Trading across prior close"),
            ),
            _gate(
                "VELOCITY",
                "Directional velocity",
                vel_bear or vel_bull,
                f"{vel_pct:+.2f}% / {velo['mins']:.0f} min" if vel_pct is not None else "--",
                "Sharp one-directional move (15-min window)" if vel_bear or vel_bull else ("No big recent move" if vel_pct is not None else "No velocity feed"),
            ),
            _gate(
                "BREAK",
                "Prior session range",
                low_break or high_break,
                f"prev H {prev['high']:,.0f} · L {prev['low']:,.0f}",
                "Prior low taken out (bear)" if low_break else ("Prior high taken out (bull)" if high_break else "Prior range intact"),
            ),
            _gate(
                "PCR",
                "PCR confirms the move",
                pcr_bear or pcr_bull,
                f"{live['pcr']:.2f}" if live["pcr"] is not None else "--",
                "Call-heavy — pain in puts" if pcr_bear else ("Put-heavy — pain in calls" if pcr_bull else "PCR not aligned"),
            ),
            _gate(
                "MAXPAIN",
                "Past max pain",
                mp_pull,
                f"mp {live['max_pain']:,.0f} · spot {spot:,.0f}" if live["max_pain"] else "--",
                "Spot beyond max pain — gravity in move direction" if mp_pull else "At/near max pain",
            ),
        ]

        bear_core = no_reclaim_bear and (gap_down or vel_bear or low_break)
        bull_core = no_reclaim_bull and (gap_up or vel_bull or high_break)
        if bear_core:
            confirmed, side = True, "PE"
        elif bull_core:
            confirmed, side = True, "CE"

    level = sum(1 for g in gates if g["met"]) if fresh else 0

    return {
        "index": idx,
        "as_of": now.strftime("%Y-%m-%d %H:%M"),
        "market_open": open_now,
        "data_fresh": fresh,
        "confirmed": confirmed,
        "side": side,                       # 'PE' bear storm / 'CE' bull storm
        "level": level,                     # 0..6 met gates
        "strength": "STRONG" if (confirmed and level >= 2) else ("MODERATE" if confirmed else "OFF"),
        "gates": gates,
        "headline": (
            f"{'BEAR' if side == 'PE' else 'BULL'} STORM — {('PE' if side == 'PE' else 'CE')} confirmed ({level}/6 gates)"
            if confirmed
            else "No storm confirmed"
        ),
        "velocity": velo,
        "prev_session": prev,
        "live": {k: live[k] for k in ("spot", "day_open", "prev_close", "change_pct", "pcr", "max_pain")},
    }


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


def sub_signal(index: str) -> Optional[dict]:
    """
    Master-engine compatible sub-signal for index.

    CONFIRMED storm  → strong ∓12 (dominates, flips direction decisively)
    No storm        → Phase A overnight lean ∓6 (or None when no chain data)
    """
    st = storm_state(index)
    if st["confirmed"] and st["side"]:
        side = st["side"]
        bias = "BEARISH" if side == "PE" else "BULLISH"
        score = -_CONFIRMED_W if side == "PE" else _CONFIRMED_W
        return _sig(
            "Storm-Day",
            "storm",
            bias,
            f"{bias} · {st['level']}/6 gates · {st['strength']}",
            f"{st['headline']}. Gates met: {', '.join(g['key'] for g in st['gates'] if g['met'])}. "
            f"Buy {'PUT' if side == 'PE' else 'CALL'} with high conviction.",
            score,
        )
    from marketdata.overnight_engine import sub_signal as _overnight_sub

    return _overnight_sub(index)


def alert_if_confirmed(index: str) -> Optional[str]:
    """
    Fire a Telegram alert ONCE per side per day when a storm confirms.
    Intended to be called from the every-minute big_move_watchdog task
    (keeps Telegram traffic off the HTTP request path).
    """
    idx = index.upper()
    st = storm_state(idx)
    if not st["confirmed"] or not st["side"]:
        return None
    dedup = f"storm:fired:{idx}:{_ist_now().date()}:{st['side']}"
    if cache.get(dedup):
        return None
    try:
        from accounts.telegram_service import broadcast_to_index

        text = (
            f"🌩 STORM ALERT {idx}\n"
            f"{st['headline']}\n"
            f"Action: BUY {'PE' if st['side'] == 'PE' else 'CE'} — {st['strength']} conviction\n"
            f"Spot {st['live']['spot']:,.0f} ({(st['live']['change_pct'] or 0):+.2f}%) · "
            f"PCR {st['live']['pcr'] or 0:.2f}\n"
            f"Gates: {', '.join(g['key'] for g in st['gates'] if g['met']) or 'none'}"
        )
        broadcast_to_index(idx, text)
        # dedup until midnight IST
        import datetime
        import pytz

        until = datetime.datetime.combine(
            _ist_now().date() + datetime.timedelta(days=1),
            datetime.time(0, 0),
        )
        now_utc = datetime.datetime.now(pytz.utc)
        until_utc = until.astimezone(pytz.utc)
        cache.set(dedup, 1, max(60, int((until_utc - now_utc).total_seconds())))
        logger.warning("Storm alert fired for %s (%s)", idx, st["side"])
        return "fired"
    except Exception as exc:
        logger.warning("Storm alert send failed for %s: %s", idx, exc)
        return "failed"