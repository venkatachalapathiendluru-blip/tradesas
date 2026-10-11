"""Replay real past signals with different exit rules (backtesting/signal_replay.py).

  manage.py replay_signals --days 30                    # compare all presets
  manage.py replay_signals --preset current --trades    # one preset, per-trade rows
  manage.py replay_signals --engine TREND --sl 15 --trail 10 --exit 14:00
"""
import datetime as dt

from django.core.management.base import BaseCommand

from backtesting import signal_replay as sr


class Command(BaseCommand):
    help = "Replay recorded signals on 5-min recorded premiums with configurable exit rules"

    def add_arguments(self, p):
        p.add_argument("--days", type=int, default=30)
        p.add_argument("--engine", action="append", help="engine filter (repeatable)")
        p.add_argument("--preset", choices=list(sr.PRESETS))
        p.add_argument("--sl", type=float, help="max stop %% (stop cap)")
        p.add_argument("--trail", type=float)
        p.add_argument("--protect", type=float)
        p.add_argument("--no-half", action="store_true")
        p.add_argument("--exit", help="HH:MM exit time")
        p.add_argument("--trades", action="store_true", help="print each replayed trade")

    def _line(self, name, o):
        if not o.get("n"):
            return f"{name:14s} no replayable signals"
        return (f"{name:14s} n={o['n']:3d}  win {o['win_rate']:5.1f}%  net ₹{o['net_rs']:>8,}  avg ₹{o['avg_rs']:>6,}"
                f"  PF {o['pf'] if o['pf'] is not None else '∞'}  maxDD ₹{o['max_dd_rs']:,}  charges ₹{o['charges_rs']:,}")

    def handle(self, *a, **o):
        custom = {k: v for k, v in {"max_sl_pct": o["sl"], "trail_pct": o["trail"],
                                    "protect_at_pct": o["protect"]}.items() if v is not None}
        if o["no_half"]:
            custom["half_at_t1"] = False
        if o["exit"]:
            custom["exit_time"] = dt.datetime.strptime(o["exit"], "%H:%M").time()
        self.stdout.write(f"Replay of real signals, last {o['days']} days · 5-min marks (approximate) · "
                          "fills at bid/ask · stops slip 1% · charges per lot\n")
        if not custom and not o["preset"]:
            for row in sr.compare(o["days"], o["engine"]):
                self.stdout.write(self._line(row["preset"], row["overall"]))
            self.stdout.write("\nPresets replay the same signals; exit_13 skips signals after 13:00.")
            return
        rules = sr.custom(o["preset"] or "current", **custom) if custom else sr.PRESETS[o["preset"]]
        res = sr.run(o["days"], o["engine"], rules)
        self.stdout.write(f"rules: {res['rules']}\nsignals {res['signals']}, replayed {res['overall'].get('n', 0)}, "
                          f"skipped {res['skipped']} (no recorded path)\n")
        self.stdout.write(self._line("ALL", res["overall"]))
        for k, v in res["by_engine"].items():
            self.stdout.write(self._line(k, v))
        self.stdout.write("")
        for h, v in res["by_hour"].items():
            self.stdout.write(self._line(f"{h:02d}:00", v))
        if o["trades"]:
            self.stdout.write("")
            for t in res["trades"]:
                self.stdout.write(f"{t['at']} {t['engine']:10s} {t['index']:9s} {t['contract']:8s} "
                                  f"in {t['entry']:7.2f} out {t['exit_avg']:7.2f} {t['exit_reason']:8s} "
                                  f"{t['exit_at']}  net ₹{t['net_rs']:>8,.0f}")
