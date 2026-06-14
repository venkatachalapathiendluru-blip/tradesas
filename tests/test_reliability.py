from decimal import Decimal
from datetime import date
from option_reversal.reliability_engine import compute_reliability
from option_reversal.models import OptionReversal


class TestComputeReliability:
    def _make_signal(self, index="NIFTY", **kwargs):
        defaults = dict(
            index=index,
            from_trend="Bearish",
            to_trend="Bullish",
            reversal_date=date.today(),
            confidence_score=50,
        )
        defaults.update(kwargs)
        return OptionReversal.objects.create(**defaults)

    def test_high_confidence_low_drawdown(self, db, sample_signal_kwargs):
        signal = OptionReversal.objects.create(**sample_signal_kwargs)
        pri = compute_reliability(signal)
        assert 60 <= float(pri) <= 100

    def test_medium_confidence_medium_drawdown(self, db):
        signal = self._make_signal(
            confidence_score=50,
            predicted_success_rate=Decimal("50.0"),
            drawdown_pct=Decimal("25.0"),
        )
        pri = compute_reliability(signal)
        assert 30 <= float(pri) <= 80

    def test_low_confidence_high_drawdown(self, db):
        signal = self._make_signal(
            confidence_score=20,
            predicted_success_rate=Decimal("20.0"),
            drawdown_pct=Decimal("50.0"),
        )
        pri = compute_reliability(signal)
        assert 10 <= float(pri) <= 60

    def test_pri_never_exceeds_100(self, db):
        signal = self._make_signal(
            confidence_score=100,
            predicted_success_rate=Decimal("100.0"),
            drawdown_pct=Decimal("0.0"),
        )
        pri = compute_reliability(signal)
        assert float(pri) <= 100

    def test_pri_never_below_0(self, db):
        signal = self._make_signal(
            confidence_score=0,
            predicted_success_rate=Decimal("0.0"),
            drawdown_pct=Decimal("100.0"),
        )
        pri = compute_reliability(signal)
        assert float(pri) >= 0

    def test_drawdown_capped_at_100(self, db):
        signal = self._make_signal(
            confidence_score=50,
            predicted_success_rate=Decimal("50.0"),
            drawdown_pct=Decimal("200.0"),
        )
        pri = compute_reliability(signal)
        assert float(pri) >= 0

    def test_without_predicted_success_rate(self, db):
        signal = self._make_signal(
            confidence_score=60,
            drawdown_pct=Decimal("10.0"),
        )
        pri = compute_reliability(signal)
        assert float(pri) >= 0

    def test_weighted_composition(self, db):
        signal = self._make_signal(
            confidence_score=80,
            predicted_success_rate=Decimal("70.0"),
            drawdown_pct=Decimal("20.0"),
        )
        pri = compute_reliability(signal)
        expected = (70.0 * 0.4) + (80.0 * 0.4) + (0.8 * 100 * 0.2)
        assert abs(float(pri) - expected) < 1.0

    def test_default_values_when_none(self, db):
        signal = self._make_signal(
            confidence_score=None,
            drawdown_pct=Decimal("0.0"),
        )
        pri = compute_reliability(signal)
        assert float(pri) >= 0
