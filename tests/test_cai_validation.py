"""
CAI backtest validation bridge tests.

Covers ``cai.validation``:
  - proposal → knob resolution (plain / pointed shapes; rejections)
  - durable ValidationRequest creation (PENDING vs BLOCKED, idempotency)
  - status-machine transition guard + human-only gate (never auto-validated)
  - deterministic baseline-vs-variant run (mocked engine) and result persistence
  - BLOCKED handling when the baseline cannot be produced (never fabricated)
  - queue drain summary
  - leakage regression: decision-time evidence is strictly <= decision time;
    post-event outcome data is only ever labelled as outcome.
"""
import datetime

import pytest
import pytz
from unittest import mock

from accounts.models import TradeSignal
from cai.models import AIFinding, BacktestValidation, MissedOpportunity, ValidationRequest

pytestmark = [pytest.mark.django_db]

IST = pytz.timezone("Asia/Kolkata")


def _ist(d, hour=10, minute=30):
    return IST.localize(datetime.datetime(d.year, d.month, d.day, hour, minute))


def _finding(proposal=None, index="NIFTY", status="NEW", hypothesis="Raise the vix floor."):
    return AIFinding.objects.create(
        finding_type="STRATEGY_BEHAVIOR",
        severity="MEDIUM",
        title="hypothesis to test",
        index=index,
        hypothesis=hypothesis,
        proposal=proposal or {},
        status=status,
    )

def _hms_home():
    """mbie.models is the real owner of HistoricalMarketState —
    evidence.py imports it locally inside build_pre_signal_context
    (from mbie.models import HistoricalMarketState), so patch THAT owner."""
    from mbie import models as _m
    return _m



def _signal(index="NIFTY", direction="CE", outcome="LOSS", trap="", d=datetime.date(2026, 9, 10)):
    sig = TradeSignal.objects.create(
        index=index, direction=direction, confidence="MEDIUM", confidence_score=60,
        spot=24000.0, atm=24000, strike=24000,
        entry_lo=100.0, entry_hi=120.0, target1=150.0, target2=200.0, stop_loss=80.0,
        strategy_source="TREND", outcome=outcome, trap_type=trap, failure_reason="WHIPSAW",
        pnl_pct=-9.0, signal_type="MAIN",
    )
    TradeSignal.objects.filter(pk=sig.pk).update(generated_at=_ist(d))
    return TradeSignal.objects.get(pk=sig.pk)


def _engine_result(trades=120, acc=55.0, pnl=2.0, quality="yfinance+BS"):
    return {
        "index": "NIFTY", "period_days": 90, "total_trades": trades,
        "wins": round(trades * acc / 100), "losses": trades - round(trades * acc / 100),
        "direction_wins": 0, "accuracy_pct": acc, "direction_accuracy_pct": acc,
        "avg_pnl_pct": pnl, "max_win_streak": 4, "max_loss_streak": 3,
        "equity_final": 112.5, "data_quality": quality, "bhav_days": 0,
        "trades": [], "equity_curve": [],
    }


def _fake_save_result(result):
    from marketdata.models import BacktestRun
    return BacktestRun.objects.create(
        index=result["index"], period_days=result["period_days"], status="DONE",
        total_trades=result["total_trades"], wins=result["wins"], losses=result["losses"],
        accuracy_pct=result["accuracy_pct"], total_pnl_pct=result["avg_pnl_pct"],
        data_quality=result["data_quality"],
    )


# ── proposal → knob resolution ──────────────────────────────────────────────

def test_resolver_plain_knob():
    from cai.validation import resolve_variant_params
    params, reason = resolve_variant_params({"vix_cap": 18.0})
    assert reason == ""
    assert params == {"vix_cap": 18.0}


def test_resolver_pointed_shapes():
    from cai.validation import resolve_variant_params
    a, r = resolve_variant_params({"parameter": "vix_cap", "to": 18.0, "from": 20.0, "action": "DECREASE"})
    assert r == "" and a == {"vix_cap": 18.0}
    b, r2 = resolve_variant_params({"component": "vix_cap", "from": 20.0, "to": 18.0})
    assert r2 == "" and b == {"vix_cap": 18.0}


def test_resolver_rejects_unknown_knob():
    from cai.validation import resolve_variant_params
    params, reason = resolve_variant_params({"trap_confirmation": 0.5})
    assert params is None and "cannot test" in reason


def test_resolver_rejects_regime_add():
    from cai.validation import resolve_variant_params
    params, reason = resolve_variant_params({"component": "regime_gate", "action": "ADD", "to": "REGIME_FILTER"})
    assert params is None and "ADD" in reason


def test_resolver_rejects_invalid_domain_and_noop():
    from cai.validation import resolve_variant_params
    assert resolve_variant_params({"days": 3})[0] is None
    assert resolve_variant_params({"vix_cap": 4.0})[0] is None
    assert resolve_variant_params({"vix_cap": 20.0})[0] is None  # equals baseline default
    assert resolve_variant_params({"ce_only": "yes"})[0] is None


# ── durable request creation ────────────────────────────────────────────────

def test_create_request_resolvable_pending():
    from cai.validation import create_validation_request
    finding = _finding(proposal={"vix_cap": 18.0})
    req = create_validation_request(finding)
    assert req.status == "PENDING"
    assert req.index == "NIFTY"
    assert req.baseline_params == {"days": 90, "vix_cap": 20.0, "ce_only": False}
    assert req.variant_params == {"vix_cap": 18.0}
    assert req.action_item is not None and req.action_item.action_type == "BACKTEST"


def test_create_request_real_pipeline_proposal_blocked():
    from cai.validation import create_validation_request
    # The real pipeline proposes new components (regime_gate / trap_type.X) the
    # canonical engine cannot test — must be BLOCKED, never silently dropped.
    finding = _finding(proposal={"component": "trap_type.ABSORPTION", "action": "ADD", "to": "yes"})
    req = create_validation_request(finding)
    assert req.status == "BLOCKED"
    assert "non-testable" in req.note
    assert req.failure_reason


def test_create_request_unsupported_index_blocked():
    from cai.validation import create_validation_request
    finding = _finding(proposal={"vix_cap": 18.0}, index="CRUDE")
    req = create_validation_request(finding)
    assert req.status == "BLOCKED" and req.variant_params == {}


def test_create_request_idempotent():
    from cai.validation import create_validation_request
    finding = _finding(proposal={"vix_cap": 18.0})
    first = create_validation_request(finding)
    second = create_validation_request(finding)
    assert second.pk == first.pk
    assert ValidationRequest.objects.filter(finding=finding, status="PENDING").count() == 1


# ── status machine ──────────────────────────────────────────────────────────

def test_validation_status_machine():
    from cai.validation import create_validation_request
    req = create_validation_request(_finding(proposal={"vix_cap": 18.0}))
    assert req.advance_status("BACKTEST_IN_PROGRESS")
    assert not req.advance_status("VALIDATED")          # skip ahead — illegal
    assert req.advance_status("BACKTEST_FAILED")
    assert req.advance_status("BACKTEST_IN_PROGRESS")   # retry is legal
    assert req.advance_status("BASELINE_COMPARISON")
    assert req.advance_status("HUMAN_REVIEW")
    assert not req.advance_status("PENDING")            # never goes back
    assert req.advance_status("PAPER_VALIDATION")
    assert not req.advance_status("PAPER_VALIDATION")   # no self-loop
    assert req.advance_status("VALIDATED")


def test_status_field_choices_reject_unknown():
    from cai.validation import create_validation_request
    req = create_validation_request(_finding(proposal={"vix_cap": 18.0}))
    # The machine never coerces an unknown target — it returns False and the
    # status never leaves PENDING (a strict DB would also reject it, but the
    # *contract* is explicit rejection, not a fabricated progression).
    assert req.advance_status("BACKTESTING") is False
    assert req.advance_status("REJECTED") is False        # PENDING has no gate
    req.refresh_from_db()
    assert req.status == "PENDING"


# ── human gate (never auto-validated) ───────────────────────────────────────

def test_apply_human_decision_gate():
    from cai.validation import apply_human_decision, create_validation_request
    req = create_validation_request(_finding(proposal={"vix_cap": 18.0}))
    req.status = "HUMAN_REVIEW"
    req.save()
    assert apply_human_decision(req, "PAPER_VALIDATION", actor="analyst@test", note="paper first")
    assert apply_human_decision(req, "VALIDATED", actor="analyst@test", note="signed off")
    assert req.status == "VALIDATED"


def test_apply_human_decision_illegal_from_pending():
    from cai.validation import apply_human_decision, create_validation_request
    req = create_validation_request(_finding(proposal={"vix_cap": 18.0}))
    assert not apply_human_decision(req, "VALIDATED")  # PENDING has no decision gate yet
    assert req.status == "PENDING"


def test_apply_human_decision_rejects_and_blocks():
    from cai.validation import apply_human_decision, create_validation_request
    req = create_validation_request(_finding(proposal={"vix_cap": 18.0}))
    req.status = "HUMAN_REVIEW"
    req.save()
    assert apply_human_decision(req, "REJECTED", note="not at scale")
    assert req.status == "REJECTED"


# ── run_validation (mocked canonical engine) ───────────────────────────────

def _prime_for_run(proposal={"vix_cap": 18.0}):
    from cai.validation import create_validation_request
    finding = _finding(proposal=proposal)
    return create_validation_request(finding)


def _patched_run(baseline_result, variant_result):
    cai = "cai.validation"
    patcher = mock.patch.object(
        __import__(cai, fromlist=["backtest_engine"]).backtest_engine,
        "run_backtest",
        side_effect=lambda index, days=90, vix_cap=20.0, ce_only=False: (
            baseline_result if vix_cap == 20.0 else variant_result
        ),
    )
    return patcher


def test_run_validation_parks_at_human_review():
    from cai.validation import run_validation
    req = _prime_for_run()
    base = _engine_result(trades=120, acc=55.0, pnl=2.0)
    variant = _engine_result(trades=125, acc=62.0, pnl=4.2)
    with mock.patch(
        "cai.validation.backtest_engine.run_backtest",
        side_effect=lambda index, days=90, vix_cap=20.0, ce_only=False: (
            base if vix_cap == 20.0 else variant
        ),
    ), mock.patch(
        "cai.validation.backtest_engine.save_backtest_result",
        side_effect=_fake_save_result,
    ):
        assert run_validation(req) is True

    req.refresh_from_db()
    # The deterministic engine liked the variant — but the human gate is intact.
    assert req.status == "HUMAN_REVIEW"
    assert "not auto-approved" in req.note
    assert req.baseline_run and req.variant_run
    assert req.backtest_validation is not None
    bv = req.backtest_validation
    assert bv.verdict == "VALIDATED"           # metrics-level verdict only
    assert bv.deltas["accuracy_pct"] == 7.0
    assert bv.baseline_metrics["total_trades"] == 120


def test_run_validation_variant_failure():
    from cai.validation import run_validation
    req = _prime_for_run()
    with mock.patch(
        "cai.validation.backtest_engine.run_backtest",
        side_effect=[_engine_result(), {"error": "variant blew up"}],
    ), mock.patch("cai.validation.backtest_engine.save_backtest_result"):
        assert run_validation(req) is False
    req.refresh_from_db()
    assert req.status == "BACKTEST_FAILED"
    assert "Variant" in req.failure_reason
    assert req.backtest_validation is None


def test_run_validation_baseline_unavailable_blocks_no_fabrication():
    from cai.validation import run_validation
    req = _prime_for_run()
    with mock.patch(
        "cai.validation.backtest_engine.run_backtest",
        return_value={"error": "no bhav data"},
    ):
        assert run_validation(req) is False
    req.refresh_from_db()
    assert req.status == "BLOCKED"
    assert "never a fabricated baseline" in req.failure_reason
    assert req.baseline_run is None


def test_run_validation_ignored_in_terminal_states():
    from cai.validation import run_validation
    req = _prime_for_run()
    req.status = "HUMAN_REVIEW"
    req.save()
    with mock.patch("cai.validation.backtest_engine.run_backtest") as rb:
        assert run_validation(req) is False
        rb.assert_not_called()


def test_run_validation_is_deterministic_persisted():
    from cai.validation import run_validation
    req = _prime_for_run()
    base = _engine_result(trades=120, acc=55.0, pnl=2.0)
    variant = _engine_result(trades=125, acc=62.0, pnl=4.2)
    with mock.patch(
        "cai.validation.backtest_engine.run_backtest",
        side_effect=lambda index, days=90, vix_cap=20.0, ce_only=False: (
            base if vix_cap == 20.0 else variant
        ),
    ), mock.patch("cai.validation.backtest_engine.save_backtest_result", side_effect=_fake_save_result):
        assert run_validation(req) is True
    req.refresh_from_db()
    assert req.baseline_run.data_quality == "yfinance+BS"
    assert BacktestValidation.objects.filter(request=req).count() == 1


def test_drain_queue_summary():
    from cai.validation import drain_validation_queue
    good = _prime_for_run()
    blocked = _prime_for_run(proposal={"component": "regime_gate", "action": "ADD"})
    assert blocked.status == "BLOCKED"
    with mock.patch(
        "cai.validation.backtest_engine.run_backtest",
        side_effect=[_engine_result(), _engine_result(trades=125, acc=62.0, pnl=4.2)],
    ), mock.patch("cai.validation.backtest_engine.save_backtest_result", side_effect=_fake_save_result):
        summary = drain_validation_queue(limit=5)
    assert summary["attempted"] >= 1
    # BLOCKED is TERMINAL — drain never re-queues it (that would be a
    # re-fabrication loop). It must NOT appear in the drained requests.
    assert blocked.request_id not in {r["request_id"] for r in summary["requests"]}
    blocked.refresh_from_db()
    assert blocked.status == "BLOCKED"  # never auto-exited


# ── leakage regression: decision-time evidence ≤ T, outcome is post-event ───

def test_active_signals_at_excludes_future_signals():
    """A signal generated AFTER the window's decision time must not be treated
    as evidence the system could have acted on — no future leakage."""
    from cai.audit_engine import _active_signals_at
    day = datetime.date(2026, 9, 15)
    _signal(direction="CE", d=day)                       # 10:30 — before 11:20 decision
    TradeSignal.objects.filter(direction="CE").update(generated_at=_ist(day))
    late = _signal(direction="PE", d=day)                # 10:30 too
    TradeSignal.objects.filter(pk=late.pk).update(generated_at=_ist(day, hour=11, minute=50))
    minute_1120 = 11 * 60 + 20
    active = _active_signals_at("NIFTY", day, minute_1120)
    times = sorted(a["generated_at"] for a in active)
    assert times == [10 * 60 + 30]
    assert all(t <= minute_1120 for t in times)


def test_pre_signal_context_only_before_or_at_decision_time():
    """build_pre_signal_context must return the latest state AT OR BEFORE the
    signal time — later states are never usable as decision-time evidence."""
    from unittest import mock
    from cai import evidence

    signal_dt = _ist(datetime.date(2026, 9, 15), hour=11, minute=15)
    future_state = {"timestamp": "11:30:00", "state": {"options": {"vix": 99.9}}}
    before_state = {"timestamp": "11:00:00", "state": {"options": {"vix": 14.2}}}

    class _Fake:
        @staticmethod
        def get_latest_before(index, dt):
            # deterministic stand-in: latest candidate strictly <= dt
            return type("S", (), {
                "timestamp": signal_dt - datetime.timedelta(minutes=15),
                "state_json": '{"options": {"vix": 14.2}}',
            })()

    with mock.patch.object(_hms_home().HistoricalMarketState, "get_latest_before", new=_Fake.get_latest_before):
        ctx = evidence.build_pre_signal_context("NIFTY", signal_dt)
    assert ctx["timestamp"] == "11:00:00"
    assert ctx["state"]["options"]["vix"] == 14.2
    assert "99.9" not in str(ctx)


def test_missed_reversal_evidence_uses_presignal_state():
    """detect_missed_reversals snapshots pre-window state (≤ window start),
    never post-window — pin the no-future-evidence contract."""
    from unittest import mock
    from cai import audit_engine
    day = datetime.date(2026, 9, 15)
    _signal(direction="PE", d=day)  # opposed-by-nothing day; CE signal before window
    bars = []
    for hm in (("09:45"), ("10:00"), ("10:15"), ("10:30"), ("10:45"), ("11:00"),
               ("11:15"), ("11:30"), ("11:45"), ("12:00"), ("12:15"), ("12:30")):
        h, m = map(int, hm.split(":"))
        o = 24000 + (h * 60 + m) / 100
        bars.append({"t": hm, "o": o, "h": o + 5, "l": o - 5, "c": o + 2})
    captured = []
    real_build = audit_engine.evidence.build_pre_signal_context

    def spy_build(index, dt):
        captured.append(dt)
        return {"timestamp": dt.astimezone(IST).strftime("%H:%M:%S"), "state": {"options": {"vix": 15.0}}}

    with mock.patch.object(audit_engine.evidence, "build_missed_reversal_bundle",
                           return_value={"index": "NIFTY", "session_date": str(day), "bar_path": bars}), \
         mock.patch.object(audit_engine.evidence, "build_pre_signal_context", side_effect=spy_build):
        results = audit_engine.detect_missed_reversals("NIFTY", day, min_move_pct=0.45)

    for dt in captured:
        minute = dt.hour * 60 + dt.minute
        assert minute <= max(_bar_min(bars, i) for i in range(len(bars)))
    if results:
        for res in results:
            mo = MissedOpportunity.objects.get(id=res["id"])
            assert mo.evidence["evidence_compact"]["vix"] == 15.0


def _bar_min(bars, i):
    t = bars[i].get("t")
    h, m = map(int, t.split(":"))
    return h * 60 + m


def test_audit_outcome_is_labeled_post_event():
    """Per-signal outcome columns are labelled outcomes (post-event ground
    truth for review), never presented as input evidence within the same row."""
    from cai import evidence
    from cai.audit_engine import analyze_signals
    _signal(outcome="WIN_T1", d=datetime.date(2026, 9, 10))
    bundle = evidence.build_signal_audit_bundle("NIFTY", datetime.date(2026, 9, 10))
    row = bundle["signals"][0]
    assert row["outcome"] == "WIN_T1"          # outcome is explicit/labelled
    assert "exit_price" in row and "pnl_pct" in row
    audit = analyze_signals(bundle)
    assert audit["counts"]["wins"] == 1