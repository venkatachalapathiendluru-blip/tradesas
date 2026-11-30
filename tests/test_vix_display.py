"""VIX observability: no screen/API shows 0.00 or a stale value as current VIX,
and unavailable VIX is never styled as low volatility (2026-10-14).

Covers the display/API surfaces that read the live payload; provider calls
are mocked and the clock is optionchain.vix._clock.
"""
import json
from types import SimpleNamespace

import pytest

from optionchain import vix as V

T0 = 1_791_867_600.0         # 13 Oct 2026 10:30 IST


@pytest.fixture
def clock(monkeypatch):
    st = {"now": T0}
    monkeypatch.setattr(V, "_clock", lambda: st["now"])
    return st


@pytest.fixture(autouse=True)
def _no_nse(monkeypatch):
    """The NSE fallback is down unless a test says otherwise."""
    from django.core.cache import cache

    from optionchain import services as S

    cache.delete("vix_fallback:nse")
    monkeypatch.setattr(S.requests, "get", lambda *a, **k: (_ for _ in ()).throw(TimeoutError("NSE down")))
    yield
    cache.delete("vix_fallback:nse")


def _payload(state, value=15.25, source="upstox"):
    """Chain payload with VIX in the given state at clock T0."""
    obs = {"available": T0 - 2, "stale": T0 - 3600, "unavailable": None}[state]
    r = V.reading(value, source, obs) if obs is not None else V.NONE
    return {"spot": 22550.0, "atm": 22550, "pcr": 1.1, "max_pain": 22500, "expiry": "20-Oct-2026",
            "chain": {}, "signal": {}, "ts": "10:30:00", "change": 10.0, "change_pct": 0.04,
            "prev_close": 22540.0, "atm_ce": 100.0, "atm_pe": 100.0, "atm_iv": 14.0, "straddle": 200.0,
            "ce_wall": 22700, "pe_wall": 22400, "source": "upstox", **V.payload_fields(r, T0)}


# ── helpers ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("state,display,tone", [
    ("available", "15.25", "normal"), ("stale", "N/A", "unavailable"), ("unavailable", "N/A", "unavailable"),
])
def test_display_fields_and_tone(clock, state, display, tone):
    p = _payload(state)
    f = V.display_fields(V.from_payload(p))
    assert f["vix_display"] == display and f["vix_status"] == state
    assert V.tone(f["vix"], f["vix_status"], low_below=14, high_above=22) == tone
    if state == "available":
        assert f["vix_source"] == "upstox" and f["vix_observed_ist"].startswith("13 Oct 10:29")
    if state == "stale":
        assert f["vix"] == 0.0 and f["vix_last"] == 15.25 and "stale — last 15.25" in V.status_label(f)


def test_zero_is_never_formatted_as_a_reading():
    assert V.format_value(0, V.AVAILABLE) == "N/A"
    assert V.format_value(None, V.AVAILABLE) == "N/A"
    assert V.tone(0, V.AVAILABLE, 14, 22) == "unavailable"       # never "low"


def test_api_fields_shape(clock):
    f = V.api_fields(_payload("stale"))
    assert set(f) == set(V.API_FIELDS) and f["vix"] == 0.0 and f["vix_display"] == "N/A"


# ── Django APIs ─────────────────────────────────────────────────────────────

def _get_json(view, path, user=None):
    from django.contrib.auth.models import AnonymousUser
    from django.test import RequestFactory

    req = RequestFactory().get(path)
    req.user = user or AnonymousUser()
    return json.loads(view(req).content)


@pytest.mark.parametrize("state", ["available", "stale", "unavailable"])
def test_realtime_api_carries_status(clock, monkeypatch, state):
    from marketdata import views

    p = _payload(state)
    monkeypatch.setattr("optionchain.data_cache.get", lambda idx: p)
    monkeypatch.setattr("optionchain.data_cache.get_age", lambda idx: 2.0)
    monkeypatch.setattr(views, "_fetch_global_markets", lambda: {}, raising=False)
    d = _get_json(views.realtime_api, "/marketdata/api/realtime/?index=NIFTY")
    assert d["vix_status"] == state
    assert d["vix"] == (15.25 if state == "available" else 0.0)
    assert d["vix_display"] == ("15.25" if state == "available" else "N/A")


def test_realtime_api_warming_never_invents_17(clock, monkeypatch):
    from marketdata import views

    monkeypatch.setattr("optionchain.data_cache.get", lambda idx: None)
    monkeypatch.setattr("optionchain.data_cache.get_age", lambda idx: 999.0)
    monkeypatch.setattr("optionchain.services._fetch_live_spot_and_vix", lambda idx: (_ for _ in ()).throw(RuntimeError("down")))
    d = _get_json(views.realtime_api, "/marketdata/api/realtime/?index=NIFTY")
    assert d["status"] == "warming" and d["vix"] == 0.0 and d["vix_status"] == "unavailable"


@pytest.mark.django_db
def test_kpi_api_ignores_a_stale_daily_vixindicator_row(clock, monkeypatch):
    import datetime as dt

    from marketdata import views
    from marketdata.models_indicators import VIXIndicator

    kw = {}
    for f in VIXIndicator._meta.fields:     # every required column, neutral values
        if f.primary_key or f.null or f.has_default() or getattr(f, "auto_now", False) or getattr(f, "auto_now_add", False):
            continue
        it = f.get_internal_type()
        kw[f.name] = 0 if it in ("DecimalField", "FloatField", "IntegerField", "PositiveIntegerField") else (
            False if it == "BooleanField" else "x")
    kw.update(date=dt.date(2026, 9, 1), vix_value=19.9)
    VIXIndicator.objects.create(**kw)
    monkeypatch.setattr("optionchain.data_cache.get", lambda idx: _payload("unavailable"))
    d = _get_json(views.kpi_api, "/marketdata/api/kpi/")
    assert d["vix"] == 0.0 and d["vix_status"] == "unavailable" and d["vix_display"] == "N/A"


def test_live_quotes_fallback_carries_nse_provenance(clock, monkeypatch):
    import datetime as dt

    import pytz

    from optionchain import services as S
    from optionchain.services import fetch_fallback_vix_reading

    stamp = pytz.timezone("Asia/Kolkata").localize(dt.datetime(2026, 10, 13, 10, 29))
    clock["now"] = stamp.timestamp() + 70
    body = {"timestamp": "13-Oct-2026 10:29", "data": [{"index": "INDIA VIX", "last": 14.6}]}
    monkeypatch.setattr(S.requests, "get", lambda *a, **k: SimpleNamespace(json=lambda: body))
    r = V.best_reading(_payload("unavailable"))
    f = V.display_fields(r)
    assert f["vix_source"] == "nse" and f["vix_last"] == 14.6
    assert fetch_fallback_vix_reading().source == "nse"


# ── header (context processor + real server render) ──────────────────────────

@pytest.mark.parametrize("state", ["available", "stale", "unavailable"])
def test_header_context(clock, monkeypatch, state):
    from marketdata.context_processors import header_ticker

    monkeypatch.setattr("optionchain.data_cache.get", lambda idx: _payload(state))
    ctx = header_ticker(SimpleNamespace())
    assert ctx["hdr_vix_status"] == state
    assert ("hdr_vix" in ctx) == (state == "available")
    assert ctx["hdr_vix_label"]


@pytest.mark.django_db
@pytest.mark.parametrize("state,shown", [("available", "15.25"), ("unavailable", "N/A"), ("stale", "N/A")])
def test_header_server_render(clock, monkeypatch, client, django_user_model, state, shown):
    """A real page that extends base_trading renders the header chip."""
    import re

    monkeypatch.setattr("optionchain.data_cache.get", lambda idx: _payload(state))
    u = django_user_model.objects.create_user("vix_hdr", password="x")
    client.force_login(u)
    html = client.get("/marketdata/risk-gauge/").content.decode()
    m = re.search(r'id="tk-vix-v">([^<]*)<', html)
    assert m, "header VIX chip not rendered"
    assert m.group(1).strip() == shown
    tag = re.search(r'id="tk-vix-c"[^>]*data-vix-status="([^"]+)"[^>]*>([^<]*)<', html)
    assert tag.group(1) == state
    if state != "available":
        assert tag.group(2).strip() == state            # status text, not "cheap"


# ── option chain card, War Room tile ────────────────────────────────────────

@pytest.mark.parametrize("state,tone", [("available", "normal"), ("stale", "unavailable"), ("unavailable", "unavailable")])
def test_option_chain_card_info(clock, state, tone):
    from optionchain.views import _oc_vix_info

    f = _oc_vix_info(None, _payload(state))
    assert f["tone"] == tone and f["vix_display"] == ("15.25" if state == "available" else "N/A")


def test_option_chain_low_band_only_for_a_real_reading(clock):
    from optionchain.views import _oc_vix_info

    assert _oc_vix_info(None, _payload("available", value=12.0))["tone"] == "low"
    assert _oc_vix_info(None, _payload("unavailable"))["tone"] != "low"


@pytest.mark.parametrize("state,label", [("available", "NORMAL"), ("stale", "UNAVAILABLE"), ("unavailable", "UNAVAILABLE")])
def test_war_room_tile_state(clock, monkeypatch, state, label):
    from marketdata.views import _vix_info_for

    monkeypatch.setattr("optionchain.data_cache.get", lambda idx: _payload(state))
    f = _vix_info_for("NIFTY")
    assert f["state"] == label and f["vix_display"] == ("15.25" if state == "available" else "N/A")


# ── FastAPI, Telegram, health ────────────────────────────────────────────────

@pytest.mark.parametrize("state", ["available", "stale", "unavailable"])
def test_fastapi_realtime_response(clock, monkeypatch, state):
    from fastapi_app.routers import realtime as R

    monkeypatch.setattr(R, "get_cache", lambda idx: _payload(state))
    resp = R.realtime("NIFTY")
    assert resp.vix_status == state
    assert resp.vix == (15.25 if state == "available" else 0.0)
    assert resp.vix_display == ("15.25" if state == "available" else "N/A")


def test_fastapi_realtime_warming_has_no_invented_vix(clock, monkeypatch):
    from fastapi_app.routers import realtime as R

    monkeypatch.setattr(R, "get_cache", lambda idx: None)
    resp = R.realtime("NIFTY")
    assert resp.vix == 0.0 and resp.vix_status == "unavailable"


@pytest.mark.parametrize("state,text", [("available", "15.2"), ("stale", "N/A"), ("unavailable", "N/A")])
def test_telegram_text(clock, state, text):
    from accounts.telegram_service import _vix_txt

    assert _vix_txt(_payload(state)) == text


@pytest.mark.parametrize("state,status", [("available", "FRESH"), ("stale", "STALE"), ("unavailable", "MISSING")])
def test_signal_guard_vix_health(clock, monkeypatch, state, status):
    from marketdata import signal_guard as G

    monkeypatch.setattr("optionchain.data_cache.get", lambda idx: _payload(state))
    monkeypatch.setattr("optionchain.data_cache.get_age", lambda idx: 2.0)
    h = G.check_cache_health("NIFTY")
    assert h["vix"]["status"] == status


# ── safety summaries: never "VIX 0.0 … IV crush" for a missing VIX ───────────

@pytest.mark.parametrize("state", ["available", "stale", "unavailable"])
def test_fastapi_safety_text(clock, monkeypatch, state):
    from fastapi_app.routers import safety as S

    monkeypatch.setattr(S, "get_cache", lambda idx: _payload(state))
    res = S._compute("NIFTY")
    text = " ".join(res.positive_factors + res.negative_factors) + " " + res.reasoning
    if state == "available":
        assert "15.2" in text
    else:
        assert "VIX 0.0" not in text and "VIX=0.0" not in text
        assert f"VIX {state}" in text and "VIX=N/A" in res.reasoning


@pytest.mark.django_db
@pytest.mark.parametrize("state", ["available", "stale", "unavailable"])
def test_marketdata_safety_text(clock, monkeypatch, state):
    from marketdata import api_views as A

    monkeypatch.setattr("optionchain.data_cache.get", lambda idx: _payload(state))
    res = A._compute_live_safety("NIFTY")
    assert res["vix_status"] == state
    text = json.dumps(res)
    if state != "available":
        assert "VIX 0.0" not in text and "IV crush risk" not in text
        assert f"VIX {state}" in text
