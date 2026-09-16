"""Regression tests for the Signal Authority & Direction fixes (2026-09-15).

Two approved fixes are pinned here:

  FIX C — 1Y-History sign inversion in `_build_hist_signal`.
    The BEARISH branch passed `-_W["regime"]` (i.e. -5) as weight_override.
    `_sig()` computes score = w for BULLISH / -w for BEARISH, so
    -(-5) = +5: a BEARISH 1Y history pushed the net score TOWARD BULLISH/CE.
    Now it passes `_W["regime"]`, so BEARISH genuinely scores -5.

  FIX D — War Room page-view autosave REMOVED (single consumer, not producer).
    `unified_daily_setup` used to persist TREND/MAIN TradeSignal rows with a
    weaker gate than the canonical Celery path (e.g. no DTE-2/3 ≥70% caution).
    Proved defect: 2026-09-15 SENSEX CE conf 65 was rejected canonically at
    09:50, then the page persisted id 935 at 09:52:29. The page must never
    create or alter signal history; it only renders the canonical signal.
"""

import datetime as _dt

import pytest

from django.urls import reverse

from marketdata import master_signal_engine as _mse


# ── FIX C: _build_hist_signal sign correctness ───────────────────────────────

_BULL_HIST = {
    "ema_trend": "BULLISH",
    "fii_trend": "BULLISH",
    "vix_regime": "NORMAL",
    "w52_pct": 70.0,
    "w52_high": 25000.0,
    "w52_low": 21000.0,
    "ema20": 23800.0,
    "ema50": 23400.0,
    "ema200": 22800.0,
    "nearest_resistance": 24000.0,
    "nearest_support": 23500.0,
    "vix_pct": 30.0,
    "fii_5d": 1800.0,
}

_BEAR_HIST = {
    "ema_trend": "BEARISH",
    "fii_trend": "BEARISH",
    "vix_regime": "EXPENSIVE",
    "w52_pct": 30.0,
    "w52_high": 25000.0,
    "w52_low": 21000.0,
    "ema20": 22800.0,
    "ema50": 23200.0,
    "ema200": 23800.0,
    "nearest_resistance": 23600.0,
    "nearest_support": 22800.0,
    "vix_pct": 80.0,
    "fii_5d": -2200.0,
}

_NEUT_HIST = {
    "ema_trend": "NEUTRAL",
    "fii_trend": "NEUTRAL",
    "vix_regime": "NORMAL",
    "w52_pct": 50.0,
    "w52_high": 25000.0,
    "w52_low": 21000.0,
    "ema20": 23500.0,
    "ema50": 23500.0,
    "ema200": 23400.0,
    "nearest_resistance": 23800.0,
    "nearest_support": 23300.0,
    "vix_pct": 60.0,
    "fii_5d": 100.0,
}


def test_hist_bullish_scores_positive():
    out = _mse._build_hist_signal(_BULL_HIST, 23650.0)
    assert out is not None
    assert out["bias"] == "BULLISH"
    assert out["weight"] == _mse._W["regime"]
    assert out["score"] == _mse._W["regime"]


def test_hist_bearish_scores_negative():
    """Regression for FIX C — BEARISH must push net score DOWN (toward PE), not up."""
    out = _mse._build_hist_signal(_BEAR_HIST, 23650.0)
    assert out is not None
    assert out["bias"] == "BEARISH"
    assert out["weight"] == _mse._W["regime"]
    assert out["score"] == -_mse._W["regime"]
    assert out["score"] < 0


def test_hist_neutral_scores_zero():
    out = _mse._build_hist_signal(_NEUT_HIST, 23650.0)
    assert out is not None
    assert out["bias"] == "NEUTRAL"
    assert out["score"] == 0


def test_hist_none_and_empty_safe():
    assert _mse._build_hist_signal(None, 23650.0) is None
    assert _mse._build_hist_signal({}, 23650.0) is None


# ── FIX D: page-view autosave is gone (source contract) ──────────────────────

def test_unified_daily_setup_no_longer_contains_autosave():
    """The removed page-view autosave identifiers must not exist in views.py."""
    views_src = open("marketdata/views.py").read()
    assert "_TS_save.objects.create" not in views_src
    assert "_autosave_signal_id" not in views_src
    assert "autosave main signal failed" not in views_src
    # The retained market-hours derivation is still present (used by the
    # hero-card PENDING sync + secondary source persistence blocks).
    assert "570 <= _save_mins <= 915" in views_src
    assert '"market_save_ok": _market_save_ok' in views_src


def test_market_save_ok_still_computed_in_view(monkeypatch):
    """The retained derivation computes the same window the old autosave used."""
    src = open("marketdata/views.py").read()
    assert "_market_save_ok = _now_ist.weekday() < 5 and 570 <= _save_mins <= 915" in src


# ── FIX D: behavioral — requesting the War Room creates NO TREND signal ──────

def _strong_bullish_mse():
    """A master-engine payload that would have passed the OLD autosave gate:
    conf 70 ≥ 62, premium ≥ 30, BULLISH, CE, dte away from expiry blocks."""
    return {
        "conf_pct": 70,
        "confidence": 70.0,
        "direction": "BULLISH",
        "trade_side": "CE",
        "quality_grade": "B",
        "premium": 45.5,
        "spot": 23650.0,
        "vix": 15.2,
        "pcr": 0.85,
        "dte": 5,
        "entry_lo": 45.5,
        "entry_hi": 48.0,
        "stop_loss": 34.5,
        "target1": 61.0,
        "target2": 76.0,
        "bull_score": 4,
        "bear_score": 2,
        "net_score": 3,
        "action_message": "",
        "no_trade_reason": "",
        "outputs_override": {},
    }


@pytest.mark.django_db
class TestWarRoomDoesNotCreateSignals:
    """Regression for the id-935 page-view autosave (Fix D).

    Pattern mirrors tests/test_warroom_defect_fixes.py::TestSimilarSignalsNoNameError:
    seed the master-signal cache so the view takes its breadcrumb path without
    spawning the MSE thread / any live engine run, then GET the page. NO
    monkeypatch on optionchain/marketdata modules — dotted-path patches deadlock
    under pytest assertion rewriting while importing pandas-heavy modules.
    """

    @staticmethod
    def _seed_mse_cache(await_sig):
        from django.core.cache import cache as _cache

        _cache.set("ds_mse:NIFTY", await_sig, 90)
        _cache.set("ds_mse_stale:NIFTY", await_sig, 259200)

    def _assert_no_canonical_row(self):
        from accounts.models import TradeSignal

        assert not TradeSignal.objects.filter(
            index="NIFTY", strategy_source="TREND", signal_type="MAIN"
        ).exists()

    def test_request_does_not_persist_trend_signal(self, client, django_user_model):
        """A payload that WOULD have passed the old autosave gate (conf 70 ≥ 62,
        premium ≥ 30, BULLISH/CE) must NOT persist a TREND/MAIN row — the page
        is a consumer, not a producer."""
        from accounts.models import TradeSignal

        user = django_user_model.objects.create_user(username="warroom_autosave", password="pw")
        client.force_login(user)

        self._assert_no_canonical_row()
        self._seed_mse_cache(_strong_bullish_mse())

        url = reverse("daily_trade_setup") + "?index=NIFTY"
        resp = client.get(url)
        assert resp.status_code == 200
        resp2 = client.get(url)  # refresh — must also not create
        assert resp2.status_code == 200

        self._assert_no_canonical_row()
        assert TradeSignal.objects.filter(index="NIFTY",
                                          strategy_source="TREND").count() == 0

    def test_wait_signal_creates_nothing(self, client, django_user_model):
        """No canonical signal → the page shows WAIT and still creates no DB row."""
        from accounts.models import TradeSignal

        user = django_user_model.objects.create_user(
            username="warroom_wait_nocreate", password="pw"
        )
        client.force_login(user)

        self._assert_no_canonical_row()
        self._seed_mse_cache({"conf_pct": 35, "direction": "NEUTRAL",
                              "trade_side": "", "quality_grade": "D"})

        resp = client.get(reverse("daily_trade_setup") + "?index=NIFTY")
        assert resp.status_code == 200

        self._assert_no_canonical_row()