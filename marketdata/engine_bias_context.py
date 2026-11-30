"""War Room: put the engine's bull/bear score in time when the market is shut.

Off-hours the master engine still returns a score, but it is computed from the
last session's trend, OI and momentum. It does not include news or global
moves since the close. Shown bare ("BULLISH 6.2 — favours buying CALLS") it
reads as a call for the next open. This returns what the page needs to say
whose read it is, and whether the since-close evidence disagrees.

Display only — the engine score and every trading path are unchanged.
"""
from __future__ import annotations

import datetime as _dt

OPEN_MIN, CLOSE_MIN = 9 * 60 + 15, 15 * 60 + 30
_OPEN_TXT = {"GAP_UP": "a gap-up open", "GAP_DOWN": "a gap-down open", "FLAT": "a flat open"}


def _session_open(day: _dt.date) -> bool:
    if day.weekday() >= 5:
        return False
    try:
        from marketdata.holidays import closed_day_reason

        return not closed_day_reason(day)
    except Exception:
        return True


def last_session(now: _dt.datetime) -> _dt.date:
    """The most recent session whose close has passed."""
    d = now.date()
    if not (_session_open(d) and now.hour * 60 + now.minute >= CLOSE_MIN):
        d -= _dt.timedelta(days=1)
    for _ in range(10):
        if _session_open(d):
            return d
        d -= _dt.timedelta(days=1)
    return d


def next_open(now: _dt.datetime) -> _dt.date:
    """The next session whose 9:15 open is still ahead."""
    d = now.date()
    if not (_session_open(d) and now.hour * 60 + now.minute < OPEN_MIN):
        d += _dt.timedelta(days=1)
    for _ in range(10):
        if _session_open(d):
            return d
        d += _dt.timedelta(days=1)
    return d


def is_live(now: _dt.datetime) -> bool:
    m = now.hour * 60 + now.minute
    return _session_open(now.date()) and OPEN_MIN <= m < CLOSE_MIN


def _side(direction):
    d = str(direction or "").upper()
    if d in ("BULLISH", "GAP_UP", "UP"):
        return 1
    if d in ("BEARISH", "GAP_DOWN", "DOWN"):
        return -1
    return 0


def build(engine_direction, news_lean=None, open_read=None, now=None):
    """None while the market is live; else {as_of, next_open, news, conflict, note}."""
    if now is None or is_live(now):
        return None
    sess = last_session(now)
    as_of = "today's close" if sess == now.date() else f"{sess:%a %d %b} close"
    open_dir = (open_read or {}).get("direction")
    move = (open_read or {}).get("predicted_move")
    open_txt = _OPEN_TXT.get(open_dir)
    if open_txt and move is not None:
        open_txt += f" ({float(move):+.2f}%)"

    eng = _side(engine_direction)
    news = _side(news_lean)
    opn = _side(open_dir)
    against = []
    if eng and news and news != eng:
        against.append(f"news since the close leans {str(news_lean).lower()}")
    if eng and opn and opn != eng:
        against.append(f"the outlook expects {_OPEN_TXT.get(open_dir, 'the opposite open')}")
    conflict = bool(against)

    parts = []
    if news_lean:
        parts.append(f"news since the close: {str(news_lean).lower()}")
    if open_txt:
        parts.append(f"expected {open_txt}")
    since = ("Since the close — " + " · ".join(parts) + ".") if parts else ""
    nxt = next_open(now)
    if nxt == now.date():
        opens = "today at 9:15 AM"
    elif nxt == now.date() + _dt.timedelta(days=1):
        opens = "tomorrow at 9:15 AM"
    else:
        opens = f"{nxt:%a %d %b} at 9:15 AM"
    return {
        "opens": opens,
        "as_of": as_of,
        "next_open": open_txt,
        "news_lean": news_lean,
        "conflict": conflict,
        "against": " and ".join(against),
        "since": since,
        "resume": "Live scores resume at 9:20 AM",
    }
