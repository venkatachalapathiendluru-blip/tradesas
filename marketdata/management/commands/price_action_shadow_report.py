"""Forward (shadow) results of the price-action engine, and how the platform's
own signals did with / against the price-action trend.

    venv/bin/python manage.py price_action_shadow_report
    venv/bin/python manage.py price_action_shadow_report --signal-days 60 --no-control

Judge the engine only on forward records, and only against CONTROL: a rule
earns trust when it beats random timing across several weeks, not on a good
fortnight (see marketdata/price_action_backtest.py).
"""
import datetime as dt
from collections import defaultdict

from django.core.management.base import BaseCommand
from django.utils import timezone

from marketdata import price_action_backtest as pab
from marketdata import price_action_shadow as sh


def _fmt(s):
    if not s.get("n"):
        return "n=0"
    return (f"n={s['n']:4d}  gross {s['gross_r']:+.2f}R  net {s['net_r']:+.2f}R  "
            f"T1-first {s['t1_first']*100:4.1f}%  stop {s['stop']*100:4.1f}%  SE {s['se']:.2f}")


class Command(BaseCommand):
    help = "Price-action shadow-test results (forward) and signal alignment analysis."

    def add_arguments(self, p):
        p.add_argument("--signal-days", type=int, default=30, help="days of platform signals to analyse")
        p.add_argument("--no-control", action="store_true", help="skip the (network-heavy) control run")
        p.add_argument("--cost-r", type=float, default=pab.DEFAULT_COST_R)

    def handle(self, *a, **o):
        out = self.stdout.write
        cost = o["cost_r"]
        rows = sh.load_forward()
        out("== FORWARD SHADOW RESULTS (resolved records only) ==")
        if not rows:
            out("no resolved shadow records yet — they appear after the first trading day's scan + resolve")
        else:
            days = sorted({r["date"] for r in rows})
            out(f"{len(rows)} records, {days[0]} → {days[-1]}")
            out(f"  all                       {_fmt(pab.stats(rows, cost))}")
            out(f"  strict-aligned (<=13:30)  {_fmt(pab.stats([r for r in rows if r['strict_ok']], cost))}")
            for setup in ("PULLBACK", "BREAK_RETEST", "SWEEP", "ORB"):
                for d in ("CE", "PE"):
                    sel = [r for r in rows if r["setup"] == setup and r["direction"] == d]
                    if sel:
                        out(f"  {setup:13} {d}  strict+all   {_fmt(pab.stats(sel, cost))}")
            if not o["no_control"]:
                self._control(rows, days, cost)

        out("\n== PLATFORM SIGNALS BY PRICE-ACTION CONTEXT ==")
        self._alignment(o["signal_days"])

    def _control(self, rows, days, cost):
        out = self.stdout.write
        out("\n  control = same trend filter + same stop/target geometry, random timing")
        lenient, strict = defaultdict(list), defaultdict(list)
        for idx in ("NIFTY", "BANKNIFTY", "SENSEX"):
            m1 = pab.bars_from_candles(pab.fetch_index_history(idx, days[0] - dt.timedelta(days=45), days[-1]))
            for cfg, bucket in ((sh.SHADOW_CFG, lenient), (sh.STRICT_CFG, strict)):
                for r in pab.run_backtest(m1, cfg, idx, control=True):
                    if days[0] <= r["date"] <= days[-1]:
                        bucket["all"].append(r)
        out(f"  control (lenient filter)  {_fmt(pab.stats(lenient['all'], cost))}")
        out(f"  control (strict filter)   {_fmt(pab.stats(strict['all'], cost))}")

    def _alignment(self, days):
        out = self.stdout.write
        from accounts.models import TradeSignal

        since = timezone.now() - dt.timedelta(days=days)
        sigs = list(TradeSignal.objects.filter(generated_at__gte=since, direction__in=["CE", "PE"])
                    .exclude(outcome__in=["PENDING"]))
        if not sigs:
            out("no resolved signals in the window")
            return
        end = dt.date.today()
        m1 = {idx: pab.bars_from_candles(pab.fetch_index_history(idx, end - dt.timedelta(days=days + 50), end))
              for idx in ("NIFTY", "BANKNIFTY", "SENSEX")}
        rows = sh.alignment_rows(sigs, m1)
        table = defaultdict(lambda: defaultdict(lambda: [0, 0, 0, 0.0]))     # engine → ctx → [w, l, n, pnl]
        for r in rows:
            for eng in (r["engine"], "ALL ENGINES"):
                t = table[eng][r["context"]]
                t[2] += 1
                t[3] += r["pnl_pct"] or 0
                if r["outcome"] in ("WIN_T1", "WIN_T2"):
                    t[0] += 1
                elif r["outcome"] == "LOSS":
                    t[1] += 1
        out(f"{len(rows)} of {len(sigs)} signals matched to candles (last {days} days). "
            "Win rate = wins / (wins + losses); expired signals excluded.")
        for eng in sorted(table, key=lambda e: (e != "ALL ENGINES", e)):
            out(f"  {eng}")
            for ctx in ("WITH_STRICT", "WITH", "AGAINST", "NO_TREND"):
                w, l, n, pnl = table[eng].get(ctx, [0, 0, 0, 0.0])
                if n:
                    wr = f"{w / (w + l) * 100:5.1f}%" if (w + l) else "   — "
                    out(f"    {ctx:12} n={n:3d}  won {w:3d} lost {l:3d}  win rate {wr}  avg P&L {pnl / n:+.1f}%")
