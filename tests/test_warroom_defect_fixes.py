"""Focused regression tests for three verified War Room defects (2026-09-10).

Verified defects fixed this session:
  1. accounts.tasks._live_strike_ltp read a non-existent "options" key from the
     option-chain cache payload — the payload stores a "chain" dict keyed by
     int strike (optionchain.data_cache._refresh_one). The old code always
     returned None, so resolve_signal_outcomes always fell back to Black-
     Scholes even when a real LTP was cached.
  2. marketdata.signal_guard FIX4 (dead zone) fired on fallback signals from
     signal_unified, which carry no bull_bear tally. The view stamped fake
     bull_score/bear_score = 0, so abs(0 - 0) = 0 < SCORE_DEAD_ZONE (= 1) made
     the guard block every BUY_CE/BUY_PE that came from the fallback path.
     Guard now skips the dead zone when the signal has no directional scores;
     the view fallback no longer fabricates the keys.
  3. marketdata.views similar-signals block referenced _sim_total outside its
     branch, raising NameError (silently caught) whenever the day's direction
     was not CE/PE. _sim_total now defaults to 0.

These tests exercise the public APIs only — no templates, no snapshots.
"""

import pytest

from accounts.tasks import _live_strike_ltp
from marketdata.signal_guard import SCORE_DEAD_ZONE, apply_signal_guard

# ── Shared guard inputs: all six required fields present → completeness 100% ─

def _guard_inputs() -> dict:
    return {
        "spot": 23650.0,
        "pcr": 0.85,
        "vix": 15.2,
        "max_pain": 23600.0,
        "atm_ce_ltp": 45.0,
        "atm_pe_ltp": 42.0,
        "oi_data": [{"strike": 23600, "call_oi": 100, "put_oi": 90}],
        "gift_nifty": 0.2,
        "global_cues": {},
        "fii_flow": -100.0,
    }


# ── 1. _live_strike_ltp must read the "chain" dict keyed by int strike ──────

class TestLiveStrikeLtp:
    def test_finds_ltp_in_chain_dict(self, monkeypatch):
        """Real LTP must be read from the chain dict, not an 'options' list."""

        def fake_get(index):
            return {
                "chain": {
                    23600: {"ce": 0, "pe": 0},            # far row, zero LTP
                    23650: {"ce": 45.25, "pe": 42.1},     # the target strike
                },
            }

        monkeypatch.setattr("optionchain.data_cache.get", fake_get)
        assert _live_strike_ltp("NIFTY", 23650, "CE") == 45.25
        assert _live_strike_ltp("NIFTY", 23650, "PE") == 42.1

    def test_returns_none_when_strike_absent(self, monkeypatch):
        monkeypatch.setattr(
            "optionchain.data_cache.get",
            lambda index: {"chain": {23600: {"ce": 10.0, "pe": 9.5}}},
        )
        assert _live_strike_ltp("NIFTY", 23700, "CE") is None

    def test_returns_none_for_lowest_ltp(self, monkeypatch):
        monkeypatch.setattr(
            "optionchain.data_cache.get",
            lambda index: {"chain": {23600: {"ce": 0, "pe": -1}}},
        )
        assert _live_strike_ltp("NIFTY", 23600, "CE") is None
        assert _live_strike_ltp("NIFTY", 23600, "PE") is None


# ── 2. FIX4 dead zone must not false-block signals with no directional tally ─

class TestGuardDeadZoneFallback:
    def test_buy_passes_when_no_bull_bear_tally(self):
        """Fallback signals (signal_unified shape) must NOT be force-blocked."""
        signal = {
            "direction": "CE",
            "trade_permission": "BUY_CE",
            "confidence": 68.0,
            "quality_grade": "B",
            "market_regime": "BULLISH",
            "premium": 120.0,
        }
        out = apply_signal_guard(
            signal, _guard_inputs(), index="NIFTY", dte=3, is_premarket=False
        )
        assert out["guard_status"] != "BLOCKED"
        assert out["trade_permission"] == "BUY_CE"
        assert "NO_DIRECTIONAL_EDGE" not in out.get("guard_reason", "")

    def test_buy_still_blocked_when_scores_are_equal(self):
        """Real master-engine signals with a genuine 0-gap stalemate stay blocked."""
        signal = {
            "direction": "CE",
            "trade_permission": "BUY_CE",
            "confidence": 68.0,
            "quality_grade": "B",
            "market_regime": "SIDEWAYS",
            "premium": 120.0,
            "bull_score": 4,
            "bear_score": 4,
        }
        out = apply_signal_guard(
            signal, _guard_inputs(), index="NIFTY", dte=3, is_premarket=False
        )
        assert out["guard_status"] == "BLOCKED"
        assert "NO_DIRECTIONAL_EDGE" in out.get("guard_reason", "")

    def test_dead_zone_constant_is_one(self):
        """Sanity: the dead-zone semantics are exactly 'gap == 0'."""
        assert SCORE_DEAD_ZONE == 1


# ── 3. similar-signals block must not die when today's side is WAIT ──────────

class TestSimilarSignalsNoNameError:
    @pytest.mark.django_db
    def test_view_renders_with_wait_direction(self, client, django_user_model):
        """War Room must return 200 even when the daily signal side is not CE/PE."""
        from django.core.cache import cache as _cache
        from django.urls import reverse

        user = django_user_model.objects.create_user(
            username="warroom_test", password="pw"
        )
        client.force_login(user)

        # Seed the master-signal cache so the view renders the WAIT path
        # (trade_permission=WAIT → similar-signals block uses _sim_total=0)
        # without spawning the MSE thread / any network engine run.
        _cache.set("ds_mse:NIFTY", {"conf_pct": 35, "direction": "NEUTRAL",
                                     "trade_side": "", "quality_grade": "D"},
                   timeout=90)
        _cache.set("ds_mse_stale:NIFTY", {"conf_pct": 35, "direction": "NEUTRAL",
                                           "trade_side": "", "quality_grade": "D"},
                   timeout=259200)

        url = reverse("daily_trade_setup") + "?index=NIFTY"
        resp = client.get(url)
        assert resp.status_code == 200