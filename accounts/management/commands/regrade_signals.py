"""Regrade past signals the way the algo traded them (accounts.signal_grading).

  manage.py regrade_signals            # dry run: show what would change
  manage.py regrade_signals --apply    # write; the old outcome stays in the note

Signals with a closed trade take the trade's result. PENDING signals whose exit
time has passed are replayed on recorded 5-min prices; those without price data
are listed as not gradeable and left PENDING.
"""
import datetime as dt

from django.core.management.base import BaseCommand
from django.utils import timezone


class Command(BaseCommand):
    help = "Regrade signals on their trade result / recorded prices"

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=30)
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **opts):
        from accounts.models import TradeSignal
        from accounts.signal_grading import (
            NOTE_TRADE, apply_grade, grade_from_path, grade_from_trade, linked_trade,
        )

        since = timezone.now() - dt.timedelta(days=opts["days"])
        changed = ungradeable = 0
        for sig in TradeSignal.objects.filter(generated_at__gte=since, direction__in=["CE", "PE"]).order_by("id"):
            grade = None
            tr = linked_trade(sig)
            if tr is not None and not (sig.resolution_note or "").startswith(NOTE_TRADE):
                grade = grade_from_trade(sig, tr)
            elif sig.outcome == "PENDING":
                grade = grade_from_path(sig)
                if grade is None and timezone.now() - sig.generated_at > dt.timedelta(days=1) \
                        and sig.strategy_source != "NIGHTPLAN":
                    ungradeable += 1
                    self.stdout.write(f"  #{sig.id} {sig.strategy_source} {sig.index} {sig.strike}{sig.direction}: "
                                      "no trade and no recorded prices — left PENDING (shown as Not graded)")
            if not grade or (grade["outcome"] == sig.outcome and grade["pnl_pct"] == sig.pnl_pct):
                continue
            changed += 1
            self.stdout.write(f"  #{sig.id} {sig.strategy_source:10s} {sig.index:9s} {sig.strike}{sig.direction} "
                              f"{sig.outcome:8s} {sig.pnl_pct!s:>6} → {grade['outcome']:8s} {grade['pnl_pct']:>6}  {grade['note']}")
            if opts["apply"]:
                apply_grade(sig, grade)
        verb = "Regraded" if opts["apply"] else "Would regrade"
        self.stdout.write(self.style.SUCCESS(f"{verb} {changed} signal(s); {ungradeable} not gradeable."))
