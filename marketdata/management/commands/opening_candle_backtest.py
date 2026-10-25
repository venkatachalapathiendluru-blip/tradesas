"""Backtest opening-candle (opening-range) rules on real 1-minute index candles.

    venv/bin/python manage.py opening_candle_backtest                 # 2022 → yesterday, all indices
    venv/bin/python manage.py opening_candle_backtest --index NIFTY --start 2024-01-01
    venv/bin/python manage.py opening_candle_backtest --no-store      # print only

Each rule is judged against a random-direction control, per calendar third and
on a chronological in/out-of-sample split (see marketdata/opening_candle_backtest.py).
The summary is stored in the cache for the Opening Candle page unless --no-store.
1-minute history is cached as JSON under --data-dir so re-runs do not refetch.
"""
import datetime as dt
import json
import os

from django.core.cache import cache
from django.core.management.base import BaseCommand

from marketdata import opening_candle_backtest as bt
from marketdata.opening_candles import bars_by_session
from marketdata.price_action_backtest import UPSTOX_KEYS, fetch_index_history


class Command(BaseCommand):
    help = "Opening-range backtest with control, thirds and in/out-of-sample split."

    def add_arguments(self, p):
        p.add_argument("--index", default="ALL", help="NIFTY | BANKNIFTY | SENSEX | ALL")
        p.add_argument("--start", default="2022-01-01")
        p.add_argument("--end", default="", help="YYYY-MM-DD (default: yesterday)")
        p.add_argument("--data-dir", default="/var/tmp/oc_bt", help="1-minute JSON cache directory")
        p.add_argument("--refetch", action="store_true", help="ignore the JSON cache")
        p.add_argument("--no-store", action="store_true", help="do not store the summary for the page")

    def _rows(self, idx, start, end, o):
        path = os.path.join(o["data_dir"], f"{idx}_{start}_{end}.json")
        if not o["refetch"] and os.path.exists(path):
            with open(path) as fh:
                return json.load(fh)
        self.stdout.write(f"fetching {idx} 1-minute {start} → {end} …")
        rows = sorted({r[0]: r[:5] for r in fetch_index_history(idx, start, end, pause=0.3)}.values())
        os.makedirs(o["data_dir"], exist_ok=True)
        with open(path, "w") as fh:
            json.dump(rows, fh)
        return rows

    def handle(self, *a, **o):
        start = dt.date.fromisoformat(o["start"])
        end = dt.date.fromisoformat(o["end"]) if o["end"] else dt.date.today() - dt.timedelta(days=1)
        indices = list(UPSTOX_KEYS) if o["index"].upper() == "ALL" else [o["index"].upper()]
        rules = {**bt.RULES, **bt.ROUND2_RULES, **bt.ROUND3_RULES}
        for idx in indices:
            sessions = bars_by_session(self._rows(idx, start, end, o))
            summ = bt.summarize(bt.run(sessions, rules=rules, index=idx), idx)
            exp = bt.expansion_table(sessions)
            days = sorted(sessions)
            self.stdout.write(f"\n===== {idx}  {len(days)} sessions  {days[0]} → {days[-1]}  "
                              f"cost {bt.COST_PTS.get(idx, 4)} pts/trade")
            for name, v in summ.items():
                f, sp = v["full"], v["split"]
                if not f.get("n"):
                    self.stdout.write(f"{name:14} n=0")
                    continue
                th = " ".join(f"{t['excess_r']:+.2f}" for t in v["thirds"] if t.get("excess_r") is not None)
                self.stdout.write(
                    f"{name:14} n={f['n']:4d} win {f['win_pct']:4.1f}% gross {f['gross_r']:+.3f}R "
                    f"net {f['net_r']:+.3f}R ({f['net_pts']:+.1f} pts) t={f['t_stat']} "
                    f"vs control {v['excess_r']:+.3f}R  IS {sp.get('in_sample', {}).get('net_r')} "
                    f"OOS {sp.get('out_of_sample', {}).get('net_r')}  thirds [{th}]  → {v['verdict']}")
            for part in ("all", "in_sample", "out_of_sample"):
                self.stdout.write(f"  rest-of-day range by 15M opening width ({part}): " + " | ".join(
                    f"{b['bucket']} n={b['n']} median ×{b['median_ratio']} ({b['median_rest_pts']} pts), "
                    f"bigger than usual {b['expanded_pct']}%" for b in exp.get(part, [])))
            if not o["no_store"]:
                cache.set(bt.CACHE_KEY.format(index=idx), {
                    "index": idx, "generated": dt.datetime.now().isoformat(timespec="minutes"),
                    "from": days[0].isoformat(), "to": days[-1].isoformat(), "sessions": len(days),
                    "cost_pts": bt.COST_PTS.get(idx, 4), "rules": summ, "expansion": exp,
                }, 180 * 86400)
                self.stdout.write(self.style.SUCCESS(f"stored summary for {idx}"))
