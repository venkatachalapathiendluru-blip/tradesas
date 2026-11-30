# autotrade/tests.py lives outside tests/, so it would otherwise run against the
# LIVE Redis cache (db 2) — leaving same-day contract claims that silently block
# real trades. Reuse the isolated-cache fixture from tests/conftest.py.
from tests.conftest import _isolated_test_cache  # noqa: F401
# Same reason for the weekend/holiday order gate: tests must not depend on the
# date they run on (marketdata.holidays.closed_day_reason).
from tests.conftest import _trading_day_for_order_paths  # noqa: F401
