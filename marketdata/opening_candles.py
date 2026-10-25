"""Opening Candle Intelligence — first 1M/3M/5M/15M candles of each session.

Analytical only: nothing here feeds signals, AutoTrade or risk controls.

Source data: Upstox 1-minute index candles (start-labelled: the bar stamped
09:15 covers 09:15–09:16; a full NSE session is 375 bars, 09:15–15:29).
Every opening candle is aggregated from 1-minute bars and only when EVERY
component minute is present — a 3-/15-minute candle is never built from a
partial interval, and missing minutes are reported, never filled in.

WHY 1-minute bars and not stored 5m/15m rows: MarketRecord never had a single
``15m`` row (no writer stores that interval) and its 5m rows cover only a few
recent sessions, which is why the old page showed "15M Candles: 0". 3M cannot
be built from 2m/5m at all. yfinance 1m reaches back ~7 days only.

Conventions (all configurable constants below, none fitted to the sample):
  * touch/first break = the first later 1-minute bar that TRADES beyond the
                   opening high/low (high > OH or low < OL, strictly). If one
                   bar crosses both boundaries the order inside that minute is
                   unknown → AMBIGUOUS, and the session leaves the first-break
                   denominator.
  * confirmed break (``close_break``) = the first later candle OF THE SAME
                   TIMEFRAME as the opening candle (aligned to 09:15) that
                   CLOSES beyond a boundary. Traded beyond but never closed
                   beyond → TOUCH_ONLY.
  * false break  = after the confirmed break, a later same-timeframe candle
                   closes back inside [OL, OH] and ends within
                   FALSE_BREAK_WINDOW_MIN minutes of the confirming close.
  * continuation = no close back inside during that window AND the session
                   closed beyond the broken boundary.
  * returned inside / reversed = held the window but the session closed back
                   inside the range / beyond the opposite boundary.
  * session close direction = last bar (15:29) close vs the opening candle's
                   close; |move| < FLAT_PCT % → FLAT.
  * excursions   = highest high / lowest low after the candle vs its close;
                   "favourable" follows the candle colour (DOJI: none).
"""

from __future__ import annotations

import datetime as dt
import math
import statistics
from dataclasses import dataclass
from typing import Callable, Dict, Iterable, List, Optional, Sequence

import pytz

IST = pytz.timezone("Asia/Kolkata")
SESSION_OPEN = dt.time(9, 15)
SESSION_LAST_BAR = dt.time(15, 29)
SESSION_END = dt.time(15, 30)
BARS_PER_SESSION = 375
TIMEFRAMES = (("1M", 1), ("3M", 3), ("5M", 5), ("15M", 15))
TF_ORDER = {name: i for i, (name, _) in enumerate(TIMEFRAMES)}

DEFAULT_SESSIONS = 30
FLAT_PCT = 0.05                 # session-close FLAT band, % of price
FALSE_BREAK_WINDOW_MIN = 30     # minutes after the confirming close
FRESH_SECONDS = 180             # current price older than this → STALE
NARROW_PERCENTILE = 30          # 15M range below this percentile of the previous 20 sessions → "narrow" (same buckets as the backtest)
MIN_ALIGN_CANDLES = 2           # completed candles needed before calling alignment

VALID, INCOMPLETE, MISSING, INVALID, PENDING = "VALID", "INCOMPLETE", "MISSING", "INVALID", "PENDING"


@dataclass(frozen=True)
class Bar:
    t: dt.datetime   # IST-aware candle START
    o: float
    h: float
    l: float
    c: float


# ── parsing / validation ────────────────────────────────────────────────────

def _finite(x) -> bool:
    return isinstance(x, (int, float)) and math.isfinite(x)


def ohlc_valid(o, h, l, c) -> bool:
    """high ≥ max(open, close), low ≤ min(open, close), high ≥ low, all finite and > 0."""
    if not all(_finite(v) and v > 0 for v in (o, h, l, c)):
        return False
    return h >= max(o, c) and l <= min(o, c) and h >= l


def bars_by_session(rows: Iterable[Sequence]) -> Dict[dt.date, List[Bar]]:
    """Upstox rows [iso_start, o, h, l, c, ...] → {session date: bars oldest first}.

    Timestamps are converted to IST explicitly; bars outside 09:15–15:29 and
    duplicate minutes (first seen wins) are dropped."""
    out: Dict[dt.date, Dict[dt.datetime, Bar]] = {}
    for r in rows or ():
        try:
            t = dt.datetime.fromisoformat(str(r[0]))
            t = IST.localize(t) if t.tzinfo is None else t.astimezone(IST)
            t = t.replace(second=0, microsecond=0)
            b = Bar(t, float(r[1]), float(r[2]), float(r[3]), float(r[4]))
        except (TypeError, ValueError, IndexError):
            continue
        if not (SESSION_OPEN <= t.time() <= SESSION_LAST_BAR):
            continue
        out.setdefault(t.date(), {}).setdefault(t, b)
    return {d: [m[k] for k in sorted(m)] for d, m in out.items()}


def _minute(day: dt.date, start: dt.time, offset: int) -> dt.datetime:
    return IST.localize(dt.datetime.combine(day, start)) + dt.timedelta(minutes=offset)


# ── opening candle ──────────────────────────────────────────────────────────

def build_opening_candle(day: dt.date, bars: Sequence[Bar], tf: str, minutes: int,
                         now: Optional[dt.datetime] = None) -> Dict:
    """The first ``minutes``-minute candle of ``day`` from its 1-minute bars.

    PENDING when ``now`` is before the interval ends; MISSING when no
    component bar exists; INCOMPLETE when only some exist; INVALID when any
    component fails the OHLC integrity check."""
    start = _minute(day, SESSION_OPEN, 0)
    end = start + dt.timedelta(minutes=minutes)
    rec = {
        "date": day, "tf": tf, "minutes": minutes, "start": start, "end": end,
        "status": MISSING, "reason": "", "o": None, "h": None, "l": None, "c": None,
        "color": None, "range": None, "body": None, "upper_wick": None,
        "lower_wick": None, "body_to_range": None,
    }
    if now is not None and now < end:
        rec["status"] = PENDING
        rec["reason"] = f"Completes at {end.strftime('%H:%M')}"
        return rec
    by_t = {b.t: b for b in bars}
    need = [start + dt.timedelta(minutes=i) for i in range(minutes)]
    have = [by_t[t] for t in need if t in by_t]
    if not have:
        rec["reason"] = "No 1-minute data for the opening interval"
        return rec
    if len(have) < len(need):
        gone = [t.strftime("%H:%M") for t in need if t not in by_t]
        rec["status"] = INCOMPLETE
        rec["reason"] = "Missing 1-minute bar(s): " + ", ".join(gone)
        return rec
    bad = [b.t.strftime("%H:%M") for b in have if not ohlc_valid(b.o, b.h, b.l, b.c)]
    if bad:
        rec["status"] = INVALID
        rec["reason"] = "OHLC integrity failed at " + ", ".join(bad)
        return rec
    o, c = have[0].o, have[-1].c
    h, l = max(b.h for b in have), min(b.l for b in have)
    if not ohlc_valid(o, h, l, c):
        rec["status"] = INVALID
        rec["reason"] = "Aggregated OHLC failed the integrity check"
        return rec
    rng = h - l
    body = abs(c - o)
    rec.update({
        "status": VALID, "o": o, "h": h, "l": l, "c": c,
        "color": "GREEN" if c > o else ("RED" if c < o else "DOJI"),
        "range": round(rng, 2), "body": round(body, 2),
        "upper_wick": round(h - max(o, c), 2), "lower_wick": round(min(o, c) - l, 2),
        "body_to_range": round(body / rng, 3) if rng else None,
    })
    return rec


# ── outcome after the opening candle ───────────────────────────────────────

def _blank_outcome(reason: str) -> Dict:
    return {
        "outcome_status": "INDETERMINATE", "outcome_reason": reason,
        "first_break": None, "first_break_time": None, "close_break": None,
        "close_break_time": None, "broken": None, "quality": "INDETERMINATE",
        "session_close": None, "session_dir": None, "session_move": None,
        "up_exc": None, "down_exc": None, "mfe": None, "mae": None,
    }


def session_complete(day: dt.date, bars: Sequence[Bar]) -> bool:
    """All 375 one-minute bars 09:15–15:29 present."""
    first = _minute(day, SESSION_OPEN, 0)
    want = {first + dt.timedelta(minutes=i) for i in range(BARS_PER_SESSION)}
    return want.issubset({b.t for b in bars})


def analyze_outcome(rec: Dict, bars: Sequence[Bar], window_min: int = FALSE_BREAK_WINDOW_MIN,
                    flat_pct: float = FLAT_PCT) -> Dict:
    """Breakout + session outcome for a VALID completed-session opening candle,
    using only bars that START at or after the candle's end (no look-ahead into
    the candle itself, and nothing before it)."""
    if rec["status"] != VALID:
        return _blank_outcome("Opening candle not valid")
    day = rec["date"]
    if not session_complete(day, bars):
        return _blank_outcome("Session 1-minute data incomplete — outcome not judged")
    after = [b for b in bars if b.t >= rec["end"]]
    if not after:
        return _blank_outcome("No bars after the opening candle")
    oh, ol, oc = rec["h"], rec["l"], rec["c"]
    out = _blank_outcome("")
    out["outcome_status"] = "OK"

    first_k = None
    up_seen = down_seen = False
    for k, b in enumerate(after):
        up, dn = b.h > oh, b.l < ol
        if first_k is None and (up or dn):
            first_k = k
            out["first_break"] = "AMBIGUOUS" if (up and dn) else ("UP" if up else "DOWN")
            out["first_break_time"] = b.t
        up_seen |= up
        down_seen |= dn
    out["broken"] = ("BOTH" if up_seen and down_seen else "UP" if up_seen
                     else "DOWN" if down_seen else "NEITHER")

    last = after[-1]
    out["session_close"] = last.c
    move = last.c - oc
    out["session_move"] = round(move, 2)
    out["session_dir"] = ("FLAT" if abs(move) < oc * flat_pct / 100
                          else "BULLISH" if move > 0 else "BEARISH")
    # Excursions are distances beyond the candle close, floored at 0 (price
    # that never got above the close had no upside excursion).
    out["up_exc"] = round(max(max(b.h for b in after) - oc, 0.0), 2)
    out["down_exc"] = round(max(oc - min(b.l for b in after), 0.0), 2)
    if rec["color"] == "GREEN":
        out["mfe"], out["mae"] = out["up_exc"], out["down_exc"]
    elif rec["color"] == "RED":
        out["mfe"], out["mae"] = out["down_exc"], out["up_exc"]

    # Breakout quality is judged on candles of the SAME timeframe as the
    # opening candle (a 15M range is confirmed by a 15-minute close, not a
    # 1-minute wick), aligned to 09:15. 1, 3, 5 and 15 all divide the 375-minute
    # session, so on a complete session every group is complete.
    tfc = _tf_candles(after, rec["minutes"])
    k = next((i for i, b in enumerate(tfc) if b.c > oh or b.c < ol), None)
    if out["first_break"] == "AMBIGUOUS":
        out["outcome_reason"] = "Both boundaries crossed inside one 1-minute bar — first-break order unknown"
    if k is None:
        out["quality"] = "NO_BREAKOUT" if first_k is None else "TOUCH_ONLY"
    else:
        conf = tfc[k]
        side = "UP" if conf.c > oh else "DOWN"
        out["close_break"] = side
        out["close_break_time"] = conf.t
        conf_end = conf.t + dt.timedelta(minutes=rec["minutes"])
        until = conf_end + dt.timedelta(minutes=window_min)
        window = [b for b in tfc[k + 1:] if b.t + dt.timedelta(minutes=rec["minutes"]) <= until]
        if until > _minute(day, SESSION_END, 0):
            # Judge every late confirmation the same way — counting late
            # failures but dropping late holds would bias the false rate up.
            out["quality"] = "INDETERMINATE"
            out["outcome_reason"] = f"Close-confirmed break too late for the {window_min}-minute window"
        elif any(ol <= b.c <= oh for b in window):
            out["quality"] = "FALSE_BREAKOUT"
        elif side == "UP":
            out["quality"] = ("CONTINUATION" if last.c > oh else
                              "REVERSED" if last.c < ol else "RETURNED_INSIDE")
        else:
            out["quality"] = ("CONTINUATION" if last.c < ol else
                              "REVERSED" if last.c > oh else "RETURNED_INSIDE")
    return out


def _tf_candles(bars: Sequence[Bar], minutes: int) -> List[Bar]:
    """Group consecutive 1-minute bars into ``minutes``-minute candles aligned
    to the first bar. Only complete groups are returned."""
    out = []
    for i in range(0, len(bars) - minutes + 1, minutes):
        g = bars[i:i + minutes]
        if g[-1].t - g[0].t != dt.timedelta(minutes=minutes - 1):
            continue  # gap inside the group — never build a partial candle
        out.append(Bar(g[0].t, g[0].o, max(b.h for b in g), min(b.l for b in g), g[-1].c))
    return out


# ── sessions & data loading ─────────────────────────────────────────────────

def _is_trading_day(d: dt.date) -> bool:
    from marketdata.expiry_calendar import is_trading_day

    return is_trading_day(d)


def latest_sessions(now: dt.datetime, n: int = DEFAULT_SESSIONS,
                    is_trading_day: Callable[[dt.date], bool] = None) -> List[dt.date]:
    """Latest ``n`` COMPLETED exchange sessions, newest first. Today counts only
    after 15:30 IST; weekends and exchange holidays are skipped."""
    is_trading_day = is_trading_day or _is_trading_day
    now = now.astimezone(IST)
    d = now.date() if now.time() >= SESSION_END else now.date() - dt.timedelta(days=1)
    out: List[dt.date] = []
    guard = 0
    while len(out) < n and guard < n * 3 + 30:
        if is_trading_day(d):
            out.append(d)
        d -= dt.timedelta(days=1)
        guard += 1
    return out


def _cache_key(index: str, day: dt.date) -> str:
    return f"opening_candles:v1:{index}:{day.isoformat()}"


def load_history_bars(index: str, days: Sequence[dt.date], fetch_range=None, cache=None) -> Dict:
    """{date: bars} for completed sessions, with per-day caching. Returns
    ``{"bars": {...}, "errors": {date: reason}}``. Full sessions are cached for
    45 days (history does not change); short/empty days for 10 minutes."""
    if fetch_range is None:
        from marketdata.price_action_backtest import fetch_index_history as fetch_range
    if cache is None:
        from django.core.cache import cache
    got: Dict[dt.date, List[Bar]] = {}
    errors: Dict[dt.date, str] = {}
    todo = []
    for d in days:
        hit = cache.get(_cache_key(index, d))
        if hit is not None:
            got[d] = bars_by_session(hit).get(d, [])
        else:
            todo.append(d)
    if todo:
        try:
            rows = fetch_range(index, min(todo), max(todo))
        except Exception as exc:  # no token / provider down — visible, never fabricated
            for d in todo:
                errors[d] = f"Data provider unavailable: {exc}"
            rows = None
        if rows is not None:
            fetched = bars_by_session(rows)
            for d in todo:
                bars = fetched.get(d, [])
                got[d] = bars
                ser = [[b.t.isoformat(), b.o, b.h, b.l, b.c] for b in bars]
                full = len(bars) >= BARS_PER_SESSION
                if full:
                    cache.set(_cache_key(index, d), ser, 45 * 86400)
                elif bars:
                    cache.set(_cache_key(index, d), ser, 600)
                # Empty days are not cached: the shared fetcher drops non-200
                # chunks silently, so "empty" may be an expired login.
    for d in days:
        if not got.get(d) and d not in errors:
            errors[d] = ("Data provider returned no 1-minute candles for this session "
                         "(no trading, or the Upstox login expired)")
    return {"bars": got, "errors": errors}


def load_today_bars(index: str, fetch_intraday=None, cache=None) -> Dict:
    """Today's 1-minute bars so far (30 s cache). ``error`` set when unavailable."""
    if fetch_intraday is None:
        from marketdata.price_action_backtest import fetch_index_intraday as fetch_intraday
    if cache is None:
        from django.core.cache import cache
    key = f"opening_candles:v1:{index}:today"
    rows = cache.get(key)
    if rows is None:
        try:
            rows = list(fetch_intraday(index) or [])
        except Exception as exc:
            return {"bars": {}, "error": f"Data provider unavailable: {exc}"}
        cache.set(key, rows, 30)
    return {"bars": bars_by_session(rows), "error": "" if rows else "No intraday candles from the data provider"}


# ── aggregation ─────────────────────────────────────────────────────────────

def _pct(a: int, b: int) -> Optional[float]:
    return round(a / b * 100, 1) if b else None


def _avg(v: List[float]) -> Optional[float]:
    return round(sum(v) / len(v), 1) if v else None


def timeframe_stats(records: List[Dict]) -> List[Dict]:
    """Per-timeframe historical frequencies. Every rate carries its denominator."""
    out = []
    for tf, _m in TIMEFRAMES:
        rs = [r for r in records if r["tf"] == tf]
        valid = [r for r in rs if r["status"] == VALID]
        judged = [r for r in valid if r["outcome_status"] == "OK"]
        fb = [r for r in judged if r["first_break"] in ("UP", "DOWN")]
        qual = [r for r in judged if r["quality"] in ("FALSE_BREAKOUT", "CONTINUATION", "RETURNED_INSIDE", "REVERSED")]
        ranges = [r["range"] for r in valid]
        out.append({
            "tf": tf,
            "sessions": len(rs),
            "valid": len(valid),
            "not_valid": len(rs) - len(valid),
            "green": sum(r["color"] == "GREEN" for r in valid),
            "red": sum(r["color"] == "RED" for r in valid),
            "doji": sum(r["color"] == "DOJI" for r in valid),
            "judged": len(judged),
            "outcome_excluded": len(valid) - len(judged),
            "fb_n": len(fb),
            "ambiguous": sum(r["first_break"] == "AMBIGUOUS" for r in judged),
            "up_first_pct": _pct(sum(r["first_break"] == "UP" for r in fb), len(fb)),
            "down_first_pct": _pct(sum(r["first_break"] == "DOWN" for r in fb), len(fb)),
            "both_pct": _pct(sum(r["broken"] == "BOTH" for r in judged), len(judged)),
            "neither_pct": _pct(sum(r["broken"] == "NEITHER" for r in judged), len(judged)),
            "close_bull": sum(r["session_dir"] == "BULLISH" for r in judged),
            "close_bear": sum(r["session_dir"] == "BEARISH" for r in judged),
            "close_flat": sum(r["session_dir"] == "FLAT" for r in judged),
            "false_n": len(qual),
            "quality_excluded": len(judged) - len(qual),
            "false_pct": _pct(sum(r["quality"] == "FALSE_BREAKOUT" for r in qual), len(qual)),
            "cont_pct": _pct(sum(r["quality"] == "CONTINUATION" for r in qual), len(qual)),
            "avg_range": _avg(ranges),
            "median_range": round(statistics.median(ranges), 1) if ranges else None,
            "avg_mfe": _avg([r["mfe"] for r in judged if r["mfe"] is not None]),
            "avg_mae": _avg([r["mae"] for r in judged if r["mae"] is not None]),
            "exc_n": sum(r["mfe"] is not None for r in judged),
        })
    return out


def evidence(records: List[Dict], stats: List[Dict]) -> Dict:
    """Cross-timeframe evidence on a COMMON sample: only sessions where all four
    timeframes are VALID and judged, so rankings compare like with like."""
    by_day: Dict[dt.date, Dict[str, Dict]] = {}
    for r in records:
        by_day.setdefault(r["date"], {})[r["tf"]] = r
    common = [m for m in by_day.values()
              if len(m) == 4 and all(x["status"] == VALID and x["outcome_status"] == "OK" for x in m.values())]
    n = len(common)

    def rate(tf, pred, base=lambda r: True):
        rows = [m[tf] for m in common if base(m[tf])]
        return _pct(sum(pred(r) for r in rows), len(rows)), len(rows)

    per_tf = []
    for tf, _m in TIMEFRAMES:
        up, up_n = rate(tf, lambda r: r["first_break"] == "UP", lambda r: r["first_break"] in ("UP", "DOWN"))
        dn, _ = rate(tf, lambda r: r["first_break"] == "DOWN", lambda r: r["first_break"] in ("UP", "DOWN"))
        fb, fb_n = rate(tf, lambda r: r["quality"] == "FALSE_BREAKOUT",
                        lambda r: r["quality"] in ("FALSE_BREAKOUT", "CONTINUATION", "RETURNED_INSIDE", "REVERSED"))
        per_tf.append({"tf": tf, "up_pct": up, "down_pct": dn, "fb_n": up_n, "false_pct": fb, "false_n": fb_n})

    def best(key, low=False):
        rows = [p for p in per_tf if p[key] is not None]
        if not rows:
            return None
        pick = min(rows, key=lambda p: p[key]) if low else max(rows, key=lambda p: p[key])
        ties = [p["tf"] for p in rows if p[key] == pick[key]]
        return {"tf": " / ".join(ties), "pct": pick[key],
                "n": pick["false_n"] if key == "false_pct" else pick["fb_n"]}

    colors = [{m[tf]["color"] for tf, _ in TIMEFRAMES} for m in common]
    agree = [c for c in colors if len(c) == 1 and c != {"DOJI"}]
    aligned = []
    for m in common:
        cs = {m[tf]["color"] for tf, _ in TIMEFRAMES}
        if cs == {"GREEN"} or cs == {"RED"}:
            aligned.append(m)
    # Alignment is only known once the 15M candle closes, so follow-through is
    # measured from the 15M close to the session close.
    matched = sum(
        (m["15M"]["session_dir"] == "BULLISH" if m["15M"]["color"] == "GREEN" else m["15M"]["session_dir"] == "BEARISH")
        for m in aligned
    )
    p5 = next((p for p in per_tf if p["tf"] == "5M"), None)
    headline = None
    if p5 and p5["fb_n"]:
        headline = (f"Over the last {n} sessions with all four timeframes valid, the 5M opening range broke "
                    f"upward first in {p5['up_pct']}% and downward first in {p5['down_pct']}% of the "
                    f"{p5['fb_n']} sessions with a clear first break.")
    return {
        "common_n": n,
        "per_tf": per_tf,
        "best_up": best("up_pct"),
        "best_down": best("down_pct"),
        "lowest_false": best("false_pct", low=True),
        "agree_pct": _pct(len(agree), n), "agree_n": n,
        "disagree_pct": _pct(n - len(agree), n),
        "aligned_n": len(aligned),
        "aligned_match_pct": _pct(matched, len(aligned)),
        "headline": headline,
    }


# ── current session ─────────────────────────────────────────────────────────

def alignment(cards: List[Dict]) -> Dict:
    """BULLISH/BEARISH ALIGNMENT when every completed VALID opening candle (at
    least MIN_ALIGN_CANDLES of them) has the same colour; any DOJI or colour
    disagreement → MIXED SIGNALS; too few completed candles → INSUFFICIENT DATA."""
    done = [c for c in cards if c["status"] == VALID]
    if len(done) < MIN_ALIGN_CANDLES:
        return {"state": "INSUFFICIENT DATA",
                "why": f"{len(done)} completed opening candle(s); need {MIN_ALIGN_CANDLES}+"}
    cols = {c["color"] for c in done}
    names = ", ".join(f"{c['tf']} {c['color']}" for c in done)
    if cols == {"GREEN"}:
        return {"state": "BULLISH ALIGNMENT", "why": names}
    if cols == {"RED"}:
        return {"state": "BEARISH ALIGNMENT", "why": names}
    return {"state": "MIXED SIGNALS", "why": names}


def current_snapshot(day: dt.date, bars: Sequence[Bar], now: dt.datetime,
                     live: bool, error: str = "") -> Dict:
    """Opening candles for ``day`` as of ``now``. Incomplete candles stay
    PENDING; break status only reflects bars already printed (no outcome)."""
    now = now.astimezone(IST)
    bars = [b for b in bars if b.t <= now]  # never read a bar that has not started
    cards = [build_opening_candle(day, bars, tf, m, now=now) for tf, m in TIMEFRAMES]
    price, price_state, price_time = None, "UNAVAILABLE", None
    if bars:
        last = bars[-1]
        age = (now - (last.t + dt.timedelta(minutes=1))).total_seconds()
        price_time = last.t
        if not live:
            price, price_state = last.c, "CLOSED"
        elif age <= FRESH_SECONDS:
            price, price_state = last.c, "FRESH"
        else:
            price_state = "STALE"
    for c in cards:
        c["position"] = None
        c["break_so_far"] = None
        if c["status"] != VALID:
            continue
        if price is not None:
            c["position"] = ("ABOVE HIGH" if price > c["h"] else "BELOW LOW" if price < c["l"] else "INSIDE")
        seen = [b for b in bars if b.t >= c["end"] and b.t + dt.timedelta(minutes=1) <= now]
        up = any(b.h > c["h"] for b in seen)
        dn = any(b.l < c["l"] for b in seen)
        c["break_so_far"] = "BOTH" if up and dn else "UP" if up else "DOWN" if dn else "NONE"
    # Geometry for the compact range visual: every completed range (and the
    # current price) on one shared price axis, as % offsets.
    done = [c for c in cards if c["status"] == VALID]
    if done:
        lo = min([c["l"] for c in done] + ([price] if price is not None else []))
        hi = max([c["h"] for c in done] + ([price] if price is not None else []))
        span = (hi - lo) or 1.0
        for c in done:
            c["bar_left"] = round((c["l"] - lo) / span * 100, 2)
            c["bar_width"] = max(round((c["h"] - c["l"]) / span * 100, 2), 0.6)
            c["bar_close"] = round((c["c"] - lo) / span * 100, 2)
        price_pct = round((price - lo) / span * 100, 2) if price is not None else None
        axis = {"lo": lo, "hi": hi, "price_pct": price_pct}
    else:
        axis = None
    return {
        "date": day, "cards": cards, "alignment": alignment(cards), "axis": axis,
        "price": price, "price_state": price_state, "price_time": price_time,
        "live": live, "error": error,
    }


WIDTH_LOOKBACK = 20      # same definition as the backtest (opening_candle_backtest)


def width_state(c15: Dict, day: dt.date, records: List[Dict]) -> Optional[Dict]:
    """Today's 15M opening range versus the previous WIDTH_LOOKBACK sessions
    (range as % of open, strictly earlier days only — same definition as the
    backtest). None when there is too little history."""
    prev = sorted((r for r in records if r["tf"] == "15M" and r["status"] == VALID and r["date"] < day),
                  key=lambda r: r["date"], reverse=True)[:WIDTH_LOOKBACK]
    if len(prev) < WIDTH_LOOKBACK or not c15.get("o"):
        return None
    w = c15["range"] / c15["o"]
    pct = sum((r["range"] / r["o"]) < w for r in prev) / len(prev) * 100
    state = "NARROW" if pct < NARROW_PERCENTILE else "WIDE" if pct >= 100 - NARROW_PERCENTILE else "NORMAL"
    ranges = sorted(r["range"] for r in prev)
    return {"pct": round(pct), "pct_exact": pct, "range": c15["range"], "state": state, "n": len(prev),
            "median_prev": ranges[len(ranges) // 2]}


def _width_context(c15: Dict, day: dt.date, records: List[Dict], expansion: Optional[List[Dict]]) -> List[Dict]:
    """Where today's 15M opening range sits versus the previous 20 sessions,
    and what the 2022–2026 backtest found about the rest of such days.

    Backtest finding (all three indices, in- and out-of-sample): a NARROW
    15M range was followed by a SMALLER-than-usual rest-of-day range — not a
    breakout — and a WIDE one by an average-or-bigger range."""
    ws = width_state(c15, day, records)
    if not ws:
        return []
    pct, n = ws["pct_exact"], ws["n"]
    hist = {b["bucket"].split()[0]: b for b in (expansion or [])}
    if ws["state"] == "NARROW":
        b = hist.get("narrow")
        ev = (f" In the 2022–26 backtest such days moved a median ×{b['median_ratio']} of a normal rest-of-day "
              f"range and beat it only {b['expanded_pct']}% of the time (n={b['n']}).") if b else ""
        return [{"tone": "warn", "text": f"15M opening range ({c15['range']:g} pts) is narrow — narrower than "
                 f"{round(100 - pct)}% of the previous {n} sessions. Narrow openings have historically led to "
                 f"QUIETER days, not breakouts; time decay works against option buyers.{ev}"}]
    if ws["state"] == "WIDE":
        b = hist.get("wide")
        ev = (f" In the 2022–26 backtest such days moved a median ×{b['median_ratio']} of a normal rest-of-day "
              f"range and beat it {b['expanded_pct']}% of the time (n={b['n']}).") if b else ""
        return [{"tone": "neut", "text": f"15M opening range ({c15['range']:g} pts) is wide — wider than "
                 f"{round(pct)}% of the previous {n} sessions. Wide openings have historically kept moving "
                 f"through the day; direction is still a coin flip.{ev}"}]
    return []


def buyer_context(snapshot: Dict, stats: List[Dict], records: List[Dict],
                  expansion: Optional[List[Dict]] = None) -> List[Dict]:
    """Plain-English context derived from calculated states only."""
    msgs: List[Dict] = []
    cards = snapshot["cards"]
    done = [c for c in cards if c["status"] == VALID]
    al = snapshot["alignment"]["state"]
    if not done:
        pend = [c for c in cards if c["status"] == PENDING]
        if pend:
            msgs.append({"tone": "neut", "text": f"Opening candles still forming — the first completes at {pend[0]['end'].strftime('%H:%M')}. No directional read yet."})
        else:
            msgs.append({"tone": "warn", "text": "Data is incomplete; no reliable directional assessment is available."})
        return msgs
    if snapshot["price_state"] in ("STALE", "UNAVAILABLE"):
        msgs.append({"tone": "warn", "text": f"Current price is {snapshot['price_state'].lower()} — position versus the opening ranges is not assessed."})
    positions = {c["position"] for c in done if c["position"]}
    breaks = {c["break_so_far"] for c in done}
    if not snapshot.get("live"):
        judged = [r for r in records if r["date"] == snapshot["date"] and r["outcome_status"] == "OK"]
        if judged:
            parts = ", ".join(f"{r['tf']} {r['quality'].replace('_', ' ').lower()}" for r in judged)
            text = f"Session closed with {al.lower()}. Breakout quality: {parts}."
            r15 = next((r for r in judged if r["tf"] == "15M"), None)
            if r15:
                text += f" The index finished {r15['session_dir'].lower()} versus the 09:30 close."
            msgs.append({"tone": "neut", "text": text})
        else:
            msgs.append({"tone": "neut", "text": f"Session closed with {al.lower()}; its outcome could not be judged ({snapshot['date']:%d %b} data incomplete)."})
    elif al in ("BULLISH ALIGNMENT", "BEARISH ALIGNMENT"):
        side = "Bullish" if al.startswith("BULL") else "Bearish"
        want = "UP" if side == "Bullish" else "DOWN"
        if positions == {"INSIDE"}:
            msgs.append({"tone": "neut", "text": f"{side} opening alignment; price is currently inside the opening ranges."})
        elif want in breaks or "BOTH" in breaks:
            msgs.append({"tone": "good" if side == "Bullish" else "bad",
                         "text": f"{side} alignment; {'upside' if want == 'UP' else 'downside'} breakout observed, but continuation is not yet confirmed."})
        else:
            msgs.append({"tone": "neut", "text": f"{side} opening alignment ({snapshot['alignment']['why']})."})
    elif al == "MIXED SIGNALS":
        msgs.append({"tone": "warn", "text": "Timeframes disagree; directional confidence is limited."})
    elif snapshot.get("live"):
        msgs.append({"tone": "neut", "text": "Only one opening candle has completed — wait for more timeframes before reading direction."})
    if "BOTH" in breaks and snapshot.get("live"):
        msgs.append({"tone": "warn", "text": "Price has already traded through both sides of an opening range — two-way chop."})
    c15 = next((c for c in done if c["tf"] == "15M"), None)
    if c15:
        msgs.extend(_width_context(c15, snapshot["date"], records, expansion))
    msgs.append({"tone": "neut", "text": "Underlying index behaviour only. An option's result also depends on IV, time decay, spread, liquidity, strike and expiry — none of which are assessed here."})
    return msgs


def _snapshot_width(snapshot: Dict, records: List[Dict]) -> Optional[Dict]:
    c15 = next((c for c in snapshot["cards"] if c["tf"] == "15M" and c["status"] == VALID), None)
    return width_state(c15, snapshot["date"], records) if c15 else None


# ── report ──────────────────────────────────────────────────────────────────

def build_report(index: str, now: Optional[dt.datetime] = None, n_sessions: int = DEFAULT_SESSIONS,
                 fetch_range=None, fetch_intraday=None, cache=None, is_trading_day=None,
                 window_min: int = FALSE_BREAK_WINDOW_MIN, expansion: Optional[List[Dict]] = None) -> Dict:
    """Everything the page, API and CSV need. Pure apart from the injected
    fetchers/cache, so tests never reach the broker."""
    index = (index or "NIFTY").upper()
    now = (now or dt.datetime.now(IST)).astimezone(IST)
    is_trading_day = is_trading_day or _is_trading_day
    days = latest_sessions(now, n_sessions, is_trading_day)
    today = now.date()
    today_open = is_trading_day(today) and now.time() >= SESSION_OPEN
    # Upstox's historical endpoint excludes the running day — today's bars
    # (including today's completed session after 15:30) come from intraday.
    tb = load_today_bars(index, fetch_intraday=fetch_intraday, cache=cache) if today_open else None
    past = [d for d in days if d != today]
    hist = load_history_bars(index, past, fetch_range=fetch_range, cache=cache) if past else {"bars": {}, "errors": {}}
    if today in days and tb is not None:
        hist["bars"][today] = tb["bars"].get(today, [])
        if not hist["bars"][today]:
            hist["errors"][today] = tb["error"] or "No intraday candles for today"

    records: List[Dict] = []
    for d in days:
        bars = hist["bars"].get(d, [])
        for tf, m in TIMEFRAMES:
            rec = build_opening_candle(d, bars, tf, m)
            if rec["status"] == MISSING and d in hist["errors"]:
                rec["reason"] = hist["errors"][d]
            rec.update(analyze_outcome(rec, bars, window_min=window_min))
            records.append(rec)

    stats = timeframe_stats(records)
    counts = {s: sum(r["status"] == s for r in records) for s in (VALID, INCOMPLETE, MISSING, INVALID)}
    complete_sessions = sum(
        1 for d in days if all(r["status"] == VALID for r in records if r["date"] == d)
    )

    live = today_open and now.time() < SESSION_END
    if tb is not None:
        snap_day, snap_bars, snap_err = today, tb["bars"].get(today, []), tb["error"]
        if not snap_bars and now < _minute(today, SESSION_OPEN, 1):
            snap_err = ""  # nothing can exist before 09:16 — not an error
    else:  # before the open / holiday: show the latest completed session
        snap_day = days[0] if days else today
        snap_bars, snap_err = hist["bars"].get(snap_day, []), hist["errors"].get(snap_day, "")
    snapshot = current_snapshot(snap_day, snap_bars, now, live=live, error=snap_err)
    snapshot["is_today"] = snap_day == today

    return {
        "index": index,
        "generated_at": now,
        "sessions": days,
        "records": records,
        "stats": stats,
        "evidence": evidence(records, stats),
        "snapshot": snapshot,
        "context": buyer_context(snapshot, stats, records, expansion),
        "width": _snapshot_width(snapshot, records),
        "summary": {
            "sessions": len(days),
            "expected": len(days) * len(TIMEFRAMES),
            "valid": counts[VALID], "incomplete": counts[INCOMPLETE],
            "missing": counts[MISSING], "invalid": counts[INVALID],
            "complete_sessions": complete_sessions,
            "from": days[-1] if days else None, "to": days[0] if days else None,
        },
        "config": {
            "flat_pct": FLAT_PCT, "window_min": window_min, "fresh_seconds": FRESH_SECONDS,
            "narrow_percentile": NARROW_PERCENTILE, "min_align": MIN_ALIGN_CANDLES,
        },
    }


CSV_HEADERS = [
    "Date", "Timeframe", "Start", "End", "Open", "High", "Low", "Close", "Color",
    "Range", "Body", "Upper Wick", "Lower Wick", "Body/Range", "First Break",
    "First Break Time", "First Close Break", "Range Broken", "Session Close",
    "Session Direction", "Session Move", "MFE", "MAE", "Breakout Quality",
    "Data Status", "Note",
]


def csv_row(r: Dict) -> List:
    def f(x):
        return "" if x is None else (f"{x:.2f}" if isinstance(x, float) else x)

    def t(x):
        return x.strftime("%H:%M") if x else ""

    return [
        r["date"].isoformat(), r["tf"], t(r["start"]), t(r["end"]), f(r["o"]), f(r["h"]),
        f(r["l"]), f(r["c"]), r["color"] or "", f(r["range"]), f(r["body"]), f(r["upper_wick"]),
        f(r["lower_wick"]), "" if r["body_to_range"] is None else r["body_to_range"],
        r["first_break"] or "", t(r["first_break_time"]), r["close_break"] or "",
        r["broken"] or "", f(r["session_close"]), r["session_dir"] or "", f(r["session_move"]),
        f(r["mfe"]), f(r["mae"]), r["quality"], r["status"], r["reason"] or r["outcome_reason"] or "",
    ]


def filter_records(records: List[Dict], tf: str = "", date_from: Optional[dt.date] = None,
                   date_to: Optional[dt.date] = None, status: str = "") -> List[Dict]:
    """Deterministic table filter + fixed order: date desc, then 1M, 3M, 5M, 15M."""
    rows = [
        r for r in records
        if (not tf or r["tf"] == tf)
        and (date_from is None or r["date"] >= date_from)
        and (date_to is None or r["date"] <= date_to)
        and (not status or r["status"] == status)
    ]
    rows.sort(key=lambda r: (-r["date"].toordinal(), TF_ORDER[r["tf"]]))
    return rows
