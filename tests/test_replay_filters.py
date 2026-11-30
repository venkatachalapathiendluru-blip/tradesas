"""Entry-filter comparison in the replay tool (21 Oct 2026): a candidate rule
is judged by the same robustness() bar as exit presets before it goes live."""
from unittest import mock

import pytest

from backtesting import signal_replay as sr


def _t(sid, time, side, net, date="2026-10-21"):
    return {"signal_id": sid, "time": time, "side": side, "net_rs": net, "gross_rs": net, "charges_rs": 0,
            "date": date, "hour": int(time[:2]), "engine": "TREND", "pnl_per_unit": net / 65,
            "entry": 100, "exit_avg": 100 + net / 65, "exit_reason": "T1", "orders": 2,
            "pnl_pct": net / 65, "lot": 65}


@pytest.mark.django_db
def test_compare_filters_keeps_and_drops_the_same_replayed_trades():
    trades = [_t(1, "09:35", "CE", -1400), _t(2, "10:40", "PE", 2000), _t(3, "12:15", "PE", 900)]
    with mock.patch.object(sr, "run", return_value={"trades": trades}), \
         mock.patch.object(sr, "load_signals", return_value=[]), \
         mock.patch("accounts.official_call.official_ids", return_value={2}), \
         mock.patch("accounts.official_call.consensus_map", return_value={2: {"agree": ["OCCHAIN"], "conflict": []}}):
        rows = {r["filter"]: r for r in sr.compare_filters()}
    assert rows["all_signals"]["overall"]["n"] == 3
    assert rows["after_0955"]["overall"]["n"] == 2 and rows["after_0955"]["beats_all"]
    assert rows["official"]["overall"]["n"] == 1
    assert rows["pe_only"]["overall"]["n"] == 2 and rows["ce_only"]["overall"]["n"] == 1
    assert rows["skip_11_13"]["overall"]["n"] == 2
    assert rows["backed"]["overall"]["n"] == 1 and rows["official_backed"]["overall"]["n"] == 1
    assert all(r["robust"]["verdict"] == "NOT PROVEN" for r in rows.values())   # 3 trades, 1 session
