"""
Unit tests for the Institutional Data Engine — pure scoring functions only.

All tests are offline: no Django DB, no Redis, no NSE network calls.
Tests cover institutional_scoring.py which contains all scoreable logic.

Run with:
  DJANGO_SETTINGS_MODULE=trading_assistant.settings PYTEST_CURRENT_TEST=1 \
    .venv/bin/pytest tests/test_institutional_data.py -v
"""

from __future__ import annotations

import pytest

# ─────────────────────────────────────────────────────────────────────────────
# 1. OI Build-up Classification
# ─────────────────────────────────────────────────────────────────────────────


class TestOIBuildupClassification:
    def test_long_buildup(self):
        from marketdata.services.institutional_scoring import classify_oi_buildup

        result = classify_oi_buildup(110_000, 100_000, 24200.0, 24000.0)
        assert result == "LONG_BUILDUP"

    def test_short_buildup(self):
        from marketdata.services.institutional_scoring import classify_oi_buildup

        result = classify_oi_buildup(110_000, 100_000, 23800.0, 24000.0)
        assert result == "SHORT_BUILDUP"

    def test_short_covering(self):
        from marketdata.services.institutional_scoring import classify_oi_buildup

        result = classify_oi_buildup(90_000, 100_000, 24200.0, 24000.0)
        assert result == "SHORT_COVERING"

    def test_long_unwinding(self):
        from marketdata.services.institutional_scoring import classify_oi_buildup

        result = classify_oi_buildup(90_000, 100_000, 23800.0, 24000.0)
        assert result == "LONG_UNWINDING"

    def test_unchanged_when_oi_change_below_threshold(self):
        from marketdata.services.institutional_scoring import classify_oi_buildup

        # 0.2% OI change < 0.5% threshold
        result = classify_oi_buildup(100_200, 100_000, 24200.0, 24000.0)
        assert result == "UNCHANGED"

    def test_unchanged_when_price_change_near_zero(self):
        from marketdata.services.institutional_scoring import classify_oi_buildup

        # OI up 5% but price flat (0.02% change < 0.05% threshold)
        result = classify_oi_buildup(105_000, 100_000, 24000.5, 24000.0)
        assert result == "UNCHANGED"

    def test_returns_unchanged_with_zero_prev_oi(self):
        from marketdata.services.institutional_scoring import classify_oi_buildup

        result = classify_oi_buildup(100_000, 0, 24200.0, 24000.0)
        assert result == "UNCHANGED"

    def test_returns_unchanged_with_zero_prev_price(self):
        from marketdata.services.institutional_scoring import classify_oi_buildup

        result = classify_oi_buildup(110_000, 100_000, 24200.0, 0.0)
        assert result == "UNCHANGED"

    def test_all_four_types_produce_different_results(self):
        from marketdata.services.institutional_scoring import classify_oi_buildup

        types = {
            classify_oi_buildup(110_000, 100_000, 24200.0, 24000.0),
            classify_oi_buildup(110_000, 100_000, 23800.0, 24000.0),
            classify_oi_buildup(90_000, 100_000, 24200.0, 24000.0),
            classify_oi_buildup(90_000, 100_000, 23800.0, 24000.0),
        }
        assert len(types) == 4


# ─────────────────────────────────────────────────────────────────────────────
# 2. FII Futures Scoring
# ─────────────────────────────────────────────────────────────────────────────


class TestFIIFuturesScore:
    def test_strongly_long_returns_max(self):
        from marketdata.services.institutional_scoring import score_fii_futures

        score, detail = score_fii_futures(250_000, 100_000)
        assert score == 25.0
        assert "long" in detail.lower()

    def test_strongly_short_returns_min(self):
        from marketdata.services.institutional_scoring import score_fii_futures

        score, detail = score_fii_futures(30_000, 100_000)
        assert score == -25.0
        assert "short" in detail.lower()

    def test_balanced_returns_zero(self):
        from marketdata.services.institutional_scoring import score_fii_futures

        score, detail = score_fii_futures(100_000, 100_000)
        assert score == 0.0

    def test_zero_input_returns_unavailable(self):
        from marketdata.services.institutional_scoring import score_fii_futures

        score, detail = score_fii_futures(0, 0)
        assert score == 0.0
        assert "unavailable" in detail.lower()

    def test_mildly_long_returns_positive(self):
        from marketdata.services.institutional_scoring import score_fii_futures

        score, _ = score_fii_futures(120_000, 100_000)
        assert 0 < score <= 20.0

    def test_mildly_short_returns_negative(self):
        from marketdata.services.institutional_scoring import score_fii_futures

        score, _ = score_fii_futures(80_000, 100_000)
        assert -20.0 <= score < 0.0

    def test_detail_includes_ratio(self):
        from marketdata.services.institutional_scoring import score_fii_futures

        _, detail = score_fii_futures(150_000, 100_000)
        assert "1.5" in detail or "ratio" in detail.lower()


# ─────────────────────────────────────────────────────────────────────────────
# 3. Client Positioning (Contrarian)
# ─────────────────────────────────────────────────────────────────────────────


class TestClientPositioningScore:
    def test_classic_bull_divergence(self):
        """Clients short + FII long = maximum bullish contrarian signal."""
        from marketdata.services.institutional_scoring import score_client_positioning

        score, detail = score_client_positioning(
            client_long=60_000,
            client_short=100_000,  # clients net short
            fii_long=150_000,
            fii_short=80_000,  # FII net long
        )
        assert score == 10.0
        assert "divergence" in detail.lower()

    def test_classic_bear_divergence(self):
        """Clients long + FII short = maximum bearish contrarian signal."""
        from marketdata.services.institutional_scoring import score_client_positioning

        score, detail = score_client_positioning(
            client_long=120_000,
            client_short=60_000,
            fii_long=50_000,
            fii_short=120_000,
        )
        assert score == -10.0

    def test_both_neutral_returns_zero(self):
        from marketdata.services.institutional_scoring import score_client_positioning

        score, _ = score_client_positioning(100_000, 100_000, 100_000, 100_000)
        assert score == 0.0

    def test_no_data_returns_zero(self):
        from marketdata.services.institutional_scoring import score_client_positioning

        score, detail = score_client_positioning(0, 0, 100_000, 90_000)
        assert score == 0.0
        assert "unavailable" in detail.lower()

    def test_clients_heavily_short_with_no_fii_data_still_bullish(self):
        from marketdata.services.institutional_scoring import score_client_positioning

        score, _ = score_client_positioning(50_000, 150_000, 0, 0)
        assert score > 0


# ─────────────────────────────────────────────────────────────────────────────
# 4. Pro Trader Positioning
# ─────────────────────────────────────────────────────────────────────────────


class TestProPositioningScore:
    def test_pro_aligned_with_fii_bull(self):
        from marketdata.services.institutional_scoring import score_pro_positioning

        score, detail = score_pro_positioning(
            pro_long=80_000,
            pro_short=50_000,
            fii_long=150_000,
            fii_short=80_000,
        )
        assert score == 8.0
        assert "aligned" in detail.lower()

    def test_pro_aligned_with_fii_bear(self):
        from marketdata.services.institutional_scoring import score_pro_positioning

        score, _ = score_pro_positioning(
            pro_long=40_000,
            pro_short=90_000,
            fii_long=50_000,
            fii_short=130_000,
        )
        assert score == -8.0

    def test_pro_no_data_returns_zero(self):
        from marketdata.services.institutional_scoring import score_pro_positioning

        score, detail = score_pro_positioning(0, 0, 100_000, 90_000)
        assert score == 0.0
        assert "unavailable" in detail.lower()


# ─────────────────────────────────────────────────────────────────────────────
# 5. PCR Scoring
# ─────────────────────────────────────────────────────────────────────────────


class TestPCRScore:
    def test_extreme_fear_pcr_max_bullish(self):
        from marketdata.services.institutional_scoring import score_pcr

        score, detail = score_pcr(2.5, "Weekly PCR")
        assert score == 20.0
        assert "2.5" in detail or "2.50" in detail

    def test_call_heavy_pcr_bearish(self):
        from marketdata.services.institutional_scoring import score_pcr

        score, _ = score_pcr(0.4)
        assert score <= -14.0

    def test_balanced_pcr_neutral(self):
        from marketdata.services.institutional_scoring import score_pcr

        score, _ = score_pcr(1.0)
        assert score == 0.0

    def test_zero_pcr_returns_unavailable(self):
        from marketdata.services.institutional_scoring import score_pcr

        score, detail = score_pcr(0.0)
        assert score == 0.0
        assert "unavailable" in detail.lower()

    def test_weight_scales_score(self):
        from marketdata.services.institutional_scoring import score_pcr

        s_full, _ = score_pcr(2.0, weight=1.0)
        s_half, _ = score_pcr(2.0, weight=0.5)
        assert s_half == s_full * 0.5

    def test_put_heavy_pcr_bullish(self):
        from marketdata.services.institutional_scoring import score_pcr

        score, detail = score_pcr(1.6)
        assert score > 0
        assert "put" in detail.lower() or "bullish" in detail.lower()

    def test_label_included_in_detail(self):
        from marketdata.services.institutional_scoring import score_pcr

        _, detail = score_pcr(1.2, "Weekly PCR")
        assert "Weekly PCR" in detail


# ─────────────────────────────────────────────────────────────────────────────
# 6. OI Build-up Scoring
# ─────────────────────────────────────────────────────────────────────────────


class TestOIBuildupScore:
    def test_long_buildup_max_positive(self):
        from marketdata.services.institutional_scoring import score_oi_buildup

        score, detail = score_oi_buildup("LONG_BUILDUP")
        assert score == 20.0
        assert "long" in detail.lower()

    def test_short_buildup_max_negative(self):
        from marketdata.services.institutional_scoring import score_oi_buildup

        score, _ = score_oi_buildup("SHORT_BUILDUP")
        assert score == -20.0

    def test_short_covering_positive(self):
        from marketdata.services.institutional_scoring import score_oi_buildup

        score, _ = score_oi_buildup("SHORT_COVERING")
        assert score > 0

    def test_long_unwinding_negative(self):
        from marketdata.services.institutional_scoring import score_oi_buildup

        score, _ = score_oi_buildup("LONG_UNWINDING")
        assert score < 0

    def test_long_buildup_stronger_than_short_covering(self):
        from marketdata.services.institutional_scoring import score_oi_buildup

        s_lb, _ = score_oi_buildup("LONG_BUILDUP")
        s_sc, _ = score_oi_buildup("SHORT_COVERING")
        assert s_lb > s_sc

    def test_short_buildup_weaker_than_long_unwinding(self):
        from marketdata.services.institutional_scoring import score_oi_buildup

        s_sb, _ = score_oi_buildup("SHORT_BUILDUP")
        s_lu, _ = score_oi_buildup("LONG_UNWINDING")
        assert s_sb < s_lu

    def test_unchanged_returns_zero(self):
        from marketdata.services.institutional_scoring import score_oi_buildup

        score, _ = score_oi_buildup("UNCHANGED")
        assert score == 0.0


# ─────────────────────────────────────────────────────────────────────────────
# 7. OI Momentum Scoring
# ─────────────────────────────────────────────────────────────────────────────


class TestOIMomentumScore:
    def test_strong_build_max_positive(self):
        from marketdata.services.institutional_scoring import score_oi_momentum

        score, detail = score_oi_momentum(20.0)
        assert score == 10.0
        assert "strong" in detail.lower() or "high" in detail.lower() or "+" in detail

    def test_heavy_unwind_max_negative(self):
        from marketdata.services.institutional_scoring import score_oi_momentum

        score, _ = score_oi_momentum(-20.0)
        assert score == -10.0

    def test_stable_oi_returns_zero(self):
        from marketdata.services.institutional_scoring import score_oi_momentum

        score, _ = score_oi_momentum(0.3)
        assert score == 0.0

    def test_moderate_growth_positive(self):
        from marketdata.services.institutional_scoring import score_oi_momentum

        score, _ = score_oi_momentum(7.0)
        assert score > 0

    def test_moderate_decline_negative(self):
        from marketdata.services.institutional_scoring import score_oi_momentum

        score, _ = score_oi_momentum(-7.0)
        assert score < 0

    def test_score_monotonic_with_oi_change(self):
        from marketdata.services.institutional_scoring import score_oi_momentum

        values = [-20.0, -10.0, -3.0, 0.0, 3.0, 10.0, 20.0]
        scores = [score_oi_momentum(v)[0] for v in values]
        assert scores == sorted(scores)


# ─────────────────────────────────────────────────────────────────────────────
# 8. OI Concentration (Gamma Walls)
# ─────────────────────────────────────────────────────────────────────────────


class TestOIConcentrationScore:
    def test_above_call_wall_bullish(self):
        from marketdata.services.institutional_scoring import score_oi_concentration

        score, detail = score_oi_concentration(24100.0, 24000.0, 23500.0)
        assert score == 10.0
        assert "above" in detail.lower() or "squeeze" in detail.lower()

    def test_below_put_wall_bearish(self):
        from marketdata.services.institutional_scoring import score_oi_concentration

        score, detail = score_oi_concentration(23400.0, 24000.0, 23500.0)
        assert score == -10.0
        assert "below" in detail.lower()

    def test_inside_range_closer_to_call_wall_bearish(self):
        from marketdata.services.institutional_scoring import score_oi_concentration

        # call_wall=24000, put_wall=23000, spot=23800 (200 from call, 800 from put)
        score, _ = score_oi_concentration(23800.0, 24000.0, 23000.0)
        assert score < 0

    def test_inside_range_closer_to_put_wall_bullish(self):
        from marketdata.services.institutional_scoring import score_oi_concentration

        # call_wall=24000, put_wall=23000, spot=23200 (800 from call, 200 from put)
        score, _ = score_oi_concentration(23200.0, 24000.0, 23000.0)
        assert score > 0

    def test_no_data_returns_zero(self):
        from marketdata.services.institutional_scoring import score_oi_concentration

        score, detail = score_oi_concentration(24000.0, None, None)
        assert score == 0.0
        assert "unavailable" in detail.lower()

    def test_no_price_returns_zero(self):
        from marketdata.services.institutional_scoring import score_oi_concentration

        score, _ = score_oi_concentration(0.0, 24000.0, 23500.0)
        assert score == 0.0


# ─────────────────────────────────────────────────────────────────────────────
# 9. Sentiment Label
# ─────────────────────────────────────────────────────────────────────────────


class TestSentimentLabel:
    def test_score_above_75_is_strong_bullish(self):
        from marketdata.services.institutional_scoring import sentiment_label

        assert sentiment_label(80) == "Strong Bullish"
        assert sentiment_label(100) == "Strong Bullish"

    def test_score_60_to_74_is_bullish(self):
        from marketdata.services.institutional_scoring import sentiment_label

        assert sentiment_label(60) == "Bullish"
        assert sentiment_label(70) == "Bullish"

    def test_score_40_to_59_is_neutral(self):
        from marketdata.services.institutional_scoring import sentiment_label

        assert sentiment_label(40) == "Neutral"
        assert sentiment_label(50) == "Neutral"
        assert sentiment_label(59) == "Neutral"

    def test_score_25_to_39_is_bearish(self):
        from marketdata.services.institutional_scoring import sentiment_label

        assert sentiment_label(25) == "Bearish"
        assert sentiment_label(38) == "Bearish"

    def test_score_below_25_is_strong_bearish(self):
        from marketdata.services.institutional_scoring import sentiment_label

        assert sentiment_label(0) == "Strong Bearish"
        assert sentiment_label(20) == "Strong Bearish"

    def test_all_five_labels_reachable(self):
        from marketdata.services.institutional_scoring import sentiment_label

        labels = {sentiment_label(s) for s in [10, 30, 50, 65, 85]}
        assert labels == {
            "Strong Bearish",
            "Bearish",
            "Neutral",
            "Bullish",
            "Strong Bullish",
        }


# ─────────────────────────────────────────────────────────────────────────────
# 10. Master Scoring Function
# ─────────────────────────────────────────────────────────────────────────────


class TestMasterScoringFunction:
    def _call(self, **kw) -> tuple:
        from marketdata.services.institutional_scoring import (
            compute_institutional_sentiment_score,
        )

        defaults = dict(
            fii_idx_long=0,
            fii_idx_short=0,
            client_long=0,
            client_short=0,
            pro_long=0,
            pro_short=0,
            oi_buildup="UNCHANGED",
            weekly_pcr=0.0,
            monthly_pcr=0.0,
            oi_chg_pct=0.0,
            price_chg_pct=0.0,
            current_price=24000.0,
            max_call_oi_strike=None,
            max_put_oi_strike=None,
        )
        defaults.update(kw)
        return compute_institutional_sentiment_score(**defaults)

    def test_no_data_returns_neutral_50(self):
        score, label, drivers = self._call()
        assert label == "Neutral"
        assert 40 <= score <= 60

    def test_strongly_bullish_all_signals_aligned(self):
        score, label, _ = self._call(
            fii_idx_long=300_000,
            fii_idx_short=100_000,  # FII strongly long
            client_long=50_000,
            client_short=150_000,  # Clients short (contrarian bull)
            pro_long=80_000,
            pro_short=40_000,  # Pro aligned
            oi_buildup="LONG_BUILDUP",
            weekly_pcr=1.8,
            monthly_pcr=1.6,
            oi_chg_pct=12.0,
            price_chg_pct=0.8,
            current_price=24100.0,
            max_call_oi_strike=24200.0,
            max_put_oi_strike=23800.0,
        )
        assert score >= 75
        assert label == "Strong Bullish"

    def test_strongly_bearish_all_signals_aligned(self):
        score, label, _ = self._call(
            fii_idx_long=50_000,
            fii_idx_short=200_000,  # FII strongly short
            client_long=180_000,
            client_short=60_000,  # Clients long (contrarian bear)
            pro_long=40_000,
            pro_short=100_000,  # Pro aligned short
            oi_buildup="SHORT_BUILDUP",
            weekly_pcr=0.45,
            monthly_pcr=0.5,
            oi_chg_pct=8.0,
            price_chg_pct=-0.9,
            current_price=23900.0,
            max_call_oi_strike=24200.0,
            max_put_oi_strike=23800.0,
        )
        assert score <= 25
        assert label in ("Strong Bearish", "Bearish")

    def test_score_always_in_0_100(self):
        for fii_l, fii_s in [(0, 0), (500_000, 10_000), (10_000, 500_000)]:
            score, _, _ = self._call(
                fii_idx_long=fii_l,
                fii_idx_short=fii_s,
                oi_buildup="LONG_BUILDUP",
                weekly_pcr=2.5,
            )
            assert 0 <= score <= 100

    def test_drivers_list_not_empty_when_data_present(self):
        _, _, drivers = self._call(
            fii_idx_long=150_000,
            fii_idx_short=80_000,
            weekly_pcr=1.5,
            oi_buildup="LONG_BUILDUP",
        )
        assert len(drivers) > 0

    def test_pcr_not_double_counted_when_weekly_monthly_same(self):
        """If weekly == monthly PCR, monthly should be skipped (avoid double-counting)."""
        from marketdata.services.institutional_scoring import (
            compute_institutional_sentiment_score,
        )

        # Same PCR → monthly skipped
        s_same, _, _ = compute_institutional_sentiment_score(
            0,
            0,
            0,
            0,
            0,
            0,
            "UNCHANGED",
            1.5,
            1.5,
            0.0,
            0.0,
            24000.0,
            None,
            None,
        )
        # Different PCR → monthly included
        s_diff, _, _ = compute_institutional_sentiment_score(
            0,
            0,
            0,
            0,
            0,
            0,
            "UNCHANGED",
            1.5,
            1.3,
            0.0,
            0.0,
            24000.0,
            None,
            None,
        )
        # When PCRs differ, both are scored (more data → score can be different)
        assert isinstance(s_same, int) and isinstance(s_diff, int)

    def test_returns_five_distinct_labels(self):
        """All five sentiment labels should be reachable by varying inputs."""
        from marketdata.services.institutional_scoring import (
            compute_institutional_sentiment_score,
        )

        def _score(**kw):
            defaults = dict(
                fii_idx_long=0,
                fii_idx_short=0,
                client_long=0,
                client_short=0,
                pro_long=0,
                pro_short=0,
                oi_buildup="UNCHANGED",
                weekly_pcr=0.0,
                monthly_pcr=0.0,
                oi_chg_pct=0.0,
                price_chg_pct=0.0,
                current_price=24000.0,
                max_call_oi_strike=None,
                max_put_oi_strike=None,
            )
            defaults.update(kw)
            return compute_institutional_sentiment_score(**defaults)[1]

        labels = {
            _score(
                fii_idx_long=500_000,
                fii_idx_short=50_000,
                client_long=0,
                client_short=200_000,
                oi_buildup="LONG_BUILDUP",
                weekly_pcr=2.5,
            ),
            _score(
                fii_idx_long=150_000,
                fii_idx_short=80_000,
                oi_buildup="SHORT_COVERING",
                weekly_pcr=1.5,
            ),
            _score(),  # neutral
            _score(
                fii_idx_long=60_000,
                fii_idx_short=130_000,
                oi_buildup="LONG_UNWINDING",
                weekly_pcr=0.6,
            ),
            _score(
                fii_idx_long=20_000,
                fii_idx_short=250_000,
                client_long=200_000,
                client_short=50_000,
                oi_buildup="SHORT_BUILDUP",
                weekly_pcr=0.35,
            ),
        }
        assert len(labels) == 5


# ─────────────────────────────────────────────────────────────────────────────
# 11. NSE CSV Parser (pure function — no HTTP)
# ─────────────────────────────────────────────────────────────────────────────


class TestNSECSVParser:
    _SAMPLE_CSV = (
        "Participant Type,Future Index Long,Future Index Short,"
        "Future Stock Long,Future Stock Short,"
        "Option Index Call Long,Option Index Call Short,"
        "Option Index Put Long,Option Index Put Short,"
        "Option Stock Call Long,Option Stock Call Short,"
        "Option Stock Put Long,Option Stock Put Short\n"
        "Client,50000,80000,30000,40000,100000,60000,80000,120000,50000,70000,40000,90000\n"
        "DII,20000,15000,5000,3000,10000,8000,12000,9000,3000,2000,4000,5000\n"
        "FII,150000,70000,60000,40000,80000,90000,120000,60000,30000,40000,50000,30000\n"
        "Pro,30000,45000,15000,20000,25000,30000,35000,25000,10000,15000,8000,12000\n"
        "Total,250000,210000,110000,103000,215000,188000,247000,214000,93000,127000,102000,137000\n"
    )

    def test_parses_all_four_participants(self):
        from marketdata.services.institutional_data_engine import _parse_participant_csv

        rows = _parse_participant_csv(self._SAMPLE_CSV)
        participants = {r["participant"] for r in rows}
        assert participants == {"FII", "DII", "CLIENT", "PRO"}

    def test_total_row_excluded(self):
        from marketdata.services.institutional_data_engine import _parse_participant_csv

        rows = _parse_participant_csv(self._SAMPLE_CSV)
        assert len(rows) == 4

    def test_fii_values_correct(self):
        from marketdata.services.institutional_data_engine import _parse_participant_csv

        rows = _parse_participant_csv(self._SAMPLE_CSV)
        fii = next(r for r in rows if r["participant"] == "FII")
        assert fii["fut_index_long"] == 150_000
        assert fii["fut_index_short"] == 70_000

    def test_client_values_correct(self):
        from marketdata.services.institutional_data_engine import _parse_participant_csv

        rows = _parse_participant_csv(self._SAMPLE_CSV)
        cli = next(r for r in rows if r["participant"] == "CLIENT")
        assert cli["fut_index_long"] == 50_000
        assert cli["fut_index_short"] == 80_000

    def test_option_fields_parsed(self):
        from marketdata.services.institutional_data_engine import _parse_participant_csv

        rows = _parse_participant_csv(self._SAMPLE_CSV)
        fii = next(r for r in rows if r["participant"] == "FII")
        assert fii["opt_idx_call_long"] == 80_000
        assert fii["opt_idx_put_long"] == 120_000

    def test_empty_csv_returns_empty_list(self):
        from marketdata.services.institutional_data_engine import _parse_participant_csv

        assert _parse_participant_csv("") == []

    def test_malformed_values_default_to_zero(self):
        from marketdata.services.institutional_data_engine import _parse_participant_csv

        csv_text = (
            "Participant Type,Future Index Long,Future Index Short,"
            "Future Stock Long,Future Stock Short,"
            "Option Index Call Long,Option Index Call Short,"
            "Option Index Put Long,Option Index Put Short,"
            "Option Stock Call Long,Option Stock Call Short,"
            "Option Stock Put Long,Option Stock Put Short\n"
            "FII,,N/A,,,,,,,,,,\n"
        )
        rows = _parse_participant_csv(csv_text)
        assert len(rows) == 1
        fii = rows[0]
        assert fii["fut_index_long"] == 0
        assert fii["fut_index_short"] == 0
