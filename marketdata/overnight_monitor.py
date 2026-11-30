"""
Overnight position monitor for the Swing Brief page.

Question it answers: "I hold tonight's CE/PE — do global markets since the
Indian close favour me, or should I exit early at tomorrow's open?"

Every cue is measured from the price at the Indian close (15:30 IST on the
plan's day) to now. Plain day-change figures (vs each market's own previous
close) include moves India had already priced in by 15:30, so they overstate
or even invert the overnight signal.

The implied gap uses the same 0.5 beta as _fetch_gift_nifty_live: a rough
estimate, shown as such. Thresholds follow the Swing Brief resolver, where a
gap of 0.5% against the call counts as GAP_INVALIDATED.
"""
from __future__ import annotations

import datetime as _dt
import logging

import pytz

logger = logging.getLogger(__name__)

IST = pytz.timezone("Asia/Kolkata")

# name, ticker, kind: "risk" feeds the implied gap; "warn" is advisory only
CUES = [
    ("S&P 500 fut", "ES=F", "risk"),
    ("Nasdaq fut", "NQ=F", "risk"),
    ("Dow fut", "YM=F", "risk"),
    ("Nikkei 225", "^N225", "risk"),
    ("Hang Seng", "^HSI", "risk"),
    ("Crude oil", "CL=F", "warn"),
    ("Brent crude", "BZ=F", "warn"),
    ("USD/INR", "USDINR=X", "warn"),
]
GAP_BETA = 0.5          # Nifty overnight gap ≈ half the global risk move
FAVOUR_PCT = 0.2        # implied gap this far with / against the side
INVALID_PCT = 0.5       # resolver's GAP_INVALIDATED threshold
CACHE_TTL = 300


def last_india_close(now=None):
    """15:30 IST of the most recent session that has closed."""
    from marketdata.holidays import closed_day_reason

    now = now or _dt.datetime.now(IST)
    day = now.date()
    if now.hour * 60 + now.minute < 930:
        day -= _dt.timedelta(days=1)
    for _ in range(10):
        if not closed_day_reason(day):
            break
        day -= _dt.timedelta(days=1)
    return IST.localize(_dt.datetime.combine(day, _dt.time(15, 30)))


US_FUTURES = ("ES=F", "NQ=F", "YM=F")


def last_us_close(now=None):
    """16:00 New York of the most recent US weekday session that has closed.

    Market sites quote US futures' change from here (2026-10-12: a user's
    table read Dow +0.17% vs our +0.86% since India's close — both right,
    different starting points), so the War Room shows it beside ours."""
    import pytz

    ny = pytz.timezone("America/New_York")
    now = (now or _dt.datetime.now(IST)).astimezone(ny)
    day = now.date()
    if now.hour < 16:
        day -= _dt.timedelta(days=1)
    while day.weekday() >= 5:
        day -= _dt.timedelta(days=1)
    return ny.localize(_dt.datetime.combine(day, _dt.time(16, 0))).astimezone(IST)


def open_position(index):
    """Latest unresolved Swing Brief trade for ``index`` (None if none)."""
    from marketdata.models import NightPlanLog

    return (
        NightPlanLog.objects.filter(index=index, outcome="PENDING", side__in=("CE", "PE"))
        .order_by("-date")
        .first()
    )


def _moves_since(close_ts):
    """{ticker: % change since close_ts}. Missing / not-yet-traded tickers are omitted."""
    from django.core.cache import cache

    key = f"overnight_moves:v4:{close_ts:%Y%m%d}"
    us_close = last_us_close()
    hit = cache.get(key)
    if hit is not None:
        return hit
    out = {}
    try:
        import yfinance as yf

        df = yf.download(
            [t for _, t, _ in CUES], period="5d", interval="15m",
            group_by="ticker", progress=False, auto_adjust=True, threads=True,
        )
        for _, t, _ in CUES:
            try:
                close = df[t]["Close"].dropna()
                if close.empty:
                    continue
                idx = close.index.tz_convert(IST)
                before = close[idx <= close_ts]
                if before.empty:
                    continue
                ref, last = float(before.iloc[-1]), float(close.iloc[-1])
                out[t] = {
                    "price": round(last, 2),
                    "ref": round(ref, 2),
                    "pct": round((last / ref - 1) * 100, 2),
                    "at": idx[-1].strftime("%d %b %H:%M"),
                    "moved": idx[-1] > close_ts,
                }
                # Display only: change since the US cash close (what market sites show)
                if t in US_FUTURES and us_close > close_ts:
                    at_us = close[idx <= us_close]
                    if not at_us.empty:
                        out[t]["pct_us"] = round((last / float(at_us.iloc[-1]) - 1) * 100, 2)
                        out[t]["chg_us"] = round(last - float(at_us.iloc[-1]), 2)
            except Exception:
                continue
    except Exception as exc:
        logger.warning("overnight monitor: market data failed: %s", exc)
    if out:
        cache.set(key, out, CACHE_TTL)
    return out


def _verdict(aligned, side):
    """aligned = implied gap in the position's favour (+) or against (−), in %."""
    if aligned >= FAVOUR_PCT:
        return ("FAVOURABLE", "good",
                "Global markets moved your way since the close. Hold to the open and book at "
                "least half into the opening move (9:15–9:20) — don't wait for T1 if the gap fades.")
    if aligned <= -INVALID_PCT:
        return ("EXIT AT OPEN", "bad",
                f"Implied gap of {abs(aligned):.2f}% against your {side}. Past overnight calls with "
                "a gap over 0.5% against them were invalidated — exit in the first minutes "
                "(9:15–9:20) rather than hoping for a recovery.")
    if aligned <= -FAVOUR_PCT:
        return ("AGAINST YOU", "warn",
                f"Global markets moved against your {side}. Expect a weaker open: keep the plan's "
                "stop-loss and exit early (by 9:30) unless the open reverses in your favour.")
    return ("NEUTRAL", "neutral",
            "No strong overnight move either way. Hold to the open and follow the plan's "
            "stop-loss and T1; exit by 10:00 if nothing happens — premium decays.")


def build_monitor(index, side=None, now=None):
    """Payload for the overnight card. ``side`` overrides the plan's side (CE/PE)."""
    is_now = now is None or abs((_dt.datetime.now(IST) - now).total_seconds()) < 600
    now = now or _dt.datetime.now(IST)
    pos = open_position(index)
    side = (side or "").upper() or (pos.side if pos else "")
    close_ts = last_india_close(now)
    if pos and pos.date != close_ts.date():
        pos = None      # an older unresolved row is not tonight's position
        side = side if side in ("CE", "PE") else ""
    moves = _moves_since(close_ts)

    cues, risk = [], []
    for name, t, kind in CUES:
        m = moves.get(t)
        if not m:
            continue
        cues.append({"name": name, "pct": m["pct"], "at": m["at"], "kind": kind, "moved": m["moved"],
                     "price": m.get("price"), "ref": m.get("ref"), "pct_us": m.get("pct_us"),
                     "chg_us": m.get("chg_us")})
        if kind == "risk" and m["moved"]:
            risk.append(m["pct"])

    implied = round(GAP_BETA * sum(risk) / len(risk), 2) if risk else None
    implied_us, gift = implied, None
    if is_now:
        # Real GIFT Nifty since India's close (Upstox) beats ½ × US futures:
        # it already prices the US session, news and Asia (2026-10-12: US
        # estimate +0.23% vs real GIFT −0.13%). Live reads only.
        try:
            from marketdata.gift_nifty import since_close as _gift_since

            gift = _gift_since(close_ts)
        except Exception:
            gift = None
        if gift:
            implied = gift["pct"]
    warnings = []
    crude = moves.get("CL=F", {}).get("pct")
    if crude is not None and crude >= 1.5:
        warnings.append(f"Crude +{crude:.1f}% since the close — negative for Indian equities.")
    inr = moves.get("USDINR=X", {}).get("pct")
    if inr is not None and inr >= 0.3:
        warnings.append(f"Rupee weaker by {inr:.2f}% — risk-off for FII flows.")
    try:
        from marketdata.night_engine import _macro_event_check

        ev = _macro_event_check()
        if ev:
            warnings.append(f"{ev.get('label') or ev.get('name')}: {ev.get('note', '')}".strip())
    except Exception:
        pass

    payload = {
        "index": index,
        "side": side or None,
        "since": close_ts.strftime("%d %b %H:%M IST"),
        "updated": now.strftime("%H:%M IST"),
        "cues": cues,
        "implied_gap_pct": implied,
        "implied_us_pct": implied_us,
        "gift": {k: v for k, v in gift.items() if k != "at"} if gift else None,
        "warnings": warnings,
        "position": None,
        "verdict": None,
    }
    if pos:
        payload["position"] = {
            "date": pos.date.strftime("%d %b"), "strike": pos.strike, "side": pos.side,
            "entry_lo": pos.entry_lo, "entry_hi": pos.entry_hi,
            "stop_loss": pos.stop_loss, "target1": pos.target1, "spot": pos.spot,
        }
    if side in ("CE", "PE") and implied is not None:
        aligned = implied if side == "CE" else -implied
        label, tone, advice = _verdict(aligned, side)
        payload["verdict"] = {"label": label, "tone": tone, "advice": advice, "aligned_pct": round(aligned, 2)}
    return payload

