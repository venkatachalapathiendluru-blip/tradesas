"""FastAPI POST /api/v2/autotrade/execute obeys the shared event gate (2026-10-15).

Against the actual route (TestClient, API-key auth, market-hours clock, broker
calls mocked and counted — helpers from test_p0_4_fastapi_execute_route):
a HIGH-impact event day and an unreadable event calendar must block every
user before any broker call or trade row; a clear calendar reaches the broker
mock (control). Real ORM lookups: the HIGH case uses a MarketEvent row, the
failure case makes get_today_event_risk raise the 14 Oct ProgrammingError.
"""
from contextlib import ExitStack
from unittest.mock import patch

import pytest
from django.db.utils import ProgrammingError

from accounts.models import MarketEvent
from autotrade.models import AutoTrade
from autotrade.services.buyer_protection import EVENT_UNAVAILABLE_REASON
from tests.test_p0_4_fastapi_execute_route import (  # noqa: F401  (fixtures used by name)
    FAST_NOW, _fast_live_bracket_enabled, _patchers, _payload, _post, _profile, api_client, isolated_cache,
)

pytestmark = [pytest.mark.django_db(transaction=True), pytest.mark.event_gate]


def _run(api_client, extra=()):
    state = {}
    _profile("route_evt_user")
    with ExitStack() as st:
        for p in list(_patchers(state)) + list(extra):
            st.enter_context(p)
        resp = _post(api_client, True, _payload(idempotency_key="k-evt"))
    return resp, state


def _assert_blocked(resp, state, reason_start):
    assert resp.status_code == 200
    body = resp.json()
    assert body["executed"] == 0 and body["results"], body
    assert all(not r["success"] and r["skip_reason"].startswith(reason_start) for r in body["results"]), body
    assert state["buy"] == 0 and state["sl"] == 0 and state["tgt"] == 0      # broker never contacted
    assert AutoTrade.objects.count() == 0


def test_high_impact_event_day_blocks_the_route(api_client):
    MarketEvent.objects.create(date=FAST_NOW.date(), event_type="RBI_MPC", title="RBI policy",
                               severity="HIGH")
    resp, state = _run(api_client)
    _assert_blocked(resp, state, "event blackout: RBI policy today")


def test_event_calendar_failure_blocks_the_route(api_client):
    fail = patch("accounts.market_events.get_today_event_risk",
                 side_effect=ProgrammingError("column accounts_marketevent.release_time does not exist"))
    resp, state = _run(api_client, extra=[fail])
    _assert_blocked(resp, state, EVENT_UNAVAILABLE_REASON)


def test_clear_calendar_reaches_the_broker_mock(api_client):
    """Control: with no HIGH event the same request passes the event gate."""
    resp, state = _run(api_client)
    assert resp.status_code == 200
    assert not any("event" in r["skip_reason"] for r in resp.json()["results"])
    assert state["buy"] == 1
