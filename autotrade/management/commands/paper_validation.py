"""manage.py paper_validation — local 7-day paper-trading validation (read-only).

  paper_validation preflight            NO-GO checks before starting a session (exit 1 on FAIL)
  paper_validation day [--date D] [--save]
                                        evidence for one IST day; --save writes a new
                                        logs/paper_validation/<date>_<time>.json
  paper_validation summary              days observed so far (COMPLETE only after 7
                                        consecutive clean calendar days)

See autotrade/paper_validation.py and docs/PAPER_VALIDATION_CHECKLIST.md.
"""
import datetime as _dt
import json
import os

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "Local paper-trading validation: preflight / day / summary (read-only)."

    def add_arguments(self, parser):
        parser.add_argument("action", choices=["preflight", "day", "summary"])
        parser.add_argument("--date", help="IST date YYYY-MM-DD (day; default today)")
        parser.add_argument("--save", action="store_true", help="day: also write the evidence file")
        parser.add_argument("--dir", default=os.path.join(settings.BASE_DIR, "logs", "paper_validation"))

    def handle(self, *args, **o):
        from autotrade import paper_validation as pv

        if o["action"] == "preflight":
            res = pv.preflight()
            for c in res["checks"]:
                self.stdout.write(f"{c['level']:<4} {c['name']:<20} {c['detail']}")
            self.stdout.write("GO (no FAIL)" if res["ok"] else "NO-GO — fix every FAIL before starting")
            if not res["ok"]:
                raise SystemExit(1)
        elif o["action"] == "day":
            try:
                day = _dt.date.fromisoformat(o["date"]) if o["date"] else _dt.datetime.now(pv.IST).date()
            except ValueError as exc:
                raise CommandError(f"--date: {exc}")
            rep = pv.day_report(day)
            if o["save"]:
                path = pv.save_report(rep, o["dir"])
                self.stderr.write(f"saved {path}")
            self.stdout.write(json.dumps({k: v for k, v in rep.items() if k != "trades"} |
                                         {"trades": {k: v for k, v in rep["trades"].items() if k != "rows"}},
                                         indent=2, default=str))
        else:
            self.stdout.write(json.dumps(pv.summary(o["dir"]), indent=2))
