"""
CAI continuous-improvement pipeline tests.

Covers the reasoning layer end-to-end:
  - robust AI-output JSON parsing
  - finding normalisation / validation
  - deterministic rule-based fallback (audit + pattern)
  - provider failover & EngineCallLog bookkeeping
  - full session-audit run against seeded signals + a missed opportunity
  - finding lifecycle transition guard
  - missed-opportunity uniqueness constraint
"""
import datetime
from unittest import mock

import pytest
import pytz
from django.db import IntegrityError
from django.test.utils import override_settings

from accounts.models import TradeSignal

pytestmark = [pytest.mark.django_db]

IST = pytz.timezone("Asia/Kolkata")


def _ist(d, hour=10, minute=30):
    return IST.localize(datetime.datetime(d.year, d.month, d.day, hour, minute))


def _signal(index="NIFTY", direction="CE", outcome="LOSS", trap="", d=datetime.date(2026, 9, 10)):
    sig = TradeSignal.objects.create(
        index=index, direction=direction, confidence="MEDIUM", confidence_score=60,
        spot=24000.0, atm=24000, strike=24000,
        entry_lo=100.0, entry_hi=120.0, target1=150.0, target2=200.0, stop_loss=80.0,
        strategy_source="TREND", outcome=outcome, trap_type=trap, failure_reason="WHIPSAW",
        pnl_pct=-9.0, signal_type="MAIN",
    )
    # generated_at is auto_now_add — bypass pre_save via queryset.update
    TradeSignal.objects.filter(pk=sig.pk).update(generated_at=_ist(d))
    return TradeSignal.objects.get(pk=sig.pk)


# ── AI-output JSON parsing ──────────────────────────────────────────────────

def test_parse_ai_json_bare_array():
    from cai.ai_service import parse_ai_json
    assert parse_ai_json('[{"a": 1}]') == [{"a": 1}]


def test_parse_ai_json_fenced_and_prose():
    from cai.ai_service import parse_ai_json
    text = 'Here is my analysis.\n```json\n[{"finding_type": "SIGNAL_AUDIT", "title": "x"}]\n```\nHope this helps.'
    assert parse_ai_json(text) == [{"finding_type": "SIGNAL_AUDIT", "title": "x"}]


def test_parse_ai_json_trailing_comment():
    from cai.ai_service import parse_ai_json
    text = '[{"a": 1}]\n# my trailing note after the value'
    assert parse_ai_json(text) == [{"a": 1}]


def test_parse_ai_json_invalid_returns_none():
    from cai.ai_service import parse_ai_json
    assert parse_ai_json("the model went off the rails") is None
    assert parse_ai_json(None) is None
    assert parse_ai_json("") is None


# ── finding normalisation ───────────────────────────────────────────────────

def test_normalise_finding_valid_and_clamped():
    from cai.ai_service import _normalise_finding
    out = _normalise_finding({
        "finding_type": "signal_audit", "severity": "low", "title": " t ",
        "confidence": 120, "evidence_used": ["a", "b", "c"], "missed_opportunity_ids": ["7"]},
    )
    assert out["finding_type"] == "SIGNAL_AUDIT"
    assert out["severity"] == "LOW"          # case-normalised (invalid names fall back to MEDIUM)
    assert out["confidence"] == 100.0        # clamped
    assert out["missed_opportunity_ids"] == [7]
    assert out["is_recurring"] is False


def test_normalise_finding_drops_unknown_types_and_blank_titles():
    from cai.ai_service import _normalise_finding
    assert _normalise_finding({"finding_type": "MADE_UP", "severity": "HIGH", "title": "x"}) is None
    assert _normalise_finding({"finding_type": "SIGNAL_AUDIT", "severity": "HIGH", "title": "  "}) is None
    # unknown severity normalization lands on MEDIUM rather than erroring
    out = _normalise_finding({"finding_type": "SIGNAL_AUDIT", "severity": "EXTREME", "title": "x"})
    assert out["severity"] == "MEDIUM"


# ── deterministic rule fallback ─────────────────────────────────────────────

def test_rules_session_missed_opportunity_finding():
    from cai.ai_rules import rule_findings_for_call
    structured = {
        "index": "NIFTY", "session_date": "2026-09-10",
        "observations": [], "day_quality": "NO_DECIDED_SIGNALS",
        "counts": {"decided": 0, "losses": 0},
        "missed_opportunities": [
            {"id": 99, "direction": "PE", "window_start": "09:30", "window_end": "11:00",
             "move_pct": 0.9, "severity_score": 82, "opposed_by_signal": False},
        ],
    }
    out = rule_findings_for_call("SESSION_AUDIT", structured)
    assert len(out) == 1
    assert out[0]["finding_type"] == "MISSED_OPPORTUNITY"
    assert out[0]["severity"] == "HIGH"
    assert out[0]["missed_opportunity_ids"] == [99]
    assert out[0]["proposed_action"]["action_type"] == "RESEARCH"


def test_rules_session_clean_day_empty():
    from cai.ai_rules import rule_findings_for_call
    structured = {
        "index": "NIFTY", "observations": [], "day_quality": "STRONG_EOD",
        "counts": {"decided": 3, "losses": 0},
        "missed_opportunities": [{"id": 1, "severity_score": 30}],
    }
    assert rule_findings_for_call("SESSION_AUDIT", structured) == []


def test_rules_pattern_underperform_surfaces_parameter_change():
    from cai.ai_rules import rule_findings_for_call
    structured = {
        "patterns": [
            {"dimension": "trap_type", "key": "NEWS_IMPACT", "n": 6, "wins": 1, "losses": 4,
             "expired": 1, "win_rate": 16.7, "flag": "UNDERPERFORMING"},
        ],
    }
    out = rule_findings_for_call("PATTERN_DISCOVERY", structured)
    assert len(out) == 1
    assert out[0]["finding_type"] == "PATTERN_DISCOVERY"
    assert out[0]["proposed_parameter_change"]["component"] == "trap_type.NEWS_IMPACT"
    assert out[0]["proposed_parameter_change"]["action"] == "DECREASE"
    assert out[0]["is_recurring"] is True


# ── provider failover in the reasoning chain ────────────────────────────────

def test_empty_ai_output_promotes_structured_rules(monkeypatch):
    import cai.ai_service as svc
    monkeypatch.setattr(
        svc, "_call_provider",
        lambda *a, **k: {"success": True, "provider": "rules", "model": "rules",
                         "text": "no json here", "error_category": "", "error_detail": "",
                         "request_id": "", "latency_ms": 1.0},
    )
    outcome, findings = svc._reason("sys", "user", "SESSION_AUDIT", structured={
        "index": "NIFTY", "observations": [], "day_quality": "NO_DECIDED_SIGNALS",
        "counts": {}, "missed_opportunities": [
            {"id": 5, "direction": "CE", "window_start": "09:15", "window_end": "12:00",
             "move_pct": 0.7, "severity_score": 75, "opposed_by_signal": False}]},
    )
    assert outcome["provider"] == "rules"
    assert findings, "empty AI output should promote structured rules findings"


def test_full_failure_falls_back_to_rules(monkeypatch):
    import cai.ai_service as svc
    monkeypatch.setattr(
        svc, "_call_provider",
        lambda *a, **k: {"success": False, "provider": "x", "model": "", "text": "",
                         "error_category": "timeout", "error_detail": "boom",
                         "request_id": "", "latency_ms": 1.0},
    )
    outcome, findings = svc._reason("sys", "user", "SESSION_AUDIT", structured={
        "index": "NIFTY", "observations": [], "day_quality": "STRONG_EOD",
        "counts": {}, "missed_opportunities": [{"id": 5, "severity_score": 90,
        "direction": "PE", "window_start": "09:15", "window_end": "10:00", "move_pct": 1.0}]},
    )
    assert outcome["provider"] == "rules"
    assert outcome["success"] is True
    assert findings


# ── full session audit against seeded data ──────────────────────────────────

def test_run_session_audit_end_to_end_rules(monkeypatch):
    import cai.analytics as analytics
    from cai import audit_engine
    from cai.models import ActionItem, AIAuditRun, AIFinding, MissedOpportunity

    d = datetime.date(2026, 9, 10)
    # seeded decided signal: a loss that got trapped
    sig = _signal(index="NIFTY", direction="CE", outcome="LOSS", trap="NEWS_IMPACT", d=d)
    # deterministic missed-opportunity row the crafted hole-id will match
    mo = MissedOpportunity.objects.create(
        index="NIFTY", session_date=d, direction="PE",
        window_start=datetime.time(9, 30), window_end=datetime.time(11, 0),
        move_pct=0.8, severity_score=82,
    )
    crafted = [{
        "id": mo.pk, "direction": "PE", "window": "09:30-11:00",
        "move_pct": 0.8, "severity_score": 82.0, "opposed_by_signal": False,
    }]
    monkeypatch.setattr(audit_engine, "detect_missed_reversals", lambda *a, **k: crafted)

    with override_settings(CAI_PRIMARY_PROVIDER="local", CAI_ALLOW_LOCAL_FALLBACK=False):
        runs = analytics.run_session_audit(session_date=d, index="NIFTY", trigger="MANUAL")

    assert len(runs) == 1
    run = runs[0]
    assert run.status == "DONE"
    assert run.signals_count == 1
    assert run.losses == 1
    assert run.missed_opportunities_detected == 1
    assert run.provider == "rules"
    assert run.findings_created >= 2

    # the trap finding is linked to the originating signal
    trap_f = AIFinding.objects.filter(related_signal=sig, finding_type="SIGNAL_AUDIT").first()
    assert trap_f is not None
    assert trap_f.severity == "MEDIUM"
    assert trap_f.action_items.filter(action_type="RESEARCH").exists()

    # the missed opportunity was promoted and linked
    mo.refresh_from_db()
    assert mo.status == "PROMOTED"
    mo_f = AIFinding.objects.filter(missed_opportunity=mo).first()
    assert mo_f is not None
    assert mo_f.finding_type == "MISSED_OPPORTUNITY"

    # every ENGINEERING_CHANGE action must be human-gated
    for a in ActionItem.objects.filter(finding__audit_run=run):
        assert a.requires_human == (a.action_type == "ENGINEERING_CHANGE")


def test_engine_call_log_written(monkeypatch):
    from cai.ai_service import _call_provider
    from cai.models import EngineCallLog

    class _Resp:
        success = True
        provider = "mock"
        model = "m-1"
        text = ""
        error_category = None
        error_detail = ""
        request_id = "abc"
        latency_ms = 12.5

    class _Gw:
        def generate(self, req):
            return _Resp()

    monkeypatch.setattr("cai.ai_service.get_gateway", lambda *a, **k: _Gw())
    outcome = _call_provider("nvidia", "sys", "user", "SESSION_AUDIT", timeout=5)
    assert outcome["success"] is True
    log = EngineCallLog.objects.order_by("-id").first()
    assert log.provider == "mock"
    assert log.success is True
    assert log.call_type == "SESSION_AUDIT"


# ── model guards ────────────────────────────────────────────────────────────

def test_missed_opportunity_unique_window():
    from cai.models import MissedOpportunity
    MissedOpportunity.objects.create(
        index="NIFTY", session_date="2026-09-10", direction="PE",
        window_start=datetime.time(9, 30), window_end=datetime.time(11, 0),
    )
    with pytest.raises(IntegrityError):
        MissedOpportunity.objects.create(
            index="NIFTY", session_date="2026-09-10", direction="PE",
            window_start=datetime.time(9, 30), window_end=datetime.time(13, 0),
        )


def test_finding_advance_status_guards():
    from cai.models import AIFinding
    f = AIFinding.objects.create(
        finding_type="SIGNAL_AUDIT", severity="MEDIUM", title="t", index="NIFTY",
    )
    assert f.advance_status("RESEARCH") is True
    assert f.status == "RESEARCH"
    assert f.advance_status("NOT_A_STATE") is False
    assert f.status == "RESEARCH"


def test_monitor_findings_advances_stale_new():
    from django.utils import timezone
    import cai.tasks as tasks
    from cai.models import AIFinding

    stale = AIFinding.objects.create(
        finding_type="SIGNAL_AUDIT", severity="LOW", title="old", index="NIFTY", status="NEW",
    )
    AIFinding.objects.filter(pk=stale.pk).update(
        created_at=timezone.now() - datetime.timedelta(days=20)
    )
    result = tasks.monitor_findings()
    stale.refresh_from_db()
    assert result["advanced_to_research"] >= 1
    assert stale.status == "RESEARCH"