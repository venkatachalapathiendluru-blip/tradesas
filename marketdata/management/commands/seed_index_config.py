"""
Seed (or update) IndexConfig rows for all active indices.

Usage:
    .venv/bin/python manage.py seed_index_config

Safe to re-run — uses update_or_create so existing rows are updated.
Run once after first deploy, and whenever NSE changes lot sizes.
"""
from django.core.management.base import BaseCommand
from marketdata.models import IndexConfig, clear_index_config_cache


DEFAULTS = [
    {
        "index": "NIFTY",
        "lot_size": 65,
        "strike_step": 50,
        "expiry_weekday": 1,         # Tuesday
        "expiry_frequency": "weekly",
        "notes": "SEBI Oct 2024: Tuesday weekly expiry. Lot changed to 65 in 2026.",
    },
    {
        "index": "SENSEX",
        "lot_size": 20,
        "strike_step": 100,
        "expiry_weekday": 3,         # Thursday
        "expiry_frequency": "weekly",
        "notes": "BSE Thursday weekly expiry.",
    },
    {
        "index": "BANKNIFTY",
        "lot_size": 30,
        "strike_step": 100,
        "expiry_weekday": 1,         # Tuesday
        "expiry_frequency": "monthly",
        "notes": "SEBI Oct 2024: discontinued weekly, now monthly last Tuesday.",
    },
    {
        "index": "FINNIFTY",
        "lot_size": 40,
        "strike_step": 50,
        "expiry_weekday": 1,         # Tuesday
        "expiry_frequency": "monthly",
        "notes": "Monthly last Tuesday.",
    },
    {
        "index": "MIDCPNIFTY",
        "lot_size": 75,
        "strike_step": 25,
        "expiry_weekday": 1,
        "expiry_frequency": "monthly",
        "notes": "Monthly last Tuesday.",
    },
]


class Command(BaseCommand):
    help = "Seed IndexConfig table with correct lot sizes and expiry settings"

    def handle(self, *args, **options):
        created = updated = 0
        for row in DEFAULTS:
            idx = row.pop("index")
            obj, was_created = IndexConfig.objects.update_or_create(
                index=idx,
                defaults=row,
            )
            if was_created:
                created += 1
                self.stdout.write(self.style.SUCCESS(f"  CREATED  {idx}: lot={obj.lot_size}"))
            else:
                updated += 1
                self.stdout.write(f"  updated  {idx}: lot={obj.lot_size}")

        clear_index_config_cache()
        self.stdout.write(self.style.SUCCESS(
            f"\nDone — {created} created, {updated} updated. Cache cleared."
        ))
