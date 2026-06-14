from option_reversal.calculators import calculate_entry_exit


class TestCalculateEntryExit:
    def test_entry_range_default_premium(self):
        result = calculate_entry_exit({}, "BUY_CE")
        assert result["entry_price_min"] == 90.0
        assert result["entry_price_max"] == 110.0
        assert result["stop_loss"] == 70.0

    def test_targets_with_custom_premium(self):
        result = calculate_entry_exit({}, "BUY_CE", 200)
        assert result["target_1"] == 300.0
        assert result["target_2"] == 400.0
        assert result["target_3"] == 600.0
        assert result["entry_price_min"] == 180.0

    def test_stop_loss_30_percent(self):
        result = calculate_entry_exit({}, "BUY_PE", 100)
        assert result["stop_loss"] == 70.0

    def test_pe_signal_same_as_ce(self):
        ce_result = calculate_entry_exit({}, "BUY_CE", 100)
        pe_result = calculate_entry_exit({}, "BUY_PE", 100)
        assert ce_result == pe_result

    def test_pivot_levels_not_used(self):
        with_pivot = calculate_entry_exit({"P": 18500, "R1": 18600}, "BUY_CE", 100)
        without_pivot = calculate_entry_exit({}, "BUY_CE", 100)
        assert with_pivot == without_pivot
