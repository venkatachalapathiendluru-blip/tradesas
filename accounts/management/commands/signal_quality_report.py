"""manage.py signal_quality_report [--days 30] [--save]  — see accounts/signal_quality_report.py"""
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Read-only report: which signals/engines/hours win, trade exits, stop-cap check, direction accuracy"

    def add_arguments(self, parser):
        parser.add_argument("--days", type=int, default=30)
        parser.add_argument("--save", action="store_true", help="also write logs/signal_quality/<date>.md")

    def handle(self, *args, **opts):
        from accounts.signal_quality_report import build_report, save_report

        if opts["save"]:
            self.stdout.write(self.style.SUCCESS(f"Saved {save_report(opts['days'])}"))
        else:
            self.stdout.write(build_report(opts["days"]))
