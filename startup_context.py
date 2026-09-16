"""
Central startup-context policy for TradeAssist Pro.

Decides whether the *current process* should start realtime/background
services (Angel One option-chain cache feed, Upstox WS tick feed,
Telegram polling, VPIE / ExecutionGuard WS listeners) from
``AppConfig.ready()``.

Why a single policy matters
---------------------------
Each of the three lifecycle app hooks was written defensively at
different times with different (and incompatible) heuristics:

* ``optionchain.apps`` blocked an ad-hoc list of ``manage.py`` commands but
  NOT Celery — so every Celery worker/beat booted the Angel One cache feed
  (a thread that calls the broker REST ``fetch_option_chain`` every few
  seconds) AND the Upstox WS feed.  ``manage.py check`` was "covered", yet
  the same argv still let Celery start producers.
* ``accounts.apps`` gated Telegram polling on Django's ``RUN_MAIN`` var,
  which is unset in Celery/management commands → polling started there too.
* ``autotrade.apps`` skipped under ``pytest`` but registered the ExecutionGuard
  heartbeat listener in every other context.

A process is allowed to own the live feed only when it is *serving HTTP*
(Daphne / ``runserver`` / uvicorn / gunicorn).  Celery workers and beat,
one-off management commands, utility scripts, pytest, and the FastAPI REST
app all read Redis L2 / Django cache; they must never boot their own
producer threads — otherwise every ``manage.py check`` or worker spawns
duplicate network feeds and duplicate broker REST calls.

Policy (checked in order)
-------------------------
1. ``FASTAPI_DISABLE_DJANGO_READY_SIDE_EFFECTS=1`` → **False** (existing
   FastAPI contract; the REST process never runs the feeds).
2. ``REALTIME_SERVICES_ENABLED=1`` → **True** (explicit opt-in for custom
   serving entrypoints).
3. pytest active → **False** (in-process or spawned via ``manage.py test``).
4. Celery worker/beat → **False** (``celery`` argv / argv0).
5. ``manage.py <anything but runserver>`` → **False**.
6. Serving server → **True** (daphne, runserver reload-child or
   ``--noreload``, uvicorn, gunicorn).
7. Anything else (utility scripts, ``manage.py shell``, …) → **False**
   (fail-closed: no realtime threads, no broker REST, no feeds).

This module is deliberately dependency-free (stdlib only) so it can be
imported by any app's ``ready()`` without triggering Django/Celery setup.
"""

import os
import sys

__all__ = ["realtime_services_allowed"]

# env vars read by this policy
_FASTAPI_DISABLE = "FASTAPI_DISABLE_DJANGO_READY_SIDE_EFFECTS"
_OPT_IN = "REALTIME_SERVICES_ENABLED"
_PYTEST_ENV = "PYTEST_CURRENT_TEST"

# argv tokens that mark a live serving process (feeds allowed).
# "runserver" is handled separately because it has a reloader parent that
# must NOT boot feeds (only the reload child / --noreload instance serves).
_SERVING_TOKENS = {"daphne", "uvicorn", "gunicorn", "hypercorn"}


def _pytest_active() -> bool:
    if os.environ.get(_PYTEST_ENV):
        return True
    if "pytest" in sys.modules:
        return True
    return any(str(t).startswith("pytest") for t in sys.argv)


def _celery_active() -> bool:
    argv0 = sys.argv[0] if sys.argv else ""
    base = os.path.basename(argv0)
    if base.startswith("celery"):
        return True
    return any(str(t) == "celery" for t in sys.argv)


def _manage_subcommand() -> str | None:
    """Return the ``manage.py`` subcommand, or None if not a manage.py run.

    ``python manage.py runserver`` → "runserver"; ``manage.py shell`` →
    "shell"; ``python run_fastapi.py`` / ``python -m daphne …`` → None.
    """
    tokens = [str(t) for t in sys.argv]
    for idx, tok in enumerate(tokens):
        if tok == "manage.py" and idx + 1 < len(tokens):
            return tokens[idx + 1]
    return None


def _serving_process(basename: str) -> bool:
    if basename.startswith("daphne"):
        return True
    if basename in _SERVING_TOKENS:
        return True
    return any(str(t) in _SERVING_TOKENS for t in sys.argv)


def realtime_services_allowed() -> bool:
    """Return True only when this process may start realtime feeds.

    See module docstring for the policy.  Fail-closed: unknown processes
    get False.
    """
    if os.environ.get(_FASTAPI_DISABLE) == "1":
        return False
    if os.environ.get(_OPT_IN) == "1":
        return True

    if _pytest_active():
        return False
    if _celery_active():
        return False

    sub = _manage_subcommand()
    if sub is not None:
        if sub != "runserver":
            return False
        # runserver has an autoreload parent (feeds forbidden there) and
        # a child that actually serves (RUN_MAIN=true), plus --noreload.
        if "--noreload" in sys.argv or os.environ.get("RUN_MAIN") == "true":
            return True
        return False

    argv0 = sys.argv[0] if sys.argv else ""
    if _serving_process(os.path.basename(argv0)):
        return True

    return False