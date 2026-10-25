"""Replay real past signals with different exit rules (backtesting/signal_replay.py).

  manage.py replay_signals --days 30                    # compare all presets
  manage.py replay_signals --preset current --trades    # one preset, per-trade rows
  manage.py replay_signals --engine TREND --sl 15 --trail 10 --exit 14:00
  manage.py replay_signals --loss-cooldown 30           # should LOSS_COOLDOWN_MODE be "on"?
  manage.py replay_signals --filters                    # entry filters (official, after 09:55, PE only…)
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
        p.add_argument("--filters", action="store_true",
                       help="compare entry filters on the same replayed signals (sr.FILTERS)")
        p.add_argument("--loss-cooldown", type=int, metavar="MIN",
                       help="split trades the cross-engine loss pause would have refused")

    def _line(self, name, o):
        if not o.get("n"):
            return f"{name:20s} no replayable signals"
        return (f"{name:20s} n={o['n']:3d}  win {o['win_rate']:5.1f}%  net ₹{o['net_rs']:>8,}  avg ₹{o['avg_rs']:>6,}"
                f"  PF {o['pf'] if o['pf'] is not None else '∞'}  maxDD ₹{o['max_dd_rs']:,}  charges ₹{o['charges_rs']:,}")

    def _verdict(self, rb):
        if not rb:
            return ""
        why = "; ".join(rb.get("reasons") or [])
        return rb["verdict"] + (f" — {why}" if why else f" (t={rb.get('t_stat')}, {rb.get('sessions')} sessions)")

    def handle(self, *a, **o):
        custom = {k: v for k, v in {"max_sl_pct": o["sl"], "trail_pct": o["trail"],
                                    "protect_at_pct": o["protect"]}.items() if v is not None}
        if o["no_half"]:
            custom["half_at_t1"] = False
        if o["exit"]:
            custom["exit_time"] = dt.datetime.strptime(o["exit"], "%H:%M").time()
        self.stdout.write(f"Replay of real signals, last {o['days']} days · 5-min marks (approximate) · "
                          "fills at bid/ask · stops slip 1% · charges per lot\n")
        if o["loss_cooldown"]:
            return self._loss_cooldown(o)
        if o["filters"]:
            for row in sr.compare_filters(o["days"], o["engine"]):
                self.stdout.write(self._line(row["filter"], row["overall"]) + "  "
                                  + ("▲ beats all  " if row["beats_all"] else "") + self._verdict(row["robust"]))
            self.stdout.write("\nSame signals, current exits; a filter only drops signals. Make a filter a live rule"
                              " only when it is PROVEN and beats all_signals.")
            return
        if not custom and not o["preset"]:
            for row in sr.compare(o["days"], o["engine"]):
                self.stdout.write(self._line(row["preset"], row["overall"]) + "  " + self._verdict(row.get("robust")))
            self.stdout.write("\nPresets replay the same signals; exit_13 skips signals after 13:00."
                              "\nPROVEN = positive in both halves of the period, t ≥ 2, ≥ 60 trades, ≥ 40 sessions."
                              " Change live exits only for a PROVEN preset that beats 'current'.")
            return
        rules = sr.custom(o["preset"] or "current", **custom) if custom else sr.PRESETS[o["preset"]]
        res = sr.run(o["days"], o["engine"], rules)
        self.stdout.write(f"rules: {res['rules']}\nsignals {res['signals']}, replayed {res['overall'].get('n', 0)}, "
                          f"skipped {res['skipped']} (no recorded path)\n")
        self.stdout.write(self._line("ALL", res["overall"]))
        rb = res.get("robust") or {}
        self.stdout.write(f"robustness: {self._verdict(rb)}")
        if rb.get("first_half"):
            self.stdout.write(self._line(f"  < {rb['split']}", rb["first_half"]))
            self.stdout.write(self._line(f"  ≥ {rb['split']}", rb["second_half"]))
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

    def _loss_cooldown(self, o):
        m = o["loss_cooldown"]
        res = sr.run(o["days"], o["engine"], sr.PRESETS[o["preset"] or "current"], per_contract=False)
        self.stdout.write(f"Cross-engine pause of {m} min after a loss on the same index+side "
                          "(LOSS_COOLDOWN_MODE); re-entries on the same contract count as trades\n")
        for title, rows, unit in (("A. Replayed on recorded premiums (₹ per lot, after charges)", res["trades"], "₹"),
                                  ("B. Graded signal outcomes (P&L %, every resolved signal)",
                                   sr.graded_rows(o["days"], o["engine"]), "%")):
            kept, paused = sr.loss_cooldown_split(rows, m)
            self.stdout.write(title)
            if unit == "₹":
                self.stdout.write(self._line("  kept", sr.summarise(kept)))
                self.stdout.write(self._line("  paused", sr.summarise(paused)))
            else:
                for name, grp in (("kept", kept), ("paused", paused)):
                    tot = sum(t["pnl_pct"] for t in grp)
                    wins = sum(t["pnl_pct"] > 0 for t in grp)
                    self.stdout.write(f"  {name:12s} n={len(grp):3d}  win {wins / len(grp) * 100 if grp else 0:5.1f}%"
                                      f"  sum {tot:+.1f}%  avg {tot / len(grp) if grp else 0:+.2f}%")
            rb = sr.robustness([dict(t, net_rs=-t["net_rs"]) for t in paused])
            self.stdout.write(f"  pausing helps: {self._verdict(rb)}\n")
            if o["trades"]:
                for t in paused:
                    self.stdout.write(f"  paused {t['at']} {t['engine']:10s} {t['index']:9s} {t['contract']:8s} "
                                      f"{t['exit_reason']:8s} {unit}{t['net_rs']:+,.1f}")
                self.stdout.write("")
        self.stdout.write("Switch LOSS_COOLDOWN_MODE=on only when this says PROVEN "
                          "(paused trades lose in both halves, t ≥ 2, ≥ 60 trades, ≥ 40 sessions).")
