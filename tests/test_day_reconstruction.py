"""
P3 Day Reconstruction — mbie.reconstruction tests.

Covers: determinism, JSON serialization, leak-safety invariants, synthetic
VWAP labelling, tape-gated volume events, phase sequence shape, reusable
detector provenance, and the pure helpers. Integration with a real DB is
covered by one DB-path test; the rest exercise the pure assembler directly.
"""
import json
from datetime import date, datetime

import pytest

from mbie.reconstruction import (
    EVENT_TYPES,
    BEHAVIORAL_EVENT_TYPES,
    session_vwap_proxy,
    phase_for_ist,
    assign_phase,
    build_opening_range,
    ist_datetime,
    reconstruct_day_from_data,
)


def _ist(dt_str):
    return ist_datetime(date(2026, 7, 10), dt_str)


def _bars(days_deltas=(0, 0, 0)):
    """Synthetic 5m bar series (IST hours 09:15->15:25, 75 bars).

    Default: a mild trending day built deterministically.
    """
    hours = []
    for m in range(0, 75):
        total_min = 9 * 60 + 15 + m * 5
        h, mm = divmod(total_min, 60)
        hours.append(f"{h:02d}:{mm:02d}:00")
    base = 1000.0
    d1, d2, d3 = days_deltas
    bars = []
    for k, hour in enumerate(hours):
        open_ = base + k * 0 + d1 + k * 2.0 / 75 * d2 + (k // 15) * d3
        close = open_ + (1.0 + (k % 5) * 0.25)
        high = max(open_, close) + 2.0
        low = min(open_, close) - 2.0
        bars.append(
            {
                "date": "2026-07-10",
                "hour": hour,
                "open": round(open_, 2),
                "high": round(high, 2),
                "low": round(low, 2),
                "close": round(close, 2),
                "volume": 0.0,
            }
        )
    return bars


def _refs(prev_close=990.0, prev_high=1005.0, prev_low=980.0, week_high=1010.0, week_low=975.0):
    return {
        "prev_close": prev_close,
        "prev_high": prev_high,
        "prev_low": prev_low,
        "prev_change_pct": 0.5,
        "prev_volume": 28000.0,
        "week_high": week_high,
        "week_low": week_low,
    }


def _tape(n_minutes=20, per_min=1000, spike_at=10, spike_mult=8):
    """Synthetic tape minute deltas keyed by UTC minute (matching bar series).

    Bar k at IST 09:15+k*5 corresponds to UTC 03:45+k*5. Constant baseline
    with one spike (spike_mult x) to exercise VOLUME_EXPANSION.
    """
    tape = {}
    from datetime import timezone as _tz
    for k in range(n_minutes):
        utc_total = 3 * 60 + 45 + k * 5
        xh, xm = divmod(utc_total, 60)
        val = per_min * (spike_mult if k == spike_at else 1)
        tape[datetime(2026, 7, 10, xh, xm, tzinfo=_tz.utc).isoformat()] = val
    return tape


# ── Pure helper tests ───────────────────────────────────────────────────────


class TestVwapProxy:
    def test_equal_weight_typical_price(self):
        bars = [
            {"high": 110, "low": 90, "close": 100},
            {"high": 120, "low": 100, "close": 110},
        ]
        assert session_vwap_proxy(bars) == 105.0

    def test_empty_returns_zero(self):
        assert session_vwap_proxy([]) == 0.0


class TestPhaseHelpers:
    def test_phase_bounds(self):
        assert phase_for_ist(date(2026, 7, 10), "09:20:00") == "OPEN"
        assert phase_for_ist(date(2026, 7, 10), "10:00:00") == "INITIAL_MOVE"
        assert phase_for_ist(date(2026, 7, 10), "11:00:00") == "STRUCTURE"
        assert phase_for_ist(date(2026, 7, 10), "12:00:00") == "LEVEL_INTERACTION"
        assert phase_for_ist(date(2026, 7, 10), "13:30:00") == "CONTINUATION"
        assert phase_for_ist(date(2026, 7, 10), "15:00:00") == "CLOSE"

    def test_assign_phase_type_precedence(self):
        ts = _ist("10:00:00")
        assert assign_phase("SUPPORT_TEST", ts, None) == "LEVEL_INTERACTION"
        assert assign_phase("VWAP_RECLAIM", ts, None) == "VOLUME_VWAP_EVENT"
        assert assign_phase("LIQUIDITY_SWEEP", ts, None) == "LIQUIDITY_EVENT"
        assert assign_phase("POSSIBLE_BEAR_TRAP", ts, None) == "TRAP_FAILURE"

    def test_assign_phase_continuation_and_reversal(self):
        assert assign_phase("HIGHER_HIGH", _ist("13:30:00"), None) == "CONTINUATION"
        rev = _ist("11:00:00")
        assert assign_phase("LOWER_LOW", _ist("13:40:00"), rev) == "REVERSAL"


class TestOpeningRange:
    def test_opening_range_from_first_minutes(self):
        bars = [
            {"date": "2026-07-10", "hour": "09:15:00", "high": 100, "low": 90, "close": 95},
            {"date": "2026-07-10", "hour": "09:20:00", "high": 98, "low": 88, "close": 90},
            {"date": "2026-07-10", "hour": "09:25:00", "high": 105, "low": 92, "close": 104},
            {"date": "2026-07-10", "hour": "09:40:00", "high": 120, "low": 110, "close": 118},
        ]
        orh, orl = build_opening_range(bars)
        assert orh == 105.0
        assert orl == 88.0

    def test_opening_range_empty(self):
        assert build_opening_range([]) == (None, None)


# ── Reconstruction contract tests (pure assembler, synthetic data) ──────────


@pytest.mark.unit
class TestReconstructContract:
    def test_full_day_reconstructs(self):
        result = reconstruct_day_from_data(
            "SENSEX", date(2026, 7, 10), _bars(), _refs(), _tape(75)
        )
        assert result["meta"]["index"] == "SENSEX"
        assert result["summary"]["bars"] == 75
        assert result["summary"]["event_count"] > 0
        assert result["events"]
        types = {e["type"] for e in result["events"]}
        assert types <= EVENT_TYPES, f"unknown: {types - EVENT_TYPES}"

    def test_output_json_serializable(self):
        result = reconstruct_day_from_data(
            "SENSEX", date(2026, 7, 10), _bars(), _refs(), _tape(75)
        )
        assert json.loads(json.dumps(result)) == result
        assert "version" in result

    def test_deterministic(self):
        a = reconstruct_day_from_data("SENSEX", date(2026, 7, 10), _bars(), _refs(), _tape(75))
        b = reconstruct_day_from_data("SENSEX", date(2026, 7, 10), _bars(), _refs(), _tape(75))
        assert a == b

    def test_events_chronological_and_leak_safe(self):
        result = reconstruct_day_from_data(
            "SENSEX", date(2026, 7, 10), _bars(), _refs(), _tape(75)
        )
        ts = [e["timestamp"] for e in result["events"]]
        assert ts == sorted(ts)
        last = result["summary"]["last_bar_ts"]
        for e in result["events"]:
            assert e["timestamp"] <= last
            for side in ("state_before", "state_after"):
                s = e.get(side)
                if s:
                    assert s.get("timestamp", e["timestamp"]) <= last

    def test_every_event_has_required_fields(self):
        result = reconstruct_day_from_data(
            "SENSEX", date(2026, 7, 10), _bars(), _refs(), _tape(75)
        )
        required = {"timestamp", "type", "phase", "source_feature", "evidence",
                    "state_before", "state_after", "synthetic"}
        for e in result["events"]:
            assert required <= set(e.keys())
            assert e["evidence"]

    def test_vwap_events_are_synthetic_labelled(self):
        result = reconstruct_day_from_data(
            "SENSEX", date(2026, 7, 10), _bars(), _refs(), {}
        )
        vwap_evs = [e for e in result["events"] if e["type"].startswith("VWAP_")]
        assert vwap_evs, "expected vwap crosses in a moving series"
        for e in vwap_evs:
            assert e["synthetic"] is True
            assert e["evidence"].get("vwap_proxy") is True

    def test_no_volume_events_without_tape(self):
        result = reconstruct_day_from_data(
            "SENSEX", date(2026, 7, 10), _bars(), _refs(), {}
        )
        vol_evs = [e for e in result["events"] if e["type"].startswith("VOLUME_")]
        assert vol_evs == []
        assert "NO_INTRADAY_VOLUME" in {g["code"] for g in result["data_gaps"]}

    def test_volume_events_present_with_tape(self):
        result = reconstruct_day_from_data(
            "NIFTY", date(2026, 7, 10), _bars(), _refs(), _tape(40)
        )
        vol_evs = [e for e in result["events"] if e["type"] in ("VOLUME_EXPANSION", "VOLUME_CONTRACTION")]
        assert vol_evs
        for e in vol_evs:
            assert e["synthetic"] is False
            assert "minute_delta" in e["evidence"]

    def test_behavioral_events_only_measurable(self):
        result = reconstruct_day_from_data(
            "NIFTY", date(2026, 7, 10), _bars(), _refs(), _tape(75)
        )
        for e in result["events"]:
            if e["type"] in BEHAVIORAL_EVENT_TYPES:
                assert e["evidence"], "behavioral label without measurable evidence"

    def test_phases_bookended_open_and_close(self):
        result = reconstruct_day_from_data(
            "SENSEX", date(2026, 7, 10), _bars(), _refs(), _tape(75)
        )
        assert result["phases"]
        assert result["phases"][0]["phase"] == "OPEN"
        assert result["phases"][-1]["phase"] == "CLOSE"
        for p in result["phases"]:
            assert p["start"] and p["end"]

    def test_gap_events_only_on_open(self):
        result = reconstruct_day_from_data(
            "SENSEX", date(2026, 7, 10), _bars(), _refs(), {}
        )
        gaps = [e for e in result["events"] if e["type"] in ("GAP_UP", "GAP_DOWN")]
        assert len(gaps) <= 1
        if gaps:
            assert gaps[0]["phase"] == "OPEN"
            assert "gap_pct" in gaps[0]["evidence"]

    def test_structural_events_reuse_swing_detector(self):
        result = reconstruct_day_from_data(
            "SENSEX", date(2026, 7, 10), _bars(), _refs(), {}
        )
        struct = [e for e in result["events"] if e["type"] in
                  {"HIGHER_HIGH", "HIGHER_LOW", "LOWER_HIGH", "LOWER_LOW"}]
        assert struct, "expected swing structure in a trending day"
        for e in struct:
            assert "swing_detector" in e["source_feature"]
            assert "swing_idx" in e["evidence"]

    def test_empty_data_returns_gaps(self):
        result = reconstruct_day_from_data("SENSEX", date(2026, 7, 10), [], _refs(), {})
        assert result["events"] == []
        assert result["summary"]["bars"] == 0
        assert "NO_BARS" in {g["code"] for g in result["data_gaps"]}


# ── DB integration (real loader path, self-seeded) ──────────────────────────


@pytest.mark.django_db
class TestDbLoader:
    def test_reconstruct_day_reads_market_record(self):
        from decimal import Decimal
        from marketdata.models import MarketRecord

        MarketRecord.objects.filter(index="SENSEX", interval="5m", date=date(2026, 7, 10)).delete()
        MarketRecord.objects.filter(index="SENSEX", interval="1d", date=date(2026, 7, 9)).delete()

        MarketRecord.objects.create(
            index="SENSEX", date=date(2026, 7, 9), interval="1d",
            open=994, high=1005, low=980, close=990, points=-4, volume=28000, pcr=Decimal("0.7"),
        )
        for b in _bars():
            MarketRecord.objects.create(
                index="SENSEX", date=date(2026, 7, 10), interval="5m",
                hour=b["hour"], open=Decimal(str(b["open"])), high=Decimal(str(b["high"])),
                low=Decimal(str(b["low"])), close=Decimal(str(b["close"])), volume=0,
            )

        from mbie.reconstruction import reconstruct_day

        result = reconstruct_day("SENSEX", date(2026, 7, 10), interval="5m")
        assert result["summary"]["bars"] == 75
        assert result["reference_levels"]["prev_close"] == 990.0
        assert result["events"]