"""`manage.py test` is disabled — it bypasses the test isolation layer.

The supported test entry point is pytest (pytest.ini; CI runs
`python -m pytest tests/`). The repository-root conftest.py is what keeps a
test run away from the runtime Celery broker (Redis db0), the Channels layer,
real credentials and the network. Django's own test runner never loads it, so
`manage.py test` would publish test tasks to the live queue — this happened on
2026-10-13 (12 test tasks left in the runtime `celery` queue).

This command overrides Django's built-in `test` (app commands take precedence
over core commands) and refuses to run.
"""
from django.core.management.base import BaseCommand, CommandError

MESSAGE = (
    "TEST ISOLATION: `manage.py test` is disabled because Django's test runner "
    "does not load the repository's test isolation (conftest.py) and would "
    "publish tasks to the runtime Celery broker. Run the suite with pytest "
    "instead:  venv/bin/python -m pytest -q"
)


class Command(BaseCommand):
    help = "Disabled — use pytest (see module docstring)."

    def add_arguments(self, parser):
        # Accept and ignore whatever `test` would take, so any invocation
        # reaches handle() and gets the explanation instead of an arg error.
        parser.add_argument("args", nargs="*")
        parser.add_argument("--noinput", "--no-input", action="store_true")
        parser.add_argument("--failfast", action="store_true")
        parser.add_argument("--parallel", nargs="?", default=None)
        parser.add_argument("--keepdb", action="store_true")
        parser.add_argument("--tag", action="append")
        parser.add_argument("--exclude-tag", action="append")
        parser.add_argument("-k", action="append")
        parser.add_argument("--testrunner")

    def handle(self, *args, **options):
        raise CommandError(MESSAGE)
