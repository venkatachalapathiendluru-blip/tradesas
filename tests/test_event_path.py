"""
P4 event/path detection tests.

Covers:
  * event-ordering invariants (chronological events & paths, fields present)
  * canonical trap-path recognition (BEAR_TRAP_PATH / BULL_TRAP_PATH)
  * episode segmentation (new initiator -> new path)
  * supplemental event detection on crafted bars (UP_MOVE/DOWN_MOVE,
    MOMENTUM_FAILURE, NO_FOLLOW_THROUGH, REVERSAL, TREND_CONTINUATION)
  * FALSE_BREAKOUT / FALSE_BREAKDOWN from P3 BREAKOUT/BREAKDOWN anchors
  * BREAKOUT_FAILURE / BREAKDOWN_FAILURE tape gating
  * determinism + JSON serializability of the pure P4 assembler
"""
import json
from datetime import date, datetime, timedelta, timezone

import pytest

from mbie.p4_event_path import (
    P4_EVENT_TYPES,
    build_paths,
    detect_supplemental_events,
    reconstruct_day_p4_from_data,
    gex_flip_from_oi,
)
from mbie.reconstruction import reconstruct_day_from_data

DAY = date(2026, 7, 10)

REFS = {
    "prev_close": 99.0,
    "prev_high": 103.0,
    "prev_low": 97.0,
    "prev_change_pct": 0.5,
    "prev_volume": 1.0,
    "week_high": 103.0,
    "week_low": 97.0,
}


def _hours(n):
    out = []
    for k in range(n):
        total = 9 * 60 + 15 + k * 5
        h, m = divmod(total, 60)
        out.append(f"{h:02d}:{m:02d}:00")
    return out


def _bars_from(seq, start=100.0):
    """Encode (open, close, high, low) tuples into bar dicts."""
    out = []
    for k, (o, c, h, l) in enumerate(seq):
        out.append(
            {
                "date": "2026-07-10",
                "hour": _hours(len(seq))[k],
                "open": float(o),
                "high": float(h),
                "low": float(l),
                "close": float(c),
                "volume": 0.0,
            }
        )
    return out


def _ev(type_, ts, phase="STRUCTURE"):
    return {"timestamp": ts, "type": type_, "phase": phase}


from mbie.reconstruction import ist_datetime


def _ist_iso(hhmm):
    h, m = int(hhmm[:2]), int(hhmm[3:5])
    t = datetime(2026, 7, 10, h, m, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    return t.isoformat()


# ── Crafted bar series ───────────────────────────────────────────────────────


def _flat_head(n=9, p=100.0):
    return [(p, p, p + 0.5, p - 0.5) for _ in range(n)]


def _bull_displacement_series():
    """Flat head then a big bullish body bar (displacement) then retrace."""
    seq = _flat_head()
    seq.append((99.7, 120.0, 121.0, 99.0))  # body 20.3, range 22 -> ratio ~0.92
    # next bars: retrace >= 50% of body (>= ~10.15), but NOT a displacement itself
    seq.append((119.0, 109.0, 119.5, 108.0))  # close 109 -> high_water 121 retrace 12
    seq.append((109.0, 90.0, 110.0, 88.0))    # close 90 < anchor low 99 -> no-follow
    seq += _flat_head(6, p=95.0)
    return _bars_from(seq)


def _up_down_series():
    seq = _flat_head()
    seq.append((99.7, 120.0, 121.0, 99.0))
    seq.append((118.0, 116.0, 119.0, 115.0))
    seq += _flat_head(6, p=116.0)
    seq.append((115.8, 92.0, 116.5, 91.5))  # bear displacement
    seq += _flat_head(6, p=92.0)
    return _bars_from(seq)


def _reversal_series():
    seq = []
    p = 100.0
    seq += _flat_head(9)
    for od, gap in ((1.0, 0.2), (1.1, 0.3), (1.2, 0.4), (1.4, 0.5), (1.6, 0.6)):
        o = p + od
        cl = max(o + gap, p + 0.4)
        seq.append((o, cl, max(o, cl) + 0.3, min(o, cl) - 0.3))
        p = cl
    seq.append((p - 0.3, p + 2.2, p + 2.5, p - 0.5))
    p = p + 2.2
    for _ in range(3):
        o = p + 0.5
        cl = p + 0.1
        seq.append((o, cl, max(o, cl) + 0.2, min(o, cl) - 0.4))
        p = cl
    for _ in range(3):
        o = p - 0.2
        cl = p - 0.5
        seq.append((o, cl, max(o, cl) + 0.1, min(o, cl) - 0.4))
        p = cl
    return _bars_from(seq)


def _break_series(level=105.0):
    """Bars hovering near a level then dipping back below after a 'break'."""
    seq = [(100.0, 100.5, 101.0, 99.5)] * 6
    seq.append((104.5, 106.0, 106.5, 104.0))  # bar idx 6 breaks above 105
    seq.append((105.5, 99.0, 105.8, 98.5))    # bar idx 7 closes back below 105
    seq.append((99.0, 98.0, 100.0, 97.5))
    seq += _flat_head(4, p=98.5)
    return _bars_from(seq)


def _downbreak_series(level=100.0):
    """Bars hovering near a level then recovering back above after a 'break'."""
    seq = [(101.0, 100.5, 101.5, 100.0)] * 6
    seq.append((100.5, 98.0, 100.8, 97.5))    # bar idx 6 breaks below 100
    seq.append((98.5, 103.0, 103.5, 98.0))    # bar idx 7 closes back above 100
    seq.append((103.0, 103.5, 104.0, 102.5))
    seq += _flat_head(4, p=103.0)
    return _bars_from(seq)


def _tape_full(bars):
    """Full-day tape with rising level *before* index 6 and falling after."""
    tape = {}
    for k, b in enumerate(bars):
        utc = ist_datetime(b["date"], b["hour"]).astimezone(timezone.utc).replace(
            second=0, microsecond=0
        )
        delta = 100 if k <= 6 else -100
        tape[utc.isoformat()] = delta
    return tape


# ── Path building ────────────────────────────────────────────────────────────


class TestBuildPaths:
    def test_canonical_bear_trap_path(self):
        events = [
            _ev("UP_MOVE", "2026-07-10T09:45:00+05:30"),
            _ev("NO_FOLLOW_THROUGH", "2026-07-10T09:50:00+05:30"),
            _ev("REJECTION", "2026-07-10T09:55:00+05:30"),
            _ev("REVERSAL", "2026-07-10T10:00:00+05:30"),
        ]
        paths = build_paths(events)
        assert len(paths) == 1
        assert paths[0]["label"] == "BEAR_TRAP_PATH"
        assert paths[0]["sequence"] == [
            "UP_MOVE", "NO_FOLLOW_THROUGH", "REJECTION", "REVERSAL",
        ]

    def test_canonical_bull_trap_path(self):
        events = [
            _ev("DOWN_MOVE", "2026-07-10T09:45:00+05:30"),
            _ev("NO_FOLLOW_THROUGH", "2026-07-10T09:50:00+05:30"),
            _ev("RECLAIM", "2026-07-10T09:55:00+05:30"),
            _ev("REVERSAL", "2026-07-10T10:00:00+05:30"),
        ]
        paths = build_paths(events)
        assert len(paths) == 1
        assert paths[0]["label"] == "BULL_TRAP_PATH"

    def test_new_initiator_splits_into_episodes(self):
        events = [
            _ev("UP_MOVE", "2026-07-10T09:45:00+05:30"),
            _ev("REJECTION", "2026-07-10T09:50:00+05:30"),
            _ev("DOWN_MOVE", "2026-07-10T10:05:00+05:30"),
            _ev("RECLAIM", "2026-07-10T10:15:00+05:30"),
            _ev("REVERSAL", "2026-07-10T10:20:00+05:30"),
        ]
        paths = build_paths(events)
        assert len(paths) == 2
        assert paths[0]["sequence"] == ["UP_MOVE", "REJECTION"]
        assert paths[1]["sequence"] == ["DOWN_MOVE", "RECLAIM", "REVERSAL"]
        assert paths[0]["started_at"] < paths[1]["started_at"]

    def test_reversal_resets_and_orphan_ignored(self):
        events = [
            _ev("UP_MOVE", "2026-07-10T09:45:00+05:30"),
            _ev("NO_FOLLOW_THROUGH", "2026-07-10T09:50:00+05:30"),
            _ev("REVERSAL", "2026-07-10T09:55:00+05:30"),  # ends episode
            _ev("TREND_CONTINUATION", "2026-07-10T10:00:00+05:30"),  # no initiator -> dropped
            _ev("GAP_DOWN", "2026-07-10T10:10:00+05:30"),
            _ev("RECLAIM", "2026-07-10T10:20:00+05:30"),
        ]
        paths = build_paths(events)
        assert len(paths) == 2
        assert paths[0]["sequence"][-1] == "REVERSAL"
        assert paths[1]["sequence"] == ["GAP_DOWN", "RECLAIM"]

    def test_single_initiator_produces_no_path(self):
        events = [_ev("UP_MOVE", "2026-07-10T09:45:00+05:30")]
        assert build_paths(events) == []

    def test_path_events_chronological_with_required_fields(self):
        events = [
            _ev("GAP_UP", "2026-07-10T09:15:00+05:30"),
            _ev("REJECTION", "2026-07-10T09:30:00+05:30"),
            _ev("REVERSAL", "2026-07-10T09:35:00+05:30"),
            _ev("DOWN_MOVE", "2026-07-10T09:40:00+05:30"),
            _ev("RECLAIM", "2026-07-10T09:50:00+05:30"),
        ]
        for p in build_paths(events):
            stamps = [e["timestamp"] for e in p["events"]]
            assert stamps == sorted(stamps)
            for e in p["events"]:
                assert {"type", "timestamp", "phase"} <= set(e)


# ── Supplemental event detection ─────────────────────────────────────────────


class TestSupplementalEvents:
    def test_up_move_on_displacement(self):
        evs = detect_supplemental_events("SENSEX", DAY, _bull_displacement_series(), REFS, [], {})
        ups = [e for e in evs if e["type"] == "UP_MOVE"]
        assert ups, "expected an UP_MOVE on a bullish displacement"
        e = ups[0]
        assert e["phase"] == "INITIAL_MOVE"
        assert e["evidence"]["direction"] == "UP"
        assert e["evidence"]["body"] > 0
        assert "detect_displacement" in e["source_feature"]
        assert e["synthetic"] is False

    def test_down_move_after_bull(self):
        evs = detect_supplemental_events("SENSEX", DAY, _up_down_series(), REFS, [], {})
        types = [e["type"] for e in evs]
        assert "UP_MOVE" in types and "DOWN_MOVE" in types
        stamps = [e["timestamp"] for e in evs]
        up_i = types.index("UP_MOVE")
        down_i = types.index("DOWN_MOVE")
        assert up_i < down_i

    def test_momentum_failure_on_retrace(self):
        evs = detect_supplemental_events("SENSEX", DAY, _bull_displacement_series(), REFS, [], {})
        mf = [e for e in evs if e["type"] == "MOMENTUM_FAILURE"]
        assert mf
        assert mf[0]["evidence"]["retrace_pct"] >= mf[0]["evidence"]["threshold"]

    def test_no_follow_through_when_close_breaks_anchor_low(self):
        evs = detect_supplemental_events("SENSEX", DAY, _bull_displacement_series(), REFS, [], {})
        nft = [e for e in evs if e["type"] == "NO_FOLLOW_THROUGH"]
        assert nft
        assert nft[0]["evidence"]["close"] < nft[0]["evidence"]["anchor_low"]

    def test_reversal_on_choch(self):
        evs = detect_supplemental_events("SENSEX", DAY, _reversal_series(), REFS, [], {})
        rev = [e for e in evs if e["type"] == "REVERSAL"]
        assert rev, "expected a REVERSAL when structure flips / CHOCH fires"
        assert rev[0]["evidence"]["to_structure"] in ("BEARISH", "REVERSAL")
        assert rev[0]["phase"] == "REVERSAL"

    def test_trend_continuation_marked(self):
        evs = detect_supplemental_events("SENSEX", DAY, _reversal_series(), REFS, [], {})
        tc = [e for e in evs if e["type"] == "TREND_CONTINUATION"]
        assert tc
        assert all(e["evidence"].get("trend") in ("BULLISH", "BEARISH") for e in tc)

    def test_false_breakout_after_breakout_event(self):
        bars = _break_series(level=105.0)
        break_ev = {
            "timestamp": _ist_iso(_hours(len(bars))[6][:5]),
            "type": "BREAKOUT",
            "phase": "LEVEL_INTERACTION",
            "evidence": {"level": 105.0, "label": "RESISTANCE"},
        }
        evs = detect_supplemental_events("SENSEX", DAY, bars, REFS, [break_ev], {})
        fb = [e for e in evs if e["type"] == "FALSE_BREAKOUT"]
        assert fb
        assert fb[0]["evidence"]["level"] == 105.0
        assert fb[0]["evidence"]["close_after_break"] < 105.0

    def test_false_breakdown_after_breakdown_event(self):
        bars = _downbreak_series(level=100.0)
        break_ev = {
            "timestamp": _ist_iso(_hours(len(bars))[6][:5]),
            "type": "BREAKDOWN",
            "phase": "LEVEL_INTERACTION",
            "evidence": {"level": 100.0, "label": "SUPPORT"},
        }
        evs = detect_supplemental_events("SENSEX", DAY, bars, REFS, [break_ev], {})
        fb = [e for e in evs if e["type"] == "FALSE_BREAKDOWN"]
        assert fb
        assert fb[0]["evidence"]["level"] == 100.0
        assert fb[0]["evidence"]["close_after_break"] > 100.0

    def test_breakout_failure_requires_tape(self):
        bars = _break_series(level=105.0)
        break_ev = {
            "timestamp": _ist_iso(_hours(len(bars))[6][:5]),
            "type": "BREAKOUT",
            "phase": "LEVEL_INTERACTION",
            "evidence": {"level": 105.0, "label": "RESISTANCE"},
        }
        # with falling tape -> failure
        evs = detect_supplemental_events("SENSEX", DAY, bars, REFS, [break_ev], _tape_full(bars))
        bf = [e for e in evs if e["type"] == "BREAKOUT_FAILURE"]
        assert bf
        assert bf[0]["evidence"]["cvd_rise"] <= 0
        # without tape -> never fabricated
        evs2 = detect_supplemental_events("SENSEX", DAY, bars, REFS, [break_ev], {})
        assert not [e for e in evs2 if e["type"] in ("BREAKOUT_FAILURE", "BREAKDOWN_FAILURE")]

    def test_events_chronological_and_schema(self):
        for bars in (_bull_displacement_series(), _reversal_series(), _break_series()):
            evs = detect_supplemental_events("SENSEX", DAY, bars, REFS, [], {})
            stamps = [e["timestamp"] for e in evs]
            assert stamps == sorted(stamps)
            required = {"timestamp", "type", "phase", "source_feature", "evidence", "synthetic"}
            for e in evs:
                assert required <= set(e)
                assert e["evidence"]
                assert e["type"] in P4_EVENT_TYPES

    def test_deterministic(self):
        a = detect_supplemental_events("SENSEX", DAY, _reversal_series(), REFS, [], {})
        b = detect_supplemental_events("SENSEX", DAY, _reversal_series(), REFS, [], {})
        assert a == b


# ── Pure P4 assembler ────────────────────────────────────────────────────────


class TestP4Assembler:
    def test_json_serializable_and_deterministic(self):
        bars = _reversal_series()
        base = reconstruct_day_from_data("SENSEX", DAY, bars, REFS, {})
        r1 = reconstruct_day_p4_from_data("SENSEX", DAY, bars, REFS, base["events"], {}, interval="5m")
        r2 = reconstruct_day_p4_from_data("SENSEX", DAY, bars, REFS, base["events"], {}, interval="5m")
        assert r1 == r2
        assert json.loads(json.dumps(r1)) == r1

    def test_merged_events_chronological_and_paths_ordered(self):
        bars = _reversal_series()
        base = reconstruct_day_from_data("SENSEX", DAY, bars, REFS, {})
        r = reconstruct_day_p4_from_data("SENSEX", DAY, bars, REFS, base["events"], {}, interval="5m")
        stamps = [e["timestamp"] for e in r["events"]]
        assert stamps == sorted(stamps)
        for p in r["paths"]:
            ps = [e["timestamp"] for e in p["events"]]
            assert ps == sorted(ps)
        assert r["summary"]["event_count"] == len(r["events"])
        assert r["summary"]["p4_event_count"] == len(r["p4_events"])
        assert r["summary"]["path_count"] == len(r["paths"])

    def test_gap_notes_when_smart_levels_and_oi_absent(self):
        bars = _reversal_series()
        base = reconstruct_day_from_data("SENSEX", DAY, bars, REFS, {})
        r = reconstruct_day_p4_from_data("SENSEX", DAY, bars, REFS, base["events"], {},
                                         smart_levels=[], oi_rows=[], interval="5m")
        codes = {g["code"] for g in r["data_gaps"]}
        assert "NO_SMART_LEVELS" in codes
        assert "NO_HISTORICAL_GEX" in codes
        assert r["gex_reference"] is None

    def test_gex_reference_on_oi_rows(self):
        bars = _reversal_series()
        base = reconstruct_day_from_data("SENSEX", DAY, bars, REFS, {})
        oi = [{
            "timestamp": ist_datetime("2026-07-10", "09:15:00").astimezone(timezone.utc),
            "strike": 100, "spot": 100.0, "call_oi": 1000, "put_oi": 500,
            "call_iv": 15.0, "put_iv": 15.0, "pcr_overall": 1.0, "max_pain": 100,
        }]
        r = reconstruct_day_p4_from_data("SENSEX", DAY, bars, REFS, base["events"], {},
                                         smart_levels=[], oi_rows=oi, interval="5m")
        assert r["gex_reference"] is not None
        assert "flip_level" in r["gex_reference"]
        assert r["regime_reference"] is not None
        assert r["regime_reference"]["regime"]