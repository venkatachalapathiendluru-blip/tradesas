"""
Realtime scale engineering — Part 2/3/4 endpoint contract proofs.

GET /api/v2/diagnostics/realtime — authenticated with the SAME fail-closed
X-Api-Key guard as POST /api/v2/autotrade/execute (no second auth scheme
invented), read-only, exposes existing latency/feed instrumentation.

Proves:
  A. wrong api key → 403, guard runs first.
  B. no api key configured → 503 (fail-closed).
  C. correct key → 200 with the documented response shape.
  D. read-only: a GET cannot trigger /api/v2/autotrade/execute side effects.
  E. cold feed / no Redis never turns into a 500 (per-section "error" degrade).

Nothing touches a broker, Redis L2 producer, Telegram, Razorpay or AI.
"""
import os

import pytest
from fastapi.testclient import TestClient
from unittest.mock import patch

API_KEY = "diag-route-test-key"


@pytest.fixture
def api_client():
    os.environ["AUTOTRADE_API_KEY"] = API_KEY
    from fastapi_app.main import app
    try:
        yield TestClient(app, raise_server_exceptions=False)
    finally:
        os.environ.pop("AUTOTRADE_API_KEY", None)


# ── A: guard first — wrong key rejects before any body work ───────────────────
def test_wrong_api_key_rejected(api_client):
    resp = api_client.get("/api/v2/diagnostics/realtime", headers={"X-API-KEY": "nope"})
    assert resp.status_code == 403
    assert "Invalid API key" in resp.json()["detail"]


def test_missing_api_key_header_rejected(api_client):
    resp = api_client.get("/api/v2/diagnostics/realtime")
    assert resp.status_code == 403


# ── B: fail-closed when no key configured ──────────────────────────────────────
def test_unconfigured_api_key_disables_endpoint(api_client):
    os.environ.pop("AUTOTRADE_API_KEY", None)
    resp = api_client.get("/api/v2/diagnostics/realtime", headers={"X-API-KEY": API_KEY})
    assert resp.status_code == 503


# ── C: correct key → 200 with documented shape ────────────────────────────────
def test_realtime_diagnostics_shape_with_valid_key(api_client):
    resp = api_client.get("/api/v2/diagnostics/realtime", headers={"X-API-KEY": API_KEY})
    assert resp.status_code == 200
    body = resp.json()

    assert body["ok"] is True
    assert body["mode"] == "read"
    assert "generated" in body
    assert "elapsed_ms" in body

    # Startup context: read-only introspection of whether THIS process may
    # run realtime services (pytest demand → False without feeds booting).
    assert body["startup_context"]["realtime_services_allowed"] is False

    # Latency report: per-stage p50/p95/p99 map — existing instrumentation.
    assert isinstance(body["latency_report"], dict)
    assert body["latency_report"]["publish"]["status"] in {"MEASURED", "UNMEASURABLE"}
    assert body["latency_report"]["stream_deliver"]["unit"] == "ms"
    assert isinstance(body["feed_diagnostics"], dict)
    assert isinstance(body["ws_diagnostics"], dict)
    assert body["ws_diagnostics"]["stream"]["queue_depth_status"] == "UNMEASURABLE"
    assert body["performance_budget"] == "NOT_YET_APPROVED"
    assert body["browser_receive"]["status"] == "UNMEASURABLE"

    # Cache age: per-index seconds, gracefully 999 on a cold store.
    ages = body["cache_age_seconds"]
    assert set(ages) == {"NIFTY", "SENSEX", "BANKNIFTY"}
    assert all(isinstance(v, (int, float)) and v >= 0 for v in ages.values())


# ── D: read-only — no execution side effects reachable from diagnostics ───────
def test_diagnostics_never_touches_execute_engine(api_client):
    from autotrade.services.fast_orders import FastExecEngine

    with patch.object(FastExecEngine, "execute_all_users") as spy:
        resp = api_client.get(
            "/api/v2/diagnostics/realtime", headers={"X-API-KEY": API_KEY}
        )
    assert resp.status_code == 200
    spy.assert_not_called()


# ── E: cold feed / absent Redis never 500s ─────────────────────────────────────
def test_cold_feed_degrades_to_section_error_not_500(api_client):
    with patch("fastapi_app.routers.diagnostics._safe", side_effect=lambda s, f: {"error": "boom"}):
        resp = api_client.get(
            "/api/v2/diagnostics/realtime", headers={"X-API-KEY": API_KEY}
        )
    assert resp.status_code == 200
    assert resp.json()["ok"] is True


@pytest.mark.django_db(transaction=True)
def test_diagnostics_latency_sections_present_after_marks(api_client):
    from optionchain import live_ticks

    live_ticks._stage_latency.clear()
    live_ticks.mark_delivery_ms(4.0)
    live_ticks.mark_delivery_ms(60.0)
    resp = api_client.get("/api/v2/diagnostics/realtime", headers={"X-API-KEY": API_KEY})
    assert resp.status_code == 200
    stage = resp.json()["latency_report"].get("stream_deliver", {})
    assert stage.get("count") == 2
    assert stage.get("p95") == 60.0
