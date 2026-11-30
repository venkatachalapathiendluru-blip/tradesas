"""Queue routing for time-critical exit tasks (C-4) — opt-in.

Why: every task shares one prefork worker. `autotrade.fast_exit_check` is sent
by beat every second with `expires=2`; when the pool is busy with slow AI work
(NVIDIA timeouts run 30 s, 1–3k per day) the message waits in the worker's
prefetch buffer, expires and is silently discarded — open positions go
unchecked. Routing the exit tasks to their own queue, served by a dedicated
worker that runs nothing else, removes that contention without touching any
exit rule.

Opt-in (env CELERY_DEDICATED_EXIT_QUEUE=1) because a route to the `exits`
queue is only safe when a worker consumes it: the docker-compose / Render
worker definitions run a plain `celery worker` that listens to the default
`celery` queue only. With the flag off routing is unchanged (single queue).
`start_trading.sh` sets the flag and starts both workers:

    celery -A trading_assistant worker -B -Q celery ...          (main + beat)
    celery -A trading_assistant worker -Q exits -n exits@%h ...  (exits only)

Every process that publishes these tasks (beat, Daphne views) reads the same
flag; a publisher without it sends to `celery`, which still works — just
without the isolation.
"""
from __future__ import annotations

import os

EXIT_QUEUE = "exits"
DEFAULT_QUEUE = "celery"
ENV_FLAG = "CELERY_DEDICATED_EXIT_QUEUE"

# Tasks that close or protect open positions. Entry/signal tasks stay on the
# default queue: their latency matters less than an exit's.
EXIT_TASKS = (
    "autotrade.fast_exit_check",
    "autotrade.monitor_positions",
    "autotrade.eod_close_all",
)


def dedicated_exit_queue_enabled(env=None) -> bool:
    env = os.environ if env is None else env
    return str(env.get(ENV_FLAG, "")).strip().lower() in ("1", "true", "yes", "on")


def exit_task_routes(env=None) -> dict:
    """CELERY_TASK_ROUTES value: exit tasks → `exits` when enabled, else {}."""
    if not dedicated_exit_queue_enabled(env):
        return {}
    return {name: {"queue": EXIT_QUEUE} for name in EXIT_TASKS}
