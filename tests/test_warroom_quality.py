"""Phase 1 regression: War Room must expose data provenance.

The screenshot/LTP discrepancy reduced to three different semantics
(signal price vs execution price vs current LTP). A remaining contract gap:
the War Room payload did not expose whether the quote was genuine broker
tape ("upstox"/"angelone") or an estimated Black-Scholes fallback
("synthetic"), so the frontend could present estimated data as live.

This guards the pass-through: RealtimeResponse.source must reflect the
cache payload's source.
"""

import pytest
from django.core.cache import cache
from starlette.testclient import TestClient

from fastapi_app.main import app


@pytest.fixture(autouse=True)
def _clean_cache():
    cache.clear()
    yield
    cache.clear()


def _payload(source: str) -> dict:
    return {
        "ts": "11:04:52",
        "status": "live",
        "spot": 23664.9,
        "change": 12.4,
        "change_pct": 0.05,
        "prev_close": 23652.5,
        "atm": 23650,
        "vix": 11.3,
        "pcr": 1.10,
        "max_pain": 23600,
        "expiry": "08-SEP-2026",
        "chain": {23650: {"ce": 33.75, "pe": 52.3, "ce_oi": 1, "pe_oi": 1}},
        "atm_ce": 33.75,
        "atm_pe": 52.3,
        "signal": {
            "direction": "WAIT",
            "premium": 0,
            "sl": 0,
            "t1": 0,
            "t2": 0,
            "confidence": 0,
            "scenario": {},
        },
        "signal_unified": {},
        "source": source,
        "data_source": source,
    }


def _seed(source: str):
    import time as _time

    cache.set("optchain:NIFTY", _payload(source))
    cache.set("optchain:NIFTY:ts", _time.time(), timeout=70)


def test_war_room_exposes_synthetic_source():
    """Estimated (synthetic) chain must be labelled, not presented as live."""
    _seed("synthetic")
    r = TestClient(app).get("/api/v2/war-room/NIFTY")
    assert r.status_code == 200
    body = r.json()
    assert body["source"] == "synthetic"
    assert body["status"] == "live"


def test_war_room_exposes_genuine_source():
    """Genuine Upstox tape surfaces as such."""
    _seed("upstox")
    r = TestClient(app).get("/api/v2/war-room/NIFTY")
    assert r.status_code == 200
    assert r.json()["source"] == "upstox"


def test_war_room_rejects_unsupported_index():
    _seed("upstox")
    r = TestClient(app).get("/api/v2/war-room/BANKNIFTY")
    assert r.status_code == 400


def test_war_room_warming_when_cache_cold():
    r = TestClient(app).get("/api/v2/war-room/NIFTY")
    assert r.status_code == 200
    assert r.json()["status"] == "warming"
    assert r.json()["source"] == ""