"""Swing Brief view-model (marketdata/swing_brief_ui.py)."""
import datetime
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from marketdata import swing_brief_ui as ui

IST = ui.IST
PLAN = {"trade_permission": "BUY_PE", "direction_bias": "MILD_BEARISH", "pcr": 1.06, "vix": 14.5,
        "market_regime": "SIDEWAYS", "eod": {"last_60m_momentum": "AGGRESSIVE_SELLING",
                                             "smart_money_direction": "BEARISH"},
        "scenario": {"bullish_prob": 31.6, "bearish_prob": 18.4, "sideways_prob": 50},
        "dte": 1, "is_expiry_day": False,
        "trade": {"side": "PE", "strike": 72600, "prem": 261.15, "entry_lo": 253.3, "entry_hi": 269.0,
                  "sl": 195.9, "t1": 352.6, "t2": 430.9, "lot": 20, "rr": 1.4}}
LOGGED = SimpleNamespace(side="PE", strike=72600, entry_lo=253.3, entry_hi=269.0,
                         stop_loss=195.9, target1=352.6, date=datetime.date(2026, 10, 7),
                         confidence=75)


def _now(h, m, d=7):
    return IST.localize(datetime.datetime(2026, 10, d, h, m))


@pytest.mark.parametrize("hm,code", [((15, 10), "ENTRY"), ((21, 0), "HOLD"), ((9, 30), "EXIT"),
                                     ((11, 0), "PLAN"), ((6, 0), "HOLD")])
def test_phase(hm, code):
    with patch("marketdata.holidays.closed_day_reason", lambda d=None: ""):
        assert ui.phase_for(_now(*hm))[0] == code


def test_hero_prefers_logged_position_while_holding():
    h = ui.build_hero(PLAN, "SENSEX", "HOLD", LOGGED)
    assert h["source"] == "logged" and h["strike"] == 72600 and h["t2"] == 430.9
    assert h["risk_lot"] == abs(round((195.9 - 253.3) * 20)) and "drift" not in h


def test_hero_flags_drift_when_live_plan_changed():
    plan = dict(PLAN, trade=dict(PLAN["trade"], side="CE", strike=72700))
    h = ui.build_hero(plan, "SENSEX", "HOLD", LOGGED)
    assert h["side"] == "PE" and h["t2"] is None and "CE 72700" in h["drift"]


def test_hero_uses_live_plan_before_close_and_none_on_wait():
    assert ui.build_hero(PLAN, "SENSEX", "ENTRY", LOGGED)["source"] == "live"
    assert ui.build_hero(dict(PLAN, trade_permission="WAIT"), "SENSEX", "PLAN", None) is None


def test_evidence_and_mixed_scenario():
    ev = {e["label"]: e["state"] for e in ui.evidence_for(PLAN, "PE")}
    assert ev["Last hour"] == "for" and ev["Structure"] == "na" and ev["Day trend"] == "for"
    assert ui.scenario_for(PLAN, "PE")["mixed"] is True
    assert ui.scenario_for(PLAN, "CE")["mixed"] is False


def test_logged_hero_shows_logged_confidence_not_recomputed():
    plan = dict(PLAN, confidence=50, confidence_label="LOW",
                trade=dict(PLAN["trade"], side="CE", strike=72700))
    h = ui.build_hero(plan, "SENSEX", "HOLD", LOGGED)
    assert h["confidence"] == 75 and h["confidence_label"] is None
    live = ui.build_hero(dict(PLAN, confidence=50, confidence_label="LOW"), "SENSEX", "ENTRY", LOGGED)
    assert live["confidence"] == 50 and live["confidence_label"] == "LOW"


def test_spot_sits_in_price_order_among_levels():
    plan = {"spot": 22520, "key_levels": {"resistance_strong": 22756, "resistance": 22494,
                                          "pivot": 22337, "support": 22075}}
    assert [l["label"] for l in ui.key_levels(plan)] == [
        "Resistance 2", "Spot at plan", "Resistance 1", "Pivot", "Support 1"]
    assert ui.key_levels({"spot": 22520}) == []


def test_odds_use_scenario_not_engine_score():
    from marketdata.swing_brief_ui import odds_for, scenario_for

    sc = scenario_for({"scenario": {"bullish_prob": 34, "bearish_prob": 19, "sideways_prob": 47}}, "CE")
    assert odds_for(sc, "CE") == {"win": 34, "flat": 47, "against": 19, "move": "up", "other": "down"}
    assert odds_for(sc, "PE")["win"] == 19
    assert odds_for(None, "CE") is None
    assert odds_for(sc, None) is None


def test_evidence_pcr_vix_and_close_rule():
    plan = {"direction_bias": "MILD_BULLISH", "pcr": 1.27, "vix": 14.4,
            "wait_reason": "Close-dir rule: +1.30% (close 22520 > prev 22232) — CE overnight",
            "eod": {"smart_money_direction": "BULLISH"}}
    ev = {e["label"]: e["state"] for e in ui.evidence_for(plan, "CE")}
    # PCR 1.27 = put writing = bullish (same as the War Room), VIX not directional,
    # day trend set by the deciding rule is not counted twice
    assert ev["PCR"] == "for" and ev["VIX"] == "na" and ev["Day trend"] == "na"
    assert {e["label"]: e["state"] for e in ui.evidence_for(plan, "PE")}["PCR"] == "against"
    assert {e["label"]: e["state"] for e in ui.evidence_for(dict(plan, pcr=0.9), "CE")}["PCR"] == "na"
