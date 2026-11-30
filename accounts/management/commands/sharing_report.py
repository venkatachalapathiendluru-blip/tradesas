"""List paid accounts that look shared by several people.

    venv/bin/python manage.py sharing_report [--days 7] [--all]
"""
from django.core.management.base import BaseCommand

from accounts.sharing_risk import sharing_report


class Command(BaseCommand):
    help = "Rank paid accounts by account-sharing risk (flags only; a human decides)."

    def add_arguments(self, p):
        p.add_argument("--days", type=int, default=7)
        p.add_argument("--all", action="store_true", help="include accounts below the suspicion threshold")

    def handle(self, *a, **o):
        rows = sharing_report(days=o["days"])
        rows = rows if o["all"] else [r for r in rows if r["suspicious"]]
        if not rows:
            self.stdout.write("No suspicious accounts.")
            return
        self.stdout.write(f"{'user':20s} {'score':>5s} {'logins':>6s} {'nets':>4s} {'devs':>4s} {'hops':>4s}  id      why")
        for r in rows:
            self.stdout.write(f"{r['username'][:20]:20s} {r['score']:5d} {r['logins']:6d} {r['networks']:4d} {r['devices']:4d} {r['hops']:4d}  {r['tag']}  {', '.join(r['flags'])}")
