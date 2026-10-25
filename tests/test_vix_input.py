"""India VIX input: genuine, timestamped, never frozen (P0, 2026-10-14).

12–13 Oct 2026: every snapshot and signal carried VIX 14.4; NSE's own close was
15.25 (12 Oct) and 14.04 (13 Oct). Causes, each pinned below:
  1. the Upstox quote key was "NSE_INDEX|India Vix" (master: "NSE_INDEX|India VIX"),
     so no VIX quote came back;
  2. data_cache then asked _fetch_live_spot_and_vix, whose first tier returned the
     option-chain cache's OWN previous VIX — republished every refresh;
  3. no timestamp/source travelled with the value; fallbacks invented 18.0 / 15.0.

All provider calls are mocked; the clock is optionchain.vix._clock.
"""
import math
from types import SimpleNamespace

import pytest

from optionchain import vix as V

T0 = 1_791_870_000.0          # 2026-10-13 ~10:30 IST, fixed clock


@pytest.fixture
def clock(monkeypatch):
    state = {"now": T0}
    monkeypatch.setattr(V, "_clock", lambda: state["now"])
    return state


@pytest.fixture(autouse=True)
def _clear_memos():
    from django.core.cache import cache

    for k in ("vix_fallback:nse", "spot_vix:NIFTY", "spot_vix:SENSEX"):
        cache.delete(k)
    yield
    for k in ("vix_fallback:nse", "spot_vix:NIFTY", "spot_vix:SENSEX"):
        cache.delete(k)


# ── validation / freshness (pure) ────────────────────────────────────────────

@pytest.mark.parametrize("raw", [None, "", "abc", float("nan"), float("inf"), -1, 0, True, [], {}])
def test_invalid_values_are_rejected(raw):
    assert V.validate(raw) is None
    assert V.reading(raw, "upstox", T0) is V.NONE


@pytest.mark.parametrize("raw,expected", [(15.25, 15.25), ("14.04", 14.04), (9, 9.0)])
def test_valid_values_are_accepted(raw, expected):
    assert V.validate(raw) == expected


def test_freshness_uses_the_existing_market_data_staleness_bar(settings, clock):
    settings.MARKET_DATA_STALE_TICK_SECONDS = 30
    r = V.reading(15.25, "upstox", T0)
    assert r.status() == V.AVAILABLE
    clock["now"] = T0 + 30
    assert r.status() == V.AVAILABLE
    clock["now"] = T0 + 31
    assert r.status() == V.STALE
    assert V.reading(15.25, "", T0).status() == V.UNAVAILABLE           # no source
    assert V.reading(15.25, "upstox", None).status() == V.UNAVAILABLE   # no time


def test_payload_never_presents_a_stale_value_as_current(clock):
    r = V.reading(15.25, "upstox", T0 - 3600)
    f = V.payload_fields(r)
    assert f["vix"] == 0.0 and f["vix_status"] == V.STALE
    assert f["vix_last"] == 15.25 and f["vix_age_s"] == 3600.0


def test_payload_without_provenance_is_not_current(clock):
    """A pre-fix payload ({"vix": 14.4} only) cannot have its age verified."""
    assert V.status_of({"vix": 14.4}) == V.UNAVAILABLE
    assert V.for_decision({"vix": 14.4}, 15.0) == (15.0, V.UNAVAILABLE)


_IST_1030 = __import__("datetime").datetime(2026, 10, 13, 5, 0, tzinfo=__import__("datetime").timezone.utc).timestamp()


@pytest.mark.parametrize("ts,expected", [
    (str(int(_IST_1030 * 1000)), _IST_1030),    # Upstox last_trade_time (ms)
    (int(_IST_1030), _IST_1030),
    ("2026-10-13T10:30:00+05:30", _IST_1030),
    ("", None), (None, None), ("garbage", None),
])
def test_provider_timestamps(ts, expected):
    out = V.epoch_from_provider_ts(ts)
    assert (out is None and expected is None) or math.isclose(out, expected)


# ── Upstox quote request / parsing (real fetch_market_quotes) ────────────────

class _Resp:
    def __init__(self, body):
        self._b = body

    def json(self):
        return self._b


def _quotes_session(monkeypatch, body, seen):
    from optionchain import upstox as U

    class _S:
        def get(self, url, params=None, headers=None, timeout=None):
            seen["params"] = params
            seen["headers"] = headers
            return _Resp(body)

    monkeypatch.setattr(U, "_session", lambda: _S())
    monkeypatch.setattr(U, "_headers", lambda: {"Authorization": "Bearer t-not-real", "Accept": "application/json"})


def _quote_body(vix_price, ltt=str(int(_IST_1030 * 1000))):
    data = {"NSE_INDEX:Nifty 50": {"last_price": 22550.0, "net_change": 10.0,
                                   "ohlc": {"open": 22500, "high": 22600, "low": 22480, "close": 22540}}}
    if vix_price is not ...:
        data["NSE_INDEX:India VIX"] = {"last_price": vix_price, "last_trade_time": ltt,
                                       "instrument_token": "NSE_INDEX|India VIX", "ohlc": {}}
    return {"status": "success", "data": data}


def test_quote_request_uses_the_instrument_master_vix_key(monkeypatch):
    from optionchain import upstox as U

    seen = {}
    _quotes_session(monkeypatch, _quote_body(15.25), seen)
    out = U.fetch_market_quotes("NIFTY")
    assert ("symbol", "NSE_INDEX|India VIX") in seen["params"]       # not "India Vix"
    assert U.VIX_KEY == "NSE_INDEX|India VIX"
    assert out["vix"] == 15.25 and math.isclose(out["vix_observed_at"], _IST_1030)
    assert out["spot"] == 22550.0


@pytest.mark.parametrize("bad", [0, -2, "nan", None, "x"])
def test_invalid_vix_quote_is_dropped_not_defaulted(monkeypatch, bad):
    from optionchain import upstox as U

    _quotes_session(monkeypatch, _quote_body(bad), {})
    out = U.fetch_market_quotes("NIFTY")
    assert out["spot"] == 22550.0 and "vix" not in out


def test_quote_error_returns_none(monkeypatch):
    from optionchain import upstox as U

    _quotes_session(monkeypatch, {"status": "error", "errors": [{"message": "rate limit"}]}, {})
    monkeypatch.setattr(U, "_check_for_invalid_token", lambda raw: False)
    assert U.fetch_market_quotes("NIFTY") is None


# ── NSE fallback (real fetch_fallback_vix_reading) ───────────────────────────

def _nse(monkeypatch, body=None, exc=None):
    from optionchain import services as S

    def get(url, headers=None, timeout=None):
        if exc:
            raise exc
        return _Resp(body)

    monkeypatch.setattr(S.requests, "get", get)


def test_nse_fallback_reading_carries_its_own_timestamp(monkeypatch, clock):
    from optionchain.services import fetch_fallback_vix_reading

    clock["now"] = T0
    _nse(monkeypatch, {"timestamp": "13-Oct-2026 15:30", "data": [{"index": "INDIA VIX", "last": 14.04}]})
    r = fetch_fallback_vix_reading()
    assert r.value == 14.04 and r.source == "nse"
    # 15:30 close read at ~10:30 next day? No: T0 is 13 Oct 10:30, before that stamp →
    # observation is capped at receipt time, never in the future.
    assert r.observed_at <= __import__("time").time()


@pytest.mark.parametrize("body,exc", [
    (None, TimeoutError("timed out")),
    ({"timestamp": "13-Oct-2026 15:30", "data": [{"index": "NIFTY 50", "last": 22550}]}, None),
    ({"timestamp": "13-Oct-2026 15:30", "data": [{"index": "INDIA VIX", "last": "NaN"}]}, None),
    ({"timestamp": None, "data": [{"index": "INDIA VIX", "last": 14.04}]}, None),   # unverifiable age
])
def test_nse_fallback_failure_is_none_not_a_number(monkeypatch, body, exc):
    from optionchain.services import fetch_fallback_vix_reading

    _nse(monkeypatch, body, exc)
    assert fetch_fallback_vix_reading() is V.NONE


def test_spot_vix_helper_never_returns_cached_or_invented_vix(monkeypatch):
    """_fetch_live_spot_and_vix: no self-read of a stale cache VIX, no 18.0."""
    from optionchain import data_cache as DC
    from optionchain import services as S

    monkeypatch.setattr(DC, "get", lambda idx: {"spot": 22550.0, "vix": 14.4})       # pre-fix payload
    _nse(monkeypatch, exc=TimeoutError("down"))
    monkeypatch.setattr("yfinance.Ticker", lambda sym: (_ for _ in ()).throw(RuntimeError("down")))
    spot, vix = S._fetch_live_spot_and_vix("NIFTY")
    assert vix == 0.0 and vix != 14.4


# ── the production refresh path (data_cache._refresh_one) ────────────────────

@pytest.fixture
def refresh(monkeypatch, clock):
    from optionchain import data_cache as DC
    from optionchain import provider as P
    from optionchain import services as S
    from optionchain import upstox as U

    monkeypatch.setattr(S, "_expiry_list", lambda idx: ["20-Oct-2026", "27-Oct-2026"])
    monkeypatch.setattr(P, "get_manager", lambda: SimpleNamespace(order=lambda: [P.UPSTOX],
                                                                   report_fetch=lambda *a, **k: None))
    monkeypatch.setattr(U, "is_authenticated", lambda *a, **k: True)
    rows = [{"strikePrice": k, "call_ltp": 100.0, "put_ltp": 100.0, "call_oi": 1000, "put_oi": 1000,
             "call_iv": 14.0, "put_iv": 14.0} for k in range(22400, 22701, 50)]
    monkeypatch.setattr(U, "fetch_option_chain", lambda idx, exp: (rows, 22550.0, 1.0, 22500))
    monkeypatch.setattr(DC, "_check_telegram_triggers", lambda *a, **k: None)
    monkeypatch.setattr(DC, "_compute_signal", lambda *a, **k: {"direction": "WAIT"})
    state = {"quotes": None, "nse": None}
    monkeypatch.setattr(U, "fetch_market_quotes", lambda idx: state["quotes"])
    _nse(monkeypatch, exc=TimeoutError("NSE down"))
    monkeypatch.setattr("yfinance.Ticker", lambda sym: (_ for _ in ()).throw(RuntimeError("down")))
    monkeypatch.setitem(DC._cache, "NIFTY", None)

    def run(quotes=None, nse_body=None):
        from django.core.cache import cache

        cache.delete("vix_fallback:nse")
        cache.delete("spot_vix:NIFTY")
        state["quotes"] = quotes
        if nse_body is not None:
            _nse(monkeypatch, nse_body)
        DC._refresh_one("NIFTY")
        return DC._cache["NIFTY"]

    return run


def _q(vix=None, at=None):
    q = {"spot": 22550.0, "change": 10.0, "change_pct": 0.04, "prev_close": 22540.0,
         "open": 22500.0, "high": 22600.0, "low": 22480.0}
    if vix is not None:
        q.update(vix=vix, vix_observed_at=at)
    return q


pytestmark_refresh = pytest.mark.django_db


@pytest.mark.django_db
def test_valid_provider_vix_updates_value_and_timestamp(refresh, clock):
    p = refresh(_q(15.25, T0))
    assert float(p["vix"]) == 15.25 and p["vix_status"] == V.AVAILABLE
    assert p["vix_source"] == "upstox" and float(p["vix_observed_at"]) == T0


@pytest.mark.django_db
def test_next_refresh_changes_the_value_not_frozen(refresh, clock):
    refresh(_q(15.25, T0))
    clock["now"] = T0 + 3
    p = refresh(_q(14.04, T0 + 3))
    assert float(p["vix"]) == 14.04 and float(p["vix"]) != 14.4


@pytest.mark.django_db
def test_frozen_value_from_a_previous_payload_is_not_republished(refresh, monkeypatch):
    """The 12–13 Oct mechanism: Upstox gives no VIX, the previous payload says 14.4."""
    from optionchain import data_cache as DC

    monkeypatch.setitem(DC._cache, "NIFTY", {"spot": 22550.0, "vix": 14.4, "prev_close": 22540.0})
    monkeypatch.setitem(DC._last_refresh, "NIFTY", __import__("time").time())
    p = refresh(_q())                                    # quote without VIX; NSE down
    assert float(p["vix"]) == 0.0 and p["vix_status"] == V.UNAVAILABLE


@pytest.mark.django_db
def test_failed_refresh_carries_the_reading_with_its_original_time_then_goes_stale(refresh, clock):
    refresh(_q(15.25, T0))
    clock["now"] = T0 + 10
    p = refresh(_q())                                    # Upstox lost VIX, NSE down
    assert p["vix_status"] == V.AVAILABLE and float(p["vix_observed_at"]) == T0   # not re-stamped
    clock["now"] = T0 + 45
    p = refresh(_q())
    assert p["vix_status"] == V.STALE and float(p["vix"]) == 0.0
    assert float(p["vix_last"]) == 15.25 and float(p["vix_observed_at"]) == T0


@pytest.mark.django_db
def test_provider_error_never_fabricates_a_reading(refresh):
    p = refresh(None)                                     # quotes call failed outright
    assert p["vix_status"] == V.UNAVAILABLE and float(p["vix"]) == 0.0 and p["vix_source"] is None


@pytest.mark.django_db
def test_nse_fallback_used_with_its_provenance_when_upstox_has_no_vix(refresh, clock):
    import datetime as dt

    import pytz

    stamp = pytz.timezone("Asia/Kolkata").localize(dt.datetime(2026, 10, 13, 10, 30))
    clock["now"] = stamp.timestamp() + 20
    p = refresh(_q(), nse_body={"timestamp": "13-Oct-2026 10:30", "data": [{"index": "INDIA VIX", "last": 14.6}]})
    assert p["vix_source"] == "nse" and float(p["vix"]) == 14.6 and p["vix_status"] == V.AVAILABLE


# ── consumers receive value + state ──────────────────────────────────────────

def test_decision_gets_the_reading_when_current_and_the_engine_default_otherwise(clock):
    good = V.payload_fields(V.reading(16.5, "upstox", T0)) | {"spot": 1}
    assert V.for_decision(good, 15.0) == (16.5, V.AVAILABLE)
    clock["now"] = T0 + 120
    assert V.for_decision(good, 15.0) == (15.0, V.STALE)
    assert V.vix_note(V.STALE).startswith("[VIX stale")


def test_autotrade_vix_gate_input_is_none_when_not_current(monkeypatch, clock):
    from autotrade.tasks import _current_vix_or_none

    payload = V.payload_fields(V.reading(16.5, "upstox", T0))
    monkeypatch.setattr("optionchain.data_cache.get", lambda idx: payload)
    assert _current_vix_or_none() == 16.5
    clock["now"] = T0 + 120
    monkeypatch.setattr("optionchain.data_cache.get", lambda idx: V.payload_fields(V.reading(16.5, "upstox", T0)))
    assert _current_vix_or_none() is None


@pytest.mark.django_db
def test_secondary_signal_stores_reading_or_zero_and_labels_the_reason(monkeypatch, clock):
    from accounts.models import TradeSignal
    from marketdata import secondary_signal_tasks as SS

    monkeypatch.setattr(SS, "gate_allows_signal", lambda *a, **k: True)
    monkeypatch.setattr("marketdata.signal_tier_gate.tier_blocked", lambda *a, **k: (False, ""))
    monkeypatch.setattr("marketdata.signal_quality_gate.confirm_signal_quality",
                        lambda *a, **k: {"verdict": "OK", "note": ""})
    monkeypatch.setattr("marketdata.target_reach.confluence_engines", lambda *a, **k: 0)
    monkeypatch.setattr(SS, "_same_contract_signal", lambda *a, **k: None)

    def save(payload, strike):
        monkeypatch.setattr("optionchain.data_cache.get", lambda idx: payload)
        SS._gated_create("NIFTY", "CE", strike, 100.0, 98.0, 102.0, 90.0, 115.0, 130.0,
                         16.5 if payload.get("vix") else 15.0, 1.0, 22550.0, 22550, "HIGH", 70,
                         "SCALP", "OCCHAIN", "OC", "test reason")
        return TradeSignal.objects.filter(strike=strike).latest("id")

    ok = save(V.payload_fields(V.reading(16.5, "upstox", T0)), 22550)
    assert ok.vix == 16.5 and not ok.reason.startswith("[VIX")
    clock["now"] = T0 + 120
    stale = save(V.payload_fields(V.reading(16.5, "upstox", T0)), 22600)
    assert stale.vix == 0.0 and stale.reason.startswith("[VIX stale")


def test_fast_path_zone_filter_reason_is_honest_when_vix_missing(monkeypatch, clock):
    """Same outcome as before for missing VIX (default 15 → skip SENSEX/BANKNIFTY),
    but the reason no longer claims a reading."""
    import asyncio
    import datetime as _dt

    from autotrade.services.fast_orders import FastExecEngine

    monkeypatch.setattr("django.utils.timezone.now",
                        lambda: _dt.datetime(2026, 9, 8, 5, 30, tzinfo=_dt.timezone.utc))
    monkeypatch.setattr("traps.cvd_engine.get_gex", lambda _i: {})

    class P:
        paper_mode = True; enabled = True; broker = "upstox"; upstox_access_token = ""
        lots_per_trade = 1; min_confidence = "LOW"; max_open_trades = 5; virtual_balance = 1e6
        trading_capital = 0; user = SimpleNamespace(username="vixz", id=9, pk=9); username = "vixz"
        def can_trade(self): return True, ""
        def within_loss_limit(self): return True
        def index_list(self): return ["SENSEX", "NIFTY", "BANKNIFTY"]
        def save(self, *a, **k): pass

    class DB:
        objects = None
        def filter(self, *a, **k): return self
        def count(self): return 0
        def exists(self): return False
        def first(self): return None
    db = DB(); db.objects = db
    monkeypatch.setattr("autotrade.models.AutoTrade", db)

    def run(payload):
        monkeypatch.setattr("optionchain.data_cache.get", lambda _i, **k: payload)
        return asyncio.run(FastExecEngine().execute_for_user(
            profile=P(), instrument_key="BSE_FO|1", lot_size=20, index="SENSEX", strike=72500,
            option_type="CE", entry_lo=450.0, sl_price=400.0, target_price=520.0, signal_ref="T"))

    missing = run({"vix": 0.0, "vix_status": "unavailable"})
    assert missing.skip_reason.startswith("VIX unavailable") and "no-man" in missing.skip_reason
    real = run(V.payload_fields(V.reading(16.2, "upstox", T0)))
    assert real.skip_reason.startswith("VIX no-man zone 16.2")
