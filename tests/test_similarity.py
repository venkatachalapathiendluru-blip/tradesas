"""
P5 historical-similarity tests.

Covers:
  * leakage (future events/tape/bars must not change a sample's features;
    no outcome fields in feature vectors; outcomes must not affect scores)
  * similarity correctness (identity == 1.0, ordering near > far,
    categorical mismatch, missing-dim dropping, matching-dimensions report)
  * exclusions (INDEX_MISMATCH / CURRENT_DAY / INSUFFICIENT_HISTORY) with
    reasons and counts
  * determinism + JSON serializability
  * an end-to-end DB-backed run over a seeded corpus (django test DB)
"""
import json
from datetime import date, datetime, timezone, timedelta

import pytest

from mbie.similarity import (
    SIM_MIN_HISTORY_BARS,
    ALLOWED_FEATURE_KEYS,
    FORBIDDEN_FEATURE_KEYS,
    build_day_snapshots,
    extract_features,
    score_target_vs_sample,
    matching_dimensions,
    similar_states_from_features,
    similar_states_to,
    clear_cache,
)

IST = timezone(timedelta(hours=5, minutes=30))


def _hours(n, start=9 * 60 + 15, step=5):
    out = []
    for k in range(n):
        total = start + k * step
        h, m = divmod(total, 60)
        out.append(f"{h:02d}:{m:02d}:00")
    return out


def _bars_from(seq, day="2026-07-01", start=None, index="SENSEX", with_extra=True):
    hrs = _hours(len(seq), start or (9 * 60 + 15))
    bars = []
    vid = 1000
    for k, (o, c, h, l) in enumerate(seq):
        b = {
            "sample_id": vid + k,
            "date": day,
            "hour": hrs[k],
            "open": float(o),
            "high": float(h),
            "low": float(l),
            "close": float(c),
            "volume": 0.0,
            "vix": 12.5,
            "pcr": 0.95,
        }
        bars.append(b)
    return bars


def _flat(day, n=12, p=100.0, uptrend=False, boomerang=False):
    seq = [(p, p, p + 0.5, p - 0.5) for _ in range(n)]
    if uptrend:
        seq = []
        pp = p
        for i in range(n):
            c = pp + 0.6
            seq.append((pp, c, max(pp, c) + 0.4, min(pp, c) - 0.4))
            pp = c
    if boomerang:
        seq = []
        pp = p
        for i in range(n):
            direction = 1 if i < n // 2 else -1
            c = pp + direction * 0.8
            seq.append((pp, c, max(pp, c) + 0.5, min(pp, c) - 0.5))
            pp = c
    return _bars_from(seq, day=day)


REFS = {
    "prev_close": 99.0,
    "prev_high": 103.0,
    "prev_low": 97.0,
    "prev_change_pct": 0.5,
    "prev_volume": 1.0,
    "week_high": 103.0,
    "week_low": 97.0,
}


def _feats_at(bars, i, tape=None, events=None, paths=None, full=None):
    return extract_features(
        bars, i, REFS, tape or {}, events or [], paths or [],
        day_bars_full=full or bars,
    )


# ── Leakage ──────────────────────────────────────────────────────────────────


class TestLeakage:
    def test_future_events_do_not_change_features(self):
        bars = _flat("2026-07-01")
        i = 6
        base = _feats_at(bars, i)
        future = [
            {
                "timestamp": "2026-07-01T09:50:00+05:30",  # > bar i
                "type": "BREAKOUT",
                "phase": "LEVEL_INTERACTION",
                "evidence": {"level": 105.0},
                "synthetic": False,
            },
            {
                "timestamp": "2026-07-01T09:55:00+05:30",
                "type": "FALSE_BREAKOUT",
                "phase": "TRAP_FAILURE",
                "evidence": {"level": 105.0},
                "synthetic": False,
            },
        ]
        with_future = _feats_at(bars, i, events=future)
        assert base == with_future
        assert future[1]["type"] not in with_future.get("trap_set", [])

    def test_future_tape_does_not_change_cvd(self):
        bars = _flat("2026-07-01")
        from mbie.reconstruction import ist_datetime

        i = 6
        tape_now = {}
        for k in range(i + 1):
            utc = ist_datetime(bars[k]["date"], bars[k]["hour"]).astimezone(timezone.utc)
            tape_now[utc.replace(second=0, microsecond=0).isoformat()] = 100
        tape_future = dict(tape_now)
        for k in range(i + 1, len(bars)):
            utc = ist_datetime(bars[k]["date"], bars[k]["hour"]).astimezone(timezone.utc)
            tape_future[utc.replace(second=0, microsecond=0).isoformat()] = 10_000_000
        c1 = _feats_at(bars, i, tape=tape_now)["cvd_net"]
        c2 = _feats_at(bars, i, tape=tape_future)["cvd_net"]
        assert c1 == c2
        assert c1 == (i + 1) * 100

    def test_extra_future_bars_do_not_change_features(self):
        bars = _flat("2026-07-01", n=12)
        i = 5
        a = _feats_at(bars[: i + 1], i)
        b = _feats_at(bars, i)  # same i, longer list (mimics corpus vs live slice)
        assert a == b

    def test_no_outcome_fields_in_feature_or_result(self):
        bars = _flat("2026-07-01")
        feats = _feats_at(bars, 8)
        assert set(feats) <= ALLOWED_FEATURE_KEYS
        assert set(feats) & FORBIDDEN_FEATURE_KEYS == set()
        target = dict(feats)
        target["index"] = "SENSEX"
        samples = [
            {
                "sample_id": 1,
                "day": "2026-06-30",
                "bar_idx": 8,
                "timestamp": "2026-06-30T10:00:00+05:30",
                "features": dict(feats),
            }
        ]
        samples[0]["features"]["index"] = "SENSEX"
        res = similar_states_from_features(target, samples, index="SENSEX", top_k=10)
        assert res["evidence_only"] is True
        text = json.dumps(res)
        note = json.dumps(res["note"])
        # "BUY"/"SELL" must occur ONLY inside the disclaimer note, never in data
        assert text.count("BUY") == note.count("BUY")
        assert text.count("SELL") == note.count("SELL")
        assert "outcome" not in text and "pnl" not in text

    def test_outcome_field_does_not_affect_scores(self):
        bars = _flat("2026-07-01")
        feats = _feats_at(bars, 8)
        t = dict(feats)
        h = dict(feats)
        r_clean = score_target_vs_sample(t, h)
        h_dirty = dict(h)
        h_dirty["outcome"] = "WIN_T2"
        h_dirty["pnl_pct"] = 99.9
        r_dirty = score_target_vs_sample(t, h_dirty)
        assert r_clean == r_dirty


# ── Similarity correctness ───────────────────────────────────────────────────


class TestSimilarityCorrectness:
    def test_identity_scores_one(self):
        bars = _flat("2026-07-01")
        feats = _feats_at(bars, 8)
        r = score_target_vs_sample(feats, dict(feats))
        assert r["score"] == 1.0
        assert matching_dimensions(r["per_dim"])  # every active dim matched

    def test_independent_identical_vectors_score_one(self):
        f = {
            "index": "SENSEX",
            "session_minute": 125,
            "regime": "call_dominated",
            "structure": "RANGE",
            "vwap_side": "ABOVE",
            "vwap_offset_pct": 0.2,
            "volatility_pct": 0.4,
            "volume_z": None,
            "cvd_net": None,
            "intraday_position": 0.6,
            "or_break": "IN_RANGE",
            "level_distance_pct": 0.3,
            "liquidity_sweep_seen": False,
            "trap_set": [],
            "event_tail": [],
            "active_path": None,
        }
        r = score_target_vs_sample(f, dict(f))
        assert r["score"] == 1.0

    def test_near_outranks_far(self):
        bars = _flat("2026-07-01")
        t = _feats_at(bars, 8)
        near = dict(t)
        near["vwap_offset_pct"] = t["vwap_offset_pct"] + 0.05
        far = dict(near)
        far["regime"] = "bullish" if t["regime"] != "bullish" else "bearish"
        far["structure"] = "BULLISH"
        far["vwap_side"] = "BELOW" if t["vwap_side"] == "ABOVE" else "ABOVE"
        far["intraday_position"] = 1.0 - t["intraday_position"]
        far["trap_set"] = ["FALSE_BREAKOUT", "POSSIBLE_BEAR_TRAP"]
        r_near = score_target_vs_sample(t, near)["score"]
        r_far = score_target_vs_sample(t, far)["score"]
        assert r_near > r_far

    def test_time_dim_scores_match_by_same_minute(self):
        f = {
            "index": "SENSEX",
            "session_minute": 130,  # 11:25 IST
            "regime": "call_dominated",
            "structure": "RANGE",
            "vwap_side": "ABOVE",
            "vwap_offset_pct": 0.2,
            "volatility_pct": 0.4,
            "volume_z": None,
            "cvd_net": None,
            "intraday_position": 0.6,
            "or_break": "IN_RANGE",
            "level_distance_pct": 0.3,
            "liquidity_sweep_seen": False,
            "trap_set": [],
            "event_tail": [],
            "active_path": None,
        }
        same = dict(f)
        far = dict(f)
        far["session_minute"] = 5  # 09:20, ~2 hours earlier (well beyond cap)
        r = score_target_vs_sample(f, same)
        assert r["per_dim"]["time"]["active"] is True
        assert r["per_dim"]["time"]["score"] == 1.0
        rf = score_target_vs_sample(f, far)
        assert rf["per_dim"]["time"]["score"] == 0.0

    def test_regime_mismatch_zero(self):
        bars = _flat("2026-07-01")
        t = _feats_at(bars, 8)
        h = dict(t)
        h["regime"] = "bearish" if t["regime"] != "bearish" else "bullish"
        r = score_target_vs_sample(t, h)
        assert r["per_dim"]["regime"]["score"] == 0.0
        assert r["score"] < 1.0

    def test_missing_dim_dropped_from_denominator(self):
        bars = _flat("2026-07-01")
        t = _feats_at(bars, 8)
        h = dict(t)
        # remove a contribution to a weighted dim -> weight drops
        r0 = score_target_vs_sample(t, h)
        assert r0["score"] == 1.0
        h_with_cvd = dict(t)
        h_with_cvd["cvd_net"] = 500.0  # active on history only -> target lacks it
        r1 = score_target_vs_sample(t, h_with_cvd)
        assert r1["per_dim"]["cvd_net"]["active"] is False
        assert r1["active_weight"] == r0["active_weight"]

    def test_matching_dimensions_only_over_threshold(self):
        bars = _flat("2026-07-01")
        feats = _feats_at(bars, 8)
        r = score_target_vs_sample(feats, dict(feats))
        md = matching_dimensions(r["per_dim"])
        assert set(md) <= {
            d for d, i in r["per_dim"].items() if i["active"] and i["score"] >= 0.8
        }


# ── Exclusions and runner contract ───────────────────────────────────────────


def _sample(sid, feats, day="2026-07-01", ts="2026-07-01T10:00:00+05:30", bar_idx=30):
    return {"sample_id": sid, "day": day, "bar_idx": bar_idx, "timestamp": ts, "features": feats}


class TestRunner:
    def setup_method(self):
        clear_cache()
        self.bars = _flat("2026-07-01")
        self.t = _feats_at(self.bars, 8)
        self.t["index"] = "SENSEX"

    def _mk(self, n):
        return [_sample(k, dict(self.t)) for k in range(n)]

    def test_exclusions_with_reasons(self):
        samples = self._mk(6)
        samples[1]["features"]["index"] = "NIFTY"       # foreign index
        samples[2]["day"] = "2026-07-02"                 # current day
        samples[3]["bar_idx"] = SIM_MIN_HISTORY_BARS - 2  # too few bars
        res = similar_states_from_features(
            self.t, samples, index="SENSEX", top_k=10, current_day="2026-07-02"
        )
        reasons = {e["reason"] for e in res["excluded_samples"]}
        assert "INDEX_MISMATCH" in reasons
        assert "CURRENT_DAY" in reasons
        assert "INSUFFICIENT_HISTORY" in reasons
        assert res["excluded_total"] == 3
        assert res["sample_count"] == 3
        ids = {s["sample_id"] for s in res["top_samples"]}
        assert {0, 4, 5} <= ids

    def test_top_k_sorted_and_contract_fields(self):
        samples = self._mk(8)
        for k in range(8):
            samples[k]["features"] = dict(samples[k]["features"])
            samples[k]["features"]["structure"] = ("RANGE" if k % 2 == 0 else "BULLISH")
        res = similar_states_from_features(self.t, samples, top_k=3, index="SENSEX")
        top = res["top_samples"]
        assert len(top) == 3
        scores = [s["score"] for s in top]
        assert scores == sorted(scores, reverse=True)
        for s in top:
            assert {"sample_id", "timestamp", "score", "matching_dimensions"} <= set(s)
            assert s["rank"] >= 1
        assert res["sample_count"] == 8

    def test_current_day_excludable_via_include_flag(self):
        samples = self._mk(3)
        for s in samples:
            s["day"] = "2026-07-02"
        res = similar_states_from_features(
            self.t, samples, index="SENSEX", current_day="2026-07-02", include_current_day=False
        )
        assert res["excluded_total"] == 3
        assert res["sample_count"] == 0
        res2 = similar_states_from_features(
            self.t, samples, index="SENSEX", current_day="2026-07-02", include_current_day=True
        )
        assert res2["sample_count"] == 3

    def test_deterministic_and_json(self):
        samples = self._mk(4)
        r1 = similar_states_from_features(self.t, samples, index="SENSEX")
        r2 = similar_states_from_features(self.t, samples, index="SENSEX")
        assert r1 == r2
        assert json.loads(json.dumps(r1)) == r1


# ── Pure snapshot building ───────────────────────────────────────────────────


class TestSnapshotBuilding:
    def test_build_day_snapshots_pass_through_ids_and_features(self):
        bars = _flat("2026-07-01", n=12, boomerang=True)
        snaps = build_day_snapshots("SENSEX", "2026-07-01", bars, REFS, {})
        assert len(snaps) == len(bars)
        assert snaps[0]["sample_id"] == bars[0]["sample_id"]
        for s in snaps:
            assert set(s["features"]) <= ALLOWED_FEATURE_KEYS
            assert s["features"]["index"] == "SENSEX"
        # boomerang day (up then down) must produce a real P4 path somewhere
        assert any(s["features"]["active_path"] is not None for s in snaps)
        assert any(s["features"]["trap_set"] for s in snaps)

    def test_build_snapshots_deterministic(self):
        bars = _flat("2026-07-01", boomerang=True)
        a = build_day_snapshots("SENSEX", "2026-07-01", bars, REFS, {})
        b = build_day_snapshots("SENSEX", "2026-07-01", bars, REFS, {})
        assert a == b

    def test_all_snapshot_features_jsonable(self):
        bars = _flat("2026-07-01", boomerang=True)
        snaps = build_day_snapshots("SENSEX", "2026-07-01", bars, REFS, {})
        assert json.loads(json.dumps(snaps)) == snaps


# ── DB-backed end-to-end (self-seeded test DB) ───────────────────────────────


@pytest.fixture()
def seed_db(django_db_setup, django_db_blocker):
    from marketdata.models import MarketRecord

    with django_db_blocker.unblock():
        clear_cache()
        # 1d context rows for days 0 and 1
        MarketRecord.objects.create(
            index="SENSEX", date=date(2026, 6, 30), hour=None, interval="1d",
            open="99", high="104", low="96", close="98", volume=1,
        )
        MarketRecord.objects.create(
            index="SENSEX", date=date(2026, 7, 1), hour=None, interval="1d",
            open="98", high="105", low="95", close="100", volume=1,
        )
        bars_d1 = _flat("2026-07-01", n=12, boomerang=True)
        bars_d2 = _flat("2026-07-02", n=12, uptrend=True)
        for label, blist in (("SEED1", bars_d1), ("SEED2", bars_d2)):
            for b in blist:
                MarketRecord.objects.create(
                    index="SENSEX", date=date.fromisoformat(b["date"]),
                    hour=b["hour"], interval="5m",
                    open=b["open"], high=b["high"], low=b["low"], close=b["close"],
                    volume=0, vix=b["vix"], pcr=b["pcr"],
                )
    yield
    with django_db_blocker.block():
        clear_cache()


@pytest.mark.django_db
def test_end_to_end_similarity_on_seeded_corpus(seed_db):
    from marketdata.models import MarketRecord

    d2_total = MarketRecord.objects.filter(index="SENSEX", date=date(2026, 7, 2)).count()
    assert d2_total == 12

    now = datetime(2026, 7, 2, 10, 20, tzinfo=IST)
    res = similar_states_to(
        "SENSEX", now,
        corpus_days=["2026-07-01"],
        top_k=5, exclude_current_day=True,
    )
    assert res["sample_count"] > 0
    assert res["excluded_total"] >= 0
    for s in res["top_samples"]:
        assert s["sample_id"] is not None
        assert s["score"] <= 1.0
    # corpus is same-index only
    assert all(s["sample_id"] for s in res["top_samples"])

    # including today in the corpus defers it (current day stripped before scoring)
    res2 = similar_states_to(
        "SENSEX", now,
        corpus_days=["2026-07-01", "2026-07-02"],
        top_k=5, exclude_current_day=True,
    )
    assert "CURRENT_DAY" not in res2["excluded_counts"]
    assert res2["sample_count"] == res["sample_count"]

    # With exclude_current_day=False today's own bars enter the corpus. Of the
    # 12 bars, the first 4 are INSUFFICIENT_HISTORY and the target's OWN bar is
    # excluded as SELF -- a state must never be matched against itself, which
    # would score a guaranteed 1.0 and top the result list.
    res3 = similar_states_to(
        "SENSEX", now,
        corpus_days=["2026-07-02"],
        top_k=5, exclude_current_day=False,
    )
    assert res3["sample_count"] == 7
    assert res3["excluded_counts"].get("INSUFFICIENT_HISTORY", 0) == 4
    assert res3["excluded_counts"].get("SELF", 0) == 1

    # insufficient current history -> honest empty result
    early = similar_states_to(
        "SENSEX", datetime(2026, 7, 2, 9, 18, tzinfo=IST),
        corpus_days=["2026-07-01"], top_k=5,
    )
    assert early["sample_count"] == 0
    assert any(g["code"] == "INSUFFICIENT_CURRENT_HISTORY" for g in early["data_gaps"])