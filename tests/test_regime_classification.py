from optionchain.prediction_service import _classify_regime, _classify_state


class TestClassifyRegime:
    def test_high_volatility_over_22(self):
        regime = _classify_regime(18500.0, 18400.0, 23.0, 1.0)
        assert regime == "high_volatility"

    def test_elevated_volatility(self):
        regime = _classify_regime(18500.0, 18400.0, 19.0, 1.0)
        assert regime == "elevated_volatility"

    def test_range_bound(self):
        regime = _classify_regime(18500.0, 18495.0, 15.0, 1.0)
        assert regime == "range_bound"

    def test_trending_up(self):
        regime = _classify_regime(18600.0, 18400.0, 15.0, 1.0)
        assert regime == "trending_up"

    def test_trending_down(self):
        regime = _classify_regime(18400.0, 18600.0, 15.0, 1.0)
        assert regime == "trending_down"

    def test_put_support(self):
        regime = _classify_regime(18500.0, None, 15.0, 1.2)
        assert regime == "put_support"

    def test_call_dominated(self):
        regime = _classify_regime(18500.0, None, 15.0, 0.7)
        assert regime == "call_dominated"

    def test_neutral(self):
        regime = _classify_regime(18500.0, None, 15.0, 0.95)
        assert regime == "neutral"

    def test_no_prev_spot_falls_through_to_pcr(self):
        regime = _classify_regime(18500.0, None, 15.0, 0.95)
        assert regime == "neutral"

    def test_vix_takes_priority(self):
        regime = _classify_regime(18600.0, 18400.0, 23.0, 1.2)
        assert regime == "high_volatility"


class TestClassifyState:
    def test_call_premium_dominant(self):
        state = _classify_state(18500.0, 15.0, 120.0, 80.0, 200.0)
        assert state == "call_premium_dominant"

    def test_put_premium_dominant(self):
        state = _classify_state(18500.0, 15.0, 80.0, 120.0, 200.0)
        assert state == "put_premium_dominant"

    def test_fear_elevated(self):
        state = _classify_state(18500.0, 22.0, 100.0, 100.0, 200.0)
        assert state == "fear_elevated"

    def test_complacent(self):
        state = _classify_state(18500.0, 13.0, 100.0, 100.0, 200.0)
        assert state == "complacent"

    def test_balanced(self):
        state = _classify_state(18500.0, 16.0, 100.0, 100.0, 200.0)
        assert state == "balanced"

    def test_zero_straddle_no_crash(self):
        state = _classify_state(18500.0, 16.0, 0.0, 0.0, 0.0)
        assert isinstance(state, str)

    def test_skew_at_exact_boundaries(self):
        state = _classify_state(18500.0, 16.0, 130.0, 100.0, 230.0)
        assert state == "balanced"
