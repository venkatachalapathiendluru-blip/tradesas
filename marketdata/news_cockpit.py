"""News page · option-buyer cockpit — what matters right now, by market phase.

PRE_OPEN    trading day 06:00-09:15  expected open, news lean, Asia, today's plan
LIVE        09:15-15:30              open vs the call, news since the open,
                                     time-of-day windows, theta / expiry clock
POST_CLOSE  trading day after 15:30  how today's call did, news since the close,
            (and before 06:00)        US session tonight, overnight-hold checklist
CLOSED_DAY  weekend / holiday        next open, news since the last close,
                                     week-ahead events, Monday checklist

Display only. Reuses data the page already builds (close→open window, the
effect-aware feed, the open-call log, expiry calendar, event calendar).
"""
from __future__ import annotations

import datetime as _dt
import logging

from django.utils import timezone

logger = logging.getLogger(__name__)

OPEN, CLOSE = _dt.time(9, 15), _dt.time(15, 30)
PRE_FROM = _dt.time(6, 0)
LAST_FRESH_BUY = _dt.time(14, 30)


def _ist():
    from marketdata.overnight_monitor import IST

    return IST


def phase_for(now):
    from marketdata.holidays import closed_day_reason, is_trading_day

    t = now.time()
    if not is_trading_day(now.date()):
        return "CLOSED_DAY", closed_day_reason(now.date()) or "Market closed"
    if PRE_FROM <= t < OPEN:
        return "PRE_OPEN", ""
    if OPEN <= t < CLOSE:
        return "LIVE", ""
    return "POST_CLOSE", ""


def _span(delta):
    mins = max(0, int(delta.total_seconds() // 60))
    d, rem = divmod(mins, 1440)
    h, m = divmod(rem, 60)
    if d:
        return f"{d}d {h}h"
    return f"{h}h {m:02d}m" if h else f"{m}m"


def _session_window(now):
    """(label, advice, tone) for the time of day in a live session."""
    t = now.time()
    if t < _dt.time(9, 30):
        return ("Opening range", "Don't chase the first candle — news gaps often reverse by 9:30. Mark the 9:15-9:30 high/low.", "warn")
    if t < _dt.time(11, 30):
        return ("Best window", "Directional buys work best now — only when news and price point the same way.", "good")
    if t < _dt.time(13, 30):
        return ("Midday lull", "Volume dries up and premiums decay — avoid fresh buys; hold winners with a trailing stop.", "warn")
    if t < LAST_FRESH_BUY:
        return ("Last window", "Last chance for a fresh intraday buy — smaller size, quicker targets.", "warn")
    return ("No fresh buys", "After 2:30 PM theta and the square-off clock work against buyers — manage exits only.", "bad")


def _expiry(index, now):
    try:
        from marketdata.expiry_calendar import next_expiry
        from marketdata.holidays import is_trading_day

        exp = next_expiry(index, today=now.date())
        if exp == now.date() and now.time() >= CLOSE:
            exp = next_expiry(index, today=now.date() + _dt.timedelta(days=1))
        # Sessions left including the expiry day (today counts until its close)
        sessions, d = 0, now.date()
        while d <= exp:
            if is_trading_day(d) and not (d == now.date() and now.time() >= CLOSE):
                sessions += 1
            d += _dt.timedelta(days=1)
        return exp, sessions
    except Exception:
        return None, None


# Scheduled release times (public calendars). US data is fixed in New York
# time, so the IST time moves with US daylight saving (CPI 18:00 IST in
# Oct, 19:00 IST in Dec). Types without a fixed time are left out.
RELEASE_TIMES = {
    "US_CPI": ("America/New_York", _dt.time(8, 30)),
    "US_NFP": ("America/New_York", _dt.time(8, 30)),
    "US_FED": ("America/New_York", _dt.time(14, 0)),
    "RBI_MPC": ("Asia/Kolkata", _dt.time(10, 0)),
    "INDIA_CPI": ("Asia/Kolkata", _dt.time(16, 0)),
    "INDIA_GDP": ("Asia/Kolkata", _dt.time(16, 0)),
    "INDIA_BUDGET": ("Asia/Kolkata", _dt.time(11, 0)),
}


def event_release(event_type, day, release_time=None):
    """(IST datetime, 'pre_open' | 'session' | 'after_close') or (None, None).

    ``release_time`` (MarketEvent.release_time, IST) wins over the standard
    time for the event type."""
    spec = ("Asia/Kolkata", release_time) if release_time else RELEASE_TIMES.get(event_type or "")
    if not spec or not day:
        return None, None
    from zoneinfo import ZoneInfo

    at = _dt.datetime.combine(day, spec[1], tzinfo=ZoneInfo(spec[0])).astimezone(ZoneInfo("Asia/Kolkata"))
    if at.date() > day:
        return at, "after_close"
    t = at.time()
    return at, ("pre_open" if t < OPEN else "session" if t <= CLOSE else "after_close")


def _release_text(at, when):
    if at is None:
        return ""
    hm = at.strftime("%-I:%M %p").replace(":00 ", " ")
    return f"{hm} IST" + (" (next day)" if when == "after_close" and at.time() < OPEN else "")


def _events(now, days=7):
    try:
        from accounts.market_events import get_upcoming_events

        out = []
        for e in get_upcoming_events(days):
            if e.event_type in ("EXPIRY_MONTHLY", "EXPIRY_WEEKLY"):
                continue  # seeded under the old Thursday rule — _expiry_events computes them
            at, when = event_release(e.event_type, e.date, getattr(e, "release_time", None))
            out.append({"date": e.date, "title": e.title, "severity": e.severity, "type": e.event_type,
                        "release": _release_text(at, when), "when": when})
        return out
    except Exception:
        return []


def _expiry_events(day, days=7):
    """F&O expiries in the next ``days`` days from the holiday-aware expiry
    calendar (NIFTY weekly Tue, SENSEX weekly Thu, BANKNIFTY monthly), one
    line per date. The events table only held monthly macro dates, so the
    box read "No scheduled events" on a SENSEX expiry day."""
    try:
        from marketdata.expiry_calendar import expiry_weekday, last_weekday_of_month, next_expiry

        by_date = {}
        for idx in ("NIFTY", "SENSEX", "BANKNIFTY"):
            for n in range(3):
                d = next_expiry(idx, n, today=day)
                if d > day + _dt.timedelta(days=days):
                    break
                wd = expiry_weekday(idx)
                monthly = idx == "BANKNIFTY" or d == last_weekday_of_month(d.year, d.month, wd)
                label = f"{idx} {'monthly' if monthly else 'weekly'}"
                if d.weekday() != wd:
                    label += " (moved — holiday)"
                by_date.setdefault(d, []).append((label, monthly))
        return [{"date": d, "title": "Expiry: " + " · ".join(l for l, _ in items),
                 "severity": "HIGH" if any(m for _, m in items) else "MEDIUM",
                 "type": "EXPIRY", "release": "", "when": "session"}
                for d, items in sorted(by_date.items())]
    except Exception:
        return []


def _event_line(e):
    """One checklist line that says WHEN the number lands relative to the session."""
    t = e["title"]
    if e.get("type") == "EXPIRY":
        return (f"{t} today — expiring options lose time value fastest in the afternoon; "
                "next-week contracts decay slower.")
    if e.get("when") == "after_close":
        return (f"{t} — out at {e['release']}, after the close: it moves tomorrow's open, not today's "
                "session. A buy held overnight carries the event.")
    if e.get("when") == "pre_open":
        return f"{t} — out at {e['release']}, before the open: already in the opening price."
    at = f" at {e['release']}" if e.get("release") else ""
    return f"Event today: {t}{at} — size down or wait for the number before buying."


def _today_log(index, day):
    try:
        from marketdata.models import OpenOutlookLog

        return OpenOutlookLog.objects.filter(index=index, session_date=day).first()
    except Exception:
        return None


def _since_open(feed, now):
    start = _ist().localize(_dt.datetime.combine(now.date(), OPEN))
    rows = [a for a in feed or [] if a.get("is_market_relevant", True) and a.get("published_at")
            and start <= a["published_at"] <= now]
    rows.sort(key=lambda a: (-(a.get("impact") or 0), -a["published_at"].timestamp()))
    bull = sum(1 for a in rows if a.get("sentiment") == "BULLISH")
    bear = sum(1 for a in rows if a.get("sentiment") == "BEARISH")
    return rows, bull, bear


def _pct(v):
    return f"{'+' if v > 0 else ''}{v:.2f}%" if v is not None else "—"


def build(since_close=None, feed=None, index="NIFTY", now=None):
    from marketdata.news_since_close import next_open

    ist = _ist()
    now = (now or timezone.now()).astimezone(ist)
    phase, closed_reason = phase_for(now)
    sc = since_close or {}
    counts = sc.get("counts") or {}
    lean = (sc.get("read") or {}).get("direction") or sc.get("lean") or "NONE"
    gap = sc.get("gap_pct")
    exp, dte = _expiry(index, now)
    events = sorted(_events(now) + _expiry_events(now.date()), key=lambda e: e["date"])
    today_ev = [e for e in events if e["date"] == now.date()]
    if phase == "POST_CLOSE":
        # After 15:30 today's expiries and in-session releases are over; only
        # numbers still due tonight (e.g. US data) belong in "Events ahead".
        today_ev = [e for e in today_ev if e.get("when") == "after_close"]
    nxt = next_open(now)
    cards, checklist, stories = [], [], []

    def card(k, v, sub="", tone=""):
        cards.append({"k": k, "v": v, "sub": sub, "tone": tone})

    lean_tone = "dn" if lean == "BEARISH" else "up" if lean == "BULLISH" else "wn"
    lean_txt = {"BEARISH": "▼ Bearish", "BULLISH": "▲ Bullish", "MIXED": "● Mixed"}.get(lean, "● Flat")
    exp_txt = (f"{exp:%a %d %b}" if exp else "—")
    expiry_today = exp == now.date() if exp else False
    dte_sub = ("expiry today — fastest decay after 1 PM" if expiry_today
               else f"{dte} session{'s' if dte != 1 else ''} left, incl. expiry day") if dte is not None else ""

    if phase == "PRE_OPEN":
        target, target_label = ist.localize(_dt.datetime.combine(now.date(), OPEN)), "to the open"
        title = f"Pre-open · {index} opens at 9:15"
        card("Expected open", _pct(gap), "global moves since the close × 0.5", "up" if (gap or 0) >= 0.15 else "dn" if (gap or 0) <= -0.15 else "wn")
        card("News since the close", lean_txt, f"{counts.get('bear', 0)}▼ {counts.get('bull', 0)}▲ major stories", lean_tone)
        asia = [c for c in sc.get("cues") or [] if c.get("name") in ("Nikkei 225", "Hang Seng") and c.get("moved")]
        card("Asia now", " · ".join(f"{c['name'].split()[0]} {_pct(c['pct'])}" for c in asia) or "not open yet",
             "first real price signal of the day", "")
        card("Expiry", exp_txt, dte_sub, "dn" if expiry_today else "")
        checklist = [
            "8:45 — check GIFT Nifty. If it disagrees with the expected open by more than 0.3%, trust GIFT.",
            "9:00–9:08 — the NSE pre-open auction shows the actual opening price.",
            "Holding overnight? Your exit plan is in “My position” below — act in the first 5 minutes.",
            "No fresh buy at 9:15. Let the 9:15–9:30 candle form; news-driven gaps often reverse.",
        ]
    elif phase == "LIVE":
        target, target_label = ist.localize(_dt.datetime.combine(now.date(), CLOSE)), "to the close"
        title = f"Market live · {index}"
        log = _today_log(index, now.date())
        if log and log.open_gap_pct is not None:
            card("Open vs the call", _pct(log.open_gap_pct), f"called {log.gap_call.lower() or '—'} ({_pct(log.implied_gap_pct)})"
                 + (" · ✓" if log.gap_call_ok else " · ✕" if log.gap_call_ok is False else ""),
                 "up" if log.open_gap_pct > 0 else "dn" if log.open_gap_pct < 0 else "")
        else:
            card("Open vs the call", lean_txt, "graded at 10:20 AM", lean_tone)
        stories, sb, ss = _since_open(feed, now)
        card("News since the open", f"{ss}▼ {sb}▲", f"{len(stories)} market stories today",
             "dn" if ss > sb else "up" if sb > ss else "")
        wl, wadv, wtone = _session_window(now)
        card("Session window", wl, wadv, {"good": "up", "warn": "wn", "bad": "dn"}[wtone])
        card("Expiry", exp_txt, dte_sub, "dn" if expiry_today else "")
        checklist = [wadv,
                     "Trade the news only when price agrees: a bearish headline + index below VWAP, or bullish + above.",
                     "A fresh high-impact headline (⚡) can reverse the trend — tighten stops when one lands.",
                     "Hard rule: no fresh buys after 2:30 PM; square off by 3:15."]
        if expiry_today:
            checklist.insert(1, "Expiry day: premiums can halve in an hour after 1 PM — book profits early, never average down.")
        stories = stories[:6]
    else:
        target, target_label = nxt, "to the next open"
        if phase == "CLOSED_DAY":
            label = "Weekend" if now.weekday() >= 5 else "Market holiday"
            title = f"{label} · next open {nxt:%a %d %b} 9:15"
        else:
            title = f"After the close · next open {nxt:%a %d %b} 9:15"
        from marketdata.overnight_monitor import last_india_close

        last_day = last_india_close(now).date()
        log = _today_log(index, last_day)
        if log and log.status == "GRADED":
            card("Today's call" if last_day == now.date() else f"{last_day:%a}'s call", ("✓ right" if log.lean_ok else "✕ wrong" if log.lean_ok is False else "not graded"),
                     f"lean {log.news_lean.lower()} · open {_pct(log.open_gap_pct)} · day {_pct(log.day_close_pct)}",
                     "up" if log.lean_ok else "dn" if log.lean_ok is False else "")
        card("News since the close", lean_txt, f"{counts.get('bear', 0)}▼ {counts.get('bull', 0)}▲ major · {sc.get('hours', 0)} h of news", lean_tone)
        card("Expected open", _pct(gap), "global moves since the close × 0.5 — firm up at 8:45", "up" if (gap or 0) >= 0.15 else "dn" if (gap or 0) <= -0.15 else "wn")
        card("Expiry", exp_txt, dte_sub, "dn" if dte is not None and dte <= 2 else "")
        if phase == "CLOSED_DAY":
            checklist = [
                "Weekend decay is mostly priced in by Friday's close — the open decides, not the calendar.",
                "Asian markets open from 5:30 AM on the next session day — the first real price signal.",
                "GIFT Nifty trades from 6:30 AM — check it at 8:45 before planning a trade.",
                "Holding a position? “My position” below shows its price at the open and your exit line.",
            ]
        else:
            checklist = [
                "US markets open at 7 PM IST — the biggest overnight driver for the next open.",
                "Holding overnight? Set the exit plan now (“My position” below) — gaps don't wait.",
                "Re-check this page before 9:00 AM — news since the close keeps updating.",
                "No position? Don't pre-decide a direction tonight; the first 15 minutes decide.",
            ]
    if today_ev and phase in ("PRE_OPEN", "LIVE"):
        for e in reversed(today_ev[:2]):
            checklist.insert(0, _event_line(e))
    upcoming = [e for e in events if e["date"] > now.date()][:4]
    return {
        "phase": phase, "title": title, "now": now,
        "target_iso": target.isoformat(), "target_label": target_label, "countdown": _span(target - now),
        "cards": cards, "checklist": checklist[:5], "stories": stories,
        "events_today": today_ev, "events_next": upcoming, "index": index,
    }
