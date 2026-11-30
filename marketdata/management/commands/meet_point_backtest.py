"""Backtest the CE–PE Meeting Point rules on captured 1-minute option quotes.

    venv/bin/python manage.py meet_point_backtest              # all indices, all 4 variants
    venv/bin/python manage.py meet_point_backtest --index NIFTY --trades
    venv/bin/python manage.py meet_point_backtest --no-store   # print only

Variants (20 Oct 2026): "live" = meet_point.LIVE_RULES (the page's rules),
the published rules, and a friend's variants (stop to the level hit; moving
strike = first strike whose CE and PE meet).
Each is compared with the other leg bought at the same minute (control) and
gets the signal_replay robustness verdict. The page shows the live rules'
trade history plus this comparison; nothing switches automatically.
"""
import datetime as dt

from django.core.cache import cache
from django.core.management.base import BaseCommand
from django.utils import timezone

from backtesting.signal_replay import robustness, summarise
from marketdata import meet_point_backtest as bt

CACHE_KEY = "meet_point:backtest:v1"
ALL3 = ("NIFTY", "SENSEX", "BANKNIFTY")
# name → (label, indices, run_index options). "live" = meet_point.LIVE_RULES.
VARIANTS = {
    "live": ("Live rules v2 — NIFTY+SENSEX, close entry ≤10:00, stop to each target", ("NIFTY", "SENSEX"),
             {"trail": "hit", "confirm": "close", "last_entry": dt.time(10, 0), "guard": True}),
    "published": ("Published rules — all 3, touch entry ≤13:30, cost+5% → T1", ALL3, {"trail": "prev"}),
    "fixed/hit": ("Published + friend's trail (stop to level hit)", ALL3, {"trail": "hit"}),
    "dynamic/prev": ("Friend's moving strike", ALL3, {"strike_mode": "dynamic", "trail": "prev"}),
    "dynamic/hit": ("Friend's moving strike + trail", ALL3, {"strike_mode": "dynamic", "trail": "hit"}),
}
DEFAULT = "live"

def _points(rows):
    return round(sum(r.get("points") or 0 for r in rows), 2)


class Command(BaseCommand):
    help = "CE–PE Meeting Point backtest (4 rule variants) on traps.OrderFlowBar with opposite-leg control."

    def add_arguments(self, p):
        p.add_argument("--index", default="ALL", help="NIFTY | BANKNIFTY | SENSEX | ALL")
        p.add_argument("--trades", action="store_true", help="print every trade of each variant")
        p.add_argument("--no-store", action="store_true", help="do not store the summary for the page")

    def handle(self, *a, **o):
        only = None if o["index"].upper() == "ALL" else o["index"].upper()
        variants, default_runs = {}, {}
        for name, (label, idxs, kw) in VARIANTS.items():
            all_t, all_c, per = [], [], {}
            for idx in idxs:
                if only and idx != only:
                    continue
                r = bt.run_index(idx, **kw)
                all_t += r["trades"]
                all_c += r["controls"]
                per[idx] = r
                if name == DEFAULT:
                    default_runs[idx] = r
            rb = robustness(all_t)
            s = summarise(all_t)
            variants[name] = {"label": label, "meet": s, "control": summarise(all_c), "points": _points(all_t),
                              "verdict": rb["verdict"], "reasons": rb["reasons"], "sessions": rb.get("sessions", 0),
                              "trades": sorted(all_t, key=lambda t: (t["date"], t["entry_at"]), reverse=True)}
            self.stdout.write(self.style.MIGRATE_HEADING(f"\n{name}: {label}"))
            self.stdout.write(f"  trades {s.get('n', 0)}  win {s.get('win_rate', '—')}%  points {_points(all_t):+}"
                              f"  net ₹{s.get('net_rs', 0):,}  | other leg ₹{summarise(all_c).get('net_rs', 0):,}"
                              f"  | {rb['verdict']}")
            for idx, r in per.items():
                si = summarise(r["trades"])
                self.stdout.write(f"    {idx:9} trades {si.get('n', 0):2}  win {si.get('win_rate', '—')}%"
                                  f"  points {_points(r['trades']):+}  net ₹{si.get('net_rs', 0):,}  states {r['states']}")
            if o["trades"]:
                for t in variants[name]["trades"]:
                    self.stdout.write(f"      {t['date']} {t['index']:7} {t['side']} {t.get('strike', '')} "
                                      f"{t['entry_at']}→{t['exit_at']} {t['entry']}→{t['exit']} "
                                      f"{t['points']:+} pts ₹{t['net_rs']:+,.0f} {t['reason']}")

        per_index = {}
        for idx, r in default_runs.items():
            rb = robustness(r["trades"])
            per_index[idx] = {"meet": summarise(r["trades"]), "control": summarise(r["controls"]),
                              "points": _points(r["trades"]), "verdict": rb["verdict"], "reasons": rb["reasons"],
                              "sessions": rb.get("sessions", 0), "states": r["states"],
                              "skipped": len(r["skipped"]), "lot": r["lot"]}
        d = variants[DEFAULT]
        summary = {"generated_at": timezone.now().isoformat(), "per_index": per_index,
                   "all": {k: d[k] for k in ("meet", "control", "points", "verdict", "reasons", "sessions")},
                   "trades": d["trades"],
                   "variants": {k: {x: v[x] for x in ("label", "meet", "control", "points", "verdict", "reasons",
                                                       "sessions")} for k, v in variants.items()}}
        if not o["no_store"]:
            cache.set(CACHE_KEY, summary, 30 * 86400)
            self.stdout.write("stored for the Meeting Point page")
