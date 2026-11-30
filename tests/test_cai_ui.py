"""
CAI LOOP UI clarity — template smoke tests.

Renders the four CAI pages through Django's test client and asserts the
refined presentation layer is present: human-readable status labels, the
8-section CAI LOOP IA on the dashboard, lifecycle sequence on finding
detail, collapsible technical details, and correct empty-state handling.

No assertions are made on AI behaviour — these are render/UX integrity
checks only (Playwright is not available in this repo).
"""
import datetime

import pytest
import pytz
from django.contrib.auth import get_user_model
from django.test import Client

from cai.models import AIFinding

pytestmark = [pytest.mark.django_db]

IST = pytz.timezone("Asia/Kolkata")
User = get_user_model()


@pytest.fixture
def client():
    u = User.objects.create_user("cai_ui", "cai_ui@example.com", "pw", is_staff=True)  # CAI is staff-only
    c = Client()
    c.force_login(u)
    return c


def _finding(**kw):
    defaults = dict(
        finding_type="STRATEGY_BEHAVIOR",
        severity="MEDIUM",
        title="UI test finding",
        summary="A deterministic, evidence-backed observation for the UI smoke test.",
        hypothesis="Hypothesis under validation.",
        session_date=datetime.date(2026, 9, 10),
        index="NIFTY",
        status="NEW",
        confidence=60.0,
        provider="rules",
        evidence={"spot": 24000.0, "source": "test"},
    )
    defaults.update(kw)
    return AIFinding.objects.create(**defaults)


def test_dashboard_renders_loop_ia(client):
    resp = client.get("/cai/dashboard/")
    assert resp.status_code == 200
    html = resp.content.decode()
    # 8-section CAI LOOP strip
    for label in (
        "1. Live AI Shadow", "2. Today's Audit", "3. Needs Attention",
        "4. Findings", "5. Patterns", "6. Validation", "7. Improvements",
        "8. AI Engine",
    ):
        assert label in html
    # empty states present (no data seeded) — no raw bare numbers misread
    assert "No audit for today yet" in html
    assert "Nothing needs attention" in html
    assert "No shadow observations yet" in html or "is not enabled" in html


def test_dashboard_live_shadow_disabled_state(client):
    # LIVE_AI_SHADOW_ENABLED is false in tests — must render the OFF empty state
    resp = client.get("/cai/dashboard/")
    html = resp.content.decode()
    assert "Live AI Shadow" in html
    assert "ADVISORY — OFF" in html


def test_dashboard_shows_needs_attention_high(client):
    _finding(severity="HIGH", status="NEW", title="High severity open finding")
    resp = client.get("/cai/dashboard/")
    html = resp.content.decode()
    assert "High severity open finding" in html
    assert "Needs Attention" in html


def test_findings_table_human_labels_and_filters(client):
    _finding(status="NEW", title="Finding with NEW status")
    # No-filters view
    resp = client.get("/cai/findings/")
    assert resp.status_code == 200
    html = resp.content.decode()
    assert "Findings Ledger" in html
    assert "Any status" in html
    # status filter deep-link works
    resp2 = client.get("/cai/findings/?status=VALIDATED")
    assert resp2.status_code == 200
    assert "Pipeline status" in resp2.content.decode()
    # type filter deep-link works
    resp3 = client.get("/cai/findings/?type=PATTERN_DISCOVERY")
    assert resp3.status_code == 200


def test_findings_empty_state_on_filter_match(client):
    resp = client.get("/cai/findings/?status=VALIDATED")
    html = resp.content.decode()
    assert "No findings match" in html


def test_finding_detail_lifecycle_and_human_labels(client):
    f = _finding(status="RESEARCH", proposal={"vix_cap": 18.0}, ai_report="AI narrative")
    resp = client.get(f"/cai/finding/{f.id}/")
    assert resp.status_code == 200
    html = resp.content.decode()
    assert "1 · What happened" in html
    assert "2 · AI analysis" in html
    assert "3 · Research hypothesis" in html
    assert "4 · Action items" in html
    assert "5 · Validation" in html
    assert "Technical details — evidence bundle" in html  # collapsible
    assert "In Research" in html  # human status label
    assert "RESEARCH" in html      # raw backend code preserved as secondary
    assert "1 · What happened" in html


def test_finding_detail_no_human_decision_when_pending_validations(client):
    # A PENDING validation request must NOT render the approve/reject buttons
    from cai.models import ValidationRequest

    f = _finding(status="RESEARCH")
    ValidationRequest.objects.create(
        finding=f, request_id="VLR-UI-1", index="NIFTY", status="PENDING",
        variant_params={"vix_cap": 18.0}, baseline_params={"vix_cap": 20.0},
    )
    resp = client.get(f"/cai/finding/{f.id}/")
    html = resp.content.decode()
    assert "Human decision required" not in html
    assert "Needs Review" in html  # PENDING → human label


def test_finding_detail_human_decision_when_human_review(client):
    from cai.models import ValidationRequest

    f = _finding(status="RESEARCH")
    ValidationRequest.objects.create(
        finding=f, request_id="VLR-UI-2", index="NIFTY", status="HUMAN_REVIEW",
        variant_params={"vix_cap": 18.0}, baseline_params={"vix_cap": 20.0},
    )
    resp = client.get(f"/cai/finding/{f.id}/")
    html = resp.content.decode()
    assert "Human decision required" in html
    assert "Approve → Validated" in html
    assert "Rejected" in html
    assert "Blocked" in html


def test_engine_status_renders(client):
    resp = client.get("/cai/engine-status/")
    assert resp.status_code == 200
    html = resp.content.decode()
    assert "AI Engine Status" in html
    assert "NVIDIA NIM" in html
    assert "Ollama local" in html
    assert "Recent provider calls" in html


def test_engine_status_empty_call_log(client):
    resp = client.get("/cai/engine-status/")
    html = resp.content.decode()
    assert "No AI calls yet" in html


def test_status_label_filter_mappings():
    # templatetag pure-function checks (no DB) — verifies presentation mapping
    from cai.templatetags.cai_ui import HUMAN_STATUS, human_status, needs_attention

    assert human_status("PENDING") == "Needs Review"
    assert human_status("BACKTEST_IN_PROGRESS") == "Validation Running"
    assert human_status("BACKTEST_FAILED") == "Validation Failed"
    assert human_status("BASELINE_COMPARISON") == "Comparing Baseline"
    assert human_status("HUMAN_REVIEW") == "Human Review"
    assert human_status("PAPER_VALIDATION") == "Paper Validation"
    assert human_status("VALIDATED") == "Validated"
    assert human_status("REJECTED") == "Rejected"
    assert human_status("BLOCKED") == "Blocked"
    # fallback for unknown codes (presentation title-case, backend untouched)
    assert human_status("SOME_NEW_CODE") == "Some New Code"
    assert needs_attention("PENDING") is True
    assert needs_attention("VALIDATED") is False
    assert HUMAN_STATUS["PENDING"] == "Needs Review"


# ─────────────────────────────────────────────────────────────────────────────
# Confidence display semantics — Phase 2C uses confidence=0 as an explicit
# "not stated" sentinel (see cai.ai_rules._failure_pattern_findings), never a
# measured 0% score.  These tests pin the presentation-layer distinction and
# guard against a regression that would make the two indistinguishable again.
# ─────────────────────────────────────────────────────────────────────────────

_NO_CONFIDENCE_BASIS_TEXT = (
    "No confidence score is produced. A composite number would have to weight "
    "episode count against outcome mix against evidence quality, and those "
    "weights are not derivable from the canonical evidence. The raw counts the "
    "reading rests on are published instead, so a reader can weight them."
)


def test_format_confidence_filter_unspecified_sentinel():
    # Pure templatetag check (no DB): confidence=0 + a stored confidence_basis
    # explaining the sentinel must render as "not stated", never "0%".
    from cai.templatetags.cai_ui import format_confidence

    f = AIFinding(
        finding_type="PATTERN_DISCOVERY",
        confidence=0.0,
        evidence={"confidence_basis": _NO_CONFIDENCE_BASIS_TEXT},
    )
    out = format_confidence(f)
    assert out == "Not stated"
    assert "0%" not in out


def test_format_confidence_filter_measured_zero_still_zero_percent():
    # confidence=0 WITHOUT a confidence_basis marker is a legitimate measured
    # 0% score (e.g. an older/non-Phase-2C producer) and must NOT be silently
    # reinterpreted as "not stated" — only the documented sentinel pattern
    # triggers the alternate label.
    from cai.templatetags.cai_ui import format_confidence

    f = AIFinding(finding_type="STRATEGY_BEHAVIOR", confidence=0.0, evidence={"source": "test"})
    assert format_confidence(f) == "0%"


def test_format_confidence_filter_measured_nonzero():
    from cai.templatetags.cai_ui import format_confidence

    f = AIFinding(finding_type="STRATEGY_BEHAVIOR", confidence=65.0, evidence={})
    assert format_confidence(f) == "65%"


def test_format_confidence_filter_handles_none():
    from cai.templatetags.cai_ui import format_confidence

    assert format_confidence(None) == "Not stated"


def test_ai_finding_is_confidence_unspecified_model_method():
    # Model-level guard mirrors the template filter's logic and is usable by
    # any future consumer (API, other templates) without re-deriving it.
    unspecified = AIFinding(confidence=0.0, evidence={"confidence_basis": _NO_CONFIDENCE_BASIS_TEXT})
    assert unspecified.is_confidence_unspecified() is True

    measured_zero = AIFinding(confidence=0.0, evidence={"source": "test"})
    assert measured_zero.is_confidence_unspecified() is False

    measured_nonzero = AIFinding(confidence=42.0, evidence={"confidence_basis": _NO_CONFIDENCE_BASIS_TEXT})
    assert measured_nonzero.is_confidence_unspecified() is False

    no_evidence = AIFinding(confidence=0.0, evidence=None)
    assert no_evidence.is_confidence_unspecified() is False


def test_findings_ledger_renders_not_stated_for_pattern_discovery(client):
    # End-to-end through the findings ledger template: a persisted Phase-2C
    # style finding (confidence=0 + confidence_basis) must show "—", not "0".
    _finding(
        finding_type="PATTERN_DISCOVERY",
        title="REPEATED_DIRECTION_FAILURE: 2 episode(s) on NIFTY",
        confidence=0.0,
        evidence={"confidence_basis": _NO_CONFIDENCE_BASIS_TEXT, "evidence_used": []},
    )
    resp = client.get("/cai/findings/")
    assert resp.status_code == 200
    html = resp.content.decode()
    assert "REPEATED_DIRECTION_FAILURE" in html
    assert "<td>Not stated</td>" in html
    assert "<td>0</td>" not in html


def test_finding_detail_renders_not_stated_for_pattern_discovery(client):
    f = _finding(
        finding_type="PATTERN_DISCOVERY",
        title="REPEATED_DIRECTION_FAILURE: 2 episode(s) on NIFTY",
        confidence=0.0,
        evidence={"confidence_basis": _NO_CONFIDENCE_BASIS_TEXT, "evidence_used": []},
    )
    resp = client.get(f"/cai/finding/{f.id}/")
    assert resp.status_code == 200
    html = resp.content.decode()
    assert ">Not stated</div>" in html
    assert "0%</div>" not in html
    assert "No confidence score is produced" in html  # basis exposed as tooltip


def test_finding_detail_renders_measured_confidence_normally(client):
    f = _finding(finding_type="STRATEGY_BEHAVIOR", confidence=72.0, evidence={"source": "test"})
    resp = client.get(f"/cai/finding/{f.id}/")
    html = resp.content.decode()
    assert "<div class=\"k\">Confidence</div><div class=\"v\">72%</div>" in html


def test_confidence_display_fix_requires_no_migration():
    # Presentation-only fix: no schema change.  The AIFinding.confidence
    # column stays a plain non-null FloatField default=0.0; "not stated" is
    # derived from evidence at read time, never stored as a new column.
    field = AIFinding._meta.get_field("confidence")
    assert field.get_internal_type() == "FloatField"
    assert field.null is False
    assert field.default == 0.0

def test_legacy_pattern_row_without_stored_basis_is_not_stated():
    # Rows persisted before evidence.confidence_basis was stored still carry the
    # fixed sentence cai.ai_rules appends to every Phase 2C summary.
    from cai.templatetags.cai_ui import format_confidence

    legacy = AIFinding(
        finding_type="PATTERN_DISCOVERY", confidence=0.0, evidence={"evidence_used": []},
        summary="2 of 2 closed episode(s) ... No confidence score is stated: an occurrence "
                "count over observed episodes is not a probability.",
    )
    assert legacy.is_confidence_unspecified() is True
    assert format_confidence(legacy) == "Not stated"


def test_dashboard_needs_attention_shows_not_stated(client):
    _finding(finding_type="PATTERN_DISCOVERY", status="NEW", confidence=0.0,
             title="Pattern row for dashboard",
             evidence={"confidence_basis": _NO_CONFIDENCE_BASIS_TEXT})
    html = client.get("/cai/dashboard/").content.decode()
    assert "Pattern row for dashboard" in html
    assert "conf Not stated" in html
    assert "conf 0%" not in html


def test_real_phase2c_router_output_renders_not_stated():
    # Round-trip the actual router output shape rather than a hand-made dict.
    from cai.ai_rules import _failure_pattern_findings
    from cai.templatetags.cai_ui import format_confidence

    bundle = {"index": "NIFTY", "patterns": [{
        "pattern_type": "REPEATED_NO_FAVORABLE_EXCURSION", "pattern_id": "PAT-000000000000",
        "episode_count": 2, "episode_population": 2, "evaluable_episode_count": 2,
        "recurring": True, "causal_status": "observed", "evidence_kind": "OBSERVED_EXCURSION",
        "supporting_episode_refs": ["EP-aaaaaaaaaaaa", "EP-bbbbbbbbbbbb"],
        "lesson": "Observed in 2 closed episode(s)...", "confidence": None,
    }]}
    (f,) = _failure_pattern_findings({"failure_patterns": bundle, "index": "NIFTY"})
    row = AIFinding(confidence=f["confidence"], summary=f["summary"],
                    evidence={"confidence_basis": f["confidence_basis"]})
    assert f["confidence"] == 0
    assert format_confidence(row) == "Not stated"
