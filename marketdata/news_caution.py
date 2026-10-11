"""Option-buyer rules for the "news against this call" caution (display only).

``news_engine.news_against_call`` decides WHETHER strong news opposes a CE / PE
call. This module turns that into a short checklist an option buyer can act
on, using only levels the page already shows (pivot / CPR, entry zone, stop,
T1, per-lot risk). Nothing here changes a signal, confidence or trade level.
"""
from __future__ import annotations


def _lvl(v):
    try:
        return f"{float(v):,.0f}" if v else None
    except (TypeError, ValueError):
        return None


def _prem(v):
    try:
        return f"₹{float(v):,.1f}" if v else None
    except (TypeError, ValueError):
        return None


def _rupees(v):
    try:
        return f"₹{float(v):,.0f}" if v else None
    except (TypeError, ValueError):
        return None


def intraday_actions(side, pivot=None, trade_plan=None, lot_risk=None):
    """War Room: how to trade a CE / PE when strong news points the other way."""
    if side not in ("CE", "PE"):
        return []
    pivot, tp = pivot or {}, trade_plan or {}
    ce = side == "CE"
    # Confirmation = the CPR edge in the call's favour; skip = S1 / R1 against it
    confirm = _lvl(pivot.get("TC") if ce else pivot.get("BC"))
    skip = _lvl(pivot.get("S1") if ce else pivot.get("R1"))
    above, below = ("above", "below") if ce else ("below", "above")
    out = []
    if confirm:
        out.append(
            f"Wait for proof — don't buy at 9:15. Buy the {side} only if the index holds "
            f"{above} {confirm} (CPR {'top' if ce else 'bottom'}) after 9:30; news-driven "
            "opens often reverse in the first 15 minutes."
        )
    if skip:
        out.append(
            f"Skip the trade if the index trades {below} {skip} ({'S1' if ce else 'R1'}) — "
            f"the news is winning and the {side} premium will bleed."
        )
    out.append(
        "Use half your usual lots"
        + (f" — each lot risks {_rupees(lot_risk)} to the stop." if lot_risk else " on a news-risk day.")
    )
    hi = _prem(tp.get("entry_max"))
    if hi:
        out.append(f"Don't chase — no entry above {hi}; a news reversal hurts most when you paid up.")
    t1 = _prem(tp.get("target_1"))
    out.append(
        (f"Book half at T1 {t1}, trail the rest to cost. " if t1 else "")
        + "If the move hasn't come by 10:30, exit — on news days theta and IV crush work against buyers."
    )
    return out


def overnight_actions(side, phase, hero=None, levels=None):
    """Swing Brief: holding (or about to buy) an overnight option against the news."""
    if side not in ("CE", "PE"):
        return []
    hero, ce = hero or {}, side == "CE"
    from marketdata.overnight_monitor import INVALID_PCT

    # Exit line at the open: a gap of INVALID_PCT against the call (past calls
    # with a bigger gap were invalidated), or a nearer support / resistance.
    levels = levels or []
    spot = next((r["value"] for r in levels if r.get("kind") == "spot"), None)
    gap_level = None
    if spot:
        if ce:
            line = spot * (1 - INVALID_PCT / 100)
            near = [r["value"] for r in levels if r.get("kind") == "s" and line < r["value"] < spot]
            gap_level = max(near) if near else line
        else:
            line = spot * (1 + INVALID_PCT / 100)
            near = [r["value"] for r in levels if r.get("kind") == "r" and spot < r["value"] < line]
            gap_level = min(near) if near else line
        gap_level = _lvl(gap_level)
    sl, t1 = _prem(hero.get("sl")), _prem(hero.get("t1"))
    if phase in ("PLAN", "ENTRY"):
        out = [
            "Overnight news risk is gap risk — take half size or skip the overnight hold.",
            f"If you buy, stay inside the entry zone and set the stop{(' at ' + sl) if sl else ''} "
            "in your broker app before 3:25 PM.",
        ]
        if gap_level:
            out.append(f"Plan to exit at the open if the index opens {'below' if ce else 'above'} {gap_level}.")
        return out
    out = []
    if gap_level:
        out.append(
            f"Exit at the open (9:15–9:20) if the index opens {'below' if ce else 'above'} {gap_level} "
            "or the overnight check says EXIT AT OPEN — past calls with a gap that big against them "
            "were invalidated."
        )
    out.append(
        "If it opens in your favour, book half in the first 5 minutes"
        + (f" — don't wait for T1 {t1} on a news-risk day." if t1 else ".")
    )
    out.append(f"Never average down{(' below the ' + sl + ' stop') if sl else ''}; exit by 10:00 if nothing happens.")
    return out
