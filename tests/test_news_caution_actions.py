"""Option-buyer rules shown with the news-against-call caution (display only, 2026-10-11)."""
from marketdata.news_caution import intraday_actions, overnight_actions

PIVOT = {"TC": 22493, "BC": 22438, "S1": 22350, "R1": 22636}
PLAN = {"entry_max": 142.53, "target_1": 153.5}
LEVELS = [{"value": 22756, "kind": "r"}, {"value": 22520, "kind": "spot"}, {"value": 22494, "kind": "r"},
          {"value": 22337, "kind": "p"}, {"value": 22075, "kind": "s"}, {"value": 21500, "kind": "s"}]


def test_ce_intraday_rules_use_cpr_top_s1_entry_cap_and_lot_risk():
    text = " ".join(intraday_actions("CE", PIVOT, PLAN, 1069))
    assert "above 22,493 (CPR top) after 9:30" in text
    assert "below 22,350 (S1)" in text
    assert "each lot risks ₹1,069" in text and "no entry above ₹142.5" in text
    assert "T1 ₹153.5" in text and "10:30" in text


def test_pe_intraday_rules_mirror_the_levels():
    text = " ".join(intraday_actions("PE", PIVOT, PLAN, None))
    assert "below 22,438 (CPR bottom)" in text and "above 22,636 (R1)" in text
    assert "half your usual lots on a news-risk day" in text


def test_overnight_exit_line_is_half_percent_gap_or_nearer_level():
    hold = overnight_actions("CE", "HOLD", {"sl": 81.1, "t1": 146.0}, LEVELS)
    assert "opens below 22,407" in hold[0]                       # 22520 − 0.5%, S1 22075 is too far
    assert "T1 ₹146.0" in hold[1] and "₹81.1 stop" in hold[2]
    nearer = overnight_actions("CE", "HOLD", {}, LEVELS + [{"value": 22450, "kind": "s"}])
    assert "opens below 22,450" in nearer[0]
    assert "opens above 22,633" in overnight_actions("PE", "ENTRY", {}, LEVELS)[-1]


def test_before_the_hold_it_advises_half_size_or_skip():
    pre = overnight_actions("CE", "ENTRY", {"sl": 81.1}, LEVELS)
    assert "half size or skip" in pre[0] and "₹81.1" in pre[1]


def test_no_side_no_rules():
    assert intraday_actions("WAIT", PIVOT, PLAN, 1069) == [] and overnight_actions("", "HOLD") == []
