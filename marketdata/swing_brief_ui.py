"""
View-model for the Swing Brief page (marketdata/templates/marketdata/night_plan.html).

Turns compute_night_plan() output + the logged 3 PM NightPlanLog row into the
few things an overnight option buyer needs: what phase we are in, which
position is "the" position, its levels in rupees and %, and whether the
evidence agrees with the call. No trade levels are calculated here — they are
only reformatted from the plan / log.
"""
from __future__ import annotations

import datetime as _dt

from marketdata.overnight_monitor import IST, last_india_close, open_position


def phase_for(now):
    """(code, label, hint) for the overnight workflow at ``now`` (IST)."""
    from marketdata.holidays import closed_day_reason

    mins = now.hour * 60 + now.minute
    trading = not closed_day_reason(now.date())
    if trading and 900 <= mins < 925:
        return ("ENTRY", "Entry window open", "Buy inside the entry zone before 3:25 PM.")
    if trading and 555 <= mins < 600:
        return ("EXIT", "Market open — manage the overnight position",
                "Book into the opening move or exit; don't hold a losing overnight option past 10:00.")
    if trading and 600 <= mins < 900:
        return ("PLAN", "Plan forms at 3:00 PM",
                "Below is a live preview — the official plan is logged at 3:00 PM.")
    if trading and mins < 555:
        return ("HOLD", "Holding overnight", "Watch the live global check; act at today's 9:15 open.")
    return ("HOLD", "Holding overnight", "Watch the live global check; act at the next open.")


def _pct(v, ref):
    try:
        return round((float(v) / float(ref) - 1) * 100) if v and ref else None
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def _lot_size(index, trade):
    if trade.get("lot"):
        return int(trade["lot"])
    try:
        from marketdata.models import get_index_config

        return int(get_index_config(index).get("lot_size") or 0) or None
    except Exception:
        return None


def build_hero(plan, index, phase, logged):
    """The one position the page is about.

    While holding / at the open, that is the row logged at 3 PM — the plan is
    recomputed every 15 min after the close and can drift from what was traded.
    Otherwise it is the live plan's trade. None when there is nothing to show.
    """
    trade = dict((plan or {}).get("trade") or {})
    use_logged = logged is not None and phase in ("HOLD", "EXIT")
    if use_logged:
        same = trade.get("side") == logged.side and trade.get("strike") == logged.strike
        src = {
            "side": logged.side, "strike": logged.strike,
            "entry_lo": logged.entry_lo, "entry_hi": logged.entry_hi,
            "sl": logged.stop_loss, "t1": logged.target1,
            "t2": trade.get("t2") if same else None,
            "prem": trade.get("prem") if same else None,
            "breakeven": trade.get("breakeven") if same else None,
            "lot": trade.get("lot") if same else None,
            "logged_on": logged.date,
        }
    elif trade.get("side") in ("CE", "PE") and plan.get("trade_permission") != "WAIT":
        src = dict(trade, logged_on=None)
    else:
        return None

    lot = _lot_size(index, src)
    lo, hi = src.get("entry_lo"), src.get("entry_hi")
    mid = (float(lo) + float(hi)) / 2 if lo and hi else None

    def per_lot(level, base):
        try:
            return round((float(level) - float(base)) * lot) if level and base and lot else None
        except (TypeError, ValueError):
            return None

    hero = {
        "source": "logged" if use_logged else "live",
        "logged_on": src.get("logged_on"),
        "side": src["side"],
        "strike": src["strike"],
        "prem": src.get("prem"),
        "entry_lo": lo, "entry_hi": hi,
        "sl": src.get("sl"), "t1": src.get("t1"), "t2": src.get("t2"),
        "sl_pct": _pct(src.get("sl"), mid),
        "t1_pct": _pct(src.get("t1"), mid),
        "t2_pct": _pct(src.get("t2"), mid),
        "lot": lot,
        "risk_lot": abs(per_lot(src.get("sl"), lo) or 0) or None,   # shown as −₹
        "t1_lot": per_lot(src.get("t1"), hi),
        "t2_lot": per_lot(src.get("t2"), hi),
        "capital": round(float(hi) * lot) if hi and lot else None,
        "breakeven": src.get("breakeven"),
        "rr": trade.get("rr") if not use_logged or src.get("t2") else None,
        # The logged call's own confidence — the recomputed plan's number
        # belongs to a different call once it has drifted (75% vs 50%, 2026-10-11).
        "confidence": logged.confidence if use_logged else plan.get("confidence"),
        "confidence_label": None if use_logged else plan.get("confidence_label"),
    }
    # Live plan now disagrees with the logged position (recomputed after the close)
    if use_logged:
        live_side = trade.get("side") if plan.get("trade_permission") != "WAIT" else None
        if live_side != logged.side or (live_side and trade.get("strike") != logged.strike):
            hero["drift"] = (
                f"The plan recomputed since the close now reads "
                f"{(str(live_side) + ' ' + str(trade.get('strike'))) if live_side else 'WAIT'}. "
                "The 3 PM position above is the one tracked and graded."
            )
    return hero


def evidence_for(plan, side):
    """Checklist of the plan's own inputs, marked for / against ``side``."""
    if side not in ("CE", "PE"):
        return []
    bull = side == "CE"
    eod = plan.get("eod") or {}
    rows = []

    def add(label, value, ok, text):
        rows.append({"label": label, "value": value or "—",
                     "state": "na" if ok is None else ("for" if ok else "against"), "text": text})

    bias = str(plan.get("direction_bias") or "")
    if str(plan.get("wait_reason") or "").startswith("Close-dir rule"):
        # The close-direction rule sets the bias itself — counting it again
        # would score the deciding rule as independent support.
        add("Day trend", bias.replace("_", " ").title(), None,
            "Set by the close-direction rule above — same fact, not counted twice.")
    else:
        add("Day trend", bias.replace("_", " ").title(),
            None if not bias or bias == "NEUTRAL" else ("BULL" in bias) == bull,
            "Direction of today's session.")
    mom = str(eod.get("last_60m_momentum") or "")
    add("Last hour", mom.replace("_", " ").title(),
        None if not mom or "NEUTRAL" in mom or "FLAT" in mom else ("BUY" in mom) == bull,
        "Closing momentum carries into the next open more often than the day's trend.")
    flow = str(eod.get("smart_money_direction") or "")
    add("Smart money", flow.title(),
        None if not flow or flow == "NEUTRAL" else ("BULL" in flow) == bull,
        "Option-flow positioning into the close.")
    regime = str(plan.get("market_regime") or "")
    add("Structure", regime.replace("_", " ").title(),
        None if not regime or regime == "SIDEWAYS" else ("BULL" in regime) == bull,
        "Sideways structure means a weak follow-through overnight.")
    pcr = plan.get("pcr")
    if pcr:
        # Same reading as the War Room (views._pcr_interpretation): PCR >= 1.0
        # is put writing = support under the market; < 0.8 is call writing.
        lean = "BULL" if pcr >= 1.0 else ("BEAR" if pcr < 0.8 else None)
        add("PCR", f"{pcr:.2f}", None if lean is None else (lean == "BULL") == bull,
            "Put-call ratio at the close — above 1.0 put writers defend support, below 0.8 call writers cap the rise.")
    vix = plan.get("vix")
    if vix:
        # Volatility isn't directional — it prices the option, not the call.
        add("VIX", f"{vix:.1f}", None,
            "Not directional, not counted. " + ("Below 18 — overnight premiums are affordable."
                                                if vix < 18 else "18+ — premiums are expensive; size down."))
    return rows


def scenario_for(plan, side):
    sc = plan.get("scenario") or {}
    try:
        bull, bear, flat = (float(sc.get(k) or 0) for k in ("bullish_prob", "bearish_prob", "sideways_prob"))
    except (TypeError, ValueError):
        return None
    if not (bull or bear or flat):
        return None
    mixed = side in ("CE", "PE") and ((bear > bull) if side == "CE" else (bull > bear))
    return {"bull": round(bull), "bear": round(bear), "flat": round(flat), "mixed": mixed}


def odds_for(scenario, side):
    """Overnight odds for the call from the plan's own scenario.

    The engine confidence (e.g. 75% on 09 Oct) scores the day's trend, not the
    overnight move — its scenario for the same plan gave only 34% up. For an
    option buyer a sideways open loses too (theta), so only the move in the
    call's favour counts as a win.
    """
    if not scenario or side not in ("CE", "PE"):
        return None
    win = scenario["bull"] if side == "CE" else scenario["bear"]
    against = scenario["bear"] if side == "CE" else scenario["bull"]
    return {"win": win, "flat": scenario["flat"], "against": against,
            "move": "up" if side == "CE" else "down", "other": "down" if side == "CE" else "up"}


def key_levels(plan):
    kl = plan.get("key_levels") or {}
    rows = [
        ("Resistance 2", kl.get("resistance_strong"), "r"), ("Resistance 1", kl.get("resistance"), "r"),
        ("CE OI wall", kl.get("ce_wall"), "r"), ("Pivot", kl.get("pivot"), "p"),
        ("Max pain", kl.get("max_pain"), "p"), ("Support 1", kl.get("support"), "s"),
        ("PE OI wall", kl.get("pe_wall"), "s"), ("Support 2", kl.get("support_strong"), "s"),
    ]
    out = [{"label": l, "value": round(float(v)), "kind": k} for l, v, k in rows if v]
    # Spot in price order, so "closed above R1" reads at a glance
    if out and plan.get("spot"):
        out.append({"label": "Spot at plan", "value": round(float(plan["spot"])), "kind": "spot"})
    out.sort(key=lambda r: -r["value"])
    return out


def _expiry_info(plan, now):
    """Expiry relative to NOW, not to when the plan was computed.

    plan["dte"] is calendar days at 3 PM: a Friday plan for a Monday expiry
    says 3 — and on Monday the chip still read "3d" and the rule "Expiry in 3
    days" (19 Oct 2026) while the option expired that day.
    """
    try:
        exp = _dt.datetime.strptime(str(plan.get("expiry") or ""), "%d-%b-%Y").date()
    except ValueError:
        return None
    from marketdata.engine_bias_context import next_open

    today = now.date()
    nxt = next_open(now)
    return {
        "date": exp,
        "days": (exp - today).days,
        "today": exp == today,
        "next_session": exp == nxt and exp != today,
    }


def _expiry_rule(info):
    if info["today"]:
        return "Expires today — time decay is fastest now. Exit by 10:30 AM if T1 is not hit; don't carry it into the afternoon."
    if info["next_session"]:
        return (f"Expires at the next session ({info['date']:%a %d %b}) — the overnight hold has no time to recover. "
                "Exit by 10:30 AM if T1 is not hit.")
    return None


def _open_label(code, now):
    """'Today's open' before 9:15 / during the opening window, else the next
    session's day ("Tomorrow's" or "Monday's" over a weekend)."""
    from marketdata.engine_bias_context import next_open

    nxt = next_open(now)
    if code == "EXIT" or nxt == now.date():
        return "Today's open"
    if nxt == now.date() + _dt.timedelta(days=1):
        return "Tomorrow's open"
    return f"{nxt:%A}'s open"


def session_pivots(index, session_date):
    """Classic floor pivots from a completed session's daily OHLC, or None."""
    from marketdata.models import MarketRecord

    r = (MarketRecord.objects.filter(index=index, interval="1d", date=session_date)
         .values("high", "low", "close").first())
    if not r or not (r["high"] and r["low"] and r["close"]):
        return None
    h, lo, c = float(r["high"]), float(r["low"]), float(r["close"])
    pp = (h + lo + c) / 3
    return {"pivot": pp, "resistance": 2 * pp - lo, "support": 2 * pp - h,
            "resistance_strong": pp + (h - lo), "support_strong": pp - (h - lo)}


def _news_caution(side, phase=None, hero=None, levels=None):
    """Display-only: strong news against the overnight call (never changes it),
    with what an option buyer should do about it."""
    try:
        from marketdata.news_caution import overnight_actions
        from marketdata.news_engine import news_against_call

        caution = news_against_call(side or "")
        if caution:
            caution["actions"] = overnight_actions(side, phase, hero, levels)
        return caution
    except Exception:
        return None


def build_view_model(plan, index, now=None):
    now = now or _dt.datetime.now(IST)
    plan = plan or {}
    code, label, hint = phase_for(now)
    logged = open_position(index)
    if logged is not None and logged.date != last_india_close(now).date():
        logged = None
    hero = build_hero(plan, index, code, logged)
    side = hero["side"] if hero else None
    dte = plan.get("dte")
    exp = _expiry_info(plan, now)
    evidence = evidence_for(plan, side)
    # Holding / at the open: the next open's pivots come from the session that
    # just closed. The engine's are from the session BEFORE it (built at 3 PM,
    # before that day closed) — 19 Oct 2026 the brief showed Thursday's pivot
    # 22,897 for Monday instead of Friday's 23,061.
    levels_from = None
    lv_plan = plan
    if code in ("HOLD", "EXIT"):
        try:
            _sess = last_india_close(now).date()
            _pv = session_pivots(index, _sess)
        except Exception:
            _pv = None
        if _pv:
            lv_plan = dict(plan, key_levels=dict(plan.get("key_levels") or {}, **_pv))
            levels_from = f"Pivots from the {_sess:%a %d %b} close"
    levels = key_levels(lv_plan)
    _exp_rule = _expiry_rule(exp) if exp else None
    scenario = scenario_for(plan, side)
    return {
        "phase": {"code": code, "label": label, "hint": hint},
        "hero": hero,
        "evidence": evidence,
        "scenario": scenario,
        "odds": odds_for(scenario, side),
        "levels": levels,
        "expiry_tomorrow": bool(hero) and (
            (exp["today"] or exp["next_session"]) if exp
            else dte is not None and dte <= 1 and not plan.get("is_expiry_day")
        ),
        "expiry": exp,
        "levels_from": levels_from,
        "open_label": _open_label(code, now),
        # The macro note is already the top alert; don't repeat it in the playbook.
        "rules": [(_exp_rule if _exp_rule and (r.startswith("Expiry in ") or r.startswith("EXPIRY tomorrow")) else r)
                  for r in (plan.get("risk_rules") or [])
                  if r and r != ((plan.get("macro_event") or {}).get("note"))
                  # Already holding: "buy only within the entry zone" no longer applies
                  and not (code in ("HOLD", "EXIT") and r.startswith("Buy "))][:6],
        "news_caution": _news_caution(side, code, hero, levels),
        "evidence_counted": sum(1 for e in evidence if e["state"] != "na"),
        "evidence_for": sum(1 for e in evidence if e["state"] == "for"),
        "evidence_against": sum(1 for e in evidence if e["state"] == "against"),
    }
