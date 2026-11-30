"""
Automated learning loop: candidates → counterfactual replay → validation →
shadow → monitoring (cai.candidates / cai.replay / cai.learning).

Fixture: CE trades lose and PE trades win on a falling underlying across
several sessions, so recurring CE-failure patterns exist and the entry-time
cohort ``trade_direction=CE`` is the deterministic exclusion candidate.

No broker, provider or network is contacted.
"""
import copy
import datetime
import json
import os
import random
import subprocess
import sys
from unittest.mock import patch

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from tests.test_cai_phase2c_history import DAY_A, DAY_B, DAY_C, _trade, _user

pytestmark = [pytest.mark.django_db]

DAY_D = datetime.date(2026, 9, 10)
DAY_E = datetime.date(2026, 9, 11)
RISING = [(9, 20, 24000.0), (12, 0, 24100.0), (14, 25, 24100.0)]
FORBIDDEN_CHANGE_KEYS = {"sl", "stop_loss", "target", "target1", "target2", "lots", "quantity",
                         "position_size", "threshold", "confidence", "risk", "vix_cap"}


def _session(user, day, n_ce=2, n_pe=1, tag="", ce_pnl=-100.0, pe_pnl=500.0, points=None):
    for i in range(n_ce):
        _trade(user, day, f"C{tag}{day.day}{i}", points=points or [(9, 20, 24000.0), (12, 0, 23900.0), (14, 25, 23900.0)],
               net_pnl=ce_pnl, gross_pnl=ce_pnl, pnl_pct=-10.0 if ce_pnl < 0 else 20.0,
               exit_price=90.0 if ce_pnl < 0 else 120.0)
    for i in range(n_pe):
        _trade(user, day, f"P{tag}{day.day}{i}", trade_type="PE",
               points=points or [(9, 20, 24000.0), (12, 0, 23900.0), (14, 25, 23900.0)],
               net_pnl=pe_pnl, gross_pnl=pe_pnl, pnl_pct=40.0 if pe_pnl > 0 else -10.0,
               exit_price=140.0 if pe_pnl > 0 else 90.0)


def _seed(days=(DAY_A, DAY_B, DAY_C)):
    user = _user()
    for d in days:
        _session(user, d)
    return user


def _loaded(end=DAY_C, days=3):
    from cai.episode import load_historical_episodes

    return load_historical_episodes("NIFTY", end, days)


def _generate(loaded):
    from cai.candidates import generate_candidates
    from cai.episode import historical_pattern_bundle_from

    return generate_candidates(historical_pattern_bundle_from(loaded), loaded["population"], "NIFTY")


def _ce_exclusion(cands):
    found = [c for c in cands if (c.get("proposed_change") or {}).get("exclude") ==
             {"dimension": "trade_direction", "value": "CE"}]
    assert len(found) == 1, [c["proposed_change"] for c in cands]
    return found[0]


def _dumps(o):
    return json.dumps(o, sort_keys=True, default=str)


@pytest.fixture
def no_broker():
    with patch("autotrade.services.broker_adapter.get_broker_adapter",
               side_effect=AssertionError("broker adapter requested")) as m:
        yield m


# ── candidates ────────────────────────────────────────────────────────────

def test_candidates_are_deterministic_and_order_independent():
    _seed()
    loaded = _loaded()
    first, second = _generate(loaded), _generate(loaded)
    assert _dumps(first) == _dumps(second)
    shuffled = dict(loaded)
    pop = list(loaded["population"])
    random.Random(3).shuffle(pop)
    shuffled["population"] = pop
    assert _dumps(_generate(shuffled)) == _dumps(first)
    assert all(c["candidate_id"].startswith("CAND-") and len(c["candidate_id"]) == 17 for c in first)


def test_candidates_never_invent_parameters():
    from cai.candidates import ENTRY_DIMENSIONS

    _seed()
    for c in _generate(_loaded()):
        change = c["proposed_change"]
        if change is None:
            assert c["correction_class"] == "RESEARCH_CANDIDATE" and c["replayable"] is False
            continue
        assert change["kind"] == "ENTRY_FILTER" and change["entry_time_knowable"] is True
        assert change["exclude"]["dimension"] in ENTRY_DIMENSIONS
        assert not (FORBIDDEN_CHANGE_KEYS & set(json.dumps(change).replace('"', " ").split()))


def test_exclusion_only_for_cohort_shared_by_all_supporting_and_not_whole_population():
    _seed()
    cands = _generate(_loaded())
    ce = _ce_exclusion(cands)
    assert ce["replayable"] and ce["canonical_equivalent"] is None
    # channel / entry hour are identical for EVERY trade → excluding them = "trade nothing".
    dims = {c["proposed_change"]["exclude"]["dimension"] for c in cands if c["proposed_change"]}
    assert "channel" not in dims and "entry_hour" not in dims


def test_same_exclusion_from_several_patterns_is_one_candidate():
    _seed()
    ce = _ce_exclusion(_generate(_loaded()))
    assert len(ce["source_patterns"]) >= 2
    ids = [p["pattern_id"] for p in ce["source_patterns"]]
    assert ids == sorted(ids)


def test_missing_evidence_produces_no_candidate():
    user = _user()
    for d in (DAY_A, DAY_B):
        _trade(user, d, f"X{d.day}", seed_state=False)  # no market state at all
    from cai.episode import historical_pattern_bundle_from

    loaded = _loaded(end=DAY_B, days=2)
    bundle = historical_pattern_bundle_from(loaded)
    assert all(p["episode_count"] == 0 for p in bundle["patterns"])
    assert any(p["unknown_count"] == 2 for p in bundle["patterns"])  # UNKNOWN, not failure
    assert _generate(loaded) == []


def test_data_quality_patterns_yield_research_only():
    from cai.candidates import generate_candidates
    from cai.patterns import extract_failure_patterns

    def ep(i, side):
        return {"episode_id": f"EP-{i:012x}",
                "identity": {"trade_direction": side, "channel": "autotrade", "t_executed": "09:25"},
                "expectation": {}, "actual": {},
                "mfe_mae": {"diagnostics": [{"code": "DATA_INSUFFICIENT"}] if side == "CE" else []}}

    eps = [ep(1, "CE"), ep(2, "CE"), ep(3, "PE")]
    bundle = extract_failure_patterns(eps, index="NIFTY", default_session="2026-09-07")
    dq = [p for p in bundle["patterns"] if p["pattern_type"] == "REPEATED_DATA_QUALITY_DEFECT"]
    assert dq and dq[0]["recurring"]
    cands = [c for c in generate_candidates(bundle, eps, "NIFTY")
             if c["source_pattern_type"] == "REPEATED_DATA_QUALITY_DEFECT"
             or any(p["pattern_type"] == "REPEATED_DATA_QUALITY_DEFECT"
                    for p in c.get("source_patterns") or [])]
    assert [c["correction_type"] for c in cands] == ["INVESTIGATE_DATA_QUALITY"]
    assert cands[0]["replayable"] is False and cands[0]["proposed_change"] is None


def test_candidate_payload_privacy():
    user = _seed()
    blob = _dumps(_generate(_loaded()))
    from mbie.trade_memory.models import TradeMemory

    for tm in TradeMemory.objects.all():
        assert tm.trade_id not in blob
    for secret in (user.username, "424242", "source_trade_pk", "instrument_token", '"tm_id"',
                   '"signal_id"'):
        assert secret not in blob


# ── replay ──────────────────────────────────────────────────────────────

def test_replay_avoided_trades_carry_no_invented_pnl():
    from cai.replay import replay_rows

    _seed()
    loaded = _loaded()
    ce = _ce_exclusion(_generate(loaded))
    rows = replay_rows(ce, loaded["population"], loaded["session_dates"])
    assert len(rows) == 9
    for r in rows:
        assert r["episode_ref"].startswith("EP-")
        cf = r["counterfactual"]
        if cf["avoided_trade"]:
            assert cf["outcome"] == "NOT_TRADED" and cf["net_pnl"] is None
            assert cf["original_outcome"] == r["actual"]["outcome"]
            assert cf["original_pnl"] == r["actual"]["net_pnl"]
            assert cf["exclusion_reason"] == "trade_direction=CE"
            assert r["delta"]["net_pnl"] is None
        else:
            assert {k: v for k, v in cf.items() if k != "avoided_trade"} == r["actual"]
            assert r["delta"]["net_pnl"] == 0.0
    assert [r["session"] for r in rows] == sorted(r["session"] for r in rows)


def test_cohorts_partition_baseline_and_baseline_is_candidate_independent():
    from cai.replay import cohorts, metrics, replay_rows

    _seed()
    loaded = _loaded()
    cands = [c for c in _generate(loaded) if c["replayable"]]
    baselines = set()
    for cand in cands:
        rows = replay_rows(cand, loaded["population"], loaded["session_dates"])
        c = cohorts(rows)
        base = c["baseline_metrics"]
        assert c["retained_count"] + c["excluded_count"] == base["total_trades"] == 9
        assert c["retained_fraction"] + c["excluded_fraction"] == pytest.approx(1.0)
        assert base == metrics([r["actual"] for r in rows])
        # Excluded cohort P&L is the ORIGINAL recorded P&L, not an invented one.
        assert c["excluded_metrics"]["net_pnl_total"] == round(sum(
            r["actual"]["net_pnl"] for r in rows if r["counterfactual"]["avoided_trade"]), 2)
        baselines.add(_dumps(base))
    assert len(baselines) == 1
    ce = cohorts(replay_rows(_ce_exclusion(cands), loaded["population"], loaded["session_dates"]))
    assert (ce["retained_metrics"]["total_trades"], ce["retained_metrics"]["wins"]) == (3, 3)
    assert (ce["excluded_metrics"]["total_trades"], ce["excluded_metrics"]["losses"]) == (6, 6)


def test_replay_never_mutates_history_and_issues_no_queries(no_broker):
    from cai.replay import validate_candidate
    from mbie.trade_memory.models import TradeMemory

    _seed()
    loaded = _loaded()
    ce = _ce_exclusion(_generate(loaded))
    snapshot = copy.deepcopy(loaded["population"])
    tm_before = list(TradeMemory.objects.order_by("pk").values())
    with CaptureQueriesContext(connection) as q:
        res = validate_candidate(ce, loaded["population"], loaded["session_dates"],
                                 discovery_cutoff=str(DAY_A))
    assert len(q) == 0 and res["rows_total"] == 6
    assert loaded["population"] == snapshot
    assert list(TradeMemory.objects.order_by("pk").values()) == tm_before
    no_broker.assert_not_called()


def test_exclusion_reads_only_entry_time_fields():
    from cai.replay import _excluded

    _seed()
    loaded = _loaded()
    ce = _ce_exclusion(_generate(loaded))
    for ep in loaded["population"]:
        before = _excluded(ce, ep)
        future_rewritten = copy.deepcopy(ep)
        for key in ("actual", "mfe_mae", "first_divergence", "decision_quality",
                    "root_cause_candidates", "timeline", "expected_vs_actual", "news_trap"):
            future_rewritten[key] = {"rewritten": True}
        future_rewritten["identity"]["t_closed"] = "15:29"
        assert _excluded(ce, future_rewritten) == before


# ── filter validation contract ──────────────────────────────────────────────

def test_candidates_are_classified_by_type():
    from cai.replay import MODE_FILTER, MODE_ORDINARY, validation_mode

    _seed()
    for c in _generate(_loaded()):
        expected = MODE_FILTER if c["correction_type"] == "ENTRY_COHORT_EXCLUSION" else MODE_ORDINARY
        assert c["validation_mode"] == expected == validation_mode(c)


def test_ordinary_contract_is_unchanged():
    import inspect

    from cai import validation

    base = {"total_trades": 14, "accuracy_pct": 71.4, "avg_pnl_pct": 25.7, "data_quality": "x"}
    fewer_but_better = {"total_trades": 10, "accuracy_pct": 100.0, "avg_pnl_pct": 40.0, "data_quality": "x"}
    assert validation._deterministic_verdict(base, fewer_but_better) == "REJECTED"
    assert "v_trades >= b_trades" in inspect.getsource(validation._deterministic_verdict)
    # The same numbers ARE supported under the filter contract (excluded cohort present).
    assert validation.filter_verdict(base, fewer_but_better, {"total_trades": 4})[0] == "VALIDATED"


def test_filter_verdict_reuses_existing_clauses(settings):
    from cai.validation import filter_verdict

    settings.CAI_VALIDATION_MIN_TRADES = 10
    b = {"total_trades": 14, "accuracy_pct": 70.0, "avg_pnl_pct": 20.0, "data_quality": "t"}
    r = {"total_trades": 10, "accuracy_pct": 80.0, "avg_pnl_pct": 30.0, "data_quality": "t"}
    e = {"total_trades": 4}
    assert filter_verdict(b, r, e) == ("VALIDATED", "SUPPORTED")
    assert filter_verdict(b, r, {"total_trades": 0})[1].endswith("FILTER_EXCLUDED_NOTHING")
    assert filter_verdict(b, {**r, "total_trades": 9}, e)[1].endswith(
        "RETAINED_BELOW_CAI_VALIDATION_MIN_TRADES")
    assert filter_verdict(b, {**r, "data_quality": "other"}, e)[1].endswith("DATA_TIER_MISMATCH")
    assert filter_verdict(b, {**r, "avg_pnl_pct": None}, e)[1].endswith("METRIC_UNAVAILABLE")
    assert filter_verdict(b, {**r, "avg_pnl_pct": 20.0}, e) == ("REJECTED", "REJECTED_BY_EXISTING_RULE")
    assert filter_verdict(b, {**r, "accuracy_pct": 69.9}, e) == ("REJECTED", "REJECTED_BY_EXISTING_RULE")


def test_non_replayable_candidate_is_inconclusive():
    from cai.replay import validate_candidate

    _seed()
    loaded = _loaded()
    research = next(c for c in _generate(loaded) if not c["replayable"])
    res = validate_candidate(research, loaded["population"], loaded["session_dates"])
    assert (res["verdict"], res["reason"]) == ("INCONCLUSIVE", "NOT_REPLAYABLE")


# ── lifecycle / automation (walk-forward, no forced verdicts) ──────────────

DAY_F = datetime.date(2026, 9, 14)
DAY_G = datetime.date(2026, 9, 15)
WINDOW = 15


def _cycle(end, days=WINDOW):
    from cai.learning import run_learning_cycle

    return run_learning_cycle("NIFTY", end_date=end, days=days)


def _record(cid):
    from cai.learning import find_candidate

    return find_candidate(cid)[1]


def _all():
    from cai.learning import all_candidates

    return all_candidates()


def _walk_forward_validated(settings):
    """Discover on A–C; later sessions D–E confirm the CE exclusion out of sample."""
    settings.CAI_ENABLED = True
    user = _seed()
    _cycle(DAY_C)
    _session(user, DAY_D, n_ce=2, n_pe=5)
    _session(user, DAY_E, n_ce=2, n_pe=5)
    _cycle(DAY_E)
    return user, _ce_exclusion(_all())


def test_cycle_is_idempotent_and_retry_safe(settings, no_broker):
    from cai.models import ActionItem, AIFinding
    from cai.tasks import learning_cycle

    settings.CAI_ENABLED = True
    _seed()
    first = _cycle(DAY_C)[0]
    assert first["status"] == "OK" and first["discovered"]
    items = list(ActionItem.objects.order_by("id").values("id", "proposal", "status", "verdict"))
    again = learning_cycle(index="NIFTY", end_date=str(DAY_C), days=WINDOW)
    assert again[0]["discovered"] == [] and again[0]["transitions"] == []
    assert list(ActionItem.objects.order_by("id").values("id", "proposal", "status", "verdict")) == items
    assert AIFinding.objects.filter(title__startswith="[learning-ledger]").count() == 1
    no_broker.assert_not_called()


def test_discovery_cycle_cannot_validate_on_its_own_episodes(settings):
    settings.CAI_ENABLED = True
    _seed()
    _cycle(DAY_C)
    ce = _ce_exclusion(_all())
    assert ce["discovery"]["cutoff_session"] == str(DAY_C)
    assert ce["status"] == "INCONCLUSIVE"
    assert ce["validation"]["result_code"] == "INSUFFICIENT_EVIDENCE:FILTER_EXCLUDED_NOTHING"
    assert ce["validation"]["rows_total"] == 0
    assert [h["to"] for h in ce["history"]] == ["DISCOVERED", "FILTER_VALIDATING", "INCONCLUSIVE"]


def test_filter_validates_walk_forward_despite_smaller_sample_and_enters_shadow(settings, no_broker):
    from cai.validation import _deterministic_verdict

    _user_, ce = _walk_forward_validated(settings)
    val = ce["validation"]
    assert val["run_method"] == "WALK_FORWARD" and val["validation_mode"] == "FILTER"
    assert val["verdict"] == "VALIDATED" and val["result_code"] == "SUPPORTED"
    assert val["validation_window"]["sessions"] == [str(DAY_D), str(DAY_E)]
    assert (val["baseline_metrics"]["total_trades"], val["retained_count"], val["excluded_count"]) == (14, 10, 4)
    # Fewer trades would be REJECTED by the ordinary contract — not by the filter one.
    assert _deterministic_verdict(val["baseline_metrics"], val["retained_metrics"]) == "REJECTED"
    # Temporal separation: nothing that defined the candidate is used to validate it.
    assert not set(ce["discovery"]["supporting_episode_refs"]) & {r["episode_ref"] for r in val["rows"]}
    assert all(r["session"] > ce["discovery"]["cutoff_session"] for r in val["rows"])
    assert ce["status"] == "SHADOW" and ce["shadow"]["started_session"] == str(DAY_E)
    assert [h["to"] for h in ce["history"]][-3:] == ["FILTER_VALIDATING", "VALIDATED", "SHADOW"]
    assert ce["promotion"]["status"] == "PROMOTION_POLICY_NOT_DEFINED"
    no_broker.assert_not_called()


def test_retained_below_min_trades_is_insufficient_evidence(settings):
    settings.CAI_ENABLED = True
    user = _seed()
    _cycle(DAY_C)
    _session(user, DAY_D, n_ce=2, n_pe=5)
    _cycle(DAY_D)
    ce = _record(_ce_exclusion(_all())["candidate_id"])
    assert ce["status"] == "INCONCLUSIVE"
    assert ce["validation"]["result_code"] == \
        "INSUFFICIENT_EVIDENCE:RETAINED_BELOW_CAI_VALIDATION_MIN_TRADES"


def test_filter_rejected_when_retained_cohort_is_worse(settings):
    settings.CAI_ENABLED = True
    user = _seed()
    _cycle(DAY_C)
    for d in (DAY_D, DAY_E):  # later: kept PE trades lose, excluded CE trades win
        _session(user, d, n_ce=2, n_pe=5, ce_pnl=300.0, pe_pnl=-200.0, points=RISING)
    _cycle(DAY_E)
    ce = _record(_ce_exclusion(_all())["candidate_id"])
    assert ce["status"] == "REJECTED"
    assert ce["validation"]["result_code"] == "REJECTED_BY_EXISTING_RULE"


def test_shadow_monitoring_and_regression_on_later_trades(settings, no_broker):
    user, ce = _walk_forward_validated(settings)
    _cycle(DAY_E)
    assert _record(ce["candidate_id"])["monitoring"]["forward_episodes"] == 0
    for d in (DAY_F, DAY_G):
        _session(user, d, n_ce=2, n_pe=5, ce_pnl=300.0, pe_pnl=-200.0, points=RISING)
    _cycle(DAY_G)
    rec = _record(ce["candidate_id"])
    mon = rec["monitoring"]
    assert rec["status"] == "MONITORING" and rec["history"][-1]["to"] == "MONITORING"
    assert mon["since_session"] == str(DAY_E) and mon["forward_episodes"] == 14
    assert (mon["retained_count"], mon["excluded_count"]) == (10, 4)
    assert mon["verdict"] == "REGRESSION"
    assert "EXCLUDED_COHORT_OUTPERFORMED_RETAINED" in mon["flags"]
    # Excluded trades remain evidence with their real results.
    assert mon["excluded_metrics"]["wins"] == 4
    no_broker.assert_not_called()


def test_shadow_improvement_observed(settings):
    user, ce = _walk_forward_validated(settings)
    for d in (DAY_F, DAY_G):
        _session(user, d, n_ce=2, n_pe=5)
    _cycle(DAY_G)
    assert _record(ce["candidate_id"])["monitoring"]["verdict"] == "IMPROVEMENT_OBSERVED"


def test_controlled_operations_follow_existing_contracts(settings):
    from cai.learning import request_promotion, start_shadow, stop_shadow
    from cai.models import ValidationRequest

    settings.CAI_ENABLED = True
    _seed()
    _cycle(DAY_C)
    pending = _ce_exclusion(_all())
    assert start_shadow(pending["candidate_id"])["ok"] is False  # not VALIDATED
    assert request_promotion(pending["candidate_id"])["ok"] is False


def test_stop_shadow_and_promotion_without_canonical_knob(settings):
    from cai.learning import request_promotion, stop_shadow
    from cai.models import ValidationRequest

    _user_, ce = _walk_forward_validated(settings)
    assert stop_shadow(ce["candidate_id"])["candidate"]["status"] == "SHADOW_STOPPED"
    out = request_promotion(ce["candidate_id"])
    assert out["ok"] is False and out["promotion"]["status"] == "PROMOTION_POLICY_NOT_DEFINED"
    assert ValidationRequest.objects.count() == 0


def test_promotion_request_enters_human_gated_bridge_only(settings):
    from cai.learning import find_candidate, request_promotion
    from cai.models import ValidationRequest

    settings.CAI_ENABLED = True
    user = _user()
    for d in (DAY_A, DAY_B, DAY_C):  # PE trades lose on a rising path; CE trades win
        _session(user, d, ce_pnl=300.0, pe_pnl=-200.0, points=RISING, n_ce=1, n_pe=2)
    _cycle(DAY_C)
    for d in (DAY_D, DAY_E):
        _session(user, d, ce_pnl=300.0, pe_pnl=-200.0, points=RISING, n_ce=5, n_pe=2)
    _cycle(DAY_E)
    pe = [c for c in _all() if (c.get("proposed_change") or {}).get("exclude") ==
          {"dimension": "trade_direction", "value": "PE"}]
    assert pe and pe[0]["canonical_equivalent"] == {"ce_only": True}
    assert pe[0]["status"] == "SHADOW" and pe[0]["validation"]["verdict"] == "VALIDATED"
    out = request_promotion(pe[0]["candidate_id"], actor="human:ops")
    assert out["ok"] is True
    vr = ValidationRequest.objects.get(request_id=out["promotion"]["validation_request"])
    assert vr.status == "PENDING" and vr.variant_params == {"ce_only": True}
    again = request_promotion(pe[0]["candidate_id"], actor="human:ops")
    assert again["promotion"]["validation_request"] == vr.request_id
    assert ValidationRequest.objects.count() == 1
    assert find_candidate(pe[0]["candidate_id"])[0].requires_human is False


def test_empty_trade_memory_reports_no_data_and_writes_nothing(settings):
    from cai.learning import run_learning_cycle
    from cai.models import ActionItem, AIFinding

    settings.CAI_ENABLED = True
    reports = run_learning_cycle("ALL", end_date=DAY_C, days=WINDOW)
    assert [r["status"] for r in reports] == ["NO_DATA"] * 3
    assert all(r["candidates"] == 0 and r["discovered"] == [] for r in reports)
    assert AIFinding.objects.count() == 0 and ActionItem.objects.count() == 0


def test_cycle_does_not_mutate_trade_memory_or_market_state(settings, no_broker):
    from mbie.models import HistoricalMarketState
    from mbie.trade_memory.models import TradeMemory

    settings.CAI_ENABLED = True
    _seed()
    tm = list(TradeMemory.objects.order_by("pk").values())
    hms = list(HistoricalMarketState.objects.order_by("pk").values())
    _cycle(DAY_C)
    _cycle(DAY_C)
    assert list(TradeMemory.objects.order_by("pk").values()) == tm
    assert list(HistoricalMarketState.objects.order_by("pk").values()) == hms


def test_cycle_disabled_when_cai_disabled(settings):
    from cai.learning import run_learning_cycle

    settings.CAI_ENABLED = False
    _seed()
    assert run_learning_cycle("NIFTY", end_date=DAY_C) == []


def test_cycle_overhead_does_not_scale_with_episode_count(settings):
    """Beyond the (unchanged) episode loader, the cycle costs the same for 3 or 9 trades/session."""
    from cai import episode as episode_module
    from cai.learning import run_index_cycle

    settings.CAI_ENABLED = True
    overheads = []
    for n_ce, n_pe, tag in ((2, 1, "s"), (6, 3, "L")):
        from cai.models import ActionItem, AIFinding
        from mbie.trade_memory.models import TradeMemory

        ActionItem.objects.all().delete()
        AIFinding.objects.all().delete()
        TradeMemory.objects.all().delete()
        user = _user(f"q{tag}")
        for d in (DAY_A, DAY_B, DAY_C):
            _session(user, d, n_ce=n_ce, n_pe=n_pe, tag=tag)
        real = episode_module.load_historical_episodes
        loader = {}

        def spy(*a, **k):
            with CaptureQueriesContext(connection) as lq:
                out = real(*a, **k)
            loader["n"] = len(lq)
            return out

        with patch.object(episode_module, "load_historical_episodes", spy):
            with CaptureQueriesContext(connection) as q:
                report = run_index_cycle("NIFTY", DAY_C, days=3)
        overheads.append((len(q) - loader["n"], report["candidates"]))
    assert overheads[0] == overheads[1], overheads


# ── determinism across hash seeds ─────────────────────────────────────────

def test_candidates_and_replay_identical_across_pythonhashseed(tmp_path):
    _seed()
    loaded = _loaded()
    payload = tmp_path / "loaded.json"
    payload.write_text(json.dumps({"population": loaded["population"],
                                   "session_dates": loaded["session_dates"],
                                   "start": str(loaded["start"]), "end": str(loaded["end"]),
                                   "days": loaded["days"], "sessions": [str(s) for s in loaded["sessions"]],
                                   "empty_sessions": loaded["empty_sessions"]}, default=str))
    script = (
        "import json,sys,os,random; os.environ.setdefault('DJANGO_SETTINGS_MODULE','trading_assistant.settings');"
        "import django; django.setup();"
        "from cai.episode import historical_pattern_bundle_from as hb;"
        "from cai.candidates import generate_candidates as g; from cai.replay import validate_candidate as v;"
        "d=json.load(open(sys.argv[1])); d['index']='NIFTY';"
        "c=g(hb(d), d['population'], 'NIFTY');"
        "out=[c]+[v(x, d['population'], d['session_dates'], discovery_cutoff='2026-09-07') for x in c];"
        "sys.stdout.write(json.dumps(out, sort_keys=True, default=str))"
    )
    outputs = set()
    for seed in ("0", "1", "12345", "99999"):
        env = dict(os.environ, PYTHONHASHSEED=seed)
        res = subprocess.run([sys.executable, "-c", script, str(payload)], env=env,
                             capture_output=True, text=True, cwd=os.getcwd(), check=True)
        outputs.add(res.stdout)
    assert len(outputs) == 1 and len(next(iter(outputs))) > 100


def test_walk_forward_cycle_retry_is_idempotent(settings):
    from cai.models import ActionItem

    _walk_forward_validated(settings)
    items = list(ActionItem.objects.order_by("id").values("id", "proposal", "status", "verdict"))
    again = _cycle(DAY_E)[0]
    assert again["discovered"] == [] and again["transitions"] == []
    assert list(ActionItem.objects.order_by("id").values("id", "proposal", "status", "verdict")) == items


def test_filter_validation_identical_for_shuffled_input(settings):
    from cai.replay import validate_candidate

    user = _seed()
    for d in (DAY_D, DAY_E):
        _session(user, d, n_ce=2, n_pe=5)
    loaded = _loaded(end=DAY_E, days=WINDOW)
    ce = _ce_exclusion(_generate(loaded))
    ref = validate_candidate(ce, loaded["population"], loaded["session_dates"], str(DAY_C))
    assert ref["verdict"] == "VALIDATED"
    for seed in (1, 2, 3):
        pop = list(loaded["population"])
        random.Random(seed).shuffle(pop)
        assert _dumps(validate_candidate(ce, pop, loaded["session_dates"], str(DAY_C))) == _dumps(ref)
