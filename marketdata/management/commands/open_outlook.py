"""Open-outlook track record (marketdata/open_outlook_log.py).

  manage.py open_outlook backfill --from 2026-09-30   # rebuild + grade past sessions
  manage.py open_outlook grade                        # grade waiting sessions now
  manage.py open_outlook stats                        # hit rates per index
"""
import datetime as dt

from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Backfill, grade or summarise the News page's pre-open calls"

    def add_arguments(self, parser):
        parser.add_argument("action", choices=["backfill", "grade", "stats"])
        parser.add_argument("--from", dest="start", default="2026-09-30")

    def handle(self, *args, **opts):
        from marketdata import open_outlook_log as ol

        if opts["action"] == "backfill":
            n = ol.backfill(dt.date.fromisoformat(opts["start"]))
            self.stdout.write(self.style.SUCCESS(f"Rebuilt {n} index-sessions"))
        elif opts["action"] == "grade":
            self.stdout.write(self.style.SUCCESS(f"Graded {ol.grade_pending()}"))
        for ix in ol.INDICES:
            t = ol.track_record(ix, limit=250)
            self.stdout.write(f"{ix:10s} graded {t['graded']:3d} · lean right {t['lean_hit']}% of {t['lean_n']} · "
                              f"gap call right {t['gap_hit']}% of {t['gap_n']} · avg gap error {t['gap_mae']}%")
