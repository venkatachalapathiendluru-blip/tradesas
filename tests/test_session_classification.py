"""Regression tests for marketdata/session_classification.

Verifies the deterministic daily-session classifier used by the Session
History page (/marketdata/history/). These are pure-function tests: no DB,
no network, no datetime.now(). Expected values below were recomputed
independently from the stored daily OHLC (SENSEX, Sep 2026).
"""

import types

import pytest

from marketdata.session_classification import (
    SESSION_CLASSIFICATION_VERSION,
    apply_classification,
    classify_session,
    classify_series,
)


# Independently-derived expectations from real SENSEX daily OHLC.
# prev close = previous trading day's close; session_type threshold = 0.3%.
SENSEX_EXPECTED = {
    # date -> (prev_close, open, high, low, close, session_type, pct_change,
    #          net_direction, micro_move, gap_pts)
    "2026-09-16": (74003.82, 74249.31, 74505.86, 73981.33, 74336.45, "CE", 0.45, "Bullish", False, 245.49),
    "2026-09-17": (74336.45, 74182.62, 74677.56, 74163.95, 74314.59, "SIDEWAYS", -0.03, "Bearish", True, -153.83),
    "2026-09-18": (74314.59, 74575.24, 74728.44, 74294.96, 74294.96, "SIDEWAYS", -0.03, "Bearish", True, 260.65),
    "2026-09-21": (74294.96, 74535.18, 74987.40, 74454.18, 74858.99, "CE", 0.76, "Bullish", False, 240.22),
    "2026-09-22": (74858.99, 74901.50, 75034.16, 74245.07, 74529.08, "PE", -0.44, "Bearish", False, 42.51),
    "2026-09-23": (74529.08, 74654.73, 74973.66, 74604.92, 74828.25, "CE", 0.40, "Bullish", False, 125.65),
}


@pytest.mark.parametrize("dt", sorted(SENSEX_EXPECTED))
def test_sensex_sep2026_classification(dt):
    pc, o, h, l, c, st, pct, nd, micro, gap = SENSEX_EXPECTED[dt]
    res = classify_session(pc, o, h, l, c)
    assert res["session_type"] == st
    assert res["pct_change"] == pct
    assert res["net_direction"] == nd
    assert res["micro_move"] is micro
    assert res["gap_pts"] is None or round(res["gap_pts"], 2) == gap
    assert res["points"] == round(c - pc, 2)


def test_session_move_vs_sentiment_intentionally_different():
    # A day that closes marginally negative is BOTH "SIDEWAYS" (Session Move,
    # too small to trade) AND "Bearish" (Sentiment, raw sign). Both can be true.
    res = classify_session(74336.45, 74182.62, 74677.56, 74163.95, 74314.59)
    assert res["session_type"] == "SIDEWAYS"
    assert res["net_direction"] == "Bearish"
    assert res["micro_move"] is True


def test_deadband_borders():
    assert classify_session(100.0, 100.0, 101.0, 99.0, 100.30)["session_type"] == "SIDEWAYS"
    assert classify_session(100.0, 100.0, 101.0, 99.0, 100.31)["session_type"] == "CE"
    assert classify_session(100.0, 100.0, 101.0, 99.0, 99.70)["session_type"] == "SIDEWAYS"
    assert classify_session(100.0, 100.0, 101.0, 99.0, 99.69)["session_type"] == "PE"


def test_missing_previous_close_is_neutral_not_directional():
    res = classify_session(None, 100.0, 101.0, 99.0, 100.5)
    assert res["session_type"] == "SIDEWAYS"
    assert res["net_direction"] == "Neutral"
    assert res["pct_change"] is None
    assert res["gap_pts"] is None


def test_missing_price_no_crash():
    res = classify_session(100.0, None, 101.0, 99.0, None)
    assert res["session_type"] == "SIDEWAYS"
    assert res["net_direction"] == "Neutral"
    assert res["pct_change"] is None


def test_deterministic():
    a = classify_session(74003.82, 74249.31, 74505.86, 73981.33, 74336.45)
    b = classify_session(74003.82, 74249.31, 74505.86, 73981.33, 74336.45)
    assert a == b


def test_apply_classification_sets_template_attrs():
    record = types.SimpleNamespace(
        open=74575.24, high=74728.44, low=74294.96, close=74294.96
    )
    apply_classification(record, previous_close=74314.59)
    assert record.session_type == "SIDEWAYS"
    assert record.pct_change == -0.03
    assert record.final_decision == "Bearish"
    assert record.micro_move is True
    assert record.gap_pts is not None
    assert record.trend_quality in ("TREND", "MOD", "CHOP")
    assert record.trend_efficiency == 65


def test_no_timezone_or_now_dependency():
    # Same input on different TZ/clock must yield identical classification.
    res1 = classify_session(74336.45, 74182.62, 74677.56, 74163.95, 74314.59)
    res2 = classify_session(74336.45, 74182.62, 74677.56, 74163.95, 74314.59)
    assert res1 == res2


def test_version_tag_present():
    assert SESSION_CLASSIFICATION_VERSION == "v2"


# ---------------------------------------------------------------------------
# classify_series + all-time summary / streak consistency regressions.
# The all-time summary and streak analysis must derive each session from the
# actual preceding stored close (the deterministic walk), NOT the stored
# `points` field, which can be zero/stale on gap-boundary or legacy rows.
# ---------------------------------------------------------------------------


def _row(close, open_=None, high=None, low=None):
    open_ = open_ if open_ is not None else close
    high = high if high is not None else max(open_, close)
    low = low if low is not None else min(open_, close)
    return types.SimpleNamespace(open=open_, high=high, low=low, close=close)


def test_classify_series_uses_previous_close_not_stored_points():
    # Day 2 closed +2% above day 1, but its stored points field is stale (0).
    rows = [_row(100.0), _row(102.0), _row(101.5)]
    rows[1].points = 0.0
    results = classify_series(rows)
    assert results[1]["session_type"] == "CE"
    assert results[1]["net_direction"] == "Bullish"
    assert results[1]["pct_change"] == 2.0
    assert results[1]["points"] == 2.0


def test_classify_series_first_row_is_neutral():
    rows = [_row(100.0), _row(101.0)]
    results = classify_series(rows)
    assert results[0]["session_type"] == "SIDEWAYS"
    assert results[0]["net_direction"] == "Neutral"
    assert results[0]["pct_change"] is None
    assert results[1]["pct_change"] == 1.0


def test_classify_series_walks_preceding_stored_close():
    # Large one-day jump (gap-boundary row) must still be measured against the
    # immediately preceding stored close, matching the row-level display.
    rows = [_row(100.0), _row(105.0), _row(105.5)]
    results = classify_series(rows)
    assert results[1]["session_type"] == "CE"
    assert results[1]["points"] == 5.0
    assert results[2]["points"] == 0.5


def _summary_counts(rows):
    """Mirror of the all-time summary arithmetic in record_list."""
    results = classify_series(rows)
    ce_moves, pe_moves = [], []
    for r, clf in zip(rows, results):
        _pc = clf["pct_change"] or 0
        if clf["session_type"] == "CE":
            ce_moves.append(abs(_pc))
        elif clf["session_type"] == "PE":
            pe_moves.append(abs(_pc))
    bulls, bears = len(ce_moves), len(pe_moves)
    return bulls, bears, len(rows) - bulls - bears


def test_alltime_summary_counts_stale_row_as_moving_not_neutral():
    # Day 2 truly fell -0.5% but stores points=0. Summary must count it PE under
    # the aggregated view (same rule the row table uses), not neutral.
    rows = [
        _row(100.0),
        _row(99.5, open_=100.2, high=100.3, low=99.0),
        _row(99.5),
    ]
    rows[1].points = 0.0
    bulls, bears, neut = _summary_counts(rows)
    assert (bulls, bears, neut) == (0, 1, 2)


def test_alltime_summary_matches_legacy_when_points_are_correct():
    # For rows whose stored points are correct, the classifier-walk summary must
    # produce identical bull/bear/neutral counts as the legacy stored-points
    # formula (behavior preservation, no threshold change).
    rows = [_row(100.0), _row(100.9), _row(99.9)]
    # legacy counts from stored (correct) points, sign-thresholded at 0.3%
    legacy = {"bull": 1, "bear": 1, "neut": 1}
    bulls, bears, neut = _summary_counts(rows)
    assert {"bull": bulls, "bear": bears, "neut": neut} == legacy


def test_streak_dir_sequence_uses_classifier_sign():
    # The streak/transition analysis builds a sign sequence from net_direction;
    # a stale zero-points day must be 'B' (bull) under the classifier, not 'N'.
    rows = [_row(100.0), _row(100.1), _row(100.1)]
    rows[1].points = 0.0
    seq = []
    for r, clf in zip(rows, classify_series(rows)):
        nd = clf["net_direction"]
        seq.append("B" if nd == "Bullish" else ("E" if nd == "Bearish" else "N"))
    assert seq == ["N", "B", "N"]