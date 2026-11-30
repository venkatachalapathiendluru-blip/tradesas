"""Signal quality report — the 2026-10-11 analysis, repeatable.

Answers, on whatever history exists:
  * which engines / hours / indices win or lose (one row per trade idea —
    [DUP-CONTRACT] rows left out),
  * what the algo's trades actually did by exit reason, and how much of the
    best move they kept,
  * whether the 12 % intraday stop cap still cuts no winners,
  * how often the engine's raw direction call is right after 30 / 60 min.

Read-only. ``build_report(days)`` returns Markdown; ``manage.py
signal_quality_report`` prints / saves it, and the weekly task writes it to
logs/signal_quality/. Engine rules should change only when a finding holds
on several weeks of this report, not one.
"""
from __future__ import annotations

import datetime as _dt

import pytz

IST = pytz.timezone("Asia/Kolkata")
MIN_N = 8          # below this a row is shown but flagged "small sample"


def _pct(x):
    return f"{x:.0f}%" if x is not None else "—"


def _table(rows, cols):
    out = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    out += ["| " + " | ".join(str(r.get(c, "")) for c in cols) + " |" for r in rows]
    return "\n".join(out)


def _group(items, key):
    g = {}
    for it in items:
        g.setdefault(key(it), []).append(it)
    rows = []
    for k, v in sorted(g.items(), key=lambda kv: str(kv[0])):
        n = len(v)
        wins = sum(1 for x in v if x["win"])
        pnls = [x["pnl"] for x in v if x["pnl"] is not None]
        rows.append({"group": k, "n": n, "win rate": _pct(wins / n * 100),
                     "avg P&L": f"{sum(pnls) / len(pnls):+.1f}%" if pnls else "—",
                     "sum P&L": f"{sum(pnls):+.0f}%" if pnls else "—",
                     "note": "small sample" if n < MIN_N else ""})
    return rows


def _signals_section(since):
    from accounts.models import TradeSignal

    qs = (TradeSignal.objects.filter(generated_at__gte=since, outcome__in=["WIN_T1", "WIN_T2", "LOSS", "EXPIRED"])
          .exclude(reason__startswith="[DUP-CONTRACT #"))
    items = [{"src": s.strategy_source or "TREND", "index": s.index, "side": s.direction,
              "hour": s.generated_at.astimezone(IST).hour,
              "win": s.outcome in ("WIN_T1", "WIN_T2"), "pnl": s.pnl_pct} for s in qs]
    pending = TradeSignal.objects.filter(generated_at__gte=since, outcome="PENDING").count()
    if not items:
        return "## Signals\n\nNo graded signals in the window.\n", 0
    w = sum(1 for i in items if i["win"]) / len(items) * 100
    parts = [f"## Signals (graded, one per trade idea)\n\n{len(items)} graded · win rate {_pct(w)} · "
             f"{pending} still pending\n"]
    for title, key in (("By engine", lambda i: i["src"]), ("By entry hour (IST)", lambda i: f"{i['hour']:02d}:00"),
                       ("By index", lambda i: i["index"]), ("By side", lambda i: i["side"])):
        parts.append(f"### {title}\n\n" + _table(_group(items, key), ["group", "n", "win rate", "avg P&L", "sum P&L", "note"]))
    return "\n\n".join(parts) + "\n", len(items)


def _trades_section(since):
    from autotrade.models import AutoTrade
    from autotrade.services.stop_cap import MAX_INTRADAY_SL_PCT

    rows, seen = [], set()
    for t in AutoTrade.objects.filter(created_at__gte=since, status="CLOSED").order_by("id"):
        # The paper accounts copy one signal; count each contract+5-min once
        k = (t.index, t.strike, t.option_type, t.created_at.replace(second=0, microsecond=0,
                                                                     minute=t.created_at.minute // 5 * 5))
        if k in seen:
            continue
        seen.add(k)
        e, q, p = float(t.entry_price or 0), float(t.quantity or 0), float(t.pnl or 0)
        if not e or not q:
            continue
        mfe = (float(t.max_favorable_ltp) / e - 1) * 100 if t.max_favorable_ltp else None
        mae = (float(t.max_adverse_ltp) / e - 1) * 100 if t.max_adverse_ltp else None
        rows.append({"reason": t.exit_reason or "?", "ret": p / (e * q) * 100, "pnl": p, "mfe": mfe, "mae": mae,
                     "product": t.product_type})
    if not rows:
        return "## Trades\n\nNo closed trades in the window.\n"
    by = {}
    for r in rows:
        by.setdefault(r["reason"], []).append(r)
    tbl = [{"exit": k, "n": len(v), "win rate": _pct(sum(1 for x in v if x["pnl"] > 0) / len(v) * 100),
            "avg return": f"{sum(x['ret'] for x in v) / len(v):+.1f}%", "P&L": f"₹{sum(x['pnl'] for x in v):,.0f}"}
           for k, v in sorted(by.items(), key=lambda kv: -len(kv[1]))]
    mis = [r for r in rows if r["product"] == "MIS" and r["mae"] is not None]
    winners = [r for r in mis if r["ret"] > 0]
    deepest = min((r["mae"] for r in winners), default=None)
    cut = sum(1 for r in winners if r["mae"] <= -MAX_INTRADAY_SL_PCT)
    cap = (f"Intraday winners' deepest dip: {deepest:.1f}% · winners the {MAX_INTRADAY_SL_PCT:g}% stop cap "
           f"would have cut: **{cut}** of {len(winners)}" if deepest is not None else "No MFE/MAE data.")
    cap_ok = "✅ cap holds" if deepest is not None and cut == 0 else "⚠ review the stop cap"
    captured = [r["ret"] / r["mfe"] for r in rows if r["mfe"] and r["mfe"] > 0]
    capture = f"{sorted(captured)[len(captured) // 2]:.2f}" if captured else "—"
    return (f"## Trades (one per signal)\n\n{len(rows)} trades · total ₹{sum(r['pnl'] for r in rows):,.0f} · "
            f"median share of the best move kept: {capture}\n\n"
            + _table(tbl, ["exit", "n", "win rate", "avg return", "P&L"])
            + f"\n\n{cap} — {cap_ok}\n")


def _direction_section(since):
    """Raw engine call vs the spot 30 / 60 min later (PredictionSnapshot)."""
    from optionchain.models import PredictionSnapshot

    snaps = (PredictionSnapshot.objects.filter(timestamp__gte=since, signal__in=["BUY_CE", "BUY_PE"])
             .order_by("index_name", "timestamp").values_list("index_name", "timestamp", "signal", "spot_price"))
    series = {}
    for ix, ts, sig, spot in PredictionSnapshot.objects.filter(timestamp__gte=since).order_by(
            "index_name", "timestamp").values_list("index_name", "timestamp", "signal", "spot_price"):
        if spot:
            series.setdefault(ix, []).append((ts, float(spot)))
    import bisect

    times_by = {ix: [x[0] for x in ser] for ix, ser in series.items()}
    res = {"BUY_CE": [0, 0, 0, 0], "BUY_PE": [0, 0, 0, 0]}   # hit30, n30, hit60, n60
    last_bucket = {}
    for ix, ts, sig, spot in snaps:
        if not spot:
            continue
        lt = ts.astimezone(IST)
        m = lt.hour * 60 + lt.minute
        b = (ix, lt.replace(second=0, microsecond=0, minute=lt.minute // 5 * 5))
        if lt.weekday() >= 5 or not 555 <= m <= 870 or b in last_bucket:
            continue
        last_bucket[b] = 1
        ser = series.get(ix) or []
        times = times_by.get(ix) or []
        for slot, h in ((0, 30), (2, 60)):
            i = bisect.bisect_left(times, ts + _dt.timedelta(minutes=h))
            if i >= len(ser) or ser[i][0].astimezone(IST).date() != lt.date():
                continue
            move = ser[i][1] - float(spot)
            if move == 0:
                continue        # stale feed, not a result
            ok = move > 0 if sig == "BUY_CE" else move < 0
            res[sig][slot] += int(ok)
            res[sig][slot + 1] += 1
    rows = [{"call": k, "right after 30 min": _pct(v[0] / v[1] * 100) if v[1] else "—", "n30": v[1],
             "right after 60 min": _pct(v[2] / v[3] * 100) if v[3] else "—", "n60": v[3]} for k, v in res.items()]
    return ("## Engine direction calls (1 sample / 5 min)\n\n50% = coin flip. Improvements to entries should "
            "move these numbers, not just the P&L of a few trades.\n\n"
            + _table(rows, ["call", "right after 30 min", "n30", "right after 60 min", "n60"]) + "\n")


def build_report(days=30, now=None):
    now = now or _dt.datetime.now(IST)
    since = now - _dt.timedelta(days=days)
    sig, n = _signals_section(since)
    parts = [f"# Signal quality report · last {days} days · {now:%d %b %Y %H:%M} IST",
             "Read-only. Rows with fewer than "
             f"{MIN_N} samples are flagged — don't change a rule on them alone.",
             sig, _trades_section(since), _direction_section(since)]
    return "\n\n".join(parts)


def save_report(days=30):
    import os

    from django.conf import settings

    text = build_report(days)
    folder = os.path.join(settings.BASE_DIR, "logs", "signal_quality")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f"{_dt.datetime.now(IST):%Y-%m-%d}.md")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return path
