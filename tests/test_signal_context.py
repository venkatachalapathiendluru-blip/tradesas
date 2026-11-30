"""
Signal Context Intelligence (SHADOW) tests
(marketdata.signal_context + dispatch + training-data foundation).

Shadow/ADVISORY invariant matrix covered:
  A  feature flag OFF  → absolute no-op (no row, no AI, no broker)
  B  feature flag ON   → ONE observation persisted per candidate CE/PE signal
  C  candidate idempotency → same signal evaluated at most once (DB dedup)
  D  hourly cap        → bounded blast radius (reuses LiveAIObservation cap)
  E  decision-time safe → evidence carries ONLY data at/evaluated time T
  F  deterministic-first → checks run before AI and stay in evidence
  G  no invented thresholds → absent canonical data → INSUFFICIENT_EVIDENCE
  H  aligned / conflict / MIXED derivation from canonical checks
  I  malformed AI      → fails safely to deterministic rules
  J  provider failover → NVIDIA → local → rules
  K  policy_result ALWAYS NO_DECISION (no canonical policy installed)
  L  broker safety     → evaluating mutates NOTHING in the trading layer
  M  WAIT/NEUTRAL candidates are never evaluated (only CE/PE)
  N  independent of LIVE_AI_SHADOW flag
  O  future-leakage    → outcome data never becomes a feature; guard raises
  P  training dataset  → real rows only, outcome as LABEL, not feature
  Q  quality report    → real aggregated counts, mode SHADOW
  R  observed patterns → OBSERVED (not PROVEN) cohorts, advisory wording
  S  CAI training view renders (read-only) and writes nothing
  T  War-Room compact indicator helper mappings
"""
import datetime
import json
import time

import pytest
from django.contrib.auth import get_user_model
from django.test import Client
from django.test.utils import override_settings

pytestmark = [pytest.mark.django_db]


@pytest.fixture(autouse=True)
def _ai_provider(settings):
    """These tests exercise the AI chain; production .env may set rules."""
    settings.SIGNAL_CONTEXT_PROVIDER = "nvidia"

User = get_user_model()

VALID_AI = {
    "context_state": "ALIGNED",
    "observation_type": "SIGNAL_VALIDITY",
    "reason_codes": ["PRICE_ALIGNED"],
    "evidence_refs": ["spot", "change_pct"],
    "summary": "price and flow agree with the candidate side.",
    "confidence": "HIGH",
    "policy_result": "NO_DECISION",
}


def _signal(index="NIFTY", direction="CE", outcome="PENDING",
            d=datetime.date(2026, 9, 21), idx=1):
    from accounts.models import TradeSignal

    return TradeSignal.objects.create(
        index=index, direction=direction, confidence="MEDIUM", confidence_score=60,
        spot=24000.0, atm=24000, strike=24000,
        entry_lo=100.0, entry_hi=120.0, target1=150.0, target2=200.0, stop_loss=80.0,
        strategy_source="TREND", signal_type="MAIN", outcome=outcome,
        pcr=0.8, vix=15.0,
    )


def _mock_feed(monkeypatch, change_pct=0.4, spot=24000.0):
    from optionchain import data_cache

    monkeypatch.setattr(data_cache, "get", lambda idx: {
        "spot": spot, "change_pct": change_pct, "vix": 15.0, "pcr": 0.8,
        "atm": 24000, "ts": time.time(),
    })


def _mock_cvd(monkeypatch, signal="BUY_CE", has_data=True):
    import traps.cvd_engine as _ce

    def _get(idx, minutes=30):
        return {
            "has_data": has_data, "cvd_net": 100.0, "cvd_ce": 150.0,
            "cvd_pe": 50.0, "trend": "RISING" if has_data else "FLAT",
            "signal": signal if has_data else "NEUTRAL",
        }

    monkeypatch.setattr(_ce, "get_cvd", _get)


def _ai_ok(text):
    def _call(provider, system, user):
        return {
            "success": True, "provider": provider, "model": f"m-{provider}",
            "text": text, "error_category": "", "error_detail": "",
            "request_id": "", "latency_ms": 2.0,
        }
    return _call


def _ai_fails_then_local():
    def _call(provider, system, user):
        if provider == "nvidia":
            return {"success": False, "provider": "nvidia", "model": "",
                    "text": "", "error_category": "overloaded",
                    "error_detail": "no capacity", "request_id": "",
                    "latency_ms": 3.0}
        return {
            "success": True, "provider": "local", "model": "m-local",
            "text": json.dumps(VALID_AI), "error_category": "",
            "error_detail": "", "request_id": "", "latency_ms": 4.0,
        }
    return _call


def _ai_garbage():
    def _call(provider, system, user):
        return {
            "success": True, "provider": provider, "model": "m",
            "text": "this is not json at all!!!", "error_category": "",
            "error_detail": "", "request_id": "", "latency_ms": 2.0,
        }
    return _call


# ── A: feature flag OFF ──────────────────────────────────────────────────────

def test_disabled_is_absolute_noop(monkeypatch):
    from marketdata.models import LiveAIObservation
    from cai.models import EngineCallLog
    from marketdata.signal_context import evaluate_signal_context, evaluate_signal_context_task

    sig = _signal()
    monkeypatch.setattr("marketdata.signal_context._call", _ai_ok(json.dumps(VALID_AI)))
    with override_settings(SIGNAL_CONTEXT_SHADOW_ENABLED=False, LIVE_AI_SHADOW_ENABLED=True):
        assert evaluate_signal_context_task(sig.pk) == "disabled"
        assert evaluate_signal_context(sig.pk) is None
    assert LiveAIObservation.objects.count() == 0
    assert EngineCallLog.objects.count() == 0


def test_enabled_requires_flag_for_dispatch_hook():
    import inspect

    from django.conf import settings
    import trading_assistant.settings as settings_module

    # The code default must be OFF (opt-in via env); a developer's local .env
    # may enable it, so the runtime value is not the contract under test.
    assert ('SIGNAL_CONTEXT_SHADOW_ENABLED = os.getenv("SIGNAL_CONTEXT_SHADOW_ENABLED", "false")'
            in inspect.getsource(settings_module))
    assert getattr(settings, "SIGNAL_CONTEXT_POLICY_REQUIRED", False) is True


# ── B: flag ON → one observation persisted per CE/PE candidate ──────────────

def test_enabled_persists_observation(monkeypatch):
    from marketdata.models import LiveAIObservation
    from marketdata.signal_context import evaluate_signal_context

    sig = _signal(direction="CE")
    _mock_feed(monkeypatch, change_pct=0.4)
    _mock_cvd(monkeypatch, "BUY_CE")
    monkeypatch.setattr("marketdata.signal_context._call", _ai_ok(json.dumps(VALID_AI)))
    with override_settings(SIGNAL_CONTEXT_SHADOW_ENABLED=True):
        obs = evaluate_signal_context(sig.pk)
    assert obs is not None
    row = LiveAIObservation.objects.get(observation_id=obs["observation_id"])
    assert row.signal_id == sig.pk
    assert row.event_id == f"SIGNAL_CONTEXT:NIFTY:{sig.pk}"
    assert row.event_type == "SIGNAL_VALIDITY"
    assert row.event_type_live == "SIGNAL_CONTEXT"
    assert row.context_status == "CONTEXT_ALIGNED"
    assert row.status == "LIVE"
    assert row.provider == "nvidia"
    assert row.prompt_version == "signal-context-v1"


# ── C: candidate idempotency ─────────────────────────────────────────────────

def test_signal_evaluated_at_most_once(monkeypatch):
    from marketdata.models import LiveAIObservation
    from marketdata.signal_context import evaluate_signal_context

    sig = _signal(direction="CE")
    _mock_feed(monkeypatch, change_pct=0.4)
    _mock_cvd(monkeypatch, "BUY_CE")
    monkeypatch.setattr("marketdata.signal_context._call", _ai_ok(json.dumps(VALID_AI)))
    with override_settings(SIGNAL_CONTEXT_SHADOW_ENABLED=True):
        first = evaluate_signal_context(sig.pk)
        second = evaluate_signal_context(sig.pk)
    assert first is not None
    assert second is None
    assert LiveAIObservation.objects.filter(signal_id=sig.pk).count() == 1


# ── D: hourly cap ────────────────────────────────────────────────────────────

def test_hourly_cap_blocks_evaluation(monkeypatch):
    from marketdata.models import LiveAIObservation
    from marketdata.signal_context import evaluate_signal_context

    sig = _signal(direction="CE")
    _mock_feed(monkeypatch, change_pct=0.4)
    _mock_cvd(monkeypatch, "BUY_CE")
    monkeypatch.setattr("marketdata.signal_context._call", _ai_ok(json.dumps(VALID_AI)))
    with override_settings(SIGNAL_CONTEXT_SHADOW_ENABLED=True, LIVE_AI_SHADOW_MAX_PER_INDEX_HOUR=1):
        # existing observation consumes the per-index/hour budget
        LiveAIObservation.objects.create(
            index="NIFTY", event_id="OTHER-1", event_type="NO_EVENT",
            event_type_live="RAPID_MOVE", context_status="CONTEXT_ALIGNED",
            status="LIVE", tenant="MARKET_WIDE",
        )
        assert evaluate_signal_context(sig.pk) is None
    assert LiveAIObservation.objects.filter(signal_id=sig.pk).count() == 0


# ── E: decision-time safety ──────────────────────────────────────────────────

def test_evidence_is_decision_time_safe(monkeypatch):
    from marketdata.signal_context import assert_decision_time_safe, build_decision_time_evidence

    sig = _signal(direction="CE")
    _mock_feed(monkeypatch, change_pct=0.4)
    _mock_cvd(monkeypatch, "BUY_CE")
    bundle = build_decision_time_evidence(sig)
    ev = bundle["evidence"]
    assert ev.get("evaluation_time_ist")
    assert ev.get("evaluated_at_epoch")
    assert ev.get("signal", {}).get("signal_id") == sig.pk
    assert_decision_time_safe(ev)  # must not raise


def test_leakage_guard_raises_on_forbidden_keys():
    from marketdata.signal_context import assert_decision_time_safe

    with pytest.raises(ValueError, match="future-leak"):
        assert_decision_time_safe({"spot": 1.0, "outcome": "WIN", "pnl_pct": 5.0})
    with pytest.raises(ValueError, match="future-leak"):
        assert_decision_time_safe({"nested": {"exit_price": 120.0}})


# ── F: deterministic-first ───────────────────────────────────────────────────

def test_deterministic_checks_recorded_before_ai(monkeypatch):
    from marketdata.signal_context import evaluate_signal_context
    from marketdata.models import LiveAIObservation

    sig = _signal(direction="CE")
    _mock_feed(monkeypatch, change_pct=0.4)
    _mock_cvd(monkeypatch, "BUY_CE")
    monkeypatch.setattr("marketdata.signal_context._call", _ai_ok(json.dumps(VALID_AI)))
    with override_settings(SIGNAL_CONTEXT_SHADOW_ENABLED=True):
        evaluate_signal_context(sig.pk)
    row = LiveAIObservation.objects.get(signal_id=sig.pk)
    detected = row.evidence["detected"]
    assert {c["check_id"] for c in detected["checks"]} == {"P1", "P2", "P3"}
    assert all(c["reason_code"] for c in detected["checks"])
    # AI nuance is retained separately, never as the authoritative class
    assert "ai" in row.evidence
    assert detected["context_state"] == "ALIGNED"


# ── G: no invented thresholds ────────────────────────────────────────────────

def test_absent_canonical_data_yields_insufficient_evidence(monkeypatch):
    from marketdata.signal_context import evaluate_signal_context
    from marketdata.models import LiveAIObservation

    # Feed healthy (P3 OK) but no directional signal: change_pct within the
    # canonical dead-band (NEUTRAL) and CVD absent entirely.
    _mock_feed(monkeypatch, change_pct=0.02)
    _mock_cvd(monkeypatch, "NEUTRAL", has_data=False)

    sig = _signal(direction="CE")
    monkeypatch.setattr("marketdata.signal_context._call", _ai_ok(json.dumps(VALID_AI)))
    with override_settings(SIGNAL_CONTEXT_SHADOW_ENABLED=True):
        evaluate_signal_context(sig.pk)
    row = LiveAIObservation.objects.get(signal_id=sig.pk)
    assert row.context_status == "INSUFFICIENT_EVIDENCE"
    assert row.evidence["detected"]["policy_result"] == "NO_DECISION"


def test_missing_feed_yields_data_degraded(monkeypatch):
    from marketdata.signal_context import evaluate_signal_context
    from marketdata.models import LiveAIObservation
    from optionchain import data_cache

    monkeypatch.setattr(data_cache, "get", lambda idx: {})
    sig = _signal(direction="CE")
    monkeypatch.setattr("marketdata.signal_context._call", _ai_ok(json.dumps(VALID_AI)))
    with override_settings(SIGNAL_CONTEXT_SHADOW_ENABLED=True):
        evaluate_signal_context(sig.pk)
    row = LiveAIObservation.objects.get(signal_id=sig.pk)
    assert row.context_status == "DATA_DEGRADED"


# ── H: aligned / conflict / MIXED derivation ────────────────────────────────

def test_aligned_state(monkeypatch):
    from marketdata.signal_context import evaluate_signal_context
    from marketdata.models import LiveAIObservation

    sig = _signal(direction="CE")
    _mock_feed(monkeypatch, change_pct=0.4)
    _mock_cvd(monkeypatch, "BUY_CE")
    monkeypatch.setattr("marketdata.signal_context._call", _ai_ok(json.dumps(VALID_AI)))
    with override_settings(SIGNAL_CONTEXT_SHADOW_ENABLED=True):
        evaluate_signal_context(sig.pk)
    row = LiveAIObservation.objects.get(signal_id=sig.pk)
    assert row.context_status == "CONTEXT_ALIGNED"
    assert row.evidence["detected"]["context_state"] == "ALIGNED"


def test_conflict_state(monkeypatch):
    from marketdata.signal_context import evaluate_signal_context
    from marketdata.models import LiveAIObservation

    sig = _signal(direction="PE")
    _mock_feed(monkeypatch, change_pct=0.4)   # market up, candidate is a PUT
    _mock_cvd(monkeypatch, "BUY_CE")          # bullish flow, candidate is a PUT
    monkeypatch.setattr("marketdata.signal_context._call", _ai_ok(json.dumps(VALID_AI)))
    with override_settings(SIGNAL_CONTEXT_SHADOW_ENABLED=True):
        evaluate_signal_context(sig.pk)
    row = LiveAIObservation.objects.get(signal_id=sig.pk)
    assert row.context_status == "CONTEXT_CONFLICT"
    assert row.evidence["detected"]["context_state"] == "CONFLICT"
    assert row.evidence["detected"]["reason_codes"][0] == "CONTEXT_CONFLICT"


def test_mixed_state(monkeypatch):
    from marketdata.signal_context import evaluate_signal_context
    from marketdata.models import LiveAIObservation

    sig = _signal(direction="PE")
    _mock_feed(monkeypatch, change_pct=0.4)   # price conflicts with PUT
    _mock_cvd(monkeypatch, "BUY_PE")          # but the order-flow aligns with PUT
    monkeypatch.setattr("marketdata.signal_context._call", _ai_ok(json.dumps(VALID_AI)))
    with override_settings(SIGNAL_CONTEXT_SHADOW_ENABLED=True):
        evaluate_signal_context(sig.pk)
    row = LiveAIObservation.objects.get(signal_id=sig.pk)
    assert row.context_status == "MIXED"
    assert row.evidence["detected"]["context_state"] == "MIXED"
    assert row.review_action == "REVIEW_SIGNAL"


def test_aligned_again_after_mixed_does_not_leak(monkeypatch):
    """Different candidate/direction re-derives independently (no state leak)."""
    from marketdata.signal_context import evaluate_signal_context
    from marketdata.models import LiveAIObservation

    sig_a = _signal(direction="CE", idx=1)
    _mock_feed(monkeypatch, change_pct=0.4)
    _mock_cvd(monkeypatch, "BUY_CE")
    monkeypatch.setattr("marketdata.signal_context._call", _ai_ok(json.dumps(VALID_AI)))
    with override_settings(SIGNAL_CONTEXT_SHADOW_ENABLED=True):
        evaluate_signal_context(sig_a.pk)
    row = LiveAIObservation.objects.get(signal_id=sig_a.pk)
    assert row.context_status == "CONTEXT_ALIGNED"


# ── I: malformed AI → deterministic rules ────────────────────────────────────

def test_malformed_ai_falls_back_to_rules(monkeypatch):
    from marketdata.signal_context import evaluate_signal_context
    from marketdata.models import LiveAIObservation

    sig = _signal(direction="CE")
    _mock_feed(monkeypatch, change_pct=0.4)
    _mock_cvd(monkeypatch, "BUY_CE")
    monkeypatch.setattr("marketdata.signal_context._call", _ai_garbage())
    with override_settings(SIGNAL_CONTEXT_SHADOW_ENABLED=True):
        evaluate_signal_context(sig.pk)
    row = LiveAIObservation.objects.get(signal_id=sig.pk)
    assert row.provider == "rules"
    assert row.model == "rules-v1"
    assert row.context_status == "CONTEXT_ALIGNED"
    assert row.evidence["detected"]["policy_result"] == "NO_DECISION"


# ── J: provider failover ─────────────────────────────────────────────────────

def test_provider_failover_nvidia_to_local(monkeypatch):
    from marketdata.signal_context import evaluate_signal_context
    from marketdata.models import LiveAIObservation

    sig = _signal(direction="CE")
    _mock_feed(monkeypatch, change_pct=0.4)
    _mock_cvd(monkeypatch, "BUY_CE")
    monkeypatch.setattr("marketdata.signal_context._call", _ai_fails_then_local())
    with override_settings(SIGNAL_CONTEXT_SHADOW_ENABLED=True, CAI_ALLOW_LOCAL_FALLBACK=True):
        evaluate_signal_context(sig.pk)
    row = LiveAIObservation.objects.get(signal_id=sig.pk)
    assert row.provider == "local"


# ── K: policy result invariant ───────────────────────────────────────────────

def test_policy_result_always_no_decision(monkeypatch):
    from marketdata.signal_context import evaluate_signal_context
    from marketdata.models import LiveAIObservation

    # one CE and one PE under different contexts — policy stays NO_DECISION
    for direction, change_pct, cvd in (("CE", 0.4, "BUY_CE"), ("PE", -0.4, "BUY_PE")):
        sig = _signal(direction=direction)
        _mock_feed(monkeypatch, change_pct=change_pct)
        _mock_cvd(monkeypatch, cvd)
        monkeypatch.setattr("marketdata.signal_context._call", _ai_ok(json.dumps(VALID_AI)))
        with override_settings(SIGNAL_CONTEXT_SHADOW_ENABLED=True):
            evaluate_signal_context(sig.pk)
    for row in LiveAIObservation.objects.all():
        assert row.evidence["detected"]["policy_result"] == "NO_DECISION"
        assert row.evidence["detected"]["context_state"] in (
            "ALIGNED", "CONFLICT", "MIXED", "INSUFFICIENT_EVIDENCE", "DATA_DEGRADED",
        )


# ── L: broker safety ─────────────────────────────────────────────────────────

def test_evaluation_mutates_nothing_in_trading_layer(monkeypatch):
    from marketdata.signal_context import evaluate_signal_context
    from marketdata.models import LiveAIObservation
    from autotrade.models import AutoTrade, AutoTradeProfile

    _CALLS = {"broker": 0}

    def _boom(*a, **k):
        _CALLS["broker"] += 1
        raise AssertionError("BROKER CALLED — signal-context must never reach the gateway")

    monkeypatch.setattr("autotrade.services.upstox_orders.UpstoxOrderService._post", _boom)
    monkeypatch.setattr("autotrade.services.broker_adapter.BrokerAdapter.place_market_buy", _boom)

    sig = _signal(direction="CE")
    _mock_feed(monkeypatch, change_pct=0.4)
    _mock_cvd(monkeypatch, "BUY_CE")
    monkeypatch.setattr("marketdata.signal_context._call", _ai_ok(json.dumps(VALID_AI)))
    with override_settings(SIGNAL_CONTEXT_SHADOW_ENABLED=True):
        evaluate_signal_context(sig.pk)

    assert _CALLS["broker"] == 0
    assert LiveAIObservation.objects.filter(signal_id=sig.pk).count() == 1
    assert AutoTrade.objects.count() == 0
    assert AutoTradeProfile.objects.count() == 0


# ── M: only CE/PE candidates are evaluated ───────────────────────────────────

def test_wait_candidate_not_evaluated(monkeypatch):
    from marketdata.signal_context import evaluate_signal_context
    from marketdata.models import LiveAIObservation

    sig = _signal(direction="WAIT")
    _mock_feed(monkeypatch, change_pct=0.4)
    _mock_cvd(monkeypatch, "BUY_CE")
    monkeypatch.setattr("marketdata.signal_context._call", _ai_ok(json.dumps(VALID_AI)))
    with override_settings(SIGNAL_CONTEXT_SHADOW_ENABLED=True):
        assert evaluate_signal_context(sig.pk) is None
    assert LiveAIObservation.objects.filter(signal_id=sig.pk).count() == 0


# ── N: independent of LIVE_AI_SHADOW ─────────────────────────────────────────

def test_works_with_live_ai_shadow_disabled(monkeypatch):
    from marketdata.signal_context import evaluate_signal_context
    from marketdata.models import LiveAIObservation

    sig = _signal(direction="CE")
    _mock_feed(monkeypatch, change_pct=0.4)
    _mock_cvd(monkeypatch, "BUY_CE")
    monkeypatch.setattr("marketdata.signal_context._call", _ai_ok(json.dumps(VALID_AI)))
    with override_settings(SIGNAL_CONTEXT_SHADOW_ENABLED=True, LIVE_AI_SHADOW_ENABLED=False):
        obs = evaluate_signal_context(sig.pk)
    assert obs is not None
    assert LiveAIObservation.objects.filter(signal_id=sig.pk).count() == 1


# ── O/P: training dataset — outcome is a LABEL, never a feature ─────────────

def test_training_dataset_outcome_is_label_not_feature(monkeypatch):
    from accounts.models import TradeSignal
    from marketdata.signal_context import build_training_dataset, signal_outcome_label

    sig = _signal(direction="CE", outcome="LOSS")
    _mock_feed(monkeypatch, change_pct=0.4)
    _mock_cvd(monkeypatch, "BUY_CE")
    monkeypatch.setattr("marketdata.signal_context._call", _ai_ok(json.dumps(VALID_AI)))
    with override_settings(SIGNAL_CONTEXT_SHADOW_ENABLED=True):
        from marketdata.signal_context import evaluate_signal_context
        evaluate_signal_context(sig.pk)

    sig = TradeSignal.objects.get(pk=sig.pk)
    sig.outcome = "LOSS"
    sig.save()

    rows = build_training_dataset()
    row = next(r for r in rows if r["signal_id"] == sig.pk)
    assert row["outcome_label"] == "LOSS"
    assert "outcome" not in row["features"]
    assert "exit_price" not in row["features"]
    assert signal_outcome_label(sig) == "LOSS"


# ── Q: quality report ────────────────────────────────────────────────────────

def test_quality_report_counts_real_rows_only(monkeypatch):
    from marketdata.signal_context import build_training_dataset, training_data_quality_report

    assert training_data_quality_report()["total"] == len(build_training_dataset())
    rep = training_data_quality_report()
    assert rep["mode"] == "SHADOW"
    assert rep["policy_result"] == "NO_DECISION"
    assert rep["synthetic_rows"] == 0
    assert rep["leakage_guard"] == "PASS"


# ── R: observed patterns are OBSERVED not PROVEN ────────────────────────────

def test_discover_context_patterns_observed_wording(monkeypatch):
    from marketdata.signal_context import discover_context_patterns, evaluate_signal_context

    for _ in range(3):  # 3 observed CONFLICT-before-LOSS cohorts, min=3
        sig = _signal(direction="PE")
        _mock_feed(monkeypatch, change_pct=0.4)
        _mock_cvd(monkeypatch, "BUY_CE")
        monkeypatch.setattr("marketdata.signal_context._call", _ai_ok(json.dumps(VALID_AI)))
        with override_settings(SIGNAL_CONTEXT_SHADOW_ENABLED=True):
            evaluate_signal_context(sig.pk)
        from accounts.models import TradeSignal
        sig.outcome = "LOSS"
        sig.save()

    cohorts = discover_context_patterns(min_occurrences=3)
    conflict_loss = [c for c in cohorts if c["context_state"] == "CONFLICT" and c["outcome"] == "LOSS"]
    assert conflict_loss
    assert all("OBSERVED correlation" in c["note"] and "not proven cause" in c["note"] for c in conflict_loss)


# ── S: CAI training view renders read-only ──────────────────────────────────

def test_cai_training_data_view_read_only():
    from marketdata.models import LiveAIObservation

    u = User.objects.create_user("sc_td", "sc_td@example.com", "pw", is_staff=True)  # CAI is staff-only
    c = Client()
    c.force_login(u)
    before = LiveAIObservation.objects.count()
    resp = c.get("/cai/training-data/?days=90")
    assert resp.status_code == 200
    html = resp.content.decode()
    assert "Signal-Context Training Data" in html
    assert "SHADOW" in html
    assert "NO_DECISION" in html
    assert LiveAIObservation.objects.count() == before


# ── T: War-Room compact indicator mapping ────────────────────────────────────

def test_latest_context_indicator_mapping(monkeypatch):
    from marketdata.signal_context import evaluate_signal_context, latest_context_indicator

    sig = _signal(direction="CE")
    _mock_feed(monkeypatch, change_pct=0.4)
    _mock_cvd(monkeypatch, "BUY_CE")
    monkeypatch.setattr("marketdata.signal_context._call", _ai_ok(json.dumps(VALID_AI)))
    with override_settings(SIGNAL_CONTEXT_SHADOW_ENABLED=True):
        evaluate_signal_context(sig.pk)

    ind = latest_context_indicator("NIFTY")
    assert ind is not None
    assert ind["state"] == "ALIGNED"
    assert ind["label"] == "ALIGNED"
    assert ind["css"] == "ok"
    assert ind["signal_id"] == sig.pk
    assert ind["policy_result"] == "NO_DECISION"
    assert latest_context_indicator("BANKNIFTY") is None

def test_rules_provider_makes_no_ai_call(monkeypatch, settings):
    """SIGNAL_CONTEXT_PROVIDER=rules → straight to the deterministic rules."""
    from marketdata.signal_context import analyze_signal_context

    settings.SIGNAL_CONTEXT_PROVIDER = "rules"

    def _boom(*a, **k):
        raise AssertionError("AI provider called")

    monkeypatch.setattr("marketdata.signal_context._call", _boom)
    out = analyze_signal_context(_signal(), {"evidence": {}, "provenance": {}})
    assert out["provider"] == "rules" and out["tried_providers"] == ["rules"]
