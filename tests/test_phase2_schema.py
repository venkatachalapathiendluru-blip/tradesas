"""Phase 1/2 contracts: phase2 failure marker + real DTE on the v2 endpoints.

Two regressions guarded:
1. If phase2 computation (smart money / news / MTF) raises, the API must NOT
   500 or leak the exception text — it returns HTTP 200 with
   phase2_unavailable=true and entry_state=UNAVAILABLE. A legitimate no-signal
   scenario (WATCHING/FORMING) keeps phase2_unavailable=false.
2. signal.dte must be derived from the selected index's actual expiry via the
   canonical engine helper — not a hardcoded constant.
"""

import time
from unittest import mock

import pytest
from django.core.cache import cache
from starlette.testclient import TestClient

from fastapi_app.main import app
from marketdata import execution_engine


@pytest.fixture(autouse=True)
def _clean_cache():
    cache.clear()
    yield
    cache.clear()


def _payload(**over) -> dict:
    p = {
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
        "source": "synthetic",
        "data_source": "synthetic",
    }
    p.update(over)
    return p


def _seed(index: str = "NIFTY", **over):
    cache.set(f"optchain:{index}", _payload(**over))
    cache.set(f"optchain:{index}:ts", time.time(), timeout=70)


def _benign_smart_money(**over) -> dict:
    p = {
        "direction": "NEUTRAL",
        "score": 0.0,
        "ce_oi_change": 0,
        "pe_oi_change": 0,
        "ce_premium_change_pct": 0.0,
        "pe_premium_change_pct": 0.0,
        "atm_strike": 23650,
        "spot": 23664.9,
        "reasons": [],
    }
    p.update(over)
    return p


def _benign_news(**over) -> dict:
    p = {
        "headline": "",
        "source": "",
        "sentiment": "NEUTRAL",
        "impact_score": 0,
        "is_news_driven": False,
        "confidence_penalty": 0,
        "action": "No news override",
        "vix_jump": 0.0,
    }
    p.update(over)
    return p


def _engine_ok():
    ctx = mock.patch.object(
        execution_engine,
        "compute_smart_money_snapshot",
        return_value=_benign_smart_money(),
    )
    news = mock.patch.object(
        execution_engine, "detect_news_impact", return_value=_benign_news()
    )
    return ctx, news


# ── Phase 1: failure marker, both HTTP endpoints ──────────────────────────────


def _signal_of(body: dict, path: str) -> dict:
    if path.endswith("/optionchain/NIFTY"):
        return body["meta"]["signal"]
    return body["signal"]


@pytest.mark.parametrize("path", ["/api/v2/realtime/NIFTY", "/api/v2/optionchain/NIFTY"])
def test_no_signal_keeps_phase2_available(path):
    _seed()
    with _engine_ok()[0], _engine_ok()[1]:
        r = TestClient(app).get(path)
    assert r.status_code == 200
    sig = _signal_of(r.json(), path)
    assert sig["phase2_unavailable"] is False
    assert sig["entry_state"] == "WATCHING"


@pytest.mark.parametrize("path", ["/api/v2/realtime/NIFTY", "/api/v2/optionchain/NIFTY"])
def test_engine_failure_flags_unavailable_no_leak(path):
    _seed()
    with mock.patch.object(
        execution_engine,
        "compute_smart_money_snapshot",
        side_effect=RuntimeError("boom-phase2"),
    ):
        r = TestClient(app).get(path)
    assert r.status_code == 200
    sig = _signal_of(r.json(), path)
    assert sig["phase2_unavailable"] is True
    assert sig["entry_state"] == "UNAVAILABLE"
    # Exception text / traceback must never reach the client.
    assert "boom-phase2" not in r.text
    assert "Traceback" not in r.text
    assert "RuntimeError" not in r.text


# ── Phase 2: dte is derived from the real expiry on both endpoints ───────────


@pytest.mark.parametrize(
    ("index", "expiry", "expected"),
    [
        ("NIFTY", "08-SEP-2026", 0),  # today = NIFTY weekly expiry
        ("SENSEX", "10-SEP-2026", 2),  # SENSEX weekly (Thursday) > 0
        ("BANKNIFTY", "29-SEP-2026", 21),  # BANKNIFTY monthly > 0
    ],
)
def test_dte_reflects_selected_expiry_on_endpoints(index, expiry, expected):
    import marketdata.execution_engine as _ee
    import datetime as _dt

    _seed(index, expiry=expiry)
    with _engine_ok()[0], _engine_ok()[1], mock.patch.object(
        _ee.timezone, "localdate", return_value=_dt.date(2026, 9, 8)
    ):
        rt = TestClient(app).get(f"/api/v2/realtime/{index}")
    assert rt.status_code == 200
    assert rt.json()["signal"]["dte"] == expected

    _seed(index, expiry=expiry)
    with _engine_ok()[0], _engine_ok()[1], mock.patch.object(
        _ee.timezone, "localdate", return_value=_dt.date(2026, 9, 8)
    ):
        oc = TestClient(app).get(f"/api/v2/optionchain/{index}")
    assert oc.status_code == 200
    assert oc.json()["meta"]["signal"]["dte"] == expected


@pytest.mark.parametrize(
    ("expiry", "expected"),
    [("", 7), ("GARBAGE", 7)],
)
def test_missing_invalid_expiry_uses_canonical_fallback(expiry, expected):
    # NIFTY weekly expiry is Tuesday; the reference date 2026-09-08 is a
    # Tuesday → fallback = 7. Pin the reference date so this test is
    # deterministic regardless of the wall clock (matches the established
    # mock pattern in test_expiry_calendar.py).
    import marketdata.execution_engine as _ee
    import datetime as _dt

    with mock.patch.object(
        _ee.timezone, "localdate", return_value=_dt.date(2026, 9, 8)
    ):
        assert execution_engine._dte_from_expiry(expiry, "NIFTY") == expected