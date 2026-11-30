"""Public track record — official calls only, counted from TRACKING_START.

Shown on the landing page in place of the old testimonials (20 Oct 2026):
those were invented — no subscriber existed and nothing had traded live — and
fake testimonials / return claims are what SEBI's advertising rules for
advisers and research analysts prohibit. This shows only what the platform
actually called, win or lose, from the day results started being tracked.

Counts the calls subscribers receive (accounts.official_call), not every
engine signal. A call is a win when it resolved WIN_T1/WIN_T2 or closed with
positive P&L; PENDING calls are listed as open, never counted either way.
"""
from __future__ import annotations

import datetime as _dt
import math

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

CACHE_KEY = "public_track_record:v3"   # v3: credibility keys added 22 Oct 2026
CACHE_TTL = 600
INDICES = ("NIFTY", "BANKNIFTY", "SENSEX")
# Below this many resolved calls the page says the sample is too small to
# judge an edge (a 50 % coin-flipper shows 40-60 % for ~100 calls).
SAMPLE_MIN = 100


def tracking_start() -> _dt.date:
    raw = getattr(settings, "TRACKING_START", "2026-10-20")
    try:
        return _dt.date.fromisoformat(str(raw))
    except ValueError:
        return _dt.date(2026, 10, 20)


def wilson_interval(wins: int, n: int, z: float = 1.96):
    """95 % Wilson score interval for a win rate, as (lo %, hi %) or (None, None).
    Unlike p ± 1.96·SE it stays inside 0–100 and is honest at small n."""
    if not n:
        return None, None
    p = wins / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return round(max(0.0, centre - half) * 100, 1), round(min(1.0, centre + half) * 100, 1)


def _profit_factor(values):
    """Gross gains ÷ gross losses; None when there is nothing lost yet (shown
    as 'no losses yet', never as infinity) or nothing at all."""
    gains = sum(v for v in values if v > 0)
    losses = -sum(v for v in values if v < 0)
    if losses == 0:
        return None
    return round(gains / losses, 2)


def _drawdown_and_streak(rows):
    """``rows`` = chronological [(points, is_loss)]. Returns (max drawdown in
    points from the running peak of cumulative points — the peak starts at 0,
    so an opening loss counts — longest run of consecutive losses, and the most
    points given back by one run of consecutive losses)."""
    eq = peak = dd = 0.0
    run_n = run_pts = 0
    worst_n, worst_pts = 0, 0.0
    for pts, lost in rows:
        if pts is not None:
            eq += pts
            peak = max(peak, eq)
            dd = max(dd, peak - eq)
        if lost:
            run_n += 1
            run_pts += pts or 0
            worst_n = max(worst_n, run_n)
            worst_pts = min(worst_pts, run_pts)
        else:
            run_n, run_pts = 0, 0.0
    return round(dd, 1), worst_n, round(worst_pts, 1)


def sample_note(resolved: int, start: _dt.date, win_rate=None, lo=None, hi=None, pf=None) -> str:
    since = f"{start.day} {start:%b %Y}"
    if resolved < SAMPLE_MIN:
        return f"Early days: {resolved} call{'' if resolved == 1 else 's'} since {since} — too few to judge an edge."
    text = f"{resolved} calls since {since}: {win_rate}% won (95% range {lo}–{hi}%)"
    return text + (f", profit factor {pf}." if pf is not None else ".")


def _summary(calls, resolved_rows):
    """Win / P&L / points figures for one population. ``resolved_rows`` are
    chronological dicts with pnl (display-rule %, or None), points, win, loss."""
    n = len(resolved_rows)
    wins = sum(1 for r in resolved_rows if r["win"])
    pnls = [r["pnl"] for r in resolved_rows if r["pnl"] is not None]
    pts = [r["points"] for r in resolved_rows if r["points"] is not None]
    return {
        "calls": len(calls), "resolved": n, "open": len(calls) - n,
        "wins": wins, "losses": n - wins,
        "win_rate": round(wins / n * 100, 1) if n else None,
        "net_pnl_pct": round(sum(pnls), 1) if pnls else None,
        "points_total": round(sum(pts), 1) if pts else None,
    }


def _avg(vals):
    vals = [v for v in vals if v is not None]
    return round(sum(vals) / len(vals), 1) if vals else None


def build(now=None) -> dict:
    from accounts.models import TradeSignal
    from accounts.official_call import IST, official_ids
    from accounts.signal_grading import is_loss, is_ungraded, is_win
    from accounts.signal_pnl import display_pnl, signal_points

    now = now or timezone.now()
    start = tracking_start()
    since = IST.localize(_dt.datetime.combine(start, _dt.time(0, 0)))
    sigs = list(TradeSignal.objects.filter(direction__in=["CE", "PE"], generated_at__gte=since,
                                           generated_at__lte=now).order_by("generated_at", "id"))
    ids = official_ids(sigs)
    calls = [s for s in sigs if s.id in ids]
    resolved = [s for s in calls if s.outcome != "PENDING"]

    # Same rules as the Signal Log row (accounts.views.signals_page): the
    # stored P&L under the one display rule (signal_pnl.display_pnl), points
    # from the entry-range midpoint, hidden exactly when the % is hidden;
    # win / loss by signal_grading (a time exit counts by its sign).
    def row(s):
        pnl = display_pnl(s.pnl_pct)
        return {"sig": s, "pnl": pnl,
                "points": signal_points(s.entry_lo, s.entry_hi, s.exit_price) if pnl is not None else None,
                "win": is_win(s.outcome, s.pnl_pct), "loss": is_loss(s.outcome, s.pnl_pct)}

    rows = [row(s) for s in resolved]
    base = _summary(calls, rows)
    wins, n = base["wins"], base["resolved"]
    pnls = [r["pnl"] for r in rows if r["pnl"] is not None]
    pts = [r["points"] for r in rows if r["points"] is not None]
    sessions = len({s.generated_at.astimezone(IST).date() for s in calls})
    recent = [{"date": s.generated_at.astimezone(IST).strftime("%d %b %H:%M"), "index": s.index,
               "side": s.direction, "strike": s.strike, "outcome": s.outcome,
               "pnl_pct": round(float(s.pnl_pct), 1) if s.pnl_pct is not None and s.outcome != "PENDING" else None,
               "points": signal_points(s.entry_lo, s.entry_hi, s.exit_price) if s.outcome != "PENDING" else None}
              for s in reversed(calls[-8:])]

    lo, hi = wilson_interval(wins, n)
    dd, streak_n, streak_pts = _drawdown_and_streak([(r["points"], r["loss"]) for r in rows])
    pf = _profit_factor(pts)
    resolved_days = sorted({r["sig"].generated_at.astimezone(IST).date() for r in rows})
    by_index = []
    for ix in INDICES:
        ix_calls = [s for s in calls if s.index == ix]
        if not ix_calls:
            continue
        ix_rows = [r for r in rows if r["sig"].index == ix]
        d = {"index": ix, **_summary(ix_calls, ix_rows)}
        d["win_rate_lo"], d["win_rate_hi"] = wilson_interval(d["wins"], d["resolved"])
        d["profit_factor"] = _profit_factor([r["points"] for r in ix_rows if r["points"] is not None])
        by_index.append(d)
    return {
        "since": start,
        "calls": len(calls),
        "resolved": n,
        "open": len(calls) - n,
        "wins": wins,
        "losses": n - wins,
        "win_rate": base["win_rate"],
        "net_pnl_pct": base["net_pnl_pct"],
        "avg_pnl_pct": round(sum(pnls) / len(pnls), 1) if pnls else None,
        "points_total": base["points_total"],
        "points_avg": round(sum(pts) / len(pts), 1) if pts else None,
        "sessions": sessions,
        "recent": recent,
        # ── credibility measures (22 Oct 2026) ──
        "days_covered": len(resolved_days),
        "first_day": resolved_days[0] if resolved_days else None,
        "last_day": resolved_days[-1] if resolved_days else None,
        "ungraded": sum(1 for s in calls if is_ungraded(s)),
        "unpriced": sum(1 for r in rows if r["points"] is None),
        "win_rate_lo": lo,
        "win_rate_hi": hi,
        "avg_win_pts": _avg([r["points"] for r in rows if r["win"]]),
        "avg_loss_pts": _avg([r["points"] for r in rows if r["loss"]]),
        "avg_win_pct": _avg([r["pnl"] for r in rows if r["win"]]),
        "avg_loss_pct": _avg([r["pnl"] for r in rows if r["loss"]]),
        "profit_factor": pf,
        "profit_factor_pct": _profit_factor(pnls),
        "max_drawdown_pts": dd if rows else None,
        "worst_losing_streak": streak_n,
        "worst_losing_streak_pts": streak_pts,
        "by_index": by_index,
        "sample_min": SAMPLE_MIN,
        "is_early": n < SAMPLE_MIN,
        "sample_note": sample_note(n, start, base["win_rate"], lo, hi, pf),
    }


def public_track_record() -> dict:
    hit = cache.get(CACHE_KEY)
    if hit is not None:
        return hit
    try:
        data = build()
    except Exception:  # landing page must render even if the DB hiccups
        data = {"since": tracking_start(), "calls": 0, "resolved": 0, "open": 0, "wins": 0, "losses": 0,
                "win_rate": None, "net_pnl_pct": None, "avg_pnl_pct": None, "points_total": None, "points_avg": None,
                "sessions": 0, "recent": [], "days_covered": 0, "first_day": None, "last_day": None,
                "ungraded": 0, "unpriced": 0, "win_rate_lo": None, "win_rate_hi": None,
                "avg_win_pts": None, "avg_loss_pts": None, "avg_win_pct": None, "avg_loss_pct": None,
                "profit_factor": None, "profit_factor_pct": None, "max_drawdown_pts": None,
                "worst_losing_streak": 0, "worst_losing_streak_pts": 0.0, "by_index": [],
                "sample_min": SAMPLE_MIN, "is_early": True,
                "sample_note": "Track record is temporarily unavailable."}
    cache.set(CACHE_KEY, data, CACHE_TTL)
    return data
