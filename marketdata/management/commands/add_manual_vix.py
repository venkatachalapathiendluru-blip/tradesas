# marketdata/management/commands/add_manual_vix.py
"""
Manually add VIX data when NSE API is not accessible
Usage: python manage.py add_manual_vix --vix=15.50
"""

from django.core.management.base import BaseCommand
from decimal import Decimal
from datetime import date
from marketdata.models_indicators import VIXIndicator


class Command(BaseCommand):
    help = "Manually add India VIX data"

    def add_arguments(self, parser):
        parser.add_argument(
            "--vix", type=float, required=True, help="Current VIX value (e.g., 15.50)"
        )
        parser.add_argument(
            "--date", type=str, help="Date in YYYY-MM-DD format (default: today)"
        )

    def handle(self, *args, **options):
        vix_value = options["vix"]
        target_date = options.get("date")

        if target_date:
            from datetime import datetime

            target_date = datetime.strptime(target_date, "%Y-%m-%d").date()
        else:
            target_date = date.today()

        # Get previous VIX for comparison
        prev_vix = (
            VIXIndicator.objects.filter(date__lt=target_date).order_by("-date").first()
        )

        if prev_vix:
            vix_change = vix_value - float(prev_vix.vix_value)
            vix_change_percent = (vix_change / float(prev_vix.vix_value)) * 100
        else:
            vix_change = 0
            vix_change_percent = 0

        # Determine trend
        if vix_change_percent > 2:
            trend = "RISING"
        elif vix_change_percent < -2:
            trend = "FALLING"
        else:
            trend = "STABLE"

        # Determine state
        if vix_value < 15:
            vix_state = "LOW"
        elif vix_value < 20:
            vix_state = "MEDIUM"
        elif vix_value < 30:
            vix_state = "HIGH"
        else:
            vix_state = "EXTREME"

        # Safe for buying
        safe_for_buying = trend in ["RISING", "STABLE"] and vix_state in [
            "MEDIUM",
            "HIGH",
        ]

        # Create VIX entry
        vix_obj, created = VIXIndicator.objects.update_or_create(
            date=target_date,
            defaults={
                "vix_value": Decimal(str(vix_value)),
                "vix_change": Decimal(str(vix_change)),
                "vix_change_percent": Decimal(str(vix_change_percent)),
                "vix_5day_avg": Decimal(str(vix_value)),  # Approximate
                "vix_20day_avg": Decimal(str(vix_value)),  # Approximate
                "vix_52week_high": Decimal(str(vix_value * 1.5)),  # Approximate
                "vix_52week_low": Decimal(str(vix_value * 0.7)),  # Approximate
                "vix_percentile": Decimal("50.00"),
                "trend": trend,
                "trend_strength": int(abs(vix_change_percent * 10)),
                "vix_state": vix_state,
                "safe_for_buying": safe_for_buying,
                "alert_message": "",
            },
        )

        action = "Created" if created else "Updated"
        self.stdout.write(self.style.SUCCESS(f"\n✅ {action} VIX Entry"))
        self.stdout.write(f"Date: {target_date}")
        self.stdout.write(f"VIX Value: {vix_value}")
        self.stdout.write(f"Change: {vix_change:+.2f} ({vix_change_percent:+.2f}%)")
        self.stdout.write(f"Trend: {trend}")
        self.stdout.write(f"State: {vix_state}")
        self.stdout.write(f"Safe for Buying: {safe_for_buying}")
        self.stdout.write(
            "\nNow run: python manage.py update_safety_indicators --index=NIFTY"
        )
