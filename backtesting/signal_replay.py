"""Replay backtester — real past signals, exit rules re-run on recorded prices.

What it answers: "with the signals our engines actually produced, what would a
different stop / target / trail / exit time have earned?" Entries are the real
TradeSignal rows (deduplicated one per contract per day, DUP-CONTRACT rows
dropped). The premium path is the 5-minute OISnapshot record of that exact
strike + expiry, from the signal time to the exit time.

What it does NOT do: invent new signals. The engines' inputs (news, CVD, live
OI deltas) are not all stored, so changing an engine's ENTRY rules cannot be
replayed honestly — only filters on the signals that were produced.

Limits, stated in every report:
  * 5-minute marks: a touch between two marks is missed (stops and targets
    hit intra-bar are seen late or not at all), so results are approximate.
  * Fills: entry at the recorded ask (else mark + half-spread), exits at the
    bid (else mark − half-spread), stops slip a further 1 %.
  * Charges: Indian index-option round trip (brokerage, STT on sell, exchange,
    SEBI, stamp, GST), per lot.
"""
from __future__ import annotations

import datetime as _dt
from dataclasses import asdict, dataclass, replace

import pytz

IST = pytz.timezone("Asia/Kolkata")


@dataclass(frozen=True)
class ExitRules:
    name: str = "current"
    levels: str = "signal"        # "signal" = the signal's own SL/T1/T2; "pct" = the % below
    sl_pct: float = 12.0          # used when levels="pct"; also caps signal stops (stop_cap)
    t1_pct: float = 35.0
    t2_pct: float = 65.0
    half_at_t1: bool = True       # book half at T1, stop to cost +5 %
    trail_pct: float = 12.0       # after T1: trail this far below the high (0 = off)
    protect_at_pct: float = 15.0  # before T1: once +X %, stop to cost +5 % (0 = off)
    exit_time: _dt.time = _dt.time(14, 30)
    spread_pct: float = 0.5       # half-spread when no bid/ask recorded
    stop_slip_pct: float = 1.0
    max_sl_pct: float = 12.0      # the live 12 % stop cap
    min_sl_pct: float = 0.0       # widen stops tighter than this (0 = off)
    scalp_min_sl_pct: float = 8.0 # Quick Scalp minimum, as live (stop_cap.MIN_SL_PCT)


PRESETS = {
    "current": ExitRules(),
    "no_half": ExitRules(name="no_half", half_at_t1=False),
    "scalp_tight_stops": ExitRules(name="scalp_tight_stops", scalp_min_sl_pct=0.0),
    "wide_stop_20": ExitRules(name="wide_stop_20", max_sl_pct=20.0),
    "no_trail": ExitRules(name="no_trail", trail_pct=0.0),
    "no_protect": ExitRules(name="no_protect", protect_at_pct=0.0),
    "exit_13": ExitRules(name="exit_13", exit_time=_dt.time(13, 0)),
    "pct_15_30_60": ExitRules(name="pct_15_30_60", levels="pct", sl_pct=15, t1_pct=30, t2_pct=60, max_sl_pct=15),
}


# ── Charges (NSE/BSE index options, per round trip) ─────────────────────────
BROKERAGE_PER_ORDER = 20.0
STT_SELL = 0.001          # 0.1 % of sell premium
EXCHANGE_TXN = 0.0003503  # NSE options, on premium turnover
SEBI_FEE = 0.000001
STAMP_BUY = 0.00003
GST = 0.18


def round_trip_charges(buy_value: float, sell_value: float, orders: int = 2) -> float:
    brokerage = BROKERAGE_PER_ORDER * orders
    txn = (buy_value + sell_value) * EXCHANGE_TXN
    sebi = (buy_value + sell_value) * SEBI_FEE
    return round(brokerage + sell_value * STT_SELL + txn + sebi + buy_value * STAMP_BUY
                 + GST * (brokerage + txn + sebi), 2)


# ── Data ────────────────────────────────────────────────────────────────────
def _path_with_quotes(index, strike, side, expiry, start, end):
    from traps.models import OISnapshot

    p = "call" if side == "CE" else "put"
    rows = (OISnapshot.objects.filter(index=index, strike=strike, expiry=expiry,
                                      timestamp__gte=start, timestamp__lte=end)
            .order_by("timestamp").values_list("timestamp", f"{p}_ltp", f"{p}_bid", f"{p}_ask"))
    return [(t, float(ltp), float(b or 0) or None, float(a or 0) or None) for t, ltp, b, a in rows if ltp]


def load_signals(days=30, engines=None, until=None):
    """Real signals, one per contract per day, DUP-CONTRACT rows dropped."""
    from django.utils import timezone

    from accounts.models import TradeSignal

    until = until or timezone.now()
    qs = (TradeSignal.objects.filter(generated_at__gte=until - _dt.timedelta(days=days), generated_at__lte=until,
                                     direction__in=["CE", "PE"])
          .exclude(reason__startswith="[DUP-CONTRACT #").order_by("generated_at"))
    if engines:
        qs = qs.filter(strategy_source__in=[e.upper() for e in engines])
    seen, out = set(), []
    for s in qs:
        key = (s.index, s.strike, s.direction, s.generated_at.astimezone(IST).date())
        if key in seen:
            continue
        seen.add(key)
        out.append(s)
    return out


# ── Simulation ──────────────────────────────────────────────────────────────
def _fill_buy(ltp, ask, r):
    return ask if ask and ltp <= ask <= ltp * 1.05 else ltp * (1 + r.spread_pct / 100)


def _fill_sell(ltp, bid, r, stop=False):
    px = bid if bid and ltp * 0.95 <= bid <= ltp else ltp * (1 - r.spread_pct / 100)
    return px * (1 - r.stop_slip_pct / 100) if stop else px


def simulate(path, levels, r: ExitRules):
    """Walk the marks. ``levels`` = {sl, t1, t2} as absolute premiums, or None
    for pct mode. Returns {outcome, entry, exit_avg, pnl_per_unit, pnl_pct,
    exit_reason, exit_at, orders} or None when the path is too short."""
    if len(path) < 2:
        return None
    t0, ltp0, _b0, a0 = path[0]
    entry = _fill_buy(ltp0, a0, r)
    if r.levels == "pct" or not levels:
        sl, t1, t2 = entry * (1 - r.sl_pct / 100), entry * (1 + r.t1_pct / 100), entry * (1 + r.t2_pct / 100)
    else:
        sl, t1, t2 = levels["sl"], levels["t1"], levels.get("t2") or levels["t1"] * 1.25
    if r.min_sl_pct:
        sl = min(sl, entry * (1 - r.min_sl_pct / 100))        # never tighter than min
    sl = max(sl, entry * (1 - r.max_sl_pct / 100))            # live stop cap
    lock = entry * 1.05
    stop, t1_hit, half_done, booked, high, orders = sl, False, False, 0.0, entry, 2
    for ts, ltp, bid, _ask in path[1:]:
        high = max(high, ltp)
        if not t1_hit and r.protect_at_pct and high >= entry * (1 + r.protect_at_pct / 100):
            stop = max(stop, lock)
        if t1_hit and r.trail_pct:
            stop = max(stop, lock, high * (1 - r.trail_pct / 100))
        if ltp <= stop:
            # Live checks every second, so it sells near the stop, not at the
            # next 5-min mark; slippage models the gap (STOP_SLIP / spread).
            px = stop * (1 - r.spread_pct / 100) * (1 - r.stop_slip_pct / 100)
            rest = 0.5 if half_done else 1.0
            reason = "TRAIL_SL" if stop > sl else "SL"
            return _result(entry, booked + px * rest, reason, ts, orders)
        if ltp >= t2:
            px = _fill_sell(ltp, bid, r)
            return _result(entry, booked + px * (0.5 if half_done else 1.0), "T2", ts, orders)
        if ltp >= t1 and not t1_hit:
            t1_hit, stop = True, max(stop, lock)
            if r.half_at_t1:
                booked, half_done, orders = _fill_sell(ltp, bid, r) * 0.5, True, 3
    ts, ltp, bid, _ask = path[-1]
    px = _fill_sell(ltp, bid, r)
    return _result(entry, booked + px * (0.5 if half_done else 1.0), "TIME", ts, orders)


def _result(entry, exit_avg, reason, ts, orders):
    return {"entry": round(entry, 2), "exit_avg": round(exit_avg, 2), "pnl_per_unit": round(exit_avg - entry, 2),
            "pnl_pct": round((exit_avg / entry - 1) * 100, 2), "exit_reason": reason,
            "exit_at": ts.astimezone(IST).strftime("%H:%M"), "orders": orders}


def replay_signal(sig, r: ExitRules, lot_sizes=None):
    from accounts.signal_grading import _f, _infer_expiry, _next_session

    t0 = sig.generated_at.astimezone(IST)
    expiry = sig.expiry or _infer_expiry(sig, t0.date())
    if not expiry:
        return None
    if sig.strategy_source == "NIGHTPLAN":
        nxt = _next_session(t0.date())
        if not nxt:
            return None
        end = IST.localize(_dt.datetime.combine(nxt, _dt.time(15, 15)))
    else:
        end = IST.localize(_dt.datetime.combine(t0.date(), r.exit_time))
    if t0 >= end:
        return None
    path = _path_with_quotes(sig.index, sig.strike, sig.direction, expiry, t0, end)
    if len(path) < 3 or (end - path[-1][0].astimezone(IST)) > _dt.timedelta(minutes=30):
        return None
    levels = {"sl": _f(sig.stop_loss), "t1": _f(sig.target1), "t2": _f(sig.target2)}
    if not (levels["sl"] and levels["t1"]):
        levels = None
    if r.scalp_min_sl_pct and (sig.strategy_source or "") == "SCALP":
        r = replace(r, min_sl_pct=max(r.min_sl_pct, r.scalp_min_sl_pct))
    res = simulate(path, levels, r)
    if not res:
        return None
    lot = (lot_sizes or {}).get(sig.index) or 65
    gross = res["pnl_per_unit"] * lot
    charges = round_trip_charges(res["entry"] * lot, res["exit_avg"] * lot, res["orders"])
    res.update({"signal_id": sig.id, "engine": sig.strategy_source or "TREND", "index": sig.index,
                "contract": f"{sig.strike}{sig.direction}", "at": t0.strftime("%d %b %H:%M"),
                "hour": t0.hour, "lot": lot, "gross_rs": round(gross, 2), "charges_rs": charges,
                "net_rs": round(gross - charges, 2)})
    return res


def summarise(rows):
    if not rows:
        return {"n": 0}
    nets = [x["net_rs"] for x in rows]
    gains, losses = sum(v for v in nets if v > 0), -sum(v for v in nets if v < 0)
    eq = peak = dd = 0.0
    for v in nets:
        eq += v
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    wins = sum(1 for v in nets if v > 0)
    return {"n": len(rows), "win_rate": round(wins / len(rows) * 100, 1), "net_rs": round(sum(nets)),
            "avg_rs": round(sum(nets) / len(rows)), "avg_pct": round(sum(x["pnl_pct"] for x in rows) / len(rows), 2),
            "pf": round(gains / losses, 2) if losses else None, "max_dd_rs": round(dd),
            "charges_rs": round(sum(x["charges_rs"] for x in rows))}


def run(days=30, engines=None, rules=None, until=None):
    """{rules, overall, by_engine, by_hour, trades, skipped} for one rule set."""
    from marketdata.models import get_index_config

    r = rules or PRESETS["current"]
    lots = {i: int(get_index_config(i).get("lot_size") or 0) or None for i in ("NIFTY", "BANKNIFTY", "SENSEX")}
    sigs = load_signals(days, engines, until)
    trades, skipped = [], 0
    for s in sigs:
        try:
            res = replay_signal(s, r, lots)
        except Exception:
            res = None
        if res:
            trades.append(res)
        else:
            skipped += 1
    by_engine, by_hour = {}, {}
    for t in trades:
        by_engine.setdefault(t["engine"], []).append(t)
        by_hour.setdefault(t["hour"], []).append(t)
    rd = asdict(r)
    rd["exit_time"] = r.exit_time.strftime("%H:%M")
    return {"rules": rd, "signals": len(sigs), "skipped": skipped, "overall": summarise(trades),
            "by_engine": {k: summarise(v) for k, v in sorted(by_engine.items())},
            "by_hour": {k: summarise(v) for k, v in sorted(by_hour.items())}, "trades": trades}


def compare(days=30, engines=None, presets=None, until=None):
    names = presets or list(PRESETS)
    return [{"preset": n, **{k: v for k, v in run(days, engines, PRESETS[n], until).items() if k != "trades"}}
            for n in names]


def custom(base="current", **overrides):
    return replace(PRESETS[base], name=overrides.pop("name", "custom"), **overrides)
