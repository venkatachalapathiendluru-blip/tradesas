# autotrade/tests.py lives outside tests/, so it would otherwise run against the
# LIVE Redis cache (db 2) — leaving same-day contract claims that silently block
# real trades. Reuse the isolated-cache fixture from tests/conftest.py.
from tests.conftest import _isolated_test_cache  # noqa: F401
