"""
Tests for mbie.realtime_ai — Phase 7 Humanized Realtime AI.

Safety guarantees verified under test:
  - ZERO real NVIDIA / provider calls (the LangGraph consumer boundary is
    patched every time).
  - The intelligence plane never touches the fast market-data plane
    (liveprice:*/live-ticks:* keyspace) or the execution plane
    (no autotrade/execution/broker imports, no code execution).
  - A bare price/PCR move (INFORMATIONAL) NEVER triggers generation; only the
    canonical Phase 2 material-change assessment does.
  - AI failure / duplicate triggers / stale responses / DB errors degrade
    gracefully — run_insight_cycle never raises.
  - Nothing in any output contains BUY/SELL/HOLD guidance or execution fields.
"""
from __future__ import annotations

import asyncio
import ast
import contextlib
import datetime as dt
import inspect
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from mbie.realtime_ai import contracts as cc
from mbie.realtime_ai import monitor as mm
from mbie.realtime_ai import storage as ss
from mbie.realtime_ai import trigger as tt
from mbie.realtime_ai.contracts import (
    EvidenceKind,
    HumanizedInsight,
    InsightItem,
    InsightStatus,
    item as pit_item,
)
from mbie.realtime_ai.monitor import build_insight, run_insight_cycle
from mbie.realtime_ai.trigger import (
    evaluate_transition,
    is_no_high_quality_state,
    should_trigger,
    trigger_metadata,
    trigger_signature,
)
from mbie.schemas import (
    DataQuality,
    Identity,
    Institutional,
    MarketState,
    MarketStructure,
    Options,
    Orderflow,
    Price,
    SignalContext,
    Traps,
    VwapProfile,
    _present as P,
)
from mbie.temporal.models import MaterialChangeAssessment, StateDelta, TemporalEvent

pytestmark = pytest.mark.unit

INDEX = "NIFTY"
TS1 = "2026-09-10T09:30:00+05:30"
TS2 = "2026-09-10T09:31:00+05:30"

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
MONDAY_OPEN = dt.datetime(2026, 9, 14, 9, 15, tzinfo=IST)
MONDAY_0930 = dt.datetime(2026, 9, 14, 9, 30, tzinfo=IST)

_REPO = Path(__file__).resolve().parents[1]


# ══════════════════════════════════════════════════════════════════════════════
# Helpers / fixtures
# ══════════════════════════════════════════════════════════════════════════════

def make_state(
    *,
    ts: str = TS2,
    structure: str | None = "BULLISH",
    master: str | None = "BULLISH",
    ltp: float = 24150.0,
    freshness: str = "FRESH",
    pcr: float | None = 0.70,
    max_pain: float | None = 24100.0,
) -> MarketState:
    options = Options()
    if pcr is not None:
        options.pcr = P(pcr, "optionchain", freshness=freshness)
    if max_pain is not None:
        options.max_pain = P(max_pain, "optionchain", freshness=freshness)
    return MarketState(
        identity=Identity(index=INDEX, timestamp=ts, trading_date=ts[:10]),
        price=Price(ltp=P(ltp, "upstox", freshness=freshness)),
        market_structure=MarketStructure(
            structure_type=P(structure, "services.market_structure_engine.run_mse", freshness=freshness)
            if structure
            else None
        ),
        vwap_profile=VwapProfile(),
        options=options,
        orderflow=Orderflow(),
        traps=Traps(),
        institutional=Institutional(),
        signal_context=SignalContext(
            master_direction=P(master, "marketdata.master_signal_engine") if master else None
        ),
        data_quality=DataQuality(overall_freshness=freshness),
    )


def graph_ready(
    *,
    provider="test",
    model="test-model",
    setup_status="CAUTION",
    confidence="MEDIUM",
    contradictions=(),
    trap_evidence=(),
    historical_evidence=(1,),
    knowledge_evidence=(),
    structured=None,
) -> dict:
    if structured is None:
        structured = {
            "headline": "A structural shift was detected",
            "state": "Downtrend building",
            "what_changed": ["Trend flip confirmed"],
            "why_it_matters": ["Follow-through risk increases"],
            "historical_context": ["Similar setups faded earlier"],
            "trap_context": ["Watch for lower highs"],
            "contradictions": list(contradictions),
            "risk_context": ["Move not yet confirmed"],
            "confidence": confidence,
            "setup_status": setup_status,
            "evidence": [],
            "limitations": ["Deterministic test fixture"],
        }
    return {
        "request_id": "req1",
        "index": INDEX,
        "timestamp": TS2,
        "is_valid": True,
        "response_validation_passed": True,
        "structured_response": structured,
        "ai_response": {"provider": provider, "model": model},
        "errors": [],
        "contradictions": list(contradictions),
        "trap_evidence": list(trap_evidence),
        "historical_evidence": list(historical_evidence),
        "knowledge_evidence": list(knowledge_evidence),
    }


class FakeCache:
    def __init__(self):
        self.data = {}
        self.timeouts = {}

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value, timeout=None):
        self.data[key] = value
        self.timeouts[key] = timeout

    def add(self, key, value, timeout=None):
        if key in self.data:
            return False
        self.data[key] = value
        self.timeouts[key] = timeout
        return True

    def delete(self, key):
        self.data.pop(key, None)
        self.timeouts.pop(key, None)

    def keys(self):
        return list(self.data.keys())


def _row(state: MarketState) -> SimpleNamespace:
    return SimpleNamespace(index=INDEX, get_market_state=lambda: state)


@contextlib.contextmanager
def cycle_sandbox(
    *,
    previous: MarketState | None = None,
    current: MarketState | None = None,
    graph_out: dict | None = None,
    ai_exc: Exception | None = None,
    persist_exc: Exception | None = None,
    latest_exc: Exception | None = None,
    cache_cls=FakeCache,
):
    """Fully offline sandbox for the monitor: fake DB rows + fake cache + fake AI."""
    current = current or make_state()
    rows = [_row(current)]
    if previous is not None:
        rows.append(_row(previous))
    fake = cache_cls()
    calls = {"generate": 0, "persist": 0}

    def _graph(*args, **kwargs):
        calls["generate"] += 1
        if ai_exc is not None:
            raise ai_exc
        return graph_out if graph_out is not None else graph_ready()

    def _persist(state, *, skip_if_exists=True):
        calls["persist"] += 1
        if persist_exc is not None:
            raise persist_exc
        return SimpleNamespace(timestamp=state.identity.timestamp), True

    hms = MagicMock()
    if latest_exc is not None:
        hms.get_latest_n.side_effect = latest_exc
    else:
        hms.get_latest_n.return_value = rows

    with (
        patch("mbie.realtime_ai.monitor.build_snapshot", return_value=current),
        patch("mbie.realtime_ai.monitor.persist_market_state", side_effect=_persist),
        patch("mbie.realtime_ai.monitor.HistoricalMarketState", hms),
        patch("mbie.realtime_ai.storage._backend", return_value=fake),
        patch(
            "mbie.langgraph_orchestration.consumer.request_market_intelligence",
            side_effect=_graph,
        ),
    ):
        yield {"cache": fake, "calls": calls}


# ══════════════════════════════════════════════════════════════════════════════
# 1. Contract: HumanizedInsight & items
# ══════════════════════════════════════════════════════════════════════════════

class TestContracts:
    def test_item_kind_validated(self):
        i = pit_item("hello", "FACT")
        assert i.kind == "FACT"
        with pytest.raises(ValueError):
            InsightItem(text="x", kind="NOT_A_KIND")

    def test_item_unknown_kind_safe_factory(self):
        i = pit_item("x", "BOGUS")
        assert i.kind == EvidenceKind.UNKNOWN.value

    def test_roundtrip_to_from_dict(self):
        ins = HumanizedInsight(
            status="READY",
            index=INDEX,
            market_state_timestamp=TS2,
            live=[pit_item("spot 24150.0", "FACT")],
            what_changed=[pit_item("structure flipped", "EVIDENCE")],
            metadata=cc.InsightMetadata(index=INDEX, generated_at="t", market_state_timestamp=TS2),
        )
        back = HumanizedInsight.from_dict(ins.to_dict())
        assert back.status == "READY"
        assert back.live[0].text == "spot 24150.0"
        assert back.live[0].kind == "FACT"

    def test_json_serializable(self):
        ins = HumanizedInsight(status="DEGRADED", index=INDEX, market_state_timestamp=TS2)
        json.loads(ins.to_json())

    def test_setup_status_clamped(self):
        ins = HumanizedInsight(status="READY", index=INDEX, market_state_timestamp=TS2, setup_status="GO_GO_GO")
        assert ins.setup_status == "INSUFFICIENT_DATA"

    def test_setup_status_valid_kept(self):
        ins = HumanizedInsight(status="READY", index=INDEX, market_state_timestamp=TS2, setup_status="CAUTION")
        assert ins.setup_status == "CAUTION"

    def test_confidence_clamped(self):
        ins = HumanizedInsight(status="READY", index=INDEX, market_state_timestamp=TS2, confidence="99")
        assert ins.confidence == "VERY_LOW"

    def test_sections_bounded(self):
        many = [pit_item(f"f{i}", "FACT") for i in range(40)]
        ins = HumanizedInsight(status="READY", index=INDEX, market_state_timestamp=TS2, live=many)
        assert len(ins.live) == cc.SECTION_MAX_ITEMS

    def test_status_enum_values(self):
        values = {e.value for e in InsightStatus}
        assert {"READY", "DEGRADED", "UNAVAILABLE", "NO_HIGH_QUALITY_SETUP", "WARMING", "UNCHANGED", "IN_PROGRESS"} <= values

    def test_kinds_enum_values(self):
        values = {e.value for e in EvidenceKind}
        assert values == {"FACT", "EVIDENCE", "INTERPRETATION", "UNKNOWN"}

    def test_from_dict_ignores_garbage_kinds(self):
        data = HumanizedInsight(status="READY", index=INDEX, market_state_timestamp=TS2).to_dict()
        data["live"] = [{"text": "ok", "kind": "BOGUS"}, {"text": "no-kind"}]
        back = HumanizedInsight.from_dict(data)
        assert all(i.kind in EvidenceKind.__members__ for i in back.live)

    def test_no_none_text_anywhere(self):
        with cycle_sandbox(
            previous=make_state(ts=TS1, structure="BULLISH"),
            current=make_state(ts=TS2, structure="BEARISH"),
        ) as sb:
            out = run_insight_cycle(INDEX, now=MONDAY_0930)
        for section in ("live", "why", "what_changed", "historical", "trap_context",
                        "contradictions", "risk", "limitations"):
            for it in out[section]:
                assert type(it["text"]) is str and it["text"]
                assert it["kind"] in EvidenceKind.__members__


# ══════════════════════════════════════════════════════════════════════════════
# 2. Trigger: reuse Phase 2 material-change semantics
# ══════════════════════════════════════════════════════════════════════════════

class TestTrigger:
    def test_price_only_change_is_not_material(self):
        prev = make_state(ts=TS1, ltp=24000.0)
        cur = make_state(ts=TS2, ltp=24150.0)
        _, _, a = evaluate_transition(prev, cur)
        assert a.is_material is False
        assert a.change_type == "INFORMATIONAL"

    def test_structural_change_is_material(self):
        prev = make_state(ts=TS1, structure="BULLISH")
        cur = make_state(ts=TS2, structure="BEARISH")
        _, _, a = evaluate_transition(prev, cur)
        assert a.is_material is True
        assert a.change_type == "MATERIAL"

    def test_no_change_detected(self):
        prev = make_state(ts=TS1)
        cur = make_state(ts=TS2)
        deltas, _, a = evaluate_transition(prev, cur)
        # identical fields; identity.timestamp differs → still only non-material
        assert a.is_material is False
        assert a.change_type == "INFORMATIONAL"
        assert deltas

    def test_material_assessment_is_phase2_type(self):
        prev = make_state(ts=TS1, structure="BULLISH")
        cur = make_state(ts=TS2, structure="BEARISH")
        _, events, a = evaluate_transition(prev, cur)
        assert isinstance(a, MaterialChangeAssessment)
        assert isinstance(events, list)

    def test_triggering_deltas_are_state_deltas(self):
        prev = make_state(ts=TS1, structure="BULLISH")
        cur = make_state(ts=TS2, structure="BEARISH")
        _, _, a = evaluate_transition(prev, cur)
        domains = {d.domain for d in a.triggering_deltas}
        assert "market_structure" in domains

    def test_signature_stable_and_deterministic(self):
        prev = make_state(ts=TS1, structure="BULLISH")
        cur = make_state(ts=TS2, structure="BEARISH")
        _, _, a = evaluate_transition(prev, cur)
        assert trigger_signature(a) == trigger_signature(a)

    def test_signature_tracks_what_changed(self):
        p1, c1 = make_state(ts=TS1, structure="BULLISH"), make_state(ts=TS2, structure="BEARISH")
        p2, c2 = make_state(ts=TS1, structure="SIDEWAYS"), make_state(ts=TS2, structure="BEARISH")
        a1 = evaluate_transition(p1, c1)[2]
        a2 = evaluate_transition(p2, c2)[2]
        assert trigger_signature(a1) != trigger_signature(a2)

    def test_should_trigger_false_when_not_material(self):
        _, _, a = evaluate_transition(make_state(ts=TS1), make_state(ts=TS2))
        assert should_trigger(a, None, time()) is False

    def test_should_trigger_true_on_material(self):
        _, _, a = evaluate_transition(make_state(ts=TS1, structure="BULLISH"), make_state(ts=TS2, structure="BEARISH"))
        assert should_trigger(a, None, time()) is True

    def test_should_trigger_false_within_cooldown(self):
        _, _, a = evaluate_transition(make_state(ts=TS1, structure="BULLISH"), make_state(ts=TS2, structure="BEARISH"))
        sig = trigger_signature(a)
        now = time()
        assert should_trigger(a, {"signature": sig, "at": now - 10}, now) is False

    def test_should_trigger_true_after_cooldown(self):
        _, _, a = evaluate_transition(make_state(ts=TS1, structure="BULLISH"), make_state(ts=TS2, structure="BEARISH"))
        sig = trigger_signature(a)
        now = time()
        assert should_trigger(a, {"signature": sig, "at": now - tt.DEDUP_COOLDOWN_SECONDS - 1}, now) is True

    def test_should_trigger_true_for_different_signature(self):
        a1 = evaluate_transition(make_state(ts=TS1, structure="BULLISH"), make_state(ts=TS2, structure="BEARISH"))[2]
        a2 = evaluate_transition(make_state(ts=TS1, structure="SIDEWAYS"), make_state(ts=TS2, structure="BEARISH"))[2]
        now = time()
        assert should_trigger(a1, {"signature": trigger_signature(a2), "at": now - 10}, now) is True

    def test_trigger_metadata_shape(self):
        _, _, a = evaluate_transition(make_state(ts=TS1, structure="BULLISH"), make_state(ts=TS2, structure="BEARISH"))
        md = trigger_metadata(a)
        assert md["change_type"] == "MATERIAL"
        assert md["reason"]
        assert all({"domain", "field", "previous", "current"} <= set(d) for d in md["triggering_deltas"])

    def test_no_high_quality_when_freshness_missing(self):
        assert is_no_high_quality_state(make_state(freshness="MISSING")) is True

    def test_no_high_quality_false_when_fresh(self):
        assert is_no_high_quality_state(make_state(freshness="FRESH")) is False

    def test_no_high_quality_in_phase2_vocabulary(self):
        # INSUFFICIENT data must never be treated as a material setup by the gate
        assert is_no_high_quality_state(make_state(freshness="MISSING")) is True
        assert is_no_high_quality_state(make_state(freshness="DEGRADED")) is False


# ══════════════════════════════════════════════════════════════════════════════
# 3. Storage: keyspace isolation + lock semantics
# ══════════════════════════════════════════════════════════════════════════════

class TestStorage:
    def test_keys_live_under_optchain_namespace(self):
        assert ss.key_for("NIFTY", "optchain:{idx}:insight").startswith("optchain:")
        assert "liveprice" not in ss.key_for("NIFTY", "optchain:{idx}:insight")
        assert "live-ticks" not in ss.key_for("NIFTY", "optchain:{idx}:insight")

    def test_read_write_roundtrip(self):
        fake = FakeCache()
        with patch("mbie.realtime_ai.storage._backend", return_value=fake):
            assert ss.read_insight("NIFTY") is None
            assert ss.write_insight("NIFTY", {"status": "READY"})
            assert ss.read_insight("NIFTY") == {"status": "READY"}

    def test_read_garbage_safely(self):
        fake = FakeCache(); fake.data[ss.key_for("NIFTY", "optchain:{idx}:insight")] = "garbage"
        with patch("mbie.realtime_ai.storage._backend", return_value=fake):
            assert ss.read_insight("NIFTY") is None

    def test_last_trigger_roundtrip(self):
        fake = FakeCache()
        with patch("mbie.realtime_ai.storage._backend", return_value=fake):
            assert ss.read_last_trigger("NIFTY") is None
            ss.write_last_trigger("NIFTY", {"signature": "s", "at": 1.0})
            assert ss.read_last_trigger("NIFTY")["signature"] == "s"

    def test_lock_acquired_once(self):
        fake = FakeCache()
        with patch("mbie.realtime_ai.storage._backend", return_value=fake):
            assert ss.acquire_lock("NIFTY", "t1") is True
            assert ss.acquire_lock("NIFTY", "t2") is False

    def test_lock_release_owner_only(self):
        fake = FakeCache()
        with patch("mbie.realtime_ai.storage._backend", return_value=fake):
            assert ss.acquire_lock("NIFTY", "t1") is True
            ss.release_lock("NIFTY", "t2")   # wrong owner
            assert ss.acquire_lock("NIFTY", "t3") is False
            ss.release_lock("NIFTY", "t1")
            assert ss.acquire_lock("NIFTY", "t4") is True

    def test_lock_has_ttl_timeout(self):
        fake = FakeCache()
        with patch("mbie.realtime_ai.storage._backend", return_value=fake):
            assert ss.acquire_lock("NIFTY", "t1")
            key = ss.key_for("NIFTY", "optchain:{idx}:insight:lock")
            assert fake.timeouts[key] == ss.LOCK_TTL_SECONDS

    def test_index_isolation_of_storage(self):
        fake = FakeCache()
        with patch("mbie.realtime_ai.storage._backend", return_value=fake):
            ss.write_insight("NIFTY", {"s": 1})
            ss.write_insight("SENSEX", {"s": 2})
            assert ss.read_insight("NIFTY")["s"] == 1
            assert ss.read_insight("SENSEX")["s"] == 2
            assert ss.read_insight("BANKNIFTY") is None


# ══════════════════════════════════════════════════════════════════════════════
# 4. Cycle orchestration
# ══════════════════════════════════════════════════════════════════════════════

class TestCycle:
    def test_warming_without_baseline(self):
        with cycle_sandbox(previous=None) as sb:
            out = run_insight_cycle(INDEX, now=MONDAY_0930)
        assert out["status"] == InsightStatus.WARMING.value
        assert sb["calls"]["generate"] == 0
        assert out["live"]
        assert sb["cache"].get(ss.key_for(INDEX, "optchain:{idx}:insight"))["status"] == "WARMING"

    def test_informational_is_unchanged_and_keeps_cache(self):
        with cycle_sandbox(previous=make_state(ts=TS1, ltp=24000.0), current=make_state(ts=TS2, ltp=24150.0)) as sb:
            out = run_insight_cycle(INDEX, now=MONDAY_0930)
        assert out["status"] == InsightStatus.UNCHANGED.value
        assert sb["calls"]["generate"] == 0
        assert sb["cache"].get(ss.key_for(INDEX, "optchain:{idx}:insight")) is None

    def test_material_structural_change_yields_ready(self):
        with cycle_sandbox(
            previous=make_state(ts=TS1, structure="BULLISH"),
            current=make_state(ts=TS2, structure="BEARISH"),
        ) as sb:
            out = run_insight_cycle(INDEX, now=MONDAY_0930)
        assert out["status"] == InsightStatus.READY.value
        assert sb["calls"]["generate"] == 1
        assert out["why"]
        assert out["market_state_timestamp"] == TS2

    def test_material_insight_cached(self):
        with cycle_sandbox(
            previous=make_state(ts=TS1, structure="BULLISH"),
            current=make_state(ts=TS2, structure="BEARISH"),
        ) as sb:
            run_insight_cycle(INDEX, now=MONDAY_0930)
        cached = sb["cache"].get(ss.key_for(INDEX, "optchain:{idx}:insight"))
        assert cached["status"] == "READY"

    def test_no_high_quality_without_llm(self):
        with cycle_sandbox(
            previous=make_state(ts=TS1, structure="BULLISH", freshness="MISSING"),
            current=make_state(ts=TS2, structure="BEARISH", freshness="MISSING"),
        ) as sb:
            out = run_insight_cycle(INDEX, now=MONDAY_0930)
        assert out["status"] == InsightStatus.NO_HIGH_QUALITY_SETUP.value
        assert out["no_high_quality_setup"] is True
        assert sb["calls"]["generate"] == 0

    def test_duplicate_trigger_deduped(self):
        with cycle_sandbox(
            previous=make_state(ts=TS1, structure="BULLISH"),
            current=make_state(ts=TS2, structure="BEARISH"),
        ) as sb:
            first = run_insight_cycle(INDEX, now=MONDAY_0930)
            second = run_insight_cycle(INDEX, now=MONDAY_0930)
        assert first["status"] == InsightStatus.READY.value
        assert second["status"] == InsightStatus.UNCHANGED.value
        assert sb["calls"]["generate"] == 1

    def test_retrigger_after_cooldown(self):
        with cycle_sandbox(
            previous=make_state(ts=TS1, structure="BULLISH"),
            current=make_state(ts=TS2, structure="BEARISH"),
        ) as sb:
            run_insight_cycle(INDEX, now=MONDAY_0930)
            with patch("mbie.realtime_ai.trigger.DEDUP_COOLDOWN_SECONDS", 0):
                second = run_insight_cycle(INDEX, now=MONDAY_0930)
        assert second["status"] == InsightStatus.READY.value
        assert sb["calls"]["generate"] == 2

    def test_ai_exception_is_degraded_not_fatal(self):
        with cycle_sandbox(
            previous=make_state(ts=TS1, structure="BULLISH"),
            current=make_state(ts=TS2, structure="BEARISH"),
            ai_exc=RuntimeError("provider boom"),
        ) as sb:
            out = run_insight_cycle(INDEX, now=MONDAY_0930)
        assert out["status"] == InsightStatus.DEGRADED.value
        assert out["live"]
        assert any(it["text"] == mm.AI_UNAVAILABLE_MSG for it in out["limitations"])

    def test_failed_validation_is_degraded(self):
        bad = graph_ready()
        bad["response_validation_passed"] = False
        bad["structured_response"] = None
        with cycle_sandbox(
            previous=make_state(ts=TS1, structure="BULLISH"),
            current=make_state(ts=TS2, structure="BEARISH"),
            graph_out=bad,
        ) as sb:
            out = run_insight_cycle(INDEX, now=MONDAY_0930)
        assert out["status"] == InsightStatus.DEGRADED.value
        assert any(it["text"] == mm.AI_UNAVAILABLE_MSG for it in out["limitations"])

    def test_newer_cache_never_regressed(self):
        newer_ts = "2026-09-10T09:32:00+05:30"
        with cycle_sandbox(
            previous=make_state(ts=TS1, structure="BULLISH"),
            current=make_state(ts=TS2, structure="BEARISH"),
        ) as sb:
            sb["cache"].set(
                ss.key_for(INDEX, "optchain:{idx}:insight"),
                {"status": "READY", "market_state_timestamp": newer_ts},
            )
            out = run_insight_cycle(INDEX, now=MONDAY_0930)
        assert out["market_state_timestamp"] == newer_ts

    def test_unsupported_index_is_unavailable(self):
        with cycle_sandbox() as sb:
            out = run_insight_cycle("CRYPTO", now=MONDAY_0930)
        assert out["status"] == InsightStatus.UNAVAILABLE.value
        assert sb["calls"]["generate"] == 0

    def test_persistence_failure_swallowed(self):
        with cycle_sandbox(
            previous=make_state(ts=TS1, structure="BULLISH"),
            current=make_state(ts=TS2, structure="BEARISH"),
            persist_exc=RuntimeError("db down"),
        ) as sb:
            out = run_insight_cycle(INDEX, now=MONDAY_0930)
        assert out["status"] == InsightStatus.READY.value

    def test_db_failure_falls_back_to_warming(self):
        with cycle_sandbox(latest_exc=RuntimeError("db down")) as sb:
            out = run_insight_cycle(INDEX, now=MONDAY_0930)
        assert out["status"] == InsightStatus.WARMING.value
        assert sb["calls"]["generate"] == 0

    def test_every_state_is_persisted(self):
        with cycle_sandbox(previous=None) as sb:
            run_insight_cycle(INDEX, now=MONDAY_0930)
        assert sb["calls"]["persist"] == 1

    def test_generation_metaprocessed(self):
        with cycle_sandbox(
            previous=make_state(ts=TS1, structure="BULLISH"),
            current=make_state(ts=TS2, structure="BEARISH"),
        ) as sb:
            out = run_insight_cycle(INDEX, now=MONDAY_0930)
        md = out["metadata"]
        assert md["request_id"]
        assert md["provider"] == "test"
        assert md["model"] == "test-model"
        assert md["trigger"]["change_type"] == "MATERIAL"
        assert md["market_state_timestamp"] == TS2

    def test_provenance_lists_canonical_sources(self):
        with cycle_sandbox(
            previous=make_state(ts=TS1, structure="BULLISH"),
            current=make_state(ts=TS2, structure="BEARISH"),
        ) as sb:
            out = run_insight_cycle(INDEX, now=MONDAY_0930)
        prov = out["metadata"]["evidence_provenance"]
        assert "price" in prov and "options" in prov and "market_structure" in prov

    def test_temporal_provenance_included(self):
        with cycle_sandbox(
            previous=make_state(ts=TS1, structure="BULLISH"),
            current=make_state(ts=TS2, structure="BEARISH"),
        ) as sb:
            out = run_insight_cycle(INDEX, now=MONDAY_0930)
        assert "temporal" in out["metadata"]["evidence_provenance"]

    def test_no_llm_for_non_material(self):
        with cycle_sandbox(
            previous=make_state(ts=TS1, ltp=24000.0),
            current=make_state(ts=TS2, ltp=24150.0),
        ) as sb:
            run_insight_cycle(INDEX, now=MONDAY_0930)
        assert sb["calls"]["generate"] == 0

    def test_lock_contention_returns_existing(self):
        existing = {"status": "READY", "index": INDEX, "market_state_timestamp": TS2}
        with cycle_sandbox(
            previous=make_state(ts=TS1, structure="BULLISH"),
            current=make_state(ts=TS2, structure="BEARISH"),
        ) as sb:
            sb["cache"].set(ss.key_for(INDEX, "optchain:{idx}:insight"), existing)
            with patch("mbie.realtime_ai.storage.acquire_lock", return_value=False):
                out = run_insight_cycle(INDEX, now=MONDAY_0930)
        assert out == existing
        assert sb["calls"]["generate"] == 0

    def test_cycle_never_raises_on_unexpected(self):
        with cycle_sandbox(ai_exc=RuntimeError("x")) as sb:
            with patch("mbie.realtime_ai.monitor.build_snapshot", side_effect=Exception("boom")):
                out = run_insight_cycle(INDEX, now=MONDAY_0930)
        assert out["status"] == InsightStatus.UNAVAILABLE.value

    def test_cycle_returns_json_safe(self):
        with cycle_sandbox(
            previous=make_state(ts=TS1, structure="BULLISH"),
            current=make_state(ts=TS2, structure="BEARISH"),
        ) as sb:
            out = run_insight_cycle(INDEX, now=MONDAY_0930)
        json.dumps(out)

    def test_cycle_never_writes_fast_plane_keyspace(self):
        with cycle_sandbox(
            previous=make_state(ts=TS1, structure="BULLISH"),
            current=make_state(ts=TS2, structure="BEARISH"),
        ) as sb:
            run_insight_cycle(INDEX, now=MONDAY_0930)
        for key in sb["cache"].keys():
            assert key.startswith("optchain:"), key
            assert "liveprice" not in key and "live-ticks" not in key


# ══════════════════════════════════════════════════════════════════════════════
# 5. Normalization (build_insight)
# ══════════════════════════════════════════════════════════════════════════════

def _assess():
    return evaluate_transition(
        make_state(ts=TS1, structure="BULLISH"),
        make_state(ts=TS2, structure="BEARISH"),
    )[2]

def _build(*, graph_out, current=None):
    previous = make_state(ts=TS1, structure="BULLISH")
    current = current or make_state(ts=TS2, structure="BEARISH")
    deltas, events, assessment = evaluate_transition(previous, current)
    return HumanizedInsight.from_dict(
        build_insight(INDEX, current, graph_out, assessment, deltas, events, "req-9a", now=MONDAY_0930).to_dict()
    )


class TestNormalization:
    def test_ready_maps_all_sections(self):
        ins = _build(graph_out=graph_ready(trap_evidence=[{"id": 1}], historical_evidence=[{"ts": 1}]))
        assert ins.status == "READY"
        assert ins.live and ins.why and ins.what_changed
        assert ins.historical and ins.trap_context

    def test_live_facts_from_state_not_invented(self):
        ins = _build(graph_out=graph_ready())
        texts = " | ".join(i.text for i in ins.live)
        assert "24150.0" in texts
        assert "BEARISH" in texts

    def test_live_unknown_when_field_missing(self):
        cur = make_state(ts=TS2, structure="BEARISH", pcr=None, ltp=None)
        current = make_state(ts=TS2, structure="BEARISH")
        current.price = Price(ltp=None)
        ins = _build(graph_out=graph_ready(), current=current)
        kinds = {i.kind for i in ins.live}
        assert EvidenceKind.UNKNOWN.value in kinds

    def test_what_changed_has_evidence_and_interpretation(self):
        ins = _build(graph_out=graph_ready())
        kinds = {i.kind for i in ins.what_changed}
        assert EvidenceKind.EVIDENCE.value in kinds
        assert EvidenceKind.INTERPRETATION.value in kinds

    def test_historical_fact_count_present(self):
        ins = _build(graph_out=graph_ready(historical_evidence=[{"ts": 1}, {"ts": 2}]))
        assert any(i.text.startswith("2 historical") for i in ins.historical)

    def test_trap_context_fact_present(self):
        ins = _build(graph_out=graph_ready(trap_evidence=[{"id": 1}, {"id": 2}]))
        assert any("2 active trap" in i.text for i in ins.trap_context)

    def test_contradictions_bridged(self):
        ins = _build(graph_out=graph_ready(contradictions=["PCR up but FII selling"]))
        assert any("PCR up but FII selling" in i.text for i in ins.contradictions)

    def test_risk_facts_and_interpretation_both(self):
        cur = make_state(ts=TS2, structure="BEARISH", freshness="DEGRADED")
        ins = _build(graph_out=graph_ready(), current=cur)
        assert any(i.kind == EvidenceKind.INTERPRETATION.value for i in ins.risk)
        assert any(i.kind == EvidenceKind.FACT.value or i.kind == EvidenceKind.UNKNOWN.value for i in ins.risk)

    def test_setup_status_taken_from_ai(self):
        assert _build(graph_out=graph_ready(setup_status="NOT_READY")).setup_status == "NOT_READY"

    def test_invalid_setup_status_clamped(self):
        out = graph_ready()
        out["structured_response"]["setup_status"] = "BANANAS"
        assert _build(graph_out=out).setup_status == "INSUFFICIENT_DATA"

    def test_confidence_taken_from_ai(self):
        assert _build(graph_out=graph_ready(confidence="LOW")).confidence == "LOW"

    def test_bounded_sections(self):
        ins = _build(graph_out=graph_ready())
        for section in ("live", "why", "what_changed"):
            assert len(getattr(ins, section)) <= cc.SECTION_MAX_ITEMS

    def test_degraded_keeps_deterministic_facts(self):
        out = graph_ready()
        out["response_validation_passed"] = False
        out["structured_response"] = None
        previous = make_state(ts=TS1, structure="BULLISH")
        current = make_state(ts=TS2, structure="BEARISH")
        deltas, events, a = evaluate_transition(previous, current)
        ins = HumanizedInsight.from_dict(
            build_insight(INDEX, current, out, a, deltas, events, "req", now=MONDAY_0930).to_dict()
        )
        assert ins.status == "DEGRADED"
        assert ins.live
        assert ins.setup_status == "INSUFFICIENT_DATA"


# ══════════════════════════════════════════════════════════════════════════════
# 6. Sweep + Celery task gating
# ══════════════════════════════════════════════════════════════════════════════

class TestSweepAndTask:
    def test_sweep_returns_all_indices(self):
        with cycle_sandbox(previous=make_state(ts=TS1, structure="BULLISH"), current=make_state(ts=TS2, structure="BEARISH")):
            res = mm.realtime_ai_sweep(now=MONDAY_0930)
        assert set(res) == {"NIFTY", "SENSEX", "BANKNIFTY"}
        assert all(v in InsightStatus.__members__ for v in res.values())

    def test_sweep_per_index_isolation(self):
        # NIFTY material→READY; BANKNIFTY has no baseline in this sandbox
        with cycle_sandbox(previous=make_state(ts=TS1, structure="BULLISH"), current=make_state(ts=TS2, structure="BEARISH")):
            res = mm.realtime_ai_sweep(now=MONDAY_0930)
        assert res["NIFTY"] == "READY"
        assert res["BANKNIFTY"] in ("WARMING", "READY")  # independent decisions

    @pytest.mark.parametrize("hour,minute,expected", [
        (9, 14, False), (9, 15, True), (10, 0, True), (15, 30, True), (15, 31, False), (8, 0, False),
    ])
    def test_market_open_hours(self, hour, minute, expected):
        from mbie.tasks import market_open
        t = dt.datetime(2026, 9, 14, hour, minute, tzinfo=IST)  # Monday
        assert market_open(t) is expected

    def test_market_open_weekend(self):
        from mbie.tasks import market_open
        for day in (2026, 9, 12), (2026, 9, 13):  # Sat, Sun
            t = dt.datetime(*day, 10, 0, tzinfo=IST)
            assert market_open(t) is False

    def test_task_skips_when_closed(self):
        from mbie.tasks import realtime_ai_sweep_task
        t = dt.datetime(2026, 9, 12, 10, 0, tzinfo=IST)  # Saturday
        out = realtime_ai_sweep_task(_now=t)
        assert out["status"] == "SKIPPED"
        assert out["reason"] == "market_closed"

    def test_task_runs_when_open(self):
        from mbie.tasks import realtime_ai_sweep_task
        with patch("mbie.tasks.realtime_ai_sweep", return_value={"NIFTY": "READY"}) as sweep_mock:
            out = realtime_ai_sweep_task(_now=MONDAY_OPEN)
        assert out["status"] == "DONE"
        sweep_mock.assert_called_once()


# ══════════════════════════════════════════════════════════════════════════════
# 7. FastAPI insight endpoint (view function level — no network)
# ══════════════════════════════════════════════════════════════════════════════

class TestEndpoint:
    _PATCH = "fastapi_app.routers.insight.read_insight"

    def _call(self, idx):
        from fastapi_app.routers.insight import realtime_insight
        return asyncio.run(realtime_insight(idx))

    def test_unavailable_when_no_cached(self):
        with patch(self._PATCH, return_value=None):
            r = self._call("NIFTY")
        assert r["available"] is False
        assert "AI analysis temporarily unavailable. Live market data remains active." in r["message"]

    def test_available_with_payload(self):
        payload = HumanizedInsight(status="READY", index=INDEX, market_state_timestamp=TS2).to_dict()
        with patch(self._PATCH, return_value=payload):
            r = self._call("NIFTY")
        assert r["available"] is True
        assert r["insight"]["status"] == "READY"

    def test_stale_seconds_computed(self):
        meta = cc.InsightMetadata(index=INDEX, generated_at="2026-09-10T09:30:00+05:30", market_state_timestamp=TS2)
        payload = HumanizedInsight(status="READY", index=INDEX, market_state_timestamp=TS2, metadata=meta).to_dict()
        with patch(self._PATCH, return_value=payload):
            r = self._call("NIFTY")
        assert r["stale_seconds"] >= 0

    def test_unsupported_index(self):
        with patch("mbie.realtime_ai.storage.read_insight", return_value=None):
            r = self._call("FOO")
        assert r["available"] is False


# ══════════════════════════════════════════════════════════════════════════════
# 8. Plane isolation & output-safety scans
# ══════════════════════════════════════════════════════════════════════════════

class TestPlaneIsolation:
    _PKG = _REPO / "mbie" / "realtime_ai"

    def _ast_imports(self):
        """Module roots actually imported by the plane (docstrings excluded by AST)."""
        roots = set()
        names = set()
        for p in self._PKG.rglob("*.py"):
            tree = ast.parse(p.read_text())
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for a in node.names:
                        roots.add(a.name.split(".")[0])
                elif isinstance(node, ast.ImportFrom) and node.module:
                    roots.add(node.module.split(".")[0])
                elif isinstance(node, ast.Name):
                    names.add(node.id)
                elif isinstance(node, ast.Attribute):
                    names.add(node.attr)
        return roots, names

    def test_no_execution_plane_imports(self):
        roots, names = self._ast_imports()
        for forbidden in ("autotrade", "execution_engine", "upstox_orders", "place_order",
                          "broker", "UpstoxClient", "master_signal_engine", "optionchain"):
            assert forbidden not in roots, f"intelligence plane must not import {forbidden!r}"
            assert forbidden not in names, f"intelligence plane must not reference {forbidden!r}"

    def test_no_fast_plane_writes(self):
        roots, names = self._ast_imports()
        # no WebSocket/publish/data_cache/live_ticks path into the fast plane
        for forbidden in ("channels", "live_ticks", "data_cache", "publish", "WebSocket"):
            assert forbidden not in roots and forbidden not in names, f"must not touch {forbidden!r}"

    def test_no_buy_sell_hold_guidance_identifiers(self):
        _, names = self._ast_imports()
        for forbidden in ("entry_price", "target_price", "entry_lo", "stop_loss",
                          "buy_ce", "buy_pe", "place_buy_order"):
            assert forbidden not in names, f"must not contain {forbidden!r}"

    def test_fast_plane_never_imports_intelligence(self):
        fast = (_REPO / "optionchain" / "data_cache.py").read_text()
        ticks = (_REPO / "optionchain" / "live_ticks.py").read_text()
        assert "realtime_ai" not in fast and "realtime_ai" not in ticks
        assert "request_market_intelligence" not in fast and "request_market_intelligence" not in ticks

    def test_only_ai_path_is_gateway_boundary(self):
        roots, names = self._ast_imports()
        for provider in ("openai", "nvidia", "anthropic", "vertexai", "google", "langchain_openai"):
            assert provider not in roots and provider not in names, f"direct provider import {provider!r}"
        # the single AI entry point must be the consumer's request_market_intelligence
        assert "request_market_intelligence" in names
        direct = []
        for p in self._PKG.rglob("*.py"):
            tree = ast.parse(p.read_text())
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module and "langgraph_orchestration" in node.module:
                    if node.module != "mbie.langgraph_orchestration.consumer":
                        direct.append(f"{p.name}: {node.module}")
        assert not direct, f"only the consumer boundary may be imported: {direct}"

    def test_state_never_mutated_by_cycle(self):
        cur = make_state(ts=TS2, structure="BEARISH")
        snap = cur.to_dict()
        with cycle_sandbox(
            previous=make_state(ts=TS1, structure="BULLISH"),
            current=cur,
        ):
            run_insight_cycle(INDEX, now=MONDAY_0930)
        assert cur.to_dict() == snap

    def test_snapshot_is_readonly_api(self):
        src = mm.build_snapshot.__doc__ or ""
        assert "Never mutates" in src or "read-only" in mm.__doc__.lower()

    def test_output_contains_no_execution_fields(self):
        with cycle_sandbox(
            previous=make_state(ts=TS1, structure="BULLISH"),
            current=make_state(ts=TS2, structure="BEARISH"),
        ) as sb:
            out = run_insight_cycle(INDEX, now=MONDAY_0930)
        blob = json.dumps(out).lower()
        for bad in ("buy_order", "sl_price", "quantity", "entry_price", "instrument_token"):
            assert bad not in blob


def time() -> float:
    import time as _t
    return _t.time()