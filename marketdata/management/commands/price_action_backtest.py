"""Backtest the price-action engine on real 1-minute index candles.

    venv/bin/python manage.py price_action_backtest --days 330
    venv/bin/python manage.py price_action_backtest --index NIFTY --setups PULLBACK --directions PE --strict

Prints strategy vs CONTROL per calendar third. Only trust a rule that beats its
control in every third (see marketdata/price_action_backtest.py).
"""
import datetime as dt

from django.core.management.base import BaseCommand

from marketdata import price_action_backtest as pab
from marketdata.price_action_engine import PAConfig


class Command(BaseCommand):
    help = "Causal price-action backtest with control and per-period consistency."

    def add_arguments(self, p):
        p.add_argument("--index", default="ALL", help="NIFTY | BANKNIFTY | SENSEX | ALL")
        p.add_argument("--days", type=int, default=330, help="calendar days of history")
        p.add_argument("--end", default="", help="YYYY-MM-DD last day (default: yesterday); use to test older, untouched periods")
        p.add_argument("--setups", default="PULLBACK,BREAK_RETEST,SWEEP,ORB")
        p.add_argument("--directions", default="CE,PE")
        p.add_argument("--strict", action="store_true", help="decisive daily trend + agreeing 15m structure")
        p.add_argument("--last-entry", default="14:30", help="HH:MM")
        p.add_argument("--cost-r", type=float, default=pab.DEFAULT_COST_R)

    def handle(self, *a, **o):
        hh, mm = map(int, o["last_entry"].split(":"))
        cfg = PAConfig(strict_alignment=o["strict"], last_entry=dt.time(hh, mm),
                       enabled=tuple(o["setups"].split(",")), directions=tuple(o["directions"].split(",")))
        end = dt.date.fromisoformat(o["end"]) if o["end"] else dt.date.today() - dt.timedelta(days=1)
        start = end - dt.timedelta(days=o["days"])
        indices = list(pab.UPSTOX_KEYS) if o["index"].upper() == "ALL" else [o["index"].upper()]
        sig, ctl = [], []
        for idx in indices:
            self.stdout.write(f"fetching {idx} {start} → {end} …")
            m1 = pab.bars_from_candles(pab.fetch_index_history(idx, start, end))
            sig += pab.run_backtest(m1, cfg, idx)
            ctl += pab.run_backtest(m1, cfg, idx, control=True)
        fmt = lambda s: "n=0" if not s.get("n") else (
            f"n={s['n']:4d} gross {s['gross_r']:+.2f}R net {s['net_r']:+.2f}R "
            f"T1-first {s['t1_first']*100:4.1f}% stop {s['stop']*100:4.1f}% SE {s['se']:.2f}")
        self.stdout.write(f"\nALL     signal  {fmt(pab.stats(sig, o['cost_r']))}")
        self.stdout.write(f"        control {fmt(pab.stats(ctl, o['cost_r']))}")
        for t in pab.by_thirds(sig, ctl, o["cost_r"]):
            self.stdout.write(f"{t['from']} → {t['to']}  signal  {fmt(t['signal'])}")
            self.stdout.write(f"{'':23} control {fmt(t['control'])}   excess {t['excess_r']}")
