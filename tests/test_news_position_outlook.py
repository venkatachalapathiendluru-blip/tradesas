"""News page · My position until the open (marketdata/position_outlook.py) and
the weekend-wide news window (news_engine.fetch_articles)."""
import datetime as dt

import pytest
import pytz

IST = pytz.timezone("Asia/Kolkata")
pytestmark = pytest.mark.real_calendar


def _t(d, h, m=0):
    return IST.localize(dt.datetime(2026, 10, d, h, m))


def test_session_time_counts_trading_hours_not_the_weekend():
    from marketdata.position_outlook import OFF_HOURS_WEIGHT, _session_days

    # Fri 15:30 → Tue 15:30 (13 Oct expiry): Mon + Tue sessions, the rest off-hours
    fri_to_tue = _session_days(_t(9, 15, 30), _t(13, 15, 30))
    mon_open_to_tue = _session_days(_t(12, 9, 15), _t(13, 15, 30))
    assert 2.0 < fri_to_tue < 2.0 + 4 * OFF_HOURS_WEIGHT
    assert 2.0 < mon_open_to_tue < fri_to_tue
    # a full weekend is worth well under one session
    assert fri_to_tue - mon_open_to_tue < 0.6


def test_implied_vol_reproduces_the_close():
    from marketdata.position_outlook import _implied_vol, _price

    t = 2.3 / 252
    sig = _implied_vol("PE", 58.85, 22520.45, 22450, t)
    assert sig and abs(_price("PE", 22520.45, 22450, t, sig) - 58.85) < 0.05


def _fake_quote(*a, **k):
    return {"expiry": dt.date(2026, 10, 13), "premium": 58.85, "spot": 22520.45, "iv": 10.6, "at": _t(9, 15, 55)}


def test_build_put_scenarios_breakeven_and_plan(monkeypatch):
    from marketdata import position_outlook as po

    monkeypatch.setattr(po, "last_close_quote", _fake_quote)
    monkeypatch.setattr(po, "_cues", lambda ix: (0.09, [{"name": "Dow fut", "pct": 0.7, "favours": "CE"},
                                                        {"name": "Brent crude", "pct": 1.75, "favours": "PE"}],
                                                 "09 Oct 15:30 IST"))
    monkeypatch.setattr(po, "pivots", lambda ix: {"PP": 22465, "R1": 22636, "S1": 22350, "R2": 22751, "S2": 22179})
    monkeypatch.setattr(po, "_lot_size", lambda ix: 65)
    r = po.build("NIFTY", "PE", 22450, lots=2, now=_t(11, 17))
    assert r["ok"] and r["expiry"] == "13 Oct" and r["moneyness"] == "OTM"
    prem = {s["gap"]: s["premium"] for s in r["scenarios"]}
    # a put gains on a gap down and loses on a gap up; flat open loses only to decay
    assert prem[-1.0] > prem[-0.5] > prem[0.0] > prem[0.5] > prem[1.0]
    assert -30 < r["decay_pct"] < 0
    assert any(s["implied"] for s in r["scenarios"])
    assert r["breakeven_open"] and r["breakeven_open"] < 22520           # PE needs a lower open
    flat = next(s for s in r["scenarios"] if s["flat"])
    assert flat["rupees"] == round((flat["premium"] - 58.85) * 65 * 2)
    assert any("Brent" in h for h in r["helps"]) and any("Dow" in h for h in r["hurts"])
    assert any("22,633" in p for p in r["plan"])                         # +0.5% gap-against exit line
    assert any("S1" in p for p in r["plan"]) and any("R1" in p for p in r["plan"])


def test_build_rejects_bad_input_and_missing_price(monkeypatch):
    from marketdata import position_outlook as po

    assert po.build("NIFTY", "XX", 22450)["ok"] is False
    monkeypatch.setattr(po, "last_close_quote", lambda *a, **k: None)
    r = po.build("NIFTY", "CE", 99999, now=_t(11, 17))
    assert r["ok"] is False and "No recorded" in r["reason"]


@pytest.mark.django_db
def test_position_api_requires_login_and_returns_json(client, django_user_model, monkeypatch):
    from marketdata import position_outlook as po

    assert client.get("/marketdata/news/position/api/?side=PE&strike=22450").status_code in (302, 401, 403)
    user = django_user_model.objects.create_user("np_user", password="x")
    client.force_login(user)
    monkeypatch.setattr(po, "build", lambda **k: {"ok": True, "echo": k})
    r = client.get("/marketdata/news/position/api/?side=PE&strike=22450&entry=60&lots=2&index=bad")
    assert r.status_code == 200
    echo = r.json()["echo"]
    assert echo == {"index": "NIFTY", "side": "PE", "strike": 22450, "entry": 60.0, "lots": 2}


def test_casualty_headlines_are_war_escalation():
    from marketdata.news_engine import _war_escalation

    assert _war_escalation("US Troop Death Toll In Iran War Climbs To 21 As Pentagon Revises Tally, Over 860 Wounded")
    assert not _war_escalation("Death toll in Kerala floods rises to 40")
    assert not _war_escalation("Iran war ceasefire talks: casualties fall")
