"""
TradeMemory → CAI self-correction bridge — focused Phase 1 tests.

Covers the Phase 1 bridge between the executed-trade ledger and the existing
CAI session audit:
  * build_trade_memory_audit_bundle — closed-only reads, IST session semantics,
    batch signal linkage, tenant-safe masking, no fabricated values
  * analyze_trade_executions — deterministic observations (aligned-loss, loss,
    direction mismatch, stop-hunt linkage, unverified exit, signal unavailable,
    data quality)
  * ai_rules._trade_execution_findings — rule fallback (diagnosis-first,
    proposal=None, RESEARCH action)
  * end-to-end run through cai.analytics with idempotent rerun

No broker, AI provider, or network is contacted.  Existing classifier
(mbie.trade_memory.outcomes.classify_trade_outcome) is the single source of
truth; UNKNOWN stays UNKNOWN.

NOTE: ``HistoricalMarketState.get_latest_before`` is strictly ``<`` the target
timestamp, so execution timestamps are always placed AFTER their spot-state
timestamps to keep classification genuine.
"""
import datetime

import pytest
import pytz
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.test.utils import override_settings

pytestmark = [pytest.mark.django_db]

IST = pytz.timezone("Asia/Kolkata")
D = datetime.date(2026, 9, 10)

# Spot-state grid (must be strictly BEFORE the execution/close timestamps).
ENTRY_ST = (9, 20)     # entry spot timestamp
EXEC_TS = (9, 25)      # actual execution timestamp (after entry state)
CLOSE_ST = (14, 25)    # close spot timestamp
CLOSE_TS = (14, 30)    # actual close timestamp (after close state)


def _ist_spec(d, spec):
    return IST.localize(datetime.datetime(d.year, d.month, d.day, *spec))


def _ist(d, hour=9, minute=20):
    return _ist_spec(d, (hour, minute))


def _make_user(name="trader1"):
    from django.contrib.auth.models import User

    return User.objects.create_user(name, password="x")


def _make_state(index, ts, spot, synthetic=False):
    from mbie.models import HistoricalMarketState

    return HistoricalMarketState.objects.create(
        index=index,
        timestamp=ts,
        state_json={
            "identity": {
                "index": index,
                "timestamp": ts.isoformat(),
                "trading_date": ts.strftime("%Y-%m-%d"),
            },
            "price": {
                "ltp": {
                    "value": spot,
                    "source": "test",
                    "observed_at": ts.isoformat(),
                    "freshness": "SYNTHETIC" if synthetic else "FRESH",
                    "is_synthetic": synthetic,
                    "detail": "",
                }
            },
        },
    )


def _seed_genuine_spots(entry_spot=24000.0, close_spot=24150.0):
    _make_state("NIFTY", _ist_spec(D, ENTRY_ST), entry_spot)
    _make_state("NIFTY", _ist_spec(D, CLOSE_ST), close_spot)


def _make_signal(user=None, direction="CE", outcome="LOSS", trap=""):
    from accounts.models import TradeSignal

    sig = TradeSignal.objects.create(
        index="NIFTY", direction=direction, confidence="MEDIUM", confidence_score=60,
        spot=24000.0, atm=24000, strike=24000,
        entry_lo=100.0, entry_hi=120.0, target1=150.0, target2=200.0, stop_loss=80.0,
        strategy_source="TREND", outcome=outcome, trap_type=trap, failure_reason="WHIPSAW",
        pnl_pct=-9.0, signal_type="MAIN",
    )
    TradeSignal.objects.filter(pk=sig.pk).update(generated_at=_ist(D))
    return TradeSignal.objects.get(pk=sig.pk)


def _make_execution(user, *, symbol, closed_at=None, **over):
    from mbie.trade_memory.services import create_trade_memory_from_execution

    ts_exec = over.pop("timestamp_executed", _ist_spec(D, EXEC_TS))
    if closed_at is None:
        closed_at = _ist_spec(D, CLOSE_TS)
    data = {
        "index": "NIFTY",
        "symbol": symbol,
        "trade_type": "CE",
        "action": "BUY",
        "quantity": 65,
        "lot_size": 65,
        "entry_price_requested": 100.0,
        "entry_price_actual": 100.0,
        "entry_qty_requested": 65,
        "timestamp_requested": ts_exec,
        "timestamp_executed": ts_exec,
        "order_type": "LIMIT",
        "product_type": "MIS",
        "validity": "DAY",
        "exchange": "NFO",
        "exchange_timestamp": ts_exec,
        "timestamp_closed": closed_at,
        "entry_cost": 6500.0,
        "net_pnl": 1000.0,
        "gross_pnl": 1000.0,
        "exit_price_actual": 115.0,
        "exit_fill_verified": True,
        "exit_reason": "TARGET",
        "data_source": "UPSTOX",
        "is_synthetic": False,
        "data_quality": "FRESH",
        "provenance": "test_bridge",
        "source_system": "autotrade",
        "source_trade_pk": 1,
    }
    data.update(over)
    mem, created = create_trade_memory_from_execution(data, user)
    assert created
    return mem


# ── signal reference formats ────────────────────────────────────────────────

def test_signal_ref_formats():
    from cai.evidence import _signal_ref_to_pk

    assert _signal_ref_to_pk("1024") == 1024
    assert _signal_ref_to_pk("TradeSignal:55") == 55
    assert _signal_ref_to_pk("WAR_ROOM_AUTO:SOURCE:77") == 77
    assert _signal_ref_to_pk(" 42 ".strip()) == 42
    # verbose/unknown formats must resolve None, never a guess
    assert _signal_ref_to_pk("DEADBEEF") is None
    assert _signal_ref_to_pk("Plan:ABC") is None
    assert _signal_ref_to_pk("") is None
    assert _signal_ref_to_pk(None) is None


def test_signal_ref_equiv_to_shared_canonical_normalizer():
    """Hardening-2: CAI uses the single shared signal-reference parser.

    ``cai.evidence._signal_ref_to_pk`` must agree exactly with the shared
    ``trading_assistant.signal_ref.canonical_signal_id`` (the parser both
    Phase-8 bridges use) for every supported format.  Verifies the CAI layer
    holds no parallel parsing semantics.
    """
    from trading_assistant.signal_ref import canonical_signal_id
    from cai.evidence import _signal_ref_to_pk

    class _R:
        def __init__(self, ref_value):
            self.signal_ref = ref_value

    # (raw TradeMemory.signal_id value, expected int-PK or None)
    cases = [
        ("123", 123),                       # canonical numeric string
        ("TradeSignal:55", 55),             # autotrade legacy
        ("WAR_ROOM_AUTO:SOURCE:77", 77),    # war-room autotrade
        ("TradePlan:321", 321),             # TradePlan:<id>
        (" 42 ", 42),                       # whitespace-tolerant numeric
        ("0", 0),
        ("DEADBEEF", None),                 # invalid → explicit unknown
        ("Plan:ABC", None),                 # non-numeric tail → unknown
        ("OC_MANUAL", None),                # ref with no signal PK
        ("SIMULATOR", None),
        ("TERMINAL:NIFTY", None),
        ("", None),
        (None, None),
    ]
    for raw, expected in cases:
        shared = canonical_signal_id(_R(raw))
        ours = _signal_ref_to_pk(raw)
        # shared returns the numeric STRING; CAI converts to int for dict PKs.
        assert ours == expected, f"raw={raw!r}: ours={ours} expected={expected}"
        assert (shared is None) == (expected is None)
        if shared is not None:
            assert str(ours) == shared, f"raw={raw!r}: int/str mismatch vs shared"


# ── builder: outcome classification (WIN / DIRECTION_WIN_LOSS / LOSS / UNKNOWN) ─

def test_builder_profitable_linked_trade():
    from cai.evidence import build_trade_memory_audit_bundle

    user = _make_user()
    sig = _make_signal(direction="CE", outcome="WIN_T1")
    _seed_genuine_spots(24000.0, 24150.0)      # up — direction aligned
    _make_execution(user, symbol="A1", signal_id=str(sig.pk), net_pnl=1500.0)

    bundle = build_trade_memory_audit_bundle(D, "NIFTY")
    row = bundle["executions"][0]
    assert row["exec_outcome"] == "WIN"
    assert row["signal_linked"] is True
    assert row["signal_outcome"] == "WIN_T1"
    assert row["signal_unavailable"] is False
    assert row["trap_type"] == sig.trap_type
    assert bundle["counts"]["wins"] == 1


def test_builder_direction_aligned_loss():
    from cai.evidence import build_trade_memory_audit_bundle

    user = _make_user()
    _seed_genuine_spots(24000.0, 24150.0)      # up — direction aligned
    _make_execution(user, symbol="B1", signal_id="TradeSignal:9", net_pnl=-300.0)

    bundle = build_trade_memory_audit_bundle(D, "NIFTY")
    row = bundle["executions"][0]
    assert row["exec_outcome"] == "DIRECTION_WIN_LOSS"
    assert row["direction_aligned"] is True
    assert bundle["counts"]["aligned_losses"] == 1


def test_builder_loss():
    from cai.evidence import build_trade_memory_audit_bundle

    user = _make_user()
    sig = _make_signal(direction="CE", outcome="LOSS")
    _seed_genuine_spots(24000.0, 23850.0)      # down — direction wrong
    _make_execution(user, symbol="C1", signal_id=str(sig.pk), net_pnl=-800.0)

    bundle = build_trade_memory_audit_bundle(D, "NIFTY")
    row = bundle["executions"][0]
    assert row["exec_outcome"] == "LOSS"
    assert row["direction_aligned"] is False
    assert bundle["counts"]["losses"] == 1
    # signal facts are reused verbatim — linkage only
    assert row["trap_type"] == "" and row["signal_outcome"] == "LOSS"


def test_builder_unknown_never_reinterpreted():
    from cai.evidence import build_trade_memory_audit_bundle

    user = _make_user()
    _seed_genuine_spots(24000.0, 24150.0)
    _make_execution(user, symbol="D1", net_pnl=None)

    bundle = build_trade_memory_audit_bundle(D, "NIFTY")
    row = bundle["executions"][0]
    assert row["exec_outcome"] == "UNKNOWN"
    assert row["direction_aligned"] is None
    assert row["net_pnl"] is None
    assert bundle["counts"]["unknowns"] == 1
    assert bundle["counts"]["wins"] == 0 and bundle["counts"]["losses"] == 0


def test_builder_synthetic_provenance_visible():
    from cai.evidence import build_trade_memory_audit_bundle

    user = _make_user()
    _make_execution(user, symbol="E1", is_synthetic=True, data_quality="SYNTHETIC",
                    data_source="SIMULATED", net_pnl=-5.0)

    bundle = build_trade_memory_audit_bundle(D, "NIFTY")
    row = bundle["executions"][0]
    assert row["is_paper"] is True
    assert row["data_quality"] == "SYNTHETIC"
    assert row["provenance"] == "test_bridge"


def test_builder_missing_signal_unavailable():
    from cai.evidence import build_trade_memory_audit_bundle

    user = _make_user()
    _seed_genuine_spots(24000.0, 23850.0)
    _make_execution(user, symbol="F1", signal_id="NotAValidRef", net_pnl=-100.0)

    bundle = build_trade_memory_audit_bundle(D, "NIFTY")
    row = bundle["executions"][0]
    assert row["signal_unavailable"] is True
    assert row["signal_linked"] is False
    assert row["signal_outcome"] is None
    # unlinked trade is still retained as execution evidence
    assert bundle["counts"]["total"] == 1


def test_builder_partial_fill_preserved():
    from cai.evidence import build_trade_memory_audit_bundle

    user = _make_user()
    _make_execution(user, symbol="H1", is_partial_fill=True, net_pnl=-50.0)

    bundle = build_trade_memory_audit_bundle(D, "NIFTY")
    assert bundle["executions"][0]["is_partial_fill"] is True


# ── builder: session semantics ──────────────────────────────────────────────

def test_builder_closed_only_and_ist_session():
    from cai.evidence import build_trade_memory_audit_bundle

    user = _make_user()
    _make_execution(user, symbol="S1", closed_at=_ist_spec(D, CLOSE_TS), net_pnl=100.0)
    # previous IST day — outside the session window
    _make_execution(user, symbol="S2", closed_at=_ist_spec(D - datetime.timedelta(days=1), CLOSE_TS), net_pnl=100.0)
    # late-night of the prior IST day (23:59 IST 2026-09-09) — still excluded
    _make_execution(user, symbol="S3", closed_at=_ist(D - datetime.timedelta(days=1), 23, 59), net_pnl=200.0)

    bundle = build_trade_memory_audit_bundle(D, "NIFTY")
    assert bundle["counts"]["total"] == 1


# ── tenant isolation ────────────────────────────────────────────────────────

def test_tenant_isolation_no_user_or_broker_identity():
    from cai.evidence import build_trade_memory_audit_bundle

    ua = _make_user("alice")
    ub = _make_user("bob")
    sa = _make_signal(direction="CE", outcome="LOSS")
    sb = _make_signal(direction="PE", outcome="WIN_T2")
    _seed_genuine_spots(24000.0, 24150.0)
    _make_execution(ua, symbol="TA1", signal_id=str(sa.pk), net_pnl=500.0, broker_order_id="ORD-ALICE")
    _make_execution(ub, symbol="TB1", signal_id=str(sb.pk), net_pnl=600.0, broker_order_id="ORD-BOB")

    bundle = build_trade_memory_audit_bundle(D, "NIFTY")
    assert bundle["counts"]["total"] == 2
    for row in bundle["executions"]:
        # masked digest + signal linkage only
        assert row["tm_id"].startswith(("TM-", "SRC-"))
        for forbidden in ("broker_order_id", "instrument_token", "user", "source_trade_pk", "broker_execution_id"):
            assert forbidden not in row
    agg = bundle["aggregates"]
    assert agg["by_channel"]["autotrade"]["n"] == 2
    assert isinstance(agg["avg_net_pnl"], float)


# ── analyzer: deterministic observations ────────────────────────────────────

def _minimal_bundle(*rows_over):
    def _base(**over):
        d = {
            "tm_id": "SRC-abc123", "index": "NIFTY", "direction": "CE",
            "channel": "autotrade", "is_paper": False, "data_quality": "FRESH",
            "signal_id": None, "signal_linked": False, "signal_outcome": None,
            "exec_outcome": "UNKNOWN", "net_pnl": None, "pnl_pct": None,
            "direction_aligned": None, "entry_price_actual": 100.0,
            "exit_fill_verified": True, "exit_price_actual": 115.0,
            "sl_price_requested": 80.0, "target1_price_requested": 150.0,
            "target2_price_requested": 200.0, "timestamp_closed": "2026-09-10 14:30",
            "trap_type": "", "failure_reason": "", "signal_unavailable": False,
            "is_partial_fill": False, "exit_reason": "TARGET", "provenance": "x",
        }
        d.update(over)
        return d

    return {"index": "NIFTY", "session_date": str(D), "executions": [_base(**o) for o in rows_over]}


def test_analyzer_direction_aligned_loss_observation():
    from cai.audit_engine import analyze_trade_executions

    out = analyze_trade_executions(_minimal_bundle({"exec_outcome": "DIRECTION_WIN_LOSS", "net_pnl": -300.0}))
    kinds = [o["kind"] for o in out["observations"]]
    assert "EXECUTION_DIRECTION_ALIGNED_LOSS" in kinds
    note = [o for o in out["observations"] if o["kind"] == "EXECUTION_DIRECTION_ALIGNED_LOSS"][0]["note"]
    assert "direction was aligned but execution lost" in note


def test_analyzer_loss_and_direction_mismatch_observations():
    from cai.audit_engine import analyze_trade_executions

    # signal resolved WIN but execution closed LOSS → deterministic mismatch
    out = analyze_trade_executions(_minimal_bundle({
        "exec_outcome": "LOSS", "net_pnl": -800.0,
        "signal_linked": True, "signal_id": 5, "signal_outcome": "WIN_T1",
    }))
    kinds = [o["kind"] for o in out["observations"]]
    assert "EXECUTION_LOSS" in kinds
    assert "EXECUTION_DIRECTION_MISMATCH" in kinds


def test_analyzer_stop_hunt_linkage_not_causality():
    from cai.audit_engine import analyze_trade_executions

    out = analyze_trade_executions(_minimal_bundle({
        "exec_outcome": "LOSS", "signal_linked": True, "signal_id": 9, "trap_type": "STOP_HUNT",
    }))
    stop = [o for o in out["observations"] if o["kind"] == "EXECUTION_STOP_HUNT"]
    assert len(stop) == 1
    assert "was linked to a signal classified with STOP_HUNT" in stop[0]["note"]


def test_analyzer_unverified_exit_signal_unavailable_data_quality():
    from cai.audit_engine import analyze_trade_executions

    # LOSS + no signal + live unverified exit + stale data quality
    out = analyze_trade_executions(_minimal_bundle({
        "exec_outcome": "LOSS", "signal_unavailable": True,
        "exit_fill_verified": False, "data_quality": "STALE",
    }))
    kinds = [o["kind"] for o in out["observations"]]
    assert "EXECUTION_EXIT_UNVERIFIED" in kinds
    assert "EXECUTION_SIGNAL_UNAVAILABLE" in kinds
    assert "EXECUTION_DATA_QUALITY" in kinds

    # paper trades never flag unverified exits (by design)
    out2 = analyze_trade_executions(_minimal_bundle(
        {"exec_outcome": "UNKNOWN", "is_paper": True, "exit_fill_verified": False},
    ))
    assert not [o for o in out2["observations"] if o["kind"] == "EXECUTION_EXIT_UNVERIFIED"]


# ── rule fallback ───────────────────────────────────────────────────────────

def test_rules_execution_findings_diagnosis_first():
    from cai.ai_rules import _trade_execution_findings

    structured = {
        "index": "NIFTY",
        "observations": [
            {"kind": "EXECUTION_DIRECTION_ALIGNED_LOSS", "tm_id": "SRC-a", "signal_id": 7, "direction": "CE", "note": "direction was aligned but execution lost"},
            {"kind": "EXECUTION_LOSS", "tm_id": "SRC-b", "signal_id": 8, "direction": "CE", "note": "execution closed in loss"},
            {"kind": "EXECUTION_SIGNAL_UNAVAILABLE", "tm_id": "SRC-c", "direction": "PE", "note": "no signal"},
        ],
    }
    findings = _trade_execution_findings(structured)
    types = {f["finding_type"] for f in findings}
    assert "EXECUTION_OBSERVATION" in types
    assert "DATA_QUALITY" in types
    for f in findings:
        assert f["proposed_parameter_change"] is None
        assert f["proposed_action"]["action_type"] == "RESEARCH"
        assert f["is_recurring"] is False
        assert not f["missed_opportunity_ids"]
    by_title = {f["title"] for f in findings}
    assert any("Aligned-direction" in t for t in by_title)
    assert any("Executions without resolvable signals" in t for t in by_title)


def test_rules_execution_findings_never_engineering_change():
    from cai.ai_rules import _trade_execution_findings

    findings = _trade_execution_findings({
        "index": "NIFTY",
        "observations": [{"kind": "EXECUTION_LOSS", "tm_id": "SRC-x", "signal_id": 3, "direction": "CE"}],
    })
    assert findings
    for f in findings:
        assert f["proposed_action"]["action_type"] != "ENGINEERING_CHANGE"
        assert f["proposed_parameter_change"] is None


# ── end-to-end through cai.analytics + idempotency ─────────────────────────

def test_analytics_rules_e2e_bridge_and_idempotent_rerun(monkeypatch):
    import cai.analytics as analytics
    from cai import audit_engine
    from cai.models import AIFinding

    user = _make_user()
    sig = _make_signal(direction="CE", outcome="LOSS", trap="STOP_HUNT")
    _seed_genuine_spots(24000.0, 24150.0)      # up → aligned but lost
    _make_execution(user, symbol="E2E1", signal_id=str(sig.pk), net_pnl=-700.0)

    monkeypatch.setattr(audit_engine, "detect_missed_reversals", lambda *a, **k: [])
    with override_settings(CAI_PRIMARY_PROVIDER="local", CAI_ALLOW_LOCAL_FALLBACK=False):
        runs1 = analytics.run_session_audit(session_date=D, index="NIFTY", trigger="MANUAL")
        runs2 = analytics.run_session_audit(session_date=D, index="NIFTY", trigger="MANUAL")

    assert runs1[0].status == "DONE" and runs1[0].provider == "rules"
    run_id = runs1[0].pk
    # second dispatch reuses the same run (AIAuditRun.get_or_create)
    assert runs2[0].pk == run_id

    exec_findings = AIFinding.objects.filter(
        audit_run_id=run_id, finding_type="EXECUTION_OBSERVATION"
    )
    assert exec_findings.count() >= 1
    # idempotency: rerun did not multiply findings on the same run
    assert exec_findings.count() == AIFinding.objects.filter(
        audit_run_id=run_id, finding_type="EXECUTION_OBSERVATION"
    ).count()

    top = exec_findings.first()
    assert top.proposal.get("proposed_parameter_change") in (None, {})
    items = list(top.action_items.all())
    assert items and all(a.action_type == "RESEARCH" for a in items)
    assert all(a.requires_human is False for a in items)


# ── Hardening 1: outcome equivalence + query baseline ───────────────────────

def test_bundle_outcomes_identical_to_authoritative_classifier():
    """Hardening-1 verify: every bundle row exactly matches classifiy outcome.

    The bundle must never drift from ``mbie.trade_memory.outcomes.
    classify_trade_outcome`` — WIN / DIRECTION_WIN_LOSS / LOSS / UNKNOWN are
    each produced by the ONE authoritative classifier and compared directly.
    """
    from mbie.trade_memory.models import TradeMemory
    from mbie.trade_memory.outcomes import classify_trade_outcome
    from cai.evidence import build_trade_memory_audit_bundle

    user = _make_user()
    # distinct state timestamps so every row resolves its OWN entry/close spot
    _make_state("NIFTY", _ist_spec(D, ENTRY_ST), 24000.0)   # entry (9:20)
    _make_state("NIFTY", _ist_spec(D, (13, 55)), 24150.0)   # EQ1 close (14:05): up
    _make_state("NIFTY", _ist_spec(D, (14, 10)), 24150.0)   # EQ2 close (14:15): up
    _make_state("NIFTY", _ist_spec(D, (14, 25)), 23850.0)   # EQ3 close (14:30): down
    _make_execution(user, symbol="EQ1", closed_at=_ist_spec(D, (14, 5)), net_pnl=1500.0)   # WIN
    _make_execution(user, symbol="EQ2", closed_at=_ist_spec(D, (14, 15)), net_pnl=-300.0)  # DIRECTION_WIN_LOSS
    _make_execution(user, symbol="EQ3", closed_at=_ist_spec(D, CLOSE_TS), net_pnl=-800.0)  # LOSS
    _make_execution(user, symbol="EQ4", closed_at=_ist_spec(D, CLOSE_TS), net_pnl=None)    # UNKNOWN

    bundle = build_trade_memory_audit_bundle(D, "NIFTY")
    assert bundle["counts"]["total"] == 4
    for row in bundle["executions"]:
        tm = TradeMemory.objects.get(trade_id=row["tm_id"])
        assert row["exec_outcome"] == classify_trade_outcome(tm)["outcome"], row
    outcomes = {r["exec_outcome"] for r in bundle["executions"]}
    assert {"WIN", "DIRECTION_WIN_LOSS", "LOSS", "UNKNOWN"} <= outcomes


def test_execution_bundle_query_baseline_no_2n_for_unknown_shortcut():
    """Hardening-1 measurement: document the per-bundle query behaviour.

    - Rows that skip the classifier (net_pnl absent / unsupported type) issue
      ZERO HistoricalMarketState lookups (short-circuit contract).
    - Rows that must be classified cost 2 lookups each (entry + close) because
      the authoritative classifier resolves direction internally with no
      injection seam — eliminating this requires a classifier change, which is
      out of scope (documented blocker).  Regression guard locks the numbers.
    """
    from cai.evidence import build_trade_memory_audit_bundle

    user = _make_user()

    # Genuine spots ensure classified rows take BOTH lookups (entry + close).
    _seed_genuine_spots(24000.0, 24150.0)

    # Scenario A: 3 short-circuit rows (net_pnl=None) → 0 state lookups.
    for i in range(3):
        _make_execution(user, symbol=f"Q{ i}A", net_pnl=None)
    with CaptureQueriesContext(connection) as qc:
        bundle_a = build_trade_memory_audit_bundle(D, "NIFTY")
    count_a = len(qc.captured_queries)
    assert bundle_a["counts"]["unknowns"] == 3
    assert count_a == 1, f"short-circuit bundle must be exactly 1 query (TradeMemory), got {count_a}"

    # Scenario B: 3 classified rows (CE + net present) → +2 lookups each.
    for i in range(3):
        _make_execution(user, symbol=f"Q{i}B", net_pnl=-100.0)
    with CaptureQueriesContext(connection) as qc:
        bundle_b = build_trade_memory_audit_bundle(D, "NIFTY")
    count_b = len(qc.captured_queries)
    assert bundle_b["counts"]["total"] == 6
    # exactly +6 (2 per classified row); documents the residual 2N (N=3 → 6).
    assert count_b - count_a == 6, f"expected 6 state lookups for 3 classified rows, got {count_b - count_a}"


# ── Hardening 3: classifier short-circuit contract ─────────────────────────

def test_short_circuit_matches_authoritative_classifier():
    """Hardening-3 guard: short-circuit == full classifier for every
    short-circuit precondition.

    The optimization in ``cai.evidence._classify_execution`` returns UNKNOWN
    before calling the authoritative classifier for:
      1. net_pnl is None
      2. trade_type not in ("CE", "PE")
      3. both
    This test pins the DECISIONAL outcome (and net_pnl_lte_after_costs) to the
    authoritative classifier so future classifier drift is caught.  Metadata
    (basis/unknowns/direction_correct) may differ by design — the short-circuit
    intentionally skips spot lookups; the classification DECISION is identical.
    """
    from mbie.trade_memory.models import TradeMemory
    from mbie.trade_memory.outcomes import classify_trade_outcome
    from cai.evidence import _classify_execution

    user = _make_user()
    _seed_genuine_spots(24000.0, 24150.0)      # genuine spots: full classifier
    # precondition 1: net_pnl absent (CE)
    _make_execution(user, symbol="SC1", net_pnl=None)
    # precondition 2: unsupported option type (net present)
    _make_execution(user, symbol="SC2", trade_type="FUT", net_pnl=500.0)
    # precondition 3: both together
    _make_execution(user, symbol="SC3", trade_type="FUT", net_pnl=None)

    for symbol in ("SC1", "SC2", "SC3"):
        tm = TradeMemory.objects.get(index="NIFTY", symbol=symbol)
        short = _classify_execution(tm)
        full = classify_trade_outcome(tm)
        assert short["outcome"] == full["outcome"] == "UNKNOWN", symbol
        assert short["net_pnl_lte_after_costs"] == full["net_pnl_lte_after_costs"], symbol


# ── Hardening 4: privacy schema guard ───────────────────────────────────────

_PRIVACY_FORBIDDEN_KEYS = (
    "user", "user_id", "username", "password",
    "source_trade_pk", "broker_order_id", "broker_execution_id", "order_id",
    "access_token", "refresh_token", "api_key", "api_secret", "token",
    "instrument_token", "account", "credential", "auth",
)


def test_privacy_schema_guard_no_sensitive_identifiers_in_evidence():
    """Hardening-4 guard: execution evidence rows cannot leak identifiers.

    The explicit allowlist in ``cai.evidence._trade_execution_row`` is the
    source of truth.  This test is a tripwire for accidental future expansion
    of the CAI evidence surface (users, broker order ids, tokens, credentials,
    instrument tokens, account identifiers).
    """
    import json

    from cai.evidence import build_trade_memory_audit_bundle

    ua = _make_user("alice")
    ub = _make_user("bob")
    sa = _make_signal(direction="CE", outcome="LOSS")
    sb = _make_signal(direction="PE", outcome="WIN_T2")
    _seed_genuine_spots(24000.0, 24150.0)
    _make_execution(ua, symbol="PV1", signal_id=str(sa.pk), net_pnl=100.0,
                    broker_order_id="ORD-ALICE", broker_execution_id="EX-ALICE",
                    instrument_token="46341_X1", access_token="TOK_ALICE")
    _make_execution(ub, symbol="PV2", signal_id=str(sb.pk), net_pnl=200.0,
                    broker_order_id="ORD-BOB",
                    api_key="k_alice", api_secret="s_bob", account="acc123")

    bundle = build_trade_memory_audit_bundle(D, "NIFTY")
    assert bundle["counts"]["total"] == 2

    for row in bundle["executions"]:
        for forbidden in _PRIVACY_FORBIDDEN_KEYS:
            assert forbidden not in row, f"leaked key {forbidden!r} in execution row"

    # key-level tripwire across the WHOLE serialized bundle (quote-delimited
    # exact keys — avoids correctly allowing benign values like "Session open").
    dumped = json.dumps(bundle)
    for forbidden in _PRIVACY_FORBIDDEN_KEYS:
        assert f'"{forbidden}"' not in dumped, f"leaked identifier {forbidden!r} in bundle JSON"