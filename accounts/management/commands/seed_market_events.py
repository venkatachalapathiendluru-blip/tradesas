"""
Management command: python manage.py seed_market_events

Seeds the MarketEvent table with all known 2026 high-impact events.
Safe to run multiple times — uses get_or_create, so existing rows are not duplicated.
"""

from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Seed MarketEvent table with 2026 RBI / Fed / CPI / expiry dates"

    def handle(self, *args, **options):
        from accounts.market_events import seed_2026_events

        created = seed_2026_events()
        if created:
            self.stdout.write(
                self.style.SUCCESS(f"Seeded {created} new market events.")
            )
        else:
            self.stdout.write("All events already present — nothing to add.")
