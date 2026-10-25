"""manage.py service_health — one read-only health snapshot (see autotrade/service_health.py).

Exit code 0 when every check passes, 1 otherwise, so cron or a shell loop can
act on it:  venv/bin/python manage.py service_health --json
"""
import json

from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Health of web, database, Redis cache, Celery workers/queues, heartbeats and exit tasks."

    def add_arguments(self, parser):
        parser.add_argument("--json", action="store_true", help="machine-readable output")
        parser.add_argument("--url", default="http://127.0.0.1:8002/", help="web URL to probe")
        parser.add_argument("--no-web", action="store_true", help="skip the web probe")
        parser.add_argument("--no-fastapi", action="store_true",
                            help="FastAPI is not part of this deployment (default: SERVICE_HEALTH_FASTAPI)")

    def handle(self, *args, **opts):
        from autotrade.service_health import snapshot

        snap = snapshot(url=opts["url"], web=not opts["no_web"],
                        fastapi=False if opts["no_fastapi"] else None)
        if opts["json"]:
            self.stdout.write(json.dumps(snap, indent=2))
        else:
            for c in snap["checks"]:
                self.stdout.write(f"{'OK  ' if c['ok'] else 'FAIL'} {c['name']:<15} {c['detail']}")
            self.stdout.write("HEALTHY" if snap["ok"] else "UNHEALTHY")
        if not snap["ok"]:
            raise SystemExit(1)
