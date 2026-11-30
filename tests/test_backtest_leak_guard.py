"""P1 leak-guard regression tests for marketdata.backtest_engine.

Guards the confirmed data-leakage defect: the backtest decides + enters at
day-dt close, but NSE BHAV EOD option-chain data for day dt is only
published after market close (~4:30 PM). `_bhav_signal` must therefore read
the most recent snapshot strictly BEFORE dt, never the same-day snapshot.

These tests pin that behaviour so the leak cannot regress.
"""

import pytest
from datetime import date, timedelta

from marketdata.backtest_engine import _bhav_signal

pytestmark = [pytest.mark.django_db]


def _mk_rows(dt: date, ce_oi: int, pe_oi: int, expiry: date):
    """Create a small NIFTY snapshot set for one date."""
    from marketdata.models import HistoricalOptionSnapshot

    strikes = [22000, 22500, 23000, 23500, 24000]
    for s in strikes:
        HistoricalOptionSnapshot.objects.create(
            date=dt,
            index="NIFTY",
            expiry=expiry,
            strike=s,
            option_type="CE",
            close_price=100,
            open_int=ce_oi if s == 23000 else ce_oi // 5,
        )
        HistoricalOptionSnapshot.objects.create(
            date=dt,
            index="NIFTY",
            expiry=expiry,
            strike=s,
            option_type="PE",
            close_price=100,
            open_int=pe_oi if s == 23000 else pe_oi // 5,
        )


@pytest.mark.parametrize("bhav_days", [1, 2, 3])
def test_bhav_signal_uses_only_prior_snapshots(bhav_days):
    """Same-day BHAV EOD OI must never feed a same-day close decision."""
    dt = date(2026, 6, 3)  # Wednesday (decision day)
    expiry = date(2026, 6, 9)  # next Tuesday expiry

    # Prior day: weak call interest (PE-heavy) → PE wall behaviour differs
    _mk_rows(dt - timedelta(days=1), ce_oi=100000, pe_oi=400000, expiry=expiry)
    # Same day: strong call interest (CE-heavy → bull OI walls)
    _mk_rows(dt, ce_oi=500000, pe_oi=100000, expiry=expiry)

    result = _bhav_signal("NIFTY", dt, spot=23250, step=50)

    assert result is not None, "prior-day BHAV should be found"
    # Same-day CE-heavy OI (500k CE vs 100k PE) must NOT leak in; prior-day
    # data has PE 4x CE. PCR from prior day ≈ 4.0, from same day ≈ 0.2.
    assert result["pcr"] > 1.0, (
        f"same-day EOD OI leaked into decision: pcr={result['pcr']} "
        "(expected prior-day PE-heavy reading)"
    )


def test_bhav_signal_returns_none_when_only_same_day_snapshot_exists():
    """If the only BHAV row is on the decision day itself, fall back — never leak."""
    dt = date(2026, 6, 3)
    expiry = date(2026, 6, 9)
    _mk_rows(dt, ce_oi=500000, pe_oi=100000, expiry=expiry)

    result = _bhav_signal("NIFTY", dt, spot=23250, step=50)
    assert result is None, (
        "same-day-only BHAV must not be used for a decision at that day's close"
    )


def test_bhav_signal_expiry_selection_still_respects_decision_day():
    """Expiry is chosen relative to the decision day (>= dt), not the snapshot day."""
    dt = date(2026, 6, 3)
    expiry = date(2026, 6, 9)
    _mk_rows(dt - timedelta(days=1), ce_oi=100000, pe_oi=400000, expiry=expiry)
    _mk_rows(dt - timedelta(days=2), ce_oi=500000, pe_oi=100000, expiry=expiry)

    result = _bhav_signal("NIFTY", dt, spot=23250, step=50)
    assert result is not None
    assert result["expiry"] == expiry, (
        "near-expiry must be computed vs the decision day, not the snapshot day"
    )