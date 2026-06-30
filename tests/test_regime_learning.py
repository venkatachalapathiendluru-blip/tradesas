"""Tests for marketdata/regime_learning.py."""

import pytest
from datetime import date, timedelta
from django.utils import timezone
from marketdata.models import RegimeRecord, RegimeAccuracy
from marketdata.regime_learning import (
    log_regime,
    get_recent_regimes,
    get_regime_summary,
    get_regime_accuracy,
    record_outcome,
    confidence_adjustment,
    get_regime_transitions,
    get_dominant_regime,
    _compute_regime_score,
)

pytestmark = [pytest.mark.django_db]


# ── _compute_regime_score ───────────────────────────────────────────


class TestComputeRegimeScore:
    def test_panic_scores_high(self):
        assert _compute_regime_score(30, 1.5, 2.0) >= 70

    def test_neutral_scores_low(self):
        assert _compute_regime_score(15, 1.0, 0.0) < 50

    def test_elevated_volatility_medium(self):
        score = _compute_regime_score(20, 1.0, 0.0)
        assert 30 <= score <= 80

    def test_score_capped_at_100(self):
        assert _compute_regime_score(40, 2.0, 3.0) == 100

    def test_score_minimum(self):
        assert _compute_regime_score(15, 1.0, 0.1) >= 0


# ── log_regime ──────────────────────────────────────────────────────


class TestLogRegime:
    def test_creates_record(self):
        r = log_regime(index="NIFTY", vix=15, pcr=1.0, change_pct=0.5, dte=7)
        assert r.index == "NIFTY"
        assert r.regime in ("bullish", "neutral", "range_bound")
        assert r.vix == 15.0
        assert r.dte == 7
        assert r.date == date.today()

    def test_panic_regime(self):
        r = log_regime(index="NIFTY", vix=30, pcr=0.5, change_pct=-2.0)
        assert r.regime == "panic"
        assert r.regime_score >= 70

    def test_uppercase_index(self):
        r = log_regime(index="nifty", vix=15, pcr=1.2)
        assert r.index == "NIFTY"

    def test_regime_score_persisted(self):
        r = log_regime(index="NIFTY", vix=30, pcr=1.5, change_pct=1.5)
        assert r.regime_score > 0


# ── get_recent_regimes ──────────────────────────────────────────────


class TestGetRecentRegimes:
    def test_returns_recent(self):
        log_regime(index="NIFTY", vix=15)
        results = get_recent_regimes(index="NIFTY", hours=24)
        assert len(results) >= 1
        assert isinstance(results[0], RegimeRecord)

    def test_respects_hours_filter(self):
        log_regime(index="BANKNIFTY", vix=15)
        results = get_recent_regimes(index="BANKNIFTY", hours=1)
        assert len(results) >= 1

    def test_returns_empty_for_wrong_index(self):
        results = get_recent_regimes(index="SENSEX", hours=1)
        assert len(results) == 0


# ── get_regime_summary ──────────────────────────────────────────────


class TestGetRegimeSummary:
    def test_returns_aggregated(self):
        log_regime(index="NIFTY", vix=15, pcr=1.0, change_pct=0.0)
        log_regime(index="NIFTY", vix=15, pcr=1.0, change_pct=0.0)
        summary = get_regime_summary(index="NIFTY", days=7)
        assert len(summary) >= 1
        assert "regime" in summary[0]
        assert "count" in summary[0]

    def test_respects_days(self):
        log_regime(index="NIFTY", vix=15)
        summary = get_regime_summary(index="NIFTY", days=7)
        assert len(summary) >= 1


# ── record_outcome + get_regime_accuracy ────────────────────────────


class TestRegimeAccuracy:
    def test_records_win(self):
        obj = record_outcome(
            index="NIFTY", regime="bullish", pnl_pct=5.0, rr=2.0, won=True
        )
        assert obj.sample_size == 1
        assert obj.wins == 1
        assert obj.losses == 0
        assert obj.win_rate == 1.0

    def test_records_loss(self):
        obj = record_outcome(index="NIFTY", regime="bearish", pnl_pct=-3.0, won=False)
        assert obj.sample_size == 1
        assert obj.wins == 0
        assert obj.losses == 1

    def test_auto_detect_win(self):
        obj = record_outcome(index="NIFTY", regime="range_bound", pnl_pct=2.0)
        assert obj.wins == 1

    def test_auto_detect_loss(self):
        obj = record_outcome(index="NIFTY", regime="range_bound", pnl_pct=-1.0)
        assert obj.losses == 1

    def test_get_regime_accuracy(self):
        record_outcome(index="NIFTY", regime="bullish", pnl_pct=5.0, won=True)
        record_outcome(index="NIFTY", regime="bullish", pnl_pct=3.0, won=True)
        results = get_regime_accuracy(index="NIFTY")
        bullish = [r for r in results if r["regime"] == "bullish"]
        assert len(bullish) == 1
        assert bullish[0]["sample_size"] == 2
        assert bullish[0]["win_rate"] == 100.0

    def test_get_regime_accuracy_filtered(self):
        record_outcome(index="NIFTY", regime="panic", pnl_pct=-5.0)
        results = get_regime_accuracy(index="NIFTY", regime="panic")
        assert len(results) == 1
        assert results[0]["regime"] == "panic"


# ── confidence_adjustment ───────────────────────────────────────────


class TestConfidenceAdjustment:
    def test_no_data_returns_neutral(self):
        adj = confidence_adjustment(index="NIFTY", regime="bullish")
        assert adj["multiplier"] == 1.0
        assert adj["sample_size"] == 0

    def test_high_win_rate_increases_multiplier(self):
        for _ in range(10):
            record_outcome(index="NIFTY", regime="bullish", pnl_pct=2.0, won=True)
        adj = confidence_adjustment(index="NIFTY", regime="bullish")
        assert adj["multiplier"] > 1.0
        assert adj["regime_win_rate"] == 100.0

    def test_low_win_rate_decreases_multiplier(self):
        for _ in range(10):
            record_outcome(index="NIFTY", regime="panic", pnl_pct=-3.0, won=False)
        adj = confidence_adjustment(index="NIFTY", regime="panic")
        assert adj["multiplier"] < 1.0

    def test_insufficient_data_returns_neutral(self):
        record_outcome(index="NIFTY", regime="bearish", pnl_pct=5.0, won=True)
        adj = confidence_adjustment(index="NIFTY", regime="bearish")
        assert adj["multiplier"] == 1.0  # sample_size < 3
        assert "Insufficient" in adj["note"]

    def test_multiplier_capped(self):
        for _ in range(100):
            record_outcome(index="NIFTY", regime="range_bound", pnl_pct=2.0, won=True)
        adj = confidence_adjustment(index="NIFTY", regime="range_bound")
        assert adj["multiplier"] <= 1.4


# ── get_regime_transitions ──────────────────────────────────────────


class TestGetRegimeTransitions:
    def test_detects_transition(self):
        # Create records with different regimes at different timestamps
        r1 = log_regime(index="NIFTY", vix=15, pcr=1.0, change_pct=0.0)
        # Manually update the regime of the first one to force a transition
        RegimeRecord.objects.filter(pk=r1.pk).update(regime="range_bound")
        r2 = log_regime(index="NIFTY", vix=30, pcr=0.5, change_pct=-2.0)
        transitions = get_regime_transitions(index="NIFTY", hours=24)
        assert len(transitions) >= 1


# ── get_dominant_regime ─────────────────────────────────────────────


class TestGetDominantRegime:
    def test_returns_latest(self):
        log_regime(index="NIFTY", vix=15, pcr=1.0, change_pct=0.0)
        log_regime(index="NIFTY", vix=30, pcr=0.5, change_pct=-2.0)
        dom = get_dominant_regime(index="NIFTY", hours=24)
        assert dom is not None

    def test_returns_none_if_no_data(self):
        dom = get_dominant_regime(index="SENSEX", hours=1)
        assert dom is None


# ── Integration ─────────────────────────────────────────────────────


class TestIntegration:
    def test_log_then_query_workflow(self):
        log_regime(index="NIFTY", vix=14, pcr=0.8, change_pct=0.6)
        log_regime(index="NIFTY", vix=25, pcr=0.7, change_pct=-1.2)
        records = get_recent_regimes(index="NIFTY", hours=24)
        assert len(records) == 2
        assert records[0].regime != records[1].regime

    def test_log_outcome_then_adjust_workflow(self):
        log_regime(index="BANKNIFTY", vix=15, pcr=1.2, change_pct=0.0)
        record_outcome(index="BANKNIFTY", regime="range_bound", pnl_pct=4.0, won=True)
        record_outcome(index="BANKNIFTY", regime="range_bound", pnl_pct=2.5, won=True)
        record_outcome(index="BANKNIFTY", regime="range_bound", pnl_pct=-1.0, won=False)
        adj = confidence_adjustment(index="BANKNIFTY", regime="range_bound")
        assert adj["sample_size"] == 3
        assert adj["regime_win_rate"] == pytest.approx(66.7, rel=5)

    def test_stability_scores_meaningful(self):
        r_panic = log_regime(index="NIFTY", vix=30, pcr=0.5, change_pct=-2.0)
        assert r_panic.stability_score < 50
        assert r_panic.stability_label in ("MODERATE", "DANGEROUS")
        r_calm = log_regime(index="NIFTY", vix=12, pcr=1.2, change_pct=0.2)
        assert r_calm.stability_score >= 65
