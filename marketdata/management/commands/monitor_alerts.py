from django.core.management.base import BaseCommand
from marketdata.alert_engine import monitor_alerts


class Command(BaseCommand):
    help = "Run alert monitoring once (checks open alerts, trails SL, closes expired)"

    def handle(self, *args, **options):
        monitor_alerts()
        self.stdout.write(self.style.SUCCESS("Alert monitoring complete"))
