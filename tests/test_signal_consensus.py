from accounts.signal_engine import (
    INDICES,
    STEP,
    _market_open,
)


class TestSignalEngineConstants:
    def test_indices_list(self):
        assert "NIFTY" in INDICES
        assert "BANKNIFTY" in INDICES
        assert "SENSEX" in INDICES
        assert len(INDICES) == 3

    def test_step_values(self):
        assert STEP["NIFTY"] == 50
        assert STEP["BANKNIFTY"] == 100
        assert STEP["SENSEX"] == 200

    def test_market_open_returns_bool(self):
        result = _market_open()
        assert isinstance(result, bool)
