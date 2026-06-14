from option_reversal.calculators import calculate_risk_reward


class TestCalculateRiskReward:
    def test_basic_rr(self, sample_targets):
        result = calculate_risk_reward(100.0, 70.0, sample_targets)
        assert result["risk_amount"] == 30.0
        assert result["reward_t1"] == 50.0
        assert result["reward_t2"] == 100.0
        assert result["reward_t3"] == 200.0
        assert result["ratio_t1"] == 1.67
        assert result["ratio_t2"] == 3.33
        assert result["ratio_t3"] == 6.67

    def test_zero_risk_returns_zero_ratio(self):
        result = calculate_risk_reward(100.0, 100.0, [150.0])
        assert result["risk_amount"] == 0.0
        assert result["ratio_t1"] == 0.0

    def test_negative_risk_returns_zero_ratio(self):
        result = calculate_risk_reward(70.0, 100.0, [150.0])
        assert result["risk_amount"] == -30.0
        assert result["ratio_t1"] == 0.0

    def test_single_target(self):
        result = calculate_risk_reward(100.0, 70.0, [200.0])
        assert result["reward_t1"] == 100.0
        assert result["ratio_t1"] == 3.33
        assert result["reward_t2"] == 0.0
        assert result["reward_t3"] == 0.0

    def test_two_targets(self):
        result = calculate_risk_reward(100.0, 70.0, [150.0, 250.0])
        assert result["reward_t1"] == 50.0
        assert result["reward_t2"] == 150.0
        assert result["reward_t3"] == 0.0
        assert result["ratio_t1"] == 1.67
        assert result["ratio_t2"] == 5.0

    def test_rounding_two_decimals(self):
        result = calculate_risk_reward(99.99, 70.01, [149.99])
        assert result["risk_amount"] == 29.98
        assert result["reward_t1"] == 50.0

    def test_high_premium_values(self):
        result = calculate_risk_reward(5000.0, 3500.0, [7500.0, 10000.0])
        assert result["risk_amount"] == 1500.0
        assert result["reward_t1"] == 2500.0
        assert result["ratio_t1"] == 1.67
