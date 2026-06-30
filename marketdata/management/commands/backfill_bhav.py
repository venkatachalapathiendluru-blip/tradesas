"""
Management command: backfill NSE F&O BHAV copies for the last N trading days.

Usage:
    .venv/bin/python manage.py backfill_bhav           # last 90 days (default)
    .venv/bin/python manage.py backfill_bhav --days 30
    .venv/bin/python manage.py backfill_bhav --days 180 --force
"""
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Backfill NSE F&O BHAV option chain data for historical backtesting"

    def add_arguments(self, parser):
        parser.add_argument(
            "--days", type=int, default=90,
            help="Number of trading days to backfill (default: 90)",
        )
        parser.add_argument(
            "--force", action="store_true",
            help="Re-download even if data already exists for that date",
        )

    def handle(self, *args, **options):
        from datetime import date, timedelta
        from marketdata.backtest_engine import download_bhav_for_date
        from marketdata.models import HistoricalOptionSnapshot

        days = options["days"]
        force = options["force"]
        self.stdout.write(f"Backfilling BHAV for last {days} trading days (force={force})...")

        total = 0
        skipped = 0
        failed = 0
        d = date.today() - timedelta(days=1)
        fetched = 0

        while fetched < days:
            if d.weekday() >= 5:
                d -= timedelta(days=1)
                continue

            if not force and HistoricalOptionSnapshot.objects.filter(date=d).exists():
                self.stdout.write(f"  {d}: already in DB — skipping")
                skipped += 1
                fetched += 1
                d -= timedelta(days=1)
                continue

            n = download_bhav_for_date(d)
            if n > 0:
                self.stdout.write(self.style.SUCCESS(f"  {d}: {n} rows inserted"))
                total += n
            else:
                self.stdout.write(self.style.WARNING(f"  {d}: 0 rows (holiday or unavailable)"))
                failed += 1

            fetched += 1
            d -= timedelta(days=1)

        self.stdout.write(
            self.style.SUCCESS(
                f"\nDone. {total} rows inserted, {skipped} dates skipped (already had data), "
                f"{failed} dates unavailable (holidays/404)."
            )
        )
