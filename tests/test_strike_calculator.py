from option_reversal.calculators import calculate_strikes


class TestCalculateStrikes:
    def test_nifty_ce_strikes(self, sample_strike_params):
        result = calculate_strikes(**sample_strike_params)
        assert result["atm_strike"] == 18500
        assert result["itm_strike"] == 18450
        assert result["otm_strike"] == 18550
        assert result["deep_otm_strike"] == 18600

    def test_nifty_pe_strikes(self, sample_pe_strike_params):
        result = calculate_strikes(**sample_pe_strike_params)
        assert result["atm_strike"] == 18500
        assert result["itm_strike"] == 18550
        assert result["otm_strike"] == 18450
        assert result["deep_otm_strike"] == 18400

    def test_banknifty_ce_strikes(self, sample_banknifty_strike_params):
        result = calculate_strikes(**sample_banknifty_strike_params)
        assert result["atm_strike"] == 44000
        assert result["itm_strike"] == 43900
        assert result["otm_strike"] == 44100
        assert result["deep_otm_strike"] == 44200

    def test_sensex_pe_strikes(self, sample_sensex_strike_params):
        result = calculate_strikes(**sample_sensex_strike_params)
        assert result["atm_strike"] == 62000
        assert result["itm_strike"] == 62100
        assert result["otm_strike"] == 61900
        assert result["deep_otm_strike"] == 61800

    def test_spot_in_result(self, sample_strike_params):
        result = calculate_strikes(**sample_strike_params)
        assert result["spot_price"] == 18500.0

    def test_rounding_behavior(self):
        result = calculate_strikes(18473.5, "BUY_CE", "NIFTY")
        assert result["atm_strike"] == 18450

    def test_banknifty_pe_strikes(self):
        result = calculate_strikes(44123.0, "BUY_PE", "BANKNIFTY")
        assert result["atm_strike"] == 44100
        assert result["itm_strike"] == 44200
        assert result["otm_strike"] == 44000
        assert result["deep_otm_strike"] == 43900
