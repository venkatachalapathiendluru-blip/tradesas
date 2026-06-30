# option_reversal/management/commands/update_live_reliability.py
"""
Django management command for live PRI updates

Usage:
    python manage.py update_live_reliability
    python manage.py update_live_reliability --index NIFTY
    python manage.py update_live_reliability --days 3
    python manage.py update_live_reliability --show-trends

Schedule with cron:
    */5 * * * * cd /path/to/project && python manage.py update_live_reliability
"""

from django.core.management.base import BaseCommand
from django.utils import timezone
from option_reversal.live_reliability_engine import (
    update_live_reliability_all,
    get_reliability_trends,
)


class Command(BaseCommand):
    help = "Update live Prediction Reliability Index (PRI) for active signals"

    def add_arguments(self, parser):
        parser.add_argument(
            "--index",
            type=str,
            help="Filter by index (NIFTY, SENSEX)",
            choices=["NIFTY", "SENSEX"],
        )
        parser.add_argument(
            "--days",
            type=int,
            default=7,
            help="Update signals from last N days (default: 7)",
        )
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="Calculate but do not save to database",
        )
        parser.add_argument(
            "--show-trends",
            action="store_true",
            help="Show reliability trends after update",
        )
        parser.add_argument(
            "--verbose", action="store_true", help="Show detailed output"
        )

    def handle(self, *args, **options):
        index = options.get("index")
        days = options.get("days")
        dry_run = options.get("dry_run")
        show_trends = options.get("show_trends")
        verbose = options.get("verbose")

        # Header
        self.stdout.write(self.style.SUCCESS("\n⚡ Live Adaptive Reliability Engine\n"))
        self.stdout.write("=" * 60 + "\n")

        # Show configuration
        current_time = timezone.now().strftime("%Y-%m-%d %H:%M:%S")
        self.stdout.write(f"🕐 Time: {current_time}")

        if index:
            self.stdout.write(f"📊 Index: {index}")
        else:
            self.stdout.write(f"📊 Index: All")

        self.stdout.write(f"📅 Looking back: {days} days")

        if dry_run:
            self.stdout.write(
                self.style.WARNING("🔍 DRY RUN MODE (no changes will be saved)")
            )

        self.stdout.write("\n🔄 Updating live PRI scores...\n")

        # Run update
        try:
            stats = update_live_reliability_all(
                index=index, max_age_days=days, save_to_db=not dry_run
            )

            # Show results
            self.stdout.write("=" * 60)
            self.stdout.write(self.style.SUCCESS("✅ UPDATE COMPLETE"))
            self.stdout.write("=" * 60 + "\n")

            # Statistics
            self.stdout.write(f"Total Signals: {stats['total_signals']}")
            self.stdout.write(self.style.SUCCESS(f"✅ Updated: {stats['updated']}"))

            if stats["skipped"] > 0:
                self.stdout.write(
                    self.style.WARNING(
                        f"⏭️  Skipped: {stats['skipped']} (no market data)"
                    )
                )

            if stats["errors"] > 0:
                self.stdout.write(self.style.ERROR(f"❌ Errors: {stats['errors']}"))

            # Data sources
            if verbose:
                self.stdout.write(f"\n📡 Data Sources:")
                self.stdout.write(f"  • Live API: {stats['data_sources']['LIVE']}")
                self.stdout.write(
                    f"  • Theoretical: {stats['data_sources']['THEORETICAL']}"
                )
                self.stdout.write(f"  • No Data: {stats['data_sources']['NONE']}")

            # PRI trends
            self.stdout.write(f"\n📈 PRI Movement:")
            self.stdout.write(
                self.style.SUCCESS(f"  ↗️  Rising: {stats['pri_rising']}")
            )
            self.stdout.write(
                self.style.ERROR(f"  ↘️  Declining: {stats['pri_declining']}")
            )
            self.stdout.write(f"  ➡️  Stable: {stats['pri_stable']}")

            # Average change
            if stats["avg_pri_before"] > 0 and stats["avg_pri_after"] > 0:
                pri_delta = stats["avg_pri_after"] - stats["avg_pri_before"]
                self.stdout.write(f"\n💹 Average PRI:")
                self.stdout.write(f"  Before: {stats['avg_pri_before']:.2f}")
                self.stdout.write(f"  After:  {stats['avg_pri_after']:.2f}")

                if pri_delta > 0:
                    self.stdout.write(
                        self.style.SUCCESS(f"  Change: +{pri_delta:.2f} 📈")
                    )
                elif pri_delta < 0:
                    self.stdout.write(self.style.ERROR(f"  Change: {pri_delta:.2f} 📉"))
                else:
                    self.stdout.write(f"  Change: {pri_delta:.2f} ➡️")

            # Show trends if requested
            if show_trends:
                self.stdout.write("\n" + "=" * 60)
                self.stdout.write(
                    self.style.SUCCESS("📊 RELIABILITY TRENDS (Last 24 Hours)")
                )
                self.stdout.write("=" * 60 + "\n")

                trends = get_reliability_trends(index=index, hours_back=24)

                if trends["total_snapshots"] == 0:
                    self.stdout.write(
                        self.style.WARNING("No historical snapshots found")
                    )
                else:
                    self.stdout.write(f"Total Snapshots: {trends['total_snapshots']}")
                    self.stdout.write(f"Unique Signals: {trends['unique_signals']}")
                    self.stdout.write(f"Average PRI: {trends['avg_pri']:.2f}")

                    if trends["avg_pri_change"] != 0:
                        change_icon = "📈" if trends["avg_pri_change"] > 0 else "📉"
                        self.stdout.write(
                            f"Avg PRI Change: {trends['avg_pri_change']:+.2f} {change_icon}"
                        )

                    self.stdout.write(f"\nTrend Distribution:")
                    self.stdout.write(
                        self.style.SUCCESS(
                            f"  ↗️  Rising: {trends['rising_count']} ({trends['rising_pct']}%)"
                        )
                    )
                    self.stdout.write(
                        self.style.ERROR(
                            f"  ↘️  Declining: {trends['declining_count']} ({trends['declining_pct']}%)"
                        )
                    )
                    self.stdout.write(
                        f"  ➡️  Stable: {trends['stable_count']} ({trends['stable_pct']}%)"
                    )

                    # Market sentiment
                    if trends["rising_pct"] > 60:
                        sentiment = "🟢 Bullish - Most signals gaining reliability"
                    elif trends["declining_pct"] > 60:
                        sentiment = "🔴 Bearish - Most signals losing reliability"
                    else:
                        sentiment = "🟡 Mixed - Market in transition"

                    self.stdout.write(f"\n💭 Market Sentiment: {sentiment}")

            # Footer
            self.stdout.write("\n" + "=" * 60)

            if dry_run:
                self.stdout.write(
                    self.style.WARNING("⚠️  DRY RUN: No changes were saved to database")
                )
            else:
                self.stdout.write(
                    self.style.SUCCESS(
                        "✅ Live PRI update complete! History snapshots saved."
                    )
                )

            self.stdout.write("=" * 60 + "\n")

        except Exception as e:
            self.stdout.write(self.style.ERROR(f"\n❌ ERROR: {str(e)}\n"))
            raise
