"""
Closed-trade performance for one user: the numbers a trader needs to get more
profitable, not just a trade list.

  * headline: net P&L, win rate, avg win / avg loss, profit factor, expectancy
  * capture: of the best premium each trade reached (max_favorable_ltp,
    recorded by the 60 s monitor), how much was actually banked — split by exit
    reason. First run on 2026-10-07 data: trailing-stop exits kept 18% of the
    peak and time-stop exits turned ₹8.4k of open profit into a ₹6.8k loss.
  * breakdowns by strategy, entry time and index
  * lessons: plain sentences drawn only from groups with >= MIN_GROUP trades

Pure read of AutoTrade rows; never changes trading state.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import timedelta

import pytz
from django.utils import timezone

IST = pytz.timezone("Asia/Kolkata")
MIN_GROUP = 3
PERIODS = {"today": ("Today", 0), "7d": ("7 days", 7), "30d": ("30 days", 30)}
TIME_BUCKETS = [(555, 600, "09:15–10:00"), (600, 720, "10:00–12:00"),
                (720, 840, "12:00–14:00"), (840, 960, "14:00–close")]
EXIT_LABELS = {"TARGET": "Target hit", "SL": "Stop-loss", "TRAIL_SL": "Trailing stop",
               "TIMESTOP": "Time-stop", "EOD": "End of day", "MANUAL": "Manual",
               "DRAWDOWN": "Daily loss limit"}


def _net(t):
    try:
        return float(t.net_pnl if t.net_pnl is not None else t.derived_net_pnl())
    except Exception:
        return float(t.pnl or 0)


def _bucket(t):
    if not t.created_at:
        return "Unknown"
    loc = t.created_at.astimezone(IST)
    m = loc.hour * 60 + loc.minute
    for lo, hi, label in TIME_BUCKETS:
        if lo <= m < hi:
            return label
    return "Outside session"


def _group_rows(trades, key, order=None):
    g = defaultdict(list)
    for t in trades:
        g[key(t)].append(t)
    rows = []
    for k, ts in g.items():
        pnl = [t._net for t in ts]
        rows.append({"key": k, "n": len(ts), "wins": sum(1 for p in pnl if p > 0),
                     "win_rate": round(sum(1 for p in pnl if p > 0) / len(ts) * 100),
                     "net": round(sum(pnl))})
    if order:
        rows.sort(key=lambda r: order.index(r["key"]) if r["key"] in order else 99)
    else:
        rows.sort(key=lambda r: -r["n"])
    return rows


def compute(user, period="7d", paper=None, now=None):
    from autotrade.models import AutoTrade
    from autotrade.signal_tracking import engine_label_from_ref

    period = period if period in PERIODS else "7d"
    label, days = PERIODS[period]
    now = now or timezone.now()
    start = now.astimezone(IST).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=days)
    qs = AutoTrade.objects.filter(user=user, status="CLOSED", closed_at__gte=start)
    if paper is not None:
        qs = qs.filter(paper_trade=paper)
    trades = list(qs.order_by("closed_at"))
    out = {"period": period, "period_label": label, "periods": [(k, v[0]) for k, v in PERIODS.items()],
           "n": len(trades)}
    if not trades:
        return out

    src_cache = {}
    for t in trades:
        t._net = _net(t)
        ref = t.signal_ref or ""
        if ref not in src_cache:
            src_cache[ref] = engine_label_from_ref(ref) or "Manual"
        t._src = src_cache[ref]

    pnl = [t._net for t in trades]
    wins = [p for p in pnl if p > 0]
    losses = [p for p in pnl if p <= 0]
    gross_win, gross_loss = sum(wins), -sum(losses)
    out.update(
        net=round(sum(pnl)), wins=len(wins), losses=len(losses),
        win_rate=round(len(wins) / len(trades) * 100),
        avg_win=round(gross_win / len(wins)) if wins else 0,
        avg_loss=round(-gross_loss / len(losses)) if losses else 0,
        profit_factor=round(gross_win / gross_loss, 2) if gross_loss else None,
        expectancy=round(sum(pnl) / len(trades)),
        worst=round(min(pnl)), best=round(max(pnl)),
    )

    # Capture: banked vs best premium reached, only for trades that went green.
    cap = defaultdict(lambda: {"n": 0, "peak": 0.0, "got": 0.0})
    for t in trades:
        try:
            e, hi, x, q = float(t.entry_price), float(t.max_favorable_ltp or 0), float(t.exit_price or 0), int(t.quantity or 0)
        except (TypeError, ValueError):
            continue
        if hi <= e or not q or not x:
            continue
        c = cap[t.exit_reason or "OTHER"]
        c["n"] += 1
        c["peak"] += (hi - e) * q
        # Real booked P&L: a T1 half sold higher is in t.pnl. (x - e) * q priced
        # every unit at the final exit — 12 Oct it showed trailing exits keeping
        # 24% of the best move when they really kept 54%.
        try:
            c["got"] += float(t.pnl) if t.pnl is not None else (x - e) * q
        except (TypeError, ValueError):
            c["got"] += (x - e) * q
    if cap:
        peak = sum(c["peak"] for c in cap.values())
        got = sum(c["got"] for c in cap.values())
        out["capture"] = {
            "n": sum(c["n"] for c in cap.values()), "peak": round(peak), "got": round(got),
            "pct": round(got / peak * 100) if peak else None,
            "rows": sorted(
                ({"reason": EXIT_LABELS.get(k, k.title()), "code": k, "n": c["n"], "peak": round(c["peak"]),
                  "got": round(c["got"]), "pct": round(c["got"] / c["peak"] * 100) if c["peak"] else None}
                 for k, c in cap.items()),
                key=lambda r: -r["peak"]),
        }

    out["by_strategy"] = _group_rows(trades, lambda t: t._src)
    out["by_time"] = _group_rows(trades, _bucket, order=[b[2] for b in TIME_BUCKETS] + ["Outside session", "Unknown"])
    out["by_index"] = _group_rows(trades, lambda t: t.index)

    # Tips only from engines that still trade. A shadow engine's old losses
    # (Volume Profile −₹6,954 on 7 Oct) were driving 3 of 4 tips — advice to fix
    # what the engine stages already stopped. Tables above keep every trade.
    active, shadowed = _split_by_stage(trades)
    if shadowed and active:
        sub = compute_lessons_input(active)
        out["lessons"] = _lessons(sub)
        names = sorted({t._src for t in shadowed})
        net = round(sum(t._net for t in shadowed))
        out["lessons"] = (out["lessons"][:3] + [{"tone": "info", "text": (
            f"{', '.join(names)}: {len(shadowed)} trade{'s' if len(shadowed) != 1 else ''}, net {_rs(net)} — "
            "now in shadow (graded, not traded), so left out of these tips.")}])
    else:
        out["lessons"] = _lessons(out)
    return out


def _split_by_stage(trades):
    """(active, shadowed) by the engine's current stage (engine_stage.py)."""
    try:
        from autotrade.services.engine_stage import SHADOW, stage_info
        from autotrade.services.signal_sources import source_for_signal_ref
    except Exception:
        return trades, []
    active, shadowed, stage = [], [], {}
    for t in trades:
        src = source_for_signal_ref(t.signal_ref) if (t.signal_ref or "").startswith("TradeSignal:") else None
        if src and src not in stage:
            try:
                stage[src] = stage_info(src)["stage"]
            except Exception:
                stage[src] = None
        # UNKNOWN attribution (deleted signal) is not an engine in shadow — keep it
        (shadowed if src and src != "UNKNOWN" and stage.get(src) == SHADOW else active).append(t)
    return active, shadowed


def compute_lessons_input(trades):
    """The parts of compute() that _lessons() reads, for a subset of trades."""
    pnl = [t._net for t in trades]
    wins = [p for p in pnl if p > 0]
    losses = [p for p in pnl if p <= 0]
    cap = defaultdict(lambda: {"n": 0, "peak": 0.0, "got": 0.0})
    for t in trades:
        try:
            e, hi, x, q = float(t.entry_price), float(t.max_favorable_ltp or 0), float(t.exit_price or 0), int(t.quantity or 0)
        except (TypeError, ValueError):
            continue
        if hi <= e or not q or not x:
            continue
        c = cap[t.exit_reason or "OTHER"]
        c["n"] += 1
        c["peak"] += (hi - e) * q
        c["got"] += float(t.pnl) if t.pnl is not None else (x - e) * q
    rows = [{"reason": EXIT_LABELS.get(k, k.title()), "code": k, "n": c["n"], "peak": round(c["peak"]),
             "got": round(c["got"]), "pct": round(c["got"] / c["peak"] * 100) if c["peak"] else None}
            for k, c in cap.items()]
    return {
        "avg_win": round(sum(wins) / len(wins)) if wins else 0,
        "avg_loss": round(sum(losses) / len(losses)) if losses else 0,
        "capture": {"rows": rows},
        "by_strategy": _group_rows(trades, lambda t: t._src),
        "by_time": _group_rows(trades, _bucket, order=[b[2] for b in TIME_BUCKETS] + ["Outside session", "Unknown"]),
        "by_index": _group_rows(trades, lambda t: t.index),
    }


def _rs(v):
    """₹ amount with a real minus sign: −₹6,756, +₹2,373."""
    return f"{'−' if v < 0 else '+'}₹{abs(v):,}"


def _lessons(p):
    """Up to 4 plain-language takeaways, each backed by >= MIN_GROUP trades."""
    lines = []
    for r in (p.get("capture") or {}).get("rows", []):
        if r["n"] < MIN_GROUP or r["pct"] is None:
            continue
        if r["got"] < 0 < r["peak"]:
            lines.append(("bad", f"{r['reason']} exits: {r['n']} trades were up ₹{r['peak']:,} at their best "
                                 f"but closed at {_rs(r['got'])}. Book part of the profit before this exit fires."))
        elif r["pct"] < 40:
            lines.append(("bad", f"{r['reason']} exits kept only {r['pct']}% of the best move "
                                 f"({_rs(r['got'])} of ₹{r['peak']:,}). The stop trails too loosely."))
    for group, what in (("by_time", "Entries at"), ("by_strategy", "Strategy"), ("by_index", "Trading")):
        rows = [r for r in p.get(group, []) if r["n"] >= MIN_GROUP]
        if not rows:
            continue
        worst = min(rows, key=lambda r: r["net"])
        best = max(rows, key=lambda r: r["net"])
        if worst["net"] < 0:
            lines.append(("bad", f"{what} {worst['key']}: {worst['n']} trades, {worst['win_rate']}% won, "
                                 f"net {_rs(worst['net'])}."))
        if best["net"] > 0 and best is not worst:
            lines.append(("good", f"{what} {best['key']}: {best['n']} trades, {best['win_rate']}% won, "
                                  f"net {_rs(best['net'])}."))
    if p.get("avg_loss") and p.get("avg_win") and abs(p["avg_loss"]) > p["avg_win"]:
        lines.append(("bad", f"Average loss ₹{abs(p['avg_loss']):,} is bigger than average win ₹{p['avg_win']:,} — "
                             f"you need a {round(abs(p['avg_loss']) / (p['avg_win'] + abs(p['avg_loss'])) * 100)}%+ "
                             "win rate just to break even."))
    lines.sort(key=lambda l: l[0] != "bad")
    return [{"tone": t, "text": s} for t, s in lines[:4]]
