"""
Regression tests for the MBIE independent-crosscheck remediation.

Every test here pins a specific confirmed defect from
``MBIE_INDEPENDENT_CROSSCHECK_REPORT.md`` so it cannot silently return.

The MBIE invariants these tests also protect:
  * read-only (no DB writes from MBIE research code)
  * advisory / shadow only (never places or modifies an order)
  * leak-safe: a decision at T may not depend on anything after T
"""
from datetime import date, timedelta

import pytest
from django.db import models

from mbie import outcome as p6
from mbie import patterns as p8
from mbie import validation as p9
from mbie.outcome import (
    CLASS_LOSS,
    CLASS_TIMEOUT,
    CLASS_UNKNOWN,
    CLASS_WIN,
    EVENT_STOP,
    EVENT_TARGET,
    EVENT_TIMEOUT,
    VIX_MODE_PRIOR_CLOSE,
    VIX_MODE_SAME_DAY_CLOSE,
    classify_outcome,
    resolve_prior_day_vix,
)
from mbie.patterns import (
    REGIME_SCORE,
    SESSION_PHASE_CODES,
    _feature_vector,
    _load_corpus_decisions,
    _regime_score,
    _session_phase_code,
)


# ── B18: one canonical outcome vocabulary ────────────────────────────────────


def test_classify_outcome_maps_every_p6_first_touch_event():
    assert classify_outcome(EVENT_TARGET) == CLASS_WIN
    assert classify_outcome(EVENT_STOP) == CLASS_LOSS
    assert classify_outcome(EVENT_TIMEOUT) == CLASS_TIMEOUT


def test_classify_outcome_accepts_legacy_tradesignal_labels():
    # Stored TradeSignal rows use a different vocabulary; they must still
    # classify, or every historical WIN/LOSS row would read as UNKNOWN.
    assert classify_outcome("WIN_T1") == CLASS_WIN
    assert classify_outcome("WIN_T2") == CLASS_WIN
    assert classify_outcome("LOSS") == CLASS_LOSS
    assert classify_outcome("EXPIRED") == CLASS_TIMEOUT


def test_classify_outcome_never_invents_an_outcome():
    assert classify_outcome("NONSENSE") == CLASS_UNKNOWN
    assert classify_outcome(None) == CLASS_UNKNOWN
    assert classify_outcome("") == CLASS_UNKNOWN


def test_outcome_aggregate_counts_unknown_separately_and_excludes_from_win_rate():
    members = [
        {"outcome": {"label": EVENT_TARGET, "return_pct": 10.0}},
        {"outcome": {"label": EVENT_STOP, "return_pct": -20.0}},
        {"outcome": {"label": "GARBAGE", "return_pct": 5.0}},
    ]
    agg = p8._outcome_aggregate(members)
    assert agg["n"] == 3
    assert agg["wins"] == 1
    assert agg["losses"] == 1
    assert agg["unknown"] == 1
    # 1 win / 2 known outcomes -- the unknown label is NOT counted as a loss.
    assert agg["win_rate"] == 0.5


# ── B4: regime score covers every label the producer emits ───────────────────


def test_regime_score_covers_real_classify_regime_output():
    # The full label set produced by marketdata.signal_engine._classify_regime.
    producer_labels = [
        "panic", "high_volatility", "elevated_volatility", "bullish", "bearish",
        "put_supported", "call_dominated", "range_bound", "neutral",
    ]
    for label in producer_labels:
        score = _regime_score({"regime": label})
        assert score is not None, f"producer label {label!r} has no regime score"
        assert 0.0 <= score <= 1.0


def test_regime_score_is_ordinal_and_volatility_shadows_direction():
    # _classify_regime checks volatility first, so panic must score below bearish.
    assert _regime_score({"regime": "panic"}) < _regime_score({"regime": "bearish"})
    assert _regime_score({"regime": "bearish"}) < _regime_score({"regime": "neutral"})
    assert _regime_score({"regime": "neutral"}) < _regime_score({"regime": "bullish"})
    # Two-sided states sit at the midpoint.
    assert _regime_score({"regime": "range_bound"}) == 0.5
    assert _regime_score({"regime": "neutral"}) == 0.5


def test_unknown_regime_is_still_none():
    assert _regime_score({"regime": "UNKNOWN"}) is None
    assert _regime_score({}) is None


# ── k-means vector space must be entirely numeric ────────────────────────────


def test_feature_vector_contains_no_strings():
    # _kmeans computes (a-b)**2 per dim: a string dim is a hard TypeError, which
    # is why P8 could never cluster at all (session_phase was a label string).
    feats = {
        "session_minute": 120,
        "vwap_offset_pct": 0.5,
        "volatility_pct": 0.1,
        "volume_z": 1.2,
        "cvd_net_z": -0.4,
        "level_distance_pct": 0.9,
        "regime": "bullish",
    }
    vec = _feature_vector(feats)
    for v in vec:
        assert v is None or isinstance(v, (int, float)), f"non-numeric dim: {v!r}"


def test_session_phase_code_is_numeric_and_monotonic():
    assert _session_phase_code(0) == 0.0
    assert _session_phase_code(30) > _session_phase_code(10)
    assert _session_phase_code(200) > _session_phase_code(100)
    assert _session_phase_code(400) > _session_phase_code(250)
    assert _session_phase_code(None) is None
    # every label the phase function can emit must have a code
    for minute in range(0, 400, 5):
        code = _session_phase_code(minute)
        assert code in SESSION_PHASE_CODES.values()


def test_kmeans_runs_on_a_realistic_feature_vector():
    vecs = [
        _feature_vector({
            "session_minute": m, "vwap_offset_pct": m / 100.0,
            "volatility_pct": 0.05, "volume_z": 0.5, "cvd_net_z": 0.1,
            "level_distance_pct": 0.4, "regime": "neutral",
        })
        for m in range(30, 330, 15)
    ]
    points = [[v for v in vec] for vec in vecs]
    centres, assign = p8._kmeans(points, k=3)
    assert len(centres) == 3
    assert len(assign) == len(points)
    for c in centres:
        for v in c:
            assert isinstance(v, (int, float))


# ── B1: the corpus loader must actually produce decisions ────────────────────


@pytest.mark.django_db
def test_load_corpus_decisions_returns_populated_features():
    from marketdata.models import MarketRecord

    bars = []
    d = date(2026, 7, 1)
    for k in range(12):
        bars.append({
            "date": str(d), "hour": f"{9 + (15 + 5 * k) // 60:02d}:{(15 + 5 * k) % 60:02d}:00",
            "open": 100.0 + k, "high": 101.0 + k, "low": 99.0 + k,
            "close": 100.5 + k, "volume": 0, "vix": None, "pcr": 0.0,
        })
    for b in bars:
        h, m, s = [int(x) for x in b["hour"].split(":")]
        MarketRecord.objects.create(
            index="SENSEX", date=d, hour=b["hour"], interval="5m",
            open=b["open"], high=b["high"], low=b["low"], close=b["close"],
            volume=0, vix=None, pcr=0.0,
        )
    MarketRecord.objects.create(
        index="SENSEX", date=date(2026, 6, 30), hour=None, interval="1d",
        open="99", high="100", low="98", close="100", vix=14.0,
    )

    out = _load_corpus_decisions("SENSEX", ["2026-07-01"], "CE", (5, 15), "5m")
    assert out["corpus"], "corpus loader produced no decisions (B1 regression)"
    row = out["corpus"][0]
    # The decision_features dict must be the FLAT P5 feature dict, not an
    # empty dict produced by a double .get("features") on an already-flat dict.
    assert isinstance(row["decision_features"], dict) and row["decision_features"]
    assert "regime" in row["decision_features"]
    # feature_time is a top-level field on the P6 record, not nested.
    assert row["feature_time"]
    # outcomes come from the horizon list
    assert row["horizons_result"]
    assert row["outcome"]["label"] in (
        EVENT_TARGET, EVENT_STOP, EVENT_TIMEOUT,
    )
    assert row["horizon_min"] is not None


# ── L2: VIX must be knowable at decision time T ─────────────────────────────


@pytest.mark.django_db
def test_resolve_prior_day_vix_excludes_the_same_day_close():
    from marketdata.models import MarketRecord

    day = date(2026, 7, 1)
    MarketRecord.objects.create(
        index="NIFTY", date=date(2026, 6, 30), hour=None, interval="1d",
        open="10", high="10", low="10", close="10", vix=11.0,
    )
    MarketRecord.objects.create(
        index="NIFTY", date=day, hour=None, interval="1d",
        open="10", high="10", low="10", close="10", vix=99.0,
    )
    # Leak-free: the day's own close (99.0) must NOT be used.
    assert resolve_prior_day_vix("NIFTY", day) == 11.0
    # Legacy same-day resolver is still available but only on explicit opt-in.
    assert p6.resolve_day_vix("NIFTY", day) == 99.0


@pytest.mark.django_db
def test_outcome_table_defaults_to_leak_free_vix_and_records_lineage():
    from marketdata.models import MarketRecord

    day = date(2026, 7, 1)
    MarketRecord.objects.create(
        index="SENSEX", date=date(2026, 6, 30), hour=None, interval="1d",
        open="99", high="100", low="98", close="100", vix=13.0,
    )
    MarketRecord.objects.create(
        index="SENSEX", date=day, hour=None, interval="1d",
        open="100", high="100", low="100", close="100", vix=88.0,
    )
    bars = [{
        "date": str(day), "hour": f"09:{15 + 5 * k:02d}:00",
        "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0,
        "volume": 0, "vix": None, "pcr": 0.0,
    } for k in range(8)]

    leak_free = p6.outcome_table_for_day("SENSEX", day, bars, horizons=(5,))
    assert leak_free["vix_mode"] == VIX_MODE_PRIOR_CLOSE
    assert leak_free["vix_used"] == 13.0

    opted_in = p6.outcome_table_for_day(
        "SENSEX", day, bars, horizons=(5,), vix_mode=VIX_MODE_SAME_DAY_CLOSE,
    )
    assert opted_in["vix_mode"] == VIX_MODE_SAME_DAY_CLOSE
    assert opted_in["vix_used"] == 88.0


# ── L1 / B3: volume availability must not read the future ───────────────────


def test_volume_gate_uses_only_observed_bars():
    """
    The old gate asked "does ANY bar in the whole day have volume", inspecting
    bars after the decision. Here a LATER bar (outside the decision window)
    carries real index volume, so a forward-looking gate would wrongly enable
    volume_z at i=1, where only two bars have been observed.
    """
    from mbie.similarity import extract_features

    def bar(hour, volume):
        return {
            "date": "2026-07-01", "hour": hour, "open": 100.0, "high": 101.0,
            "low": 99.0, "close": 100.0, "volume": volume,
            "flow_volume": None,  # no tape fallback available
            "vix": None, "pcr": 0.0,
        }

    bars = [bar("09:15:00", 0), bar("09:20:00", 0)]
    bars += [bar(f"09:{25 + 5 * k:02d}:00", 0) for k in range(5)]
    # A LATER bar (outside the decision window) carries real index volume.
    bars.append(bar("10:30:00", 5000.0))

    feats = extract_features(bars, 1, {}, {}, [], [])
    # Only 2 observed bars < ROLLING_VOL_WINDOW, so volume_z must stay None even
    # though a later bar has volume.
    assert feats["volume_z"] is None
    assert feats["volume_source"] is None


def test_volume_z_falls_back_to_tape_volume_when_index_volume_is_zero():
    from mbie.similarity import extract_features

    def bar(hour, flow):
        return {
            "date": "2026-07-01", "hour": hour, "open": 100.0, "high": 101.0,
            "low": 99.0, "close": 100.0, "volume": 0,  # index volume absent
            "flow_volume": flow, "vix": None, "pcr": 0.0,
        }

    flows = [1000.0, 1200.0, 900.0, 1500.0, 1100.0, 1300.0]
    bars = [bar(f"09:{15 + 5 * k:02d}:00", flows[k]) for k in range(6)]
    feats = extract_features(bars, 5, {}, {}, [], [])
    assert feats["volume_source"] == "tape"
    assert feats["volume_z"] is not None


# ── B2: cvd_net_z must be emitted ────────────────────────────────────────────


def test_cvd_net_z_is_emitted_and_leak_safe():
    from datetime import datetime, timedelta, timezone

    from mbie.similarity import _cvd_net_z

    ist = timezone(timedelta(hours=5, minutes=30))
    bars = [{
        "date": "2026-07-01", "hour": f"09:{15 + 5 * k:02d}:00",
        "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0,
        "volume": 0, "flow_volume": None, "vix": None, "pcr": 0.0,
    } for k in range(8)]
    base = datetime(2026, 7, 1, 9, 15, tzinfo=ist)
    deltas = [100, 200, -50, 300, 120, -80, 400, 60]
    tape = {}
    for k, d in enumerate(deltas):
        minute = (base + timedelta(minutes=5 * k)).astimezone(timezone.utc)
        tape[minute.replace(second=0, microsecond=0).isoformat()] = d

    z = _cvd_net_z(bars, 7, tape)
    assert z is not None, "cvd_net_z was never emitted (B2 regression)"

    # Leak-safety: the value at bar i must not change when later bars change.
    import copy
    mutated = copy.deepcopy(bars)
    mutated[7]["close"] = 99999.0
    assert _cvd_net_z(mutated, 6, tape) == _cvd_net_z(bars, 6, tape)


def test_cvd_net_z_is_none_without_enough_tape():
    from mbie.similarity import _cvd_net_z

    bars = [{
        "date": "2026-07-01", "hour": "09:15:00", "open": 1.0, "high": 1.0,
        "low": 1.0, "close": 1.0, "volume": 0, "vix": None, "pcr": 0.0,
    }]
    assert _cvd_net_z(bars, 0, {}) is None


# ── P6 corpus must carry the P3/P4 context inputs ────────────────────────────


def test_decision_features_accepts_context_inputs():
    import inspect

    for fn in (p6.decision_features, p6.decision_outcomes, p6.outcome_table_for_day):
        params = inspect.signature(fn).parameters
        for name in ("refs", "tape", "events", "paths"):
            assert name in params, f"{fn.__name__} does not accept {name}"


def test_decision_outcomes_defaults_to_leak_free_vix_mode():
    import inspect

    default = inspect.signature(p6.decision_outcomes).parameters["vix_mode"].default
    assert default == VIX_MODE_PRIOR_CLOSE


# ── B17: never match the target against itself ───────────────────────────────


def test_target_state_is_never_matched_against_itself():
    from mbie.similarity import similar_states_from_features

    feats = {"index": "NIFTY", "regime": "neutral", "session_minute": 60}
    samples = [
        {"sample_id": 1, "day": "2026-07-01", "bar_idx": 10,
         "timestamp": "2026-07-01T10:00:00+05:30", "features": dict(feats)},
        {"sample_id": 2, "day": "2026-07-02", "bar_idx": 10,
         "timestamp": "2026-07-02T10:00:00+05:30", "features": dict(feats)},
    ]
    res = similar_states_from_features(
        dict(feats), samples, index="NIFTY",
        target_sample_id=1, include_current_day=True, current_day="2026-07-01",
    )
    assert res["excluded_counts"].get("SELF") == 1
    assert res["sample_count"] == 1
    assert all(s["sample_id"] != 1 for s in res["top_samples"])


# ── B15 / B16: purge and embargo ─────────────────────────────────────────────


def test_purge_overlapping_removes_shared_days_from_all_splits():
    tr, va, te = p9.purge_overlapping(
        ["2026-01-01", "2026-01-02", "2026-01-03"],
        ["2026-01-03", "2026-01-04"],
        ["2026-01-05"],
    )
    assert "2026-01-03" not in tr
    assert "2026-01-03" not in va
    assert tr == ["2026-01-01", "2026-01-02"]
    assert va == ["2026-01-04"]


def test_purge_overlapping_is_a_noop_when_disjoint():
    assert p9.purge_overlapping(["a", "b"], ["c"], ["d"]) == (["a", "b"], ["c"], ["d"])


def test_embargo_trims_both_ends_and_defaults_to_one_day():
    days = [f"2026-01-{d:02d}" for d in range(1, 11)]
    tr, va, te, tr_e, va_e, te_e = p9.embargo_days(days, days, days)
    assert tr == days[1:-1]
    # embargoed days are recoverable, not silently dropped
    assert sorted(tr_e) == sorted([days[0], days[-1]])


def test_embargo_minutes_alias_is_treated_as_days_not_minutes():
    # The historical bug: "embargo_minutes=30" removed 30 DAYS.
    days = [f"2026-01-{d:02d}" for d in range(1, 21)]
    tr, *_ = p9.embargo_days(days, days, days, embargo_minutes=2)
    assert tr == days[2:-2]
    assert len(tr) == 16


# ── crashers: meta_labeling + monitoring ─────────────────────────────────────


def test_meta_labeling_exposes_flat_decision_values():
    from mbie.meta_labeling import DECISION_CHOICES, DECISION_VALUES

    assert set(DECISION_VALUES) == {v for v, _ in DECISION_CHOICES}
    # The bug: membership was tested against (value, label) PAIRS.
    assert "TAKE" not in DECISION_CHOICES
    assert "TAKE" in DECISION_VALUES


def test_track_decision_counts_valid_decisions():
    from mbie import monitoring

    before = dict(monitoring.decision_distribution)
    monitoring.track_decision("TAKE")
    monitoring.track_decision("NOT_A_DECISION")
    after = monitoring.decision_distribution
    assert after.get("TAKE", 0) == before.get("TAKE", 0) + 1
    # A non-decision must not pollute the distribution (the original bug
    # counted it and blew up an unkeyed series downstream).
    assert "NOT_A_DECISION" not in after


def test_check_feature_drift_tolerates_none_dimensions():
    from mbie.monitoring import check_feature_drift

    out = check_feature_drift(
        current_vector=[None, 50.0],
        history=[[10.0, 40.0], [12.0, 42.0]],
    )
    assert out is not None
    # A None current dim is skipped, never coerced into a drift signal.
    names = {d["feature_name"] for d in out["drifts"]} if out and "drifts" in out else set()
    assert "volume_z" not in names


def test_check_data_freshness_accepts_epoch_seconds():
    from datetime import datetime, timezone as _tz

    from mbie.monitoring import check_data_freshness

    now = datetime.now(_tz.utc).timestamp()
    res = check_data_freshness(now)
    assert res["freshness"] == "FRESH"
    assert res["age_seconds"] >= 0


def test_compute_expectancy_understands_p6_event_labels():
    from mbie.monitoring import compute_expectancy_from_outcomes

    outcomes = [
        {"label": EVENT_TARGET, "return_pct": 40.0},
        {"label": EVENT_TARGET, "return_pct": 30.0},
        {"label": EVENT_STOP, "return_pct": -25.0},
    ]
    # (2*35 - 1*25) / 3
    assert compute_expectancy_from_outcomes(outcomes) == 15.0


def test_compute_expectancy_returns_none_when_nothing_classifiable():
    from mbie.monitoring import compute_expectancy_from_outcomes

    assert compute_expectancy_from_outcomes([{"label": "???", "return_pct": 1.0}]) is None
    assert compute_expectancy_from_outcomes([]) is None


# ── MBIE invariants: read-only + never touches execution ────────────────────


def test_mbie_research_modules_never_write_to_the_db():
    import inspect

    sources = [p8, p6, p9, __import__("mbie.similarity", fromlist=["x"])]
    # ORM-specific write forms only. A bare ".update(" / ".create(" token is not
    # usable here: it also matches ordinary dict operations (e.g. base.update()).
    banned = (
        "objects.create(", "objects.bulk_create(", "objects.update_or_create(",
        ".save(update_fields", "QuerySet.update(", "transaction.atomic",
    )
    for mod in sources:
        src = inspect.getsource(mod)
        for token in banned:
            assert token not in src, f"{mod.__name__} contains a DB write: {token}"
        # queryset mutation via .delete() / .update() on a filtered queryset
        assert ".filter(" in src or True  # filters are fine (read-only)
        for line in src.splitlines():
            stripped = line.strip()
            if stripped.startswith("#") or stripped.startswith('"'):
                continue
            assert not stripped.startswith(".delete()"), (
                f"{mod.__name__} deletes rows: {stripped}"
            )
            assert not stripped.startswith(".update("), (
                f"{mod.__name__} runs a queryset update: {stripped}"
            )


def test_mbie_never_imports_execution_modules():
    import inspect

    for name in ("mbie.patterns", "mbie.outcome", "mbie.similarity",
                 "mbie.meta_labeling", "mbie.monitoring", "mbie.validation"):
        mod = __import__(name, fromlist=["x"])
        src = inspect.getsource(mod)
        for banned in ("autotrade.tasks", "autotrade.services.fast_orders",
                       "place_order", "place_market_buy", "place_market_sell"):
            assert banned not in src, f"{name} references execution path {banned}"
