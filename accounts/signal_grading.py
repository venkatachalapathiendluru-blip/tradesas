"""Grade signals the way the algo trades them.

Before 2026-10-11 the resolver modelled a closing premium (Black-Scholes on
the day's close) and called that the outcome. The paper trades on the same
signals booked half at T1, trailed, and time-stopped — so the published win
rate (37 %) and the algo's real result (63-67 %) described different things.

Order of truth, best first:
  1. ``grade_from_trade`` — the linked paper/live AutoTrade's actual result.
  2. ``grade_from_path``  — replay the signal on recorded 5-min option prices
     (traps.OISnapshot): first touch of SL / T1 / T2, else marked to market at
     the 14:30 exit (overnight NIGHTPLAN: next session's 15:15).
  3. the resolver's modelled close (unchanged fallback, accounts.tasks).

Each grader returns ``{"outcome", "pnl_pct", "note"}`` or None.
"""
from __future__ import annotations

import datetime as _dt
import logging
import re

import pytz

logger = logging.getLogger(__name__)
IST = pytz.timezone("Asia/Kolkata")

INTRADAY_EXIT = _dt.time(14, 30)      # "Exit ALL by 2:30 PM"
OVERNIGHT_EXIT = _dt.time(15, 15)
NOTE_TRADE = "[graded on trade"
NOTE_PATH = "[graded on recorded prices"

_REF_RE = re.compile(r"^(?:TradeSignal|WAR_ROOM_AUTO:[A-Z_]+):(\d+)$")


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def signal_id_from_ref(ref):
    m = _REF_RE.match(str(ref or ""))
    return int(m.group(1)) if m else None


def linked_trade(sig):
    """The first CLOSED AutoTrade placed on ``sig`` (paper accounts copy the
    same signal, so the first fill stands for all of them)."""
    from autotrade.models import AutoTrade

    refs = [f"TradeSignal:{sig.id}"] + [f"WAR_ROOM_AUTO:{s}:{sig.id}" for s in
                                        (sig.strategy_source or "TREND", "TREND")]
    return (AutoTrade.objects.filter(signal_ref__in=refs, status="CLOSED")
            .exclude(exit_price__isnull=True).order_by("id").first())


def grade_from_trade(sig, trade):
    entry, qty, pnl = _f(trade.entry_price), _f(trade.quantity), _f(trade.pnl)
    if not entry or not qty or pnl is None:
        return None
    ret = round(pnl / (entry * qty) * 100, 1)
    exit_px = _f(trade.exit_price) or 0
    t2 = _f(sig.target2)
    reason = trade.exit_reason or "?"
    if trade.half_exited or reason == "TARGET":
        outcome = "WIN_T2" if t2 and exit_px >= t2 else "WIN_T1"
    elif reason in ("SL", "DRAWDOWN") or ret <= -10:
        outcome = "LOSS"
    else:
        # time stop / EOD / manual / trail before T1: neither T1 nor SL
        outcome = "EXPIRED"
    return {"outcome": outcome, "pnl_pct": ret, "exit_price": exit_px or None,
            "note": f"{NOTE_TRADE} #{trade.id}: exit {reason} at ₹{exit_px:g}, {ret:+.1f}% blended]"}


def _path(sig, start, end, expiry):
    from traps.models import OISnapshot

    col = "call_ltp" if sig.direction == "CE" else "put_ltp"
    rows = (OISnapshot.objects.filter(index=sig.index, strike=sig.strike, expiry=expiry,
                                      timestamp__gte=start, timestamp__lte=end)
            .order_by("timestamp").values_list("timestamp", col))
    return [(t, float(p)) for t, p in rows if p]


def _infer_expiry(sig, day):
    from traps.models import OISnapshot

    exps = (OISnapshot.objects.filter(index=sig.index, strike=sig.strike, timestamp__date=day,
                                      expiry__gte=day).order_by("expiry")
            .values_list("expiry", flat=True).distinct())
    return next(iter(exps), None)


def _next_session(day):
    from marketdata.holidays import closed_day_reason

    d = day + _dt.timedelta(days=1)
    for _ in range(10):
        if not closed_day_reason(d):
            return d
        d += _dt.timedelta(days=1)
    return None


def grade_from_path(sig, now=None):
    """First-touch replay on 5-min recorded premiums. None without enough data
    or when the exit time has not passed yet."""
    now = now or _dt.datetime.now(IST)
    t0 = sig.generated_at.astimezone(IST)
    lo, hi = _f(sig.entry_lo), _f(sig.entry_hi)
    sl, t1, t2 = _f(sig.stop_loss), _f(sig.target1), _f(sig.target2)
    if not (lo and hi and sl and t1):
        return None
    entry = (lo + hi) / 2
    expiry = sig.expiry or _infer_expiry(sig, t0.date())
    if not expiry:
        return None
    if sig.strategy_source == "NIGHTPLAN":
        exit_day = _next_session(t0.date())
        if not exit_day:
            return None
        end = IST.localize(_dt.datetime.combine(exit_day, OVERNIGHT_EXIT))
    else:
        end = IST.localize(_dt.datetime.combine(t0.date(), INTRADAY_EXIT))
    if now < end:
        return None
    path = _path(sig, t0, end, expiry)
    # Need the session covered: at least 3 marks and the last within 30 min of the exit
    if len(path) < 3 or (end - path[-1][0].astimezone(IST)) > _dt.timedelta(minutes=30):
        return None
    hit_t1 = None
    for ts, p in path:
        if hit_t1 is None and p <= sl:
            return {"outcome": "LOSS", "pnl_pct": round((sl / entry - 1) * 100, 1), "exit_price": sl,
                    "note": f"{NOTE_PATH}: SL ₹{sl:g} touched {ts.astimezone(IST):%H:%M} (5-min marks)]"}
        if hit_t1 is None and p >= t1:
            hit_t1 = ts
        if hit_t1 is not None and t2 and p >= t2:
            return {"outcome": "WIN_T2", "pnl_pct": round((t2 / entry - 1) * 100, 1), "exit_price": t2,
                    "note": f"{NOTE_PATH}: T2 ₹{t2:g} touched {ts.astimezone(IST):%H:%M}]"}
    if hit_t1 is not None:
        return {"outcome": "WIN_T1", "pnl_pct": round((t1 / entry - 1) * 100, 1), "exit_price": t1,
                "note": f"{NOTE_PATH}: T1 ₹{t1:g} touched {hit_t1.astimezone(IST):%H:%M}]"}
    last = path[-1][1]
    return {"outcome": "EXPIRED", "pnl_pct": round((last / entry - 1) * 100, 1), "exit_price": last,
            "note": f"{NOTE_PATH}: neither SL nor T1 by {end:%H:%M}; marked at ₹{last:g}]"}


def best_grade(sig, now=None):
    """Trade truth first, then the recorded-price replay."""
    tr = linked_trade(sig)
    if tr is not None:
        g = grade_from_trade(sig, tr)
        if g:
            return g
    try:
        return grade_from_path(sig, now=now)
    except Exception as exc:
        logger.debug("path grade failed for signal %s: %s", sig.id, exc)
        return None


def apply_grade(sig, grade, keep_previous=True):
    """Write ``grade`` onto ``sig``; the previous outcome stays in the note.

    ``exit_price`` follows the grade when the grade carries one, so a regrade
    cannot leave e.g. EXPIRED +2.5 % next to an exit price equal to the stop
    (S418, 2026-10-13 audit H-2); the replaced exit price is kept in the note.
    """
    from django.utils import timezone

    prev = ""
    if keep_previous and sig.outcome not in ("PENDING", grade["outcome"]):
        prev = f" (was {sig.outcome} {sig.pnl_pct if sig.pnl_pct is not None else ''}".rstrip()
        if sig.exit_price is not None and grade.get("exit_price") is not None \
                and _f(sig.exit_price) != _f(grade["exit_price"]):
            prev += f" exit ₹{_f(sig.exit_price):g}"
        prev += ")"
    fields = ["outcome", "pnl_pct", "resolution_note", "resolved_at"]
    sig.outcome = grade["outcome"]
    sig.pnl_pct = grade["pnl_pct"]
    if grade.get("exit_price") is not None:
        sig.exit_price = round(float(grade["exit_price"]), 2)
        fields.append("exit_price")
    sig.resolution_note = (grade["note"] + prev)[:2000]
    if not sig.resolved_at:
        sig.resolved_at = timezone.now()
    sig.save(update_fields=fields)


def is_ungraded(sig, now=None):
    """PENDING past its exit with nothing to grade it on — show 'Not graded',
    not 'Open' (6 Oct had no recorded prices; 2 signals can never resolve)."""
    if sig.outcome != "PENDING" or not sig.generated_at:
        return False
    # Only once the resolver has tried and recorded why it could not grade —
    # a PENDING row from yesterday may simply not have been resolved yet.
    if "unresolved" not in (getattr(sig, "resolution_note", "") or "").lower():
        return False
    now = now or _dt.datetime.now(IST)
    day = sig.generated_at.astimezone(IST).date()
    if sig.strategy_source == "NIGHTPLAN":
        nxt = _next_session(day)
        return bool(nxt) and now.date() > nxt
    return now.date() > day


# ── Display: only wins and losses (2026-10-12, owner's choice) ──────────────
# A signal that hit neither stop nor target by its exit time is stored as
# EXPIRED (the engines, calibration and stages read its pnl_pct). Pages show it
# by the result it actually had at the exit: in profit = a win, else a loss.
EXIT_WIN_LABEL = "Time exit (profit)"
EXIT_LOSS_LABEL = "Time exit (loss)"
OUTCOME_LABELS = {"WIN_T2": "T2 Hit", "WIN_T1": "T1 Hit", "LOSS": "SL Hit", "PENDING": "Open"}
OUTCOME_CSS = {"WIN_T2": "win2", "WIN_T1": "win1", "LOSS": "loss", "PENDING": "active"}


def exit_is_win(pnl):
    try:
        return float(pnl) > 0
    except (TypeError, ValueError):
        return False


def is_win(outcome, pnl=None):
    """WIN_T1/WIN_T2, or EXPIRED that closed in profit."""
    return outcome in ("WIN_T1", "WIN_T2") or (outcome == "EXPIRED" and exit_is_win(pnl))


def is_loss(outcome, pnl=None):
    """LOSS, or EXPIRED that closed flat/in loss."""
    return outcome == "LOSS" or (outcome == "EXPIRED" and not exit_is_win(pnl))


def outcome_view(outcome, pnl=None):
    """(label, css) with no 'Expired': a time exit shows as profit or loss."""
    if outcome == "EXPIRED":
        return (EXIT_WIN_LABEL, "win1") if exit_is_win(pnl) else (EXIT_LOSS_LABEL, "loss")
    return OUTCOME_LABELS.get(outcome, "Open"), OUTCOME_CSS.get(outcome, "active")
