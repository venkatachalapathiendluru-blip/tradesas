"""Honest closed-market wording for the expected open (marketdata/open_call_label.py)."""
from marketdata.open_call_label import apply

P = {"ok": True, "horizon": "NEXT OPEN", "direction": "GAP_UP", "direction_label": "GAP-UP EXPECTED"}


def test_borderline_up_with_bearish_news_is_mild_and_flagged():
    out = apply({**P, "predicted_move": 0.25}, "BEARISH")
    assert out["display_label"] == "MILD GAP-UP" and out["display_conflict"]
    assert "news is not in this number" in out["display_note"] and "disagree" in out["display_note"]
    assert out["direction"] == "GAP_UP"                       # engine output untouched


def test_flat_and_big_moves():
    assert apply({**P, "predicted_move": 0.1}, "BEARISH")["display_label"] == "FLAT OPEN"
    big = apply({**P, "predicted_move": -0.6, "direction": "GAP_DOWN"}, "BEARISH")
    assert big["display_label"] == "GAP-DOWN EXPECTED" and not big.get("display_conflict")


def test_live_session_untouched():
    live = {**P, "horizon": "INTRADAY", "predicted_move": 0.3}
    assert "display_label" not in apply(live, "BEARISH")
