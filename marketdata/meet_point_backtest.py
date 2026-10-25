"""Backtest of the CE–PE Meeting Point rules on captured option quotes.

Research only. Data: ``traps.OrderFlowBar`` — 1-minute SNAPSHOTS (ltp/bid/ask)
of the nearest expiry, ~ATM±10 strikes, captured since 17 Sep 2026 with gaps.
Each snapshot becomes a flat 1-minute bar (o=h=l=c=ltp), so intra-minute
spikes are invisible: targets and stops are judged on the sampled price only.
Upstox serves expired contracts only on the Plus plan (UDAPI1149), so there
is no longer history to use.

Fills are honest: buy at the ask (when sane), sell at the bid, full charges
(``backtesting.signal_replay.round_trip_charges``), one lot.

CONTROL: at the same minute, buy the OTHER leg with identical geometry (same
stop %, same targets, same trail). Choosing the leg only adds value if the
picked leg beats the other one. Verdict uses ``signal_replay.robustness``
(both halves > 0, t ≥ 2, ≥ 60 trades, ≥ 40 sessions).
"""

from __future__ import annotations

import datetime as dt
from typing import Dict, List, Optional

from marketdata import meet_point as mp
from marketdata.opening_candles import IST, SESSION_OPEN, Bar

LATEST_FIRST_BAR = dt.time(9, 20)  # capture must cover the opening candles
MIN_LAST_BAR = dt.time(15, 0)      # an open trade needs data to the close
MAX_GAP_MIN = 5                    # a trade spanning a longer capture gap is dropped


def sessions(index: str) -> List[dt.date]:
    from django.db.models.functions import TruncDate

    from traps.models import OrderFlowBar

    qs = (OrderFlowBar.objects.filter(index=index).annotate(d=TruncDate("timestamp", tzinfo=IST))
          .values_list("d", flat=True).distinct())
    return sorted(set(qs))


def _index_open(index: str, day: dt.date) -> Optional[float]:
    """09:15 index open: Upstox 1-minute history, else our stored MarketRecord
    09:15 row (Upstox publishes the previous session's index minutes late)."""
    try:
        from marketdata.opening_candles import load_history_bars

        bars = load_history_bars(index, [day])["bars"].get(day) or []
        if bars and bars[0].t.time() == SESSION_OPEN:
            return bars[0].o
    except Exception:
        pass
    from marketdata.models import MarketRecord

    v = (MarketRecord.objects.filter(index=index, date=day, hour=SESSION_OPEN, open__gt=0)
         .values_list("open", flat=True).first())
    return float(v) if v else None


def load_day(index: str, day: dt.date) -> Dict:
    """{strike, expiry, CE: [Bar], PE: [Bar], quotes: {(side, t): (bid, ask)}} or {skip: reason}."""
    from marketdata.expiry_calendar import is_trading_day
    from marketdata.models import get_index_config
    from traps.models import OrderFlowBar

    if not is_trading_day(day):  # e.g. 2 Oct 2026: capture kept writing frozen quotes
        return {"skip": "exchange holiday"}
    start = IST.localize(dt.datetime.combine(day, SESSION_OPEN))
    end = IST.localize(dt.datetime.combine(day, dt.time(15, 30)))
    base = OrderFlowBar.objects.filter(index=index, timestamp__gte=start, timestamp__lt=end, ltp__gt=0)
    expiry = base.filter(expiry__gte=day).order_by("expiry").values_list("expiry", flat=True).first()
    if not expiry:
        return {"skip": "no expiry on captured rows"}
    base = base.filter(expiry=expiry)
    step = int(get_index_config(index).get("strike_step") or 50)
    spot = _index_open(index, day)
    strikes = set(base.values_list("strike", flat=True).distinct())
    if spot:
        strike = mp.atm_strike(spot, step)
    else:  # no index candles → synthetic ATM: smallest |CE−PE| in the first minute
        first = base.order_by("timestamp").values_list("timestamp", flat=True).first()
        rows = base.filter(timestamp__lt=first + dt.timedelta(minutes=1)).values_list("strike", "side", "ltp")
        px: Dict[int, Dict[str, float]] = {}
        for k, s, l in rows:
            px.setdefault(k, {})[s] = l
        both = [k for k, v in px.items() if "CE" in v and "PE" in v]
        if not both:
            return {"skip": "no index open and no paired first-minute quotes"}
        strike = min(both, key=lambda k: abs(px[k]["CE"] - px[k]["PE"]))
    if strike not in strikes:
        return {"skip": f"ATM {strike} not captured"}
    out = {"strike": strike, "expiry": expiry, "CE": [], "PE": [], "quotes": {}}
    last: Dict[tuple, tuple] = {}
    for ts, side, ltp, bid, ask in (base.filter(strike=strike).order_by("timestamp")
                                    .values_list("timestamp", "side", "ltp", "bid", "ask")):
        t = ts.astimezone(IST).replace(second=0, microsecond=0)
        last[(side, t)] = (ltp, bid, ask)  # last snapshot in the minute wins
    for (side, t), (ltp, bid, ask) in sorted(last.items(), key=lambda kv: kv[0][1]):
        if side in ("CE", "PE"):
            out[side].append(Bar(t, ltp, ltp, ltp, ltp))
            out["quotes"][(side, t)] = (bid, ask)
    if not out["CE"] or not out["PE"]:
        return {"skip": "one leg missing"}
    if max(out["CE"][0].t, out["PE"][0].t).time() > LATEST_FIRST_BAR:
        return {"skip": f"capture starts {max(out['CE'][0].t, out['PE'][0].t):%H:%M}"}
    return out


def _fills(trade: Dict, side: str, quotes: Dict, day: dt.date) -> tuple:
    def at(hhmm):
        h, m = map(int, hhmm.split(":"))
        return quotes.get((side, IST.localize(dt.datetime.combine(day, dt.time(h, m)))), (0, 0))

    _b, ask = at(trade["entry_at"])
    entry = trade["entry"]
    if ask and entry <= ask <= entry * 1.05:
        entry = ask
    bid, _a = at(trade["exit_at"])
    exit_ = trade["exit"]
    if bid and exit_ * 0.95 <= bid <= exit_:
        exit_ = bid
    return entry, exit_


def _close_at_data_end(trade: Dict, bars: List[Bar]) -> bool:
    if trade["status"] == "CLOSED":
        return True
    b = bars[-1]
    if b.t.time() < MIN_LAST_BAR:
        return False
    trade.update(status="CLOSED", exit=b.c, exit_at=b.t.strftime("%H:%M"), reason="DATA END")
    return True


def _gap(trade: Dict, bars: List[Bar], day: dt.date) -> Optional[int]:
    """Longest capture gap (minutes) between entry and exit, if > MAX_GAP_MIN.
    16 Oct 2026 (Celery outage 09:54–12:21) otherwise "filled" a stop 3 h late."""
    lo, hi = (IST.localize(dt.datetime.combine(day, dt.datetime.strptime(trade[k], "%H:%M").time()))
              for k in ("entry_at", "exit_at"))
    ts = [b.t for b in bars if lo <= b.t <= hi]
    worst = max((int((b - a).total_seconds() // 60) for a, b in zip(ts, ts[1:])), default=0)
    return worst if worst > MAX_GAP_MIN else None


def _row(index, day, trade, side, quotes, lot):
    from backtesting.signal_replay import round_trip_charges

    entry, exit_ = _fills(trade, side, quotes, day)
    gross = (exit_ - entry) * lot
    charges = round_trip_charges(entry * lot, exit_ * lot, 2)
    return {"date": day.isoformat(), "index": index, "side": side, "entry_at": trade["entry_at"],
            "points": round(exit_ - entry, 2),
            "exit_at": trade["exit_at"], "entry": round(entry, 2), "exit": round(exit_, 2),
            "reason": trade["reason"], "pnl_pct": round((exit_ / entry - 1) * 100, 2),
            "gross_rs": round(gross, 2), "charges_rs": charges, "net_rs": round(gross - charges, 2)}


CHAIN_STEPS = 4  # dynamic strike: scan the open's ATM ± 4 strikes


def load_chain(index: str, day: dt.date) -> Dict:
    """{atm, expiry, chain: {strike: {CE, PE}}, quotes: {strike: {(side, t): (bid, ask)}}}
    for the open's ATM ± CHAIN_STEPS strikes, or {skip: reason}. The ATM leg is
    the same data load_day uses, so the fixed-strike results do not change."""
    from marketdata.models import get_index_config
    from traps.models import OrderFlowBar

    d = load_day(index, day)
    if "skip" in d:
        return d
    step = int(get_index_config(index).get("strike_step") or 50)
    atm = d["strike"]
    start = IST.localize(dt.datetime.combine(day, SESSION_OPEN))
    end = IST.localize(dt.datetime.combine(day, dt.time(15, 30)))
    want = {atm + k * step for k in range(-CHAIN_STEPS, CHAIN_STEPS + 1)}
    last: Dict[tuple, tuple] = {}
    for strike, ts, side, ltp, bid, ask in (OrderFlowBar.objects
            .filter(index=index, expiry=d["expiry"], strike__in=want, timestamp__gte=start,
                    timestamp__lt=end, ltp__gt=0)
            .order_by("timestamp").values_list("strike", "timestamp", "side", "ltp", "bid", "ask")):
        last[(strike, side, ts.astimezone(IST).replace(second=0, microsecond=0))] = (ltp, bid, ask)
    chain: Dict[int, Dict[str, List[Bar]]] = {}
    quotes: Dict[int, Dict[tuple, tuple]] = {}
    for (strike, side, t), (ltp, bid, ask) in sorted(last.items(), key=lambda kv: kv[0][2]):
        if side in ("CE", "PE"):
            chain.setdefault(strike, {"CE": [], "PE": []})[side].append(Bar(t, ltp, ltp, ltp, ltp))
            quotes.setdefault(strike, {})[(side, t)] = (bid, ask)
    chain[atm], quotes[atm] = {"CE": d["CE"], "PE": d["PE"]}, d["quotes"]
    return {"atm": atm, "expiry": d["expiry"], "chain": chain, "quotes": quotes}


GUARD_PCT = 0.15  # day-direction guard: same threshold as the engines' guard


def _index_at(index: str, day: dt.date, t: dt.datetime):
    """(09:15 open, last 1-minute close at or before t) of the index, or None."""
    try:
        from marketdata.opening_candles import load_history_bars

        bars = load_history_bars(index, [day])["bars"].get(day) or []
    except Exception:
        return None
    upto = [b for b in bars if b.t <= t]
    if not bars or not upto or bars[0].t.time() != SESSION_OPEN:
        return None
    return bars[0].o, upto[-1].c


def guard_blocks(index: str, day: dt.date, side: str, entry_t: dt.datetime) -> Optional[bool]:
    """Day-direction guard: CE while the index is ≥0.15 % below its open, or
    PE while ≥0.15 % above it, is a counter-day entry (went 0/10 for the
    engines, 20 Oct 2026). None when index minutes are unavailable."""
    px = _index_at(index, day, entry_t)
    if not px:
        return None
    op, now = px
    move = (now / op - 1) * 100
    return (side == "CE" and move <= -GUARD_PCT) or (side == "PE" and move >= GUARD_PCT)


def run_index(index: str, days: Optional[List[dt.date]] = None, strike_mode: str = "fixed",
              trail: str = "prev", confirm: str = "touch", last_entry: Optional[dt.time] = None,
              guard: bool = False) -> Dict:
    """strike_mode "fixed" = ATM of the 09:15 open (rules as published);
    "dynamic" = first strike whose CE and PE meet. trail "prev" | "hit".
    confirm "touch" | "close" (3-min close above the meet high); last_entry
    overrides 13:30; guard applies the day-direction guard at entry."""
    from marketdata.models import get_index_config

    lot = int(get_index_config(index).get("lot_size") or 1)
    trades, controls, skipped, states = [], [], {}, {}
    for day in days or sessions(index):
        c = load_chain(index, day)
        if "skip" in c:
            skipped[day.isoformat()] = c["skip"]
            continue
        if strike_mode == "dynamic":
            res = mp.run_chain(index, c["chain"], trail=trail)
            strike = res.get("strike")
        else:
            strike = c["atm"]
            res = mp.run(index, c["chain"][strike]["CE"], c["chain"][strike]["PE"], trail=trail,
                         confirm=confirm, last_entry=last_entry)
        states[res["status"]] = states.get(res["status"], 0) + 1
        t = res["trade"]
        if not t:
            continue
        d, q = c["chain"][strike], c["quotes"][strike]
        side = t["side"]
        other = "PE" if side == "CE" else "CE"
        if not _close_at_data_end(t, d[side]):
            skipped[day.isoformat()] = f"capture ends {d[side][-1].t:%H:%M} with trade open"
            continue
        gap = _gap(t, d[side], day)
        if gap:
            skipped[day.isoformat()] = f"{gap}-min capture gap inside the trade"
            continue
        entry_t = IST.localize(dt.datetime.combine(day, dt.datetime.strptime(t["entry_at"], "%H:%M").time()))
        if guard and guard_blocks(index, day, side, entry_t):
            states["GUARD_SKIP"] = states.get("GUARD_SKIP", 0) + 1
            continue
        obars = [b for b in d[other] if b.t >= entry_t]
        row = _row(index, day, t, side, q, lot)
        row.update(strike=strike, qty=lot)
        trades.append(row)
        if obars:
            sl_frac = t["sl"] / t["entry"]
            ct = mp.walk(index, other, d[other], mp.candles(d[other]), obars[0].t, obars[0].o,
                         obars[0].o * sl_frac, trail=trail)
            if _close_at_data_end(ct, d[other]) and not _gap(ct, d[other], day):
                controls.append(_row(index, day, ct, other, q, lot))
    return {"index": index, "lot": lot, "trades": trades, "controls": controls,
            "skipped": skipped, "states": states}


def captured_leg(index: str, day: dt.date, strike: int, side: str, expiry: dt.date) -> List[Bar]:
    """One contract's captured 1-minute snapshots as flat bars (last per minute)."""
    from traps.models import OrderFlowBar

    start = IST.localize(dt.datetime.combine(day, SESSION_OPEN))
    end = IST.localize(dt.datetime.combine(day, dt.time(15, 30)))
    last: Dict[dt.datetime, float] = {}
    for ts, ltp in (OrderFlowBar.objects.filter(index=index, strike=strike, side=side, expiry=expiry,
                                                timestamp__gte=start, timestamp__lt=end, ltp__gt=0)
                    .order_by("timestamp").values_list("timestamp", "ltp")):
        last[ts.astimezone(IST).replace(second=0, microsecond=0)] = ltp
    return [Bar(t, p, p, p, p) for t, p in sorted(last.items())]
