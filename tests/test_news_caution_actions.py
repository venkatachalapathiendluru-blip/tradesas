"""Option-buyer rules shown with the news-against-call caution (display only, 2026-10-11)."""
from marketdata.news_caution import intraday_actions, intraday_headline, overnight_actions

PIVOT = {"TC": 22493, "BC": 22438, "S1": 22350, "R1": 22636}
PLAN = {"entry_max": 142.53, "target_1": 153.5}
LEVELS = [{"value": 22756, "kind": "r"}, {"value": 22520, "kind": "spot"}, {"value": 22494, "kind": "r"},
          {"value": 22337, "kind": "p"}, {"value": 22075, "kind": "s"}, {"value": 21500, "kind": "s"}]


def test_ce_intraday_rules_in_plain_english():
    text = " ".join(intraday_actions("CE", PIVOT, PLAN, 1069, "NIFTY"))
    assert "Wait till 9:30 and buy only if NIFTY stays above 22,493" in text
    assert "If NIFTY falls below 22,350, skip this trade" in text
    assert "one lot can lose ₹1,069" in text and "Don't pay more than ₹142.5" in text
    assert "At ₹153.5, sell half" in text and "10:30" in text
    for jargon in ("CPR", "S1", "theta", "IV crush", "T1"):
        assert jargon not in text


def test_pe_intraday_rules_mirror_the_levels():
    text = " ".join(intraday_actions("PE", PIVOT, PLAN, None))
    assert "stays below 22,438" in text and "rises above 22,636" in text
    assert "Buy half your normal quantity." in text


def test_headline_says_what_the_warning_means():
    assert intraday_headline("CE", 6, "NIFTY").startswith(
        "The news right now is bad for NIFTY (6 big headlines), but this signal says buy a CALL.")
    assert "good for SENSEX" in intraday_headline("PE", 1, "SENSEX") and intraday_headline("", 2) == ""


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
