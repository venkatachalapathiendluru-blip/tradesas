"""
marketdata Celery tasks — aggregation module.

Celery's autodiscover_tasks() discovers only `tasks.py`.  Sub-modules with
non-standard names (vpie_tasks, mse_tasks, ide_tasks) are imported here so
their @shared_task decorators register against the Celery app at startup.
"""

from marketdata.vpie_tasks import (  # noqa: F401
    vpie_reset_session,
    vpie_cleanup_ticks,
)

from marketdata.secondary_signal_tasks import (  # noqa: F401
    generate_secondary_signals,
)

from marketdata.watchdog_tasks import (  # noqa: F401
    pipeline_watchdog,
)

from marketdata.big_move_watchdog import (  # noqa: F401
    big_move_watchdog,
)

from marketdata.mse_tasks import (  # noqa: F401
    mse_capture_opening_range,
    mse_warmup_cache,
)

from marketdata.ide_tasks import (  # noqa: F401
    ide_download_participant_data,
    ide_warmup_cache,
)

from marketdata.tre_tasks import (  # noqa: F401
    tre_warmup_cache,
)

from marketdata.analyst_tasks import (  # noqa: F401
    analyst_warmup_cache,
    analyst_morning_brief,
)
