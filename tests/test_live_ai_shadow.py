"""
Live AI Shadow tests (marketdata.live_ai_shadow + CAI post-market evaluation).

Shadow/ADVISORY invariant matrix covered:
  A  strict observation JSON contract validation
  B  feature flag OFF  → absolute no-op (no row, no AI, no log)
  C  feature flag ON   → observation persisted, provider=chain result
  D  event idempotency → same event_id persisted at most once (DB dedup)
  E  hourly cap        → bounded blast radius per index
  F  no LLM per tick   → the scan creates nothing without a meaningful event
  G  future-leakage    → evidence holds facts ≤ now only (no outcome attached)
  H  malformed AI      → fails safely to deterministic rules
  I  provider failover → primary → local → rules (authored as FAILED logs)
  J  broker safety     → process_event mutates nothing in the trading layer
  K  latency bookkeeping → event/evidence/AI/persist ms recorded
  L  provenance        → every evidence item carries a provenance label
  M  market-hours gate → scan no-ops outside 09:15–15:30 IST Mon–Fri
  N  CAI evaluation    → USEFUL / PARTIALLY_USEFUL / FALSE_ALERT /
                          MISSED_EVENT / INSUFFICIENT_EVIDENCE / DATA_DEGRADED
  O  no fabrication    → evaluation never grades without a resolved outcome
  P  tenant isolation  → market-wide evidence never carries user identity
"""
import datetime
import json

import pytest
import pytz
from django.test.utils import override_settings

pytestmark = [pytest.mark.django_db]

IST = pytz.timezone("Asia/Kolkata")


@pytest.fixture(autouse=True)
def _reset_event_dedup():
    """The events module keeps an in-memory dedup cache across tests in the
    same process — clear it so a default event_id is processable in every test."""
    from marketdata.events import reset_event_dedup

    reset_event_dedup()
    yield

VALID_CONTRACT = {
    "event_type": "RAPID_MOVE",
    "market_state": "STRONG_UPSIDE",
    "context_status": "CONTEXT_ALIGNED",
    "position_context": "NO_POSITION",
    "reversal_risk": "LOW",
    "evidence_summary": "spot+change_pct+vix+cvd",
    "reasoning": "price and flow agree while the signal side has not moved.",
    "uncertainty": "LOW",
    "review_action": "NO_ACTION",
    "confidence": "HIGH",
    "requires_post_market_review": False,
}


def _parsed_ai(text):
    """Return text containing a valid contract (as AI providers would emit)."""
    return json.dumps(VALID_CONTRACT)


def _fail_outcome(provider="nvidia"):
    return {
        "success": False,
        "provider": provider,
        "model": "",
        "text": "",
        "error_category": "overloaded",
        "error_detail": "no capacity",
        "request_id": "",
        "latency_ms": 3.0,
    }


def _signal(index="NIFTY", direction="CE", outcome="PENDING", d=datetime.date(2026, 9, 10)):
    from accounts.models import TradeSignal

    sig = TradeSignal.objects.create(
        index=index, direction=direction, confidence="MEDIUM", confidence_score=60,
        spot=24000.0, atm=24000, strike=24000,
        entry_lo=100.0, entry_hi=120.0, target1=150.0, target2=200.0, stop_loss=80.0,
        strategy_source="TREND", outcome=outcome, signal_type="MAIN",
        pcr=0.8, vix=15.0,
    )
    return sig


def _rapid_event(index="NIFTY", event_id="EI-NIFTY-RAPID_MOVE-20260910103000-abc"):
    return {"index": index, "event_type": "RAPID_MOVE", "event_id": event_id, "trigger": "test"}


# ── A: observation contract validation ────────────────────────────────────────

def test_contract_valid_accepted():
    from marketdata.live_ai_shadow import validate_observation

    norm = validate_observation(dict(VALID_CONTRACT))
    assert norm["context_status"] == "CONTEXT_ALIGNED"
    assert norm["position_context"] == "NO_POSITION"


def test_contract_rejects_bad_vocabulary():
    from marketdata.live_ai_shadow import validate_observation

    bad = dict(VALID_CONTRACT)
    bad["context_status"] = "TOTALLY_INSANE"
    assert validate_observation(bad) is None


def test_contract_rejects_non_dict():
    from marketdata.live_ai_shadow import validate_observation

    assert validate_observation("RAPID_MOVE!!") is None
    assert validate_observation(["RAPID_MOVE"]) is None
    assert validate_observation(None) is None


def test_contract_normalises_unknowns():
    from marketdata.live_ai_shadow import validate_observation

    raw = dict(VALID_CONTRACT)
    raw["market_state"] = "NOT_A_STATE"
    raw["uncertainty"] = "???@#$%"
    raw["confidence"] = "NOPE"
    norm = validate_observation(raw)
    assert norm["market_state"] == "UNKNOWN"
    assert norm["uncertainty"] == "VERY_HIGH"
    assert norm["confidence"] == "VERY_LOW"


# ── B/C: feature flag OFF / ON ───────────────────────────────────────────────

def test_disabled_is_absolute_noop(monkeypatch):
    from marketdata.live_ai_shadow import process_event
    from marketdata.models import LiveAIObservation
    from cai.models import EngineCallLog

    monkeypatch.setattr("marketdata.live_ai_shadow.analyze_with_chain", lambda *a, **k: {"provider": "boom"})
    with override_settings(LIVE_AI_SHADOW_ENABLED=False):
        assert process_event(_rapid_event()) is None
    assert LiveAIObservation.objects.count() == 0
    assert EngineCallLog.objects.count() == 0


def test_enabled_persists_observation(monkeypatch):
    from marketdata.live_ai_shadow import process_event
    from marketdata.models import LiveAIObservation

    def _chain(event, bundle):
        return dict(VALID_CONTRACT) | {"provider": "nvidia", "model": "m-1", "tried_providers": ["nvidia"]}

    monkeypatch.setattr("marketdata.live_ai_shadow.analyze_with_chain", _chain)
    with override_settings(LIVE_AI_SHADOW_ENABLED=True):
        obs = process_event(_rapid_event())
    assert obs is not None
    row = LiveAIObservation.objects.get(observation_id=obs["observation_id"])
    assert row.status == "LIVE"
    assert row.provider == "nvidia"
    assert row.context_status == "CONTEXT_ALIGNED"
    assert row.event_type_live == "RAPID_MOVE"
    assert row.cai_evaluation == ""


# ── D: event idempotency ──────────────────────────────────────────────────────

def test_event_deduplicated_across_calls(monkeypatch):
    from marketdata.live_ai_shadow import process_event, event_already_observed
    from marketdata.models import LiveAIObservation

    def _chain(event, bundle):
        return dict(VALID_CONTRACT) | {"provider": "rules"}

    monkeypatch.setattr("marketdata.live_ai_shadow.analyze_with_chain", _chain)
    with override_settings(LIVE_AI_SHADOW_ENABLED=True):
        first = process_event(_rapid_event(event_id="EI-X"))
        second = process_event(_rapid_event(event_id="EI-X"))
        third = process_event(_rapid_event(event_id="EI-Y"))
    assert first is not None
    assert second is None
    assert third is not None
    assert event_already_observed("EI-X")
    assert LiveAIObservation.objects.count() == 2


# ── E: hourly cap ─────────────────────────────────────────────────────────────

def test_hourly_cap_limits_observations(monkeypatch):
    from marketdata.live_ai_shadow import process_event
    from marketdata.models import LiveAIObservation

    def _chain(event, bundle):
        return dict(VALID_CONTRACT) | {"provider": "rules"}

    monkeypatch.setattr("marketdata.live_ai_shadow.analyze_with_chain", _chain)
    with override_settings(LIVE_AI_SHADOW_ENABLED=True, LIVE_AI_SHADOW_MAX_PER_INDEX_HOUR=3):
        produced = [
            process_event(_rapid_event(event_id=f"EI-CAP-{i}"))
            for i in range(5)
        ]
    assert len(LiveAIObservation.objects.all()) == 3
    assert produced.count(None) == 2


# ── F: no LLM on ticks ────────────────────────────────────────────────────────

def test_scan_without_events_creates_nothing(monkeypatch):
    from marketdata.live_ai_shadow import live_ai_shadow_scan
    from marketdata.models import LiveAIObservation
    from cai.models import EngineCallLog

    monkeypatch.setattr("marketdata.live_ai_shadow._rapid_move_events", lambda: [])
    monkeypatch.setattr("marketdata.live_ai_shadow._signal_events", lambda: [])
    monkeypatch.setattr("marketdata.live_ai_shadow._position_events", lambda: [])
    with override_settings(LIVE_AI_SHADOW_ENABLED=True):
        result = live_ai_shadow_scan()
    assert LiveAIObservation.objects.count() == 0
    assert EngineCallLog.objects.count() == 0
    assert isinstance(result, (str,))

def test_scan_runs_only_inside_market_hours(monkeypatch):
    from marketdata.live_ai_shadow import live_ai_shadow_scan, in_market_hours
    from marketdata.models import LiveAIObservation

    monkeypatch.setattr("marketdata.live_ai_shadow._rapid_move_events", lambda: [_rapid_event(event_id="EI-H1")])
    monkeypatch.setattr("marketdata.live_ai_shadow._signal_events", lambda: [])
    monkeypatch.setattr("marketdata.live_ai_shadow._position_events", lambda: [])
    monkeypatch.setattr("marketdata.live_ai_shadow.in_market_hours", lambda now=None: True)
    with override_settings(LIVE_AI_SHADOW_ENABLED=True):
        live_ai_shadow_scan()
    assert LiveAIObservation.objects.count() == 1

    monkeypatch.setattr("marketdata.live_ai_shadow.in_market_hours", lambda now=None: False)
    with override_settings(LIVE_AI_SHADOW_ENABLED=True):
        assert live_ai_shadow_scan() == "closed"
    assert LiveAIObservation.objects.count() == 1  # no new rows outside hours


def test_market_hours_helper():
    from marketdata.live_ai_shadow import in_market_hours

    assert in_market_hours(IST.localize(datetime.datetime(2026, 9, 10, 12, 0))) is True   # Thu 12:00
    assert in_market_hours(IST.localize(datetime.datetime(2026, 9, 10, 8, 0))) is False    # pre-open
    assert in_market_hours(IST.localize(datetime.datetime(2026, 9, 10, 16, 0))) is False   # post-close
    assert in_market_hours(IST.localize(datetime.datetime(2026, 9, 12, 12, 0))) is False   # Sat


# ── G: future-leakage ─────────────────────────────────────────────────────────

def test_evidence_never_contains_outcome_or_instrument_session():
    from marketdata.live_ai_shadow import build_live_evidence

    sig = _signal(direction="CE", outcome="PENDING")
    bundle = build_live_evidence("NIFTY")
    proof = json.dumps(bundle["evidence"])
    for forbidden in ("outcome", "exit_price", "pnl_pct", "closed_at", "resolved", "target_reached"):
        assert forbidden not in proof, f"future/outcome data leaked into evidence: {forbidden}"
    assert "position" not in (bundle["evidence"].get("positions") or {})  # aggregate only

# ── H/I: malformed AI + provider failover ─────────────────────────────────────

def test_malformed_ai_falls_back_to_rules(monkeypatch):
    from marketdata.live_ai_shadow import analyze_with_chain

    def _shadow_call(provider, system, user, call_type="LIVE_OBSERVATION"):
        out = _fail_outcome(provider)
        out["text"] = "the model emitted pure prose"
        return out

    monkeypatch.setattr("marketdata.live_ai_shadow._shadow_call", _shadow_call)
    with override_settings(CAI_ALLOW_LOCAL_FALLBACK=False):
        obs = analyze_with_chain(_rapid_event(), {"evidence": {}, "provenance": {}})
    assert obs["provider"] == "rules"
    assert obs["model"] == "rules-v1"
    assert obs["context_status"] in ("DATA_DEGRADED", "INSUFFICIENT_EVIDENCE")


def test_failover_primary_then_local_then_rules(monkeypatch):
    from marketdata.live_ai_shadow import analyze_with_chain

    calls = []

    def _shadow_call(provider, system, user, call_type="LIVE_OBSERVATION"):
        calls.append(provider)
        return _fail_outcome(provider)

    monkeypatch.setattr("marketdata.live_ai_shadow._shadow_call", _shadow_call)
    # Pin the primary: the chain is what is under test, not today's .env choice
    # (NVIDIA was switched off in .env on 21 Oct 2026).
    with override_settings(CAI_ALLOW_LOCAL_FALLBACK=True, CAI_PRIMARY_PROVIDER="nvidia"):
        obs = analyze_with_chain(_rapid_event(), {"evidence": {}, "provenance": {}})
    assert calls == ["nvidia", "local"]
    assert obs["provider"] == "rules"


def test_primary_can_win(monkeypatch):
    from marketdata.live_ai_shadow import analyze_with_chain

    def _shadow_call(provider, system, user, call_type="LIVE_OBSERVATION"):
        return {"success": True, "provider": "nvidia", "model": "m-1",
                "text": _parsed_ai(VALID_CONTRACT), "latency_ms": 8.0}

    monkeypatch.setattr("marketdata.live_ai_shadow._shadow_call", _shadow_call)
    obs = analyze_with_chain(_rapid_event(), {"evidence": {}, "provenance": {}})
    assert obs["provider"] == "nvidia"
    assert obs["event_type"] == "RAPID_MOVE"


def test_call_log_has_live_observation_type(monkeypatch):
    from cai.ai_service import _call_provider
    from cai.models import EngineCallLog

    class _Resp:
        success = True
        provider = "mock"
        model = "m-1"
        text = "x"
        error_category = None
        error_detail = ""
        request_id = "abc"
        latency_ms = 12.5

    class _Gw:
        def generate(self, req):
            return _Resp()

    monkeypatch.setattr("cai.ai_service.get_gateway", lambda *a, **k: _Gw())
    _call_provider("nvidia", "s", "u", "LIVE_OBSERVATION", timeout=5)
    log = EngineCallLog.objects.order_by("-id").first()
    assert log.call_type == "LIVE_OBSERVATION"
    assert log.success is True


# ── J: broker/execution safety ────────────────────────────────────────────────

def test_process_event_mutates_nothing_in_trading_layer(monkeypatch):
    from marketdata.live_ai_shadow import process_event
    from autotrade.models import AutoTrade, AutoTradeProfile
    from marketdata.models import LiveAIObservation
    from django.contrib.auth.models import User

    u = User.objects.create_user("shadow_test", password="x")
    AutoTradeProfile.objects.create(user=u, paper_mode=True)
    before_open = AutoTrade.objects.count()
    before_profiles = AutoTradeProfile.objects.count()

    def _chain(event, bundle):
        return dict(VALID_CONTRACT) | {"provider": "rules"}

    monkeypatch.setattr("marketdata.live_ai_shadow.analyze_with_chain", _chain)
    with override_settings(LIVE_AI_SHADOW_ENABLED=True):
        assert process_event(_rapid_event(event_id="EI-SAFE")) is not None

    assert AutoTrade.objects.count() == before_open
    assert AutoTradeProfile.objects.count() == before_profiles


# ── K/L/P: latency, provenance, tenant isolation ─────────────────────────────

def test_latency_and_provenance_recorded(monkeypatch):
    from marketdata.live_ai_shadow import process_event
    from marketdata.models import LiveAIObservation

    def _chain(event, bundle):
        assert bundle["provenance"].get("index") in ("REAL_LIVE", "UNKNOWN")  # provenance present
        return dict(VALID_CONTRACT) | {"provider": "rules"}

    monkeypatch.setattr("marketdata.live_ai_shadow.analyze_with_chain", _chain)
    with override_settings(LIVE_AI_SHADOW_ENABLED=True):
        obs = process_event(_rapid_event())
    row = LiveAIObservation.objects.get(observation_id=obs["observation_id"])
    assert row.evidence_build_latency_ms >= 0
    assert row.ai_request_latency_ms >= 0
    assert row.persistence_latency_ms >= 0
    assert set((row.evidence_provenance or {}).keys())


def test_evidence_is_tenant_scoped_marketwide():
    from marketdata.live_ai_shadow import build_live_evidence

    bundle = build_live_evidence("BANKNIFTY")
    proof = json.dumps(bundle)
    for identity in ("password", "access_token", "api_secret", "user_id", "username"):
        assert identity not in proof


# ── N/O: CAI post-market evaluation ───────────────────────────────────────────

def test_cai_evaluation_grades_observation(monkeypatch):
    from marketdata.live_ai_shadow import process_event
    from cai.analytics import evaluate_live_observations
    from cai.evidence import _ist
    from marketdata.models import LiveAIObservation
    from django.utils import timezone

    def _chain(event, bundle):
        return {
            "event_type": "CONTEXT_CONFLICT",
            "market_state": "DOWNSIDE",
            "context_status": "CONTEXT_CONFLICT",
            "position_context": "REVERSAL_RISK",
            "reversal_risk": "HIGH",
            "evidence_summary": "conflict",
            "reasoning": "warning",
            "uncertainty": "MEDIUM",
            "review_action": "REVIEW_SIGNAL",
            "confidence": "MEDIUM",
            "requires_post_market_review": True,
        } | {"provider": "rules"}

    sig = _signal(direction="CE", outcome="LOSS")
    monkeypatch.setattr("marketdata.live_ai_shadow.analyze_with_chain", _chain)
    with override_settings(LIVE_AI_SHADOW_ENABLED=True, CAI_ENABLED=True):
        obs = process_event(_rapid_event(event_id="EI-EVAL"), link_signal=sig)

    row = LiveAIObservation.objects.get(observation_id=obs["observation_id"])
    LiveAIObservation.objects.filter(pk=row.pk).update(timestamp=timezone.now())
    session_date = _ist(timezone.now()).date()
    result = evaluate_live_observations(session_date=session_date, index="NIFTY")
    row.refresh_from_db()
    assert row.cai_evaluation in ("USEFUL", "PARTIALLY_USEFUL", "FALSE_ALERT", "MISSED_EVENT", "INSUFFICIENT_EVIDENCE", "DATA_DEGRADED")
    assert any(r["observation_id"] == row.observation_id for r in result)


def test_evaluation_never_fabricates_without_outcome():
    from cai.analytics import _evaluate_one_observation
    from marketdata.models import LiveAIObservation

    obs = LiveAIObservation.objects.create(
        index="NIFTY", event_type="RAPID_MOVE", context_status="CONTEXT_ALIGNED",
        evidence={"signal": {"direction": "CE"}},
    )
    grade, note = _evaluate_one_observation(obs)
    assert grade == "INSUFFICIENT_EVIDENCE"  # nothing resolved yet → no fabricated grade
    assert note


def test_evaluation_flags_data_degraded():
    from cai.analytics import _evaluate_one_observation
    from marketdata.models import LiveAIObservation

    obs = LiveAIObservation.objects.create(
        index="NIFTY", event_type="NO_EVENT", context_status="DATA_DEGRADED",
    )
    grade, _ = _evaluate_one_observation(obs)
    assert grade == "DATA_DEGRADED"