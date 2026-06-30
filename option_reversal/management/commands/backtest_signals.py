# option_reversal/management/commands/backtest_signals.py
"""
Django management command to backtest option reversal signals

Usage:
    python manage.py backtest_signals --index NIFTY --days 30
    python manage.py backtest_signals --all
    python manage.py backtest_signals --pending-only
"""

from django.core.management.base import BaseCommand
from datetime import date, timedelta
from option_reversal.models import OptionReversal
from option_reversal.backtest_engine import (
    BacktestEngine,
    calculate_predicted_success_rate,
)


class Command(BaseCommand):
    help = "Backtest option reversal signals against historical data"

    def add_arguments(self, parser):
        parser.add_argument(
            "--index",
            type=str,
            help="Index to backtest (NIFTY, SENSEX)",
            choices=["NIFTY", "SENSEX"],
        )
        parser.add_argument(
            "--days",
            type=int,
            default=30,
            help="Number of days to look back (default: 30)",
        )
        parser.add_argument(
            "--all",
            action="store_true",
            help="Backtest all signals regardless of status",
        )
        parser.add_argument(
            "--pending-only",
            action="store_true",
            help="Only backtest signals with PENDING status",
        )
        parser.add_argument(
            "--lookback-days",
            type=int,
            default=10,
            help="Days to look forward from signal date for price movement (default: 10)",
        )

    def handle(self, *args, **options):
        index = options.get("index")
        days_back = options.get("days")
        backtest_all = options.get("all")
        pending_only = options.get("pending_only")
        lookback_days = options.get("lookback_days")

        self.stdout.write(self.style.SUCCESS("\n🔍 Starting Backtest Engine...\n"))

        # Build query
        query = OptionReversal.objects.all()

        # Filter by index
        if index:
            query = query.filter(index=index)
            self.stdout.write(f"📊 Index: {index}")

        # Filter by date range
        if not backtest_all:
            cutoff_date = date.today() - timedelta(days=days_back)
            query = query.filter(reversal_date__gte=cutoff_date)
            self.stdout.write(
                f"📅 Date Range: Last {days_back} days (from {cutoff_date})"
            )

        # Filter by backtest status
        if pending_only:
            query = query.filter(backtest_status="PENDING")
            self.stdout.write(f"⏳ Status: PENDING only")

        # Order by date
        query = query.order_by("-reversal_date")

        total_signals = query.count()
        self.stdout.write(f"🎯 Total Signals to Backtest: {total_signals}\n")

        if total_signals == 0:
            self.stdout.write(self.style.WARNING("No signals found matching criteria"))
            return

        # Initialize backtest engine
        engine = BacktestEngine(lookback_days=lookback_days)

        # Run batch backtest
        self.stdout.write(self.style.SUCCESS("⚙️ Running Backtest...\n"))

        summary = engine.batch_backtest(query)

        # Display results
        self.stdout.write(self.style.SUCCESS("\n" + "=" * 60))
        self.stdout.write(self.style.SUCCESS("📊 BACKTEST RESULTS"))
        self.stdout.write(self.style.SUCCESS("=" * 60 + "\n"))

        self.stdout.write(f"Total Signals Processed: {summary['total']}")
        self.stdout.write(
            self.style.SUCCESS(f"✅ PASS (Target Hit): {summary['pass']}")
        )
        self.stdout.write(
            self.style.ERROR(f"❌ FAIL (Stop Loss Hit): {summary['fail']}")
        )
        self.stdout.write(
            self.style.WARNING(f"⚪ HOLD (No Clear Outcome): {summary['hold']}")
        )
        self.stdout.write(f"⏰ EXPIRED (No Hit Before Expiry): {summary['expired']}")
        self.stdout.write(f"📉 NO DATA (Insufficient Data): {summary['no_data']}")

        self.stdout.write(
            self.style.SUCCESS(f"\n🎯 Success Ratio: {summary['success_ratio']}%")
        )
        self.stdout.write(f"📈 Resolution Rate: {summary['resolution_rate']}%\n")

        # Update predicted success rates for all signals
        self.stdout.write(
            self.style.SUCCESS("\n🔮 Calculating Predicted Success Rates...\n")
        )
        self._update_predicted_rates(index)

        self.stdout.write(self.style.SUCCESS("\n✅ Backtest Complete!\n"))

    def _update_predicted_rates(self, index=None):
        """Update predicted success rates for all signals"""
        query = OptionReversal.objects.filter(backtest_status="COMPLETED")

        if index:
            query = query.filter(index=index)

        updated_count = 0
        for reversal in query:
            predicted_rate = calculate_predicted_success_rate(reversal)
            if predicted_rate:
                reversal.predicted_success_rate = predicted_rate
                reversal.save(update_fields=["predicted_success_rate"])
                updated_count += 1

        self.stdout.write(f"Updated predicted rates for {updated_count} signals")
