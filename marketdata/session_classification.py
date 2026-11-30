"""
marketdata/session_classification.py — deterministic daily-session classification.

Single source of truth for the two concepts rendered in the Session History
table (/marketdata/history/):

* Session Move  →  BUY CE / BUY PE / SIDEWAYS
    The *tradable* net direction of the session, measured as the close-to-close
    percent move vs the previous trading day's close, with a minimum-magnitude
    deadband (SESSION_MOVE_DEADBAND_PCT = 0.3).  Moves inside the deadband are
    SIDEWAYS because an option-buyer gets no meaningful premium move from them.
    This is the actionable option-buyer signal.

* Sentiment  →  Bullish / Bearish / Neutral
    The raw net direction of the session — the *sign* of the close-to-close
    change, with NO magnitude filter.  A day that closes -0.03% vs the previous
    close is therefore "Bearish" (backward), while its Session Move is
    "SIDEWAYS" (too small to trade).  The two concepts are intentionally
    different and both correct.

This mirrors the historic inline logic in marketdata.views.record_list so
classification and display derive from one tested, deterministic function.
No datetime.now(), no DB access, no market-data fetching — the caller supplies
the inputs (previous close is the immediately preceding stored trading day).

SESSION_CLASSIFICATION_VERSION is a traceability tag; no schema changes exist.
"""

from __future__ import annotations

from typing import Any, Dict, Optional

#: Version tag for the classification contract (v1 = legacy inline logic in
#: record_list; v2 = the shared deterministic calculator below. Output-identical).
SESSION_CLASSIFICATION_VERSION = "v2"

#: Minimum close-to-close % move required before a session is classified as a
#: directional (BUY CE / BUY PE) signal; smaller moves are SIDEWAYS.
SESSION_MOVE_DEADBAND_PCT = 0.3


def _to_float(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def classify_session(
    previous_close,
    open_,
    high,
    low,
    close,
) -> Dict[str, Any]:
    """Classify one daily session purely from its OHLC + previous close.

    Deterministic: same inputs always produce the same outputs.  Missing
    previous close means no net move can be established (pct_change None,
    session SIDEWAYS, direction Neutral) — the caller decides whether that row
    should even be displayed.

    Returns a dict with the fields record_list historically computed inline:
    session_type, net_direction, micro_move, points, pct_change,
    day_range_pct, gap_pts, move_bar_pct, range_pts, range_bar_pct,
    trend_efficiency, trend_quality, plus the raw inputs for auditing.
    """
    prev_c = _to_float(previous_close)
    c = _to_float(close)
    o = _to_float(open_)
    h = _to_float(high)
    l = _to_float(low)

    # Missing price / previous close: no classification possible.
    if c is None or o is None or h is None or l is None:
        return {
            "session_type": "SIDEWAYS",
            "net_direction": "Neutral",
            "micro_move": True,
            "points": None,
            "pct_change": None,
            "day_range_pct": None,
            "gap_pts": None,
            "move_bar_pct": 0,
            "range_pts": None,
            "range_bar_pct": 0,
            "trend_efficiency": 0,
            "trend_quality": "CHOP",
            "previous_close": prev_c,
            "open": o,
            "high": h,
            "low": l,
            "close": c,
        }

    # Close-to-close net move (matches the legacy points/pct_change semantics).
    points = round(c - prev_c, 2) if prev_c is not None else None
    pct_change = (
        round(points / prev_c * 100, 2) if prev_c else None
    )

    # Session Move — magnitude-thresholded signal direction.
    _pct = pct_change or 0
    if _pct > SESSION_MOVE_DEADBAND_PCT:
        session_type = "CE"
    elif _pct < -SESSION_MOVE_DEADBAND_PCT:
        session_type = "PE"
    else:
        session_type = "SIDEWAYS"

    # Sentiment — raw sign of the net move, no magnitude filter.
    if points is not None and points > 0:
        net_direction = "Bullish"
    elif points is not None and points < 0:
        net_direction = "Bearish"
    else:
        net_direction = "Neutral"

    # True when the net move is inside the tradability deadband.
    micro_move = (
        pct_change is not None and abs(pct_change) < SESSION_MOVE_DEADBAND_PCT
    )

    _rng = h - l
    day_range_pct = round(_rng / c * 100, 2) if c else None
    gap_pts = round(o - prev_c, 2) if (prev_c is not None and points != 0) else None
    move_bar_pct = min(100, round(abs(_pct) * 40))
    range_pts = round(_rng, 0)
    range_bar_pct = min(100, round((day_range_pct or 0) * 33))

    _body = abs(c - o)
    trend_efficiency = round(_body / _rng * 100) if _rng else 0
    if trend_efficiency >= 60:
        trend_quality = "TREND"
    elif trend_efficiency >= 35:
        trend_quality = "MOD"
    else:
        trend_quality = "CHOP"

    return {
        "session_type": session_type,
        "net_direction": net_direction,
        "micro_move": micro_move,
        "points": points,
        "pct_change": pct_change,
        "day_range_pct": day_range_pct,
        "gap_pts": gap_pts,
        "move_bar_pct": move_bar_pct,
        "range_pts": range_pts,
        "range_bar_pct": range_bar_pct,
        "trend_efficiency": trend_efficiency,
        "trend_quality": trend_quality,
        "previous_close": prev_c,
        "open": o,
        "high": h,
        "low": l,
        "close": c,
    }


def classify_series(records):
    """Classify an ordered list of daily records using their actual previous close.

    ``records`` must be sorted ascending by date. Each record's previous close is
    the immediately preceding *stored* close in the list — never the stored
    ``points`` field, which can be zero/stale on gap-boundary or legacy rows.
    Returns a list of classify_session() results, one per input record, in the
    same order. Records are expected to support attribute access to
    ``.open/.high/.low/.close``.
    """
    results = []
    prev_close = None
    for rec in records:
        clf = classify_session(
            prev_close,
            float(rec.open),
            float(rec.high),
            float(rec.low),
            float(rec.close),
        )
        results.append(clf)
        prev_close = clf["close"]
    return results


def apply_classification(record, previous_close) -> Dict[str, Any]:
    """Assign classification result onto ``record`` as the attributes the
    history template consumes (record.objects can be plain instances)."""
    clf = classify_session(
        previous_close,
        float(record.open),
        float(record.high),
        float(record.low),
        float(record.close),
    )
    for key in (
        "session_type",
        "net_direction",
        "micro_move",
        "points",
        "pct_change",
        "day_range_pct",
        "gap_pts",
        "move_bar_pct",
        "range_pts",
        "range_bar_pct",
        "trend_efficiency",
        "trend_quality",
    ):
        setattr(record, key, clf[key])
    record.final_decision = clf["net_direction"]
    return clf