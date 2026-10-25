"""Open-outlook track record — did the News page call the open right?

Every trading day at 09:10 IST, per index, ``log_session`` stores what the
News page shows for the coming open: the close → open news lean (major-story
counts and weights, how much of it Claude had read), the implied gap from
global moves since the close, and the News × Futures call. At 10:20 IST
``grade_pending`` adds what happened:

  * gap call  — implied gap classified UP / FLAT / DOWN (flat = within ±0.15 %)
                vs the actual opening gap, same bands;
  * news lean — BULLISH / BEARISH vs where the index stood at 10:15 against the
                previous close (±0.10 % counts as flat → lean not right);
  * gap error — |implied − actual| in percentage points.

``backfill`` rebuilds past sessions from stored news (NewsFlowItem, kept since
29 Sep 2026) and 15-minute market data, so the record starts with history.
Read-only for trading: nothing here places or changes a trade.
"""
from __future__ import annotations

import datetime as _dt
import logging

from django.utils import timezone

logger = logging.getLogger(__name__)

INDICES = ("NIFTY", "BANKNIFTY", "SENSEX")
YF = {"NIFTY": "^NSEI", "BANKNIFTY": "^NSEBANK", "SENSEX": "^BSESN"}
FLAT_BAND = 0.15        # % — opening gap smaller than this is FLAT
LEAN_BAND = 0.10        # % — 10:15 within this of the close is flat for the lean
LOG_AT = _dt.time(9, 10)
GRADE_AFTER = _dt.time(10, 20)


def _ist():
    from marketdata.overnight_monitor import IST

    return IST


def gap_call(pct):
    if pct is None:
        return ""
    return "UP" if pct >= FLAT_BAND else "DOWN" if pct <= -FLAT_BAND else "FLAT"


# ── Logging the prediction ──────────────────────────────────────────────────

def _snapshot(index, at, implied_override=None, with_predict=True):
    from marketdata.news_since_close import build

    sc = build(now=at, index=index, force=True)
    c = sc.get("counts") or {}
    major = int(c.get("major") or 0)
    implied = implied_override if implied_override is not None else sc.get("gap_pct")
    snap = {
        "window_start": sc["start"], "news_lean": sc.get("lean") or "NONE",
        "bull_count": int(c.get("bull") or 0), "bear_count": int(c.get("bear") or 0), "major_count": major,
        "bull_weight": float(sc.get("bull_w") or 0), "bear_weight": float(sc.get("bear_w") or 0),
        "claude_share": round((c.get("claude") or 0) / major, 2) if major else 0.0,
        "implied_gap_pct": implied, "gap_call": gap_call(implied),
        "read_direction": (sc.get("read") or {}).get("direction", ""),
        "read_text": ((sc.get("read") or {}).get("text") or "")[:300],
        "top_stories": [{"title": a["title"][:160], "sentiment": a["sentiment"], "time": a.get("time", ""),
                         "day": a.get("day", "")} for a in (sc.get("latest") or [])[:5]],
    }
    if with_predict:
        try:
            from marketdata.news_predict_engine import predict_signal

            p = predict_signal(index) or {}
            if p.get("ok"):
                snap.update(predict_label=(p.get("direction_label") or "")[:24],
                            predict_conf=p.get("conf_pct"), predict_option=(p.get("option") or "")[:12])
        except Exception as exc:
            logger.debug("open outlook: predict unavailable for %s: %s", index, exc)
    return snap


def log_session(now=None):
    """09:10 IST: store today's pre-open prediction for every index (idempotent)."""
    from marketdata.holidays import is_trading_day
    from marketdata.models import OpenOutlookLog

    ist = _ist()
    now = (now or timezone.now()).astimezone(ist)
    if not is_trading_day(now.date()) or now.time() >= _dt.time(9, 15):
        return 0
    n = 0
    for ix in INDICES:
        try:
            snap = _snapshot(ix, now)
        except Exception as exc:
            logger.warning("open outlook log failed for %s: %s", ix, exc)
            continue
        OpenOutlookLog.objects.update_or_create(
            index=ix, session_date=now.date(),
            defaults=dict(snap, logged_at=now, source="live", status=OpenOutlookLog.STATUS_PENDING))
        n += 1
    return n


# ── Market data for grading ─────────────────────────────────────────────────

_INTRA_CACHE: dict = {}
_INTRA_TTL_S = 600


def _intraday(index):
    """5-minute bars for the last ~60 days, cached for _INTRA_TTL_S.

    The cache used to live for the whole worker process: a failed download
    stayed None until a restart and a good one was reused on later days
    (missing their bars). 15 Oct 2026: an empty download (tz-naive index)
    crashed tz_convert and the day's call was never graded."""
    import time

    hit = _INTRA_CACHE.get(index)
    if hit and time.monotonic() - hit[0] < _INTRA_TTL_S:
        return hit[1]
    try:
        import yfinance as yf

        df = yf.download(YF[index], period="60d", interval="5m", progress=False, auto_adjust=False)
        if df is None or df.empty:
            logger.warning("open outlook: no intraday data for %s (empty download)", index)
            return None
        if hasattr(df.columns, "levels"):
            df.columns = df.columns.get_level_values(0)
        if df.index.tz is None:
            df.index = df.index.tz_localize("UTC")
        df.index = df.index.tz_convert(_ist())
        _INTRA_CACHE[index] = (time.monotonic(), df)
        return df
    except Exception as exc:  # failures are not cached — the next run retries
        logger.warning("open outlook: intraday data failed for %s: %s", index, exc)
        return None


def session_prices(index, day):
    """{prev_close, open, p1015, close} for ``day`` (IST) or None."""
    df = _intraday(index)
    if df is None or df.empty:
        return None
    today = df[df.index.date == day]
    before = df[df.index.date < day]
    if today.empty or before.empty:
        return None
    first = today.iloc[0]
    if first.name.time() > _dt.time(9, 20):
        return None                       # session missing its open
    upto = today[today.index.time <= _dt.time(10, 10)]
    return {"prev_close": float(before["Close"].iloc[-1]), "open": float(first["Open"]),
            "p1015": float(upto["Close"].iloc[-1]) if not upto.empty else None,
            "close": float(today["Close"].iloc[-1])}


def grade(row, prices):
    from marketdata.models import OpenOutlookLog

    if not prices or not prices.get("prev_close"):
        row.status, row.notes = OpenOutlookLog.STATUS_NO_DATA, "No intraday data for this session"
        return row
    pc = prices["prev_close"]
    row.prev_close, row.open_price = round(pc, 2), round(prices["open"], 2)
    row.open_gap_pct = round((prices["open"] / pc - 1) * 100, 2)
    if prices.get("p1015"):
        row.price_1015 = round(prices["p1015"], 2)
        row.move_1015_pct = round((prices["p1015"] / pc - 1) * 100, 2)
        row.first_hour_pct = round((prices["p1015"] / prices["open"] - 1) * 100, 2)
    row.day_close_pct = round((prices["close"] / pc - 1) * 100, 2)
    row.gap_call_ok = (row.gap_call == gap_call(row.open_gap_pct)) if row.gap_call else None
    if row.news_lean in ("BULLISH", "BEARISH") and row.move_1015_pct is not None:
        row.lean_ok = (row.move_1015_pct >= LEAN_BAND) if row.news_lean == "BULLISH" else (row.move_1015_pct <= -LEAN_BAND)
    else:
        row.lean_ok = None
    row.gap_error = (round(abs(row.implied_gap_pct - row.open_gap_pct), 2)
                     if row.implied_gap_pct is not None else None)
    row.status, row.graded_at = OpenOutlookLog.STATUS_GRADED, timezone.now()
    if row.notes == "No intraday data for this session":   # left from a failed earlier try
        row.notes = ""
    return row


RETRY_NO_DATA_DAYS = 5


def grade_pending(now=None):
    """10:20 IST: grade every waiting row whose session has reached 10:20."""
    from marketdata.models import OpenOutlookLog

    ist = _ist()
    now = (now or timezone.now()).astimezone(ist)
    n = 0
    # NO_DATA rows from the last few days are retried: one failed download at
    # 10:20 (15 Oct 2026, empty yfinance frame) used to leave the day
    # ungraded forever although the 60-day 5-min history still had it.
    retry_from = now.date() - _dt.timedelta(days=RETRY_NO_DATA_DAYS)
    rows = OpenOutlookLog.objects.filter(status=OpenOutlookLog.STATUS_PENDING) | OpenOutlookLog.objects.filter(
        status=OpenOutlookLog.STATUS_NO_DATA, session_date__gte=retry_from)
    for row in rows:
        if row.session_date > now.date() or (row.session_date == now.date() and now.time() < GRADE_AFTER):
            continue
        grade(row, session_prices(row.index, row.session_date))
        row.save()
        n += 1
    _INTRA_CACHE.clear()
    return n


# ── Backfill from stored news ───────────────────────────────────────────────

def implied_gap_at(close_ts, at_ts):
    """Implied NIFTY gap from global risk moves between ``close_ts`` and ``at_ts``
    (same cues and 0.5 beta as overnight_monitor), from 15-minute history."""
    from marketdata.overnight_monitor import CUES, GAP_BETA

    try:
        import yfinance as yf

        tickers = [t for _, t, kind in CUES if kind == "risk"]
        key = ("gapdata",)
        df = _INTRA_CACHE.get(key)
        if df is None:
            df = yf.download(tickers, period="60d", interval="15m", group_by="ticker",
                             progress=False, auto_adjust=True, threads=True)
            _INTRA_CACHE[key] = df
        moves = []
        for t in tickers:
            try:
                close = df[t]["Close"].dropna()
                idx = close.index.tz_convert(_ist())
                ref = close[idx <= close_ts]
                last = close[idx <= at_ts]
                if ref.empty or last.empty or last.index[-1].tz_convert(_ist()) <= close_ts:
                    continue
                moves.append((float(last.iloc[-1]) / float(ref.iloc[-1]) - 1) * 100)
            except Exception:
                continue
        return round(GAP_BETA * sum(moves) / len(moves), 2) if moves else None
    except Exception as exc:
        logger.warning("open outlook: gap history failed: %s", exc)
        return None


def backfill(start, end=None, indices=INDICES):
    """Rebuild and grade past sessions from ``start`` (date) to ``end`` (default yesterday)."""
    from marketdata.holidays import is_trading_day
    from marketdata.models import OpenOutlookLog
    from marketdata.overnight_monitor import last_india_close

    ist = _ist()
    end = end or (timezone.now().astimezone(ist).date() - _dt.timedelta(days=1))
    day, done = start, 0
    while day <= end:
        if is_trading_day(day):
            at = ist.localize(_dt.datetime.combine(day, LOG_AT))
            implied = implied_gap_at(last_india_close(at), at)
            for ix in indices:
                try:
                    snap = _snapshot(ix, at, implied_override=implied, with_predict=False)
                    row, _ = OpenOutlookLog.objects.update_or_create(
                        index=ix, session_date=day,
                        defaults=dict(snap, logged_at=at, source="backfill", status=OpenOutlookLog.STATUS_PENDING))
                    grade(row, session_prices(ix, day))
                    row.save()
                    done += 1
                except Exception as exc:
                    logger.warning("open outlook backfill %s %s: %s", ix, day, exc)
        day += _dt.timedelta(days=1)
    _INTRA_CACHE.clear()
    return done


# ── Track record for the page ───────────────────────────────────────────────

def track_record(index="NIFTY", limit=30):
    from marketdata.models import OpenOutlookLog

    rows = list(OpenOutlookLog.objects.filter(index=index).order_by("-session_date")[:limit])
    graded = [r for r in rows if r.status == OpenOutlookLog.STATUS_GRADED]
    gap_n = [r for r in graded if r.gap_call_ok is not None]
    lean_n = [r for r in graded if r.lean_ok is not None]
    errs = [r.gap_error for r in graded if r.gap_error is not None]
    pct = lambda xs, f: round(sum(1 for r in xs if f(r)) / len(xs) * 100) if xs else None
    # The lean graded at the CLOSE as well as 10:15 (22 Oct 2026: on 21 Oct the
    # bearish lean was wrong at 10:15, +0.26 %, and right by the close, −0.34 %).
    leaned = [r for r in graded if r.news_lean in ("BULLISH", "BEARISH") and r.day_close_pct is not None]
    _sign = lambda r: 1 if r.news_lean == "BULLISH" else -1
    sides = [r.news_lean for r in graded if r.news_lean in ("BULLISH", "BEARISH")]
    top = max(set(sides), key=sides.count) if sides else None
    return {
        "index": index, "rows": rows, "graded": len(graded),
        "gap_hit": pct(gap_n, lambda r: r.gap_call_ok), "gap_n": len(gap_n),
        "lean_hit": pct(lean_n, lambda r: r.lean_ok), "lean_n": len(lean_n),
        "lean_skipped": len(graded) - len(lean_n),
        "lean_close_hit": pct(leaned, lambda r: _sign(r) * r.day_close_pct >= LEAN_BAND),
        "lean_close_n": len(leaned),
        # same side every session ⇒ the lean is not telling days apart
        "lean_side": top, "lean_side_n": sides.count(top) if top else 0, "lean_sides_n": len(sides),
        "gap_mae": round(sum(errs) / len(errs), 2) if errs else None,
        "pending": sum(1 for r in rows if r.status == OpenOutlookLog.STATUS_PENDING),
    }
