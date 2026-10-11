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

from accounts.tasks import _check_intraday_sl_hit, _live_strike_ltp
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

    def test_accepts_matching_expiry_and_instrument(self, monkeypatch):
        monkeypatch.setattr(
            "optionchain.data_cache.get",
            lambda index: {
                "source": "upstox",
                "data_source": "upstox",
                "expiry": "29-Sep-2026",
                "chain": {
                    23600: {
                        "expiry": "29-Sep-2026",
                        "ce": 45.25,
                        "call_instrument_key": "NSE_FO|12345",
                    }
                },
            },
        )
        monkeypatch.setattr("optionchain.data_cache.get_age", lambda index: 1.0)
        assert (
            _live_strike_ltp(
                "NIFTY",
                23600,
                "CE",
                expiry="2026-09-29",
                instrument_key="NSE_FO|12345",
            )
            == 45.25
        )

    def test_rejects_expiry_rollover(self, monkeypatch):
        monkeypatch.setattr(
            "optionchain.data_cache.get",
            lambda index: {
                "source": "upstox",
                "expiry": "06-Oct-2026",
                "chain": {23600: {"ce": 45.25, "call_instrument_key": "NSE_FO|12345"}},
            },
        )
        monkeypatch.setattr("optionchain.data_cache.get_age", lambda index: 1.0)
        assert (
            _live_strike_ltp(
                "NIFTY",
                23600,
                "CE",
                expiry="2026-09-29",
                instrument_key="NSE_FO|12345",
            )
            is None
        )

    def test_rejects_instrument_mismatch(self, monkeypatch):
        monkeypatch.setattr(
            "optionchain.data_cache.get",
            lambda index: {
                "source": "upstox",
                "data_source": "upstox",
                "expiry": "29-Sep-2026",
                "chain": {23600: {"ce": 45.25, "call_instrument_key": "NSE_FO|other"}},
            },
        )
        monkeypatch.setattr("optionchain.data_cache.get_age", lambda index: 1.0)
        assert (
            _live_strike_ltp(
                "NIFTY",
                23600,
                "CE",
                expiry="2026-09-29",
                instrument_key="NSE_FO|12345",
            )
            is None
        )

    def test_rejects_synthetic_chain(self, monkeypatch):
        monkeypatch.setattr(
            "optionchain.data_cache.get",
            lambda index: {
                "source": "synthetic",
                "chain": {23600: {"ce": 45.25}},
            },
        )
        assert _live_strike_ltp("NIFTY", 23600, "CE") is None

    def test_requires_identity_when_requested(self, monkeypatch):
        monkeypatch.setattr(
            "optionchain.data_cache.get",
            lambda index: {"chain": {23600: {"ce": 45.25}}},
        )
        assert _live_strike_ltp("NIFTY", 23600, "CE", require_identity=True) is None
        assert (
            _live_strike_ltp(
                "NIFTY",
                23600,
                "CE",
                expiry="2026-09-29",
                require_identity=True,
            )
            is None
        )
        assert (
            _live_strike_ltp(
                "NIFTY",
                23600,
                "CE",
                instrument_key="NSE_FO|12345",
                require_identity=True,
            )
            is None
        )

    def test_rejects_unsourced_payload_when_identity_required(self, monkeypatch):
        monkeypatch.setattr(
            "optionchain.data_cache.get",
            lambda index: {
                "chain": {
                    23600: {
                        "expiry": "29-Sep-2026",
                        "ce": 45.25,
                        "call_instrument_key": "NSE_FO|12345",
                    }
                }
            },
        )
        assert (
            _live_strike_ltp(
                "NIFTY",
                23600,
                "CE",
                expiry="2026-09-29",
                instrument_key="NSE_FO|12345",
                require_identity=True,
            )
            is None
        )

    def test_rejects_stale_explicit_source(self, monkeypatch):
        monkeypatch.setattr(
            "optionchain.data_cache.get",
            lambda index: {
                "source": "upstox",
                "data_source": "upstox",
                "chain": {23600: {"ce": 45.25}},
            },
        )
        monkeypatch.setattr("optionchain.data_cache.get_age", lambda index: 181.0)
        assert _live_strike_ltp("NIFTY", 23600, "CE") is None

    def test_rejects_unknown_explicit_source(self, monkeypatch):
        monkeypatch.setattr(
            "optionchain.data_cache.get",
            lambda index: {
                "source": "scraped",
                "data_source": "scraped",
                "chain": {23600: {"ce": 45.25}},
            },
        )
        assert _live_strike_ltp("NIFTY", 23600, "CE") is None


class TestIntradayStopWindow:
    @staticmethod
    def _signal(generated_at):
        from datetime import date
        from types import SimpleNamespace

        return SimpleNamespace(
            index="NIFTY",
            direction="CE",
            strike=22800,
            stop_loss=40.0,
            vix=15.0,
            generated_at=generated_at,
            expiry=date(2026, 9, 29),
        )

    @staticmethod
    def _patch_bars(monkeypatch, lows):
        import pandas as pd

        index = pd.DatetimeIndex(
            [
                "2026-09-25 09:20:00+05:30",
                "2026-09-25 13:25:00+05:30",
                "2026-09-25 13:30:00+05:30",
            ]
        )
        frame = pd.DataFrame(
            {
                "Low": lows,
                "High": [24000.0, 23080.0, 23090.0],
            },
            index=index,
        )
        monkeypatch.setattr("yfinance.download", lambda *args, **kwargs: frame)
        monkeypatch.setattr(
            "optionchain.services._bs_price",
            lambda spot, strike, *args: (
                max(0.0, spot - strike),
                max(0.0, strike - spot),
                0.0,
            ),
        )

    def test_ignores_pre_signal_breach(self, monkeypatch):
        import datetime as dt

        import pytz

        generated_at = pytz.timezone("Asia/Kolkata").localize(
            dt.datetime(2026, 9, 25, 13, 22)
        )
        self._patch_bars(monkeypatch, [22000.0, 23050.0, 23060.0])

        hit, price = _check_intraday_sl_hit(
            self._signal(generated_at), generated_at.date()
        )

        assert hit is False
        assert price == 250.0

    def test_detects_post_signal_breach(self, monkeypatch):
        import datetime as dt

        import pytz

        generated_at = pytz.timezone("Asia/Kolkata").localize(
            dt.datetime(2026, 9, 25, 13, 22)
        )
        self._patch_bars(monkeypatch, [22000.0, 22830.0, 22840.0])

        hit, price = _check_intraday_sl_hit(
            self._signal(generated_at), generated_at.date()
        )

        assert hit is True
        assert price == 30.0

    def test_legacy_signal_without_expiry_fails_closed(self, monkeypatch):
        import datetime as dt

        import pytz

        generated_at = pytz.timezone("Asia/Kolkata").localize(
            dt.datetime(2026, 9, 25, 13, 22)
        )
        signal = self._signal(generated_at)
        signal.expiry = None
        monkeypatch.setattr(
            "yfinance.download",
            lambda *args, **kwargs: (_ for _ in ()).throw(
                AssertionError("legacy signal must not infer an expiry")
            ),
        )

        assert _check_intraday_sl_hit(signal, generated_at.date()) == (False, None)


@pytest.mark.django_db
def test_live_resolution_never_uses_another_strike_premium(monkeypatch):
    import datetime as dt

    import pytz

    from accounts.models import TradeSignal
    from accounts.tasks import track_live_signal_outcomes

    now = pytz.timezone("Asia/Kolkata").localize(
        dt.datetime(2026, 9, 25, 12, 0)
    )
    signal = TradeSignal.objects.create(
        index="NIFTY",
        direction="PE",
        confidence="HIGH",
        confidence_score=80,
        spot=23600,
        atm=23600,
        strike=23600,
        expiry=dt.date(2026, 9, 29),
        instrument_key="NSE_FO|12345",
        entry_lo=90.0,
        entry_hi=100.0,
        target1=120.0,
        target2=140.0,
        stop_loss=70.0,
        pcr=1.0,
        vix=15.0,
    )
    TradeSignal.objects.filter(pk=signal.pk).update(
        generated_at=now - dt.timedelta(minutes=5)
    )
    monkeypatch.setattr("django.utils.timezone.now", lambda: now)
    monkeypatch.setattr(
        "optionchain.data_cache.get",
        lambda index: {
            "source": "upstox",
            "expiry": "29-Sep-2026",
            "chain": {
                23600: {"pe": 500.0, "put_instrument_key": "NSE_FO|other"}
            },
            "signal": {"premium": 500.0},
        },
    )
    monkeypatch.setattr("optionchain.data_cache.get_age", lambda index: 1.0)

    track_live_signal_outcomes()

    signal.refresh_from_db()
    assert signal.outcome == "PENDING"


@pytest.mark.django_db
def test_eod_resolution_keeps_signal_without_contract_identity_pending(monkeypatch):
    from accounts.models import TradeSignal
    from accounts.tasks import resolve_signal_outcomes

    signal = TradeSignal.objects.create(
        index="NIFTY",
        direction="CE",
        confidence="HIGH",
        confidence_score=80,
        spot=23600,
        atm=23600,
        strike=23600,
        entry_lo=90.0,
        entry_hi=100.0,
        target1=120.0,
        target2=140.0,
        stop_loss=70.0,
        pcr=1.0,
        vix=15.0,
    )
    monkeypatch.setattr(
        "optionchain.services._next_expiry",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("expiry must not be inferred")
        ),
    )
    monkeypatch.setattr(
        "optionchain.services._fetch_live_spot_and_vix",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("market data must not be used without identity")
        ),
    )

    result = resolve_signal_outcomes()

    signal.refresh_from_db()
    assert result.startswith("Resolved 0 signals")
    assert signal.outcome == "PENDING"
    assert "exact contract identity is missing" in signal.resolution_note


@pytest.mark.django_db
def test_eod_resolution_requires_fresh_exact_ltp_for_current_signal(monkeypatch):
    import datetime as dt

    from django.utils import timezone

    from accounts.models import TradeSignal
    from accounts.tasks import resolve_signal_outcomes

    signal = TradeSignal.objects.create(
        index="NIFTY",
        direction="CE",
        confidence="HIGH",
        confidence_score=80,
        spot=23600,
        atm=23600,
        strike=23600,
        expiry=timezone.localdate() + dt.timedelta(days=4),
        instrument_key="NSE_FO|12345",
        entry_lo=90.0,
        entry_hi=100.0,
        target1=120.0,
        target2=140.0,
        stop_loss=70.0,
        pcr=1.0,
        vix=15.0,
    )
    monkeypatch.setattr(
        "optionchain.services._fetch_live_spot_and_vix",
        lambda index: (23600.0, 15.0),
    )
    monkeypatch.setattr("accounts.tasks._live_strike_ltp", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        "optionchain.services._bs_price",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("current-day resolution must not use a model premium")
        ),
    )
    monkeypatch.setattr(
        "accounts.tasks._check_intraday_sl_hit",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("intraday check must follow exact LTP")
        ),
    )

    result = resolve_signal_outcomes()

    signal.refresh_from_db()
    assert result.startswith("Resolved 0 signals")
    assert signal.outcome == "PENDING"
    assert "exact-contract LTP was unavailable" in signal.resolution_note


@pytest.mark.django_db
def test_scalp_auto_expiry_requires_exact_ltp(monkeypatch):
    import datetime as dt

    import pytz

    from accounts.models import TradeSignal
    from accounts.tasks import track_live_signal_outcomes

    now = pytz.timezone("Asia/Kolkata").localize(
        dt.datetime(2026, 9, 25, 12, 0)
    )
    signal = TradeSignal.objects.create(
        index="NIFTY",
        direction="CE",
        signal_type="SCALP",
        strategy_source="SCALP",  # the 15-min hold belongs to the SCALP engine
        confidence="HIGH",
        confidence_score=80,
        spot=23600,
        atm=23600,
        strike=23600,
        expiry=dt.date(2026, 9, 29),
        instrument_key="NSE_FO|12345",
        entry_lo=90.0,
        entry_hi=100.0,
        target1=120.0,
        target2=140.0,
        stop_loss=70.0,
        pcr=1.0,
        vix=15.0,
    )
    TradeSignal.objects.filter(pk=signal.pk).update(
        generated_at=now - dt.timedelta(minutes=20)
    )
    monkeypatch.setattr("django.utils.timezone.now", lambda: now)
    monkeypatch.setattr("accounts.tasks._live_strike_ltp", lambda *args, **kwargs: None)

    track_live_signal_outcomes()

    signal.refresh_from_db()
    assert signal.outcome == "PENDING"
    assert signal.exit_price is None


@pytest.mark.django_db
def test_scalp_auto_expiry_uses_verified_ltp(monkeypatch):
    import datetime as dt

    import pytz

    from accounts.models import TradeSignal
    from accounts.tasks import track_live_signal_outcomes

    now = pytz.timezone("Asia/Kolkata").localize(
        dt.datetime(2026, 9, 25, 12, 0)
    )
    signal = TradeSignal.objects.create(
        index="NIFTY",
        direction="CE",
        signal_type="SCALP",
        strategy_source="SCALP",  # the 15-min hold belongs to the SCALP engine
        confidence="HIGH",
        confidence_score=80,
        spot=23600,
        atm=23600,
        strike=23600,
        expiry=dt.date(2026, 9, 29),
        instrument_key="NSE_FO|12345",
        entry_lo=90.0,
        entry_hi=100.0,
        target1=120.0,
        target2=140.0,
        stop_loss=70.0,
        pcr=1.0,
        vix=15.0,
    )
    TradeSignal.objects.filter(pk=signal.pk).update(
        generated_at=now - dt.timedelta(minutes=20)
    )
    monkeypatch.setattr("django.utils.timezone.now", lambda: now)
    monkeypatch.setattr("accounts.tasks._live_strike_ltp", lambda *args, **kwargs: 95.0)

    track_live_signal_outcomes()

    signal.refresh_from_db()
    assert signal.outcome == "EXPIRED"
    assert signal.exit_price == 95.0
    assert signal.pnl_pct == 0.0
    assert "Exit ₹95" in signal.resolution_note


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