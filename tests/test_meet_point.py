"""CE–PE Meeting Point rules (marketdata/meet_point.py) — synthetic data only."""

import datetime as dt

from marketdata import meet_point as mp
from marketdata.opening_candles import IST, Bar

DAY = dt.date(2026, 10, 19)


def ts(h, m):
    return IST.localize(dt.datetime.combine(DAY, dt.time(h, m)))


def leg(price, overrides=None, until=(15, 20)):
    """Flat 1-minute bars from 09:15; ``overrides`` {(h, m): (o, h, l, c)} and
    from each override on the leg stays at that bar's close."""
    bars, t, p = [], ts(9, 15), price
    ov = overrides or {}
    while t <= ts(*until):
        if (t.hour, t.minute) in ov:
            o, h, l, c = ov[(t.hour, t.minute)]
            bars.append(Bar(t, o, h, l, c))
            p = c
        else:
            bars.append(Bar(t, p, p, p, p))
        t += dt.timedelta(minutes=1)
    return bars


def test_candles_are_clock_aligned_and_skip_forming():
    bars = leg(100, {(9, 16): (100, 104, 99, 103), (9, 18): (103, 103, 101, 102)})
    c3 = mp.candles(bars, now=ts(9, 20))
    assert [c.t for c in c3] == [ts(9, 15)]  # 09:18 bucket still forming at 09:20
    assert (c3[0].o, c3[0].h, c3[0].l, c3[0].c) == (100, 104, 99, 103)


def test_meet_is_first_overlapping_candle():
    ce = leg(120, {(9, 21): (120, 121, 110, 112)})
    pe = leg(100, {(9, 21): (100, 111, 99, 108)})
    meet = mp.find_meet(mp.candles(ce), mp.candles(pe))
    assert meet["t"] == ts(9, 21)
    assert meet["high"] == 121 and meet["low"] == 99


def test_screenshot_nifty_trade_t1_t2_t3():
    # Meet at 09:15: CE 154.15–164.00, PE 155.65–170.25 → buy above 170.25.
    ce = leg(160, {
        (9, 15): (158, 164.0, 154.15, 160),
        (10, 33): (165, 172, 165, 171),
        (14, 18): (190, 199, 190, 198),
        (14, 30): (205, 213, 205, 212),
        (14, 42): (240, 256, 240, 255),
    })
    pe = leg(160, {(9, 15): (160, 170.25, 155.65, 158)})
    res = mp.run("NIFTY", ce, pe)
    t = res["trade"]
    assert res["status"] == "CLOSED"
    assert (t["side"], t["entry"], t["entry_at"]) == ("CE", 170.25, "10:33")
    assert t["sl"] == 154.15
    assert (t["t1"], t["t2"], t["t3"]) == (198.61, 212.81, 255.38)
    assert t["exit"] == 255.38 and t["reason"].startswith("TARGET T3")
    assert [e["kind"] for e in res["events"]] == ["MEET", "ENTRY", "TRAIL", "TRAIL", "EXIT"]


def test_trail_exits_on_three_minute_close_below_lock():
    ce = leg(100, {(9, 15): (100, 102, 98, 100), (10, 0): (102, 104, 102, 104),
                   (10, 10): (110, 118, 110, 117),       # T1 (+12.5% of 103 = 115.9)
                   (10, 20): (110, 110, 107, 107)})      # 3-min close 107 < lock 108.15
    pe = leg(100, {(9, 15): (100, 103, 97, 100)})
    t = mp.run("SENSEX", ce, pe)["trade"]
    assert t["entry"] == 103
    assert t["stage"] == 1 and t["stop"] == 108.15
    assert t["reason"].startswith("TRAIL SL") and t["exit"] == 107
    assert t["exit_at"] == "10:20"  # last minute of the 10:18 candle


def test_wick_below_lock_does_not_exit_trailed_stop():
    ce = leg(100, {(9, 15): (100, 102, 98, 100), (10, 0): (102, 104, 102, 104),
                   (10, 10): (110, 118, 110, 117), (10, 30): (117, 117, 100, 116)})
    pe = leg(100, {(9, 15): (100, 103, 97, 100)})
    t = mp.run("SENSEX", ce, pe)["trade"]
    assert t["reason"].startswith("TIME")


def test_initial_stop_is_capped_and_hard():
    ce = leg(100, {(9, 15): (100, 102, 60, 100), (10, 0): (102, 104, 102, 104),
                   (10, 5): (90, 90, 80, 85)})
    pe = leg(100, {(9, 15): (100, 103, 97, 100)})
    t = mp.run("NIFTY", ce, pe)["trade"]
    assert t["sl"] == round(103 * 0.8, 2)  # leg low 60 is >20 % away → capped
    assert t["reason"] == "SL" and t["exit"] == 82.4


def test_both_legs_breaking_same_minute_is_ambiguous():
    ce = leg(100, {(9, 15): (100, 102, 98, 100), (10, 0): (102, 104, 102, 104)})
    pe = leg(100, {(9, 15): (100, 103, 97, 100), (10, 0): (102, 105, 102, 104)})
    assert mp.run("NIFTY", ce, pe)["status"] == "AMBIGUOUS"


def test_live_states_wait_for_meet_and_break():
    ce = leg(130, until=(9, 40))
    pe = leg(100, until=(9, 40))
    assert mp.run("NIFTY", ce, pe, now=ts(9, 41))["status"] == "WAIT_MEET"
    ce = leg(100, {(9, 15): (100, 102, 98, 100)}, until=(9, 40))
    pe = leg(100, {(9, 15): (100, 103, 97, 100)}, until=(9, 40))
    res = mp.run("NIFTY", ce, pe, now=ts(9, 41))
    assert res["status"] == "WAIT_BREAK" and res["meet"]["high"] == 103


def test_no_trade_after_last_entry():
    ce = leg(100, {(9, 15): (100, 102, 98, 100), (13, 45): (102, 104, 102, 104)})
    pe = leg(100, {(9, 15): (100, 103, 97, 100)})
    assert mp.run("NIFTY", ce, pe)["status"] == "NO_TRADE"


def test_backtest_drops_trades_spanning_a_capture_gap():
    from marketdata import meet_point_backtest as bt

    bars = [b for b in leg(100) if not (ts(9, 54) <= b.t <= ts(12, 21))]
    t = {"entry_at": "09:30", "exit_at": "12:22"}
    assert bt._gap(t, bars, DAY) > bt.MAX_GAP_MIN
    assert bt._gap({"entry_at": "09:30", "exit_at": "09:50"}, bars, DAY) is None


def test_meet_point_api_and_page(client, django_user_model, monkeypatch):
    from marketdata import meet_point_views as v

    monkeypatch.setattr(v, "_cached", lambda i, watch=None: {"index": i, "status": "WAIT_MEET", "live": True, "watch": watch})
    user = django_user_model.objects.create_user("mp_user", password="x")
    client.force_login(user)
    r = client.get("/marketdata/api/meet-point/?index=NIFTY")
    assert r.status_code == 200
    assert [d["index"] for d in r.json()["indices"]] == ["NIFTY"]
    assert client.get("/marketdata/meet-point/").status_code == 200


# ── option-buyer scenarios (page helpers) ───────────────────────────────────

def _ready_legs(until=(15, 20)):
    ce = leg(100, {(9, 15): (100, 102, 98, 100)}, until=until)
    pe = leg(100, {(9, 15): (100, 103, 97, 100)}, until=until)
    return ce, pe


def test_scenario_gap_open_says_skip():
    ce, pe = leg(150), leg(60)  # trending open: legs never overlap
    res = mp.run("NIFTY", ce, pe)
    a = mp.advice("NIFTY", res)
    assert res["status"] == "NO_MEET" and a["tone"] == "skip" and "No setup" in a["title"]
    assert all(s["state"] == "skip" for s in mp.steps(res)[1:])


def test_scenario_ready_gives_both_if_then_plans():
    ce, pe = _ready_legs(until=(9, 40))
    res = mp.run("NIFTY", ce, pe, now=ts(9, 41))
    p = mp.plans("NIFTY", res["meet"])
    assert p["CE"]["entry"] == p["PE"]["entry"] == 103
    assert p["CE"]["sl"] == 98 and p["PE"]["sl"] == 97
    a = mp.advice("NIFTY", res)
    assert a["tone"] == "ready" and "103.00" in a["title"]
    assert [s["state"] for s in mp.steps(res)] == ["done", "active", "todo", "todo", "todo"]


def test_scenario_in_trade_says_hold_with_stop():
    ce, pe = _ready_legs(until=(10, 10))
    ce[45] = Bar(ts(10, 0), 102, 104, 102, 104)
    res = mp.run("NIFTY", ce, pe, now=ts(10, 11))
    a = mp.advice("NIFTY", res, ltp=104)
    assert res["status"] == "OPEN" and a["tone"] == "go"
    assert "Stop 98.00 (hard stop)" in a["detail"] and "Next T1" in a["detail"]


def test_scenario_expiry_day_warns():
    ce, pe = _ready_legs(until=(9, 40))
    res = mp.run("NIFTY", ce, pe, now=ts(9, 41))
    assert "Expiry day" in mp.advice("NIFTY", res, expiry_day=True)["detail"]


def _traded():
    ce, pe = _ready_legs()
    ce[45] = Bar(ts(10, 0), 102, 104, 102, 104)
    return mp.run("NIFTY", ce, pe)


def test_scenario_watch_same_side_maps_levels():
    res = _traded()  # CE bought 103 at 10:00, SL 98 (−4.85 %)
    mine = leg(40, {(10, 0): (40, 41, 40, 41), (10, 30): (41, 47, 41, 47)})
    f = mp.follow("NIFTY", res, "CE", mine, atm=23150, strike=23200)
    t = f["trade"]
    assert f["status"] == "CLOSED" and t["entry"] == 40 and t["entry_at"] == "10:00"
    assert t["sl"] == round(40 * 98 / 103, 2)
    assert t["t1"] == round(40 * 1.1666, 2)
    assert t["reason"].startswith("TIME")  # T1 hit, lock held to 15:15


def test_scenario_watch_wrong_side_warns_and_gives_no_levels():
    f = mp.follow("NIFTY", _traded(), "PE", leg(50), atm=23150, strike=23200)
    assert f["status"] == "AGAINST" and f["trade"] is None
    assert "chose CE" in f["notes"][0]


def test_scenario_watch_far_otm_and_before_trigger():
    ce, pe = _ready_legs(until=(9, 40))
    res = mp.run("NIFTY", ce, pe, now=ts(9, 41))
    f = mp.follow("NIFTY", res, "CE", leg(5, until=(9, 40)), now=ts(9, 41), atm=23150, strike=23500)
    assert f["status"] == "WAIT" and f["ltp"] == 5
    assert any("7 strikes OTM" in n for n in f["notes"])


def test_watch_param_validation(rf):
    from marketdata.meet_point_views import _watch_param

    ok, err = _watch_param(rf.get("/", {"strike": "23200", "side": "ce"}), "NIFTY")
    assert ok == {"strike": 23200, "side": "CE"} and not err
    assert _watch_param(rf.get("/", {"strike": "23225", "side": "CE"}), "NIFTY")[1] == "NIFTY strikes move in steps of 50"
    assert _watch_param(rf.get("/", {"strike": "abc", "side": "CE"}), "NIFTY")[1]
    assert _watch_param(rf.get("/", {"strike": "23200", "side": "XX"}), "NIFTY")[1]
    assert _watch_param(rf.get("/", {}), "NIFTY") == (None, "")


def test_build_live_ready_with_watch(monkeypatch):
    from marketdata import expiry_calendar, meet_point_views as v, opening_candles

    ce, pe = _ready_legs(until=(9, 40))
    idx = [Bar(ts(9, 15), 23160, 23170, 23150, 23165)]
    monkeypatch.setattr(v, "_session_day", lambda now: (DAY, True))
    monkeypatch.setattr(opening_candles, "load_today_bars", lambda i: {"bars": {DAY: idx}, "error": ""})
    monkeypatch.setattr(expiry_calendar, "next_expiry", lambda i, today=None: dt.date(2026, 10, 20))
    legs = {(23150, "CE"): ce, (23150, "PE"): pe, (23300, "PE"): leg(20, until=(9, 40))}
    monkeypatch.setattr(v, "_leg", lambda i, k, s, e, d, live: (legs.get((k, s), []), "test", ""))
    monkeypatch.setattr(v, "_official", lambda i, d, s: {"calls": [], "verdict": "", "error": ""})
    out = v.build("NIFTY", now=ts(9, 41), watch={"strike": 23300, "side": "PE"})
    assert out["strike"] == 23150 and out["status"] == "WAIT_BREAK"
    assert out["advice"]["tone"] == "ready" and out["plans"]["PE"]["sl"] == 97
    assert out["watch"]["status"] == "WAIT" and out["dte"] == 1 and not out["expiry_day"]


def test_api_rejects_bad_strike(client, django_user_model):
    client.force_login(django_user_model.objects.create_user("mp_user2", password="x"))
    r = client.get("/marketdata/api/meet-point/?index=NIFTY&strike=23210&side=CE")
    assert r.status_code == 400 and "steps of 50" in r.json()["error"]


# ── variants decoded from a friend's trade log (20 Oct 2026) ────────────────

def test_trail_hit_moves_stop_to_the_level_just_hit():
    ce = leg(100, {(9, 15): (100, 102, 98, 100), (10, 0): (102, 104, 102, 104),
                   (10, 10): (110, 118, 110, 117)})          # T1 (+12.5 % of 103 = 115.875)
    pe = leg(100, {(9, 15): (100, 103, 97, 100)})
    prev = mp.run("SENSEX", ce, pe)["trade"]
    hit = mp.run("SENSEX", ce, pe, trail="hit")["trade"]
    assert prev["stop"] == 108.15                              # cost + 5 %
    assert hit["stop"] == hit["t1"] == 115.88                  # the level just hit


def test_chain_meet_picks_the_strike_whose_legs_meet_first():
    far = {"CE": leg(150), "PE": leg(60)}                      # never overlap
    near = {"CE": leg(100, {(9, 21): (100, 104, 99, 103)}), "PE": leg(100, {(9, 21): (101, 103, 98, 100)})}
    assert mp.find_meet_chain({23100: far, 23150: near}) == 23150
    res = mp.run_chain("NIFTY", {23100: far, 23150: near})
    assert res["strike"] == 23150 and res["meet"]["t"] == "09:15"
    assert mp.run_chain("NIFTY", {23100: far})["status"] == "NO_MEET"


# ── live rules v2 (20 Oct 2026) ──────────────────────────────────────────────

def test_close_confirm_ignores_a_wick_and_enters_on_the_close():
    ce = leg(100, {(9, 15): (100, 102, 98, 100),
                   (9, 30): (100, 106, 100, 101),            # wick above 103, candle closes 101
                   (9, 45): (103, 104, 103, 104), (9, 46): (104, 105, 104, 105), (9, 47): (105, 105, 104, 104.5)})
    pe = leg(100, {(9, 15): (100, 103, 97, 100)})
    touch = mp.run("NIFTY", ce, pe)["trade"]
    close = mp.run("NIFTY", ce, pe, confirm="close")["trade"]
    assert touch["entry_at"] == "09:30"                        # the wick triggered a touch entry
    assert close["entry_at"] == "09:47" and close["entry"] == 104.5   # the 09:45 candle's close


def test_live_cutoff_10am():
    ce = leg(100, {(9, 15): (100, 102, 98, 100), (10, 30): (102, 104, 102, 104)})
    pe = leg(100, {(9, 15): (100, 103, 97, 100)})
    assert mp.run("NIFTY", ce, pe)["trade"] is not None        # published rules: until 13:30
    assert mp.run("NIFTY", ce, pe, **mp.LIVE_RULES)["status"] == "NO_TRADE"
    a = mp.advice("NIFTY", {"status": "WAIT_BREAK", "meet": {"high": 103, "ce_l": 98, "pe_l": 97}},
                  rules=mp.LIVE_RULES)
    assert "closes a 3-min candle above" in a["title"] and "10:00" in a["detail"]


def test_banknifty_is_research_only(monkeypatch):
    from marketdata import expiry_calendar, meet_point_views as v, opening_candles

    ce, pe = _ready_legs(until=(9, 40))
    monkeypatch.setattr(v, "_session_day", lambda now: (DAY, True))
    monkeypatch.setattr(opening_candles, "load_today_bars",
                        lambda i: {"bars": {DAY: [Bar(ts(9, 15), 55800, 55810, 55790, 55800)]}, "error": ""})
    monkeypatch.setattr(expiry_calendar, "next_expiry", lambda i, today=None: dt.date(2026, 10, 27))
    monkeypatch.setattr(v, "_leg", lambda i, k, s, e, d, live: ({"CE": ce, "PE": pe}[s], "test", ""))
    monkeypatch.setattr(v, "_official", lambda i, d, s: {"calls": [], "verdict": "", "error": ""})
    out = v.build("BANKNIFTY", now=ts(9, 41))
    assert out["research_only"] and out["advice"]["tone"] == "skip" and "research only" in out["advice"]["title"]
    assert not v.build("NIFTY", now=ts(9, 41)).get("research_only")
