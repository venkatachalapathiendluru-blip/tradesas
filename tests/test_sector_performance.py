"""
Tests for the live sectoral-index performance strip on the war room.

Covers both halves of the feature:

  A. ``optionchain.upstox.fetch_sector_performance`` — the Upstox HTTP boundary
     (batched /market-quote/quotes call, net_change parsing, sorting).
  B. ``marketdata.views._fetch_sector_performance`` — the cached view wrapper
     that decorates rows with the colour/strength fields the template renders.

Only the HTTP boundary and the cache are mocked; no network, no broker, no DB.
"""
import pytest
from django.core.cache import cache
from unittest import mock


class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class _FakeSession:
    """Captures the request so we can assert the batching contract."""

    def __init__(self, payload):
        self._payload = payload
        self.calls = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append({"url": url, "params": params or [], "headers": headers or {}})
        return _FakeResponse(self._payload)


def _quote(ltp, net_change, close=None):
    return {
        "last_price": ltp,
        "net_change": net_change,
        "ohlc": {"close": close if close is not None else ltp},
    }


def _payload(data):
    return {"status": "success", "data": data}


def _fetch(payload, token="test-token"):
    """Run the REAL fetch_sector_performance with only HTTP mocked."""
    from optionchain import upstox as _up

    sess = _FakeSession(payload)
    with mock.patch("optionchain.upstox.get_access_token", return_value=token), \
         mock.patch("optionchain.upstox._session", return_value=sess):
        rows = _up.fetch_sector_performance()
    return rows, sess


# ── A. Upstox sector quote parsing ───────────────────────────────────────────
def test_sector_parses_and_sorts_best_first():
    rows, _ = _fetch(
        _payload(
            {
                "NSE_INDEX:Nifty Bank": _quote(55000, 500),
                "NSE_INDEX:Nifty IT": _quote(28000, -140),
                "NSE_INDEX:Nifty Metal": _quote(12500, 250),
            }
        )
    )
    assert [r["label"] for r in rows] == ["Metal", "Bank", "IT"]


def test_sector_change_pct_uses_net_change_base():
    # prev_close = ltp - net_change = 55000 - 500 = 54500 -> 0.92%
    rows, _ = _fetch(_payload({"NSE_INDEX:Nifty Bank": _quote(55000, 500)}))
    assert rows[0]["change_pct"] == pytest.approx(0.92, abs=0.01)
    assert rows[0]["change"] == 500.0
    assert rows[0]["ltp"] == 55000.0


def test_sector_negative_change_pct():
    # prev_close = 28000 - (-560) = 28560 -> -1.96%
    rows, _ = _fetch(_payload({"NSE_INDEX:Nifty IT": _quote(28000, -560)}))
    assert rows[0]["change_pct"] == pytest.approx(-1.96, abs=0.01)


def test_sector_batches_every_symbol_in_one_call():
    from optionchain import upstox as _up

    rows, sess = _fetch(_payload({}))
    assert len(sess.calls) == 1, "must be a single batched quotes call"
    assert len(sess.calls[0]["params"]) == len(_up.SECTOR_INDICES)
    assert all(p[0] == "symbol" for p in sess.calls[0]["params"])


def test_sector_skips_missing_and_zero_price_symbols():
    rows, _ = _fetch(
        _payload(
            {
                "NSE_INDEX:Nifty Bank": _quote(55000, 500),
                "NSE_INDEX:Nifty IT": {"last_price": None, "net_change": None},
                "NSE_INDEX:Nifty Auto": _quote(0, 0),
            }
        )
    )
    assert [r["label"] for r in rows] == ["Bank"]


def test_sector_unauthenticated_returns_empty():
    rows, _ = _fetch(_payload({"NSE_INDEX:Nifty Bank": _quote(55000, 500)}), token=None)
    assert rows == []


def test_sector_api_error_returns_empty_not_partial():
    payload = {"status": "error", "errors": [{"errorCode": "X", "message": "boom"}]}
    rows, _ = _fetch(payload)
    assert rows == []


def test_sector_falls_back_to_ohlc_close_when_prev_close_is_zero():
    # ltp == net_change means prev_close collapses to 0; recover from ohlc.close.
    rows, _ = _fetch(
        _payload({"NSE_INDEX:Nifty Bank": _quote(55000, 55000, close=55000)})
    )
    assert rows[0]["change_pct"] == 0.0


def test_sector_network_error_returns_empty():
    from optionchain import upstox as _up

    boom = mock.Mock()
    boom.get.side_effect = RuntimeError("network down")
    with mock.patch("optionchain.upstox.get_access_token", return_value="t"), \
         mock.patch("optionchain.upstox._session", return_value=boom):
        assert _up.fetch_sector_performance() == []


# ── B. Cached view wrapper → template contract ───────────────────────────────
def _view_rows(upstox_rows):
    from marketdata import views as _v

    cache.delete("sector_perf_v1")
    with mock.patch(
        "optionchain.upstox.fetch_sector_performance", return_value=upstox_rows
    ):
        return _v._fetch_sector_performance()


@pytest.fixture(autouse=True)
def _clean_sector_cache():
    cache.delete("sector_perf_v1")
    yield
    cache.delete("sector_perf_v1")


def test_view_wrapper_maps_all_template_fields():
    rows = _view_rows(
        [
            {"key": "METAL", "label": "Metal", "symbol": "Nifty Metal",
             "ltp": 12500.0, "change": 250.0, "change_pct": 0.86},
        ]
    )
    assert len(rows) == 1
    tile = rows[0]
    for field in ("key", "label", "symbol", "ltp", "change", "change_pct",
                  "trend", "color", "strength_pct"):
        assert field in tile, f"template needs '{field}'"
    assert tile["trend"] == "▲"
    assert tile["color"] == "bull"
    assert tile["strength_pct"] == 43  # 0.86% of the 2% cap


def test_view_wrapper_negative_trend_and_colour():
    rows = _view_rows(
        [{"key": "IT", "label": "IT", "symbol": "Nifty IT",
          "ltp": 28000.0, "change": -560.0, "change_pct": -1.96}]
    )
    assert rows[0]["trend"] == "▼"
    assert rows[0]["color"] == "bear"


def test_view_wrapper_flat_sector_is_neutral():
    rows = _view_rows(
        [{"key": "AUTO", "label": "Auto", "symbol": "Nifty Auto",
          "ltp": 100.0, "change": 0.0, "change_pct": 0.0}]
    )
    assert rows[0]["color"] == "neutral"
    assert rows[0]["trend"] == "—"


def test_view_wrapper_strength_caps_at_100():
    rows = _view_rows(
        [{"key": "METAL", "label": "Metal", "symbol": "Nifty Metal",
          "ltp": 100.0, "change": 9.0, "change_pct": 9.0}]
    )
    assert rows[0]["strength_pct"] == 100


def test_view_wrapper_downstream_error_degrades_to_empty():
    from marketdata import views as _v

    with mock.patch(
        "optionchain.upstox.fetch_sector_performance",
        side_effect=RuntimeError("boom"),
    ):
        assert _v._fetch_sector_performance() == []


def test_view_wrapper_empty_result_is_not_cached_as_a_hit():
    from marketdata import views as _v

    with mock.patch("optionchain.upstox.fetch_sector_performance", return_value=[]):
        assert _v._fetch_sector_performance() == []
    # A failure must never be cached as a hit, or the strip would stay dead
    # for the full TTL after a single transient Upstox error.
    assert cache.get("sector_perf_v1") is None
    with mock.patch(
        "optionchain.upstox.fetch_sector_performance",
        return_value=[{"key": "BANK", "label": "Bank", "symbol": "Nifty Bank",
                       "ltp": 1.0, "change": 1.0, "change_pct": 1.0}],
    ):
        assert len(_v._fetch_sector_performance()) == 1


def test_view_wrapper_second_call_is_served_from_cache():
    from marketdata import views as _v

    with mock.patch(
        "optionchain.upstox.fetch_sector_performance",
        return_value=[{"key": "BANK", "label": "Bank", "symbol": "Nifty Bank",
                       "ltp": 1.0, "change": 1.0, "change_pct": 1.0}],
    ) as m:
        _v._fetch_sector_performance()
        _v._fetch_sector_performance()
        assert m.call_count == 1, "cache hit must avoid a second Upstox call"