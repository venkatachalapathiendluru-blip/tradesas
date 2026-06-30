# option_reversal/management/commands/update_reliability.py
"""
Django management command to update Prediction Reliability Index (PRI)

Usage:
    python manage.py update_reliability
    python manage.py update_reliability --index NIFTY
    python manage.py update_reliability --force
    python manage.py update_reliability --show-summary
"""

from django.core.management.base import BaseCommand
from option_reversal.reliability_engine import (
    update_reliability_all,
    get_reliability_summary,
    compute_reliability_with_details,
)
from option_reversal.models import OptionReversal


class Command(BaseCommand):
    help = "Update Prediction Reliability Index (PRI) for all signals"

    def add_arguments(self, parser):
        parser.add_argument(
            "--index",
            type=str,
            help="Filter by index (NIFTY, SENSEX)",
            choices=["NIFTY", "SENSEX"],
        )
        parser.add_argument(
            "--force",
            action="store_true",
            help="Force update all signals (not just backtested ones)",
        )
        parser.add_argument(
            "--show-summary",
            action="store_true",
            help="Show reliability summary after update",
        )
        parser.add_argument(
            "--detailed",
            action="store_true",
            help="Show detailed breakdown for recent signals",
        )

    def handle(self, *args, **options):
        index = options.get("index")
        force = options.get("force")
        show_summary = options.get("show_summary")
        show_detailed = options.get("detailed")

        self.stdout.write(
            self.style.SUCCESS("\n🔮 Prediction Reliability Index (PRI) Update\n")
        )
        self.stdout.write("=" * 60 + "\n")

        # Show configuration
        if index:
            self.stdout.write(f"📊 Index: {index}")
        else:
            self.stdout.write("📊 Index: All")

        if force:
            self.stdout.write(f"⚡ Mode: Force (all signals)")
        else:
            self.stdout.write(f"⚙️  Mode: Backtested signals only")

        self.stdout.write("\n🔄 Updating reliability scores...\n")

        # Run update
        count = update_reliability_all(index=index, force=force)

        # Show results
        self.stdout.write(self.style.SUCCESS(f"\n✅ Updated PRI for {count} signals\n"))

        # Show detailed breakdown for recent signals
        if show_detailed:
            self.stdout.write("\n" + "=" * 60)
            self.stdout.write(
                self.style.SUCCESS("📋 DETAILED PRI BREAKDOWN (Recent 5 Signals)")
            )
            self.stdout.write("=" * 60 + "\n")

            query = OptionReversal.objects.filter(
                prediction_reliability__isnull=False
            ).order_by("-reversal_date")[:5]

            for signal in query:
                details = compute_reliability_with_details(signal)

                self.stdout.write(
                    f"\n{signal.index} - {signal.option_signal} ({signal.reversal_date})"
                )
                self.stdout.write(f"Strike: {signal.otm_strike or signal.atm_strike}")
                self.stdout.write(
                    self.style.SUCCESS(f"PRI Score: {details['pri']} / 100")
                )

                self.stdout.write(f"\nComponents:")
                self.stdout.write(
                    f"  • Confidence ({int(details['confidence_score'])}%): "
                    f"+{details['confidence_contribution']:.1f}"
                )
                self.stdout.write(
                    f"  • Historical ({details['historical_success']:.1f}%): "
                    f"+{details['historical_contribution']:.1f}"
                )
                self.stdout.write(
                    f"  • Risk Factor ({details['drawdown_risk_factor']:.2f}): "
                    f"+{details['drawdown_contribution']:.1f}"
                )
                self.stdout.write("-" * 40)

        # Show summary
        if show_summary or show_detailed:
            self.stdout.write("\n" + "=" * 60)
            self.stdout.write(self.style.SUCCESS("📊 RELIABILITY SUMMARY"))
            self.stdout.write("=" * 60 + "\n")

            summary = get_reliability_summary(index=index, days=30)

            if summary["total_signals"] == 0:
                self.stdout.write(
                    self.style.WARNING("No signals with reliability scores found")
                )
                return

            self.stdout.write(f"Total Signals: {summary['total_signals']}")
            self.stdout.write(
                self.style.SUCCESS(
                    f"Average Reliability: {summary['avg_reliability']}%"
                )
            )
            self.stdout.write(f"Median Reliability: {summary['median_reliability']}%\n")

            # Best signal
            if summary["best_signal"]:
                best = summary["best_signal"]
                self.stdout.write(
                    self.style.SUCCESS(
                        f"🌟 Best Signal: {best['index']} {best['type']} "
                        f"(Strike: {best['strike']}, PRI: {best['pri']})"
                    )
                )

            # By signal type
            ce = summary["by_signal_type"]["buy_ce"]
            pe = summary["by_signal_type"]["buy_pe"]
            best_type = summary["by_signal_type"]["best_performing"]

            self.stdout.write(f"\nBy Signal Type:")
            self.stdout.write(
                f"  • BUY_CE: {ce['count']} signals, Avg PRI: {ce['avg_pri']}%"
            )
            self.stdout.write(
                f"  • BUY_PE: {pe['count']} signals, Avg PRI: {pe['avg_pri']}%"
            )
            self.stdout.write(f"  ✅ Best Performing: {best_type}")

            # Distribution
            dist = summary["distribution"]
            qual_pct = summary["quality_percentage"]

            self.stdout.write(f"\nQuality Distribution:")
            self.stdout.write(
                self.style.SUCCESS(
                    f"  🌟 Excellent (80+):  {dist['excellent']} ({qual_pct['excellent']}%)"
                )
            )
            self.stdout.write(
                f"  ✅ Good (60-80):     {dist['good']} ({qual_pct['good']}%)"
            )
            self.stdout.write(
                self.style.WARNING(
                    f"  👍 Fair (40-60):     {dist['fair']} ({qual_pct['fair']}%)"
                )
            )
            self.stdout.write(
                self.style.ERROR(
                    f"  ⚠️  Poor (<40):       {dist['poor']} ({qual_pct['poor']}%)"
                )
            )

        self.stdout.write("\n" + "=" * 60)
        self.stdout.write(self.style.SUCCESS("✅ Update Complete!\n"))
