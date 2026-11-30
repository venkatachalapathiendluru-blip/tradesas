"""CE–PE Meeting Point page + JSON (display only — see marketdata/meet_point.py).

Before 09:15 / on holidays the page replays the last completed session.
Option candles come from Upstox; when Upstox has none (previous-session
minutes publish late; expired contracts need the Plus plan) the page falls
back to our own captured 1-minute snapshots and says so.

``?strike=23200&side=CE`` ("watch my contract") maps the ATM trigger onto
that contract — see ``meet_point.follow``.
"""

from __future__ import annotations

import datetime as dt
from urllib.parse import quote

from django.contrib.auth.decorators import login_required
from django.core.cache import cache
from django.http import JsonResponse
from django.shortcuts import render

from marketdata import meet_point as mp
from marketdata.opening_candles import IST, SESSION_OPEN, bars_by_session

INDICES = ("NIFTY", "SENSEX", "BANKNIFTY")
_IST_OFFSET = 19800  # lightweight-charts draws UTC; shift so the axis reads IST
CAPTURED = "captured 1-min snapshots (wicks between snapshots not seen)"


def _session_day(now: dt.datetime) -> tuple:
    from marketdata.expiry_calendar import is_trading_day, prev_trading_day

    today = now.date()
    if is_trading_day(today) and now.time() >= SESSION_OPEN:
        return today, True
    return prev_trading_day(today), False


def _option_rows(ikey: str, day: dt.date, live: bool):
    from marketdata.price_action_backtest import _upstox_get

    k = quote(ikey, safe="")
    return _upstox_get(f"intraday/{k}/1minute" if live else f"{k}/1minute/{day}/{day}")


def _leg(index: str, strike: int, side: str, expiry: dt.date, day: dt.date, live: bool) -> tuple:
    """(bars, source, error) for one contract's session."""
    from autotrade.services.instrument_lookup import resolve_contract_identity
    from marketdata.meet_point_backtest import captured_leg

    _e, ikey, _seg, _lot = resolve_contract_identity(index, strike, side, expiry=expiry)
    if ikey:
        bars = bars_by_session(_option_rows(ikey, day, live)).get(day) or []
        if bars:
            return bars, "Upstox 1-min OHLC", ""
        err = f"Upstox has no 1-minute candles yet for {strike} {side}"
    else:
        err = f"{strike} {side} ({expiry:%d %b}) is not in the instrument list"
    if not live:
        bars = captured_leg(index, day, strike, side, expiry)
        if bars:
            return bars, CAPTURED, ""
    return [], "", err


def _official(index: str, day: dt.date, side: str | None) -> dict:
    """Today's official calls on this index and whether they agree with the
    meeting point's side. Display only — neither feeds the other."""
    try:
        from accounts.models import TradeSignal
        from accounts.official_call import official_ids

        start = IST.localize(dt.datetime.combine(day, dt.time(0, 0)))
        sigs = list(TradeSignal.objects.filter(index=index, direction__in=["CE", "PE"], generated_at__gte=start,
                                               generated_at__lt=start + dt.timedelta(days=1))
                    .order_by("generated_at"))
        ids = official_ids(sigs)
    except Exception as exc:
        return {"calls": [], "verdict": "", "error": str(exc)}
    calls = [{"t": s.generated_at.astimezone(IST).strftime("%H:%M"), "side": s.direction, "strike": s.strike,
              "engine": s.strategy_source or "TREND", "outcome": s.outcome or "PENDING"}
             for s in sigs if s.id in ids]
    verdict = ""
    if calls and side:
        sides = {c["side"] for c in calls}
        verdict = "AGREE" if sides == {side} else ("CONFLICT" if side not in sides else "MIXED")
    return {"calls": calls, "verdict": verdict, "error": ""}


def _series(bars, now):
    return [{"time": int(c.t.timestamp()) + _IST_OFFSET, "open": c.o, "high": c.h, "low": c.l, "close": c.c}
            for c in mp.candles(bars, now=now)]


def _ts(day: dt.date, hhmm: str | None) -> int | None:
    if not hhmm:
        return None
    t = IST.localize(dt.datetime.combine(day, dt.datetime.strptime(hhmm, "%H:%M").time()))
    # Snap to the 3-minute candle that holds this minute (markers sit on candles).
    k = int((t - IST.localize(dt.datetime.combine(day, SESSION_OPEN))).total_seconds() // 60) // mp.TF_MIN
    return int((IST.localize(dt.datetime.combine(day, SESSION_OPEN))
                + dt.timedelta(minutes=k * mp.TF_MIN)).timestamp()) + _IST_OFFSET


def build(index: str, now: dt.datetime | None = None, watch: dict | None = None) -> dict:
    out = _build(index, now=now, watch=watch)
    if index not in mp.LIVE_INDICES:
        # Research only on every path (incl. no data yet): same rules shown, but
        # not a setup we trade — BANKNIFTY won 1 of 4 in the backtest.
        out["research_only"] = True
        title = (out.get("advice") or {}).get("title", "")
        out["advice"] = {"tone": "skip", "title": f"{index}: research only — not traded",
                         "detail": "This setup is traded on NIFTY and SENSEX only." + (f" {title}." if title else "")}
    return out


def _build(index: str, now: dt.datetime | None = None, watch: dict | None = None) -> dict:
    from marketdata.expiry_calendar import next_expiry
    from marketdata.meet_point_backtest import _index_open, load_day
    from marketdata.models import get_index_config
    from marketdata.opening_candles import load_today_bars

    now = (now or dt.datetime.now(IST)).astimezone(IST)
    day, live = _session_day(now)
    cfg = get_index_config(index)
    step = int(cfg.get("strike_step") or 50)
    out = {"index": index, "session": day.isoformat(), "live": live, "lot": int(cfg.get("lot_size") or 1),
           "step": step, "generated_at": now.strftime("%H:%M:%S"), "config": mp.config(index), "error": ""}
    if live:
        ib = load_today_bars(index)
        bars, err = ib["bars"].get(day) or [], ib.get("error", "")
        spot = bars[0].o if bars and bars[0].t.time() == SESSION_OPEN else None
    else:
        spot, err = _index_open(index, day), ""
    if not spot:
        out.update(status="NO_DATA", error=err or "No 09:15 index candle yet",
                   advice=mp.advice(index, {"status": "NO_DATA"}), steps=mp.steps({"status": "NO_DATA"}))
        return out
    strike = mp.atm_strike(spot, step)
    expiry = next_expiry(index, today=day)
    legs, srcs, missing = {}, set(), ""
    for side in ("CE", "PE"):
        legs[side], src, missing = _leg(index, strike, side, expiry, day, live)
        srcs.add(src)
        if missing:
            break
    # Both legs must come from the same source — OHLC vs snapshots would
    # make the "meet" comparison unfair.
    if missing or len(srcs) > 1:
        cap = load_day(index, day) if not live else {"skip": missing}
        if "skip" in cap:
            out.update(status="NO_DATA", error=f"{missing}; captured quotes: {cap['skip']}" if not live else missing,
                       advice=mp.advice(index, {"status": "NO_DATA"}), steps=mp.steps({"status": "NO_DATA"}))
            return out
        legs, src, strike, expiry = {"CE": cap["CE"], "PE": cap["PE"]}, CAPTURED, cap["strike"], cap["expiry"]
    clip = now if live else None
    res = mp.run(index, legs["CE"], legs["PE"], now=clip, **mp.LIVE_RULES)
    t = res["trade"]
    ltp = {s: round(legs[s][-1].c, 2) for s in legs if legs[s]}
    expiry_day = expiry == day
    out.update(spot_open=spot, strike=strike, expiry=expiry.isoformat(), expiry_day=expiry_day,
               dte=(expiry - day).days, source=src, status=res["status"], meet=res["meet"], trade=t,
               events=res["events"], ltp=ltp, plans=mp.plans(index, res["meet"]), steps=mp.steps(res),
               advice=mp.advice(index, res, ltp.get(t["side"]) if t else None, expiry_day, live, rules=mp.LIVE_RULES),
               official=_official(index, day, t["side"] if t else None))
    if t:
        px = t["exit"] if t["exit"] is not None else ltp.get(t["side"], t["entry"])
        out["pnl_rs"] = round((px - t["entry"]) * out["lot"], 2)
    out["candles"] = {s: _series(legs[s], clip) for s in legs}
    marks = []
    if res["meet"]:
        marks.append({"time": _ts(day, res["meet"]["t"]), "kind": "MEET", "side": ""})
    for e in res["events"]:
        if e["kind"] in ("ENTRY", "TRAIL", "EXIT"):
            marks.append({"time": _ts(day, e["t"]), "kind": e["kind"], "side": e["side"]})
    out["markers"] = marks

    if watch:
        w_side, w_strike = watch["side"], watch["strike"]
        w_exp = expiry
        if w_strike == strike and w_side in legs:
            w_bars, w_src, w_err = legs[w_side], src, ""
        else:
            w_bars, w_src, w_err = _leg(index, w_strike, w_side, w_exp, day, live)
        f = mp.follow(index, res, w_side, w_bars, now=clip, atm=strike, strike=w_strike, step=step,
                      trail=mp.LIVE_RULES["trail"])
        if w_err and not w_bars:
            f["notes"].insert(0, w_err)
        ft = f["trade"]
        if ft:
            px = ft["exit"] if ft["exit"] is not None else f["ltp"]
            f["pnl_rs"] = round((px - ft["entry"]) * out["lot"], 2)
        f.update(source=w_src, candles=_series(w_bars, clip), expiry=w_exp.isoformat())
        out["watch"] = f
    return out


def _cached(index: str, watch: dict | None = None) -> dict:
    key = f"meet_point:live:v4:{index}" + (f":{watch['strike']}{watch['side']}" if watch else "")
    hit = cache.get(key)
    if hit is not None:
        return hit
    try:
        data = build(index, watch=watch)
    except Exception as exc:  # provider down / no token — visible, never fabricated
        data = {"index": index, "status": "NO_DATA", "error": f"Data provider unavailable: {exc}",
                "advice": mp.advice(index, {"status": "NO_DATA"}), "steps": mp.steps({"status": "NO_DATA"})}
    cache.set(key, data, 20 if data.get("live") else 600)
    return data


def _watch_param(request, index: str):
    """Validated ``strike``/``side`` → ({strike, side} | None, error)."""
    from marketdata.models import get_index_config

    raw, side = request.GET.get("strike", "").strip(), request.GET.get("side", "").upper()
    if not raw:
        return None, ""
    if side not in ("CE", "PE"):
        return None, "side must be CE or PE"
    try:
        strike = int(float(raw))
    except ValueError:
        return None, "strike must be a number"
    step = int(get_index_config(index).get("strike_step") or 50)
    if strike <= 0 or strike % step:
        return None, f"{index} strikes move in steps of {step}"
    return {"strike": strike, "side": side}, ""


@login_required
def meet_point_api(request):
    idx = request.GET.get("index", "").upper()
    idxs = [idx] if idx in INDICES else list(INDICES)
    watch, err = (_watch_param(request, idx) if idx in INDICES else (None, ""))
    if err:
        return JsonResponse({"error": err}, status=400)
    return JsonResponse({"indices": [_cached(i, watch if i == idx else None) for i in idxs],
                         "backtest": cache.get("meet_point:backtest:v1")})


@login_required
def meet_point_page(request):
    return render(request, "marketdata/meet_point.html",
                  {"backtest": cache.get("meet_point:backtest:v1"), "active_nav": "meet_point"})
