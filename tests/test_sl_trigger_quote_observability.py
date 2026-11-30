"""
SL / TARGET trigger-quote observability tests.

Validates that the 12 new forensic-telemetry fields on AutoTrade are
persisted (or left NULL) exactly as specified:

  1. Every quote-driven close (SL / TRAIL_SL / TARGET / TIMESTOP / DRAWDOWN)
     receives the FULL meta dict that _ltp_and_quote returned for that tick.
  2. Closes without a genuine quote (EOD / MANUAL / reconciler) leave ALL
     telemetry fields at their default NULL/blank.
  3. move-extremes (max_favorable_ltp / max_adverse_ltp) are tracked for
     each monitor tick and only saved when a new extreme occurs.
  4. Bid/ask/mid are computed only from genuinely-available data; absent
     values are NULL — never invented.
  5. Trade-296 regression: the FIRST accepted trigger LTP (115.75, liveprice
     broker tick, below SL 116.24) is the one that gets persisted. A later
     snapshot above SL does NOT overwrite it.

Read-only w.r.t. the production DB (Django test DB, transaction-rolled-back).
"""

from decimal import Decimal
from unittest.mock import patch

import pytest


# ── helpers ───────────────────────────────────────────────────────────────────

LIVE_META = {
    "source": "upstox",
    "data_source": "upstox",
    "instrument_key": "NSE_FO|46341",
    "ltp": 115.75,
    "bid": 115.50,
    "ask": 116.00,
    "mid": 115.75,
    "received_at": "2026-09-15T10:23:45+05:30",
    "age_s": 1.2,
    "provenance": "REAL_LIVE",
}

CACHE_META = {
    "source": "upstox",
    "data_source": "upstox",
    "instrument_key": "NSE_FO|46341",
    "ltp": 112.00,
    "bid": 111.50,
    "ask": 112.50,
    "mid": 112.00,
    "received_at": "",
    "age_s": 8.0,
    "provenance": "FRESH_CACHE",
}

BROKER_META = {
    "source": "broker",
    "data_source": "broker",
    "instrument_key": "NSE_FO|46341",
    "ltp": 114.00,
    "bid": None,
    "ask": None,
    "mid": None,
    "received_at": "",
    "age_s": None,
    "provenance": "REAL_LIVE",
}


def _make_trade(user, **kw):
    import datetime as _dt

    from autotrade.models import AutoTrade

    created_now = kw.pop("created_now", True)
    defaults = dict(
        index="NIFTY",
        strike=23300,
        option_type="PE",
        lots=1,
        lot_size=65,
        quantity=65,
        entry_price=Decimal("129.15"),
        sl_price=Decimal("116.24"),
        target_price=Decimal("142.07"),
        t1_price=None,
        paper_trade=True,
        product_type="MIS",
        status="OPEN",
        signal_ref="OBS_TEST",
        instrument_token="NSE_FO|46341",
    )
    defaults.update(kw)
    trade = AutoTrade.objects.create(user=user, **defaults)
    if not created_now:
        AutoTrade.objects.filter(pk=trade.pk).update(
            created_at=_dt.datetime.now(_dt.timezone.utc)
            - _dt.timedelta(minutes=50)
        )
        trade.refresh_from_db()
    return trade


def _run_check(trade, ltp, meta=None):
    from autotrade import tasks

    with patch.object(tasks, "_ltp_and_quote", return_value=(ltp, meta or {})):
        tasks._check_trade(trade)
    trade.refresh_from_db()


@pytest.fixture
def user_and_profile():
    from django.contrib.auth.models import User
    from autotrade.models import AutoTradeProfile

    user = User.objects.create_user("obs_user", password="testpass")
    profile, _ = AutoTradeProfile.objects.get_or_create(user=user)
    profile.paper_mode = True
    profile.enabled = False
    profile.virtual_balance = Decimal("100000.00")
    profile.save()
    return user, profile


# ── 1. SL close persists full telemetry ───────────────────────────────────────


@pytest.mark.django_db
class TestSLTriggerTelemetry:

    def test_sl_close_persists_trigger_ltp_and_source(self, user_and_profile):
        """SL exit stores the exact accepted trigger LTP and its source."""
        trade = _make_trade(user_and_profile[0])
        _run_check(trade, ltp=115.75, meta=LIVE_META)
        assert trade.status == "CLOSED"
        assert trade.exit_reason == "SL"
        assert float(trade.exit_trigger_ltp) == 115.75
        assert trade.exit_trigger_source == "upstox"
        assert trade.exit_trigger_provenance == "REAL_LIVE"
        assert trade.exit_trigger_instrument_key == "NSE_FO|46341"

    def test_sl_close_persists_bid_ask_mid(self, user_and_profile):
        """When the feed carries bid/ask, mid is computed and all three are stored."""
        trade = _make_trade(user_and_profile[0])
        _run_check(trade, ltp=115.75, meta=LIVE_META)
        assert float(trade.exit_trigger_bid) == 115.50
        assert float(trade.exit_trigger_ask) == 116.00
        assert float(trade.exit_trigger_mid) == 115.75

    def test_sl_close_persists_received_at_and_age(self, user_and_profile):
        """Feed received_at stamp and age_s are persisted verbatim."""
        trade = _make_trade(user_and_profile[0])
        _run_check(trade, ltp=115.75, meta=LIVE_META)
        assert trade.exit_trigger_received_at == "2026-09-15T10:23:45+05:30"
        assert abs(trade.exit_trigger_age_s - 1.2) < 0.01

    def test_sl_close_stores_correct_exit_price(self, user_and_profile):
        """SL exit price is the accepted trigger LTP — same byte as the decision."""
        trade = _make_trade(user_and_profile[0])
        _run_check(trade, ltp=115.75, meta=LIVE_META)
        assert float(trade.exit_price) == 115.75


# ── 2. Empty meta → NULL/blank telemetry (close with no accepted quote) ────────


@pytest.mark.django_db
class TestNullTelemetry:

    def test_close_with_empty_meta_leaves_fields_null(self, user_and_profile):
        """_close_trade with no meta dict leaves all 10 telemetry fields at defaults."""
        from autotrade import tasks

        trade = _make_trade(user_and_profile[0])
        tasks._close_trade(trade, 100.00, "SL", quote_meta=None)
        trade.refresh_from_db()
        assert trade.status == "CLOSED"
        assert trade.exit_trigger_ltp is None
        assert trade.exit_trigger_bid is None
        assert trade.exit_trigger_ask is None
        assert trade.exit_trigger_mid is None
        assert trade.exit_trigger_source == ""
        assert trade.exit_trigger_data_source == ""
        assert trade.exit_trigger_instrument_key == ""
        assert trade.exit_trigger_received_at == ""
        assert trade.exit_trigger_age_s is None
        assert trade.exit_trigger_provenance == ""

    def test_empty_dict_meta_leaves_fields_null(self, user_and_profile):
        """An empty {} meta (e.g. cache miss) leaves telemetry at defaults."""
        from autotrade import tasks

        trade = _make_trade(user_and_profile[0])
        tasks._close_trade(trade, 100.00, "SL", quote_meta={})
        trade.refresh_from_db()
        assert trade.exit_trigger_ltp is None


# ── 3. TARGET / TRAIL_SL / TIMESTOP pass meta through ────────────────────────


@pytest.mark.django_db
class TestOtherCloseReasons:

    def test_target_close_persists_trigger_meta(self, user_and_profile, monkeypatch):
        """TARGET exit receives the quote_meta from _check_trade's _ltp_and_quote.
        (Exit v2 off: with it on, paper rides past T2 instead of a TARGET close.)"""
        monkeypatch.setattr("autotrade.services.trailing_sl.exit_v2_active", lambda t: False)
        trade = _make_trade(user_and_profile[0], target_price=Decimal("115.00"))
        _run_check(trade, ltp=120.00, meta={**LIVE_META, "ltp": 120.00})
        assert trade.status == "CLOSED"
        assert trade.exit_reason == "TARGET"
        assert float(trade.exit_trigger_ltp) == 120.00

    def test_trail_sl_close_persists_trigger_meta(self, user_and_profile):
        """TRAIL_SL exit receives the quote_meta."""
        trade = _make_trade(
            user_and_profile[0],
            t1_price=Decimal("110.00"),
            target_price=Decimal("150.00"),
        )
        # First call: T1 books half, SL trails to cost+5%
        _run_check(trade, ltp=112.00, meta={**LIVE_META, "ltp": 112.00})
        trade.refresh_from_db()
        assert trade.half_exited is True
        assert trade.status == "OPEN"
        # Second call: remaining half below trailing SL
        _run_check(trade, ltp=104.00, meta={**LIVE_META, "ltp": 104.00})
        trade.refresh_from_db()
        assert trade.status == "CLOSED"
        assert trade.exit_reason == "TRAIL_SL"
        assert float(trade.exit_trigger_ltp) == 104.00

    def test_timestop_persists_trigger_meta(self, user_and_profile):
        """TIMESTOP exit receives the quote_meta."""
        from marketdata import scalp_engine

        trade = _make_trade(
            user_and_profile[0],
            created_now=False,
            sl_price=Decimal("75.00"),
        )
        with patch.object(scalp_engine, "_trend_from_mtf", lambda _i: "NEUTRAL"):
            _run_check(trade, ltp=98.00, meta={**LIVE_META, "ltp": 98.00})
        assert trade.status == "CLOSED"
        assert trade.exit_reason == "TIMESTOP"
        assert float(trade.exit_trigger_ltp) == 98.00


# ── 4. Move-extremes (max favorable / max adverse) ────────────────────────────


@pytest.mark.django_db
class TestMoveExtremes:

    def test_first_tick_sets_both_extremes(self, user_and_profile):
        """First monitor tick sets both max_favorable and max_adverse to the same LTP."""
        trade = _make_trade(user_and_profile[0])
        _run_check(trade, ltp=120.00, meta={**LIVE_META, "ltp": 120.00})
        assert float(trade.max_favorable_ltp) == 120.00
        assert float(trade.max_adverse_ltp) == 120.00

    def test_favorable_extreme_updates_only_on_new_high(self, user_and_profile):
        """A lower LTP does NOT update max_favorable; a higher one does."""
        from autotrade import tasks

        trade = _make_trade(user_and_profile[0])
        with patch.object(tasks, "_ltp_and_quote", return_value=(120.00, {**LIVE_META, "ltp": 120.00})):
            tasks._check_trade(trade)
        trade.refresh_from_db()
        assert float(trade.max_favorable_ltp) == 120.00

        # 118 stays above the 116.24 stop (115 used to close the trade, and the
        # next assertion only passed because closed trades kept updating).
        with patch.object(tasks, "_ltp_and_quote", return_value=(118.00, {**LIVE_META, "ltp": 118.00})):
            tasks._check_trade(trade)
        trade.refresh_from_db()
        assert float(trade.max_favorable_ltp) == 120.00  # unchanged
        assert float(trade.max_adverse_ltp) == 118.00  # updated

        with patch.object(tasks, "_ltp_and_quote", return_value=(125.00, {**LIVE_META, "ltp": 125.00})):
            tasks._check_trade(trade)
        trade.refresh_from_db()
        assert float(trade.max_favorable_ltp) == 125.00  # updated
        assert float(trade.max_adverse_ltp) == 118.00  # unchanged

    def test_extremes_not_overwritten_after_close(self, user_and_profile):
        """Once a trade is CLOSED, _check_trade exits early — extremes are frozen."""
        from autotrade import tasks

        trade = _make_trade(user_and_profile[0])
        with patch.object(tasks, "_ltp_and_quote", return_value=(120.00, {**LIVE_META, "ltp": 120.00})):
            tasks._check_trade(trade)
        trade.refresh_from_db()
        assert float(trade.max_favorable_ltp) == 120.00

        # SL hit — trade closes
        with patch.object(tasks, "_ltp_and_quote", return_value=(104.00, {**LIVE_META, "ltp": 104.00})):
            tasks._check_trade(trade)
        trade.refresh_from_db()
        assert trade.status == "CLOSED"
        assert float(trade.max_favorable_ltp) == 120.00
        assert float(trade.max_adverse_ltp) == 104.00


# ── 5. Trade-296 regression: accepted trigger LTP is the ONE persisted ────────


@pytest.mark.django_db
class TestTrade296Regression:

    def test_accepted_trigger_ltp_frozen_at_close_not_overwritten(self, user_and_profile):
        """The FIRST accepted trigger LTP (₹115.75, liveprice broker tick) is
        the one persisted. A later snapshot above SL (₹118.00) does NOT modify
        the closed trade's telemetry — the trade is already CLOSED and the
        60s monitor loop bails early on `status != OPEN`."""
        from autotrade import tasks

        user = user_and_profile[0]
        trade = _make_trade(user)

        # Tick 1: LTP = 115.75 (below SL 116.24) — this is the accepted trigger
        with patch.object(tasks, "_ltp_and_quote", return_value=(115.75, LIVE_META)):
            tasks._check_trade(trade)
        trade.refresh_from_db()
        assert trade.status == "CLOSED"
        assert trade.exit_reason == "SL"
        assert float(trade.exit_trigger_ltp) == 115.75
        assert float(trade.exit_price) == 115.75
        assert trade.exit_trigger_provenance == "REAL_LIVE"

        # Tick 2: LTP has moved back above SL — but _check_trade exits early
        # on status != OPEN, so the fields are untouched.
        with patch.object(tasks, "_ltp_and_quote", return_value=(118.00, LIVE_META)):
            tasks._check_trade(trade)
        trade.refresh_from_db()
        assert float(trade.exit_trigger_ltp) == 115.75  # frozen
        assert float(trade.exit_price) == 115.75  # unchanged


# ── 6. Provenance mapping (tier1 → REAL_LIVE, tier2 → FRESH_CACHE) ────────────


@pytest.mark.django_db
class TestProvenanceMapping:

    def test_quote_gate_tier1_provenance_is_real_live(self, user_and_profile):
        """quote_gate get_live_quote accepted → provenance REAL_LIVE."""
        trade = _make_trade(user_and_profile[0])
        _run_check(trade, ltp=115.00, meta=LIVE_META)
        assert trade.exit_trigger_provenance == "REAL_LIVE"

    def test_data_cache_tier2_provenance_is_fresh_cache(self, user_and_profile):
        """data_cache chain row (non-synthetic, fresh) → provenance FRESH_CACHE."""
        trade = _make_trade(user_and_profile[0])
        _run_check(trade, ltp=112.00, meta=CACHE_META)
        assert trade.exit_trigger_provenance == "FRESH_CACHE"

    def test_broker_direct_provenance_is_real_live(self, user_and_profile):
        """Broker adapter get_ltp (live trade, no bid/ask) → provenance REAL_LIVE."""
        trade = _make_trade(user_and_profile[0])
        # Use BROKER_META (source=broker, no bid/ask) on a paper trade to
        # test telemetry plumbing without triggering a real broker exit.
        _run_check(trade, ltp=114.00, meta=BROKER_META)
        assert trade.status == "CLOSED"
        assert trade.exit_trigger_provenance == "REAL_LIVE"
        assert trade.exit_trigger_source == "broker"
        assert trade.exit_trigger_bid is None
        assert trade.exit_trigger_ask is None
        assert trade.exit_trigger_mid is None


# ── 7. Mid computation ────────────────────────────────────────────────────────


@pytest.mark.django_db
class TestMidComputation:

    def test_mid_computed_when_bid_and_ask_present(self, user_and_profile):
        """mid = (bid + ask) / 2 when both are positive."""
        meta = {
            **LIVE_META,
            "bid": 100.00,
            "ask": 102.00,
            "mid": 101.00,
            "ltp": 101.00,
        }
        trade = _make_trade(user_and_profile[0])
        _run_check(trade, ltp=101.00, meta=meta)
        assert float(trade.exit_trigger_bid) == 100.00
        assert float(trade.exit_trigger_ask) == 102.00
        assert float(trade.exit_trigger_mid) == 101.00

    def test_mid_null_when_bid_absent(self, user_and_profile):
        """mid stays NULL when bid is None."""
        meta = {
            **LIVE_META,
            "bid": None,
            "ask": 102.00,
            "mid": None,
        }
        trade = _make_trade(user_and_profile[0])
        _run_check(trade, ltp=101.00, meta=meta)
        assert trade.exit_trigger_mid is None

    def test_mid_null_when_bid_zero(self, user_and_profile):
        """mid stays NULL when bid is 0 (treated as absent)."""
        meta = {
            **LIVE_META,
            "bid": 0,
            "ask": 102.00,
            "mid": None,
        }
        trade = _make_trade(user_and_profile[0])
        _run_check(trade, ltp=101.00, meta=meta)
        assert trade.exit_trigger_mid is None


# ── 8. MANUAL / EOD paths do NOT get telemetry ────────────────────────────────


@pytest.mark.django_db
class TestManualEODNullTelemetry:

    def test_manual_close_has_no_telemetry(self, user_and_profile):
        """Manual exit path (views.py) does not use _close_trade → all telemetry NULL."""
        from autotrade.models import AutoTrade

        trade = _make_trade(user_and_profile[0])
        # Simulate manual close (the views.py manual_exit block):
        trade.status = "CLOSED"
        trade.exit_price = 100.00
        trade.exit_reason = "MANUAL"
        trade.pnl = 0.0
        trade.save()
        trade.refresh_from_db()
        assert trade.exit_trigger_ltp is None
        assert trade.exit_trigger_provenance == ""
        assert trade.exit_trigger_source == ""

    def test_eod_close_has_no_telemetry(self, user_and_profile):
        """EOD path calls _close_trade without quote_meta → telemetry NULL."""
        from autotrade import tasks

        trade = _make_trade(user_and_profile[0])
        tasks._close_trade(trade, 100.00, "EOD")
        trade.refresh_from_db()
        assert trade.status == "CLOSED"
        assert trade.exit_reason == "EOD"
        assert trade.exit_trigger_ltp is None
        assert trade.exit_trigger_source == ""
