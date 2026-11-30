"""War Room market strip: backtest-backed KPI helpers and honest feed fields."""

import datetime
from decimal import Decimal

import pytest
from django.core.cache import cache


@pytest.mark.django_db
def test_pivot_backtest_counts_touches_and_open_side():
    from marketdata.models import MarketRecord
    from marketdata.views import _pivot_backtest

    cache.delete("pivot_bt_v1:TESTIDX")
    d0 = datetime.date(2020, 1, 1)
    # Alternate two candles: day A (H110 L90 C100 → PP 100, R1 110, S1 90) and
    # day B opening above PP and closing above it, reaching R1 but not S1.
    for i in range(150):
        a = i % 2 == 0
        o, h, l, c = (100, 110, 90, 100) if a else (105, 111, 101, 106)
        MarketRecord.objects.create(
            index="TESTIDX", interval="1d", date=d0 + datetime.timedelta(days=i),
            open=Decimal(o), high=Decimal(h), low=Decimal(l), close=Decimal(c),
        )
    st = _pivot_backtest("TESTIDX")
    assert st["days"] == 149
    assert 0 <= st["touch_R1"] <= 100 and 0 <= st["touch_S2"] <= 100
    # every B day (after an A day) opens above PP 100 and closes above it
    assert st["open_above"] == 100


def test_vix_rank_uses_one_year_range(monkeypatch):
    from marketdata import views

    cache.set("vix_1y_range_v1", (10.0, 30.0), 60)
    assert views._vix_rank_1y(10.0) == 0
    assert views._vix_rank_1y(20.0) == 50
    assert views._vix_rank_1y(30.0) == 100
    assert views._vix_rank_1y(35.0) == 100  # beyond range clamps (range widens)


def test_live_quotes_marks_synthetic_chain_not_live(monkeypatch, client):
    from optionchain import data_cache as dc

    payload = {"spot": 22716.2, "change_pct": -0.28, "source": "synthetic",
               "atm": 22700, "atm_ce": 1, "atm_pe": 1, "straddle": 2, "pcr": 0.8,
               "max_pain": 22850, "day_open": None}
    monkeypatch.setattr(dc, "get", lambda idx: dict(payload))
    monkeypatch.setattr(dc, "get_age", lambda idx: 3.0)
    r = client.get("/marketdata/api/live-quotes/?indices=NIFTY")
    q = r.json()["quotes"]["NIFTY"]
    assert q["feed_source"] == "synthetic"
    assert q["feed_live"] is False          # fresh spot must not imply a live chain
    assert "upstox_authenticated" in r.json()["feed"]
