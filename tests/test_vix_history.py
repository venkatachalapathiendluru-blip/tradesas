"""India VIX daily closes → VIXIndicator (marketdata/vix_history.py)."""
import datetime as dt

import pytest


@pytest.mark.django_db
def test_store_closes_computes_each_day_from_prior_days_and_is_idempotent():
    from marketdata.models_indicators import VIXIndicator
    from marketdata.vix_history import store_closes

    d = dt.date(2026, 10, 1)
    closes = [(d + dt.timedelta(days=i), v) for i, v in enumerate([13.0, 13.5, 14.0, 15.0, 14.5, 14.03])]
    assert store_closes(closes) == 6
    last = VIXIndicator.objects.order_by("-date").first()
    assert float(last.vix_value) == 14.03
    assert float(last.vix_change) == pytest.approx(-0.47, abs=0.01)
    assert float(last.vix_5day_avg) == pytest.approx((14.03 + 14.5 + 15.0 + 14.0 + 13.5) / 5, abs=0.01)
    assert store_closes(closes[-1:]) == 1 and VIXIndicator.objects.count() == 6   # upsert, no duplicates


@pytest.mark.django_db
def test_sync_writes_nothing_when_the_download_fails(monkeypatch):
    from marketdata import vix_history
    from marketdata.models_indicators import VIXIndicator

    monkeypatch.setattr(vix_history, "_download", lambda period: [])
    assert vix_history.sync("1mo") == 0 and VIXIndicator.objects.count() == 0
