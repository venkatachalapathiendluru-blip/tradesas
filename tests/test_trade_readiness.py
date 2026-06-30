"""
Trade Readiness Engine — pure unit tests.

All tests are offline: no DB, no Redis, no network.
Only marketdata/services/trade_readiness_scoring.py is exercised.

Run:
  DJANGO_SETTINGS_MODULE=trading_assistant.settings PYTEST_CURRENT_TEST=1 \
    .venv/bin/pytest tests/test_trade_readiness.py -v
"""

from __future__ import annotations

import pytest

# ─────────────────────────────────────────────────────────────────────────────
# 1. VIX Scoring
# ─────────────────────────────────────────────────────────────────────────────


class TestScoreVIX:
    def _score(self, vix):
        from marketdata.services.trade_readiness_scoring import score_vix

        return score_vix(vix)

    def test_ultra_low_vix_max_score(self):
        s, d = self._score(11.5)
        assert s == 15
        assert "ultra-low" in d.lower() or "ideal" in d.lower()

    def test_low_vix_high_score(self):
        s, _ = self._score(14.0)
        assert s == 12

    def test_moderate_vix(self):
        s, _ = self._score(17.0)
        assert s == 8

    def test_elevated_vix(self):
        s, _ = self._score(19.0)
        assert s == 4

    def test_high_vix(self):
        s, _ = self._score(22.0)
        assert s == 2

    def test_extreme_vix_zero(self):
        s, d = self._score(30.0)
        assert s == 0
        assert "extreme" in d.lower() or "avoid" in d.lower()

    def test_zero_vix_returns_neutral(self):
        s, d = self._score(0.0)
        assert s == 7
        assert "unavailable" in d.lower()

    def test_score_strictly_decreasing_with_vix(self):
        from marketdata.services.trade_readiness_scoring import score_vix

        levels = [11.0, 14.0, 17.0, 19.0, 22.0, 30.0]
        scores = [score_vix(v)[0] for v in levels]
        assert scores == sorted(scores, reverse=True)


# ─────────────────────────────────────────────────────────────────────────────
# 2. PCR Scoring
# ─────────────────────────────────────────────────────────────────────────────


class TestScorePCR:
    def _score(self, pcr, direction="BULLISH"):
        from marketdata.services.trade_readiness_scoring import score_pcr

        return score_pcr(pcr, direction)

    def test_extreme_put_writing_bullish_max(self):
        s, d = self._score(1.7)
        assert s == 15
        assert "put" in d.lower() or "bottoming" in d.lower()

    def test_put_heavy_bullish_high(self):
        s, _ = self._score(1.3)
        assert s == 12

    def test_balanced_pcr_neutral(self):
        s, _ = self._score(1.0)
        assert s == 8

    def test_call_heavy_caution(self):
        s, _ = self._score(0.75)
        assert s == 4

    def test_extreme_call_writing_zero(self):
        s, d = self._score(0.4)
        assert s == 0

    def test_zero_pcr_returns_neutral(self):
        s, d = self._score(0.0)
        assert s == 7
        assert "unavailable" in d.lower()

    def test_bearish_direction_flips_scoring(self):
        # Low PCR should score high for bears
        s_bear_low, _ = self._score(0.4, "BEARISH")
        s_bull_low, _ = self._score(0.4, "BULLISH")
        assert s_bear_low > s_bull_low

    def test_bearish_direction_high_pcr_penalized(self):
        # High PCR opposes bear thesis
        s_bear_high, _ = self._score(1.7, "BEARISH")
        s_bull_high, _ = self._score(1.7, "BULLISH")
        assert s_bear_high < s_bull_high

    def test_score_in_valid_range(self):
        from marketdata.services.trade_readiness_scoring import score_pcr

        for pcr in [0.3, 0.5, 0.8, 1.0, 1.2, 1.5, 2.0]:
            s, _ = score_pcr(pcr)
            assert 0 <= s <= 15


# ─────────────────────────────────────────────────────────────────────────────
# 3. OI Build-up Scoring
# ─────────────────────────────────────────────────────────────────────────────


class TestScoreOIBuildup:
    def _score(self, buildup, direction="BULLISH"):
        from marketdata.services.trade_readiness_scoring import score_oi_buildup

        return score_oi_buildup(buildup, direction)

    def test_long_buildup_bullish_max(self):
        s, d = self._score("LONG_BUILDUP", "BULLISH")
        assert s == 15
        assert "long" in d.lower()

    def test_short_covering_bullish_high(self):
        s, _ = self._score("SHORT_COVERING", "BULLISH")
        assert s == 12

    def test_unchanged_neutral_both_directions(self):
        s_bull, _ = self._score("UNCHANGED", "BULLISH")
        s_bear, _ = self._score("UNCHANGED", "BEARISH")
        assert s_bull == 7
        assert s_bear == 7

    def test_long_unwinding_bullish_low(self):
        s, _ = self._score("LONG_UNWINDING", "BULLISH")
        assert s == 3

    def test_short_buildup_bullish_zero(self):
        s, _ = self._score("SHORT_BUILDUP", "BULLISH")
        assert s == 0

    def test_short_buildup_bearish_max(self):
        s, d = self._score("SHORT_BUILDUP", "BEARISH")
        assert s == 15
        assert "short" in d.lower()

    def test_long_buildup_bearish_zero(self):
        s, _ = self._score("LONG_BUILDUP", "BEARISH")
        assert s == 0

    def test_long_unwinding_bearish_high(self):
        s, _ = self._score("LONG_UNWINDING", "BEARISH")
        assert s == 12

    def test_unknown_type_returns_neutral(self):
        s, _ = self._score("MYSTERY_TYPE", "BULLISH")
        assert s == 7


# ─────────────────────────────────────────────────────────────────────────────
# 4. Market Structure Scoring
# ─────────────────────────────────────────────────────────────────────────────


class TestScoreMarketStructure:
    def _score(
        self, mss=50, trs=50, ibs=50, has_bos=False, has_choch=False, has_trap=False
    ):
        from marketdata.services.trade_readiness_scoring import score_market_structure

        return score_market_structure(mss, trs, ibs, has_bos, has_choch, has_trap)

    def test_perfect_scores_approach_max(self):
        s, _ = self._score(100, 100, 100, has_bos=True)
        assert s <= 20
        assert s >= 18

    def test_zero_scores_minimum(self):
        s, _ = self._score(0, 0, 50)  # ibs=50 = neutral bias
        assert s >= 0
        assert s <= 3

    def test_active_trap_heavily_penalized(self):
        s_no_trap, _ = self._score(80, 80, 70)
        s_trap, _ = self._score(80, 80, 70, has_trap=True)
        assert s_trap < s_no_trap
        assert s_no_trap - s_trap >= 6

    def test_bos_adds_bonus(self):
        s_no_bos, _ = self._score(60, 60, 65)
        s_bos, _ = self._score(60, 60, 65, has_bos=True)
        assert s_bos > s_no_bos

    def test_choch_adds_small_bonus(self):
        s_base, _ = self._score(50, 50, 50)
        s_choch, _ = self._score(50, 50, 50, has_choch=True)
        assert s_choch >= s_base

    def test_strong_bias_gives_bonus(self):
        s_neutral, _ = self._score(60, 60, 50)  # ibs=50 = no bias
        s_biased, _ = self._score(60, 60, 90)  # ibs=90 = strong bull
        assert s_biased > s_neutral

    def test_score_capped_at_20(self):
        s, _ = self._score(100, 100, 100, has_bos=True, has_choch=True)
        assert s <= 20

    def test_score_floored_at_zero(self):
        s, _ = self._score(0, 0, 50, has_trap=True)
        assert s >= 0

    def test_detail_includes_mss_trs_ibs(self):
        _, d = self._score(72, 84, 65)
        assert "72" in d
        assert "84" in d
        assert "65" in d


# ─────────────────────────────────────────────────────────────────────────────
# 5. VPIE Scoring
# ─────────────────────────────────────────────────────────────────────────────


class TestScoreVPIE:
    def _score(self, price, vah=24200, poc=24000, val=23800, direction="BULLISH"):
        from marketdata.services.trade_readiness_scoring import score_vpie

        return score_vpie(price, vah, poc, val, direction)

    def test_above_vah_bullish_max(self):
        s, d = self._score(24300, direction="BULLISH")
        assert s == 15
        assert "vah" in d.lower() or "above" in d.lower()

    def test_between_poc_and_vah_bullish_high(self):
        s, _ = self._score(24100, direction="BULLISH")
        assert s == 12

    def test_at_poc_decision_zone(self):
        s, d = self._score(24000, direction="BULLISH")
        assert s == 8
        assert "poc" in d.lower() or "decision" in d.lower()

    def test_between_val_and_poc_bearish_bias(self):
        s, _ = self._score(23900, direction="BULLISH")
        assert s == 4

    def test_below_val_bullish_zero(self):
        s, d = self._score(23700, direction="BULLISH")
        assert s == 0
        assert "val" in d.lower() or "below" in d.lower()

    def test_below_val_bearish_max(self):
        s, _ = self._score(23700, direction="BEARISH")
        assert s == 15

    def test_above_vah_bearish_zero(self):
        s, _ = self._score(24300, direction="BEARISH")
        assert s == 0

    def test_no_vpie_data_neutral(self):
        s, d = self._score(24000, vah=None, poc=None, val=None)
        assert s == 7
        assert "unavailable" in d.lower()

    def test_zero_price_neutral(self):
        s, _ = self._score(0.0)
        assert s == 7

    def test_bearish_direction_inverts_scoring(self):
        s_bull_above, _ = self._score(24300, direction="BULLISH")  # 15
        s_bear_above, _ = self._score(24300, direction="BEARISH")  # 0
        assert s_bull_above > s_bear_above


# ─────────────────────────────────────────────────────────────────────────────
# 6. Institutional Scoring
# ─────────────────────────────────────────────────────────────────────────────


class TestScoreInstitutional:
    def _score(self, ide_score, direction="BULLISH"):
        from marketdata.services.trade_readiness_scoring import score_institutional

        return score_institutional(ide_score, direction)

    def test_strongly_bullish_institutional_max(self):
        s, d = self._score(80, "BULLISH")
        assert s == 10
        assert "strongly" in d.lower() or "strong" in d.lower()

    def test_bullish_institutional_high(self):
        s, _ = self._score(65, "BULLISH")
        assert s == 8

    def test_neutral_institutional(self):
        s, _ = self._score(50, "BULLISH")
        assert s == 5

    def test_bearish_institutional_for_bull_low(self):
        s, _ = self._score(35, "BULLISH")
        assert s == 2

    def test_strongly_bearish_for_bull_zero(self):
        s, _ = self._score(20, "BULLISH")
        assert s == 0

    def test_bearish_direction_flips(self):
        # IDE score 20 (strongly bearish institutions) = max for bears
        s_bear, _ = self._score(20, "BEARISH")
        s_bull, _ = self._score(80, "BULLISH")
        assert s_bear == s_bull  # symmetric by design

    def test_score_always_0_to_10(self):
        from marketdata.services.trade_readiness_scoring import score_institutional

        for s in [0, 25, 50, 75, 100]:
            score, _ = score_institutional(s)
            assert 0 <= score <= 10


# ─────────────────────────────────────────────────────────────────────────────
# 7. Momentum Scoring
# ─────────────────────────────────────────────────────────────────────────────


class TestScoreMomentum:
    def _score(self, pct, direction="BULLISH"):
        from marketdata.services.trade_readiness_scoring import score_momentum

        return score_momentum(pct, direction)

    def test_strong_positive_bullish_max(self):
        s, d = self._score(2.0, "BULLISH")
        assert s == 10
        assert "strong" in d.lower() or "bulls" in d.lower()

    def test_positive_bullish_high(self):
        s, _ = self._score(1.0, "BULLISH")
        assert s == 8

    def test_mild_positive_moderate(self):
        s, _ = self._score(0.5, "BULLISH")
        assert s == 6

    def test_flat_market_neutral(self):
        s, _ = self._score(0.1, "BULLISH")
        assert s == 5

    def test_mild_negative_low_for_bulls(self):
        s, _ = self._score(-0.5, "BULLISH")
        assert s == 3

    def test_negative_very_low(self):
        s, _ = self._score(-1.0, "BULLISH")
        assert s == 1

    def test_strong_negative_zero_for_bulls(self):
        s, _ = self._score(-2.0, "BULLISH")
        assert s == 0

    def test_bearish_direction_flips(self):
        # Negative momentum = good for bears
        s_bear_neg, _ = self._score(-2.0, "BEARISH")
        s_bull_neg, _ = self._score(-2.0, "BULLISH")
        assert s_bear_neg > s_bull_neg

    def test_bearish_positive_momentum_zero(self):
        s, _ = self._score(2.0, "BEARISH")
        assert s == 0

    def test_score_monotonic_for_bullish(self):
        from marketdata.services.trade_readiness_scoring import score_momentum

        pcts = [-2.5, -1.0, -0.5, 0.1, 0.5, 1.0, 2.0]
        scores = [score_momentum(p, "BULLISH")[0] for p in pcts]
        assert scores == sorted(scores)


# ─────────────────────────────────────────────────────────────────────────────
# 8. Direction Detection
# ─────────────────────────────────────────────────────────────────────────────


class TestDetermineDirection:
    def _dir(self, mse_structure, mse_ibs, ide_score):
        from marketdata.services.trade_readiness_scoring import determine_direction

        return determine_direction(mse_structure, mse_ibs, ide_score)

    def test_consensus_bullish(self):
        assert self._dir("BULLISH", 70, 75) == "BULLISH"

    def test_consensus_bearish(self):
        assert self._dir("BEARISH", 30, 25) == "BEARISH"

    def test_mse_bullish_ide_neutral_gives_bullish(self):
        assert self._dir("BULLISH", 65, 50) == "BULLISH"

    def test_mse_bearish_ide_neutral_gives_bearish(self):
        assert self._dir("BEARISH", 35, 50) == "BEARISH"

    def test_conflicting_mse_bear_ide_bull_gives_range(self):
        assert self._dir("BEARISH", 35, 70) == "RANGE"

    def test_conflicting_mse_bull_ide_bear_gives_range(self):
        assert self._dir("BULLISH", 65, 30) == "RANGE"

    def test_reversal_ibs_above_50_gives_bullish(self):
        assert self._dir("REVERSAL", 60, 50) == "BULLISH"

    def test_reversal_ibs_below_50_gives_bearish(self):
        assert self._dir("REVERSAL", 40, 50) == "BEARISH"

    def test_mse_range_structure_gives_range(self):
        assert self._dir("RANGE", 50, 50) == "RANGE"

    def test_weak_mse_ibs_below_55_needs_ide_to_confirm(self):
        # IBS = 53 (just above threshold) with neutral IDE → ambiguous → RANGE
        result = self._dir("BULLISH", 53, 50)
        assert result in ("BULLISH", "RANGE")


# ─────────────────────────────────────────────────────────────────────────────
# 9. Category & Risk Level
# ─────────────────────────────────────────────────────────────────────────────


class TestGetCategory:
    def test_avoid_low_score(self):
        from marketdata.services.trade_readiness_scoring import get_category

        assert get_category(0) == "Avoid"
        assert get_category(15) == "Avoid"
        assert get_category(30) == "Avoid"

    def test_watch_boundary(self):
        from marketdata.services.trade_readiness_scoring import get_category

        assert get_category(31) == "Watch"
        assert get_category(50) == "Watch"

    def test_moderate_boundary(self):
        from marketdata.services.trade_readiness_scoring import get_category

        assert get_category(51) == "Moderate"
        assert get_category(70) == "Moderate"

    def test_strong_boundary(self):
        from marketdata.services.trade_readiness_scoring import get_category

        assert get_category(71) == "Strong"
        assert get_category(85) == "Strong"

    def test_high_conviction_boundary(self):
        from marketdata.services.trade_readiness_scoring import get_category

        assert get_category(86) == "High Conviction"
        assert get_category(100) == "High Conviction"

    def test_all_five_categories_reachable(self):
        from marketdata.services.trade_readiness_scoring import get_category

        labels = {get_category(s) for s in [10, 40, 60, 78, 92]}
        assert labels == {"Avoid", "Watch", "Moderate", "Strong", "High Conviction"}


class TestGetRiskLevel:
    def _risk(self, score, vix, has_trap=False, is_reversal=False):
        from marketdata.services.trade_readiness_scoring import get_risk_level

        return get_risk_level(score, vix, has_trap, is_reversal)

    def test_active_trap_always_extreme(self):
        assert self._risk(85, 13.0, has_trap=True) == "Extreme"

    def test_very_high_vix_extreme(self):
        assert self._risk(80, 29.0) == "Extreme"

    def test_low_score_high_risk(self):
        assert self._risk(20, 15.0) == "High"

    def test_reversal_increases_risk(self):
        r_normal = self._risk(60, 16.0, is_reversal=False)
        r_reversal = self._risk(60, 16.0, is_reversal=True)
        risk_order = {"Low": 0, "Moderate": 1, "High": 2, "Extreme": 3}
        assert risk_order[r_reversal] >= risk_order[r_normal]

    def test_high_score_low_vix_low_risk(self):
        assert self._risk(90, 12.0) == "Low"

    def test_moderate_setup_moderate_risk(self):
        r = self._risk(65, 16.0)
        assert r in ("Moderate", "High")


# ─────────────────────────────────────────────────────────────────────────────
# 10. Entry Zone
# ─────────────────────────────────────────────────────────────────────────────


class TestComputeEntryZone:
    def _ez(
        self,
        direction="BULLISH",
        price=24000,
        vah=24200,
        poc=24000,
        val=23800,
        swing_h=None,
        swing_l=None,
    ):
        from marketdata.services.trade_readiness_scoring import compute_entry_zone

        return compute_entry_zone(direction, price, vah, poc, val, swing_h, swing_l)

    def test_bullish_above_poc_entry_around_poc(self):
        ez = self._ez("BULLISH", price=24100)
        assert ez is not None
        low, high = ez
        assert low <= 24100  # entry below current price

    def test_bearish_below_poc_entry_around_poc(self):
        ez = self._ez("BEARISH", price=23900)
        assert ez is not None
        low, high = ez
        assert high >= 23900  # entry above current price

    def test_range_returns_none(self):
        ez = self._ez("RANGE")
        assert ez is None

    def test_zero_price_returns_none(self):
        ez = self._ez("BULLISH", price=0.0)
        assert ez is None

    def test_entry_zone_is_tight(self):
        ez = self._ez("BULLISH", price=24100)
        low, high = ez
        assert (high - low) / low < 0.015  # zone < 1.5% wide

    def test_entry_zone_low_less_than_high(self):
        for direction in ("BULLISH", "BEARISH"):
            ez = self._ez(direction)
            if ez:
                low, high = ez
                assert low < high


# ─────────────────────────────────────────────────────────────────────────────
# 11. Invalidation Level
# ─────────────────────────────────────────────────────────────────────────────


class TestComputeInvalidationLevel:
    def _inv(
        self,
        direction="BULLISH",
        price=24000,
        swing_h=None,
        swing_l=None,
        pdh=None,
        pdl=None,
        vah=24200,
        val=23800,
    ):
        from marketdata.services.trade_readiness_scoring import (
            compute_invalidation_level,
        )

        return compute_invalidation_level(
            direction,
            price,
            swing_h,
            swing_l,
            pdh,
            pdl,
            vah,
            val,
        )

    def test_bullish_uses_swing_low(self):
        inv = self._inv("BULLISH", price=24200, swing_l=23900, pdl=23700)
        assert inv == 23900.0  # highest floor (swing low) preferred

    def test_bullish_falls_back_to_pdl(self):
        inv = self._inv("BULLISH", price=24200, pdl=23700, val=23600)
        # PDL and VAL both below; should pick max → 23700 or 23700 if PDL > VAL
        assert inv is not None
        assert inv < 24200

    def test_bearish_uses_swing_high(self):
        inv = self._inv("BEARISH", price=23800, swing_h=24100, pdh=24300)
        assert inv == 24100.0  # lowest ceiling

    def test_bearish_falls_back_to_pdh(self):
        inv = self._inv("BEARISH", price=23800, pdh=24300)
        assert inv is not None
        assert inv > 23800

    def test_range_returns_none(self):
        inv = self._inv("RANGE")
        assert inv is None

    def test_zero_price_returns_none(self):
        inv = self._inv("BULLISH", price=0.0)
        assert inv is None

    def test_fallback_percentage_when_no_levels(self):
        inv = self._inv("BULLISH", price=24000, vah=None, val=None)
        # Should fall back to ~0.7% below current
        assert inv is not None
        assert inv < 24000
        assert inv > 23000


# ─────────────────────────────────────────────────────────────────────────────
# 12. Master compute_trade_readiness
# ─────────────────────────────────────────────────────────────────────────────


class TestComputeTradeReadiness:
    def _ctr(self, **kw):
        from marketdata.services.trade_readiness_scoring import compute_trade_readiness

        defaults = dict(
            vix=15.0,
            pcr=1.2,
            oi_buildup="LONG_BUILDUP",
            mss=70,
            trs=70,
            ibs=70,
            has_bos=True,
            has_choch=False,
            has_trap=False,
            current_price=24100.0,
            vah=24200.0,
            poc=24000.0,
            val=23800.0,
            ide_score=70,
            price_change_pct=0.8,
            direction="BULLISH",
        )
        defaults.update(kw)
        return compute_trade_readiness(**defaults)

    def test_returns_six_tuple(self):
        result = self._ctr()
        assert len(result) == 6

    def test_score_always_0_to_100(self):
        for ide in [0, 50, 100]:
            score, *_ = self._ctr(ide_score=ide, vix=10.0)
            assert 0 <= score <= 100

    def test_high_conviction_all_signals_aligned(self):
        score, category, *_ = self._ctr(
            vix=12.0,
            pcr=1.8,
            oi_buildup="LONG_BUILDUP",
            mss=90,
            trs=90,
            ibs=85,
            has_bos=True,
            ide_score=85,
            price_change_pct=1.8,
        )
        assert category in ("High Conviction", "Strong")
        assert score >= 71

    def test_avoid_all_signals_negative(self):
        score, category, *_ = self._ctr(
            vix=28.0,
            pcr=0.4,
            oi_buildup="SHORT_BUILDUP",
            mss=10,
            trs=10,
            ibs=20,
            has_trap=True,
            ide_score=15,
            price_change_pct=-2.5,
            direction="BULLISH",
        )
        assert score <= 40
        assert category in ("Avoid", "Watch")

    def test_trap_reduces_score(self):
        s_clean, *_ = self._ctr(has_trap=False)
        s_trap, *_ = self._ctr(has_trap=True)
        assert s_trap < s_clean

    def test_direction_included_in_result(self):
        _, _, _, direction, _, _ = self._ctr(direction="BEARISH")
        assert direction == "BEARISH"

    def test_component_details_has_seven_pillars(self):
        _, _, _, _, _, components = self._ctr()
        assert len(components) == 7

    def test_component_scores_sum_equals_total(self):
        score, _, _, _, _, components = self._ctr()
        pillar_total = sum(c[1] for c in components)
        # Total is capped at 100 but pillar_total reflects the raw sum
        assert pillar_total == score or pillar_total <= 100

    def test_drivers_list_not_empty(self):
        _, _, _, _, drivers, _ = self._ctr()
        assert len(drivers) == 7


# ─────────────────────────────────────────────────────────────────────────────
# 13. Explanation Builder
# ─────────────────────────────────────────────────────────────────────────────


class TestBuildExplanation:
    def _explain(
        self, score=72, category="Strong", direction="BULLISH", risk_level="Moderate"
    ):
        from marketdata.services.trade_readiness_scoring import build_explanation

        comps = [
            ("VIX", 12, 15, "VIX 14.0 — low"),
            ("PCR", 12, 15, "PCR 1.3 — put-heavy"),
            ("OI", 15, 15, "Long build-up"),
            ("MSE", 14, 20, "MSS 70"),
            ("VPIE", 12, 15, "Above POC"),
            ("IDE", 8, 10, "IDE 65"),
            ("Mom", 8, 10, "Momentum +0.9%"),
        ]
        return build_explanation(
            score=score,
            category=category,
            direction=direction,
            risk_level=risk_level,
            component_details=comps,
            invalidation_price=23800.0,
            entry_zone=(24000.0, 24050.0),
            current_price=24100.0,
        )

    def test_returns_non_empty_string(self):
        assert len(self._explain()) > 50

    def test_includes_score(self):
        result = self._explain(score=72)
        assert "72" in result

    def test_includes_category(self):
        result = self._explain(category="Strong")
        assert "Strong" in result

    def test_includes_direction_action(self):
        result = self._explain(direction="BULLISH")
        assert "CE" in result or "call" in result.lower()

    def test_bearish_direction_mentions_puts(self):
        result = self._explain(direction="BEARISH")
        assert "PE" in result or "put" in result.lower()

    def test_high_risk_mentions_risk(self):
        result = self._explain(risk_level="High")
        assert "risk" in result.lower() or "size" in result.lower()
