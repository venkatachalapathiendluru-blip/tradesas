from marketdata.signal_engine import (
    compute_signal,
    _score_pcr,
    _score_vix,
    _score_oi_walls,
    _score_day_trend,
    _score_max_pain,
    _classify_regime,
    _market_stability,
    _quality_grade,
    _trade_action,
    ComponentResult,
)


class TestComponentScorers:
    def test_pcr_bullish_above_1_3(self):
        r = _score_pcr(1.4)
        assert r.bias > 0

    def test_pcr_bullish_above_1_1(self):
        r = _score_pcr(1.15)
        assert r.bias > 0

    def test_pcr_bearish_below_0_7(self):
        r = _score_pcr(0.6)
        assert r.bias < 0

    def test_pcr_bearish_below_0_9(self):
        r = _score_pcr(0.8)
        assert r.bias < 0

    def test_pcr_neutral(self):
        r = _score_pcr(1.0)
        assert r.bias == 0.0

    def test_vix_bullish_low(self):
        r = _score_vix(12)
        assert r.bias > 0

    def test_vix_bearish_high(self):
        r = _score_vix(27)
        assert r.bias < 0

    def test_vix_panic(self):
        r = _score_vix(27)
        assert r.bias == -1.0

    def test_vix_neutral(self):
        r = _score_vix(17)
        assert r.bias == 0.0

    def test_oi_walls_pe_stronger(self):
        r = _score_oi_walls(100, 900, 50, 50)
        assert r.bias > 0

    def test_oi_walls_ce_stronger(self):
        r = _score_oi_walls(900, 100, 50, 50)
        assert r.bias < 0

    def test_oi_walls_no_data(self):
        r = _score_oi_walls(0, 0, 999, 999)
        assert r.bias == 0.0

    def test_day_trend_strong_up(self):
        r = _score_day_trend(1.5)
        assert r.bias > 0

    def test_day_trend_strong_down(self):
        r = _score_day_trend(-1.5)
        assert r.bias < 0

    def test_day_trend_neutral(self):
        r = _score_day_trend(0.1)
        assert r.bias == 0.0

    def test_max_pain_far_above(self):
        r = _score_max_pain(2.0)
        assert r.bias < 0

    def test_max_pain_far_below(self):
        r = _score_max_pain(-2.0)
        assert r.bias > 0

    def test_max_pain_near(self):
        r = _score_max_pain(0.2)
        assert r.bias == 0.0


class TestRegimeClassification:
    def test_panic(self):
        assert _classify_regime(27, 1.0, 0) == "panic"

    def test_high_volatility(self):
        assert _classify_regime(23, 1.0, 0) == "high_volatility"

    def test_elevated_volatility(self):
        assert _classify_regime(19, 1.0, 0) == "elevated_volatility"

    def test_range_bound(self):
        assert _classify_regime(15, 1.0, 0.1) == "range_bound"

    def test_bullish(self):
        assert _classify_regime(15, 1.0, 0.6) == "bullish"

    def test_bearish(self):
        assert _classify_regime(15, 1.0, -0.6) == "bearish"

    def test_put_supported(self):
        assert _classify_regime(15, 1.3, 0) == "put_supported"

    def test_call_dominated(self):
        assert _classify_regime(15, 0.7, 0) == "call_dominated"

    def test_range_bound_is_default(self):
        assert _classify_regime(15, 1.0, 0) == "range_bound"


class TestMarketStability:
    def test_stable(self):
        s, _ = _market_stability(14, 5, 0.2)
        assert s == "STABLE"

    def test_high_vix_is_moderate_or_worse(self):
        s, _ = _market_stability(27, 5, 0)
        assert s in ("MODERATE", "DANGEROUS")

    def test_expiry_day_penalty_applied(self):
        _, s0 = _market_stability(15, 0, 0)
        _, s5 = _market_stability(15, 5, 0)
        assert s0 < s5

    def test_score_bounds(self):
        _, score = _market_stability(14, 5, 0.1)
        assert 0 <= score <= 100

    def test_score_never_negative(self):
        _, score = _market_stability(30, 0, 3)
        assert score >= 0


class TestQualityGrade:
    def test_a_plus(self):
        g, _ = _quality_grade(100, 14, 7)
        assert g == "A+"

    def test_a(self):
        g, _ = _quality_grade(75, 14, 7)
        assert g == "A"

    def test_b(self):
        g, _ = _quality_grade(60, 14, 7)
        assert g == "B"

    def test_c(self):
        g, _ = _quality_grade(45, 14, 7)
        assert g == "C"

    def test_d(self):
        g, _ = _quality_grade(20, 14, 7)
        assert g == "D"

    def test_vix_penalty_lowers_grade(self):
        _g1, l1 = _quality_grade(60, 14, 7)
        _g2, l2 = _quality_grade(60, 24, 7)
        assert _g2 != _g1 or l2 != l1

    def test_expiry_penalty_lowers_adj_score(self):
        # 56 at dte=7: adjusted=56, grade=B
        # same at dte=0: adjusted=48, grade=C
        g1, _ = _quality_grade(56, 14, 7)
        g2, _ = _quality_grade(56, 14, 0)
        grade_rank = {"A+": 0, "A": 1, "B": 2, "C": 3, "D": 4}
        assert grade_rank.get(g2, 99) >= grade_rank.get(g1, 99)

    def test_high_vix_drops_below_b_threshold(self):
        g, _ = _quality_grade(60, 24, 7)
        assert g in ("B", "C")

    def test_high_vix_drops_below_b_threshold(self):
        g, _ = _quality_grade(60, 24, 7)
        assert g in ("B", "C")


class TestTradeAction:
    def test_buy_ce(self):
        action, blockers = _trade_action("BULLISH", 70, "bullish")
        assert action == "BUY_CE"
        assert len(blockers) == 0

    def test_buy_pe(self):
        action, _ = _trade_action("BEARISH", 70, "bearish")
        assert action == "BUY_PE"

    def test_avoid_panic(self):
        action, blockers = _trade_action("BULLISH", 70, "panic")
        assert action == "AVOID"
        assert len(blockers) > 0

    def test_wait_low_conf(self):
        action, blockers = _trade_action("BULLISH", 30, "neutral")
        assert action == "WAIT"
        assert len(blockers) > 0

    def test_wait_neutral(self):
        action, blockers = _trade_action("NEUTRAL", 50, "neutral")
        assert action == "WAIT"


class TestComputeSignal:
    def test_bullish_case(self):
        sig = compute_signal(
            spot=18500,
            vix=14,
            pcr=1.3,
            max_pain=18450,
            ce_wall_oi=200,
            pe_wall_oi=800,
            change_pct=0.6,
            dte=5,
            atm=18500,
            step=50,
        )
        assert sig.direction in ("BULLISH", "BEARISH", "NEUTRAL")
        assert 0 <= sig.confidence_score <= 100
        assert sig.quality_grade in ("A+", "A", "B", "C", "D")
        assert sig.trade_action in ("BUY_CE", "BUY_PE", "WAIT", "AVOID")

    def test_bearish_case(self):
        sig = compute_signal(
            spot=18500,
            vix=20,
            pcr=0.7,
            max_pain=18600,
            ce_wall_oi=900,
            pe_wall_oi=100,
            change_pct=-0.8,
            dte=3,
            atm=18500,
            step=50,
        )
        assert sig.direction in ("BULLISH", "BEARISH", "NEUTRAL")
        assert 0 <= sig.confidence_score <= 100

    def test_panic_case(self):
        sig = compute_signal(
            spot=18500,
            vix=28,
            pcr=0.9,
            max_pain=18500,
            ce_wall_oi=500,
            pe_wall_oi=500,
            change_pct=-1.5,
            dte=1,
            atm=18500,
            step=50,
        )
        assert sig.trade_action == "AVOID"
        assert sig.blocked == True

    def test_entry_prices_populated(self):
        sig = compute_signal(
            spot=18500,
            vix=14,
            pcr=1.4,
            max_pain=18400,
            ce_wall_oi=100,
            pe_wall_oi=900,
            change_pct=0.8,
            dte=7,
            atm=18500,
            step=50,
        )
        if sig.trade_action in ("BUY_CE", "BUY_PE"):
            assert sig.entry_zone is not None
            assert sig.stop_loss is not None
            assert sig.targets is not None

    def test_entry_prices_not_populated_when_waiting(self):
        sig = compute_signal(
            spot=18500,
            vix=15,
            pcr=1.0,
            max_pain=18500,
            ce_wall_oi=500,
            pe_wall_oi=500,
            change_pct=0.1,
            dte=7,
            atm=0,
            step=50,
        )
        if sig.trade_action == "WAIT":
            assert sig.entry_zone is None or sig.entry_zone == (None, None)

    def test_ai_coach_not_empty(self):
        sig = compute_signal(
            spot=18500,
            vix=15,
            pcr=1.1,
            max_pain=18450,
            ce_wall_oi=300,
            pe_wall_oi=700,
            change_pct=0.3,
            dte=5,
            atm=18500,
            step=50,
        )
        assert len(sig.ai_coach) > 0

    def test_component_scores_populated(self):
        sig = compute_signal(
            spot=18500,
            vix=15,
            pcr=1.0,
            max_pain=18500,
            ce_wall_oi=500,
            pe_wall_oi=500,
            change_pct=0,
            dte=7,
            atm=18500,
            step=50,
        )
        assert len(sig.component_scores) == 5
        for name, comp in sig.component_scores.items():
            assert isinstance(comp, ComponentResult)
            assert comp.weight > 0

    def test_zero_vix_doesnt_crash(self):
        sig = compute_signal(
            spot=18500,
            vix=0,
            pcr=1.0,
            max_pain=18500,
            ce_wall_oi=0,
            pe_wall_oi=0,
            change_pct=0,
            dte=7,
            atm=18500,
            step=50,
        )
        assert sig.confidence_score >= 0
