"""Swing Brief overnight position monitor (marketdata/overnight_monitor.py)."""
import datetime
from unittest.mock import patch

import pytest

from marketdata import overnight_monitor as om
from marketdata.models import NightPlanLog

NOW = om.IST.localize(datetime.datetime(2026, 10, 7, 21, 0))


def _moves(pct):
    return {t: {"pct": pct, "at": "07 Oct 21:00", "moved": True}
            for _, t, k in om.CUES if k == "risk"}


@pytest.mark.parametrize("aligned,label", [
    (0.3, "FAVOURABLE"), (0.1, "NEUTRAL"), (-0.1, "NEUTRAL"),
    (-0.3, "AGAINST YOU"), (-0.6, "EXIT AT OPEN"),
])
def test_verdict_thresholds(aligned, label):
    assert om._verdict(aligned, "PE")[0] == label


@pytest.mark.django_db
@pytest.mark.parametrize("global_pct,side,label", [
    (-1.2, "PE", "FAVOURABLE"),     # global sell-off → gap down helps PE
    (-1.2, "CE", "EXIT AT OPEN"),   # implied −0.6% against CE
    (0.6, "PE", "AGAINST YOU"),     # implied +0.3% against PE
    (0.2, "CE", "NEUTRAL"),
])
def test_implied_gap_verdict(global_pct, side, label):
    with patch.object(om, "_moves_since", return_value=_moves(global_pct)), \
            patch("marketdata.night_engine._macro_event_check", return_value=None):
        d = om.build_monitor("NIFTY", side=side, now=NOW)
    assert d["implied_gap_pct"] == round(0.5 * global_pct, 2)
    assert d["verdict"]["label"] == label


@pytest.mark.django_db
def test_plan_position_used_and_locked_for_anonymous(client):
    NightPlanLog.objects.create(date=NOW.date(), index="SENSEX", side="PE", strike=72600,
                                entry_lo=100, entry_hi=105, stop_loss=80, target1=130,
                                spot=72575, outcome="PENDING")
    with patch.object(om, "_moves_since", return_value=_moves(-0.2)), \
            patch("marketdata.night_engine._macro_event_check", return_value=None), \
            patch.object(om, "last_india_close",
                         return_value=om.IST.localize(datetime.datetime(2026, 10, 7, 15, 30))):
        d = om.build_monitor("SENSEX", now=NOW)
        assert d["side"] == "PE" and d["position"]["strike"] == 72600
        with patch("marketdata.live_lock.viewer_locked", return_value=True):
            j = client.get("/marketdata/api/overnight-monitor/?index=SENSEX").json()
    assert j["locked"] and j["position"] is None and j["side"] is None and j["verdict"] is None
