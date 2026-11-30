"""2026-09-30: every daily audit failed with NameError 'end_min' as soon as a
qualifying intraday swing was recorded (SENSEX 73,062 -> 72,395)."""

from cai.audit_engine import _zigzag_windows


def _bar(t, c, h=None, l=None):
    return {"t": t, "c": c, "h": h if h is not None else c + 5, "l": l if l is not None else c - 5}


def test_down_swing_is_recorded_with_end_time():
    closes = [73000, 73040, 73050, 72990, 72900, 72800, 72700, 72600, 72500, 72400, 72420]
    bars = [_bar(f"{12 + (45 + 5 * i) // 60:02d}:{(45 + 5 * i) % 60:02d}", c) for i, c in enumerate(closes)]
    swings = _zigzag_windows(bars, min_move_pct=0.5)
    downs = [s for s in swings if s["direction"] == "down"]
    assert downs, swings
    assert downs[0]["end_time"] and downs[0]["end_min"] >= downs[0]["peak_min"]
