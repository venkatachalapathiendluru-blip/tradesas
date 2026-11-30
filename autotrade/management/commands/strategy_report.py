"""Per-strategy / per-index report of closed AutoTrades.

    manage.py strategy_report [--days 30] [--live]

Strategy labels come from signal_tracking.engine_label_from_ref — the same
taxonomy as the positions page. Read-only.
"""
from collections import defaultdict
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from autotrade.models import AutoTrade
from autotrade.signal_tracking import engine_label_from_ref


class Command(BaseCommand):
    help = "Win rate and P&L per strategy and per index for closed trades."

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=30)
        parser.add_argument("--live", action="store_true", help="live trades instead of paper")

    def handle(self, *args, days, live, **opts):
        qs = AutoTrade.objects.filter(
            status="CLOSED",
            paper_trade=not live,
            closed_at__gte=timezone.now() - timedelta(days=days),
        )
        rows = defaultdict(lambda: [0, 0, 0.0])
        cache = {}
        for t in qs:
            ref = t.signal_ref
            if ref not in cache:
                cache[ref] = engine_label_from_ref(ref)
            pnl = float(t.net_pnl if t.net_pnl is not None else t.derived_net_pnl())
            for key in ((cache[ref], "ALL"), (cache[ref], t.index), ("ALL", t.index)):
                r = rows[key]
                r[0] += 1
                r[1] += pnl > 0
                r[2] += pnl
        self.stdout.write(f"{'LIVE' if live else 'PAPER'} closed trades, last {days}d")
        self.stdout.write(f"{'strategy':<16}{'index':<11}{'n':>4}{'win%':>6}{'net P&L':>10}")
        for (src, idx), (n, w, pnl) in sorted(rows.items()):
            self.stdout.write(f"{src:<16}{idx:<11}{n:>4}{w / n * 100:>6.0f}{pnl:>10.0f}")
        if not rows:
            self.stdout.write("no closed trades in range")
