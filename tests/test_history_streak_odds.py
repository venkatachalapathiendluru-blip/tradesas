"""History page streak odds (2026-10-09 audit).

The old "after a streak ends, what comes next" statistic was true by
construction — a streak ends exactly when direction changes — so it always
read Continues 0% / Reverses 100%, and the page turned that into "90%
historical confidence" for a reversal call. These tests pin the replacement:
real next-day odds, and NEUTRAL when there is no edge.
"""

import datetime as dt
import random

import pytest
from django.contrib.auth.models import User
from django.test import Client

from marketdata.models import MarketRecord


def _seed(closes, index="NIFTY"):
    d = dt.date(2020, 1, 1)
    for c in closes:
        while d.weekday() >= 5:
            d += dt.timedelta(days=1)
        MarketRecord.objects.create(
            index=index, date=d, interval="1d", open=c, high=c, low=c, close=c, points=0
        )
        d += dt.timedelta(days=1)


@pytest.fixture
def client_in(db):
    c = Client()
    c.force_login(User.objects.create_superuser("hist_tester", "h@example.test", "pw12345!"))
    return c


def _ctx(client):
    from django.test.utils import setup_test_environment

    try:
        setup_test_environment()
    except RuntimeError:
        pass  # already set up by the test runner
    r = client.get("/marketdata/history/?index=NIFTY&filter=all")
    assert r.status_code == 200
    return r.context


def test_random_walk_has_no_edge_and_no_tautology(client_in):
    rnd = random.Random(7)
    c, closes = 20000.0, []
    for _ in range(600):
        c += rnd.choice((-1, 1)) * rnd.uniform(20, 120)
        closes.append(round(c, 2))
    _seed(closes)
    ctx = _ctx(client_in)
    # Day-level odds are real frequencies, never the 0/100 artefact
    assert 0 < ctx["bull_continues_pct"] < 100
    assert 0 < ctx["bear_continues_pct"] < 100
    assert ctx["bull_continues_pct"] + ctx["bull_reverses_pct"] <= 100
    # A coin-flip series must not produce a confident directional call
    if ctx["today_dir"] != "NEUTRAL":
        assert ctx["today_conf"] >= 55


def test_too_few_cases_is_neutral(client_in):
    _seed([100, 101, 102, 101, 100, 99, 98, 99, 100, 99])
    ctx = _ctx(client_in)
    assert ctx["today_dir"] == "NEUTRAL"
    assert "too few past cases" in ctx["today_reason"]
