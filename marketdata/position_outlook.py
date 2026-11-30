"""News page · "My position until the open" — for an option buyer holding
overnight / over a weekend. Display only: no signal, no order.

From the contract's real last-session close (traps.OISnapshot), reprice it at
the next open under a few gap scenarios with Black-Scholes, calibrated so the
model reproduces the actual closing premium. That separates the two things a
holder worries about: the gap (direction) and the time decay already lost by
the open (with 1-2 days to expiry it can be most of the premium).

Then lists what helps / hurts the position (close→open news lean, global and
India cues since the close, the implied gap) and an open plan at concrete
levels (classic pivots from the last session's high / low / close).
"""
from __future__ import annotations

import datetime as _dt
import logging
import math

from django.core.cache import cache

from marketdata.overnight_monitor import IST, INVALID_PCT, last_india_close

logger = logging.getLogger(__name__)

EXPIRY_TIME = _dt.time(15, 30)
GAPS = (-1.0, -0.5, 0.0, 0.5, 1.0)       # % open vs last close, plus the implied gap
CACHE_TTL = 120


SESSION = (_dt.time(9, 15), _dt.time(15, 30))
OFF_HOURS_WEIGHT = 0.15      # a night / weekend day counts this much of a session


def _session_days(a, b):
    """Option time between ``a`` and ``b`` in trading sessions. Premiums decay
    mainly while the market trades — in calendar time a flat Monday open showed
    −58 % on a Friday-held weekly put, far more than markets price. Off-hours
    count OFF_HOURS_WEIGHT of a session per calendar day."""
    from marketdata.holidays import closed_day_reason

    if b <= a:
        return 1 / 375
    total, cur = 0.0, a
    while cur < b:
        day_end = IST.localize(_dt.datetime.combine(cur.date() + _dt.timedelta(days=1), _dt.time(0, 0)))
        seg_end = min(b, day_end)
        s0 = IST.localize(_dt.datetime.combine(cur.date(), SESSION[0]))
        s1 = IST.localize(_dt.datetime.combine(cur.date(), SESSION[1]))
        open_min = 0.0
        if not closed_day_reason(cur.date()):
            lo, hi = max(cur, s0), min(seg_end, s1)
            open_min = max(0.0, (hi - lo).total_seconds() / 60)
        off_min = (seg_end - cur).total_seconds() / 60 - open_min
        total += open_min / 375 + OFF_HOURS_WEIGHT * off_min / 1440
        cur = seg_end
    return max(total, 1 / 375)


def _years(a, b):
    return _session_days(a, b) / 252


def _price(side, spot, strike, t, sigma):
    from optionchain.services import _bs_price

    ce, pe, _ = _bs_price(spot, strike, t, 0.065, sigma)
    return ce if side == "CE" else pe


def _implied_vol(side, premium, spot, strike, t):
    """Volatility (in session time) that reproduces ``premium``; None if out of range."""
    lo, hi = 0.01, 3.0
    if not (_price(side, spot, strike, t, lo) <= premium <= _price(side, spot, strike, t, hi)):
        return None
    for _ in range(60):
        mid = (lo + hi) / 2
        if _price(side, spot, strike, t, mid) < premium:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def last_close_quote(index, strike, side, close_ts):
    """Contract at the last session's close: nearest expiry on/after that day,
    the last 5-min snapshot by 16:00 IST. None when nothing was recorded."""
    from traps.models import OISnapshot

    day = close_ts.date()
    end = IST.localize(_dt.datetime.combine(day, _dt.time(16, 0)))
    qs = OISnapshot.objects.filter(index=index, strike=strike, timestamp__date=day,
                                   timestamp__lte=end, expiry__gte=day)
    expiry = qs.order_by("expiry").values_list("expiry", flat=True).first()
    if not expiry:
        return None
    row = (qs.filter(expiry=expiry).order_by("-timestamp")
           .values("timestamp", "spot", "call_ltp", "put_ltp", "call_iv", "put_iv").first())
    prem = row and (row["call_ltp"] if side == "CE" else row["put_ltp"])
    if not row or not prem or not row["spot"]:
        return None
    iv = row["call_iv"] if side == "CE" else row["put_iv"]
    return {"expiry": expiry, "premium": float(prem), "spot": float(row["spot"]),
            "iv": float(iv) if iv else None, "at": row["timestamp"].astimezone(IST)}


def pivots(index):
    """Classic floor pivots from the last session (optionchain day cache)."""
    try:
        from optionchain.data_cache import get as dc_get

        d = dc_get(index) or {}
        h, l, c = float(d["day_high"]), float(d["day_low"]), float(d["spot"])
    except Exception:
        return None
    pp = (h + l + c) / 3
    return {"PP": round(pp), "R1": round(2 * pp - l), "S1": round(2 * pp - h),
            "R2": round(pp + (h - l)), "S2": round(pp - (h - l)), "H": round(h), "L": round(l), "C": round(c)}


def _lot_size(index):
    try:
        from marketdata.models import get_index_config

        return int(get_index_config(index).get("lot_size") or 0) or None
    except Exception:
        return None


def _cues(index):
    """(implied gap %, since-close quotes with CE/PE favours, since label)."""
    try:
        from marketdata.news_predict_engine import _since_close_futures, favours

        sc = _since_close_futures(index) or {}
        quotes = []
        for q in sc.get("quotes") or []:
            quotes.append({"name": q["name"], "pct": q["pct"], "favours": q.get("favours")})
        try:
            from marketdata.mcx_quotes import crude_quote

            m = crude_quote()
            if m:
                quotes.append({"name": "MCX crude", "pct": m["pct"], "favours": favours("oil", m["pct"])})
        except Exception:
            pass
        return sc.get("implied"), quotes, sc.get("since", "")
    except Exception:
        return None, [], ""


def build(index="NIFTY", side="PE", strike=None, entry=None, lots=None, now=None):
    side = (side or "").upper()
    index = (index or "NIFTY").upper()
    if side not in ("CE", "PE") or not strike:
        return {"ok": False, "reason": "Pick CE or PE and a strike."}
    strike = int(strike)
    now = now or _dt.datetime.now(IST)
    key = f"pos_outlook:v1:{index}:{side}:{strike}:{entry}:{lots}:{now:%Y%m%d%H%M}"[:-1]   # 10-min bucket
    hit = cache.get(key)
    if hit:
        return hit

    from marketdata.news_since_close import next_open

    close_ts = last_india_close(now)
    q = last_close_quote(index, strike, side, close_ts)
    if not q:
        return {"ok": False, "reason": f"No recorded {index} {strike} {side} price at the {close_ts:%d %b} close."}
    open_ts = next_open(now)
    exp_ts = IST.localize(_dt.datetime.combine(q["expiry"], EXPIRY_TIME))
    if open_ts >= exp_ts:
        return {"ok": False, "reason": f"This contract expired {q['expiry']:%d %b}."}
    t_close, t_open = _years(close_ts, exp_ts), _years(open_ts, exp_ts)
    # Calibrate: solve the volatility that reproduces the real closing premium
    sigma = _implied_vol(side, q["premium"], q["spot"], strike, t_close) or (q["iv"] or 14.0) / 100
    k = 1.0

    basis = float(entry) if entry else q["premium"]
    lot = _lot_size(index)
    n_lots = int(lots) if lots else None
    implied, quotes, since = _cues(index)

    def prem_at(gap):
        return round(k * _price(side, q["spot"] * (1 + gap / 100), strike, t_open, sigma), 1)

    gaps = sorted(set(GAPS) | ({round(implied, 2)} if implied is not None else set()))
    scen = []
    for g in gaps:
        p = prem_at(g)
        scen.append({"gap": g, "spot": round(q["spot"] * (1 + g / 100)), "premium": p,
                     "pct": round((p / basis - 1) * 100, 1),
                     "rupees": round((p - basis) * lot * n_lots) if lot and n_lots else None,
                     "implied": implied is not None and g == round(implied, 2),
                     "flat": g == 0.0})
    flat = prem_at(0.0)
    decay_pct = round((flat / q["premium"] - 1) * 100, 1)

    # NIFTY level at the open where the position is back to its cost (bisection on the gap)
    be = None
    lo_g, hi_g = (-4.0, 4.0)
    f = (lambda g: prem_at(g) - basis)
    if f(lo_g) * f(hi_g) < 0:
        for _ in range(40):
            mid = (lo_g + hi_g) / 2
            if f(lo_g) * f(mid) <= 0:
                hi_g = mid
            else:
                lo_g = mid
        be = round(q["spot"] * (1 + (lo_g + hi_g) / 200))

    # What helps / hurts this side
    helps, hurts = [], []
    try:
        from marketdata.news_since_close import build as sc_build

        lean = ((sc_build(index=index) or {}).get("read") or {})
        sc_counts = (sc_build(index=index) or {}).get("counts") or {}
    except Exception:
        lean, sc_counts = {}, {}
    want = "BEARISH" if side == "PE" else "BULLISH"
    if lean.get("direction") in ("BULLISH", "BEARISH"):
        line = (f"News since the close leans {lean['direction'].lower()} "
                f"({sc_counts.get('bear', 0)} bearish vs {sc_counts.get('bull', 0)} bullish major stories)")
        (helps if lean["direction"] == want else hurts).append(line)
    for c in quotes:
        if not c.get("favours"):
            continue
        line = f"{c['name']} {c['pct']:+.2f}% since the close"
        (helps if c["favours"] == side else hurts).append(line)
    if implied is not None:
        if abs(implied) < 0.1:
            hurts.append(f"Implied open is flat ({implied:+.2f}%) — a flat open leaves only time decay")
        elif (implied < 0) == (side == "PE"):
            helps.append(f"Implied open {implied:+.2f}% is in your favour")
        else:
            hurts.append(f"Implied open {implied:+.2f}% is against you")
    dte_open = round((exp_ts - open_ts).total_seconds() / 86400, 2)
    if dte_open <= 2:
        hurts.append(f"Only {dte_open:g} days to expiry at the open — premium decays fast every hour")

    # Open plan at concrete levels
    pv = pivots(index) or {}
    ce = side == "CE"
    spot = q["spot"]
    gap_line = round(spot * (1 + INVALID_PCT / 100)) if not ce else round(spot * (1 - INVALID_PCT / 100))
    favour_lvl = pv.get("S1") if not ce else pv.get("R1")
    against_lvl = pv.get("R1") if not ce else pv.get("S1")
    plan = []
    plan.append(f"Exit in the first 5 minutes (9:15–9:20) if {index} opens {'above' if not ce else 'below'} "
                f"{gap_line:,} — past overnight calls with a {INVALID_PCT}% gap against them were "
                "invalidated.")
    if be:
        plan.append(f"Your cost needs {index} to open {'below' if not ce else 'above'} ≈{be:,} "
                    f"(cost ₹{basis:g}). Opening between {spot:,.0f} and {be:,} still loses to time decay.")
    if favour_lvl:
        plan.append(f"If it opens in your favour, book at least half in the first 5–15 minutes; hold the rest "
                    f"only while {index} stays {'below' if not ce else 'above'} {favour_lvl:,} "
                    f"({'S1' if not ce else 'R1'}).")
    if against_lvl:
        plan.append(f"A move {'above' if not ce else 'below'} {against_lvl:,} ({'R1' if not ce else 'S1'}) "
                    f"after the open means the trade has failed — exit, don't average down.")
    plan.append(f"With {dte_open:g} days left, exit by 10:30 if nothing has happened — "
                + ("never carry it into expiry day." if dte_open > 1 else "it expires the next day."))

    out = {
        "ok": True, "index": index, "side": side, "strike": strike, "expiry": q["expiry"].strftime("%d %b"),
        "close": {"premium": q["premium"], "spot": round(spot), "iv": q["iv"], "at": q["at"].strftime("%a %d %b %H:%M")},
        "basis": basis, "basis_label": "your entry" if entry else "the close", "lot": lot, "lots": n_lots,
        "moneyness": ("ITM" if (strike > spot if not ce else strike < spot) else "OTM"),
        "distance": round(abs(spot - strike)),
        "open_at": open_ts.strftime("%a %d %b %H:%M"), "dte_open": dte_open,
        "flat_premium": flat, "decay_pct": decay_pct,
        "scenarios": scen, "breakeven_open": be, "implied": implied, "since": since,
        "helps": helps, "hurts": hurts, "plan": plan, "pivots": pv,
        "verdict": _verdict(helps, hurts, decay_pct, implied, side),
        "model_note": (f"Black-Scholes repriced from the real ₹{q['premium']:g} close (volatility solved to match it). "
                       f"Time counts in trading sessions — nights and weekends ≈{OFF_HOURS_WEIGHT:.0%} of a session. "
                       "An estimate: the real open can differ, especially on a gap or an IV jump."),
    }
    cache.set(key, out, CACHE_TTL)
    return out


def _verdict(helps, hurts, decay_pct, implied, side):
    score = len(helps) - len(hurts)
    if implied is not None and abs(implied) >= INVALID_PCT and (implied > 0) == (side == "PE"):
        return {"tone": "bad", "label": "Gap risk against you",
                "text": "Global moves imply a gap against this position — plan to exit at the open."}
    if score >= 2:
        return {"tone": "good", "label": "Cues favour your side",
                "text": "Most cues since the close point your way — the open decides; book into strength."}
    if score <= -2:
        return {"tone": "bad", "label": "Cues against your side",
                "text": "Most cues since the close point the other way — have the exit ready at 9:15."}
    return {"tone": "warn", "label": "Mixed — time decay is the main risk",
            "text": f"No clear edge either way; a flat open already costs ≈{abs(decay_pct):.0f}% to time decay."}
