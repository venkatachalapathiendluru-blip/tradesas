"""
Phase 2C cross-session (historical) recurrence wiring.

``cai.episode.build_historical_pattern_bundle`` rebuilds each closed session
with the unchanged per-session ``build_episode_bundle`` and hands the combined
population to the unchanged ``cai.patterns.extract_failure_patterns`` with a
per-episode ``session_dates`` map.  ``cai.analytics.discover_recurring_patterns``
(Celery ``cai.discover_patterns``) reaches it via the opt-in
``episode_history=True``.

Asserted here: opt-in only, per-episode temporal isolation, UNKNOWN/stale/
synthetic preserved, deterministic + order-independent output, privacy,
zero incremental queries in the pattern pass, research-only findings, and no
LLM involvement.  No broker, provider or network is contacted.
"""
import datetime
import json
import os
import random
import subprocess
import sys

import pytest
import pytz
from django.db import connection
from django.test.utils import CaptureQueriesContext

pytestmark = [pytest.mark.django_db]

IST = pytz.timezone("Asia/Kolkata")
DAY_A = datetime.date(2026, 9, 7)
DAY_B = datetime.date(2026, 9, 8)
DAY_C = datetime.date(2026, 9, 9)
FALLING = [(9, 20, 24000.0), (12, 0, 23900.0), (14, 25, 23900.0)]
PTYPE = "REPEATED_NO_FAVORABLE_EXCURSION"


def _ts(day, hh, mm):
    return IST.localize(datetime.datetime(day.year, day.month, day.day, hh, mm))


def _state(day, hh, mm, spot, freshness="FRESH"):
    from mbie.models import HistoricalMarketState

    ts = _ts(day, hh, mm)
    cell = {"value": spot, "source": "test", "observed_at": None, "freshness": freshness,
            "is_synthetic": False, "detail": ""}
    HistoricalMarketState.objects.update_or_create(
        index="NIFTY", timestamp=ts,
        defaults={"state_json": {"identity": {"index": "NIFTY", "timestamp": ts.isoformat(),
                                              "trading_date": str(day)},
                                 "price": {"ltp": cell}}},
    )


def _user(name="hist_trader"):
    from django.contrib.auth.models import User

    return User.objects.create_user(name, password="x", is_staff=True)  # CAI is staff-only


def _trade(user, day, symbol, points=FALLING, *, seed_state=True, stale=False, **over):
    """One closed CE trade on ``day`` (+ its underlying path unless disabled)."""
    from mbie.trade_memory.services import create_trade_memory_from_execution

    if seed_state:
        for i, (hh, mm, spot) in enumerate(points):
            _state(day, hh, mm, spot, freshness="STALE" if (stale and i) else "FRESH")
    ts_exec = _ts(day, 9, 25)
    data = {
        "index": "NIFTY", "symbol": symbol, "trade_type": "CE", "action": "BUY",
        "quantity": 65, "lot_size": 65,
        "entry_price_requested": 100.0, "entry_price_actual": 100.0,
        "entry_qty_requested": 65, "sl_price_requested": 80.0,
        "target1_price_requested": 150.0,
        "timestamp_requested": ts_exec, "timestamp_executed": ts_exec,
        "order_type": "LIMIT", "product_type": "MIS", "validity": "DAY",
        "exchange": "NFO", "exchange_timestamp": ts_exec,
        "timestamp_closed": _ts(day, 14, 30),
        "entry_cost": 6500.0, "net_pnl": -100.0, "gross_pnl": -100.0,
        "exit_price_actual": 90.0, "exit_fill_verified": True, "exit_reason": "SL",
        "data_source": "UPSTOX", "is_synthetic": False, "data_quality": "FRESH",
        "provenance": "test_phase2c_history", "source_system": "autotrade",
        "source_trade_pk": 424242,
    }
    data.update(over)
    mem, created = create_trade_memory_from_execution(data, user)
    assert created
    return mem


def _history(end=DAY_C, days=3):
    from cai.episode import build_historical_pattern_bundle

    return build_historical_pattern_bundle("NIFTY", end, days)


def _pattern(bundle, ptype=PTYPE):
    found = {p["pattern_type"]: p for p in bundle["patterns"]}
    assert ptype in found
    return found[ptype]


def _capture_population(monkeypatch):
    """Spy on the pure engine call to capture the population it received."""
    import cai.patterns as patterns

    real = patterns.extract_failure_patterns
    seen = {}

    def spy(episodes, **kw):
        seen["episodes"] = list(episodes)
        seen["kw"] = dict(kw)
        return real(episodes, **kw)

    monkeypatch.setattr(patterns, "extract_failure_patterns", spy)
    return seen, real


def _dumps(obj):
    return json.dumps(obj, sort_keys=False, default=str)


# 5. single-session behaviour unchanged / opt-in only
def test_default_discover_path_never_builds_history(monkeypatch, settings):
    from cai import ai_service, analytics, episode

    settings.CAI_ENABLED = True
    monkeypatch.setattr(ai_service, "discover_pattern_bundle", lambda b: ({}, []))

    def boom(*a, **k):
        raise AssertionError("historical window built without opt-in")

    monkeypatch.setattr(episode, "build_historical_pattern_bundle", boom)
    assert analytics.discover_recurring_patterns(index="NIFTY", days=30) == []


def test_single_session_window_matches_per_session_patterns():
    from cai.episode import build_episode_bundle

    user = _user()
    _trade(user, DAY_A, "A0")
    _trade(user, DAY_A, "A1")
    single = build_episode_bundle(DAY_A, "NIFTY")["failure_patterns"]
    hist = _history(end=DAY_A, days=1)
    assert hist["patterns"] == single["patterns"]
    assert hist["counts"] == single["counts"]
    assert hist["window"]["sessions"] == [str(DAY_A)]


# 6 + 9. two sessions aggregate; the later session contributes to the aggregate
def test_two_sessions_aggregate_recurring_pattern():
    user = _user()
    _trade(user, DAY_A, "A0")
    one = _pattern(_history(end=DAY_A, days=1))
    assert one["episode_count"] == 1 and one["recurring"] is False

    _trade(user, DAY_B, "B0")
    hist = _history(end=DAY_B, days=2)
    two = _pattern(hist)
    assert two["episode_count"] == 2
    assert two["recurring"] is True
    assert two["first_seen"].startswith(str(DAY_A))
    assert two["last_seen"].startswith(str(DAY_B))
    assert hist["scope"] == "HISTORICAL_POST_SESSION"
    assert hist["window"]["session_count"] == 2
    assert "Only the aggregate counts span sessions" in hist["historical_temporal_boundary"]


# 7. three+ sessions — stable ordering
def test_three_sessions_stable_ordering():
    user = _user()
    for day, tag in ((DAY_C, "C"), (DAY_A, "A"), (DAY_B, "B")):
        _trade(user, day, f"{tag}0")
    first = _history()
    second = _history()
    assert _dumps(first) == _dumps(second)
    assert first["window"]["sessions"] == [str(DAY_A), str(DAY_B), str(DAY_C)]
    p = _pattern(first)
    assert p["episode_count"] == 3
    assert p["first_seen"].startswith(str(DAY_A)) and p["last_seen"].startswith(str(DAY_C))


# 8, 10, 11, 12. a later session never modifies an earlier episode
def test_later_session_does_not_modify_earlier_episode(monkeypatch):
    from cai import episode as episode_module

    user = _user()
    _trade(user, DAY_A, "A0")
    before = episode_module.build_episode_bundle(DAY_A, "NIFTY")["full_episode_population"]
    assert len(before) == 1
    before_ep = json.loads(_dumps(before[0]))

    # Day B: a very different path that WOULD change MFE/MAE if it leaked.
    _trade(user, DAY_B, "B0", points=[(9, 20, 24000.0), (12, 0, 24600.0), (14, 25, 23500.0)],
           net_pnl=500.0, exit_price=140.0)

    seen, _ = _capture_population(monkeypatch)
    _history(end=DAY_B, days=2)
    by_ref = {ep["episode_id"]: ep for ep in seen["episodes"]}
    after_ep = json.loads(_dumps(by_ref[before_ep["episode_id"]]))

    for key in ("mfe_mae", "first_divergence", "decision_quality",
                "root_cause_candidates", "actual", "expected"):
        assert after_ep.get(key) == before_ep.get(key), key
    assert after_ep == before_ep
    assert seen["kw"]["session_dates"][before_ep["episode_id"]] == str(DAY_A)


def test_each_session_is_built_only_from_its_own_rows(monkeypatch):
    from cai import episode as episode_module

    user = _user()
    _trade(user, DAY_A, "A0")
    _trade(user, DAY_B, "B0")
    _trade(user, DAY_B, "B1")
    calls = []
    real = episode_module.build_episode_bundle

    def spy(day, index, trade_memories=None, classifications=None):
        calls.append((day, sorted({tm.timestamp_closed.astimezone(IST).date()
                                   for tm in trade_memories})))
        return real(day, index, trade_memories=trade_memories, classifications=classifications)

    monkeypatch.setattr(episode_module, "build_episode_bundle", spy)
    episode_module.build_historical_pattern_bundle("NIFTY", DAY_B, 2)
    assert calls == [(DAY_A, [DAY_A]), (DAY_B, [DAY_B])]


# 13. missing evidence remains UNKNOWN
def test_missing_evidence_remains_unknown():
    user = _user()
    _trade(user, DAY_A, "A0")
    _trade(user, DAY_B, "B0", seed_state=False)  # no underlying state at all
    p = _pattern(_history(end=DAY_B, days=2))
    assert p["episode_count"] == 1
    assert p["unknown_count"] >= 1
    assert p["episode_population"] == 2


# 14. stale evidence remains explicitly marked
def test_stale_evidence_marked():
    user = _user()
    _trade(user, DAY_A, "A0", stale=True)
    _trade(user, DAY_B, "B0", stale=True)
    hist = _history(end=DAY_B, days=2)
    flagged = [p for p in hist["patterns"] if p["episode_count"] and p.get("stale_flag")]
    assert flagged, "stale observations must be surfaced on supported patterns"


# 15. synthetic evidence remains explicitly marked
def test_synthetic_evidence_marked():
    user = _user()
    _trade(user, DAY_A, "A0", is_synthetic=True)
    _trade(user, DAY_B, "B0", is_synthetic=True)
    hist = _history(end=DAY_B, days=2)
    flagged = [p for p in hist["patterns"] if p["episode_count"] and p.get("synthetic_flag")]
    assert flagged


# 16 + 18. deterministic and order-independent
def test_order_independent_serialised_output(monkeypatch):
    user = _user()
    for day in (DAY_A, DAY_B, DAY_C):
        _trade(user, day, f"S{day.day}a")
        _trade(user, day, f"S{day.day}b")
    seen, real = _capture_population(monkeypatch)
    hist = _history()
    baseline = _dumps(real(seen["episodes"], **seen["kw"]))
    assert _dumps({k: hist[k] for k in ("patterns", "counts")}) == _dumps(
        {k: json.loads(baseline)[k] for k in ("patterns", "counts")})
    rng = random.Random(7)
    for _ in range(5):
        shuffled = list(seen["episodes"])
        rng.shuffle(shuffled)
        assert _dumps(real(shuffled, **seen["kw"])) == baseline


# 17. PYTHONHASHSEED determinism of the cross-session pass
def test_pythonhashseed_determinism(monkeypatch, tmp_path):
    user = _user()
    for day in (DAY_A, DAY_B, DAY_C):
        _trade(user, day, f"H{day.day}")
    seen, _ = _capture_population(monkeypatch)
    _history()
    payload = tmp_path / "pop.json"
    payload.write_text(json.dumps({"episodes": seen["episodes"], "kw": seen["kw"]}, default=str))
    script = (
        "import json,sys; from cai.patterns import extract_failure_patterns as f; "
        "d=json.load(open(sys.argv[1])); "
        "sys.stdout.write(json.dumps(f(d['episodes'], **d['kw']), default=str))"
    )
    outputs = set()
    for seed in ("0", "1", "12345", "99999"):
        env = dict(os.environ, PYTHONHASHSEED=seed)
        res = subprocess.run([sys.executable, "-c", script, str(payload)], env=env,
                             capture_output=True, text=True, cwd=os.getcwd(), check=True)
        outputs.add(res.stdout)
    assert len(outputs) == 1


# 19. privacy
def test_privacy_no_identifiers_in_history_or_findings(monkeypatch, settings):
    from cai import ai_service, analytics
    from cai.models import AIFinding

    settings.CAI_ENABLED = True
    monkeypatch.setattr(ai_service, "discover_pattern_bundle", lambda b: ({}, []))
    user = _user("private_person_xyz")
    mems = [_trade(user, DAY_A, "PA", broker_order_id="BRK-SECRET-1"),
            _trade(user, DAY_B, "PB", broker_order_id="BRK-SECRET-2")]
    hist = _history(end=DAY_B, days=2)
    analytics.discover_recurring_patterns(index="NIFTY", days=2, episode_history=True,
                                          end_date=DAY_B)
    blobs = [_dumps(hist)] + [_dumps(f.evidence) + f.title + f.summary
                              for f in AIFinding.objects.all()]
    for blob in blobs:
        for secret in ("private_person_xyz", "BRK-SECRET", "424242", "source_trade_pk",
                       "instrument_token", "access_token", '"user_id"', '"username"'):
            assert secret not in blob, secret
        for tm in mems:
            assert str(tm.trade_id) not in blob
    assert "episodes" not in hist and "full_episode_population" not in hist


# 20. zero incremental queries in the pattern pass; loader stays per-session
def test_pattern_pass_adds_zero_queries_and_loader_is_additive(monkeypatch):
    from cai import episode as episode_module
    from cai.evidence import load_window_trade_memories

    user = _user()
    for day in (DAY_A, DAY_B, DAY_C):
        _trade(user, day, f"Q{day.day}a")
        _trade(user, day, f"Q{day.day}b")

    # Per-session cost with injected rows (what the history builder pays per day).
    groups = load_window_trade_memories(DAY_A, DAY_C, "NIFTY")
    per_session = 0
    for day in sorted(groups):
        with CaptureQueriesContext(connection) as q:
            episode_module.build_episode_bundle(day, "NIFTY", trade_memories=groups[day])
        per_session += len(q)

    seen, real = _capture_population(monkeypatch)
    with CaptureQueriesContext(connection) as total:
        _history()
    assert len(total) == 1 + per_session  # one windowed read + unchanged per-session cost

    with CaptureQueriesContext(connection) as q:
        real(seen["episodes"], **seen["kw"])
    assert len(q) == 0


# real entry point: opt-in history reaches the ledger as research-only findings
def test_entry_point_persists_historical_research_findings(monkeypatch, settings):
    from cai import ai_service, analytics
    from cai.models import AIFinding, ActionItem

    settings.CAI_ENABLED = True
    llm_calls = []
    monkeypatch.setattr(ai_service, "discover_pattern_bundle",
                        lambda b: (llm_calls.append(b) or ({}, [])))
    user = _user()
    _trade(user, DAY_A, "E0")
    _trade(user, DAY_B, "E1")

    created = analytics.discover_recurring_patterns(
        index="NIFTY", days=2, episode_history=True, end_date=str(DAY_B))
    assert created
    for f in created:
        assert "[history 2026-09-07..2026-09-08, 2 session(s)]" in f.title
        assert f.summary.startswith("Historical/post-session recurrence")
        assert f.provider == "rules" and f.model == "phase2c-history"
        assert f.proposal == {} and f.requires_production_change is False
        assert f.is_confidence_unspecified() is True
        assert f.evidence["scope"] == "HISTORICAL_POST_SESSION"
    types = set(ActionItem.objects.filter(finding__in=created).values_list("action_type", flat=True))
    assert types <= {"RESEARCH"}
    # The historical bundle never went to the LLM prompt.
    assert all("failure_patterns" not in b for b in llm_calls)

    # Idempotent re-run for the same window.
    again = analytics.discover_recurring_patterns(
        index="NIFTY", days=2, episode_history=True, end_date=str(DAY_B))
    assert again == []
    assert AIFinding.objects.filter(title__contains="[history").count() == len(created)


def test_celery_task_passes_history_window_through(monkeypatch):
    from cai import analytics, tasks

    seen = {}
    monkeypatch.setattr(analytics, "discover_recurring_patterns",
                        lambda **kw: seen.update(kw) or [])
    tasks.discover_patterns(index="NIFTY", days=30, episode_history=True, end_date="2026-09-09")
    assert seen == {"index": "NIFTY", "days": 30, "episode_history": True,
                    "end_date": "2026-09-09"}
    seen.clear()
    tasks.discover_patterns()
    assert seen["episode_history"] is False and seen["end_date"] is None


def test_invalid_window_rejected():
    from cai.episode import build_historical_pattern_bundle

    with pytest.raises(ValueError):
        build_historical_pattern_bundle("NIFTY", DAY_A, 0)
    with pytest.raises(TypeError):
        build_historical_pattern_bundle("NIFTY", "2026-09-07", 3)


# ── manual UI trigger (cai:run_audit) ───────────────────────────────────────

@pytest.fixture
def queued(monkeypatch, settings):
    from cai import tasks

    settings.CAI_ENABLED = True
    calls = {"audit": [], "history": []}

    class _R:
        id = "t-1"

    monkeypatch.setattr(tasks.run_session_audit, "delay",
                        lambda **kw: calls["audit"].append(kw) or _R())
    monkeypatch.setattr(tasks.discover_patterns, "delay",
                        lambda **kw: calls["history"].append(kw) or _R())
    return calls


def _post_audit(**data):
    from django.test import Client

    c = Client()
    c.force_login(_user("ui_user"))
    return c.post("/cai/run-audit/", data)


def test_run_audit_without_history_is_unchanged(queued):
    _post_audit(index="NIFTY", session_date=str(DAY_B))
    assert queued["audit"] == [{"session_date": str(DAY_B), "index": "NIFTY", "trigger": "MANUAL"}]
    assert queued["history"] == []


def test_run_audit_history_window_queues_bounded_recurrence(queued):
    _post_audit(index="NIFTY", session_date=str(DAY_B), history_days="14")
    assert len(queued["audit"]) == 1
    assert queued["history"] == [{"index": "NIFTY", "days": 14, "episode_history": True,
                                  "end_date": str(DAY_B)}]


@pytest.mark.parametrize("bad", ["0", "91", "abc", "-3"])
def test_run_audit_rejects_out_of_bounds_history(queued, bad):
    _post_audit(index="NIFTY", session_date=str(DAY_B), history_days=bad)
    assert queued["audit"] == [] and queued["history"] == []


def test_entry_point_lessons_are_deterministic_and_non_causal(monkeypatch, settings):
    from cai import ai_service, analytics

    settings.CAI_ENABLED = True
    monkeypatch.setattr(ai_service, "discover_pattern_bundle", lambda b: ({}, []))
    user = _user()
    for day in (DAY_A, DAY_B, DAY_C):
        _trade(user, day, f"L{day.day}")
    created = analytics.discover_recurring_patterns(index="NIFTY", days=3,
                                                    episode_history=True, end_date=DAY_C)
    by_type = {f.title.split(":")[0]: f for f in created}
    f = by_type[PTYPE]
    assert f.hypothesis.startswith("Observed in 3 closed episode(s)")
    assert f.is_recurring is True
    assert "3 of 3 closed episode(s)" in f.summary
    for banned in ("caused", "because of", "due to"):
        assert banned not in (f.summary + f.hypothesis).lower()
    assert f.evidence["historical_failure_patterns"]["window"]["sessions"] == [
        str(DAY_A), str(DAY_B), str(DAY_C)]
