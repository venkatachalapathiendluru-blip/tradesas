"""
CAI data-collection foundation tests.

Covers the mission's 12 required scenarios:
  1. Extended retention replaces the hardcoded 3-day cleanup
  2. Same-minute dedup prevents duplicate OrderFlowBar rows
  3. Same-bucket dedup prevents duplicate OISnapshot rows
  4. Synthetic chains rejected by BOTH capture paths (CVD + OI)
  5. Stale producer feed skipped (no fabricated rows)
  6. Provenance tagged REAL_LIVE on capture rows
  7. SENSEX capture independence (BANKNIFTY failure doesn't block SENSEX)
  8. Session coverage expected/observed/missing via canonical calendar
  9. Session coverage ledger persists via record_session_coverage task
  10. OrderFlowBar data integrity — UTC timestamps, delta semantics
  11. Provenance vocabulary is a closed set
  12. No broker calls (REAL_BROKER_CALLS guard) during capture
"""

import datetime
from unittest import mock

import pytest
import pytz
from django.conf import settings
from django.utils import timezone

pytestmark = [pytest.mark.django_db]

IST = pytz.timezone("Asia/Kolkata")


def _cached_payload(source="upstox", spot=24800.0, step=50):
    """Minimal data_cache payload shaped like _refresh_one() output."""
    chain = {
        str(spot): {
            "ce": 105.0, "pe": 95.0,
            "ce_oi": 1000, "pe_oi": 1200,
            "ce_iv": 14.0, "put_iv": 14.0,
            "straddle": 200.0, "ce_delta": 0.55, "pe_delta": -0.45,
            "ce_theta": -10.0, "vega": 3.0,
            "call_vol": 500, "put_vol": 400,
            "call_bid": 104.5, "call_ask": 105.5,
            "put_bid": 94.5, "put_ask": 95.5,
        },
        str(spot - step): {
            "ce": 80.0, "pe": 120.0,
            "ce_oi": 900, "pe_oi": 1500,
            "ce_iv": 14.0, "put_iv": 14.0,
            "straddle": 200.0, "ce_delta": 0.5, "pe_delta": -0.5,
            "ce_theta": -10.0, "vega": 3.0,
            "call_vol": 300, "put_vol": 500,
            "call_bid": 79.5, "call_ask": 80.5,
            "put_bid": 119.5, "put_ask": 120.5,
        },
        str(spot + step): {
            "ce": 130.0, "pe": 75.0,
            "ce_oi": 1100, "pe_oi": 800,
            "ce_iv": 14.0, "put_iv": 14.0,
            "straddle": 205.0, "ce_delta": 0.6, "pe_delta": -0.4,
            "ce_theta": -10.0, "vega": 3.0,
            "call_vol": 600, "put_vol": 200,
            "call_bid": 129.5, "call_ask": 130.5,
            "put_bid": 74.5, "put_ask": 75.5,
        },
    }
    return {
        "spot": spot,
        "atm": spot,
        "pcr": 1.2,
        "max_pain": spot,
        "chain": chain,
        "source": source,
        "data_source": source,
    }


def _patch_cache(monkeypatch, payload):
    """Point traps capture at a fixed data_cache payload + fresh age."""
    ordermod = monkeypatch  # noqa: F841
    monkeypatch.setattr(
        "optionchain.data_cache.get", lambda idx: payload, raising=True
    )
    monkeypatch.setattr(
        "optionchain.data_cache.get_age", lambda idx: 0.5, raising=True
    )


# ── 1. Extended retention replaces hardcoded 3-day cleanup ───────────────────


def test_cleanup_uses_retention_setting_not_3_days(monkeypatch):
    from traps.tasks import cleanup_old_snapshots
    from traps.models import OrderFlowBar, OISnapshot

    now = timezone.now()
    old = now - datetime.timedelta(days=40)   # within 45d retention → kept
    very_old = now - datetime.timedelta(days=90)  # beyond → deleted
    assert settings.RETAIN_OPTION_TAPE_DAYS >= 40

    for cls in (OrderFlowBar, OISnapshot):
        cls.objects.create(
            index="NIFTY", strike=24800, timestamp=old, provenance="REAL_LIVE"
        )
        cls.objects.create(
            index="NIFTY", strike=24800, timestamp=very_old, provenance="REAL_LIVE"
        )

    cleanup_old_snapshots()

    assert OrderFlowBar.objects.filter(timestamp__gte=now - datetime.timedelta(days=41)).count() == 1
    assert OrderFlowBar.objects.filter(timestamp__lt=very_old + datetime.timedelta(seconds=1)).count() == 0
    assert OISnapshot.objects.filter(timestamp__gte=now - datetime.timedelta(days=41)).count() == 1


# ── 2 & 3. Dedup guards ──────────────────────────────────────────────────────


def test_orderflow_capture_dedup_same_minute(monkeypatch):
    from traps.cvd_engine import capture_orderflow
    from traps.models import OrderFlowBar

    _patch_cache(monkeypatch, _cached_payload())
    first = capture_orderflow("NIFTY")
    assert first > 0
    second = capture_orderflow("NIFTY")  # same minute → dedup
    assert second == 0
    assert OrderFlowBar.objects.filter(index="NIFTY").count() == first


def test_oi_snapshot_dedup_same_bucket(monkeypatch):
    from traps.oi_flow import take_snapshot
    from traps.models import OISnapshot

    _patch_cache(monkeypatch, _cached_payload())
    first = take_snapshot("NIFTY")
    assert first > 0
    second = take_snapshot("NIFTY")  # same 5-min bucket → dedup
    assert second == 0
    assert OISnapshot.objects.filter(index="NIFTY").count() == first


# ── 4. Synthetic chains rejected by BOTH capture paths ───────────────────────


def test_synthetic_chain_rejected_by_orderflow(monkeypatch):
    from traps.cvd_engine import capture_orderflow
    from traps.models import OrderFlowBar

    _patch_cache(monkeypatch, _cached_payload(source="synthetic"))
    assert capture_orderflow("NIFTY") == 0
    assert OrderFlowBar.objects.filter(index="NIFTY").count() == 0


def test_synthetic_chain_rejected_by_oi_snapshot(monkeypatch):
    from traps.oi_flow import take_snapshot
    from traps.models import OISnapshot

    _patch_cache(monkeypatch, _cached_payload(source="synthetic"))
    assert take_snapshot("NIFTY") == 0
    assert OISnapshot.objects.filter(index="NIFTY").count() == 0


# ── 5. Stale producer feed skipped ───────────────────────────────────────────


def test_stale_feed_skips_capture(monkeypatch):
    from traps.cvd_engine import capture_orderflow
    from traps.models import OrderFlowBar

    monkeypatch.setattr(
        "optionchain.data_cache.get", lambda idx: _cached_payload(), raising=True
    )
    monkeypatch.setattr(
        "optionchain.data_cache.get_age",
        lambda idx: settings.OPTION_TAPE_MAX_FEED_AGE_SECONDS + 30,
        raising=True,
    )
    assert capture_orderflow("NIFTY") == 0
    assert OrderFlowBar.objects.filter(index="NIFTY").count() == 0


# ── 6. Provenance tagged REAL_LIVE on capture ────────────────────────────────


def test_capture_rows_are_provenance_real_live(monkeypatch):
    from traps.cvd_engine import capture_orderflow
    from traps.oi_flow import take_snapshot
    from traps.models import OrderFlowBar, OISnapshot

    _patch_cache(monkeypatch, _cached_payload())
    assert capture_orderflow("NIFTY") > 0
    assert take_snapshot("NIFTY") > 0
    assert list(OrderFlowBar.objects.filter(index="NIFTY").values_list("provenance", flat=True).distinct()) == ["REAL_LIVE"]
    assert list(OISnapshot.objects.filter(index="NIFTY").values_list("provenance", flat=True).distinct()) == ["REAL_LIVE"]


# ── 7. SENSEX capture independence ───────────────────────────────────────────


def test_sensex_capture_independent_of_other_index(monkeypatch):
    from traps.cvd_engine import capture_orderflow
    from traps.oi_flow import take_snapshot
    from traps.models import OrderFlowBar, OISnapshot

    payload = _cached_payload(spot=62000.0, step=100)

    def _get(idx):
        # SENSEX is available; NIFTY/BANKNIFTY are empty (producer hole).
        return payload if idx == "SENSEX" else None

    monkeypatch.setattr("optionchain.data_cache.get", _get, raising=True)
    monkeypatch.setattr("optionchain.data_cache.get_age", lambda idx: 0.5, raising=True)

    assert capture_orderflow("SENSEX") > 0
    assert take_snapshot("SENSEX") > 0
    assert OrderFlowBar.objects.filter(index="SENSEX").count() > 0
    assert OISnapshot.objects.filter(index="SENSEX").count() > 0
    # Other indices were NOT written by the SENSEX run.
    assert not OrderFlowBar.objects.filter(index="BANKNIFTY").exists()
    assert not OISnapshot.objects.filter(index="BANKNIFTY").exists()


def test_capture_task_visits_all_indices_and_isolates_failures(monkeypatch):
    from traps.tasks import capture_orderflow as task

    seen = []

    def _safe_retry(func, idx):
        seen.append(idx)
        if idx == "NIFTY":
            raise RuntimeError("boom")  # would be swallowed by retry helper
        return 1

    # The real helper swallows non-DB errors; emulate that to prove the task
    # continues to the next index regardless.
    def _emulate(func, idx):
        try:
            return _safe_retry(func, idx)
        except RuntimeError:
            return 0

    monkeypatch.setattr("traps.tasks._capture_with_retry", _emulate)
    monkeypatch.setattr("traps.tasks._heartbeat", lambda k: None)
    task()
    assert seen == ["NIFTY", "BANKNIFTY", "SENSEX"]


# ── 8 & 9. Session coverage ledger ───────────────────────────────────────────


def test_compute_coverage_expected_observed_via_canonical_calendar(monkeypatch):
    from traps.session_coverage import EXPECTED_MINUTES, compute_coverage
    from traps.models import OrderFlowBar

    day = datetime.date(2026, 9, 15)  # Tuesday, trading day
    assert EXPECTED_MINUTES == 375

    def _make(hour, minute):
        ts = IST.localize(datetime.datetime(2026, 9, 15, hour, minute)).astimezone(
            datetime.timezone.utc
        )
        OrderFlowBar.objects.create(
            index="NIFTY", strike=24800, side="CE",
            timestamp=ts, ltp=100, provenance="REAL_LIVE",
        )

    # Only 2 minutes captured out of the 375 expected.
    _make(9, 15)
    _make(9, 16)

    cov = compute_coverage("NIFTY", day)
    assert cov["expected_minutes"] == 375
    assert cov["observed_minutes"] == 2
    assert cov["missing_minutes"] == 373
    assert cov["status"] == "PARTIAL"
    assert cov["gaps"][0] == {"start": "09:17", "end": "15:30"}


def test_compute_coverage_non_trading_day_is_zero(monkeypatch):
    from traps.session_coverage import compute_coverage

    day = datetime.date(2026, 9, 13)  # Sunday
    cov = compute_coverage("NIFTY", day)
    assert cov["expected_minutes"] == 0
    assert cov["status"] == "MISSING"
    assert cov["is_trading_day"] is False


def test_upsert_and_record_session_coverage_task(monkeypatch):
    from traps.tasks import record_session_coverage
    from traps.models import CaptureSession, OrderFlowBar

    day = datetime.date(2026, 9, 15)
    _ts = IST.localize(datetime.datetime.combine(day, datetime.time(9, 15))).astimezone(
        datetime.timezone.utc
    )
    OrderFlowBar.objects.create(
        index="NIFTY", strike=24800, side="CE",
        timestamp=_ts, ltp=100, provenance="REAL_LIVE",
    )

    monkeypatch.setattr(
        "traps.tasks.timezone.now", lambda: IST.localize(datetime.datetime(2026, 9, 15, 16, 0))
    )
    record_session_coverage()

    row = CaptureSession.objects.get(index="NIFTY", session_date=day)
    assert row.status == "PARTIAL"
    assert row.expected_minutes == 375
    assert row.observed_minutes >= 1
    assert 0 < row.completeness_pct < 100


# ── 10. OrderFlowBar data integrity ──────────────────────────────────────────


def test_orderflow_bar_delta_is_signed_volume_delta_not_greek_delta(monkeypatch):
    from traps.cvd_engine import capture_orderflow
    from traps.models import OrderFlowBar

    _patch_cache(monkeypatch, _cached_payload())
    capture_orderflow("NIFTY")
    bar = OrderFlowBar.objects.filter(index="NIFTY", side="CE").order_by("strike").first()
    # delta = volume_delta * aggression (signed), NOT the option greek delta.
    assert bar.delta == round(bar.volume_delta * bar.aggression, 2)
    assert isinstance(bar.delta, float)


def test_captured_timestamps_are_utc_aware(monkeypatch):
    from traps.cvd_engine import capture_orderflow
    from traps.models import OrderFlowBar

    _patch_cache(monkeypatch, _cached_payload())
    capture_orderflow("NIFTY")
    ts = OrderFlowBar.objects.filter(index="NIFTY", side="CE").order_by("strike").first().timestamp
    assert ts.tzinfo is not None
    assert ts.utcoffset().total_seconds() == 0  # UTC


# ── 11. Provenance vocabulary is a closed set ────────────────────────────────


def test_provenance_field_choices_are_canonical_closed_set():
    from traps.models import OISnapshot, OrderFlowBar, PROVENANCE_VALUES

    canon = {
        "REAL_LIVE", "FRESH_CACHE", "STALE_CACHE", "HISTORICAL",
        "THEORETICAL", "ESTIMATED", "SYNTHETIC", "PLACEHOLDER", "UNKNOWN",
    }
    choices = {label for label, _ in PROVENANCE_VALUES}
    assert choices == canon
    for model in (OISnapshot, OrderFlowBar):
        field = model._meta.get_field("provenance")
        opts = {label for label, _ in field.choices}
        assert opts <= canon


# ── 12. No broker calls during capture (REAL_BROKER_CALLS guard) ─────────────


def test_capture_performs_no_broker_calls(monkeypatch):
    from traps.cvd_engine import capture_orderflow
    from traps.models import OrderFlowBar

    _patch_cache(monkeypatch, _cached_payload())
    called = []

    def _fail(*a, **k):
        called.append(a)
        return None

    monkeypatch.setattr("optionchain.upstox.fetch_option_chain", _fail, raising=True)
    monkeypatch.setattr("optionchain.angelone.fetch_angelone_option_chain", _fail, raising=True)
    n = capture_orderflow("NIFTY")
    assert n > 0
    assert called == []  # capture reads data_cache, never the broker